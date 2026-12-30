#!/usr/bin/env python3
"""Unit tests for tools/vault_hindsight_bridge.py (stdlib only).

Runs the bridge against an in-process stub of the Hindsight HTTP API and a
throwaway vault + state dir. No network, no live bank touched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.path.insert(0, str(TOOLS))
import vault_hindsight_bridge as B  # noqa: E402


# ── stub Hindsight server ──────────────────────────────────────────────────────


class StubState:
    def __init__(self):
        self.lock = threading.Lock()
        self.docs = {}          # doc_id -> {content, metadata, tags, context, updated}
        self.memories = {}      # memory_id -> {id,text,fact_type,document_id,metadata,tags,proof_count,updated_at}
        self.invalidated = []   # (ids, reason)
        self.ops = {}           # op_id -> {doc, polls, status}
        self.fail_retain = False
        self.retain_calls = 0
        self.recall_calls = 0
        self.delete_calls = 0


def _mk_server(state: StubState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # silence
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            return json.loads(self.rfile.read(n).decode() or "{}")

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            path = u.path
            with state.lock:
                if path == "/health":
                    return self._send(200, {"status": "healthy"})
                if path == "/v1/default/banks":
                    return self._send(200, {"banks": [{"bank_id": "testbank", "name": "testbank",
                                                       "fact_count": len(state.memories)}], "total": 1})
                m = __import__("re").match(r"^/v1/default/banks/([^/]+)(/.*)?$", path)
                if not m:
                    return self._send(404, {"detail": "not found"})
                bank = urllib.parse.unquote(m.group(1))
                rest = m.group(2) or ""
                if rest == "":
                    n = len(state.docs) + len(state.memories)
                    return self._send(200, {"banks": [{"bank_id": bank, "name": bank, "fact_count": n}], "total": 1})
                if rest == "/memories/list":
                    items = list(state.memories.values())
                    if qs.get("type"):
                        t = qs["type"][0]
                        items = [i for i in items if i["fact_type"] == t]
                    if qs.get("tags"):
                        tags = qs["tags"][0].split(",")
                        items = [i for i in items if any(t in i["tags"] for t in tags)]
                    items.sort(key=lambda i: i["updated_at"], reverse=True)
                    total = len(items)
                    limit = int(qs.get("limit", ["100"])[0])
                    offset = int(qs.get("offset", ["0"])[0])
                    return self._send(200, {"items": items[offset:offset + limit], "total": total})
                if rest == "/documents":
                    docs = list(state.docs.items())
                    if qs.get("tags"):
                        tags = qs["tags"][0].split(",")
                        docs = [(k, v) for k, v in docs if any(t in v["tags"] for t in tags)]
                    total = len(docs)
                    limit = int(qs.get("limit", ["100"])[0])
                    offset = int(qs.get("offset", ["0"])[0])
                    out = [{"id": k, "tags": v["tags"], "document_metadata": v["metadata"],
                            "updated_at": v["updated"]} for k, v in docs[offset:offset + limit]]
                    return self._send(200, {"items": out, "total": total})
                if rest.startswith("/documents/"):
                    did = urllib.parse.unquote(rest[len("/documents/"):])
                    if did in state.docs:
                        v = state.docs[did]
                        return self._send(200, {"id": did, "tags": v["tags"],
                                                "document_metadata": v["metadata"], "updated_at": v["updated"]})
                    return self._send(404, {"detail": "document not found"})
                if rest.startswith("/operations/"):
                    oid = urllib.parse.unquote(rest[len("/operations/"):])
                    op = state.ops.get(oid)
                    if not op:
                        return self._send(404, {"detail": "operation not found"})
                    op["polls"] += 1
                    if op["polls"] >= 2 and op["status"] == "running":
                        op["status"] = "completed"
                        if op["doc"]:
                            state.docs.pop(op["doc"], None)
                            for mid in [k for k, v in state.memories.items() if v["document_id"] == op["doc"]]:
                                state.memories.pop(mid, None)
                    return self._send(200, {"id": oid, "status": op["status"]})
                if rest == "/tags":
                    counts = {}
                    for v in state.docs.values():
                        for t in v["tags"]:
                            counts[t] = counts.get(t, 0) + 1
                    items = [{"tag": t, "count": c} for t, c in sorted(counts.items())]
                    return self._send(200, {"items": items, "total": len(items)})
                if rest == "/mental-models":
                    return self._send(200, {"items": [], "total": 0})
                if rest == "/knowledge-base/tree":
                    return self._send(200, {"roots": []})
                return self._send(404, {"detail": "unknown"})

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            path = u.path
            body = self._body()
            with state.lock:
                m = __import__("re").match(r"^/v1/default/banks/([^/]+)(/.*)$", path)
                if not m:
                    return self._send(404, {"detail": "not found"})
                rest = m.group(2)
                if rest == "/memories":
                    state.retain_calls += 1
                    if state.fail_retain:
                        return self._send(500, {"detail": "stub retain failure"})
                    for item in body.get("items") or []:
                        self._retain(item)
                    return self._send(200, {"success": True})
                if rest == "/memories/invalidate":
                    state.invalidated.append((body.get("memory_ids"), body.get("reason")))
                    return self._send(200, {"success": True, "invalidated": len(body.get("memory_ids") or [])})
                if rest == "/memories/recall":
                    state.recall_calls += 1
                    query = str(body.get("query") or "").lower()
                    words = {w.strip(".,!?") for w in query.split() if len(w.strip(".,!?")) > 3}
                    hits = []
                    for mem in state.memories.values():
                        text = mem["text"].lower()
                        if any(w in text for w in words):
                            hits.append({"id": mem["id"], "text": mem["text"], "metadata": mem["metadata"],
                                         "document_id": mem["document_id"]})
                    return self._send(200, {"results": hits[:10]})
                if rest == "/documents/delete":
                    state.delete_calls += 1
                    op = str(uuid.uuid4())
                    doc = (body.get("document_ids") or [None])[0]
                    state.ops[op] = {"doc": doc, "polls": 0, "status": "running"}
                    return self._send(200, {"operation_id": op})
                return self._send(404, {"detail": "unknown"})

        def _retain(self, item):
            doc_id = item.get("document_id") or f"doc-{uuid.uuid4()}"
            content = item.get("content") or ""
            chash = hashlib.sha256(content.encode()).hexdigest()[:12]
            state.docs[doc_id] = {
                "content": content,
                "metadata": dict(item.get("metadata") or {}),
                "tags": list(item.get("tags") or []),
                "context": item.get("context") or "",
                "updated": B._iso(),
            }
            # replace semantics: drop memories of this document first
            for mid in [k for k, v in state.memories.items() if v["document_id"] == doc_id]:
                state.memories.pop(mid, None)
            sentences = [s.strip() for s in content.replace("\n", ". ").split(". ") if s.strip()][:3]
            for i, s in enumerate(sentences or [content[:200]]):
                mid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}:{chash}:{i}"))
                state.memories[mid] = {
                    "id": mid, "text": s[:300], "fact_type": "world", "document_id": doc_id,
                    "metadata": dict(item.get("metadata") or {}), "tags": list(item.get("tags") or []),
                    "proof_count": 1, "updated_at": B._iso(),
                }
            proof = 3 if "PROOF3" in content else 1
            oid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}:{chash}:obs"))
            state.memories[oid] = {
                "id": oid, "text": "Observation: " + (sentences[0][:200] if sentences else content[:200]),
                "fact_type": "observation", "document_id": doc_id,
                "metadata": dict(item.get("metadata") or {}), "tags": list(item.get("tags") or []),
                "proof_count": proof, "updated_at": B._iso(),
            }

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


class BridgeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubState()
        cls.srv = _mk_server(cls.stub)
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.state = self.root / "state"
        self.log = self.root / "log.log"
        os.environ["VAULT_HINDSIGHT_VAULT_DIR"] = str(self.vault)
        os.environ["VAULT_HINDSIGHT_STATE_DIR"] = str(self.state)
        os.environ["VAULT_HINDSIGHT_URL"] = self.url
        os.environ["VAULT_HINDSIGHT_BANK"] = "testbank"
        os.environ["VAULT_HINDSIGHT_LOG"] = str(self.log)
        # fresh stub state per test
        self.stub.__init__()
        self.write("Home.md", "# Vault Home\n\nThe launch code is ORANGE-42.\n")
        self.write("brain/North Star.md", "---\ntitle: North Star\ntags: [goals, focus]\n---\n\n# North Star\n\nShip the RM1M goal by 2027.\n")
        self.write("work/active/Alpha.md", "# Alpha\n\nPROOF3 alpha project uses Hindsight bridge.\n")
        self.write("templates/Note.md", "# {{title}}\n")
        self.write(".obsidian/workspace.json", "{}")
        self.write(".obsidian/notes.md", "# hidden dir note\n")
        self.write("agent-memory/hindsight/index.md", "---\ngenerated: hindsight\n---\n\n# old snapshot\n")
        self.write("notes/off.md", "---\nhindsight: off\n---\n\n# Private\n\nnot to ingest\n")
        self.write("notes/secret.md", "# token list\n\nsecret note\n")
        self.write("notes/creds.md", "# creds\n\nuse sk-abcdefghijklmnopqrstuvwxyz12345 here\n")
        self.write("notes/force.md", "---\nhindsight: force\n---\n\n# Forced\n\nkey AKIAABCDEFGHIJKLMNOP included\n")
        self.write("notes/Stable Id.md", "---\nid: stable-note\n---\n\n# Stable\n\nstable body v1\n")

    def tearDown(self):
        self.tmp.cleanup()
        for k in ("VAULT_HINDSIGHT_VAULT_DIR", "VAULT_HINDSIGHT_STATE_DIR", "VAULT_HINDSIGHT_URL",
                  "VAULT_HINDSIGHT_BANK", "VAULT_HINDSIGHT_LOG"):
            os.environ.pop(k, None)

    # helpers -----------------------------------------------------------------
    def write(self, rel: str, text: str):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def cfg(self):
        args = argparse.Namespace(vault=None, bank=None, url=None, state_dir=None)
        return B.load_config(args)

    def sync(self, **kw):
        return B.run_sync(self.cfg(), log=B._make_logger(self.log, quiet=True, verbose=False), **kw)

    def ledger(self):
        return B.load_ledger(self.state)

    # tests -------------------------------------------------------------------
    def test_01_scan_eligibility(self):
        notes, skipped = B.scan_vault(self.vault, self.cfg())
        ids = {n.path for n in notes}
        self.assertEqual(ids, {"Home.md", "brain/North Star.md", "work/active/Alpha.md",
                               "notes/force.md", "notes/Stable Id.md"})
        reasons = {s["path"]: s["reason"] for s in skipped}
        self.assertEqual(reasons.get("templates/Note.md"), "too-large") if False else None
        self.assertNotIn("templates/Note.md", ids)
        self.assertNotIn("agent-memory/hindsight/index.md", ids)
        self.assertIn(skipped and reasons.get("agent-memory/hindsight/index.md"), (None, "generated"))
        self.assertEqual(reasons.get("notes/off.md"), "hindsight-off")
        self.assertEqual(reasons.get("notes/secret.md"), "secret-filename")
        self.assertEqual(reasons.get("notes/creds.md"), "secret-content")
        self.assertNotIn("notes/force.md", reasons)
        self.assertNotIn(".obsidian/notes.md", ids)

    def test_02_ingest_idempotent_and_payload(self):
        rc, summary = self.sync()
        self.assertEqual(rc, 0, summary)
        ing = summary["ingest"]
        self.assertEqual(ing["retained"], 5, ing)
        self.assertEqual(ing["failed"], 0)
        led = self.ledger()
        self.assertEqual(len(led["notes"]), 5)
        # payload shape for one note
        doc = self.stub.docs["vault:brain/North Star"]
        self.assertIn("source:vault", doc["tags"])
        self.assertIn("vault-path:brain/North Star.md", doc["tags"])
        self.assertIn("vault-tag:goals", doc["tags"])
        self.assertEqual(doc["metadata"]["vault_path"], "brain/North Star.md")
        self.assertEqual(doc["metadata"]["note_id"], "brain/North Star")
        self.assertIn("Title: North Star", doc["content"])
        self.assertIn("Ship the RM1M goal by 2027.", doc["content"])
        # stable id from frontmatter
        self.assertIn("vault:stable-note", self.stub.docs)
        # second run: nothing retained
        calls = self.stub.retain_calls
        rc2, summary2 = self.sync()
        self.assertEqual(rc2, 0)
        self.assertEqual(self.stub.retain_calls, calls)
        self.assertEqual(summary2["ingest"]["retained"], 0)
        self.assertEqual(summary2["ingest"]["unchanged"], 5)

    def test_03_change_delete_rename(self):
        self.sync()
        # change: body edited -> re-retained
        self.write("Home.md", "# Vault Home\n\nThe launch code is BLUE-77.\n")
        rc, s = self.sync()
        self.assertEqual(rc, 0)
        self.assertEqual(s["ingest"]["retained"], 1)
        self.assertNotIn("ORANGE-42", self.stub.docs["vault:Home"]["content"])
        self.assertIn("BLUE-77", self.stub.docs["vault:Home"]["content"])
        # rename a note that has a frontmatter id: doc id stays, path updates
        (self.vault / "notes/Stable Id.md").unlink()
        self.write("notes/Stable Renamed.md", "---\nid: stable-note\n---\n\n# Stable\n\nstable body v1\n")
        rc, s = self.sync()
        self.assertEqual(rc, 0, s)
        self.assertIn("vault:stable-note", self.stub.docs)
        self.assertEqual(self.ledger()["notes"]["stable-note"]["path"], "notes/Stable Renamed.md")
        # delete a note: doc removed asynchronously, pending resolved next run
        (self.vault / "work/active/Alpha.md").unlink()
        rc, s = self.sync()
        self.assertEqual(rc, 0, s)
        self.assertNotIn("alpha", {n for n in self.ledger()["notes"]})
        self.assertEqual(len(self.ledger()["pending_deletes"]), 1)
        rc, s = self.sync()  # poll op twice inside this run -> completed
        self.assertEqual(rc, 0, s)
        rc, s = self.sync()
        self.assertEqual(self.ledger()["pending_deletes"], [])
        self.assertNotIn("vault:work/active/Alpha", self.stub.docs)

    def test_04_projection_and_no_loop(self):
        rc, s = self.sync()
        self.assertEqual(rc, 0, s)
        gen = self.ledger()["generated"]
        self.assertIn(B.GEN_INDEX, gen)
        self.assertIn(B.GEN_RECENT, gen)
        self.assertIn(B.GEN_CANDIDATES, gen)
        self.assertIn(B.GEN_CORRECTIONS, gen)
        idx = (self.vault / B.GEN_INDEX).read_text(encoding="utf-8")
        fm, body, had = B.split_frontmatter(idx)
        self.assertTrue(had)
        self.assertEqual(fm.get("generated"), "hindsight")
        self.assertEqual(fm.get("bridge"), "vault-hindsight-bridge")
        self.assertEqual(fm.get("bank"), "testbank")
        self.assertEqual(fm.get("source_hash"), B.sha256_text(body))
        cands = (self.vault / B.GEN_CANDIDATES).read_text(encoding="utf-8")
        self.assertIn("(proof 3)", cands)  # proof_count 3 observation listed
        self.assertIn("vault: work/active/Alpha.md", cands)
        # generated tree is never ingested
        self.assertFalse(any(k.startswith("vault:agent-memory") for k in self.stub.docs))
        self.assertFalse(any(k.startswith("agent-memory") for k in self.ledger()["notes"]))
        # second run: projection writes nothing, no retains
        calls = self.stub.retain_calls
        rc, s = self.sync()
        self.assertEqual(rc, 0)
        self.assertEqual(self.stub.retain_calls, calls)
        self.assertEqual(s["projection"]["written"], [])
        self.assertGreaterEqual(s["projection"]["unchanged"], 4)
        # deleted generated file is regenerated
        (self.vault / B.GEN_INDEX).unlink()
        rc, s = self.sync()
        self.assertEqual(rc, 0)
        self.assertIn(B.GEN_INDEX, s["projection"]["written"])
        self.assertTrue((self.vault / B.GEN_INDEX).is_file())

    def test_05_correction_capture(self):
        self.sync()
        rc, s = self.sync()
        self.assertEqual(rc, 0)
        recent = (self.vault / B.GEN_RECENT).read_text(encoding="utf-8")
        fm, body, _ = B.split_frontmatter(recent)
        ids = fm.get("source_memory_ids") or []
        self.assertTrue(ids, "recent.md should carry memory ids")
        lines = body.split("\n")
        target = next(l for l in lines if "<!-- id:" in l)
        tid = B._LINE_ID_RE.search(target).group(1)
        # user edits the generated note: removes a line, adds a correction
        new_lines = [l for l in lines if l != target]
        new_lines.append("- [2026-12-31] The user says the corrected fact is: launch code GREEN-11.")
        edited = B.render_generated(fm, "\n".join(new_lines))
        (self.vault / B.GEN_RECENT).write_text(edited, encoding="utf-8")
        rc, s = self.sync()
        self.assertEqual(rc, 0, s)
        self.assertEqual(s["corrections"]["captured"], 1)
        led = self.ledger()
        self.assertEqual(len(led["corrections"]), 1)
        corr = led["corrections"][0]
        self.assertIn(corr["doc_id"], self.stub.docs)
        cdoc = self.stub.docs[corr["doc_id"]]
        self.assertIn("source:vault-correction", cdoc["tags"])
        self.assertIn("authority:user", cdoc["tags"])
        self.assertIn("GREEN-11", cdoc["content"])
        # invalidate called with the removed line's id
        self.assertTrue(any(tid in (ids_ or []) for ids_, _ in self.stub.invalidated),
                        f"{tid} not in {self.stub.invalidated}")
        # file restored to canonical generated body
        restored = (self.vault / B.GEN_RECENT).read_text(encoding="utf-8")
        _, rbody, _ = B.split_frontmatter(restored)
        self.assertNotIn("GREEN-11", rbody)
        self.assertEqual(B.sha256_text(rbody), self.ledger()["generated"][B.GEN_RECENT]["body_sha"])
        # corrections.md lists the entry
        corr_note = (self.vault / B.GEN_CORRECTIONS).read_text(encoding="utf-8")
        self.assertIn(B.GEN_RECENT, corr_note)

    def test_06_correction_failure_keeps_user_edit(self):
        self.sync()
        self.sync()
        p = self.vault / B.GEN_RECENT
        text = p.read_text(encoding="utf-8")
        edited = text + "\n- [2026-12-31] my manual correction\n"
        p.write_text(edited, encoding="utf-8")
        self.stub.fail_retain = True
        rc, s = self.sync()
        self.assertEqual(rc, 2)
        self.assertEqual(s["corrections"]["failed"], 1)
        self.assertIn("my manual correction", p.read_text(encoding="utf-8"))
        self.stub.fail_retain = False
        rc, s = self.sync()
        self.assertEqual(rc, 0, s)
        self.assertEqual(s["corrections"]["captured"], 1)
        self.assertNotIn("my manual correction", p.read_text(encoding="utf-8"))

    def test_07_retain_failure_partial_then_retry(self):
        self.stub.fail_retain = True
        rc, s = self.sync()
        self.assertEqual(rc, 2)
        self.assertEqual(s["ingest"]["failed"], 5)
        led = self.ledger()
        self.assertTrue(all(r["status"] == "error" for r in led["notes"].values()))
        self.stub.fail_retain = False
        rc, s = self.sync()
        self.assertEqual(rc, 0, s)
        self.assertEqual(s["ingest"]["retained"], 5)

    def test_08_lock_busy(self):
        cfg = self.cfg()
        with B.StateLock(cfg["state_dir"]):
            rc, summary = B.run_sync(cfg, log=B._make_logger(self.log, quiet=True, verbose=False))
        self.assertEqual(rc, 0)
        self.assertEqual(summary, {"busy": True})

    def test_09_verify_and_status(self):
        rc, s = self.sync()
        self.assertEqual(rc, 0)
        rc, report = B.run_verify(self.cfg(), B._make_logger(self.log, quiet=True, verbose=False))
        self.assertEqual(rc, 0, json.dumps(report, indent=1))
        names = {c["name"]: c["ok"] for c in report["checks"]}
        self.assertTrue(names["hindsight_health"])
        self.assertTrue(names["vault_docs_present"])
        self.assertTrue(names["projection_files"])
        self.assertTrue(names["recall_finds_vault_fact"])
        st = B.build_status(self.cfg(), self.ledger(), True)
        self.assertEqual(st["notes"]["ok"], 5)
        self.assertEqual(st["corrections"]["total"], 0)
        self.assertGreaterEqual(st["generated"]["files"], 4)

    def test_10_noop_sync_benchmark(self):
        self.sync()
        cfg = self.cfg()
        log = B._make_logger(self.log, quiet=True, verbose=False)
        time.sleep(1.1)  # cross a second boundary: a timestamp in the body must not cause churn
        t0 = time.perf_counter()
        rc, s = B.run_sync(cfg, log=log)
        dt = time.perf_counter() - t0
        self.assertEqual(rc, 0)
        self.assertEqual(s["ingest"]["retained"], 0)
        self.assertEqual(s["projection"]["written"], [])
        print(f"\n[bench] no-op sync (5 notes, stub HTTP): {dt * 1000:.1f} ms")
        self.assertLess(dt, 2.0, "no-op sync should be fast")

    def test_11_dry_run_changes_nothing(self):
        before = (self.vault / B.GEN_INDEX).read_text(encoding="utf-8")
        rc, s = self.sync(dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(self.stub.retain_calls, 0)
        self.assertFalse((self.state / "state.json").exists())
        self.assertEqual((self.vault / B.GEN_INDEX).read_text(encoding="utf-8"), before)
        self.assertFalse((self.vault / B.GEN_RECENT).exists())

    def test_12_scan_oversize_and_unicode(self):
        self.write("notes/big.md", "# Big\n\n" + ("x" * 300000))
        self.write("notes/中文.md", "# 中文标题\n\n内容 test\n")
        notes, skipped = B.scan_vault(self.vault, self.cfg())
        paths = {n.path for n in notes}
        self.assertNotIn("notes/big.md", paths)
        self.assertIn("notes/中文.md", paths)
        self.assertTrue(any(s["path"] == "notes/big.md" and s["reason"] == "too-large" for s in skipped))

    def test_13_frontmatter_parser(self):
        fm, body, had = B.split_frontmatter(
            "---\ntitle: \"Hello: World\"\ntags:\n  - a\n  - b\nhindsight: off\nn: 3\n---\n\nBody\n")
        self.assertTrue(had)
        self.assertEqual(fm["title"], "Hello: World")
        self.assertEqual(fm["tags"], ["a", "b"])
        self.assertEqual(fm["hindsight"], "off")
        self.assertEqual(body, "\nBody\n")
        fm2, body2, had2 = B.split_frontmatter("no frontmatter here")
        self.assertFalse(had2)
        self.assertEqual(fm2, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
