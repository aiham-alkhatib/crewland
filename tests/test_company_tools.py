"""The members' guarded tools: paths, roles, commands, cancel, the run log and the SDK wiring.

Fakes only: no engine, no network, nothing installed. Commands run the interpreter of this test run
on small scripts in a temp folder; every process a test starts is gone when it ends.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from company_log import open_run_log, read_log  # noqa: E402
from company_sdk import MANAGER_RULES, CompanyGate, MemberSetup, options  # noqa: E402
from company_store import CompanyStore, Identity, Refused  # noqa: E402
from company_tools import ROLES, TOOLS_LINE, Limits, MemberTools, able, hide_paths, scrubbed_env  # noqa: E402

WIN = os.name == "nt"
TEAM = {"coder": "coder", "reviewer": "reviewer", "tester": "tester"}


def put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def got(path: Path) -> bytes:
    with open(path, "rb") as f:
        return f.read()


class Clock:
    def __init__(self):
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t


class Base(unittest.TestCase):
    limits = Limits(run_seconds=30)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="company-tools-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = Clock()
        self.store = CompanyStore(self.dir / "c.sqlite", self.dir / "results", clock=self.clock, workers=4)
        self.addCleanup(self.store.close)
        s = self.store
        s.add_company("acme")
        s.add_member("acme", "mgr", "manager", budget=10_000)
        for member in (*TEAM, "stranger"):
            s.add_member("acme", member, "member", budget=10_000, about=member)
        self.req = s.open_user_request("acme", budget=10_000)
        self.mgr = Identity("acme", "mgr", self.req)
        self.tools = MemberTools(s, TEAM, limits=self.limits)
        self.outside = self.dir / "outside"
        put(self.outside / "secret.txt", "outside\n")
        self.n = 0

    def start(self, member: str) -> str:
        self.n += 1
        task, _ = self.store.delegate(self.mgr, {"request_id": f"r{self.n}", "recipient": member,
                                                 "goal": "g", "deliverable": "d", "bounds": "b"})
        self.assertIsNotNone(self.store.claim(Identity("acme", member), task["task_id"]))
        return task["task_id"]

    def call(self, member: str, tool: str, **args):
        return self.tools.call("acme", member, tool, args)

    @property
    def work(self) -> Path:
        return self.dir / "results" / "acme" / "work" / self.req

    def refused(self, result, code: str) -> None:
        self.assertFalse(result.ok, result.text)
        self.assertEqual(result.text, f"refused: {code}")

    def run_ok(self, member: str, *argv: str):
        result = self.call(member, "run_command", argv=list(argv))
        self.assertTrue(result.ok, result.text)
        return result.text


class Paths(Base):
    """Every escape shape is refused, and a refused write leaves nothing behind."""

    def setUp(self):
        super().setUp()
        self.start("coder")
        self.assertTrue(self.call("coder", "list_dir").ok)        # makes the folder

    def both(self, path: str, code: str) -> None:
        self.refused(self.call("coder", "read_file", path=path), code)
        self.refused(self.call("coder", "write_file", path=path, content="x"), code)
        self.assertEqual(got(self.outside / "secret.txt"), b"outside\n")

    def test_absolute_paths(self):
        for path in ("/etc/passwd", "\\Windows\\win.ini", "/outside/secret.txt"):
            self.both(path, "absolute")

    def test_dot_dot(self):
        for path in ("..", "../x", "a/../../outside/secret.txt", "a\\..\\..\\x", "./../x"):
            self.both(path, "climbs_out")

    def test_drive_letters(self):
        for path in ("C:x", "C:\\Windows\\win.ini", "c:/x", str(self.outside / "secret.txt")):
            self.both(path, "drive_or_stream" if ":" in path else "absolute")

    def test_unc_and_device_paths(self):
        for path in ("\\\\server\\share\\x", "//server/share/x", "\\\\.\\pipe\\x"):
            self.both(path, "absolute")
        self.both("\\\\?\\C:\\x", "drive_or_stream")

    def test_alternate_data_streams(self):
        for path in ("a.txt:hidden", "a.txt::$DATA", "dir:x/a.txt"):
            self.both(path, "drive_or_stream")
        self.assertEqual(sorted(os.listdir(self.work)), [])

    def test_reserved_windows_names(self):
        for path in ("CON", "nul.txt", "sub/COM1", "lpt9.py", "CONIN$", "con .txt", "Aux.tar.gz"):
            self.both(path, "reserved_name")
        self.assertEqual(sorted(os.listdir(self.work)), [])

    def test_odd_names(self):
        for path in ("a.", "a ", "a*b", "a?b", "a<b", "a|b", 'a"b', "\u00e9.txt", " a"):
            self.both(path, "bad_name")
        self.both("a\x00b", "bad_path")
        self.both("", "bad_path")

    def test_long_paths(self):
        self.both("a" * 201, "path_too_long")
        self.both("/".join(["b" * 99] * 2), "path_too_long")      # short enough alone, too long in full

    def test_a_junction_pointing_out(self):
        if not WIN:
            self.skipTest("junctions are a Windows feature")
        import _winapi
        junction = self.work / "j"
        _winapi.CreateJunction(str(self.outside), str(junction))
        self.addCleanup(lambda: os.path.lexists(junction) and os.rmdir(junction))
        self.both("j/secret.txt", "link")
        self.both("j/new.txt", "link")
        self.refused(self.call("coder", "list_dir", path="j"), "link")
        self.assertFalse((self.outside / "new.txt").exists())
        self.assertIn("link j", self.call("coder", "list_dir").text)

    def test_a_symlink_pointing_out(self):
        link = self.work / "s.txt"
        try:
            os.symlink(self.outside / "secret.txt", link)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"this account cannot make symlinks here ({type(error).__name__})")
        self.addCleanup(lambda: os.path.lexists(link) and os.unlink(link))
        self.both("s.txt", "link")

    def test_a_hard_link_to_an_outside_file(self):
        try:
            os.link(self.outside / "secret.txt", self.work / "h.txt")
        except OSError as error:
            self.skipTest(f"hard links are not possible here ({type(error).__name__})")
        self.refused(self.call("coder", "read_file", path="h.txt"), "hard_link")
        # A write replaces the name in the folder; the outside bytes stay as they were.
        self.assertTrue(self.call("coder", "write_file", path="h.txt", content="new").ok)
        self.assertEqual(got(self.outside / "secret.txt"), b"outside\n")
        self.assertEqual(got(self.work / "h.txt"), b"new")

    def test_good_paths_round_trip_bytes_as_given(self):
        content = "x = 1\r\ny = 2\nz\n"
        self.assertTrue(self.call("coder", "write_file", path="src/pkg/a.py", content=content).ok)
        self.assertEqual(got(self.work / "src" / "pkg" / "a.py"), content.encode())
        self.assertEqual(self.call("coder", "read_file", path="src\\pkg\\a.py").text, content)
        self.assertEqual(self.call("coder", "list_dir", path="src").text, "dir  pkg/")
        self.assertEqual(self.call("coder", "list_dir", path="src/pkg").text, f"file a.py {len(content)}")
        self.refused(self.call("coder", "read_file", path="src"), "not_a_file")
        self.refused(self.call("coder", "read_file", path="missing.txt"), "not_found")
        self.refused(self.call("coder", "write_file", path="src", content="x"), "not_a_file")
        self.refused(self.call("coder", "write_file", path="a", content=None), "bad_args")
        self.refused(self.call("coder", "read_file", path="a", extra=1), "bad_args")

    def test_size_caps(self):
        small = MemberTools(self.store, TEAM, limits=Limits(read_bytes=10, write_bytes=10))
        put(self.work / "big.txt", "0123456789" * 10)
        text = small.call("acme", "coder", "read_file", {"path": "big.txt"}).text
        self.assertEqual(text, "0123456789\n[cut: 100 bytes, the first 10 shown]")
        self.refused(small.call("acme", "coder", "write_file", {"path": "w.txt", "content": "x" * 11}), "too_large")
        self.assertFalse((self.work / "w.txt").exists())


class Roles(Base):
    def test_the_role_table(self):
        self.assertEqual(ROLES["reviewer"], ("list_dir", "read_file"))
        self.assertEqual(ROLES["researcher"], ("list_dir", "read_file"))
        self.assertEqual(ROLES["coder"], ("list_dir", "read_file", "write_file", "run_command"))
        self.assertEqual(ROLES["tester"], ("list_dir", "read_file", "run_command"))
        self.assertEqual(ROLES["docs"], ("list_dir", "read_file", "write_file"))
        self.assertEqual(ROLES["packer"], ("list_dir", "read_file", "write_file"))
        with self.assertRaises(ValueError):
            MemberTools(self.store, {"x": "admin"})

    def test_what_each_role_can_do_in_words(self):
        said = {role: able(tools) for role, tools in ROLES.items()}
        self.assertEqual(said["researcher"], "can list and read files; cannot write files")
        self.assertEqual(said["reviewer"], said["researcher"])
        self.assertEqual(said["tester"], "can list and read files; run Python tests and scripts; cannot write files")
        self.assertEqual(said["coder"], "can list, read and write files; run Python tests and scripts")
        self.assertEqual(said["docs"], "can list, read and write files")
        self.assertEqual(able(()), "has no file tools; cannot write files")
        self.assertIn("cannot write files answers in text", TOOLS_LINE)

    def test_the_run_log_role_names_cannot_be_team_members(self):
        for bad in ("manager", "user", " Manager ", "USER"):
            with self.assertRaises(Refused) as caught:
                MemberTools(self.store, {bad: "coder"})
            self.assertEqual(caught.exception.code, "reserved_member_id")

    def test_a_reviewer_cannot_write_or_run_a_coder_can(self):
        self.start("coder")
        self.start("reviewer")
        put(self.work / "a.py", "print('hi')\n")
        self.refused(self.call("reviewer", "write_file", path="b.txt", content="x"), "tool_not_allowed")
        self.refused(self.call("reviewer", "run_command", argv=["python", "a.py"]), "tool_not_allowed")
        self.assertFalse((self.work / "b.txt").exists())
        self.assertEqual(self.call("reviewer", "read_file", path="a.py").text, "print('hi')\n")
        self.assertTrue(self.call("coder", "write_file", path="b.txt", content="x").ok)
        self.assertEqual(self.run_ok("coder", "python", "a.py"), "exit 0\nhi\n")

    def test_a_member_outside_the_team_has_no_tools(self):
        self.start("stranger")
        self.assertEqual(self.tools.tools_of("stranger"), ())
        self.refused(self.call("stranger", "list_dir"), "tool_not_allowed")
        self.refused(self.call("coder", "delete_all"), "tool_not_allowed")

    def test_one_request_shares_a_folder_unless_the_scope_is_the_task(self):
        self.start("coder")
        self.start("tester")
        self.call("coder", "write_file", path="a.txt", content="shared")
        self.assertEqual(self.call("tester", "read_file", path="a.txt").text, "shared")
        own = MemberTools(self.store, TEAM, scope="task")
        self.refused(own.call("acme", "tester", "read_file", {"path": "a.txt"}), "not_found")


class TempFolder(Base):
    def setUp(self):
        super().setUp()
        self.start("coder")

    def test_a_command_leaves_no_temp_folder(self):
        put(self.work / "t.py", "import os, tempfile\nopen(os.path.join(tempfile.gettempdir(), 'x'), 'w').close()\n"
                                "print(os.path.basename(tempfile.gettempdir()))\n")
        out = self.run_ok("coder", "python", "t.py")
        self.assertRegex(out, r"^exit 0\n\.tmp-[0-9a-f]{8}\n?$")
        self.assertEqual(sorted(os.listdir(self.work)), ["t.py"])

    def test_list_dir_skips_a_running_commands_temp_folder(self):
        self.assertTrue(self.call("coder", "list_dir").ok)
        (self.work / ".tmp-0123abcd").mkdir()
        put(self.work / ".tmp-note", "a file, not a temp folder")
        self.assertEqual(self.call("coder", "list_dir").text, "file .tmp-note 25")


class Commands(Base):
    def setUp(self):
        super().setUp()
        self.task = self.start("coder")
        self.call("coder", "list_dir")

    def test_argv_outside_the_allow_list_is_refused(self):
        put(self.work / "x.py", "print(1)\n")
        for argv, code in (
                (["cmd", "/c", "dir"], "not_allowed"), (["python3", "x.py"], "not_allowed"),
                (["python", "-c", "print(1)"], "not_allowed"), (["python", "-i", "x.py"], "not_allowed"),
                (["python", "-m", "pip", "list"], "not_allowed"), (["python", "-m", "http.server"], "not_allowed"),
                (["python", "-m", "unittest", "-c"], "not_allowed"),
                (["python", "-m", "unittest", "discover", "-p", "a;b"], "not_allowed"),
                (["python", "-m", "unittest", "os"], "not_found"),
                (["python", "x.txt"], "not_allowed"),
                ("python x.py", "bad_argv"), (["python"], "bad_argv"), (["python", "x.py", "a\nb"], "bad_argv"),
                (["python", "x.py", 3], "bad_argv")):
            self.refused(self.call("coder", "run_command", argv=argv), code)

    def test_a_file_outside_the_folder_is_refused(self):
        put(self.outside / "evil.py", "print('ran')\n")
        for argv, code in ((["python", "../outside/evil.py"], "climbs_out"),
                           (["python", str(self.outside / "evil.py")], "drive_or_stream" if WIN else "absolute"),
                           (["python", "missing.py"], "not_found"),
                           (["python", "-m", "py_compile", "../outside/evil.py"], "climbs_out"),
                           (["python", "-m", "unittest", "discover", "-s", ".."], "climbs_out")):
            self.refused(self.call("coder", "run_command", argv=argv), code)

    def test_unittest_and_py_compile_run(self):
        put(self.work / "calc.py", "def add(a, b):\n    return a + b\n")
        put(self.work / "test_calc.py", "import unittest\nimport calc\n\n\nclass T(unittest.TestCase):\n"
                                        "    def test_add(self):\n        self.assertEqual(calc.add(2, 2), 4)\n")
        put(self.work / "bad.py", "def (:\n")
        out = self.run_ok("coder", "python", "-m", "unittest", "-v", "test_calc")
        self.assertTrue(out.startswith("exit 0\n") and "OK" in out, out)
        out = self.run_ok("coder", "python", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py")
        self.assertTrue(out.startswith("exit 0\n") and "Ran 1 test" in out, out)
        self.assertEqual(self.run_ok("coder", "python", "-m", "py_compile", "calc.py"), "exit 0")
        self.assertTrue(self.run_ok("coder", "python", "-m", "py_compile", "bad.py").startswith("exit 1\n"))

    def test_the_environment_is_scrubbed(self):
        put(self.work / "env.py", "import json, os\nprint(json.dumps(dict(os.environ)))\n")
        planted = {"COMPANY_TEST_PLANTED": "sk-ant-api03-ABCDEFGHIJKLMNOP", "ANTHROPIC_API_KEY": "made-up",
                   "HTTPS_PROXY": "http://proxy.invalid:1", "GITHUB_TOKEN": "made-up"}
        with mock.patch.dict(os.environ, planted):
            out = self.run_ok("coder", "python", "env.py")
        env = json.loads(out.split("\n", 1)[1])
        for name in (*planted, "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "HTTP_PROXY"):
            self.assertNotIn(name, env)
        self.assertLessEqual(set(env), {"PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "__PYVENV_LAUNCHER__"})
        self.assertEqual(env["PATH"], "python")                             # as the member reads it
        self.assertRegex(env["TEMP"], r"^\.tmp-[0-9a-f]{8}$")                # its own, inside the folder
        self.assertEqual(env["TMP"], env["TEMP"])
        self.assertEqual(sorted(os.listdir(self.work)), ["env.py"])        # and gone once it ended
        made = scrubbed_env(self.work)
        self.assertEqual(set(made) - {"SYSTEMROOT", "TMPDIR"}, {"PATH", "TEMP", "TMP"})
        self.assertEqual((made["PATH"], made["TEMP"]), (os.path.dirname(sys.executable), str(self.work / ".tmp")))

    def test_no_stdin(self):
        put(self.work / "ask.py", "input()\n")
        out = self.run_ok("coder", "python", "ask.py")
        self.assertTrue(out.startswith("exit 1\n") and "EOFError" in out, out)

    def test_the_output_cap_holds(self):
        tools = MemberTools(self.store, TEAM, limits=Limits(output_bytes=1000))
        put(self.work / "loud.py", "import sys\nsys.stdout.write('x' * 1_000_000)\n")
        out = tools.call("acme", "coder", "run_command", {"argv": ["python", "loud.py"]}).text
        self.assertTrue(out.endswith("[output cut: 1000000 bytes, the first 1000 shown]"), out[-80:])
        self.assertLess(len(out), 1100)

    def test_the_memory_cap_holds(self):
        if not WIN:
            self.skipTest("the memory cap is a Job Object limit")
        tools = MemberTools(self.store, TEAM, limits=Limits(memory_bytes=256 << 20))
        put(self.work / "big.py", "b = bytearray(1 << 30)\n")
        out = tools.call("acme", "coder", "run_command", {"argv": ["python", "big.py"]}).text
        self.assertTrue(out.startswith("exit 1\n") and "MemoryError" in out, out)


SPAWN = """import os, subprocess, sys, time
flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0     # detached, own process group
child = subprocess.Popen([sys.executable, "-c",
                          "import os, time; open('gc.pid', 'w').write(str(os.getpid())); time.sleep(30)"],
                         creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
with open("child.pid", "w") as f:
    f.write(str(child.pid))
for _ in range(200):
    if os.path.exists("gc.pid") and os.path.getsize("gc.pid"):
        break
    time.sleep(0.05)
print("spawned", flush=True)
time.sleep(float(sys.argv[1]))
"""


@unittest.skipUnless(WIN, "the process tree is a Job Object on Windows; this owner runs Windows")
class Tree(Base):
    """A child that outlives its parent is killed with it."""

    def setUp(self):
        super().setUp()
        self.task = self.start("coder")
        self.call("coder", "list_dir")
        put(self.work / "spawn.py", SPAWN)

    def pids(self) -> list[int]:
        # No kill in the cleanup: a reused pid could be someone else's. A child the job failed to
        # kill ends on its own after its sleep.
        return [int(got(self.work / name)) for name in ("child.pid", "gc.pid")]

    def test_a_child_left_behind_by_a_parent_that_exited(self):
        out = self.run_ok("coder", "python", "spawn.py", "0")
        self.assertEqual(out, "exit 0\nspawned\n")
        for pid in self.pids():
            self.assertFalse(_alive(pid), pid)

    def test_a_timeout_kills_the_whole_tree(self):
        tools = MemberTools(self.store, TEAM, limits=Limits(run_seconds=4))
        began = time.monotonic()
        result = tools.call("acme", "coder", "run_command", {"argv": ["python", "spawn.py", "60"]})
        self.assertLess(time.monotonic() - began, 15)
        self.assertFalse(result.ok)
        self.assertTrue(result.text.startswith("timeout: killed after 4 s"), result.text)
        for pid in self.pids():
            self.assertFalse(_alive(pid), pid)

    def test_a_cancel_reaches_a_running_command(self):
        def cancel_once_spawned():
            for _ in range(400):
                if (self.work / "gc.pid").exists():
                    break
                time.sleep(0.05)
            self.store.cancel(self.mgr, self.task)
        canceller = threading.Thread(target=cancel_once_spawned)
        canceller.start()
        self.addCleanup(canceller.join)
        began = time.monotonic()
        result = self.call("coder", "run_command", argv=["python", "spawn.py", "60"])
        self.assertLess(time.monotonic() - began, 15)
        self.assertFalse(result.ok)
        self.assertTrue(result.text.startswith("stopped: the task was cancelled"), result.text)
        for pid in self.pids():
            self.assertFalse(_alive(pid), pid)


class Cancel(Base):
    def test_a_cancelled_task_gets_a_refusal_and_nothing_happens(self):
        task = self.start("coder")
        self.assertTrue(self.call("coder", "list_dir").ok)
        self.assertEqual(self.store.cancel(self.mgr, task), "cancelling")
        self.refused(self.call("coder", "write_file", path="a.txt", content="x"), "task_stopping")
        self.refused(self.call("coder", "list_dir"), "task_stopping")
        self.assertFalse((self.work / "a.txt").exists())

    def test_a_finished_task_or_none_at_all(self):
        self.refused(self.call("coder", "list_dir"), "no_running_task")
        self.assertFalse(self.work.exists())
        task = self.start("coder")
        job = self.store.db.execute("SELECT attempt FROM tasks WHERE id=?", (task,)).fetchone()[0]
        self.store.submit(Identity("acme", "coder"), task, job, "success", "done")
        self.refused(self.call("coder", "write_file", path="a.txt", content="x"), "no_running_task")

    def test_an_expired_task(self):
        self.start("coder")
        self.clock.t += self.store.deadline + 1
        self.refused(self.call("coder", "list_dir"), "task_expired")


class Lease(Base):
    """A member's tool call is a heartbeat: it renews its task's lease, by the claim's length."""

    def test_a_tool_call_renews_the_lease(self):
        task = self.start("coder")                 # the store's default lease, 120 s
        self.clock.t += 100
        self.assertTrue(self.call("coder", "list_dir").ok)
        self.clock.t += 100                        # 200 s after the claim, 100 after the call
        self.store.sweep()
        self.assertEqual(self.store.state(task), "running")

    def test_a_silent_member_is_lost_after_the_lease(self):
        task = self.start("coder")
        self.clock.t += 121
        self.store.sweep()
        self.assertEqual(self.store.state(task), "failed")
        self.refused(self.call("coder", "list_dir"), "no_running_task")
        self.assertEqual(self.store.state(task), "failed")    # a late call revives nothing

    def test_a_short_gate_lease_lives_on_tool_calls(self):
        gate = CompanyGate(self.store, self.mgr, lease=30)
        data = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_use_id": "tu_1",
                "tool_input": {"description": "d", "subagent_type": "coder",
                               "prompt": "Goal: g\nDeliverable: d\nBounds: b"}}
        out = asyncio.run(gate.pre(data, "tu_1", None))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "allow")
        task = self.store.active_task("acme", "coder")["id"]
        for _ in range(5):                         # 125 s of work, a call every 25 s
            self.clock.t += 25
            self.assertTrue(self.call("coder", "list_dir").ok)
            self.store.sweep()
            self.assertEqual(self.store.state(task), "running")
        self.clock.t += 31                         # silent for longer than its lease
        self.store.sweep()
        self.assertEqual(self.store.check(self.mgr, task)["error"], "worker_lost")


class RunLog(Base):
    def test_every_call_is_one_bounded_line_and_content_is_not_logged(self):
        log = open_run_log(self.store, "acme")
        self.addCleanup(log.close)
        self.start("coder")
        self.start("reviewer")
        self.call("coder", "write_file", path="notes.txt", content="hello sk-ant-api03-ABCDEFGHIJKLMNOP\n")
        self.call("coder", "read_file", path="notes.txt")
        self.call("reviewer", "write_file", path="x.txt", content="hello")
        self.call("coder", "write_file", path="../x", content="hello")
        log.close()
        lines = [(e["agent"], e["state"], e["text"]) for e in read_log(log.path).events if e["kind"] == "state"]
        self.assertIn(("coder", "working", "write_file notes.txt (36 bytes)"), lines)
        self.assertIn(("coder", "working", "read_file notes.txt (36 bytes)"), lines)
        self.assertIn(("reviewer", "working", "write_file refused: tool_not_allowed"), lines)
        self.assertIn(("coder", "working", "write_file refused: climbs_out"), lines)
        self.assertFalse([t for _, _, t in lines if "hello" in t or "sk-ant" in t])


class Wiring(Base):
    """The options of a session: each member gets only its own tools, the manager none."""

    def setUp(self):
        super().setUp()
        self.gate = CompanyGate(self.store, self.mgr)
        members = {m: MemberSetup(m, member_servers=self.tools.servers) for m in (*TEAM, "stranger")}
        self.made = options(self.store, self.gate, members, budget_usd=1)

    def hook(self, tool: str, **who):
        data = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {}, "tool_use_id": "t1", **who}
        out = asyncio.run(self.made.hooks["PreToolUse"][1].hooks[0](data, "t1", None))
        return out and (out["hookSpecificOutput"]["permissionDecision"],
                        out["hookSpecificOutput"].get("permissionDecisionReason"))

    def test_each_member_has_its_own_server_and_nothing_is_allowed_up_front(self):
        made = self.made
        self.assertEqual(sorted(made.mcp_servers), ["work-coder", "work-reviewer", "work-tester"])
        self.assertEqual({c["type"] for c in made.mcp_servers.values()}, {"sdk"})
        for member in TEAM:
            self.assertEqual(made.agents[member].tools, [f"mcp__work-{member}"])
            self.assertIsNone(made.agents[member].mcpServers)
        self.assertEqual(made.agents["stranger"].tools, [])
        self.assertEqual((made.tools, made.allowed_tools), (["Agent"], ["Agent"]))
        self.assertEqual([m.matcher for m in made.hooks["PreToolUse"]], ["Agent|Task", "mcp__.*"])
        self.assertEqual(self.gate.owners, {"work-coder": "coder", "work-reviewer": "reviewer",
                                            "work-tester": "tester"})
        self.assertEqual([t.name for t in self.tools.sdk_tools("acme", "reviewer")], ["list_dir", "read_file"])
        self.assertEqual([t.name for t in self.tools.sdk_tools("acme", "coder")],
                         ["list_dir", "read_file", "write_file", "run_command"])

    def test_only_the_owner_may_call_a_server(self):
        self.assertEqual(self.hook("mcp__work-coder__write_file"), ("deny", "member_tools_only"))
        self.assertEqual(self.hook("mcp__work-coder__write_file", agent_id="a1", agent_type="reviewer"),
                         ("deny", "not_your_tool"))
        self.assertEqual(self.hook("mcp__work-coder__write_file", agent_id="a1", agent_type="coder"),
                         ("allow", None))
        self.assertEqual(self.hook("mcp__elsewhere__x", agent_id="a1", agent_type="coder"), {})

    def test_a_handler_acts_as_its_member(self):
        self.start("coder")
        write = {t.name: t for t in self.tools.sdk_tools("acme", "coder")}["write_file"]
        out = asyncio.run(write.handler({"path": "a.txt", "content": "hi\n"}))
        self.assertEqual(out, {"content": [{"type": "text", "text": "wrote a.txt (3 bytes)"}], "is_error": False})
        self.assertEqual(got(self.work / "a.txt"), b"hi\n")
        read = {t.name: t for t in self.tools.sdk_tools("acme", "reviewer")}["read_file"]
        out = asyncio.run(read.handler({"path": "a.txt"}))       # the reviewer has no running task
        self.assertEqual(out["is_error"], True)

    def test_both_manager_prompts_say_what_members_can_do(self):
        from company_manager import RULES
        for rules in (MANAGER_RULES, RULES):
            self.assertTrue(rules.endswith(TOOLS_LINE))
            self.assertNotIn("approve", rules)

    def test_the_manager_names_no_drive_in_its_answer(self):
        # A live run's answer said the files were "in the work folder, C:\"; only members had this rule.
        self.assertIn("never by an absolute path or a drive", MANAGER_RULES)


FAILING = """import json, os, sys, unittest


class T(unittest.TestCase):
    def test_fails(self):
        here = os.getcwd()
        print(here)
        print(repr(here), json.dumps([__file__]))
        print(here.replace(os.sep, "/") + "/sub/file.py", here.swapcase())
        print(sys.executable, os.path.dirname(sys.executable), sys.base_prefix, unittest.__file__)
        self.assertEqual(__file__, "")
"""


class NoMachinePaths(Base):
    """Nothing a member reads names a folder of this machine."""

    def setUp(self):
        super().setUp()
        self.start("coder")
        self.call("coder", "list_dir")

    def clean(self, text: str) -> None:
        folded = re.sub(r"[\\/]+", "/", text).lower()
        for path in (self.work, self.dir, sys.executable, os.path.dirname(sys.executable), sys.prefix,
                     sys.base_prefix, os.path.expanduser("~")):
            for spelled in (os.path.abspath(path), os.path.realpath(path)):
                self.assertNotIn(re.sub(r"[\\/]+", "/", spelled).lower(), folded, text)

    def test_a_failing_test_run_shows_relative_paths(self):
        put(self.work / "test_where.py", FAILING)
        out = self.call("coder", "run_command", argv=["python", "-m", "unittest", "discover", "-v"]).text
        self.assertTrue(out.startswith("exit 1\n"), out)
        self.clean(out)
        self.assertIn('File "test_where.py", line', out)
        self.assertIn("sub/file.py", out)
        self.assertIn("python/", out)                       # the standard library in the traceback

    def test_the_file_tools_and_a_refusal(self):
        content = f"{self.work}\\sub\\a.py\n{sys.executable}\n"
        for tool, args in (("write_file", {"path": "sub/a.py", "content": content}), ("list_dir", {}),
                           ("read_file", {"path": "sub/a.py"}), ("read_file", {"path": str(self.work / "x")}),
                           ("read_file", {"path": "missing.txt"})):
            self.clean(self.call("coder", tool, **args).text)
        self.assertEqual(self.call("coder", "read_file", path="sub/a.py").text, "sub/a.py\npython\n")
        self.assertEqual(got(self.work / "sub" / "a.py"), content.encode())     # the file is as written

    def test_a_system_error_is_a_code_not_its_message(self):
        error = PermissionError(13, "denied", str(self.work / "a.txt"))
        with mock.patch("company_tools.os.replace", side_effect=error):
            self.refused(self.call("coder", "write_file", path="a.txt", content="x"), "io_error")

    def test_other_text_is_left_alone(self):
        self.assertFalse(hide_paths(f"{self.work}x", self.work).startswith("."))     # another folder
        self.assertEqual(hide_paths(f"in {self.work}.", self.work), "in ..")
        self.assertEqual(hide_paths("a\\b and C:\\other", self.work), "a\\b and C:\\other")

    def test_a_path_cut_by_the_output_cap_is_not_shown_in_part(self):
        put(self.work / "loud.py", "import os\nfor _ in range(2000):\n    print(os.getcwd())\n")
        for cap in (997, 1000, 1013, 1500):
            tools = MemberTools(self.store, TEAM, limits=Limits(output_bytes=cap))
            out = tools.call("acme", "coder", "run_command", {"argv": ["python", "loud.py"]}).text
            self.assertIn("[output cut:", out)
            body = out.split("\n", 1)[1].rsplit("\n[output cut:", 1)[0]
            self.assertEqual(set(body.split("\n")) - {"", "."}, set(), body[-200:])

    def test_the_prompts_and_options_name_no_machine_path(self):
        gate = CompanyGate(self.store, self.mgr)
        members = {m: MemberSetup(m, member_servers=self.tools.servers) for m in TEAM}
        made = options(self.store, gate, members, budget_usd=1)
        seen = [made.system_prompt, made.cwd, *made.env.values()]
        seen += [a.prompt + a.description for a in made.agents.values()]
        seen += [t.description + json.dumps(t.input_schema) for m in TEAM for t in self.tools.sdk_tools("acme", m)]
        for text in seen:
            self.clean(text)


# ---- Windows process checks ------------------------------------------------------------------

def _kernel32():
    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], ctypes.c_void_p
    k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [ctypes.c_void_p, w.DWORD], w.DWORD
    k.CloseHandle.argtypes, k.CloseHandle.restype = [ctypes.c_void_p], w.BOOL
    return k


def _alive(pid: int) -> bool:
    """False once the process has exited (waiting up to 5 s for it)."""
    k = _kernel32()
    handle = k.OpenProcess(0x00100000 | 0x1000, False, pid)      # synchronize | query limited
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(handle, 5000) != 0
    finally:
        k.CloseHandle(handle)


if __name__ == "__main__":
    unittest.main()
