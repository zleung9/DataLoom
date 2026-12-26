"""PostgreSQL queue. Row locks release on worker loss; ZIPs are atomically replaced."""

import hashlib
import io
import json
import re
import shutil
import zipfile

from fastapi import HTTPException
from sqlalchemy import text

from apps.api import main as api
from apps.api.modules import batches, jobs, publication
from apps.api.modules.common import one
from apps.api.modules.ingest import obj, require
from apps.api.services import storage
from apps.worker import enrich


def pack(db, j, z):
    m = j["module"]
    s = j["spec"]
    names = set()

    def put(name, data, expected=None, length=None):
        name = batches.clean_path(name)
        require(name not in names, "重复导出路径 " + name)
        names.add(name)
        if isinstance(data, bytes):
            source = io.BytesIO(data)
        else:
            require(data.is_file(), "归档缺少文件 " + name, 410)
            source = data.open("rb")
        h = hashlib.sha256()
        n = 0
        with source, z.open(name, "w", force_zip64=True) as out:
            while b := source.read(1024 * 1024):
                if n % (32 * 1024**2) == 0:
                    require(
                        shutil.disk_usage(api.STORAGE_ROOT).free > 2 * 1024**3,
                        "存储余量不足，建议缩小范围",
                        507,
                    )
                n += len(b)
                h.update(b)
                out.write(b)
        require(
            (not expected or h.hexdigest() == expected)
            and (length is None or length == n),
            name + " 校验失败",
            409,
        )

    def encode(r):
        return json.dumps(r, ensure_ascii=False).encode() + b"\n"

    for item in s["resources"]:
        d = item["id"]
        v = item["version"]
        root = d + "/"
        if m == "literature":
            paper = one(
                db,
                "select id,title,doi,authors,abstract,source,metadata from atlas_literature.live_papers where id=:d",
                d=d,
            )
            put(root + "metadata.json", encode(paper))
            for f in db.execute(
                text("select * from atlas_literature.live_files where paper_id=:d"),
                dict(d=d),
            ):
                pdf = f.media_type == "application/pdf"
                if pdf and not s["include_pdf"]:
                    continue
                put(
                    root + (f.filename or ("paper.pdf" if pdf else "article.md")),
                    storage.paper(api.STORAGE_ROOT, f.object_key),
                    f.sha256,
                    f.size or None,
                )
        elif m == "polymer":
            require(v, "请指定数据集版本")
            with api.PolymerEngine.connect() as c:
                row = one(
                    c,
                    """select v.id,v.version,d.name,d.description,d.category,d.tags,v.message from live_versions v join live_datasets d on d.id=v.dataset_id where (d.id=:d or d.slug=:d) and v.version=:v""",
                    d=d,
                    v=v,
                )
                root = d + "/v" + v + "/"
                put(root + "metadata.json", encode(row))
                for f in c.execute(
                    text(
                        "select f.* from live_files f join version_files vf on f.id=vf.file_id where vf.version_id=:v order by f.path"
                    ),
                    dict(v=row["id"]),
                ):
                    put(
                        root + "files/" + f.path,
                        storage.polymer_path(api.STORAGE_ROOT, f.storage_path),
                        f.sha256,
                        f.size,
                    )
        else:
            ds = one(
                db,
                "select id as dataset_id,version,name,description,metric from atlas_bench.live_datasets where id=:d",
                d=d,
            )
            require(
                (not ds["version"] and not v) or v == ds["version"],
                "评测集版本不匹配",
                409,
            )
            put(root + "metadata.json", encode(ds))
            lines = []
            for q in db.execute(
                text(
                    "select * from atlas_bench.live_questions where dataset_id=:d order by position,question_id"
                ),
                dict(d=d),
            ).mappings():
                r = {
                    k: (val if val is not None else "")
                    for k, val in q.items()
                    if k not in ("dataset_id", "position")
                }
                assets = []
                for a in q["assets"] or []:
                    match = re.match(r"^/media/([a-f0-9]{64})", a)
                    require(match, "无法解析历史题图引用")
                    h = match[1]
                    mime, data = storage.bench_media(api, db, h)
                    name = "images/" + h + (".png" if mime == "image/png" else ".jpg")
                    if root + name not in names:
                        put(root + name, data, h)
                    assets.append(name)
                r["assets"] = assets
                lines.append(encode(r))
            put(root + "questions.jsonl", b"".join(lines))
            if s["include_results"]:
                lines = []
                for r in db.execute(
                    text(
                        "select question_id,model_id,answer,reasoning,verdict,score,basis from atlas_bench.live_results where dataset_id=:d order by model_id,question_id"
                    ),
                    dict(d=d),
                ).mappings():
                    row = dict(r)
                    if ds["version"] and row["score"] is not None:
                        row["score"] = float(row["score"])
                    lines.append(encode(row))
                if lines:
                    put(root + "results.jsonl", b"".join(lines))
    return len(names)


def once():
    with api.SessionLocal.begin() as db:
        row = (
            db.execute(
                text("""select * from transfer_jobs where state='queued'
          order by created_at limit 1 for update skip locked""")
            )
            .mappings()
            .first()
        )
        if not row:
            return False
        j = dict(row)
        jid = j["id"]
        p = storage.safe(api.STORAGE_ROOT, "incoming/" + jid + ".zip")
        partial = p.with_suffix(".tmp")
        try:
            user = db.get(api.User, j["owner_id"])
            require(
                user
                and user.is_active
                and not user.must_change_passphrase
                and "download" in api.module_scopes(db, user, j["module"]),
                "下载权限已变更",
                403,
            )
            publication.exportable(api, db, j)
            p.parent.mkdir(exist_ok=True)
            with db.begin_nested(), zipfile.ZipFile(partial, "w", allowZip64=True) as z:
                count = pack(db, j, z)
            n, h = storage.inspect(partial)
            partial.replace(p)
            a = j["spec"]["resources"][0]
            j["result"] = dict(
                size=n, sha256=h, files=count, resource_id=a["id"], version=a["version"]
            )
            jobs.save(db, j, "ready")
        except Exception as exc:
            print("export", jid, type(exc).__name__, flush=True)
            partial.unlink(missing_ok=True)
            jobs.save(
                db,
                j,
                "failed",
                exc.detail
                if isinstance(exc, HTTPException)
                else "导出未完成，请检查文件或重新提交",
            )
        try:
            with db.begin_nested():
                db.execute(
                    text("""update transfer_events set status=:state,bytes=:n,sha256=:h,error=:error,completed_at=now()
            where external_id=:id and resource_type='job-export' and status='queued'"""),
                    dict(
                        id=jid,
                        state="completed" if j["state"] == "ready" else "failed",
                        n=j["result"].get("size", 0),
                        h=j["result"].get("sha256"),
                        error=j["error"],
                    ),
                )
        except Exception:
            # Audit bookkeeping must not abort the export job or stall the queue.
            print("queue-event", jid, flush=True)
        return True


def cleanup():
    with api.SessionLocal.begin() as db:
        for row in db.execute(
            text("""select * from transfer_jobs where
            (kind='export' and state in ('ready','failed') and updated_at<now()-interval '24 hours')
            or (kind='upload' and (state='cancelled' and not exists(select from dl_events where job=transfer_jobs.id and action in ('validate','submit','edit','cancel')) or
            (state in ('uploading','uploaded','invalid') and updated_at<now()-interval '7 days')))
            limit 50 for update skip locked""")
        ).mappings():
            j = dict(row)
            if j["kind"] == "export":
                storage.safe(api.STORAGE_ROOT, "incoming/" + j["id"] + ".zip").unlink(
                    missing_ok=True
                )
            else:
                if j["module"] == "polymer":
                    with api.PolymerEngine.connect() as c:
                        if c.scalar(
                            text(
                                "select 1 from portal_batches where id=:id and published_version is not null"
                            ),
                            dict(id=j["id"]),
                        ):
                            jobs.save(
                                db, j, "publishing", "已有版本，请重试发布以同步状态"
                            )
                            continue
                for f in j["spec"]["files"]:
                    # A legacy staging object or another manifest may still own these bytes.
                    args = dict(
                        fid=f["file_id"], path="incoming/" + f["file_id"], jid=j["id"]
                    )
                    if db.scalar(
                        text("""select exists(select from files where id=:fid)
                        or exists(select from atlas_literature.files where object_key=:path)
                        or exists(select from atlas_bench.media where file_id=:fid)
                        or exists(select from transfer_jobs where id<>:jid and kind='upload'
                          and spec->'files' @> jsonb_build_array(jsonb_build_object('file_id',cast(:fid as text))))"""),
                        args,
                    ):
                        continue
                    if j["module"] == "polymer":
                        with api.PolymerEngine.connect() as c:
                            if c.scalar(
                                text(
                                    "select 1 from files where storage_path=:path limit 1"
                                ),
                                args,
                            ):
                                continue
                    obj(api, f).unlink(missing_ok=True)
            jobs.save(db, j, "expired", j["state"])
        db.execute(
            text(
                "update transfer_events set status='failed',error='interrupted',completed_at=now() where status='started' and started_at<now()-interval '24 hours'"
            )
        )


if __name__ == "__main__":
    import signal
    from threading import Event, Thread

    from apps.worker.feedback import enabled, loop

    print(
        "DataLoom worker",
        api.app.version,
        api.REVISION,
        "GitHub enabled",
        enabled(),
        flush=True,
    )
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    feedback = Thread(target=loop, args=(api.SessionLocal, stop))
    feedback.start()
    while not stop.is_set():
        try:
            publication.reconcile(api)
            with api.SessionLocal.begin() as db:
                publication.once(api, db)
            enrich.once(api)
            cleanup()
            if not once():
                stop.wait(2)
        except Exception as exc:
            print("queue", type(exc).__name__, flush=True)
            stop.wait(10)
    feedback.join()
