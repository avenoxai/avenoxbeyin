"""First-time users' notes: an ordinary Obsidian vault stays searchable, one copied note costs only
its own copies, and a note the user meant to hide is never open without a word. Synthetic notes only."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path[:0] = [str(SCRIPTS), str(ROOT / 'tests')]

import beyin_v3
import beyin_v3_sync
from v3_package_helpers import inherited_env


class NotesCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-ilk-notlar-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def cli(self, *args, code=0):
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state', str(self.state), *args],
            capture_output=True, text=True, encoding='utf-8', timeout=120, env=inherited_env(BEYIN_V3_NO_SPAWN='1'))
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc

    def records(self):
        with self.engine.store._connect() as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        return {record['source']: record for record in rows}

    def warnings(self, result, kind):
        return [warning for warning in result['warnings'] if warning.get('kind') == kind]


class CopiedNoteTest(NotesCase):
    TASK = '---\n{"id": "siparis", "kind": "task", "revision": 1, "status": "active", "owner": "Ayla"}\n---\nTezgah siparişi.\n'

    def setUp(self):
        super().setUp()
        self.write('tasks/siparis.md', self.TASK)
        self.write('notes/boya.md', 'Zirkon mutfak boyası kırık beyaz seçildi.\n')
        self.engine.sync()
        self.write('tasks/siparis 1.md', self.TASK)  # Obsidian: "Make a copy"

    def test_the_rest_of_the_vault_still_answers(self):
        both = ['tasks/siparis 1.md', 'tasks/siparis.md']
        result = self.engine.sync()
        self.assertEqual((result['status'], result['conflicts'], result['indexed']), ('degraded', [], 1))
        self.assertEqual([(w['source'], w['id'], w['sources']) for w in self.warnings(result, 'duplicate_id')],
                         [(source, 'siparis', both) for source in both])
        context = json.loads(self.cli('context', 'zirkon mutfak boyası').stdout)
        self.assertEqual([record['source'] for record in context['records']], ['notes/boya.md'])
        self.assertEqual([w['sources'] for w in context['source_sync']['warnings']], [both, both])
        self.cli('history', next(iter(self.records().values()))['id'])
        self.cli('journey')
        self.assertTrue(json.loads(self.cli('recap').stdout)['partial'])
        human = self.cli('recap', '--human').stdout
        self.assertIn('"tasks/siparis 1.md" notunun kimliği (id) başka bir notta da var', human)

    def test_the_prompt_hook_brings_notes_again(self):
        import beyin_v3_hook as hook
        hook.enqueue_event(self.vault, self.state, {'hook_event_name': 'UserPromptSubmit', 'session_id': 's'}, 'claude')
        self.assertEqual(hook.drain_queue(self.vault, self.state)['pending'], 0)
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / 'beyin_v3_hook.py'), '--vault', str(self.vault), '--state', str(self.state),
             '--harness', 'claude'], capture_output=True, text=True, encoding='utf-8', timeout=60,
            input=json.dumps({'hook_event_name': 'UserPromptSubmit', 'session_id': 's', 'cwd': str(self.vault),
                              'prompt': 'zirkon mutfak boyası hangi renk seçildi?'}),
            env=inherited_env(BEYIN_V3_NO_SPAWN='1'))
        self.assertIn('kırık beyaz', json.dumps(json.loads(proc.stdout or '{}'), ensure_ascii=False), proc.stderr)

    def test_a_receipt_citing_a_copy_stays_withheld_and_another_is_written(self):
        self.engine.sync()
        self.assertTrue({'tasks/siparis 1.md', 'tasks/siparis.md'} <= self.engine.unreadable_sources)
        for ref in ('tasks/siparis.md', 'tasks/siparis 1.md'):
            with self.subTest(ref=ref), self.assertRaises(beyin_v3.ReceiptConflict):
                self.engine.receipt('copy ' + ref, 'Zirkon sipariş özeti.', [ref], 'manual')
        self.write('ekler/plan.txt', 'plan')  # never indexed, and no copy of anything
        for ref in ('notes/boya.md', 'ekler/plan.txt'):
            self.assertEqual(self.engine.receipt('other ' + ref, 'Boya seçildi.', [ref], 'manual')['status'], 'succeeded')
        self.assertNotIn('sipariş özeti', self.cli('recap').stdout)

    def test_a_private_copy_is_not_named_to_agents(self):
        text = '---\nid: terapi\nvisibility: private\n---\nZirkon seans.\n'
        self.write('notes/Terapi Notlari.md', text)
        self.write('notes/Terapi Notlari 1.md', text.replace('visibility: private\n', ''))
        named = {w['source'] for w in json.loads(self.cli('sync').stdout)['warnings'] if w.get('id') == 'terapi'}
        self.assertEqual(named, {'notes/Terapi Notlari.md', 'notes/Terapi Notlari 1.md'})
        for command in (('context', 'zirkon'), ('recap',), ('recap', '--human')):
            with self.subTest(command=command):
                out = self.cli(*command)
                self.assertNotIn('Terapi', out.stdout + out.stderr)
                self.assertNotIn('terapi', out.stdout + out.stderr)


if __name__ == '__main__':
    unittest.main()
