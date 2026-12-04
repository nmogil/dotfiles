#!/usr/bin/env bash
# setup-leaf.sh — install/check Leaf, a terminal document and diff reader with
# a Rex command-palette plugin (https://github.com/DeepanshuMishraa/leaf, MIT).
# See docs/leaf.md.
#
#   Both platforms: the release pinned in config/leaf/release.pins (macOS
#          Apple Silicon, Linux x86_64), archive and binary checksum-verified,
#          installed to ~/.local/bin/leaf. Not Homebrew: Homebrew refuses
#          third-party-tap installs on these Macs while their command line
#          tools are out of date.
#   Linux: `leaf` must also resolve on the default PATH. Leaf's Rex plugin runs
#          `sh -c 'command -v leaf'` on a remote host and, when that misses,
#          builds Leaf with `cargo install leaf-reader`. Only as root, --apply
#          makes /usr/local/bin/leaf a direct link to ~/.local/bin/leaf, and
#          only when every path involved is root-owned and writable by root
#          alone (see leaf_accepted). Other users get ~/.local/bin only.
#   macOS: --apply runs `leaf rex install` (Leaf's block in the Rex config,
#          kept by ./dot rex config) only when there is no Leaf marker at all
#          (scripts/lib/leaf-rex-block.pl decides) and every path Leaf writes
#          is a plain file or directory.
#
# Checks are read-only and never run leaf. Nothing here runs `leaf agent
# setup`, which edits other agents' hook configs.
#
# Exit codes: 0 ok; 1 problem (differs, failed, refused); 2 usage;
# 3 (--check only) leaf is not installed.
#
# DOTFILES_LEAF_LINK_DIR (default /usr/local/bin), DOTFILES_LEAF_DEFAULT_PATH
# (default: Debian/Ubuntu's PATH for root, without games or snap) and
# DOTFILES_LEAF_TRUSTED_UID (an owner trusted like root; unset by default)
# exist for the tests.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PINS="$ROOT/config/leaf/release.pins"
LINK_DIR="${DOTFILES_LEAF_LINK_DIR:-/usr/local/bin}"
LINK="$LINK_DIR/leaf"
DEFAULT_PATH="${DOTFILES_LEAF_DEFAULT_PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"
TRUSTED_UIDS="0${DOTFILES_LEAF_TRUSTED_UID:+ $DOTFILES_LEAF_TRUSTED_UID}"
REX_CONFIG_FILE="${REX_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/rex/init.lua}"
LEAF_LIB="$ROOT/scripts/lib/leaf-rex-block.pl"

usage() {
  cat <<'EOF'
usage: ./dot leaf [--dry-run | --check | --apply [--force]]
  --dry-run       report what --apply would do (default; changes nothing)
  --check         exit 0 if installed as expected, 3 if not installed, 1 otherwise
  --apply         install the pinned leaf to ~/.local/bin if missing; then on Linux
                  link it onto the default PATH (root only), on macOS add Leaf to
                  Rex's command palette (leaf rex install) if its block is absent
  --apply --force back up a differing ~/.local/bin/leaf, then install the pin
EOF
}

MODE=--dry-run FORCE=0
case "$#:${1:-}:${2:-}" in
  0::) ;;
  1:--dry-run:|1:--check:|1:--apply:) MODE="$1" ;;
  2:--apply:--force) MODE=--apply FORCE=1 ;;
  1:-h:|1:--help:) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

say() { printf '%s\n' "$*"; }
die() { printf 'leaf: %s\n' "$*" >&2; exit 1; }

# Temporary paths, removed on every exit.
WORK="" STAGE=""
cleanup() {
  if [ -n "$STAGE" ]; then rm -f -- "$STAGE"; fi
  if [ -n "$WORK" ]; then rm -rf -- "$WORK"; fi
}
trap cleanup EXIT

# pin <KEY>: the value of KEY=value in release.pins. Read as data, never sourced.
pin() {
  local value
  [ -f "$PINS" ] || die "missing $PINS"
  value="$(sed -n "s/^$1=//p" "$PINS" | tail -n 1)"
  [ -n "$value" ] || die "$1 is missing from $PINS"
  printf '%s' "$value"
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum -- "$1"; else shasum -a 256 -- "$1"; fi | cut -d' ' -f1
}

# dst_state: sets STATE to missing|match|noexec|differs and DST_SHA; dies on a
# symlink or a non-regular file. Never runs the file.
dst_state() {
  DST_SHA=""
  if [ -L "$DST" ]; then
    die "$DST is a symlink; not touching it. Remove it and rerun."
  elif [ ! -e "$DST" ]; then
    STATE=missing; return 0
  elif [ ! -f "$DST" ]; then
    die "$DST is not a regular file; not touching it."
  fi
  DST_SHA="$(sha256_of "$DST")"
  if [ "$DST_SHA" != "$BINARY_SHA" ]; then STATE=differs
  elif [ -x "$DST" ]; then STATE=match
  else STATE=noexec
  fi
}

# --------------------------------------------------------------- the binary
# binary_step: check or install ~/.local/bin/leaf. Returns 3 from --check when
# it is missing; dies when --apply can't install it.
binary_step() {
  local url archive archive_sha member got decided before backup onpath
  VERSION="$(pin LEAF_VERSION)"
  url="$(pin LEAF_RELEASE_URL)"
  archive="$(pin "LEAF_${PLATFORM}_ARCHIVE")"
  archive_sha="$(pin "LEAF_${PLATFORM}_ARCHIVE_SHA256")"
  BINARY_SHA="$(pin "LEAF_${PLATFORM}_BINARY_SHA256")"
  printf '%s\n' "$VERSION" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' || die "bad LEAF_VERSION in $PINS"
  printf '%s\n' "$archive_sha" | grep -Eqx '[0-9a-f]{64}' || die "bad LEAF_${PLATFORM}_ARCHIVE_SHA256 in $PINS"
  printf '%s\n' "$BINARY_SHA" | grep -Eqx '[0-9a-f]{64}' || die "bad LEAF_${PLATFORM}_BINARY_SHA256 in $PINS"
  [ "$archive" = "leaf-$TRIPLE.tar.gz" ] || die "bad LEAF_${PLATFORM}_ARCHIVE in $PINS (expected leaf-$TRIPLE.tar.gz)"
  printf '%s\n' "$url" | grep -Eqx '(https://[A-Za-z0-9./_-]+|file:///[A-Za-z0-9./_-]+)' || die "bad LEAF_RELEASE_URL in $PINS"

  BIN_DIR="$HOME/.local/bin"
  DST="$BIN_DIR/leaf"
  dst_state

  if [ "$MODE" = --check ]; then
    case "$STATE" in
      missing) say "leaf is not installed at $DST (./dot leaf --apply)"; return 3 ;;
      differs) say "leaf at $DST differs from the pinned $VERSION build; see docs/leaf.md" >&2; return 1 ;;
      noexec) say "leaf at $DST matches the pin but is not executable (./dot leaf --apply)" >&2; return 1 ;;
    esac
    onpath="$(leaf_lookup "$PATH")"
    if [ -n "$onpath" ] && ! leaf_accepted "$onpath"; then
      say "leaf at $onpath shadows $DST on PATH; remove it or fix PATH" >&2
      return 1
    fi
    say "leaf at $DST matches the pinned $VERSION build."
    return 0
  fi

  case "$MODE:$STATE" in
    *:match) say "leaf $VERSION already installed at $DST (matches the pin)."; return 0 ;;
    --dry-run:missing) say "would install leaf $VERSION to $DST from $url/$archive (sha256-verified)"; return 0 ;;
    --dry-run:noexec) say "would restore the execute bit on $DST (it matches the pin)"; return 0 ;;
    --dry-run:differs)
      say "$DST differs from the pinned $VERSION build; --apply leaves it alone (--apply --force backs it up and installs the pin)"
      return 0 ;;
    --apply:noexec)
      chmod u+x "$DST" || die "couldn't make $DST executable"
      say "restored the execute bit on $DST (matches the pinned $VERSION build)."
      STATE=match
      return 0 ;;
    --apply:differs)
      [ "$FORCE" = 1 ] || die "$DST differs from the pinned $VERSION build; review it, then rerun with --apply --force (backs it up)" ;;
  esac
  decided="$STATE" before="$DST_SHA"

  # Download and verify everything before touching the destination.
  WORK="$(mktemp -d)" || die "couldn't make a temporary directory"
  curl -fsSL --proto '=https,file' --retry 2 -o "$WORK/$archive" "$url/$archive" || die "could not download $url/$archive"
  got="$(sha256_of "$WORK/$archive")"
  [ "$got" = "$archive_sha" ] || die "checksum mismatch for $archive (got $got); nothing installed"
  member=leaf
  mkdir "$WORK/x" || die "couldn't make a temporary directory"
  tar -xzf "$WORK/$archive" -C "$WORK/x" "$member" || die "$archive has no $member"
  [ -f "$WORK/x/$member" ] && [ ! -L "$WORK/x/$member" ] || die "$member in $archive is not a regular file"
  got="$(sha256_of "$WORK/x/$member")"
  [ "$got" = "$BINARY_SHA" ] || die "binary checksum mismatch for $member (got $got); nothing installed"

  # The destination must still be what we decided on before the download.
  dst_state
  if [ "$STATE" != "$decided" ] || [ "$DST_SHA" != "$before" ]; then
    die "$DST changed while the release downloaded; nothing installed. Rerun to review it."
  fi
  mkdir -p "$BIN_DIR" || die "couldn't create $BIN_DIR"
  if [ "$decided" = differs ]; then
    backup="$HOME/.local/state/dotfiles/leaf-backups/$(date +%Y%m%d-%H%M%S)-$$"
    mkdir -p "$backup" || die "couldn't create $backup; nothing installed"
    cp -p "$DST" "$backup/leaf" || die "couldn't back up $DST; nothing installed"
    [ "$(sha256_of "$backup/leaf")" = "$before" ] || die "the backup of $DST doesn't match it; nothing installed"
    say "backed up the previous $DST to $backup/leaf"
  fi
  STAGE="$(mktemp "$BIN_DIR/.leaf.XXXXXX")" || { STAGE=""; die "couldn't write to $BIN_DIR; nothing installed"; }
  cp "$WORK/x/$member" "$STAGE" || die "couldn't stage the new binary; nothing installed"
  chmod 755 "$STAGE" || die "couldn't make the staged binary executable; nothing installed"
  [ "$(sha256_of "$STAGE")" = "$BINARY_SHA" ] || die "the staged binary doesn't match the pin; nothing installed"

  if [ "$decided" = missing ]; then
    # link(2) fails if anything exists at DST, so nothing is ever overwritten.
    link "$STAGE" "$DST" 2>/dev/null || die "$DST appeared while installing; it was not overwritten"
    rm -f -- "$STAGE"
  else
    dst_state
    [ "$STATE" = differs ] && [ "$DST_SHA" = "$before" ] || die "$DST changed while installing; nothing replaced"
    # rename(2) replaces exactly DST: it never writes into a directory or through a link.
    perl -e 'rename($ARGV[0], $ARGV[1]) or die "$!\n"' "$STAGE" "$DST" || die "couldn't replace $DST"
  fi
  STAGE=""
  STATE=match
  say "installed leaf $VERSION at $DST"
  case ":$PATH:" in *":$BIN_DIR:"*) ;; *) say "note: $BIN_DIR is not on this shell's PATH (.zshrc adds it)" ;; esac
}

# ------------------------------------- which leaf a lookup finds, and is it ours
# leaf_lookup <PATH>: what Leaf's remote bootstrap would run with that PATH:
# `command -v leaf` in sh, which skips directories, dangling links and cycles.
leaf_lookup() {
  env -i PATH="$1" /bin/sh -c 'command -v leaf' 2>/dev/null || true
}

# root_only <absolute path>: it and every directory above it are owned by a
# trusted uid (root), writable by no one else, and not links.
# shellcheck disable=SC2016
ROOT_ONLY_PERL='
use strict; use warnings; use File::Basename qw(dirname);
my ($p, @uids) = @ARGV;
my %trusted = map { $_ => 1 } @uids;
exit 1 unless $p =~ m{^/};
while (1) {
  my @st = lstat($p) or exit 1;
  exit 1 if -l _ || !$trusted{$st[4]} || ($st[2] & 022);
  last if $p eq "/";
  $p = dirname($p);
}
exit 0;
'
root_only() {
  # shellcheck disable=SC2086
  perl -e "$ROOT_ONLY_PERL" "$1" $TRUSTED_UIDS
}

# leaf_accepted <path>: the one rule for "this leaf is ours", used for both the
# PATH shadow check and root's default PATH. Either the path is ~/.local/bin/leaf
# itself (not a link), or, on Linux, it is /usr/local/bin/leaf as a direct link
# whose text is exactly ~/.local/bin/leaf's absolute path, to a regular file
# matching the pin, with the link's directory and the target root-only.
leaf_accepted() {
  local found="$1"
  if [ ! -L "$found" ] && [ "$found" -ef "$DST" ]; then return 0; fi
  [ "$PLATFORM" = LINUX_X86_64 ] && [ "$found" = "$LINK" ] && [ -L "$LINK" ] \
    && [ "$(readlink "$LINK")" = "$DST" ] && [ -f "$DST" ] && [ ! -L "$DST" ] \
    && [ "$(sha256_of "$DST")" = "$BINARY_SHA" ] && root_only "$DST" && root_only "$LINK_DIR"
}

# ------------------------------------------------- Linux: the default PATH
linux_path_step() {
  local found hint
  hint="Leaf's Rex plugin would fall back to cargo install leaf-reader (a Rust build) on this host"
  if [ "$(id -u)" != 0 ]; then
    say "note: not root, so nothing was put on the default PATH. Rex remote panes on this host need leaf on the default PATH; otherwise $hint."
    return 0
  fi
  found="$(leaf_lookup "$DEFAULT_PATH")"
  if [ -n "$found" ]; then
    if leaf_accepted "$found"; then
      say "leaf resolves on the default PATH via $found -> $DST."
      return 0
    fi
    say "$found is first on the default PATH but is not a direct link to $DST (exact absolute link text; root-owned, root-only paths; the pinned build); not touching it" >&2
    [ "$MODE" = --dry-run ] && return 0
    return 1
  fi
  if [ "$MODE" = --check ]; then
    say "leaf is not on the default PATH ($DEFAULT_PATH); $hint. ./dot leaf --apply links $LINK" >&2
    return 1
  fi
  if [ "$MODE" = --dry-run ] && [ ! -e "$DST" ]; then
    say "would link $LINK -> $DST once it is installed, if it and $LINK_DIR are root-owned and writable by root alone"
    return 0
  fi
  if ! root_only "$DST" || ! root_only "$LINK_DIR"; then
    say "$DST or $LINK_DIR (or a directory above one) is not root-owned, is writable by others, or is a link; not linking leaf onto root's default PATH" >&2
    [ "$MODE" = --dry-run ] && return 0
    return 1
  fi
  if [ "$MODE" = --dry-run ]; then
    say "would link $LINK -> $DST (default PATH)"
    return 0
  fi
  # symlink(2) fails if anything is at $LINK, even a directory or a broken link,
  # so nothing is overwritten and no link lands inside a directory.
  perl -e 'symlink($ARGV[0], $ARGV[1]) or die "$!\n"' "$DST" "$LINK" \
    || die "couldn't link $LINK -> $DST (something is already there; not touching it)"
  found="$(leaf_lookup "$DEFAULT_PATH")"
  if [ -z "$found" ] || ! leaf_accepted "$found"; then
    say "linked $LINK -> $DST, but leaf still doesn't resolve to it on the default PATH (found: ${found:-nothing}); check $DEFAULT_PATH" >&2
    return 1
  fi
  say "linked $LINK -> $DST so leaf resolves on the default PATH."
}

# ----------------------------------------------- macOS: Rex command palette
rex_cli() {
  local bundled="$HOME/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"
  if [ -n "${REX_BIN:-}" ]; then [ -x "$REX_BIN" ] && printf '%s' "$REX_BIN"; return 0; fi
  if command -v rex >/dev/null 2>&1; then command -v rex; return 0; fi
  if [ -n "${REX_BIN_DIR:-}" ] && [ -x "$REX_BIN_DIR/rex" ]; then printf '%s' "$REX_BIN_DIR/rex"; return 0; fi
  if [ -x "$bundled" ]; then printf '%s' "$bundled"; fi
}

# nlink <path>: its hard link count, without following a link.
nlink() { perl -e 'my @st = lstat($ARGV[0]) or exit 1; print $st[3]' "$1"; }

# leaf_write_problem <config> <plugin>: the first reason `leaf rex install`
# must not write these paths, or nothing. Leaf writes them with plain writes
# that follow links and creates missing directories.
leaf_write_problem() {
  local config="$1" plugin="$2" dir p
  dir="$(dirname "$config")"
  if [ -L "$dir" ] || [ ! -d "$dir" ]; then echo "$dir is a symlink or not a directory"; return; fi
  for p in "$dir/plugins" "$dir/plugins/leaf"; do
    if [ -L "$p" ]; then echo "$p is a symlink"; return; fi
    if [ -e "$p" ] && [ ! -d "$p" ]; then echo "$p is not a directory"; return; fi
  done
  for p in "$config" "$plugin"; do
    [ -e "$p" ] || [ -L "$p" ] || continue
    if [ -L "$p" ]; then echo "$p is a symlink"; return; fi
    if [ ! -f "$p" ]; then echo "$p is not a regular file"; return; fi
    if [ "$(nlink "$p")" != 1 ]; then echo "$p has other hard links"; return; fi
  done
}

mac_rex_step() {
  local config="$REX_CONFIG_FILE" plugin rex class=0 problem=""
  plugin="$(dirname "$config")/plugins/leaf/init.lua"
  if [ -L "$config" ]; then
    say "$config is a symlink; not adding Leaf's block through it (./dot rex config refuses it too)" >&2
    [ "$MODE" = --dry-run ] && return 0
    return 1
  fi
  if [ ! -e "$config" ]; then
    say "Rex palette: $config doesn't exist yet; run ./dot rex config --apply, then ./dot leaf --apply."
    return 0
  fi
  if [ ! -f "$config" ]; then
    say "Rex palette: $config is not a regular file; not reading it or running leaf rex install." >&2
    [ "$MODE" = --dry-run ] && return 0
    return 1
  fi
  perl "$LEAF_LIB" classify "$config" "$(dirname "$config")" "$HOME" >/dev/null 2>&1 || class=$?
  case "$class" in
    0) say "Leaf's Rex block is already in $config; ./dot rex config keeps it."; return 0 ;;
    10) ;;
    11) problem="Leaf's block in $config is malformed (not exactly what leaf rex install writes here, once, at the end); fix it with ./dot rex config (see docs/leaf.md)" ;;
    12) problem="$config is not valid UTF-8 (Leaf would read it as empty and overwrite it)" ;;
    *) problem="can't read $config" ;;
  esac
  if [ -z "$problem" ] && [ "$MODE" = --check ]; then
    say "Rex palette: Leaf's block is not in $config (./dot leaf --apply runs leaf rex install)."
    return 0
  fi
  [ -n "$problem" ] || problem="$(leaf_write_problem "$config" "$plugin")"
  if [ -n "$problem" ]; then
    say "Rex palette: $problem; not running leaf rex install." >&2
    [ "$MODE" = --dry-run ] && return 0
    return 1
  fi
  rex="$(rex_cli)"
  if [ -z "$rex" ]; then
    say "Rex palette: Rex is not installed; skipped leaf rex install."
    return 0
  fi
  if [ "$MODE" = --dry-run ]; then
    say "would run $DST rex install (adds Leaf's block to $config, then rex config reload)"
    return 0
  fi
  LEAF_REX="$rex" "$DST" rex install || { say "leaf rex install failed; $config is as Leaf left it (it restores it on a failed check)" >&2; return 1; }
  say "ran $DST rex install: Leaf's block is now in $config."
}

case "$(uname -s):$(uname -m)" in
  Darwin:arm64) PLATFORM=DARWIN_ARM64 TRIPLE=aarch64-apple-darwin ;;
  Linux:x86_64) PLATFORM=LINUX_X86_64 TRIPLE=x86_64-unknown-linux-gnu ;;
  Darwin:*) die "no pinned leaf build for macOS $(uname -m) (release.pins pins Apple Silicon)" ;;
  Linux:*) die "no pinned leaf build for Linux $(uname -m) (release.pins pins x86_64)" ;;
  *) die "unsupported OS $(uname -s)" ;;
esac

rc=0
binary_step || rc=$?
[ "$rc" = 0 ] || exit "$rc"
case "$PLATFORM" in
  LINUX_X86_64) linux_path_step || rc=$? ;;
  DARWIN_ARM64) mac_rex_step || rc=$? ;;
esac
exit "$rc"
