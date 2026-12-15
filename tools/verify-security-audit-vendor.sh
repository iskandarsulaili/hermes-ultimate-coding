#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# Verify (or regenerate) the vendored Cloudflare security-audit tree.
#
# The tree is third-party code we do NOT edit: local additions live beside
# it (plugins/hermes-cloudflare-audit, docs/vendor/*), never inside it. This
# script is the tripwire that says so — it catches a hand-edit, a partial
# upgrade, or an "improvement" that would silently fork us from upstream.
#
#   bash tools/verify-security-audit-vendor.sh            # verify
#   bash tools/verify-security-audit-vendor.sh --write    # regenerate after a sync
#   bash tools/verify-security-audit-vendor.sh --quiet    # exit code only
#
# Exit: 0 all entries match, 1 drift/missing/extra, 2 usage or manifest error.
# ──────────────────────────────────────────────────────────────────────
set -uo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${REPO_DIR:-$(cd "$SELF_DIR/.." && pwd)}"
MANIFEST="$REPO/docs/vendor/security-audit.sha256"
TREES=(skills/security-audit examples/sparse-checkout containers)

MODE=verify
QUIET=0
for arg in "$@"; do
    case "$arg" in
        --write) MODE=write ;;
        --quiet) QUIET=1 ;;
        -h|--help) sed -n '2,14p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) echo "unknown argument: $arg" >&2; exit 2 ;;
    esac
done

cd "$REPO" || { echo "cannot cd to $REPO" >&2; exit 2; }

say() { [ "$QUIET" -eq 1 ] || echo "$@"; }

# Only files that exist under the three vendored trees, sorted the same way
# in both modes so the manifest is a stable, diffable artifact.
collect() {
    local t
    for t in "${TREES[@]}"; do
        [ -d "$t" ] && find "$t" -type f -print
    done | LC_ALL=C sort
}

if [ "$MODE" = write ]; then
    {
        echo "# sha256 manifest of the vendored Cloudflare security-audit tree."
        echo "# upstream: github.com/cloudflare/security-audit-skill @ 15939b9ecd55c2dcf402c1fb053d370ac94da467"
        echo "# regenerate: bash tools/verify-security-audit-vendor.sh --write"
        echo "# verify:     bash tools/verify-security-audit-vendor.sh"
    } > "$MANIFEST"
    collect | xargs -r sha256sum >> "$MANIFEST"
    say "wrote $MANIFEST ($(grep -cvE '^#|^$' "$MANIFEST") entries)"
    exit 0
fi

[ -f "$MANIFEST" ] || { echo "missing manifest: $MANIFEST" >&2; exit 2; }

# sha256sum -c reads "<hash>  <path>" lines; comments are skipped by the tool
# only when they start with '#', which our header does.
if ! OUT="$(sha256sum -c "$MANIFEST" 2>&1)"; then
    BAD="$(printf '%s\n' "$OUT" | grep -vE ': OK$' | head -40)"
    say "VENDOR DRIFT — vendored security-audit files no longer match the manifest:"
    printf '%s\n' "$BAD"
    say ""
    say "If this is an intentional upstream sync, re-run with --write and update"
    say "docs/vendor/security-audit-UPSTREAM.md (commit + the sync steps)."
    exit 1
fi

# Files under those trees that the manifest does not know about (a stray
# local edit that added a file would otherwise pass silently).
LISTED="$(grep -vE '^#|^$' "$MANIFEST" | awk '{print $NF}' | LC_ALL=C sort)"
ACTUAL="$(collect | LC_ALL=C sort)"
EXTRA="$(comm -13 <(printf '%s\n' "$LISTED") <(printf '%s\n' "$ACTUAL"))"
MISSING="$(comm -23 <(printf '%s\n' "$LISTED") <(printf '%s\n' "$ACTUAL"))"
if [ -n "$EXTRA" ] || [ -n "$MISSING" ]; then
    [ -n "$EXTRA" ] && { say "UNTRACKED files in the vendored tree:"; printf '%s\n' "$EXTRA"; }
    [ -n "$MISSING" ] && { say "MISSING files named by the manifest:"; printf '%s\n' "$MISSING"; }
    exit 1
fi

say "vendored security-audit tree OK — $(printf '%s\n' "$LISTED" | wc -l | tr -d ' ') files match the manifest"
exit 0
