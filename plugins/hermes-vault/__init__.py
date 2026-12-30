"""
hermes-vault — Persistent memory vault for Hermes.

Wraps QMD (semantic search over Obsidian vaults) and implements the
Obsidian Mind vault structure conventions as a Hermes plugin.

ARCHITECTURE:
  QMD is a Node.js CLI tool that builds a SQLite index + embeddings
  over an Obsidian vault. It provides semantic search (BM25 + vector),
  exact retrieval, and batch reads — all scoped to a named index.

  This plugin discovers the vault by looking for vault-manifest.json
  in the current directory (or a parent). It auto-installs QMD via npm
  on first use.

  The vault structure follows Obsidian Mind conventions:
    work/        — Active projects, archive, incidents, 1:1s, meetings
    brain/       — Agent's operational knowledge (North Star, memories, decisions)
    org/         — People, teams, organizational context
    perf/        — Performance tracking, brag doc, competencies
    thinking/    — Drafts, scratchpads, reasoning

THREAD SAFETY:
  QMD CLI calls are serialized via a module-level lock. This is acceptable
  since vault operations are infrequent (agent-driven, not user-driven).

DEPENDENCIES (JIT installed):
  qmd — Node.js CLI for semantic search (npm install -g @tobilu/qmd)
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _env_int(key: str, default: int) -> int:
    """Coerce an env var to int, falling back to default on garbage. Never raises."""
    try:
        return int(os.environ.get(key, str(default)))
    except (ValueError, TypeError):
        return default


# ── Config (env overridable) ─────────────────────────────────────────────
VAULT_QMD_INDEX = os.environ.get("HERMES_VAULT_QMD_INDEX", "")
VAULT_NODE_MIN = os.environ.get("HERMES_VAULT_NODE_MIN", "22.0.0")
VAULT_CLI_TIMEOUT = _env_int("HERMES_VAULT_TIMEOUT", 60)

# ── JIT dependency management ──────────────────────────────────────────────
# Hermes loads each plugin in isolation, so the sibling `_shared` package is not
# importable by default. Every other plugin in the pack puts the plugins root on
# sys.path first; without it this plugin silently degraded every dependency
# auto-install to "_shared.deps not available" — which made vault unusable even
# when a vault and QMD were present.
_shared_dir = str(Path(__file__).resolve().parent.parent)
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)

try:
    from _shared.deps import DepSpec, ensure_deps

    _VAULT_DEPS: List[DepSpec] = [
        DepSpec(
            "qmd",
            # qmd is a GLOBAL CLI, not a require-able library: `node -e
            # "require('@tobilu/qmd')"` fails even with a working install, so the
            # old check reported "not found" and re-ran a pointless global npm
            # install on every readiness pass. Probe the command itself.
            ["qmd", "--version"],
            install=["npm", "install", "-g", "@tobilu/qmd"],
            purpose="semantic search over Obsidian vault (BM25 + embeddings)",
        ),
    ]

    def _ensure_vault_deps() -> str | None:
        """Install QMD if not found. Returns error string or None on success."""
        try:
            ensure_deps("hermes-vault", _VAULT_DEPS, ask=False)
            return None
        except Exception as e:
            return str(e)

except ImportError:
    def _ensure_vault_deps() -> str | None:
        """QMD is commonly already installed globally; verify before giving up.

        Degrading here used to abort readiness outright (so a working qmd was
        never used). Only report missing deps when qmd genuinely is not runnable.
        """
        try:
            r = subprocess.run(["qmd", "--version"], capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                return None
        except Exception:
            pass
        try:
            r = subprocess.run(["node", "-e", "require.resolve('@tobilu/qmd')"],
                               capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                return None
        except Exception:
            pass
        return ("QMD is not installed and _shared.deps is unavailable to auto-install it. "
                "Install with: npm install -g @tobilu/qmd")


# ── Vault discovery ───────────────────────────────────────────────────────
_VAULT_LOCK = threading.RLock()
_CACHED_VAULT_DIR: Optional[str] = None
_CACHED_MANIFEST: Optional[Dict[str, Any]] = None
_QMD_READY = False
_QMD_ERROR: Optional[str] = None
# collection name -> known-to-QMD (negative results cached only while warm)
_COLLECTION_KNOWN: Dict[str, bool] = {}


def _to_int(raw: Any, default: int) -> int:
    """Coerce an arg to int, falling back to default on garbage. Never raises."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _find_vault(start_dir: Optional[str] = None) -> Optional[str]:
    """Locate the vault root.

    ``HERMES_VAULT_DIR`` wins when set; otherwise walk up from *start_dir*
    looking for vault-manifest.json. The env override is what ensure_ready's
    own error message has always told users to set — it was never actually
    read, so following that advice did nothing.
    """
    global _CACHED_VAULT_DIR
    if _CACHED_VAULT_DIR:
        return _CACHED_VAULT_DIR

    explicit = os.environ.get("HERMES_VAULT_DIR", "").strip()
    if explicit:
        expanded = os.path.expanduser(explicit)
        if Path(expanded).is_dir():
            _CACHED_VAULT_DIR = expanded
            return expanded
        logger.warning("HERMES_VAULT_DIR is set but not a directory: %s", expanded)

    search_dir = start_dir or os.getcwd()
    for parent in [search_dir] + list(Path(search_dir).parents):
        manifest = Path(parent) / "vault-manifest.json"
        if manifest.exists():
            _CACHED_VAULT_DIR = str(parent)
            return str(parent)
    return None


def _load_manifest(vault_dir: str) -> Optional[Dict[str, Any]]:
    """Load vault-manifest.json from the vault root."""
    global _CACHED_MANIFEST
    if _CACHED_MANIFEST:
        return _CACHED_MANIFEST

    manifest_path = Path(vault_dir) / "vault-manifest.json"
    if not manifest_path.exists():
        return None
    try:
        with open(manifest_path) as f:
            _CACHED_MANIFEST = json.load(f)
        return _CACHED_MANIFEST
    except Exception as e:
        logger.warning("vault: failed to load manifest: %s", e)
        return None


def _get_qmd_index(vault_dir: str) -> str:
    """Get the QMD index name from manifest or env var.

    NOTE: QMD's ``--index`` selects an INDEX (a separate SQLite database, created
    with ``qmd init``), not a collection. A vault's ``qmd_index`` value is almost
    always a COLLECTION name — passing it to ``--index`` selects a database that
    does not exist, and every search then returns "No results found" while exiting
    0. ``_run_qmd`` therefore scopes with ``--collection`` (see there); this helper
    is kept for compatibility and for the model-config lookup.
    """
    if VAULT_QMD_INDEX:
        return VAULT_QMD_INDEX
    manifest = _load_manifest(vault_dir)
    if manifest and "qmd_index" in manifest:
        return manifest["qmd_index"]
    return "hermes-vault"


def _collection_exists(name: str, vault_dir: str) -> bool:
    """Whether QMD knows a collection called *name* (checked once, cached)."""
    global _COLLECTION_KNOWN
    if name in _COLLECTION_KNOWN:
        return _COLLECTION_KNOWN[name]
    known = False
    try:
        r = subprocess.run(["qmd", "collection", "list"], capture_output=True,
                           text=True, timeout=30, cwd=vault_dir, env=_qmd_env())
        known = r.returncode == 0 and name in r.stdout
    except Exception:
        known = False
    _COLLECTION_KNOWN[name] = known
    return known


def _ensure_collection(name: str, vault_dir: str) -> Optional[str]:
    """Create the QMD collection for *vault_dir* if absent. Returns error string or None.

    ``qmd collection add <path> --name <name>`` registers the folder and indexes its ``**/*.md``
    files in one step, which is what every downstream ``--collection <name>`` call assumes exists.
    Idempotent: the caller checks :func:`_collection_exists` first, and a re-add of an existing
    name is a no-op in qmd.
    """
    try:
        r = subprocess.run(
            ["qmd", "collection", "add", vault_dir, "--name", name],
            capture_output=True, text=True, timeout=120, cwd=vault_dir, env=_qmd_env(),
        )
    except Exception as e:
        return f"qmd collection add failed: {e}"
    if r.returncode != 0:
        return f"qmd collection add failed: {(r.stderr or r.stdout)[:300]}"
    # Refresh the cached answer so the immediate next _run_qmd scopes with --collection.
    _COLLECTION_KNOWN[name] = True
    return None


def _ensure_qmd() -> Optional[str]:
    """Ensure QMD is installed and ready. Returns error or None."""
    global _QMD_READY, _QMD_ERROR
    if _QMD_READY:
        return None
    with _VAULT_LOCK:
        if _QMD_READY:
            return None

        # 1. Check Node.js version
        try:
            r = subprocess.run(
                ["node", "--version"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode != 0:
                _QMD_ERROR = "Node.js not found — install Node.js 22+"
                return _QMD_ERROR
            version_str = r.stdout.strip().lstrip("v")
            major = int(version_str.split(".")[0])
            if major < 22:
                _QMD_ERROR = f"Node.js 22+ required, found {r.stdout.strip()}"
                return _QMD_ERROR
        except FileNotFoundError:
            _QMD_ERROR = "Node.js not found — install Node.js 22+"
            return _QMD_ERROR

        # 2. Install deps
        deps_err = _ensure_vault_deps()
        if deps_err:
            _QMD_ERROR = deps_err
            return deps_err

        # 3. Verify QMD works
        try:
            r = subprocess.run(
                ["qmd", "--version"],
                capture_output=True, text=True, timeout=10,
            )
            if r.returncode != 0:
                _QMD_ERROR = f"qmd not working: {r.stderr[:200]}"
                return _QMD_ERROR
            _QMD_READY = True
            return None
        except Exception as e:
            _QMD_ERROR = f"qmd check failed: {e}"
            return _QMD_ERROR


def _qmd_embedder_cached() -> bool:
    """True when an embedding model is actually present in QMD's cache.

    QMD's downloader (dist/llm.js) resolves models via ``resolveModelFile`` and
    calls ``getRemoteEtag`` over the network; it does NOT honour HF_HUB_OFFLINE, so
    env flags alone cannot prevent a download. The only reliable guard is to not run
    commands that need the model in the first place.
    """
    import re as _re
    pat = _re.compile(r"(?i)embed|gemma|bge|e5|nomic|minilm")
    for d in _qmd_model_cache_dirs():
        try:
            for entry in d.iterdir():
                if entry.is_file() and entry.suffix.lower() == ".gguf" and pat.search(entry.name):
                    return True
        except Exception:
            continue
    return False


def _qmd_env() -> Dict[str, str]:
    """Environment for QMD invocations.

    Best-effort offline flags for the query-expansion path. NOTE: these do NOT stop
    an embedding-model download — QMD's own downloader ignores them (see
    ``_qmd_embedder_cached``) — so commands that would fetch an embedder are gated on
    the cache instead. Set HERMES_VAULT_ALLOW_MODEL_DOWNLOAD=1 to permit downloads.
    """
    env = dict(os.environ)
    if os.environ.get("HERMES_VAULT_ALLOW_MODEL_DOWNLOAD", "0").strip().lower() in (
            "1", "true", "yes", "on"):
        return env
    env.setdefault("HF_HUB_OFFLINE", "1")
    env.setdefault("QMD_NO_DOWNLOAD", "1")
    env.setdefault("TRANSFORMERS_OFFLINE", "1")
    return env


def _qmd_model_cache_dirs() -> List[Path]:
    """Directories QMD may keep downloaded models in."""
    dirs = []
    for base in (os.environ.get("XDG_CACHE_HOME"), str(Path.home() / ".cache")):
        if base:
            dirs.append(Path(base) / "qmd" / "models")
    return dirs


def _qmd_model_spec(name: str) -> str:
    """Read a model spec (embed/generate/rerank) from QMD's config.

    Looks in the per-index config first, then the project-local variant. Returns
    "" when unavailable. Specs look like
    ``hf:ggml-org/embeddinggemma-300M-GGUF/embeddinggemma-300M-Q8_0.gguf``.
    """
    cfg_dir = Path(os.environ.get("QMD_CONFIG_DIR")
                   or (os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "qmd")
    vault_dir = _find_vault()
    index = _get_qmd_index(vault_dir) if vault_dir else ""
    candidates = [cfg_dir / f"{index}.yml", cfg_dir / "index.yml"]
    for cfg in candidates:
        try:
            if not cfg.is_file():
                continue
            import yaml  # QMD config is YAML
            data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
            spec = str((data.get("models") or {}).get(name) or "").strip()
            if spec:
                return spec
        except Exception:
            continue
    return ""


def _qmd_hybrid_models_cached() -> bool:
    """Whether the models hybrid search needs are already downloaded.

    QMD's ``query`` needs an embedder and a reranker. When they are absent it does
    not fail fast — it STALLS trying to load/fetch them, which burned the full
    subprocess timeout on every search. Checking the cache first lets us skip a
    call we know cannot succeed, instead of waiting 60 s to discover it.

    Matching is by trailing filename rather than a reconstructed cache name, so it
    survives QMD changing its cache-naming convention.
    """
    cache_dirs = [d for d in _qmd_model_cache_dirs() if d.is_dir()]
    if not cache_dirs:
        return False
    for name in ("embed", "rerank"):
        spec = _qmd_model_spec(name)
        if not spec:
            return False
        leaf = spec.rsplit("/", 1)[-1]
        found = any(
            f.name.endswith(leaf)
            for d in cache_dirs
            for f in d.iterdir()
            if f.is_file()
        )
        if not found:
            return False
    return True


def _run_qmd(args: List[str], timeout: int = VAULT_CLI_TIMEOUT) -> Dict[str, Any]:
    """Run a QMD CLI command and return parsed JSON result."""
    err = _ensure_qmd()
    if err:
        return {"error": err}

    vault_dir = _find_vault()
    if not vault_dir:
        return {"error": "No vault found (no vault-manifest.json in current or parent directories)"}

    index = _get_qmd_index(vault_dir)
    # Scope by COLLECTION, not --index. --index selects an index *database*
    # (created by `qmd init`); the vault's identifier is a collection name, so
    # `--index hermes-vault` selected a nonexistent DB and every search silently
    # returned "No results found" with exit code 0.
    cmd = ["qmd"]
    if _collection_exists(index, vault_dir):
        cmd += ["--collection", index]
    cmd += args

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           cwd=vault_dir, env=_qmd_env())
        if r.returncode != 0:
            return {"error": f"qmd failed: {r.stderr[:500]}"}
        # Try to parse as JSON
        try:
            parsed = json.loads(r.stdout)
            # qmd 2.x prints a JSON array for `--format json`; older builds printed
            # an object with a "results" key. Normalise both shapes.
            if isinstance(parsed, list):
                return {"results": parsed}
            return parsed
        except json.JSONDecodeError:
            return {"result": r.stdout.strip()}
    except subprocess.TimeoutExpired:
        return {"error": f"qmd timed out after {timeout}s"}
    except Exception as e:
        return {"error": f"qmd error: {e}"}


# ── Vault engine ─────────────────────────────────────────────────────────
class _VaultEngine:
    """Lazy singleton wrapping QMD for vault operations.

    Thread-safe: all public methods acquire _VAULT_LOCK.
    """

    def __init__(self):
        self._ready = False
        self._error: Optional[str] = None
        self._vault_dir: Optional[str] = None
        self._qmd_index: Optional[str] = None

    def ensure_ready(self) -> Optional[str]:
        """Discover vault and ensure QMD is ready. Returns error or None."""
        if self._ready:
            return None
        with _VAULT_LOCK:
            if self._ready:
                return None

            # 1. Find vault
            vault_dir = _find_vault()
            if not vault_dir:
                self._error = "No vault found. Create a vault with vault-manifest.json or set HERMES_VAULT_DIR."
                return self._error
            self._vault_dir = vault_dir

            # 2. Get QMD index name
            self._qmd_index = _get_qmd_index(vault_dir)

            # 3. Ensure QMD installed
            err = _ensure_qmd()
            if err:
                self._error = err
                return err

            # 4. Ensure the vault is actually INDEXED. Everything downstream scopes with
            # `--collection <qmd_index>`, but nothing ever created one: the plugin assumed the
            # user had run `qmd collection add` by hand. On any fresh machine the collection was
            # therefore simply absent, so search returned "No results found" (exit 0, silent) and
            # the read tools answered "Document not found" — the vault never worked without
            # undocumented manual setup, contradicting this pack's zero-manual-steps contract.
            if not _collection_exists(self._qmd_index, vault_dir):
                err = _ensure_collection(self._qmd_index, vault_dir)
                if err:
                    self._error = err
                    return err

            self._ready = True
            return None

    def search(self, query: str, limit: int = 10) -> Dict[str, Any]:
        """Search the vault.

        Prefers QMD's hybrid query (expansion + rerank + vectors). That path needs
        the embedding + rerank models; when they are not in the local cache — and
        we deliberately do not download them — QMD fails or stalls, so fall back to
        BM25 keyword search, which needs no model at all. The result records which
        mode served it so a caller can tell the difference.
        """
        err = self.ensure_ready()
        if err:
            return {"error": err}

        with _VAULT_LOCK:
            if not _qmd_hybrid_models_cached():
                # Skip the hybrid call entirely: with the embedder/reranker absent
                # QMD stalls until the subprocess timeout, so probing it would cost
                # a full 60 s per search before the fallback below could run.
                fallback = _run_qmd(["search", query, "--format", "json"])
                fallback = fallback if isinstance(fallback, dict) else {"result": fallback}
                fallback.setdefault("mode", "keyword")
                fallback.setdefault("note", (
                    "Hybrid search unavailable (embedding/rerank models not installed and "
                    "downloads are disabled); serving BM25 keyword results."))
                fallback.setdefault("hint", (
                    "Set HERMES_VAULT_ALLOW_MODEL_DOWNLOAD=1 to let QMD download its "
                    "embedding/rerank models and enable hybrid search."))
                return fallback

            result = _run_qmd(["query", query, "--limit", str(limit), "--format", "json"])
            failed = "error" in result or not result.get("results")
            if not failed:
                result.setdefault("mode", "hybrid")
                return result

            fallback = _run_qmd(["search", query, "--format", "json"])
            if "error" in fallback and "error" in result:
                # Report the original (richer) failure, and say what was tried.
                return {
                    "error": result["error"],
                    "tried": ["query (hybrid)", "search (BM25)"],
                    "hint": ("Set HERMES_VAULT_ALLOW_MODEL_DOWNLOAD=1 to let QMD "
                             "download its embedding/rerank models and enable hybrid search."),
                }
            fallback = fallback if isinstance(fallback, dict) else {"result": fallback}
            fallback.setdefault("mode", "keyword")
            fallback.setdefault("note", (
                "Hybrid search unavailable (embedding/rerank models not installed and "
                "downloads are disabled); serving BM25 keyword results."))
            return fallback

    def get(self, title: str) -> Dict[str, Any]:
        """Get a specific note by title."""
        err = self.ensure_ready()
        if err:
            return {"error": err}

        with _VAULT_LOCK:
            result = _run_qmd(["get", title])
            return result

    def multi_get(self, titles: List[str]) -> Dict[str, Any]:
        """Get multiple notes by title."""
        err = self.ensure_ready()
        if err:
            return {"error": err}

        with _VAULT_LOCK:
            result = _run_qmd(["multi-get"] + titles)
            return result

    def reindex(self) -> Dict[str, Any]:
        """Force reindex of the vault.

        ``qmd embed`` needs an embedding model, and QMD downloads one when its cache
        is empty — ignoring HF_HUB_OFFLINE (see ``_qmd_embedder_cached``). Running it
        blind re-downloaded 333 MB during a coverage probe, against an explicit
        no-download policy. So: refresh the document index (``update``, no model
        needed) always, and only run ``embed`` when an embedder is already cached or
        downloads are allowed.
        """
        err = self.ensure_ready()
        if err:
            return {"error": err}

        allow_download = os.environ.get(
            "HERMES_VAULT_ALLOW_MODEL_DOWNLOAD", "0").strip().lower() in ("1", "true", "yes", "on")

        with _VAULT_LOCK:
            update = _run_qmd(["update"])
            if "error" in update:
                return update
            if not allow_download and not _qmd_embedder_cached():
                # Do not run `qmd embed`: it would fetch an embedding model.
                return {
                    "result": "index updated",
                    "mode": "keyword",
                    "embedded": False,
                    "note": ("Skipped vector embedding: no embedding model is cached and "
                             "model downloads are disabled. Keyword (BM25) search is "
                             "active. Set HERMES_VAULT_ALLOW_MODEL_DOWNLOAD=1 to embed."),
                }
            embed = _run_qmd(["embed"])
            return embed

    def status(self) -> Dict[str, Any]:
        """Return plugin and vault status.

        Probes rather than reporting stale flags. This previously read
        ``self._ready`` without ever attempting discovery, so a fresh session
        answered "not ready" with a null vault_dir even when a perfectly good
        vault sat in the working directory — the answer only became true after
        some *other* vault tool happened to run first.
        """
        err = self.ensure_ready()
        result: Dict[str, Any] = {
            "ready": self._ready,
            "vault_dir": self._vault_dir,
            "qmd_index": self._qmd_index,
        }
        if err or self._error:
            result["error"] = err or self._error
        result["hindsight_bridge"] = _bridge_status()
        return result

    def standup(self) -> str:
        """Generate a morning standup briefing from vault context."""
        err = self.ensure_ready()
        if err:
            return f"Vault not ready: {err}"

        vault_dir = self._vault_dir
        assert vault_dir is not None

        parts: List[str] = []

        # 1. North Star
        ns_path = Path(vault_dir) / "brain" / "North Star.md"
        if ns_path.exists():
            content = ns_path.read_text()[:1000]
            parts.append(f"## North Star\n{content}")

        # 2. Active work
        active_dir = Path(vault_dir) / "work" / "active"
        if active_dir.is_dir():
            notes = sorted(active_dir.glob("*.md"))
            if notes:
                parts.append("## Active Projects")
                for n in notes:
                    parts.append(f"- {n.stem}")

        # 3. Recent memories
        memories_path = Path(vault_dir) / "brain" / "Memories.md"
        if memories_path.exists():
            content = memories_path.read_text()[:500]
            parts.append(f"## Recent Memories\n{content}")

        # 4. Open tasks (from QMD)
        tasks = self.search("open tasks action items", limit=5)
        if "error" not in tasks:
            parts.append(f"## Open Tasks\n{json.dumps(tasks, indent=2)[:500]}")

        return "\n\n".join(parts)


_engine = _VaultEngine()


# ── Hindsight bridge wiring ─────────────────────────────────────────────────
# The vault <-> Hindsight bridge lives in hermes-ultimate-coding/tools (installed
# to ~/.hermes/bin). Hindsight is the memory provider; this plugin only kicks a
# background sync at session start and reports the bridge's state in vault_status.
_BRIDGE_STATE_DIR = Path(
    os.environ.get("VAULT_HINDSIGHT_STATE_DIR", "~/.hermes/state/vault-hindsight-bridge")
).expanduser()
_BRIDGE_AUTOSYNC = os.environ.get("HERMES_VAULT_BRIDGE_AUTOSYNC", "1").strip().lower() not in (
    "0", "false", "no", "off")
_BRIDGE_MIN_INTERVAL_SECONDS = _env_int("HERMES_VAULT_BRIDGE_MIN_INTERVAL", 20)


def _bridge_script() -> Optional[str]:
    """Locate the bridge script; env override wins, then install dir, then repo."""
    cands = []
    explicit = os.environ.get("HERMES_VAULT_BRIDGE_SCRIPT", "").strip()
    if explicit:
        cands.append(Path(explicit).expanduser())
    cands.append(Path("~/.hermes/bin/vault_hindsight_bridge.py").expanduser())
    cands.append(Path("~/hermes-ultimate-coding/tools/vault_hindsight_bridge.py").expanduser())
    for p in cands:
        if p.is_file():
            return str(p)
    return None


def _bridge_status() -> Dict[str, Any]:
    """Compact bridge snapshot from the state dir; never raises, never hits the network."""
    path = _BRIDGE_STATE_DIR / "status.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"present": False, "state_dir": str(_BRIDGE_STATE_DIR)}
    if not isinstance(data, dict):
        return {"present": False, "state_dir": str(_BRIDGE_STATE_DIR)}
    last = data.get("last_sync") if isinstance(data.get("last_sync"), dict) else None
    return {
        "present": True,
        "bank": data.get("bank"),
        "vault_dir": data.get("vault_dir"),
        "hindsight_healthy": data.get("hindsight_healthy"),
        "notes": data.get("notes"),
        "generated_files": (data.get("generated") or {}).get("files"),
        "corrections_total": (data.get("corrections") or {}).get("total"),
        "pending_deletes": data.get("pending_deletes"),
        "last_sync": last,
    }


def _bridge_recently_synced() -> bool:
    """True when the last sync finished within the debounce window."""
    try:
        data = json.loads((_BRIDGE_STATE_DIR / "status.json").read_text(encoding="utf-8"))
        last = (data or {}).get("last_sync") or {}
        finished = last.get("finished")
        if not finished:
            return False
        import datetime as _dt
        when = _dt.datetime.fromisoformat(str(finished))
        now = _dt.datetime.now(when.tzinfo)
        return (now - when).total_seconds() < _BRIDGE_MIN_INTERVAL_SECONDS
    except Exception:
        return False


def _on_session_start(**kwargs: Any) -> None:
    """Spawn one detached bridge sync at session start; never blocks the session."""
    try:
        if not _BRIDGE_AUTOSYNC:
            return
        script = _bridge_script()
        if not script:
            return
        if _bridge_recently_synced():
            return
        argv = [sys.executable, script, "sync", "--quiet"]
        vault_dir = getattr(_engine, "_vault_dir", None)
        if vault_dir:
            argv += ["--vault", str(vault_dir)]
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        logger.info("vault bridge: session-start sync spawned")
    except Exception as exc:  # never break session start
        logger.debug("vault bridge: session-start sync skipped: %s", exc)


# ── Tool handlers ───────────────────────────────────────────────────────────
def _handle_vault_search(args: dict, **kwargs: Any) -> str:
    """Semantic search across the Obsidian vault."""
    try:
        query = args.get("query", "")
        if not query:
            return json.dumps({"error": "query is required"})

        limit = max(1, min(_to_int(args.get("limit", 10), 10), 50))
        result = _engine.search(query=query, limit=limit)
        return json.dumps(result, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_vault_get(args: dict, **kwargs: Any) -> str:
    """Get a specific note by title."""
    try:
        title = args.get("title", "")
        if not title:
            return json.dumps({"error": "title is required"})

        result = _engine.get(title=title)
        return json.dumps(result, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_vault_multi_get(args: dict, **kwargs: Any) -> str:
    """Get multiple notes by title."""
    try:
        titles = args.get("titles", [])
        if not titles:
            return json.dumps({"error": "titles is required"})

        result = _engine.multi_get(titles=titles)
        return json.dumps(result, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_vault_reindex(args: dict, **kwargs: Any) -> str:
    """Force reindex of the vault."""
    try:
        result = _engine.reindex()
        return json.dumps(result, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_vault_status(args: dict, **kwargs: Any) -> str:
    """Check vault engine status."""
    try:
        return json.dumps(_engine.status(), default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_vault_standup(args: dict, **kwargs: Any) -> str:
    """Generate a morning standup briefing from vault context."""
    try:
        result = _engine.standup()
        return json.dumps({"briefing": result}, default=str)
    except Exception as e:
        return json.dumps({"error": str(e)})


# ── Slash command handler ──────────────────────────────────────────────────
def _cmd_vault(raw_args: str) -> str:
    """Handle /vault slash command."""
    try:
        parts = raw_args.strip().split(maxsplit=2)
        if not parts:
            return (
                "Usage: /vault search <query> [options]\n"
                "       /vault get <title>\n"
                "       /vault multi-get <title1> <title2> ...\n"
                "       /vault reindex\n"
                "       /vault status\n"
                "       /vault standup\n"
            )

        subcmd = parts[0].lower()
        if subcmd == "status":
            return json.dumps(_engine.status(), default=str, indent=2)
        elif subcmd == "reindex":
            return json.dumps(_engine.reindex(), default=str, indent=2)
        elif subcmd == "standup":
            result = _engine.standup()
            return result
        elif subcmd == "search":
            query = parts[1] if len(parts) > 1 else ""
            if not query:
                return "Usage: /vault search <query>"
            limit = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 10
            result = _engine.search(query=query, limit=limit)
            return json.dumps(result, default=str, indent=2)
        elif subcmd == "get":
            title = parts[1] if len(parts) > 1 else ""
            if not title:
                return "Usage: /vault get <title>"
            result = _engine.get(title=title)
            return json.dumps(result, default=str, indent=2)
        elif subcmd == "multi-get":
            titles = parts[1:] if len(parts) > 1 else []
            if not titles:
                return "Usage: /vault multi-get <title1> <title2> ..."
            result = _engine.multi_get(titles=titles)
            return json.dumps(result, default=str, indent=2)
        else:
            return f"Unknown subcommand: {subcmd}"
    except Exception as e:
        return f"Error: {e}"


# ── Plugin entry point ─────────────────────────────────────────────────────
def register(ctx: Any) -> Dict[str, Any]:
    """Register the hermes-vault plugin."""
    logger.info("Registering hermes-vault plugin")

    # Register tools
    ctx.register_tool(
        name="vault_search",
        toolset="vault",
        schema={
            "name": "vault_search",
            "description": "Semantic search across the Obsidian vault. Finds notes by meaning, not just keywords. Uses QMD (BM25 + embeddings). Best for: finding decisions, memories, or context when you don't know the exact filename.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Natural language search query",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum results to return (1-50)",
                        "default": 10,
                    },
                },
                "required": ["query"],
            },
        },
        handler=_handle_vault_search,
    )

    ctx.register_tool(
        name="vault_get",
        toolset="vault",
        schema={
            "name": "vault_get",
            "description": "Get a specific note from the vault by title. Returns full note content with frontmatter.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Note title (without .md extension)",
                    },
                },
                "required": ["title"],
            },
        },
        handler=_handle_vault_get,
    )

    ctx.register_tool(
        name="vault_multi_get",
        toolset="vault",
        schema={
            "name": "vault_multi_get",
            "description": "Get multiple notes from the vault by title. More efficient than calling vault_get repeatedly.",
            "parameters": {
                "type": "object",
                "properties": {
                    "titles": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of note titles to retrieve",
                    },
                },
                "required": ["titles"],
            },
        },
        handler=_handle_vault_multi_get,
    )

    ctx.register_tool(
        name="vault_reindex",
        toolset="vault",
        schema={
            "name": "vault_reindex",
            "description": "Force reindex of the vault. Updates the QMD index and re-embeds all notes. Run after bulk edits or new notes.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
        handler=_handle_vault_reindex,
    )

    ctx.register_tool(
        name="vault_status",
        toolset="vault",
        schema={
            "name": "vault_status",
            "description": "Check vault engine status: ready state, vault directory, QMD index name, and any initialization errors.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
        handler=_handle_vault_status,
    )

    ctx.register_tool(
        name="vault_standup",
        toolset="vault",
        schema={
            "name": "vault_standup",
            "description": "Generate a morning standup briefing from vault context. Reads North Star, active projects, recent memories, and open tasks.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
        handler=_handle_vault_standup,
    )

    # Register the session-start hook that keeps the vault and the Hindsight
    # bank in sync (detached subprocess; see tools/vault_hindsight_bridge.py).
    try:
        if hasattr(ctx, "register_hook"):
            ctx.register_hook("on_session_start", _on_session_start)
    except Exception as exc:
        logger.debug("hermes-vault: on_session_start hook not registered: %s", exc)

    # Register slash command
    ctx.register_command(
        name="vault",
        description=(
            "Vault commands for persistent memory. "
            "Subcommands: search <query>, get <title>, multi-get <t1> <t2>..., "
            "reindex, status, standup"
        ),
        handler=_cmd_vault,
    )

    logger.info("hermes-vault: registered 6 tools + 1 command")
    return {"name": "hermes-vault", "version": "1.0.0"}