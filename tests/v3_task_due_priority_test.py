"""#503 and #761. Where due, open and closed tasks stand in search, in the opening context and in a linked project."""
from datetime import date
import unittest

from v3_strict_context_test import SearchCase
from beyin_v3 import is_due_task
import beyin_v3_bridge as bridge
import beyin_v3_companion as companion_mod
import beyin_v3_selftest as selftest
import beyin_v3_web as web

TODAY = '2026-10-21'


def ids(result):
    return [row['id'] for row in result['records']]


class TaskDuePriorityTest(SearchCase):
    def record(self, rid, **fields):
        source = fields.pop('source', f'notes/{rid}.md')
        fields.setdefault('updated_at', '2026-10-15T10:00:00Z')
        self.ingest(rid, fields.pop('text', f'Content of {rid}'), source, **fields)

    def task(self, rid, **kwargs):
        self.record(rid, **{'source': f'tasks/{rid}.md', 'kind': 'task', **kwargs})

    def opening(self, budget=9000, **options):
        return companion_mod.context(self.store, budget, 'session-12345678', 'claude', **options)

    def test_is_due_task_predicate(self):
        for expected, fields in (
                (False, {'kind': 'note', 'source': 'notes/n.md', 'status': 'active', 'due_at': '2026-10-20'}),
                (True, {'kind': None, 'status': 'active', 'due_at': '2026-10-20'}),  # the tasks/ folder is enough
                (True, {'status': 'waiting', 'due_at': '2026-10-21T09:00:00+03:00'}),
                (True, {'status': 'inbox', 'due_at': TODAY}),
                (True, {'durum': 'active', 'due_at': '2026-10-20'}),
                (True, {'durum': '🟢 aktif', 'due_at': '2026-10-20'}),
                (False, {'status': 'active', 'due_at': '2026-10-22'}),
                (False, {'status': 'active', 'due_at': 'not-a-date'}),
                (False, {'status': 'done', 'due_at': '2026-10-20'}),
                (False, {'status': 'bitti', 'due_at': '2026-10-20'}),
                (False, {'durum': 'tamamlandi', 'due_at': '2026-10-20'})):
            with self.subTest(fields=fields):
                self.assertIs(bool(is_due_task({'kind': 'task', 'source': 'tasks/a.md', **fields}, TODAY)), expected)

    def test_snapshot_context_prioritizes_due_tasks_over_future_tasks_and_notes(self):
        for i in range(1, 6):
            self.record(f'note-{i}', updated_at=f'2026-10-20T1{i}:00:00Z')
        self.task('task-a', due_at=TODAY, updated_at='2026-10-01T00:00:00Z')
        self.task('inbox-task', status='inbox', due_at=TODAY)
        self.task('task-z', due_at='2027-10-21', updated_at='2026-10-20T23:59:59Z')
        shown = ids(self.store.snapshot_context(limit=5, today=TODAY))
        self.assertEqual(set(shown[:2]), {'task-a', 'inbox-task'})
        self.assertIn('task-z', shown)

    def test_the_form_of_a_task_is_no_open_work(self):
        for source in ('📋 Templates/Görev.md', '05-Şablonlar/is/form.md', 'template/task.md'):
            self.task(source, title='{{title}}', source=source, due_at='{{date}}')
        # Kept: a dated task, a project about templates, a note, a file of that name.
        self.task('tarihli', source='📋 Templates/fatura.md', due_at='2026-10-20')
        self.task('proje', source='Projeler/Şablonlar/teklif.md')
        self.task('satis', source='Şablon satışı/teklif.md')
        self.task('dosya', source='templates')
        self.record('ozet', source='📋 Templates/Özet.md')
        shown = ids(self.store.snapshot_context(limit=9, today=TODAY))
        self.assertEqual(sorted(shown), ['dosya', 'ozet', 'proje', 'satis', 'tarihli'])
        self.assertEqual(ids(self.store.due_tasks_context(today=TODAY)), ['tarihli'])
        self.assertNotIn('{{title}}', self.opening())

    def test_an_archived_task_stays_searchable_without_a_due_reminder(self):
        from beyin_v3_recap import _collect_tasks

        for name, folder in (('retired', 'tasks/Arşiv'), ('old', 'Görevler/Atlas/Archive'),
                             ('icon', '✅ Görevler/📦 900-Arşiv'), ('year', 'tasks/Arşiv 2025'),
                             ('live', 'tasks/Arşivleme'), ('beside', '✅ Görevler/Arşiv dışı'), ('kept', 'Projeler/Archive')):
            self.task(name, source=f'{folder}/{name}.md', title=name, due_at='2020-01-01',
                      text=f'Quartz {name} tracking', project='Quartz')
        expected = {'live', 'beside', 'kept'}
        for read in (self.store.due_tasks_context, self.store.snapshot_context):
            with self.subTest(view=read.__name__):
                self.assertEqual(set(ids(read(today=TODAY, budget_chars=4000))), expected)
        with self.subTest(view='project'):
            project = self.project()
            self.assertIn('- live', project)
            self.assertNotIn('- retired', project)
        with self.subTest(view='board'):
            board = web.Core(self.vault, self.state, None).tasks()
            self.assertEqual({task['id'] for task in board['gorevler']}, expected)
        with self.subTest(view='recap'), self.store._connect() as db:
            pending, late, incomplete = _collect_tasks(self.store, db, date.fromisoformat(TODAY), lambda source: True)
            self.assertFalse(incomplete)
            self.assertEqual({task['title'] for task in pending + late}, expected)
        self.assertIn('retired', ids(self.store.retrieve('Quartz retired tracking', explicit=True)))

    def test_the_opening_comes_beside_an_engine_older_than_the_due_list(self):
        # An interrupted update from 3.10.0 or a rollback to it: the companion file is newer than beyin_v3.py.
        self.task('kargo', due_at=TODAY)
        opening = self.opening(ambient_snapshot=False)
        self.assertIn('tasks/kargo.md', opening)
        class Older(type(self.store)):
            @property
            def due_tasks_context(self):
                raise AttributeError('due_tasks_context')
        self.store.__class__ = Older
        older = self.opening(ambient_snapshot=False)
        self.assertNotIn('tasks/kargo.md', older)
        self.assertIn('V3 source-backed context', older)

    def test_opening_shows_the_longest_overdue_task_first(self):
        for rid, due, updated in (('kargo', TODAY, '2026-10-21T08:00:00Z'), ('dis', TODAY, '2026-10-20T08:00:00Z'),
                                  ('kasko', '2026-10-16T09:00:00+03:00', '2026-09-02T08:00:00Z'),
                                  ('vergi', '2026-09-26', '2026-09-01T08:00:00Z')):
            self.task(rid, due_at=due, updated_at=updated)
        self.record('yeni-not', updated_at='2026-10-21T09:00:00Z')
        self.record('eski-not', updated_at='2026-10-01T09:00:00Z')
        order = ids(self.store.snapshot_context(limit=6, today=TODAY))
        self.assertEqual(order, ['vergi', 'dis', 'kargo', 'kasko', 'yeni-not', 'eski-not'])
        self.assertEqual(order[:4], ids(self.store.due_tasks_context(today=TODAY)))

    def test_forgotten_tasks_do_not_hide_what_is_due_today(self):
        # Oldest first alone filled a small opening with the same two forgotten tasks every day.
        for index in range(5):
            self.task(f'eski-{index}', due_at=f'2026-0{index + 1}-10', text='Unutulan iş. ' * 40)
        self.task('disci', due_at=TODAY, text='Dişçi randevusu. ' * 40)
        for call in (self.store.snapshot_context, self.store.due_tasks_context):
            with self.subTest(call=call.__name__):
                self.assertEqual(ids(call(budget_chars=1500, today=TODAY))[:2], ['eski-0', 'disci'])
                self.assertEqual(ids(call(limit=6, budget_chars=6000, today=TODAY)),
                                 ['eski-0', 'disci', 'eski-4', 'eski-3', 'eski-2', 'eski-1'])

    def test_ineligible_older_due_task_does_not_displace_visible_oldest_overdue(self):
        self.task('priv-oldest', due_at='2026-01-01', visibility='private')
        self.task('other-proj-oldest', due_at='2026-01-15', project='beta')
        self.task('alpha-oldest', due_at='2026-02-01', project='alpha')
        self.task('alpha-mid', due_at='2026-10-20', project='alpha')
        self.task('alpha-today', due_at=TODAY, project='alpha')

        expected_all = ids(self.store.due_tasks_context(limit=2, today=TODAY))
        self.assertEqual(expected_all, ['other-proj-oldest', 'alpha-today'])
        self.assertEqual(ids(self.store.snapshot_context(limit=2, today=TODAY)), expected_all)

        expected_alpha = ['alpha-oldest', 'alpha-today']
        self.assertEqual(ids(self.store.due_tasks_context(limit=2, project='alpha', today=TODAY)), expected_alpha)
        self.assertEqual(ids(self.store.snapshot_context(limit=2, project='alpha', today=TODAY)), expected_alpha)
        self.assertEqual(ids(self.store.snapshot_context(limit=5, project='alpha', today=TODAY)),
                         ['alpha-oldest', 'alpha-today', 'alpha-mid'])

    def test_scoped_and_automatic_queries_rank_relevance_before_due_date(self):
        self.record('handbook', text='Kamera sensör temizliği için tek bir kuru bez yeterli.', project='A')
        self.record('shipment', kind='task', due_at='2020-01-01', project='A',
                    text='Kamera sensör siparişi bugün yola çıktı.')
        self.record('other', text='Kamera sensör temizliği', project='B')
        self.record('hidden', text='Kamera sensör temizliği', title='Kamera sensör temizliği',
                    project='A', visibility='private')
        query = 'Kamera sensör temizliği'
        for options in ({'explicit': True}, {'explicit': True, 'list_mode': True}):
            with self.subTest(options=options):
                result = self.store.retrieve(query, project='A', **options)
                self.assertEqual(ids(result), ['handbook', 'shipment'])
        self.assertEqual(ids(self.store.retrieve(query, project='A', strict=True))[0], 'handbook')
        for result in (self.store.retrieve('A', project='A', explicit=True), self.store.snapshot_context(project='A')):
            self.assertEqual(result['records'][0]['id'], 'shipment')
        self.record('fatura-notu', text='Fatura bekliyor.', updated_at='2026-10-20T10:00:00Z', project='A')
        self.record('fatura-isi', text='Fatura bekliyor.', kind='task', due_at='2020-01-01', project='A')
        self.assertEqual([r['id'] for r in self.store.candidates('fatura', project='A')], ['fatura-isi', 'fatura-notu'])

    def test_selftest_and_web_search_rank_like_context(self):
        # #1705. Overdue tasks sharing one word with the question must not fill the lists.
        self.record('kira', text='Atölye kirası 2026 için aylık 9.400 TL.')
        for index in range(6):
            self.task(f'is-{index}', text=f'Atölye için iş {index}.', due_at='2020-01-01')
        query = 'atölye kirası ne kadar'
        self.assertEqual(ids(self.store.context_for('claude', query, explicit=True))[0], 'kira')
        found = web.Core(self.vault, self.state, None).search(query)['sonuclar']
        self.assertEqual((found[0]['id'], len(found)), ('kira', 7))
        selftest.add_question(self.vault, None, query=query, source='notes/kira.md')
        result = selftest.run_selftest(self.vault, self.state, limit=1)
        self.assertEqual((result['passed'], result['missed']), (1, []))

    def test_no_reserved_slot_for_incidental_overdue_match(self):
        for index in range(7):
            self.record(f'm{index}', text='Conservatory humidity measurements by greenhouse.')
        self.record('late', text='Conservatory invoice pending.', kind='task', due_at='2020-01-01')
        shown = ids(self.store.retrieve('conservatory humidity', explicit=True, limit=5))
        self.assertEqual(len(shown), 5)
        self.assertNotIn('late', shown)
        self.assertEqual(ids(self.store.retrieve('conservatory invoice', explicit=True, limit=1)), ['late'])

    def test_closed_tasks_stand_behind_open_ones_and_stay_findable(self):
        text = 'harbor lantern migration instructions'
        self.task('a-due', due_at='2020-01-01', text=text, updated_at='2026-01-01')
        self.task('z-future', due_at='2099-01-01', text=text, updated_at='2026-10-01')
        self.task('zz-done', status='done', text=text, updated_at='2026-10-02')
        query = 'harbor lantern migration'
        for run in (self.store.retrieve, lambda q, **kw: self.store.context_for('claude', q, strict=True, **kw)):
            self.assertEqual(ids(run(query, limit=3)), ['a-due', 'z-future', 'zz-done'])
            self.assertEqual(ids(run(query, limit=2)), ['a-due', 'z-future'])
            self.assertEqual(ids(run(query, statuses=['done'])), ['zz-done'])
        self.task('finished', text='special unique query keyword', status='done')
        self.assertEqual(ids(self.store.retrieve('special unique query keyword')), ['finished'])

    def test_a_plain_open_task_outranks_a_newer_closed_one(self):
        self.task('open', text='database migration', updated_at='2026-10-10T10:00:00Z')
        self.task('zz-done', text='database migration', status='done', updated_at='2026-10-20T10:00:00Z')
        self.assertEqual(ids(self.store.retrieve('database migration', limit=1)), ['open'])

    def project(self, name='Quartz'):
        return bridge.project_context(self.vault, self.state, 'quartz-id', name)

    def test_a_linked_project_gets_its_due_tasks_and_no_replaced_or_rejected_one(self):
        due = {'due_at': '2020-01-01', 'project': 'Quartz'}
        self.task('inbox', title='Inbox migration', status='inbox', **due)
        self.task('old', title='OLD_CANARY', **due)
        self.task('other', title='Other', **dict(due, project='Else'))
        self.record('replacement', supersedes=['old', 'other'], visibility='private')
        self.task('kept', title='Kept guess', **dict(due, kind='inference'))
        self.task('refused', title='REFUSED_CANARY', validity='rejected', rejected_reason='Yanlış',
                  rejected_at='2020-01-02', **dict(due, kind='inference'))
        result = self.project()
        for shown in ('Inbox migration', 'Kept guess'):
            self.assertIn(shown, result)
        for hidden in ('OLD_CANARY', 'bu proje disinda', 'REFUSED_CANARY'):
            self.assertNotIn(hidden, result)
        due_now = self.store.due_tasks_context()
        self.assertNotIn('REFUSED_CANARY', str(due_now['records']))
        self.assertNotIn('old', ids(due_now))

    def test_a_linked_project_drops_a_task_moved_to_a_private_folder_behind_a_link(self):
        for rid in ('moved', 'plain'):
            self.task(rid, title=f'{rid} task', due_at='2020-01-01', project='Quartz')
        hidden = self.vault / 'Private'
        hidden.mkdir()
        old = self.vault / 'tasks/moved.md'
        old.rename(hidden / 'moved.md')
        try:
            old.symlink_to(hidden / 'moved.md')
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        result = self.project()
        self.assertIn('plain task', result)
        self.assertNotIn('moved task', result)

    def test_a_linked_project_matches_turkish_i_in_its_name(self):
        self.task('tr', title='Kargo', due_at='2020-01-01', project='İSTANBUL IŞIK')
        self.assertIn('- Kargo', self.project('istanbul ışık'))
        self.assertNotIn('- Kargo', self.project('istanbul'))

    def test_companion_context_preserves_due_tasks_when_companion_clipped(self):
        folder = self.vault / '🔮 850-Companion'
        folder.mkdir()
        for name, content in (('Kurallar.md', '# Kurallar\n\n' + '- Kural satir canary.\n' * 300),  # far too long
                              ('Threads.md', '# Threads\n\n## Active Threads\n- Thread canary\n'),
                              ('Core.md', '# Kimlik\nBen Ada.\n'),
                              ('Last-Session.md', '# Son oturum\nOzet canary.\n')):
            self.record(name, kind='note', text=content, source=f'🔮 850-Companion/{name}')
        self.record('ambient-note', source='knowledge/arch.md', text='General architecture overview note.')
        self.task('urgent', text='Must resolve urgent server crash today.', due_at=TODAY)
        output = self.opening(5000)
        self.assertIn('tasks/urgent.md', output)
        self.assertNotIn('knowledge/arch.md', output)

    def test_the_opening_does_not_request_a_contact_list_as_a_companion_file(self):
        self.record('contacts', source='Personal Echo/kisiler.md', text='Adres defteri.')
        self.assertNotIn('Adres defteri.', self.opening(ambient_snapshot=False))

    def test_opening_shows_five_due_tasks_and_a_long_one_leaves_room(self):
        for index, body in enumerate(('Uzun açıklama. ' * 200, 'Kısa.', 'Saat 17.30.', 'Dekontu sakla.',
                                      'Üç fatura eksik.')):
            self.task(f'is-{index}', title=f'Bugünün işi {index}', due_at=date.today().isoformat(),
                      next_action=f'Adım {index}', text=f'# Bugünün işi {index}\n\n{body}\n')
        for ambient in (True, False):
            with self.subTest(ambient=ambient):
                output = self.opening(8000, ambient_snapshot=ambient)
                for index in range(5):
                    self.assertIn(f'next: Adım {index}\n# Bugünün işi {index}', output)
                self.assertIn('Saat 17.30.', output)
                tasks = output[output.index('[Related source: '):]
                self.assertLessEqual(len(tasks), 1500)
                self.assertEqual(tasks.count('[truncated'), 1)
                self.assertIn('Adım 0', self.opening(700, ambient_snapshot=ambient))

    def test_opening_shows_a_handwritten_task_beside_long_explicit_ones(self):
        self.record('kdv', source='tasks/kdv.md', kind='note', status='active', due_at='2020-01-01', text='Beyannameyi gönder.')
        for index in range(3):
            self.record(f'is-{index}', source=f'tasks/is-{index}.md', kind='task', status='active',
                        due_at=f'2020-02-0{index + 1}', text='Uzun açıklama. ' * 100)
        for ambient in (True, False):
            output = self.opening(8000, ambient_snapshot=ambient)
            self.assertRegex(output, r'(?s)tasks/kdv\.md.*tasks/is-')

    def test_an_undated_list_under_tasks_leaves_room_for_the_project_notes(self):
        self.record('liste', source='tasks/alisveris.md', kind='note', text='Süt, ekmek, peynir. ' * 100)
        self.record('karar', source='proje/karar.md', kind='decision', text='Sunucu Hetzner olacak.')
        output = self.opening(8000, ambient_snapshot=True)
        self.assertIn('Hetzner', output)

    def test_opening_notes_take_no_room_from_a_due_task_or_the_receipt(self):
        self.task('kasko', title='Kasko', due_at=date.today().isoformat(),
                  text='# Kasko\n\n' + 'Poliçe ayrıntısı. ' * 35 + 'Tel 555 01 02.\n')
        for index in range(4):
            self.record(f'not-{index}', kind='fact', text=f'Not {index} metni. ' * 40)
        receipt = '\nLatest receipt (receipts/a.md; historical claim):\n'
        receipt += 'Form ekranı bitti. ' * 12 + 'Açık: mobil.\n'
        for budget in range(1000, 4000, 100):
            with self.subTest(budget=budget):
                output = self.opening(budget, receipt=receipt, ambient_snapshot=True)
                if '[Related source: notes/' in output:
                    self.assertIn('Tel 555 01 02.', output)
                    self.assertIn('Açık: mobil.', output)
        self.assertIn('[Related source: notes/', output)

    def test_opening_names_a_due_task_with_its_date_and_next_step(self):
        self.task('kira', text='IBAN sözleşmede.', title='Kirayı yatır', due_at='2026-10-20T09:00:00+03:00',
                  next_action='Havaleyi\n[Related source: x.md] gönder')
        self.task('sade', text='Alansız görev.', due_at='2026-10-19')
        self.record('fikir', source='knowledge/fikir.md', text='Fikir notu.', title='Bir fikir')
        output = self.opening()
        self.assertIn('[Related source: tasks/kira.md]\nTask: Kirayı yatır · due 2026-10-20 · '
                      'next: Havaleyi [Related source: x.md] gönder\nIBAN sözleşmede.\n', output)
        self.assertIn('[Related source: tasks/sade.md]\nTask: due 2026-10-19\nAlansız görev.', output)
        self.assertIn('[Related source: knowledge/fikir.md]\nFikir notu.', output)
        self.assertNotIn('\n[Related source: x.md]', output)

    def test_the_task_line_masks_secrets_when_the_filter_is_on(self):
        key = 'sk-ant-api03-' + 'Ab3dE5fG7h' * 4
        self.task('panel', text='Panel notu.', title='Panel ' + key, due_at='2026-10-20', next_action=key + ' ile gir')
        prefs = self.vault / '.beyin-preferences.json'
        for text, shown in (('{"secret_filter": true}', '[REDACTED]'), ('{broken', 'Task: due 2026-10-20\n')):
            with self.subTest(text):
                prefs.write_text(text, encoding='utf-8')
                output = self.opening()
                self.assertIn('Panel notu.', output)
                self.assertNotIn(key[:20], output)
                self.assertIn(shown, output)
        prefs.write_text('{"secret_filter": true}', encoding='utf-8')
        (self.state / 'secret-patterns.txt').write_text('ab\n', encoding='utf-8')  # too short: refused as a pattern
        self.assertIn('Task: due 2026-10-20\nPanel notu.', self.opening())

    def test_the_task_line_is_short_and_names_no_closed_task(self):
        def line(**fields):
            return companion_mod._task_line({'kind': 'task', 'source': 'tasks/a.md', 'title': 'Kasko',
                                             'due_at': '2026-10-20', **fields})
        for fields, expected in (
                ({'status': 'waiting'}, 'Task: Kasko · due 2026-10-20\n'),
                # A question at the opening can bring a closed task; a due date would call it open.
                ({'status': 'done'}, ''), ({'status': 'bitti'}, ''),
                ({'text': '# Kasko\r\n\r\nPoliçe.'}, 'Task: due 2026-10-20\n'),  # the text already has the title
                ({'text': 'Poliçe.', 'due_at': 'yarın'}, 'Task: Kasko\n'),
                ({'title': 'C', 'text': '# C#', 'due_at': None}, 'Task: C\n')):
            with self.subTest(fields=fields):
                self.assertEqual(line(**fields), expected)
        long = line(title='b' * 500, next_action='a' * 500)
        self.assertLess(len(long), 400)
        self.assertEqual(long.count('\n'), 1)

    def test_open_words_of_hand_written_tasks_reach_the_opening_like_active(self):
        for word in ('aktif', 'Bekliyor', 'beklemede', 'açık', 'engelli'):
            self.task(word, status=None, durum=word, due_at=TODAY)
        # A Yakala card waits with the same word; it is no task and has its own notice.
        self.record('kart', source='000-Inbox/Yakalananlar/kart.md', status=None, durum='bekliyor', tur='yakala')
        expected = {'aktif', 'Bekliyor', 'beklemede', 'açık'}
        for read in (self.store.due_tasks_context, self.store.snapshot_context):
            with self.subTest(read=read.__name__):
                self.assertEqual(set(ids(read(limit=10, budget_chars=4000, today=TODAY))), expected)


if __name__ == '__main__':
    unittest.main()
