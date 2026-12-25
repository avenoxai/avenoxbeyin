"""One table of queued messages for every reader that says "the person wrote this".

The transcript readers of Rüya (daily and weekly), chat backfill and the deletion gate ship apart, so each
keeps its own copy of the rule. The gate is the reference: it lets a quoted sentence delete files.
"""
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_chat_backfill as backfill  # noqa: E402


def load(path, **needs):
    """An optional pack's module under its own name; no bytecode, the packs are compared file by file."""
    spec = importlib.util.spec_from_file_location('authorship_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, needs), mock.patch.object(sys, 'dont_write_bytecode', True):
        spec.loader.exec_module(module)
    return module


ozet = load(ROOT / 'extras/ruya/ozet.py')
weekly = load(ROOT / 'extras/ruya/weekly.py', ozet=ozet)
kapi = load(ROOT / 'extras/silme-kapisi/kapi.py', kabuk=load(ROOT / 'extras/silme-kapisi/kabuk.py'))

SAID = 'Devam et'
PHONE = {'textNotTyped': True, 'mayNotBeTyped': True}
MARKS = [  # marks on one level, a person typed it
    ({}, True),
    (PHONE, True),
    ({'textNotTyped': False, 'mayNotBeTyped': False}, True),
    ({'textNotTyped': True}, False),
    ({'mayNotBeTyped': True}, False),
    ({'textNotTyped': True, 'mayNotBeTyped': 'false'}, False),
    ({'textNotTyped': 1, 'mayNotBeTyped': 1}, False),
    ({'hostSaysNotTyped': True}, False),
    ({'hostSaysNotTyped': True, **PHONE}, False),
    *(({flag: True}, False) for flag in ('isMeta', 'isSynthetic', 'isCompactSummary', 'isSidechain')),
    *(({flag: True, **PHONE}, False) for flag in ('isMeta', 'isSynthetic', 'isCompactSummary', 'isSidechain')),
]


def row(kind, second, **fields):
    return {'type': kind, 'timestamp': f'2026-12-23T12:00:{second:02}Z', 'sessionId': 's', 'cwd': '/v',
            'uuid': f'{kind}-{second}', **fields}


def said(text, second, role='user', **extra):
    return row(role, second, message={'role': role, 'content': text}, **extra)


def queued(text=SAID, second=5, origin='human', on_attachment=(), on_row=()):
    attachment = {'type': 'queued_command', 'prompt': text, **dict(on_attachment)}
    if origin:
        attachment['origin'] = {'kind': origin}
    return row('attachment', second, attachment=attachment, **dict(on_row))


class QueuedAuthorshipTest(unittest.TestCase):
    def read(self, rows):
        """{reader: texts it takes for the person's}, whether backfill leaves the whole session out, and
        {Rüya reader: replies it keeps}."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ozet, 'motor', return_value=None):
            root = Path(tmp).resolve()
            project = root / 'project'
            project.mkdir()
            path = project / 'session.jsonl'
            path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
            daily = list(ozet.mesajlar(datetime(2026, 1, 1, tzinfo=timezone.utc), project.name, root))
            week = weekly.preview(project, root / 'state', enabled=True, now=datetime(2026, 12, 24, tzinfo=timezone.utc))
            session = backfill._session(path, set(), True, str(root / 'state'), collect=True)
            texts = {'daily': [text for _, part in daily for _, role, text in part if role == 'KULLANICI'],
                     'weekly': [m['text'] for m in week['messages'] if m['role'] == 'user'],
                     'backfill': [m['text'] for m in session['messages'] if m['role'] == 'user']}
            self.assertEqual(session['human_turns'], len(texts['backfill']))
            replies = {'daily': [text for _, part in daily for _, role, text in part if role == 'ASISTAN'],
                       'weekly': [m['text'] for m in week['messages'] if m['role'] == 'assistant']}
            return texts, session['suppressed'], replies

    def test_text_no_person_typed_never_comes_out_of_the_queue_as_theirs(self):
        rows = [(queued(on_attachment=marks), typed) for marks, typed in MARKS]
        rows += [(queued(on_row=marks), typed) for marks, typed in MARKS]
        # The two marks of the phone belong together on one level.
        rows += [(queued(on_attachment={'textNotTyped': True}, on_row={'mayNotBeTyped': True}), False),
                 (queued(on_attachment=PHONE, on_row={'isSidechain': True}), False), (queued(on_attachment=PHONE, on_row=PHONE), True)]
        rows += [(queued(origin=origin), False) for origin in ('agent', 'task', 'task-notification', 'peer', 'coordinator', 'channel', None)]
        for record, typed in rows:
            with self.subTest(record=record), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 's.jsonl'
                path.write_text(json.dumps(record) + '\n', encoding='utf-8')
                self.assertEqual(list(kapi.kullanici_sozleri(path)), [SAID] * typed)
                texts, *_ = self.read([said('Kule çiz', 0), record])
                self.assertEqual(texts, dict.fromkeys(texts, ['Kule çiz'] + [SAID] * typed))

    def test_a_mark_in_text_an_agent_wrote_leaves_nothing_out(self):
        mark = '[kaydetme] Ara sonuç'
        machine = [queued(mark, origin=origin) for origin in ('agent', 'task', 'task-notification', 'peer', 'coordinator')]
        machine += [queued(mark, **{level: {flag: True}}) for level in ('on_attachment', 'on_row')
                    for flag in ('isMeta', 'isSynthetic', 'isCompactSummary', 'isSidechain')]
        # Whoever wrote these, it can be the person: a false alarm costs a summary, a miss a promise.
        unsure = [queued(mark, origin=origin) for origin in ('human', 'channel', None)]
        unsure += [queued(mark, on_attachment=marks) for marks in ({'textNotTyped': True}, {'mayNotBeTyped': True}, PHONE)]
        for record in machine + unsure:
            with self.subTest(record=record):
                texts, left_out, replies = self.read([said('Kule çiz', 0), record, said('Çizdim', 9, 'assistant')])
                self.assertEqual((texts['backfill'][0], left_out), ('Kule çiz', record in unsure))
                # Rüya leaves out the message and its reply, not the session.
                self.assertEqual((texts['daily'], texts['weekly']), (['Kule çiz'],) * 2)
                self.assertEqual(replies, dict.fromkeys(replies, [] if record in unsure else ['Çizdim']))

    def test_a_message_added_while_the_agent_answers_a_marked_one_does_not_end_the_mark(self):
        added, copy = queued('bir de saat ekle', 5), said('bir de saat ekle', 6)
        for start in (said('[kaydetme] Kemal ile görüşme', 1), queued('[kaydetme] Kemal ile görüşme', 1),
                      queued('[kaydetme] Kemal ile görüşme', 1, origin=None)):
            for between in ([added], [added, copy], [queued('bir de saat ekle', 5, on_attachment=PHONE)], [added, queued('yer de yaz', 6)]):
                with self.subTest(start=start, between=between):
                    texts, _, replies = self.read([said('Kule çiz', 0), start, said('Takvime bakıyorum', 3, 'assistant'), *between,
                                                   said('Kemal ile salı 14.00', 8, 'assistant'), said('Teşekkürler', 20),
                                                   said('Rica ederim', 21, 'assistant')])
                    self.assertEqual((texts['daily'], texts['weekly']), (['Kule çiz', 'Teşekkürler'],) * 2)
                    self.assertEqual(replies, dict.fromkeys(replies, ['Rica ederim']))
        # Without a mark before it, an added message and the rest of the answer stay in.
        texts, _, replies = self.read([said('Kule çiz', 0), said('Çiziyorum', 3, 'assistant'), added, said('Çizdim', 8, 'assistant')])
        self.assertEqual((texts['daily'], texts['weekly']), (['Kule çiz', 'bir de saat ekle'],) * 2)
        self.assertEqual(replies, dict.fromkeys(replies, ['Çiziyorum', 'Çizdim']))

    def test_two_rows_of_one_message_count_once_and_a_repeated_message_every_time(self):
        def user(second, text=SAID, **extra):
            return said(text, second, **extra)
        later = queued(second=59)
        for name, rows, times in (
                ('queue, then turn', [queued(second=5), user(5)], 1), ('turn, then queue', [user(5), queued(second=6)], 1),
                ('a pair, then the same text again', [user(1), queued(second=2), user(3)], 2),
                ('the same text, then a pair', [queued(second=1), queued(second=2), user(2)], 2),
                ('two pairs', [user(1), queued(second=1), user(2), queued(second=2)], 2),
                ('typed again while the agent starts', [user(1), later], 2), ('typed twice', [user(1), user(2)], 2),
                ('queued twice', [queued(second=1), queued(second=2)], 2),
                ('two sessions', [queued(second=5), user(5, sessionId='other')], 2),
                ('not typed, then typed', [queued(second=5, on_attachment={'textNotTyped': True}), user(5)], 1)):
            with self.subTest(name):
                texts, *_ = self.read(rows)
                self.assertEqual({reader: len(found) for reader, found in texts.items()}, dict.fromkeys(texts, times))

    def test_a_mark_inside_a_reminder_is_not_the_persons_mark(self):
        reminder = '<system-reminder>[kaydetme] örnek, IBAN TR00</system-reminder>'
        answer = said('Çizdim', 9, 'assistant')
        for rows, own, kept in (([said('Kule çiz', 0), said(reminder, 1), answer], ['Kule çiz'], ['Çizdim']),
                                ([said(reminder + '\nKule çiz', 0), answer], ['Kule çiz'], ['Çizdim']),
                                ([said('Kule çiz', 0), queued(reminder, 1, origin=None), answer], ['Kule çiz'], ['Çizdim']),
                                ([said(reminder + '\n[kaydetme] Kule çiz', 0), answer, said('Devam', 20)], ['Devam'], [])):
            with self.subTest(rows=rows):
                texts, left_out, replies = self.read(rows)
                self.assertEqual((texts['daily'], texts['weekly'], left_out), (own, own, not kept))
                self.assertEqual(replies, dict.fromkeys(replies, kept))


if __name__ == '__main__':
    unittest.main()
