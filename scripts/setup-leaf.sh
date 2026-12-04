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
#          `command -v leaf` on a remote host and, when that misses, builds Leaf
#          with `cargo install leaf-reader`. As root, --apply links
#          /usr/local/bin/leaf to ~/.local/bin/leaf; otherwise it says how.
#   macOS: --apply runs `leaf rex install` (Leaf's block in the Rex config,
#          kept by ./dot rex config) only when that block is absent.
#
# Checks are read-only and never run leaf. Nothing here runs `leaf agent
# setup`, which edits other agents' hook configs.
#
# Exit codes: 0 ok; 1 problem (differs, failed, refused); 2 usage;
# 3 (--check only) leaf is not installed.
#
# DOTFILES_LEAF_LINK_DIR (default /usr/local/bin) and DOTFILES_LEAF_DEFAULT_PATH
# (default: Debian/Ubuntu's PATH for root, without games or snap) exist for the
# tests.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PINS="$ROOT/config/leaf/release.pins"
LINK_DIR="${DOTFILES_LEAF_LINK_DIR:-/usr/local/bin}"
DEFAULT_PATH="${DOTFILES_LEAF_DEFAULT_PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"
REX_CONFIG_FILE="${REX_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/rex/init.lua}"
LEAF_BEGIN='-- >>> leaf >>>'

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

# resolve <path>: the physical path, following symlinks (no readlink -f on macOS).
resolve() {
  local p="$1" link dir
  while [ -L "$p" ]; do
    link="$(readlink "$p")"
    case "$link" in /*) p="$link" ;; *) p="$(dirname "$p")/$link" ;; esac
  done
  dir="$(cd -P "$(dirname "$p")" 2>/dev/null && pwd -P)" || return 1
  printf '%s/%s' "$dir" "$(basename "$p")"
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
    onpath="$(command -v leaf 2>/dev/null || true)"
    if [ -n "$onpath" ] && [ "$(resolve "$onpath" || true)" != "$(resolve "$DST" || true)" ]; then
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

# ------------------------------------------------- Linux: the default PATH
# default_path_leaf: the first leaf (file or symlink, even a dangling one) in
# the default PATH, or nothing.
default_path_leaf() {
  local dir rest="$DEFAULT_PATH:"
  while [ -n "$rest" ]; do
    dir="${rest%%:*}" rest="${rest#*:}"
    [ -n "$dir" ] || continue
    if [ -e "$dir/leaf" ] || [ -L "$dir/leaf" ]; then printf '%s/leaf' "$dir"; return 0; fi
  done
}

linux_path_step() {
  local found link="$LINK_DIR/leaf" hint
  hint="Leaf's Rex plugin would fall back to cargo install leaf-reader (a Rust build) on this host"
  found="$(default_path_leaf)"
  if [ -n "$found" ]; then
    if [ "$(resolve "$found" || true)" = "$(resolve "$DST" || true)" ]; then
      say "leaf resolves on the default PATH via $found."
      return 0
    fi
    say "$found is first on the default PATH but is not $DST; remove it or link it to $DST (not touching it)" >&2
    [ "$MODE" = --dry-run ] && return 0
    return 1
  fi
  if [ "$(id -u)" = 0 ]; then
    case "$MODE" in
      --check) say "leaf is not on the default PATH ($DEFAULT_PATH); $hint. ./dot leaf --apply links $link" >&2; return 1 ;;
      --dry-run) say "would link $link -> $DST (default PATH)"; return 0 ;;
    esac
    mkdir -p "$LINK_DIR" || die "couldn't create $LINK_DIR"
    # ln -s without -f fails if anything appeared at $link, so nothing is overwritten.
    ln -s "$DST" "$link" || die "couldn't link $link -> $DST"
    say "linked $link -> $DST so leaf resolves on the default PATH."
    return 0
  fi
  case "$MODE" in
    --dry-run) say "can't link $link as a non-root user; --apply will ask you to run: sudo ln -s $DST $link"; return 0 ;;
    --check) say "leaf is not on the default PATH ($DEFAULT_PATH); $hint. Run: sudo ln -s $DST $link" >&2; return 1 ;;
  esac
  say "leaf is not on the default PATH and this is not root, so $link was not made; $hint. Run: sudo ln -s $DST $link" >&2
  return 1
}

# ----------------------------------------------- macOS: Rex command palette
rex_cli() {
  local bundled="$HOME/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"
  if [ -n "${REX_BIN:-}" ]; then [ -x "$REX_BIN" ] && printf '%s' "$REX_BIN"; return 0; fi
  if command -v rex >/dev/null 2>&1; then command -v rex; return 0; fi
  if [ -n "${REX_BIN_DIR:-}" ] && [ -x "$REX_BIN_DIR/rex" ]; then printf '%s' "$REX_BIN_DIR/rex"; return 0; fi
  if [ -x "$bundled" ]; then printf '%s' "$bundled"; fi
}

mac_rex_step() {
  local config="$REX_CONFIG_FILE" rex
  if [ -L "$config" ]; then
    say "$config is a symlink; not adding Leaf's block through it (./dot rex config refuses it too)" >&2
    [ "$MODE" = --dry-run ] && return 0
    return 1
  fi
  if [ -f "$config" ] && grep -Fq -- "$LEAF_BEGIN" "$config"; then
    say "Leaf's Rex block is already in $config; ./dot rex config keeps it."
    return 0
  fi
  if [ ! -f "$config" ]; then
    say "Rex palette: $config doesn't exist yet; run ./dot rex config --apply, then ./dot leaf --apply."
    return 0
  fi
  if [ "$MODE" = --check ]; then
    say "Rex palette: Leaf's block is not in $config (./dot leaf --apply runs leaf rex install)."
    return 0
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
