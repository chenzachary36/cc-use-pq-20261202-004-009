"""提供不含材料摘要的办件等待与核验到期清单。"""

from . import disputes, materials, review
from .contracts import ROLE_CATEGORY, choose, fields, forbidden, identifier, integer

TWENTY_FOUR_HOURS = 86_400
TURNAROUND = 3 * TWENTY_FOUR_HOURS
LABELS = {"awaiting_material", "awaiting_consent", "awaiting_check", "needs_correction", "ready_to_certify"}


def todo(db, row, now):
    hold = disputes.active_for_case(db, row["code"])
    by_category = {
        item["category"]: item for item in materials.progress(db, row)
    }
    opens = {
        item["category"]: item for item in db.execute(
            """SELECT * FROM permissions WHERE case_id=? AND boundary=?
               AND state IN ('issued','viewed') AND expires>? ORDER BY code""",
            (row["code"], row["boundary"], now),
        )
    }
    distribution = []
    for topic in materials.expected_categories(row):
        present = by_category[topic]
        consent = opens.get(topic)
        if present["status"] == "verified":
            label = "verified"
        elif present["status"] == "needs_correction":
            label = "needs_correction"
        elif present["status"] == "missing":
            label = "awaiting_material"
        elif consent is None:
            label = "awaiting_consent"
        else:
            label = "awaiting_check"
        entry = {"category": topic, "state": label}
        if consent and label == "awaiting_check":
            entry["consent_until"] = consent["expires"]
        if hold is not None and consent is not None:
            entry["dispute_suspended"] = True
        distribution.append(entry)
    all_ready = all(item["state"] == "verified" for item in distribution)
    result = {"case": row["code"], "cycle": row["cycle"], "boundary": row["boundary"],
              "changed": row["changed"],
              "target_followup": row["changed"] + TURNAROUND, "overdue": now >= row["changed"] + TURNAROUND,
              "ready_to_certify": all_ready, "categories": distribution}
    if hold is not None:
        result["dispute_hold"] = {"dispute": hold["code"], "state": hold["state"]}
    return result


def queue(db, who, now, data):
    fields(data, optional=("after", "limit", "status", "overdue"))
    if who.role != "coordinator":
        forbidden()
    after = identifier(data["after"], "游标") if "after" in data else ""
    limit = integer(data.get("limit", 25), "页长", low=1, high=60)
    wanted = choose(data["status"], LABELS, "待办状态") if "status" in data else None
    from .contracts import boolean
    overdue = boolean(data["overdue"]) if "overdue" in data else False
    rows = db.execute(
        """SELECT * FROM cases WHERE office=? AND state='collecting' AND code>?
           ORDER BY code LIMIT ?""",
        (who.office, after, limit + 1),
    ).fetchall()
    items = []
    for row in rows[:limit]:
        status = todo(db, row, now)
        if overdue and not status["overdue"]:
            continue
        if wanted is not None:
            gathered = {item["state"] for item in status["categories"]}
            if status["ready_to_certify"]:
                gathered.add("ready_to_certify")
            if wanted not in gathered:
                continue
        items.append(status)
    return {"items": items, "scanned": min(len(rows), limit),
            "next_after": rows[limit - 1]["code"] if len(rows) > limit else None}


def due_soon(db, who, now, data):
    fields(data, optional=("seconds", "after", "limit"))
    if who.role not in ROLE_CATEGORY:
        forbidden()
    seconds = integer(data.get("seconds", 7200), "复核区间", low=1, high=48 * 3600)
    after = identifier(data["after"], "游标") if "after" in data else ""
    count = integer(data.get("limit", 40), "页长", low=1, high=80)
    result = db.execute(
        """SELECT * FROM permissions WHERE reviewer=? AND code>? AND state IN ('issued','viewed')
           AND expires>? AND expires<=? ORDER BY code LIMIT ?""",
        (who.code, after, now, now + seconds, count + 1),
    ).fetchall()
    held_cases = {row["case_id"] for row in db.execute(
        "SELECT case_id FROM dispute_cases WHERE state='open'").fetchall()}
    items = [review.permission_view(row, now, suspended=row["case_id"] in held_cases)
             | {"seconds_left": row["expires"] - now}
             for row in result[:count]]
    return {"items": items, "next_after": items[-1]["permission"] if len(result) > count else None}
