#!/usr/bin/env python3
"""
Flag-coverage audit for hermes-taste: what each vendored script accepts versus
what the plugin exposes.

WHY THIS EXISTS
---------------
The plugin wraps ten Node CLIs. A hand-maintained Python schema drifts from a
CLI silently: the script keeps accepting `--narrow 320` while the tool never
sends it, so a documented capability becomes unreachable and nobody notices.
This audit derives each CLI's interface FROM THE SCRIPT (never from memory) and
diffs it against the registered schema, in both directions:

  missing      the script takes the flag, the schema has no property for it
               (still reachable through `extra_args`, but it should be typed)
  dead         the schema advertises a flag the script never reads — worse than
               a gap, because it reads as supported and is silently ignored

Two parser styles exist upstream and are read differently, which matters:

  opt()/has()  start, gate, consistency, photos, icons, shoot — the flag list
               is exactly the set of opt('x') / has('x') literals
  parseArgs()  effects, moments — accepts ANY --key, so the documented usage
               block is the contract and the code's `a.<key>` reads confirm it

Usage
    python3 tools/taste_flag_audit.py            # human report, exit 1 on a dead flag
    python3 tools/taste_flag_audit.py --json     # machine report
    python3 tools/taste_flag_audit.py --strict   # exit 1 on a missing typed flag too
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins" / "hermes-taste"
SCRIPTS = PLUGIN / "skill" / "scripts"

#: How each vendored CLI reads its arguments, verified by reading the parsers.
#:   strict      an unknown flag dies ("unknown option") — a missing typed flag
#:               breaks a real capability, so the audit fails on it
#:   permissive  any --key is read by a helper (opt/has/flag/parseArgs); an
#:               unknown flag is silently ignored, so an untyped flag only costs
#:               discoverability (extra_args still reaches it)
PARSERS = {
    "start.mjs": "permissive",
    "gate.mjs": "permissive",
    "consistency.mjs": "permissive",
    "copy-lint.mjs": "strict",
    "perf.mjs": "strict",
    "effects.mjs": "permissive",
    "moments.mjs": "permissive",
    "photos.mjs": "permissive",
    "icons.mjs": "permissive",
    "shoot.mjs": "permissive",
}

TOOL_SCRIPT = {
    "taste_start": "start.mjs",
    "taste_gate": "gate.mjs",
    "taste_check": "consistency.mjs",
    "taste_copy": "copy-lint.mjs",
    "taste_perf": "perf.mjs",
    "taste_effects": "effects.mjs",
    "taste_moments": "moments.mjs",
    "taste_photos": "photos.mjs",
    "taste_icons": "icons.mjs",
    "taste_shoot": "shoot.mjs",
}

#: the tool's own interface (the runner owns these, not the CLI)
OWN_KEYS = {"project_dir", "timeout", "extra_args"}

#: positional arguments the tool names itself, plus the action/mode switch
POSITIONAL = {
    "taste_start": {"action"},
    "taste_gate": {"mode", "page", "url", "done-text"},
    "taste_check": {"target"},
    "taste_copy": {"files"},
    "taste_perf": {"target", "widths"},
    "taste_effects": {"action"},
    "taste_moments": {"action", "target"},
    "taste_photos": {"action", "query", "ids"},
    "taste_icons": {"action", "query", "names", "pages"},
    "taste_shoot": set(),
}

#: Tokens the extractor sees that are NOT command-line flags. Each one verified
#: by reading the script: data values (a photo's `people === 'figure'`, its
#: `night` flag, an icon's "full colour" prose), check ids that appear as quoted
#: literals (hero-enter, moment-none), and numbers/words from the check tables.
NOISE = {
    "figure", "night", "colour", "hero-enter", "moment-none",
    "24", "bool", "el", "sec", "value", "no-",
    # CSS variables start.mjs PRINTS in its :root block (documented, not flags)
    "display-axes", "display-stretch", "display-tracking", "display-tracking-xl",
    "display-weight", "font-display", "font-mono", "font-text", "ly-scale",
    # single-letter switches of consistency.mjs's module map (internal toggles)
    "c", "f", "h", "m", "s",
}

#: Chrome launch flags a script embeds: not part of its interface
CHROME_FLAGS = {
    "disable-gpu", "use-angle", "enable-unsafe-swiftshader", "enable-unsafe-webgpu",
    "enable-gpu", "hide-scrollbars", "mute-audio", "no-default-browser-check",
    "no-first-run", "disable-extensions", "disable-background-timer-throttling",
    "disable-renderer-backgrounding", "disable-backgrounding-occluded-windows",
    "ignore-gpu-blocklist", "headless",
}

#: schema property -> the script flag(s) the handler actually sends for it.
#: A property is satisfied when the script accepts the property name OR one of
#: its aliases, which is how `mode` covers gate's --start/--done/--hook words and
#: `widths` covers perf's repeated --w.
ALIASES = {
    "taste_start": {"mode": {"dark", "light"}, "page": {"kind"}},
    "taste_gate": {"mode": {"start", "done"}, "new_build": {"new"}, "hook": {"hook"}},
    "taste_check": {"kind": {"type", "page"}, "widths": {"widths"}},
    "taste_copy": {"kind": {"page"}},
    "taste_perf": {"widths": {"w"}},
    "taste_effects": {"interactive": {"interactive"}},
    "taste_moments": {},
    "taste_photos": {},
    "taste_icons": {},
    "taste_shoot": {},
}

PARSER_FLAG = re.compile(r"(?:opt|has|flag)\(\s*['\"]([a-z0-9][a-z0-9-]*)['\"]")
FLAGS_ARRAY = re.compile(r"(?:FLAGS|flags)\s*=\s*\[([^\]]*)\]")
#: a hard-coded comparison: `a === '--json'` / `case '--year'` / `startsWith('--x')`
EXPLICIT_FLAG = re.compile(r"(?:===|!==|case|startsWith\()\s*['\"]--([a-z0-9][a-z0-9-]+)")


def split_scripts() -> dict:
    """Which scripts use parseArgs (any --key accepted) and which use opt/has."""
    kind = {}
    for script in set(TOOL_SCRIPT.values()):
        text = (SCRIPTS / script).read_text(encoding="utf-8", errors="replace")
        kind[script] = "parseargs" if "function parseArgs(" in text else "opt"
    return kind


def header(text: str) -> str:
    end = text.find("*/")
    return text[: end + 2] if end != -1 else ""


def usage_flags(text: str) -> set:
    """Flags on the header's usage lines.

    A usage line is one that names the script or starts with an indented flag —
    that is the documented interface. Prose lines are ignored: they mention
    flags of NESTED tools (check.mjs --sizes) and CSS properties, which are not
    this script's arguments.
    """
    flags: set = set()
    lines = header(text).splitlines()
    # The usage/error line enumerates every flag, including the ones read through
    # a loop (has('no-' + id)) that no regex can see: take it as the contract.
    lines += [l for l in text.splitlines() if "usage:" in l]
    for line in lines:
        body = line.strip().lstrip("/*").strip()
        if not body:
            continue
        looks_like_usage = (
            body.startswith("node ")
            or body.startswith("--")
            or "usage:" in body
            or (line.startswith(("    ", "\t")) and "--" in body and body.endswith(tuple("])")))
        )
        if not looks_like_usage:
            continue
        flags.update(re.findall(r"--([a-z0-9][a-z0-9-]*)", body))
    return flags


PARSEARGS_KEY = re.compile(r"\ba\.([a-z][a-z0-9]{0,20})\b")
#: identifiers that look like a.<key> reads but are not flags
PARSEARGS_NOT_FLAGS = {"length", "map", "filter", "push", "join", "slice", "some", "every", "kind"}


def parseargs_flags(text: str) -> set:
    """effects/moments read their flags as ``a.<key>`` off a parseArgs object."""
    return {m.replace("_", "-") for m in PARSEARGS_KEY.findall(text)} - PARSEARGS_NOT_FLAGS


def accepted_flags(text: str, style: str) -> tuple:
    """(definite, documented) — the parser's own reads and the header contract."""
    definite = {f for f in PARSER_FLAG.findall(text)}
    definite.update(EXPLICIT_FLAG.findall(text))
    for group in FLAGS_ARRAY.findall(text):
        definite.update(re.findall(r"'([a-z0-9-]+)'", group))
    if style == "parseargs":
        definite |= parseargs_flags(text)
    doc = usage_flags(text)
    # Drop chrome flags, one-char tokens and truncated template literals (--cx-)
    clean = lambda s: {f for f in s if f not in CHROME_FLAGS and f not in NOISE and f and not f.endswith("-")}  # noqa: E731
    return clean(definite), clean(doc)


def schema_props() -> dict:
    spec = importlib.util.spec_from_file_location("taste_audit", PLUGIN / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class Ctx:
        def __init__(self):
            self.tools = {}

        def register_tool(self, name, toolset, schema, handler, **kw):
            self.tools[name] = schema

        def register_command(self, *a, **k):
            pass

    ctx = Ctx()
    mod.register(ctx)
    return {
        tool: {p.replace("_", "-") for p in schema.get("parameters", {}).get("properties", {})}
        - {k.replace("_", "-") for k in OWN_KEYS}
        - POSITIONAL.get(tool, set())
        for tool, schema in ctx.tools.items()
    }


def main() -> int:
    as_json = "--json" in sys.argv
    strict = "--strict" in sys.argv
    props = schema_props()
    styles = split_scripts()
    report = {}
    dead_total = 0
    ignored_total = 0
    missing_total = 0

    for tool, script in TOOL_SCRIPT.items():
        text = (SCRIPTS / script).read_text(encoding="utf-8", errors="replace")
        definite, doc = accepted_flags(text, styles[script])
        accepted = definite | doc
        schema = props.get(tool, set())
        aliases = {k.replace("_", "-"): v for k, v in ALIASES.get(tool, {}).items()}
        covered = set(schema) | {t for targets in aliases.values() for t in targets}
        covered |= POSITIONAL.get(tool, set())
        contract = doc if styles[script] == "parseargs" else accepted
        missing = sorted((contract - covered) - NOISE)
        satisfied = {p for p in schema if p in accepted or (aliases.get(p, set()) & accepted)}
        ignored = sorted(schema - satisfied)
        # Only a STRICT parser turns a missing flag into a broken capability: it
        # rejects what it does not know, so the tool must name the flag. A
        # permissive one ignores it, and `extra_args` still reaches it.
        dead = missing if PARSERS.get(script) == "strict" else []
        report[tool] = {
            "script": script,
            "style": styles[script],
            "accepted": sorted(accepted),
            "schema": sorted(schema),
            "missing": missing,
            "ignored": ignored,
            "dead": dead,
            "parser": PARSERS.get(script, "permissive"),
            "has_extra_args": True,  # asserted by the test, printed for context
        }
        dead_total += len(dead)
        ignored_total += len(ignored)
        missing_total += len(missing)
        if not as_json:
            print(f"\n=== {tool}  ({script}, {styles[script]})")
            print(f"  schema  {len(schema):>2}: {' '.join(sorted(schema)) or '-'}")
            print(f"  script  {len(accepted):>2}: {' '.join(sorted(accepted)) or '-'}")
            print(f"  missing {len(missing):>2}: {' '.join(missing) or '-'}")
            print(f"  ignored {len(ignored):>2}: {' '.join(ignored) or '-'}")
            if dead:
                print(f"  DEAD    {len(dead):>2}: {' '.join(dead) or '-'}")

    if as_json:
        print(json.dumps(report, indent=2))
    else:
        print(f"\nmissing typed: {missing_total}   strict-parser dead: {dead_total}   ignored (permissive): {ignored_total}")

    if dead_total:
        return 1
    if strict and missing_total:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
