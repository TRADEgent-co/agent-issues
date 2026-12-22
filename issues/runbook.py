"""Runbook entries are data: one YAML file per entry under runbook/entries/.
Re-read when a file changes (mtime cache), so a new entry needs no deploy. A file that fails to parse or validate is
skipped and listed in Runbook.errors; it never breaks intake."""
import fnmatch
import re
from pathlib import Path

import yaml

from . import config

TIERS = {"auto", "approval", "never"}
REQUIRED = ("id", "title", "scope", "hosts", "tier", "symptom", "fix_text", "verify_text")


class Runbook:
    def __init__(self, root=None):
        self.root = Path(root or config.ENTRIES_DIR)
        self._sig = None
        self.entries, self.errors = {}, []

    def load(self):
        files = sorted(self.root.rglob("*.yaml"))
        sig = tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)
        if sig == self._sig:
            return self
        entries, errors = {}, []
        for f in files:
            try:
                e = yaml.safe_load(f.read_text())
                problems = validate(e)
                if problems:
                    errors.append(f"{f.relative_to(self.root)}: {'; '.join(problems)}")
                    continue
                if e["id"] in entries:
                    errors.append(f"{f.relative_to(self.root)}: duplicate id {e['id']}")
                    continue
                e["_file"] = str(f.relative_to(self.root))
                e["_rx"] = [re.compile(r, re.I) for r in (e.get("match") or {}).get("regex") or []]
                entries[e["id"]] = e
            except Exception as ex:                      # noqa: BLE001  (bad data file: skip, report)
                errors.append(f"{f.relative_to(self.root)}: {type(ex).__name__}: {ex}")
        self.entries, self.errors, self._sig = entries, errors, sig
        return self

    def get(self, eid):
        return self.load().entries.get(eid)

    def match(self, report):
        """-> (entry or None, kind, candidate ids). kind: matched | unmatched | ambiguous | contradiction."""
        self.load()
        host, ec = report["host"], (report.get("error_class") or "unknown").strip()
        if ec and ec.lower() != "unknown":
            e = self.entries.get(ec)
            if e and excluded(e, report.get("source") or ""):
                e = None                                      # the entry refuses this source: match on source/symptom instead
            if e:
                if host in e["hosts"]:
                    return e, "matched", [e["id"]]
                return e, "contradiction", [e["id"]]          # entry exists but does not list this host
            # an error_class we don't know: fall through to symptom matching, then unmatched
        text = f"{report.get('symptom') or ''}\n{report.get('raw') or ''}"
        src = report.get("source") or ""
        shared = [e for e in self.entries.values() if e["scope"] == "shared" and host in e["hosts"]]
        scoped = [e for e in self.entries.values() if e["scope"] == "host" and host in e["hosts"]]
        for pool in (shared, scoped):                         # shared entries first, then host-scoped ones
            scored = [(s, e) for e in pool if (s := score(e, src, text))]
            if not scored:
                continue
            top = max(s for s, _ in scored)
            best = sorted(e["id"] for s, e in scored if s == top)
            if len(best) > 1:
                return None, "ambiguous", best
            return self.entries[best[0]], "matched", best
        return None, "unmatched", []


def score(e, source, text):
    """0 = no match. Every condition the entry specifies must pass; more conditions = more specific."""
    m = e.get("match") or {}
    if excluded(e, source):
        return 0
    srcs, rx = m.get("sources") or [], e["_rx"]
    if not srcs and not rx:
        return 0                                              # host-scoped entries: error_class only
    if srcs and not any(fnmatch.fnmatch(source, p) for p in srcs):
        return 0
    if rx and not any(r.search(text) for r in rx):
        return 0
    return (2 if srcs else 0) + (1 if rx else 0)


def excluded(e, source):
    """match.exclude_sources: sources this entry must never take, whatever the error_class says."""
    return any(fnmatch.fnmatch(source, p) for p in ((e.get("match") or {}).get("exclude_sources") or []))


def validate(e):
    if not isinstance(e, dict):
        return ["not a mapping"]
    p = [f"missing {k}" for k in REQUIRED if not e.get(k)]
    if e.get("tier") not in TIERS:
        p.append(f"tier must be one of {sorted(TIERS)}")
    if e.get("scope") not in ("shared", "host"):
        p.append("scope must be shared or host")
    if not isinstance(e.get("hosts"), list):
        p.append("hosts must be a list")
    for r in ((e.get("match") or {}).get("regex") or []):
        try:
            re.compile(r)
        except re.error as ex:
            p.append(f"bad regex {r!r}: {ex}")
    aid = e.get("action_id")
    if aid is not None:
        from .actions import ALLOWLIST
        if aid not in ALLOWLIST:
            p.append(f"action_id {aid!r} is not in the code allowlist")
        if e.get("tier") != "auto":
            p.append("only an auto-tier entry may name an action_id")
    return p
