#!/usr/bin/env bash
# Launch the shared-memory MCP server on the Hermes runtime python (it has hindsight_client).
# Usage: launch.sh <agent>      agent = claude | codex | hermes
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT="${1:-${SHARED_MEMORY_AGENT:-unknown}}"
PY="$(bash "$HERE/_resolve_python.sh" </dev/null 2>/dev/null || true)"
[ -n "$PY" ] || PY="python3"
exec "$PY" "$HERE/shared_memory_mcp.py" --agent "$AGENT"
