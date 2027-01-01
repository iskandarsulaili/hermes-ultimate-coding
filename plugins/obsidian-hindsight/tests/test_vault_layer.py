"""Unit tests for the Obsidian vault memory layer (stdlib unittest, temp vault)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import vault_layer as vl  # noqa: E402


def _write(base: Path, rel: str, text: str) -> Path:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class VaultLayerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name)
        _write(self.vault, "Home.md", "# Hermes Vault\n\nIndex of the vault notes.\n")
        _write(
            self.vault,
            "brain/Key Decisions.md",
            "# Key Decisions\n\n- 2026-12-28: Keep the RM1M 2027 goal committed.\n"
            "- 2027-01-01: Obsidian vault wired as a Hermes memory layer.\n",
        )
        _write(
            self.vault,
            "brain/Gotchas.md",
            "# Gotchas\n\nLessons learned the hard way about config.yaml and the vault.\n"
            "A gotcha about Hindsight and qmd indexing.\n",
        )
        _write(self.vault, "work/active/Bridge.md", "# Bridge\n\nThe vault and Hindsight bridge sync.\n")
        _write(self.vault, "agent-memory/hindsight/index.md", "---\ngenerated: hindsight\n---\n# Snapshot\n")
        _write(self.vault, "templates/Note.md", "# Template\n")
        _write(self.vault, "brain/Private.md", "---\nhindsight: off\n---\n# Private\nsecret plan words\n")
        _write(self.vault, "notes/api_key.md", "# Not for prompts\nHindsight recall must skip this\n")
        self.layer = vl.VaultLayer(self.vault, recall_notes=3, recall_chars=200)
        os.environ["OBSIDIAN_HINDSIGHT_BRIDGE_SYNC"] = "0"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_scan_counts_and_flags(self) -> None:
        notes = {n.path: n for n in self.layer.scan(include_generated=True)}
        self.assertIn("Home.md", notes)
        self.assertTrue(notes["agent-memory/hindsight/index.md"].generated)
        self.assertTrue(notes["brain/Private.md"].hindsight_off)
        self.assertTrue(notes["notes/api_key.md"].secret)
        self.assertNotIn("templates/Note.md", notes)
        self.assertFalse(notes["brain/Key Decisions.md"].generated)

    def test_recall_ranks_relevant_note_first_and_skips_generated_private_secret(self) -> None:
        hits = self.layer.recall("keep the 2027 RM1M goal committed")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["path"], "brain/Key Decisions.md")
        paths = {h["path"] for h in self.layer.recall("Hindsight vault bridge snapshot secret api_key")}
        self.assertNotIn("agent-memory/hindsight/index.md", paths)
        self.assertNotIn("brain/Private.md", paths)
        self.assertNotIn("notes/api_key.md", paths)

    def test_recall_empty_for_unrelated_query(self) -> None:
        self.assertEqual(self.layer.recall("banana zebra xylophone"), [])

    def test_excerpt_is_bounded(self) -> None:
        hits = self.layer.recall("gotcha hindsight qmd")
        self.assertTrue(hits)
        self.assertLessEqual(len(hits[0]["excerpt"]), 220)

    def test_get_by_title_path_and_ambiguous(self) -> None:
        self.assertEqual(self.layer.get("Key Decisions")["path"], "brain/Key Decisions.md")
        self.assertEqual(self.layer.get("brain/Key Decisions.md")["path"], "brain/Key Decisions.md")
        self.assertIn("error", self.layer.get("does-not-exist"))
        self.assertIn("# Gotchas", self.layer.get("Gotchas")["body"])

    def test_multi_get(self) -> None:
        out = self.layer.multi_get(["Home", "Bridge"])
        self.assertEqual(out["notes"]["Home"]["path"], "Home.md")
        self.assertEqual(out["notes"]["Bridge"]["path"], "work/active/Bridge.md")

    def test_write_create_append_replace(self) -> None:
        res = self.layer.write_note("New Idea", "First line about widgets.", tags=["idea"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["path"], "notes/new-idea.md")
        text = (self.vault / "notes/new-idea.md").read_text(encoding="utf-8")
        self.assertIn("# New Idea", text)
        self.assertIn("tags: [idea]", text)
        # create again refuses
        again = self.layer.write_note("New Idea", "dup")
        self.assertIn("error", again)
        self.assertIn("already exists", again["error"])
        # append
        app = self.layer.write_note("New Idea", "Second line.", mode="append")
        self.assertTrue(app["ok"])
        body = (self.vault / "notes/new-idea.md").read_text(encoding="utf-8")
        self.assertIn("First line about widgets.", body)
        self.assertIn("Second line.", body)
        # replace keeps frontmatter
        rep = self.layer.write_note("New Idea", "Replaced body only.", mode="replace")
        self.assertTrue(rep["ok"])
        body = (self.vault / "notes/new-idea.md").read_text(encoding="utf-8")
        self.assertIn("Replaced body only.", body)
        self.assertNotIn("Second line.", body)
        self.assertIn("created:", body)

    def test_write_refuses_generated_and_unsafe_paths(self) -> None:
        gen = self.layer.write_note("Snapshot", "x", path="agent-memory/hindsight/index.md", mode="replace")
        self.assertIn("error", gen)
        esc = self.layer.write_note("x", "y", path="../../etc/passwd.md")
        self.assertIn("error", esc)
        dot = self.layer.write_note("x", "y", path=".obsidian/x.md")
        self.assertIn("error", dot)

    def test_written_note_becomes_recallable(self) -> None:
        self.layer.write_note("Quokka Migration", "The quokka migration happens in spring at the river.", folder="brain")
        hits = self.layer.recall("when does the quokka migration happen")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["path"], "brain/quokka-migration.md")

    def test_status_and_standup(self) -> None:
        st = self.layer.status()
        self.assertEqual(Path(st["vault_dir"]), self.vault)
        self.assertGreaterEqual(st["notes"], 4)
        self.assertGreaterEqual(st["generated_notes"], 1)
        standup = self.layer.standup()
        self.assertIn("Active Work", standup)
        self.assertIn("Bridge", standup)

    def test_search_tool_includes_generated_but_hides_secret(self) -> None:
        hits = self.layer.search("snapshot hindsight", limit=10)
        paths = {h["path"] for h in hits}
        self.assertIn("agent-memory/hindsight/index.md", paths)
        hits = self.layer.search("api_key secret", limit=10)
        self.assertNotIn("notes/api_key.md", {h["path"] for h in hits})

    def test_frontmatter_split(self) -> None:
        fm, body, had = vl.split_frontmatter("---\nhindsight: off\ntags: [a, b]\n---\n# Title\nBody\n")
        self.assertTrue(had)
        self.assertEqual(fm["hindsight"], "off")
        self.assertEqual(fm["tags"], ["a", "b"])
        self.assertTrue(body.startswith("# Title"))


class VaultLayerHardeningTest(unittest.TestCase):
    """Sweep fixes: recall quality gate, get truncation, write locks/limits/origin."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self._tmp.name)
        _write(self.vault, "notes/cooking.md", "# Cooking\n\nRecipes with flour and the oven for laksa.\n")
        _write(self.vault, "notes/payments.md", "# Payments\n\nDuitNow QR payments decision for myMOE.\n")
        _write(self.vault, "notes/deploy.md", "# Deploy\n\nGateway restart steps for the deploy pipeline.\n")
        os.environ["OBSIDIAN_HINDSIGHT_LOCK_FILE"] = str(self.vault / ".lock" / "write.lock")
        self.layer = vl.VaultLayer(self.vault)
        self.layer.recall_min_score = 1.5
        self.layer.recall_min_coverage = 0.25

    def tearDown(self) -> None:
        os.environ.pop("OBSIDIAN_HINDSIGHT_LOCK_FILE", None)
        self._tmp.cleanup()

    def test_recall_quality_gate_drops_weak_common_word_matches(self) -> None:
        hits = self.layer.recall("payments duitnow decision")
        self.assertTrue(hits)
        self.assertEqual(hits[0]["path"], "notes/payments.md")
        for h in hits:
            self.assertIn("coverage", h)
            self.assertIn("relevance", h)
        # one shared generic word in every note is not a topical match
        noisy = self.layer.recall("please update the thing for tomorrow and notes")
        self.assertEqual(noisy, [])

    def test_recall_ignores_out_of_vocabulary_query_words_for_coverage(self) -> None:
        # Words that appear nowhere in the vault used to carry the highest idf and dominate the
        # coverage denominator, so this on-topic but wordy query recalled nothing.
        _write(self.vault, "notes/provider.md",
               "# Obsidian Hindsight Memory Provider\n\nThe vault bridge syncs notes into Hindsight; memory combo.\n")
        hits = self.layer.recall(
            "Also verify if hindsights+obsidian+builtin hermes memory combo are being fully synergized and utilized"
        )
        self.assertTrue(hits)
        self.assertEqual(hits[0]["path"], "notes/provider.md")
        self.assertGreaterEqual(hits[0]["coverage"], 0.75)

    def test_recall_has_absolute_score_floor(self) -> None:
        strict = vl.VaultLayer(self.vault, recall_min_score=50.0, recall_min_coverage=0.0)
        self.assertEqual(strict.recall("payments duitnow decision"), [])

    def test_status_reports_notes_skipped_for_size(self) -> None:
        _write(self.vault, "notes/huge.md", "# Huge\n\n" + ("word " * 200) + "\n")
        self.assertEqual(self.layer.status()["skipped_large"]["count"], 0)
        tiny = vl.VaultLayer(self.vault, max_note_bytes=300)
        st = tiny.status()
        self.assertEqual(st["skipped_large"]["count"], 1)
        self.assertEqual(st["skipped_large"]["paths"], ["notes/huge.md"])

    def test_get_truncates_large_note(self) -> None:
        _write(self.vault, "notes/big.md", "# Big\n\n" + ("payload " * 2000) + "\n")
        layer = vl.VaultLayer(self.vault, get_max_chars=1000)
        res = layer.get("notes/big.md")
        self.assertTrue(res.get("truncated"))
        self.assertLessEqual(len(res["body"]), 1000 + 20)
        self.assertTrue(res["body"].endswith("[truncated]"))
        self.assertGreater(res["chars"], 1000)
        # explicit override
        res2 = layer.get("notes/big.md", max_chars=2000)
        self.assertTrue(res2.get("truncated"))

    def test_write_refuses_oversized_existing_note(self) -> None:
        big = _write(self.vault, "notes/huge.md", "# Huge\n\n" + ("x" * 5000) + "\n")
        before = big.read_text(encoding="utf-8")
        layer = vl.VaultLayer(self.vault, max_note_bytes=500)
        res = layer.write_note("Huge", "replacement", mode="replace", path="notes/huge.md")
        self.assertIn("error", res)
        self.assertEqual(big.read_text(encoding="utf-8"), before)
        res_create = layer.write_note("Huge", "replacement", mode="create", path="notes/huge.md")
        self.assertIn("error", res_create)
        self.assertEqual(big.read_text(encoding="utf-8"), before)

    def test_write_origin_and_user_note_warning(self) -> None:
        res = self.layer.write_note("Agent Note", "kept by agent", folder="notes")
        self.assertTrue(res["ok"])
        self.assertEqual(res["origin"], "agent")
        note_path = res["path"]
        text = (self.vault / note_path).read_text(encoding="utf-8")
        self.assertIn("origin: hermes-agent", text)
        res2 = self.layer.write_note("Payments", "more", mode="append", path="notes/payments.md")
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["origin"], "user")
        self.assertIn("warning", res2)
        self.assertNotIn("origin: hermes-agent", (self.vault / "notes/payments.md").read_text(encoding="utf-8").split("---")[1])
        res3 = self.layer.write_note("Agent Note", "addendum", mode="append", path=note_path)
        self.assertTrue(res3["ok"])
        self.assertEqual(res3["origin"], "agent")
        self.assertNotIn("warning", res3)

    def test_write_refuses_note_over_size_limit(self) -> None:
        res = self.layer.write_note("Tiny Limit", "x" * 600, folder="notes")
        self.assertTrue(res.get("ok"))
        small = vl.VaultLayer(self.vault, max_note_bytes=400)
        res2 = small.write_note("Too Big", "y" * 600, folder="notes")
        self.assertIn("error", res2)
        self.assertNotIn("notes/too-big.md", {n.path for n in self.layer.scan()})
        # append that would cross the limit is refused too, original kept
        before = (self.vault / res["path"]).read_text(encoding="utf-8")
        res3 = small.write_note("Tiny Limit", "z" * 500, mode="append", path=res["path"])
        self.assertIn("error", res3)
        self.assertEqual((self.vault / res["path"]).read_text(encoding="utf-8"), before)

    def test_non_latin_titles_get_distinct_slugs(self) -> None:
        r1 = self.layer.write_note("\u62c9\u5496\u65e5\u8bb0", "first", folder="notes")
        r2 = self.layer.write_note("\u65e5\u672c\u8a9e\u30e1\u30e2", "second", folder="notes")
        self.assertTrue(r1.get("ok") and r2.get("ok"))
        self.assertNotEqual(r1["path"], r2["path"])
        self.assertIn("note-", r1["path"])
        self.assertEqual(vl._slugify(""), "note")
        self.assertEqual(vl._slugify("Plain Title"), "plain-title")

    def test_append_by_title_resolves_existing_note_with_spaces(self) -> None:
        target = self.vault / "work" / "active" / "Obsidian Hindsight Memory Provider.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# Obsidian Hindsight Memory Provider\n\nfirst\n", encoding="utf-8")
        res = self.layer.write_note("Obsidian Hindsight Memory Provider", "second", mode="append")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res["path"], "work/active/Obsidian Hindsight Memory Provider.md")
        self.assertFalse(res["created"])
        self.assertIn("second", target.read_text(encoding="utf-8"))
        res2 = self.layer.write_note("Obsidian Hindsight Memory Provider.md", "third", mode="append")
        self.assertEqual(res2["path"], "work/active/Obsidian Hindsight Memory Provider.md")
        self.assertEqual(res2["title"], "Obsidian Hindsight Memory Provider")
        res3 = self.layer.write_note("obsidian_hindsight_memory_provider", "fourth", mode="append")
        self.assertEqual(res3["path"], "work/active/Obsidian Hindsight Memory Provider.md")
        dup = [n for n in self.layer.scan() if "hindsight memory provider" in n.path.lower()]
        self.assertEqual(len(dup), 1)
        res4 = self.layer.write_note("Obsidian Hindsight Memory Provider", "dup", mode="create")
        self.assertIn("already exists", res4.get("error", ""))
        self.assertIn("work/active/Obsidian Hindsight Memory Provider.md", res4["error"])

    def test_write_refuses_dot_path_segment(self) -> None:
        res = self.layer.write_note("Hidden", "x", path="notes/.hidden.md")
        self.assertIn("error", res)
        self.assertFalse((self.vault / "notes" / ".hidden.md").exists())

    def test_concurrent_appends_do_not_lose_notes(self) -> None:
        import threading
        _write(self.vault, "notes/thread.md", "---\ntitle: Thread\n---\n# Thread\n\nstart\n")
        errors = []

        def work(i: int) -> None:
            r = self.layer.write_note("Thread", f"line-{i}", mode="append", path="notes/thread.md")
            if not r.get("ok"):
                errors.append(r)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        body = (self.vault / "notes/thread.md").read_text(encoding="utf-8")
        for i in range(8):
            self.assertIn(f"line-{i}", body)


if __name__ == "__main__":
    unittest.main()
