"""The company ledger: who may task whom, and what happened to each task.

A company is one manager and a few members. The manager hands a member a brief; the member's
worker runs it and hands back a result; the manager reads the result. This module is the only
place those facts are written, and it trusts nothing that came out of a model:

    * WHO is asking comes from an Identity the service built from its own session table
      (company_service), never from the payload. Unknown payload fields are refused, so a model
      cannot smuggle `sender`, `company_id`, `approve` or a tool name into a brief.
    * Every check-and-write is ONE sqlite transaction opened with BEGIN IMMEDIATE, so two threads
      or two processes on the same file cannot both see "no task yet" and both insert one.
    * Nothing is retried on its own. A crash marks unfinished work `interrupted`; a lost worker
      marks it `failed`. Running it again is a new request from the user, with a new id.
    * Budgets stop work for real: a member or a user request that has spent its allowance gets no
      new task and no new run. Spend is only ever counted from what the trusted worker reports.

Why a brief and not one `instruction` string: a vague task makes members repeat each other's work.
So the manager must state the goal, the shape of the answer and the limits; a brief with any of them
missing is refused. Tools and sources are NOT part of the brief: they come from the member's setup.

Limits:
    * One run can overshoot a budget by the cost of that one run: the cost is known after the call.
    * This ledger is not isolation. What a member can read or run is decided by its tools.
    * Errors are stable codes (`recipient_unavailable`, ...), not sentences; wording belongs to
      the interface.

Run log (optional, company_log): every task state change also becomes a line in the run's event log,
written only after its transaction commits, so a rolled-back change is never logged. A log that
fails to write is counted in `log_errors` and never stops the ledger.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from company_log import ROLE_NAMES, TASK_STATES

# Safety limits of the contract.
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
SAFE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")   # company / member ids become folder names
# Windows will not make a folder with these names, whatever the case or extension.
RESERVED = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(10)), *(f"lpt{n}" for n in range(10))}
BRIEF_FIELDS = ("goal", "deliverable", "bounds")
DELEGATE_FIELDS = {"request_id", "recipient", *BRIEF_FIELDS, "retry_of"}
MAX_BRIEF = 12_000        # characters, all three parts together; longer is refused, never cut
MAX_RESULT = 24_000
MAX_PENDING = 20          # per company
MAX_PER_REQUEST = 10      # delegations under one user request
WORKERS_PER_MEMBER = 1
WORKERS_PER_COMPANY = 2   # default; a store may set its own
DEADLINE = 300            # default seconds from acceptance, waiting included; a store may set its own
LEASE = 120               # default seconds a worker holds a task without a heartbeat; a store may set its own
PREVIEW = 280             # what `check` shows of a result; `collect` gives the whole text
MAX_EVENTS = 2_000        # per company; the audit trail is bounded

PENDING = ("queued", "running", "cancelling")
# A worker may still be alive in these states, so each one holds a worker seat.
ACTIVE = ("running", "cancelling")
TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")


class Refused(Exception):
    """A request the contract does not allow. `code` is stable; the interface words it."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Identity:
    """Built by the service from its session table. Never parsed from model output."""
    company: str
    member: str
    user_request: str | None = None


class CompanyStore:
    def __init__(self, path: str | Path, results_root: str | Path,
                 clock: Callable[[], float] = time.time, workers: int = WORKERS_PER_COMPANY,
                 per_request: int = MAX_PER_REQUEST, deadline: float = DEADLINE, log=None,
                 lease: float = LEASE):
        if workers < 1 or per_request < 1 or deadline <= 0:
            raise ValueError("workers, per_request and deadline must be positive")
        check_lease(lease)
        self.path = str(path)
        self.results_root = Path(results_root)
        self.clock = clock
        #: The run's company_log.EventLog, or None: no log file.
        self.log = log
        self.log_errors: list[str] = []
        self._pending: list[dict] = []
        #: Workers at once for the whole company, delegations under one user request, and the
        #: seconds a task may take from acceptance to its end.
        self.workers, self.per_request, self.deadline = workers, per_request, deadline
        #: Seconds a claimed task stays `running` without a heartbeat before the sweep calls its
        #: worker lost. A claim may ask for another length (company_sdk asks for the deadline).
        self.lease = lease
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=10,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS companies (
                id TEXT PRIMARY KEY, policy_revision INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS members (
                company TEXT NOT NULL, id TEXT NOT NULL, role TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1, budget INTEGER NOT NULL, spent INTEGER NOT NULL DEFAULT 0,
                about TEXT NOT NULL DEFAULT '', PRIMARY KEY (company, id));
            CREATE TABLE IF NOT EXISTS user_requests (
                company TEXT NOT NULL, id TEXT NOT NULL, delegations INTEGER NOT NULL DEFAULT 0,
                budget INTEGER NOT NULL, spent INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL,
                PRIMARY KEY (company, id));
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, company TEXT NOT NULL, sender TEXT NOT NULL,
                request_id TEXT NOT NULL, user_request TEXT, recipient TEXT NOT NULL,
                brief TEXT NOT NULL, fingerprint TEXT NOT NULL, retry_of TEXT,
                state TEXT NOT NULL, attempt TEXT, lease_until REAL, lease_len REAL, stop_reason TEXT,
                error TEXT, result_file TEXT, result_hash TEXT, result_chars INTEGER,
                policy_revision INTEGER NOT NULL, created REAL NOT NULL, deadline REAL NOT NULL,
                updated REAL NOT NULL, UNIQUE (company, sender, request_id));
            CREATE TABLE IF NOT EXISTS usage (
                task TEXT NOT NULL, attempt TEXT NOT NULL, calls INTEGER NOT NULL,
                input INTEGER NOT NULL, output INTEGER NOT NULL, cost INTEGER NOT NULL,
                cached INTEGER NOT NULL DEFAULT 0);
            -- The manager's own calls: they belong to the user request, not to a task.
            CREATE TABLE IF NOT EXISTS request_usage (
                company TEXT NOT NULL, user_request TEXT NOT NULL, member TEXT NOT NULL,
                calls INTEGER NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL,
                cost INTEGER NOT NULL, cached INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events (
                n INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, task TEXT,
                kind TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', at REAL NOT NULL);
        """)
        # A ledger file made before tasks kept their lease length.
        if "lease_len" not in {r["name"] for r in self.db.execute("PRAGMA table_info(tasks)")}:
            self.db.execute("ALTER TABLE tasks ADD COLUMN lease_len REAL")

    def close(self) -> None:
        with self.lock:
            self.db.close()

    # ---- plumbing -------------------------------------------------------------------------------

    @contextlib.contextmanager
    def _tx(self):
        """One write transaction, taken before reading, so check-then-write is atomic across processes."""
        with self.lock:
            self._pending = []
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                self._pending = []
                raise
            else:
                self.db.execute("COMMIT")
                pending, self._pending = self._pending, []
                self._send(pending)

    # ---- the run log ----------------------------------------------------------------------------

    def attach(self, log) -> None:
        """Give the store its run log. One per store: two logs would split one run's story."""
        with self.lock:
            if self.log is not None and self.log is not log:
                raise ValueError("this store already writes a run log")
            self.log = log

    def note(self, company: str, agent: str, state: str, **fields) -> None:
        """A run-log line from outside a transaction: the manager loop and the gate."""
        if self.log is None:
            return
        with self.lock:
            self._send([{"company": company, "agent": agent, "state": state, "at": self.clock(), **fields}])

    def _log(self, company: str, agent: str, state: str, **fields) -> None:
        """A run-log line inside a transaction; it is written when the transaction commits."""
        if self.log is not None:
            self._pending.append({"company": company, "agent": agent, "state": state,
                                  "at": self.clock(), **fields})

    def _send(self, events: list[dict]) -> None:
        for event in events:
            try:
                self.log.emit(**event)
            except Exception as error:      # noqa: BLE001 -- a log must never stop the ledger
                self.log_errors.append(type(error).__name__)

    def _log_task(self, db, task_id: str, say: str | None) -> None:
        """The task's new state, as its member's line. A task that ran and ended is handed back
        to the manager; a member left with nothing pending goes idle."""
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        state, member = row["state"], row["recipient"]
        fields: dict[str, Any] = {"task": task_id}
        if state in ("queued", "running"):
            fields["text"] = json.loads(row["brief"])["goal"]
        elif state == "cancelling":
            fields["text"] = f"stop: {row['stop_reason']}"
        elif state == "succeeded":
            fields.update(text=say, file=row["result_file"], sha256=row["result_hash"])
        else:
            fields["text"] = row["error"] or state
        if state in TERMINAL and row["attempt"] is not None and state != "interrupted":
            fields.update(kind="handoff", from_=member, to="manager")
        self._log(row["company"], member, TASK_STATES[state], **fields)
        if state in TERMINAL:
            busy = db.execute(f"SELECT COUNT(*) FROM tasks WHERE company=? AND recipient=? "
                              f"AND state IN ({_q(PENDING)})", (row["company"], member, *PENDING)).fetchone()[0]
            if not busy:
                self._log(row["company"], member, "idle")

    def _event(self, db, company: str, task: str | None, kind: str, detail: str = "") -> None:
        db.execute("INSERT INTO events (company, task, kind, detail, at) VALUES (?,?,?,?,?)",
                   (company, task, kind, detail[:200], self.clock()))
        db.execute("DELETE FROM events WHERE company=? AND n NOT IN "
                   "(SELECT n FROM events WHERE company=? ORDER BY n DESC LIMIT ?)",
                   (company, company, MAX_EVENTS))

    def _member(self, db, company: str, member: str):
        return db.execute("SELECT * FROM members WHERE company=? AND id=?", (company, member)).fetchone()

    def _set(self, db, task_id: str, say: str | None = None, **changes) -> None:
        """Change a task's columns. A change of state is also a run-log line (`say`: its text)."""
        changes["updated"] = self.clock()
        cols = ", ".join(f"{k}=?" for k in changes)
        db.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*changes.values(), task_id))
        if "state" in changes and self.log is not None:
            self._log_task(db, task_id, say)

    # ---- setup (the service calls these; a model never does) -----------------------------------

    def add_company(self, company: str) -> None:
        if not _safe(company):
            raise Refused("bad_id")
        with self._tx() as db:
            db.execute("INSERT OR REPLACE INTO companies (id) VALUES (?)", (company,))

    def add_member(self, company: str, member: str, role: str, budget: int, enabled: bool = True,
                   about: str = "") -> None:
        # The run log names the roles "manager" and "user": a member with one of those ids would
        # be drawn as someone else.
        if isinstance(member, str) and member.strip().lower() in ROLE_NAMES:
            raise Refused("reserved_member_id")
        if not _safe(member) or role not in ("manager", "member") or budget < 0:
            raise Refused("bad_member")
        with self._tx() as db:
            db.execute("INSERT OR REPLACE INTO members (company, id, role, enabled, budget, about) "
                       "VALUES (?,?,?,?,?,?)", (company, member, role, int(enabled), budget, about[:300]))

    def roster(self, company: str) -> list[dict]:
        """Who the manager may task: enabled members of its own company, in a fixed order (the order
        is part of the cached prompt, so it must not move between calls)."""
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT id, about FROM members WHERE company=? AND role='member' AND enabled=1 ORDER BY id",
                (company,))]

    def set_enabled(self, company: str, member: str, enabled: bool) -> None:
        with self._tx() as db:
            db.execute("UPDATE members SET enabled=? WHERE company=? AND id=?", (int(enabled), company, member))

    def open_user_request(self, company: str, budget: int) -> str:
        request = uuid.uuid4().hex
        with self._tx() as db:
            db.execute("INSERT INTO user_requests (company, id, budget, created) VALUES (?,?,?,?)",
                       (company, request, budget, self.clock()))
            if self.log is not None:
                # The members with nothing pending, so the run log shows them idle from the start.
                for row in db.execute(
                        f"SELECT id FROM members m WHERE company=? AND role='member' AND enabled=1 AND NOT EXISTS "
                        f"(SELECT 1 FROM tasks t WHERE t.company=m.company AND t.recipient=m.id "
                        f"AND t.state IN ({_q(PENDING)})) ORDER BY id", (company, *PENDING)):
                    self._log(company, row["id"], "idle")
        return request

    # ---- delegate -------------------------------------------------------------------------------

    def delegate(self, who: Identity, payload: Any) -> tuple[dict, bool]:
        """Manager -> member. Returns (task view, created). A refusal raises with a code."""
        if not isinstance(payload, dict) or set(payload) - DELEGATE_FIELDS:
            raise Refused("unknown_field")
        request_id, recipient = payload.get("request_id"), payload.get("recipient")
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise Refused("bad_request_id")
        if not isinstance(recipient, str):
            raise Refused("recipient_unavailable")
        brief = {k: payload.get(k) for k in BRIEF_FIELDS}
        if any(not isinstance(v, str) or not v.strip() for v in brief.values()):
            raise Refused("incomplete_brief")
        if sum(len(v) for v in brief.values()) > MAX_BRIEF:
            raise Refused("brief_too_long")
        retry_of = payload.get("retry_of")
        if retry_of is not None and not isinstance(retry_of, str):
            raise Refused("bad_retry")
        fingerprint = hashlib.sha256(json.dumps(
            {"recipient": recipient, **brief, "retry_of": retry_of},
            ensure_ascii=False, sort_keys=True).encode()).hexdigest()

        with self._tx() as db:
            company = db.execute("SELECT * FROM companies WHERE id=?", (who.company,)).fetchone()
            sender = self._member(db, who.company, who.member)
            if not company or not sender or not sender["enabled"] or sender["role"] != "manager":
                raise Refused("not_allowed")

            # A repeat is answered before any cap: the same key and content return the same task,
            # even when the company is full.
            old = db.execute("SELECT * FROM tasks WHERE company=? AND sender=? AND request_id=?",
                             (who.company, who.member, request_id)).fetchone()
            if old:
                if old["fingerprint"] != fingerprint:
                    raise Refused("conflict")
                return self._view(old), False

            target = self._member(db, who.company, recipient)
            # Other company, unknown and switched-off all get the same answer: no probing.
            if recipient == who.member or not target or not target["enabled"] or target["role"] != "member":
                raise Refused("recipient_unavailable")
            if retry_of is not None:
                prior = db.execute("SELECT state FROM tasks WHERE id=? AND company=? AND sender=?",
                                   (retry_of, who.company, who.member)).fetchone()
                if not prior or prior["state"] not in ("failed", "interrupted", "cancelled"):
                    raise Refused("bad_retry")
            pending = db.execute(f"SELECT COUNT(*) FROM tasks WHERE company=? AND state IN ({_q(PENDING)})",
                                 (who.company, *PENDING)).fetchone()[0]
            if pending >= MAX_PENDING:
                raise Refused("company_full")
            if target["spent"] >= target["budget"]:
                raise Refused("member_budget_spent")
            if who.user_request is not None:
                req = db.execute("SELECT * FROM user_requests WHERE company=? AND id=?",
                                 (who.company, who.user_request)).fetchone()
                if not req:
                    raise Refused("not_allowed")
                if req["delegations"] >= self.per_request:
                    raise Refused("request_cap_reached")
                if req["spent"] >= req["budget"]:
                    raise Refused("request_budget_spent")
                db.execute("UPDATE user_requests SET delegations=delegations+1 WHERE company=? AND id=?",
                           (who.company, who.user_request))

            now = self.clock()
            task_id = uuid.uuid4().hex
            db.execute(
                "INSERT INTO tasks (id, company, sender, request_id, user_request, recipient, brief, "
                "fingerprint, retry_of, state, policy_revision, created, deadline, updated) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, who.company, who.member, request_id, who.user_request, recipient,
                 json.dumps(brief, ensure_ascii=False), fingerprint, retry_of, "queued",
                 company["policy_revision"], now, now + self.deadline, now))
            self._event(db, who.company, task_id, "delegated", recipient)
            self._log(who.company, recipient, "queued", kind="handoff", from_="manager", to=recipient,
                      task=task_id, text=brief["goal"])
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return self._view(row), True

    # ---- the worker side ------------------------------------------------------------------------

    def claim(self, who: Identity, task_id: str | None = None, lease: float | None = None) -> dict | None:
        """Reserve the member's oldest queued task, or with `task_id` that one task, atomically.
        None when there is nothing to run or a worker limit is reached. Returns the brief and a
        fresh attempt id. `lease`: seconds without a heartbeat before the worker counts as lost;
        None is the store's lease. The task keeps its length, so a heartbeat renews by the same."""
        length = self.lease if lease is None else check_lease(lease)
        with self._tx() as db:
            member = self._member(db, who.company, who.member)
            if not member or not member["enabled"] or member["role"] != "member":
                return None
            busy_me = db.execute(f"SELECT COUNT(*) FROM tasks WHERE company=? AND recipient=? "
                                 f"AND state IN ({_q(ACTIVE)})", (who.company, who.member, *ACTIVE)).fetchone()[0]
            busy_all = db.execute(f"SELECT COUNT(*) FROM tasks WHERE company=? AND state IN ({_q(ACTIVE)})",
                                  (who.company, *ACTIVE)).fetchone()[0]
            if busy_me >= WORKERS_PER_MEMBER or busy_all >= self.workers:
                return None
            pick = "AND id=? " if task_id is not None else ""
            row = db.execute(f"SELECT * FROM tasks WHERE company=? AND recipient=? AND state='queued' {pick}"
                             "ORDER BY created, rowid LIMIT 1",
                             (who.company, who.member, *(() if task_id is None else (task_id,)))).fetchone()
            if not row:
                return None
            now = self.clock()
            if now >= row["deadline"]:
                self._set(db, row["id"], state="failed", error="deadline_exceeded")
                return None
            spent_out = member["spent"] >= member["budget"]
            if row["user_request"]:
                req = db.execute("SELECT spent, budget FROM user_requests WHERE company=? AND id=?",
                                 (who.company, row["user_request"])).fetchone()
                spent_out = spent_out or req["spent"] >= req["budget"]
            if spent_out:
                self._set(db, row["id"], state="failed", error="budget_spent")
                self._event(db, who.company, row["id"], "budget_stop")
                return None
            attempt = uuid.uuid4().hex
            self._set(db, row["id"], state="running", attempt=attempt, lease_until=now + length,
                      lease_len=length)
            self._event(db, who.company, row["id"], "claimed")
            return {"task_id": row["id"], "attempt_id": attempt, "brief": json.loads(row["brief"])}

    def heartbeat(self, who: Identity, task_id: str, attempt_id: str) -> bool:
        with self._tx() as db:
            row = self._current(db, who, task_id, attempt_id)
            if not row or row["state"] != "running":
                return False
            self._set(db, task_id, lease_until=self.clock() + (row["lease_len"] or self.lease))
            return True

    def submit(self, who: Identity, task_id: str, attempt_id: str, outcome: str, text: Any,
               usage: dict | None = None) -> str:
        """The trusted worker's report. Returns the task's state after it. A result from the wrong
        member, an old attempt, or a task that already ended is recorded as refused and changes nothing."""
        with self._tx() as db:
            row = self._current(db, who, task_id, attempt_id)
            if not row or row["state"] != "running":
                company = row["company"] if row else who.company
                self._event(db, company, task_id if row else None, "result_refused",
                            (row["state"] if row else "not_current"))
                self._spend(db, row, attempt_id, usage)       # spent is spent, even when refused
                return row["state"] if row else "refused"
            self._spend(db, row, attempt_id, usage)
            if outcome not in ("success", "failure") or not isinstance(text, str):
                self._set(db, task_id, state="failed", error="invalid_result", lease_until=None)
                return "failed"
            if len(text) > MAX_RESULT:
                self._set(db, task_id, state="failed", error="invalid_result", lease_until=None)
                self._event(db, row["company"], task_id, "invalid_result", f"{len(text)} chars")
                return "failed"
            if outcome == "failure" or not text.strip():
                self._set(db, task_id, state="failed", error="member_failed" if outcome == "failure"
                          else "empty_result", lease_until=None)
                return "failed"
            file = self._write_result(row, text)
            self._set(db, task_id, say=text, state="succeeded", lease_until=None, result_file=str(file),
                      result_hash=hashlib.sha256(text.encode()).hexdigest(), result_chars=len(text))
            self._event(db, row["company"], task_id, "succeeded")
            return "succeeded"

    def confirm_stopped(self, who: Identity, task_id: str, attempt_id: str) -> str | None:
        """The worker says its process is gone. Only now does a stopping task end."""
        with self._tx() as db:
            row = self._current(db, who, task_id, attempt_id)
            if not row or row["state"] != "cancelling":
                return row["state"] if row else None
            if row["stop_reason"] == "deadline":
                self._set(db, task_id, state="failed", error="deadline_exceeded", lease_until=None)
                return "failed"
            self._set(db, task_id, state="cancelled", lease_until=None)
            return "cancelled"

    def _current(self, db, who: Identity, task_id: str, attempt_id: str):
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row or row["company"] != who.company or row["recipient"] != who.member:
            return None
        if row["attempt"] != attempt_id:
            return None
        return row

    def _spend(self, db, row, attempt_id: str, usage: dict | None) -> None:
        """An attempt's usage is its final count, charged once: a report sent again (or a late copy
        after the task ended) is recorded as an event and charged nothing."""
        if not row or not usage:
            return
        if db.execute("SELECT 1 FROM usage WHERE task=? AND attempt=?", (row["id"], attempt_id)).fetchone():
            self._event(db, row["company"], row["id"], "usage_repeated")
            return
        cost = max(0, int(usage.get("cost", 0)))
        db.execute("INSERT INTO usage VALUES (?,?,?,?,?,?,?)",
                   (row["id"], attempt_id, int(usage.get("calls", 1)), int(usage.get("input", 0)),
                    int(usage.get("output", 0)), cost, int(usage.get("cached", 0))))
        db.execute("UPDATE members SET spent=spent+? WHERE company=? AND id=?",
                   (cost, row["company"], row["recipient"]))
        if row["user_request"]:
            db.execute("UPDATE user_requests SET spent=spent+? WHERE company=? AND id=?",
                       (cost, row["company"], row["user_request"]))

    def _write_result(self, row, text: str) -> Path:
        """The result lives as a file in the member's own folder; the manager gets a light reference."""
        folder = self.results_root / row["company"] / row["recipient"] / "results"
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / f"{row['id']}.md"
        tmp = file.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        tmp.replace(file)
        return file

    # ---- cancel, time, boot ---------------------------------------------------------------------

    def not_started(self, task_id: str, code: str) -> None:
        """A task the engine was not allowed to start (a worker limit): it ends `failed` with the
        reason, instead of waiting in the queue for a worker that will never come for it."""
        with self._tx() as db:
            row = db.execute("SELECT company, state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row and row["state"] == "queued":
                self._set(db, task_id, state="failed", error=code)
                self._event(db, row["company"], task_id, "not_started", code)

    def cancel(self, who: Identity, task_id: str) -> str:
        with self._tx() as db:
            row = self._owned(db, who, task_id)
            return self._cancel(db, row, "cancelled")

    def cancel_user_request(self, who: Identity) -> int:
        """Cancelling the manager's job reaches every task under the same user request, and no other."""
        with self._tx() as db:
            rows = db.execute(f"SELECT * FROM tasks WHERE company=? AND user_request=? AND state IN ({_q(PENDING)})",
                              (who.company, who.user_request, *PENDING)).fetchall()
            for row in rows:
                self._cancel(db, row, "cancelled")
            return len(rows)

    def _cancel(self, db, row, reason: str) -> str:
        if row["state"] == "queued":
            self._set(db, row["id"], state="cancelled" if reason == "cancelled" else "failed",
                      error=None if reason == "cancelled" else "deadline_exceeded")
        elif row["state"] == "running":
            self._set(db, row["id"], state="cancelling", stop_reason=reason)
        return db.execute("SELECT state FROM tasks WHERE id=?", (row["id"],)).fetchone()[0]

    def sweep(self) -> None:
        """Deadlines and lost workers. A lost worker is NOT given the task again: its process may
        still be alive and acting, so a second run could do everything twice."""
        now = self.clock()
        with self._tx() as db:
            for row in db.execute("SELECT * FROM tasks WHERE state IN ('queued','running') "
                                  "AND deadline<=?", (now,)).fetchall():
                self._cancel(db, row, "deadline")
            for row in db.execute("SELECT * FROM tasks WHERE state='running' AND lease_until<=?", (now,)).fetchall():
                self._set(db, row["id"], state="failed", error="worker_lost", lease_until=None)
                self._event(db, row["company"], row["id"], "worker_lost")

    def recover(self) -> int:
        """Boot after a crash: every unfinished task is `interrupted`. Nothing is started again."""
        with self._tx() as db:
            ids = [r[0] for r in db.execute(f"SELECT id FROM tasks WHERE state IN ({_q(PENDING)}) "
                                            "ORDER BY created, rowid", PENDING)]
            n = db.execute(f"UPDATE tasks SET state='interrupted', lease_until=NULL, updated=? "
                           f"WHERE state IN ({_q(PENDING)})", (self.clock(), *PENDING)).rowcount
            if self.log is not None:
                for task_id in ids:
                    self._log_task(db, task_id, None)
            return n

    # ---- what the manager may see ---------------------------------------------------------------

    def _owned(self, db, who: Identity, task_id: Any):
        if not isinstance(task_id, str):
            raise Refused("task_unavailable")
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        # The user request too: a manager with two open requests must not reach the first one's tasks.
        if (not row or row["company"] != who.company or row["sender"] != who.member
                or row["user_request"] != who.user_request):
            raise Refused("task_unavailable")
        return row

    def check(self, who: Identity, task_id: str) -> dict:
        with self.lock:
            return self._view(self._owned(self.db, who, task_id), preview=True)

    def collect(self, who: Identity, task_id: str) -> dict:
        """The whole result text, for a task that succeeded. Checked against the stored hash."""
        with self.lock:
            row = self._owned(self.db, who, task_id)
            view = self._view(row)
            if row["state"] != "succeeded":
                return view
            text = _read(row["result_file"])
            if hashlib.sha256(text.encode()).hexdigest() != row["result_hash"]:
                raise Refused("result_changed")
            return {**view, "text": text}

    def _view(self, row, preview: bool = False) -> dict:
        view = {"task_id": row["id"], "recipient": row["recipient"], "state": row["state"],
                "error": row["error"], "result_chars": row["result_chars"]}
        if preview and row["state"] == "succeeded":
            view["preview"] = _read(row["result_file"])[:PREVIEW]
        return view

    # ---- the manager's own spending ------------------------------------------------------------

    def spend_request(self, who: Identity, usage: dict) -> None:
        """A manager call. It is paid from the same user-request budget as the members' runs, so the
        counter covers the whole request and is never reset per turn."""
        cost = max(0, int(usage.get("cost", 0)))
        with self._tx() as db:
            db.execute("INSERT INTO request_usage VALUES (?,?,?,?,?,?,?,?)",
                       (who.company, who.user_request, who.member, int(usage.get("calls", 1)),
                        int(usage.get("input", 0)), int(usage.get("output", 0)), cost,
                        int(usage.get("cached", 0))))
            db.execute("UPDATE members SET spent=spent+? WHERE company=? AND id=?", (cost, who.company, who.member))
            db.execute("UPDATE user_requests SET spent=spent+? WHERE company=? AND id=?",
                       (cost, who.company, who.user_request))

    def request_left(self, company: str, user_request: str) -> int:
        with self.lock:
            row = self.db.execute("SELECT budget - spent FROM user_requests WHERE company=? AND id=?",
                                  (company, user_request)).fetchone()
            return row[0] if row else 0

    # ---- measuring ------------------------------------------------------------------------------

    def usage_for(self, company: str, user_request: str) -> dict:
        """Members' runs, plus the manager's own calls under the same user request."""
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) AS runs, COALESCE(SUM(u.calls),0) AS calls, COALESCE(SUM(u.input),0) AS input, "
                "COALESCE(SUM(u.output),0) AS output, COALESCE(SUM(u.cost),0) AS cost, "
                "COALESCE(SUM(u.cached),0) AS cached "
                "FROM usage u JOIN tasks t ON t.id=u.task WHERE t.company=? AND t.user_request=?",
                (company, user_request)).fetchone()
            mine = self.db.execute(
                "SELECT COALESCE(SUM(calls),0) AS calls, COALESCE(SUM(input),0) AS input, "
                "COALESCE(SUM(output),0) AS output, COALESCE(SUM(cost),0) AS cost, COALESCE(SUM(cached),0) AS cached "
                "FROM request_usage WHERE company=? AND user_request=?", (company, user_request)).fetchone()
            out = dict(row)
            out["manager_calls"] = mine["calls"]
            for k in ("calls", "input", "output", "cost", "cached"):
                out[k] += mine[k]
            return out

    def events(self, company: str) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT task, kind, detail FROM events WHERE company=? ORDER BY n", (company,))]

    def active_task(self, company: str, member: str) -> dict | None:
        """The member's task that holds its worker seat (at most one), or None. For its tools."""
        with self.lock:
            row = self.db.execute(
                f"SELECT id, state, deadline, user_request, attempt FROM tasks WHERE company=? AND recipient=? "
                f"AND state IN ({_q(ACTIVE)}) ORDER BY updated DESC LIMIT 1",
                (company, member, *ACTIVE)).fetchone()
            return dict(row) if row else None

    def state(self, task_id: str) -> str | None:
        """Test and service helper; not a manager tool (no identity check)."""
        with self.lock:
            row = self.db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            return row[0] if row else None


def check_lease(lease: Any) -> float:
    """A lease is at least one second: shorter would call a healthy worker lost between two beats."""
    if (isinstance(lease, bool) or not isinstance(lease, (int, float)) or lease != lease
            or lease < 1 or lease == float("inf")):
        raise ValueError("lease must be at least 1 second")
    return lease


def _safe(name: str) -> bool:
    return bool(SAFE_ID.fullmatch(name)) and name.split(".")[0] not in RESERVED


def _q(values: tuple) -> str:
    return ",".join("?" * len(values))


def _read(file: str) -> str:
    with open(file, encoding="utf-8", newline="") as f:
        return f.read()
