"""One JSONL event log per run, for a page that replays the run.

The page draws the manager and the members, who is working, who is idle, and the work and results
passing between them. It reads ONE file: this one. UTF-8, LF, one JSON object per line.

Line 1, the header:
    {"v": 1, "kind": "run", "started": <unix seconds>, "company": <id>, "members": [<id>, ..]}
    `members` (optional) is the roster when the log was opened, so a member that never works can
    still be drawn, idle.

Every other line, an event:
    t       seconds since `started`, never going backwards
    kind    one of KINDS
    agent   whose state this is: a member id, "manager" or "user"
    state   one of STATES: what `agent` is doing from this line on
    task    the task id, or null
    text    a short line for people, at most TEXT_MAX characters, one line, cut with CUT
    output  null, or {"path": <relative to the folder holding the log>, "sha256": <64 hex>} when a
            result file was written; the hash is of the file's bytes
    from    with `to`, on a hand-off: who passes the work (or the result) to whom
    to

Writing (EventLog): the file is created once and never rewritten; each line is flushed as it is
written, under a lock. Text is cleaned and bounded again here: control characters become spaces,
anything shaped like a key or an absolute machine path is replaced, and it is cut to TEXT_MAX.

Reading (read_log): the header and every line are checked; a bad version, a malformed line, an
unknown state or kind, `t` going backwards, or an output path that is absolute or climbs out with
".." is refused with LogError. A cut LAST line (a crash in the middle of a write) is dropped and
reported in RunLog.truncated, not refused: everything before it is still a valid run.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable

VERSION = 1
TEXT_MAX = 160
CUT = " [cut]"

#: The whole state vocabulary. A task state of the ledger maps onto it with TASK_STATES.
STATES = {
    "idle": "nothing to do",
    "queued": "a task was handed over and waits for a worker",
    "working": "running a task (a member) or deciding the next step (the manager)",
    "waiting": "waiting for others: the manager for results, the user for the answer",
    "stopping": "asked to stop; the run has not ended yet",
    "done": "the task ended with a result, or the request was answered",
    "failed": "the task or the request ended without a result",
    "cancelled": "the task was cancelled",
}

#: What a line is. A hand-off and a request carry `from` and `to`.
KINDS = {
    "state": "an agent's state changed",
    "handoff": "work or a result passed from one agent to another",
    "request": "the user asked the manager",
    "decision": "the manager decided its next step",
}

#: Ledger task state -> log state.
TASK_STATES = {
    "queued": "queued", "running": "working", "cancelling": "stopping", "succeeded": "done",
    "failed": "failed", "cancelled": "cancelled", "interrupted": "failed",
}

#: The two agents that are roles, not members. The ledger refuses them as member ids.
ROLE_NAMES = ("manager", "user")

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")      # the ledger's member ids
_TASK = re.compile(r"[A-Za-z0-9_-]{1,80}")
_SHA = re.compile(r"[0-9a-f]{64}")
_EVENT_KEYS = ("t", "kind", "agent", "state", "task", "text", "output")
_HEADER_KEYS = {"v", "kind", "started", "company", "members"}

_SECRET = re.compile(
    r"sk-ant-[A-Za-z0-9_-]{8,}|\bsk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|\bghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|\bAKIA[0-9A-Z]{16}\b|\bxox[baprs]-[A-Za-z0-9-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----")
_ABS_PATH = re.compile(
    r"(?<![\w:/.~-])(?:[A-Za-z]:[\\/][^\s\"'<>|]*|\\\\[^\s\"'<>|]+|~[\\/][^\s\"'<>|]*"
    r"|/(?:[\w.-]+/)*[\w.-]+)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")


class LogError(ValueError):
    """A log the page must not replay. `line` is 1-based; 0 means the file as a whole."""

    def __init__(self, line: int, reason: str):
        super().__init__(f"line {line}: {reason}")
        self.line, self.reason = line, reason


def bounded(text: Any) -> str:
    """One clean line of at most TEXT_MAX characters, with keys and absolute paths replaced."""
    text = "" if text is None else str(text)
    text = _CONTROL.sub(" ", text)
    text = _SECRET.sub("[secret]", text)
    text = _ABS_PATH.sub("[path]", text)
    text = " ".join(text.split())
    if len(text) > TEXT_MAX:
        text = text[:TEXT_MAX - len(CUT)].rstrip() + CUT
    return text


class EventLog:
    """The writer. One per run; `path` must not exist yet."""

    def __init__(self, path: str | Path, company: str, clock: Callable[[], float] = time.time,
                 members: list[str] | None = None):
        if not _NAME.fullmatch(company):
            raise ValueError("bad company id")
        self.path, self.company, self.clock = Path(path), company, clock
        self.root = self.path.parent.resolve()
        self.started = float(clock())
        self._lock = threading.Lock()
        self._last_t = 0.0
        self._last_state: dict[str, str] = {}
        header: dict[str, Any] = {"v": VERSION, "kind": "run", "started": self.started, "company": company}
        if members is not None:
            if any(not isinstance(m, str) or not _NAME.fullmatch(m) for m in members):
                raise ValueError("bad member id")
            header["members"] = list(members)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self.path, "xb")        # never over an older run
        self._write(header)

    def emit(self, agent: str, state: str, *, kind: str = "state", task: str | None = None,
             text: Any = "", file: str | Path | None = None, sha256: str | None = None,
             from_: str | None = None, to: str | None = None, at: float | None = None,
             company: str | None = None) -> bool:
        """Append one event. Returns False when nothing was written: another company's event, or an
        `idle` for an agent that is idle already."""
        if company is not None and company != self.company:
            return False
        if state not in STATES or kind not in KINDS:
            raise ValueError("unknown state or kind")
        for name in (agent, from_, to):
            if name is not None and not _agent(name):
                raise ValueError("bad agent name")
        if (from_ is None) != (to is None) or (kind in ("handoff", "request") and from_ is None):
            raise ValueError("a hand-off needs both from and to")
        if task is not None and not _TASK.fullmatch(task):
            raise ValueError("bad task id")
        output = None
        if file is not None and sha256 is not None and _SHA.fullmatch(sha256):
            output = self._relative(file, sha256)
        with self._lock:
            if state == "idle" and self._last_state.get(agent) == "idle":
                return False
            now = self.clock() if at is None else at
            t = max(self._last_t, round(float(now) - self.started, 3))
            event: dict[str, Any] = {"t": t, "kind": kind, "agent": agent, "state": state, "task": task,
                                     "text": bounded(text), "output": output}
            if from_ is not None:
                event["from"], event["to"] = from_, to
            self._write(event)
            self._last_t = t
            self._last_state[agent] = state
            return True

    def _relative(self, file: str | Path, sha256: str) -> dict | None:
        """A result file as a path under the log's folder; None when it lies outside it."""
        try:
            rel = Path(file).resolve().relative_to(self.root)
        except ValueError:
            return None
        return {"path": rel.as_posix(), "sha256": sha256}

    def _write(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
        self._file.write(line.encode("utf-8"))
        self._file.flush()

    def close(self) -> None:
        with self._lock:
            if not self._file.closed:
                self._file.close()

    def __enter__(self) -> "EventLog":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def open_run_log(store, company: str, name: str = "run") -> EventLog:
    """A new log in the company's results folder, on the store's clock, attached to the store.
    Result files lie under that folder, so their paths in the log are relative to it."""
    if not _NAME.fullmatch(name):
        raise ValueError("bad log name")
    log = EventLog(store.results_root / company / f"{name}.jsonl", company, store.clock,
                   members=[m["id"] for m in store.roster(company)])
    store.attach(log)
    return log


@dataclass
class RunLog:
    header: dict
    events: list[dict] = field(default_factory=list)
    #: True when the last line was cut in the middle of a write and was dropped.
    truncated: bool = False


def read_log(path: str | Path) -> RunLog:
    """The header and the events in order, every line checked. Raises LogError."""
    with open(path, "rb") as f:
        data = f.read()
    if not data:
        raise LogError(0, "empty log")
    lines = data.split(b"\n")
    tail = lines.pop()                    # b"" when the file ends with a newline
    if not lines:
        raise LogError(1, "no complete header")
    header = _header(_parse(lines[0], 1))
    log = RunLog(header)
    last_t = 0.0
    for number, raw in enumerate(lines[1:], start=2):
        event = _event(_parse(raw, number), number, last_t)
        last_t = event["t"]
        log.events.append(event)
    if tail:
        try:
            log.events.append(_event(_parse(tail, len(lines) + 1), len(lines) + 1, last_t))
        except LogError:
            log.truncated = True
    return log


def _parse(raw: bytes, number: int) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_twins, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError) as error:
        raise LogError(number, f"malformed line ({type(error).__name__})") from None
    if not isinstance(obj, dict):
        raise LogError(number, "not an object")
    return obj


def _no_twins(pairs: list) -> dict:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("a key appears twice")
    return dict(pairs)


def _no_constant(name: str):
    raise ValueError(f"{name} is not a number here")


def _header(obj: dict) -> dict:
    if obj.get("v") != VERSION or isinstance(obj.get("v"), bool):
        raise LogError(1, f"unsupported version {obj.get('v')!r}")
    if obj.get("kind") != "run" or set(obj) - _HEADER_KEYS:
        raise LogError(1, "not a run header")
    if not _number(obj.get("started")) or obj["started"] < 0:
        raise LogError(1, "bad started")
    if not isinstance(obj.get("company"), str) or not _NAME.fullmatch(obj["company"]):
        raise LogError(1, "bad company")
    members = obj.get("members", [])
    if not isinstance(members, list) or not all(isinstance(m, str) and _NAME.fullmatch(m) for m in members):
        raise LogError(1, "bad members")
    return obj


def _event(obj: dict, n: int, last_t: float) -> dict:
    missing = [k for k in _EVENT_KEYS if k not in obj]
    if missing:
        raise LogError(n, "missing " + ", ".join(missing))
    if set(obj) - {*_EVENT_KEYS, "from", "to"}:
        raise LogError(n, "unknown field")
    if not _number(obj["t"]) or obj["t"] < 0:
        raise LogError(n, "bad t")
    if obj["t"] < last_t:
        raise LogError(n, "t goes backwards")
    if obj["kind"] not in KINDS:
        raise LogError(n, f"unknown kind {obj['kind']!r}")
    if obj["state"] not in STATES:
        raise LogError(n, f"unknown state {obj['state']!r}")
    if not _agent(obj["agent"]):
        raise LogError(n, "bad agent")
    if obj["task"] is not None and not (isinstance(obj["task"], str) and _TASK.fullmatch(obj["task"])):
        raise LogError(n, "bad task")
    text = obj["text"]
    if not isinstance(text, str) or len(text) > TEXT_MAX or _CONTROL.search(text):
        raise LogError(n, "bad text")
    if ("from" in obj) != ("to" in obj) or (obj["kind"] in ("handoff", "request") and "from" not in obj):
        raise LogError(n, "a hand-off needs both from and to")
    if "from" in obj and not (_agent(obj["from"]) and _agent(obj["to"])):
        raise LogError(n, "bad from or to")
    if obj["output"] is not None:
        _output(obj["output"], n)
    return obj


def _output(out: Any, n: int) -> None:
    if not isinstance(out, dict) or set(out) != {"path", "sha256"}:
        raise LogError(n, "bad output")
    if not isinstance(out["sha256"], str) or not _SHA.fullmatch(out["sha256"]):
        raise LogError(n, "bad output hash")
    path = out["path"]
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        raise LogError(n, "bad output path")
    if PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute() or PureWindowsPath(path).drive:
        raise LogError(n, "absolute output path")
    if ".." in PurePosixPath(path).parts:
        raise LogError(n, "output path climbs out with ..")


def _agent(name: Any) -> bool:
    return isinstance(name, str) and (name in ROLE_NAMES or bool(_NAME.fullmatch(name)))


def _number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
