"""The company on claude-agent-sdk subagents, with the ledger on every call.

The Agent SDK already provides the manager/member loop: one `AgentDefinition` per member (its own
prompt, tools, model, effort, maxTurns, MCP servers), a fresh context per member, members in
parallel, a cap on nesting depth and on how many run at once, and `max_budget_usd` over the whole
query, subagents included. This module adds what it lacks, through hooks on the `Agent` tool:

    * The CONTRACT. Every call becomes a task in company_store before it runs: a brief with a goal,
      a deliverable and bounds (refused otherwise, so the model rewrites it), the same refusals as
      `delegate` (unknown or other-company member, a switched-off member, the request cap, spent
      budgets), and one worker per member and the company's worker cap.
    * The RESULT AS A FILE in the member's own folder, with its hash, and an audit trail.
    * Members DO NOT DELEGATE: a call made from inside a subagent is refused here, and the spawn
      depth is set to 1 as well. Two locks, because a setting nobody reads back may not hold.
    * FOREGROUND ONLY. Subagents may run in the background; the hook asks for foreground
      (`run_in_background: false`) so the result comes back on this call and closes this task.
      Parallel work = several Agent calls in one message.

Observed on live runs:
    * `tool_response` of the Agent tool is a dict: `status`, `content: [{type: text, text}]`,
      `totalTokens`, `totalDurationMs`, `resolvedModel`, ... `_text()` reads `content`; a member's
      budget is charged its `totalTokens` (`_usage()`).
    * Without `strict_mcp_config`, the account's cloud connectors were loaded into the manager's
      session even with `mcp_servers={}` and no setting sources. The session is therefore strict.

Not proven: isolation. A subagent has no working folder of its own; it lives in the manager's
session. What a member can reach is decided by its tools, which come only from `member_servers`.

In-process ("sdk") member servers, read from the installed SDK (not yet seen on a live run):
    * The SDK serves only in-process servers of the top-level `mcp_servers` (it collects their
      `instance` there and routes the engine's calls to them by name); agent definitions travel to
      the engine as JSON and cannot hold one. So `options` lifts each member's sdk server to the
      session and lists it in that member's tools only.
    * Lifted, the manager can see those tools: `tools` limits built-in tools only. So they are NOT
      allowed up front. A PreToolUse hook allows a call only from the subagent that owns the
      server (`agent_id` set, `agent_type` = owner) and refuses every other caller. If that hook
      does not run, the call is not pre-approved: it falls to a permission prompt nobody answers.
    * A tool handler gets its arguments and nothing about the caller, so a server's handlers are
      bound to their member when it is made (company_tools).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Callable

from company_store import MAX_PER_REQUEST, CompanyStore, Identity, Refused, check_lease
from company_tools import TOOLS_LINE

MANAGER_RULES = """You are the manager of a small company. The user talks to you only.
Size the job before you delegate:
- a simple question: answer it yourself.
- a comparison: 2 to 4 members, each on one independent part.
- a big job: more members, within the company's limit.
Delegate with the Agent tool. Write the prompt in three parts, each on its own line:
Goal: what the member must find out or make.
Deliverable: the shape of the answer you want back.
Bounds: what the member must not do.
Ask for independent parts in the same message so they run together. Wait for a result only when
the next brief needs it.
The members' files are in their work folder, not in the current directory your environment names.
In your answer, name files by their path inside the work folder, never by an absolute path or a drive.
""" + TOOLS_LINE

MEMBER_RULES = """You are a member of a company. You get one brief from the manager and answer it.
Stay inside the brief's bounds. Return only the deliverable the brief asked for.
Your tools see only your work folder. It is not the current directory your environment names,
so never say a file is there. Name files by their path inside the work folder, like sub/file.py,
never by an absolute path or a drive."""

#: Where the engine's session runs. The engine writes this folder into what the manager and every
#: member read, so it is the drive's top, which names no person and no project. No member works in
#: it: their tools have their own work folder.
SESSION_CWD = os.path.abspath(os.sep)

HEADINGS = ("goal", "deliverable", "bounds")
_HEAD = re.compile(r"^\s*(goal|deliverable|bounds)\s*:\s*", re.IGNORECASE | re.MULTILINE)
AGENT_TOOLS = ("Agent", "Task")      # the same tool under its two names
SERVER_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]|_(?!_)){0,62}")   # no "__": it splits tool names

#: (company, member) -> {server name: inline MCP config}
MemberServers = Callable[[str, str], dict[str, dict[str, Any]]]


@dataclass
class MemberSetup:
    """What a member runs with."""
    about: str
    rules: str = ""
    model: str | None = None
    effort: str | None = None
    max_turns: int = 8
    #: The one place a member gets tools. None: no tools at all, not even built-in ones. Otherwise
    #: called once per session with (company, member); each returned server is inline in this
    #: member only and its tools are allowed as `mcp__<name>`. The manager never gets them. An
    #: in-process ("sdk") server is lifted to the session instead, and only its member may call it
    #: (see the module notes); company_tools.MemberTools.servers is one.
    member_servers: MemberServers | None = None
    #: True: `rules` is the member's whole prompt, without MEMBER_RULES.
    bare: bool = False


def parse_brief(prompt: Any) -> dict | None:
    """'Goal: .. / Deliverable: .. / Bounds: ..' -> the store's brief. None when a part is missing,
    repeated or empty; the store would refuse it anyway, here the model is told how to fix it."""
    if not isinstance(prompt, str):
        return None
    marks = list(_HEAD.finditer(prompt))
    names = [m.group(1).lower() for m in marks]
    if sorted(names) != sorted(HEADINGS):
        return None
    brief = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(prompt)
        brief[m.group(1).lower()] = prompt[m.end():end].strip()
    return brief if all(brief.values()) else None


class CompanyGate:
    """The hooks for one user request. Everything the manager delegates passes through `pre`."""

    def __init__(self, store: CompanyStore, manager: Identity, allowed: int = MAX_PER_REQUEST, log=None,
                 lease: float | None = None):
        """`log`: the run's company_log.EventLog, kept on the store; None writes no log.
        `lease`: how long a member's task stays alive without a heartbeat. None is the store's
        deadline: on this path nothing beats while a subagent thinks, so a shorter lease would
        sweep a member that is merely slow. Only the deadline ends it. A member's tool call
        (company_tools) renews the lease, so a shorter lease here means "silent this long = lost"."""
        if manager.user_request is None:
            raise ValueError("a gate belongs to one user request")
        self.store, self.manager, self.allowed = store, manager, allowed
        self.lease = check_lease(store.deadline if lease is None else lease)
        if log is not None:
            store.attach(log)
        self.running: dict[str, tuple[str, str, str]] = {}     # tool_use_id -> (task, attempt, member)
        self.delegated = 0
        #: Lifted in-process server -> the member that owns it; set by `options`.
        self.owners: dict[str, str] = {}

    def brief_for(self, tool_input: dict) -> tuple[dict | str, dict]:
        """The manager's call -> (the store's brief, the input the member runs with), or (a refusal
        code, _). Here the prompt IS the brief; a subclass may build the brief another way."""
        brief = parse_brief(tool_input.get("prompt"))
        if brief is None:
            return "incomplete_brief: write the prompt as three lines -- Goal:, Deliverable:, Bounds:", tool_input
        return brief, tool_input

    # ---- hooks (the SDK's HookCallback: (input, tool_use_id, context) -> output) -----------------

    async def pre(self, data: dict, tool_use_id: str | None, context: Any = None) -> dict:
        if data.get("tool_name") not in AGENT_TOOLS:
            return {}
        if data.get("agent_id"):
            return _deny("members_do_not_delegate")
        use_id = tool_use_id or data.get("tool_use_id")
        brief, tool_input = self.brief_for(data.get("tool_input") or {})
        recipient = tool_input.get("subagent_type")
        self._note("working", kind="decision", text=f"delegate to {recipient}")
        if isinstance(brief, str):
            return self._deny(brief)
        if self.delegated >= self.allowed:
            return self._deny("effort_exceeded")
        try:
            task, _ = self.store.delegate(self.manager, {"request_id": _request_id(use_id),
                                                         "recipient": recipient, **brief})
        except Refused as refused:
            return self._deny(refused.code)
        member = Identity(self.manager.company, recipient)
        job = self.store.claim(member, task["task_id"], lease=self.lease)
        if job is None:
            self.store.not_started(task["task_id"], "member_busy")
            return self._deny(self.store.check(self.manager, task["task_id"])["error"] or "member_busy")
        self.running[use_id] = (task["task_id"], job["attempt_id"], recipient)
        self.delegated += 1
        self._note("waiting", text=f"waiting for {len(self.running)} result(s)")
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                       "updatedInput": {**tool_input, "run_in_background": False}}}

    async def tool_pre(self, data: dict, tool_use_id: str | None, context: Any = None) -> dict:
        """A call to a lifted member server: allowed only from the member that owns it."""
        parts = str(data.get("tool_name") or "").split("__")
        owner = self.owners.get(parts[1]) if len(parts) >= 3 and parts[0] == "mcp" else None
        if owner is None:
            return {}
        if not data.get("agent_id"):
            return self._deny("member_tools_only")
        if data.get("agent_type") != owner:
            return self._deny("not_your_tool")
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}

    async def post(self, data: dict, tool_use_id: str | None, context: Any = None) -> dict:
        job = self.running.pop(tool_use_id or data.get("tool_use_id"), None)
        if job is None:
            return {}
        task_id, attempt, member = job
        response = data.get("tool_response")
        text = _text(response)
        who = Identity(self.manager.company, member)
        usage = _usage(response)
        if text is None:
            state = self.store.submit(who, task_id, attempt, "invalid", None, usage)
        else:
            state = self.store.submit(who, task_id, attempt, "success", text, usage)
        if state == "cancelling":          # the run has ended: only now is the task cancelled
            self.store.confirm_stopped(who, task_id, attempt)
        self._resume()
        return {}

    async def failed(self, data: dict, tool_use_id: str | None, context: Any = None) -> dict:
        job = self.running.pop(tool_use_id or data.get("tool_use_id"), None)
        if job is not None:
            task_id, attempt, member = job
            who = Identity(self.manager.company, member)
            if self.store.submit(who, task_id, attempt, "failure", "") == "cancelling":
                self.store.confirm_stopped(who, task_id, attempt)
            self._resume()
        return {}

    # ---- the manager's lines in the run log -----------------------------------------------------

    def _note(self, state: str, **fields) -> None:
        self.store.note(self.manager.company, "manager", state, **fields)

    def _deny(self, code: str) -> dict:
        self._note("working", text=f"refused: {code}")
        return _deny(code)

    def _resume(self) -> None:
        """The last result is back: the manager is deciding again."""
        if not self.running:
            self._note("working", text="reading results")

    def cancel(self, task_id: str) -> str:
        """The manager's or the user's cancel of one task of this request."""
        return self.store.cancel(self.manager, task_id)

    def settle(self) -> None:
        """The sweeper's tick: deadlines and lost workers."""
        self.store.sweep()


def options(store: CompanyStore, gate: CompanyGate, members: dict[str, MemberSetup], *,
            budget_usd: float, model: str | None = None, max_turns: int = 12,
            manager_rules: str = MANAGER_RULES):
    """The manager's session. Only members of the gate's company that are switched on are defined,
    so a switched-off member is not even a name the model can call."""
    from claude_agent_sdk import AgentDefinition, ClaudeAgentOptions, HookMatcher

    company = gate.manager.company
    enabled = {m["id"] for m in store.roster(company)}
    chosen = {name: setup for name, setup in sorted(members.items()) if name in enabled}
    servers = {name: _servers(setup, company, name) for name, setup in chosen.items()}
    # In-process servers cannot ride in an agent definition: they go to the session, each owned
    # by its member, and the gate refuses any other caller.
    lifted: dict[str, dict] = {}
    gate.owners = {}
    for name, mine in servers.items():
        for server, config in mine.items():
            if config.get("type") == "sdk":
                if server in lifted:
                    raise Refused("bad_member_servers")
                lifted[server], gate.owners[server] = config, name
    agents = {
        name: AgentDefinition(description=setup.about,
                              prompt=setup.rules if setup.bare else f"{MEMBER_RULES}\n\n{setup.rules}".strip(),
                              tools=[f"mcp__{s}" for s in servers[name]], model=setup.model,
                              effort=setup.effort, maxTurns=setup.max_turns,
                              mcpServers=[{s: c} for s, c in servers[name].items() if s not in lifted] or None)
        for name, setup in chosen.items()
    }
    roster = "\n".join(f"- {name}: {agents[name].description}" for name in agents)
    matcher = "|".join(AGENT_TOOLS)
    # A member's inline tools are asked for with no one to answer, so they are allowed up front;
    # the manager never has them. Lifted tools are not: only the gate's hook allows them.
    allowed = ["Agent", *sorted({t for a in agents.values() for t in a.tools if t[5:] not in lifted})]
    pre = [HookMatcher(matcher=matcher, hooks=[gate.pre])]
    if lifted:
        pre.append(HookMatcher(matcher="mcp__.*", hooks=[gate.tool_pre]))
    return ClaudeAgentOptions(
        tools=["Agent"], allowed_tools=allowed, agents=agents,
        system_prompt=f"{manager_rules}\n\nMembers:\n{roster}",
        # strict: without it the account's cloud connectors load into the manager's session.
        setting_sources=[], mcp_servers=lifted, strict_mcp_config=True, model=model, max_turns=max_turns,
        max_budget_usd=budget_usd, cwd=SESSION_CWD,
        # auto memory: its folder is under the user's home, and the engine would name it.
        env={"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1",
             "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
             "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": str(store.workers),
             "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1"},
        hooks={"PreToolUse": pre,
               "PostToolUse": [HookMatcher(matcher=matcher, hooks=[gate.post])],
               "PostToolUseFailure": [HookMatcher(matcher=matcher, hooks=[gate.failed])]})


def _servers(setup: MemberSetup, company: str, member: str) -> dict[str, dict[str, Any]]:
    if setup.member_servers is None:
        return {}
    servers = setup.member_servers(company, member)
    if not isinstance(servers, dict) or any(
            not isinstance(name, str) or not SERVER_NAME.fullmatch(name) or not isinstance(config, dict)
            for name, config in servers.items()):
        raise Refused("bad_member_servers")
    return dict(sorted(servers.items()))


def _deny(code: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": code}}


def _request_id(use_id: Any) -> str:
    """The store's request id is the engine's tool_use_id, cleaned to the store's alphabet."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(use_id or ""))[:80] or "missing"


def _usage(response: Any) -> dict | None:
    """The member's own spend, from the Agent tool's `totalTokens`. On this path a member budget is
    counted in tokens: the SDK prices only the whole query."""
    tokens = response.get("totalTokens") if isinstance(response, dict) else None
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 0:
        return None
    return {"calls": 1, "input": 0, "output": 0, "cost": tokens}


def _text(response: Any) -> str | None:
    """Text out of the Agent tool's response: a string, a list of text blocks, or a dict holding
    one of those under `content`. Anything else is None: stored as invalid, never guessed."""
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        return _text(response.get("content"))
    if isinstance(response, list):
        parts = [b.get("text") for b in response if isinstance(b, dict) and b.get("type") == "text"]
        if parts and all(isinstance(p, str) for p in parts):
            return "\n".join(parts)
    return None
