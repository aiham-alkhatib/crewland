"""The company on claude-agent-sdk subagents: the hooks and the options, with no engine and no cost.

The hook inputs below follow the TypedDicts of the installed claude-agent-sdk (PreToolUseHookInput,
PostToolUseHookInput, PostToolUseFailureHookInput). Nothing here starts the engine.
"""
from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from company_sdk import CompanyGate, MemberSetup, options, parse_brief  # noqa: E402
from company_store import LEASE, MAX_PER_REQUEST, CompanyStore, Identity, Refused  # noqa: E402

GOOD = "Goal: draft an ad for the bakery\nDeliverable: one paragraph\nBounds: no prices"


def pre(tool_use_id, prompt=GOOD, member="writer", **extra):
    return {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_use_id": tool_use_id,
            "tool_input": {"description": "d", "prompt": prompt, "subagent_type": member}, **extra}


def post(tool_use_id, response):
    return {"hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": tool_use_id,
            "tool_input": {}, "tool_response": response}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    workers = None
    limits: dict = {}

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="company-sdk-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = Clock()
        limits = dict(self.limits) if self.workers is None else {**self.limits, "workers": self.workers}
        self.store = CompanyStore(self.dir / "c.sqlite", self.dir / "results", clock=self.clock, **limits)
        self.addCleanup(self.store.close)
        s = self.store
        s.add_company("acme")
        s.add_member("acme", "mgr", "manager", budget=10_000)
        s.add_member("acme", "writer", "member", budget=10_000, about="writes ads")
        s.add_member("acme", "reviewer", "member", budget=10_000, about="reviews ads")
        s.add_member("acme", "off", "member", budget=10_000, enabled=False)
        s.add_company("other")
        s.add_member("other", "spy", "member", budget=10_000)
        self.req = s.open_user_request("acme", budget=10_000)
        self.mgr = Identity("acme", "mgr", self.req)
        self.gate = CompanyGate(s, self.mgr)

    def call(self, hook, data):
        return asyncio.run(hook(data, data.get("tool_use_id"), None))

    def decision(self, out):
        return out["hookSpecificOutput"]["permissionDecision"], out["hookSpecificOutput"].get(
            "permissionDecisionReason")

    def tasks(self):
        return self.store.db.execute("SELECT state, error, recipient FROM tasks ORDER BY created").fetchall()


class Brief(unittest.TestCase):
    def test_three_parts_in_any_order(self):
        self.assertEqual(parse_brief("bounds: x\nGOAL: y\nDeliverable: z"),
                         {"bounds": "x", "goal": "y", "deliverable": "z"})

    def test_missing_repeated_or_empty_parts(self):
        for prompt in ("Goal: y\nDeliverable: z", "Goal: a\nGoal: b\nDeliverable: c\nBounds: d",
                       "Goal: \nDeliverable: z\nBounds: x", None, "just do it"):
            self.assertIsNone(parse_brief(prompt), prompt)


class Gate(Base):
    def test_a_good_brief_runs_in_the_foreground_and_is_a_running_task(self):
        verdict, _ = self.decision(out := self.call(self.gate.pre, pre("tu_1")))
        self.assertEqual(verdict, "allow")
        self.assertIs(out["hookSpecificOutput"]["updatedInput"]["run_in_background"], False)
        self.assertEqual(out["hookSpecificOutput"]["updatedInput"]["prompt"], GOOD)
        self.assertEqual([tuple(r) for r in self.tasks()], [("running", None, "writer")])

    def test_the_result_is_a_file_with_its_hash_the_manager_can_collect(self):
        self.call(self.gate.pre, pre("tu_1"))
        self.call(self.gate.post, post("tu_1", [{"type": "text", "text": "Fresh bread from 6."}]))
        task_id, digest = self.store.db.execute("SELECT id, result_hash FROM tasks").fetchone()
        got = self.store.collect(self.mgr, task_id)
        self.assertEqual((got["state"], got["text"]), ("succeeded", "Fresh bread from 6."))
        file = self.dir / "results" / "acme" / "writer" / "results" / f"{task_id}.md"
        self.assertTrue(file.exists())
        self.assertEqual(len(digest), 64)
        with open(file, "a", encoding="utf-8") as f:        # a result changed on disk is refused
            f.write("!")
        with self.assertRaises(Refused) as caught:
            self.store.collect(self.mgr, task_id)
        self.assertEqual(caught.exception.code, "result_changed")

    def test_the_live_response_shape_is_read_and_the_member_pays_its_tokens(self):
        """The dict shape the engine sends, trimmed to its field names."""
        self.call(self.gate.pre, pre("tu_1"))
        live = {"status": "completed", "prompt": GOOD, "agentId": "a1", "agentType": "writer",
                "content": [{"type": "text", "text": "Fresh bread from 6."}], "resolvedModel": "claude-sonnet-5",
                "totalDurationMs": 2013, "totalTokens": 1095, "totalToolUseCount": 0}
        self.call(self.gate.post, post("tu_1", live))
        self.assertEqual([tuple(r) for r in self.tasks()], [("succeeded", None, "writer")])
        spent = self.store.db.execute("SELECT spent FROM members WHERE id='writer'").fetchone()[0]
        self.assertEqual(spent, 1095)
        self.assertEqual(self.store.usage_for("acme", self.req)["cost"], 1095)

    def test_a_member_that_spent_its_tokens_gets_no_new_task(self):
        self.store.add_member("acme", "writer", "member", budget=1000, about="writes ads")
        self.call(self.gate.pre, pre("tu_1"))
        self.call(self.gate.post, post("tu_1", {"content": [{"type": "text", "text": "x"}], "totalTokens": 1095}))
        self.assertEqual(self.decision(self.call(self.gate.pre, pre("tu_2"))), ("deny", "member_budget_spent"))

    def test_an_answer_in_an_unknown_shape_is_invalid_not_guessed(self):
        self.call(self.gate.pre, pre("tu_1"))
        self.call(self.gate.post, post("tu_1", {"status": "something new"}))
        self.assertEqual([tuple(r) for r in self.tasks()], [("failed", "invalid_result", "writer")])

    def test_an_engine_failure_is_a_failed_task(self):
        self.call(self.gate.pre, pre("tu_1"))
        self.call(self.gate.failed, {"hook_event_name": "PostToolUseFailure", "tool_name": "Agent",
                                     "tool_use_id": "tu_1", "tool_input": {}, "error": "boom"})
        self.assertEqual([tuple(r) for r in self.tasks()], [("failed", "member_failed", "writer")])

    def test_a_vague_prompt_is_refused_with_how_to_fix_it_and_leaves_no_task(self):
        verdict, reason = self.decision(self.call(self.gate.pre, pre("tu_1", prompt="write an ad")))
        self.assertEqual(verdict, "deny")
        self.assertTrue(reason.startswith("incomplete_brief"))
        self.assertIn("Goal:", reason)
        self.assertEqual(self.tasks(), [])

    def test_a_member_cannot_delegate(self):
        verdict, reason = self.decision(self.call(self.gate.pre, pre("tu_1", agent_id="a1", agent_type="writer")))
        self.assertEqual((verdict, reason), ("deny", "members_do_not_delegate"))
        self.assertEqual(self.tasks(), [])

    def test_other_company_switched_off_and_made_up_members_look_the_same(self):
        for i, member in enumerate(("spy", "off", "general-purpose", None)):
            self.assertEqual(self.decision(self.call(self.gate.pre, pre(f"tu_{i}", member=member))),
                             ("deny", "recipient_unavailable"), member)

    def test_one_worker_per_member_the_second_call_fails_and_does_not_wait(self):
        self.call(self.gate.pre, pre("tu_1"))
        self.assertEqual(self.decision(self.call(self.gate.pre, pre("tu_2"))), ("deny", "member_busy"))
        self.assertEqual([tuple(r) for r in self.tasks()],
                         [("running", None, "writer"), ("failed", "member_busy", "writer")])

    def test_two_members_run_together(self):
        self.assertEqual(self.decision(self.call(self.gate.pre, pre("tu_1")))[0], "allow")
        self.assertEqual(self.decision(self.call(self.gate.pre, pre("tu_2", member="reviewer")))[0], "allow")

    def test_the_company_worker_cap_holds(self):
        self.store.add_member("acme", "third", "member", budget=10_000)
        self.call(self.gate.pre, pre("tu_1"))
        self.call(self.gate.pre, pre("tu_2", member="reviewer"))
        self.assertEqual(self.decision(self.call(self.gate.pre, pre("tu_3", member="third"))),
                         ("deny", "member_busy"))

    def test_the_effort_cap_counts_the_whole_request(self):
        gate = CompanyGate(self.store, self.mgr, allowed=1)
        self.assertEqual(self.decision(self.call(gate.pre, pre("tu_1")))[0], "allow")
        self.assertEqual(self.decision(self.call(gate.pre, pre("tu_2", member="reviewer"))),
                         ("deny", "effort_exceeded"))

    def test_the_request_cap_of_the_contract_holds(self):
        for i in range(MAX_PER_REQUEST):
            self.call(self.gate.pre, pre(f"tu_{i}"))
            self.call(self.gate.post, post(f"tu_{i}", "ok"))
        self.assertEqual(self.decision(self.call(self.gate.pre, pre("tu_last"))), ("deny", "effort_exceeded"))

    def test_other_tools_are_not_touched(self):
        for tool in ("Read", "mcp__x__y"):
            self.assertEqual(self.call(self.gate.pre, {"tool_name": tool, "tool_input": {}, "tool_use_id": "x"}), {})

    def test_a_result_for_a_call_the_gate_did_not_start_changes_nothing(self):
        self.assertEqual(self.call(self.gate.post, post("never", "text")), {})
        self.assertEqual(self.tasks(), [])

    def test_a_cancel_while_running_ends_cancelled_when_the_run_returns(self):
        self.call(self.gate.pre, pre("tu_1"))
        task_id = self.store.db.execute("SELECT id FROM tasks").fetchone()[0]
        self.assertEqual(self.gate.cancel(task_id), "cancelling")
        self.call(self.gate.post, post("tu_1", "late"))
        self.assertEqual(self.store.state(task_id), "cancelled")


class Lease(Base):
    """Nothing beats while a subagent thinks: on this path only the deadline may end a member."""
    limits = {"deadline": 900}

    def task(self):
        return self.store.db.execute("SELECT id FROM tasks").fetchone()[0]

    def test_the_gate_lease_is_the_store_deadline(self):
        self.assertEqual(self.store.lease, LEASE)          # the store keeps the service default
        self.assertEqual(self.gate.lease, 900)

    def test_a_member_working_longer_than_the_default_lease_is_not_swept(self):
        self.call(self.gate.pre, pre("tu_1"))
        for _ in range(6):                                  # 720 s, six default leases, no heartbeat
            self.clock.now += LEASE
            self.gate.settle()
            self.assertEqual(self.store.state(self.task()), "running")
        self.call(self.gate.post, post("tu_1", "done at last"))
        self.assertEqual([tuple(r) for r in self.tasks()], [("succeeded", None, "writer")])

    def test_only_the_deadline_ends_a_member(self):
        self.call(self.gate.pre, pre("tu_1"))
        self.clock.now += 900
        self.gate.settle()
        self.assertEqual(self.store.state(self.task()), "cancelling")
        self.call(self.gate.post, post("tu_1", "late"))
        self.assertEqual([tuple(r) for r in self.tasks()], [("failed", "deadline_exceeded", "writer")])

    def test_a_shorter_gate_lease_is_honoured(self):
        gate = CompanyGate(self.store, self.mgr, lease=30)
        self.call(gate.pre, pre("tu_1"))
        self.clock.now += 31
        gate.settle()
        self.assertEqual([tuple(r) for r in self.tasks()], [("failed", "worker_lost", "writer")])

    def test_a_gate_lease_is_at_least_one_second(self):
        for bad in (0, 0.5, -5):
            with self.assertRaises(ValueError):
                CompanyGate(self.store, self.mgr, lease=bad)


class RaisedWorkers(Base):
    workers = 3

    def test_a_raised_worker_count_runs_more_members_and_reaches_the_engine(self):
        self.store.add_member("acme", "third", "member", budget=10_000)
        for i, member in enumerate(("writer", "reviewer", "third")):
            self.assertEqual(self.decision(self.call(self.gate.pre, pre(f"tu_{i}", member=member)))[0], "allow")
        made = options(self.store, self.gate, {"writer": MemberSetup("w")}, budget_usd=1)
        self.assertEqual(made.env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "3")


class Options(Base):
    def test_the_session_is_the_manager_with_members_as_subagents_and_the_limits_set(self):
        members = {"writer": MemberSetup("writes ads"), "reviewer": MemberSetup("reviews ads"),
                   "off": MemberSetup("switched off"), "spy": MemberSetup("not in this company")}
        made = options(self.store, self.gate, members, budget_usd=0.5)
        self.assertEqual(sorted(made.agents), ["reviewer", "writer"])
        # The engine shows its folder to the models: the drive's top, and no memory folder under home.
        self.assertEqual(made.cwd, str(Path(made.cwd).anchor))
        self.assertEqual(made.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")
        self.assertEqual(made.agents["writer"].tools, [])          # no tool at all by default
        self.assertIsNone(made.agents["writer"].mcpServers)
        self.assertEqual((made.tools, made.allowed_tools), (["Agent"], ["Agent"]))
        self.assertEqual(made.mcp_servers, {})
        self.assertEqual(made.setting_sources, [])
        self.assertIs(made.strict_mcp_config, True)       # else the account's connectors load
        self.assertEqual(made.max_budget_usd, 0.5)
        self.assertEqual(made.env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"], "1")
        self.assertEqual(made.env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], "2")
        self.assertEqual(made.env["CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS"], "1")
        self.assertIn("- reviewer: reviews ads\n- writer: writes ads", made.system_prompt)
        for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
            self.assertEqual([m.matcher for m in made.hooks[event]], ["Agent|Task"])

    def test_the_manager_prompt_does_not_change_between_calls(self):
        """It is the cached prefix: same members, same text, byte for byte (no clock, fixed order)."""
        members = {"writer": MemberSetup("writes ads"), "reviewer": MemberSetup("reviews ads")}
        a = options(self.store, self.gate, members, budget_usd=1).system_prompt
        b = options(self.store, self.gate, dict(reversed(list(members.items()))), budget_usd=1).system_prompt
        self.assertEqual(a, b)


class MemberServers(Base):
    """The one extension point for a member's tools."""

    def test_servers_are_inline_in_their_member_only(self):
        asked = []

        def servers(company, member):
            asked.append((company, member))
            return {f"work_{member}": {"type": "stdio", "command": "tool-server", "args": [member]}}
        members = {"writer": MemberSetup("writes ads", member_servers=servers),
                   "reviewer": MemberSetup("reviews ads"),
                   "off": MemberSetup("switched off", member_servers=servers)}
        made = options(self.store, self.gate, members, budget_usd=0.5)
        self.assertEqual(asked, [("acme", "writer")])        # never for a switched-off member
        self.assertEqual(made.agents["writer"].tools, ["mcp__work_writer"])
        self.assertEqual(made.agents["writer"].mcpServers,
                         [{"work_writer": {"type": "stdio", "command": "tool-server", "args": ["writer"]}}])
        self.assertEqual(made.agents["reviewer"].tools, [])
        self.assertEqual(made.mcp_servers, {})                # the manager never has them
        self.assertEqual(made.tools, ["Agent"])
        self.assertEqual(made.allowed_tools, ["Agent", "mcp__work_writer"])

    def test_a_bad_server_name_or_shape_is_refused(self):
        for bad in ({"a__b": {}}, {"": {}}, {"ok": "not a dict"}, ["ok"]):
            setup = MemberSetup("writes ads", member_servers=lambda c, m, bad=bad: bad)
            with self.assertRaises(Refused) as caught:
                options(self.store, self.gate, {"writer": setup}, budget_usd=0.5)
            self.assertEqual(caught.exception.code, "bad_member_servers", bad)


if __name__ == "__main__":
    unittest.main()
