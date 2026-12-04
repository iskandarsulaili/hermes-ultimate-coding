---
name: hermes-tool-routing
description: |
  Which code-intelligence engine to use, and which not to: codegraph for exact
  symbols and callers, graphify for architecture and paths, semble for concepts,
  LSP to verify a file, REA for binaries, terminal for everything else. Load
  before any code exploration so overlapping tools do not sit idle.
---

The pack ships four source engines plus REA. They overlap on purpose and each has a strength the
others lack, so the choice is a rule, not a preference. Pick from this table and stop at the first
engine that answers.

| the question | use | not |
|---|---|---|
| where is `<exact identifier>` defined, every use | `codegraph_search` → `codegraph_node` | semble, grep |
| who calls X, what X calls, impact of changing X | `codegraph_callers`, `codegraph_callees`, `codegraph_impact` | graphify, grep |
| how X connects to Y, architecture, hub modules | `graphify_path`, `graphify_query`, `graphify_god_nodes`, `graphify_explain` | codegraph, reading 10 files |
| find code that does this (name unknown) | `semble_search`, then `semble_find_related` | grep, codegraph |
| is this file broken, definition/hover in this file | `lsp_diagnostics`, `lsp_definition`, `lsp_hover` | codegraph |
| I just edited it, is it valid | `lsp_verify` | re-reading the file |
| APK/DEX, firmware, pcap, Electron/JS bundle, WASM, EVM, native | `rea_*` | codegraph, semble |
| run a command, read a file, git, port, process | `terminal`, `read_file`, `search_files` | any plugin |

Order when the shape is unclear: codegraph (exact) → graphify (wiring) → semble (concept) → LSP
(verify) → terminal (last resort).

## Always pass the project

`project_dir` is the shared name (aliases: `repo` for semble/graphify, `project` for codegraph). The
chain is: argument → `HERMES_<PLUGIN>_PROJECT` / `HERMES_PROJECT_DIR` → git root of the working
directory → working directory. A home directory is refused on purpose.

In a gateway-hosted session the working directory is `~/.hermes`, not your repository. A call with no
project path used to refuse ("160000 files"), fail ("not initialized") or start building a graph of
the Hermes home — which looks exactly like "the plugin is broken". Pass the path.

## Do not

- Ask three engines the same question (triple the tokens, no better answer).
- Use `semble_search` for an exact identifier, or `codegraph_search` for "how does auth work".
- Re-read files to confirm an edit when `lsp_verify` can tell you.
- Conclude a plugin is dead because a call with no project path failed.

Full table with the reasoning and the measured timings: `docs/TOOL_ROUTING.md` and
`docs/TOOL_ROUTING_RESULTS.md` in the hermes-ultimate-coding repo.
