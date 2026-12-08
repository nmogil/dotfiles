# ask-sweep

`scripts/ask-sweep.py` checks every open row in the lanes' `_asks.md` against
the signals that it's done, and tells the lane PM what it found through
pm-inbox. It makes no model calls and only reads from Slack, Todoist, GitHub
and Rex. It never edits `_asks.md`; the lane PM does. A systemd user timer
runs it every 20 minutes.

## What it checks

| Signal | How | Source |
|---|---|---|
| A Slack draft was sent | For each draft id in the row (`Dr…`), the conversation it was created in, then a message from Noah there since the draft was created (and in its thread, if any) | Pi session logs (where and when the draft was created); Slack `conversations.history` / `conversations.replies` as Noah |
| A Todoist task is done | `Todoist <id>` in the row: completed, deleted or still open | `todoist get` |
| A PR moved | `<repo> #N` (or `#N/#M`) in the row: merged, closed, or reviewed by someone other than Noah since the ask was filed | `gh pr view` |
| The tab is gone or idle | The row's `from` tab: no longer exists, or idle for `tab_idle_hours` (48) | Rex `session.list` / `session.view` / `program_status` (no screens) |
| Past its deadline | More than a day past the deadline | `_asks.md` |

- **When an ask was filed:** the first time its row (`| P-020 |`) appears in the Pi session logs.
- **Where a draft went:** the draft tool's result in the logs, which records the DM's channel id and the person's name. If the logs don't say, the DM is found by the one person the row names ("send Robin draft", "DM with Kim"). That match is weaker: the draft's time isn't known, so it can only flag the ask, never close it.
- Noah's Slack token can't list or search DMs (`im:read` and `search:read` are missing), so the logs are the map.

## Verdicts

- **done**: every draft in the row was followed by a message from Noah in its conversation, or every Todoist task it names is completed. The PM is told "looks done: close it if you agree", with the evidence.
- **stale**: some of that happened, a PR was merged, closed or reviewed by someone else, a Todoist task was deleted, the tab is gone or idle, or it's over a day past its deadline. The PM is told "may be stale: check it".
- Otherwise nothing is said.

Each verdict is posted once. It's posted again only if its evidence changes.
The report lists every open row with what was checked.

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
