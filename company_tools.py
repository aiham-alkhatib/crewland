"""Guarded tools for members: one work folder per job, and four tools on it.

    list_dir     the entries of a folder inside the work folder
    read_file    a file's text, cut at a size cap
    write_file   a file's bytes as given (LF stays LF), refused over a size cap
    run_command  one of a few Python command shapes, never a shell string

Which member gets which tools comes from ROLES (a role -> its tools) and the owner's team table
(a member -> its role). A member not in the team gets no tools at all.

How the tools reach a member (from the installed claude-agent-sdk, see company_sdk):
    * An in-process tool is made with `tool(...)` and served by `create_sdk_mcp_server(...)`, a
      config of type "sdk" that holds a live Python object.
    * The SDK serves only the in-process servers of the TOP-LEVEL options (it collects them from
      `options.mcp_servers`); an agent definition is sent to the engine as JSON, so it cannot carry
      one. So each member gets its OWN server ("work-<member>"), lifted to the session by
      company_sdk.options; the server's handlers are bound to that member in Python, the member's
      definition lists only its server, and a PreToolUse hook (which sees `agent_type`) refuses
      any other caller, the manager included.
    * The handler gets only the tool's arguments, no caller: that is why the identity is bound in
      the closure and never read from the arguments.

Every call first checks the store: the member must hold a running task that is not past its
deadline. A call on a live task renews its lease (a heartbeat: the member is plainly working). A
cancelled, stopping or expired task gets a refusal and the tool does nothing. A command
that is running when its task is cancelled is killed. Every call, refused or not, is one bounded
line on the member in the run log; written content is never logged, only its size.

No machine path reaches a member: every answer goes through `hide_paths`, which shows the work
folder as relative paths, the interpreter as "python" and the folders around them as "[path]". A
system error is answered with a code, never its message.

Paths: relative, "/" or "\\" between parts, plain ASCII names. Refused: absolute paths, "..",
anything with ":" (drive letters, alternate data streams), UNC paths, reserved Windows names (CON,
NUL, COM1, ...), names ending in a dot or a space, over-long paths, and any symlink, junction or
other reparse point on the way. The path is resolved and checked to lie inside the folder, and
checked again once the file is open (same file, one link only). Writes go to a fresh temp file
that then replaces the target, so a link planted at the target is replaced, never written through.

run_command: argv[0] must be "python" and is replaced by the interpreter running this kernel
(sys.executable). Allowed shapes:
    python -m unittest [discover] [-v -q -f -b --locals] [-s DIR -t DIR -p PATTERN -k PATTERN]
                       [test names whose module or file is in the work folder]
    python -m py_compile FILE.py ...       (files in the work folder)
    python FILE.py [ARGS]                  (a file in the work folder)
It runs with shell=False, no stdin, cwd = the work folder, a scrubbed environment (PATH = the
interpreter's folder, SYSTEMROOT, TEMP/TMP inside the work folder; no keys, tokens, proxies or
profile folders), a wall-clock timeout, and a cap on the output kept. On Windows the process starts
suspended inside a Job Object (kill on close, a memory cap, a process-count cap, no clipboard or
desktop access) and only then runs, so its children cannot start outside the job; the whole job
is killed on timeout, on cancel, and when the command ends.

NOT enforced, plainly:
    * run_command is NOT a sandbox. The allow-list fixes the entry point, not what the code does:
      a script or a test written by the coder runs as the owner's Windows user. It can read and
      write any file that user can, outside the work folder too, and open network connections.
      Removing proxy variables does not block the network; per-process network blocking on
      Windows needs a firewall rule or admin rights, which this module does not have. So the
      roles with run_command (coder, tester) are roles for trusted work on the owner's own
      machine. Real isolation needs a separate low-rights account, a low-integrity token, a VM
      or a container.
    * CPU: only the wall-clock timeout. Disk: write_file caps one file, not the folder; a command
      can fill the disk.
    * The path checks guard the file tools against a model's arguments. They are not a boundary
      against code run by run_command, which could change the folder while a check runs.
On other systems the process group is killed instead of a job, with no memory or process cap.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from company_log import ROLE_NAMES, TASK_STATES
from company_store import RESERVED, SAFE_ID, CompanyStore, Identity, Refused

#: The manager prompts' one line on what members can do.
TOOLS_LINE = ("Members have only the tools they were given: at most listing, reading and writing files in "
              "this job's work folder and running Python tests or scripts there; no shell, no web tool, "
              "nothing that sends, publishes or pays. Each member's line says what its tools let it do: "
              "give it only work they allow. A member that cannot write files answers in text; to "
              "save that text, brief a member that can write.")

TOOLS = ("list_dir", "read_file", "write_file", "run_command")
READ = ("list_dir", "read_file")
ROLES = {
    "researcher": READ,
    "coder": (*READ, "write_file", "run_command"),
    "reviewer": READ,
    "tester": (*READ, "run_command"),
    "docs": (*READ, "write_file"),
    "packer": (*READ, "write_file"),
    # the Design department
    "designer": (*READ, "write_file"),
    "illustrator": (*READ, "write_file"),
    "critic": READ,
}

_CAN = {"list_dir": "list", "read_file": "read", "write_file": "write"}


def able(tools: tuple[str, ...]) -> str:
    """What a set of tools lets a member do, in words for the manager's roster."""
    files = [_CAN[t] for t in TOOLS if t in _CAN and t in tools]
    said = [f"can {', '.join(files[:-1])} and {files[-1]} files" if len(files) > 1
            else f"can {files[0]} files" if files else "has no file tools"]
    if "run_command" in tools:
        said.append("run Python tests and scripts")
    if "write_file" not in tools:
        said.append("cannot write files")
    return "; ".join(said)


@dataclass(frozen=True)
class Limits:
    read_bytes: int = 200_000
    write_bytes: int = 200_000
    list_entries: int = 500
    run_seconds: float = 60.0
    output_bytes: int = 20_000
    memory_bytes: int = 1 << 30       # the whole job, Windows only
    processes: int = 16               # at once in the job, Windows only


@dataclass(frozen=True)
class Result:
    ok: bool
    text: str


MAX_REL = 200                 # characters of a relative path
MAX_ABS = 240                 # characters of the full path; Windows' classic limit is 260
MAX_ARGS = 32
MAX_ARG = 300
_PART = re.compile(r"[A-Za-z0-9._-][A-Za-z0-9._ -]{0,99}")
_KEY = re.compile(r"[A-Za-z0-9_-]{1,80}")
_RESERVED = RESERVED | {"conin$", "conout$", "clock$"}
_REPARSE = 0x400              # FILE_ATTRIBUTE_REPARSE_POINT: symlinks, junctions, mount points
_FLAGS = {"-v", "-q", "-f", "-b", "--locals"}
_PATTERN = re.compile(r"[A-Za-z0-9_*?.-]{1,80}")
_DOTTED = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class MemberTools:
    """The toolset of one store. `team`: member id -> role (a key of ROLES).
    `scope`: "request" gives the members of one user request a shared folder (a coder writes, a
    tester runs, a reviewer reads the same files); "task" gives every task its own."""

    def __init__(self, store: CompanyStore, team: dict[str, str], limits: Limits = Limits(),
                 scope: str = "request"):
        if any(role not in ROLES for role in team.values()) or scope not in ("request", "task"):
            raise ValueError("unknown role or scope")
        if any(not isinstance(m, str) or m.strip().lower() in ROLE_NAMES for m in team):
            raise Refused("reserved_member_id")
        self.store, self.team, self.limits, self.scope = store, dict(team), limits, scope

    def tools_of(self, member: str) -> tuple[str, ...]:
        return ROLES.get(self.team.get(member, ""), ())

    # ---- one call ------------------------------------------------------------------------------

    def call(self, company: str, member: str, tool: str, args: Any) -> Result:
        task = self.store.active_task(company, member)
        try:
            if tool not in self.tools_of(member):
                raise Refused("tool_not_allowed")
            self._live(task)
            self._beat(company, member, task)
            if not isinstance(args, dict):
                raise Refused("bad_args")
            root = self.folder(company, task)
            text, say, ok = getattr(self, f"_{tool}")(root, args, lambda: self._still(company, member, task))
            self._beat(company, member, task)
        except Refused as refused:
            self._say(company, member, task, f"{tool} refused: {refused.code}")
            return Result(False, f"refused: {refused.code}")
        except OSError:             # its message carries the full path
            self._say(company, member, task, f"{tool} refused: io_error")
            return Result(False, "refused: io_error")
        self._say(company, member, task, say)
        return Result(ok, hide_paths(text, root, self.store.results_root))

    def _live(self, task: dict | None) -> None:
        if task is None:
            raise Refused("no_running_task")
        if task["state"] != "running":
            raise Refused("task_stopping")
        if self.store.clock() >= task["deadline"]:
            raise Refused("task_expired")

    def _beat(self, company: str, member: str, task: dict) -> None:
        """A tool call proves the member is alive, so it renews the task's lease like a heartbeat.
        It never revives a task: a stopping or ended task is not renewed."""
        self.store.heartbeat(Identity(company, member), task["id"], task["attempt"])

    def _still(self, company: str, member: str, task: dict) -> bool:
        now = self.store.active_task(company, member)
        try:
            self._live(now)
        except Refused:
            return False
        return now["id"] == task["id"]

    def _say(self, company: str, member: str, task: dict | None, text: str) -> None:
        state = TASK_STATES.get(task["state"], "working") if task else "idle"
        self.store.note(company, member, state, task=task["id"] if task else None, text=text)

    def folder(self, company: str, task: dict) -> Path:
        """The job's work folder, made on first use: results/<company>/work/<request or task>/."""
        key = task["user_request"] if self.scope == "request" and task.get("user_request") else task["id"]
        if not SAFE_ID.fullmatch(company) or not isinstance(key, str) or not _KEY.fullmatch(key):
            raise Refused("bad_folder")
        root = self.store.results_root / company / "work" / key
        root.mkdir(parents=True, exist_ok=True)
        if _is_link(str(root)):
            raise Refused("link")
        real = Path(os.path.realpath(root))
        if not real.is_relative_to(Path(os.path.realpath(self.store.results_root))):
            raise Refused("outside")
        return real

    # ---- the tools -----------------------------------------------------------------------------

    # Each tool returns (text for the member, a line for the run log, whether it went well).

    def _list_dir(self, root: Path, args: dict, still) -> tuple[str, str, bool]:
        _keys(args, required=(), optional=("path",))
        parts = _parts(args.get("path", "."))
        path = _inside(root, parts)
        if not os.path.isdir(path):
            raise Refused("not_a_folder")
        lines = []
        with os.scandir(path) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if entry.name.startswith(TEMP_PREFIX) and entry.is_dir(follow_symlinks=False):
                    continue        # a running command's temp folder, removed when it ends
                if len(lines) >= self.limits.list_entries:
                    lines.append(f"[cut at {self.limits.list_entries} entries]")
                    break
                if _is_link(entry.path):
                    lines.append(f"link {entry.name}")
                elif entry.is_dir(follow_symlinks=False):
                    lines.append(f"dir  {entry.name}/")
                else:
                    lines.append(f"file {entry.name} {entry.stat(follow_symlinks=False).st_size}")
        rel = "/".join(parts) or "."
        return "\n".join(lines) or "(empty)", f"list_dir {rel} ({len(lines)} entries)", True

    def _read_file(self, root: Path, args: dict, still) -> tuple[str, str, bool]:
        _keys(args, required=("path",))
        parts = _parts(args["path"], need_name=True)
        data, size = _read(root, parts, self.limits.read_bytes)
        text = data.decode("utf-8", "replace")
        if size > len(data):
            text += f"\n[cut: {size} bytes, the first {len(data)} shown]"
        return text, f"read_file {'/'.join(parts)} ({size} bytes)", True

    def _write_file(self, root: Path, args: dict, still) -> tuple[str, str, bool]:
        _keys(args, required=("path", "content"))
        parts = _parts(args["path"], need_name=True)
        if not isinstance(args["content"], str):
            raise Refused("bad_args")
        data = args["content"].encode("utf-8")
        if len(data) > self.limits.write_bytes:
            raise Refused("too_large")
        _write(root, parts, data)
        rel = "/".join(parts)
        return f"wrote {rel} ({len(data)} bytes)", f"write_file {rel} ({len(data)} bytes)", True

    def _run_command(self, root: Path, args: dict, still) -> tuple[str, str, bool]:
        _keys(args, required=("argv",))
        argv = _command(root, args["argv"])
        out = run(argv, root, self.limits, still, self.store.results_root)
        ended = out.split("\n", 1)[0]
        return out, f"run_command {' '.join(argv)}: {ended}", ended.startswith("exit ")

    # ---- the SDK side --------------------------------------------------------------------------

    def sdk_tools(self, company: str, member: str) -> list:
        """The member's tools as claude-agent-sdk in-process tools, each bound to this member."""
        from claude_agent_sdk import tool

        return [tool(name, DESCRIPTIONS[name], SCHEMAS[name])(self._handler(company, member, name))
                for name in self.tools_of(member)]

    def servers(self, company: str, member: str) -> dict[str, dict]:
        """MemberSetup.member_servers: one in-process server holding this member's tools only."""
        made = self.sdk_tools(company, member)
        if not made:
            return {}
        from claude_agent_sdk import create_sdk_mcp_server

        name = f"work-{member}"
        return {name: create_sdk_mcp_server(name, tools=made)}

    def _handler(self, company: str, member: str, name: str):
        async def handle(args: dict) -> dict:
            import anyio

            # A command blocks for up to its timeout: off the event loop, so hooks and the other
            # members keep running.
            result = await anyio.to_thread.run_sync(self.call, company, member, name, args)
            return {"content": [{"type": "text", "text": result.text}], "is_error": not result.ok}
        return handle


DESCRIPTIONS = {
    "list_dir": "List a folder of your work folder (default: its top). Paths are relative, parts "
                "split by /.",
    "read_file": "Read a text file of your work folder. Long files are cut.",
    "write_file": "Write a whole text file in your work folder, as given. Folders are made as needed.",
    "run_command": "Run one command in your work folder, as a list of words. Allowed: "
                   "python -m unittest [discover] [-v] [-s DIR] [-p PATTERN] [-k PATTERN] [names]; "
                   "python -m py_compile FILE.py; python FILE.py [ARGS]. No shell, no stdin, a timeout.",
}
_PATH = {"type": "string", "maxLength": MAX_REL}
SCHEMAS = {
    "list_dir": {"type": "object", "properties": {"path": _PATH}, "additionalProperties": False},
    "read_file": {"type": "object", "properties": {"path": _PATH}, "required": ["path"],
                  "additionalProperties": False},
    "write_file": {"type": "object", "properties": {"path": _PATH, "content": {"type": "string"}},
                   "required": ["path", "content"], "additionalProperties": False},
    "run_command": {"type": "object", "properties": {"argv": {
        "type": "array", "items": {"type": "string", "maxLength": MAX_ARG}, "minItems": 2,
        "maxItems": MAX_ARGS}}, "required": ["argv"], "additionalProperties": False},
}


# ---- paths -------------------------------------------------------------------------------------

def _keys(args: dict, required: tuple, optional: tuple = ()) -> None:
    if any(k not in args for k in required) or set(args) - {*required, *optional}:
        raise Refused("bad_args")


def _parts(rel: Any, need_name: bool = False) -> list[str]:
    """A relative path -> its checked parts. Lexical checks only; `_inside` checks the disk."""
    if not isinstance(rel, str) or not rel:
        raise Refused("bad_path")
    if len(rel) > MAX_REL:
        raise Refused("path_too_long")
    if _CONTROL.search(rel):
        raise Refused("bad_path")
    if ":" in rel:
        raise Refused("drive_or_stream")
    if rel[0] in "/\\":
        raise Refused("absolute")
    parts = [p for p in re.split(r"[\\/]+", rel) if p not in ("", ".")]
    for part in parts:
        if part == "..":
            raise Refused("climbs_out")
        if part.split(".")[0].rstrip(" ").lower() in _RESERVED:
            raise Refused("reserved_name")
        if not _PART.fullmatch(part) or part[-1] in ". ":
            raise Refused("bad_name")
    if need_name and not parts:
        raise Refused("bad_path")
    return parts


def _is_link(path: str) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def _inside(root: Path, parts: list[str]) -> str:
    """The full path of `parts` under `root`: no link on the way, and inside once resolved."""
    path = root.joinpath(*parts)
    if len(str(path)) > MAX_ABS:
        raise Refused("path_too_long")
    current = root
    for part in [None, *parts]:
        current = current / part if part else current
        if _is_link(str(current)):
            raise Refused("link")
    if not Path(os.path.realpath(path)).is_relative_to(root):
        raise Refused("outside")
    return str(path)


_O = getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)


def _read(root: Path, parts: list[str], cap: int) -> tuple[bytes, int]:
    path = _inside(root, parts)
    try:
        fd = os.open(path, os.O_RDONLY | _O)
    except FileNotFoundError:
        raise Refused("not_found") from None
    except OSError:
        raise Refused("not_a_file") from None
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise Refused("not_a_file")
        if opened.st_nlink != 1:
            raise Refused("hard_link")       # the same bytes may live outside the folder
        now = os.stat(_inside(root, parts))   # checked again, now that it is open
        if (now.st_ino, now.st_dev) != (opened.st_ino, opened.st_dev):
            raise Refused("changed")
        chunks, got = [], 0
        while got <= cap:
            chunk = os.read(fd, min(65536, cap + 1 - got))
            if not chunk:
                break
            chunks.append(chunk)
            got += len(chunk)
        data = b"".join(chunks)
        return data[:cap], max(opened.st_size, len(data))
    finally:
        os.close(fd)


def _write(root: Path, parts: list[str], data: bytes) -> None:
    folder = root
    for part in parts[:-1]:
        folder = folder / part
        try:
            os.mkdir(folder)
        except FileExistsError:
            pass
        _inside(root, folder.relative_to(root).parts)
        if not os.path.isdir(folder):
            raise Refused("not_a_folder")
    target = _inside(root, parts)
    if os.path.isdir(target):
        raise Refused("not_a_file")
    temp = folder / f".w{secrets.token_hex(4)}.part"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O, 0o644)   # new: never a link
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)
    try:
        _inside(root, parts)                 # checked again before the swap
        os.replace(temp, target)
    except BaseException:
        os.unlink(temp)
        raise


# ---- what a member may see ---------------------------------------------------------------------

def hide_paths(text: str, root: Path, results_root: Path | None = None) -> str:
    """`text` without this machine's paths. Under the work folder: "sub/file.py", the folder itself
    ".". The interpreter and its folders: "python". The results and home folders: "[path]".
    Matches either slash, doubled backslashes (a repr) and, on Windows, any letter case."""
    hidden: dict[str, str] = {}

    def add(path: Any, shown: str) -> None:
        for spelled in (os.path.abspath(path), os.path.realpath(path)):
            # Too near the top to name anyone, and replacing it would mangle ordinary text.
            if len(Path(spelled).parts) >= (2 if os.name == "nt" else 3):
                hidden.setdefault(spelled, shown)

    add(root, ".")
    if results_root is not None:
        try:        # the folder as configured, should it differ from where it resolves
            add(Path(results_root) / Path(root).relative_to(os.path.realpath(results_root)), ".")
        except ValueError:
            pass
        add(results_root, "[path]")
    for exe in (sys.executable, getattr(sys, "_base_executable", None)):
        if exe:
            add(exe, "python")
            add(os.path.dirname(exe), "python")
    for prefix in (sys.prefix, sys.exec_prefix, sys.base_prefix, sys.base_exec_prefix):
        add(prefix, "python")
    add(os.path.expanduser("~"), "[path]")
    for path in sorted(hidden, key=len, reverse=True):          # the longest first
        pattern = (r"[\\/]+".join(re.escape(p) for p in re.split(r"[\\/]+", path))
                   + r"(?![A-Za-z0-9_~-]|\.[A-Za-z0-9])((?:[\\/]+[A-Za-z0-9._~-]+)*)")
        text = re.sub(pattern, lambda m, shown=hidden[path]: _shown(shown, m.group(1)), text,
                      flags=re.IGNORECASE if os.name == "nt" else 0)
    return text


def _shown(shown: str, tail: str) -> str:
    """What stands for a hidden folder and the names that followed it."""
    rest = "/".join(p for p in re.split(r"[\\/]+", tail) if p)
    if not rest:
        return shown
    return rest if shown == "." else f"{shown}/{rest}"


# ---- commands ----------------------------------------------------------------------------------

def _command(root: Path, argv: Any) -> list[str]:
    """The model's argv -> the argv that runs, or a refusal. Paths come back relative and clean."""
    if (not isinstance(argv, list) or not 2 <= len(argv) <= MAX_ARGS
            or any(not isinstance(a, str) or not a or len(a) > MAX_ARG or _CONTROL.search(a) for a in argv)):
        raise Refused("bad_argv")
    if argv[0] != "python":
        raise Refused("not_allowed")
    if argv[1] == "-m" and len(argv) >= 3 and argv[2] == "unittest":
        return ["python", "-m", "unittest", *_unittest(root, argv[3:])]
    if argv[1] == "-m" and len(argv) >= 4 and argv[2] == "py_compile":
        return ["python", "-m", "py_compile", *[_py_file(root, a) for a in argv[3:]]]
    if not argv[1].startswith("-"):
        return ["python", _py_file(root, argv[1]), *argv[2:]]
    raise Refused("not_allowed")


def _py_file(root: Path, rel: str) -> str:
    parts = _parts(rel, need_name=True)
    if not parts[-1].endswith(".py"):
        raise Refused("not_allowed")
    if not os.path.isfile(_inside(root, parts)):
        raise Refused("not_found")
    return "/".join(parts)


def _folder_arg(root: Path, rel: str) -> str:
    parts = _parts(rel)
    if not os.path.isdir(_inside(root, parts)):
        raise Refused("not_found")
    return "/".join(parts) or "."


def _unittest(root: Path, rest: list[str]) -> list[str]:
    discover = bool(rest) and rest[0] == "discover"
    out, i = (["discover"], 1) if discover else ([], 0)
    while i < len(rest):
        word = rest[i]
        value = rest[i + 1] if i + 1 < len(rest) else None
        if word in _FLAGS:
            out.append(word)
        elif word in ("-s", "-t") and discover and value is not None:
            out += [word, _folder_arg(root, value)]
            i += 1
        elif word in ("-p", "-k") and value is not None and _PATTERN.fullmatch(value) and (discover or word == "-k"):
            out += [word, value]
            i += 1
        elif not discover and not word.startswith("-"):
            out.append(_test_name(root, word))
        else:
            raise Refused("not_allowed")
        i += 1
    return out


def _test_name(root: Path, word: str) -> str:
    """A test file in the folder, or a dotted name whose module or package is in the folder."""
    if word.endswith(".py") or "/" in word or "\\" in word:
        return _py_file(root, word)
    if not _DOTTED.fullmatch(word):
        raise Refused("not_allowed")
    first = word.split(".")[0]
    if not (os.path.isfile(_inside(root, _parts(first + ".py"))) or os.path.isdir(_inside(root, _parts(first)))):
        raise Refused("not_found")
    return word


#: A command's own temp folder inside the work folder, gone when the command ends; list_dir skips it.
TEMP_PREFIX = ".tmp-"


def scrubbed_env(root: Path, temp: Path | None = None) -> dict[str, str]:
    """What Python needs to start, and nothing else: no keys, tokens, proxies or profile folders."""
    temp = str(temp if temp is not None else root / ".tmp")
    env = {"PATH": os.path.dirname(sys.executable), "TEMP": temp, "TMP": temp}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    else:
        env["TMPDIR"] = temp
    return env


#: Output kept past the cap, so a path cut in two is never shown: longer than any spelled path.
_SPARE = 2000


def run(argv: list[str], root: Path, limits: Limits, still: Callable[[], bool] = lambda: True,
        results_root: Path | None = None) -> str:
    """Run a checked argv. The text starts with how it ended: "exit N", "timeout: ..." or "stopped: ...".
    Its output is cleaned by `hide_paths`."""
    # -E: no PYTHON* variables, -s: no user site folder, -B: no .pyc files, utf8 for the output.
    cmd = [sys.executable, "-E", "-s", "-B", "-X", "utf8", *argv[1:]]
    # One per command, so two commands at once in one folder never share or remove each other's.
    temp = root / f"{TEMP_PREFIX}{secrets.token_hex(4)}"
    temp.mkdir()
    try:
        return _run(cmd, root, limits, still, results_root, temp)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def _run(cmd: list[str], root: Path, limits: Limits, still: Callable[[], bool], results_root: Path | None,
         temp: Path) -> str:
    tree = _Tree(limits)
    proc = tree.start(cmd, str(root), scrubbed_env(root, temp))
    box: dict = {}
    reader = threading.Thread(target=_drain, args=(proc.stdout, limits.output_bytes + _SPARE, box), daemon=True)
    reader.start()
    ended, start, checked = None, time.monotonic(), time.monotonic()
    try:
        while True:
            try:
                proc.wait(timeout=0.2)
                ended = f"exit {proc.returncode}"
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            if now - start >= limits.run_seconds:
                ended = f"timeout: killed after {limits.run_seconds:g} s, with every process it started"
                break
            if now - checked >= 1.0:
                checked = now
                if not still():
                    ended = "stopped: the task was cancelled; every process it started was killed"
                    break
    finally:
        tree.kill()             # also what a finished command left running
        proc.wait()
        reader.join(10)
        proc.stdout.close()
        tree.close()
    data, total = box.get("data", b""), box.get("total", 0)
    text = hide_paths(data.decode("utf-8", "replace"), root, results_root).replace("\r\n", "\n")
    kept = text.encode("utf-8")
    end = limits.output_bytes
    if total > len(data):               # the end of what was read may be half a path
        end = max(0, min(end, len(kept) - _SPARE))
    if total > len(data) or len(kept) > end:
        text = kept[:end].decode("utf-8", "ignore")
        text += f"\n[output cut: {total} bytes, the first {min(end, len(kept))} shown]"
    return f"{ended}\n{text}" if text else ended


def _drain(stream, cap: int, box: dict) -> None:
    """Keep the first `cap` bytes and read the rest away, so a chatty process never blocks."""
    kept, total = bytearray(), 0
    try:
        while chunk := stream.read1(65536):
            total += len(chunk)
            if len(kept) < cap:
                kept += chunk[:cap - len(kept)]
    except (OSError, ValueError):
        pass
    box["data"], box["total"] = bytes(kept), total


class _Tree:
    """A process and everything it starts. Windows: a Job Object the process is put in while it is
    still suspended. Elsewhere: a process group."""

    def __init__(self, limits: Limits):
        self.limits, self.job, self.proc = limits, None, None

    def start(self, cmd: list[str], cwd: str, env: dict) -> subprocess.Popen:
        common = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT, shell=False, close_fds=True)
        if os.name != "nt":
            self.proc = subprocess.Popen(cmd, start_new_session=True, **common)
            return self.proc
        self.job = _win.job(self.limits)
        try:
            self.proc = subprocess.Popen(cmd, creationflags=_win.CREATE_SUSPENDED | _win.CREATE_NO_WINDOW,
                                         **common)
        except BaseException:
            _win.close(self.job)
            raise
        try:
            _win.assign(self.job, self.proc.pid)
            _win.resume(self.proc.pid)
        except BaseException:
            self.proc.kill()
            self.kill()
            self.proc.wait()
            self.close()
            raise
        return self.proc

    def kill(self) -> None:
        if self.job is not None:
            _win.terminate(self.job)
        elif self.proc is not None:
            import signal
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def close(self) -> None:
        if self.job is not None:
            _win.close(self.job)
            self.job = None


class _Win:
    """The few kernel32 calls the job needs, through ctypes."""
    CREATE_SUSPENDED = 0x00000004
    CREATE_NO_WINDOW = 0x08000000

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        self.ctypes = ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        H = ctypes.c_void_p

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        class Thread(ctypes.Structure):
            _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ThreadID", w.DWORD),
                        ("th32OwnerProcessID", w.DWORD), ("tpBasePri", w.LONG), ("tpDeltaPri", w.LONG),
                        ("dwFlags", w.DWORD)]

        self.Extended, self.Thread = Extended, Thread
        for name, args, res in (
                ("CreateJobObjectW", [H, w.LPCWSTR], H),
                ("SetInformationJobObject", [H, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
                ("AssignProcessToJobObject", [H, H], w.BOOL),
                ("TerminateJobObject", [H, w.UINT], w.BOOL),
                ("CloseHandle", [H], w.BOOL),
                ("OpenProcess", [w.DWORD, w.BOOL, w.DWORD], H),
                ("OpenThread", [w.DWORD, w.BOOL, w.DWORD], H),
                ("ResumeThread", [H], w.DWORD),
                ("CreateToolhelp32Snapshot", [w.DWORD, w.DWORD], H),
                ("Thread32First", [H, ctypes.POINTER(Thread)], w.BOOL),
                ("Thread32Next", [H, ctypes.POINTER(Thread)], w.BOOL)):
            fn = getattr(k, name)
            fn.argtypes, fn.restype = args, res
        self.k = k

    def _fail(self, what: str):
        raise OSError(self.ctypes.get_last_error(), f"{what} failed")

    def job(self, limits: Limits):
        ctypes = self.ctypes
        job = self.k.CreateJobObjectW(None, None)
        if not job:
            self._fail("CreateJobObjectW")
        info = self.Extended()
        # kill on close | die on unhandled exception | active process cap | job memory cap
        info.Basic.LimitFlags = 0x2000 | 0x400 | 0x8 | 0x200
        info.Basic.ActiveProcessLimit = limits.processes
        info.JobMemoryLimit = limits.memory_bytes
        ui = ctypes.c_uint32(0xFF)    # no clipboard, desktops, atoms, system settings or log-off
        if not (self.k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
                and self.k.SetInformationJobObject(job, 4, ctypes.byref(ui), ctypes.sizeof(ui))):
            self.close(job)
            self._fail("SetInformationJobObject")
        return job

    def assign(self, job, pid: int) -> None:
        process = self.k.OpenProcess(0x0100 | 0x0001, False, pid)    # set quota | terminate
        if not process:
            self._fail("OpenProcess")
        try:
            if not self.k.AssignProcessToJobObject(job, process):
                self._fail("AssignProcessToJobObject")
        finally:
            self.k.CloseHandle(process)

    def resume(self, pid: int) -> None:
        """Resume the threads of a process started suspended (subprocess keeps no thread handle)."""
        snap = self.k.CreateToolhelp32Snapshot(0x4, 0)           # TH32CS_SNAPTHREAD
        if not snap or snap == self.ctypes.c_void_p(-1).value:
            self._fail("CreateToolhelp32Snapshot")
        resumed = 0
        try:
            entry = self.Thread()
            entry.dwSize = self.ctypes.sizeof(entry)
            more = self.k.Thread32First(snap, self.ctypes.byref(entry))
            while more:
                if entry.th32OwnerProcessID == pid:
                    thread = self.k.OpenThread(0x0002, False, entry.th32ThreadID)   # suspend/resume
                    if thread:
                        if self.k.ResumeThread(thread) != 0xFFFFFFFF:
                            resumed += 1
                        self.k.CloseHandle(thread)
                more = self.k.Thread32Next(snap, self.ctypes.byref(entry))
        finally:
            self.k.CloseHandle(snap)
        if not resumed:
            self._fail("ResumeThread")

    def terminate(self, job) -> None:
        self.k.TerminateJobObject(job, 1)

    def close(self, job) -> None:
        self.k.CloseHandle(job)


_win = _Win() if os.name == "nt" else None
