#!/usr/bin/env python3
"""rex-status-board: write Markdown status boards of every Rex tab across hosts.

One run reads each configured Rex server through Rex's API (the same program
status rexboard shows), reads the lanes' asks files and wait/blocked markers,
and writes one board per configured board file. It makes no model calls. A
systemd user timer runs it every 15 minutes (see docs/rex-status-board.md).

Config: JSON at $XDG_CONFIG_HOME/rex-status-board/config.json (default
~/.config/...), or --config PATH. Template:
config/rex-status-board/config.example.json. Hosts, paths and board names live
only in that local file.

States (one per tab):
  Blocked          Rex reports `error`, an open <id>.BLOCKED marker names the
                   tab, or the tab's last message starts with "BLOCKED".
  Waiting on Noah  Rex reports `blocked` (a real prompt: a question, permission
                   or sign-in), or an open row in a lane _asks.md is from this
                   tab. Nothing else: the tab's text is not read for asks.
  Working          Rex reports `working`, or subagents report working.
  Stalled          Working, or holding an open task, with no change for
                   `stall_hours` (default 2).
  Idle             Anything else.
  Stale            Idle with no activity for `stale_hours` (default 48): listed
                   apart from the main table.
  Handoff due is a flag on top of the state: context above
  `handoff_context_pct` (default 70).

Hosts on a status-only board are asked for nothing but session and tab labels,
each block's program status and, for a block with no status, the name of its
foreground program. Their screens and titles are never requested. A screen is
read only from a block whose Rex host id is the `host_id` pinned for a
capture host in the config, so a misconfigured or aliased server can't make
the board read another machine's screens. Rex's error text is never shown or
logged, only which call failed.

Every rex call passes --autostart=false: a run never starts a Rex server.

Exit codes: 0 ran (boards written or unchanged), 1 a board could not be
written or the config is invalid, 2 bad usage, 3 another run holds the lock.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import dataclasses
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "rex-status-board" / "config.json"


DEFAULT_STATE_DIR = Path.home() / ".local/state/board"
LOG_MAX_BYTES = 1_000_000
STATE_KEEP_DAYS = 7
MARKER_READ_BYTES = 4096
STATE_VERSION = 2   # bump when the screen hash changes, so old hashes aren't read as changes

STATE_BLOCKED = "Blocked"
PROMPT_KINDS = {"question": "a question", "permission": "a permission prompt", "auth": "a sign-in"}
STATE_WAITING = "Waiting on Noah"
STATE_WORKING = "Working"
STATE_STALLED = "Stalled"
STATE_SCHEDULED = "Scheduled"
STATE_IDLE = "Idle"
STATE_STALE = "Stale"
STATE_OFFLINE = "offline"
STATE_UNREAD = "not read"
STATE_ORDER = {STATE_BLOCKED: 0, STATE_WAITING: 1, STATE_STALLED: 2, STATE_WORKING: 3, STATE_SCHEDULED: 4,
               STATE_UNREAD: 5, STATE_IDLE: 6, STATE_STALE: 7}

ASK_STATUSES = ("open", "answered", "defaulted", "dropped")
TASK_ID_RE = re.compile(r"^([0-9]{1,3}[a-z]?)\b", re.IGNORECASE)
FOOTER_RULE_RE = re.compile(r"^\s?─{20,}\s*$")
# Pi's footer: "anthropic claude-opus-5-5 · high │ ━━━━ 404k ● 40.4%/1.0M"
PI_FOOTER_RE = re.compile(
    r"^\s*(?P<provider>[\w.-]+)\s+(?P<model>[\w.:/@-]+)(?:\s+·\s+(?P<effort>[\w-]+))?\s+│"
    r"(?:.*?(?P<pct>\d+(?:\.\d+)?)%/)?"
)
EDITOR_TOP_RE = re.compile(r"^\s?▄{20,}\s*$")
AGENT_PROGRAMS = ("pi", "claude", "codex", "opencode", "gemini", "amp", "aider")
# Paragraphs Pi prints at startup, after the transcript it resumed.
STARTUP_NOISE = ("Warning:", "Run /mcp to fix")
BOX_CHARS = "│┌└┐┘├┤─━▄▀•●○◌◷✎➔"
SPINNER_START = ("○", "◌", "◷", "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


class BoardError(Exception):
    """A problem that stops one host, one board or the whole run."""


# ---------------------------------------------------------------------------
# Config


@dataclasses.dataclass(frozen=True)
class HostConfig:
    name: str            # label shown in the Machine column; unique
    board: str           # which board the host's rows go to
    capture: bool        # may we read the tab's screen? Never on a status-only board.
    server: str | None   # a `rex hosts` label or server address; None = this machine
    restricted: bool = False   # on a status-only board: labels and status only
    host_id: str | None = None # capture hosts: the Rex host id whose blocks' screens may be read;
                               # status-only hosts: the Rex host id that must never be read


@dataclasses.dataclass(frozen=True)
class BoardConfig:
    name: str
    path: Path
    title: str
    status_only: bool
    asks: tuple[Path, ...]
    marker_dirs: tuple[Path, ...]
    todoist: dict[str, Any] | None   # {"projects": [...]} or {"exclude_projects": [...]}
    see_also: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Config:
    hosts: tuple[HostConfig, ...]
    boards: dict[str, BoardConfig]
    timezone: ZoneInfo
    stall_hours: float
    handoff_context_pct: float
    rex_bin: str
    todoist_bin: str
    systemctl_bin: str
    timeout_s: float
    host_budget_s: float
    retry_sleep_s: float = 2.0
    stale_hours: float = 48.0


def _expand(p: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(p)))


def _bool(obj: dict[str, Any], key: str, what: str, default: bool) -> bool:
    """A privacy flag: absent means the default; anything but true/false (null included) is an error."""
    if key not in obj:
        return default
    value = obj[key]
    if not isinstance(value, bool):
        raise BoardError(f"rex-status-board: {what} must be true or false, not {json.dumps(value)}")
    return value


def check_todoist_spec(spec: Any, board: str) -> dict[str, Any] | None:
    if spec is None:
        return None
    allowed = {"label", "projects", "exclude_projects", "project", "due_today_or_overdue"}
    if not isinstance(spec, dict) or not set(spec) <= allowed:
        raise BoardError(f"rex-status-board: board {board!r}: todoist takes label, projects, exclude_projects, "
                         "project or due_today_or_overdue")
    for key in ("projects", "exclude_projects"):
        if key in spec and not (isinstance(spec[key], list) and all(isinstance(x, str) for x in spec[key])):
            raise BoardError(f"rex-status-board: board {board!r}: todoist {key} must be a list of names")
    if "project" in spec and not isinstance(spec["project"], str):
        raise BoardError(f"rex-status-board: board {board!r}: todoist project must be a name")
    if "label" in spec:
        lbl = spec["label"]
        if not isinstance(lbl, str) or not lbl.strip() or lbl.strip().startswith("@"):
            raise BoardError(f"rex-status-board: board {board!r}: todoist label must be a non-empty name without '@'")
    due = spec.get("due_today_or_overdue", False)
    if not isinstance(due, bool):
        raise BoardError(f"rex-status-board: board {board!r}: todoist due_today_or_overdue must be true or false")
    if "label" in spec:
        if "projects" in spec or "project" in spec:
            raise BoardError(f"rex-status-board: board {board!r}: todoist label cannot be combined with projects or project")
        if due:
            raise BoardError(f"rex-status-board: board {board!r}: with label, due_today_or_overdue is not used "
                             "(all matching labeled tasks are already listed)")
        return spec
    selectors = [k for k in ("projects", "exclude_projects", "project") if k in spec]
    # Without the due list, exactly one selector. With it, "projects" are listed
    # in full and "exclude_projects" are left out of the due list.
    if not due and len(selectors) > 1:
        raise BoardError(f"rex-status-board: board {board!r}: todoist takes one of projects, exclude_projects or project")
    if due and "project" in spec:
        raise BoardError(f"rex-status-board: board {board!r}: with due_today_or_overdue use projects, not project")
    return spec


def board_path(p: str) -> Path:
    """The board file's absolute path. No part of its directory may be a symlink."""
    raw = Path(os.path.abspath(_expand(p)))
    if raw.parent.resolve() != raw.parent:
        raise BoardError(f"rex-status-board: board directory {raw.parent} goes through a symlink; use its real path")
    return raw


def load_config(path: Path) -> Config:
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raise BoardError(f"rex-status-board: config not found: {path} (copy config/rex-status-board/config.example.json)")
    except json.JSONDecodeError as e:
        raise BoardError(f"rex-status-board: config is not valid JSON: {path}: {e}")
    if not isinstance(raw, dict):
        raise BoardError("rex-status-board: config must be a JSON object")
    boards: dict[str, BoardConfig] = {}
    paths: set[Path] = set()
    for name, b in (raw.get("boards") or {}).items():
        if not isinstance(b, dict) or not isinstance(b.get("path"), str):
            raise BoardError(f"rex-status-board: board {name!r} needs a path")
        path_ = board_path(b["path"])
        if path_ in paths:
            raise BoardError(f"rex-status-board: two boards write {path_}")
        paths.add(path_)
        todoist = check_todoist_spec(b.get("todoist"), name)
        boards[name] = BoardConfig(
            name=name,
            path=path_,
            title=str(b.get("title") or "Status board"),
            status_only=_bool(b, "status_only", f"board {name!r} status_only", False),
            asks=tuple(_expand(p) for p in b.get("asks", [])),
            marker_dirs=tuple(_expand(p) for p in b.get("marker_dirs", [])),
            todoist=todoist,
            see_also=tuple(str(s) for s in b.get("see_also", [])),
        )
    if not boards:
        raise BoardError("rex-status-board: config has no boards")
    hosts: list[HostConfig] = []
    names: set[str] = set()
    servers: dict[str | None, str] = {}
    for h in raw.get("hosts") or []:
        name = h.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise BoardError(f"rex-status-board: host name {name!r} must be letters, digits, '.', '_' or '-'")
        if name in names:
            raise BoardError(f"rex-status-board: host name {name!r} is used twice")
        names.add(name)
        if h.get("board") not in boards:
            raise BoardError(f"rex-status-board: host {name!r} names unknown board {h.get('board')!r}")
        # "server": a rex hosts label or address. "rexboard_host" is the older key:
        # "local" means this machine.
        server = h.get("server", h.get("rexboard_host"))
        if server in (None, "", "local"):
            server = None
        elif not isinstance(server, str):
            raise BoardError(f"rex-status-board: host {name!r}: server must be a string")
        if server in servers:
            raise BoardError(f"rex-status-board: hosts {servers[server]!r} and {name!r} are the same Rex server")
        servers[server] = name
        status_only = boards[h["board"]].status_only
        capture = _bool(h, "capture", f"host {name!r} capture", False) and not status_only
        host_id = h.get("host_id")
        if (capture or status_only) and not (isinstance(host_id, str) and re.fullmatch(r"[0-9a-f-]{8,}", host_id)):
            why = "capture: true" if capture else "a status-only board"
            raise BoardError(f"rex-status-board: host {name!r} is on {why}, so it needs its Rex host_id "
                             f"(run rex-status-board --host-ids)")
        hosts.append(HostConfig(name=name, board=h["board"], capture=capture, server=server,
                                restricted=status_only, host_id=host_id if (capture or status_only) else None))
    if not hosts:
        raise BoardError("rex-status-board: config has no hosts")
    protected = {h.host_id for h in hosts if h.restricted}
    for h in hosts:
        if h.capture and h.host_id in protected:
            raise BoardError(f"rex-status-board: host {h.name!r} pins host_id {h.host_id}, "
                             "which is a status-only machine's; it can't be captured")
    try:
        tz = ZoneInfo(raw.get("timezone", "America/New_York"))
    except Exception:
        raise BoardError(f"rex-status-board: unknown timezone {raw.get('timezone')!r}")
    return Config(
        hosts=tuple(hosts),
        boards=boards,
        timezone=tz,
        stall_hours=float(raw.get("stall_hours", 2)),
        stale_hours=float(raw.get("stale_hours", 48)),
        handoff_context_pct=float(raw.get("handoff_context_pct", 70)),
        rex_bin=str(raw.get("rex_bin", "rex")),
        todoist_bin=str(raw.get("todoist_bin", "todoist")),
        systemctl_bin=str(raw.get("systemctl_bin", "systemctl")),
        timeout_s=float(raw.get("timeout_s", 15)),
        host_budget_s=float(raw.get("host_budget_s", 120)),
        retry_sleep_s=float(raw.get("retry_sleep_s", 2)),
    )


# ---------------------------------------------------------------------------
# Running commands


@dataclasses.dataclass
class CmdResult:
    ok: bool
    out: str
    err: str


def run_cmd(argv: list[str], timeout: float) -> CmdResult:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return CmdResult(False, "", f"{argv[0]}: not found")
    except subprocess.TimeoutExpired:
        return CmdResult(False, "", f"{Path(argv[0]).name}: timed out after {timeout:.0f}s")
    return CmdResult(p.returncode == 0, p.stdout, p.stderr.strip())


def short_error(err: str) -> str:
    line = next((l for l in err.splitlines() if l.strip()), "no output")
    return line.strip()[:120]


class Rex:
    """Read-only Rex API calls for one server. Never starts a server.

    Errors say which call failed or timed out, never Rex's stderr, so nothing
    a remote machine prints reaches a board or the log."""

    def __init__(self, cfg: Config, server: str | None, deadline: float):
        self.cfg = cfg
        self.server = server
        self.deadline = deadline   # time.monotonic() after which calls stop

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        left = self.deadline - time.monotonic()
        if left <= 1:
            raise BoardError("time budget used up")
        timeout = min(self.cfg.timeout_s, left)
        argv = [self.cfg.rex_bin, "--autostart=false", f"--timeout={max(1, int(timeout))}s"]
        if self.server:
            argv += ["-S", self.server]
        argv += ["api", "call", method]
        if params is not None:
            argv.append(json.dumps(params))
        r = run_cmd(argv, timeout + 5)
        if not r.ok:
            if "timed out" in r.err:
                raise BoardError(f"{method} timed out")
            raise BoardError(f"{method} failed")
        try:
            return json.loads(r.out)
        except json.JSONDecodeError:
            raise BoardError(f"{method}: reply was not JSON")

    def block(self, session_id: str, block_id: str, method: str, args: dict[str, Any] | None = None) -> Any:
        params: dict[str, Any] = {"session_id": session_id, "block_id": block_id, "method": method}
        if args:
            params["args"] = args
        return self.call("block.method", params)


# ---------------------------------------------------------------------------
# Tab rows


@dataclasses.dataclass
class Tab:
    machine: str
    session: str
    session_id: str
    tab: str
    window_id: str
    block_id: str
    host_id: str = ""              # Rex's id for the machine the block runs on
    read_error: str | None = None  # its status couldn't be read
    pane_index: int = 1
    panes_in_tab: int = 1
    program: str = ""
    rex_state: str = "unknown"     # idle/working/done/blocked/error/unknown
    rex_kind: str | None = None
    children_working: int = 0
    status_at: dt.datetime | None = None
    # Screen-derived (capture hosts only)
    model: str | None = None
    effort: str | None = None
    context_pct: float | None = None
    last_line: str | None = None   # the message's last paragraph
    message: str | None = None     # the whole last message, as far as it is on screen
    says_blocked: bool = False
    screen_hash: str | None = None
    screen_error: str | None = None
    # Derived
    state: str = STATE_IDLE
    handoff_due: bool = False
    note: str = ""
    last_activity: dt.datetime | None = None
    first_seen: dt.datetime | None = None   # when this board first saw the tab

    @property
    def key(self) -> str:
        return f"{self.machine}/{self.block_id}"

    @property
    def where(self) -> str:
        label = f"{self.session} › {self.tab}"
        if self.panes_in_tab > 1:
            label += f" (pane {self.pane_index})"
        return label


@dataclasses.dataclass
class HostResult:
    host: HostConfig
    tabs: list[Tab]
    offline: str | None = None          # unreachable: the reason
    gaps: list[str] = dataclasses.field(default_factory=list)   # parts that couldn't be read


def parse_time(s: Any) -> dt.datetime | None:
    if not isinstance(s, str):
        return None
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$", s.strip())
    if not m:
        return None
    base, frac, tz = m.groups()
    frac = (frac or "")[:7]
    tz = "+00:00" if tz in (None, "Z") else tz
    try:
        return dt.datetime.fromisoformat(base + frac + tz).astimezone(dt.timezone.utc)
    except ValueError:
        return None


def apply_status_records(t: Tab, records: list[dict[str, Any]]) -> None:
    """Rex program_status records -> state, kind, program, time.

    The root record (no id) is the program's own state. A child record counts
    as blocked or working only if it is at least as new as the root, so a
    leftover child can't override what the program reports now."""
    if not records:
        return
    root = next((r for r in records if not r.get("id")), None) or records[0]
    root_at = parse_time(root.get("updated_at"))
    children = [r for r in records if r is not root and r.get("id")]

    def current(r: dict[str, Any]) -> bool:
        at = parse_time(r.get("updated_at"))
        return root_at is None or (at is not None and at >= root_at)

    blocked_child = next((r for r in children if r.get("state") == "blocked" and current(r)), None)
    chosen = root if root.get("state") in ("blocked", "error") or not blocked_child else blocked_child
    t.rex_state = str(chosen.get("state") or "unknown")
    t.rex_kind = chosen.get("kind") if chosen.get("state") == "blocked" else None
    t.program = str(root.get("effective_app") or root.get("app") or t.program or "")
    t.children_working = sum(1 for r in children if r.get("state") == "working" and current(r))
    times = [x for x in (parse_time(r.get("updated_at")) for r in records) if x]
    if times:
        t.status_at = max(times)


def number_panes(tabs: list[Tab]) -> None:
    by_window: dict[str, list[Tab]] = {}
    for t in tabs:
        by_window.setdefault(t.window_id, []).append(t)
    for group in by_window.values():
        for i, t in enumerate(group, 1):
            t.pane_index, t.panes_in_tab = i, len(group)


def collect_host(cfg: Config, h: HostConfig) -> HostResult:
    """Every tab on one Rex server, through read-only API calls. No screens yet.

    Calls made: server.version, session.list, session.view, and per block
    program_status. A block with no status gets `process` (only its foreground
    program's name is kept). Nothing else."""
    rex = Rex(cfg, h.server, time.monotonic() + cfg.host_budget_s)
    res = HostResult(h, [])
    try:
        try:
            rex.call("server.version")
        except BoardError:
            time.sleep(cfg.retry_sleep_s)   # one retry: a dropped connection or a busy machine
            rex.call("server.version")
        sessions = rex.call("session.list").get("sessions", [])
    except BoardError as e:
        res.offline = str(e)
        return res
    for s in sessions:
        sid, slabel = s.get("session_id"), str(s.get("label") or "?")
        try:
            view = rex.call("session.view", {"session_id": sid})
        except BoardError as e:
            res.gaps.append(f"session {slabel}: {e}")
            continue
        for w in view.get("windows", []):
            for layer in w.get("layers", []):
                for b in layer.get("blocks", []):
                    t = Tab(machine=h.name, session=slabel, session_id=sid, tab=str(w.get("label") or "?"),
                            window_id=str(w.get("window_id") or ""), block_id=str(b.get("block_id") or ""),
                            host_id=str(b.get("host_id") or ""))
                    res.tabs.append(t)
                    read_status(rex, t)
    number_panes(res.tabs)
    return res


def read_status(rex: Rex, t: Tab) -> None:
    try:
        records = rex.block(t.session_id, t.block_id, "program_status").get("records", [])
    except BoardError as e:
        t.read_error = f"status not read: {e}"
        return
    apply_status_records(t, records)
    if not t.program:
        with contextlib.suppress(BoardError):
            fg = rex.block(t.session_id, t.block_id, "process").get("foreground") or {}
            t.program = str(fg.get("name") or "").lstrip("-")


def capture_screens(cfg: Config, results: list[HostResult]) -> None:
    """Read the live screen of each block on a capture host whose Rex host id is that host's pinned host_id.

    Any other block (one running on another machine, or every block of a
    server that isn't the machine the config says) is left unread. A pin that
    shows up on a status-only host this run is not captured at all."""
    protected = {h.host_id for h in cfg.hosts if h.restricted}
    for r in results:
        if r.host.restricted:
            protected |= {t.host_id for t in r.tabs if t.host_id}

    def capture(r: HostResult) -> None:
        h = r.host
        if not h.capture or r.offline:
            return
        if h.host_id in protected:
            r.gaps.append("screens not read: this host's pinned host_id was seen on a status-only host")
            return
        rex = Rex(cfg, h.server, time.monotonic() + cfg.host_budget_s)
        skipped = 0
        for t in r.tabs:
            if t.read_error or not t.session_id or not t.block_id:
                continue
            if t.host_id != h.host_id:
                skipped += 1
                t.screen_error = "skipped: not the pinned host"
                continue
            try:
                # The live screen only: bounded by the terminal's size. Pi draws on
                # the alternate screen, so it has no scrollback; what's on the
                # live screen is all Rex holds of its last message anyway.
                screen = rex.block(t.session_id, t.block_id, "format", {
                    "format": "text", "trim": True, "area": {"from": {"tag": "active", "x": 0, "y": 0}},
                }).get("content") or ""
                read_screen(t, screen)
            except BoardError as e:
                t.screen_error = str(e)
        if skipped:
            r.gaps.append(f"screens not read for {skipped} block(s) whose Rex host id isn't this host's pinned host_id")

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(results))) as pool:
        list(pool.map(capture, results))


def collect_all(cfg: Config) -> list[HostResult]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(cfg.hosts))) as pool:
        return list(pool.map(lambda h: collect_host(cfg, h), cfg.hosts))


# ---------------------------------------------------------------------------
# Reading a tab's screen (capture hosts only)


def clean_line(line: str) -> str:
    return line.strip().strip(BOX_CHARS).strip()


def read_screen(t: Tab, screen: str) -> None:
    """Model, context % and the last message from the live screen of an agent tab.

    Pi's bottom area is: a rule, the model/context footer, the editor box (▄ … ▀)
    and the cwd/status lines. Everything from the rule down is cut off before
    the message and the change hash are read."""
    lines = screen.splitlines()
    end = len(lines)
    for i in range(len(lines) - 1, -1, -1):
        m = PI_FOOTER_RE.match(lines[i])
        if m:
            end = i
            t.model = m.group("model")
            t.effort = m.group("effort")
            if m.group("pct"):
                t.context_pct = float(m.group("pct"))
            break
    else:
        for i in range(len(lines) - 1, -1, -1):
            if EDITOR_TOP_RE.match(lines[i]):
                end = i
                break
    while end > 0 and (FOOTER_RULE_RE.match(lines[end - 1]) or PI_FOOTER_RE.match(lines[end - 1])):
        end -= 1
    body = lines[:end]
    # The change hash skips spinner and timer lines and ignores digits, so a
    # ticking clock or token count isn't activity.
    stable = [re.sub(r"\d+", "0", l.rstrip()) for l in body if not l.strip().lstrip("│ ").startswith(SPINNER_START)]
    t.screen_hash = hashlib.sha256("\n".join(stable).encode()).hexdigest()[:16]
    if not (t.model is not None or t.program.lower() in AGENT_PROGRAMS):
        return  # a shell or another program: its screen is not a message
    message = "\n\n".join(p for p in last_message(body).split("\n\n") if not p.startswith(STARTUP_NOISE))
    if not message:
        return
    t.message = message
    paragraphs = [p for p in message.split("\n\n") if p.strip()]
    t.last_line = " ".join(paragraphs[-1].split()) if paragraphs else None
    t.says_blocked = bool(re.match(r"^\W*BLOCKED\b", message))


def last_message(body: list[str]) -> str:
    """The agent's last message as far as it is on screen, paragraphs separated by blank lines.

    Pi starts an assistant message with a "•" line in column 1 and indents its
    text (tables included) by four; tool boxes and turn rules sit in column 1.
    Read upwards from the footer to the message's "•" line (a "• Thinking"
    line is not part of the message) or to a column-1 box. A tool box or
    spinner below any text means the agent is mid-turn: no message."""
    out: list[str] = []
    for raw in reversed(body):
        s = raw.rstrip()
        st = s.strip()
        if not st:
            out.append("")
            continue
        lead = len(s) - len(s.lstrip())
        if st.startswith(SPINNER_START):
            if any(x for x in out):
                break
            continue
        if lead <= 1 and st[0] in "┌│└├─━":
            break
        if st.startswith("•"):
            rest = st.lstrip("•").strip()
            if not rest.startswith("Thinking"):
                out.append(rest)
            break
        out.append(clean_line(raw))
    out.reverse()
    text = "\n".join(out).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Pi wraps long lines; join wrapped lines within a paragraph.
    return "\n\n".join(" ".join(p.split()) for p in text.split("\n\n") if p.strip())


# ---------------------------------------------------------------------------
# Asks files


@dataclasses.dataclass
class Ask:
    lane: str
    id: str
    status: str          # open / answered / defaulted / dropped
    status_text: str     # the whole Status cell, e.g. "open (waiting on a vendor)"
    ask: str
    from_: str
    default: str
    deadline: str
    deadline_at: dt.datetime | None = None
    in_format: bool = True

    @property
    def overdue(self) -> bool:
        return self.deadline_at is not None and self.deadline_at < dt.datetime.now(dt.timezone.utc)


def split_row(line: str) -> list[str]:
    cells = re.split(r"(?<!\\)\|", line.strip())
    if cells and cells[0].strip() == "":
        cells = cells[1:]
    if cells and cells[-1].strip() == "":
        cells = cells[:-1]
    return [c.strip().replace("\\|", "|") for c in cells]


NO_DEADLINE = ("none", "-", "—", "")


def parse_deadline(s: str, tz: ZoneInfo, today: dt.date | None = None) -> dt.datetime | None:
    """"Tue Dec 8", "Dec 8 5 PM", "Tue Dec 8 17:00", "2026-12-08 17:00" (ET) -> UTC.

    A date with no time means the end of that day. A date with no year is the
    next such date that isn't more than 60 days ago."""
    s = re.sub(r"\s*(ET|EST|EDT)$", "", s.strip(), flags=re.IGNORECASE)
    s = re.sub(r"^(mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip().rstrip(",")
    if s.lower() in NO_DEADLINE:
        return None
    today = today or dt.datetime.now(tz).date()
    m = re.fullmatch(r"(?:(\d{4})-(\d\d)-(\d\d)|([A-Za-z]{3})[a-z]* (\d{1,2})(?:,? (\d{4}))?)"
                     r"(?:,? (\d{1,2})(?::(\d\d))? ?([AaPp][Mm])?)?", s)
    if not m:
        return None
    iso_y, iso_m, iso_d, mon, day, year, hour, minute, ampm = m.groups()
    try:
        if iso_y:
            date = dt.date(int(iso_y), int(iso_m), int(iso_d))
        else:
            month = dt.datetime.strptime(mon.title(), "%b").month
            y = int(year) if year else today.year
            date = dt.date(y, month, int(day))
            if not year and (today - date).days > 60:
                date = date.replace(year=y + 1)
        if hour is None:
            h, mi = 23, 59
        else:
            h, mi = int(hour), int(minute or 0)
            if ampm:
                if not 1 <= h <= 12:
                    return None
                h = h % 12 + (12 if ampm.lower() == "pm" else 0)
        return dt.datetime(date.year, date.month, date.day, h, mi, tzinfo=tz).astimezone(dt.timezone.utc)
    except ValueError:
        return None


def is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells)


def read_asks(path: Path, tz: ZoneInfo, log: list[str]) -> list[Ask]:
    """Rows of every asks table: | id | ask | from | default if no answer | deadline | status |

    A table starts at a header row with id, ask and status followed by a
    separator row, and ends at the first line that isn't a table row. A row
    whose status doesn't start with open/answered/defaulted/dropped is kept as
    open and flagged, so a file that is half converted still shows."""
    lane = path.parent.name
    try:
        lines = path.read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return []
    except OSError as e:
        log.append(f"{path}: {e}")
        return []
    asks: list[Ask] = []
    header: list[str] | None = None
    pending: list[str] | None = None   # a header row waiting for its separator
    for n, line in enumerate(lines, 1):
        if not line.lstrip().startswith("|"):
            header = pending = None
            continue
        cells = split_row(line)
        nxt = lines[n] if n < len(lines) else ""
        if header is not None and nxt.lstrip().startswith("|") and is_separator(split_row(nxt)):
            header = None   # this row heads another table glued on: the asks table ends here
        if pending is not None:
            header, pending = (pending, None) if is_separator(cells) else (None, None)
            continue
        if header is None:
            names = [(c.lower().split() or [""])[0] for c in cells]
            if {"id", "ask", "status"} <= set(names):
                pending = names
            continue
        if is_separator(cells):
            header = None   # a second separator means a new table glued on; stop
            continue
        row = dict(zip(header, cells + [""] * (len(header) - len(cells))))
        if not row.get("id"):
            continue
        status_text = row.get("status", "")
        first = (re.findall(r"[a-z]+", status_text.lower()) or [""])[0]
        in_format = first in ASK_STATUSES
        a = Ask(lane=lane, id=row["id"].strip("`* "), status=first if in_format else "open", status_text=status_text,
                ask=row.get("ask", ""), from_=row.get("from", ""), default=row.get("default", ""),
                deadline=row.get("deadline", ""), in_format=in_format)
        a.deadline_at = parse_deadline(a.deadline, tz)
        if not in_format:
            log.append(f"{path.name}:{n}: {a.id}: status {status_text!r} does not start with {'/'.join(ASK_STATUSES)}; shown as open")
        if a.deadline_at is None and a.deadline.strip().lower() not in NO_DEADLINE:
            log.append(f"{path.name}:{n}: {a.id}: deadline {a.deadline!r} is not a date")
            a.in_format = False
        asks.append(a)
    return asks


def parse_from(s: str) -> tuple[str | None, str]:
    """"mac:lane-b › Build PM (P-3)" -> ("mac", "lane-b › build pm")."""
    s = s.strip().replace("`", "")
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s)            # trailing "(note)"
    machine = None
    m = re.match(r"^([A-Za-z0-9._-]+):\s*(.*)$", s)
    if m:
        machine, s = m.group(1).lower(), m.group(2)
    s = re.sub(r"\s*(?:->|→|>|›)\s*", " › ", s.lower())
    return machine, re.sub(r"\s+", " ", s).strip()


def norm_where(s: str) -> str:
    return parse_from(s)[1]


# ---------------------------------------------------------------------------
# Markers: <id>.WAITING / <id>.BLOCKED / <id>.DONE and <id>-*-TASK.md


@dataclasses.dataclass
class Marker:
    id: str
    kind: str          # WAITING, BLOCKED or SCHEDULED
    path: Path
    first_line: str
    at: dt.datetime


def walk_dirs(root: Path, depth: int) -> list[Path]:
    """root and its subdirectories down to `depth` levels, without descending further."""
    found = [root]
    level = [root]
    for _ in range(depth):
        nxt = []
        for d in level:
            with contextlib.suppress(OSError):
                nxt += [Path(e.path) for e in os.scandir(d) if e.is_dir(follow_symlinks=False)]
        found += nxt
        level = nxt
    return found


def first_line_of(p: Path) -> str:
    try:
        with open(p, "rb") as f:
            head = f.read(MARKER_READ_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""
    return next((l.strip() for l in head.splitlines() if l.strip()), "")[:160]


def scan_markers(dirs: Iterable[Path]) -> tuple[list[Marker], set[str], dict[str, float]]:
    """Open markers, ids with an open task, and the newest change time per task id.

    Only regular files count; a file that vanishes mid-scan is skipped."""
    markers: list[Marker] = []
    open_tasks: set[str] = set()
    task_mtime: dict[str, float] = {}
    for root in dirs:
        if not root.is_dir():
            continue
        for d in walk_dirs(root, depth=2):
            files: dict[str, os.stat_result] = {}
            with contextlib.suppress(OSError):
                for e in os.scandir(d):
                    with contextlib.suppress(OSError):
                        st = e.stat(follow_symlinks=False)
                        if stat.S_ISREG(st.st_mode):
                            files[e.name] = st
            done = {n[:-5].lower(): st.st_mtime for n, st in files.items() if n.endswith(".DONE")}
            for n, st in files.items():
                m = re.match(r"^(.+)\.(WAITING|BLOCKED|SCHEDULED)$", n)
                if m:
                    mid = m.group(1).lower()
                    if not (mid in done and done[mid] >= st.st_mtime):
                        markers.append(Marker(mid, m.group(2), d / n, first_line_of(d / n),
                                              dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc)))
                m = re.match(r"^([0-9]{1,3}[a-z]?)-.*-TASK\.md$", n, re.IGNORECASE)
                if m and m.group(1).lower() not in done:
                    open_tasks.add(m.group(1).lower())
                m = TASK_ID_RE.match(n)
                if m and n[len(m.group(1)):len(m.group(1)) + 1] in ("-", "."):
                    tid = m.group(1).lower()
                    task_mtime[tid] = max(task_mtime.get(tid, 0.0), st.st_mtime)
    return markers, open_tasks, task_mtime


@dataclasses.dataclass
class Timer:
    unit: str
    next_at: dt.datetime


def armed_timers(cfg: Config, now: dt.datetime, log: list[str]) -> dict[str, list[Timer]]:
    """Armed systemd timers on this machine (system and user), by the task id in their unit name.

    A unit name counts for task 62h when "62h" is one of its dash-separated
    words (lane-12h-nightly-check.timer). Read-only."""
    by_task: dict[str, list[Timer]] = {}
    for scope in ([], ["--user"]):
        r = run_cmd([cfg.systemctl_bin, *scope, "list-timers", "--all", "--output=json", "--no-pager"], cfg.timeout_s)
        if not r.ok:
            log.append(f"systemctl {' '.join(scope)} list-timers failed")
            continue
        try:
            timers = json.loads(r.out)
        except json.JSONDecodeError:
            log.append("systemctl list-timers: reply was not JSON")
            continue
        for x in timers:
            unit, nxt = str(x.get("unit") or ""), x.get("next")
            if not isinstance(nxt, (int, float)) or nxt <= 0:
                continue
            next_at = dt.datetime.fromtimestamp(nxt / 1_000_000, dt.timezone.utc)
            if next_at <= now:
                continue
            for word in re.split(r"[-_.@]", unit.removesuffix(".timer").lower()):
                if re.fullmatch(r"[0-9]{1,3}[a-z]?", word):
                    by_task.setdefault(word, []).append(Timer(unit, next_at))
    for v in by_task.values():
        v.sort(key=lambda x: x.next_at)
    return by_task


def tab_task_id(t: Tab) -> str | None:
    m = TASK_ID_RE.match(t.tab.strip())
    return m.group(1).lower() if m else None


# ---------------------------------------------------------------------------
# State


def ask_matches(a: Ask, t: Tab, default_machine: str) -> bool:
    machine, where = parse_from(a.from_)
    return (machine or default_machine) == t.machine.lower() and where == norm_where(f"{t.session} › {t.tab}")


def classify(t: Tab, cfg: Config, now: dt.datetime, asks: list[Ask], markers: list[Marker],
             open_tasks: set[str], task_mtime: dict[str, float], default_machine: str = "",
             timers: dict[str, list[Timer]] | None = None) -> None:
    if t.read_error:
        t.state, t.note = STATE_UNREAD, t.read_error
        return
    my_asks = [a for a in asks if a.status == "open" and ask_matches(a, t, default_machine or t.machine.lower())]
    tid = tab_task_id(t)
    my_markers = [m for m in markers if tid and m.id == tid]
    t.handoff_due = t.context_pct is not None and t.context_pct > cfg.handoff_context_pct

    if tid and tid in task_mtime:
        file_at = dt.datetime.fromtimestamp(task_mtime[tid], dt.timezone.utc)
        if t.last_activity is None or file_at > t.last_activity:
            t.last_activity = file_at
    idle_for = (now - t.last_activity) if t.last_activity else None
    stale = idle_for is not None and idle_for >= dt.timedelta(hours=cfg.stall_hours)
    working = t.rex_state == "working" or t.children_working > 0

    blocked_marker = next((m for m in my_markers if m.kind == "BLOCKED"), None)
    waiting_marker = next((m for m in my_markers if m.kind == "WAITING"), None)   # a note only, not Waiting
    scheduled_marker = next((m for m in my_markers if m.kind == "SCHEDULED"), None)
    my_timers = (timers or {}).get(tid or "", [])
    if t.rex_state == "error":
        t.state, t.note = STATE_BLOCKED, "Rex reports an error"
    elif blocked_marker:
        t.state, t.note = STATE_BLOCKED, f"{blocked_marker.path.name}: {blocked_marker.first_line}"
    elif t.says_blocked and not working:
        t.state, t.note = STATE_BLOCKED, t.last_line or "BLOCKED"
    elif t.rex_state == "blocked" and t.rex_kind in PROMPT_KINDS:
        # A real prompt: Rex says what kind. A bare "blocked" with no kind isn't proof of one.
        t.state, t.note = STATE_WAITING, f"Rex: waiting on {PROMPT_KINDS[t.rex_kind]}"
    elif my_asks:
        a = my_asks[0]
        t.state, t.note = STATE_WAITING, f"ask {a.id}: {a.ask}"
    elif working and not stale:
        t.state = STATE_WORKING
        t.note = f"{t.children_working} subagent(s) working" if t.children_working and t.rex_state != "working" else (t.last_line or "")
    elif my_timers:
        nxt = my_timers[0]
        more = f" (+{len(my_timers) - 1} more)" if len(my_timers) > 1 else ""
        t.state, t.note = STATE_SCHEDULED, f"timer {nxt.unit} fires {fmt_et(nxt.next_at, cfg.timezone)} ET{more}"
    elif scheduled_marker:
        t.state, t.note = STATE_SCHEDULED, f"{scheduled_marker.path.name}: {scheduled_marker.first_line}"
    elif working:
        t.state, t.note = STATE_STALLED, f"working, no change for {fmt_duration(idle_for)}"
    elif tid in open_tasks and stale:
        t.state, t.note = STATE_STALLED, f"task {tid} open, no change for {fmt_duration(idle_for)}"
    else:
        t.state = STATE_IDLE
        t.note = (f"{waiting_marker.path.name}: {waiting_marker.first_line}" if waiting_marker
                  else "Rex: blocked, no prompt kind given" if t.rex_state == "blocked" else (t.last_line or ""))
        quiet_since = t.last_activity or t.first_seen
        if (quiet_since is not None and now - quiet_since >= dt.timedelta(hours=cfg.stale_hours)
                and t.rex_state != "blocked"):   # a bare "blocked" may still be a prompt: keep it in view
            t.state = STATE_STALE


def fmt_duration(d: dt.timedelta | None) -> str:
    if d is None:
        return "?"
    h = int(d.total_seconds() // 3600)
    if h >= 48:
        return f"{h // 24}d"
    if h >= 1:
        return f"{h}h"
    return f"{int(d.total_seconds() // 60)}m"


def update_activity(tabs: list[Tab], prev: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    """Last activity = the later of Rex's last status change and the last time the screen changed.

    Remembers each tab's screen hash between runs. Entries for tabs not seen
    this run (a host offline, a tab closed) are kept for STATE_KEEP_DAYS."""
    keep_after = now - dt.timedelta(days=STATE_KEEP_DAYS)
    seen: dict[str, Any] = {k: v for k, v in prev.items()
                            if isinstance(v, dict) and (parse_time(v.get("last_seen")) or now) >= keep_after}
    for t in tabs:
        p = prev.get(t.key) or {}
        changed_at = parse_time(p.get("screen_changed_at"))
        if t.screen_hash and p.get("screen_hash") != t.screen_hash:
            # First sight: don't claim a change we didn't see; Rex's time stands in.
            changed_at = now if p.get("screen_hash") else t.status_at
        candidates = [x for x in (t.status_at, changed_at) if x]
        t.last_activity = max(candidates) if candidates else None
        t.first_seen = parse_time(p.get("first_seen")) or now
        seen[t.key] = {
            "first_seen": t.first_seen.isoformat(),
            "screen_hash": t.screen_hash or p.get("screen_hash"),
            "screen_changed_at": changed_at.isoformat() if changed_at else None,
            "last_seen": now.isoformat(),
        }
    return seen


# ---------------------------------------------------------------------------
# Todoist (read-only)

TodoistGroups = list[tuple[str, list[dict[str, Any]]]]


@dataclasses.dataclass(frozen=True)
class TodoistLabelList:
    label: str
    exclude_projects: tuple[str, ...]
    tasks: list[dict[str, Any]]
    today: dt.date


TodoistResult = TodoistGroups | TodoistLabelList | str


def excluded_project_ids(projects: list[dict[str, Any]], exclude_names: set[str]) -> set[str]:
    """IDs of projects whose name is in exclude_names, plus any nested sub-projects."""
    if not exclude_names:
        return set()
    by_id = {p["id"]: p for p in projects if isinstance(p, dict) and "id" in p}
    excluded: set[str] = set()
    for pid, proj in by_id.items():
        cur: str | None = pid
        seen: set[str] = set()
        while cur is not None and cur not in seen and cur in by_id:
            seen.add(cur)
            p = by_id[cur]
            if p.get("name") in exclude_names:
                excluded.add(pid)
                break
            parent = p.get("parent_id")
            cur = str(parent) if parent is not None else None
    return excluded


def todoist_open_tasks(cfg: Config, spec: dict[str, Any], today: dt.date | None = None) -> TodoistResult:
    """Open tasks, read-only (`todoist projects` and `todoist list` only).

    spec:
      {"label": name, "exclude_projects": [names]}   all open tasks with label,
                                                     excluding listed projects (& sub-projects)
      {"projects": [names]}                          those projects, in full ([] lists nothing)
      {"exclude_projects": [names]}                  every other project, in full
      {"project": name}                              one project
      add "due_today_or_overdue": true to also list, as one group, every task
      due today or earlier (ET) from the other projects, except exclude_projects.
    """
    projects: list[dict[str, Any]] = []
    cursor = None
    for _ in range(20):
        argv = [cfg.todoist_bin, "projects", "--limit", "200"]
        if cursor:
            argv += ["--cursor", cursor]
        r = run_cmd(argv, cfg.timeout_s)
        if not r.ok:
            return f"Todoist unavailable ({short_error(r.err)})"
        try:
            page = json.loads(r.out)
            items = page.get("results", page) if isinstance(page, dict) else page
            if not isinstance(items, list):
                return "Todoist projects reply was not understood"
            projects.extend(items)
            cursor = page.get("next_cursor") if isinstance(page, dict) else None
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            return "Todoist projects reply was not understood"
        if not cursor:
            break
    try:
        names = {p["id"]: p["name"] for p in projects}
    except (KeyError, TypeError, AttributeError):
        return "Todoist projects reply was not understood"

    exclude = set(spec.get("exclude_projects") or [])
    excluded_ids = excluded_project_ids(projects, exclude)

    def fetch_tasks(extra_argv: list[str]) -> list[dict[str, Any]] | str:
        out_tasks: list[dict[str, Any]] = []
        next_cur = None
        for _ in range(20):
            argv = [cfg.todoist_bin, "list", *extra_argv, "--limit", "200"]
            if next_cur:
                argv += ["--cursor", next_cur]
            res = run_cmd(argv, cfg.timeout_s)
            if not res.ok:
                return f"Todoist unavailable ({short_error(res.err)})"
            try:
                page = json.loads(res.out)
            except json.JSONDecodeError:
                return "Todoist reply was not JSON"
            items = page.get("results", []) if isinstance(page, dict) else page
            out_tasks += [x for x in items if not x.get("checked") and not x.get("is_deleted")]
            next_cur = page.get("next_cursor") if isinstance(page, dict) else None
            if not next_cur:
                break
        return out_tasks

    def order(x: dict[str, Any]) -> tuple:
        return (x.get("child_order", 0), x.get("added_at") or x.get("created_at") or "")

    if "label" in spec:
        label = spec["label"].strip()
        fetched = fetch_tasks(["--label", label])
        if isinstance(fetched, str):
            return fetched
        today = today or dt.datetime.now(cfg.timezone).date()
        matched: list[dict[str, Any]] = []
        for x in fetched:
            labels = x.get("labels") or []
            if label not in labels:
                continue
            pid = x.get("project_id")
            # Fail closed on excluded projects (incl. sub-projects) and unknown project_ids when excluding.
            if pid in excluded_ids or (exclude and pid not in names):
                continue
            due = task_due_date(x, cfg.timezone)
            age = task_age_days(x, today, cfg.timezone)
            matched.append({
                **x,
                "_project": names.get(pid, "—"),
                "_due": due,
                "_age_days": age,
            })
        matched.sort(key=lambda x: (
            0 if x["_due"] is not None else 1,
            x["_due"] or dt.date.max,
            -(x["_age_days"]) if x["_age_days"] is not None else 1,
            str(x["_project"]).lower(),
            order(x),
            str(x.get("content") or "").lower(),
        ))
        return TodoistLabelList(
            label=label,
            exclude_projects=tuple(spec.get("exclude_projects") or ()),
            tasks=matched,
            today=today,
        )

    due_list = bool(spec.get("due_today_or_overdue"))
    if "projects" in spec:
        full = [pid for pid, n in names.items() if n in spec["projects"]]
    elif "project" in spec:
        full = [pid for pid, n in names.items() if n == spec["project"]]
    elif not due_list:
        full = [pid for pid in names if pid not in excluded_ids]
    else:
        full = []
    due_from = [pid for pid in names if pid not in full and pid not in excluded_ids] if due_list else []
    if not full and not due_from:
        return []
    extra = ["--project-id", str(full[0])] if len(full) == 1 and not due_from else []
    fetched = fetch_tasks(extra)
    if isinstance(fetched, str):
        return fetched
    tasks = fetched

    groups: TodoistGroups = []
    for pid in full:
        mine = sorted((x for x in tasks if x.get("project_id") == pid), key=order)
        if mine:
            groups.append((names[pid], mine))
    if due_from:
        today = today or dt.datetime.now(cfg.timezone).date()
        due = []
        for x in tasks:
            d = task_due_date(x, cfg.timezone)
            if x.get("project_id") in due_from and d is not None and d <= today:
                due.append({**x, "_project": names[x["project_id"]], "_due": d})
        due.sort(key=lambda x: (x["_due"], x["_project"], order(x)))
        groups.append(("Due today or overdue", due))
    return groups


def task_due_date(task: dict[str, Any], tz: ZoneInfo) -> dt.date | None:
    """A Todoist task's due date in ET: "2026-12-08", or a date-time (UTC "…Z" is converted)."""
    s = (task.get("due") or {}).get("date") if isinstance(task.get("due"), dict) else None
    if not isinstance(s, str) or len(s) < 10:
        return None
    if "T" in s and (s.endswith("Z") or re.search(r"[+-]\d\d:\d\d$", s)):
        at = parse_time(s)
        return at.astimezone(tz).date() if at else None
    with contextlib.suppress(ValueError):
        return dt.date.fromisoformat(s[:10])
    return None


def task_age_days(task: dict[str, Any], today: dt.date, tz: ZoneInfo) -> int | None:
    """Age in calendar days (ET) from added_at/created_at to today, clamped >= 0."""
    raw = task.get("added_at") or task.get("created_at")
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    at = parse_time(raw)
    if at is not None:
        return max(0, (today - at.astimezone(tz).date()).days)
    with contextlib.suppress(ValueError):
        return max(0, (today - dt.date.fromisoformat(raw[:10])).days)
    return None


# ---------------------------------------------------------------------------
# Rendering


def cell(s: Any, limit: int = 140) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s.replace("|", "\\|")


def fmt_et(d: dt.datetime | None, tz: ZoneInfo) -> str:
    if d is None:
        return "—"
    x = d.astimezone(tz)
    return f"{x:%b} {x.day} {x.hour % 12 or 12}:{x:%M} {'AM' if x.hour < 12 else 'PM'}"


def agent_cell(t: Tab) -> str:
    parts = []
    name = t.model or (t.program if t.program and t.program != "unknown" else "")
    if name:
        parts.append(name + (f" · {t.effort}" if t.effort and t.model else ""))
    if t.context_pct is not None:
        parts.append(f"{t.context_pct:.0f}%")
    return " · ".join(parts) or "—"


def state_cell(t: Tab) -> str:
    s = f"**{t.state}**" if t.state in (STATE_BLOCKED, STATE_WAITING, STATE_STALLED) else t.state
    return s + (" · Handoff due" if t.handoff_due else "")


def machine_summary(results: list[HostResult]) -> str:
    parts = []
    for r in results:
        if r.offline:
            parts.append(f"{r.host.name} offline")
        else:
            n = len(r.tabs)
            parts.append(f"{r.host.name} {n} tab{'s' if n != 1 else ''}" + (" (partial)" if r.gaps else ""))
    return " · ".join(parts)


def host_problem_rows(results: list[HostResult], columns: int) -> list[str]:
    rows = []
    blanks = " — |" * (columns - 4)
    for r in results:
        if r.offline:
            rows.append(f"| {cell(r.host.name)} | — | {STATE_OFFLINE} | {cell(r.offline)} |{blanks}")
        for g in r.gaps:
            rows.append(f"| {cell(r.host.name)} | — | not read | {cell(g)} |{blanks}")
    return rows


def render_main(cfg: Config, board: BoardConfig, results: list[HostResult], asks: list[Ask],
                orphan_markers: list[Marker], todoist: TodoistResult | None, now: dt.datetime) -> str:
    tz = cfg.timezone
    tabs = [t for r in results for t in r.tabs]
    out = [f"# {board.title}", ""]
    counts: dict[str, int] = {}
    for t in tabs:
        counts[t.state] = counts.get(t.state, 0) + 1
    handoffs = sum(1 for t in tabs if t.handoff_due)
    out.append(checked_line(now, tz, machine_summary(results)))
    summary = [f"{counts.get(s, 0)} {s}" for s in (STATE_WAITING, STATE_BLOCKED, STATE_STALLED, STATE_WORKING,
                                                   STATE_SCHEDULED, STATE_IDLE, STATE_STALE)]
    out.append(f"{' · '.join(summary)} · {handoffs} Handoff due")
    out += list(board.see_also)
    out.append("")

    open_asks = [a for a in asks if a.status == "open"]
    off = sum(1 for a in open_asks if not a.in_format)
    out.append(f"## Open asks ({len(open_asks)}{f', {off} need format' if off else ''})")
    out.append("")
    if open_asks:
        out.append("| Lane | ID | Ask | From | Default if no answer | Deadline (ET) | Status |")
        out.append("|---|---|---|---|---|---|---|")
        never = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
        for a in sorted(open_asks, key=lambda a: (a.deadline_at or never, a.lane, a.id)):
            deadline = cell(a.deadline or "none") + (" **(past: default applies)**" if a.overdue else "")
            status = cell(a.status_text) if a.in_format else f"**needs format** ({cell(a.status_text) or 'no status'})"
            out.append(f"| {cell(a.lane)} | {cell(a.id)} | {cell(a.ask, 200)} | {cell(a.from_)} | {cell(a.default)} | {deadline} | {status} |")
        if off:
            out.append("")
            out.append(f"**needs format**: {off} row(s) don't follow the `_asks.md` format in the lane `_rules.md` "
                       "(status must start with open, answered, defaulted or dropped; deadline must be a date). "
                       "The lane PM should fix them; until then they're listed here so nothing is lost.")
    else:
        out.append("None. PMs add asks to their lane's `_asks.md`.")
    if orphan_markers:
        out.append("")
        out.append("Open markers with no matching tab:")
        out.append("")
        for m in sorted(orphan_markers, key=lambda m: (m.at, m.id), reverse=True):
            out.append(f"- `{m.path.name}` ({m.kind.lower()}, {fmt_et(m.at, tz)}): {cell(m.first_line)}")
    out.append("")

    out.append("## Tabs")
    out.append("")
    out.append("| Machine | Session › Tab | State | Note | Agent · context | Last activity (ET) |")
    out.append("|---|---|---|---|---|---|")
    out += host_problem_rows(results, 6)
    live = [t for t in tabs if t.state != STATE_STALE]
    stale = [t for t in tabs if t.state == STATE_STALE]
    for t in sorted(live, key=lambda t: (STATE_ORDER.get(t.state, 9), t.machine, t.session, t.tab, t.pane_index)):
        note = t.note or (f"screen unreadable: {t.screen_error}" if t.screen_error else "")
        out.append(f"| {cell(t.machine)} | {cell(t.where, 80)} | {state_cell(t)} | {cell(note)} | {cell(agent_cell(t))} | {fmt_et(t.last_activity, tz)} |")
    out.append("")
    if stale:
        out.append(f"## Stale: idle for {cfg.stale_hours:g}h or more ({len(stale)})")
        out.append("")
        out.append("Candidates to close. The board never closes tabs.")
        out.append("")
        out.append("| Machine | Session › Tab | Last activity (ET) | Agent · context | Note |")
        out.append("|---|---|---|---|---|")
        for t in sorted(stale, key=lambda t: (t.last_activity or t.first_seen or now, t.machine, t.where)):
            when = fmt_et(t.last_activity, tz) if t.last_activity else f"none seen since {fmt_et(t.first_seen, tz)}"
            out.append(f"| {cell(t.machine)} | {cell(t.where, 80)} | {when} | {cell(agent_cell(t))} | {cell(t.note, 100)} |")
        out.append("")

    if todoist is not None:
        if isinstance(todoist, TodoistLabelList):
            query = f"@{todoist.label}" + "".join(f" & !#{p}" for p in todoist.exclude_projects)
            out.append(f"## Todoist: @{cell(todoist.label)} ({len(todoist.tasks)})")
            out.append("")
            out.append(f"Read-only (`{cell(query)}`). The board never creates, closes or changes Todoist tasks.")
            out.append("")
            if not todoist.tasks:
                out.append("No open tasks.")
                out.append("")
            else:
                out.append("| Task | Project | Age | Due |")
                out.append("|---|---|---|---|")
                for task in todoist.tasks:
                    age = task.get("_age_days")
                    age_s = f"{age}d" if age is not None else "—"
                    due = task.get("_due")
                    if due is None:
                        due_s = "—"
                    elif due < todoist.today:
                        due_s = f"{due.isoformat()} **(overdue)**"
                    else:
                        due_s = due.isoformat()
                    out.append(f"| {cell(task.get('content'), 160)} | {cell(task.get('_project') or '—', 60)} | {age_s} | {due_s} |")
                out.append("")
        else:
            label_cfg = board.todoist.get("label") if isinstance(board.todoist, dict) else None
            if label_cfg:
                out.append(f"## Todoist: @{cell(label_cfg)}")
            else:
                out.append("## Todoist inbox (Noah)")
            out.append("")
            out.append("Read-only. The board never creates, closes or changes Todoist tasks.")
            out.append("")
            if isinstance(todoist, str):
                out.append(todoist)
                out.append("")
            elif not any(tasks for _, tasks in todoist):
                out.append("No open tasks.")
                out.append("")
            else:
                for project, tasks in todoist:
                    out.append(f"### {cell(project)} ({len(tasks)})")
                    out.append("")
                    if not tasks:
                        out.append("None.")
                    for task in tasks:
                        labels = " ".join(f"`{cell(l)}`" for l in task.get("labels") or [])
                        due = (task.get("due") or {}).get("date")
                        bits = [cell(task.get("content"), 160)]
                        if task.get("_project"):
                            bits.append(f"_{cell(task['_project'])}_")
                        if due:
                            bits.append(f"due {cell(due)}")
                        if labels:
                            bits.append(labels)
                        out.append("- " + " · ".join(bits))
                    out.append("")

    out += legend(cfg)
    return "\n".join(out) + "\n"


def legend(cfg: Config) -> list[str]:
    return [
        "## How states are read",
        "",
        "- **Blocked**: Rex reports an error, an open `<task>.BLOCKED` marker matches the tab, or its last message starts with BLOCKED.",
        "- **Waiting on Noah**: only an open row in a lane `_asks.md` whose `from` is this tab, or a real Rex prompt (Rex reports the tab blocked on a question, permission or sign-in). The tab's text is not read for asks.",
        "- **Working**: Rex reports working, or subagents are working.",
        "- **Scheduled**: an armed systemd timer on this machine has the tab's task id in its name (`lane-12h-….timer`), or an open `<task>.SCHEDULED` marker matches it. Wins over Stalled.",
        f"- **Stalled**: working, or holding an open task (`<task>-…-TASK.md` with no `<task>.DONE`), with no change for {cfg.stall_hours:g} hours, and nothing scheduled.",
        f"- **Idle**: anything else. **Stale**: idle with no activity for {cfg.stale_hours:g} hours; listed in its own section. **Handoff due**: context above {cfg.handoff_context_pct:g}%.",
        "- Last activity is the latest of Rex's last status change, the last screen change this board saw, and the task's files. Generated every 15 minutes by `rex-status-board` (no model calls); edits here are overwritten.",
        "",
    ]


def status_signal(t: Tab) -> str:
    if t.read_error:
        return STATE_UNREAD
    if t.rex_state == "error":
        return "**Error**"
    if t.rex_state == "blocked":
        return "**Waiting for input**"
    if t.rex_state == "working" or t.children_working:
        return STATE_WORKING
    return STATE_IDLE


def render_status_only(cfg: Config, board: BoardConfig, results: list[HostResult], now: dt.datetime) -> str:
    """Labels, program and Rex status only: no screen content, titles, messages, model or context."""
    tz = cfg.timezone
    tabs = [t for r in results for t in r.tabs]
    out = [f"# {board.title}", ""]
    out.append(checked_line(now, tz, machine_summary(results)))
    out.append("Rex status only: screens and titles are never requested from these tabs. "
               "Status messages and paths that Rex includes in its replies are discarded, never shown or kept.")
    out += list(board.see_also)
    out.append("")
    out.append("| Machine | Session › Tab | Status | Program | Since (ET) |")
    out.append("|---|---|---|---|---|")
    out += host_problem_rows(results, 5)
    order = {"**Error**": 0, "**Waiting for input**": 0, STATE_WORKING: 1, STATE_UNREAD: 2, STATE_IDLE: 3}
    for t in sorted(tabs, key=lambda t: (order.get(status_signal(t), 3), t.machine, t.session, t.tab, t.pane_index)):
        program = t.program if t.program and t.program != "unknown" else "—"
        out.append(f"| {cell(t.machine)} | {cell(t.where, 80)} | {status_signal(t)} | {cell(program)} | {fmt_et(t.status_at, tz)} |")
    out.append("")
    out.append("Working: Rex reports working or subagents working. Waiting for input: Rex reports blocked. "
               "Idle: anything else. Generated every 15 minutes by `rex-status-board`; edits here are overwritten.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Writing


CHANGED_PLACEHOLDER = "@@CHANGED@@"


def checked_line(now: dt.datetime, tz: ZoneInfo, machines: str) -> str:
    """The board's time line. Rewritten every run, so a stopped timer shows as an old "Checked" time."""
    return f"Checked {fmt_et(now, tz)} ET (every 15 min) · content last changed {CHANGED_PLACEHOLDER} ET · {machines}"


def content_key(text: str) -> str:
    """Hash of a board without its time line: tells a content change from a routine check."""
    body = "\n".join(l for l in text.splitlines() if not l.startswith(("Checked ", "Updated ")))
    return hashlib.sha256(body.encode()).hexdigest()


def open_dir_nofollow(directory: Path) -> int:
    """Open an absolute directory path one component at a time, never following a symlink.

    Missing directories are created on the way. Raises OSError (ELOOP or
    ENOTDIR) if any component is a symlink or not a directory."""
    if not directory.is_absolute():
        raise OSError(f"{directory} is not an absolute path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in directory.parts[1:]:
            try:
                nxt = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=fd)
                nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def write_board(path: Path, text: str) -> None:
    """Atomic write (temp file + rename), every run: the "Checked" time always moves.

    The directory is opened component by component without following any
    symlink, and the read, the temp file and the rename all go through that
    descriptor, so no directory swapped for a symlink can redirect it. A board that is a symlink
    or not a regular file is refused. Keeps an existing file's permissions;
    a new board is 0600."""
    dfd = open_dir_nofollow(path.parent)
    try:
        name, mode = path.name, 0o600
        try:
            st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            st = None
        if st is not None:
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"{path} is a symlink or not a regular file; not writing through it")
            mode = stat.S_IMODE(st.st_mode)
        tmp = f".{name}.{os.getpid()}.{int(time.time() * 1000)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
                f.flush()
                os.fchmod(f.fileno(), mode)
                os.fsync(f.fileno())
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp, dir_fd=dfd)
            raise
        os.fsync(dfd)
    finally:
        os.close(dfd)


def append_log(state_dir: Path, lines: list[str]) -> None:
    log = state_dir / "board.log"
    with contextlib.suppress(OSError):
        if log.exists() and log.stat().st_size > LOG_MAX_BYTES:
            os.replace(log, state_dir / "board.log.1")
    with open(log, "a") as f:
        for line in lines:
            f.write(line.rstrip() + "\n")


# ---------------------------------------------------------------------------
# Main


def build_boards(cfg: Config, results: list[HostResult], now: dt.datetime, log: list[str]) -> dict[str, str]:
    texts: dict[str, str] = {}
    for board in cfg.boards.values():
        mine = [r for r in results if r.host.board == board.name]
        if board.status_only:
            texts[board.name] = render_status_only(cfg, board, mine, now)
            continue
        asks = [a for p in board.asks for a in read_asks(p, cfg.timezone, log)]
        markers, open_tasks, task_mtime = scan_markers(board.marker_dirs)
        default_machine = mine[0].host.name.lower() if mine else ""
        # Timers are this machine's: they apply to the board's local host only.
        local = next((r.host.name.lower() for r in mine if r.host.server is None), "")
        timers = armed_timers(cfg, now, log) if local else {}
        tabs = [t for r in mine for t in r.tabs]
        for t in tabs:
            classify(t, cfg, now, asks, markers, open_tasks, task_mtime, default_machine,
                     timers if t.machine.lower() == local else {})
        matched = {tab_task_id(t) for t in tabs}
        orphans = [m for m in markers if m.id not in matched]
        todo = todoist_open_tasks(cfg, board.todoist, today=now.astimezone(cfg.timezone).date()) if board.todoist else None
        texts[board.name] = render_main(cfg, board, mine, asks, orphans, todo, now)
    return texts


def run(cfg: Config, state_dir: Path, dry_run: bool) -> int:
    started = time.monotonic()
    now = dt.datetime.now(dt.timezone.utc)
    stamp = f"{now:%Y-%m-%dT%H:%M:%SZ}"
    log: list[str] = []
    try:
        prev = json.loads((state_dir / "state.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        prev = {}

    results = collect_all(cfg)
    capture_screens(cfg, results)
    tabs = [t for r in results for t in r.tabs]
    prev_tabs = prev.get("tabs", {}) if isinstance(prev, dict) and prev.get("v") == STATE_VERSION else {}
    tab_state = update_activity(tabs, prev_tabs, now)
    texts = build_boards(cfg, results, now, log)

    prev_boards = prev.get("boards", {}) if isinstance(prev, dict) and isinstance(prev.get("boards"), dict) else {}
    board_state: dict[str, Any] = {}
    changed: list[str] = []
    for name, text in list(texts.items()):
        key = content_key(text)
        p = prev_boards.get(name) or {}
        changed_at = parse_time(p.get("changed_at")) if p.get("key") == key else None
        if changed_at is None:
            changed_at = now
            changed.append(name)
        board_state[name] = {"key": key, "changed_at": changed_at.isoformat()}
        texts[name] = text.replace(CHANGED_PLACEHOLDER, fmt_et(changed_at, cfg.timezone), 1)

    if dry_run:
        for text in texts.values():
            sys.stdout.write(text + "\n")
        for l in log:
            print(f"warning: {l}", file=sys.stderr)
        return 0

    exit_code = 0
    for name, text in texts.items():
        try:
            write_board(cfg.boards[name].path, text)
        except OSError as e:
            log.append(f"board {name}: write failed: {e}")
            board_state[name] = prev_boards.get(name, {})
            exit_code = 1
    state_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".state.", dir=state_dir)
    with os.fdopen(fd, "w") as f:
        json.dump({"v": STATE_VERSION, "last_run": now.isoformat(), "tabs": tab_state, "boards": board_state}, f, indent=1)
    os.replace(tmp, state_dir / "state.json")
    per_host = " ".join(f"{r.host.name}={'offline' if r.offline else len(r.tabs)}{'(partial)' if r.gaps else ''}"
                        for r in results)
    lines = [f"{stamp} run {time.monotonic() - started:.1f}s {per_host} "
             f"changed=[{','.join(changed)}] unchanged=[{','.join(n for n in texts if n not in changed)}]"]
    for r in results:
        if r.offline:
            lines.append(f"{stamp}   {r.host.name} offline: {r.offline}")
        lines += [f"{stamp}   {r.host.name} not read: {g}" for g in r.gaps]
    lines += [f"{stamp}   {l}" for l in log]
    append_log(state_dir, lines)
    return exit_code


def print_host_ids(config_path: Path) -> int:
    """Read-only: which Rex host ids each configured server's blocks run on. Never reads screens."""
    try:
        raw = json.loads(config_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"rex-status-board: can't read {config_path}: {e}", file=sys.stderr)
        return 1
    cfg = Config(hosts=(), boards={}, timezone=ZoneInfo("UTC"), stall_hours=2, handoff_context_pct=70,
                 rex_bin=str(raw.get("rex_bin", "rex")), todoist_bin="todoist", systemctl_bin="systemctl",
                 timeout_s=15, host_budget_s=60)
    for h in raw.get("hosts") or []:
        server = h.get("server", h.get("rexboard_host"))
        server = None if server in (None, "", "local") else server
        res = collect_host(cfg, HostConfig(name=str(h.get("name")), board="", capture=False, server=server))
        ids = sorted({t.host_id for t in res.tabs if t.host_id})
        print(f"{h.get('name')}: {'offline' if res.offline else ', '.join(ids) or 'no blocks'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rex-status-board", description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", type=Path, default=None, help="default: $XDG_CONFIG_HOME/rex-status-board/config.json")
    ap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    ap.add_argument("--dry-run", action="store_true", help="print the boards; write nothing (no state, log or lock)")
    ap.add_argument("--check-config", action="store_true", help="validate the config and exit")
    ap.add_argument("--host-ids", action="store_true",
                    help="print the Rex host ids of each configured host's blocks (for host_id) and exit")
    args = ap.parse_args(argv)
    config_path = args.config or default_config_path()
    if args.host_ids:
        return print_host_ids(config_path)
    try:
        cfg = load_config(config_path)
    except BoardError as e:
        print(e, file=sys.stderr)
        return 1
    if args.check_config:
        print(f"rex-status-board: config ok: {config_path} ({len(cfg.hosts)} hosts, {len(cfg.boards)} boards)")
        return 0
    if args.dry_run:
        return run(cfg, args.state_dir, dry_run=True)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    with open(args.state_dir / "run.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("rex-status-board: another run is in progress", file=sys.stderr)
            return 3
        return run(cfg, args.state_dir, dry_run=False)


if __name__ == "__main__":
    sys.exit(main())
