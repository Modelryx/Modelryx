#!/usr/bin/env bash
# Install the schema with a previous commit's server, then upgrade it with this checkout's
# migrations. Proves that existing installations upgrade, not just fresh ones.
#
# Usage: scripts/check_migration_upgrade.sh <previous-commit>
# Requires MODELRYX_DATABASE_URL (an empty PostgreSQL + pgvector database named modelryx_test)
# and the other MODELRYX_* settings used by the test suite.
set -euo pipefail

previous="${1:?Usage: $0 <previous-commit>}"
root="$(git rev-parse --show-toplevel)"
work="$(mktemp -d)"
trap 'git -C "$root" worktree remove --force "$work/previous" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT

git -C "$root" worktree add --detach "$work/previous" "$previous" >/dev/null

install() {
  local venv="$1" source="$2"
  python3 -m venv "$venv"
  "$venv/bin/pip" install --quiet "$source/worker-sdk" "$source/server"
}

echo "Installing the schema from ${previous}"
install "$work/previous-venv" "$work/previous"
# Run from an empty directory so the installed packages, not a checkout, are imported.
cd "$work"
if "$work/previous-venv/bin/python" -c "import modelryx.migrate" 2>/dev/null; then
  "$work/previous-venv/bin/python" -m modelryx.migrate
else
  "$work/previous-venv/bin/python" -m modelryx.initialize_database
fi

echo "Upgrading with this checkout"
install "$work/current-venv" "$root"
"$work/current-venv/bin/python" -m modelryx.migrate
# A second run must be a no-op, and the database must report the newest revision.
"$work/current-venv/bin/python" -m modelryx.migrate
"$work/current-venv/bin/python" -m modelryx.migrate --check
