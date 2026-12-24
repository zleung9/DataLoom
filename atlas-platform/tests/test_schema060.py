"""Public OpenAPI coverage, compatibility and authorization checks."""

import json
import secrets
from collections import Counter

import pytest
from sqlalchemy import text


def login(c, name):
    body = dict(username=name, email=name + '@example.invalid', passphrase=secrets.token_urlsafe(24))
    uid = c.post('/api/v1/auth/register', json=body).json()['id']
    token = c.post('/api/v1/auth/login', json=body).json()['access_token']
    return uid, {'Authorization': 'Bearer ' + token}


def issue(c, auth, scope):
    result = c.post('/api/v1/auth/api-keys', headers=auth, json={'scopes': [scope]})
    assert result.status_code == 201
    return {'Authorization': 'Bearer ' + result.json()['api_key']}


def test_docs_same_origin(client):
    c, _ = client
    for path in ('/docs', '/redoc'):
        page = c.get(path)
        assert page.status_code == 200 and 'text/html' in page.headers['content-type']
        assert page.headers['referrer-policy'] == 'no-referrer'
        policy = page.headers['content-security-policy']
        assert "default-src 'self'" in policy and "connect-src 'self'" in policy
        assert 'cdn.jsdelivr.net' not in page.text


def test_new_endpoint_requires_docs(client):
    _, api = client

    @api.app.put('/future/{item}')
    def future(item: str):
        return item

    for _ in range(2):
        with pytest.raises(ValueError, match='PUT /future/'):
            api.app.openapi()
        assert api.app.openapi_schema is None


def test_schema_coverage(client):
    c, api = client
    schema = c.get('/openapi.json').json()
    tags = {item['name'] for item in schema['tags']}
    counts = Counter()
    for path, methods in schema['paths'].items():
        for method, op in methods.items():
            if method not in {'get', 'post', 'patch', 'put', 'delete', 'options', 'head', 'trace'}:
                continue
            assert set(op['tags']) <= tags and op['tags'], (method, path)
            counts.update(op['tags'])
            assert op['x-access'] in op['description']
            assert op['summary'] and op['operationId']
            assert all(len(option) <= 1 for option in op['security'])
    assert set(counts) == tags
    print('文档覆盖', len(schema['paths']), '条路径', dict(counts))
    assert api.app.openapi() is api.app.openapi_schema
    assert api.app.openapi() == schema
    api.app.openapi_schema = None
    assert api.app.openapi() == schema


def test_preserve_transport(client):
    c, api = client
    paths = api.app.openapi()['paths']
    for name in ('uploads', 'exports'):
        params = paths['/api/v1/' + name]['post']['parameters']
        headers = [p for p in params if p['name'] == 'Idempotency-Key']
        assert len(headers) == 1 and headers[0]['schema']['maxLength'] == 200
    chunk = paths['/api/v1/uploads/{jid}/files/{fid}']['patch']
    assert chunk['requestBody']['content']['application/octet-stream']['schema']['format'] == 'binary'
    assert {p['name'] for p in chunk['parameters']} >= {'jid', 'fid', 'upload-offset', 'x-chunk-sha256'}
    for hint in ('8 MiB', 'Upload-Offset', '409', 'received', 'GET /api/v1/uploads/{jid}'):
        assert hint in chunk['description']
    assert chunk['security'] == [{'AtlasKey': []}]
    for path in ('/api/v1/downloads/{jid}', '/api/v1/files/{file_id}', '/api/v1/uploads/{jid}/files/{fid}'):
        assert paths[path]['get']['responses']['200']['content']['application/octet-stream']['schema']['format'] == 'binary'
    legacy = paths['/api/v1/polymer/batches/{bid}/publish']['post']
    assert legacy['deprecated'] and not legacy['security']
    assert '409' in legacy['description'] and 'submit' in legacy['description']
    assert c.post('/api/v1/polymer/batches/abc/publish').status_code == 409


def test_access_modes(client):
    c, api = client
    paths = api.app.openapi()['paths']
    session = {'AtlasSession': []}
    key = {'AtlasKey': []}
    assert paths['/']['get']['security'] == []
    assert paths['/api/v1/auth/logout']['post']['security'] == [session, {}]
    assert c.post('/api/v1/auth/logout').status_code == 204
    assert paths['/api/v1/auth/api-keys/{key_id}']['delete']['security'] == [session]
    assert paths['/api/v1/admin/users/{uid}/modules/{module}']['put']['security'] == [session, key]
    assert paths['/api/v1/admin/users/{uid}']['patch']['security'] == [session]
    for path in ('transfers', 'uploads/{jid}', 'exports/{jid}', 'polymer/uploads', 'literature/papers'):
        assert paths['/api/v1/' + path]['get']['security'] == [session, key]
    for path in ('auth/me', 'feedback', 'jobs', 'admin/users'):
        assert paths['/api/v1/' + path]['get']['security'] == [session]

    _, admin = login(c, 'testadmin')
    uid, member = login(c, 'testmember')
    read = issue(c, member, 'polymer:read')
    manage = issue(c, admin, 'polymer:admin')
    assert c.get('/api/v1/transfers').status_code == 401
    for auth in (member, read):
        assert c.get('/api/v1/polymer/uploads', headers=auth).status_code == 200
        assert c.get('/api/v1/transfers?all_users=true', headers=auth).status_code == 403
    assert c.get('/api/v1/transfers?all_users=true', headers=admin).status_code == 200
    assert c.get('/api/v1/auth/me', headers=read).status_code == 401
    assert c.get('/api/v1/feedback', headers=read).status_code == 401
    grant = f'/api/v1/admin/users/{uid}/modules/polymer'
    for auth, expected in ((read, 403), (member, 403), (manage, 200), (admin, 200)):
        assert c.put(grant, headers=auth, json={'role': 'viewer'}).status_code == expected


def test_chunk_denials_audited(client):
    c, api = client
    _, session = login(c, 'uploader')
    read = issue(c, session, 'polymer:read')
    upload = issue(c, session, 'polymer:upload')
    # Only the task lookup is needed before authorization and the size check.
    with api.engine.begin() as conn:
        conn.execute(text('create table transfer_jobs (id text, module text, kind text)'))
        conn.execute(text("insert into transfer_jobs values ('task', 'polymer', 'upload')"))
    path = '/api/v1/uploads/task/files/part'
    assert c.patch(path, headers=upload, content=b'x').status_code == 422
    for auth, code, size in (({}, 401, 1), (session, 401, 1), (read, 403, 1), (upload, 413, 8 * 1024**2 + 1)):
        headers = {**auth, 'Upload-Offset': '0', 'Content-Type': 'application/octet-stream'}
        response = c.patch(path, headers=headers, content=b'x' * size)
        assert response.status_code == code
        with api.SessionLocal() as db:
            audit = db.query(api.TransferEvent).filter_by(request_id=response.headers['X-Request-ID']).one()
            assert (audit.operation, audit.resource_type, audit.status, audit.error) == (
                'upload', 'chunk', 'failed', str(code)
            )
    assert not (api.STORAGE_ROOT / 'incoming' / 'part').exists()


def test_bad_catalog(client):
    from apps.api.documentation import CATALOG, load_catalog, validate

    _, api = client
    schema = api.app.openapi()
    raw = CATALOG.read_text(encoding='utf-8')
    name = 'GET /healthz'
    for field, invalid in [('summary', ' '), ('description', 'English'), ('access', None),
                           ('tags', []), ('tags', ['未知分类']), ('auth', 'unknown')]:
        catalog = load_catalog(raw)
        catalog['operations'][name][field] = invalid
        with pytest.raises(ValueError, match=name):
            validate(schema, catalog)
    catalog = load_catalog(raw)
    catalog['operations']['GET /removed'] = catalog['operations'].pop(name)
    with pytest.raises(ValueError) as error:
        validate(schema, catalog)
    assert name in str(error.value) and 'GET /removed' in str(error.value)
    duplicate = json.dumps(name) + ':'
    with pytest.raises(ValueError, match=name):
        load_catalog(raw.replace(duplicate, duplicate + '{},' + duplicate, 1))
