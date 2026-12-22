import json
import tempfile
import unittest
from pathlib import Path

from checks.reporter import Check


class TestCheck(unittest.TestCase):
    def setUp(self):
        self.sent, self.state = [], {}

    def run_once(self, results, state_file=None):
        c = Check("demo", "app-1", "/srv/app", self.sent.append, state=None if state_file else self.state, state_file=state_file)
        for src, ok in results:
            c.item(src, ok, symptom="broken", raw="token=abcdefabcdef failed")
        return c.finish()

    def test_counts_consecutive_failures(self):
        for _ in range(3):
            self.run_once([("a", False)])
        self.assertEqual([b["consecutive_failures"] for b in self.sent], [1, 2, 3])

    def test_one_recovered_report_then_silence(self):
        self.run_once([("a", False)])
        self.run_once([("a", True)])
        self.run_once([("a", True)])
        self.assertEqual([b["status"] for b in self.sent], ["failing", "recovered"])

    def test_passing_item_never_reports(self):
        self.run_once([("a", True)])
        self.assertEqual(self.sent, [])

    def test_item_that_disappears_is_closed_as_recovered(self):
        self.run_once([("a", False)])
        hb = self.run_once([])
        self.assertEqual(self.sent[-1]["status"], "recovered")
        self.assertEqual(self.sent[-1]["symptom"], "no longer present")
        self.assertTrue(hb["ok"])

    def test_reports_are_redacted_before_they_leave(self):
        self.run_once([("a", False)])
        self.assertNotIn("abcdefabcdef", json.dumps(self.sent))

    def test_state_survives_between_runs_in_a_file(self):
        f = Path(tempfile.mkdtemp()) / "state.json"
        self.run_once([("a", False)], state_file=f)
        self.run_once([("a", False)], state_file=f)
        self.assertEqual(self.sent[-1]["consecutive_failures"], 2)


if __name__ == "__main__":
    unittest.main()
