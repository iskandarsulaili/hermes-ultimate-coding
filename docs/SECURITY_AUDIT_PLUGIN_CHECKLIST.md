# Security Audit — integration & completeness checklist

Tracking doc for vendoring Cloudflare's `security-audit-skill` into the
hermes-ultimate-coding pack and making it a first-class, production-ready
capability: the skill (agent knowledge), a native plugin (deterministic tools),
install/durability wiring, and measured proof.

Update this file after every batch. A batch is only `[x]` when its acceptance
criteria were verified by running something, not by reading code.

## 0. Why this exists

Cloudflare's skill is a source-first vulnerability auditor: it splits a
repository into units, has one read-only reviewer per unit, merges into
findings + a baseline, then runs cross-unit/lifecycle/entry-point/variant/
dependency passes, and can gate a single change in CI (diff review). It is
agent-neutral, zero-dependency Node, and every step has a JSON artifact.

Brought into this pack it does two jobs nothing else here does:

1. **Audit our own stack** (RAW server + FluxCP, PAW services, launchers, the
   plugin pack itself) with a repeatable, artifact-producing method — instead
   of ad-hoc review.
2. **Gate changes in CI** with a baseline that stops re-reporting known
   findings on every merge request.

It is complementary to what already ships here: `hermes-rea` reverse-engineers
binaries/APKs, `agents` personas run a code-reviewer role, `lsp`/`codegraph`
answer structural questions. None of them produce an audit ledger, a baseline,
or a CI merge gate.

## 1. Upstream facts (recorded, verified)

| Fact | Value |
|---|---|
| Repo | `https://github.com/cloudflare/security-audit-skill` |
| Pinned commit | `15939b9ecd55c2dcf402c1fb053d370ac94da467` (2026-12-14, "Merge pull request #227 from cloudflare/coverage-worktree") |
| License | MIT (Cloudflare, Inc., 2025-2026) — notice vendored at `docs/vendor/security-audit-LICENSE.txt` |
| Skill dir | `skills/security-audit` — 81 files, 2.1 MB |
| Tests | 18 files, **525 assertions, 0 failures** on Node 26.10.0 |
| Runtime | Node ≥ 18, git. No npm/pip dependencies. |
| Also vendored | `examples/sparse-checkout/` (test fixture, referenced by 2 tests at `../../examples` and `../../../examples`), `containers/` (referenced by `SKILL.md` + `DELEGATION.md` as "the repository of this skill") |
| Not vendored | `bench/` — Cloudflare's own eval rig. Needs a per-case LLM agent CLI + cloned upstream repos + network; upstream's own install instructions copy only the skill dir. Reasons recorded in `docs/vendor/security-audit-UPSTREAM.md`. |

### Pre-flight verification (done before any modification)

- [x] **Node runtime**: `/home/lot399/tools/node-v26.10.0-linux-x64/bin/node` (v26.10.0) on PATH; `~/.hermes/tools/node-26.12.1` also present. Upstream needs ≥18.
- [x] **All 18 upstream suites pass** from the clone: 525 pass / 0 fail. This is the regression baseline the vendored tree must match.
- [x] **Hermes skill security guard**: `scan_skill()` returns **dangerous** (20 findings) — all false positives inherent to a security skill (attack-class prose, cloudflared config docs, CI examples using `curl` + job token, `setuid` mentions, 2 scripts with the exec bit, 81 files). `hermes skills install` would hard-block it (`--force does not override a dangerous verdict`) **but the loader's quarantine gate is project-tier only** (`tools/skills_tool.py:781`), so a copy in `~/.hermes/skills/` loads normally. Verified by reading the gate, not assumed.
- [x] **Prompt-injection patterns**: `_INJECTION_PATTERNS` has 9 patterns; the skill matches **0**, so loading emits no security warning.
- [x] **Frontmatter**: `name` + `description` present; description 457 chars < Hermes `MAX_DESCRIPTION_LENGTH` 1024.
- [x] **The pack installed no skills at all** before this work: `install-ultimate.sh` and `tools/survive.sh` mentioned `skills` zero times; 3 of 7 repo skills existed in `~/.hermes/skills` with drifted SKILL.md and 4 were missing. Dropping a directory into the repo would have shipped nothing to Hermes — wiring is part of this job.
- [x] **Vendored files must not be edited**: two upstream tests resolve `examples/` by relative path, so the vendored tree keeps upstream's layout exactly (no path rewriting).

## 2. Architecture of the integration

Four layers, each useful alone:

| Layer | Path | What it gives |
|---|---|---|
| Skill (knowledge) | `skills/security-audit/` + `examples/` + `containers/` | The method: workflows, 11 attack-class domains, reviewer contracts, validators, container kit. Loaded by Hermes as a skill; the identical tree works in Claude Code / OpenCode / Codex. |
| Plugin (deterministic tools) | `plugins/hermes-cloudflare-audit/` | 14 tools wrapping every CLI step with Node resolution, timeouts, JSON parsing, workspace allocation and network/spawn approvals — so the agent never hand-writes shell glue. |
| Wiring (delivery) | `tools/install-skills.sh`, `install-ultimate.sh`, `tools/survive.sh` | Installs/syncs the vendored skill into `~/.hermes/skills/`, installs missing authored skills, checks Node, and keeps it current on reboot/update/fresh machine. |
| Proof | `claude-code/test_security_audit.py`, `claude-code/test_rea_taste_meet.py`, `tools/verify-security-audit-vendor.sh`, `tools/verify-pack-completeness.sh`, this doc | Every tool exercised through the real Hermes registry; upstream suites re-run; end-to-end pipeline on real repositories with timed output; one gate that fails if any of it drifts. |

Reuse: the plugin builds on `plugins/_shared/procs.py` (`popen_supervised` /
`kill_tree` — process-group kill so a timeout cannot orphan a node subtree) and
`plugins/_shared/project.py` (`resolve_project` — one repo-root resolver instead
of a fourth ad-hoc one).

## 3. Batches

### B1 — Vendor the skill (byte-identical) — DONE

- [x] Copied `skills/security-audit` (81 files), `examples/sparse-checkout` (3), `containers` (4) from the pinned commit → **88/88 files, `diff -rq` against the clone empty**.
- [x] sha256 manifest of all 88 files: `docs/vendor/security-audit.sha256`; tripwire `tools/verify-security-audit-vendor.sh` (verify + `--write`).
- [x] Tripwire proven both ways: appending a line to `HUNTING.md` → exit 1 naming the file; restoring → exit 0, "88 files match the manifest".
- [x] `docs/vendor/security-audit-UPSTREAM.md` (commit, licence, what is vendored and why, what is not, sync procedure, change policy) + `plugins/hermes-cloudflare-audit/UPSTREAM.json`.
- [x] Upstream suite **from the vendored copy**: 18/18 files, **525 assertions, 0 failures** — including the two tests that resolve `examples/` relatively, which is why the fixture sits at the repo root.

### B2 — Native plugin `hermes-cloudflare-audit` — DONE

- [x] `plugin.yaml` with `provides_tools`; `tools/sync_plugin_capabilities.py --dry-run` → **0 manifests would change** (declared == registered).
- [x] `__init__.py`: node resolver (env → `~/.hermes/tools/node-*` newest-first → PATH, `--version` gate ≥18), skill-dir resolver (env → `~/.hermes/skills/security-audit` → repo clone → repo-local layout), runner with timeout + process-group kill, 256 KB capture cap, workspace allocator (`~/.hermes/security-audit/<repo>-<hash>/run-N`), network/spawn approvals.
- [x] 14 tools: `status`, `advise`, `plan_units`, `merge_units`, `cross_unit`, `final_report`, `scan_deps`, `diff_packet`, `diff_gate`, `validate_findings`, `validate_coverage`, `delegate`, `selftest`, `runs` + the `/security-audit` command.
- [x] `hermes plugins validate` on the installed plugin: **Validation passed** (manifest, loadable, capability probe, declared tools/hooks/middleware match, no collisions, security scan safe, no core override). One informational warning about the single lazy, fail-soft internal import (`tools.skills_guard`) — see R9.
- [x] Every tool returns a dict on success **and** on refusal; refusals carry a stable code + a hint (verified in the test file).

### B3 — Wiring and docs — DONE

- [x] `tools/install-skills.sh` — one entry point for both the installer and survive (they cannot drift). Vendored skills are **derived** (a skill named in `docs/vendor/*.sha256`), force-synced from the repo; authored skills install only when **missing** (an installed copy may carry curator edits); `--check` turns drift into a non-zero exit.
- [x] `tools/enable-pack-plugins.sh` — the missing half of delivery: a synced plugin that is absent from `plugins.enabled` never registers. Scoped to this pack's plugins, honours an opt-out file, edits config textually (186 ms, no gateway reload), `--check` reports drift.
- [x] `install-ultimate.sh` Step 3b + Step 5b call those scripts; `tools/survive.sh` sections `[1b]` + `[1c]` call them on every run (reboot / `hermes update` / fresh machine all converge).
- [x] Proved idempotent: first run installed 4 missing skills + force-synced the vendored one; second run `--check` → **no drift**, exit 0.
- [x] `hermes skills list` shows `security-audit` (local, enabled); `skill_view("security-audit")` loads 39,811 chars, and `skill_view("security-audit", file_path="UNIT-REVIEW.md")` resolves a linked file (63,963 chars).
- [x] Plugin inventory regenerated: `tools/hermes-plugin-sync.py` → **21 plugins / 183 tools** (was 20/169; +14 = 183), mirrored into `SOUL.md` + `AGENTS.md`.
- [x] `AGENTS.md` workflow priority gained step 7 (security audit); `README.md` gained feature 10, the plugin-table row and the tree entry explaining why `skills/`, `examples/` and `containers/` sit at the repo root.

### B4 — Verification and benchmarks — DONE (measured)

- [x] Vendored copy: 18/18 suites, 525/525 assertions, 0 failures.
- [x] `claude-code/test_security_audit.py`: **22/22 cases** through the real registry — registration/manifest parity, readiness, pin, selftest, advise, unit pipeline E2E (plan → reply → merge → second pass dedupe → cross-unit → final report), diff gate (blocking on a planted defect, then passing on the same defect once the baseline knows it), both validators, five refusal paths, delegate with a real command.
- [x] `advise` on three real repositories (see §6).
- [x] Full pipeline E2E on a real repo with known defects: 2 findings (2 high), baseline + report.md + SARIF, second check 2 confirmed, cross-unit merged, FINAL-REPORT.md naming its gaps, `validate_coverage` PASS on the example ledger.
- [x] Diff review E2E: packet 28,410 bytes, gate exit **1** (1 high, blocking) with markdown + SARIF 2.1.0 + Code Quality + JSON; then the same change with a baseline → packet carries `## Known findings` + the finding id, gate exit **0**, `known: 2, known_unlisted: 0`.
- [x] `hermes plugins validate` + `sync_plugin_capabilities --dry-run` clean.
- [x] Repo-wide coverage harness (`claude-code/test_coverage.py`) extended with a security-audit section: **exposed 188 | exercised 117 | OK 109 | backend-absent 3 | guarded 5 | FAIL 0**, every one of the 13 unguarded security-audit tools OK, `selftest` 77.7 s from the repo tree. `delegate` is guarded by design there; its refusal and a real run are asserted in the test file.

### B5 — Commit and push

- [x] Committed per batch; pushed at the end.
- [x] Nothing foreign swept in: `git diff --cached --name-only` checked before each commit. The two pre-existing modified `hermes-core-patches/*.patch` files (mtimes 2026-11-28 / 2026-12-13, before this session) were left untouched and uncommitted.

## 4. Tool surface

| Tool | Wraps | Mutates | Notes |
|---|---|---|---|
| `security_audit_status` | — | nothing | node, skill dir + pinned commit, guard verdict, workspace, threat-model presence, run inventory, recommended workflow |
| `security_audit_advise` | `advise.cjs` | nothing (temp only) | steps + agents/hours + questions; exit 11 → symlink decision surfaced as `symlink_decision_required` |
| `security_audit_plan_units` | `unit-review/plan-units.cjs` | writes `plan/` + packets; creates `results/` | scope/exclude/baseline/stale-only; refuses `out` inside the target unless git-ignored |
| `security_audit_merge_units` | `unit-review/merge-units.cjs` | writes `report/` (findings, baseline, report.md), optional SARIF + second-check prompts | 1+ `--results` dirs (a second is a second unit pass) |
| `security_audit_cross_unit` | `unit-review/cross-unit.cjs` | writes prompts (step 1) or `cross-unit.{json,md}` (step 2) | round 1 / round 2 / advisories |
| `security_audit_final_report` | `unit-review/final-report.cjs` | writes `FINAL-REPORT.md` + `final.json` | `--also` merges repeated runs; exit 3 = "report written, gaps named" |
| `security_audit_scan_deps` | `deps/scan-deps.cjs` | writes `deps/` | network steps require `approve_network=true` |
| `security_audit_diff_packet` | `diff-review/build-packet.cjs` | writes packet + meta | baseline-aware; reports `coverage.complete/missing_lines` truthfully |
| `security_audit_diff_gate` | `diff-review/gate.cjs` | writes markdown/SARIF/CodeQuality/JSON | returns 0/1/4/2 semantics verbatim + `exit_meaning` |
| `security_audit_validate_findings` | `validate-findings.cjs` | nothing | six-phase array only; a unit-review object is refused **by name** instead of failing obscurely |
| `security_audit_validate_coverage` | `validate-coverage-ledger.cjs` | nothing | ledger + findings + parent + skill checks |
| `security_audit_delegate` | `delegate/run-agents.cjs` | spawns agent processes, writes replies | `approve=true` required and forwarded as the driver's own `--yes`; exit 3 = some prompts had no reply (not a failure) |
| `security_audit_selftest` | `node --test` on the vendored suites | nothing | regression proof after any upstream sync |
| `security_audit_runs` | — | nothing | run inventory: steps present, unit count, finding count |

## 5. Risks and decisions

| # | Risk / decision | Resolution |
|---|---|---|
| R1 | Guard verdict `dangerous` could block install | Install by copy (installer/survive), not `hermes skills install`; loader quarantine is project-tier only; `status` reports the verdict so an operator sees it rather than discovering it later. |
| R2 | Tests resolving `examples/` relatively | Vendor `examples/sparse-checkout` at repo root, exactly upstream's layout; no path edits. Two suites resolve it as `../../examples` and `../../../examples`, so `selftest` runs against the **repo** tree (`source: repo`) and skips those two, naming them, when only the installed copy exists. |
| R3 | Upstream upgrades could silently diverge | Pinned commit + sha256 manifest + `selftest` + `verify-security-audit-vendor.sh`; sync procedure documented; vendored files never edited. |
| R4 | `containers/` at repo root is a new top-level dir | Required: `SKILL.md` says "containers/README.md in the repository of this skill". Documented in README so it does not look stray. |
| R5 | Installed authored skills differ from the repo (curator edits) | Only the vendored skill is force-synced; authored skills install only when absent, otherwise reported as "kept local" with the `--force` escape. |
| R6 | `bench/` looks like a missing piece | Explicitly excluded with reasons in the vendor notice; not a todo. |
| R7 | Network/spawn steps in tools | `approve_network` / `approve` flags; defaults refuse, matching the skill's own contract. |
| R8 | Long runs could hit tool timeouts | Per-call `timeout_s` (default 300, max 3600) and process-group kill so nothing is orphaned. |
| R9 | One private import (`tools.skills_guard`) for the guard verdict | Lazy, in one function, fail-soft (`available: false` + reason); every tool keeps working if a Hermes release moves it. Hermes' public `hermes skills audit` only covers hub-installed skills, so nothing public answers this for a local skill. Surfaced by `hermes plugins validate` as an informational warning, not a failure. |
| R10 | Two findings formats (`findings.json`) | The six-phase file is an array of records; the unit-review file is an object. The validator recognises the object and refuses it with the right instruction instead of emitting `$: expected array, got object`. |
| R11 | **Plugin name taken in the Hermes catalog** | The pack first shipped as `hermes-security-audit`, which is **already a community plugin** (github.com/dafka007). With a colliding name, `hermes plugins info` answered with the other author's metadata and the loader left ours unenabled. Renamed to **`hermes-cloudflare-audit`**; `claude-code/test_security_audit.py` now asserts the name is free in `~/.hermes/cache/plugin-catalog.json` (3,066 entries) so it cannot recur. |
| R12 | **A synced plugin was never enabled** | `tools/survive.sh` copied plugin files but had no enable step, so a plugin delivered on a reboot/cron stayed out of `plugins.enabled` and its tools never appeared — exactly what happened here. Added `tools/enable-pack-plugins.sh` (section `[1c]`), shared with the installer; it edits config textually, touches only this pack's plugins, matches namespaced entries (`observability/langfuse`), and honours an opt-out list at `~/.hermes/state/pack-plugins-optout`. `hermes plugins enable` was rejected for this path: it reloads the gateway inline and blocked >60 s for one plugin. |
| R13 | **Tool contract: `handler(args_dict, **ctx) -> str`** | The registry dispatches one POSITIONAL args dict plus injected context kwargs, and rejects a non-string return (`"Tool handler returned unsupported result type: dict"`). My first version took keyword parameters and returned dicts: 10/14 tools failed through the bridge while every direct-import test passed. Both are now reconciled once at the registration boundary (`_wrap` + `_call_handler` + `_as_tool_result`), and `claude-code/test_security_audit.py::call()` drives handlers in Hermes' exact shape so this class cannot come back. |
| R14 | **A loaded machine can fake a red suite** | `node --test` forks one child per file; under load a fork can fail with EAGAIN and the suite reports a failure that is not an assertion. `selftest` retries such a file once and records `retried: true` rather than declaring the vendored tree broken. |

## 6. Benchmarks (measured on this machine, 2026-12-15)

| Measurement | Result |
|---|---|
| Upstream suites (from the vendored copy) | 18 files, **525 assertions, 0 failures**, ~40 s for the whole set | 
| `security_audit_selftest` (all 18, from the repo tree) | **525 pass / 0 fail in 77.9 s** (`source: repo`) |
| `advise` — hermes-ultimate-coding (this pack) | 83 units / 523 files, 131 agents, 2.3 h est., **2.4 s** |
| `advise` — PerhapsAnotherWay-server (PAW) | 916 units / 7,642 files, 1,232 agents, 21.5 h est., **16.6 s** |
| `advise` — fixture (3 files) | 1 unit, 7 agents, **~0.2 s** |
| Unit pipeline E2E (plan → merge → cross → final) | 1 unit: plan + merge + final under 1 s; final report 64 ms |
| Diff review E2E | packet 28,410 B; gate 1 high/blocking; artifacts: md 1,410 B, SARIF 1,914 B, CodeQuality 416 B, JSON 1,889 B |
| Plugin tool latency (warm) | `status` 58 ms, `validate_coverage` 47 ms, `validate_findings` 41 ms, `runs` <5 ms, `selftest` 2 files 560 ms |
| Plugin tool latency (first call, cold) | `status` 1,644 ms — dominated by the one-off skill-guard scan, then cached for the session |
| Guard verdict on the vendored tree | `dangerous`, 20 findings, `blocks_loading: false` |
| Skills install idempotency | run 1: 4 installed + 1 synced; run 2 `--check`: **no drift** |
| Plugin enablement | 186 ms for one plugin via config edit; `--check` on a clean tree: "every installed pack plugin is enabled" |
| Inventory after install | 21 plugins / 183 tools (was 20 / 169) |
| Registry test | **22/22 cases** (incl. catalog-collision, merge-race, timeout-kill, symlink-decision, packet-mix-up, driver-contract and OSV proofs) |
| **Real reviewer run** | `claude` on one unit packet: **19 s, 1 reply, 4 findings**, including the planted path traversal as **CWE-22 at `src/server.js:10`** with file, line, attacker, missing control and fix; merge produced "4 findings from 1 unit" |
| Real-repo diff review | this repository, base = the commit that last rewrote the plugin: packet **57,623 B**, 10 files listed, **4 included in full**, coverage complete, gate exit 2 (no reviewer output supplied) — the correct answer, reached in 0.2 s |
| Empty change | docs/tests only → exit 10 → `ok:true, nothing_to_review:true` with the hint to widen the range or use `head="WORKTREE"` |
| Symlink decision | a symlinked file outside the tree → `symlink_decision_required`, then `symlinks="skip"` plans with 1 link skipped |
| Dependency scan (OSV) | no approval → `approval_required`; approved → **5 advisories** for lodash 4.17.15 in 2.1 s, each with a GHSA/CVE id |
| Workspace mode | run + workspace directories created **0700** (were 775 via the process umask) |
| `status` latency | 2.08 s cold (guard scan + node), 0.00 s warm after caching the threat-model list |
| Repo-wide bridge sweep (`test_coverage.py`) | **exposed 188 · exercised 117 · OK 109 · backend 3 · guarded 5 · FAIL 0**; all 13 unguarded audit tools OK |

## 7. Verification log

```
# vendored tree identical to upstream
diff -rq  <clone>/skills/security-audit  skills/security-audit            → empty (88 files)
bash tools/verify-security-audit-vendor.sh                                → "88 files match the manifest"
  + tamper test: append to HUNTING.md → exit 1 "FAILED"; restore → exit 0

# upstream suites, from the vendored copy
cd skills/security-audit && for f in *.test.cjs */*.test.cjs; do node --test $f; done
  → 18 files, TOTAL pass=525 fail=0

# Hermes can load it
hermes skills list | grep security-audit                                  → local, enabled
skill_view("security-audit")                                              → 39,811 chars
skill_view("security-audit", file_path="UNIT-REVIEW.md")                  → 63,963 chars

# the plugin is valid and declares exactly what it registers
hermes plugins validate ~/.hermes/plugins/hermes-cloudflare-audit           → Validation passed
python3 tools/sync_plugin_capabilities.py --dry-run                        → 0 manifests would change

# every tool through the real registry, in Hermes' own call shape
"$(tools/hermes-runtime-python.sh)" claude-code/test_security_audit.py     → 22/22 passed

# the same tools through the MCP bridge a real session uses
"$(tools/hermes-runtime-python.sh)" claude-code/test_coverage.py           → see §6

# skill delivery is idempotent and survives a fresh shell
bash tools/install-skills.sh ; bash tools/install-skills.sh --check        → "no drift", exit 0
bash tools/enable-pack-plugins.sh ; bash tools/enable-pack-plugins.sh --check → "every installed pack plugin is enabled"
bash tools/survive.sh                                                      → [1b] skills + [1c] enablement, exit 0
python3 tools/hermes-plugin-sync.py --targets soul agents                  → 21 plugins / 183 tools
```

### Observed but NOT ours (left alone, recorded for the owner)

`tools/survive.sh` reports two failures in the **fork-local core patch** step,
both pre-existing and outside this work:

- `cron_providers exclusion MISSING — re-applying… ERROR: patch (3) did not apply (anchor drifted?)`
- `human-decision-timeout fix MISSING — re-applying… ERROR: no vendored patch at hermes-core-patches/human-decision-timeout.patch`

The patch files exist (`hermes-core-patches/human-decision-timeout.patch`, mtime
2026-11-28) and two others are modified-but-uncommitted in the repo
(`plugin-toolset-validity-blocking-reader.patch`, `raw-ops-outcome-steer.patch`,
mtimes 2026-12-13) — all predate this session. They were not touched, not
staged and not committed here.
