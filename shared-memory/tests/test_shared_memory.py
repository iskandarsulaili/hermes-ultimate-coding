"""Unit tests for shared-memory MCP server and Claude Code hooks (no network, temp vault)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

import shared_memory_mcp as sm  # noqa: E402
import claude_code_hooks as hooks  # noqa: E402


class SharedMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._env = {k: os.environ.get(k) for k in ("HERMES_VAULT_DIR",)}
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / "vault"
        (self.vault / "brain").mkdir(parents=True)
        (self.vault / "brain" / "North Star.md").write_text("# North Star\n\nUser note about decisions and memory.\n", encoding="utf-8")
        os.environ["HERMES_VAULT_DIR"] = str(self.vault)
        # Point Hindsight at a closed port so every test exercises the degraded path quickly.
        self.mem = sm.SharedMemory("claude", hindsight_url="http://127.0.0.1:9", bank="hermes")
        self.mem.vault._explicit_vault = str(self.vault)
        self.mem.vault._vault_dir = None

    def tearDown(self) -> None:
        sm.close_hindsight(self.mem)
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_initialize_and_tools_list(self) -> None:
        reply = sm.handle_request(self.mem, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(reply["result"]["serverInfo"]["name"], "shared-memory")
        tools = sm.handle_request(self.mem, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"memory_recall", "note_search", "note_get", "note_write", "memory_retain", "memory_status"})
        self.assertIsNone(sm.handle_request(self.mem, {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        err = sm.handle_request(self.mem, {"jsonrpc": "2.0", "id": 3, "method": "nope"})
        self.assertEqual(err["error"]["code"], -32601)

    def test_write_tags_source_and_scope_and_scope_filter(self) -> None:
        w = self.mem.note_write("Global Fact One", "a global fact about memory", scope="global", tags=["g"])
        self.assertTrue(w.get("ok"))
        got = self.mem.note_get(w["path"])
        self.assertIn("source:claude", got.get("tags", []))
        self.assertIn("scope:global", got.get("tags", []))
        wf = self.mem.note_write("Project Fact Foo", "a fact only for project foo", scope="project", project="foo")
        self.assertTrue(wf.get("ok"))
        self.assertIn("scope:project:foo", self.mem.note_get(wf["path"]).get("tags", []))
        # codex (new agent) only reads project bar + global + user notes: no foo note
        codex = sm.SharedMemory("codex", hindsight_url="http://127.0.0.1:9")
        codex.vault._explicit_vault = str(self.vault)
        res = codex.memory_recall("fact memory", scope="project", limit=5)
        paths = [h["path"] for h in res["vault"]]
        self.assertIn("notes/claude/global-fact-one.md", paths)
        self.assertNotIn("notes/claude/project-fact-foo.md", paths)
        self.assertTrue(any("hindsight" in d for d in res["degraded"]))
        # asking for project foo (cwd name via norm_scope) sees it
        res_foo = codex.memory_recall("fact foo", scope="project:foo", limit=5)
        self.assertIn("notes/claude/project-fact-foo.md", [h["path"] for h in res_foo["vault"]])
        sm.close_hindsight(codex)

    def test_note_get_and_search_and_status(self) -> None:
        self.mem.note_write("Findable Note", "searchable body about payments", scope="global")
        got = self.mem.note_get("Findable Note")
        self.assertEqual(got.get("path"), "notes/claude/findable-note.md")
        self.assertTrue(got.get("body", "").startswith("# Findable Note"))
        found = self.mem.note_search("payments", scope="global")
        self.assertEqual([h["path"] for h in found["results"]][:1], ["notes/claude/findable-note.md"])
        self.assertTrue(self.mem.note_get("no such note at all").get("error"))
        st = self.mem.memory_status()
        self.assertEqual(st["agent"], "claude")
        self.assertFalse(st["hindsight"]["ok"])
        self.assertIn("authority order", st["authority"].lower())

    def test_retain_is_tagged_and_reports_failure_honestly(self) -> None:
        r = self.mem.memory_retain("a durable fact", scope="project", project="foo")
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("scope"), "project:foo")
        self.assertIn("error", r)
        self.assertFalse(self.mem.memory_retain("", scope="global").get("ok"))

    def test_bad_tool_arguments_do_not_crash(self) -> None:
        out = sm.call_tool(self.mem, "memory_recall", {"query": "memory", "bogus": 1})
        self.assertIn("vault", out)
        self.assertIn("error", sm.call_tool(self.mem, "no_such_tool", {}))
        self.assertIn("error", sm.call_tool(self.mem, "memory_recall", "not-a-dict"))

    def test_hook_recall_uses_short_timeout_and_hides_degraded_noise(self) -> None:
        mem = hooks._memory()
        try:
            self.assertEqual(mem.hindsight.timeout, 3.0)
        finally:
            sm.close_hindsight(mem)
        text = hooks._format_recall({"vault": [{"path": "a.md", "excerpt": "x"}], "hindsight": [],
                                      "degraded": ["hindsight: down"]})
        self.assertIn("vault a.md", text)
        self.assertNotIn("degraded", text)

    def test_session_end_redacts_secrets_and_skips_trivial(self) -> None:
        text = hooks.redact_secrets("use sk-live-abcdefgh12345678 and password=hunter2 then Bearer abcdef1234567890")
        self.assertNotIn("sk-live", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("abcdef1234567890", text)
        self.assertIn("[REDACTED]", text)
        self.assertEqual(hooks.redact_secrets("ordinary text about cooking"), "ordinary text about cooking")

    def test_hooks_emit_valid_specific_output(self) -> None:
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            hooks.session_start({"cwd": str(self.vault), "session_id": "s1"})
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("Shared memory", payload["hookSpecificOutput"]["additionalContext"])
        self.assertIn("brain/North Star.md", payload["hookSpecificOutput"]["additionalContext"])
        buf = io.StringIO()
        with redirect_stdout(buf):
            hooks.user_prompt_submit({"cwd": str(self.vault), "prompt": "what did we decide about memory"})
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        # a slash command or tiny prompt emits nothing
        buf = io.StringIO()
        with redirect_stdout(buf):
            hooks.user_prompt_submit({"cwd": str(self.vault), "prompt": "/help"})
        self.assertEqual(buf.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
