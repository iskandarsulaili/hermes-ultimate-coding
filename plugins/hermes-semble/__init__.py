"""hermes-semble - Code search for Hermes via Semble.

Hybrid BM25 + semantic (Model2Vec) code search with tree-sitter AST chunking.
Uses ~98% fewer tokens than grep+read by returning only relevant code snippets.

AUTO FEATURES (v1.1.0):
  - Auto-indexes project on session start (no manual command needed)
  - Auto-reindexes when source files change (after 10s debounce)
  - Uses runtime cwd so 'cd' mid-session is respected

DESIGN: Semble and grep complement each other:
  - Semble: semantic/concept search - "how is auth handled?", "find UserService"
    Best for: conceptual questions, unknown filenames, cross-file patterns
  - grep: exact pattern/regex search - "grep -rn 'DEBUG_LOG' src/", regex patterns
    Best for: exact strings, error messages, counting, compound grep
  - read: full file context - already provided via Hermes read_file tool

Use them together. Semble narrows down what to look at; grep finds exact occurrences;
read gets full context.

Five tools:
  1. semble_search - natural-language or symbol code search across the repo
  2. semble_find_related - discover code similar to a known location
  3. semble_stats - index statistics (files, chunks, languages)
  4. semble_reindex - force reindex after file changes
  5. semble_status - check engine availability and cache state

Survives Hermes updates by living entirely in ~/.hermes/plugins/.
Requires `semble` package installed (pip install semble).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional

# Ensure _shared package is discoverable (Hermes loads plugins in isolation)
_shared_dir = str(Path(__file__).resolve().parent.parent)
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)

from _shared.deps import DepSpec, ensure_deps

# ── one project resolver for every code-intelligence tool (see _shared/project.py)
try:
    from _shared.project import resolve_project, ProjectResolutionError
except ImportError:  # degraded, never fatal
    ProjectResolutionError = ValueError  # type: ignore[assignment,misc]

    def resolve_project(named=None, **kw):  # type: ignore[misc]
        return os.path.abspath(named or os.getcwd())


logger = logging.getLogger("hermes-semble")

# ---------------------------------------------------------------------------
# JIT dependency management
# ---------------------------------------------------------------------------
_SEMBLE_DEPS = [
    DepSpec(
        "semble",
        [sys.executable, "-c", "import semble"],
        install=[sys.executable, "-m", "pip", "install", "semble"],
        purpose="semantic code search (BM25 + Model2Vec)",
    ),
    DepSpec(
        "tree_sitter_language_pack",
        [sys.executable, "-c", "from tree_sitter_language_pack import DownloadError"],
        install=[sys.executable, "-m", "pip", "install", "tree-sitter-language-pack>=1.0,<1.8.0"],
        purpose="tree-sitter language pack (semble dependency, pinned for DownloadError compat)",
    ),
]

# Install dep BEFORE the module-level import attempt — otherwise the
# try/except ImportError below runs first and _SEMBLE_AVAILABLE stays
# False for the entire session.
ensure_deps("hermes-semble", _SEMBLE_DEPS, ask=False)

# =============================================================================
# Lazy singleton Semble engine — wraps Semble's async cache for synchronous use
# =============================================================================

_SEMBLE_AVAILABLE = False
_SEMBLE_IMPORT_ERROR: Optional[str] = None

try:
    from semble import SembleIndex
    from semble.cache import find_index_from_cache_folder, save_index_to_cache
    from semble.cache import resolve_cache_folder as _semble_resolve_cache_folder
    from semble.cache import cache_key as _semble_cache_key
    from semble.index.dense import load_model
    from semble.utils import resolve_chunk

    # ``clear_cache`` existed in older Semble releases and was removed in 0.6
    # (cache invalidation is now keyed by ``resolve_cache_folder()/cache_key()``).
    # Importing it unconditionally made the WHOLE module fail on 0.6+, so the
    # plugin reported "semble not installed" and every tool silently degraded.
    # Detect it, and fall back to removing the per-path cache directory.
    try:
        from semble.cache import clear_cache as _semble_clear_cache
    except ImportError:
        _semble_clear_cache = None

    def _clear_semble_cache(cache_key: str) -> None:
        """Best-effort removal of Semble's on-disk cache for *cache_key*."""
        if _semble_clear_cache is not None:
            _semble_clear_cache(cache_key)
            return
        import shutil

        cache_dir = _semble_resolve_cache_folder() / _semble_cache_key(cache_key)
        shutil.rmtree(cache_dir, ignore_errors=True)

    _SEMBLE_AVAILABLE = True
except ImportError as e:
    _SEMBLE_AVAILABLE = False
    _SEMBLE_IMPORT_ERROR = f"semble not installed (pip install semble): {e}"
except Exception as e:
    _SEMBLE_AVAILABLE = False
    _SEMBLE_IMPORT_ERROR = f"semble import error: {e}"


# =============================================================================
# Configuration from environment
# =============================================================================


def _env_str(key: str, default: str) -> str:
    return os.environ.get(key, default)


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, str(default)))
    except (ValueError, TypeError):
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key, str(default)))
    except (ValueError, TypeError):
        return default


_CACHE_MAX_SIZE = _env_int("HERMES_SEMBLE_CACHE_SIZE", 10)
_DEFAULT_TOP_K = _env_int("HERMES_SEMBLE_TOP_K", 5)
_DEFAULT_MAX_SNIPPET_LINES = _env_int("HERMES_SEMBLE_SNIPPET_LINES", 10)
_INDEX_TIMEOUT = _env_float("HERMES_SEMBLE_INDEX_TIMEOUT", 120.0)  # max seconds to wait for indexing

_ABORT_CAPABLE: Optional[bool] = None

# Pre-flight guard: refuse to START an index on an absurdly large tree. This is
# the only reliable way to avoid an orphaned build thread on a Semble build
# without a should_abort hook (see _from_path_accepts_abort): the work is never
# started, so there is nothing to abandon. Counted with a plain scandir walk
# (no per-directory gitignore parsing) and capped, so the check itself is fast
# and cannot hang.
# Pre-flight guard: refuse to START an index whose walk will certainly exceed
# _INDEX_TIMEOUT, because on a Semble build without a should_abort hook a running
# build cannot be recalled — it leaves an orphan thread and a repeated call stacks
# another.
#
# The threshold is CALIBRATED FROM MEASUREMENT, not chosen. _count_indexable_files
# applies this plugin's own ignore rules (dot-dirs, node_modules, venv, ...) and is
# therefore NOT the same number Semble reports — it under-counts badly on trees
# full of dot-directories. Measured on this machine:
#     hermes-ultimate-coding :   71 counted → indexed in 0.3s      (fine)
#     ~/.hermes/hermes-agent : 12,329 counted → FAILED at 144s
#                              (Semble itself reported ~99,299 files: 8x more)
# Thresholds from measurement (all-files, see _count_walkable_files). The default
# index budget is 120s, and the results are NOISY — cost is not a clean function of
# file count, so no threshold separates perfectly:
#      8,528 files -> OK    9.1s
#     67,168 files -> OK    4.4s
#     97,573 files -> FAILED 144s     <- grey zone
#    116,162 files -> OK  100.5s      <- works, but uses 84% of the budget
#    251,378 files -> FAILED 246s
# A tree can therefore succeed at 116k and fail at 97k. Since the installed Semble
# has NO should_abort hook, a build that overruns cannot be recalled — it leaves an
# orphan thread — so the guard only HARD-REFUSES what no measurement has ever got
# through, and WARNS in the grey zone rather than refusing a tree that may work.
_MAX_WALKABLE_FILES = _env_int("HERMES_SEMBLE_MAX_FILES", 150000)
_WARN_WALKABLE_FILES = _env_int("HERMES_SEMBLE_WARN_FILES", 90000)
_PREFLIGHT_SCAN_CAP = _MAX_WALKABLE_FILES + 10000

_DEFAULT_IGNORED_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv",
    ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", ".semble",
    ".next", "dist", "build", ".eggs",
})


def _count_walkable_files(root: str, cap: int) -> int:
    """Files Semble's own walker would visit under *root*, counted up to *cap*.

    Deliberately does NOT filter by source extension and does NOT apply this
    plugin's ignore list, because Semble's walker does neither. Counting the same
    population is what makes the number predictive (measured):

        tree                        all-files   Semble's own report   outcome
        rathena-AI-world              251,378            ~256,131     FAILED 246s
        ~/.hermes/hermes-agent         97,573             ~99,299     FAILED 144s
        PerhapsAnotherWay-server      116,162                    -     FAILED >104s
        /srv/fluxcp                    67,168                    -     OK      4.4s
        raw-mobile-client               8,528                    -     OK      9.1s

    agreement with Semble's own figure is within ~2%, so this is a faithful proxy.
    A source-extension count is NOT usable as the guard: /srv/fluxcp has 4,251
    source files and indexes in 4.4s, while PerhapsAnotherWay-server has FEWER
    (4,157) and does not finish — the two counts are inverted relative to cost.
    """
    import os as _os
    n = 0
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with _os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name == ".git":
                                continue
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            n += 1
                            if n >= cap:
                                return n
                    except OSError:
                        continue
        except OSError:
            continue
    return n


def _count_indexable_files(root: str, cap: int) -> int:
    """Source-extension subset of :func:`_count_walkable_files` (informational).

    Answers "how much code is here". The pre-flight guard uses the unfiltered
    count instead — see :func:`_count_walkable_files` for the measurements that
    show why the source subset is not predictive of indexing cost.
    """
    import os as _os
    exts = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs",
            ".java", ".kt", ".kts", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs",
            ".rb", ".php", ".lua", ".sh", ".bash", ".sql", ".yml", ".yaml",
            ".toml", ".swift", ".scala", ".ex", ".exs", ".rs", ".md"}
    n = 0
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            with _os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name in _DEFAULT_IGNORED_DIRS or e.name.startswith("."):
                                continue
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            _d, _b, ext = e.name.rpartition(".")
                            if _b and ("." + ext.lower()) in exts:
                                n += 1
                                if n >= cap:
                                    return n
                    except OSError:
                        continue
        except OSError:
            continue
    return n


def _from_path_accepts_abort() -> bool:
    """Whether the installed Semble's ``from_path`` takes a ``should_abort`` hook.

    Probed once and cached: passing an unsupported kwarg would raise TypeError and
    fail every index, so the capability is detected rather than assumed.
    """
    global _ABORT_CAPABLE
    if _ABORT_CAPABLE is None:
        try:
            import inspect as _inspect
            params = _inspect.signature(SembleIndex.from_path).parameters
            _ABORT_CAPABLE = "should_abort" in params or any(
                p.kind == _inspect.Parameter.VAR_KEYWORD for p in params.values())
        except Exception:
            _ABORT_CAPABLE = False
    return _ABORT_CAPABLE


class _SembleEngine:
    """Lazy singleton that manages the Semble index cache for Hermes.

    Wraps Semble's async ``_IndexCache`` with synchronous methods suitable for
    Hermes tool handlers.  The embedding model is loaded on first use.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._model_lock = threading.Lock()  # separate lock for model loading (faster than RLock)
        self._model_path: Optional[str] = None
        self._model_error: Optional[BaseException] = None
        self._model_loaded = False
        self._indexes: OrderedDict[str, Any] = OrderedDict()  # LRU-ordered cache (move_to_end on access)

    def _ensure_model(self) -> str:
        """Load the embedding model once (thread-safe).

        Uses its own lock so it's safe to call from outside get_index's lock.
        load_model() is idempotent (caches internally), but we still guard
        against redundant calls with a dedicated lock.
        """
        if self._model_loaded:
            if self._model_error:
                raise RuntimeError(f"Embedding model failed to load: {self._model_error}")
            assert self._model_path is not None
            return self._model_path

        with self._model_lock:
            # Double-check under lock
            if self._model_loaded:
                if self._model_error:
                    raise RuntimeError(f"Embedding model failed to load: {self._model_error}")
                assert self._model_path is not None
                return self._model_path

            try:
                # load_model returns (model, model_path) tuple
                _, self._model_path = load_model()
                self._model_loaded = True
                logger.info("Embedding model loaded: %s", self._model_path)
            except Exception as e:
                self._model_error = e
                self._model_loaded = True
                raise RuntimeError(f"Failed to load embedding model: {e}")
            return self._model_path

    def _evict_lru(self) -> None:
        """Evict the oldest index if at capacity (caller must hold lock)."""
        while len(self._indexes) >= _CACHE_MAX_SIZE:
            oldest_key, _ = self._indexes.popitem(last=False)
            logger.info("Evicted cache entry: %s", oldest_key)

    def _touch(self, cache_key: str) -> None:
        """Mark a cache key as recently used (caller must hold lock)."""
        self._indexes.move_to_end(cache_key)

    def get_index(self, path: str) -> Any:
        """Get or build an index for a local directory (thread-safe).

        Returns the SembleIndex for *path*, building and caching it on first access.
        Cached indexes are evicted LRU when ``_CACHE_MAX_SIZE`` is exceeded.
        Indexing is wrapped with a timeout to prevent hangs on very large repos.
        Model loading happens outside the lock so it doesn't block other cache lookups.
        The main lock is released during the build wait so concurrent operations
        (searches on already-cached repos, status checks) are not blocked.
        """
        cache_key = str(Path(path).resolve())

        with self._lock:
            # Fast path: cached and fresh
            cached = self._indexes.get(cache_key)
            if cached is not None:
                self._touch(cache_key)
                return cached

        # Ensure model is loaded (outside lock — model download can take 4-30s)
        model_path = self._ensure_model()

        # Pre-flight: refuse to start an index we cannot finish. On a Semble build
        # without a should_abort hook there is no way to recall a running build, so
        # starting one we will abandon leaves an orphan thread walking a huge tree
        # (and a repeated call stacks another). Cheap bounded count; a normal
        # project is well under the cap so this costs milliseconds.
        _n_files = _count_walkable_files(cache_key, _PREFLIGHT_SCAN_CAP)
        if _MAX_WALKABLE_FILES > _n_files >= _WARN_WALKABLE_FILES:
            # Grey zone: measured both ways, so do not refuse — tell the caller.
            logger.warning(
                "Indexing %s (%d files) may exceed the %.0fs index budget; "
                "results vary by content. Raise HERMES_SEMBLE_INDEX_TIMEOUT if it "
                "is abandoned.",
                cache_key, _n_files, _INDEX_TIMEOUT,
            )
        if _n_files >= _MAX_WALKABLE_FILES:
            raise ValueError(
                f"Refusing to index {cache_key}: it holds at least {_n_files} "
                f"files, which will not finish inside the {_INDEX_TIMEOUT:.0f}s "
                "index budget. Index a PROJECT directory rather than a home, "
                "vendor or build tree. If this really is one big project, raise "
                "HERMES_SEMBLE_MAX_FILES and HERMES_SEMBLE_INDEX_TIMEOUT "
                "together, or add a .sembleignore."
            )

        with self._lock:
            # Double-check under lock after model load
            cached = self._indexes.get(cache_key)
            if cached is not None:
                self._touch(cache_key)
                return cached

            self._evict_lru()

            logger.info("Indexing: %s", path)
            # Build in a daemon thread so we can enforce a timeout.
            result: List[Any] = []
            error: List[Exception] = []
            # Set when the caller gives up. The walk checks this so an abandoned
            # build STOPS instead of burning a core to completion with its result
            # thrown away — previously every timeout left an orphan thread walking
            # the whole tree, and a repeated call stacked another one.
            abandoned = threading.Event()

            def _build() -> None:
                try:
                    index = SembleIndex.from_path(path, model_path=model_path,
                                                  **({"should_abort": abandoned.is_set}
                                                     if _from_path_accepts_abort()
                                                     else {}))
                    if not abandoned.is_set():
                        result.append(index)
                except Exception as e:
                    error.append(e)

            t = threading.Thread(target=_build, daemon=True)
            t.start()

        # Release the lock WHILE waiting for the build to complete.
        # This prevents blocking concurrent searches on OTHER cached repos.
        # A second thread may also start building the same path during this
        # window — the result is redundant work, not data corruption.
        t.join(timeout=_INDEX_TIMEOUT)

        if error:
            raise error[0]
        if not result:
            # Signal the build to stop walking before we discard it, so a timeout
            # does not leave a thread burning CPU on a tree we already gave up on.
            abandoned.set()
            from pathlib import Path as _Path
            try:
                _n = sum(1 for _ in _Path(path).rglob("*") if _.is_file())
            except Exception:
                _n = -1
            raise TimeoutError(
                f"Indexing timed out after {_INDEX_TIMEOUT}s for {path}. "
                + (f"That tree holds ~{_n} files; " if _n >= 0 else "")
                + "Point semble at a PROJECT directory (or a git repo), not a home "
                  "directory — a home tree drags in SDKs, caches and vendored "
                  "dependencies that are not code. Alternatively raise "
                  "HERMES_SEMBLE_INDEX_TIMEOUT, or add a .sembleignore."
            )

        index = result[0]

        with self._lock:
            self._indexes[cache_key] = index
            try:
                save_index_to_cache(index, cache_key)
            except Exception:
                pass

        logger.info(
            "Indexed %s: %d files, %d chunks",
            path,
            index.stats.indexed_files,
            index.stats.total_chunks,
        )
        return index

    def search(
        self,
        path: str,
        query: str,
        top_k: int = _DEFAULT_TOP_K,
        max_snippet_lines: int | None = _DEFAULT_MAX_SNIPPET_LINES,
        filter_languages: Optional[List[str]] = None,
        filter_paths: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Search a local directory and return structured results."""
        index = self.get_index(path)
        results = index.search(
            query,
            top_k=top_k,
            max_snippet_lines=max_snippet_lines,
            filter_languages=filter_languages,
            filter_paths=filter_paths,
        )
        output = []
        for r in results:
            output.append({
                "file_path": r.chunk.file_path,
                "start_line": r.chunk.start_line,
                "end_line": r.chunk.end_line,
                "language": r.chunk.language,
                "score": round(r.score, 4),
                "snippet": r.chunk.content[:500] if max_snippet_lines != 0 else "",
            })
        return output

    def find_related(
        self,
        path: str,
        file_path: str,
        line: int,
        top_k: int = _DEFAULT_TOP_K,
        max_snippet_lines: int | None = _DEFAULT_MAX_SNIPPET_LINES,
        filter_languages: Optional[List[str]] = None,
        filter_paths: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Find code similar to a known location."""
        index = self.get_index(path)
        chunk = resolve_chunk(index.chunks, file_path, line)
        if chunk is None:
            return [{"error": f"No chunk found at {file_path}:{line}"}]
        results = index.find_related(chunk, top_k=top_k, max_snippet_lines=max_snippet_lines)
        output = []
        for r in results:
            if filter_languages and r.chunk.language not in filter_languages:
                continue
            if filter_paths and not any(fp in r.chunk.file_path for fp in filter_paths):
                continue
            output.append({
                "file_path": r.chunk.file_path,
                "start_line": r.chunk.start_line,
                "end_line": r.chunk.end_line,
                "language": r.chunk.language,
                "score": round(r.score, 4),
                "snippet": r.chunk.content[:500] if max_snippet_lines != 0 else "",
            })
        return output

    def stats(self, path: str) -> Dict[str, Any]:
        """Return index statistics for a local directory."""
        index = self.get_index(path)
        s = index.stats
        return {
            "indexed_files": s.indexed_files,
            "total_chunks": s.total_chunks,
            "languages": dict(s.languages),
        }

    def reindex(self, path: str) -> Dict[str, Any]:
        """Force reindex — evicts cache and rebuilds."""
        cache_key = str(Path(path).resolve())

        # Ensure model is loaded FIRST (outside lock) — this can take 4-30s on
        # first call and must not block concurrent searches.
        self._ensure_model()

        # Clear disk cache (best-effort, safe outside lock)
        try:
            _clear_semble_cache(cache_key)
        except Exception:
            pass

        # Evict in-memory cache under lock, then rebuild via get_index() which
        # releases the lock during the build.  This prevents blocking concurrent
        # searches on other cached repos during a potentially slow rebuild.
        with self._lock:
            self._indexes.pop(cache_key, None)

        # stats() → get_index() handles locking, timeout, and disk-cache save
        return self.stats(path)

    def cached_repos(self) -> List[str]:
        """Return list of all cached repo paths (thread-safe)."""
        with self._lock:
            return list(self._indexes.keys())

    def available(self) -> bool:
        """Return True if Semble is importable."""
        return _SEMBLE_AVAILABLE

    def status(self) -> Dict[str, Any]:
        """Return engine status (thread-safe)."""
        with self._lock:
            return {
                "available": _SEMBLE_AVAILABLE,
                "model_loaded": self._model_loaded,
                "cached_indexes": len(self._indexes),
                "max_cache_size": _CACHE_MAX_SIZE,
                "cached_repos": list(self._indexes.keys()),
                "import_error": _SEMBLE_IMPORT_ERROR,
            }

    def import_error(self) -> Optional[str]:
        """Return the import error message if Semble is not available."""
        return _SEMBLE_IMPORT_ERROR


# Module-level singleton
_engine = _SembleEngine()


# =============================================================================
# Auto-index lifecycle hooks
# =============================================================================

_auto_indexed: set[str] = set()  # set of project dirs that have been auto-indexed
_auto_index_lock = threading.Lock()
_indexing_in_progress: set[str] = set()  # dirs currently being indexed by a background thread
_indexing_in_progress_lock = threading.Lock()

# Debounced auto-reindex after file writes
_reindex_debounce_timers: dict[str, threading.Timer] = {}  # repo_root -> Timer
_reindex_debounce_lock = threading.Lock()
_REINDEX_DEBOUNCE_S = 10.0  # seconds to wait after last write before reindexing
_REINDEX_SNIPPET_EXTENSIONS = frozenset({
    # Programming languages
    ".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".kts", ".ktm", ".scala", ".sc",
    ".swift", ".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx",
    ".rb", ".ruby", ".rabl", ".erb",
    ".php", ".phtml", ".php3", ".php4", ".php5",
    ".pl", ".pm", ".t", ".pod",
    ".lua", ".luau",
    ".hs", ".lhs", ".hsc",
    ".erl", ".hrl", ".escript",
    ".ex", ".exs",
    ".jl", ".r", ".R", ".rmd", ".Rmd",
    ".m", ".cs", ".csx",
    ".vue", ".svelte", ".astro",
    # Web / Styles
    ".css", ".scss", ".less", ".html", ".htm", ".xhtml", ".svg",
    # Data / Config
    ".json", ".jsonc", ".yaml", ".yml", ".toml", ".xml", ".xsd", ".xsl", ".xslt",
    ".plist", ".proto", ".prisma", ".graphql", ".gql", ".graphqls",
    ".sql", ".pgsql", ".psql", ".mysql", ".tsql", ".plsql",
    ".sqlite", ".sqlite3", ".db",
    ".hcl", ".tf", ".tfvars", ".nix",
    # Docs
    ".md", ".mdx", ".markdown", ".rst", ".tex", ".sty", ".cls", ".bib", ".bbl",
    # Shell / Scripts
    ".sh", ".bash", ".zsh",
    # Makefiles
    "CMakeLists.txt", ".cmake", "Makefile", "makefile", "GNUmakefile", ".mk",
    # PowerShell
    ".ps1", ".psm1", ".psd1", ".ps1xml",
    # Binary / Other
    ".wasm", ".dart",
})
_REINDEX_SKIP_DIRS = frozenset({
    ".git", "__pycache__", "node_modules", "venv", ".venv",
    ".tox", ".mypy_cache", ".pytest_cache", "dist", "build",
    ".hermes", ".eggs",
})


def _find_git_root(path: str) -> str | None:
    """Walk up from *path* looking for a .git directory.

    Returns the repo root (parent of .git) if found within 10 levels,
    or None if no git repo is found.
    """
    try:
        current = Path(path).resolve()
        for _ in range(10):
            if (current / ".git").exists():
                return str(current)
            parent = current.parent
            if parent == current:
                break
            current = parent
    except (OSError, PermissionError):
        pass
    return None


def _index_is_up_to_date(project_dir: str) -> bool:
    """Quick check: are there any source files newer than the Semble disk cache?
    
    Returns True if the index is fresh, False if a reindex might be needed.
    Conservative: may return False if uncertain (triggers a recheck via Semble's own staleness logic).
    """
    from semble.cache import find_index_from_cache_folder
    cache_path = find_index_from_cache_folder(str(Path(project_dir).resolve()))
    if cache_path is None:
        return False
    cache_mtime = Path(cache_path).stat().st_mtime
    # Walk up to 3 levels deep, check if any source file is newer
    try:
        for root, dirs, files in os.walk(project_dir, topdown=True, followlinks=False):
            rel = os.path.relpath(root, project_dir)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _REINDEX_SKIP_DIRS]
            if depth >= 3:
                dirs.clear()
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext not in _REINDEX_SNIPPET_EXTENSIONS:
                    continue
                try:
                    if os.path.getmtime(os.path.join(root, f)) > cache_mtime:
                        return False
                except (OSError, PermissionError):
                    continue
    except (PermissionError, OSError):
        pass
    return True


def _on_session_start(session_id: str = "", platform: str = "", **kwargs) -> None:
    """Hook: pre-index the current project on session start."""
    if not _engine.available():
        return
    if platform and platform not in ("cli", "tui", ""):
        return
    try:
        cwd = os.getcwd()
    except FileNotFoundError:
        logger.warning("Current directory no longer exists — skipping auto-index")
        return
    # Resolve to the nearest git repo root — only auto-index real projects.
    repo_root = _find_git_root(cwd)
    if repo_root is None:
        logger.info("Skipping auto-index for %s (not inside a git repo)", cwd)
        with _auto_index_lock:
            _auto_indexed.add(cwd)
        return
    if repo_root != cwd:
        logger.info("Resolved %s → repo root %s", cwd, repo_root)
    # Check staleness FIRST (before the per-session guard), so index is
    # refreshed even if a previous session already checked this directory.
    # The guard only prevents redundant background starts within one session.
    try:
        if _index_is_up_to_date(repo_root):
            with _auto_index_lock:
                _auto_indexed.add(cwd)
            return
    except Exception as exc:
        logger.warning("Staleness check failed: %s", exc)
    with _auto_index_lock:
        if cwd in _auto_indexed:
            return
        _auto_indexed.add(cwd)

    # Guard: don't start a second background thread for the same repo
    with _indexing_in_progress_lock:
        if repo_root in _indexing_in_progress:
            logger.info("Index already in progress for %s", repo_root)
            return
        _indexing_in_progress.add(repo_root)

    # Start indexing in background so the session is not blocked for 30-90s
    logger.info("Auto-indexing %s on session start (background)", repo_root)
    t = threading.Thread(
        target=lambda: _index_and_cleanup(repo_root),
        daemon=True,
    )
    t.start()


def _index_and_cleanup(repo_root: str) -> None:
    """Index a repo, then remove it from the in-progress set."""
    try:
        _engine.get_index(repo_root)
    except Exception as exc:
        logger.warning("Auto-index failed for %s: %s", repo_root, exc)
    finally:
        with _indexing_in_progress_lock:
            _indexing_in_progress.discard(repo_root)


def _on_session_reset(**kwargs) -> None:
    """Hook: allow re-index on session reset (/new)."""
    if not _engine.available():
        return
    try:
        cwd = os.getcwd()
    except FileNotFoundError:
        return
    with _auto_index_lock:
        _auto_indexed.discard(cwd)


def _on_post_tool_call(tool_name: str = "", args: dict | None = None, **kwargs) -> None:
    """Hook: detect file writes and schedule debounced reindex."""
    if not _engine.available():
        return
    if not _tool_is_writing(tool_name, args):
        return
    try:
        cwd = os.getcwd()
    except FileNotFoundError:
        return
    repo_root = _find_git_root(cwd)
    if repo_root is None:
        return

    # Each timer gets its own sentinel — if the timer is superseded by a newer
    # write, the sentinel is set before the new timer starts. The old timer's
    # closure checks this sentinel before proceeding.
    cancelled = threading.Event()

    def _do_reindex():
        if cancelled.is_set():
            return
        with _reindex_debounce_lock:
            if cancelled.is_set():
                return
            _reindex_debounce_timers.pop(repo_root, None)
        # Reindex OUTSIDE the lock so other tool calls can schedule new timers
        try:
            logger.info("Detected file changes — reindexing %s", repo_root)
            _engine.reindex(repo_root)
        except Exception as exc:
            logger.warning("Auto-reindex failed: %s", exc)

    with _reindex_debounce_lock:
        existing = _reindex_debounce_timers.pop(repo_root, None)
        if existing is not None:
            existing.cancel()
            # Signal the old timer's closure to skip if it already fired
            old_cancelled = getattr(existing, '_cancelled', None)
            if old_cancelled is not None:
                old_cancelled.set()
        timer = threading.Timer(_REINDEX_DEBOUNCE_S, _do_reindex)
        timer.daemon = True
        timer._cancelled = cancelled  # tag so we can signal it later if superseded
        _reindex_debounce_timers[repo_root] = timer
        timer.start()


def _on_session_end(**kwargs) -> None:
    """Hook: clean up all debounce timers and auto-index guards for this session."""
    if not _engine.available():
        return
    try:
        cwd = os.getcwd()
    except FileNotFoundError:
        cwd = None
    # Cancel ALL pending debounce timers (not just current cwd — user may have cd'd)
    with _reindex_debounce_lock:
        for timer in list(_reindex_debounce_timers.values()):
            timer.cancel()
            # If the timer already fired, signal its cancelled Event so the
            # closure skips the reindex instead of running after session end.
            old_cancelled = getattr(timer, '_cancelled', None)
            if old_cancelled is not None:
                old_cancelled.set()
        _reindex_debounce_timers.clear()
    # Clear the auto-index guard so a future session re-checks staleness
    if cwd is not None:
        with _auto_index_lock:
            _auto_indexed.discard(cwd)


def _tool_is_writing(tool_name: str, args: dict | None) -> bool:
    """Heuristic: did this tool call likely write to project source files?"""
    if tool_name in ("write_file", "patch"):
        return True
    if tool_name == "execute_code":
        return True
    if tool_name == "terminal":
        cmd = (args.get("command") or "").strip() if isinstance(args, dict) else ""
        if ">" in cmd:
            return True
        file_cmds = [" sed", "sed ", "git add", "git commit", "git mv", "git rm",
                     "mv ", "cp ", "rm ", "touch ", "npx ", "npm run"]
        lower_cmd = cmd.lower()
        for pat in file_cmds:
            if pat in lower_cmd:
                return True
        build_cmds = ("make", "cmake", "cargo build", "go build", "tsc", "vite build", "next build")
        if any(cmd.startswith(b) for b in build_cmds):
            return True
    return False


# =============================================================================
# Updated tool handlers with content_type and filter support
# =============================================================================


def _resolve_repo(repo: str) -> str:
    """Resolve the project: `project_dir`/`repo` -> env -> git root -> cwd.

    The old fallback was a bare ``os.getcwd()``, which in a gateway session is
    the Hermes home: semble then refused it (160k files) and the caller read that
    as "semble is broken/idle". A home directory is now an actionable error.
    """
    try:
        return resolve_project(repo or None, env_keys=("HERMES_SEMBLE_REPO", "HERMES_PROJECT_DIR"))
    except ProjectResolutionError:
        raise


# =============================================================================
# Hermes Tool Handlers
# =============================================================================


def _handle_semble_search(args: dict, **kwargs: Any) -> str:
    """Handle semble_search tool call."""
    if not _engine.available():
        return json.dumps({"success": False, "error": _engine.import_error()})

    query = (args.get("query", "") or "").strip()
    repo = _resolve_repo(args.get("project_dir") or args.get("repo", ""))
    top_k = max(1, min(args.get("top_k", _DEFAULT_TOP_K), 50))
    max_snippet_lines = args.get("max_snippet_lines", _DEFAULT_MAX_SNIPPET_LINES)
    if max_snippet_lines is not None and max_snippet_lines < 0:
        max_snippet_lines = _DEFAULT_MAX_SNIPPET_LINES
    filter_languages = args.get("filter_languages", None)
    filter_paths = args.get("filter_paths", None)

    if not query:
        return json.dumps({"success": False, "error": "query is required"})

    try:
        results = _engine.search(
            repo, query,
            top_k=top_k,
            max_snippet_lines=max_snippet_lines,
            filter_languages=filter_languages,
            filter_paths=filter_paths,
        )
        return json.dumps({
            "success": True,
            "results": results,
            "count": len(results),
            "query": query,
            "repo": repo,
        })
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)})


def _handle_semble_find_related(args: dict, **kwargs: Any) -> str:
    """Handle semble_find_related tool call."""
    if not _engine.available():
        return json.dumps({"success": False, "error": _engine.import_error()})

    file_path = args.get("file_path", "")
    line = args.get("line", 0)
    if line < 0:
        line = 0
    repo = _resolve_repo(args.get("project_dir") or args.get("repo", ""))
    top_k = max(1, min(args.get("top_k", _DEFAULT_TOP_K), 50))
    max_snippet_lines = args.get("max_snippet_lines", _DEFAULT_MAX_SNIPPET_LINES)
    if max_snippet_lines is not None and max_snippet_lines < 0:
        max_snippet_lines = _DEFAULT_MAX_SNIPPET_LINES

    if not file_path:
        return json.dumps({"success": False, "error": "file_path is required"})

    try:
        results = _engine.find_related(
            repo, file_path, line,
            top_k=top_k,
            max_snippet_lines=max_snippet_lines,
            filter_languages=args.get("filter_languages", None),
            filter_paths=args.get("filter_paths", None),
        )
        return json.dumps({
            "success": True,
            "results": results,
            "count": len(results),
            "source": {"file_path": file_path, "line": line},
            "repo": repo,
        })
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)})


def _handle_semble_stats(args: dict, **kwargs: Any) -> str:
    """Handle semble_stats tool call."""
    if not _engine.available():
        return json.dumps({"success": False, "error": _engine.import_error()})

    repo = _resolve_repo(args.get("project_dir") or args.get("repo", ""))

    try:
        stats = _engine.stats(repo)
        return json.dumps({
            "success": True,
            "stats": stats,
            "repo": repo,
        })
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)})


def _handle_semble_reindex(args: dict, **kwargs: Any) -> str:
    """Handle semble_reindex tool call."""
    if not _engine.available():
        return json.dumps({"success": False, "error": _engine.import_error()})

    repo = _resolve_repo(args.get("project_dir") or args.get("repo", ""))

    try:
        stats = _engine.reindex(repo)
        return json.dumps({
            "success": True,
            "stats": stats,
            "repo": repo,
            "message": f"Index rebuilt for {repo}",
        })
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)})


def _handle_semble_status(args: dict, **kwargs: Any) -> str:
    """Handle semble_status tool — check if Semble is available and report engine state."""
    try:
        info = _engine.status()
        return json.dumps({"success": True, **info})
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)})


# =============================================================================
# Slash command handler
# =============================================================================


def _cmd_semble(raw_args: str) -> str:
    """Handle the /semble slash command."""
    parts = raw_args.strip().split(maxsplit=1)
    subcommand = parts[0] if parts else "status"
    arg = parts[1] if len(parts) > 1 else ""

    if not _engine.available():
        return f"Error: {_engine.import_error()}"

    try:
        if subcommand == "status":
            info = _handle_semble_status({"action": "status"})
            result = json.loads(info) if isinstance(info, str) else info
            available = result.get("available", False)
            model_loaded = result.get("model_loaded", False)
            cached = result.get("cached_indexes", 0)
            return f"Semble: {'✓ available' if available else '✗ unavailable'}, model loaded: {model_loaded}, cached indexes: {cached}"

        elif subcommand == "search":
            if not arg:
                return "Usage: /semble search <query>"
            repo = _resolve_repo("")
            result = json.loads(_handle_semble_search({"query": arg, "repo": repo}))
            if not result.get("success"):
                return f"Error: {result.get('error')}"
            results = result.get("results", [])
            if not results:
                return f"No results for: {arg}"
            lines = [f"## Semble Search: {arg}"]
            for r in results[:5]:
                loc = f"{r['file_path']}:{r['start_line']}-{r['end_line']}"
                lang = r.get('language', '?')
                score = r.get('score', 0)
                snippet = r.get('snippet', '')
                lines.append(f"  [{lang}] {loc} (score={score})")
                if snippet:
                    lines.append(f"    {snippet[:200]}")
            return "\n".join(lines)

        elif subcommand == "stats":
            repo = arg if arg else _resolve_repo("")
            result = json.loads(_handle_semble_stats({"repo": repo}))
            if not result.get("success"):
                return f"Error: {result.get('error')}"
            s = result["stats"]
            return (
                f"## Semble Index Stats: {repo}\n"
                f"  Files indexed: {s['indexed_files']}\n"
                f"  Total chunks: {s['total_chunks']}\n"
                f"  Languages: {', '.join(f'{lang}: {count}' for lang, count in s.get('languages', {}).items())}"
            )

        elif subcommand == "reindex":
            repo = arg if arg else _resolve_repo("")
            result = json.loads(_handle_semble_reindex({"repo": repo}))
            return f"Reindexed {repo}: {result.get('message', 'ok')}"

        else:
            return (
                "## Semble Commands\n"
                "  /semble status — check Semble status\n"
                "  /semble search <query> — search current repo\n"
                "  /semble stats [path] — index statistics\n"
                "  /semble reindex [path] — force reindex"
            )

    except Exception as e:
        return f"Error: {e}"


# =============================================================================
# Hermes Plugin Registration
# =============================================================================


def register(ctx: Any) -> Dict[str, Any]:
    """Register the Hermes plugin — tools and slash commands."""
    logger.info("Registering hermes-semble plugin")

    if not _engine.available():
        logger.warning("Semble not available: %s", _engine.import_error())
        # Still register a status-only command so the user knows what's missing

    # Register tools
    ctx.register_tool(
        toolset="semble",
        name="semble_search",
        schema={
            "name": "semble_search",
        "description": (
            'Search code by CONCEPT or meaning. Returns matching chunks with file paths and line numbers. '
            '\n\nWHEN TO USE vs grep:'
            '\n  Semble (this tool): conceptual questions, unknown filenames, natural-language queries, '
            '\n    finding implementations, exploring unfamiliar code \u2014 "how does auth work?", "find UserService", '
            '\n    "show rate limiting logic". Saves ~98% tokens vs grep+read.'
            '\n  codegraph_search: an EXACT identifier (function/class name) \u2014 deterministic AST index, no index build.'
            '\n  graphify_query: how things connect / architecture \u2014 whole-repo graph, not similarity.'
            '\n  grep/terminal: exact patterns, regex, error messages, log grepping, counting occurrences, '
            '\n    TODO/FIXME lists, specific IP/URL patterns \u2014 "grep -rn DEBUG_LOG src/", '
            '\n    "grep for validate_token callers". Use git grep for committed code.'
            '\n\nAutomatically indexed on session start. Re-indexes after file changes (10s debounce).'
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_dir": {
                    "type": "string",
                    "description": "Repository to search (alias: repo). Defaults to HERMES_SEMBLE_REPO, the git root of the cwd, then the cwd. A home directory is refused.",
                },
                "query": {
                    "type": "string",
                    "description": "Natural language or code query (e.g. 'How is authentication handled?' or 'UserService.createUser').",
                },
                "repo": {
                    "type": "string",
                    "description": "Local directory path to search. Defaults to current working directory.",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of results to return (default: 5).",
                    "default": _DEFAULT_TOP_K,
                },
                "max_snippet_lines": {
                    "type": "integer",
                    "description": "Lines of source per result (0=location only, 10=default, null=full chunk).",
                    "default": _DEFAULT_MAX_SNIPPET_LINES,
                },
                "filter_languages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional: only return results from these languages (e.g. ['python', 'typescript']).",
                },
                "filter_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional: only return results from these file paths (repo-relative).",
                },
            },
            "required": ["query"],
        },
        },
        handler=_handle_semble_search,
    )

    ctx.register_tool(
        toolset="semble",
        name="semble_find_related",
        schema={
            "name": "semble_find_related",
        "description": (
            "Find code semantically similar to a known location. "
            "Useful for discovering all implementations of an interface, all callers of a function, "
            "or all tests for a class. "
            "Call AFTER semble_search to explore related code without extra grep calls. "
            "BEST FOR: 'find all callers of this function', 'show me similar implementations', "
            "'what else uses this pattern?'"
            "Use filter_languages to narrow to a specific language."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Path to the source file (repo-relative, as returned by semble_search).",
                },
                "line": {
                    "type": "integer",
                    "description": "Line number (1-indexed) in the source file.",
                },
                "repo": {
                    "type": "string",
                    "description": "Local directory path to search. Defaults to current working directory.",
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of results to return (default: 5).",
                    "default": _DEFAULT_TOP_K,
                },
                "max_snippet_lines": {
                    "type": "integer",
                    "description": "Lines of source per result (0=location only, 10=default, null=full chunk).",
                    "default": _DEFAULT_MAX_SNIPPET_LINES,
                },
                "filter_languages": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional: only return results from these languages (e.g. ['python', 'typescript']).",
                },
                "filter_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional: only return results from these file paths (repo-relative).",
                },
            },
            "required": ["file_path", "line"],
        },
        },
        handler=_handle_semble_find_related,
    )

    ctx.register_tool(
        toolset="semble",
        name="semble_stats",
        schema={
            "name": "semble_stats",
        "description": (
            "Return index statistics for a local directory: files indexed, total chunks, "
            "language breakdown. Use to verify that the codebase has been indexed correctly "
            "before running semble_search."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Local directory path. Defaults to current working directory.",
                },
            },
            "required": [],
        },
        },
        handler=_handle_semble_stats,
    )

    ctx.register_tool(
        toolset="semble",
        name="semble_reindex",
        schema={
            "name": "semble_reindex",
        "description": (
            "Force reindex of a local directory. Use after significant file changes "
            "(additions, deletions, renames) to refresh the search index. "
            "The index is normally cached; this clears the cache and rebuilds."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Local directory path. Defaults to current working directory.",
                },
            },
            "required": [],
        },
        },
        handler=_handle_semble_reindex,
    )

    ctx.register_tool(
        toolset="semble",
        name="semble_status",
        schema={
            "name": "semble_status",
        "description": (
            "Check if Semble is available and report engine state — model loaded, "
            "cached indexes, max cache size."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
        },
        },
        handler=_handle_semble_status,
    )

    # Register slash command
    ctx.register_command(
        name="semble",
        description=(
            "Semble code search commands. "
            "Subcommands: status, search <query>, stats [path], reindex [path]"
        ),
        handler=_cmd_semble,
    )

    # Register hooks for auto-indexing
    if _engine.available():
        ctx.register_hook("on_session_start", _on_session_start)
        ctx.register_hook("on_session_reset", _on_session_reset)
        ctx.register_hook("post_tool_call", _on_post_tool_call)
        ctx.register_hook("on_session_end", _on_session_end)

    logger.info(
        "hermes-semble plugin registered: 5 tools, 1 command%s",
        f", {4} hooks" if _engine.available() else "",
    )
    return {"name": "hermes-semble", "version": "1.1.0"}
