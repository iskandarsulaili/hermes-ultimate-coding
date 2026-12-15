# Tool routing — one question, one engine

The pack ships overlapping code-intelligence tools on purpose (each has a strength the others
cannot match), but overlap without a rule means the model picks by habit and the rest sit idle. This
is the rule. It is enforced in three places: the tool descriptions (so the choice is visible at call
time), this table (so it is reviewable), and `skills/hermes-tool-routing/SKILL.md` (so it is loaded
when code work starts).

## The decision table

| the question | use this | not this | why |
|---|---|---|---|
| Where is `<exact identifier>` defined? Every use of it? | `codegraph_search` → `codegraph_node` | `semble_search`, grep | deterministic AST index, symbol-exact, no embedding guess |
| Who calls X? What does X call? What breaks if I change X? | `codegraph_callers` / `codegraph_callees` / `codegraph_impact` | `graphify_path`, grep | real edges, not similarity |
| How does X connect to Y? What is the architecture? Which modules are hubs? | `graphify_path` / `graphify_query` / `graphify_god_nodes` / `graphify_explain` | `codegraph_*`, reading 10 files | whole-repo graph traversal |
| Find code that *does* this, name unknown | `semble_search` → `semble_find_related` | grep, `codegraph_search` | lexical + semantic; the only engine that works without the exact token |
| Is this file broken? What does this symbol mean here? Go to definition in this file? | `lsp_diagnostics` / `lsp_hover` / `lsp_definition` | `codegraph_*` | language server truth for the open buffer |
| I just edited a file, is it still valid? | `lsp_verify` (then `lsp_diagnostics`) | re-reading the file | diagnostics after the edit is the check |
| Binary, APK/DEX, firmware, pcap, Electron/JS bundle, WASM, EVM | `rea_*` | `codegraph`, `semble` | those engines index *source*; REA analyses artifacts |
| Is this codebase (or this diff) vulnerable, and what is already known? | `security_audit_*` | `rea_*`, a single `codegraph` read | a unit-by-unit ledger with a baseline and a merge gate; REA has no threat model |
| Run a command, read a file, git, process, port | `terminal` / `read_file` / `search_files` | any plugin | not a code-intelligence question |

Order of operations when the shape is unclear: **codegraph** (exact symbol) → **graphify** (how it is
wired) → **semble** (concept) → **LSP** (verify a file) → **terminal** (last resort). Stop at the first
one that answers; do not ask the same question of three engines.

## Always pass the project

Every one of these tools resolves the project the same way (since the routing fix):

```
project_dir (or a tool's legacy alias: repo / project)
  → HERMES_<PLUGIN>_PROJECT, then HERMES_PROJECT_DIR
  → git root of the working directory
  → the working directory
```

A home directory is **refused** with an actionable message. This matters: a gateway-hosted session
runs in `~/.hermes`, so a call with no project used to either refuse ("160000 files"), fail ("not
initialized") or, for graphify, start building a graph of the Hermes home. The model read that as
"the tool is broken" and fell back to grep.

## Anti-patterns that produced the idle tools

1. `semble_search` for an exact identifier. Codegraph is exact, cheaper, and does not need an index build.
2. `graphify_query` for "where is this function defined". Graphify traverses a whole graph to answer a
   one-symbol question.
3. `codegraph_search` for "how does authentication work". There is no semantic layer there.
4. `grep`/`terminal` for a symbol the AST index already knows.
5. Calling any of the above with no project path, then concluding the plugin is dead.
6. Asking three engines the same question. The token cost triples and none of the answers is better.

## Measured on this repo

`python3 tools/tool_overlap_probe.py` runs the three source engines through their own handlers against
`~/hermes-ultimate-coding` and prints wall-clock time per question (recorded in
`docs/TOOL_ROUTING_RESULTS.md`). Use it as the baseline when a routing decision is contested: the
numbers come from the same code path the tool call takes.

## Why not merge the plugins

They are not the same capability behind three names:

- **codegraph** is an AST index (tree-sitter) with callers/callees/impact: exact and structural.
- **graphify** is a graph over the whole repo with communities, hubs and paths: relational.
- **semble** is BM25 + embeddings: conceptual, works without knowing the identifier.
- **LSP** is a live language server per file: compiler truth, not an index.

Merging them would either drop a capability or force one index format to pretend it is another. The
fix is routing, not deletion (the pack does not trim features).

## Appendix — full inventory (generated from each plugin's register())

Every tool below is reachable; the table at the top decides WHICH one to call for a question.
Regenerate with `python3 tools/sync_plugin_capabilities.py --dry-run` (it reports the same lists).

**hermes-semble** (5): `semble_find_related`, `semble_reindex`, `semble_search`, `semble_stats`, `semble_status`

**hermes-codegraph** (8): `codegraph_callees`, `codegraph_callers`, `codegraph_explore`, `codegraph_files`, `codegraph_impact`, `codegraph_node`, `codegraph_search`, `codegraph_status`

**hermes-graphify** (8): `graphify_cancel`, `graphify_community`, `graphify_explain`, `graphify_find`, `graphify_god_nodes`, `graphify_path`, `graphify_query`, `graphify_stats`

**hermes-lsp** (7): `lsp_auto_fix`, `lsp_completions`, `lsp_definition`, `lsp_diagnostics`, `lsp_hover`, `lsp_servers`, `lsp_verify`

**hermes-rea** (54): `rea_adb_app`, `rea_adb_bugreport`, `rea_adb_devices`, `rea_adb_directory`, `rea_adb_features`, `rea_adb_inspect`, `rea_adb_logcat`, `rea_adb_packages`, `rea_adb_processes`, `rea_adb_screen`, `rea_adb_services`, `rea_adb_setting`, `rea_adb_transfer`, `rea_apk`, `rea_apktool_client`, `rea_artifact`, `rea_binary_meta`, `rea_capabilities`, `rea_commands`, `rea_compare`, `rea_crash`, `rea_dart_aot`, `rea_dart_flutter`, `rea_doctor`, `rea_engines`, `rea_evidence`, `rea_evm`, `rea_firmware`, `rea_frida_devices`, `rea_frida_instrument`, `rea_gdb`, `rea_jadx_client`, `rea_js_analyze`, `rea_js_compare`, `rea_js_recover`, `rea_mcp_setup`, `rea_mcp_status`, `rea_mobile_audit`, `rea_native`, `rea_objdump`, `rea_packets`, `rea_pcap`, `rea_process_capture`, `rea_process_compare`, `rea_providers`, `rea_rizin`, `rea_run`, `rea_screenshot_compare`, `rea_signals`, `rea_sqlite`, `rea_status`, `rea_verify_deploy`, `rea_wasm`, `rea_web`
