"""Freshness and path parity for the ordinary per-turn source check."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "template/.claude/scripts"
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime


class SourcePathTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="v3-source-")
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.vault = self.root / "Kasa"
        self.path = self.vault / "İşler" / "alt" / "plan 1.md"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"alpha")
        self.source = self.path.relative_to(self.vault).as_posix()
        self.store = runtime.MemoryStore(self.root / "state", self.vault)
        self.addCleanup(self.store.close)

    def test_equivalent_path_spellings_and_boundaries(self):
        for name in (self.source, "./" + self.source, self.source.replace("/", "//"),
                     self.source.replace("/", "/./"), self.source + "/"):
            with self.subTest(name=name):
                self.assertEqual(self.store._source(name), self.source)
        for bad in (None, "", self.path.parent.relative_to(self.vault).as_posix(),
                    str(self.path), "missing", "unrelated/../" + self.source, self.source + "\0"):
            with self.subTest(invalid=bad), self.assertRaises(ValueError):
                self.store._source(bad)
        (self.vault / ".git").mkdir()
        self.assertEqual(self.store._source(self.source), self.source)
        for where in (self.path.parent, self.path.parent.parent):
            marker = where / ".git"
            marker.write_text("gitdir: .", encoding="utf-8")
            with self.assertRaises(ValueError):
                self.store._source(self.source)
            marker.unlink()
            self.assertEqual(self.store._source(self.source), self.source)

    def test_same_size_mtime_and_new_parent_are_rechecked(self):
        record = dict(id="a", source=self.source, text="alpha", visibility="internal",
                      source_sha256=hashlib.sha256(b"alpha").hexdigest())
        def check():
            return self.store._eligible(records=[record])
        self.assertEqual(check(), ([record], 0))
        st = self.path.stat()
        self.path.write_bytes(b"bravo")
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(check(), ([], 1))
        self.path.write_bytes(b"alpha")
        self.assertEqual(check(), ([record], 0))
        outside = self.root / "elsewhere"
        outside.mkdir()
        (outside / self.path.name).write_bytes(b"alpha")
        saved = self.path.parent.with_name("other")
        self.path.parent.rename(saved)
        try:
            self.path.parent.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"directory symlinks unavailable: {exc.errno}")
            raise
        self.assertEqual(check(), ([], 1))
        self.path.parent.unlink()
        self.path.parent.symlink_to(saved, target_is_directory=True)
        self.assertEqual(check(), ([record], 0))
        (saved / ".git").mkdir()
        self.assertEqual(check(), ([], 1))

    def test_resolved_hint_cannot_authorize_a_redirect_above_the_vault(self):
        from beyin_v3_sync import SyncEngine
        parent = self.root / "active"
        vault = parent / "vault"
        vault.mkdir(parents=True)
        file = vault / "a.md"
        file.write_text("public", encoding="utf-8")
        engine = SyncEngine(vault, self.root / "other-state")
        self.addCleanup(engine.store.close)
        _, resolved = engine._scan_path("a.md")
        self.assertEqual(engine.store._source("a.md", _resolved=resolved), "a.md")
        # Renaming preserves the inode. A cached inode check alone cannot
        # prove that the configured path still resolves inside the vault.
        moved = self.root / "moved"
        parent.rename(moved)
        try:
            parent.symlink_to(moved, target_is_directory=True)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"directory symlinks unavailable: {exc.errno}")
            raise
        with self.subTest(phase="scan"), self.assertRaises(ValueError):
            engine._scan_path("a.md")
        with self.subTest(phase="verify"), self.assertRaises(ValueError):
            engine.store._source("a.md", _resolved=resolved)

    @unittest.skipUnless(os.name == "posix", "ordinary POSIX path optimization")
    def test_each_ordinary_read_resolves_without_rebuilding_path_objects(self):
        original = os.path.realpath
        with patch.object(os.path, 'realpath', wraps=original) as resolve, \
                patch.object(runtime, 'Path', wraps=Path) as paths:
            for _ in range(3):
                self.assertEqual(self.store._source(self.source), self.source)
            self.assertEqual(resolve.call_count, 3)
            self.assertEqual(paths.call_count, 0)
