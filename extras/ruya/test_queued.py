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
        for flag in ('isMeta', 'isSidechain', 'isCompactSummary'):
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

    def test_existing_filters_apply_equally(self):
        for reader in ('ozet', 'weekly'):
            for text in ('[kaydetme] kişisel', 'token=sk-' + 'x' * 35, 'stop hook bildirim', '<system-reminder>kanca</system-reminder>'):
                q = self.queued(text)
                u = dict(type='user', timestamp=q['timestamp'], message=dict(content=text))
                with self.subTest(reader=reader, text=text):
                    self.assertEqual(self.read([q], reader), self.read([u], reader))


if __name__ == '__main__':
    unittest.main()
