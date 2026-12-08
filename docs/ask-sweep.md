# ask-sweep

`scripts/ask-sweep.py` checks every open row in the lanes' `_asks.md` against
the signals that it's done, and tells the lane PM what it found through
pm-inbox. It makes no model calls and only reads from Slack, Todoist, GitHub
and Rex. It never edits `_asks.md`; the lane PM does. A systemd user timer
runs it every 20 minutes.

## What it checks

| Signal | How | Source |
|---|---|---|
| A Slack draft was sent | For each draft id in the row (`Dr…`), the conversation it was created in, then a message from Noah there since the draft was created. A draft made in a thread needs his reply in that thread; a top-level one, a top-level message | Pi session logs (where and when the draft was created); Slack `conversations.history` / `conversations.replies` as Noah |
| A Todoist task is done | `Todoist <id>` in the row: completed, deleted or still open | `todoist get` |
| A PR moved | `<repo> #N` (or `#N/#M`) in the row: merged, closed, or reviewed by someone other than Noah since the ask was filed. Not judged when the filing time isn't known | `gh pr view` |
| The tab is gone or idle | The row's `from` tab: no longer exists, or every pane idle for `tab_idle_hours` (48). Skipped for the run unless every session was read | Rex `session.list` / `session.view` / `program_status` (no screens) |
| Past its deadline | More than a day past the deadline | `_asks.md` |

- **When an ask was filed:** the first log line with both its row (`| P-020 |`) and that lane's `<lane>/_asks.md` path, i.e. the PM writing it.
- **Where a draft went:** the draft tool's own result in the logs (a codemode or MCP tool result that created a draft), which records the conversation's id, the person's name and any thread. Notes, greps and quotes of the same text don't count.
- **No destination in the logs:** the DM is found by the one person the row names ("send Robin draft", "DM with Kim"). That match is weaker: only messages after the ask was filed count, and it can only flag the ask, never close it.
- Noah's Slack token can't list or search DMs (`im:read` and `search:read` are missing), so the logs are the map.

## Verdicts

- **done**: every draft and every Todoist task the row names is confirmed: each draft followed by a message from Noah where it was made, each task completed. The PM is told "looks done: close it if you agree", with the evidence. A message from Noah there is the signal the brief asked for; Slack doesn't let Noah's token read drafts, so it can't prove the exact draft text went out.
- **stale**: some of that happened, a PR was merged, closed or reviewed by someone else, a Todoist task was deleted, the tab is gone or idle, or it's over a day past its deadline. The PM is told "may be stale: check it".
- Otherwise nothing is said.

A verdict is posted only when it brings a fact not posted for that ask
before (a new draft sent, a new review), or when it goes from stale to done.
A source that fails for a run and then recovers doesn't re-send anything.
A post that fails is retried next run, and the run exits 1.

It posts only while the local Rex server is running. pm-inbox looks the PM's
tab up with `rex` and doesn't pass `--autostart=false`, so with no server
that lookup could start one; the post is held until the next run instead.

The report lists every open row with what was checked. `--report PATH` writes
it to a `.md` file. It never writes over an asks file, or over anything that
isn't an earlier ask-sweep report.

## Run it

```sh
ask-sweep --dry-run                    # report and what would be posted; posts nothing, keeps no state
ask-sweep --dry-run --all-rows         # also check closed rows: what it would have said earlier
ask-sweep --dry-run --report out.md    # also write the report to a file
ask-sweep --check-config
```

Install (Linux; needs rex-status-board installed, since it reuses that code
for the asks format and Rex):

```sh
cp config/ask-sweep/config.example.json ~/.config/ask-sweep/config.json   # then edit
./dot ask-sweep            # dry-run
./dot ask-sweep --apply    # install, run once, enable the timer
./dot ask-sweep --check
```

| Key | Meaning |
|---|---|
| `lanes[]` | `name`, `asks` (path), `pm_inbox` (path to pm-inbox, or `null`: report only), optional `pm_to` (pm-inbox `--to`) |
| `board_config` | rex-status-board's config: which Rex servers to read tabs from (status-only hosts are skipped) |
| `sessions_dir`, `sessions_days` | Pi session logs and how far back to read (30 days) |
| `slack.cli`, `slack.noah_user` | a Slack CLI running as Noah (`<cli> api <method> key=value…`), and his user id |
| `github.org`, `github.repos`, `github.noah_login` | `<name> #N` maps to `org/name` when the org has that repo; `repos` maps other names (partner repos) |
| `tab_idle_hours` | default 48 |

State and log: `~/.local/state/ask-sweep/` (`state.json` caches log lookups and
what was posted; `sweep.log` has one line per run).

## Verification

```sh
python3 scripts/tests/ask-sweep.test.py          # draft lookup, verdicts; full runs with fake slack/todoist/gh/rex/pm-inbox
bash scripts/tests/ask-sweep-setup.test.sh       # installer: temp HOME, stub systemctl
```
