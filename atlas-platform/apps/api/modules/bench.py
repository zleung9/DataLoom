"""Frozen matrix and later board submissions have separate provenance."""

from sqlalchemy import text
from .common import one, page, pattern

DATASETS = """select d.*, (select count(*) from atlas_bench.live_questions where dataset_id=d.id) as n
 from atlas_bench.live_datasets d"""
SCORES = "select * from atlas_bench.live_scores"
RESULTS = "atlas_bench.live_results"


class BenchService:
    def __init__(self, db):
        self.db = db

    def datasets(self, q="", limit=20, offset=0):
        return page(
            self.db,
            DATASETS + " where name ilike :q or id ilike :q",
            "name",
            dict(q=pattern(q)),
            limit,
            offset,
        )

    def dataset(self, dataset_id):
        return one(self.db, DATASETS + " where id=:d", d=dataset_id)

    def matrix(self):
        return dict(
            datasets=[
                dict(row)
                for row in self.db.execute(
                    text(DATASETS + " order by name,id")
                ).mappings()
            ],
            scores=[
                dict(r)
                for r in self.db.execute(
                    text(SCORES + " order by model_id,dataset_id")
                ).mappings()
            ],
        )

    def models(self, q, limit, offset):
        return page(
            self.db,
            "select distinct model_id as id from atlas_bench.live_scores where model_id ilike :q",
            "id",
            dict(q=pattern(q)),
            limit,
            offset,
        )

    def questions(self, dataset_id, q, model_id, verdict, limit, offset):
        self.dataset(dataset_id)
        args = dict(d=dataset_id, q=pattern(q), m=model_id, v=verdict)
        # Keep questions even when this model has no answer.
        sql = f"""select q.question_id,q.title,left(q.prompt,180) as prompt,q.category,a.verdict,a.score
          from atlas_bench.live_questions q left join {RESULTS} a on a.dataset_id=:d and
          a.question_id=q.question_id and a.model_id=:m where q.dataset_id=:d"""
        if q:
            sql += (
                " and concat_ws(' ',q.question_id,q.title,q.prompt,q.category) ilike :q"
            )
        if verdict:
            sql += (
                " and a.model_id is null"
                if verdict == "missing"
                else " and a.verdict=:v"
            )
        data = page(self.db, sql, "q.position,q.question_id", args, limit, offset)
        data["verdicts"] = (
            self.db.execute(
                text(
                    f"select distinct verdict from {RESULTS} where dataset_id=:d and model_id=:m and verdict is not null order by verdict"
                ),
                args,
            )
            .scalars()
            .all()
        )
        return data

    def question(self, dataset_id, question_id):
        args = dict(d=dataset_id, q=question_id)
        row = one(
            self.db,
            """select q.*,p.prev,p.next from atlas_bench.live_questions q join
            (select question_id,lag(question_id) over w as prev,lead(question_id) over w as next
             from atlas_bench.live_questions where dataset_id=:d window w as (order by position,question_id)) p
            using(question_id) where q.dataset_id=:d and question_id=:q""",
            **args,
        )
        row["evaluations"] = [
            dict(a)
            for a in self.db.execute(
                text(f"""select a.*,b.score as frozen_score,b.verdict as frozen_verdict,b.version as frozen_version
          from {RESULTS} a left join atlas_bench.live_answers b using(dataset_id,question_id,model_id)
          where a.dataset_id=:d and a.question_id=:q order by a.model_id"""),
                args,
            ).mappings()
        ]
        return row

    def evaluations(self, dataset_id, model, verdict, limit, offset, q=""):
        self.dataset(dataset_id)
        sql = f"select * from {RESULTS} where dataset_id=:d and (question_id ilike :q or model_id ilike :q)"
        if model:
            sql += " and model_id=:m"
        if verdict:
            sql += " and verdict=:v"
        result = page(
            self.db,
            sql,
            "question_id,model_id",
            dict(d=dataset_id, m=model, v=verdict, q=pattern(q)),
            limit,
            offset,
        )
        result["verdicts"] = (
            self.db.execute(
                text(
                    f"select distinct verdict from {RESULTS} where dataset_id=:d and (:m='' or model_id=:m) and verdict is not null order by verdict"
                ),
                dict(d=dataset_id, m=model),
            )
            .scalars()
            .all()
        )
        return result
