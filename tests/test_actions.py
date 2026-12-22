import unittest

from helpers import Base, rep
from issues import actions, engine


class TestRetryJob(Base):
    def test_retry_runs_once_after_60s_with_a_fixed_argv_and_verifies(self):
        _, r = self.post(rep())
        iid = r["incident_id"]
        self.assertEqual(r["state"], "auto_fix")
        self.tick()
        self.assertEqual(self.calls, [])                                        # not before the delay
        self.advance(seconds=60)
        self.tick()
        self.assertEqual(self.calls, [["systemctl", "start", "nightly-export.service"],
                                      ["systemctl", "show", "nightly-export.service", "-p", "Result"]])
        self.assertTrue(self.ev("verify", iid)[0]["ok"])
        self.assertIn("AUTO-FIX", self.outbox("action")[0]["payload_json"])
        self.assertEqual(self.s.incident(iid)["state"], "auto_fix")             # waits for the source to recover
        self.post(rep(status="recovered"))
        self.assertEqual(self.s.incident(iid)["state"], "resolved")

    def test_failed_verify_escalates_without_a_second_attempt(self):
        self.verify_out = "Result=exit-code"
        _, r = self.post(rep())
        self.advance(seconds=60)
        self.tick()
        self.advance(minutes=10)
        self.tick()
        inc = self.s.incident(r["incident_id"])
        self.assertEqual(inc["state"], "open")
        self.assertIn("verify FAILED", inc["note"])
        self.assertEqual(sum(1 for c in self.calls if c[1] == "start"), 1)
        self.assertIn("AUTO-FIX ALREADY TRIED", self.s.handoff(inc["id"]))

    def test_rate_limit_refuses_a_second_action_on_the_same_target(self):
        _, r = self.post(rep())
        self.advance(seconds=60)
        self.tick()
        self.post(rep(status="recovered"))
        self.advance(minutes=10)
        _, r2 = self.post(rep())
        self.advance(seconds=60)
        self.tick()
        refused = self.ev("action_refused", r2["incident_id"])
        self.assertEqual(len(refused), 1)
        self.assertIn("rate limit", refused[0]["reasons"][0])
        self.assertEqual(self.s.incident(r2["incident_id"])["state"], "open")
        self.assertEqual(sum(1 for c in self.calls if c[1] == "start"), 1)

    def test_rate_limit_clears_after_30_minutes(self):
        self.post(rep())
        self.advance(seconds=60)
        self.tick()
        self.post(rep(status="recovered"))
        self.advance(minutes=31)
        self.post(rep())
        self.advance(seconds=60)
        self.tick()
        self.assertEqual(sum(1 for c in self.calls if c[1] == "start"), 2)

    def test_host_ceiling_two_actions_per_30_min(self):
        for job in ("nightly-export.service", "invoice-sync.service"):
            self.post(rep(source=f"job:{job}"))
        self.post(rep(source="check:public-endpoint:web", raw="HTTP 000"))
        self.advance(seconds=60)
        self.tick()
        refused = self.ev("action_refused")
        self.assertEqual(len(refused), 1)
        self.assertIn("host ceiling", " ".join(refused[0]["reasons"]))

    def test_kill_switch_off_means_no_action_and_the_normal_tier_path(self):
        self.s.set("autofix", "off")
        _, r = self.post(rep())
        self.assertEqual(r["state"], "watching")                                 # stalled-job needs 3 in a row
        self.advance(minutes=5)
        self.tick()
        self.assertEqual(self.calls, [])

    def test_job_not_on_the_retry_list_is_never_retried(self):
        _, r = self.post(rep(source="job:ledger-append.service"))
        self.assertEqual(r["state"], "watching")
        self.assertIsNone(actions.for_incident(self.s.incident(r["incident_id"]), self.rb.get("stalled-job")))

    def test_never_acts_on_another_host(self):
        _, r = self.post(rep(host="app-2"), host="app-2")
        self.assertEqual(r["state"], "watching")
        self.advance(minutes=5)
        self.tick()
        self.assertEqual(self.calls, [])

    def test_entry_cannot_name_an_action_outside_the_allowlist(self):
        self.assertEqual(set(actions.ALLOWLIST), {"retry_job", "recreate_sidecar"})
        self.assertIsNone(actions.for_incident(self.s.incident(self.post(rep())[1]["incident_id"]), {"action_id": "shell"}))

    def test_still_failing_after_the_fix_escalates_at_threshold(self):
        _, r = self.post(rep())
        self.advance(seconds=60)
        self.tick()
        for _ in range(2):
            self.post(rep())
        self.assertEqual(self.s.incident(r["incident_id"])["state"], "open")
        self.assertIn("still failing after the auto-fix", self.s.incident(r["incident_id"])["note"])

    def test_not_recovered_45_min_after_the_fix_escalates(self):
        _, r = self.post(rep())
        self.advance(seconds=60)
        self.tick()
        self.advance(minutes=46)
        self.tick()
        self.assertEqual(self.s.incident(r["incident_id"])["state"], "open")


class TestRecreateSidecar(Base):
    def post_endpoint(self):
        return self.post(rep(source="check:public-endpoint:web", raw="HTTP 000 after 10 s"))[1]["incident_id"]

    def test_first_probe_passing_skips_the_action(self):
        self.probes = [(True, "HTTP 200")]
        iid = self.post_endpoint()
        self.tick()
        self.assertEqual(self.calls, [])
        self.assertIn("1st probe passed", self.ev("action_skipped", iid)[0]["why"])

    def test_two_failed_probes_recreate_then_verify(self):
        self.probes = [(False, "timeout"), (False, "timeout"), (False, "502"), (True, "HTTP 200")]
        iid = self.post_endpoint()
        self.tick()
        self.assertEqual(self.calls, [["docker", "compose", "up", "-d", "--force-recreate"]])
        v = self.ev("verify", iid)[0]
        self.assertTrue(v["ok"])
        self.assertIn("after 15 s", v["result"])

    def test_verify_failing_for_3_min_escalates(self):
        self.probes = [(False, "timeout")] * 20
        iid = self.post_endpoint()
        self.tick()
        self.assertFalse(self.ev("verify", iid)[0]["ok"])
        self.assertEqual(self.s.incident(iid)["state"], "open")

    def test_command_error_is_caught_and_escalated(self):
        def boom(argv, timeout=600, cwd=None):
            raise OSError("docker not found")
        actions.SH = boom
        self.probes = [(False, "x"), (False, "x")]
        iid = self.post_endpoint()
        self.tick()
        self.assertIn("exit -1", self.ev("verify", iid)[0]["result"])
        self.assertEqual(self.s.incident(iid)["state"], "open")


class TestNoActionOutsideAuto(Base):
    """A Never or Approval item can only record a decision. No code path reaches an action for those tiers."""

    def test_validation_refuses_an_action_id_on_a_non_auto_entry(self):
        from issues.runbook import validate
        base = {"id": "x", "title": "t", "scope": "shared", "hosts": ["app-1"], "symptom": "s", "fix_text": "f",
                "verify_text": "v", "action_id": "retry_job"}
        for tier in ("never", "approval"):
            self.assertIn("only an auto-tier entry may name an action_id", validate({**base, "tier": tier}))
        self.assertEqual(validate({**base, "tier": "auto"}), [])

    def test_never_entry_naming_an_action_still_runs_nothing(self):
        e = self.rb.get("expired-token")                    # bypass validation: force an action onto a Never entry
        e["action_id"] = "retry_job"
        e["match"] = {"sources": ["job:*"], "regex": ["invalid_grant"]}
        e["_rx"] = [__import__("re").compile("invalid_grant")]
        try:
            _, r = self.post(rep(raw="refresh failed: invalid_grant"))
            iid = r["incident_id"]
            self.assertEqual((self.s.incident(iid)["entry_id"], r["state"]), ("expired-token", "open"))
            self.assertIsNone(actions.for_incident(self.s.incident(iid), e))
            for decision in ("HOLD", "APPROVE"):
                engine.record_decision(self.s, iid, decision, "op")
                self.advance(hours=100)
                self.tick()
            self.assertEqual(self.calls, [])
            self.assertFalse({"action", "action_scheduled", "verify"} & set(self.kinds()))
        finally:
            e["action_id"] = None
            e["match"] = {"regex": ["invalid_grant", "token (has )?expired", r"\b401\b.*unauthori[sz]ed"]}
            e["_rx"] = [__import__("re").compile(x, 2) for x in e["match"]["regex"]]


if __name__ == "__main__":
    unittest.main()
