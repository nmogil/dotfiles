#!/usr/bin/env python3
"""rex-status-board: unit tests for parsing and state, plus full runs against a
fake `rex` and `todoist`. No Rex server, network or model."""
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/rex-status-board.py"
spec = importlib.util.spec_from_file_location("rex_status_board", SCRIPT)
rsb = importlib.util.module_from_spec(spec)
sys.modules["rex_status_board"] = rsb
spec.loader.exec_module(rsb)

ET = ZoneInfo("America/New_York")
NOW = dt.datetime.now(dt.timezone.utc)


def iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


PI_SCREEN = """\
 •  Done. The PR is open.

 Want me to merge it once CI is green?


 ──────────────────────────────────────────────────────────────
  anthropic claude-opus-5-5 · high │ ━━━━━━━━━━━━ 742k ● 74.2%/1.0M
 ▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄▄
  ❯
 ▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀
  ~/repo                                [↑2 ↓1.0k R52k CH97.1%]
"""

PI_WORKING = PI_SCREEN.replace(" Want me to merge it once CI is green?", " ┌──────\n │  ➔ Read ✓\n └──────\n\n  ○ Cooking").replace("74.2%", "12.0%")

ASKS_MD = """\
---
title: asks
---

## Open

| id | ask | from | default if no answer | deadline | status |
|---|---|---|---|---|---|
| P-001 | Approve the gate | lane-a › Task A | Stay on test | 2999-12-08 5 PM | open |
| P-002 | Rotate the key \\| now | lane PM | Old key stays | 3 days after merge | waiting on a vendor |
| P-003 | Old one | lane-a › PM | — | 2026-01-01 | open (overdue) |

## Closed

| id | ask | from | default if no answer | deadline | status |
|---|---|---|---|---|---|
| P-000 | Done thing | lane-a › PM | x | Dec 1 | answered Dec 1: "yes" |
"""


class ParseTests(unittest.TestCase):
    def test_deadline_forms(self):
        today = dt.date(2026, 12, 7)
        self.assertEqual(rsb.parse_deadline("Tue Dec 8 5 PM", ET, today),
                         dt.datetime(2026, 12, 8, 17, 0, tzinfo=ET).astimezone(dt.timezone.utc))
        self.assertEqual(rsb.parse_deadline("Fri Dec 11", ET, today),
                         dt.datetime(2026, 12, 11, 23, 59, tzinfo=ET).astimezone(dt.timezone.utc))
        self.assertEqual(rsb.parse_deadline("2026-12-08 17:00 ET", ET, today),
                         dt.datetime(2026, 12, 8, 17, 0, tzinfo=ET).astimezone(dt.timezone.utc))
        self.assertEqual(rsb.parse_deadline("Jan 5", ET, today).astimezone(ET).year, 2027)
        self.assertIsNone(rsb.parse_deadline("none", ET, today))
        self.assertIsNone(rsb.parse_deadline("3 days after the vendor merges", ET, today))

    def test_asks_table(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lane-a" / "_asks.md"
            p.parent.mkdir()
            p.write_text(ASKS_MD)
            log = []
            asks = rsb.read_asks(p, ET, log)
        by_id = {a.id: a for a in asks}
        self.assertEqual(set(by_id), {"P-000", "P-001", "P-002", "P-003"})
        self.assertEqual(by_id["P-001"].status, "open")
        self.assertTrue(by_id["P-001"].in_format)
        self.assertEqual(by_id["P-001"].from_, "lane-a › Task A")
        self.assertEqual(by_id["P-002"].ask, "Rotate the key | now")
        self.assertEqual(by_id["P-002"].status, "open")          # shown as open...
        self.assertFalse(by_id["P-002"].in_format)               # ...and flagged
        self.assertTrue(by_id["P-003"].overdue)
        self.assertEqual(by_id["P-000"].status, "answered")
        self.assertTrue(any("P-002" in l for l in log))

    def test_deadline_rejects_bad_12h(self):
        self.assertIsNone(rsb.parse_deadline("Dec 8 18 PM", ET, dt.date(2026, 12, 7)))
        self.assertIsNotNone(rsb.parse_deadline("Dec 8 18:00", ET, dt.date(2026, 12, 7)))

    def test_asks_table_needs_separator_and_stops_at_glued_table(self):
        md = ("| id | ask | from | default | deadline | status |\n"
              "| P-1 | not a table: no separator row | x | y | none | open |\n"
              "\n"
              "| id | ask | from | default | deadline | status |\n"
              "|---|---|---|---|---|---|\n"
              "| P-2 | real | x | y | none | open |\n"
              "| name | value |\n"
              "|---|---|\n"
              "| P-3 | other table glued on |\n")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "_asks.md"
            p.write_text(md)
            self.assertEqual([a.id for a in rsb.read_asks(p, ET, [])], ["P-2"])

    def test_spinner_and_counters_are_not_activity(self):
        a = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        b = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(a, "  Done.\n  ◷ 1.2s · 40 words\n  ○ Cooking 12s\n" + PI_SCREEN)
        rsb.read_screen(b, "  Done.\n  ◷ 3.9s · 41 words\n  ⠙ Thinking 75s\n" + PI_SCREEN)
        self.assertEqual(a.screen_hash, b.screen_hash)

    def test_stale_child_record_does_not_override_root(self):
        t = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b")
        old, new = NOW - dt.timedelta(hours=1), NOW
        rsb.apply_status_records(t, [
            {"state": "working", "app": "pi", "updated_at": iso(new)},
            {"id": "ask", "state": "blocked", "kind": "question", "updated_at": iso(old)},
            {"id": "sub", "state": "working", "updated_at": iso(old)},
        ])
        self.assertEqual((t.rex_state, t.rex_kind, t.children_working), ("working", None, 0))
        rsb.apply_status_records(t, [
            {"state": "working", "app": "pi", "updated_at": iso(old)},
            {"id": "ask", "state": "blocked", "kind": "question", "updated_at": iso(new)},
        ])
        self.assertEqual((t.rex_state, t.rex_kind), ("blocked", "question"))

    def test_norm_where(self):
        self.assertEqual(rsb.norm_where("mac:lane-b > Build PM (P-3)"), "lane-b › build pm")
        self.assertEqual(rsb.norm_where("admin → PM"), "admin › pm")

    def test_read_screen(self):
        t = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(t, PI_SCREEN)
        self.assertEqual(t.model, "claude-opus-5-5")
        self.assertEqual(t.effort, "high")
        self.assertAlmostEqual(t.context_pct, 74.2)
        self.assertEqual(t.last_line, "Want me to merge it once CI is green?")
        # The footer (tokens, cwd) changing must not count as activity.
        t2 = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(t2, PI_SCREEN.replace("742k ● 74.2%", "743k ● 74.3%").replace("R52k", "R53k"))
        self.assertEqual(t.screen_hash, t2.screen_hash)

    def test_read_screen_skips_tool_boxes_and_shells(self):
        t = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(t, PI_WORKING)
        self.assertIsNone(t.last_line)          # a tool box below the text: mid-turn, no message yet
        sh = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="zsh")
        rsb.read_screen(sh, "root@host | 20:33:34 > ls?\n")
        self.assertIsNone(sh.last_line)

    def test_whole_last_message_is_read(self):
        """The ask can sit in any paragraph of the last message, not only the last line."""
        screen = (" ┌──────\n │ ➔ Bash ✓\n └──────\n"
                  " •  Thinking · wrapping up\n"
                  "    The PR body says it doesn't deploy.\n"
                  "    Before Thu Dec 10, 7:00 AM PT you need to:\n"
                  "    1. Run cd worker && npm run deploy.\n\n"
                  "    I didn't deploy, merge or touch secrets.\n\n"
                  "  Warning: MCP servers need attention:\n    sentry: needs sign-in\n  Run /mcp to fix.\n"
                  + PI_SCREEN[PI_SCREEN.index(" ───"):])
        t = rsb.Tab(machine="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(t, screen)
        self.assertIn("you need to: 1. Run cd worker", t.message)
        self.assertEqual(t.last_line, "I didn't deploy, merge or touch secrets.")   # startup warning dropped


def cfg_for(stall_hours=2.0):
    return rsb.Config(hosts=(), boards={}, timezone=ET, stall_hours=stall_hours, handoff_context_pct=70,
                      rex_bin="rex", todoist_bin="todoist", systemctl_bin="systemctl", timeout_s=5, host_budget_s=60,
                      retry_sleep_s=0)


def tab(**kw):
    base = dict(machine="hermes", session="lane-a", session_id="s", tab="Task A",
                window_id="w", block_id="b", program="pi", rex_state="done")
    base.update(kw)
    return rsb.Tab(**base)


class ClassifyTests(unittest.TestCase):
    def classify(self, t, asks=(), markers=(), open_tasks=(), task_mtime=None):
        rsb.classify(t, cfg_for(), NOW, list(asks), list(markers), set(open_tasks), task_mtime or {})
        return t

    def ask(self, from_, status="open"):
        return rsb.Ask(lane="lane-a", id="P-1", status=status, status_text=status, ask="Approve?", from_=from_,
                       default="hold", deadline="none")

    def marker(self, mid, kind):
        return rsb.Marker(mid, kind, Path(f"/x/{mid}.{kind}"), f"{mid} {kind} reason", NOW)

    def test_working(self):
        self.assertEqual(self.classify(tab(rex_state="working", last_activity=NOW)).state, rsb.STATE_WORKING)
        self.assertEqual(self.classify(tab(rex_state="idle", children_working=2, last_activity=NOW)).state, rsb.STATE_WORKING)

    def test_waiting(self):
        self.assertEqual(self.classify(tab(rex_state="blocked", rex_kind="question")).state, rsb.STATE_WAITING)
        for kind in ("permission", "auth"):
            self.assertEqual(self.classify(tab(rex_state="blocked", rex_kind=kind)).state, rsb.STATE_WAITING)
        t = self.classify(tab(rex_state="blocked", rex_kind=None, last_activity=NOW))   # no prompt kind: not proof
        self.assertEqual((t.state, t.note), (rsb.STATE_IDLE, "Rex: blocked, no prompt kind given"))
        self.assertEqual(self.classify(tab(), asks=[self.ask("lane-a › Task A")]).state, rsb.STATE_WAITING)
        self.assertEqual(self.classify(tab(), asks=[self.ask("lane-a › Task A", "answered")]).state, rsb.STATE_IDLE)
        # Only an open ask or a real Rex prompt: a WAITING marker or a question on screen is not Waiting.
        t = self.classify(tab(tab="59 drop anon", last_activity=NOW), markers=[self.marker("59", "WAITING")])
        self.assertEqual((t.state, t.note), (rsb.STATE_IDLE, "59.WAITING: 59 WAITING reason"))
        t = self.classify(tab(last_line="Want me to merge it?", last_activity=NOW))
        self.assertEqual((t.state, t.note), (rsb.STATE_IDLE, "Want me to merge it?"))
        # A question on screen while the agent is still working is not a wait.
        self.assertEqual(self.classify(tab(rex_state="working", last_activity=NOW)).state, rsb.STATE_WORKING)

    def test_ask_machine_prefix(self):
        mac_ask = self.ask("mac:lane-a › Task A")
        self.assertEqual(self.classify(tab(), asks=[mac_ask]).state, rsb.STATE_IDLE)          # hermes tab
        self.assertEqual(self.classify(tab(machine="mac"), asks=[mac_ask]).state, rsb.STATE_WAITING)
        # No prefix: the board's first host.
        plain = self.ask("lane-a › Task A")
        rsb.classify(t := tab(machine="mac"), cfg_for(), NOW, [plain], [], set(), {}, "hermes")
        self.assertEqual(t.state, rsb.STATE_IDLE)

    def test_blocked(self):
        self.assertEqual(self.classify(tab(rex_state="error")).state, rsb.STATE_BLOCKED)
        self.assertEqual(self.classify(tab(tab="68h fix"), markers=[self.marker("68h", "BLOCKED")]).state, rsb.STATE_BLOCKED)
        self.assertEqual(self.classify(tab(says_blocked=True, last_line="BLOCKED: no key")).state, rsb.STATE_BLOCKED)

    def test_stalled_and_idle(self):
        old = NOW - dt.timedelta(hours=3)
        self.assertEqual(self.classify(tab(tab="62h watch", last_activity=old), open_tasks={"62h"}).state, rsb.STATE_STALLED)
        self.assertEqual(self.classify(tab(rex_state="working", last_activity=old)).state, rsb.STATE_STALLED)
        self.assertEqual(self.classify(tab(last_activity=old)).state, rsb.STATE_IDLE)   # no open task
        # Recent task-file writes count as activity.
        fresh = {"62h": NOW.timestamp()}
        self.assertEqual(self.classify(tab(tab="62h watch", last_activity=old), open_tasks={"62h"}, task_mtime=fresh).state,
                         rsb.STATE_IDLE)

    def test_stale(self):
        old = NOW - dt.timedelta(hours=49)
        self.assertEqual(self.classify(tab(last_activity=old)).state, rsb.STATE_STALE)
        self.assertEqual(self.classify(tab(last_activity=NOW - dt.timedelta(hours=47))).state, rsb.STATE_IDLE)
        # No activity ever seen: stale once the board has known the tab 48h.
        self.assertEqual(self.classify(tab(last_activity=None, first_seen=old)).state, rsb.STATE_STALE)
        self.assertEqual(self.classify(tab(last_activity=None, first_seen=NOW)).state, rsb.STATE_IDLE)
        self.assertEqual(self.classify(tab(rex_state="blocked", last_activity=old)).state, rsb.STATE_IDLE)
        # Only idle tabs go stale: an open ask keeps it Waiting however old.
        self.assertEqual(self.classify(tab(last_activity=old), asks=[self.ask("lane-a › Task A")]).state, rsb.STATE_WAITING)

    def test_handoff_flag(self):
        t = self.classify(tab(context_pct=71.0))
        self.assertTrue(t.handoff_due)
        self.assertFalse(self.classify(tab(context_pct=70.0)).handoff_due)


class MarkerTests(unittest.TestCase):
    def test_scan(self):
        with tempfile.TemporaryDirectory() as d:
            lane = Path(d) / "lane-a" / "pm-1"
            lane.mkdir(parents=True)
            (lane / "59.WAITING").write_text("59 WAITING: gate\n")
            (lane / "54a.WAITING").write_text("54a WAITING\n")
            (lane / "54a.DONE").write_text("done\n")
            os.utime(lane / "54a.WAITING", (1, 1))   # DONE is newer -> closed
            (lane / "70-x-TASK.md").write_text("task\n")
            (lane / "71-y-TASK.md").write_text("task\n")
            (lane / "71.DONE").write_text("done\n")
            (lane / "deep" / "deeper" / "deepest").mkdir(parents=True)
            (lane / "deep" / "deeper" / "deepest" / "99.BLOCKED").write_text("too deep\n")
            markers, open_tasks, mtimes = rsb.scan_markers([Path(d)])
        self.assertEqual([(m.id, m.kind) for m in markers], [("59", "WAITING")])
        self.assertEqual(open_tasks, {"70"})
        self.assertIn("70", mtimes)


# --- Full runs against fakes -------------------------------------------------

FAKE_REX = r"""#!/usr/bin/env python3
import json, os, sys
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
args = sys.argv[1:]
server = "local"
if "-S" in args:
    server = args[args.index("-S") + 1]
i = args.index("api")
method = args[i + 2]
params = json.loads(args[i + 3]) if len(args) > i + 3 else {}
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"bin": "rex", "server": server, "method": method, "block_method": params.get("method"),
                          "autostart_off": "--autostart=false" in args}) + "\n")
srv = sc["servers"].get(server)
if isinstance(srv, str):
    srv = sc["servers"][srv]          # an alias for another server
if srv is None or srv.get("offline"):
    print((srv or {}).get("err", "dial tcp: connection refused"), file=sys.stderr); sys.exit(1)
if method == "hosts.list":
    print(json.dumps({"hosts": [{"label": k, "endpoints": v} for k, v in sc.get("hosts_list", {}).items()]}))
elif method == "server.version":
    print(json.dumps({"version": "test"}))
elif method == "session.list":
    print(json.dumps({"sessions": [{"session_id": s["id"], "label": s["label"]} for s in srv["sessions"]]}))
elif method == "session.view":
    s = next(s for s in srv["sessions"] if s["id"] == params["session_id"])
    if s.get("view_fails"):
        print("session went away", file=sys.stderr); sys.exit(1)
    print(json.dumps({"windows": [{"window_id": w["id"], "label": w["label"],
                                   "layers": [{"blocks": [{"block_id": b, "host_id": srv["blocks"][b].get("host_id", srv["host_id"])}
                                               for b in w["blocks"]]}]} for w in s["windows"]]}))
elif method == "block.method":
    b = srv["blocks"][params["block_id"]]
    m = params["method"]
    if m == "program_status" and b.get("status_fails"):
        print("private detail from the machine", file=sys.stderr); sys.exit(1)
    if m == "program_status":
        print(json.dumps({"records": b.get("records", [])}))
    elif m == "format":
        print(json.dumps({"content": b.get("screen", "")}))
    elif m == "process":
        print(json.dumps({"foreground": {"name": b.get("process", "zsh"), "argv0": "-zsh", "cwd": "/secret/cwd"}}))
    elif m == "title":
        print(json.dumps({"title": "secret title"}))
    else:
        print("no such method", file=sys.stderr); sys.exit(1)
else:
    print("unknown method " + method, file=sys.stderr); sys.exit(1)
"""

FAKE_SYSTEMCTL = r"""#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"bin": "systemctl", "args": args}) + "\n")
assert "list-timers" in args, args
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
now = sc["now_us"]   # fixed per test, so a minute boundary between runs can't change the note
timers = sc.get("user_timers" if "--user" in args else "timers", [])
print(json.dumps([{"unit": u, "next": (now + int(h * 3600e6)) if h is not None else None} for u, h in timers]))
"""

FAKE_TODOIST = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"bin": "todoist", "args": args}) + "\n")
if args[0] == "projects":
    print(json.dumps({"results": [{"id": "p1", "name": "Inbox", "parent_id": None},
                                  {"id": "p2", "name": "Work", "parent_id": None},
                                  {"id": "p2sub", "name": "Work Nested", "parent_id": "p2"},
                                  {"id": "p3", "name": "Home", "parent_id": None},
                                  {"id": "p4", "name": "Needs Noah", "parent_id": None}]}))
elif args[0] == "list":
    if "--label" in args:
        lbl = args[args.index("--label") + 1]
        if lbl == "empty-label":
            print(json.dumps({"results": [], "next_cursor": None}))
        else:
            # Deliberately include excluded project, nested excluded sub-project, unknown project_id,
            # and an unlabeled overdue task to verify client-side fail-closed filtering.
            print(json.dumps({"results": [
                {"content": "Work secret ask", "labels": [lbl], "project_id": "p2", "added_at": "2026-12-01T12:00:00Z", "due": {"date": "2026-12-10"}},
                {"content": "Work nested ask", "labels": [lbl], "project_id": "p2sub", "added_at": "2026-12-02T12:00:00Z"},
                {"content": "Unknown project ask", "labels": [lbl], "project_id": "p_unknown", "added_at": "2026-12-02T12:00:00Z"},
                {"content": "Unlabeled Nov 30 junk", "labels": [], "project_id": "p1", "added_at": "2025-11-30T12:00:00Z", "due": {"date": "2025-11-30"}},
                {"content": "Approve deploy gate", "labels": [lbl, "pennie"], "project_id": "p3", "added_at": "2026-12-03T15:00:00Z", "due": {"date": "2999-12-11"}},
                {"content": "Rotate old key", "labels": [lbl], "project_id": "p1", "added_at": "2026-12-08T15:00:00Z", "due": {"date": "2000-01-02T15:00:00Z"}},
                {"content": "Undated older ask", "labels": [lbl], "project_id": "p3", "added_at": "2026-12-01T15:00:00Z", "due": None},
            ], "next_cursor": None}))
    else:
        print(json.dumps({"results": [{"content": "Call the bank", "labels": ["noah"], "due": {"date": "2999-12-08"}, "project_id": "p3"},
                                      {"content": "Delegate: tidy notes", "labels": ["agent"], "project_id": "p1"},
                                      {"content": "Work-only task", "labels": [], "project_id": "p2", "due": {"date": "2000-01-01"}},
                                      {"content": "Decide on the gate", "labels": ["agent"], "project_id": "p4"},
                                      {"content": "Pay the old bill", "labels": [], "project_id": "p1", "due": {"date": "2000-01-02T15:00:00Z"}},
                                      {"content": "Future thing", "labels": [], "project_id": "p3", "due": {"date": "2999-01-01"}}],
                          "next_cursor": None}))
else:
    print("write command refused by test", file=sys.stderr); sys.exit(9)
"""


def rec(state, at=None, kind=None, msg="secret msg"):
    r = {"state": state, "app": "pi", "effective_app": "pi", "updated_at": iso(at or NOW), "msg": msg}
    if kind:
        r["kind"] = kind
    return r


def server(sessions, host_id):
    """sessions: {label: {tab: (block_id, block)}}; every block runs on host_id."""
    out = {"sessions": [], "blocks": {}, "host_id": host_id}
    for si, (slabel, tabs) in enumerate(sessions.items()):
        windows = []
        for wi, (tlabel, blocks) in enumerate(tabs.items()):
            ids = []
            for bid, block in blocks:
                out["blocks"][bid] = block
                ids.append(bid)
            windows.append({"id": f"win-{slabel}-{wi}", "label": tlabel, "blocks": ids})
        out["sessions"].append({"id": f"sess-{slabel}", "label": slabel, "windows": windows})
    return out


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name).resolve()   # macOS: /var is a symlink to /private/var
        self.d = d
        bin_dir = d / "bin"
        bin_dir.mkdir()
        for name, src in (("rex", FAKE_REX), ("todoist", FAKE_TODOIST), ("systemctl", FAKE_SYSTEMCTL)):
            p = bin_dir / name
            p.write_text(src)
            p.chmod(0o755)
        self.log = d / "calls.jsonl"
        self.vault = d / "vault"
        (self.vault / "lane-a").mkdir(parents=True)
        (self.vault / "lane-a" / "_asks.md").write_text(ASKS_MD)
        markers = d / "streams" / "lane-a" / "pm-1"
        markers.mkdir(parents=True)
        (markers / "68h.BLOCKED").write_text("68h BLOCKED: needs a key\n")
        old = NOW - dt.timedelta(hours=5)
        (markers / "62h-watch-TASK.md").write_text("task\n")
        os.utime(markers / "62h-watch-TASK.md", (old.timestamp(), old.timestamp()))
        self.scenario = {"now_us": int(NOW.timestamp() * 1_000_000), "timers": [["lane-62h-watch.timer", 15], ["lane-68h-x.timer", 2], ["lane-voice-drift.timer", 1],
                                    ["lane-99-done.timer", None]],
                         "user_timers": [], "servers": {
            "local": server(host_id="aaaa-1111", sessions={"lane-a": {
                "Task A": [("b-task", {"records": [rec("working")], "screen": PI_WORKING})],
                "PM": [("b-ask", {"records": [rec("done", old)], "screen": PI_SCREEN})],
                "68h fix": [("b-68h", {"records": [rec("done")], "screen": PI_WORKING})],
                "lane": [("b-sh", {"process": "zsh", "screen": "root@h | 20:33:34 >\n"})],
                "62h watch": [("b-62h", {"records": [rec("done", old)], "screen": PI_WORKING})],
            }}),
            "fw-label": server(host_id="bbbb-3333", sessions={"acct": {
                "PM": [("fw-1", {"records": [rec("working")], "screen": PI_SCREEN})],
                "notes": [("fw-2", {"records": [rec("idle")], "screen": PI_SCREEN}),
                          ("fw-3", {"process": "leaf", "screen": PI_SCREEN})],
            }}),
            "https://mac.example": server(host_id="aaaa-2222", sessions={"personal": {
                "site": [("bm", {"records": [rec("working")], "screen": PI_WORKING})],
            }}),
        }}
        self.write_scenario()
        self.config = d / "config.json"
        self.config.write_text(json.dumps({
            "rex_bin": str(bin_dir / "rex"), "todoist_bin": str(bin_dir / "todoist"),
            "systemctl_bin": str(bin_dir / "systemctl"), "timeout_s": 5, "retry_sleep_s": 0,
            "boards": {
                "main": {"path": str(self.vault / "_board.md"), "title": "Board",
                         "asks": [str(self.vault / "lane-a" / "_asks.md"), str(self.vault / "lane-b" / "_asks.md")],
                         "marker_dirs": [str(d / "streams")], "todoist": {"exclude_projects": ["Work"]}},
                "other": {"path": str(self.vault / "_board-other.md"), "title": "Other", "status_only": True},
            },
            "hosts": [
                {"name": "hermes", "server": "local", "board": "main", "capture": True, "host_id": "aaaa-1111"},
                {"name": "mac", "server": "https://mac.example", "board": "main", "capture": True, "host_id": "aaaa-2222"},
                # capture: true is ignored on a status-only board.
                {"name": "other", "server": "fw-label", "board": "other", "capture": True, "host_id": "bbbb-3333"},
            ],
        }))
        self.state = d / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def write_scenario(self):
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))

    def run_board(self, *extra):
        env = dict(os.environ, FAKE_SCENARIO=str(self.d / "scenario.json"), FAKE_LOG=str(self.log))
        return subprocess.run([sys.executable, str(SCRIPT), "--config", str(self.config), "--state-dir", str(self.state), *extra],
                              capture_output=True, text=True, env=env, timeout=60)

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_full_run(self):
        r = self.run_board()
        self.assertEqual(r.returncode, 0, r.stderr)
        main = (self.vault / "_board.md").read_text()
        other = (self.vault / "_board-other.md").read_text()
        self.assertIn("## Open asks (3, 1 need format)", main)                     # P-001, P-002, P-003; not the answered one
        self.assertIn("**(past: default applies)**", main)        # P-003
        self.assertRegex(main, r"\| hermes \| lane-a › Task A \| \*\*Waiting on Noah\*\* \| ask P-001")
        self.assertRegex(main, r"\| hermes \| lane-a › PM \| \*\*Waiting on Noah\*\* · Handoff due \| ask P-003")
        self.assertRegex(main, r"\| hermes \| lane-a › 68h fix \| \*\*Blocked\*\* \| 68h\.BLOCKED")
        self.assertRegex(main, r"\| hermes \| lane-a › lane \| Idle \|  \| zsh \|")
        self.assertRegex(main, r"\| mac \| personal › site \| Working \|")
        self.assertIn("claude-opus-5-5 · high · 74%", main)
        self.assertIn("### Home (2)", main)
        self.assertIn("- Call the bank · due 2999-12-08 · `noah`", main)
        self.assertIn("### Inbox (2)", main)
        self.assertNotIn("Work-only task", main)                  # excluded project
        self.assertNotIn("acct", main)
        # Status-only board: labels, program, status.
        self.assertRegex(other, r"\| other \| acct › PM \| Working \| pi \|")
        self.assertRegex(other, r"\| other \| acct › notes \(pane 1\) \| Idle \| pi \|")
        self.assertRegex(other, r"\| other \| acct › notes \(pane 2\) \| Idle \| leaf \|")
        for leak in ("secret", "claude-opus", "%", "Want me"):
            self.assertNotIn(leak, other)
        calls = self.calls()
        self.assertTrue(all(c["autostart_off"] for c in calls if c["bin"] == "rex"), "a rex call could autostart a server")
        fw = [c for c in calls if c["bin"] == "rex" and c["server"] == "fw-label"]
        self.assertEqual({c["method"] for c in fw}, {"server.version", "session.list", "session.view", "block.method"})
        self.assertEqual({c["block_method"] for c in fw if c["method"] == "block.method"}, {"program_status", "process"})
        # process only for the block with no status record.
        self.assertEqual(sum(1 for c in fw if c["block_method"] == "process"), 1)
        self.assertFalse([c for c in calls if c.get("block_method") == "title"])
        # Todoist: read-only commands only.
        self.assertEqual({c["args"][0] for c in calls if c["bin"] == "todoist"}, {"projects", "list"})
        self.assertIn("changed=[main,other]", (self.state / "board.log").read_text())
        self.assertRegex(main, r"Checked \w+ \d+ \d+:\d\d [AP]M ET \(every 15 min\) · content last changed \w+ \d+")
        # Armed timer for the 68h task, but the tab is Blocked: Blocked wins. The Scheduled tab:
        self.assertRegex(main, r"\| hermes \| lane-a › 62h watch \| Scheduled \| timer lane-62h-watch.timer fires ")
        # New boards are private.
        self.assertEqual(stat_mode(self.vault / "_board.md"), 0o600)

    def test_every_run_updates_the_checked_time_and_keeps_mode(self):
        self.assertEqual(self.run_board().returncode, 0)
        p = self.vault / "_board.md"
        os.chmod(p, 0o640)
        first = p.read_text()
        changed_line = [l for l in first.splitlines() if l.startswith("Checked ")][0].split("content last changed ")[1]
        os.utime(p, ns=(1, 1))
        self.assertEqual(self.run_board().returncode, 0)
        self.assertNotEqual(p.stat().st_mtime_ns, 1, "the Checked time must be written every run")
        second = p.read_text()
        self.assertIn("content last changed " + changed_line, second)   # content didn't change
        runs = [l for l in (self.state / "board.log").read_text().splitlines() if " run " in l]
        self.assertIn("changed=[] unchanged=[main,other]", runs[-1])
        self.assertEqual(stat_mode(p), 0o640)
        # A real change moves "content last changed".
        self.scenario["servers"]["local"]["blocks"]["b-task"]["records"] = [rec("error")]
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        self.assertRegex(p.read_text(), r"lane-a › Task A \| \*\*Blocked\*\*")
        runs = [l for l in (self.state / "board.log").read_text().splitlines() if " run " in l]
        self.assertIn("changed=[main]", runs[-1])

    def test_stale_tabs_get_their_own_section(self):
        self.scenario["servers"]["local"]["sessions"][0]["windows"].append({"id": "win-old", "label": "old idea", "blocks": ["b-old"]})
        self.scenario["servers"]["local"]["blocks"]["b-old"] = {
            "records": [rec("done", NOW - dt.timedelta(hours=60))], "screen": PI_SCREEN, "host_id": "aaaa-1111"}
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        main = (self.vault / "_board.md").read_text()
        tabs_section = main.split("## Tabs")[1].split("## Stale")[0]
        self.assertNotIn("old idea", tabs_section)
        self.assertIn("## Stale: idle for 48h or more (1)", main)
        self.assertRegex(main, r"\| hermes \| lane-a › old idea \| \w+ \d+ \d+:\d\d [AP]M \|")
        self.assertIn("· 1 Stale", main)

    def test_asks_out_of_format_are_flagged(self):
        r = self.run_board()
        self.assertEqual(r.returncode, 0, r.stderr)
        main = (self.vault / "_board.md").read_text()
        self.assertIn("## Open asks (3, 1 need format)", main)
        self.assertRegex(main, r"\| P-002 \|.*\| \*\*needs format\*\* \(waiting on a vendor\) \|")

    def test_scheduled_marker(self):
        (self.d / "streams" / "lane-a" / "pm-1" / "70.SCHEDULED").write_text("70 SCHEDULED: wakes Tue 9 AM ET\n")
        (self.d / "streams" / "lane-a" / "pm-1" / "70-x-TASK.md").write_text("task\n")
        self.scenario["servers"]["local"] = server(host_id="aaaa-1111", sessions={"lane-a": {
            "70 wait": [("b-70", {"records": [rec("done", NOW - dt.timedelta(hours=5))], "screen": PI_WORKING})]}})
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        self.assertRegex((self.vault / "_board.md").read_text(), r"\| lane-a › 70 wait \| Scheduled \| 70\.SCHEDULED: 70 SCHEDULED: wakes Tue")

    def test_offline_and_partial_hosts(self):
        self.scenario["servers"]["https://mac.example"]["offline"] = True
        self.scenario["servers"]["fw-label"]["offline"] = True
        self.scenario["servers"]["local"]["sessions"].append(
            {"id": "sess-gone", "label": "gone", "windows": [], "view_fails": True})
        self.write_scenario()
        r = self.run_board()
        self.assertEqual(r.returncode, 0, r.stderr)
        main = (self.vault / "_board.md").read_text()
        self.assertRegex(main, r"\| mac \| — \| offline \| server.version failed")
        self.assertRegex(main, r"\| hermes \| — \| not read \| session gone: session.view failed")
        self.assertIn("hermes 5 tabs (partial)", main)
        self.assertIn("lane-a › Task A", main)                    # hermes still listed
        self.assertRegex((self.vault / "_board-other.md").read_text(), r"\| other \| — \| offline \|")

    def test_activity_survives_an_offline_run(self):
        self.assertEqual(self.run_board().returncode, 0)
        before = json.loads((self.state / "state.json").read_text())["tabs"]
        self.assertIn("mac/bm", before)
        self.scenario["servers"]["https://mac.example"]["offline"] = True
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        after = json.loads((self.state / "state.json").read_text())["tabs"]
        self.assertEqual(after["mac/bm"]["screen_hash"], before["mac/bm"]["screen_hash"])

    def test_dry_run_writes_nothing(self):
        r = self.run_board("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("# Board", r.stdout)
        self.assertFalse(self.state.exists())
        self.assertFalse((self.vault / "_board.md").exists())

    def test_bad_configs(self):
        self.config.write_text("{")
        r = self.run_board()
        self.assertEqual(r.returncode, 1)
        self.assertIn("not valid JSON", r.stderr)
        good = {"boards": {"a": {"path": str(self.d / "a.md")}, "b": {"path": str(self.d / "b.md"), "status_only": True}}}
        (self.d / "real").mkdir()
        (self.d / "link").symlink_to(self.d / "real")
        bad = [
            ({"hosts": [{"name": "x", "board": "a"}, {"name": "x", "server": "s", "board": "a"}]}, "used twice"),
            ({"hosts": [{"name": "x", "board": "a"}, {"name": "y", "server": "local", "board": "b"}]}, "same Rex server"),
            ({"hosts": [{"name": "x", "board": "a", "capture": "yes"}]}, "true or false"),
            ({"hosts": [{"name": "x", "board": "a"}], "boards": {"a": {"path": str(self.d / "same.md")}, "b": {"path": str(self.d / "same.md")}}},
             "two boards"),
            ({"hosts": [{"name": "x", "board": "a"}],
              "boards": {"a": {"path": str(self.d / "a.md"), "todoist": {"project": "A", "exclude_projects": ["B"]}}}},
             "one of"),
            ({"hosts": [{"name": "x", "board": "a"}],
              "boards": {"a": {"path": str(self.d / "a.md"), "todoist": {"project": "A", "due_today_or_overdue": True}}}},
             "use projects"),
            ({"hosts": [{"name": "x", "board": "a"}],
              "boards": {"a": {"path": str(self.d / "a.md"), "todoist": {"label": ""}}}},
             "non-empty name"),
            ({"hosts": [{"name": "x", "board": "a"}],
              "boards": {"a": {"path": str(self.d / "a.md"), "todoist": {"label": "@needs-noah"}}}},
             "without '@'"),
            ({"hosts": [{"name": "x", "board": "a"}],
              "boards": {"a": {"path": str(self.d / "a.md"), "todoist": {"label": "needs-noah", "projects": ["Inbox"]}}}},
             "cannot be combined"),
            ({"hosts": [{"name": "x", "board": "a"}],
              "boards": {"a": {"path": str(self.d / "a.md"), "todoist": {"label": "needs-noah", "due_today_or_overdue": True}}}},
             "not used"),
            ({"hosts": [{"name": "x", "board": "a"}], "boards": {"a": {"path": str(self.d / "link" / "a.md")}}}, "symlink"),
        ]
        for extra, msg in bad:
            self.config.write_text(json.dumps({**good, **extra}))
            r = self.run_board("--check-config")
            self.assertEqual(r.returncode, 1, extra)
            self.assertIn(msg, r.stderr)
        self.config.write_text(json.dumps({**good, "hosts": [{"name": "x", "board": "a"}]}))
        self.assertEqual(self.run_board("--check-config").returncode, 0)


    def board_calls(self, server, block_method=None):
        return [c for c in self.calls() if c["bin"] == "rex" and c["server"] == server
                and (block_method is None or c.get("block_method") == block_method)]

    def test_alias_of_a_status_only_host_gets_no_screen_reads(self):
        cfg = json.loads(self.config.read_text())
        cfg["hosts"][1]["server"] = "https://work.example"      # "mac" is really the status-only machine
        self.config.write_text(json.dumps(cfg))
        self.scenario["servers"]["https://work.example"] = "fw-label"
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        self.assertFalse(self.board_calls("https://work.example", "format"))
        main = (self.vault / "_board.md").read_text()
        self.assertIn("isn't this host's pinned host_id", main)
        self.assertNotIn("Want me", main.split("## Tabs")[1].split("## Todoist")[0].replace("lane-a › PM", ""))

    def test_blocks_from_another_machine_are_not_captured(self):
        # A block on the main host that actually runs on the status-only machine.
        self.scenario["servers"]["local"]["blocks"]["b-task"]["host_id"] = "bbbb-3333"
        self.scenario["servers"]["fw-label"]["offline"] = True     # identity doesn't depend on seeing it
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        self.assertEqual(len(self.board_calls("local", "format")), 4)   # the other four local blocks
        task_row = [l for l in (self.vault / "_board.md").read_text().splitlines() if "Task A" in l and l.startswith("| hermes")][0]
        self.assertNotIn("Done. The PR is open.", task_row)

    def test_rex_errors_are_never_shown_or_logged(self):
        self.scenario["servers"]["fw-label"]["offline"] = True
        self.scenario["servers"]["fw-label"]["err"] = "secret detail from the work machine"
        self.scenario["servers"]["https://mac.example"]["offline"] = True
        self.scenario["servers"]["https://mac.example"]["err"] = "secret detail from the mac"
        self.scenario["servers"]["local"]["blocks"]["b-task"]["status_fails"] = True
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        other = (self.vault / "_board-other.md").read_text()
        main = (self.vault / "_board.md").read_text()
        self.assertRegex(other, r"\| other \| — \| offline \| server.version failed \|")
        self.assertRegex(main, r"\| mac \| — \| offline \| server.version failed \|")
        self.assertNotIn("secret", other + main + (self.state / "board.log").read_text())
        self.assertNotIn("private detail", main)
        # A status read that fails is "not read", not Idle.
        self.assertRegex(main, r"\| lane-a › Task A \| not read \| status not read: block.method failed")

    def test_capture_needs_a_pinned_host_id(self):
        cfg = json.loads(self.config.read_text())
        del cfg["hosts"][0]["host_id"]
        self.config.write_text(json.dumps(cfg))
        r = self.run_board("--check-config")
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs its Rex host_id", r.stderr)

    def test_capture_pin_overlapping_a_status_only_machine(self):
        cfg = json.loads(self.config.read_text())
        cfg["hosts"][1]["host_id"] = "bbbb-3333"                 # mac pinned to the work machine's id
        self.config.write_text(json.dumps(cfg))
        r = self.run_board("--check-config")
        self.assertEqual(r.returncode, 1)
        self.assertIn("status-only machine's", r.stderr)
        # The work machine's declared id is wrong, but its blocks show the mac pin: still no capture.
        cfg["hosts"][1]["host_id"] = "aaaa-2222"
        cfg["hosts"][2]["host_id"] = "cccc-4444"
        self.config.write_text(json.dumps(cfg))
        self.scenario["servers"]["fw-label"]["host_id"] = "aaaa-2222"
        for b in self.scenario["servers"]["fw-label"]["blocks"].values():
            b.pop("host_id", None)
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        self.assertFalse(self.board_calls("https://mac.example", "format"))
        self.assertIn("pinned host_id was seen on a status-only host", (self.vault / "_board.md").read_text())

    def test_status_only_host_needs_a_host_id(self):
        cfg = json.loads(self.config.read_text())
        del cfg["hosts"][2]["host_id"]
        self.config.write_text(json.dumps(cfg))
        r = self.run_board("--check-config")
        self.assertEqual(r.returncode, 1)
        self.assertIn("status-only board, so it needs its Rex host_id", r.stderr)

    def test_host_ids_helper(self):
        r = self.run_board("--host-ids")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("hermes: aaaa-1111", r.stdout)
        self.assertIn("other: bbbb-3333", r.stdout)
        self.assertFalse([c for c in self.calls() if c.get("block_method") == "format"])

    def test_empty_todoist_allowlist_lists_nothing(self):
        cfg = json.loads(self.config.read_text())
        cfg["boards"]["main"]["todoist"] = {"projects": []}
        self.config.write_text(json.dumps(cfg))
        self.assertEqual(self.run_board().returncode, 0)
        main = (self.vault / "_board.md").read_text()
        self.assertIn("No open tasks.", main)
        self.assertNotIn("Call the bank", main)

    def test_todoist_needs_noah_plus_due(self):
        cfg = json.loads(self.config.read_text())
        cfg["boards"]["main"]["todoist"] = {"projects": ["Needs Noah"], "due_today_or_overdue": True,
                                            "exclude_projects": ["Work"]}
        self.config.write_text(json.dumps(cfg))
        self.assertEqual(self.run_board().returncode, 0)
        section = (self.vault / "_board.md").read_text().split("## Todoist inbox (Noah)")[1].split("## How states")[0]
        self.assertIn("### Needs Noah (1)", section)
        self.assertIn("- Decide on the gate · `agent`", section)
        self.assertIn("### Due today or overdue (1)", section)
        self.assertIn("- Pay the old bill · _Inbox_ · due 2000-01-02T15:00:00Z", section)
        for absent in ("Work-only task", "Future thing", "Call the bank"):   # excluded project, not due yet
            self.assertNotIn(absent, section)
        self.assertEqual({c["args"][0] for c in self.calls() if c["bin"] == "todoist"}, {"projects", "list"})

    def test_todoist_due_date_parsing(self):
        et = ZoneInfo("America/New_York")
        self.assertEqual(rsb.task_due_date({"due": {"date": "2026-12-08"}}, et), dt.date(2026, 12, 8))
        self.assertEqual(rsb.task_due_date({"due": {"date": "2026-12-08T03:00:00Z"}}, et), dt.date(2026, 12, 7))
        self.assertEqual(rsb.task_due_date({"due": {"date": "2026-12-08T11:00:00"}}, et), dt.date(2026, 12, 8))
        self.assertIsNone(rsb.task_due_date({"due": None}, et))

    def test_todoist_age_days(self):
        et = ZoneInfo("America/New_York")
        today = dt.date(2026, 12, 10)
        self.assertEqual(rsb.task_age_days({"added_at": "2026-12-03T15:00:00Z"}, today, et), 7)
        # 2026-12-10T03:00:00Z is 2026-12-09 10 PM ET -> 1d old on Dec 10 ET.
        self.assertEqual(rsb.task_age_days({"added_at": "2026-12-10T03:00:00Z"}, today, et), 1)
        self.assertEqual(rsb.task_age_days({"created_at": "2026-12-10T15:00:00Z"}, today, et), 0)
        self.assertEqual(rsb.task_age_days({"added_at": "2026-12-12T00:00:00Z"}, today, et), 0)
        self.assertIsNone(rsb.task_age_days({}, today, et))

    def test_todoist_label_mode_excludes_projects_and_drops_due_list(self):
        cfg = json.loads(self.config.read_text())
        cfg["boards"]["main"]["todoist"] = {"label": "needs-noah", "exclude_projects": ["Work"]}
        self.config.write_text(json.dumps(cfg))
        self.assertEqual(self.run_board().returncode, 0)
        section = (self.vault / "_board.md").read_text().split("## Todoist: @needs-noah (3)")[1].split("## How states")[0]
        self.assertIn("Read-only (`@needs-noah & !#Work`). The board never creates, closes or changes Todoist tasks.", section)
        self.assertIn("| Task | Project | Age | Due |", section)
        self.assertNotIn("Due today or overdue", section)
        for absent in ("Work secret ask", "Work nested ask", "Unknown project ask", "Unlabeled Nov 30 junk"):
            self.assertNotIn(absent, section)
        # Overdue due-date task sorts before future due-date task, which sorts before undated task.
        idx_overdue = section.index("| Rotate old key | Inbox |")
        idx_future = section.index("| Approve deploy gate | Home |")
        idx_undated = section.index("| Undated older ask | Home |")
        self.assertLess(idx_overdue, idx_future)
        self.assertLess(idx_future, idx_undated)
        self.assertIn("2000-01-02 **(overdue)**", section)
        self.assertIn("2999-12-11", section)
        self.assertRegex(section, r"\| Undated older ask \| Home \| \d+d \| — \|")
        # Read-only CLI calls only, passing --label needs-noah.
        t_calls = [c["args"] for c in self.calls() if c["bin"] == "todoist"]
        self.assertEqual({a[0] for a in t_calls}, {"projects", "list"})
        self.assertTrue(any(a[0] == "list" and "--label" in a and "needs-noah" in a for a in t_calls))

    def test_todoist_label_mode_empty(self):
        cfg = json.loads(self.config.read_text())
        cfg["boards"]["main"]["todoist"] = {"label": "empty-label", "exclude_projects": ["Work"]}
        self.config.write_text(json.dumps(cfg))
        self.assertEqual(self.run_board().returncode, 0)
        text = (self.vault / "_board.md").read_text()
        self.assertIn("## Todoist: @empty-label (0)", text)
        self.assertIn("No open tasks.", text)

    def test_board_symlink_is_refused(self):
        target = self.d / "outside.md"
        target.write_text("keep me\n")
        self.vault.mkdir(exist_ok=True)
        (self.vault / "_board.md").symlink_to(target)
        r = self.run_board()
        self.assertEqual(r.returncode, 1)
        self.assertEqual(target.read_text(), "keep me\n")
        self.assertIn("symlink", (self.state / "board.log").read_text())

    def test_intermediate_symlink_is_refused_at_write_time(self):
        outside = self.d / "outside"
        (outside / "sub").mkdir(parents=True)
        base = self.d / "vault2"
        (base / "sub").mkdir(parents=True)
        board = base / "sub" / "b.md"
        rsb.write_board(board, "x\n")
        # Swap an ancestor for a symlink after the config was checked.
        (base / "sub" / "b.md").unlink()
        (base / "sub").rmdir()
        (base / "sub").symlink_to(outside / "sub")
        with self.assertRaises(OSError):
            rsb.write_board(board, "y\n")
        self.assertFalse((outside / "sub" / "b.md").exists())

    def test_null_privacy_flags_are_rejected(self):
        for board_extra, host_extra in (({"status_only": None}, {}), ({}, {"capture": None})):
            cfg = {"boards": {"a": {"path": str(self.d / "a.md"), **board_extra}},
                   "hosts": [{"name": "x", "board": "a", **host_extra}]}
            self.config.write_text(json.dumps(cfg))
            r = self.run_board("--check-config")
            self.assertEqual(r.returncode, 1, cfg)
            self.assertIn("true or false", r.stderr)


def stat_mode(p):
    return p.stat().st_mode & 0o777


if __name__ == "__main__":
    unittest.main()
