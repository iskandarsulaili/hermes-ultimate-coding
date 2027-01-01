<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/iskandarsulaili/hermes-ultimate-coding/main/assets/logo-dark.svg">
    <img src="https://raw.githubusercontent.com/iskandarsulaili/hermes-ultimate-coding/main/assets/logo-light.svg" alt="hermes-ultimate-coding" width="480" style="max-width: 100%;">
  </picture>
</p>

<p align="center">
  <b>Ultimate vibe coding plugins for Hermes AI agent.</b>
</p>

<p align="center">
  Effect-ts functional architecture • LSP code intelligence • Semble semantic code search • Graphify knowledge graph • t/s status bar • Plugin usage indicators • MoA planning trigger • Four-layer agent memory • DeepSeek Harness integration • Anchored Standard tool trajectory • Claude Code support via MCP • Cross-memory between Claude Code and Hermes • Design taste for web pages (tasteskill) • 21 plugins, 183 tools • Stdlib-only core
</p>

<p align="center">
  <a href="#-features">Features</a> •
  <a href="#-quick-start">Quick Start</a> •
  <a href="#-the-vibe-coding-stack">The Stack</a> •
  <a href="#-comparison">Comparison</a>
</p>

<p align="center">
  <a href="https://github.com/iskandarsulaili/hermes-ultimate-coding"><img alt="GitHub" src="https://img.shields.io/badge/GitHub-hermes--ultimate--coding-2ea44f?style=flat-square&logo=github"></a>
  <a href="https://github.com/iskandarsulaili/hermes-ultimate-coding/blob/main/LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-blue?style=flat-square"></a>
  <a href="#"><img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-blue?style=flat-square&logo=python"></a>
  <a href="#"><img alt="LSP+EE: stdlib only" src="https://img.shields.io/badge/LSP%2BEE-stdlib%20only-success?style=flat-square"></a>
  <a href="#"><img alt="Semble+Graphify: optional pip" src="https://img.shields.io/badge/Semble%2BGraphify-optional%20pip-lightgrey?style=flat-square"></a>
  <a href="https://github.com/sponsors/iskandarsulaili"><img alt="Sponsor" src="https://img.shields.io/badge/sponsor-30363D?style=flat-square&logo=GitHub-Sponsors&logoColor=EA4AAA"></a>
</p>

---

**hermes-ultimate-coding** is the ultimate vibe coding stack for [Hermes AI agent](https://hermes-agent.nousresearch.com). Twenty-one plugins, 183 tools. Everything you need to turn Hermes into a self-correcting, codebase-aware AI coding agent — and, via the [MCP bridge](#-claude-code-support--the-mcp-bridge), the same 183 tools inside Claude Code:

**1. Effect-ts functional architecture** — Typed errors, DI container with cycle detection, structured concurrency via Scope + Fiber. Every operation is composable, typed, and error-tracked. No silent failures.

**2. LSP code intelligence** — Real-time diagnostics after every edit, completions, hover, go-to-definition, auto-fix. The agent self-corrects before shipping broken code. 49 languages. Cross-repo fallback. Auto-installs missing npm language servers on first use.

**3. Semble semantic code search** — Hybrid BM25 + semantic embeddings. Find code by what it *does*, not just by what characters it contains. ~98% fewer tokens than grep+read.

**4. Graphify knowledge graph** — Dependency graphs, call chains, subsystem detection, shortest paths between concepts. Understand how everything connects. Auto-builds on first use; auto-adds `graphify-out/` to the repo's `.gitignore`.

**5. t/s status bar** — Real-time tokens-per-second in the Hermes TUI status bar. See generation speed alongside model, context %, and elapsed time. Zero deps (stdlib only).

**6. Plugin usage indicators** — TUI status bar shows live 🔧⚡🕸️🔍 indicators for plugin tool usage, adaptively from emoji-only to full names+counts depending on terminal width. Zero LLM cost.

**7. Four-layer agent memory** — hermes-memory-tdai wraps the TencentDB Agent Memory gateway (L0 conversation store → L1 atomic memories → L2 scenario blocks → L3 core persona). L0 capture/search works with zero LLM; L1-L3 semantic extraction uses your gateway LLM. The gateway auto-clones, auto-installs (npm), and auto-starts on first use.

**8. Cross-memory between Claude Code and Hermes** — hermes-cross-memory bi-directionally syncs the file-based memory of both agents: Hermes `~/.hermes/memories/MEMORY.md`+`USER.md` ↔ Claude Code `~/.claude/projects/<cwd>/memory/`. One implementation serves both agents (bridged to Claude Code via MCP). Search across both stores, list/read/write Claude facts, append Hermes entries, sync idempotently (content-deduped, no circular re-import), and forget a single named entry. Strictly stdlib; atomic writes; never destructively modifies a store without an explicit per-entry `forget`.

**9. Design taste for real web pages** — hermes-taste vendors [tasteskill](https://github.com/leonxlnx/taste-skill) (MIT, `design-taste-frontend` 2.5.1) and turns its 10 Node scripts into the `taste_*` toolset: deal a palette + type pairing, pick real photographs and real brand icons, deal shader effects and scroll moments, then hold the page to the skill's rules with a real-browser consistency checker, a copy-tell linter, a performance check and a finish gate that refuses to let a build end on a fixable FAIL. 36 MB of assets (413 vetted photographs, ~1,500 brand logos, effects, scenes, UI fragments) ship inside the plugin, so it works offline and survives `hermes update`.

**10. Security audit of any codebase** — hermes-cloudflare-audit vendors Cloudflare's [security-audit skill](https://github.com/cloudflare/security-audit-skill) (MIT) and puts its 12 zero-dependency Node CLIs behind 14 tools: `security_audit_status` (is Node/skill ready, what does the guard say), `advise` (which workflow, how many agents, how long), `plan_units` (split a repo into ~12-file units, one review packet each), `merge_units` (findings + baseline + SARIF), `cross_unit`, `final_report`, `scan_deps` (OSV advisories, reachability), `diff_packet` + `diff_gate` (one change, one reviewer, a CI merge gate that never re-reports a known defect), the two validators, the agent driver, and `selftest` (the skill's own 525 assertions). The skill carries the method — 11 attack-class domains, reviewer contracts, the disposable-container kit; the plugin carries the plumbing (Node resolution, timeouts that kill the whole process group, a workspace per run, and refusals for the only two things that leave the machine: OSV/registry lookups and spawning reviewer agents). Findings are source-grounded leads with a second, independent check — not proof: the default audit runs no target code.

The LSP and Effect Engine plugins are **pure Python, zero external dependencies** (stdlib only). Semble and Graphify require optional pip packages (`pip install semble`, `pip install graphifyy`). All plugins install in seconds, **auto-setup their own dependencies on first use** (pip/npm installs, git clones, gateway startup — non-interactive), and survive Hermes updates because they live in `~/.hermes/plugins/`, not in Hermes's core. All timeouts, limits, and cache sizes are configurable via environment variables — no hardcoded settings.

## ✨ Features

### Effect-ts Architecture — in Python

| What OpenCode has | What hermes-ultimate-coding provides |
|-------------------|------------------------------|
| Effect-ts `Effect<A, E, R>` | `Effect[T, E]` — compose, map, flatMap, catch, retry, withTimeout |
| Effect-ts `Schema.TaggedError` | `TypedError` — tagged errors with `_tag` discriminator, JSON round-trip |
| Effect-ts `Layer` (DI) | `ServiceContainer` — register services with deps, resolve graphs, detect cycles at register time |
| Effect-ts `Scope` + `Fiber` | `Scope` + `Fiber` — async `fork`, `join`, `interrupt`, auto-cancel on scope exit |
| Effect-ts `Logger` | Python `logging` — all configurable via env |
| TypeScript runtime | Python 3.11+ — no transpilation, no bundling |

**Zero external dependencies** — stdlib only. No pip install needed.

4 Hermes tools:

| Tool | What it does |
|------|-------------|
| `effect_run` | Execute a chain of operations as a typed effect. Each step validated, errors tracked by type, stops on first typed failure. |
| `effect_scope` | Fork concurrent fibers, join results, cancel, or list running fibers. Auto-cancels on scope exit. |
| `effect_service` | Register services with explicit dependencies, resolve them, or inspect the graph. Cycle detection at register time. |
| `effect_inspect` | Inspect the service graph, tool registry, and known error types. |

### LSP Code Intelligence — 49 Languages

| Tool | What it does |
|------|-------------|
| `lsp_verify` | Opens file, gets diagnostics, returns pass/fail. Agent self-corrects before shipping. |
| `lsp_completions` | Method names, imports, documentation |
| `lsp_hover` | Type signatures, documentation for any symbol |
| `lsp_definition` | File + line number, with cross-repo fallback |
| `lsp_auto_fix` | Quick-fix suggestions (like the IDE lightbulb) |
| `lsp_servers` | List available servers and running clients |
| `lsp_diagnostics` | Get diagnostics for a specific file |

**Cross-repo resolution** — when `goto_definition` can't find a symbol in the current repo, it automatically queries all other running LSP servers of the same language. Self-adapting: discovers related repos organically as you open files. No config needed.

**Zero external dependencies** — stdlib only. No pip install needed.

7 Hermes tools + `/lsp` slash command.

### Semble Semantic Code Search

Search your whole codebase using natural language or symbol names. Complements grep+read:

| Search type | Tool | Example |
|-------------|------|---------|
| Concept/semantic | `semble_search` | "how is authentication handled?" |
| Symbol lookup | `semble_search` | "where is UserService.createUser?" |
| Find related code | `semble_find_related` | "all implementations of IRepository" |
| Exact pattern | `grep` (terminal) | "grep -rn 'TODO' src/" |
| Full context | `read_file` | After Semble finds the right file |

**Requires:** `pip install semble` (optional — plugin loads without it, tools return helpful error)

5 Hermes tools + `/semble` slash command.

### Graphify Knowledge Graph

Structural code understanding via dependency graphs. Complements LSP (per-file depth) and Semble (semantic search) with structural relationships.

| Query type | Tool | Example |
|-------------|------|---------|
| Concept relationships | `graphify_query` | "how does auth connect to the database?" |
| Shortest path | `graphify_path` | "UserService → DatabasePool" |
| Explain a symbol | `graphify_explain` | "what does RateLimiter connect to?" |
| Most connected nodes | `graphify_god_nodes` | "what are the core abstractions?" |
| Graph statistics | `graphify_stats` | node/edge/community counts |
| Find nodes | `graphify_find` | "find LSPClient in the graph" |
| Subsystem contents | `graphify_community` | "what's in community 0?" |

**Requires:** `pip install graphifyy` (optional — plugin loads without it, tools return helpful error)
**Auto-.gitignore:** On successful build, automatically adds `graphify-out/` to the target repo's `.gitignore`.

7 Hermes tools + `/graphify` slash command.

### t/s Status Bar — Real-time Generation Speed

See tokens-per-second in the Hermes TUI status bar, right alongside model name, context %, and elapsed time:

```
⚕ Qwen3.6-27B-UD-Q4_K_XL │ 83K/262K │ [█░░░░░░░░░] 8% │ 12.3 t/s │ 6m │ ⏲ 3m 27s │ ✓ 21s
```

| Feature | What it does |
|---------|-------------|
| `post_api_request` hook | Captures completion tokens and API duration from every LLM call |
| Status bar injection | Monkey-patches HermesCLI to display t/s in wide format (≥76 cols) |
| Thread-safe storage | Latest t/s value stored under a lock, read on every status bar refresh |

**Zero external dependencies** — stdlib only. No pip install needed.

1 Hermes hook (no tools or commands).

### 🔧 Plugin Usage Indicators — Adaptive Status Bar

See which plugin toolsets are being used live in the Hermes TUI status bar, displayed adaptively based on terminal width:

```
# Narrow (<52 cols): active plugin emoji only
⚕ deepseek ... 🔧⚡

# Medium (52-75 cols): emoji + count for active plugins
⚕ deepseek · 55% · 🔧3 ⚡1 · 7m

# Full (76+ cols): emoji + name + count (active bright, zero dim)
⚕ deepseek │ ctx │ [░░] 55% │ 🔧 LSP:3 │ ⚡ Effect:1 │ 🕸️ Graphify:0 │ 🔍 Semble:0 │ 7m
```

| Plugin | Emoji | Meaning |
|--------|-------|---------|
| 🔧 LSP | `🔧` | Code diagnostics & intelligence |
| ⚡ Effect | `⚡` | Typed effect chains |
| 🕸️ Graphify | `🕸️` | Code knowledge graph |
| 🔍 Semble | `🔍` | Semantic code search |

**Zero LLM cost** — uses lightweight in-memory counters read on every status bar refresh.

### What OpenCode Doesn't Have

| Feature | hermes-ultimate-coding | OpenCode |
|---------|------------------------|----------|
| **Idle client eviction** | ✓ — clients auto-evicted after TTL | ✗ — clients live forever |
| **Server availability cache** | ✓ — caches binary checks for 60s | ✗ — checks every time |
| **Project root cache** | ✓ — caches root discovery | ✗ — re-discovers every file |
| **Thread safety** | ✓ — every shared state has a lock | ✗ — single-threaded only |
| **Timeouts on every I/O** | ✓ — reads, writes, stops all have configurable timeouts | Partial |
| **Environment variable configuration** | ✓ — 70+ env vars for all timeouts/limits | ✗ — hardcoded |
| **Cross-repo LSP fallback** | ✓ — queries other repos on miss | ✗ — single workspace only |
| **Survives agent updates** | ✓ — lives in user plugin dir | ✗ — bundled in monorepo |
| **Agent-agnostic** | ✓ — works with Hermes, OpenCode, Cline, any plugin system | ✗ — OpenCode only |
| **Auto-.gitignore on graph build** | ✓ — appends `graphify-out/` to repo's `.gitignore` | ✗ — no graph at all |
| **JIT auto-build** | ✓ — graphify builds on first use if missing | ✗ — no graph at all |
| **Four-layer agent memory** | ✓ — L0-L3 via TencentDB gateway | ✗ |
| **Auto-setup on fresh machines** | ✓ — all 21 plugins self-bootstrap deps | ✗ |

## ⚡ Quick Start

### Prerequisites

- **Hermes Agent** — plugins auto-discover from `~/.hermes/plugins/`
- **Python 3.11+** — LSP and EE plugins need only stdlib; Semble and Graphify need optional pip packages

### Install

```bash
git clone https://github.com/iskandarsulaili/hermes-ultimate-coding.git /tmp/hermes-ultimate-coding

# Install all 21 plugins
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-lsp ~/.hermes/plugins/hermes-lsp
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-effect-engine ~/.hermes/plugins/hermes-effect-engine
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-semble ~/.hermes/plugins/hermes-semble
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-graphify ~/.hermes/plugins/hermes-graphify
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-codegraph ~/.hermes/plugins/hermes-codegraph
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-codegraph-context ~/.hermes/plugins/hermes-codegraph-context
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-orchestra ~/.hermes/plugins/hermes-orchestra
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-searxng ~/.hermes/plugins/hermes-searxng
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-cloakbrowser ~/.hermes/plugins/hermes-cloakbrowser
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-vault ~/.hermes/plugins/hermes-vault
cp -r /tmp/hermes-ultimate-coding/plugins/obsidian-hindsight ~/.hermes/plugins/obsidian-hindsight
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-agents ~/.hermes/plugins/hermes-agents
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-tps ~/.hermes/plugins/hermes-tps
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-moa-trigger ~/.hermes/plugins/hermes-moa-trigger
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-memory-tdai ~/.hermes/plugins/hermes-memory-tdai
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-dsh ~/.hermes/plugins/hermes-dsh
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-anchored ~/.hermes/plugins/hermes-anchored
cp -r /tmp/hermes-ultimate-coding/plugins/_shared ~/.hermes/plugins/_shared
cp -r /tmp/hermes-ultimate-coding/plugins/hermes-cross-memory ~/.hermes/plugins/hermes-cross-memory

# Clean up
rm -rf /tmp/hermes-ultimate-coding
```

> **Important:** Each plugin must be a direct subdirectory of `~/.hermes/plugins/`. Cloning the whole repo into `~/.hermes/plugins/hermes-ultimate-coding/` will NOT work.

> **Auto-setup:** Every plugin self-bootstraps on first use — pip/npm dependencies auto-install (non-interactive, `ask=False`), upstream repos auto-clone (agents, memory-tdai), and services auto-start (SearXNG, TencentDB gateway, CloakBrowser). No manual dependency steps needed.

### Enable Plugins

```bash
hermes plugins enable hermes-lsp
hermes plugins enable hermes-effect-engine
hermes plugins enable hermes-semble
hermes plugins enable hermes-graphify
hermes plugins enable hermes-codegraph
hermes plugins enable hermes-codegraph-context
hermes plugins enable hermes-orchestra
hermes plugins enable hermes-searxng
hermes plugins enable hermes-cloakbrowser
hermes plugins enable hermes-vault
hermes plugins enable hermes-agents
hermes plugins enable hermes-tps
hermes plugins enable hermes-moa-trigger
hermes plugins enable hermes-memory-tdai
hermes plugins enable hermes-dsh
hermes plugins enable hermes-anchored --allow-tool-override
hermes plugins enable hermes-cross-memory
```

### Restart & Verify

```bash
# In Hermes:
/lsp servers
/effect
/semble status
/graphify status
/tdai status
/anchored status
```

### 🔄 Auto-Sync SOUL.md + AGENTS.md (plugin inventory pipeline)

Keep the agent's plugin-awareness in sync with the installed pack automatically:

```bash
# Regenerate the plugin-inventory sections of SOUL.md + AGENTS.md from the
# ACTUAL installed plugins (scans plugin.yaml + register_tool for the truth).
python3 tools/hermes-plugin-sync.py            # write live files
python3 tools/hermes-plugin-sync.py --dry-run  # preview without writing
python3 tools/hermes-plugin-sync.py --targets memory  # (opt-in; MEMORY.md is near its token budget)

# Automated version — regenerates + commits any drift to the repo.
# Install on a cron:  17 6 * * * tools/hermes-plugin-sync-cron.sh
```

Every plugin's `plugin.yaml` description and registered tool names/counts are
derived deterministically — the docs can never drift from the installed pack
(e.g. it caught SOUL.md listing 14 plugins while 16 were installed). Sections
are delimited by markers so only the plugin inventory is rewritten; the rest
of each file (persona, workflow priority, mandatory rules) is untouched.

## 🤖 Claude Code Support — the MCP bridge

Every plugin in this pack is available inside **[Claude Code](https://claude.com/claude-code)**,
not just Hermes. `claude-code/hermes_mcp_bridge.py` serves the *live* Hermes
plugin registry over the Model Context Protocol.

It is a bridge, not a port. It boots the real `hermes_cli.plugins.PluginManager`
against your actual `$HERMES_HOME`, lets every plugin register through the real
`PluginContext`, and serves the resulting `tools.registry` on stdio. So:

- **One implementation of every tool.** Fix a plugin, and the fix is live in
  Claude Code with no porting step.
- **No mocks, no stubs, no reimplementation.** Schemas, availability gates
  (`check_fn`), async handlers, result contracts and error formats are the
  plugins' own.
- **New plugins appear automatically.** Nothing in the bridge enumerates tools
  by name.

### Install

```bash
git clone https://github.com/iskandarsulaili/hermes-ultimate-coding.git
cd hermes-ultimate-coding
./claude-code/install.sh          # preflights, self-tests, registers the server
```

Or as a plugin, which also installs the bundled skills:

```
/plugin marketplace add iskandarsulaili/hermes-ultimate-coding
/plugin install hermes-ultimate-coding
```

Or by hand:

```bash
claude mcp add hermes --scope user -- /path/to/hermes-ultimate-coding/claude-code/launch.sh
```

Hermes must be installed — the bridge serves *its* registry. Verify with `/mcp`
inside Claude Code; `hermes` should be connected.

### What you get

Measured on a full install (`launch.sh --selftest`): **108 tools across 16
toolsets**, out of 120 registered — the others are correctly hidden by their
own `check_fn` because their dependencies are absent.

| Toolset | n | Toolset | n |
|---|---|---|---|
| `orchestra_*` | 12 | `graphify_*` | 8 |
| `tdai_*` | 9 | `lsp_*` | 7 |
| `codegraph_*` | 8 | `cloakbrowser_*` | 6 |
| `cgc_*` | 8 | `vault_*` | 6 |
| `agents_*` | 7 | `semble_*` | 5 |
| `dsh_*` | 7 | `effect_*` | 4 |
| `searxng_*` | 4 | `anchored_*` | 2 |
| `planning_trigger` | 1 | | |

### Configuration

| Variable | Effect |
|---|---|
| `HERMES_HOME` | Hermes home (default `~/.hermes`) |
| `HERMES_AGENT_DIR` | hermes-agent checkout (default `$HERMES_HOME/hermes-agent`) |
| `HERMES_MCP_PYTHON` | Force a specific interpreter |
| `HERMES_MCP_TOOLSETS` | Allowlist, e.g. `semble,lsp` |
| `HERMES_MCP_EXCLUDE_TOOLS` | Denylist of tool names |
| `HERMES_MCP_INCLUDE_BUILTINS` | `1` to also expose Hermes built-ins (off by default — Claude Code already has Read/Write/Bash) |
| `HERMES_MCP_CALL_TIMEOUT` | Per-call budget in seconds (default 300) |
| `HERMES_MCP_DEBUG` | `1` for verbose stderr tracing |

### Design notes

**stdout is the protocol wire.** Hermes plugins log verbosely and some libraries
print straight to file descriptor 1; one stray byte desynchronizes JSON-RPC and
Claude Code drops the server. At start-up the bridge duplicates the real stdout
to a private descriptor and points fd 1 at stderr, so everything the process
*and its children* write to "stdout" lands harmlessly in the MCP log. Only the
framer writes to the real one. This is asserted by the test suite.

**Child-process reaping.** Plugins spawn helpers (`graphify extract`, language
servers, browsers) whose time budget is enforced by the parent that started
them. If the bridge exited while one was running, the child was reparented to
init and that budget stopped being enforced — it ran unbounded. The bridge now
owns its process group and reaps exactly its own descendants on exit.

**No session hooks.** The bridge serves the tool registry rather than running
Hermes' session lifecycle, so `session_start` and file-change hooks do not fire.
Semble indexes on first use and Graphify builds on first query, so this is
mostly invisible — but call `semble_reindex` after your own edits, and pass an
explicit `repo`/`project_dir` when the cwd is not the project root.

### Tests

```bash
"$(tools/hermes-runtime-python.sh)" claude-code/test_bridge.py
```

34 checks against a live bridge subprocess: handshake and version negotiation,
schema validity for every tool, real tool round-trips, error paths, malformed
frames, toolset scoping, the missing-Hermes failure mode, and stdout integrity.

```bash
"$(tools/hermes-runtime-python.sh)" claude-code/test_lsp.py
```

10 checks on the LSP path, driven through the bridge. The load-bearing
assertion is that a known-bad file actually produces the expected diagnostic —
not merely that the call returned success, which it did for years while
analysing nothing.

```bash
"$(tools/hermes-runtime-python.sh)" claude-code/test_coverage.py
COVER_SPEND=1 "$(tools/hermes-runtime-python.sh)" claude-code/test_coverage.py
```

Exhaustive sweep: calls **every** exposed tool with real arguments and reports
each as OK / backend-absent / guarded / FAIL. It exists because a valid schema
is not evidence that a tool works — several tools in this pack advertised
correctly and could never succeed.

It is sandboxed by construction: writes go to a temp project and a temp
`HERMES_ORCHESTRA_DIR`, never your real Hermes state. `tdai_write_core` is
proven by writing the persona back byte-identical, so the tool is exercised
without changing content. Tools that spend LLM tokens (`dsh_run`,
`agents_delegate`, `planning_trigger`) are skipped unless `COVER_SPEND=1`. If
the server dies mid-sweep the harness attributes it to the call that caused it,
respawns, and continues rather than reporting phantom failures for everything
queued behind it. The security-audit section builds its own throwaway git repo
and drives 13 of the 14 tools (`delegate` is guarded there by design), so the
sweep covers the audit chain end to end.

```bash
"$(tools/hermes-runtime-python.sh)" claude-code/test_security_audit.py
HERMES_SECURITY_AUDIT_FULL_TEST=1 "$(tools/hermes-runtime-python.sh)" claude-code/test_security_audit.py
```

19 checks on the security-audit plugin, every one of them driven through
Hermes' own call shape (`handler(args_dict) -> str`) rather than by calling the
handler directly — which is how the two contract bugs behind it were found. It
runs a real audit chain on a throwaway repo (plan → reviewer reply → merge →
cross-unit → final report), a diff review that blocks on a planted defect and
then passes once the baseline knows it, the five refusal paths, the vendored
skill's own 3 suites (all 18 with `FULL_TEST=1`), and the failure modes that are
easy to assume: 16 concurrent run allocations must stay distinct, a timed-out step
must report it and leave no grandchild process behind, the workspace must be
owner-only, a symlink out of the tree must need an explicit decision, and the one
networked step must refuse without approval and return real OSV advisories with it
(`HERMES_SECURITY_AUDIT_NETWORK_TEST=1`).

## 🧠 MoA Preset — max-think-def-output

A ready-to-merge [Mixture of Agents](https://hermes-agent.nousresearch.com/docs) preset for Hermes: **one advisor thinking at max reasoning depth, an aggregator writing at provider-default reasoning** — "think deep, execute light."

```
moa-presets/max-think-def-output.yaml
```

**What it does**

- A single reference advisor runs at `reasoning_effort: max` — the deepest thinking tier.
- The aggregator (the acting model that writes the user-visible answer) runs at the backend's default reasoning — it is NOT pinned, so it follows your current `/reasoning` level when one is set.
- With `fanout: user_turn`, the max-reasoning advisor runs once per user turn on the raw request; the aggregator then does the whole tool loop. Mid-loop max reasoning is provided by the **hermes-moa-trigger plugin** (fires on 📋 todo plan writes + the six planning moments) instead of paying per-iteration cost.

**Cadence — max reasoning at start AND mid-loop**

| fanout | Advisor runs | Max thinking sees live state? | Cost |
|--------|-------------|-------------------------------|------|
| `user_turn` | once per user turn | no — original request only | cheapest |
| `every_n:2` | iteration 1, then every 2nd | yes, within ~1 step | medium |
| `per_iteration` | every tool iteration | yes, immediately | most expensive |

This preset uses `user_turn` (cheapest base cadence). Mid-loop max passes fire via hermes-moa-trigger's automatic todo-plan detection + manual `planning_trigger` tool — max reasoning exactly at planning moments, never per iteration. Subagents inherit the preset automatically.

**Install**

> ⚠️ `install-ultimate.sh` only copies `plugins/` — this preset is **not** auto-installed. The `custom:combo/deepseek-v4-flash` provider/model are machine-specific — use the canonical `custom:<entry-name>` form (bare `custom` breaks resolution when the active default provider changes).

**`default` preset — local-first fallback** (`moa-presets/default.yaml`)

The Hermes factory `default` preset ships OpenRouter/OpenAI-Codex slots. Without an OpenRouter key, every reference advisor 401s → "advisory unavailable / references are down" and MoA silently loses the max pass. `moa-presets/default.yaml` aliases `default` to the same local-gateway slots so a bare `/model moa` or `moa:default` always works.

**`/moa-flush` — kill the stale reference**

The built-in MoA reference runs once per user turn (`fanout: user_turn`) and reuses that advice mid-loop, so it can feel stale after the tool loop has moved on. `/moa-flush` (registered by hermes-moa-trigger) resets the facade's turn-scoped reference cache — the next aggregator step re-runs the max-reasoning advisor against the FULL current state. The bare flush is instant (never blocks the terminal, never gated — it targets the built-in reference, not the plugin's triggers); pass a focus to also get an immediate advisory against the live conversation: `/moa-flush focus on caching design`. The focus-triggered advisory runs the LLM and **is** gated by plugin enablement (a disabled plugin flushes the cache but skips the advisory — use `/moa-enable` to get focused passes).

Merge the `moa.presets.max-think-def-output` block from `moa-presets/max-think-def-output.yaml` into your `~/.hermes/config.yaml`, adapting provider/model to your endpoint. Keep `reference_models` in the **unquoted YAML list** form shown in both preset files — a slot pinned as a quoted JSON string (`reference_models: '[{...}]'`) is what `hermes config set` writes when you pass the JSON form, and config readers ignore the string while the startup validator warns `expects a YAML list`. Then activate in-session:

```bash
/model max-think-def-output        # or: /model moa:max-think-def-output
```

**Cadence**: the preset ships with `fanout: user_turn` (cheap — advisor once per turn, aggregator grinds alone after). Mid-loop planning depth is handled by the companion plugin, not by fanout.

## 🎯 MoA Planning Trigger — hermes-moa-trigger

The companion plugin that gives you **max reasoning exactly when planning happens mid-loop**, without the `per_iteration` cost multiplier.

```
plugins/hermes-moa-trigger
```

**Two trigger paths:**

1. **Automatic** — a `tool_execution` middleware intercepts every `todo` plan write (the 📋 "preparing todo…" / "📋 plan" moments). It runs a fresh max-reasoning advisory pass over the CURRENT conversation state, lets the todo write proceed, and appends the advice to the tool result so the agent reads it on its next thinking step. **Always fires** — every plan write gets the pass, no cooldown or cost gate. Toggle with `HERMES_MOA_TRIGGER_ON_TODO` (default `1`).

2. **Manual** — the `planning_trigger` tool. The tool description names six explicit trigger moments: (1) after a test/command failure that contradicts the current approach, (2) before large or irreversible changes (refactor, migration, rewrite, deletion), (3) before security-sensitive actions (deploys, credential handling, prod mutations), (4) when the plan must change mid-task based on new tool output, (5) before delegating a subagent task, (6) final review pass before declaring the task complete.

The first user/subagent message is covered by the preset itself (`fanout: user_turn` runs the max advisor once at turn start / subagent kickoff), so every new task begins with a max-reasoning pass.

Both paths reuse the MoA reference machinery — same advisory prompt, same message shaping, same per-slot `reasoning_effort` resolution, same `call_llm` chokepoint. They just fire on planning events instead of a fixed cadence.

**Why this beats `per_iteration`:** with `per_iteration`, a 20-iteration coding turn pays 20 max-reasoning advisor runs (the "feels stuck" problem). With this plugin + `user_turn`, max reasoning fires exactly at the moments that matter — first user/subagent message, every 📋 todo/plan write, and any manual `planning_trigger` call — with zero per-iteration multiplier.

**Install:** the plugin installs via `install-ultimate.sh` (it is in the plugin list). It needs the `max-think-def-output` preset (or any preset with a max/ultra reference slot) configured for the advisor model.

**Honest limits**: the max advisor's advice is injected as context — the aggregator's own planning steps run at default reasoning (it follows `/reasoning`). Whether `reasoning_effort: max` actually changes depth depends on your endpoint honoring the parameter; on gateways that ignore it, the advisor still runs, just at the backend's baked-in depth.

**Enabled by default? NO — the plugin's triggers are DISABLED until you turn them on.** The plugin registers its commands whenever it loads (it must, to receive `/moa-enable`), but its max-reasoning triggers (the todo-auto-fire middleware + the `planning_trigger` tool) NO-OP until enabled. Enable it in-session:

```
/moa-enable --session     # this session only — resets on restart
/moa-enable --global      # persist in config.yaml — survives restart
/moa-enable               # both (default)
/moa-disable --session    # this session only
/moa-disable --global     # persist in config.yaml
/moa-status               # show global/session/effective state
```

The `planning_trigger` tool returns a clear "DISABLED" error when off; the todo middleware simply doesn't fire. This lets you run Hermes with the plugin loaded (so `/moa-enable` is always available) but zero advisory cost until you opt in.

## 🧠 Four-Layer Agent Memory — hermes-memory-tdai

Persistent agent memory via the [TencentDB Agent Memory](https://github.com/TencentCloud/TencentDB-Agent-Memory) gateway — a 4-layer memory hierarchy:

| Layer | What it stores | Needs LLM? |
|-------|---------------|------------|
| **L0** | Raw conversation store (capture + search) | No |
| **L1** | Atomic structured memories (facts, episodic) | Yes (extraction) |
| **L2** | Scenario blocks (Markdown scene files) | Yes |
| **L3** | Core persona / user profile | Yes |

```bash
# The plugin auto-clones the gateway repo, npm-installs MemoryCore,
# and starts the gateway on 127.0.0.1:8420 on first use — no manual steps.

# L0 (works with zero LLM):
/tdai capture '[{"role": "user", "content": "..."}]'   # store conversation
/tdai recall "what did we decide about X"               # recall from all layers

# L1-L3 (needs an LLM). The plugin falls back to the pack's own OpenAI-compatible
# gateway automatically (config.yaml model.* / 127.0.0.1:20128), so the layers
# work with no extra setup. Override with TDAI_LLM_BASE_URL / TDAI_LLM_API_KEY /
# TDAI_LLM_MODEL, or disable the fallback with HERMES_TDAI_LLM_FALLBACK=0.
# Without any credentials the gateway starts but L1-L3 extraction cannot run —
# the plugin logs a warning saying so instead of failing silently.
/tdai search "auth design"                              # L1 atomic memories
/tdai scenarios                                         # L2 scenario blocks
/tdai write-core "persona: ..."                         # L3 core memory
```

| Tool | What it does |
|------|-------------|
| `tdai_capture` | Capture conversation messages to L0 |
| `tdai_conversations` | Search L0 raw conversation history |
| `tdai_search` | Search L1 structured memories |
| `tdai_scenarios` | List L2 scenario blocks |
| `tdai_read_scenario` | Read a specific L2 scenario block |
| `tdai_core` | Read L3 core memory (persona) |
| `tdai_write_core` | Write L3 core memory (persona) |
| `tdai_recall` | Recall from all memory layers (primary retrieval) |
| `tdai_status` | Gateway + engine status |

9 Hermes tools + `/tdai` slash command.

**Self-bootstrapping:** on a fresh machine, the first `tdai_*` call clones `TencentDB-Agent-Memory` to `~/.hermes/tdai/`, runs `npm install` in `MemoryCore/`, starts the gateway on port 8420, and waits for `/health` — fully non-interactive. All state persists in `~/.hermes/tdai/` and survives reboots (gateway auto-restarts on next use).

## 🧩 Evidence-Backed Reverse Engineering — hermes-rea

[REA](https://github.com/morluto/rea) (MIT, npm `rea-agents`) wrapped as the 18th plugin: native
binaries, Android/APK/ADB, JS/Electron, process captures, firmware, pcaps, WASM, EVM, managed
code, and artifact/version comparison. **Every result is an Evidence envelope** — evidence id,
provider, authority, confidence, limitations, coverage — not a wall of text.

```bash
# One idempotent entry point: free analysis engines + the MCP entry + REA's own skill.
bash tools/rea-bootstrap.sh --check      # report only (this is what survive.sh calls)
bash tools/rea-bootstrap.sh              # install/enable everything (install-ultimate.sh uses this)
```

`install-ultimate.sh` (step 7b, `HERMES_REA_ENGINES=auto`) and `tools/survive.sh` (section 3c,
`check`) both call it, so a fresh machine and a rebooted one end up in the same state. Engines are
installed as the **exact versions REA validates** (WABT 1.0.42, binwalk 3.1.0, native Wakaru
1.18.0, Ghidra 12.2, JADX, Rizin, ilspycmd, tshark, unblob, pwntools, mitmproxy, apktool, gdb,
frida-tools, sigrok, node). Paid/closed providers (Hopper, IDA, JEB) are deliberately **not**
installed; REA uses them if you supply your own.

Three surfaces, all live (`tools/rea-bootstrap.sh --check` reports on the registration):

| surface | tools | what it is for |
|---|---|---|
| `rea_*` | 54 | the curated, task-shaped tools (evidence ids, spill handling, per-call `timeout_s`) |
| `mcp__hermes__rea_*` | 54 | the pack's MCP mirror, for MCP clients pointing at the pack |
| `mcp__rea__*` | 209 | REA's own MCP server surface (full protocol surface, own schemas) |

The MCP entry is registered in the **canonical form REA recognises** (`command: <node>`,
`args: ["…/rea.mjs", "mcp"]` plus the engine env) — a wrapper-script command is classified as
foreign by REA's own `doctor`, which then reports `config_drift` on a working install. The wrapper
file still exists for non-Hermes MCP clients.

**Honest limits** (each one measured, see the checklist): a large stripped binary exceeds practical
Ghidra allowances because the bridge decompiles every procedure — use REA's `--snapshot` or raise
`HERMES_REA_GHIDRA_TIMEOUT_MS`; `frida instrument` needs a rooted device; `decode_signal_recording`
needs a real logic-analyzer capture; `dart_aot` needs a Flutter APK; calls made through the raw
`mcp__rea__*` surface are not retained in the local evidence store (the plugin path is what keeps
records). Full findings register (F1–F57) and batch record: `docs/REA_PLUGIN_CHECKLIST.md`.

## 🎨 Design Taste — hermes-taste

[tasteskill](https://github.com/leonxlnx/taste-skill) (MIT) is an agent skill for building company
sites at the level of figma.com and x.ai instead of assembling a generic landing page. It is also
**10 Node scripts plus a 36 MB asset library**, which is not something a prompt file can run. This
plugin vendors the whole skill (verbatim, `skill/UPSTREAM.json` records the commit and the tree
hash) and exposes it as native tools, with one supervised runner that resolves Node, resolves
Chrome and reports the script's real exit code.

```bash
hermes plugins enable hermes-taste      # then: /taste status
```

| Tool | What it does |
|------|-------------|
| `taste_status` | Node 22+? Which Chrome, and did this host need a `--no-sandbox` wrapper? Skill version + upstream commit, and whether a build is armed in the project. |
| `taste_guide` | Read SKILL.md or any of the 22 references (`layout-v4`, `copy`, `sections`, `photos`, `moments`, `perf`, `gate`, …) — the rules the build is judged by. Topics are names, confined to the skill. |
| `taste_start` | Deal three palettes + three type pairings for a page kind/trade, then print the Google Fonts link, stylesheet links and `:root` block for the pair you take. |
| `taste_gate` | Arm a build, run the checks, read its state, or close it with the user's words. Exit 1 = the page may not be called finished. |
| `taste_check` | The real-browser reviewer: layout, containment, text, nav, hover, motion, images, forms, a11y — FAIL/WARN per screen. `widths`, `narrow`/`no_narrow`, `stops`, `probe`, `address_allow`, `rhythm_widths`, `tiles_tol` and the `no_*` module switches are all reachable. |
| `taste_copy` | Copy linter: chatbot residue, leftover placeholders, the old slop words, stock phrases, a device used as a tic. |
| `taste_perf` | Bytes by type, requests, fonts, images, WebGL contexts, long tasks, FCP/LCP, layout shift against the budget in `references/perf.md`. |
| `taste_effects` | List / deal / index / gallery the shader and pattern effect kit (tech, gaming and software pages only). `index`/`gallery`/`publish` run in the writable work copy, never in the vendored tree. |
| `taste_moments` | List / deal / audit the scroll and entrance moments, respecting the 4-live-WebGL budget. |
| `taste_photos` | 413 vetted photographs by trade, a live Wikimedia search for stand-ins (`subject`, `place`, `tone`), fetch into the site, and the one footer credit line (`href`, `page`). |
| `taste_icons` | Real brand / file-type / UI icons (Gil Barbara CC0, Simple Icons CC0, vscode-icons MIT, Lucide ISC) written into the site as SVGs with credits; `size`, `tile`, `mono`, `nocrop`, `mask`, `base`, `limit`, `tags`. |
| `taste_shoot` | Full-page screenshot plus one tile per section at desktop and phone width, so the page can be looked at instead of inferred. |

**Safe by construction.** Commands that publish (`effects index|gallery|publish`, `moments index|gallery`)
run against a writable copy of the skill in the plugin's state dir, so the vendored tree stays
byte-identical and a read-only install still works; every output path (`out`, `dir`, `tiles`) is
resolved and **refused** if it would land inside the skill — a project whose `assets/` is symlinked to
the skill cannot accidentally publish into it. Runs are serialized per project across processes (thread lock + OS file lock, because the tools
share `.taste-skill/`), a cancelled call kills the whole Node/Chrome tree, and the `--no-sandbox` wrapper is
POSIX-only (on Windows the tool reports "no usable browser" instead of writing a script Windows cannot
execute). Upstream's MIT text ships in `licenses/tasteskill-LICENSE` with `THIRD_PARTY_NOTICES.md`.

**Two host preconditions, both real.** Node 22+ (the scripts need global `WebSocket`/`fetch`), and
a Chrome/Chromium/Edge binary. On Ubuntu 23.10+ AppArmor blocks Chrome's unprivileged
user-namespace sandbox, so the scripts — which pass no `--no-sandbox` and cannot be told to — abort
with `No usable sandbox!`. The plugin probes Chrome **with the same argv the scripts use** and, when
it hits that, points `CHROME_PATH` at a generated wrapper that adds the flag (state dir only, never
the plugin dir). That probe exists because a `--dump-dom` probe passes on such a host and then every
browser tool fails: `taste_status` reports the mode it settled on.

**Honest limits.** The checks are a strong proxy, not a designer: `taste_check` catches the faults a
reviewer marks by eye, `taste_copy` catches copy tells, and the gate blocks only on fixable FAILs —
it cannot tell you the brief was wrong. Photographs are licensed stand-ins unless the client supplies
their own. Effects and scenes are refused on place, product and service pages, because the skill's house rule
keeps shader work for technical trades — that is a refusal by design, not a missing feature.

## 🎯 The Vibe Coding Stack

```
┌─────────────────────────────────────────────────────────────────┐
│                    Hermes AI Agent Loop                          │
├─────────────────────────────────────────────────────────────────┤
│                                                                  │
│   ┌─────────────────┐   ┌──────────────┐   ┌──────────────────┐  │
│   │  hermes-lsp     │   │ hermes-semble│   │hermes-graphify   │  │
│   │  (per-file      │   │ (semantic    │   │ (structural      │  │
│   │   depth)        │   │  search)     │   │  understanding)  │  │
│   │                 │   │              │   │                  │  │
│   │ lsp_verify      │   │ semble_search│   │ graphify_query   │  │
│   │ lsp_completions │   │ find_related │   │ graphify_path    │  │
│   │ lsp_hover       │   │ stats        │   │ graphify_explain │  │
│   │ lsp_definition  │   │ reindex      │   │ god_nodes        │  │
│   │ lsp_auto_fix    │   │ status       │   │ stats            │  │
│   │ lsp_servers     │   │              │   │ find             │  │
│   │ lsp_diagnostics │   │              │   │ community        │  │
│   └─────────────────┘   └──────────────┘   └──────────────────┘  │
│                                                                  │
│   ┌──────────────────────────────────────────────────────────┐   │
│   │  hermes-effect-engine (functional core for all tools)    │   │
│   │  effect_run • effect_scope • effect_service • inspect   │   │
│   └──────────────────────────────────────────────────────────┘   │
│                                                                  │
│   ┌──────────────────────────────────────────────────────────┐   │
│   │  hermes-tps (t/s status bar + plugin usage indicators)  │   │
│   └──────────────────────────────────────────────────────────┘   │
│                                                                  │
│   Workflow:                                                      │
│   1. Semble → find the right file/concept semantically           │
│   2. Graphify → explain how it connects to everything else      │
│   3. LSP → verify correctness after every edit                  │
│   4. Effect engine → compose operations with typed error safety │
│                                                                  │
└─────────────────────────────────────────────────────────────────┘
```

### The Full Plugin Inventory (21 plugins, 183 tools)

| Plugin | Purpose |
|--------|---------|
| hermes-effect-engine | Typed functional core — effect_run, effect_scope, effect_service, effect_inspect |
| hermes-lsp | Per-file code intelligence — diagnostics, completions, hover, definition, auto-fix (auto-installs missing npm servers) |
| hermes-semble | Semantic code search — hybrid BM25 + embeddings |
| hermes-graphify | Structural understanding — knowledge graph, call chains, communities |
| hermes-codegraph | Deterministic AST code graph — callers, callees, impact |
| hermes-codegraph-context | Advanced analysis — dead code, complexity, call chains, Spring |
| hermes-orchestra | Spec-driven development — OpenSpec artifact DAG + Beads issue tracking |
| hermes-searxng | Metasearch across 170+ engines (general, news, images, video, science) |
| hermes-cloakbrowser | Stealth browser automation for JS-heavy / anti-bot pages |
| hermes-vault | Persistent memory vault — legacy task plugin (disabled; superseded by obsidian-hindsight) |
| obsidian-hindsight | Memory provider — Hindsight engine + Obsidian vault as one Hermes memory layer (prompt block, per-turn vault recall, 6 hindsight + 7 vault tools, `/vault` command). Set `memory.provider: obsidian-hindsight` |
| hermes-agents | Multi-agent orchestration — 20+ specialist personas, auto-synced skills |
| hermes-tps | TUI status bar — t/s, plugin usage indicators, 💭REF/🎯AGG MoA role chip |
| hermes-moa-trigger | MoA planning trigger — automatic max-reasoning pass on todo/plan writes + manual planning_trigger tool |
| hermes-memory-tdai | Four-layer agent memory — L0 conversations → L1 atoms → L2 scenarios → L3 persona via TencentDB Agent Memory |
| hermes-dsh | DeepSeek Harness integration — drive the dsh headless agent + introspect its durable session store |
| hermes-anchored | Anchored Standard — narrow the first request to a minimal tool catalog, restore the full catalog after |
| hermes-cross-memory | Cross-memory between Claude Code and Hermes — bi-directional sync/search/list/read/write/forget of both agents' file-based memory |
| hermes-taste | Design taste — vendored tasteskill 2.5.1: deal palettes/type, real photographs + brand icons, effects + moments, browser checker, copy linter, perf budget, finish gate |
| hermes-cloudflare-audit | Security audit — vendored Cloudflare security-audit skill + 14 tools: advise/plan/merge/cross/final, dependency advisories, diff-review CI gate with baseline, validators, agent driver, 525-assertion selftest |

### The Self-Correcting Loop

```
1. Agent edits file.py
2. Agent calls lsp_verify(filepath="file.py", content="<new content>")
3. LSP server returns diagnostics (errors, warnings)
4. If errors found:
   a. Agent calls lsp_auto_fix(filepath="file.py")
   b. Agent applies suggested fixes
   c. Agent re-verifies
5. Only when passed=true does the agent proceed
```

This eliminates the most common failure mode of AI coding agents: **silently shipping broken code**.

## 🧠 Memory provider: Obsidian + Hindsight (`obsidian-hindsight`)

The Obsidian vault is wired the same way Hindsight is: as the active Hermes memory
provider (`memory.provider: obsidian-hindsight`, plugin `plugins/obsidian-hindsight/`),
composing the catalog `hindsight` provider (engine) with the vault layer. Hermes allows
one external memory provider at a time; this provider is that one slot and exposes both
layers: system prompt block (Hindsight + vault map), per-turn vault recall plus Hindsight
recall, 6 `hindsight_*` + 7 `vault_*` tools and the `/vault` command. The legacy
`hermes-vault` task plugin is disabled and listed in `~/.hermes/state/pack-plugins-optout`.
Checklist and proofs: `docs/OBSIDIAN_HINDSIGHT_PROVIDER_CHECKLIST.md`.

Fresh machine (install-ultimate.sh Step 5c does the same):

    hermes plugins install hindsight --yes-deps --enable     # engine (catalog memory provider)
    hermes config set memory.provider obsidian-hindsight     # compose engine + vault
    # vault root: HERMES_VAULT_DIR in ~/.hermes/.env (default ~/vault)
    # env knobs: OBSIDIAN_HINDSIGHT_RECALL_*, _GET_CHARS, _INNER_PREFETCH_TIMEOUT,
    #            _INNER_STUCK_AFTER, _LOCK_FILE (defaults in the checklist section 16)

## 🔗 Vault <-> Hindsight bridge (vault_hindsight_bridge.py)

One memory, two views: the Obsidian vault (QMD collection) and the Hindsight bank
`hermes` are kept in sync by `tools/vault_hindsight_bridge.py` (stdlib only, installed
to `~/.hermes/bin/`).

- Vault -> Hindsight: every eligible note is retained as document `vault:<note id>`
  (re-retained only when its rendered content changed; removed notes delete their
  document). Skipped: `.obsidian/`, `templates/`, `agent-memory/hindsight/`,
  notes with `hindsight: off`, secret-looking names or content (`hindsight: force`
  overrides), and notes over 256 KB.
- Hindsight -> vault: generated notes under `<vault>/agent-memory/hindsight/`
  (`index.md`, `recent.md`, `promotion-candidates.md`, `corrections.md`, `pages/`),
  rewritten only when their body changes.
- Corrections: editing a generated note is diffed on the next sync, retained in
  Hindsight with `authority:user`, affected observations are invalidated, and the
  note is regenerated; `corrections.md` lists it.
- Hermes default memory (MEMORY.md / USER.md) is never written; `promotion-candidates.md`
  only lists high-proof observations for a manual promotion.

Wiring: the `obsidian-hindsight` memory provider (the active `memory.provider`; the
legacy `hermes-vault` task plugin is disabled and listed in
`~/.hermes/state/pack-plugins-optout`) spawns one detached sync at session start and
session end, and the user timer `hermes-vault-bridge.timer` runs every 3 minutes
(`systemd/`). `tools/survive.sh` section `[3d]` installs the script + units, enables the
timer, runs a sync and checks freshness in `--check`. Checklist and proofs:
`docs/OBSIDIAN_HINDSIGHT_PROVIDER_CHECKLIST.md`.

    /usr/bin/python3 ~/.hermes/bin/vault_hindsight_bridge.py status
    /usr/bin/python3 ~/.hermes/bin/vault_hindsight_bridge.py sync --dry-run
    /usr/bin/python3 ~/.hermes/bin/vault_hindsight_bridge.py verify

Unit tests: `python3 -m unittest tools.tests.test_vault_hindsight_bridge`.

## 🔗 Shared memory across Hermes, Claude Code and Codex (`shared-memory/`)

One memory store, three agents: the `shared-memory` MCP server (stdio, Python) wraps the
same Obsidian vault (it imports `obsidian-hindsight`'s `vault_layer.py`) and the Hindsight
bank `hermes`, and is registered in Claude Code and Codex while Hermes keeps its provider.

    bash shared-memory/install.sh      # idempotent: MCP entries, Claude hooks, ~/.codex/AGENTS.md
    tests: python -m unittest discover -s shared-memory/tests

- Tools: `memory_recall(query, scope)`, `note_search`, `note_get`, `note_write`,
  `memory_retain`, `memory_status`.
- Every write carries `source:<agent>` (Hindsight: `src:<agent>`) and `scope:global` or
  `scope:project:<name>`; reads filter to global plus the requested project. Authority
  order (stated in every injected block): human-edited vault note > retained fact > agent
  inference; disagreements are recorded as corrections.
- Claude Code: MCP entry `shared-memory` (user scope) plus hooks in `~/.claude/settings.json`:
  SessionStart (authority + vault map), UserPromptSubmit (top recall for the prompt),
  SessionEnd (retain the last exchange as `src:claude`, scope `project:<cwd>`).
- Codex: MCP entry in `~/.codex/config.toml` plus `~/.codex/AGENTS.md` (when to recall, how
  to store, scope rules). Codex has no hooks, so AGENTS.md is the instruction surface.
- `install-ultimate.sh` Step 5d and `tools/survive.sh` section 3e call the installer.
- Hindsight down or out of GPU memory: the vault half still answers and the result says
  `degraded: hindsight: ...`.
Checklist, proofs and benchmarks: `docs/VAULT_HINDSIGHT_BRIDGE_CHECKLIST.md`.

## 🔋 Iteration budget — 1,500 turns, enforced

Hermes ships `agent.max_turns: 150` and a long task dies with
`⚠ Iteration budget reached (150/150) — response may be incomplete`. The budget in
`~/.hermes/config.yaml` is raised to **1500** here, and kept raised:

```bash
tools/enforce-iteration-budget.sh          # raise to the floor (idempotent)
tools/enforce-iteration-budget.sh --check  # exit 1 if it has drifted back down
HERMES_MIN_MAX_TURNS=3000 tools/enforce-iteration-budget.sh --floor 3000
hermes config get agent.max_turns          # what the CLI will actually use
```

It **only ever raises**, never lowers, so it is safe on every boot. `survive.sh`
runs it through the self-heal pass (`@reboot` + daily cron), which is what makes the
value survive `hermes update`, a fresh `hermes setup` (that is where 150 comes from),
a config migration, and a reboot. The resolution order it fights against:
`--max-turns` flag > `agent.max_turns` > legacy root `max_turns` > `$HERMES_MAX_ITERATIONS`.

`delegation.max_iterations` (subagents) is a separate knob, already 5000 here.

## 🗺️ Supported Languages

49 languages via language servers. **Auto-install:** npm-installable servers (`sql-language-server`, `typescript-language-server`, `bash-language-server`, `dockerfile-language-server-nodejs`, `yaml-language-server`, `vscode-json/html/css-languageserver`, `graphql-language-service-server`, `@prisma/language-server`, `@anthropic/pgls`, `intelephense`, `svelte-language-server`, `@vue/language-server`, `@astrojs/language-server`, `perlnavigator`, `matlab-language-server`, `makefile-language-server`) install automatically on first use (`npm install -g <pkg>`, once per session, non-interactive). Package-manager servers (clangd, marksman, gopls, rust-analyzer, etc.) show an install hint.

| Language | Server | Install |
|----------|--------|---------|
| Python | Pyright / basedpyright | `pip install pyright` |
| TypeScript / JavaScript | typescript-language-server | auto (`npm i -g typescript-language-server`) |
| Rust | rust-analyzer | `rustup component add rust-analyzer` |
| Go | gopls | `go install golang.org/x/tools/gopls@latest` |
| C / C++ | clangd | `apt install clangd` / `brew install llvm` |
| JSON / YAML / HTML / CSS | vscode-* languageservers | auto (npm) |
| Bash | bash-language-server | auto (npm) |
| Dockerfile | dockerfile-language-server-nodejs | auto (npm) |
| SQL / PLSQL / TSQL / MySQL / SQLite | sql-language-server | auto (npm) |
| GraphQL | graphql-language-service-server | auto (npm) |
| Prisma | @prisma/language-server | auto (npm) |
| + 30 more | marksman, texlab, lemminx, taplo, bufls, R, Julia, Matlab, terraform-ls, nil, cmake, PowerShell, Eclipse JDT, Kotlin, Metals, Roslyn, intelephense, Solargraph, Perl, Lua, Swift, Elixir, Erlang, Haskell, Vue, Svelte, Astro, Pyright, PHP | per-language hints |

## 🏗️ Architecture

```
~/.hermes/plugins/
├── hermes-effect-engine/     # Effect-ts-style functional core (stdlib only)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # TypedError, ServiceContainer, Scope, Fiber, Effect, Schema, ToolDef
│                              # Thread-safe, .env-configured
│
├── hermes-lsp/               # LSP code intelligence — 49 languages (stdlib only)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # LSPManager, LSPClient, JSON-RPC, cross-repo fallback
│                              # Thread-safe, .env-configured
│
├── hermes-semble/            # Semantic code search (requires: pip install semble)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # _SembleEngine, BM25+semantic hybrid search
│                              # Thread-safe, .env-configured
│
├── hermes-graphify/          # Knowledge graph (requires: pip install graphifyy)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # _GraphEngine, dependency graph queries, JIT auto-build, auto-.gitignore
│                              # Thread-safe, .env-configured
│
├── hermes-tps/               # t/s status bar (stdlib only)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # post_api_request hook + HermesCLI monkey-patch
│                              # Thread-safe, no deps
│
├── hermes-memory-tdai/       # Four-layer agent memory (auto-clones TencentDB gateway)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # L0-L3 client, gateway supervisor, auto npm install
│                              # Thread-safe, stdlib HTTP client
│
├── hermes-dsh/               # DeepSeek Harness integration (managed npm install)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # dsh_run + session introspection, SSE proxy
│                              # Thread-safe, stdlib HTTP
│
├── hermes-anchored/          # Anchored Standard tool trajectory (stdlib only)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # llm_request middleware: turn-1 anchor, turn-2+ full catalog
│                              # Thread-safe, no deps, durable state
│
├── hermes-cross-memory/      # Cross-memory between Claude Code and Hermes (stdlib only)
│   ├── plugin.yaml           # Hermes plugin manifest
│   └── __init__.py           # bi-directional sync + search of Hermes MEMORY/USER <-> Claude fact files
│                              # Thread-safe, atomic writes, no deps
│
├── hermes-taste/             # Design taste — vendored tasteskill 2.5.1 (Node 22+ + Chrome)
│   ├── plugin.yaml           # Hermes plugin manifest (declares the 12 tools)
│   ├── __init__.py           # node/chrome resolution + 12 script wrappers, no deps
│   ├── UPSTREAM.json         # upstream repo, commit, licence, tree hash
│   └── skill/                # verbatim upstream skill: SKILL.md + 22 references
│                              # + 10 scripts + 36 MB assets (photos, icons, effects)
│
├── hermes-cloudflare-audit/    # Security audit — vendored Cloudflare skill + 14 tools (Node 18+)
│   ├── plugin.yaml           # Hermes plugin manifest (declares the 14 tools)
│   ├── __init__.py           # node/skill resolution, run workspace, 14 CLI wrappers, no deps
│   └── UPSTREAM.json         # upstream repo, commit, licence, integrity manifest, change policy
│
└── _shared/                  # Shared dependency management
    └── deps.py               # JIT dep installer — auto-installs deps on first use (ask=False)
```

The vendored skill files live outside `plugins/` because upstream's own tests and
docs reference them by relative path: `skills/security-audit/` (the skill Hermes
loads), `examples/sparse-checkout/` (a git fixture two upstream tests resolve as
`../../examples/…`) and `containers/` (the disposable-container kit `SKILL.md`
points at). Editing them is refused by `tools/verify-security-audit-vendor.sh`,
which checks all 88 files against `docs/vendor/security-audit.sha256`.

### Thread Safety Architecture

```
Main Thread (Hermes agent loop)          Reader Thread (per LSP client)
─────────────────────────────            ─────────────────────────────
send_request() ──── stdin ──────►        read_loop() ──── stdout ◄────
  ↑under _lock                             │
  │                                        ├── _read_line_timeout()
  │                                        └── _handle_message()
  │                                              │
  │                                       _diagnostics ←── under _diag_lock
  │                                              │
  ◄──── pending_requests[id].event.set() ─────────┘
       under _lock

Manager (singleton)
  _clients ─── under _lock
  _known_roots ─── under _known_roots_lock
  _cross_repo_cache ─── under _cross_repo_cache_lock
```

All shared state is protected by dedicated locks. No lock ordering deadlocks — the manager never holds a client lock while acquiring another, and vice versa.

### Environment Variable Configuration

Every timeout, limit, and interval is configurable via environment variables with sensible defaults. **70+ environment variables** across all fourteen plugins (LSP/EE/semble/graphify use `HERMES_*`; memory-tdai uses `TDAI_*`; codegraph uses `HERMES_CODEGRAPH_*`/`HERMES_CGC_*`):

```bash
# ── LSP timeouts ──────────────────────────────────────────
HERMES_LSP_REQUEST_TIMEOUT=15           # Per-request timeout (seconds)
HERMES_LSP_HEADER_TIMEOUT=5             # Header read timeout
HERMES_LSP_CONTENT_TIMEOUT=30           # Content read timeout
HERMES_LSP_DIAGNOSTICS_TIMEOUT=5        # Max wait for diagnostics after edit
HERMES_LSP_STOP_TIMEOUT=5               # Max wait for server process to stop
HERMES_LSP_CHECK_TIMEOUT=10             # Server binary check timeout

# ── LSP limits ────────────────────────────────────────────
HERMES_LSP_MAX_DIAGNOSTICS=20           # Max errors returned
HERMES_LSP_MAX_WARNINGS=20              # Max warnings returned
HERMES_LSP_MAX_INFO=10                  # Max info diagnostics returned
HERMES_LSP_MAX_COMPLETIONS=30           # Max completions returned
HERMES_LSP_MAX_CONTENT_LENGTH=10485760  # Max message body (10MB)

# ── LSP lifecycle ─────────────────────────────────────────
HERMES_LSP_CLIENT_TTL=300               # Idle client eviction (seconds)
HERMES_LSP_EVICTION_INTERVAL=60         # Eviction sweep interval
HERMES_LSP_POLL_INTERVAL=0.01           # Reader thread poll interval
HERMES_LSP_READ_CHUNK_SIZE=4096         # Stdout read chunk size
HERMES_LSP_READ_POLL_INTERVAL=0.01      # Read poll interval

# ── Cache TTLs ────────────────────────────────────────────
HERMES_LSP_SERVER_CACHE_TTL=60          # Server availability cache
HERMES_LSP_CROSS_REPO_CACHE_TTL=30      # Cross-repo lookup cache
HERMES_LSP_KNOWN_ROOTS_MAX=50           # Max tracked project roots
HERMES_LSP_CROSS_REPO_CACHE_MAX=100     # Max cross-repo cache entries

# ── Effect engine ─────────────────────────────────────────
HERMES_EFFECT_RETRY_MAX_ATTEMPTS=3      # Effect retry attempts
HERMES_EFFECT_RETRY_DELAY_MS=1000       # Delay between retries
HERMES_EFFECT_RETRY_MAX_DELAY_MS=30000  # Max exponential backoff
HERMES_EFFECT_DEFAULT_TIMEOUT_MS=30000  # Effect run timeout
HERMES_EFFECT_SHELL_TIMEOUT=30          # Shell command timeout
HERMES_EFFECT_FIBER_JOIN_TIMEOUT=30     # Fiber join timeout
HERMES_EFFECT_POOL_SIZE=4               # Thread pool size

# ── Semble ────────────────────────────────────────────────
HERMES_SEMBLE_CACHE_SIZE=10             # Max cached indexes (LRU eviction)
HERMES_SEMBLE_TOP_K=5                   # Default results per search
HERMES_SEMBLE_SNIPPET_LINES=10          # Default snippet line count
HERMES_SEMBLE_INDEX_TIMEOUT=120.0       # Max seconds to wait for indexing

# ── Graphify ──────────────────────────────────────────────
HERMES_GRAPHIFY_GRAPH=""                # Default graph path
HERMES_GRAPHIFY_CACHE_SIZE=10           # Max cached graphs (LRU eviction)
HERMES_GRAPHIFY_QUERY_DEPTH=3           # Default traversal depth
HERMES_GRAPHIFY_TOKEN_BUDGET=2000       # Default output token budget
HERMES_GRAPHIFY_MAX_FILE_SIZE=104857600 # Max graph file size (100MB)

# ── Memory-Tdai (TencentDB gateway) ───────────────────────
TDAI_GATEWAY_HOST=127.0.0.1             # Gateway host
TDAI_GATEWAY_PORT=8420                  # Gateway port
TDAI_GATEWAY_API_KEY=""                 # Optional gateway API key
TDAI_TIMEOUT=15                         # HTTP client timeout
TDAI_REPO_DIR=~/.hermes/tdai/tencentdb-agent-memory  # Gateway repo location
TDAI_DATA_DIR=~/.hermes/tdai/data       # L0-L3 storage
TDAI_LLM_BASE_URL=""                    # LLM endpoint for L1-L3 extraction
TDAI_LLM_API_KEY=""                     # LLM API key
TDAI_LLM_MODEL=""                       # LLM model name
HERMES_LSP_INSTALL_TIMEOUT=180          # npm auto-install timeout (seconds)

# ── Cross-Memory (Claude Code <-> Hermes) ─────────────────────
HERMES_CROSS_MEMORY_HERMES_DIR=~/.hermes/memories   # Hermes memory store
HERMES_CROSS_MEMORY_CLAUDE_DIR=~/.claude/projects   # Claude Code project memory root
HERMES_CROSS_MEMORY_GLOBAL_CLAUDE=~/.claude/CLAUDE.md  # Global CLAUDE.md (searched, optional)
HERMES_CROSS_MEMORY_CWD=$PWD                        # cwd used to derive Claude project dir
HERMES_CROSS_MEMORY_SEARCH_LIMIT=20                 # default cross-store search limit

# ── Taste (design) ────────────────────────────────────────
HERMES_TASTE_NODE=""                    # node binary (auto: PATH, then ~/.hermes/tools/node-*)
HERMES_TASTE_CHROME=""                  # browser binary (auto: CHROME_PATH, then Playwright/Puppeteer caches)
HERMES_TASTE_STATE_DIR=~/.cache/hermes-taste  # Chrome wrapper, probe cache, script temp (never in the plugin dir)
HERMES_TASTE_PROJECT_DIR=$PWD           # default project for .taste-skill/ markers, history, crops
HERMES_TASTE_TIMEOUT=240                # seconds for a plain script run
HERMES_TASTE_TIMEOUT_BROWSER=900        # seconds for gate / checker / perf / shoot
HERMES_TASTE_MAX_TIMEOUT=1800           # hard ceiling for any run
HERMES_TASTE_OUTPUT_CHARS=12000         # output kept per call (head + tail; verdicts live at the tail)
HERMES_TASTE_GUIDE_CHARS=40000          # SKILL.md / reference text returned by taste_guide
```

## 🛠️ Operations — durability, verification & known limits

### One command keeps the whole stack alive

```bash
bash tools/survive.sh            # apply everything (idempotent)
bash tools/survive.sh --check    # report only; exits non-zero on gaps
```

It (1) syncs plugin files repo → `~/.hermes/plugins` — **the installed copy is what runs**,
so a stale install silently lacks the repo's fixes; (2) re-applies the fork-local Hermes core
fixes; (3) applies the SearXNG engine tuning; (4) warms the memory-tdai gateway; (5) enables
services for boot; (6) installs its own schedule (`@reboot` + daily). A `flock` guard stops
overlapping runs from fighting over the plugin dir or the crontab.

`install-ultimate.sh` calls it, so a fresh machine gets all of it in one step.

### Survives `hermes update`

Hermes core has no plugin-toolset check against the persisted plugin-key cache, so every
enabled plugin toolset is falsely warned as `Unknown toolsets: agents, anchored, …`; and the
general plugin sweep double-scans `cron_providers`, printing `Failed to load plugin 'chronos'`.
Upstream still has both. `tools/self-heal-hermes-core-fixes.sh` re-applies the fixes after any
`hermes update` / `git reset --hard` (they are discarded otherwise). It detects by injected
marker, not commit SHA, and verifies the **outcome** — `git cherry-pick --no-commit` can return
0 without applying anything.

### Verify the pack

```bash
bash tools/verify-pack-completeness.sh                           # the completeness gate (7 checks)
bash tools/verify-pack-completeness.sh --validate                # + hermes plugins validate, each
bash tools/survive.sh --check                                    # stack health
python3 tools/searxng_engine_tune.py --probe                     # per-engine live yield
python3 claude-code/test_lsp.py                                  # LSP suite
python3 claude-code/test_bridge.py                               # MCP bridge suite (34 checks)
python3 claude-code/test_security_audit.py                       # security-audit suite (14 checks)
python3 tools/plugin_usage.py                                    # activity tracking
hermes plugins validate plugins/hermes-taste                     # manifest + declared-tool gate
python3 plugins/hermes-taste/tests/test_hermes_taste.py           # taste suite (39 checks, real Chrome)
python3 tools/taste_flag_audit.py                                 # every CLI flag must be typed (drift gate)
python3 tools/taste_benchmark.py --browser                        # per-tool cold/warm timings
```

`verify-pack-completeness.sh` is the one command that answers "is anything in here
shipped but inert?": manifest↔registration parity, installed, **enabled** (a copied
plugin that is not in `plugins.enabled` never registers — that failure mode cost a
plugin its entire toolset), skills current, vendored integrity, stub markers, and
the documented inventory against the live registry. `survive.sh` runs it advisory
in `[1d]`; for a release it must exit 0.

### Known limits (deliberate, not defects)

- **No new embedding models.** The vault plugin disables model downloads and serves BM25
  keyword search instead of QMD's hybrid search; QMD would otherwise fetch an embedder
  (~333 MB) plus a reranker. Opt in with `HERMES_VAULT_ALLOW_MODEL_DOWNLOAD=1`. If QMD's GPU
  path ever runs, note it selects GPU 1 (Tesla P40, sm_61) and fails with
  `no kernel image is available for execution on device` — `QMD_FORCE_CPU=1` avoids that.
- **Semble / Graphify index the working directory.** Index a project, never a home or vendor
  tree. The pre-flight cap is **calibrated from measurement**, not chosen: Semble counts ~99k
  files in `~/.hermes/hermes-agent` while the plugin's own counter sees 12,329 (8x — different
  ignore rules) and indexing it failed at 144 s against a 120 s budget. The cap (8,000 counted
  files) therefore sits between "indexes fine" (rathena-AI-world: 5,423 → OK) and "certain to
  time out". Cost is **not** a clean function of file count (a 116k-file tree indexed in 100 s
  while a 97k-file tree failed at 144 s), so Semble **hard-refuses only above 150,000** files and
  merely warns in the 90k-150k grey zone — refusing a tree that would have worked is its own
  defect. Graphify retries a failed build after a 300 s cooldown rather than reporting the failure
  forever.
- **`vault` needs a vault directory** (`HERMES_VAULT_DIR`). Without hybrid models it serves
  keyword search and reports `mode: keyword`, so the degradation is visible rather than silent.
  `tdai` needs its gateway on `:8420`; `tdai_status` probes it live, so it reports the true state
  rather than a flag cached at import time.
- **SearXNG engines rot.** The popular ones (google/duckduckgo/brave/startpage) are CAPTCHA'd
  or rate-limited from a data-centre IP, which yields **zero results for every query** while
  still returning HTTP 200. `tools/searxng_engine_tune.py` enables the engines that measurably
  answer and re-probing is a one-liner.

---

## 🔄 Comparison

| Feature | hermes-ultimate-coding | OpenCode | Claude Code |
|---------|------------------------|----------|-------------|
| **Effect-ts typed errors** | ✓ (Python) | ✓ (TypeScript) | ✗ |
| **Effect-ts DI container** | ✓ | ✓ (Layer) | ✗ |
| **Effect-ts Scope + Fiber** | ✓ | ✓ | ✗ |
| **LSP diagnostics** | ✓ (7 tools) | ✓ | ✓ |
| **LSP completions** | ✓ | ✓ | ✓ |
| **LSP go-to-definition** | ✓ + cross-repo | ✓ (single workspace) | ✓ |
| **LSP auto-fix** | ✓ | ✗ | ✗ |
| **Cross-repo resolution** | ✓ (self-adapting) | ✗ | ✗ |
| **Idle client eviction** | ✓ | ✗ | ✗ |
| **Thread safety** | ✓ (dedicated locks) | ✗ (single-threaded) | N/A |
| **Timeouts on all I/O** | ✓ (configurable) | Partial | ✓ |
| **Environment variable config** | ✓ (70+ vars) | ✗ (hardcoded) | ✗ |
| **Zero external deps (LSP + EE)** | ✓ (stdlib only) | ✗ (Effect-ts, AI SDK) | ✗ (bundled) |
| **Agent-agnostic** | ✓ (Hermes, OpenCode, Cline) | ✗ (OpenCode only) | ✗ (Claude Code only) |
| **Survives updates** | ✓ (user plugin dir) | ✗ (monorepo) | ✗ (bundled) |
| **Languages** | 49 | ~10 | ~10 |
| **Semantic code search** | ✓ (Semble) | ✗ | ✗ |
| **Knowledge graph** | ✓ (Graphify) | ✗ | ✗ |
| **Auto-.gitignore** | ✓ (graphify-out/ on build) | ✗ | ✗ |
| **JIT auto-build graph** | ✓ (builds on first use) | ✗ | ✗ |
| **t/s status bar** | ✓ (Hermes TUI) | ✗ | ✗ |
| **Four-layer agent memory** | ✓ (TencentDB gateway) | ✗ | ✗ |
| **Cross-memory (Claude <-> Hermes)** | ✓ (hermes-cross-memory) | ✗ | ✓ (own memory only) |
| **Auto-setup on fresh machines** | ✓ (all 21 plugins self-bootstrap) | ✗ | ✗ |

## 📄 License

MIT

---

<p align="center">
  <b>hermes-ultimate-coding</b> — Ultimate vibe coding plugins for Hermes AI agent.
</p>
