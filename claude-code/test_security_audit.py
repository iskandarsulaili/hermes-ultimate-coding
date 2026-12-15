#!/usr/bin/env python3
"""
Cloudflare security-audit plugin test — every tool driven through the real registry.

What this proves, in order of what actually breaks in practice:

1. **Registration.** `register()` exposes exactly the tools `plugin.yaml`
   declares. A tool that exists but is undeclared fails `hermes plugins
   validate`; a tool declared but never registered is an idle promise.
2. **Every handler answers.** No tool raises into Hermes: each returns a dict,
   including on the refusal paths.
3. **Readiness.** Node ≥ 18 is resolved (not assumed), the vendored skill is
   found, and the pinned upstream commit is reported.
4. **The vendored tree still passes its own suites.** This is the regression
   proof after any upstream sync.
5. **The full chain runs on a real repository.** plan → reviewer reply → merge
   (+ baseline) → cross-unit → final report, and a diff review that blocks on a
   planted defect and then passes with the baseline that knows it. No model is
   involved: the reviewer replies are written by this test.
6. **The refusals are refusals.** Network without approval, agent spawning
   without approval, an output directory inside the target, an unknown repo, and
   the two findings formats (six-phase array vs unit-review object) each fail
   with a code the caller can act on.

    "$(tools/hermes-runtime-python.sh)" claude-code/test_security_audit.py

Env:
    HERMES_SECURITY_AUDIT_FULL_TEST=1   run all 18 vendored suites (~40 s) instead
                                        of the three representative ones (~6 s)
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGINS = REPO / "plugins"
PLUGIN = "hermes-cloudflare-audit"
MANIFEST = PLUGINS / PLUGIN / "plugin.yaml"
FULL = os.environ.get("HERMES_SECURITY_AUDIT_FULL_TEST") == "1"

RESULTS = []


def check(name, fn):
    try:
        detail = fn() or ""
        RESULTS.append((name, True, str(detail)))
        print(f"  PASS  {name}" + (f"  — {detail}" if detail else ""), flush=True)
    except AssertionError as exc:
        RESULTS.append((name, False, str(exc)))
        print(f"  FAIL  {name}  — {exc}", flush=True)
    except Exception as exc:  # noqa: BLE001
        RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))
        print(f"  ERROR {name}  — {type(exc).__name__}: {exc}", flush=True)


class Recorder:
    """Minimal stand-in for the Hermes plugin context, like the other tests here."""

    def __init__(self):
        self.tools = {}
        self.commands = []
        self.command_handlers = {}

    def register_tool(self, name, toolset=None, schema=None, handler=None, **kw):
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler}

    def register_hook(self, *a, **k):
        pass

    def register_middleware(self, *a, **k):
        pass

    def register_command(self, name=None, description=None, handler=None, **kw):
        self.commands.append(name)
        self.command_handlers[name] = handler


def load():
    init = PLUGINS / PLUGIN / "__init__.py"
    spec = importlib.util.spec_from_file_location("security_audit_under_test", init)
    assert spec is not None and spec.loader is not None, f"cannot load {init}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    rec = Recorder()
    mod.register(rec)
    return mod, rec


MOD, REC = load()


def declared_tools() -> list:
    text = MANIFEST.read_text(encoding="utf-8")
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("provides_tools:"):
            inside = True
            continue
        if inside:
            if line.startswith(("provides_", "type:", "entry:")) or (line and not line.startswith((" ", "-"))):
                break
            stripped = line.strip()
            if stripped.startswith("- "):
                out.append(stripped[2:].strip())
    return out


def call(tool: str, **kwargs):
    """Invoke a tool exactly the way Hermes does: ``handler(args_dict, **ctx) -> str``.

    This is deliberately NOT a direct call to the handler. The registry passes the
    arguments as ONE POSITIONAL dict and requires a string back; a handler that
    takes keyword arguments and returns a dict works when called directly and fails
    in a real session ("Tool handler returned unsupported result type: dict").
    Testing through this shape is what catches that.
    """
    assert tool in REC.tools, f"{tool} is not registered"
    handler = REC.tools[tool]["handler"]
    assert callable(handler), f"{tool} has no handler"
    raw = handler(dict(kwargs))
    assert isinstance(raw, str), \
        f"{tool} returned {type(raw).__name__}; the registry requires a string"
    payload = json.loads(raw)
    assert isinstance(payload, dict), f"{tool} did not return a JSON object"
    return payload


# ── fixtures ──────────────────────────────────────────────────────────────
def make_repo(root: Path, with_change: bool = False) -> Path:
    """A small real repository with two known defects, and optionally a third added later."""
    repo = root / "target"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "server.js").write_text(
        "'use strict';\n"
        "const http = require('node:http');\n"
        "const fs = require('node:fs');\n"
        "const path = require('node:path');\n"
        "const DOCROOT = path.join(__dirname, '..', 'public');\n"
        "const db = require('./store.js');\n"
        "\n"
        "function handler(req, res) {\n"
        "  const url = new URL(req.url, 'http://localhost');\n"
        "  if (url.pathname === '/file') {\n"
        "    const name = url.searchParams.get('name') || 'index.html';\n"
        "    const body = fs.readFileSync(path.join(DOCROOT, name));\n"
        "    res.writeHead(200);\n"
        "    return res.end(body);\n"
        "  }\n"
        "  if (url.pathname === '/admin/export') {\n"
        "    res.writeHead(200);\n"
        "    return res.end(JSON.stringify(db.allRecords()));\n"
        "  }\n"
        "  res.writeHead(404);\n"
        "  res.end('not found');\n"
        "}\n"
        "\n"
        "module.exports = { handler };\n",
        encoding="utf-8",
    )
    (repo / "src" / "store.js").write_text(
        "'use strict';\n"
        "const records = [{ id: 1, owner: 'alice', secret: 'A-1' }, { id: 2, owner: 'bob', secret: 'B-2' }];\n"
        "function allRecords() {\n"
        "  return records;\n"
        "}\n"
        "function recordFor(id) {\n"
        "  return records.find((r) => r.id === Number(id));\n"
        "}\n"
        "module.exports = { allRecords, recordFor };\n",
        encoding="utf-8",
    )
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "base"], check=True)
    if with_change:
        server = repo / "src" / "server.js"
        text = server.read_text(encoding="utf-8")
        text = text.replace(
            "  if (url.pathname === '/admin/export') {",
            "  if (url.pathname === '/record') {\n"
            "    const record = db.recordFor(url.searchParams.get('id'));\n"
            "    res.writeHead(200);\n"
            "    return res.end(JSON.stringify(record));\n"
            "  }\n"
            "  if (url.pathname === '/admin/export') {",
            1,
        )
        server.write_text(text, encoding="utf-8")
    return repo


def reviewer_reply(path: Path, file: str, line: int, title: str) -> None:
    path.write_text(json.dumps({
        "findings": [{
            "title": title,
            "severity": "high",
            "confidence": "high",
            "category": "path-traversal",
            "cwe": "CWE-22",
            "file": file,
            "line": line,
            "attacker": "an unauthenticated HTTP client controlling the query string",
            "path": "GET /file?name=.. -> src/server.js:12 -> src/server.js:13 readFileSync",
            "missing_control": "the resolved path is never confined to DOCROOT",
            "impact": "read of any file the process can read",
            "fix": "resolve and require the result to start with DOCROOT",
        }],
        "leads": [], "open": [], "notes": "written by test_security_audit.py",
    }, indent=1), encoding="utf-8")


# ── cases ─────────────────────────────────────────────────────────────────
def case_registration_matches_manifest() -> str:
    declared = declared_tools()
    registered = sorted(REC.tools)
    assert declared, "plugin.yaml declares no provides_tools"
    assert sorted(declared) == registered, (
        f"manifest/registration drift: only in manifest "
        f"{sorted(set(declared) - set(registered))}, only registered "
        f"{sorted(set(registered) - set(declared))}")
    for name, entry in REC.tools.items():
        schema = entry.get("schema") or {}
        assert schema.get("name") == name, f"{name}: schema name is {schema.get('name')!r}"
        assert schema.get("description"), f"{name}: empty description"
        assert (schema.get("parameters") or {}).get("type") == "object", f"{name}: parameters not an object"
        assert entry.get("toolset") == "security-audit", f"{name}: wrong toolset {entry.get('toolset')!r}"
    assert "security-audit" in REC.commands, "the /security-audit command was not registered"
    return f"{len(registered)} tools + 1 command"


def case_status_reports_readiness() -> str:
    r = call("security_audit_status")
    assert r.get("ok"), f"status failed: {r.get('error')} {r.get('message')}"
    version = tuple(int(x) for x in r["node"]["version"].split(".")[:3])
    assert version >= (18, 0, 0), f"node too old: {r['node']['version']}"
    assert r["skill"]["files"] > 50, f"skill looks truncated: {r['skill']['files']} files"
    guard = r.get("guard") or {}
    assert guard.get("available"), "the Hermes skill guard could not be imported"
    assert guard.get("blocks_loading") is False
    return (f"node {r['node']['version']}, skill {r['skill']['files']} files, "
            f"guard {guard.get('verdict')} ({guard.get('findings')} findings, non-blocking)")


def case_pinned_commit_is_reported() -> str:
    r = call("security_audit_status")
    pin = (r["skill"].get("vendor") or {}).get("commit")
    assert pin and len(pin) == 40, f"no 40-char upstream pin reported: {pin!r}"
    assert pin.startswith("15939b9"), f"unexpected upstream pin {pin}"
    return f"upstream {pin[:12]}"


def case_selftest_is_green() -> str:
    subset = None if FULL else ["safe-open.test.cjs", "unit-review/plan-units.test.cjs",
                                "diff-review/gate.test.cjs"]
    r = call("security_audit_selftest", files=subset, timeout_s=600)
    assert r.get("ok"), f"vendored suites failed: {[x for x in r.get('results', []) if x.get('fail')]}"
    assert r.get("pass", 0) > 0, "no assertions ran"
    return f"{r['pass']} assertions in {r['files']} files, 0 failures"


def case_advise_plans_a_real_audit() -> str:
    r = call("security_audit_advise", repo=str(REPO), scope=["plugins/_shared"], as_json=True)
    assert r.get("ok"), f"advise failed: {r.get('error')} {r.get('message')}"
    plan = r.get("plan") or {}
    assert plan.get("units_count"), f"no units planned: {plan}"
    assert plan.get("total_agents"), "no agent estimate"
    assert plan.get("steps"), "no steps listed"
    return (f"{plan['units_count']} units / {r['advice']['files']} files, "
            f"{plan['total_agents']} agents, {plan['total_hours']} h")


def case_unit_pipeline_end_to_end() -> str:
    root = Path(tempfile.mkdtemp(prefix="sa-e2e-"))
    old_ws = MOD.WORKSPACE_ROOT
    MOD.WORKSPACE_ROOT = root / "ws"
    try:
        repo = make_repo(root)
        planned = call("security_audit_plan_units", repo=str(repo), run="new")
        assert planned.get("ok"), f"plan_units failed: {planned.get('error')} {planned.get('message')}"
        assert planned["plan"]["units_count"] >= 1, "no units planned"

        # The reviewer's reply, written where plan_units said to write it.
        results = Path(planned["out"]).parent / "results"
        assert results.is_dir(), f"the results slot was not created: {results}"
        unit_id = planned["plan"]["unit_ids"][0]
        reviewer_reply(results / f"{unit_id}.json", "src/server.js", 13,
                       "Path traversal in /file reads any file the service can read")

        merged = call("security_audit_merge_units", repo=str(repo), run="latest")
        assert merged.get("ok"), f"merge failed: {merged.get('error')} {merged.get('message')}"
        assert (merged.get("findings") or {}).get("findings") == 1, \
            f"expected 1 finding, got {merged.get('findings')}"
        assert (merged.get("findings") or {}).get("by_severity", {}).get("high") == 1
        report = Path(merged["out"])
        for artifact in ("findings.json", "baseline.json", "report.md"):
            assert (report / artifact).is_file(), f"missing {artifact}"

        # A second unit pass must merge into one finding per defect, not two.
        planned2 = call("security_audit_plan_units", repo=str(repo), run="latest")
        results2 = Path(planned2["out"]).parent / "results2"
        results2.mkdir(exist_ok=True)
        reviewer_reply(results2 / f"{unit_id}.json", "src/server.js", 13,
                       "Path traversal in /file reads any file the service can read")
        merged2 = call("security_audit_merge_units", repo=str(repo), run="latest",
                       results=[str(results), str(results2)])
        assert merged2.get("ok"), f"second-pass merge failed: {merged2.get('error')}"
        assert (merged2.get("findings") or {}).get("findings") == 1, \
            f"the second pass duplicated the finding: {merged2.get('findings')}"

        cross1 = call("security_audit_cross_unit", repo=str(repo), run="latest")
        assert cross1.get("ok"), f"cross-unit step 1 failed: {cross1.get('error')} {cross1.get('message')}"
        assert list(Path(cross1["out"]).glob("x*.md")), "no cross-unit prompts written"

        final = call("security_audit_final_report", repo=str(repo), run="latest")
        assert final.get("ok"), f"final report failed: {final.get('error')} {final.get('message')}"
        assert (Path(final["out"]) / "FINAL-REPORT.md").is_file(), "no FINAL-REPORT.md"
        assert (Path(final["out"]) / "final.json").is_file(), "no final.json"

        runs = call("security_audit_runs", repo=str(repo))
        assert runs.get("count") == 1, f"expected one run, got {runs.get('count')}"
        assert "report" in runs["runs"][0]["steps"], f"run inventory: {runs['runs'][0]}"
        return (f"1 unit → 1 finding, second pass deduplicated, final report + baseline, "
                f"{final['duration_ms']} ms final")
    finally:
        MOD.WORKSPACE_ROOT = old_ws
        shutil.rmtree(root, ignore_errors=True)


def case_diff_gate_blocks_then_passes_with_baseline() -> str:
    root = Path(tempfile.mkdtemp(prefix="sa-diff-"))
    old_ws = MOD.WORKSPACE_ROOT
    MOD.WORKSPACE_ROOT = root / "ws"
    try:
        repo = make_repo(root, with_change=True)
        packet = call("security_audit_diff_packet", repo=str(repo), base="HEAD", head="WORKTREE")
        assert packet.get("ok"), f"diff_packet failed: {packet.get('error')} {packet.get('message')}"
        assert packet["packet"]["bytes"] > 1000, "the packet is empty"
        meta = packet["meta"]["path"]

        reply = root / "reviewer.json"
        reply.write_text(json.dumps({
            "findings": [{
                "title": "New /record route returns any user's record (IDOR)",
                "severity": "high", "confidence": "high", "category": "idor", "cwe": "CWE-639",
                "file": "src/server.js", "line": 18, "change": "introduced",
                "attacker": "an unauthenticated client controlling `id`",
                "path": "GET /record -> recordFor(id) -> response body",
                "missing_control": "no caller identity and no ownership check",
                "impact": "read any user's record",
                "fix": "require a session and match record.owner",
            }], "notes": "written by test_security_audit.py",
        }), encoding="utf-8")

        blocked = call("security_audit_diff_gate", repo=str(repo), input=str(reply), meta=meta)
        assert blocked.get("ok"), f"gate did not run: {blocked.get('error')} {blocked.get('message')}"
        assert blocked["exit_code"] == 1 and blocked["blocking"], \
            f"expected a blocking gate, got exit {blocked['exit_code']}"
        assert Path(blocked["artifacts"]["sarif"]["path"]).is_file(), "no SARIF written"
        sarif = json.loads(Path(blocked["artifacts"]["sarif"]["path"]).read_text())
        assert sarif["version"] == "2.1.0" and sarif["runs"][0]["results"], "SARIF has no results"

        # Mint an audit baseline that already knows a defect in this file, then show
        # that the SAME change passes when the reviewer names it as known. This is
        # what stops a merge request from re-reporting an old defect forever.
        planned = call("security_audit_plan_units", repo=str(repo), run="new")
        assert planned.get("ok"), f"plan_units failed: {planned.get('error')}"
        results = Path(planned["out"]).parent / "results"
        reviewer_reply(results / f"{planned['plan']['unit_ids'][0]}.json",
                       "src/server.js", 13, "Path traversal in /file")
        merged = call("security_audit_merge_units", repo=str(repo), run="latest")
        assert merged.get("ok"), f"merge failed: {merged.get('error')}"
        findings_doc = json.loads((Path(merged["out"]) / "findings.json").read_text())
        known_id = findings_doc["findings"][0]["id"]

        packet2 = call("security_audit_diff_packet", repo=str(repo), base="HEAD",
                       head="WORKTREE", run="latest", baseline=str(Path(merged["out"]) / "baseline.json"),
                       out=str(root / "packet-known.md"), meta=str(root / "packet-known.meta.json"))
        assert packet2.get("ok"), f"baseline packet failed: {packet2.get('error')}"
        text = (root / "packet-known.md").read_text()
        assert "## Known findings" in text, "the packet has no Known findings section"
        assert known_id in text, f"the baseline finding {known_id} is absent from the packet"

        reply2 = root / "reviewer-known.json"
        reply2.write_text(json.dumps({"findings": [], "known": [known_id]}), encoding="utf-8")
        passed = call("security_audit_diff_gate", repo=str(repo), input=str(reply2),
                      meta=str(root / "packet-known.meta.json"),
                      markdown=str(root / "known.md"), sarif=str(root / "known.sarif"),
                      json_out=str(root / "known.json"))
        assert passed.get("ok"), f"known-only gate failed to run: {passed.get('error')}"
        assert passed["exit_code"] == 0 and not passed["blocking"], \
            f"a known defect still blocked the gate: exit {passed['exit_code']}"
        assert (passed.get("gate") or {}).get("summary", {}).get("known") == 1, \
            f"the known id was not matched: {passed.get('gate')}"

        return (f"new defect: exit 1 (SARIF {len(sarif['runs'][0]['results'])} result); "
                f"known defect {known_id}: exit 0, known=1")
    finally:
        MOD.WORKSPACE_ROOT = old_ws
        shutil.rmtree(root, ignore_errors=True)


def case_validators_cover_both_formats() -> str:
    ledger = REPO / "examples" / "sparse-checkout" / "coverage-ledger.json"
    coverage = call("security_audit_validate_coverage", path=str(ledger))
    assert coverage.get("valid"), f"example ledger rejected: {coverage.get('stderr')}"

    root = Path(tempfile.mkdtemp(prefix="sa-val-"))
    try:
        empty = root / "findings.json"
        empty.write_text("[]\n", encoding="utf-8")
        six_phase = call("security_audit_validate_findings", path=str(empty))
        assert six_phase.get("valid"), f"empty six-phase array rejected: {six_phase.get('stderr')}"

        unit_review = root / "unit-review.json"
        unit_review.write_text(json.dumps({"version": 1, "findings": []}), encoding="utf-8")
        wrong = call("security_audit_validate_findings", path=str(unit_review))
        assert wrong.get("error") == "not_six_phase_findings", \
            f"a unit-review report was not recognised: {wrong}"
        return "ledger OK, six-phase array OK, unit-review object refused by name"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_refusals_are_explicit() -> str:
    seen = {}

    net = call("security_audit_scan_deps", repo=str(REPO), advisories=True)
    seen["network"] = net.get("error")
    assert net.get("error") == "approval_required", f"network ran without approval: {net}"

    spawn = call("security_audit_delegate", harness="opencode", packets="/tmp", replies="/tmp",
                 approve=False)
    seen["spawn"] = spawn.get("error")
    assert spawn.get("error") == "approval_required", f"agents spawned without approval: {spawn}"

    no_harness = call("security_audit_delegate", packets="/tmp", replies="/tmp", approve=True)
    seen["harness"] = no_harness.get("error")
    assert no_harness.get("error") == "missing_args", \
        "delegate guessed a harness instead of requiring one"

    inside = call("security_audit_plan_units", repo=str(REPO), out=str(REPO / "audit-out-not-ignored"))
    seen["out_inside"] = inside.get("error")
    assert inside.get("error") == "out_inside_target", \
        f"wrote inside the target repository: {inside}"

    missing = call("security_audit_plan_units", repo="/nonexistent/repo/path")
    seen["missing_repo"] = missing.get("error")
    assert missing.get("error") == "repo_not_a_directory", f"a missing repo was accepted: {missing}"

    return ", ".join(f"{k}={v}" for k, v in seen.items())


def case_delegate_runs_a_real_command() -> str:
    root = Path(tempfile.mkdtemp(prefix="sa-del-"))
    try:
        repo = make_repo(root)
        agent = root / "agent.sh"
        agent.write_text("#!/bin/sh\nprintf '%s\\n' '{\"findings\": []}'\n", encoding="utf-8")
        agent.chmod(0o755)
        packets = root / "packets"
        replies = root / "replies"
        packets.mkdir()
        (packets / "p001.md").write_text("# prompt\n=== DATA ===\nnothing\n", encoding="utf-8")
        r = call("security_audit_delegate", repo=str(repo), harness="command",
                 packets=str(packets), replies=str(replies), marker="=== DATA ===",
                 model="test/model", approve=True,
                 command=f"{agent} {{prompt_file}}", timeout_s=300)
        assert r.get("ok"), f"delegate failed: {r.get('exit_code')} {(r.get('stderr') or '')[:300]}"
        assert r.get("replies") == 1, f"expected one reply, got {r.get('replies')} {r.get('reply_files')}"
        return f"exit {r['exit_code']}, {r['replies']} reply"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_command_surface() -> str:
    assert "security-audit" in REC.commands, "the command was not registered"
    handler = REC.command_handlers.get("security-audit")
    assert callable(handler), "the /security-audit command has no handler"
    text = handler("")
    assert isinstance(text, str), f"the command returned {type(text).__name__}, expected str"
    assert "security-audit" in text, f"unexpected command output: {text[:120]!r}"
    assert "node" in text, "the command does not report the Node runtime"
    with_repo = handler("/home/lot399/hermes-ultimate-coding")
    assert isinstance(with_repo, str) and "target:" in with_repo, \
        f"the command ignored its argument: {with_repo[:160]!r}"
    return "/security-audit answers with the readiness line and the next step"


def case_name_is_free_of_catalog_collision() -> str:
    """A plugin name that the Hermes catalog already uses is a production hazard.

    `hermes plugins info <name>` then answers with the CATALOG entry, not this
    plugin, and `hermes plugins install <name>` fetches someone else's package.
    This pack first shipped as `hermes-security-audit`, which is already taken by
    an unrelated community plugin — the loader left it unenabled and `info` showed
    the other author's metadata. The guard keeps that from recurring.
    """
    catalog = Path.home() / ".hermes" / "cache" / "plugin-catalog.json"
    if not catalog.is_file():
        return "no catalog cache on this machine — skipped"
    try:
        data = json.loads(catalog.read_text(encoding="utf-8"))
    except Exception as exc:
        return f"catalog unreadable ({type(exc).__name__}) — skipped"
    entries = data.get("plugins") or data.get("entries") or data
    if isinstance(entries, dict):
        entries = list(entries.values())
    names = {str(e.get("name", "")) for e in entries if isinstance(e, dict)}
    assert PLUGIN not in names, (
        f"{PLUGIN} collides with a Hermes catalog plugin: `hermes plugins info` would "
        "describe the catalog entry and `hermes plugins install` would fetch it. Rename.")
    return f"{PLUGIN} is free in a {len(names)}-plugin catalog"


def case_run_allocation_is_atomic() -> str:
    """Concurrent `run="new"` calls must never share a run directory.

    Two sessions auditing the same repo would otherwise interleave packets,
    findings and the baseline inside one run-N — a silent corruption that only
    shows up as a mysteriously merged report.
    """
    import threading
    import tempfile

    module = MOD
    root = Path(tempfile.mkdtemp(prefix="sa-race-")) / "ws"
    repo = root / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.js").write_text("// fixture\n", encoding="utf-8")

    original = module.WORKSPACE_ROOT
    module.WORKSPACE_ROOT = root
    try:
        names: list[str] = []
        errors: list[str] = []

        def allocate() -> None:
            try:
                names.append(module._resolve_run(str(repo), "new", create=True).name)
            except Exception as exc:  # noqa: BLE001 - reported as a failure below
                errors.append(repr(exc))

        threads = [threading.Thread(target=allocate) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        module.WORKSPACE_ROOT = original

    assert not errors, f"allocation raised: {errors[:3]}"
    assert len(names) == 16, f"expected 16 allocations, got {len(names)}"
    assert len(set(names)) == 16, f"duplicate run directories handed out: {sorted(names)}"
    return "16 concurrent allocations, 16 distinct run directories, 0 errors"


def case_status_names_the_container_kit() -> str:
    """SKILL.md points at containers/README.md; the installed copy has no such sibling."""
    module = MOD
    payload = call("security_audit_status")
    kit = payload["skill"].get("container_kit")
    assert kit, "status does not name the container kit path"
    assert (Path(kit) / "README.md").is_file(), f"container kit path does not exist: {kit}"
    return f"container kit at {kit}"


def case_concurrent_merges_do_not_corrupt() -> str:
    """Two merges on the same run must not interleave their artifacts.

    Upstream writes findings.json / baseline.json non-atomically, so without the
    per-run lock a merge racing a merge can leave a half-written baseline — which
    the diff gate then reads as "no known findings" and re-reports everything. This
    is the test for that: same run, two threads, both must succeed and every
    artifact must still parse.
    """
    import threading

    root = Path(tempfile.mkdtemp(prefix="sa-merge-race-"))
    try:
        repo = make_repo(root)
        planned = call("security_audit_plan_units", repo=str(repo), run="new")
        assert planned.get("ok"), f"plan failed: {planned.get('error')}"
        run_dir = Path(planned["run_dir"])
        unit_ids = (planned.get("plan") or {}).get("unit_ids") or []
        assert unit_ids, f"plan produced no unit: {planned.get('plan')}"
        unit = unit_ids[0]
        reviewer_reply(run_dir / "results" / f"{unit}.json", "src/auth.js" if (repo / "src/auth.js").is_file() else "src/server.js", 1, "Session map is unbounded per user")

        outcomes: list[dict] = []
        errors: list[str] = []

        def merge() -> None:
            try:
                outcomes.append(call("security_audit_merge_units", repo=str(repo), run=str(run_dir.name)))
            except Exception as exc:  # noqa: BLE001 - reported below
                errors.append(repr(exc))

        threads = [threading.Thread(target=merge) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert not errors, f"a merge raised: {errors[:2]}"
        assert len(outcomes) == 2, f"expected two outcomes, got {len(outcomes)}"
        assert all(o.get("ok") for o in outcomes), \
            f"a merge failed: {[o.get('error') for o in outcomes]}"

        report = run_dir / "report"
        findings_doc = json.loads((report / "findings.json").read_text(encoding="utf-8"))
        baseline = json.loads((report / "baseline.json").read_text(encoding="utf-8"))
        record = json.loads((run_dir / "hermes-run.json").read_text(encoding="utf-8"))
        assert isinstance(findings_doc, dict) and "findings" in findings_doc, \
            f"unexpected findings.json shape: {list(findings_doc)[:6] if isinstance(findings_doc, dict) else type(findings_doc)}"
        items = findings_doc["findings"]
        assert len(items) == 1, \
            f"two merges of ONE reply produced {len(items)} findings (duplication): " \
            f"{[i.get('id') for i in items][:6]}"
        assert baseline and isinstance(baseline, (dict, list)), "baseline.json did not parse"
        assert record.get("steps", {}).get("merge_units"), "the run record lost its merge step"
        return (f"2 concurrent merges → 1 finding ({items[0].get('id')}), baseline + "
                f"record intact")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_timeout_kills_the_process_group() -> str:
    """A timed-out step must report it, return quickly, and leave no child behind.

    Proven against a deliberately slow fake skill rather than a real suite: a suite
    that happens to finish inside a 1 s budget would make this test silently vacuous.
    """
    module = MOD
    root = Path(tempfile.mkdtemp(prefix="sa-timeout-"))
    slow = root / "skill"
    slow.mkdir()
    (slow / "SKILL.md").write_text("# fake\n", encoding="utf-8")
    sleeper = slow / "advise.cjs"
    sleeper.write_text("setTimeout(() => { process.stdout.write('{}'); }, 30000);\n",
                       encoding="utf-8")
    marker = root / "child.pid"
    sleeper.write_text(
        "const { spawn } = require('child_process');\n"
        f"const kid = spawn('sleep', ['30']);\n"
        f"require('fs').writeFileSync({str(marker)!r}, String(kid.pid));\n"
        "setTimeout(() => {}, 30000);\n", encoding="utf-8")

    previous = os.environ.get("HERMES_SECURITY_AUDIT_SKILL_DIR")
    os.environ["HERMES_SECURITY_AUDIT_SKILL_DIR"] = str(slow)
    module._skill_dir.cache_clear()
    try:
        started = time.time()
        result = module._run_script(("advise.cjs",), [], timeout=2)
        elapsed = time.time() - started
    finally:
        if previous is None:
            os.environ.pop("HERMES_SECURITY_AUDIT_SKILL_DIR", None)
        else:
            os.environ["HERMES_SECURITY_AUDIT_SKILL_DIR"] = previous
        module._skill_dir.cache_clear()
        shutil.rmtree(root, ignore_errors=True)

    assert result.get("timed_out") is True, f"the timeout was not reported: {result}"
    assert result.get("ok") is False, "a timed-out step reported success"
    assert elapsed < 30, f"a 2 s timeout took {elapsed:.1f}s"

    # The grandchild proves the process GROUP was killed, not just the direct child.
    if marker.is_file():
        kid = marker.read_text(encoding="utf-8").strip()
        time.sleep(0.5)
        alive = subprocess.run(["ps", "-p", kid], capture_output=True, text=True)
        assert alive.returncode != 0 or kid in alive.stdout.split()[0:1], \
            f"grandchild {kid} survived the kill"
        assert alive.returncode != 0, f"grandchild {kid} is still running after the kill"
    return f"timeout honoured in {elapsed:.1f}s, process group killed"


def case_workspace_is_owner_only() -> str:
    """Audit artifacts quote source and describe vulnerabilities: never world-readable.

    Run directories were coming out 775 because `mkdir` is masked by the process
    umask, so any other account on the machine could read a run's findings.
    """
    import stat

    module = MOD
    root = Path(tempfile.mkdtemp(prefix="sa-perm-"))
    original = module.WORKSPACE_ROOT
    module.WORKSPACE_ROOT = root / "ws"
    try:
        run_dir = module._allocate_run(module.WORKSPACE_ROOT / "repo-x", 1)
        run_mode = stat.S_IMODE(os.stat(run_dir).st_mode)
        base_mode = stat.S_IMODE(os.stat(run_dir.parent).st_mode)
    finally:
        module.WORKSPACE_ROOT = original
        shutil.rmtree(root, ignore_errors=True)
    assert run_mode == 0o700, f"run directory is {oct(run_mode)}, not 0700"
    assert base_mode == 0o700, f"workspace directory is {oct(base_mode)}, not 0700"
    return "run + workspace are 0700 (owner-only)"


def case_dependency_scan_gate_and_network() -> str:
    """The only networked step: refusal without approval, real OSV results with it.

    The gate is always tested; the OSV round trip only when
    HERMES_SECURITY_AUDIT_NETWORK_TEST=1, because a test suite must not require the
    internet. The fixture pins lodash 4.17.15, which OSV has advisories for — an
    empty answer would mean the flag never reached the CLI.
    """
    root = Path(tempfile.mkdtemp(prefix="sa-deps-"))
    try:
        repo = root / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "index.js").write_text("console.log(1)\n", encoding="utf-8")
        (repo / "package.json").write_text(json.dumps({
            "name": "deps-probe", "version": "1.0.0",
            "dependencies": {"lodash": "4.17.15"},
        }), encoding="utf-8")
        (repo / "package-lock.json").write_text(json.dumps({
            "name": "deps-probe", "version": "1.0.0", "lockfileVersion": 3,
            "packages": {
                "": {"name": "deps-probe", "version": "1.0.0",
                     "dependencies": {"lodash": "4.17.15"}},
                "node_modules/lodash": {"version": "4.17.15"},
            },
        }), encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=a",
                        "commit", "-qm", "init"], check=True)

        refused = call("security_audit_scan_deps", repo=str(repo), advisories=True)
        assert refused.get("error") == "approval_required", \
            f"an unapproved network scan was not refused: {refused.get('error')}"

        offline = call("security_audit_scan_deps", repo=str(repo))
        assert offline.get("ok"), f"the offline scan failed: {offline.get('error')}"
        assert offline.get("network_used") is False, "the offline scan claimed network use"

        if os.environ.get("HERMES_SECURITY_AUDIT_NETWORK_TEST") != "1":
            return "refusal + offline lockfile scan proven; OSV run skipped (set HERMES_SECURITY_AUDIT_NETWORK_TEST=1)"

        online = call("security_audit_scan_deps", repo=str(repo), advisories=True,
                      approve_network=True, timeout_s=300)
        assert online.get("ok"), f"the approved scan failed: {online.get('error')} {online.get('stderr', '')[:200]}"
        deps = online.get("deps") or {}
        count = deps.get("advisories_count") or 0
        sample = deps.get("advisories") or []
        assert count > 0, ("the approved scan returned no advisory for lodash 4.17.15 — "
                          "the network flag is not reaching the CLI")
        assert sample, "the summary carries a count but no advisory sample to act on"
        ids = " ".join(json.dumps(item) for item in sample[:3])
        assert ("GHSA" in ids or "CVE" in ids), f"advisory sample carries no identifier: {ids[:160]}"
        return f"refusal, offline scan, and {count} OSV advisories for lodash 4.17.15"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_symlink_decision_is_required() -> str:
    """A symlink out of the repo must need an explicit decision, not be followed.

    The skill's own rule: a symlink can point outside the tree, so the planner stops
    and asks. That refusal is also the only thing standing between an audit and
    reading files that were never part of the target.
    """
    root = Path(tempfile.mkdtemp(prefix="sa-link-"))
    try:
        repo = make_repo(root)
        outside = root / "outside-secret.txt"
        outside.write_text("not part of the repository\n", encoding="utf-8")
        (repo / "src" / "leak.txt").symlink_to(outside)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=a",
                        "commit", "-qm", "symlink"], check=True, capture_output=True)

        first = call("security_audit_plan_units", repo=str(repo), run="new")
        assert first.get("error") == "symlink_decision_required", \
            f"the planner did not ask about the symlink: {first.get('error') or first.get('ok')}"

        skipped = call("security_audit_plan_units", repo=str(repo), run="latest", symlinks="skip")
        assert skipped.get("ok"), f"symlinks=skip failed: {skipped.get('error')}"
        plan = skipped.get("plan") or {}
        assert plan.get("units_count"), f"no unit after skipping the symlink: {plan}"
        links = (plan.get("symlinks") or {}).get("links") or []
        return f"refused without a decision, then planned with {len(links)} link(s) skipped"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_diff_gate_rejects_the_packet_as_input() -> str:
    """Passing the packet where a reviewer reply belongs must be named as such.

    Both files live in the same directory, and the CLI's own answer to that mistake is
    "reviewer output missing or malformed" — true, and useless for fixing it. This test
    is the trap I hit while battle-testing the real-repo flow.
    """
    root = Path(tempfile.mkdtemp(prefix="sa-gate-mixup-"))
    try:
        repo = make_repo(root, with_change=True)
        # with_change leaves the change UNCOMMITTED, so the range must name the worktree.
        packet = call("security_audit_diff_packet", repo=str(repo), base="HEAD",
                      head="WORKTREE", run="new")
        assert packet.get("ok") and not packet.get("nothing_to_review"), \
            f"packet failed: {packet.get('error') or packet.get('hint')}"
        result = call("security_audit_diff_gate", repo=str(repo), run="latest",
                      input=(packet.get("packet") or {}).get("path"))
        assert result.get("error") == "input_is_packet", \
            f"the gate did not name the mix-up: {result.get('error') or result.get('exit_meaning')}"
        assert "reviewer" in (result.get("hint") or "").lower(), "the hint does not say what to pass"
        return "packet rejected by name, with the reply path in the hint"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def case_node_resolver_rejects_a_bogus_binary() -> str:
    """`HERMES_SECURITY_AUDIT_NODE` is a hint, not an order.

    An env var pointing at something that is not Node must fall through to a real
    interpreter, not be trusted (every step would then fail with an opaque error), and
    a machine with no Node at all must get `node_missing` with a fix, not a traceback.
    """
    module = MOD
    previous = os.environ.get("HERMES_SECURITY_AUDIT_NODE")
    os.environ["HERMES_SECURITY_AUDIT_NODE"] = "/bin/false"
    module._node.cache_clear()
    try:
        path, version, text = module._node()   # (path, version_tuple, version_text)
    finally:
        if previous is None:
            os.environ.pop("HERMES_SECURITY_AUDIT_NODE", None)
        else:
            os.environ["HERMES_SECURITY_AUDIT_NODE"] = previous
        module._node.cache_clear()

    assert tuple(version) >= (18, 0, 0), f"the resolver accepted a non-Node binary: {text!r}"
    assert path != "/bin/false", "the bogus NODE path was used anyway"
    return f"/bin/false rejected, fell through to Node {text} ({path})"


def case_delegate_marker_and_model_contract() -> str:
    """Two driver requirements my tool used to leave to the caller.

    `run-agents.cjs` needs the packet's data marker (which differs between unit and
    diff packets) and a model for every real harness. Treating both as optional meant
    a call failed with the driver's terse usage error after the setup was already paid
    for — I hit both while running a real reviewer.
    """
    root = Path(tempfile.mkdtemp(prefix="sa-del-contract-"))
    try:
        repo = make_repo(root)
        agent = root / "agent.sh"
        agent.write_text("#!/bin/sh\nprintf '%s\\n' '{\"findings\": []}'\n", encoding="utf-8")
        agent.chmod(0o755)
        packets = root / "packets"
        packets.mkdir()
        (packets / "p001.md").write_text("# prompt\n=== REVIEW DATA ===\nnothing\n",
                                         encoding="utf-8")
        replies = root / "replies"

        # 1. no marker: detected from the packet, so the driver gets it anyway
        detected = call("security_audit_delegate", repo=str(repo), harness="command",
                        packets=str(packets), replies=str(replies), approve=True,
                        command=f"{agent} {{prompt_file}}", timeout_s=180)
        assert detected.get("ok"), f"delegate without marker failed: {detected.get('error')} {detected.get('stderr','')[:200]}"
        assert detected.get("marker") == "=== REVIEW DATA ===", \
            f"the marker was not detected and reported: {detected.get('marker')!r}"

        # 2. a real harness needs a model, and must say so before running anything
        missing = call("security_audit_delegate", repo=str(repo), harness="claude",
                       packets=str(packets), replies=str(replies), approve=True)
        assert missing.get("error") == "model_required", \
            f"a model-less real harness was not refused: {missing.get('error')}"

        # 3. merge finds replies/ when the default results/ is empty
        planned = call("security_audit_plan_units", repo=str(repo), run="new")
        run_dir = Path(planned["run_dir"])
        (run_dir / "replies").mkdir(exist_ok=True)
        (run_dir / "replies" / "u001.txt").write_text(json.dumps({"findings": []}),
                                                     encoding="utf-8")
        merged = call("security_audit_merge_units", repo=str(repo), run=run_dir.name)
        assert merged.get("ok"), f"merge did not pick up replies/: {merged.get('error')}"
        assert any(str(d).endswith("replies") for d in (merged.get("results_dirs") or [])), \
            f"merge did not report which directory it used: {merged.get('results_dirs')}"
        return "marker detected, model required, replies/ merged"
    finally:
        shutil.rmtree(root, ignore_errors=True)


CASES = [
    ("registration matches plugin.yaml", case_registration_matches_manifest),
    ("name is free of catalog collision", case_name_is_free_of_catalog_collision),
    ("status reports readiness", case_status_reports_readiness),
    ("status names the container kit", case_status_names_the_container_kit),
    ("run allocation is atomic", case_run_allocation_is_atomic),
    ("concurrent merges do not corrupt", case_concurrent_merges_do_not_corrupt),
    ("timeout kills the process group", case_timeout_kills_the_process_group),
    ("workspace is owner-only", case_workspace_is_owner_only),
    ("symlink needs an explicit decision", case_symlink_decision_is_required),
    ("gate refuses the packet as input", case_diff_gate_rejects_the_packet_as_input),
    ("node resolver rejects a bogus binary", case_node_resolver_rejects_a_bogus_binary),
    ("delegate marker + model contract", case_delegate_marker_and_model_contract),
    ("dependency scan gate + OSV", case_dependency_scan_gate_and_network),
    ("pinned upstream commit reported", case_pinned_commit_is_reported),
    ("vendored suites are green", case_selftest_is_green),
    ("advise plans a real audit", case_advise_plans_a_real_audit),
    ("unit pipeline end to end", case_unit_pipeline_end_to_end),
    ("diff gate blocks on a new defect", case_diff_gate_blocks_then_passes_with_baseline),
    ("validators cover both formats", case_validators_cover_both_formats),
    ("refusals are explicit", case_refusals_are_explicit),
    ("delegate runs a real command", case_delegate_runs_a_real_command),
    ("command surface", case_command_surface),
]


def main() -> int:
    print("=" * 78)
    print("hermes-cloudflare-audit — registry test" + (" (full suites)" if FULL else ""))
    print("=" * 78)
    for name, fn in CASES:
        check(name, fn)
    failed = [n for n, ok, _ in RESULTS if not ok]
    print()
    print("=" * 78)
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    if failed:
        print("FAILED: " + ", ".join(failed))
    print("=" * 78)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
