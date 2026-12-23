"""One real company run on claude-agent-sdk, recorded as a run log.

The job: a small software team builds a tiny feature in an empty work folder. A Python function that
turns a duration in seconds into a short string ("42s", "3m 07s", "1h 05m"), its unit tests and a
short README section, then a one-page card with its icon. The manager plans, delegates to nine
members in two departments (Build: researcher, coder, docs, reviewer, tester, packer; Design:
illustrator, designer, critic: the roles of company_tools.ROLES), collects and answers.

    python run_example.py --dry-run
    python run_example.py --max-budget-usd 1.00 [--model claude-haiku-5-5] [--yes]

--dry-run takes the same path (ledger, gate, session options, member tools, run log) with FakeEngine
in place of the Claude Code CLI: no network, no cost. The member tools really run, so the work
folder gets real files and the tests really run.

A live run needs --max-budget-usd (no default), prints what it will do and waits for "yes" on stdin;
--yes skips that question. Hard bounds: the SDK's max_budget_usd over the whole query (subagents
included), the manager's turns, each member's turns, a deadline per task, the company's worker cap
and a wall-clock limit for the whole run.

Credentials: the SDK starts its bundled CLI with this process's environment, so the CLI picks its
credential the way it always does. `credentials()` names the variables that are SET (never a value);
the CLI's own start message reports the source it really used (`apiKeySource`), printed at the start.

Everything is written under <out>/<run>/: the ledger (company.sqlite), the run log
(devteam/run.jsonl), the members' results and the work folder (devteam/work/<request>/).
"""
from __future__ import annotations

import argparse
import asyncio
import math
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from company_log import open_run_log, read_log  # noqa: E402
from company_sdk import CompanyGate, MemberSetup, options  # noqa: E402
from company_service import Sweeper  # noqa: E402
from company_store import CompanyStore, Identity  # noqa: E402
from company_tools import ROLES, MemberTools, able  # noqa: E402

COMPANY = "devteam"
MANAGER = "lead"
#: The cheapest model in the model catalog of the CLI bundled with claude-agent-sdk 0.2.174 (what the
#: "haiku" alias resolves to there). Pass --model for another id; the account must offer it.
DEFAULT_MODEL = "claude-haiku-5-5"
# Ledger budgets. On the SDK path a member is charged the tokens its subagent reports, so these are
# token counts, a second fence behind the real one: max_budget_usd.
MEMBER_TOKENS = 2_000_000
REQUEST_TOKENS = 10_000_000
#: Hand-offs under the one request. The job needs nine; the rest leaves room for a retry after a
#: busy member and a fix after the critic. The store's default (10) left the packer out.
PER_REQUEST = 14

JOB = ("Build a tiny Python feature in the work folder, which starts empty. "
       "A function short_duration(seconds) in duration.py that turns a whole number of seconds into a "
       "short human string: '42s' under a minute, '3m 07s' under an hour, '1h 05m' from an hour on "
       "(hours keep counting, no days). Unit tests in test_duration.py that pass. A short README.md "
       "section on how to use it. Then a one-page card that shows the feature: card.html with icon.svg. "
       "Use your members. Build department: researcher fixes the exact format and edge cases, "
       "coder writes the code and tests and runs them, tester runs the tests again, reviewer reads "
       "the code, docs writes the README section. Design department: illustrator draws icon.svg, "
       "designer makes card.html, critic reviews the card and the icon. Last, packer checks the "
       "folder and writes MANIFEST.txt. "
       "Answer with what was built, the files, and the final test result.")

UNITTEST = ["python", "-m", "unittest", "discover", "-v"]

#: member -> (about, rules). The member id is also its role in company_tools.ROLES.
TEAM = {
    "researcher": ("fixes the exact behaviour: formats, edge cases, examples",
                   "Decide the specification from the brief. Return a short spec: the format for each "
                   "range, how zero, negative and non-integer input are handled, and 6 to 10 example "
                   "input/output pairs."),
    "coder": ("writes the code and its unit tests and runs them",
              "Write files with write_file. Run the tests with run_command, argv "
              f"{UNITTEST}. Fix until they pass. Return the file names and the last line of the "
              "test output."),
    "docs": ("writes the README section",
             "Read the code with read_file, then write README.md with write_file: what the function "
             "does, one usage example, the output format. Return the section."),
    "reviewer": ("reads the code and tests and reports defects",
                 "Read the files with read_file. Return at most 5 concrete findings, each with its "
                 "file and line, or 'no findings'."),
    "tester": ("runs the tests and reports what fails",
               f"Run the tests with run_command, argv {UNITTEST}. You cannot write files. Return the "
               "number of tests, how many passed, and each failure quoted short."),
    "packer": ("checks the folder is complete and writes MANIFEST.txt",
               "List the folder with list_dir. Check that duration.py, test_duration.py, README.md, "
               "card.html and icon.svg exist. Write MANIFEST.txt with one line per file on its purpose. "
               "Return the manifest."),
    # the Design department
    "illustrator": ("Design department: draws the card's icon as SVG",
                    "Write icon.svg with write_file: a 64x64 SVG icon of a clock or a stopwatch, "
                    "viewBox 0 0 64 64, two or three flat colours, no text, no script, no outside "
                    "link. Return the file name and what the icon shows."),
    "designer": ("Design department: makes the one-page card that shows the feature",
                 "Read README.md and duration.py with read_file. Write card.html with write_file: one "
                 "page, its CSS in one style element, no script, no outside link or font. It shows "
                 "icon.svg as an img, the function's name, one sentence on what it does, and a table "
                 "of 4 example inputs and outputs taken from the code. Return the file name and the "
                 "examples you used."),
    "critic": ("Design department: reviews the card and the icon",
               "Read card.html and icon.svg with read_file. Return at most 5 concrete findings on "
               "readability, contrast, alt text and whether the examples match duration.py, or "
               "'no findings'."),
}

# The CLI's credential order, first match wins. Third-party cloud switches come first.
_CLOUD = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
_KEYS = (
    ("ANTHROPIC_AUTH_TOKEN", "the CLI sends it as a bearer token to the API"),
    ("ANTHROPIC_API_KEY", "the CLI uses this API key: the run is billed to its API account, per token"),
    ("CLAUDE_CODE_OAUTH_TOKEN", "the CLI uses this subscription token: the run counts against that plan"),
)


def credentials(env: dict | os._Environ = os.environ) -> str:
    """Which credential the CLI will use, from which variables are SET. Never reads or shows a value,
    and never opens a token file."""
    cloud = [name for name in _CLOUD if env.get(name)]
    keys = [(name, what) for name, what in _KEYS if env.get(name)]
    if cloud:
        line = f"{cloud[0]} is set: the CLI uses that cloud provider's account"
    elif keys:
        line = f"{keys[0][0]} is set: {keys[0][1]}"
    else:
        return ("no key variable is set (ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, CLAUDE_CODE_OAUTH_TOKEN): "
                "the CLI uses its own login (a claude.ai subscription or a /login key); this script does "
                "not check that a login exists")
    others = [name for name in cloud[1:]] + [name for name, _ in keys[0 if cloud else 1:]]
    return line + (f" (also set: {', '.join(others)})" if others else "")


# ---- the fake engine ---------------------------------------------------------------------------

DURATION_PY = """def short_duration(seconds):
    # Seconds -> '42s', '3m 07s' or '1h 05m'. Hours keep counting; there are no days.
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise TypeError("seconds must be an int")
    if seconds < 0:
        raise ValueError("seconds must not be negative")
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"
"""

TEST_PY = """import unittest

from duration import short_duration


class ShortDuration(unittest.TestCase):
    def test_examples(self):
        for seconds, text in ((0, "0s"), (42, "42s"), (60, "1m 00s"), (187, "3m 07s"),
                              (3599, "59m 59s"), (3600, "1h 00m"), (3900, "1h 05m"), (90061, "25h 01m")):
            self.assertEqual(short_duration(seconds), text, seconds)

    def test_bad_input(self):
        self.assertRaises(ValueError, short_duration, -1)
        for bad in (1.5, "60", True, None):
            self.assertRaises(TypeError, short_duration, bad)


if __name__ == "__main__":
    unittest.main()
"""

README_MD = """## short_duration

    from duration import short_duration
    short_duration(3900)   # '1h 05m'

| seconds        | output   |
|----------------|----------|
| under 60       | `42s`    |
| under 3600     | `3m 07s` |
| 3600 and more  | `1h 05m` |

Negative input raises ValueError; anything but an int raises TypeError.
"""

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <circle cx="32" cy="34" r="24" fill="#2b3f52"/>
  <circle cx="32" cy="34" r="19" fill="#dff2f4"/>
  <path d="M32 34 V20 M32 34 L42 40" stroke="#a05062" stroke-width="4" stroke-linecap="round"/>
  <rect x="27" y="4" width="10" height="6" rx="2" fill="#2b3f52"/>
</svg>
"""

CARD_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>short_duration</title>
<style>
  body { margin: 0; display: grid; place-items: center; min-height: 100vh; background: #e9f6f6; font: 16px/1.5 system-ui, sans-serif; color: #2b3f52; }
  main { background: #fff; border-radius: 12px; padding: 28px 32px; box-shadow: 0 2px 12px #2b3f5222; }
  h1 { margin: 0 0 4px; font-size: 22px; } td, th { padding: 4px 14px; text-align: left; }
</style></head>
<body><main>
  <img src="icon.svg" alt="A stopwatch" width="64" height="64">
  <h1>short_duration</h1>
  <p>Turns a number of seconds into a short string a person reads at a glance.</p>
  <table><tr><th>seconds</th><th>output</th></tr>
    <tr><td>42</td><td>42s</td></tr><tr><td>187</td><td>3m 07s</td></tr>
    <tr><td>3900</td><td>1h 05m</td></tr><tr><td>90061</td><td>25h 01m</td></tr></table>
</main></body></html>
"""

MANIFEST_TXT = """duration.py       the short_duration function
test_duration.py  its unit tests
README.md         how to use it
icon.svg          the card's icon
card.html         a one-page card that shows the feature
"""

#: The fake manager's plan: (member, brief, the member's tool calls).
SCRIPT = (
    ("researcher", "Goal: fix the exact format of short_duration and its edge cases\n"
                   "Deliverable: a short spec with 6 to 10 examples\nBounds: no code",
     [("list_dir", {})]),
    ("coder", "Goal: write duration.py and test_duration.py to the spec\n"
              "Deliverable: file names and the last line of the test run\nBounds: only those two files",
     [("write_file", {"path": "duration.py", "content": DURATION_PY}),
      ("write_file", {"path": "test_duration.py", "content": TEST_PY}),
      ("run_command", {"argv": UNITTEST})]),
    ("tester", "Goal: run the unit tests again\nDeliverable: counts and failures\nBounds: change nothing",
     [("run_command", {"argv": UNITTEST})]),
    ("reviewer", "Goal: review duration.py and its tests\nDeliverable: at most 5 findings\n"
                 "Bounds: read only",
     [("read_file", {"path": "duration.py"}), ("read_file", {"path": "test_duration.py"})]),
    ("docs", "Goal: write the README section\nDeliverable: the section\nBounds: README.md only",
     [("read_file", {"path": "duration.py"}), ("write_file", {"path": "README.md", "content": README_MD})]),
    ("illustrator", "Goal: draw icon.svg for the card\nDeliverable: the file name and what it shows\n"
                    "Bounds: icon.svg only",
     [("write_file", {"path": "icon.svg", "content": ICON_SVG})]),
    ("designer", "Goal: make card.html, a one-page card for short_duration\n"
                 "Deliverable: the file name and the examples used\nBounds: card.html only",
     [("read_file", {"path": "README.md"}), ("read_file", {"path": "duration.py"}),
      ("write_file", {"path": "card.html", "content": CARD_HTML})]),
    ("critic", "Goal: review card.html and icon.svg\nDeliverable: at most 5 findings\nBounds: read only",
     [("read_file", {"path": "card.html"}), ("read_file", {"path": "icon.svg"})]),
    ("packer", "Goal: check the folder and write MANIFEST.txt\nDeliverable: the manifest\n"
               "Bounds: MANIFEST.txt only",
     [("list_dir", {}), ("write_file", {"path": "MANIFEST.txt", "content": MANIFEST_TXT})]),
)


class FakeEngine:
    """Stands in for the Claude Code CLI. It plays SCRIPT through the session's own hooks: each brief
    goes through the gate's PreToolUse hook, each member tool call through the tool hook and then the
    member's real handler (the one its in-process server wraps), each result through PostToolUse.
    A call the hooks do not allow is not made. Costs nothing and opens no connection."""

    def __init__(self, tools: MemberTools, company: str):
        self.tools, self.company = tools, company
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, *, prompt: str, options: Any):
        from claude_agent_sdk import ResultMessage, SystemMessage

        started = time.monotonic()
        yield SystemMessage(subtype="init", data={"apiKeySource": "none (dry run)", "model": options.model,
                                                  "session_id": "dry-run"})
        lines = []
        for n, (member, brief, actions) in enumerate(SCRIPT, start=1):
            use_id = f"toolu_dry_{n:02d}"
            agent_call = {"description": f"{member} step", "prompt": brief, "subagent_type": member}
            verdict, _ = await _hooks(options, "PreToolUse", {
                "hook_event_name": "PreToolUse", "session_id": "dry-run", "tool_name": "Agent",
                "tool_use_id": use_id, "tool_input": agent_call})
            if verdict != "allow":
                lines.append(f"{member}: not started")
                continue
            handlers = {t.name: t.handler for t in self.tools.sdk_tools(self.company, member)}
            done = []
            for i, (tool, args) in enumerate(actions):
                name = f"mcp__work-{member}__{tool}"
                verdict, reason = await _hooks(options, "PreToolUse", {
                    "hook_event_name": "PreToolUse", "session_id": "dry-run", "tool_name": name,
                    "tool_use_id": f"{use_id}_{i}", "tool_input": args, "agent_id": f"dry-{member}",
                    "agent_type": member})
                if verdict != "allow" and name not in options.allowed_tools:
                    done.append(f"{tool} refused ({reason})")
                    continue
                self.calls.append((member, tool))
                out = await handlers[tool](args)
                done.append(f"{tool} {_short(out['content'][0]['text'])}")
            text = f"{member} finished: " + "; ".join(done)
            lines.append(text)
            await _hooks(options, "PostToolUse", {
                "hook_event_name": "PostToolUse", "session_id": "dry-run", "tool_name": "Agent",
                "tool_use_id": use_id, "tool_input": agent_call,
                "tool_response": {"status": "completed", "agentType": member, "resolvedModel": "dry-run",
                                  "content": [{"type": "text", "text": text}],
                                  "totalTokens": 1000 + len(text) // 4}})
        answer = "Built short_duration with tests, a README section and a manifest.\n" + "\n".join(lines)
        yield ResultMessage(subtype="success", duration_ms=int((time.monotonic() - started) * 1000),
                            duration_api_ms=0, is_error=False, num_turns=len(SCRIPT) + 1,
                            session_id="dry-run", total_cost_usd=0.0, result=answer)


async def _hooks(opts: Any, event: str, data: dict) -> tuple[str | None, str | None]:
    """Every hook of `event` whose matcher fits the tool, as the CLI runs them: a deny wins."""
    decisions = []
    for matcher in opts.hooks.get(event, []):
        if matcher.matcher is not None and not re.fullmatch(matcher.matcher, data["tool_name"]):
            continue
        for hook in matcher.hooks:
            out = await hook(data, data["tool_use_id"], None)
            spec = (out or {}).get("hookSpecificOutput") or {}
            if spec.get("permissionDecision"):
                decisions.append((spec["permissionDecision"], spec.get("permissionDecisionReason")))
    for verdict, reason in decisions:
        if verdict == "deny":
            return verdict, reason
    return (decisions[0] if decisions else (None, None))


def _short(text: str) -> str:
    """A tool's answer in a few words: how a command ended and its last line, else the first line."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    if len(lines) > 1 and lines[0].startswith(("exit", "timeout", "stopped")):
        return f"{lines[0]}, {lines[-1]}"
    return lines[0]


# ---- the run -----------------------------------------------------------------------------------

def _positive(kind: Callable[[str], float]):
    def parse(text: str):
        value = kind(text)
        if not math.isfinite(value) or value <= 0:
            raise argparse.ArgumentTypeError("must be a positive number")
        return value
    return parse


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="One company run on claude-agent-sdk, recorded as a run log.")
    p.add_argument("--max-budget-usd", type=_positive(float), default=None,
                   help="hard spend cap for the whole query, subagents included (required for a live run)")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"model of the manager and every member "
                                                          f"(default {DEFAULT_MODEL})")
    p.add_argument("--workers", type=_positive(int), default=2, help="members at once (default 2)")
    p.add_argument("--deadline", type=_positive(float), default=600.0,
                   help="seconds per task from acceptance; the only thing that ends a member (default 600)")
    p.add_argument("--max-turns", type=_positive(int), default=20, help="manager turns (default 20)")
    p.add_argument("--member-turns", type=_positive(int), default=12, help="turns per member (default 12)")
    p.add_argument("--run-timeout", type=_positive(float), default=1800.0,
                   help="wall-clock seconds for the whole run (default 1800)")
    p.add_argument("--out", type=Path, default=ROOT / "results", help="folder for runs (default ./results)")
    p.add_argument("--dry-run", action="store_true", help="fake engine: no network, no cost")
    p.add_argument("--yes", action="store_true", help="skip the confirmation (only after approving the cost)")
    return p.parse_args(argv)


def summary(args: argparse.Namespace, run_dir: Path, env) -> str:
    return (f"Live run: model {args.model} for the manager ({MANAGER}) and its {len(TEAM)} members "
            f"({', '.join(TEAM)}); spend capped at ${args.max_budget_usd:.2f} for the whole query, "
            f"subagents included (the SDK stops at the cap; one call may overshoot it slightly); at most "
            f"{args.max_turns} manager turns and {args.member_turns} turns per member, {args.workers} "
            f"members at once, {args.deadline:g} s per task and {args.run_timeout:g} s for the whole run. "
            f"Work folder: {run_dir / COMPANY / 'work'}{os.sep}<request>, empty at the start. On this "
            f"machine it starts the Claude Code CLI bundled with claude-agent-sdk as a child process, "
            f"and the coder and tester run Python that the coder wrote (unit tests, scripts) as your "
            f"Windows user: not a sandbox, no network block. Credentials: {credentials(env)}.")


def main(argv: list[str] | None = None, stdin=None, stdout=None, query=None, env=None) -> int:
    """`query`: the engine for a live run, claude_agent_sdk.query when None. Tests pass a fake."""
    args = parse_args(argv)
    out = stdout or sys.stdout
    env = os.environ if env is None else env

    def say(text: str = "") -> None:
        print(text, file=out, flush=True)

    if not args.dry_run and args.max_budget_usd is None:
        say("refused: a live run needs --max-budget-usd (there is no default). Nothing was started.")
        return 2
    run_dir = args.out.resolve() / f"{'dry' if args.dry_run else 'live'}-{uuid.uuid4().hex[:8]}"
    if args.dry_run:
        say("Dry run: fake engine, no network, no cost. A live run would use: " + credentials(env) + ".")
    else:
        say(summary(args, run_dir, env))
        if not args.yes:
            say(f"Type yes to start and spend up to ${args.max_budget_usd:.2f}: ")
            answer = (stdin or sys.stdin).readline()
            if answer.strip() != "yes":
                say("not confirmed: nothing was started, nothing was spent.")
                return 1
        if query is None:
            from claude_agent_sdk import query
    # A dry run never reaches a live engine, even one passed in.
    got = asyncio.run(run(args, run_dir, None if args.dry_run else query, say))
    cost = got.get("cost")
    say()
    say(f"outcome: {got['outcome']}")
    say("cost reported by the SDK: " + ("none reported" if cost is None else f"${cost:.4f}"))
    say(f"events: {got['events']}")
    say(f"log: {got['log']}")
    say(f"work folder: {got['work']}")
    if got.get("answer"):
        say("answer: " + got["answer"][:600])
    return 0 if got["outcome"] == "answered" else 3


async def run(args: argparse.Namespace, run_dir: Path, query, say: Callable[[str], None]) -> dict:
    """One run. `query` None: the fake engine (dry run)."""
    run_dir.mkdir(parents=True)
    store = CompanyStore(run_dir / "company.sqlite", run_dir, workers=args.workers, deadline=args.deadline,
                         per_request=PER_REQUEST)
    store.add_company(COMPANY)
    store.add_member(COMPANY, MANAGER, "manager", budget=REQUEST_TOKENS)
    for name, (about, _) in TEAM.items():
        store.add_member(COMPANY, name, "member", budget=MEMBER_TOKENS, about=about)
    log = open_run_log(store, COMPANY)
    request = store.open_user_request(COMPANY, budget=REQUEST_TOKENS)
    store.note(COMPANY, "user", "waiting", kind="request", from_="user", to="manager", text=JOB)
    gate = CompanyGate(store, Identity(COMPANY, MANAGER, request), allowed=PER_REQUEST)  # lease = the deadline
    tools = MemberTools(store, {name: name for name in TEAM})
    work = run_dir / COMPANY / "work" / request
    work.mkdir(parents=True)
    # The manager's roster says what each member's tools allow, so it never asks for work they can't do.
    members = {name: MemberSetup(f"{about} ({able(ROLES[name])})", rules=rules, model=args.model,
                                 max_turns=args.member_turns,
                                 member_servers=tools.servers) for name, (about, rules) in TEAM.items()}
    opts = options(store, gate, members, budget_usd=args.max_budget_usd or 0.0,
                   model=args.model, max_turns=args.max_turns)
    engine = FakeEngine(tools, COMPANY) if query is None else query
    seen: dict[str, Any] = {}
    sweeper = Sweeper(store, every=5.0)
    sweeper.start()
    try:
        await asyncio.wait_for(_consume(engine(prompt=JOB, options=opts), seen, say), args.run_timeout)
        outcome = _outcome(seen)
    except asyncio.TimeoutError:
        outcome = "run_timeout"
    except Exception as error:      # noqa: BLE001 -- the run ends, the record stays readable
        outcome = f"engine_error: {type(error).__name__}"
    finally:
        sweeper.stop()
    store.sweep()
    store.recover()                 # anything still open when the run ends is interrupted, never left running
    if outcome == "answered":
        store.note(COMPANY, "manager", "done", kind="handoff", from_="manager", to="user", text=seen["result"])
    else:
        store.note(COMPANY, "manager", "failed", text=outcome)
    log.close()
    store.close()
    return {"outcome": outcome, "cost": seen.get("cost"), "events": len(read_log(log.path).events),
            "log": log.path, "work": work, "answer": seen.get("result")}


async def _consume(messages, seen: dict, say: Callable[[str], None]) -> None:
    from claude_agent_sdk import ResultMessage, SystemMessage

    try:
        async for message in messages:
            if isinstance(message, SystemMessage) and message.subtype == "init":
                data = message.data or {}
                say(f"engine started: model {data.get('model')}, credential source reported by the CLI: "
                    f"{data.get('apiKeySource')}")
            elif isinstance(message, ResultMessage):
                seen.update(result=message.result, cost=message.total_cost_usd, subtype=message.subtype,
                            is_error=message.is_error, turns=message.num_turns)
    finally:
        close = getattr(messages, "aclose", None)
        if close is not None:
            await close()           # ends the CLI process on a timeout or an error


def _outcome(seen: dict) -> str:
    if "subtype" not in seen:
        return "no_result"
    if seen["subtype"] == "success" and not seen["is_error"] and seen.get("result"):
        return "answered"
    return seen["subtype"] if seen["subtype"] != "success" else "error"


if __name__ == "__main__":
    sys.exit(main())
