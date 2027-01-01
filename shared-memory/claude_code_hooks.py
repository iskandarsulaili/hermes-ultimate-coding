#!/usr/bin/env python3
"""Claude Code hook adapter for the shared-memory store (session-start, prompt recall, session-end retain).

Every hook exits 0 and prints nothing on failure: a memory hook must never break a turn.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shared_memory_mcp import AUTHORITY, SharedMemory, close_hindsight, norm_scope  # noqa: E402


def _stdin_json() -> Dict[str, Any]:
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:  # noqa: BLE001
        return {}


def _emit(event: str, text: str) -> None:
    sys.stdout.write(json.dumps({
        "hookSpecificOutput": {"hookEventName": event, "additionalContext": text}
    }, ensure_ascii=False))
    sys.stdout.flush()


def _cwd(data: Dict[str, Any]) -> str:
    return str(data.get("cwd") or os.getcwd())


def _project(data: Dict[str, Any]) -> str:
    return Path(_cwd(data)).name or "root"


def _vault_map(mem: SharedMemory, limit: int = 20) -> str:
    try:
        notes = [n for n in mem.vault.scan(include_generated=False) if not n.secret]
    except Exception:  # noqa: BLE001
        return ""
    notes.sort(key=lambda n: n.path)
    return "\n".join(f"- {n.path} — {n.title}" for n in notes[:limit])


def _format_recall(res: Dict[str, Any], budget: int = 1800) -> str:
    # A degraded Hindsight line would be injected on every prompt while the daemon is down:
    # keep prompt context to real hits (memory_status still reports degraded honestly).
    lines = []
    for h in res.get("vault", []):
        lines.append(f"vault {h.get('path')}: {(h.get('excerpt') or '').strip()[:220]}")
    for h in res.get("hindsight", []):
        lines.append(f"hindsight ({h.get('occurred', '')[:10]}): {h.get('text', '')[:300]}")
    text = "\n".join(lines)
    return text[:budget]


def _memory(agent: str = "claude") -> SharedMemory:
    # A short Hindsight timeout: a prompt hook runs before every user turn, so a slow or
    # GPU-starved daemon must not hold the turn; the vault half still answers at once.
    return SharedMemory(agent, hindsight_timeout=3.0)


def session_start(data: Dict[str, Any]) -> None:
    mem = _memory()
    try:
        _session_start(mem, data)
    finally:
        close_hindsight(mem)


def _session_start(mem: SharedMemory, data: Dict[str, Any]) -> None:
    project = _project(data)
    scope = "project:" + project
    parts = [AUTHORITY,
             f"You are Claude Code. Shared memory scope for this session: {scope} (cwd {_cwd(data)}). "
             "Call shared-memory memory_recall(query, scope) for past context, note_write/memory_retain to store.",
             "Vault notes:",
             _vault_map(mem)]
    _emit("SessionStart", "\n".join(p for p in parts if p)[:4000])


def user_prompt_submit(data: Dict[str, Any]) -> None:
    prompt = str(data.get("prompt") or "").strip()
    if len(prompt) < 8 or prompt.startswith("/"):
        return
    mem = _memory()
    try:
        scope = "project:" + _project(data)
        res = mem.memory_recall(prompt, scope, limit=3)
    finally:
        close_hindsight(mem)
    body = _format_recall(res)
    if not body.strip():
        return
    _emit("UserPromptSubmit", AUTHORITY + "\n" + body)


def _transcript_tail(path: str, max_chars: int = 1200) -> Dict[str, str]:
    last_user = last_assistant = ""
    if not path or not os.path.isfile(path):
        return {"user": "", "assistant": ""}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()[-60:]
    except OSError:
        return {"user": "", "assistant": ""}
    for line in lines:
        try:
            rec = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        text = " ".join(text.split())
        if not text:
            continue
        if role == "user":
            last_user = text[:max_chars]
        elif role == "assistant":
            last_assistant = text[:max_chars]
    return {"user": last_user, "assistant": last_assistant}


_SECRET_RX = [
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghu|ghs|ghr|github_pat|xox[baprs]|AKIA|AIza)[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{12,}"),
    re.compile(r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\b\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+PRIVATE KEY-----"),
]


def redact_secrets(text: str) -> str:
    """Strip credential-looking strings before a transcript tail goes into Hindsight.

    Hindsight sends retained text to its LLM for fact extraction, so a password or key
    the user pasted into a Claude session must never leave the machine.
    """
    out = text or ""
    for rx in _SECRET_RX:
        out = rx.sub("[REDACTED]", out)
    return out


def session_end(data: Dict[str, Any]) -> None:
    tail = _transcript_tail(str(data.get("transcript_path") or ""))
    if len(tail["user"]) < 20 and len(tail["assistant"]) < 20:
        return  # trivial session (one-word answers): nothing worth keeping
    mem = _memory()
    try:
        project = _project(data)
        scope = "project:" + project
        content = (f"Claude Code session in project {project}. Last user request: {tail['user']} "
                   f"Last answer: {tail['assistant']}").strip()
        mem.memory_retain(redact_secrets(content)[:2600], scope=scope, tags=["hook:session-end"])
    finally:
        close_hindsight(mem)


def main(argv: Optional[list] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return 2
    cmd = argv[0]
    data = _stdin_json()
    try:
        if cmd == "session-start":
            session_start(data)
        elif cmd == "user-prompt-submit":
            user_prompt_submit(data)
        elif cmd == "session-end":
            session_end(data)
        else:
            return 2
    except Exception as exc:  # noqa: BLE001 - a hook must never fail the turn
        sys.stderr.write(f"shared-memory hook {cmd}: {type(exc).__name__}: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
