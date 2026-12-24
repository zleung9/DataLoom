"""Only synthetic deployments and in-memory GitHub responses. No network."""
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scripts import release as r
from scripts import release_github as gh


@pytest.mark.parametrize('body', ['', '### 只有标题', '待补充', 'TODO', 'TBD', '<!-- 中文备注 -->', '新增说明\n## v0.6.0\n重复发布'])
def test_invalid_notes(body):
    with pytest.raises(ValueError):
        r.changelog('## v0.6.0\n' + body, '0.6.0')


def test_dated_notes():
    text = (Path(__file__).resolve().parents[2] / 'CHANGELOG.md').read_text()
    old = r.changelog(text, '0.5.1')
    assert old.startswith('### 本版更新') and '### 升级提示' in old
    assert r.changelog('## DataLoom v1.2.3 · 2026-12-24\n中文说明\n## v1.2.2\n旧版', '1.2.3') == '中文说明'
    with pytest.raises(ValueError):
        r.changelog(text, '100.100.100')


def test_fenced_examples_do_not_split_notes():
    body = '使用示例\n```markdown\n## v0.6.0\n```\n保留后文'
    assert r.changelog('## v0.6.0\n' + body + '\n## v0.5.1\n旧版', '0.6.0') == body


VERSION = '0.6.0'
TAG = 'v' + VERSION
BODY = '### 改进\n\n合成示例'
SHA = 'b' * 40
URL = 'https://github.com/zleung9/DataLoom/releases/tag/' + TAG


def release(tag=TAG):
    return dict(tag_name=tag, name='DataLoom ' + tag, draft=False, prerelease=False,
                body=BODY, id=1, published_at='2026-12-24T00:00:00Z', html_url=URL)


class Remote:
    def __init__(self):
        self.ref = self.latest = self.failure = None
        self.items = []
        self.posts = []
        self.calls = []

    def __call__(self, path, data=None, *, optional=False):
        self.calls.append(path)
        if data is not None:
            self.posts.append(path)
            if path == '/git/refs':
                assert data == {'ref': 'refs/tags/' + TAG, 'sha': SHA}
                assert not self.ref
                self.ref = {'type': 'commit', 'sha': SHA}
            elif path == '/releases':
                assert data == dict(name='DataLoom ' + TAG, tag_name=TAG, target_commitish=SHA,
                                    body=BODY, draft=False, prerelease=False,
                                    make_latest='false' if self.latest else 'true')
                self.items.append(release())
                if not self.latest:
                    self.latest = self.items[-1]
            else:
                pytest.fail('unexpected write')
            if self.failure and self.failure[0] == path:
                raise self.failure[1]
            return {}
        if path == '/git/commits/' + SHA:
            return {'sha': SHA}
        if path == '/git/ref/tags/' + TAG:
            assert optional
            return self.ref and {'ref': 'refs/tags/' + TAG, 'object': self.ref}
        if path == '/git/matching-refs/tags/' + TAG:
            return []
        if path == '/git/tags/' + 'a' * 40:
            return {'object': {'type': 'commit', 'sha': SHA}}
        if path == '/releases/tags/' + TAG:
            return next((x for x in self.items if x['tag_name'] == TAG and not x['draft']), None)
        if path == '/releases/latest':
            return self.latest
        if path == '/releases?per_page=100&page=1':
            return self.items
        pytest.fail('unexpected read')


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    state, incoming = (tmp_path.resolve() / name for name in ('state', 'receipts'))
    state.mkdir(mode=0o700)
    incoming.mkdir(mode=0o700)
    monkeypatch.setenv('RELEASE_STATE', str(state))
    monkeypatch.setenv('RELEASE_RECEIPTS', str(incoming))
    monkeypatch.setenv('RELEASE_ENABLED', '1')
    remote = Remote()
    remote.receipt = incoming / (VERSION + '.json')
    remote.job = state / f'{gh.REPO_ID}-{VERSION}.json'
    remote.info = dict(event='formal_release', environment='production', result='accepted',
                       version=VERSION, sha=SHA, repository_id=gh.REPO_ID, accepted_at=1234,
                       image_digest='sha256:' + 'd' * 64, evidence='example', notes_sha256='c' * 64)
    r.save(remote.receipt, remote.info)
    monkeypatch.setattr(r, 'connect', lambda: remote)
    monkeypatch.setattr(r, 'pinned', lambda sha: (VERSION, BODY, 'c' * 64))
    return remote


@pytest.mark.parametrize('event', ['push', 'test', 'restart', 'rollback', 'rebuild', 'dataset', 'revoke'])
def test_not_a_release(deployment, event):
    d = deployment
    r.save(d.receipt, dict(d.info, event=event))
    assert r.main(['run']) == 4
    assert not d.job.exists() and not d.calls


@pytest.mark.parametrize('change', [dict(environment='staging'), dict(result='failed'),
                                    dict(repository_id=1), dict(sha='main'), dict(notes_sha256='a' * 64)])
def test_invalid_acceptance(deployment, change):
    d = deployment
    r.save(d.receipt, {**d.info, **change})
    assert r.main(['run']) == 4
    assert not d.job.exists() and not d.calls


def test_modes_and_recovery(deployment, monkeypatch):
    d = deployment
    assert r.main(['dry-run', VERSION]) == r.main(['status']) == 0
    assert not d.job.exists()
    monkeypatch.delenv('RELEASE_ENABLED')
    assert r.main(['run']) == 5
    assert r.load(d.job)['status'] == 'pending'
    assert r.main(['finalize', VERSION]) == r.main(['pause', VERSION]) == 0
    monkeypatch.setenv('RELEASE_ENABLED', '1')
    assert r.main(['run']) == 4 and not d.calls
    assert r.main(['resume', VERSION]) == r.main(['run']) == 0
    assert r.load(d.job)['url'] == URL
    n = len(d.calls)
    assert r.main(['run']) == 0 and n == len(d.calls)
    r.save(d.receipt, dict(d.info, sha='d' * 40))
    assert r.main(['run']) == 4 and n == len(d.calls)


def test_concurrent_registration_and_publish(deployment):
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(r.main, [['run']] * 8)) == [0] * 8
    assert deployment.posts == ['/git/refs', '/releases']
    assert r.load(deployment.job)['attempts'] == 1


def test_audit_does_not_repair_missing_release(deployment):
    d = deployment
    assert r.main(['run']) == r.main(['audit', VERSION]) == 0
    before = d.job.read_bytes()
    d.items.clear()
    d.latest = None
    assert r.main(['audit', VERSION]) == 4
    assert d.posts == ['/git/refs', '/releases'] and d.job.read_bytes() == before


def test_matching_existing_release(deployment):
    d = deployment
    d.ref = {'type': 'commit', 'sha': SHA}
    d.latest = release()
    d.items.append(d.latest)
    assert r.main(['run']) == 0 and not d.posts
    assert r.load(d.job)['status'] == 'published'


def test_ambiguous_404_blocks_write(deployment):
    def api(path, *args, **kwargs):
        if path.startswith('/git/matching-refs/'):
            return [{'ref': 'refs/tags/' + TAG}]
        return deployment(path, *args, **kwargs)

    with pytest.raises(r.Review, match='ref_inconsistent'):
        gh.publish(api, deployment.info, BODY, lambda: None)
    assert not deployment.posts


def test_revocation_between_writes(deployment):
    d = deployment

    def guard():
        if d.posts:
            raise r.Review('deployment_conflict')

    with pytest.raises(r.Review, match='deployment_conflict'):
        gh.publish(d, d.info, BODY, guard)
    assert d.posts == ['/git/refs']


@pytest.mark.parametrize('path', ['/git/refs', '/releases'])
def test_crash_after_write(deployment, path):
    d = deployment
    d.failure = path, SystemExit()
    with pytest.raises(SystemExit):
        r.main(['run'])
    assert r.load(d.job)['status'] == 'processing'
    assert r.main(['run']) == 0
    assert d.posts == ['/git/refs', '/releases']
    assert r.load(d.job)['status'] == 'published'


@pytest.mark.parametrize('reason', ['network_or_response', 'http_422', 'http_409', 'rate_limit'])
def test_unknown_response(deployment, monkeypatch, reason):
    d = deployment
    monkeypatch.setattr(r.time, 'time', lambda: 5000)
    d.failure = '/releases', r.Retry(reason, 300)
    assert r.main(['run']) == 3
    assert r.load(d.job)['next_retry'] == 5300
    assert r.main(['run']) == 3
    monkeypatch.setattr(r.time, 'time', lambda: 5301)
    assert r.main(['run']) == 0
    assert d.posts == ['/git/refs', '/releases']


def test_before_request_disconnect_and_recovery(deployment, monkeypatch):
    def unavailable():
        raise r.Retry('network_or_response')

    with monkeypatch.context() as patch:
        patch.setattr(r, 'connect', unavailable)
        patch.setattr(r.time, 'time', lambda: 5000)
        assert r.main(['run']) == 3 and not deployment.calls
    assert r.main(['run']) == 0
    assert deployment.posts == ['/git/refs', '/releases']


@pytest.mark.parametrize('change', [dict(draft=True), dict(prerelease=True), dict(body='其他'),
                                    dict(name='wrong'), dict(html_url='https://example.org')])
def test_release_conflict_before_tag(deployment, change):
    d = deployment
    d.items.append({**release(), **change})
    assert r.main(['run']) == 4 and not d.posts
    assert r.load(d.job)['error'] == 'release_conflict'


def test_tag_conflict(deployment):
    deployment.ref = {'type': 'commit', 'sha': 'a' * 40}
    assert r.main(['run']) == 4 and not deployment.posts
    assert r.load(deployment.job)['error'] == 'tag_conflict'


def test_annotated_tag_backfill(deployment):
    d = deployment
    d.ref = {'type': 'tag', 'sha': 'a' * 40}
    d.latest = release('v0.10.0')
    d.items.append(d.latest)
    assert r.main(['run']) == 0
    assert d.posts == ['/releases'] and d.latest['tag_name'] == 'v0.10.0'


@pytest.mark.parametrize('tag_exists', [True, False])
def test_inconsistent_latest_blocks_all_writes(deployment, tag_exists):
    d = deployment
    if tag_exists:
        d.ref = {'type': 'commit', 'sha': SHA}
    d.items = [release('v0.7.0'), release('v0.8.0')]
    d.latest = d.items[0]
    assert r.main(['run']) == 4
    assert r.load(d.job)['error'] == 'latest_conflict'
    assert d.posts == []


def test_revoke_blocks_recovery(deployment):
    assert r.main(['revoke', VERSION]) == r.main(['run']) == 0
    assert r.main(['resume', VERSION]) == 4 and not deployment.posts


def test_receipt_revoked_after_registration(deployment):
    assert r.main(['finalize', VERSION]) == 0
    r.save(deployment.receipt, dict(deployment.info, result='revoked'))
    assert r.main(['run']) == 4 and not deployment.calls


def test_unsafe_receipt_permissions(deployment):
    deployment.receipt.chmod(0o644)
    assert r.main(['run']) == 4 and not deployment.calls


def test_pinned_source(tmp_path, monkeypatch):
    repo = tmp_path.resolve()
    repo.chmod(0o700)
    monkeypatch.setenv('RELEASE_SOURCE', str(repo))
    # Populate an uncommitted synthetic object database without touching the project index.
    def git(*args, data=''):
        return subprocess.check_output(['git', '-C', str(repo), *args], input=data.encode(),
                                       env={'PATH': os.environ['PATH'], 'HOME': str(repo),
                                            'GIT_CONFIG_NOSYSTEM': '1'}).decode().strip()

    git('init', '-q')
    files = {'atlas-platform/pyproject.toml': '[project]\nversion="0.6.0"',
             'atlas-platform/uv.lock': '[[package]]\nname="atlas-platform"\nversion="0.6.0"',
             'CHANGELOG.md': '## v0.6.0\n' + BODY}
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        git('add', name)
    tree = git('write-tree')
    author = 'Example <test@example.invalid> 1234567890 +0000'
    sha = git('hash-object', '-w', '-t', 'commit', '--stdin',
              data=f'tree {tree}\nauthor {author}\ncommitter {author}\n\nsample\n')
    (repo / 'CHANGELOG.md').write_text('工作目录修改')
    assert r.pinned(sha)[:2] == (VERSION, BODY)
    files['atlas-platform/uv.lock'] = files['atlas-platform/uv.lock'].replace('0.6.0', '0.5.1')
    with pytest.raises(r.Review, match='lock_mismatch'):
        r.source(files.__getitem__)


@pytest.mark.parametrize('fault', ['', 'wide', 'extra', 'wrong_id', 'wrong_name', 'suspended', 'feedback',
                                  'implicit_metadata', 'installation_missing_metadata', 'metadata_write',
                                  'token_read_only', 'token_extra'])
def test_app_scope(tmp_path, monkeypatch, fault):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = tmp_path.resolve() / 'app.pem'
    key.write_bytes(rsa.generate_private_key(65537, 2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    key.chmod(0o600)
    monkeypatch.setenv('RELEASE_APP_ID', '123')
    monkeypatch.setenv('RELEASE_INSTALLATION_ID', '456')
    monkeypatch.setenv('RELEASE_KEY_FILE', str(key))
    repo = dict(id=gh.REPO_ID, full_name=gh.REPO, private=False)
    info = dict(id=456, app_id=123, suspended_at=None, repository_selection='selected', permissions=gh.PERMISSIONS)
    if fault == 'wrong_id':
        repo['id'] = 1
    if fault == 'wrong_name':
        repo['full_name'] = 'other/example'
    if fault == 'wide':
        info['repository_selection'] = 'all'
    if fault == 'suspended':
        info['suspended_at'] = '2026-12-24'
    if fault == 'feedback':
        info['permissions'] = {'issues': 'write', 'metadata': 'read'}
    if fault == 'installation_missing_metadata':
        info['permissions'] = {'contents': 'write'}
    token_permissions = {
        'implicit_metadata': {'contents': 'write'},
        'metadata_write': {'contents': 'write', 'metadata': 'write'},
        'token_read_only': {'contents': 'read'},
        'token_extra': {'contents': 'write', 'issues': 'write'},
    }.get(fault, gh.PERMISSIONS)

    def transport(token, path, data=None, **kwargs):
        if path.startswith('/app/'):
            assert len(token.split('.')) == 3
            if path == '/app/installations?per_page=2':
                return [info]
            assert path == '/app/installations/456/access_tokens' and data == {}
            return dict(token='test-only', permissions=token_permissions)
        assert token == 'test-only' and data is None
        if path == '/installation/repositories?per_page=2':
            return dict(total_count=2 if fault == 'extra' else 1, repositories=[repo])
        assert path == gh.ROOT
        return repo

    monkeypatch.setattr(gh, 'request', transport)
    assert r.main(['probe']) == (0 if fault in ('', 'implicit_metadata') else 4)


@pytest.mark.parametrize('code,headers,delay', [
    (429, {'Retry-After': '180'}, 180), (403, {'X-RateLimit-Remaining': '0',
    'X-RateLimit-Reset': '5300'}, 301), (403, {'Retry-After': '60'}, 60), (500, {}, 60),
    (401, {}, None), (403, {}, None), (404, {}, None), (301, {}, None)])
def test_http_failures(monkeypatch, code, headers, delay):
    class Connection:
        status = code

        def __init__(self, host, timeout):
            assert host == 'api.github.com' and timeout > 0

        def request(self, *args):
            assert args[0] == 'POST'

        def getresponse(self):
            return self

        def getheader(self, key, default=None):
            return headers.get(key, default)

        def read(self, size=None):
            return b'private response'

        def close(self):
            pass

    monkeypatch.setattr(gh.http.client, 'HTTPSConnection', Connection)
    monkeypatch.setattr(gh.time, 'time', lambda: 5000)
    with pytest.raises(gh.Retry if delay else gh.Review) as caught:
        gh.request('test-only', gh.ROOT + '/releases', {}, optional=True)
    assert 'private response' not in str(caught.value)
    if delay:
        assert caught.value.delay == delay


def test_token_revoked_and_resumed(deployment, monkeypatch):
    def denied():
        raise gh.Review('http_403')

    with monkeypatch.context() as patch:
        patch.setattr(r, 'connect', denied)
        assert r.main(['run']) == 4
    assert r.main(['run']) == 4 and not deployment.calls
    assert r.main(['resume', VERSION]) == r.main(['run']) == 0
    assert deployment.posts == ['/git/refs', '/releases']


def test_paginated_draft(deployment):
    def api(path, *args, **kwargs):
        if path == '/releases?per_page=100&page=1':
            return [dict(release('v1.0.0'), draft=True)] * 100
        if path == '/releases?per_page=100&page=2':
            return [dict(release(), draft=True)]
        return deployment(path, *args, **kwargs)

    with pytest.raises(r.Review, match='release_conflict'):
        gh.publish(api, deployment.info, BODY, lambda: None)
    assert not deployment.posts
