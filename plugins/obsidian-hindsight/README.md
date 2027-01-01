# obsidian-hindsight

One Hermes memory provider that composes **Hindsight** (the automatic working memory)
and the **Obsidian vault** (the deliberate, user-curated memory) so both run at once
alongside Hermes' built-in memory (MEMORY.md / USER.md).

Hermes allows one external memory provider at a time (`memory.provider`). This plugin
is that single provider; it delegates everything Hindsight-specific to the installed
`hindsight` provider (loaded through `plugins.memory.load_memory_provider`) and adds the
vault as a peer memory layer.

## What it does per turn

| Hook | Hindsight | Obsidian vault |
| --- | --- | --- |
| system prompt block | its own block + session context | vault map: path, layout, authored notes, authority rules |
| prefetch (before the turn) | Hindsight recall (delegated) | notes matching the message (fresh file scan, BM25) with excerpts |
| sync_turn (after the turn) | auto-retain (delegated) | no per-turn write: the bridge projects Hindsight and ingests notes |
| tools | `hindsight_*` (delegated) | `vault_search`, `vault_get`, `vault_multi_get`, `vault_write`, `vault_reindex`, `vault_status`, `vault_standup` |
| bridge sync | - | detached `vault_hindsight_bridge.py sync` at session start, session end, after `vault_write` / `vault_reindex` (debounced) |

Authority order stated to the model: built-in MEMORY.md / USER.md rules first, then
vault notes the user wrote or curated, then Hindsight's extracted observations.

## Install

The plugin lives in `~/.hermes/plugins/obsidian-hindsight` (synced from
`hermes-ultimate-coding/plugins/obsidian-hindsight` by `tools/survive.sh`). Activate it:

    hermes config set memory.provider obsidian-hindsight

The `hindsight` provider plugin must stay installed (it is the engine this provider
delegates to). If it is missing or down, the provider runs vault-only and logs why.

## Configuration (env)

| Variable | Default | Purpose |
| --- | --- | --- |
| `HERMES_VAULT_DIR` | `~/vault` | vault root (falls back to a `vault-manifest.json` walk-up) |
| `OBSIDIAN_HINDSIGHT_RECALL_NOTES` | `3` | vault notes injected per turn |
| `OBSIDIAN_HINDSIGHT_RECALL_CHARS` | `480` | excerpt length per note |
| `OBSIDIAN_HINDSIGHT_RECALL_MIN_RATIO` | `0.25` | drop hits below this fraction of the top score |
| `OBSIDIAN_HINDSIGHT_RECALL_MIN_SCORE` | `1.5` | per-turn recall gate: minimum relevance (score / query mean idf); explicit `vault_search` is not gated |
| `OBSIDIAN_HINDSIGHT_RECALL_MIN_COVERAGE` | `0.25` | per-turn recall gate: minimum share of the query idf a note must match |
| `OBSIDIAN_HINDSIGHT_GET_CHARS` | `32768` | default body cap for `vault_get` (sets `truncated: true`) |
| `OBSIDIAN_HINDSIGHT_INNER_PREFETCH_TIMEOUT` | `4.0` | max seconds the Hindsight half may take inside our prefetch (clamped 0.5-6.0) |
| `OBSIDIAN_HINDSIGHT_LOCK_FILE` | `~/.hermes/state/obsidian-hindsight/write.lock` | cross-process lock file for note writes |
| `OBSIDIAN_HINDSIGHT_WRITE_FOLDER` | `notes` | default folder for `vault_write` |
| `OBSIDIAN_HINDSIGHT_BRIDGE_SYNC` | `1` | spawn the bridge sync at session boundaries |
| `OBSIDIAN_HINDSIGHT_BRIDGE_DEBOUNCE` | `20` | seconds; skip a spawn when the bridge synced this recently |
| `OBSIDIAN_HINDSIGHT_BRIDGE_SCRIPT` | `~/.hermes/bin/vault_hindsight_bridge.py` | bridge script override |

## Safety and reliability

* Recall skips generated notes (`agent-memory/hindsight/`), notes flagged
  `hindsight: off`, files that look like secrets (same patterns the bridge uses),
  and symlinks that resolve outside the vault.
* Per-turn recall is quality-gated (minimum relevance and query coverage), so one
  common word cannot inject three unrelated notes on every message. Noise and
  repetition are verified against the real vault; `vault_search` stays ungated.
* The Hindsight half of `prefetch` runs under its own deadline (default 4 s, below
  Hermes' 8 s provider timeout and its stuck-call gate). If Hindsight is slow the
  vault block still lands that turn and Hindsight is picked up next turn; a
  previous slow call is never stacked (only `queue_prefetch` is sent).
* `vault_write` serialises the whole read-modify-write under an in-process lock
  plus `flock` on the lock file (gateway and CLI sessions can write at once).
  It refuses paths that escape the vault, dot segments, `agent-memory/hindsight/`
  (bridge-generated: edit those in Obsidian so the diff is recorded as a user
  correction), generated notes, and an existing file that is too large to read
  back safely (never silently overwritten). Writes are atomic (temp + fsync +
  rename). Agent-created notes carry `origin: hermes-agent` and the result says
  whether an existing note was user-authored.
* `vault_search` hides secret-looking notes unless asked; `vault_get` stays
  explicit and truncates at `OBSIDIAN_HINDSIGHT_GET_CHARS` (pass `max_chars`).
* `backup_paths()` covers the vault, `~/.hermes/hindsight`, `~/.hindsight` and the
  bridge state directory.
* `pyproject.toml` declares `hindsight-client` / `hindsight-embed` with the same
  bounds as the hindsight plugin, because Hermes' package manager installs only
  the active memory provider's declared dependencies into a rebuilt environment.

## Files

* `__init__.py` - `ObsidianHindsightProvider` (MemoryProvider) + `/vault` command
* `vault_layer.py` - scan, recall, read, write, status, standup, bridge helpers (stdlib)
* `pyproject.toml` - runtime dependency declaration for Hermes' package manager
* `tests/` - unit tests (`python3 -m unittest discover -s tests`)

Design notes and proofs: `~/hermes-ultimate-coding/docs/OBSIDIAN_HINDSIGHT_PROVIDER_CHECKLIST.md`.
