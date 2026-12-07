#!/usr/bin/env python3
"""rex-status-board: unit tests for parsing and state, plus full runs against a
fake `rex`, `rexboard` and `todoist`. No Rex server, network or model."""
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
| P-001 | Approve the gate | lane-a › Task A | Stay on test | Tue Dec 8 5 PM | open |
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

    def test_norm_where(self):
        self.assertEqual(rsb.norm_where("mac:lane-b > Build PM (P-3)"), "lane-b › build pm")
        self.assertEqual(rsb.norm_where("admin → PM"), "admin › pm")

    def test_read_screen(self):
        t = rsb.Tab(machine="h", host_key="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(t, PI_SCREEN)
        self.assertEqual(t.model, "claude-opus-5-5")
        self.assertEqual(t.effort, "high")
        self.assertAlmostEqual(t.context_pct, 74.2)
        self.assertTrue(t.ends_on_question)
        self.assertEqual(t.last_line, "Want me to merge it once CI is green?")
        # The footer (tokens, cwd) changing must not count as activity.
        t2 = rsb.Tab(machine="h", host_key="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(t2, PI_SCREEN.replace("742k ● 74.2%", "743k ● 74.3%").replace("R52k", "R53k"))
        self.assertEqual(t.screen_hash, t2.screen_hash)

    def test_read_screen_skips_tool_boxes_and_shells(self):
        t = rsb.Tab(machine="h", host_key="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="pi")
        rsb.read_screen(t, PI_WORKING)
        self.assertEqual(t.last_line, "Done. The PR is open.")
        self.assertFalse(t.ends_on_question)
        sh = rsb.Tab(machine="h", host_key="h", session="s", session_id="x", tab="t", window_id="w", block_id="b", program="zsh")
        rsb.read_screen(sh, "root@host | 20:33:34 > ls?\n")
        self.assertIsNone(sh.last_line)
        self.assertFalse(sh.ends_on_question)


def cfg_for(stall_hours=2.0):
    return rsb.Config(hosts=(), boards={}, timezone=ET, stall_hours=stall_hours, handoff_context_pct=70,
                      rex_bin="rex", rexboard_bin="rexboard", todoist_bin="todoist", timeout_s=5)


def tab(**kw):
    base = dict(machine="hermes", host_key="hermes", session="lane-a", session_id="s", tab="Task A",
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
        self.assertEqual(self.classify(tab(), asks=[self.ask("lane-a › Task A")]).state, rsb.STATE_WAITING)
        self.assertEqual(self.classify(tab(), asks=[self.ask("lane-a › Task A", "answered")]).state, rsb.STATE_IDLE)
        self.assertEqual(self.classify(tab(tab="59 drop anon"), markers=[self.marker("59", "WAITING")]).state, rsb.STATE_WAITING)
        t = self.classify(tab(ends_on_question=True, last_line="Merge it?"))
        self.assertEqual((t.state, t.note), (rsb.STATE_WAITING, "Merge it?"))
        # A question on screen while the agent is still working is not a wait.
        self.assertEqual(self.classify(tab(rex_state="working", ends_on_question=True, last_activity=NOW)).state, rsb.STATE_WORKING)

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

FAKE_REX = r'''#!/usr/bin/env python3
import json, os, sys
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
args = sys.argv[1:]
server = "local"
if "-S" in args:
    server = args[args.index("-S") + 1]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"bin": "rex", "server": server, "args": args}) + "\n")
assert "--autostart=false" in args, "rex called without --autostart=false"
srv = sc["servers"].get(server)
if srv is None or srv.get("offline"):
    print("dial tcp: connection refused", file=sys.stderr); sys.exit(1)
i = args.index("api")
method = args[i + 2]
params = json.loads(args[i + 3]) if len(args) > i + 3 else {}
if method == "server.version":
    print(json.dumps({"version": "test"}))
elif method == "session.list":
    print(json.dumps({"sessions": [{"session_id": s["id"], "label": s["label"]} for s in srv["sessions"]]}))
elif method == "session.view":
    s = next(s for s in srv["sessions"] if s["id"] == params["session_id"])
    print(json.dumps({"windows": [{"window_id": w["id"], "label": w["label"], "layers": [{"blocks": [{"block_id": b} for b in w["blocks"]]}]} for w in s["windows"]]}))
elif method == "block.method":
    b = srv["blocks"][params["block_id"]]
    m = params["method"]
    if m == "program_status":
        print(json.dumps({"records": b.get("records", [])}))
    elif m == "format":
        print(json.dumps({"content": b.get("screen", "")}))
    elif m == "process":
        print(json.dumps({"foreground": {"name": b.get("process", "zsh"), "argv0": b.get("process", "zsh")}}))
    else:
        print("no such method", file=sys.stderr); sys.exit(1)
else:
    print("unknown method " + method, file=sys.stderr); sys.exit(1)
'''

FAKE_REXBOARD = r'''#!/usr/bin/env python3
import json, os, sys
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"bin": "rexboard", "args": args}) + "\n")
assert args[:4] == ["ls", "--direct", "--json", "--all"], args
rows = sc["rexboard_rows"]
if "--host" in args:
    h = args[args.index("--host") + 1]
    rows = [r for r in rows if r["host"] == h]
print(json.dumps(rows))
'''

FAKE_TODOIST = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"bin": "todoist", "args": args}) + "\n")
if args[0] == "projects":
    print(json.dumps({"results": [{"id": "p1", "name": "Inbox"}]}))
elif args[0] == "list":
    print(json.dumps({"results": [{"content": "Call the bank", "labels": ["noah"], "due": {"date": "2026-12-08"}},
                                  {"content": "Delegate: tidy notes", "labels": ["agent"]}], "next_cursor": None}))
else:
    print("write command refused by test", file=sys.stderr); sys.exit(9)
'''


def rb_row(host, session, tab, block, state="done", harness="pi", updated=None, children=None):
    return {"key": f"{host}/{block}", "host": host, "session_id": f"sess-{session}", "session": session,
            "window_id": f"win-{tab}", "tab": tab, "block_id": block, "harness": harness, "process": "node",
            "state": state, "kind": None, "since": iso(updated or NOW), "since_estimated": False,
            "updated_at": iso(updated or NOW), "children": children or {}, "usage": None,
            "title": "π - secret title", "msg": "secret msg", "ask": None}


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.d = d
        bin_dir = d / "bin"
        bin_dir.mkdir()
        for name, src in (("rex", FAKE_REX), ("rexboard", FAKE_REXBOARD), ("todoist", FAKE_TODOIST)):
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
        self.scenario = {
            "servers": {
                "local": {"sessions": [], "blocks": {
                    "b-task": {"screen": PI_WORKING}, "b-ask": {"screen": PI_SCREEN},
                    "b-68h": {"screen": PI_WORKING}, "b-sh": {"screen": "root@h | 20:33:34 >\n"}}},
                "fw-label": {"sessions": [], "blocks": {}},
                "https://mac.example": {
                    "sessions": [{"id": "sm", "label": "personal", "windows": [{"id": "wm", "label": "site", "blocks": ["bm"]}]}],
                    "blocks": {"bm": {"records": [{"state": "working", "app": "pi", "effective_app": "pi", "updated_at": iso(NOW)}],
                                      "screen": PI_WORKING}}},
            },
            "rexboard_rows": [
                rb_row("local", "lane-a", "Task A", "b-task", state="working"),
                rb_row("local", "lane-a", "PM", "b-ask", state="done", updated=old),
                rb_row("local", "lane-a", "68h fix", "b-68h", state="done"),
                rb_row("local", "lane-a", "lane", "b-sh", state="unknown", harness=None),
                rb_row("fw-label", "acct", "PM", "fw-1", state="working"),
                rb_row("fw-label", "acct", "notes", "fw-2", state="idle"),
            ],
        }
        self.write_scenario()
        self.config = d / "config.json"
        self.config.write_text(json.dumps({
            "rex_bin": str(bin_dir / "rex"), "rexboard_bin": str(bin_dir / "rexboard"), "todoist_bin": str(bin_dir / "todoist"),
            "timeout_s": 5,
            "boards": {
                "main": {"path": str(self.vault / "_board.md"), "title": "Board",
                         "asks": [str(self.vault / "lane-a" / "_asks.md"), str(self.vault / "lane-b" / "_asks.md")],
                         "marker_dirs": [str(d / "streams")], "todoist": {"project": "Inbox"}},
                "other": {"path": str(self.vault / "_board-other.md"), "title": "Other", "status_only": True},
            },
            "hosts": [
                {"name": "hermes", "rexboard_host": "local", "board": "main", "capture": True},
                {"name": "mac", "server": "https://mac.example", "board": "main", "capture": True},
                {"name": "other", "rexboard_host": "fw-label", "board": "other", "capture": True},
            ],
        }))
        self.state = d / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def write_scenario(self):
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))

    def run_board(self):
        env = dict(os.environ, FAKE_SCENARIO=str(self.d / "scenario.json"), FAKE_LOG=str(self.log))
        return subprocess.run([sys.executable, str(SCRIPT), "--config", str(self.config), "--state-dir", str(self.state)],
                              capture_output=True, text=True, env=env, timeout=60)

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_full_run(self):
        r = self.run_board()
        self.assertEqual(r.returncode, 0, r.stderr)
        main = (self.vault / "_board.md").read_text()
        other = (self.vault / "_board-other.md").read_text()
        self.assertIn("## Open asks (3)", main)                     # P-001, P-002, P-003; not the answered one
        self.assertIn("**(past: default applies)**", main)        # P-003
        self.assertRegex(main, r"\| hermes \| lane-a › Task A \| \*\*Waiting on Noah\*\* \| ask P-001")
        self.assertRegex(main, r"\| hermes \| lane-a › PM \| \*\*Waiting on Noah\*\* · Handoff due \| ask P-003")
        self.assertRegex(main, r"\| hermes \| lane-a › 68h fix \| \*\*Blocked\*\* \| 68h\.BLOCKED")
        self.assertRegex(main, r"\| mac \| personal › site \| Working \|")
        self.assertIn("claude-opus-5-5 · high · 74%", main)
        self.assertIn("## Todoist inbox (Noah)", main)
        self.assertIn("- Call the bank · due 2026-12-08 · `noah`", main)
        self.assertNotIn("acct", main)
        # Status-only board: labels, program, status. Nothing from the screen or titles.
        self.assertRegex(other, r"\| other \| acct › PM \| pi \| Working \|")
        self.assertRegex(other, r"\| other \| acct › notes \| pi \| Idle \|")
        for leak in ("secret", "claude-opus", "%"):
            self.assertNotIn(leak, other.replace("Rex status only", ""))
        calls = self.calls()
        fw_calls = [c for c in calls if c["bin"] == "rex" and c.get("server") == "fw-label"]
        self.assertTrue(fw_calls)
        for c in fw_calls:
            self.assertNotIn("block.method", c["args"], "status-only host was asked for block content")
        # Todoist: read-only commands only.
        self.assertEqual({c["args"][0] for c in calls if c["bin"] == "todoist"}, {"projects", "list"})
        self.assertIn("wrote=[main,other]", (self.state / "board.log").read_text())

    def test_second_run_writes_nothing(self):
        self.assertEqual(self.run_board().returncode, 0)
        p = self.vault / "_board.md"
        before = (p.stat().st_mtime_ns, p.read_text())
        os.utime(p, ns=(1, 1))
        self.assertEqual(self.run_board().returncode, 0)
        self.assertEqual(p.stat().st_mtime_ns, 1, "unchanged board was rewritten")
        self.assertIn("unchanged=[main,other]", [l for l in (self.state / "board.log").read_text().splitlines() if " run " in l][-1])
        # A real change is written.
        self.scenario["rexboard_rows"][0]["state"] = "error"
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        self.assertNotEqual(p.stat().st_mtime_ns, 1)
        self.assertRegex(p.read_text(), r"lane-a › Task A \| \*\*Blocked\*\*")
        self.assertNotEqual(before[1], p.read_text())

    def test_offline_hosts(self):
        self.scenario["servers"]["https://mac.example"]["offline"] = True
        self.scenario["servers"]["fw-label"]["offline"] = True
        self.write_scenario()
        r = self.run_board()
        self.assertEqual(r.returncode, 0, r.stderr)
        main = (self.vault / "_board.md").read_text()
        self.assertRegex(main, r"\| mac \| — \| offline \| dial tcp: connection refused")
        self.assertIn("lane-a › Task A", main)                  # hermes still listed
        self.assertRegex((self.vault / "_board-other.md").read_text(), r"\| other \| — \| — \| offline \|")
        # rexboard was asked only for the live host, so it never tried the dead one.
        rb = [c for c in self.calls() if c["bin"] == "rexboard"]
        self.assertEqual([c["args"][-2:] for c in rb], [["--host", "local"]])

    def test_local_rex_down_never_runs_rexboard_for_it(self):
        self.scenario["servers"]["local"]["offline"] = True
        self.write_scenario()
        self.assertEqual(self.run_board().returncode, 0)
        rb = [c for c in self.calls() if c["bin"] == "rexboard"]
        self.assertTrue(all("local" not in c["args"] and "--host" in c["args"] for c in rb), rb)
        self.assertRegex((self.vault / "_board.md").read_text(), r"\| hermes \| — \| offline \|")

    def test_bad_config(self):
        self.config.write_text("{")
        r = self.run_board()
        self.assertEqual(r.returncode, 1)
        self.assertIn("not valid JSON", r.stderr)


if __name__ == "__main__":
    unittest.main()
