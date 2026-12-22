"""Source scans: the safety rules that are easiest to break by accident."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = {p: p.read_text() for p in [*ROOT.glob("issues/*.py"), *ROOT.glob("checks/*.py"), ROOT / "demo.py"]}


class TestStatic(unittest.TestCase):
    def test_only_actions_py_runs_commands(self):
        rx = re.compile(r"subprocess|os\.system|os\.popen|\bexec\(|shell=True")
        offenders = [p.name for p, s in CODE.items() if rx.search(s) and p.name != "actions.py"]
        self.assertEqual(offenders, [])

    def test_actions_never_use_a_shell(self):
        s = (ROOT / "issues" / "actions.py").read_text()
        self.assertNotIn("shell=True", s)
        self.assertNotRegex(s, r'"(sh|bash)", "-c"')

    def test_no_model_calls(self):
        rx = re.compile(r"(?i)anthropic|openai|completions|messages\.create|/v1/chat")
        offenders = [p.name for p, s in CODE.items() if rx.search(s)]
        self.assertEqual(offenders, [])

    def test_checks_are_read_only(self):
        s = (ROOT / "checks" / "reporter.py").read_text()
        self.assertNotRegex(s, r"systemctl|docker|kill|os\.remove|shutil\.rmtree")


if __name__ == "__main__":
    unittest.main()
