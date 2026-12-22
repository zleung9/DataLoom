"""Produce two small, two-page synthetic PDFs and companion transfer examples."""

from pathlib import Path
import base64, json


def pdf(label):
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>",
    ]
    for i in (5, 6):
        parts.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 350 250] /Resources << /Font << /F1 7 0 R >> >> /Contents {i} 0 R >>"
        )
    for i in (1, 2):
        s = f"BT /F1 16 Tf 20 150 Td (Atlas sample {label} page {i}) Tj ET\n"
        parts.append(f"<< /Length {len(s)} >>\nstream\n{s}endstream")
    parts.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, x in enumerate(parts, 1):
        offsets.append(len(data))
        data.extend(f"{i} 0 obj\n{x}\nendobj\n".encode())
    start = len(data)
    data.extend(b"xref\n0 8\n0000000000 65535 f \n")
    for o in offsets:
        data.extend(f"{o:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    )
    return bytes(data)


def samples(label="demo"):
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    return {
        "paper.pdf": pdf(label),
        "only.pdf": pdf(label + "-only"),
        "figure.png": png,
        "article.md": b"# Atlas sample\n\n![Figure](figure.png)\n\nPage one and page two.",
        "first.csv": b"sample,value\nA,0\n",
        "second.csv": b"sample,value\nB,5\n",
        "questions.jsonl": b"".join(
            json.dumps(
                dict(
                    question_id=q,
                    prompt="What color?",
                    reference="black",
                    category="color",
                    review_criteria="Exact color",
                    source="Atlas sample",
                    assets=["figure.png"],
                )
            ).encode()
            + b"\n"
            for q in ["Q1", "Q2", "Q3"]
        ),
        "results.jsonl": b"".join(
            json.dumps(
                dict(
                    question_id=q,
                    model_id="demo-v1",
                    answer="white",
                    score=v,
                    basis="manual",
                )
            ).encode()
            + b"\n"
            for q, v in [("Q1", 0), ("Q2", None)]
        ),
    }


if __name__ == "__main__":
    import sys

    root = Path(sys.argv[1])
    root.mkdir(exist_ok=True, parents=True)
    for name, data in samples().items():
        (root / name).write_bytes(data)
