"""Unit tests for ObsidianHindsightProvider (composition with a fake Hindsight provider)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List

PKG_DIR = Path(__file__).resolve().parent.parent
if str(PKG_DIR.parent) not in sys.path:
    sys.path.insert(0, str(PKG_DIR.parent))

# Import the plugin package under a synthetic name so relative imports resolve.
_spec = importlib.util.spec_from_file_location(
    "obsidian_hindsight_under_test", PKG_DIR / "__init__.py",
    submodule_search_locations=[str(PKG_DIR)],
)
oh = importlib.util.module_from_spec(_spec)
sys.modules["obsidian_hindsight_under_test"] = oh
_spec.loader.exec_module(oh)

from agent.memory_provider import MemoryProvider, RecallStatus  # noqa: E402


class FakeInner(MemoryProvider):
    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.recall_text = "- remembered fact from hindsight"
        self.status = RecallStatus(provider_label="Hindsight", count=1)
        self.initialized_with = None

    @property
    def name(self) -> str:
        return "hindsight"

    def is_available(self) -> bool:
        return True

    def initialize(self, session_id: str, **kwargs) -> None:
        self.initialized_with = (session_id, kwargs)

    def system_prompt_block(self) -> str:
        return "# Hindsight Memory\nActive. Bank: hermes, budget: mid.\nUse hindsight_recall."

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        self.calls.append(("prefetch", query))
        return f"# Hindsight Memory (persistent cross-session context)\n{self.recall_text}" if self.recall_text else ""

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        self.calls.append(("queue_prefetch", query))

    def recall_status(self):
        return self.status

    def sync_turn(self, user_content, assistant_content, *, session_id="", messages=None, turn_author=None) -> None:
        self.calls.append(("sync_turn", user_content, assistant_content))

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        return [
            {"name": "hindsight_retain", "description": "retain", "parameters": {"type": "object", "properties": {}}},
            {"name": "hindsight_recall", "description": "recall", "parameters": {"type": "object", "properties": {}}},
        ]

    def handle_tool_call(self, tool_name: str, args: dict, **kwargs) -> str:
        return json.dumps({"inner_tool": tool_name, "args": args})

    def on_memory_write(self, action, target, content, metadata=None) -> None:
        self.calls.append(("on_memory_write", action, target, content))

    def post_setup(self, hermes_home, config) -> None:
        self.calls.append(("post_setup", hermes_home, bool(config)))

    def read_only_tool_names(self):
        return ["hindsight_recall", "hindsight_search_pages"]

    def on_session_switch(self, new_session_id, *, parent_session_id="", reset=False, **kwargs) -> None:
        self.calls.append(("on_session_switch", new_session_id, reset))

    def on_pre_compress(self, messages, *, require_checkpoint=False, **kwargs) -> str:
        if require_checkpoint:
            return "checkpointed"
        return ""

    def on_session_end(self, messages) -> None:
        self.calls.append(("on_session_end", len(messages)))

    pre_compress_checkpoint_api_version = 2

    def shutdown(self) -> None:
        self.calls.append(("shutdown",))


class ProviderTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name)
        (self.vault / "brain").mkdir()
        (self.vault / "brain" / "Key Decisions.md").write_text(
            "# Key Decisions\n\n- 2027-01-01: Obsidian wired as a Hermes memory layer next to Hindsight.\n",
            encoding="utf-8",
        )
        (self.vault / "agent-memory" / "hindsight").mkdir(parents=True)
        (self.vault / "agent-memory" / "hindsight" / "index.md").write_text(
            "---\ngenerated: hindsight\n---\n# Snapshot\n", encoding="utf-8"
        )
        os.environ["OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"] = "0"
        os.environ["HERMES_VAULT_DIR"] = str(self.vault)
        self.inner = FakeInner()
        self.provider = oh.ObsidianHindsightProvider()
        self.provider._inner = self.inner
        self.provider._inner_attempted = True
        self.provider._inner_tool_names = frozenset({"hindsight_retain", "hindsight_recall"})
        self.provider.initialize("sess-1", hermes_home=str(self.vault), platform="cli", agent_context="primary")

    def tearDown(self) -> None:
        for k in ("HERMES_VAULT_DIR", "OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"):
            os.environ.pop(k, None)
        self._tmp.cleanup()

    def test_name_and_availability(self) -> None:
        self.assertEqual(self.provider.name, "obsidian-hindsight")
        self.assertTrue(self.provider.is_available())
        self.assertEqual(self.provider.pre_compress_checkpoint_api_version, 2)
        self.assertIs(self.inner.initialized_with[0], "sess-1")

    def test_system_prompt_block_has_both_layers_and_vault_map(self) -> None:
        block = self.provider.system_prompt_block()
        self.assertIn("# Hindsight Memory", block)
        self.assertIn("# Obsidian Vault Memory", block)
        self.assertIn("brain/Key Decisions.md", block)
        self.assertIn("Authority:", block)
        # generated notes are never listed as authored notes
        self.assertNotIn("agent-memory/hindsight/index.md", block)
        # static per session
        self.assertEqual(block, self.provider.system_prompt_block())

    def test_prefetch_merges_vault_and_hindsight(self) -> None:
        text = self.provider.prefetch("Obsidian Hindsight memory layer", session_id="sess-1")
        self.assertIn("# Obsidian Vault Notes", text)
        self.assertIn("brain/Key Decisions.md", text)
        self.assertIn("# Hindsight Memory", text)
        self.assertIn("remembered fact from hindsight", text)
        self.assertLess(text.index("Obsidian"), text.index("Hindsight Memory"))
        status = self.provider.recall_status()
        self.assertIsNotNone(status)
        self.assertEqual(status.provider_label, "Hindsight + Obsidian")
        self.assertEqual(status.count, 2)  # 1 vault hit + 1 hindsight fact

    def test_prefetch_vault_only_when_hindsight_empty(self) -> None:
        self.inner.recall_text = ""
        self.inner.status = None
        text = self.provider.prefetch("Obsidian Hindsight memory layer", session_id="sess-1")
        self.assertIn("# Obsidian Vault Notes", text)
        status = self.provider.recall_status()
        self.assertEqual(status.provider_label, "Obsidian")
        self.assertEqual(status.count, 1)

    def test_recall_status_none_when_nothing(self) -> None:
        self.inner.recall_text = ""
        self.inner.status = None
        self.provider.prefetch("banana zebra xylophone", session_id="sess-1")
        self.assertIsNone(self.provider.recall_status())

    def test_queue_prefetch_and_sync_turn_delegate(self) -> None:
        self.provider.queue_prefetch("hello there", session_id="sess-1")
        self.provider.sync_turn("user said", "assistant said", session_id="sess-1", messages=[], turn_author=None)
        self.assertIn(("queue_prefetch", "hello there"), self.inner.calls)
        self.assertIn(("sync_turn", "user said", "assistant said"), self.inner.calls)

    def test_post_setup_and_read_only_tool_names_forward(self) -> None:
        self.provider.post_setup("/tmp/home", {"memory": {}})
        self.assertIn(("post_setup", "/tmp/home", True), self.inner.calls)
        ro = self.provider.read_only_tool_names()
        for name in ("hindsight_recall", "hindsight_search_pages", "vault_search", "vault_get",
                     "vault_multi_get", "vault_status", "vault_standup"):
            self.assertIn(name, ro)
        self.assertNotIn("vault_write", ro)
        self.assertNotIn("vault_reindex", ro)

    def test_tool_schemas_union(self) -> None:
        names = [s["name"] for s in self.provider.get_tool_schemas()]
        for expected in ("hindsight_retain", "hindsight_recall", "vault_search", "vault_get", "vault_multi_get",
                         "vault_write", "vault_reindex", "vault_status", "vault_standup"):
            self.assertIn(expected, names)
        self.assertEqual(len(names), len(set(names)))

    def test_tool_routing(self) -> None:
        res = json.loads(self.provider.handle_tool_call("vault_search", {"query": "Obsidian"}, hermes_home="/x"))
        self.assertGreaterEqual(res["count"], 1)
        res = json.loads(self.provider.handle_tool_call("hindsight_recall", {"query": "x"}))
        self.assertEqual(res["inner_tool"], "hindsight_recall")

    def test_vault_write_tool_and_generated_refusal(self) -> None:
        res = json.loads(self.provider.handle_tool_call(
            "vault_write", {"title": "Memory Architecture", "content": "Hindsight engine plus Obsidian vault.", "tags": ["memory"]}
        ))
        self.assertTrue(res["ok"])
        self.assertTrue((self.vault / "notes" / "memory-architecture.md").is_file())
        refused = json.loads(self.provider.handle_tool_call(
            "vault_write", {"title": "Snapshot", "content": "x", "path": "agent-memory/hindsight/index.md", "mode": "replace"}
        ))
        self.assertIn("error", refused)

    def test_status_tool_reports_both(self) -> None:
        res = json.loads(self.provider.handle_tool_call("vault_status", {}))
        self.assertEqual(res["provider"], "obsidian-hindsight")
        self.assertEqual(res["hindsight"]["provider"], "loaded")
        self.assertEqual(Path(res["vault_dir"]), self.vault)

    def test_hooks_delegate(self) -> None:
        self.provider.on_memory_write("add", "memory", "rule x", metadata={"k": "v"})
        self.provider.on_session_switch("sess-2", reset=True)
        self.assertEqual(self.provider.on_pre_compress([{"role": "user", "content": "x"}], require_checkpoint=True), "checkpointed")
        self.provider.on_session_end([{"role": "user", "content": "x"}])
        self.provider.shutdown()
        kinds = [c[0] for c in self.inner.calls]
        for expected in ("on_memory_write", "on_session_switch", "on_session_end", "shutdown"):
            self.assertIn(expected, kinds)


class VaultOnlyTest(unittest.TestCase):
    """Hindsight missing or down: the vault layer still runs on its own."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name)
        (self.vault / "brain").mkdir()
        (self.vault / "brain" / "Patterns.md").write_text(
            "# Patterns\n\n- Fix the defect class, not one instance.\n", encoding="utf-8"
        )
        os.environ["OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"] = "0"
        os.environ["HERMES_VAULT_DIR"] = str(self.vault)
        self.provider = oh.ObsidianHindsightProvider()
        self.provider._inner = None
        self.provider._inner_attempted = True  # never reach the real hindsight plugin
        self.provider.initialize("solo-1", hermes_home=str(self.vault), platform="cli", agent_context="primary")

    def tearDown(self) -> None:
        for k in ("HERMES_VAULT_DIR", "OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"):
            os.environ.pop(k, None)
        self._tmp.cleanup()

    def test_prompt_block_hides_secret_looking_notes(self) -> None:
        (self.vault / "notes").mkdir()
        (self.vault / "notes" / "api_key.md").write_text("# API Key\n\nsk-live-abc1234567890abcdefghijkl\n", encoding="utf-8")
        (self.vault / "notes" / "cook.md").write_text("# Cooking\n\nrecipes.\n", encoding="utf-8")
        blk = self.provider.system_prompt_block()
        self.assertNotIn("api_key", blk)
        self.assertIn("notes/cook.md", blk)
        self.assertIn("Authored notes (2):", blk)
        self.assertIn("1 secret-looking", blk)

    def test_vault_only_lifecycle(self) -> None:
        names = [s["name"] for s in self.provider.get_tool_schemas()]
        self.assertEqual(
            sorted(names),
            sorted(["vault_search", "vault_get", "vault_multi_get", "vault_write", "vault_reindex", "vault_status", "vault_standup"]),
        )
        block = self.provider.system_prompt_block()
        self.assertNotIn("# Hindsight Memory", block)
        self.assertIn("# Obsidian Vault Memory", block)
        self.assertIn("brain/Patterns.md", block)
        text = self.provider.prefetch("how do we fix a defect class", session_id="solo-1")
        self.assertIn("# Obsidian Vault Notes", text)
        self.assertIn("brain/Patterns.md", text)
        status = self.provider.recall_status()
        self.assertEqual(status.provider_label, "Obsidian")
        self.assertEqual(status.count, 1)
        # writes still work with no Hindsight at all
        res = json.loads(self.provider.handle_tool_call("vault_write", {"title": "Solo Note", "content": "kept"}))
        self.assertTrue(res["ok"])
        # sync_turn and the missing-inner hooks are safe no-ops
        self.provider.sync_turn("u", "a", session_id="solo-1", messages=None, turn_author=None)
        self.provider.on_memory_write("add", "memory", "x", metadata={})
        self.assertEqual(self.provider.on_pre_compress([{"role": "user", "content": "x"}]), "")
        with self.assertRaises(RuntimeError):
            self.provider.on_pre_compress([{"role": "user", "content": "x"}], require_checkpoint=True)
        self.assertTrue(self.provider.read_only_tool_names())
        self.provider.post_setup("/tmp/home", {})  # no inner: safe no-op
        self.provider.shutdown()


class SlowInner(FakeInner):
    def __init__(self, delay: float = 1.2) -> None:
        super().__init__()
        self.delay = delay

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        self.calls.append(("prefetch", query))
        import time

        time.sleep(self.delay)
        return "# Hindsight Memory\nslow fact"


class ProviderHardeningTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name)
        (self.vault / "brain").mkdir()
        (self.vault / "brain" / "Payments.md").write_text(
            "# Payments\n\nDuitNow QR payments decision for myMOE.\n", encoding="utf-8"
        )
        os.environ["OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"] = "0"
        os.environ["HERMES_VAULT_DIR"] = str(self.vault)
        os.environ["OBSIDIAN_HINDSIGHT_LOCK_FILE"] = str(self.vault / ".lock" / "write.lock")
        os.environ["OBSIDIAN_HINDSIGHT_INNER_PREFETCH_TIMEOUT"] = "0.3"
        self.inner = SlowInner()
        self.provider = oh.ObsidianHindsightProvider()
        self.provider._inner = self.inner
        self.provider._inner_attempted = True
        self.provider._inner_tool_names = frozenset({"hindsight_retain"})
        self.provider.initialize("slow-1", hermes_home=str(self.vault), platform="cli", agent_context="primary")

    def tearDown(self) -> None:
        for k in ("OBSIDIAN_HINDSIGHT_INNER_PREFETCH_TIMEOUT", "OBSIDIAN_HINDSIGHT_INNER_STUCK_AFTER",
                  "OBSIDIAN_HINDSIGHT_LOCK_FILE", "HERMES_VAULT_DIR", "OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"):
            os.environ.pop(k, None)
        self._tmp.cleanup()

    def test_slow_inner_prefetch_bounded_vault_still_lands(self) -> None:
        import time

        t0 = time.time()
        text = self.provider.prefetch("payments duitnow decision", session_id="slow-1")
        elapsed = time.time() - t0
        self.assertLess(elapsed, 0.9)
        self.assertIn("# Obsidian Vault Notes", text)
        self.assertIn("brain/Payments.md", text)
        self.assertNotIn("# Hindsight Memory", text)
        self.assertFalse(self.provider._inner_ok_this_turn)
        # status stays honest: Hindsight did not answer this turn
        st = self.provider.recall_status()
        self.assertEqual(st.provider_label, "Obsidian")

    def test_no_stacked_inner_prefetch_while_previous_runs(self) -> None:
        self.provider.prefetch("payments duitnow decision", session_id="slow-1")
        self.provider.prefetch("payments duitnow decision", session_id="slow-1")
        prefetches = [c for c in self.inner.calls if c[0] == "prefetch"]
        queues = [c for c in self.inner.calls if c[0] == "queue_prefetch"]
        self.assertEqual(len(prefetches), 1)
        self.assertTrue(queues)
        # let the slow thread finish before the temp vault disappears
        import time

        time.sleep(1.1)

    def test_vault_get_max_chars_through_tool(self) -> None:
        big = self.vault / "notes"
        big.mkdir(exist_ok=True)
        (big / "big.md").write_text("# Big\n\n" + ("word " * 1200), encoding="utf-8")
        res = json.loads(self.provider.handle_tool_call("vault_get", {"title": "notes/big.md", "max_chars": 1000}))
        self.assertTrue(res.get("truncated"))
        self.assertTrue(res["body"].endswith("[truncated]"))

    def test_handle_tool_call_tolerates_non_dict_args(self) -> None:
        out = self.provider.handle_tool_call("vault_search", None)
        self.assertIn('"results"', out)
        out = self.provider.handle_tool_call("vault_get", ["not", "a", "dict"])
        self.assertIn('"error"', out)

    def test_vault_write_tool_reports_origin(self) -> None:
        res = json.loads(self.provider.handle_tool_call("vault_write", {"title": "From Tool", "content": "hello"}))
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("origin"), "agent")
        self.assertIn("origin: hermes-agent", (self.vault / res["path"]).read_text(encoding="utf-8"))

    def test_backup_paths_include_vault_and_bridge_state(self) -> None:
        paths = self.provider.backup_paths()
        self.assertIn(str(self.vault), paths)
        bsd = Path(oh.BRIDGE_STATE_DIR).expanduser()
        if bsd.exists():
            self.assertIn(str(bsd), paths)


class PluginEntryTest(unittest.TestCase):
    def test_register_registers_provider_and_vault_command(self) -> None:
        registered = {}

        class Ctx:
            def register_memory_provider(self, provider):
                registered["provider"] = provider

            def register_command(self, *, name, description, handler):
                registered["command"] = (name, handler)

        os.environ["OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"] = "0"
        oh.register(Ctx())
        self.assertIsInstance(registered["provider"], oh.ObsidianHindsightProvider)
        self.assertEqual(registered["command"][0], "vault")
        self.assertTrue(callable(registered["command"][1]))

    def test_vault_command_never_raises_and_help_lists_verbs(self) -> None:
        os.environ["OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"] = "0"
        self.assertIn("/vault search", oh._cmd_vault(""))
        self.assertIn("unknown vault command", oh._cmd_vault("bogus-verb"))
        self.assertIsInstance(oh._cmd_vault("search"), str)
        self.assertEqual(oh._cmd_vault("search zzznomatchzzzqwerty"), "No notes matched.")


class PrefetchEdgesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name)
        (self.vault / "brain").mkdir()
        (self.vault / "brain" / "Payments.md").write_text(
            "# Payments\n\nDuitNow QR payments decision for myMOE.\n", encoding="utf-8"
        )
        os.environ["OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"] = "0"
        os.environ["HERMES_VAULT_DIR"] = str(self.vault)
        os.environ["OBSIDIAN_HINDSIGHT_INNER_PREFETCH_TIMEOUT"] = "0.5"
        os.environ["OBSIDIAN_HINDSIGHT_LOCK_FILE"] = str(self.vault / ".lock" / "write.lock")
        self.inner = SlowInner(delay=0.8)
        self.provider = oh.ObsidianHindsightProvider()
        self.provider._inner = self.inner
        self.provider._inner_attempted = True
        self.provider.initialize("edge-1", hermes_home=str(self.vault), platform="cli", agent_context="primary")

    def tearDown(self) -> None:
        for k in ("OBSIDIAN_HINDSIGHT_INNER_PREFETCH_TIMEOUT", "OBSIDIAN_HINDSIGHT_INNER_STUCK_AFTER",
                  "OBSIDIAN_HINDSIGHT_LOCK_FILE", "HERMES_VAULT_DIR", "OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"):
            os.environ.pop(k, None)
        self._tmp.cleanup()

    def test_stuck_inner_prefetch_thread_is_abandoned(self) -> None:
        import threading

        release = threading.Event()

        class BlockingInner(SlowInner):
            def __init__(self) -> None:
                super().__init__(delay=0.0)

            def prefetch(self, query: str, *, session_id: str = "") -> str:
                self.calls.append(("prefetch", query))
                release.wait(10.0)
                return "# Hindsight Memory\nlate fact"

        blocking = BlockingInner()
        self.provider._inner = blocking
        os.environ["OBSIDIAN_HINDSIGHT_INNER_STUCK_AFTER"] = "5"
        self.provider.prefetch("payments duitnow", session_id="edge-1")
        self.assertEqual(sum(1 for c in blocking.calls if c[0] == "prefetch"), 1)
        self.provider.prefetch("payments duitnow", session_id="edge-1")
        self.assertEqual(sum(1 for c in blocking.calls if c[0] == "prefetch"), 1)
        self.provider._inner_prefetch_started -= 100.0
        self.provider.prefetch("payments duitnow", session_id="edge-1")
        self.assertEqual(sum(1 for c in blocking.calls if c[0] == "prefetch"), 2)
        release.set()

    def test_prefetch_none_query_is_safe(self) -> None:
        self.inner.delay = 0.05
        out = self.provider.prefetch(None, session_id="edge-1")
        self.assertIn("slow fact", out)
        self.inner.delay = 0.8
        self.assertIsInstance(self.provider.prefetch(None, session_id="edge-1"), str)

    def test_concurrent_prefetch_never_starts_two_inner_calls(self) -> None:
        import threading

        threads = [threading.Thread(target=self.provider.prefetch, args=("payments duitnow",), kwargs={"session_id": "edge-1"}) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        pref = [c for c in self.inner.calls if c[0] == "prefetch"]
        queues = [c for c in self.inner.calls if c[0] == "queue_prefetch"]
        self.assertEqual(len(pref), 1)
        self.assertGreaterEqual(len(queues), 1)

    def test_multi_get_capped_at_ten(self) -> None:
        titles = [f"notes/missing-{i}.md" for i in range(14)]
        res = json.loads(self.provider.handle_tool_call("vault_multi_get", {"titles": titles}))
        self.assertEqual(len(res.get("notes", {})), 10)
        self.assertEqual(res.get("skipped"), 4)


if __name__ == "__main__":
    unittest.main()
