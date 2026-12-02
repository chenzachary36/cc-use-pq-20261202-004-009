"""通过回环入口演示认领、分类核验、补正和签章。"""

from hashlib import sha256
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Thread
import time

from .contracts import Refusal
from .httpd import Server
from .service import Desk
from .store import Store
from .terminal import Client


def fixture():
    offices = [
        ("demo-stall", "合成接访点", "demo-area"),
        ("demo-registry", "合成户籍核验点", "demo-area"),
        ("demo-drawing", "合成图纸核验点", "demo-area"),
        ("demo-safety", "合成结构核验点", "demo-area"),
        ("demo-survey", "合成地点核验点", "demo-area"),
        ("demo-independent", "合成独立审计点", "demo-area"),
    ]
    members = [
        ("desk-clerk", "demo-stall", "stall"),
        ("demo-second-clerk", "demo-stall", "stall"),
        ("desk-coordinator", "demo-stall", "coordinator"),
        ("desk-auditor", "demo-stall", "auditor"),
        ("demo-independent-auditor", "demo-independent", "auditor"),
        ("house-reviewer", "demo-registry", "registrar"),
        ("drawing-reviewer", "demo-drawing", "design_reader"),
        ("safety-reviewer", "demo-safety", "safety_reader"),
        ("site-reviewer", "demo-survey", "surveyor"),
        ("resident-alpha", None, "resident"),
        ("resident-demo-beta", None, "resident"),
    ]
    return {
        "offices": [{"code": code, "name": name, "area": area} for code, name, area in offices],
        "people": [{"code": code, "name": f"合成人员 {code}", "role": role, "password": secrets.token_urlsafe(18),
                    **({"office": office} if office else {})} for code, office, role in members],
    }


def material_hash(label):
    return sha256(label.encode("utf-8")).hexdigest()


def ensure(condition, issue):
    if not condition:
        raise RuntimeError(issue)


def confirm_group(now, client, categories, number):
    owner = client["resident-alpha"]
    for kind, reviewer in categories:
        current = owner.call("view-case", "read-version", {"case": "consult-demo"})
        if kind == "drawing" and number == 2:
            text = "更新图样"
        else:
            text = f"合成材料 {kind}"
        document = material_hash(text)
        deposit = owner.call("attach-material", f"deposit-{kind}-{number}", {
            "case": "consult-demo", "version": current["version"], "category": kind, "digest": document,
        })
        permission = f"permit-{kind}-{number}"
        owner.call("grant-review", f"grant-{kind}-{number}", {
            "case": "consult-demo", "version": deposit["version"], "category": kind,
            "reviewer": reviewer, "permission": permission, "expires": now + 960,
        })
        peek = client[reviewer].call("open-review", f"open-{kind}-{number}", {"permission": permission})
        ensure(peek["digest"] == document, "材料披露范围有误")
        client[reviewer].call("enter-finding", f"confirm-{kind}-{number}", {
            "permission": permission, "digest": document, "result": "verified", "reason": "source_confirmed",
        })


def run_workflow(desk, clients, now):
    clerk, owner = clients["desk-clerk"], clients["resident-alpha"]
    auditor, coordinator = clients["desk-auditor"], clients["desk-coordinator"]
    slip = clerk.call("record-consultation", "console-print", {"code": "consult-demo", "topic": "extension"})
    claim = {"consultation": slip["consultation"], "claim_card": slip["claim_card"]}
    consumed = owner.call("claim-consultation", "accept-card", claim)
    ensure(owner.call("claim-consultation", "accept-card", claim) == consumed, "重试未保留认领结果")
    groups = [("household", "house-reviewer"), ("drawing", "drawing-reviewer"), ("safety", "safety-reviewer")]
    confirm_group(now, clients, groups, 1)
    before = owner.call("view-case", "read-before", {"case": consumed["case"]})
    ensure(all(row["status"] == "verified" for row in before["items"]), "首轮材料未全部核验")
    issue = coordinator.call("issue-certificate", "sign-first", {
        "case": consumed["case"], "version": before["version"], "certificate": "first-document",
    })
    ensure(desk.verify(issue)["status"] == "current", "首轮签章无法核对")
    owner.call("reopen-case", "begin-correction", {"case": consumed["case"], "version": before["version"] + 1})
    ensure(desk.verify(issue)["status"] == "historical", "补正后旧公告状态有误")
    confirm_group(now, clients, [("drawing", "drawing-reviewer")], 2)
    after = coordinator.call("view-case", "read-correction", {"case": consumed["case"]})
    ensure(all("digest" not in kind for kind in after["items"]), "协调端看到受控摘要")
    second = coordinator.call("issue-certificate", "sign-second", {
        "case": consumed["case"], "version": after["version"], "certificate": "second-document",
    })
    try:
        clients["safety-reviewer"].call("open-review", "other-field", {"permission": "permit-drawing-2"})
    except Refusal as err:
        ensure(err.code == "forbidden", "跨类别试查结果不符")
    else:
        raise RuntimeError("跨类别读取了未授权材料")
    audits = auditor.call("view-audit", "report-audit", {"limit": 100})
    final = desk.inspect()
    ensure(final["ok"] and desk.verify(second)["status"] == "current", "业务状态或审计链核对失败")
    return {"case": consumed["case"], "current": second["payload"], "old": desk.verify(issue), "integrity": final,
            "visible_audit_entries": len(audits["items"])}


def run_dispute_chapter(service, clients, now):
    """合成人员走一遍已签章申请的权属异议：选定受理员比对、双岗位共同裁定转移。"""
    cid = "consult-dispute"
    clerk = clients["desk-clerk"]
    handler = clients["demo-second-clerk"]
    alpha = clients["resident-alpha"]
    beta = clients["resident-demo-beta"]
    coordinator = clients["desk-coordinator"]
    independent = clients["demo-independent-auditor"]
    groups = [("household", "house-reviewer", "异议章节住户材料"),
              ("drawing", "drawing-reviewer", "异议章节图纸材料"),
              ("safety", "safety-reviewer", "异议章节安全材料")]
    slip = clerk.call("record-consultation", "dispute-print", {"code": cid, "topic": "extension"})
    alpha.call("claim-consultation", "dispute-claim",
               {"consultation": cid, "claim_card": slip["claim_card"]})
    digests = {}
    for kind, reviewer, label_text in groups:
        digest = material_hash(label_text)
        digests[kind] = digest
        current = alpha.call("view-case", f"dispute-read-{kind}", {"case": cid})
        alpha.call("attach-material", f"dispute-attach-{kind}", {
            "case": cid, "version": current["version"], "category": kind, "digest": digest})
        permit = f"dispute-permit-{kind}"
        deposited = alpha.call("view-case", f"dispute-read-grant-{kind}", {"case": cid})
        alpha.call("grant-review", f"dispute-grant-{kind}", {
            "case": cid, "version": deposited["version"], "category": kind,
            "reviewer": reviewer, "permission": permit, "expires": now + 960})
        clients[reviewer].call("open-review", f"dispute-open-{kind}", {"permission": permit})
        clients[reviewer].call("enter-finding", f"dispute-finding-{kind}", {
            "permission": permit, "digest": digest, "result": "verified",
            "reason": "source_confirmed"})
    ready = alpha.call("view-case", "dispute-ready", {"case": cid})
    old_cert = coordinator.call("issue-certificate", "dispute-sign-old", {
        "case": cid, "version": ready["version"], "certificate": "dispute-old-cert"})
    ensure(service.verify(old_cert)["status"] == "current", "异议章节旧签章初始状态有误")

    roster = beta.call("list-intake-staff", "dispute-roster", {"consultation": cid})
    ensure(any(item["code"] == "demo-second-clerk" for item in roster["staff"]), "受理名册缺少选定人员")
    filed = beta.call("file-dispute", "dispute-file", {
        "dispute": "dispute-case-1", "consultation": cid, "handler": "demo-second-clerk",
        "statement": "同一条咨询的材料线索由我持有，请核对归属边界",
        "clues": [{"category": kind, "digest": digests[kind]} for kind, _r, _t in groups],
    })
    ensure(filed["state"] == "open", "异议受理状态有误")
    beta.call("confirm-dispute-facts", "dispute-beta-confirm", {"dispute": "dispute-case-1"})
    alpha.call("confirm-dispute-facts", "dispute-alpha-confirm",
               {"dispute": "dispute-case-1", "note": "在案摘要均由我提交"})
    clues_view = handler.call("view-dispute", "dispute-handler-view",
                              {"dispute": "dispute-case-1"})
    ensure(clues_view["side"] == "handler" and all(item["match"] for item in clues_view["matches"]),
           "选定受理员的线索比对结果有误")
    handler.call("record-dispute-comparison", "dispute-compare", {
        "dispute": "dispute-case-1", "conclusion": "clues_consistent",
        "note": "三类线索与在案摘要逐类一致"})
    coord_vote = coordinator.call("cast-dispute-vote", "dispute-coord-vote", {
        "dispute": "dispute-case-1", "verdict": "transfer",
        "reason": "comparison_supports_applicant"})
    ensure(coord_vote["joint"] is False, "第一票不应立即形成共同决定")
    decision = independent.call("cast-dispute-vote", "dispute-auditor-vote", {
        "dispute": "dispute-case-1", "verdict": "transfer",
        "reason": "comparison_supports_applicant"})
    ensure(decision["joint"] and decision["outcome"] == "transfer", "双岗位未形成同一转移决定")
    old_check = service.verify(old_cert)
    ensure(old_check["valid"] and old_check["status"] == "ownership_transferred",
           "旧签章未能核对当时事实或未标明归属转移")
    fresh_page = beta.call("view-case", "dispute-beta-page", {"case": cid})
    ensure(fresh_page["boundary"] == 2 and all(item["status"] == "missing" for item in fresh_page["items"]),
           "转移后新人页面未从清楚边界开始")
    alpha_page = alpha.call("view-case", "dispute-alpha-page", {"case": cid})
    ensure(alpha_page["boundary_scope"] == "former", "原认领人旧边界页面投影有误")
    integrity = service.inspect()
    ensure(integrity["ok"], f"异议章节后对账失败：{integrity['issues'][:3]}")
    return {
        "case": cid, "dispute": "dispute-case-1", "decision": decision["outcome"],
        "boundary": decision["effect"]["boundary"],
        "old_certificate_status": old_check["status"],
        "beta_fresh_items": len(fresh_page["items"]),
        "integrity_ok": integrity["ok"],
    }


def run():
    with TemporaryDirectory(prefix="marketdesk-demo-") as path:
        database = Store(Path(path) / "demo.sqlite3")
        database.initialize()
        fixed = int(time.time())
        service = Desk(database, secrets.token_bytes(32), lambda: fixed)
        manifest = fixture()
        service.import_registry(manifest)
        with Server(0, service) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                clients = {}
                for person in manifest["people"]:
                    response = Client(server.server_port).post("/v1/session", {
                        "code": person["code"], "password": person["password"],
                    })
                    client = Client(server.server_port, response["session"])
                    client.post("/v1/recheck", {"password": person["password"]})
                    clients[person["code"]] = client
                workflow = run_workflow(service, clients, fixed)
                dispute = run_dispute_chapter(service, clients, fixed)
                return workflow | {"dispute_chapter": dispute}
            finally:
                server.shutdown()
                thread.join(timeout=3)
