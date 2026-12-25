"""One input table for every surface that names a note without a usable frontmatter title.

`context --list`, the generated homepages, the web view, recap, both triage reports, the audit
and the knowledge MOC each choose a title. They may differ in what they accept (any heading, only
an H1, the first text line), never in what a heading, a tag line or a fenced comment is.
"""
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3 as core
import beyin_v3_audit as audit
import beyin_v3_homepages as homepages
import beyin_v3_lint as lint
import beyin_v3_recap as recap
import beyin_v3_triage as triage
import beyin_v3_web as web
from beyin_v3_sync import parse

STEM = 'dosya-adi'
TOP_H1 = ('context', 'homepage')                      # an H1 that opens the note
FIRST_H1 = ('audit', 'moc')                           # the first H1 anywhere
HEADING = ('recap', 'triage', 'digest')               # the first heading of any level
SURFACES = TOP_H1 + FIRST_H1 + HEADING + ('web',)     # web: the first line with text

# (name, note, title everywhere, {surface: its own answer})
TABLE = (
    ('tags above the H1', '#görev #acil\n\n# Faturayı öde\n', 'Faturayı öde', {}),
    ('Turkish and nested tags', '#iş/Şifre #İstanbul #çok-acil\n# Müşteri Arşivi\n', 'Müşteri Arşivi', {}),
    ('empty title, tags, H1', '---\ntitle: ""\n---\n#etiket\n\n# Başlık\n', 'Başlık', {}),
    ('quoted title wins', '---\ntitle: "Toplantı \\"önemli\\""\n---\n# Başka\n', 'Toplantı "önemli"', {}),
    ('word that JSON reads as a number', '---\ntitle: Infinity\n---\n# Başka\n', 'Infinity', {}),
    ('frontmatter comment', '---\n# yorum\ntags: [a]\n---\n# Başlık\n', 'Başlık', {}),
    ('closing hashes', '# Başlık ##\n', 'Başlık', {}),
    ('name that ends in a hash', '# Neden C#\n', 'Neden C#', {}),
    ('heading without text above the H1', '#\n\n# Başlık\n', 'Başlık', dict.fromkeys(TOP_H1, STEM)),
    ('only tags', '#görev #acil\n', STEM, {}),
    ('no space after the hash', '#Faturayı öde\nmetin\n', STEM, {'web': '#Faturayı öde'}),
    ('hash inside the text', 'C# notları\nmetin\n', STEM, {'web': 'C# notları'}),
    ('comment in a fence', '```sh\n# yorum\n```\n\n# Başlık\n', 'Başlık',
     {'context': STEM, 'homepage': STEM, 'web': '```sh'}),
    ('H2 only', '#etiket\n## Alt başlık\n', 'Alt başlık', dict.fromkeys(TOP_H1 + FIRST_H1, STEM)),
    ('no heading', 'Düz metin\n', STEM, {'web': 'Düz metin'}),
)


class _Store:
    @staticmethod
    def _superseded_ids():
        return frozenset()


class TitleSurfacesTest(unittest.TestCase):
    def titles(self, note):
        with tempfile.TemporaryDirectory() as directory:
            vault = Path(directory).resolve()
            old = '---\nupdated_at: 2026-01-01\n'
            for folder, text in (('knowledge', note),
                                 ('tasks', old + (note[4:] if note.startswith('---\n') else '---\n' + note))):
                (vault / folder).mkdir()
                (vault / folder / (STEM + '.md')).write_text(text, encoding='utf-8', newline='\n')
            path, source = vault / 'knowledge' / (STEM + '.md'), f'tasks/{STEM}.md'
            metadata, body = parse(note)
            record = dict(metadata, id='a', kind='task', source=source, text=body)
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
            db.execute('INSERT INTO records(payload) VALUES (?)', (json.dumps(record),))
            now = time.time()
            return {
                'context': core._list_title(record),
                'homepage': homepages._source_title(source, metadata, body),
                'web': web._title(record),
                'recap': recap._collect_tasks(_Store(), db, date(2026, 12, 2), lambda _: True)[0][0]['title'],
                'triage': triage.scan_stale_tasks(vault, now)['stale_tasks'][0]['title'],
                'digest': triage.scan_knowledge_digest(vault, now)['items'][0]['title'],
                'audit': audit._candidate(path, f'knowledge/{STEM}.md', metadata, body)['title'],
                'moc': lint._note_title(path.stem, *lint._note_metadata(vault, path, include_content=True)),
            }

    def test_every_surface_reads_the_same_title(self):
        for name, note, title, own in TABLE:
            found = self.titles(note)
            for surface in SURFACES:
                with self.subTest(note=name, surface=surface):
                    self.assertEqual(found[surface], own.get(surface, title))

    def test_a_long_heading_is_cut_in_the_lists(self):
        record = {'text': '# ' + 'a' * 300, 'source': 'notes/a.md'}
        self.assertEqual((len(core._list_title(record)), len(web._title(record))), (160, 200))


if __name__ == '__main__':
    unittest.main()
