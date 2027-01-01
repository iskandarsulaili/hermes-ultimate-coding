#!/usr/bin/env bash
# Claude Code hook entry point: hook.sh <session-start|user-prompt-submit|session-end>
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
PY="$(bash "$ROOT/tools/hermes-runtime-python.sh" </dev/null 2>/dev/null || true)"
[ -n "$PY" ] || PY="python3"
exec "$PY" "$HERE/claude_code_hooks.py" "$@"
