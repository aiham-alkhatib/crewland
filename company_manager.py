"""The manager's loop: plan, hand out briefs, read results, answer.

One visible manager, members as its tools (company_service). This module is the loop around the
manager's model, and it keeps the limits a model cannot talk its way past:

    * EFFORT. The manager's first act is a plan that names the size of the job. The size caps how
      many members it may task under this request (a simple question = the manager alone, a
      comparison = 2-4, a big job = up to the request cap). The cap is checked here, not left to
      the prompt. A brief over the cap gets a refusal tied to that call; it is not dropped silently.
    * TWO LEDGERS. plan.md: facts, guesses and steps, rewritten on every plan. progress.jsonl: one
      line per manager turn. Progress is judged from facts the server saw (a task was created, a
      task ended, a result was read for the first time, an answer), never from the model saying it
      is making progress, which would cost a call and prove nothing.
    * STALLS. Three turns in a row without progress -> the manager must plan again. Three more ->
      the request stops as `stalled`. A hard cap on manager turns keeps refusals from looping forever.
    * ONE BUDGET. Manager calls are paid from the same user-request budget as the members' runs.
    * THE PROMPT IS SPLIT for caching: a stable block (rules, tools, roster; fixed order, no clock)
      and a variable block (the request, the plan, what came back). A result enters the manager's
      context as a short preview; the whole text only when the manager asks to `collect` it.

No fallback: a model error ends the request as `model_error`; it is not retried on another engine.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from company_service import CompanyService, fake_cost
from company_store import MAX_PER_REQUEST, TERMINAL, Refused
from company_tools import TOOLS_LINE

EFFORT = {"simple": 0, "compare": 4, "big": MAX_PER_REQUEST}
MAX_TURNS = 12
STALL_LIMIT = 3
WAIT_MARGIN = 100       # a turn waits up to the store's deadline plus this; the sweeper ends anything older

RULES = """You are the manager of a small company. The user talks to you only.
Size the job first, in a plan:
- simple: you answer yourself. Do not task anyone.
- compare: 2 to 4 members, each on one independent part.
- big: more members, up to the company's limit.
A brief has three parts: goal, deliverable (the shape of the answer) and bounds (what not to do).
Ask members for independent parts together; wait for a result only when the next brief needs it.
You see a short preview of each result. Collect the whole text only when the preview is not enough.
""" + TOOLS_LINE

TOOLS = """plan {effort: simple|compare|big, facts: [..], guesses: [..], steps: [..]}
assign {calls: [{request_id, recipient, goal, deliverable, bounds}, ..]}
collect {task_id}
answer {text}"""


@dataclass
class Prompt:
    stable: str
    variable: str
    # For fake models only: the same facts as `variable`, as data. A real adapter sends the two texts.
    view: dict = field(default_factory=dict)


class ManagerModel(Protocol):
    def decide(self, prompt: Prompt) -> tuple[dict, dict]: ...


@dataclass
class FakeManager:
    """A scripted manager. `policy(view) -> action`. Counts like FakeProvider: the stable block is
    cached from the second call on when it did not change."""
    policy: Callable[[dict], dict]
    calls: list[dict] = field(default_factory=list)
    _last_stable: str | None = None

    def decide(self, prompt: Prompt) -> tuple[dict, dict]:
        action = self.policy(prompt.view)
        out = json.dumps(action, ensure_ascii=False)
        cached = len(prompt.stable) if prompt.stable == self._last_stable else 0
        self._last_stable = prompt.stable
        fresh = len(prompt.stable) - cached + len(prompt.variable)
        usage = {"calls": 1, "input": len(prompt.stable) + len(prompt.variable), "output": len(out),
                 "cached": cached, "cost": fake_cost(fresh, cached, len(out))}
        self.calls.append(usage)
        return action, usage


class Ledger:
    """plan.md and progress.jsonl in the manager's own folder, one folder per user request."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def write_plan(self, plan: dict) -> None:
        lines = [f"# Plan -- effort: {plan['effort']}", ""]
        for title, key in (("Facts", "facts"), ("Guesses", "guesses"), ("Steps", "steps")):
            lines += [f"## {title}", *[f"- {x}" for x in plan[key]], ""]
        tmp = self.folder / "plan.tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write("\n".join(lines))
        tmp.replace(self.folder / "plan.md")

    def step(self, **entry) -> None:
        with open(self.folder / "progress.jsonl", "a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


class ManagerLoop:
    def __init__(self, service: CompanyService, company: str, manager: str, model: ManagerModel,
                 drive: Callable[[], None] = lambda: None, sleep: Callable[[float], None] = time.sleep):
        self.svc, self.store = service, service.store
        self.company, self.manager, self.model = company, manager, model
        self.drive, self.sleep = drive, sleep

    def stable(self) -> str:
        roster = "\n".join(f"- {m['id']}: {m['about']}" for m in self.store.roster(self.company))
        return f"{RULES}\n\nTools:\n{TOOLS}\n\nMembers:\n{roster}"

    def run(self, text: str, budget: int) -> dict:
        token, request = self.svc.start(self.company, self.manager, budget)
        who = self.svc.sessions.who(token)
        ledger = Ledger(self.store.results_root / self.company / self.manager / "requests" / request)
        stable = self.stable()
        state = {"request": text, "plan": None, "tasks": {}, "notes": [], "collected": {}, "replans": 0}
        stalls = 0
        self._note("waiting", agent="user", kind="request", from_="user", to="manager", text=text)

        def end(outcome: str, answer: str | None = None) -> dict:
            ledger.step(turn=turn, act="end", outcome=outcome)
            if outcome == "answered":
                self._note("done", kind="handoff", from_="manager", to="user", text=answer)
            else:
                self._note("failed", text=outcome)
            return {"outcome": outcome, "answer": answer, "request": request,
                    "usage": self.store.usage_for(self.company, request)}

        for turn in range(1, MAX_TURNS + 1):
            if self.store.request_left(self.company, request) <= 0:
                return end("budget_spent")
            prompt = Prompt(stable, self._variable(state), view=_copy(state))
            try:
                action, usage = self.model.decide(prompt)
            except Exception:      # noqa: BLE001 -- no fallback engine, no silent retry
                return end("model_error")
            self.store.spend_request(who, usage)

            act = action.get("do") if isinstance(action, dict) else None
            self._note("working", kind="decision", text=_decision(act, action))
            if act == "answer" and isinstance(action.get("text"), str) and action["text"].strip():
                ledger.step(turn=turn, act="answer", progress=True)
                return end("answered", action["text"])
            progress, note = self._act(act, action, state, token, ledger)
            if note:
                state["notes"].append(note)
                self._note("working", text=note)
            ledger.step(turn=turn, act=act or "unknown", progress=progress, note=note)

            stalls = 0 if progress else stalls + 1
            if stalls >= STALL_LIMIT:
                if state["replans"]:
                    return end("stalled")
                state["replans"], state["plan"], stalls = 1, None, 0
                state["notes"].append("no progress in 3 turns: make a new plan")
        turn = MAX_TURNS
        return end("turn_cap")

    # ---- one action -----------------------------------------------------------------------------

    def _act(self, act, action: dict, state: dict, token: str, ledger: Ledger) -> tuple[bool, str | None]:
        if act == "plan":
            plan = _plan(action)
            if plan is None:
                return False, "plan refused: bad_plan"
            changed = plan != state["plan"]
            state["plan"] = plan
            ledger.write_plan(plan)
            return changed, None
        if act == "assign":
            return self._assign(action.get("calls"), state, token)
        if act == "collect":
            task_id = action.get("task_id")
            if task_id in state["collected"]:
                return False, f"collect {task_id}: already read"
            try:
                got = self.svc.collect(token, task_id)
            except Refused as refused:
                return False, f"collect refused: {refused.code}"
            if "text" not in got:
                return False, f"collect {task_id}: {got['state']}"
            state["collected"][task_id] = got["text"]
            return True, None
        return False, "unknown action"

    def _assign(self, calls, state: dict, token: str) -> tuple[bool, str | None]:
        if state["plan"] is None:
            return False, "assign refused: no_plan"
        if not isinstance(calls, list) or not calls:
            return False, "assign refused: no_calls"
        allowed = EFFORT[state["plan"]["effort"]]
        made, refusals, waiting = False, [], []
        for call in calls:
            rid = call.get("request_id") if isinstance(call, dict) else None
            known = rid in {t["request_id"] for t in state["tasks"].values()}
            if not known and len(state["tasks"]) >= allowed:
                refusals.append(f"{rid}: effort_exceeded")
                continue
            try:
                task = self.svc.assign(token, call)
            except Refused as refused:
                refusals.append(f"{rid}: {refused.code}")
                continue
            made = made or task["created"]
            state["tasks"].setdefault(task["task_id"], {"request_id": rid, "recipient": task["recipient"],
                                                        "state": task["state"]})
            waiting.append(task["task_id"])
        ended = self._await(token, waiting, state)
        note = ("refused " + "; ".join(refusals)) if refusals else None
        return made or ended, note

    def _await(self, token: str, ids: list[str], state: dict) -> bool:
        """Let the members work, then read what ended. True when a task reached an end it had not before."""
        start, fresh = time.monotonic(), False
        limit = self.store.deadline + WAIT_MARGIN
        if ids:
            self._note("waiting", text=f"waiting for {len(ids)} result(s)")
        while True:
            self.drive()
            open_ = []
            for task_id in ids:
                view = self.svc.check(token, task_id)
                seen = state["tasks"][task_id]
                if view["state"] in TERMINAL and seen["state"] not in TERMINAL:
                    fresh = True
                seen.update(state=view["state"], error=view["error"], preview=view.get("preview"))
                if view["state"] not in TERMINAL:
                    open_.append(task_id)
            if not open_ or time.monotonic() - start > limit:
                return fresh
            self.sleep(0.5)

    def _note(self, state: str, agent: str = "manager", **fields) -> None:
        """A line in the run log, if the store keeps one."""
        self.store.note(self.company, agent, state, **fields)

    # ---- the variable block ---------------------------------------------------------------------

    @staticmethod
    def _variable(state: dict) -> str:
        parts = [f"Request:\n{state['request']}"]
        if state["plan"]:
            parts.append("Plan:\n" + json.dumps(state["plan"], ensure_ascii=False, sort_keys=True))
        for task_id, t in state["tasks"].items():
            line = f"- {task_id} {t['recipient']} {t['state']}"
            if t.get("error"):
                line += f" ({t['error']})"
            if t.get("preview"):
                line += f": {t['preview']}"
            parts.append(line)
        for task_id, text in state["collected"].items():
            parts.append(f"Result {task_id}:\n{text}")
        parts += state["notes"][-5:]
        return "\n\n".join(parts)


def _plan(action: dict) -> dict | None:
    effort = action.get("effort")
    lists = {k: action.get(k, []) for k in ("facts", "guesses", "steps")}
    if effort not in EFFORT or not all(isinstance(v, list) and all(isinstance(x, str) for x in v)
                                       for v in lists.values()):
        return None
    if not lists["steps"]:
        return None
    return {"effort": effort, **lists}


def _decision(act, action) -> str:
    """The manager's turn as one line for the run log."""
    if act == "plan":
        steps = action.get("steps")
        steps = "; ".join(s for s in steps if isinstance(s, str)) if isinstance(steps, list) else ""
        return f"plan {action.get('effort')}: {steps}"
    if act == "assign":
        calls = action.get("calls") if isinstance(action.get("calls"), list) else []
        return "assign " + ", ".join(str(c.get("recipient")) for c in calls if isinstance(c, dict))
    if act == "collect":
        return f"collect {action.get('task_id')}"
    if act == "answer":
        return "answer"
    return "unknown action"


def _copy(state: dict) -> dict:
    return json.loads(json.dumps(state))
