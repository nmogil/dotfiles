# Leaf

[Leaf](https://github.com/DeepanshuMishraa/leaf) (MIT) is a terminal reader
for documents and diffs. Its Rex plugin puts **Leaf: …** actions in Rex's
command palette (cmd+shift+p): open a document beside you, review a diff or a
branch, ask the agent pane about a selection, read aloud.

## Install

```sh
./dot leaf              # dry-run: what --apply would do
./dot leaf --apply      # install if missing (see below for what else it does)
./dot leaf --check      # 0 ok, 3 not installed, 1 differs or a problem
./dot leaf --apply --force   # back up a differing ~/.local/bin/leaf, install the pin
```

Both platforms install the release pinned in `config/leaf/release.pins` to
`~/.local/bin/leaf`: macOS on Apple Silicon (`aarch64-apple-darwin`) and Linux
on x86_64 (`x86_64-unknown-linux-gnu`). Homebrew is not used: installing from
the `deepanshumishraa/tap` tap fails on these Macs because Homebrew refuses
third-party-tap installs while the Command Line Tools are out of date.

`--apply` downloads the archive and checks its SHA-256, and the `leaf`
binary's, against the pins before touching `~/.local/bin/leaf`. A missing
binary is published with `link`, which never overwrites anything that
appeared in the meantime; a forced replacement is a rename of exactly that
path, after a verified backup to `~/.local/state/dotfiles/leaf-backups/`. A
binary that already matches is left alone (no download). A different binary
is left alone unless you pass `--force`. Symlinks and directories at
`~/.local/bin/leaf` are refused. `--check` also flags another `leaf` ahead of
`~/.local/bin/leaf` on PATH, using the same lookup and the same rule as the
Linux default-PATH check below: the first `leaf` that `sh`'s `command -v`
finds must be `~/.local/bin/leaf` itself or, on Linux, root's
`/usr/local/bin/leaf` link. `release.pins` is read as data, never sourced.
Checks never run the binary.

The release has no GitHub attestation, so the pins are the trust anchor. The
archive checksums match the release's `SHA256SUMS` and upstream's Homebrew
formula; the binary checksums are of the `leaf` file inside each archive.

### macOS: Rex's command palette

After the binary step, `--apply` runs `~/.local/bin/leaf rex install` only
when the Rex config (`$REX_CONFIG`, or
`${XDG_CONFIG_HOME:-~/.config}/rex/init.lua`) has no Leaf marker at all, and
prints what it did. That command writes the plugin to
`<config dir>/plugins/leaf/init.lua`, appends a block to `init.lua`, checks
the config, and runs `rex config reload`. Whether the block is valid,
malformed, or absent is decided by `scripts/lib/leaf-rex-block.pl`, the same
classifier `./dot rex config` uses (see below).

Leaf writes both files with plain writes that follow links, creates missing
directories, and reads an `init.lua` it can't decode as UTF-8 as if it were
empty. So `--apply` refuses to run it, with a message and exit 1, when:

- the block is malformed (a lone or repeated marker, or anything but the exact
  block): fix it with `./dot rex config` first;
- `init.lua` is not a regular file (a FIFO, directory, or device is refused
  before anything opens it), is unreadable, or is not valid UTF-8;
- the config directory, `plugins/`, `plugins/leaf/`, `init.lua` or the plugin
  file is a symlink, or one of the directories isn't a directory;
- `init.lua` or the plugin file has another hard link.

It skips the step, with a message and exit 0, when Rex isn't installed or
`init.lua` doesn't exist yet (run `./dot rex config --apply` first).
`--check` passes with or without the block, and fails on a malformed one. The
Rex CLI is the one the dotfiles find (`REX_BIN`, PATH, `REX_BIN_DIR`, or the
bundled one), passed to Leaf as `LEAF_REX`.

The installer never runs `leaf agent setup`: it also edits Claude Code,
Codex, and Cursor hooks.

### Linux: the default PATH

The palette always runs on the Mac. For a session on a remote host, its
actions open a pane on that host, and the pane runs that host's `leaf`
through a small script: `sh -c 'command -v leaf'`, and when that misses,
`cargo install leaf-reader`, a full Rust build. That build must never run on
the VPS, and root's PATH there does not include `~/.local/bin`.

So on Linux `leaf` must resolve on the default PATH
(`/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`). The check
runs the same lookup (`/bin/sh -c 'command -v leaf'` with only that PATH), so
it skips directories, dangling links and link cycles just as the bootstrap
does. The default PATH is root's too, so exactly one shape is accepted:

- `/usr/local/bin/leaf` is a direct symlink whose link text is exactly the
  absolute path of `~/.local/bin/leaf` (no relative text, no intermediate
  link);
- `~/.local/bin/leaf` is a regular file whose SHA-256 matches the pin;
- that file, `/usr/local/bin`, and every directory above either are
  root-owned, not group- or world-writable, and not links.

Anything else on the default PATH, including a copy of the pinned build, is
reported and left alone.

- As root, `--apply` creates that link when nothing resolves and the paths
  pass the ownership test. `symlink(2)` refuses if anything is already
  there, even a directory or a broken link, so nothing is replaced and no
  link lands inside a directory. It then re-runs the lookup and fails if
  `leaf` still doesn't resolve to the binary. `--check` fails when `leaf`
  doesn't resolve, or resolves to anything but that link.
- As another user, `--apply` installs to `~/.local/bin` and says that Rex
  remote panes on this host need `leaf` on the default PATH. It puts nothing
  there and suggests no `sudo` command; `--check` reports the same caveat
  without failing.

`setup-linux.sh` offers this step. Upstream also publishes Intel macOS and
Linux arm64 builds; they are not pinned here.

A remote Mac is in the same position: its pane runs the shell's `command -v
leaf` with whatever PATH Rex gives it there. This repo doesn't change that.

## Leaf's block in the Rex config

`leaf rex install` appends this to the live `init.lua`, after a blank line:

```lua
-- >>> leaf >>>
-- Managed by `leaf rex install`; `leaf rex uninstall` removes it.
-- plugin: <16 hex digits>
dofile("<config dir>/plugins/leaf/init.lua").setup({ bin = { "<path to leaf>" } })
-- open: idle
-- <<< leaf <<<
```

Leaf rewrites the `-- open:` line every time it opens something, and the
plugin and `bin` lines name this machine's paths. So `./dot rex config`
(`scripts/setup-rex-config.sh`) treats the block as machine-local:

- It compares the live `init.lua` with the repo's `config/rex/init.lua` plus
  the live block, appended the way Leaf appends it. A difference only in the
  block (including the `-- open:` line) is clean: `--check` passes and
  `./dot update` doesn't ask for review.
- `--apply` and `--apply --force` install the repo's `init.lua` with the live
  block appended again, so the block survives. `--force` still backs up the
  old file first.
- Only the exact bytes `leaf rex install` writes for this machine qualify,
  once, at the very end of the file: the `dofile` path must be
  `<config dir>/plugins/leaf/init.lua` and `bin` must be
  `~/.local/bin/leaf`, both quoted with Leaf's own escaping (only `\` and
  `"` escaped). Only the plugin hash and the `-- open:` text may vary.
  Anything else counts as drift: another path or binary, an escape Leaf never writes, a
  stray, repeated, or unterminated marker, an extra or missing line, a
  carriage return (Lua ends a comment there too), text after the block, or a
  file that isn't valid UTF-8. `--apply --force` then replaces the whole
  file, block included, after backing it up; run `./dot leaf --apply`
  afterwards to add the block again.
- The block is machine-local and not the dotfiles' to validate. Rex's
  validator only ever sees the repo-managed files: `--check` and `--apply`
  run `rex config check` on a private temporary copy of the config directory
  holding the repo's `init.lua` without the block, the repo's other files,
  and no `plugins/leaf/`. Nothing in `./dot rex config`, `./dot update`
  (including `--dry-run`), or `./dot doctor` loads Leaf's plugin or runs the
  `leaf` binary. Apply appends the preserved block only after validation
  passes.
- Concurrent Leaf rewrites during `--apply` are not supported. Apply takes one
  snapshot of `init.lua` (or of its absence) and checks it again just before
  replacing the file ("changed while applying … Rerun"). That is best-effort
  detection, not a guarantee: a write that lands between the last check and
  the rename can still be lost (the backup under
  `~/.local/state/dotfiles/rex-backups/` has the previous file).
- If a new Leaf release changes the block's shape, the config shows as drift
  until `scripts/lib/leaf-rex-block.pl` learns the new shape. That file is the
  one classifier for both `./dot rex config` and `./dot leaf`.

The plugin file under `plugins/leaf/` isn't managed by the dotfiles; it is
left alone like any other unrelated file.

## Pi

Leaf ships a Pi extension with two tools, `leaf_review_plan` and
`leaf_review_changes`, and six skills (`leaf`, `leaf-plan`, `leaf-review`,
`leaf-config`, `leaf-sim`, `leaf-design`) that tell the model when to use them. Both tools run
`leaf plan|review … --wait`, which blocks until the person sends a review.
Leaf's own extension (`leaf-margin.ts`, written by `leaf agent setup`)
registers them in every Pi session, so Pi in print, json or rpc mode, Pi
subagents and scripted sweeps can hang forever if the model calls one.
Subagents started from a Rex pane inherit `REX_BLOCK`, so an environment check
alone doesn't keep them out.

The dotfiles own this instead:

```sh
./dot leaf pi              # dry-run: what --apply would do
./dot leaf pi --apply      # install (needs the pinned leaf: ./dot leaf --apply first)
./dot leaf pi --check      # 0 ok, 3 none of it installed, 1 drift or a problem
./dot leaf pi --apply --force   # also back up and replace an edited extension or skill
```

- **Extension:** `templates/leaf/leaf-review-tools.ts` (adapted from Leaf's
  `integrations/pi/leaf-margin.ts`, MIT, attribution in its header) goes to
  `${PI_CODING_AGENT_DIR:-~/.pi/agent}/extensions/leaf-review-tools.ts`. It
  registers the two tools in `session_start`, once per extension instance, only
  when `ctx.mode` is `tui` and Pi runs inside Rex, tmux or Herdr (`REX_BLOCK`,
  `TMUX`, or `HERDR_ENV=1`). It skips registering when a tool of the same name
  is already loaded. Names, labels, descriptions and parameters are
  upstream's, so Leaf's skills still match. The tools run `~/.local/bin/leaf`,
  resolved from `HOME` when they run.
- **Skills:** `~/.agents/skills/<name>/SKILL.md`, exactly what the pinned
  binary prints for `leaf agent skill <name>`. Without Leaf's version stamp,
  Leaf treats them as not its own and never rewrites them; a pin bump updates
  them through `./dot leaf pi --apply`.
- **Leaf's own extension:** `--apply` removes `extensions/leaf-margin.ts`
  (after a backup) only when the file starts with the exact six-line opening
  comment block Leaf v0.21.1 writes, `/**` through its closing ` */`, so the two tool sets never both load. Any other file there (the same
  words in a string or another comment, a blank line first, CRLF line ends) is
  refused, even with `--force`.
- `PI_CODING_AGENT_DIR` must be an absolute path: `./dot update` and doctor run
  the check from `HOME`, where a relative one would name a different
  directory. Backups go under fixed names (`pi-extensions/…`,
  `skills/<name>/SKILL.md`) inside the run's backup directory.
- Skills that `leaf agent setup` wrote (stamped copies of the same text) are
  rewritten without `--force`; anything else that differs needs `--force`,
  which backs it up to `~/.local/state/dotfiles/leaf-backups/`. Writes are
  a temporary file renamed over the target. Symlinks at any target, and at
  every directory from the Pi agent dir and `~/.agents` down, are refused.
- The binary must match `config/leaf/release.pins`. It runs only as
  `leaf agent skill <name>`, with an empty temporary `HOME` and no other
  environment, so its start-up refresh can't touch the real Rex config or
  skill folders. Nothing here runs `leaf agent setup`, which also edits Claude
  Code, Codex and Cursor hooks. `--check` runs it the same way.
- A running Pi keeps what it loaded: start a new session or `/reload`.
- For the work profile, run it with that profile's agent dir:
  `PI_CODING_AGENT_DIR=~/.pi/agent-<slug> ./dot leaf pi --apply`. `./dot
  update` and doctor check only the default one.

## `./dot update` and doctor

`./dot update` runs `./dot leaf --check` and `./dot leaf pi --check` and
nothing else: a match is ✓, not installed is a skip, and anything else is a
warning. It never installs or replaces Leaf, never runs `leaf rex install`,
and never writes into `~/.pi` or `~/.agents`. `./dot doctor` reports the
`leaf` check where Rex or Leaf is present, and the `leaf pi` check where the
Pi agent dir exists.

## Updating the pin

1. Read the upstream changes between the pinned and the new tag, including
   any change to the Rex block in `src/plugin.rs`.
2. Download both pinned archives and `SHA256SUMS` (`gh release download
   vX.Y.Z -R DeepanshuMishraa/leaf -p 'leaf-aarch64-apple-darwin.tar.gz' -p
   'leaf-x86_64-unknown-linux-gnu.tar.gz' -p SHA256SUMS`); confirm the archive
   checksums, extract each, and hash the `leaf` binary inside.
3. Update every value in `config/leaf/release.pins` together, then run
   `./dot leaf --apply --force` on each machine (it backs up the old binary).
   On the Mac, Leaf refreshes its own Rex plugin and block the next time it
   runs. Diff `integrations/pi/leaf-margin.ts` between the tags and carry any
   change to the tools into `templates/leaf/leaf-review-tools.ts`.
4. On each machine with the Pi integration, run `./dot leaf pi --check`. When
   the new release changes a skill's text, the installed skills (the dotfiles'
   copies) show as `differs`, and plain `--apply` refuses them. Review the
   difference (`./dot leaf pi` lists the files; `leaf agent skill <name>`
   prints the new text), then run `./dot leaf pi --apply --force`, which backs
   up the old skills and writes the new ones.

## Verification

```sh
bash scripts/tests/leaf.test.sh          # fixture releases over file://; stub uname/id/rex
bash scripts/tests/leaf-pi.test.sh       # ./dot leaf pi: fixture leaf, temp HOME, links, backups
node scripts/tests/leaf-pi-extension.test.mjs  # when the tools register; definitions match upstream
python3 scripts/tests/rex-config.test.py # Leaf block kept, clean, malformed = drift (Mac + Rex)
./dot leaf --check
./dot leaf pi --check
./dot rex config --check
```
