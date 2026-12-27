"""Yakala as one file without its vault: the command line, the state folder it finds, and file cards.

No window and no listener is opened (#501). It also keeps the suite's card locks out of the user's real state root.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, isolate_user_state, snapshot

ROOT = Path(__file__).resolve().parents[1]
TESTS, SCRIPTS = ROOT / 'tests', ROOT / 'template/.claude/scripts'
SOURCE = SCRIPTS / 'beyin_v3_yakala.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)


class StandaloneCase(unittest.TestCase):
    def setUp(self):
        temporary = ScratchDirectory(prefix='yakala-standalone-cli-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state, self.home = self.root / 'vault', self.root / 'state', self.root / 'home'
        self.cwd = self.root / 'neutral'
        for folder in (self.vault, self.state / 'yakala', self.cwd, self.home):
            folder.mkdir(parents=True)
        self.runner = self.state / 'yakala/beyin_v3_yakala.py'
        self.runner.write_bytes(SOURCE.read_bytes())
        self.pin(str(self.state))
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), XDG_STATE_HOME=str(self.root / 'xdg'),
                                 LOCALAPPDATA=str(self.home / 'local'), APPDATA=str(self.home / 'roaming'),
                                 PATH='', BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        self.env.pop('PYTHONPATH', None)
        self.env.pop('PYTHONHOME', None)

    def pin(self, raw):
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': raw}), encoding='utf-8')

    def run_cli(self, *args, script=None):
        """A process of its own: -I -S excludes cwd, script directory, PYTHONPATH and installed site packages."""
        result = subprocess.run([sys.executable, '-I', '-S', str(script or self.runner), *args], cwd=self.cwd,
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def command(self, *args):
        """The same command in this process."""
        result = run_here(self.runner, ['--vault', self.vault, '--json', *args], self.cwd, self.env)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        return json.loads(result.stdout)


class StandaloneCliTest(StandaloneCase):
    def test_copied_cli_offline_text_capture_list_process_finish(self):
        (self.vault / 'unrelated.md').write_bytes(b'# Unrelated\r\nKeep these bytes.\r\n')
        original = snapshot(self.vault)

        def command(*args):
            return json.loads(self.run_cli('--vault', str(self.vault), '--json', *args))
        text = 'Sentetik kaynak: bağımsız kopya çevrimdışı çalışır.'
        captured = command('ekle', '--metin', text, '--baslik', 'Tek dosya')
        self.assertEqual(captured['status'], 'yakalandi')
        ident = captured['id']
        card = self.vault / captured['path']
        listing = command('liste')
        self.assertEqual([(r['id'], r['durum']) for r in listing['kartlar']], [(ident, 'bekliyor')])
        self.assertEqual(listing['bekleyen'], 1)
        processed = command('isle', ident, '--ses-yok')
        self.assertEqual(processed['islenen'], 1)
        row = processed['kartlar'][0]
        self.assertEqual((row['id'], row['durum']), (ident, 'cikarildi'))
        raw = (self.vault / row['ham']).read_text(encoding='utf-8')
        self.assertIn(text, raw)
        self.assertIn('visibility: private', raw)
        finished = command('bitti', ident, '--ozet', 'Sentetik inceleme tamamlandı.')
        self.assertEqual((finished['status'], finished['id']), ('islendi', ident))
        self.assertEqual(self.command('liste', '--durum', 'islendi')['kartlar'][0]['id'], ident)
        self.assertEqual(self.command('liste')['bekleyen'], 0)
        self.assertIn('Sentetik inceleme tamamlandı.', card.read_text(encoding='utf-8'))
        self.assertIn('visibility: "private"', card.read_text(encoding='utf-8'))
        self.assertLessEqual(original.items(), snapshot(self.vault).items())
        self.assertEqual(list(self.runner.parent.glob('*.py')), [self.runner])
        self.assertEqual(self.runner.read_bytes(), SOURCE.read_bytes())

    def test_copied_cli_keeps_the_pinned_inbox_with_a_bom_runtime_file(self):
        self.command('ekle', '--metin', 'Synthetic fallback inbox card')
        custom = self.vault / 'custom-cards'
        custom.mkdir()
        (self.state / 'yakala.json').write_text(json.dumps({'klasor': custom.name}), encoding='utf-8')
        selected = self.command('ekle', '--metin', 'Synthetic pinned inbox card')
        plain = self.command('liste')
        self.assertEqual([card['id'] for card in plain['kartlar']], [selected['id']])

        pin = self.vault / '.beyin-runtime.json'
        bom_pin = b'\xef\xbb\xbf' + pin.read_bytes()
        pin.write_bytes(bom_pin)
        self.assertEqual(self.command('liste'), plain)
        self.assertEqual(pin.read_bytes(), bom_pin)

    def test_copied_cli_help_and_empty_listing_do_not_require_available_vault(self):
        missing = self.root / 'not-mounted'
        before = snapshot(self.root)
        self.assertIn('ekle', self.run_cli('--help'))
        result = run_here(self.runner, ['ekle', '--help'], self.cwd, self.env)
        self.assertIn(b'--metin', result.stdout)
        result = json.loads(self.run_cli('--vault', str(missing), '--json', 'liste'))
        self.assertEqual(result, {'status': 'tamam', 'kartlar': [], 'bekleyen': 0})
        self.assertFalse(missing.exists())
        self.assertEqual(snapshot(self.root), before)


def write_pdf(path, text=False):
    """Write a valid one page raster PDF or one with a real text layer."""
    if text:
        content = b'BT /F1 12 Tf 10 50 Td (Searchable PDF words) Tj ET'
        resources = b'<< /Font << /F1 4 0 R >> >>'
        embedded = b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'
    else:
        pixels = zlib.compress(b'\0\0\0' * 4)
        content = b'q 100 0 0 100 0 0 cm /Im0 Do Q'
        resources = b'<< /XObject << /Im0 4 0 R >> >>'
        embedded = (b'<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB '
                    b'/BitsPerComponent 8 /Filter /FlateDecode /Length ' + str(len(pixels)).encode() +
                    b' >>\nstream\n' + pixels + b'\nendstream')
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Resources ' + resources + b' /Contents 5 0 R >>',
        embedded,
        b'<< /Length ' + str(len(content)).encode() + b' >>\nstream\n' + content + b'\nendstream',
    ]
    data = bytearray(b'%PDF-1.4\n')
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f'{index} 0 obj\n'.encode() + obj + b'\nendobj\n')
    xref = len(data)
    data.extend(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode())
    for offset in offsets[1:]:
        data.extend(f'{offset:010d} 00000 n \n'.encode())
    data.extend(f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    path.write_bytes(data)


class FileCardCase(StandaloneCase):
    def add(self, *files):
        """Capture these files; the card's id and path."""
        added = self.command('ekle', *map(str, files))
        return added['id'], self.vault / added['path']

    def isle(self, card_id, *options):
        """The result row, the card's text and the text of its raw file (None without one)."""
        row = self.command('isle', card_id, '--ses-yok', *options)['kartlar'][0]
        raw = (self.vault / row['ham']).read_text(encoding='utf-8') if 'ham' in row else None
        return row, (self.vault / row['kart']).read_text(encoding='utf-8'), raw

    def copy_of(self, name):
        return next(self.vault.rglob(name))


class TextFileCardTest(FileCardCase):
    def test_file_card_keeps_valid_utf8_and_warns_about_invalid_attachment(self):
        bad = self.root / 'bozuk.txt'
        plain = self.root / 'duz.txt'
        bom = self.root / 'bom.txt'
        bad.write_bytes(b'GIZLI-BOZUK-\xff-ICERIK')
        plain.write_bytes('Düz geçerli içerik'.encode('utf-8'))
        bom.write_bytes(b'\xef\xbb\xbf' + 'BOM geçerli içerik'.encode('utf-8'))

        card_id, _ = self.add(bad, plain, bom)
        row, card, raw = self.isle(card_id)
        self.assertEqual(row['durum'], 'cikarildi')
        self.assertIn('bozuk.txt: okunamadı (UTF-8)', row['not'])
        self.assertIn('bozuk.txt: okunamadı (UTF-8)', card)
        self.assertIn('Düz geçerli içerik', raw)
        self.assertIn('BOM geçerli içerik', raw)
        self.assertNotIn('\ufeff', raw)
        self.assertNotIn('GIZLI-BOZUK', raw)
        self.assertNotIn('\ufffd', raw)
        self.copy_of('bozuk.txt').write_text('Düzeltilmiş içerik', encoding='utf-8')
        retried, card, raw = self.isle(card_id, '--tekrar')
        self.assertNotIn('not', retried)
        self.assertNotIn('uyari:', card)
        self.assertIn('Düzeltilmiş içerik', raw)

    def test_file_card_with_only_invalid_utf8_warns_without_stale_raw_reference(self):
        source = self.root / 'tek.txt'
        source.write_text('İlk geçerli içerik', encoding='utf-8')
        card_id, _ = self.add(source)
        first, _, _ = self.isle(card_id)
        self.assertIn('ham', first)
        self.copy_of('tek.txt').write_bytes(b'BOZUK-\xff-ICERIK')
        row, card, _ = self.isle(card_id, '--tekrar')
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'ajan-okusun'))
        self.assertIn('tek.txt: okunamadı (UTF-8)', row['not'])
        self.assertIn('tek.txt: okunamadı (UTF-8)', card)
        self.assertNotIn('ham:', card)
        self.assertNotIn('BOZUK', (self.vault / first['ham']).read_text(encoding='utf-8'))
        self.copy_of('tek.txt').write_text('Tekrar geçerli içerik', encoding='utf-8')
        retried, card, raw = self.isle(card_id, '--tekrar')
        self.assertNotIn('not', retried)
        self.assertNotIn('uyari:', card)
        self.assertIn('Tekrar geçerli içerik', raw)


@unittest.skipUnless(shutil.which('pdftotext'), 'pdftotext required for a real PDF extraction check')
class PdfFileCardTest(FileCardCase):
    @classmethod
    def setUpClass(cls):
        # Git for Windows bundles Xpdf; it crashes (0xC0000374) on most calls once USERPROFILE
        # points at the isolated profile below. CI puts Poppler first (scripts/setup_v3_poppler.ps1).
        if os.name == 'nt':
            version = subprocess.run([shutil.which('pdftotext'), '-v'], capture_output=True, text=True,
                                     encoding='utf-8', errors='replace', timeout=30)
            banner = version.stdout + version.stderr
            if 'Glyph & Cog' in banner and 'Poppler' not in banner:
                raise unittest.SkipTest('Xpdf pdftotext crashes under an isolated USERPROFILE on Windows; '
                                        'put Poppler first on PATH')

    def setUp(self):
        super().setUp()
        self.env['PATH'] = os.environ['PATH']

    def test_mixed_text_and_image_pdf_reports_pdf_in_result_and_card(self):
        source, pdf = self.root / 'ders.txt', self.root / 'taranmış not.pdf'
        full_text = 'Birinci satır.\nİkinci satır: tam metin korunur.\n'
        source.write_text(full_text, encoding='utf-8')
        write_pdf(pdf)
        card_id, _ = self.add(source, pdf)
        entry, card, raw = self.isle(card_id)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'))
        self.assertIn(pdf.name, entry['not'])
        self.assertIn('uyari:', card.split('---', 2)[1])
        self.assertIn(pdf.name, card.split('---', 2)[1])
        self.assertIn(full_text, raw)
        self.assertNotIn('## ' + pdf.name, raw)
        # A later retry can extract a repaired text layer and clears the old warning.
        write_pdf(self.copy_of(pdf.name), text=True)
        again, card, raw = self.isle(card_id, '--tekrar')
        self.assertNotIn('not', again)
        self.assertNotIn('uyari:', card)
        self.assertIn('Searchable PDF words', raw)

    def test_searchable_pdf_and_other_file_types_have_no_warning(self):
        pdf, binary = self.root / 'searchable.pdf', self.root / 'archive.bin'
        write_pdf(pdf, text=True)
        binary.write_bytes(b'\0\1\2')
        entry, card, raw = self.isle(self.add(pdf, binary)[0])
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'))
        self.assertNotIn('not', entry)
        self.assertNotIn('uyari:', card)
        self.assertIn('Searchable PDF words', raw)

    def test_pdf_only_warning_and_retry_do_not_keep_old_raw_reference(self):
        pdf = self.root / 'sayfa.pdf'
        write_pdf(pdf)
        card_id, _ = self.add(pdf)
        for options in ((), ('--tekrar',)):
            failed, card, _ = self.isle(card_id, *options)
            self.assertEqual((failed['durum'], failed['yontem']), ('cikarildi', 'ajan-okusun'))
            self.assertIn(pdf.name, failed['not'])
            self.assertIn('uyari:', card)
            self.assertNotIn('ham:', card)
            write_pdf(self.copy_of(pdf.name), text=True)
            success, card, _ = self.isle(card_id, '--tekrar')
            self.assertNotIn('not', success)
            self.assertIn('ham:', card)
            write_pdf(self.copy_of(pdf.name))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
        spec.loader.exec_module(module)
    return module


CLI = _load('beyin_v3_cli_state_pin_under_test', ROOT / 'scripts/beyin_v3.py')
YAKALA = _load('beyin_v3_yakala_state_pin_under_test', SOURCE)  # without isolate_user_state
NOTICE = _load('beyin_v3_yakala_notice_state_pin_under_test', SCRIPTS / 'beyin_v3_yakala_notice.py')
KEY = '0123456789abcdef'


def foreign_default_pin():
    """Another account's conventional default state on this machine's OS layout."""
    if sys.platform == 'win32':
        return 'C:\\Users\\baska-hesap\\AppData\\Local\\beyin-v3\\' + KEY
    if sys.platform == 'darwin':
        return '/Users/baska-hesap/Library/Application Support/beyin-v3/' + KEY
    return '/home/baska-hesap/.local/state/beyin-v3/' + KEY


def entry_state(vault, raw):
    """The state `beyin.py yakala` hands to yakala.main (scripts/beyin_entry.py)."""
    if isinstance(raw, str) and raw and Path(raw).expanduser().is_absolute():
        return CLI.resolve_state(vault, Path(raw))
    return CLI.default_state(vault)


class YakalaStatePinTest(StandaloneCase):
    """The popup, the listener and the hook notice find the same state folder as `beyin.py`.

    A vault synced from another account or system carries that machine's default state pin. `beyin.py` resolves
    it to this machine's default (#249, #318)."""

    def test_standalone_entry_uses_the_local_state_beyin_py_redirects_to(self):
        foreign = foreign_default_pin()
        self.pin(foreign)
        with clean_environ(**self.env):
            local = entry_state(self.vault, foreign)
        self.assertNotEqual(local, Path(foreign), 'the engine must redirect the foreign default pin')
        # `beyin.py yakala kur --klasor` stored a custom inbox in the local state.
        inbox = 'Ozel Kutu'
        (self.vault / inbox).mkdir()
        local.mkdir(parents=True)
        (local / YAKALA.STATE_FILE).write_text(json.dumps({'klasor': inbox}), encoding='utf-8')
        # The way the hotkey popup and listener launch Yakala: the module, the vault, no state.
        captured = json.loads(self.run_cli('--vault', str(self.vault), '--json', 'ekle', '--metin',
                                           'Sentetik kaynak metni', '--baslik', 'Pin denemesi', script=SOURCE))
        self.assertEqual(captured['status'], 'yakalandi')
        self.assertEqual(Path(captured['path']).parts[0], inbox, captured['path'])

    def test_standalone_and_notice_resolve_every_pin_like_beyin_py(self):
        with clean_environ(**self.env):
            local = CLI.default_state(self.vault)
            other_vault = local.parent / 'fedcba9876543210'
            pins = [
                foreign_default_pin(),
                foreign_default_pin() + '/',
                foreign_default_pin().upper(),
                'C:\\Users\\baska-hesap\\AppData\\Local\\beyin-v3\\' + KEY,
                'C:/Users/baska-hesap/AppData/Local/beyin-v3/' + KEY,
                '/Users/baska-hesap/Library/Application Support/beyin-v3/' + KEY,
                '/home/baska-hesap/.local/state/beyin-v3/' + KEY,
                '/root/.local/state/beyin-v3/' + KEY,
                str(local),
                str(local).upper() if sys.platform in ('win32', 'darwin') else str(local),
                str(other_vault),
                str(self.root / 'custom-state'),
                str(self.root / 'Packages' / 'Python' / 'LocalCache' / 'Local' / 'beyin-v3' / KEY),
                'C:\\Users\\baska-hesap\\AppData\\Local\\Packages\\Python\\LocalCache\\Local\\beyin-v3\\' + KEY,
                'relative/state',
                '',
            ]
            for raw in pins:
                with self.subTest(pin=raw):
                    self.pin(raw)
                    expected = entry_state(self.vault, raw).resolve()
                    self.assertEqual(YAKALA.resolve_state(self.vault).resolve(), expected)
                    self.assertEqual(NOTICE.resolve_state(self.vault).resolve(), expected)

    def test_kept_pins_are_returned_unchanged(self):
        # Custom and local pins keep the exact spelling the standalone entry always returned.
        custom = self.root / 'custom-state'
        self.pin(str(custom))
        self.assertEqual(YAKALA.resolve_state(self.vault), custom)
        self.assertEqual(NOTICE.resolve_state(self.vault), custom)


CHILD = '''
import sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import beyin_v3_yakala as y
if sys.argv[3] == 'isolated':
    from v3_package_helpers import isolate_user_state
    isolate_user_state(y)
vault = Path(sys.argv[4])
y.capture(vault, text='Isolation probe text', why='Isolation probe', state=Path(sys.argv[5]))
print(y._capture_lock_path(vault))
'''


def _user_roots():
    home = Path.home()
    roots = [home / 'Library/Application Support', home / 'AppData/Local', home / '.local/state']
    roots += [Path(os.environ[key]) for key in ('LOCALAPPDATA', 'XDG_STATE_HOME') if os.environ.get(key)]
    return [os.path.normcase(str(Path(root).resolve() / 'beyin-v3')) for root in roots]


def _under(path, roots):
    text = os.path.normcase(str(Path(path).resolve()))
    return any(text == root or text.startswith(root + os.sep) for root in roots)


class UserStateIsolationTest(unittest.TestCase):
    """Card locks live beside the per-vault state folders, even when a caller passes another --state. A test must not
    leave them in the developer's real state root; importing this module isolates a whole discover run, too."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='yakala-state-isolation-')
        self.addCleanup(temporary.cleanup)
        # Windows runners hand out 8.3 short names; product paths are resolved.
        self.base = Path(temporary.name).resolve()
        self.vault = self.base / 'Örnek Kasa'
        self.vault.mkdir()

    def test_default_state_and_card_lock_stay_out_of_the_user_state_root(self):
        root = yakala.default_state._beyin_test_root
        state = yakala.default_state(self.vault)
        self.assertEqual(state.parent, root)
        self.assertEqual(state.name, hashlib.sha256(str(self.vault).encode()).hexdigest()[:16])
        lock = yakala._capture_lock_path(self.vault)
        self.assertEqual(lock.parent, root / 'yakala-card-locks')
        self.assertFalse(_under(state, _user_roots()))
        self.assertFalse(_under(lock, _user_roots()))

    def test_spellings_of_one_vault_keep_sharing_the_lock_folder(self):
        other = yakala.default_state(Path(str(self.vault).upper()))
        self.assertNotEqual(other, yakala.default_state(self.vault))
        self.assertEqual(other.parent, yakala.default_state(self.vault).parent)

    def test_a_test_owned_state_home_is_left_alone(self):
        home = self.base / 'home'
        env = {'HOME': str(home), 'USERPROFILE': str(home), 'LOCALAPPDATA': str(home / 'local'),
               'XDG_STATE_HOME': str(home / 'xdg')}
        with patch.dict(os.environ, env):
            expected = Path(yakala.default_state.__wrapped__(self.vault))
            self.assertEqual(yakala.default_state(self.vault), expected)
        self.assertTrue(_under(expected, [os.path.normcase(str(home))]))

    def test_isolation_is_installed_once_and_patches_still_override_it(self):
        installed = yakala.default_state
        self.assertIs(isolate_user_state(yakala), installed)
        with patch.object(yakala, 'default_state', return_value=self.base / 'state'):
            self.assertEqual(yakala._capture_lock_path(self.vault).parent, self.base / 'yakala-card-locks')
        self.assertIs(yakala.default_state, installed)

    def run_child(self, mode, home):
        vault, state = self.base / (mode + '-vault'), self.base / (mode + '-state')
        vault.mkdir()
        env = inherited_env(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / 'local'),
                            APPDATA=str(home / 'roaming'), XDG_STATE_HOME=str(home / 'xdg'))
        result = subprocess.run([sys.executable, '-c', CHILD, str(TESTS), str(SCRIPTS), mode, str(vault),
                                 str(state)], env=env, capture_output=True, text=True,
                                encoding='utf-8', timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return Path(result.stdout.strip().splitlines()[-1])

    def test_real_capture_leaves_no_file_under_the_user_home(self):
        home = self.base / 'isolated-home'
        home.mkdir()
        self.run_child('isolated', home)
        self.assertEqual([p for p in home.rglob('*') if not p.is_dir()], [])

    @unittest.skipIf(os.name == 'nt', 'Windows serializes card commits with a named mutex, not a file')
    def test_without_isolation_the_same_capture_writes_a_lock_under_the_user_home(self):
        # Control for the test above: the leak this module guards against is real.
        home = self.base / 'plain-home'
        home.mkdir()
        lock = self.run_child('plain', home)
        self.assertTrue(lock.is_file())
        self.assertTrue(_under(lock, [os.path.normcase(str(home.resolve()))]))
        self.assertEqual(lock.parent.name, 'yakala-card-locks')


if __name__ == '__main__':
    unittest.main()
