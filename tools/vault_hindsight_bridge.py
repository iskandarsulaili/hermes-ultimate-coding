#!/usr/bin/env python3
"""vault_hindsight_bridge.py

Two-way bridge between the Obsidian vault (Hermes vault, QMD collection) and the
Hindsight memory bank. Stdlib only so it runs under any python3 the host has.

  vault -> Hindsight   ingest every eligible note as one Hindsight document
                       (id `vault:<note_id>`), re-retain only when the rendered
                       payload changed, delete the document when the note is
                       removed.
  Hindsight -> vault   project a small generated tree under
                       `<vault>/agent-memory/hindsight/` (index, recent,
                       promotion-candidates, corrections, pages) written only
                       when the body changed.
  corrections          an edit to a generated note is diffed against the last
                       generated body; the change is retained as a user
                       authority correction, affected memory ids are
                       invalidated, and the note is regenerated.

Never writes Hermes default memory (MEMORY.md / USER.md). Never writes
`.obsidian`. Runs under one flock so timer and session-hook runs never overlap.

CLI:
  vault_hindsight_bridge.py sync      ingest + corrections + project (default)
  vault_hindsight_bridge.py ingest    vault -> Hindsight only
  vault_hindsight_bridge.py project   corrections + Hindsight -> vault only
  vault_hindsight_bridge.py status    local state summary (no network)
  vault_hindsight_bridge.py verify    live verification against the daemon
  vault_hindsight_bridge.py selftest  run the module's own unit tests
"""

from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import fcntl
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_VAULT = "~/vault"
DEFAULT_URL = "http://127.0.0.1:9177"
DEFAULT_BANK = "hermes"
DEFAULT_STATE_DIR = "~/.hermes/state/vault-hindsight-bridge"
DEFAULT_LOG = "~/.hermes/logs/vault-hindsight-bridge.log"
GEN_DIR = "agent-memory/hindsight"
GEN_INDEX = GEN_DIR + "/index.md"
GEN_RECENT = GEN_DIR + "/recent.md"
GEN_CANDIDATES = GEN_DIR + "/promotion-candidates.md"
GEN_CORRECTIONS = GEN_DIR + "/corrections.md"
GEN_PAGES = GEN_DIR + "/pages"

DEFAULTS: Dict[str, Any] = {
    "recent_limit": 60,
    "candidates_limit": 20,
    "min_proof_for_candidate": 2,
    "max_note_bytes": 262144,
    "max_content_chars": 100000,
    "max_tags": 12,
    "http_timeout": 30.0,
    "health_timeout": 4.0,
    "recent_scan_limit": 240,
    "observation_scan_limit": 200,
    "corrections_keep": 100,
    "verify_max_docs": 500,
    "ingest": True,
    "project": True,
}

# High confidence secret shapes: a note containing one of these is NOT ingested
# unless its frontmatter says `hindsight: force`.
_SECRET_NAME_RE = re.compile(
    r"(^|[._-])(secret|secrets|token|tokens|credential|credentials|password|passwd|"
    r"api[_-]?key|private[_-]?key|id_rsa|id_ed25519)([._-]|$)",
    re.IGNORECASE,
)
_SECRET_SUFFIXES = (".env", ".pem", ".key", ".p12", ".keystore", ".kdbx")
_SECRET_CONTENT_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\bsk-[A-Za-z0-9]{20,}"
    r"|\bghp_[A-Za-z0-9]{30,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{30,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{30,}"
)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_LINE_ID_RE = re.compile(r"<!--\s*id:\s*([0-9a-fA-F-]{8,64})\s*-->")


# ── logging ──────────────────────────────────────────────────────────────────


def _make_logger(log_path: Path, quiet: bool, verbose: bool) -> logging.Logger:
    log = logging.getLogger("vault_hindsight_bridge")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    for _h in list(log.handlers):
        try:
            _h.close()
        except Exception:
            pass
    log.handlers.clear()
    if log_path:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            h = logging.FileHandler(log_path, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(h)
        except OSError:
            pass
    if not quiet or verbose:
        s = logging.StreamHandler(sys.stderr)
        s.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        log.addHandler(s)
    log.propagate = False
    return log


# ── helpers ──────────────────────────────────────────────────────────────────


def _now_utc() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _iso(dt: Optional[_dt.datetime] = None) -> str:
    return (dt or _now_utc()).astimezone().isoformat(timespec="seconds")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _atomic_write(path: Path, text: str, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _slugify(text: str, max_len: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._").lower()
    return (s or "note")[:max_len].strip("-._") or "note"


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        try:
            if v[0] == '"':
                return json.loads(v)
        except ValueError:
            pass
        return v[1:-1]
    return v


def parse_frontmatter_lines(lines: List[str]) -> Dict[str, Any]:
    """Parse the small YAML subset used by vault notes (no external deps)."""
    fm: Dict[str, Any] = {}
    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i]
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if raw[:1] in (" ", "\t") or ":" not in line:
            i += 1
            continue
        key, _, val = line.partition(":")
        key = key.strip()
        val = val.strip()
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            buf: List[str] = []
            i += 1
            while i < n and (lines[i][:1] in (" ", "\t") or not lines[i].strip()):
                buf.append(lines[i].strip())
                i += 1
            fm[key] = " ".join(x for x in buf if x).strip()
            continue
        if val == "":
            items: List[str] = []
            j = i + 1
            while j < n and lines[j].strip().startswith("- "):
                items.append(_unquote(lines[j].strip()[2:]))
                j += 1
            if items:
                fm[key] = items
                i = j
                continue
            fm[key] = ""
            i += 1
            continue
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            fm[key] = [_unquote(x) for x in inner.split(",") if x.strip()] if inner else []
        elif val.lower() in ("true", "false"):
            fm[key] = val.lower() == "true"
        else:
            fm[key] = _unquote(val)
        i += 1
    return fm


_FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def split_frontmatter(text: str) -> Tuple[Dict[str, Any], str, bool]:
    """Return (frontmatter dict, body, had_frontmatter)."""
    m = _FM_RE.match(text)
    if not m:
        return {}, text, False
    return parse_frontmatter_lines(m.group(1).split("\n")), text[m.end():], True


def _yaml_scalar(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    s = str(v)
    if s == "" or s.strip() != s or any(c in s for c in ':#[]{}"\'') or s.lower() in ("true", "false", "null"):
        return json.dumps(s)
    return s


def render_generated(fm: Dict[str, Any], body: str) -> str:
    """Deterministic frontmatter + body for a generated note."""
    order = ["generated", "bridge", "bank", "hindsight_kind", "source_hash", "source_memory_ids",
             "source_refs", "generated_at", "last_correction_at", "corrections"]
    lines = ["---"]
    seen = set()
    for k in order:
        if k not in fm:
            continue
        seen.add(k)
        v = fm[k]
        if isinstance(v, list):
            if not v:
                lines.append(f"{k}: []")
            else:
                lines.append(f"{k}:")
                for item in v:
                    lines.append(f"  - {_yaml_scalar(item)}")
        else:
            lines.append(f"{k}: {_yaml_scalar(v)}")
    for k in sorted(fm):
        if k in seen:
            continue
        v = fm[k]
        if isinstance(v, list):
            lines.append(f"{k}:")
            if not v:
                lines[-1] = f"{k}: []"
            for item in v:
                lines.append(f"  - {_yaml_scalar(item)}")
        else:
            lines.append(f"{k}: {_yaml_scalar(v)}")
    lines.append("---")
    lines.append("")
    return "\n".join(lines) + body


# ── config and ledger ─────────────────────────────────────────────────────────


def _hermes_bank_default() -> str:
    cfg = _read_json(Path("~/.hermes/hindsight/config.json").expanduser(), {})
    if isinstance(cfg, dict) and cfg.get("bank_id"):
        return str(cfg["bank_id"])
    return DEFAULT_BANK


def load_config(args: argparse.Namespace) -> Dict[str, Any]:
    cfg: Dict[str, Any] = dict(DEFAULTS)
    state_dir = Path(os.environ.get("VAULT_HINDSIGHT_STATE_DIR", DEFAULT_STATE_DIR)).expanduser()
    cfg["state_dir"] = state_dir
    file_cfg = _read_json(state_dir / "config.json", {})
    if isinstance(file_cfg, dict):
        for k, v in file_cfg.items():
            if k in cfg or k in ("vault_dir", "url", "bank"):
                cfg[k] = v
    vault = (getattr(args, "vault", None) or os.environ.get("VAULT_HINDSIGHT_VAULT_DIR")
             or os.environ.get("HERMES_VAULT_DIR") or cfg.get("vault_dir") or DEFAULT_VAULT)
    url = getattr(args, "url", None) or os.environ.get("VAULT_HINDSIGHT_URL") or cfg.get("url") or DEFAULT_URL
    bank = getattr(args, "bank", None) or os.environ.get("VAULT_HINDSIGHT_BANK") or cfg.get("bank") or _hermes_bank_default()
    if getattr(args, "state_dir", None):
        cfg["state_dir"] = Path(args.state_dir).expanduser()
    cfg["vault_dir"] = str(Path(str(vault)).expanduser())
    cfg["url"] = str(url).rstrip("/")
    cfg["bank"] = str(bank)
    cfg["log_path"] = str(Path(os.environ.get("VAULT_HINDSIGHT_LOG", DEFAULT_LOG)).expanduser())
    for key in ("max_note_bytes", "max_content_chars", "recent_limit", "candidates_limit",
                "recent_scan_limit", "observation_scan_limit", "corrections_keep", "verify_max_docs",
                "max_tags", "min_proof_for_candidate"):
        try:
            cfg[key] = int(cfg[key])
        except (TypeError, ValueError):
            cfg[key] = DEFAULTS[key]
    try:
        cfg["http_timeout"] = float(cfg["http_timeout"])
    except (TypeError, ValueError):
        cfg["http_timeout"] = DEFAULTS["http_timeout"]
    return cfg


def _empty_ledger() -> Dict[str, Any]:
    return {
        "version": 1,
        "notes": {},
        "pending_deletes": [],
        "generated": {},
        "corrections": [],
        "last_sync": None,
        "stats": {"total_syncs": 0},
    }


def load_ledger(state_dir: Path) -> Dict[str, Any]:
    led = _read_json(state_dir / "state.json", None)
    if not isinstance(led, dict) or not isinstance(led.get("notes"), dict):
        return _empty_ledger()
    base = _empty_ledger()
    base.update(led)
    for k in ("notes", "pending_deletes", "generated", "corrections"):
        if not isinstance(base.get(k), type(base[k])):
            base[k] = _empty_ledger()[k]
    return base


def save_ledger(state_dir: Path, ledger: Dict[str, Any]) -> None:
    _atomic_write(state_dir / "state.json", json.dumps(ledger, indent=1, sort_keys=True))


def _shadow_path(state_dir: Path, rel: str) -> Path:
    return state_dir / "shadow" / (rel.replace("/", "__") + ".body")


# ── Hindsight HTTP client ─────────────────────────────────────────────────────


class HindsightError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _error_detail(raw: str, limit: int = 300) -> str:
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            d = obj.get("detail") or obj.get("message") or obj
            if isinstance(d, list):
                d = "; ".join(str(x.get("msg", x)) if isinstance(x, dict) else str(x) for x in d[:5])
            return str(d)[:limit]
    except ValueError:
        pass
    return (raw or "").strip()[:limit]


class Hindsight:
    def __init__(self, base_url: str, bank: str, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.bank = bank
        self.timeout = timeout

    def _bank_path(self, suffix: str = "") -> str:
        return f"/v1/default/banks/{urllib.parse.quote(self.bank, safe='')}{suffix}"

    def request(self, method: str, path: str, body: Any = None, query: Optional[Dict[str, Any]] = None,
                timeout: Optional[float] = None, allow_404: bool = False) -> Tuple[int, Any]:
        url = self.base_url + path
        if query:
            clean = {k: v for k, v in query.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean, doseq=True)
        data = None
        headers = {"Accept": "application/json", "User-Agent": "hermes-vault-hindsight-bridge/1"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        last_err: Optional[Exception] = None
        for attempt in range(2):
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                    raw = r.read().decode("utf-8", "replace")
                    if not raw:
                        return r.status, {}
                    try:
                        return r.status, json.loads(raw)
                    except ValueError:
                        return r.status, {"raw": raw[:500]}
            except urllib.error.HTTPError as e:
                try:
                    raw = e.read().decode("utf-8", "replace")
                finally:
                    e.close()
                if e.code == 404 and allow_404:
                    return 404, None
                raise HindsightError(e.code, f"{method} {path} -> HTTP {e.code}: {_error_detail(raw)}")
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                last_err = e
                if attempt == 0:
                    time.sleep(0.4)
        raise HindsightError(0, f"{method} {path} -> {type(last_err).__name__}: {last_err}")

    # -- endpoints ------------------------------------------------------------

    def health(self, timeout: Optional[float] = None) -> bool:
        try:
            _, obj = self.request("GET", "/health", timeout=timeout or DEFAULTS["health_timeout"])
            return isinstance(obj, dict) and obj.get("status") in ("healthy", "ok")
        except HindsightError:
            return False

    def bank_info(self) -> Optional[Dict[str, Any]]:
        # No GET on /banks/{id}; the list endpoint carries the same rows.
        _, obj = self.request("GET", "/v1/default/banks", query={"limit": 100})
        for b in (obj or {}).get("banks") or []:
            if b.get("bank_id") == self.bank or b.get("name") == self.bank:
                return b
        return None

    def retain(self, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        _, obj = self.request("POST", self._bank_path("/memories"), {"items": items, "async": False})
        return obj or {}

    def list_memories(self, limit: int = 100, offset: int = 0, **params: Any) -> Dict[str, Any]:
        q = {"limit": limit, "offset": offset}
        q.update({k: v for k, v in params.items() if v is not None})
        _, obj = self.request("GET", self._bank_path("/memories/list"), query=q)
        return obj or {}

    def list_documents(self, limit: int = 200, offset: int = 0, **params: Any) -> Dict[str, Any]:
        q = {"limit": limit, "offset": offset}
        q.update({k: v for k, v in params.items() if v is not None})
        _, obj = self.request("GET", self._bank_path("/documents"), query=q)
        return obj or {}

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        enc = urllib.parse.quote(doc_id, safe="")
        status, obj = self.request("GET", self._bank_path(f"/documents/{enc}"), allow_404=True)
        return obj if status == 200 else None

    def delete_documents(self, doc_ids: List[str]) -> Dict[str, Any]:
        _, obj = self.request("POST", self._bank_path("/documents/delete"), {"document_ids": doc_ids})
        return obj or {}

    def operation(self, op_id: str) -> Optional[Dict[str, Any]]:
        enc = urllib.parse.quote(op_id, safe="")
        status, obj = self.request("GET", self._bank_path(f"/operations/{enc}"), allow_404=True)
        return obj if status == 200 else None

    def invalidate(self, memory_ids: List[str], reason: str) -> Dict[str, Any]:
        ids = [i for i in memory_ids if isinstance(i, str) and _UUID_RE.match(i)]
        if not ids:
            return {"skipped": True}
        _, obj = self.request("POST", self._bank_path("/memories/invalidate"),
                              {"memory_ids": ids[:1000], "reason": reason[:500]})
        return obj or {}

    def tags(self) -> Dict[str, Any]:
        _, obj = self.request("GET", self._bank_path("/tags"))
        return obj or {}

    def mental_models(self, detail: str = "full", limit: int = 100) -> Dict[str, Any]:
        _, obj = self.request("GET", self._bank_path("/mental-models"),
                              query={"detail": detail, "limit": limit})
        return obj or {}

    def kb_tree(self) -> Dict[str, Any]:
        _, obj = self.request("GET", self._bank_path("/knowledge-base/tree"))
        return obj or {}

    def kb_page(self, page_id: str) -> Optional[Dict[str, Any]]:
        enc = urllib.parse.quote(page_id, safe="")
        status, obj = self.request("GET", self._bank_path(f"/knowledge-base/pages/{enc}"), allow_404=True)
        return obj if status == 200 else None

    def recall(self, query: str, max_tokens: int = 600) -> Dict[str, Any]:
        _, obj = self.request("POST", self._bank_path("/memories/recall"),
                              {"query": query, "max_tokens": max_tokens})
        return obj or {}


# ── vault scanning ────────────────────────────────────────────────────────────


def _skip_dir(rel_root: str, name: str) -> bool:
    if name.startswith("."):
        return True
    rel = name if rel_root in ("", ".") else f"{rel_root}/{name}"
    if rel == GEN_DIR or rel.startswith(GEN_DIR + "/"):
        return True
    if rel == "templates":
        return True
    return False


def _secret_filename(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    lower = name.lower()
    if lower.endswith(_SECRET_SUFFIXES):
        return True
    return bool(_SECRET_NAME_RE.search(name))


def _note_title(fm: Dict[str, Any], body: str, rel: str) -> str:
    t = fm.get("title")
    if isinstance(t, str) and t.strip():
        return t.strip()
    for line in body.splitlines()[:20]:
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip() or Path(rel).stem
    return Path(rel).stem


def _note_tags(fm: Dict[str, Any], cfg: Dict[str, Any]) -> List[str]:
    raw = fm.get("tags")
    tags: List[str] = []
    if isinstance(raw, list):
        tags = [str(x).strip() for x in raw if str(x).strip()]
    elif isinstance(raw, str) and raw.strip():
        tags = [x.strip() for x in raw.replace(",", " ").split() if x.strip()]
    cleaned = []
    for t in tags:
        t = re.sub(r"[,\r\n\t]+", "_", t).strip()
        if t and t not in cleaned:
            cleaned.append(t)
    return cleaned[: cfg["max_tags"]]


def _note_id(fm: Dict[str, Any], rel: str) -> str:
    raw = fm.get("id")
    if isinstance(raw, (str, int, float)) and str(raw).strip():
        nid = re.sub(r"[^A-Za-z0-9._/-]+", "-", str(raw).strip()).strip("-")
        if nid:
            return nid[:150]
    return rel[:-3] if rel.lower().endswith(".md") else rel


class Note:
    __slots__ = ("note_id", "path", "title", "tags", "body", "content", "sha256",
                 "updated", "mtime", "size")

    def __init__(self, note_id: str, path: str, title: str, tags: List[str], body: str,
                 content: str, updated: str, mtime: float, size: int):
        self.note_id = note_id
        self.path = path
        self.title = title
        self.tags = tags
        self.body = body
        self.content = content
        self.sha256 = sha256_text(content)
        self.updated = updated
        self.mtime = mtime
        self.size = size


def _build_content(title: str, rel: str, tags: List[str], updated: str, body: str,
                   max_chars: int) -> str:
    head = [f"Title: {title}", f"Path: {rel}"]
    if tags:
        head.append("Tags: " + ", ".join(tags))
    head.append(f"Updated: {updated}")
    content = "\n".join(head) + "\n\n" + body.strip() + "\n"
    if len(content) > max_chars:
        content = content[: max_chars - 20].rstrip() + "\n[truncated]\n"
    return content


def scan_vault(vault: Path, cfg: Dict[str, Any]) -> Tuple[List[Note], List[Dict[str, str]]]:
    notes: List[Note] = []
    skipped: List[Dict[str, str]] = []
    if not vault.is_dir():
        return notes, [{"path": str(vault), "reason": "vault-not-found"}]
    for root, dirs, files in os.walk(vault):
        rel_root = Path(root).relative_to(vault).as_posix()
        if rel_root == ".":
            rel_root = ""
        dirs[:] = sorted(d for d in dirs if not _skip_dir(rel_root, d))
        for fname in sorted(files):
            if not fname.lower().endswith(".md"):
                continue
            rel = f"{rel_root}/{fname}" if rel_root else fname
            try:
                st = os.stat(os.path.join(root, fname))
            except OSError as e:
                skipped.append({"path": rel, "reason": f"stat:{e}"})
                continue
            if st.st_size > cfg["max_note_bytes"]:
                skipped.append({"path": rel, "reason": "too-large"})
                continue
            try:
                raw = Path(root, fname).read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                skipped.append({"path": rel, "reason": f"read:{e}"})
                continue
            text = raw.replace("\r\n", "\n").replace("\r", "\n")
            fm, body, _ = split_frontmatter(text)
            flag = str(fm.get("hindsight", "")).strip().lower()
            if fm.get("generated") == "hindsight":
                skipped.append({"path": rel, "reason": "generated"})
                continue
            if flag == "off":
                skipped.append({"path": rel, "reason": "hindsight-off"})
                continue
            if flag != "force":
                if _secret_filename(rel):
                    skipped.append({"path": rel, "reason": "secret-filename"})
                    continue
                if _SECRET_CONTENT_RE.search(text):
                    skipped.append({"path": rel, "reason": "secret-content"})
                    continue
            title = _note_title(fm, body, rel)
            tags = _note_tags(fm, cfg)
            nid = _note_id(fm, rel)
            updated = _dt.datetime.fromtimestamp(st.st_mtime).astimezone().strftime("%Y-%m-%d")
            content = _build_content(title, rel, tags, updated, body, cfg["max_content_chars"])
            notes.append(Note(nid, rel, title, tags, body, content, updated, st.st_mtime, st.st_size))
    return notes, skipped


def _retain_item(note: Note) -> Dict[str, Any]:
    tags = ["source:vault", f"vault-path:{note.path}"]
    for t in note.tags:
        tag = f"vault-tag:{t}"
        if tag not in tags:
            tags.append(tag)
    return {
        "content": note.content,
        "document_id": f"vault:{note.note_id}",
        "tags": tags,
        "context": f"Obsidian vault note: {note.title} (user-authored personal vault, may be edited)",
        "metadata": {
            "vault_path": note.path,
            "vault_sha256": note.sha256,
            "note_id": note.note_id,
            "vault_updated": note.updated,
        },
        "timestamp": "unset",
    }


# ── ingest ────────────────────────────────────────────────────────────────────


def _process_pending_deletes(hs: Hindsight, ledger: Dict[str, Any], log: logging.Logger) -> int:
    pending = list(ledger.get("pending_deletes") or [])
    remaining: List[Dict[str, Any]] = []
    done = 0
    for pd in pending:
        op_id = pd.get("operation_id")
        doc_id = pd.get("doc_id", "")
        try:
            if op_id:
                op = hs.operation(op_id)
                if op is not None and op.get("status") in ("pending", "running", "queued"):
                    remaining.append(pd)
                    continue
            if doc_id:
                doc = hs.get_document(doc_id)
                if doc is not None and op_id and (op or {}).get("status") != "failed":
                    # still present after the op completed: retry the delete once
                    r = hs.delete_documents([doc_id])
                    pd = {"doc_id": doc_id, "operation_id": r.get("operation_id"), "at": _iso()}
                    remaining.append(pd)
                    continue
            done += 1
        except HindsightError as e:
            log.warning("pending delete check failed for %s: %s", doc_id, e)
            remaining.append(pd)
    ledger["pending_deletes"] = remaining
    return done


def ingest_notes(vault: Path, hs: Hindsight, ledger: Dict[str, Any], cfg: Dict[str, Any],
                 log: logging.Logger, dry_run: bool = False) -> Dict[str, int]:
    notes, skipped = scan_vault(vault, cfg)
    by_id = {n.note_id: n for n in notes}
    stats = {"seen": len(notes), "retained": 0, "skipped": len(skipped), "deleted": 0,
             "failed": 0, "unchanged": 0}

    for entry in skipped:
        log.debug("skip %s (%s)", entry["path"], entry["reason"])

    # notes removed from the vault
    for nid in sorted(set(ledger["notes"]) - set(by_id)):
        rec = ledger["notes"].get(nid) or {}
        doc_id = rec.get("doc_id") or f"vault:{nid}"
        if dry_run:
            log.info("would delete doc %s (note removed)", doc_id)
            stats["deleted"] += 1
            continue
        try:
            r = hs.delete_documents([doc_id])
            op_id = r.get("operation_id") or r.get("id")
            ledger.setdefault("pending_deletes", []).append(
                {"doc_id": doc_id, "operation_id": op_id, "at": _iso()})
            ledger["notes"].pop(nid, None)
            stats["deleted"] += 1
        except HindsightError as e:
            log.error("delete failed for %s: %s", doc_id, e)
            rec["status"] = "error"
            rec["error"] = str(e)
            ledger["notes"][nid] = rec
            stats["failed"] += 1

    # notes changed or new
    for note in notes:
        rec = ledger["notes"].get(note.note_id)
        if (rec and rec.get("status") == "ok" and rec.get("sha256") == note.sha256
                and rec.get("path") == note.path):
            stats["unchanged"] += 1
            continue
        if dry_run:
            log.info("would retain %s (%d chars)", note.path, len(note.content))
            stats["retained"] += 1
            continue
        try:
            hs.retain([_retain_item(note)])
            ledger["notes"][note.note_id] = {
                "path": note.path,
                "doc_id": f"vault:{note.note_id}",
                "sha256": note.sha256,
                "retained_at": _iso(),
                "status": "ok",
                "error": None,
                "title": note.title,
            }
            stats["retained"] += 1
            log.info("retained %s (%d chars)", note.path, len(note.content))
        except HindsightError as e:
            ledger["notes"][note.note_id] = {
                "path": note.path,
                "doc_id": f"vault:{note.note_id}",
                "sha256": "",
                "retained_at": (rec or {}).get("retained_at"),
                "status": "error",
                "error": str(e),
                "title": note.title,
            }
            stats["failed"] += 1
            log.error("retain failed for %s: %s", note.path, e)

    # stale note entries whose path is now used by a different note id is handled
    # by the id-difference loop above.
    return stats


# ── projection ────────────────────────────────────────────────────────────────


def _fmt_date(item: Dict[str, Any]) -> str:
    raw = item.get("mentioned_at") or item.get("updated_at") or item.get("date") or ""
    return str(raw)[:10] if raw else "undated"


def _short(text: str, limit: int = 300) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _mem_line(item: Dict[str, Any], max_len: int = 240) -> str:
    mid = str(item.get("id") or "")
    proof = item.get("proof_count")
    parts = [f"[{_fmt_date(item)}]", _short(item.get("text", ""), max_len)]
    meta = item.get("metadata") or {}
    if isinstance(meta, dict) and meta.get("vault_path"):
        parts.append(f"(vault: {meta['vault_path']})")
    if proof:
        parts.append(f"(proof {proof})")
    line = "- " + " ".join(parts)
    if _UUID_RE.match(mid):
        line += f" <!-- id: {mid} -->"
    return line


def collect_projection_data(hs: Hindsight, cfg: Dict[str, Any], log: logging.Logger) -> Dict[str, Any]:
    data: Dict[str, Any] = {"errors": []}

    def _try(name: str, fn, default):
        try:
            return fn()
        except HindsightError as e:
            data["errors"].append(f"{name}: {e}")
            log.warning("projection fetch %s failed: %s", name, e)
            return default

    data["bank"] = _try("bank_info", hs.bank_info, None)
    recent_resp = _try("memories", lambda: hs.list_memories(limit=cfg["recent_scan_limit"]), {"items": []})
    items = list(recent_resp.get("items") or [])
    items.sort(key=lambda it: str(it.get("updated_at") or it.get("mentioned_at") or it.get("date") or ""),
               reverse=True)
    data["recent"] = items[: cfg["recent_limit"]]
    data["total_memories"] = recent_resp.get("total", len(items))

    obs_resp = _try("observations",
                    lambda: hs.list_memories(limit=cfg["observation_scan_limit"], type="observation"),
                    None)
    if obs_resp is None or (obs_resp.get("items") is None and "total" not in obs_resp):
        obs_resp = _try("memories-filter", lambda: hs.list_memories(limit=cfg["observation_scan_limit"]), {"items": []})
        obs = [it for it in (obs_resp.get("items") or []) if it.get("fact_type") == "observation"]
    else:
        obs = list(obs_resp.get("items") or [])
    data["observation_total"] = obs_resp.get("total", len(obs))
    obs.sort(key=lambda it: (str(it.get("updated_at") or it.get("mentioned_at") or "")), reverse=True)
    obs.sort(key=lambda it: int(it.get("proof_count") or 0), reverse=True)
    data["candidates"] = [it for it in obs
                          if int(it.get("proof_count") or 0) >= cfg["min_proof_for_candidate"]
                          ][: cfg["candidates_limit"]]

    data["tags"] = _try("tags", lambda: hs.tags().get("items") or [], [])
    data["vault_docs"] = _try("vault_docs",
                              lambda: hs.list_documents(tags="source:vault", limit=1).get("total", 0), 0)
    data["doc_total"] = _try("doc_total", lambda: hs.list_documents(limit=1).get("total", 0), 0)
    data["mental_models"] = _try("mental_models",
                                 lambda: hs.mental_models(detail="full", limit=100).get("items") or [], [])
    data["kb_tree"] = _try("kb_tree", lambda: hs.kb_tree(), {})
    return data


def _projection_bodies(data: Dict[str, Any], ledger: Dict[str, Any], cfg: Dict[str, Any],
                       generated_meta: Dict[str, Dict[str, Any]], now_iso: str) -> Dict[str, Dict[str, Any]]:
    """Return {relpath: {body, frontmatter}} for every generated file."""
    out: Dict[str, Dict[str, Any]] = {}
    bank = data.get("bank") or {}
    bank_id = cfg["bank"]

    # ---- index.md
    mm = data.get("mental_models") or []
    pages = [m for m in mm if m.get("is_page") or m.get("is_knowledge_page")]
    models = [m for m in mm if not (m.get("is_page") or m.get("is_knowledge_page"))]
    all_tags = data.get("tags") or []
    session_tags = [t for t in all_tags if str(t.get("tag", "")).startswith("session:")]
    content_tags = [t for t in all_tags if not str(t.get("tag", "")).startswith("session:")]
    tags = sorted(content_tags, key=lambda t: int(t.get("count") or 0), reverse=True)[:15]
    links = []
    if data.get("recent"):
        links.append("- [Recent memories](recent.md)")
    if data.get("candidates"):
        links.append("- [Promotion candidates](promotion-candidates.md)")
    if ledger.get("corrections"):
        links.append("- [Corrections](corrections.md)")
    for p in pages:
        links.append(f"- [Page: {p.get('name')}](pages/{_page_filename(p)}.md)")
    for m in models:
        links.append(f"- [Model: {m.get('name')}](pages/{_page_filename(m)}.md)")
    total = data.get("total_memories", bank.get("fact_count"))
    lines = [
        "# Hindsight memory snapshot",
        "",
        f"Bank `{bank_id}` on {cfg['url']}. Generated by vault-hindsight-bridge; edits to this file",
        "are captured as corrections and the file is regenerated. Sync times live in vault_status.",
        "",
        "## Counts",
        f"- Memories (total): {total}",
        f"- Observations: {data.get('observation_total', 'n/a')}",
        f"- Documents: {data.get('doc_total', 'n/a')} (vault notes: {data.get('vault_docs', 'n/a')})",
        f"- Tags: {len(all_tags)} (session tags: {len(session_tags)})",
        f"- Pages: {len(pages)}, mental models: {len(models)}",
        "",
        "## Bridge state",
        f"- Vault notes tracked: {len(ledger.get('notes') or {})} "
        f"(ok: {sum(1 for r in (ledger.get('notes') or {}).values() if r.get('status') == 'ok')})",
        f"- Corrections captured: {len(ledger.get('corrections') or [])}",
        f"- Pending document deletes: {len(ledger.get('pending_deletes') or [])}",
        "",
    ]
    if links:
        lines += ["## Pages and links", *links, ""]
    if tags:
        lines += ["## Top tags", "", "| tag | count |", "| --- | --- |"]
        lines += [f"| {t.get('tag')} | {t.get('count')} |" for t in tags]
        lines.append("")
    index_body = "\n".join(lines)
    out[GEN_INDEX] = {
        "body": index_body,
        "source_memory_ids": [],
        "source_refs": [],
        "kind": "snapshot",
    }

    # ---- recent.md
    rlines = ["# Recent memories", "",
              f"Latest {len(data.get('recent') or [])} memories from bank `{bank_id}`, newest first.",
              "Lines carry an HTML comment with the memory id (hidden in reading view).", ""]
    recent_ids: List[str] = []
    for it in data.get("recent") or []:
        rlines.append(_mem_line(it))
        mid = it.get("id")
        if isinstance(mid, str) and _UUID_RE.match(mid):
            recent_ids.append(mid)
    if not data.get("recent"):
        rlines.append("_No memories yet._")
    rlines.append("")
    out[GEN_RECENT] = {"body": "\n".join(rlines), "source_memory_ids": recent_ids[:200],
                       "source_refs": [], "kind": "recent"}

    # ---- promotion-candidates.md
    clines = ["# Promotion candidates", "",
              "The bridge never writes Hermes default memory (MEMORY.md / USER.md).",
              f"Observations with proof count >= {cfg['min_proof_for_candidate']} appear here so a human",
              "can promote a durable rule into default memory by hand.", ""]
    cand_ids: List[str] = []
    for it in data.get("candidates") or []:
        clines.append(_mem_line(it, 200))
        mid = it.get("id")
        if isinstance(mid, str) and _UUID_RE.match(mid):
            cand_ids.append(mid)
    if not data.get("candidates"):
        clines.append("_No observation has enough proof yet._")
    clines.append("")
    out[GEN_CANDIDATES] = {"body": "\n".join(clines), "source_memory_ids": cand_ids[:100],
                           "source_refs": [], "kind": "candidates"}

    # ---- corrections.md
    klines = ["# Corrections captured from the vault", "",
              "Every local edit to a generated note is diffed, retained in Hindsight as a",
              "user-authority correction, and the note is regenerated. Newest first.", ""]
    for entry in reversed((ledger.get("corrections") or [])[-50:]):
        klines.append(f"- {entry.get('ts')} `{entry.get('note')}` "
                      f"(+{entry.get('added', 0)} / -{entry.get('removed', 0)} lines, "
                      f"invalidated {entry.get('invalidated', 0)} observations)")
        for snippet in (entry.get("snippets") or [])[:4]:
            klines.append(f"  - {_short(snippet, 160)}")
    if not ledger.get("corrections"):
        klines.append("_No corrections yet._")
    klines.append("")
    out[GEN_CORRECTIONS] = {"body": "\n".join(klines), "source_memory_ids": [],
                            "source_refs": [], "kind": "corrections"}

    # ---- pages/<slug>.md for mental models and pages
    for m in mm:
        name = str(m.get("name") or m.get("id") or "page")
        fid = _page_filename(m)
        content = m.get("content") or ""
        body_lines = [f"# {name}", ""]
        if m.get("source_query"):
            body_lines += [f"_Question: {m.get('source_query')}_", ""]
        body_lines.append(str(content).strip() or "_Not built yet._")
        if m.get("last_refreshed_at"):
            body_lines += ["", f"Last refreshed: {m.get('last_refreshed_at')}"]
        body_lines.append("")
        out[f"{GEN_PAGES}/{fid}.md"] = {
            "body": "\n".join(body_lines),
            "source_memory_ids": [],
            "source_refs": [str(m.get("id"))] if m.get("id") else [],
            "kind": "page" if (m.get("is_page") or m.get("is_knowledge_page")) else "mental-model",
        }
    # knowledge-base tree pages not present in the mental-models list
    _collect_kb_pages(data.get("kb_tree") or {}, out)
    return out


def _page_filename(m: Dict[str, Any]) -> str:
    name = str(m.get("name") or "page")
    base = _slugify(name)
    mid = str(m.get("id") or "")
    suffix = mid[:8] if mid else sha256_text(name)[:8]
    return f"{base}-{suffix}"


def _collect_kb_pages(tree: Dict[str, Any], out: Dict[str, Dict[str, Any]]) -> None:
    nodes = tree.get("roots") if isinstance(tree, dict) else None
    if not isinstance(nodes, list):
        return

    def walk(items: List[Dict[str, Any]]) -> None:
        for node in items or []:
            if not isinstance(node, dict):
                continue
            if node.get("kind") == "page" and node.get("id"):
                name = str(node.get("name") or "page")
                rel = f"{GEN_PAGES}/{_slugify(name)}-{str(node['id'])[:8]}.md"
                if rel not in out:
                    # body is filled by _fill_kb_pages in the same run (needs a network fetch)
                    out[rel] = {"body": f"# {name}\n\n_Page content is fetched in the same run._\n",
                                "source_memory_ids": [], "source_refs": [str(node["id"])],
                                "kind": "page", "needs_fetch": True}
            walk(node.get("children") or [])

    walk(nodes)


def _fill_kb_pages(hs: Hindsight, out: Dict[str, Dict[str, Any]], log: logging.Logger) -> None:
    for rel, spec in list(out.items()):
        if not spec.get("needs_fetch"):
            continue
        pid = (spec.get("source_refs") or [None])[0]
        try:
            page = hs.kb_page(pid) if pid else None
        except HindsightError as e:
            log.warning("kb page fetch failed for %s: %s", pid, e)
            page = None
        name = (page or {}).get("name") or "page"
        content = (page or {}).get("body") or (page or {}).get("content") or ""
        spec.pop("needs_fetch", None)
        spec["body"] = f"# {name}\n\n{str(content).strip() or '_Not built yet._'}\n"


def detect_and_apply_corrections(vault: Path, state_dir: Path, hs: Hindsight,
                                 ledger: Dict[str, Any], config: Dict[str, Any],
                                 log: logging.Logger, dry_run: bool = False) -> Dict[str, Any]:
    """Find edited generated notes, retain corrections, invalidate old ids."""
    result = {"detected": 0, "captured": 0, "failed": 0, "pending": []}
    generated = ledger.get("generated") or {}
    for rel in sorted(generated):
        rec = generated.get(rel) or {}
        path = vault / rel
        if not path.is_file():
            continue  # projection regenerates it
        try:
            text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        except OSError:
            continue
        _, body, _ = split_frontmatter(text)
        body_sha = sha256_text(body)
        if body_sha == rec.get("body_sha"):
            continue
        # an edit happened
        result["detected"] += 1
        shadow_file = _shadow_path(state_dir, rel)
        old_body = shadow_file.read_text(encoding="utf-8", errors="replace") if shadow_file.is_file() else ""
        if old_body == body:
            continue
        old_lines = old_body.split("\n")
        new_lines = body.split("\n")
        sm = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
        snippets: List[str] = []
        removed = added = 0
        removed_ids: List[str] = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag in ("replace", "delete"):
                for ln in old_lines[i1:i2]:
                    if not ln.strip():
                        continue
                    removed += 1
                    m = _LINE_ID_RE.search(ln)
                    if m:
                        removed_ids.append(m.group(1))
                    if len(snippets) < 12:
                        snippets.append("was: " + ln.strip()[:220])
            if tag in ("replace", "insert"):
                for ln in new_lines[j1:j2]:
                    if not ln.strip():
                        continue
                    added += 1
                    if len(snippets) < 12:
                        snippets.append("now: " + ln.strip()[:220])
        if added == 0 and removed == 0:
            continue
        if dry_run:
            log.info("would capture correction for %s (+%d/-%d)", rel, added, removed)
            result["captured"] += 1
            continue
        stamp = _now_utc().strftime("%Y%m%dT%H%M%SZ")
        doc_id = f"vault-correction:{_slugify(rel.replace('/', '_'), 80)}:{stamp}"
        invalid_ids = [i for i in removed_ids if _UUID_RE.match(i)]
        corr_content = (
            f"User correction to Hindsight-generated note {rel}\n"
            f"Corrected note: {rel}\n"
            f"Captured: {_iso()}\n"
            f"Superseded memory ids: {', '.join(invalid_ids) if invalid_ids else 'none'}\n\n"
            + "\n".join(snippets)[:4000]
        )
        item = {
            "content": corr_content,
            "document_id": doc_id,
            "tags": ["source:vault-correction", "authority:user", f"vault-path:{rel}"],
            "context": (f"User correction of generated memory note {rel}; "
                        "user-authored, takes authority over machine-extracted observations"),
            "metadata": {
                "corrected_note": rel,
                "note_id": rec.get("note_id") or "",
                "superseded_ids": ",".join(invalid_ids)[:1000],
                "removed_lines": str(removed),
                "added_lines": str(added),
            },
            "timestamp": _iso(),
        }
        try:
            hs.retain([item])
        except HindsightError as e:
            result["failed"] += 1
            result["pending"].append(rel)
            log.error("correction retain failed for %s: %s", rel, e)
            continue
        invalidated = 0
        if invalid_ids:
            try:
                hs.invalidate(invalid_ids, f"corrected by user in vault note {rel}")
                invalidated = len(invalid_ids)
            except HindsightError as e:
                log.warning("invalidate failed for %s: %s", rel, e)
        entry = {
            "ts": _iso(),
            "note": rel,
            "doc_id": doc_id,
            "added": added,
            "removed": removed,
            "invalidated": invalidated,
            "snippets": snippets,
        }
        ledger.setdefault("corrections", []).append(entry)
        keep = config.get("corrections_keep", 100)
        ledger["corrections"] = ledger["corrections"][-keep:]
        rec["last_correction_at"] = entry["ts"]
        rec["corrections"] = int(rec.get("corrections") or 0) + 1
        generated[rel] = rec
        result["captured"] += 1
        log.info("captured correction for %s (+%d/-%d, invalidated %d)", rel, added, removed, invalidated)
    return result


def project_to_vault(vault: Path, state_dir: Path, hs: Hindsight, ledger: Dict[str, Any],
                     cfg: Dict[str, Any], log: logging.Logger, dry_run: bool = False,
                     skip_rel: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    result = {"written": [], "unchanged": 0, "errors": []}
    skip = set(skip_rel or [])
    data = collect_projection_data(hs, cfg, log)
    result["errors"].extend(data.get("errors") or [])
    now_iso = _iso()
    out = _projection_bodies(data, ledger, cfg, ledger.get("generated") or {}, now_iso)
    _fill_kb_pages(hs, out, log)
    generated = ledger.setdefault("generated", {})
    # remove stale generated files that are no longer produced
    for rel in sorted(set(generated) - set(out)):
        path = vault / rel
        if rel in skip:
            continue
        if not dry_run:
            try:
                if path.is_file():
                    path.unlink()
                shadow_file = _shadow_path(state_dir, rel)
                if shadow_file.is_file():
                    shadow_file.unlink()
                generated.pop(rel, None)
                result["written"].append("removed:" + rel)
            except OSError as e:
                result["errors"].append(f"remove {rel}: {e}")
    for rel, spec in sorted(out.items()):
        if rel in skip:
            continue
        body = spec["body"]
        body_sha = sha256_text(body)
        old = generated.get(rel) or {}
        shadow_file = _shadow_path(state_dir, rel)
        shadow_sha = sha256_text(shadow_file.read_text(encoding="utf-8", errors="replace")) if shadow_file.is_file() else ""
        path = vault / rel
        file_ok = False
        if path.is_file():
            try:
                _, cur_body, _ = split_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
                file_ok = sha256_text(cur_body) == body_sha and cur_body == body
            except OSError:
                file_ok = False
        if file_ok and shadow_sha == body_sha:
            result["unchanged"] += 1
            if not dry_run:
                try:
                    if (path.stat().st_mode & 0o777) != 0o644:
                        os.chmod(path, 0o644)
                except OSError:
                    pass
            # keep ledger metadata fresh (timestamps aside)
            if old.get("body_sha") != body_sha:
                generated[rel] = {
                    "body_sha": body_sha, "generated_at": old.get("generated_at") or now_iso,
                    "source_memory_ids": spec.get("source_memory_ids", []),
                    "source_refs": spec.get("source_refs", []),
                    "kind": spec.get("kind", ""),
                    "corrections": old.get("corrections", 0),
                    "last_correction_at": old.get("last_correction_at"),
                }
            continue
        fm = {
            "generated": "hindsight",
            "bridge": "vault-hindsight-bridge",
            "bank": cfg["bank"],
            "hindsight_kind": spec.get("kind", ""),
            "source_hash": body_sha,
            "source_memory_ids": spec.get("source_memory_ids", []),
            "source_refs": spec.get("source_refs", []),
            "generated_at": now_iso,
        }
        if old.get("last_correction_at"):
            fm["last_correction_at"] = old["last_correction_at"]
            fm["corrections"] = old.get("corrections", 0)
        text = render_generated(fm, body)
        if dry_run:
            log.info("would write %s (%d chars)", rel, len(text))
            result["written"].append(rel)
            continue
        try:
            _atomic_write(path, text, mode=0o644)
            _atomic_write(shadow_file, body)
            generated[rel] = {
                "body_sha": body_sha,
                "generated_at": now_iso,
                "source_memory_ids": spec.get("source_memory_ids", []),
                "source_refs": spec.get("source_refs", []),
                "kind": spec.get("kind", ""),
                "corrections": old.get("corrections", 0),
                "last_correction_at": old.get("last_correction_at"),
            }
            result["written"].append(rel)
            log.info("projected %s (%d chars)", rel, len(text))
        except OSError as e:
            result["errors"].append(f"write {rel}: {e}")
            log.error("projection write failed for %s: %s", rel, e)
    return result


# ── status ─────────────────────────────────────────────────────────────────────


def build_status(cfg: Dict[str, Any], ledger: Dict[str, Any], health: Optional[bool] = None) -> Dict[str, Any]:
    notes = ledger.get("notes") or {}
    generated = ledger.get("generated") or {}
    last = ledger.get("last_sync") or {}
    finished = (last or {}).get("finished")
    try:
        finished_ts = _dt.datetime.fromisoformat(str(finished)).timestamp() if finished else None
    except (ValueError, TypeError):
        finished_ts = None
    return {
        "updated_at": _iso(),
        "updated_ts": time.time(),
        "last_sync_finished_ts": finished_ts,
        "vault_dir": cfg["vault_dir"],
        "bank": cfg["bank"],
        "url": cfg["url"],
        "hindsight_healthy": health,
        "notes": {
            "tracked": len(notes),
            "ok": sum(1 for r in notes.values() if r.get("status") == "ok"),
            "errors": sum(1 for r in notes.values() if r.get("status") == "error"),
        },
        "generated": {"files": len(generated)},
        "corrections": {"total": len(ledger.get("corrections") or []),
                        "last": (ledger.get("corrections") or [{}])[-1].get("ts")
                        if ledger.get("corrections") else None},
        "pending_deletes": len(ledger.get("pending_deletes") or []),
        "last_sync": last or None,
    }


def write_status_snapshot(cfg: Dict[str, Any], ledger: Dict[str, Any], health: Optional[bool]) -> None:
    try:
        _atomic_write(cfg["state_dir"] / "status.json",
                      json.dumps(build_status(cfg, ledger, health), indent=1, sort_keys=True))
    except OSError:
        pass


# ── sync orchestration ────────────────────────────────────────────────────────


class Busy(Exception):
    pass


class StateLock:
    def __init__(self, state_dir: Path):
        self.path = state_dir / "lock"
        self.fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "w")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fh.close()
            self.fh = None
            raise Busy()
        return self

    def __exit__(self, *exc):
        if self.fh is not None:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            finally:
                self.fh.close()
                self.fh = None


def run_sync(cfg: Dict[str, Any], do_ingest: bool = True, do_project: bool = True,
             dry_run: bool = False, log: Optional[logging.Logger] = None) -> Tuple[int, Dict[str, Any]]:
    log = log or _make_logger(Path(cfg["log_path"]), quiet=True, verbose=False)
    state_dir: Path = cfg["state_dir"]
    vault = Path(cfg["vault_dir"]).expanduser()
    started = time.time()
    summary: Dict[str, Any] = {"started": _iso(), "dry_run": dry_run}
    try:
        with StateLock(state_dir):
            ledger = load_ledger(state_dir)
            hs = Hindsight(cfg["url"], cfg["bank"], cfg["http_timeout"])
            health = hs.health()
            summary["hindsight_healthy"] = health
            if not health:
                log.error("Hindsight is not reachable at %s; nothing done", cfg["url"])
                write_status_snapshot(cfg, ledger, False)
                return 2, {"error": f"hindsight unreachable at {cfg['url']}"}
            if not dry_run:
                deleted_done = _process_pending_deletes(hs, ledger, log)
                summary["pending_deletes_done"] = deleted_done
            errors = 0
            if do_ingest:
                ing = ingest_notes(vault, hs, ledger, cfg, log, dry_run=dry_run)
                summary["ingest"] = ing
                errors += int(ing.get("failed", 0))
            pending_corr: List[str] = []
            proj_stats: Dict[str, Any] = {}
            if do_project:
                corr = detect_and_apply_corrections(vault, state_dir, hs, ledger, cfg, log, dry_run=dry_run)
                summary["corrections"] = corr
                errors += int(corr.get("failed", 0))
                pending_corr = list(corr.get("pending") or [])
                proj = project_to_vault(vault, state_dir, hs, ledger, cfg, log, dry_run=dry_run,
                                        skip_rel=pending_corr)
                summary["projection"] = proj
                errors += len(proj.get("errors") or [])
            duration = round(time.time() - started, 3)
            last = {
                "started": summary["started"],
                "finished": _iso(),
                "duration_s": duration,
                "ingested": int((summary.get("ingest") or {}).get("retained", 0)),
                "deleted": int((summary.get("ingest") or {}).get("deleted", 0)),
                "projected": len((summary.get("projection") or {}).get("written") or []),
                "corrections": int((summary.get("corrections") or {}).get("captured", 0)),
                "errors": errors,
                "ok": errors == 0,
            }
            summary["last_sync"] = last
            if not dry_run:
                ledger["last_sync"] = last
                ledger.setdefault("stats", {})["total_syncs"] = int(ledger["stats"].get("total_syncs", 0)) + 1
                save_ledger(state_dir, ledger)
                write_status_snapshot(cfg, ledger, True)
            log.info("sync done in %.2fs: %s", duration,
                     json.dumps({k: v for k, v in last.items() if k not in ("started", "finished")}))
            return (0 if errors == 0 else 2), summary
    except Busy:
        log.info("sync skipped: another run holds the lock")
        return 0, {"busy": True}


# ── verify ─────────────────────────────────────────────────────────────────────


def run_verify(cfg: Dict[str, Any], log: logging.Logger, recall_query: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    report: Dict[str, Any] = {"checks": [], "ok": True}
    vault = Path(cfg["vault_dir"]).expanduser()
    state_dir: Path = cfg["state_dir"]
    ledger = load_ledger(state_dir)
    hs = Hindsight(cfg["url"], cfg["bank"], cfg["http_timeout"])

    def check(name: str, ok: bool, detail: Any = "") -> bool:
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            report["ok"] = False
        return bool(ok)

    t0 = time.time()
    healthy = hs.health()
    check("hindsight_health", healthy, f"{round((time.time() - t0) * 1000, 1)} ms")
    if not healthy:
        return 1, report

    t0 = time.time()
    bank = hs.bank_info()
    check("bank_exists", bool(bank), {"bank": cfg["bank"], "ms": round((time.time() - t0) * 1000, 1),
                                      "fact_count": (bank or {}).get("fact_count")})

    notes = ledger.get("notes") or {}
    ok_notes = {nid: rec for nid, rec in notes.items() if rec.get("status") == "ok"}
    docs_resp = hs.list_documents(tags="source:vault", limit=cfg["verify_max_docs"])
    docs = {d.get("id"): d for d in (docs_resp.get("items") or [])}
    report["vault_documents"] = len(docs)
    missing = [rec.get("doc_id") for rec in ok_notes.values() if rec.get("doc_id") not in docs]
    check("vault_docs_present", not missing, {"expected": len(ok_notes), "present": len(docs), "missing": missing[:10]})
    bad_meta = []
    for nid, rec in ok_notes.items():
        d = docs.get(rec.get("doc_id"))
        if not d:
            continue
        dm = d.get("document_metadata") or {}
        if rec.get("sha256") and dm.get("vault_sha256") and dm.get("vault_sha256") != rec.get("sha256"):
            bad_meta.append({"doc": rec.get("doc_id"), "ledger": rec.get("sha256")[:12],
                             "remote": str(dm.get("vault_sha256"))[:12]})
    check("vault_docs_sha_match", not bad_meta, bad_meta[:10])

    gen = ledger.get("generated") or {}
    gen_bad = []
    for rel, rec in gen.items():
        p = vault / rel
        if not p.is_file():
            gen_bad.append({"file": rel, "problem": "missing"})
            continue
        try:
            fm, body, _ = split_frontmatter(p.read_text(encoding="utf-8", errors="replace"))
        except OSError as e:
            gen_bad.append({"file": rel, "problem": str(e)})
            continue
        if fm.get("generated") != "hindsight":
            gen_bad.append({"file": rel, "problem": "frontmatter"})
        elif sha256_text(body) != rec.get("body_sha"):
            gen_bad.append({"file": rel, "problem": "edited-since-last-sync (correction pending next sync)"})
    check("projection_files", not gen_bad, {"files": len(gen), "problems": gen_bad[:10]})

    # recall probe: a vault-only fact must come back with its vault_path metadata
    probe = None
    query = recall_query
    if not query and ok_notes:
        nid, rec = max(ok_notes.items(), key=lambda kv: str(kv[1].get("retained_at") or ""))
        title = rec.get("title") or Path(str(rec.get("path", ""))).stem
        query = f"{title} vault note"
        probe = rec
    if query:
        t0 = time.time()
        res = hs.recall(query, max_tokens=600)
        dt = round((time.time() - t0) * 1000, 1)
        results = res.get("results") or []
        hit = None
        for r in results:
            md = r.get("metadata") or {}
            if probe is None or md.get("vault_path") == probe.get("path") or r.get("document_id") == probe.get("doc_id"):
                hit = {"id": r.get("id"), "text": str(r.get("text"))[:160],
                       "document_id": r.get("document_id"), "vault_path": md.get("vault_path")}
                break
        report["recall"] = {"query": query, "ms": dt, "results": len(results), "hit": hit}
        check("recall_finds_vault_fact", hit is not None, report["recall"])
    return (0 if report["ok"] else 1), report


# ── CLI ───────────────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Bridge between the Obsidian vault and the Hindsight bank.")
    p.add_argument("command", nargs="?", default="sync",
                   choices=["sync", "ingest", "project", "status", "verify", "selftest"])
    p.add_argument("--vault", help="vault directory (default HERMES_VAULT_DIR or ~/vault)")
    p.add_argument("--bank", help="Hindsight bank id (default from ~/.hermes/hindsight/config.json)")
    p.add_argument("--url", help="Hindsight base URL (default http://127.0.0.1:9177)")
    p.add_argument("--state-dir", help="state directory")
    p.add_argument("--dry-run", action="store_true", help="report planned work, change nothing")
    p.add_argument("--quiet", action="store_true", help="log to file only")
    p.add_argument("--verbose", action="store_true", help="debug logging to stderr")
    p.add_argument("--json", action="store_true", help="JSON output for status/verify")
    p.add_argument("--recall", help="verify: query to use for the recall probe")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args)
    log = _make_logger(Path(cfg["log_path"]), quiet=args.quiet, verbose=args.verbose)
    cmd = args.command

    if cmd == "selftest":
        import unittest
        tests_dir = Path(__file__).resolve().parent / "tests"
        sys.path.insert(0, str(tests_dir))
        suite = unittest.defaultTestLoader.discover(str(tests_dir), pattern="test_vault_hindsight_bridge.py")
        res = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if res.wasSuccessful() else 1

    if cmd == "status":
        ledger = load_ledger(cfg["state_dir"])
        health = Hindsight(cfg["url"], cfg["bank"], cfg["health_timeout"]).health(timeout=cfg["health_timeout"])
        st = build_status(cfg, ledger, health)
        print(json.dumps(st, indent=1, sort_keys=True) if args.json else _format_status(st))
        return 0

    if cmd == "verify":
        rc, report = run_verify(cfg, log, recall_query=args.recall)
        if args.json:
            print(json.dumps(report, indent=1, sort_keys=True))
        else:
            for c in report["checks"]:
                print(("OK   " if c["ok"] else "FAIL ") + c["name"] + (f" :: {json.dumps(c['detail'])}" if c["detail"] not in ("", None) else ""))
        return rc

    if cmd == "ingest":
        rc, summary = run_sync(cfg, do_ingest=True, do_project=False, dry_run=args.dry_run, log=log)
    elif cmd == "project":
        rc, summary = run_sync(cfg, do_ingest=False, do_project=True, dry_run=args.dry_run, log=log)
    else:
        rc, summary = run_sync(cfg, do_ingest=cfg.get("ingest", True), do_project=cfg.get("project", True),
                               dry_run=args.dry_run, log=log)
    if args.json:
        print(json.dumps(summary, indent=1, sort_keys=True, default=str))
    elif not args.quiet:
        print(json.dumps(summary, indent=1, sort_keys=True, default=str))
    return rc


def _format_status(st: Dict[str, Any]) -> str:
    lines = [
        f"vault: {st['vault_dir']}",
        f"bank:  {st['bank']} @ {st['url']}  healthy={st['hindsight_healthy']}",
        f"notes: tracked={st['notes']['tracked']} ok={st['notes']['ok']} errors={st['notes']['errors']}",
        f"generated files: {st['generated']['files']}",
        f"corrections: {st['corrections']['total']} (last {st['corrections']['last']})",
        f"pending deletes: {st['pending_deletes']}",
    ]
    last = st.get("last_sync") or {}
    if last:
        lines.append(
            "last sync: {finished} in {duration_s}s ingested={ingested} deleted={deleted} "
            "projected={projected} corrections={corrections} errors={errors}".format(**last))
    else:
        lines.append("last sync: never")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
