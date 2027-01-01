#!/usr/bin/env python3
"""shared-memory: one MCP server over the memory Hermes, Claude Code and Codex share.

Two stores, both local:
  * the Obsidian vault (reuses the vault_layer the obsidian-hindsight provider runs),
  * the Hindsight bank over its HTTP client (optional: the vault half still answers when
    Hindsight is down or out of GPU memory).

Every write is tagged with the calling agent (source:<agent>) and a scope
(scope:global or scope:project:<name>), so the three agents read the same memory while
their own working rules stay in their own native files.

Run:  python shared_memory_mcp.py --agent claude|codex|hermes   (stdio MCP)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

VERSION = "1.0.0"
SERVER_NAME = "shared-memory"

DEFAULT_HINDSIGHT_URL = os.environ.get("SHARED_MEMORY_HINDSIGHT_URL", "http://127.0.0.1:9177")
DEFAULT_BANK = os.environ.get("SHARED_MEMORY_HINDSIGHT_BANK", "hermes")

AUTHORITY = (
    "Shared memory (Hermes, Claude Code, Codex all read and write this one store). "
    "Authority order: human-edited vault note (frontmatter origin: user) > retained fact "
    "(Hindsight observation) > agent inference. A record tagged source:<agent> or src:<agent> "
    "was written by that agent: weigh it by the same order, and if you disagree record a "
    "correction instead of quietly rewriting it. Scope: scope:global applies everywhere; "
    "scope:project:<name> applies only inside that project."
)


def load_vault_layer():
    """Import the installed obsidian-hindsight vault_layer (single source of truth)."""
    here = Path(__file__).resolve().parent
    candidates: List[Path] = []
    env_path = os.environ.get("SHARED_MEMORY_VAULT_LAYER", "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates += [
        Path.home() / ".hermes/plugins/obsidian-hindsight/vault_layer.py",
        here.parent / "plugins/obsidian-hindsight/vault_layer.py",
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("shared_memory_vault_layer", str(path))
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module
    raise RuntimeError("vault_layer.py not found (set SHARED_MEMORY_VAULT_LAYER)")


def norm_scope(scope: str = "", project: str = "", cwd: Optional[str] = None) -> str:
    """'global', 'project:<name>' (name from project arg or the cwd basename) or a literal."""
    s = (scope or "").strip()
    if not s or s.lower() == "global":
        return "global"
    if s.lower() == "project":
        name = (project or "").strip() or Path(cwd or os.getcwd()).name or "root"
        return "project:" + name
    if s.lower().startswith("project:"):
        name = s.split(":", 1)[1].strip() or Path(cwd or os.getcwd()).name or "root"
        return "project:" + name
    return s


def scope_of_tag(tag: str) -> str:
    t = str(tag or "").strip()
    if t.startswith("scope:"):
        return t.split(":", 1)[1].strip()
    if t.startswith("src:") or t.startswith("source:"):
        return ""
    return ""


def scopes_in_tags(tags: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for t in tags or []:
        if str(t).startswith("scope:"):
            out.append(str(t).split(":", 1)[1].strip())
    return out


def scope_allowed(record_scope: str, allowed: Set[str]) -> bool:
    if not record_scope or record_scope == "global":
        return True
    return record_scope in allowed


class HindsightHalf:
    """Thin wrapper over the Hindsight client with honest degraded reporting."""

    def __init__(self, url: str = DEFAULT_HINDSIGHT_URL, bank: str = DEFAULT_BANK, timeout: float = 8.0):
        self.url = url.rstrip("/")
        self.bank = bank
        self.timeout = timeout
        self._client = None

    def _get_client(self):
        if self._client is None:
            from hindsight_client import Hindsight  # optional dependency
            self._client = Hindsight(base_url=self.url, timeout=self.timeout)
        return self._client

    def health(self) -> Dict[str, Any]:
        try:
            req = urllib.request.Request(self.url + "/health")
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            status = data.get("status") if isinstance(data, dict) else None
            return {"ok": bool(status in ("healthy", "ok")), "status": status}
        except Exception as exc:  # noqa: BLE001 - degraded is reported, never raised
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}

    def recall(self, query: str, allowed: Set[str], limit: int = 5, max_tokens: int = 700) -> Dict[str, Any]:
        try:
            client = self._get_client()
            resp = client.recall(bank_id=self.bank, query=query, max_tokens=max_tokens)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).replace("\n", " ")
            return {"ok": False, "error": f"{type(exc).__name__}: {msg[:240]}", "items": []}
        items: List[Dict[str, Any]] = []
        for res in getattr(resp, "results", None) or []:
            tags = [str(t) for t in (getattr(res, "tags", None) or [])]
            scopes = scopes_in_tags(tags)
            if scopes and not any(scope_allowed(s, allowed) for s in scopes):
                continue
            items.append({
                "text": (getattr(res, "text", "") or "").strip()[:600],
                "type": getattr(res, "type", "") or "",
                "tags": tags,
                "occurred": str(getattr(res, "occurred_start", "") or getattr(res, "mentioned_at", "") or ""),
            })
            if len(items) >= limit:
                break
        return {"ok": True, "items": items}

    def retain(self, content: str, tags: List[str], context: str) -> Dict[str, Any]:
        try:
            client = self._get_client()
            # Async retain: the server queues the fact extraction (the same mode the
            # obsidian-hindsight provider uses) and answers with an operation id at once.
            resp = client.retain(bank_id=self.bank, content=content, tags=tags, context=context,
                                 retain_async=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:240]}"}
        return {
            "ok": bool(getattr(resp, "success", True)),
            "items": getattr(resp, "items_count", None),
            "operation_id": getattr(resp, "operation_id", None),
            "pending": bool(getattr(resp, "var_async", False)),
        }


class SharedMemory:
    def __init__(self, agent: str = "unknown", hindsight_url: str = DEFAULT_HINDSIGHT_URL,
                 bank: str = DEFAULT_BANK, hindsight_timeout: float = 8.0):
        self.agent = (agent or "unknown").strip().lower() or "unknown"
        self.vl = load_vault_layer()
        self.vault = self.vl.VaultLayer()
        self.hindsight = HindsightHalf(hindsight_url, bank, timeout=hindsight_timeout)

    # -- helpers ---------------------------------------------------------------
    def allowed_scopes(self, scope: str = "global", project: str = "", cwd: Optional[str] = None) -> Set[str]:
        s = norm_scope(scope, project, cwd)
        allowed = {"global"}
        if s != "global":
            allowed.add(s)
        return allowed

    def _note_allowed(self, note, allowed: Set[str]) -> bool:
        scopes = scopes_in_tags([str(t) for t in (getattr(note, "tags", None) or [])])
        if not scopes:
            return True  # user notes (and any unscoped note) are global
        return any(scope_allowed(s, allowed) for s in scopes)

    def _vault_hits(self, query: str, allowed: Set[str], limit: int) -> List[Dict[str, Any]]:
        notes = {n.path: n for n in self.vault.scan(include_generated=False)}
        try:
            hits = self.vault.search(query, limit=max(limit * 3, 10), include_generated=False)
        except Exception:  # noqa: BLE001
            return []
        out: List[Dict[str, Any]] = []
        for h in hits or []:
            path = h.get("path") if isinstance(h, dict) else None
            note = notes.get(path)
            if note is None or not getattr(note, "recall_eligible", True):
                continue
            if not self._note_allowed(note, allowed):
                continue
            out.append({
                "path": path,
                "title": (h.get("title") if isinstance(h, dict) else "") or note.title,
                "tags": list(getattr(note, "tags", None) or []),
                "excerpt": ((h.get("excerpt") if isinstance(h, dict) else "") or "")[:320],
                "score": h.get("score") if isinstance(h, dict) else None,
            })
            if len(out) >= limit:
                break
        return out

    # -- tools -----------------------------------------------------------------
    def memory_recall(self, query: str, scope: str = "global", limit: int = 5) -> Dict[str, Any]:
        query = (query or "").strip()
        allowed = self.allowed_scopes(scope)
        out: Dict[str, Any] = {
            "agent": self.agent, "scopes": sorted(allowed), "authority": AUTHORITY,
            "vault": [], "hindsight": [], "degraded": [],
        }
        if not query:
            out["error"] = "query is required"
            return out
        limit = max(1, min(int(limit or 5), 10))
        out["vault"] = self._vault_hits(query, allowed, limit)
        hres = self.hindsight.recall(query, allowed, limit=limit)
        if hres.get("ok"):
            out["hindsight"] = hres.get("items", [])
        else:
            out["degraded"].append("hindsight: " + str(hres.get("error", "unavailable")))
        return out

    def note_search(self, query: str, scope: str = "global", limit: int = 8) -> Dict[str, Any]:
        query = (query or "").strip()
        if not query:
            return {"error": "query is required"}
        allowed = self.allowed_scopes(scope)
        limit = max(1, min(int(limit or 8), 25))
        return {"agent": self.agent, "scopes": sorted(allowed),
                "results": self._vault_hits(query, allowed, limit)}

    def note_get(self, key: str) -> Dict[str, Any]:
        key = (key or "").strip()
        if not key:
            return {"error": "path or title is required"}
        note, candidates = self.vault.find_note(key)
        if note is None:
            msg = "note not found"
            if candidates:
                msg += "; candidates: " + ", ".join(candidates)
            return {"error": msg}
        full = note.to_full()
        full["agent"] = self.agent
        return full

    def note_write(self, title: str, content: str, scope: str = "global", tags: Optional[List[str]] = None,
                   mode: str = "create", project: str = "") -> Dict[str, Any]:
        s = norm_scope(scope, project)
        all_tags = [f"source:{self.agent}", f"scope:{s}"] + [str(t).strip() for t in (tags or []) if str(t).strip()]
        res = self.vault.write_note(title, content, mode=mode, folder=f"notes/{self.agent}", tags=all_tags)
        if not isinstance(res, dict) or "error" in res:
            return {"ok": False, "error": (res or {}).get("error", "write failed"), "agent": self.agent}
        res["agent"] = self.agent
        res["scope"] = s
        return res

    def memory_retain(self, content: str, scope: str = "global", tags: Optional[List[str]] = None,
                      project: str = "") -> Dict[str, Any]:
        content = (content or "").strip()
        if not content:
            return {"ok": False, "error": "content is required"}
        s = norm_scope(scope, project)
        all_tags = [f"src:{self.agent}", f"scope:{s}"] + [str(t).strip() for t in (tags or []) if str(t).strip()]
        res = self.hindsight.retain(content, all_tags, context=f"shared-memory:{self.agent}")
        res["agent"] = self.agent
        res["scope"] = s
        return res

    def memory_status(self) -> Dict[str, Any]:
        try:
            st = self.vault.status()
        except Exception as exc:  # noqa: BLE001
            st = {"error": f"{type(exc).__name__}: {exc}"[:200]}
        bridge = st.get("bridge") if isinstance(st, dict) else None
        return {
            "agent": self.agent, "server": SERVER_NAME, "version": VERSION,
            "vault_dir": str(self.vault.vault_dir),
            "notes": st.get("notes") if isinstance(st, dict) else None,
            "generated_notes": st.get("generated_notes") if isinstance(st, dict) else None,
            "skipped_large": st.get("skipped_large") if isinstance(st, dict) else None,
            "bridge": {
                "ok": (bridge or {}).get("notes", {}).get("ok") if isinstance(bridge, dict) else None,
                "errors": (bridge or {}).get("notes", {}).get("errors") if isinstance(bridge, dict) else None,
                "last_sync": (bridge or {}).get("last_sync_finished") if isinstance(bridge, dict) else None,
            },
            "hindsight": {"url": self.hindsight.url, "bank": self.hindsight.bank, **self.hindsight.health()},
            "cwd_scope": norm_scope("project"),
            "authority": AUTHORITY,
        }


# -- MCP stdio server ----------------------------------------------------------

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "memory_recall",
        "description": "Recall from the shared memory (Obsidian vault notes + Hindsight bank) for this project. "
                       "Call at the start of a task that touches past work, decisions or preferences.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to recall, in natural words."},
                "scope": {"type": "string", "description": "'global' or 'project' (default global)."},
                "limit": {"type": "integer", "description": "Max items per store (1-10, default 5)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "note_search",
        "description": "Search shared Obsidian vault notes (ungated, titles and excerpts).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "description": "'global' or 'project' (default global)."},
                "limit": {"type": "integer", "description": "1-25, default 8."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "note_get",
        "description": "Read one shared vault note in full by path, filename or title.",
        "inputSchema": {
            "type": "object",
            "properties": {"key": {"type": "string", "description": "Path, filename or title."}},
            "required": ["key"],
        },
    },
    {
        "name": "note_write",
        "description": "Write a durable note into the shared Obsidian vault. Tagged with your agent name and scope. "
                       "mode: create (default), append or replace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "content": {"type": "string", "description": "Markdown body."},
                "scope": {"type": "string", "description": "'global' (default) or 'project'."},
                "tags": {"type": "array", "items": {"type": "string"}},
                "mode": {"type": "string", "enum": ["create", "append", "replace"]},
                "project": {"type": "string", "description": "Project name for scope 'project' (default: cwd name)."},
            },
            "required": ["title", "content"],
        },
    },
    {
        "name": "memory_retain",
        "description": "Retain a durable fact into the shared Hindsight bank (dated, deduplicated), "
                       "tagged with your agent name and scope.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "The fact or decision, self-contained."},
                "scope": {"type": "string", "description": "'global' (default) or 'project'."},
                "tags": {"type": "array", "items": {"type": "string"}},
                "project": {"type": "string", "description": "Project name for scope 'project' (default: cwd name)."},
            },
            "required": ["content"],
        },
    },
    {
        "name": "memory_status",
        "description": "Status of the shared memory (vault counts, bridge, Hindsight health, scope rules, authority order).",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

_TOOL_FUNCS = {
    "memory_recall": "memory_recall",
    "note_search": "note_search",
    "note_get": "note_get",
    "note_write": "note_write",
    "memory_retain": "memory_retain",
    "memory_status": "memory_status",
}


def call_tool(mem: SharedMemory, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    fn = getattr(mem, _TOOL_FUNCS.get(name, ""), None)
    if fn is None:
        return {"error": f"unknown tool: {name}"}
    if not isinstance(args, dict):
        args = {}
    try:
        return fn(**{k: v for k, v in args.items() if k in fn.__code__.co_varnames[: fn.__code__.co_argcount]})
    except TypeError as exc:
        return {"error": f"bad arguments for {name}: {exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


def _write(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_request(mem: SharedMemory, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params.get("protocolVersion") or "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION},
        }}
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        result = call_tool(mem, name, args)
        is_error = isinstance(result, dict) and ("error" in result or result.get("ok") is False)
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)}],
            "isError": bool(is_error),
        }}
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def close_hindsight(mem: SharedMemory) -> None:
    """Close the Hindsight client quietly (an open aiohttp session warns at interpreter exit)."""
    client = getattr(mem.hindsight, "_client", None)
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001
            pass


def serve(agent: str) -> int:
    mem = SharedMemory(agent=agent)
    try:
        return _serve_loop(mem)
    finally:
        close_hindsight(mem)


def _serve_loop(mem: SharedMemory) -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if isinstance(req, list):
            replies = [r for r in (handle_request(mem, item) for item in req) if r is not None]
            if replies:
                sys.stdout.write(json.dumps(replies, ensure_ascii=False) + "\n")
                sys.stdout.flush()
            continue
        reply = handle_request(mem, req)
        if reply is not None:
            _write(reply)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog=SERVER_NAME)
    parser.add_argument("--agent", default=os.environ.get("SHARED_MEMORY_AGENT", "unknown"))
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)
    if args.version:
        print(f"{SERVER_NAME} {VERSION}")
        return 0
    return serve(args.agent)


if __name__ == "__main__":
    raise SystemExit(main())
