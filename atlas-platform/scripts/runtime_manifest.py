"""Read-only probe, also runnable via python -B - on a deployment or in a container."""
import hashlib
import json
from pathlib import Path
import tomllib


def collect(root):
    files = {}
    for path in [root / 'pyproject.toml', root / 'apps', *(root / 'apps').rglob('*')]:
        name = path.relative_to(root)
        if path.is_symlink():
            raise ValueError('unexpected runtime symlink')
        if path.is_dir() or '__pycache__' in name.parts:
            continue
        if not path.is_file():
            raise ValueError('missing or special runtime file')
        files[name.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if 'apps/version.py' not in files:
        raise ValueError('incomplete runtime')
    canonical = json.dumps(files, sort_keys=True, separators=(',', ':')).encode()
    version = tomllib.loads((root / 'pyproject.toml').read_text())['project']['version']
    info = {'version': version, 'files': files, 'runtime_sha256': hashlib.sha256(canonical).hexdigest()}
    build = root / 'build.json'
    if build.is_symlink():
        raise ValueError('unexpected metadata symlink')
    if build.exists():
        metadata = json.loads(build.read_text())
        if metadata['version'] != version:
            raise ValueError('version mismatch')
        info['sha'] = metadata['revision']
    return info


if __name__ == '__main__':
    print(json.dumps(collect(Path.cwd()), sort_keys=True))
