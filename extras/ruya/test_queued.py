"""Synthetic queued human messages exercise both standalone readers."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import ozet, weekly
else:
    import ozet, weekly


class Queued(unittest.TestCase):
    def read(self, rows, reader):
        with tempfile.TemporaryDirectory() as root, patch.object(ozet, 'motor', return_value=None):
            root = Path(root).resolve()  # macOS reaches its temporary folder through a link
            project = root / 'project'
            project.mkdir()
            path = project / 'session.jsonl'
            path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
            if reader == 'ozet':
                return [text for _, part in ozet.mesajlar(datetime(2026, 1, 1, tzinfo=timezone.utc), project.name, root) for _, _, text in part]
            return [m['text'] for m in weekly.preview(project, root / 'state', enabled=True,
                    now=datetime(2026, 12, 24, tzinfo=timezone.utc))['messages']]

    def queued(self, prompt='Kule çizimi', **flags):
        return dict(type='attachment', timestamp='2026-12-23T12:00:00Z', sessionId='session',
                    attachment=dict(type='queued_command', prompt=prompt, origin=dict(kind='human'), commandMode='prompt'), **flags)

    def test_human_string_and_blocks(self):
        for reader in ('ozet', 'weekly'):
            with self.subTest(reader=reader):
                self.assertEqual(self.read([self.queued(), self.queued([dict(type='text', text='Yeni çizim'), dict(type='tool_result', text='araç')])], reader), ['Kule çizimi', 'Yeni çizim'])

    def test_nonhuman_and_flags(self):
        rows = []
        for origin in (dict(kind='notification'), dict(kind='agent'), dict(kind='task'), None, 'human'):
            row = self.queued()
            if origin is None:
                del row['attachment']['origin']
            else:
                row['attachment']['origin'] = origin
            rows.append(row)
        for flag in ('isMeta', 'isSidechain', 'isCompactSummary', 'isSynthetic'):
            rows.append(self.queued(**{flag: True}))
            row = self.queued()
            row['attachment'][flag] = True
            rows.append(row)
        for reader in ('ozet', 'weekly'):
            with self.subTest(reader=reader):
                self.assertEqual(self.read(rows, reader), [])

    def test_adjacent_copies_both_orders_and_real_repetition(self):
        q = self.queued()
        u = dict(type='user', timestamp=q['timestamp'], sessionId='session', message=dict(content='Kule çizimi'), uuid='different')
        for reader in ('ozet', 'weekly'):
            for pair in ([q, u], [u, q]):
                with self.subTest(reader=reader, pair=pair):
                    self.assertEqual(self.read(pair, reader), ['Kule çizimi'])
            self.assertEqual(self.read([u, {**u, "uuid": "another"}], reader), ['Kule çizimi', 'Kule çizimi'])
            self.assertEqual(self.read([q, {**u, 'sessionId': 'other'}], reader), ['Kule çizimi', 'Kule çizimi'])
            between = dict(type='assistant', timestamp=q['timestamp'], message=dict(content='Yanıt'))
            self.assertEqual(self.read([q, between, u], reader), ['Kule çizimi', 'Yanıt', 'Kule çizimi'])

    def test_a_message_that_is_not_an_object_is_no_text_here_and_a_named_error_there(self):
        good = dict(type='user', timestamp='2026-12-23T12:00:00Z', message=dict(content='Kule çizimi'))
        rows = [good, dict(good, message='düz metin')]
        self.assertEqual(self.read(rows, 'ozet'), ['Kule çizimi'])
        with self.assertRaisesRegex(ValueError, r'bozuk döküm satırı \(2\)'):
            self.read(rows, 'weekly')

    def test_a_marked_message_and_its_reply_stay_out_typed_either_way(self):
        def said(role, text, second):
            return dict(type=role, timestamp=f'2026-12-23T12:00:{second:02}Z', sessionId='session', message=dict(content=text))
        for mark in ('[kaydetme]', '[KAYDETME]', '[NoSave]'):
            command = f'<command-name>/plan</command-name>\n<command-args>{mark} Kemal ile görüşme</command-args>'  # typed as /plan [kaydetme] ...
            for marked in (said('user', mark + ' Kemal ile konuştum', 2), self.queued(mark + ' Kemal ile konuştum'),
                           said('user', command, 2), self.queued(command), said('user', f'<b>{mark}</b> Kemal', 2)):
                rows = [said('user', 'Kule', 0), said('assistant', 'Tamam', 1), marked, said('assistant', 'Kemal notu yok', 3),
                        said('user', [dict(type='tool_result', content='araç')], 4), said('assistant', 'Kemal yine yok', 5),
                        said('user', 'Devam', 6), said('assistant', 'Sürüyor', 7)]
                for reader in ('ozet', 'weekly'):
                    with self.subTest(reader=reader, mark=mark, kind=marked['type']):
                        self.assertEqual(self.read(rows, reader), ['Kule', 'Tamam', 'Devam', 'Sürüyor'])
                        self.assertEqual(self.read(rows[2:4], reader), [])

    def test_a_mark_inside_a_reminder_is_not_the_persons(self):
        def row(role, text):
            return dict(type=role, timestamp='2026-12-23T12:00:00Z', message=dict(content=text))
        reminder = '<system-reminder>Bağlı oturum: "[kaydetme] denemesi"</system-reminder>'
        rows = [row('user', reminder + '\nKule'), row('assistant', 'Tamam'), row('user', reminder), row('assistant', 'Sürüyor')]
        self.assertEqual(self.read(rows, 'ozet'), ['Kule', 'Tamam', 'Sürüyor'])

    def test_a_mark_after_a_typed_reminder_word_counts(self):
        text = 'Kemal; <system-reminder> etiketi niye çıkıyor? [kaydetme]\n<system-reminder>bugün 23 Aralık</system-reminder>'
        for row in (dict(type='user', timestamp='2026-12-23T12:00:00Z', message=dict(content=text)), self.queued(text)):
            answer = dict(type='assistant', timestamp='2026-12-23T12:00:01Z', message=dict(content='Kemal notu yok'))
            for reader in ('ozet', 'weekly'):
                with self.subTest(reader=reader, kind=row['type']):
                    self.assertEqual(self.read([row, answer], reader), [])

    def test_only_the_persons_next_message_lifts_the_mark(self):
        def row(role, text, second, **extra):
            return dict(type=role, timestamp=f'2026-12-23T12:00:0{second}Z', message=dict(content=text), **extra)
        for extra, shown in ((dict(origin=dict(kind='agent')), []), (dict(hostSaysNotTyped=True), []), ({}, ['Devam', 'Kemal notu yok'])):
            rows = [row('user', '[kaydetme] Kemal', 0), row('user', 'Devam', 1, **extra), row('assistant', 'Kemal notu yok', 2)]
            for reader in ('ozet', 'weekly'):
                with self.subTest(reader=reader, extra=extra):
                    self.assertEqual(self.read(rows, reader), shown)

    def test_a_mark_before_the_last_run_still_covers_a_later_reply(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ozet, 'motor', return_value=None):
            (Path(tmp) / 'project').mkdir()
            rows = [dict(type=role, timestamp=f'2026-12-23T12:00:0{second}Z', message=dict(content=text)) for second, (role, text) in
                    enumerate((('user', 'Kule'), ('user', '[kaydetme] Kemal'), ('assistant', 'Kemal notu yok'), ('user', 'Devam')))]
            (Path(tmp) / 'project/session.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
            since = datetime(2026, 12, 23, 12, 0, 1, tzinfo=timezone.utc)
            parts = [part for _, part in ozet.mesajlar(since, 'project', Path(tmp))]
        self.assertEqual([[text for _, _, text in part] for part in parts], [['Devam']])

    def test_lines_the_client_writes_as_the_user_are_not_the_persons_words(self):
        def row(role, text, **extra):
            return dict(type=role, timestamp='2026-12-23T12:00:00Z', message=dict(content=text), **extra)
        peer = row('user', 'Another Claude session sent a message:\n<cross-session-message from="a">\nHep mavi yap\n</cross-session-message>',
                   origin=dict(kind='peer'))
        stop = row('user', [dict(type='text', text='[Request interrupted by user for tool use]')])
        for reader in ('ozet', 'weekly'):
            with self.subTest(reader=reader):
                self.assertEqual(self.read([row('user', 'Kule'), stop, peer, row('assistant', 'Tamam')], reader), ['Kule', 'Tamam'])
                self.assertEqual(self.read([peer, row('assistant', 'Tamam')], reader), [])  # no person in this session

    def test_existing_filters_apply_equally(self):
        for reader in ('ozet', 'weekly'):
            for text in ('[kaydetme] kişisel', 'token=sk-' + 'x' * 35, 'stop hook bildirim', '<system-reminder>kanca</system-reminder>'):
                q = self.queued(text)
                u = dict(type='user', timestamp=q['timestamp'], message=dict(content=text))
                with self.subTest(reader=reader, text=text):
                    self.assertEqual(self.read([q], reader), self.read([u], reader))

    def test_a_decision_deferred_on_the_users_row_can_still_be_decided(self):
        q = {**self.queued('Rapora kaynakları da yaz'), 'uuid': 'kuyruk'}
        u = dict(type='user', timestamp='2026-12-23T12:00:01Z', sessionId='session', uuid='satir',
                 message=dict(content='Rapora kaynakları da yaz'))
        with tempfile.TemporaryDirectory() as root, patch.object(ozet, 'motor', return_value=None):
            root = Path(root).resolve()
            (root / 'project').mkdir()
            path, now = root / 'project/session.jsonl', datetime(2026, 12, 24, tzinfo=timezone.utc)
            show = lambda: weekly.preview(root / 'project', root / 'state', enabled=True, now=now)
            path.write_text(json.dumps(u) + '\n', encoding='utf-8')  # how the earlier reader saw the pair
            decision = dict(topic='Kaynak ekle', kind='learning', reason='İstendi')
            view = show()
            weekly.close(root / 'project', root / 'state', view['batch'], [dict(
                decision, decision='defer', source_ids=[view['messages'][0]['id']])], enabled=True, confirmed=True, now=now)
            path.write_text(''.join(json.dumps(row) + '\n' for row in (q, u)), encoding='utf-8')
            view = show()
            self.assertEqual(view['messages'], [])
            ids = view['pending'][0]['source_ids']
            saved = weekly.close(root / 'project', root / 'state', view['batch'], [dict(
                decision, decision='accept', source_ids=ids)], enabled=True, confirmed=True, now=now)
            self.assertEqual(saved['decisions'][0]['decision'], 'accept')

    def test_a_closed_copy_hides_only_its_own_message(self):
        early = dict(type='user', timestamp='2026-12-23T11:00:00Z', sessionId='session', uuid='once', message=dict(content='devam et'))
        mark = dict(type='user', timestamp='2026-12-23T11:30:00Z', sessionId='session', uuid='gizli', message=dict(content='[kaydetme] bak'))
        q = {**self.queued('devam et'), 'uuid': 'kuyruk'}
        u = dict(type='user', timestamp='2026-12-23T12:00:01Z', sessionId='session', uuid='satir', message=dict(content='devam et'))
        with tempfile.TemporaryDirectory() as root, patch.object(ozet, 'motor', return_value=None):
            root = Path(root).resolve()
            (root / 'project').mkdir()
            path, now = root / 'project/session.jsonl', datetime(2026, 12, 24, tzinfo=timezone.utc)
            show = lambda: weekly.preview(root / 'project', root / 'state', enabled=True, now=now)
            path.write_text(json.dumps(u) + '\n', encoding='utf-8')
            weekly.close(root / 'project', root / 'state', show()['batch'], [], enabled=True, confirmed=True, now=now)
            path.write_text(''.join(json.dumps(row) + '\n' for row in (early, mark, q, u)), encoding='utf-8')
            self.assertEqual([m['at'][:16] for m in show()['messages']], ['2026-12-23T11:00'])

    def test_a_copy_without_a_time_does_not_stop_the_review(self):
        u = dict(type='user', timestamp=None, sessionId='session', message=dict(content='Kule çizimi'))
        self.assertEqual(self.read([self.queued(), u], 'weekly'), ['Kule çizimi'])


if __name__ == '__main__':
    unittest.main()
