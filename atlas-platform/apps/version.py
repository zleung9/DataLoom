"""Build metadata for both the service and the worker. No Git runtime dependency."""
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METADATA = ROOT / 'build.json'


def validate(version, revision):
    if not re.fullmatch(r'(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}', version):
        raise ValueError('invalid project version')
    if revision != 'development' and not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('expected a full commit id')
    return version, revision


def project_version():
    with (ROOT / 'pyproject.toml').open('rb') as stream:
        return tomllib.load(stream)['project']['version']


if __name__ == '__main__':
    version, revision = validate(project_version(), sys.argv[1])
    METADATA.write_text(json.dumps(dict(version=version, revision=revision)) + '\n')
elif METADATA.exists():
    VERSION, REVISION = validate(**json.loads(METADATA.read_text()))
    if VERSION != project_version():
        raise ValueError('stale build metadata')
else:
    VERSION, REVISION = validate(project_version(), 'development')
