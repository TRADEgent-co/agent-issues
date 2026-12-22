"""Incident log in SQLite. reports, events and handoffs are append-only: triggers abort UPDATE and DELETE.
incidents, outbox and kv are working state, and every change to them is also written to events."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports(
  id INTEGER PRIMARY KEY, received_at TEXT NOT NULL, report_id TEXT, host TEXT, sandbox TEXT,
  accepted INTEGER NOT NULL, reject_reason TEXT, body_json TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS reports_rid ON reports(report_id) WHERE accepted=1;
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, incident_id INTEGER, report_id TEXT, host TEXT, entry TEXT,
  kind TEXT NOT NULL, detail_json TEXT);
CREATE INDEX IF NOT EXISTS events_kind_ts ON events(kind, ts);
CREATE INDEX IF NOT EXISTS events_inc ON events(incident_id);
CREATE TABLE IF NOT EXISTS handoffs(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, incident_id INTEGER NOT NULL, version INTEGER NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS incidents(
  id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  host TEXT NOT NULL, sandbox TEXT NOT NULL, source TEXT, error_class TEXT, entry_id TEXT, tier TEXT,
  kind TEXT NOT NULL,                     -- matched | unmatched | ambiguous | contradiction
  state TEXT NOT NULL,                    -- watching | auto_fix | open | resolved
  consecutive_failures INTEGER, first_report_id TEXT, last_report_id TEXT, agent TEXT, symptom TEXT,
  last_healthy TEXT, expires_at TEXT, nonce TEXT, decision TEXT, decision_by TEXT, decision_at TEXT,
  message_id INTEGER, resolved_at TEXT, closed_note TEXT, note TEXT, candidates TEXT);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, incident_id INTEGER, role TEXT,
  payload_json TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued', sent_at TEXT, message_id INTEGER);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""
APPEND_ONLY = ("reports", "events", "handoffs")


def _system_clock():
    return datetime.now(timezone.utc)


_CLOCK = _system_clock


def set_clock(fn):
    """Replace the clock (tests and the demo use a fake one). None restores the system clock."""
    global _CLOCK
    _CLOCK = fn or _system_clock


def now():
    return _CLOCK()


def iso(dt=None):
    return (dt or now()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def show(s_or_dt):
    dt = parse_iso(s_or_dt) if isinstance(s_or_dt, str) else s_or_dt
    return dt.strftime("%a %H:%M UTC") if dt else ""


class Store:
    def __init__(self, path=None):
        self.path = str(path or config.DB)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=10, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for t in APPEND_ONLY:
            for op in ("UPDATE", "DELETE"):
                self.db.execute(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END")

    def q(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()

    def get(self, key, default=None):
        r = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return r["value"] if r else default

    def set(self, key, value):
        self.db.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, str(value)))

    def delete(self, key):
        self.db.execute("DELETE FROM kv WHERE key=?", (key,))

    # ---- append-only log
    def event(self, kind, incident=None, report_id=None, entry=None, detail=None, host=None):
        inc = self.incident(incident) if isinstance(incident, int) else incident
        self.db.execute(
            "INSERT INTO events(ts,incident_id,report_id,host,entry,kind,detail_json) VALUES(?,?,?,?,?,?,?)",
            (iso(), inc["id"] if inc else None, report_id or (inc["last_report_id"] if inc else None),
             host or (inc["host"] if inc else None), entry or (inc["entry_id"] if inc else None), kind,
             json.dumps(detail, sort_keys=True) if detail is not None else None))

    def add_report(self, body, accepted, reason=None):
        b = body if isinstance(body, dict) else {}
        self.db.execute("INSERT INTO reports(received_at,report_id,host,sandbox,accepted,reject_reason,body_json) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (iso(), b.get("report_id"), b.get("host"), b.get("sandbox"), int(accepted), reason,
                         json.dumps(body, sort_keys=True) if body is not None else None))

    def report_body(self, report_id):
        r = self.one("SELECT body_json FROM reports WHERE report_id=? AND accepted=1", (report_id,))
        return json.loads(r["body_json"]) if r and r["body_json"] else None

    def report_seen(self, report_id):
        return self.one("SELECT 1 FROM reports WHERE report_id=? AND accepted=1", (report_id,)) is not None

    def add_handoff(self, incident_id, text):
        v = (self.one("SELECT MAX(version) v FROM handoffs WHERE incident_id=?", (incident_id,))["v"] or 0) + 1
        self.db.execute("INSERT INTO handoffs(ts,incident_id,version,text) VALUES(?,?,?,?)", (iso(), incident_id, v, text))
        return v

    def handoff(self, incident_id):
        r = self.one("SELECT text FROM handoffs WHERE incident_id=? ORDER BY version DESC LIMIT 1", (incident_id,))
        return r["text"] if r else None

    # ---- incidents
    def incident(self, iid):
        return self.one("SELECT * FROM incidents WHERE id=?", (iid,))

    def open_incident_for(self, host, sandbox, source, error_class):
        return self.one("SELECT * FROM incidents WHERE host=? AND sandbox=? AND IFNULL(source,'')=IFNULL(?,'') "
                        "AND IFNULL(error_class,'')=IFNULL(?,'') AND state!='resolved' ORDER BY id DESC LIMIT 1",
                        (host, sandbox, source, error_class))

    def new_incident(self, **f):
        f.setdefault("created_at", iso())
        f.setdefault("updated_at", f["created_at"])
        cur = self.db.execute(f"INSERT INTO incidents({','.join(f)}) VALUES({','.join('?' * len(f))})", tuple(f.values()))
        return cur.lastrowid

    def update_incident(self, iid, **f):
        f["updated_at"] = iso()
        self.db.execute(f"UPDATE incidents SET {','.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), iid))

    # ---- outbox (messages for a human; a notifier delivers them)
    def enqueue(self, kind, payload, incident_id=None, role=None):
        return self.db.execute("INSERT INTO outbox(created_at,kind,incident_id,role,payload_json) VALUES(?,?,?,?,?)",
                               (iso(), kind, incident_id, role, json.dumps(payload))).lastrowid
