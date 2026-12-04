#!/usr/bin/env python3
"""
Prove the three code-search engines answer when given a project, and measure them.

The overlap complaint was "whichever the model reaches for first wins; the others
never fire". The honest questions behind it are:

  1. Does each engine WORK on a real repo through its own tool handler?
  2. How long does each take for a question it is the right tool for?
  3. What happens when a caller omits the project (the gateway cwd case)?

This script answers all three from the plugin handlers directly, so it measures
the same code path the tool call uses, with no model in the loop.

    python3 tools/tool_overlap_probe.py [--repo PATH] [--json out.json]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
PLUGINS = REPO_DIR / "plugins"


def load(plugin: str):
    spec = importlib.util.spec_from_file_location(f"probe_{plugin.replace('-', '_')}", PLUGINS / plugin / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def timed(fn, *a, **kw):
    started = time.perf_counter()
    try:
        out = fn(*a, **kw)
        return (time.perf_counter() - started) * 1000.0, out, None
    except Exception as exc:  # noqa: BLE001 - the failure IS the measurement
        return (time.perf_counter() - started) * 1000.0, None, f"{type(exc).__name__}: {exc}"


def first_line(payload) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    return " ".join(text.split())[:150]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=str(REPO_DIR))
    ap.add_argument("--json", help="write the measurements here")
    opts = ap.parse_args()
    repo = str(Path(opts.repo).resolve())

    rows = []
    print(f"repo: {repo}\n")

    # ── semble: conceptual search ───────────────────────────────────────────
    semble = load("hermes-semble")
    ms, out, err = timed(semble._handle_semble_search,
                         {"query": "how is a plugin tool registered", "limit": 3, "project_dir": repo})
    rows.append({"engine": "semble_search", "ms": round(ms), "ok": bool(out) and not err,
                 "with_project": True, "detail": first_line(err or out)})
    print(f"semble_search   with project_dir : {ms:8.0f} ms  {first_line(err or out)}")

    ms, out, err = timed(semble._handle_semble_search, {"query": "plugin registration", "limit": 3})
    rows.append({"engine": "semble_search", "ms": round(ms), "ok": bool(out) and not err,
                 "with_project": False, "detail": first_line(err or out)})
    print(f"semble_search   without          : {ms:8.0f} ms  {first_line(err or out)}")

    # ── codegraph: deterministic symbol search ──────────────────────────────
    cg = load("hermes-codegraph")
    ms, out, err = timed(cg._handle_codegraph_search, {"query": "register_tool", "project_dir": repo})
    rows.append({"engine": "codegraph_search", "ms": round(ms), "ok": bool(out) and not err,
                 "with_project": True, "detail": first_line(err or out)})
    print(f"codegraph_search with project_dir: {ms:8.0f} ms  {first_line(err or out)}")

    # ── graphify: architecture / relationships ──────────────────────────────
    gf = load("hermes-graphify")
    ms, out, err = timed(gf._handle_graphify_query,
                         {"question": "how does the plugin manager register a tool", "project_dir": repo,
                          "token_budget": 600})
    rows.append({"engine": "graphify_query", "ms": round(ms), "ok": bool(out) and not err,
                 "with_project": True, "detail": first_line(err or out)})
    print(f"graphify_query  with project_dir : {ms:8.0f} ms  {first_line(err or out)}")

    if opts.json:
        Path(opts.json).write_text(json.dumps(rows, indent=2), encoding="utf-8")
        print(f"\nwrote {opts.json}")
    return 0 if all(r["ok"] for r in rows if r["with_project"]) else 1


if __name__ == "__main__":
    sys.exit(main())
