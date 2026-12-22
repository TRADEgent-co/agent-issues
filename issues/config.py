"""Paths and limits. Every path can be overridden from the environment (see .env.example)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get("ISSUES_DB", str(ROOT / "state" / "issues.sqlite")))
ENTRIES_DIR = Path(os.environ.get("ISSUES_ENTRIES", str(ROOT / "runbook" / "entries")))
HOSTS_FILE = Path(os.environ.get("ISSUES_HOSTS", str(ROOT / "hosts.yaml")))

MAX_RAW = 16 * 1024                 # keep the tail of long log excerpts

APPROVAL_TTL_H = 12                 # an unanswered approval request becomes HOLD. Never APPROVE.
HOLD_REPING_H = 72                  # an open incident on HOLD is sent again every 72 h until decided or resolved
AUTOFIX_STUCK_MIN = 45              # an auto-fix whose source has not recovered by then escalates
