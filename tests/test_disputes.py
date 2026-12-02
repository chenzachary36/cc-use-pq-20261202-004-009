"""权属异议的双端流程、角色隔离、归属边界切分、顺序与幂等核对。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread
import json
import subprocess
import sys

from marketdesk import files, terminal
from marketdesk.contracts import Refusal
from marketdesk.demo import material_hash
from marketdesk.httpd import Server
from support import CASE, ORIGINAL, REPLACEMENT, Scenario

CLUE_OTHER = material_hash("异议人持有的另一组线索")
BETA_HOUSEHOLD = material_hash("异议人新手续-住户材料")
BETA_DRAWING = material_hash("异议人新手续-图纸材料")
BETA_SAFETY = material_hash("异议人新手续-安全材料")

UPHOLD_REASON = "claim_chain_consistent"
TRANSFER_REASON = "comparison_supports_applicant"

EXTENSION_CATEGORIES = (
    ("household", "house-reviewer", BETA_HOUSEHOLD),
    ("drawing", "drawing-reviewer", BETA_DRAWING),
    ("safety", "safety-reviewer", BETA_SAFETY),
)


def approve_all(scn):
    scn.claim()
    for kind, actor in (("household", "house-reviewer"),
                        ("drawing", "drawing-reviewer"),
                        ("safety", "safety-reviewer")):
        scn.complete(kind, actor)


class Disputes(Scenario):
    DISPUTE = "dispute-main"

    def all_approved(self):
        approve_all(self)

    def file_dispute(self, *, code=DISPUTE, applicant="resident-beta", handler="second-clerk",
                     clues=None, statement="同一条咨询被归到他人名下，我持有比对线索", request="file-main"):
        if clues is None:
            clues = [{"category": "drawing", "digest": CLUE_OTHER}]
        return self.action(applicant, "file-dispute", {
            "dispute": code, "consultation": CASE, "handler": handler,
            "statement": statement, "clues": clues,
        }, request)

    def confirm_both(self, code=DISPUTE):
        applicant = self.action("resident-beta", "confirm-dispute-facts",
                                {"dispute": code}, "confirm-applicant")
        respondent = self.action("resident-alpha", "confirm-dispute-facts",
                                 {"dispute": code, "note": "摘要均由我本机计算并提交"},
                                 "confirm-respondent")
        return applicant, respondent

    def record_compare(self, conclusion="clues_inconsistent", code=DISPUTE,
                       handler="second-clerk", request="compare-main"):
        return self.action(handler, "record-dispute-comparison", {
            "dispute": code, "conclusion": conclusion, "note": "按类别比对线索与在案摘要",
        }, request)

    def vote(self, member, verdict, reason, code=DISPUTE, request=None):
        return self.action(member, "cast-dispute-vote",
                           {"dispute": code, "verdict": verdict, "reason": reason},
                           request or f"vote-{member}-{verdict}")

    def test_uphold_on_signed_case_keeps_owner_and_receipt_meaning(self):
        self.all_approved()
        issued = self.release("cert-first")
        self.assertEqual(self.desk.verify(issued)["status"], "current")
        self.file_dispute(clues=[{"category": "drawing", "digest": CLUE_OTHER}])

        # 隔离：申请人在裁定前看不到原申请页面。
        self.error("not_found", self.state, "resident-beta")
        self.assertEqual(self.action("resident-beta", "list-cases", {})["items"], [])

        # 只有选定的 second-clerk 能看到线索；同摊位的 desk-clerk 被排除。
        self.error("not_found", self.action, "desk-clerk", "view-dispute",
                   {"dispute": self.DISPUTE})
        self.assertEqual(self.action("desk-clerk", "list-disputes", {})["items"], [])
        handler_view = self.action("second-clerk", "view-dispute", {"dispute": self.DISPUTE})
        self.assertEqual(handler_view["side"], "handler")
        self.assertEqual(handler_view["clues"][0]["digest"], CLUE_OTHER)
        drawing_fact = next(item for item in handler_view["respondent_facts"]
                            if item["category"] == "drawing")
        self.assertEqual(drawing_fact["digest"], ORIGINAL)
        self.assertFalse(handler_view["matches"][0]["match"])
        queue = self.action("second-clerk", "list-disputes", {})
        self.assertEqual([item["dispute"] for item in queue["items"]], [self.DISPUTE])
        self.assertNotIn(ORIGINAL, json.dumps(queue, ensure_ascii=False))
        self.assertNotIn("clues", queue["items"][0])

        # 双方页面投影互不泄露对方受保护数据。
        beta_view = self.action("resident-beta", "view-dispute", {"dispute": self.DISPUTE})
        beta_blob = json.dumps(beta_view, ensure_ascii=False)
        self.assertIn(CLUE_OTHER, beta_blob)
        self.assertNotIn(ORIGINAL, beta_blob)
        for reviewer in ("house-reviewer", "drawing-reviewer", "safety-reviewer"):
            self.assertNotIn(reviewer, beta_blob)
        alpha_view = self.action("resident-alpha", "view-dispute", {"dispute": self.DISPUTE})
        self.assertEqual(alpha_view["side"], "respondent")
        self.assertIn(ORIGINAL, json.dumps(alpha_view, ensure_ascii=False))
        self.assertNotIn(CLUE_OTHER, json.dumps(alpha_view, ensure_ascii=False))

        # 投票席位的岗位与片区边界。
        self.error("forbidden", self.vote, "resident-beta", "uphold", UPHOLD_REASON)
        self.error("forbidden", self.vote, "neighbor-audit", "uphold", UPHOLD_REASON)
        self.error("forbidden", self.vote, "neighbor-coordinator", "uphold", UPHOLD_REASON)
        self.error("forbidden", self.vote, "desk-auditor", "uphold", UPHOLD_REASON)
        self.error("forbidden", self.vote, "neighbor-clerk", "uphold", UPHOLD_REASON)

        self.confirm_both()
        self.record_compare()

        # 两个裁定岗位只能通过异议证据包核对：独立审计员不能直接打开原申请页面。
        self.error("not_found", self.state, "drawing-auditor")
        coord_evidence = self.action("desk-coordinator", "view-dispute",
                                    {"dispute": self.DISPUTE})
        self.assertEqual(coord_evidence["side"], "coordinator")
        auditor_evidence = self.action("drawing-auditor", "view-dispute",
                                        {"dispute": self.DISPUTE})
        self.assertEqual(auditor_evidence["side"], "auditor")
        evidence_blob = json.dumps(auditor_evidence, ensure_ascii=False)
        self.assertNotIn(ORIGINAL, evidence_blob)
        self.assertNotIn("record_digest", evidence_blob)
        self.assertTrue(any(e["event"] == "dispute_comparison_recorded"
                           for e in auditor_evidence["evidence_events"]))
        self.assertEqual(auditor_evidence["certificates"][0]["status"], "current")
        # 异片区审计员看不到该异议详情。
        self.error("not_found", self.action, "neighbor-audit", "view-dispute",
                   {"dispute": self.DISPUTE})

        coord = self.vote("desk-coordinator", "uphold", UPHOLD_REASON, request="coord-uphold")
        self.assertFalse(coord["joint"])
        auditor = self.vote("drawing-auditor", "uphold", UPHOLD_REASON, request="aud-uphold")
        self.assertTrue(auditor["joint"])
        self.assertEqual(auditor["state"], "decided")
        self.assertEqual(auditor["outcome"], "uphold")
        self.assertEqual(auditor["effect"]["kind"], "original_upheld")
        self.assertEqual(auditor["effect"]["owner"], "resident-alpha")

        # 同一决定重复提交只返回原结果，不二次建立续办。
        replay = self.action("drawing-auditor", "cast-dispute-vote", {
            "dispute": self.DISPUTE, "verdict": "uphold", "reason": UPHOLD_REASON}, "aud-uphold")
        self.assertEqual(replay, auditor)
        self.error("dispute_decided", self.vote, "drawing-auditor", "uphold",
                   UPHOLD_REASON, request="aud-after-decision")
        with self.database.transaction() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM audit WHERE action='dispute_decision'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT owner,boundary FROM cases WHERE code=?",
                                       (CASE,)).fetchone()[:], ("resident-alpha", 1))
            self.assertEqual(db.execute("SELECT count(*) FROM ownership_boundaries").fetchone()[0], 1)

        # 原归属有效：旧签章仍为 current，原认领人可继续补正与第二轮签章。
        self.assertEqual(self.desk.verify(issued)["status"], "current")
        self.action("resident-alpha", "reopen-case",
                    {"case": CASE, "version": self.state()["version"]}, "reopen-after-uphold")
        self.complete("drawing", "drawing-reviewer", permit="permit-redo-uphold", doc=REPLACEMENT)
        second = self.release("cert-second-uphold")
        self.assertEqual(self.desk.verify(second)["status"], "current")
        self.assertEqual(self.desk.verify(issued)["status"], "historical")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_pending_dispute_marks_waiting_reviews_and_blocks_new_disclosure_and_cert(self):
        self.claim()
        self.complete("household", "house-reviewer")
        self.complete("safety", "safety-reviewer")
        self.attach("drawing", ORIGINAL)
        self.grant("drawing", "drawing-reviewer", "permit-drawing-short",
                   expires=self.clock() + 30)

        self.file_dispute(clues=[{"category": "drawing", "digest": CLUE_OTHER}],
                          request="file-hold")
        # 待处理期间：新披露与新凭据被阻止。
        self.error("dispute_in_progress", self.view_grant, "drawing-reviewer",
                   "permit-drawing-short")
        self.error("dispute_in_progress", self.release, "cert-during-hold")

        # 既有等待核验在协调清单、核验到期清单和居民授权页中可辨明暂缓。
        queue = self.action("desk-coordinator", "coordinator-queue", {})
        item = next(row for row in queue["items"] if row["case"] == CASE)
        self.assertEqual(item["dispute_hold"]["dispute"], self.DISPUTE)
        drawing = next(cat for cat in item["categories"] if cat["category"] == "drawing")
        self.assertTrue(drawing["dispute_suspended"])
        due = self.action("drawing-reviewer", "reviews-due", {"seconds": 7200})
        self.assertTrue(due["items"][0]["dispute_suspended"])
        mine = self.action("resident-alpha", "list-permissions", {"case": CASE})
        drawing_permit = next(p for p in mine["items"] if p["permission"] == "permit-drawing-short")
        self.assertTrue(drawing_permit["dispute_suspended"])
        beta_page = self.action("resident-beta", "view-dispute", {"dispute": self.DISPUTE})
        self.assertEqual(beta_page["match_flags"][0], {"category": "drawing", "match": False})

        # 时间流逝使期间的授权结束；共同裁定维持原归属。
        self.clock.advance(30)
        self.confirm_both()
        self.record_compare()
        coord = self.vote("desk-coordinator", "uphold", UPHOLD_REASON,
                          request="hold-coord")
        self.assertFalse(coord["joint"])
        aud = self.vote("drawing-auditor", "uphold", UPHOLD_REASON,
                        request="hold-aud")
        self.assertTrue(aud["joint"])
        self.assertEqual(aud["outcome"], "uphold")

        # 已结束的授权不能重新开通或据此形成结论。
        self.error("permission_expired", self.view_grant, "drawing-reviewer",
                   "permit-drawing-short")
        self.error("permission_expired", self.decide, "drawing-reviewer",
                   "permit-drawing-short", ORIGINAL)
        # 恢复办理：重新授权、查看、核验，随后出具凭据。
        fresh = self.grant("drawing", "drawing-reviewer", "permit-drawing-redo",
                           expires=self.clock() + 7200)
        self.assertEqual(fresh["state"], "issued")
        opened = self.view_grant("drawing-reviewer", "permit-drawing-redo")
        self.assertEqual(opened["digest"], ORIGINAL)
        self.decide("drawing-reviewer", "permit-drawing-redo", ORIGINAL)
        cert = self.release("cert-resume")
        self.assertEqual(self.desk.verify(cert)["status"], "current")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_transfer_cuts_clean_boundary_and_keeps_old_evidence_with_original_owner(self):
        self.all_approved()
        old = self.release("cert-old-boundary")
        filed = self.file_dispute(code="transfer-main",
                                  clues=[{"category": kind, "digest": ORIGINAL}
                                         for kind, _a, _d in EXTENSION_CATEGORIES],
                                  request="file-transfer")
        self.confirm_both("transfer-main")
        self.record_compare("clues_consistent", "transfer-main", request="compare-transfer")
        coord = self.vote("desk-coordinator", "transfer", TRANSFER_REASON,
                          "transfer-main", "coord-transfer")
        aud = self.vote("drawing-auditor", "transfer", TRANSFER_REASON,
                        "transfer-main", "aud-transfer")
        self.assertTrue(aud["joint"])
        self.assertEqual(aud["effect"], {
            "kind": "ownership_transferred", "owner": "resident-beta",
            "boundary": 2, "previous_boundary": 1})
        self.assertEqual(filed["state"], "open")
        self.assertFalse(coord["joint"])

        with self.database.transaction() as db:
            case = db.execute("SELECT owner,boundary,state,cycle FROM cases WHERE code=?",
                              (CASE,)).fetchone()
            self.assertEqual(tuple(case), ("resident-beta", 2, "collecting", 1))
            segments = db.execute(
                "SELECT boundary,owner,ended,dispute FROM ownership_boundaries ORDER BY boundary"
            ).fetchall()
            self.assertEqual([(r["boundary"], r["owner"], r["ended"] is not None) for r in segments],
                             [(1, "resident-alpha", True), (2, "resident-beta", False)])
            decision_count = db.execute(
                "SELECT count(*) FROM audit WHERE action='dispute_decision'").fetchone()[0]
            self.assertEqual(decision_count, 1)

        # 新人页面：从清楚边界开始，清单全空，看不到旧摘要、核验员或旧结论。
        beta_case = self.action("resident-beta", "view-case", {"case": CASE})
        self.assertEqual(beta_case["boundary"], 2)
        self.assertEqual(beta_case["boundary_scope"], "current")
        self.assertTrue(all(item["status"] == "missing" for item in beta_case["items"]))
        beta_blob = json.dumps(beta_case, ensure_ascii=False)
        self.assertNotIn(ORIGINAL, beta_blob)
        for reviewer in ("house-reviewer", "drawing-reviewer", "safety-reviewer"):
            self.assertNotIn(reviewer, beta_blob)
        beta_list = self.action("resident-beta", "list-cases", {})
        self.assertEqual([item["case"] for item in beta_list["items"]], [CASE])
        self.assertEqual(beta_list["items"][0]["boundary"], 2)
        beta_timeline = self.action("resident-beta", "case-timeline", {"case": CASE})
        actions = {item["action"] for item in beta_timeline["items"]}
        self.assertFalse(actions & {
            "consultation_claimed", "material_attached", "permission_granted",
            "material_disclosed", "finding_entered", "certificate_issued"})
        self.assertNotIn("drawing-reviewer", json.dumps(beta_timeline, ensure_ascii=False))
        self.assertEqual(self.action("resident-beta", "list-findings", {"case": CASE})["items"], [])
        self.assertEqual(self.action("resident-beta", "list-permissions", {})["items"], [])
        self.assertEqual(self.action("resident-beta", "list-certificates", {"case": CASE})["items"], [])
        self.error("not_found", self.action, "resident-beta", "view-certificate",
                   {"certificate": "cert-old-boundary"})

        # 原认领人仍可进入自己的旧边界页面与回执；旧签章仍可核对，且标明不再证明当前归属。
        alpha_case = self.action("resident-alpha", "view-case", {"case": CASE})
        self.assertEqual(alpha_case["boundary_scope"], "former")
        self.assertEqual(alpha_case["ownership"]["status"], "transferred_out")
        self.assertIn(ORIGINAL, json.dumps(alpha_case, ensure_ascii=False))
        alpha_findings = self.action("resident-alpha", "list-findings", {"case": CASE})
        self.assertEqual(len(alpha_findings["items"]), 3)
        self.assertIn("reason", alpha_findings["items"][0])
        alpha_certs = self.action("resident-alpha", "list-certificates", {"case": CASE})
        self.assertEqual(alpha_certs["items"][0]["status"], "ownership_transferred")
        old_view = self.action("resident-alpha", "view-certificate",
                               {"certificate": "cert-old-boundary"})
        self.assertEqual(old_view["status"], "ownership_transferred")
        verified_old = self.desk.verify(
            {"payload": old_view["payload"], "signature": old_view["signature"]})
        self.assertTrue(verified_old["valid"])
        self.assertEqual(verified_old["status"], "ownership_transferred")
        alpha_timeline = self.action("resident-alpha", "case-timeline", {"case": CASE})
        seq_actions = [(item["seq"], item["action"]) for item in alpha_timeline["items"]]
        cert_seq = next(seq for seq, action in seq_actions if action == "certificate_issued")
        file_seq = next(seq for seq, action in seq_actions if action == "dispute_filed")
        self.assertLess(cert_seq, file_seq)

        # 新人在新边界完成自己的手续：摘要、核验、签章全部属于边界 2。
        for kind, actor, digest in EXTENSION_CATEGORIES:
            version = self.action("resident-beta", "view-case", {"case": CASE},
                                  f"beta-read-{kind}")["version"]
            attached = self.action("resident-beta", "attach-material", {
                "case": CASE, "version": version, "category": kind, "digest": digest},
                f"beta-attach-{kind}")
            self.assertEqual(attached["boundary"], 2)
            permit = f"beta-permit-{kind}"
            granted = self.action("resident-beta", "grant-review", {
                "case": CASE, "version": attached["version"], "category": kind, "reviewer": actor,
                "permission": permit, "expires": self.clock() + 7200}, f"beta-grant-{kind}")
            self.assertEqual(granted["boundary"], 2)
            opened = self.action(actor, "open-review", {"permission": permit},
                                 f"beta-open-{kind}")
            self.assertEqual(opened["digest"], digest)
            self.action(actor, "enter-finding", {
                "permission": permit, "digest": digest, "result": "verified",
                "reason": "source_confirmed"}, f"beta-finding-{kind}")
        beta_ready = self.action("resident-beta", "view-case", {"case": CASE})
        self.assertTrue(all(item["status"] == "verified" for item in beta_ready["items"]))
        new_cert = self.action("desk-coordinator", "issue-certificate", {
            "case": CASE, "version": beta_ready["version"], "certificate": "cert-beta-boundary"},
            "beta-release")
        self.assertEqual(self.desk.verify(new_cert)["status"], "current")
        self.assertEqual(self.desk.verify(old)["status"], "ownership_transferred")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_split_ballots_converge_and_constraints_are_enforced(self):
        self.claim()
        valid_body = {
            "dispute": self.DISPUTE, "consultation": CASE, "handler": "second-clerk",
            "statement": "权属异议陈述", "clues": [{"category": "household", "digest": ORIGINAL}],
        }
        # 申请人必须在最近核验过口令。
        stale_session = self.login("resident-beta", recent=False)
        self.error("fresh_proof_required", self.desk.invoke, stale_session,
                   {"action": "file-dispute", "request": "fresh-file", "body": valid_body})
        # 原认领人不能对自己提异议。
        self.error("dispute_self", self.action, "resident-alpha", "file-dispute",
                   valid_body | {"dispute": "self-dispute"}, "self-file")
        # 纸卡编号不是异议凭据：夹带卡值或多余字段一律拒绝，陈述本身不产生归属效力。
        with self.assertRaises(Refusal) as caught:
            self.action("resident-beta", "file-dispute",
                        valid_body | {"claim_card": "U" * 43}, "card-not-accepted")
        self.assertEqual(caught.exception.code, "fields")
        # 受理人员必须是本摊位的 stall 账号。
        with self.assertRaises(Refusal) as caught:
            self.file_dispute(code="bad-handler-1", handler="drawing-reviewer",
                              request="bad-handler-1")
        self.assertEqual(caught.exception.code, "forbidden")
        with self.assertRaises(Refusal) as caught:
            self.file_dispute(code="bad-handler-2", handler="neighbor-clerk",
                              request="bad-handler-2")
        self.assertEqual(caught.exception.code, "forbidden")
        # 正常提交与同请求重放。
        first = self.file_dispute(request="constraint-file")
        replay = self.file_dispute(request="constraint-file")
        self.assertEqual(first, replay)
        with self.assertRaises(Refusal) as caught:
            self.file_dispute(code=self.DISPUTE, request="same-code-other-request")
        self.assertEqual(caught.exception.code, "dispute_exists")
        with self.assertRaises(Refusal) as caught:
            self.file_dispute(code="another-dispute", request="same-case-other-code")
        self.assertEqual(caught.exception.code, "dispute_exists")
        # 非法裁定值。
        self.error("choice", self.action, "desk-coordinator", "cast-dispute-vote",
                   {"dispute": self.DISPUTE, "verdict": "maybe", "reason": UPHOLD_REASON},
                   "bad-verdict")
        # 分歧后可由同一席位改判收敛；最终决定只建立一次。
        coord_transfer = self.vote("desk-coordinator", "transfer", TRANSFER_REASON,
                                    request="split-coord")
        self.assertFalse(coord_transfer["joint"])
        aud_uphold = self.vote("drawing-auditor", "uphold", UPHOLD_REASON, request="split-aud")
        self.assertTrue(aud_uphold["diverged"])
        self.assertFalse(aud_uphold["joint"])
        converged = self.vote("desk-coordinator", "uphold", UPHOLD_REASON, request="converge-coord")
        self.assertTrue(converged["joint"])
        self.assertEqual(converged["outcome"], "uphold")
        replayed = self.action("desk-coordinator", "cast-dispute-vote",
                               {"dispute": self.DISPUTE, "verdict": "uphold",
                                "reason": UPHOLD_REASON}, "converge-coord")
        self.assertEqual(replayed, converged)
        self.error("dispute_decided", self.vote, "drawing-auditor", "uphold",
                   UPHOLD_REASON, request="after-final")
        with self.database.transaction() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM dispute_votes").fetchone()[0], 2)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM audit WHERE action='dispute_decision'").fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM audit WHERE action='dispute_vote_cast'").fetchone()[0], 3)
        # 各角色的异议队列范围。
        self.assertEqual([i["dispute"] for i in
                          self.action("drawing-auditor", "list-disputes", {})["items"]],
                         [self.DISPUTE])
        self.assertEqual(self.action("neighbor-audit", "list-disputes", {})["items"], [])
        self.assertEqual([i["dispute"] for i in
                          self.action("desk-coordinator", "list-disputes", {})["items"]],
                         [self.DISPUTE])
        self.assertEqual([i["dispute"] for i in
                          self.action("second-clerk", "list-disputes", {})["items"]],
                         [self.DISPUTE])
        self.assertEqual(self.action("desk-clerk", "list-disputes", {})["items"], [])
        self.assertTrue(self.desk.inspect()["ok"])

    def test_filing_and_signing_serialize_with_auditable_order(self):
        self.all_approved()
        self.token("resident-beta")
        self.token("desk-coordinator")
        gate = Barrier(2)

        def file():
            gate.wait(timeout=5)
            try:
                return self.file_dispute(code="race-dispute", request="race-file")
            except Refusal as exc:
                return exc.code

        def sign():
            gate.wait(timeout=5)
            try:
                return self.action("desk-coordinator", "issue-certificate", {
                    "case": CASE, "version": self.state()["version"],
                    "certificate": "cert-race"}, "race-sign")
            except Refusal as exc:
                return exc.code

        with ThreadPoolExecutor(2) as workers:
            answers = list(workers.map(lambda fn: fn(), (file, sign)))
        filed, signed = answers
        if isinstance(signed, dict):
            # 签章先合法提交：异议仍可受理，但审计顺序必须可查明。
            self.assertIsInstance(filed, dict)
            with self.database.transaction() as db:
                rows = db.execute(
                    """SELECT seq,action FROM audit
                       WHERE case_id=? AND action IN ('certificate_issued','dispute_filed')
                       ORDER BY seq""", (CASE,)).fetchall()
            self.assertEqual([r["action"] for r in rows],
                             ["certificate_issued", "dispute_filed"])
            self.assertEqual(self.desk.verify(signed)["status"], "current")
        else:
            # 异议先受理：签章被持有规则拒绝，且没有产生凭据。
            self.assertEqual(signed, "dispute_in_progress")
            self.assertIsInstance(filed, dict)
            self.assertEqual(self.action("desk-coordinator", "list-certificates",
                                         {"case": CASE})["items"], [])
        self.assertTrue(self.desk.inspect()["ok"])


class DisputeHttp(Scenario):
    """通过真实回环 HTTP、独占会话文件和回执文件核对双端隔离。"""

    def setUp(self):
        super().setUp()
        self.server = Server(0, self.desk)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.shutdown)
        self.port = self.server.server_port

    def shutdown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def client(self, who):
        client = terminal.Client(self.port)
        response = client.post("/v1/session", {"code": who, "password": self.passwords[who]})
        client.bearer = response["session"]
        client.post("/v1/recheck", {"password": self.passwords[who]})
        return client, response

    def run_terminal(self, session_path, *arguments):
        parser = terminal.options()
        args = parser.parse_args(["--port", str(self.port), "--session", str(session_path),
                                 *arguments])
        return terminal.terminal(args)

    def write_session_file(self, who, response, name):
        path = self.root / name
        record = terminal.SessionFile(who, response["session"], response["expires"], self.port)
        files.write_document(path, record.record())
        return path

    def test_terminal_sessions_and_saved_receipts_are_isolated(self):
        approve_all(self)
        self.release("cert-http-old")

        beta, beta_signin = self.client("resident-beta")
        alpha, alpha_signin = self.client("resident-alpha")
        clerk, _ = self.client("second-clerk")
        other_clerk, _ = self.client("desk-clerk")
        coordinator, _ = self.client("desk-coordinator")
        auditor, _ = self.client("drawing-auditor")
        self.assertEqual(beta.call("whoami", "who-beta", {})["person"], "resident-beta")
        self.assertEqual(alpha.call("whoami", "who-alpha", {})["person"], "resident-alpha")
        self.assertNotEqual(beta_signin["session"], alpha_signin["session"])

        # 居民终端用独占会话文件 + call 提交异议（居民端流程）。
        beta_session = self.write_session_file("resident-beta", beta_signin, "beta.session")
        body_doc = self.root / "file-dispute-body.json"
        files.write_document(body_doc, {
            "dispute": "http-dispute", "consultation": CASE, "handler": "second-clerk",
            "statement": "终端提出的权属异议",
            "clues": [{"category": kind, "digest": ORIGINAL}
                      for kind, _a, _d in EXTENSION_CATEGORIES],
        })
        filed = self.run_terminal(beta_session, "call", "file-dispute", "terminal-file-req",
                                  str(body_doc))
        self.assertEqual(filed["dispute"], "http-dispute")
        self.assertEqual(filed["state"], "open")

        # 受理端名册只列出本摊位受理人员。
        roster = beta.call("list-intake-staff", "intake-roster", {"consultation": CASE})
        self.assertEqual({row["code"] for row in roster["staff"]},
                         {"desk-clerk", "second-clerk", "demo-second-clerk"})

        beta.call("confirm-dispute-facts", "beta-confirm", {"dispute": "http-dispute"})
        alpha.call("confirm-dispute-facts", "alpha-confirm",
                   {"dispute": "http-dispute", "note": "窗口核对事实"})
        handler_view = clerk.call("view-dispute", "clerk-view", {"dispute": "http-dispute"})
        self.assertEqual(len(handler_view["matches"]), 3)
        self.assertTrue(all(item["match"] for item in handler_view["matches"]))
        clerk.call("record-dispute-comparison", "clerk-compare", {
            "dispute": "http-dispute", "conclusion": "clues_consistent", "note": "线索一致"})
        coordinator.call("cast-dispute-vote", "coord-vote", {
            "dispute": "http-dispute", "verdict": "transfer", "reason": TRANSFER_REASON})
        decision = auditor.call("cast-dispute-vote", "aud-vote", {
            "dispute": "http-dispute", "verdict": "transfer", "reason": TRANSFER_REASON})
        self.assertTrue(decision["joint"])
        self.assertEqual(decision["outcome"], "transfer")

        # 会话隔离：未被选定的同摊位受理员无法读取线索或异议详情。
        with self.assertRaises(Refusal) as caught:
            other_clerk.call("view-dispute", "other-clerk-view", {"dispute": "http-dispute"})
        self.assertEqual(caught.exception.code, "not_found")
        # 异议人经自己的会话看到新边界空页面，旧回执对其不可见。
        beta_case = beta.call("view-case", "beta-case", {"case": CASE})
        self.assertEqual(beta_case["boundary"], 2)
        self.assertTrue(all(item["status"] == "missing" for item in beta_case["items"]))
        with self.assertRaises(Refusal) as caught:
            beta.call("view-certificate", "beta-old-cert", {"certificate": "cert-http-old"})
        self.assertEqual(caught.exception.code, "not_found")

        # 原认领人通过终端 save-evidence 保存自己的旧回执（独占文件），并离线核对。
        alpha_session = self.write_session_file("resident-alpha", alpha_signin, "alpha.session")
        query_doc = self.root / "cert-query.json"
        files.write_document(query_doc, {"certificate": "cert-http-old"})
        receipt = self.root / "alpha-old-receipt.json"
        saved = self.run_terminal(alpha_session, "save-evidence", "view-certificate",
                                  "save-old", str(query_doc), str(receipt))
        self.assertEqual(saved["action"], "view-certificate")
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        receipt_doc = files.read_document(receipt)
        checked = self.desk.verify(receipt_doc)
        self.assertTrue(checked["valid"])
        self.assertEqual(checked["status"], "ownership_transferred")

        # 异议人用自己的终端会话尝试保存同一回执，被隔离拒绝且不产生文件。
        beta_receipt = self.root / "beta-old-receipt.json"
        with self.assertRaises(Refusal) as caught:
            self.run_terminal(beta_session, "save-evidence", "view-certificate",
                              "save-blocked", str(query_doc), str(beta_receipt))
        self.assertEqual(caught.exception.code, "not_found")
        self.assertFalse(beta_receipt.exists())

        # 用原签章配置经命令行复核回执文件。
        key_file = self.root / "marketdesk.signer"
        files.exclusive(key_file, self.key)
        proc = subprocess.run(
            [sys.executable, "-m", "marketdesk", "--db", str(self.database.path),
             "--key", str(key_file), "verify", str(receipt)],
            cwd="/workspace", capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        cli_result = json.loads(proc.stdout)
        self.assertTrue(cli_result["valid"])
        self.assertEqual(cli_result["status"], "ownership_transferred")
        self.assertTrue(self.desk.inspect()["ok"])
