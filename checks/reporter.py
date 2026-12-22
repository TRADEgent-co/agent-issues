"""The check side. A check calls item() once per thing it watches; this class remembers each item's state between
runs, counts consecutive failures, and sends a report on every failure and one 'recovered' report when it passes again.
Checks are read-only: they observe and report, and never fix anything."""
import itertools
import json
from datetime import datetime, timezone
from pathlib import Path

from issues.redact import redact

_ids = itertools.count(1)


def default_report_id():
    return f"r-{next(_ids):04d}"


class Check:
    """One run of one check. sink(body) delivers a report (in-process here; over HTTP in the private version)."""

    def __init__(self, name, host, sandbox, sink, agent="host", state=None, state_file=None, report_id=default_report_id,
                 clock=lambda: datetime.now(timezone.utc)):
        self.name, self.host, self.sandbox, self.sink, self.agent = name, host, sandbox, sink, agent
        self.state_file, self.report_id, self.clock = state_file, report_id, clock
        if state is None and state_file and Path(state_file).exists():
            state = json.loads(Path(state_file).read_text())
        self.items = state if state is not None else {}
        self.seen, self.failing, self.responses = set(), [], []

    def _now(self):
        return self.clock().strftime("%Y-%m-%dT%H:%M:%SZ")

    def _send(self, body):
        body = {"report_id": self.report_id(), "ts": self._now(), "host": self.host, "sandbox": self.sandbox,
                "agent": self.agent, **body}
        body["raw"] = redact(body.get("raw") or "")[-8000:]
        body["symptom"] = redact(body.get("symptom") or "")[:400]
        self.responses.append(self.sink(body))

    def item(self, source, ok, error_class="unknown", symptom="", raw="", client_impact=""):
        self.seen.add(source)
        it = self.items.setdefault(source, {"failing": False, "cf": 0, "last_healthy": None})
        if ok:
            if it["failing"]:
                self._send({"source": source, "error_class": it.get("error_class") or error_class, "status": "recovered",
                            "symptom": symptom or "check passes again", "last_healthy": self._now(), "consecutive_failures": 0})
            it.update(failing=False, cf=0, last_healthy=self._now())
            return
        it.update(failing=True, cf=it["cf"] + 1, error_class=error_class)
        self.failing.append(source)
        self._send({"source": source, "error_class": error_class, "status": "failing", "symptom": symptom, "raw": raw,
                    "last_healthy": it["last_healthy"], "consecutive_failures": it["cf"], "client_impact": client_impact})

    def finish(self):
        """Items that were failing and are no longer reported at all are closed as recovered."""
        for src, it in self.items.items():
            if it["failing"] and src not in self.seen:
                self._send({"source": src, "error_class": it.get("error_class") or "unknown", "status": "recovered",
                            "symptom": "no longer present", "last_healthy": self._now(), "consecutive_failures": 0})
                it.update(failing=False, cf=0, last_healthy=self._now())
        if self.state_file:
            Path(self.state_file).write_text(json.dumps(self.items, sort_keys=True))
        return {"check": self.name, "ok": not self.failing, "items": len(self.seen), "failing": self.failing}
