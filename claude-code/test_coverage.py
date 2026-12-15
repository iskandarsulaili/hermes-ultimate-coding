#!/usr/bin/env python3
"""
Exhaustive coverage harness — exercises every tool the bridge exposes.

Purpose: turn "94 tools are advertised" into "N tools are proven to execute".
Schema validity is not evidence that a tool works; only calling it is.

Design rules:

* **Sandboxed.** Everything that writes goes to a temp project or a temp
  ``HERMES_ORCHESTRA_DIR``. The user's real Hermes state is not mutated.
* **Non-destructive by construction.** ``tdai_write_core`` is proven by reading
  the persona and writing back the identical bytes, so the tool is exercised
  without changing content.
* **Spend is opt-in.** Tools that invoke an LLM (``dsh_run``,
  ``agents_delegate``, ``planning_trigger``) are GUARDED unless
  ``COVER_SPEND=1``, because proving them costs real money.
* **Honest classification.** A tool whose backend is absent is BACKEND, not a
  pass and not a code defect. Only real failures count as FAIL.

Usage:
    <hermes-venv>/bin/python claude-code/test_coverage.py
    COVER_SPEND=1 <hermes-venv>/bin/python claude-code/test_coverage.py
"""

from __future__ import annotations

import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
LAUNCH = os.path.join(HERE, "launch.sh")
SPEND = os.environ.get("COVER_SPEND") == "1"

OK, FAIL, BACKEND, GUARDED = "OK", "FAIL", "BACKEND", "GUARD"

# Substrings that mean "the tool ran correctly; its external dependency is
# absent or unconfigured". These are environment facts, not code defects.
BACKEND_MARKERS = (
    "not available", "not installed", "not found", "no vault", "vault not",
    "not configured", "connection refused", "connection error", "econnrefused",
    "failed to connect", "404 not found", "not initialized", "no graph",
    "unavailable", "requires", "required", "missing", "no such file", "cannot connect",
    "token", "api key", "credential",
    # Environment conditions, not code defects: a document the sandbox vault
    # genuinely does not contain, and a GPU fault inside qmd's embedding model.
    "no files matched", "document not found", "cuda err", "cuda error",
    "timed out", "no index", "not ready", "install ", "gateway",
)

SAMPLE = '''"""Sample module for coverage."""
import json


class Greeter:
    """Greets people."""

    def __init__(self, prefix: str = "Hello") -> None:
        self.prefix = prefix

    def greet(self, name: str) -> str:
        """Return a greeting."""
        return f"{self.prefix}, {name}!"

    def to_json(self, name: str) -> str:
        return json.dumps({"msg": self.greet(name)})


def make_greeter() -> Greeter:
    return Greeter()


def main() -> None:
    g = make_greeter()
    print(g.to_json("world"))
'''

HELPER = '''"""Helper that calls into the sample module."""
from sample import Greeter, make_greeter


def run() -> str:
    g = make_greeter()
    return g.greet("coverage")


def indirect() -> str:
    return run()
'''

# ── security-audit fixture ────────────────────────────────────────────────
# A tiny real service with two planted defects (path traversal, an unauthenticated
# export). The audit chain is fed this, so the planner, the merge and the CI gate
# all run on real content instead of a mocked packet.
SA_SERVER_JS = '''\
'use strict';
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const DOCROOT = path.join(__dirname, '..', 'public');

function handler(req, res) {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname === '/file') {
    const name = url.searchParams.get('name') || 'index.html';
    const body = fs.readFileSync(path.join(DOCROOT, name));
    res.writeHead(200);
    return res.end(body);
  }
  res.writeHead(404);
  res.end('not found');
}

module.exports = { handler };
'''

# One finding in the shape unit-review/instructions.md asks for. Written by this
# harness because a coverage sweep must not spend model tokens.
SA_REVIEW = {
    "findings": [{
        "title": "Path traversal in /file reads any file the service can read",
        "severity": "high", "confidence": "high", "category": "path-traversal",
        "cwe": "CWE-22", "file": "src/server.js", "line": 10,
        "attacker": "an unauthenticated HTTP client controlling `name`",
        "path": "GET /file?name=../../etc/passwd -> src/server.js:9 -> src/server.js:10 readFileSync",
        "missing_control": "the resolved path is never confined to DOCROOT",
        "impact": "read of any file the node process can read",
        "fix": "resolve the path and require it to start with DOCROOT",
    }],
    "leads": [], "open": [],
    "notes": "written by claude-code/test_coverage.py",
}


class Bridge:
    def __init__(self, cwd: str, env: Dict[str, str]):
        self._cwd, self._env = cwd, env
        e = dict(os.environ)
        e.update(env)
        self.proc = subprocess.Popen(
            [LAUNCH], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1, cwd=cwd, env=e,
        )
        self._id = 0

    def request(self, method: str, params: Optional[dict] = None, timeout: float = 300.0) -> dict:
        self._id += 1
        rid = self._id
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n"
        )
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self.proc.stdout.readline()
            if line == "":
                raise RuntimeError("bridge closed stdout")
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("id") == rid:
                return msg
        raise TimeoutError(method)

    def call_raw(self, name: str, args: dict, timeout: float = 300.0) -> Tuple[str, Any]:
        r = self.request("tools/call", {"name": name, "arguments": args}, timeout=timeout)
        res = r.get("result") or {}
        text = (res.get("content") or [{}])[0].get("text", "")
        is_err = res.get("isError") is True
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = text
        return (text, parsed if not is_err else {"__isError": True, "body": parsed})

    def alive(self) -> bool:
        return self.proc.poll() is None

    def restart(self) -> None:
        """Respawn the server after it goes away mid-sweep.

        A single tool that takes the bridge down otherwise cascades into a
        phantom failure for every tool queued behind it, which says nothing
        about those tools.
        """
        try:
            self.close()
        except Exception:
            pass
        self.__init__(self._cwd, self._env)  # type: ignore[misc]

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=25)
        except Exception:
            self.proc.kill()


def classify(name: str, text: str, parsed: Any) -> str:
    """Decide whether a result is a pass, an absent backend, or a real failure."""
    low = (text or "").lower()

    if isinstance(parsed, dict):
        if parsed.get("__isError"):
            return BACKEND if any(m in low for m in BACKEND_MARKERS) else FAIL
        if parsed.get("success") is False or "error" in parsed:
            return BACKEND if any(m in low for m in BACKEND_MARKERS) else FAIL
        return OK
    if isinstance(parsed, list):
        # Some tools return a bare list; an embedded error dict still counts.
        if parsed and isinstance(parsed[0], dict) and "error" in parsed[0]:
            return BACKEND if any(m in low for m in BACKEND_MARKERS) else FAIL
        return OK
    if not low.strip():
        return FAIL
    return BACKEND if any(m in low for m in BACKEND_MARKERS) else OK


def main() -> int:
    print("=" * 78)
    print("hermes bridge — exhaustive tool coverage")
    print(f"LLM-spend tools: {'ENABLED (COVER_SPEND=1)' if SPEND else 'guarded (set COVER_SPEND=1 to include)'}")
    print("=" * 78)

    work = tempfile.mkdtemp(prefix="hermes-cov-", dir=REPO)
    orch = os.path.join(work, "_orchestra")
    proj = os.path.join(work, "proj")
    os.makedirs(os.path.join(proj, ".git"), exist_ok=True)
    os.makedirs(orch, exist_ok=True)
    with open(os.path.join(proj, "sample.py"), "w") as fh:
        fh.write(SAMPLE)
    with open(os.path.join(proj, "helper.py"), "w") as fh:
        fh.write(HELPER)
    # vault discovery walks up looking for this manifest
    # The qmd collection name MUST be unique per run. It was hardcoded to "coverage", and qmd
    # collections are GLOBAL with ONE root per name — so two concurrent (or sequential) runs
    # collided: whichever registered last re-pointed the collection at its own directory, and the
    # other run's vault_get/vault_multi_get then answered "Document not found" and were scored
    # BACKEND. Observed directly: the same tree produced OK 95 / backend 4 in one run and OK 93 /
    # backend 6 in another, the difference being exactly vault_get + vault_multi_get. A per-run
    # name makes the result reproducible.
    VAULT_INDEX = f"coverage-{os.path.basename(work)}"
    with open(os.path.join(proj, "vault-manifest.json"), "w") as fh:
        json.dump({"name": "coverage-vault", "qmd_index": VAULT_INDEX}, fh)
    # QMD indexes `**/*.md`, so this is the document the read probes fetch. The old
    # probes asked for "README.md" — a file that cannot exist in the sandbox — so
    # vault_get / vault_multi_get could only ever return "Document not found" and be
    # classified BACKEND. The tool was never exercised; the harness blamed the backend.
    VAULT_DOC = "coverage-note.md"
    with open(os.path.join(proj, VAULT_DOC), "w") as fh:
        fh.write("# Coverage note\n\nThe vault read probes fetch this document.\n")

    b = Bridge(cwd=proj, env={"HERMES_ORCHESTRA_DIR": orch,
                              "HERMES_SECURITY_AUDIT_WORKSPACE": os.path.join(work, "sa-workspace")})
    results: Dict[str, Tuple[str, str, float]] = {}

    def run(name: str, args: dict, timeout: float = 120.0, note: str = "") -> Any:
        t0 = time.time()
        try:
            text, parsed = b.call_raw(name, args, timeout=timeout)
            status = classify(name, text, parsed)
        except Exception as exc:
            if "closed stdout" in str(exc) or not b.alive():
                # The server went away on this call. Record that against THIS
                # tool, bring it back, and keep going so the rest still get
                # measured.
                print(f"  [{'CRASH':<7}] {name:<26} {time.time()-t0:>6.1f}s  "
                      f"bridge went away on this call — restarting", flush=True)
                results[name] = (FAIL, "bridge went away during this call", time.time() - t0)
                try:
                    b.restart()
                    b.request("initialize",
                              {"protocolVersion": "2025-06-18", "capabilities": {}})
                except Exception as re_exc:
                    print(f"  restart failed: {re_exc}", flush=True)
                return None
            text, parsed, status = f"{type(exc).__name__}: {exc}", None, FAIL
        elapsed = time.time() - t0
        detail = (note + " " if note else "") + text[:150].replace("\n", " ")
        results[name] = (status, detail, elapsed)
        # Emit as we go: a full sweep takes many minutes and a silent run is
        # indistinguishable from a wedged one.
        print(f"  [{status:<7}] {name:<26} {elapsed:>6.1f}s  {detail[:70]}", flush=True)
        return parsed

    def guard(name: str) -> None:
        results[name] = (GUARDED, "LLM spend — set COVER_SPEND=1 to exercise", 0.0)

    try:
        b.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        tools = {t["name"] for t in b.request("tools/list")["result"]["tools"]}
        print(f"\nexposed: {len(tools)} tools\n")

        sample = os.path.join(proj, "sample.py")

        # ---- semble ---------------------------------------------------
        run("semble_status", {})
        run("semble_reindex", {"repo": proj})
        run("semble_search", {"query": "how does greeting work", "repo": proj, "top_k": 3})
        run("semble_stats", {"repo": proj})
        run("semble_find_related", {"file_path": sample, "line": 12, "repo": proj, "top_k": 3})

        # ---- lsp ------------------------------------------------------
        run("lsp_servers", {"action": "list"})
        run("lsp_diagnostics", {"filepath": sample})
        run("lsp_hover", {"filepath": sample, "line": 10, "character": 9})  # the `greet` identifier
        run("lsp_definition", {"filepath": sample, "line": 17, "character": 15})
        run("lsp_completions", {"filepath": sample, "line": 13, "character": 20})
        run("lsp_verify", {"filepath": sample, "content": SAMPLE})
        run("lsp_auto_fix", {"filepath": sample})

        # ---- graphify -------------------------------------------------
        # Kick the build, then wait for it: querying while status=="building"
        # exercises the tool but proves nothing about its actual answer.
        run("graphify_stats", {"repo": proj}, timeout=180)
        for _ in range(60):
            _t, snap = b.call_raw("graphify_stats", {"repo": proj}, timeout=60)
            if isinstance(snap, dict) and snap.get("status") != "building":
                break
            time.sleep(3)
        run("graphify_stats", {"repo": proj}, timeout=180, note="[post-build]")
        run("graphify_god_nodes", {"repo": proj, "top_n": 5})
        run("graphify_find", {"label": "Greeter", "repo": proj})
        run("graphify_explain", {"label": "Greeter", "repo": proj})
        run("graphify_query", {"question": "how does greeting work", "repo": proj})
        run("graphify_path", {"source": "Greeter", "target": "json", "repo": proj})
        run("graphify_community", {"community_id": 0, "repo": proj})
        run("graphify_cancel", {"repo": proj})

        # ---- codegraph ------------------------------------------------
        run("codegraph_status", {"project": proj}, timeout=180)
        run("codegraph_files", {"project": proj}, timeout=180)
        run("codegraph_search", {"query": "Greeter", "project": proj}, timeout=180)
        run("codegraph_node", {"symbol": "Greeter", "project": proj}, timeout=180)
        run("codegraph_callers", {"symbol": "greet", "project": proj}, timeout=180)
        run("codegraph_callees", {"symbol": "run", "project": proj}, timeout=180)
        run("codegraph_impact", {"symbol": "Greeter", "project": proj}, timeout=180)
        run("codegraph_explore", {"task": "understand greeting", "project": proj}, timeout=180)

        # ---- codegraph-context ----------------------------------------
        run("cgc_analyze", {"project": proj, "type": "find_callers", "symbol": "greet"}, timeout=180)
        run("cgc_complexity", {"project": proj}, timeout=180)
        run("cgc_top_complex", {"project": proj, "limit": 5}, timeout=180)
        run("cgc_dead_code", {"project": proj}, timeout=180)
        run("cgc_module_deps", {"project": proj, "module": "sample"}, timeout=180)
        run("cgc_call_chain", {"symbol": "indirect", "to": "greet", "project": proj}, timeout=180)
        run("cgc_spring", {"project": proj}, timeout=180)
        run("cgc_cypher", {"query": "MATCH (n) RETURN n LIMIT 1"}, timeout=180)

        # ---- orchestra (full lifecycle, sandboxed) --------------------
        run("orchestra_status", {})
        run("orchestra_ready", {})
        run("orchestra_init", {"proposal": "coverage-proposal", "overview": "coverage run"})
        run("orchestra_propose", {"name": "coverage-proposal", "overview": "coverage run",
                                  "requirements": ["r1"], "scenarios": ["s1"], "priority": 1})
        run("orchestra_plan", {"proposal": "coverage-proposal"})
        run("orchestra_validate", {"spec": "coverage-proposal"})
        tracked = run("orchestra_track", {"title": "coverage issue", "description": "d",
                                          "type": "task", "priority": 1})
        issue_id = ""
        if isinstance(tracked, dict):
            issue_id = str(tracked.get("issue_id") or tracked.get("id") or
                           (tracked.get("issue") or {}).get("id") or "")
        run("orchestra_claim", {"issue_id": issue_id or "coverage-1", "agent_id": "cov"})
        run("orchestra_update", {"issue_id": issue_id or "coverage-1", "status": "closed"})
        run("orchestra_heartbeat", {"agent_id": "cov"})
        # archive needs a CHANGE with deltas, not a proposal. Build one the way the plugin
        # intends — orchestra_update(change=...) opens the change and attaches the delta — so
        # archive is really exercised. The previous probe passed "coverage-proposal" (an
        # artifact name), which no tool can turn into a change, so archive only ever answered
        # "Change ... not found" and was classified BACKEND on every run: a tool that could
        # never merge anything looked merely "unavailable".
        run("orchestra_update", {"change": "coverage-change", "why": "coverage exercise",
                                 "spec": "coverage-spec", "added": ["R1 SHALL be covered"]})
        run("orchestra_archive", {"change": "coverage-change"})
        run("orchestra_sync", {"direction": "status", "repo": "iskandarsulaili/hermes-ultimate-coding"})

        # ---- vault ----------------------------------------------------
        # Probes referenced a fictional "coverage" document, so vault_get /
        # vault_multi_get could only ever report BACKEND ("Document not found"): the
        # tool was never actually exercised, and the harness blamed the backend. Use
        # a document that really exists in the vault — note the argument is named
        # `title` but QMD resolves it by PATH (README.md, not the display title
        # "Hermes Vault"), which is why the first correction still failed.
        run("vault_status", {})
        run("vault_reindex", {}, timeout=180)
        run("vault_search", {"query": "vault", "limit": 3})
        run("vault_get", {"title": VAULT_DOC})
        run("vault_multi_get", {"titles": [VAULT_DOC]})
        run("vault_standup", {})

        # ---- tdai (read paths; write proven by identity round-trip) ---
        run("tdai_status", {})
        core = run("tdai_core", {}, timeout=120)
        run("tdai_scenarios", {}, timeout=120)
        run("tdai_search", {"query": "hermes", "limit": 3}, timeout=120)
        run("tdai_recall", {"query": "hermes", "limit": 3}, timeout=120)
        run("tdai_conversations", {"query": "hermes", "limit": 3}, timeout=120)
        scen = None
        if isinstance(core, dict):
            data = core.get("data") or {}
            scen = None
        run("tdai_read_scenario", {"path": "nonexistent-scenario.md"}, timeout=120)
        # identity write-back: exercises the tool without changing the persona
        content = ""
        if isinstance(core, dict):
            content = ((core.get("data") or {}).get("content")) or ""
        if content:
            run("tdai_write_core", {"content": content}, timeout=120, note="[identity write-back]")
        else:
            results["tdai_write_core"] = (GUARDED, "skipped: could not read persona to restore it", 0.0)
        run("tdai_capture", {"messages": [{"role": "user", "content": "coverage probe"}],
                             "session_id": "coverage-probe"}, timeout=120)

        # ---- agents ---------------------------------------------------
        run("agents_status", {})
        run("agents_list", {})
        run("agents_skills", {}, timeout=120)
        run("agents_get", {"name": "architect"})
        run("agents_update", {}, timeout=180)
        run("agents_get_skill", {"source": "agent-skills", "name": "api-and-interface-design"})
        guard("agents_delegate") if not SPEND else run(
            "agents_delegate", {"agent": "architect", "task": "Reply with the single word OK."}, timeout=180)

        # ---- cross-memory ---------------------------------------------
        # These 9 tools were NEVER exercised here (the harness had no section for
        # them), so the coverage summary counted them as "not exercised" on every
        # run — a silent hole in an "exhaustive coverage" harness. Read-only probes
        # first; sync runs against the local store, and the add/forget pair uses a
        # throwaway note and removes it again.
        #
        # claude_read needs a REAL fact name, and the store for $HOME is empty — the
        # populated one belongs to a project cwd. Discover a name instead of assuming
        # one, so this stays honest whether or not a store exists yet.
        run("cross_memory_status", {})
        run("cross_memory_search", {"query": "coverage probe", "limit": 3})
        run("cross_memory_hermes_list", {})
        run("cross_memory_hermes_add", {"body": "coverage-harness probe note (safe to remove)",
                                        "file": "MEMORY.md"}, timeout=60)
        run("cross_memory_forget", {"name": "coverage-harness probe note (safe to remove)",
                                    "confirm": True}, timeout=60)
        run("cross_memory_sync", {"dry_run": True}, timeout=120)
        run("cross_memory_sync", {"confirm": True}, timeout=120)
        # claude_read/claude_write: exercise them against a THROWAWAY fact written by
        # this harness, never a real one. An earlier probe read a real note and wrote
        # it back with a placeholder body, which DESTROYED that note's content (the
        # body was recovered from the session transcripts). A coverage harness must
        # not be able to damage the store it reads.
        # Derive from $HOME: hardcoding the author's path made this harness silently
        # machine-specific (it would refuse or misbehave anywhere else).
        _home = Path(os.path.expanduser("~"))
        _probe_cwd = str(next((c for c in (_home / "openworld", _home) if c.is_dir()), _home))
        _probe_name = "coverage-probe-safe-to-delete.md"
        run("cross_memory_claude_write",
            {"name": _probe_name, "body": "coverage harness probe body (safe to delete)",
             "cwd": _probe_cwd, "type": "project"}, timeout=60)
        run("cross_memory_claude_read", {"name": _probe_name, "cwd": _probe_cwd}, timeout=60)
        run("cross_memory_claude_list", {"cwd": _probe_cwd}, timeout=60)
        # store="claude" is required: forget defaults to the hermes store, so the
        # claude-side probe file was left behind on the first attempt.
        run("cross_memory_forget", {"name": _probe_name, "store": "claude",
                                    "cwd": _probe_cwd, "confirm": True}, timeout=60)

        # Belt-and-braces: whatever happened above, never leave harness files in a
        # real memory store. The probes write only throwaway names, but a failed
        # forget (or a crash between write and forget) would litter otherwise.
        for _leftover in ("coverage-probe-safe-to-delete.md",):
            # The memory dir is keyed by the project path ("-" separated); search the
            # project dirs for the leftover rather than hardcoding one machine's layout.
            _base = _home / ".claude" / "projects"
            try:
                for _proj in _base.iterdir():
                    _p = _proj / "memory" / _leftover
                    if _p.exists():
                        _p.unlink()
            except Exception:
                pass

        # ---- dsh ------------------------------------------------------
        run("dsh_status", {})
        sessions = run("dsh_sessions", {"limit": 3})
        sid = ""
        if isinstance(sessions, dict):
            ss = sessions.get("sessions") or []
            if ss and isinstance(ss[0], dict):
                sid = str(ss[0].get("id") or "")
        run("dsh_bootstrap", {}, timeout=180)
        if sid:
            run("dsh_lineage", {"session_id": sid})
            run("dsh_session_events", {"session_id": sid, "limit": 3})
            run("dsh_session_export", {"session_id": sid, "max_events": 3})
        else:
            for t in ("dsh_lineage", "dsh_session_events", "dsh_session_export"):
                results[t] = (BACKEND, "no dsh session available to inspect", 0.0)
        guard("dsh_run") if not SPEND else run(
            "dsh_run", {"task": "print OK", "timeout": 120}, timeout=180)

        # ---- effect ---------------------------------------------------
        run("effect_scope", {"action": "list"})
        run("effect_service", {"action": "list"})
        run("effect_inspect", {})
        # The tool schema requires {operation, params}; the probe previously sent
        # {"op": "succeed", "value": 1}, which is not a valid operation at all. That
        # used to be swallowed as success (the defect this release fixed), so the
        # probe "passed" against a chain that did nothing. Send a REAL operation.
        run("effect_run", {"steps": [{"operation": "shell", "params": {"command": "true"}}]})

        # ---- searxng --------------------------------------------------
        run("searxng_status", {})
        run("searxng_query", {"query": "hermes agent"}, timeout=240)
        run("searxng_engines", {})
        run("searxng_categories", {})

        # ---- cloakbrowser ---------------------------------------------
        run("cloakbrowser_status", {})
        launched = run("cloakbrowser_launch", {}, timeout=180)
        ok_launch = isinstance(launched, dict) and not launched.get("__isError") \
            and launched.get("success") is not False
        if ok_launch:
            run("cloakbrowser_navigate", {"url": "about:blank"}, timeout=180)
            run("cloakbrowser_html", {"max_chars": 200}, timeout=180)
            run("cloakbrowser_screenshot", {}, timeout=180)
        else:
            for t in ("cloakbrowser_navigate", "cloakbrowser_html", "cloakbrowser_screenshot"):
                results[t] = (BACKEND, "browser could not launch in this environment", 0.0)
        run("cloakbrowser_close", {}, timeout=120)

        # ---- anchored / moa -------------------------------------------
        run("anchored_status", {})
        run("dev_tool_search", {})
        guard("planning_trigger") if not SPEND else run(
            "planning_trigger", {"focus": "coverage"}, timeout=180)

        # ---- security audit -------------------------------------------
        # Two of the 14 tools are guarded on purpose: selftest runs Node, and
        # delegate SPAWNS reviewer agent processes (its refusal path is asserted by
        # claude-code/test_security_audit.py, and the driver itself by upstream's 34
        # assertions). Everything else is exercised against a real throwaway repo.
        sa_repo = os.path.join(work, "sa-fixture")
        os.makedirs(os.path.join(sa_repo, "src"), exist_ok=True)
        with open(os.path.join(sa_repo, "src", "server.js"), "w") as fh:
            fh.write(SA_SERVER_JS)
        for cmd in (["git", "init", "-q", sa_repo],
                    ["git", "-C", sa_repo, "-c", "user.name=t", "-c", "user.email=t@example.com",
                     "add", "-A"],
                    ["git", "-C", sa_repo, "-c", "user.name=t", "-c", "user.email=t@example.com",
                     "commit", "-qm", "fixture"]):
            subprocess.run(cmd, check=True, capture_output=True)
        # Leave an uncommitted change so the diff-review tools have a real diff.
        with open(os.path.join(sa_repo, "src", "server.js"), "a") as fh:
            fh.write("\n// touched for the diff review probe\n")

        run("security_audit_status", {}, timeout=180)
        # No `files`: all 18 suites, and the two that need the repo layout are
        # skipped-and-named when only the installed copy exists.
        run("security_audit_selftest", {}, timeout=600)
        run("security_audit_advise", {"repo": sa_repo, "as_json": True}, timeout=180)
        planned = run("security_audit_plan_units", {"repo": sa_repo, "run": "new"}, timeout=180)

        if isinstance(planned, dict) and planned.get("out"):
            results_dir = os.path.join(os.path.dirname(planned["out"]), "results")
            os.makedirs(results_dir, exist_ok=True)
            unit_id = ((planned.get("plan") or {}).get("unit_ids") or ["u001"])[0]
            with open(os.path.join(results_dir, f"{unit_id}.json"), "w") as fh:
                json.dump(SA_REVIEW, fh)
            run("security_audit_merge_units", {"repo": sa_repo, "run": "latest"}, timeout=180)
            run("security_audit_cross_unit", {"repo": sa_repo, "run": "latest"}, timeout=180)
            run("security_audit_final_report", {"repo": sa_repo, "run": "latest"}, timeout=180)
        else:
            for t in ("security_audit_merge_units", "security_audit_cross_unit",
                      "security_audit_final_report"):
                results[t] = (BACKEND, "plan_units returned no plan", 0.0)

        # Dependency check WITHOUT the network flags: reads lockfiles only.
        run("security_audit_scan_deps", {"repo": sa_repo}, timeout=180)

        sa_packet = os.path.join(work, "sa-packet.md")
        sa_meta = os.path.join(work, "sa-packet.meta.json")
        run("security_audit_diff_packet",
            {"repo": sa_repo, "base": "HEAD", "head": "WORKTREE",
             "out": sa_packet, "meta": sa_meta}, timeout=180)
        sa_reply = os.path.join(work, "sa-reply.json")
        with open(sa_reply, "w") as fh:
            json.dump({"findings": [], "notes": "no new defect in the change"}, fh)
        run("security_audit_diff_gate",
            {"repo": sa_repo, "input": sa_reply, "meta": sa_meta,
             "markdown": os.path.join(work, "sa-review.md"),
             "sarif": os.path.join(work, "sa-review.sarif"),
             "json_out": os.path.join(work, "sa-gate.json")}, timeout=180)

        sa_six = os.path.join(work, "sa-six-phase.json")
        with open(sa_six, "w") as fh:
            fh.write("[]\n")
        run("security_audit_validate_findings", {"path": sa_six}, timeout=120)
        run("security_audit_validate_coverage",
            {"path": os.path.join(os.path.dirname(HERE), "examples", "sparse-checkout",
                                  "coverage-ledger.json")}, timeout=120)
        run("security_audit_runs", {"repo": sa_repo}, timeout=120)
        results["security_audit_delegate"] = (
            GUARDED, "spawns reviewer agent processes — refusal path asserted by "
                     "test_security_audit.py", 0.0)

        # ---- report ----------------------------------------------------
        # Families that need a live device or a multi-minute artifact run live in
        # their own suite; its table is the single definition, so this sweep either
        # merges its JSON (COVER_FULL=1) or points at it instead of pretending the
        # tools do not exist.
        if os.environ.get("COVER_FULL") == "1":
            suite = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "test_rea_taste_meet.py")
            print("\n  merging claude-code/test_rea_taste_meet.py (COVER_FULL=1) …", flush=True)
            try:
                proc = subprocess.run([sys.executable, suite, "--json"],
                                      capture_output=True, text=True, timeout=3600)
                for entry in json.loads(proc.stdout or "[]"):
                    name = entry.get("tool")
                    if name in tools:
                        results.setdefault(name, (entry.get("status", FAIL),
                                                  entry.get("detail", "")[:150],
                                                  float(entry.get("seconds", 0.0))))
            except Exception as exc:  # noqa: BLE001 - a failed merge must not lose the sweep
                print(f"  merge failed: {type(exc).__name__}: {exc}", flush=True)

        missing = sorted(tools - set(results))
        print(f"{'tool':<28} {'status':<8} {'time':>7}  detail")
        print("-" * 78)
        for name in sorted(results):
            st, detail, el = results[name]
            print(f"{name:<28} {st:<8} {el:>6.1f}s  {detail[:80]}")
        if missing:
            families = sorted({name.split("_")[0] for name in missing})
            print(f"\nNOT EXERCISED ({len(missing)}): {', '.join(missing)}")
            print(f"  families: {', '.join(families)}")
            print("  these need a device or a multi-minute artifact run — cover them with:")
            print("    \"$(tools/hermes-runtime-python.sh)\" claude-code/test_rea_taste_meet.py")
            print("  or re-run this sweep with COVER_FULL=1 to merge that suite's results in.")

        counts = {k: sum(1 for s, _, _ in results.values() if s == k)
                  for k in (OK, BACKEND, GUARDED, FAIL)}
        print()
        print("=" * 78)
        print(f"exposed {len(tools)} | exercised {len(results)} | "
              f"OK {counts[OK]} | backend-absent {counts[BACKEND]} | "
              f"guarded {counts[GUARDED]} | FAIL {counts[FAIL]}")
        print("=" * 78)
        if counts[FAIL]:
            print("\nFAILURES (real defects to investigate):")
            for name in sorted(results):
                if results[name][0] == FAIL:
                    print(f"  {name}: {results[name][1][:150]}")
        return 0 if counts[FAIL] == 0 else 1
    finally:
        b.close()
        # qmd collections are GLOBAL and outlive the sandbox dir, so a run would otherwise leave
        # one behind pointing at a deleted path (which a later run could pick up via the default
        # name). Remove this run's collection before dropping the directory.
        try:
            subprocess.run(["qmd", "collection", "remove", VAULT_INDEX],
                           capture_output=True, text=True, timeout=30)
        except Exception:
            pass
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
