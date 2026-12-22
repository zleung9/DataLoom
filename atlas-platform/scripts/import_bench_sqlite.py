"""Import the immutable Bench Atlas SQLite snapshot into atlas_bench.

The source file is read-only and the import is idempotent. Run it only after
the PostgreSQL migration files have been applied.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine, text


def rows(db, sql):
    db.row_factory = sqlite3.Row
    return [dict(row) for row in db.execute(sql)]


def import_snapshot(source: Path, database_url: str) -> dict[str, int]:
    source_db = sqlite3.connect(f"file:{source.resolve()}?mode=ro", uri=True)
    target = create_engine(database_url)
    counts = {}
    with target.begin() as connection:
        datasets = rows(source_db, "SELECT id, name, metric, description FROM datasets")
        for row in datasets:
            connection.execute(text("""
                INSERT INTO atlas_bench.datasets(id, name, metric, description)
                VALUES (:id, :name, :metric, :description)
                ON CONFLICT DO NOTHING
            """), row)
        counts["datasets"] = len(datasets)

        questions = rows(source_db, "SELECT dataset, qid, title, prompt, reference, solution, assets, category FROM questions")
        for row in questions:
            connection.execute(text("""
                INSERT INTO atlas_bench.questions(dataset_id, question_id, title, prompt, reference, solution, assets, category)
                VALUES (:dataset, :qid, :title, :prompt, :reference, :solution, CAST(:assets AS jsonb), :category)
                ON CONFLICT DO NOTHING
            """), row)
        counts["questions"] = len(questions)

        scores = rows(source_db, 'SELECT dataset, model, "primary", secondary, sort_value, version FROM scores')
        for row in scores:
            connection.execute(text("""
                INSERT INTO atlas_bench.scores(dataset_id, model_id, primary_score, secondary_score, sort_value, version)
                VALUES (:dataset, :model, :primary, :secondary, :sort_value, :version)
                ON CONFLICT DO NOTHING
            """), row)
        counts["scores"] = len(scores)

        answers = rows(source_db, "SELECT dataset, qid, model, answer, reasoning, verdict, score, basis, version FROM answers")
        for row in answers:
            connection.execute(text("""
                INSERT INTO atlas_bench.answers(dataset_id, question_id, model_id, answer, reasoning, verdict, score, basis, version)
                VALUES (:dataset, :qid, :model, :answer, :reasoning, :verdict, :score, :basis, :version)
                ON CONFLICT DO NOTHING
            """), row)
        counts["answers"] = len(answers)
    source_db.close()
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args()
    print(json.dumps(import_snapshot(args.source, args.database_url), ensure_ascii=False, sort_keys=True))
