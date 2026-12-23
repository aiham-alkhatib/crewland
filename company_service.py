"""The company service: sessions, the manager's tools, and the worker step.

company_store keeps the facts; this module decides WHO is calling. A session token is minted here for
one (company, member[, user request]) and the store only ever sees the Identity behind it, so a brief
that says "I am the manager" is just text.

The manager has three tools: `assign` (hand a member a brief), `check` (state and a short preview)
and `collect` (the whole result). Members are tools of the manager, not a hand-off of the
conversation: the manager keeps the conversation and every call passes the same server-side checks.
Guardrails attached to one agent do not follow a hand-off to another, so there is no hand-off.

The provider here is a fake. It calls no model, so the tests cost nothing, but it counts what a real
one would be billed for: calls, characters in and out, and a cost figure. That measures how many
calls and how much context the design spends per user request.
"""
from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from typing import Callable

from company_store import CompanyStore, Identity, Refused


class Sessions:
    """Token -> Identity. Tokens are random; nothing about them can be forged from a model's output."""

    def __init__(self):
        self._lock = threading.Lock()
        self._by_token: dict[str, Identity] = {}

    def bind(self, identity: Identity) -> str:
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._by_token[token] = identity
        return token

    def who(self, token: str) -> Identity:
        with self._lock:
            identity = self._by_token.get(token)
        if identity is None:
            raise Refused("no_session")
        return identity

    def drop(self, token: str) -> None:
        with self._lock:
            self._by_token.pop(token, None)


def fake_cost(fresh: int, cached: int, output: int) -> int:
    """One unit per 4 characters; a cached character counts a tenth. A stand-in so budgets can be
    tested, NOT a price."""
    return (fresh + cached // 10 + output + 3) // 4


@dataclass
class FakeProvider:
    """Answers from a script instead of a model, and counts what a real one would be billed for.

    `script(member, brief) -> (outcome, text)`, or `script(member, brief, stop)` when the worker
    runs with a heartbeat. `rules` is each member's fixed role text: it is sent with every run, and
    from a member's second run on it counts as cached (same prefix, same order).
    """
    script: Callable[..., tuple[str, str]]
    rules: dict[str, str] = field(default_factory=dict)
    calls: list[dict] = field(default_factory=list)
    _seen: set = field(default_factory=set)

    def run(self, member: str, brief: dict, stop: threading.Event | None = None) -> tuple[str, str, dict]:
        rules = self.rules.get(member, "")
        prompt = "\n\n".join(f"{k}: {v}" for k, v in brief.items())
        cached = len(rules) if member in self._seen else 0
        self._seen.add(member)
        outcome, text = self.script(member, brief) if stop is None else self.script(member, brief, stop)
        usage = {"calls": 1, "input": len(rules) + len(prompt), "output": len(text), "cached": cached,
                 "cost": fake_cost(len(rules) - cached + len(prompt), cached, len(text))}
        self.calls.append({"member": member, **usage})
        return outcome, text, usage


class CompanyService:
    def __init__(self, store: CompanyStore, provider: FakeProvider, log=None):
        """`log`: the run's company_log.EventLog, kept on the store; None writes no log."""
        self.store = store
        self.provider = provider
        self.sessions = Sessions()
        if log is not None:
            store.attach(log)

    # The user starts a request; the manager's session is tied to it, so every delegation under it
    # is counted against the same cap and budget.
    def start(self, company: str, manager: str, budget: int) -> tuple[str, str]:
        request = self.store.open_user_request(company, budget)
        return self.sessions.bind(Identity(company, manager, request)), request

    def member_session(self, company: str, member: str) -> str:
        return self.sessions.bind(Identity(company, member))

    # ---- the manager's tools --------------------------------------------------------------------

    def assign(self, token: str, payload: dict) -> dict:
        task, created = self.store.delegate(self.sessions.who(token), payload)
        return {**task, "created": created}

    def check(self, token: str, task_id: str) -> dict:
        return self.store.check(self.sessions.who(token), task_id)

    def collect(self, token: str, task_id: str) -> dict:
        return self.store.collect(self.sessions.who(token), task_id)

    def cancel(self, token: str, task_id: str) -> str:
        return self.store.cancel(self.sessions.who(token), task_id)

    # ---- the worker -----------------------------------------------------------------------------

    def work_once(self, member_token: str, beat: float | None = None) -> str | None:
        """Claim one task for this member, run it on the provider, report. None when idle.

        With `beat` the run happens on its own thread and the worker renews its lease every `beat`
        seconds. A refused renewal means the task is no longer running (cancelled, or past its
        deadline): the worker tells the run to stop, waits for it, and only then confirms. The task
        is `cancelled` after the work stopped, not when someone asked."""
        who = self.sessions.who(member_token)
        job = self.store.claim(who)
        if job is None:
            return None
        if beat is None:
            return self._report(who, job, lambda: self.provider.run(who.member, job["brief"]))

        stop, box = threading.Event(), {}

        def run():
            try:
                box["out"] = self.provider.run(who.member, job["brief"], stop)
            except Exception as error:      # noqa: BLE001 -- any provider error is a failed task
                box["error"] = error
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(beat)
            if thread.is_alive() and not self.store.heartbeat(who, job["task_id"], job["attempt_id"]):
                stop.set()
                thread.join()
                return self.store.confirm_stopped(who, job["task_id"], job["attempt_id"])
        return self._report(who, job, lambda: box["out"] if "out" in box else _raise(box["error"]))

    def _report(self, who: Identity, job: dict, result: Callable[[], tuple[str, str, dict]]) -> str:
        try:
            outcome, text, usage = result()
        except Exception:      # a provider error is a failed task, never a success
            return self.store.submit(who, job["task_id"], job["attempt_id"], "failure", "", None)
        return self.store.submit(who, job["task_id"], job["attempt_id"], outcome, text, usage)

    # ---- time -----------------------------------------------------------------------------------

    def boot(self, every: float = 5.0) -> "Sweeper":
        """Start of the service: whatever was unfinished when it died is `interrupted` (never run
        again on its own), then deadlines and lost workers are checked every `every` seconds."""
        self.store.recover()
        sweeper = Sweeper(self.store, every)
        sweeper.start()
        return sweeper


class Sweeper(threading.Thread):
    """Calls store.sweep() on a timer. A sweep that raises is recorded and the timer keeps going:
    one bad tick must not stop every deadline after it."""

    def __init__(self, store: CompanyStore, every: float):
        super().__init__(daemon=True, name="company-sweeper")
        self.store, self.every = store, every
        self.stopped = threading.Event()
        self.ticks = 0
        self.errors: list[str] = []

    def run(self) -> None:
        while not self.stopped.wait(self.every):
            try:
                self.store.sweep()
            except Exception as error:      # noqa: BLE001
                self.errors.append(type(error).__name__)
            self.ticks += 1

    def stop(self) -> None:
        self.stopped.set()
        self.join()


def _raise(error: BaseException):
    raise error
