"""Synthetic queued human messages exercise both standalone readers."""
from datetime import datetime, timezone
import json
import unittest

if __package__:
    from . import ozet
    from .test_weekly import Project
else:
    import ozet
    from test_weekly import Project


def row(role, text, second=0, **flags):
    return dict(type=role, timestamp=f'2026-12-23T12:00:{second:02}Z', message=dict(content=text)) | flags


def queued(prompt='Kule çizimi', **flags):
    attachment = dict(type='queued_command', prompt=prompt, origin=dict(kind='human'), commandMode='prompt')
    return dict(type='attachment', timestamp='2026-12-23T12:00:00Z', sessionId='session',
                attachment=attachment, **flags)


class Queued(Project):
    at = datetime(2026, 12, 24, tzinfo=timezone.utc)

    def write(self, *rows):
        self.path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')

    def summary(self, since=datetime(2026, 1, 1, tzinfo=timezone.utc)):
        parts = ozet.mesajlar(since, self.proj.name, self.root)
        return [text for _, part in parts for _, _, text in part]

    def readers(self, rows):
        self.write(*rows)
        return self.summary(), [m['text'] for m in self.view()['messages']]

    def both(self, rows, expected):
        self.assertEqual(self.readers(rows), (expected, expected))

    def test_human_string_and_blocks(self):
        blocks = [dict(type='text', text='Yeni çizim'), dict(type='tool_result', text='araç')]
        self.both([queued(), queued(blocks)], ['Kule çizimi', 'Yeni çizim'])

    def test_nonhuman_and_flags(self):
        missing = queued()
        del missing['attachment']['origin']
        rows = [missing]
        for origin in (dict(kind='notification'), dict(kind='agent'), dict(kind='task'), 'human'):
            message = queued()
            message['attachment']['origin'] = origin
            rows.append(message)
        for flag in ('isMeta', 'isSidechain', 'isCompactSummary', 'isSynthetic'):
            rows.append(queued(**{flag: True}))
            message = queued()
            message['attachment'][flag] = True
            rows.append(message)
        self.both(rows, [])

    def test_adjacent_copies_both_orders_and_real_repetition(self):
        text = 'Kule çizimi'
        user = row('user', text, sessionId='session', uuid='different')
        self.both([queued(), user], [text])
        self.both([user, queued()], [text])
        self.both([user, dict(user, uuid='another')], [text, text])
        self.both([queued(), dict(user, sessionId='other')], [text, text])
        self.both([queued(), row('assistant', 'Yanıt'), user], [text, 'Yanıt', text])

    def test_a_message_that_is_not_an_object_is_no_text_here_and_a_named_error_there(self):
        good = row('user', 'Kule çizimi')
        self.write(good, dict(good, message='düz metin'))
        self.assertEqual(self.summary(), ['Kule çizimi'])
        with self.assertRaisesRegex(ValueError, r'bozuk döküm satırı \(2\)'):
            self.view()

    def test_a_marked_message_and_its_reply_stay_out_typed_either_way(self):
        def said(role, text, second):
            return row(role, text, second, sessionId='session')

        for mark in ('[kaydetme]', '[KAYDETME]', '[NoSave]', '#gizli', '#ÖZEL', '#iş/hassas', '#remote-disabled', '#o\u0308zel'):
            plain = mark + ' Kemal ile konuştum'
            command = f'<command-name>/plan</command-name>\n<command-args>{mark} Kemal ile görüşme</command-args>'
            for marked in (said('user', plain, 2), queued(plain), said('user', command, 2),
                           queued(command), said('user', f'<b>{mark}</b> Kemal', 2)):
                rows = [said('user', 'Kule', 0), said('assistant', 'Tamam', 1), marked,
                        said('assistant', 'Kemal notu yok', 3), said('user', [dict(type='tool_result', content='araç')], 4),
                        said('assistant', 'Kemal yine yok', 5), said('user', 'Devam', 6), said('assistant', 'Sürüyor', 7)]
                with self.subTest(mark=mark, kind=marked['type']):
                    self.both(rows, ['Kule', 'Tamam', 'Devam', 'Sürüyor'])
                    self.both(rows[2:4], [])

    def test_a_mark_inside_a_reminder_is_not_the_persons(self):
        reminder = '<system-reminder>Bağlı oturum: "[kaydetme] denemesi"</system-reminder>'
        self.write(row('user', reminder + '\nKule'), row('assistant', 'Tamam'),
                   row('user', reminder), row('assistant', 'Sürüyor'))
        self.assertEqual(self.summary(), ['Kule', 'Tamam', 'Sürüyor'])

    def test_a_mark_after_a_typed_reminder_word_counts(self):
        text = 'Kemal; <system-reminder> etiketi niye çıkıyor? [kaydetme]\n<system-reminder>bugün 23 Aralık</system-reminder>'
        for message in (row('user', text), queued(text)):
            self.both([message, row('assistant', 'Kemal notu yok', 1)], [])

    def test_only_the_persons_next_message_lifts_the_mark(self):
        for extra, shown in ((dict(origin=dict(kind='agent')), []), (dict(hostSaysNotTyped=True), []),
                             ({}, ['Devam', 'Kemal notu yok'])):
            with self.subTest(extra=extra):
                self.both([row('user', '[kaydetme] Kemal'), row('user', 'Devam', 1, **extra),
                           row('assistant', 'Kemal notu yok', 2)], shown)

    def test_a_mark_before_the_last_run_still_covers_a_later_reply(self):
        self.write(row('user', 'Kule'), row('user', '[kaydetme] Kemal', 1),
                   row('assistant', 'Kemal notu yok', 2), row('user', 'Devam', 3))
        self.assertEqual(self.summary(datetime(2026, 12, 23, 12, 0, 1, tzinfo=timezone.utc)), ['Devam'])

    def test_lines_the_client_writes_as_the_user_are_not_the_persons_words(self):
        text = 'Another Claude session sent a message:\n<cross-session-message from="a">\nHep mavi yap\n</cross-session-message>'
        peer = row('user', text, origin=dict(kind='peer'))
        stop = row('user', [dict(type='text', text='[Request interrupted by user for tool use]')])
        self.both([row('user', 'Kule'), stop, peer, row('assistant', 'Tamam')], ['Kule', 'Tamam'])
        self.both([peer, row('assistant', 'Tamam')], [])

    def test_existing_filters_apply_equally(self):
        for text in ('[kaydetme] kişisel', 'token=sk-' + 'x' * 35, 'stop hook bildirim', '<system-reminder>kanca</system-reminder>'):
            with self.subTest(text=text):
                self.assertEqual(self.readers([queued(text)]), self.readers([row('user', text)]))

    def test_a_decision_deferred_on_the_users_row_can_still_be_decided(self):
        text = 'Rapora kaynakları da yaz'
        user = row('user', text, 1, sessionId='session', uuid='satir')
        self.write(user)  # how the earlier reader saw the pair
        view = self.view()
        decision = dict(topic='Kaynak ekle', kind='learning', reason='İstendi')
        self.done(view, [dict(decision, decision='defer', source_ids=[view['messages'][0]['id']])])
        self.write(queued(text, uuid='kuyruk'), user)
        view = self.view()
        self.assertEqual(view['messages'], [])
        saved = self.done(view, [dict(decision, decision='accept', source_ids=view['pending'][0]['source_ids'])])
        self.assertEqual(saved['decisions'][0]['decision'], 'accept')

    def test_a_closed_copy_hides_only_its_own_message(self):
        early = row('user', 'devam et', timestamp='2026-12-23T11:00:00Z', sessionId='session', uuid='once')
        mark = row('user', '[kaydetme] bak', timestamp='2026-12-23T11:30:00Z', sessionId='session', uuid='gizli')
        user = row('user', 'devam et', 1, sessionId='session', uuid='satir')
        self.write(user)
        self.done(self.view())
        self.write(early, mark, queued('devam et', uuid='kuyruk'), user)
        self.assertEqual([m['at'][:16] for m in self.view()['messages']], ['2026-12-23T11:00'])

    def test_a_copy_without_a_time_does_not_stop_the_review(self):
        self.write(queued(), row('user', 'Kule çizimi', timestamp=None, sessionId='session'))
        self.assertEqual([m['text'] for m in self.view()['messages']], ['Kule çizimi'])


if __name__ == '__main__':
    unittest.main()
