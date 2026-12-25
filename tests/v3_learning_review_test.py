"""Cross-session learning feedback, using real local receipts and an isolated installation."""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hook as hook
import beyin_v3_learning as learning
from beyin_v3_sync import SyncEngine


class LearningReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'Sınama'
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.env['BEYIN_UPDATES_OFF'] = '1'
        self.enterContext(clean_environ(**self.env))
        for name, text in (('notes/a.md', '# Bir'), ('notes/b.md', '# İki'),
                           ('knowledge/concepts/real.md', '# Kavram'),
                           ('knowledge/concepts/auto.md', '---\ngenerated: true\n---\n# Otomatik'),
                           ('knowledge/index.md', '# Dizin')):
            self.note(name, text)
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((text + '\n').encode('utf-8'))
        return path

    def submit(self, ident, summary, *refs, session=None):
        return self.engine.receipt(ident, summary, list(refs) or ['notes/a.md'], 'claude',
                                   session=session or ident)['source']

    def review(self):
        from beyin_v3_projections import recent_receipts
        from beyin_v3_recap import source_filter
        with self.engine.store._connect() as db:
            recent = recent_receipts(db, days=7, limit=100, vault=self.vault,
                                     source_allowed=source_filter(self.vault, self.state), include_session=True)
        return learning.learning_review(self.vault, recent)

    def test_stop_and_review_agree_on_examples_and_negative_declarations(self):
        for summary in ('~~~md\nÖğrenilen: örnek\n~~~', '    Learned: indented example',
                        '> Learned: quoted example', '<!--\nDers: gizli\n-->', 'Öğrenilen:\n- Başlık',
                        'Örnek `a\nÖğrenilen: gizli\nb`', '<details>\nÖğrenilen: gizli\n</details>',
                        '---\nders: gizli\n---\nİş bitti.', '[a](x.md "\nÖğrenilen: `gizli`") burada', '~~~\nDers: gizli\n~~~\nÖğrenilen: yok (rutin)',
                        'Öğrenilen: HİÇBİRİ', 'Öğrenilen: yok (rutin)', 'Machine learning: examples',
                        'Learned: <one sentence>', 'Öğrenilen: <tek cümle>'):
            with self.subTest(summary=summary):
                self.assertNotEqual(learning.receipt_learning(summary)[0], 'declared')
        self.assertNotEqual(learning.receipt_learning('~~~\nÖĞRENİLEN: yok\n~~~')[0], 'bare_none')
        for summary in ('## ÖĞRENİLEN: Kayıt denetlendi', '- **Ders:** Sıralama değişti',
                        'KALICI ÖĞRENİM: yoklama tamamlanır', 'Learned: retry once'):
            with self.subTest(summary=summary):
                self.assertEqual(learning.receipt_learning(summary)[0], 'declared')

    def test_only_meaningful_label_content_can_trigger_learning(self):
        for text, kind in (
                ('<!-- açıklama -->', 'empty_label'), ('\u200b\u200d\ufeff', 'empty_label'),
                ('yok (rutin) <!-- açıklama -->', 'none'), ('**yok** (rutin)', 'none'),
                ('_yok_ <!-- açıklama -->', 'bare_none'), ('<tek cümle> veya yok (gerekçe)', 'empty_label'),
                ('<one sentence> or none (reason)', 'empty_label'), ('`ayar.ini`', 'declared'),
                ('yok (rutin) ama `ayar` değişti.', 'declared'), ('Önce **kilit** al.', 'declared')):
            with self.subTest(text=text):
                self.assertEqual(learning.receipt_learning('Öğrenilen: ' + text)[0], kind)

    def test_concept_checks_use_the_complete_header_and_only_the_generated_field(self):
        ref = 'knowledge/concepts/scope.md'
        padding = 'a' * 4200
        for index, header in enumerate(('generated: true\npad: ' + padding, 'pad: ' + padding + '\ngenerated: true',
                                        'caption: "is a generated: true phrase"')):
            self.note(ref, '---\n' + header + '\n---\n# Kavram')
            ident = 'header' + str(index)
            source = self.submit(ident, 'Öğrenilen: Tek satır', 'notes/a.md', ref)
            generated = index < 2
            self.assertEqual(self.review()['pending'], int(generated))
            self.assertEqual(bool(learning.receipt_advice(self.engine, {'id': ident, 'source': source})), generated)
            with self.engine.store._connect() as db:
                event = json.loads(db.execute('SELECT payload FROM receipts WHERE id=?', (ident,)).fetchone()[0])
            self.assertEqual(learning.opening_review(self.vault, self.state, source, event), generated)
            # Explicit review can inspect generated files live. Automatic opening
            # also requires an indexed hash, which generated Markdown never has.
            hint = {}
            shown = hook.receipt_context(self.vault, self.state, learning_review=hint)
            self.assertEqual(source in shown, not generated)
            self.assertFalse(hint)
        latest = self.submit('authored', 'Öğrenilen: Başka bir ders', 'notes/a.md')
        hint = {}
        self.assertIn(latest, hook.receipt_context(self.vault, self.state, learning_review=hint))
        self.assertEqual(hint, {'session': 'authored'})

    def test_a_label_after_a_finished_sentence_is_read_like_one_on_its_own_line(self):
        from beyin_v3_learning import receipt_learning
        cases = (
            ('Yedek alındı. Öğrenilen: Kilidi önce al.', ('declared', ('Kilidi önce al.',))),
            ('Yedek alındı (iki kez). **Öğrenilen:** Önce ölç', ('declared', ('Önce ölç',))),
            ('Done! Lessons learned: lock first', ('declared', ('lock first',))),
            ('Yedek alındı. Öğrenilen: yok (rutin)', ('none', ())),
            ('Yedek alındı. Öğrenilen: yok', ('bare_none', ())),
            # A label on its own line still decides alone.
            ('Eski kart. Ders: eski\nÖğrenilen: yok (rutin)', ('none', ())),
            # Prose, code and a lower-case word are no declaration.
            ('Model kuruldu, machine learning: iyi', ('missing_label', ())),
            ('Program çıktı; ders: matematik', ('missing_label', ())),
            ('Örnek: `Bitti. Öğrenilen: x`', ('missing_label', ())),
            ('```\nBitti. Öğrenilen: x\n```', ('missing_label', ())),
        )
        for summary, expected in cases:
            with self.subTest(summary=summary):
                self.assertEqual(receipt_learning(summary), expected)

    def test_no_lesson_before_another_sentence_of_the_same_line_stays_no_lesson(self):
        from beyin_v3_learning import receipt_learning
        for summary, expected in (
                ('Yedek alındı. Öğrenilen: yok. Testler geçti.', ('bare_none', ())),
                ('Yedek alındı. Öğrenilen: yok (rutin). Sonraki iş: fatura.', ('none', ())),
                ('Done. Learned: none. Next: docs.', ('bare_none', ())),
                ('Yedek alındı. Öğrenilen: yok. 12 test geçti.', ('bare_none', ())),
                ('Yedek alındı. Öğrenilen: yok, rutin iş.', ('none', ())),
                ('Yedek alındı. Öğrenilen: yok - rutin iş.', ('none', ())),
                ('Yedek alındı. Öğrenilen: Yok sayılan dosya da kilitli. Ölç.',
                 ('declared', ('Yok sayılan dosya da kilitli. Ölç.',))),
                ('Priz takıldı. Öğrenilen: No. 5 kablo ısınıyor.', ('declared', ('No. 5 kablo ısınıyor.',)))):
            with self.subTest(summary=summary):
                self.assertEqual(receipt_learning(summary), expected)

    def test_no_lesson_with_a_reason_on_its_own_line_is_no_lesson(self):
        """The hint asks for a line of its own; there "yok, rutin iş." became a lesson to distill."""
        from beyin_v3_learning import receipt_learning
        for answer, expected in (
                ('yok, rutin iş.', ('none', ())), ('Yok - rutin iş', ('none', ())), ('yok; rutin iş', ('none', ())),
                ('**yok** — rutin iş.', ('none', ())), ('none, routine work', ('none', ())),
                ('yok. Rutin iş.', ('bare_none', ())), ('yok (rutin iş).', ('none', ())),
                ('yok, ama kilidi önce almak gerekiyormuş', ('declared', ('yok, ama kilidi önce almak gerekiyormuş',))),
                ('yok,  ama önce yedek al', ('declared', ('yok,  ama önce yedek al',))),
                ('yok, lakin önce yedek al', ('declared', ('yok, lakin önce yedek al',))),
                ('yok, yine de önce yedek al', ('declared', ('yok, yine de önce yedek al',))),
                ('yok, sadece rutin iş', ('none', ())),
                ('Yok sayılan dosya da kilitli.', ('declared', ('Yok sayılan dosya da kilitli.',))),
                ('Yok-sayma listesi büyük harfe duyarlı', ('declared', ('Yok-sayma listesi büyük harfe duyarlı',))),
                ('No. 5 kablo ısınıyor.', ('declared', ('No. 5 kablo ısınıyor.',)))):
            with self.subTest(answer=answer):
                self.assertEqual(receipt_learning('Yedek alındı.\nÖğrenilen: ' + answer), expected)
        self.submit('rutin', 'Yedek alındı.\nÖğrenilen: yok, rutin iş.')
        self.assertEqual((self.review()['declared'], self.review()['pending']), (0, 0))

    def test_school_words_in_the_line_are_no_lesson(self):
        from beyin_v3_learning import receipt_learning
        self.assertEqual(receipt_learning('Haftalık plan hazır. Dersler: matematik, fizik. Öğrenilen: yok (rutin)'),
                         ('none', ()))
        for summary in ('Program hazır. Ders: Matematik, saat 10:00.', 'Page is ready. Lesson: Unit 3 past tense.'):
            self.assertEqual(receipt_learning(summary), ('missing_label', ()), summary)
        self.assertEqual(receipt_learning('Ders: Önce ölç')[0], 'declared')  # its own line, as before

    def test_review_groups_exact_claims_and_retains_scope_and_unrelated_lessons(self):
        lesson = 'Öğrenilen: Dosya kilidini önce al.'
        self.submit('old', lesson)
        self.submit('other', lesson, 'notes/b.md')
        self.submit('scope', lesson, 'notes/b.md', 'knowledge/concepts/real.md')
        self.submit('same', 'Rutin\n' + lesson, session='old')
        self.submit('diff', 'Learned: Dosya kilidini sonra al.')
        newest = self.submit('again', lesson)
        self.submit('index', 'Ders: Dizin yeterli değil.', 'knowledge/index.md')
        self.submit('generated', 'Ders: Görünüm yeterli değil.', 'knowledge/concepts/auto.md')
        self.submit('empty', 'Öğrenilen:\n- Başlık')
        missing = self.submit('missing', 'İş bitti.')
        self.submit('none', 'Learned: none (routine)')
        report = self.review()
        self.assertEqual(report['reviewed'], 11)
        self.assertEqual((report['missing_label'], report['empty_label']), (1, 1))
        self.assertEqual((report['declared'], report['with_concept_ref'], report['pending']), (8, 1, 4))
        self.assertEqual(report['missing_sources'], [missing])
        self.assertEqual(report['items'][0]['source'], newest)
        self.assertEqual(report['items'][0]['occurrences'], 3)
        self.assertEqual(report['items'][0]['session_count'], 2)
        self.assertNotIn('kilidini', json.dumps(report))
        self.assertNotIn('notes/', json.dumps(report))
        self.submit('closed', lesson, 'knowledge/concepts/real.md', 'notes/a.md')
        self.assertEqual(self.review()['pending'], 3)
        # A later unlinked claim needs its own review even if an older one cited a concept.
        self.submit('new', lesson)
        report = self.review()
        self.assertEqual(report['pending'], 4)
        self.assertEqual(report['items'][0]['occurrences'], 1)

    def test_live_gates_and_source_comparison_remove_stale_or_hidden_pointers(self):
        text = 'Öğrenilen: CANARY'
        a = self.submit('old', text)
        b = self.submit('new', text, 'notes/b.md')
        self.assertEqual(self.review()['pending'], 2)
        self.note('notes/a.md', '---\nvisibility: private\n---\n# İlk')
        self.assertEqual(self.review()['pending'], 1)
        self.assertNotIn(a, json.dumps(self.review()))
        self.note('notes/b.md', '---\ntrust: untrusted\n---\n# İkinci')
        self.assertEqual(self.review()['reviewed'], 0)
        self.note('notes/b.md', '# İkinci')
        self.assertEqual(self.review()['pending'], 1)
        path = self.vault / b
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        self.assertEqual(self.review()['pending'], 1)
        canonical = path.read_bytes()
        path.write_bytes(canonical.replace(b'"kind":', b'"extra": 1, "kind":'))
        self.assertEqual(self.review()['reviewed'], 0)
        path.write_bytes(canonical + b'changed\n')
        self.assertNotIn(b, json.dumps(self.review()))
        self.assertEqual(self.review()['reviewed'], 0)

    def test_opening_uses_only_the_latest_visible_receipt_and_bounded_refs(self):
        from beyin_v3_projections import latest_receipts
        def opening():
            hint = {}
            with mock.patch('beyin_v3_projections.latest_receipts', wraps=latest_receipts) as latest, \
                    mock.patch('beyin_v3_projections.recent_receipts', side_effect=AssertionError('no recap at startup')):
                hook.receipt_context(self.vault, self.state, learning_review=hint)
                latest.assert_called_once()
            return bool(hint)
        self.submit('small', 'Öğrenilen: Oturum önerisi')
        self.assertTrue(opening())
        with mock.patch.object(learning, '_current_receipt', side_effect=AssertionError('withheld')):
            self.assertFalse(learning.opening_review(self.vault, self.state, 'ignored', {
                'summary_withheld': True, 'summary': 'Öğrenilen: CANARY', 'refs': ['notes/a.md']}))
        self.submit('large', 'Öğrenilen: ' + 'örnek ' * 2800)
        self.assertFalse(opening())
        refs = ['notes/c%d.md' % index for index in range(9)]
        for ref in refs:
            self.note(ref, '# Örnek')
        self.submit('many', 'Öğrenilen: Çok kaynak', *refs)
        self.assertFalse(opening())
        self.submit('negative', 'Öğrenilen: yok (mekanik)')
        self.assertFalse(opening())
        self.submit('done', 'Öğrenilen: Düzelttik', 'knowledge/concepts/real.md')
        self.assertFalse(opening())

    def test_coverage_and_learning_notice_survive_each_other_and_store_no_claims(self):
        import beyin_v3_dedupe as dedupe
        args = self.state, 'claude', 'session-one'
        dedupe.record_delivered(*args, [], learning=True)
        dedupe.record_delivered(*args, [], notice='coverage')
        self.assertTrue(dedupe.learning_delivered(*args))
        self.assertTrue(dedupe.notice_delivered(*args, 'coverage'))
        self.assertFalse(dedupe.learning_delivered(self.state, 'codex', 'session-one'))
        saved = json.loads(dedupe._session_file(*args).read_text(encoding='utf-8'))
        self.assertIs(saved['learning'], True)
        self.assertNotIn('session-one', json.dumps(saved))
        dedupe.reset_session(*args)
        self.assertFalse(dedupe.learning_delivered(*args))

    def test_weekly_review_drops_withheld_events_without_source_access(self):
        recent = {'items': [{'summary_withheld': True, 'summary': 'Öğrenilen: CANARY'},
                            {'refs_withheld': {'missing': 1}, 'summary': 'Öğrenilen: CANARY'},
                            {'refs': [], 'summary': 'Öğrenilen: CANARY'},
                            {'client': 'manual', 'refs': ['notes/a.md'], 'summary': 'Öğrenilen: CANARY'}],
                  'truncated': False}
        with mock.patch.object(learning, '_current_receipt', side_effect=AssertionError('withheld')):
            result = learning.learning_review(self.vault, recent)
        self.assertEqual(result['reviewed'], 0)
        self.assertNotIn('CANARY', json.dumps(result))

    def test_installed_receipt_advice_agrees_with_review_on_generated_and_private_refs(self):
        self.note('knowledge/concepts/hidden.md', '---\nvisibility: private\n---\n# Özel')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def submit(name):
            args = ['receipt', '--event-id', name, '--summary', 'Öğrenilen: Ortak ders',
                    '--ref', 'notes/a.md', '--ref', 'knowledge/concepts/' + name + '.md', '--json']
            result = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(submit('auto')['learning']['reason'], 'no_concept_ref')
        self.assertNotIn('learning', submit('real'))
        self.assertNotIn('learning', submit('hidden'))
        report = self.review()
        self.assertEqual((report['reviewed'], report['with_concept_ref'], report['pending']), (2, 1, 1))

    def test_receipt_advice_names_the_windows_launcher(self):
        import functools
        receipt = self.engine.receipt('launcher', 'Öğrenilen: Tek satır', ['notes/a.md'], 'claude')
        with mock.patch.object(hook, '_local_cli', functools.partial(hook._local_cli, platform='nt', which=str)):
            self.assertIn('py -3 beyin.py learn --review', learning.receipt_advice(self.engine, receipt)['hint'])

    def test_receipt_advice_obeys_committed_attribution_live_gates_and_ref_bounds(self):
        import beyin_v3_projections as projections
        receipt = self.engine.receipt('accepted', 'Öğrenilen: Tek satır', ['notes/a.md'], 'claude')
        self.assertEqual(learning.receipt_advice(self.engine, receipt)['reason'], 'no_concept_ref')
        with mock.patch.object(projections, 'protected_receipt_refs', create=True, return_value={'accepted'}):
            self.assertIsNone(learning.receipt_advice(self.engine, receipt))
        with mock.patch.object(projections, '_hidden_ref_sources', return_value={'notes/a.md'}):
            self.assertIsNone(learning.receipt_advice(self.engine, receipt))
        manual = self.engine.receipt('manual', 'Yapıldı.', ['notes/a.md'], 'manual')
        self.assertIsNone(learning.receipt_advice(self.engine, manual))
        refs = ['notes/f%d.md' % i for i in range(9)]
        for ref in refs:
            self.note(ref, '# Örnek')
        many = self.engine.receipt('many', 'Öğrenilen: Tek satır', refs, 'claude')
        self.assertIsNone(learning.receipt_advice(self.engine, many))
        self.note('notes/a.md', '---\nvisibility: private\n---\n# Örnek')
        self.assertIsNone(learning.receipt_advice(self.engine, receipt))

    def test_installed_new_session_can_act_once_without_saving_claims(self):
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def cli(*args):
            result = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.decode('utf-8')

        def start(session, harness='claude', **payload):
            result = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py',
                                ['--vault', self.vault, '--state', self.state, '--harness', harness],
                                self.vault, self.env, dict(hook_event_name='SessionStart', session_id=session, **payload))
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

        missing = json.loads(cli('receipt', '--event-id', 'omitted', '--summary', 'İş tamamlandı.',
                                 '--ref', 'notes/a.md', '--json'))
        self.assertEqual(missing['learning']['reason'], 'missing_label')
        own = hashlib.sha256(b'submitter').hexdigest()[:24]
        submitted = json.loads(cli('receipt', '--event-id', 'positive', '--harness', 'claude', '--session', own,
                                   '--summary', 'Yazım\nÖğrenilen: öğrenim işareti', '--ref', 'notes/a.md', '--json'))
        self.assertEqual(submitted['learning']['reason'], 'no_concept_ref')
        before = snapshot(self.vault), snapshot(self.state)
        review = json.loads(cli('learn', '--review', '--json'))
        self.assertEqual(review['pending'], 1)
        self.assertEqual(review['items'][0]['source'], submitted['source'])
        self.assertIn(submitted['source'], cli('learn', '--review', '--human'))
        doctor = json.loads(cli('doctor', '--json'))['learning_review']
        self.assertEqual((doctor['missing_label'], doctor['pending']), (1, 1))
        self.assertNotIn('items', doctor)
        self.assertNotIn('missing_sources', doctor)
        self.assertIn('learn --review', cli('doctor', '--human'))
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        self.assertNotIn('learn --review', start('submitter'))
        self.assertNotIn('learn --review', start('held', no_memory=True))
        self.assertNotIn('learn --review', start('opt-out', prompt='[NoSave] kontrol'))
        self.assertNotIn('learn --review', start('compact', source='compact'))
        with mock.patch.dict(self.env, BEYIN_V3_NO_RECEIPT_REMINDER='1'):
            self.assertNotIn('learn --review', start('muted'))
        for harness in ('claude', 'codex'):
            first = start('fresh', harness)
            self.assertEqual(first.count('learn --review'), 1, first)
            self.assertNotIn('learn --review', start('fresh', harness))
        self.assertFalse((self.state / 'learning-state.jsonl').exists())
        self.assertEqual(snapshot(self.vault), before[0])
        # Combining a read with a write must neither stage a candidate nor create a ledger.
        invalid = run_python(self.vault / 'beyin.py', ['learn', '--review', '--candidate', 'wrong'], self.vault, self.env)
        self.assertEqual(invalid.returncode, 2)
        self.assertFalse((self.state / 'learning-state.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
