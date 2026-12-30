"""
hermes-codegraph-context — Advanced code analysis via CodeGraphContext.

Wraps CodeGraphContext (MIT, PyPI) as a native Hermes plugin — no MCP
server, no subprocess. Uses the Python API directly for dead code
detection, complexity metrics, call chain tracing, Spring framework
introspection, and Cypher graph queries. Auto-installs via pip.

SYNERGY with our other plugins:
  CodeGraph    → deterministic AST queries (callers, callees, impact)
  CGCtx        → advanced analysis (dead code, complexity, Spring)
  Graphify     → semantic/LLM exploration (concepts, docs)
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────
def _env_int(key: str, default: int) -> int:
    """Coerce an env var to int, falling back to default on garbage. Never raises."""
    try:
        return int(os.environ.get(key, str(default)))
    except (ValueError, TypeError):
        return default


CGC_TIMEOUT = _env_int("HERMES_CGC_TIMEOUT", 120)
CGC_DB = os.environ.get("HERMES_CGC_DB", "kuzudb")

# ── State ─────────────────────────────────────────────────────────────
_lock = threading.RLock()
_installed = False
_db_manager = None
_code_finder = None


def _active_env_python() -> str:
    """Interpreter that owns the site-packages THIS process imports from.

    Hermes launches plugins from the tools python but puts the PM venv's
    site-packages on sys.path, so sys.executable is not the env plugins import
    from: a pip install into sys.executable lands outside sys.path and the
    import right after still fails. Prefer the venv python that parents a
    sys.path site-packages directory.
    """
    for entry in sys.path:
        pp = Path(entry)
        if pp.name == "site-packages" and pp.is_dir():
            for cand in (pp.parents[2] / "bin" / "python", pp.parents[1] / "bin" / "python"):
                if cand.exists():
                    return str(cand)
    return sys.executable


def _ensure_installed() -> bool:
    """Auto-install codegraphcontext if not found.

    Hermes runs plugins inside a PM-managed uv venv that ships **no pip**, so
    ``[sys.executable, "-m", "pip", "install", …]`` always failed with
    "No module named pip" and every ``cgc_*`` tool reported
    "codegraphcontext not installed" for the whole session. Two fixes:

    1. Prefer the shared ``uv`` installer (``_shared.deps`` normalizes
       ``python -m pip`` → ``uv pip install --python <python>``), which is what
       every other plugin in the pack uses.
    2. Fall back to a real interpreter-level install only when uv is absent.
    """
    global _installed
    if _installed:
        return True
    with _lock:
        if _installed:
            return True
        try:
            import codegraphcontext  # noqa: F401
            _installed = True
            return True
        except ImportError:
            pass
        logger.info("cgc: installing codegraphcontext…")
        try:
            from _shared.deps import _normalize_install_cmd, _stream_cmd

            cmd = _normalize_install_cmd(
                [_active_env_python(), "-m", "pip", "install", "codegraphcontext"]
            )
            _stream_cmd(cmd, label="  cgc-deps", timeout=300)
            import codegraphcontext  # noqa: F401
            _installed = True
            return True
        except ImportError:
            pass  # _shared.deps unavailable — fall through to the direct attempt
        except Exception as e:
            logger.warning("cgc: uv install path failed (%s); trying pip directly", e)
        try:
            r = subprocess.run(
                [sys.executable, "-m", "pip", "install", "codegraphcontext"],
                capture_output=True, timeout=180,
            )
            if r.returncode != 0:
                r = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--break-system-packages", "codegraphcontext"],
                    capture_output=True, timeout=180,
                )
                if r.returncode != 0:
                    raise RuntimeError(f"pip install failed: {r.stderr.decode() if isinstance(r.stderr, bytes) else r.stderr}")
            import codegraphcontext  # noqa: F401
            _installed = True
            return True
        except Exception as e:
            logger.warning("cgc: auto-install failed: %s", e)
            return False


def _ensure_db() -> str | None:
    """Lazy-init the database manager and code finder. Returns error or None."""
    global _db_manager, _code_finder
    if _db_manager is not None:
        return None
    if not _ensure_installed():
        return "codegraphcontext not installed"
    with _lock:
        if _db_manager is not None:
            return None
        try:
            from codegraphcontext.core import get_database_manager
            from codegraphcontext.tools.code_finder import CodeFinder
            _db_manager = get_database_manager()
            _code_finder = CodeFinder(_db_manager)
            return None
        except Exception as e:
            return f"cgc db init failed: {e}"


_CGC_QUERY_TYPES = [
    "find_callers", "find_callees", "find_all_callers", "find_all_callees",
    "find_importers", "who_modifies", "class_hierarchy", "overrides",
    "dead_code", "call_chain", "module_deps", "variable_scope",
    "find_complexity", "find_functions_by_argument", "find_functions_by_decorator",
]

# ── Core analysis via Python API (no MCP, no subprocess) ───────────────

def _run_analysis(tool_name: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
    """Run a CGC analysis tool via the Python API directly."""
    err = _ensure_db()
    if err:
        return {"error": err}

    params = dict(params or {})

    # Every codegraphcontext analysis handler reads ``repo_path``; this plugin
    # had been passing ``project_path``, which those handlers silently ignore.
    # The scope argument was therefore dropped on every call, so analyses ran
    # against whatever the graph happened to hold rather than the requested
    # project — which is why complexity/most-complex came back empty.
    # ``stats``/``index`` are the exception: their helpers take ``path``.
    project_path = params.pop("project_path", None)
    params = dict(params)
    if project_path and tool_name not in ("stats", "index"):
        params.setdefault("repo_path", project_path)

    try:
        if tool_name == "find_dead_code":
            from codegraphcontext.tools.handlers.analysis_handlers import find_dead_code
            return find_dead_code(_code_finder, **params)

        elif tool_name == "calculate_cyclomatic_complexity":
            from codegraphcontext.tools.handlers.analysis_handlers import calculate_cyclomatic_complexity
            return calculate_cyclomatic_complexity(_code_finder, **params)

        elif tool_name == "find_most_complex_functions":
            from codegraphcontext.tools.handlers.analysis_handlers import find_most_complex_functions
            return find_most_complex_functions(_code_finder, **params)

        elif tool_name == "analyze_code_relationships":
            from codegraphcontext.tools.handlers.analysis_handlers import analyze_code_relationships
            return analyze_code_relationships(_code_finder, **params)

        elif tool_name == "find_java_spring_endpoints":
            from codegraphcontext.tools.handlers.analysis_handlers import find_java_spring_endpoints
            return find_java_spring_endpoints(_code_finder, **params)

        elif tool_name == "find_java_spring_beans":
            from codegraphcontext.tools.handlers.analysis_handlers import find_java_spring_beans
            return find_java_spring_beans(_code_finder, **params)

        elif tool_name == "find_datasource_nodes":
            from codegraphcontext.tools.handlers.analysis_handlers import find_datasource_nodes
            return find_datasource_nodes(_code_finder, **params)

        elif tool_name == "execute_cypher_query":
            from codegraphcontext.cli.cli_helpers import cypher_helper
            return cypher_helper(query=params.get("query", ""))

        elif tool_name == "stats":
            from codegraphcontext.cli.cli_helpers import stats_helper
            return stats_helper(path=project_path)

        elif tool_name == "index":
            from codegraphcontext.cli.cli_helpers import index_helper
            return index_helper(path=project_path or ".")

        else:
            return {"error": f"Unknown CGC tool: {tool_name}"}

    except Exception as e:
        return {"error": f"cgc {tool_name} failed: {e}"}


def _cgc_tool(action: str, params: Dict[str, Any] = None) -> str:
    """Dispatch a CGC analysis action via native Python API.

    Normalises the result so a FAILED analysis is never reported as success. The
    backend wraps payloads as {"success": true, ..., "results": {...}} even when the
    inner query failed, so a caller reading only the top-level flag saw success on
    an empty result — observed live: success:true alongside
    results.error = "Binder exception: Variable caller is not in scope.".

    The backend result is left otherwise untouched (success still true when the
    analysis genuinely succeeded); when the inner payload carries an error the
    top-level success is corrected to false and the reason is lifted to the top
    level so every consumer sees it without knowing the nesting.
    """
    result = _run_analysis(action, params)
    # First use on a repo: codegraphcontext answers "did not match any indexed
    # repository" and every analysis comes back empty. Index once, then retry,
    # so the tool works without a manual `cgc index` step.
    if (isinstance(result, dict)
            and "did not match any indexed" in str(result.get("repo_path_warning", ""))
            and action not in ("index", "stats")):
        index_project = (params or {}).get("project_path") or (params or {}).get("repo_path")
        if index_project:
            logger.info("cgc: first use on %s — indexing…", index_project)
            idx = _run_analysis("index", {"project_path": index_project})
            if not (isinstance(idx, dict) and idx.get("error")):
                result = _run_analysis(action, params)
    if isinstance(result, dict):
        inner = result.get("results")
        if isinstance(inner, dict) and inner.get("error"):
            result = dict(result)
            result["success"] = False
            result.setdefault("error", inner["error"])
        elif isinstance(inner, list):
            # A list payload where every element carries an error is also a failure.
            errs = [e.get("error") for e in inner
                    if isinstance(e, dict) and e.get("error")]
            if errs and len(errs) == len(inner):
                result = dict(result)
                result["success"] = False
                result.setdefault("error", errs[0])
    return json.dumps(result, default=str)


# ── Tools ─────────────────────────────────────────────────────────────

def _handle_cgc_analyze(args: dict, **kwargs: Any) -> str:
    """Run code relationship analysis (15 subtypes)."""
    try:
        query_type = args.get("type", "find_callers")
        project = args.get("project", "")
        symbol = args.get("symbol", "")
        # The backend takes query_type/target; this passed relationship_type and
        # symbol_name, neither of which it reads, so every call failed its own
        # "Both 'query_type' and 'target' are required" guard.
        if not symbol:
            return json.dumps({
                "error": "symbol is required — it is the target of the analysis",
                "supported_types": _CGC_QUERY_TYPES,
            })
        params: Dict[str, Any] = {"query_type": query_type, "target": symbol}
        if project:
            params["project_path"] = project
        if args.get("depth") is not None:
            params["depth"] = args["depth"]
        return _cgc_tool("analyze_code_relationships", params)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cgc_dead_code(args: dict, **kwargs: Any) -> str:
    """Detect dead/unused code — functions, methods, and variables
    that are never called or referenced."""
    try:
        project = args.get("project", "")
        params = {}
        if project:
            params["project_path"] = project
        return _cgc_tool("find_dead_code", params)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cgc_complexity(args: dict, **kwargs: Any) -> str:
    """Calculate cyclomatic complexity of functions/methods.
    Higher values = harder to maintain, more bugs likely."""
    try:
        project = args.get("project", "")
        params = {}
        if project:
            params["project_path"] = project
        return _cgc_tool("calculate_cyclomatic_complexity", params)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cgc_complex_functions(args: dict, **kwargs: Any) -> str:
    """Find the most complex functions in the codebase, ranked by
    cyclomatic complexity. Use to identify high-risk refactoring targets."""
    try:
        project = args.get("project", "")
        limit = min(args.get("limit", 20), 100)
        params = {"limit": limit}
        if project:
            params["project_path"] = project
        return _cgc_tool("find_most_complex_functions", params)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cgc_call_chain(args: dict, **kwargs: Any) -> str:
    """Trace the complete call chain for a function — every caller
    and callee across the entire codebase. Shows full execution path."""
    try:
        symbol = args.get("symbol", "")
        to = args.get("to", "")
        project = args.get("project", "")
        if not symbol:
            return json.dumps({"error": "symbol is required"})

        # call_chain traces a path *between two* functions; the backend expects
        # the target as "start->end". A bare symbol was previously sent, which
        # the backend rejects.
        if "->" in symbol:
            target = symbol
        elif to:
            target = f"{symbol}->{to}"
        else:
            return json.dumps({
                "error": (
                    "call_chain needs both ends of the path: pass 'to', or give "
                    "'symbol' as 'start->end'."
                ),
                "example": {"symbol": "main", "to": "process_data"},
            })

        params: Dict[str, Any] = {"query_type": "call_chain", "target": target}
        if project:
            params["project_path"] = project
        if args.get("max_depth") is not None:
            params["context"] = str(args["max_depth"])
        return _cgc_tool("analyze_code_relationships", params)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cgc_module_deps(args: dict, **kwargs: Any) -> str:
    """Show module-level dependency graph — which modules depend on
    which. Useful for understanding architecture layers."""
    try:
        project = args.get("project", "")
        module = args.get("module", "")
        # module_deps reports who imports a *specific* module, so the backend
        # requires a target. None was sent, so the call always failed.
        if not module:
            return json.dumps({
                "error": "module is required — the module whose importers you want",
                "example": {"module": "json"},
            })
        params: Dict[str, Any] = {"query_type": "module_deps", "target": module}
        if project:
            params["project_path"] = project
        return _cgc_tool("analyze_code_relationships", params)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cgc_spring_endpoints(args: dict, **kwargs: Any) -> str:
    """Find Java Spring Boot REST endpoints, beans, and their
    dependency wiring. Requires Spring framework project."""
    try:
        project = args.get("project", "")
        params = {}
        if project:
            params["project_path"] = project
        return _cgc_tool("find_java_spring_endpoints", params)
    except Exception as e:
        return json.dumps({"error": str(e)})


def _handle_cgc_cypher(args: dict, **kwargs: Any) -> str:
    """Execute a raw Cypher query against the code graph database.
    For advanced users who need custom graph traversals."""
    try:
        query = args.get("query", "")
        if not query:
            return json.dumps({"error": "Cypher query is required"})
        return _cgc_tool("execute_cypher_query", {"query": query})
    except Exception as e:
        return json.dumps({"error": str(e)})


# ── Slash command ─────────────────────────────────────────────────────

def _cmd_cgc(args: str, ctx: Any = None) -> str:
    """Interactive /cgc slash command."""
    try:
        parts = args.strip().split()
        if not parts:
            return (
                "Usage: /cgc <subcommand> [args]\n"
                "Subcommands:\n"
                "  analyze <type> [symbol]  Code relationship analysis\n"
                "  dead-code [project]      Find dead code\n"
                "  complexity [project]     Calculate complexity\n"
                "  top-complex [limit]      Find most complex functions\n"
                "  call-chain <symbol>      Trace call chain\n"
                "  module-deps [project]    Module dependencies\n"
                "  spring [project]         Spring endpoints (Java)\n"
                "  cypher <query>           Run Cypher query"
            )

        cmd = parts[0]
        rest = parts[1:]

        if cmd == "analyze":
            rtype = rest[0] if rest else "call_chain"
            symbol = rest[1] if len(rest) > 1 else ""
            return _handle_cgc_analyze({"type": rtype, "symbol": symbol}, ctx=ctx)
        if cmd == "dead-code":
            return _handle_cgc_dead_code({"project": " ".join(rest)}, ctx=ctx)
        if cmd == "complexity":
            return _handle_cgc_complexity({"project": " ".join(rest)}, ctx=ctx)
        if cmd == "top-complex":
            limit = int(rest[0]) if rest and rest[0].isdigit() else 20
            return _handle_cgc_complex_functions({"limit": limit}, ctx=ctx)
        if cmd == "call-chain":
            return _handle_cgc_call_chain({"symbol": " ".join(rest)}, ctx=ctx)
        if cmd == "module-deps":
            return _handle_cgc_module_deps({"project": " ".join(rest)}, ctx=ctx)
        if cmd == "spring":
            return _handle_cgc_spring_endpoints({"project": " ".join(rest)}, ctx=ctx)
        if cmd == "cypher":
            return _handle_cgc_cypher({"query": " ".join(rest)}, ctx=ctx)

        return f"Unknown subcommand: {cmd}. Use /cgc for help."
    except Exception as e:
        return f"Error: {e}"


# ── Register ──────────────────────────────────────────────────────────

def register(ctx) -> Dict[str, Any]:
    """Register the hermes-codegraph-context plugin."""

    ctx.register_tool(
        name="cgc_analyze",
        toolset="codegraph-context",
        schema={
            "name": "cgc_analyze",
            "description": "Analyze code relationships in a project. Supports 15 subtypes: call_chain, module_deps, class_hierarchy, variable_scope, data_flow, dead_code, cyclomatic_complexity, find_complexity, find_functions_by_decorator, and more. Use to understand how code connects at a structural level.",
            "parameters": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "description": "Relationship type: call_chain, module_deps, class_hierarchy, variable_scope, data_flow, dead_code, cyclomatic_complexity, find_complexity, find_functions_by_decorator (default: call_chain)"},
                    "project": {"type": "string", "description": "Project directory path"},
                    "symbol": {"type": "string", "description": "Optional symbol name to focus analysis on"},
                },
            },
        },
        handler=_handle_cgc_analyze,
    )

    ctx.register_tool(
        name="cgc_dead_code",
        toolset="codegraph-context",
        schema={
            "name": "cgc_dead_code",
            "description": "Detect dead/unused code — functions, methods, and variables that are never called or referenced across the entire codebase. Use for cleanup and refactoring before making changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project directory path"},
                },
            },
        },
        handler=_handle_cgc_dead_code,
    )

    ctx.register_tool(
        name="cgc_complexity",
        toolset="codegraph-context",
        schema={
            "name": "cgc_complexity",
            "description": "Calculate cyclomatic complexity of functions and methods. Higher values indicate harder-to-maintain, bug-prone code. Use to identify refactoring priorities.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project directory path"},
                },
            },
        },
        handler=_handle_cgc_complexity,
    )

    ctx.register_tool(
        name="cgc_top_complex",
        toolset="codegraph-context",
        schema={
            "name": "cgc_top_complex",
            "description": "Find the most complex functions in a codebase, ranked by cyclomatic complexity. The top results are the highest-risk refactoring targets. Use to prioritize technical debt reduction.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Maximum number of results (default: 20, max: 100)"},
                    "project": {"type": "string", "description": "Project directory path"},
                },
            },
        },
        handler=_handle_cgc_complex_functions,
    )

    ctx.register_tool(
        name="cgc_call_chain",
        toolset="codegraph-context",
        schema={
            "name": "cgc_call_chain",
            "description": "Trace the call path BETWEEN two functions — every intermediate hop from a start function to an end function. Requires both ends: pass 'symbol' (start) and 'to' (end), or a single 'symbol' in 'start->end' form. To list one symbol's direct callers/callees instead, use cgc_analyze with type=find_callers or find_callees.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string", "description": "Start function, or the whole path as 'start->end'"},
                    "to": {"type": "string", "description": "End function of the path (omit only if 'symbol' already uses 'start->end')"},
                    "project": {"type": "string", "description": "Project directory path"},
                    "max_depth": {"type": "integer", "description": "Maximum hops to consider (default 5)"},
                },
                "required": ["symbol"],
            },
        },
        handler=_handle_cgc_call_chain,
    )

    ctx.register_tool(
        name="cgc_module_deps",
        toolset="codegraph-context",
        schema={
            "name": "cgc_module_deps",
            "description": "Show which files import a given module — its importers and module-level dependencies. Requires 'module': the analysis is per-module, not whole-project. Useful for understanding architecture layers and planning refactoring.",
            "parameters": {
                "type": "object",
                "properties": {
                    "module": {"type": "string", "description": "Module whose importers you want, e.g. 'json' or 'sample'. Required."},
                    "project": {"type": "string", "description": "Project directory path"},
                },
            },
        },
        handler=_handle_cgc_module_deps,
    )

    ctx.register_tool(
        name="cgc_spring",
        toolset="codegraph-context",
        schema={
            "name": "cgc_spring",
            "description": "Find Java Spring Boot REST endpoints, beans, and their dependency wiring. Shows controllers, services, repositories, and their injection relationships. Requires a Spring Boot project.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Spring Boot project directory path"},
                },
            },
        },
        handler=_handle_cgc_spring_endpoints,
    )

    ctx.register_tool(
        name="cgc_cypher",
        toolset="codegraph-context",
        schema={
            "name": "cgc_cypher",
            "description": "Execute a raw Cypher query against the code graph database. For advanced users who need custom graph traversals beyond the built-in analysis tools.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Cypher query string"},
                },
                "required": ["query"],
            },
        },
        handler=_handle_cgc_cypher,
    )

    ctx.register_command(
        name="/cgc",
        description="CodeGraphContext: advanced code analysis commands",
        handler=_cmd_cgc,
    )

    logger.info(
        "cgc: 8 tools registered — native Python API (no MCP). "
        "Dead code, complexity, call chains, Spring introspection, "
        "Cypher queries. Auto-installs via pip on first use."
    )

    return {"name": "hermes-codegraph-context", "version": "1.0.0"}