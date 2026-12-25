from sqlalchemy import text
from .common import one, page, pattern

FIELDS = """id,doi,title,authors,source,metadata->>'venue' as venue,metadata->>'year' as year,
 metadata->>'category' as category,metadata->>'has_md'='true' as has_md,
 metadata->>'source' as meta_source,metadata->>'confidence' as confidence,
 metadata->'detected'->>'confidence' as detected_confidence"""
TABLE = "atlas_literature.live_papers"


class LiteratureService:
    def __init__(self, db):
        self.db = db

    def papers(
        self,
        q="",
        doi="",
        author="",
        year="",
        source="",
        category="",
        limit=20,
        offset=0,
        title="",
        kind="",
        sort="",
    ):
        sql = f"select {FIELDS} from {TABLE} where true"
        params = {}
        for name, val, col in [
            ("title", title, "title"),
            ("doi", doi, "doi"),
            ("author", author, "authors::text"),
            ("source", source, "concat_ws(' ',source,metadata->>'venue')"),
        ]:
            if val:
                sql += f" and {col} ilike :{name}"
                params[name] = pattern(val)
        if q.isdigit() and self.db.scalar(
            text("select 1 from atlas_literature.live_papers where id=:id"), dict(id=q)
        ):
            sql += " and id=:id"
            params["id"] = q
        elif q:
            sql += " and concat_ws(' ',id,title,doi,authors::text,metadata->>'venue',source) ilike :q"
            params["q"] = pattern(q)
        if year:
            sql += " and metadata->>'year'=:year"
        if category:
            sql += " and metadata->>'category'=:category"
        if kind in ("dual", "pdf"):
            sql += " and metadata->>'has_md'=:flag"
        order = {
            "year": "year desc nulls last,id",
            "title": "title,id",
            "old": "year nulls last,id",
        }.get(sort, "updated_at desc nulls last,id")
        return page(
            self.db,
            sql,
            order,
            dict(
                params, year=year, category=category, flag=str(kind == "dual").lower()
            ),
            limit,
            offset,
        )

    def facet(self, field, q, limit, offset):
        col = {"categories": "category", "venues": "venue", "years": "year"}[field]
        sql = f"""select metadata->>'{col}' as name,count(*) as n from {TABLE}
         where metadata->>'{col}'<>'' and metadata->>'{col}' ilike :q group by 1"""
        return page(self.db, sql, "n desc,name", dict(q=pattern(q)), limit, offset)

    def tags(self):
        """Enabled literature categories maintained by platform administrators."""
        rows = self.db.execute(
            text(
                """select id,name,module,sort from dl_resource_tags
                where module='literature' and enabled=true order by sort,name"""
            )
        ).mappings()
        return dict(items=[dict(row) for row in rows])

    def paper(self, paper_id):
        return one(
            self.db,
            f"select {FIELDS},coalesce(nullif(abstract,''),metadata->>'abstract') as abstract,metadata->>'license' as license from {TABLE} where id=:id",
            id=paper_id,
        )

    def files(self, paper_id, q, limit, offset):
        self.paper(paper_id)
        return page(
            self.db,
            """select id,paper_id,media_type,nullif(size,0) as size,sha256,
          coalesce(filename, case when media_type='application/pdf' then 'paper.pdf' else 'article.md' end) as name
          from atlas_literature.live_files where paper_id=:id and media_type ilike :q""",
            "id desc",
            dict(id=paper_id, q=pattern(q)),
            limit,
            offset,
        )

    def object(self, paper_id, file_id):
        row = one(
            self.db,
            # Imported literature uses 0 until the first verified read.
            "select *,nullif(size,0) as known_size from atlas_literature.live_files where id=:f and paper_id=:p",
            p=paper_id,
            f=file_id,
        )
        row["size"] = row.pop("known_size")
        return row
