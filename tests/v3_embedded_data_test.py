"""A picture or drawing saved inside a note takes no room in the context and does not hide the note's text."""
import base64
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as core
import beyin_v3_continuity as continuity
import beyin_v3_search as search
import beyin_v3_sync as sync

PICTURE = base64.b64encode(bytes(range(256)) * 90).decode()
DRAWING = '\n\n'.join(PICTURE[i:i + 256] for i in range(0, 8000, 256))
NOTES = {
    'sera.md': f'# Sera\n\nNem sensörü tezgahın altında.\n\n![şema](data:image/png;base64,{PICTURE})\n\nVana 06:30 saatinde açılacak.\n',
    # The way Google Docs exports a document as Markdown.
    'bodrum.md': f'# Bodrum\n\n![][image1]\n\nZemin epoksi kaplanacak.\n\n[image1]: <data:image/png;base64,{PICTURE}>\n',
    'Ağ planı.excalidraw.md': f'# Ağ planı\n\nSwitch depoda duruyor ^kL9mN\n\n%%\n## Drawing\n```compressed-json\n{DRAWING}\n```\n%%\n',
}


class EmbeddedDataTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vault, self.state = Path(temp.name) / 'vault', Path(temp.name) / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        for name, text in NOTES.items():
            (self.vault / 'notes' / name).write_text(text, encoding='utf-8', newline='')
        for number in range(12):
            (self.vault / f'notes/diger{number}.md').write_text(f'# Diğer {number}\n\nBahçe işleri ve notlar {number}.\n', encoding='utf-8')
        self.assertEqual(sync.SyncEngine(self.vault, self.state).sync()['status'], 'succeeded')
        self.store = core.MemoryStore(self.state, self.vault)

    def check(self, records, source, answer):
        found = {record['source']: record['text'] for record in records}
        self.assertIn('notes/' + source, found)
        text = found['notes/' + source]
        self.assertIn(answer, text)
        self.assertNotIn(PICTURE[:60], text)

    def test_the_command_and_the_hook_bring_the_text_around_the_picture(self):
        for query, source, answer in (('sera vana', 'sera.md', '06:30'), ('bodrum zemin', 'bodrum.md', 'epoksi'),
                                      ('ağ planı switch', 'Ağ planı.excalidraw.md', 'depoda')):
            with self.subTest(source=source, way='context'):
                self.check(self.store.retrieve(query, explicit=True)['records'], source, answer)
            with self.subTest(source=source, way='hook'):
                self.check(search.context_for(self.store, 'claude', query, strict=True)['records'], source, answer)

    def test_a_follow_up_gets_the_same_lines_again(self):
        query = 'sera vana'
        shown = search.context_for(self.store, 'claude', query, strict=True)
        continuity.remember(self.store, 'claude', 's', query, shown, now=100)
        again, inherited = continuity.resolve(self.store, 'claude', 's', 'bunu detaylandır', core.pack_context([]), budget_chars=3000, now=101)
        self.assertTrue(inherited)
        self.check(again['records'], 'sera.md', '06:30')

    def test_the_note_and_its_stored_row_keep_the_picture(self):
        with sqlite3.connect(self.state / 'memory.sqlite3') as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
        db.close()
        stored = {row['source']: row['text'] for row in rows}
        self.assertIn(PICTURE, stored['notes/sera.md'])
        for name, text in NOTES.items():
            self.assertEqual((self.vault / 'notes' / name).read_text(encoding='utf-8'), text)

    def test_only_long_data_is_left_out(self):
        for text, expected in (
                ('a ![](data:image/png;base64,' + 'A' * 400 + ') b', 'a ![](data:image/png;base64,…) b'),
                ('![](data:image/gif;base64,R0lGODlhAQABAAAAACw=)', None),
                ('Basic;base64, bir sözcük ' + 'A' * 400, None),
                ('sha ' + 'a1' * 300, None),
                ('```compressed-json\nN4Kg\n```\nson', None),
                ('```compressed-json\n' + 'N4Kg' * 90 + '\n', None),  # an open fence: what follows may be text
                ('```compressed-json\r\n' + 'N4Kg' * 90 + '\r\n```\r\nson', '```compressed-json…```\r\nson')):
            with self.subTest(text=text[:40]):
                self.assertEqual(core.stored_record(json.dumps({'id': 'x', 'text': text}))['text'],
                                 text if expected is None else expected)


if __name__ == '__main__':
    unittest.main()
