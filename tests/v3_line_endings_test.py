"""A CRLF rewrite of a managed file must not block install, uninstall or rollback.

Nor does a file the user already deleted block the uninstall: what it would do to it is done."""
import base64
from functools import lru_cache
import hashlib
import importlib.util
import io
import json
import json.encoder
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
REWRITTEN = b'kullanici bu dosyayi bastan yazdi\n'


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
    """Convert nothing twice in this process until `cleanup`, an addCleanup function, runs.

    Installer runs convert the same few contents again and again: the managed files, and the install records
    of several megabytes that hold them all. Files of the vault and the state are still read from disk every
    time; only a conversion of bytes or text that was converted before is not repeated."""
    def once(convert):
        # Whole install records take megabytes each: only the last few of them are kept.
        small, large = lru_cache(maxsize=4096)(convert), lru_cache(maxsize=4)(convert)
        return lambda value, *args, **options: (small if len(value) < 10 ** 6 else large)(value, *args, **options)

    loads, read_bytes, read_text = json.loads, Path.read_bytes, Path.read_text
    parsed = once(loads)
    text = once(lambda data, *options: io.TextIOWrapper(io.BytesIO(data), *options).read())
    stock = str(ROOT / 'template') + os.sep  # nothing here writes to the checkout
    unchanging = lru_cache(maxsize=None)(lambda name: read_bytes(Path(name)))

    def cached_loads(source, **options):
        return copied(parsed(source)) if isinstance(source, (str, bytes)) and not options else loads(source, **options)

    def cached_read_bytes(path):
        return unchanging(str(path)) if str(path).startswith(stock) else read_bytes(path)

    def cached_read_text(path, encoding=None, errors=None, newline=None):
        if encoding is None:
            return read_text(path)
        return text(path.read_bytes(), encoding, errors, newline)

    for owner, name, convert in (
            *((owner, name, once(getattr(owner, name)))
              for owner, name in ((base64, 'b64encode'), (base64, 'b64decode'), (json.encoder, 'encode_basestring'))),
            (json, 'loads', cached_loads), (Path, 'read_bytes', cached_read_bytes), (Path, 'read_text', cached_read_text)):
        patcher = patch.object(owner, name, convert)
        patcher.start()
        cleanup(patcher.stop)


class LineEndingGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        remember_conversions(cls.addClassCleanup)
        tmp = tempfile.TemporaryDirectory(prefix='beyin-line-endings-')
        cls.addClassCleanup(tmp.cleanup)
        # One installation for the class: setUp puts back every file that a test left changed.
        cls.vault = Path(tmp.name) / 'Örnek Beyin'
        cls.vault.mkdir()
        cls.state = Path(tmp.name) / 'state'
        installer = module(ROOT / 'scripts/install_v3.py', 'beyin_line_ending_installer')
        installer.install(cls.vault, cls.state)
        # A second install makes the rollback journal restore real bytes instead of absence,
        # so deleting a managed file is a rollback conflict rather than the intended end state.
        installer.install(cls.vault, cls.state)
        cls.managed = list(json.loads((cls.state / 'v3-install.json').read_text(encoding='utf-8'))['files'])
        cls.saved = cls.fingerprint()
        # Immutable bytes also cover journals removed by successful uninstall or rollback.
        cls.stock = {path: path.read_bytes() for path in cls.saved}

    def setUp(self):
        self.restore()
        self.installer = module(ROOT / 'scripts/install_v3.py', 'beyin_line_ending_installer')
        self.updater = module(ROOT / 'template/.claude/scripts/beyin_v3_update.py', 'beyin_line_ending_updater')

    def restore(self, live=None):
        if live is None:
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

    def mutate(self, name, case):
        path = self.vault / name
        if case == 'crlf':
            self.crlf(name)
        elif case == 'edited':
            path.write_bytes(REWRITTEN)
        elif case == 'edited_crlf':
            path.write_bytes(REWRITTEN.replace(b'\n', b'\r\n'))
        else:
            path.unlink()

    def reinstall(self):
        return self.installer.install(self.vault, self.state, plan_only=True)

    def uninstall(self):
        return self.installer.install(self.vault, self.state, uninstall=True)

    def rollback(self):
        return self.updater.rollback(self.vault, self.state)

    def test_managed_set_is_not_empty(self):
        self.assertGreater(len(self.managed), 30)

    def test_crlf_rewrite_keeps_every_gate_open(self):
        # A gate that is open with every file rewritten is open for each of them. One that is not is
        # tried again file by file, to name the files.
        for gate, run in (('install', self.reinstall), ('uninstall', self.uninstall), ('rollback', self.rollback)):
            for name in self.managed:
                self.crlf(name)
            try:
                run()
                continue
            except ValueError:
                pass
            finally:
                self.restore()
            open_for = 0
            for name in self.managed:
                with self.subTest(file=name, gate=gate):
                    self.crlf(name)
                    try:
                        run()
                        open_for += 1
                    finally:
                        self.restore()
            self.assertLess(open_for, len(self.managed), gate + ' refuses the files only when all are rewritten')

    def test_real_change_still_conflicts_on_every_gate(self):
        for name in self.managed:
            for case in ('edited', 'edited_crlf', 'deleted'):
                for gate, run in (('install', self.reinstall), ('uninstall', self.uninstall), ('rollback', self.rollback)):
                    if (case, gate) == ('deleted', 'uninstall'):
                        continue  # test_uninstall_counts_deleted_files_as_done
                    with self.subTest(file=name, case=case, gate=gate):
                        self.mutate(name, case)
                        # Every previous gate was restored. Only mutate()'s target differs.
                        path = self.vault / name
                        before = self.saved.copy()
                        if case == 'deleted':
                            del before[path]
                        else:
                            before[path] = self.stamp(path.stat())
                        live = None
                        try:
                            if (name, gate) == ('.codex/config.toml', 'rollback'):
                                # The update did not change it, so the user's change is no conflict and stays.
                                content = path.read_bytes() if path.exists() else None
                                self.assertEqual(run()['status'], 'rolled_back')
                                self.assertEqual(path.read_bytes() if path.exists() else None, content)
                                continue
                            with self.assertRaises(ValueError):
                                run()
                            # A conflict must stop the gate before it writes anything.
                            live = self.fingerprint()
                            self.assertEqual(live, before)
                        finally:
                            self.restore(live)

    def test_conflict_message_names_the_case(self):
        target = '.claude/scripts/beyin_v3_hook.py'
        for case, expected in (('edited', 'content differs'), ('deleted', 'deleted')):
            for gate, run, prefix in (('install', self.reinstall, 'Reinstall conflict: managed file changed '),
                                      ('uninstall', self.uninstall, 'Uninstall conflict: managed file changed; preserve and reconcile '),
                                      ('rollback', self.rollback, 'rollback conflict: changed managed file ')):
                if (case, gate) == ('deleted', 'uninstall'):
                    continue
                with self.subTest(case=case, gate=gate):
                    self.restore()
                    self.mutate(target, case)
                    with self.assertRaises(ValueError) as raised:
                        run()
                    self.assertIn(prefix + target, str(raised.exception))
                    self.assertIn(expected, str(raised.exception))

    def test_accepted_crlf_file_is_rewritten_to_the_hashed_stock_bytes(self):
        stock = {name: (self.vault / name).read_bytes() for name in self.managed}
        for name in self.managed:
            self.crlf(name)
        self.installer.install(self.vault, self.state)
        manifest = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files']
        for name in self.managed:
            with self.subTest(file=name):
                data = (self.vault / name).read_bytes()
                # Stock bytes, whichever ending the stock file ships with.
                self.assertEqual(data, stock[name])
                self.assertEqual(hashlib.sha256(data).hexdigest(), manifest[name]['installed_hash'])
                self.assertEqual(base64.b64decode(manifest[name]['installed_content']), data)

    def test_uninstall_counts_deleted_files_as_done(self):
        for name in self.managed:
            (self.vault / name).unlink()
        done = self.uninstall()
        self.assertEqual((done['status'], done['restored'], done['already_gone']), ('uninstalled', 0, sorted(self.managed)))
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_uninstall_after_crlf_restores_the_pre_install_state(self):
        for name in self.managed:
            self.crlf(name)
        self.assertEqual(self.uninstall()['status'], 'uninstalled')
        for name in self.managed:
            self.assertFalse((self.vault / name).exists(), name)


if __name__ == '__main__':
    unittest.main()
