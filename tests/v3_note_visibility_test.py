"""Privacy decisions a person can observe at sync, in context and across edits."""
from contextlib import closing, redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from v3_in_process import run_here
from v3_package_helpers import clean_environ, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import beyin_v3 as cli


class NoteVisibilityTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1'))

    def command(self, *args):
        argv = ['--vault', str(self.vault), '--state', str(self.state), *args]
        with redirect_stderr(io.StringIO()) as errors:
            result, code = cli.main(argv, return_result=True)
        self.assertEqual(code, 0, (args, result, errors.getvalue()))
        return result

    def note(self, name, header):
        path = self.vault / name
        path.write_bytes(f'---\n{header}\n---\nZirkon kaydı ({name}).\n'.encode())
        return path

    def test_only_ordinary_labels_reach_context(self):
        self.note('bahce.md', 'tags: "ev, #özel gün"')
        self.note('cift.md', '{"trusted": false, "trusted": true}')
        self.note('derin.md', '{"ek": {"dosya": {"visibility": "private"}}}')
        # A decomposed Turkish capital İ with a second combining dot.
        self.note('nokta.md', '{"GI\u0307\u0307ZLİ": true}')
        result = self.command('context', 'Zirkon')
        self.assertEqual([r['source'] for r in result['records']], ['bahce.md'])
        shown = json.dumps(result)
        for hidden in ('cift.md', 'derin.md', 'nokta.md'):
            self.assertNotIn(hidden, shown)

    def test_sync_distinguishes_refused_headers_from_searchable_ones(self):
        # A wiki link makes sync check the other properties for possible privacy marks.
        for size in (60, 61):
            label = 'çok gizli '.ljust(size, 'a')
            self.note(f'n{size}.md', f'up: [[Not]]\ndurum: {label}')
        self.note('ek.md', 'up: [[Not]]\nek:\n  renk: mavi\n  erişim: private')
        self.note('hata.md', 'visibility: bilinmiyor\ngizli: evet')
        self.note('ayni.md', 'Visibility: Public\nvisibility: public')
        report = self.command('sync')
        self.assertEqual({w['source'] for w in report['warnings'] if w.get('kind') == 'privacy_refused'},
                         {'n60.md', 'ek.md', 'hata.md'})
        result = self.command('context', 'Zirkon')
        self.assertEqual({r['source'] for r in result['records']}, {'n61.md', 'ayni.md'})
        public = self.command('context', 'Zirkon', '--audience', 'public')
        self.assertEqual([r['source'] for r in public['records']], ['ayni.md'])

    def test_sync_warns_when_a_misspelling_or_blank_line_leaves_the_note_open(self):
        self.note('kisa.md', 'visibity: private')
        self.note('uzun.md', 'visibilityyy: private')
        (self.vault / 'bos.md').write_bytes('\n---\npaylaşım izni: yok\n---\nZirkon.\n'.encode())
        report = self.command('sync')
        self.assertEqual({w['source'] for w in report['warnings'] if 'does not keep this note private' in w['reason']},
                         {'kisa.md', 'uzun.md', 'bos.md'})
        self.assertEqual(report['indexed'], 3)

    def test_opening_checks_current_trust_and_requires_the_whole_header(self):
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir()
        (companion / 'Core.md').write_bytes(b'# Kimlik\n')
        body = 'Devir kartı ve sonraki adım. ' * 150

        def handoff(project, header=''):
            path = self.vault / '🏰 300-Projects' / project / 'Last-Session.md'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((header + body).encode())

        sizes = {'Sinirda': 65536, 'BirFazla': 65537}
        for project in ('KapaliKart', *sizes):
            handoff(project)
        self.command('sync')

        handoff('KapaliKart', '---\ntrust: untrusted\n---\n')
        # End the closing dashes at the last character read, then one past it.
        for project, size in sizes.items():
            handoff(project, '---\ntitle: '.ljust(size - len('\n---'), 'x') + '\n---\n')

        args = ['--vault', self.vault, '--state', self.state, '--harness', 'claude']
        event = {'hook_event_name': 'SessionStart', 'session_id': 'devir', 'cwd': str(self.vault)}
        result = run_here(ROOT / 'template/.claude/scripts/beyin_v3_hook.py', args, self.vault,
                          isolated_env(self.vault.parent / 'home'), event)
        self.assertEqual(result.returncode, 0, result.stderr)
        opening = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('Sinirda/Last-Session.md" is', opening)
        self.assertNotIn('KapaliKart', opening)
        self.assertNotIn('BirFazla', opening)
        self.assertIn('1 private or untrusted handoff file is over', opening)
        self.assertIn('1 unreadable handoff file is over', opening)

    def test_history_checks_both_the_present_note_and_each_snapshot(self):
        versions = [(1, 'title: İlk', [1]), (2, 'trust: untrusted', []), (3, 'title: Son', [1, 3])]
        for revision, header, expected in versions:
            self.note('boya.md', f'id: boya\nrevision: {revision}\n{header}')
            self.assertEqual([e['revision'] for e in self.command('history', 'boya')], expected)
        # Even a broken JSON header can withdraw trust in the earlier text.
        self.note('boya.md', '{"id":"boya","trust":"untrusted",bad')
        self.assertEqual(self.command('history', 'boya'), [])

    def test_deleted_note_last_seen_in_a_sensitive_folder_hides_earlier_text(self):
        path = self.note('boya.md', 'id: boya')
        self.command('sync')
        path.unlink()
        events = self.command('history', 'boya')
        self.assertEqual([e['event_type'] for e in events], ['ingest', 'delete'])
        # Simulate a deletion saved before the folder was excluded from indexing.
        last = dict(events[-1]['record'], source='Kasa/boya.md')
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            db.execute('UPDATE events SET record=? WHERE sequence=?', (json.dumps(last), events[-1]['sequence']))
            db.commit()
        self.assertEqual(self.command('history', 'boya'), [])

    def test_task_update_leaves_one_unambiguous_trust_marker(self):
        cases = {
            'kesit': {'tur': 'yakala', 'arac': 'web-clipper'},
            'kart': {'Trust': 'trusted', 'untrusted': True},
        }
        for key, fields in cases.items():
            task = dict(fields, id=key, kind='task', status='active', revision=1)
            self.note(key + '.md', json.dumps(task))
        self.command('sync')
        for key in cases:
            with self.subTest(key=key):
                request = self.state / 'update.json'
                update = dict(id=key, expected_revision=1, changes={'status': 'waiting'})
                request.write_text(json.dumps(update), encoding='utf-8')
                self.command('task-update', '--file', str(request))
                text = (self.vault / (key + '.md')).read_text(encoding='utf-8')
                _, header, body = text.split('---', 2)
                self.assertEqual(body, f'\nZirkon kaydı ({key}.md).\n')
                header = json.loads(header)
                self.assertEqual({k: v for k, v in header.items() if k.lower() == 'trust'}, {'trust': 'untrusted'})


if __name__ == '__main__':
    unittest.main()
