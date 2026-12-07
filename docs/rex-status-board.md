# rex-status-board

`scripts/rex-status-board.py` writes Markdown status boards of every Rex tab
across your machines, for you and for bots that read your notes. A systemd
user timer runs it every 15 minutes. It makes no model calls.

Each board lists one row per tab: machine, `session › tab`, state, a short
note, the agent's model and context %, and the last activity time (ET). The
main board starts with the open asks from each lane's `_asks.md` and can end
with a read-only list of a Todoist project. A status-only board shows tabs
from machines whose screens must not be read: labels, the program in the
pane, and Rex's status, nothing else.

## Install (Linux)

```sh
mkdir -p ~/.config/rex-status-board
cp config/rex-status-board/config.example.json ~/.config/rex-status-board/config.json
$EDITOR ~/.config/rex-status-board/config.json   # hosts, board paths, asks files
./dot board              # dry-run: what --apply would do
./dot board --apply      # install the script + units, enable the timer, run once
./dot board --check      # 0 ok, 3 not installed, 1 differs or the timer is off
```

`--apply` copies the script to `~/.local/bin/rex-status-board` and the units
from `templates/rex-status-board/` to `~/.config/systemd/user/`, enables
`rex-status-board.timer`, and runs the service once. It never writes the
config and never disables, stops or edits another unit. Re-run it after
pulling a new version.

The config is local and untracked: host addresses, vault paths and board
names stay out of this repo.

| Key | Meaning |
|---|---|
| `boards.<name>.path` | the Markdown file to write |
| `boards.<name>.status_only` | `true`: no screen reads, model or context for its hosts |
| `boards.<name>.asks` | `_asks.md` files whose open rows go at the top |
| `boards.<name>.marker_dirs` | where `<task>.WAITING`, `.BLOCKED`, `.DONE` and `<task>-…-TASK.md` live (searched two levels down) |
| `boards.<name>.todoist.project` | optional: list this Todoist project, read-only |
| `hosts[].rexboard_host` | `local` or a `rex hosts` label: read through `rexboard ls --direct` |
| `hosts[].server` | a Rex server address rexboard doesn't watch: read through Rex's API |
| `hosts[].capture` | `true`: read the live screen for model, context % and the last message |
| `stall_hours`, `handoff_context_pct` | defaults 2 and 70 |

## Where the data comes from

- **Rex status.** For hosts in `rex hosts` (and this machine), one
  `rexboard ls --direct --json --all` snapshot: rexboard's own reading of
  Rex's program status (working, done, blocked, error, idle), the harness and
  the time Rex last saw a status change. It doesn't need `rexboard serve`.
  Hosts that aren't in `rex hosts` are read the same way through Rex's API
  (`session.list`, `session.view`, the block's `program_status`).
- **Screens** (capture hosts only). One read of the live screen per tab
  (`format` with the active area, not the scrollback). From Pi's footer it
  takes the model, effort and context %; from the text above it, the last
  paragraph. Shell tabs and other programs only contribute a change hash.
- **Files.** Lane `_asks.md` tables, wait/blocked/done markers and task files.

Every `rex` call passes `--autostart=false`, and rexboard is only run for
hosts that answered first, so a run never starts a Rex server.

## States

| State | When |
|---|---|
| Blocked | Rex reports `error`; an open `<task>.BLOCKED` matches the tab; or its last message starts with `BLOCKED` |
| Waiting on Noah | Rex reports `blocked` (question, permission, sign-in); an open ask's `from` is this tab; an open `<task>.WAITING` matches it; or the last message ends on a question while the agent isn't working |
| Working | Rex reports `working`, or subagents do |
| Stalled | working, or holding an open task, with no change for `stall_hours` |
| Idle | anything else |

**Handoff due** is added to the state when context is above
`handoff_context_pct`.

A tab matches a task when its label starts with the task id (`68h Launchpad
fix` is task `68h`). A marker is open until a `<task>.DONE` at least as new
exists. Open markers with no matching tab are listed under the asks. A task
is open while `<task>-…-TASK.md` has no `<task>.DONE`.

Last activity is the latest of: Rex's last status change, the last time this
board saw the screen change (it keeps a hash per tab), and the task's files.
The footer (token counts, cwd) doesn't count as a change.

## Asks files

The format is a Markdown table, one row per ask:

```
| id | ask | from | default if no answer | deadline | status |
|---|---|---|---|---|---|
| P-012 | Approve real leads for the agent | lane-a › PM | Stay on test leads | Wed Dec 9 5 PM | open |
```

- `from` is the Rex tab, `session › tab` (`mac:` prefix allowed; a note in
  parentheses may follow).
- `deadline` is a date in ET with an optional time (`Tue Dec 8`,
  `Tue Dec 8 5 PM`, `2026-12-08 17:00`) or `none`.
- `status` starts with `open`, `answered`, `defaulted` or `dropped`.

Rows that break the format still show, as open, with a ⚠ and a line in the
log. Past-deadline asks are flagged. The board never edits these files.

## Writes, logs and state

- A board is written to a temp file and renamed into place, and only when its
  content (ignoring the "Updated" line) changed.
- One line per run in `~/.local/state/board/board.log` (rotated at 1 MB):
  duration, tabs per host or `offline`, boards written or unchanged; then any
  warnings. `journalctl --user -u rex-status-board` has the unit's side.
- `~/.local/state/board/state.json` keeps the screen hashes.
- An unreachable host shows as one `offline` row; the run still succeeds.
- A lock (`run.lock`) stops two runs overlapping.

## Verification

```sh
python3 scripts/tests/rex-status-board.test.py   # parsing, states, full runs with a fake rex/rexboard/todoist
bash scripts/tests/rex-status-board-setup.test.sh  # installer: temp HOME, stub systemctl
rex-status-board --dry-run                         # print the boards, write nothing
./dot board --check
```
