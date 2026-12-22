import unittest

from helpers import Base, rep, unk
from issues import engine, templates


class TestTiers(Base):
    def test_unknown_issue_escalates_with_a_handoff(self):
        _, r = self.post(unk())
        inc = self.s.incident(r["incident_id"])
        self.assertEqual((inc["kind"], inc["state"]), ("unmatched", "open"))
        self.assertEqual([o["role"] for o in self.outbox()], ["escalation", "handoff"])
        h = self.s.handoff(inc["id"])
        self.assertIn("RUNBOOK ENTRY: none", h)
        for rule in templates.HARD_RULES:
            self.assertIn(rule, h)

    def test_never_tier_escalates_and_runs_nothing(self):
        _, r = self.post(rep(source="check:credential:invoice-api", raw='{"error": "invalid_grant"}'))
        inc = self.s.incident(r["incident_id"])
        self.assertEqual((inc["entry_id"], inc["tier"], inc["state"]), ("expired-token", "never", "open"))
        self.advance(hours=1)
        self.tick()
        self.assertEqual(self.calls, [])
        self.assertNotIn("action", self.kinds())
        self.assertIn("never creates or writes a secret", self.s.handoff(inc["id"]))

    def test_below_threshold_watches_then_escalates(self):
        b = dict(source="check:missing-output:weekly-report", symptom="no file", raw="no file")
        _, r = self.post(rep(**b))
        self.assertEqual(r["state"], "watching")
        self.assertEqual(self.outbox(), [])
        _, r2 = self.post(rep(**b))
        self.assertEqual((r2["incident_id"], r2["state"]), (r["incident_id"], "open"))
        self.assertEqual(self.s.incident(r["incident_id"])["consecutive_failures"], 2)

    def test_always_escalate_skips_the_threshold(self):
        e = self.rb.get("missing-output")
        e["always_escalate"] = True
        try:
            _, r = self.post(rep(source="check:missing-output:x", symptom="no file"))
            self.assertEqual(r["state"], "open")
        finally:
            del e["always_escalate"]

    def test_recovered_report_resolves_and_edits_the_message(self):
        _, r = self.post(unk())
        self.notifier.deliver(self.s, self.rb)
        _, r2 = self.post(unk(status="recovered", report_id="rec-1"))
        self.assertEqual(r2["state"], "resolved")
        self.assertEqual(self.outbox()[-1]["role"], "escalation_edit")

    def test_recovered_with_nothing_open_is_logged_only(self):
        _, r = self.post(unk(status="recovered"))
        self.assertIsNone(r["incident_id"])
        self.assertEqual(self.kinds(), ["recovered_no_open"])


class TestDecisions(Base):
    def open_one(self):
        _, r = self.post(unk())
        return r["incident_id"]

    def test_silence_expires_to_hold_never_to_approve(self):
        iid = self.open_one()
        self.advance(hours=11, minutes=59)
        self.tick()
        self.assertIsNone(self.s.incident(iid)["decision"])
        self.advance(minutes=2)
        self.tick()
        inc = self.s.incident(iid)
        self.assertEqual((inc["decision"], inc["decision_by"]), ("HOLD", "expired"))
        self.assertEqual(self.ev("expired", iid), [{"decision": "HOLD", "ran": False}])
        self.assertNotIn("action", self.kinds())

    def test_stale_button_is_refused(self):
        iid = self.open_one()
        ok, msg = engine.record_decision(self.s, iid, "APPROVE", "op", nonce="bad")
        self.assertFalse(ok)
        self.assertIn("older message", msg)
        self.assertEqual(self.kinds(iid)[-1], "decision_refused")

    def test_first_approve_or_deny_wins_and_runs_nothing(self):
        iid = self.open_one()
        ok, msg = engine.record_decision(self.s, iid, "APPROVE", "op", nonce=self.s.incident(iid)["nonce"])
        self.assertTrue(ok)
        self.assertIn("Nothing runs", msg)
        self.assertFalse(engine.record_decision(self.s, iid, "DENY", "op")[0])
        self.assertEqual(self.ev("decision", iid)[0]["ran"], False)
        self.assertEqual(self.calls, [])

    def test_hold_is_not_final(self):
        iid = self.open_one()
        self.assertTrue(engine.record_decision(self.s, iid, "HOLD", "op")[0])
        self.assertTrue(engine.record_decision(self.s, iid, "APPROVE", "op")[0])
        self.assertFalse(engine.record_decision(self.s, iid, "DENY", "op")[0])
        self.assertEqual(self.ev("decision", iid)[-1]["was"], "HOLD")

    def test_no_decision_on_a_resolved_incident(self):
        iid = self.open_one()
        self.post(unk(status="recovered"))
        ok, msg = engine.record_decision(self.s, iid, "APPROVE", "op")
        self.assertFalse(ok)
        self.assertIn("Not waiting", msg)


if __name__ == "__main__":
    unittest.main()
