#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT/config/rex"
CONFIG="${REX_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/rex/init.lua}"
DEST="$(dirname "$CONFIG")"
CONFIG_NAME="$(basename "$CONFIG")"
MODE=dry-run
FORCE=0
for arg in "$@"; do
  case "$arg" in
    --apply) MODE=apply ;;
    --check) MODE=check ;;
    --dry-run) MODE=dry-run ;;
    --force) FORCE=1 ;;
    -h|--help)
      echo 'Usage: ./dot rex config [--dry-run|--apply|--check] [--force]'
      echo 'Dry-run is the default. --force backs up differing files before replacing them.'
      echo 'Run rex config reload after applying. Existing unrelated files are left alone.'
      echo 'Also installs a private overlay (DOTFILES_REX_OVERLAY_DIR, default: rex/ beside'
      echo 'DOTFILES_PI_SCAFFOLD_DIR) when it exists; init.lua loads it if present.'
      exit 0 ;;
    *) echo "setup-rex-config: unknown argument: $arg" >&2; exit 2 ;;
  esac
done

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

LEAF_LIB="$ROOT/scripts/lib/leaf-rex-block.pl"
STAGE='' PARTIAL='' LEAF_MERGED='' LIVE_SNAPSHOT=''
cleanup() {
  [ -z "$STAGE" ] || rm -rf "$STAGE"
  [ -z "$PARTIAL" ] || rm -f "$PARTIAL"
  [ -z "$LEAF_MERGED" ] || rm -f "$LEAF_MERGED"
  [ -z "$LIVE_SNAPSHOT" ] || rm -f "$LIVE_SNAPSHOT"
}
trap cleanup EXIT

case "$(lower "$CONFIG_NAME")" in
  transfer-targets.json)
    echo "REX_CONFIG must not be named transfer-targets.json (machine-local allowlist): $CONFIG" >&2
    exit 1 ;;
esac

rels=("$CONFIG_NAME")
srcs=("$SOURCE/init.lua")
for relative in rex-image-paste/init.lua rex-image-paste/LICENSE \
    rex-image-paste/UPSTREAM.md rex-image-paste/checksums.sha256 \
    rex-image-paste/test/e2e.lua; do
  rels+=("$relative"); srcs+=("$SOURCE/$relative")
done

# shellcheck source=lib/local-env.sh
. "$ROOT/scripts/lib/local-env.sh"
load_local_env || true
OVERLAY="${DOTFILES_REX_OVERLAY_DIR:-}"
if [ -z "$OVERLAY" ] && [ -n "${DOTFILES_PI_SCAFFOLD_DIR:-}" ]; then
  OVERLAY="$(dirname "$DOTFILES_PI_SCAFFOLD_DIR")/rex"
fi
while [ "${#OVERLAY}" -gt 1 ] && [ "${OVERLAY%/}" != "$OVERLAY" ]; do OVERLAY="${OVERLAY%/}"; done
config_folded="$(lower "$CONFIG_NAME")"
if [ -n "$OVERLAY" ] && [ -e "$OVERLAY" ]; then
  [ -d "$OVERLAY" ] && [ ! -L "$OVERLAY" ] || { echo "Overlay is not a real directory: $OVERLAY" >&2; exit 1; }
  if [ -n "$(find "$OVERLAY" -type l -print -quit)" ]; then
    echo "Refusing symlinks inside the overlay: $OVERLAY" >&2; exit 1
  fi
  overlay_count=0
  while IFS= read -r -d '' path; do
    relative="${path#"$OVERLAY"/}"
    case "$relative" in
      README.md|*.example.json) continue ;;  # documentation/templates, not config
      /*|*..*|*[!A-Za-z0-9._/-]*) echo "Unsafe overlay path: $relative" >&2; exit 1 ;;
    esac
    folded="$(lower "$relative")"
    case "/$folded" in
      */transfer-targets.json)  # per-machine allowlist: never installed or overwritten
        echo "Overlay must not contain machine-local config: $relative" >&2; exit 1 ;;
    esac
    case "$folded" in
      init.lua|rex-image-paste|rex-image-paste/*|"$config_folded")
        echo "Overlay file would replace public config: $relative" >&2; exit 1 ;;
    esac
    rels+=("$relative"); srcs+=("$path"); overlay_count=$((overlay_count + 1))
  done < <(find "$OVERLAY" -type f -print0 | sort -z)
  printf 'Private overlay: %s (%s files)\n' "$OVERLAY" "$overlay_count"
fi

folded_rels=()
for relative in "${rels[@]}"; do folded_rels+=("$(lower "$relative")"); done
count="${#rels[@]}"
i=0
while [ "$i" -lt "$count" ]; do
  j=$((i + 1))
  while [ "$j" -lt "$count" ]; do
    a="${folded_rels[$i]}"; b="${folded_rels[$j]}"
    if [ "$a" = "$b" ]; then
      echo "Two files map to the same destination: ${rels[$i]} and ${rels[$j]}" >&2; exit 1
    fi
    case "$b" in "$a"/*) echo "File/directory conflict: ${rels[$i]} and ${rels[$j]}" >&2; exit 1 ;; esac
    case "$a" in "$b"/*) echo "File/directory conflict: ${rels[$i]} and ${rels[$j]}" >&2; exit 1 ;; esac
    j=$((j + 1))
  done
  i=$((i + 1))
done

(cd "$SOURCE/rex-image-paste" && shasum -a 256 --check checksums.sha256)
for relative in "${rels[@]}"; do
  directory="$(dirname "$DEST/$relative")"
  while :; do
    [ ! -L "$directory" ] || { echo "Refusing symlink directory: $directory" >&2; exit 1; }
    if [ -e "$directory" ] && [ ! -d "$directory" ]; then
      echo "Not a directory: $directory (needed for $relative)" >&2; exit 1
    fi
    [ "$directory" != "$DEST" ] && [ "$directory" != "/" ] && [ "$directory" != "." ] || break
    directory="$(dirname "$directory")"
  done
done
config_target="$DEST/$CONFIG_NAME"
REPO_INIT="${srcs[0]}"
LIVE_EXISTED=0
leaf_source="$config_target"
if [ "$MODE" = apply ]; then
  LIVE_SNAPSHOT="$(mktemp "${TMPDIR:-/tmp}/rex-config-live.XXXXXX")"
  leaf_source="$LIVE_SNAPSHOT"
  if [ -f "$config_target" ] && [ ! -L "$config_target" ]; then
    cp "$config_target" "$LIVE_SNAPSHOT"
    LIVE_EXISTED=1
  fi
fi
live_unchanged() {
  if [ "$LIVE_EXISTED" = 1 ]; then
    [ -f "$config_target" ] && [ ! -L "$config_target" ] && cmp -s "$LIVE_SNAPSHOT" "$config_target"
  else
    [ ! -e "$config_target" ] && [ ! -L "$config_target" ]
  fi
}

LEAF_BLOCK=0
if { [ "$MODE" = apply ] && [ "$LIVE_EXISTED" = 1 ]; } \
  || { [ "$MODE" != apply ] && [ -f "$config_target" ] && [ ! -L "$config_target" ]; }; then
  leaf_rc=0
  perl "$LEAF_LIB" classify "$leaf_source" "$DEST" "$HOME" >/dev/null || leaf_rc=$?
  case "$leaf_rc" in
    0) LEAF_BLOCK=1
       printf 'Leaf block in %s: machine-local; kept, not compared or validated\n' "$config_target" ;;
    10|12) ;;
    11) printf 'Leaf block in %s is not exactly what leaf rex install writes here (once, at the end); it counts as drift\n' "$config_target" ;;
    *) echo "Cannot read $config_target" >&2; exit 1 ;;
  esac
fi
if [ "$LEAF_BLOCK" = 1 ] && [ "$MODE" = apply ]; then
  LEAF_MERGED="$(mktemp "${TMPDIR:-/tmp}/rex-config-leaf.XXXXXX")"
  cp -p "$REPO_INIT" "$LEAF_MERGED"  # installed with the public file's mode
  perl "$LEAF_LIB" merge "$LIVE_SNAPSHOT" "$DEST" "$HOME" "$REPO_INIT" > "$LEAF_MERGED"
  srcs[0]="$LEAF_MERGED"
fi
matches_source() {
  if [ "$1" = 0 ] && [ "$MODE" = apply ]; then
    [ "$LIVE_EXISTED" = 1 ] && cmp -s "${srcs[0]}" "$LIVE_SNAPSHOT"
  elif [ "$1" = 0 ] && [ "$LEAF_BLOCK" = 1 ]; then
    perl "$LEAF_LIB" merge "$2" "$DEST" "$HOME" "$REPO_INIT" | cmp -s - "$2"
  else
    cmp -s "${srcs[$1]}" "$2"
  fi
}
changes=()
change_sources=()
for i in "${!rels[@]}"; do
  relative="${rels[$i]}"
  target="$DEST/$relative"
  [ ! -L "$target" ] || { echo "Refusing symlink file: $target" >&2; exit 1; }
  if [ -e "$target" ] && [ ! -f "$target" ]; then
    echo "Not a regular file: $target" >&2; exit 1
  fi
  if [ ! -f "$target" ] || ! matches_source "$i" "$target"; then
    change_sources+=("${srcs[$i]}")
    changes+=("$relative")
    if [ "$MODE" = apply ] && [ -f "$target" ] && [ "$FORCE" != 1 ]; then
      echo "Existing config differs: $target. Review first; --force makes backups." >&2
      exit 1
    fi
  fi
done
printf 'Rex config: %s\n' "$CONFIG"
if [ "$MODE" = dry-run ]; then
  if [ "${#changes[@]}" -gt 0 ]; then
    for relative in "${changes[@]}"; do
      target="$DEST/$relative"
      if [ -f "$target" ]; then
        printf 'would replace %s (differs; --apply needs --force, which backs it up)\n' "$target"
      else
        printf 'would install %s\n' "$target"
      fi
    done
  fi
  echo 'No files changed. Use --apply to install; --check to validate the installed copy.'
  exit 0
fi
[ "$(uname -s)" = Darwin ] || { echo 'Install this plugin on the Mac, not the VPS.' >&2; exit 1; }
REX="${REX_BIN:-$(command -v rex || true)}"
if [ -z "$REX" ] && [ -n "${REX_BIN_DIR:-}" ]; then REX="$REX_BIN_DIR/rex"; fi
if [ -z "$REX" ]; then
  REX="$HOME/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"
fi
[ -x "$REX" ] || { echo 'Cannot find Rex CLI; set REX_BIN to its absolute path.' >&2; exit 1; }

validate_stage() {
  local source
  STAGE="$(mktemp -d "${TMPDIR:-/tmp}/rex-config-stage.XXXXXX")" || return 1
  if [ -d "$DEST" ]; then cp -RP "$DEST/." "$STAGE/" || return 1; fi
  if [ -L "$STAGE/plugins" ]; then rm -f "$STAGE/plugins" || return 1; else rm -rf "$STAGE/plugins/leaf" || return 1; fi
  for i in "${!rels[@]}"; do
    source="${srcs[$i]}"
    [ "$i" != 0 ] || source="$REPO_INIT"
    mkdir -p "$(dirname "$STAGE/${rels[$i]}")" && rm -f "$STAGE/${rels[$i]}" && cp "$source" "$STAGE/${rels[$i]}" || return 1
  done
  "$REX" config check "$STAGE/$CONFIG_NAME"
}

if [ "$MODE" = check ]; then
  "$REX" config check "$SOURCE/init.lua"
  if [ "${#changes[@]}" -gt 0 ]; then
    printf 'Installed Rex configuration differs (%s files).\n' "${#changes[@]}" >&2
    exit 1
  fi
  validate_stage
fi
if [ "$MODE" = apply ] && ! validate_stage; then
  echo 'Staged Rex configuration failed rex config check; nothing installed.' >&2
  exit 1
fi
if [ "$MODE" = apply ] && [ "${#changes[@]}" -gt 0 ]; then
  umask 077
  backup=''
  for i in "${!changes[@]}"; do
    relative="${changes[$i]}"
    target="$DEST/$relative"
    if [ "$i" = 0 ] && [ "$relative" = "$CONFIG_NAME" ] && ! live_unchanged; then
      echo "$config_target changed while applying (Leaf rewrites it when it opens something); nothing installed. Rerun." >&2
      exit 1
    fi
    if [ -f "$target" ]; then
      if [ -z "$backup" ]; then
        mkdir -p "$HOME/.local/state/dotfiles/rex-backups"
        backup="$(mktemp -d "$HOME/.local/state/dotfiles/rex-backups/apply-XXXXXX")"
      fi
      mkdir -p "$backup/$(dirname "$relative")"
      cp -p "$target" "$backup/$relative"
    fi
    mkdir -p "$(dirname "$target")"
    PARTIAL="$(mktemp "$(dirname "$target")/.rex-config.XXXXXX")"
    cp -p "${change_sources[$i]}" "$PARTIAL"
    if [ "$i" = 0 ] && [ "$relative" = "$CONFIG_NAME" ] && ! live_unchanged; then
      echo "$config_target changed while applying (Leaf rewrites it when it opens something); nothing installed. Rerun." >&2
      exit 1
    fi
    mv -f "$PARTIAL" "$target"
    PARTIAL=''
  done
  [ -z "$backup" ] || printf 'Backups: %s\n' "$backup"
fi
printf 'Rex configuration matches; %s file(s) installed.\n' "$([ "$MODE" = apply ] && echo "${#changes[@]}" || echo 0)"
echo 'Run rex config reload to apply the binding without restarting sessions.'
