#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# Pack completeness gate — one command that answers "is everything in this
# repository actually delivered and usable?"
#
# Each check exists because that exact thing was silently broken at least once:
#
#   1. manifest ↔ registration parity   a tool registered but not declared (or
#                                       the reverse) ships invisible or idle
#   2. installed                        a plugin/skill present in the repo but
#                                       never copied into ~/.hermes
#   3. enabled                          a plugin copied but absent from
#                                       `plugins.enabled` never registers, so its
#                                       tools never appear (this one bit for days)
#   4. skills current                   an installed skill left behind after the
#                                       repo moved on
#   5. vendored integrity               a vendored tree silently edited
#   6. no stubs                         TODO/FIXME/placeholder left in shipped code
#   7. docs agree with reality          an inventory count that drifted from the
#                                       registry is a lie an operator will trust
#   8. plugin validation                hermes' own validator, per plugin (slow, opt-in)
#
# Usage:
#   bash tools/verify-pack-completeness.sh             # fast checks
#   bash tools/verify-pack-completeness.sh --validate  # + `hermes plugins validate` each
#   bash tools/verify-pack-completeness.sh --quiet     # only failures
#
# Exit: 0 complete, 1 gaps found, 2 setup problem.
# ──────────────────────────────────────────────────────────────────────
set -uo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${REPO_DIR:-$(cd "$SELF_DIR/.." && pwd)}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PY="${PYTHON:-$(command -v python3)}"

RUN_VALIDATE=0
QUIET=0
for arg in "$@"; do
    case "$arg" in
        --validate) RUN_VALIDATE=1 ;;
        --quiet) QUIET=1 ;;
        -h|--help) sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "unknown argument: $arg" >&2; exit 2 ;;
    esac
done

GAPS=0
say() { [[ $QUIET -eq 1 ]] || printf '%s\n' "$*"; }
gap() { GAPS=$((GAPS+1)); printf '  ✗ %s\n' "$*"; }
ok()  { say "  ✓ $*"; }
section() { [[ $QUIET -eq 1 ]] || printf '\n%s\n' "$*"; }

[[ -d "$REPO/plugins" ]] || { echo "no plugins/ under $REPO" >&2; exit 2; }

# ── 1. manifest ↔ registration parity + inventory ────────────────────
section "[1] plugin manifests vs what register() actually exposes"
if parity="$("$PY" "$REPO/tools/sync_plugin_capabilities.py" --dry-run 2>&1)"; then
    if printf '%s' "$parity" | grep -qE "0 manifest\(s\) would change"; then
        ok "every manifest matches its registration"
    else
        gap "manifest drift — run: python3 tools/sync_plugin_capabilities.py"
        [[ $QUIET -eq 0 ]] && printf '%s\n' "$parity" | sed 's/^/      /' | head -12
    fi
else
    gap "sync_plugin_capabilities.py failed"
    [[ $QUIET -eq 0 ]] && printf '%s\n' "$parity" | tail -5 | sed 's/^/      /'
fi

# ── 2. every repo plugin is installed ────────────────────────────────
section "[2] installed plugins"
plugin_total=0
for src in "$REPO"/plugins/*/; do
    name="$(basename "$src")"
    [[ "$name" == "_shared" ]] && continue
    [[ -f "$src/plugin.yaml" ]] || continue
    plugin_total=$((plugin_total+1))
    if [[ ! -f "$HERMES_HOME/plugins/$name/plugin.yaml" ]]; then
        gap "$name is in the repo but not installed (run tools/survive.sh)"
    fi
done
[[ $GAPS -eq 0 ]] && ok "$plugin_total pack plugins installed"

# ── 3. every installed pack plugin is enabled ────────────────────────
section "[3] enabled in config.yaml"
if enablement="$(REPO_DIR="$REPO" HERMES_HOME="$HERMES_HOME" bash "$SELF_DIR/enable-pack-plugins.sh" --check 2>&1)"; then
    ok "$(printf '%s' "$enablement" | tail -1 | sed 's/^ *//')"
else
    gap "a pack plugin is installed but not enabled"
    [[ $QUIET -eq 0 ]] && printf '%s\n' "$enablement" | sed 's/^/      /'
fi

# ── 4. skills installed and current ──────────────────────────────────
section "[4] skills"
if [[ -f "$SELF_DIR/install-skills.sh" ]]; then
    if skills="$(bash "$SELF_DIR/install-skills.sh" --check 2>&1)"; then
        ok "every repo skill installed; $(printf '%s' "$skills" | grep -c 'kept local') note(s) about local edits"
    else
        gap "skill drift or a missing skill — run: bash tools/install-skills.sh"
        [[ $QUIET -eq 0 ]] && printf '%s\n' "$skills" | grep -vE "^\s*$" | tail -8 | sed 's/^/      /'
    fi
else
    gap "tools/install-skills.sh is missing — skills are never delivered"
fi

# ── 5. vendored trees still match their manifests ────────────────────
section "[5] vendored trees"
for verifier in "$SELF_DIR"/verify-*-vendor.sh; do
    [[ -f "$verifier" ]] || continue
    if out="$(bash "$verifier" 2>&1)"; then
        ok "$(basename "$verifier" .sh | sed 's/^verify-//; s/-vendor$//'): $(printf '%s' "$out" | tail -1 | sed 's/^ *//')"
    else
        gap "$(basename "$verifier"): $(printf '%s' "$out" | tail -1)"
    fi
done

# ── 6. no stubs in shipped code ──────────────────────────────────────
section "[6] stub markers in shipped code"
stubs="$("$PY" - "$REPO" <<'PYEOF'
import os
import re
import sys

repo = sys.argv[1]
# Uppercase and followed by ':' / '-' / ')': the convention that separates a real
# marker from prose. Matching lowercase turned the `todo` TOOL (a real Hermes
# feature named in ~20 places here) into 20 phantom "stubs".
marker = re.compile(r"(?:(?<=^)|(?<=[#/*\s]))(?:TODO|FIXME|XXX)\s*[:\-)]")
raise_ni = re.compile(r"raise\s+NotImplementedError")
skip_dirs = {"skills/security-audit", "examples", "containers", ".git", "__pycache__",
             "node_modules", "docs/vendor"}
skip_files = {"tools/verify-pack-completeness.sh"}
hits = []
for root, dirs, files in os.walk(repo):
    rel = os.path.relpath(root, repo)
    if any(rel == d or rel.startswith(d + os.sep) for d in skip_dirs):
        dirs[:] = []
        continue
    dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
    for name in files:
        if not name.endswith((".py", ".sh", ".js", ".mjs", ".ts")):
            continue
        path = os.path.join(root, name)
        relpath = os.path.relpath(path, repo)
        if relpath in skip_files:
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as handle:
                for number, line in enumerate(handle, 1):
                    if marker.search(line) or raise_ni.search(line):
                        hits.append(f"{relpath}:{number}")
        except OSError:
            continue
for hit in hits[:25]:
    print(hit)
print(f"total={len(hits)}")
PYEOF
)"
total="$(printf '%s' "$stubs" | tail -1 | sed 's/total=//')"
if [[ "$total" == "0" ]]; then
    ok "no stub markers in pack code (vendored trees excluded)"
else
    gap "$total stub marker(s) in shipped code"
    [[ $QUIET -eq 0 ]] && printf '%s\n' "$stubs" | head -12 | sed 's/^/      /'
fi

# ── 7. docs agree with the live registry ──────────────────────────────
section "[7] documented inventory vs the registry"
# Count exactly the way tools/hermes-plugin-sync.py counts, by importing it: that
# script is the one that WRITES the documented line, so any other definition of
# "how many tools" turns this check into a false alarm. (It counts what register()
# registers, not what a manifest claims — hermes-mobile-app-connector's manifest
# declares 16 tools it never registers, which is Hermes' business, not this pack's.)
counts="$("$PY" - "$REPO" <<'PYEOF'
import importlib.util
import sys
from pathlib import Path

repo = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("syncer", repo / "tools" / "hermes-plugin-sync.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
inv = mod._scan()
print(len(inv))
print(sum(entry["count"] for entry in inv))
PYEOF
)"
actual_plugins="$(printf '%s' "$counts" | sed -n '1p')"
actual_tools="$(printf '%s' "$counts" | sed -n '2p')"
doc_line="$(grep -hoE "[0-9]+ plugins with [0-9]+ tools" "$REPO/AGENTS.md" "$REPO/SOUL.md" 2>/dev/null | head -1)"
readme_line="$(grep -hoE "[0-9]+ plugins, [0-9]+ tools" "$REPO/README.md" 2>/dev/null | head -1)"
if [[ -z "$doc_line" ]]; then
    gap "AGENTS.md/SOUL.md carry no inventory line"
elif [[ -z "$actual_plugins" || -z "$actual_tools" ]]; then
    gap "could not compute the live inventory (hermes-plugin-sync.py import failed)"
else
    doc_p="$(printf '%s' "$doc_line" | grep -oE "^[0-9]+")"
    doc_t="$(printf '%s' "$doc_line" | grep -oE "[0-9]+ tools" | grep -oE "^[0-9]+")"
    if [[ "$doc_p" == "$actual_plugins" && "$doc_t" == "$actual_tools" ]]; then
        ok "AGENTS/SOUL say $doc_p plugins / $doc_t tools — registry agrees"
    else
        gap "AGENTS/SOUL say $doc_p/$doc_t but the live registry has $actual_plugins/$actual_tools"
        [[ $QUIET -eq 0 ]] && echo "      regenerate: python3 tools/hermes-plugin-sync.py --targets soul agents"
    fi
    # README drifts on its own (it is written by hand, not generated): it claimed
    # 19 plugins / 169 tools in three places after the pack had 21 / 183.
    if [[ -z "$readme_line" ]]; then
        gap "README.md carries no '<N> plugins, <M> tools' inventory line"
    else
        readme_p="$(printf '%s' "$readme_line" | grep -oE "^[0-9]+")"
        readme_t="$(printf '%s' "$readme_line" | grep -oE "[0-9]+ tools" | grep -oE "^[0-9]+")"
        if [[ "$readme_p" == "$actual_plugins" && "$readme_t" == "$actual_tools" ]]; then
            ok "README says $readme_p plugins / $readme_t tools — registry agrees"
        else
            gap "README says $readme_p/$readme_t but the live registry has $actual_plugins/$actual_tools"
        fi
    fi
fi

# ── 8. hermes' own validator, per plugin (opt-in) ─────────────────────
if [[ $RUN_VALIDATE -eq 1 ]]; then
    section "[8] hermes plugins validate (per plugin)"
    hermes_bin="$(command -v hermes || true)"
    exceptions="$REPO/docs/validator-exceptions.txt"
    if [[ -z "$hermes_bin" ]]; then
        gap "no hermes binary on PATH"
    else
        for src in "$REPO"/plugins/*/; do
            name="$(basename "$src")"
            [[ "$name" == "_shared" ]] && continue
            [[ -f "$src/plugin.yaml" ]] || continue
            if out="$("$hermes_bin" plugins validate "$HERMES_HOME/plugins/$name" 2>&1)"; then
                ok "$name"
                continue
            fi
            # A reviewable exception (docs/validator-exceptions.txt) is printed on every
            # run but does not fail the gate; anything else is a gap.
            rules="$(printf '%s\n' "$out" | sed -n 's/^✗ \([^—]*\) —.*/\1/p' | sed 's/[[:space:]]*$//')"
            unexplained=0
            while IFS= read -r rule; do
                [[ -z "$rule" ]] && continue
                reason=""
                if [[ -f "$exceptions" ]]; then
                    reason="$(grep -F "$name: $rule —" "$exceptions" 2>/dev/null | head -1 | sed "s/^$name: $rule — *//")"
                fi
                if [[ -n "$reason" ]]; then
                    printf '  ⚠ %s · %s — accepted: %s\n' "$name" "$rule" "${reason:0:120}"
                else
                    gap "$name: $rule ($(printf '%s\n' "$out" | grep -F "✗ $rule" | head -1 | cut -c1-70))"
                    unexplained=1
                fi
            done <<< "$rules"
            [[ $unexplained -eq 0 && -z "$rules" ]] && \
                gap "$name: validation failed without a rule line ($(printf '%s' "$out" | tail -1 | cut -c1-60))"
        done
    fi
fi

# ── report ────────────────────────────────────────────────────────────
printf '\n'
if [[ $GAPS -eq 0 ]]; then
    printf 'PACK COMPLETE — %s plugins, %s declared tools, all checks passed\n' \
        "$actual_plugins" "$actual_tools"
    exit 0
fi
printf 'PACK INCOMPLETE — %s gap(s) above\n' "$GAPS"
exit 1
