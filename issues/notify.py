"""Delivers queued outbox messages. This version prints to a console; the private version sends to a chat bot with
inline buttons. Rendering happens at send time, so a message always shows the incident's current state."""
import json

from . import engine, templates
from .store import iso

BUTTONS = ("APPROVE", "DENY", "HOLD")


def buttons(inc):
    """Live buttons while a decision is possible. HOLD keeps its buttons: it is not a final decision."""
    if inc["state"] != "open" or (inc["decision"] and inc["decision"] != "HOLD"):
        return []
    return list(BUTTONS)


def render(store, rb, row):
    """-> (kind, text, buttons) or ("drop", reason, [])."""
    p = json.loads(row["payload_json"])
    what = p.get("render")
    if what == "text":
        return "send", p["text"], []
    inc = store.incident(row["incident_id"])
    entry = rb.get(inc["entry_id"]) if inc["entry_id"] else None
    if what == "escalation":
        report = store.report_body(inc["last_report_id"])
        text = templates.escalation(inc, entry, report, engine.others_failing(store, inc), json.loads(inc["candidates"] or "[]"))
        if row["kind"] == "edit" and not inc["message_id"]:
            return "drop", "nothing to edit yet", []
        return row["kind"], text, buttons(inc)
    if what == "handoff":
        return "send", store.handoff(inc["id"]) or "", []
    if what == "hold_reping":
        if inc["state"] != "open" or inc["decision"] != "HOLD":
            return "drop", "no longer on HOLD (decided or resolved before the reminder went out)", []
        return "send", templates.hold_reminder(inc, entry), buttons(inc)
    return "drop", f"unknown render {what!r}", []


class ConsoleNotifier:
    """Prints each message. show_full(row) decides whether a long handoff is printed in full or as one line."""

    def __init__(self, out=print, show_full=lambda row: True):
        self.out, self.show_full, self.next_id = out, show_full, 1

    def deliver(self, store, rb):
        for row in store.q("SELECT * FROM outbox WHERE state='queued' ORDER BY id"):
            kind, text, btns = render(store, rb, row)
            if kind == "drop":
                store.db.execute("UPDATE outbox SET state='dropped' WHERE id=?", (row["id"],))
                store.event("dropped", row["incident_id"], detail={"outbox": row["id"], "role": row["role"], "why": text})
                continue
            mid, self.next_id = self.next_id, self.next_id + 1
            if kind == "edit":
                self.out(f"  [edit] #{row['incident_id']} now reads: {text.splitlines()[-1]}" + (f"  [{' | '.join(btns)}]" if btns else ""))
            elif row["role"] == "handoff" and not self.show_full(row):
                self.out(f"  [handoff #{row['incident_id']}] {len(text.splitlines())} lines stored, ready to paste into a coding agent")
            else:
                self.out("\n".join("  | " + line for line in text.splitlines()))
                if btns:
                    self.out(f"  [{' | '.join(btns)}]")
            if row["role"] == "escalation":
                store.update_incident(row["incident_id"], message_id=mid)
            store.db.execute("UPDATE outbox SET state='sent', sent_at=?, message_id=? WHERE id=?", (iso(), mid, row["id"]))
            store.event("sent", row["incident_id"], detail={"outbox": row["id"], "role": row["role"], "message_id": mid})
