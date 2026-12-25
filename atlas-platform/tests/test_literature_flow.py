"""Issue #3: local literature metadata, category tags and list preview.

The suite runs fully offline and builds every PDF in code. PostgreSQL-only
paths inside ingest.literature are exercised through the extracted helpers,
because the standard test fixture uses an empty SQLite core database.
"""

import html
import io
import socket
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from apps.api.modules import ingest
from apps.api.services import pdfmeta

ROOT = Path(__file__).resolve().parents[1]
TAGS = [
    ("tag-polymer", "高分子", 1),
    ("tag-llm", "大语言模型", 2),
    ("tag-single-molecule", "单分子", 3),
    ("tag-molecular-sieve", "分子筛", 4),
    ("tag-battery", "电池", 5),
    ("tag-silicon-polymer", "硅基高分子", 6),
    ("tag-other", "其它", 7),
]


def make_pdf(pages, info=None, xmp=None):
    """Return a tiny valid PDF with optional DocInfo and XMP metadata."""
    objects = ["", ""]

    def add(body):
        objects.append(body)
        return len(objects)

    regular = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    bold = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    metadata = None
    if xmp:
        title, creators = xmp
        creator_items = "".join(
            f"<rdf:li>{html.escape(name)}</rdf:li>" for name in creators
        )
        xml = (
            '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
            'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description rdf:about="" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f"<dc:title><rdf:Alt><rdf:li xml:lang=\"x-default\">"
            f"{html.escape(title)}</rdf:li></rdf:Alt></dc:title>"
            f"<dc:creator><rdf:Seq>{creator_items}</rdf:Seq></dc:creator>"
            "</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
        ).encode("utf-8")
        metadata = add(
            b"<< /Type /Metadata /Subtype /XML /Length "
            + str(len(xml)).encode()
            + b" >>\nstream\n"
            + xml
            + b"\nendstream"
        )

    page_numbers = []
    for stream in pages:
        body = stream.encode("latin-1")
        content = add(
            b"<< /Length "
            + str(len(body)).encode()
            + b" >>\nstream\n"
            + body
            + b"\nendstream"
        )
        page_numbers.append(
            add(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 {regular} 0 R /F2 {bold} 0 R >> >> "
                f"/Contents {content} 0 R >>"
            )
        )
    objects[0] = (
        "<< /Type /Catalog /Pages 2 0 R"
        + (f" /Metadata {metadata} 0 R" if metadata else "")
        + " >>"
    )
    objects[1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{n} 0 R' for n in page_numbers)}] "
        f"/Count {len(page_numbers)} >>"
    )
    info_number = None
    if info:
        escape = lambda value: (
            value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        )
        entries = " ".join(
            f"/{key} ({escape(value)})" for key, value in info.items()
        )
        info_number = add("<< " + entries + " >>")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode())
        out.write(body.encode("latin-1") if isinstance(body, str) else body)
        out.write(b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.write(f"{offset:010d} 00000 n \n".encode())
    trailer = (
        f"<< /Size {len(objects) + 1} /Root 1 0 R"
        + (f" /Info {info_number} 0 R" if info_number else "")
        + " >>"
    )
    out.write(
        f"trailer\n{trailer}\nstartxref\n{xref}\n%%EOF\n".encode("latin-1")
    )
    return out.getvalue()


def docinfo_pdf():
    return make_pdf(
        ["BT\n/F1 10 Tf\n72 720 Td\n(Received in 2021 in a local workshop.) Tj\nET"],
        info={
            "Title": "A Complete Study of Synthetic Polymer Metadata",
            "Author": "Alice Smith; Bob Jones",
            "Subject": "Journal of Local Polymer Tests",
        },
    )


def xmp_pdf():
    return make_pdf(
        ["BT\n/F1 10 Tf\n72 720 Td\n(body text without a title line) Tj\nET"],
        xmp=("XMP Title About Large Language Models", ["Carol X", "Dan Y"]),
    )


def layout_pdf():
    return make_pdf(
        [
            "BT\n/F2 20 Tf\n72 720 Td\n(Large Font Title About Molecular Sieves) Tj\n"
            "/F1 10 Tf\n0 -30 Td\n(Alice Smith, Bob Jones) Tj\n"
            "0 -20 Td\n(Received 2023 by the local board) Tj\nET"
        ]
    )


def doi_pdf():
    return make_pdf(
        ["BT\n/F1 10 Tf\n72 720 Td\n(doi: 10.1234/local.example.2024.abc) Tj\nET"]
    )


def create_tag_table(api):
    with api.engine.begin() as conn:
        conn.exec_driver_sql(
            """CREATE TABLE IF NOT EXISTS dl_resource_tags(
            id text primary key,
            name text not null unique,
            module text not null default 'literature',
            enabled boolean not null default 1,
            created_by text references users(id),
            created_at timestamp default current_timestamp,
            sort integer not null default 0)"""
        )
        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS dl_resource_tags_list ON dl_resource_tags(module, enabled, sort)")
        for tag_id, name, sort in TAGS:
            conn.exec_driver_sql(
                "INSERT OR IGNORE INTO dl_resource_tags(id,name,module,enabled,sort) VALUES(?,?,'literature',1,?)",
                (tag_id, name, sort),
            )


def account(c, name):
    body = dict(
        username=name,
        email=name + "@example.invalid",
        passphrase="a-long-development-passphrase",
    )
    created = c.post("/api/v1/auth/register", json=body)
    assert created.status_code == 201, created.text
    logged = c.post("/api/v1/auth/login", json=body)
    assert logged.status_code == 200, logged.text
    return created.json()["id"], {
        "Authorization": "Bearer " + logged.json()["access_token"]
    }


# --- five-stage local extraction -------------------------------------------------


def test_level_one_docinfo():
    result = pdfmeta.extract(docinfo_pdf(), "unused.pdf")
    assert result["source"] == "docinfo"
    assert result["title"] == "A Complete Study of Synthetic Polymer Metadata"
    assert result["authors"] == ["Alice Smith", "Bob Jones"]
    assert result["year"] == "2021"
    assert result["venue"] == "Journal of Local Polymer Tests"
    assert result["confidence"] == "high"


def test_author_formats_keep_comma_separators_and_inverted_names():
    assert pdfmeta._split_authors("Alice Smith, Bob Jones") == [
        "Alice Smith",
        "Bob Jones",
    ]
    assert pdfmeta._split_authors("Smith, John; Doe, Jane") == [
        "John Smith",
        "Jane Doe",
    ]


def test_level_two_xmp():
    result = pdfmeta.extract(xmp_pdf(), "unused.pdf")
    assert result["source"] == "xmp"
    assert result["title"] == "XMP Title About Large Language Models"
    assert result["authors"] == ["Carol X", "Dan Y"]
    assert result["confidence"] == "high"


def test_level_three_layout_font_size():
    result = pdfmeta.extract(layout_pdf(), "unused.pdf")
    assert result["source"] == "layout"
    assert result["title"] == "Large Font Title About Molecular Sieves"
    assert result["authors"] == ["Alice Smith", "Bob Jones"]
    assert result["year"] == "2023"
    assert result["confidence"] == "medium"


def test_level_four_doi_with_filename_title():
    result = pdfmeta.extract(doi_pdf(), "fallback_file-name.pdf")
    assert result["doi"] == "10.1234/local.example.2024.abc"
    assert result["year"] == "2024"
    assert result["title"] == "fallback file name"
    assert result["source"] == "filename"
    assert result["confidence"] == "low"


def test_level_five_filename_fallback_never_raises():
    for payload in (b"not a pdf", b"", make_pdf(["BT ET"])):
        result = pdfmeta.extract(payload, "synthetic_sample-paper.pdf")
        assert result == dict(
            title="synthetic sample paper",
            authors=[],
            year="",
            venue="",
            doi="",
            confidence="low",
            source="filename",
        )


def test_extractor_never_opens_a_socket(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("本地解析不得联网")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    result = pdfmeta.extract(docinfo_pdf(), "unused.pdf")
    assert result["source"] == "docinfo"


# --- ingest helpers ---------------------------------------------------------------


def test_merge_fills_blank_fields_and_keeps_user_input():
    detected = dict(
        title="Detected Title Long Enough",
        authors=["Alice Smith"],
        year="2022",
        venue="Journal of Tests",
        doi="10.1234/abc",
        confidence="high",
        source="docinfo",
    )
    filled = ingest.merge_literature_metadata({"title": "Manual Title Wins"}, detected)
    assert filled["title"] == "Manual Title Wins"
    assert filled["authors"] == ["Alice Smith"]
    assert filled["year"] == "2022"
    assert filled["venue"] == "Journal of Tests"
    assert filled["doi"] == "10.1234/abc"
    # A completely empty form is filled from the parser output.
    empty = ingest.merge_literature_metadata({}, detected)
    assert empty["title"] == "Detected Title Long Enough"


def test_tag_required_enabled_and_revision_compatible(client):
    _, api = client
    create_tag_table(api)
    with api.SessionLocal() as db:
        with pytest.raises(HTTPException) as missing:
            ingest.literature_tags(db, [], None)
        assert missing.value.status_code == 422
        with pytest.raises(HTTPException) as invalid:
            ingest.literature_tags(db, ["不存在的标签"])
        assert invalid.value.status_code == 422
        assert ingest.literature_tags(db, ["高分子"]) == ["高分子"]
        db.execute(
            text("update dl_resource_tags set enabled=false where name='电池'")
        )
        db.commit()
        with pytest.raises(HTTPException):
            ingest.literature_tags(db, ["电池"])
        # A revision without a new selection keeps the historical tag.
        assert ingest.literature_tags(db, [], dict(tags=["电池"], category="电池")) == [
            "电池"
        ]


def test_multiple_pdfs_are_independent(client):
    """Three PDFs mimic the front-end one-job-per-PDF loop."""
    _, api = client
    create_tag_table(api)
    samples = [
        (docinfo_pdf(), "complete.pdf"),
        (doi_pdf(), "doi_only.pdf"),
        (b"broken payload", "broken.pdf"),
    ]
    accepted, rejected = [], []
    with api.SessionLocal() as db:
        for payload, filename in samples:
            try:
                detected = pdfmeta.extract(payload, filename)
                merged = ingest.merge_literature_metadata({}, detected)
                tag = ingest.literature_tags(db, ["高分子"])
                accepted.append(dict(merged, tag=tag[0], source=detected["source"]))
            except HTTPException as exc:
                rejected.append(exc.detail)
        with pytest.raises(HTTPException):
            ingest.literature_tags(db, ["非法标签"])
        # A later invalid choice does not undo the three independent successes.
        assert ingest.literature_tags(db, ["其它"]) == ["其它"]
    assert len(accepted) == 3 and rejected == []
    assert [item["source"] for item in accepted] == ["docinfo", "filename", "filename"]
    assert accepted[0]["title"].startswith("A Complete Study")
    assert accepted[1]["doi"] == "10.1234/local.example.2024.abc"
    assert accepted[2]["title"] == "broken"


# --- tag API ----------------------------------------------------------------------


def test_tags_api_listing_and_admin_permissions(client):
    c, api = client
    create_tag_table(api)
    assert c.get("/api/v1/literature/tags").status_code == 401
    # The first account bootstraps as the platform administrator.
    _, admin = account(c, "tagadmin")
    _, user = account(c, "tagreader")
    listed = c.get("/api/v1/literature/tags", headers=user)
    assert listed.status_code == 200, listed.text
    assert [row["name"] for row in listed.json()["items"]] == [
        name for _, name, _ in TAGS
    ]
    assert (
        c.post(
            "/api/v1/literature/tags", headers=user, json={"name": "普通用户标签"}
        ).status_code
        == 403
    )
    assert (
        c.patch(
            "/api/v1/literature/tags/tag-other",
            headers=user,
            json={"enabled": False},
        ).status_code
        == 403
    )

    created = c.post(
        "/api/v1/literature/tags", headers=admin, json={"name": "管理员新增标签"}
    )
    assert created.status_code == 201, created.text
    tag_id = created.json()["id"]
    assert (
        c.post(
            "/api/v1/literature/tags", headers=admin, json={"name": "管理员新增标签"}
        ).status_code
        == 409
    )
    renamed = c.patch(
        f"/api/v1/literature/tags/{tag_id}",
        headers=admin,
        json={"name": "管理员改名标签", "sort": 99},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "管理员改名标签"
    disabled = c.patch(
        "/api/v1/literature/tags/tag-other",
        headers=admin,
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False
    names = [
        row["name"] for row in c.get("/api/v1/literature/tags", headers=user).json()["items"]
    ]
    assert "其它" not in names and "管理员改名标签" in names
    with api.engine.connect() as conn:
        assert conn.exec_driver_sql(
            "select count(*) from dl_resource_tags where id='tag-other'"
        ).scalar() == 1
    assert (
        c.patch(
            "/api/v1/literature/tags/unknown",
            headers=admin,
            json={"enabled": False},
        ).status_code
        == 404
    )


# --- UI rendering contract --------------------------------------------------------


def test_transfer_drawer_and_mine_rows_contract():
    transfer = (ROOT / "apps/web/transfer.js").read_text(encoding="utf-8")
    publication = (ROOT / "apps/web/publication.js").read_text(encoding="utf-8")
    styles = (ROOT / "apps/web/styles.css").read_text(encoding="utf-8")
    assert 'data-drop="literature"' in transfer
    assert "literatureDropped" in transfer
    assert "逐篇结果" in transfer and "已入库" in transfer
    assert "/literature/tags" in transfer
    assert 'class="lit-row"' in publication
    assert "meta.year" in publication and "meta.tags" in publication
    assert ".publications .lit-row summary{display:flex" in styles
    assert "height:26px" in styles
    assert "@media (max-width:620px)" in styles
    assert "overflow-x:hidden" in styles
