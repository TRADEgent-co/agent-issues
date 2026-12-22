# agent-issues

[![tests](https://github.com/TRADEgent-co/agent-issues/actions/workflows/test.yml/badge.svg)](https://github.com/TRADEgent-co/agent-issues/actions/workflows/test.yml)

AI agents fail quietly. This catches the failure, fixes it if a rule says that is safe, and otherwise sends it to a person and keeps asking until they decide.

This repository is a reduced version of a private production system, rewritten with fictional hosts, jobs and runbook entries. The demo below is simulated: the clock is fake, the database is in memory, and no command is executed.

Built by Austin Kuenzel, owner of [TRADEgent](https://tradegent.co). [LinkedIn](https://www.linkedin.com/in/austin-kuenzel-7b089a3bb)

## Demo

Requires Python 3.10+ and PyYAML.

```
git clone https://github.com/TRADEgent-co/agent-issues.git
cd agent-issues
pip install pyyaml && python3 demo.py
```

With [uv](https://docs.astral.sh/uv/) installed, `uv run demo.py` also works (the script declares its dependency inline).

Tests: `python3 -m unittest discover -s tests`

Real output of `python3 demo.py`, scenarios 1 and 3 and the summary. The full output of all five scenarios (including the refused retry, the Never-tier token and the unknown issue) is in [docs/demo-output.txt](docs/demo-output.txt); a test checks that file against a fresh run.

```
SIMULATED DEMO: fake clock, in-memory database, no commands are executed.
Runbook: 6 entries loaded (expired-token, missing-output, monitor-false-positive, public-endpoint-down, stale-signature-link, stalled-job)

1. Auto-fix: a job fails, the agent retries it once, verify passes
------------------------------------------------------------------
Mon 09:00 UTC  report -> incident #1 matched stalled-job, state auto_fix (retry due in 60 s)
  | AUTO-FIX · app-1 · retry_job · #1
  | Ran: systemctl start nightly-export.service
  | Why: the job is on the retry list
  | Verify: OK: Result=success
Mon 09:06 UTC  next check passes -> incident #1 resolved

3. Approval: output missing twice in a row; nobody answers; HOLD; reminder; a human approves
--------------------------------------------------------------------------------------------
Mon 09:17 UTC  1st report -> incident #3 watching (this entry needs 2 in a row)
Mon 09:32 UTC  2nd report -> threshold met: approval request sent
  | ESCALATION #3 · missing-output · Approval
  | HOST app-1 · AGENT billing-agent · Source: check:missing-output:weekly-report
  | What broke: weekly-report wrote no file today. Exact error: no /srv/app/out/weekly-2030-01-07.csv
  | Seen: 2 failure(s) in a row; last healthy unknown.
  | Proposed fix: Find why the job did not run (timer stopped, schedule line removed, script missing) and propose the fix. [tier: Approval]
  | Never: run the job by hand to make the check pass
  | Risk if wrong: Running the job by hand hides why the scheduler skipped it.
  | Reply: APPROVE / DENY / HOLD (expires Mon 21:32 UTC, then HOLD)
  [APPROVE | DENY | HOLD]
  [handoff #3] 25 lines stored, ready to paste into a coding agent
Mon 21:32 UTC  12 h pass with no answer
  [edit] #3 now reads: Decision: HOLD (expired, recorded as HOLD, Mon 21:32 UTC). Buttons still work: APPROVE / DENY, or HOLD to snooze. Reminder every 72 h until decided or recovered.  [APPROVE | DENY | HOLD]
Thu 21:32 UTC  72 h on HOLD: the item is sent again
  | HOLD REMINDER #3 · missing-output · Approval
  | HOST app-1 · Source: check:missing-output:weekly-report
  | On HOLD since Mon 21:32 UTC (expired unanswered). Opened Mon 09:17 UTC. Still failing: 2 report(s) in a row.
  | What broke: weekly-report wrote no file today
  | Buttons work: APPROVE / DENY, or HOLD to snooze another 72 h. Untouched, the next reminder comes in 72 h.
  [APPROVE | DENY | HOLD]
Thu 21:32 UTC  operator presses APPROVE -> APPROVE recorded. Nothing runs.
  [edit] #3 now reads: Decision: APPROVE (by operator, Thu 21:32 UTC). A decision runs nothing: a human runs the fix from the handoff.

Summary
-------
  #1  stalled-job      tier auto      state resolved  decision -
  #2  stalled-job      tier auto      state resolved  decision -
  #3  missing-output   tier approval  state open      decision APPROVE
  #4  expired-token    tier never     state open      decision -
  #5  unmatched        tier -         state open      decision -
  actions run: 1 · refused: 1 · escalations: 4 · hold reminders: 1 · decisions recorded: 1
  commands the stub received (none were executed): systemctl start nightly-export.service; systemctl show nightly-export.service -p Result
```

## The problem: agents fail quietly

An AI agent that runs on a schedule rarely crashes in a way anyone sees. A token expires and every call returns 401. A job exits 0 but writes nothing. A public endpoint drops while every internal check passes. A monitor fires and is ignored, or the failure lands in a log nobody reads.

Watching for these is not the hard part. The hard part is deciding, the same way every time, which failures a machine may fix on its own, which need a person, and which nobody should touch automatically. It also means making sure the ones that need a person do not sit unanswered forever.

## Architecture

```mermaid
flowchart LR
    C[Checks<br/>read-only] -->|report| I[Intake<br/>key, sandbox, redaction]
    I --> M{Match a<br/>runbook entry}
    R[(Runbook<br/>YAML entries)] --> M
    M -->|unmatched| E[Escalate<br/>message + handoff]
    M -->|matched| T{Tier}
    T -->|auto, action allowed| G{Guards<br/>auto-fix enabled, rate limits}
    G -->|pass| A[Run one allowlisted action] --> V{Verify}
    V -->|ok| W[Wait for the check to recover]
    V -->|failed| E
    G -->|refused| E
    T -->|approval / never| E
    E --> H[Human: APPROVE / DENY / HOLD]
    H -->|no answer in 12 h| HOLD[HOLD]
    HOLD -->|every 72 h| H
    L[(Append-only log<br/>SQLite)] -.- I & A & E & H
```

- **Checks** (`checks/reporter.py`) observe and report. They count consecutive failures and send one `recovered` report when an item passes again. They never fix anything.
- **Intake** (`issues/engine.py`) rejects reports with an unknown key, a host that does not match its key, or an unregistered sandbox. It redacts secrets and contact details before anything is stored.
- **Runbook** (`runbook/entries/*.yaml`) matches on source patterns and regexes. The most specific match wins, and a tie is reported as ambiguous instead of guessed.
- **Actions** (`issues/actions.py`) are the only code that runs commands: two functions with fixed argument lists and no shell.
- **Log** (`issues/store.py`): reports, events and handoffs are append-only, enforced by SQLite triggers.

## Tiers: Auto, Approval, Never

| Tier | What the agent does | Example entry |
|---|---|---|
| Auto | Runs the entry's allowlisted action once, verifies it, and tells the human. A refused guard or a failed verify escalates. | `stalled-job`: retry an idempotent job once, 60 s after pickup |
| Approval | Sends a message with the proposed fix, the risk, and APPROVE / DENY / HOLD buttons, plus a handoff. Runs nothing. | `missing-output`, `stale-signature-link` |
| Never | Same as Approval, but the entry states that no automated fix exists for this kind of failure. | `expired-token`: a human re-authorizes; the agent never writes a secret |

Before an Auto action runs, it must pass every guard:

- auto-fix is enabled (it can be switched off at any time: `python3 -m issues autofix off`);
- no other action on the same target in the last 30 minutes;
- at most 2 actions on the host in 30 minutes;
- the incident is on the agent's own host.

Each action also has its own precheck. For example, the sidecar recreate first probes the endpoint twice, 2 minutes apart, and does nothing if either probe passes.

**Buttons on a Never item only record a decision.** A Never-tier escalation shows the same APPROVE / DENY / HOLD buttons as an Approval one, so the decision is logged and the item stops coming back. No code path can run an action for that tier: validation refuses an `action_id` on any entry that is not Auto, and `actions.for_incident` returns nothing for a non-Auto entry even if a file names one. `tests/test_actions.py` (`TestNoActionOutsideAuto`) forces an action onto a Never entry, presses HOLD and APPROVE, and checks that no command runs. This guard was added here first and is now in the private system too. The button wording, "APPROVE" on something that can never be approved for automation, is a known rough edge.

An entry with a threshold (for example, 2 failures in a row) is watched until the threshold is met. Below it, nothing is sent.

## Design decisions

**Why no model calls.** The agents being watched are the ones that use a model. The watcher should not fail the same way, cost money per run, or decide differently on the same input twice. Every decision here is plain code over YAML, so it can be tested and its log read back. The handoff it produces is meant for a coding agent, but a human pastes it in; the issues agent never calls one.

**Why runbooks are data.** A new failure mode should not need a code change or a deploy. Entries are YAML files, re-read when they change and validated on load. A broken file is skipped and listed; it never stops intake. An entry can name an `action_id`, but it cannot add one: the allowlist lives in code, so a YAML edit can widen what is matched but never what is executed.

**Why silence is never approval.** An approval request that nobody answers within 12 hours is recorded as HOLD, never as APPROVE. Even APPROVE runs nothing: it records the decision, and a human runs the fix from the handoff. The only commands that ever run are the Auto actions, behind their guards.

## What broke in production

The private system ran for about six weeks before the hold fix below. In that time it opened 101 incidents. 63 matched a runbook entry and 38 matched none. These are small numbers from one operator's systems, not a benchmark.

**False alarms.** 6 incidents were closed as false positives:

- **5 came from a scheduler check that read the wrong signal.** It counted runs of a job by filtering the system journal on the process-name field. The logging system fills that field in when it receives the line, and the job's launcher replaces itself with a shell straight after logging. So about half the lines were tagged with the wrong name, and the check reported missed runs that had happened. The fix was to match on fields the writer sets itself, and to require 2 failures in a row before escalating. That rule is now in the `monitor-false-positive` entry.
- **1 came from a check that passed in a shell but failed under the service manager**, because a command-line tool needed a home directory the service did not have.

**Auto-fixes.** 3 auto-fixes ran in production, and all 3 passed their verify step. That sample is too small to say anything about how often auto-fixes are right.

**Held items that never came back up.** 9 approval requests expired with no response, and no approve or deny decision was ever recorded. "Silence is never approval" worked: nothing ran. But the expired items then went quiet:

- The scheduler expired each one once and never looked at it again.
- Repeat reports only raised the failure count.
- The message lost its buttons.
- The code refused any decision after HOLD.

One held item was still failing every day, almost three weeks later, and appeared only as a line in a daily digest. That is the same failure this system exists to catch.

When a person finally looked, the jobs were fine and the rule was out of date. An unanswered alert can hide a bad rule as easily as a real failure.

**The fix and its status.** Items on HOLD are now sent again every 72 hours with working buttons, and HOLD is no longer final: APPROVE or DENY still work, and HOLD again restarts the clock. This repository includes the fix and its tests. In production:

- On its first run it re-sent 1 held item. That is the only real item it has re-raised so far.
- The operator approved that item from the re-sent message. It is the only approval decision the production system has recorded. The approval ran nothing.

## Limits

- **Reduced version.** Left out of this repository:
  - the HTTP intake with per-host keys on a private network;
  - chat delivery with inline buttons (a console notifier stands in);
  - multi-host correlation, where several hosts failing at once is treated as upstream and nothing is touched;
  - maintenance windows, the daily digest, the dashboard card and the host-specific checks.
- **A reminder can go quiet for 72 hours.** The hold reminder resets its 72-hour clock when it is queued, not when it is delivered. If the message is dropped or the sender never delivers it, the next reminder waits a full 72 hours. `tests/test_hold.py` documents this. The smallest fix is to count from the last delivered reminder and skip while one is still queued. It is not done.
- **Nothing follows up after APPROVE.** An approval records the decision and the item gets no more reminders. Nothing checks that a person actually ran the fix, so an approved item can sit unfixed. It closes only when its check reports recovered; until then, repeat failures only raise its failure count.
- **The approval path is barely tested in production:** 1 recorded decision, and 3 real auto-fixes.
- **Matching is regex and glob patterns.** In production 38 of 101 incidents matched no entry and went to a human as unknown. That is the intended fallback, but it means the runbook covered under two thirds of what happened.
- **One process, one SQLite file, no concurrency.** Actions run inline in `tick()`. The private version runs them in a background thread behind a lock.
- **The two actions are examples.** `systemctl start` and `docker compose up -d --force-recreate` are real argument lists, but they run only if you call the engine with the real command runner, auto-fix enabled (it can be switched off at any time), and a host named `app-1`. The demo and tests replace the runner with a stub.

## How it was built

I set the design, the rules and the constraints: the tiers, what may never be automated, the guard limits, what counts as a false positive, and when an item must come back to a person. I directed Claude Code to write the code and tests.

## License

MIT. See [LICENSE](LICENSE).
