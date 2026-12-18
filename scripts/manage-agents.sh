#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=lib/local-env.sh
. "$ROOT/scripts/lib/local-env.sh"
dotfiles_load_config

for py in python3 python3.13 python3.12 python3.11; do
  command -v "$py" >/dev/null 2>&1 || continue
  "$py" -c 'import tomllib' 2>/dev/null || continue
  exec "$py" "$ROOT/scripts/manage-agents.py" "$@"
done
echo "manage-agents: no Python >= 3.11 with tomllib found (brew install python@3.11)" >&2
exit 1
