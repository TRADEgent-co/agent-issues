# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml>=6"]
# ///
"""Simulated demo: five failures through the real engine, runbook and guards.

Nothing here touches your machine. The clock is fake, the database is in memory, and the command runner is a stub
that prints what would have run. Run: python3 demo.py"""
import itertools
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from checks.reporter import Check  # noqa: E402
from issues import actions, engine, store as S  # noqa: E402
from issues.hosts import Hosts, key_hash  # noqa: E402
from issues.notify import ConsoleNotifier  # noqa: E402
from issues.runbook import Runbook  # noqa: E402

HOST, SANDBOX, KEY = "app-1", "/srv/app", "demo-key-app-1"
START = datetime(2030, 1, 7, 9, 0, tzinfo=timezone.utc)
CLOCK = {"t": START}
COMMANDS = []


def fake_sh(argv, timeout=600, cwd=None):
    COMMANDS.append(" ".join(argv))
    if argv[:2] == ["systemctl", "show"]:
        return 0, "Result=success"
    return 0, ""


def advance(**kw):
    CLOCK["t"] += timedelta(**kw)


class Demo:
    def __init__(self, out=print):
        self.out = out
        CLOCK["t"] = START
        COMMANDS.clear()
        S.set_clock(lambda: CLOCK["t"])
        actions.SH, actions.SLEEP = fake_sh, lambda s: None
        actions.PROBE = lambda: (False, "simulated probe failure")
        self.s = S.Store(":memory:")
        self.s.set("autofix", "on")
        self.rb = Runbook().load()
        self.hosts = Hosts(data={"hosts": {HOST: {"sandboxes": [SANDBOX], "key_sha256": key_hash(KEY)}}})
        self.state = {}
        ids = itertools.count(1)
        self.report_id = lambda: f"r-{next(ids):04d}"
        full = {4, 5}                                             # print these handoffs in full; summarize the rest
        self.notifier = ConsoleNotifier(out, show_full=lambda row: row["incident_id"] in full)

    def sink(self, body):
        return engine.process_report(self.s, self.rb, self.hosts, body, KEY)[1]

    def check(self, name, source, ok, error_class="unknown", symptom="", raw=""):
        c = Check(name, HOST, SANDBOX, self.sink, agent="billing-agent", state=self.state.setdefault(name, {}),
                  report_id=self.report_id, clock=lambda: CLOCK["t"])
        c.item(source, ok, error_class, symptom, raw)
        c.finish()
        return c.responses[-1] if c.responses else None

    def tick(self):
        engine.tick(self.s, self.rb)
        self.flush()

    def flush(self):
        self.notifier.deliver(self.s, self.rb)

    def say(self, text):
        self.out(f"{S.show(CLOCK['t'])}  {text}")
        self.flush()

    def title(self, text):
        self.out("\n" + text + "\n" + "-" * len(text))

    def run(self):
        self.out("SIMULATED DEMO: fake clock, in-memory database, no commands are executed.")
        self.out(f"Runbook: {len(self.rb.entries)} entries loaded ({', '.join(sorted(self.rb.entries))})")

        self.title("1. Auto-fix: a job fails, the agent retries it once, verify passes")
        r = self.check("jobs", "job:nightly-export.service", False, symptom="nightly-export failed",
                       raw="upstream call timed out after 30 s (exit code 1)")
        self.say(f"report -> incident #{r['incident_id']} matched {r['entry']}, state {r['state']} (retry due in 60 s)")
        advance(seconds=60)
        self.tick()
        advance(minutes=5)
        r = self.check("jobs", "job:nightly-export.service", True)
        self.say(f"next check passes -> incident #{r['incident_id']} {r['state']}")

        self.title("2. Refused: the same job fails again 10 minutes later; the rate limit refuses a second retry")
        advance(minutes=4)
        r = self.check("jobs", "job:nightly-export.service", False, symptom="nightly-export failed",
                       raw="upstream call timed out after 30 s (exit code 1)")
        self.say(f"report -> incident #{r['incident_id']} matched {r['entry']}, retry scheduled")
        advance(seconds=60)
        self.tick()
        advance(minutes=5)
        r = self.check("jobs", "job:nightly-export.service", True)
        self.say(f"next scheduled run passes on its own -> incident #{r['incident_id']} {r['state']}")

        self.title("3. Approval: output missing twice in a row; nobody answers; HOLD; reminder; a human approves")
        advance(minutes=1)
        r = self.check("outputs", "check:missing-output:weekly-report", False, symptom="weekly-report wrote no file today",
                       raw="no /srv/app/out/weekly-2030-01-07.csv")
        self.say(f"1st report -> incident #{r['incident_id']} {r['state']} (this entry needs 2 in a row)")
        advance(minutes=15)
        self.check("outputs", "check:missing-output:weekly-report", False, symptom="weekly-report wrote no file today",
                   raw="no /srv/app/out/weekly-2030-01-07.csv")
        self.say("2nd report -> threshold met: approval request sent")
        iid = r["incident_id"]
        advance(hours=12)
        self.say("12 h pass with no answer")
        self.tick()
        advance(hours=72)
        self.say("72 h on HOLD: the item is sent again")
        self.tick()
        ok, msg = engine.record_decision(self.s, iid, "APPROVE", "operator", nonce=self.s.incident(iid)["nonce"])
        self.say(f"operator presses APPROVE -> {msg}")
        self.flush()

        self.title("4. Never tier: an expired token; no action is allowed, so it goes to a human with a handoff")
        advance(minutes=10)
        r = self.check("credentials", "check:credential:invoice-api", False, symptom="invoice-api token refresh failed",
                       raw='POST /oauth/token -> 400 {"error": "invalid_grant"}')
        self.say(f"report -> incident #{r['incident_id']} matched {r['entry']} (tier never), state {r['state']}")

        self.title("5. Unknown: a failure no runbook entry matches is escalated with a handoff")
        advance(minutes=10)
        r = self.check("queues", "check:queue-depth:inbound", False, symptom="inbound queue depth 4120, normal is under 50",
                       raw="queue inbound depth=4120 oldest=37m")
        self.say(f"report -> incident #{r['incident_id']} {r['kind']}, state {r['state']}")

        self.title("Summary")
        rows = self.s.q("SELECT id, entry_id, tier, state, decision FROM incidents ORDER BY id")
        for x in rows:
            self.out(f"  #{x['id']}  {x['entry_id'] or 'unmatched':<16} tier {x['tier'] or '-':<9} "
                     f"state {x['state']:<9} decision {x['decision'] or '-'}")
        n = lambda k: self.s.one("SELECT COUNT(*) n FROM events WHERE kind=?", (k,))["n"]  # noqa: E731
        self.out(f"  actions run: {n('action')} · refused: {n('action_refused')} · escalations: {n('escalated')} · "
                 f"hold reminders: {n('hold_reping')} · decisions recorded: {n('decision')}")
        self.out("  commands the stub received (none were executed): " + ("; ".join(COMMANDS) or "none"))
        S.set_clock(None)
        return self.s


if __name__ == "__main__":
    Demo().run()
