#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# Enable pack plugins that are installed but not enabled.
#
# Copying a plugin directory is not installing it: a plugin that is absent from
# `plugins.enabled` in config.yaml is never registered, so its tools never appear.
# This bit the security-audit plugin exactly that way — `tools/survive.sh` synced
# the files on every run, but nothing ever enabled them, so the plugin sat on disk
# with fourteen tools that no session could call, and `hermes plugins list` said
# "not enabled". The installer had this step (Step 5b); the durability path that
# actually runs on reboot did not.
#
# A deliberately disabled plugin must stay disabled, so an opt-out list exists:
#   ~/.hermes/state/pack-plugins-optout      (one plugin name per line)
# Any name in it is skipped, and reported as such.
#
# Usage:
#   bash tools/enable-pack-plugins.sh            # enable what is missing
#   bash tools/enable-pack-plugins.sh --check    # report only (exit 1 if anything is off)
#
# Exit: 0 done, 1 drift found with --check, 2 setup problem.
# ──────────────────────────────────────────────────────────────────────
set -uo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${REPO_DIR:-$(cd "$SELF_DIR/.." && pwd)}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PLUGIN_DIR="$HERMES_HOME/plugins"
CONFIG="$HERMES_HOME/config.yaml"
OPT_OUT="$HERMES_HOME/state/pack-plugins-optout"

CHECK=0
case "${1:-}" in
    --check) CHECK=1 ;;
    -h|--help) sed -n '2,26p' "${BASH_SOURCE[0]}"; exit 0 ;;
    "") ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
esac

say() { printf '%s\n' "$*"; }

# Two runs of this (cron @reboot plus a manual one, or two sessions) would both read
# config.yaml, both append, and the later write would drop the earlier one's names.
# A lock file makes the read-modify-write atomic between processes; without flock(1)
# the script still works, it just loses that guarantee.
LOCK_FILE="$HERMES_HOME/state/pack-plugins.lock"
if command -v flock >/dev/null 2>&1; then
    mkdir -p "$(dirname "$LOCK_FILE")" 2>/dev/null || true
    exec 9>"$LOCK_FILE" 2>/dev/null || true
    if [[ -e /proc/self/fd/9 ]]; then
        flock -w 60 9 || say "  ! could not take the enable lock — continuing unlocked"
    fi
fi

[ -d "$PLUGIN_DIR" ] || { say "no plugins directory at $PLUGIN_DIR — nothing installed"; exit 0; }
[ -f "$CONFIG" ] || { say "no config.yaml at $CONFIG"; exit 2; }

# The `plugins.enabled` list only: walk to `plugins:`, then its `enabled:` child,
# then the `- item` lines that follow. Anything else under `plugins:` is ignored.
enabled_names() {
    awk '
        /^plugins:[[:space:]]*$/ { in_plugins = 1; next }
        in_plugins && /^[A-Za-z_]/ { in_plugins = 0 }
        in_plugins && /^[[:space:]]+enabled:[[:space:]]*$/ { in_enabled = 1; next }
        in_enabled && /^[[:space:]]+-[[:space:]]+/ {
            sub(/^[[:space:]]+-[[:space:]]+/, "")
            sub(/[[:space:]]+$/, "")
            print
            next
        }
        in_enabled && /^[[:space:]]*$/ { next }
        in_enabled { in_enabled = 0 }
    ' "$CONFIG"
}

# An entry may be namespaced (`observability/langfuse`) while the installed
# directory is the bare name. Comparing bare names alone claimed such a plugin
# was missing and added a SECOND, duplicate entry for it — which is how an
# unrelated third-party plugin (langfuse) got enabled by a pack script.
is_enabled() {
    local name="$1"
    printf '%s\n' "$ENABLED" | grep -Eq "(^|/)$(printf '%s' "$name" | sed 's/[.[\*^$/]/\\&/g')\$"
}

ENABLED="$(enabled_names)"
OPTED_OUT=""
[ -f "$OPT_OUT" ] && OPTED_OUT="$(grep -vE '^[[:space:]]*(#|$)' "$OPT_OUT" 2>/dev/null)"

# The active memory provider, read from the same config.yaml (top-level `memory:` ->
# `provider:`). Used to skip pack plugins whose tools the provider already supplies.
memory_provider() {
    awk '
        /^memory:[[:space:]]*$/ { in_mem = 1; next }
        in_mem && /^[A-Za-z_]/ { in_mem = 0 }
        in_mem && /^[[:space:]]+provider:[[:space:]]*/ {
            sub(/^[[:space:]]+provider:[[:space:]]*/, "")
            sub(/[[:space:]]+#.*$/, "")
            gsub(/["'\'']/, "")
            gsub(/[[:space:]]+$/, "")
            print
            exit
        }
    ' "$CONFIG"
}
PROVIDER="$(memory_provider)"

MISSING=()
# Only plugins this pack ships. Iterating the INSTALLED directory would also
# act on plugins from other sources (a catalog install lives in the same place),
# and enabling someone else's plugin is not this script's business.
for src in "$REPO"/plugins/*/; do
    name="$(basename "$src")"
    [ "$name" = "_shared" ] && continue
    [ -d "$PLUGIN_DIR/$name" ] || continue          # not installed yet
    [ -f "$PLUGIN_DIR/$name/plugin.yaml" ] || continue
    is_enabled "$name" && continue
    # hermes-vault registers the same vault_* tool names the obsidian-hindsight memory
    # provider registers (vault_search, vault_get, ...). With that provider active the
    # old plugin would double-register the same tools against a different index, so it
    # stays off automatically on a fresh machine.
    if [ "$name" = "hermes-vault" ] && [ "$PROVIDER" = "obsidian-hindsight" ]; then
        say "  - hermes-vault skipped (superseded by memory.provider=obsidian-hindsight)"
        continue
    fi
    if printf '%s\n' "$OPTED_OUT" | grep -Fxq "$name"; then
        say "  - $name skipped (in $OPT_OUT)"
        continue
    fi
    MISSING+=("$name")
done

if [ "${#MISSING[@]}" -eq 0 ]; then
    say "  every installed pack plugin is enabled ($(printf '%s\n' "$ENABLED" | grep -c . ) names in plugins.enabled)"
    exit 0
fi

if [ "$CHECK" -eq 1 ]; then
    say "  would enable: ${MISSING[*]}"
    exit 1
fi

HERMES_BIN="${HERMES_BIN:-$(command -v hermes || true)}"
# Write the config directly rather than shelling out to `hermes plugins enable`:
# that command reloads the running gateway inline, so enabling N plugins from a
# cron/reboot path blocks for a minute each (measured: >60 s for one, which is
# longer than a cron window). The edit below is the same surgical, comment-
# preserving one the installer uses, and Hermes reads it at the next session or
# gateway start — so nothing is lost, and nothing blocks.
#
# Fallback: surgical, comment-preserving edit. A yaml.safe_load/safe_dump
# round-trip would strip every comment in config.yaml (~4 KB of documentation),
# so append only the missing names as text.
python3 - "$CONFIG" "${MISSING[@]}" <<'PYEOF'
import re
import sys

cfg_path, names = sys.argv[1], sys.argv[2:]
with open(cfg_path, encoding="utf-8") as handle:
    lines = handle.read().split("\n")

try:
    start = next(i for i, line in enumerate(lines) if re.match(r"^plugins:\s*$", line))
except StopIteration:
    print("  ! no top-level 'plugins:' section — enable manually: hermes plugins enable <name>")
    raise SystemExit(0)

enabled_at = None
for i in range(start + 1, len(lines)):
    if re.match(r"^[A-Za-z_]", lines[i]):
        break
    if re.match(r"^\s+enabled:\s*$", lines[i]):
        enabled_at = i
        break

if enabled_at is None:
    print("  ! no 'plugins.enabled' list — enable manually: hermes plugins enable <name>")
    raise SystemExit(0)

i, insert_at, existing = enabled_at + 1, enabled_at + 1, set()
while i < len(lines) and re.match(r"^\s+-\s+", lines[i]):
    existing.add(lines[i].split("-", 1)[1].strip())
    insert_at = i + 1
    i += 1

added = [n for n in names if n not in existing]
if added:
    lines[insert_at:insert_at] = ["    - %s" % n for n in added]
    with open(cfg_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))
print("  ✓ enabled in config.yaml: %s" % (", ".join(added) or "none"))
print("  note: a running gateway loads the new plugin at its next start, or in the next session.")
PYEOF
