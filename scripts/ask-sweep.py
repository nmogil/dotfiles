#!/usr/bin/env python3
"""ask-sweep: check each open ask in the lanes' _asks.md against its done-signals.

No model calls, and read-only against every source:
  Slack    conversations.history / conversations.replies as Noah's user (slack-noah)
  Todoist  `todoist get <id>`
  GitHub   `gh pr view`
  Rex      session.list / session.view / program_status (no screens)
  Pi logs  ~/.pi/agent/sessions/*.jsonl, to find when an ask was filed and
           where each Slack draft (Dr…) was created

For each open ask it decides:
  done   every Slack draft the ask names was followed by a message from Noah
         in that conversation, or the Todoist task it names is completed
  stale  some of that happened, or a PR it names was merged, closed or
         reviewed by someone else since the ask was filed, or its Todoist
         task is gone, or its tab is closed or idle for tab_idle_hours, or it
         is more than a day past its deadline
and reports what it saw (source, time ET). It never edits _asks.md: the lane
PM does. New or changed verdicts go to the lane PM through pm-inbox.

Config: $XDG_CONFIG_HOME/ask-sweep/config.json (example:
config/ask-sweep/config.example.json). State: ~/.local/state/ask-sweep/.

Exit codes: 0 ran, 1 config or a lane failed, 2 usage, 3 another run holds the lock.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
DEFAULT_STATE_DIR = Path.home() / ".local/state/ask-sweep"
DRAFT_RE = re.compile(r"\b(Dr[0-9A-Z]{10})\b")
THREAD_RE = re.compile(r"\b(\d{10}\.\d{6})\b")
TODOIST_RE = re.compile(r"\btodoist\s+([0-9A-Za-z]{16})\b", re.IGNORECASE)
# "Widgets #5361", "partnerrepo #58/#59", "other #50/#51"
PR_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9._-]{1,40})\s+#(\d{1,6})((?:\s*/\s*#?\d{1,6})*)")
DONE, STALE = "done", "stale"


def load_board_module():
    """rex-status-board's code, for its asks parser and Rex reader (same dir, installed or in the repo)."""
    for name in ("rex-status-board.py", "rex-status-board"):
        path = HERE / name
        if path.exists():
            loader = importlib.machinery.SourceFileLoader("rex_status_board", str(path))
            spec = importlib.util.spec_from_loader("rex_status_board", loader)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["rex_status_board"] = mod
            loader.exec_module(mod)
            return mod
    raise SystemExit("ask-sweep: rex-status-board not found next to this script")


rsb = load_board_module()


# ---------------------------------------------------------------------------
# Config


@dataclasses.dataclass(frozen=True)
class Lane:
    name: str
    asks: Path
    pm_inbox: str | None      # path to pm-inbox, or None: report only
    pm_to: str | None         # pm-inbox --to SESSION; None: its default (the lane PM)


@dataclasses.dataclass(frozen=True)
class Config:
    lanes: tuple[Lane, ...]
    board_config: Path | None
    sessions_dir: Path
    sessions_days: float
    slack_cli: str
    noah_slack_user: str
    gh_bin: str
    github_org: str | None
    github_repos: dict[str, str]
    noah_github_login: str
    todoist_bin: str
    tab_idle_hours: float
    timezone: ZoneInfo
    timeout_s: float


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "ask-sweep" / "config.json"


def expand(p: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(p)))


def load_config(path: Path) -> Config:
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raise SystemExit(f"ask-sweep: config not found: {path} (copy config/ask-sweep/config.example.json)")
    except json.JSONDecodeError as e:
        raise SystemExit(f"ask-sweep: config is not valid JSON: {path}: {e}")
    lanes = []
    for l in raw.get("lanes") or []:
        if not isinstance(l, dict) or not isinstance(l.get("name"), str) or not isinstance(l.get("asks"), str):
            raise SystemExit("ask-sweep: each lane needs a name and an asks path")
        pm_to = l.get("pm_to")
        if pm_to is not None and not (isinstance(pm_to, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", pm_to)):
            raise SystemExit(f"ask-sweep: lane {l['name']}: pm_to must be a Rex session name, not {pm_to!r}")
        lanes.append(Lane(l["name"], expand(l["asks"]), l.get("pm_inbox"), pm_to))
    if not lanes:
        raise SystemExit("ask-sweep: config has no lanes")
    slack = raw.get("slack") or {}
    gh = raw.get("github") or {}
    return Config(
        lanes=tuple(lanes),
        board_config=expand(raw["board_config"]) if raw.get("board_config") else None,
        sessions_dir=expand(raw.get("sessions_dir", "~/.pi/agent/sessions")),
        sessions_days=float(raw.get("sessions_days", 30)),
        slack_cli=str(slack.get("cli", "slack-noah")),
        noah_slack_user=str(slack.get("noah_user", "")),
        gh_bin=str(gh.get("bin", "gh")),
        github_org=gh.get("org"),
        github_repos={k.lower(): v for k, v in (gh.get("repos") or {}).items()},
        noah_github_login=str(gh.get("noah_login", "")),
        todoist_bin=str(raw.get("todoist_bin", "todoist")),
        tab_idle_hours=float(raw.get("tab_idle_hours", 48)),
        timezone=ZoneInfo(raw.get("timezone", "America/New_York")),
        timeout_s=float(raw.get("timeout_s", 20)),
    )


# ---------------------------------------------------------------------------
# Helpers


def run_json(argv: list[str], timeout: float) -> tuple[Any, str | None]:
    """(parsed JSON, None) or (None, short error). Never shows stderr text beyond its first line."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return None, f"{argv[0]} not found"
    except subprocess.TimeoutExpired:
        return None, f"{Path(argv[0]).name} timed out"
    if p.returncode != 0:
        line = next((l for l in p.stderr.splitlines() if l.strip()), "failed")
        return None, f"{Path(argv[0]).name}: {line.strip()[:100]}"
    try:
        return json.loads(p.stdout), None
    except json.JSONDecodeError:
        return None, f"{Path(argv[0]).name}: reply was not JSON"


def fmt_et(d: dt.datetime | None, tz: ZoneInfo) -> str:
    return rsb.fmt_et(d, tz) + " ET" if d else "?"


def from_ts(ts: str | float) -> dt.datetime:
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc)


@dataclasses.dataclass
class Evidence:
    kind: str        # done / stale / info
    source: str      # slack / todoist / github / rex / deadline
    text: str
    at: dt.datetime | None = None
    key: str = ""    # stable id of the fact (e.g. "slack:Dr…:sent"): what dedupes pm-inbox posts


@dataclasses.dataclass
class Result:
    lane: str
    ask: Any
    filed_at: dt.datetime | None
    evidence: list[Evidence]
    verdict: str | None = None   # done / stale / None


# ---------------------------------------------------------------------------
# Pi session logs: when an ask was filed, where a draft went


class SessionLogs:
    """Finds facts in the Pi session logs (a plain Python scan) and caches them in state."""

    def __init__(self, cfg: Config, cache: dict[str, Any]):
        self.cfg = cfg
        self.cache = cache   # {"filed": {lane/id: iso}, "drafts": {id: {...}}}
        self.cache.setdefault("filed", {})
        self.cache.setdefault("drafts", {})

    def _files(self) -> list[str]:
        cutoff = time.time() - self.cfg.sessions_days * 86400
        out = []
        for root, _, names in os.walk(self.cfg.sessions_dir):
            for n in names:
                if n.endswith(".jsonl"):
                    p = os.path.join(root, n)
                    with contextlib.suppress(OSError):
                        if os.path.getmtime(p) >= cutoff:
                            out.append(p)
        return out

    def prime(self, ask_keys: dict[str, str], draft_ids: set[str], lane_dirs: dict[str, str] | None = None) -> None:
        """ask_keys: {lane/id: id}. Scans only for what isn't cached yet.

        Filed time: the earliest of a successful `edit`/`write` whose path is
        exactly that lane's _asks.md and which inserts the row, and a
        successful `read` of that exact file whose output shows the row. Bash
        commands aren't parsed: their write targets can't be told reliably.
        A read only ever shows a row after it was filed, so the time is never
        too early; at worst a signal is missed.
        Draft destination: only a draft tool's own result (a codemode or MCP
        tool result that created a draft), never a note, grep or quote."""
        need_asks = {k: v for k, v in ask_keys.items() if k not in self.cache["filed"]}
        need_drafts = {d for d in draft_ids if d not in self.cache["drafts"]}
        if not need_asks and not need_drafts:
            return
        patterns = {f"| {i} |" for i in need_asks.values()} | need_drafts
        files = self._files()
        if not files:
            return
        hits = files_containing(files, patterns)
        filed: dict[str, dt.datetime] = {}
        drafts: dict[str, dict[str, Any]] = {}
        for f in filter(None, hits):
            pending: list[tuple[str, str]] = []                # (tool call id, lane/id): a write, if it succeeded
            ok_ids: dict[str, dt.datetime] = {}                # successful call id -> when its result came back
            reads: dict[str, str] = {}                         # read call id -> "read:<path>"
            cwd = session_cwd(f)                               # relative paths resolve against it
            observed: list[tuple[str, dt.datetime]] = []       # (lane/id, time) a read showed the row
            with contextlib.suppress(OSError):
                with open(f, errors="replace") as fh:
                    for line in fh:
                        if "_asks.md" in line and '"toolCall"' in line:
                            for call_id, dest, inserted in tool_call_writes(line):
                                if dest.startswith("read:"):
                                    reads[call_id] = dest
                                    continue
                                for k, i in need_asks.items():
                                    lane = k.split("/", 1)[0]
                                    if has_full_row(inserted, i) and writes_lane_asks(dest, (lane_dirs or {}).get(lane), cwd):
                                        pending.append((call_id, k))
                        ok_id = successful_result_id(line)
                        if ok_id:
                            done_at = line_time(line)   # when the call finished, not when it was asked for
                            if done_at:
                                ok_ids[ok_id] = done_at
                            if ok_id in reads and "| " in line:
                                # A read of the lane's file that shows the row: it was filed by then.
                                text = result_text(line)
                                for k, i in need_asks.items():
                                    lane = k.split("/", 1)[0]
                                    if has_full_row(json.dumps(text), i) and \
                                            writes_lane_asks("path:" + reads[ok_id][5:], (lane_dirs or {}).get(lane), cwd):
                                        at = line_time(line)
                                        if at:
                                            observed.append((k, at))
                        if need_drafts and is_draft_creation(line):
                            for d in need_drafts:
                                if d in line:
                                    found = draft_destination(line, d)
                                    at = line_time(line)
                                    if found and at and (d not in drafts or at < parse_iso(drafts[d]["created_at"])):
                                        drafts[d] = {**found, "created_at": at.isoformat()}
            for call_id, k in pending:
                at = ok_ids.get(call_id)
                if at and (k not in filed or at < filed[k]):
                    filed[k] = at
            for k, at in observed:
                if k not in filed or at < filed[k]:
                    filed[k] = at
        for k in need_asks:
            if k in filed:
                self.cache["filed"][k] = filed[k].isoformat()
        for d in need_drafts:
            if d in drafts:
                self.cache["drafts"][d] = drafts[d]

    def known_dms(self) -> dict[str, str]:
        """{DM channel id: person's name} from every draft-creation result in the logs (cached)."""
        if "dms" not in self.cache:
            dms: dict[str, str] = {}
            seen: dict[str, dict[str, int]] = {}
            out = []
            for f in files_containing(self._files(), {"channel_info"}):
                with contextlib.suppress(OSError):
                    with open(f, errors="replace") as fh:
                        out += [line for line in fh if "channel_info" in line]
            for m in re.finditer(INFO_RE_TEXT, "".join(out)):
                name = m.group(2).strip()
                # Real tool results only: our own grep commands and notes also mention these ids.
                if m.group(1).startswith("D") and re.fullmatch(r"[A-Za-z][A-Za-z .'-]{0,58}", name):
                    seen.setdefault(m.group(1), {}).setdefault(name, 0)
                    seen[m.group(1)][name] += 1
            dms = {chan: max(names, key=names.get) for chan, names in seen.items()}
            self.cache["dms"] = dms
        return self.cache["dms"]

    def filed_at(self, key: str) -> dt.datetime | None:
        return parse_iso(self.cache["filed"].get(key))

    def draft(self, draft_id: str) -> dict[str, Any] | None:
        return self.cache["drafts"].get(draft_id)


# After the draft id: ...draft_id":"Dr…","channel_info":{"channel_id":"D…","name":"Dan …"
INFO_AFTER_RE = r"""[^{}]{0,40}channel_info[\\":{ ]*channel_id[\\": ]*([CDG][A-Z0-9]{6,})(?:[\\", ]*name[\\": ]*([^\\"]{1,60}))?"""
# Before the draft id: "channel_link":"https://…/archives/D…","widget_id":"…","draft_id":"Dr…"
LINK_BEFORE_RE = re.compile(r"""/archives/([CDG][A-Z0-9]{6,})(?:(?!draft_id).){0,200}draft_id[\\": ]*$""")
INFO_RE_TEXT = r"""channel_info[\\":{ ]*channel_id[\\": ]*([CDG][A-Z0-9]{6,})[\\", ]*name[\\": ]*([^\\"\n]{1,60})"""


ARG_CHANNEL_RE = re.compile(r'"channel_id"\s*:\s*"([CDG][A-Z0-9]{6,})"')
ARG_THREAD_RE = re.compile(r'"thread_ts"\s*:\s*"(\d{10}\.\d{6})"')


def draft_calls(line: str) -> list[dict[str, Any]] | None:
    """The Slack draft-tool calls a codemode result records, as [{channel, thread}], or None if it isn't one."""
    if "draft_id" not in line or "slack_send_message_draft" not in line:
        return None
    try:
        msg = json.loads(line).get("message") or {}
    except json.JSONDecodeError:
        return None
    if msg.get("role") != "toolResult" or msg.get("toolName") != "codemode" or msg.get("isError"):
        return None
    calls = []
    for c in (msg.get("details") or {}).get("calls") or []:
        if not str(c.get("name", "")).endswith("slack_send_message_draft"):
            continue
        if c.get("error") or c.get("status") not in (None, "ok"):
            continue   # that draft call failed
        args = c.get("args") if isinstance(c.get("args"), str) else json.dumps(c.get("args") or {})
        ch, th = ARG_CHANNEL_RE.search(args), ARG_THREAD_RE.search(args)
        if ch:
            calls.append({"channel": ch.group(1), "thread": th.group(1) if th else None})
    return calls or None


def is_draft_creation(line: str) -> bool:
    return draft_calls(line) is not None


def draft_destination(line: str, draft_id: str) -> dict[str, Any] | None:
    """Where a Slack draft was created, from the codemode result that created it.

    The result names the draft's conversation next to its id (channel_info
    right after it, or the channel link right before it), and that must match
    one of the draft-tool calls in the same result, which gives the thread.
    If two calls went to the same conversation in different threads, the
    draft can't be told apart: it's marked ambiguous and can only flag."""
    calls = draft_calls(line)
    if not calls:
        return None
    for m in re.finditer(re.escape(draft_id), line):
        after = re.match(INFO_AFTER_RE, line[m.end():m.end() + 400])
        before = LINK_BEFORE_RE.search(line[max(0, m.start() - 400):m.start()])
        if not (after or before):
            continue
        chan = after.group(1) if after else before.group(1)
        mine = [c for c in calls if c["channel"] == chan]
        if not mine:
            return None
        threads = {c["thread"] for c in mine}
        name = after.group(2) if after and after.group(2) else None
        return {"channel": chan, "name": name, "thread": next(iter(threads)) if len(threads) == 1 else None,
                "ambiguous": len(threads) > 1}
    return None


def files_containing(files: list[str], patterns: set[str]) -> list[str]:
    """The files that contain any of the patterns (plain substrings), in Python.

    No ripgrep: it isn't installed everywhere (CI runners don't have it), and
    a missing tool must never look like "nothing found". About 3 s for 30
    days of Pi logs; results are cached in state."""
    needles = [p.encode() for p in patterns if p]
    out = []
    for f in files:
        with contextlib.suppress(OSError):
            with open(f, "rb") as fh:
                data = fh.read()
            if any(n in data for n in needles):
                out.append(f)
    return out


def parse_iso(s: Any) -> dt.datetime | None:
    if not isinstance(s, str):
        return None
    with contextlib.suppress(ValueError):
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    return None


def tool_call_writes(line: str) -> list[tuple[str, str, str]]:
    """(tool call id, destination, text it writes) for each call in an assistant line that writes a file.

    The destination is checked apart from the text, so a write to another file
    that merely quotes the asks path and a row doesn't count.

    edit: only its new text, and only if the row isn't already in its old text
    (an edit that removes or moves a row doesn't file it). write: its content.
    read: its path (destination "read:…"), so its result can be checked.
    The path is checked by the caller."""
    try:
        msg = json.loads(line).get("message") or {}
    except json.JSONDecodeError:
        return []
    if msg.get("role") != "assistant":
        return []
    out = []
    for c in msg.get("content") or []:
        if not (isinstance(c, dict) and c.get("type") == "toolCall" and c.get("id")):
            continue
        a = c.get("arguments") or {}
        name = c.get("name")
        if name == "edit":
            edits = a.get("edits") if isinstance(a.get("edits"), list) else [a]
            new = "\n".join(str(e.get("newText", "")) for e in edits if isinstance(e, dict))
            old = "\n".join(str(e.get("oldText", "")) for e in edits if isinstance(e, dict))
            out.append((c["id"], "path:" + str(a.get("path", "")), json.dumps({"newText": new, "_old": old})))
        elif name == "write":
            out.append((c["id"], "path:" + str(a.get("path", "")), json.dumps({"content": a.get("content", "")})))
        elif name == "read":
            out.append((c["id"], "read:" + str(a.get("path", "")), ""))
    return out


def result_text(line: str) -> str:
    try:
        msg = json.loads(line).get("message") or {}
    except json.JSONDecodeError:
        return ""
    return "\n".join(str(c.get("text", "")) for c in msg.get("content") or [] if isinstance(c, dict))


def successful_result_id(line: str) -> str | None:
    """The tool call id a successful tool result answers, or None."""
    if '"toolResult"' not in line:
        return None
    try:
        msg = json.loads(line).get("message") or {}
    except json.JSONDecodeError:
        return None
    if msg.get("role") == "toolResult" and not msg.get("isError") and msg.get("toolCallId"):
        return str(msg["toolCallId"])
    return None


def has_full_row(args: str, ask_id: str) -> bool:
    """The call carries the whole row (id and five more cells), not just a mention of its id,
    and (for an edit) the row wasn't already in the text it replaced."""
    with contextlib.suppress(json.JSONDecodeError, TypeError, AttributeError):
        if f"| {ask_id} |" in (json.loads(args).get("_old") or ""):
            return False
    m = re.search(r"\| " + re.escape(ask_id) + r" \|", args)
    if not m:
        return False
    rest = re.split(r"\\n|\n", args[m.end():], maxsplit=1)[0]
    return rest.count("|") >= 5


def writes_lane_asks(dest: str, folder: str | None, cwd: str | None = None) -> bool:
    """The call's file is exactly this lane's _asks.md.

    An absolute path must be that file; a relative one is resolved against
    the session's recorded working directory, and doesn't count without one."""
    if not folder or not dest.startswith("path:"):
        return False
    path = dest[5:]
    if not os.path.isabs(path):
        if not cwd:
            return False
        path = os.path.join(cwd, path)
    return os.path.normpath(path) == os.path.normpath(folder + "/_asks.md")


def session_cwd(path: str) -> str | None:
    """The working directory a Pi session file records on its first line."""
    with contextlib.suppress(OSError, json.JSONDecodeError, UnicodeDecodeError):
        with open(path, errors="replace") as fh:
            head = json.loads(fh.readline())
        cwd = head.get("cwd") if head.get("type") == "session" else None
        return cwd if isinstance(cwd, str) and os.path.isabs(cwd) else None
    return None


def line_time(line: str) -> dt.datetime | None:
    m = re.search(r'"timestamp"\s*:\s*"([^"]+)"', line)
    return parse_iso(m.group(1)) if m else None


# ---------------------------------------------------------------------------
# Signals


def slack_signals(cfg: Config, ask, logs: SessionLogs, filed_at: dt.datetime | None,
                  claimed: dict[tuple[str, str], str] | None = None) -> tuple[list[Evidence], int, int]:
    """Evidence per Slack draft the ask names: did Noah post where that draft was, after it was made?

    A draft made in a thread only counts a reply from Noah in that thread; a
    top-level draft only a top-level message. One message confirms one draft
    only: `claimed` (shared across the run) remembers which draft took it. A
    draft found only by the person's name counts messages after the ask was
    filed, and only flags."""
    claimed = {} if claimed is None else claimed
    out: list[Evidence] = []
    drafts = DRAFT_RE.findall(ask.ask + " " + ask.status_text)
    ask_threads = THREAD_RE.findall(ask.ask)
    sent = 0
    for d in dict.fromkeys(drafts):
        info = logs.draft(d)
        by_name = bool(info and info.get("ambiguous"))   # ambiguous thread: flag only, like a name match
        if not info:
            info = dm_by_name(cfg, ask.ask, logs, filed_at)
            by_name = info is not None
        if not info:
            out.append(Evidence("info", "slack", f"draft {d}: destination not found in the Pi logs or the ask text"))
            continue
        since = parse_iso(info["created_at"])
        thread = info.get("thread") or (ask_threads[0] if len(ask_threads) == 1 else None)
        if thread:
            call = ["conversations.replies", f"channel={info['channel']}", f"ts={thread}",
                    f"oldest={since.timestamp():.6f}", "limit=200"]
        else:
            call = ["conversations.history", f"channel={info['channel']}", f"oldest={since.timestamp():.6f}", "limit=200"]
        data, err = run_json([cfg.slack_cli, "api", *call], cfg.timeout_s)
        if not err and not (data or {}).get("ok"):
            err = (data or {}).get("error") or "failed"
        msgs = [] if err else data.get("messages", [])
        if thread:
            msgs = [m for m in msgs if m.get("ts") != thread]   # the thread's parent isn't a reply
        mine = sorted((m for m in msgs if m.get("user") == cfg.noah_slack_user and float(m.get("ts", 0)) > since.timestamp()
                       and claimed.get((info["channel"], m["ts"]), d) == d),
                      key=lambda m: float(m["ts"]))
        name = info.get("name") or logs.known_dms().get(info["channel"])
        if not name:
            other = next((m["user"] for m in msgs if m.get("user") and m["user"] != cfg.noah_slack_user), None)
            name = user_name(cfg, other, logs) if other else info["channel"]
        where = f"{name}{' (thread)' if thread else ''}"
        if mine:
            m = mine[0]
            if not by_name:   # only a confirmed match reserves the message; a weak one just flags
                claimed[(info["channel"], m["ts"])] = d
            text = " ".join((m.get("text") or "").split())[:70]
            if not by_name:
                sent += 1
            out.append(Evidence(STALE if by_name else DONE, "slack",
                                f"draft {d}: Noah posted in {where} at {fmt_et(from_ts(m['ts']), cfg.timezone)}: “{text}”",
                                from_ts(m["ts"]), key=f"slack:{d}:{'name' if by_name else 'sent'}"))
        elif err:
            out.append(Evidence("info", "slack", f"draft {d}: couldn't read {where} ({err})"))
        else:
            out.append(Evidence("info", "slack", f"draft {d}: nothing from Noah in {where} since {fmt_et(since, cfg.timezone)}"))
    return out, sent, len(dict.fromkeys(drafts))


def user_name(cfg: Config, user: str, logs: SessionLogs) -> str:
    names = logs.cache.setdefault("slack_names", {})
    if user not in names:
        data, err = run_json([cfg.slack_cli, "api", "users.info", f"user={user}"], cfg.timeout_s)
        u = (data or {}).get("user") or {}
        names[user] = (u.get("real_name") or u.get("name") or "") if not err else ""
    return names[user] or user


DM_NAME_RE = re.compile(r"\b(?:DM with|draft to|message to)\s+([A-Z][a-z]+)|\b(?:the|your)\s+([A-Z][a-z]+)\s+DM\b"
                        r"|\bsend\s+([A-Z][a-z]+)(?:'s)?\s+(?:the\s+)?draft\b")


def dm_by_name(cfg: Config, text: str, logs: SessionLogs, filed_at: dt.datetime | None) -> dict[str, Any] | None:
    """Fallback when the logs don't say where a draft went: the DM with the one person the ask names.

    Noah's token can't list DMs, so the person → DM map comes from the other
    drafts in the Pi logs (each records its DM's id and the person's name).
    The draft's own time is unknown here, so only messages after the ask was
    filed count."""
    m = DM_NAME_RE.search(text)
    if not m or filed_at is None:
        return None
    first = next(g for g in m.groups() if g).lower()
    matches = {chan: name for chan, name in logs.known_dms().items() if name.split()[0].lower() == first}
    if len(matches) != 1:
        return None   # nobody, or more than one person with that first name: don't guess
    chan, name = next(iter(matches.items()))
    return {"channel": chan, "name": name + " (matched by name)", "thread": None, "created_at": filed_at.isoformat()}


def todoist_signals(cfg: Config, ask) -> tuple[list[Evidence], int, int]:
    out: list[Evidence] = []
    ids = list(dict.fromkeys(TODOIST_RE.findall(ask.ask + " " + ask.status_text)))
    done = 0
    for tid in ids:
        data, err = run_json([cfg.todoist_bin, "get", tid], cfg.timeout_s)
        if err:
            out.append(Evidence("info", "todoist", f"task {tid}: couldn't read ({err})"))
        elif data.get("is_deleted"):
            out.append(Evidence(STALE, "todoist", f"task {tid} was deleted", key=f"todoist:{tid}:deleted"))
        elif data.get("checked") or data.get("completed_at"):
            done += 1
            at = parse_iso(data.get("completed_at"))
            out.append(Evidence(DONE, "todoist", f"task {tid} completed {fmt_et(at, cfg.timezone)}", at,
                                key=f"todoist:{tid}:completed"))
        else:
            out.append(Evidence("info", "todoist", f"task {tid} still open"))
    return out, done, len(ids)


def pr_refs(cfg: Config, text: str, known_repos: set[str]) -> list[tuple[str, int]]:
    refs = []
    for m in PR_RE.finditer(text):
        name = m.group(1).lower()
        repo = cfg.github_repos.get(name) or (f"{cfg.github_org}/{name}" if cfg.github_org and name in known_repos else None)
        if not repo:
            continue
        nums = [int(m.group(2))] + [int(x) for x in re.findall(r"\d+", m.group(3) or "")]
        refs += [(repo, n) for n in nums]
    return list(dict.fromkeys(refs))


def github_signals(cfg: Config, ask, filed_at: dt.datetime | None, known_repos: set[str]) -> list[Evidence]:
    """Merged, closed or reviewed by someone else since the ask was filed. Needs a known filing time."""
    out: list[Evidence] = []
    refs = pr_refs(cfg, ask.ask, known_repos)
    if refs and filed_at is None:
        return [Evidence("info", "github", "PRs not checked: the ask's filing time isn't in the Pi logs")]
    noah = cfg.noah_github_login.lower()
    for repo, n in refs:
        data, err = run_json([cfg.gh_bin, "pr", "view", str(n), "--repo", repo, "--json",
                              "state,mergedAt,closedAt,reviews"], cfg.timeout_s)
        label = f"{repo.split('/')[-1]} #{n}"
        if err:
            out.append(Evidence("info", "github", f"{label}: couldn't read ({err})"))
            continue
        merged, closed = parse_iso(data.get("mergedAt")), parse_iso(data.get("closedAt"))
        if merged and merged > filed_at:
            out.append(Evidence(STALE, "github", f"{label} merged {fmt_et(merged, cfg.timezone)}", merged,
                                key=f"github:{repo}#{n}:merged"))
        elif data.get("state") == "CLOSED" and closed and closed > filed_at:
            out.append(Evidence(STALE, "github", f"{label} closed {fmt_et(closed, cfg.timezone)}", closed,
                                key=f"github:{repo}#{n}:closed"))
        reviews = [r for r in data.get("reviews") or []
                   if str((r.get("author") or {}).get("login") or "").lower() not in (noah, "")
                   and (at := parse_iso(r.get("submittedAt"))) and at > filed_at]
        if reviews:
            r = max(reviews, key=lambda r: r["submittedAt"])
            at = parse_iso(r["submittedAt"])
            out.append(Evidence(STALE, "github", f"{label}: {r['author']['login']} reviewed "
                                f"({r.get('state', '').lower().replace('_', ' ')}) {fmt_et(at, cfg.timezone)}", at,
                                key=f"github:{repo}#{n}:reviewed:{r['author']['login'].lower()}"))
    return out


def tab_signals(cfg: Config, ask, tabs: dict[tuple[str, str], list[Any]] | None, default_machine: str,
                now: dt.datetime) -> list[Evidence]:
    """The ask's from-tab: gone, or idle in every pane. Only from a complete read of Rex."""
    if tabs is None or not ask.from_.strip():
        return []
    machine, where = rsb.parse_from(ask.from_)
    machine = machine or default_machine
    if " › " not in where:
        return []   # "lane PM" and other non-tab sources
    if machine not in tabs.get("__hosts__", set()):
        return []   # that machine wasn't read (not configured, status-only, or unreachable)
    panes = tabs.get((machine, where))
    if not panes:
        return [Evidence(STALE, "rex", f"no tab named {machine}:{ask.from_.split('(')[0].strip()} (closed or renamed)",
                         key=f"rex:{machine}:{where}:gone")]
    # Idle only on positive evidence: every pane reports idle or done, with a time.
    if any(p.rex_state not in ("idle", "done") or p.children_working or p.read_error or not p.status_at for p in panes):
        return []
    last = max(p.status_at for p in panes)
    if last and now - last >= dt.timedelta(hours=cfg.tab_idle_hours):
        return [Evidence(STALE, "rex", f"tab {panes[0].session} › {panes[0].tab} idle since {fmt_et(last, cfg.timezone)}",
                         last, key=f"rex:{machine}:{where}:idle")]
    return []


def deadline_signal(cfg: Config, ask, now: dt.datetime) -> list[Evidence]:
    if ask.deadline_at and now - ask.deadline_at > dt.timedelta(days=1):
        return [Evidence(STALE, "deadline", f"deadline {ask.deadline} passed over a day ago; its default should apply",
                         key=f"deadline:{ask.deadline}")]
    return []


def decide(drafts_sent: int, drafts: int, todo_done: int, todos: int, evidence: list[Evidence]) -> str | None:
    """done only when every draft and every Todoist task the ask names is confirmed."""
    if (drafts or todos) and drafts_sent == drafts and todo_done == todos:
        return DONE
    if drafts_sent or todo_done or any(e.kind == STALE for e in evidence):
        return STALE
    return None


# ---------------------------------------------------------------------------
# Rex tabs (read-only, no screens)


def read_tabs(cfg: Config, log: list[str]) -> tuple[dict[tuple[str, str], list[Any]] | None, str]:
    if not cfg.board_config:
        return None, ""
    try:
        bcfg = rsb.load_config(cfg.board_config)
    except rsb.BoardError as e:
        log.append(f"board config: {e}")
        return None, ""
    hosts = [h for h in bcfg.hosts if not h.restricted]
    tabs: dict[Any, Any] = {"__hosts__": set()}
    for h in hosts:
        res = rsb.collect_host(bcfg, h)
        if res.offline or res.gaps:
            # Can't tell a closed tab from one we couldn't read: no tab signals this run.
            log.append(f"rex {h.name} {'offline' if res.offline else 'only partly read'}: no tab signals this run")
            return None, ""
        for t in res.tabs:
            tabs.setdefault((h.name.lower(), rsb.norm_where(f"{t.session} › {t.tab}")), []).append(t)
        tabs["__hosts__"].add(h.name.lower())
    return tabs, (hosts[0].name.lower() if hosts else "")


# ---------------------------------------------------------------------------
# Report and pm-inbox


def summary_line(r: Result, tz: ZoneInfo) -> str:
    strong = [e for e in r.evidence if e.kind in (DONE, STALE)]
    head = {DONE: "looks done: close it if you agree", STALE: "may be stale: check it"}[r.verdict]
    return f"{r.ask.id} {head}. " + "; ".join(f"{e.source}: {e.text}" for e in strong) + \
        ". (ask-sweep reads only; it didn't change _asks.md)"


def render_report(results: list[Result], cfg: Config, now: dt.datetime, log: list[str]) -> str:
    tz = cfg.timezone
    out = [f"# Ask sweep, {fmt_et(now, tz)}", ""]
    for lane in cfg.lanes:
        mine = [r for r in results if r.lane == lane.name]
        n_done = sum(1 for r in mine if r.verdict == DONE)
        n_stale = sum(1 for r in mine if r.verdict == STALE)
        out += [f"## {lane.name}: {len(mine)} checked, {n_done} look done, {n_stale} may be stale", ""]
        if not mine:
            out += ["No open asks.", ""]
            continue
        out += ["| ID | Status in _asks.md | Verdict | Filed | Evidence |", "|---|---|---|---|---|"]
        order = {DONE: 0, STALE: 1, None: 2}
        for r in sorted(mine, key=lambda r: (order[r.verdict], r.ask.id)):
            ev = "<br>".join(f"{'**' if e.kind in (DONE, STALE) else ''}{e.source}: {rsb.cell(e.text, 220)}"
                             f"{'**' if e.kind in (DONE, STALE) else ''}" for e in r.evidence) or "no signals to check"
            out.append(f"| {r.ask.id} | {rsb.cell(r.ask.status_text, 60)} | {r.verdict or '—'} | "
                       f"{fmt_et(r.filed_at, tz) if r.filed_at else 'unknown'} | {ev} |")
        out.append("")
    if log:
        out += ["## Notes", ""] + [f"- {l}" for l in log] + [""]
    return "\n".join(out) + "\n"


def post(lane: Lane, line: str, cfg: Config) -> str | None:
    """Hand one line to pm-inbox.

    pm-inbox looks the PM's tab up with a plain `rex` call, which by default
    starts a Rex server if none is running. It runs here with a `rex` shim
    first on PATH that always adds --autostart=false, so it never can."""
    real_rex = rex_binary(cfg)
    with tempfile.TemporaryDirectory(prefix="ask-sweep-") as shim_dir:
        shim = Path(shim_dir) / "rex"
        shim.write_text("#!/bin/sh\n"
                        'for a in "$@"; do case "$a" in --autostart*) echo "rex shim: refusing $a" >&2; exit 2;; esac; done\n'
                        f'exec {shlex.quote(real_rex)} --autostart=false "$@"\n')
        shim.chmod(0o755)
        env = dict(os.environ, PATH=f"{shim_dir}:{os.environ.get('PATH', '')}")
        argv = [str(expand(lane.pm_inbox))] + (["--to", lane.pm_to] if lane.pm_to else []) + ["ask-sweep", line]
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=env)
            return None if p.returncode == 0 else f"pm-inbox failed for {lane.name}"
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return f"pm-inbox failed for {lane.name}"


def rex_binary(cfg: Config) -> str:
    """The real rex the board uses, as an absolute path (the shim must not call itself)."""
    name = "rex"
    if cfg.board_config:
        with contextlib.suppress(Exception):
            name = rsb.load_config(cfg.board_config).rex_bin
    if os.path.isabs(name):
        return name
    import shutil
    return shutil.which(name) or "/usr/bin/rex"


# ---------------------------------------------------------------------------
# Main


def sweep(cfg: Config, state_dir: Path, dry_run: bool, all_rows: bool = False) -> int:
    now = dt.datetime.now(dt.timezone.utc)
    log: list[str] = []
    try:
        state = json.loads((state_dir / "state.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        state = {}
    logs = SessionLogs(cfg, state.setdefault("logs", {}))
    lane_asks: dict[str, list[Any]] = {}
    for lane in cfg.lanes:
        asks = rsb.read_asks(lane.asks, cfg.timezone, [])
        lane_asks[lane.name] = [a for a in asks if all_rows or a.status == "open"]
    all_drafts = {d for asks in lane_asks.values() for a in asks for d in DRAFT_RE.findall(a.ask + " " + a.status_text)}
    logs.prime({f"{l}/{a.id}": a.id for l, asks in lane_asks.items() for a in asks}, all_drafts,
               {l.name: str(Path(os.path.abspath(l.asks)).parent) for l in cfg.lanes})

    known_repos: set[str] = set()
    if cfg.github_org:
        data, err = run_json([cfg.gh_bin, "repo", "list", cfg.github_org, "--limit", "500", "--json", "name"], cfg.timeout_s * 3)
        known_repos = {r["name"].lower() for r in data or []}
        if err:
            log.append(f"github repo list: {err}")
    tabs, default_machine = read_tabs(cfg, log)

    results: list[Result] = []
    # Which draft each Slack message confirmed, kept across runs: one reply never
    # confirms a second draft, even after the first ask is closed.
    stored = state.setdefault("claims", {})
    claimed: dict[tuple[str, str], str] = {tuple(k.split(" ", 1)): v for k, v in stored.items()}
    first_seen = state.setdefault("first_seen", {})
    for lane in cfg.lanes:
        for a in lane_asks[lane.name]:
            key = f"{lane.name}/{a.id}"
            first_seen.setdefault(key, now.isoformat())
            # The sweep's own first sighting of the row is never earlier than its filing,
            # so it stands in when the logs don't show a structured write or read.
            filed = min(x for x in (logs.filed_at(key), parse_iso(first_seen[key])) if x is not None)
            ev_s, sent, n_drafts = slack_signals(cfg, a, logs, filed, claimed)
            ev_t, t_done, n_todos = todoist_signals(cfg, a)
            ev = ev_s + ev_t + github_signals(cfg, a, filed, known_repos) + \
                tab_signals(cfg, a, tabs, default_machine, now) + deadline_signal(cfg, a, now)
            results.append(Result(lane.name, a, filed, ev, decide(sent, n_drafts, t_done, n_todos, ev)))

    state["claims"] = {f"{c} {ts}": d for (c, ts), d in claimed.items()}
    report = render_report(results, cfg, now, log)
    if dry_run:
        sys.stdout.write(report)

    # pm-inbox: post a verdict only when it brings a fact (evidence key) not posted
    # for that ask before. A source that fails and recovers adds nothing new, so
    # it can't re-send; a newer, stronger verdict (stale -> done) does.
    posted = state.setdefault("posted", {})
    messages: list[tuple[Lane, str, str, list[str]]] = []
    for r in results:
        if not r.verdict:
            continue
        key = f"{r.lane}/{r.ask.id}"
        facts = sorted({e.key for e in r.evidence if e.kind in (DONE, STALE) and e.key})
        before = posted.get(key) or {}
        before_facts = set(before.get("facts", [])) if isinstance(before, dict) else set()
        upgraded = r.verdict == DONE and (before.get("verdict") if isinstance(before, dict) else None) != DONE
        if set(facts) - before_facts or upgraded:
            lane = next(l for l in cfg.lanes if l.name == r.lane)
            messages.append((lane, key, summary_line(r, cfg.timezone), facts))
    if dry_run:
        print("\n## Would post to pm-inbox\n")
        for lane, _, line, _ in messages:
            target = f"pm-inbox{' --to ' + lane.pm_to if lane.pm_to else ''}" if lane.pm_inbox else "(no PM inbox: report only)"
            print(f"- {lane.name} → {target}: {line}")
        if not messages:
            print("Nothing new.")
        return 0

    exit_code = 0
    delivered = 0
    rex_up = local_rex_up(cfg)
    state_dir.mkdir(parents=True, exist_ok=True)
    replace_file(state_dir / "report.md", report)   # the latest report, in the sweep's own folder only
    for lane, key, line, facts in messages:
        if not lane.pm_inbox:
            continue   # report only
        if not rex_up:
            # pm-inbox looks the PM tab up with `rex`; without a running local
            # Rex server that call could start one. Hold the post for next run.
            log.append(f"{key}: not posted: local Rex isn't running")
            exit_code = 1
            continue
        err = post(lane, line, cfg)
        if err:
            log.append(f"{key}: {err}")
            exit_code = 1
            continue
        delivered += 1
        prev = posted.get(key) if isinstance(posted.get(key), dict) else {}
        verdict = DONE if DONE in (prev.get("verdict"), next(r.verdict for r in results if f"{r.lane}/{r.ask.id}" == key)) else STALE
        posted[key] = {"verdict": verdict, "facts": sorted(set(prev.get("facts", [])) | set(facts)),
                       "at": now.isoformat()}
        save_state(state_dir, state)   # after each delivery, so an interrupted run never re-sends it
    state["last_run"] = now.isoformat()
    save_state(state_dir, state)
    counts = " ".join(f"{l.name}={len(lane_asks[l.name])}" for l in cfg.lanes)
    with open_append_nofollow(state_dir / "sweep.log") as f:
        f.write(f"{now:%Y-%m-%dT%H:%M:%SZ} sweep {counts} done={sum(r.verdict == DONE for r in results)} "
                f"stale={sum(r.verdict == STALE for r in results)} posted={delivered}\n")
        for l in log:
            f.write(f"{now:%Y-%m-%dT%H:%M:%SZ}   {l}\n")
    return exit_code


def replace_file(path: Path, text: str) -> None:
    """Write via a temp file and rename: a symlink at `path` is replaced, never followed."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def open_append_nofollow(path: Path):
    """Append to a regular file of our own: a symlink (O_NOFOLLOW), a non-regular
    file or a file with other hard links (it could be another file, like _asks.md) is refused."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        os.close(fd)
        raise OSError(f"{path} is not a plain file of its own (links: {st.st_nlink}); refusing to write")
    return os.fdopen(fd, "a")


def save_state(state_dir: Path, state: dict[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".state.", dir=state_dir)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, state_dir / "state.json")


def local_rex_up(cfg: Config) -> bool:
    """Is the local Rex server running? Asked with --autostart=false, so asking never starts one."""
    if not cfg.board_config:
        return False
    try:
        bcfg = rsb.load_config(cfg.board_config)
        rsb.Rex(bcfg, None, time.monotonic() + 15).call("server.version")
        return True
    except rsb.BoardError:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ask-sweep", description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", type=Path, default=None)
    ap.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    ap.add_argument("--dry-run", action="store_true",
                    help="print the report and what would go to pm-inbox; post nothing, keep no state")
    ap.add_argument("--check-config", action="store_true", help="validate the config and exit")
    ap.add_argument("--all-rows", action="store_true",
                    help="with --dry-run: check closed rows too (replay: what the sweep would have said)")
    args = ap.parse_args(argv)
    cfg = load_config(args.config or default_config_path())
    if args.check_config:
        for lane in cfg.lanes:
            if lane.pm_inbox and not os.access(expand(lane.pm_inbox), os.X_OK):
                print(f"ask-sweep: lane {lane.name}: pm_inbox {lane.pm_inbox} is not executable", file=sys.stderr)
                return 1
        print(f"ask-sweep: config ok ({len(cfg.lanes)} lanes)")
        return 0
    if args.all_rows and not args.dry_run:
        print("ask-sweep: --all-rows needs --dry-run", file=sys.stderr)
        return 2
    if args.dry_run:
        # Session-log facts are still cached in memory only.
        return sweep(cfg, args.state_dir, True, all_rows=args.all_rows)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    with open_append_nofollow(args.state_dir / "run.lock") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ask-sweep: another run is in progress", file=sys.stderr)
            return 3
        return sweep(cfg, args.state_dir, False)


if __name__ == "__main__":
    sys.exit(main())
