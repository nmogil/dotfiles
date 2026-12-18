#!/usr/bin/env bash

# shellcheck disable=SC2034 # used by the scripts that source this file
PI_MIN_VERSION="1.6.0"
PI_PACKAGE="@earendil-works/pi-coding-agent"

PI_CLI_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

pi_version_at_least() {
  local d='[0123456789]' re a1 a2 a3 b1 b2 b3
  re="^($d{1,6})\\.($d{1,6})\\.($d{1,6})\$"
  [[ "$1" =~ $re ]] || return 1
  a1=$((10#${BASH_REMATCH[1]})) a2=$((10#${BASH_REMATCH[2]})) a3=$((10#${BASH_REMATCH[3]}))
  [[ "$2" =~ $re ]] || return 1
  b1=$((10#${BASH_REMATCH[1]})) b2=$((10#${BASH_REMATCH[2]})) b3=$((10#${BASH_REMATCH[3]}))
  [ "$a1" -eq "$b1" ] || { [ "$a1" -gt "$b1" ]; return; }
  [ "$a2" -eq "$b2" ] || { [ "$a2" -gt "$b2" ]; return; }
  [ "$a3" -ge "$b3" ]
}

PI_NPM_VERSION="" PI_NPM_PROBLEM=""
pi_npm_version() {
  local out rc=0
  PI_NPM_VERSION="" PI_NPM_PROBLEM=""
  out="$(python3 -B "$PI_CLI_LIB_DIR/pi_version.py" installed-version "$1" 2>&1 < /dev/null)" || rc=$?
  case "$rc" in
    0) if pi_version_at_least "$out" 0.0.0; then PI_NPM_VERSION="$out"; return 0; fi ;;
    3) PI_NPM_PROBLEM="$out"; return 1 ;;
    4) PI_NPM_PROBLEM="$out"; return 2 ;;
  esac
  PI_NPM_PROBLEM="could not verify $1 (Pi install verifier exited $rc${out:+: $(printf '%s' "$out" | tail -n 1)})"
  return 3
}

pi_too_old_hint() {
  if pi_version_at_least "$1" 0.0.0; then
    printf 'Pi %s is older than the minimum %s' "$1" "$2"
  else
    printf 'Pi version %s is not a release version (minimum %s)' "'${1:-unknown}'" "$2"
  fi
  printf '; run pi update --self (or ./dot update)'
}
