#!/usr/bin/env python3
"""Strict automatic context: a prompt brings a note only on a meaningful match, through every strict path."""
import builtins
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import isolated_path, patient_hook

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
from beyin_v3_evidence import delivered_ranges  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

LONG_LOG = ('Session log. ' + ' '.join(f'filler{i}' for i in range(400)) +
            ' The team discussed the screenshot problem and the deploy calendar and the budget.')
SHORT_NOTE = 'Quartz observatory calibration: the GoPlus quota is wasted because every candidate is rescanned.'
LONG = ' '.join(f'dolgu{i} kelime{i % 7} satir{i % 11}.' for i in range(120))
FILLERS = {f'knowledge/filler{n}.md': f'Sentetik dolgu notu {n}: bütçe fatura tahsilat iade kargo palet stok sayım {n}.'
           for n in range(12)}


class StrictVault(unittest.TestCase):
    NOTES = {}  # source: text of the notes every test of the class starts with

    def setUp(self):
        unhurried = patch.object(passage, 'BUILD_SECONDS', 60)  # these tests check answers, not speed
        unhurried.start()
        self.addCleanup(unhurried.stop)
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-strict-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.addCleanup(self.store.close)
        for source, text in self.NOTES.items():
            self.note(source, text)

    def note(self, source, text, **extra):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return self.store.ingest({'id': path.stem, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                                  'text': text, 'facts': {}, 'source': source, 'updated_at': '2026-09-20T10:00:00Z',
                                  **extra})

    def configure(self, **values):
        (self.store.state_dir / 'retrieval.json').write_text(json.dumps(values), encoding='utf-8')

    def strict(self, query, **options):
        return self.store.context_for('claude', query, strict=True, **options)

    def sources(self, query, **options):
        """What the passage search of a prompt hook delivers."""
        return [record['source'] for record in self.strict(query, **options)['records']]

    def retrieved(self, query, **options):
        """What the note-level search delivers."""
        return [record['source'] for record in self.store.retrieve(query, **options)['records']]

    def names(self, query, **options):
        return [Path(source).stem for source in self.sources(query, **options)]


class QuestionWordsTest(StrictVault):
    NOTES = {'daily/2026-09-11.md': LONG_LOG, 'knowledge/goplus-quota.md': SHORT_NOTE,
             'notes/grocery.md': 'Grocery list for the weekend: apples, bread, olive oil.'}

    def test_wrappers_leave_the_topic_even_when_it_has_the_same_stem(self):
        terms = runtime._strict_query_tokens
        for query, left in (('not notlarda', {'not'}), ('konu konusunda', {'konu'}),
                            ('hakkında Quartz notlarda', {'quartz'}), ('ne var', {'ne'})):
            with self.subTest(query=query):
                self.assertEqual(terms(query), left)
        # "var" and "yazıyor" are topics unless they close the question "ne ...".
        for query, kept in (('client-server hakkında', 'clientserver'), ('JavaScript var let farkı', 'var'),
                            ('kayıt kayıtlarda', 'kayit'), ('JavaScript var hakkında ne biliyoruz', 'var')):
            with self.subTest(query=query):
                self.assertIn(kept, terms(query))
        for query in ('Quartz hakkında ne var', 'Quartz hakkında NELER VAR?', 'Quartz hakkındaki notlar neler',
                      'notlarımda Quartz ile ilgili ne yazıyor', 'kayıtlarda Quartz konusundaki notlarımızdaki'):
            with self.subTest(query=query):
                self.assertEqual(terms(query) - runtime.STOPWORDS - {'not'}, {'quartz'})

    def test_question_form_does_not_hide_a_note_or_add_an_unrelated_one(self):
        self.note('notes/depo.md', 'Depoda üç kapı var, anahtar bende.')
        quota = ['knowledge/goplus-quota.md']
        for passages in (True, False):
            self.store.STRICT_PASSAGES = passages
            for query, expected in (('Quartz hakkında neler biliyoruz', quota), ('Quartz hakkında ne var', quota),
                                    ('Quartz hakkındaki notlarımda ne yazıyor', quota),
                                    ('ne var', []), ('var kapı', ['notes/depo.md'])):
                with self.subTest(query=query, passages=passages):
                    self.assertEqual(self.sources(query), expected)

    def test_wrapper_words_stay_when_the_notes_are_not_asked_about_a_topic(self):
        for query in ('Quartz hakkında ne var', 'Quartz konusundaki kararlar', 'Quartz ile ilgili neler var',
                      "Quartz'la ilgili ne yazıyor", 'notlarımda Quartz', 'kayıtlarda Quartz', 'Suna hakkında ne biliyoruz',
                      'su faturası hakkında ne var'):
            with self.subTest(query=query):
                self.assertTrue(runtime.asks_about_topic(query))
        for query in ('klasörde neler var', 'ekranda ne yazıyor', 'Hakkında sayfasını güncelle', 'ilgili testleri çalıştır',
                      'şimdi ilgili dosyayı aç', 'dosya ne hakkında', 'bu hata hakkında ne biliyoruz',
                      'şu dosya hakkında ne var', 'onunla ilgili notlarda ne var', 'bunların hakkında ne biliyoruz'):
            with self.subTest(query=query):
                self.assertFalse(runtime.asks_about_topic(query))
        # Hatırla and --strip-fillers share this text; a title made of these words keeps them.
        self.assertEqual(runtime.strip_query_fillers('Ne Var Ne Yok'), 'Ne Var Ne Yok')

    def test_everyday_question_does_not_bring_a_note_that_shares_one_word(self):
        self.note('notes/klasor.md', 'Klasör düzeni: indirilenler her cuma boşaltılır.')
        self.note('notes/hatalar.md', 'Hata kodları tabloda duruyor.')
        self.note('notes/neler.md', '# Neler\n\nHaftanın güzel anları bu sayfaya yazılır.')
        self.note('notes/kose.md', '# Ne Var Ne Yok\n\nKöşe yazısı cuma günü çıkıyor.')
        for query, expected in (('klasörde ne var', []), ('klasörde neler var', []), ('neler klasörlendi', []),
                                ('bu hata hakkında ne biliyoruz', []), ('hatada ne yazıyor', []),
                                ('neler var', []), ('ne var ne yok', []), ('notlarda neler var', []),
                                ('klasör hakkında ne var', ['klasor']), ('Neler', ['neler']),
                                ('Neler sayfasına haftayı ekle', ['neler']), ('Ne Var Ne Yok köşesi', ['kose'])):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), expected)

    def test_note_search_needs_more_than_one_shared_word_only_in_strict_mode(self):
        self.note('notes/topic.md', 'Konu bilgisi burada.')
        daily = ['daily/2026-09-11.md']
        for query, options, expected in (
                ('is the budget approved', {}, daily), ('is the budget approved', {'strict': False}, daily),
                ('is the budget approved', {'strict': True}, []),
                ('screenshot problem and deploy calendar', {'strict': False}, daily),
                ('screenshot problem and deploy calendar', {'strict': True}, []),  # daily logs stay out
                ('why is the GoPlus quota wasted', {'strict': True}, ['knowledge/goplus-quota.md']),
                ('konu', {'strict': True}, ['notes/topic.md']),
                ('konu konusunda', {'strict': True}, ['notes/topic.md'])):
            with self.subTest(query=query, options=options):
                self.assertEqual(self.retrieved(query, **options), expected)
        result = self.store.retrieve('thanks that was great', strict=True)
        self.assertEqual((result['records'], result['abstained']), ([], True))

    def test_strict_keep_wins_over_exclude_and_matches_whole_path_components(self):
        kept = 'proj/İstanbul Arşivi/Kurallar.md'
        self.note(kept, 'Quartz rollback uses the amber switch.', id='project-rules')
        self.note('project/Kurallar.md', 'Quartz rollback uses the violet switch.', id='sibling-rules')
        for prefix in ('proj', 'proj/', 'proj\\İstanbul Arşivi\\', kept, ''):
            with self.subTest(prefix=prefix):
                self.configure(strict_exclude=['proj/', 'project/'], strict_keep=[prefix])
                expected = [kept] if prefix else []
                self.assertEqual(self.retrieved('quartz rollback switch', strict=True), expected)
                self.assertEqual(self.sources('quartz rollback switch'), expected)


class StrictHookTest(unittest.TestCase):
    """The prompt hook as a client starts it."""

    def test_only_a_meaningful_match_injects_source_backed_context(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-strict-hook-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault, state, home = root / 'vault', root / 'state', root / 'home'
        home.mkdir()
        env = {'HOME': str(home), 'USERPROFILE': str(home), 'APPDATA': str(home / 'appdata'),
               'LOCALAPPDATA': str(home / 'localappdata'), 'TEMP': str(root), 'TMP': str(root),
               'PATH': isolated_path(), 'PYTHONIOENCODING': 'utf-8', 'PYTHONDONTWRITEBYTECODE': '1',
               'BEYIN_V3_NO_SPAWN': '1'}
        env.update({key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR') if key in os.environ})
        for source, text in (('knowledge/goplus-quota.md', SHORT_NOTE), ('daily/2026-09-11.md', LONG_LOG)):
            (vault / source).parent.mkdir(parents=True)
            (vault / source).write_text(text, encoding='utf-8')
        SyncEngine(vault, state).sync()

        def invoke(prompt):
            payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'strict-session',
                       'event_id': 'strict-' + prompt[:8], 'cwd': str(vault), 'prompt': prompt}
            hook = patient_hook(root, SCRIPTS / 'beyin_v3_hook.py')
            result = subprocess.run([sys.executable, str(hook), '--vault', str(vault), '--state', str(state),
                                     '--harness', 'claude'], input=json.dumps(payload), capture_output=True,
                                    text=True, env=env, check=True)
            return json.loads(result.stdout)

        self.assertEqual(invoke('is the budget approved'), {})
        self.assertEqual(invoke('thanks that was great'), {})
        context = invoke('why is the GoPlus quota wasted')['hookSpecificOutput']['additionalContext']
        self.assertIn('knowledge/goplus-quota.md', context)
        self.assertNotIn('daily/2026-09-11.md', context)


class AcknowledgementTest(StrictVault):
    NOTES = {
        'knowledge/a.md': 'Devam eden iş: tamam durumu, evet onayı ve yes done go continue notları; '
                          'kuvars gözlemevi kalibrasyonu.',
        'knowledge/b.md': 'Evet tamam devam: onaylıyorum, bitti, peki olur. Tarih ve durum listesi, kuvars günlüğü.',
        'knowledge/c.md': 'Başka konu: hepsi yap, teşekkürler sağol, ok okay. Durum raporu ve tarih kaydı.',
        'knowledge/d.md': 'Tamam yap devam bitti evet onayla hayır: yes no done go continue; durum tarih.',
        **FILLERS,
    }

    def test_an_acknowledgement_brings_nothing_and_any_topic_word_keeps_the_search(self):
        self.configure(strict_floor=0.0)
        for prompt in ('evet', 'Tamam, devam', 'tamam yap', 'Evet, onaylıyorum', 'peki olur', 'Yes, done',
                       'ok go continue',
                       'teşekkürler sağol', 'hayır', 'bitti'):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.sources(prompt), [])
        self.assertTrue(self.sources('durum'))
        self.assertTrue(self.sources('tarih'))
        for prompt in ('tamam, kuvars gözlemevi', 'evet devam kuvars kalibrasyonu'):
            with self.subTest(prompt=prompt):
                self.assertIn('knowledge/a.md', self.sources(prompt))


class ParticleTest(StrictVault):
    """Particles are removed as exact words before stemming, so they never count as a second shared term."""
    NOTES = {'knowledge/target.md': 'Yeni çok kuvars gözlemevi kalibrasyonu burada anlatılır.',
             **{f'knowledge/other{n}.md': f'Sentetik not {n} baska konular hakkinda bilgi icerir '
                                          f'tablo grafik rapor {n}.'
                for n in range(10)}}

    def setUp(self):
        super().setUp()
        self.configure(strict_floor=0.0)

    def test_only_topic_words_find_the_note(self):
        for query, expected in (
                ('yeni çok da kuvars cihaz', []), ('yeni çok', []), ('tamam yap', []),
                ('yenisi kuvars', ['target']),  # another word with the stem of the particle "yeni"
                ('kuvars gözlemevi', ['target']), ('yeni kuvars gözlemevi da', ['target']), ('kuvars', ['target'])):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), expected)
        self.assertNotIn('yeni', passage._particle_stripped_tokens('yeni çok da'))
        self.assertIn('yeni', passage._particle_stripped_tokens('yenisi'))
        self.assertIn('kuvars', passage._particle_stripped_tokens('yeni çok da kuvars'))

    def test_a_name_ending_after_an_apostrophe_is_no_shared_word(self):
        self.note('knowledge/aile.md', "Ayşe'nin randevusu salı günü. Annemi de ara.")
        self.note('knowledge/otel.md', "A'la Otel, Bursa.")
        self.note('knowledge/kdv.md', "KDV beyanı ayın 28'inde.")
        for query, found in (("Mustafa'nın randevusu", []), ('Mustafa’nın randevusu', []),
                             ("Ayşe'nin randevusu", ['aile']),
                             ("Ayşe'yi", ['aile']), ("KDV'yi", ['kdv']), ("A'la Otel", ['otel'])):
            with self.subTest(query):
                self.assertEqual(self.names(query), found)
        self.assertEqual(runtime.query_term_coverage("Ayşe'yi", [{'text': 'Ayşe aradı.'}]), (['ayse'], []))


class SingleTermAndNumberTest(StrictVault):
    """One keyword is enough; a second word or a short number has to be evidence of its own (#304, #358)."""

    def assert_both(self, query, expected):
        with self.subTest(query=query):
            self.assertEqual(self.sources(query), expected)
            self.assertEqual(self.retrieved(query, strict=True), expected)

    def test_single_keyword_respects_every_gate_in_both_strict_paths(self):
        self.note('knowledge/calculus.md', 'Calculus derivatives are explained here.')
        self.note('notes/groceries.md', 'A grocery list for this week.')
        self.note('notes/hidden.md', 'Calculus confidential details.', visibility='private')
        self.note('daily/2026-10-11.md', 'Calculus was mentioned today.')
        self.note('knowledge/old.md', 'Calculus old reference.')
        (self.vault / 'knowledge/old.md').write_text('Changed after indexing.', encoding='utf-8')
        for query, expected in (('calculus', ['knowledge/calculus.md']), ('calculus quantum', []), ('unknownword', []),
                                ('', [])):
            self.assert_both(query, expected)

    def test_incidental_keyword_in_long_hub_stays_below_note_level_floor(self):
        self.note('notes/hub.md', 'Weekly hub: calculus. ' + ' '.join('topic' + str(i) for i in range(400)))
        self.assertEqual(self.retrieved('calculus', strict=True), [])

    def test_short_numbers_are_no_topic_and_long_numbers_and_codes_are(self):
        for source, title, text in (
                ('knowledge/general.md', 'Genel Not',
                 'Sürüm 1.2.3 yayınlandı. Adım 1: ayarları yap. Adım 2: testi çalıştır. Madde 42 geçerli.'),
                ('knowledge/cycle.md', 'Cycle 200 Mekanizması', 'Cycle 200 delik mekanizması ve tork hesaplamaları.'),
                ('knowledge/release.md', '722b4dd Yayını', '722b4dd yayını ve paketleme detayları.'),
                ('knowledge/goals.md', '2026 Hedefleri', '2026 yılı hedefleri ve bütçe planlaması.')):
            self.note(source, text, title=title)
        for query in ('1-2-3', '1 2 3', '1 2', '2.', '1', '42', '99', 'seçenek 1'):
            self.assert_both(query, [])
        for query, source in (('Cycle 200 delik', 'cycle'), ('2026 hedefleri', 'goals'), ('722b4dd yayını', 'release')):
            self.assert_both(query, [f'knowledge/{source}.md'])
        self.assertEqual(self.store.candidates('1 2 3', strict=True), [])
        self.assertIn('knowledge/general.md', self.retrieved('1 2 3', strict=False))


QUERY = 'quartz observatory calibration'
TEXT = 'Quartz observatory calibration uses a zircon reference.'
ARCHIVE = '📦 900-Archive/'
LIVE, ARCHIVED = 'knowledge/live.md', ARCHIVE + 'snapshot.md'
COLD = '''
import importlib.util
import json
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
for name in json.loads(sys.argv[4]):
    __import__(name)
import beyin_v3 as runtime
missing = importlib.util.find_spec('beyin_v3_passage') is None
store = runtime.MemoryStore(Path(sys.argv[2]), Path(sys.argv[3]))
try:
    strict = store.retrieve(sys.argv[5], strict=True, limit=20)
    historical = store.retrieve(sys.argv[5], strict=False, limit=20)
    context = store.context_for('hermes', sys.argv[5], strict=True, limit=20)
finally:
    store.close()
print(json.dumps({'missing': missing,
                 'strict': [r['source'] for r in strict['records']],
                 'historical': sorted(r['source'] for r in historical['records']),
                 'context': [r['source'] for r in context['records']]}))
'''


@contextmanager
def passage_unavailable():
    original = builtins.__import__

    def unavailable(name, *args, **kwargs):
        if name == 'beyin_v3_passage':
            raise ModuleNotFoundError('simulated unavailable passage module', name=name)
        return original(name, *args, **kwargs)

    with patch('builtins.__import__', side_effect=unavailable):
        yield


class ExclusionTest(StrictVault):
    """Without the passage search strict context still honors the exclusions; explicit history stays available."""
    NOTES = {LIVE: TEXT}

    def fallback(self, strict=True):
        with patch.object(passage, 'context_for', side_effect=RuntimeError('forced passage failure')) as failed:
            context = self.store.context_for('hermes', QUERY, strict=strict, limit=20)
        self.assertEqual(failed.call_count, int(strict))
        return context

    def assert_strict(self, expected=(LIVE,)):
        self.assertEqual(self.retrieved(QUERY, strict=True, limit=20), list(expected))
        self.assertEqual([record['source'] for record in self.fallback()['records']], list(expected))

    def stale_note(self):
        self.note('knowledge/stale.md', TEXT)
        (self.vault / 'knowledge/stale.md').write_text('changed source', encoding='utf-8')

    def test_an_excluded_archive_is_left_to_explicit_history(self):
        self.configure(strict_exclude=[ARCHIVE], strict_floor=0.47)
        self.note(ARCHIVED, TEXT)
        self.assert_strict()
        self.assertEqual([record['source'] for record in self.store._retrieve(QUERY, strict=True, candidate_only=True)],
                         [LIVE])
        self.assertCountEqual(self.retrieved(QUERY, strict=False), [LIVE, ARCHIVED])
        for context in (self.store.context_for('hermes', QUERY, strict=False), self.fallback(strict=False)):
            self.assertCountEqual([record['source'] for record in context['records']], [LIVE, ARCHIVED])

    def test_an_unavailable_passage_module_closes_the_strict_paths_only(self):
        self.configure(strict_exclude=[ARCHIVE], strict_floor=0.47)
        self.note(ARCHIVED, TEXT)
        self.note('receipts/record.md', TEXT)
        with passage_unavailable():
            self.assertEqual(self.store.retrieve(QUERY, strict=True, limit=20), runtime.pack_context([], 20, 8000))
            self.assertEqual(self.store._retrieve(QUERY, strict=True, candidate_only=True), [])
            self.assertEqual(self.store.context_for('hermes', QUERY, strict=True, limit=20),
                             runtime.pack_context([], 20, 8000))
            self.assertCountEqual(self.retrieved(QUERY, strict=False), [LIVE, ARCHIVED, 'receipts/record.md'])
            self.stale_note()
            self.assertEqual(self.store.retrieve(QUERY, strict=True, limit=3, budget_chars=321),
                             runtime.pack_context([], 3, 321, stale_count=1))

    def cold_retrieval(self, scripts, imports):
        result = subprocess.run([sys.executable, '-B', '-c', COLD, str(scripts), str(self.store.state_dir),
                                 str(self.vault),
                                 json.dumps(imports), QUERY], cwd=self.root, capture_output=True, text=True, timeout=30,
                                check=True)
        return json.loads(result.stdout)

    def test_cold_interpreter_with_either_import_order_and_without_the_passage_module(self):
        self.configure(strict_exclude=[ARCHIVE], strict_floor=0.47)
        self.note(ARCHIVED, TEXT)
        without = self.root / 'scripts-without-passage'
        without.mkdir()
        for source in SCRIPTS.glob('*.py'):
            if source.name != 'beyin_v3_passage.py':
                shutil.copyfile(source, without / source.name)
        for scripts, imports, found in ((SCRIPTS, ['beyin_v3', 'beyin_v3_passage'], [LIVE]),
                                        (SCRIPTS, ['beyin_v3_passage', 'beyin_v3'], [LIVE]),
                                        (without, ['beyin_v3'], [])):
            with self.subTest(imports=imports):
                self.assertEqual(self.cold_retrieval(scripts, imports), {
                    'missing': scripts == without, 'strict': found, 'context': found,
                    'historical': sorted([LIVE, ARCHIVED])})

    def test_unicode_case_and_separator_normalization_matches_passage_pool(self):
        canonical = '📦 900-Arşiv/'
        for source_form, config_form in (('NFC', 'NFD'), ('NFD', 'NFC')):
            with self.subTest(source_form=source_form, config_form=config_form):
                self.note(unicodedata.normalize(source_form, canonical) + source_form + '.md', TEXT)
                self.configure(strict_floor=0.47, strict_exclude=[
                    unicodedata.normalize(config_form, canonical).upper().replace('/', '\\')])
                records, _ = self.store._eligible()
                pool = passage.pool(self.store, records, exclude=passage.settings(self.store.state_dir)['exclude'])
                self.assertEqual({record['source'] for record in pool}, {LIVE})
                self.assert_strict()

    def test_daily_logs_and_receipts_are_excluded_whatever_the_settings_say(self):
        for id, source in (('daily', 'daily/log.md'), ('receipt', 'receipts/record.md'),
                           ('case-daily', 'Daily/log.md'), ('case-receipt', 'Receipts/record.md')):
            self.note(source, TEXT, id=id)
        self.assert_strict()
        for config in ('{invalid', '{"strict_exclude": [null]}', '[]'):
            with self.subTest(config=config):
                (self.store.state_dir / 'retrieval.json').write_text(config, encoding='utf-8')
                self.assert_strict()
        self.note(ARCHIVED, TEXT)
        self.configure(strict_exclude=[ARCHIVE], strict_floor=0.47)
        self.assert_strict()
        self.assertEqual(passage.settings(self.store.state_dir)['floor'], 0.47)

    def test_fallback_preserves_context_pack_metadata(self):
        self.stale_note()
        expected = runtime.pack_context([record for record in self.store._records() if record['id'] == 'live'],
                                        20, 8000, stale_count=1)
        found = self.fallback()
        self.assertEqual(found, expected)
        self.assertIsInstance(found, runtime.PackedContext)


class IdentifierTokenTest(unittest.TestCase):
    """D-68, ADR-0007 and 2026/213 are terms of their own, in a prompt and in a note."""

    def test_a_code_is_one_token_in_both_spellings(self):
        for text, codes in (
                ("bkz. D-68'i ve ADR-0007; 2026-11-17 tarihli", {'d-68', 'd68', 'adr-0007', 'adr0007'}),
                ('CVE-2026-109619 ve utf-8, gpt-4, e-posta', {'cve-2026-109619', 'cve2026109619'}),
                ('GÖREV-42', {'gorev-42', 'gorev42'}), ('APİ-42', {'api-42', 'api42'}),
                ('ÇÖZÜM-10', {'cozum-10', 'cozum10'}),
                ('SÜRÜM-10', {'surum-10', 'surum10'}), ("IŞIK-15'i", {'isik-15', 'isik15'}),
                ('I\u0307Ş-77', {'is-77', 'is77'}),
                ('görev‑42', {'gorev-42', 'gorev42'}), ('2026-12-01-GÖREV-42-not', {'gorev-42', 'gorev42'}),
                ('2026-12-01-ADR-7', set()), ('2026-12-01-15 claude-mem', set())):
            with self.subTest(text=text):
                self.assertEqual(passage._identifier_tokens(text), codes)

    def test_the_words_and_codes_of_a_passage_come_from_one_fold(self):
        for text in ("GÖREV-42 kaydı, claude\u2010mem ve D-68'i", 'İSTANBUL ıhlamur e-posta məktəb',
                     '\u210c-10 ﬁnans-12 ２０２６',
                     'plain', ''):
            with self.subTest(text=text), patch.object(passage, '_fold', wraps=passage._fold) as fold:
                tokens = passage._passage_tokens(text)
                self.assertEqual(fold.call_count, 1)
                self.assertEqual(tokens, passage._tokens(text) | passage._identifier_tokens(text))

    def test_a_query_pairs_each_code_with_its_joined_spelling_once(self):
        _, compounds = passage._query_terms('ADR-0007 ve ADR-0008', set())
        self.assertEqual((compounds.get('adr-0007'), compounds.get('adr-0008')), ('adr0007', 'adr0008'))
        self.assertNotIn('adr', compounds)
        _, compounds = passage._query_terms('A-10-20 ve A-1020', set())
        self.assertEqual(list(compounds.values()).count('a1020'), 1)


class IdentifierSearchTest(StrictVault):
    NOTES = {
        'knowledge/kararlar.md': '# Kararlar\n\nD-68 kararı: kuvars gözlemevi kalibrasyonu haftalık yapılır.\n\n'
                                 'D-69 kararı: arşiv sayfası yeniden adlandırılır.',
        'knowledge/yazim.md': 'Kısa yazım notu: D68 kodu başka bir listede bitişik yazılmıştır, kuvars ile ilgisi yok.',
        'knowledge/adr.md': 'ADR-0007 mimari kararı: kuyruk sağlayıcısı değiştirilmez, tablo grafik rapor notları.',
        'knowledge/genel.md': 'Genel d notu: 68 kalem listesi ve tablo grafik rapor.',
        'knowledge/uzun.md': 'Uzun kayıt. ' + LONG + ' Karar D-71 burada kayıtlıdır. ' + LONG,
        **FILLERS,
    }

    def add(self, **texts):
        for name, text in texts.items():
            self.note(f'knowledge/{name}.md', text)

    def test_one_exact_code_in_either_spelling_finds_its_note(self):
        for query, found, absent in (
                ('D-68', {'kararlar', 'yazim'}, {'genel'}), ("D-68'i", {'kararlar'}, set()),
                ('D-68’e bak', {'kararlar'}, set()),
                ('D68', {'kararlar'}, set()), ('tamam ADR-0007 üzerinde ilerle', {'adr'}, set()),
                ("tamam D-68'e geç", {'kararlar'}, set()), ('D-70', set(), {'kararlar'})):
            with self.subTest(query=query):
                names = set(self.names(query))
                self.assertLessEqual(found, names)
                self.assertFalse(absent & names)

    def test_an_exact_code_clears_the_floor_and_ordinary_words_do_not(self):
        self.add(uzun_not='Uzun kayıt. ' + LONG + ' Karar ADR0007 burada kayıtlıdır. ' + LONG)
        self.configure(strict_floor=2.0)
        self.assertEqual(self.names('D-71'), ['uzun'])
        self.assertIn('uzun_not', self.names('ADR-0007'))
        self.assertEqual(self.names('kuvars gözlemevi kalibrasyonu'), [])

    def test_codes_that_share_only_their_last_letter_do_not_match(self):
        self.add(cozum='ÇÖZÜM-10 kaydı: mercek hizası yenilendi.', surum='SÜRÜM-10 kaydı: tarayıcı desteği eklendi.',
                 api='APİ-42 anahtarı her ay döner.')
        for query, name in (('ÇÖZÜM-10', 'cozum'), ('cozum-10', 'cozum'), ('SÜRÜM-10', 'surum'), ('APİ-42', 'api')):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), [name])

    def test_an_identifier_after_the_date_or_project_of_a_file_name_is_found(self):
        cases = (('GÖREV-42', '2026-12-01-GÖREV-42'), ('GÖREV-43 bitti mi', '20261201-GÖREV-43'),
                 ('cozum-44', '01-12-2026-ÇÖZÜM-44'), ("İŞ-45'i aç", 'proje-İŞ-45'),
                 ("ADR-0046'ya bak", '2026-12-02-ADR-0046'))
        self.add(**{name: 'Cuma günü kapandı.' for _, name in cases})
        for query, name in cases:
            with self.subTest(query=query):
                self.assertEqual(self.names(query), [name])

    def test_a_case_number_finds_its_own_case_only(self):
        self.add(su='# Pınar su 2026/213\n\n2 adet steril. 19.01.2027 14.20 laboratuvara numune teslimi',
                 depo='# Poyraz depo 2026/481\n\nfotolar kaç tane eksik?',
                 eski='# Geçen yıl 2025/213\n\nDuruşma ertelendi.',
                 vadi='# Vadi miras 2026/89\n\n17.30 veraset evrakını tarayıcıya ver', diger='2026/890 16.00 imza')
        self.note('knowledge/telefon.md', '2026/213 saat kaçta kaç tane lazım?', visibility='private')
        for prompt, expected in (('2026/213 saat kaçta kaç tane lazım?', ['su']), ('2026/213', ['su']),
                                 ('2026/89 bugün ne zamana kadar?', ['vadi']), ('2026/89', ['vadi']), ('2026/98', [])):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.names(prompt), expected)

    def test_school_year_and_month_do_not_name_another_case(self):
        self.add(lale='Lale okul 2025/418\nFişi taşıma şirketi kesti.',
                 tarife='2026/2027 servis ücreti, 2026/12 ödemesi')
        for prompt in ('2025/418 için 2026/2027 servis ücreti', '2025/418 için 2026/12 ödemesi'):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.names(prompt), ['lale'])

    def test_multi_letter_and_long_number_identifiers_match_catenated_notes(self):
        self.add(not_a='Kayıt: ADR0007 kararı kuyruk sistemini sabitler.',
                 not_b='Mimari ADR listesinde ADR0007 kaydı yer alır.',
                 not_c='Genel ADR listesi: başka bir mimari not.',
                 not_d='Güvenlik bülteni: CVE2026109619 açığı kapatıldı.',
                 not_e='Kayıt: K100 numaralı test tamamlandı.')
        for query, found in (('ADR-0007', {'not_a', 'not_b'}), ('tamam ADR-0007 üzerinde ilerle', {'not_a', 'not_b'}),
                             ('ADR-0007 veya ADR0007', {'not_a', 'not_b'}), ('CVE-2026-109619', {'not_d'}),
                             ('CVE-2026-109619 yaması', {'not_d'}), ('K-100', {'not_e'})):
            with self.subTest(query=query):
                names = set(self.names(query))
                self.assertLessEqual(found, names)
                self.assertNotIn('not_c', names)

    def test_a_long_prompt_keeps_a_rare_catenated_identifier(self):
        self.add(optik='AB12 mercek prizma yansıma.', katalog='AB bileşen kataloğu ve radar denetimi.')
        self.configure(strict_floor=0.0)
        tail = ' mercek prizma yansıma radar ' + 'varsayımsal ' * 150
        self.assertIn('optik', self.names('AB-12' + tail))
        self.assertNotIn('optik', self.names('AB-13' + tail))

    def test_long_prompt_drops_common_catenated_spelling_beside_a_rare_exact_one(self):
        self.add(exact='AB-12 optik kodu.', optik='AB12 mercek prizma yansıma.', katalog='radar.',
                 **{f'code{n}': 'AB12 örnek kodu.' for n in range(8)})
        self.configure(strict_floor=0.0)
        self.assertEqual(self.names('AB-12 mercek prizma yansıma radar ' + 'varsayımsal ' * 150), ['exact'])

    def test_long_prompt_catenated_matches_still_need_shared_terms(self):
        self.add(optik='AB12 mercek prizma yansıma.', katalog='kuvars gözlemevi kalibrasyon zirkon.')
        self.configure(strict_floor=0.0)
        padding = ' varsayımsal' * 150
        self.assertIn('optik', self.names('AB-12'))
        self.assertEqual(self.names('AB-12' + padding), ['optik'])
        self.assertEqual(self.names('AB-12 kuvars gözlemevi kalibrasyon zirkon' + padding), ['katalog'])


ASK = "MQTT'yi kısaca açıklar mısın?"


class ShortSubjectTest(StrictVault):
    """A short Turkish request for one technical name is enough; the two-term rule stays for real topics."""

    def seed(self, key='queue', name='MQTT', **fields):
        return self.note(f'notes/{key}.md', f'{name} istemcisi olayları sırayla işler.', title=f'{name} istemcisi',
                         **fields)

    def test_acronym_or_file_requested_by_name_returns_a_source_excerpt(self):
        for key, name, query in (
                ('queue', 'MQTT', ASK), ('report', 'R8', "Şimdi R8'e geçelim."), ('mobile', 'iPad', 'peki ya iPad?'),
                ('station', 'İETT', 'İETT hakkında bilgi verir misin?'),
                ('config', '.gitignore', ".gitignore'u güncelle"),
                ('fmt', 'guide.md', 'guide.md dosyasını düzelt')):
            with self.subTest(query=query):
                self.seed(key, name)
                context = self.strict(unicodedata.normalize('NFD', query))
                record, = context['records']
                self.assertEqual((record['id'], record['source']), (key, f'notes/{key}.md'))
                self.assertIn(name, record['text'])
                self.assertEqual(context.evidence[key]['source_sha256'], record['source_sha256'])
                self.assertEqual(context.evidence[key]['channel'], 'strict')

    def test_real_second_topic_unknown_terms_and_urls_never_count_as_padding(self):
        self.seed()
        for query in ('MQTT kuantum', 'MQTT öneri maliyeti', 'MQTT HTTP', 'geçelim MQTT video',
                      'MQTT ile VaR hakkında bilgi ver', 'VaR ile MQTT hakkında bilgi ver',
                      'https://example.org/MQTT geçelim', 'MQTT göndermeyin', 'MQTT değil kısaca açıkla',
                      'MQTT x açıkla', 'MQTT 8 açıkla', 'MQTT 🐍 açıkla', 'MQTT こんにちは açıkla', 'MQTT + VPS',
                      'MQTT.org konusuna geçelim'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [])

    def test_unrecognized_wrappers_name_nothing(self):
        for query in ('MQTT ikinci konu', 'Q7 S8 hakkında', 'worker.pyx ile devam', 'Kısaca Q1.1',
                      'ACME olağandışı', 'CORE-017 hakkında', "API'unknown kısaca anlat", 'teşekkürler',
                      'a' * 50000 + ' API hakkında', 'aç ' * 16 + 'K8', 'K8 ile HTTP hakkında',
                      'K8 yok', 'K8 hayır', 'K8 aç http://foo.test', 'k8 hakkında x'):
            with self.subTest(query=query[:40]):
                self.assertIsNone(passage._requested_name(query))

    def test_no_title_only_or_body_only_evidence_and_no_partial_code(self):
        self.note('notes/one.md', 'MQTT istemcisi olayları sırayla işler.', title='Taşıma')
        self.note('notes/two.md', 'Genel içerik örneği.', title='MQTT')
        for n, code in enumerate(('MQTT-2', 'MQTT.example', 'MQTT_py', r'folder\MQTT', r'MQTT\cfg', 'MQTT‐2', 'MQTT‑2',
                                  'MQTT́',
                                  'MQTT．com')):
            self.seed('suffix' + str(n), code)
        self.assertEqual(self.sources(ASK), [])

    def test_two_notes_that_carry_the_name_are_ambiguous(self):
        def note(source, title, text):
            return lambda: self.note(source, text, title=title)

        # The first note, whether it answers alone, the note that makes it ambiguous, the name.
        for first, alone, second, name in (
                (lambda: self.seed('in'), True, lambda: self.seed('out'), 'MQTT'),
                (lambda: self.seed('kob', 'KOB'), True, note('notes/b.md', 'KOB ' + 'tanım ' * 80, 'KOB farklı konu'),
                 'KOB'),
                (lambda: self.seed('a', 'İŞLEM'), True, lambda: self.seed('c', 'I\u0307ŞLEM'), 'İŞLEM'),
                (note('notes/one.md', 'TQR', 'Protokol kararı ertelendi.'), False,
                 note('notes/two.md', 'Uygulama', 'TQR kullanılıyor.'), 'TQR')):
            with self.subTest(name=name):
                source = first()['source']
                self.assertEqual(self.sources(name + ' kısaca açıkla'), [source] if alone else [])
                second()
                for limit in (1, 5):
                    self.assertEqual(self.sources(name + ' kısaca açıkla', limit=limit), [])

    def test_no_visibility_project_lifecycle_or_weight_exception(self):
        self.seed('private', visibility='private')
        self.seed('removed', status='archived')
        self.seed('other', project='elsewhere')
        self.seed('ok', project='place')
        self.assertEqual(self.sources(ASK, project='place'), ['notes/ok.md'])
        self.assertEqual(self.sources(ASK, project='missing'), [])
        self.assertEqual(self.sources(ASK, project='place', limit=0), [])
        self.configure(strict_floor=2.0)
        self.assertEqual(self.sources(ASK, project='place'), [])
        self.configure(strict_floor=0.2)
        (self.vault / 'notes/ok.md').write_text('Changed before sync.', encoding='utf-8')
        self.assertEqual(self.sources(ASK, project='place'), [])

    def test_excluded_untrusted_retired_and_superseded_notes_are_not_alternatives(self):
        self.note('daily/2026-01-07.md', 'LDR saha raporu.', title='LDR raporu')
        self.seed('third_party', 'TQR', trust='untrusted')
        self.seed('archived', 'ZPK', status='archived')
        self.seed('closed', 'RJW', status='done', kind='task')
        self.seed('old', 'FWP')
        self.note('notes/latest.md', 'Başka karar.', supersedes=['old'])
        for name in ('LDR', 'TQR', 'ZPK', 'RJW', 'FWP'):
            with self.subTest(name=name):
                self.assertEqual(self.sources(name + ' kısaca açıkla'), [])

    def test_body_and_heading_have_canonical_spelling_and_whole_name_boundaries(self):
        self.seed('bus', unicodedata.normalize('NFD', 'İETT'))
        self.seed('mixed', 'I\u0307ŞLEM')
        self.note('notes/other.md', 'TXC' + chr(0x0327) + ' haberleri.', title='TXC haberleri')
        for query, expected in (("İETT'yi kısaca açıkla", ['bus']), ('İŞLEM kısaca açıkla', ['mixed']),
                                ("TXC'yi kısaca açıkla", [])):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), expected)

    def test_name_boundaries_accept_sentences_and_suffixes_and_reject_longer_literals(self):
        rejected = (r'folder\{}', r'{}\cfg', '{}‐2', '{}‑2', '{}́', '{}．com',
                    '{}?client=yes', '{}!text', "{}'other", "{}'yiz", "{}’yıx", '{};version', '{},ext',
                    "{}'nin-değeri", "{}'niş", "{}'yi:konu", '{}?!client', '{}...txt',
                    'part.{}', '@{}', '{}-next', 'https://{}/api', 'a_{}', '{}#', '{}+')
        accepted = ('{}?', '{}!', '{}…', '“{}”', "'{}'", "{}'yi", '{}’de.', '{}: rapor',
                    "{}'nin", '{}’nin', '“{}?”', '({}?)', '{}?!', '“{}’nun?!”')
        for forms, code, question in ((rejected, 'NET', 'için bilgi verir misin?'), (accepted, 'BUS', 'kısaca açıkla')):
            for n, form in enumerate(forms):
                self.seed(code + str(n), form.format(code + str(n)))
                with self.subTest(form=form):
                    self.assertEqual(self.names(f'{code}{n} {question}'), [code + str(n)] if forms == accepted else [])

    def test_envelope_repack_cannot_remove_the_only_evidence(self):
        body = 'dolgu ' * 130 + 'MQTT son metin.'
        self.note('notes/last.md', body, title='MQTT örneği')
        context = self.strict(ASK)
        self.assertEqual([record['id'] for record in context['records']], ['last'])
        for room in (250, 500, 800, 1000, 1100, 1400, 2500):
            with self.subTest(room=room):
                for result in (self.strict(ASK, budget_chars=room),
                               runtime.render_context(context, room, prefix='intro ' * 32)[1]):
                    for record in result['records']:
                        self.assertIn('MQTT', record['text'])
                        ranges = delivered_ranges(result.evidence['last'], record)
                        self.assertTrue(any('MQTT' in body[a:b] for a, b in ranges))

    def test_an_intro_that_only_matches_the_title_cannot_cover_a_real_section(self):
        for number in range(26):
            self.seed(str(number), 'Neutral')
        body = 'Bir.\n\nMQTT aboneleri olayları sırayla alır. Burada hız ve bant genişliği anlatılıyor.'
        self.note('notes/manual.md', body, title='MQTT protokolü')
        answer, = self.strict(ASK)['records']
        self.assertEqual(answer['id'], 'manual')
        self.assertIn('aboneleri', answer['text'])

    def test_short_incidental_mentions_do_not_consume_the_only_named_slot(self):
        for number in range(26):
            self.seed(str(number), 'Neutral')
        for number in range(6):
            self.note(f'notes/copy{number}.md', 'MQTT', title='Aktarım')
        self.note('notes/manual.md', 'MQTT kuyruğu taşır. Birden çok istemci burada.',
                  title='MQTT istemcisi arşiv ve notlar')
        for limit in (1, 5, 10):
            self.assertEqual(self.sources(ASK, limit=limit), ['notes/manual.md'])

    def test_existing_match_does_not_need_a_second_search(self):
        self.seed()
        with patch.object(passage, 'search', wraps=passage.search) as lookup:
            self.assertEqual(self.sources('MQTT istemcisi'), ['notes/queue.md'])
            self.assertEqual(lookup.call_count, 1)


if __name__ == '__main__':
    unittest.main()
