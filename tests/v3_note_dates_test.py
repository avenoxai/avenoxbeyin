"""Every note tells the reader when it was written, so an old fact cannot pass for today's."""
from datetime import date
import json
from pathlib import Path
import sys
import unittest

from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
from beyin_v3_sync import SyncEngine, parse


class NoteDatesTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'Kasa'
        self.env = isolated_env(self.root / 'home')
        self.env['BEYIN_UPDATES_OFF'] = '1'
        self.enterContext(clean_environ(**self.env))

    def engine(self):
        self.vault.mkdir(exist_ok=True)
        engine = SyncEngine(self.vault, self.root / 'state')
        self.addCleanup(engine.store.close)
        return engine

    def shown(self, header):
        """The record as the prompt carries it, for a note with this header."""
        engine = self.engine()
        (self.vault / 'kargo.md').write_bytes(f'---\n{header}\n---\nKargo ücreti koli başı 85 TL.\n'.encode('utf-8'))
        engine.sync()
        found = engine.store.retrieve('kargo ücreti', strict=True)
        text, _ = runtime.render_context(found, 5000)
        return json.loads(text)['records'][0]

    def test_the_prompt_shows_the_only_date_a_note_has(self):
        for written, day in (('2026-01-12', '2026-01-12'), ('12.01.2026', '2026-01-12'),
                             ('2026-01-12T09:30:00+03:00', '2026-01-12')):
            with self.subTest(written=written):
                self.assertEqual(self.shown('created: ' + written).get('created'), day)

    def test_a_second_date_or_an_unfilled_template_costs_nothing(self):
        record = self.shown('created: 2026-01-12\nupdated: 2026-06-20')
        self.assertEqual((record.get('updated_at'), 'created' in record), ('2026-06-20', False))
        for written in ('"{{date}}"', 'dün', ''):
            with self.subTest(written=written):
                self.assertNotIn('created', self.shown('created: ' + written))

    def test_note_create_writes_the_day_unless_the_caller_gave_one(self):
        engine, today = self.engine(), date.today()
        engine.note_create('notes/a.md', 'Karar: Bülten salı.', {'kind': 'decision'}, dated=True)
        written = parse((self.vault / 'notes/a.md').read_bytes().decode('utf-8'))[0]['created_at']
        self.assertIn(written, (today.isoformat(), date.today().isoformat()))
        for key in ('created_at', 'created', 'date', 'tarih', 'updated'):
            source = f'notes/{key}.md'
            engine.note_create(source, 'Eski not.', {key: '2025-02-03'}, dated=True)
            self.assertEqual(parse((self.vault / source).read_bytes().decode('utf-8'))[0], {key: '2025-02-03'})

    def test_a_retry_on_the_next_day_is_the_same_request(self):
        from unittest.mock import patch
        import beyin_v3_sync
        engine = self.engine()
        first = engine.note_create('notes/a.md', 'Bir.', None, idempotency_key='k-1', dated=True)

        class Tomorrow(beyin_v3_sync.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2099, 1, 2, tzinfo=tz)

        with patch.object(beyin_v3_sync, 'datetime', Tomorrow):
            again = engine.note_create('notes/a.md', 'Bir.', None, idempotency_key='k-1', dated=True)
        self.assertEqual((again['sha256'], again['idempotent']), (first['sha256'], True))

    def test_a_replaced_decision_leaves_the_search_and_the_new_one_is_in_the_week(self):
        """The example of the beyin skill, through the installed command."""
        self.vault.mkdir()
        installed = install(self.vault, self.root / 'state', self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def beyin(*args, payload=None):
            done = run_python(self.vault / 'beyin.py', args, self.vault, self.env, payload)
            self.assertEqual(done.returncode, 0, (done.stdout + done.stderr).decode('utf-8', 'replace'))
            return json.loads(done.stdout.decode('utf-8'))

        beyin('note-create', '--file', '-', payload={
            'source': 'knowledge/eski.md', 'text': 'Bülteni pazartesi gönderiyoruz.', 'metadata': {'created': '2025-02-03'}})
        beyin('note-create', '--file', '-', payload={
            'source': 'knowledge/bulten-gunu.md', 'text': 'Karar: Bülteni salı gönderiyoruz.\nGerekçe: Pazartesi stok sayımı var.',
            'metadata': {'kind': 'decision', 'title': 'Bülten günü', 'supersedes': ['knowledge/eski.md']}})
        found = beyin('context', 'bülteni hangi gün gönderiyoruz', '--compact-json')
        self.assertEqual([r['source'] for r in found['records']], ['knowledge/bulten-gunu.md'])
        self.assertTrue((self.vault / 'knowledge/eski.md').is_file())
        self.assertEqual(beyin('hafta')['decisions'], ['Bülten günü'])


if __name__ == '__main__':
    unittest.main()
