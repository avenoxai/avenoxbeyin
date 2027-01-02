"""First-time users' notes: an ordinary Obsidian vault stays searchable, one copied note costs only
its own copies, and a note the user meant to hide is never open without a word. Synthetic notes only."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import as_text, run_here
from v3_package_helpers import ROOT, inherited_env, run_python

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))

import beyin_v3
from beyin_v3_checkpoint import run_checkpoint
import beyin_v3_hook as hook
import beyin_v3_sync

class NotesCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def script(self, path, *args, code=0, payload=None, process=False):
        done = as_text((run_python if process else run_here)(
            path, ['--vault', self.vault, '--state', self.state, *args], self.root,
            inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONIOENCODING='utf-8'), payload))
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done

    def cli(self, *args, **options):
        return self.script(ROOT / 'scripts/beyin_v3.py', *args, **options)

    def records(self):
        with self.engine.store._connect() as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        return {record['source']: record for record in rows}

    def warnings(self, result, kind):
        return [warning for warning in result['warnings'] if warning.get('kind') == kind]

    def hook(self, event, cwd=None, prompt='zirkon mutfak boyası hangi renk seçildi?'):
        hook.drain_queue(self.vault, self.state)
        payload = {'hook_event_name': event, 'session_id': 's', 'cwd': str(cwd or self.vault), 'prompt': prompt, 'source': 'startup'}
        proc = self.script(SCRIPTS / 'beyin_v3_hook.py', '--harness', 'claude', payload=payload, process=True)
        return json.loads(proc.stdout or '{}').get('hookSpecificOutput', {}).get('additionalContext', '')

class CopiedNoteTest(NotesCase):
    TASK = '---\n{"id": "siparis", "kind": "task", "revision": 1, "status": "active", "owner": "Ayla"}\n---\nTezgah siparişi.\n'

    def setUp(self):
        super().setUp()
        self.write('tasks/siparis.md', self.TASK)
        self.write('notes/boya.md', 'Zirkon mutfak boyası kırık beyaz seçildi.\n')
        self.engine.sync()
        self.write('tasks/siparis 1.md', self.TASK)  # Obsidian: "Make a copy"

    def recap(self):
        return json.dumps(json.loads(self.cli('recap').stdout), ensure_ascii=False)

    def test_the_rest_of_the_vault_still_answers(self):
        both = ['tasks/siparis 1.md', 'tasks/siparis.md']
        # Let the next search reuse the unchanged note without waiting for the timestamp window.
        with patch.object(beyin_v3_sync, 'RACY_WINDOW_NS', 0):
            result = self.engine.sync()
        self.assertEqual((result['status'], result['conflicts'], result['indexed']), ('degraded', [], 1))
        self.assertEqual([(w['source'], w['id'], w['sources']) for w in self.warnings(result, 'duplicate_id')],
                         [(source, 'siparis', both) for source in both])
        context = json.loads(self.cli('context', 'zirkon mutfak boyası').stdout)
        self.assertEqual([record['source'] for record in context['records']], ['notes/boya.md'])
        self.assertEqual([w['sources'] for w in context['source_sync']['warnings']], [both, both])
        self.cli('history', next(iter(self.records().values()))['id'])
        self.cli('journey')
        self.assertTrue(json.loads(self.cli('recap').stdout)['partial'])
        human = self.cli('recap', '--human').stdout
        self.assertIn('"tasks/siparis 1.md" notunun kimliği (id) başka bir notta da var', human)

    def test_the_prompt_hook_brings_notes_again(self):
        hook.enqueue_event(self.vault, self.state, {'hook_event_name': 'UserPromptSubmit', 'session_id': 's'}, 'claude')
        self.assertEqual(hook.drain_queue(self.vault, self.state)['pending'], 0)
        self.assertIn('kırık beyaz', self.hook('UserPromptSubmit'))

    def test_a_receipt_citing_a_copy_stays_withheld_and_another_is_written(self):
        self.engine.sync()
        self.assertTrue({'tasks/siparis 1.md', 'tasks/siparis.md'} <= self.engine.unreadable_sources)
        for ref in ('tasks/siparis.md', 'tasks/siparis 1.md'):
            with self.subTest(ref=ref), self.assertRaises(beyin_v3.ReceiptConflict):
                self.engine.receipt('copy ' + ref, 'Zirkon sipariş özeti.', [ref], 'manual')
        self.write('ekler/plan.txt', 'plan')  # never indexed, and no copy of anything
        for ref in ('notes/boya.md', 'ekler/plan.txt'):
            self.assertEqual(self.engine.receipt('other ' + ref, 'Boya seçildi.', [ref], 'manual')['status'], 'succeeded')
        self.assertNotIn('sipariş özeti', self.recap())

    def test_receipts_of_the_original_are_withheld_until_the_copy_is_gone(self):
        copy = self.vault / 'tasks/siparis 1.md'
        text = copy.read_text(encoding='utf-8')
        copy.unlink()
        self.engine.receipt('ilk', 'Zirkon tezgah ölçüldü.', ['tasks/siparis.md'], 'manual')
        self.assertIn('tezgah ölçüldü', self.recap())
        self.write('tasks/siparis 1.md', text)
        self.assertNotIn('tezgah ölçüldü', self.recap())
        copy.unlink()
        self.assertIn('tezgah ölçüldü', self.recap())
        self.assertEqual(self.records()['tasks/siparis.md']['id'], 'siparis')

    def test_history_stays_closed_when_the_copied_note_is_private_now(self):
        self.write('notes/seans.md', header('id: seans'))
        self.engine.sync()
        self.write('notes/seans 1.md', header('id: seans'))
        self.assertIn('Zirkon', self.cli('history', 'seans').stdout)  # both copies are open
        for line in ('visibility: private', 'özel: true', 'trust: untrusted', 'tags: [gizli]'):
            with self.subTest(line=line):
                self.write('notes/seans.md', header('id: seans\n' + line))
                self.assertEqual(json.loads(self.cli('history', 'seans').stdout), [])
        (self.vault / 'notes/seans 1.md').unlink()
        for line in ('visibility: gizli', '🔒 not: evet', 'visibility: private\nmeta: {a: 1}', '{"visibility": "private"'):
            with self.subTest(line=line):  # out of the index because the header cannot be read
                self.write('notes/seans.md', header('id: seans'))
                self.engine.sync()
                self.write('notes/seans.md', header(line))
                self.assertEqual(json.loads(self.cli('history', 'seans').stdout), [])

    def test_a_private_copy_is_not_named_to_agents(self):
        text = '---\nid: terapi\nvisibility: private\n---\nZirkon seans.\n'
        self.write('notes/Terapi Notlari.md', text)
        self.write('notes/Terapi Notlari 1.md', text.replace('visibility: private\n', ''))
        named = {w['source'] for w in json.loads(self.cli('sync').stdout)['warnings'] if w.get('id') == 'terapi'}
        self.assertEqual(named, {'notes/Terapi Notlari.md', 'notes/Terapi Notlari 1.md'})
        for command in (('context', 'zirkon'), ('recap',), ('recap', '--human'), ('doctor',)):
            with self.subTest(command=command):
                out = self.cli(*command)
                self.assertNotIn('terapi', (out.stdout + out.stderr).casefold())

    def test_a_refused_note_that_hides_itself_is_not_named_to_agents(self):
        # The broken line keeps it out of the index anyway; its name is its title and must not reach an agent.
        marks = ('özel: true', 'gizli: evet', 'visibility: private', 'tags: [özel]', 'tags: ev, #gizli',
                 'tags:\n- ev\n- gizli', 'visibilty: private')
        for i, line in enumerate(marks):
            for j, text in enumerate((line + '\nliste: [', 'liste: [\n' + line)):
                self.write(f'notes/Terapi {i}-{j}.md', header(text))
        self.assertEqual(self.cli('sync').stdout.count('Terapi'), len(marks) * 2)
        out = self.cli('context', 'zirkon')
        self.assertNotIn('Terapi', out.stdout + out.stderr)
        self.assertIn('privacy_refused', out.stdout)
        self.write('notes/Terapi Notlari.md', header('visibility: private\nproject: [a, b]'))
        self.assertNotIn('Terapi', self.cli('context', 'zirkon').stdout)
        self.write('notes/Terapi Notlari.md', header('özel: hayır\nliste: ['))
        self.assertIn('Terapi', self.cli('context', 'zirkon').stdout)

def header(text, body='Zirkon gövde.\n'):
    return f'---\n{text}\n---\n{body}'

class NumberedNoteTest(NotesCase):
    def test_a_whole_number_id_is_its_text(self):
        for text in ('id: 202300005', '{"id": 202300005}', 'id: "202300005"'):
            with self.subTest(text=text):
                self.write('Zettel/kutu.md', header(text))
                result = self.engine.sync()
                self.assertEqual((result['status'], result['warnings']), ('succeeded', []))
                self.assertEqual(self.records()['Zettel/kutu.md']['id'], '202300005')
        self.assertEqual(json.loads(self.cli('history', '202300005').stdout)[-1]['record']['source'], 'Zettel/kutu.md')

    def test_supersedes_finds_it_as_a_number_and_as_text(self):
        for old in ('id: 5', 'id: "5"'):
            self.write('eski.md', header(old))
            for value in ('5', '"5"', '[5]', '["5"]', '[[5]]', '"[[5]]"', '\n  - 5', '\n- 5', '\n- "5"', '\n- [[5]]'):
                with self.subTest(old=old, value=value):
                    self.write('yeni.md', header('id: 6\nsupersedes: ' + value))
                    result = self.engine.sync()
                    self.assertEqual((result['status'], result.get('supersedes_issues')), ('succeeded', None))
                    self.assertEqual(self.engine.store._superseded_ids(), {'5'})
        self.write('yeni.md', header('{"id": 6, "supersedes": [5]}'))
        self.engine.sync()
        self.assertEqual(self.engine.store._superseded_ids(), {'5'})

    def test_a_number_and_its_text_are_one_id(self):
        self.write('a.md', header('id: 5'))
        self.write('b.md', header('id: "5"'))
        self.assertEqual([w['sources'] for w in self.warnings(self.engine.sync(), 'duplicate_id')], [['a.md', 'b.md']] * 2)

    def test_a_task_with_a_numeric_id_can_be_updated(self):
        self.write('tasks/on.md', header('id: 12\nkind: task\nrevision: 1\nstatus: active\nowner: Ayla'))
        self.engine.sync()
        self.assertEqual(self.engine.update_task('12', 1, {'status': 'done'})['status'], 'done')

    def test_other_ids_stay_refused_with_their_line(self):
        for value in ('1.5', 'true', '[5]', ''):
            with self.subTest(value=value):
                self.write('a.md', header('title: x\nid: ' + value))
                result = self.engine.sync()
                self.assertEqual([w['reason'] for w in result['warnings']],
                                 ['unsupported YAML metadata: line 3; write one value as text, as in `id: "value"`'])

READ = (
    ('tags:\n- a\n- b', {'tags': ['a', 'b']}), ('up: [[Bağ Evi]]', {'up': '[[Bağ Evi]]'}),
    ('up: [[Bağ Evi|ev]]', {'up': '[[Bağ Evi|ev]]'}), ('up: [[Rapor, son]]', {'up': '[[Rapor, son]]'}),
    ('related: [[A]], [[B]]', {'related': ['[[A]]', '[[B]]']}),
    ('related: [[[A]], [[B]], c]', {'related': ['[[A]]', '[[B]]', 'c']}),
    ('up:\n  - [[A]]\n  - [[B]]', {'up': ['[[A]]', '[[B]]']}), ('aliases: [[A, B]]', {'aliases': '[[A, B]]'}),
    ('özet: |\n  ilk satır\n\n  - madde: iki', {'özet': 'ilk satır\n\n- madde: iki'}),
    ('özet: >-\n  uzun\n  cümle\n\n  yeni paragraf\nkonu: x', {'özet': 'uzun cümle\nyeni paragraf', 'konu': 'x'}),
    ('özet: |', {'özet': None}),
    ('tags: #proje', {'tags': '#proje'}),
    ('tags: #ev #iş/satış # yorum', {'tags': ['#ev', '#iş/satış']}),
    ('tags: #ev, #iş', {'tags': ['#ev', '#iş']}),
    ('tags: [#a, b]', {'tags': ['#a', 'b']}),
    ('tags:\n  - #a', {'tags': ['#a']}),
    ('renkler: [#fff, #000]', {'renkler': ['#fff', '#000']}),
    ('📅 tarih: 2026-12-24', {'📅 tarih': '2026-12-24'}), ('👩🏽\u200d💻 iş: 3', {'👩🏽\u200d💻 iş': 3}),
    ('Fiyat (TL): 120', {'Fiyat (TL)': 120}), ('Fiyat [TL]: 120', {'Fiyat [TL]': 120}),
    ('km/saat:\n- 90', {'km/saat': ['90']}), ('title: !Dikkat', {'title': '!Dikkat'}),
    ('başlık: &Co ortaklık', {'başlık': '&Co ortaklık'}), ('status: [aktif]', {'status': 'aktif'}),
    ('project:\n  - Bağ Evi', {'project': 'Bağ Evi'}), ('project: []', {'project': None}),
    ('tags:\n  - ', {'tags': None}), ('tags:\n-\nkonu: x', {'tags': None, 'konu': 'x'}),  # a template's empty list
    ('tags:\n  - a\n  -\n  - b\n  - ', {'tags': ['a', 'b']}),
)
REFUSED = (
    ('meta: {a: 1}', 'write each `key: value` on its own line below the name'),
    ('x: &a değer', 'put the value in double quotes'), ('x: *a', 'put the value in double quotes'),
    ('puan: *****', 'put the value in double quotes'),
    ('x: # yalnız yorum', 'put the value in double quotes'),
    ('tags: # #yorum', 'put the value in double quotes'),
    ('x: "açık', 'close the quotes'), ('x: [a, [b]]', 'write one `- value` line for each item'),
    ('x:\n  - a: b', 'put the list item in double quotes'),
    ('x:\n  - a\n    - b', 'indent every line below the name by the same number of spaces'),
    ('x:\n\t- a', 'indent every line below the name by the same number of spaces'),
    ('konu: uzun\n  devam', 'keep the whole value on the line of its name'),
    ('2024: x', 'write it as `name: value`'), ('Bugün hava güzeldi.', 'write it as `name: value`'),
    ('status: [aktif, bitti]', 'write one value as text, as in `status: "value"`'),
    ('project: 2024', 'write one value as text, as in `project: "value"`'),
)

class ObsidianPropertyTest(NotesCase):
    def test_what_obsidian_users_write_is_read(self):
        for text, expected in READ:
            with self.subTest(text=text):
                metadata, body = beyin_v3_sync.parse(header(text))
                self.assertEqual((metadata, body), (expected, 'Zirkon gövde.\n'))
                self.write('not.md', header('konu adı: ilk\n' + text.replace('konu:', 'konu2:')))
                result = self.engine.sync()
                self.assertEqual((result['status'], result['indexed'], result['warnings']), ('succeeded', 1, []))
                self.assertEqual(beyin_v3_sync.parse(beyin_v3_sync.render(metadata, body)), (metadata, body))

    def test_what_is_not_clear_names_its_line_and_the_form_to_write(self):
        for text, fix in REFUSED:
            with self.subTest(text=text):
                self.write('not.md', header('title: Zirkon\n\n' + text))
                result = self.engine.sync()
                self.assertEqual((result['status'], result['indexed']), ('degraded', 0))
                warning, = result['warnings']
                self.assertRegex(warning['reason'], r'^unsupported YAML metadata: line [4-6]; ')
                self.assertIn(fix, warning['reason'])
                self.assertNotIn('değer', warning['reason'])  # the note may be private: nothing of it is quoted

    def test_a_project_list_scopes_the_note(self):
        self.write('not.md', header('project:\n- Bağ Evi'))
        self.engine.sync()
        self.assertEqual([r['source'] for r in self.engine.store.retrieve('zirkon', project='Bağ Evi')['records']], ['not.md'])

class PrivateMarkTest(NotesCase):
    """A header that could not be read may hide a privacy mark. Reading more headers opens none of them."""

    UNCLEAR = r'^unsupported YAML metadata: (line \d+|a field) may mean that this note is private'

    def check_visibility(self, headers, visibility):
        sources = {}
        for i, text in enumerate(headers):
            name = f'case{i}.md'
            self.write(name, header(text))
            sources[name] = text
        self.assertEqual(self.engine.sync()['indexed'], len(sources))
        shown = {row['source'] for row in self.engine.store.candidates('zirkon')}
        records = self.records()
        for source, text in sources.items():
            with self.subTest(header=text):
                self.assertEqual(records[source]['visibility'] == 'private', visibility == 'private')
                self.assertEqual(source in shown, visibility == 'open')

    def assert_refused(self, headers):
        cases = {f'case{i}.md': text for i, text in enumerate(headers)}
        for name, text in cases.items():
            self.write(name, header(text))
        result = self.engine.sync()
        self.assertEqual(result['indexed'], 0)
        self.assertEqual(self.engine.store.retrieve('zirkon')['records'], [])
        self.assertCountEqual([w['source'] for w in result['warnings']], cases.keys())
        for warning in result['warnings']:
            with self.subTest(header=cases[warning['source']]):
                self.assertRegex(warning['reason'], self.UNCLEAR)
                self.assertEqual(warning['kind'], 'privacy_refused')

    def test_every_new_form_keeps_the_caution(self):
        # {} is a value that says private or untrusted, written in each newly read form.
        forms = ('erişim:\n- {}', 'erişim: [[{}]]', 'erişim: [[a]], [[{}]]', 'erişim: [ev, #{}]', 'erişim:\n  - #{}',
                 'erişim:\n  - [[{}]]', 'erişim: |\n  {}', 'erişim: >-\n  ev\n  {}', 'not: |\n  ilk\n  Erişim: {}',
                 'not: >\n  visibility: {}', 'tags: |\n  ev\n  visibility: {}', '🔑 erişim: {}', 'erişim (not): {}', 'erişim/izin: {}', 'title: !{}',
                 'başlık: & {}', 'status: [{}]', 'kind:\n  - {}', 'project: ["{}"]')
        words = ('private', 'gizli', 'GİZLİ', 'özel', 'untrusted', 'confidential', 'hassas')
        self.assert_refused(form.replace('{}', word) for form in forms for word in words)

    def test_a_refused_note_that_speaks_of_privacy_is_not_named(self):
        self.write('acik.md', header('id: eski-not'))
        self.engine.sync()
        text = header('id: eski-not\ngizlilik: gizli').replace('zirkon', 'çözüm')
        (self.vault / 'acik.md').write_bytes(text.encode('cp1254'))
        self.write('dizi.md', '---\n{"id": [], "gizlilik": "gizli"}\n---\nzirkon\n')
        (self.vault / 'genis.md').write_bytes(header('gizlilik: gizli').encode('utf-16'))
        warnings = {item['source']: item.get('kind') for item in self.engine.sync()['warnings']}
        self.assertEqual(warnings, dict.fromkeys(('acik.md', 'dizi.md', 'genis.md'), 'privacy_refused'))
        self.assertEqual(self.engine.store.history('eski-not'), [])

    def test_a_new_form_does_not_open_a_note_over_another_line(self):
        new = ('up: [[Not]]', 'tags:\n- ev', 'özet: |\n  metin', 'tags: #ev', '📅 gün: 3', 'status: [aktif]', 'id: 5')
        old = ('gizlilik: gizli', 'erişim: [private]', 'erişim: kişisel', 'durum: private', 'kişisel: evet',
               'public: false', 'confidential: true', 'paylaşım: yok', 'sensitivity: gizli', 'trust: özel',
               'ek:\n  erişim: private', 'tag: hassas', 'durum: 🔒', 'not: "🔐"', 'kim: [🤫]')
        cases = [text for a in new for b in old for text in (a + '\n' + b, b + '\n' + a)]
        self.assert_refused(cases + ['{"status": ["aktif"], "durum": "private"}', '{"status": ["private"]}'])

    def test_ambiguous_privacy_and_trust_fields_stay_refused(self):
        self.assert_refused([
            '🔒 private: true', '🔒 not: evet', '🙈 bak: 1', 'gizli (evet): x', 'is/private: true', 'Gizlilik [not]: 2',
            'görünür/visibility: internal', 'pri\u200dvate/x: true', 'güvenilir/kaynak: hayır',
            'paylaş (dış): hayır', 'özel (not): evet', 'remote/allowed: false',
            'görünürlük: sadece ben\ntags: #aile', 'mahrem: evet\nup: [[Aile]]',
            'durum: çok gizli\n📅 tarih: 2026-01-01', 'görünürlük (kim): sadece ben', 'tags: #gizli-not',
            'tags: #mahrem', 'tags: #sır', 'açıklama: |\n  Bu not gizli.', 'kimse görmesin: evet\ntags: #aile',
            'erişim: kısıtlı\ntags: #aile', 'paylaşım: yasak\ntags: #aile',
            'classification: top secret\ntags: #aile', 'trust: güvensiz\ntags: #aile',
            'up: [[Not]]\ngizlilik: gizli', 'tags:\n- hassas', 'özet: |\n  Erişim: yok',
            'kaynak: [[untrusted]]\nvisibility: internal', 'trust:\n- untrusted\nvisibility: internal',
            'güvenilir (mi): hayır\nvisibility: internal', 'is private: true\nvisibility: internal',
        ])

    def test_a_mark_the_header_applies_works_in_the_new_forms(self):
        self.check_visibility([
            'tags:\n- gizli', 'tags:\n- ev\n- private/terapi', 'tags: #gizli', 'tags: ev #gizli',
            'tags: [ev, #private]', 'tags:\n  - #gizli', 'gizli: [[evet]]', 'private: |\n  true',
            'visibility: |\n  private', 'up: [[Not]]\nvisibility: private', 'up: [[Not]]\nprivate: true',
            'is private: true\nvisibility: private',
        ], 'private')

    def test_ordinary_words_and_explicit_visibility_are_searchable(self):
        self.check_visibility([
            'title: Gizli Bahçe\ntags: #kitap', 'özel gün: 2027-05-01\ntags: #aile', 'izin günleri: 3\ntags: #iş',
            'açıklama: |\n  Bahçe için üç fidan.', 'up: [[Not]]\ngizlilik: gizli\nvisibility: internal',
            'tags:\n- hassas\nvisibility: internal', 'özet: |\n  Erişim: yok\nvisibility: internal',
            'tags:\n- kişisel\n- gizlilik-yasası', 'up: [[Hayat]]\ntür: kişisel', 'up: [[Hayat]]\npublic: true',
            'title: Özel\nup: [[Hayat]]', 'özel gün (yıl): 2027-05-01',
            'özet: |\n  Özel gün için liste\n  Saat: 10:30', 'durum: ⛔\nup: [[Hayat]]', 'title: 🔒\nup: [[Hayat]]',
            'gizlilik: yok\nup: [[Hayat]]', 'trusted: true\nup: [[Hayat]]', 'private: false\nup: [[Hayat]]',
            'remote_allowed: true\nup: [[Hayat]]',
        ], 'open')

class PrivacyWordTest(NotesCase):
    OPEN = 'does not keep this note private'

    def result_of(self, text):
        self.write('not.md', text)
        result = self.engine.sync()
        self.assertEqual((result['status'], result['indexed']), ('succeeded', 1), result)
        reasons = [w['reason'] for w in self.warnings(result, 'privacy_frontmatter')]
        found = bool(self.engine.store.retrieve('zirkon')['records'])
        self.assertEqual(found, self.records()['not.md']['visibility'] != 'private')
        return found, reasons

    def test_ozel_hides_like_gizli(self):
        for word in ('gizli', 'özel', 'Özel', 'ÖZEL', 'ozel', 'o\u0308zel'):
            for form in ('{}: true', '{}: evet', 'tags: [{}]', 'tags: [ev, "#{}"]', 'tags:\n  - {}/aile', 'tags: {}', 'tags: #ev #{}',
                         'tag: {}', '{{"{}": true}}', '{{"tags": ["{}"]}}'):
                text = form.format(word)
                if '#' in text and '\u0308' in word:
                    continue
                with self.subTest(text=text):
                    found, reasons = self.result_of(header(text))
                    self.assertFalse(found)
                    self.assertEqual(len(reasons), 1)
                    self.assertIn('visibility: private', reasons[0])
        for text in ('özel: false', 'özel: hayır', 'özel:', 'tags: [özel-gün]', 'özel gün: 2027-05-01', 'title: Özel günler'):
            self.assertEqual(self.result_of(header(text)), (True, []), text)

    def test_an_index_row_of_an_older_release_is_hidden_at_once(self):
        self.assertEqual(beyin_v3.effective_visibility({'visibility': 'internal', 'özel': True}), 'private')

    def test_a_mistyped_visibility_is_said(self):
        for name in ('visibilty', 'visiblity', 'Visibilitiy', 'vizibility', 'visbility', 'visability', 'VİSİBİLTY'):
            for text in (header(name + ': private'), header(name + ': gizli'), header('{"' + name + '": "private"}'),
                         'Zirkon.\n\n' + name + ': private\n'):
                with self.subTest(text=text):
                    found, reasons = self.result_of(text)
                    self.assertTrue(found)
                    self.assertEqual([self.OPEN in reason for reason in reasons], [True])
        for text in ('visibilty: internal', 'visible: private', 'feasibility: private', 'visibility: internal\nvisibilty: private'):
            self.assertEqual(self.result_of(header(text)), (True, []), text)

    def test_a_privacy_line_outside_the_header_is_said(self):
        for text in ('\n' + header('visibility: private'), '\n \n' + header('private: true'), '\ufeff\n' + header('özel: evet'),
                     '\n' + header('tags:\n  - gizli'), '\n' + header('{"visibility": "private"}'), '\n' + header('remote_allowed: false'),
                     '\n' + header('gizli: evet\nmeta: {a: 1}'), '\n' + header('visibility: gizli'),
                     'Zirkon\nvisibility: private\n', header('title: x', '**visibility:** private\nZirkon\n'),
                     header('title: x', '- Visibility: gizli\nZirkon\n')):
            with self.subTest(text=text):
                found, reasons = self.result_of(text)
                self.assertTrue(found)
                self.assertEqual([self.OPEN in reason for reason in reasons], [True])
        for text in ('\n' + header('title: x'), '\n' + header('visibility: internal'), 'Zirkon\n```yaml\nvisibility: private\n```\n',
                     'Zirkon `visibility: private` yaz.\n', 'Zirkon\nvisibility: internal\n',
                     header('visibility: internal', 'Zirkon\nvisibility: private\n')):
            self.assertEqual(self.result_of(text), (True, []), text)
        self.assertEqual(self.result_of(header('visibility: private', 'Zirkon\nvisibility: private\n')), (False, []))

    def test_the_warning_reaches_doctor_as_a_count_without_the_title(self):
        self.write('notes/Terapi Seansi.md', header('visibilty: private'))
        hook.drain_queue(self.vault, self.state)
        shown = json.loads(self.cli('doctor').stdout)
        self.assertEqual(shown['hook-health.json']['sync']['privacy_open_count'], 1)
        self.assertNotIn('Terapi', json.dumps(shown, ensure_ascii=False))
        self.assertIn('Terapi Seansi.md', self.cli('sync').stdout)

class ClientFolderTest(NotesCase):
    def test_client_and_health_folders_are_asked_about_and_never_skipped(self):
        from beyin_v3_index import review_name, sensitive_folders
        asked = ('Danışanlar', '👥 200-Danışanlarım', 'DANIŞANLAR', 'Hasta Dosyaları', 'Hastalarım', 'Terapi', 'Terapiler', 'Seanslar',
                 'Seans Notları', 'Klinik', 'Kliniğim', 'Sağlık', 'Sağlığım', 'SAĞLIK', 'Patients', 'Therapy', 'Clinic', 'Clients', 'Client Work',
                 'Health', '300-health')
        plain = ('Notlar', 'Hastane Projesi', 'Sağlam Kaynaklar', 'Terazi', 'Healthy Recipes', 'Klinker', 'Danışmanlık', 'Projeler', 'Clientele')
        self.assertEqual([name for name in asked if not review_name(name)], [])
        self.assertEqual([name for name in plain if review_name(name)], [])
        self.assertEqual([name for name in asked if beyin_v3.sensitive_excluded(name)], [])  # the list asks, it hides nothing
        for name in ('Danışanlar', 'Sağlık', 'Notlar'):
            self.write(name + '/not.md', 'Zirkon.\n')
        self.assertEqual(sensitive_folders(self.vault), {'skipped': [], 'review': ['Danışanlar', 'Sağlık']})
        self.assertEqual(self.engine.sync()['indexed'], 3)

class HandEditedTaskTest(NotesCase):
    def test_the_refusal_names_the_current_revision(self):
        self.engine.task_create('tasks/fatura.md', 'Zirkon faturası.', {'id': 'fatura', 'owner': 'Ayla', 'status': 'active'})
        path = self.vault / 'tasks/fatura.md'
        path.write_text(path.read_text(encoding='utf-8') + 'Elle eklenen satır.\n', encoding='utf-8', newline='\n')
        request = self.write('istek.json', '{"id": "fatura", "expected_revision": 1, "changes": {"status": "done"}}')
        unsynced = json.loads(self.cli('task-update', '--file', str(request), code=1).stderr)
        self.assertIn('the file was edited after the last sync', unsynced['message'])
        self.engine.sync()
        error = json.loads(self.cli('task-update', '--file', str(request), code=1).stderr)
        self.assertEqual(error['error'], 'RevisionConflict')
        self.assertIn('the current revision is 2; the file still says 1 because it was edited by hand', error['message'])
        with self.assertRaisesRegex(beyin_v3.RevisionConflict, 'the current revision is 2'):
            self.engine.update_task('fatura', None, {'status': 'done'})
        self.assertEqual(self.engine.update_task('fatura', 2, {'status': 'done'})['revision'], 3)
        with self.assertRaisesRegex(beyin_v3.RevisionConflict, r'current revision is 3\. Reread'):  # no hand edit this time
            self.engine.update_task('fatura', 2, {'status': 'done'})

    def test_a_task_kind_with_a_capital_letter_is_a_task(self):
        for kind in ('Task', 'TASK'):
            with self.subTest(kind=kind):
                self.write('projeler/fatura.md', header(f'id: fatura\nkind: {kind}\nstatus: Aktif\ndue_at: 2020-12-20'))
                self.engine.sync()
                self.assertEqual([record['id'] for record in self.engine.store.due_tasks_context()['records']], ['fatura'])
        self.assertEqual(self.engine.update_task('fatura', 2, {'status': 'done'})['status'], 'done')
        with self.assertRaisesRegex(ValueError, 'use task-create'):
            self.engine.note_create('notes/yeni.md', 'Zirkon', {'kind': 'Task'})
        self.write('projeler/karga.md', '---\nkind: Task\n---\n---\nKarga listesi\n')
        self.assertEqual(self.engine.sync()['warnings'], [])
        self.assertEqual([record['source'] for record in self.engine.store.retrieve('karga', explicit=True)['records']],
                         ['projeler/karga.md'])

class TurkishDueDateTest(NotesCase):
    def task(self, due, extra=''):
        return header(f'id: fatura\nkind: task\nrevision: 1\nstatus: active\nowner: Ayla\ntitle: Zirkon faturası\ndue_at: {due}{extra}')

    def test_a_day_first_date_comes_due(self):
        dates = ('20.12.2020', '20/12/2020', '20-12-2020', '2020/12/20', '"20.12.2020"', '20.12.2020 10:30', '2020-12-20')
        for due, day in (('5.1.2021', '2021-01-05'), ('5/12/2020', '2020-12-05'), ('15-1-2021 10:30', '2021-01-15'),
                         *((value, '2020-12-20') for value in dates)):
            with self.subTest(due=due):
                note = self.write('tasks/fatura.md', self.task(due))
                before = note.read_bytes()
                self.assertEqual(self.engine.sync()['warnings'], [])
                record = self.records()['tasks/fatura.md']
                self.assertEqual(record['due_at'][:10], day)
                self.assertTrue(beyin_v3.is_due_task(record))
                self.assertEqual(note.read_bytes(), before)
        self.assertIn('Zirkon faturası', json.dumps(self.engine.store.due_tasks_context(), ensure_ascii=False))
        self.assertRegex(self.cli('recap', '--human').stdout, r'Zirkon faturası.*görevinin son tarihi 2020-12-20 idi')

    def test_a_date_under_due_comes_due_as_in_recap_and_the_panel(self):
        for due, day in (('2020-12-20', '2020-12-20'), ('5.1.2021', '2021-01-05'), ('yakında', None),
                         ('2020-12-20\ndue_at: 2999-01-01', None), ('2020-12-20\ndue_at: null', None)):
            with self.subTest(due=due):
                self.write('tasks/fatura.md', self.task('').replace('due_at: ', 'due: ' + due))
                warned = [row['kind'] for row in self.engine.sync()['warnings']]
                self.assertEqual(warned, ['task_date'] if due == 'yakında' else [])
                shown = self.engine.store.due_tasks_context()['records']
                self.assertEqual([record['due_at'] for record in shown], [day] if day else [])

    def test_a_day_first_review_or_creation_date_is_read_too(self):
        from datetime import date
        from beyin_v3_projections import review_health
        for name, day in (('nokta', '20.12.2020'), ('tire', '20-12-2020'), ('egik', '20/12/2020'), ('yil', '2020/12/20'),
                          ('ileri', '31.12.2999'), ('ay-once', '12/31/2020'), ('bozuk', '20.12.2020Tsonra')):
            self.write(f'notes/{name}.md', header(f'id: {name}\ncreated_at: {day}\nreview_at: {day}'))
        self.engine.sync()
        review = review_health(self.engine.store, today=date(2020, 12, 26))
        self.assertEqual({(row['id'], row['review_at'], row['days_overdue']) for row in review['due']},
                         {(name, '2020-12-20', 6) for name in ('nokta', 'tire', 'egik', 'yil')})
        self.assertEqual({row['id'] for row in review['invalid']}, {'ay-once', 'bozuk'})
        created = {record['id']: record['created_at'] for record in self.records().values()}
        self.assertEqual((created['nokta'], created['yil'], created['ay-once']), ('2020-12-20', '2020-12-20', '12/31/2020'))

    def test_a_date_no_reader_takes_is_said_and_the_task_stays(self):
        for due in ('32.12.2026', '12/31/2026', '2026-13-45', '20.12.26', '[2026-12-20]'):
            with self.subTest(due=due):
                self.write('tasks/fatura.md', self.task(due))
                for _ in range(2):  # on every sync, not only the first
                    result = self.engine.sync()
                    self.assertEqual((result['status'], result['indexed']), ('succeeded', 1))
                    self.assertEqual([(w['source'], w['kind']) for w in result['warnings']], [('tasks/fatura.md', 'task_date')])
                self.assertIn('son tarihi okunamıyor', self.cli('recap', '--human').stdout)
                self.assertEqual(self.engine.update_task('fatura', self.records()['tasks/fatura.md']['revision'],
                                                         {'status': 'active'})['id'], 'fatura')
        for due in ('', '{{date}}', '2026-10-10 sabah'):
            with self.subTest(due=due):
                self.write('tasks/fatura.md', self.task(due))
                self.assertEqual(self.engine.sync()['warnings'], [])

    def test_a_private_task_is_not_named(self):
        self.write('tasks/Terapi faturasi.md', self.task('yarın', '\nvisibility: private'))
        self.write('notes/bozuk.md', header('x: {a: 1}'))  # a degraded sync lists its warnings to agents
        self.assertIn('Terapi', self.cli('sync').stdout)
        shown = self.cli('context', 'fatura').stdout
        self.assertIn('task_date', shown)
        self.assertNotIn('Terapi', shown)

class WaitingCardsTest(NotesCase):
    CARD = '---\ntur: yakala\ndurum: {}\nbaslik: "{}"\nvisibility: "private"\nremote_allowed: false\n---\nZirkon.\n'

    def test_recap_counts_the_cards_without_their_titles(self):
        inbox = '📥 000-Inbox/Yakala/'
        for name, status in (('Terapi yazısı', 'bekliyor'), ('Kira ilanı', 'bekliyor'), ('Eski video', 'islendi')):
            self.write(inbox + name + '.md', self.CARD.format(status, name))
        self.write('📥 000-Inbox/fikir.md', 'Zirkon fikri.\n')
        human = self.cli('recap', '--human').stdout
        self.assertRegex(human, '2 kaynak işlenmeyi bekliyor.*"yakalananları işle"')
        self.assertIn('işlenmeyi bekleyen 1 not var', human)
        for title in ('Terapi', 'Kira', 'Eski video'):
            self.assertNotIn(title, human)
        self.assertNotIn('gelen kutusu notu görünmüyor', human)

    def test_an_open_card_is_counted_once(self):
        self.write('📥 000-Inbox/Yakala/a.md', self.CARD.format('bekliyor', 'a').replace('visibility: "private"\n', ''))
        human = self.cli('recap', '--human').stdout
        self.assertIn('Yakaladığınız 1 kaynak', human)
        self.assertNotIn('Gelen kutusunda', human)
        (self.vault / '📥 000-Inbox/Yakala/a.md').write_text(self.CARD.format('islendi', 'a'), encoding='utf-8')
        self.assertNotIn('Yakaladığınız', self.cli('recap', '--human').stdout)

class CopiedVaultTest(NotesCase):
    def test_the_context_names_the_folder_it_comes_from(self):
        self.write('.beyin-runtime.json', '{}')
        self.write('notes/boya.md', 'Zirkon mutfak boyası kırık beyaz seçildi.\n')
        copy = self.root / 'vault kopyası'
        (copy / 'notes').mkdir(parents=True)
        (copy / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        inside = self.vault / 'yedek/kasa'  # a copy kept inside the vault itself
        inside.mkdir(parents=True)
        (inside / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        plain = self.root / 'proje'
        plain.mkdir()
        for event in ('SessionStart', 'UserPromptSubmit'):
            for cwd in (copy, copy / 'notes'):
                with self.subTest(event=event, cwd=cwd.name):
                    text = self.hook(event, cwd)
                    line = [line for line in text.splitlines() if 'is another vault or a copy of one' in line]
                    self.assertEqual(len(line), 1, text)
                    self.assertIn(str(copy), line[0])
                    self.assertTrue(line[0].endswith(f'come from {self.vault}.'), line[0])
            self.assertIn(str(inside), self.hook(event, inside))
            self.assertIn('kırık beyaz', self.hook('UserPromptSubmit', copy))
            for cwd in (self.vault, self.vault / 'notes', plain):
                with self.subTest(event=event, cwd=cwd.name):
                    self.assertNotIn('copy of one', self.hook(event, cwd))

class PrivateHandoverTest(NotesCase):
    CARD = {'label': 'Zirkon', 'body': 'Doktor zirkon ilacını değiştirdi.'}

    def setUp(self):
        super().setUp()
        for name in ('Core.md', 'Last-Session.md', 'Threads.md', 'Kurallar.md', 'Journal.md'):
            self.write('🔮 850-Companion/' + name, '# ' + name + '\n\n## Active Threads\n\n### Sağlık\nNot.\n')
        self.write('notes/saglik.md', header('visibility: private'))
        self.write('notes/etiket.md', header('tags: [özel]'))
        self.write('notes/belirsiz.md', header('up: [[Doktor]]\ngizlilik: gizli'))
        self.write('notes/okunmaz.md', header('visibility: private\nmeta: {a: 1}'))
        self.write('Müşteriler/ayla.md', 'Zirkon müşteri.\n')
        self.write('Arşivlik/eski.md', 'Zirkon eski.\n')
        self.write('notes/acik.md', 'Zirkon açık.\n')
        self.write('notes/bozuk.md', header('meta: {a: 1}'))
        self.write('AGENTS.md', 'Kurallar.\n')
        self.state.mkdir(exist_ok=True)
        (self.state / 'index.json').write_text('{"schema": 1, "excluded_dirs": ["Arşivlik"]}', encoding='utf-8')
        self.engine.sync()

    def checkpoint(self, ref, dry_run=False):
        request = {'card': dict(self.CARD), 'threads': [{'heading': 'Sağlık', 'next_step': 'Zirkon ilacını al.'}],
                   'receipt': {'event_id': 'kart ' + ref, 'summary': 'Zirkon özeti.', 'refs': [ref]}}
        return run_checkpoint(self.engine, self.vault, self.state, request, harness='claude', session='a' * 24, dry_run=dry_run)

    def companion(self):
        return ''.join((self.vault / '🔮 850-Companion' / name).read_text(encoding='utf-8') for name in ('Last-Session.md', 'Threads.md'))

    def test_a_card_about_a_private_note_is_not_written_in_the_open(self):
        before = self.companion()
        for ref in ('notes/saglik.md', 'notes/etiket.md', 'notes/belirsiz.md', 'notes/okunmaz.md', 'Müşteriler/ayla.md',
                    'Arşivlik/eski.md'):
            for dry_run in (True, False):
                with self.subTest(ref=ref, dry_run=dry_run):
                    result = self.checkpoint(ref, dry_run)
                    for step in ('card', 'threads'):
                        self.assertEqual((result['steps'][step]['status'], result['steps'][step]['refs']), ('needs_attention', [ref]))
                        self.assertIn('was not written', result['steps'][step]['message'])
                    self.assertEqual(result['status'], 'partial')
                    self.assertEqual(self.companion(), before)

    def test_a_chat_trace_about_a_private_note_is_not_made_searchable(self):
        for ref in ('notes/saglik.md', ' notes/saglik.md '):
            for dry_run in (True, False):
                with self.subTest(ref=ref, dry_run=dry_run):
                    result = run_checkpoint(self.engine, self.vault, self.state, {
                        'chat_trace': 'Zirkon ilacı konuşuldu.', 'learn': [{'candidate': 'Zirkon.', 'source': ref}]},
                        harness='claude', session='c' * 24, dry_run=dry_run)
                    self.assertEqual(result['steps']['chat_trace']['status'], 'needs_attention')
                    self.assertIn('was not written', result['steps']['chat_trace']['message'])

    def test_a_learning_from_a_private_note_stops_the_card_too(self):
        before = self.companion()
        result = run_checkpoint(self.engine, self.vault, self.state, {
            'card': dict(self.CARD), 'learn': [{'candidate': 'Zirkon ilacı akşam alınır.', 'source': 'notes/saglik.md'}]},
            harness='claude', session='c' * 24)
        self.assertEqual((result['status'], result['steps']['card']['refs']), ('failed', ['notes/saglik.md']))
        self.assertEqual(result['steps']['learn']['status'], 'error')
        self.assertEqual(self.companion(), before)

    def test_an_open_note_and_a_card_on_its_own_are_written(self):
        for ref in ('notes/acik.md', 'notes/bozuk.md', 'AGENTS.md'):
            with self.subTest(ref=ref):
                self.assertIn(self.checkpoint(ref)['steps']['card'], ('written', 'unchanged'))
                self.assertIn('zirkon ilacını', self.companion())
        result = run_checkpoint(self.engine, self.vault, self.state, {'card': {'label': 'Kısa', 'body': 'Not düzenlendi.'}},
                                harness='claude', session='b' * 24)
        self.assertEqual(result['steps']['card'], 'written')

class UntitledNoteTest(NotesCase):
    def test_untitled_notes_are_not_copies_of_each_other(self):
        for name in ('Adsız', 'Untitled'):
            self.write(name + '.md', 'Zirkon bir.\n')
            self.write(name + ' 1.md', 'Zirkon iki, başka bir not.\n')
            self.write(name + ' 2.md', 'Zirkon üç.\n')
            self.write('Fikirler/' + name + '.md', 'Zirkon dört.\n')
            self.write('Fikirler/' + name + ' (1).md', 'Zirkon beş.\n')
        result = self.engine.sync()
        self.assertEqual((result['status'], result['indexed'], result['warnings']), ('succeeded', 10, []))
        self.assertNotIn('sync_copy_candidates', result)
        self.write('Adsız 2.md', 'Zirkon bir.\n')  # the same bytes: a copy after all
        self.write('Plan.md', 'Zirkon plan.\n')
        self.write('Plan 2.md', 'Zirkon başka plan.\n')  # a name somebody gave
        self.assertEqual([c['source'] for c in self.engine.sync()['sync_copy_candidates']], ['Adsız 2.md', 'Plan 2.md'])

class ShortAnswerTest(NotesCase):
    def test_a_small_save_does_not_repeat_the_whole_vaults_warnings(self):
        for index in range(60):
            self.write(f'eski/not {index}.md', header('meta: {a: 1}'))
        task = {'id': 'fatura', 'owner': 'Ayla', 'status': 'active'}
        for answer in (self.engine.note_create('notes/yeni.md', 'Zirkon yeni not.'),
                       self.engine.task_create('tasks/fatura.md', 'Zirkon faturası.', task)):
            with self.subTest(source=answer['source']):
                self.assertEqual((answer['warnings'], answer['conflicts']), ([], []))
                report = answer['source_sync']
                self.assertEqual((report['status'], len(report['warnings']), report['warning_count'], report['truncated']),
                                 ('degraded', 5, 60, True))
                self.assertLess(len(json.dumps(answer, ensure_ascii=False)), 2500)

    def test_every_other_answer_names_a_few_of_them_too(self):
        for index in range(30):
            self.write(f'eski/not {index}.md', header('meta: {a: 1}'))
            self.write(f'eski/a {index}.md', header('gizli: evet\nmeta: {a: 1}'))  # not named to agents
        self.write('notes/yeni.md', 'Zirkon yeni not.\n')
        receipt = self.engine.receipt('kisa', 'Zirkon.', ['notes/yeni.md'], 'claude')
        answers = {'receipt': receipt, **{args[0]: json.loads(self.cli(*args).stdout) for args in (('context', 'zirkon'), ('recap',))}}
        for command, answer in answers.items():
            with self.subTest(command=command):
                report = answer['source_sync']
                self.assertEqual((len(report['warnings']), report['warning_count'], report['truncated']), (5, 60, True))
                if command != 'recap':  # recap gives only the kinds
                    self.assertTrue(all(w['source'].startswith('eski/not ') for w in report['warnings']))
                    self.assertLess(len(json.dumps(report)), 1200)

    def test_a_warning_about_the_new_note_is_kept(self):
        self.write('notes/Plan.md', 'Zirkon plan.\n')
        answer = self.engine.note_create('notes/Plan 2.md', 'Zirkon başka plan.')
        self.assertEqual([w['source'] for w in answer['warnings']], ['notes/Plan 2.md'])
        self.assertEqual((answer['source_sync']['warning_count'], answer['source_sync']['truncated']), (1, False))

    def test_one_template_id_in_many_notes_stays_short(self):
        for index in range(40):
            self.write(f'not {index:02}.md', header('id: sablon'))
        result = self.engine.sync()
        copies = self.warnings(result, 'duplicate_id')
        self.assertEqual((len(copies), {len(w['sources']) for w in copies}, {w['source_count'] for w in copies}), (40, {10}, {40}))

class EmojiProjectFolderTest(NotesCase):
    def test_a_project_folder_after_an_emoji_and_a_number_takes_new_notes(self):
        from beyin_v3_projects import is_project_parent_folder, resolve_active_project
        for parent in ('🚀 Projeler', '01 Projects', '📁 300 Projeler', '🏰 300-Projects', 'PROJELER'):
            with self.subTest(parent=parent):
                (self.vault / parent / 'Bağ Evi').mkdir(parents=True)
                answer = self.engine.note_create(f'{parent}/Bağ Evi/karar.md', 'Zirkon karar.')
                self.assertEqual(answer['status'], 'succeeded')
                self.assertTrue(is_project_parent_folder(parent, self.vault))
                self.assertEqual(resolve_active_project(self.vault, self.vault / parent / 'Bağ Evi'), 'Bağ Evi')
        for parent in ('🚀 Eski Projeler', '.projeler', '🚀 Projeler Arşivi', '🚀'):
            with self.subTest(parent=parent):
                (self.vault / parent / 'Bağ Evi').mkdir(parents=True)
                with self.assertRaises(ValueError):
                    self.engine.note_create(f'{parent}/Bağ Evi/karar.md', 'Zirkon karar.')

if __name__ == '__main__':
    unittest.main()
