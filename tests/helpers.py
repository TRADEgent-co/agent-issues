"""Shared fixtures: an in-memory store, the repo's runbook, one registered host, a fake clock and fake seams.
Nothing in the test suite runs a real command or touches the network."""
import itertools
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from issues import actions, engine, store as S  # noqa: E402
from issues.hosts import Hosts, key_hash  # noqa: E402
from issues.notify import ConsoleNotifier  # noqa: E402
from issues.runbook import Runbook  # noqa: E402

KEYS = {"app-1": "k-app-1", "app-2": "k-app-2"}
HOSTS = {"hosts": {"app-1": {"sandboxes": ["/srv/app"], "key_sha256": key_hash(KEYS["app-1"])},
                   "app-2": {"sandboxes": ["/srv/app"], "key_sha256": key_hash(KEYS["app-2"])}}}
_n = itertools.count(1)


def rep(host="app-1", **kw):
    r = {"report_id": f"t-{next(_n)}", "host": host, "sandbox": "/srv/app", "agent": "billing-agent",
         "source": "job:nightly-export.service", "error_class": "unknown", "status": "failing",
         "symptom": "nightly-export failed", "raw": "upstream call timed out (exit code 1)", "consecutive_failures": 1}
    r.update(kw)
    return r


def unk(**kw):
    kw.setdefault("source", "check:queue-depth:inbound")
    kw.setdefault("symptom", "frobnicator returned 7")
    kw.setdefault("raw", "frob: 7")
    return rep(**kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.t = datetime(2030, 1, 7, 9, 0, tzinfo=timezone.utc)
        S.set_clock(lambda: self.t)
        self.calls, self.probes = [], []
        self.verify_out = "Result=success"
        self._seams = (actions.SH, actions.PROBE, actions.SLEEP)
        actions.SH, actions.SLEEP = self.sh, (lambda s: None)
        actions.PROBE = lambda: self.probes.pop(0) if self.probes else (False, "probe failed")
        self.s = S.Store(":memory:")
        self.s.set("autofix", "on")
        self.rb = Runbook().load()
        self.hosts = Hosts(data=HOSTS)
        self.sent = []
        self.notifier = ConsoleNotifier(out=self.sent.append)

    def tearDown(self):
        actions.SH, actions.PROBE, actions.SLEEP = self._seams
        S.set_clock(None)

    def sh(self, argv, timeout=600, cwd=None):
        self.calls.append(argv)
        if argv[:2] == ["systemctl", "show"]:
            return 0, self.verify_out
        return 0, ""

    def advance(self, **kw):
        self.t += timedelta(**kw)

    def post(self, body, host="app-1"):
        return engine.process_report(self.s, self.rb, self.hosts, body, KEYS[host])

    def tick(self):
        engine.tick(self.s, self.rb)

    def kinds(self, iid=None):
        sql, a = ("SELECT kind FROM events WHERE incident_id=? ORDER BY id", (iid,)) if iid else ("SELECT kind FROM events ORDER BY id", ())
        return [r["kind"] for r in self.s.q(sql, a)]

    def ev(self, kind, iid=None):
        rows = self.s.q("SELECT * FROM events WHERE kind=?" + (" AND incident_id=?" if iid else "") + " ORDER BY id",
                        (kind, iid) if iid else (kind,))
        return [json.loads(r["detail_json"] or "{}") for r in rows]

    def outbox(self, role=None):
        return self.s.q("SELECT * FROM outbox" + (" WHERE role=?" if role else "") + " ORDER BY id", (role,) if role else ())
