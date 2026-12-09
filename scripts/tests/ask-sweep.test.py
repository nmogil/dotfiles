#!/usr/bin/env python3
"""ask-sweep: parsing units, plus full runs against a fake slack CLI, todoist,
gh, rex and pm-inbox, with fixture Pi session logs. No network or model."""
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import tracemalloc
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ask-sweep.py"
loader = importlib.machinery.SourceFileLoader("ask_sweep", str(SCRIPT))
spec = importlib.util.spec_from_loader("ask_sweep", loader)
sw = importlib.util.module_from_spec(spec)
sys.modules["ask_sweep"] = sw
loader.exec_module(sw)

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
NOAH = "U0NOAH0001"


def iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# Draft-creation results as real logs have them: a codemode tool result whose
# details record the Slack draft-tool calls (args as a JSON string).
def creation_line(at, results, calls, tool="codemode"):
    return json.dumps({"type": "message", "timestamp": iso(at), "message": {
        "role": "toolResult", "toolName": tool, "content": [{"type": "text", "text": json.dumps(results)}],
        "details": {"calls": [{"name": "mcp__x__slack_send_message_draft",
                               "args": json.dumps({"channel_id": c, "thread_ts": th, "message": "hi"} if th
                                                  else {"channel_id": c, "message": "hi"})} for c, th in calls]}}})


def log_info_after(at, draft, chan, name, tool="codemode", thread=None):
    inner = json.dumps({"channel_link": f"https://x.slack.com/archives/{chan}", "draft_id": draft,
                        "channel_info": {"channel_id": chan, "name": name, "is_dm": True},
                        "result": "Draft created. The user can review, edit, and send it."})
    return creation_line(at, {"x": inner}, [(chan, thread)], tool)


def log_link_before(at, draft, chan, thread=None):
    inner = json.dumps({"channel_link": f"https://x.slack.com/archives/{chan}", "widget_id": "w", "draft_id": draft})
    return creation_line(at, {"x": inner}, [(chan, thread)])


_ids = iter(range(1, 10_000))


def call_with_result(at, name, arguments, ok=True, done=None):
    """An assistant tool call and its result (finished at `done`, default `at`), as two log lines."""
    cid = f"toolu_{next(_ids)}"
    call = json.dumps({"type": "message", "timestamp": iso(at), "message": {"role": "assistant", "content": [
        {"type": "toolCall", "id": cid, "name": name, "arguments": arguments}]}})
    result = json.dumps({"type": "message", "timestamp": iso(done or at), "message": {
        "role": "toolResult", "toolCallId": cid, "toolName": name, "isError": not ok, "content": [{"type": "text", "text": "ok"}]}})
    return call + "\n" + result


def log_row(at, row, folder, ok=True):
    """The lane PM writing a row into its _asks.md (an edit that adds it)."""
    return call_with_result(at, "edit", {"path": f"{folder}/_asks.md", "oldText": "## Open\n", "newText": "## Open\n" + row}, ok)


class UnitTests(unittest.TestCase):
    def test_prefilter_finds_literal_across_chunks_without_buffering_large_logs(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = [Path(folder) / f"{i}.jsonl" for i in range(2)]
            prefix = b'{"text":"'
            with logs[0].open("wb") as fh:
                fh.write(prefix)
                fh.write(b"x" * (1024 * 1024 - len(prefix) - 2))
                fh.write(b'Dr0BOUNDARY"}\n')
                fh.write(b'{"text":"' + b"x" * 1000 + b'"}\n')
            filler = b'{"text":"' + b"x" * 1000 + b'"}\n'
            with logs[1].open("wb") as fh:
                for _ in range(16_384):
                    fh.write(filler)

            tracemalloc.start()
            try:
                hits = sw.files_containing([str(p) for p in logs], {"Dr0BOUNDARY"})
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertEqual(hits, [str(logs[0])])
            self.assertLess(peak, 8 * 1024 * 1024, f"prefilter peaked at {peak / 2**20:.1f} MiB")

    def test_dm_lookup_tallies_names_without_buffering_matching_records(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = sw.SessionLogs(config_obj(sessions_dir=Path(folder)), {})
            first = log_info_after(NOW, "Dr0AAAAAAAAA", "D0DAN00001", "Old Name")
            repeated = log_info_after(NOW, "Dr0AAAAAAAAA", "D0DAN00001", "Dan Example")
            padded = repeated[:-1] + ', "padding": "' + "x" * (64 * 1024) + '"}\n'
            with (Path(folder) / "pi.jsonl").open("w") as fh:
                fh.write(first + "\n")
                for _ in range(256):
                    fh.write(padded)

            tracemalloc.start()
            try:
                dms = logs.known_dms()
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertEqual(dms, {"D0DAN00001": "Dan Example"})
            self.assertLess(peak, 8 * 1024 * 1024, f"DM lookup peaked at {peak / 2**20:.1f} MiB")

    def test_oversized_session_record_is_not_evidence_but_next_record_is(self):
        with tempfile.TemporaryDirectory() as folder:
            logs = sw.SessionLogs(config_obj(sessions_dir=Path(folder)), {})
            oversized, normal = "Dr0AAAAAAAAA", "Dr0BBBBBBBBB"
            large_record = log_info_after(NOW, oversized, "D0DAN00001", "Dan Example")
            next_record = log_info_after(NOW, normal, "D0KIMX0001", "Kim Example")
            with (Path(folder) / "pi.jsonl").open("w") as fh:
                fh.write(large_record[:-1] + ', "padding": "')
                for _ in range(9):
                    fh.write("x" * 1024 * 1024)
                fh.write('"}\n' + next_record)

            logs.prime({}, {oversized, normal})
            self.assertIsNone(logs.draft(oversized))
            self.assertEqual(logs.draft(normal)["channel"], "D0KIMX0001")
            self.assertEqual(logs.known_dms(), {"D0KIMX0001": "Kim Example"})

    def test_draft_destination_shapes(self):
        a = sw.draft_destination(log_info_after(NOW, "Dr0AAAAAAAAA", "D0DAN00001", "Dan Example"), "Dr0AAAAAAAAA")
        self.assertEqual((a["channel"], a["name"]), ("D0DAN00001", "Dan Example"))
        b = sw.draft_destination(log_link_before(NOW, "Dr0BBBBBBBBB", "D0KIMX0001"), "Dr0BBBBBBBBB")
        self.assertEqual((b["channel"], b["name"]), ("D0KIMX0001", None))
        # Two drafts made by one call: each keeps its own conversation.
        two = creation_line(NOW, {"dan": json.dumps({"draft_id": "Dr0AAAAAAAAA", "channel_info": {"channel_id": "D0DAN00001", "name": "Dan"}}),
                                  "brian": json.dumps({"draft_id": "Dr0CCCCCCCCC", "channel_info": {"channel_id": "D0BRI00001", "name": "Brian"}})},
                            [("D0DAN00001", None), ("D0BRI00001", None)])
        self.assertEqual(sw.draft_destination(two, "Dr0CCCCCCCCC")["name"], "Brian")
        self.assertEqual(sw.draft_destination(two, "Dr0AAAAAAAAA")["name"], "Dan")
        # A line that merely mentions the id (a grep, a note) isn't a creation result.
        self.assertIsNone(sw.draft_destination('rg -F "Dr0AAAAAAAAA" ~/.pi', "Dr0AAAAAAAAA"))
        self.assertTrue(sw.is_draft_creation(log_info_after(NOW, "Dr0AAAAAAAAA", "D0DAN00001", "Dan")))
        # The same text in a bash result (someone grepping the logs) doesn't count.
        self.assertFalse(sw.is_draft_creation(log_info_after(NOW, "Dr0AAAAAAAAA", "D0DAN00001", "Dan", tool="bash")))
        # A search tool quoting a creation result (no draft-tool call recorded) doesn't count.
        quote = json.dumps({"type": "message", "timestamp": iso(NOW), "message": {"role": "toolResult", "toolName": "codemode",
                            "content": [{"type": "text", "text": json.dumps({"draft_id": "Dr0AAAAAAAAA", "channel_info": {
                                "channel_id": "D0DAN00001"}, "note": "slack_send_message_draft"})}]}})
        self.assertIsNone(sw.draft_destination(quote, "Dr0AAAAAAAAA"))
        # Two drafts to one DM in different threads: can't be told apart, so ambiguous (flag only).
        amb = creation_line(NOW, {"a": json.dumps({"draft_id": "Dr0EEEEEEEEE", "channel_info": {"channel_id": "D0ONE00001", "name": "One"}}),
                                  "b": json.dumps({"draft_id": "Dr0FFFFFFFFF", "channel_info": {"channel_id": "D0ONE00001", "name": "One"}})},
                            [("D0ONE00001", "1700000000.000001"), ("D0ONE00001", "1700000000.000002")])
        self.assertTrue(sw.draft_destination(amb, "Dr0EEEEEEEEE")["ambiguous"])

    def test_writes_lane_asks_is_exact(self):
        self.assertTrue(sw.writes_lane_asks("path:/v/team/_asks.md", "/v/team"))
        self.assertTrue(sw.writes_lane_asks("path:../../v/team/_asks.md", "/v/team", cwd="/x/y"))
        self.assertFalse(sw.writes_lane_asks("path:../../v/team/_asks.md", "/v/team"))          # no cwd: unknown
        self.assertFalse(sw.writes_lane_asks("path:team/_asks.md", "/srv/live/team", cwd="/elsewhere"))
        self.assertFalse(sw.writes_lane_asks("path:/v/example-team/_asks.md", "/v/team"))
        self.assertFalse(sw.writes_lane_asks("path:/v/team/review.md", "/v/team"))
        # Bash isn't parsed for write targets at all.
        self.assertFalse(sw.writes_lane_asks("bash:cd /v/team && sed -i s/x/y/ _asks.md", "/v/team"))

    def test_pr_refs(self):
        cfg = config_obj(repos={"partnerrepo": "partner/partnerrepo"})
        refs = sw.pr_refs(cfg, "Partner merges partnerrepo #58/#59 and Widgets #5361; ignore Foo #1", {"widgets"})
        self.assertEqual(refs, [("partner/partnerrepo", 58), ("partner/partnerrepo", 59), ("Org/widgets", 5361)])

    def test_dm_name_regex(self):
        for text, want in [("send Robin draft `Dr0X`", "robin"), ("Slack draft in your DM with Kim", "kim"),
                           ("in the Val DM", "val"), ("no name here", None)]:
            m = sw.DM_NAME_RE.search(text)
            self.assertEqual(next(g for g in m.groups() if g).lower() if m else None, want, text)

    def test_decide(self):
        info = sw.Evidence("info", "x", "y")
        stale = sw.Evidence(sw.STALE, "github", "merged")
        self.assertEqual(sw.decide(2, 2, 0, 0, []), sw.DONE)
        self.assertEqual(sw.decide(1, 2, 0, 0, []), sw.STALE)
        self.assertEqual(sw.decide(0, 0, 1, 1, []), sw.DONE)
        self.assertEqual(sw.decide(0, 1, 1, 1, []), sw.STALE)      # task done but its draft unsent: not done
        self.assertEqual(sw.decide(0, 1, 0, 0, [stale]), sw.STALE)
        self.assertIsNone(sw.decide(0, 1, 0, 1, [info]))


def config_obj(repos=None, sessions_dir=Path("/nonexistent")):
    return sw.Config(lanes=(), board_config=None, sessions_dir=sessions_dir, sessions_days=30, slack_cli="s",
                     noah_slack_user=NOAH, gh_bin="gh", github_org="Org", github_repos=repos or {},
                     noah_github_login="noah", todoist_bin="t", tab_idle_hours=48,
                     timezone=sw.ZoneInfo("America/New_York"), timeout_s=5)


FAKE_SLACK = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"bin": "slack", "args": args}) + "\n")
assert args[0] == "api"
method = args[1]
assert method in ("conversations.history", "conversations.replies", "users.info", "users.list"), method
kv = dict(a.split("=", 1) for a in args[2:])
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
if method == "users.info":
    print(json.dumps({"ok": True, "user": {"real_name": sc["names"].get(kv["user"], kv["user"])}})); sys.exit()
msgs = sc["slack"].get(kv["channel"], [])
if method == "conversations.replies":
    msgs = [m for m in msgs if m.get("thread") == kv["ts"]]
msgs = [m for m in msgs if float(m["ts"]) > float(kv.get("oldest", 0))]
print(json.dumps({"ok": True, "messages": msgs}))
'''

FAKE_TODOIST = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"bin": "todoist", "args": args}) + "\n")
assert args[0] == "get", args
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
if args[1] not in sc["todoist"]:
    print("Todoist API error 500", file=sys.stderr); sys.exit(1)
print(json.dumps(sc["todoist"][args[1]]))
'''

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"bin": "gh", "args": args}) + "\n")
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
if args[:2] == ["repo", "list"]:
    print(json.dumps([{"name": n} for n in sc["repos"]])); sys.exit()
assert args[:2] == ["pr", "view"], args
repo = args[args.index("--repo") + 1]
print(json.dumps(sc["prs"][f"{repo}#{args[2]}"]))
'''

FAKE_REX = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"bin": "rex", "args": args}) + "\n")
assert "--autostart=false" in args
sc = json.load(open(os.environ["FAKE_SCENARIO"]))
if "inspect" in args:
    print("{}"); sys.exit()
i = args.index("api"); method = args[i + 2]
params = json.loads(args[i + 3]) if len(args) > i + 3 else {}
tabs = sc["tabs"]
if method == "server.version": print("{}")
elif method == "session.list":
    print(json.dumps({"sessions": [{"session_id": s, "label": s} for s in sorted({t[0] for t in tabs})]}))
elif method == "session.view":
    if params["session_id"] == sc.get("fail_view"):
        print("boom", file=sys.stderr); sys.exit(1)
    ws = [{"window_id": f"w{n}", "label": t[1], "layers": [{"blocks": [{"block_id": f"b{n}", "host_id": "h"}]}]}
          for n, t in enumerate(tabs) if t[0] == params["session_id"]]
    print(json.dumps({"windows": ws}))
elif method == "block.method":
    assert params["method"] in ("program_status", "process"), params   # never screens
    n = int(params["block_id"][1:])
    print(json.dumps({"records": [{"state": "done", "app": "pi", "updated_at": tabs[n][2]}] if tabs[n][2] else []}))
'''

FAKE_PM_INBOX = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_INBOX"
'''


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = Path(self.tmp.name).resolve()
        b = d / "bin"
        b.mkdir()
        for name, src in (("slack", FAKE_SLACK), ("todoist", FAKE_TODOIST), ("gh", FAKE_GH), ("rex", FAKE_REX),
                          ("pm-inbox", FAKE_PM_INBOX)):
            (b / name).write_text(src)
            (b / name).chmod(0o755)
        filed = NOW - dt.timedelta(hours=6)
        drafted = NOW - dt.timedelta(hours=7)
        sent = NOW - dt.timedelta(hours=2)
        self.asks = d / "vault" / "lane-a" / "_asks.md"
        self.asks.parent.mkdir(parents=True)
        self.asks_text = (
            "## Open\n\n| id | ask | from | default if no answer | deadline | status |\n|---|---|---|---|---|---|\n"
            "| P-1 | Send your drafts: Dan `Dr0AAAAAAAAA` and Brian `Dr0CCCCCCCCC` | lane-a › PM | wait | none | open |\n"
            "| P-2 | Keep the comment on Widgets #10 or delete it? | lane-a › PM | keep | none | open |\n"
            "| P-3 | Rotate the key | lane-a › PM | stays | none | open (Todoist 6aaaaaaaaaaaaaaa) |\n"
            "| P-4 | Send the Kim draft `Dr0BBBBBBBBB` (thread 1700000000.000100) | lane-a › Gone tab | x | none | open |\n"
            "| P-5 | Nothing to check here | lane-a › PM | x | none | open |\n"
            "| P-6 | Already answered | lane-a › PM | x | none | answered Dec 7: yes |\n")
        self.asks.write_text(self.asks_text)
        logs = d / "sessions" / "s1"
        logs.mkdir(parents=True)
        folder = str(self.asks.parent)
        (logs / "a.jsonl").write_text("\n".join([
            *[log_row(filed, row, folder) for row in self.asks_text.splitlines() if row.startswith("| P-")],
            log_info_after(drafted, "Dr0AAAAAAAAA", "D0DAN00001", "Dan Example"),
            log_info_after(drafted, "Dr0CCCCCCCCC", "D0BRI00001", "Brian Example"),
            log_link_before(drafted, "Dr0BBBBBBBBB", "D0KIMX0001", thread="1700000000.000100"),
        ]) + "\n")
        self.scenario = {
            "names": {"U0KIMX0001": "Kim Example"},
            "slack": {
                "D0DAN00001": [{"user": NOAH, "ts": f"{sent.timestamp():.6f}", "text": "Dan, please re-review"}],
                "D0BRI00001": [{"user": NOAH, "ts": f"{sent.timestamp():.6f}", "text": "Brian, the transfer line"}],
                "D0KIMX0001": [{"user": "U0KIMX0001", "ts": f"{sent.timestamp():.6f}", "text": "hi", "thread": "1700000000.000100"}],
            },
            "todoist": {"6aaaaaaaaaaaaaaa": {"checked": True, "completed_at": iso(sent)}},
            "repos": ["widgets"],
            "prs": {"Org/widgets#10": {"state": "OPEN", "mergedAt": None, "closedAt": None, "reviews": [
                {"author": {"login": "noah"}, "state": "COMMENTED", "submittedAt": iso(sent)},
                {"author": {"login": "dan"}, "state": "COMMENTED", "submittedAt": iso(sent)}]}},
            "tabs": [["lane-a", "PM", iso(NOW)]],
        }
        (d / "scenario.json").write_text(json.dumps(self.scenario))
        (d / "board.json").write_text(json.dumps({
            "rex_bin": str(b / "rex"), "timeout_s": 5, "retry_sleep_s": 0,
            "boards": {"main": {"path": str(d / "board.md")}},
            "hosts": [{"name": "hermes", "server": "local", "board": "main"}]}))
        self.config = d / "config.json"
        self.config.write_text(json.dumps({
            "lanes": [{"name": "lane-a", "asks": str(self.asks), "pm_inbox": str(b / "pm-inbox")},
                      {"name": "lane-b", "asks": str(d / "vault" / "lane-b" / "_asks.md"), "pm_inbox": None}],
            "board_config": str(d / "board.json"), "sessions_dir": str(d / "sessions"),
            "slack": {"cli": str(b / "slack"), "noah_user": NOAH},
            "github": {"bin": str(b / "gh"), "org": "Org", "noah_login": "noah"},
            "todoist_bin": str(b / "todoist"), "timeout_s": 5}))
        self.log = d / "calls.jsonl"
        self.inbox = d / "inbox.txt"

    def tearDown(self):
        self.tmp.cleanup()

    def run_sweep(self, *extra):
        env = dict(os.environ, FAKE_SCENARIO=str(self.d / "scenario.json"), FAKE_LOG=str(self.log),
                   FAKE_INBOX=str(self.inbox))
        return subprocess.run([sys.executable, str(SCRIPT), "--config", str(self.config),
                               "--state-dir", str(self.d / "state"), *extra],
                              capture_output=True, text=True, env=env, timeout=120)

    def calls(self, binary):
        return [json.loads(l)["args"] for l in self.log.read_text().splitlines() if json.loads(l)["bin"] == binary]

    def test_dry_run_report(self):
        r = self.run_sweep("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        self.assertIn("## lane-a: 5 checked, 2 look done, 2 may be stale", out)
        self.assertRegex(out, r"\| P-1 \| open \| done \|.*Noah posted in Dan Example.*Noah posted in Brian Example")
        self.assertRegex(out, r"\| P-2 \| open \| stale \|.*widgets #10: dan reviewed \(commented\)")
        self.assertNotIn("noah reviewed", out)                          # Noah's own review doesn't count
        self.assertRegex(out, r"\| P-3 \| .* \| done \|.*task 6aaaaaaaaaaaaaaa completed")
        self.assertRegex(out, r"\| P-4 \| open \| stale \|.*nothing from Noah in Kim Example.*no tab named hermes:lane-a › Gone tab")
        self.assertRegex(out, r"\| P-5 \| open \| — \|")
        self.assertNotIn("P-6", out)                                    # answered rows aren't checked
        self.assertIn("lane-b: 0 checked", out)
        self.assertIn("- lane-a → pm-inbox: P-1 looks done", out)
        self.assertFalse(self.inbox.exists(), "dry-run posted to pm-inbox")
        self.assertFalse((self.d / "state").exists(), "dry-run kept state")

    def test_works_without_ripgrep(self):
        """CI runners have no rg: the log scan must not depend on it (it once silently found nothing)."""
        (self.d / "bin" / "rg").write_text("#!/usr/bin/env bash\necho rg-called >> \"$FAKE_LOG.rg\"\nexit 127\n")
        (self.d / "bin" / "rg").chmod(0o755)
        env = dict(os.environ, FAKE_SCENARIO=str(self.d / "scenario.json"), FAKE_LOG=str(self.log),
                   FAKE_INBOX=str(self.inbox), PATH=f"{self.d / 'bin'}:{os.environ.get('PATH', '')}")
        r = subprocess.run([sys.executable, str(SCRIPT), "--config", str(self.config), "--state-dir",
                            str(self.d / "state"), "--dry-run"], capture_output=True, text=True, env=env, timeout=120)
        self.assertIn("## lane-a: 5 checked, 2 look done, 2 may be stale", r.stdout)
        self.assertFalse(Path(str(self.log) + ".rg").exists(), "ask-sweep called rg")

    def test_real_run_posts_once_and_never_edits_asks(self):
        self.assertEqual(self.run_sweep().returncode, 0)
        posts = self.inbox.read_text().splitlines()
        self.assertEqual(len(posts), 4)                                 # P-1, P-2, P-3, P-4
        self.assertTrue(all(p.startswith("ask-sweep P-") for p in posts))
        self.assertEqual(self.asks.read_text(), self.asks_text)
        # Same evidence next run: nothing new is posted.
        self.assertEqual(self.run_sweep().returncode, 0)
        self.assertEqual(len(self.inbox.read_text().splitlines()), 4)
        # Read-only calls only.
        self.assertTrue(all(a[1] in ("conversations.history", "conversations.replies", "users.info", "users.list")
                            for a in self.calls("slack")))
        self.assertEqual({a[0] for a in self.calls("todoist")}, {"get"})
        self.assertTrue(all(a[:2] in (["pr", "view"], ["repo", "list"]) for a in self.calls("gh")))
        self.assertIn("sweep lane-a=5 lane-b=0 done=2 stale=2 posted=4", (self.d / "state" / "sweep.log").read_text())

    def test_threaded_draft_needs_a_reply_in_its_thread(self):
        # Noah posts top-level in Kim's DM: not the threaded draft.
        self.scenario["slack"]["D0KIMX0001"].append({"user": NOAH, "ts": f"{(NOW - dt.timedelta(hours=1)).timestamp():.6f}",
                                                     "text": "unrelated"})
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        self.assertNotRegex(self.run_sweep("--dry-run").stdout, r"P-4 .*Noah posted")
        self.scenario["slack"]["D0KIMX0001"].append({"user": NOAH, "ts": f"{(NOW - dt.timedelta(minutes=30)).timestamp():.6f}",
                                                     "text": "the correction", "thread": "1700000000.000100"})
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        self.assertRegex(self.run_sweep("--dry-run").stdout, r"\| P-4 \| open \| done \|.*Noah posted in Kim Example \(thread\)")

    def test_partial_signals_are_not_done(self):
        rows = self.asks_text.replace("| P-3 | Rotate the key | lane-a › PM | stays | none | open (Todoist 6aaaaaaaaaaaaaaa) |",
                                      "| P-3 | Rotate the key, then send `Dr0DDDDDDDDD` | lane-a › PM | stays | none | open (Todoist 6aaaaaaaaaaaaaaa) |")
        self.asks.write_text(rows)
        with open(self.d / "sessions" / "s1" / "a.jsonl", "a") as f:
            f.write(log_info_after(NOW - dt.timedelta(hours=7), "Dr0DDDDDDDDD", "D0ZED00001", "Zed Example") + "\n")
        self.assertRegex(self.run_sweep("--dry-run").stdout, r"\| P-3 \| .* \| stale \|")

    def test_pr_signals_need_a_filing_time_and_ignore_noah_any_case(self):
        self.scenario["prs"]["Org/widgets#10"]["reviews"] = [{"author": {"login": "NOAH"}, "state": "COMMENTED",
                                                             "submittedAt": iso(NOW)}]
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        self.assertRegex(self.run_sweep("--dry-run").stdout, r"\| P-2 \| open \| — \|")
        # No filing time in the logs: the sweep's own first sighting (now) stands in,
        # so a review from before it never counts.
        self.scenario["prs"]["Org/widgets#10"]["reviews"] = [{"author": {"login": "dan"}, "state": "COMMENTED",
                                                             "submittedAt": iso(NOW - dt.timedelta(minutes=5))}]
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        (self.d / "sessions" / "s1" / "a.jsonl").write_text("")
        self.assertRegex(self.run_sweep("--dry-run").stdout, r"\| P-2 \| open \| — \|")

    def test_partly_read_rex_gives_no_tab_signals(self):
        self.scenario["tabs"].append(["broken", "x", iso(NOW)])
        self.scenario["fail_view"] = "broken"
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        out = self.run_sweep("--dry-run").stdout
        self.assertNotIn("no tab named", out)
        self.assertIn("only partly read", out)

    def test_report_goes_only_to_its_own_folder(self):
        self.assertEqual(self.run_sweep("--dry-run", "--report", str(self.asks)).returncode, 2)   # no such option
        self.assertEqual(self.asks.read_text(), self.asks_text)
        self.assertEqual(self.run_sweep().returncode, 0)
        self.assertTrue((self.d / "state" / "report.md").read_text().startswith("# Ask sweep"))

    def test_pm_inbox_runs_rex_without_autostart(self):
        (self.d / "bin" / "pm-inbox").write_text("#!/usr/bin/env bash\nrex session inspect admin --json >/dev/null 2>&1; "
                                                  "printf '%s\\n' \"$*\" >> \"$FAKE_INBOX\"\n")
        self.assertEqual(self.run_sweep().returncode, 0)
        inspects = [a for a in self.calls("rex") if a[-4:-2] == ["session", "inspect"] or "inspect" in a]
        self.assertTrue(inspects)
        self.assertTrue(all("--autostart=false" in a for a in inspects))

    def test_each_post_is_saved_before_the_next(self):
        # pm-inbox succeeds once, then fails: the first post must already be on record.
        (self.d / "bin" / "pm-inbox").write_text(
            "#!/usr/bin/env bash\nif [ -e \"$FAKE_INBOX\" ]; then exit 1; fi\nprintf '%s\\n' \"$*\" >> \"$FAKE_INBOX\"\n")
        self.assertEqual(self.run_sweep().returncode, 1)
        posted = json.loads((self.d / "state" / "state.json").read_text())["posted"]
        self.assertEqual(len(posted), 1)
        (self.d / "bin" / "pm-inbox").write_text(FAKE_PM_INBOX)
        self.assertEqual(self.run_sweep().returncode, 0)
        self.assertEqual(len(self.inbox.read_text().splitlines()), 4)   # 1 + the 3 not yet sent; no repeat

    def test_unread_machine_and_unknown_status_give_no_tab_signals(self):
        rows = self.asks_text.replace("| lane-a › Gone tab |", "| mac:lane-a › Gone tab |")
        self.asks.write_text(rows)
        self.assertNotIn("no tab named", self.run_sweep("--dry-run").stdout)   # mac isn't read
        self.scenario["tabs"] = [["lane-a", "PM", None]]                       # no status time: not idle evidence
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        self.assertNotIn("idle since", self.run_sweep("--dry-run").stdout)

    def test_failed_post_exits_nonzero_and_is_retried(self):
        (self.d / "bin" / "pm-inbox").write_text("#!/usr/bin/env bash\nexit 1\n")
        self.assertEqual(self.run_sweep().returncode, 1)
        self.assertIn("posted=0", (self.d / "state" / "sweep.log").read_text())
        (self.d / "bin" / "pm-inbox").write_text(FAKE_PM_INBOX)
        self.assertEqual(self.run_sweep().returncode, 0)
        self.assertEqual(len(self.inbox.read_text().splitlines()), 4)

    def test_source_failure_and_recovery_dont_repost(self):
        self.assertEqual(self.run_sweep().returncode, 0)
        n = len(self.inbox.read_text().splitlines())
        self.scenario["todoist"] = {}                       # todoist breaks: P-3 evidence disappears
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        self.run_sweep()
        self.scenario["todoist"] = {"6aaaaaaaaaaaaaaa": {"checked": True, "completed_at": iso(NOW)}}
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        self.run_sweep()
        self.assertEqual(len(self.inbox.read_text().splitlines()), n)

    def test_no_post_when_local_rex_is_down(self):
        cfg = json.loads((self.d / "board.json").read_text())
        cfg["rex_bin"] = "/nonexistent/rex"
        (self.d / "board.json").write_text(json.dumps(cfg))
        self.assertEqual(self.run_sweep().returncode, 1)
        self.assertFalse(self.inbox.exists())
        self.assertIn("local Rex isn't running", (self.d / "state" / "sweep.log").read_text())

    def test_filing_from_a_read_but_never_from_bash(self):
        folder = str(self.asks.parent)
        row = "| P-5 | Nothing to check here | lane-a › PM | x | none | open |"
        with open(self.d / "sessions" / "s1" / "a.jsonl", "a") as f:
            # A bash write 20h ago: ignored (its target can't be told reliably).
            f.write(call_with_result(NOW - dt.timedelta(hours=20), "bash", {
                "command": f"cd {folder} && python3 - <<EOF\np='_asks.md'\nopen(p, 'a').write('{row}')\nEOF"}) + "\n")
            # A read of the exact file 9h ago that shows the row: filed by then.
            cid = "toolu_read_1"
            f.write(json.dumps({"type": "message", "timestamp": iso(NOW - dt.timedelta(hours=9)), "message": {
                "role": "assistant", "content": [{"type": "toolCall", "id": cid, "name": "read",
                                                  "arguments": {"path": f"{folder}/_asks.md"}}]}}) + "\n")
            f.write(json.dumps({"type": "message", "timestamp": iso(NOW - dt.timedelta(hours=9)), "message": {
                "role": "toolResult", "toolCallId": cid, "toolName": "read", "isError": False,
                "content": [{"type": "text", "text": "## Open\n" + row + "\n"}]}}) + "\n")
        out = self.run_sweep("--dry-run").stdout
        filed = sw.fmt_et(NOW - dt.timedelta(hours=9), sw.ZoneInfo("America/New_York"))
        self.assertRegex(out, r"\| P-5 \| open \| — \| " + re.escape(filed) + r" \|")

    def test_filing_uses_completion_time_and_the_earliest_source(self):
        folder = str(self.asks.parent)
        row = "| P-5 | Nothing to check here | lane-a › PM | x | none | open |"
        asked, finished = NOW - dt.timedelta(hours=12), NOW - dt.timedelta(hours=11)
        with open(self.d / "sessions" / "s1" / "a.jsonl", "a") as f:
            f.write(call_with_result(asked, "edit", {"path": f"{folder}/_asks.md", "oldText": "## Open\n",
                                                     "newText": "## Open\n" + row}, done=finished) + "\n")
        tz = sw.ZoneInfo("America/New_York")
        out = self.run_sweep("--dry-run").stdout
        self.assertRegex(out, r"\| P-5 \| open \| — \| " + re.escape(sw.fmt_et(finished, tz)) + r" \|")
        # An earlier first sighting by the sweep itself wins over a later log entry.
        state = self.d / "state"
        state.mkdir()
        seen = NOW - dt.timedelta(hours=30)
        (state / "state.json").write_text(json.dumps({"first_seen": {"lane-a/P-5": seen.isoformat()}}))
        out = self.run_sweep("--dry-run").stdout
        self.assertRegex(out, r"\| P-5 \| open \| — \| " + re.escape(sw.fmt_et(seen, tz)) + r" \|")

    def test_a_search_is_not_a_filing(self):
        folder = str(self.asks.parent)
        early = NOW - dt.timedelta(hours=20)
        row = "| P-2 | Keep the comment on Widgets #10 or delete it? | lane-a › PM | keep | none | open |"
        grep = "\n".join([
            call_with_result(early, "bash", {"command": f"grep '{row}' {folder}/_asks.md"}),
            call_with_result(early, "bash", {"command": f"grep '{row}' {folder}/_asks.md | tee /tmp/x.md"}),
            # An edit that removes the row, and a failed write, don't file it either.
            call_with_result(early, "edit", {"path": f"{folder}/_asks.md", "oldText": row, "newText": ""}),
            log_row(early, row, folder, ok=False),
            # A successful write to another file that quotes the asks path and the row.
            call_with_result(early, "write", {"path": f"{folder}/review.md", "content": f"See {folder}/_asks.md:\n{row}\n"}),
            call_with_result(early, "bash", {"command": f"p='{folder}/review.md'; s='{row} from {folder}/_asks.md'; open(p, 'w').write(s)"}),
        ])
        with open(self.d / "sessions" / "s1" / "a.jsonl", "a") as f:
            f.write(grep + "\n")
        out = self.run_sweep("--dry-run").stdout
        self.assertNotIn(sw.fmt_et(early, sw.ZoneInfo("America/New_York")), out)

    def test_one_reply_confirms_one_draft(self):
        # Two drafts made in the same thread of one DM; Noah replies once.
        rows = self.asks_text.replace("| P-5 | Nothing to check here |",
                                      "| P-5 | Send `Dr0GGGGGGGGG` and `Dr0HHHHHHHHH` |")
        self.asks.write_text(rows)
        made = NOW - dt.timedelta(hours=7)
        both = creation_line(made, {"g": json.dumps({"draft_id": "Dr0GGGGGGGGG", "channel_info": {"channel_id": "D0TWO00001", "name": "Two"}}),
                                    "h": json.dumps({"draft_id": "Dr0HHHHHHHHH", "channel_info": {"channel_id": "D0TWO00001", "name": "Two"}})},
                             [("D0TWO00001", "1700000000.000200"), ("D0TWO00001", "1700000000.000200")])
        with open(self.d / "sessions" / "s1" / "a.jsonl", "a") as f:
            f.write(both + "\n")
        self.scenario["slack"]["D0TWO00001"] = [{"user": NOAH, "ts": f"{(NOW - dt.timedelta(hours=1)).timestamp():.6f}",
                                                "text": "one reply", "thread": "1700000000.000200"}]
        (self.d / "scenario.json").write_text(json.dumps(self.scenario))
        out = self.run_sweep("--dry-run").stdout
        self.assertRegex(out, r"\| P-5 \| open \| stale \|")
        self.assertEqual(out.split("| P-5 |")[1].split("\n")[0].count("Noah posted"), 1)

    def test_failed_draft_call_is_ignored(self):
        line = json.loads(log_info_after(NOW, "Dr0AAAAAAAAA", "D0DAN00001", "Dan"))
        line["message"]["isError"] = True
        self.assertIsNone(sw.draft_destination(json.dumps(line), "Dr0AAAAAAAAA"))
        nested = json.loads(log_info_after(NOW, "Dr0AAAAAAAAA", "D0DAN00001", "Dan"))
        nested["message"]["details"]["calls"][0].update(status="error", error="channel_not_found")
        self.assertIsNone(sw.draft_destination(json.dumps(nested), "Dr0AAAAAAAAA"))

    def test_a_reply_stays_with_its_draft_across_runs(self):
        made = NOW - dt.timedelta(hours=7)
        rows = self.asks_text.replace("| P-5 | Nothing to check here |", "| P-5 | Send `Dr0GGGGGGGGG` |")
        self.asks.write_text(rows)
        with open(self.d / "sessions" / "s1" / "a.jsonl", "a") as f:
            f.write(log_info_after(made, "Dr0GGGGGGGGG", "D0DAN00001", "Dan Example") + "\n")
        # Run 1: Noah's one message in Dan's DM goes to P-1's draft Dr0AAAAAAAAA (first in the file).
        self.assertEqual(self.run_sweep().returncode, 0)
        # P-1 is closed; run 2 must not hand that same message to P-5's draft.
        self.asks.write_text(rows.replace("| P-1 | Send your drafts: Dan `Dr0AAAAAAAAA` and Brian `Dr0CCCCCCCCC` | lane-a › PM | wait | none | open |",
                                          "| P-1 | Send your drafts: Dan `Dr0AAAAAAAAA` and Brian `Dr0CCCCCCCCC` | lane-a › PM | wait | none | answered |"))
        out = self.run_sweep("--dry-run").stdout
        self.assertNotRegex(out, r"\| P-5 \| open \| done \|")

    def test_a_weak_match_never_reserves_a_reply(self):
        # P-5 names Dan only by name (no draft destination in the logs); P-1's Dan draft is known.
        weak = "| P-5 | Send the draft `Dr0ZZZZZZZZZ`: draft to Dan | lane-a › PM | x | none | open |"
        lines = [l for l in self.asks_text.splitlines() if not l.startswith("| P-5 |")]
        at = next(i for i, l in enumerate(lines) if l.startswith("| P-1 |"))
        self.asks.write_text("\n".join(lines[:at] + [weak] + lines[at:]) + "\n")   # the weak row is checked first
        out = self.run_sweep("--dry-run").stdout
        self.assertRegex(out, r"\| P-5 \| open \| stale \|.*matched by name")  # the weak match flags
        self.assertRegex(out, r"\| P-1 \| open \| done \|")                     # and doesn't take Dan's reply

    def test_hard_linked_log_is_refused(self):
        state = self.d / "state"
        state.mkdir()
        os.link(self.asks, state / "sweep.log")
        self.assertNotEqual(self.run_sweep().returncode, 0)
        self.assertEqual(self.asks.read_text(), self.asks_text)

    def test_shim_refuses_autostart_and_pm_to_must_be_a_name(self):
        cfg = json.loads(self.config.read_text())
        cfg["lanes"][0]["pm_to"] = "--autostart=true"
        self.config.write_text(json.dumps(cfg))
        r = self.run_sweep("--check-config")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("pm_to must be a Rex session name", r.stderr)
        cfg["lanes"][0].pop("pm_to")
        self.config.write_text(json.dumps(cfg))
        (self.d / "bin" / "pm-inbox").write_text("#!/usr/bin/env bash\nrex --autostart=true session inspect admin || exit 7\n"
                                                  "printf '%s\\n' \"$*\" >> \"$FAKE_INBOX\"\n")
        self.assertEqual(self.run_sweep().returncode, 1)          # the shim refused, so pm-inbox failed
        self.assertFalse(self.inbox.exists())

    def test_state_files_never_follow_symlinks(self):
        state = self.d / "state"
        state.mkdir()
        (state / "report.md").symlink_to(self.asks)
        (state / "sweep.log").symlink_to(self.asks)
        r = self.run_sweep()
        self.assertEqual(self.asks.read_text(), self.asks_text)  # untouched either way
        self.assertNotEqual(r.returncode, 0)                    # sweep.log symlink refused

    def test_all_rows_replay_needs_dry_run(self):
        self.assertEqual(self.run_sweep("--all-rows").returncode, 2)
        r = self.run_sweep("--dry-run", "--all-rows")
        self.assertIn("P-6", r.stdout)

    def test_rex_offline_means_no_tab_signals(self):
        cfg = json.loads((self.d / "board.json").read_text())
        cfg["rex_bin"] = "/nonexistent/rex"
        (self.d / "board.json").write_text(json.dumps(cfg))
        r = self.run_sweep("--dry-run")
        self.assertNotIn("no tab named", r.stdout)
        self.assertIn("rex hermes offline", r.stdout)


if __name__ == "__main__":
    unittest.main()
