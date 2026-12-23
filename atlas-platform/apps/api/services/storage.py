"""Immutable managed objects and explicitly allowlisted read-only sources."""

import json

import hashlib
import os
import sqlite3
import re
from pathlib import Path
from fastapi import HTTPException


def safe(root, name):
    if not root or not name or Path(name).is_absolute() or ".." in Path(name).parts:
        raise HTTPException(410, "文件对象不可用")
    p = Path(root)
    for part in Path(name).parts:
        p = p / part
        if p.is_symlink():
            raise HTTPException(410, "文件路径不可用")
    return p


def legacy(module, name):
    if module == "polymer" and not name.startswith("archive/"):
        raise HTTPException(410, "归档对象不可用")
    return safe(os.getenv(f"LEGACY_{module.upper()}_ROOT"), name)


def polymer_path(root, name):
    if re.fullmatch(r"incoming/[a-f0-9]{32}", name):
        return safe(root, name)
    return legacy("polymer", name)


def inspect(path, expected=None, size=None):
    try:
        if not path.is_file():
            raise HTTPException(410, "文件已缺失")
        actual = path.stat().st_size
        with path.open("rb") as src:
            sha = hashlib.file_digest(src, "sha256").hexdigest()
    except OSError:
        raise HTTPException(410, "文件当前不可读")
    if (expected and sha != expected) or (size is not None and size != actual):
        raise HTTPException(409, "文件校验不一致，已阻止传输")
    return actual, sha


def store(root, ident, src):
    target = safe(root, "incoming/" + ident)
    target.parent.mkdir(exist_ok=True)
    with target.with_suffix(".part").open("xb") as dest:
        digest = hashlib.sha256()
        while chunk := src.read(1024 * 1024):
            digest.update(chunk)
            dest.write(chunk)
        size = dest.tell()
    if not size:
        raise HTTPException(422, "不能上传空文件")
    target.with_suffix(".part").replace(target)
    return target, size, digest.hexdigest()


def figure(name):
    if not re.fullmatch("[0-9a-f]{64}", name):
        raise HTTPException(404, "无此题图")
    db = sqlite3.connect(
        "file:" + os.environ["LEGACY_BENCH_DB"] + "?mode=ro&immutable=1", uri=True
    )
    try:
        row = db.execute("select mime,data from images where id=?", (name,)).fetchone()
        if not row:
            raise HTTPException(410, "题图缺失")
        return row
    finally:
        db.close()


def preview(path, offset, original_name=None, column=None):
    """Zero-based logical records. Summary and detail use the same parser."""
    import csv, json, itertools

    suffix = Path(original_name or path).suffix.lower()
    if not 0 <= offset <= (10019 if column is not None else 10000):
        raise HTTPException(422, "预览行号超出范围")
    stop = offset + (1 if column is not None else 21)
    try:
        if not path.is_file():
            raise HTTPException(410, "文件已缺失")
        if suffix == ".parquet":
            import pyarrow.parquet as pq

            with pq.ParquetFile(path) as table:
                names = table.schema_arrow.names[:32]

                def rows():
                    # Index by position. Name-based mapping loses duplicate fields.
                    for batch in table.iter_batches(
                        batch_size=32,
                        columns=names
                        if len(set(table.schema_arrow.names))
                        == len(table.schema_arrow.names)
                        else None,
                        use_threads=False,
                    ):
                        for i in range(batch.num_rows):
                            yield [
                                batch.column(j)[i].as_py() for j in range(len(names))
                            ]

                values = list(itertools.islice(rows(), offset, stop))
        elif suffix in (".csv", ".tsv"):
            with path.open(encoding="utf-8-sig", newline="") as f:
                reader = csv.reader(
                    f, delimiter="\t" if suffix == ".tsv" else ",", strict=True
                )
                names = next(reader, [])[:32]
                values = list(itertools.islice(reader, offset, stop))
        else:
            raise HTTPException(422, "数据工作台支持 CSV、TSV 和 Parquet")

        def as_text(x):
            if x is None or isinstance(x, bool):
                return x
            return str(x)

        rows = [
            [as_text(row[i]) if i < len(row) else None for i in range(len(names))]
            for row in values[:20]
        ]
        if column is not None:
            if not rows or not 0 <= column < len(names):
                raise HTTPException(404, "单元格不存在")
            data = dict(offset=offset, column=column, value=rows[0][column])
        else:
            data = dict(
                columns=names,
                rows=[
                    [x[:500] if isinstance(x, str) else x for x in row] for row in rows
                ],
                truncated=[
                    [isinstance(x, str) and len(x) > 500 for x in row] for row in rows
                ],
                more=len(values) > 20 and offset < 10000,
                offset=offset,
            )
        return json.dumps(data, ensure_ascii=False).encode()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "该表格暂时无法解析，可下载后核对")


def paper(root, name):
    if re.fullmatch(r"incoming/[a-f0-9]{32}", name):
        return safe(root, name)
    return legacy("literature", name)


def bench_media(api, db, h):
    from sqlalchemy import text

    row = db.execute(
        text("select * from atlas_bench.media where id=:h"), dict(h=h)
    ).first()
    if row:
        if not db.scalar(
            text(
                "select 1 from atlas_bench.live_questions where assets @> cast(:a as jsonb) limit 1"
            ),
            dict(
                a=json.dumps(
                    ["/media/" + h + (".png" if row.mime == "image/png" else ".jpg")]
                )
            ),
        ):
            raise HTTPException(404, "题图不存在")
        path = safe(api.STORAGE_ROOT, "incoming/" + row.file_id)
        inspect(path, h, row.size)
        return row.mime, path
    return figure(h)
