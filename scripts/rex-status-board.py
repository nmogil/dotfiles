#!/usr/bin/env python3
"""rex-status-board: write Markdown status boards of every Rex tab across hosts.

One run collects state from Rex (through `rexboard ls --direct` for the hosts
rexboard knows, and Rex's own API for the others), reads the lanes' asks files
and wait/blocked markers, and writes one board per configured board file. It
makes no model calls. A systemd user timer runs it every 15 minutes (see
docs/rex-status-board.md).

Config: JSON at ~/.config/rex-status-board/config.json, or --config PATH.
Template: config/rex-status-board/config.example.json. Hosts, paths and board
names live only in that local file.

States (one per tab):
  Blocked          Rex reports `error`, an open <id>.BLOCKED marker names the
                   tab, or the tab's last message starts with "BLOCKED".
  Waiting on Noah  Rex reports `blocked` (a question, permission or sign-in),
                   an open ask in a lane _asks.md is from this tab, an open
                   <id>.WAITING marker names it, or its last message ends on a
                   question.
  Working          Rex reports `working`, or subagents report working.
  Stalled          Working, or holding an open task, with no change for
                   `stall_hours` (default 2).
  Idle             Anything else.
  Handoff due is a flag on top of the state: context above
  `handoff_context_pct` (default 70).

Status-only hosts (`"capture": false`) are never asked for screen content: the
board shows their labels, the program in the pane and Rex's status only.

Exit codes: 0 ran (boards written or unchanged), 1 a board could not be
written or the config is invalid, 2 bad usage, 3 another run holds the lock.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

DEFAULT_CONFIG = Path.home() / ".config/rex-status-board/config.json"
DEFAULT_STATE_DIR = Path.home() / ".local/state/board"
LOG_MAX_BYTES = 1_000_000

STATE_BLOCKED = "Blocked"
STATE_WAITING = "Waiting on Noah"
STATE_WORKING = "Working"
STATE_STALLED = "Stalled"
STATE_IDLE = "Idle"
STATE_OFFLINE = "offline"
STATE_ORDER = {STATE_BLOCKED: 0, STATE_WAITING: 1, STATE_STALLED: 2, STATE_WORKING: 3, STATE_IDLE: 4}

ASK_STATUSES = ("open", "answered", "defaulted", "dropped")
ASK_COLUMNS = ("id", "ask", "from", "default", "deadline", "status")
TASK_ID_RE = re.compile(r"^([0-9]{1,3}[a-z]?)\b", re.IGNORECASE)
FOOTER_RULE_RE = re.compile(r"^\s?─{20,}\s*$")
# Pi's footer: "anthropic claude-opus-5-5 · high │ ━━━━ 404k ● 40.4%/1.0M"
PI_FOOTER_RE = re.compile(
    r"^\s*(?P<provider>[\w.-]+)\s+(?P<model>[\w.:/@-]+)(?:\s+·\s+(?P<effort>[\w-]+))?\s+│"
    r"(?:.*?(?P<pct>\d+(?:\.\d+)?)%/)?"
)
EDITOR_TOP_RE = re.compile(r"^\s?▄{20,}\s*$")
AGENT_PROGRAMS = ("pi", "claude", "codex", "opencode", "gemini", "amp", "aider")
STARTUP_NOISE = ("Warning: MCP servers need attention", "Run /mcp to fix")
BOX_CHARS = "│┌└┐┘├┤─━▄▀•●○◷✎➔"


class BoardError(Exception):
    """A problem that stops one board or the whole run."""


# ---------------------------------------------------------------------------
# Config


@dataclasses.dataclass(frozen=True)
class HostConfig:
    name: str            # label shown in the Machine column
    board: str           # which board the host's rows go to
    capture: bool        # may we read the tab's screen?
    rexboard_host: str | None = None   # "local" or a `rex hosts` label
    server: str | None = None          # Rex server address for the direct path


@dataclasses.dataclass(frozen=True)
class BoardConfig:
    name: str
    path: Path
    title: str
    status_only: bool
    asks: tuple[Path, ...]
    marker_dirs: tuple[Path, ...]
    todoist_project: str | None
    see_also: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Config:
    hosts: tuple[HostConfig, ...]
    boards: dict[str, BoardConfig]
    timezone: ZoneInfo
    stall_hours: float
    handoff_context_pct: float
    rex_bin: str
    rexboard_bin: str
    todoist_bin: str
    timeout_s: float


def _expand(p: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(p)))


def load_config(path: Path) -> Config:
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raise BoardError(f"rex-status-board: config not found: {path} (copy config/rex-status-board/config.example.json)")
    except json.JSONDecodeError as e:
        raise BoardError(f"rex-status-board: config is not valid JSON: {path}: {e}")
    boards: dict[str, BoardConfig] = {}
    for name, b in (raw.get("boards") or {}).items():
        if "path" not in b:
            raise BoardError(f"rex-status-board: board {name!r} has no path")
        boards[name] = BoardConfig(
            name=name,
            path=_expand(b["path"]),
            title=b.get("title") or "Status board",
            status_only=bool(b.get("status_only", False)),
            asks=tuple(_expand(p) for p in b.get("asks", [])),
            marker_dirs=tuple(_expand(p) for p in b.get("marker_dirs", [])),
            todoist_project=(b.get("todoist") or {}).get("project"),
            see_also=tuple(b.get("see_also", [])),
        )
    if not boards:
        raise BoardError("rex-status-board: config has no boards")
    hosts = []
    for h in raw.get("hosts") or []:
        if h.get("board") not in boards:
            raise BoardError(f"rex-status-board: host {h.get('name')!r} names unknown board {h.get('board')!r}")
        if not (h.get("rexboard_host") or h.get("server")):
            raise BoardError(f"rex-status-board: host {h.get('name')!r} needs rexboard_host or server")
        status_only = boards[h["board"]].status_only
        hosts.append(HostConfig(
            name=h["name"],
            board=h["board"],
            # A status-only board never captures, whatever the host says.
            capture=bool(h.get("capture", False)) and not status_only,
            rexboard_host=h.get("rexboard_host"),
            server=h.get("server"),
        ))
    if not hosts:
        raise BoardError("rex-status-board: config has no hosts")
    return Config(
        hosts=tuple(hosts),
        boards=boards,
        timezone=ZoneInfo(raw.get("timezone", "America/New_York")),
        stall_hours=float(raw.get("stall_hours", 2)),
        handoff_context_pct=float(raw.get("handoff_context_pct", 70)),
        rex_bin=raw.get("rex_bin", "rex"),
        rexboard_bin=raw.get("rexboard_bin", "rexboard"),
        todoist_bin=raw.get("todoist_bin", "todoist"),
        timeout_s=float(raw.get("timeout_s", 20)),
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
        return CmdResult(False, "", f"{argv[0]}: timed out after {timeout:.0f}s")
    return CmdResult(p.returncode == 0, p.stdout, p.stderr.strip())


def short_error(err: str) -> str:
    line = next((l for l in err.splitlines() if l.strip()), "no output")
    return line.strip()[:120]


class Rex:
    """Rex CLI calls for one server. Never autostarts a server."""

    def __init__(self, cfg: Config, server: str | None):
        self.cfg = cfg
        self.server = server

    def _base(self) -> list[str]:
        argv = [self.cfg.rex_bin, "--autostart=false", f"--timeout={int(self.cfg.timeout_s)}s"]
        if self.server:
            argv += ["-S", self.server]
        return argv

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        argv = self._base() + ["api", "call", method]
        if params is not None:
            argv.append(json.dumps(params))
        r = run_cmd(argv, self.cfg.timeout_s + 5)
        if not r.ok:
            raise BoardError(short_error(r.err))
        try:
            return json.loads(r.out)
        except json.JSONDecodeError:
            raise BoardError(f"{method}: reply was not JSON")

    def block(self, session_id: str, block_id: str, method: str, args: dict[str, Any] | None = None) -> Any:
        params: dict[str, Any] = {"session_id": session_id, "block_id": block_id, "method": method}
        if args:
            params["args"] = args
        return self.call("block.method", params)

    def reachable(self) -> str | None:
        """None when the server answers, else a short reason."""
        try:
            self.call("server.version")
            return None
        except BoardError as e:
            return str(e)

    def live_screen(self, session_id: str, block_id: str) -> str:
        reply = self.block(session_id, block_id, "format", {
            "format": "text", "trim": True,
            "area": {"from": {"tag": "active", "x": 0, "y": 0}},
        })
        return reply.get("content") or ""


# ---------------------------------------------------------------------------
# Tab rows


@dataclasses.dataclass
class Tab:
    machine: str
    host_key: str        # host part of the row key
    session: str
    session_id: str
    tab: str
    window_id: str
    block_id: str
    pane_index: int = 1
    panes_in_tab: int = 1
    program: str = ""
    rex_state: str = "unknown"     # idle/working/done/blocked/error/unknown
    rex_kind: str | None = None
    children_working: int = 0
    status_at: dt.datetime | None = None
    status_at_estimated: bool = True
    # Screen-derived (capture hosts only)
    model: str | None = None
    effort: str | None = None
    context_pct: float | None = None
    last_line: str | None = None
    ends_on_question: bool = False
    says_blocked: bool = False
    screen_hash: str | None = None
    screen_error: str | None = None
    # Derived
    state: str = STATE_IDLE
    handoff_due: bool = False
    note: str = ""
    last_activity: dt.datetime | None = None

    @property
    def key(self) -> str:
        return f"{self.host_key}/{self.block_id}"

    @property
    def where(self) -> str:
        label = f"{self.session} › {self.tab}"
        if self.panes_in_tab > 1:
            label += f" (pane {self.pane_index})"
        return label


def parse_time(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    s = s.strip()
    # Python 3.10 fromisoformat can't take "Z" or nanoseconds.
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$", s)
    if not m:
        return None
    base, frac, tz = m.groups()
    frac = (frac or "")[:7]
    tz = "+00:00" if tz in (None, "Z") else tz
    try:
        return dt.datetime.fromisoformat(base + frac + tz).astimezone(dt.timezone.utc)
    except ValueError:
        return None


def collect_rexboard(cfg: Config, hosts: list[HostConfig], log: list[str]) -> tuple[list[Tab], dict[str, str]]:
    """Rows for hosts rexboard knows, from one `rexboard ls --direct` snapshot.

    Returns (tabs, offline reasons by machine name)."""
    tabs: list[Tab] = []
    offline: dict[str, str] = {}
    live: list[HostConfig] = []
    for h in hosts:
        server = None if h.rexboard_host == "local" else h.rexboard_host
        reason = Rex(cfg, server).reachable()
        if reason:
            offline[h.name] = reason
        else:
            live.append(h)
    if not live:
        return tabs, offline
    # Ask for each live host separately when any host is down, so rexboard
    # never tries an unreachable host (or, for `local`, starts a server).
    if len(live) == len(hosts) and len(hosts) > 1:
        calls = [None]
    else:
        calls = [h.rexboard_host for h in live]
    by_rb_host = {h.rexboard_host: h for h in live}
    for rb_host in calls:
        argv = [cfg.rexboard_bin, "ls", "--direct", "--json", "--all"]
        if rb_host:
            argv += ["--host", rb_host]
        r = run_cmd(argv, cfg.timeout_s * 3)
        if not r.ok:
            for h in live if rb_host is None else [by_rb_host[rb_host]]:
                offline[h.name] = f"rexboard: {short_error(r.err)}"
            continue
        try:
            rows = json.loads(r.out)
        except json.JSONDecodeError:
            log.append("rexboard ls: reply was not JSON")
            continue
        for row in rows:
            h = by_rb_host.get(row.get("host"))
            if not h:
                continue  # a `rex hosts` entry not on any board
            tabs.append(tab_from_rexboard(h, row))
    number_panes(tabs)
    return tabs, offline


def tab_from_rexboard(h: HostConfig, row: dict[str, Any]) -> Tab:
    children = row.get("children") or {}
    estimated = bool(row.get("since_estimated", True))
    usage = row.get("usage") or {}
    t = Tab(
        machine=h.name,
        host_key=h.name,
        session=row.get("session") or "?",
        session_id=row.get("session_id") or "",
        tab=row.get("tab") or "?",
        window_id=row.get("window_id") or "",
        block_id=row.get("block_id") or "",
        program=row.get("harness") or row.get("process") or "",
        rex_state=row.get("state") or "unknown",
        rex_kind=row.get("kind"),
        children_working=int(children.get("working", 0) or 0),
        # updated_at is Rex's own time for the status record; since is rexboard's
        # view of the last state change, which it estimates for rows it just met.
        status_at=parse_time(row.get("updated_at")) or (None if estimated else parse_time(row.get("since"))),
        status_at_estimated=estimated and not row.get("updated_at"),
    )
    if isinstance(usage, dict):
        t.model = usage.get("model") or None
        ctx = usage.get("context_pct", usage.get("ctx"))
        if isinstance(ctx, (int, float)):
            t.context_pct = float(ctx)
    return t


def collect_direct(cfg: Config, h: HostConfig, log: list[str]) -> tuple[list[Tab], str | None]:
    """Rows for a host rexboard doesn't watch, from Rex's API on that server."""
    rex = Rex(cfg, h.server)
    reason = rex.reachable()
    if reason:
        return [], reason
    tabs: list[Tab] = []
    try:
        sessions = rex.call("session.list").get("sessions", [])
    except BoardError as e:
        return [], str(e)
    for s in sessions:
        sid, slabel = s.get("session_id"), s.get("label") or "?"
        try:
            view = rex.call("session.view", {"session_id": sid})
        except BoardError as e:
            log.append(f"{h.name}: session.view {slabel}: {e}")
            continue
        for w in view.get("windows", []):
            for layer in w.get("layers", []):
                for b in layer.get("blocks", []):
                    t = Tab(machine=h.name, host_key=h.name, session=slabel, session_id=sid,
                            tab=w.get("label") or "?", window_id=w.get("window_id") or "",
                            block_id=b.get("block_id") or "")
                    try:
                        records = rex.block(sid, t.block_id, "program_status").get("records", [])
                    except BoardError:
                        records = []  # not a terminal block, or it has none
                    apply_status_records(t, records)
                    if not t.program:
                        try:
                            fg = (rex.block(sid, t.block_id, "process").get("foreground") or {})
                            t.program = fg.get("argv0") or fg.get("name") or ""
                        except BoardError:
                            pass
                    tabs.append(t)
    number_panes(tabs)
    return tabs, None


def apply_status_records(t: Tab, records: list[dict[str, Any]]) -> None:
    """Rex program_status records -> state, kind, program, time. Same reading as rexboard."""
    if not records:
        return
    root = next((r for r in records if not r.get("id")), records[0])
    blocked = next((r for r in records if r.get("state") == "blocked"), None)
    chosen = blocked or root
    t.rex_state = chosen.get("state") or "unknown"
    t.rex_kind = chosen.get("kind")
    t.program = root.get("effective_app") or root.get("app") or t.program
    t.children_working = sum(1 for r in records if r.get("id") and r.get("state") == "working")
    times = [parse_time(r.get("updated_at")) for r in records]
    times = [x for x in times if x]
    if times:
        t.status_at = max(times)
        t.status_at_estimated = False


def number_panes(tabs: list[Tab]) -> None:
    by_window: dict[tuple[str, str], list[Tab]] = {}
    for t in tabs:
        by_window.setdefault((t.host_key, t.window_id), []).append(t)
    for group in by_window.values():
        for i, t in enumerate(group, 1):
            t.pane_index, t.panes_in_tab = i, len(group)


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
    t.screen_hash = hashlib.sha256("\n".join(l.rstrip() for l in body).encode()).hexdigest()[:16]
    is_agent = t.model is not None or t.program.lower() in AGENT_PROGRAMS
    if not is_agent:
        return  # a shell or another program: its screen is not a message
    # The last paragraph of plain text: skip tool boxes, spinners and blanks.
    para: list[str] = []
    for raw in reversed(body):
        s = raw.strip()
        if not s:
            if para:
                break
            continue
        if s[0] in "│┌└├─━▄▀" or s.startswith(("○ ", "◷", "⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")):
            if para:
                break
            continue
        para.append(clean_line(raw))
    para.reverse()
    text = " ".join(p for p in para if p)
    if any(text.startswith(n) for n in STARTUP_NOISE):
        text = ""
    if text:
        t.last_line = text
        t.ends_on_question = text.rstrip(" *_`)\"'”").endswith("?")
        t.says_blocked = bool(re.match(r"^\W*BLOCKED\b", para[0]))


def capture_tabs(cfg: Config, h: HostConfig, tabs: list[Tab]) -> None:
    if not h.capture:
        return
    server = h.server if h.server else (None if h.rexboard_host == "local" else h.rexboard_host)
    rex = Rex(cfg, server)
    for t in tabs:
        if not t.session_id or not t.block_id:
            continue
        try:
            read_screen(t, rex.live_screen(t.session_id, t.block_id))
        except BoardError as e:
            t.screen_error = str(e)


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
                h = h % 12 + (12 if ampm.lower() == "pm" else 0)
        return dt.datetime(date.year, date.month, date.day, h, mi, tzinfo=tz).astimezone(dt.timezone.utc)
    except ValueError:
        return None


def read_asks(path: Path, tz: ZoneInfo, log: list[str]) -> list[Ask]:
    """Rows of every asks table: | id | ask | from | default if no answer | deadline | status |

    A row whose status doesn't start with open/answered/defaulted/dropped is
    kept as open and flagged, so a file that is half converted still shows."""
    lane = path.parent.name
    try:
        text = path.read_text()
    except FileNotFoundError:
        return []
    asks: list[Ask] = []
    header: list[str] | None = None
    for n, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("|"):
            header = None if not line.strip() else header
            continue
        cells = split_row(line)
        if header is None:
            names = [(c.lower().split() or [""])[0] for c in cells]
            if {"id", "ask", "status"} <= set(names):
                header = names
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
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
            a.in_format = False
        if a.deadline_at is None and a.deadline.strip().lower() not in NO_DEADLINE:
            log.append(f"{path.name}:{n}: {a.id}: deadline {a.deadline!r} is not a date")
            a.in_format = False
        asks.append(a)
    return asks


def norm_where(s: str) -> str:
    """"mac:lane-b › Build PM (P-3)" -> "lane-b › build pm"."""
    s = s.lower().replace("`", "")
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s)            # trailing "(note)"
    s = re.sub(r"\s*(?:->|→|>)\s*", " › ", s)
    s = re.sub(r"^[a-z0-9.-]+:", "", s)                # optional "machine:" prefix
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# Markers: <id>.WAITING / <id>.BLOCKED / <id>.DONE and <id>-*-TASK.md


@dataclasses.dataclass
class Marker:
    id: str
    kind: str          # WAITING or BLOCKED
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


def scan_markers(dirs: Iterable[Path]) -> tuple[list[Marker], set[str], dict[str, float]]:
    """Open markers, ids with an open task, and the newest change time per task id."""
    markers: list[Marker] = []
    open_tasks: set[str] = set()
    task_mtime: dict[str, float] = {}
    for root in dirs:
        if not root.is_dir():
            continue
        for d in walk_dirs(root, depth=2):
            try:
                names = os.listdir(d)
            except OSError:
                continue
            files = {n: d / n for n in names}
            done = {n[:-5].lower(): files[n].stat().st_mtime for n in names if n.endswith(".DONE")}
            for n, p in files.items():
                m = re.match(r"^(.+)\.(WAITING|BLOCKED)$", n)
                if m:
                    mid = m.group(1).lower()
                    st = p.stat()
                    if mid in done and done[mid] >= st.st_mtime:
                        continue
                    try:
                        first = next((l.strip() for l in p.read_text(errors="replace").splitlines() if l.strip()), "")
                    except OSError:
                        first = ""
                    markers.append(Marker(mid, m.group(2), p, first[:160],
                                          dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc)))
                m = re.match(r"^([0-9]{1,3}[a-z]?)-.*-TASK\.md$", n, re.IGNORECASE)
                if m and m.group(1).lower() not in done:
                    open_tasks.add(m.group(1).lower())
            for n, p in files.items():
                m = TASK_ID_RE.match(n)
                if m and (n.lower().startswith(m.group(1).lower() + "-") or n.lower().startswith(m.group(1).lower() + ".")):
                    tid = m.group(1).lower()
                    with contextlib.suppress(OSError):
                        task_mtime[tid] = max(task_mtime.get(tid, 0.0), p.stat().st_mtime)
    return markers, open_tasks, task_mtime


def tab_task_id(t: Tab) -> str | None:
    m = TASK_ID_RE.match(t.tab.strip())
    return m.group(1).lower() if m else None


# ---------------------------------------------------------------------------
# State


def classify(t: Tab, cfg: Config, now: dt.datetime, asks: list[Ask], markers: list[Marker],
             open_tasks: set[str], task_mtime: dict[str, float]) -> None:
    where = norm_where(f"{t.session} › {t.tab}")
    my_asks = [a for a in asks if a.status == "open" and norm_where(a.from_) in (where, norm_where(t.session + " › " + t.tab.split(" ")[0]))]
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
    waiting_marker = next((m for m in my_markers if m.kind == "WAITING"), None)
    if t.rex_state == "error":
        t.state, t.note = STATE_BLOCKED, "Rex reports an error"
    elif blocked_marker:
        t.state, t.note = STATE_BLOCKED, f"{blocked_marker.path.name}: {blocked_marker.first_line}"
    elif t.says_blocked and not working:
        t.state, t.note = STATE_BLOCKED, t.last_line or "BLOCKED"
    elif t.rex_state == "blocked":
        kind = {"question": "a question", "permission": "a permission prompt", "auth": "a sign-in"}.get(t.rex_kind or "", "input")
        t.state, t.note = STATE_WAITING, f"Rex: waiting on {kind}"
    elif my_asks:
        a = my_asks[0]
        t.state, t.note = STATE_WAITING, f"ask {a.id}: {a.ask}"
    elif waiting_marker:
        t.state, t.note = STATE_WAITING, f"{waiting_marker.path.name}: {waiting_marker.first_line}"
    elif t.ends_on_question and not working:
        t.state, t.note = STATE_WAITING, t.last_line or ""
    elif working and stale:
        t.state, t.note = STATE_STALLED, f"working, no change for {fmt_duration(idle_for)}"
    elif working:
        t.state = STATE_WORKING
        t.note = f"{t.children_working} subagent(s) working" if t.children_working and t.rex_state != "working" else (t.last_line or "")
    elif tid in open_tasks and stale:
        t.state, t.note = STATE_STALLED, f"task {tid} open, no change for {fmt_duration(idle_for)}"
    else:
        t.state, t.note = STATE_IDLE, t.last_line or ""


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

    Remembers each tab's screen hash between runs in the state file."""
    seen: dict[str, Any] = {}
    for t in tabs:
        p = prev.get(t.key) or {}
        changed_at = parse_time(p.get("screen_changed_at"))
        if t.screen_hash:
            if p.get("screen_hash") != t.screen_hash or changed_at is None:
                # First sight: don't claim a change we didn't see; fall back to Rex's time.
                changed_at = now if p.get("screen_hash") else t.status_at
        candidates = [x for x in (t.status_at, changed_at) if x]
        t.last_activity = max(candidates) if candidates else None
        seen[t.key] = {
            "screen_hash": t.screen_hash or p.get("screen_hash"),
            "screen_changed_at": changed_at.isoformat() if changed_at else p.get("screen_changed_at"),
        }
    return seen


# ---------------------------------------------------------------------------
# Todoist (read-only)


def todoist_inbox(cfg: Config, project: str, log: list[str]) -> list[dict[str, Any]] | str:
    r = run_cmd([cfg.todoist_bin, "projects"], cfg.timeout_s)
    if not r.ok:
        return f"Todoist unavailable ({short_error(r.err)})"
    try:
        projects = json.loads(r.out)
        projects = projects.get("results", projects) if isinstance(projects, dict) else projects
        pid = next(p["id"] for p in projects if p.get("name") == project)
    except (json.JSONDecodeError, StopIteration, KeyError, TypeError):
        return f"Todoist project {project!r} not found"
    tasks: list[dict[str, Any]] = []
    cursor = None
    for _ in range(10):
        argv = [cfg.todoist_bin, "list", "--project-id", str(pid), "--limit", "200"]
        if cursor:
            argv += ["--cursor", cursor]
        r = run_cmd(argv, cfg.timeout_s)
        if not r.ok:
            return f"Todoist unavailable ({short_error(r.err)})"
        try:
            page = json.loads(r.out)
        except json.JSONDecodeError:
            return "Todoist reply was not JSON"
        items = page.get("results", []) if isinstance(page, dict) else page
        tasks += [t for t in items if not t.get("checked") and not t.get("is_deleted")]
        cursor = page.get("next_cursor") if isinstance(page, dict) else None
        if not cursor:
            break
    tasks.sort(key=lambda t: (t.get("child_order", 0), t.get("added_at") or ""))
    return tasks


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


def agent_cell(t: Tab, cfg: Config) -> str:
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


def render_main(cfg: Config, board: BoardConfig, tabs: list[Tab], offline: dict[str, str],
                hosts: list[HostConfig], asks: list[Ask], orphan_markers: list[Marker],
                todoist: list[dict[str, Any]] | str | None, now: dt.datetime) -> str:
    tz = cfg.timezone
    out = [f"# {board.title}", ""]
    counts: dict[str, int] = {}
    for t in tabs:
        counts[t.state] = counts.get(t.state, 0) + 1
    handoffs = sum(1 for t in tabs if t.handoff_due)
    machines = []
    for h in hosts:
        n = sum(1 for t in tabs if t.machine == h.name)
        machines.append(f"{h.name} offline" if h.name in offline else f"{h.name} {n} tab{'s' if n != 1 else ''}")
    out.append(f"Updated {fmt_et(now, tz)} ET · {' · '.join(machines)}")
    summary = [f"{counts.get(s, 0)} {s}" for s in (STATE_WAITING, STATE_BLOCKED, STATE_STALLED, STATE_WORKING, STATE_IDLE)]
    out.append(f"{' · '.join(summary)} · {handoffs} Handoff due")
    for s in board.see_also:
        out.append(s)
    out.append("")

    open_asks = [a for a in asks if a.status == "open"]
    out.append(f"## Open asks ({len(open_asks)})")
    out.append("")
    if open_asks:
        out.append("| Lane | ID | Ask | From | Default if no answer | Deadline (ET) | Status |")
        out.append("|---|---|---|---|---|---|---|")
        for a in sorted(open_asks, key=lambda a: (a.deadline_at or dt.datetime.max.replace(tzinfo=dt.timezone.utc), a.lane, a.id)):
            deadline = cell(a.deadline or "none") + (" **(past: default applies)**" if a.overdue else "")
            status = cell(a.status_text) + ("" if a.in_format else " ⚠")
            out.append(f"| {cell(a.lane)} | {cell(a.id)} | {cell(a.ask, 200)} | {cell(a.from_)} | {cell(a.default)} | {deadline} | {status} |")
        off = sum(1 for a in open_asks if not a.in_format)
        if off:
            out.append("")
            out.append(f"⚠ {off} ask(s) don't follow the `_asks.md` format in the lane `_rules.md` "
                       "(status must start with open, answered, defaulted or dropped; deadline must be a date). "
                       "They are shown as open.")
    else:
        out.append("None. PMs add asks to their lane's `_asks.md`.")
    if orphan_markers:
        out.append("")
        out.append("Open markers with no matching tab:")
        out.append("")
        for m in sorted(orphan_markers, key=lambda m: m.at, reverse=True):
            out.append(f"- `{m.path.name}` ({m.kind.lower()}, {fmt_et(m.at, tz)}): {cell(m.first_line)}")
    out.append("")

    out.append("## Tabs")
    out.append("")
    out.append("| Machine | Session › Tab | State | Note | Agent · context | Last activity (ET) |")
    out.append("|---|---|---|---|---|---|")
    for h in hosts:
        if h.name in offline:
            out.append(f"| {cell(h.name)} | — | {STATE_OFFLINE} | {cell(offline[h.name])} | — | — |")
    for t in sorted(tabs, key=lambda t: (STATE_ORDER.get(t.state, 9), t.machine, t.session, t.tab, t.pane_index)):
        note = t.note if not t.screen_error else (t.note or f"screen unreadable: {t.screen_error}")
        out.append(f"| {cell(t.machine)} | {cell(t.where, 80)} | {state_cell(t)} | {cell(note)} | {cell(agent_cell(t, cfg))} | {fmt_et(t.last_activity, tz)} |")
    out.append("")

    if todoist is not None:
        out.append("## Todoist inbox (Noah)")
        out.append("")
        out.append("Read-only. The board never creates, closes or changes Todoist tasks.")
        out.append("")
        if isinstance(todoist, str):
            out.append(todoist)
        elif not todoist:
            out.append("Empty.")
        else:
            for task in todoist:
                labels = " ".join(f"`{l}`" for l in task.get("labels") or [])
                due = (task.get("due") or {}).get("date")
                bits = [cell(task.get("content"), 160)]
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
        f"- **Blocked**: Rex reports an error, an open `<task>.BLOCKED` marker matches the tab, or its last message starts with BLOCKED.",
        f"- **Waiting on Noah**: Rex shows a question, permission or sign-in prompt, an open ask in a lane `_asks.md` is from this tab, an open `<task>.WAITING` marker matches it, or its last message ends on a question.",
        f"- **Working**: Rex reports working, or subagents are working.",
        f"- **Stalled**: working, or holding an open task (`<task>-…-TASK.md` with no `<task>.DONE`), with no change for {cfg.stall_hours:g} hours.",
        f"- **Idle**: anything else. **Handoff due**: context above {cfg.handoff_context_pct:g}%.",
        "- Last activity is the later of Rex's last status change, the last screen change this board saw, and the task's files. Generated every 15 minutes by `rex-status-board` (no model calls); edits here are overwritten.",
        "",
    ]


def render_status_only(cfg: Config, board: BoardConfig, tabs: list[Tab], offline: dict[str, str],
                       hosts: list[HostConfig], now: dt.datetime) -> str:
    """Labels, program and Rex status only: no screen content, model or context."""
    tz = cfg.timezone
    out = [f"# {board.title}", ""]
    machines = []
    for h in hosts:
        n = sum(1 for t in tabs if t.machine == h.name)
        machines.append(f"{h.name} offline" if h.name in offline else f"{h.name} {n} tab{'s' if n != 1 else ''}")
    out.append(f"Updated {fmt_et(now, tz)} ET · {' · '.join(machines)}")
    out.append("Rex status only: no screen content is read from these tabs.")
    for s in board.see_also:
        out.append(s)
    out.append("")
    out.append("| Machine | Session › Tab | Program | Status | Since (ET) |")
    out.append("|---|---|---|---|---|")
    for h in hosts:
        if h.name in offline:
            out.append(f"| {cell(h.name)} | — | — | {STATE_OFFLINE} | — |")

    def signal(t: Tab) -> str:
        if t.rex_state == "working" or t.children_working:
            return STATE_WORKING
        if t.rex_state == "blocked":
            return "**Waiting for input**"
        if t.rex_state == "error":
            return "**Error**"
        return STATE_IDLE

    order = {STATE_WORKING: 1, "**Waiting for input**": 0, "**Error**": 0, STATE_IDLE: 2}
    for t in sorted(tabs, key=lambda t: (order.get(signal(t), 3), t.machine, t.session, t.tab, t.pane_index)):
        program = t.program if t.program and t.program != "unknown" else "shell"
        out.append(f"| {cell(t.machine)} | {cell(t.where, 80)} | {cell(program)} | {signal(t)} | {fmt_et(t.status_at, tz)} |")
    out.append("")
    out.append("Working: Rex reports working or subagents working. Waiting for input: Rex reports blocked. Idle: anything else. Generated every 15 minutes by `rex-status-board`; edits here are overwritten.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Writing


def content_key(text: str) -> str:
    """Hash of a board without its "Updated" line, so a run with no change writes nothing."""
    body = "\n".join(l for l in text.splitlines() if not l.startswith("Updated "))
    return hashlib.sha256(body.encode()).hexdigest()


def write_if_changed(path: Path, text: str, last_key: str | None) -> bool:
    """Atomic write (temp file + rename) unless the content, ignoring its time line, is unchanged."""
    key = content_key(text)
    if last_key == key and path.exists():
        try:
            if content_key(path.read_text()) == key:
                return False
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    return True


def append_log(state_dir: Path, line: str) -> None:
    log = state_dir / "board.log"
    with contextlib.suppress(OSError):
        if log.exists() and log.stat().st_size > LOG_MAX_BYTES:
            os.replace(log, state_dir / "board.log.1")
    with open(log, "a") as f:
        f.write(line.rstrip() + "\n")


# ---------------------------------------------------------------------------
# Main


def run(cfg: Config, state_dir: Path, dry_run: bool) -> int:
    started = time.monotonic()
    now = dt.datetime.now(dt.timezone.utc)
    log: list[str] = []
    state_path = state_dir / "state.json"
    try:
        prev = json.loads(state_path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        prev = {}

    # 1. Collect tabs.
    tabs: list[Tab] = []
    offline: dict[str, str] = {}
    rb_hosts = [h for h in cfg.hosts if h.rexboard_host and not h.server]
    if rb_hosts:
        t, off = collect_rexboard(cfg, rb_hosts, log)
        tabs += t
        offline.update(off)
    for h in cfg.hosts:
        if h.server:
            t, reason = collect_direct(cfg, h, log)
            tabs += t
            if reason:
                offline[h.name] = reason
    for h in cfg.hosts:
        if h.name not in offline:
            capture_tabs(cfg, h, [t for t in tabs if t.machine == h.name])

    # 2. Activity, asks, markers, state.
    tab_state = update_activity(tabs, prev.get("tabs", {}), now)
    exit_code = 0
    board_keys = dict(prev.get("boards", {}))
    written, unchanged = [], []
    for board in cfg.boards.values():
        hosts = [h for h in cfg.hosts if h.board == board.name]
        names = {h.name for h in hosts}
        btabs = [t for t in tabs if t.machine in names]
        if board.status_only:
            text = render_status_only(cfg, board, btabs, {k: v for k, v in offline.items() if k in names}, hosts, now)
        else:
            asks = [a for p in board.asks for a in read_asks(p, cfg.timezone, log)]
            markers, open_tasks, task_mtime = scan_markers(board.marker_dirs)
            for t in btabs:
                classify(t, cfg, now, asks, markers, open_tasks, task_mtime)
            matched = {tab_task_id(t) for t in btabs}
            orphans = [m for m in markers if m.id not in matched]
            todo = todoist_inbox(cfg, board.todoist_project, log) if board.todoist_project else None
            text = render_main(cfg, board, btabs, {k: v for k, v in offline.items() if k in names},
                               hosts, asks, orphans, todo, now)
        if dry_run:
            sys.stdout.write(text)
            continue
        try:
            if write_if_changed(board.path, text, board_keys.get(board.name)):
                written.append(board.name)
            else:
                unchanged.append(board.name)
            board_keys[board.name] = content_key(text)
        except OSError as e:
            log.append(f"board {board.name}: write failed: {e}")
            exit_code = 1

    # 3. Remember, log.
    if not dry_run:
        state_dir.mkdir(parents=True, exist_ok=True)
        new_state = {"v": 1, "last_run": now.isoformat(), "tabs": tab_state, "boards": board_keys}
        fd, tmp = tempfile.mkstemp(prefix=".state.", dir=state_dir)
        with os.fdopen(fd, "w") as f:
            json.dump(new_state, f, indent=1)
        os.replace(tmp, state_path)
        per_host = " ".join(
            f"{h.name}={'offline' if h.name in offline else sum(1 for t in tabs if t.machine == h.name)}" for h in cfg.hosts)
        line = (f"{now:%Y-%m-%dT%H:%M:%SZ} run {time.monotonic() - started:.1f}s {per_host} "
                f"wrote=[{','.join(written)}] unchanged=[{','.join(unchanged)}]")
        append_log(state_dir, line)
        for l in log:
            append_log(state_dir, f"{now:%Y-%m-%dT%H:%M:%SZ}   {l}")
        for name, reason in offline.items():
            append_log(state_dir, f"{now:%Y-%m-%dT%H:%M:%SZ}   {name} offline: {reason}")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rex-status-board", description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", type=Path, default=Path(os.environ.get("REX_STATUS_BOARD_CONFIG", DEFAULT_CONFIG)))
    ap.add_argument("--state-dir", type=Path, default=Path(os.environ.get("REX_STATUS_BOARD_STATE", DEFAULT_STATE_DIR)))
    ap.add_argument("--dry-run", action="store_true", help="print the boards; write nothing")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except BoardError as e:
        print(e, file=sys.stderr)
        return 1
    args.state_dir.mkdir(parents=True, exist_ok=True)
    lock = open(args.state_dir / "run.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("rex-status-board: another run is in progress", file=sys.stderr)
        return 3
    try:
        return run(cfg, args.state_dir, args.dry_run)
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main())
