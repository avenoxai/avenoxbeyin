"""A CRLF rewrite of a managed file must not block install, uninstall or rollback.

Nor does a file the user already deleted block the uninstall: what it would do to it is done."""
import base64
from functools import lru_cache
import hashlib
import importlib.util
import io
import itertools
import json
import json.encoder
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
REWRITTEN = b'kullanici bu dosyayi bastan yazdi\n'
CASES = {'edited': 'content differs', 'edited_crlf': 'content differs', 'deleted': 'deleted'}


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def copied(value):
    """A copy of parsed JSON, so that no gate run sees what another one changed in it."""
    if isinstance(value, dict):
        return {key: copied(item) for key, item in value.items()}
    return [copied(item) for item in value] if isinstance(value, list) else value


def remember_conversions(cleanup):
    """Cache conversions of identical inputs. Vault and state bytes still come from disk on each call, but for an install
    record: it takes megabytes, and comparing those again and again took longer than the gates themselves."""
    def once(convert):
        # Whole install records take megabytes each: only the last few of them are kept.
        small, large = lru_cache(maxsize=4096)(convert), lru_cache(maxsize=4)(convert)
        return lambda value, *args, **options: (small if len(value) < 10 ** 6 else large)(value, *args, **options)

    loads, read_bytes, read_text = json.loads, Path.read_bytes, Path.read_text
    parsed = once(loads)
    text = once(lambda data, *options: io.TextIOWrapper(io.BytesIO(data), *options).read())
    stock = str(ROOT / 'template') + os.sep  # nothing here writes to the checkout
    unchanging = lru_cache(maxsize=None)(lambda name, *stamp: read_bytes(Path(name)))

    def cached_loads(source, **options):
        return copied(parsed(source)) if isinstance(source, (str, bytes)) and not options else loads(source, **options)

    def cached_read_bytes(path):
        if str(path).startswith(stock):
            return unchanging(str(path))
        stat = path.stat()
        return unchanging(str(path), stat.st_ino, stat.st_mtime_ns) if stat.st_size >= 10 ** 6 else read_bytes(path)

    def cached_read_text(path, encoding=None, errors=None, newline=None):
        if encoding is None:
            return read_text(path)
        return text(path.read_bytes(), encoding, errors, newline)

    for owner, name, convert in (
            *((owner, name, once(getattr(owner, name)))
              for owner, name in ((base64, 'b64encode'), (base64, 'b64decode'), (json.encoder, 'encode_basestring'))),
            (json, 'loads', cached_loads), (Path, 'read_bytes', cached_read_bytes),
            (Path, 'read_text', cached_read_text)):
        patcher = patch.object(owner, name, convert)
        patcher.start()
        cleanup(patcher.stop)


class LineEndingGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        remember_conversions(cls.addClassCleanup)
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        # One installation for the class: setUp puts back every file that a test left changed.
        cls.vault = root / 'Örnek Beyin'
        cls.vault.mkdir()
        cls.state = root / 'state'
        cls.installer = module(ROOT / 'scripts/install_v3.py', 'beyin_line_ending_installer')
        cls.installer.install(cls.vault, cls.state)
        # Rollback must restore real bytes. A deleted file is then a conflict.
        cls.installer.install(cls.vault, cls.state)
        cls.managed = list(json.loads((cls.state / 'v3-install.json').read_bytes())['files'])
        cls.saved = cls.fingerprint()
        # Immutable bytes also cover journals removed by successful uninstall or rollback.
        cls.stock = {path: path.read_bytes() for path in cls.saved}

    def setUp(self):
        self.restore()
        self.updater = module(ROOT / 'template/.claude/scripts/beyin_v3_update.py', 'beyin_line_ending_updater')

    def restore(self):
        live = self.fingerprint()
        for path in live.keys() - self.saved.keys():
            path.unlink()
        for path, stamp in self.saved.items():
            if live.get(path) != stamp:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(self.stock[path])
                self.saved[path] = self.stamp(path.stat())

    @staticmethod
    def stamp(stat):
        return stat.st_size, stat.st_mtime_ns

    @classmethod
    def fingerprint(cls):
        # DirEntry reuses enumeration metadata, especially on Windows.
        stamps = {}
        directories = [root for root in (cls.vault, cls.state) if root.is_dir()]
        while directories:
            with os.scandir(directories.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(entry.path)
                    elif entry.is_file():
                        stamps[Path(entry.path)] = cls.stamp(entry.stat())
        return stamps

    def crlf(self, name):
        path = self.vault / name
        data = path.read_bytes()
        # The Windows launcher ships as CRLF, so there the rewrite goes the other way.
        flipped = data.replace(b'\r\n', b'\n') if b'\r\n' in data else data.replace(b'\n', b'\r\n')
        self.assertNotEqual(flipped, data, name + ' has no line endings to rewrite')
        path.write_bytes(flipped)

    def change(self, name, case):
        path = self.vault / name
        if case == 'deleted':
            path.unlink()
        else:
            path.write_bytes(REWRITTEN if case == 'edited' else REWRITTEN.replace(b'\n', b'\r\n'))

    def reinstall(self):
        return self.installer.install(self.vault, self.state, plan_only=True)

    def uninstall(self):
        return self.installer.install(self.vault, self.state, uninstall=True)

    def rollback(self):
        return self.updater.rollback(self.vault, self.state)

    def test_rollback_accepts_crlf_rewrites(self):
        for name in self.managed:
            self.crlf(name)
        self.assertEqual(self.rollback()['status'], 'rolled_back')

    def test_reinstall_names_every_changed_file(self):
        names = [name for name in self.managed if name not in self.installer.USER_REGION_FILES]
        self.assertGreater(len(names), 30)
        for case, reason in CASES.items():
            with self.subTest(case=case):
                for name in names:
                    self.change(name, case)
                before = self.fingerprint()
                with self.assertRaises(ValueError) as raised:
                    self.reinstall()
                self.assertEqual(self.fingerprint(), before)
                for name in names:
                    self.assertIn(f'Reinstall conflict: managed file changed {name} ({reason})', str(raised.exception))
                self.restore()

    def test_conflicts_preserve_every_file(self):
        # Only reinstall lists all conflicts. Uninstall and rollback stop at the first one.
        gates = ((self.reinstall, 'Reinstall conflict: managed file changed '),
                 (self.uninstall, 'Uninstall conflict: managed file changed; preserve and reconcile '),
                 (self.rollback, 'rollback conflict: changed managed file '))
        for name, case, (gate, prefix) in itertools.product(self.managed, CASES, gates):
            if (gate == self.reinstall and name not in self.installer.USER_REGION_FILES
                    and (name, case) != ('.claude/scripts/beyin_v3_hook.py', 'edited')):
                continue  # Keep one isolated script edit as well as the batch above.
            if case == 'deleted' and gate == self.uninstall:
                continue  # covered by test_uninstall_counts_deleted_files_as_done
            with self.subTest(file=name, case=case, gate=gate.__name__):
                self.change(name, case)
                path = self.vault / name
                if name == '.codex/config.toml' and gate == self.rollback:
                    # This install never changed the user's config.
                    content = path.read_bytes() if path.exists() else None
                    self.assertEqual(gate()['status'], 'rolled_back')
                    self.assertEqual(path.read_bytes() if path.exists() else None, content)
                    self.restore()
                    continue
                # Only the one file we just changed can differ from the restored tree.
                before = self.saved.copy()
                if case == 'deleted':
                    del before[path]
                else:
                    before[path] = self.stamp(path.stat())
                with self.assertRaises(ValueError) as raised:
                    gate()
                self.assertEqual(self.fingerprint(), before)
                if name == '.claude/scripts/beyin_v3_hook.py':
                    self.assertIn(f'{prefix}{name} ({CASES[case]})', str(raised.exception))
                path.write_bytes(self.stock[path])
                self.saved[path] = self.stamp(path.stat())

    def test_accepted_crlf_file_is_rewritten_to_the_hashed_stock_bytes(self):
        for name in self.managed:
            self.crlf(name)
        self.installer.install(self.vault, self.state)
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']
        for name in self.managed:
            with self.subTest(file=name):
                data = (self.vault / name).read_bytes()
                # Stock bytes, whichever ending the stock file ships with.
                self.assertEqual(data, self.stock[self.vault / name])
                self.assertEqual(hashlib.sha256(data).hexdigest(), manifest[name]['installed_hash'])
                self.assertEqual(base64.b64decode(manifest[name]['installed_content']), data)

    def test_uninstall_counts_deleted_files_as_done(self):
        for name in self.managed:
            (self.vault / name).unlink()
        done = self.uninstall()
        self.assertEqual((done['status'], done['restored'], done['already_gone']),
                         ('uninstalled', 0, sorted(self.managed)))
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_uninstall_after_crlf_restores_the_pre_install_state(self):
        for name in self.managed:
            self.crlf(name)
        self.assertEqual(self.uninstall()['status'], 'uninstalled')
        for name in self.managed:
            self.assertFalse((self.vault / name).exists(), name)


if __name__ == '__main__':
    unittest.main()
