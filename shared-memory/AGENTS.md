# Shared memory across Hermes, Claude Code and Codex

You (Codex) share one memory store with Hermes and Claude Code: the Obsidian vault
(/home/lot399/vault) and the Hindsight bank `hermes`, reached through the `shared-memory`
MCP server configured for this CLI.

Rules:
- Before answering anything about past work, decisions, preferences or earlier sessions,
  call the `shared-memory` tool `memory_recall` with your question and `scope` either
  `global` (user-wide facts, decisions, preferences) or `project` (this working directory's
  project). Call `note_search` / `note_get` to read a vault note, `memory_status` if a
  lookup fails.
- When you learn a durable fact, decision or preference, store it: `note_write` for a
  long-form note in the vault, or `memory_retain` for a single dated fact in Hindsight.
  Writes are tagged with your agent name (codex) and scope automatically; write
  project-specific facts with `scope: "project"`.
- Authority order: a human-edited vault note (frontmatter `origin: user`) beats any
  retained fact, which beats agent inference. A record tagged `source:<agent>` or
  `src:<agent>` was written by that agent (hermes, claude, codex): weigh it by the same
  order, and if you disagree record a correction instead of silently rewriting it.
- Scope: `scope:global` records apply everywhere; `scope:project:<name>` records apply
  only inside that project. Never carry a project record into another project.
- You are Codex. Your own working rules stay in this AGENTS.md and the project's
  AGENTS.md; Hermes and Claude Code keep their own native instruction files. The shared
  store carries durable knowledge only, never tool rules.
