"""Automatic search should have evidence for what it adds to a turn."""
import json
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest

from v3_in_process import run_here
from v3_package_helpers import isolated_env, patient_hook, run_python

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
from beyin_v3_sync import SyncEngine

LONG_LOG = ('Session log. ' + ' '.join(f'filler{i}' for i in range(400)) +
            ' The team discussed the screenshot problem and the deploy calendar and the budget.')
SHORT_NOTE = 'Quartz observatory calibration: the GoPlus quota is wasted because every candidate is rescanned.'


class SearchCase(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)
        self.config = self.state / 'retrieval.json'

    def ingest(self, ident, text, source=None, **fields):
        source = source or f'knowledge/{ident}.md'
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        record = dict(id=ident, source=source, text=text, facts={}, kind='note', status='active',
                      visibility='internal', updated_at='2026-10-11T10:00:00Z')
        self.store.ingest({**record, **fields})

    def add(self, **notes):
        for ident, text in notes.items():
            self.ingest(ident, text)

    def ids(self, query):
        return [r['id'] for r in self.store.context_for('claude', query, strict=True)['records']]

    def check(self, cases):
        for prompt, expected in cases:
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), expected)


class QuestionTest(SearchCase):
    def setUp(self):
        super().setUp()
        self.ingest('daily-log', LONG_LOG, 'daily/2026-09-11.md')
        self.ingest('quota-note', SHORT_NOTE, 'knowledge/goplus-quota.md')
        self.ingest('grocery', 'Grocery list for the weekend: apples, bread, olive oil.', 'notes/grocery.md')

    def sources(self, query, **kwargs):
        return [record['source'] for record in self.store.retrieve(query, **kwargs)['records']]

    def test_question_form_does_not_hide_a_note_or_add_an_unrelated_one(self):
        self.ingest('unrelated', 'Depoda üç kapı var, anahtar bende.', 'notes/depo.md')
        for query in ('Quartz hakkında neler biliyoruz', 'Quartz hakkında ne var',
                      'Quartz hakkındaki notlarımda ne yazıyor'):
            with self.subTest(query=query):
                context = self.store.context_for('claude', query, strict=True)
                self.assertEqual([record['source'] for record in context['records']], ['knowledge/goplus-quota.md'])
        self.assertEqual(self.sources('ne var', strict=True), [])
        self.assertEqual(self.sources('var kapı', strict=False), ['notes/depo.md'])

    def test_wrapper_words_stay_when_the_notes_are_not_asked_about_a_topic(self):
        asks = runtime.asks_about_topic
        for query in ('Quartz hakkında ne var', 'Quartz konusundaki kararlar', 'Quartz ile ilgili neler var',
                      "Quartz'la ilgili ne yazıyor", 'notlarımda Quartz', 'kayıtlarda Quartz', 'Suna hakkında ne biliyoruz',
                      'su faturası hakkında ne var'):
            with self.subTest(query=query):
                self.assertTrue(asks(query))
        for query in ('klasörde neler var', 'ekranda ne yazıyor', 'Hakkında sayfasını güncelle', 'ilgili testleri çalıştır',
                      'şimdi ilgili dosyayı aç', 'dosya ne hakkında', 'bu hata hakkında ne biliyoruz',
                      'şu dosya hakkında ne var', 'onunla ilgili notlarda ne var', 'bunların hakkında ne biliyoruz'):
            with self.subTest(query=query):
                self.assertFalse(asks(query))
        self.assertIn('var', runtime._strict_query_tokens('JavaScript var hakkında ne biliyoruz'))
        # Hatırla and --strip-fillers share this text; a title made of these words keeps them.
        self.assertEqual(runtime.strip_query_fillers('Ne Var Ne Yok'), 'Ne Var Ne Yok')
        self.assertEqual(runtime.strip_query_fillers('konu konusunda').strip(), 'konu')
        self.assertEqual(runtime.strip_query_fillers('client-server hakkında').strip(), 'client-server')

    def test_everyday_question_does_not_bring_a_note_that_shares_one_word(self):
        self.ingest('folders', 'Klasör düzeni: indirilenler her cuma boşaltılır.', 'notes/klasor.md')
        self.ingest('errors', 'Hata kodları tabloda duruyor.', 'notes/hatalar.md')
        self.ingest('moments', '# Neler\n\nHaftanın güzel anları bu sayfaya yazılır.', 'notes/neler.md')
        self.ingest('column', '# Ne Var Ne Yok\n\nKöşe yazısı cuma günü çıkıyor.', 'notes/kose.md')
        for query, expected in (('klasörde ne var', []), ('klasörde neler var', []), ('neler klasörlendi', []),
                                ('bu hata hakkında ne biliyoruz', []), ('hatada ne yazıyor', []),
                                ('bu hata hakkında ne yazmıştım', []), ('ne yazmıştım', []),
                                ('neler var', []), ('ne var ne yok', []), ('notlarda neler var', []),
                                ('klasör hakkında ne var', ['notes/klasor.md']),
                                ('Neler', ['notes/neler.md']),
                                ('Neler sayfasına haftayı ekle', ['notes/neler.md']),
                                ('Ne Var Ne Yok köşesi', ['notes/kose.md'])):
            with self.subTest(query=query):
                context = self.store.context_for('claude', query, strict=True)
                self.assertEqual([record['source'] for record in context['records']], expected)

    def test_strict_retrieval_preserves_topic_shared_with_a_wrapper(self):
        self.ingest('topic-note', 'Konu bilgisi burada.', 'notes/topic.md')
        self.assertEqual(self.sources('konu', strict=False)[0], 'notes/topic.md')
        self.assertEqual(self.sources('konu konusunda', strict=False)[0], 'notes/topic.md')

    def test_strict_keep_matches_whole_path_components(self):
        kept = 'proj/İstanbul Arşivi/Kurallar.md'
        sibling = 'project/Kurallar.md'
        self.ingest('project-rules', 'Quartz rollback uses the amber switch.', kept)
        self.ingest('sibling-rules', 'Quartz rollback uses the violet switch.', sibling)
        for prefix in ('proj', 'proj\\İstanbul Arşivi\\', kept, ''):
            with self.subTest(prefix=prefix):
                (self.store.state_dir / 'retrieval.json').write_text(json.dumps({
                    'strict_exclude': ['proj/', 'project/'], 'strict_keep': [prefix],
                }, ensure_ascii=False), encoding='utf-8')
                expected = [kept] if prefix else []
                query = 'quartz rollback switch'
                self.assertEqual(self.sources(query, strict=True), expected)
                context = self.store.context_for('claude', query, strict=True)
                self.assertEqual([record['source'] for record in context['records']], expected)

    def test_strict_exclude_and_keep_match_turkish_dotted_i_folders(self):
        self.ingest('upper-i', 'Quartz rollback amber switch.', 'İçerik/taslak.md')
        self.ingest('dotless-i', 'Quartz rollback violet switch.', 'kız/not.md')
        self.ingest('kept-i', 'Quartz rollback cobalt switch.', 'proj/İstanbul Arşivi/Kurallar.md')
        (self.store.state_dir / 'retrieval.json').write_text(json.dumps({
            'strict_exclude': ['içerik/', 'kiz/', 'proj/'],
            'strict_keep': ['proj/istanbul arşivi/'],
        }, ensure_ascii=False), encoding='utf-8')
        # strict_exclude 'içerik/' hides 'İçerik/', strict_keep 'proj/istanbul arşivi/' keeps 'proj/İstanbul Arşivi/',
        # while 'kiz/' does not hide Turkish dotless-i 'kız/'.
        found = self.sources('quartz rollback switch', strict=True)
        self.assertNotIn('İçerik/taslak.md', found)
        self.assertIn('proj/İstanbul Arşivi/Kurallar.md', found)
        self.assertIn('kız/not.md', found)

    def test_a_folder_is_left_out_as_a_turkish_reader_spells_it(self):
        folders = ('Işık', 'IŞIK ARŞİVİ', unicodedata.normalize('NFD', 'İş Planı'))
        for number, folder in enumerate(folders):
            self.ingest(f'n{number}', f'Quartz rollback amber switch {number}.', f'{folder}/not.md')
        query = 'quartz rollback switch'
        for excluded, kept, left in (((), (), folders), (('ışık/',), (), folders[1:]), (('ışık arşivi/',), (), folders[:1] + folders[2:]),
                                     (('İŞ PLANI/',), (), folders[:2]),
                                     (('ışık',), ('ışık/not.md',), folders[:1] + folders[2:])):
            with self.subTest(excluded=excluded, kept=kept):
                self.config.write_text(json.dumps({'strict_exclude': excluded, 'strict_keep': kept}), encoding='utf-8')
                self.assertEqual(sorted(self.sources(query, strict=True)), sorted(f'{folder}/not.md' for folder in left))

    def test_strict_keep_matches_turkish_dotless_i_and_nfd_symmetrically(self):
        kept = 'Işık/kamu/not.md'
        hidden = 'Işık/gizli/not.md'
        receipt = 'receipts/rcpt-1.md'
        self.ingest('kept', 'Quartz rollback amber switch.', kept)
        self.ingest('hidden', 'Quartz rollback violet switch.', hidden)
        self.ingest('rcpt', 'Quartz rollback cobalt switch.', receipt)
        cases = (
            (['ışık/'], ['Işık/kamu/']),
            (['Işık/'], ['ışık/kamu/']),
            ([unicodedata.normalize('NFD', 'Işık/')], [unicodedata.normalize('NFD', 'Işık/kamu/')]),
            (['ışık/', 'receipts/'], ['Işık/kamu/', 'receipts/']),
        )
        for excluded, strict_keep in cases:
            with self.subTest(excluded=excluded, strict_keep=strict_keep):
                self.config.write_text(json.dumps({
                    'strict_exclude': excluded,
                    'strict_keep': strict_keep,
                }, ensure_ascii=False), encoding='utf-8')
                found = self.sources('quartz rollback switch', strict=True)
                self.assertIn(kept, found)
                self.assertNotIn(hidden, found)
                self.assertNotIn(receipt, found)

    def test_explicit_and_automatic_search(self):
        for query in ('is the budget approved', 'screenshot problem and deploy calendar'):
            self.assertIn('daily/2026-09-11.md', self.sources(query))
            self.assertEqual(self.sources(query, strict=True), [])
        self.assertTrue(self.store.retrieve('thanks that was great', strict=True)['abstained'])
        query = 'why is the GoPlus quota wasted'
        self.config.write_text('{"strict_exclude":["knowledge/"],"strict_keep":["knowledge/"]}', encoding='utf-8')
        self.assertEqual(self.sources(query, strict=True), ['knowledge/goplus-quota.md'])


class StrictHookTest(unittest.TestCase):
    def test_only_a_meaningful_match_reaches_the_prompt(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        vault, state = root / 'vault', root / 'state'
        env = dict(isolated_env(root / 'home'), BEYIN_V3_NO_SPAWN='1')
        for source, text in [('knowledge/goplus-quota.md', SHORT_NOTE), ('daily/2026-09-11.md', LONG_LOG)]:
            path = vault / source
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding='utf-8')
        engine = SyncEngine(vault, state)
        self.addCleanup(engine.store.close)
        engine.sync()
        hook = patient_hook(root, SCRIPTS / 'beyin_v3_hook.py')

        def invoke(prompt):
            payload = dict(hook_event_name='UserPromptSubmit', session_id='strict-session',
                           event_id='strict-' + prompt[:8], cwd=str(vault), prompt=prompt)
            result = run_here(hook, ['--vault', vault, '--state', state, '--harness', 'claude'], vault, env, payload)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(invoke('thanks that was great'), {})
        self.assertEqual(invoke('is the budget approved'), {})
        context = invoke('why is the GoPlus quota wasted')['hookSpecificOutput']['additionalContext']
        self.assertIn('knowledge/goplus-quota.md', context)
        self.assertNotIn('daily/2026-09-11.md', context)


class PromptTest(SearchCase):
    def test_acknowledgements_even_with_no_floor(self):
        self.config.write_text('{"strict_floor":0}', encoding='utf-8')
        notes = {
            "a": "Devam eden iş: tamam durumu, evet onayı ve yes done go continue notları; kuvars gözlemevi kalibrasyonu.",
            "b": "Evet tamam devam: onaylıyorum, bitti, peki olur. Tarih ve durum listesi, kuvars günlüğü.",
            "c": "Başka konu: hepsi yap, teşekkürler sağol, ok okay. Durum raporu ve tarih kaydı.",
            "d": "Tamam yap devam bitti evet onayla hayır: yes no done go continue; durum tarih.",
        }
        notes.update({f"filler{n}": f"Sentetik dolgu notu {n}: bütçe fatura tahsilat iade kargo palet stok sayım {n}." for n in range(12)})
        self.add(**notes)
        for prompt in ("evet", "Tamam, devam", "tamam yap", "Evet, onaylıyorum", "peki olur", "Yes, done",
                       "ok go continue", "teşekkürler sağol", "hayır", "bitti"):
            self.assertEqual(self.ids(prompt), [], prompt)
        for prompt in ('durum', 'tarih'):
            self.assertTrue(self.ids(prompt), prompt)
        for prompt in ('tamam, kuvars gözlemevi', 'evet devam kuvars kalibrasyonu'):
            self.assertIn('a', self.ids(prompt), prompt)

    def test_short_answers_and_real_numbers(self):
        # #358
        self.ingest('general', 'Sürüm 1.2.3 yayınlandı. Adım 1: ayarları yap. Adım 2: testi çalıştır. Madde 42 geçerli.')
        self.ingest('cycle', 'Cycle 200 delik mekanizması ve tork hesaplamaları.', title='Cycle 200 Mekanizması')
        self.ingest('hex', '722b4dd yayını ve paketleme detayları.', title='722b4dd Yayını')
        self.ingest('goals', '2026 yılı hedefleri ve bütçe planlaması.', title='2026 Hedefleri')
        cases = [(q, []) for q in ('1-2-3', '1 2 3', '1 2', '2.', '1', '42', '99', 'seçenek 1')]
        cases += [('Cycle 200 delik', ['cycle']), ('2026 hedefleri', ['goals']), ('722b4dd yayını', ['hex'])]
        self.check(cases)
        for query, expected in cases:
            self.assertEqual([r['id'] for r in self.store.retrieve(query, strict=True)['records']], expected, query)
        self.assertEqual(self.store.candidates('1 2 3', strict=True), [])
        self.assertIn('general', [r['id'] for r in self.store.retrieve('1 2 3')['records']])

    def test_pasted_prompt_needs_enough_rare_words(self):
        common = [f'yaygin{n:03d}x' for n in range(140)]
        prefix = ' '.join(common[:60])
        topic = 'kuvars gözlemevi kalibrasyonu burada anlatılır'
        for n in range(20):
            self.ingest(f'note{n}', prefix + f' konu{n}z sentetik dolgu')
        self.ingest('target', prefix + ' ' + topic)
        paste = 'Devir notu: ' + ' '.join(common) + '. {}. ' + 'Bu metin yapıştırıldı. ' * 40
        self.check([(paste.format(''), []), (paste.format(topic), ['target']),
                    (paste.format('kuvars gözlemevi konu0z konu1z'), []), ('kuvars gözlemevi', ['target'])])
        self.assertEqual(self.ids(' '.join(common[:6]) + ' kuvars')[0], 'target')

    def test_particles_and_apostrophes(self):
        for n in range(10):
            self.ingest(f'other{n}', f'Sentetik not {n} baska konular hakkinda bilgi icerir tablo grafik rapor {n}.')
        self.add(target="Yeni çok kuvars gözlemevi kalibrasyonu burada anlatılır.")
        self.check([('yeni çok da kuvars cihaz', []), ('yeni çok', []), ('tamam yap', []),
                    ('kuvars gözlemevi', ['target']), ('yeni kuvars gözlemevi da', ['target']), ('kuvars', ['target'])])
        self.add(aile="Ayşe'nin randevusu salı günü. Annemi de ara.", otel="A'la Otel, Bursa.", kdv="KDV beyanı ayın 28'inde.")
        self.check([("Mustafa'nın randevusu", []), ("Mustafa’nın randevusu", []), ("Ayşe'nin randevusu", ["aile"]),
                    ("Ayşe'yi", ["aile"]), ("KDV'yi", ["kdv"]), ("A'la Otel", ["otel"])])
        self.add(sunucu="İstanbul'daki sunucu ayarları güncellendi.", butce="İzmir'deki bütçe planı onaylandı.")
        self.assertEqual(self.ids("İstanbul'daki bütçe"), [])
        self.assertEqual(self.ids("İzmir'deki bütçe"), ["butce"])

    def test_a_dictated_bi_is_no_shared_word(self):
        self.add(vapur="bi gün vapurda, ilk ses korna.", rapor="Power BI ekranı yavaş açılıyor.")
        self.check([("kaskı verdim, bi de ilk linki sordu", []), ("Bi de ilk linki sordu", []), ("Power BI ekranı", ["rapor"])])

    def test_configured_exclusion_leaves_explicit_history_available(self):
        query = 'quartz observatory calibration'
        text = query + ' uses a zircon reference.'
        self.ingest('live', text)
        folder = '📦 900-Archive/'
        self.ingest('archive', text, folder + 'snapshot.md')
        self.config.write_text(json.dumps(dict(strict_exclude=[folder], strict_floor=0.47)), encoding='utf-8')
        self.assertEqual([r['id'] for r in self.store.candidates(query, strict=True)], ['live'])
        self.assertEqual({r['id'] for r in self.store.retrieve(query)['records']}, {'archive', 'live'})
        self.assertIn('archive', [r['id'] for r in self.store.context_for('hermes', query)['records']])
        for source, config in (('NFC', 'NFD'), ('NFD', 'NFC')):
            self.ingest(source, text, unicodedata.normalize(source, '📦 900-Arşiv/') + source + '.md')
            prefix = unicodedata.normalize(config, '📦 900-Arşiv').upper() + chr(92)
            self.config.write_text(json.dumps(dict(strict_exclude=[folder, prefix])), encoding='utf-8')
            self.assertEqual(self.ids(query), ['live'])
            self.assertEqual([r['id'] for r in self.store.retrieve(query, strict=True)['records']], ['live'])

    def test_daily_and_receipt_exclusions_survive_bad_config(self):
        query = 'quartz observatory calibration'
        for name in ('daily', 'receipts', 'Daily', 'Receipts', 'live'):
            self.ingest(name, query + ' uses a zircon reference.', f'{name}/{name}.md')
        for config in (None, '{invalid', '{"strict_exclude":[null]}', '[]', '{"strict_exclude":["archive/"]}'):
            if config:
                self.config.write_text(config, encoding='utf-8')
            self.assertEqual([r['id'] for r in self.store.retrieve(query, strict=True)['records']], ['live'], config)


if __name__ == "__main__":
    unittest.main()
