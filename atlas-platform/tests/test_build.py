import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from apps.version import VERSION, validate
from scripts import accept_build as acceptance, release
from scripts.check_candidate import check_file
from scripts.runtime_manifest import collect


@pytest.mark.parametrize('revision', ['main', 'abc', '', 'a' * 41, 'B' * 40])
def test_bad_revision(revision):
    with pytest.raises(ValueError):
        validate(VERSION, revision)


def test_build_metadata(tmp_path, client):
    (tmp_path / 'apps').mkdir()
    for name in ('apps/version.py', 'pyproject.toml'):
        shutil.copy(name, tmp_path / name)
    subprocess.run([sys.executable, 'apps/version.py', '1' * 40], cwd=tmp_path, check=True)
    assert json.loads((tmp_path / 'build.json').read_text()) == dict(version=VERSION, revision='1' * 40)
    http, api = client
    assert http.get('/healthz').json()['version'] == api.app.version == VERSION
    assert http.get('/openapi.json').json()['info']['version'] == VERSION
    index = http.get('/').text
    assert '__VERSION__' not in index and 'app.js?v=' + VERSION in index
    assert 'docs.js?v=' + VERSION in http.get('/docs').text
    assert 'api.REVISION' in Path('apps/worker/main.py').read_text()
    assert release.source(lambda name: (Path('..') / name).read_text())[0] == VERSION


def test_assets():
    for package in ('octicons', 'swagger-ui'):
        root = Path('apps/web/vendor') / package
        assert (root / 'LICENSE').is_file()
        for row in (root / 'SHA256SUMS').read_text().splitlines():
            expected, name = row.split()
            assert hashlib.sha256((root / name).read_bytes()).hexdigest() == expected


@pytest.mark.parametrize('path,content', [('a.pem', b''), ('outputs/x', b''), ('x', b'ghp_' + b'a'*36),
                                         ('x', bytes([49, 48]) + b'.1.2.3'), ('build.log', b'')])
def test_public_files(path, content):
    with pytest.raises(ValueError):
        check_file(path, content)


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    for key in ('DEPLOY_EVIDENCE', 'RELEASE_RECEIPTS', 'RELEASE_STATE', 'RELEASE_SOURCE'):
        path = tmp_path.resolve() / key
        path.mkdir(mode=0o700)
        monkeypatch.setenv(key, str(path))
    workspace = tmp_path / 'RELEASE_SOURCE'
    for name in ('CHANGELOG.md', 'atlas-platform/pyproject.toml', 'atlas-platform/uv.lock',
                 'atlas-platform/apps/version.py'):
        (workspace / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copy(Path('..') / name, workspace / name)

    def git(*args):
        return subprocess.check_output(['git', '-c', 'user.name=fixture', '-c', 'user.email=test@example.invalid',
                                        '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', *args],
                                       cwd=workspace).decode().strip()

    git('init', '-q')
    git('add', 'CHANGELOG.md', 'atlas-platform/pyproject.toml', 'atlas-platform/uv.lock', 'atlas-platform/apps/version.py')
    git('commit', '-qm', 'synthetic fixture')
    sha = git('rev-parse', 'HEAD')
    version, _, notes = release.pinned(sha)
    image = 'sha256:' + 'a' * 64
    runtime = acceptance.digest(acceptance.runtime_manifest(sha))
    assert collect(workspace / 'atlas-platform')['runtime_sha256'] == runtime
    facts = dict(sha=sha, runtime_sha256=runtime, image_digest=image, version=version)
    return dict(version=version, sha=sha, event='formal_release', environment='production', result='accepted',
                repository_id=release.REPO_ID, evidence='synthetic', accepted_at=123, notes_sha256=notes,
                image_digest=image, sites={k: facts.copy() for k in acceptance.SITES},
                checks=dict.fromkeys(acceptance.CHECKS, 'pass'))


def test_recovery_and_conflict(deployment, tmp_path):
    report = tmp_path / 'DEPLOY_EVIDENCE' / (VERSION + '.json')
    release.save(report, deployment)
    assert acceptance.accept(VERSION, True) == 0
    assert not list((tmp_path / 'RELEASE_STATE').iterdir())
    assert not list((tmp_path / 'RELEASE_RECEIPTS').iterdir())
    assert acceptance.accept(VERSION) == acceptance.accept(VERSION) == 0
    job, = (tmp_path / 'RELEASE_STATE').iterdir()
    assert release.load(job)['status'] == 'pending'
    release.save(report, dict(deployment, evidence='replacement'))
    with pytest.raises(ValueError):
        acceptance.accept(VERSION)


def test_reject_partial_trace(deployment):
    for site in acceptance.SITES:
        deployment['sites'][site]['runtime_sha256'] = 'bad'
        with pytest.raises(ValueError):
            acceptance.validate(deployment, VERSION)
        deployment['sites'][site]['runtime_sha256'] = acceptance.digest(acceptance.runtime_manifest(deployment['sha']))
    for key in acceptance.CHECKS:
        with pytest.raises(ValueError):
            acceptance.validate(dict(deployment, checks=dict(deployment['checks'], **{key: 'skipped'})), VERSION)
