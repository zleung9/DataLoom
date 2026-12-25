"""Local bibliographic metadata extraction from PDF bytes.

The extractor follows the offline five-stage chain used by the literature
upload flow: DocInfo, XMP, layout (font size / bold), DOI, then filename
fallback. It never performs network I/O and never raises: every failure is
reported as a low-confidence filename fallback so an upload is never blocked.
"""

from __future__ import annotations

import io
import logging
import re
from datetime import date
from pathlib import Path

LOG = logging.getLogger(__name__)

DOI_RE = re.compile(r"""\b10\.[0-9]{4,}\/[^\s&"']*[^\s&"'.,]""")
YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
JUNK_TITLE = re.compile(
    r"(untitled|microsoft word|powerpoint|acrobat|pdf export|^\s*$|"
    r"^(?:doi:|https?://|www\.)|arxiv|preprint|manuscript|received:|accepted:)",
    re.I,
)
JOURNAL = re.compile(
    r"(journal|letters?|review|nature|science|proceedings|transactions|"
    r"advances|chemistry|physics|biology|materials|cell|acs|rsc|wiley|"
    r"elsevier|springer|arxiv)",
    re.I,
)
INSTITUTION = re.compile(
    r"(universit|department|institute|college|laborator|school|faculty|"
    r"hospital|academy|corporation|company|centre|center|inc\.?\b|ltd\.?\b)",
    re.I,
)
# Local, static publisher prefixes. No lookup leaves the machine.
DOI_VENUES = {
    "10.1021": "ACS",
    "10.1039": "RSC",
    "10.1016": "Elsevier",
    "10.1002": "Wiley",
    "10.1038": "Nature",
    "10.1126": "Science",
    "10.1073": "PNAS",
    "10.1007": "Springer",
    "10.1080": "Taylor & Francis",
    "10.48550": "arXiv",
}


def _collapse(value) -> str:
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(item) for item in value)
    elif isinstance(value, dict):
        value = next((str(item) for item in value.values() if item), "")
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _clean_title(value) -> str:
    text = _collapse(value).strip("\"'“”‘’ ")
    if not 5 <= len(text) <= 300:
        return ""
    if "\n" in text or DOI_RE.search(text) or JUNK_TITLE.search(text):
        return ""
    return text


def _clean_author(value) -> str:
    text = _collapse(value).strip(" ,;")
    if not 2 <= len(text) <= 120:
        return ""
    if re.search(r"[\d@%°†‡*]", text) or INSTITUTION.search(text):
        return ""
    if DOI_RE.search(text) or JUNK_TITLE.search(text):
        return ""
    # A single token without a separator is usually prose, not a name.
    if " " not in text and "," not in text and ";" not in text:
        return ""
    return text


def _split_authors(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        chunks: list[str] = []
        for item in value:
            chunks.extend(_split_authors(item))
        return chunks
    text = _collapse(value)
    if not text:
        return []
    groups = (
        re.split(r"\s*(?:;|&|\band\b)\s*", text)
        if re.search(r";|&|\band\b", text, re.I)
        else [text]
    )
    parts: list[str] = []
    for group in groups:
        pieces = [part.strip() for part in group.split(",") if part.strip()]
        if (
            len(pieces) == 2
            and " " not in pieces[0]
            and " " not in pieces[1]
        ):
            # DocInfo often stores inverted names such as "Smith, John".
            parts.append(pieces[1] + " " + pieces[0])
        else:
            parts.extend(pieces)
    seen: set[str] = set()
    authors: list[str] = []
    for part in parts:
        clean = _clean_author(part)
        if clean and clean.casefold() not in seen:
            seen.add(clean.casefold())
            authors.append(clean)
    return authors[:40]


def _normalize_doi(value: str) -> str:
    text = _collapse(value)
    text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", text, flags=re.I)
    text = text.rstrip(".,;:)]}>'\"")
    match = DOI_RE.search(text)
    return match.group(0).rstrip(".,;:)]}>'\"") if match else ""


def _year_from(text: str) -> str:
    current = date.today().year
    years = [int(y) for y in YEAR_RE.findall(text or "")]
    years = [y for y in years if 1900 <= y <= current]
    return str(max(years)) if years else ""


def _docinfo(reader) -> tuple[str, list[str], str]:
    meta = getattr(reader, "metadata", None) or {}
    title = _clean_title(meta.get("/Title"))
    authors = _split_authors(meta.get("/Author"))
    subject = _collapse(meta.get("/Subject")).strip("\"'“” ")
    venue = subject if 3 <= len(subject) <= 160 and JOURNAL.search(subject) else ""
    return title, authors, venue


def _xmp(reader) -> tuple[str, list[str], str]:
    try:
        xmp = getattr(reader, "xmp_metadata", None)
    except Exception:  # pragma: no cover - malformed metadata stream
        return "", [], ""
    if not xmp:
        return "", [], ""
    try:
        title = _clean_title(xmp.dc_title)
        authors = _split_authors(xmp.dc_creator)
        publisher = _collapse(getattr(xmp, "dc_publisher", ""))
        venue = publisher if 3 <= len(publisher) <= 160 else ""
        return title, authors, venue
    except Exception:  # pragma: no cover - optional XMP fields
        return "", [], ""


def _font_is_bold(font_dict, font_name: str) -> bool:
    name = str(font_name or "")
    if re.search(r"(bold|black|heavy|semibold|demi)", name, re.I):
        return True
    try:
        descriptor = font_dict.get("/FontDescriptor") if font_dict else None
        if descriptor:
            weight = descriptor.get("/FontWeight")
            if weight is not None and float(weight) >= 600:
                return True
            flags = int(descriptor.get("/Flags") or 0)
            if flags & (1 << 18):  # ForceBold
                return True
    except Exception:  # pragma: no cover - unusual font dictionary
        pass
    return False


def _page_lines(page, page_no: int) -> list[dict]:
    spans: list[dict] = []

    def visit(text, cm, tm, font_dict, font_size):
        clean = _collapse(text)
        if not clean:
            return
        try:
            y = float(tm[5])
            size = float(font_size or 0)
        except Exception:
            return
        name = ""
        bold = False
        try:
            name = (font_dict or {}).get("/BaseFont", "")
            bold = _font_is_bold(font_dict, name)
        except Exception:
            bold = False
        spans.append(dict(text=clean, y=y, size=size, bold=bold, page=page_no))

    try:
        page.extract_text(visitor_text=visit)
    except Exception:  # pragma: no cover - encrypted or damaged page
        return []
    lines: list[dict] = []
    for span in spans:
        if (
            lines
            and lines[-1]["page"] == span["page"]
            and abs(lines[-1]["y"] - span["y"]) <= 2.5
        ):
            line = lines[-1]
            line["text"] = _collapse(line["text"] + " " + span["text"])
            line["size"] = max(line["size"], span["size"])
            line["bold"] = line["bold"] or span["bold"]
        else:
            lines.append(dict(span))
    return lines


def _layout(title_lines: list[dict]) -> tuple[str, list[str], str]:
    if not title_lines:
        return "", [], ""
    sizes = sorted(line["size"] for line in title_lines if line["size"] > 0)
    body = sizes[len(sizes) // 2] if sizes else 10.0
    candidates = [
        line
        for line in title_lines
        if 10 <= len(line["text"]) <= 300
        and not JUNK_TITLE.search(line["text"])
        and (
            line["size"] >= max(body * 1.2, body + 1.5)
            or (line["bold"] and line["size"] >= body)
        )
    ]
    if not candidates:
        return "", [], ""
    title = max(candidates, key=lambda x: (round(x["size"], 1), len(x["text"]), -x["page"]))
    title_text = _clean_title(title["text"])
    if not title_text:
        return "", [], ""
    same_page = [line for line in title_lines if line["page"] == title["page"]]
    index = same_page.index(title)
    authors: list[str] = []
    if index + 1 < len(same_page):
        authors = _split_authors(same_page[index + 1]["text"])
    venue = ""
    for line in same_page[:index]:
        text = line["text"].strip()
        if 3 <= len(text) <= 160 and JOURNAL.search(text) and not JUNK_TITLE.search(text):
            venue = text
            break
    return title_text, authors, venue


def _line_fallback(text: str) -> tuple[str, list[str], str]:
    lines = [_collapse(line) for line in (text or "").splitlines()]
    lines = [line for line in lines if len(line) >= 3]
    eligible = [
        line
        for line in lines[:20]
        if 15 <= len(line) <= 300 and not JUNK_TITLE.search(line)
    ]
    if not eligible:
        return "", [], ""
    title = max(eligible, key=len)
    index = lines.index(title)
    authors = _split_authors(lines[index + 1]) if index + 1 < len(lines) else []
    venue = ""
    for line in lines[:index]:
        if 3 <= len(line) <= 160 and JOURNAL.search(line):
            venue = line
            break
    return _clean_title(title), authors, venue


def _fallback(filename: str) -> dict:
    stem = Path(filename or "").stem
    title = re.sub(r"[_\-.]+", " ", stem)
    title = _collapse(title)
    if len(title) > 300:
        title = title[:300].rstrip()
    return dict(
        title=title or "未命名文献",
        authors=[],
        year="",
        venue="",
        doi="",
        confidence="low",
        source="filename",
    )


def extract(pdf_bytes: bytes, filename: str = "") -> dict:
    """Return bibliographic metadata for ``pdf_bytes`` without network access."""
    result = _fallback(filename)
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes or b""))
        pages = list(reader.pages)[:2]
        title_lines: list[dict] = []
        text_parts: list[str] = []
        for index, page in enumerate(pages):
            title_lines.extend(_page_lines(page, index))
            try:
                text_parts.append(page.extract_text() or "")
            except Exception:  # pragma: no cover - damaged page text
                continue
        text = "\n".join(text_parts)
        # Copyright lines often live on the last page of a short paper.
        if len(reader.pages) > len(pages):
            try:
                text += "\n" + (reader.pages[-1].extract_text() or "")
            except Exception:  # pragma: no cover - damaged last page
                pass

        doc_title, doc_authors, doc_venue = _docinfo(reader)
        xmp_title, xmp_authors, xmp_venue = _xmp(reader)
        layout_title, layout_authors, layout_venue = _layout(title_lines)
        fallback_title, fallback_authors, fallback_venue = _line_fallback(text)

        title, source = "", ""
        for candidate, label in (
            (doc_title, "docinfo"),
            (xmp_title, "xmp"),
            (layout_title, "layout"),
            (fallback_title, "layout"),
        ):
            if candidate:
                title, source = candidate, label
                break

        authors = doc_authors or xmp_authors or layout_authors or fallback_authors
        doi = _normalize_doi(text)
        year = _year_from(text)
        venue = doc_venue or xmp_venue or layout_venue or fallback_venue
        if not venue and doi:
            venue = DOI_VENUES.get(doi.split("/", 1)[0], "")

        if title:
            result.update(title=title, source=source)
        if authors:
            result["authors"] = authors
        if year:
            result["year"] = year
        if venue:
            result["venue"] = venue
        if doi:
            result["doi"] = doi

        if source in ("docinfo", "xmp"):
            result["confidence"] = "high" if authors else "medium"
        elif source == "layout":
            result["confidence"] = "medium"
        else:
            result["confidence"] = "low"
        return result
    except Exception as exc:  # any parse failure must not block an upload
        LOG.info("PDF 题录识别失败，使用文件名兜底：%s", exc)
        return _fallback(filename)


parse_pdf = extract
