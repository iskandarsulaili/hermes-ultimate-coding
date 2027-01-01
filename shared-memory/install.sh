#!/usr/bin/env bash
# Install the shared-memory MCP server into Claude Code and Codex (idempotent).
#   bash shared-memory/install.sh
# Registers the MCP server for both CLIs, adds the three Claude Code hooks
# (SessionStart, UserPromptSubmit, SessionEnd) and writes ~/.codex/AGENTS.md.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
chmod +x "$HERE/launch.sh" "$HERE/hook.sh" "$HERE/shared_memory_mcp.py" "$HERE/claude_code_hooks.py" 2>/dev/null || true

PY="$(bash "$ROOT/tools/hermes-runtime-python.sh" </dev/null 2>/dev/null || true)"
[ -n "$PY" ] || PY="python3"

# 1. Claude Code MCP server (user scope) + hooks in ~/.claude/settings.json
if command -v claude >/dev/null 2>&1; then
    if ! claude mcp get shared-memory >/dev/null 2>&1; then
        claude mcp add --scope user shared-memory -- bash "$HERE/launch.sh" claude >/dev/null 2>&1 || true
    fi
    "$PY" - "$HERE/hook.sh" <<'PYEOF'
import json, os, sys
hook_sh, p = sys.argv[1], os.path.expanduser("~/.claude/settings.json")
d = json.load(open(p)) if os.path.exists(p) else {}
hooks = d.get("hooks") if isinstance(d.get("hooks"), dict) else {}
def cmd(sub):
    return {"type": "command", "command": f"bash {hook_sh} {sub}", "timeout": 20}
def ours(group, sub):
    # keep any hooks the user added (other scripts stay in the same event's list)
    entries = [e for e in (group if isinstance(group, list) else [])
               if not any(hook_sh in str(h.get("command", "")) and sub in str(h.get("command", ""))
                          for h in (e.get("hooks") or []) if isinstance(e, dict))]
    return entries + [{"hooks": [cmd(sub)]}]
hooks["SessionStart"] = ours(hooks.get("SessionStart"), "session-start")
hooks["UserPromptSubmit"] = ours(hooks.get("UserPromptSubmit"), "user-prompt-submit")
hooks["SessionEnd"] = ours(hooks.get("SessionEnd"), "session-end")
d["hooks"] = hooks
with open(p, "w", encoding="utf-8") as f:
    json.dump(d, f, indent=2, ensure_ascii=False); f.write("\n")
print("  claude hooks: SessionStart, UserPromptSubmit, SessionEnd")
PYEOF
fi

# 2. Codex MCP server + global AGENTS.md
if command -v codex >/dev/null 2>&1; then
    if ! codex mcp get shared-memory >/dev/null 2>&1; then
        codex mcp add shared-memory -- bash "$HERE/launch.sh" codex >/dev/null 2>&1 || true
    fi
fi
"$PY" - "$HERE/AGENTS.md" <<'PYEOF'
import os, sys
src = sys.argv[1]
dst = os.path.expanduser("~/.codex/AGENTS.md")
text = open(src, encoding="utf-8").read() if os.path.exists(src) else ""
if not text:
    raise SystemExit(0)
os.makedirs(os.path.dirname(dst), exist_ok=True)
cur = open(dst, encoding="utf-8").read() if os.path.exists(dst) else ""
marker = "# Shared memory across Hermes, Claude Code and Codex"
if marker not in cur:
    with open(dst, "w", encoding="utf-8") as f:
        f.write(text if not cur else cur.rstrip() + "\n\n" + text)
    print("  codex AGENTS.md updated")
PYEOF
echo "shared-memory installed"
