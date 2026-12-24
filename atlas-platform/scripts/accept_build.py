"""Consume locally protected deployment evidence. Never accept HTTP/CLI success flags."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from . import release
from .release_github import REPO_ID, VERSION, order, private, require


CHECKS = {'health', 'openapi', 'static', 'worker', 'jobs', 'mounts', 'migrations',
          'read_only_smoke', 'backup_restore', 'review', 'release_authorization'}
SITES = {'candidate', 'public', 'deployed', 'app', 'worker'}


def runtime_manifest(sha):
    """Fingerprint the same runtime subset everywhere. No checkout or execution."""
    require(re.fullmatch('[0-9a-f]{40}', sha), 'bad_sha')
    source = private(Path(os.environ['RELEASE_SOURCE']), directory=True)

    def git(*args):
        return subprocess.check_output(['git', '--no-replace-objects', '-C', source, *args],
                                       env={'PATH': os.environ['PATH'], 'GIT_NO_LAZY_FETCH': '1'},
                                       stderr=subprocess.DEVNULL, timeout=30)

    files = {}
    listing = git('ls-tree', '-rz', sha + ':atlas-platform', '--', 'apps', 'pyproject.toml')
    for row in listing.split(b'\0'):
        if not row:
            continue
        meta, name = row.decode().split('\t', 1)
        mode, kind, blob = meta.split()
        require(kind == 'blob' and mode in {'100644', '100755'}, 'non_file')
        files[name] = hashlib.sha256(git('cat-file', 'blob', blob)).hexdigest()
    require('pyproject.toml' in files and 'apps/version.py' in files, 'missing_runtime')
    return files


def digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def validate(record, version):
    require(record['repository_id'] == REPO_ID and record['environment'] == 'production'
            and record['event'] == 'formal_release' and record['result'] == 'accepted'
            and record['version'] == version and order('v' + version) > (0, 5, 1), 'invalid_event')
    require(type(record['accepted_at']) is int and 0 < record['accepted_at'] <= time.time()
            and re.fullmatch('[a-zA-Z0-9_-]{1,100}', record['evidence']), 'invalid_evidence')
    sha, image = record['sha'], record['image_digest']
    require(re.fullmatch('sha256:[a-f0-9]{64}', image), 'invalid_image')
    require(set(record['checks']) == CHECKS and all(v == 'pass' for v in record['checks'].values()),
            'incomplete_acceptance')
    require(set(record['sites']) == SITES, 'incomplete_trace')
    release.verify(record)
    expected = digest(runtime_manifest(sha))
    for site, facts in record['sites'].items():
        require(facts['sha'] == sha and facts['runtime_sha256'] == expected, 'source_mismatch')
        if site in ('app', 'worker'):
            require(facts['image_digest'] == image and facts['version'] == version, 'runtime_mismatch')
    return {k: record[k] for k in ('event', 'environment', 'result', 'repository_id', 'version',
                                   'sha', 'image_digest', 'notes_sha256', 'accepted_at', 'evidence')}


def accept(version, check_only=False):
    require(re.fullmatch(VERSION, version), 'invalid_version')
    evidence, incoming, state = [private(Path(os.environ[key]), directory=True) for key in
                                 ('DEPLOY_EVIDENCE', 'RELEASE_RECEIPTS', 'RELEASE_STATE')]
    require(len({evidence, incoming, state}) == 3, 'shared_directory')
    fd = os.open(state, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        record = json.loads(private(evidence / (version + '.json')).read_text())
        receipt = validate(record, version)
        path = incoming / (version + '.json')
        job = release.load(state / f'{REPO_ID}-{version}.json')
        require(not job or job['status'] != 'revoked', 'revoked')
        if job:
            require(all(receipt[k] == v for k, v in job['deployment'].items()), 'changed_deployment')
        if path.exists():
            require(release.load(path) == receipt, 'receipt_conflict')
        if check_only:
            return 0
        if not path.exists():
            release.save(path, receipt)
        # A crash here is recoverable by the scheduled run, even before registration.
        return release.process('finalize', version, state, incoming)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version')
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    try:
        return accept(args.version, args.check_only)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        print('acceptance_evidence_rejected')
        return 4


if __name__ == '__main__':
    raise SystemExit(main())
