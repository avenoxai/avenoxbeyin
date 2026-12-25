"""extras/mcp against a really installed synthetic vault, over real pipes."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, run_installer

SERVER = ROOT / 'extras/mcp/beyin_mcp.py'
TODAY = datetime.date.today().isoformat()


class McpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = ScratchDirectory()
        cls.addClassCleanup(temp.cleanup)
        real = Path(temp.name).resolve() / 'gerçek'
        real.mkdir()
        base = real.parent / 'bağ'
        try:
            base.symlink_to(real, target_is_directory=True)  # macOS keeps its temporary folder behind a link
        except OSError:
            base = real  # Windows without the right to make links
        cls.vault, cls.env = base / 'Kasam', isolated_env(base / 'home')
        cls.vault.mkdir()
        done = run_installer(cls.vault, base / 'state', cls.env)
        assert done.returncode == 0, done.stderr

    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def talk(self, *messages):
        lines = b''.join(m if isinstance(m, bytes) else json.dumps(m, ensure_ascii=False).encode() + b'\n' for m in messages)
        run = subprocess.run([sys.executable, '-I', str(SERVER), '--vault', str(self.vault)], input=lines,
                             capture_output=True, env=self.env, cwd=self.vault)
        self.assertEqual((run.returncode, run.stderr), (0, b''))
        return [json.loads(line) for line in run.stdout.splitlines()]

    def tool(self, name, **arguments):
        reply, = self.talk({'jsonrpc': '2.0', 'id': 'a', 'method': 'tools/call',
                            'params': {'name': name, 'arguments': arguments}})
        text = reply['result']['content'][0]['text']
        return text if reply['result']['isError'] else json.loads(text)

    def test_protocol(self):
        bad = {'id': 5, 'method': 'tools/call', 'params': {'name': 'read', 'arguments': {'id': 'x', 'offset': True}}}
        silent = {'method': 'tools/call', 'params': {'name': 'remember', 'arguments': {'text': 'Sessiz not'}}}
        replies = self.talk({'id': 0, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
                            {'method': 'notifications/initialized'}, b'{\n', b'\xff\n', b'\n', b'[]\n',
                            {'id': 3, 'method': 'tools/list'}, {'id': 4, 'method': 'resources/list'}, bad, silent,
                            {'id': 6, 'method': 'tools/call', 'params': {'name': 'sil'}}, {'id': 7, 'method': 'ping'})
        self.assertEqual([r['id'] for r in replies], [0, None, None, None, 3, 4, 5, 6, 7])
        self.assertEqual(replies[0]['result']['protocolVersion'], '2025-06-18')
        self.assertEqual([t['name'] for t in replies[4]['result']['tools']], ['search', 'read', 'today', 'remember'])
        self.assertEqual(replies[5]['error']['code'], -32601)
        self.assertTrue(replies[6]['result']['isError'])
        self.assertFalse(list(self.vault.glob('notes/*Sessiz*')))

    def test_a_new_edit_is_found_at_once_and_a_long_note_is_read_whole(self):
        body = '# Çömlek fırını\n' + 'Ilık çamur 🏺 ' * 2000 + '\nSON'
        path = self.note('notes/çömlek.md', body)
        hit, = self.tool('search', query='çömlek fırını')['items']
        self.assertEqual((hit['title'], hit['source']), ('Çömlek fırını', 'notes/çömlek.md'))
        first = self.tool('read', id=hit['id'])
        second = self.tool('read', id=hit['id'], offset=first['next_offset'])
        self.assertEqual((first['text'] + second['text']).strip(), body)
        self.assertNotIn('next_offset', second)
        path.write_text('---\nvisibility: private\n---\n# Çömlek fırını\n', encoding='utf-8')
        self.assertEqual(self.tool('search', query='çömlek fırını'), {'items': []})
        self.assertEqual(self.tool('read', id=hit['id']), self.tool('read', id='olmayan'))

    def test_a_note_that_must_stay_here_is_never_named(self):
        hidden = {'notes/a.md': 'visibility: private', 'notes/b.md': 'özel: evet', 'notes/c.md': 'remote_allowed: false',
                  'notes/d.md': 'sensitivity: high', 'notes/e.md': 'trust: untrusted', 'yerel/f.md': 'id: f',
                  'daily/2026-01-02.md': 'id: g', 'Finans/h.md': 'id: h', 'notes/i.md': 'generated: true'}
        for name, header in hidden.items():
            self.note(name, f'---\n{header}\nupdated_at: {TODAY}\n---\nPorsuk çayı GİZLİ')
        self.note('notes/j.md', '\n---\nvisibility: private\n---\nPorsuk çayı GİZLİ')
        self.note('notes/k.md', f'---\nupdated_at: {TODAY}\n---\n\n---\nvisibility: private\n---\nPorsuk çayı GİZLİ')
        self.note('notes/l.md', 'Porsuk çayı GİZLİ\n' + 'uzun ' * 400 + '\nsk-proj-' + 'abcdEFGH1234' * 4)
        for i in range(110):  # local matches must not push the open one out
            self.note(f'yerel/{i}.md', 'Porsuk çayı GİZLİ')
        self.note('notes/m.md', '---\ngizlilik: gizli\n---\nPorsuk çayı GİZLİ')
        self.note('notes/open.md', f'---\nid: open\nupdated_at: {TODAY}\n---\nKışın Porsuk çayı kenarında yürüdük.')
        self.note('notes/line.md', '---\nid: line\n---\n---\nPorsuk çayı GİZLİ değil')
        self.note('.beyin-remote.json', '{"local_only_folders": ["yerel"]}')
        self.assertEqual([i['id'] for i in self.tool('search', query='porsuk çayı')['items']], ['line', 'open'])
        self.assertNotIn('GİZLİ', json.dumps(self.tool('today'), ensure_ascii=False))
        for ident in ('f', 'g', 'h', '../Finans/h.md'):
            self.assertEqual(self.tool('read', id=ident), self.tool('read', id='olmayan'))
        self.note('.beyin-remote.json', '{')  # a rule that cannot be read opens nothing
        self.assertIn('doctor', self.tool('search', query='porsuk çayı'))
        self.note('.beyin-remote.json', '{}')

    def test_today_lists_open_tasks_that_are_due(self):
        for ident, status, due in (('gec', 'active', '2020-01-01'), ('simdi', 'waiting', TODAY),
                                   ('bitti', 'done', TODAY), ('sonra', 'active', '2999-01-01')):
            self.note(f'tasks/{ident}.md', f'---\nkind: task\nid: {ident}\nstatus: {status}\nowner: ben\ndue_at: {due}\n---\nİş')
        items = self.tool('today')['items']
        self.assertEqual([(i['id'], i['due']) for i in items if 'due' in i], [('gec', '2020-01-01'), ('simdi', TODAY)])

    def test_remember_writes_one_new_note_or_nothing(self):
        text = '# Bisiklet: arka lastik\n28 numara 🚲\n\n- iç lastik de al'
        saved = self.vault / self.tool('remember', text=text)['saved']
        self.assertTrue(saved.read_text(encoding='utf-8').endswith(text + '\n'))
        self.assertIn('Bisiklet-arka-lastik', saved.name)
        self.assertEqual(self.tool('search', query='arka lastik')['items'][0]['title'], 'Bisiklet: arka lastik')
        before = sorted((self.vault / 'notes').iterdir())
        for refused in ('---\nvisibility: private\n---\nx', '\ufeff\n---\nözel: evet\n---\nx', '--- \nx',
                        '<<<<<<< a\nx\n=======\ny\n>>>>>>> b\n', 'api key: sk-proj-' + 'abcdEFGH1234' * 4):
            self.assertTrue(self.tool('remember', text=refused).startswith('Kaydedilmedi'), refused)
        self.assertEqual(sorted((self.vault / 'notes').iterdir()), before)

    def test_the_printed_setting_starts_the_server(self):
        run = subprocess.run([sys.executable, str(SERVER), '--vault', os.path.relpath(self.vault, self.vault.parent), '--ayar'],
                             capture_output=True, env=self.env, cwd=self.vault.parent)
        entry = json.loads(run.stdout)['mcpServers']['beyin']
        run = subprocess.run([entry['command'], *entry['args']], input=b'{"id": 1, "method": "ping"}\n',
                             capture_output=True, env=self.env)
        self.assertEqual(json.loads(run.stdout)['result'], {})
        missing = subprocess.run([sys.executable, str(SERVER), '--vault', str(ROOT / 'yok'), '--ayar'], capture_output=True, env=self.env)
        self.assertEqual(missing.returncode, 1)


if __name__ == '__main__':
    unittest.main()
