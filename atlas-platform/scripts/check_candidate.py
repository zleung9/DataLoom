"""Read-only candidate gate. Run from a clean, isolated checkout without credentials."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from scripts.release import PROJECT, source
from scripts.accept_build import digest

ROOT = PROJECT.parent
PRIVATE = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{40,})'
                     rb'|\b(?:10\.\d+|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+\b|/(?:Users|home)/[A-Za-z0-9_-]+/')
BLOCKED = {'.pem', '.key', '.p12', '.sqlite', '.db', '.log', '.dump', '.bak', '.zip', '.tar', '.gz', '.pyc'}


def check_file(name, data):
    path = Path(name)
    if (path.suffix.lower() in BLOCKED or path.name.startswith('.env') and path.name != '.env.example'
            or {'outputs', '.venv', 'node_modules', '__pycache__'}.intersection(path.parts)):
        raise ValueError('restricted file type')
    # One existing literal is the negative input for the privacy filter.
    if name == 'atlas-platform/tests/test_feedback.py':
        data = data.replace(b'\n        "10.0.' b'0.1",\n', b'\n', 1)
    if PRIVATE.search(data):
        raise ValueError('review sensitive content')


def git(*args):
    return subprocess.check_output(['git', '-C', ROOT, *args])


def manifest():
    if git('status', '--porcelain', '--untracked-files=all'):
        raise ValueError('clean checkout required')
    files = {}
    for name in git('ls-files', '-z').decode().split('\0'):
        if not name:
            continue
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('unsupported entry')
        content = path.read_bytes()
        check_file(name, content)
        files[name] = hashlib.sha256(content).hexdigest()
    return files


def main():
    files = manifest()
    version, _, notes = source(lambda name: (ROOT / name).read_text())
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'UV_CACHE_DIR', 'LANG') if k in os.environ}
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
    with tempfile.TemporaryDirectory() as tmp:
        env.update(DATABASE_URL='sqlite:///' + tmp + '/app.db', ATLAS_STORAGE_ROOT=tmp)
        for cmd in (['uv', 'lock', '--check'], [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider'],
                    ['node', '--test', 'tests/test_web_key.mjs', 'tests/test_feedback060.mjs']):
            subprocess.run(cmd, cwd=PROJECT, check=True, env=env, stdout=sys.stderr)
    runtime = {k.removeprefix('atlas-platform/'): v for k, v in files.items()
               if k.startswith('atlas-platform/apps/') or k == 'atlas-platform/pyproject.toml'}
    if manifest() != files:
        raise ValueError('source changed during validation')
    print(json.dumps(dict(sha=git('rev-parse', 'HEAD').decode().strip(), version=version,
                          notes_sha256=notes, runtime_sha256=digest(runtime), files=files), indent=2))


if __name__ == '__main__':
    main()
