#!/usr/bin/env bash
# setup-rex-status-board.sh — install/check rex-status-board and its systemd
# user timer (Linux). See docs/rex-status-board.md.
#
#   ~/.local/bin/rex-status-board                    copy of scripts/rex-status-board.py
#   ~/.config/systemd/user/rex-status-board.service  from templates/rex-status-board/
#   ~/.config/systemd/user/rex-status-board.timer    every 15 minutes
#
# --apply needs the local config (~/.config/rex-status-board/config.json, from
# config/rex-status-board/config.example.json); it never writes that file.
# It enables the timer and runs the board once. It never disables, stops or
# edits any other unit.
#
# Exit codes: 0 ok; 1 problem (differs, failed); 2 usage; 3 (--check) not installed.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/scripts/rex-status-board.py"
TPL="$ROOT/templates/rex-status-board"
BIN="$HOME/.local/bin/rex-status-board"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
CONFIG="${REX_STATUS_BOARD_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/rex-status-board/config.json}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"

usage() {
  cat <<'USAGE'
usage: ./dot board [--dry-run | --check | --apply]
  --dry-run  report what --apply would do (default; changes nothing)
  --check    exit 0 if the script and units match this repo and the timer is enabled,
             3 if not installed, 1 otherwise
  --apply    install the script and units, enable the timer, run the board once
USAGE
}

MODE=--dry-run
case "$#:${1:-}" in
  0:) ;;
  1:--dry-run|1:--check|1:--apply) MODE="$1" ;;
  1:-h|1:--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

say() { printf '%s\n' "$*"; }
die() { printf 'rex-status-board: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = Linux ] || { say "rex-status-board: Linux only (systemd user timer); skipped"; exit 0; }

# pairs: source -> destination
FILES=("$SRC:$BIN" "$TPL/rex-status-board.service:$UNIT_DIR/rex-status-board.service" "$TPL/rex-status-board.timer:$UNIT_DIR/rex-status-board.timer")

differs=0 missing=0
for pair in "${FILES[@]}"; do
  src="${pair%%:*}" dst="${pair#*:}"
  if [ ! -e "$dst" ]; then
    missing=$((missing + 1)); say "  missing  $dst"
  elif ! cmp -s "$src" "$dst"; then
    differs=$((differs + 1)); say "  differs  $dst"
  else
    say "  ok       $dst"
  fi
done
enabled="$("$SYSTEMCTL" --user is-enabled rex-status-board.timer 2>/dev/null || true)"
say "  timer    ${enabled:-not installed}"
if [ -f "$CONFIG" ]; then say "  config   $CONFIG"; else say "  config   missing: $CONFIG"; fi

case "$MODE" in
  --check)
    [ "$missing" -eq 3 ] && exit 3
    [ "$missing" -eq 0 ] && [ "$differs" -eq 0 ] && [ "$enabled" = enabled ] && [ -f "$CONFIG" ] && exit 0
    exit 1 ;;
  --dry-run)
    say "dry-run: --apply would copy the files marked missing/differs, reload systemd --user, enable the timer and run the board once"
    exit 0 ;;
esac

[ -f "$CONFIG" ] || die "no config at $CONFIG; copy config/rex-status-board/config.example.json there and edit it first"
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$CONFIG" || die "config is not valid JSON: $CONFIG"
mkdir -p "$(dirname "$BIN")" "$UNIT_DIR"
for pair in "${FILES[@]}"; do
  src="${pair%%:*}" dst="${pair#*:}"
  cmp -s "$src" "$dst" 2>/dev/null && continue
  tmp="$(mktemp "$dst.XXXXXX")"
  cp "$src" "$tmp"
  if [ "$dst" = "$BIN" ]; then chmod 755 "$tmp"; else chmod 644 "$tmp"; fi
  mv -f "$tmp" "$dst"
  say "  installed $dst"
done
"$SYSTEMCTL" --user daemon-reload
"$SYSTEMCTL" --user enable --now rex-status-board.timer
"$SYSTEMCTL" --user start rex-status-board.service || die "first run failed; see journalctl --user -u rex-status-board and ~/.local/state/board/board.log"
say "rex-status-board: timer enabled; first run done (log: ~/.local/state/board/board.log)"
