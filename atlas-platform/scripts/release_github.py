"""GitHub App transport and reconciliation for one fixed public repository."""
import base64
import http.client
import json
import os
import re
import stat
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

REPO = 'zleung9/DataLoom'
REPO_ID = 1506950902
ROOT = '/repos/' + REPO
PERMISSIONS = {'contents': 'write', 'metadata': 'read'}
VERSION = r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'


class Review(ValueError):
    """Only constant, public-safe reason codes may be passed in."""


class Retry(Exception):
    def __init__(self, reason, delay=60):
        super().__init__(reason)
        self.delay = delay


def require(condition, reason):
    if not condition:
        raise Review(reason)


def private(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(path.is_absolute() and path.resolve() == path and kind(info.st_mode)
            and info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o077,
            'unsafe_permissions')
    return path


def jwt(app_id, key):
    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b'=')

    now = int(time.time())
    payload = json.dumps({'iat': now - 60, 'exp': now + 540, 'iss': str(app_id)}).encode()
    data = encode(b'{"alg":"RS256","typ":"JWT"}') + b'.' + encode(payload)
    signer = serialization.load_pem_private_key(key, password=None)
    return (data + b'.' + encode(signer.sign(data, padding.PKCS1v15(), hashes.SHA256()))).decode()


def request(token, path, data=None, *, optional=False):
    # Use the default verifying TLS context. Never follow redirects with credentials.
    conn = http.client.HTTPSConnection('api.github.com', timeout=20)
    headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2026-03-10',
               'Authorization': 'Bearer ' + token, 'User-Agent': 'DataLoom-release',
               'Content-Type': 'application/json'}
    try:
        conn.request('GET' if data is None else 'POST', path,
                     None if data is None else json.dumps(data).encode(), headers)
        response = conn.getresponse()
        code = response.status
        if code == 404 and optional and data is None:
            return None
        if code in (403, 429):
            delay = int(response.getheader('Retry-After', '0'))
            if response.getheader('X-RateLimit-Remaining') == '0':
                delay = max(delay, int(response.getheader('X-RateLimit-Reset', '0')) - int(time.time()) + 1)
            if code == 429 or delay > 0 or b'secondary rate limit' in response.read(8192).lower():
                raise Retry('rate_limit', max(60, delay))
        if code >= 500 or code in (408, 409, 422):
            raise Retry(f'http_{code}')
        require(code == (200 if data is None else 201), f'http_{code}')
        value = json.loads(response.read())
        require(value is not None, 'empty_response')
        return value
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as error:
        raise Retry('network_or_response') from error
    finally:
        conn.close()


def repository(repo):
    require(repo['id'] == REPO_ID and repo['full_name'] == REPO and repo['private'] is False,
            'repository_mismatch')


def connect():
    app = int(os.environ['RELEASE_APP_ID'])
    install = int(os.environ['RELEASE_INSTALLATION_ID'])
    key = private(Path(os.environ['RELEASE_KEY_FILE'])).read_bytes()
    auth = jwt(app, key)
    # A narrowed token would hide excess grants. Check the entire installation.
    installs = request(auth, '/app/installations?per_page=2')
    require(len(installs) == 1, 'unexpected_installations')
    info = installs[0]
    require(info['app_id'] == app and info['id'] == install and info['suspended_at'] is None
            and info['repository_selection'] == 'selected' and info['permissions'] == PERMISSIONS,
            'installation_scope')
    grant = request(auth, f'/app/installations/{install}/access_tokens', {})
    # GitHub may omit implicit read-only metadata from the token response.
    # The installation above must explicitly have the exact permission set.
    require(grant['permissions'] in (PERMISSIONS, {'contents': 'write'}), 'token_scope')
    token = grant['token']
    scope = request(token, '/installation/repositories?per_page=2')
    require(scope['total_count'] == len(scope['repositories']) == 1, 'repository_scope')
    repository(scope['repositories'][0])

    def api(path, data=None, *, optional=False):
        return request(token, ROOT + path, data, optional=optional)

    repository(api(''))
    return api


def tag_exists(api, tag, sha):
    ref = api('/git/ref/tags/' + tag, optional=True)
    if ref is None:
        # An ambiguous 404 alone is never proof of absence.
        refs = api('/git/matching-refs/tags/' + tag)
        require(isinstance(refs, list) and not any(x['ref'] == 'refs/tags/' + tag for x in refs),
                'ref_inconsistent')
        return False
    require(ref['ref'] == 'refs/tags/' + tag, 'wrong_ref')
    obj = ref['object']
    for _ in range(10):
        if obj['type'] == 'commit':
            require(obj['sha'] == sha, 'tag_conflict')
            return True
        require(obj['type'] == 'tag' and re.fullmatch('[0-9a-f]{40}', obj['sha']), 'bad_tag')
        obj = api('/git/tags/' + obj['sha'])['object']
    raise Review('tag_depth')


def order(tag):
    require(re.fullmatch('v' + VERSION, tag), 'unknown_release_version')
    return tuple(map(int, tag[1:].split('.')))


def releases(api, tag, body):
    by_tag = api('/releases/tags/' + tag, optional=True)
    matches, stable = [], []
    for page in range(1, 101):
        batch = api(f'/releases?per_page=100&page={page}')
        require(isinstance(batch, list), 'bad_release_list')
        for item in batch:
            if item['tag_name'] == tag:
                matches.append(item)
            if not item['draft'] and not item['prerelease']:
                stable.append(item['tag_name'])
        if len(batch) < 100:
            break
    else:
        raise Review('incomplete_scan')
    require(len(matches) <= 1, 'duplicate_release')
    url = f'https://github.com/{REPO}/releases/tag/{tag}'
    for item in matches + ([] if by_tag is None else [by_tag]):
        require(item['draft'] is False and item['prerelease'] is False
                and item['tag_name'] == tag and item['name'] == 'DataLoom ' + tag
                and item['body'] == body and item['html_url'] == url and item['published_at'],
                'release_conflict')
    if bool(matches) != (by_tag is not None):
        raise Retry('release_visibility')
    if matches:
        require(matches[0]['id'] == by_tag['id'], 'release_id_conflict')
    latest = api('/releases/latest', optional=True)
    if stable:
        require(latest is not None and latest['tag_name'] in stable, 'latest_unknown')
        require(latest['tag_name'] == max(stable, key=order), 'latest_conflict')
    else:
        require(latest is None, 'incomplete_release_list')
    return url if matches else None, latest is None or order(tag) >= order(latest['tag_name'])


def publish(api, record, body, guard):
    tag, sha = 'v' + record['version'], record['sha']
    require(api('/git/commits/' + sha)['sha'] == sha, 'commit_mismatch')
    exists = tag_exists(api, tag, sha)
    url, newest = releases(api, tag, body)
    if guard is None:  # Remote audit never repairs missing objects.
        require(exists and url, 'missing_tag_or_release')
        return url
    if not exists:
        require(not url, 'release_without_tag')
        guard()
        api('/git/refs', {'ref': 'refs/tags/' + tag, 'sha': sha})
        if not tag_exists(api, tag, sha):
            raise Retry('tag_visibility')
        url, newest = releases(api, tag, body)
    if not url:
        guard()
        api('/releases', {'tag_name': tag, 'target_commitish': sha, 'name': 'DataLoom ' + tag,
                          'body': body, 'draft': False, 'prerelease': False,
                          'make_latest': 'true' if newest else 'false'})
        require(tag_exists(api, tag, sha), 'tag_disappeared')
        url, _ = releases(api, tag, body)
        if not url:
            raise Retry('release_visibility')
    return url
