"""用身份限定居民办件、经办工作清单与隐私投影。"""

from . import disputes, materials, review
from .contracts import choose, fields, forbidden, identifier, integer, missing


def access_for(db, who, row):
    if who.role == "resident":
        if who.code == row["owner"]:
            return True
        return materials.boundary_segment(db, row["code"], who.code) is not None
    return who.role in {"coordinator", "auditor"} and who.office == row["office"]


def overview(db, who, row):
    boundary, scope = materials.viewer_boundary(db, who, row)
    hold = disputes.active_for_case(db, row["code"]) if scope == "current" else None
    result = {
        "case": row["code"], "topic": row["topic"], "state": row["state"], "version": row["version"],
        "cycle": row["cycle"], "boundary": boundary, "boundary_scope": scope,
        "office": row["office"], "created": row["created"], "changed": row["changed"],
        "items": materials.progress(
            db, row, include_material=who.role == "resident" and scope in {"current", "former"},
            boundary=boundary),
    }
    if who.role == "resident" and scope == "former":
        result["ownership"] = {"current_owner": row["owner"], "my_boundary": boundary,
                               "status": "transferred_out"}
    if hold is not None:
        result["dispute_hold"] = {"dispute": hold["code"], "state": hold["state"],
                                  "outcome": hold["outcome"]}
    return result


def one(db, who, now, data):
    fields(data, ("case",))
    row = materials.case(db, data["case"])
    if not access_for(db, who, row):
        missing()
    return overview(db, who, row)


def case_list(db, who, now, data):
    fields(data, optional=("after", "limit", "state"))
    marker = identifier(data["after"], "游标") if "after" in data else ""
    limit = integer(data.get("limit", 30), "页长", low=1, high=100)
    state = choose(data["state"], {"collecting", "certified", "closed"}, "申请状态") if "state" in data else None
    if who.role == "resident":
        state_clause = "AND c.state=?" if state else ""
    else:
        state_clause = "AND state=?" if state else ""
    state_args = (state,) if state else ()
    if who.role == "resident":
        rows = db.execute(
            f"""SELECT DISTINCT c.* FROM cases c
               JOIN ownership_boundaries b ON b.case_id=c.code AND b.owner=?
               WHERE c.code>? {state_clause} ORDER BY c.code LIMIT ?""",
            (who.code, marker, *state_args, limit + 1),
        ).fetchall()
    elif who.role in {"coordinator", "auditor"}:
        rows = db.execute(
            f"SELECT * FROM cases WHERE office=? AND code>? {state_clause} ORDER BY code LIMIT ?",
            (who.office, marker, *state_args, limit + 1),
        ).fetchall()
    else:
        forbidden()
    entries = [overview(db, who, row) for row in rows[:limit]]
    return {"items": entries, "next_after": entries[-1]["case"] if len(rows) > limit else None}


def permission_index(db, who, now, data):
    fields(data, optional=("after", "limit", "case"))
    after = identifier(data["after"], "游标") if "after" in data else ""
    limit = integer(data.get("limit", 40), "页长", low=1, high=100)
    column = "owner" if who.role == "resident" else "reviewer"
    args = [who.code, after]
    extra = ""
    if "case" in data:
        extra = "AND case_id=?"
        args.append(identifier(data["case"], "申请编号"))
    rows = db.execute(
        f"""SELECT * FROM permissions WHERE {column}=? AND code>? {extra}
            ORDER BY code LIMIT ?""",
        (*args, limit + 1),
    ).fetchall()
    held = {row["case_id"] for row in db.execute(
        "SELECT case_id FROM dispute_cases WHERE state='open'").fetchall()}
    entries = [review.permission_view(row, now, suspended=row["case_id"] in held) for row in rows[:limit]]
    return {"items": entries, "next_after": entries[-1]["permission"] if len(rows) > limit else None}


def findings(db, who, now, data):
    fields(data, ("case",), ("after", "limit"))
    row = materials.case(db, data["case"])
    after = integer(data.get("after", 0), "游标", high=2**63 - 1)
    limit = integer(data.get("limit", 30), "页长", low=1, high=100)
    resident_scope = None
    boundary, scope = materials.viewer_boundary(db, who, row)
    own = who.role == "resident" and scope in {"current", "former"}
    if access_for(db, who, row):
        criterion, params = "", ()
        if who.role == "resident":
            resident_scope = boundary
            criterion, params = "AND boundary=?", (boundary,)
    else:
        criterion, params = "AND reviewer=?", (who.code,)
    result = db.execute(
        f"""SELECT seq,category,boundary,material_revision,reviewer,permission,result,reason,decided
            FROM findings WHERE case_id=? AND seq>? {criterion} ORDER BY seq LIMIT ?""",
        (row["code"], after, *params, limit + 1),
    ).fetchall()
    if not result and not access_for(db, who, row):
        if not db.execute("SELECT 1 FROM findings WHERE case_id=? AND reviewer=?", (row["code"], who.code)).fetchone():
            missing()
    entries = []
    for item in result[:limit]:
        entry = dict(item)
        if not own and who.code != item["reviewer"]:
            del entry["reason"]
        current = materials.current(db, row["code"], item["category"], item["boundary"])
        entry["current_material"] = current is not None and item["material_revision"] == current["revision"]
        entries.append(entry)
    return {"items": entries, "next_after": entries[-1]["seq"] if len(result) > limit else None}
