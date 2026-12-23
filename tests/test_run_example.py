"""The live runner: its dry run end to end, and the live path's refusals. No engine, no network, no cost.

A live path that gets past its checks is driven by a fake `query` here, so no CLI ever starts.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_example  # noqa: E402
from company_log import read_log  # noqa: E402

KEY = "made-up-key-ABCDEFGH-12345678"


class FakeQuery:
    """Records each call; a live run that reaches it gets one short successful result."""

    def __init__(self):
        self.calls = []

    def __call__(self, *, prompt, options):
        self.calls.append((prompt, options))
        return self._messages()

    async def _messages(self):
        from claude_agent_sdk import ResultMessage, SystemMessage
        yield SystemMessage(subtype="init", data={"model": "fake", "apiKeySource": "none"})
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                            session_id="s", total_cost_usd=0.0123, result="done")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="company-run-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.query = FakeQuery()

    def main(self, *argv, stdin="", env=None):
        out = io.StringIO()
        code = run_example.main([*argv, "--out", str(self.dir)], stdin=io.StringIO(stdin), stdout=out,
                                query=self.query, env={} if env is None else env)
        return code, out.getvalue()

    def runs(self):
        return sorted(p.name for p in self.dir.iterdir())

    @staticmethod
    def printed(text, label):
        return Path(next(line for line in text.splitlines() if line.startswith(label))[len(label):].strip())


class DryRun(Base):
    def test_the_whole_path_runs_and_its_log_is_valid(self):
        code, text = self.main("--dry-run")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.query.calls, [])                 # the live engine is never touched
        self.assertIn("outcome: answered", text)
        self.assertIn("cost reported by the SDK: $0.0000", text)
        log_path, work = self.printed(text, "log:"), self.printed(text, "work folder:")
        self.assertTrue(log_path.is_relative_to(self.dir) and work.is_relative_to(self.dir))

        log = read_log(log_path)                               # every line checked
        self.assertFalse(log.truncated)
        self.assertEqual(log.header["company"], "devteam")
        self.assertEqual(log.header["members"], sorted(run_example.TEAM))
        self.assertIn(f"events: {len(log.events)}", text)
        events = log.events
        self.assertEqual((events[0]["agent"], events[0]["state"]), ("coder", "idle"))
        request = [e for e in events if e["kind"] == "request"]
        self.assertEqual([(e["from"], e["to"]) for e in request], [("user", "manager")])
        handoffs = [(e["from"], e["to"], e["state"]) for e in events if e["kind"] == "handoff"]
        for member in run_example.TEAM:
            self.assertIn(("manager", member, "queued"), handoffs)
            self.assertIn((member, "manager", "done"), handoffs)
        self.assertEqual(handoffs[-1], ("manager", "user", "done"))
        self.assertEqual(events[-1]["kind"], "handoff")
        # Each result is a file under the log's folder, with the hash of its bytes.
        outputs = [e["output"] for e in events if e["output"]]
        self.assertEqual(len(outputs), len(run_example.TEAM))
        for output in outputs:
            with open(log_path.parent / output["path"], "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), output["sha256"])
        # The member tools really ran: real files, real tests.
        self.assertEqual(sorted(p.name for p in work.iterdir() if not p.name.startswith(".")),
                         ["MANIFEST.txt", "README.md", "card.html", "duration.py", "icon.svg", "test_duration.py"])
        runs = [e["text"] for e in events if e["text"].startswith("run_command")]
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(": exit 0" in t for t in runs), runs)
        db = sqlite3.connect(log_path.parent.parent / "company.sqlite")
        try:
            states = db.execute("SELECT recipient, state FROM tasks ORDER BY created").fetchall()
        finally:
            db.close()
        self.assertEqual(states, [(m, "succeeded") for m, *_ in run_example.SCRIPT])

    def test_the_hand_off_cap_leaves_room_past_the_team(self):
        # A live run with the store's default cap of 10 refused the packer, the ninth member, after
        # one retry and one fix. The job's own cap must cover the team and leave that room.
        self.assertGreaterEqual(run_example.PER_REQUEST, len(run_example.TEAM) + 3)
        # Both counters take it: the store's per request, and the SDK gate's own (a run with only
        # the store's raised still stopped at 10, as effort_exceeded).
        source = (ROOT / "run_example.py").read_text(encoding="utf-8")
        self.assertIn("per_request=PER_REQUEST", source)
        self.assertIn("allowed=PER_REQUEST", source)
        self.assertIn(f"its {len(run_example.TEAM)} members",
                      run_example.summary(run_example.parse_args(["--max-budget-usd", "1"]), ROOT, {}))

    def test_a_dry_run_needs_no_budget_and_no_confirmation(self):
        code, text = self.main("--dry-run", stdin="")
        self.assertEqual(code, 0, text)
        self.assertNotIn("Type yes", text)


class LivePath(Base):
    def test_no_budget_flag_no_run(self):
        code, text = self.main("--yes")
        self.assertEqual(code, 2)
        self.assertIn("--max-budget-usd", text)
        self.assertEqual(self.query.calls, [])
        self.assertEqual(self.runs(), [])                      # nothing was even written

    def test_a_budget_must_be_a_positive_number(self):
        for bad in ("0", "-1", "nan", "inf", "lots"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                self.main("--max-budget-usd", bad, "--yes")
        self.assertEqual(self.query.calls, [])

    def test_without_yes_on_stdin_nothing_starts(self):
        for answer in ("", "no\n", "y\n", "YES please\n"):
            code, text = self.main("--max-budget-usd", "0.50", stdin=answer)
            self.assertEqual(code, 1, answer)
            self.assertIn("Live run: model claude-haiku-5-5", text)
            self.assertIn("$0.50", text)
            self.assertIn("not confirmed", text)
        self.assertEqual(self.query.calls, [])
        self.assertEqual(self.runs(), [])

    def test_yes_on_stdin_starts_the_engine_with_the_bounds(self):
        code, text = self.main("--max-budget-usd", "0.50", "--max-turns", "9", "--member-turns", "4",
                               stdin="yes\n")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.query.calls), 1)
        prompt, opts = self.query.calls[0]
        self.assertEqual(prompt, run_example.JOB)
        self.assertEqual((opts.max_budget_usd, opts.model, opts.max_turns), (0.5, "claude-haiku-5-5", 9))
        self.assertEqual(sorted(opts.agents), sorted(run_example.TEAM))
        self.assertEqual({a.model for a in opts.agents.values()}, {"claude-haiku-5-5"})
        self.assertEqual({a.maxTurns for a in opts.agents.values()}, {4})
        # The manager reads what each member's tools allow, and every member that its folder is not the cwd.
        self.assertTrue(opts.agents["researcher"].description.endswith("(can list and read files; cannot write files)"))
        self.assertIn("- researcher: ", opts.system_prompt)
        self.assertIn("cannot write files)", opts.system_prompt)
        self.assertTrue(opts.agents["coder"].description.endswith("write files; run Python tests and scripts)"))
        for agent in opts.agents.values():
            self.assertIn("It is not the current directory your environment names", agent.prompt)
        self.assertIn("cost reported by the SDK: $0.0123", text)
        self.assertEqual(read_log(self.printed(text, "log:")).events[-1]["to"], "user")

    def test_the_yes_flag_skips_the_question(self):
        code, text = self.main("--max-budget-usd", "1", "--yes", stdin="")
        self.assertEqual(code, 0, text)
        self.assertNotIn("Type yes", text)
        self.assertEqual(len(self.query.calls), 1)


class Credentials(Base):
    def test_it_names_what_is_set_and_never_shows_a_value(self):
        self.assertIn("no key variable is set", run_example.credentials({}))
        said = run_example.credentials({"ANTHROPIC_API_KEY": KEY})
        self.assertIn("ANTHROPIC_API_KEY is set", said)
        self.assertNotIn("ABCDEFGH", said)
        both = run_example.credentials({"ANTHROPIC_API_KEY": KEY, "CLAUDE_CODE_OAUTH_TOKEN": KEY})
        self.assertTrue(both.startswith("ANTHROPIC_API_KEY is set"))
        self.assertIn("also set: CLAUDE_CODE_OAUTH_TOKEN", both)
        self.assertTrue(run_example.credentials({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": KEY})
                        .startswith("CLAUDE_CODE_USE_BEDROCK is set"))
        self.assertIn("is set", run_example.credentials({"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": KEY}))

    def test_the_summary_says_which_credential_without_its_value(self):
        code, text = self.main("--max-budget-usd", "0.50", stdin="no\n", env={"ANTHROPIC_API_KEY": KEY})
        self.assertEqual(code, 1)
        self.assertIn("ANTHROPIC_API_KEY is set", text)
        self.assertNotIn(KEY[:12], text)
        self.assertNotIn("ABCDEFGH", text)


if __name__ == "__main__":
    unittest.main()
