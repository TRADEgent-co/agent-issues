"""Fixed text templates. No model calls: every message a human sees comes from here."""
from . import config
from .store import show

HARD_RULES = [
    "Never write, create, rotate or print a secret. Redact any you see.",
    "Never act on a host other than the one this agent runs on.",
    "Never restart the agent runtime because a monitor said so. Check the real signal first.",
    "Never pattern-kill processes. Never run a script to check its syntax.",
    "Never message a client, and never change client-facing output.",
    "At most 1 auto-fix per target per 30 min. A second failure inside that window escalates.",
]
INSTRUCTION = ("Diagnose read-only. Propose the fix and its tier (Auto / Approval / Never). Wait for my go. "
               "After the fix, if this issue had no runbook entry, draft one: symptom, match, fix, verify, tier, hosts.")
TIER_LABEL = {"auto": "Auto", "approval": "Approval", "never": "Never"}
REPORT_FIELDS = ("report_id", "host", "sandbox", "agent", "source", "error_class", "status", "symptom", "raw",
                 "consecutive_failures", "last_healthy", "client_impact")


def clip(s, n):
    s = str(s or "")
    return s if len(s) <= n else s[: n - 3] + "..."


def first_line(s, n=300):
    return next((clip(x.strip(), n) for x in str(s or "").splitlines() if x.strip()), "")


def tier_label(inc, entry):
    return TIER_LABEL.get((entry or {}).get("tier") or inc["tier"] or "", "none")


def header(inc, entry, cands=None):
    if inc["kind"] == "matched":
        return f"ESCALATION #{inc['id']} · {entry['id']} · {TIER_LABEL.get(entry['tier'])}"
    if inc["kind"] == "contradiction":
        return f"UNMATCHED #{inc['id']} · {inc['error_class']} does not apply to host {inc['host']}"
    if inc["kind"] == "ambiguous":
        return f"UNMATCHED #{inc['id']} · ambiguous: {', '.join(cands or [])}"
    return f"UNMATCHED #{inc['id']} · no runbook entry"


def decision_line(inc):
    if inc["decision"]:
        how = "expired, recorded as HOLD" if inc["decision_by"] == "expired" else f"by {inc['decision_by']}"
        note = " A decision runs nothing: a human runs the fix from the handoff." if inc["decision"] == "APPROVE" else ""
        if inc["decision"] == "HOLD" and inc["state"] == "open":
            note = (f" Buttons still work: APPROVE / DENY, or HOLD to snooze. Reminder every {int(config.HOLD_REPING_H)} h"
                    " until decided or recovered.")
        return f"Decision: {inc['decision']} ({how}, {show(inc['decision_at'])}).{note}"
    if inc["state"] == "resolved":
        return f"Closed {show(inc['resolved_at'])}. {inc['closed_note'] or 'Recovered. No decision needed.'}"
    return f"Reply: APPROVE / DENY / HOLD (expires {show(inc['expires_at'])}, then HOLD)"


def escalation(inc, entry, report, others, cands=None):
    r = report or {}
    if inc["kind"] == "matched":
        never = "; ".join(entry.get("never") or [])
        lines = [
            header(inc, entry),
            f"HOST {inc['host']} · AGENT {inc['agent'] or '-'} · Source: {inc['source'] or '-'}",
            f"What broke: {clip(inc['symptom'], 300)}. Exact error: {first_line(r.get('raw')) or '-'}",
            f"Seen: {inc['consecutive_failures'] or 1} failure(s) in a row; last healthy {r.get('last_healthy') or 'unknown'}.",
            *([f"Why escalated: {inc['note']}"] if inc["note"] else []),
            f"Proposed fix: {entry['fix_text']} [tier: {TIER_LABEL.get(entry['tier'])}]",
            *([f"Never: {never}"] if never else []),
            f"Risk if wrong: {entry.get('risk_text') or '-'}",
            decision_line(inc),
        ]
    else:
        lines = [
            header(inc, entry, cands),
            f"HOST {inc['host']} · AGENT {inc['agent'] or '-'} · Source: {inc['source'] or '-'}",
            f"Raw error: {clip(r.get('raw') or inc['symptom'], 800)}",
            "Also failing on this host: " + (", ".join(others) if others else "nothing else"),
            "Proposed fix: none (no runbook entry). Use the handoff.",
            decision_line(inc),
        ]
    return "\n".join(lines)


def hold_reminder(inc, entry):
    """Sent again for an open incident on HOLD (engine.hold_repings), as a reply to the escalation, with live buttons."""
    how = "expired unanswered" if inc["decision_by"] == "expired" else f"by {inc['decision_by']}"
    h = int(config.HOLD_REPING_H)
    return "\n".join([
        f"HOLD REMINDER #{inc['id']} · {inc['entry_id'] or 'unmatched'} · {tier_label(inc, entry)}",
        f"HOST {inc['host']} · Source: {inc['source'] or '-'}",
        f"On HOLD since {show(inc['decision_at'])} ({how}). Opened {show(inc['created_at'])}. "
        f"Still failing: {inc['consecutive_failures'] or 1} report(s) in a row.",
        f"What broke: {clip(inc['symptom'], 300)}",
        f"Buttons work: APPROVE / DENY, or HOLD to snooze another {h} h. Untouched, the next reminder comes in {h} h.",
    ])


def autofix_block(tried, note=None):
    """What the agent already tried on this incident, so the human does not repeat it."""
    if not tried and not note:
        return []
    out = ["AUTO-FIX ALREADY TRIED (do not repeat it)"]
    for t in tried or []:
        if t["kind"] == "action":
            cmd = " ".join(t.get("argv") or []) + (f" (in {t['cwd']})" if t.get("cwd") else "")
            out.append(f"- {t['ts']} ran {t.get('action_id')}: {cmd}. Why: {t.get('why')}")
        elif t["kind"] == "verify":
            out.append(f"- {t['ts']} verify {'OK' if t.get('ok') else 'FAILED'}: {t.get('result')}")
        elif t["kind"] == "action_refused":
            out.append(f"- {t['ts']} refused {t.get('action_id')}: {'; '.join(t.get('reasons') or [])}")
        elif t["kind"] == "action_skipped":
            out.append(f"- {t['ts']} skipped {t.get('action_id')}: {t.get('why')}")
    if note:
        out.append(f"- Escalated because: {note}")
    return out


def handoff(inc, entry, report, cands=None, autofix=None, note=None):
    """A prompt a human pastes into a coding agent. It carries the report, the entry, what was tried and the hard rules."""
    r = report or {}
    rep = [f"  {k}: {clip(r[k], 600)}" for k in REPORT_FIELDS if r.get(k) not in (None, "")]
    if entry and inc["kind"] == "matched":
        ent = [f"RUNBOOK ENTRY: {entry['id']} {entry['title']} (tier {TIER_LABEL.get(entry['tier'])})",
               f"  Fix: {entry['fix_text']}", f"  Verify: {entry['verify_text']}",
               f"  Never: {'; '.join(entry.get('never') or []) or '-'}"]
    elif inc["kind"] == "ambiguous":
        ent = [f"RUNBOOK ENTRY: none (ambiguous between {', '.join(cands or [])})"]
    elif inc["kind"] == "contradiction":
        ent = [f"RUNBOOK ENTRY: none (report says {inc['error_class']}, which does not list host {inc['host']})"]
    else:
        ent = ["RUNBOOK ENTRY: none"]
    return "\n".join([f"HANDOFF · incident #{inc['id']} · host {inc['host']}", "ERROR REPORT", *rep, *ent,
                      *autofix_block(autofix, note), "HARD RULES", *[f"- {x}" for x in HARD_RULES],
                      "INSTRUCTION", INSTRUCTION])
