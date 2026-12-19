# AGENTS.md — working in this dotfiles repo

Context for agents (and humans) editing this repo. This is Noah's personal
machine + VPS setup. Prefer small, reversible changes.

## Control surface

`./dot <command>` is the front door — a thin wrapper over the existing scripts.
Run `./dot help` for the list. It does not duplicate script logic; it locates
and dispatches to them.

## Where to edit common things

| Change | Edit |
|--------|------|
| macOS packages | `Brewfile` |
| Linux/VPS packages | `setup-linux.sh` (authoritative) + mirror in `packages/apt.*` |
| Global npm CLIs | `setup-linux.sh` / `setup-obsidian-sync.sh` + `packages/npm.global` |
| Shell config | `.zshrc`, `.p10k.zsh` |
| Git config | `.gitconfig` |
| tmux | `.tmux.conf` |
| Hunk / Ghostty | `config/hunk/config.toml`, `config/ghostty/config` |
| Rex image paste | `config/rex/` + `scripts/setup-rex-config.sh` (Mac only; pinned MIT plugin; see `docs/rex-image-paste.md`) |
| Leaf's block in the live Rex `init.lua` (machine-local: kept, not drift) | `scripts/lib/leaf-rex-block.pl` (exact bytes `leaf rex install` writes; shared by `scripts/setup-rex-config.sh` and `scripts/setup-leaf.sh`; see `docs/leaf.md`) |
| macOS setup steps | `setup.sh` |
| Linux setup steps | `setup-linux.sh` |
| Repo cloning | `clone-repos.sh` (list lives in gitignored `repos.txt`) |
| Local/private overrides | `~/.config/dotfiles/local.env` (template: `config/dotfiles/local.env.example`; sourced as bash — must be trusted) |
| Git identity | `~/.config/dotfiles/local.env` (`DOTFILES_GIT_NAME`/`_EMAIL`) or `~/.config/git/local.gitconfig` — not tracked |
| Workstream buckets | `DOTFILES_REPO_BUCKETS` in `local.env` (default `personal ventures external`) |
| VPS hardening | `harden-vps.sh` |
| Obsidian sync | `setup-obsidian-sync.sh` |
| VPS memory/systemd guardrails | `server/` |
| Health checks | `scripts/doctor.sh` |
| Auth & transient-timer readiness (`./dot auth-check`) | `scripts/auth-health.py` (read-only Pi/MCP OAuth expiry, optional `gh`/`vercel` CLI auth, Linux transient systemd timers; also called by `scripts/doctor.sh`) |
| One-command machine update (`./dot update`) | `scripts/update.sh` (fetch the tracked branch only, fast-forward to that commit, `pi update --self` (global npm installs only), then re-verify checkouts + freshness, hash baseline/overlay files against the verified commit, then a guarded Pi apply (`--protect-local`) + Mac Rex config, cheap checks) |
| Pi CLI minimum version | `PI_MIN_VERSION` in `scripts/lib/pi-cli.sh` (bash compare); `scripts/lib/pi_version.py` (Python, also the global-npm/package.json reader). Pi floats to latest; gates are "installed >= minimum", never exact; versions come from package.json — read-only paths never launch Pi |
| CI (Ubuntu + macOS) | `.github/workflows/ci.yml` |
| Herdr portable config | `templates/herdr/` + `scripts/setup-herdr-config.sh` |
| Hermes portable config | `templates/hermes/config.portable.yaml` + `scripts/setup-hermes-config.sh` |
| Pi agent scaffold | `scripts/setup-pi-agent.sh` (opt-in; scaffold source via `DOTFILES_PI_SCAFFOLD_DIR`; see `docs/pi-agent-setup.md`) |
| Pi account profiles | `.zshrc` + local profile slug + `templates/hermes/` + scaffold + `scripts/setup-pi-profiles.sh` |
| Pi subagents/model routing | scaffold `agent/{agents,skills/subagent-routing}` + `scripts/setup-pi-subagents.sh` |
| Pi questions shown as blocked in Rex (package minimums, live check) | `PACKAGE_MINIMUMS` in `scripts/sync-pi-config.py` + `scripts/rex-status-smoke.py` (`./dot rex status-smoke`; see `docs/pi-rex-status.md`) |
| rexboard (agent attention board) | `Brewfile` (Mac) + `config/rexboard/release.pins` + `scripts/setup-rexboard.sh` (Linux: pinned, checksum-verified; see `docs/rexboard.md`) |
| Status board of every Rex tab, every 15 min (Markdown, no model calls) | `scripts/rex-status-board.py` + `templates/rex-status-board/` + `scripts/setup-rex-status-board.sh` (`./dot board`; local config `~/.config/rex-status-board/config.json` from `config/rex-status-board/config.example.json`; see `docs/rex-status-board.md`) |
| Ask sweep: open `_asks.md` rows vs. their done-signals, told to the lane PM (no model calls) | `scripts/ask-sweep.py` + `templates/ask-sweep/` + `scripts/setup-ask-sweep.sh` (`./dot ask-sweep`; local config from `config/ask-sweep/config.example.json`; see `docs/ask-sweep.md`) |
| Leaf's Pi review tools + skills (interactive Rex/tmux/Herdr TUI only) | `templates/leaf/leaf-review-tools.ts` + `scripts/setup-leaf-pi.sh` (`./dot leaf pi`; opt-in; skills from the pinned `leaf agent skill`; see `docs/leaf.md` "Pi") |
| Leaf (document/diff reader + Rex palette plugin) | `config/leaf/release.pins` + `scripts/setup-leaf.sh` (Mac + Linux: pinned, checksum-verified, not Homebrew; Linux default-PATH link; see `docs/leaf.md`) |
| Rex server upgrades (restart only when no agent is busy; lists resume commands) | `scripts/rex-safe-upgrade.py` + `templates/pi-rex/` + `scripts/setup-rex-safe-upgrade.sh` (see `docs/rex-safe-upgrade.md`) |
| Memory compiler capture hooks | `scripts/setup-claude-memory-hooks.sh` (opt-in; Pi side lives in the scaffold; see `docs/claude-memory-compiler.md`) |
| Future chezmoi migration | `docs/chezmoi-plan.md` (not applied yet) |

Package manifests under `packages/` are documentation + input for
`./dot packages check`; the setup scripts remain the source of truth for install.

## Safety rules

- **`local.env` is code.** Scripts (including `./dot update`) source
  `~/.config/dotfiles/local.env` as bash. Only trusted, owner-writable content
  belongs there; do not point `DOTFILES_LOCAL_ENV` at files others can edit.
- **Never commit secrets.** No API keys, tokens, `.env` files, SSH keys.
  `repos.txt` stays gitignored. Run `./dot doctor` — it flags tracked secrets.
- **Do not edit live `$HOME` configs directly.** Edit the repo copy; let the
  setup scripts apply it. (chezmoi is not wired up yet — see the plan doc.)
- **Keep workstream separation.** Do not cross-pollinate configured workstream
  buckets (default `personal` / `ventures` / `external`, plus any codenamed
  employer/client buckets defined locally) — repos, tokens, tracker updates.
  Bucket names and any private codenames live in `local.env`, never tracked.
- **Do not weaken VPS hardening.** `harden-vps.sh` and `server/` drop-ins exist
  on purpose; don't loosen firewall, SSH, or OOM/memory guardrails to make
  something convenient.
- **Pi scaffold stays inert and credential-free.** The scaffold (untracked
  here; resolved via `DOTFILES_PI_SCAFFOLD_DIR`) may contain
  reviewed public model IDs used by the routing policy, but no real provider
  endpoints, tokens, or private MCP servers. The private-endpoint/token
  blocklist enforced by `./dot pi doctor` lives locally and gitignored
  (`DOTFILES_PI_BLOCKLIST`; see `config/dotfiles/local.env.example`) so the
  public repo does not enumerate private strings. Real credential-bearing
  config is created locally and stays gitignored. Nothing installs into `~/.pi`
  or the Pi package list without an explicit `./dot pi ... --apply` (or
  `./dot leaf pi --apply`) command.
- **Only migrate allowlisted agent preferences.** Herdr/Hermes portable templates
  may contain credential-free UI/model/tool policy, but never copy whole
  `~/.hermes`, `~/.config/herdr`, `~/.claude`, `~/.codex`, `~/.ssh`, Obsidian
  vault internals, env/provider keys, private MCP endpoints, identities,
  sessions, memories, caches, or generated agent state. See
  `docs/agent-config-sync.md` and `docs/chezmoi-plan.md` "Safe exclusions".

## Verify changes

```bash
bash -n dot scripts/doctor.sh scripts/setup-herdr-config.sh scripts/setup-hermes-config.sh \
  scripts/setup-pi-agent.sh \
  scripts/setup-pi-profiles.sh scripts/setup-pi-subagents.sh scripts/setup-claude-memory-hooks.sh \
  scripts/setup-rex-safe-upgrade.sh scripts/setup-rex-config.sh scripts/setup-rexboard.sh scripts/setup-rex-status-board.sh scripts/setup-ask-sweep.sh scripts/setup-leaf.sh \
  scripts/setup-leaf-pi.sh \
  scripts/update.sh \
  setup.sh setup-linux.sh clone-repos.sh \
  harden-vps.sh setup-obsidian-sync.sh   # syntax-check shell scripts
bash scripts/tests/local-env.test.sh
bash scripts/tests/update.test.sh          # ./dot update: temp repos/HOME + stubbed dot and pi
bash scripts/tests/pi-version.test.sh      # Pi minimum-version compare + packages check/doctor gates
bash scripts/tests/agent-configs.test.sh      # local override + portable defaults
bash scripts/tests/pi-profiles.test.sh     # profile isolation + idempotence
bash scripts/tests/claude-hooks.test.sh    # Claude memory-hook merge + idempotence
python3 scripts/tests/rex-safe-upgrade.test.py  # Rex upgrade planning + installer
python3 scripts/tests/rex-config.test.py   # Mac Rex image-paste installer + conflict/backup checks + Leaf block
bash scripts/tests/rexboard.test.sh        # rexboard installer: pins, checksums, Homebrew path
python3 scripts/tests/rex-status-board.test.py  # status board: asks/markers/states, fake rex runs
bash scripts/tests/rex-status-board-setup.test.sh  # ./dot board installer: temp HOME, stub systemctl
python3 scripts/tests/ask-sweep.test.py     # ask sweep: draft lookup, verdicts, fake slack/todoist/gh/rex runs
bash scripts/tests/ask-sweep-setup.test.sh   # ./dot ask-sweep installer
bash scripts/tests/leaf.test.sh            # Leaf installer: pins, checksums, Linux PATH link, Mac leaf rex install
bash scripts/tests/leaf-pi.test.sh         # ./dot leaf pi: extension + skills, upstream removal, links, backups
node scripts/tests/leaf-pi-extension.test.mjs    # Leaf Pi tools register only in TUI inside Rex/tmux/Herdr
node scripts/tests/rex-pane-session.test.mjs     # Pi pane recorder
python3 scripts/tests/auth-health.test.py        # Pi/MCP OAuth, CLI auth, Linux transient timers (temp dirs + stubs)
python3 scripts/tests/rex-status-smoke.test.py   # Rex status live check (fake rex)
./dot doctor                              # read-only health check
./dot auth-check                          # read-only auth & transient-timer check (--strict, --json, --offline)
./dot pi doctor                           # Pi scaffold checks (read-only)
./dot packages check                      # installed vs declared packages
./dot update --dry-run                    # read-only: no fetch, previews; no repo writes (some checks use a private temp dir)
```

CI (`.github/workflows/ci.yml`) runs `bash -n` on every tracked shell script and
all `scripts/tests/*.test.{sh,py,mjs}` on Ubuntu and macOS for every PR and push
to `main` (plus `update.test.sh` and `pi-version.test.sh` under macOS `/bin/bash` 3.2). Tests that need what CI lacks — the private companion repo, an
installed Pi, a live Rex, Linux `/proc` (skipped on macOS), PyYAML — print a
skip reason instead of failing. Keep new tests hermetic (temp `HOME`, stubs).

Prefer read-only commands (`./dot doctor`, `./dot chezmoi diff`, `./dot packages
check`) when confirming state — none of them mutate the system.

## Code comments

Do not write code comments. Names, types, structure, tests, and commit messages carry intent. Comments go stale and mislead future agents.

The only comments allowed:

- **External blocker or dependency note with a link.** The code is shaped by something outside the repo: an upstream bug, a vendor API change, a pending decision, or a known issue. The comment states the constraint in one line and links the source (GitHub issue, Slack URL, Linear ticket, vendor changelog). Delete it when the blocker is resolved.
- **Tool directives** that change tool behaviour: `eslint-disable`, `@ts-expect-error`, `biome-ignore`, `# noqa`, `# type: ignore`, `//go:build`, `# shellcheck disable`, shebangs, `/** @jsxImportSource */`, JSDoc `@type` annotations in checked JS, and similar.
- **License or copyright headers.**
- **Public API docs**: docstrings/JSDoc on symbols a published package exports for outside consumers (SDKs, libraries).
- **Text consumed at runtime**: docstrings or descriptions that a framework reads, such as LLM tool descriptions, Pydantic/Zod schema descriptions, CLI help, and OpenAPI summaries. These are data, not comments.

Never leave commented-out code, TODOs without a linked ticket, section banners, or comments restating what the code does. When you touch code that has a disallowed comment, delete the comment.
