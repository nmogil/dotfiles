#!/usr/bin/env bash
# setup-leaf-pi.sh — install/check Leaf's Pi integration (./dot leaf pi). See
# docs/leaf.md ("Pi").
#
#   ~/.pi/agent/extensions/leaf-review-tools.ts  from templates/leaf/: Leaf's two
#       review tools, offered only in interactive Pi sessions in Rex/tmux/Herdr.
#   ~/.agents/skills/<name>/SKILL.md  Leaf's six skills, exactly as the pinned
#       ~/.local/bin/leaf prints them with `leaf agent skill <name>`.
#   ~/.pi/agent/extensions/leaf-margin.ts  Leaf's own extension (registers the
#       tools everywhere); removed, after a backup, only when it starts with the
#       exact opening comment block `leaf agent setup` writes (Leaf v0.21.1). Any
#       other file there is refused.
#
# PI_CODING_AGENT_DIR must be absolute: ./dot update and doctor run this from
# HOME, where a relative path would name another directory.
#
# The binary must match config/leaf/release.pins (./dot leaf --apply). It runs
# only as `leaf agent skill <name>`, with an empty temporary HOME and no other
# environment, so it can't refresh the real Rex config or skill folders. Nothing
# here runs `leaf agent setup`, which also edits other agents' hooks.
#
# Symlinks are refused at every target and at every directory from the Pi agent
# dir and ~/.agents down. A differing extension or skill is replaced only with
# --force, after a backup; a skill that is Leaf's own stamped copy of the same
# text is replaced without it.
#
# Exit codes: 0 ok; 1 problem (drift, failed, refused); 2 usage;
# 3 (--check only) none of these files is installed.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PINS="$ROOT/config/leaf/release.pins"
TEMPLATE="$ROOT/templates/leaf/leaf-review-tools.ts"
AGENT_DIR="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
EXT_DIR="$AGENT_DIR/extensions"
EXT="$EXT_DIR/leaf-review-tools.ts"
UPSTREAM="$EXT_DIR/leaf-margin.ts"
AGENTS_DIR="$HOME/.agents"
SKILLS_DIR="$AGENTS_DIR/skills"
SKILLS="leaf leaf-plan leaf-review leaf-config leaf-sim leaf-design"
LEAF="$HOME/.local/bin/leaf"
# The opening comment block of Leaf's integrations/pi/leaf-margin.ts (v0.21.1),
# all six lines.
UPSTREAM_HEADER='/**
 * leaf-margin: hand plans and changes to the person for review in leaf.
 *
 * Installed by `leaf agent setup`. Delete this file to remove it.
 * Run `leaf agent setup` again to refresh it; edit a copy rather than this file.
 */'

usage() {
  cat <<'EOF'
usage: ./dot leaf pi [--dry-run | --check | --apply [--force]]
  --dry-run       report what --apply would do (default; changes nothing)
  --check         exit 0 if installed as expected, 3 if none of it is installed, 1 otherwise
  --apply         install the Pi extension and Leaf's skills; remove Leaf's generated leaf-margin.ts
  --apply --force also back up and replace a differing extension or skill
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
die() { printf 'leaf pi: %s\n' "$*" >&2; exit 1; }

WORK="" PARTIAL=""
cleanup() {
  if [ -n "$PARTIAL" ]; then rm -f -- "$PARTIAL"; fi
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

# no_links <dir>...: each existing path is a real directory, not a link.
no_links() {
  local p
  for p in "$@"; do
    if [ -L "$p" ]; then die "$p is a symlink; not touching it"; fi
    if [ -e "$p" ] && [ ! -d "$p" ]; then die "$p is not a directory; not touching it"; fi
  done
}

# plain_file_or_absent <path>...: each path is absent or a regular file, not a link.
plain_file_or_absent() {
  local p
  for p in "$@"; do
    if [ -L "$p" ]; then die "$p is a symlink; not touching it"; fi
    if [ -e "$p" ] && [ ! -f "$p" ]; then die "$p is not a regular file; not touching it"; fi
  done
}

# file_state <path> <expected>: missing | current | differs.
file_state() {
  if [ ! -e "$1" ]; then echo missing
  elif cmp -s "$1" "$2"; then echo current
  else echo differs
  fi
}

# leaf_stamped <installed> <generated>: the installed skill is `leaf agent
# setup`'s copy of the same text (its front matter carries Leaf's version stamp).
leaf_stamped() {
  perl -0777 -pe 's/^metadata:\n  leaf-skill: "[0-9a-f]{16}"\n//m' "$1" | cmp -s - "$2"
}

case "$AGENT_DIR" in
  /*) ;;
  *) die "PI_CODING_AGENT_DIR must be an absolute path (got '$AGENT_DIR'); nothing done" ;;
esac
case "$HOME" in
  /*) ;;
  *) die "HOME must be an absolute path (got '$HOME'); nothing done" ;;
esac

case "$(uname -s):$(uname -m)" in
  Darwin:arm64) PLATFORM=DARWIN_ARM64 ;;
  Linux:x86_64) PLATFORM=LINUX_X86_64 ;;
  *) die "no pinned leaf build for $(uname -s) $(uname -m)" ;;
esac
VERSION="$(pin LEAF_VERSION)"
BINARY_SHA="$(pin "LEAF_${PLATFORM}_BINARY_SHA256")"
printf '%s\n' "$BINARY_SHA" | grep -Eqx '[0-9a-f]{64}' || die "bad LEAF_${PLATFORM}_BINARY_SHA256 in $PINS"

no_links "$AGENT_DIR" "$EXT_DIR" "$AGENTS_DIR" "$SKILLS_DIR"
plain_file_or_absent "$EXT" "$UPSTREAM"
present=0
for p in "$EXT" "$UPSTREAM"; do if [ -e "$p" ]; then present=1; fi; done
for name in $SKILLS; do
  no_links "$SKILLS_DIR/$name"
  plain_file_or_absent "$SKILLS_DIR/$name/SKILL.md"
  if [ -e "$SKILLS_DIR/$name/SKILL.md" ]; then present=1; fi
done
if [ "$MODE" = --check ] && [ "$present" = 0 ]; then
  say "Leaf's Pi integration is not installed (./dot leaf pi --apply)"
  exit 3
fi
if [ -L "$LEAF" ] || [ ! -f "$LEAF" ] || [ "$(sha256_of "$LEAF")" != "$BINARY_SHA" ]; then
  die "$LEAF is not the pinned leaf $VERSION; run ./dot leaf --apply first"
fi

WORK="$(mktemp -d)" || die "couldn't make a temporary directory"
mkdir "$WORK/home" "$WORK/skills" || die "couldn't make a temporary directory"
for name in $SKILLS; do
  env -i HOME="$WORK/home" PATH=/usr/bin:/bin "$LEAF" agent skill "$name" > "$WORK/skills/$name.md" \
    || die "$LEAF agent skill $name failed"
  [ -s "$WORK/skills/$name.md" ] || die "$LEAF agent skill $name printed nothing"
done

# Decide everything before writing anything.
problems=0
writes=()
sources=()
notes=()
saved_as=()
# plan <target> <source> <state> <label> <backup name>: the backup name is a fixed
# path inside the run's backup directory, never derived from the target.
plan() {
  local target="$1" source="$2" state="$3" label="$4" name="$5"
  case "$state" in
    current) say "$label: current ($target)" ;;
    missing) say "$label: not installed ($target)"; writes+=("$target"); sources+=("$source"); notes+=(install); saved_as+=("$name") ;;
    stamped) say "$label: Leaf's own stamped copy ($target); --apply rewrites it as dotfiles' copy"
             writes+=("$target"); sources+=("$source"); notes+=(update); saved_as+=("$name") ;;
    differs)
      if [ "$FORCE" = 1 ]; then
        say "$label: differs ($target); --apply --force backs it up and replaces it"
        writes+=("$target"); sources+=("$source"); notes+=(replace); saved_as+=("$name")
      else
        say "$label: differs ($target); review it, then --apply --force backs it up and replaces it"
        problems=1
      fi ;;
  esac
}
plan "$EXT" "$TEMPLATE" "$(file_state "$EXT" "$TEMPLATE")" "Pi extension" pi-extensions/leaf-review-tools.ts
for name in $SKILLS; do
  target="$SKILLS_DIR/$name/SKILL.md" generated="$WORK/skills/$name.md"
  state="$(file_state "$target" "$generated")"
  if [ "$state" = differs ] && leaf_stamped "$target" "$generated"; then state=stamped; fi
  plan "$target" "$generated" "$state" "skill $name" "skills/$name/SKILL.md"
done
remove_upstream=0
if [ -e "$UPSTREAM" ]; then
  if [ "$(head -n 6 "$UPSTREAM")" = "$UPSTREAM_HEADER" ]; then
    say "Leaf's leaf-margin.ts: installed ($UPSTREAM); it registers the review tools in every session, so --apply removes it (backed up)"
    remove_upstream=1
  else
    say "$UPSTREAM is not the file leaf agent setup writes; not touching it. Remove or rename it so Leaf's tools load only once." >&2
    problems=1
  fi
fi

if [ "$MODE" = --check ]; then
  if [ "$problems" = 0 ] && [ "${#writes[@]}" = 0 ] && [ "$remove_upstream" = 0 ]; then
    say "leaf pi: extension and skills match leaf $VERSION and templates/leaf."
    exit 0
  fi
  say "leaf pi: drift (./dot leaf pi to review, then ./dot leaf pi --apply)" >&2
  exit 1
fi
if [ "$MODE" = --dry-run ]; then
  if [ "${#writes[@]}" = 0 ] && [ "$remove_upstream" = 0 ]; then say "nothing to do."; fi
  say "No files changed. Use --apply to install; --check to validate."
  exit 0
fi
[ "$problems" = 0 ] || die "nothing installed; see the lines above"

backup=""
backup_file() {  # backup_file <path> <fixed name>: copy it into this run's backup directory
  if [ -z "$backup" ]; then
    backup="$HOME/.local/state/dotfiles/leaf-backups/pi-$(date +%Y%m%d-%H%M%S)-$$"
    mkdir -p "$backup" && chmod 700 "$backup" || die "couldn't create $backup; stopped"
  fi
  mkdir -p "$backup/$(dirname "$2")" && cp -p "$1" "$backup/$2" || die "couldn't back up $1; stopped"
}
i=0
while [ "$i" -lt "${#writes[@]}" ]; do
  target="${writes[$i]}" source="${sources[$i]}"
  mkdir -p "$(dirname "$target")" || die "couldn't create $(dirname "$target")"
  no_links "$(dirname "$target")"
  [ ! -L "$target" ] || die "$target became a symlink; stopped"
  if [ -e "$target" ]; then backup_file "$target" "${saved_as[$i]}"; fi
  # Write beside the target, then rename over it: never write through a link
  # or into another hard link of the old file.
  PARTIAL="$(mktemp "$(dirname "$target")/.leaf-pi.XXXXXX")" || die "couldn't write in $(dirname "$target")"
  cp "$source" "$PARTIAL" && chmod 644 "$PARTIAL" || die "couldn't stage $target"
  mv -f "$PARTIAL" "$target" || die "couldn't replace $target"
  PARTIAL=""
  case "${notes[$i]}" in
    install) say "installed $target" ;;
    update) say "rewrote $target (was Leaf's stamped copy; backed up)" ;;
    replace) say "replaced $target (backed up)" ;;
  esac
  i=$((i + 1))
done
if [ "$remove_upstream" = 1 ]; then
  [ ! -L "$UPSTREAM" ] && [ -f "$UPSTREAM" ] || die "$UPSTREAM changed; stopped"
  backup_file "$UPSTREAM" pi-extensions/leaf-margin.ts
  rm -f -- "$UPSTREAM" || die "couldn't remove $UPSTREAM"
  say "removed $UPSTREAM (Leaf's generated extension; backed up)"
fi
[ -z "$backup" ] || say "Backups: $backup"
if [ "${#writes[@]}" = 0 ] && [ "$remove_upstream" = 0 ]; then
  say "leaf pi: already in place for leaf $VERSION; nothing to do."
else
  say "leaf pi: done for leaf $VERSION. Start a new Pi session (or /reload) to load it."
fi
