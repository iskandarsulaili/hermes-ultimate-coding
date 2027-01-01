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
| `OBSIDIAN_HINDSIGHT_WRITE_FOLDER` | `notes` | default folder for `vault_write` |
| `OBSIDIAN_HINDSIGHT_BRIDGE_SYNC` | `1` | spawn the bridge sync at session boundaries |
| `OBSIDIAN_HINDSIGHT_BRIDGE_DEBOUNCE` | `20` | seconds; skip a spawn when the bridge synced this recently |
| `OBSIDIAN_HINDSIGHT_BRIDGE_SCRIPT` | `~/.hermes/bin/vault_hindsight_bridge.py` | bridge script override |

## Safety

* Recall skips generated notes (`agent-memory/hindsight/`), notes flagged
  `hindsight: off`, and files that look like secrets (same patterns the bridge uses).
* `vault_write` refuses paths that escape the vault, refuses `agent-memory/hindsight/`
  (bridge-generated: edit those in Obsidian so the diff is recorded as a user
  correction), refuses to overwrite a generated note, and writes atomically.
* `vault_search` hides secret-looking notes unless asked; `vault_get` stays explicit.

## Files

* `__init__.py` - `ObsidianHindsightProvider` (MemoryProvider) + `/vault` command
* `vault_layer.py` - scan, recall, read, write, status, standup, bridge helpers (stdlib)
* `tests/` - unit tests (`python3 -m unittest discover -s tests`)

Design notes and proofs: `~/hermes-ultimate-coding/docs/OBSIDIAN_HINDSIGHT_PROVIDER_CHECKLIST.md`.
