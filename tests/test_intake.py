import json
import unittest

from helpers import KEYS, Base, rep
from issues import config, engine


class TestIntake(Base):
    def test_unknown_key_is_rejected_and_logged(self):
        st, r = engine.process_report(self.s, self.rb, self.hosts, rep(), "wrong-key")
        self.assertEqual((st, r["accepted"]), (401, False))
        self.assertEqual(self.kinds(), ["rejected"])
        self.assertEqual(self.s.one("SELECT accepted FROM reports")["accepted"], 0)

    def test_a_host_cannot_report_for_another_host(self):
        st, r = engine.process_report(self.s, self.rb, self.hosts, rep(host="app-2"), KEYS["app-1"])
        self.assertEqual(st, 403)
        self.assertIn("does not match", r["error"])

    def test_unregistered_sandbox_is_refused(self):
        self.assertEqual(self.post(rep(sandbox="/etc"))[0], 403)

    def test_missing_fields_and_bad_status(self):
        self.assertEqual(self.post(rep(symptom=""))[0], 400)
        self.assertEqual(self.post(rep(status="sideways"))[0], 400)
        self.assertEqual(engine.process_report(self.s, self.rb, self.hosts, ["not", "a", "dict"], KEYS["app-1"])[0], 400)

    def test_resend_of_the_same_report_is_idempotent(self):
        b = rep()
        self.post(b)
        st, r = self.post(b)
        self.assertEqual((st, r.get("duplicate")), (200, True))
        self.assertEqual(self.s.one("SELECT COUNT(*) n FROM incidents")["n"], 1)

    def test_secrets_are_redacted_before_storage(self):
        self.post(rep(raw="auth failed token=hunter2hunter2 key sk-EXAMPLEEXAMPLE123 mail ops@example.com"))
        stored = json.dumps([dict(r) for r in self.s.q("SELECT * FROM reports")])
        for s in ("hunter2hunter2", "sk-EXAMPLEEXAMPLE123", "ops@example.com"):
            self.assertNotIn(s, stored)
        self.assertIn("[REDACTED", stored)

    def test_long_raw_keeps_the_tail(self):
        self.post(rep(raw="x" * (config.MAX_RAW + 100) + "LAST LINE"))
        body = json.loads(self.s.one("SELECT body_json FROM reports WHERE accepted=1")["body_json"])
        self.assertEqual(len(body["raw"]), config.MAX_RAW)
        self.assertTrue(body["raw"].endswith("LAST LINE"))

    def test_log_tables_are_append_only(self):
        self.post(rep())
        for t in ("reports", "events"):
            with self.assertRaises(Exception):
                self.s.db.execute(f"DELETE FROM {t}")
            with self.assertRaises(Exception):
                self.s.db.execute(f"UPDATE {t} SET id=id")


if __name__ == "__main__":
    unittest.main()
