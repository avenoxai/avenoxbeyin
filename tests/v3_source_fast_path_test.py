"""Freshness and path parity for the ordinary per-turn source check."""
import errno
import hashlib
import importlib
import json
import stat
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
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="v3-source-"))).resolve()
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

    def test_change_during_full_scan_alias_check_is_private(self):
        self.check_alias_replacement(fast=False)

    def test_change_at_combined_identity_and_signature_stat_is_private(self):
        self.check_alias_replacement(fast=True)

    def check_alias_replacement(self, fast):
        import json
        import beyin_v3_sync as sync
        note = self.vault / "one.md"
        before = b"---\nid: target\nvisibility: public \n---\nSample.\n"
        after = before.replace(b"public ", b"private")
        note.write_bytes(before)
        engine = sync.SyncEngine(self.vault, self.root / "other-state")
        self.addCleanup(engine.store.close)
        engine.receipt("open", "SYNTHETIC_SUMMARY", ["one.md"], "codex")
        now = sync.time.time_ns() + 5_000_000_000
        with patch.object(sync.time, "time_ns", return_value=now):
            engine.sync()
            engine.sync()
            st = note.stat()
            original = sync.source_stat if fast else engine._source_identity
            touched = []

            def change_during_identity(path, **kwargs):
                if Path(path) == note and not touched:
                    touched.append(True)
                    # Use a new file id: Windows ctime denotes creation time.
                    replacement = note.with_suffix(".tmp")
                    replacement.write_bytes(after)
                    os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
                    replacement.replace(note)
                return original(path, **kwargs)

            if fast:
                with patch.object(sync, "source_stat", change_during_identity):
                    engine.sync()
            else:
                with patch.object(engine, "_source_identity", change_during_identity):
                    engine.sync(full=True)
            self.assertTrue(touched)
        with engine.store._connect() as db:
            payload = db.execute("SELECT payload FROM records WHERE id='target'").fetchone()[0]
            self.assertEqual(json.loads(payload)["visibility"], "private")
        self.assertNotIn("SYNTHETIC_SUMMARY", (self.vault / "knowledge/v3/outcomes.md").read_text(encoding="utf-8"))

    def test_receipt_views_do_not_double_stat_the_unrelated_notes(self):
        self.check_receipt_stats(False)

    def test_changing_exclusions_with_receipt_views_does_not_double_stat_unrelated_notes(self):
        self.check_receipt_stats(True)

    def check_receipt_stats(self, change_exclusions):
        import beyin_v3_sync as sync
        cited = self.vault / 'cited.md'
        cited.write_bytes(b'Other note.\n')
        engine = sync.SyncEngine(self.vault, self.root / 'receipt-state')
        engine.receipt('done', 'Recorded.', ['cited.md'], 'codex')
        with patch.object(sync.time, 'time_ns', return_value=sync.time.time_ns() + 5_000_000_000):
            engine.sync()
            if change_exclusions:
                (engine.state / 'index.json').write_text('{"excluded_dirs":["archive"]}', encoding='utf-8')
            with patch.object(os, 'stat', wraps=os.stat) as stats:
                self.assertEqual(engine.sync()['indexed'], 2)
            self.assertEqual(sum(str(call.args[0]) == str(self.path) for call in stats.call_args_list), 1)

    def test_windows_signature_stat_retains_the_device_of_the_file(self):
        actual = os.stat(self.path)
        with patch.object(os, 'name', 'nt'), patch.object(runtime, '_windows_change_time',
                                                        return_value=lambda *args: actual.st_ctime_ns):
            snapshot = runtime.source_stat(self.path, follow_symlinks=False)
        self.assertEqual((snapshot.st_dev, snapshot.st_ino), (actual.st_dev, actual.st_ino))

    def test_homepage_probe_skips_regular_rows_but_respects_escaped_keys(self):
        import json
        import beyin_v3_homepages as homes
        import beyin_v3_sync as sync
        engine = sync.SyncEngine(self.vault, self.root / "homepage-state")
        self.addCleanup(engine.store.close)
        engine.sync()
        original = json.loads
        decoded = []

        def observed(data, *args, **kwargs):
            item = original(data, *args, **kwargs)
            if isinstance(item, dict) and 'source' in item:
                decoded.append(item['source'])
            return item

        with patch.object(homes.json, 'loads', observed):
            homes.reconcile(engine)
            self.assertEqual(decoded, [])
            with engine.store._connect() as db:
                for n, key in enumerate(('"workspace_homepage"', r'"w\u006frkspace_homepage"')):
                    raw = '{' + key + ':true,"source":"page-' + str(n) + '.md"}'
                    db.execute('INSERT INTO records VALUES (?,?)', (str(n), raw))
            with patch.object(homes, '_forget_gone_pages') as prune, \
                    patch.object(engine.store, '_superseded_ids', return_value=set()):
                report = homes.reconcile(engine)
                prune.assert_called_once()
                self.assertEqual(report["updated"], 0)
                self.assertEqual(len(report["warnings"]), 2)
                self.assertTrue(all("disappeared" in item["reason"] for item in report["warnings"]))
            self.assertEqual(sorted(decoded), ['page-0.md', 'page-1.md'])

    def test_sensitive_directory_alias_rejected_even_for_old_index_rows(self):
        from v3_transaction_root_test import link_directory
        alias, hidden = self.vault / 'alias', self.vault / 'gizli'
        hidden.mkdir()
        text = 'private canary zirkon'
        (hidden / 'hidden.md').write_bytes(text.encode())
        if not link_directory(hidden, alias, 'junction' if os.name == 'nt' else 'symlink'):
            self.skipTest('directory links unavailable')
        source = 'alias/hidden.md'
        record = dict(id='stale', source=source, source_sha256=hashlib.sha256(text.encode()).hexdigest(),
                      text=text, visibility='internal', trust='trusted', revision=1, facts={}, supersedes=[])
        with self.assertRaises(ValueError):
            self.store.ingest(record)
        with self.assertRaises(ValueError):
            self.store.submit_receipt('private-ref', 'synthetic', [source], 'claude')
        with self.store._connect() as db:
            db.execute('INSERT INTO records VALUES (?,?)', ('stale', json.dumps(record)))
        self.assertEqual(self.store._eligible('internal')[0], [])
        for result in (self.store.retrieve(text), self.store.source_snapshot(['hidden.md'])):
            self.assertEqual(result['records'], [])
            self.assertNotIn(text, json.dumps(result))
        self.assertTrue(runtime.sensitive_source('notes\\Private\\file.md'))
        self.assertFalse(runtime.sensitive_source('notes\\public.md'))
        self.store.ingest(dict(id='ok', source=self.source, text='alpha'))
        self.assertEqual(self.store.retrieve('alpha')['records'][0]['id'], 'ok')


class SafeReplaceTest(unittest.TestCase):
    def attempt(self, platform, winerror=None, failures=100, read_only=False):
        """(tries, waits, whether it failed) of one replace, the same in both modules that have the helper."""
        results = set()
        for name in ('beyin_v3_files', 'beyin_v3_update'):
            module = importlib.import_module(name)
            calls = []

            def refuse(source, destination):
                calls.append(destination)
                if len(calls) <= failures:
                    error = PermissionError(errno.EACCES, 'Permission denied', str(destination))
                    error.winerror = winerror
                    raise error

            with (patch.object(module.os, 'name', platform), patch.object(module.os, 'replace', refuse),
                  patch.object(module, '_read_only', return_value=read_only),
                  patch.object(module.time, 'sleep') as sleep):
                try:
                    module._patiently(module.os.replace, 'a', 'b')
                    failed = False
                except PermissionError:
                    failed = True
            results.add((len(calls), sleep.call_count, failed))
            waits = len(module.WAITS)
        self.assertEqual(len(results), 1, results)
        return results.pop(), waits

    def test_only_a_sharing_violation_is_retried(self):
        self.assertEqual(self.attempt('posix')[0], (1, 0, True))
        self.assertEqual(self.attempt('nt', winerror=32, failures=2)[0], (3, 2, False))
        self.assertEqual(self.attempt('nt')[0], (1, 0, True), 'no sharing violation')
        # A denied access can be a scanner or an open handle. For a read-only file no wait lifts the flag (#230).
        self.assertEqual(self.attempt('nt', winerror=5, read_only=True)[0], (1, 0, True))
        result, waits = self.attempt('nt', winerror=5)
        self.assertEqual(result, (waits + 1, waits, True))

    def test_read_only_is_the_file_attribute(self):
        import beyin_v3_files
        import beyin_v3_update
        with tempfile.TemporaryDirectory(prefix='beyin-safe-replace-') as directory:
            source, target = Path(directory) / 'new.md', Path(directory) / 'locked.md'
            source.write_bytes(b'new')
            target.write_bytes(b'locked')
            for module in (beyin_v3_files, beyin_v3_update):
                with self.subTest(module=module.__name__):
                    self.assertFalse(module._read_only(target))
                    self.assertFalse(module._read_only(Path(directory) / 'missing.md'))
                    target.chmod(stat.S_IREAD)
                    try:
                        self.assertEqual(module._read_only(target), os.name == 'nt')
                        if os.name == 'nt':
                            with patch.object(module.time, 'sleep') as sleep, self.assertRaises(PermissionError):
                                module._patiently(os.replace, source, target)
                            sleep.assert_not_called()
                            self.assertEqual(target.read_bytes(), b'locked')
                    finally:
                        target.chmod(stat.S_IREAD | stat.S_IWRITE)


if __name__ == '__main__':
    unittest.main()
