from fastapi import HTTPException
from sqlalchemy import text


def page(db, sql, order, args, limit=20, offset=0):
    params = dict(args, limit=max(1, min(100, limit)), offset=max(0, offset))
    total = db.execute(text(f"select count(*) from ({sql}) t"), params).scalar_one()
    rows = db.execute(
        text(f"{sql} order by {order} limit :limit offset :offset"), params
    ).mappings()
    return dict(
        items=[dict(x) for x in rows],
        total=total,
        limit=params["limit"],
        offset=params["offset"],
    )


def one(db, sql, **args):
    row = db.execute(text(sql), args).mappings().first()
    if row is None:
        raise HTTPException(404, "资源不存在")
    return dict(row)


def pattern(q):
    return (
        "%"
        + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        + "%"
    )
