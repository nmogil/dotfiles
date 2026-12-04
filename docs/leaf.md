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
`~/.local/bin/leaf` on PATH. `release.pins` is read as data, never sourced.
Checks never run the binary.

The release has no GitHub attestation, so the pins are the trust anchor. The
archive checksums match the release's `SHA256SUMS` and upstream's Homebrew
formula; the binary checksums are of the `leaf` file inside each archive.

### macOS: Rex's command palette

After the binary step, `--apply` runs `~/.local/bin/leaf rex install` only
when Leaf's block is absent from the Rex config (`$REX_CONFIG`, or
`${XDG_CONFIG_HOME:-~/.config}/rex/init.lua`), and prints what it did. That
command writes the plugin to `~/.config/rex/plugins/leaf/init.lua`, appends a
block to `init.lua`, checks the config, and runs `rex config reload`. It is
skipped, with a message, when Rex isn't installed, when `init.lua` doesn't
exist yet (run `./dot rex config --apply` first), or when `init.lua` is a
symlink. `--check` reports whether the block is there but doesn't fail
without it. The Rex CLI is the one the dotfiles find (`REX_BIN`, PATH,
`REX_BIN_DIR`, or the bundled one), passed to Leaf as `LEAF_REX`.

The installer never runs `leaf agent setup`: it also edits Claude Code,
Codex, and Cursor hooks.

### Linux: the default PATH

The palette always runs on the Mac. For a session on a remote host, its
actions open a pane on that host, and the pane runs that host's `leaf`
through a small `sh` script: `command -v leaf`, and when that misses,
`cargo install leaf-reader`, a full Rust build. That build must never run on
the VPS, and root's PATH there does not include `~/.local/bin`.

So on Linux the first `leaf` on the default PATH
(`/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`) must resolve
to `~/.local/bin/leaf`:

- As root, `--apply` makes `/usr/local/bin/leaf` a symlink to
  `~/.local/bin/leaf` when no `leaf` is on the default PATH. It never
  replaces anything already there.
- As another user, `--apply` installs the binary, then fails with the
  `sudo ln -s …` command to run.
- A `leaf` on the default PATH that isn't ours is reported and left alone.
- `--check` fails when `leaf` doesn't resolve on the default PATH.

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
- Only that exact shape qualifies, once, at the very end of the file. A stray,
  repeated, or unterminated marker, an extra or missing line, a carriage
  return (Lua ends a comment there too), or anything after the block counts
  as drift. `--force` then replaces the whole file, block included, after
  backing it up; run `./dot leaf --apply` afterwards to add the block again.
- If a new Leaf release changes the block's shape, the config shows as drift
  until `scripts/setup-rex-config.sh` learns the new shape.

The plugin file under `plugins/leaf/` isn't managed by the dotfiles; it is
left alone like any other unrelated file.

## `./dot update` and doctor

`./dot update` runs `./dot leaf --check` and nothing else: a match is ✓,
not installed is a skip, and anything else is a warning. It never installs
or replaces Leaf and never runs `leaf rex install`. `./dot doctor` reports
the same check where Rex or Leaf is present.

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
   runs.

## Verification

```sh
bash scripts/tests/leaf.test.sh          # fixture releases over file://; stub uname/id/rex
python3 scripts/tests/rex-config.test.py # Leaf block kept, clean, malformed = drift (Mac + Rex)
./dot leaf --check
./dot rex config --check
```
