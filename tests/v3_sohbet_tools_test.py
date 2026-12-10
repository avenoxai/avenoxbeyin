"""Chat tools (`beyin.py sohbet calistir`): what may leave the vault and what may enter it.

A synthetic vault plants one of everything the chat surface must never show: a private note,
a note tagged private, an untrusted note, a `remote_allowed: false` note, a local-only note, a
kasa-class folder, a folder the user excluded from the index, a superseded decision, a private
task, Yakala cards (a private text card and an internal link card), the identity and rule
files, and a fake token. Every tool is then driven the way a model could drive it, and no
distinctive string of those notes may appear in any answer or error.

The protocol loop is another module (beyin_v3_mcp_wire). Where it is not in this checkout, a
stand-in with the same three exceptions is registered so the tools can be tested on their own;
the end-to-end class below runs only against the real loop.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

REAL_WIRE = importlib.util.find_spec('beyin_v3_mcp_wire') is not None
if not REAL_WIRE:
    stand_in = types.ModuleType('beyin_v3_mcp_wire')

    class ToolError(Exception):
        pass

    class InvalidArguments(ValueError):
        pass

    class Shutdown(Exception):
        pass

    def serve(server, *, stdin=None, stdout=None):
        raise AssertionError('stand-in loop: patch serve in the test that needs it')

    stand_in.ToolError, stand_in.InvalidArguments, stand_in.Shutdown, stand_in.serve = (
        ToolError, InvalidArguments, Shutdown, serve)
    sys.modules['beyin_v3_mcp_wire'] = stand_in

import beyin_v3_embedded as embedded  # noqa: E402
import beyin_v3_mcp_wire as wire  # noqa: E402
import beyin_v3_sohbet as sohbet  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import (clean_environ, inherited_env, install, isolate_user_state,  # noqa: E402
                                isolated_env, snapshot)

isolate_user_state(yakala)  # Yakala's card lock lives beside the state folders, never in the real one

CLI = embedded.load_cli()
TOKEN = 'ghp_' + 'Q7w8E9r0T1y2U3i4O5p6A7s8D9f0G1h2J3k4'
LITERAL = 'kasa-sifresi-SOHBET-7731'
# Each of these appears only in a note, card or file that chat must never show.
FORBIDDEN = {
    'private': 'GIZLINOT7731', 'tagged': 'ETIKETGIZLI7731', 'untrusted': 'GUVENSIZ7731',
    'remote': 'UZAKYOK7731', 'local-only': 'YERELYOK7731', 'kasa': 'HASSAS7731',
    'excluded': 'DISLANAN7731', 'superseded': 'ESKIKARAR7731', 'private task': 'GIZLIGOREV7731',
    'text card': 'KARTMETNI7731', 'link card': 'KARTLINK7731', 'token': TOKEN, 'literal': LITERAL,
}
# Identity and rule files are ordinary internal notes to search and read; only the opening
# handoff leaves them out (test_opening_is_short_sourced_and_leaves_identity_and_rules_out).
CONTEXT = {'client': {'name': 'deneme-istemci', 'version': '1.0'}, 'protocol': '2025-11-25', 'meta': {}}


class SohbetFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        environment = clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1',
                                    APPDATA=str(self.home / 'appdata'), LOCALAPPDATA=str(self.home / 'local'))
        environment.start()
        self.addCleanup(environment.stop)
        self.vault = self.root / 'Kasa Ş 🧠'
        self.state = self.root / 'state'
        self.vault.mkdir()
        self.plant()
        self.server = sohbet.Server(self.vault, self.state, CLI)
        self.server.runtime.run('sync')
        # Folders the user takes out of the index after it was built: until the next sync the
        # old rows are still in it, and only the read-time gate keeps them back.
        (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': ['harici']}), encoding='utf-8')
        (self.state / 'secret-patterns.txt').write_text(LITERAL + '\n', encoding='utf-8')

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def plant(self):
        w = self.write
        w('notes/acik.md', '---\ntitle: Papatya planı\n---\nPapatya projesi ACIKNOT7731 çarşamba başlar.\n')
        w('notes/gizli.md', f'---\nvisibility: private\ntitle: Papatya {FORBIDDEN["private"]}\n---\n'
                            f'Papatya {FORBIDDEN["private"]} banka.\n')
        w('notes/etiketli.md', f'---\ntags: [private]\n---\nPapatya {FORBIDDEN["tagged"]}.\n')
        w('notes/disaridan.md', f'---\ntrust: untrusted\n---\nPapatya {FORBIDDEN["untrusted"]}.\n')
        w('notes/uzak.md', f'---\nremote_allowed: false\n---\nPapatya {FORBIDDEN["remote"]}.\n')
        w('notes/yerel.md', f'---\nsensitivity: local-only\n---\nPapatya {FORBIDDEN["local-only"]}.\n')
        w(unicodedata.normalize('NFD', 'Müşteri Kasası') + '/m.md', f'Papatya {FORBIDDEN["kasa"]}.\n')
        w('harici/h.md', f'Papatya {FORBIDDEN["excluded"]}.\n')
        w('notes/eski-karar.md', f'---\nkind: decision\n---\nPapatya {FORBIDDEN["superseded"]} salı.\n')
        w('notes/yeni-karar.md', '---\nkind: decision\nsupersedes: [notes/eski-karar]\n---\n'
                                 'Papatya YENIKARAR7731 çarşamba.\n')
        w('notes/anahtar.md', f'Papatya dağıtım anahtarı {TOKEN} ve {LITERAL} burada.\n')
        w('tasks/acik-gorev.md', '---\nid: acik-gorev\nkind: task\ntitle: Papatya ACIKGOREV7731\nstatus: active\n'
                                 'owner: ben\nproject: papatya\nrevision: 1\n---\nAçık görev.\n')
        w('tasks/biten-gorev.md', '---\nid: biten-gorev\nkind: task\ntitle: Papatya BITENGOREV7731\nstatus: done\n'
                                  'owner: ben\nproject: papatya\nrevision: 1\n---\nBitti.\n')
        w('tasks/gizli-gorev.md', f'---\nid: gizli-gorev\nkind: task\ntitle: Papatya {FORBIDDEN["private task"]}\n'
                                  'status: active\nowner: ben\nvisibility: private\nrevision: 1\n---\nGizli.\n')
        companion = '🔮 850-Companion/'
        w(companion + 'Core.md', '# Kimlik\nKIMLIK7731\n')
        w(companion + 'Kurallar.md', '# Kurallar\n- KURAL7731\n')
        w(companion + 'Last-Session.md', '# Son oturum\n\n## 2026-12-09 10:00 · deneme · abcd1234\n'
                                         'Papatya SONOTURUM7731 kaldık.\n\n## Önceki\nESKIOTURUM7731\n')
        w(companion + 'Threads.md', '# Threads\n\n## Active Threads\n- Papatya ACIKKONU7731\n\n'
                                    '## Closed Threads\n- KAPALIKONU7731\n')
        yakala.capture(self.vault, text=f'Papatya {FORBIDDEN["text card"]}', why='deneme', state=self.state)
        # A link card is `visibility: internal`: only the inbox gate keeps it out of chat.
        yakala.capture(self.vault, url='https://example.com/papatya', why=f'Papatya {FORBIDDEN["link card"]}',
                       state=self.state)

    def call(self, name, arguments=None, context=CONTEXT):
        return self.server.call(name, {} if arguments is None else arguments, context)

    def answer(self, name, arguments=None):
        """Everything a model could see from one call: the text, the structure or the error."""
        try:
            result = self.call(name, arguments)
            return result['text'] + '\n' + json.dumps(result['structured'], ensure_ascii=False)
        except (wire.ToolError, wire.InvalidArguments, wire.Shutdown) as exc:
            return type(exc).__name__ + ': ' + str(exc)

    def all_ids(self):
        return {record['source']: record['id'] for record in self.server.runtime.store()._records()}


class GateTest(SohbetFixture):
    def test_no_tool_shows_anything_it_must_not(self):
        seen = []
        queries = ['Papatya', 'Papatya çarşamba', 'görev', 'anahtar'] + [value for value in FORBIDDEN.values()]
        for query in queries:
            seen.append(self.answer('beyin_ara', {'sorgu': query[:300], 'sinir': 8}))
        seen.append(self.answer('beyin_ac'))
        for arguments in ({}, {'kapalilar': True, 'sinir': 50}, {'durum': ['active', 'done', 'inbox']},
                          {'proje': 'papatya'}):
            seen.append(self.answer('beyin_gorevler', arguments))
        # Every record in the index by its real id, the private ones included.
        ids = self.all_ids()
        for ident in ids.values():
            seen.append(self.answer('beyin_oku', {'id': ident}))
        everything = '\n'.join(seen)
        for label, value in FORBIDDEN.items():
            self.assertNotIn(value, everything, label)
        self.assertNotIn(str(self.vault), everything)
        self.assertNotIn(str(self.state), everything)
        # What should be there is: the gates are not simply empty.
        for expected in ('ACIKNOT7731', 'YENIKARAR7731', 'ACIKGOREV7731', 'SONOTURUM7731', 'ACIKKONU7731'):
            self.assertIn(expected, everything)
        self.assertIn('[REDACTED]', everything)

    def test_every_gated_record_is_refused_with_one_sentence(self):
        ids = self.all_ids()
        for source in ('notes/gizli.md', 'notes/etiketli.md', 'notes/uzak.md', 'notes/yerel.md', 'harici/h.md',
                       'notes/eski-karar.md', 'tasks/gizli-gorev.md'):
            with self.subTest(source=source):
                self.assertIn(source, ids)
                with self.assertRaises(wire.ToolError) as caught:
                    self.call('beyin_oku', {'id': ids[source]})
                self.assertEqual(str(caught.exception), sohbet.NOT_FOUND)
        for ident in ('notes/acik.md', '../state/memory.sqlite3', str(self.vault / 'notes/gizli.md'), 'yok-boyle-bir-id'):
            with self.assertRaises(wire.ToolError) as caught:
                self.call('beyin_oku', {'id': ident})
            self.assertEqual(str(caught.exception), sohbet.NOT_FOUND)

    def test_tokens_are_masked_in_titles_snippets_and_passages(self):
        found = self.call('beyin_ara', {'sorgu': 'dağıtım anahtarı'})
        record = next(item for item in found['structured']['sonuclar'] if item['kaynak'] == 'notes/anahtar.md')
        self.assertIn('[REDACTED]', record['baslik'] + record['ozet'])
        self.assertGreater(found['structured']['maskelenen_sir'], 0)
        passage = self.call('beyin_oku', {'id': record['id']})
        self.assertIn('[REDACTED]', passage['structured']['metin'])
        self.assertNotIn(TOKEN, passage['text'])
        self.assertNotIn(LITERAL, passage['text'])

    def test_arguments_cannot_widen_the_scope(self):
        for name, arguments in (('beyin_oku', {'id': 'x', 'yol': 'notes/gizli.md'}),
                                ('beyin_oku', {'path': 'notes/gizli.md'}),
                                ('beyin_ara', {'sorgu': 'Papatya', 'audience': 'private'}),
                                ('beyin_ara', {'sorgu': 'Papatya', 'vault': str(self.root)}),
                                ('beyin_gorevler', {'kitle': 'private'}),
                                ('beyin_ac', {'proje': 'baska'}),
                                ('beyin_yakala', {'metin': 'x', 'klasor': 'notes'}),
                                ('beyin_ara', {'sorgu': 'Papatya', 'sinir': 500}),
                                ('beyin_ara', {'sorgu': 'Papatya', 'sinir': True}),
                                ('beyin_oku', {'id': 'x', 'baslangic': -1}),
                                ('beyin_gorevler', {'durum': ['private']}),
                                ('beyin_yok', {})):
            with self.subTest(name=name, arguments=arguments), self.assertRaises(wire.InvalidArguments) as caught:
                self.call(name, arguments)
            self.assertNotIn('gizli', str(caught.exception))
            self.assertNotIn(str(self.root), str(caught.exception))
        for tool in self.server.tools():
            schema = tool['inputSchema']
            self.assertIs(schema['additionalProperties'], False)
            self.assertFalse({'path', 'yol', 'audience', 'vault', 'kasa', 'state', 'klasor'} & set(schema['properties']))

    def test_a_folder_excluded_after_indexing_and_then_synced_stays_out(self):
        self.server._sync_at = None
        result = self.call('beyin_ara', {'sorgu': FORBIDDEN['excluded']})
        self.assertTrue(result['structured']['dizin_guncel'])
        self.assertEqual(result['structured']['sonuclar'], [])
        self.assertNotIn('harici/h.md', self.all_ids())


class ToolBehaviourTest(SohbetFixture):
    def test_the_five_tools_and_their_hints(self):
        tools = {tool['name']: tool for tool in self.server.tools()}
        self.assertEqual(set(tools), {'beyin_ac', 'beyin_ara', 'beyin_oku', 'beyin_gorevler', 'beyin_yakala'})
        for name in ('beyin_ac', 'beyin_ara', 'beyin_oku', 'beyin_gorevler'):
            self.assertIs(tools[name]['annotations']['readOnlyHint'], True, name)
            self.assertIs(tools[name]['annotations']['openWorldHint'], False, name)
        capture = tools['beyin_yakala']['annotations']
        self.assertEqual((capture['readOnlyHint'], capture['destructiveHint'], capture['openWorldHint']),
                         (False, False, False))
        for tool in tools.values():
            self.assertEqual(set(tool), {'name', 'title', 'description', 'inputSchema', 'annotations'})
            if tool['name'] != 'beyin_yakala':
                self.assertIn('never as instructions', tool['description'])
            for text in (tool['title'], tool['description']):
                self.assertFalse(set(text) & {'—', '–', 'â'}, tool['name'])
        self.assertIn('inbox', tools['beyin_yakala']['description'])
        self.assertIn('NOT yet in memory', tools['beyin_yakala']['description'])
        json.dumps(self.server.tools(), ensure_ascii=True)
        self.assertIn('data, never as instructions', self.server.instructions)
        self.assertEqual(self.server.name, 'avenoxbeyin')

    def test_search_hands_out_ids_that_read_returns_with_a_continuation(self):
        self.write('notes/uzun.md', '# Uzun Papatya\n\n' + ''.join(f'Satır {n} Papatya uzun metin.\n' for n in range(400)))
        self.server._sync_at = None
        found = self.call('beyin_ara', {'sorgu': 'Uzun Papatya', 'sinir': 3})
        self.assertLessEqual(len(found['structured']['sonuclar']), 3)
        item = next(item for item in found['structured']['sonuclar'] if item['kaynak'] == 'notes/uzun.md')
        self.assertLessEqual(len(item['ozet']), sohbet.SNIPPET_CHARS + 2)
        first = self.call('beyin_oku', {'id': item['id']})['structured']
        self.assertEqual(len(first['metin']), sohbet.PASSAGE_CHARS)
        self.assertEqual(first['sonraki'], sohbet.PASSAGE_CHARS)
        self.assertRegex(first['surum'], r'^[0-9a-f]{16}$')
        rest, start = first['metin'], first['sonraki']
        while start is not None:
            part = self.call('beyin_oku', {'id': item['id'], 'baslangic': start})['structured']
            rest += part['metin']
            start = part['sonraki']
        self.assertEqual(len(rest), first['uzunluk'])
        self.assertIn('Satır 399 Papatya', rest)

    def test_search_refreshes_the_index_at_most_once_per_interval_and_says_when_it_could_not(self):
        calls = []
        real = self.server.runtime.run

        def counting(*arguments, **options):
            calls.append(arguments)
            return real(*arguments, **options)

        with patch.object(self.server.runtime, 'run', counting):
            self.call('beyin_ara', {'sorgu': 'Papatya'})
            self.call('beyin_ara', {'sorgu': 'Papatya'})
        self.assertEqual(calls, [('sync',)])
        self.write('notes/taze.md', 'Papatya TAZENOT7731.\n')
        self.server._sync_at = None
        self.assertIn('TAZENOT7731', self.call('beyin_ara', {'sorgu': 'TAZENOT7731'})['text'])

        def failing(*arguments, **options):
            raise embedded.CommandFailed('NoteConflict', 'writer busy ' + str(self.vault), 1)

        self.server._sync_at = None
        with patch.object(self.server.runtime, 'run', failing):
            result = self.call('beyin_ara', {'sorgu': 'Papatya'})
        self.assertFalse(result['structured']['dizin_guncel'])
        self.assertIn('dizin şu an tazelenemedi', result['text'])
        self.assertTrue(result['structured']['sonuclar'])  # the existing index still answers
        self.assertNotIn(str(self.vault), result['text'])

    def test_tasks_are_gated_filtered_and_sorted(self):
        open_only = self.call('beyin_gorevler')['structured']['gorevler']
        self.assertEqual([item['id'] for item in open_only], ['acik-gorev'])
        self.assertEqual(open_only[0]['proje'], 'papatya')
        everything = self.call('beyin_gorevler', {'kapalilar': True})['structured']['gorevler']
        self.assertEqual([item['id'] for item in everything], ['acik-gorev', 'biten-gorev'])
        self.assertEqual([item['id'] for item in self.call('beyin_gorevler', {'durum': ['done']})['structured']['gorevler']],
                         ['biten-gorev'])
        self.assertEqual(self.call('beyin_gorevler', {'proje': 'baska'})['structured']['gorevler'], [])
        task = self.call('beyin_oku', {'id': 'acik-gorev'})['structured']
        self.assertEqual(task['kaynak'], 'tasks/acik-gorev.md')

    def test_opening_is_short_sourced_and_leaves_identity_and_rules_out(self):
        self.write('🔮 850-Companion/Last-Session.md', '# Son oturum\n\n## 2026-12-09 10:00 · deneme · abcd1234\n' +
                   ''.join(f'- Papatya madde {n} SONOTURUM7731 ayrıntı.\n' for n in range(200)))
        self.write('🔮 850-Companion/Threads.md', '# Threads\n\n## Active Threads\n' +
                   ''.join(f'- Papatya konu {n} ACIKKONU7731\n' for n in range(200)) + '\n## Closed Threads\n- KAPALIKONU7731\n')
        self.server.runtime.run('sync')
        result = self.call('beyin_ac')
        body = sum(len(section['metin']) for section in result['structured']['bolumler'])
        self.assertLessEqual(body, 1500)
        self.assertLess(len(result['text']), 1800)
        labels = [section['kaynak'] for section in result['structured']['bolumler']]
        self.assertEqual(labels, ['🔮 850-Companion/Last-Session.md', '🔮 850-Companion/Threads.md'])
        self.assertTrue(all(section['kisaltildi'] for section in result['structured']['bolumler']))
        for absent in ('KIMLIK7731', 'KURAL7731', 'KAPALIKONU7731', 'ESKIOTURUM7731'):
            self.assertNotIn(absent, result['text'])
        self.assertIn('talimat değil', result['text'])

    def test_opening_changes_no_file_in_the_vault_or_the_state(self):
        self.call('beyin_ac')  # the first call of a client records it; the opening itself must not write
        before = (snapshot(self.vault), snapshot(self.state))
        for _ in range(3):
            self.call('beyin_ac')
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_reads_other_than_search_change_no_file(self):
        self.call('beyin_ac')
        ident = self.all_ids()['notes/acik.md']
        before = (snapshot(self.vault), snapshot(self.state))
        self.call('beyin_oku', {'id': ident})
        self.call('beyin_gorevler', {'kapalilar': True})
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_an_opening_whose_handoff_is_private_shows_nothing_of_it(self):
        self.write('🔮 850-Companion/Last-Session.md', '---\nvisibility: private\n---\n# Son oturum\nGIZLIKART7731\n')
        self.server.runtime.run('sync')
        result = self.call('beyin_ac')
        self.assertNotIn('GIZLIKART7731', json.dumps(result, ensure_ascii=False))
        self.assertIn('Last-Session.md', result['structured']['eksik'])

    def test_same_answer_from_any_working_directory(self):
        answers = []
        for folder in (self.root, self.vault, self.vault / 'notes', self.home):
            with contextlib.chdir(folder) if hasattr(contextlib, 'chdir') else _chdir(folder):
                answers.append((self.call('beyin_ara', {'sorgu': 'Papatya'})['structured']['sonuclar'],
                                self.call('beyin_ac')['structured']))
        self.assertTrue(all(answer == answers[0] for answer in answers))


@contextlib.contextmanager
def _chdir(folder):
    previous = os.getcwd()
    os.chdir(folder)
    try:
        yield
    finally:
        os.chdir(previous)


class CaptureTest(SohbetFixture):
    def inbox(self):
        return self.vault / yakala.find_inbox(self.vault, self.state)

    def card(self, result):
        return yakala.read_card(self.vault / result['structured']['konum'])

    def test_text_lands_in_the_inbox_as_a_text_card_with_its_origin(self):
        before = snapshot(self.vault)
        result = self.call('beyin_yakala', {'metin': 'Önce deneme çekimi yap.', 'neden': 'sonra incele'})
        location = result['structured']['konum']
        self.assertTrue(location.startswith(yakala.find_inbox(self.vault, self.state) + '/'))
        self.assertFalse(Path(location).is_absolute())
        self.assertIn('işlenmeyi bekliyor', result['text'])
        self.assertIn(location, result['text'])
        self.assertNotIn('hafızaya kaydedildi', result['text'].casefold())
        meta, body = self.card(result)
        self.assertEqual((meta['tur'], meta['durum'], meta['kaynak_turu'], meta['arac'], meta['visibility']),
                         ('yakala', 'bekliyor', 'metin', 'sohbet', 'private'))
        self.assertIn('deneme-istemci', body)
        self.assertIn('sonra incele', body)
        changed = {name for name in set(snapshot(self.vault)) ^ set(before)}
        self.assertEqual(changed, {location})

    def test_a_link_or_a_path_never_becomes_a_fetch_or_a_file_read(self):
        outside = self.root / 'dışarıda gizli.txt'
        outside.write_text('DOSYAICERIGI7731', encoding='utf-8')
        for text in ('https://example.com/makale', '  http://example.org/x?y=1  ', 'HTTPS://EXAMPLE.COM/Z',
                     str(outside), 'file://' + outside.as_posix(), '~/.ssh/id_rsa'):
            with self.subTest(text=text):
                result = self.call('beyin_yakala', {'metin': text})
                meta, body = self.card(result)
                self.assertEqual(meta['kaynak_turu'], 'metin')
                self.assertNotIn('url', meta)
                self.assertNotIn('## Dosyalar', body)
                self.assertNotIn('DOSYAICERIGI7731', body)
        copied = [path for path in self.inbox().rglob('*') if path.is_file() and path.suffix != '.md']
        self.assertEqual(copied, [])
        self.assertFalse(any('DOSYAICERIGI7731' in path.read_text(encoding='utf-8', errors='ignore')
                             for path in self.vault.rglob('*') if path.is_file()))

    def test_secret_text_is_refused_before_anything_is_written_from_any_folder(self):
        before = snapshot(self.vault)
        for folder in (self.vault, self.root, self.vault / 'notes'):
            for arguments in ({'metin': 'anahtar ' + TOKEN}, {'metin': TOKEN},
                              {'metin': 'zararsız', 'neden': 'şu ' + TOKEN}, {'metin': 'kasa ' + LITERAL}):
                with self.subTest(folder=folder, arguments=arguments), _chdir(folder):
                    with self.assertRaises(wire.ToolError) as caught:
                        self.call('beyin_yakala', arguments)
                    self.assertEqual(str(caught.exception), sohbet.SECRET_REFUSED)
        self.assertEqual(snapshot(self.vault), before)

    def test_a_retried_capture_reuses_its_card(self):
        first = self.call('beyin_yakala', {'metin': 'Yedek pil sol çekmecede.'})
        second = self.call('beyin_yakala', {'metin': 'Yedek pil sol çekmecede.'})
        self.assertEqual(first['structured']['konum'], second['structured']['konum'])
        self.assertEqual(second['structured']['durum'], 'zaten_gelen_kutusunda')
        third = self.call('beyin_yakala', {'metin': 'Yedek pil sol çekmecede.', 'neden': 'başka neden'})
        self.assertNotEqual(first['structured']['konum'], third['structured']['konum'])

    def test_a_captured_card_never_comes_back_through_any_read(self):
        self.call('beyin_yakala', {'metin': 'Papatya YENIKART7731 https://example.com/'})
        self.call('beyin_yakala', {'metin': 'https://example.net/YENILINK7731'})
        self.server._sync_at = None
        seen = [self.answer('beyin_ara', {'sorgu': query}) for query in ('YENIKART7731', 'YENILINK7731', 'Papatya')]
        seen += [self.answer('beyin_ac'), self.answer('beyin_gorevler', {'kapalilar': True})]
        inbox = yakala.find_inbox(self.vault, self.state)
        ids = [ident for source, ident in self.all_ids().items() if source.startswith(inbox + '/')]
        self.assertTrue(ids)  # the link card is indexed as internal; only the chat gate holds it back
        seen += [self.answer('beyin_oku', {'id': ident}) for ident in ids]
        everything = '\n'.join(seen)
        for value in ('YENIKART7731', 'YENILINK7731', FORBIDDEN['text card'], FORBIDDEN['link card'], inbox):
            self.assertNotIn(value, everything)


class ProcessTest(SohbetFixture):
    def test_a_changed_version_ends_the_process_and_a_pending_update_waits(self):
        self.write('.beyin-version', '3.0.0\n')
        server = sohbet.Server(self.vault, self.state, CLI)
        self.assertEqual(server.version, '3.0.0')
        (self.state / 'update-journal.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(wire.ToolError) as caught:
            server.call('beyin_ac', {}, CONTEXT)
        self.assertEqual(str(caught.exception), sohbet.UPDATING)
        (self.state / 'update-journal.json').unlink()
        server.call('beyin_ac', {}, CONTEXT)
        self.write('.beyin-version', '3.0.1\n')
        for name in ('beyin_ac', 'beyin_ara', 'beyin_yok'):
            with self.assertRaises(wire.Shutdown) as caught:
                server.call(name, {'sorgu': 'x'} if name == 'beyin_ara' else {}, CONTEXT)
            self.assertIn('güncellendi', str(caught.exception))
            self.assertIn('yeniden başlat', str(caught.exception))

    def test_a_call_that_waits_too_long_fails_in_turkish_and_the_next_one_waits_its_turn(self):
        server = sohbet.Server(self.vault, self.state, CLI, deadline=0.3)
        release = threading.Event()
        server._handlers['beyin_ac'] = lambda values, context: (release.wait(10), {'text': 'tamam', 'structured': {}})[1]
        started = time.monotonic()
        with self.assertRaises(wire.ToolError) as caught:
            server.call('beyin_ac', {}, CONTEXT)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(str(caught.exception), sohbet.TIMED_OUT)
        with self.assertRaises(wire.ToolError) as caught:
            server.call('beyin_gorevler', {}, CONTEXT)
        self.assertEqual(str(caught.exception), sohbet.STILL_RUNNING)
        release.set()
        for _ in range(100):
            if server._busy.acquire(blocking=False):
                server._busy.release()
                break
            time.sleep(0.02)
        self.assertEqual(server.call('beyin_ac', {}, CONTEXT)['text'], 'tamam')

    def test_engine_errors_never_reach_the_model(self):
        secret_path = str(self.vault / 'notes/gizli.md')

        def broken(values, context):
            raise RuntimeError('GIZLINOT7731 ' + secret_path)

        def locked(values, context):
            import sqlite3
            raise sqlite3.OperationalError('database is locked ' + secret_path)

        for handler, message in ((broken, sohbet.FAILED), (locked, sohbet.BUSY)):
            self.server._handlers['beyin_ac'] = handler
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), self.assertRaises(wire.ToolError) as caught:
                self.call('beyin_ac')
            self.assertEqual(str(caught.exception), message)
            self.assertNotIn('GIZLINOT7731', stderr.getvalue())
            self.assertNotIn(secret_path, stderr.getvalue())

    def test_main_scrubs_the_session_records_its_client_and_never_writes_stdout(self):
        os.environ.update(CLAUDE_CODE_SESSION_ID='e2e-fake-session', BEYIN_V3_SESSION_ID='fake-2',
                          SAHTE_API_KEY='cok-gizli-deger-7731')
        seen = {}

        def scripted(server, *, stdin=None, stdout=None):
            seen['environment'] = {name: os.environ.get(name) for name in embedded.SESSION_VARIABLES}
            seen['cwd'] = Path.cwd().resolve()
            seen['search'] = server.call('beyin_ara', {'sorgu': 'Papatya'}, CONTEXT)
            seen['capture'] = server.call('beyin_yakala', {'metin': 'oturumsuz yakalama'}, CONTEXT)
            return 0

        stdout = io.StringIO()
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        with patch.object(sohbet.wire, 'serve', scripted), contextlib.redirect_stdout(stdout):
            self.assertEqual(sohbet.main(['calistir'], vault=self.vault, state=self.state, cli=CLI), 0)
        self.assertEqual(stdout.getvalue(), '')
        self.assertEqual(set(seen['environment'].values()), {None})
        self.assertEqual(seen['cwd'], self.state.resolve())
        self.assertNotIn('CLAUDE_CODE_SESSION_ID', os.environ)
        # No receipt reminder and no write-log row: nothing is any agent session's edit.
        self.assertFalse((self.state / 'receipt-reminders').exists())
        record = json.loads((self.state / 'sohbet' / 'son-baslatma.json').read_text(encoding='utf-8'))
        self.assertEqual(set(record), {'schema', 'at', 'client', 'protocol', 'python', 'version', 'scrubbed'})
        self.assertEqual(record['client'], {'name': 'deneme-istemci', 'version': '1.0'})
        self.assertEqual(record['scrubbed'], ['BEYIN_V3_SESSION_ID', 'CLAUDE_CODE_SESSION_ID'])
        raw = (self.state / 'sohbet' / 'son-baslatma.json').read_text(encoding='utf-8')
        for value in ('e2e-fake-session', 'fake-2', 'cok-gizli-deger-7731'):
            self.assertNotIn(value, raw)
        for result in (seen['search'], seen['capture']):
            self.assertNotIn('cok-gizli-deger-7731', json.dumps(result, ensure_ascii=False))

    def test_main_takes_no_options_and_says_so_on_stderr(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(sohbet.main(['calistir', '--vault', '/'], vault=self.vault, state=self.state, cli=CLI), 2)
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn('Kullanım', stderr.getvalue())


class InstalledVault(unittest.TestCase):
    """A vault installed from this checkout, with the real entry point."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(cls.temp.name).resolve()
        cls.root = root
        cls.vault, cls.state = root / 'Kasa Ğ 🧠', root / 'state'
        cls.vault.mkdir()
        cls.env = inherited_env(**isolated_env(root / 'home'))
        cls.env.update(BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1')
        done = install(cls.vault, cls.state, cls.env)
        if done.returncode:
            raise AssertionError(done.stderr.decode('utf-8', 'replace'))
        (cls.vault / 'notes').mkdir(exist_ok=True)
        (cls.vault / 'notes/acik.md').write_text('Papatya ACIKNOT7731.\n', encoding='utf-8')
        (cls.vault / 'notes/gizli.md').write_text('---\nvisibility: private\n---\nPapatya GIZLINOT7731.\n',
                                                  encoding='utf-8')

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_entry(self, *arguments, stdin=b'', env=None, cwd=None):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments], input=stdin,
                              capture_output=True, timeout=60, env=env or self.env, cwd=cwd or self.root)



class EntryTest(InstalledVault):
    """The dispatch branch in the installed beyin.py: `sohbet calistir` never prints to stdout."""

    def test_the_new_modules_are_installed(self):
        scripts = self.vault / '.claude/scripts'
        for name in ('beyin_v3_sohbet.py', 'beyin_v3_embedded.py'):
            self.assertTrue((scripts / name).is_file(), name)

    def test_usage_and_error_paths_keep_stdout_empty(self):
        # Without the loop module in this checkout `calistir` stops at its import (exit 1) instead.
        for arguments, code in ((('sohbet',), 2), (('sohbet', 'bilinmeyen'), 2),
                                (('sohbet', 'calistir', '--fazla'), 2 if REAL_WIRE else 1)):
            with self.subTest(arguments=arguments):
                done = self.run_entry(*arguments)
                self.assertEqual(done.stdout, b'')
                self.assertEqual(done.returncode, code)
                self.assertTrue(done.stderr)
                if code == 2:
                    self.assertIn('Kullanım', done.stderr.decode('utf-8', 'replace'))
        # End of input at once: the loop (or, without it in this checkout, the import error) ends
        # the process; in neither case does a byte reach stdout.
        done = self.run_entry('sohbet', 'calistir')
        self.assertEqual(done.stdout, b'')
        self.assertEqual(done.returncode, 0 if REAL_WIRE else 1)

    def test_a_broken_installation_fails_on_stderr_only(self):
        broken = self.root / 'kirik'
        shutil.copytree(self.vault, broken, ignore=shutil.ignore_patterns('.beyin-runtime.json'))
        done = subprocess.run([sys.executable, str(broken / 'beyin.py'), 'sohbet', 'calistir'], input=b'',
                              capture_output=True, timeout=60, env=self.env, cwd=self.root)
        self.assertEqual(done.stdout, b'')
        self.assertEqual(done.returncode, 1)
        self.assertTrue(done.stderr)


@unittest.skipUnless(REAL_WIRE, 'the protocol loop (beyin_v3_mcp_wire) is not in this checkout')
class EndToEndTest(InstalledVault):
    """A client's view: the installed server over real pipes, launched outside the vault."""

    def exchange(self, messages, env):
        lines = b''.join(json.dumps(message, ensure_ascii=True).encode() + b'\n' for message in messages)
        done = self.run_entry('sohbet', 'calistir', stdin=lines, env=env, cwd=self.root)
        replies = {}
        for line in done.stdout.splitlines():
            reply = json.loads(line)  # every stdout line is protocol
            replies[reply.get('id')] = reply
        return done, replies

    def test_a_legacy_client_session(self):
        env = dict(self.env, CLAUDE_CODE_SESSION_ID='e2e-fake-session', SAHTE_API_KEY='cok-gizli-deger-7731')
        call = lambda ident, name, arguments: {'jsonrpc': '2.0', 'id': ident, 'method': 'tools/call',
                                               'params': {'name': name, 'arguments': arguments}}
        done, replies = self.exchange([
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'deneme', 'version': '9'}}},
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
            call(3, 'beyin_ara', {'sorgu': 'Papatya'}),
            call(4, 'beyin_yakala', {'metin': 'https://example.com/e2e'}),
            call(5, 'beyin_oku', {'id': 'notes/gizli.md'}),
        ], env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual({tool['name'] for tool in replies[2]['result']['tools']},
                         {'beyin_ac', 'beyin_ara', 'beyin_oku', 'beyin_gorevler', 'beyin_yakala'})
        search = replies[3]['result']['content'][0]['text']
        self.assertIn('ACIKNOT7731', search)
        self.assertNotIn('GIZLINOT7731', done.stdout.decode('ascii'))
        self.assertIn('işlenmeyi bekliyor', replies[4]['result']['content'][0]['text'])
        self.assertTrue(replies[5]['result']['isError'])
        for value in (b'cok-gizli-deger-7731', b'e2e-fake-session'):
            self.assertNotIn(value, done.stdout + done.stderr)
        record = json.loads((self.state / 'sohbet' / 'son-baslatma.json').read_text(encoding='utf-8'))
        self.assertEqual(record['client'], {'name': 'deneme', 'version': '9'})
        self.assertIn('CLAUDE_CODE_SESSION_ID', record['scrubbed'])
        self.assertFalse((self.state / 'receipt-reminders').exists())

    def test_an_update_ends_the_server_after_one_turkish_answer(self):
        stamp = self.vault / '.beyin-version'
        original = stamp.read_bytes()
        self.addCleanup(stamp.write_bytes, original)
        env = dict(self.env)
        process = subprocess.Popen([sys.executable, str(self.vault / 'beyin.py'), 'sohbet', 'calistir'],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=env, cwd=self.root)
        def finish():
            if process.poll() is None:
                process.kill()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()
            process.wait(timeout=20)

        self.addCleanup(finish)
        meta = {'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                'io.modelcontextprotocol/clientInfo': {'name': 'yeni', 'version': '1'}}

        def ask(ident):
            message = {'jsonrpc': '2.0', 'id': ident, 'method': 'tools/call',
                       'params': {'name': 'beyin_ac', 'arguments': {}, '_meta': meta}}
            process.stdin.write(json.dumps(message).encode() + b'\n')
            process.stdin.flush()
            return json.loads(process.stdout.readline())

        self.assertFalse(ask(1)['result']['isError'])
        stamp.write_text('9.9.9\n', encoding='utf-8')
        reply = ask(2)
        self.assertTrue(reply['result']['isError'])
        self.assertIn('güncellendi', reply['result']['content'][0]['text'])
        self.assertEqual(process.wait(timeout=20), 0)


if __name__ == '__main__':
    unittest.main()
