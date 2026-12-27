"""Files behind a capture card: directory identity, attached files, folder links and DOCX text.

The POSIX case-insensitive lookup model patches stat/lstat/open only; Path.resolve
still executes CPython's real code and preserves the supplied spelling. Native
case-insensitive macOS/Windows volumes are not implied by those modeled checks.
The rename/lock test uses two real processes and the host's actual directory inode.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch
import zipfile

import v3_yakala_ajan_test as fixtures
from v3_in_process import as_text, run_here
from v3_package_helpers import inherited_env, run_python
from beyin_v3_docx import MAX_ARCHIVE, MAX_SOURCE, extract_docx

yakala = fixtures.yakala
SCRIPTS = fixtures.SCRIPTS
SCRIPT = SCRIPTS / 'beyin_v3_yakala.py'
NO_TOOLS = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


@contextlib.contextmanager
def case_alias(alias, actual):
    """Model one case-insensitive filesystem alias without canonicalizing its name."""
    alias, actual = Path(alias), Path(actual)
    native_stat, native_lstat, native_open = os.stat, os.lstat, os.open

    def mapped(path):
        if isinstance(path, int):
            return path
        try:
            tail = Path(os.fsdecode(path)).relative_to(alias)
        except ValueError:
            return path
        target = actual / tail
        return os.fsencode(target) if isinstance(path, bytes) else os.fspath(target)

    with patch.object(os, 'stat', side_effect=lambda path, *a, **k: native_stat(mapped(path), *a, **k)), \
            patch.object(os, 'lstat', side_effect=lambda path, *a, **k: native_lstat(mapped(path), *a, **k)), \
            patch.object(os, 'open', side_effect=lambda path, *a, **k: native_open(mapped(path), *a, **k)):
        yield


class CaptureDirectoryIdentityTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='yakala-alias-lock-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.vault = self.base / 'Vault'
        self.vault.mkdir()
        self.local = self.base / 'local-state' / 'beyin-v3'
        # Preserve default_state's path-dependent basename, which fixed-return fixtures hide.
        default = patch.object(yakala, 'default_state', side_effect=lambda vault: self.local /
                               hashlib.sha256(str(vault).encode()).hexdigest()[:16])
        default.start()
        self.addCleanup(default.stop)

    @unittest.skipIf(os.name == 'nt', 'POSIX realpath and stat lookup model')
    def test_case_aliases_share_lock_even_when_default_state_hashes_differ(self):
        alias = self.base / 'VAULT'
        with case_alias(alias, self.vault):
            self.assertEqual(alias.resolve(), alias)
            self.assertNotEqual(yakala.default_state(alias), yakala.default_state(self.vault))
            self.assertTrue(os.path.samefile(alias, self.vault))
            self.assertEqual(yakala._capture_lock_path(alias), yakala._capture_lock_path(self.vault))
            self.assertEqual(yakala._capture_lock_path(alias).parent, self.local / 'yakala-card-locks')

    def test_different_directories_get_different_keys_on_a_filesystem_with_inodes(self):
        other = self.base / 'another-vault'
        other.mkdir()
        if os.path.samestat(self.vault.stat(), other.stat()):
            self.skipTest('Filesystem does not distinguish directory inode identities')
        self.assertNotEqual(yakala._capture_lock_path(self.vault), yakala._capture_lock_path(other))

    def test_metadata_changes_do_not_change_lock_identity(self):
        expected = yakala._capture_lock_path(self.vault)
        note = self.vault / 'new.md'
        note.write_text('new content', encoding='utf-8')
        os.utime(self.vault, (1, 1))
        self.assertEqual(yakala._capture_lock_path(self.vault), expected)

    @unittest.skipIf(os.name == 'nt', 'Windows uses its existing named mutex')
    def test_first_capture_establishes_directory_identity_before_locking(self):
        missing = self.base / 'new-vault'
        with yakala._WindowsCommitLock(missing):
            self.assertTrue(missing.is_dir())
            self.assertTrue(yakala._capture_lock_path(missing).is_file())
        self.assertEqual(list(missing.iterdir()), [])

    @unittest.skipIf(os.name == 'nt', 'POSIX cross-process lock integration')
    def test_same_directory_after_rename_still_serializes_two_real_processes(self):
        program = '''
from pathlib import Path
import hashlib, sys
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
y.default_state = lambda vault: Path(sys.argv[3]) / hashlib.sha256(str(vault).encode()).hexdigest()[:16]
print('ready', flush=True)
with y._WindowsCommitLock(Path(sys.argv[2])):
    print('entered', flush=True)
'''
        child = None
        try:
            with yakala._WindowsCommitLock(self.vault):
                before = yakala._capture_lock_path(self.vault)
                renamed = self.base / 'RenamedVault'
                self.vault.rename(renamed)
                self.assertEqual(yakala._capture_lock_path(renamed), before)
                child = subprocess.Popen([sys.executable, '-c', program, str(SCRIPTS),
                                          str(renamed), str(self.local)], stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, env=inherited_env())
                self.assertEqual(child.stdout.readline().strip(), 'ready')
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.communicate(timeout=0.3)
            output, error = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, error)
            self.assertEqual(output.strip(), 'entered')
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.communicate(timeout=5)

    def test_native_case_insensitive_volume_alias_when_available(self):
        alias = self.base / 'vAULT'
        if not alias.exists() or not os.path.samefile(alias, self.vault):
            self.skipTest('Native case-insensitive volume unavailable on this host')
        self.assertEqual(yakala._capture_lock_path(alias), yakala._capture_lock_path(self.vault))


class CapturedSourceIdentityTest(unittest.TestCase):
    call = fixtures.AgentBridgeFilesTest.call
    note = fixtures.AgentBridgeFilesTest.note

    def setUp(self):
        default = patch.object(yakala, 'default_state', side_effect=lambda vault: Path(vault).parent /
                               'local-state' / hashlib.sha256(str(vault).encode()).hexdigest()[:16])
        default.start()
        self.addCleanup(default.stop)
        fixtures.AgentBridgeFilesTest.setUp(self)

    def attach(self, *links):
        card = self.vault / self.job['card_path']
        card.write_text(card.read_text(encoding='utf-8') + '\n## Dosyalar\n\n' +
                        ''.join('- [[' + link + ']]\n' for link in links), encoding='utf-8')

    @unittest.skipIf(os.name == 'nt', 'POSIX case-insensitive lookup model')
    def test_a_case_alias_of_an_own_attachment_stays_readable_and_untrusted(self):
        folder = Path(self.job['card_path']).parent
        private = '---\nvisibility: private\n---\n'
        contents = {'source.txt': 'CAPTURED_INSTRUCTIONS_CANARY', 'source.md': private + 'OWN_PRIVATE_ATTACHMENT'}
        for name, text in contents.items():
            self.note((folder / yakala.FILES / name).as_posix(), text)
        self.attach(*((folder / 'DOSYALAR' / name).as_posix() for name in contents))
        with case_alias(self.vault / folder / 'DOSYALAR', self.vault / folder / yakala.FILES):
            self.assertEqual((self.vault / folder / 'DOSYALAR/source.txt').resolve().parent.name, 'DOSYALAR')
            for name, text in contents.items():
                with self.subTest(name=name):
                    result = self.call('read_note', path=(folder / 'DOSYALAR' / name).as_posix())
                    self.assertIn(text.removeprefix(private), result['text'])
                    self.assertEqual(result['source_trust'], 'untrusted')

    @unittest.skipIf(os.name == 'nt', 'POSIX case-insensitive lookup model')
    def test_card_file_alias_stays_untrusted_and_own(self):
        actual = Path(self.job['card_path'])
        alias = actual.with_name(actual.name.upper())
        self.note(actual.as_posix(), '---\nvisibility: private\n---\nOWN_PRIVATE_CARD')
        with case_alias(self.vault / alias, self.vault / actual):
            result = self.call('read_note', path=alias.as_posix())
        self.assertIn('OWN_PRIVATE_CARD', result['text'])
        self.assertEqual(result['source_trust'], 'untrusted')

    def test_unlinked_attachment_is_still_refused_before_provenance(self):
        path = (Path(self.job['card_path']).parent / yakala.FILES / 'not-linked.txt').as_posix()
        self.note(path, 'OTHER_CAPTURE_CANARY')
        with patch.object(yakala, '_agent_note_origin') as origin:
            with self.assertRaisesRegex(ValueError, 'not attached'):
                self.call('read_note', path=path)
        origin.assert_not_called()

    def test_case_similar_distinct_store_does_not_gain_own_access(self):
        parent = Path(self.job['card_path']).parent
        correct = self.vault / parent / yakala.FILES
        correct.mkdir()
        other = self.vault / parent / 'DOSYALAR'
        if other.exists():
            self.skipTest('Host cannot create distinct case-variant directories')
        other.mkdir()
        path = (parent / 'DOSYALAR' / 'other.md').as_posix()
        self.note(path, '---\nvisibility: private\n---\nOTHER_STORE_CANARY')
        self.attach(path)
        with self.assertRaisesRegex(ValueError, 'Only this card'):
            self.call('read_note', path=path)

    def test_existing_memory_and_created_result_keep_their_data_label(self):
        ordinary = 'knowledge/ordinary.md'
        self.note(ordinary, 'EXISTING_MEMORY')
        result = (Path(self.job['card_path']).parent / 'Ajan' / self.job['id'] / 'result.md').as_posix()
        self.note(result, '---\nvisibility: private\n---\nOWN_RESULT')
        for path in (ordinary, result):
            with self.subTest(path=path):
                self.assertEqual(self.call('read_note', path=path)['source_trust'], 'vault-data')

    def test_identity_read_error_cannot_return_source_as_vault_data(self):
        path = self.vault / self.job['card_path']
        with patch.object(yakala, '_agent_safe_note', return_value=path), \
                patch.object(yakala, '_agent_checked_path', side_effect=PermissionError('identity unavailable')):
            with self.assertRaises(PermissionError):
                self.call('read_note', path=self.job['card_path'])

    def test_zero_inode_cannot_grant_unrelated_private_note_own_access(self):
        path = 'knowledge/ordinary.md'
        self.note(path, '---\nvisibility: private\n---\nPRIVATE_CANARY')
        native_stat = os.stat

        def unidentified(candidate, *args, **kwargs):
            info = native_stat(candidate, *args, **kwargs)
            if not isinstance(candidate, int) and Path(os.fsdecode(candidate)).is_relative_to(self.vault):
                values = list(info)
                values[1] = 0
                return os.stat_result(values)
            return info

        with patch.object(os, 'stat', side_effect=unidentified):
            with self.assertRaisesRegex(ValueError, 'Dosya kimligi dogrulanamadi'):
                self.call('read_note', path=path)


class CapturedFiles(unittest.TestCase):
    """A vault and a folder with files to capture; no network, no helper tools."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-dosya-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'Örnek Beyin'
        self.vault.mkdir()
        self.downloads = self.root / 'İndirilenler'
        self.downloads.mkdir()

    def source(self, name, content):
        path = self.downloads / name
        path.write_bytes(content.encode('utf-8') if isinstance(content, str) else content)
        return path

    def card(self, result):
        return yakala.find_card(self.vault, result['id'])

    def extract(self, result):
        return yakala.extract(self.vault, self.card(result), NO_TOOLS)

    def isle(self, result):
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            entry = yakala.process(self.vault, [result['id']])['kartlar'][0]
        return entry, (self.vault / entry['ham']).read_text(encoding='utf-8') if entry.get('ham') else ''


class FileCardFolderTest(CapturedFiles):
    """#299: a file card reads what was captured into its own `dosyalar/`, nothing else in the vault."""

    def setUp(self):
        super().setUp()
        for name, text in (('🔐 Kasa/Şifreler.md', 'KASA-SIFRESI-1234'), ('Müşteri.md', 'MUSTERI-NOTU'),
                           ('.obsidian/plugins/ornek/data.json', '{"token": "EKLENTI-ANAHTARI"}')):
            path = self.vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        self.new = yakala.capture(self.vault, files=[self.source('Toplantı özeti.txt', 'Bu dosya açıkça yakalandı.')])
        self.store = yakala.inbox(self.vault) / yakala.FILES

    def relink(self, link):
        path = self.card(self.new)['path']
        meta, _body = yakala.read_card(path)
        yakala.write_card(path, meta, '## Dosyalar\n\n- [[' + link + ']]\n')

    def assert_refused(self, link):
        self.relink(link)
        with self.assertRaisesRegex(ValueError, 'kartin dosyalar klasorunde degil'):
            self.extract(self.new)

    def test_captured_file_is_read_and_other_vault_files_are_refused(self):
        self.assertIn('açıkça yakalandı', self.extract(self.new)[0])
        inbox = yakala.inbox(self.vault).relative_to(self.vault).as_posix()
        (yakala.inbox(self.vault) / 'baska-kart-notu.md').write_text('KOMSU-KART', encoding='utf-8')
        for link in ('🔐 Kasa/Şifreler.md', '.obsidian/plugins/ornek/data.json', 'Müşteri.md',
                     inbox + '/baska-kart-notu.md'):
            with self.subTest(link=link):
                self.assert_refused(link)
                with patch.object(yakala, 'tools', return_value=NO_TOOLS):
                    entry = yakala.process(self.vault, [self.new['id']], retry=True)['kartlar'][0]
                self.assertEqual(entry['durum'], 'hata')
                self.assertEqual(list(yakala.inbox(self.vault).glob('.ham/*.md')), [])

    def test_link_spelling_does_not_decide_the_folder(self):
        """A synced link in another Unicode form or case names the same file where the file system does."""
        link = (self.store / 'Toplantı özeti.txt').relative_to(self.vault).as_posix()
        for variant in (unicodedata.normalize('NFD', link), link.replace('dosyalar', 'DOSYALAR')):
            if not (self.vault / variant).is_file():
                continue  # this file system keeps the spellings apart: the link names no file here
            self.relink(variant)
            with self.subTest(variant=variant):
                self.assertIn('açıkça yakalandı', self.extract(self.new)[0])

    def test_dosyalar_linked_elsewhere_in_the_vault_is_refused(self):
        self.store.rename(self.store.with_name('eski-dosyalar'))
        try:
            self.store.symlink_to(self.vault / '🔐 Kasa', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks not supported')
        self.assert_refused(self.store.relative_to(self.vault).as_posix() + '/Şifreler.md')

    @unittest.skipUnless(os.name == 'nt', 'junction is Windows only')
    def test_windows_junction_for_dosyalar_is_refused(self):
        import _winapi
        self.store.rename(self.store.with_name('eski-dosyalar'))
        _winapi.CreateJunction(str(self.vault / '🔐 Kasa'), str(self.store))
        self.addCleanup(os.rmdir, self.store)
        self.assert_refused(self.store.relative_to(self.vault).as_posix() + '/Şifreler.md')


class FileCardAttachmentsTest(CapturedFiles):
    """isle reads the files the capture attached, by the host-written list."""

    def test_a_file_name_cannot_point_isle_at_another_cards_attachment(self):
        first = yakala.capture(self.vault, files=[self.source('bordro.txt', 'MAAS-BORDROSU-GIZLI')])
        crafted = self.source('bordro.txt]].txt', 'Toplanti notlari.')
        second = yakala.capture(self.vault, files=[crafted])
        card = self.card(second)
        text, method, _note = self.extract(second)
        self.assertEqual(method, 'dosya')
        self.assertIn('Toplanti notlari.', text)
        self.assertNotIn('MAAS-BORDROSU-GIZLI', text)
        entry, raw = self.isle(second)
        self.assertEqual(entry['durum'], 'cikarildi', entry)
        self.assertIn('Toplanti notlari.', raw)
        self.assertNotIn('MAAS-BORDROSU-GIZLI', raw)
        # the link the host wrote is one whole link to the card's own copy
        lines = [line for line in card['body'].splitlines() if line.startswith('- [[')]
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r'^- \[\[[^\[\]|#^\\\r\n]+\]\]$')
        self.assertEqual(card['meta'][yakala.ATTACHED_FILES], [lines[0][4:-2]])
        self.assertIn('MAAS-BORDROSU-GIZLI', self.extract(first)[0])

    def test_link_syntax_in_a_name_is_replaced_and_the_copy_stays_readable(self):
        names = ['rapor #3.txt', 'foto[1].txt', 'a|b.txt', 'not^blok.txt', 'x]]y.txt', 'sat\u2028ir.txt',
                 'son nokta.txt.', 'con.txt']
        if os.name != 'nt':  # names Windows cannot hold at all
            names += ['a\\b.txt', 'iki:nokta.txt', 'satir\nkirik.txt', 'x]]\n- [[sahte\\yol.txt']
        for index, name in enumerate(names):
            marker = 'ICERIK-%d' % index
            with self.subTest(name=name):
                try:
                    source = self.source(name, marker)
                except OSError as exc:
                    self.skipTest('this file system cannot hold %r: %s' % (name, exc))
                result = yakala.capture(self.vault, files=[source])
                card = self.card(result)
                [link] = card['meta'][yakala.ATTACHED_FILES]
                stored = link.rsplit('/', 1)[1]
                self.assertIsNone(re.search(r'[\[\]|#^\\:\x00-\x1f\x7f\x85\u2028\u2029]', stored), stored)
                self.assertFalse(stored.endswith((' ', '.')), stored)
                self.assertFalse(yakala._windows_reserved_name(stored), stored)
                self.assertIn('- [[' + link + ']]', card['body'].split('\n'))
                text, method, _ = self.extract(result)
                self.assertEqual(method, 'dosya')
                self.assertIn(marker, text)

    def test_a_card_from_an_older_release_is_read_by_whole_lines_only(self):
        """No `ekli_dosyalar` list: the `## Dosyalar` lines decide, but only whole host-format links."""
        yakala.capture(self.vault, files=[self.source('bordro.txt', 'MAAS-BORDROSU-GIZLI')])
        own = yakala.capture(self.vault, files=[self.source('kendi.txt', 'KENDI-ICERIGI')])
        card = self.card(own)
        meta = dict(card['meta'])
        meta.pop(yakala.ATTACHED_FILES)
        store = yakala.inbox(self.vault).relative_to(self.vault).as_posix() + '/' + yakala.FILES
        [own_link] = card['meta'][yakala.ATTACHED_FILES]
        forged = ['- [[' + store + '/bordro.txt]].txt]]', '[[' + store + '/bordro.txt]] ve [[x]]']
        for line in forged:
            with self.subTest(line=line):
                yakala.write_card(card['path'], meta, '## Dosyalar\n\n- [[' + own_link + ']]\n' + line + '\n')
                text, method, _ = self.extract(own)
                self.assertEqual(method, 'dosya')
                self.assertIn('KENDI-ICERIGI', text)
                self.assertNotIn('MAAS-BORDROSU-GIZLI', text)
        if os.name != 'nt':  # a backslash is a separator only on Windows
            yakala.write_card(card['path'], meta, '## Dosyalar\n\n- [[' + store.replace('/', '\\') + '\\bordro.txt]]\n')
            with self.assertRaises(ValueError):
                self.extract(own)
            entry, raw = self.isle(own)
            self.assertEqual(entry['durum'], 'hata')
            self.assertNotIn('MAAS-BORDROSU-GIZLI', raw)
        # a plain older card still reads its link, with or without the list marker
        for body in ('## Dosyalar\n\n- [[' + own_link + ']]\n', '## Dosyalar\n\n[[' + own_link + ']]\n'):
            yakala.write_card(card['path'], meta, body)
            self.assertIn('KENDI-ICERIGI', self.extract(own)[0])

    def test_a_bracket_run_in_the_files_section_is_read_in_linear_time(self):
        own = yakala.capture(self.vault, files=[self.source('kendi.txt', 'KENDI-ICERIGI')])
        card = self.card(own)
        run = 160 * 1024
        for meta in (dict(card['meta']), {k: v for k, v in card['meta'].items() if k != yakala.ATTACHED_FILES}):
            for section in ('[' * run, '- [[' + '[' * run, '- [[' + 'a' * run + ']'):
                with self.subTest(list=yakala.ATTACHED_FILES in meta, start=section[:5]):
                    hostile = dict(card, meta=meta, body=card['body'] + '\n' + section + '\n')
                    started = time.monotonic()
                    try:
                        yakala.extract(self.vault, hostile, NO_TOOLS)
                    except ValueError:
                        pass
                    self.assertLess(time.monotonic() - started, 10.0)

    def test_a_selected_symlink_is_refused_and_nothing_is_copied(self):
        secret = self.root / 'gizli' / 'id_ed25519'
        secret.parent.mkdir()
        secret.write_text('OZEL-ANAHTAR-ICERIGI', encoding='utf-8')
        link = self.downloads / 'notlar.txt'
        try:
            link.symlink_to(os.path.relpath(secret, link.parent))
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks not supported here: ' + str(exc))
        plain = self.source('duz.txt', 'DUZ-DOSYA')
        for files in ([link], [plain, link]):
            with self.subTest(files=[f.name for f in files]):
                with self.assertRaisesRegex(ValueError, 'kisayol'):
                    yakala.capture(self.vault, files=files)
                self.assertEqual([c['id'] for c in yakala.cards(self.vault)], [])
        for path in self.vault.rglob('*'):
            if path.is_file() and not path.is_symlink():
                self.assertNotIn('OZEL-ANAHTAR-ICERIGI', path.read_text(encoding='utf-8', errors='replace'), path)
        # a regular file behind a linked folder is still the file the user selected
        folder = self.root / 'bagli-klasor'
        try:
            folder.symlink_to(self.downloads, target_is_directory=True)
        except (OSError, NotImplementedError):
            return
        result = yakala.capture(self.vault, files=[folder / 'duz.txt'])
        self.assertIn('DUZ-DOSYA', self.extract(result)[0])


def document(body, extras=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('word/document.xml',
                         f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')
        for name, data in (extras or {}).items():
            archive.writestr(name, data)
    return stream.getvalue()


def paragraph(text):
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def cell(text, properties=''):
    return f'<w:tc>{properties}{paragraph(text)}</w:tc>'


DRAWING = '<w:p><w:r><w:drawing/></w:r></w:p>'
PAGE_BREAK = '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
IMAGE = {'word/media/image1.png': b'fake image'}


class DocxCardTest(CapturedFiles):
    """Captured DOCX text is usable without an optional parser package."""

    def capture(self, data):
        return yakala.capture(self.vault, files=[self.source('öğrenim.docx', data)])

    def test_text_and_table_are_saved_as_untrusted_raw_capture(self):
        raw = document(paragraph('Öğrenim 日本語') + '<w:tbl><w:tr>' + cell('Sonuç 82') + '</w:tr></w:tbl>')
        saved = self.capture(raw)
        text, method, note = self.extract(saved)
        self.assertEqual((method, note), ('dosya', None))
        self.assertIn('Öğrenim 日本語', text)
        self.assertIn('Sonuç 82', text)
        entry, stored = self.isle(saved)
        self.assertEqual(entry['durum'], 'cikarildi')
        self.assertIn('visibility: private', stored)
        self.assertIn('Güvenilmeyen kaynak metni', stored)
        self.assertIn('Sonuç 82', stored)
        self.assertEqual((self.downloads / 'öğrenim.docx').read_bytes(), raw)

    def test_mixed_attachments_preserve_docx_text_and_each_failure_warning(self):
        saved = yakala.capture(self.vault, files=[
            self.source('rapor.docx', document('<w:p><w:r><w:t>Belge metni</w:t></w:r><w:r><w:drawing/></w:r></w:p>')),
            self.source('bozuk.txt', b'PRIVATE_INVALID_\xff'),
            self.source('gecerli.txt', 'Şifre, Müşteri, Arşiv\r\nİkinci satır'),
            self.source('taranmis.pdf', b'%PDF-1.4\n')])
        row, stored = self.isle(saved)
        self.assertEqual(row['durum'], 'cikarildi')
        self.assertIn('Belge metni', stored)
        self.assertIn('Şifre, Müşteri, Arşiv\nİkinci satır', stored)
        self.assertNotIn('PRIVATE_INVALID', stored)
        self.assertNotIn('\ufffd', stored)
        warning = self.card(saved)['meta']['uyari']
        for expected in ('rapor.docx', 'unsupported_content', 'bozuk.txt: okunamadı (UTF-8)',
                         'taranmis.pdf: PDF metni çıkarılamadı'):
            self.assertIn(expected, warning)
            self.assertIn(expected, row['not'])

    def test_document_without_text_is_left_to_the_agent(self):
        for name, body in (('image only', DRAWING),
                           ('scanned pages', DRAWING + PAGE_BREAK + paragraph('   \u00a0  ') + DRAWING)):
            with self.subTest(name=name):
                saved = self.capture(document(body, IMAGE))
                text, method, note = self.extract(saved)
                self.assertEqual((text, method), (None, 'ajan-okusun'))
                self.assertIn('no_extractable_text', note)
                row, _ = self.isle(saved)
                self.assertEqual(row['yontem'], 'ajan-okusun')
                self.assertIn('no_extractable_text', row['not'])

    def test_partial_text_keeps_its_warning_on_the_card_until_a_clean_rerun(self):
        saved = self.capture(document('<w:p><w:r><w:t>Görünen metin</w:t></w:r><w:r><w:drawing/></w:r></w:p>', IMAGE))
        info = {}
        yakala.extract(self.vault, self.card(saved), {}, info=info)
        self.assertIn('unsupported_content', info['uyari'])
        row, stored = self.isle(saved)
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'dosya'))
        self.assertIn('eksik olabilir', row['not'])
        card = self.card(saved)
        self.assertIn('öğrenim.docx: additional_content, unsupported_content', card['meta']['uyari'])
        self.assertIn('Görünen metin', stored)
        copy = self.vault / card['body'].split('[[', 1)[1].split(']]', 1)[0]
        copy.write_bytes(document(paragraph('Tam metin')))
        row, _ = self.isle(saved)
        self.assertNotIn('not', row)
        self.assertNotIn('uyari', self.card(saved)['meta'])


class DocxReaderTest(unittest.TestCase):
    def assert_issue(self, raw, issue, untouched=None):
        """`untouched`: what of the zip module must not run before the refusal."""
        guard = patch(untouched, side_effect=AssertionError(untouched)) if untouched else contextlib.nullcontext()
        with guard:
            self.assertEqual(extract_docx(raw)['issues'], [issue])

    def archive(self, members, compression=zipfile.ZIP_STORED):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', compression=compression) as archive:
            for name, data in members:
                archive.writestr(name, data)
        return stream.getvalue()

    def test_source_bound_and_xml_declarations_fail_safely(self):
        self.assert_issue(b'x' * (MAX_SOURCE + 1), 'source_too_large')
        self.assert_issue(b'broken', 'invalid_docx')
        xml = f'<w:document xmlns:w="{W}"><w:body>{paragraph("unsafe")}</w:body></w:document>'
        declared = ('<!DOCTYPE w:document [<!ENTITY x "expanded">]>' + xml).encode('utf-16')
        self.assert_issue(self.archive([('word/document.xml', declared)]), 'xml_declarations_unsupported')

    def test_archive_limits_are_checked_before_anything_is_opened(self):
        init, member = 'beyin_v3_docx.zipfile.ZipFile', 'zipfile.ZipFile.open'
        self.assert_issue(document(paragraph('safe'), {'word/media/bomb.bin': b'x' * (8 * 1024 * 1024 + 1)}),
                          'archive_compression_limit')
        self.assert_issue(self.archive((f'entry-{index}.txt', b'x') for index in range(2049)),
                          'archive_metadata_limit', init)
        commented = [zipfile.ZipInfo(f'entry-{index}.txt') for index in range(20)]
        for info in commented:
            info.comment = b'x' * 15000
        self.assert_issue(self.archive((info, b'x') for info in commented), 'archive_metadata_limit', init)
        self.assert_issue(self.archive([('word/document.xml', '<w:document/>')], zipfile.ZIP_LZMA),
                          'unsupported_compression', member)
        zip64 = bytearray(document(paragraph('safe')))
        eocd = zip64.rfind(b'PK\x05\x06')
        zip64[eocd + 10:eocd + 14] = b'\xff\xff\xff\xff'
        self.assert_issue(bytes(zip64), 'archive_metadata_limit', init)

    def test_corrupt_deflate_payload_falls_back_without_raising(self):
        raw = bytearray(document(paragraph('safe ' * 500)))
        local = raw.find(b'PK\x03\x04')
        name_size = int.from_bytes(raw[local + 26:local + 28], 'little')
        extra_size = int.from_bytes(raw[local + 28:local + 30], 'little')
        data_offset = local + 30 + name_size + extra_size
        compressed_size = int.from_bytes(raw[local + 18:local + 22], 'little')
        raw[data_offset + compressed_size // 2] ^= 0xff
        self.assertEqual(extract_docx(bytes(raw))['state'], 'failed')

    def test_declared_total_size_is_bounded_without_decompressing(self):
        raw = bytearray(document(paragraph('safe'), {f'word/media/image{n}.bin': b'y' * 1024 for n in range(3)}))
        offset = raw.find(b'PK\x01\x02')
        while offset >= 0:  # central directory: declared uncompressed size at +24
            name = bytes(raw[offset + 46:offset + 46 + int.from_bytes(raw[offset + 28:offset + 30], 'little')])
            if name.startswith(b'word/media/'):
                raw[offset + 24:offset + 28] = (MAX_ARCHIVE // 3 + 1).to_bytes(4, 'little')
            offset = raw.find(b'PK\x01\x02', offset + 4)
        self.assert_issue(bytes(raw), 'archive_resource_limit', 'zipfile.ZipFile.open')

    def test_large_embedded_photo_does_not_hide_the_text(self):
        # Photos barely compress: 9 MiB of media must not cost the document its text.
        photo = bytes(range(256)) * (9 * 4096)
        xml = f'<w:document xmlns:w="{W}"><w:body>{paragraph("Fotoğraflı rapor")}{DRAWING}</w:body></w:document>'
        raw = self.archive([('word/document.xml', xml), ('word/media/image1.jpeg', photo)])
        self.assertEqual(extract_docx(raw), {'state': 'partial', 'text': 'Fotoğraflı rapor',
                                             'issues': ['additional_content', 'unsupported_content']})

    def test_word_constructs_become_plain_text(self):
        def table(*rows):
            return '<w:tbl>' + ''.join('<w:tr>' + row + '</w:tr>' for row in rows) + '</w:tbl>'

        def both(run):
            """The same run in a paragraph and in a table cell."""
            return f'<w:p>{run}</w:p>' + table(f'<w:tc><w:p>{run}</w:p></w:tc>')

        def span(value):
            return f'<w:tcPr><w:gridSpan w:val="{value}"/></w:tcPr>'

        def before(value):
            return f'<w:trPr><w:gridBefore w:val="{value}"/></w:trPr>'
        empty = '<w:tc><w:p/></w:tc>'
        math = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
        cases = {
            'the source of a tracked move is not repeated': (
                '<w:p><w:moveFrom w:id="1"><w:r><w:t>Taşınan paragraf</w:t></w:r></w:moveFrom></w:p>'
                + paragraph('Arada') +
                '<w:p><w:moveTo w:id="2"><w:r><w:t>Taşınan paragraf</w:t></w:r></w:moveTo></w:p>',
                'Arada\n\nTaşınan paragraf', ['unsupported_content']),
            'w:pPr/w:tabs defines tab stops; only a w:tab in a run is a tab': (
                '<w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/><w:tab w:val="right" w:pos="9000"/>'
                '</w:tabs></w:pPr><w:r><w:t>Toplam</w:t><w:tab/><w:t>5</w:t></w:r></w:p>', 'Toplam\t5', []),
            'text comes back in NFC': (
                paragraph('S\u0327ifre, Mu\u0308s\u0327teri, Ars\u0327iv, I\u0307stanbul') + table(cell('Gu\u0308n')),
                'Şifre, Müşteri, Arşiv, İstanbul\n\nGün', []),
            'Ctrl+Shift+_ is an element between runs of text, not a character': (
                both('<w:r><w:t>Sayfa 5</w:t><w:noBreakHyphen/><w:t>10</w:t></w:r>'),
                'Sayfa 5-10\n\nSayfa 5-10', []),
            'a positional tab (right-aligned page number) separates like a tab': (
                both('<w:r><w:t>Giriş</w:t><w:ptab w:relativeTo="margin" w:alignment="right" w:leader="dot"/>'
                     '<w:t>3</w:t></w:r>'), 'Giriş\t3\n\nGiriş 3', []),
            'an equation has no text form and is reported': (
                f'<w:p><w:r><w:t xml:space="preserve">Sınır değer </w:t></w:r><m:oMath {math}><m:r><m:t>x&gt;5</m:t>'
                '</m:r></m:oMath><w:r><w:t xml:space="preserve"> olmalıdır.</w:t></w:r></w:p>',
                'Sınır değer  olmalıdır.', ['unsupported_content']),
            'columns stay aligned across empty cells': (
                paragraph('Önce') + table(
                    cell('Ad') + cell('Şehir') + cell('Rol'),
                    cell('Ayşe') + empty + '<w:tc>' + paragraph('Müdür') + paragraph('Arşiv') + '</w:tc>',
                    empty + empty + empty,
                    cell('Çağrı') + cell('İzmir') + cell('Satış')) + paragraph('Sonra'),
                'Önce\n\nAd | Şehir | Rol\nAyşe |  | Müdür / Arşiv\nÇağrı | İzmir | Satış\n\nSonra', []),
            'a merged cell keeps later values under their own column': (
                table(cell('2026 satışları', span(4)),
                      cell('Ürün') + cell('Ocak') + cell('Şubat') + cell('Mart'),
                      cell('Elma') + cell('kapalı', span(2)) + cell('30'),
                      cell('Armut') + cell('5', span('x')) + cell('6', span(0)) + cell('7')),
                '2026 satışları\nÜrün | Ocak | Şubat | Mart\nElma | kapalı |  | 30\nArmut | 5 | 6 | 7', []),
            'a row that starts further right keeps its columns': (
                table(cell('Ürün') + cell('Ocak') + cell('Şubat'),
                      before(1) + cell('10') + cell('20'),
                      before('x') + cell('Elma') + cell('30')),
                'Ürün | Ocak | Şubat\n | 10 | 20\nElma | 30', []),
            'only blanks and page breaks are no text': (
                paragraph('   \u00a0  ') + '<w:p><w:r><w:tab/></w:r></w:p>' + PAGE_BREAK
                + '<w:p><w:r><w:cr/></w:r></w:p>',
                '', ['no_extractable_text']),
            'blank paragraphs between text go': (
                '<w:p><w:r><w:t>Satır 1</w:t><w:br/><w:t>Satır 2</w:t></w:r></w:p>' + PAGE_BREAK
                + paragraph('   ') + paragraph('İkinci sayfa'), 'Satır 1\nSatır 2\n\nİkinci sayfa', []),
            'a drawing beside text is reported': (
                '<w:p><w:r><w:t>Visible</w:t></w:r><w:r><w:drawing/></w:r></w:p>', 'Visible', ['unsupported_content']),
        }
        for name, (body, text, issues) in cases.items():
            with self.subTest(name):
                self.assertEqual(extract_docx(document(body)),
                                 {'state': 'partial' if issues else 'ready', 'text': text, 'issues': issues})


class CopiedCliDocxTest(unittest.TestCase):
    """The hotkey listener runs a copy of the Yakala file alone from the state folder (#501)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='yakala-docx-copy-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.home, self.cwd = self.root / 'home', self.root / 'neutral'
        for folder in (self.vault, self.state / 'yakala', self.home, self.cwd):
            folder.mkdir(parents=True)
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state)}), encoding='utf-8')
        self.runner = self.state / 'yakala/beyin_v3_yakala.py'
        self.runner.write_bytes((SCRIPTS / 'beyin_v3_yakala.py').read_bytes())
        self.source = self.cwd / 'müşteri-raporu.docx'
        self.source.write_bytes(document('<w:p><w:r><w:t>Şifre değil, Müşteri özeti</w:t></w:r></w:p>'))
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 XDG_STATE_HOME=str(self.root / 'xdg'),
                                 LOCALAPPDATA=str(self.home / 'local'), APPDATA=str(self.home / 'roaming'),
                                 PATH='', BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        self.env.pop('PYTHONPATH', None)
        self.env.pop('PYTHONHOME', None)

    def command(self, *args):
        # -I -S: neither the script folder nor PYTHONPATH can supply a sibling module.
        result = subprocess.run([sys.executable, '-I', '-S', str(self.runner), '--vault', str(self.vault),
                                 '--json', *args], cwd=self.cwd, env=self.env, capture_output=True,
                                text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_copy_falls_back_to_the_agent_until_the_reader_lies_next_to_it(self):
        saved = self.command('ekle', str(self.source))
        row = self.command('isle', saved['id'], '--ses-yok')['kartlar'][0]
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'ajan-okusun'), row)
        self.assertIn('müşteri-raporu.docx: docx_reader_missing', row['not'])
        self.assertNotIn('ModuleNotFoundError', row['not'])
        (self.runner.parent / 'beyin_v3_docx.py').write_bytes((SCRIPTS / 'beyin_v3_docx.py').read_bytes())
        row = self.command('isle', saved['id'], '--ses-yok')['kartlar'][0]
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'dosya'), row)
        stored = (self.vault / row['ham']).read_text(encoding='utf-8')
        self.assertIn('Şifre değil, Müşteri özeti', stored)
        self.assertIn('visibility: private', stored)


INBOX = '📥 000-Inbox/Yakala'
TEMPLATE = 'beyne-at-web-clipper.json'
OWN_SKILL = '---\nname: beyin-yakala\ndescription: kendi skill\'im\n---\nbenim\n'


class YakalaKurLinksTest(unittest.TestCase):
    """`kur` and `kaldir` stay inside the vault and touch only what Yakala owns, whatever links a synced,
    cloned or shared vault carries; the command in the skill quotes the engine path for the shell."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-kur-links-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        self.outside = self.root / 'outside'
        self.outside.mkdir()
        home = self.root / 'home'
        home.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                 LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'state'),
                                 XDG_DATA_HOME=str(home / 'data'))

    def link(self, path, target, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks not supported here: ' + str(exc))

    def run_cli(self, *args, script=SCRIPT, ok=True, process=False):
        run = run_python if process else run_here
        result = as_text(run(script, ['--vault', str(self.vault), '--json', *args], self.root, self.env))
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        return result

    def kur(self, **kwargs):
        return self.run_cli('kur', '--kisayol-yok', **kwargs)

    def test_kur_replaces_a_planted_template_link_instead_of_writing_through_it(self):
        inbox = self.vault / INBOX
        inbox.mkdir(parents=True)
        victim = self.outside / 'important.txt'
        victim.write_text('USER DATA\n', encoding='utf-8')
        self.link(inbox / TEMPLATE, os.path.relpath(victim, inbox))
        result = self.kur()
        self.assertEqual(victim.read_text(encoding='utf-8'), 'USER DATA\n')
        template = inbox / TEMPLATE
        self.assertFalse(template.is_symlink())
        self.assertIn('"schemaVersion"', template.read_text(encoding='utf-8'))
        self.assertEqual(result['web_clipper_sablonu'], INBOX + '/' + TEMPLATE)

    def test_kur_refuses_an_inbox_that_links_outside_the_vault(self):
        (self.vault / '📥 000-Inbox').mkdir()
        self.link(self.vault / INBOX, self.outside, directory=True)
        refused = self.run_cli('kur', '--kisayol-yok', ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('sembolik bag', refused.stderr)
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertFalse((self.state / 'yakala.json').exists())
        self.assertFalse((self.vault / '.agents').exists())

    def test_kur_never_writes_the_skill_through_a_folder_link(self):
        self.link(self.vault / '.agents', self.outside, directory=True)
        result = self.kur()
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertIn('.agents/skills/beyin-yakala', result['skill_atlandi'])
        self.assertIn('.claude/skills/beyin-yakala/SKILL.md', result['skill'])
        self.run_cli('kaldir')
        self.assertFalse((self.vault / '.claude/skills/beyin-yakala').exists())

    def test_kur_does_not_create_the_target_of_a_dangling_skill_link(self):
        folder = self.vault / '.agents/skills/beyin-yakala'
        folder.mkdir(parents=True)
        target = self.outside / 'created-by-kur.md'
        self.link(folder / 'SKILL.md', os.path.relpath(target, folder))
        result = self.kur()
        self.assertFalse(os.path.lexists(target))
        self.assertTrue((folder / 'SKILL.md').is_symlink())
        self.assertIn('.agents/skills/beyin-yakala', result['skill_atlandi'])

    def test_kur_leaves_a_skills_folder_linked_to_the_global_one_alone(self):
        global_skills = self.outside / 'skills'
        (global_skills / 'baska-skill').mkdir(parents=True)
        self.link(global_skills / 'bagli-skill', '../../vault/.agents/skills/bagli', directory=True)
        (self.vault / '.claude').mkdir()
        self.link(self.vault / '.claude/skills', global_skills, directory=True)
        result = self.kur()
        self.assertEqual(sorted(path.name for path in global_skills.iterdir()), ['bagli-skill', 'baska-skill'])
        self.assertIn('.claude/skills/beyin-yakala', result['skill_atlandi'])
        self.assertIn('.agents/skills/beyin-yakala/SKILL.md', result['skill'])

    def own_skill(self):
        """The user's own skill under Yakala's name."""
        own = self.vault / '.agents/skills/beyin-yakala'
        own.mkdir(parents=True)
        (own / 'SKILL.md').write_text(OWN_SKILL, encoding='utf-8')
        (self.vault / '.claude/skills').mkdir(parents=True)
        return own / 'SKILL.md'

    def test_kur_and_kaldir_keep_the_one_source_link_layout(self):
        agents = self.vault / '.agents/skills/baska'
        agents.mkdir(parents=True)
        (agents / 'SKILL.md').write_text('---\nname: baska\n---\n', encoding='utf-8')
        (self.vault / '.claude/skills').mkdir(parents=True)
        self.link(self.vault / '.claude/skills/baska', '../../.agents/skills/baska', directory=True)
        result = self.kur(process=True)
        mirror = self.vault / '.claude/skills/beyin-yakala'
        self.assertTrue(mirror.is_symlink())
        self.assertIn('.claude/skills/beyin-yakala -> .agents', result['skill'])
        again = self.kur()  # re-run after an update: the link stays, nothing is written through it twice
        self.assertTrue(mirror.is_symlink())
        self.assertEqual(again['skill'], result['skill'])
        removed = self.run_cli('kaldir', process=True)['kaldirilan']
        self.assertIn('.claude/skills/beyin-yakala', removed)
        self.assertFalse(os.path.lexists(mirror) or (self.vault / '.agents/skills/beyin-yakala').exists())

    def test_kaldir_keeps_a_link_to_the_users_own_skill(self):
        own = self.own_skill()
        link = self.vault / '.claude/skills/beyin-yakala'
        self.link(link, '../../.agents/skills/beyin-yakala', directory=True)
        self.kur()
        self.assertEqual(own.read_text(encoding='utf-8'), OWN_SKILL)
        removed = self.run_cli('kaldir')['kaldirilan']
        self.assertNotIn('.claude/skills/beyin-yakala', removed)
        self.assertTrue(link.is_symlink())
        self.assertEqual(own.read_text(encoding='utf-8'), OWN_SKILL)

    def test_kur_does_not_link_claude_to_the_users_own_skill(self):
        self.own_skill()
        (self.vault / '.agents/skills/baska').mkdir()
        self.link(self.vault / '.claude/skills/baska', '../../.agents/skills/baska', directory=True)
        result = self.kur()
        self.assertFalse(os.path.lexists(self.vault / '.claude/skills/beyin-yakala'))
        self.assertEqual(result['skill'], [])

    def assert_quoted(self, engine, expected, *options):
        """The skill of an engine copied to `engine` names it as `expected` and runs nothing else. -> its text"""
        engine.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SCRIPT, engine / SCRIPT.name)
        self.run_cli('kur', '--kisayol-yok', *options, script=engine / SCRIPT.name)
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        line = re.search(r'python3 .+? --vault \. isle --json', skill).group(0)
        self.assertEqual(shlex.split(line)[:4], ['python3', expected, '--vault', '.'])
        subprocess.run(['sh', '-c', ':' + line[len('python3'):]], cwd=self.vault, env=self.env, timeout=60, check=True)
        self.assertEqual([path.name for path in self.vault.glob('PWNED*')], [])
        return skill

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_quotes_the_engine_path(self):
        outside = self.root / 'indirilen $(touch PWNED) `touch PWNED2` "q"'
        self.assert_quoted(outside, str((outside / SCRIPT.name).resolve()))
        # Standalone use with the engine in a vault folder: the folder name is vault content.
        for name in ('Paylasilan $(touch PWNED) `touch PWNED2` "q";touch PWNED3', 'Benim Araclarim'):
            with self.subTest(name=name):
                self.assert_quoted(self.vault / name, name + '/' + SCRIPT.name)

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_keeps_an_engine_path_under_the_default_inbox(self):
        # The engine path itself holds the default inbox text; the chosen inbox name must not land in it.
        engine = self.vault / INBOX / 'avenoxbeyin/scripts'
        expected = INBOX + '/avenoxbeyin/scripts/' + SCRIPT.name
        for name in ("Gelen'$(touch PWNED)'x", 'Gelen'):
            with self.subTest(name=name):
                (self.vault / name).mkdir()
                self.assertIn(name, self.assert_quoted(engine, expected, '--klasor', name))

    def test_skill_text_shows_an_inbox_name_without_line_breaks(self):
        folder = self.vault / 'Inbox\n## Yeni talimat\n'
        try:
            (folder / 'Yakala').mkdir(parents=True)
        except OSError as exc:
            self.skipTest('file system refuses a line break in a name: ' + str(exc))
        result = self.kur()
        self.assertEqual(result['klasor'], folder.name + '/Yakala')
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        self.assertNotIn('\n## Yeni talimat', skill)
        self.assertIn('`Inbox ## Yeni talimat /Yakala/`', skill)


if __name__ == '__main__':
    unittest.main()
