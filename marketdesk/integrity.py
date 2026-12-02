"""离线对账签章、材料和实际授权事实。"""

import json

from . import audit, certificates, consultations, identity, materials
from .contracts import CHECKLISTS, HEX


def scan_permits(db):
    for grant in db.execute("SELECT * FROM permissions ORDER BY code"):
        active = grant["state"] in {"viewed", "issued"}
        row = materials.case(db, grant["case_id"])
        found = db.execute("SELECT * FROM findings WHERE permission=?", (grant["code"],)).fetchone()
        if grant["owner"] != row["owner"] and not db.execute(
                "SELECT 1 FROM ownership_boundaries WHERE case_id=? AND boundary=? AND owner=?",
                (grant["case_id"], grant["boundary"], grant["owner"])).fetchone():
            yield "permission_subject", grant["code"]
        if active:
            latest = materials.current(db, row["code"], grant["category"], grant["boundary"])
            if latest is None or latest["revision"] != grant["material_revision"] or row["state"] != "collecting":
                yield "permission_current_material", grant["code"]
        if (grant["state"] == "used") != bool(found):
            yield "permission_consumption", grant["code"]
        if found:
            expected = (grant["reviewer"], grant["office"], grant["material_digest"], grant["material_revision"])
            actual = (found["reviewer"], found["office"], found["digest"], found["material_revision"])
            if expected != actual or grant["opened"] is None or not grant["opened"] <= found["decided"] < grant["expires"]:
                yield "finding_authority", grant["code"]
            if found["boundary"] != grant["boundary"]:
                yield "finding_boundary", grant["code"]


def scan_cases(db, key):
    for consult in db.execute("SELECT * FROM consultations ORDER BY code"):
        row = db.execute("SELECT * FROM cases WHERE code=?", (consult["code"],)).fetchone()
        if bool(row) != (consult["state"] == "claimed"):
            yield "claim_state", consult["code"]
        first = db.execute(
            "SELECT owner FROM ownership_boundaries WHERE case_id=? ORDER BY boundary LIMIT 1",
            (consult["code"],),
        ).fetchone() if row else None
        if row and consult["claimed_by"] != (first["owner"] if first else row["owner"]):
            yield "claim_owner", consult["code"]
        if (consult["state"] == "open") != bool(consult["card_hash"]):
            yield "claim_card_state", consult["code"]
        if consult["state"] == "open":
            expected = identity.hash_token(consultations.card_for(key, consult["code"], consult["card_generation"]))
            if expected != consult["card_hash"]:
                yield "claim_key", consult["code"]
        if row and row["state"] == "certified":
            frozen = db.execute(
                "SELECT 1 FROM certificates WHERE case_id=? AND boundary=? AND cycle=? AND case_version=?",
                (row["code"], row["boundary"], row["cycle"], row["version"]),
            ).fetchone()
            if not frozen:
                yield "case_certificate", row["code"]


def scan_certificates(db, key):
    for row in db.execute("SELECT * FROM certificates ORDER BY seq"):
        try:
            body = json.loads(row["payload"])
            reported = certificate_references(db, row, body)
        except (KeyError, ValueError, TypeError):
            yield "certificate_format", row["code"]
            continue
        if certificates.signature(key, body) != row["signature"]:
            yield "certificate_signature", row["code"]
        if not reported:
            yield "certificate_evidence", row["code"]


def certificate_references(db, row, body):
    if (body["case"] != row["case_id"] or body["cycle"] != row["cycle"]
            or body["certificate"] != row["code"] or body["case_version"] != row["case_version"]
            or body["office"] != row["office"]):
        return False
    categories = set()
    for action in body["checks"]:
        found = db.execute("SELECT * FROM findings WHERE seq=?", (action["finding"],)).fetchone()
        if (not found or found["result"] != "verified" or found["case_id"] != row["case_id"]
                or found["boundary"] != row["boundary"]
                or found["category"] != action["category"] or found["material_revision"] != action["revision"]
                or found["decided"] > row["issued"] or action["category"] in categories):
            return False
        categories.add(action["category"])
    return categories == CHECKLISTS[body["topic"]]


def inspect(db, key):
    chain = audit.inspect(db)
    physical = db.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok"
    references = db.execute("PRAGMA foreign_key_check").fetchone() is None
    failures = []
    checks = () if not physical or not references else (
        scan_cases(db, key), scan_card_updates(db), scan_versions(db),
        scan_permits(db), scan_certificates(db, key), scan_boundaries(db), scan_disputes(db),
    )
    for section in checks:
        for check, identifier in section:
            failures.append({"check": check, "record": identifier})
            if len(failures) >= 40:
                break
        if len(failures) >= 40:
            break
    counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in
              ("consultations", "cases", "permissions", "findings", "certificates",
               "dispute_cases", "dispute_votes", "ownership_boundaries")}
    return {"ok": physical and references and chain["valid"] and not failures, "audit": chain,
            "database": physical, "references": references, "issues": failures, "counts": counts}


def scan_boundaries(db):
    for row in db.execute("SELECT * FROM cases ORDER BY code"):
        segments = db.execute(
            "SELECT * FROM ownership_boundaries WHERE case_id=? ORDER BY boundary", (row["code"],),
        ).fetchall()
        if not segments:
            yield "boundary_missing", row["code"]
            continue
        current = segments[-1]
        if current["boundary"] != row["boundary"] or current["owner"] != row["owner"]:
            yield "boundary_current", row["code"]
        if current["ended"] is not None:
            yield "boundary_closed_current", row["code"]
        for index, segment in enumerate(segments, 1):
            if segment["boundary"] != index:
                yield "boundary_sequence", row["code"]
            if index < len(segments) and segment["ended"] is None:
                yield "boundary_open_past", row["code"]
        for table, column in (("material", "boundary"), ("permissions", "boundary"),
                              ("findings", "boundary"), ("certificates", "boundary")):
            for record in db.execute(
                    f"SELECT DISTINCT {column} AS b FROM {table} WHERE case_id=?", (row["code"],)):
                if not any(segment["boundary"] == record["b"] for segment in segments):
                    yield "record_boundary", f"{table}:{row['code']}:{record['b']}"


def scan_disputes(db):
    for dispute in db.execute("SELECT * FROM dispute_cases ORDER BY code"):
        case_row = materials.case(db, dispute["case_id"])
        applicant = identity.lookup(db, dispute["applicant"])
        respondent = identity.lookup(db, dispute["respondent"])
        handler = identity.lookup(db, dispute["handler"])
        if (not applicant or applicant["role"] != "resident"
                or not respondent or respondent["role"] != "resident"
                or not handler or handler["role"] != "stall"
                or handler["office"] != dispute["booth"]):
            yield "dispute_party", dispute["code"]
        if dispute["booth"] != case_row["office"]:
            yield "dispute_booth", dispute["code"]
        votes = {row["seat"]: row for row in db.execute(
            "SELECT * FROM dispute_votes WHERE dispute=?", (dispute["code"],))}
        if dispute["state"] == "open":
            if dispute["outcome"] is not None or dispute["decided"] is not None:
                yield "dispute_open_fields", dispute["code"]
            continue
        if dispute["state"] != "decided" or dispute["outcome"] not in {"uphold", "transfer"}:
            yield "dispute_state", dispute["code"]
            continue
        if set(votes) != {"coordinator", "auditor"}:
            yield "dispute_votes_missing", dispute["code"]
        coord, aud = votes.get("coordinator"), votes.get("auditor")
        if not coord or not aud or coord["verdict"] != aud["verdict"]:
            yield "dispute_joint", dispute["code"]
        elif coord["verdict"] != dispute["outcome"]:
            yield "dispute_outcome", dispute["code"]
        if coord:
            voter = identity.lookup(db, coord["voter"])
            if not voter or voter["role"] != "coordinator" or voter["office"] != dispute["booth"]:
                yield "dispute_coordinator_seat", dispute["code"]
        if aud:
            voter = identity.lookup(db, aud["voter"])
            booth_office = identity.office(db, dispute["booth"], live=False)
            voter_office = identity.office(db, voter["office"], live=False) if voter and voter["office"] else None
            if (not voter or voter["role"] != "auditor" or voter_office is None
                    or voter["office"] == dispute["booth"]
                    or voter_office["area"] != booth_office["area"]):
                yield "dispute_auditor_seat", dispute["code"]
        if dispute["outcome"] == "uphold":
            if case_row["owner"] != dispute["respondent"] or case_row["boundary"] != 1:
                yield "dispute_uphold_effect", dispute["code"]
        else:
            if case_row["owner"] != dispute["applicant"]:
                yield "dispute_transfer_owner", dispute["code"]
            segment = db.execute(
                "SELECT * FROM ownership_boundaries WHERE case_id=? AND owner=? AND ended IS NULL",
                (dispute["case_id"], dispute["applicant"])).fetchone()
            if segment is None or segment["boundary"] != case_row["boundary"]:
                yield "dispute_transfer_boundary", dispute["code"]
            old = db.execute(
                "SELECT * FROM ownership_boundaries WHERE case_id=? AND boundary=? AND ended IS NOT NULL",
                (dispute["case_id"], case_row["boundary"] - 1)).fetchone()
            if old is None or old["dispute"] != dispute["code"]:
                yield "dispute_old_boundary", dispute["code"]
        comp = db.execute("SELECT * FROM dispute_comparisons WHERE dispute=?",
                          (dispute["code"],)).fetchone()
        if comp is not None and comp["handler"] != dispute["handler"]:
            yield "dispute_comparison_handler", dispute["code"]


def scan_card_updates(db):
    for consultation in db.execute("SELECT * FROM consultations ORDER BY code"):
        history = list(db.execute(
            """SELECT c.* FROM card_updates c WHERE c.consultation=? ORDER BY c.generation""",
            (consultation["code"],),
        ))
        if consultation["card_generation"] != consultation["topic_revision"]:
            yield "card_topic_revision", consultation["code"]
        if len(history) != consultation["card_generation"] - 1:
            yield "card_history_size", consultation["code"]
        for generation, row in enumerate(history, 2):
            if row["generation"] != generation or not HEX.fullmatch(row["previous_card_hash"]):
                yield "card_history_record", consultation["code"]
                break
        if history and history[-1]["topic"] != consultation["topic"]:
            yield "card_history_topic", consultation["code"]


def scan_versions(db):
    for group in db.execute(
            "SELECT DISTINCT case_id,category,boundary FROM material ORDER BY case_id,category,boundary"):
        cid, category, boundary = group["case_id"], group["category"], group["boundary"]
        row = materials.case(db, cid)
        if category not in CHECKLISTS[row["topic"]]:
            yield "material_category", cid
        history = db.execute(
            """SELECT * FROM material WHERE case_id=? AND category=? AND boundary=?
               ORDER BY revision""",
            (cid, category, boundary),
        ).fetchall()
        for expected, item in enumerate(history, 1):
            if item["revision"] != expected or not HEX.fullmatch(item["digest"]):
                yield "material_revision", cid
                break
            if expected == len(history):
                if item["retired"] is not None:
                    yield "material_current", cid
            else:
                next_item = history[expected]
                if item["retired"] is None or not item["deposited"] <= item["retired"] <= next_item["deposited"]:
                    yield "material_transition", cid
    for link in db.execute(
        """SELECT p.code,p.material_digest AS original,m.digest AS revision_digest
           FROM permissions p JOIN material m
            ON m.case_id=p.case_id AND m.category=p.category AND m.boundary=p.boundary
           AND m.revision=p.material_revision
           ORDER BY p.code""",
    ):
        if link["original"] != link["revision_digest"]:
            yield "permission_digest", link["code"]
