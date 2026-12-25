"""`beyin.py hafta`: what the week holds, without a claim that a note helped."""
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_projections as projections
import beyin_v3_recap as recap
import beyin_v3_usage as usage
import beyin_v3_web as web


class WeekTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(clean_environ())
        root = Path(self.enterContext(ScratchDirectory()))
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.core = web.Core(self.vault, self.state)
        self.today = date.today()

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def receipt(self, name, refs, ago=0, summary='İş bitti.'):
        stamp = datetime.combine(self.today - timedelta(days=ago), datetime.min.time()).astimezone()
        self.write('receipts/' + hashlib.sha256(name.encode()).hexdigest() + '.md',
                   projections.render_receipt(dict(event_id=name, harness='codex', refs=refs,
                                                   created_at=stamp.isoformat(), summary=summary)))

    def week(self):
        return self.core.run('hafta')

    def text(self):
        return recap.format_week(self.week())

    def show(self, source, turn, ago=0):
        self.core.run('sync')
        record = next(r for r in self.core.store()._records() if r['source'] == source)
        usage.record_injected(self.state, [record], session='s', turn=turn, now=datetime.now().astimezone() - timedelta(days=ago))

    def test_installed_command_answers_an_empty_vault(self):
        env = isolated_env(self.vault.parent / 'home')
        done = install(self.vault, self.state, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        shown = run_python(self.vault / 'beyin.py', ['--human', 'hafta'], self.vault, env)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn('Bu hafta görünür iş kaydı yok.', shown.stdout.decode())
        as_json = run_python(self.vault / 'beyin.py', ['--json', 'hafta'], self.vault, env)
        self.assertEqual(json.loads(as_json.stdout)['receipts'], 0)

    def test_a_shown_note_is_counted_but_never_named_or_called_useful(self):
        self.write('notes/a.md', '# Gösterilen başlık\n')
        self.write('notes/eski.md', '# Eski\n')
        for turn in range(12):
            self.show('notes/a.md', str(turn))
        self.show('notes/eski.md', 'eski', ago=9)
        self.core.run_json('receipt', dict(event_id='kod', summary='Bitti.', evidence='none', reason='kod'))
        text = self.text()
        self.assertIn('Ajanlar 1 iş kaydı bıraktı. Bu kayıtta notların kaynak gösterilmedi.', text)
        self.assertIn('ajanlara kendiliğinden 1 farklı not gösterdi.', text)
        self.assertNotIn('işe yara', text)
        self.assertNotIn('Gösterilen başlık', text)
        db = usage.sqlite3.connect(self.state / usage.DATABASE)
        with db:
            db.execute("UPDATE notes SET recent = '[null]'")
        db.close()
        self.assertNotIn('not gösterdi', self.text())
        (self.state / usage.DATABASE).write_bytes(b'broken')
        self.assertNotIn('not gösterdi', self.text())

    def test_counts_every_receipt_of_the_week_and_names_its_news(self):
        for name in 'abcd':
            self.write(f'notes/{name}.md', f'# Not {name}\n')
        self.write('notes/k.md', f'---\nkind: decision\ndate: {self.today}\n---\n# Salı yayımla\n')
        self.write('notes/k2.md', '---\nkind: decision\ndate: 2000-01-01\n---\n# Eski karar\n')
        self.write('tasks/t.md', '---\nkind: task\ndue_at: 2024-05-03\nstatus: waiting\n---\n# Onay al\n')
        self.write('tasks/u.md', '---\nkind: task\nstatus: active\n---\n# Sonra\n')
        for i in range(101):
            self.receipt(str(i), ['notes/b.md'] + (['notes/c.md'] if i < 2 else []))
        self.receipt('edge', ['notes/a.md', 'notes/a.md'], 6, 'Öğrenilen: Önbelleği boşalt.')
        self.receipt('out', ['notes/d.md'], 7, 'Öğrenilen: Dışarıda.')
        self.assertEqual([(note['title'], note['receipts']) for note in self.week()['most_cited']],
                         [('Not b', 101), ('Not c', 2)])  # once is no ranking
        text = self.text()
        for line in ('Ajanlar 102 iş kaydı bıraktı. Hepsinde notların kaynak gösterildi.', '- Not b (101 iş kaydı)',
                     '- Önbelleği boşalt.', '- Salı yayımla',
                     'Şu an 2 açık görev var, 1 tanesi gecikti. Sıradaki: "Onay al" (son tarih: 03.05.2024).'):
            self.assertIn(line, text)
        for hidden in ('Eski karar', 'Dışarıda', '—', '–'):
            self.assertNotIn(hidden, text)

    def test_a_delivery_after_midnight_belongs_to_the_next_day(self):
        self.write('notes/a.md', '# Akşam\n')
        self.write('notes/b.md', '# Sabah\n')
        self.core.run('sync')
        store = self.core.store()
        notes = {r['source']: r for r in store._records()}
        midnight = datetime.combine(self.today, datetime.min.time())
        for name, at in [('a', midnight - timedelta(seconds=1)), ('b', midnight)]:
            usage.record_injected(self.state, [notes[f'notes/{name}.md']], session='s', turn=name, now=at)
        # The report started yesterday. Another agent's delivery has since landed.
        with store._connect() as db:
            week = recap.collect_week(self.vault, self.state, store, db, recap.source_filter(self.vault, self.state),
                                      self.today - timedelta(days=1))
        self.assertEqual(week['notes_shown'], 1)
        self.assertEqual(self.week()['notes_shown'], 2)

    def test_a_note_made_private_takes_its_receipt_with_it(self):
        self.write('notes/a.md', '# Terapi\n')
        self.receipt('a', ['notes/a.md'], summary='Terapi günü değişti.\nÖğrenilen: Terapi salı.')
        self.assertIn('Terapi', self.text())
        self.write('notes/a.md', '---\nvisibility: private\n---\n# Terapi\n')
        text = self.text()
        self.assertNotIn('Terapi', text)
        self.assertIn('1 kayıt sayılmadı', text)

    def test_a_conflicting_receipt_cannot_repeat_the_old_lesson(self):
        self.write('notes/a.md', '# Bülten\n')
        self.receipt('ortak', ['notes/a.md'], summary='Öğrenilen: Salı yayımla.')
        self.assertEqual(self.week()['learned'], ['Salı yayımla.'])
        # Another device synced a different outcome under the same event id.
        self.receipt('ortak', ['notes/a.md'], summary='Öğrenilen: Cuma yayımla.')
        self.assertEqual(self.core.run('sync', '--full')['status'], 'conflict')
        with self.assertRaisesRegex(web.WebError, 'sync'):
            self.week()

    def test_the_session_card_is_no_note_of_the_week(self):
        card = '🔮 850-Companion/Last-Session.md'
        self.write(card, '# Son oturum\n')
        self.write('🔮 850-Companion/Threads.md', '# Konular\n')
        self.receipt('a', [card])
        self.assertIn('Bu kayıtta notların kaynak gösterildi.', self.text())  # still a source of the work
        self.receipt('b', [card])  # a single citation never qualifies for the ranking
        week = self.week()
        self.assertEqual(week['receipts_citing_a_note'], 2)
        self.assertEqual(week['most_cited'], [])

    def test_a_replaced_note_still_was_a_source_and_only_real_decisions_are_named(self):
        self.write('notes/a.md', '# A\n')
        self.write('notes/b.md', '---\nsupersedes: notes/a.md\n---\n# B\n')
        for name in 'xy':
            self.receipt(name, ['notes/a.md'])
        for status in ('active', 'rejected', 'draft', 'Taslak', 'proposed', 'iptal', 'archived'):
            self.write(f'notes/k-{status}.md', f'---\nkind: decision\nstatus: {status}\ndate: {self.today}\n---\n# Karar {status}\n')
        week = self.week()
        self.assertEqual((week['receipts_citing_a_note'], week['most_cited']), (2, []))
        self.assertEqual(week['decisions'], ['Karar active'])


if __name__ == '__main__':
    unittest.main()
