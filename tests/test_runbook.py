import tempfile
import unittest
from pathlib import Path

from helpers import Base, rep, unk  # noqa: F401
from issues.runbook import Runbook, validate


def entry(**kw):
    e = {"id": "x", "title": "t", "scope": "shared", "hosts": ["app-1"], "tier": "auto", "symptom": "s",
         "fix_text": "f", "verify_text": "v"}
    e.update(kw)
    return e


class TestEntries(Base):
    def test_all_six_entries_load_without_errors(self):
        self.assertEqual(self.rb.errors, [])
        self.assertEqual(sorted(self.rb.entries), ["expired-token", "missing-output", "monitor-false-positive",
                                                   "public-endpoint-down", "stale-signature-link", "stalled-job"])

    def test_every_tier_is_represented(self):
        self.assertEqual({e["tier"] for e in self.rb.entries.values()}, {"auto", "approval", "never"})

    def test_never_lists_are_lists_of_whole_rules(self):
        for e in self.rb.entries.values():
            self.assertIsInstance(e.get("never") or [], list)
        self.assertEqual(self.rb.get("expired-token")["never"], ["create, write, rotate or print any secret"])

    def test_validate_rejects_bad_tier_scope_regex_and_unknown_action(self):
        self.assertIn("tier must be one of", " ".join(validate(entry(tier="sometimes"))))
        self.assertIn("scope must be", " ".join(validate(entry(scope="global"))))
        self.assertIn("bad regex", " ".join(validate(entry(match={"regex": ["("]}))))
        self.assertIn("not in the code allowlist", " ".join(validate(entry(action_id="rm_rf"))))
        self.assertIn("missing fix_text", validate(entry(fix_text="")))
        self.assertEqual(validate(entry(action_id="retry_job")), [])

    def test_bad_file_is_skipped_and_reported_not_fatal(self):
        d = Path(tempfile.mkdtemp())
        (d / "good.yaml").write_text("id: good\ntitle: t\nscope: shared\nhosts: [app-1]\ntier: auto\nsymptom: s\n"
                                     "fix_text: f\nverify_text: v\n")
        (d / "bad.yaml").write_text("id: bad\ntier: [unclosed\n")
        (d / "dup.yaml").write_text((d / "good.yaml").read_text())
        rb = Runbook(d).load()
        self.assertEqual(list(rb.entries), ["good"])
        self.assertEqual(len(rb.errors), 2)

    def test_reload_picks_up_a_new_file_without_restart(self):
        d = Path(tempfile.mkdtemp())
        rb = Runbook(d).load()
        self.assertEqual(rb.entries, {})
        (d / "a.yaml").write_text("id: a\ntitle: t\nscope: shared\nhosts: [app-1]\ntier: never\nsymptom: s\n"
                                  "fix_text: f\nverify_text: v\n")
        self.assertIsNotNone(rb.get("a"))


class TestMatching(Base):
    def m(self, **kw):
        e, kind, cands = self.rb.match(rep(**kw))
        return (e or {}).get("id"), kind

    def test_source_and_regex_match(self):
        self.assertEqual(self.m(), ("stalled-job", "matched"))
        self.assertEqual(self.m(source="check:public-endpoint:web", raw="HTTP 000 after 10 s"), ("public-endpoint-down", "matched"))
        self.assertEqual(self.m(source="check:credential:x", raw='{"error": "invalid_grant"}'), ("expired-token", "matched"))

    def test_regex_alone_does_not_match_when_the_source_pattern_differs(self):
        self.assertEqual(self.m(source="check:cpu", raw="timed out"), (None, "unmatched"))

    def test_unknown_text_is_unmatched(self):
        e, kind, cands = self.rb.match(unk())
        self.assertEqual((e, kind, cands), (None, "unmatched", []))

    def test_error_class_names_entry_directly(self):
        self.assertEqual(self.m(source="anything", raw="", error_class="missing-output"), ("missing-output", "matched"))

    def test_error_class_for_a_host_the_entry_does_not_list_is_a_contradiction(self):
        rb = self.rb
        rb.get("expired-token")["hosts"] = ["app-1"]
        try:
            e, kind, _ = rb.match(rep(host="app-2", error_class="expired-token"))
            self.assertEqual(kind, "contradiction")
        finally:
            rb.get("expired-token")["hosts"] = ["app-1", "app-2"]

    def test_tie_between_entries_is_ambiguous(self):
        e = self.rb.get("monitor-false-positive")
        saved = e.get("match")
        e["match"] = {"sources": ["job:*"], "regex": ["timed out"]}
        e["_rx"] = [__import__("re").compile("timed out", 2)]
        try:
            _, kind, cands = self.rb.match(rep())
            self.assertEqual(kind, "ambiguous")
            self.assertEqual(cands, ["monitor-false-positive", "stalled-job"])
        finally:
            e["match"] = saved
            e["_rx"] = [__import__("re").compile(r, 2) for r in saved.get("regex") or []]

    def test_exclude_sources_refuses_a_source_even_with_its_error_class(self):
        e = self.rb.get("stalled-job")
        e["match"]["exclude_sources"] = ["job:billing-*"]
        try:
            self.assertEqual(self.m(source="job:billing-run", error_class="stalled-job"), (None, "unmatched"))
        finally:
            del e["match"]["exclude_sources"]


if __name__ == "__main__":
    unittest.main()
