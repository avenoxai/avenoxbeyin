"""Learning declarations, Stop reminders, receipt review and session opening."""
from datetime import datetime, timezone
import functools
import hashlib
import json
import os
import sys
import time
import unittest
from unittest import mock

from v3_in_process import run_here
from v3_learning_candidate_test import LearningCase, session_key
from v3_package_helpers import ROOT, patient_hook, snapshot

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_dedupe as dedupe
import beyin_v3_hook as hook
import beyin_v3_learning as learning
import beyin_v3_projections as projections
from beyin_v3_projections import latest_receipts, recent_receipts
from beyin_v3_recap import source_filter


class DeclarationTest(unittest.TestCase):
    def test_only_a_real_label_with_content_declares_a_lesson(self):
        for summary in ('~~~md\nÖğrenilen: örnek\n~~~', '    Learned: indented example',
                        '> Learned: quoted example', '<!--\nDers: gizli\n-->', 'Öğrenilen:\n- Başlık',
                        'Örnek `a\nÖğrenilen: gizli\nb`', '<details>\nÖğrenilen: gizli\n</details>',
                        '---\nders: gizli\n---\nİş bitti.', '[a](x.md "\nÖğrenilen: `gizli`") burada',
                        '~~~\nDers: gizli\n~~~\nÖğrenilen: yok (rutin)',
                        'Öğrenilen: HİÇBİRİ', 'Öğrenilen: yok (rutin)', 'Machine learning: examples',
                        'Learned: <one sentence>', 'Öğrenilen: <tek cümle>'):
            with self.subTest(summary=summary):
                self.assertNotEqual(learning.receipt_learning(summary)[0], 'declared')
        for summary in ('Öğrenilen:', 'Öğrenilen: yok (rutin kontrol)', '~~~\nÖĞRENİLEN: yok\n~~~'):
            self.assertNotEqual(learning.receipt_learning(summary)[0], 'bare_none')
        for text, kind in (
                ('Öğrenilen: <!-- açıklama -->', 'empty_label'), ('Öğrenilen: \u200b\u200d\ufeff', 'empty_label'),
                ('Öğrenilen: yok (rutin) <!-- açıklama -->', 'none'), ('Öğrenilen: **yok** (rutin)', 'none'),
                ('Öğrenilen: _yok_ <!-- açıklama -->', 'bare_none'), ('İş bitti.\nÖğrenilen: yok', 'bare_none'),
                ('İş bitti.\nÖĞRENİLEN: YOK', 'bare_none'), ('İş bitti.\nOgrenilen: hiçbiri', 'bare_none'),
                ('İş bitti.\nLearned: none', 'bare_none'),
                ('Öğrenilen: <tek cümle> veya yok (gerekçe)', 'empty_label'),
                ('Öğrenilen: <one sentence> or none (reason)', 'empty_label'), ('Öğrenilen: `ayar.ini`', 'declared'),
                ('Öğrenilen: yok (rutin) ama `ayar` değişti.', 'declared'),
                ('Öğrenilen: Önce **kilit** al.', 'declared'),
                ('## ÖĞRENİLEN: Kayıt denetlendi', 'declared'), ('- **Ders:** Sıralama değişti', 'declared'),
                ('KALICI ÖĞRENİM: yoklama tamamlanır', 'declared'), ('Learned: retry once', 'declared'),
                ('Ders: Önce ölç', 'declared')):
            with self.subTest(text=text):
                self.assertEqual(learning.receipt_learning(text)[0], kind)

    def test_a_label_after_a_finished_sentence_is_read_like_one_on_its_own_line(self):
        for summary, kind, *lessons in (
                ('Yedek alındı. Öğrenilen: Kilidi önce al.', 'declared', 'Kilidi önce al.'),
                ('Yedek alındı (iki kez). **Öğrenilen:** Önce ölç', 'declared', 'Önce ölç'),
                ('Done! Lessons learned: lock first', 'declared', 'lock first'),
                ('İş bitti. ÖĞRENİLEN: Kilidi önce al.', 'declared', 'Kilidi önce al.'),
                ('İş bitti. **ÖĞRENİLEN:** Önce ölç.', 'declared', 'Önce ölç.'),
                ('İş bitti. KALICI ÖĞRENİM: ayarı değiştir.', 'declared', 'ayarı değiştir.'),
                ('Done. LEARNED: lock first', 'declared', 'lock first'),
                ('Done! LESSONS LEARNED: lock first', 'declared', 'lock first'),
                ('İş bitti. ÖĞRENİLEN: YOK', 'bare_none'),
                ('İş bitti. Kalıcı Öğrenim: ayarı değiştir.', 'declared', 'ayarı değiştir.'),
                ('Yedek alındı. Öğrenilen: yok (rutin)', 'none'),
                ('Yedek alındı. Öğrenilen: yok', 'bare_none'),
                # A label on its own line still decides alone.
                ('Eski kart. Ders: eski\nÖğrenilen: yok (rutin)', 'none'),
                # Prose, code and a lower-case word are no declaration.
                ('Model kuruldu, machine learning: iyi', 'missing_label'),
                ('Program çıktı; ders: matematik', 'missing_label'),
                ('Kursu bitirdim; öğrenilen: temel kavramlar', 'missing_label'),
                ('Örnek: `Bitti. Öğrenilen: x`', 'missing_label'),
                ('```\nBitti. Öğrenilen: x\n```', 'missing_label'),
                # "No lesson" before another sentence of the same line stays no lesson.
                ('Yedek alındı. Öğrenilen: yok. Testler geçti.', 'bare_none'),
                ('Yedek alındı. Öğrenilen: yok (rutin). Sonraki iş: fatura.', 'none'),
                ('Done. Learned: none. Next: docs.', 'bare_none'),
                ('Yedek alındı. Öğrenilen: yok. 12 test geçti.', 'bare_none'),
                ('Yedek alındı. Öğrenilen: yok, rutin iş.', 'none'),
                ('Yedek alındı. Öğrenilen: yok - rutin iş.', 'none'),
                ('Yedek alındı. Öğrenilen: Yok sayılan dosya da kilitli. Ölç.', 'declared',
                 'Yok sayılan dosya da kilitli. Ölç.'),
                ('Priz takıldı. Öğrenilen: No. 5 kablo ısınıyor.', 'declared', 'No. 5 kablo ısınıyor.'),
                # School words in the line are no lesson.
                ('Haftalık plan hazır. Dersler: matematik, fizik. Öğrenilen: yok (rutin)', 'none'),
                ('Program hazır. Ders: Matematik, saat 10:00.', 'missing_label'),
                ('Page is ready. Lesson: Unit 3 past tense.', 'missing_label')):
            with self.subTest(summary=summary):
                self.assertEqual(learning.receipt_learning(summary), (kind, tuple(lessons)))

    def test_lesson_keeps_leading_filename_and_glob_characters(self):
        for lesson in ('_cache klasörünü atla.', 'cache klasörünü atla.',
                       '*.log desenini hariç tut.', '.log desenini hariç tut.',
                       '__init__.py dosyasını koru.'):
            for prefix in ('Öğrenilen: ', '**Öğrenilen:** ', 'Done. Learned: '):
                with self.subTest(lesson=lesson, prefix=prefix):
                    self.assertEqual(learning.receipt_learning(prefix + lesson), ('declared', (lesson,)))

    def test_label_emphasis_ends_before_the_lesson_starts(self):
        for summary, expected in (
                ('**Öğrenilen:** **Kilidi** önce al.', ('declared', ('**Kilidi** önce al.',))),
                ('__Learned:__ _cache is temporary.', ('declared', ('_cache is temporary.',))),
                ('**Öğrenilen:** **yok** (rutin)', ('none', ())),
                ('Öğrenilen: _yok_', ('bare_none', ()))):
            with self.subTest(summary=summary):
                self.assertEqual(learning.receipt_learning(summary), expected)

    def test_numbered_lessons_keep_original_spacing_after_no(self):
        for space in (' ', '  ', '\t', '\u00a0', '\u202f'):
            lesson = 'No.' + space + '5 kablo ısınıyor.'
            for prefix in ('Learned: ', 'Priz takıldı. Öğrenilen: '):
                with self.subTest(space=space, prefix=prefix):
                    self.assertEqual(learning.receipt_learning(prefix + lesson), ('declared', (lesson,)))

    def test_no_lesson_with_a_reason_on_its_own_line_is_no_lesson(self):
        for answer, kind in (
                ('yok, rutin iş.', 'none'), ('Yok - rutin iş', 'none'), ('yok; rutin iş', 'none'),
                ('**yok** — rutin iş.', 'none'), ('none, routine work', 'none'), ('yok. Rutin iş.', 'bare_none'),
                ('yok (rutin iş).', 'none'), ('yok, sadece rutin iş', 'none'),
                ('yok, ama kilidi önce almak gerekiyormuş', 'declared'), ('yok,  ama önce yedek al', 'declared'),
                ('yok, lakin önce yedek al', 'declared'), ('yok, yine de önce yedek al', 'declared'),
                ('Yok sayılan dosya da kilitli.', 'declared'), ('Yok-sayma listesi büyük harfe duyarlı', 'declared'),
                ('No. 5 kablo ısınıyor.', 'declared')):
            with self.subTest(answer=answer):
                self.assertEqual(learning.receipt_learning('Yedek alındı.\nÖğrenilen: ' + answer),
                                 (kind, (answer,) if kind == 'declared' else ()))


class ReminderTest(LearningCase):
    def event(self, session, name, **options):
        return hook.receipt_reminder({'session_id': session, 'hook_event_name': name}, self.state, 'claude', name,
                                     vault=self.vault, **options)

    def edit(self, session, **options):
        with mock.patch.object(time, 'time', return_value=time.time() - 2):
            self.event(session, 'PostToolUse', **options)

    def stop(self, session, **options):
        return self.event(session, 'Stop', **options)

    def edited(self, session, summary):
        self.edit(session)
        self.receipt(session, summary, session=session_key(session))

    def test_stop_challenges_an_explicit_no_learning_once_with_a_command_that_works(self):
        self.edited('told', 'Refactored auth module.\nÖğrenilen: yok')
        first = self.stop('told')
        self.assertEqual(first['decision'], 'block')
        self.assertIn('Öğrenilen: yok', first['reason'])
        # The command names this session, so a harness without a session variable (Codex) stages into the right window.
        key = session_key('told')
        self.assertIn(hook._local_cli('python3 beyin.py') + ' learn --session ' + key
                      + ' --candidate "Lesson" --source PATH', first['reason'])
        self.assertIsNone(self.stop('told'))
        # #757. The command as told, with the two placeholders filled in; the next receipt that cites the source closes it.
        staged = self.cli('learn', '--session', key, '--candidate', 'Sentetik ders', '--source', 'notes/a.md')
        self.assertEqual(staged['source'], 'notes/a.md')
        self.assertEqual(self.texts(session=key), ['Sentetik ders'])
        later = self.receipt('told-2', 'Notu damıttım.\nÖğrenilen: yok (rutin)', session=key)
        self.assertEqual(later.get('candidates_resolved'), 1)
        self.assertEqual(self.texts(session=key), [])

    def test_every_vault_reminder_names_the_windows_launcher_and_the_bridge_keeps_its_own(self):
        windows = functools.partial(hook._local_cli, platform='nt', which=str)
        reasons = {}
        with mock.patch.object(hook, '_local_cli', windows):
            for name, bridge in (('vault', None), ('bridge', 'BRIDGE_CLI')):
                self.edit(name, bridge_cli=bridge)
                reasons[name] = [self.stop(name, bridge_cli=bridge)['reason']]
                self.receipt(name, 'Refactored auth module.\nÖğrenilen: yok', session=session_key(name))
                reasons[name].append(self.stop(name, bridge_cli=bridge)['reason'])
            advice = learning.receipt_advice(self.engine, self.receipt('launcher', 'Öğrenilen: Tek satır'))
        self.assertIn('py -3 beyin.py learn --review', advice['hint'])
        for command, reason in zip(('receipt', 'learn'), reasons['vault']):
            self.assertIn('py -3 beyin.py ' + command, reason)
            self.assertNotIn('python3', reason)
        for reason in reasons['bridge']:
            self.assertIn('BRIDGE_CLI', reason)
            self.assertNotIn('beyin.py', reason)

        # The opening line of a session, through the hook's own entry point.
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.stage('earlier', 'Sentetik ders', 'notes/a.md')

        def on_windows():
            sys.path.insert(0, str(SCRIPTS))
            import beyin_v3_hook as started
            started._local_cli = functools.partial(started._local_cli, platform='nt', which=str)
        opened = run_here(patient_hook(self.root, SCRIPTS / 'beyin_v3_hook.py'),
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, self.env,
                          {'hook_event_name': 'SessionStart', 'session_id': 'launcher-opening'}, prepare=on_windows)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn(b'learning candidates with py -3 beyin.py learn --list --all', opened.stdout)

    def test_a_list_under_the_label_or_a_candidate_of_this_window_answers_the_reminder(self):
        self.edited('list', 'İş bitti.\nÖğrenilen:\n- WAL zaman aşımı en az 5 sn')
        self.assertIsNone(self.stop('list'))
        # Staged for this session, then declared.
        self.edit('staged')
        self.stage(session_key('staged'), 'Staged learning before receipt', 'auth.py')
        self.receipt('staged', 'Refactored auth module.\nÖğrenilen: Staged learning before receipt',
                     session=session_key('staged'))
        self.assertIsNone(self.stop('staged'))
        # Staged by the command in a shell without a session variable, then a bare "none".
        self.edit('shell')
        self.assertEqual(self.cli('learn', '--candidate', 'Connection pooling must handle timeouts')['session'], 'cli')
        self.receipt('shell', 'Fixed edge case.\nÖğrenilen: yok', session=session_key('shell'))
        self.assertIsNone(self.stop('shell'))

    def test_candidate_from_before_the_edit_window_does_not_answer_for_a_new_session(self):
        old = self.stage('cli', 'Eski bir Codex oturumunda kaydedilen aday')
        old['created_at'] = '2001-10-01T09:00:00+00:00'
        self.ledger.write_text(json.dumps(old) + '\n', encoding='utf-8')
        for name, line, expected in (('declared', 'Öğrenilen: WAL en az 5 sn', 'knowledge'),
                                     ('bare-yok', 'Öğrenilen: yok', 'learn --session'), ('no-receipt', '', 'receipt')):
            with self.subTest(name):
                self.edit(name)
                if line:
                    self.receipt(name, 'İş bitti.\n' + line, session=session_key(name))
                result = self.stop(name)
                self.assertEqual(result['decision'], 'block')
                for words in (expected, 'create or change a note'):
                    self.assertIn(words, result['reason'])

    def test_only_a_one_shot_run_is_asked_for_its_full_answer_again(self):
        # In a chat the first answer is still on the screen, and the agent repeated it word for word (#3503).
        remote = self.state / 'remote.jsonl'
        remote.write_text('{"type":"user","entrypoint":"remote-control"}\n', encoding='utf-8')
        server = self.state / 'sunucu' / 'remote-control' / 'sunucu.jsonl'
        server.parent.mkdir(parents=True)
        server.write_text('{"type":"user","entrypoint":"sdk-cli"}\n', encoding='utf-8')
        nested = self.state / 'nested.jsonl'
        nested.write_text('{"type":"user","entrypoint":"sdk-cli","promptSource":"sdk"}\n', encoding='utf-8')
        bridge = {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli', 'CLAUDE_CODE_ENVIRONMENT_KIND': 'bridge'}
        codex = {'harness': 'codex', 'originator': 'codex_exec'}
        for name, env, payload, one_shot in (
                ('terminal', {'CLAUDE_CODE_ENTRYPOINT': 'cli'}, {}, False),
                ('masaustu', {'CLAUDE_CODE_ENTRYPOINT': 'claude-desktop'}, {}, False),
                ('isaretsiz', {}, {}, False),
                ('tek-is', {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}, {}, True),
                ('telefon', {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}, {'transcript_path': str(remote)}, False),
                ('sunucu', bridge, {'transcript_path': str(server)}, False),
                ('sunucudan-tek-is', bridge, {'transcript_path': str(nested)}, True),
                ('codex-exec', {}, codex, True), ('codex', {}, {'harness': 'codex'}, False),
                ('pi-p', {}, {'harness': 'pi', 'one_shot': True}, True),
                ('pi', {}, {'harness': 'pi', 'one_shot': False}, False)):
            with self.subTest(name), mock.patch.dict(os.environ, env):
                for key in {'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SESSION_ATTENDED'} - set(env):
                    os.environ.pop(key, None)
                payload = {'session_id': name, **payload}
                harness = payload.pop('harness', 'claude')
                with mock.patch.object(time, 'time', return_value=time.time() - 2):
                    hook.receipt_reminder(dict(payload, hook_event_name='PostToolUse'), self.state, harness, 'PostToolUse',
                                          vault=self.vault)
                reason = hook.receipt_reminder(dict(payload, hook_event_name='Stop'), self.state, harness, 'Stop',
                                               vault=self.vault)['reason']
                self.assertEqual('end with your full answer' in reason, one_shot)
                self.assertEqual('do not write that answer again: end with only "Tamam."' in reason, not one_shot)

    def test_a_client_window_that_folds_the_first_answer_is_asked_for_it_again(self):
        # The Codex app and the VS Code extension keep only the last message of a turn in sight (#3938).
        self.enterContext(mock.patch.dict(os.environ))
        for key in ('CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SESSION_ATTENDED'):  # set when an agent runs the tests
            os.environ.pop(key, None)
        for harness, client, full in (
                ('codex', 'Codex Desktop', True), ('codex', 'codex_work_desktop', True), ('codex', 'codex_vscode', True),
                ('codex', 'codex_exec', True), ('codex', 'codex-tui', False), ('codex', 'codex_cli_rs', False),
                ('codex', 'baska-istemci', False), ('codex', None, False), ('claude', 'Codex Desktop', False),
                ('pi', 'Codex Desktop', False), ('antigravity', 'Codex Desktop', False)):
            for kind, words in (('makbuz', 'no receipt was written'), ('bilgi', 'Learnings were reported')):
                name = f'{harness}-{client}-{kind}'
                with self.subTest(name):
                    log = self.state / (name + '.jsonl')
                    if client:
                        log.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': name, 'originator': client}}) + '\n',
                                       encoding='utf-8')

                    def event(event, **fields):
                        payload = dict(session_id=name, hook_event_name=event, transcript_path=str(log), **fields)
                        return hook.receipt_reminder(payload, self.state, harness, event, vault=self.vault)
                    with mock.patch.object(time, 'time', return_value=time.time() - 2):
                        event('PostToolUse')
                    if kind == 'bilgi':
                        self.engine.receipt(name, 'Bitti.\nÖğrenilen: WAL', ['notes/a.md'], harness, session=session_key(name))
                    reason = event('Stop')['reason']
                    self.assertIn(words, reason)
                    self.assertEqual('end with your full answer' in reason, full)
                    self.assertEqual('end with only "Tamam."' in reason, not full)
                    self.assertIsNone(event('Stop', stop_hook_active=True))
                    self.assertIsNone(event('Stop'))

    def test_stop_walks_the_knowledge_tree_only_when_a_reminder_is_due(self):
        for name, summary in (('plain', 'Refactored auth module.'),
                              ('explained-yok', 'Refactored auth module.\nÖğrenilen: yok (rutin)')):
            with self.subTest(name):
                self.edited(name, summary)
                with mock.patch.object(hook, '_has_knowledge_update', return_value=False) as walk, \
                        mock.patch.object(hook, '_has_staged_candidates', return_value=False) as ledger:
                    self.assertIsNone(self.stop(name))
                self.assertEqual((walk.call_count, ledger.call_count), (0, 0))


class ReviewCase(LearningCase):
    def setUp(self):
        super().setUp()
        for name, text in (('real.md', '# Kavram'), ('auto.md', '---\ngenerated: true\n---\n# Otomatik')):
            self.note('knowledge/concepts/' + name, text)
        self.note('knowledge/index.md', '# Dizin')

    def submit(self, *args, **options):
        return self.receipt(*args, **options)['source']

    def review(self):
        with self.engine.store._connect() as db:
            recent = recent_receipts(db, days=7, limit=100, vault=self.vault,
                                     source_allowed=source_filter(self.vault, self.state), include_session=True)
        return learning.learning_review(self.vault, recent)


class ReviewTest(ReviewCase):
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
        self.submit('rutin', 'Yedek alındı.\nÖğrenilen: yok, rutin iş.')
        report = self.review()
        self.assertEqual(report['reviewed'], 12)
        self.assertEqual((report['missing_label'], report['empty_label']), (1, 1))
        self.assertEqual((report['declared'], report['with_concept_ref'], report['pending']), (8, 1, 4))
        self.assertEqual((report['missing_sources'], report['items'][0]['source']), ([missing], newest))
        self.assertEqual((report['items'][0]['occurrences'], report['items'][0]['session_count']), (3, 2))
        self.assertNotIn('kilidini', json.dumps(report))
        self.assertNotIn('notes/', json.dumps(report))
        self.submit('closed', lesson, 'knowledge/concepts/real.md', 'notes/a.md')
        self.assertEqual(self.review()['pending'], 3)
        # A later unlinked claim needs its own review even if an older one cited a concept.
        self.submit('new', lesson)
        report = self.review()
        self.assertEqual((report['pending'], report['items'][0]['occurrences']), (4, 1))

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

    def test_learning_review_accepts_naive_timestamps_and_custom_manual_clients(self):
        self.note('notes/a.md', '# Not\nMetin.\n')
        receipts_dir = self.vault / 'receipts'
        receipts_dir.mkdir(exist_ok=True)
        naive_now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()
        aware_now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        ev_naive = {
            'event_id': 'ev-naive-stamp', 'harness': 'claude', 'refs': ['notes/a.md'],
            'created_at': naive_now, 'summary': 'İş bitti.\n\nÖğrenilen: Naive zaman damgası okunmalı.',
        }
        ev_custom = {
            'event_id': 'ev-custom-client', 'harness': 'manual', 'client': 'cursor', 'refs': ['notes/a.md'],
            'created_at': aware_now, 'summary': 'İş bitti.\n\nÖğrenilen: Özel istemci makbuzu okunmalı.',
        }
        sources = {}
        for ev in (ev_naive, ev_custom):
            name = hashlib.sha256(ev['event_id'].encode()).hexdigest() + '.md'
            (receipts_dir / name).write_text(projections.render_receipt(ev), encoding='utf-8')
            sources[ev['event_id']] = 'receipts/' + name
        sync_res = self.engine.sync()
        self.assertEqual(sync_res['status'], 'succeeded', sync_res)
        report = self.review()
        self.assertEqual((report['reviewed'], report['declared'], report['pending']), (2, 2, 2))
        self.assertFalse(report['truncated'])
        self.assertTrue(learning.opening_review(self.vault, self.state, sources['ev-naive-stamp'], ev_naive))
        self.assertTrue(learning._current_receipt(
            self.vault, dict(ev_custom, source=sources['ev-custom-client'])))
        tampered = self.vault / sources['ev-custom-client']
        tampered.write_text(tampered.read_text(encoding='utf-8') + '\nextra\n', encoding='utf-8')
        self.assertFalse(learning._current_receipt(
            self.vault, dict(ev_custom, source=sources['ev-custom-client'])))

    def test_a_lesson_kept_in_a_rule_file_is_not_left_over(self):
        # #4217: the guide sends a rule to Kurallar.md and a preference to Core.md or Soul.md, not to knowledge/.
        for index, ref in enumerate(('Companion/Core.md', 'Companion/Soul.md', 'projects/x/Kurallar.md')):
            with self.subTest(ref=ref):
                self.note(ref, '# Kurallar\n- Kısa yaz.')
                receipt = self.engine.receipt(f'rule-{index}', f'Öğrenilen: Kısa yaz {index}', ['notes/a.md', ref], 'claude')
                self.assertIsNone(learning.receipt_advice(self.engine, receipt))
        self.assertEqual(self.review()['pending'], 0)

    def test_receipt_advice_obeys_committed_attribution_live_gates_and_ref_bounds(self):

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


class InstalledReviewTest(ReviewCase):
    installed = True

    def test_receipt_advice_agrees_with_review_on_generated_and_private_refs(self):
        self.note('knowledge/concepts/hidden.md', '---\nvisibility: private\n---\n# Özel')

        def submit(name):
            return self.cli('receipt', '--event-id', name, '--summary', 'Öğrenilen: Ortak ders',
                            '--ref', 'notes/a.md', '--ref', 'knowledge/concepts/' + name + '.md')

        self.assertEqual(submit('auto')['learning']['reason'], 'no_concept_ref')
        self.assertNotIn('learning', submit('real'))
        self.assertNotIn('learning', submit('hidden'))
        report = self.review()
        self.assertEqual((report['reviewed'], report['with_concept_ref'], report['pending']), (2, 1, 1))

    def test_a_new_session_can_act_once_without_saving_claims(self):
        def start(session, harness='claude', env=(), **payload):
            done = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py',
                            ['--vault', self.vault, '--state', self.state, '--harness', harness],
                            self.vault, {**self.env, **dict(env)},
                            dict(hook_event_name='SessionStart', session_id=session, **payload))
            self.assertEqual(done.returncode, 0, done.stderr)
            shown = json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')
            return shown.count('learn --review')

        def human(*args):
            return self.run_cli(*args, '--human').stdout.decode('utf-8')

        missing = self.cli('receipt', '--event-id', 'omitted', '--summary', 'İş tamamlandı.', '--ref', 'notes/a.md')
        self.assertEqual(missing['learning']['reason'], 'missing_label')
        submitted = self.cli('receipt', '--event-id', 'positive', '--harness', 'claude', '--session',
                             session_key('submitter'), '--summary', 'Yazım\nÖğrenilen: öğrenim işareti',
                             '--ref', 'notes/a.md')
        self.assertEqual(submitted['learning']['reason'], 'no_concept_ref')
        before = snapshot(self.vault), snapshot(self.state)
        review = self.cli('learn', '--review')
        self.assertEqual((review['pending'], review['items'][0]['source']), (1, submitted['source']))
        self.assertIn(submitted['source'], human('learn', '--review'))
        doctor = self.cli('doctor')['learning_review']
        self.assertEqual((doctor['missing_label'], doctor['pending']), (1, 1))
        self.assertNotIn('items', doctor)
        self.assertNotIn('missing_sources', doctor)
        self.assertIn('learn --review', human('doctor'))
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        for session, options in [('submitter', {}), ('held', {'no_memory': True}), ('compact', {'source': 'compact'}),
                                 ('opt-out', {'prompt': '[NoSave] kontrol'}),
                                 ('muted', {'env': {'BEYIN_V3_NO_RECEIPT_REMINDER': '1'}})]:
            self.assertEqual(start(session, **options), 0, session)
        for harness in ('claude', 'codex'):
            self.assertEqual([start('fresh', harness), start('fresh', harness)], [1, 0])
        self.assertEqual(snapshot(self.vault), before[0])
        # Combining a read with a write must neither stage a candidate nor create a ledger.
        self.assertEqual(self.run_cli('learn', '--review', '--candidate', 'wrong').returncode, 2)
        self.assertFalse(self.ledger.exists())


if __name__ == '__main__':
    unittest.main()
