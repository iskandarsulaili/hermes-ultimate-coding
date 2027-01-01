#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# hermes-ultimate-coding — one-shot install wizard
# Installs all plugins, dependencies, and verifies the setup.
# Target: new Hermes user who wants plugin usage indicators,
# graphify, semble, LSP, and effect engine.
# ──────────────────────────────────────────────────────────────────────
set -euo pipefail

REPO_URL="https://github.com/iskandarsulaili/hermes-ultimate-coding.git"
REPO_DIR="${HERMES_HOME:-$HOME/.hermes}/hermes-ultimate-coding"
PLUGIN_DIR="${HERMES_HOME:-$HOME/.hermes}/plugins"
VENV_DIR="${HERMES_HOME:-$HOME/.hermes}/hermes-agent/venv"

# Colours
BOLD='\033[1m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Colour

info()  { echo -e "${GREEN}${BOLD}[INFO]${NC}  $1"; }
warn()  { echo -e "${YELLOW}${BOLD}[WARN]${NC}  $1"; }
err()   { echo -e "${RED}${BOLD}[FAIL]${NC}  $1"; }

echo ""
echo -e "${BOLD}╔══════════════════════════════════════════════════╗${NC}"
echo -e "${BOLD}║   hermes-ultimate-coding — Install Wizard        ║${NC}"
echo -e "${BOLD}╚══════════════════════════════════════════════════╝${NC}"
echo ""

# ── Step 1: Check Hermes home ──────────────────────────────────────
if [ ! -d "$HOME/.hermes" ]; then
    err "~/.hermes/ not found. Install Hermes Agent first:"
    echo "  pip install hermes-agent"
    exit 1
fi
info "Hermes home: $HOME/.hermes"

# ── Step 2: Clone/update repo ──────────────────────────────────────
if [ -d "$REPO_DIR/.git" ]; then
    info "Updating existing clone at $REPO_DIR"
    git -C "$REPO_DIR" pull --ff-only 2>&1 | sed 's/^/  /'
else
    info "Cloning into $REPO_DIR"
    git clone "$REPO_URL" "$REPO_DIR" 2>&1 | sed 's/^/  /'
fi

# ── Step 3: Install plugins ────────────────────────────────────────
info "Installing plugins to $PLUGIN_DIR"
mkdir -p "$PLUGIN_DIR"

for plugin_dir in "$REPO_DIR"/plugins/*/; do
    plugin="$(basename "$plugin_dir")"
    src="$REPO_DIR/plugins/$plugin"
    dst="$PLUGIN_DIR/$plugin"
    # Discover every plugin on disk — never a hardcoded list. A hand-maintained
    # list had silently drifted to 11 of 17 plugins, so 7 (agents, anchored,
    # codegraph, codegraph-context, dsh, memory-tdai, vault) were missing from
    # every fresh install while the pack advertised them.
    [ -d "$src" ] || continue
    rm -rf "$dst"
    cp -r "$src" "$dst"
    echo "  ✓ $plugin"
done

PLUGIN_COUNT="$(find "$REPO_DIR"/plugins -mindepth 1 -maxdepth 1 -type d | wc -l | tr -d ' ')"
INSTALLED_COUNT="$(find "$PLUGIN_DIR" -mindepth 1 -maxdepth 1 -type d \
    -exec test -e '{}/plugin.yaml' -o -e '{}/__init__.py' \; -print 2>/dev/null | wc -l | tr -d ' ')"
info "Installed $PLUGIN_COUNT plugin directories ($INSTALLED_COUNT with an entrypoint)"

# ── Step 3b: Install skills ─────────────────────────────────────────
# A plugin carries tools; a skill carries knowledge. This pack ships both, and
# until now only the plugins reached the machine: `skills/` was never installed,
# so 4 of 7 skills were missing from ~/.hermes/skills and an agent could not load
# them. Vendored third-party skills (the Cloudflare security-audit skill) are
# force-synced from the repo; authored skills are installed only when missing,
# because an installed copy may carry curator edits that exist nowhere else.
SKILL_INSTALL="$REPO_DIR/tools/install-skills.sh"
if [ -f "$SKILL_INSTALL" ]; then
    info "Installing skills to ${HERMES_HOME:-$HOME/.hermes}/skills"
    REPO_DIR="$REPO_DIR" bash "$SKILL_INSTALL" 2>&1 | sed 's/^/  /'
else
    warn "  no tools/install-skills.sh — skills NOT installed"
fi

# ── Step 4: Install Python dependencies ────────────────────────────
PYTHON="${VENV_DIR}/bin/python3"
if [ ! -f "$PYTHON" ]; then
    PYTHON="python3"
    info "No venv found at $VENV_DIR — using system python"
fi

info "Installing Python dependencies..."
DEPS=(
    "graphifyy>=0.9.15"
    "tree-sitter"
    "semble>=0.3.0"
)
for dep in "${DEPS[@]}"; do
    echo -n "  $dep ... "
    # Map pip package name to importable module name (tree-sitter vs tree_sitter)
    mod=$(echo "$dep" | cut -d'[' -f1 | cut -d'>' -f1 | cut -d'=' -f1 | tr -d ' ' | tr '-' '_')
    if "$PYTHON" -c "import $mod" 2>/dev/null; then
        echo "already installed"
    else
        "$PYTHON" -m pip install "$dep" 2>&1 | tail -1
    fi
done

# ── Step 5: Verify plugins load ────────────────────────────────────
info "Verifying plugin imports..."
VERIFY_FAILED=0
for plugin_dir in "$PLUGIN_DIR"/*/; do
    plugin="$(basename "$plugin_dir")"
    init="$PLUGIN_DIR/$plugin/__init__.py"
    [ -f "$init" ] || continue
    if "$PYTHON" -c "import py_compile; py_compile.compile('$init', doraise=True)" 2>/dev/null; then
        echo "  ✓ $plugin compiles"
    else
        err "  $plugin has syntax errors!"
        VERIFY_FAILED=1
    fi
done

# Entrypoints discoverable — a plugin dir with neither plugin.yaml nor
# __init__.py is inert (never registered), so call that out loudly.
for plugin_dir in "$PLUGIN_DIR"/*/; do
    plugin="$(basename "$plugin_dir")"
    if [ ! -f "$PLUGIN_DIR/$plugin/plugin.yaml" ] && [ ! -f "$PLUGIN_DIR/$plugin/__init__.py" ]; then
        warn "  $plugin has no plugin.yaml or __init__.py — will not be registered"
        VERIFY_FAILED=1
    fi
done

if [ "$VERIFY_FAILED" -eq 0 ]; then
    echo "  ✓ every installed plugin compiles and has an entrypoint"
fi

# ── Step 5b: Enable every installed plugin ─────────────────────────
# Copying files is not installation: a plugin that is not in `plugins.enabled`
# is never registered, so its tools never appear. One implementation does this
# for both the installer and tools/survive.sh (tools/enable-pack-plugins.sh), so
# the two paths cannot drift; it edits config.yaml textually (preserving every
# comment) and touches only plugins this pack ships.
ENABLE_SCRIPT="$REPO_DIR/tools/enable-pack-plugins.sh"
if [ -f "$ENABLE_SCRIPT" ]; then
    info "Enabling plugins..."
    REPO_DIR="$REPO_DIR" bash "$ENABLE_SCRIPT" 2>&1 | sed 's/^/  /' || warn "  ! plugin enable step reported a problem"
else
    warn "  no tools/enable-pack-plugins.sh — enable plugins manually: hermes plugins enable <name>"
fi

# ── Step 5c: Obsidian + Hindsight memory provider ────────────────────
# obsidian-hindsight (a memory provider, not a task plugin) composes the catalog
# `hindsight` provider with the Obsidian vault. A fresh machine needs the engine
# installed and memory.provider pointed at obsidian-hindsight; an existing choice
# of another memory provider is left alone.
if command -v hermes >/dev/null 2>&1; then
    if [ ! -d "$HOME/.hermes/plugins/hindsight" ]; then
        info "Installing the hindsight memory provider (engine for obsidian-hindsight)..."
        hermes plugins install hindsight --yes-deps --enable 2>&1 | sed 's/^/  /' || warn "  ! hindsight provider install failed (obsidian-hindsight still runs vault-only)"
    fi
    CUR_PROVIDER="$(hermes config get memory.provider 2>/dev/null | tail -1 | tr -d '[:space:]')"
    if [ -z "$CUR_PROVIDER" ] || [ "$CUR_PROVIDER" = "hindsight" ]; then
        if hermes config set memory.provider obsidian-hindsight >/dev/null 2>&1; then
            info "  memory.provider = obsidian-hindsight (Hindsight engine + Obsidian vault; set HERMES_VAULT_DIR, default ~/vault)"
        else
            warn "  ! could not set memory.provider: run 'hermes config set memory.provider obsidian-hindsight'"
        fi
    else
        info "  memory.provider is '$CUR_PROVIDER' — left unchanged"
    fi
    # With obsidian-hindsight as the provider, the pack's old hermes-vault plugin would
    # register the same vault_* tool names a second time. Keep it disabled and record the
    # opt-out so the enable step (5b here, and survive.sh on every boot) skips it.
    if [ "$(hermes config get memory.provider 2>/dev/null | tail -1 | tr -d '[:space:]')" = "obsidian-hindsight" ]; then
        OPT_OUT_FILE="$HOME/.hermes/state/pack-plugins-optout"
        mkdir -p "$(dirname "$OPT_OUT_FILE")" 2>/dev/null || true
        if ! grep -qx "hermes-vault" "$OPT_OUT_FILE" 2>/dev/null; then
            printf 'hermes-vault\n' >> "$OPT_OUT_FILE"
        fi
        hermes plugins disable hermes-vault >/dev/null 2>&1 || true
        info "  hermes-vault plugin kept off (its vault_* tools are served by the obsidian-hindsight provider)"
    fi
fi

# ── Step 5d: Shared memory across Hermes, Claude Code and Codex ──────
# The shared-memory MCP server (obsidian-hindsight vault code + Hindsight client) is
# registered in Claude Code and Codex, with three Claude Code hooks and a Codex
# AGENTS.md block. Idempotent; safe when claude or codex is not installed.
if [ -f "$REPO_DIR/shared-memory/install.sh" ]; then
    info "Installing the shared-memory MCP server for Claude Code and Codex..."
    bash "$REPO_DIR/shared-memory/install.sh" 2>&1 | sed 's/^/  /' || warn "  ! shared-memory install reported a problem"
fi


# ── Step 6: Patch semble file_walker for PermissionError handling ──
info "Patching semble file_walker to handle PermissionError..."
SEMBLE_WALKER="$("$PYTHON" -c "import semble.index.file_walker; print(semble.index.file_walker.__file__)" 2>/dev/null || true)"
if [ -n "$SEMBLE_WALKER" ] && [ -f "$SEMBLE_WALKER" ]; then
    # P1: Wrap _load_ignore_for_dir in try/except PermissionError
    if grep -q 'def _load_ignore_for_dir' "$SEMBLE_WALKER"; then
        # Check if already patched
        if grep -q 'except PermissionError' "$SEMBLE_WALKER" 2>/dev/null; then
            echo "  ✓ already patched"
        else
            # Apply both patches using python to be safe
            "$PYTHON" -c "
import re
with open('$SEMBLE_WALKER') as f:
    src = f.read()

# Patch 1: _load_ignore_for_dir — wrap entire body in try/except
src = src.replace(
    'def _load_ignore_for_dir(directory: Path) -> GitIgnoreSpec | None:\n    \"\"\"Loads a gitignore and sembleignore for a dir.\"\"\"\n    gitignore = directory / \".gitignore\"\n    sembleignore = directory / \".sembleignore\"\n\n    lines = []\n    if gitignore.is_file():\n        lines.extend(gitignore.read_text(encoding=\"utf-8\", errors=\"ignore\").splitlines())\n    if sembleignore.is_file():\n        lines.extend(sembleignore.read_text(encoding=\"utf-8\", errors=\"ignore\").splitlines())\n    if lines:\n        return GitIgnoreSpec.from_lines(lines)\n    return None',
    'def _load_ignore_for_dir(directory: Path) -> GitIgnoreSpec | None:\n    \"\"\"Loads a gitignore and sembleignore for a dir.\"\"\"\n    try:\n        gitignore = directory / \".gitignore\"\n        sembleignore = directory / \".sembleignore\"\n\n        lines = []\n        if gitignore.is_file():\n            lines.extend(gitignore.read_text(encoding=\"utf-8\", errors=\"ignore\").splitlines())\n        if sembleignore.is_file():\n            lines.extend(sembleignore.read_text(encoding=\"utf-8\", errors=\"ignore\").splitlines())\n        if lines:\n            return GitIgnoreSpec.from_lines(lines)\n    except PermissionError:\n        pass\n    return None'
)

# Patch 2: _walk — wrap iterdir() in try/except PermissionError
src = src.replace(
    '    for item in sorted(directory.iterdir()):',
    '    try:\n        entries = sorted(directory.iterdir())\n    except PermissionError:\n        return\n\n    for item in entries:'
)

with open('$SEMBLE_WALKER', 'w') as f:
    f.write(src)
print('  ✓ patched')
" 2>&1
        fi
    fi
else
    warn "  Could not find semble.file_walker — skipping patch. Install semble first."
fi

# ── Step 7: Check plugin usage tracking in Hermes core ─────────────
CORE_PLUGIN_USAGE="$HOME/.hermes/hermes-agent/tools/plugin_usage.py"
if [ -f "$CORE_PLUGIN_USAGE" ]; then
    echo "  ✓ plugin_usage.py exists (core tracking)"
else
    warn "  plugin_usage.py not found — Hermes core may not have tracking installed"
    warn "  Make sure you're running hermes-agent >= 1.0.3 or apply the patches manually"
fi

# ── Step 7b: Reverse-engineering stack (REA) ───────────────────────
# The 18th plugin (hermes-rea) is copied by the loop above like every other one,
# but two things a plugin directory cannot carry are needed for it to be USABLE:
#   • the analysis engines (Ghidra, JADX bridge, Rizin, apktool, tshark,
#     binwalk/unblob, sigrok, WABT, pwntools, mitmproxy, frida, gdb, wakaru,
#     .NET/ilspycmd) — not pip/npm packages, and only free ones are installed;
#   • the REA MCP entry in config.yaml (a fresh machine has no such entry, so the
#     full ~207-tool surface would silently be missing while the plugin worked).
# rea-bootstrap.sh is the single idempotent entry point for both (survive.sh calls
# the same script, so the two can never drift).
REA_BOOTSTRAP="$REPO_DIR/tools/rea-bootstrap.sh"
if [ -f "$REA_BOOTSTRAP" ]; then
    chmod +x "$REA_BOOTSTRAP"
    info "Bootstrapping the reverse-engineering stack (REA engines + MCP entry)..."
    # HERMES_REA_ENGINES=auto: a fresh machine should end up complete, and the
    # bootstrap is idempotent — it only downloads what is genuinely missing.
    HERMES_REA_ENGINES="${HERMES_REA_ENGINES:-auto}" REPO_DIR="$REPO_DIR" \
        HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}" \
        bash "$REA_BOOTSTRAP" --install-skill 2>&1 | sed 's/^/  /'
else
    warn "  rea-bootstrap.sh not found — REA engines stay uninstalled and the MCP entry unset"
fi

# ── Step 7c: Design taste (hermes-taste) readiness ─────────────────
# A plugin directory cannot carry the two things the taste tools need at
# runtime: a Node 22+ binary (the vendored scripts use global WebSocket/fetch)
# and a Chrome/Chromium/Edge binary (the checker, gate, perf and shoot all drive
# one). Neither is pip/npm-installable by the plugin, so report them here — a
# fresh machine should learn now, not at the first build. Non-fatal: everything
# else in the pack works without them.
info "Checking design-taste prerequisites (Node 22+ and a Chrome/Chromium binary)..."
"$PYTHON" - "$PLUGIN_DIR/hermes-taste" <<'PYEOF'
import importlib.util, sys
from pathlib import Path

plugin = Path(sys.argv[1])
init = plugin / "__init__.py"
if not init.is_file():
    print("  - hermes-taste not installed; skipping")
    raise SystemExit(0)
try:
    spec = importlib.util.spec_from_file_location("hermes_taste_preflight", init)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
except Exception as exc:  # never fail the install over this
    print(f"  ! could not probe hermes-taste: {exc}")
    raise SystemExit(0)

node = mod._node_info()
if node.get("ok"):
    print(f"  OK      node {node['version']} ({node['path']})")
else:
    print(f"  MISSING {node.get('error', 'node 22+ not found')}")
chrome = mod._chrome_info()
if chrome.get("ok"):
    print(f"  OK      chrome {chrome['mode']} ({chrome['chrome_path']})")
else:
    print(f"  MISSING {chrome.get('detail', 'no Chrome/Chromium found')}")
PYEOF


# ── Step 8: Full-stack survival (core fixes + plugin sync + services) ──
# This is the single entry point that makes the whole stack survive a reboot,
# `hermes update`, and a fresh machine: it syncs plugin files repo->install,
# re-applies the fork-local core fixes, applies the SearXNG engine tuning, and
# schedules itself (@reboot + daily). Idempotent.
info "Securing the full stack (survive.sh)..."
SURVIVE="$REPO_DIR/tools/survive.sh"
if [ -f "$SURVIVE" ]; then
    chmod +x "$SURVIVE"
    REPO_DIR="$REPO_DIR" HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}" \
        bash "$SURVIVE" 2>&1 | sed 's/^/  /'
else
    warn "  survive.sh not found at $SURVIVE — falling back to core-fix self-heal only"
    SELF_HEAL="$REPO_DIR/tools/self-heal-hermes-core-fixes.sh"
    if [ -f "$SELF_HEAL" ]; then
        chmod +x "$SELF_HEAL"
        bash "$SELF_HEAL" "${HERMES_HOME:-$HOME/.hermes}/hermes-agent" 2>&1 | sed 's/^/  /'
    else
        warn "  no self-heal script either — core fixes NOT applied"
    fi
fi

# ── Done ────────────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}${BOLD}╔══════════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}${BOLD}║   Installation complete!                         ║${NC}"
echo -e "${GREEN}${BOLD}╚══════════════════════════════════════════════════╝${NC}"
echo ""
echo "  ${BOLD}Next steps:${NC}"
echo "  1. Restart Hermes (or start a new session)"
echo "  2. The status bar will show plugin usage indicators:"
echo "     🔧 LSP ⚡ Effect 🕸️ Graphify 🔍 Semble"
echo "  3. Tools are registered automatically — call them normally"
echo "  4. Graphify auto-builds on session start and auto-updates on file changes"
echo ""
echo "  ${BOLD}Try it:${NC}"
echo "    -> Ask: 'audit this code with LSP'"
echo "    -> Ask: 'explain how the auth module connects to the database'"
echo "       (triggers graphify_query — graph is already built)"
echo ""
