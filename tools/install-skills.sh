#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# Install the pack's skills into the Hermes skills directory.
#
# The pack ships two kinds of skill and they must be handled differently:
#
#   * VENDORED (third-party, byte-identical, no local edits): the repo is the
#     only source of truth, so the installed copy is force-synced on every run.
#     A vendored skill is recognised by appearing in a docs/vendor/*.sha256
#     manifest — derived, never a hand-kept list.
#
#   * AUTHORED (written here): the INSTALLED copy may carry curator edits, so it
#     is only installed when MISSING. Overwriting would silently discard work
#     that lives nowhere else.
#
# Why this exists: before this script the pack shipped 7 skills and installed
# none of them — `install-ultimate.sh` and `tools/survive.sh` mentioned `skills`
# zero times, so 4 of the 7 were absent from `~/.hermes/skills` and 3 had drifted.
# An agent can only load a skill that reached that directory.
#
# Usage:
#   bash tools/install-skills.sh            # install / sync
#   bash tools/install-skills.sh --check    # report drift, change nothing (exit 1 if drift)
#   bash tools/install-skills.sh --force NAME   # force-sync an authored skill too
#
# Exit: 0 done, 1 drift found with --check, 2 setup problem.
# ──────────────────────────────────────────────────────────────────────
set -uo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${REPO_DIR:-$(cd "$SELF_DIR/.." && pwd)}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
SKILLS_DST="$HERMES_HOME/skills"

# Two runs at once (the @reboot cron plus a manual one, or two sessions) would copy
# the same skill tree concurrently: `cp` is not atomic, so a reader — the curator, or
# Hermes loading the skill — can catch a half-written SKILL.md.
if [ "${1:-}" != "--check" ] && command -v flock >/dev/null 2>&1; then
    LOCK_FILE="$HERMES_HOME/state/pack-skills.lock"
    mkdir -p "$HERMES_HOME/state" 2>/dev/null
    exec 8>"$LOCK_FILE" 2>/dev/null
    [ -e /proc/self/fd/8 ] && { flock -w 120 8 || echo "  ! could not take the skills lock — continuing unlocked"; }
fi

CHECK=0
FORCE=()
while [ $# -gt 0 ]; do
    case "$1" in
        --check) CHECK=1 ;;
        --force) shift; [ $# -gt 0 ] || { echo "--force needs a skill name" >&2; exit 2; }; FORCE+=("$1") ;;
        -h|--help) sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

[ -d "$REPO/skills" ] || { echo "no skills/ in $REPO" >&2; exit 2; }

# A skill is vendored when a vendor manifest names it (docs/vendor/*.sha256).
is_vendored() {
    local name="$1"
    [ -d "$REPO/docs/vendor" ] || return 1
    grep -qls -- "skills/$name/" "$REPO"/docs/vendor/*.sha256 2>/dev/null
}

is_forced() {
    local name="$1" item
    for item in ${FORCE[@]+"${FORCE[@]}"}; do
        [ "$item" = "$name" ] && return 0
    done
    return 1
}

say() { printf '%s\n' "$*"; }

say "skills: $REPO/skills -> $SKILLS_DST"
[ "$CHECK" -eq 1 ] && say "  (check only — nothing will be written)"

installed=0; synced=0; same=0; skipped_modified=0; drift=0
vendored_list=(); authored_list=()

for src in "$REPO"/skills/*/; do
    name="$(basename "$src")"
    [ -f "$src/SKILL.md" ] || continue      # a directory without SKILL.md is not a skill
    dst="$SKILLS_DST/$name"

    if is_vendored "$name"; then
        vendored_list+=("$name")
        if [ -d "$dst" ] && diff -rq "$src" "$dst" >/dev/null 2>&1; then
            same=$((same+1))
            continue
        fi
        if [ "$CHECK" -eq 1 ]; then
            say "  would sync (vendored): $name"
            drift=$((drift+1))
            continue
        fi
        rm -rf "$dst"
        mkdir -p "$dst"
        cp -a "$src/." "$dst/"
        synced=$((synced+1))
        say "  ✓ $name (vendored, force-synced)"
        continue
    fi

    authored_list+=("$name")
    if [ -d "$dst" ]; then
        if is_forced "$name"; then
            if diff -rq "$src" "$dst" >/dev/null 2>&1; then
                same=$((same+1))
            elif [ "$CHECK" -eq 1 ]; then
                say "  would sync (forced): $name"
                drift=$((drift+1))
            else
                rm -rf "$dst"; mkdir -p "$dst"; cp -a "$src/." "$dst/"
                synced=$((synced+1))
                say "  ✓ $name (forced)"
            fi
        elif diff -rq "$src" "$dst" >/dev/null 2>&1; then
            same=$((same+1))
        else
            # Installed copy differs: it may hold curator edits. Never overwrite.
            skipped_modified=$((skipped_modified+1))
            say "  ~ $name kept (installed copy differs from the repo; --force $name to overwrite)"
        fi
        continue
    fi

    if [ "$CHECK" -eq 1 ]; then
        say "  would install (missing): $name"
        drift=$((drift+1))
        continue
    fi
    mkdir -p "$dst"
    cp -a "$src/." "$dst/"
    installed=$((installed+1))
    say "  ✓ $name (installed)"
done

say "  vendored: $(printf '%s ' ${vendored_list[@]+"${vendored_list[@]}"})| authored: $(printf '%s ' ${authored_list[@]+"${authored_list[@]}"})"
say "  new: $installed | synced: $synced | already current: $same | kept local: $skipped_modified"

# ── Node, for the security-audit skill's zero-dependency scripts ──────────
# The plugin resolves Node precisely (security_audit_status is authoritative);
# this is the install-time smoke test, so a fresh machine fails loudly here
# instead of at the first audit.
#
# Highest version first, not first glob: the shell sorts "node-26.7.0" before
# "node-26.12.1" before "node-26.15.0" lexicographically, so a machine that has just
# installed a newer build would keep smoke-testing the old one.
NODE_OK=""
node_candidates=()
[ -n "${HERMES_SECURITY_AUDIT_NODE:-}" ] && node_candidates+=("$HERMES_SECURITY_AUDIT_NODE")
while IFS= read -r candidate; do
    [ -n "$candidate" ] && node_candidates+=("$candidate")
done < <(ls -1d "$HERMES_HOME"/tools/node-*/bin/node 2>/dev/null | sort -V -r)
command -v node >/dev/null 2>&1 && node_candidates+=("$(command -v node)")
for candidate in "${node_candidates[@]}"; do
    [ -x "$candidate" ] || continue
    version="$("$candidate" --version 2>/dev/null | tr -d 'v')"
    major="${version%%.*}"
    [ -n "$major" ] && [ "$major" -ge 18 ] 2>/dev/null && { NODE_OK="$candidate ($version)"; break; }
done
if [ -d "$SKILLS_DST/security-audit" ] || is_vendored security-audit; then
    if [ -n "$NODE_OK" ]; then
        say "  node for security-audit: $NODE_OK"
    else
        say "  ! no Node 18+ found — the security-audit scripts cannot run"
        say "    fix: install Node 18+, or set HERMES_SECURITY_AUDIT_NODE=/path/to/node"
        [ "$CHECK" -eq 1 ] && drift=$((drift+1))
    fi
fi

if [ "$CHECK" -eq 1 ]; then
    [ "$drift" -gt 0 ] && { say "  drift: $drift change(s) pending"; exit 1; }
    say "  no drift"
    exit 0
fi

if [ "$installed" -eq 0 ] && [ "$synced" -eq 0 ]; then
    say "  nothing to do"
fi
exit 0
