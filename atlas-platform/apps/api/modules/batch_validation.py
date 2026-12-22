"""Streaming, non-executable scientific input checks for sealed Atlas batches."""
import csv
import hashlib
import json
import math
import re
import shlex
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Rule(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    required: list[str] = Field(default_factory=list)
    types: dict[str, Literal['number', 'integer', 'string', 'boolean']] = Field(default_factory=dict)
    units: dict[str, str] = Field(default_factory=dict)
    primary_key: str | None = Field(default=None, min_length=1)


class Invalid(Exception):
    def __init__(self, code, message, row=None, field=None):
        super().__init__(message)
        self.report = {'code': code, 'message': message}
        if row is not None:
            self.report['row'] = row
        if field is not None:
            self.report['field'] = field


def verify_bytes(item, path):
    if item.offset != item.size or not path.is_file() or path.stat().st_size != item.size:
        raise Invalid('incomplete', 'Uploaded size differs from the declared size')
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if digest != item.sha256:
        raise Invalid('checksum', 'SHA-256 mismatch, resubmit with a new batch key')


def _finite(value):
    try:
        return not isinstance(value, bool) and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _typed(value, kind):
    if kind == 'number':
        return _finite(value)
    if kind == 'integer':
        return re.fullmatch(r'[+-]?\d+', str(value)) is not None
    if kind == 'boolean':
        return isinstance(value, bool) or str(value).lower() in ('true', 'false')
    return isinstance(value, str)


def _matrix(rows, n):
    return isinstance(rows, list) and len(rows) == n and all(
        isinstance(v, list) and len(v) == 3 and all(_finite(x) for x in v) for v in rows)


def _configuration(record, row, kind):
    species = record.get('species', record.get('symbols'))
    if not isinstance(species, list) or not species or not all(isinstance(a, str) and a.strip() for a in species):
        raise Invalid('species', 'Expected a nonempty species or symbols array', row, 'species')
    if not _matrix(record.get('positions'), len(species)):
        raise Invalid('shape', 'Expected finite positions shaped atoms × 3', row, 'positions')
    if 'cell' in record and not _matrix(record['cell'], 3):
        raise Invalid('shape', 'Expected a finite 3 × 3 cell', row, 'cell')
    if kind == 'dft':
        if not _matrix(record.get('forces'), len(species)):
            raise Invalid('shape', 'Expected finite forces shaped atoms × 3', row, 'forces')
        if not _finite(record.get('energy')):
            raise Invalid('energy', 'Expected finite energy', row, 'energy')
        stress = record.get('stress')
        if stress is not None and not (_matrix(stress, 3) or (
                isinstance(stress, list) and len(stress) in (6, 9) and all(_finite(x) for x in stress))):
            raise Invalid('shape', 'Expected 6, 9 or 3 × 3 stress components', row, 'stress')
    return species


def _xyz(stream):
    """Read complete XYZ frames. Honor the declared property offsets in extended XYZ."""
    frame = 0
    for line in stream:
        if not line.strip():
            continue
        frame += 1
        if not line.strip().isdigit() or not 0 < int(line) <= 10_000_000:
            raise Invalid('atom_count', 'Invalid XYZ atom count', frame)
        count = int(line)
        comment = stream.readline()
        if not comment:
            raise Invalid('truncated', 'Missing XYZ comment', frame)
        attrs = dict(token.split('=', 1) for token in shlex.split(comment) if '=' in token) if '=' in comment else {}
        layout = attrs.get('Properties', 'species:S:1:pos:R:3').split(':')
        if len(layout) % 3:
            raise Invalid('layout', 'Malformed Properties declaration', frame)
        offsets, width = {}, 0
        for i in range(0, len(layout), 3):
            name, _, length = layout[i:i + 3]
            if not length.isdigit() or int(length) <= 0 or name in offsets:
                raise Invalid('layout', 'Invalid XYZ property', frame, name)
            offsets[name] = slice(width, width + int(length))
            width += int(length)
        if 'pos' not in offsets or 'species' not in offsets or offsets['species'].stop - offsets['species'].start != 1:
            raise Invalid('layout', 'Expected species and pos in Properties', frame)
        record = {'species': [], 'positions': []}
        if 'energy' in attrs:
            record['energy'] = attrs['energy']
        if 'Lattice' in attrs:
            cell = attrs['Lattice'].split()
            if len(cell) != 9 or not all(_finite(x) for x in cell):
                raise Invalid('cell', 'Invalid XYZ lattice', frame)
        if 'stress' in attrs:
            record['stress'] = attrs['stress'].split()
        if 'Time' in attrs or 'time' in attrs:
            record['time'] = attrs.get('Time', attrs.get('time'))
        for _ in range(count):
            cols = stream.readline().split()
            if len(cols) != width:
                raise Invalid('truncated', 'Missing or malformed XYZ atom row', frame)
            record['species'].append(cols[offsets['species']][0])
            record['positions'].append(cols[offsets['pos']])
            forces = offsets.get('forces', offsets.get('force'))
            if forces:
                record.setdefault('forces', []).append(cols[forces])
        yield record


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise Invalid('duplicate_field', 'Duplicate keys in JSON object')
    return obj


def _reject_constant(value):
    raise Invalid('nonfinite', f'Invalid JSON constant {value}')


def _records(path, suffix):
    if suffix == '.parquet':
        import pyarrow.parquet as pq
        with pq.ParquetFile(path) as table:
            if len(set(table.schema_arrow.names)) != len(table.schema_arrow.names):
                raise Invalid('duplicate_field', 'Duplicate Parquet fields')
            for batch in table.iter_batches(batch_size=1024):
                yield from batch.to_pylist()
        return
    with path.open(encoding='utf-8-sig', newline='') as stream:
        if suffix in ('.xyz', '.extxyz'):
            yield from _xyz(stream)
        elif suffix in ('.csv', '.tsv'):
            reader = csv.reader(stream, delimiter=',' if suffix == '.csv' else '\t', strict=True)
            fields = next(reader, [])
            if not fields or len(set(fields)) != len(fields) or any(not f.strip() or '\x00' in f for f in fields):
                raise Invalid('header', 'Missing, blank or duplicate column names')
            for i, values in enumerate(reader, 1):
                if len(fields) != len(values) or any('\x00' in v for v in values):
                    raise Invalid('columns', 'Malformed or inconsistent row width', i)
                yield dict(zip(fields, values))
        elif suffix == '.jsonl':
            for number, line in enumerate(stream, 1):
                try:
                    yield json.loads(line, object_pairs_hook=_unique, parse_constant=_reject_constant)
                except json.JSONDecodeError as exc:
                    raise Invalid('json', 'Malformed JSON record', number) from exc
        else:
            if path.stat().st_size > 64 * 1024 * 1024:
                raise Invalid('size', 'Use JSONL or Parquet for JSON larger than 64 MiB')
            obj = json.load(stream, object_pairs_hook=_unique, parse_constant=_reject_constant)
            yield from (obj if isinstance(obj, list) else [obj])


def inspect_file(item, path, rule, save_key):
    suffix = Path(item.path).suffix.lower()
    expected = item.requested_kind
    if suffix in ('.txt', '.md', '.markdown') and expected in ('attachment', 'auto'):
        with path.open(encoding='utf-8-sig') as stream:
            for text in iter(lambda: stream.read(65536), ''):
                if '\x00' in text:
                    raise Invalid('attachment', 'Binary content in text attachment')
        return 'attachment', 0
    if suffix not in ('.csv', '.tsv', '.parquet', '.jsonl', '.json', '.xyz', '.extxyz') or expected == 'attachment':
        raise Invalid('format', 'Unsupported data format or attachment type')
    kind, first_species, last_time, count = None, None, None, 0
    for count, record in enumerate(_records(path, suffix), 1):
        if not isinstance(record, dict) or not record:
            raise Invalid('record', 'Expected a nonempty object', count)
        inferred = 'table'
        if 'positions' in record and ('forces' in record or 'energy' in record):
            inferred = 'dft'
        elif suffix in ('.xyz', '.extxyz') or expected == 'trajectory':
            inferred = 'trajectory'
        if expected == 'dft':
            inferred = 'dft'
        if expected not in ('auto', inferred) or kind not in (None, inferred):
            raise Invalid('kind', 'Data kind differs from declaration or preceding records', count)
        kind = inferred
        if kind in ('trajectory', 'dft'):
            species = _configuration(record, count, kind)
            if kind == 'trajectory':
                if first_species is not None and species != first_species:
                    raise Invalid('topology', 'Species or atom order changed across frames', count)
                first_species = species
                if 'time' in record:
                    t = record['time']
                    if not _finite(t) or (last_time is not None and float(t) <= last_time):
                        raise Invalid('time', 'Expected finite increasing frame times', count, 'time')
                    last_time = float(t)
        for name in (*rule.required, *rule.types, *rule.units):
            if record.get(name) in (None, '') or (isinstance(record[name], str) and not record[name].strip()):
                raise Invalid('required', 'Missing required field', count, name)
        for name, dtype in rule.types.items():
            if not _typed(record[name], dtype):
                raise Invalid('type', f'Expected {dtype}', count, name)
        for name, unit in rule.units.items():
            supplied = record.get(name + '_unit', unit)
            if not unit.strip() or supplied != unit:
                raise Invalid('unit', 'Declared and observed units do not match', count, name)
        if rule.primary_key:
            key = record.get(rule.primary_key)
            if isinstance(key, bool) or not isinstance(key, (str, int)) or not str(key).strip():
                raise Invalid('primary_key', 'Expected nonempty identifier', count, rule.primary_key)
            save_key(str(key).strip(), count)
    if not count:
        raise Invalid('empty', 'No data records')
    return kind, count
