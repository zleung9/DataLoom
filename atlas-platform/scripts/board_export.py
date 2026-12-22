"""Run on the archive host. Read published board records only, omit credentials/raw logs."""

import gzip
import json
import os
import sqlite3
import sys
import urllib.request
from pathlib import Path

release = Path(os.environ["ATLAS_BOARD_RELEASE"]).resolve()
sys.path.insert(0, str(release))
from standard_api import _uploaded_question, _uploaded_answer


def get(endpoint):
    with urllib.request.urlopen(
        os.environ["ATLAS_BOARD_API"].rstrip("/") + "/" + endpoint, timeout=60
    ) as resp:
        return json.load(resp)


os.umask(0o077)
overview = get("overview")
db = sqlite3.connect(
    f"file:{release}/release/board.sqlite?mode=ro&immutable=1", uri=True
)
with gzip.open(sys.argv[1] + ".part", "wt") as out:

    def emit(value):
        out.write(json.dumps(value, ensure_ascii=False) + "\n")

    emit(overview)
    emit(list(db.execute("select dataset,qid from questions order by rowid")))
    for dataset in overview["datasets"]:
        name = dataset["id"]
        offset = 0
        while True:
            page = get(f"v1/evaluations?dataset={name}&offset={offset}&limit=100")
            for item in page["items"]:
                emit(
                    [
                        item["submission_id"],
                        item["received_at"],
                        _uploaded_question(item),
                        _uploaded_answer(item),
                    ]
                )
            offset = page["pagination"]["next_offset"]
            if offset is None:
                print(name, page["pagination"]["total"], flush=True)
                break
    assert overview == get("overview")
os.replace(sys.argv[1] + ".part", sys.argv[1])
