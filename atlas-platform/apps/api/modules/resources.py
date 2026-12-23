from fastapi import APIRouter, Depends, Request, HTTPException, File, UploadFile, Form
from sqlalchemy import select, text
from pathlib import Path
import uuid
from .literature import LiteratureService
from .polymer import PolymerService
from . import batches, jobs
from .bench import BenchService
from ..services import storage
from ..services.transfers import transfer, deliver


def router(api):
    r = APIRouter(prefix="/api/v1")
    Db = Depends(api.db_session)

    def read(module):
        def resource(request: Request, db=Db):
            api.authorize_module_read(db, request.headers.get("Authorization"), module)
            if module == "bench":
                return BenchService(db)
            if module == "polymer":
                return PolymerService(api.PolymerEngine)
            return LiteratureService(db)

        return Depends(resource)

    bench, lit, poly = map(read, ("bench", "literature", "polymer"))

    @r.get("/bench/matrix")
    def matrix(s=bench):
        return s.matrix()

    @r.get("/bench/figures/{fid}")
    def figure(fid: str, request: Request, db=Db):
        with transfer(
            api, db, request, "bench", "download", "figure", fid, fid
        ) as event:
            mime, content = storage.bench_media(api, db, fid)
            if isinstance(content, Path):
                return deliver(api, event, content, fid, mime, fid)
            return deliver(api, event, None, fid, mime, content=content)

    @r.get("/literature/search")
    @r.get("/catalog/literature")
    @r.get("/literature/papers")
    def papers(
        q: str = "",
        doi: str = "",
        author: str = "",
        year: str = "",
        source: str = "",
        category: str = "",
        limit: int = 20,
        offset: int = 0,
        title: str = "",
        kind: str = "",
        sort: str = "",
        s=lit,
    ):
        return s.papers(
            q, doi, author, year, source, category, limit, offset, title, kind, sort
        )

    @r.get("/literature/papers/{paper_id}")
    def paper(paper_id: str, s=lit):
        return s.paper(paper_id)

    @r.get("/literature/papers/{paper_id}/files")
    def papers_files(
        paper_id: str, s=lit, q: str = "", limit: int = 20, offset: int = 0
    ):
        data = s.files(paper_id, q, limit, offset)
        for row in data["items"]:
            p = storage.paper(
                api.STORAGE_ROOT, s.object(paper_id, row["id"])["object_key"]
            )
            row["available"] = p.is_file()
            if row["available"]:
                row["size"] = p.stat().st_size
        return data

    @r.get("/literature/{facet}")
    def facets(facet: str, q: str = "", limit: int = 20, offset: int = 0, s=lit):
        if facet not in ("years", "categories", "venues"):
            raise HTTPException(404, "筛选项不存在")
        return s.facet(facet, q, limit, offset)

    @r.get("/literature/papers/{paper_id}/download/{file_id}")
    def document(paper_id: str, file_id: str, request: Request, db=Db):
        with transfer(
            api, db, request, "literature", "download", "paper", paper_id, file_id
        ) as event:
            obj = LiteratureService(db).object(paper_id, file_id)
            path = storage.paper(api.STORAGE_ROOT, obj["object_key"])
            event.version = obj["object_key"].split("/")[0]
            resp = deliver(
                api,
                event,
                path,
                paper_id + "-" + Path(obj.get("filename") or path.name).name,
                obj["media_type"],
                obj["sha256"],
                obj["size"],
            )
            if not event.bytes:
                raise HTTPException(410, "文献文件为空，暂不可读")
            db.execute(
                text(
                    "update atlas_literature.files set size=:n,sha256=:h where id=:f and (size=0 or sha256 is null)"
                ),
                dict(n=event.bytes, h=event.sha256, f=file_id),
            )
            return resp

    @r.get("/catalog/polymer")
    @r.get("/polymer/search")
    @r.get("/polymer/datasets")
    def datasets(
        q: str = "",
        limit: int = 20,
        offset: int = 0,
        category: str = "",
        tag: str = "",
        status: str = "",
        sort: str = "",
        purpose: str = "",
        formats: bool = False,
        s=poly,
    ):
        return s.datasets(q, limit, offset, category, tag, status, sort, purpose, formats)

    @r.get("/polymer/datasets/{dataset_id}")
    def dataset(dataset_id: str, s=poly):
        return s.dataset(dataset_id)

    @r.get("/polymer/datasets/{dataset_id}/versions")
    @r.get("/polymer/datasets/{dataset_id}/versions/{version}")
    def versions(
        dataset_id: str,
        version: str = "",
        q: str = "",
        limit: int = 20,
        offset: int = 0,
        s=poly,
        db=Db,
    ):
        result = s.versions(dataset_id, q, limit, offset, version)
        s.add_uploaders(db, [result] if version else result["items"])
        return result

    @r.get("/polymer/versions/{vid}/diff")
    def diff(vid: str, q: str = "", limit: int = 20, offset: int = 0, s=poly):
        return s.diff(vid, q, limit, offset)

    @r.get("/polymer/entities")
    @r.get("/polymer/entities/{eid}")
    def entities(eid: str = "", q: str = "", limit: int = 20, offset: int = 0, s=poly):
        return s.entities(q, limit, offset, eid)

    @r.get("/polymer/datasets/{dataset_id}/files")
    def files(
        dataset_id: str,
        q: str = "",
        limit: int = 20,
        offset: int = 0,
        version: str = "",
        studio: bool = False,
        s=poly,
    ):
        return s.files(dataset_id, q, limit, offset, version, studio)

    @r.get("/polymer/files/{fid}")
    def file(fid: str, s=poly):
        return s.file(fid)

    @r.get("/polymer/files/{fid}/download")
    def archive(fid: str, request: Request, version: str = "", db=Db):
        with transfer(
            api, db, request, "polymer", "download", "dataset", fid, fid
        ) as event:
            f = PolymerService(api.PolymerEngine).file(fid, True, version)
            event.resource_id, event.version = f["dataset_id"], f["version"]
            path = storage.polymer_path(api.STORAGE_ROOT, f["storage_path"])
            return deliver(
                api,
                event,
                path,
                Path(f["path"]).name,
                f["media_type"],
                f["sha256"],
                f["size"],
            )

    @r.get("/polymer/files/{fid}/preview")
    def preview(
        fid: str,
        request: Request,
        version: str = "",
        offset: int = 0,
        column: int | None = None,
        db=Db,
    ):
        with transfer(
            api,
            db,
            request,
            "polymer",
            "download",
            "preview" if column is None else "preview_cell",
            fid,
            fid,
        ) as event:
            f = PolymerService(api.PolymerEngine).file(fid, True, version)
            event.resource_id, event.version = f["dataset_id"], f["version"]
            if column is not None and not version:
                raise HTTPException(422, "读取全文必须指定版本")
            path = storage.polymer_path(api.STORAGE_ROOT, f["storage_path"])
            storage.inspect(path, f["sha256"], f["size"])
            content = storage.preview(path, offset, f["path"], column)
            return deliver(
                api, event, None, "sample", "application/json", content=content
            )

    def save(module, kind, resource, request, file, db, strict):
        ident = uuid.uuid4().hex
        with transfer(api, db, request, module, "upload", kind, resource) as event:
            if len(resource) > 200 or len(kind) > 80:
                raise HTTPException(422, "资源名称超长")
            if strict or (
                api.PolymerEngine is not None
                and module == "polymer"
                and kind == "dataset"
            ):
                d = PolymerService(api.PolymerEngine).dataset(resource)
                event.resource_id, event.version = d["id"], d["version"]
            try:
                path, size, sha = storage.store(api.STORAGE_ROOT, ident, file.file)
                name = Path(file.filename or "upload.bin").name[:512]
                obj = api.StoredFile(
                    id=ident,
                    module=module,
                    resource_type=kind,
                    resource_id=event.resource_id,
                    original_name=name,
                    object_key=str(path.relative_to(api.STORAGE_ROOT)),
                    media_type="application/octet-stream",
                    size=size,
                    sha256=sha,
                    created_by=event.user_id,
                )
                db.add(obj)
                db.flush()
                event.file_id, event.bytes, event.sha256 = ident, size, sha
                db.flush()
                return dict(
                    file_id=ident, name=name, size=size, sha256=sha, status="completed"
                )
            except Exception:
                for suffix in ("", ".part"):
                    (api.STORAGE_ROOT / "incoming" / (ident + suffix)).unlink(
                        missing_ok=True
                    )
                raise

    @r.post("/polymer/uploads", status_code=201)
    def upload_dataset(
        request: Request,
        dataset_id: str = Form(...),
        file: UploadFile = File(...),
        db=Db,
    ):
        return save("polymer", "dataset", dataset_id, request, file, db, True)

    @r.post("/data/{module}/{resource_type}/{resource_id}", status_code=201)
    def upload(
        module: str,
        resource_type: str,
        resource_id: str,
        request: Request,
        file: UploadFile = File(...),
        db=Db,
    ):
        return save(module, resource_type, resource_id, request, file, db, False)

    @r.get("/files/{file_id}")
    def stored(file_id: str, request: Request, db=Db):
        obj = db.get(api.StoredFile, file_id)
        with transfer(
            api,
            db,
            request,
            obj.module if obj else "unknown",
            "download",
            obj.resource_type if obj else "file",
            obj.resource_id if obj else file_id,
            file_id,
        ) as event:
            if not obj:
                raise HTTPException(404, "文件不存在")
            if event.user_id != obj.created_by:
                raise HTTPException(403, "仅上传者可获取此暂存文件")
            event.file_id = obj.id
            event.version = db.scalar(
                select(api.TransferEvent.version).where(
                    api.TransferEvent.file_id == obj.id,
                    api.TransferEvent.operation == "upload",
                )
            )
            return deliver(
                api,
                event,
                storage.safe(api.STORAGE_ROOT, obj.object_key),
                obj.original_name,
                obj.media_type,
                obj.sha256,
                obj.size,
            )

    jobs.attach(r, api)
    batches.attach(r, api)
    return r
