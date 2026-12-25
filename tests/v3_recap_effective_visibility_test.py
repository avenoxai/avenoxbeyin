"""Tests for effective_visibility and index.json fail-closed guards in beyin_v3_recap."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_recap as recap
import beyin_v3_learning as learning
from beyin_v3_companion import DEFAULT_DIRECTORY


def _make_vault(base: Path) -> tuple[Path, Path]:
    vault = base / "vault"
    state = base / "state"
    (vault / DEFAULT_DIRECTORY).mkdir(parents=True)
    (vault / "notes").mkdir(parents=True)
    state.mkdir(parents=True)
    return vault, state


class RecapEffectiveVisibilityTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-recap-vis-")
        self.root = Path(self._tmp.name)
        self.vault, self.state = _make_vault(self.root)
        self._env_backup = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "APPDATA")}
        os.environ["HOME"] = str(self.root)
        os.environ["USERPROFILE"] = str(self.root)
        os.environ["APPDATA"] = str(self.root / "appdata")

    def tearDown(self) -> None:
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _write_threads(self, frontmatter: str) -> None:
        text = (
            f"---\n{frontmatter}\n---\n"
            "# Threads\n\n"
            "## Active\n"
            "### Secret Topic\n"
            "Next: Do not leak this secret next step\n"
        )
        (self.vault / DEFAULT_DIRECTORY / "Threads.md").write_text(text, encoding="utf-8")

    def test_thread_nexts_withholds_private_alias_true(self) -> None:
        self._write_threads("private: true")
        items, unavailable = recap._collect_thread_nexts(self.vault, self.state)
        self.assertFalse(unavailable)
        self.assertEqual(items, [])

    def test_thread_nexts_withholds_visibility_public_with_private_true(self) -> None:
        self._write_threads("visibility: public\nprivate: true")
        items, unavailable = recap._collect_thread_nexts(self.vault, self.state)
        self.assertFalse(unavailable)
        self.assertEqual(items, [])

    def test_thread_nexts_withholds_tags_private(self) -> None:
        self._write_threads("tags:\n  - private")
        items, unavailable = recap._collect_thread_nexts(self.vault, self.state)
        self.assertFalse(unavailable)
        self.assertEqual(items, [])

    def test_thread_nexts_withholds_case_variant_visibility(self) -> None:
        self._write_threads("Visibility: private")
        items, unavailable = recap._collect_thread_nexts(self.vault, self.state)
        self.assertFalse(unavailable)
        self.assertEqual(items, [])

    def test_thread_nexts_withholds_visibility_secret(self) -> None:
        self._write_threads("visibility: secret")
        items, unavailable = recap._collect_thread_nexts(self.vault, self.state)
        self.assertFalse(unavailable)
        self.assertEqual(items, [])

    def test_thread_nexts_allows_public_thread(self) -> None:
        self._write_threads("visibility: public")
        items, unavailable = recap._collect_thread_nexts(self.vault, self.state)
        self.assertFalse(unavailable)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["topic"], "Secret Topic")

    def test_thread_nexts_fails_closed_on_corrupt_index_json(self) -> None:
        self._write_threads("visibility: public")
        (self.state / "index.json").write_text("{not valid json", encoding="utf-8")
        items, unavailable = recap._collect_thread_nexts(self.vault, self.state)
        self.assertTrue(unavailable)
        self.assertEqual(items, [])

    def test_source_filter_blocks_private_alias_tags_and_case_variant(self) -> None:
        cases = {
            "notes/alias.md": "---\nprivate: true\n---\nsecret\n",
            "notes/both.md": "---\nvisibility: public\nprivate: true\n---\nsecret\n",
            "notes/tagged.md": "---\ntags:\n  - private\n---\nsecret\n",
            "notes/casevar.md": "---\nVisibility: private\n---\nsecret\n",
            "notes/secret.md": "---\nvisibility: secret\n---\nsecret\n",
            "notes/public.md": "---\nvisibility: public\n---\nok\n",
            "notes/plain.md": "# No frontmatter\nok\n",
        }
        for rel, content in cases.items():
            (self.vault / rel).write_text(content, encoding="utf-8")

        allowed = recap.source_filter(self.vault, self.state)
        for rel in ("notes/alias.md", "notes/both.md", "notes/tagged.md", "notes/casevar.md", "notes/secret.md"):
            with self.subTest(rel=rel):
                self.assertFalse(allowed(rel))
        self.assertTrue(allowed("notes/public.md"))
        self.assertTrue(allowed("notes/plain.md"))

    def test_learning_hidden_sources_blocks_unsynced_private_alias_note(self) -> None:
        rel = "notes/unsynced_private.md"
        (self.vault / rel).write_text("---\nvisibility: public\nprivate: true\n---\nsecret\n", encoding="utf-8")
        hidden = learning._hidden_sources(self.state, [rel], vault=self.vault)
        self.assertIn(learning._source_key(rel), hidden)


if __name__ == "__main__":
    unittest.main()
