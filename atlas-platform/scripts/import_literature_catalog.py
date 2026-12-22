"""Import a compressed Literature Atlas catalog into atlas_literature.papers."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path

from sqlalchemy import create_engine, text


def import_catalog(source: Path, database_url: str) -> int:
    with gzip.open(source, "rt", encoding="utf-8") as handle:
        records = json.load(handle)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        for record in records:
            connection.execute(text("""
                INSERT INTO atlas_literature.papers
                    (id, doi, title, authors, source, metadata)
                VALUES (:id, :doi, :title, CAST(:authors AS jsonb), :source, CAST(:metadata AS jsonb))
                ON CONFLICT DO NOTHING
            """), {
                "id": str(record.get("id") or record.get("doi") or ""),
                "doi": record.get("doi"),
                "title": record.get("title") or "",
                "authors": json.dumps(record.get("authors") or [], ensure_ascii=False),
                "source": record.get("source_url") or "",
                "metadata": json.dumps(record, ensure_ascii=False),
            })
    return len(records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args()
    print(f"Imported {import_catalog(args.source, args.database_url)} catalog records")
