"""已认领咨询的权属异议：居民提出、选定受理员比对、双岗位独立核对后共同裁定。

归属只能由两人一致的裁定改变；纸卡编号和窗口陈述本身都不产生归属效力。
异议待处理期间案件进入持有状态：不得新增披露、不得出具新凭据，
既有等待核验在各清单中可辨明为暂缓。裁定转移时按归属边界切分，
旧边界的摘要、核验和回执全部保留在原边界，不会成为新人的材料。
"""

import json

from . import audit, consultations, identity, materials
from .contracts import (
    CHECKLISTS, canonical, category as check_category, choose, fields, forbidden,
    identifier, integer, label, missing, stale,
)

STATES = frozenset({"open", "decided"})
OUTCOMES = frozenset({"uphold", "transfer"})
SEATS = ("coordinator", "auditor")
CONCLUSIONS = frozenset({"clues_consistent", "clues_inconsistent", "clues_partial"})
VOTE_REASONS = {
    "uphold": {"claim_chain_consistent", "comparison_supports_original", "evidence_sufficient"},
    "transfer": {"comparison_supports_applicant", "original_claim_unsupported", "boundary_clear"},
}
MAX_CLUES = 4
NOTE_LIMIT = 200


def load(db, code):
    row = db.execute("SELECT * FROM dispute_cases WHERE code=?", (identifier(code, "异议编号"),)).fetchone()
    if row is None:
        missing()
    return row


def active_for_case(db, cid):
    return db.execute(
        "SELECT * FROM dispute_cases WHERE case_id=? AND state='open' ORDER BY created DESC,code LIMIT 1",
        (cid,),
    ).fetchone()


def assert_hold(db, cid):
    row = active_for_case(db, cid)
    if row is not None:
        stale("dispute_in_progress", "权属异议正在共同裁定，该案暂停新增披露与出具凭据")


def person_name(db, code):
    row = identity.lookup(db, code)
    return row["name"] if row is not None else code


def parse_clues(data, topic):
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_CLUES:
        stale("clue_count", "比对线索须为 1 至 4 项材料摘要")
    clues, seen = [], set()
    allowed = CHECKLISTS[topic]
    for item in data:
        if not isinstance(item, dict) or set(item) != {"category", "digest"}:
            stale("clue_fields", "每项线索只能包含 category 与 digest")
        kind = check_category(item["category"])
        if kind not in allowed:
            stale("clue_category", "线索类别不属于该业务清单")
        digest = item["digest"]
        if not isinstance(digest, str) or len(digest) != 64 or any(
                ch not in "0123456789abcdef" for ch in digest):
            stale("clue_digest", "线索摘要须为小写 SHA-256")
        if kind in seen:
            stale("clue_duplicate", "同一材料类别只能提供一条线索")
        seen.add(kind)
        clues.append({"category": kind, "digest": digest})
    return clues


def optional_note(data):
    if "note" not in data or data["note"] is None:
        return ""
    return label(data["note"], "备注", limit=NOTE_LIMIT)


def intake_staff(db, who, now, data):
    fields(data, ("consultation",))
    if who.role != "resident":
        forbidden()
    cid = identifier(data["consultation"], "咨询编号")
    consult = consultations.load(db, cid)
    booth = identity.office(db, consult["booth"])
    rows = db.execute(
        "SELECT code,name FROM people WHERE office=? AND role='stall' AND active=1 ORDER BY code",
        (booth["code"],),
    ).fetchall()
    return {"consultation": cid, "office": booth["code"],
            "staff": [{"code": row["code"], "name": row["name"]} for row in rows]}


def file(db, who, now, data):
    fields(data, ("dispute", "consultation", "handler", "statement", "clues"))
    if who.role != "resident":
        forbidden()
    identity.require_fresh(db, who, now)
    code = identifier(data["dispute"], "异议编号")
    cid = identifier(data["consultation"], "咨询编号")
    if db.execute("SELECT 1 FROM dispute_cases WHERE code=?", (code,)).fetchone():
        stale("dispute_exists", "异议编号已使用")
    consult = consultations.load(db, cid)
    if consult["state"] != "claimed":
        stale("consultation_not_claimed", "只有已被居民认领的咨询可提出权属异议")
    case_row = materials.case(db, cid)
    if consult["claimed_by"] != case_row["owner"]:
        stale("claim_state", "认领记录与申请归属不一致")
    if who.code == case_row["owner"]:
        stale("dispute_self", "不能对自己名下的认领提出权属异议")
    prior = db.execute("SELECT 1 FROM dispute_cases WHERE case_id=?", (cid,)).fetchone()
    if prior is not None:
        stale("dispute_exists", "该咨询已有权属异议记录")
    handler = identity.lookup(db, identifier(data["handler"], "受理人员"))
    if (not identity.available(handler) or handler["role"] != "stall"
            or handler["office"] != case_row["office"]):
        forbidden()
    identity.office(db, case_row["office"])
    statement = label(data["statement"], "异议陈述", limit=NOTE_LIMIT)
    clues = parse_clues(data["clues"], case_row["topic"])
    db.execute(
        """INSERT INTO dispute_cases(code,case_id,booth,applicant,respondent,handler,topic,statement,
                                     applicant_clues,state,created,accepted)
           VALUES(?,?,?,?,?,?,?,?,?,'open',?,?)""",
        (code, cid, case_row["office"], who.code, case_row["owner"], handler["code"], case_row["topic"],
         statement, canonical(clues), now, now),
    )
    audit.log(db, now, who.code, "dispute_filed", code, cid=cid, offices=(case_row["office"],),
              detail={"handler": handler["code"], "respondent": case_row["owner"],
                      "categories": [item["category"] for item in clues], "clue_count": len(clues)})
    row = load(db, code)
    return party_view(db, row, who.code)


def respondent_facts(db, row):
    """原认领人已提交材料的比对事实：优先取其确认时冻结的快照。"""
    if row["respondent_facts"]:
        return json.loads(row["respondent_facts"])
    case_row = materials.case(db, row["case_id"])
    facts = []
    for kind in materials.expected_categories(case_row):
        item = materials.current(db, row["case_id"], kind, case_row["boundary"])
        if item is not None:
            facts.append({"category": kind, "revision": item["revision"],
                          "digest": item["digest"], "deposited": item["deposited"]})
    return facts


def compute_matches(db, row):
    clues = json.loads(row["applicant_clues"])
    facts = {item["category"]: item for item in respondent_facts(db, row)}
    matches = []
    for clue in clues:
        fact = facts.get(clue["category"])
        record_digest = fact["digest"] if fact else None
        matches.append({"category": clue["category"], "clue_digest": clue["digest"],
                        "record_digest": record_digest,
                        "match": bool(record_digest is not None and record_digest == clue["digest"])})
    return matches


def match_flags(matches):
    return [{"category": item["category"], "match": item["match"]} for item in matches]


def confirm_facts(db, who, now, data):
    fields(data, ("dispute",), ("note",))
    row = load(db, data["dispute"])
    if row["state"] != "open":
        stale("dispute_decided", "异议已裁定，事实确认通道已关闭")
    identity.require_fresh(db, who, now)
    note = optional_note(data)
    if who.code == row["applicant"]:
        repeated = row["applicant_confirmed"] is not None
        if not repeated:
            db.execute("UPDATE dispute_cases SET applicant_confirmed=? WHERE code=?", (now, row["code"]))
            clues = json.loads(row["applicant_clues"])
            audit.log(db, now, who.code, "dispute_facts_confirmed", row["code"], cid=row["case_id"],
                      offices=(row["booth"],),
                      detail={"side": "applicant", "categories": [item["category"] for item in clues]})
    elif who.code == row["respondent"]:
        repeated = row["respondent_confirmed"] is not None
        if not repeated:
            facts = respondent_facts(db, row)
            db.execute(
                "UPDATE dispute_cases SET respondent_confirmed=?,respondent_facts=?,respondent_statement=? WHERE code=?",
                (now, canonical(facts), note or row["respondent_statement"], row["code"]),
            )
            audit.log(db, now, who.code, "dispute_facts_confirmed", row["code"], cid=row["case_id"],
                      offices=(row["booth"],),
                      detail={"side": "respondent",
                              "categories": [item["category"] for item in facts]})
        elif note:
            db.execute("UPDATE dispute_cases SET respondent_statement=? WHERE code=?",
                       (note, row["code"]))
    else:
        forbidden()
    return detail(db, who, now, {"dispute": row["code"]})


def record_comparison(db, who, now, data):
    fields(data, ("dispute", "conclusion"), ("note",))
    row = load(db, data["dispute"])
    if who.code != row["handler"] or who.role != "stall":
        forbidden()
    if row["state"] != "open":
        stale("dispute_decided", "异议已裁定，比对记录不能再更改")
    identity.require_fresh(db, who, now)
    conclusion = choose(data["conclusion"], CONCLUSIONS, "比对结论")
    note = optional_note(data)
    matches = compute_matches(db, row)
    db.execute(
        """INSERT INTO dispute_comparisons(dispute,handler,conclusion,note,matches,recorded)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(dispute) DO UPDATE SET handler=excluded.handler,conclusion=excluded.conclusion,
               note=excluded.note,matches=excluded.matches,recorded=excluded.recorded""",
        (row["code"], who.code, conclusion, note, canonical(matches), now),
    )
    audit.log(db, now, who.code, "dispute_comparison_recorded", row["code"], cid=row["case_id"],
              offices=(row["booth"],),
              detail={"conclusion": conclusion,
                      "consistent": sum(1 for item in matches if item["match"]),
                      "total": len(matches)})
    return detail(db, who, now, {"dispute": row["code"]})


def vote_seat(db, who, row):
    case_row = materials.case(db, row["case_id"])
    booth = identity.office(db, case_row["office"])
    if who.role == "coordinator" and who.office == case_row["office"]:
        return "coordinator", booth["code"]
    if who.role == "auditor" and who.office is not None:
        own = identity.office(db, who.office)
        if who.office == case_row["office"]:
            forbidden()
        if own["area"] != booth["area"]:
            forbidden()
        return "auditor", own["code"]
    forbidden()


def cast_vote(db, who, now, data):
    fields(data, ("dispute", "verdict", "reason"), ("note",))
    row = load(db, data["dispute"])
    if row["state"] != "open":
        stale("dispute_decided", "同一异议已经作出共同决定，不能重复裁定")
    seat, _office = vote_seat(db, who, row)
    identity.require_fresh(db, who, now)
    verdict = choose(data["verdict"], OUTCOMES, "裁定结论")
    reason = choose(data["reason"], VOTE_REASONS[verdict], "核对理由")
    note = optional_note(data)
    old = db.execute("SELECT * FROM dispute_votes WHERE dispute=? AND seat=?", (row["code"], seat)).fetchone()
    if old is not None and old["voter"] != who.code:
        stale("vote_seat_taken", "该核对席位已由另一名人员投票")
    amended = old is not None and (old["verdict"] != verdict or old["reason"] != reason)
    db.execute(
        """INSERT INTO dispute_votes(dispute,seat,voter,verdict,reason,note,cast)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(dispute,seat) DO UPDATE SET voter=excluded.voter,verdict=excluded.verdict,
               reason=excluded.reason,note=excluded.note,cast=excluded.cast""",
        (row["code"], seat, who.code, verdict, reason, note, now),
    )
    audit.log(db, now, who.code, "dispute_vote_cast", row["code"], cid=row["case_id"],
              offices=(row["booth"], who.office or row["booth"]),
              detail={"seat": seat, "verdict": verdict, "reason": reason, "amended": bool(amended)})
    ballots = ballot_rows(db, row["code"])
    if all(seat_name in ballots for seat_name in SEATS):
        first, second = ballots["coordinator"], ballots["auditor"]
        if first["verdict"] == second["verdict"]:
            effect = finalize(db, now, row, first["verdict"])
            coord_office = identity.lookup(db, first["voter"])["office"]
            aud_office = identity.lookup(db, second["voter"])["office"]
            audit.log(db, now, who.code, "dispute_decision", row["code"], cid=row["case_id"],
                      offices=(row["booth"], coord_office, aud_office),
                      detail={"outcome": first["verdict"], "coordinator": first["voter"],
                              "auditor": second["voter"]})
            finalized = load(db, row["code"])
            return decision_view(finalized, ballots, effect)
    return progress_view(load(db, row["code"]), ballots)


def finalize(db, now, row, outcome):
    cid = row["case_id"]
    case_row = materials.case(db, cid)
    if outcome == "transfer":
        db.execute(
            """UPDATE ownership_boundaries SET ended=?, dispute=?
               WHERE case_id=? AND boundary=? AND ended IS NULL""",
            (now, row["code"], cid, case_row["boundary"]),
        )
        new_boundary = case_row["boundary"] + 1
        db.execute(
            """INSERT INTO ownership_boundaries(case_id,boundary,owner,started,ended,dispute)
               VALUES(?,?,?,?,NULL,?)""",
            (cid, new_boundary, row["applicant"], now, row["code"]),
        )
        db.execute(
            """UPDATE cases SET owner=?, boundary=?, state='collecting', cycle=1,
                   version=version+1, changed=? WHERE code=?""",
            (row["applicant"], new_boundary, now, cid),
        )
        effect = {"kind": "ownership_transferred", "owner": row["applicant"],
                "boundary": new_boundary, "previous_boundary": case_row["boundary"]}
    else:
        effect = {"kind": "original_upheld", "owner": row["respondent"],
                 "boundary": case_row["boundary"]}
    db.execute(
        "UPDATE dispute_cases SET state='decided',outcome=?,decided=? WHERE code=?",
        (outcome, now, row["code"]),
    )
    return effect


def ballot_rows(db, code):
    return {item["seat"]: item for item in
            db.execute("SELECT * FROM dispute_votes WHERE dispute=?", (code,)).fetchall()}


def ballots_view(db, code):
    result = []
    for seat in SEATS:
        row = db.execute("SELECT * FROM dispute_votes WHERE dispute=? AND seat=?", (code, seat)).fetchone()
        if row is None:
            continue
        result.append({"seat": seat, "voter": row["voter"], "voter_name": person_name(db, row["voter"]),
                       "verdict": row["verdict"], "reason": row["reason"], "note": row["note"],
                       "cast": row["cast"]})
    return result


def comparison_row(db, code):
    return db.execute("SELECT * FROM dispute_comparisons WHERE dispute=?", (code,)).fetchone()


def comparison_summary(db, row):
    comp = comparison_row(db, row["code"])
    if comp is None:
        return None
    matches = json.loads(comp["matches"])
    return {"handler": comp["handler"], "conclusion": comp["conclusion"], "note": comp["note"],
            "recorded": comp["recorded"], "matches": match_flags(matches)}


def base_view(db, row):
    return {
        "dispute": row["code"], "case": row["case_id"], "booth": row["booth"], "topic": row["topic"],
        "applicant": row["applicant"], "applicant_name": person_name(db, row["applicant"]),
        "respondent": row["respondent"], "respondent_name": person_name(db, row["respondent"]),
        "handler": row["handler"], "handler_name": person_name(db, row["handler"]),
        "statement": row["statement"], "state": row["state"], "outcome": row["outcome"],
        "created": row["created"], "accepted": row["accepted"], "decided": row["decided"],
        "applicant_confirmed": row["applicant_confirmed"],
        "respondent_confirmed": row["respondent_confirmed"],
        "ballots": ballots_view(db, row["code"]),
        "comparison": comparison_summary(db, row),
    }


def party_view(db, row, who_code):
    view = base_view(db, row)
    matches = compute_matches(db, row)
    view["match_flags"] = match_flags(matches)
    if who_code == row["applicant"]:
        view["side"] = "applicant"
        view["my_clues"] = json.loads(row["applicant_clues"])
    else:
        view["side"] = "respondent"
        view["my_facts"] = respondent_facts(db, row)
        if row["respondent_statement"]:
            view["my_statement"] = row["respondent_statement"]
    return view


def handler_view(db, row):
    view = base_view(db, row)
    view["side"] = "handler"
    view["clues"] = json.loads(row["applicant_clues"])
    view["respondent_facts"] = respondent_facts(db, row)
    view["matches"] = compute_matches(db, row)
    comp = comparison_row(db, row["code"])
    if comp is not None:
        view["comparison_record"] = {
            "handler": comp["handler"], "conclusion": comp["conclusion"], "note": comp["note"],
            "recorded": comp["recorded"], "matches": json.loads(comp["matches"])}
    return view


def adjudicator_view(db, row, who):
    view = base_view(db, row)
    view["side"] = "coordinator" if who.role == "coordinator" else "auditor"
    matches = compute_matches(db, row)
    view["comparison_evidence"] = {"matches": match_flags(matches)}
    comp = comparison_row(db, row["code"])
    if comp is not None:
        view["comparison_evidence"]["record"] = {
            "handler": comp["handler"], "conclusion": comp["conclusion"], "note": comp["note"],
            "recorded": comp["recorded"]}
    events = db.execute(
        """SELECT seq,occurred,action,actor,subject,details FROM audit
           WHERE case_id=? AND action LIKE 'dispute%' ORDER BY seq""",
        (row["case_id"],),
    ).fetchall()
    view["evidence_events"] = [
        {"seq": item["seq"], "at": item["occurred"], "event": item["action"], "actor": item["actor"],
         "subject": item["subject"], "details": json.loads(item["details"])} for item in events]
    certs = db.execute(
        "SELECT code,case_id,boundary,cycle,issued,owner FROM certificates WHERE case_id=? ORDER BY seq",
        (row["case_id"],),
    ).fetchall()
    from . import certificates
    view["certificates"] = [
        {"certificate": item["code"], "boundary": item["boundary"], "cycle": item["cycle"],
         "issued": item["issued"], "owner": item["owner"],
         "status": certificates.state(db, item)} for item in certs]
    view["boundaries"] = [dict(item) for item in db.execute(
        "SELECT boundary,owner,started,ended,dispute FROM ownership_boundaries WHERE case_id=? ORDER BY boundary",
        (row["case_id"],),
    ).fetchall()]
    return view


def detail(db, who, now, data):
    fields(data, ("dispute",))
    row = load(db, data["dispute"])
    if who.code in {row["applicant"], row["respondent"]}:
        return party_view(db, row, who.code)
    if who.code == row["handler"] and who.role == "stall":
        return handler_view(db, row)
    case_row = materials.case(db, row["case_id"])
    if who.role == "coordinator" and who.office == case_row["office"]:
        return adjudicator_view(db, row, who)
    if who.role == "auditor" and who.office is not None:
        own = identity.office(db, who.office, live=False)
        booth_office = identity.office(db, case_row["office"], live=False)
        if own["area"] == booth_office["area"] and who.office != case_row["office"]:
            return adjudicator_view(db, row, who)
    missing()


def progress_view(row, ballots):
    return {"dispute": row["code"], "case": row["case_id"], "state": row["state"],
            "outcome": row["outcome"], "joint": False,
            "diverged": len(ballots) == 2 and ballots["coordinator"]["verdict"] != ballots["auditor"]["verdict"],
            "ballots": [{"seat": seat, "voter": item["voter"], "verdict": item["verdict"],
                         "reason": item["reason"], "cast": item["cast"]}
                        for seat, item in ballots.items()]}


def decision_view(row, ballots, effect):
    return {"dispute": row["code"], "case": row["case_id"], "state": "decided",
            "outcome": row["outcome"], "decided": row["decided"], "joint": True,
            "effect": effect,
            "ballots": [{"seat": seat, "voter": item["voter"], "verdict": item["verdict"],
                         "reason": item["reason"], "note": item["note"], "cast": item["cast"]}
                        for seat, item in ballots.items()]}


def queue(db, who, now, data):
    fields(data, optional=("after", "limit", "state"))
    after = identifier(data["after"], "游标") if "after" in data else ""
    limit = integer(data.get("limit", 30), "页长", low=1, high=100)
    state = choose(data["state"], STATES, "异议状态") if "state" in data else None
    where, args = [], []
    if who.role == "resident":
        where.append("(applicant=? OR respondent=?)")
        args.extend([who.code, who.code])
    elif who.role == "stall":
        where.append("handler=?")
        args.append(who.code)
    elif who.role == "coordinator":
        where.append("booth=?")
        args.append(who.office)
    elif who.role == "auditor" and who.office is not None:
        where.append("""booth IN (SELECT o.code FROM offices o JOIN offices me ON me.code=?
                                  WHERE o.area=me.area AND o.code<>?)""")
        args.extend([who.office, who.office])
    else:
        forbidden()
    if state is not None:
        where.append("state=?")
        args.append(state)
    predicate = " AND ".join(where)
    rows = db.execute(
        f"SELECT * FROM dispute_cases WHERE code>? AND {predicate} ORDER BY code LIMIT ?",
        (after, *args, limit + 1),
    ).fetchall()
    items = [base_view(db, row) for row in rows[:limit]]
    return {"items": items, "next_after": items[-1]["dispute"] if len(rows) > limit else None}
