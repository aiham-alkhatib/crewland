"""The run log: writer, reader and the kernel wired to it. Fakes only: no model, no network."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
for folder in (ROOT, HERE):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from company_log import (CUT, STATES, TEXT_MAX, EventLog, LogError, bounded, open_run_log,  # noqa: E402
                         read_log)
from company_manager import FakeManager, ManagerLoop  # noqa: E402
from company_sdk import CompanyGate  # noqa: E402
from company_service import CompanyService, FakeProvider  # noqa: E402
from company_store import DEADLINE, CompanyStore, Identity  # noqa: E402
from test_company import BRIEF, Base, Clock  # noqa: E402

SHA = "a" * 64
HEADER = {"v": 1, "kind": "run", "started": 1000.0, "company": "acme"}


def event(**over):
    base = {"t": 0.0, "kind": "state", "agent": "writer", "state": "idle", "task": None, "text": "",
            "output": None}
    return {**base, **over}


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="company-log-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = Clock()

    def put(self, *lines, raw: bytes = b"", name="run.jsonl") -> Path:
        path = self.dir / name
        body = b"".join(json.dumps(line).encode() + b"\n" if isinstance(line, dict) else line
                        for line in lines) + raw
        with open(path, "wb") as f:
            f.write(body)
        return path

    def refused(self, path: Path, reason: str, line: int | None = None):
        with self.assertRaises(LogError) as caught:
            read_log(path)
        self.assertIn(reason, caught.exception.reason)
        if line is not None:
            self.assertEqual(caught.exception.line, line)


class Writer(Folder):
    def new(self, name="run.jsonl", **kw) -> EventLog:
        log = EventLog(self.dir / name, "acme", self.clock, **kw)
        self.addCleanup(log.close)
        return log

    def test_round_trip(self):
        out = self.dir / "writer" / "results" / "t1.md"
        out.parent.mkdir(parents=True)
        with open(out, "wb") as f:
            f.write(b"done")
        log = self.new(members=["reviewer", "writer"])
        log.emit("writer", "idle")
        self.clock.now += 1.5
        log.emit("writer", "queued", kind="handoff", from_="manager", to="writer", task="t1", text="draft")
        self.clock.now += 2
        log.emit("writer", "done", kind="handoff", from_="writer", to="manager", task="t1", text="done",
                 file=out, sha256=hashlib.sha256(b"done").hexdigest())
        log.close()
        got = read_log(log.path)
        self.assertEqual(got.header, {"v": 1, "kind": "run", "started": 1_000_000.0, "company": "acme",
                                      "members": ["reviewer", "writer"]})
        self.assertFalse(got.truncated)
        self.assertEqual([e["t"] for e in got.events], [0.0, 1.5, 3.5])
        self.assertEqual(got.events[1]["from"], "manager")
        self.assertEqual(got.events[2]["output"], {"path": "writer/results/t1.md",
                                                   "sha256": hashlib.sha256(b"done").hexdigest()})
        with open(log.path, "rb") as f:
            raw = f.read()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"\n"))

    def test_an_older_run_is_never_overwritten(self):
        self.new()
        with self.assertRaises(FileExistsError):
            EventLog(self.dir / "run.jsonl", "acme", self.clock)

    def test_time_never_goes_backwards_even_when_the_clock_does(self):
        log = self.new()
        self.clock.now += 5
        log.emit("writer", "working")
        self.clock.now -= 3
        log.emit("writer", "done")
        log.close()
        self.assertEqual([e["t"] for e in read_log(log.path).events], [5.0, 5.0])

    def test_text_is_one_bounded_line_without_keys_or_machine_paths(self):
        key = "sk-ant-api03-ABCDEFGHIJKLMNOP"
        said = bounded(f"line one\nkey {key} at C:\\data\\run\\x.txt and /srv/app/x.py, see https://a.b/c/d")
        self.assertNotIn(key, said)
        self.assertNotIn("C:\\data", said)
        self.assertNotIn("/srv/app", said)
        self.assertIn("https://a.b/c/d", said)
        self.assertNotIn("\n", said)
        long = bounded("word " * 200)
        self.assertEqual(len(long), TEXT_MAX)
        self.assertTrue(long.endswith(CUT))
        self.assertEqual(bounded("and/or 3/4 a / b"), "and/or 3/4 a / b")

    def test_an_output_outside_the_log_folder_is_not_written_as_a_path(self):
        log = self.new()
        log.emit("writer", "done", file=self.dir.parent / "elsewhere.md", sha256=SHA)
        log.close()
        self.assertIsNone(read_log(log.path).events[0]["output"])

    def test_idle_is_written_once_and_other_companies_not_at_all(self):
        log = self.new()
        self.assertTrue(log.emit("writer", "idle"))
        self.assertFalse(log.emit("writer", "idle"))
        self.assertFalse(log.emit("spy", "working", company="other"))
        log.emit("writer", "working")
        self.assertTrue(log.emit("writer", "idle"))
        log.close()
        self.assertEqual([e["state"] for e in read_log(log.path).events], ["idle", "working", "idle"])

    def test_the_writer_refuses_what_the_reader_would(self):
        log = self.new()
        for bad in ({"state": "sleeping"}, {"kind": "chat"}, {"agent": "C:/x"},
                    {"kind": "handoff"}, {"from_": "manager"}, {"task": "../t"}):
            with self.assertRaises(ValueError, msg=bad):
                log.emit(**{"agent": "writer", "state": "idle", **bad})

    def test_several_threads_append_and_every_line_is_valid(self):
        log = self.new()
        tick = threading.Lock()

        def clock():
            with tick:
                self.clock.now += 0.001
                return self.clock.now
        log.clock = clock
        barrier = threading.Barrier(8)

        def go(n):
            barrier.wait()
            for i in range(200):
                log.emit(f"m{n}", "working" if i % 2 else "done", task=f"t{n}-{i}", text="x" * (i % 50))
        threads = [threading.Thread(target=go, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        log.close()
        got = read_log(log.path)
        self.assertEqual(len(got.events), 8 * 200)
        self.assertEqual(len({e["task"] for e in got.events}), 8 * 200)


class Reader(Folder):
    def test_a_good_log(self):
        got = read_log(self.put(HEADER, event(), event(t=1, kind="handoff", state="queued", task="t1",
                                                       **{"from": "manager", "to": "writer"})))
        self.assertEqual(len(got.events), 2)

    def test_bad_version(self):
        for v in (2, True, "1", None):
            self.refused(self.put({**HEADER, "v": v}, event()), "unsupported version", 1)

    def test_not_a_header(self):
        self.refused(self.put({**HEADER, "kind": "event"}), "not a run header", 1)
        self.refused(self.put({**HEADER, "company": "../x"}), "bad company", 1)
        self.refused(self.put({**HEADER, "members": ["Upper"]}), "bad members", 1)

    def test_an_empty_file_or_a_cut_header(self):
        self.refused(self.put(), "empty log", 0)
        self.refused(self.put(raw=b'{"v": 1, "ki'), "no complete header", 1)

    def test_a_malformed_line_in_the_middle(self):
        for raw in (b"not json\n", b"[1, 2]\n", b'{"t": 0, "t": 1}\n', b'{"t": NaN}\n', b"\xff\xfe\n"):
            path = self.put(HEADER, raw, event(t=1))
            with self.assertRaises(LogError) as caught:
                read_log(path)
            self.assertEqual(caught.exception.line, 2, raw)

    def test_unknown_state_or_kind_or_field(self):
        self.refused(self.put(HEADER, event(state="sleeping")), "unknown state", 2)
        self.refused(self.put(HEADER, event(kind="chat")), "unknown kind", 2)
        self.refused(self.put(HEADER, event(mood="x")), "unknown field", 2)
        bare = event()
        del bare["output"]
        self.refused(self.put(HEADER, bare), "missing output", 2)

    def test_time_going_backwards(self):
        self.refused(self.put(HEADER, event(t=2), event(t=1.999)), "t goes backwards", 3)
        self.refused(self.put(HEADER, event(t=-1)), "bad t", 2)
        self.refused(self.put(HEADER, event(t=True)), "bad t", 2)

    def test_absolute_or_climbing_output_paths(self):
        for path in ("/etc/passwd", "C:/data/x.md", "C:x.md", "//host/share/x"):
            self.refused(self.put(HEADER, event(output={"path": path, "sha256": SHA})), "absolute", 2)
        for path in ("../x.md", "writer/../../x.md"):
            self.refused(self.put(HEADER, event(output={"path": path, "sha256": SHA})), "..", 2)
        for out in ({"path": "a\\b.md", "sha256": SHA}, {"path": "", "sha256": SHA},
                    {"path": "a.md", "sha256": "abc"}, {"path": "a.md"}):
            with self.assertRaises(LogError):
                read_log(self.put(HEADER, event(output=out)))

    def test_hand_offs_and_names(self):
        self.refused(self.put(HEADER, event(kind="handoff")), "from and to", 2)
        self.refused(self.put(HEADER, event(**{"from": "manager"})), "from and to", 2)
        self.refused(self.put(HEADER, event(kind="handoff", **{"from": "manager", "to": "C:/x"})),
                     "bad from or to", 2)
        self.refused(self.put(HEADER, event(agent="Writer")), "bad agent", 2)

    def test_text_must_be_bounded_and_one_line(self):
        self.refused(self.put(HEADER, event(text="x" * (TEXT_MAX + 1))), "bad text", 2)
        self.refused(self.put(HEADER, event(text="a\nb")), "bad text", 2)

    def test_a_cut_last_line_is_dropped_and_reported(self):
        got = read_log(self.put(HEADER, event(), event(t=1), raw=b'{"t": 2, "kind": "sta'))
        self.assertTrue(got.truncated)
        self.assertEqual([e["t"] for e in got.events], [0, 1])

    def test_a_whole_last_line_without_its_newline_is_kept(self):
        got = read_log(self.put(HEADER, event(), raw=json.dumps(event(t=1)).encode()))
        self.assertFalse(got.truncated)
        self.assertEqual(len(got.events), 2)

    def test_a_cut_line_that_is_not_the_last_is_refused(self):
        self.refused(self.put(HEADER, b'{"t": 2, "kind": "sta\n', event(t=3)), "malformed", 2)


class Kernel(Base):
    """The ledger, the service, the manager loop and the gate, each writing the run log."""

    def open_log(self, name="run"):
        log = open_run_log(self.store, "acme", name)
        self.addCleanup(log.close)
        return log

    def story(self, log):
        log.close()
        return read_log(log.path)

    def test_no_log_by_default(self):
        svc = CompanyService(self.store, FakeProvider(lambda m, b: ("success", "x")))
        self.assign()
        svc.work_once(svc.member_session("acme", "writer"))
        self.assertIsNone(self.store.log)
        self.assertEqual(list(self.dir.rglob("*.jsonl")), [])

    def test_a_full_fake_run_tells_the_story_in_order(self):
        log = self.open_log()
        texts = {"writer": "Fresh bread every morning, from 6.", "reviewer": "OK: clear, short, no prices."}

        def script(member, brief):
            self.clock.now += 2
            return "success", texts[member]
        svc = CompanyService(self.store, FakeProvider(script))
        writer, reviewer = svc.member_session("acme", "writer"), svc.member_session("acme", "reviewer")

        def policy(view):
            self.clock.now += 1
            if view["plan"] is None:
                return {"do": "plan", "effort": "compare", "facts": [], "guesses": [], "steps": ["draft", "review"]}
            if not view["tasks"]:
                return {"do": "assign", "calls": [{"request_id": "d1", "recipient": "writer", **BRIEF},
                                                  {"request_id": "d2", "recipient": "reviewer", **BRIEF}]}
            if not view["collected"]:
                return {"do": "collect", "task_id": next(iter(view["tasks"]))}
            return {"do": "answer", "text": next(iter(view["collected"].values()))}

        def drive():
            svc.work_once(writer)
            svc.work_once(reviewer)
        out = ManagerLoop(svc, "acme", "mgr", FakeManager(policy), drive=drive, sleep=lambda s: None).run(
            "an ad for the bakery", budget=10_000)
        self.assertEqual(out["outcome"], "answered")
        got = self.story(log)

        self.assertEqual(got.header["members"], ["reviewer", "third", "writer"])
        self.assertEqual([(e["kind"], e["agent"], e["state"], e.get("from"), e.get("to")) for e in got.events], [
            ("state", "reviewer", "idle", None, None),
            ("state", "third", "idle", None, None),
            ("state", "writer", "idle", None, None),
            ("request", "user", "waiting", "user", "manager"),
            ("decision", "manager", "working", None, None),
            ("decision", "manager", "working", None, None),
            ("handoff", "writer", "queued", "manager", "writer"),
            ("handoff", "reviewer", "queued", "manager", "reviewer"),
            ("state", "manager", "waiting", None, None),
            ("state", "writer", "working", None, None),
            ("handoff", "writer", "done", "writer", "manager"),
            ("state", "writer", "idle", None, None),
            ("state", "reviewer", "working", None, None),
            ("handoff", "reviewer", "done", "reviewer", "manager"),
            ("state", "reviewer", "idle", None, None),
            ("decision", "manager", "working", None, None),
            ("decision", "manager", "working", None, None),
            ("handoff", "manager", "done", "manager", "user"),
        ])
        said = [e["text"] for e in got.events]
        self.assertEqual(said[3], "an ad for the bakery")
        self.assertEqual(said[4], "plan compare: draft; review")
        self.assertEqual(said[5], "assign writer, reviewer")
        self.assertEqual(said[6], BRIEF["goal"])
        self.assertEqual(said[-1], texts["writer"])

        # Every result carries a path under the log's folder and the hash of that file's bytes.
        done = [e for e in got.events if e["state"] == "done" and e["agent"] != "manager"]
        self.assertEqual(len(done), 2)
        for e in done:
            self.assertEqual(e["text"], texts[e["agent"]])
            self.assertTrue(e["output"]["path"].startswith(f"{e['agent']}/results/"))
            with open(log.path.parent / e["output"]["path"], "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), e["output"]["sha256"])
            self.assertEqual(self.store.db.execute("SELECT result_hash FROM tasks WHERE id=?", (e["task"],))
                             .fetchone()[0], e["output"]["sha256"])

        # The idle member was drawn and never worked; time moved forward with the clock.
        self.assertEqual({e["state"] for e in got.events if e["agent"] == "third"}, {"idle"})
        self.assertGreater(got.events[-1]["t"], got.events[0]["t"])
        with open(log.path, encoding="utf-8") as f:
            flat = f.read()
        for root in (str(self.dir), self.dir.as_posix(), json.dumps(str(self.dir))[1:-1]):
            self.assertNotIn(root, flat)
        self.assertEqual(self.store.log_errors, [])

    def test_a_refused_delegation_writes_nothing(self):
        log = self.open_log()
        self.refused("recipient_unavailable", self.assign, "r1", "spy")
        self.refused("unknown_field", self.store.delegate, self.mgr,
                     {"request_id": "r1", "recipient": "writer", **BRIEF, "sender": "x"})
        self.assertEqual(self.story(log).events, [])

    def test_cancel_deadline_and_crash_map_onto_the_vocabulary(self):
        log = self.open_log()
        running, _ = self.assign("r1", "writer")
        job = self.store.claim(self.writer)
        self.store.cancel(self.mgr, running["task_id"])
        self.store.confirm_stopped(self.writer, job["task_id"], job["attempt_id"])
        late, _ = self.assign("r2", "reviewer")
        self.clock.now += DEADLINE
        self.store.sweep()
        crashed, _ = self.assign("r3", "third")
        self.store.recover()
        lines = [(e["agent"], e["state"], e["text"]) for e in self.story(log).events]
        self.assertEqual(lines, [
            ("writer", "queued", BRIEF["goal"]), ("writer", "working", BRIEF["goal"]),
            ("writer", "stopping", "stop: cancelled"), ("writer", "cancelled", "cancelled"), ("writer", "idle", ""),
            ("reviewer", "queued", BRIEF["goal"]), ("reviewer", "failed", "deadline_exceeded"),
            ("reviewer", "idle", ""),
            ("third", "queued", BRIEF["goal"]), ("third", "failed", "interrupted"), ("third", "idle", ""),
        ])
        self.assertTrue(set(s for _, s, _ in lines) <= set(STATES))

    def test_a_broken_log_never_stops_the_ledger(self):
        log = self.open_log()
        log.close()
        task, made = self.assign()
        self.assertTrue(made)
        self.assertEqual(self.store.state(task["task_id"]), "queued")
        self.assertEqual(self.store.log_errors, ["ValueError"])

    def test_one_log_per_store(self):
        first = self.open_log()
        second = EventLog(self.dir / "second.jsonl", "acme", self.clock)
        self.addCleanup(second.close)
        with self.assertRaises(ValueError):
            CompanyService(self.store, FakeProvider(lambda m, b: ("success", "x")), log=second)
        self.assertIs(self.store.log, first)

    def test_the_sdk_gate_writes_the_same_story(self):
        log = EventLog(self.dir / "results" / "acme" / "sdk.jsonl", "acme", self.clock)
        self.addCleanup(log.close)
        gate = CompanyGate(self.store, self.mgr, log=log)
        prompt = "Goal: draft an ad\nDeliverable: one paragraph\nBounds: no prices"

        def call(hook, data):
            return asyncio.run(hook(data, data.get("tool_use_id"), None))
        call(gate.pre, {"tool_name": "Agent", "tool_use_id": "tu_1",
                        "tool_input": {"prompt": prompt, "subagent_type": "writer"}})
        call(gate.pre, {"tool_name": "Agent", "tool_use_id": "tu_2",
                        "tool_input": {"prompt": "write", "subagent_type": "reviewer"}})
        call(gate.post, {"tool_name": "Agent", "tool_use_id": "tu_1",
                         "tool_response": {"content": [{"type": "text", "text": "Fresh bread."}]}})
        lines = [(e["kind"], e["agent"], e["state"]) for e in self.story(log).events]
        self.assertEqual(lines, [
            ("decision", "manager", "working"), ("handoff", "writer", "queued"), ("state", "writer", "working"),
            ("state", "manager", "waiting"),
            ("decision", "manager", "working"), ("state", "manager", "working"),
            ("handoff", "writer", "done"), ("state", "writer", "idle"), ("state", "manager", "working"),
        ])
        events = read_log(log.path).events
        self.assertTrue(events[5]["text"].startswith("refused: incomplete_brief"))
        self.assertEqual(events[6]["output"]["path"].split("/")[:2], ["writer", "results"])


class StoreWithoutKernel(unittest.TestCase):
    def test_the_log_argument_defaults_to_none(self):
        folder = Path(tempfile.mkdtemp(prefix="company-log-test-"))
        self.addCleanup(shutil.rmtree, folder, True)
        store = CompanyStore(folder / "c.sqlite", folder / "results")
        self.addCleanup(store.close)
        self.assertIsNone(store.log)
        store.note("acme", "manager", "working", text="nothing is written")
        self.assertEqual(store.log_errors, [])


if __name__ == "__main__":
    unittest.main()
