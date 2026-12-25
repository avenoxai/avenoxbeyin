"""extras/ice-aktarma: synthetic exports into a really installed vault, searched with its own command."""
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
import zipfile

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, run_installer, run_python

TOOL = ROOT / 'extras/ice-aktarma/aktar.py'
ID = ' 1f0a2b3c4d5e6f708192a3b4c5d6e7f8'
KEY = 'sk-proj-' + 'abcdEFGH1234' * 4


def packed(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for name, value in files.items():
            archive.writestr(name, value if isinstance(value, (bytes, str)) else json.dumps(value, ensure_ascii=False))
    return data.getvalue()


def turn(parent, role, text, **metadata):
    return {'parent': parent, 'message': {'author': {'role': role}, 'metadata': metadata,
                                          'content': {'content_type': 'text', 'parts': [text, {'image': 1}]}}}


class ImportTest(unittest.TestCase):
    def setUp(self):
        temp = ScratchDirectory()
        self.addCleanup(temp.cleanup)
        real = Path(temp.name).resolve() / 'gerçek'
        real.mkdir()
        self.base = real.parent / 'bağ'
        try:
            self.base.symlink_to(real, target_is_directory=True)  # macOS keeps its temporary folder behind a link
        except OSError:
            self.base = real  # Windows without the right to make links
        self.vault, self.env = self.base / 'Kasam', isolated_env(self.base / 'home')
        self.vault.mkdir()
        done = run_installer(self.vault, self.base / 'state', self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def run_tool(self, source, *options, code=0):
        run = subprocess.run([sys.executable, str(TOOL), str(source), '--vault', str(self.vault), *options],
                             capture_output=True, env=self.env, encoding='utf-8')
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return run.stdout + run.stderr

    def take(self, data, *options):
        source = self.base / 'arşiv.zip'
        source.write_bytes(data)
        self.assertIn('Henüz bir şey yazılmadı', self.run_tool(source, *options))
        self.assertFalse((self.vault / 'Eski Notlar').exists())
        self.run_tool(source, '--yaz', *options)
        root = self.vault / 'Eski Notlar'
        return {p.relative_to(root).as_posix(): p.read_text(encoding='utf-8') for p in root.rglob('*.md')}

    def found(self, query):
        run = run_python(self.vault / 'beyin.py', ['context', query, '--json'], self.vault, self.env)
        return {r['source']: r['text'] for r in json.loads(run.stdout)['records'] if r['source'].startswith('Eski')}

    def test_keep_notes_come_whole_and_are_found(self):
        notes = self.take(packed({
            'Takeout/Keep/a.json': {'title': 'Market', 'labels': [{'name': 'Ev'}], 'createdTimestampUsec': 1735689600000000,
                                    'listContent': [{'text': 'Süt', 'isChecked': True}, {'text': 'Tahin'}]},
            'Takeout/Keep/b.json': {'title': '', 'textContent': 'Modem: arka oda\nTeknisyen Hakan salı gelecek'},
            'Takeout/Keep/c.json': {'title': 'Kasa', 'textContent': 'api key: ' + KEY},
            'Takeout/Keep/h.json': json.dumps({'title': 'hesap ' + KEY, 'textContent': 'Yarım simge \ud83d hesabı'}),
            'Takeout/Keep/i.json': {'title': 'Hakkâri biletleri', 'textContent': ''},
            'Takeout/Keep/j.json': {'title': 'Yol', 'textContent': '', 'annotations': [{'url': 'https://example.org/yol'}]},
            'Takeout/Keep/d.json': {'title': 'Eski', 'textContent': 'ÇÖP', 'isTrashed': True},
            'Takeout/Keep/e.json': {'title': 'Rapor', 'textContent': 'SAĞLIK sonucu'},
            'Takeout/Drive/f.txt': 'BAŞKASININ dosyası'}), '--atla', 'sağlık')
        self.assertNotIn(KEY, ''.join(notes))
        self.assertEqual([name for name in sorted(notes) if 'hesap' not in name],
                         ['Google Keep/Hakkâri biletleri.md', 'Google Keep/Kasa.md', 'Google Keep/Market.md',
                          'Google Keep/Modem arka oda.md', 'Google Keep/Yol.md'])
        self.assertIn('https://example.org/yol', notes['Google Keep/Yol.md'])
        self.assertEqual(self.found('yarım simge'), {})  # its title holds a key
        self.assertIn('created: "2025-01-01"', notes['Google Keep/Market.md'])
        self.assertIn('- [x] Süt\n- [ ] Tahin\n\nEtiketler: Ev', notes['Google Keep/Market.md'])
        self.assertIn('Hakan', self.found('teknisyen')['Eski Notlar/Google Keep/Modem arka oda.md'])
        self.assertIn(KEY, notes['Google Keep/Kasa.md'])  # nothing is lost, and the search does not show it
        self.assertEqual(self.found('api key'), {})

    def test_notion_pages_keep_folders_and_tables_keep_rows(self):
        table = '\ufeffAd,Yazar\n"Kürk Mantolu\nMadonna",Sabahattin Ali\n'
        inner = packed({f'Private & Shared/Tarifler{ID}.md': f'[Çorba](Tarifler/%C3%87orba%20{ID[1:]}.md)',
                        f'Private & Shared/Tarifler/Çorba{ID}.md': '# Çorba\n\n' + 'Mercimek ve kimyon. ' * 300 + 'SON',
                        f'Private & Shared/Finans/Maaş{ID}.md': 'Maaş 90 bin',
                        f'Private & Shared/Kitaplar{ID}.csv': table,
                        f'Private & Shared/Kitaplar{ID}_all.csv': table + 'İnce Memed,Yaşar Kemal\n',
                        '../../CON: a?.md': 'kaçak', 'con:  a.md': 'ikinci', 'aux.md': 'ayrılmış ad',
                        'Setup.md': 'kurulum', 'Ek.md/iç.md': 'klasör', 'Ek.txt': 'dosya', 'Uzun/' + 'ş' * 200 + '.md': 'uzun ad', '__MACOSX/._a.md': 'x', 'Gider.csv': 'Ad;Tutar\nKira;5,5;not'})
        notes = self.take(packed({'Export/Export-1-Part-1.zip': inner}))
        self.assertEqual(sorted(notes), ['Notion/CON a.md', 'Notion/Ek.md', 'Notion/Ek/iç.md', 'Notion/Finans/Maaş.md',
                                         'Notion/Gider.md', 'Notion/Kitaplar.md', 'Notion/Tarifler.md',
                                         'Notion/Tarifler/Çorba.md', 'Notion/Uzun/' + 'ş' * 50 + '.md',
                                         'Notion/_Setup.md', 'Notion/_aux.md', 'Notion/con a 2.md'])
        self.assertEqual([p for p in self.base.rglob('CON a.md') if 'Eski Notlar' not in p.parts], [])
        self.assertIn('(Tarifler/%C3%87orba.md)', notes['Notion/Tarifler.md'])
        self.assertTrue(notes['Notion/Tarifler/Çorba.md'].endswith('SON\n'))
        self.assertIn('- Ad: Kürk Mantolu Madonna · Yazar: Sabahattin Ali\n- Ad: İnce Memed', notes['Notion/Kitaplar.md'])
        self.assertIn('- Ad: Kira · Tutar: 5,5 · not', notes['Notion/Gider.md'])
        self.assertEqual(list(self.found('memed yaşar')), ['Eski Notlar/Notion/Kitaplar.md'])
        self.assertEqual(self.found('maaş 90'), {})

    def test_chats_bring_only_the_users_words_as_untrusted_data(self):
        chat = {'title': 'Kira\n---\nvisibility: public', 'create_time': 1735689600, 'current_node': 'e', 'mapping': {
            'a': {'parent': None, 'message': None}, 'b': turn('a', 'user', 'Kira 15 bin olsun. ' + KEY),
            'c': turn('b', 'assistant', 'YAPAY'), 'x': turn('c', 'user', 'ESKİ HALİ'),
            'd': turn('c', 'user', {'content_type': 'audio_transcription', 'text': 'Mart sonunda cevap ver'}), 'e': turn('d', 'user', 'GİZLİ', is_visually_hidden_from_conversation=True)}}
        claude = {'name': 'Bahçe', 'created_at': '2025-02-03T10:00:00Z', 'chat_messages': [
            {'sender': 'human', 'text': '', 'content': [{'type': 'text', 'text': 'Domatesler kuzeyde'}, {'type': 'tool_result'}]},
            {'sender': 'human', 'text': 'Eski biçim'}, {'sender': 'assistant', 'text': 'YAPAY'}]}
        notes = self.take(packed({'conversations-000.json': [chat, {'mapping': {'a': None}, 'current_node': 'a'}, {'mapping': {'a': 5}, 'current_node': 'a'}], 'b/conversations.json': [claude, {}, 7],
                                  'user.json': {'id': 1}, 'yuklenen.txt': 'BAŞKASININ'}))
        text = notes['ChatGPT/ChatGPT 001.md']
        self.assertTrue(text.startswith('---\ntrust: untrusted\nvisibility: internal\n---\n'))
        self.assertIn('## Kira --- visibility: public (2025-01-01)\n\nKira 15 bin olsun.', text)
        self.assertIn('Mart sonunda', text)
        self.assertIn('Domatesler kuzeyde\n\nEski biçim', notes['Claude/Claude 001.md'])
        for absent in ('YAPAY', 'ESKİ HALİ', 'GİZLİ', KEY, 'BAŞKASININ'):
            self.assertNotIn(absent, ''.join(notes.values()))
        self.assertEqual(self.found('domatesler kira'), {})

    def test_a_foreign_header_gives_no_orders_and_a_private_one_stays_private(self):
        (self.vault / 'karar.md').write_text('---\nid: karar\n---\nKiremit rengi seçtik', encoding='utf-8')
        folder = self.base / 'eski'
        folder.mkdir()
        for name, text in {'a.md': '---\nsupersedes: [karar]\nid: karar\nkind: task\n---\nKiremit sorusu\nuzun metin',
                           'b.md': '\ufeff\r\n---\r\nözel: evet\r\n---\r\nKiremit GİZLİ', 'c.md': '---\nvisibility: [\n---\nKiremit GİZLİ',
                           'e.md': '---\nvisibility: private\n...\nKiremit GİZLİ', 'f.md': '---\nvisibility: private\n\nKiremit GİZLİ',
                           'h.md': '---\ngizlilik: gizli\n---\nKiremit GİZLİ', 'CLAUDE.md': 'talimat',
                           'd.txt': '---\nKiremit çizgisi', 'bos.md': ' \n', 'g.txt': b'\xff\xfe\x00'}.items():
            (folder / name).write_bytes(text if isinstance(text, bytes) else text.encode())
        out = self.run_tool(folder, '--yaz')
        self.assertIn('Okunamayan dosya: 1. g.txt', out)
        self.assertTrue((self.vault / 'Eski Notlar/Klasör/_CLAUDE.md').is_file())
        self.assertIn('kasada', self.run_tool(folder, '--yaz', code=2).lower())  # a second run overwrites nothing
        found = self.found('kiremit')
        self.assertEqual(set(found), {'Eski Notlar/Klasör/a.md', 'Eski Notlar/Klasör/d.md'})
        self.assertIn('supersedes: [karar]', found['Eski Notlar/Klasör/a.md'])
        both = run_python(self.vault / 'beyin.py', ['context', 'kiremit', '--json'], self.vault, self.env)
        self.assertIn('karar.md', [r['source'] for r in json.loads(both.stdout)['records']])
        self.run_tool(self.vault, code=2)
        self.run_tool(self.base, code=2)
        (self.vault / 'Eski Notlar').rename(self.vault / 'Birinci')
        closed = self.base / 'Özel'
        closed.mkdir()
        (closed / 'a.md').write_text('Çatlak kiremit', encoding='utf-8')
        for number, source in enumerate((closed, closed / 'a.md')):
            self.run_tool(source, '--yaz')
            self.assertEqual(self.found('çatlak kiremit'), {})
            (self.vault / 'Eski Notlar').rename(self.vault / f'Alınan {number}')


if __name__ == '__main__':
    unittest.main()
