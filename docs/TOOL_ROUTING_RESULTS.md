# Tool routing — measured results

`python3 tools/tool_overlap_probe.py` drives the three source engines through their own
handlers against `~/hermes-ultimate-coding` (same code path a tool call takes, no model).

| engine | question | project passed | wall clock | result |
|---|---|---|---|---|
| `semble_search` | how is a plugin tool registered (conceptual) | yes | 2753 ms | answered |
| `semble_search` | how is a plugin tool registered (conceptual) | no | 16 ms | answered |
| `codegraph_search` | register_tool (exact symbol) | yes | 268 ms | answered |
| `graphify_query` | how does the plugin manager register a tool (architecture) | yes | 205 ms | answered |

Reading:

- **codegraph 268 ms** for an exact symbol: cheapest and precise; no index build.
- **graphify 205 ms** for an architecture question once the graph exists (first build is 10-60 s, reported by the tool as `status: building`).
- **semble 2.75 s** including the first index of this repo (44 files / ~2.2k chunks in the earlier benchmark); subsequent queries reuse the index.

## What went wrong before the fix

Called with no project path from a gateway session (working directory `~/.hermes`):

| engine | before | now |
|---|---|---|
| `semble_search` | `Refusing to index /home/lot399/.hermes: it holds at least 160000 files` | resolves git root, or refuses a home with the fix in the message |
| `codegraph_search` | `CodeGraph not initialized in /home/lot399/.hermes` | resolves the project, initialises it there |
| `graphify_query` | started building a graph of `~/.hermes` in the background | refuses a home; builds in the repository instead |

That failure mode is the whole story of "the plugins are idle": each engine worked, none of them
was reachable by default, and the caller read the error as "the tool is broken" and used grep.
