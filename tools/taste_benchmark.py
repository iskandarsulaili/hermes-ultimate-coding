#!/usr/bin/env python3
"""
Benchmark every hermes-taste tool, cold and warm, and print a table you can
paste into a report.

Why both numbers matter: the first call in a process pays for Node/Chrome
resolution and the Chrome sandbox probe (a few hundred ms to seconds); every
later call reuses the caches. A regression in either shows up here, and a
browser tool that got slower than its budget is visible without reading code.

    python3 tools/taste_benchmark.py            # non-browser tools only
    python3 tools/taste_benchmark.py --browser   # + checker / gate / perf / shoot
    python3 tools/taste_benchmark.py --json out.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins" / "hermes-taste"

STARTER = Path("<skill>/assets/starter.html")


def load_plugin():
    spec = importlib.util.spec_from_file_location("taste_bench", PLUGIN / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Ctx:
    def __init__(self):
        self.tools = {}

    def register_tool(self, name, toolset, schema, handler, **kw):
        self.tools[name] = handler

    def register_command(self, *a, **k):
        pass


def project(mod) -> Path:
    root = Path(tempfile.mkdtemp(prefix="taste-bench-"))
    try:
        os.symlink(mod.SKILL_DIR / "assets", root / "assets")
    except OSError:
        pass
    shutil.copy(mod.SKILL_DIR / "assets" / "starter.html", root / "index.html")
    return root


def timeit(fn, *args, **kwargs) -> tuple:
    started = time.perf_counter()
    payload = json.loads(fn(*args, **kwargs))
    return (time.perf_counter() - started) * 1000.0, payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser", action="store_true", help="include checker/gate/perf/shoot")
    ap.add_argument("--json", help="also write the results here")
    opts = ap.parse_args()

    mod = load_plugin()
    ctx = Ctx()
    mod.register(ctx)
    tools = ctx.tools
    root = project(mod)
    rows = []

    def run(label, tool, args, key="ok"):
        ms_cold, payload = timeit(tools[tool], dict(args))
        ms_warm, _ = timeit(tools[tool], dict(args))
        ok = payload.get("ok") if key == "ok" else payload.get("exit_code") == 0
        rows.append({"op": label, "tool": tool, "cold_ms": round(ms_cold, 1),
                     "warm_ms": round(ms_warm, 1), "ok": bool(ok),
                     "exit": payload.get("exit_code")})
        print(f"  {label:<34} cold {ms_cold:8.1f} ms   warm {ms_warm:8.1f} ms   "
              f"{'ok' if ok else 'exit ' + str(payload.get('exit_code'))}")

    print("non-browser")
    run("taste_status (cold=probe)", "taste_status", {"project_dir": str(root), "refresh": True})
    run("taste_status (warm)", "taste_status", {"project_dir": str(root)})
    run("taste_guide SKILL.md", "taste_guide", {"topic": "skill"})
    run("taste_guide reference", "taste_guide", {"topic": "layout-v4"})
    run("taste_start types", "taste_start", {"action": "types", "page": "place", "project_dir": str(root)})
    run("taste_start deal", "taste_start", {"action": "deal", "page": "place", "trade": "bakery", "project_dir": str(root)})
    run("taste_copy", "taste_copy", {"files": "index.html", "kind": "place", "project_dir": str(root)})
    run("taste_photos list", "taste_photos", {"action": "list", "project_dir": str(root)})
    run("taste_photos pick", "taste_photos", {"action": "pick", "trade": "cafe", "sections": "bar,roastery",
                                              "count": 2, "seed": "b", "project_dir": str(root)})
    run("taste_effects list", "taste_effects", {"action": "list", "project_dir": str(root)})
    run("taste_effects pick", "taste_effects", {"action": "pick", "page": "software", "palette": "light",
                                                "slots": "hero,card", "project_dir": str(root)})
    run("taste_moments list", "taste_moments", {"action": "list", "project_dir": str(root)})
    run("taste_moments pick", "taste_moments", {"action": "pick", "page": "place", "count": 1,
                                                "seed": "b", "project_dir": str(root)})
    run("taste_icons find", "taste_icons", {"action": "find", "query": "google docs", "project_dir": str(root)})
    run("taste_icons apps", "taste_icons", {"action": "apps", "project_dir": str(root)})

    if opts.browser:
        print("\nbrowser (real Chrome)")
        run("taste_check (1 width, quick)", "taste_check",
            {"target": "index.html", "widths": "1440", "quick": True, "json": True,
             "kind": "place", "project_dir": str(root), "timeout": 600}, key="exit")
        run("taste_gate arm", "taste_gate",
            {"mode": "arm", "page": "index.html", "kind": "place", "category": "a bakery",
             "primary": "Visit", "project_dir": str(root), "timeout": 600}, key="exit")
        run("taste_gate run", "taste_gate",
            {"mode": "run", "project_dir": str(root), "timeout": 900}, key="exit")
        run("taste_gate done", "taste_gate",
            {"mode": "done", "done_text": "benchmark closed the build", "project_dir": str(root)},
            key="exit")
        run("taste_perf (390, 1 run)", "taste_perf",
            {"target": "index.html", "widths": [390], "runs": 1, "project_dir": str(root),
             "timeout": 600}, key="exit")
        run("taste_shoot (no tiles)", "taste_shoot",
            {"url": "index.html", "out": "shots/bench.png", "no_tiles": True,
             "project_dir": str(root), "timeout": 600}, key="exit")

    if opts.json:
        Path(opts.json).write_text(json.dumps(rows, indent=2), encoding="utf-8")
        print(f"\nwrote {opts.json}")
    print(f"\n{len(rows)} operations measured")
    return 0


if __name__ == "__main__":
    sys.exit(main())
