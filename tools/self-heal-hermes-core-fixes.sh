#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# hermes-ultimate-coding — self-heal / re-apply fork-local Hermes core fixes.
#
# Hermes on this box is a git fork of NousResearch/hermes-agent. `hermes update`
# and parallel sessions run `git reset --hard origin/main`, which DISCARDS the
# local commits below again and again. This script re-applies them.
#
#   1. cli.py — "validate plugin toolsets against the persisted plugin-key cache"
#      Without it, every enabled plugin toolset (agents, lsp, vault, searxng, ...)
#      is falsely printed as:
#          Warning: Unknown toolsets: agents, anchored, cloakbrowser, ...
#      The tools still load; it is pure warning noise on every new session.
#
#   2. gateway/platforms/webhook.py — the raw-ops caller contract
#      (_post_outcome_webhook / is_steer / RESUME-DELIVERY FIX).
#
# Detection is by injected marker comment, not commit SHA, so a history rewrite
# that preserves the code stays "applied" and a reset that reverts the file is
# re-fixed. Idempotent; safe on every boot / before any session.
#
# Usage:  self-heal-hermes-core-fixes.sh [REPO_DIR]
# ──────────────────────────────────────────────────────────────────────
set -euo pipefail

REPO="${1:-${HERMES_HOME:-$HOME/.hermes}/hermes-agent}"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Interpreter for the in-script patch helper: the Hermes venv when present.
PYTHON_BIN="${HERMES_PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
    for cand in "$REPO/venv/bin/python" "$REPO/.venv/bin/python"; do
        [[ -x "$cand" ]] && { PYTHON_BIN="$cand"; break; }
    done
fi
[[ -n "$PYTHON_BIN" ]] || PYTHON_BIN="$(command -v python3 || true)"
[[ -n "$PYTHON_BIN" ]] || { echo "[self-heal] no python interpreter found" >&2; exit 1; }

CLI_MARKER="joined yet, so validate against the persisted plugin toolset-key cache too"
# Raw-ops caller contract. `is_steer` / `RESUME-DELIVERY FIX` were the OLD implementation's markers;
# the rebuilt contract (2026-10-03, blob history unrecoverable) carries the markers below instead.
# NOTE: the old `RESUME-DELIVERY FIX` behaviour was NOT reimplemented — only the outcome callback and
# steer routing were. If a resumed-delivery regression appears, that is the missing piece.
WEBHOOK_MARKERS=( "_post_outcome_webhook" "X-Hermes-Steer-Delivery" "HERMES-CORE-FIX(raw-ops-outcome)" )
# (3) hermes_cli/plugins_discovery.py — exclude bundled `cron_providers` from the
# general PluginManager sweep (it has its own discovery; scanning it only printed
# "Failed to load plugin 'chronos': ... no attribute 'register_cron_scheduler'").
DISCOVERY_MARKER="HERMES-CORE-FIX(cron-providers-exclusion)"
DISCOVERY_FILE="hermes_cli/plugins_discovery.py"
IDENTITY_FILE="hermes_cli/plugin_identity.py"
DISCOVERY_SNIPPET='{"memory", "context_engine", "platforms", "model-providers", "cron_providers"}'

# Local commits carrying the fixes (first found wins).
CLI_COMMITS=(cd941ed43e 015284f910 0e843a0d2c 1590dd7ce5 866d8486d8)
WEBHOOK_COMMITS=(a22a2b0944 f15e3fa1c8)

# (4) hermes_cli/update_cmd_maint.py — configurable pre-update snapshot per-file cap.
# The stock cap is a hard-coded 1 GiB, so a state.db above it is silently skipped by the
# pre-update quick snapshot. The fix exposes updates.pre_update_snapshot_max_file_mb.
# Applied by targeted text edit (anchored on the stock constant + the three call sites).
SNAP_MARKER="HERMES-CORE-FIX(pre-update-snapshot-max-file-size-config)"
SNAP_FILE="hermes_cli/update_cmd_maint.py"
# Intentionally EMPTY. Restoring this file from a local commit is unsafe: the recorded commit
# (77d83c65e) predates upstream's `followups=` parameter on `_run_post_update_maintenance`, so a
# commit-restore silently reverted it and the post-update maintenance step then died with
# "got an unexpected keyword argument 'followups'". The targeted anchor edit below composes with
# any upstream version and warns instead of guessing, so it is always the correct path here.
SNAP_COMMITS=()

# Fallback when every local commit is gone (history rewrite): vendored patch.
# The patch lives at the REPO ROOT alongside install-ultimate.sh, not in tools/.
CLI_PATCH="${CLI_PATCH_OVERRIDE:-$SRC_DIR/../hermes-toolset-fix.patch}"
# The MODERN shape of core fix (1)/(6): authoritative toolset reader. Defined here because the
# cli.py branch below must be able to apply it when upstream ships the non-blocking reader.
PTV_PATCH="${PTV_PATCH_OVERRIDE:-$SRC_DIR/../hermes-core-patches/plugin-toolset-validity-blocking-reader.patch}"
# Vendored whole-file fallbacks under hermes-core-patches/ (used when a rewrite also dropped the
# fix commits, so `git checkout <sha> -- <file>` has no blob to restore from).
WEBHOOK_VENDORED="${WEBHOOK_VENDORED_OVERRIDE:-$SRC_DIR/../hermes-core-patches/webhook.py}"
# The same fix as a PATCH, which is what should be used: a whole-file snapshot silently REVERTS
# every upstream change made after it was captured (measured: `_is_usable_secret` secret hardening
# was dropped this way). A patch either applies or fails loudly, leaving upstream intact.
# Regenerate after porting the fix onto a newer upstream:
#   git -C "$REPO" diff HEAD -- gateway/platforms/webhook.py > hermes-core-patches/raw-ops-outcome-steer.patch
WEBHOOK_PATCH="${WEBHOOK_PATCH_OVERRIDE:-$SRC_DIR/../hermes-core-patches/raw-ops-outcome-steer.patch}"

[[ -f "$REPO/cli.py" ]] || { echo "[self-heal] no cli.py at $REPO — nothing to do"; exit 0; }
cd "$REPO"

changed=0

# ── (0) iteration budget floor — CONFIG, not code ────────────────────
# `hermes setup` writes agent.max_turns=150, and a config migration or a protected-
# file rewrite can walk it back, which cuts a long task at "⚠ Iteration budget
# reached (150/150)". The floor lives in its own script so it can be run, checked
# and tested on its own (tools/enforce-iteration-budget.sh, HERMES_MIN_MAX_TURNS).
# It only ever RAISES, so running it on every boot is safe.
#
# Deliberately does NOT set `changed=1`: a config value is read when a session is
# created, so no gateway reload is needed, and reloading the gateway from inside a
# gateway-hosted run kills the caller (that is a real failure mode here).
ITER_BUDGET_SH="$SRC_DIR/enforce-iteration-budget.sh"
if [[ -f "$ITER_BUDGET_SH" ]]; then
    if ! bash "$ITER_BUDGET_SH" --check >/dev/null 2>&1; then
        if ! bash "$ITER_BUDGET_SH"; then
            echo "[self-heal] WARNING: could not enforce the iteration budget floor" >&2
        fi
    fi
fi

# ── (1) cli.py toolset validation ────────────────────────────────────
# Hermes moved this fix upstream: the toolset validation now lives in
# hermes_cli/cli_init_mixin.py ``_init_toolsets`` and already accepts plugin-declared
# names (``plugin_ts_names``, upstream #71650). Recognize that FIRST, otherwise the
# stale marker check reports a permanently "missing" fix and every run wastes a
# failing `git apply` on a file whose anchor no longer exists.
CLI_FIX_FILE="hermes_cli/cli_init_mixin.py"
if grep -qF "$CLI_MARKER" cli.py; then
    echo "[self-heal] cli toolset-validation fix already present."
elif grep -qF "plugin_ts_names" "$CLI_FIX_FILE" 2>/dev/null; then
    echo "[self-heal] cli toolset-validation fix is provided upstream ($CLI_FIX_FILE) — nothing to re-apply."
elif grep -qF "get_plugin_toolset_keys(" hermes_cli/toolset_validation.py 2>/dev/null; then
    # Our PORTED form: validity is judged through the authoritative (blocking) reader. Must be
    # matched BEFORE the nowait branch — the fix REMOVES the nowait call, so a detector that only
    # knows the nowait form reports a phantom "MISSING" the moment the fix is actually applied.
    echo "[self-heal] cli toolset-validation fix is provided upstream (authoritative reader) — nothing to re-apply."
elif grep -qF "get_plugin_toolset_keys_nowait" hermes_cli/toolset_validation.py 2>/dev/null; then
    # 2026-11 upstream ships the NON-blocking reader here — that IS the defect this fix exists for
    # (a plugin whose register() JIT-installs a dependency is judged an unknown toolset while
    # discovery runs). Apply the PORTED patch. Reporting it and stopping would leave the defect in
    # place after every `hermes update` — the exact silent-durability failure this script prevents.
    echo "[self-heal] toolset validation uses the non-blocking reader — applying the ported fix..."
    if [[ -f "$PTV_PATCH" ]] && git apply --3way "$PTV_PATCH" >/dev/null 2>&1; then
        if grep -qF "def get_plugin_toolset_keys(" hermes_cli/plugins.py \
           && grep -qF "get_plugin_toolset_keys()" hermes_cli/toolset_validation.py; then
            # --only: never sweep a parallel session's staged work into this commit.
            git commit -q --only hermes_cli/plugins.py hermes_cli/toolset_validation.py \
                -m "fix(toolsets): judge saved toolset validity via the authoritative reader (self-heal re-apply)" || true
            echo "[self-heal] toolset-validation fix re-applied from the ported patch."
            changed=1
        else
            echo "[self-heal] ERROR: patch applied but the authoritative-reader markers are absent." >&2
        fi
    else
        echo "[self-heal] ERROR: could not apply $PTV_PATCH (regenerate it against current upstream)." >&2
    fi
elif grep -qF "not in plugin_ts_keys" cli.py 2>/dev/null; then
    echo "[self-heal] cli toolset-validation fix already present (cli.py plugin_ts_keys form)."
else
    echo "[self-heal] cli toolset-validation fix MISSING — re-applying..."
    applied=0
    for sha in "${CLI_COMMITS[@]}"; do
        if git cat-file -e "${sha}^{commit}" 2>/dev/null; then
            # NOTE: `git cherry-pick --no-commit` can exit 0 without applying the
            # hunk (observed: it prints "Auto-merging cli.py" and returns 0 while
            # the marker is still absent). So verify the OUTCOME, not the exit
            # code, and always clean up a half-started cherry-pick — otherwise the
            # next git command fails with "cherry-pick is already in progress".
            git cherry-pick --no-commit "$sha" >/dev/null 2>&1 || true
            if grep -qF "$CLI_MARKER" cli.py; then
                applied=1
            else
                git cherry-pick --abort >/dev/null 2>&1 || true
            fi
            if [[ $applied -eq 1 ]]; then break; fi

            git show "$sha" -- cli.py | git apply - >/dev/null 2>&1 || true
            if grep -qF "$CLI_MARKER" cli.py; then applied=1; break; fi
        fi
    done
    if [[ $applied -eq 0 ]]; then
        if [[ -f "$CLI_PATCH" ]]; then
            git apply "$CLI_PATCH" >/dev/null 2>&1 || true
            grep -qF "$CLI_MARKER" cli.py && applied=1 \
                || echo "[self-heal] git apply failed (tree dirty?) — see $CLI_PATCH" >&2
        else
            echo "[self-heal] WARN: no local commit and no patch at $CLI_PATCH" >&2
        fi
    fi
    git cherry-pick --abort >/dev/null 2>&1 || true
    if [[ $applied -eq 1 ]] && grep -qF "$CLI_MARKER" cli.py; then
        # --only: commit ONLY the file(s) named here. A bare `git commit` commits
        # everything staged, so a parallel session's staged WIP would be swept into
        # this commit (and, as observed, could become the ONLY file committed while
        # the actual fix was left out).
        git commit -q --only cli.py \
            -m "fix(cli): validate plugin toolsets against persisted plugin-key cache (self-heal re-apply)" || true
        if git diff --quiet HEAD -- cli.py 2>/dev/null; then
            echo "[self-heal] cli fix present in the working tree and already in HEAD."
        else
            echo "[self-heal] cli fix re-applied and committed."
        fi
        changed=1
    else
        echo "[self-heal] ERROR: cli re-apply did not leave the marker." >&2
    fi
fi

# ── (2) gateway/platforms/webhook.py raw-ops contract ─────────────────
WH="gateway/platforms/webhook.py"

if [[ ! -f "$WH" ]]; then
    echo "[self-heal] no $WH — skipping (2)."
else
    missing=0
    for m in "${WEBHOOK_MARKERS[@]}"; do
        grep -qF "$m" "$WH" || missing=1
    done

    if [[ $missing -eq 0 ]]; then
        echo "[self-heal] webhook raw-ops fix already present."
    else
        echo "[self-heal] webhook raw-ops fix MISSING — re-applying..."
        restored=0
        for sha in "${WEBHOOK_COMMITS[@]}"; do
            if git cat-file -e "${sha}^{commit}" 2>/dev/null; then
                if git checkout "$sha" -- "$WH" 2>/dev/null; then restored=1; break; fi
            fi
        done
        if [[ $restored -eq 1 ]]; then
            for tsha in "${WEBHOOK_COMMITS[@]}"; do
                if git cat-file -e "${tsha}^{commit}" 2>/dev/null \
                   && git show "${tsha}:tests/gateway/test_webhook_adapter.py" >/dev/null 2>&1; then
                    git checkout "$tsha" -- tests/gateway/test_webhook_adapter.py 2>/dev/null || true
                    break
                fi
            done
            if git cat-file -e "HEAD:tests/gateway/test_webhook_adapter.py" 2>/dev/null \
               || [[ -f tests/gateway/test_webhook_adapter.py ]]; then
                git commit -q --only "$WH" tests/gateway/test_webhook_adapter.py \
                    -m "fix(webhook): restore raw-ops outcome callback + steer routing (self-heal re-apply)" || true
            else
                git commit -q --only "$WH" \
                    -m "fix(webhook): restore raw-ops outcome callback + steer routing (self-heal re-apply)" || true
            fi
            if git diff --quiet HEAD -- "$WH" 2>/dev/null; then
                echo "[self-heal] webhook fix present and already in HEAD."
            else
                echo "[self-heal] webhook fix re-applied and committed."
            fi
            changed=1
        else
            # Fallback for a history rewrite that also dropped the local commits (their blobs are
            # unreachable). Apply the PATCH: it lands on top of whatever upstream now has and fails
            # loudly when it no longer fits, instead of silently reverting upstream the way a
            # whole-file snapshot does.
            if [[ -f "$WEBHOOK_PATCH" ]] && git apply --3way "$WEBHOOK_PATCH" 2>/dev/null; then
                    missing_check=0
                    for m in "${WEBHOOK_MARKERS[@]}"; do
                        grep -qF "$m" "$WH" || missing_check=1
                    done
                    if [[ $missing_check -eq 0 ]]; then
                        git commit -q --only "$WH" \
                            -m "fix(webhook): restore raw-ops outcome callback + steer routing (self-heal re-apply)" || true
                        echo "[self-heal] webhook fix re-applied from the vendored patch."
                        changed=1
                    else
                        echo "[self-heal] ERROR: webhook patch applied but the markers are missing." >&2
                    fi
            else
                echo "[self-heal] ERROR: webhook fix could not be re-applied (no local commit, and $WEBHOOK_PATCH did not apply). Upstream has moved — port the fix onto it and regenerate the patch." >&2
            fi
        fi
    fi
fi

# ── (3) hermes_cli/plugins_discovery.py — cron_providers exclusion ────
# Without it every startup prints:
#   Failed to load plugin 'chronos': 'PluginContext' object has no attribute
#   'register_cron_scheduler'
# The provider still loads through its own discovery, so this is noise — but it
# trains the user to ignore startup errors. Applied by targeted text edit because
# the surrounding line is upstream-owned and may drift.
if [[ ! -f "$DISCOVERY_FILE" ]]; then
    echo "[self-heal] no $DISCOVERY_FILE — skipping (3)."
elif grep -qF "$DISCOVERY_MARKER" "$DISCOVERY_FILE"; then
    echo "[self-heal] cron_providers exclusion already present."
elif grep -qE 'BUNDLED_OWN_DISCOVERY' "$IDENTITY_FILE" 2>/dev/null \
        && grep -qF '"cron_providers"' "$IDENTITY_FILE" 2>/dev/null; then
    # Upstream adopted the exclusion into a named frozenset (BUNDLED_OWN_DISCOVERY in
    # hermes_cli/plugin_identity.py) and passes it to the discovery sweep as the skip set.
    echo "[self-heal] cron_providers exclusion is provided upstream (BUNDLED_OWN_DISCOVERY) — nothing to re-apply."
elif grep -qF '"cron_providers"' "$DISCOVERY_FILE"; then
    # Upstream adopted the exclusion directly in the category set (no marker comment), so the fix is
    # in place and the targeted anchor edit below no longer applies.
    echo "[self-heal] cron_providers exclusion is provided upstream (no marker) — nothing to re-apply."
else
    echo "[self-heal] cron_providers exclusion MISSING — re-applying..."
    "$PYTHON_BIN" - "$DISCOVERY_FILE" <<PYEOF || true
import re, sys
path = sys.argv[1]
src = open(path, encoding="utf-8").read()
old = '{"memory", "context_engine", "platforms", "model-providers"}'
new = '{"memory", "context_engine", "platforms", "model-providers", "cron_providers"}'
if old not in src:
    print("[self-heal] WARN: anchor line changed upstream — patch (3) needs review", file=sys.stderr)
    sys.exit(0)
note = (
    "    # HERMES-CORE-FIX(cron-providers-exclusion): cron_providers belongs in this set for the\n"
    "    # same reason memory and context_engine do (own discovery; register_cron_scheduler is not\n"
    "    # on the general PluginContext), so scanning it printed a startup failure for chronos.\n"
)
src = src.replace(old, new, 1)
# Put the marker comment immediately above the scan call's category set owner line.
src = src.replace('    repo_plugins = _origin.get_bundled_plugins_dir()',
                  note + '    repo_plugins = _origin.get_bundled_plugins_dir()', 1)
open(path, "w", encoding="utf-8").write(src)
print("[self-heal] cron_providers exclusion applied.")
PYEOF
    if grep -qF "$DISCOVERY_MARKER" "$DISCOVERY_FILE"; then
        git commit -q --only "$DISCOVERY_FILE" \
            -m "fix(plugins): exclude cron_providers from the general PluginManager sweep (self-heal re-apply)" || true
        if git diff --quiet HEAD -- "$DISCOVERY_FILE" 2>/dev/null; then
            echo "[self-heal] cron_providers exclusion present and already in HEAD."
        else
            echo "[self-heal] cron_providers exclusion committed."
        fi
        changed=1
    else
        echo "[self-heal] ERROR: patch (3) did not apply (anchor drifted?)." >&2
    fi
fi

# ── (4) configurable pre-update snapshot per-file cap ─────────────────
if [[ ! -f "$SNAP_FILE" ]]; then
    echo "[self-heal] no $SNAP_FILE — skipping (4)."
elif grep -qF "$SNAP_MARKER" "$SNAP_FILE"; then
    echo "[self-heal] snapshot-cap config fix already present."
else
    echo "[self-heal] snapshot-cap config fix MISSING — re-applying..."
    # Preferred: re-checkout the local commit. Its blobs are usually gone after a
    # `git reset --hard origin/main` (the commit becomes unreachable), so verify the
    # OUTCOME (the marker landed) rather than trusting the exit code.
    restored=0
    for sha in "${SNAP_COMMITS[@]}"; do
        if git cat-file -e "${sha}^{commit}" 2>/dev/null; then
            git checkout "$sha" -- "$SNAP_FILE" 2>/dev/null || true
            if grep -qF "$SNAP_MARKER" "$SNAP_FILE"; then restored=1; break; fi
        fi
    done
    if [[ $restored -eq 0 ]]; then
        # Fallback: targeted text edit anchored on the stock constants, so it works
        # even when the commit is gone. Idempotent; drifts print a WARN, never a crash.
        "$PYTHON_BIN" - "$SNAP_FILE" <<'PYEOF' || true
import re, sys
path = sys.argv[1]
src = open(path, encoding="utf-8").read()
marker = "HERMES-CORE-FIX(pre-update-snapshot-max-file-size-config)"
if marker in src:
    print("[self-heal] snapshot-cap fix already present.")
    raise SystemExit(0)

OLD = (
    "# Per-file cap for the quick snapshot (larger files skipped with a warning): it protects\n"
    "# small hard-to-regenerate state, not a multi-GB state.db (24 GB cost ~60s + 24 GB/update).\n"
    "_PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE = 1 << 30  # 1 GiB\n"
)
NEW = (
    "# Default per-file cap for the quick snapshot (larger files skipped with a warning): it protects\n"
    "# small hard-to-regenerate state, not an unbounded state.db. Override with\n"
    "# updates.pre_update_snapshot_max_file_mb in config.yaml (0 disables the cap entirely).\n"
    "_PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE = 1 << 30  # 1 GiB\n"
    "\n"
    "# HERMES-CORE-FIX(pre-update-snapshot-max-file-size-config)\n"
    "def _pre_update_snapshot_max_file_size() -> Optional[int]:\n"
    '    """Per-file cap (bytes) for the pre-update quick snapshot.\n'
    "\n"
    "    Reads ``updates.pre_update_snapshot_max_file_mb`` from config.yaml so operators can raise the\n"
    "    historical 1 GiB default (which silently skips a multi-GB ``state.db``) without editing core\n"
    "    code. ``None`` (the key absent/invalid) keeps ``_PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE``; ``0``\n"
    "    disables the cap so every file is captured. Any read error falls back to the default.\n"
    '    """\n'
    "    try:\n"
    '        raw = _load_updates_cfg().get("pre_update_snapshot_max_file_mb")\n'
    "        if raw is None:\n"
    "            return _PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE\n"
    "        mb = int(raw)\n"
    "        if mb < 0:\n"
    "            # Negative is invalid input, not a request for uncapped - keep the default.\n"
    "            return _PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE\n"
    "        if mb == 0:\n"
    "            return None\n"
    "        return mb * (1024 * 1024)\n"
    "    except Exception:\n"
    "        return _PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE\n"
)
if OLD not in src:
    print("[self-heal] WARN: snapshot cap anchor changed upstream — patch (4) needs review", file=sys.stderr)
    raise SystemExit(0)
src = src.replace(OLD, NEW, 1)

# Route the three call sites through the resolver (idempotent; each is one exact line).
CALLS = [
    ("        label=\"pre-update\", keep=_PRE_UPDATE_SNAPSHOT_KEEP, max_file_size=_PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE,\n",
     "        label=\"pre-update\", keep=_PRE_UPDATE_SNAPSHOT_KEEP, max_file_size=_pre_update_snapshot_max_file_size(),\n"),
    ("            keep=_PRE_UPDATE_SNAPSHOT_KEEP, max_file_size=_PRE_UPDATE_SNAPSHOT_MAX_FILE_SIZE,\n",
     "            keep=_PRE_UPDATE_SNAPSHOT_KEEP, max_file_size=_pre_update_snapshot_max_file_size(),\n"),
]
hits = 0
for old, new in CALLS:
    if old in src:
        src = src.replace(old, new, 1)
        hits += 1
open(path, "w", encoding="utf-8").write(src)
print("[self-heal] snapshot-cap config fix applied (call sites patched: %d)." % hits)
PYEOF
        if grep -qF "$SNAP_MARKER" "$SNAP_FILE"; then
            git commit -q --only "$SNAP_FILE" \
                -m "feat(config): updates.pre_update_snapshot_max_file_mb (self-heal re-apply)" || true
            echo "[self-heal] snapshot-cap config fix committed."
            changed=1
        else
            echo "[self-heal] ERROR: patch (4) did not apply." >&2
        fi
    else
        git commit -q --only "$SNAP_FILE" \
            -m "feat(config): updates.pre_update_snapshot_max_file_mb (self-heal re-apply)" || true
        echo "[self-heal] snapshot-cap config fix re-applied and committed."
        changed=1
    fi
fi

# ── (5) every human-decision wait reads approvals.timeout ─────────────
# The clarify question, command approval, slash-command confirm, model-switch warning,
# sudo/vault secret prompts and the qqbot approval card each hardcoded their own short
# wait (45s-300s), so configuring a long window did not actually mean a long window.
# approval/context.py::human_confirm_timeout() is the one resolver. Upstream moved the module
# there when tools/approval_context.py became a generated shim (a file the move tool rewrites,
# never one to patch), so the marker and the commit list follow it; this block restores the whole
# change from the vendored patch when a history rewrite or an update drops it.
HDT_MARKER="human_confirm_timeout"
HDT_FILE="approval/context.py"
HDT_PATCH="${HDT_PATCH_OVERRIDE:-$SRC_DIR/../hermes-core-patches/human-decision-timeout.patch}"
if [[ ! -f "$HDT_FILE" ]]; then
    echo "[self-heal] no $HDT_FILE — skipping (5)."
elif grep -qF "$HDT_MARKER" "$HDT_FILE"; then
    echo "[self-heal] human-decision-timeout fix already present."
else
    echo "[self-heal] human-decision-timeout fix MISSING — re-applying..."
    hdt_restored=0
    if [[ -f "$HDT_PATCH" ]]; then
        # Apply only the diff; on failure fall back to the blob checkout. `git apply`
        # exits 0 on an already-applied hunk, so verify the OUTCOME for both paths.
        git apply "$HDT_PATCH" >/dev/null 2>&1 || true
        if grep -qF "$HDT_MARKER" "$HDT_FILE"; then
            hdt_restored=1
            # --only so a parallel session's staged WIP is never swept into this commit.
            git add "$HDT_FILE" hermes_cli/cli_modal_mixin.py \
                    hermes_cli/callbacks.py hermes_cli/cli_model_switch_mixin.py 2>/dev/null || true
            git commit -q --only "$HDT_FILE" hermes_cli/cli_modal_mixin.py \
                    hermes_cli/callbacks.py hermes_cli/cli_model_switch_mixin.py \
                    -m "feat(config): restore one-knob human-decision waits (self-heal re-apply)" || true
            echo "[self-heal] human-decision-timeout fix restored from vendored patch."
            changed=1
        fi
    fi
    if [[ $hdt_restored -eq 0 ]]; then
        echo "[self-heal] ERROR: human-decision-timeout fix could not be restored (no vendored patch at $HDT_PATCH)." >&2
    fi
fi

# ── (6) platform_toolsets validity uses the BLOCKING plugin-toolset reader ──
# Plugin discovery runs on a background thread that overlaps CLI startup and the post-update
# config migration. A plugin whose register() installs a JIT dependency (hermes-graphify,
# hermes-semble) is still importing at that moment, so the NON-blocking reader returns a partial
# set (the live registry plus last launch's persisted cache, which holds the same partial set).
# The validator asked that reader for VALIDITY, so `hermes update` printed:
#   ⚠️  platform 'cli' references unknown toolset 'graphify' — did you mean 'hermes-cli'?
#   ⚠️  platform 'cli' references unknown toolset 'semble' — ...
#   ⚠️  platform 'discord' references unknown toolset 'graphify'/'semble' — ...
# Restores plugins.get_plugin_toolset_keys() (joins in-flight discovery, bounded) and points the two
# validity sites at it. Detected by marker, so a reset that reverts the file is re-fixed.
PTV_MARKER="HERMES-CORE-FIX(plugin-toolset-validity-blocking-reader)"
PTV_FILES=(hermes_cli/plugins.py hermes_cli/toolset_validation.py hermes_cli/tools_config.py)
PTV_PATCH="${PTV_PATCH_OVERRIDE:-$SRC_DIR/../hermes-core-patches/plugin-toolset-validity-blocking-reader.patch}"
if [[ ! -f hermes_cli/toolset_validation.py ]]; then
    echo "[self-heal] no hermes_cli/toolset_validation.py — skipping (6)."
elif grep -qF "$PTV_MARKER" hermes_cli/toolset_validation.py; then
    echo "[self-heal] plugin-toolset blocking-reader fix already present."
elif grep -qF "get_plugin_toolset_keys()" hermes_cli/toolset_validation.py 2>/dev/null; then
    # Upstream adopted the fix directly (no marker comment).
    echo "[self-heal] plugin-toolset blocking-reader fix is provided upstream (no marker) — nothing to re-apply."
elif grep -qF "get_plugin_toolset_keys_nowait" hermes_cli/toolset_validation.py 2>/dev/null; then
    # 2026-11 upstream: the reader is now the *_nowait variant (live registry when discovery
    # finished, last-launch persisted keys while a scan runs). Same contract as the fix, so
    # there is nothing to re-apply — matching only the old `get_plugin_toolset_keys()` form
    # made this section report a phantom ERROR on every run.
    echo "[self-heal] plugin-toolset blocking-reader fix is provided upstream (nowait reader) — nothing to re-apply."
else
    echo "[self-heal] plugin-toolset blocking-reader fix MISSING — re-applying..."
    ptv_restored=0
    if [[ -f "$PTV_PATCH" ]]; then
        # `git apply` exits 0 on already-applied hunks, so verify the OUTCOME, not the exit code.
        git apply "$PTV_PATCH" >/dev/null 2>&1 || git apply --3way "$PTV_PATCH" >/dev/null 2>&1 || true
        if grep -qF "def get_plugin_toolset_keys(" hermes_cli/plugins.py \
           && grep -qF "get_plugin_toolset_keys()" hermes_cli/toolset_validation.py; then
            ptv_restored=1
            # --only: a parallel session's staged WIP must never be swept into this commit.
            git commit -q --only "${PTV_FILES[@]}" \
                -m "fix(toolsets): resolve plugin-toolset validity via the blocking reader (self-heal re-apply)" || true
            echo "[self-heal] plugin-toolset blocking-reader fix restored from vendored patch."
            changed=1
        fi
    fi
    if [[ $ptv_restored -eq 0 ]]; then
        echo "[self-heal] ERROR: plugin-toolset blocking-reader fix could not be restored (no vendored patch at $PTV_PATCH)." >&2
    fi
fi

if [[ $changed -eq 1 ]]; then
    # Reload the gateway automatically so the restored code is actually served.
    # Previously this only PRINTED a note, so after a `hermes update` the fix landed
    # failure mode behind the silently dropped outcome webhook. Only fired when
    # something changed.
    #
    # `systemctl --user` needs XDG_RUNTIME_DIR (and DBUS_SESSION_BUS_ADDRESS). Cron
    # and @reboot start with a bare environment, where systemctl --user fails with
    # "Failed to connect to bus: No medium found" — so the check MUST export these or
    # it silently reports the unit as not-running and skips the reload in exactly the
    # automated path this exists for.
    export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
    if [[ -z "${DBUS_SESSION_BUS_ADDRESS:-}" && -S "$XDG_RUNTIME_DIR/bus" ]]; then
        export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
    fi

    if [[ "${SELF_HEAL_NO_GATEWAY_RELOAD:-0}" == "1" ]]; then
        # Callers running INSIDE the gateway process (or a sandbox that refuses gateway
        # restarts) must be able to apply the fixes without being killed mid-run.
        echo "[self-heal] gateway reload skipped (SELF_HEAL_NO_GATEWAY_RELOAD=1) — restart it from a shell."
    elif ! command -v systemctl >/dev/null 2>&1; then
        echo "[self-heal] systemd not available — reload manually if needed."
    elif systemctl --user is-active --quiet hermes-gateway.service 2>/dev/null; then
        echo "[self-heal] restarting hermes-gateway to serve the restored code..."
        if systemctl --user kill -s SIGUSR1 hermes-gateway.service 2>/dev/null; then
            # SIGUSR1 is a graceful drain; the process is replaced once the active
            # turn finishes, so do not wait for it here.
            echo "[self-heal] reload signalled (graceful — drains the current turn first)."
        else
            echo "[self-heal] WARNING: could not signal the gateway; reload it manually:"
            echo "            systemctl --user kill -s SIGUSR1 hermes-gateway.service"
        fi
    else
        echo "[self-heal] gateway not running (or bus unreachable) — nothing to reload."
    fi
fi
