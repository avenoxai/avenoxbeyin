"""A short Turkish request for one technical name keeps the two-term rule for real topics."""
import unicodedata

from tests import v3_passage_test

passage = v3_passage_test.passage


class ShortSubjectTest(v3_passage_test.Vault):
    def seed(self, key='queue', name='MQTT', **fields):
        return self.ingest(key, f'{name} istemcisi olayları sırayla işler.', 'notes/' + key + '.md',
                           title=f'{name} istemcisi', **fields)

    def test_acronym_or_file_requested_by_name_returns_a_source_excerpt(self):
        for key, name, query in (
            ('queue', 'MQTT', "MQTT'yi kısaca açıklar mısın?"),
            ('report', 'R8', "Şimdi R8'e geçelim."),
            ('mobile', 'iPad', 'peki ya iPad?'),
            ('station', 'İETT', 'İETT hakkında bilgi verir misin?'),
            ('config', '.gitignore', ".gitignore'u güncelle"),
            ('fmt', 'guide.md', 'guide.md dosyasını düzelt'),
            ('chat', 'ChatGPT', "ChatGPT'yle ilgili bilgi ver"),
            ('summary', 'KasaÖzeti', "KasaÖzeti'ni göster"),
        ):
            with self.subTest(query=query):
                self.seed(key, name)
                context = self.strict(unicodedata.normalize('NFD', query))
                self.assertEqual([r['id'] for r in context['records']], [key])
                self.assertIn(name, context['records'][0]['text'])
                self.assertEqual(context['records'][0]['source'], 'notes/' + key + '.md')
                self.assertEqual(context.evidence[key]['source_sha256'], context['records'][0]['source_sha256'])
                self.assertEqual(context.evidence[key]['channel'], 'strict')

    def test_a_note_asked_for_by_its_file_name_is_found(self):
        for source, text in (('Ev/internet.md', 'Kurulum cuma sabah 9 oldu. Modem bizde kalacak.'),
                             ('Ev/Faturalar.md', 'internet eski ev 480, elektrik 642 lira. ' + 'Ödenen tutar yazıldı. ' * 60),
                             ('Ev/Alışveriş.md', 'İki ampul alınmış, çekmecede.'),
                             ('Ev/KVKK.md', 'Başvuru süresi otuz gün.'), ('Ev/Sigorta.md', 'Kasko şubatta.'), ('İş/Sigorta.md', 'Yenileme mayısta.')):
            self.ingest(source, text, source, title=source.rsplit('/', 1)[-1][:-3])
        self.ingest('gift', 'Sürpriz uçurtma.', 'Ev/Hediye.md', title='Hediye', visibility='private')
        for query, expected in (('internet notunu göster', ['Ev/internet.md']), ('alışveriş notum', ['Ev/Alışveriş.md']),
                                ('Faturalar notumu açar mısın?', ['Ev/Faturalar.md']), ('faturalar.md dosyasını aç', ['Ev/Faturalar.md']),
                                ('KVKK notunu göster', ['Ev/KVKK.md']), ('kvkk notunu göster', ['Ev/KVKK.md']),
                                ('Hediye notunu göster', []), ('sigorta notunu açar mısın', ['Ev/Sigorta.md', 'İş/Sigorta.md']), ('Modem notunu aç', []),
                                ('internet hızını ölç', []), ('internet göster', [])):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), expected)

    def test_real_second_topic_unknown_terms_and_urls_never_count_as_padding(self):
        self.seed()
        for query in ('MQTT kuantum', 'MQTT öneri maliyeti', 'MQTT HTTP', 'geçelim MQTT video',
                      'MQTT ile VaR hakkında bilgi ver', 'VaR ile MQTT hakkında bilgi ver',
                      'https://example.org/MQTT geçelim', 'MQTT göndermeyin', 'MQTT değil kısaca açıkla',
                      'MQTT x açıkla', 'MQTT 8 açıkla', 'MQTT 🐍 açıkla', 'MQTT こんにちは açıkla', 'MQTT + VPS', 'MQTT.org konusuna geçelim'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [])

    def test_the_only_note_of_that_name_and_no_partial_code(self):
        self.ingest('article', 'MQTT istemcisi olayları sırayla işler.', 'notes/one.md', title='Taşıma')
        self.ingest('mention', 'Genel içerik örneği.', 'notes/two.md', title='MQTT')
        self.seed('extra', 'MQTT-2')
        self.seed('site', 'MQTT.example')
        self.seed('pkg', 'MQTT_py')
        for n, code in enumerate((r'folder\MQTT', r'MQTT\cfg', 'MQTT‐2', 'MQTT‑2', 'MQTT́', 'MQTT．com')):
            self.seed('suffix' + str(n), code)
        self.assertEqual(self.sources("MQTT'yi kısaca açıklar mısın?"), ['notes/two.md'])

    def test_duplicate_titles_stay_ambiguous_even_with_a_one_record_budget(self):
        self.seed('in')
        self.seed('out')
        self.assertEqual(self.sources("MQTT'yi kısaca açıklar mısın?", limit=1), [])

    def test_no_visibility_project_lifecycle_or_weight_exception(self):
        self.seed('private', visibility='private')
        self.seed('removed', status='archived')
        self.seed('other', project='elsewhere')
        self.seed('ok', project='place')
        query = "MQTT'yi kısaca açıklar mısın?"
        self.assertEqual(self.sources(query, project='place'), ['notes/ok.md'])
        self.assertEqual(self.sources(query, project='missing'), [])
        self.assertEqual(self.sources(query, project='place', limit=0), [])
        self.configure(strict_floor=2.0)
        self.assertEqual(self.sources(query, project='place'), [])
        self.configure(strict_floor=0.2)
        (self.vault / 'notes/ok.md').write_text('Changed before sync.', encoding='utf-8')
        self.assertEqual(self.sources(query, project='place'), [])

    def test_body_and_heading_have_canonical_spelling_and_whole_name_boundaries(self):
        name = unicodedata.normalize('NFD', 'İETT')
        self.seed('bus', name)
        self.assertEqual(self.sources("İETT'yi kısaca açıkla"), ['notes/bus.md'])
        self.seed('mixed', 'I\u0307ŞLEM')
        self.assertEqual(self.sources("İŞLEM kısaca açıkla"), ['notes/mixed.md'])
        # Typed without Turkish letters, TXC may well be TXÇ.
        self.ingest('shadow', 'TXC' + chr(0x0327) + ' haberleri.', 'notes/other.md', title='TXC' + chr(0x0327) + ' haberleri')
        self.assertEqual(self.sources("TXC'yi kısaca açıkla"), ['notes/other.md'])

    def test_active_duplicate_with_a_longer_title_and_prefix_is_ambiguous(self):
        self.seed()
        self.ingest('another', 'MQTT farklı konu', 'notes/b.md', title='MQTT ' + 'tanım ' * 80)
        self.assertEqual(self.sources('MQTT kısaca açıkla'), [])

    def test_a_partially_normalized_second_title_is_also_ambiguous(self):
        self.seed('a', 'İŞLEM')
        query = 'İŞLEM kısaca açıkla'
        self.assertEqual(self.sources(query), ['notes/a.md'])
        self.seed('b', 'I\u0307ŞLEM')
        self.assertEqual(self.sources(query), [])

    def test_excluded_untrusted_retired_and_superseded_notes_are_not_alternatives(self):
        self.ingest('log', 'LDR saha raporu.', 'daily/2026-01-07.md', title='LDR raporu')
        self.seed('third_party', 'TQR', trust='untrusted')
        self.seed('archived', 'ZPK', status='archived')
        self.seed('closed', 'RJW', status='done', kind='task')
        self.seed('old', 'FWP')
        self.ingest('new', 'Başka karar.', 'notes/latest.md', supersedes=['old'])
        for name in ('LDR', 'TQR', 'ZPK', 'RJW', 'FWP'):
            with self.subTest(name=name):
                self.assertEqual(self.sources(name + ' kısaca açıkla'), [])

    def test_the_note_that_bears_the_name_goes_before_one_that_mentions_it(self):
        self.ingest('title', 'Protokol kararı ertelendi.', 'notes/one.md', title='MQTT')
        self.ingest('text', 'MQTT kullanılıyor.', 'notes/two.md', title='Uygulama')
        self.assertEqual(self.sources('MQTT kısaca açıkla')[:1], ['notes/one.md'])

    def test_a_name_that_looks_like_an_everyday_word(self):
        self.ingest('risk', 'VaR yüzde 95 güvenle günlük kayıptır.', 'notes/risk.md', title='VaR hesabı')
        self.ingest('home', 'Çekmecede iki ampul var.', 'notes/home.md', title='Evde ne var')
        for query in ('VaR hakkında bilgi ver', "VaR'ı kısaca açıkla", 'VaR nedir'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), ['notes/risk.md'])
        self.assertEqual(self.sources('bugün ne var ne yok'), [])

    def test_empty_limit_and_noisy_or_unrecognized_wrappers_do_not_retry(self):
        self.seed()
        query = "MQTT'yi kısaca açıkla"
        self.assertEqual(self.sources(query, limit=0), [])
        for q in ('MQTT ikinci konu', 'Q7 S8 hakkında', 'worker.pyx ile devam', 'Kısaca Q1.1',
                  'ACME olağandışı', 'CORE-017 hakkında', "API'unknown kısaca anlat", 'teşekkürler',
                  'a' * 50000 + ' API hakkında', 'aç ' * 16 + 'K8', 'K8 ile HTTP hakkında',
                  'K8 yok', 'K8 hayır', 'K8 aç http://foo.test', 'k8 hakkında x'):
            with self.subTest(query=q[:40]):
                self.assertIsNone(passage._requested_name(q))

    def test_envelope_repack_cannot_remove_the_only_evidence(self):
        from beyin_v3 import render_context
        from beyin_v3_evidence import delivered_ranges
        body = 'dolgu ' * 130 + 'MQTT son metin.'
        self.ingest('last', body, 'notes/last.md', title='MQTT örneği')
        query = "MQTT'yi kısaca açıklar mısın?"
        context = self.strict(query)
        self.assertEqual([r['id'] for r in context['records']], ['last'])
        for room in (250, 500, 800, 1000, 1100, 1400, 2500):
            with self.subTest(room=room):
                for result in (self.strict(query, budget_chars=room),
                               render_context(context, room, prefix='intro ' * 32)[1]):
                    for record in result['records']:
                        self.assertIn('MQTT', record['text'])
                        ranges = delivered_ranges(result.evidence['last'], record)
                        self.assertTrue(any('MQTT' in body[a:b] for a, b in ranges))

    def test_an_intro_that_only_matches_the_title_cannot_cover_a_real_section(self):
        for number in range(26):
            self.seed(str(number), 'Neutral')
        body = 'Bir.\n\nMQTT aboneleri olayları sırayla alır. Burada hız ve bant genişliği anlatılıyor.'
        self.ingest('manual', body, 'notes/manual.md', title='MQTT protokolü')
        answer = self.strict("MQTT'yi kısaca açıklar mısın?")
        self.assertEqual([r['id'] for r in answer['records']], ['manual'])
        self.assertIn('aboneleri', answer['records'][0]['text'])

    def test_short_incidental_mentions_do_not_consume_the_only_named_slot(self):
        for number in range(26):
            self.seed(str(number), 'Neutral')
        for number in range(6):
            self.ingest('short' + str(number), 'MQTT', f'notes/copy{number}.md', title='Aktarım')
        self.ingest('manual', 'MQTT kuyruğu taşır. Birden çok istemci burada.',
                    'notes/manual.md', title='MQTT istemcisi arşiv ve notlar')
        for limit in (1, 5, 10):
            self.assertEqual(self.sources("MQTT'yi kısaca açıklar mısın?", limit=limit), ['notes/manual.md'])

    def test_name_boundaries_reject_each_literal_independently(self):
        forms = (r'folder\{}', r'{}\cfg', '{}‐2', '{}‑2', '{}́', '{}．com',
                 'https://site/?client={}', '{}@site.example',
                 '{}...txt', 'part.{}', '@{}', '{}-next', 'https://{}/api', 'a_{}', '{}#', '{}+')
        for n, form in enumerate(forms):
            code = 'NET' + str(n)
            self.seed(str(n), form.format(code))
            with self.subTest(form=form):
                self.assertEqual(self.sources(f"{code} için bilgi verir misin?"), [])

    def test_real_sentence_boundaries_and_inflected_names_remain_visible(self):
        examples = ('{}?', '{}!', '{}…', '“{}”', "'{}'", "{}'yi", '{}’de.', '{}: rapor',
                    "{}'nin", '{}’nin', '“{}?”', '({}?)', '{}?!', '“{}’nun?!”',
                    "{}'daki", '📍{}', 'Not:{}', '{}–İzmir', '«{}»', 'Ayla+{}', '{}!Acele', 'peynir,{},süt', '{};sürüm', 'kargo/{}', '**{}**', '[[{}|not]]', '| {} |', '#{}')
        for n, surface in enumerate(examples):
            code = 'BUS' + str(n)
            self.seed(str(n), surface.format(code))
            with self.subTest(surface=surface):
                self.assertEqual(self.sources(f"{code} kısaca açıkla"), [f'notes/{n}.md'])

    def test_single_term_on_both_strict_paths(self):
        # #304. A second term needs its own match. An incidental mention in a long hub is too weak.
        self.ingest('hub', 'Weekly hub: calculus. ' + ' '.join(f'topic{i}' for i in range(400)), 'notes/hub.md')
        self.assertEqual(self.store.retrieve('calculus', strict=True)['records'], [])
        self.ingest('math', 'Calculus derivatives are explained here.', 'knowledge/calculus.md')
        self.ingest('other', 'A grocery list for this week.', 'notes/groceries.md')
        self.ingest('private', 'Calculus confidential details.', 'notes/hidden.md', visibility='private')
        self.ingest('daily', 'Calculus was mentioned today.', 'daily/2026-10-11.md')
        self.ingest('stale', 'Calculus old reference.', 'knowledge/old.md')
        (self.vault / 'knowledge/old.md').write_text('Changed after indexing.', encoding='utf-8')
        for query, ids in (('calculus', ['math']), ('calculus quantum', []), ('unknownword', []), ('', [])):
            with self.subTest(query=query):
                for result in (self.store.retrieve(query, strict=True), self.strict(query)):
                    self.assertEqual([r['id'] for r in result['records']], ids)
