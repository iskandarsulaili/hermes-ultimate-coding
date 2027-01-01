# Obsidian + Hindsight unified memory provider checklist

Status: COMPLETE, LIVE (2027-01-01)
Owner: Hermes Agent, hermes-ultimate-coding
Rule: tick a box only when its proof is run and written beside it.

## 0. Goal

Wire the Obsidian vault the same way Hindsight is wired: as a Hermes memory
provider that is part of the turn lifecycle (system prompt block, per-turn
recall, tools), not only a task plugin whose tools the model has to remember to
call. Hindsight and Obsidian must run together as an addition to built-in memory
(MEMORY.md / USER.md), which is never replaced.

Constraint found in Hermes core (`agent/memory_provider.py`,
`agent/memory_manager.py`): **only ONE external memory provider may be
registered at a time** (`memory.provider`). Two separate provider plugins
cannot both be active. The design therefore composes both layers inside one
provider plugin, `obsidian-hindsight`, without touching Hermes core.

## 1. Architecture

Three memory layers, one active external provider:

| Layer | Role | Written by | Read by |
| --- | --- | --- | --- |
| Built-in MEMORY.md / USER.md | constitution / standing rules | memory tool | injected every turn (core) |
| Hindsight bank `hermes` (127.0.0.1:9177) | automatic working memory: facts extracted per turn, dedupe, dates, contradictions | provider `sync_turn` (delegated), `on_memory_write` mirror, bridge vault-document ingest | provider `prefetch` (delegated), `hindsight_*` tools |
| Obsidian vault `/home/lot399/vault` | deliberate, user-curated memory: decisions, gotchas, project notes, long-form | the user in Obsidian, `vault_write`, the bridge's generated projection | provider `prefetch` vault recall, vault map in the system prompt, `vault_*` tools |

Authority order stated to the model in the vault block: built-in memory rules
first, then vault notes the user wrote or curated, then Hindsight observations.

`obsidian-hindsight` is a user memory-provider plugin
(`~/.hermes/plugins/obsidian-hindsight`, source in
`hermes-ultimate-coding/plugins/obsidian-hindsight`). It delegates every
Hindsight-specific call to the installed `hindsight` provider, loaded through
Hermes' own `plugins.memory.load_memory_provider("hindsight", register_skills=False)`;
it never reimplements Hindsight.

### Per-turn lifecycle

| Hook | Hindsight side | Vault side |
| --- | --- | --- |
| `system_prompt_block` | delegated block + session context | vault map: path, layout, authored notes with dates, authority rule, tool guidance (built once per session) |
| `prefetch(query)` | `inner.prefetch` (warmed recall, its own timeout) | fresh file scan + BM25 rank, top 3 notes (configurable), 480-char excerpts, injected first |
| `recall_status` | inner count | combined label `Hindsight + Obsidian`, count = inner + vault hits; `Obsidian` when Hindsight is silent |
| `sync_turn` | `inner.sync_turn` (auto-retain, batching, async ops) | no per-turn write: the bridge ingests notes and projects Hindsight, deliberate notes come from `vault_write` |
| `on_memory_write` | `inner.on_memory_write` (mirror built-in memory) | - |
| `on_session_switch` / `on_pre_compress` / `on_turn_start` / `on_delegation` / `on_session_end` / `shutdown` | forwarded where the inner provider implements them; checkpoint API version mirrored (`2`) | `on_session_end` spawns a bridge sync so the session's memories project into the vault promptly |
| `initialize` | `inner.initialize(session_id, **kwargs)` | bridge sync spawn (detached, debounced 20 s) |
| tools | `hindsight_retain`, `hindsight_recall`, `hindsight_reflect`, `hindsight_search_pages`, `hindsight_read_page`, `hindsight_list_pages` (delegated) | `vault_search`, `vault_get`, `vault_multi_get`, `vault_write`, `vault_reindex`, `vault_status`, `vault_standup` + `/vault` slash command |
| bridge | - | `~/.hermes/bin/vault_hindsight_bridge.py sync --quiet` at session start, session end, after `vault_write` / `vault_reindex` (debounce via `status.json` last sync) |

Failure isolation: if the Hindsight plugin is missing or the daemon is down the
provider runs vault-only (vault map, vault recall, vault tools still work,
`recall_status` reports `Obsidian`); if the vault is missing Hindsight still
works. Neither side raises into the agent loop.

### What the vault layer reads and skips

* Reads markdown files under the vault root by walking the tree; parses the
  small YAML frontmatter subset (`title`, `tags`, `hindsight`, `generated`, `id`).
* Skips dot-directories (`.obsidian`, `.git`), `node_modules`, `templates/`.
* For **automatic recall** it also skips bridge-generated notes
  (`agent-memory/hindsight/**`, they duplicate the Hindsight recall), notes with
  `hindsight: off`, and notes that look like secrets (same patterns as the
  bridge: `_SECRET_NAME_RE`, `_SECRET_SUFFIXES`, `_SECRET_CONTENT_RE`).
* `vault_search` searches generated notes too (labelled `generated: true`) and
  hides secret-looking notes unless `include_private`.

### Write safety (`vault_write`)

* Default target `notes/<slug>.md`; explicit `folder` or `path` allowed.
* Refuses path traversal / absolute paths / dot-directories / anything outside
  the vault (resolved path must stay under the vault root).
* Refuses `agent-memory/hindsight/**` and any note whose frontmatter is
  `generated: hindsight`: those are bridge-owned, and editing them in Obsidian
  is the user-correction channel the bridge records; an agent write there would
  launder an agent edit as a user correction.
* Modes: `create` (fails if exists), `append`, `replace` (keeps frontmatter,
  refreshes `updated:`). Atomic write (temp file in the same folder + `fsync` +
  `os.replace`).

## 2. Wiring changes made (2027-01-01)

- [x] New plugin `plugins/obsidian-hindsight/` in the pack repo, synced to
      `~/.hermes/plugins/obsidian-hindsight` (diff -rq clean, `__pycache__` excluded).
      Files: `__init__.py`, `vault_layer.py`, `plugin.yaml`, `README.md`, `tests/`.
- [x] `memory.provider: obsidian-hindsight` (`hermes config set`, comment-preserving;
      backup `~/.hermes/config.yaml.bak-before-obsidian-hindsight-20270101-194503`).
- [x] `hermes plugins disable hermes-vault` - the legacy QMD task plugin is no
      longer the Obsidian integration (it had registered 6 `vault_*` tools as
      registry tools the model had to choose to call). Hermes also removed
      `vault` from `platform_toolsets` for cli/discord.
- [x] `hermes-vault` added to `~/.hermes/state/pack-plugins-optout` so
      `tools/enable-pack-plugins.sh` (run by `survive.sh`) does not re-enable it.
- [x] `obsidian-hindsight` enabled in `plugins.enabled` by
      `tools/enable-pack-plugins.sh` (visible in `hermes plugins list`).
      Hermes classifies it `exclusive` (memory-provider markers), so the general
      plugin manager never imports it; activation is only via `memory.provider`.
- [x] `hermes memory status` → `Provider: obsidian-hindsight`, `Status: available`,
      `obsidian-hindsight ... ← active`.
- [x] `hermes plugins validate ~/.hermes/plugins/obsidian-hindsight` → passed
      (one informational warning: `plugins.memory` is a private core import per
      catalog rule 9; it is the sanctioned loader seam the agent itself uses).
- [x] Pack completeness gate: `bash tools/verify-pack-completeness.sh --quiet`
      → `PACK COMPLETE - 21 plugins, 183 declared tools, all checks passed`
      (`tools/sync_plugin_capabilities.py --only obsidian-hindsight` wrote the
      empty `provides_*` lists; a memory provider registers no general tools,
      its tools come from the `MemoryProvider` instance).

## 3. Verification (run 2027-01-01)

Unit tests (24, stdlib unittest, temp vault + fake inner provider):

    cd ~/hermes-ultimate-coding/plugins/obsidian-hindsight
    "$(bash ~/hermes-ultimate-coding/tools/hermes-runtime-python.sh)" -m unittest discover -s tests
    -> Ran 24 tests ... OK

Covers: scan/skip rules, recall ranking + skip generated/off/secret, empty recall
for unrelated queries, excerpt bound, get by title/path/ambiguous, multi-get,
write create/append/replace, refusal of generated/escaping/dot paths, written
note becomes recallable, status/standup, frontmatter split; provider: both blocks
in the system prompt + vault map, prefetch merges vault first then Hindsight,
combined recall status counting, vault-only status, queue_prefetch/sync_turn
delegation, tool schema union (13 names), tool routing, generated refusal via
tool, status tool, hook delegation (incl. `require_checkpoint=True` →
`checkpointed`), vault-only mode when Hindsight is absent (7 tools, no Hindsight
block, `Obsidian` status, no-ops safe, checkpoint raises when required), shutdown.

Real Hermes MemoryManager path (runtime python, real config + real daemon):

    configured provider: obsidian-hindsight
    registered providers: ['obsidian-hindsight']
    initialize_for_agent: True 1.30s
    system prompt block chars: 2650 | has Hindsight: True | has Vault: True
    tools (13): hindsight_retain, hindsight_recall, hindsight_reflect,
      hindsight_search_pages, hindsight_read_page, hindsight_list_pages,
      vault_search, vault_get, vault_multi_get, vault_write, vault_reindex,
      vault_status, vault_standup
    prefetch: 0.93s chars=24441 vault=True hindsight=True
    recall indicator: 💭 Hindsight + Obsidian - recalled 132 memories
    handle_tool_call vault_search("hindsight bridge") -> 3 hits, first
      work/active/Vault Hindsight Bridge.md

Real CLI session (`hermes -z "Reply with exactly: OK"` → `OK`):

    agent.log: Memory provider 'obsidian-hindsight' registered (13 tools)
    agent.log: obsidian-hindsight initialized: vault=/home/lot399/vault,
               hindsight=HindsightMemoryProvider (checkpoint api v2)
    agent.log: Memory provider 'obsidian-hindsight' activated

Tool call through the real agent loop (`hermes -z "Use your vault_search tool
with query 'Hindsight bridge' and reply with just the first result path."`):

    answer: work/active/Vault Hindsight Bridge.md

Bridge sync spawned by the provider (vault-hindsight-bridge.log):

    19:49:56 sync done in 0.12s ... ok true     (session start, provider spawn)
    19:51:51 sync done in 0.13s ... ok true     (session end, provider spawn)
    (3-minute timer syncs continue every :36)

## 4. Operational notes

* Env knobs (see README): `OBSIDIAN_HINDSIGHT_RECALL_NOTES` (3),
  `OBSIDIAN_HINDSIGHT_RECALL_CHARS` (480), `OBSIDIAN_HINDSIGHT_RECALL_MIN_RATIO`
  (0.25), `OBSIDIAN_HINDSIGHT_WRITE_FOLDER` (notes),
  `OBSIDIAN_HINDSIGHT_BRIDGE_SYNC` (1), `OBSIDIAN_HINDSIGHT_BRIDGE_DEBOUNCE` (20 s),
  `OBSIDIAN_HINDSIGHT_BRIDGE_SCRIPT`, vault root via `HERMES_VAULT_DIR`
  (already in `~/.hermes/.env`) or `~/vault`.
* The `hindsight` provider plugin must stay installed: it is the engine this
  provider delegates to. `hermes plugins install hindsight` restores it; if it
  is missing the provider logs and runs vault-only.
* Revert: `hermes config set memory.provider hindsight` (or leave
  `obsidian-hindsight`); `hermes plugins enable hermes-vault` and remove
  `hermes-vault` from `~/.hermes/state/pack-plugins-optout` to return to the old
  QMD task plugin.
* Bridge sync is triggered by the provider at session boundaries (the
  hermes-vault plugin's old session-start hook is gone with the disabled plugin);
  the 3-minute `hermes-vault-bridge.timer` is unchanged and still the backstop.

## 5. Known limits (by design)

* One external provider at a time is a Hermes core rule; this plugin is the
  single slot and composes both layers. A second external provider cannot be
  added without a core change.
* Vault recall is lexical (BM25-style) over the note files, not semantic: it is
  millisecond-fast, always fresh, and needs no QMD/embedding model. QMD hybrid
  search remains available through `vault_reindex` / qmd itself for manual use.
* Generated notes under `agent-memory/hindsight/` are never injected as vault
  hits (they would duplicate Hindsight recall); Hindsight recall covers them.
* No automatic per-turn note writing: Hindsight already retains every turn; the
  vault is the deliberate surface (user edits + explicit `vault_write`).
* The `/vault` slash command resolves the vault from the process env; the
  provider's own tools use the provider's bound vault dir (per profile).

## 6. Follow-up (2027-01-01 evening): dependency env rebuild

Symptom after a Hermes auto-update rebuilt the venv: in the new session the vault
half worked (vault notes injected, vault tools OK) but the Hindsight half logged
"Hindsight local mode disabled ... No module named 'hindsight_client'" and the
injected Hindsight block said "Memory lookup failed this turn".

Root cause: the package manager installs the ACTIVE memory provider's declared
dependencies into a rebuilt environment (`pm.plugins_state.enabled_selection` adds
the active provider to the member union). When memory.provider moved from
`hindsight` to `obsidian-hindsight`, the hindsight plugin left the union, so the
update's new env was built without hindsight-client / hindsight-embed.

Fix: `plugins/obsidian-hindsight/pyproject.toml` declares the same two packages
(hindsight-client>=0.10.1,<2 and hindsight-embed>=0.10.3,<2), then `hermes pm install`
rebuilt the env (2b2a6a56...) with both installed; a fresh harness on that env
shows the inner HindsightMemoryProvider in local_embedded mode, prefetch returning
vault notes + Hindsight recall, recall_status "Hindsight + Obsidian" 118 memories.
The running gateway must restart (SIGUSR1 / new session) to adopt the new env.

## 7. Adversarial sweep (2027-01-01, after the gateway reload)

Reviewed the whole integration from the inside (provider lifecycle, recall quality,
write path, concurrency, failure isolation, dependency ownership, backup surface,
prompt guidance) and the outside (Hermes MemoryManager timeouts/stuck-call gate,
bridge, package manager, gates). Defects found and fixed, each covered by a test:

1. Slow Hindsight could erase the vault recall. Hermes bounds a provider's whole
   prefetch at 8 s and then skips that provider while the stuck call runs
   (_StuckCallGate). The single blocking call to inner.prefetch was a path to losing
   both layers. Now inner.prefetch runs in its own daemon thread under a 4 s deadline
   (OBSIDIAN_HINDSIGHT_INNER_PREFETCH_TIMEOUT, clamped 0.5-6.0); on timeout the vault
   block is still returned, recall_status hides the stale inner status for that turn,
   and a still-running previous call is not stacked (only queue_prefetch is sent).
   Test: SlowInner (1.2 s) with 0.3 s budget -> prefetch < 0.9 s, vault present,
   Hindsight absent, status Obsidian, one inner call + one queue_prefetch on a second
   turn.
2. Noisy per-turn vault recall. The old gate was relative-only, so nearly every
   generic prompt injected the same 3 loosely related notes (coverage 0.14-0.18).
   Recall is now quality-gated on an idf-normalised relevance (>= 1.5) and query
   coverage (>= 0.25); vault_search stays ungated. Re-measured on the real vault:
   (see section 13 for the later gate change: default relevance 1.8 and coverage
   measured only over query terms present in the vault)
   "write the code for the landing page hero section" -> [], "why is the site slow
   today" -> [], "I just restarted this session. Verify now" -> [], "update the nma
   feed ranking" -> []; "how do I restart the gateway" -> Hermes Stack (2.49, cov 1.0)
   + Patterns (1.53); "what did we decide about payments for myMOE" -> Key Decisions
   (2.6) + Memories (1.96); "tell me about the host hardware" -> Host r730-001 (4.18);
   "hindsight memory provider" -> the three provider notes (25.6/25.4/14.4).
3. vault_write could overwrite a file it could not see. Existence was checked via the
   scan, which skips notes over the size limit; a 250 KB note therefore looked new and
   mode create would have renamed over it. Now the target file is stat'ed and read
   directly, and an existing unreadable/oversized file is refused with a message.
   Test: 5 KB note with a 500 byte limit, create and replace both refused, bytes intact.
4. vault_write cross-process race. Two sessions (gateway + CLI) appending the same
   note could lose one append. Read-modify-write now runs under the in-process RLock
   plus fcntl.flock on ~/.hermes/state/obsidian-hindsight/write.lock (override
   OBSIDIAN_HINDSIGHT_LOCK_FILE). Test: 8 threads appending -> all 8 lines present.
5. Dot segments in paths. Only the first path segment was checked, so notes/.hidden.md
   was allowed; every dot segment is now refused.
6. Origin of written notes. Created notes carry origin: hermes-agent; append/replace
   on a user-authored note returns a warning and origin user. Test caught the first
   version returning the raw frontmatter value ("hermes-agent") where create returned
   "agent"; normalised.
7. vault_get had no size bound (up to the 256 KB scan limit per call). Default body
   cap now 32768 chars (OBSIDIAN_HINDSIGHT_GET_CHARS) with truncated: true and chars;
   the tool accepts max_chars.
8. scan() followed file symlinks anywhere. A symlink inside the vault pointing outside
   it could be read into recall/search; symlinks are now read only when they resolve
   inside the vault.
9. Prompt guidance. The vault block now says to append/replace only notes the agent
   did not create when the user asked for that edit, and that agent-created notes carry
   origin: hermes-agent.
10. backup_paths missed the bridge state directory (~/.hermes/state/vault-hindsight-bridge);
    now included so a restore keeps the bridge ledger and shadow copies.
11. Dependency ownership after a memory.provider switch (see section 6): pyproject.toml
    now declares hindsight-client>=0.10.1,<2 and hindsight-embed>=0.10.3,<2; pm reads
    them for the active provider (pm.plugin_declarations.read_python_declaration) and
    the rebuilt env 2b2a6a56 has both installed.

Verification after the fixes (runtime env 2b2a6a56, real vault, live daemon):
- 36 unit tests pass (24 before, 12 new).
- Harness: inner mode local_embedded available; prefetch 1.36 s, 24173 chars, vault
  and Hindsight present; recall_status "Hindsight + Obsidian" count 110; 13 tools;
  get_config_schema returns the Hindsight fields; /vault search returns the bridge
  note; vault_search("hindsight bridge") -> 3 hits, first Vault Hindsight Bridge.md.
- verify-pack-completeness: PACK COMPLETE (21 plugins). hermes plugins validate:
  passed. survive.sh --check: stack complete.

Known limits kept as design: vault recall is lexical (ms, no index, no embedding
model); generated notes never injected; no automatic per-turn vault writes; one
external memory provider slot.

## 8. Adversarial sweep round 2 (2027-01-01, after the 20:49 reload)

New ground this round: Hermes CLI integration surface, method-level parity with the
inner Hindsight provider, cross-process behaviour, concurrency, docs and skill drift.

1. post_setup was not forwarded. hermes_cli/memory_setup._post_setup_hook calls
   provider.post_setup(hermes_home, config) when the provider defines one; the inner
   Hindsight provider uses it to run its setup wizard (mode, bank, deps). Without the
   forward, `hermes memory setup obsidian-hindsight` would silently skip the wizard.
   Added forward (no inner -> no-op). Verified: memory_setup._get_available_providers()
   lists obsidian-hindsight with has post_setup True, 53 config schema fields.
2. read_only_tool_names was not forwarded. Implemented: inner names plus vault_search,
   vault_get, vault_multi_get, vault_status, vault_standup (vault_write and
   vault_reindex excluded). Returns 9 names; vault-only mode returns the 5 vault ones.
3. Method parity audited with AST: every public method the inner Hindsight provider
   defines is now implemented/forwarded by the provider (post_setup and
   read_only_tool_names were the only two gaps; on_profile_created/on_profile_renamed
   are base no-ops and the inner does not implement them either).
4. Doc/skill drift: README install snippet (hardcoded cp list) lacked obsidian-hindsight,
   the plugin table had no obsidian-hindsight row, and the bridge wiring paragraph still
   named the hermes-vault on_session_start hook; the hermes-vault skill still said it
   works with the hermes-vault plugin. All corrected. install-ultimate.sh copies
   plugins/*/ dynamically, so a fresh machine gets obsidian-hindsight either way.
5. Cross-process write lock proven for real: 4 separate python processes x 10 appends
   to one note -> 0 lost lines (fcntl.flock under the RLock).
6. Concurrency stress on the real vault: 48 parallel prefetch + vault_search + vault_get
   calls across 6 queries -> 0 errors, 0.65 s total, 0.64 s max per call.
7. Live checks: hermes doctor "obsidian-hindsight provider active"; every session since
   the 20:49 reload shows registered (13 tools), initialized (vault + Hindsight checkpoint
   api v2), activated; agent.log 12092-12095. hermes memory status active.
8. Stray-file check on the installed copy (diff -rq repo vs ~/.hermes/plugins clean after
   removing two test files a manual cp had placed in the plugin root); installed copy
   identical to the repo.

Tests: 37 unit tests pass.

## 9. Adversarial sweep round 3 (2027-01-01, durability + hook parity + edges)

New ground: the real Hermes hook call signatures, the box's own backup/versioning,
test isolation, and tool input edges. Found and fixed:

1. Inner-prefetch claim race (in the round-2 fix): the worker thread was created under
   the lock but started after releasing it; a thread that is created but not started
   reports is_alive() False, so a second concurrent caller could claim and start a
   second inner call. Now the thread is started inside the lock. Test: 6 concurrent
   prefetch calls against a 0.8 s fake inner -> exactly one inner prefetch, the rest
   queue_prefetch; stable across 3 runs.
2. prefetch(query=None): query is now coerced to str at entry so an empty prompt never
   reaches the inner provider as None. Test covers None with fast and slow inner.
3. vault_multi_get had no bound: 10 titles max per call now (default 32 KB body cap
   each), skipped count returned. Test: 14 titles -> 10 notes + skipped 4.
4. Test isolation: the provider test classes leaked HERMES_VAULT_DIR and
   OBSIDIAN_HINDSIGHT_BRIDGE_SYNC into later tests (a command test then read the real
   vault). tearDown now restores both. 42 unit tests, stable over 3 runs.
5. Hook signature parity checked against every core call site (memory_manager,
   turn_context): on_turn_start(turn_number, message, **kwargs incl model/author_id/
   author_name/author_is_bot/previous_message), on_session_switch(parent_session_id,
   reset, **kwargs), on_pre_compress(messages, **kwargs), on_memory_write(action,
   target, content, metadata=), on_delegation(task, result, child_session_id=,
   **kwargs), on_session_end(messages), prefetch/queue_prefetch(query, session_id=),
   register_memory_provider + register_command. All match; on_turn_start forwards
   **kwargs and compares hooks against MemoryProvider.on_turn_start so base no-ops
   are skipped like the inner does.
6. Plugin entry + /vault command covered by tests: register(ctx) registers the
   provider and the vault command; _cmd_vault help/unknown/empty-search never raise.
7. Backup coverage (box_backup.sh daily tar): the vault (hermes-vault.tgz), the
   Hindsight embedded PG dump (5435-hindsight.dump) and ~/.hindsight were already
   archived, but ~/.hermes/state/vault-hindsight-bridge (ledger, shadow copies,
   status; 52 KB) was not. Added to hermes-and-ssh.tgz; verified the tar command
   packs 9 entries from that path with exit 0. Weekly git bundles cover every
   ~/*/ repo (hermes-ultimate-coding, vault), so the plugin source is recoverable.
8. Vault snapshots verified live: hermes-vault-index.sh commits every change
   (git add -A) every 15 min; snapshots at 20:05, 20:51, 21:06, 21:21 include the new
   note and note edits; git snapshot of the generated tree is separate.
9. Runtime check after the 21:06 reload: gateway PID 1382769 started 21:06:35, after
   the 21:04:29 plugin install and the 21:05:29 commit 67ada77, so the running process
   carries post_setup + read_only_tool_names; sessions at 21:22 and 21:23 log
   obsidian-hindsight initialized and activated.
10. Huge-query cost measured on the real vault: a 68,800-char query recalls in 9 ms
    (normal query 2 ms); the vault block itself is capped at 3 notes
    x 480 chars so no query can grow the injected context.

Tests: 42 unit tests pass (3 consecutive runs).

## 10. Adversarial sweep round 4 (2027-01-02, fresh-install path, scale, empty vault, data edges)

1. vault_write size loophole: a note larger than the scanner limit (256 KB) was written,
   then invisible to scan/recall/search and impossible to rewrite. write_note now refuses
   any note whose bytes would exceed max_note_bytes (append crossing the limit refused,
   original kept). Test added.
2. Fresh-machine install gap: install-ultimate.sh copied and enabled plugins but never
   installed the `hindsight` engine or selected the memory provider, so a new machine
   would run obsidian-hindsight vault-only. Added Step 5c: installs the catalog `hindsight`
   provider non-interactively when its directory is missing, sets memory.provider to
   obsidian-hindsight when unset or still `hindsight`, leaves any other provider choice
   alone. README documents the three commands.
3. Scale and edge checks on synthetic vaults: 2,000 notes -> recall 0.177 s cold, 0.046 s
   cached, search 0.038 s; empty vault -> recall [], search [], standup "Vault is empty.";
   invalid UTF-8 with CRLF frontmatter -> note scanned with title intact.
4. Live checks: gateway PID 1433720 started 21:30:06 (after 2e7105c); sessions at 03:27
   and 05:57 log obsidian-hindsight registered (13 tools), initialized, activated; bridge
   syncs 0.13 s ok; errors.log carries only Hindsight's own "server retain visibility
   timed out after 10.0s" warnings (inner prefetch wait; our 4 s bound keeps vault recall
   intact) and no obsidian-hindsight warnings or errors.
5. Environment facts: rebuilt env 2b2a6a56 has hindsight_client and hindsight_embed 1.4.1
   and no pytest (the dev dependency group is not installed by the package manager);
   ~/.hermes/profiles is empty (single profile); hermes plugins validate passed;
   hermes config check clean (the `vault` toolset entry in platform_toolsets is still a
   known toolset name and inert while hermes-vault is disabled).
6. Hindsight retain still flows through the provider: this session's memory context
   contains facts extracted from turns made today.

Tests: 43 unit tests pass.

## 11. Adversarial sweep round 5 (2027-01-02, reload mechanics + input edges + slug collisions)

1. Reload mechanics: SIGUSR1 is "restart when idle" (gateway/restart_when_idle.py). The 06:01:36
   reload became a pending restart that never committed because the gateway kept counting a
   previous chat-turn agent as running: `hermes gateway status` showed "Gateway draining for
   restart (3 active agents)" with a stale session agent (6291f25...) "running 9m47s". The
   running gateway (PID 1433720, started 21:30:06) therefore has round-3 code (2e7105c) but not
   the round-4 note-size guard (57f8ebe) or the round-5 fixes. Also `systemctl --user kill -s
   SIGUSR1` signals the whole control group: the owner-death supervisor child died (status -10,
   self-restarted). Correct procedure: signal only the main process (`systemctl --user kill
   --kill-whom=main -s SIGUSR1 hermes-gateway`) or `hermes gateway restart` from outside the
   gateway; when a pending restart is blocked by active/stale agents, a service restart
   (`systemctl --user restart hermes-gateway`, SIGTERM immediate stop) re-execs with the
   current plugin files. Check with `hermes gateway status` for "draining for restart".
   Scheduled a real service restart so all current plugin code is live.
2. handle_tool_call: non-dict args (None, list) now coerce to {} instead of raising; tool calls
   with empty or wrongly typed args across all 7 vault tools return JSON errors or results,
   never an exception (vault_write coerces numeric content, mode is case-insensitive, unknown
   mode rejected, vault_multi_get accepts a dict as its key list).
3. Slug collision: a title with no ASCII letters or digits (CJK) collapsed to the same
   notes/note.md slug, so a second such note failed with "note already exists". _slugify now
   falls back to note-<sha1-6> for non-empty titles with no ASCII alnum (empty title stays
   "note"). Test added: two CJK titles get distinct paths.
4. _vault_tool wraps every vault tool in try/except returning a JSON error string; bridge CLI
   accepts --vault (spawn argument matches argparse).
5. 45 unit tests pass.

## 12. Adversarial sweep round 6 (2027-01-02, live trio check, vault_write duplicate, built-in memory saturation)

1. LIVE E2E found a real vault_write defect: vault_write(mode=append, title="Obsidian
   Hindsight Memory Provider.md") on the live vault created a SECOND note
   work/active/obsidian-hindsight-memory-provider-md.md (the slug of the .md-suffixed title)
   instead of appending to the existing space-named note, so two notes shared one title.
   FIX: title lookup strips a trailing .md and matches existing notes by title or file stem
   with case/spacing/underscore/hyphen normalisation (VaultLayer._find_by_title); append and
   replace without a path resolve to the existing note; create with an existing title refuses
   and names the path; an ambiguous title lists the candidates and asks for a path. Test
   added. The duplicate was deleted; the bridge saw the removal and deleted the Hindsight
   document once its delete operation finished (verified: 14 vault docs, duplicate gone).
2. The same live call proved the write -> bridge -> Hindsight loop: the new note was retained
   within about 20 s (552 chars), re-retained after the edit (5304 chars), and the deleted
   duplicate was removed in Hindsight (sync summary deleted 1; pending deletes emptied).
3. Built-in memory was saturated: MEMORY.md 439,955/440,000 chars (99.99%) in 453 entries, so
   the budget rejected new facts. 249 entries described the RAW/rAthena game stack that is
   absent since the 2026-10-03 reinstall (the first entry already stated this). They were
   archived to ~/.hermes/memories/MEMORY-ARCHIVE-raw-game-stack.md (261 KB, full text kept,
   not injected; the lessons live in the skills), leaving MEMORY.md at 183,391 chars (41%);
   a memory add then succeeded (entry_count 206). Backup: MEMORY.md.bak-consolidate-20270102-061648.
4. Trio utilisation verified: built-in MEMORY.md/USER.md (authority 1); vault notes
   (authority 2: 14 notes, 4 generated, bridge ok 14 tracked, pending deletes 0,
   hindsight_healthy true); Hindsight bank hermes (authority 3: healthy on :9177, 10,694
   nodes = 2,774 experience + 7,129 observation + 791 world, 346,275 links, 56 documents,
   14 vault documents, last write 22:17 UTC). Harness prefetch for a vault-relevant query
   returns BOTH the Hindsight block and the Obsidian vault block in 0.62 s; the provider
   prompt block states the authority order (built-in > vault > Hindsight); all 13 memory
   tools (6 hindsight_*, 7 vault_*) are exposed in the live session.
5. Reload state: the gateway (PID 1433720, 21:30:06) still runs the round-1..3 module because
   load_plugin_module reuses sys.modules; the pending restart-when-idle is blocked by a stale
   chat-turn agent; the control-socket reload-plugins reloads the plugin package, not the
   memory-provider module copy. A service restart was scheduled after this turn's reply.
6. 46 unit tests pass.
7. Hindsight had 11 failed retain/batch_retain/consolidation operations from the 19:23-19:32
   +08 window on 2027-01-01 (the LLM usage-limit window). All were retried through
   POST /v1/default/banks/hermes/operations/{id}/retry (10 accepted, 1 already retrying):
   failed operations went 11 -> 0, nodes 10,694 -> 10,705, pending 1. The 11 session
   documents are back in the graph.

## 13. Adversarial sweep round 7 (2027-01-02, trio verification: vault gate rejected an on-topic prompt)

1. Checking the trio on the user's own question ("Also verify if hindsights+obsidian+builtin
   hermes memory combo are being fully synergized and utilized") showed the per-turn vault
   recall returned [] for that exact prompt: the coverage denominator summed idf over ALL
   query terms, including out-of-vocabulary ones (df 0, idf ~3.4, the highest), so on-topic
   words with high df (idf 0.1-0.4) could never reach the 0.25 coverage floor. FIX: total_idf
   sums only query terms that exist in the vault; mean_idf (score normalisation) unchanged.
   The exact prompt now recalls Obsidian Hindsight Memory Provider (relevance 6.34,
   coverage 0.51), Hindsight Memory Provider (4.56), Vault Hindsight Bridge (3.92, 1.0). Test
   added: out-of-vocabulary filler words around topic words still recall.
2. After the fix one weak unrelated match appeared ("why is the site slow today" -> Patterns,
   relevance 1.52), so the default recall_min_score moved 1.5 -> 1.8 (env knob unchanged):
   re-measured, unrelated prompts [] ("write the code for the landing page hero section",
   "I just restarted this session. Verify now", "update the nma feed ranking", "what is the
   capital of France"), "how do I restart the gateway" -> Hermes Stack only (2.56),
   "payments for myMOE" -> Key Decisions (2.94), "host hardware" -> Host r730-001 (5.86), the
   topic prompt -> 3 notes (lowest 3.92). 47 unit tests.
3. Trio state at verification (06:26-06:30 +08): built-in MEMORY.md 183,391 chars (206
   entries, 41%) with the archive pointer; USER.md 89,112 (159 entries, 32%). Live tools
   answered through the provider: vault_status (provider obsidian-hindsight, notes 14,
   generated 4, bridge ok 14 tracked, errors 0, pending deletes 0, last sync 06:25:51,
   hindsight loaded), vault_search (5 hits incl. the generated snapshot flagged
   generated:true), hindsight_recall (108 facts). Harness: prompt block has "# Hindsight
   Memory", "# Obsidian Vault Memory" and the "built-in MEMORY.md / USER.md" authority line;
   prefetch for a vault query returned both blocks in 0.73 s with vault notes FIRST then
   Hindsight (authority order); recall_status "Hindsight + Obsidian", count 117; 13 tools.
   Hindsight bank: 10,833 nodes (2,810 experience, 7,225 observation, 798 world), 351,390
   links, 55 documents, pending 0, failed 0, last write 22:25 UTC.
4. Cross-layer loop evidence: the round-6 MEMORY.md addition reappeared as the top Hindsight
   observation (turn retention feeds Hindsight); the round-6 vault note edit was retained
   in Hindsight (vault doc updated 22:19 UTC, 19 memory units); the deleted duplicate was
   removed from Hindsight; vault documents are in 1:1 with vault notes (14/14 tracked ok);
   the bridge projects Hindsight back into the vault as the 4 generated files.
5. Live module in the gateway PID 1433720 (21:30:06) is still pre-round-4; the pending
   restart-when-idle remains queued (2 active agents at last check).

## 14. Adversarial sweep round 8 (2027-01-02, remaining tools, prompt privacy, oversized-note visibility)

1. All 13 tools now exercised through the live provider: vault_status, vault_search,
   vault_multi_get (2 notes returned, 1 clean "note not found" error), vault_standup (North
   Star, Active Work, Memories, Recently updated notes), hindsight_recall (108 facts),
   hindsight_search_pages and hindsight_list_pages (both answered: no pages yet). Tool
   schema parity checked: the inner provider exposes 6 tools, ours 13 = those 6 + 7 vault
   tools, zero inner tools missing; get_config_schema returns 53 fields; post_setup and
   save_config callable.
2. Prompt block listed secret-looking notes in its "Authored notes" list (path, title, date)
   even though recall and search already exclude them. FIX: secret notes are dropped from the
   list and replaced by a count ("Hidden private notes: N secret-looking note(s) ...");
   vault_get still reads one by path when the user names it. Test added.
3. A note above the scanner limit (256 KB) was skipped silently: scan() now records the paths
   (capped 50) and status() reports skipped_large {count, paths}, so an oversized note is
   visibly skipped, not missing. Test added; live vault skipped_large count 0.
4. Provider shutdown measured 0.00 s in the harness and the process exited (the Hindsight
   daemon-start thread is a daemon); one earlier harness probe hung at exit and did not
   reproduce, noted as an unconfirmed harness artifact.
5. Timers: hermes-vault-bridge.timer active (runs every 3 minutes, last 06:30:19, next
   06:33:19). At 06:33:27 the gateway still reported the pending restart with only this
   turn listed as an active agent, so the restart-when-idle is expected to fire right after
   this turn ends (loads rounds 4 to 8).
6. 49 unit tests pass.

## 15. Adversarial sweep round 9 (2027-01-02, restart blocker diagnosed, stuck inner-prefetch abandon)

1. The pending restart had not fired because the gateway was waiting on ANOTHER live session:
   the control verb active-work showed a second chat agent (session local-05a8f2e9..., elapsed
   34 min, 54 API calls, idle 8.9 s, current tool terminal) from a second CLI process (pid
   2371694, session 20270102_060130_23e840, title "You are optimizing and benchmarking a
   local AI..."). The journal line "Restart still waiting after 1800s; live work is NOT
   interrupted" is the same fact: the restart-when-idle is armed and will fire at the first
   idle window after that turn ends. Forcing it would interrupt that live work, so it is
   left armed. Diagnosis path: hermes gateway status, journalctl, and
   query_gateway_control(home, "active-work") which returns each agent's elapsed_s and idle_s.
2. Robustness hole closed: a Hindsight prefetch thread that never returns (hung socket inside
   the inner provider) would have stayed alive forever, so every later prefetch took the busy
   path (queue_prefetch only) and the composed provider would return vault-only results for
   the rest of the process. New env knob OBSIDIAN_HINDSIGHT_INNER_STUCK_AFTER (default 90 s,
   clamped 5-600 s): a thread older than that is abandoned (daemon) and a fresh prefetch
   starts, with one warning. Test added: blocking inner gives 1 prefetch on the first call,
   stays at 1 on a second call while young, and starts a second prefetch once the recorded
   start is aged past the limit.
3. 50 unit tests pass.

## 16. Docs sync (2027-01-02, sweep round 10)

Docs drift found and fixed after rounds 7 to 9 changed defaults and added a knob:
- checklist section 7 footnote now points to the round-13 gate change (relevance default
  1.8, coverage over in-vault terms only);
- README env-knob line now names OBSIDIAN_HINDSIGHT_INNER_STUCK_AFTER;
- vault note work/active/Obsidian Hindsight Memory Provider.md knob list and test count
  brought up to date.

Current defaults (source of truth = vault_layer.py / __init__.py):
OBSIDIAN_HINDSIGHT_RECALL_NOTES 3, RECALL_CHARS 480, RECALL_MIN_RATIO 0.25,
RECALL_MIN_SCORE 1.8, RECALL_MIN_COVERAGE 0.25, GET_CHARS 32768,
INNER_PREFETCH_TIMEOUT 4.0 (clamp 0.5-6), INNER_STUCK_AFTER 90 (clamp 5-600),
LOCK_FILE ~/.hermes/state/obsidian-hindsight/write.lock, WRITE_FOLDER notes,
BRIDGE_SYNC 1, BRIDGE_DEBOUNCE 20, BRIDGE_SCRIPT ~/.hermes/bin/vault_hindsight_bridge.py.
Vault git snapshots every 15 min (06:06, 06:21, 06:36 latest); bridge-generated files
pending in the working tree are captured by the next snapshot.

## 17. Adversarial sweep round 11 (2027-01-02, fresh-machine duplicate vault toolset)

1. Fresh-machine wiring gap: the pack's old hermes-vault task plugin registers the same
   tool names the obsidian-hindsight memory provider now provides (vault_search, vault_get,
   vault_multi_get, vault_status, vault_standup, vault_write, vault_reindex). On this box
   hermes-vault was disabled by hand (plugins opt-out), but nothing in the installer or the
   enable script would have kept it off on a fresh machine: install Step 5b enables every
   pack plugin and Step 5c then selects obsidian-hindsight as the provider, leaving two
   vault_* registrations.
   FIX: tools/enable-pack-plugins.sh reads memory.provider and skips hermes-vault with
   "hermes-vault skipped (superseded by memory.provider=obsidian-hindsight)"; install Step 5c
   additionally records hermes-vault in ~/.hermes/state/pack-plugins-optout and runs
   hermes plugins disable hermes-vault when the provider is obsidian-hindsight. Sandbox
   test: provider obsidian-hindsight -> skipped, exit 0; provider hindsight -> "would
   enable: hermes-vault", exit 1. Live --check prints the skip line and 109 enabled names.
2. Real-session proof with the installed code: hermes -z "Reply with exactly: OK" returned
   OK at 06:47:19; agent.log shows "Memory provider 'obsidian-hindsight' registered (13
   tools)", "obsidian-hindsight initialized: vault=/home/lot399/vault, hindsight=
   HindsightMemoryProvider (checkpoint api v2)" and "Connected to embedded Hindsight
   daemon at http://127.0.0.1:9177". This is the round-9 installed code loaded by a fresh
   CLI process (the long-lived gateway PID 1433720 still waits for idle; the other live
   session, the GPU benchmark task, was at 45 min / 65 API calls).
3. hermes memory status: Built-in MEMORY.md/USER.md injection enabled, provider
   obsidian-hindsight installed and available. Bridge unit tests 13 pass (unittest, system
   python); plugin tests 50 pass; bridge copy in ~/.hermes/bin identical to tools/;
   bridge and vault-index timers enabled.

## 18. Shared memory across Hermes, Claude Code and Codex (2027-01-02, built and live-verified)

Built `shared-memory/` (an MCP stdio server) so all three agents read and write the same
vault and Hindsight bank while each keeps its own native rules.

1. Server: `shared-memory/shared_memory_mcp.py` (launcher `launch.sh <agent>` on the Hermes
   runtime python). Tools: memory_recall, note_search, note_get, note_write, memory_retain,
   memory_status. It imports the installed `obsidian-hindsight/vault_layer.py` (one vault
   implementation) and the Hindsight client (retain async, same mode as the provider), and
   reports Hindsight failures as `degraded` instead of failing the call.
2. Data rules implemented: every write tagged `source:<agent>` + `scope:global|project:<n>`
   (Hindsight `src:<agent>` + `scope:`); reads filter to global + requested project; the
   authority order sentence is returned in every recall and injected block.
3. Claude Code 2.1.358: `claude mcp add --scope user shared-memory -- bash .../launch.sh claude`
   (shows in `claude mcp list`); hooks written to ~/.claude/settings.json (SessionStart,
   UserPromptSubmit, SessionEnd) through `shared-memory/hook.sh <event>`, tested with real
   stdin payloads (valid hookSpecificOutput JSON, clean stderr; slash/tiny prompts silent).
4. Codex 0.171.0: `codex mcp add shared-memory -- bash .../launch.sh codex` (config.toml
   `[mcp_servers.shared-memory]`, `codex mcp list` enabled); ~/.codex/AGENTS.md written
   with the shared-memory rules.
5. Live round trip through the real MCP processes: claude wrote `notes/claude/shared-memory-
   roundtrip-probe.md`; codex recall found it; hermes recall found it plus codex's retained
   fact (tags `src:codex, scope:global`) and the bridge-ingested copy (`source:vault`,
   `vault-tag:source:claude`); codex retained an async Hindsight fact (operation id
   79a103de...) that hermes and claude both recalled with `src:codex`. Scope isolation:
   codex project note (`scope:project:hermes-ultimate-coding`) invisible to claude in
   `project:other-project`, visible in the matching project. SessionEnd hook queued a
   retain (`src:claude, scope:project:hermes-ultimate-coding, hook:session-end`).
6. Probe notes removed after the test; documentation note `work/active/shared-memory-across-
   agents-hermes-claude-code-codex.md` written; bridge tracked 15/15 notes, 0 errors.
7. Limits at verification time: a full Claude Code model turn and a Codex model turn could
   not be run (Claude weekly limit resets 13:00 +08; Codex usage limit resets Jan 23), so
   those two were proven via the MCP protocol (JSON-RPC as each agent), their registered
   config and the hook payloads, not via a model turn.
8. Installer wiring: `shared-memory/install.sh` (idempotent) called from install-ultimate.sh
   Step 5d and tools/survive.sh section 3e (`survive.sh --check` prints "shared-memory MCP
   server installed"). 6 unit tests in shared-memory/tests pass; bridge 13; plugin 50.

## 19. Adversarial sweep on shared-memory (2027-01-02, hook latency, hook timeout, merged hooks)

1. Hook latency: both launchers resolved the runtime python through
   tools/hermes-runtime-python.sh, which sources claude-code/launch.sh (~5 s): measured
   session-start 5.4 s, per-prompt hook 8.0-9.0 s. Replaced with
   shared-memory/_resolve_python.sh (cached path in ~/.hermes/state/shared-memory-python.txt,
   else the same facts.json read the resolver falls back to, else the full resolver):
   resolver 0.04 s, session-start 0.12 s, per-prompt hook 1.0-4.1 s (Hindsight recall itself
   measures 0.9 s warm, 2.4 s cold).
2. Prompt-hook bound: hooks build SharedMemory(hindsight_timeout=3.0) so a slow or
   GPU-starved Hindsight daemon cannot hold a user turn (the vault half answers at once);
   a degraded Hindsight line is no longer injected into prompt context (it would repeat on
   every prompt), memory_status still reports it.
3. install.sh now merges the three hook events: entries added by the user stay in the list,
   only our hook.sh entries are replaced (idempotent).
4. During the edit an aborted patch left launch.sh empty; restored and re-verified:
   launch.sh codex memory_status returns 15 notes, hindsight ok.
5. Tests: 7 in shared-memory/tests (hook timeout 3.0, degraded lines hidden from prompt
   context); plugin 50; bridge 13. PACK COMPLETE, survive --check ok.

## 20. Adversarial sweep round 13 (2027-01-02, hook privacy, probe cleanup, installer idempotency)

1. SessionEnd hook privacy: it retained the last user/assistant exchange verbatim, and
   Hindsight sends retained text to its LLM for fact extraction. Added redact_secrets():
   sk-/pk-/rk-/ghp_/gho_/xox*/AKIA/AIza/github_pat tokens, Bearer tokens, password/passwd/
   pwd/secret/token/api_key/access_key assignments and PEM private key blocks become
   [REDACTED]; trivial sessions (user and answer both under 20 chars) are not retained.
   Test added (8 shared-memory tests pass).
2. Probe cleanup: the two Hindsight documents created by the round-11 tests
   (codex retain e4ff09ea..., claude session-end 78021cb7...) were deleted through
   delete_documents; recall no longer returns the probe text. The live Hermes session
   document (local-b8979...) was left untouched.
3. Installer idempotency verified: `claude mcp get shared-memory` and `codex mcp get
   shared-memory` exit 0, and running install.sh again leaves ~/.claude/settings.json and
   ~/.codex/config.toml identical.
4. Gateway still runs PID 1433720 (started 2027-01-01 21:30:06) with its restart waiting
   on the other live session (checked 07:17).

## 21. Adversarial sweep round 14 (2027-01-02, resolver staleness, redaction proof, backup coverage)

1. _resolve_python.sh read its cached path before facts.json, so a hermes update that
   rotates the environment could keep pointing at the old interpreter while the old dir
   still existed. Reordered: facts.json (0.04 s) first, cache only as fallback. Verified
   0.04 s and launcher smoke (launch.sh claude memory_status: 15 notes, hindsight ok).
2. Redaction proved end-to-end: a SessionEnd hook fed a transcript containing
   sk-live-abcdefgh12345678 and password=hunter2; the retained Hindsight text contains
   neither (recall check leaked=False), the extracted fact only says two secret values
   were present. The probe document was deleted afterwards.
3. Backup coverage gap: box_backup.sh's hermes-and-ssh tar did not include the Claude Code
   and Codex wiring (~/.claude.json MCP entries, ~/.claude/settings.json hooks,
   ~/.claude/.credentials.json, ~/.codex/config.toml, ~/.codex/AGENTS.md, ~/.codex/auth.json)
   nor ~/.hermes/state/pack-plugins-optout and shared-memory-python.txt. Added to the tar
   list and verified with a dry tar listing (all 8 entries present). The box_backup.sh
   edit stays uncommitted with the repo's other pending changes.
4. Vault fallback: running the hooks with HERMES_VAULT_DIR unset still resolves ~/vault
   (session-start returns the 14-note map, 15th note documented); hook latency unchanged
   (prompt 2.45 s, Hindsight recall itself 1.0-1.1 s warm, max_tokens 300 vs 700 same).
