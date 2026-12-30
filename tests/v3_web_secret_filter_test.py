"""Web view endpoints must redact secrets when secret_filter is enabled."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_web as web  # noqa: E402

SECRET_TOK = 'ghp_1234567890abcdef1234567890abcdef1234'
CUSTOM_TOK = 'CUSTOM_SECRET_PATTERN_998877'


def answer(core, handler, *arguments):
    """(status, answer) as the page receives them: every answer is written in one place."""
    request, sent = web.Handler.__new__(web.Handler), []
    request.server, request._json = SimpleNamespace(core=core), lambda *given: sent.append(given)
    request._route(handler, *arguments)
    return sent[0]


class WebSecretFilterTests(unittest.TestCase):
    def _seed(self, vault, state):
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'tasks').mkdir(parents=True, exist_ok=True)
        (vault / 'notes' / 'n1.md').write_text(
            f'---\nid: n1\ntitle: Note {SECRET_TOK}\nstatus: taslak\nvisibility: internal\n---\n\n'
            f'Visible text {SECRET_TOK} and {CUSTOM_TOK}\n',
            encoding='utf-8',
        )
        (vault / 'tasks' / 't1.md').write_text(
            f'---\nid: t1\ntitle: Task {SECRET_TOK}\nkind: task\nstatus: active\nowner: owner1\n---\n\n'
            f'Task details {CUSTOM_TOK}\n',
            encoding='utf-8',
        )

    def test_web_endpoints_redact_when_secret_filter_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            vault.mkdir()
            state.mkdir()
            self._seed(vault, state)
            core = web.Core(vault, state)
            core.run('preferences', '--secret-filter', 'on')
            (state / 'secret-patterns.txt').write_text(CUSTOM_TOK + '\n', encoding='utf-8')
            core.sync()

            for handler, *arguments in (
                (core.tasks,),
                (core.search, 'Visible'),
                (core.record, 'n1'),
                (core.record, 't1'),
                (core.receipts,),
                (core.review,),
                (core.create_task, {'baslik': f'New {SECRET_TOK}', 'sorumlu': 'owner1', 'aciklama': CUSTOM_TOK}),
            ):
                status, payload = answer(core, handler, *arguments)
                self.assertEqual(status, 200, payload)
                serialized = json.dumps(payload, ensure_ascii=False)
                self.assertNotIn(SECRET_TOK, serialized)
                self.assertNotIn(CUSTOM_TOK, serialized)

    def test_web_endpoints_fail_closed_on_corrupt_patterns(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            vault.mkdir()
            state.mkdir()
            self._seed(vault, state)
            core = web.Core(vault, state)
            core.run('preferences', '--secret-filter', 'on')
            core.sync()
            (state / 'secret-patterns.txt').write_bytes(b'\xff\xfe\x00invalid')
            status, payload = answer(core, core.record, 'n1')
            self.assertEqual(status, 500)
            self.assertNotIn(SECRET_TOK, json.dumps(payload))
            with patch.object(Path, 'read_text', side_effect=PermissionError(13, 'Permission denied')):
                status, payload = answer(core, core.record, 'n1')
            self.assertEqual(status, 500)
            self.assertIn('secret-patterns.txt okunamadı', payload['mesaj'])
            self.assertIn('okuma iznini geri verin', payload['mesaj'])

    def test_web_endpoints_keep_text_when_secret_filter_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            vault.mkdir()
            state.mkdir()
            self._seed(vault, state)
            core = web.Core(vault, state)
            core.sync()
            self.assertIn(SECRET_TOK, answer(core, core.record, 'n1')[1]['metin'])

    def test_record_receipts_and_review_redact_secrets_before_truncation(self):
        from beyin_v3_sync import SyncEngine
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            (vault / 'notes').mkdir(parents=True)
            state.mkdir()
            (vault / 'notes' / 'long.md').write_text(
                f'---\nid: long1\nvisibility: internal\n---\n\n' + 'B' * 19980 + ' ' + SECRET_TOK + '\n',
                encoding='utf-8',
            )
            (vault / 'notes' / 'draft.md').write_text(
                f'---\nid: d1\nstatus: taslak\nvisibility: internal\n---\n\n' + 'C' * 180 + ' ' + SECRET_TOK + '\n',
                encoding='utf-8',
            )
            engine = SyncEngine(vault, state)
            self.addCleanup(engine.store.close)
            engine.sync()
            engine.receipt('rcpt-trunc', 'D' * 1980 + ' ' + SECRET_TOK, ['notes/long.md'], 'claude')
            core = web.Core(vault, state)
            core.run('preferences', '--secret-filter', 'on')
            prefix = SECRET_TOK[:15]
            for handler, *arguments in (
                (core.record, 'long1'),
                (core.review,),
                (core.receipts,),
            ):
                with self.subTest(handler=handler.__name__):
                    status, payload = answer(core, handler, *arguments)
                    self.assertEqual(status, 200, payload)
                    serialized = json.dumps(payload, ensure_ascii=False)
                    self.assertNotIn(prefix, serialized)


if __name__ == '__main__':
    unittest.main()
