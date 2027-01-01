# Vault <-> Hindsight bridge checklist

Status: COMPLETE, LIVE (2026-12-31)
Owner: Hermes Agent, hermes-ultimate-coding
Rule: tick a box only when its proof is run and written beside it.

> Update 2027-01-01: the Obsidian vault is now wired as a memory provider layer
> (provider `obsidian-hindsight`: prompt block, per-turn vault recall, vault tools
> incl. `vault_write`, session-boundary bridge sync). The legacy `hermes-vault`
> task plugin is disabled and opted out. The bridge itself (this checklist) is
> unchanged. See `docs/OBSIDIAN_HINDSIGHT_PROVIDER_CHECKLIST.md`.

## 0. Goal

Make the Obsidian vault (`/home/lot399/vault`, QMD collection `hermes-vault`) and
the Hindsight memory bank (`hermes` on 127.0.0.1:9177) work as ONE memory with
two views, without replacing either and without touching Hermes default memory
(MEMORY.md / USER.md).

- Hindsight = the engine: automatic extraction, dedupe, dates, contradiction
  handling, cross-session synthesis, recall injected every turn.
- Obsidian = the human surface: readable notes, links/graph, corrections,
  long-form authoring.
- Hermes default memory = the constitution: standing rules, never written by
  the bridge, only pointed to.

Authority order on conflict: default memory > user-authored vault note >
Hindsight-extracted observation.

## 1. Verified facts this design stands on

Measured 2026-12-31 against the live daemon (scratch bank `hermes-bridge-scratch`,
deleted after the probe):

- [x] Retain with the same `document_id` REPLACES the document content: v1 fact
      ORANGE-42 was gone after v2, only BLUE-77 remained (probe `hs_probe.py`).
- [x] Identical re-retain is a no-op: 0 tokens, 0.02 s.
- [x] Synchronous retain of a short note takes ~2.3 to 2.5 s and ~3.9k prompt
      tokens (3.4k cached) with deepseek-v4.1-flash.
- [x] Tags filter works in `/memories/list?tags=source:vault`; tags appear on
      both document and memory rows.
- [x] `timestamp: "unset"` stores timeless document facts (date empty).
- [x] `POST /documents/delete {document_ids:[...]}` is ASYNC (returns
      operation_id; doc still listed immediately after). Poll `/operations/{id}`.
- [x] `DELETE /banks/{id}` removes the bank and all data (scratch bank removed).
- [x] Bank `hermes` exists: 3153 facts at probe time, 554 operations, mental
      models 0, knowledge-base pages 0 (`/knowledge-base/tree` -> roots []).
- [x] Hindsight daemon bound 0.0.0.0:9177 (no auth). Pinned to 127.0.0.1 (B4).
- [x] Hermes plugin API: `ctx.register_hook("on_session_start", cb)`; callback
      gets kwargs (`session_id`, `model`, `platform`); valid hook names include
      on_session_start; plugin.yaml must declare `provides_hooks`.
- [x] hermes-vault plugin source lives in
      `~/hermes-ultimate-coding/plugins/hermes-vault/` and is synced to
      `~/.hermes/plugins/hermes-vault/` by `tools/survive.sh` section 1.
- [x] Vault has NO git remote (local git only), `.obsidian/` and `.git/` exist,
      `templates/Note.md` is a template placeholder, 12 real notes at start
      (13 after the bridge note was added).
- [x] hermes-vault-index.timer (user, 15 min) runs `~/.local/bin/hermes-vault-index.sh`:
      vault git snapshot + `qmd update` + `qmd embed`.

## 2. Architecture

    Obsidian vault  --(ingest, changed notes only)-->  Hindsight bank "hermes"
        ^                                                 |
        |                                     (auto recall each turn)
        +----(projection, regenerated)----  observations / pages
        ^
        | user edits a generated note
        +--> correction captured -> retained (authority:user) + old ids invalidated

- Ingest scope: every `.md` under the vault except `.obsidian/`, `.git/`,
  `.trash/`, `templates/`, `agent-memory/hindsight/`, any dir starting with `.`,
  any note with frontmatter `hindsight: off` or `generated: hindsight`, secret
  filename patterns and secret-looking content (`hindsight: force` overrides
  the secret checks), and notes over 256 KB.
- Note identity: frontmatter `id` if present, else relative path without `.md`.
  Document id in Hindsight: `vault:<note_id>`.
- Retain payload: `Title/Path/Tags/Updated` header + note body, context
  "Obsidian vault note: <title>", tags `source:vault` + `vault-path:<rel>` +
  `vault-tag:<t>`, metadata `vault_path`, `vault_sha256`, `note_id`,
  `vault_updated`, timestamp `unset`.
- Projection tree (generated, read-mostly):
  `vault/agent-memory/hindsight/{index.md, recent.md, promotion-candidates.md,
  corrections.md, pages/<slug>.md}`.
  Each carries frontmatter `generated: hindsight`, `bridge: vault-hindsight-bridge`,
  `source_hash` (body sha256), `source_memory_ids`, `source_refs`,
  `generated_at`, `bank`, plus `last_correction_at`/`corrections` once edited.
  Written only when the body changed (shadow copy + hash in the ledger).
- Corrections: editing a generated note changes its body hash -> unified diff
  against the shadow copy -> changed/removed lines are retained as a
  `source:vault-correction` + `authority:user` document -> memory ids on removed
  lines (HTML comment `<!-- id: ... -->`) are invalidated via
  `/memories/invalidate` -> note is regenerated from Hindsight; the edit is
  recorded in `corrections.md` and the note frontmatter. A failed capture keeps
  the user's edit on disk and is retried next sync.
- Loop prevention: the generated tree is skipped by the ingest scan and by
  `generated: hindsight` frontmatter; projection writes only on body change;
  shadow copy gives an exact 3-way base; one flock serialises every run.
- Default memory: never written. `promotion-candidates.md` lists observations
  with proof count >= 2 for a human promotion.

## 3. Files delivered

- [x] `tools/vault_hindsight_bridge.py` (stdlib only, CLI: sync, ingest,
      project, status, verify, selftest)
- [x] `tools/tests/test_vault_hindsight_bridge.py` (13 tests, stub server)
- [x] `plugins/hermes-vault/__init__.py` + `plugin.yaml` (on_session_start hook +
      bridge status in vault_status; synced to ~/.hermes/plugins)
- [x] `systemd/hermes-vault-bridge.service` + `.timer` installed to
      `~/.config/systemd/user/` and enabled
- [x] `tools/survive.sh` section `[3d]` (script + units installed, timer enabled,
      sync run, freshness check in --check; units added to section [4] boot list)
- [x] `install-ultimate.sh` coverage: step 8 runs `tools/survive.sh`, which owns
      the bridge install (no duplicate code path)
- [x] `~/.config/systemd/user/hindsight-api.service` pinned to 127.0.0.1
      (backup `hindsight-api.service.bak-20261231`)
- [x] Vault note `work/active/Vault Hindsight Bridge.md` + link from
      `work/active/Hindsight Memory Provider.md`
- [x] This checklist + README section "Vault <-> Hindsight bridge"

## 4. State and safety

- State dir: `~/.hermes/state/vault-hindsight-bridge/` (`state.json`,
  `shadow/`, `status.json`, `lock`). Log: `~/.hermes/logs/vault-hindsight-bridge.log`.
- Overrides: env `VAULT_HINDSIGHT_VAULT_DIR`, `VAULT_HINDSIGHT_URL`,
  `VAULT_HINDSIGHT_BANK`, `VAULT_HINDSIGHT_STATE_DIR`; optional `config.json`
  in the state dir.
- Exit codes: 0 clean, 1 fatal, 2 partial (some work failed, retried next run).
  Busy lock = exit 0 with "skipped: another run holds the lock".
- Never writes MEMORY.md, USER.md, .obsidian, or secrets. Never logs tokens.

## 5. Batches

### B0 Understanding + verification
- [x] Read hindsight plugin, vault plugin, config, vault, systemd units,
      survive.sh, Hermes hook API; probed Hindsight API on a scratch bank
      (section 1).

### B1 Bridge core: scan + ingest
- [x] scan / eligibility / frontmatter parser / ledger / flock / HTTP client
- [x] Ingest changed notes; delete removed docs (async poll); rename by id
- [x] Recoverable failures (per-note error recorded, retried next run)
- [x] Unit tests green: `Ran 13 tests ... OK` (scan exclusions, idempotence,
      change, delete, rename, payload, failure, lock, dry-run, unicode, parser)

### B2 Projection + correction loop
- [x] Projection files (index, recent, promotion-candidates, corrections, pages)
      with generated frontmatter + shadow + write-on-change
- [x] Correction capture (diff, retain authority:user, invalidate removed-line
      ids, regenerate, corrections.md, frontmatter marker)
- [x] Unit tests green (stable second run with a 1.1 s gap; edit -> correction;
      failure keeps the edit; deleted generated file regenerated; no loop)

### B3 Plugin wiring (hermes-vault)
- [x] on_session_start hook spawns one detached sync (debounced 20 s, never
      blocks); plugin.yaml declares the hook
- [x] vault_status includes `hindsight_bridge` summary
- [x] Synced to ~/.hermes/plugins (`diff -q` both files identical); import test:
      `register: {'name': 'hermes-vault', 'version': '1.0.0'}`, hooks
      `['on_session_start']`, 6 tools, bridge status present
- [x] Real session proof: `hermes -z "Reply with exactly: OK"` answered OK and
      spawned the hook sync (bridge log `sync done in 0.09s` at 06:27:42)

### B4 Systemd + Hindsight bind hardening
- [x] `hermes-vault-bridge.timer` enabled + active, fired at 06:25:49, every
      3 min (`systemctl --user list-timers`)
- [x] `hindsight-api.service` has `HINDSIGHT_API_HOST=127.0.0.1`, restarted;
      `ss -ltnp` shows `127.0.0.1:9177` only; `/health` healthy; Hermes CLI
      reply OK and recall probes pass afterwards

### B5 Durability (survive.sh + install-ultimate.sh)
- [x] survive.sh `[3d]` installed script + units, enabled timer, ran sync;
      `[4]` checks hindsight-api, vault-index and vault-bridge units at boot
- [x] `bash tools/survive.sh --check` -> `RESULT: stack is complete and
      protected.` (bridge script in sync, timer enabled, bridge fresh)

### B6 Unit suite full run + benchmarks
- [x] unit suite 13/13 OK; stub no-op sync 11.8 ms
- [x] live no-op sync (13 notes, real daemon): 93.0 / 69.2 / 68.6 ms
- [x] live first ingest: 12 notes in 75.09 s (6.3 s/note; synchronous retain,
      ~3.9k prompt tokens per short note from the probe)

### B7 Live E2E on a scratch bank with a vault copy (`e2e_bridge_scratch.py`)
- [x] ALL PASS (final run on the shipped code): ingest 12 notes, 12 docs tagged
      source:vault, generated tree not ingested, projection written, no-op sync
      184-211 ms writes nothing, edit -> correction captured (3.7-4.5 s), doc
      stored with authority:user, removed observation invalidated, note
      regenerated (body hash == canonical), corrections.md lists it, new note
      retained, rename kept `vault:e2e-stable` + updated path, delete queued ->
      operation polled -> document gone, recall 12-14 results with 6-10 vault
      hits in ~0.4-1.2 s
- [x] scratch bank deleted after each run

### B8 Production run on bank `hermes`
- [x] sync real vault: 13 docs tagged source:vault, 0 errors (1 failed run early
      had the 405 bank_info defect, fixed, rerun clean)
- [x] projection files present in vault (4 files), chmod 644, git snapshot
      4eb3efc, QMD search finds both the bridge note and the generated index
- [x] `verify` -> all 6 checks OK: health 12 ms, bank 6.8 ms, docs 13/13 sha
      match, projection 4 files clean, recall probe hit a vault fact in 1607 ms
- [x] recall benchmark (4 vault-only questions): vault hit in top 5 for 4/4,
      median 994 ms (min 785, max 1504)
- [x] default memory untouched: MEMORY.md mtime 2026-12-29 22:29, USER.md
      2026-12-30 11:52 (unchanged all session)

### B9 Closeout
- [x] vault note written and linked; checklist ticked with proofs; README section
- [x] git commit hermes-ultimate-coding (own files only) + vault snapshot
- [x] final `status` captured (12 -> 13 notes ok, 4 generated files, 0 errors)

## 6. Defects found and fixed during the build

- D1 `GET /v1/default/banks/{id}` is 405 on hindsight-api 1.4.1; `bank_info`
  now reads the list endpoint and filters by bank id.
- D2 `index.md` carried a generated timestamp inside the body -> a rewrite every
  run (vault git + QMD churn). Removed from the body; test_10 now sleeps past a
  second boundary to guard it.
- D3 top tags table was dominated by `session:*` tags; those are counted
  separately now.
- D4 generated files were created 0600 (mkstemp); now 0644 and enforced on the
  unchanged path too.
- D5 Hindsight daemon listened on 0.0.0.0 with no auth; pinned to 127.0.0.1.
  Startup can take ~2.5 min when huggingface.co answers 429 during model checks
  (measured this restart); the timer and hook simply retry.
- D6 document delete is an async operation; the bridge keeps `pending_deletes`
  and resolves via `/operations/{id}` + doc 404 check (the E2E polls the same way).

## 7. Proof log

- Unit: `python3 -m unittest tools.tests.test_vault_hindsight_bridge` -> 13 tests OK.
- Live verify output 2026-12-31 06:26: all 6 checks OK (see B8).
- Final status: vault /home/lot399/vault, bank hermes healthy, notes 13/13 ok,
  0 errors, generated 4, corrections 0, pending deletes 0.
- Vault commit: 4eb3efc "vault snapshot 2026-12-31 06:27".
- Hook proof log line: `2026-12-31 06:27:42 INFO sync done in 0.09s ... ok: true`.
