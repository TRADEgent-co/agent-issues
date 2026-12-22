import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import demo  # noqa: E402


class TestDemo(unittest.TestCase):
    def test_demo_runs_all_five_scenarios(self):
        lines = []
        s = demo.Demo(out=lines.append).run()
        out = "\n".join(lines)
        for t in ("1. Auto-fix", "2. Refused", "3. Approval", "4. Never tier", "5. Unknown", "HOLD REMINDER",
                  "APPROVE recorded. Nothing runs.", "rate limit", "UNMATCHED #5"):
            self.assertIn(t, out)
        n = lambda k: s.one("SELECT COUNT(*) n FROM events WHERE kind=?", (k,))["n"]  # noqa: E731
        self.assertEqual((n("action"), n("action_refused"), n("hold_reping"), n("decision")), (1, 1, 1, 1))
        self.assertEqual(s.one("SELECT tier, state FROM incidents WHERE id=4")[:], ("never", "open"))

    def test_main_prints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            demo.Demo().run()
        self.assertTrue(buf.getvalue().startswith("SIMULATED DEMO"))


class TestDemoDocs(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def fresh(self):
        lines = []
        demo.Demo(out=lines.append).run()
        return "\n".join(lines) + "\n"

    def test_docs_demo_output_matches_a_fresh_run(self):
        self.assertEqual((self.ROOT / "docs" / "demo-output.txt").read_text(), self.fresh())

    def test_readme_excerpt_is_taken_from_the_real_output(self):
        readme = (self.ROOT / "README.md").read_text()
        block = readme.split("Real output of `python3 demo.py`", 1)[1].split("```", 2)[1].strip("\n")
        out = self.fresh()
        for line in block.splitlines():
            if line:
                self.assertIn(line, out)
        for t in ("1. Auto-fix", "3. Approval", "Summary"):
            self.assertIn(t, block)


if __name__ == "__main__":
    unittest.main()
