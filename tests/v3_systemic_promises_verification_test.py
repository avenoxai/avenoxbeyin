"""#368. What a vault promises across modules: Markdown is the source, nothing goes over the network, evidence is optional."""
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402
from beyin_v3_learning import receipt_learning  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402


class PromisesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-promise-test-')
        self.addCleanup(tmp.cleanup)
        self.vault, self.state = Path(tmp.name) / 'vault', Path(tmp.name) / 'state'
        self.vault.mkdir()

    def write(self, name, text, **fields):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        header = ''.join(f'{key}: {value}\n' for key, value in fields.items())
        path.write_text(f'---\n{header}---\n{text}\n', encoding='utf-8')

    def sync(self):
        engine = SyncEngine(self.vault, self.state)
        try:
            self.assertEqual(engine.sync()['status'], 'succeeded')
        finally:
            engine.store.close()

    def found(self, query, **options):
        store = runtime.MemoryStore(self.state, self.vault)
        try:
            return store.context_for('claude', query, **options)['records']
        finally:
            store.close()

    def test_a_lost_state_is_rebuilt_from_markdown_alone(self):
        self.write('tasks/task-001.md', 'Bu görev Türkçe karakterler içerir: ğüşiöç ĞÜŞİÖÇ.', id='task-001',
                   kind='task',
                   title='Türkçe Başlık: Güvenlik İncelemesi', status='in_progress', priority='high', project='serai')
        self.write('knowledge/concepts/architecture.md', 'Kritik mimari karar detayları.', id='note-001', kind='note',
                   title='Mimari Karar: Event-Driven Queue', project='serai')
        self.sync()
        before = self.found('Güvenlik', project='serai')
        self.assertEqual([record['id'] for record in before], ['task-001'])
        self.state.rename(self.vault.parent / 'lost state')
        self.sync()
        self.assertEqual(self.found('Güvenlik', project='serai'), before)
        self.assertIn('note-001', [record['id'] for record in self.found('mimari karar', project='serai')])

    def test_sync_and_search_never_connect_to_the_network(self):
        self.write('notes/a.md', 'Yerel test notu.', id='a')
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('network used')) as connect:
            self.sync()
            self.assertEqual(len(self.found('test')), 1)
        connect.assert_not_called()

    def test_a_task_and_a_note_need_no_evidence_unless_they_ask_for_it(self):
        task = {'id': 'lenient-task', 'title': 'Normal Task', 'kind': 'task'}
        self.write('tasks/lenient-task.md', 'No strict contract declared.', status='in_progress', **task)
        self.sync()
        self.write('tasks/lenient-task.md', 'Done without any evidence.', status='done', **task)
        self.write('knowledge/concepts/claim.md', 'Zero proof.', id='claim', kind='note', title='The earth is hollow')
        self.sync()
        self.assertEqual([record['id'] for record in self.found('hollow')], ['claim'])
        self.assertEqual(self.found('Done without any evidence')[0]['status'], 'done')

    def test_a_search_without_a_project_returns_every_project(self):
        for project in ('serai', 'sentinel'):
            self.write(f'projects/{project}/secret.md', f'{project} JWT Token', id=project, project=project,
                       kind='note')
        self.sync()
        self.assertEqual({record['project'] for record in self.found('JWT')}, {'serai', 'sentinel'})

    def test_the_session_card_keeps_its_pointer_to_the_archive(self):
        text = ('## 2026-10-18 10:00 · latest-session · 87654321\n- **Ne yapıldı:** En son çalışma yapıldı.\n\n'
                '## Önceki oturumlar\nArşivlenen metin: 🔮 850-Companion/Arşiv/Last-Session-2026-10.md\n')
        excerpt = companion.excerpt('Last-Session.md', text)
        for part in ('latest-session', 'Önceki oturumlar', 'Arşivlenen metin'):
            self.assertIn(part, excerpt)

    def test_a_receipt_that_says_nothing_was_learned_declares_no_learning(self):
        receipt = '## 2026-10-18 11:00 · feature · abcdef12\n- **Ne yapıldı:** Büyük bir refactor yapıldı.\n'
        self.assertNotEqual(receipt_learning(receipt + '- **Öğrenilen:** yok (rutin kontrol)\n')[0], 'declared')
        for line in ('- **Ders:** yok', '- **Öğrenilenler:** hiçbiri', '- **Learned:** none', '- **Öğrenilen:** -'):
            with self.subTest(line=line):
                self.assertNotEqual(receipt_learning(line)[0], 'declared')


if __name__ == '__main__':
    unittest.main()
