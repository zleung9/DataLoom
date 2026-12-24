"""Deployment-only release queue. Run from atlas-platform with python -m scripts.release."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import tomllib

from .release_github import REPO_ID, VERSION, Retry, Review, connect, order, private, publish, require

PROJECT = Path(__file__).resolve().parents[1]
INVALID = (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError)


def changelog(text, version):
    require(re.fullmatch(VERSION, version), 'invalid_version')
    lines = text.replace('\r\n', '\n').split('\n')
    headings = []
    fence = None
    for i, line in enumerate(lines):
        if fence:
            if re.fullmatch(r' {0,3}' + fence + fence[0] + r'*\s*', line):
                fence = None
        elif marker := re.match(r' {0,3}(`{3,}|~{3,})', line):
            fence = marker[1]
        elif re.match(r' {0,3}##[ \t]+', line):
            headings.append(i)
    headings.append(len(lines))
    title = re.compile(r'##\s+(?:DataLoom\s+)?v' + re.escape(version) + r'(?:\s.*)?')
    entries = ['\n'.join(lines[i + 1:end]).strip() for i, end in zip(headings, headings[1:])
               if title.fullmatch(lines[i].strip())]
    require(len(entries) == 1, 'missing_or_duplicate_version')
    body = entries[0]
    prose = re.sub(r'<!--.*?-->', '', body, flags=re.S)
    prose = re.sub(r'(?m)^\s*#+.*$', '', prose)
    require(re.search('[一-鿿]', prose) and not re.search(
        r'\b(?:todo|tbd|fixme|placeholder)\b|待补充|待填写|待完善|占位符|待定|^\s*待发布\s*$', body, re.I),
        'empty_or_placeholder')
    return body


def source(read):
    version = tomllib.loads(read('atlas-platform/pyproject.toml'))['project']['version']
    packages = tomllib.loads(read('atlas-platform/uv.lock'))['package']
    require([p['version'] for p in packages if p['name'] == 'atlas-platform'] == [version], 'lock_mismatch')
    body = changelog(read('CHANGELOG.md'), version)
    return version, body, hashlib.sha256(body.encode()).hexdigest()


def pinned(sha):
    require(re.fullmatch('[a-f0-9]{40}', sha), 'invalid_commit')
    repo = private(Path(os.environ['RELEASE_SOURCE']), directory=True)
    git = ['git', '--no-replace-objects', '-C', str(repo), 'cat-file']

    def cat(*args):
        return subprocess.check_output(git + list(args), stderr=subprocess.DEVNULL,
                                       timeout=30, env={'PATH': os.environ['PATH'], 'GIT_NO_LAZY_FETCH': '1'}).decode()

    require(cat('-t', sha).strip() == 'commit', 'not_a_commit')
    return source(lambda path: cat('blob', sha + ':' + path))


def receipt(path, version):
    info = json.loads(private(path).read_text())
    require(info['event'] == 'formal_release' and info['environment'] == 'production'
            and info['result'] == 'accepted' and info['repository_id'] == REPO_ID
            and info['version'] == version and order('v' + version) > (0, 5, 1)
            and re.fullmatch('sha256:[0-9a-f]{64}', info['image_digest'])
            and re.fullmatch('[0-9a-f]{40}', info['sha'])
            and re.fullmatch('[0-9a-f]{64}', info['notes_sha256'])
            and type(info['accepted_at']) is int and 0 < info['accepted_at'] <= time.time()
            and re.fullmatch('[a-zA-Z0-9_-]{1,100}', info['evidence']), 'not_accepted')
    return {k: info[k] for k in ('environment', 'repository_id', 'version', 'sha', 'image_digest',
                                 'notes_sha256', 'evidence', 'accepted_at')}


def verify(info):
    version, body, digest = pinned(info['sha'])
    require(version == info['version'] and digest == info['notes_sha256'], 'candidate_mismatch')
    return body


def save(path, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load(path):
    return json.loads(private(path).read_text()) if path.exists() else {}


def process(action, version, state, incoming):
    require(re.fullmatch(VERSION, version), 'invalid_version')
    path = state / f'{REPO_ID}-{version}.json'
    accepted = incoming / f'{version}.json'
    throttle = state / 'backoff.json'
    job = load(path)
    now = int(time.time())
    if action == 'status':
        print(json.dumps(job or {'version': version, 'status': 'unregistered'}, sort_keys=True))
        return 0
    if action == 'dry-run':
        info = receipt(accepted, version)
        verify(info)
        require(not job or job['deployment'] == info, 'deployment_conflict')
        print(version, 'verified_offline', job.get('status', 'unregistered'))
        return 0
    if action == 'audit':
        require(job.get('status') == 'published', 'not_published')
        body = verify(job['deployment'])
        url = publish(connect(), job['deployment'], body, None)
        require(job['url'] == url, 'url_conflict')
        print(version, 'verified_remote', url)
        return 0
    if action in ('pause', 'resume', 'revoke'):
        if not job and action == 'revoke':
            job = {'version': version, 'status': 'revoked'}  # Tombstone before registration.
        else:
            require(job and job['status'] not in ('published', 'revoked'), 'terminal_or_missing')
            if action == 'resume':
                require(job['status'] in ('paused', 'review'), 'not_paused')
                require(receipt(accepted, version) == job['deployment'], 'deployment_conflict')
                verify(job['deployment'])
                job.update(status='pending', error='')
            else:
                job['status'] = 'paused' if action == 'pause' else 'revoked'
        save(path, job)
        return 0
    if job.get('status') == 'revoked':
        return 0
    if not job:
        info = receipt(accepted, version)
        verify(info)
        job = {'deployment': info, 'status': 'pending', 'attempts': 0, 'next_retry': 0,
               'error': '', 'url': None, 'created_at': now}
        save(path, job)
    if job['status'] == 'published':
        if accepted.exists():
            require(receipt(accepted, version) == job['deployment'], 'deployment_conflict')
        return 0
    if job['status'] in ('paused', 'review'):
        return 4
    try:
        def guard():
            require(receipt(accepted, version) == job['deployment'], 'deployment_conflict')

        guard()
        body = verify(job['deployment'])
        if action == 'finalize':
            return 0
        require(action == 'run', 'unknown_action')
        if os.environ.get('RELEASE_ENABLED') != '1':
            return 5
        if max(job['next_retry'], load(throttle).get('until', 0)) > now:
            return 3
        job.update(status='processing', attempts=job['attempts'] + 1, attempted_at=now)
        save(path, job)
        url = publish(connect(), job['deployment'], body, guard)
        job.update(status='published', url=url, error='', next_retry=0, verified_at=int(time.time()))
    except Retry as error:
        delay = max(error.delay, min(3600, 60 * 2 ** min(6, job['attempts'] - 1)))
        until = int(time.time()) + delay
        if str(error) == 'rate_limit':
            save(throttle, {'until': until})
        job.update(status='retry' if job['attempts'] < 10 else 'review',
                   next_retry=until, error=str(error))
    except Review as error:
        job.update(status='review', error=str(error))
    except INVALID:
        job.update(status='review', error='configuration_or_evidence')
    save(path, job)
    print(version, job['status'], job['error'])
    return {'published': 0, 'retry': 3, 'review': 4}[job['status']]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'probe', 'audit', 'finalize', 'dry-run', 'status',
                                           'run', 'pause', 'resume', 'revoke'))
    parser.add_argument('version', nargs='?')
    args = parser.parse_args(argv)
    try:
        if args.action == 'check':
            version, _, digest = source(lambda name: (PROJECT.parent / name).read_text())
            require(not args.version or version == args.version, 'version_mismatch')
            print(version, digest)
            return 0
        if args.action == 'probe':
            connect()
            print('installation_verified')
            return 0
        state = private(Path(os.environ['RELEASE_STATE']), directory=True)
        incoming = private(Path(os.environ['RELEASE_RECEIPTS']), directory=True)
        require(state != incoming, 'shared_directory')
        # Lock the directory itself. No lock file creation for read-only commands.
        fd = os.open(state, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if args.version:
                versions = [args.version]
            else:
                require(args.action in ('run', 'status'), 'version_required')
                versions = sorted({p.stem for p in incoming.glob('*.json')} |
                                  {p.stem.split('-', 1)[1] for p in state.glob(f'{REPO_ID}-*.json')})
            result = 0
            for version in versions:
                try:
                    result = max(result, process(args.action, version, state, incoming))
                except Review as error:
                    print('verification_failed', str(error))
                    result = max(result, 4)
                except INVALID:
                    print('invalid_record_or_conflict')
                    result = max(result, 4)
            return result
        finally:
            os.close(fd)
    except Retry:
        print('temporary_failure')
        return 3
    except Review as error:
        print('verification_failed', str(error))
        return 4
    except INVALID:
        print('configuration_or_verification_failed')
        return 4


if __name__ == '__main__':
    raise SystemExit(main())
