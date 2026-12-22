"""Report processing and the scheduler tick. Plain code: no model calls.

For each report: validate -> match a runbook entry -> decide by tier -> act (allowlisted Auto action) or escalate
with a handoff. tick() runs on a schedule: it starts due actions, expires unanswered approvals to HOLD, and sends
held items again so they are not forgotten."""
import json
import secrets
from datetime import timedelta

from . import actions, config, templates
from .redact import redact, redact_obj
from .store import iso, now, parse_iso

DECISIONS = {"A": "APPROVE", "D": "DENY", "H": "HOLD"}
REQUIRED = ("report_id", "host", "sandbox", "source", "symptom")


class Reject(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


# ------------------------------------------------------------------ intake
def process_report(store, rb, hosts, body, key):
    """-> (status, response dict). Every accepted or rejected report is written to the log."""
    try:
        host = check(hosts, body, key)
    except Reject as r:
        store.add_report(redact_obj(body) if isinstance(body, dict) else None, False, r.reason)
        store.event("rejected", detail={"reason": r.reason})
        return r.status, {"accepted": False, "error": r.reason}
    b = clean(body)
    if store.report_seen(b["report_id"]):                         # an idempotent resend
        return 200, {"accepted": True, "duplicate": True}
    store.add_report(b, True)
    ec = b.get("error_class") or "unknown"
    if b.get("status") == "recovered":
        return 202, recovered(store, b, ec)
    inc = store.open_incident_for(host, b["sandbox"], b["source"], ec)
    if inc:
        iid = inc["id"]
        store.update_incident(iid, consecutive_failures=max(int(b.get("consecutive_failures") or 0),
                                                            (inc["consecutive_failures"] or 0) + 1),
                              last_report_id=b["report_id"], symptom=b["symptom"])
        inc = store.incident(iid)
        store.event("repeat", iid, report_id=b["report_id"], detail={"consecutive_failures": inc["consecutive_failures"]})
        entry = rb.get(inc["entry_id"]) if inc["entry_id"] else None
        if inc["state"] == "watching" and entry and threshold_met(entry, inc):
            escalate(store, rb, iid)
        elif inc["state"] == "auto_fix" and entry and action_state(store, iid).get("status") == "done" \
                and threshold_met(entry, inc):
            escalate(store, rb, iid, note=f"still failing after the auto-fix ({inc['consecutive_failures']} in a row)")
    else:
        entry, kind, cands = rb.match(b)
        matched = entry if kind == "matched" else None
        iid = store.new_incident(
            host=host, sandbox=b["sandbox"], source=b["source"], error_class=ec, entry_id=matched and matched["id"],
            tier=matched and matched["tier"], kind=kind, state="new", consecutive_failures=int(b.get("consecutive_failures") or 1),
            first_report_id=b["report_id"], last_report_id=b["report_id"], agent=b.get("agent"), symptom=b["symptom"],
            last_healthy=b.get("last_healthy"), candidates=json.dumps(cands))
        store.event(kind, iid, report_id=b["report_id"], detail={"candidates": cands, "error_class": ec})
        inc = store.incident(iid)
        act = actions.for_incident(inc, matched) if matched else None
        if act and actions.enabled(store):
            schedule_action(store, iid, act)
        elif matched and not (threshold_met(matched, inc) or matched.get("always_escalate")):
            store.update_incident(iid, state="watching")
            store.event("watching", iid, detail={"thresholds": matched.get("thresholds")})
        else:
            escalate(store, rb, iid)
    inc = store.incident(iid)
    return 202, {"accepted": True, "incident_id": iid, "state": inc["state"], "entry": inc["entry_id"], "kind": inc["kind"]}


def check(hosts, body, key):
    if not isinstance(body, dict):
        raise Reject(400, "body must be a JSON object")
    host = hosts.by_key(key)
    if not host:
        raise Reject(401, "unknown or missing host key")
    if body.get("host") != host:
        raise Reject(403, f"report host {body.get('host')!r} does not match the key's host {host!r}")
    if body.get("sandbox") not in ((hosts.get(host) or {}).get("sandboxes") or []):
        raise Reject(403, f"sandbox {body.get('sandbox')!r} is not registered for host {host}")
    missing = [k for k in REQUIRED if not str(body.get(k) or "").strip()]
    if missing:
        raise Reject(400, "missing " + ", ".join(missing))
    if body.get("status") not in (None, "failing", "recovered"):
        raise Reject(400, "status must be failing or recovered")
    return host


def clean(body):
    b = redact_obj(dict(body))
    if isinstance(b.get("raw"), str) and len(b["raw"]) > config.MAX_RAW:
        b["raw"] = b["raw"][-config.MAX_RAW:]                       # keep the tail: the newest log lines
    return b


def threshold_met(entry, inc):
    need = int((entry.get("thresholds") or {}).get("consecutive_failures") or 1)
    return (inc["consecutive_failures"] or 1) >= need


# ------------------------------------------------------------------ escalation and closing
def escalate(store, rb, iid, note=None):
    """Open the incident for a human: an escalation message with buttons, and a stored handoff."""
    inc = store.incident(iid)
    entry = rb.get(inc["entry_id"]) if inc["entry_id"] else None
    ttl = float((entry or {}).get("approval_ttl_h") or config.APPROVAL_TTL_H)
    store.update_incident(iid, state="open", note=note, nonce=secrets.token_hex(4), expires_at=iso(now() + timedelta(hours=ttl)))
    inc = store.incident(iid)
    tried = [dict(kind=r["kind"], ts=r["ts"], **json.loads(r["detail_json"] or "{}")) for r in store.q(
        "SELECT kind, ts, detail_json FROM events WHERE incident_id=? AND kind IN "
        "('action','verify','action_refused','action_skipped') ORDER BY id", (iid,))]
    text = templates.handoff(inc, entry, store.report_body(inc["last_report_id"]), json.loads(inc["candidates"] or "[]"),
                             autofix=tried, note=note)
    store.add_handoff(iid, text)
    store.event("escalated", iid, detail={"kind": inc["kind"], "tier": inc["tier"], "note": note, "expires_at": inc["expires_at"]})
    store.enqueue("send", {"render": "escalation"}, incident_id=iid, role="escalation")
    store.enqueue("send", {"render": "handoff"}, incident_id=iid, role="handoff")


def recovered(store, b, ec):
    inc = store.open_incident_for(b["host"], b["sandbox"], b["source"], ec)
    if not inc:
        store.event("recovered_no_open", report_id=b["report_id"], host=b["host"], detail={"source": b["source"]})
        return {"accepted": True, "incident_id": None, "state": "no open incident"}
    resolve(store, inc["id"], b["report_id"], note=b.get("close_note"))
    return {"accepted": True, "incident_id": inc["id"], "state": "resolved"}


def resolve(store, iid, report_id=None, note=None, kind="recovered"):
    inc = store.incident(iid)
    store.update_incident(iid, state="resolved", resolved_at=iso(), last_report_id=report_id or inc["last_report_id"],
                          closed_note=note or inc["closed_note"])
    store.event(kind, iid, report_id=report_id, detail={"was": inc["state"], "note": note})
    store.delete(_akey(iid))
    if inc["message_id"]:
        store.enqueue("edit", {"render": "escalation"}, incident_id=iid, role="escalation_edit")


def record_decision(store, iid, decision, by, nonce=None):
    """First APPROVE / DENY wins. HOLD is not final: a held item (chosen or expired) still takes APPROVE / DENY,
    and HOLD again restarts the reminder clock. A decision is recorded; it never runs anything."""
    inc = store.incident(iid)
    if not inc:
        return False, "no such incident"
    if nonce is not None and nonce != inc["nonce"]:
        store.event("decision_refused", iid, detail={"by": by, "reason": "stale button"})
        return False, "That button is from an older message."
    if inc["decision"] and inc["decision"] != "HOLD":
        return False, f"Already decided: {inc['decision']} ({inc['decision_by']})."
    if inc["state"] != "open":
        return False, f"Not waiting on a decision (state {inc['state']})."
    store.update_incident(iid, decision=decision, decision_by=by, decision_at=iso())
    store.event("decision", iid, detail={"decision": decision, "by": by, "ran": False, "was": inc["decision"]})
    store.enqueue("edit", {"render": "escalation"}, incident_id=iid, role="escalation_edit")
    return True, f"{decision} recorded. Nothing runs." + (
        f" Reminder every {int(config.HOLD_REPING_H)} h until you decide." if decision == "HOLD" else "")


def others_failing(store, inc):
    return [f"{r['source']} ({r['entry_id'] or 'unmatched'})" for r in
            store.q("SELECT source, entry_id FROM incidents WHERE host=? AND id!=? AND state!='resolved'", (inc["host"], inc["id"]))]


# ------------------------------------------------------------------ scheduler
def tick(store, rb):
    t = now()
    for inc in store.q("SELECT * FROM incidents WHERE state='open' AND decision IS NULL AND expires_at<=?", (iso(t),)):
        store.update_incident(inc["id"], decision="HOLD", decision_by="expired", decision_at=iso())
        store.event("expired", inc["id"], detail={"decision": "HOLD", "ran": False})       # silence is never approval
        store.enqueue("edit", {"render": "escalation"}, incident_id=inc["id"], role="escalation_edit")
    hold_repings(store, t)
    due_actions(store, rb)


def hold_repings(store, t):
    """An open incident on HOLD is sent again every HOLD_REPING_H hours, with live buttons, counted from the HOLD or
    the last reminder, whichever is later. It stops when the incident is decided (APPROVE / DENY) or resolved.
    Known gap: the clock restarts when a reminder is queued, not when it is delivered."""
    for inc in store.q("SELECT * FROM incidents WHERE state='open' AND decision='HOLD'"):
        last = store.one("SELECT MAX(ts) ts FROM events WHERE incident_id=? AND kind='hold_reping'", (inc["id"],))["ts"]
        since = max((x for x in (inc["decision_at"], last) if x), default=inc["created_at"])
        if parse_iso(since) + timedelta(hours=config.HOLD_REPING_H) > t:
            continue
        store.event("hold_reping", inc["id"], detail={"held_since": inc["decision_at"], "by": inc["decision_by"],
                                                      "every_h": config.HOLD_REPING_H})
        store.enqueue("send", {"render": "hold_reping"}, incident_id=inc["id"], role="hold_reping")


# ------------------------------------------------------------------ auto-fix (actions.py holds the allowlist)
def _akey(iid):
    return f"action:{iid}"


def action_state(store, iid):
    v = store.get(_akey(iid))
    return json.loads(v) if v else {}


def _aset(store, iid, **f):
    store.set(_akey(iid), json.dumps({**action_state(store, iid), **f}, sort_keys=True))


def schedule_action(store, iid, act):
    inc = store.incident(iid)
    due = iso(now() + timedelta(seconds=act.delay_s()))
    store.update_incident(iid, state="auto_fix")
    _aset(store, iid, action_id=act.id, target=act.target(inc), status="pending", due=due, since=iso())
    store.event("action_scheduled", iid, detail={"action_id": act.id, "target": act.target(inc), "due": due})


def due_actions(store, rb):
    t = now()
    for r in store.q("SELECT key, value FROM kv WHERE key LIKE 'action:%'"):
        iid, st = int(r["key"].split(":", 1)[1]), json.loads(r["value"])
        inc = store.incident(iid)
        if not inc or inc["state"] != "auto_fix":
            store.delete(r["key"])
            continue
        if st.get("status") == "pending" and (parse_iso(st.get("due")) or t) <= t:
            run_action(store, rb, iid)
        elif st.get("status") == "done" and (parse_iso(st.get("since")) or t) <= t - timedelta(minutes=config.AUTOFIX_STUCK_MIN):
            _aset(store, iid, status="stuck")
            escalate(store, rb, iid, note=f"still not recovered {config.AUTOFIX_STUCK_MIN} min after the auto-fix")


def _notify(store, inc, text):
    store.enqueue("send", {"render": "text", "text": text}, incident_id=inc["id"], role="action")


def run_action(store, rb, iid):
    """One action, start to finish: precheck, guards, run, verify, one message. Never a second attempt."""
    inc, st = store.incident(iid), action_state(store, iid)
    act = actions.ALLOWLIST.get(st.get("action_id"))
    if not inc or not act:
        return
    try:
        ok, why = act.precheck(inc)
    except Exception as e:                                          # noqa: BLE001
        ok, why = False, f"precheck error: {type(e).__name__}"
    if not ok:
        _aset(store, iid, status="done", skipped=True)
        store.event("action_skipped", iid, detail={"action_id": act.id, "target": act.target(inc), "why": why})
        return
    reasons = actions.guards(store, act, inc)
    if reasons:
        _aset(store, iid, status="refused")
        store.event("action_refused", iid, detail={"action_id": act.id, "target": act.target(inc), "reasons": reasons})
        escalate(store, rb, iid, note="auto-fix refused: " + "; ".join(reasons))
        return
    d = actions.describe(act, inc)
    store.event("action", iid, detail={**d, "why": why})
    try:
        rc, out = act.run(inc)
    except Exception as e:                                          # noqa: BLE001
        rc, out = -1, f"{type(e).__name__}: {e}"
    try:
        vok, vwhy = act.verify(inc) if rc == 0 else (False, f"command exit {rc}: {redact(out)[-300:]}")
    except Exception as e:                                          # noqa: BLE001
        vok, vwhy = False, f"verify error: {type(e).__name__}"
    store.event("verify", iid, detail={"action_id": act.id, "target": d["target"], "ok": vok, "result": vwhy, "exit": rc})
    _aset(store, iid, status="done", verify_ok=vok, since=iso())
    cmd = " ".join(d["argv"]) + (f" (in {d['cwd']})" if d["cwd"] else "")
    _notify(store, inc, f"AUTO-FIX · {inc['host']} · {act.id} · #{iid}\nRan: {cmd}\nWhy: {why}\n"
                        f"Verify: {'OK' if vok else 'FAILED'}: {vwhy}" + ("" if vok else "\nEscalated with a handoff. No second attempt."))
    if not vok:
        escalate(store, rb, iid, note=f"auto-fix {act.id} ran; verify FAILED: {vwhy}")
