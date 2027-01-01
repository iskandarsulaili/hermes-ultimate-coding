#!/usr/bin/env bash
# Print the python interpreter for shared-memory (fast: cached path or facts.json read).
# The full tools/hermes-runtime-python.sh sources claude-code/launch.sh and takes ~5 s,
# which is too slow for a per-prompt hook; the facts.json contract is the same one it uses.
set -uo pipefail

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
CACHE="$HERMES_HOME/state/shared-memory-python.txt"

if [ -n "${SHARED_MEMORY_PYTHON:-}" ] && [ -x "${SHARED_MEMORY_PYTHON}" ]; then
    printf '%s\n' "$SHARED_MEMORY_PYTHON"
    exit 0
fi

# facts.json first (0.04 s) so a hermes update that rotates the environment is picked up
# at once; the cached path is only a fallback for when facts.json is unavailable.
resolved="$(python3 - "$HERMES_HOME" "${HERMES_AGENT_DIR:-$HERMES_HOME/hermes-agent}" <<'PY' 2>/dev/null || true
import hashlib, json, os, sys
home, agent = sys.argv[1], sys.argv[2]
root = os.path.realpath(agent)
key = hashlib.sha256(root.encode()).hexdigest()[:16]
try:
    with open(os.path.join(home, "installs", key, "facts.json")) as fh:
        env = json.load(fh).get("packages", {}).get("venv", {}).get("environment")
except Exception:
    env = None
if env and env.endswith(os.path.join("bin", "python")):
    cand = env
elif env:
    cand = os.path.join(env, "bin", "python")
else:
    cand = None
if cand and os.path.isfile(cand):
    print(cand)
PY
)"
if [ -n "$resolved" ] && [ -x "$resolved" ]; then
    mkdir -p "$(dirname "$CACHE")" 2>/dev/null || true
    printf '%s\n' "$resolved" > "$CACHE" 2>/dev/null || true
    printf '%s\n' "$resolved"
    exit 0
fi

if [ -f "$CACHE" ]; then
    cached="$(cat "$CACHE" 2>/dev/null || true)"
    if [ -n "$cached" ] && [ -x "$cached" ]; then
        printf '%s\n' "$cached"
        exit 0
    fi
fi
printf '%s\n' "python3"
