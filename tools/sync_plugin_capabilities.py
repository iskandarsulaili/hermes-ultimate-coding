#!/usr/bin/env python3
"""
Generate each pack plugin's declared capability surface from what register() really does.

`hermes plugins validate` diffs the manifest's `provides_tools` / `provides_hooks` /
`provides_middleware` against an isolated `register()` probe. A plugin that registers
anything without declaring it FAILS validation ("undeclared tools registered"), which
is how a tool can exist while the manifest says nothing about it: invisible to the
catalog diff, undeclared to an operator reading plugin.yaml.

17 of the 19 pack plugins shipped without those lists. Hand-maintaining them is the
same drift trap as a hand-maintained file list, so this script derives them:

    python3 tools/sync_plugin_capabilities.py --dry-run
    python3 tools/sync_plugin_capabilities.py            # rewrite the manifests

It only touches the provides_* blocks; every other line of plugin.yaml is preserved.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parent.parent
PLUGINS = REPO / "plugins"


class Recorder:
    """Captures registrations the way the Hermes plugin context does."""

    def __init__(self) -> None:
        self.tools: List[str] = []
        self.hooks: List[str] = []
        self.middleware: List[str] = []
        self.commands: List[str] = []

    def register_tool(self, name, toolset=None, schema=None, handler=None, **kw) -> None:
        if name not in self.tools:
            self.tools.append(name)

    def register_hook(self, name, handler=None, **kw) -> None:
        if name not in self.hooks:
            self.hooks.append(name)

    def register_middleware(self, kind, handler=None, **kw) -> None:
        # the context takes the request kind (e.g. "llm_request"), which is what
        # the manifest's provides_middleware describes
        if kind not in self.middleware:
            self.middleware.append(kind)

    def register_command(self, name, handler=None, **kw) -> None:
        if name not in self.commands:
            self.commands.append(name)

    # anything else a plugin might poke at
    def __getattr__(self, item):  # pragma: no cover - defensive
        return lambda *a, **k: None


def probe(plugin_dir: Path) -> Dict[str, List[str]]:
    init = plugin_dir / "__init__.py"
    if not init.is_file():
        return {"tools": [], "hooks": [], "middleware": []}
    spec = importlib.util.spec_from_file_location(f"cap_{plugin_dir.name.replace('-', '_')}", init)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    rec = Recorder()
    mod.register(rec)  # type: ignore[attr-defined]
    return {"tools": rec.tools, "hooks": rec.hooks, "middleware": rec.middleware}


def strip_blocks(text: str) -> str:
    """Remove existing provides_* blocks (scalars or list entries)."""
    out: List[str] = []
    skipping = False
    for line in text.splitlines():
        if re.match(r"^provides_(tools|hooks|middleware):", line):
            skipping = True
            continue
        if skipping:
            if line.startswith(("  - ", "    - ", " - ")):
                continue
            if line.strip() == "":
                continue
            skipping = False
        out.append(line)
    while out and out[-1].strip() == "":
        out.pop()
    return "\n".join(out) + "\n"


def render(plugin: str, caps: Dict[str, List[str]]) -> str:
    lines = []
    for key in ("tools", "hooks", "middleware"):
        values = caps.get(key) or []
        if values:
            lines.append(f"provides_{key}:")
            lines.extend(f"  - {v}" for v in values)
        else:
            lines.append(f"provides_{key}: []")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", nargs="*", help="plugin directory names")
    opts = ap.parse_args()

    changed = 0
    for plugin_dir in sorted(p for p in PLUGINS.iterdir() if p.is_dir() and (p / "plugin.yaml").is_file()):
        if plugin_dir.name.startswith("_"):
            continue
        if opts.only and plugin_dir.name not in opts.only:
            continue
        try:
            caps = probe(plugin_dir)
        except Exception as exc:  # a plugin that cannot register is a real finding
            print(f"  ! {plugin_dir.name}: register() raised {type(exc).__name__}: {exc}")
            continue
        manifest = plugin_dir / "plugin.yaml"
        text = manifest.read_text(encoding="utf-8")
        body = strip_blocks(text)
        block = render(plugin_dir.name, caps)
        new_text = body + "\n" + block
        same = new_text.strip() == text.strip()
        counts = f"{len(caps['tools'])} tools, {len(caps['hooks'])} hooks, {len(caps['middleware'])} middleware"
        if same:
            print(f"  = {plugin_dir.name}: {counts}")
            continue
        changed += 1
        print(f"  {'~' if opts.dry_run else '+'} {plugin_dir.name}: {counts}")
        if opts.dry_run:
            print("      " + block.replace("\n", "\n      "))
        else:
            manifest.write_text(new_text, encoding="utf-8")
    print(f"\n{changed} manifest(s) {'would change' if opts.dry_run else 'updated'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
