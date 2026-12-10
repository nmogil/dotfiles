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

`--apply` checks the config with the script itself (`--check-config`), copies
the script to `~/.local/bin/rex-status-board` and the units from
`templates/rex-status-board/` to `~/.config/systemd/user/`, runs the service
once (a restart, so a run already in progress with older code is replaced), and enables `rex-status-board.timer` only if that run succeeded. It
never writes the config and never disables, stops or edits another unit.
Re-run it after pulling a new version.

The config is local and untracked: host addresses, vault paths and board
names stay out of this repo.

| Key | Meaning |
|---|---|
| `boards.<name>.path` | the Markdown file to write |
| `boards.<name>.status_only` | `true`: its hosts are asked only for labels, program status and, where there's no status, the foreground program's name |
| `boards.<name>.asks` | `_asks.md` files whose open rows go at the top |
| `boards.<name>.marker_dirs` | where `<task>.WAITING`, `.BLOCKED`, `.DONE` and `<task>-…-TASK.md` live (searched two levels down) |
| `boards.<name>.todoist` | optional, read-only. Preferred label mode: `{"label": "needs-noah", "exclude_projects": ["Other work"]}` queries open tasks with that label (`todoist list --label ...`), excludes the named projects and any nested sub-projects, and renders one table (`Task`, `Project`, `Age`, `Due`) with the count in the heading and no unlabeled due-today/overdue list. Legacy project mode is still supported: `{"projects": [...]}` lists those projects in full; `{"exclude_projects": [...]}` every other project; `{"project": "..."}` one project; `"due_today_or_overdue": true` adds a due list for non-excluded projects (not valid with `"label"`) |
| `hosts[].name` | the Machine column; unique |
| `hosts[].server` | `local` (this machine), a `rex hosts` label, or a Rex server address; unique |
| `hosts[].capture` | `true`: read the live screen for model, context % and the last message (ignored on a status-only board) |
| `hosts[].host_id` | required for capture hosts and status-only hosts: the Rex host id of that machine (`rex-status-board --host-ids` prints them). A capture host's screens are read only from blocks running on its id; a capture pin may not equal a status-only host's id |
| `stall_hours`, `handoff_context_pct`, `stale_hours` | defaults 2, 70 and 48 |
| `timeout_s`, `host_budget_s` | per call (15) and per host per run (120); hosts are read in parallel |

The config is checked strictly: duplicate host names or servers, two boards
on one path, `capture`/`status_only` values other than `true` or `false`
(`null` included), a capture or status-only host without a `host_id`, a
capture pin equal to a status-only host's id, and more than one Todoist key
are errors.

## Where the data comes from

- **Rex status.** Each host's Rex server, through read-only API calls:
  `server.version`, `session.list`, `session.view`, and each block's
  `program_status` (working, done, blocked, error, idle, and when Rex last
  saw it change). That's the same status rexboard shows. A block with no
  status record gets `process`, and only its foreground program's name is
  kept. Every call passes `--autostart=false`, so a run never starts a Rex
  server; hosts are read in parallel, each within `host_budget_s`.
- **Screens** (capture hosts only). One `format` read of each tab's live
  screen, so the size is bounded by the terminal. Pi draws on the alternate
  screen and has no scrollback: its live screen is everything Rex holds of
  the conversation. From Pi's footer it takes the model, effort and
  context %. From the text above it, the agent's whole last message as far
  as it is on screen: upwards from the footer to the message's `•` line,
  stopping at a tool box. A tool box or spinner below the text means the
  agent is mid-turn, so there is no message yet. Pi's startup warnings
  ("Warning: MCP servers need attention") are dropped. Shell tabs and other
  programs only contribute a change hash.
- **Files.** Lane `_asks.md` tables, wait/blocked/done/scheduled markers and
  task files.
- **Timers.** `systemctl list-timers --all --output=json`, system and user, on
  the machine the board runs on (read-only).

Status-only hosts get no `format`, `title` or other content call. Rex has no
narrower status call: the `program_status` reply also carries the program's
status message, and the `process` reply its path and working
directory. The board drops those on arrival; they're never logged, kept or
written. Rex's error text is never shown or logged for any host, only which
call failed (`server.version failed`, `session.view timed out`).

A screen is read only from a block whose Rex host id (from `session.view`) is
the `host_id` pinned for its capture host. A server address that turns out to
be another machine, or a block that runs on another machine, is left unread
and counted in a `not read` row. The check needs nothing from the
status-only machine, so it holds while that machine is offline. A capture pin
that equals a status-only host's declared id is a config error, and one that
shows up among a status-only host's blocks in a run isn't captured that run.

rexboard itself isn't run: its snapshot (`rexboard ls --direct`) fetches
terminal titles and status messages from every `rex hosts` entry, and can
start a local Rex server when none is running.

## States

| State | When |
|---|---|
| Blocked | Rex reports `error`; an open `<task>.BLOCKED` matches the tab; or its last message starts with `BLOCKED` |
| Waiting on Noah | only: an open row in a lane `_asks.md` whose `from` is this tab, or a real Rex prompt (Rex reports the tab `blocked` with a prompt kind: question, permission or sign-in; a bare `blocked` with no kind shows as Idle with a note). The tab's text isn't read for questions or requests, and `<task>.WAITING` markers only show as a note |
| Working | Rex reports `working`, or subagents do |
| Scheduled | not waiting, blocked or actively working, and an armed systemd timer on this machine has the tab's task id as a word in its unit name (`lane-12h-nightly-check.timer` for `12h …`), or an open `<task>.SCHEDULED` marker matches the tab. The note says which timer fires when |
| Stalled | working, or holding an open task, with no change for `stall_hours`, and nothing scheduled |
| Idle | anything else |
| Stale | idle with no activity for `stale_hours` (48). Listed in its own section below the main table, as candidates to close; the board never closes tabs. A tab with no activity ever seen counts from when the board first saw it |
| not read | Rex's status for the tab couldn't be read this run |

**Handoff due** is added to the state when context is above
`handoff_context_pct`.

A tab matches a task when its label starts with the task id (`68h Deploy
fix` is task `68h`). A marker is open until a `<task>.DONE` at least as new
exists. Open markers with no matching tab are listed under the asks. A task
is open while `<task>-…-TASK.md` has no `<task>.DONE`.

Last activity is the latest of: Rex's last status change, the last time this
board saw the screen change (it keeps a hash per tab), and the task's files.
The footer (token counts, cwd), spinner and timer lines, and digits don't
count as a change. Hashes are kept for 7 days, so a host that was offline for
a run doesn't lose its history.

## Asks files

The format is a Markdown table, one row per ask:

```
| id | ask | from | default if no answer | deadline | status |
|---|---|---|---|---|---|
| P-012 | Approve real leads for the agent | lane-a › PM | Stay on test leads | Wed Dec 9 5 PM | open |
```

- `from` is the Rex tab, `session › tab`. Without a prefix it means a tab on
  the board's first host; `<machine>:session › tab` names another (a note in
  parentheses may follow).
- `deadline` is a date in ET with an optional time (`Tue Dec 8`,
  `Tue Dec 8 5 PM`, `2026-12-08 17:00`) or `none`.
- `status` starts with `open`, `answered`, `defaulted` or `dropped`.

Rows that break the format still show, with **needs format** in their status
column, a count in the "Open asks" heading, and a line in the log.
Past-deadline asks are flagged. The board never edits these files.

A task that is waiting on a timer it armed itself (not on systemd) can say so
with a `<task>.SCHEDULED` marker next to its task file; its first line is
shown as the note, and a `<task>.DONE` at least as new closes it.

## Writes, logs and state

- A board is written to a temp file and renamed into place on every run. Its
  "Checked" line always moves, so a stale "Checked" time means the timer
  stopped; "content last changed" only moves when something else on the board
  changed (kept in the state file). The log records which boards changed. An
  existing board keeps its permissions; a new one is `0600`. A board path
  that is a symlink or not a regular file, or whose directory goes through a
  symlink, is refused, not followed. The directory is opened one path
  component at a time without following symlinks, and the temp file and
  rename go through it.
- One line per run in `~/.local/state/board/board.log` (rotated at 1 MB):
  duration, tabs per host or `offline`, boards whose content changed; then any
  warnings. `journalctl --user -u rex-status-board` has the unit's side.
- `~/.local/state/board/state.json` keeps the screen hashes.
- An unreachable host shows as one `offline` row, and a session that couldn't
  be read as a `not read` row; the run still succeeds.
- A lock (`run.lock`) stops two runs overlapping.

## Verification

```sh
python3 scripts/tests/rex-status-board.test.py   # parsing, states, full runs with a fake rex and todoist
bash scripts/tests/rex-status-board-setup.test.sh  # installer: temp HOME, stub systemctl
rex-status-board --check-config                    # validate the local config
rex-status-board --host-ids                        # Rex host ids per configured host (read-only)
rex-status-board --dry-run                         # print the boards; no files, state, log or lock
./dot board --check
```
