"""Validate and release into the same catalog tables the readers query."""

import json, re
from pathlib import Path
from fastapi import HTTPException
from sqlalchemy import text
from . import batches
from .polymer import PURPOSES
from ..services import pdfmeta, storage


def require(ok, message, code=422):
    if not ok:
        raise HTTPException(code, message)


def obj(api, f):
    return storage.safe(api.STORAGE_ROOT, "incoming/" + f["file_id"])


def check(api, f):
    try:
        storage.inspect(obj(api, f), f["sha256"], f["size"])
    except HTTPException as exc:
        raise HTTPException(exc.status_code, f["path"] + " · " + exc.detail) from None


def read_file(api, f):
    require(f["size"] <= 32 * 1024**2, f["path"] + " 超过文本限制 32 MiB")
    try:
        return obj(api, f).read_text(encoding="utf-8-sig")
    except UnicodeError:
        raise HTTPException(422, f["path"] + " 需要 UTF-8") from None


def image(api, f):
    with obj(api, f).open("rb") as stream:
        head = stream.read(24)
    ext = Path(f["path"]).suffix.lower()
    if ext == ".png" and head.startswith(b"\x89PNG\r\n\x1a\n") and b"IHDR" in head:
        return "image/png"
    if ext in (".jpg", ".jpeg") and head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise HTTPException(422, f["path"] + " 需要 PNG 或 JPEG 图片")


def field(d, k, required=False, n=500):
    a = d.get(k, "")
    require(
        isinstance(a, str)
        and len(a) <= n
        and (not required or a.strip())
        and "\x00" not in a,
        f"{k} 需要有效文本，最多 {n} 字符",
    )
    return a.strip()


def strings(d, k):
    a = d.get(k, [])
    require(
        isinstance(a, list) and all(isinstance(x, str) and x.strip() for x in a),
        k + " 需要字符串数组",
    )
    return a


def lock(db, name):
    db.execute(text("select pg_advisory_xact_lock(hashtext(:name))"), dict(name=name))


def literature_tags(db, submitted, prior=None):
    """Return the single enabled category tag, or reject an invalid choice."""
    prior = prior or {}
    tags = strings({"tags": submitted}, "tags") if submitted else []
    if not tags:
        # A revision keeps the tag recorded when the paper was first uploaded.
        tags = prior.get("tags") or (
            [prior["category"]] if prior.get("category") else []
        )
        require(tags, "请选择归类标签")
        return list(tags)[:1]
    require(len(tags) == 1, "归类标签只能选择一个")
    row = db.execute(
        text(
            "select name from dl_resource_tags where module='literature' and enabled=:on and name=:name"
        ),
        dict(on=True, name=tags[0]),
    ).first()
    require(row, "标签无效或已停用")
    return [row[0]]


def merge_literature_metadata(m, detected, prior=None):
    """Fill blank bibliographic fields from local detection, never replacing input."""
    prior = prior or {}
    title = field(m, "title", n=2000) or detected.get("title", "")
    require(title, "需要题目")
    doi = (
        field(m, "doi")
        or detected.get("doi", "")
        or prior.get("doi", "")
    )
    submitted = strings(m, "authors") if m.get("authors") else []
    authors = submitted or detected.get("authors") or prior.get("authors") or []
    year = str(m.get("year") or detected.get("year") or "")
    venue = (
        field(m, "venue")
        or detected.get("venue", "")
        or prior.get("venue", "")
    )
    return dict(title=title, doi=doi, authors=authors, year=year, venue=venue)


def literature(api, db, j, write):
    s = j["spec"]
    m = s["metadata"]
    files = s["files"]
    require(len(files) <= 100, "每篇不超过 100 个文件")
    revise = bool(s["target"] and s.get("edition"))
    attach = bool(s["target"]) and not revise
    require(not (attach and m), "补充附件不修改原题录，请移除 metadata")
    pid = s["target"] or j["id"]
    if write:
        lock(db, "paper-release")
    if revise:
        require(
            db.scalar(
                text(
                    "select 1 from transfer_jobs where id=:p and owner_id=:u and module='literature' and state='published'"
                ),
                dict(p=pid, u=j["owner_id"]),
            ),
            "仅作者可更新文献",
            403,
        )
        latest = db.scalar(
            text(
                "select id from transfer_jobs where module='literature' and result->>'resource_id'=:p and state='published' and kind='upload' order by updated_at desc limit 1"
            ),
            dict(p=pid),
        )
        require(latest == s["base_version"], "基础版本已变化，请刷新", 409)
    old = {}
    if attach:
        paper = db.execute(
            text("select metadata from atlas_literature.papers where id=:p"),
            dict(p=pid),
        ).first()
        require(paper, "补充附件需要已发布的文献", 404)
        old = {
            x.filename
            or (
                "paper.pdf" if x.media_type == "application/pdf" else "article.md"
            ): x.media_type
            for x in db.execute(
                text(
                    "select filename,media_type from atlas_literature.live_files where paper_id=:p"
                ),
                dict(p=pid),
            )
        }
        require(len(old) + len(files) <= 100, "附件数超限")
    pdf = None
    pdf_bytes = b""
    md = None
    for f in files:
        name = f["path"]
        require(name not in old, name + " 已存在，不能覆盖", 409)
        if name.lower().endswith(".pdf"):
            require(not pdf and not attach, "新建只接受一份 PDF，补充附件不能替换原文")
            pdf_bytes = obj(api, f).read_bytes()
            require(pdf_bytes[:5] == b"%PDF-", name + " PDF 文件头错误")
            require(b"%%EOF" in pdf_bytes[-2048:], name + " PDF 不完整")
            pdf = f
            f["mime"] = "application/pdf"
        elif name.lower().endswith(".md"):
            require(
                md is None and "text/markdown" not in old.values(),
                "已有 Markdown，不能覆盖",
                409,
            )
            md = read_file(api, f)
            require(md.strip(), name + " 正文为空")
            f["mime"] = "text/markdown"
        else:
            f["mime"] = image(api, f)
    if md:
        images = {k for k, v in old.items() if v.startswith("image/")} | {
            f["path"] for f in files if f["mime"].startswith("image/")
        }
        for ref in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", md):
            require(
                ref.removeprefix("./") in images, "Markdown 图片未提供 · " + ref[:150]
            )
    if not attach:
        require(pdf, "需要 PDF 原文")
        prior = {}
        if revise:
            row = db.execute(
                text("select metadata from atlas_literature.papers where id=:p"),
                dict(p=pid),
            ).first()
            if row and row[0]:
                prior = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        detected = pdfmeta.extract(pdf_bytes, Path(pdf["path"]).name)
        filled = merge_literature_metadata(m, detected, prior)
        title, authors, venue = filled["title"], filled["authors"], filled["venue"]
        tags = literature_tags(db, m.get("tags"), prior)
        doi = re.sub(
            r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)",
            "",
            filled["doi"].strip().lower(),
        )
        require(not doi or re.fullmatch(r"10\.\d{4,9}/\S+", doi), "DOI 格式无效")
        year = filled["year"]
        require(not year or re.fullmatch(r"\d{4}", year), "year 应为四位年份")
        same = db.scalar(
            text(
                "select paper_id from atlas_literature.files where media_type='application/pdf' and sha256=:h limit 1"
            ),
            dict(h=pdf["sha256"]),
        )
        conflict = doi and db.scalar(
            text(
                r"select id from atlas_literature.papers where regexp_replace(lower(trim(doi)),'^(https?://(dx\.)?doi\.org/|doi:\s*)','')=:d limit 1"
            ),
            dict(d=doi),
        )
        require(not same or (revise and same == pid), "PDF 重复，请检查原始文献", 409)
        require(
            not conflict or (revise and conflict == pid),
            "DOI 冲突，请检查原始文献",
            409,
        )
        args = dict(
            p=pid,
            d=doi or None,
            t=title,
            a=json.dumps(authors),
            src=field(m, "source") or "Atlas",
            abstract=field(m, "abstract", n=50000),
            meta=json.dumps(
                dict(
                    year=year,
                    tags=tags,
                    category=tags[0],
                    venue=venue,
                    has_md=bool(md),
                    pdf_sha256=pdf["sha256"],
                    detected=detected,
                    source=detected.get("source", "filename"),
                )
            ),
        )
        if write:
            db.execute(
                text(
                    "update atlas_literature.papers set doi=:d,title=:t,authors=cast(:a as jsonb),source=:src,abstract=:abstract,metadata=cast(:meta as jsonb),updated_at=now() where id=:p"
                    if revise
                    else "insert into atlas_literature.papers(id,doi,title,authors,source,abstract,metadata) values(:p,:d,:t,cast(:a as jsonb),:src,:abstract,cast(:meta as jsonb))"
                ),
                args,
            )
            if revise:
                db.execute(
                    text(
                        "insert into dl_prior_files select id,:job from atlas_literature.live_files where paper_id=:p"
                    ),
                    dict(job=j["id"], p=pid),
                )
    elif write:
        db.execute(
            text(
                "update atlas_literature.papers set updated_at=now(), metadata=metadata || cast(:extra as jsonb) where id=:p"
            ),
            dict(p=pid, extra=json.dumps({"has_md": True} if md else {})),
        )
    if write:
        for f in files:
            db.execute(
                text("""insert into atlas_literature.files(id,paper_id,object_key,filename,media_type,size,sha256)
             values(:file_id,:p,'incoming/'||:file_id,:path,:mime,:size,:sha256)"""),
                dict(f, p=pid),
            )
    return dict(resource_id=pid, version=j["id"], url="#/literature/papers/" + pid)


def polymer(api, db, j, write):
    s = j["spec"]
    m = s["metadata"]
    files = s["files"]
    stamp = api.utcnow().isoformat()
    d = s["target"] or j["id"]
    v = s["base_version"] if s["target"] else "0"
    require(re.fullmatch(r"\d{1,30}", v), "需要数字 base_version")
    slug = field(m, "slug", n=100) or d
    require(
        re.fullmatch(r"[A-Za-z0-9_-]+", slug), "slug 仅接受字母数字、下划线或短横线"
    )
    for f in files:
        f["kind"], f["rows"] = batches.inspect_content(obj(api, f), f["path"], "auto")
    with api.PolymerEngine.begin() as c:
        lock(c, "release-" + j["id"])
        prior = c.scalar(
            text("select published_version from portal_batches where id=:id"),
            dict(id=j["id"]),
        )
        if prior:
            return dict(
                resource_id=d,
                version=prior,
                url="#/polymer/datasets/" + d + "?version=" + prior,
            )
        if not s["target"]:
            lock(c, "slug-" + slug)
            require(
                not c.scalar(
                    text("select 1 from datasets where slug=:slug or id=:slug"),
                    dict(slug=slug),
                ),
                "slug 已存在",
                409,
            )
            args = dict(
                id=d,
                slug=slug,
                name=field(m, "name", True),
                desc=field(m, "description", True, 50000),
                category=field(m, "category", True, 200),
                tags=json.dumps(strings(m, "tags")),
                owner=j["owner_id"],
                stamp=stamp,
            )
            if write:
                c.execute(
                    text("""insert into datasets(id,slug,name,subtitle,description,overview_markdown,category,tags,status,source_url,license,owner,version,created_at,updated_at,file_count,total_bytes,featured,source_path,metadata)
                values(:id,:slug,:name,'',:desc,:desc,:category,cast(:tags as json),'available','','',:owner,'0',:stamp,:stamp,0,0,false,'','{}')"""),
                    args,
                )
        if write or s["target"]:
            batches.check_target(c, d, v, [f["path"] for f in files])
        # Apply an explicit selection only as part of a reviewed version.
        # Legacy clients omitting it keep every existing tag.
        if s["target"] and "purposes" in m:
            selected = strings(m, "purposes")
            require(set(selected).issubset(PURPOSES), "未知数据分类")
            if write:
                tags = c.scalar(
                    text("select tags from datasets where id=:d"), dict(d=d)
                )
                updated = [t for t in tags if t not in PURPOSES] + list(
                    dict.fromkeys(selected)
                )
                c.execute(
                    text("update datasets set tags=cast(:tags as json) where id=:d"),
                    dict(d=d, tags=json.dumps(updated)),
                )
        message = field(m, "message", n=2000)
        if write:
            c.execute(
                text("""insert into portal_batches(id,dataset_id,base_version,owner_id,subset,kind,manifest)
                values(:id,:d,:v,:owner,:subset,:kind,cast(:files as jsonb))"""),
                dict(
                    id=j["id"],
                    d=d,
                    v=v,
                    owner=j["owner_id"],
                    files=json.dumps(files),
                    subset=s.get("subset", "default"),
                    kind=s.get("kind", "auto"),
                ),
            )
            version = batches.release(
                c,
                dict(
                    id=j["id"],
                    dataset_id=d,
                    base_version=v,
                    manifest=files,
                    subset=s.get("subset", "default"),
                    kind=s.get("kind", "auto"),
                ),
                j["actor"],
                stamp,
            )
            from .publication import receipt

            receipt(
                c,
                j,
                "publish",
                j["actor"],
                "",
                dict(
                    resource_id=d,
                    version=version,
                    url="#/polymer/datasets/" + d + "?version=" + version,
                ),
            )
            if message:
                c.execute(
                    text(
                        "update versions set message=:msg where dataset_id=:d and version=:v"
                    ),
                    dict(msg=message, d=d, v=version),
                )
    version = str(int(v) + 1)
    return dict(
        resource_id=d,
        version=version,
        url="#/polymer/datasets/" + d + "?version=" + version,
    )


def records(api, f):
    raw = read_file(api, f)
    idx = 1
    try:
        rows = []
        for idx, line in enumerate(raw.splitlines(), 1):
            row = json.loads(line, object_pairs_hook=batches_unique)
            require(isinstance(row, dict), f"{f['path']} 第 {idx} 行需要对象")
            require("\\u0000" not in json.dumps(row), f"第 {idx} 行含空字符")
            if row.get("schema_version") == "bench-atlas.eval.v1":
                raise HTTPException(
                    422,
                    f"第 {idx} 行含旧版结构。question.raw_data 请拆至 questions.jsonl，model、response、judgment 请拆至 results.jsonl，保留来源与评分说明",
                )
            rows.append(row)
    except (ValueError, RecursionError):
        raise HTTPException(422, f"{f['path']} 第 {idx} 行 JSON 无效或键重复") from None
    require(rows, "不能提交空文件")
    return rows


def batches_unique(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError()
    return d


def bench(api, db, j, write):
    s = j["spec"]
    m = s["metadata"]
    files = {f["path"]: f for f in s["files"]}
    results = bool(s["target"])
    d = s["target"] or field(m, "dataset_id", True, 100)
    v = s["base_version"] if results else field(m, "version", True, 60)
    require(re.fullmatch(r"[A-Za-z0-9_-]+", d) and v, "需要题集标识和版本")
    if write:
        lock(db, "bench-" + d)
    prior = db.execute(
        text("select version from atlas_bench.datasets where id=:d"), dict(d=d)
    ).first()
    if results:
        require(
            prior and prior.version and prior.version == v,
            "仅支持该版本已发布的新题库，禁止覆盖冻结榜单",
            409,
        )
        require(set(files) == {"results.jsonl"}, "正式成绩请单独提交 results.jsonl")
        qids = set(
            db.execute(
                text(
                    "select question_id from atlas_bench.questions where dataset_id=:d"
                ),
                dict(d=d),
            ).scalars()
        )
        models = set(
            db.execute(
                text("select model_id from atlas_bench.scores where dataset_id=:d"),
                dict(d=d),
            ).scalars()
        )
        groups = {}
        for i, r in enumerate(records(api, files["results.jsonl"]), 1):
            label = f"results.jsonl 第 {i} 行 "
            require(
                set(r)
                <= set(
                    "question_id model_id answer reasoning verdict score basis".split()
                ),
                label + "存在未知字段",
            )
            q = r.get("question_id")
            model = r.get("model_id")
            require(isinstance(q, str) and q in qids, label + "question_id 不存在")
            require(
                isinstance(model, str) and model.strip() and len(model) <= 200,
                label + "model_id 无效",
            )
            require(
                model not in models,
                label + "模型已有正式成绩，请使用新的模型版本标识",
                409,
            )
            group = groups.setdefault(model, {})
            require(q not in group, label + "重复题号与模型")
            score = r.get("score")
            require(
                score is None or (type(score) in (int, float) and 0 <= score <= 1),
                label + "score 需要 0 到 1 的数值或 null",
            )
            require(
                all(
                    isinstance(r.get(k, ""), str)
                    for k in ("answer", "basis", "verdict", "reasoning")
                )
                and r.get("answer", "").strip(),
                label + "需要模型作答及文本字段",
            )
            group[q] = dict(
                d=d,
                q=q,
                m=model,
                v=v,
                ans=r["answer"],
                reason=r.get("reasoning", ""),
                basis=r.get("basis", ""),
                score=None if score is None else str(score),
                verdict=r.get("verdict") or ("未评分" if score is None else "已评分"),
            )
        if write:
            for model, group in groups.items():
                graded = [
                    float(x["score"]) for x in group.values() if x["score"] is not None
                ]
                mean = sum(graded) / len(graded) if graded else None
                db.execute(
                    text("""insert into atlas_bench.scores(dataset_id,model_id,primary_score,secondary_score,sort_value,version)
                    values(:d,:m,:p,:s,:n,:v)"""),
                    dict(
                        d=d,
                        m=model,
                        p=f"{mean:.2%}" if graded else "未评分",
                        n=mean,
                        s=f"已评分均值 · 已评分 {len(graded)} / 作答 {len(group)} / 全部 {len(qids)}",
                        v=v,
                    ),
                )
                db.execute(
                    text("""insert into atlas_bench.answers(dataset_id,question_id,model_id,answer,reasoning,verdict,score,basis,version)
                    values(:d,:q,:m,:ans,:reason,:verdict,:score,:basis,:v)"""),
                    list(group.values()),
                )
    else:
        require(not prior, "评测集标识已存在，请给新版本使用独立标识", 409)
        require("questions.jsonl" in files, "需要 questions.jsonl，正式成绩另行提交")
        rows = records(api, files.pop("questions.jsonl"))
        images = {}
        for name, f in files.items():
            mime = image(api, f)
            h = f["sha256"]
            images[name] = "/media/" + h + (".png" if mime == "image/png" else ".jpg")
            if write:
                db.execute(
                    text(
                        """insert into atlas_bench.media(id,file_id,mime,size) values(:sha256,:file_id,:mime,:size) on conflict do nothing"""
                    ),
                    dict(f, mime=mime),
                )
        args = dict(
            d=d,
            name=field(m, "name", True),
            metric=field(m, "metric", True),
            desc=field(m, "description", n=50000),
            v=v,
        )
        if write:
            db.execute(
                text(
                    "insert into atlas_bench.datasets(id,name,metric,description,version) values(:d,:name,:metric,:desc,:v)"
                ),
                args,
            )
        seen = set()
        used = set()
        for i, r in enumerate(rows, 1):
            label = f"questions.jsonl 第 {i} 行 "
            require(
                set(r)
                <= set(
                    "question_id title prompt category reference solution review_criteria source assets".split()
                ),
                label + "含未知字段",
            )
            for k in (
                "question_id",
                "title",
                "prompt",
                "category",
                "reference",
                "solution",
                "review_criteria",
                "source",
            ):
                require(
                    isinstance(r.get(k, ""), str)
                    and (
                        k not in ("question_id", "prompt", "review_criteria")
                        or r.get(k, "").strip()
                    ),
                    label + k + " 文本缺失或类型错误",
                )
                r.setdefault(k, "")
            q = r["question_id"]
            require(
                re.fullmatch(r"[\w.-]{1,180}", q)
                and q not in (".", "..")
                and q not in seen,
                label + "question_id 非法或重复",
            )
            seen.add(q)
            assets = strings(r, "assets")
            require(set(assets) <= images.keys(), label + "assets 引用了不存在的图片")
            used.update(assets)
            if write:
                db.execute(
                    text("""insert into atlas_bench.questions(dataset_id,question_id,title,prompt,category,reference,solution,review_criteria,source,assets,position)
              values(:d,:question_id,:title,:prompt,:category,:reference,:solution,:review_criteria,:source,cast(:assets as jsonb),:i)"""),
                    dict(r, d=d, i=i, assets=json.dumps([images[x] for x in assets])),
                )
        require(used == images.keys(), "存在未引用题图")
    return dict(resource_id=d, version=v, url="#/bench/datasets/" + d)


def run(api, db, j, write=False):
    for f in j["spec"]["files"]:
        check(api, f)
    return {"polymer": polymer, "literature": literature, "bench": bench}[j["module"]](
        api, db, j, write
    )
