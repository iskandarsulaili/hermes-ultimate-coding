#!/usr/bin/env python3
"""
Routing test — the overlap between the code-intelligence tools is resolved, not hoped for.

Three things are asserted, because three different things were broken:

1. **Coverage.** Every tool of semble / codegraph / graphify / lsp / rea appears in
   `docs/TOOL_ROUTING.md`. A new tool that nobody routed is a tool that goes idle.
2. **Visibility at call time.** The primary tool of each engine names the engine to use
   instead for the neighbouring question ("not for ... use ..."). The model reads
   descriptions, not docs.
3. **One project resolver.** `plugins/_shared/project.py` resolves `project_dir`
   deterministically and refuses a home directory, which is what made every plainly
   worded call look like "the plugin is broken" in a gateway session.

Plus a drift gate: `tools/sync_plugin_capabilities.py --dry-run` must report no change,
i.e. every manifest's `provides_*` matches what `register()` really does.

    <hermes venv python> claude-code/test_tool_routing.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGINS = REPO / "plugins"
ROUTING_DOC = REPO / "docs" / "TOOL_ROUTING.md"

RESULTS = []


def check(name, fn):
    try:
        detail = fn() or ""
        RESULTS.append((name, True, str(detail)))
        print(f"  PASS  {name}" + (f"  — {detail}" if detail else ""))
    except AssertionError as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"  FAIL  {name}  — {exc}")
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))
        print(f"  ERROR {name}  — {type(exc).__name__}: {exc}")


class Recorder:
    def __init__(self):
        self.tools = []
        self.hooks = []
        self.middleware = []

    def register_tool(self, name, toolset=None, schema=None, handler=None, **kw):
        if name not in self.tools:
            self.tools.append(name)

    def register_hook(self, name, handler=None, **kw):
        if name not in self.hooks:
            self.hooks.append(name)

    def register_middleware(self, kind, handler=None, **kw):
        if kind not in self.middleware:
            self.middleware.append(kind)

    def register_command(self, *a, **k):
        pass


def registered(plugin: str):
    init = PLUGINS / plugin / "__init__.py"
    spec = importlib.util.spec_from_file_location(f"route_{plugin.replace('-', '_')}", init)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    rec = Recorder()
    mod.register(rec)
    return mod, rec


ENGINES = ["hermes-semble", "hermes-codegraph", "hermes-graphify", "hermes-lsp", "hermes-rea"]


def case_doc_covers_every_tool() -> str:
    doc = ROUTING_DOC.read_text(encoding="utf-8")
    missing = []
    total = 0
    for plugin in ENGINES:
        _, rec = registered(plugin)
        for tool in rec.tools:
            total += 1
            if tool not in doc:
                missing.append(f"{plugin}:{tool}")
    assert not missing, f"{len(missing)} tools absent from docs/TOOL_ROUTING.md: {missing[:8]}"
    return f"{total} tools routed"


def case_descriptions_name_the_alternative() -> str:
    pairs = [
        ("hermes-semble", "semble_search", ("codegraph", "graphify")),
        ("hermes-codegraph", "codegraph_search", ("semble", "graphify")),
        ("hermes-graphify", "graphify_query", ("codegraph", "semble")),
        ("hermes-lsp", "lsp_diagnostics", ("codegraph", "graphify")),
    ]
    problems = []
    for plugin, tool, neighbours in pairs:
        mod, _ = registered(plugin)
        text = (PLUGINS / plugin / "__init__.py").read_text(encoding="utf-8")
        # the description of THIS tool's block
        idx = text.find(f'name="{tool}"')
        assert idx >= 0, f"{tool} not registered in {plugin}"
        window = text[idx: idx + 2600]
        hits = [n for n in neighbours if n in window]
        if not hits:
            problems.append(f"{tool}: description names none of {neighbours}")
    assert not problems, "; ".join(problems)
    return f"{len(pairs)} descriptions carry a routing pointer"


def case_resolver_is_deterministic() -> str:
    sys.path.insert(0, str(PLUGINS))
    from _shared.project import resolve_project, ProjectResolutionError

    repo = str(REPO)
    assert resolve_project(repo) == repo, "an explicit project was not returned as given"
    assert resolve_project(None, cwd=str(PLUGINS)) == repo, "the git root of a subdir was not used"
    for bad in ("~", os.path.expanduser("~/.hermes"), "/nope/does-not-exist"):
        try:
            resolve_project(bad)
        except ProjectResolutionError:
            continue
        raise AssertionError(f"{bad!r} was accepted as a project")
    try:
        resolve_project(None, cwd=os.path.expanduser("~"))
    except ProjectResolutionError:
        pass
    else:
        raise AssertionError("a bare home as cwd was accepted")
    return "explicit / git-root / 4 refusals"


def case_engines_get_the_shared_param() -> str:
    """Each engine's primary tool must accept project_dir (the shared name)."""
    problems = []
    for plugin, tool in (
        ("hermes-semble", "semble_search"),
        ("hermes-codegraph", "codegraph_search"),
        ("hermes-graphify", "graphify_query"),
    ):
        text = (PLUGINS / plugin / "__init__.py").read_text(encoding="utf-8")
        idx = text.find(f'name="{tool}"')
        window = text[idx: idx + 2600]
        if '"project_dir"' not in window:
            problems.append(tool)
    assert not problems, f"no project_dir parameter on: {problems}"
    return "semble + codegraph + graphify"


def case_manifests_declare_what_they_register() -> str:
    out = subprocess.run(
        [sys.executable, str(REPO / "tools" / "sync_plugin_capabilities.py"), "--dry-run"],
        capture_output=True, text=True, timeout=600, cwd=str(REPO),
    )
    tail = " ".join((out.stdout or "").splitlines()[-1:])
    assert "0 manifest(s) would change" in tail, f"manifests drift from register(): {tail}"
    return "19 manifests in sync"


def main() -> int:
    print("tool routing")
    check("routing doc covers every tool", case_doc_covers_every_tool)
    check("descriptions name the alternative", case_descriptions_name_the_alternative)
    check("shared project resolver", case_resolver_is_deterministic)
    check("engines accept project_dir", case_engines_get_the_shared_param)
    check("manifests declare their capability surface", case_manifests_declare_what_they_register)

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
