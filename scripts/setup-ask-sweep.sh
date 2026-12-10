#!/usr/bin/env bash
# setup-ask-sweep.sh — install/check ask-sweep and its systemd
# user timer (Linux). See docs/ask-sweep.md.
#
#   ~/.local/bin/ask-sweep                    copy of scripts/ask-sweep.py
#   ~/.config/systemd/user/ask-sweep.service  from templates/ask-sweep/
#   ~/.config/systemd/user/ask-sweep.timer    every 20 minutes
#
# --apply needs the local config ($XDG_CONFIG_HOME/ask-sweep/config.json,
# default ~/.config/..., from config/ask-sweep/config.example.json) and
# validates it with the script itself; it never writes that file. It runs the
# sweep once and enables the timer only if that run succeeds. It never
# disables, stops or edits any other unit.
#
# Exit codes: 0 ok; 1 problem (differs, failed); 2 usage; 3 (--check) not installed.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/scripts/ask-sweep.py"
TPL="$ROOT/templates/ask-sweep"
BIN="$HOME/.local/bin/ask-sweep"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
# The same path the script resolves when the service runs it.
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/ask-sweep/config.json"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"

usage() {
  cat <<'USAGE'
usage: ./dot ask-sweep [--dry-run | --check | --apply]
  --dry-run  report what --apply would do (default; changes nothing)
  --check    exit 0 if the script and units match this repo and the timer is enabled,
             3 if not installed, 1 otherwise
  --apply    install the script and units, run the sweep once, then enable the timer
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
die() { printf 'ask-sweep: %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = Linux ] || { say "ask-sweep: Linux only (systemd user timer); skipped"; exit 0; }

# pairs: source -> destination
FILES=("$SRC:$BIN" "$TPL/ask-sweep.service:$UNIT_DIR/ask-sweep.service" "$TPL/ask-sweep.timer:$UNIT_DIR/ask-sweep.timer")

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
enabled="$("$SYSTEMCTL" --user is-enabled ask-sweep.timer 2>/dev/null || true)"
say "  timer    ${enabled:-not installed}"
if [ -f "$CONFIG" ]; then say "  config   $CONFIG"; else say "  config   missing: $CONFIG"; fi

case "$MODE" in
  --check)
    [ "$missing" -eq 3 ] && exit 3
    [ "$missing" -eq 0 ] && [ "$differs" -eq 0 ] && [ "$enabled" = enabled ] && [ -f "$CONFIG" ] && exit 0
    exit 1 ;;
  --dry-run)
    say "dry-run: --apply would check the config, copy the files marked missing/differs, reload systemd --user, run the sweep once and enable the timer"
    exit 0 ;;
esac

[ -x "$HOME/.local/bin/rex-status-board" ] || die "ask-sweep uses rex-status-board's code: install it first (./dot board --apply)"
[ -f "$CONFIG" ] || die "no config at $CONFIG; copy config/ask-sweep/config.example.json there and edit it first"
python3 "$SRC" --config "$CONFIG" --check-config >/dev/null || die "config check failed: $CONFIG"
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
"$SYSTEMCTL" --user restart ask-sweep.service \
  || die "first run failed, timer not enabled; see journalctl --user -u ask-sweep and ~/.local/state/ask-sweep/sweep.log"
"$SYSTEMCTL" --user enable --now ask-sweep.timer
say "ask-sweep: first run done; timer enabled (log: ~/.local/state/ask-sweep/sweep.log)"
