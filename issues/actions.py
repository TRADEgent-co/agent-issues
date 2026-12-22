"""The ONLY place the issues agent may act. A runbook entry can name an action_id; it can never add one.

Two example actions, both on the agent's own host (LOCAL_HOST). Nothing here ever acts on another host.
  retry_job          re-run a failed job once, 60 s after pickup, if the job is on the retry list
  recreate_sidecar   recreate the public-ingress sidecar, only after two failed probes 2 min apart

Every action, in order (engine.run_action drives it):
  1. precheck (outside the lock)
  2. guards (right before acting): kill switch, 1 action per target per 30 min, at most 2 actions per host per 30 min
  3. log an `action` event, 4. run a fixed argv (no shell), 5. run the verify step and log a `verify` event
  6. one message to the human. A failed verify escalates with a handoff. Never a second attempt."""
import subprocess
import time
import urllib.request
from datetime import timedelta

from .store import iso, now

LOCAL_HOST = "app-1"
TARGET_LIMIT_MIN = 30
HOST_CEILING = 2
HOST_WINDOW_MIN = 30
RETRY_DELAY_S = 60
REPROBE_S = 120

# Only jobs whose re-run is idempotent belong here. A job that appends rows would write twice.
RETRY_JOBS = ("nightly-export.service", "invoice-sync.service")
SIDECAR_DIR = "/srv/ingress-sidecar"
PROBE_URL = "https://app.example.com/healthz"


# ---- seams: tests and the demo replace these. Nothing else in the package runs commands.
def _sh(argv, timeout=600, cwd=None):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    return p.returncode, (p.stdout + p.stderr)[-2000:]


def _probe():
    """-> (ok True/False, detail). Any network error counts as a failed probe."""
    try:
        with urllib.request.urlopen(PROBE_URL, timeout=15) as r:
            return r.status == 200, f"HTTP {r.status}"
    except Exception as e:                                    # noqa: BLE001
        return False, type(e).__name__


SH, PROBE, SLEEP = _sh, _probe, time.sleep


class RetryJob:
    id = "retry_job"
    cwd = None

    def applies(self, inc):
        return inc["host"] == LOCAL_HOST and (inc["source"] or "").startswith("job:") and self.job(inc) in RETRY_JOBS

    def job(self, inc):
        return inc["source"].split("job:", 1)[1]

    def target(self, inc):
        return "job:" + self.job(inc)

    def delay_s(self):
        return RETRY_DELAY_S

    def argv(self, inc):
        return ["systemctl", "start", self.job(inc)]

    def precheck(self, inc):
        return True, "the job is on the retry list"

    def run(self, inc):
        return SH(self.argv(inc), timeout=900)

    def verify(self, inc):
        rc, out = SH(["systemctl", "show", self.job(inc), "-p", "Result"], timeout=30)
        ok = rc == 0 and "Result=success" in out
        return ok, out.strip() or f"exit {rc}"


class RecreateSidecar:
    id = "recreate_sidecar"
    cwd = SIDECAR_DIR

    def applies(self, inc):
        return inc["host"] == LOCAL_HOST and (inc["source"] or "").startswith("check:public-endpoint")

    def target(self, inc):
        return "sidecar:ingress"

    def delay_s(self):
        return 0

    def argv(self, inc):
        return ["docker", "compose", "up", "-d", "--force-recreate"]

    def precheck(self, inc):
        a, da = PROBE()
        if a:
            return False, f"1st probe passed ({da}): not recreating"
        SLEEP(REPROBE_S)
        b, db = PROBE()
        if b:
            return False, f"2nd probe passed 2 min later ({db}): not recreating"
        return True, f"public probe failed twice, 2 min apart ({da}; {db})"

    def run(self, inc):
        return SH(self.argv(inc), timeout=300, cwd=self.cwd)

    def verify(self, inc):
        last = ""
        for i in range(13):                                   # every 15 s for up to 3 min
            ok, last = PROBE()
            if ok:
                return True, f"public probe returns 200 ({last}) after {i * 15} s"
            SLEEP(15)
        return False, f"public probe still failing after 3 min ({last})"


ALLOWLIST = {a.id: a for a in (RetryJob(), RecreateSidecar())}


def for_incident(inc, entry):
    """-> the allowlisted action for this incident, or None (the entry names none, is not auto tier, or the action
    refuses this target). Approval and Never entries can never reach an action, even if a file names one."""
    if (entry or {}).get("tier") != "auto":
        return None
    a = ALLOWLIST.get((entry or {}).get("action_id"))
    return a if a and a.applies(inc) else None


def enabled(store):
    return store.get("autofix") == "on"


def guards(store, action, inc):
    """-> list of refusal reasons. Empty means the action may run."""
    why, t = [], now()
    if not enabled(store):
        why.append("auto-fix is switched off")
    target = action.target(inc)
    last = store.one("SELECT ts FROM events WHERE kind='action' AND host=? AND json_extract(detail_json,'$.target')=? "
                     "AND ts>=? ORDER BY id DESC LIMIT 1", (inc["host"], target, iso(t - timedelta(minutes=TARGET_LIMIT_MIN))))
    if last:
        why.append(f"rate limit: {target} already had an action at {last['ts']} (1 per {TARGET_LIMIT_MIN} min)")
    n = store.one("SELECT COUNT(*) n FROM events WHERE kind='action' AND host=? AND ts>=?",
                  (inc["host"], iso(t - timedelta(minutes=HOST_WINDOW_MIN))))["n"]
    if n >= HOST_CEILING:
        why.append(f"host ceiling: {n} actions on {inc['host']} in the last {HOST_WINDOW_MIN} min (max {HOST_CEILING})")
    return why


def describe(action, inc):
    return {"action_id": action.id, "target": action.target(inc), "argv": action.argv(inc), "cwd": action.cwd}
