"""obsidian-hindsight - one Hermes memory provider over Hindsight + the Obsidian vault.

Hindsight is the automatic working memory (facts extracted from every turn, recalled
before every turn). The Obsidian vault is the deliberate memory the user curates.
Hermes allows ONE external memory provider at a time (``memory.provider``), so this
plugin is that one provider and composes both layers:

  * system prompt block   Hindsight's block + a map of the vault (layout, notes, rules)
  * per-turn recall       vault notes relevant to the message (fresh scan, BM25) plus
                          Hindsight's own recall, injected together
  * per-turn retain       delegated to Hindsight (sync_turn)
  * tools                 hindsight_* (delegated) + vault_search / vault_get /
                          vault_multi_get / vault_write / vault_reindex /
                          vault_status / vault_standup
  * bridge sync           vault <-> Hindsight bridge spawned at session start and end

Everything Hindsight-specific is delegated to the installed ``hindsight`` memory
provider (loaded through Hermes' own ``plugins.memory.load_memory_provider``); this
module never reimplements Hindsight. If one side is down the other still works.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent.memory_provider import MemoryProvider, RecallStatus

from .vault_layer import (
    BRIDGE_STATE_DIR,
    VaultLayer,
    resolve_vault_dir,
    spawn_bridge_sync,
)

logger = logging.getLogger(__name__)

PROVIDER_NAME = "obsidian-hindsight"


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        return default
_GEN_REL = "agent-memory/hindsight"
_MAX_PROMPT_NOTES = 40
_MAX_MULTI_GET = 10

# ── tool schemas ────────────────────────────────────────────────────────────

VAULT_SEARCH_SCHEMA: Dict[str, Any] = {
    "name": "vault_search",
    "description": (
        "Search the Obsidian vault (the user's deliberate memory: notes, decisions, gotchas, "
        "project notes) by keyword. Returns matching notes with path, title, updated date and "
        "an excerpt. Use vault_get for a full note. Vault notes the user wrote outrank Hindsight "
        "observations when they disagree."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to look for (keywords or a question)."},
            "limit": {"type": "integer", "description": "Maximum notes to return (1-20).", "default": 8},
        },
        "required": ["query"],
    },
}

VAULT_GET_SCHEMA: Dict[str, Any] = {
    "name": "vault_get",
    "description": (
        "Read one Obsidian vault note in full. Accepts a vault-relative path "
        "(e.g. 'brain/Key Decisions.md'), a filename or a note title (e.g. 'Key Decisions')."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Note title, filename or vault-relative path."},
            "max_chars": {
                "type": "integer",
                "description": "Optional cap on the returned body length (default 32768 characters); larger notes come back with truncated: true.",
            },
        },
        "required": ["title"],
    },
}

VAULT_MULTI_GET_SCHEMA: Dict[str, Any] = {
    "name": "vault_multi_get",
    "description": "Read several Obsidian vault notes in one call (at most 10 per call) by title, filename or path.",
    "parameters": {
        "type": "object",
        "properties": {
            "titles": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Note titles, filenames or vault-relative paths.",
            },
        },
        "required": ["titles"],
    },
}

VAULT_WRITE_SCHEMA: Dict[str, Any] = {
    "name": "vault_write",
    "description": (
        "Write a curated note into the Obsidian vault (the user's deliberate memory). Use it for "
        "a durable decision, gotcha, project fact or summary the user asked to keep, not for "
        "every turn (Hindsight already keeps the running record automatically). New notes default "
        "to the vault's 'notes/' folder and are ingested into Hindsight by the bridge on its next "
        "sync. Generated notes under agent-memory/hindsight/ are refused: those come from "
        "Hindsight and may only be corrected by editing them in Obsidian."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Note title. Also names the file when creating."},
            "content": {"type": "string", "description": "Markdown body to write (a '# Title' heading is added when missing)."},
            "mode": {
                "type": "string",
                "enum": ["create", "append", "replace"],
                "description": (
                    "create: only a new note (fails if it exists). append: add content to an "
                    "existing note, creating it when missing. replace: rewrite an existing "
                    "note's body, keeping its frontmatter. Default create."
                ),
                "default": "create",
            },
            "folder": {
                "type": "string",
                "description": "Vault-relative folder for a new note (e.g. 'brain', 'work/active', 'notes'). Default 'notes'.",
            },
            "path": {
                "type": "string",
                "description": "Explicit vault-relative note path (wins over folder/title), e.g. 'brain/Patterns.md'.",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional tags for a new note's frontmatter.",
            },
        },
        "required": ["title", "content"],
    },
}

VAULT_REINDEX_SCHEMA: Dict[str, Any] = {
    "name": "vault_reindex",
    "description": (
        "Refresh the vault view: rescans notes for recall and updates the QMD index when qmd is "
        "installed. Call after bulk edits if the user expects the vault search index updated."
    ),
    "parameters": {"type": "object", "properties": {}},
}

VAULT_STATUS_SCHEMA: Dict[str, Any] = {
    "name": "vault_status",
    "description": "Report vault state: directory, note counts, recall settings and the vault <-> Hindsight bridge's last sync.",
    "parameters": {"type": "object", "properties": {}},
}

VAULT_STANDUP_SCHEMA: Dict[str, Any] = {
    "name": "vault_standup",
    "description": "Build a short briefing from the vault: North Star, active work, memories and recently updated notes.",
    "parameters": {"type": "object", "properties": {}},
}

_VAULT_TOOLS = (
    ("vault_search", VAULT_SEARCH_SCHEMA),
    ("vault_get", VAULT_GET_SCHEMA),
    ("vault_multi_get", VAULT_MULTI_GET_SCHEMA),
    ("vault_write", VAULT_WRITE_SCHEMA),
    ("vault_reindex", VAULT_REINDEX_SCHEMA),
    ("vault_status", VAULT_STATUS_SCHEMA),
    ("vault_standup", VAULT_STANDUP_SCHEMA),
)
_VAULT_TOOL_NAMES = frozenset(name for name, _ in _VAULT_TOOLS)


# ── provider ───────────────────────────────────────────────────────────────



class ObsidianHindsightProvider(MemoryProvider):
    """Composite memory provider: Hindsight (engine) + Obsidian vault (library)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._inner: Optional[MemoryProvider] = None
        self._inner_attempted = False
        self._inner_init_error: Optional[str] = None
        self._vault = VaultLayer()
        self._session_id = ""
        self._agent_context = "primary"
        self._prompt_block: Optional[str] = None
        self._inner_tool_names: frozenset = frozenset()
        self._last_vault_hits = 0
        self._inner_prefetch_thread: Optional[threading.Thread] = None
        self._inner_prefetch_started: float = 0.0
        self._inner_ok_this_turn = True
        self._last_warned: Dict[str, float] = {}

    # -- identity / availability ------------------------------------------------

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    def is_available(self) -> bool:
        """True when the vault or the Hindsight plugin is present (cheap, no network)."""
        if self._vault.vault_dir is not None:
            return True
        try:
            from plugins.memory import find_provider_dir

            return find_provider_dir("hindsight") is not None
        except Exception:
            return False

    def unavailable_reason(self) -> str:
        if self.is_available():
            return ""
        return (
            "obsidian-hindsight needs an Obsidian vault (set HERMES_VAULT_DIR or create ~/vault) "
            "or the 'hindsight' memory provider plugin (hermes plugins install hindsight)."
        )

    # -- inner Hindsight provider -------------------------------------------------

    def _load_inner(self) -> Optional[MemoryProvider]:
        """Load the installed hindsight provider once (never reimplemented here)."""
        with self._lock:
            if self._inner is not None or self._inner_attempted:
                return self._inner
            self._inner_attempted = True
        inner: Optional[MemoryProvider] = None
        try:
            from plugins.memory import find_provider_dir, load_memory_provider

            if find_provider_dir("hindsight") is None:
                logger.warning("obsidian-hindsight: 'hindsight' provider plugin is not installed; vault-only mode")
                return None
            inner = load_memory_provider("hindsight", register_skills=False)
        except Exception as exc:  # noqa: BLE001 - degrade to vault-only
            logger.warning("obsidian-hindsight: could not load the hindsight provider: %s", exc)
            inner = None
        if inner is None:
            return None
        with self._lock:
            self._inner = inner
            try:
                self._inner_tool_names = frozenset(
                    str(s.get("name") or "") for s in (inner.get_tool_schemas() or [])
                ) - {""}
            except Exception:
                self._inner_tool_names = frozenset()
        return inner

    def _warn_once(self, kind: str, message: str) -> None:
        now = time.monotonic()
        with self._lock:
            last = self._last_warned.get(kind)
            if last is not None and now - last < 300.0:
                return
            self._last_warned[kind] = now
        logger.warning(message)

    # -- lifecycle ------------------------------------------------------------------

    def initialize(self, session_id: str, **kwargs) -> None:
        self._session_id = str(session_id or "").strip()
        self._agent_context = str(kwargs.get("agent_context") or "primary")
        explicit_vault = kwargs.get("vault_dir") or None
        if explicit_vault:
            self._vault = VaultLayer(Path(str(explicit_vault)))
        self._prompt_block = None
        inner = self._load_inner()
        if inner is not None:
            try:
                inner.initialize(session_id, **kwargs)
                version = int(getattr(inner, "pre_compress_checkpoint_api_version", 1) or 1)
                self.pre_compress_checkpoint_api_version = max(1, version)
                logger.info(
                    "obsidian-hindsight initialized: vault=%s, hindsight=%s (checkpoint api v%s)",
                    self._vault.vault_dir, type(inner).__name__, self.pre_compress_checkpoint_api_version,
                )
            except Exception as exc:  # noqa: BLE001 - vault-only still works
                self._inner_init_error = str(exc)
                self._warn_once("inner-init", f"obsidian-hindsight: hindsight initialize failed ({exc}); vault-only this session")
                with self._lock:
                    self._inner = None
        else:
            logger.info("obsidian-hindsight initialized: vault=%s, hindsight=unavailable (vault-only)", self._vault.vault_dir)
        # Keep the vault <-> Hindsight bridge fresh at session start (detached; debounced).
        if self._agent_context == "primary":
            self._spawn_bridge_sync("session-start")

    def bind_store(self, store) -> None:
        inner = self._inner
        if inner is not None and getattr(type(inner), "bind_store", MemoryProvider.bind_store) is not MemoryProvider.bind_store:
            try:
                inner.bind_store(store)
            except Exception as exc:  # noqa: BLE001
                logger.debug("obsidian-hindsight: inner bind_store failed: %s", exc)

    # -- static prompt block ------------------------------------------------------

    def system_prompt_block(self) -> str:
        blocks: List[str] = []
        inner = self._inner
        if inner is not None:
            try:
                h_block = inner.system_prompt_block() or ""
                if h_block.strip():
                    blocks.append(h_block)
            except Exception as exc:  # noqa: BLE001
                logger.debug("obsidian-hindsight: hindsight system_prompt_block failed: %s", exc)
        if self._prompt_block is None:
            self._prompt_block = self._build_vault_prompt_block()
        if self._prompt_block:
            blocks.append(self._prompt_block)
        return "\n\n".join(blocks)

    def _build_vault_prompt_block(self) -> str:
        vault_dir = self._vault.vault_dir
        if vault_dir is None:
            return ""
        try:
            notes = [n for n in self._vault.scan(include_generated=False) if not n.generated]
        except Exception as exc:  # noqa: BLE001
            logger.debug("obsidian-hindsight: vault scan for prompt failed: %s", exc)
            notes = []
        lines: List[str] = [
            "# Obsidian Vault Memory (deliberate, user-curated)",
            f"Vault: {vault_dir} (Obsidian notes, kept in sync with the Hindsight bank by the vault-hindsight bridge).",
            "Authority: built-in MEMORY.md / USER.md rules first, then these vault notes (written or curated by the user), "
            "then the Hindsight observations in the block above. When a vault note contradicts a Hindsight fact, follow the note and say so.",
            "Layout: brain/ (North Star, Key Decisions, Patterns, Gotchas, Skills, Memories), work/active/ (project notes), "
            "org/, reference/. agent-memory/hindsight/ is a GENERATED projection of the Hindsight bank (index, recent, "
            "promotion-candidates, corrections, pages): never hand-edit it except to correct a fact, which the bridge captures as a user correction.",
        ]
        if notes:
            notes_sorted = sorted(notes, key=lambda n: n.path.lower())
            private = [n for n in notes_sorted if getattr(n, "secret", False)]
            listed = [n for n in notes_sorted if not getattr(n, "secret", False)]
            shown = listed[:_MAX_PROMPT_NOTES]
            if listed:
                lines.append(f"Authored notes ({len(listed)}):")
                for n in shown:
                    label = f"{n.path} - {n.title}" if n.title and Path(n.path).stem.lower() != n.title.lower() else n.path
                    if n.updated:
                        label += f" (updated {n.updated})"
                    lines.append(f"- {label}")
                if len(listed) > len(shown):
                    lines.append(f"- … and {len(listed) - len(shown)} more; use vault_search to find them.")
            if private:
                # secret-looking notes are never listed or recalled automatically; do not point at them
                lines.append(
                    f"Hidden private notes: {len(private)} secret-looking note(s) are excluded from this list and from "
                    "automatic recall; vault_get can still read one by path if the user names it."
                )
        lines.append(
            "How the vault is used: relevant notes are searched and injected into your context automatically each turn. "
            "Use vault_get for a whole note, vault_search to look one up, vault_write to save a curated note the user asked "
            "you to keep (never a generated note), vault_standup for a briefing. Hindsight already keeps the running record "
            "of every turn automatically, so do not write a note for ordinary conversation. Only append to or replace a "
            "note you did not create when the user asked for that edit; otherwise create a new note (agent-created notes "
            "carry origin: hermes-agent in their frontmatter)."
        )
        return "\n".join(lines)

    # -- recall -------------------------------------------------------------------

    def _inner_prefetch_bounded(self, query: str, session_id: str) -> tuple[str, bool]:
        """Call the inner Hindsight prefetch with our own deadline.

        Hermes bounds a provider's whole prefetch at 8 s and then stops calling the provider
        while the stuck call runs (the shared _StuckCallGate). If the inner call blocked that
        long, the vault block would be lost with it. Bounding it here (default 4 s) keeps the
        vault recall always delivered; a late Hindsight result is picked up next turn.
        When an earlier inner call is still running we do not stack another one: we only ask
        for the next warm result and return nothing from Hindsight this turn.
        """
        inner = self._inner
        if inner is None:
            return "", False
        timeout = _env_float("OBSIDIAN_HINDSIGHT_INNER_PREFETCH_TIMEOUT", 4.0)
        timeout = max(0.5, min(timeout, 6.0))
        # A thread that never returns (e.g. a hung socket inside the inner provider) would
        # otherwise keep every later turn on the busy path (vault only, never Hindsight again).
        # Past this age it is abandoned and a fresh one is started.
        stuck_after = _env_float("OBSIDIAN_HINDSIGHT_INNER_STUCK_AFTER", 90.0)
        stuck_after = max(5.0, min(stuck_after, 600.0))
        box: Dict[str, Any] = {}

        def _run() -> None:
            try:
                box["text"] = inner.prefetch(query, session_id=session_id) or ""
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc

        # Check-and-claim under the lock so two concurrent callers never start two inner calls.
        # The thread is started inside the lock: a thread that is created but not yet started
        # reports is_alive() False, so starting it outside would let a second caller claim too.
        with self._lock:
            prev = self._inner_prefetch_thread
            busy, abandoned = False, False
            if prev is not None and prev.is_alive():
                age = time.monotonic() - (self._inner_prefetch_started or 0.0)
                if age < stuck_after:
                    busy = True
                    thread = None
                else:
                    abandoned = True
            if not busy:
                thread = threading.Thread(target=_run, name="obsidian-hindsight-inner-prefetch", daemon=True)
                self._inner_prefetch_thread = thread
                self._inner_prefetch_started = time.monotonic()
                thread.start()
        if abandoned:
            self._warn_once(
                "inner-stuck",
                f"obsidian-hindsight: Hindsight prefetch thread still running after {stuck_after:.0f}s; started a fresh one",
            )
        if busy:
            try:
                inner.queue_prefetch(query, session_id=session_id)
            except Exception:  # noqa: BLE001
                pass
            return "", False
        thread.join(timeout)
        if thread.is_alive():
            self._warn_once(
                "inner-slow",
                f"obsidian-hindsight: Hindsight prefetch exceeded {timeout:.1f}s; returning vault recall only this turn",
            )
            return "", False
        if "error" in box:
            self._warn_once("inner-prefetch", f"obsidian-hindsight: hindsight prefetch failed: {box['error']}")
            return "", False
        return str(box.get("text") or ""), True

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        query = "" if query is None else str(query)
        if session_id:
            self._session_id = str(session_id).strip()
        vault_block = self._vault_recall_block(query)
        h_text, inner_ok = self._inner_prefetch_bounded(query, session_id)
        self._inner_ok_this_turn = inner_ok
        parts = [p for p in (vault_block, h_text) if p and p.strip()]
        return "\n\n".join(parts)

    def _vault_recall_block(self, query: str) -> str:
        try:
            hits = self._vault.recall(query or "")
        except Exception as exc:  # noqa: BLE001
            logger.warning("obsidian-hindsight: vault recall failed: %s", exc)
            hits = []
        self._last_vault_hits = len(hits)
        if not hits:
            return ""
        lines = [
            "# Obsidian Vault Notes (user-authored, higher confidence than Hindsight observations)",
        ]
        for hit in hits:
            path = hit.get("path") or ""
            title = hit.get("title") or ""
            updated = hit.get("updated") or ""
            excerpt = (hit.get("excerpt") or "").strip()
            head = f"- {path}"
            if title and Path(path).stem.lower() != title.lower():
                head += f" - {title}"
            if updated:
                head += f" (updated {updated})"
            lines.append(f"{head}: {excerpt}" if excerpt else head)
        first = hits[0].get("path") or ""
        if first:
            lines.append(f'Use vault_get("{first}") for the full note, or vault_search for others.')
        return "\n".join(lines)

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        inner = self._inner
        if inner is not None:
            try:
                inner.queue_prefetch(query, session_id=session_id)
            except Exception as exc:  # noqa: BLE001
                logger.debug("obsidian-hindsight: hindsight queue_prefetch failed: %s", exc)

    def recall_status(self) -> Optional[RecallStatus]:
        inner = self._inner
        inner_status: Optional[RecallStatus] = None
        if inner is not None and self._inner_ok_this_turn:
            try:
                inner_status = inner.recall_status()
            except Exception:  # noqa: BLE001
                inner_status = None
        vault_hits = self._last_vault_hits
        if inner_status is not None:
            label = "Hindsight + Obsidian" if vault_hits else inner_status.provider_label
            return RecallStatus(
                provider_label=label,
                count=(inner_status.count or 0) + vault_hits,
                glyph=inner_status.glyph,
            )
        if vault_hits:
            return RecallStatus(provider_label="Obsidian", count=vault_hits, glyph="🧠")
        return None

    # -- turn write ---------------------------------------------------------------

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,
        *,
        session_id: str = "",
        messages: Optional[list[dict[str, Any]]] = None,
        turn_author: Optional[dict[str, Any]] = None,
    ) -> None:
        if session_id:
            self._session_id = str(session_id).strip()
        inner = self._inner
        if inner is not None:
            try:
                inner.sync_turn(
                    user_content,
                    assistant_content,
                    session_id=session_id,
                    messages=messages,
                    turn_author=turn_author,
                )
            except Exception as exc:  # noqa: BLE001
                self._warn_once("sync", f"obsidian-hindsight: hindsight sync_turn failed: {exc}")

    # -- tools ---------------------------------------------------------------------

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        schemas: List[Dict[str, Any]] = []
        inner = self._load_inner()
        if inner is not None:
            try:
                schemas.extend(inner.get_tool_schemas() or [])
                self._inner_tool_names = frozenset(
                    str(s.get("name") or "") for s in schemas
                ) - {""}
            except Exception as exc:  # noqa: BLE001
                logger.warning("obsidian-hindsight: hindsight get_tool_schemas failed: %s", exc)
        seen = {str(s.get("name") or "") for s in schemas}
        for name, schema in _VAULT_TOOLS:
            if name not in seen:
                schemas.append(schema)
        return schemas

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs) -> str:
        if not isinstance(args, dict):
            args = {}
        args = args or {}
        if tool_name in _VAULT_TOOL_NAMES:
            return self._vault_tool(tool_name, args)
        inner = self._inner
        if inner is not None:
            return inner.handle_tool_call(tool_name, args, **kwargs)
        return json.dumps({"error": f"unknown memory tool: {tool_name}"}, ensure_ascii=False)

    def _vault_tool(self, tool_name: str, args: dict[str, Any]) -> str:
        try:
            if tool_name == "vault_search":
                limit = args.get("limit", 8)
                try:
                    limit = min(20, max(1, int(limit)))
                except (TypeError, ValueError):
                    limit = 8
                results = self._vault.search(str(args.get("query") or ""), limit=limit)
                return json.dumps({"query": args.get("query", ""), "count": len(results), "results": results}, ensure_ascii=False)
            if tool_name == "vault_get":
                max_chars = args.get("max_chars")
                try:
                    max_chars = int(max_chars) if max_chars not in (None, "") else None
                except (TypeError, ValueError):
                    max_chars = None
                return json.dumps(self._vault.get(str(args.get("title") or ""), max_chars=max_chars), ensure_ascii=False)
            if tool_name == "vault_multi_get":
                titles = args.get("titles") or []
                if isinstance(titles, str):
                    titles = [titles]
                clean = [str(t) for t in titles if str(t or "").strip()]
                skipped = max(0, len(clean) - _MAX_MULTI_GET)
                clean = clean[:_MAX_MULTI_GET]
                out = self._vault.multi_get(clean)
                if skipped:
                    out["skipped"] = skipped
                    out["note"] = f"only the first {_MAX_MULTI_GET} titles were read; call again for the rest"
                return json.dumps(out, ensure_ascii=False)
            if tool_name == "vault_write":
                result = self._vault.write_note(
                    str(args.get("title") or ""),
                    str(args.get("content") or ""),
                    mode=str(args.get("mode") or "create"),
                    path=args.get("path") or None,
                    folder=args.get("folder") or None,
                    tags=args.get("tags") or None,
                )
                if result.get("ok") and self._agent_context == "primary":
                    self._spawn_bridge_sync("vault-write")
                return json.dumps(result, ensure_ascii=False)
            if tool_name == "vault_reindex":
                result = self._vault.reindex()
                if self._agent_context == "primary":
                    self._spawn_bridge_sync("vault-reindex")
                return json.dumps(result, ensure_ascii=False)
            if tool_name == "vault_status":
                st = self._vault.status()
                st["hindsight"] = {
                    "provider": "loaded" if self._inner is not None else "unavailable",
                    "error": self._inner_init_error,
                }
                st["provider"] = PROVIDER_NAME
                return json.dumps(st, ensure_ascii=False)
            if tool_name == "vault_standup":
                return json.dumps({"standup": self._vault.standup()}, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001 - tools never raise into the loop
            logger.warning("obsidian-hindsight: %s failed: %s", tool_name, exc)
            return json.dumps({"error": f"{tool_name} failed: {exc}"}, ensure_ascii=False)
        return json.dumps({"error": f"unknown vault tool: {tool_name}"}, ensure_ascii=False)

    # -- remaining hooks (delegated where the inner provider implements them) ----

    def on_turn_start(self, turn_number: int, message: str, **kwargs) -> None:
        inner = self._inner
        if inner is None:
            return
        hook = getattr(inner, "on_turn_start", None)
        if hook is None or hook is MemoryProvider.on_turn_start:
            return
        try:
            hook(turn_number, message, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.debug("obsidian-hindsight: inner on_turn_start failed: %s", exc)

    def post_setup(self, hermes_home: str, config: dict) -> None:
        """Keep `hermes memory setup obsidian-hindsight` running the Hindsight setup wizard.

        hermes_cli/memory_setup._post_setup_hook calls provider.post_setup when the provider
        defines one; without this forward the wizard would silently be skipped and the
        Hindsight mode/bank settings could only be edited by hand.
        """
        inner = self._load_inner()
        hook = getattr(inner, "post_setup", None) if inner is not None else None
        if hook is None:
            return
        hook(hermes_home, config)

    def read_only_tool_names(self) -> List[str]:
        """Read-only memory tools (recall/read only; no write, retain or reindex)."""
        names: List[str] = []
        inner = self._inner
        if inner is not None:
            hook = getattr(inner, "read_only_tool_names", None)
            if callable(hook):
                try:
                    names.extend(str(n) for n in (hook() or []))
                except Exception as exc:  # noqa: BLE001
                    logger.debug("obsidian-hindsight: inner read_only_tool_names failed: %s", exc)
        for name in ("vault_search", "vault_get", "vault_multi_get", "vault_status", "vault_standup"):
            if name not in names:
                names.append(name)
        return names

    def on_memory_write(self, action: str, target: str, content: str,
                        metadata: Optional[dict[str, Any]] = None) -> None:
        inner = self._inner
        if inner is None:
            return
        hook = getattr(inner, "on_memory_write", None)
        if hook is None:
            return
        try:
            hook(action, target, content, metadata=metadata or {})
        except Exception as exc:  # noqa: BLE001
            logger.debug("obsidian-hindsight: inner on_memory_write failed: %s", exc)

    def on_session_switch(
        self, new_session_id: str, *, parent_session_id: str = "", reset: bool = False,
        rewound: bool = False, **kwargs,
    ) -> None:
        new_id = str(new_session_id or "").strip()
        if new_id:
            self._session_id = new_id
        inner = self._inner
        if inner is not None:
            extra = dict(kwargs)
            if rewound:
                extra["rewound"] = True
            try:
                inner.on_session_switch(new_session_id, parent_session_id=parent_session_id, reset=reset, **extra)
            except Exception as exc:  # noqa: BLE001
                logger.debug("obsidian-hindsight: inner on_session_switch failed: %s", exc)

    def on_pre_compress(self, messages: list[dict[str, Any]], *, require_checkpoint: bool = False,
                        **kwargs) -> str:
        inner = self._inner
        if inner is None:
            if require_checkpoint:
                raise RuntimeError("obsidian-hindsight: no memory backend available for a pre-compress checkpoint")
            return ""
        return inner.on_pre_compress(messages, require_checkpoint=require_checkpoint, **kwargs)

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        inner = self._inner
        if inner is not None:
            hook = getattr(inner, "on_session_end", None)
            if hook is not None and hook is not MemoryProvider.on_session_end:
                try:
                    hook(messages)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("obsidian-hindsight: inner on_session_end failed: %s", exc)
        if self._agent_context == "primary":
            # Hindsight just got this session's last retains; let the bridge project them
            # into the vault's generated tree now instead of waiting for the 3-minute timer.
            self._spawn_bridge_sync("session-end")

    def on_delegation(self, task: str, result: str, *, child_session_id: str = "", **kwargs) -> None:
        inner = self._inner
        if inner is None:
            return
        hook = getattr(inner, "on_delegation", None)
        if hook is None or hook is MemoryProvider.on_delegation:
            return
        try:
            hook(task, result, child_session_id=child_session_id, **kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.debug("obsidian-hindsight: inner on_delegation failed: %s", exc)

    def identity_signature(self) -> dict[str, Any]:
        inner = self._inner
        if inner is not None:
            try:
                return dict(inner.identity_signature() or {})
            except Exception:  # noqa: BLE001
                return {}
        return {}

    def backup_paths(self) -> list[str]:
        paths: List[str] = []
        vault_dir = self._vault.vault_dir
        if vault_dir is not None:
            paths.append(str(vault_dir))
        for extra in ("~/.hermes/hindsight", "~/.hindsight", BRIDGE_STATE_DIR):
            p = Path(extra).expanduser()
            if p.exists():
                paths.append(str(p))
        return paths

    def get_config_schema(self) -> list[dict[str, Any]]:
        inner = self._load_inner()
        if inner is not None:
            try:
                return inner.get_config_schema() or []
            except Exception:  # noqa: BLE001
                return []
        return []

    def save_config(self, values: dict[str, Any], hermes_home: str) -> None:
        inner = self._load_inner()
        if inner is not None:
            inner.save_config(values, hermes_home)
            return
        raise ValueError("obsidian-hindsight: hindsight provider is not installed, so its settings cannot be saved")

    def read_config_fields(self, hermes_home: str) -> dict[str, Any]:
        inner = self._load_inner()
        if inner is not None:
            try:
                return inner.read_config_fields(hermes_home)
            except Exception:  # noqa: BLE001
                pass
        return {"values": {}, "placeholders": {}}

    def write_config_fields(self, values: dict[str, Any], hermes_home: str) -> None:
        inner = self._load_inner()
        if inner is None:
            raise ValueError("obsidian-hindsight: hindsight provider is not installed")
        inner.write_config_fields(values, hermes_home)

    def shutdown(self) -> None:
        inner = self._inner
        if inner is not None:
            try:
                inner.shutdown()
            except Exception as exc:  # noqa: BLE001
                logger.warning("obsidian-hindsight: hindsight shutdown failed: %s", exc)

    # -- bridge ----------------------------------------------------------------------

    def _spawn_bridge_sync(self, reason: str) -> bool:
        try:
            return spawn_bridge_sync(self._vault.vault_dir)
        except Exception as exc:  # noqa: BLE001 - never break a session boundary
            logger.debug("obsidian-hindsight: bridge sync spawn (%s) failed: %s", reason, exc)
            return False


# ── /vault slash command (parity with the hermes-vault plugin) ────────────────


def _cmd_vault(raw_args: str) -> str:
    """Slash command: /vault search|get|multi-get|write|reindex|status|standup ..."""
    layer = VaultLayer()
    text = (raw_args or "").strip()
    if not text or text in ("help", "-h", "--help"):
        return (
            "vault commands:\n"
            "  /vault search <query>\n"
            "  /vault get <title-or-path>\n"
            "  /vault multi-get <t1> <t2> ...\n"
            "  /vault write <title> | <content>      (creates notes/<slug>.md)\n"
            "  /vault reindex\n"
            "  /vault status\n"
            "  /vault standup"
        )
    parts = text.split(None, 1)
    verb = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    try:
        if verb == "search":
            res = layer.search(rest, limit=8)
            return "\n".join(
                f"- {r['path']} - {r.get('title', '')} ({r.get('updated', '')})\n  {(r.get('excerpt') or '')[:200]}"
                for r in res
            ) or "No notes matched."
        if verb == "get":
            note = layer.get(rest)
            if "error" in note:
                return note["error"]
            return f"# {note['title']} ({note['path']}, updated {note['updated']})\n\n{note['body']}"
        if verb in ("multi-get", "multiget"):
            notes = layer.multi_get(rest.split())
            return json.dumps(notes, ensure_ascii=False, indent=1)[:4000]
        if verb == "write":
            title, sep, content = rest.partition("|")
            if not sep:
                return "usage: /vault write <title> | <content>"
            res = layer.write_note(title.strip(), content.strip(), mode="create")
            if res.get("ok"):
                spawn_bridge_sync(layer.vault_dir)
            return json.dumps(res, ensure_ascii=False)
        if verb == "reindex":
            res = layer.reindex()
            spawn_bridge_sync(layer.vault_dir)
            return json.dumps(res, ensure_ascii=False)
        if verb == "status":
            return json.dumps(layer.status(), ensure_ascii=False, indent=1)
        if verb == "standup":
            return layer.standup()
    except Exception as exc:  # noqa: BLE001 - slash commands never raise
        return f"vault {verb} failed: {exc}"
    return f"unknown vault command: {verb} (try /vault help)"


def register(ctx) -> None:
    """Register the unified memory provider (and the /vault command)."""
    provider = ObsidianHindsightProvider()
    ctx.register_memory_provider(provider)
    try:
        ctx.register_command(
            name="vault",
            description=(
                "Obsidian vault commands: search <query>, get <title>, multi-get <t1> <t2>..., "
                "write <title> | <content>, reindex, status, standup"
            ),
            handler=_cmd_vault,
        )
    except Exception as exc:  # noqa: BLE001 - the provider matters; the command is a convenience
        logger.debug("obsidian-hindsight: /vault command not registered: %s", exc)


__all__ = ["ObsidianHindsightProvider", "register", "PROVIDER_NAME"]
