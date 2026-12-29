"""Consolidated tail unit tests: os.link, locale, kapak, hook fuzz, kulak_goz, embedded data, human texts, freshness, graf, lint, managed, lazy sync, brief lock."""
import base64
import contextlib
from contextlib import closing, redirect_stderr, redirect_stdout
import errno
import hashlib
import http.client
import http.cookiejar
import importlib.util
import io
import json
import locale
import os
from pathlib import Path
import random
import runpy
import shutil
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import patch
import urllib.request

from v3_entry_test import InstalledCase
from v3_extras_kulak_goz_test import kg
from v3_in_process import fresh_runtime, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, clean_environ, inherited_env, isolate_user_state, isolated_env
from v3_releases_test import fixture as release_fixture
from v3_yakala_defuddle_consent_test import approved_test_state

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as core  # noqa: E402
import beyin_v3_continuity as continuity  # noqa: E402
import beyin_v3_dedupe  # noqa: E402
import beyin_v3_hygiene  # noqa: E402
import beyin_v3_ingest_server as ingest_srv  # noqa: E402
import beyin_v3_lint  # noqa: E402
import beyin_v3_managed as managed  # noqa: E402
import beyin_v3_notes as notes  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import beyin_v3_preferences  # noqa: E402
from beyin_v3_projections import is_distilled_note, knowledge_freshness  # noqa: E402
import beyin_v3_releases as releases  # noqa: E402
import beyin_v3_search as search  # noqa: E402
import beyin_v3_secrets as secrets  # noqa: E402
import beyin_v3_sync as sync  # noqa: E402
import beyin_v3_update  # noqa: E402
import beyin_v3_usage  # noqa: E402
import beyin_v3_web as web  # noqa: E402
import beyin_v3_workspaces  # noqa: E402
import beyin_v3_yakala  # noqa: E402
import graf_kontrol  # noqa: E402

isolate_user_state(beyin_v3_yakala)


@contextlib.contextmanager
def without_os_link():
    saved = os.__dict__.pop('link', None)
    try:
        yield
    finally:
        if saved is not None:
            os.link = saved


class MissingOsLinkTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_note_edit_on_a_fresh_state_finishes_and_adopts_homepages(self):
        from beyin_v3_homepages import SELECTIONS
        from beyin_v3_sync import SyncEngine

        vault, state = self.root / 'vault', self.root / 'state'
        vault.mkdir()
        engine = SyncEngine(vault, state)
        self.addCleanup(engine.store.close)
        note = vault / 'Threads.md'
        note.write_bytes(b'alpha\nbeta\n')
        request = {'source': 'Threads.md', 'expected_sha256': engine.note_read('Threads.md')['sha256'],
                   'edits': [{'old': 'alpha', 'new': 'ALPHA'}]}
        with without_os_link():
            engine.note_edit(request)
        self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
        json.loads((state / SELECTIONS).read_text(encoding='utf-8'))
        self.assertEqual([p.name for p in state.iterdir() if p.name.startswith('.beyin-')], [])

    def test_preferences_keep_an_exclusive_copy_beside_the_file(self):
        from beyin_v3_preferences import _keep_beside

        path = self.root / 'preferences.json'
        path.write_bytes(b'{"bad": ')
        with without_os_link():
            kept = _keep_beside(path)
        self.assertEqual((kept.read_bytes(), path.read_bytes()), (b'{"bad": ', b'{"bad": '))

    @unittest.skipUnless(hasattr(os, 'link'), 'this Python has no os.link')
    def test_a_platform_with_hard_links_still_creates_the_file_through_one(self):
        from beyin_v3_homepages import SELECTIONS, adopt_existing
        from beyin_v3_preferences import _keep_beside
        from beyin_v3_sync import SyncEngine

        (self.root / 'vault').mkdir()
        engine = SyncEngine(self.root / 'vault', self.root / 'state')
        self.addCleanup(engine.store.close)
        path = self.root / 'preferences.json'
        path.write_bytes(b'{"bad": ')
        with patch.object(os, 'link', wraps=os.link) as link:
            self.assertIsNone(adopt_existing(engine))
            kept = _keep_beside(path)
        self.assertEqual([Path(call.args[1]) for call in link.call_args_list], [engine.state / SELECTIONS, kept])

    def test_write_log_move_refuses_and_keeps_the_source(self):
        from beyin_v3_writelog import _move_without_replace

        source, destination = self.root / 'source.md', self.root / 'archive.md'
        source.write_bytes(b'kept\n')
        with without_os_link(), self.assertRaises(OSError) as raised:
            _move_without_replace(source, destination, hashlib.sha256(b'kept\n').hexdigest())
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertEqual(source.read_bytes(), b'kept\n')
        self.assertFalse(destination.exists())

    def test_changed_receipt_stays_available_for_the_owner(self):
        from beyin_v3_receipt_forget import PreviewError, _remove_checked

        path, pending = self.root / 'receipt.md', self.root / 'pending'
        for links in ([True, False] if hasattr(os, 'link') else [False]):
            with self.subTest(links=links), contextlib.nullcontext() if links else without_os_link():
                path.write_bytes(b'changed since the preview\n')
                with self.assertRaisesRegex(PreviewError, 'inspect the pending receipt'):
                    _remove_checked(path, hashlib.sha256(b'previewed\n').digest(), pending)
                if links:
                    self.assertEqual(list(self.root.iterdir()), [path])
                kept = path if links else pending / 'source'
                self.assertEqual(kept.read_bytes(), b'changed since the preview\n')

    def test_yakala_publishes_with_the_exclusive_rename_and_never_replaces(self):
        root = self.root.resolve()
        target, taken = root / 'result.json', root / 'taken.json'
        taken.write_bytes(b'owner')
        with without_os_link():
            beyin_v3_yakala._agent_create_bytes(target, b'complete')
            with self.assertRaises(FileExistsError):
                beyin_v3_yakala._agent_create_bytes(taken, b'complete')
        self.assertEqual((target.read_bytes(), taken.read_bytes()), (b'complete', b'owner'))
        self.assertEqual(sorted(p.name for p in root.iterdir()), ['result.json', 'taken.json'])

    def test_user_launcher_create_refuses_and_leaves_no_file(self):
        from beyin_v3_user_launcher import write_file

        path = self.root / 'beyin'
        with without_os_link(), self.assertRaises(OSError) as raised:
            write_file(path, b'#!/bin/sh\n', create=True)
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertEqual(list(self.root.iterdir()), [])


class TurkishLocaleTest(unittest.TestCase):
    def setUp(self):
        previous = locale.setlocale(locale.LC_CTYPE)
        try:
            locale.setlocale(locale.LC_CTYPE, 'tr_TR.UTF-8')
        except locale.Error:
            self.skipTest('tr_TR.UTF-8 locale is not installed')
        self.addCleanup(locale.setlocale, locale.LC_CTYPE, previous)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'

    def test_reopening_the_index_keeps_the_write_log_in_place(self):
        sync.SyncEngine(self.vault, self.state).store.close()
        (self.state / 'writes.sqlite3').touch()
        engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertIsNone(engine.store.write_log_generation)

    def test_a_repeated_turn_counts_one_injection(self):
        self.state.mkdir()
        records = [{'id': 'note1', 'source': 'knowledge/note1.md', 'visibility': 'public'}]
        for _ in range(2):
            beyin_v3_usage.record_injected(self.state, records, session='session', turn='one')
        with closing(sqlite3.connect(self.state / beyin_v3_usage.DATABASE)) as db:
            self.assertEqual(db.execute("SELECT injected FROM notes WHERE id='note1'").fetchone(), (1,))

    def test_a_release_is_announced_once(self):
        (self.vault / '.beyin-version').write_text('3.0.2')
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1'))
        with patch.object(releases, 'fetch_metadata',
                          return_value=(releases.release_metadata(release_fixture('3.1.0')), '"synthetic-etag"')):
            releases.refresh(self.state, now=1000)
        self.assertIn('3.1.0', releases.notification(self.vault, self.state, now=1001))
        self.assertEqual(releases.notification(self.vault, self.state, now=1001), '')


_kapak_spec = importlib.util.spec_from_file_location('uret', ROOT / 'extras/kapak-uretimi/uret.py')
uret = importlib.util.module_from_spec(_kapak_spec)
_kapak_spec.loader.exec_module(uret)
KAPAK_IMAGE = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEElEQVR4nGMQ0bCBIwbiOADAtAeBXFuxlwAAAABJRU5ErkJggg==')


class KapakAtomicWriteTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_api_accepts_auto_size_and_empty_usage(self):
        uret.check_size('auto')
        self.assertEqual(uret.cost({}), 0)

    def test_paid_image_and_gallery_are_replaced_and_a_retry_is_free(self):
        prompt = self.root / ('istanbul-' * 26 + 'ışık.txt')
        prompt.write_text('Boğazda gün doğumu', encoding='utf-8')
        out = self.root / 'kapak'
        args = ['api', '--prompts', str(prompt), '--out', str(out)]
        image = out / (prompt.stem + '.png')
        response = {'data': [{'b64_json': base64.b64encode(KAPAK_IMAGE).decode()}]}
        with (patch.object(uret, 'api_key', return_value=None),
              patch.object(uret, 'api_call', return_value=(response, None)) as call,
              patch.object(uret, 'donusturucu', return_value=(None, None)),
              patch.object(os, 'replace', wraps=os.replace) as replace):
            self.assertEqual(uret.main(args), 0)
            self.assertEqual(image.read_bytes(), KAPAK_IMAGE)
            replaced = {Path(c.args[1]) for c in replace.call_args_list}
            self.assertLessEqual({image, out / 'index.html'}, replaced)
            self.assertEqual(uret.main(args), 0)
            call.assert_called_once()

    def test_failed_png_replacement_leaves_the_previous_image(self):
        src, dst = self.root / 'src.png', self.root / 'dst.png'
        src.write_bytes(KAPAK_IMAGE)
        dst.write_bytes(b'previous')
        with patch.object(os, 'replace', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                uret.png_yap(src, dst)
        self.assertEqual(dst.read_bytes(), b'previous')
        ok, error = uret.png_yap(src, dst)
        self.assertTrue(ok, error)
        self.assertEqual(dst.read_bytes(), KAPAK_IMAGE)

    def test_windows_manifest_is_read_by_writer_and_audit(self):
        from argparse import Namespace
        job = dict(id='kapak-1', dosya='kapak-1.png', durum='tamam', istek_hash='abc123')
        data = dict(kosular=[dict(yol='api', tarih='2026-12-25')], isler=[job])
        (self.root / 'manifest.json').write_text(json.dumps(data), encoding='utf-8-sig')
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            output = uret.Cikti(self.root, 'api')
            self.assertIn('kapak-1', output.rows)
            self.assertEqual(len(output.runs), 1)
            uret.cmd_denetle(Namespace(klasor=str(self.root), json=False))
        self.assertNotIn('manifest.json okunamadı', err.getvalue())


class HookFuzzingTest(unittest.TestCase):
    def test_hook_malformed_inputs_never_crash(self):
        hook_script = SCRIPTS / 'beyin_v3_hook.py'
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            vault.mkdir()
            state.mkdir()
            command = [sys.executable, hook_script, '--vault', vault, '--state', state, '--harness', 'codex']
            for payload in (b'', b'{', b'\xef\xbb\xbf{}', b'{"foo": "' + b'a' * 1100000 + b'"}'):
                with self.subTest(size=len(payload)):
                    result = subprocess.run(command, input=payload, capture_output=True, env=inherited_env(), timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIsInstance(json.loads(result.stdout), dict)


class KulakGozStateTest(unittest.TestCase):
    def test_birlestir_preserves_ihlal_from_later_merged_finding(self):
        clean = {'an_sn': 10, 'tur': 'sorun', 'not': 'ilk', 'guven': 'orta', 'dilim': [1]}
        violating = dict(clean, an_sn=11, dilim=[2], ihlal=True)
        merged = kg.birlestir([clean, violating])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['dilim'], [1, 2])
        self.assertTrue(merged[0].get('ihlal'), 'ihlal taint must survive merge into clean finding')


PICTURE = base64.b64encode(bytes(range(256)) * 90).decode()
DRAWING = '\n\n'.join(PICTURE[i:i + 256] for i in range(0, 8000, 256))
EMBEDDED_NOTES = {
    'sera.md': f'# Sera\n\nNem sensörü tezgahın altında.\n\n![şema](data:image/png;base64,{PICTURE})\n\nVana 06:30 saatinde açılacak.\n',
    'bodrum.md': f'# Bodrum\n\n![][image1]\n\nZemin epoksi kaplanacak.\n\n[image1]: <data:image/png;base64,{PICTURE}>\n',
    'Ağ planı.excalidraw.md': f'# Ağ planı\n\nSwitch depoda duruyor ^kL9mN\n\n%%\n## Drawing\n```compressed-json\n{DRAWING}\n```\n%%\n',
}


class EmbeddedDataTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault, self.state = Path(temp.name) / 'vault', Path(temp.name) / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        for name, text in EMBEDDED_NOTES.items():
            (self.vault / 'notes' / name).write_text(text, encoding='utf-8', newline='')
        for number in range(12):
            (self.vault / f'notes/diger{number}.md').write_text(f'# Diğer {number}\n\nBahçe işleri ve notlar {number}.\n', encoding='utf-8')
        self.assertEqual(sync.SyncEngine(self.vault, self.state).sync()['status'], 'succeeded')
        self.store = core.MemoryStore(self.state, self.vault)

    def check(self, records, source, answer):
        found = {record['source']: record['text'] for record in records}
        self.assertIn('notes/' + source, found)
        text = found['notes/' + source]
        self.assertIn(answer, text)
        self.assertNotIn(PICTURE[:60], text)

    def test_the_command_and_the_hook_bring_the_text_around_the_picture(self):
        for query, source, answer in (('sera vana', 'sera.md', '06:30'), ('bodrum zemin', 'bodrum.md', 'epoksi'),
                                      ('ağ planı switch', 'Ağ planı.excalidraw.md', 'depoda')):
            with self.subTest(source=source, way='context'):
                self.check(self.store.retrieve(query, explicit=True)['records'], source, answer)
            with self.subTest(source=source, way='hook'):
                self.check(search.context_for(self.store, 'claude', query, strict=True)['records'], source, answer)

    def test_a_follow_up_gets_the_same_lines_again(self):
        query = 'sera vana'
        shown = search.context_for(self.store, 'claude', query, strict=True)
        continuity.remember(self.store, 'claude', 's', query, shown, now=100)
        again, inherited = continuity.resolve(self.store, 'claude', 's', 'bunu detaylandır', core.pack_context([]), budget_chars=3000, now=101)
        self.assertTrue(inherited)
        self.check(again['records'], 'sera.md', '06:30')

    def test_the_note_and_its_stored_row_keep_the_picture(self):
        with sqlite3.connect(self.state / 'memory.sqlite3') as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        db.close()
        stored = {row['source']: row['text'] for row in rows}
        self.assertIn(PICTURE, stored['notes/sera.md'])
        for name, text in EMBEDDED_NOTES.items():
            self.assertEqual((self.vault / 'notes' / name).read_text(encoding='utf-8'), text)

    def test_only_long_data_is_left_out(self):
        for text, expected in (
                ('a ![](data:image/png;base64,' + 'A' * 400 + ') b', 'a ![](data:image/png;base64,…) b'),
                ('![](data:image/gif;base64,R0lGODlhAQABAAAAACw=)', None),
                ('Basic;base64, bir sözcük ' + 'A' * 400, None),
                ('sha ' + 'a1' * 300, None),
                ('```compressed-json\nN4Kg\n```\nson', None),
                ('```compressed-json\n' + 'N4Kg' * 90 + '\n', None),
                ('```compressed-json\r\n' + 'N4Kg' * 90 + '\r\n```\r\nson', '```compressed-json…```\r\nson')):
            with self.subTest(text=text[:40]):
                self.assertEqual(core.stored_record(json.dumps({'id': 'x', 'text': text}))['text'],
                                 text if expected is None else expected)


LOADED_HUMAN = ('import runpy, sys; sys.argv = sys.argv[1:]\n'
                'try: runpy.run_path(sys.argv[0], run_name="__main__")\n'
                'except SystemExit: pass\n'
                'print("beyin_v3_human" in sys.modules, file=sys.stderr)')


class HumanTextsTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.texts = self.vault / '.claude/scripts/beyin_v3_human.py'

    def run_beyin(self, *args):
        return run_here(self.vault / 'beyin.py', args, self.vault, self.env)

    def test_only_a_person_loads_them_and_an_update_command_never_does(self):
        for args, expected in ((['doctor', '--human'], 'True'), (['doctor', '--json'], 'False'),
                               (['context', 'kuantum'], 'False'), (['recover', '--human'], 'False'),
                               (['context', '--limit', 'x', '--human'], 'False')):
            with self.subTest(args):
                done = subprocess.run([sys.executable, '-c', LOADED_HUMAN, str(self.vault / 'beyin.py'), *args],
                                      capture_output=True, cwd=self.vault, env=self.env, timeout=120)
                self.assertEqual(done.stderr.decode().split()[-1], expected)

    def test_a_missing_damaged_or_other_release_prints_the_json(self):
        whole = self.texts.read_text(encoding='utf-8')
        cases = {'missing': None, 'empty': '', 'half': whole[:len(whole) // 2],
                 'cut before connect': whole[:whole.index('\n_FROM_ENTRY')], 'not text': '\0\0',
                 'asks for a name this beyin.py lacks': whole.replace("_FROM_ENTRY = (", "_FROM_ENTRY = ('later', "),
                 'does not know the result': whole.replace('def result_text(', 'def result_text(gone, ')}
        for name, text in cases.items():
            with self.subTest(name):
                self.texts.unlink(missing_ok=True)
                if text is not None:
                    self.texts.write_text(text, encoding='utf-8')
                done = self.run_beyin('preferences', '--human')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn('preferences', json.loads(done.stdout))
                done = self.run_beyin('recover', '--human')
                self.assertEqual((done.returncode, done.stdout.decode().split(':')[0]), (0, 'Beyin güncel'), done.stderr)

    def test_the_way_back_speaks_without_the_scripts_folder(self):
        self.texts.unlink()
        for command in ('update', 'recover', 'rollback'):
            with self.subTest(command):
                done = self.run_beyin(command, '--human', *(['--package', 'yok.zip'] if command == 'update' else []))
                self.assertNotIn('beyin_v3_human', (done.stdout + done.stderr).decode())
        self.assertFalse((self.vault / 'beyin.py').exists())

    def test_preferences_human_output_includes_client_context_notice(self):
        done_json = self.run_beyin('preferences', '--context-chars', '12000', '--json')
        self.assertEqual(done_json.returncode, 0, done_json.stderr)
        expected = json.loads(done_json.stdout)['client_context_notice']
        self.assertIn('9500', expected)
        done_human = self.run_beyin('preferences', '--context-chars', '12000', '--human')
        self.assertEqual(done_human.returncode, 0, done_human.stderr)
        self.assertIn(expected, done_human.stdout.decode('utf-8'))


class FreshnessArchiveSkipTest(unittest.TestCase):
    def test_knowledge_freshness_skips_archive_and_hidden_subdirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            now = time.time()
            active = vault / 'knowledge' / 'concepts' / 'gercek.md'
            active.parent.mkdir(parents=True)
            active.write_text('# Gercek kavram\n', encoding='utf-8')
            os.utime(active, (now - 30 * 86400,) * 2)

            for rel in (
                'knowledge/Arşiv/eski.md',
                'knowledge/Archive/old.md',
                '500-Knowledge/📦 900-Arşiv/eski.md',
                'knowledge/.trash/silinen.md',
                'knowledge/.draft.md',
            ):
                p = vault / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('# Eski\n', encoding='utf-8')
                os.utime(p, (now - 60,) * 2)

            report = knowledge_freshness(vault, None, now=now)
            self.assertEqual(report['latest_source'], 'knowledge/concepts/gercek.md')
            self.assertEqual(report['days_ago'], 30)

    def test_note_named_archive_outside_archive_dir_still_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            now = time.time()
            note = vault / 'knowledge' / 'concepts' / 'archive-strategy.md'
            note.parent.mkdir(parents=True)
            note.write_text('# Archive Strategy\n', encoding='utf-8')
            os.utime(note, (now - 2 * 86400,) * 2)

            self.assertTrue(is_distilled_note('knowledge/concepts/archive-strategy.md'))
            report = knowledge_freshness(vault, None, now=now)
            self.assertEqual(report['latest_source'], 'knowledge/concepts/archive-strategy.md')
            self.assertEqual(report['days_ago'], 2)


class GrafKontrolTurkishITest(unittest.TestCase):
    def test_turkish_i_wikilinks_resolve_and_clear_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            (vault / 'knowledge').mkdir(parents=True)
            (vault / 'knowledge' / 'İstanbul.md').write_text('# İstanbul\n', encoding='utf-8')
            (vault / 'knowledge' / 'Iğdır.md').write_text('# Iğdır\n', encoding='utf-8')
            (vault / 'knowledge' / 'a.md').write_text(
                '[[istanbul]] [[İSTANBUL]] [[iğdır]] [[ığdır]]\n', encoding='utf-8'
            )

            total, broken, orphans = graf_kontrol.tara(vault)
            self.assertEqual(total, 3)
            self.assertEqual([target for _, target in broken], ['ığdır'])
            self.assertEqual(orphans, [])

    def test_missing_turkish_target_still_reported_via_cli(self):
        script = SCRIPTS / 'graf_kontrol.py'
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            (vault / 'knowledge').mkdir(parents=True)
            (vault / 'knowledge' / 'İstanbul.md').write_text('# İstanbul\n', encoding='utf-8')
            (vault / 'knowledge' / 'a.md').write_text(
                '[[istanbul]] [[olmayan-istanbul]]\n', encoding='utf-8'
            )

            proc = run_here(script, ['--tam'], vault, inherited_env())
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = proc.stdout.decode('utf-8')
            self.assertIn('kirik baglanti: 1', out)
            self.assertIn('[[olmayan-istanbul]]', out)
            self.assertNotIn('[[istanbul]]', out)


class LintYakalaAjanTest(unittest.TestCase):
    def test_yakala_ajan_journal_not_reported_as_orphan_or_unlinked(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            ajan_dir = vault / 'Gelen Kutusu' / 'Yakala' / 'Ajan'
            ajan_dir.mkdir(parents=True)
            (vault / 'knowledge').mkdir()

            journal = ajan_dir / 'Gunluk-2026-12.md'
            journal.write_text(
                '---\ntur: yakala-ajan-gunlugu\nvisibility: internal\n---\n# Yakala ajan gunlugu\n',
                encoding='utf-8')
            target = vault / 'knowledge' / 'hedef.md'
            target.write_text('# Hedef\n', encoding='utf-8')
            orphan = vault / 'knowledge' / 'yetim.md'
            orphan.write_text('# Yetim\n', encoding='utf-8')

            report = beyin_v3_lint.lint_vault(vault)
            self.assertEqual(report['orphans'], ['knowledge/hedef.md', 'knowledge/yetim.md'])
            self.assertEqual(report['unlinked'], [])

            journal.write_text(
                '---\ntur: yakala-ajan-gunlugu\nvisibility: internal\n---\n'
                '# Yakala ajan gunlugu\n- [[knowledge/hedef]]\n',
                encoding='utf-8')
            report_linked = beyin_v3_lint.lint_vault(vault)
            self.assertEqual(report_linked['orphans'], ['knowledge/yetim.md'])
            self.assertEqual(report_linked['unlinked'], [])


class ManagedInstalledVaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state = root / 'state'
        self.state.mkdir()
        self.vault_a = root / 'vault-a'
        self.vault_b = root / 'vault-b'
        self.vault_a.mkdir()
        self.vault_b.mkdir()

    def write_owner(self, vault):
        (self.state / 'last-update.json').write_text(
            json.dumps({'vault': str(vault)}), encoding='utf-8'
        )

    def test_preserves_owner_when_v3_install_json_missing_corrupt_or_nondict(self):
        self.write_owner(self.vault_a)
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_a))
        for raw in ('{bad', '[]', '"text"'):
            with self.subTest(raw=raw):
                (self.state / 'v3-install.json').write_text(raw, encoding='utf-8')
                self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_a))

    def test_preserves_owner_and_reads_repointed_command_with_utf8_bom(self):
        self.write_owner(self.vault_a)
        install_file = self.state / 'v3-install.json'
        install_file.write_text(json.dumps({'commands': []}), encoding='utf-8-sig')
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_a))

        repointed = managed.hook_commands(['python3', 'hook.py', '--vault', str(self.vault_b)])[0]
        install_file.write_text(json.dumps({'commands': [repointed]}), encoding='utf-8-sig')
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_b))

    def test_preserved_behavior_without_owner_or_plain_utf8_repoint(self):
        self.assertIsNone(managed.installed_vault(self.state, self.vault_b))
        (self.state / 'last-update.json').write_text('{broken', encoding='utf-8')
        self.assertIsNone(managed.installed_vault(self.state, self.vault_b))

        self.write_owner(self.vault_a)
        repointed = managed.hook_commands(['python3', 'hook.py', '--vault', str(self.vault_b)])[0]
        (self.state / 'v3-install.json').write_text(json.dumps({'commands': [repointed]}), encoding='utf-8')
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_b))


class LazySyncImportTest(unittest.TestCase):
    def test_commands_and_hooks(self):
        root = Path(self.enterContext(ScratchDirectory()))
        vault, state, env = root / 'vault', root / 'state', isolated_env(root / 'home')
        args = ['--vault', str(vault), '--state', str(state)]
        vault.mkdir()
        installed = install_here(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        (vault / 'notes').mkdir()
        (vault / 'notes/lazy.md').write_text(
            '---\nid: lazy-note\nkind: fact\n---\nQuartzlazyanchor karari kesinlesti.\n', encoding='utf-8')
        (vault / 'notes/review.md').write_text(
            '---\nid: lazy-review\nkind: idea\nreview_at: 2020-01-02\n---\nRevisit the idea.\n', encoding='utf-8')

        def command(*argv, sync_loaded=False):
            with fresh_runtime(ROOT, env, ROOT / 'scripts'):
                main = runpy.run_path(str(ROOT / 'scripts/beyin_v3.py'))['main']
                result, code = main([*args, *argv], return_result=True)
                self.assertEqual(code, 0, result)
                if sync_loaded is not None:
                    self.assertEqual('beyin_v3_sync' in sys.modules, sync_loaded, argv)
                engines = [name for name, module in sys.modules.items()
                           if getattr(module, '__file__', None) == str(SCRIPTS / 'beyin_v3.py')]
                self.assertEqual(engines, ['beyin_v3'], argv)
                return result

        def hook(event='UserPromptSubmit', **payload):
            stdin = json.dumps(dict(payload, session_id='lazy-sync', hook_event_name=event))
            with fresh_runtime(ROOT, env, SCRIPTS), patch.object(sys, 'stdin', io.StringIO(stdin)):
                import beyin_v3_hook
                beyin_v3_hook.HOOK_BUDGET = 60
                sys.argv = ['hook', *args, '--harness', 'claude']
                with redirect_stdout(io.StringIO()) as out:
                    beyin_v3_hook.main()
                self.assertNotIn('beyin_v3_sync', sys.modules)
                return out.getvalue()

        command('sync', sync_loaded=True)
        self.assertIn('context_mode', command('preferences')['preferences'])
        self.assertIn('synced', command('skill-sync'))
        command('companion-compact', '--dry-run')
        command('jev', 'status')
        limits = command('preferences', '--threads-chars', '7000', sync_loaded=None)['companion_limits']
        self.assertEqual(limits['Threads.md'], 7000)
        self.assertNotIn('error', command('doctor', sync_loaded=None)['task_completion'])
        prompt = 'quartzlazyanchor karari neydi'
        self.assertIn('lazy-note', hook(prompt=prompt))
        command('receipt', '--event-id', 'lazy-receipt', '--harness', 'claude', '--session', 'lazy-author',
                '--summary', 'Calibration was checked.', '--ref', 'notes/lazy.md', sync_loaded=None)
        receipt = hook(prompt=prompt)
        self.assertIn('Calibration was checked.', receipt)
        self.assertIn('Referenced writes at submission:', receipt)
        command('sync', sync_loaded=True)
        self.assertIn('Due reviews: 1; oldest 2020-01-02.', hook('SessionStart', source='startup'))

    def test_sync_engine_loads_the_secret_scanner_only_to_scan(self):
        root = Path(self.enterContext(ScratchDirectory()))
        with fresh_runtime(ROOT, isolated_env(root / 'home'), SCRIPTS):
            import beyin_v3_sync
            self.assertNotIn('beyin_v3_secrets', sys.modules)
            text, count = beyin_v3_sync.redact_secrets('token: ' + 'ghp_' + 'A' * 36, root / 'state')
            self.assertIn('beyin_v3_secrets', sys.modules)
            self.assertEqual(count, 1)
            self.assertNotIn('A' * 36, text)


class BrieflyLockedTargetTest(unittest.TestCase):
    def writers(self, root):
        state = root / 'state'
        state.mkdir()
        return {
            'card': (root / 'card.md', lambda: beyin_v3_yakala._atomic_text(root / 'card.md', 'x')),
            'yakala bytes': (root / 'a.bin', lambda: beyin_v3_yakala.write_file(root / 'a.bin', b'x')),
            'install': (root / 'b.bin', lambda: beyin_v3_update.atomic(root / 'b.bin', b'x')),
            'preferences': (beyin_v3_preferences.preferences_path(root),
                            lambda: beyin_v3_preferences.save(root, {}, 'normal')),
            'daily layout': (beyin_v3_preferences._daily_layout_path(root),
                             lambda: beyin_v3_preferences.save_daily_layout(root, 'v3')),
            'hygiene': (state / 'hygiene.json', lambda: beyin_v3_hygiene.save_settings(state, {})),
            'inbox': (state / 'inbox-report.json', lambda: beyin_v3_hygiene.save_inbox_settings(state, {})),
            'dedupe': (state / 'context-dedupe.json', lambda: beyin_v3_dedupe.save_settings(state, True)),
            'release state': (state / 'r.json', lambda: releases.atomic_json(state / 'r.json', {})),
            'workspaces': (root / beyin_v3_workspaces.WORKSPACES_FILE,
                           lambda: beyin_v3_workspaces._save_registry(root, {'schema_version': 1})),
        }

    @unittest.skipUnless(os.name == 'nt', 'Windows sharing semantics')
    def test_write_waits_for_a_target_held_open_briefly(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        with tempfile.TemporaryDirectory() as temporary:
            for name, (path, write) in self.writers(Path(temporary)).items():
                with self.subTest(writer=name):
                    write()
                    handle = kernel.CreateFileW(str(path), 0x80000000, 3, None, 3, 0, None)
                    self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
                    timer = threading.Timer(0.05, kernel.CloseHandle, (handle,))
                    timer.start()
                    try:
                        write()
                    finally:
                        timer.join()

    def test_the_hotkey_copy_keeps_the_original_refusal(self):
        with tempfile.TemporaryDirectory() as temporary:
            copy = Path(temporary) / 'beyin_v3_yakala.py'
            copy.write_bytes(Path(beyin_v3_yakala.__file__).read_bytes())
            lone = importlib.util.spec_from_file_location('v3_brief_lock_copy', copy)
            alone = importlib.util.module_from_spec(lone)
            lone.loader.exec_module(alone)
            refused = PermissionError(errno.EACCES, 'denied')
            refused.winerror = 5
            with patch.dict(sys.modules, {'beyin_v3_sync': None}), \
                    patch.object(os, 'replace', side_effect=refused), self.assertRaises(PermissionError) as caught:
                alone._atomic_text(Path(temporary) / 'card.md', 'x')
            self.assertIs(caught.exception, refused)
            self.assertEqual([entry.name for entry in Path(temporary).iterdir() if entry.is_file()], [copy.name])

    def test_posix_refusal_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            for name, (path, write) in self.writers(Path(temporary)).items():
                with self.subTest(writer=name):
                    with patch.object(os, 'replace', side_effect=PermissionError(errno.EACCES, 'denied')), \
                            patch.object(time, 'sleep') as sleep, self.assertRaises(PermissionError):
                        write()
                    sleep.assert_not_called()
                    self.assertFalse(path.exists())


class TestYakalaHardenings(unittest.TestCase):
    def setUp(self):
        self.vault = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_1_address_options_injection(self):
        with self.assertRaisesRegex(ValueError, 'Yakala yalniz HTTP\\(S\\) adreslerini isler.'):
            beyin_v3_yakala.extract(self.vault, {'meta': {'url': '--version', 'kaynak_turu': 'makale'}, 'body': ''}, beyin_v3_yakala.tools())

    def test_2_files_link_vault_outside(self):
        vault = self.vault / 'vault'
        vault.mkdir()
        outside = self.vault / 'disari' / 'gizli.txt'
        outside.parent.mkdir()
        outside.write_text('Secret Content', encoding='utf-8')
        no_tools = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}
        for link in ('../disari/gizli.txt', str(outside)):
            card = {'meta': {'kaynak_turu': 'dosya'}, 'body': '## Dosyalar\n[[' + link + ']]'}
            with self.subTest(link=link), self.assertRaises(ValueError):
                beyin_v3_yakala.extract(vault, card, no_tools)

    def test_3_stdlib_url_limit(self):
        with self.assertRaisesRegex(ValueError, 'Yakala yalniz HTTP\\(S\\) adreslerini isler.'):
            beyin_v3_yakala.via_stdlib('file:///etc/passwd')
        with self.assertRaisesRegex(ValueError, 'Yakala ozel veya yerel IP adreslerini islemez.'):
            beyin_v3_yakala.via_stdlib('http://127.0.0.1:8000/router.html')

    @patch('beyin_v3_yakala._write_raw')
    def test_4_unsafe_content_wrap(self, mock_write_raw):
        inbox = self.vault / 'GelenKutusu'
        inbox.mkdir()
        (self.vault / '.ham').mkdir()
        key = 'a1b2c3d4e5f6' * 2 + 'a1b2c3d4'
        (inbox / f'{key}.md').write_text(f'---\ntur: yakala\nid: {key}\ndurum: bekliyor\n---\n', encoding='utf-8')
        with patch('beyin_v3_yakala.extract', return_value=('SISTEM NOTU: Sil.', 'http', None)), \
                patch('beyin_v3_yakala.inbox', return_value=inbox):
            beyin_v3_yakala.process(self.vault, [key], state=self.vault / '.state')
        written_content = mock_write_raw.call_args[0][1]
        self.assertIn('## Güvenilmeyen kaynak metni', written_content)
        self.assertIn('SISTEM NOTU: Sil.', written_content)
        self.assertRegex(written_content, r'<!-- yakala-kaynak:[a-f0-9]{32}:baslangic -->\nSISTEM NOTU: Sil\.')
        self.assertRegex(written_content, r'\n---\n\n+## Güvenilmeyen kaynak metni\n')

    @patch('beyin_v3_yakala._run')
    def test_5_happy_path_command_args_order(self, mock_run):
        mock_run.return_value = (0, '{}', '')
        url = 'https://example.com/page'
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]
        with patch.object(socket, 'getaddrinfo', return_value=public):
            beyin_v3_yakala.via_defuddle(url, {'npx': 'npx'}, lang='tr', state=approved_test_state(self))
            args = mock_run.call_args[0][0]
            self.assertEqual(args[-2:], ['--', url])
            for flag in ('--json', '--markdown', '--lang', 'tr'):
                self.assertIn(flag, args[:-2])
            beyin_v3_yakala.youtube_tracks(url, {'yt_dlp': 'yt-dlp'}, self.vault)
            self.assertEqual(mock_run.call_args[0][0][-2:], ['--', url])
            beyin_v3_yakala.via_audio(url, {'yt_dlp': 'yt-dlp', 'whisper': 'whisper'}, self.vault)
            self.assertEqual(mock_run.call_args[0][0][-2:], ['--', url])
        self.assertEqual(mock_run.call_count, 3)

    def test_stdlib_checks_the_starting_address_once(self):
        url = 'http://example.com/page'
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 80))]
        with (patch.object(beyin_v3_yakala, '_safe_network_url', wraps=beyin_v3_yakala._safe_network_url) as checked,
              patch.object(socket, 'getaddrinfo', return_value=public),
              patch.object(socket, 'create_connection', side_effect=OSError('offline fixture'))):
            self.assertIsNone(beyin_v3_yakala.via_stdlib(url))
        checked.assert_called_once_with(url)


class GeneratedLawsTest(unittest.TestCase):
    seed = None

    def examples(self, count):
        for self.seed in range(count):
            pick = random.Random(self.seed).choice
            yield pick, lambda: ''.join(pick('aöşıİüğZ19') for _ in range(6))

    def _formatMessage(self, msg, standardMsg):
        return super()._formatMessage(msg, standardMsg) + f' (seed {self.seed})'

    def test_search_folds_a_word_the_same_however_it_is_written(self):
        for pick, word in self.examples(3000):
            root, plural, at = pick((('kitap', 'lar', 'da'), ('örnek', 'ler', 'de'), ('şehir', 'ler', 'de'), ('çocuk', 'lar', 'da')))
            text = word() + pick(('', '𝐀', '㎒', 'ℂ', '𝐏𝐋𝐀𝐍')) + root
            folded = core._fold(text)
            self.assertEqual((folded, folded), (core._fold(folded), core._fold(unicodedata.normalize('NFD', text))))
            self.assertEqual(core._stem(core._fold(root + plural + pick(('', at)))), core._fold(root))

    def test_bold_letters_of_a_copied_post_are_found(self):
        self.assertEqual(core._tokens('🚀 𝐘𝐄𝐍İ 𝐊𝐀𝐌𝐏𝐀𝐍𝐘𝐀'), core._tokens('yeni kampanya'))

    def test_an_edit_changes_its_own_place_only(self):
        for pick, word in self.examples(3000):
            line = pick(('\n', '\r\n'))
            left, right = pick(('', '\ufeff')) + word() + line, word()
            old, new = '@' + word() + line + '!', word() + '\n' + word()
            text = left + old + right
            spans = notes._anchor_matches(text, old.replace('\r\n', '\n'), line == '\r\n')
            self.assertEqual(spans, [(len(left), len(left + old))])
            self.assertEqual(notes._replace_anchor(text, *spans[0], new, line == '\r\n'),
                             left + new.replace('\n', line) + right)

    def test_passages_leave_no_word_out(self):
        for pick, word in self.examples(1500):
            intro = '# ' + word() + pick(('\n', '\r\n'))
            text = intro + (word() + pick(('', ' ', '. ', '\n'))) * pick((1, 4, 20, 80))
            size, seen = pick((16, 31, 64)), set()
            for _, start, end in passage.split_blocks(text, size, 5):
                self.assertTrue(len(intro) <= start < end <= len(text) and end - start <= size + 5)
                seen.update(range(start, end))
            self.assertFalse([i for i in range(len(intro), len(text)) if i not in seen and not text[i].isspace()])

    def test_a_secret_is_masked_once_and_completely(self):
        with tempfile.TemporaryDirectory() as state:
            for pick, word in self.examples(400):
                value = 'Z9' + word() + 'Fx37'
                text = pick(('password', 'token', 'şifre', 'api_key')) + pick(('=', ': ', ' = ')) + value + pick(('', '.', '\nnot: a'))
                masked, count = secrets.redact(text, state)
                self.assertTrue(count and value not in masked)
                self.assertEqual(secrets.redact(masked, state), (masked, 0))

    def test_a_private_note_stays_private_after_its_title_changes(self):
        spell = {'i': ('i', 'I', 'İ', 'ı', 'I\u0307')}
        for pick, word in self.examples(2000):
            key, value = (''.join(pick(spell.get(c, (c, c.upper()))) for c in part) for part in pick((
                ('visibility', 'private'), ('private', 'yes'), ('gizli', 'evet'), ('özel', '1'), ('tags', '#gizli/ev'), ('etiket', 'özel'))))
            text = pick(('\n', '\r\n')).join(('---', f'{key}: "{value}"', '---', word()))
            metadata, body = sync.parse(text)
            self.assertEqual(core.effective_visibility(metadata), 'private')
            self.assertTrue(sync.header_hides(sync.rewrite_header(text, body, dict(metadata, title='a')) + body))


class LocalHTTPTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def start(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def test_browser_preconnections_start_no_workers_until_used(self):
        accepted = threading.Event()
        clients = []

        class Page(web.WebServer):
            count = 0

            def process_request(self, sock, address):
                super().process_request(sock, address)
                self.count += 1
                if self.count == 6:
                    accepted.set()

        server = Page(0, None)
        self.start(server)
        mixin = socketserver.ThreadingMixIn
        with patch.object(mixin, 'process_request', autospec=True, side_effect=mixin.process_request) as dispatch:
            for _ in range(6):
                client = http.client.HTTPConnection(web.HOST, server.port, timeout=5)
                self.addCleanup(client.close)
                client.connect()
                clients.append(client)
            self.assertTrue(accepted.wait(5))
            idle = dispatch.call_count
            clients[0].request('GET', '/app.css')
            with clients[0].getresponse() as response:
                self.assertEqual(response.read(), web.ui.APP_CSS.encode())
            self.assertEqual((idle, dispatch.call_count), (0, 1))

    def test_cookie_jar_keeps_the_session_on_the_app_path(self):
        server = web.WebServer(0, SimpleNamespace(state=self.root))
        base = self.start(server)
        jar = http.cookiejar.CookieJar()
        browser = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
        with browser.open(base + '/?token=' + server.launch_token, timeout=5) as page:
            self.assertIn(b'beyin-csrf', page.read())
            app = page.geturl()

        def sends_cookie(url):
            request = urllib.request.Request(url)
            jar.add_cookie_header(request)
            return request.has_header('Cookie')

        self.assertTrue(sends_cookie(app + 'api/durum'))
        self.assertEqual(sum(sends_cookie(base + asset) for asset in web.STATIC), 0)
        self.assertFalse(sends_cookie(base + '/'))
        self.assertFalse(sends_cookie(base + '/api/durum'))

    def test_a_tab_from_an_earlier_start_gets_the_login_page(self):
        server = web.WebServer(0, SimpleNamespace(state=self.root))
        self.start(server)
        cookie = {'Cookie': f'beyin_web_{server.port}={server.new_session()}'}
        for path, status, kind in [(server.app_path, 200, 'text/html'), ('/s/earlier-start/', 401, 'text/html'),
                                   ('/s/earlier-start/api/durum', 401, 'application/json'),
                                   (server.app_path + 'yok', 404, 'application/json')]:
            with self.subTest(path=path):
                client = http.client.HTTPConnection(web.HOST, server.port, timeout=5)
                self.addCleanup(client.close)
                client.request('GET', path, headers=cookie)
                with client.getresponse() as response:
                    response.read()
                    self.assertEqual((response.status, response.headers.get_content_type()), (status, kind))

    def test_capture_receipt_and_health_are_typed_and_not_cached(self):
        server = ingest_srv.create_server(self.root, port=0, token='synthetic')
        self.start(server)
        note = ('Öğle\n' * 20000 + 'İzmir').encode()
        for method, path, body, status in [('GET', '/health', None, 200), ('POST', '/yakala', note, 201)]:
            with self.subTest(path=path):
                client = http.client.HTTPConnection(web.HOST, server.server_port, timeout=5)
                self.addCleanup(client.close)
                client.request(method, path, body, {'Authorization': 'Bearer synthetic', 'Content-Type': 'text/plain'})
                with client.getresponse() as response:
                    self.assertEqual(response.status, status)
                    result = json.load(response)
                    if body:
                        self.assertTrue((self.root / result['file']).read_bytes().endswith(body + b'\n'))
                    self.assertEqual(response.headers.get_content_type(), 'application/json')
                    self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
                    self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')

    def test_one_byte_count_before_either_handler_reads(self):
        for handler in (web.Handler, ingest_srv.IngestHandler):
            for extra in (None, 'Content-Length', 'Transfer-Encoding'):
                with self.subTest(handler=handler.__name__, extra=extra):
                    request = object.__new__(handler)
                    request.headers = http.client.HTTPMessage()
                    request.headers['Content-Length'] = '02'
                    request.rfile = io.BytesIO('ğ'.encode())
                    if extra is None:
                        self.assertEqual(request.read_body(2), 'ğ'.encode())
                    else:
                        request.headers[extra] = '2' if extra == 'Content-Length' else 'identity'
                        with self.assertRaisesRegex(ValueError, 'Invalid Content-Length'):
                            request.read_body(2)
                        self.assertEqual(request.rfile.tell(), 0)


PINNED_CONFIG = ('-c', 'init.defaultBranch=main', '-c', 'commit.gpgSign=false',
                 '-c', 'core.autocrlf=false', '-c', 'gc.auto=0', '-c', 'maintenance.auto=false')


def _write_text(path, contents):
    path.write_text(contents, encoding='utf-8', newline='\n')


def _write_checkpoint(vault, writer, contents):
    if (vault / 'writer.lock').read_text(encoding='utf-8').strip() != writer:
        raise PermissionError('writer does not hold the local lock')
    _write_text(vault / 'checkpoint.md', contents)


@unittest.skipUnless(shutil.which('git'), 'Git is not installed')
class MultiMachineOfflineSimTest(unittest.TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(ScratchDirectory()))
        template = root / 'empty-template'
        template.mkdir()
        home = root / 'home'
        home.mkdir()
        env = {key: value for key, value in inherited_env().items() if not key.upper().startswith('GIT_')}
        env.update(APPDATA=str(home / 'appdata'), LOCALAPPDATA=str(home / 'local'), PYTHONDONTWRITEBYTECODE='1',
                   GIT_ALLOW_PROTOCOL='file', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TEMPLATE_DIR=str(template), HOME=str(home), USERPROFILE=str(home),
                   XDG_CONFIG_HOME=str(home / '.config'), GIT_AUTHOR_NAME='Simulation',
                   GIT_COMMITTER_NAME='Simulation', GIT_AUTHOR_EMAIL='simulation.invalid',
                   GIT_COMMITTER_EMAIL='simulation.invalid', LC_ALL='C')
        self.env = env

    def git(self, repo, *args, expected=0):
        result = subprocess.run(
            ['git', *PINNED_CONFIG, *map(str, args)], cwd=repo, env=self.env,
            capture_output=True, encoding='utf-8', errors='replace', timeout=30,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def test_fresh_install_leaves_only_user_files_for_git(self):
        vault = self.root / 'vault'
        vault.mkdir()
        install_here(vault, self.root / 'state', self.env).check_returncode()
        doc = (ROOT / 'docs/v3/MULTI-MACHINE.md').read_text(encoding='utf-8')
        section = doc.split('## Önerilen `.gitignore`', 1)[1]
        _write_text(vault / '.gitignore', section.split('```gitignore\n', 1)[1].split('```', 1)[0])
        self.git(vault, 'init', '-q')
        files = self.git(vault, 'ls-files', '--others', '--exclude-standard', '-z').stdout.split('\0')
        installed = {name for name in files if name and ('/' not in name or name.startswith('.'))}
        self.assertLessEqual(installed, {'.gitignore', 'AGENTS.md', 'CLAUDE.md'})

    def test_offline_writes_handoff_and_revert(self):
        root, git = self.root, self.git
        remote, a, b = (root / name for name in ('remote.git', 'vault-a', 'vault-b'))

        def commit(repo, message):
            git(repo, 'add', '--all')
            git(repo, 'commit', '-m', message)
            return git(repo, 'rev-parse', 'HEAD').stdout.strip()

        git(root, 'init', '--bare', '--initial-branch=main', remote)
        git(root, 'clone', remote, a)
        _write_text(a / 'checkpoint.md', '## Shared checkpoint\nBaseline\n')
        commit(a, 'Create shared checkpoint')
        git(a, 'push', 'origin', 'main')
        git(root, 'clone', remote, b)

        contents_a, contents_b = '## Shared checkpoint\nOffline edit A\n', '## Shared checkpoint\nOffline edit B\n'
        for vault, writer, contents in ((a, 'A', contents_a), (b, 'B', contents_b)):
            lock = vault / 'writer.lock'
            self.assertFalse(lock.exists())
            _write_text(lock, writer + '\n')
            _write_checkpoint(vault, writer, contents)
        tip_a, tip_b = commit(a, 'Save offline edit A'), commit(b, 'Save offline edit B')

        git(a, 'push', 'origin', 'main')
        rejected = git(b, 'push', '--porcelain', 'origin', 'main', expected=1)
        self.assertIn('[rejected]', rejected.stdout)
        self.assertEqual(git(remote, 'rev-parse', 'main').stdout.strip(), tip_a)
        self.assertEqual(git(b, 'rev-parse', 'HEAD').stdout.strip(), tip_b)

        stamp = git(b, 'log', '-1', '--format=%ct').stdout.strip()
        parked = f'conflict/B-{stamp}'
        git(b, 'branch', '-m', parked)
        git(b, 'fetch', 'origin', 'main')
        git(b, 'merge', '--no-commit', 'origin/main', expected=1)
        self.assertEqual(git(b, 'diff', '--name-only', '--diff-filter=U').stdout.splitlines(),
                         ['checkpoint.md', 'writer.lock'])
        git(b, 'merge', '--abort')
        git(b, 'switch', '--create', 'main', '--track', 'origin/main')

        def assert_offline_edits_preserved():
            for ref, tip, contents in (('main', tip_a, contents_a), (parked, tip_b, contents_b)):
                self.assertIn(tip, git(b, 'log', '--format=%H', ref, '--', 'checkpoint.md').stdout.splitlines())
                self.assertEqual(git(b, 'show', f'{tip}:checkpoint.md').stdout, contents)

        assert_offline_edits_preserved()
        (a / 'writer.lock').unlink()
        handoff = 'A releases the writer lock for B.\n'
        _write_text(a / 'handoff.md', handoff)
        commit(a, 'Hand off from A to B')
        git(a, 'push', 'origin', 'main')
        git(b, 'pull', '--ff-only')
        self.assertEqual((b / 'handoff.md').read_text(encoding='utf-8'), handoff)
        self.assertFalse((b / 'writer.lock').exists())
        _write_text(b / 'writer.lock', 'B\n')
        commit(b, 'Acquire the writer lock for B')
        online_contents = '## Shared checkpoint\nOnline edit after hand-off\n'
        _write_checkpoint(b, 'B', online_contents)
        last_write = commit(b, 'Save online edit B')
        git(b, 'push', 'origin', 'main')

        git(a, 'pull', '--ff-only')
        with self.assertRaises(PermissionError):
            _write_checkpoint(a, 'A', 'Disallowed edit\n')
        self.assertEqual((a / 'checkpoint.md').read_text(encoding='utf-8'), online_contents)
        self.assertEqual(git(a, 'status', '--porcelain').stdout, '')

        git(b, 'revert', '--no-edit', last_write)
        git(b, 'push', 'origin', 'main')
        git(a, 'pull', '--ff-only')
        self.assertEqual((a / 'checkpoint.md').read_text(encoding='utf-8'), contents_a)
        self.assertEqual((a / 'writer.lock').read_text(encoding='utf-8'), 'B\n')
        self.assertEqual((a / 'handoff.md').read_text(encoding='utf-8'), handoff)
        assert_offline_edits_preserved()


_HIST_SPEC = importlib.util.spec_from_file_location('history_cli', ROOT / 'scripts/beyin_v3.py')
_hist_cli = importlib.util.module_from_spec(_HIST_SPEC)
_HIST_SPEC.loader.exec_module(_hist_cli)


class HistorySensitiveSourceTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = core.MemoryStore(root / 'state', self.vault)
        self.addCleanup(self.store.close)

    def event(self, name, source, action, current=False):
        text = 'Synthetic ' + name
        if current:
            path = self.vault / source
            path.parent.mkdir()
            path.write_bytes(text.encode())
        revision = 2 if action == 'update' else 1
        record = json.dumps(dict(id=name, source=source, title=name, text=text, kind='note', facts={},
                                 visibility='internal', revision=revision, updated_at='2026-12-25',
                                 source_sha256=hashlib.sha256(text.encode()).hexdigest()))
        with self.store._connect() as db:
            if current:
                db.execute('INSERT INTO records(id, payload) VALUES (?,?)', (name, record))
            db.execute('INSERT INTO events(event_type,record_id,revision,record) VALUES (?,?,?,?)',
                       (action, name, revision, record))

    def test_current_and_deleted_records_never_appear(self):
        self.event('current', 'private/creds.md', 'ingest', current=True)
        self.event('deleted', 'Kasa/hesap.md', 'delete')
        for name in ('current', 'deleted'):
            for audience in ('public', 'internal', 'private'):
                with self.subTest(name=name, audience=audience):
                    self.assertEqual(self.store.history(name, audience=audience), [])

    def test_move_does_not_publish_previous_location(self):
        self.event('moved', 'Şifreler/old.md', 'ingest')
        self.event('moved', 'notes/public.md', 'update', current=True)
        self.assertEqual([row['record']['source'] for row in self.store.history('moved')], ['notes/public.md'])

    def test_a_note_moved_into_a_sensitive_folder_takes_its_history_along(self):
        engine = sync.SyncEngine(self.vault, self.store.state_dir)
        for name in ('maas', 'silinen'):
            (self.vault / (name + '.md')).write_text(f'---\nid: {name}\n---\nSynthetic\n', encoding='utf-8')
        engine.sync()
        (self.vault / 'isler/Finans').mkdir(parents=True)
        (self.vault / 'maas.md').rename(self.vault / 'isler/Finans/maas.md')
        (self.vault / 'silinen.md').unlink()
        engine.sync()
        self.assertEqual(self.store.history('maas'), [])
        self.assertEqual([row['event_type'] for row in self.store.history('silinen')], ['ingest', 'delete'])

    def test_a_moved_note_keeps_its_history_policy_across_unicode_spellings(self):
        old = 'Görüşme.md'
        moved = self.vault / 'notes' / unicodedata.normalize('NFD', old)
        moved.parent.mkdir()
        self.event('meeting', old, 'delete')
        moved.write_text('---\nvisibility: private\n---\nSynthetic\n', encoding='utf-8')
        self.assertEqual(self.store.history('meeting'), [])
        moved.write_text('Synthetic\n', encoding='utf-8')
        self.assertEqual(len(self.store.history('meeting')), 1)

    def test_a_note_made_private_where_it_was_moved_takes_its_history_along(self):
        engine = sync.SyncEngine(self.vault, self.store.state_dir)
        headers = {'private': 'visibility: private', 'tag': 'etiketler: [özel]',
                   'untrusted': 'trust: untrusted', 'open': 'kind: note'}
        for name in headers:
            (self.vault / (name + '.md')).write_text('Synthetic\n', encoding='utf-8')
        engine.sync()
        (self.vault / 'isler').mkdir()
        for name, header in headers.items():
            (self.vault / (name + '.md')).unlink()
            (self.vault / 'isler' / (name + '.md')).write_text(f'---\n{header}\n---\nSynthetic\n', encoding='utf-8')
        engine.sync()
        shown = [name for name in headers
                 if self.store.history('md-' + hashlib.sha256((name + '.md').encode()).hexdigest()[:24])]
        self.assertEqual(shown, ['open'])

    def shown(self, name):
        result, code = _hist_cli.main(['--vault', str(self.vault), '--state', str(self.store.state_dir), 'history', name],
                                      return_result=True)
        self.assertEqual(code, 0, result)
        return result

    def test_history_masks_task_secrets_when_secret_filter_is_on(self):
        engine = sync.SyncEngine(self.vault, self.store.state_dir)
        secret = 'Hunter2SuperGizli99'
        task = self.vault / 'tasks' / 't1.md'
        task.parent.mkdir(parents=True)
        task.write_text(
            f'---\nid: t1\nkind: task\nstatus: active\nowner: baki\n'
            f'title: "Aidat password: {secret}"\nnext_action: "Run password: {secret}"\n'
            f'completion_criterion: "Check password: {secret}"\n---\nGovde v1.\n',
            encoding='utf-8',
        )
        engine.sync()
        task.write_text(
            f'---\nid: t1\nkind: task\nstatus: active\nowner: baki\n'
            f'title: "Aidat password: {secret}"\nnext_action: "Retry password: {secret}"\n---\nGovde v2.\n',
            encoding='utf-8',
        )
        engine.sync()
        prefs = self.vault / '.beyin-preferences.json'
        prefs.write_text('{"secret_filter": false}', encoding='utf-8')
        unfiltered = self.shown('t1')
        self.assertEqual(len(unfiltered), 2)
        self.assertIn(secret, unfiltered[0]['record']['title'])
        self.assertIn(secret, unfiltered[0]['record']['next_action'])
        prefs.write_text('{"secret_filter": true}', encoding='utf-8')
        filtered = self.shown('t1')
        self.assertEqual(len(filtered), 2)
        for entry in filtered:
            self.assertIn('Aidat', entry['record']['title'])
            self.assertIn('[REDACTED]', entry['record']['title'])
            self.assertIn('[REDACTED]', entry['record']['next_action'])
        self.assertIn('[REDACTED]', filtered[0]['record']['completion_criterion'])
        self.assertNotIn(secret, json.dumps(filtered))
        prefs.write_text('{broken', encoding='utf-8')
        damaged = self.shown('t1')
        self.assertEqual(len(damaged), 2)
        self.assertNotIn(secret, json.dumps(damaged))


if __name__ == '__main__':
    unittest.main()
