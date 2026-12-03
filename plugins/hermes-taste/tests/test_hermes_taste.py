#!/usr/bin/env python3
"""
End-to-end test for hermes-taste — the vendored taste-skill toolset.

Written the way the rest of this pack is tested: the load-bearing assertions are
"a real script ran and returned its real verdict", not "the call did not raise".
A plugin that registers 12 tools and returns `{"ok": true}` for every one of them
is indistinguishable from a working one until someone checks the output, so
every live case below asserts on the script's OWN evidence:

  * ``start.mjs types`` must print real type pairings with Google Fonts links
  * ``copy-lint.mjs`` must print a per-file summary line with a FAIL/WARN count
  * ``consistency.mjs`` must open the page in a real Chrome and return per-check
    verdicts — and must report a KNOWN-BAD page as failing
  * ``gate.mjs`` must arm a build, keep its marker, and refuse to close it while
    FAILs remain (exit 1), then allow the close when the user says so
  * ``photos/moments/effects/icons`` must read the vendored 40 MB asset library
    and return real ids

Coverage of the failure side matters as much: no-Node, no-Chrome, a bad
project_dir, an unknown action and a blocked ``serve`` must each come back as a
clear error, never as a silent pass.

Usage
    <hermes venv python> plugins/hermes-taste/tests/test_hermes_taste.py
    ... --fast        skip the browser cases (consistency / gate / shoot)
    ... --verbose     print each script's output

Exit code 0 when everything that ran passed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent
REPO_DIR = PLUGIN_DIR.parent.parent
sys.path.insert(0, str(PLUGIN_DIR))

RESULTS: List[Dict[str, Any]] = []
VERBOSE = False
FAST = False


# ── tiny test harness (stdlib only, no pytest dependency) ────────────────────
def check(name: str, fn) -> None:
    started = time.time()
    try:
        detail = fn() or ""
        RESULTS.append({"name": name, "ok": True, "detail": str(detail), "s": time.time() - started})
        print(f"  PASS  {name}" + (f"  — {detail}" if detail else ""))
    except SkipTest as exc:
        RESULTS.append({"name": name, "ok": True, "skipped": True, "detail": str(exc), "s": 0})
        print(f"  SKIP  {name}  — {exc}")
    except AssertionError as exc:
        RESULTS.append({"name": name, "ok": False, "detail": str(exc), "s": time.time() - started})
        print(f"  FAIL  {name}  — {exc}")
    except Exception as exc:  # noqa: BLE001 - report, never abort the suite
        RESULTS.append(
            {"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}", "s": time.time() - started}
        )
        print(f"  ERROR {name}  — {type(exc).__name__}: {exc}")
        if VERBOSE:
            traceback.print_exc()


class SkipTest(RuntimeError):
    pass


def require(cond: Any, message: str) -> None:
    if not cond:
        raise AssertionError(message)


# ── plugin import + fake registration context ────────────────────────────────
def load_plugin():
    """Import the plugin the way Hermes does: by module file, not by package."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "hermes_taste_under_test", PLUGIN_DIR / "__init__.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


class FakeCtx:
    """Collects what register() asks for, and fails on the shapes Hermes rejects."""

    def __init__(self) -> None:
        self.tools: Dict[str, Dict[str, Any]] = {}
        self.commands: Dict[str, Dict[str, Any]] = {}
        self.hooks: List[str] = []
        self.middlewares: List[str] = []

    def register_tool(self, name, toolset, schema, handler, **kwargs):
        require(isinstance(schema, dict), f"{name}: schema must be a dict")
        require(isinstance(schema.get("parameters"), dict), f"{name}: schema['parameters'] must be a dict")
        require(schema["parameters"].get("type") == "object", f"{name}: parameters must be an object schema")
        require(callable(handler), f"{name}: handler must be callable")
        require(bool(toolset), f"{name}: toolset is required")
        require(name not in self.tools, f"duplicate tool {name}")
        self.tools[name] = {
            "toolset": toolset,
            "schema": schema,
            "handler": handler,
            "description": kwargs.get("description", ""),
            "emoji": kwargs.get("emoji", ""),
        }

    def register_command(self, name, handler, description="", args_hint=""):
        require(callable(handler), f"command {name}: handler must be callable")
        self.commands[name] = {"handler": handler, "description": description}

    def register_hook(self, name, handler):
        self.hooks.append(name)

    def register_middleware(self, name, handler):
        self.middlewares.append(name)


MODULE = None
CTX = None


def _module():
    global MODULE
    if MODULE is None:
        MODULE = load_plugin()
    return MODULE


def _ctx() -> FakeCtx:
    global CTX
    if CTX is None:
        CTX = FakeCtx()
        _module().register(CTX)
    return CTX


def call(tool: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Dispatch a registered tool exactly like tools/registry.dispatch does."""
    entry = _ctx().tools[tool]
    raw = entry["handler"](args or {})
    require(isinstance(raw, str), f"{tool} returned {type(raw).__name__}, registry requires str")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise AssertionError(f"{tool} returned non-JSON: {raw[:400]}")


def project(files: Optional[Dict[str, str]] = None) -> Path:
    """A throwaway project folder, with the skill's assets linked in so the
    pages' relative asset links resolve exactly as they do in a real build."""
    root = Path(tempfile.mkdtemp(prefix="taste-test-"))
    assets = _module().SKILL_DIR / "assets"
    try:
        os.symlink(assets, root / "assets")
    except OSError:
        pass
    for name, body in (files or {}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


# ── fixtures ────────────────────────────────────────────────────────────────
CLEAN_PAGE = """<!doctype html>
<html lang="en" data-type="place">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Riverside Bakehouse: bread for the neighbourhood</title>
<meta name="page-type" content="place">
<meta name="site-kind" content="other">
<meta name="page-kind" content="place">
<meta name="description" content="A bakery in Ribeira, Porto. Sourdough baked every morning, sold over the counter.">
<link rel="stylesheet" href="assets/system.css">
<link rel="stylesheet" href="assets/layout/layout.css">
<style>
  :root { --bg:#f6f2ea; --ink:#1d1c1a; --accent:#8a3b1f; --surface:#fffdf8; --muted:#6b6459; }
  body { background:var(--bg); color:var(--ink); font-family: Georgia, serif; margin:0; }
  .wrap { max-width:1200px; margin:0 auto; padding:0 32px; }
  section { min-height:100vh; display:flex; flex-direction:column; justify-content:center; }
  h1 { font-size:64px; line-height:1.05; margin:0 0 16px; }
  p { font-size:18px; line-height:1.6; max-width:56ch; }
  header a { color:var(--ink); text-decoration:none; margin-right:24px; }
  footer { padding:48px 0; border-top:1px solid #ddd6c9; }
</style>
</head>
<body>
<header><div class="wrap"><nav><a href="#about">About</a><a href="#visit">Visit</a></nav></div></header>
<main>
  <section id="hero"><div class="wrap"><h1>Sourdough, baked before the street wakes.</h1>
    <p>We mill, we proof, we bake. The door opens at seven and the first loaves go on the shelf still warm.</p>
    <a href="#visit">Find the door</a></div></section>
  <section id="about"><div class="wrap"><h2>One oven, one recipe, twenty years</h2>
    <p>The same starter has been fed every morning since 2004. Nothing else goes into it but flour and water.</p></div></section>
  <section id="visit"><div class="wrap"><h2>Rua da Ribeira, Porto</h2>
    <p>Open Tuesday to Saturday, seven until two. Bread, pastries, coffee at the counter.</p>
    <a href="mailto:hello@example.com">Write to us</a></div></section>
</main>
<footer><div class="wrap"><p>Riverside Bakehouse, Rua da Ribeira, Porto. All rights reserved 2026.</p></div></footer>
</body>
</html>
"""

# ── structural checks ───────────────────────────────────────────────────────
def case_manifest() -> str:
    import yaml  # type: ignore

    data = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
    for key in ("name", "version", "description", "author", "license", "type", "entry"):
        require(key in data, f"plugin.yaml missing {key}")
    require(data["name"] == "hermes-taste", f"name is {data['name']!r}")
    require(data["entry"] == "__init__.py", "entry must be __init__.py")
    require((PLUGIN_DIR / data["entry"]).is_file(), "entry file missing")
    require(len(str(data["description"])) <= 1024, "description too long")
    return f"{data['name']} {data['version']}"


def case_registers_twelve_tools() -> str:
    ctx = _ctx()
    expected = {
        "taste_status", "taste_guide", "taste_start", "taste_gate", "taste_check",
        "taste_copy", "taste_perf", "taste_effects", "taste_moments", "taste_photos",
        "taste_icons", "taste_shoot",
    }
    require(set(ctx.tools) == expected, f"tool set mismatch: {sorted(set(ctx.tools) ^ expected)}")
    require(all(t["toolset"] == "taste" for t in ctx.tools.values()), "every tool must be in toolset 'taste'")
    require("taste" in ctx.commands, "/taste command not registered")
    for name, entry in ctx.tools.items():
        require(bool(entry["description"]), f"{name} has no description")
        require(len(entry["description"]) > 40, f"{name} description too thin to guide a model")
    return f"{len(ctx.tools)} tools + /taste"


def case_skill_vendored_intact() -> str:
    mod = _module()
    upstream = json.loads((PLUGIN_DIR / "UPSTREAM.json").read_text(encoding="utf-8"))
    files = [p for p in mod.SKILL_DIR.rglob("*") if p.is_file()]
    require(len(files) == upstream["files"], f"{len(files)} files, expected {upstream['files']}")
    total = sum(p.stat().st_size for p in files)
    require(total == upstream["bytes"], f"{total} bytes, expected {upstream['bytes']} (skill folder modified?)")
    for name in mod.SCRIPTS:
        require((mod.SCRIPTS_DIR / name).is_file(), f"script missing: {name}")
    refs = list(mod.REFERENCES_DIR.glob("*.md"))
    require(len(refs) >= 20, f"only {len(refs)} references vendored")
    for required in ("layout-v4.md", "copy.md", "sections.md", "photos.md", "moments.md", "perf.md", "gate.md"):
        require((mod.REFERENCES_DIR / required).is_file(), f"reference missing: {required}")
    require((mod.SKILL_DIR / "assets" / "system.css").is_file(), "assets/system.css missing")
    require((mod.SKILL_DIR / "library" / "palettes.json").is_file(), "library/palettes.json missing")
    return f"{len(files)} files, {total // 1024 // 1024} MB, {len(refs)} references"


def case_skill_md_frontmatter() -> str:
    mod = _module()
    text = (mod.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    require(text.startswith("---"), "SKILL.md must open with YAML frontmatter")
    head = text.split("---")[1]
    require("name: design-taste-frontend" in head, "upstream skill name changed")
    require("description:" in head, "frontmatter has no description")
    require(len(text) > 20000, "SKILL.md is suspiciously short")
    return f"{len(text)} chars"


def case_node_and_chrome_reported() -> str:
    mod = _module()
    info = mod._node_info()
    require(info.get("path"), f"node not resolved: {info}")
    major = int(str(info["version"]).split(".")[0])
    require(major >= 22, f"node {info['version']} is too old for the scripts (need 22+)")
    chrome = mod._chrome_info()
    require(chrome.get("ok"), f"chrome not usable: {chrome.get('detail')}")
    require(Path(chrome["chrome_path"]).is_file(), "resolved CHROME_PATH does not exist")
    require(chrome["mode"] in ("sandbox", "no-sandbox"), f"unexpected mode {chrome['mode']}")
    return f"node {info['version']} at {info['path']}; chrome {chrome['mode']}"


def case_status_tool() -> str:
    ctx = _ctx()
    payload = call("taste_status", {"project_dir": str(project())})
    require(payload.get("ok") is True, f"status not ok: {payload}")
    require(payload["node"]["ok"] is True, "status says node is not ok")
    require(payload["chrome"]["ok"] is True, "status says chrome is not ok")
    require(payload["skill"]["scripts_missing"] == [], f"missing scripts: {payload['skill']['scripts_missing']}")
    require(payload["skill"]["upstream"]["commit"].startswith("952435f"), "upstream commit not surfaced")
    require(payload["build"]["armed"] is False, "a fresh project must not look armed")
    return f"node {payload['node']['version']}, chrome {payload['chrome']['mode']}"


def case_guide() -> str:
    index = call("taste_guide", {"topic": "list"})
    require(index.get("ok") is True, f"guide list failed: {index}")
    require("layout-v4.md" in index["references"], "layout-v4.md not listed")
    skill = call("taste_guide", {"topic": "skill"})
    require("House rules" in skill["content"], "SKILL.md body not returned")
    ref = call("taste_guide", {"topic": "layout-v4"})
    require(ref["ok"] is True and len(ref["content"]) > 2000, "layout-v4 reference not returned")
    bad = call("taste_guide", {"topic": "no-such-reference"})
    require(bad.get("ok") is False, "an unknown topic must be an error")
    return f"{len(index['references'])} references"


# ── live script cases ───────────────────────────────────────────────────────
def case_start_types() -> str:
    payload = call("taste_start", {"action": "types", "page": "place", "project_dir": str(project())})
    require(payload.get("ok") is True, f"types failed: {payload.get('output', payload)[:400]}")
    out = payload["output"]
    require("fonts.googleapis.com" in out, "no Google Fonts links in the output")
    require(out.count("suits:") >= 3, "fewer than three pairings returned")
    return f"{payload['duration_ms']} ms, {out.count('fonts.googleapis.com')} pairings"


def case_start_deal() -> str:
    root = project()
    payload = call("taste_start", {"action": "deal", "page": "place", "trade": "bakery", "project_dir": str(root)})
    require(payload.get("ok") is True, f"deal failed: {payload.get('output', payload)[:400]}")
    require(len(payload["output"]) > 200, "deal output suspiciously short")
    require(
        (root / ".taste-skill").exists() or "palette" in payload["output"].lower(),
        "deal printed neither a palette nor a history file",
    )
    return f"{payload['duration_ms']} ms"


def case_start_css() -> str:
    """The real flow: deal a palette + pairing, then print the block for them.
    Ids are parsed from the deal output, never invented, so this case also
    proves `deal` and `css` agree on the same library."""
    import re as _re

    root = project()
    deal = call("taste_start", {"action": "deal", "page": "place", "trade": "bakery", "project_dir": str(root)})
    require(deal.get("ok") is True, f"deal failed: {deal.get('output', deal)[:300]}")
    palette_block, _, type_block = deal["output"].partition("TYPE for")

    def first_id(block: str) -> str:
        for line in block.splitlines():
            match = _re.match(r"^\s{2}([a-z0-9][a-z0-9-]*)\s{2,}[A-Z]", line)
            if match:
                return match.group(1)
        return ""

    palette = first_id(palette_block)
    pairing = first_id(type_block)
    require(palette, "could not read a palette id from `deal`")
    require(pairing, "could not read a type id from `deal`")

    payload = call(
        "taste_start",
        {
            "action": "css",
            "page": "place",
            "palette": palette,
            "type": pairing,
            "radius": "soft",
            "project_dir": str(root),
        },
    )
    require(payload.get("exit_code") == 0, f"css exited {payload.get('exit_code')}: {payload['output'][:400]}")
    require(":root {" in payload["output"], "no :root block printed")
    require("--font-display" in payload["output"], "no display font variable in the block")
    require((root / ".taste-skill" / "history.json").is_file(), "css did not record the choice in history")
    return f"{palette} / {pairing}"


def case_copy_lint_clean_and_dirty() -> str:
    root = project({"index.html": CLEAN_PAGE, "draft.md": "# Hero\n\nElevate your brand with seamless, cutting-edge solutions.\n"})
    clean = call("taste_copy", {"files": "index.html", "kind": "place", "project_dir": str(root)})
    require(clean.get("exit_code") in (0, 1), f"copy-lint crashed: {clean.get('output')[:300]}")
    require("index.html" in clean["output"], "copy-lint did not report the file it read")
    dirty = call("taste_copy", {"files": "draft.md", "kind": "place", "project_dir": str(root)})
    require(dirty.get("exit_code") == 1, f"slop copy should FAIL, got exit {dirty.get('exit_code')}")
    require(
        "FAIL" in dirty["output"] or "copy-" in dirty["output"],
        "no finding id in the slop-copy report",
    )
    return f"clean exit {clean['exit_code']}, slop exit {dirty['exit_code']}"


def case_photos_library() -> str:
    payload = call("taste_photos", {"action": "list", "project_dir": str(project())})
    require(payload.get("ok") is True, f"photos list failed: {payload.get('output')[:300]}")
    require("photographs" in payload["output"], "no photograph count in the listing")
    pick = call(
        "taste_photos",
        {"action": "pick", "trade": "cafe", "sections": "bar,roastery", "count": 2, "seed": "t", "project_dir": str(project())},
    )
    require(pick.get("ok") is True, f"photos pick failed: {pick.get('output')[:300]}")
    require("Photo by" in pick["output"], "picked frames carry no credit line")
    return f"{pick['duration_ms']} ms"


def case_effects_and_moments() -> str:
    effects = call("taste_effects", {"action": "list", "project_dir": str(project())})
    require(effects.get("ok") is True, f"effects list failed: {effects.get('output')[:300]}")
    require("ascii-shade" in effects["output"], "effect ids missing from the listing")
    pick = call(
        "taste_effects",
        {"action": "pick", "page": "software", "palette": "light", "slots": "hero,card", "project_dir": str(project())},
    )
    require(pick.get("ok") is True, f"effects pick failed: {pick.get('output')[:300]}")
    require("hero" in pick["output"], "pick printed no slot")
    moments = call("taste_moments", {"action": "list", "project_dir": str(project())})
    require(moments.get("ok") is True, f"moments list failed: {moments.get('output')[:300]}")
    mpick = call(
        "taste_moments",
        {"action": "pick", "page": "place", "count": 1, "seed": "t", "project_dir": str(project())},
    )
    require(mpick.get("ok") is True, f"moments pick failed: {mpick.get('output')[:300]}")
    return f"effects {len(effects['output'].splitlines())} rows"


def case_icons() -> str:
    payload = call("taste_icons", {"action": "find", "query": "google docs", "project_dir": str(project())})
    require(payload.get("ok") is True, f"icons find failed: {payload.get('output')[:300]}")
    require("google-docs" in payload["output"], "no curated google-docs entry")
    apps = call("taste_icons", {"action": "apps", "project_dir": str(project())})
    require(apps.get("ok") is True and len(apps["output"]) > 200, "apps listing empty")
    return "google-docs resolved"


# ── browser cases (skipped with --fast) ─────────────────────────────────────
def _need_browser() -> None:
    if FAST:
        raise SkipTest("--fast")
    mod = _module()
    chrome = mod._chrome_info()
    if not chrome.get("ok"):
        raise SkipTest(f"no usable chrome: {chrome.get('detail')}")


def case_consistency_flags_a_bad_page() -> str:
    _need_browser()
    mod = _module()
    bad = (mod.SKILL_DIR / "assets" / "starter.html").read_text(encoding="utf-8")
    root = project({"index.html": bad})
    payload = call(
        "taste_check",
        {"target": "index.html", "widths": "1440,390", "quick": True, "json": True, "kind": "place", "project_dir": str(root)},
    )
    require(payload.get("exit_code") is not None, "consistency did not finish")
    require(payload.get("chrome") is not None, "result does not name the chrome mode used")
    require(payload["exit_code"] == 1, f"the placeholder starter must FAIL, got exit {payload['exit_code']}")
    # A JSON summary means the browser really walked the page, not that it bailed.
    require('"checks"' in payload["output"] or "FAIL" in payload["output"], "no check table in the output")
    require("lang" in payload["output"], "the placeholder lang tag was not reported")
    return f"exit 1, {payload['duration_ms'] // 1000}s"


def case_gate_arm_run_close() -> str:
    _need_browser()
    mod = _module()
    bad = (mod.SKILL_DIR / "assets" / "starter.html").read_text(encoding="utf-8")
    root = project({"index.html": bad})

    armed = call(
        "taste_gate",
        {
            "mode": "arm",
            "page": "index.html",
            "kind": "place",
            "category": "a bakery",
            "primary": "Visit the shop",
            "project_dir": str(root),
        },
    )
    require(armed.get("ok") is True, f"arm failed: {armed.get('output')}")
    require((root / ".taste-skill" / "build.json").is_file(), "arm wrote no build marker")

    status = call("taste_gate", {"mode": "status", "project_dir": str(root)})
    require(status["build"]["armed"] is True, f"status does not see the armed build: {status['build']}")

    run = call("taste_gate", {"mode": "run", "project_dir": str(root)})
    require(run.get("exit_code") == 1, f"a placeholder page must not pass the gate (exit {run.get('exit_code')})")
    require("GATE" in run["output"], "no GATE verdict line")
    require("FAIL" in run["output"], "no FAIL lines in the gate output")

    done = call(
        "taste_gate",
        {"mode": "done", "done_text": "ship it as it is", "project_dir": str(root)},
    )
    require(done.get("ok") is True, f"done failed: {done.get('output')}")
    after = call("taste_gate", {"mode": "status", "project_dir": str(root)})
    require(after["build"]["armed"] is False, "the build is still armed after closing it")
    return f"blocked with exit {run['exit_code']}, then closed"


def case_perf_runs() -> str:
    _need_browser()
    root = project({"index.html": CLEAN_PAGE})
    payload = call(
        "taste_perf",
        {"target": "index.html", "widths": [390], "runs": 1, "project_dir": str(root), "timeout": 420},
    )
    require(payload.get("exit_code") in (0, 1), f"perf did not reach a verdict: {payload.get('output','')[:400]}")
    require("FCP" in payload["output"] or "bytes" in payload["output"].lower(), "no measurements reported")
    return f"exit {payload['exit_code']}"


# ── failure paths ───────────────────────────────────────────────────────────
def case_errors_are_honest() -> str:
    seen = []

    payload = call("taste_start", {"action": "explode"})
    require(payload.get("ok") is False and "action must be" in payload["error"], f"bad action not rejected: {payload}")
    seen.append("bad action")

    payload = call("taste_start", {"action": "types", "page": "place", "project_dir": "/nope/not/a/dir"})
    require(payload.get("ok") is False and "not a directory" in payload["error"], f"bad project_dir not rejected: {payload}")
    seen.append("bad dir")

    payload = call("taste_check", {"target": ""})
    require(payload.get("ok") is False and "target is required" in payload["error"], f"empty target not rejected: {payload}")
    seen.append("empty target")

    payload = call("taste_effects", {"action": "serve"})
    require(payload.get("ok") is False and "blocks forever" in payload["error"], f"serve not refused: {payload}")
    seen.append("serve refused")

    payload = call("taste_guide", {"topic": "does-not-exist"})
    require(payload.get("ok") is False, "unknown guide topic accepted")
    seen.append("bad topic")

    payload = call("taste_photos", {"action": "fetch"})
    require(payload.get("ok") is False and "ids" in payload["error"], "fetch without ids accepted")
    seen.append("fetch without ids")

    payload = call("taste_icons", {"action": "find"})
    require(payload.get("ok") is False and "query" in payload["error"], "find without a query accepted")
    seen.append("find without query")

    payload = call("taste_shoot", {"url": ""})
    require(payload.get("ok") is False and "url is required" in payload["error"], "shoot without a url accepted")
    seen.append("shoot without url")

    return f"{len(seen)} failure paths"


def case_extra_args_guarded() -> str:
    payload = call(
        "taste_copy",
        {"files": "x.html", "extra_args": ["--json\nrm -rf /"], "project_dir": str(project())},
    )
    require(payload.get("ok") is False and "may not contain" in payload["error"], f"newline in extra_args accepted: {payload}")
    payload = call("taste_copy", {"files": "x.html", "extra_args": [7]})
    require(payload.get("ok") is False, "non-string extra_args accepted")
    return "newline + non-string rejected"


def case_missing_node_is_reported() -> str:
    """A box with no Node must produce an actionable error, not a silent pass.

    Simulated by starving the resolver's candidate list (PATH tricks are not
    enough on a machine that keeps node under ~/.hermes/tools), then confirming
    both the resolver and a tool surface the same explanation."""
    mod = _module()
    saved_candidates = mod._node_candidates
    try:
        mod._node_candidates = lambda: []  # type: ignore[assignment]
        mod._NODE_CACHE.clear()
        info = mod._node_info(refresh=True)
        require(info.get("ok") is False, f"resolver claimed node is usable: {info}")
        require("Node" in (info.get("error") or ""), f"no actionable error: {info}")
        result = call("taste_start", {"action": "types", "page": "place"})
        require(result.get("ok") is False, f"tool did not fail: {result}")
        require("Node" in (result.get("error") or ""), f"tool error is not actionable: {result.get('error')}")
    finally:
        mod._node_candidates = saved_candidates  # type: ignore[assignment]
        mod._NODE_CACHE.clear()
        mod._node_info(refresh=True)
    return "reported by the resolver and by the tool"


# ── main ────────────────────────────────────────────────────────────────────
def main() -> int:
    global VERBOSE, FAST
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast", action="store_true", help="skip the browser cases")
    parser.add_argument("--verbose", action="store_true", help="print script output on failure")
    opts = parser.parse_args()
    VERBOSE = opts.verbose
    FAST = opts.fast

    print("hermes-taste test suite")
    print(f"  plugin: {PLUGIN_DIR}")
    print(f"  fast:   {FAST}")
    print()

    print("structure")
    check("plugin.yaml manifest", case_manifest)
    check("12 tools registered in toolset 'taste'", case_registers_twelve_tools)
    check("vendored skill intact", case_skill_vendored_intact)
    check("SKILL.md frontmatter", case_skill_md_frontmatter)

    print("\nenvironment")
    check("node 22+ and chrome resolved", case_node_and_chrome_reported)
    check("taste_status reports readiness", case_status_tool)
    check("taste_guide reads the rules", case_guide)

    print("\nlive scripts")
    check("start.mjs types", case_start_types)
    check("start.mjs deal", case_start_deal)
    check("start.mjs css", case_start_css)
    check("copy-lint.mjs clean + slop", case_copy_lint_clean_and_dirty)
    check("photos.mjs list + pick", case_photos_library)
    check("effects.mjs + moments.mjs", case_effects_and_moments)
    check("icons.mjs find + apps", case_icons)

    print("\nbrowser (real Chrome)")
    check("consistency.mjs flags a bad page", case_consistency_flags_a_bad_page)
    check("gate.mjs arm → run → done", case_gate_arm_run_close)
    check("perf.mjs measures", case_perf_runs)

    print("\nfailure paths")
    check("honest errors", case_errors_are_honest)
    check("extra_args guarded", case_extra_args_guarded)
    check("missing node reported", case_missing_node_is_reported)

    ok = [r for r in RESULTS if r["ok"]]
    failed = [r for r in RESULTS if not r["ok"]]
    skipped = [r for r in ok if r.get("skipped")]
    print()
    print(f"{len(ok) - len(skipped)} passed, {len(skipped)} skipped, {len(failed)} failed")
    if failed:
        print("\nfailures:")
        for row in failed:
            print(f"  - {row['name']}: {row['detail']}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
