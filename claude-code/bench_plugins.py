#!/usr/bin/env python3
"""Benchmark the surfaces this pass repaired — measured, not assumed.

Times each handler in-process (the same function the registered tool calls), so the number
is the tool's own cost without agent/tool-dispatch overhead. Prints a markdown table row
per surface and exits non-zero if any probe ERRORS.

    <pm-venv>/bin/python claude-code/bench_plugins.py
"""
from __future__ import annotations

import importlib.util
import json
import statistics
import sys
import time
from pathlib import Path

PLUGINS = Path.home() / ".hermes" / "plugins"
ROWS: list[tuple[str, str, str]] = []


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def timed(label: str, fn, runs: int = 3):
    times, out = [], None
    for _ in range(runs):
        t0 = time.perf_counter()
        try:
            out = fn()
        except Exception as exc:
            ROWS.append((label, f"ERROR {type(exc).__name__}: {str(exc)[:60]}", "—"))
            print(f"FAIL  {label}: {exc}")
            return None
        times.append(time.perf_counter() - t0)
    med = statistics.median(times)
    ROWS.append((label, "ok", f"{med*1000:.0f} ms (median of {runs})"))
    print(f"OK    {label}: {med*1000:.0f} ms")
    return out


def main() -> int:
    # 1. SearXNG — the parser this pass fixed.
    sx = load("bench_searxng", PLUGINS / "hermes-searxng" / "__init__.py")
    res = timed("searxng_query", lambda: sx._handle_searxng_query({"query": "python asyncio", "max_results": 5}))
    if isinstance(res, str):
        data = json.loads(res)
        ROWS.append(("searxng engines_used", f"{len(data.get('engines_used') or [])} engines",
                     str((data.get('engines_used') or [])[:3])))
        ROWS.append(("searxng number_of_results", str(data.get("number_of_results")), ""))

    # 2. Vault — provisioned this pass; search must return a document that exists.
    vt = load("bench_vault", PLUGINS / "hermes-vault" / "__init__.py")
    timed("vault_search", lambda: vt._handle_vault_search({"query": "north star goals", "limit": 3}))

    # 3. codegraph-context — dependency installed this pass.
    cg = load("bench_cgc", PLUGINS / "hermes-codegraph-context" / "__init__.py")
    timed("cgc_analyze(module_deps)", lambda: cg._handle_cgc_analyze(
        {"project": "/home/lot399/hermes-ultimate-coding/tools", "symbol": "plugin_usage",
         "type": "module_deps"}), runs=2)

    # 4. Semble — index + query on a real project.
    sm = load("bench_semble", PLUGINS / "hermes-semble" / "__init__.py")
    timed("semble_search", lambda: sm._handle_semble_search(
        {"query": "core fixes", "repo": "/home/lot399/hermes-ultimate-coding", "limit": 3}), runs=2)

    print("\n| Surface | Result | Measured |")
    print("|---|---|---|")
    for label, state, timing in ROWS:
        print(f"| `{label}` | {state} | {timing} |")
    return 0 if not any(r[1].startswith("ERROR") for r in ROWS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
