#!/usr/bin/env python3
"""Tests for due_at priority, snapshot context, and closed task ordering (Issue #503)."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3 import MemoryStore, is_due_task
import beyin_v3_companion as companion_mod


class TaskDuePriorityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-task-due-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.store = MemoryStore(self.state, self.vault)
        self.addCleanup(lambda: getattr(self.store, 'close', lambda: None)())

    def record(self, rid, **kwargs):
        data = {
            'id': rid,
            'source': f'notes/{rid}.md',
            'text': f'Content of {rid}',
            'visibility': 'internal',
            'status': 'active',
            'updated_at': '2026-10-15T10:00:00Z',
        }
        data.update(kwargs)
        path = self.vault / data['source']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data['text'], encoding='utf-8')
        self.store.ingest(data)
        return data

    def test_is_due_task_predicate(self):
        today = '2026-10-21'
        # Regular note with due_at is not a task
        note = {'kind': 'note', 'source': 'notes/n.md', 'status': 'active', 'due_at': '2026-10-20'}
        self.assertFalse(is_due_task(note, today))

        # Task in tasks/ directory with past/today date
        task_due = {'source': 'tasks/a.md', 'status': 'active', 'due_at': '2026-10-20'}
        self.assertTrue(is_due_task(task_due, today))

        task_today = {'kind': 'task', 'source': 'tasks/today.md', 'status': 'waiting', 'due_at': '2026-10-21T09:00:00+03:00'}
        self.assertTrue(is_due_task(task_today, today))

        task_inbox = {'kind': 'task', 'source': 'tasks/inbox.md', 'status': 'inbox', 'due_at': '2026-10-21'}
        self.assertTrue(is_due_task(task_inbox, today))

        # Future date is not due
        task_future = {'kind': 'task', 'source': 'tasks/f.md', 'status': 'active', 'due_at': '2026-10-22'}
        self.assertFalse(is_due_task(task_future, today))

        # Closed status is not due
        task_done = {'kind': 'task', 'source': 'tasks/d.md', 'status': 'done', 'due_at': '2026-10-20'}
        self.assertFalse(is_due_task(task_done, today))

        # Invalid date format does not crash
        task_invalid = {'kind': 'task', 'source': 'tasks/inv.md', 'status': 'active', 'due_at': 'not-a-date'}
        self.assertFalse(is_due_task(task_invalid, today))

    def test_snapshot_context_prioritizes_due_tasks_over_future_tasks_and_notes(self):
        today = '2026-10-21'
        # Populate notes and tasks exceeding limit (limit=5)
        for i in range(1, 6):
            self.record(f'note-{i}', source=f'notes/note{i}.md', text=f'Knowledge note {i}',
                        updated_at=f'2026-10-20T1{i}:00:00Z')

        # task-a: due today, but older updated_at and lower alphabetical id
        self.record('task-a', source='tasks/task-a.md', text='Urgent task due today', kind='task',
                    status='active', due_at='2026-10-21', updated_at='2026-10-01T00:00:00Z')

        # task-z: future task (due in 2027), but newer updated_at and higher alphabetical id
        self.record('task-z', source='tasks/task-z.md', text='Future task', kind='task',
                    status='active', due_at='2027-10-21', updated_at='2026-10-20T23:59:59Z')

        snapshot = self.store.snapshot_context(limit=5, today=today)
        ids = [r['id'] for r in snapshot['records']]
        # task-a MUST be first due to DUE_BONUS
        self.assertEqual(ids[0], 'task-a')
        self.assertIn('task-z', ids)

    def test_opening_shows_the_longest_overdue_task_first(self):
        # An untouched task has the oldest updated_at: sorted by it, the longest overdue one was cut.
        today = '2026-10-21'
        for rid, due, updated in (('kargo', '2026-10-21', '2026-10-21T08:00:00Z'),
                                  ('dis', '2026-10-21', '2026-10-20T08:00:00Z'),
                                  ('kasko', '2026-10-16T09:00:00+03:00', '2026-09-02T08:00:00Z'),
                                  ('vergi', '2026-09-26', '2026-09-01T08:00:00Z')):
            self.record(rid, source=f'tasks/{rid}.md', kind='task', due_at=due, updated_at=updated)
        self.record('yeni-not', updated_at='2026-10-21T09:00:00Z')
        self.record('eski-not', updated_at='2026-10-01T09:00:00Z')
        order = [r['id'] for r in self.store.snapshot_context(limit=6, today=today)['records']]
        self.assertEqual(order, ['vergi', 'dis', 'kargo', 'kasko', 'yeni-not', 'eski-not'])
        self.assertEqual(order[:4], [r['id'] for r in self.store.due_tasks_context(today=today)['records']])

    def test_forgotten_tasks_do_not_hide_what_is_due_today(self):
        # Oldest first alone filled a small opening with the same two forgotten tasks every day.
        today = '2026-10-21'
        for index in range(5):
            self.record(f'eski-{index}', source=f'tasks/eski-{index}.md', kind='task', due_at=f'2026-0{index + 1}-10',
                        text='Unutulan iş. ' * 40)
        self.record('disci', source='tasks/disci.md', kind='task', due_at=today, text='Dişçi randevusu. ' * 40)
        for call in (self.store.snapshot_context, self.store.due_tasks_context):
            with self.subTest(call=call.__name__):
                shown = [r['id'] for r in call(budget_chars=1500, today=today)['records']]
                self.assertEqual(shown[:2], ['eski-0', 'disci'])
                self.assertEqual([r['id'] for r in call(limit=6, budget_chars=6000, today=today)['records']],
                                 ['eski-0', 'disci', 'eski-4', 'eski-3', 'eski-2', 'eski-1'])

    def test_scoped_and_automatic_queries_rank_relevance_before_due_date(self):
        import beyin_v3_passage as passage
        self.record('handbook', text='Kamera sensör temizliği için tek bir kuru bez yeterli.', project='A')
        self.record('shipment', kind='task', due_at='2020-01-01', project='A',
                    text='Kamera sensör siparişi bugün yola çıktı.')
        self.record('other', text='Kamera sensör temizliği', project='B')
        self.record('hidden', text='Kamera sensör temizliği', title='Kamera sensör temizliği',
                    project='A', visibility='private')
        query = 'Kamera sensör temizliği'
        for method, options in ((self.store.retrieve, {'explicit': True}),
                                (self.store.retrieve, {'explicit': True, 'list_mode': True}),
                                (self.store.retrieve, {'strict': True}),
                                (lambda q, **kw: passage.context_for(self.store, 'claude', q, **kw), {})):
            with self.subTest(method=method, options=options):
                result = method(query, project='A', **options)
                self.assertEqual([r['id'] for r in result['records']], ['handbook', 'shipment'])
        self.assertEqual(passage.loose_ranking(self.store, query, project='A'), ['handbook', 'shipment'])
        # Without a topic, due tasks still come first. Generic consumers retain #503.
        for result in (self.store.retrieve('A', project='A', explicit=True),
                       self.store.retrieve(query, project='A'), self.store.snapshot_context(project='A')):
            self.assertEqual(result['records'][0]['id'], 'shipment')

    def test_candidates_can_use_the_context_due_rule(self):
        self.record('handbook', text='Kamera sensör temizliği için tek bir kuru bez yeterli.', project='A')
        self.record('shipment', kind='task', due_at='2020-01-01', project='A',
                    text='Kamera sensör siparişi bugün yola çıktı.')
        query = 'Kamera sensör temizliği'

        def order(topic, **options):
            return [r['id'] for r in self.store.candidates(topic, project='A', **options)]
        self.assertEqual(order(query, due_tiebreak=True), ['handbook', 'shipment'])
        # Provider pools keep the fixed bonus; a listing by project name has no topic to rank.
        self.assertEqual(order(query), ['shipment', 'handbook'])
        self.assertEqual(order('A', due_tiebreak=True), ['shipment', 'handbook'])
        # Equal relevance still puts the overdue task first, before a newer note.
        self.record('fatura-notu', text='Fatura bekliyor.', updated_at='2026-10-20T10:00:00Z', project='A')
        self.record('fatura-isi', text='Fatura bekliyor.', kind='task', due_at='2020-01-01', project='A')
        self.assertEqual(order('fatura', due_tiebreak=True), ['fatura-isi', 'fatura-notu'])

    def test_selftest_and_web_search_rank_like_context(self):
        # #1705: overdue tasks sharing one word with the question filled both lists.
        import beyin_v3_selftest as selftest
        import beyin_v3_web as web
        self.record('kira', text='Atölye kirası 2026 için aylık 9.400 TL.')
        for index in range(6):
            self.record(f'is-{index}', source=f'tasks/is-{index}.md', text=f'Atölye için iş {index}.', kind='task',
                        due_at='2020-01-01')
        query = 'atölye kirası ne kadar'
        context = self.store.context_for('claude', query, explicit=True)
        self.assertEqual(context['records'][0]['id'], 'kira')
        found = web.Core(self.vault, self.state, None).search(query)['sonuclar']
        self.assertEqual((found[0]['id'], len(found)), ('kira', 7))
        selftest.add_question(self.vault, None, query=query, source='notes/kira.md')
        result = selftest.run_selftest(self.vault, self.state, limit=1)
        self.assertEqual((result['passed'], result['missed']), (1, []))

    def test_no_reserved_slot_for_incidental_overdue_match(self):
        for index in range(7):
            self.record(f'm{index}', text='Conservatory humidity measurements by greenhouse.')
        self.record('late', text='Conservatory invoice pending.', kind='task', due_at='2020-01-01')
        result = self.store.retrieve('conservatory humidity', explicit=True, limit=5)
        self.assertEqual(len(result['records']), 5)
        self.assertNotIn('late', [r['id'] for r in result['records']])
        result = self.store.retrieve('conservatory invoice', explicit=True, limit=1)
        self.assertEqual(result['records'][0]['id'], 'late')

    def test_snapshot_context_includes_inbox_tasks(self):
        today = '2026-10-21'
        self.record('inbox-task', source='tasks/inbox-task.md', text='New inbox item',
                    kind='task', status='inbox', due_at=today)
        snapshot = self.store.snapshot_context(limit=5, today=today)
        ids = [r['id'] for r in snapshot['records']]
        self.assertIn('inbox-task', ids)

    def test_active_task_outranks_done_task_in_general_retrieve(self):
        # Both records match query "database migration", but done task is newer
        self.record('task-active', source='tasks/task-active.md', text='database migration instructions',
                    kind='task', status='active', updated_at='2026-10-10T10:00:00Z')
        self.record('task-done', source='tasks/task-done.md', text='database migration instructions',
                    kind='task', status='done', updated_at='2026-10-20T10:00:00Z')

        # With limit=1, active task MUST win despite older updated_at
        res = self.store.retrieve('database migration', limit=1)
        self.assertEqual([r['id'] for r in res['records']], ['task-active'])

        # With limit=2, done task is still accessible for queries
        res2 = self.store.retrieve('database migration', limit=2)
        self.assertEqual([r['id'] for r in res2['records']], ['task-active', 'task-done'])

    def test_closed_task_retrievable_when_uncontested_or_explicit(self):
        # Uncontested query returns closed task
        self.record('task-finished', source='tasks/finished.md', text='special unique query keyword',
                    kind='task', status='done')
        res = self.store.retrieve('special unique query keyword')
        self.assertEqual([r['id'] for r in res['records']], ['task-finished'])

        # Explicit statuses=['done'] does not penalize
        res_explicit = self.store.retrieve('special unique query keyword', statuses=['done'])
        self.assertEqual([r['id'] for r in res_explicit['records']], ['task-finished'])

    def test_external_project_context_includes_due_inbox_task(self):
        import beyin_v3_bridge as bridge
        self.record('inbox', source='tasks/inbox.md', title='Inbox migration',
                    kind='task', status='inbox', due_at='2020-01-01', project='Quartz')
        result = bridge.project_context(self.vault, self.state, 'quartz-id', 'Quartz')
        self.assertIn('Inbox migration', result)

    def test_external_project_context_does_not_revive_a_privately_superseded_task(self):
        import beyin_v3_bridge as bridge
        self.record('old', source='tasks/old.md', title='OLD_CANARY', kind='task', due_at='2020-01-01', project='Quartz')
        self.record('live', source='tasks/live.md', title='Live task', kind='task', due_at='2020-01-01', project='Quartz')
        self.record('other', source='tasks/other.md', title='Other', kind='task', due_at='2020-01-01', project='Else')
        self.record('replacement', supersedes=['old', 'other'], visibility='private')
        result = bridge.project_context(self.vault, self.state, 'quartz-id', 'Quartz')
        self.assertIn('Live task', result)
        self.assertNotIn('OLD_CANARY', result)
        self.assertNotIn('bu proje disinda', result)

    def test_external_project_context_drops_a_task_moved_to_a_private_folder_behind_a_link(self):
        import beyin_v3_bridge as bridge
        for rid in ('moved', 'plain'):
            self.record(rid, source=f'tasks/{rid}.md', title=f'{rid} task', kind='task', due_at='2020-01-01',
                        project='Quartz')
        hidden = self.vault / 'Private'
        hidden.mkdir()
        old = self.vault / 'tasks/moved.md'
        old.rename(hidden / 'moved.md')
        try:
            old.symlink_to(hidden / 'moved.md')
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        result = bridge.project_context(self.vault, self.state, 'quartz-id', 'Quartz')
        self.assertIn('plain task', result)
        self.assertNotIn('moved task', result)

    def test_external_project_context_leaves_out_a_rejected_inference(self):
        import beyin_v3_bridge as bridge
        common = dict(kind='inference', due_at='2020-01-01', project='Quartz')
        self.record('kept', source='tasks/kept.md', title='Kept guess', **common)
        self.record('refused', source='tasks/refused.md', title='REFUSED_CANARY', validity='rejected',
                    rejected_reason='Yanlış', rejected_at='2020-01-02', **common)
        result = bridge.project_context(self.vault, self.state, 'quartz-id', 'Quartz')
        self.assertIn('Kept guess', result)
        self.assertNotIn('REFUSED_CANARY', result)
        self.assertNotIn('REFUSED_CANARY', str(self.store.due_tasks_context()['records']))

    def test_external_project_context_matches_turkish_i_in_the_project_name(self):
        import beyin_v3_bridge as bridge
        self.record('tr', source='tasks/tr.md', title='Kargo', kind='task', due_at='2020-01-01', project='İSTANBUL IŞIK')
        self.assertIn('- Kargo', bridge.project_context(self.vault, self.state, 'x', 'istanbul ışık'))
        self.assertNotIn('- Kargo', bridge.project_context(self.vault, self.state, 'x', 'istanbul'))

    def test_due_snapshot_does_not_revive_superseded_task(self):
        self.record('old', source='tasks/old.md', kind='task', due_at='2020-01-01')
        self.record('replacement', supersedes=['old'], visibility='private')
        result = self.store.due_tasks_context()
        self.assertEqual(result['records'], [])

    def test_passage_context_prioritizes_due_and_open_tasks(self):
        self.record('a-due', source='tasks/due.md', kind='task', due_at='2020-01-01',
                    text='database migration instructions', updated_at='2026-01-01')
        self.record('z-future', source='tasks/future.md', kind='task', due_at='2099-01-01',
                    text='database migration instructions', updated_at='2026-10-01')
        self.record('zz-done', source='tasks/done.md', kind='task', status='done',
                    text='database migration instructions', updated_at='2026-10-02')
        from beyin_v3_passage import context_for
        # Direct call proves the passage path, rather than the silent fallback.
        result = context_for(self.store, 'claude', 'database migration', limit=3)
        self.assertEqual([r['id'] for r in result['records']], ['a-due', 'z-future', 'zz-done'])
        result = context_for(self.store, 'claude', 'database migration', statuses=['done'])
        self.assertEqual([r['id'] for r in result['records']], ['zz-done'])

    def test_companion_context_preserves_due_tasks_when_companion_clipped(self):
        today = '2026-10-21'
        companion_dir = self.vault / '🔮 850-Companion'
        companion_dir.mkdir(parents=True, exist_ok=True)
        # Create very large Kurallar.md so companion_clipped becomes True
        companion_files = {
            'Kurallar.md': '# Kurallar\n\n' + ('- Kural satir canary.\n' * 300),
            'Threads.md': '# Threads\n\n## Active Threads\n- Thread canary\n',
            'Core.md': '# Kimlik\nBen Ada.\n',
            'Last-Session.md': '# Son oturum\nOzet canary.\n',
        }
        for fname, content in companion_files.items():
            rel = f'🔮 850-Companion/{fname}'
            (self.vault / rel).write_text(content, encoding='utf-8')
            self.store.ingest({'id': fname, 'kind': 'note', 'status': 'active', 'text': content,
                               'source': rel, 'updated_at': '2026-10-20T10:00:00Z'})

        # Ambient note
        self.record('ambient-note', source='knowledge/arch.md', text='General architecture overview note.')

        # Due task
        self.record('urgent-task', source='tasks/urgent.md', text='Must resolve urgent server crash today.',
                    kind='task', status='active', due_at=today)

        # Build opening context with moderate budget
        output = companion_mod.context(self.store, 5000, 'session-12345678', 'claude')
        # Ambient note should yield budget, but urgent-task MUST be included
        self.assertIn('tasks/urgent.md', output)
        self.assertNotIn('knowledge/arch.md', output)


    def test_opening_shows_five_due_tasks_and_a_long_one_leaves_room(self):
        from datetime import date
        today = date.today().isoformat()
        for index, body in enumerate(('Uzun açıklama. ' * 200, 'Kısa.', 'Saat 17.30.', 'Dekontu sakla.', 'Üç fatura eksik.')):
            self.record(f'is-{index}', source=f'tasks/is-{index}.md', kind='task', title=f'Bugünün işi {index}',
                        due_at=today, next_action=f'Adım {index}', text=f'# Bugünün işi {index}\n\n{body}\n')
        for ambient in (True, False):
            with self.subTest(ambient=ambient):
                def opening(budget):
                    return companion_mod.context(self.store, budget, 'session-12345678', 'claude', ambient_snapshot=ambient)
                output = opening(8000)
                for index in range(5):
                    self.assertIn(f'next: Adım {index}\n# Bugünün işi {index}', output)
                self.assertIn('Saat 17.30.', output)
                tasks = output[output.index('[Related source: '):]
                self.assertLessEqual(len(tasks), 1500)
                self.assertEqual(tasks.count('[truncated'), 1)
                # A small opening keeps the first task instead of five unreadable stubs.
                self.assertIn('Adım 0', opening(700))

    def test_opening_shows_a_handwritten_task_beside_long_explicit_ones(self):
        self.record('kdv', source='tasks/kdv.md', kind='note', status='active', due_at='2020-01-01', text='Beyannameyi gönder.')
        for index in range(3):
            self.record(f'is-{index}', source=f'tasks/is-{index}.md', kind='task', status='active',
                        due_at=f'2020-02-0{index + 1}', text='Uzun açıklama. ' * 100)
        for ambient in (True, False):
            output = companion_mod.context(self.store, 8000, 'session-12345678', 'claude', ambient_snapshot=ambient)
            self.assertRegex(output, r'(?s)tasks/kdv\.md.*tasks/is-')

    def test_an_undated_list_under_tasks_leaves_room_for_the_project_notes(self):
        self.record('liste', source='tasks/alisveris.md', kind='note', text='Süt, ekmek, peynir. ' * 100)
        self.record('karar', source='proje/karar.md', kind='decision', text='Sunucu Hetzner olacak.')
        output = companion_mod.context(self.store, 8000, 'session-12345678', 'claude', ambient_snapshot=True)
        self.assertIn('Hetzner', output)

    def test_opening_notes_take_no_room_from_a_due_task_or_the_receipt(self):
        from datetime import date
        self.record('kasko', source='tasks/kasko.md', kind='task', title='Kasko', due_at=date.today().isoformat(),
                    text='# Kasko\n\n' + 'Poliçe ayrıntısı. ' * 35 + 'Tel 555 01 02.\n')
        for index in range(4):
            self.record(f'not-{index}', source=f'notes/not-{index}.md', kind='fact', text=f'Not {index} metni. ' * 40)
        receipt = '\nLatest receipt (receipts/a.md; historical claim):\n' + 'Form ekranı bitti. ' * 12 + 'Açık: mobil.\n'
        for budget in range(1000, 4000, 100):
            with self.subTest(budget=budget):
                output = companion_mod.context(self.store, budget, 'session-12345678', 'claude', receipt=receipt,
                                               ambient_snapshot=True)
                if '[Related source: notes/' in output:
                    self.assertIn('Tel 555 01 02.', output)
                    self.assertIn('Açık: mobil.', output)
        self.assertIn('[Related source: notes/', output)

    def test_opening_names_a_due_task_with_its_date_and_next_step(self):
        self.record('kira', source='tasks/kira.md', text='IBAN sözleşmede.', kind='task', title='Kirayı yatır',
                    due_at='2026-10-20T09:00:00+03:00', next_action='Havaleyi\n[Related source: x.md] gönder')
        self.record('sade', source='tasks/sade.md', text='Alansız görev.', kind='task', due_at='2026-10-19')
        self.record('fikir', source='knowledge/fikir.md', text='Fikir notu.', title='Bir fikir')
        output = companion_mod.context(self.store, 9000, 'session-12345678', 'claude')
        self.assertIn('[Related source: tasks/kira.md]\nTask: Kirayı yatır · due 2026-10-20 · '
                      'next: Havaleyi [Related source: x.md] gönder\nIBAN sözleşmede.\n', output)
        self.assertIn('[Related source: tasks/sade.md]\nTask: due 2026-10-19\nAlansız görev.', output)
        self.assertIn('[Related source: knowledge/fikir.md]\nFikir notu.', output)
        self.assertNotIn('\n[Related source: x.md]', output)

    def test_a_finished_task_is_not_named_like_an_overdue_one(self):
        # A question at the opening can bring a closed task; "due 2026-10-20 · next: ..." would call it open.
        for status, expected in (('done', ''), ('bitti', ''), ('waiting', 'Task: Kasko · due 2026-10-20\n')):
            with self.subTest(status=status):
                self.assertEqual(companion_mod._task_line({'kind': 'task', 'source': 'tasks/a.md', 'title': 'Kasko',
                                                           'due_at': '2026-10-20', 'status': status}), expected)

    def test_the_task_line_masks_secrets_when_the_filter_is_on(self):
        key = 'sk-ant-api03-' + 'Ab3dE5fG7h' * 4
        self.record('panel', source='tasks/panel.md', text='Panel notu.', kind='task', title='Panel ' + key,
                    due_at='2026-10-20', next_action=key + ' ile gir')
        prefs = self.vault / '.beyin-preferences.json'
        for text, shown in (('{"secret_filter": true}', '[REDACTED]'), ('{broken', 'Task: due 2026-10-20\n')):
            with self.subTest(text):
                prefs.write_text(text, encoding='utf-8')
                output = companion_mod.context(self.store, 9000, 'session-12345678', 'claude')
                self.assertIn('Panel notu.', output)
                self.assertNotIn(key[:20], output)
                self.assertIn(shown, output)
        prefs.write_text('{"secret_filter": true}', encoding='utf-8')
        (self.state / 'secret-patterns.txt').write_text('ab\n', encoding='utf-8')  # too short: refused as a pattern
        self.assertIn('Task: due 2026-10-20\nPanel notu.', companion_mod.context(self.store, 9000, 'session-12345678', 'claude'))

    def test_the_task_line_repeats_no_title_and_prints_only_a_date(self):
        task = {'kind': 'task', 'source': 'tasks/a.md', 'title': 'Kasko', 'text': '# Kasko\r\n\r\nPoliçe.', 'due_at': '2026-10-20'}
        self.assertEqual(companion_mod._task_line(task), 'Task: due 2026-10-20\n')
        self.assertEqual(companion_mod._task_line(dict(task, text='Poliçe.', due_at='yarın')), 'Task: Kasko\n')
        self.assertEqual(companion_mod._task_line({'kind': 'task', 'source': 'tasks/a.md', 'title': 'C', 'text': '# C#'}), 'Task: C\n')

    def test_a_long_next_step_leaves_the_task_line_bounded(self):
        line = companion_mod._task_line({'kind': 'task', 'source': 'tasks/a.md', 'title': 'b' * 500,
                                         'due_at': '2026-10-20', 'next_action': 'a' * 500})
        self.assertLess(len(line), 400)
        self.assertEqual(line.count('\n'), 1)

    def test_due_task_unifies_terminal_statuses_and_durum(self):
        # Issue #761: _status_word should read durum and unify closed statuses with triage/hygiene
        today = '2026-10-21'
        # Closed task with status: bitti should not be due
        task_bitti = {'kind': 'task', 'source': 'tasks/bitti.md', 'status': 'bitti', 'due_at': '2026-10-20'}
        self.assertFalse(is_due_task(task_bitti, today))

        # Closed task with durum: tamamlandi should not be due
        task_durum_closed = {'kind': 'task', 'source': 'tasks/durum-closed.md', 'durum': 'tamamlandi', 'due_at': '2026-10-20'}
        self.assertFalse(is_due_task(task_durum_closed, today))

        # Active task with durum: active should be recognized as due
        task_durum_active = {'kind': 'task', 'source': 'tasks/durum-active.md', 'durum': 'active', 'due_at': '2026-10-20'}
        self.assertTrue(is_due_task(task_durum_active, today))

    def test_turkish_open_words_reach_the_opening_like_active(self):
        # recap and triage already count these hand-written tasks as open.
        today = '2026-10-21'
        for word in ('aktif', 'Bekliyor', 'beklemede', 'açık'):
            self.record('gorev-' + word, source=f'tasks/{word}.md', kind='task', status=None, durum=word,
                        due_at=today)
        self.record('engelli', source='tasks/engelli.md', kind='task', status=None, durum='engelli', due_at=today)
        # A Yakala card waits with the same word; it is no task and has its own notice.
        self.record('kart', source='000-Inbox/Yakalananlar/kart.md', status=None, durum='bekliyor', tur='yakala')
        expected = {'gorev-aktif', 'gorev-Bekliyor', 'gorev-beklemede', 'gorev-açık'}
        for read in (self.store.due_tasks_context, self.store.snapshot_context):
            with self.subTest(read=read.__name__):
                self.assertEqual({row['id'] for row in read(limit=10, today=today)['records']}, expected)


if __name__ == '__main__':
    unittest.main()
