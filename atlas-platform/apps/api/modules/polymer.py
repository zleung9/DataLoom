"""Read queries against atlas_polymer. Never serialize source paths."""

import hashlib
import re
import unicodedata
from fastapi import HTTPException
from sqlalchemy import text
from .common import page, one, pattern

PURPOSES = ("预训练", "后训练", "结构化")
FIELDS = "id,slug,name,subtitle,description,status,version,category,tags,file_count,total_bytes,updated_at,license,owner"
FILES = "f.id,f.dataset_id,f.path,f.size,f.sha256,f.media_type,f.modified_at,v.version,v.id as version_id"
JOIN = """ live_files f join version_files vf on vf.file_id=f.id
 join live_versions v on v.id=vf.version_id and v.dataset_id=f.dataset_id """


class PolymerService:
    def __init__(self, engine):
        if engine is None:
            raise HTTPException(503, "高分子数据库未配置")
        self.engine = engine

    def datasets(
        self, q="", limit=20, offset=0, category="", tag="", status="", sort="", purpose="", formats=False
    ):
        where = " where concat_ws(' ',id,slug,name,subtitle,description,category,tags::text) ilike :q"
        if purpose:
            if purpose not in PURPOSES:
                raise HTTPException(422, "未知数据分类")
            where += " and jsonb_exists(cast(tags as jsonb),:purpose)"
        if category:
            where += " and category=:category"
        if tag:
            where += " and jsonb_exists(cast(tags as jsonb),:tag)"
        if status:
            where += " and status=:status"
        order = {
            "size": "total_bytes desc,id",
            "name": "name,id",
            "files": "file_count desc,id",
        }.get(sort, "updated_at desc,id")
        with self.engine.connect() as c:
            data = page(
                c,
                f"select {FIELDS} from live_datasets" + where,
                order,
                dict(q=pattern(q), category=category, tag=tag, status=status, purpose=purpose),
                limit,
                offset,
            )
            if formats and data["items"]:
                # Only inspect paths in the current published version of the page.
                by_id = {item["id"]: item for item in data["items"]}
                for row in c.execute(text("""select d.id, array_agg(distinct upper(
                    substring(f.path from '[.]([a-zA-Z0-9]{1,10})$'))) as extensions
                    from live_datasets d join live_versions v on v.dataset_id=d.id and v.version=d.version
                    join version_files vf on vf.version_id=v.id
                    join live_files f on f.id=vf.file_id and f.dataset_id=d.id
                    where d.id=any(:ids) group by d.id"""), dict(ids=list(by_id))):
                    by_id[row.id]["formats"] = sorted(x for x in row.extensions if x)
            rows = c.execute(text("select category,tags,status from live_datasets")).all()
            data.update(
                categories=sorted({r.category for r in rows if r.category}),
                tags=sorted({t for r in rows for t in (r.tags or [])}),
                statuses=sorted({r.status for r in rows}),
            )
            return data

    def dataset(self, dataset_id):
        with self.engine.connect() as c:
            d = one(
                c,
                f"select {FIELDS},overview_markdown from live_datasets where id=:d or slug=:d",
                d=dataset_id,
            )
            d["related"] = [
                dict(x)
                for x in c.execute(
                    text(
                        "select id,name,slug from live_datasets where category=:cat and id<>:d order by name limit 6"
                    ),
                    dict(cat=d["category"], d=d["id"]),
                ).mappings()
            ]
            return d

    def versions(self, d, q, limit, offset, version=""):
        d = self.dataset(d)["id"]
        with self.engine.connect() as c:
            sql = "select id,dataset_id,version,message,created_at,file_count,total_bytes from live_versions where dataset_id=:d"
            if version:
                return one(c, sql + " and version=:v", d=d, v=version)
            return page(
                c,
                sql + " and concat_ws(' ',message,version) ilike :q",
                "created_at desc,id",
                dict(d=d, q=pattern(q)),
                limit,
                offset,
            )

    def add_uploaders(self, db, versions):
        """Only consider records tied to this exact published version."""
        if not versions:
            return
        args = {
            "d": versions[0]["dataset_id"],
            "versions": [v["version"] for v in versions],
        }
        owners = {v: set() for v in args["versions"]}
        with self.engine.connect() as c:
            for row in c.execute(
                text("""select published_version as v,owner_id from portal_batches
                where dataset_id=:d and published_version=any(:versions)"""),
                args,
            ):
                owners[row.v].add(row.owner_id)
            missing = [v for v, ids in owners.items() if not ids]
            if missing:
                for row in db.execute(
                    text("""select result->>'version' as v,owner_id from transfer_jobs
                    where state='published' and module='polymer' and kind='upload'
                    and result->>'resource_id'=:d and result->>'version'=any(:versions)"""),
                    dict(args, versions=missing),
                ):
                    owners[row.v].add(row.owner_id)
            # Inherited files do not identify the author of an appended version.
            # Use only managed files making their first appearance in this release.
            if any(not ids for ids in owners.values()):
                files = {}
                for row in c.execute(
                    text("""select v.version,substring(f.storage_path from 10) as fid from live_versions v
                    join version_files vf on vf.version_id=v.id join live_files f on f.id=vf.file_id and f.dataset_id=v.dataset_id
                    where v.dataset_id=:d and v.version=any(:versions) and f.storage_path ~ '^incoming/[a-f0-9]{32}$'
                    and not exists(select 1 from version_files prev join live_versions old on old.id=prev.version_id
                        where prev.file_id=f.id and old.dataset_id=v.dataset_id and old.created_at<v.created_at)"""),
                    args,
                ):
                    if not owners[row.version]:
                        files.setdefault(row.fid, set()).add(row.version)
                if files:
                    for row in db.execute(
                        text(
                            "select id,created_by from files where module='polymer' and id=any(:ids)"
                        ),
                        dict(ids=list(files)),
                    ):
                        for v in files[row.id]:
                            owners[v].add(row.created_by)
        ids = list(set().union(*owners.values()))
        users = (
            {
                row.id: row.username
                for row in db.execute(
                    text(
                        "select id,username from users where id=any(:ids) and is_active"
                    ),
                    dict(ids=ids),
                )
            }
            if ids
            else {}
        )
        for v in versions:
            authors = owners[v["version"]]
            name = users.get(next(iter(authors))) if len(authors) == 1 else None
            if not name or re.search(r"[@/\\]|^[a-f0-9-]{32,}$", name, re.I):
                name = "账户不可用" if len(authors) == 1 else "未记录（历史归档）"
            v["uploader"] = name

    def diff(self, vid, q, limit, offset):
        with self.engine.connect() as c:
            obj = one(
                c,
                "select dataset_id,version,created_at from live_versions where id=:id",
                id=vid,
            )
            before = c.execute(
                text(
                    "select id,version from live_versions where dataset_id=:d and created_at<:ts order by created_at desc limit 1"
                ),
                dict(d=obj["dataset_id"], ts=obj["created_at"]),
            ).first()
            sql = """with a as (select f.* from live_files f join version_files vf on vf.file_id=f.id where version_id=:prev),
             b as (select f.* from live_files f join version_files vf on vf.file_id=f.id where version_id=:v)
             select coalesce(a.path,b.path) as path,a.size as old_size,b.size as new_size,
             case when a.id is null then '新增' when b.id is null then '移除' else '修改' end as change
             from a full outer join b using(path) where coalesce(a.path,b.path) ilike :q and
             (a.id is null or b.id is null or a.size<>b.size or a.sha256 is distinct from b.sha256
              or (a.sha256 is null and a.id<>b.id))"""
            return dict(
                page(
                    c,
                    sql,
                    "path",
                    dict(v=vid, prev=before.id if before else None, q=pattern(q)),
                    limit,
                    offset,
                ),
                previous=before.version if before else None,
                version=obj["version"],
            )

    def files(self, d, q="", limit=20, offset=0, version="", studio=False):
        info = self.dataset(d)
        with self.engine.connect() as c:
            v = one(
                c,
                "select id from live_versions where dataset_id=:d and version=:v",
                d=info["id"],
                v=version or info["version"],
            )
            sql = f"select {FILES} from {JOIN} where v.id=:v and f.path ilike :q"
            if studio:
                sql += " and f.path ~* '[.](csv|tsv|parquet)$'"
            return page(
                c, sql, "f.path,f.id", dict(v=v["id"], q=pattern(q)), limit, offset
            )

    def file(self, f, private=False, version=""):
        extra = ",f.storage_path" if private else ""
        where = " where f.id=:f" + (" and v.version=:v" if version else "")
        with self.engine.connect() as c:
            return one(
                c,
                f"select {FILES}{extra} from {JOIN} {where} order by v.created_at desc limit 1",
                f=f,
                v=version,
            )

    def entities(self, q, limit, offset, eid=""):
        with self.engine.connect() as c:
            if eid:
                data = page(
                    c,
                    """select e.entity_id,e.row_number,e.property_key,e.basis,f.id as file_id,f.path,d.name,d.slug
                  from entity_evidence e join live_files f on f.id=e.file_id join live_datasets d on d.id=f.dataset_id
                  where e.entity_id=:e and f.path ilike :q""",
                    "f.path,e.row_number",
                    dict(e=eid, q=pattern(q)),
                    limit,
                    offset,
                )
                data.update(
                    one(
                        c,
                        "select label,role from live_terms where entity_id=:e limit 1",
                        e=eid,
                    )
                )
                return data
            folded = " ".join(unicodedata.normalize("NFKC", q).casefold().split())
            if not folded:
                raise HTTPException(422, "请输入聚合物名称或结构")

            def digest(value):
                return hashlib.sha256(value.encode()).hexdigest()

            prefix = folded.encode()[:96].hex()
            where = "term_key in (:name,:structure)"
            if len(folded.encode()) <= 96:
                where += " or (prefix>=:lo and prefix<:hi)"
            return page(
                c,
                f"""select entity_id,min(label) as label,count(distinct file_id) as files,
              min(case when term_key in (:name,:structure) then 0 else 1 end) as priority
              from live_terms where {where} group by entity_id""",
                "priority,label,entity_id",
                dict(
                    name=digest("n:" + folded),
                    structure=digest("s:" + q.strip()),
                    lo=prefix,
                    hi=prefix + "g",
                ),
                limit,
                offset,
            )
