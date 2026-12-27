"""Front matter as people and other programs write it: what it means, how much of it is read, what is refused."""

import io
import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, run_here
from v3_package_helpers import ScratchDirectory, install, isolated_env, patient_hook, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hygiene as hygiene  # noqa: E402
import beyin_v3_projections as projections  # noqa: E402
import beyin_v3_sync as sync  # noqa: E402
import beyin_v3_triage as triage  # noqa: E402
from beyin_v3_sync import SyncEngine, parse  # noqa: E402

UNSUPPORTED = r'unsupported YAML metadata: line \d+; write it as `name: value`'
UNCLEAR = r'unsupported YAML metadata: line \d+ may mean that this note is private or untrusted; write .visibility: private.'
NOW = time.mktime((2026, 12, 23, 12, 0, 0, 0, 0, -1))
OLD = '2026-09-24'  # 90 days before NOW
BODY = '\n# Threads\n\n## Active Threads\n### REPEATED_BODY_CANARY\nNext: adım.\n'
REPEATED = '---\ntitle: Konular\nmodified: 2026-12-01\ntags: [a]\nmodified: 2026-12-20\n---\n'


def nfd(text):
    return unicodedata.normalize('NFD', text)


def meta(header):
    return parse(f'---\n{header}\n---\nGövde.\n')[0]


class ValueTest(unittest.TestCase):
    def test_words_that_look_like_a_non_finite_number_stay_text(self):
        # json.loads accepts NaN, Infinity and 1e999 (inf), and json.dumps would write them back as no JSON.
        # An older version may have stored a bare Infinity in JSON front matter.
        for header, expected in (
                *((f'title: {word}', {'title': word}) for word in ('Infinity', '-Infinity', 'NaN', '1e999')),
                ('title: Infinity # albüm adı', {'title': 'Infinity'}),
                ('{"title": Infinity, "score": 1e999, "x": [-Infinity]}',
                 {'title': 'Infinity', 'score': '1e999', 'x': ['-Infinity']}),
                ('x: {"a": NaN, "b": 2}', {'x': {'a': 'NaN', 'b': 2}}),
                ('x: [{"a": 1e999}, 1.5]', {'x': [{'a': '1e999'}, 1.5]}), ('x: [NaN, 1]', {'x': ['NaN', 1]}),
                ('x:\n  a: Infinity\n  b: 1', {'x': {'a': 'Infinity', 'b': 1}}),
                ('priority: 2 # yüksek\nscore: 1.5e3', {'priority': 2, 'score': 1500.0})):
            with self.subTest(header=header):
                self.assertEqual(meta(header), expected)
                json.dumps(meta(header), allow_nan=False)

    def test_spaced_names_read_like_the_same_json_key(self):
        for header, expected in (
                ('son tarih: 2027-01-15', {'son tarih': '2027-01-15'}),
                ('Ödeme günü 2: 5', {'Ödeme günü 2': 5}),
                ('due date:', {'due date': None}),
                ('ilgili kişiler:\n  - Ayşe\n  - "Can"', {'ilgili kişiler': ['Ayşe', 'Can']}),
                ('ek bilgi:\n  oda: 3', {'ek bilgi': {'oda': 3}}),
                ('toplantı notu: saat 10: salon', {'toplantı notu': 'saat 10: salon'})):
            with self.subTest(header=header):
                self.assertEqual(parse(f'---\n{header}\n---\nGövde.\n'), (expected, 'Gövde.\n'))
                self.assertEqual(meta(json.dumps(expected)), expected)

    def test_text_that_is_not_a_property_stays_refused(self):
        for header in ('saat bilgisi 10:30', 'bir satır düz yazı', '2 tarih: x', 'son, tarih: x',
                       'son tarih : x', 'son\ttarih: x'):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, UNSUPPORTED):
                meta(header)
        for header in ('title:\n\t- value', 'metadata:\n\tkey: value', 'title:\n\tvalue',
                       'nested:\n  deep:\n    level: 3', 'title: "unclosed'):
            with self.subTest(header=header), self.assertRaises(ValueError):
                meta(header)
        self.assertEqual(meta('title: "A\\tB"'), {'title': 'A\tB'})

    def test_a_long_run_of_blanks_is_refused_quickly(self):
        started = time.perf_counter()
        with self.assertRaises(ValueError):
            meta('key' + ' ' * 50000 + ': value')
        self.assertLess(time.perf_counter() - started, 0.5)

    def test_decomposed_names_read_like_the_composed_ones(self):
        header = 'görev: rapor\nbütçe: 4.5\nson görüşme: 2027-01-15\nkişiler:\n  - Ayşe\nölçü:\n  ağırlık: 3'
        expected = {'görev': 'rapor', 'bütçe': 4.5, 'son görüşme': '2027-01-15', 'kişiler': [nfd('Ayşe')],
                    'ölçü': {nfd('ağırlık'): 3}}
        self.assertEqual(parse(nfd(f'---\n{header}\n---\nGövde.\n')),
                         ({nfd(key): value for key, value in expected.items()}, nfd('Gövde.\n')))


class PrivacyTest(unittest.TestCase):
    """A note refused by an older version was never in the context: reading more names must not open it."""

    def test_spaced_names_and_values_about_privacy_stay_refused(self):
        for header in (*(f'{key}: true' for key in (
                'is private', 'Gizli not', 'GİZLİ NOT', 'note visibility', 'trust level', 'not trusted',
                'untrusted source', 'remote allowed', 'Remote  Allowed', 'is-private note', 'my remote_allowed flag')),
                'Gizlilik düzeyi: yüksek', 'privacy level: 3', 'erişim izni: private', 'Erişim izni: "GİZLİ"',
                'note status: untrusted', "kimler görür: 'private'  # aile"):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, UNCLEAR):
                meta(header)

    def test_no_other_way_to_say_private_or_untrusted_opens_a_note(self):
        for header in ('erişim izni:\n  - private', 'erişim izni: [internal, "GİZLİ"]', 'etiket listesi: ["#private", ev]',
                       'etiket listesi:\n  - gizli/aile', 'not durumu: [untrusted]', 'erişim izni: private, aile',
                       'erişim izni: Private.', 'erişim izni: "#gizli"', 'erişim izni: {{private}}',
                       'erişim izni: "\\u0070rivate"', 'erişim izni: priv\u200bate', 'erişim izni: ｐrivate', 'erişim izni: özel',
                       'ek bilgi:\n  gizli: true', 'ek bilgi:\n  durum: private', 'ek bilgi:\n  kimler: [private]',
                       'ek bilgi:\n  private:', 'ｐrivate note: true', 'gizlidir bu: evet', 'güvenilmez kaynak: evet',
                       'trustworthy source: no', 'remoteallowed bu: false', 'confidential note: 1', 'hassas bilgi: var',
                       'Özel not: evet', 'kişisel not: true', 'not public: true', 'public mi: hayır', 'paylaşım izni: yok',
                       'access level: none', 'sensitivity level: high', 'Uzak gönderim: hayır', 'web e gönderme: yok',
                       'remote upload: false', 'erişim izni: kişiye özel', 'erişim izni: ["Kişiye  Özel"]',
                       'son tarih: x\nerişim izni: [private]'):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, 'unsupported YAML metadata'):
                meta(header)

    def test_ordinary_names_are_read(self):
        for header in ('özel gün: 2027-05-01', 'kişisel gelişim: kitap listesi', 'güvenlik kodu yeri: çekmece',
                       'erişim izni: herkes', 'public url: https://example.com', 'konu listesi: [private equity, ev]',
                       'konu adı: private equity', 'özel gün: 5 Mayıs', 'proje adı: Özel Okul Sitesi', 'Uzak gönderim: evet',
                       'web e gönderme: var', 'gönderim tarihi: 2027-01-15', 'remote work: Salı', 'upload date: 2027-01-15',
                       'hediye türü: kişiye özel kupa'):
            with self.subTest(header=header):
                self.assertEqual(len(meta(header)), 1)
        for header in ('visibility: internal\ntrust: verified\ngörev: x', 'private: false\nölçü:\n  ağırlık: 3'):
            with self.subTest(header=header):
                self.assertNotEqual(meta(nfd(header)).get('visibility'), 'private')
        self.assertEqual(len(meta(nfd('görev: ev\nbaşlık: çok gizli'))), 2)

    def assert_kept_out(self, header):
        try:
            self.assertEqual(meta(header).get('visibility'), 'private')
        except ValueError as exc:
            self.assertRegex(str(exc), 'unsupported YAML metadata')

    def test_no_decomposed_way_to_say_private_opens_a_note(self):
        for header in (
                *map(nfd, ('özel not: evet', 'özel: evet', 'görünürlük: gizli', 'GİZLİ: true', 'erişim: private')),
                # `KİŞİSEL`.lower() leaves an i with a dot that has no composed form
                'KİŞİSEL: evet'.lower(), 'ERİŞİM: private'.lower(), 'İZİN: yok'.lower(),
                'meta:\n  ' + 'GİZLİ: evet'.lower(), 'meta:\n  ' + 'VİSİBİLİTY: private'.lower(),
                'izinler:\n  ' + nfd('özel: evet'), 'paylasim:\n  ' + nfd('görünürlük: gizli'),
                'x:\n  a: b\n  ' + nfd('güvenilir: hayır'), nfd('görev: x') + '\nözel: evet',
                nfd('görev: x') + '\nrepo:\n  private: true'):
            with self.subTest(header=ascii(header)):
                self.assert_kept_out(header)
        self.assertEqual(meta(nfd('görev: x\ngizli: evet'))['visibility'], 'private')

    def test_a_decomposed_name_about_privacy_keeps_the_note_out_whatever_its_value(self):
        # 3.33.0 and 3.34.0 refused every decomposed name, so these notes were never in the context.
        for row in ('özel: çok gizli', 'görünürlük: hidden', 'kişiye özel: high', 'erişim: engellendi', 'erişim izni:',
                    'görünürlük:\n  - no', 'görev:\n  erişim: low', 'sır: evet\ngörev: x', 'kimler görebilir: yalnız ben',
                    'saklı: evet\ngörev: x', 'şahsi: evet', 'yalnız ben: evet\ngörev: x', 'kimler görür: yalnız ben',
                    'görünmesin: evet', 'iç kullanım: evet', 'kısıtlı: evet\ngörev: x', 'ifşa: hayır'):
            with self.subTest(row):
                self.assert_kept_out(nfd('title: Bir\n' + row))

    def test_a_value_that_speaks_of_privacy_keeps_a_newly_readable_note_out(self):
        for row in ('isPrivate: true', 'herkese açık: yalnız ben', 'kişisel: sadece ben', 'paylaşım: kimseyle',
                    'özel not: restricted', 'not: bu not özeldir'):
            for beside in ('tags: #ev', 'up: [[Ana]]', 'id: 2024', 'Fiyat (TL): 3'):
                with self.subTest(row=row, beside=beside):
                    self.assert_kept_out(f'{row}\n{beside}')
        for row in ('durum: çok gizli', 'not: Bu not gizli.', 'tags: gizli-not', 'sınıf: mahrem', 'durum: 🔒', 'isPrivate: true'):
            with self.subTest(decomposed=row):
                self.assert_kept_out(nfd('görev: a\n' + row))


class RepeatedFieldTest(unittest.TestCase):
    """Two values of one field: the last would open a private note, the first distrust a trusted one (#1534)."""

    def test_the_refusal_names_the_lines_of_the_file_and_nothing_of_the_note(self):
        decomposed = nfd('görev: 2')
        for text, again, first in (
                (REPEATED, 5, 3), ('\ufeff' + REPEATED.replace('\n', '\r\n'), 5, 3),
                ('---\n\n# not\na: 1\nb:\n  a: x\n\na:\n---\n', 8, 4),
                ('---\nmodified:\nmodified-at: 1\nmodified: 2\n---\n', 4, 2),
                ('---\nson tarih: a\nson tarih: b\n---\n', 3, 2),
                (f'---\ngörev: 1\na: b\n{decomposed}\n---\n', 4, 2),
                (f'---\n{decomposed}\na: b\ngörev: 1\n---\n', 4, 2),
                *((f'---\n{field}: {one}\nx: 1\n{field}: {two}\n---\n', 4, 2) for field, one, two in (
                    ('visibility', 'private', 'internal'), ('visibility', 'internal', 'private'),
                    ('trust', 'untrusted', 'trusted'), ('title', 'a', 'a')))):
            with self.subTest(ascii(text)), self.assertRaises(ValueError) as caught:
                parse(text + 'x')
            self.assertIn(f'line {again} repeats the field of line {first};', str(caught.exception))
            for word in ('visibility', 'internal', 'trust:', 'title', 'modified'):
                self.assertNotIn(word, str(caught.exception))
        with self.assertRaisesRegex(ValueError, 'unsupported YAML metadata'):
            meta(f'm:\n  görev: 1\n  {decomposed}')


class IndexTest(unittest.TestCase):
    def test_a_note_refused_before_is_read_after_the_update_without_an_edit(self):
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


class LongFrontMatterTest(unittest.TestCase):
    """Triage, the inbox report, freshness and the Stop hook read the whole front matter, not its first 4 KB."""
    CASES = tuple(itertools.product(('yaml', 'json'), ('', '\ufeff'), (10, 2040, 4080, 5000, 70000)))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name)

    def note(self, source, case, body='# Heading\n', **meta):
        # The long value comes first, as a facts block or a description written before the dates does.
        fmt, bom, size = case
        meta = {'description': 'ş' * size, **meta}
        header = (json.dumps(meta, ensure_ascii=False) if fmt == 'json'
                  else '\n'.join(f'{key}: {"true" if value is True else value}' for key, value in meta.items()))
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{bom}---\n{header}\n---\n{body}', encoding='utf-8')
        os.utime(path, (NOW, NOW))  # a fresh sync or clone: the mtime says nothing

    def test_dates_titles_and_states_behind_a_long_value(self):
        for case in self.CASES:
            with self.subTest(case=case):
                self.note('tasks/a.md', case, title='Teklif', status='active', updated_at=OLD)
                report = triage.scan_stale_tasks(self.vault, NOW)
                self.assertEqual(report['undated_tasks'], [])
                self.assertEqual([(row['title'], round(row['age_days'])) for row in report['stale_tasks']],
                                 [('Teklif', 90)])
                self.note('Inbox/done.md', case, tur='yakala', durum='islendi', created=OLD)
                self.note('Inbox/waiting.md', case, created=OLD)
                (row,) = hygiene.inbox_report(self.vault, now=NOW)['folders']
                self.assertEqual((row['notes'], row['oldest_days']), (1, 90))

                self.note('knowledge/a.md', case, title='Kavram', created=OLD)
                self.assertEqual(triage.scan_knowledge_digest(self.vault, NOW)['items'], [])
                self.note('knowledge/a.md', case, updated=OLD)
                self.assertEqual(projections.knowledge_freshness(self.vault, None, now=NOW)['days_ago'], 90)
                self.assertTrue(projections.is_distillation(self.vault, 'knowledge/a.md'))
                self.note('knowledge/a.md', case, generated=True)
                self.assertFalse(projections.is_distillation(self.vault, 'knowledge/a.md'))
                self.assertIsNone(projections.knowledge_freshness(self.vault, None, now=NOW)['latest_source'])

                self.note('knowledge/a.md', case, title='Kavram', created='2026-12-22')
                self.note('knowledge/b.md', case, body='# Gövde başlığı\n', created='2026-12-22')
                items = triage.scan_knowledge_digest(self.vault, NOW)['items']
                self.assertEqual({(item['path'], item['title'], item['date_source']) for item in items},
                                 {('knowledge/a.md', 'Kavram', 'created'),
                                  ('knowledge/b.md', 'Gövde başlığı', 'created')})
                (self.vault / 'knowledge/b.md').unlink()

    def test_heading_is_read_when_the_header_ends_at_the_end_of_a_chunk(self):
        fixed = len('---\ndescription: \ncreated: 2026-12-22\n---')
        for length in (4096, 8192):
            with self.subTest(length=length):
                self.note('knowledge/b.md', ('yaml', '', 0), body='# Gövde başlığı\n', created='2026-12-22',
                          description='x' * (length - fixed))
                (item,) = triage.scan_knowledge_digest(self.vault, NOW)['items']
                self.assertEqual(item['title'], 'Gövde başlığı')

    def test_body_and_unterminated_header_are_not_front_matter(self):
        (self.vault / 'knowledge').mkdir()
        for text in ('# Body\ngenerated: true\n' + 'x' * 5000, '---\ngenerated: true\n' + 'x' * 5000, '---', ''):
            with self.subTest(text=text[:20]):
                (self.vault / 'knowledge/a.md').write_text(text, encoding='utf-8')
                self.assertTrue(projections.is_distillation(self.vault, 'knowledge/a.md'))

    def test_reading_stays_bounded(self):
        class Note(io.BytesIO):
            def open(self, mode):
                return self

            def close(self):
                self.read_bytes = self.tell()
                super().close()

        path = self.vault / 'note.md'
        for text, limit in (('# Heading\n' + 'x' * 100000, 4096), ('---\n' + 'x' * 5000000, 2 * 1024 * 1024)):
            with self.subTest(text=text[:5]):
                note = Note(text.encode())
                self.assertEqual(projections._note_frontmatter(note), '')
                self.assertLessEqual(note.read_bytes, limit)
                path.write_text(text, encoding='utf-8')
                if text.startswith('#'):  # no front matter: only the peek
                    self.assertEqual(len(hygiene.read_head(path)), 4096)
                else:
                    self.assertLessEqual(len(hygiene.read_head(path)), 2 * hygiene.FRONT_LIMIT)


class CompanionFileTest(unittest.TestCase):
    """The opening and the doctor say why a companion file is missing, without a word of a hidden one (#1534)."""
    FAULT = 'Threads.md exists, but its front matter is broken: '

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-repeated-field-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))
        [self.threads] = self.vault.glob('*/Threads.md')
        # Six notes with a fault of their own, earlier in the alphabet than the companion folder.
        (self.vault / 'aaa').mkdir()
        for number in range(6):
            (self.vault / f'aaa/n{number}.md').write_text('---\ntitle: acik\n', encoding='utf-8')

    def opening(self, before='', run=run_here):
        """What a new session is told. `before` is code the hook's process runs first."""
        hook = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        hook.write_text(before + hook.read_text(encoding='utf-8'), encoding='utf-8')
        done = run(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, self.env, {
            'hook_event_name': 'SessionStart', 'session_id': 'one', 'event_id': 'start', 'cwd': str(self.vault)})
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))
        return json.loads(done.stdout)['hookSpecificOutput']['additionalContext']

    def write(self, text):
        self.threads.write_text(text, encoding='utf-8')
        done = beyin_here(self.vault, self.env, 'sync')
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))

    def test_a_repeated_field_is_named_with_its_file_and_lines(self):
        for size in (1, 400):  # below and above the size limit of Threads.md
            with self.subTest(size=size):
                self.write(REPEATED + BODY + 'Geçmiş satırı uzun.\n' * size)
                text = self.opening()
                self.assertIn(self.FAULT + 'line 5 repeats the field of line 3; keep the right one.', text)
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertNotIn('private or untrusted', text)
                self.assertEqual('1 unreadable handoff file is over its limit' in text, size == 400)
                human = beyin_here(self.vault, self.env, 'doctor', '--human').stdout.decode('utf-8').splitlines()
                at = next(i for i, line in enumerate(human) if line.startswith('Okunamayan'))
                self.assertIn('Threads.md: üst bilgide aynı alan iki kez yazılı (3. ve 5. satır); '
                              'doğru olanı bırakıp diğerini silin', human[at + 1])
        self.write(REPEATED.replace('modified: 2026-12-01\n', '') + BODY)
        text = self.opening()
        self.assertIn('REPEATED_BODY_CANARY', text)
        self.assertNotIn('front matter is broken', text)

    def test_a_file_that_cannot_be_read_is_not_called_broken_front_matter(self):
        self.write(BODY)
        # A sync service holding the file, or a cloud file not downloaded yet: every read fails.
        text = self.opening('import builtins, io\n'
                            'real = io.open\n'
                            'def held(file, *args, **kwargs):\n'
                            "    if str(file).endswith('Threads.md'):\n"
                            "        raise PermissionError(13, 'Permission denied', str(file))\n"
                            '    return real(file, *args, **kwargs)\n'
                            'io.open = builtins.open = held\n', run_python)
        self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
        self.assertIn('Threads.md exists, but the file could not be read just now', text)
        self.assertNotIn('read it again', text)  # it may be private: the opening cannot know
        self.assertNotIn('front matter is broken', text)

    def test_other_faults_point_to_doctor_and_a_hidden_file_gets_no_explanation(self):
        for header, broken in (('---\ntitle: x\n', True), ('---\ntitle: [a\n---\n', True),
                               ('---\nvisibility: private\n---\n', False), ('---\nvisibility: gizli\n---\n', False),
                               ('---\nmeta:\n  visibility: private\n---\n', False)):
            with self.subTest(header):
                self.write(header + BODY + 'Geçmiş satırı uzun.\n' * 400)
                text = self.opening()
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
                said = self.FAULT + 'it cannot be read; `beyin.py doctor --human` says why'
                self.assertEqual((said in text, 'front matter is broken' in text), (broken, broken))
                self.assertEqual('1 private or untrusted handoff file is over its limit' in text, not broken)


if __name__ == '__main__':
    unittest.main()
