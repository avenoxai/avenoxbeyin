from contextlib import closing
from datetime import date, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
RESEARCH = ROOT / 'extras/ruya/research'
for _p in (str(RESEARCH), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import beyin_v3 as v3
from beyin_v3_checkpoint import run_checkpoint
import beyin_v3_companion as companion
import beyin_v3_dedupe as dedupe
import beyin_v3_lint as lint
import beyin_v3_notes as notes
import beyin_v3_passage as passage
import beyin_v3_projections as projections
import beyin_v3_recap as recap
import beyin_v3_references as references
from beyin_v3_sync import SyncEngine, parse
import beyin_v3_triage as triage
from corpus import Corpus
from tests import v3_passage_test

def nfd(text):
    return unicodedata.normalize('NFD', text)

class SpacedPropertyTest(unittest.TestCase):
    def test_spaced_names_read_like_the_same_json_key(self):
        for header, expected in (
                ('son tarih: 2027-01-15', {'son tarih': '2027-01-15'}),
                ('Ödeme günü 2: 5', {'Ödeme günü 2': 5}),
                ('due date:', {'due date': None}),
                ('ilgili kişiler:\n  - Ayşe\n  - "Can"', {'ilgili kişiler': ['Ayşe', 'Can']}),
                ('ek bilgi:\n  oda: 3', {'ek bilgi': {'oda': 3}}),
                ('facts:\n  kira bedeli: 18500\n  oda: 3\n  son ödeme günü: "5"', {'facts': {'kira bedeli': 18500, 'oda': 3, 'son ödeme günü': '5'}}),
                ('toplantı notu: saat 10: salon', {'toplantı notu': 'saat 10: salon'})):
            with self.subTest(header=header):
                metadata, body = parse(f'---\n{header}\n---\nGövde.\n')
                self.assertEqual((metadata, body), (expected, 'Gövde.\n'))
                self.assertEqual(parse(f'---\n{json.dumps(expected)}\n---\nGövde.\n')[0], expected)

    def test_text_that_is_not_a_property_stays_refused(self):
        for header in ('saat bilgisi 10:30', 'bir satır düz yazı', '2 tarih: x', 'son, tarih: x',
                       'son tarih : x', 'son\ttarih: x'):
            with self.subTest(header=header), self.assertRaises(ValueError):
                parse(f'---\n{header}\n---\nGövde.\n')
        with self.assertRaisesRegex(ValueError, 'unsupported YAML metadata: line 3 repeats the field of line 2;'):
            parse('---\nson tarih: a\nson tarih: b\n---\nGövde.\n')

    def test_spaced_name_with_a_privacy_or_trust_word_stays_refused(self):
        # Such a key is no gate, and the note was never indexed: an update must not open it.
        for key in ('is private', 'Gizli not', 'GİZLİ NOT', 'note visibility', 'trust level', 'not trusted',
                    'untrusted source', 'remote allowed', 'Remote  Allowed', 'is-private note',
                    'my remote_allowed flag'):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "private or untrusted.*visibility: private"):
                parse(f'---\n{key}: true\n---\nGövde.\n')

    def test_spaced_property_that_says_private_stays_refused(self):
        for header in ('Gizlilik düzeyi: yüksek', 'privacy level: 3', 'erişim izni: private', 'Erişim izni: "GİZLİ"',
                       'note status: untrusted', "kimler görür: 'private'  # aile"):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, 'private or untrusted'):
                parse(f'---\n{header}\n---\nGövde.\n')
        for header in ('erişim izni:\n  - private', 'erişim izni: [internal, "GİZLİ"]', 'etiket listesi: ["#private", ev]',
                       'etiket listesi:\n  - gizli/aile', 'not durumu: [untrusted]', 'erişim izni: private, aile',
                       'erişim izni: Private.', 'erişim izni: "#gizli"', 'erişim izni: {{private}}',
                       'erişim izni: "\\u0070rivate"', 'erişim izni: priv\u200bate', 'erişim izni: ｐrivate', 'erişim izni: özel',
                       'ek bilgi:\n  gizli: true', 'ek bilgi:\n  durum: private', 'ek bilgi:\n  kimler: [private]',
                       'ek bilgi:\n  private:', 'facts:\n  gizli mi: evet', 'facts:\n  oda: 3\n  erişim izni: private',
                       'facts:\n  kira bedeli: 5\nerişim: private', 'facts:\n  saat bilgisi 10:30', 'facts:\n  kira bedeli: 5\n  kira bedeli: 6',
                       'ｐrivate note: true', 'gizlidir bu: evet', 'güvenilmez kaynak: evet',
                       'trustworthy source: no', 'remoteallowed bu: false', 'confidential note: 1', 'hassas bilgi: var',
                       'Özel not: evet', 'kişisel not: true', 'not public: true', 'public mi: hayır', 'paylaşım izni: yok',
                       'access level: none', 'sensitivity level: high', 'Uzak gönderim: hayır', 'web e gönderme: yok',
                       'remote upload: false', 'erişim izni: kişiye özel', 'erişim izni: ["Kişiye  Özel"]',
                       'son tarih: x\nerişim izni: [private]'):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, 'unsupported YAML metadata'):
                parse(f'---\n{header}\n---\nGövde.\n')
        for header in ('özel gün: 2027-05-01', 'kişisel gelişim: kitap listesi', 'güvenlik kodu yeri: çekmece',
                       'erişim izni: herkes', 'public url: https://example.com', 'konu listesi: [private equity, ev]',
                       'konu adı: private equity', 'özel gün: 5 Mayıs', 'proje adı: Özel Okul Sitesi', 'Uzak gönderim: evet',
                       'web e gönderme: var', 'gönderim tarihi: 2027-01-15', 'remote work: Salı', 'upload date: 2027-01-15',
                       'hediye türü: kişiye özel kupa'):
            with self.subTest(header=header):
                self.assertEqual(len(parse(f'---\n{header}\n---\nGövde.\n')[0]), 1)

    def assert_kept_out(self, note):
        try:
            self.assertEqual(parse(note)[0].get('visibility'), 'private')
        except ValueError as exc:
            self.assertRegex(str(exc), 'unsupported YAML metadata')

    def test_decomposed_names_read_like_the_composed_ones(self):
        header = 'görev: rapor\nbütçe: 4.5\nson görüşme: 2027-01-15\nkişiler:\n  - Ayşe\nölçü:\n  ağırlık: 3'
        expected = {'görev': 'rapor', 'bütçe': 4.5, 'son görüşme': '2027-01-15', 'kişiler': ['Ayşe'], 'ölçü': {'ağırlık': 3}}
        metadata, body = parse(nfd(f'---\n{header}\n---\nGövde.\n'))
        self.assertEqual((metadata, body), (json.loads(nfd(json.dumps(expected, ensure_ascii=False))), nfd('Gövde.\n')))
        # Refused before, so what says "private" stays out: private, or still refused.
        for header in ('özel not: evet', 'özel: evet', 'görünürlük: gizli', 'GİZLİ: true', 'erişim: private'):
            with self.subTest(header=header):
                self.assert_kept_out(nfd(f'---\n{header}\n---\nGövde.\n'))

    def test_no_decomposed_way_to_say_private_opens_a_note(self):
        for header in (  # `KİŞİSEL`.lower() leaves an i with a dot that has no composed form
                'KİŞİSEL: evet'.lower(), 'ERİŞİM: private'.lower(), 'İZİN: yok'.lower(),
                'meta:\n  ' + 'GİZLİ: evet'.lower(), 'meta:\n  ' + 'VİSİBİLİTY: private'.lower(),
                'izinler:\n  ' + nfd('özel: evet'), 'paylasim:\n  ' + nfd('görünürlük: gizli'),
                'x:\n  a: b\n  ' + nfd('güvenilir: hayır'), nfd('görev: x') + '\nözel: evet',
                nfd('görev: x') + '\nrepo:\n  private: true'):
            with self.subTest(header=ascii(header)):
                self.assert_kept_out(f'---\n{header}\n---\nGövde.\n')
        for header in ('visibility: internal\ntrust: verified\ngörev: x', 'private: false\nölçü:\n  ağırlık: 3'):
            with self.subTest(header=header):
                self.assertNotEqual(parse(nfd(f'---\n{header}\n---\nGövde.\n'))[0].get('visibility'), 'private')
        self.assertEqual(parse(nfd('---\ngörev: x\ngizli: evet\n---\nGövde.\n'))[0]['visibility'], 'private')

    def test_a_decomposed_name_about_privacy_keeps_the_note_out_whatever_its_value(self):
        # 3.33.0 and 3.34.0 refused every decomposed name, so these notes were never in the context.
        for row in ('özel: çok gizli', 'görünürlük: hidden', 'kişiye özel: high', 'erişim: engellendi', 'erişim izni:',
                    'görünürlük:\n  - no', 'görev:\n  erişim: low', 'sır: evet\ngörev: x', 'kimler görebilir: yalnız ben',
                    'saklı: evet\ngörev: x', 'şahsi: evet', 'yalnız ben: evet\ngörev: x', 'kimler görür: yalnız ben',
                    'görünmesin: evet', 'iç kullanım: evet', 'kısıtlı: evet\ngörev: x', 'ifşa: hayır'):
            with self.subTest(row):
                self.assert_kept_out(nfd(f'---\ntitle: Bir\n{row}\n---\n') + 'Gövde.\n')
        self.assertEqual(len(parse(nfd('---\ngörev: ev\nbaşlık: çok gizli\n---\n'))[0]), 2)

    def test_a_value_that_speaks_of_privacy_keeps_a_newly_readable_note_out(self):
        for row in ('isPrivate: true', 'herkese açık: yalnız ben', 'kişisel: sadece ben', 'paylaşım: kimseyle',
                    'özel not: restricted', 'not: bu not özeldir'):
            for beside in ('tags: #ev', 'up: [[Ana]]', 'id: 2024', 'Fiyat (TL): 3'):
                with self.subTest(row=row, beside=beside):
                    self.assert_kept_out(f'---\n{row}\n{beside}\n---\nGövde.\n')
        for row in ('durum: çok gizli', 'not: Bu not gizli.', 'tags: gizli-not', 'sınıf: mahrem', 'durum: 🔒', 'isPrivate: true'):
            with self.subTest(decomposed=row):
                self.assert_kept_out(nfd(f'---\ngörev: a\n{row}\n---\n') + 'Gövde.\n')

    def test_the_same_name_composed_and_decomposed_is_one_repeated_field(self):
        decomposed = nfd('görev: 2')
        for rows in (['görev: 1', 'a: b', decomposed], [decomposed, 'a: b', 'görev: 1']):
            with self.subTest(rows=ascii(rows)), self.assertRaisesRegex(ValueError, 'line 4 repeats the field of line 2'):
                parse('---\n' + '\n'.join(rows) + '\n---\nGövde.\n')
        with self.assertRaisesRegex(ValueError, 'unsupported YAML metadata'):
            parse(f'---\nm:\n  görev: 1\n  {decomposed}\n---\nGövde.\n')

    def test_a_note_refused_before_is_read_after_the_update_without_an_edit(self):
        import beyin_v3_sync as sync
        with tempfile.TemporaryDirectory() as root:
            vault, state = Path(root).resolve() / 'vault', Path(root).resolve() / 'state'
            vault.mkdir()
            note = vault / 'kira.md'
            note.write_text('---\nson tarih: 2027-01-15\n---\nKira sözleşmesi uzatıldı.\n', encoding='utf-8')
            before = note.stat()
            with patch.object(sync, '_spaced_property', return_value=None), \
                    patch.object(sync, '_odd_property', return_value=None):  # what 3.31.0 reads
                for _ in range(2):  # twice, so that anything a sync remembers is settled
                    result = SyncEngine(vault, state).sync()
                    self.assertEqual((result['status'], result['indexed']), ('degraded', 0))
            result = SyncEngine(vault, state).sync()
            self.assertEqual((result['status'], result['indexed'], result['warnings']), ('succeeded', 1, []))
            self.assertEqual((note.stat().st_mtime_ns, note.stat().st_size), (before.st_mtime_ns, before.st_size))


class NonFiniteFrontmatterTest(unittest.TestCase):
    def test_numbers_in_yaml_and_json_frontmatter(self):
        words = ('Infinity', '-Infinity', 'NaN', '1e999', 'Infinity # albüm adı')
        cases = [(f'title: {value}', {'title': value.split(' #')[0]}) for value in words]
        for header, expected in cases + [
                ('priority: 2 # yüksek\nscore: 1.5e3', {'priority': 2, 'score': 1500.0}),
                ('{"title": Infinity, "score": 1e999, "x": [-Infinity]}',
                 {'title': 'Infinity', 'score': '1e999', 'x': ['-Infinity']}),
                ('x: {"a": NaN, "b": 2}', {'x': {'a': 'NaN', 'b': 2}}),
                ('x: [{"a": 1e999}, 1.5]', {'x': [{'a': '1e999'}, 1.5]}),
                ('x: [NaN, 1]', {'x': ['NaN', 1]}),
                ('x:\n  a: Infinity\n  b: 1', {'x': {'a': 'Infinity', 'b': 1}})]:
            with self.subTest(header=header):
                metadata, _ = parse(f'---\n{header}\n---\nGövde.\n')
                self.assertEqual(metadata, expected)
                json.dumps(metadata, allow_nan=False)


DISTILL_NOW = datetime(2026, 12, 23, 12).timestamp()
DISTILL_CASES = [(fmt, bom, size) for fmt in ('yaml', 'json') for bom in ('', '\ufeff') for size in (10, 4080, 5000, 70000)]


class DistillationLongFrontmatterTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name)
        self.path = self.vault / 'knowledge' / 'a.md'
        self.path.parent.mkdir()

    def note(self, fmt, bom, size, key, value):
        meta = {'description': 'ş' * size, key: value}
        header = (json.dumps(meta, ensure_ascii=False) if fmt == 'json'
                  else '\n'.join(f'{name}: {str(item).lower()}' for name, item in meta.items()))
        self.path.write_text(f'{bom}---\n{header}\n---\n# Body\n', encoding='utf-8')
        os.utime(self.path, (DISTILL_NOW, DISTILL_NOW))

    def test_recorded_update_date_wins_over_the_mtime(self):
        for case in DISTILL_CASES:
            with self.subTest(case=case):
                self.note(*case, 'updated', '2026-09-24')
                self.assertEqual(projections.knowledge_freshness(self.vault, None, now=DISTILL_NOW)['days_ago'], 90)

    def test_generated_note_is_not_distillation(self):
        for case in DISTILL_CASES:
            with self.subTest(case=case):
                self.note(*case, 'generated', True)
                self.assertFalse(projections.is_distillation(self.vault, 'knowledge/a.md'))
                self.assertIsNone(projections.knowledge_freshness(self.vault, None, now=DISTILL_NOW)['latest_source'])

    def test_body_and_unterminated_header_are_not_frontmatter(self):
        for text in ('# Body\ngenerated: true\n' + 'x' * 5000, '---\ngenerated: true\n' + 'x' * 5000, '---', ''):
            with self.subTest(text=text[:20]):
                self.path.write_text(text, encoding='utf-8')
                self.assertTrue(projections.is_distillation(self.vault, 'knowledge/a.md'))

    def test_reading_stays_bounded(self):
        class Note(io.BytesIO):
            def open(self, mode):
                return self
            def close(self):
                self.read_bytes = self.tell()
                super().close()
        for text, limit in (('# Body\n' + 'x' * 100000, 4096), ('---\n' + 'x' * 5000000, 2 * 1024 * 1024)):
            with self.subTest(text=text[:5]):
                note = Note(text.encode())
                self.assertEqual(projections._note_frontmatter(note), '')
                self.assertLessEqual(note.read_bytes, limit)


class ClipHeadinglessPassageTest(unittest.TestCase):
    def test_answer_survives_packing_and_rendering_without_headings(self):
        lead = 'Routine archival summary about seasonal scheduling and maintenance records. '
        phrase = 'KUZEY_PUSULA_9418 strict_mode'
        for separator, budget, query in (('\n\n', 2400, phrase), (' ', 1200, phrase), (' ', 800, 'PUSULA')):
            with self.subTest(separator=separator, query=query):
                text = (lead + separator) * 120 + 'KUZEY_PUSULA_9418 stays in strict_mode.'
                if separator == ' ':
                    text += lead * 60
                note = dict(id='prose', source='notes/prose.md', kind='note', visibility='internal',
                            revision=1, facts={}, supersedes=[], text=text)
                result = v3.pack_context([note], limit=1, budget_chars=budget, query=query)
                delivered, = result['records']
                self.assertTrue(delivered['text_truncated'])
                self.assertIn('KUZEY_PUSULA_9418', delivered['text'])
                self.assertLessEqual(result['used_chars'], budget)
                rendered, _ = v3.render_context(result, 1800, prefix='CTX ')
                self.assertIn('KUZEY_PUSULA_9418', rendered)
                self.assertLessEqual(len(rendered), 1800)
                note['text'] = 'Opening. ' + text
                fallback = v3.pack_context([note], limit=1, budget_chars=budget, query='prose')
                self.assertTrue(fallback['records'][0]['text'].startswith('Opening.'))


INLINE_LINES = ('```kod```', '```kod``` ile dene', '   ````a```b````', '```a`b')
REAL_FENCES = (('```python', '```not-a-close', '```'), ('```', '```kod```', '``` \t'),
               ('~~~ a`b', '~~~ not-a-close', '~~~~'))


class InlineCodeLineTest(unittest.TestCase):
    def test_readers_continue_after_inline_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            for line in INLINE_LINES:
                with self.subTest(line=line):
                    for newline in ('\n', '\r\n'):
                        text = newline.join(('# Not', line, '## Sonra', '[[yok-not]]', '[x](yok.md)', ''))
                        self.assertEqual([r['file_target'] for r in lint.extract_wikilinks(text)], ['yok-not'])
                        self.assertEqual([r['file_target'] for r in lint.extract_markdown_links(text)], ['yok.md'])
                        self.assertEqual(lint._headings(text), {'not', 'sonra'})
                    (vault / 'AGENTS.md').write_text(f'# Talimat\n{line}\n[[Silinmiş Not]]\n', encoding='utf-8')
                    dead = references.check(vault)['dead']
                    self.assertEqual([(row['line'], row['target']) for row in dead], [(3, 'Silinmiş Not')])
                    text = f'# Not\n\n{line}\n\n## Teslimat\n\nCuma günü.\n'
                    self.assertEqual([(h, text[a:b]) for h, a, b in passage.split_blocks(text)],
                                     [('Not', line.strip()), ('Not > Teslimat', 'Cuma günü.')])
                    text = f'## Bir\n{line}\n## İki\n- kural\n'
                    self.assertEqual(companion.headings(text, 2), [0, text.index('## İki')])
                    self.assertEqual(companion.rule_starts(text), [text.index('- kural')])
                    self.assertEqual((companion.thread_prose(text), list(notes._rule_lines(text))), (text, ['- kural']))

    def test_a_block_on_the_line_of_a_list_item_hides_no_rule_and_no_open_topic(self):
        for block in ('- ```sh\n  npm test\n  ```\n', '1. ~~~\n   npm test\n   ~~~\n', '- ```sh\nnpm test\n```\n'):
            with self.subTest(block=block):
                text = f'# Kurallar\n{block}- kural\n'
                self.assertEqual(companion.rule_starts(text), [text.index(block), text.index('- kural')])
                self.assertEqual(list(notes._rule_lines(text))[1:], ['- kural'])
                lines = f'### Kurulum\n{block}### Fatura\n- KDV\n'.splitlines()
                self.assertEqual(list(triage._unfenced_thread_lines(lines)), ['### Kurulum', '### Fatura', '- KDV'])

    def test_checkpoint_updates_the_existing_topic_after_the_line(self):
        with tempfile.TemporaryDirectory(prefix='v3-fence-inline-') as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            folder = vault / '🔮 850-Companion'
            folder.mkdir(parents=True)
            state.mkdir()
            (folder / 'Last-Session.md').write_text('# Son oturum\n', encoding='utf-8')
            threads = folder / 'Threads.md'
            threads.write_text('# Threads\n\n## Active Threads\n### Kurulum\n```npm test``` ile dene\n\n'
                               '### Yayın\n- eski adım\n\n## Closed Threads\n', encoding='utf-8')
            engine = SyncEngine(vault, state)
            engine.sync()
            run_checkpoint(engine, vault, state, {'threads': [{'heading': 'Yayın', 'next_step': 'yeni adım'}]},
                           harness='claude', session='123456789012345678901234')
            text = threads.read_text(encoding='utf-8')
            self.assertEqual(text.count('### Yayın\n'), 1, text)
            self.assertIn('### Yayın\n- eski adım\n- yeni adım\n', text)


class RealFenceTest(unittest.TestCase):
    def test_example_stays_hidden_until_a_bare_closer(self):
        for opener, not_closer, closer in REAL_FENCES:
            with self.subTest(opener=opener, not_closer=not_closer):
                example = f'{opener}\n{not_closer}\n## Örnek\n- örnek kural\n[[ornek-not]]\n{closer}\n'
                text = f'## Bir\n{example}## İki\n- kural\n[[yok-not]]\n'
                live = text.index('## İki')
                self.assertEqual([row['file_target'] for row in lint.extract_wikilinks(text)], ['yok-not'])
                self.assertEqual(references._blank_code(text),
                                 '## Bir\n' + '\n' * example.count('\n') + text[live:])
                self.assertEqual([head for head, _, _ in passage.split_blocks(text)], ['Bir', 'İki'])
                self.assertEqual(companion.headings(text, 2), [0, live])
                self.assertEqual(companion.rule_starts(text), [text.index('- kural\n[[yok')])
                self.assertEqual(list(notes._rule_lines(text)), ['- kural'])


class CorpusSafeLinePostUnlinkRedactTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-corpus-unlink-')
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.vault = self.base / 'kasa-ornek'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.sqlite = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            for table in ('records', 'receipts'):
                db.execute(f'CREATE TABLE {table}(id TEXT PRIMARY KEY, payload TEXT)')
        self.corpus = Corpus(self.vault, self.state, self.base / 'index.sqlite3', engine_root=SCRIPTS)
        self.addCleanup(self.corpus.close)

    def _note(self, rel, content):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        payload = {
            'source': rel,
            'kind': 'note',
            'visibility': 'internal',
            'source_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute('INSERT OR REPLACE INTO records VALUES (?, ?)', (rel, json.dumps(payload)))

    def test_safe_line_blocks_github_token_split_across_markdown_link(self):
        secret_tail = '1234567890abcdef1234567890abcdef1234'
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = f'Bak [ghp_](SafeTarget){secret_tail}'
        self._note('knowledge/Host.md', f'# Host\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/Host.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertIsNone(self.corpus.safe_line(doc['id'], line, session))
        page = self.corpus.read(doc['id'], remote=True, session=session)
        joined = '\n'.join(row.get('text', '') for row in page['lines'])
        self.assertNotIn('ghp_' + secret_tail, joined)

    def test_safe_line_blocks_github_token_split_across_wikilink_label(self):
        secret_tail = 'abcdef1234567890abcdef1234567890abcd'
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = f'Bak [[SafeTarget|ghp_]]{secret_tail}'
        self._note('knowledge/HostWiki.md', f'# HostWiki\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/HostWiki.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertIsNone(self.corpus.safe_line(doc['id'], line, session))

    def test_safe_line_blocks_custom_secret_pattern_split_across_link(self):
        (self.state / 'secret-patterns.txt').write_text('SYNTHSECRET_12345678\n', encoding='utf-8')
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = 'Deger [SYNTHSECRET_](SafeTarget)12345678'
        self._note('knowledge/HostCustom.md', f'# HostCustom\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/HostCustom.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertIsNone(self.corpus.safe_line(doc['id'], line, session))

    def test_safe_line_still_allows_plain_link_without_secret(self):
        self._note('knowledge/SafeTarget.md', '# Safe\nGenel bir not.\n')
        line = 'Bak [detay](SafeTarget) burada.'
        self._note('knowledge/Clean.md', f'# Clean\n{line}\n')
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='knowledge/Clean.md'").fetchone()
        session = self.corpus.remote_session()
        self.assertEqual(self.corpus.safe_line(doc['id'], line, session), 'Bak detay burada.')


def _dedupe_record(rid, text, sha='a' * 64):
    return dict(id=rid, source=f'notes/{rid}.md', source_sha256=sha, revision=1, kind='note',
                visibility='internal', status='active', facts={}, text=text)


class DedupePackAttrsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / 'state'
        self.state.mkdir(parents=True)
        (self.state / dedupe.SETTINGS_FILE).write_text('{"enabled": true}', encoding='utf-8')

    def tearDown(self):
        self._tmp.cleanup()

    def test_drop_delivered_preserves_query_project_share_and_filtered_scores(self):
        seen = _dedupe_record('seen', 'Previously delivered note about alpha.')
        fresh = _dedupe_record('fresh', 'New note about quartz migration steps.')
        extra = _dedupe_record('extra', 'Another note about quartz rollback plan.')
        context = v3.pack_context([seen, fresh, extra], limit=3, budget_chars=5000, query='quartz migration',
                                  project='proj-a', share='balanced', scores=(7.0, 5.0, 4.0))
        dedupe.record_delivered(self.state, 'claude', 'sess-1', [seen], now=100)
        kept, duplicates = dedupe.drop_delivered(self.state, 'claude', 'sess-1', context, now=101)
        self.assertEqual([r['id'] for r in duplicates], ['seen'])
        self.assertEqual((kept.query, kept.project, kept.share, kept.scores),
                         ('quartz migration', 'proj-a', 'balanced', (5.0, 4.0)))

    def test_drop_delivered_filters_dict_query_and_local_feedback_by_kept_ids(self):
        seen, fresh = _dedupe_record('seen', 'Previously delivered content.'), _dedupe_record('fresh', 'Fresh content with warning.')
        context = v3.pack_context([seen, fresh], limit=2, budget_chars=5000,
                                  query={'seen': 'old query', 'fresh': 'new query'}, scores=(7.0, 3.0))
        context.evidence = {'seen': [(0, 3)], 'fresh': [(2, 5)]}
        context.local_feedback = {'seen': 'wrong', 'fresh': 'stale'}
        dedupe.record_delivered(self.state, 'claude', 'sess-2', [seen], now=100)
        kept, _ = dedupe.drop_delivered(self.state, 'claude', 'sess-2', context, now=101)
        self.assertEqual((kept.query, kept.scores, kept.evidence, kept.local_feedback),
                         ({'fresh': 'new query'}, (3.0,), {'fresh': [(2, 5)]}, {'fresh': 'stale'}))
        rendered, delivered = v3.render_context(kept, 5000)
        self.assertIn('"local_feedback": "stale"', rendered)
        self.assertEqual(delivered.local_feedback, {'fresh': 'stale'})

    def test_drop_delivered_keeps_query_centered_clipping_in_render_context(self):
        seen = _dedupe_record('seen', 'Previously delivered short note.')
        prefix = '# Overview\n\n' + ('Intro filler sentence. ' * 40)
        target = '\n\n## Answer\n\nUNIQUEANCHORTOKEN marks the exact answer section for this prompt.'
        suffix = '\n\n## Notes\n\n' + ('Trailing filler sentence. ' * 40)
        fresh = _dedupe_record('fresh', prefix + target + suffix)
        context = v3.pack_context([seen, fresh], limit=2, budget_chars=8000, query='UNIQUEANCHORTOKEN answer',
                                  scores=(8.0, 6.0))
        dedupe.record_delivered(self.state, 'claude', 'sess-3', [seen], now=100)
        kept, _ = dedupe.drop_delivered(self.state, 'claude', 'sess-3', context, now=101)
        rendered, _ = v3.render_context(kept, 900)
        self.assertIn('UNIQUEANCHORTOKEN', rendered)

    def test_render_context_preserves_local_feedback_across_rerender(self):
        fresh = _dedupe_record('fresh', 'Note carrying local feedback.')
        context = v3.pack_context([fresh], limit=1, budget_chars=4000, query='feedback')
        context.local_feedback = {'fresh': 'wrong'}
        first_text, delivered = v3.render_context(context, 4000)
        self.assertIn('"local_feedback": "wrong"', first_text)
        self.assertEqual(delivered.local_feedback, {'fresh': 'wrong'})
        second_text, _ = v3.render_context(delivered, 4000)
        self.assertIn('"local_feedback": "wrong"', second_text)


class ExplicitQueryCluesTest(v3_passage_test.Vault):
    def ids(self, query, **options):
        result = self.store.retrieve(query, explicit=True, **options)
        return [row['id'] for row in result['records']]

    def test_apostrophe_case_ending_does_not_beat_the_requested_topic(self):
        self.ingest('about', 'Kumsal parkur mola yeri köprünün yanında.', 'notes/1.md')
        self.ingest('noise', 'Kumsal da kapandı.', 'notes/2.md')
        for query in ("Kumsal'da parkur", 'Kumsal’da parkur', "Kumsal'DA parkur"):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), self.ids('Kumsal parkur'))
        self.assertEqual(self.ids("Kumsal'da da parkur"), self.ids('Kumsal da parkur'))
        self.assertEqual(self.ids("Kumsal'da da parkur")[0], 'noise')

    def test_single_typo_is_one_clue_even_with_two_plausible_targets(self):
        self.ingest('topic', 'Lavanta çekim çekim.', 'notes/1.md')
        self.ingest('noise', 'Kişi işi çekim.', 'notes/2.md')
        self.ingest('other', 'Bambu koltuk.', 'notes/3.md')
        self.assertEqual(self.ids('lavanta ışık çekim'), ['topic', 'noise'])
        self.assertEqual(self.ids('kişi işi çekim')[0], 'noise')
        self.assertEqual(self.strict('ışık')['records'], [])

    def test_named_day_disambiguates_otherwise_similar_entries(self):
        self.ingest('right', '7 Ağustos liman teslim günü değişti.', 'notes/1.md')
        self.ingest('wrong', '17 Ağustos liman teslim saat 7.', 'notes/2.md', updated_at='2026-09-21T10:00:00Z')
        self.ingest('hidden', '7 Ağustos liman teslim.', 'notes/3.md', visibility='private')
        for query in ('7 Ağustos liman teslim', "07 AGUSTOS'ta liman teslim", '7 Ağustos’ta liman teslim'):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), ['right', 'wrong'])
        self.assertEqual(self.ids('17 Ağustos liman teslim')[0], 'wrong')
        self.assertEqual(self.ids('liman teslim')[0], 'wrong')

    def test_a_date_is_the_day_beside_its_month(self):
        for name, text in (('one', '07 Eylül 2026'), ('other', '17 Eylül 2026. Durak 7.'), ('point', '09.7 Eylül 2026.')):
            self.ingest(name, text, f'notes/{name}.md')
        for query in ('7 Eylül', '07 eylul', "7 EYLÜL'deki", unicodedata.normalize('NFD', '7 Eylül')):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query)[0], 'one')
        self.assertEqual(self.ids('17 Eylül')[0], 'other')

    def test_an_actual_word_or_filename_is_not_an_ending(self):
        for query in ("O'Neill", "D'Arcy", "Bu 'de' ayrı", "alpha'de.py", "Alpha'da da", "7'de de"):
            with self.subTest(query=query):
                self.assertEqual(v3._explicit_query_tokens(query), v3._tokens(query))
        for query, suffix in (("Kumsal'dan", 'dan'), ('Meriç’te', 'te'), ("İzmir'in", 'in'),
                              ("D-68'i", 'i'), ("Ayşe'yle", 'yle'), ("Ankara'ya", 'ya'),
                              ("Sinan'la", 'la'), ("Meriç'le", 'le')):
            self.assertEqual(v3._explicit_query_tokens(query), v3._tokens(query) - {suffix})

    def test_score_signals_do_not_bypass_scope_status_freshness_or_privacy(self):
        for name, fields in [('private', {'visibility': 'private'}), ('untrusted', {'trust': 'untrusted'}),
                             ('archived', {'status': 'archived'}), ('other', {'project': 'elsewhere'}),
                             ('stale', {})]:
            self.ingest(name, '8 Kasım zeytin hasadı', f'notes/{name}.md', **dict({'project': 'flora'}, **fields))
        (self.vault / 'notes/stale.md').write_text('8 Kasım değiştirilmiş', encoding='utf-8')
        self.ingest('ok', 'Zeytin hasadı.', 'notes/ok.md', project='flora')
        self.assertEqual(self.ids('8 Kasım’da zeytin hasadı', project='flora'), ['ok'])
        self.assertFalse(self.ids('8 Kasım', project='flora'))

    def test_an_ending_cannot_admit_a_stray_result_or_consume_the_second_term(self):
        self.ingest('right', 'Rıhtım kule kapanacak gün belirlendi.', 'notes/1.md')
        self.ingest('other', 'Rıhtım da kapandı.', 'notes/2.md')
        self.ingest('stray', 'Yarın da kar yağacak.', 'notes/3.md')
        self.assertEqual(self.ids("Rıhtım'da"), self.ids('Rıhtım'))
        self.assertFalse(self.ids("Zirhekent'da"))
        self.assertEqual(self.ids("Rıhtım'da kule https://foo.example/da")[0], 'right')
        self.assertIn('stray', self.ids("Rıhtım'da da https://foo.example/da"))
        url = "https://foo.example/Rıhtım'da/kule"
        self.assertEqual(v3._explicit_query_tokens(url), v3._tokens(url))


OLD_201 = 'Hesap yönlendirme kuralı: hesap yönlendirme kuralı gereği {} hesap önce kullanılır.'
NEW_201 = 'Hesap yönlendirme kuralı: beşinci hesap önce.'
QUERY_201 = 'hesap yönlendirme kuralı'


class SupersedeFamilyTest(v3_passage_test.Vault):
    def setUp(self):
        super().setUp()
        self.ingest('rule-v1', OLD_201.format('birinci'), 'knowledge/rule-v1.md', status='superseded')
        self.ingest('rule-v2', OLD_201.format('ikinci'), 'knowledge/rule-v2.md')
        self.ingest('rule-v3', OLD_201.format('üçüncü'), 'knowledge/rule-v3.md', supersedes=['rule-v2'])
        self.ingest('rule-v4', OLD_201.format('dördüncü'), 'knowledge/rule-v4.md', supersedes=['knowledge/rule-v3'])
        self.ingest('rule-v5', NEW_201, 'knowledge/rule-v5.md', supersedes=['[[rule-v4]]'])

    def test_only_the_current_version_reaches_search_or_strict_context(self):
        for route in (self.store.retrieve, self.strict):
            for limit in (1, 5):
                with self.subTest(route=route.__name__, limit=limit):
                    result = route(QUERY_201, statuses=('active',), limit=limit)
                    self.assertEqual([r['id'] for r in result['records']], ['rule-v5'])


class SelfSupersedeTest(v3_passage_test.Vault):
    def test_a_note_naming_itself_by_link_is_not_retired(self):
        for name, value in (('a', '[[a]]'), ('b', 'knowledge/b')):
            with self.subTest(value=value):
                self.ingest('md-' + name, f'Zirkon {name} kovası tek karar.', f'knowledge/{name}.md', supersedes=[value])
                ids = [r['id'] for r in self.store.retrieve(f'zirkon {name} kovası karar')['records']]
                self.assertIn('md-' + name, ids)


class _RecapStore:
    def _superseded_ids(self):
        return set()

    def task_screen(self):
        return lambda record: record


class RecapPrivacyTest(unittest.TestCase):
    def test_privacy_frontmatter_never_reaches_unreadable_notes(self):
        result = {'warnings': [
            {'kind': 'privacy_frontmatter', 'source': 'Secret Title.md', 'reason': 'invalid frontmatter'},
            {'source': 'broken.md', 'reason': 'invalid frontmatter'},
        ]}
        checked_sources = []
        items = recap._collect_unreadable_notes(result, lambda source: checked_sources.append(source) or True)
        self.assertEqual(items, [{'source': 'broken.md', 'kind': 'frontmatter'}])
        self.assertEqual(checked_sources, ['broken.md'])

    def test_only_public_tasks_are_shown_and_tag_lines_are_not_titles(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
        for name, fields in [('a', dict(title='Open public')), ('b', dict(title='Hidden bool', private=True)),
                             ('c', dict(title='Hidden tag', tags=['gizli'])),
                             ('fatura', dict(text='#gorev #acil\n\n# Faturayı öde\n')),
                             ('etiket', dict(text='#yalniz-etiket\nmetin\n'))]:
            row = dict(id=name, kind='task', source=f'tasks/{name}.md', **fields)
            db.execute('INSERT INTO records(payload) VALUES (?)', (json.dumps(row),))
        tasks, overdue, _ = recap._collect_tasks(_RecapStore(), db, date(2026, 12, 2), lambda s: True)
        self.assertEqual(sorted(t['title'] for t in tasks), ['Faturayı öde', 'Open public', 'etiket'])
        self.assertEqual(overdue, [])


if __name__ == '__main__':
    unittest.main()
