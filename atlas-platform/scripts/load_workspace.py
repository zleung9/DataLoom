"""Pipe board_export.py gzip to stdin. Default transaction rolls back."""

import gzip
import json
import os
import sys
import psycopg


def value(x):
    return json.dumps(x, ensure_ascii=False) if isinstance(x, (list, dict)) else x


def run(c, data):
    board = json.loads(next(data))
    positions = {tuple(pair): i for i, pair in enumerate(json.loads(next(data)))}
    c.execute("create temp table positions(d text,q text,pos integer) on commit drop")
    with c.copy("copy positions from stdin") as cp:
        for (d, q), i in positions.items():
            cp.write_row((d, q, i))
    c.execute(
        "update atlas_bench.questions set position=pos from positions where dataset_id=d and question_id=q and position is null"
    )
    c.executemany(
        "insert into atlas_bench.datasets(id,name,metric,description) values(%s,%s,%s,%s) on conflict do nothing",
        [
            (d["id"], d["name"], d["metric"], d["description"])
            for d in board["datasets"]
        ],
    )
    c.executemany(
        "insert into atlas_bench.scores values(%s,%s,%s,%s,%s,%s) on conflict do nothing",
        [
            (
                s["dataset"],
                s["model"],
                s["primary"],
                s["secondary"],
                s["sort_value"],
                s["version"],
            )
            for s in board["scores"]
        ],
    )
    c.execute(
        "create temp table staged (like atlas_bench.board_results) on commit drop"
    )
    new = {}
    with c.copy("copy staged from stdin") as cp:
        for line in data:
            sid, ts, q, a = json.loads(line)
            key = (q["dataset_id"], q["qid"])
            if key not in positions:
                new.setdefault(
                    key,
                    (
                        *key,
                        value(q["title"]),
                        value(q["prompt"]),
                        value(q["reference"]),
                        value(q["solution"]),
                        json.dumps(q["assets"]),
                        value(q["category"]),
                        len(new) + len(positions),
                        value(q["review_criteria"]),
                    ),
                )
            cp.write_row(
                (
                    sid,
                    ts,
                    *key,
                    a["model"],
                    *[
                        value(a.get(f))
                        for f in (
                            "answer",
                            "reasoning",
                            "verdict",
                            "score",
                            "basis",
                            "version",
                        )
                    ],
                )
            )
    c.executemany(
        "insert into atlas_bench.questions(dataset_id,question_id,title,prompt,reference,solution,assets,category,position,review_criteria) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
        list(new.values()),
    )
    c.execute(
        "insert into atlas_bench.board_results select * from staged on conflict do nothing"
    )
    print("added results", c.rowcount)
    assert set(
        c.execute(
            "select dataset_id,question_id from atlas_bench.questions q join atlas_bench.datasets d on d.id=q.dataset_id where to_jsonb(d)->>'version' is null"
        )
    ) == set(positions) | set(new)
    assert set(
        c.execute(
            "select dataset_id,model_id from atlas_bench.scores q join atlas_bench.datasets d on d.id=q.dataset_id where to_jsonb(d)->>'version' is null"
        )
    ) == {(s["dataset"], s["model"]) for s in board["scores"]}
    assert {
        x[0]
        for x in c.execute(
            "select distinct model_id from atlas_bench.scores q join atlas_bench.datasets d on d.id=q.dataset_id where to_jsonb(d)->>'version' is null"
        )
    } == set(board["models"])
    assert dict(
        c.execute(
            "select dataset_id,count(*) from atlas_bench.questions q join atlas_bench.datasets d on d.id=q.dataset_id where to_jsonb(d)->>'version' is null group by 1"
        )
    ) == {d["id"]: d["n"] for d in board["datasets"]}
    for table in [
        "atlas_bench.datasets",
        "atlas_bench.questions",
        "atlas_bench.scores",
        "atlas_bench.answers",
        "atlas_bench.board_results",
        "atlas_bench.results",
        "atlas_literature.files",
    ]:
        print(table, c.execute("select count(*) from " + table).fetchone()[0])
    print(
        "overlay",
        c.execute(
            "select count(*) from atlas_bench.answers join atlas_bench.results using(dataset_id,question_id,model_id) where source_id is not null"
        ).fetchone(),
    )
    print(
        "sample",
        c.execute(
            "select model_id,score from atlas_bench.results where question_id='chempaperbench-row-0194'"
        ).fetchall(),
    )


with psycopg.connect(os.environ["DATABASE_URL"].replace("+psycopg", "")) as db:
    with db.cursor() as cur:
        cur.execute("set local lock_timeout = '5s'")
        cur.execute(open("/tmp/005_workspace.sql").read())
        run(cur, gzip.open(sys.stdin.buffer, "rt"))
    if "--apply" not in sys.argv:
        db.rollback()
        print("dry run rolled back")
