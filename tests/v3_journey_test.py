"""Read-only monthly counts for `journey` and `journey --human` (#971).

Synthetic fixtures only.
"""
from contextlib import closing
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3 import MemoryStore
import beyin_v3_journey as journey
import beyin_v3_recap as recap
from v3_in_process import beyin_here, install_here
from v3_package_helpers import ScratchDirectory, isolated_env, run_python, snapshot

CLI = ROOT / 'scripts/beyin_v3.py'


class JourneyCase(unittest.TestCase):
    """An installed vault; `run` answers with the JSON of one installed command."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-journey-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        installed = install_here(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.threads = self.vault / '🔮 850-Companion/Threads.md'

    def output(self, *args):
        done = beyin_here(self.vault, self.env, *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode('utf-8')

    def run_json(self, *args):
        return json.loads(self.output(*args))

    def months(self, payload, field):
        """The months with a count in this field."""
        return {row['month']: row[field] for row in payload['months'] if row[field]}

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def receipt(self, event_id, refs, created_at, *, visibility='internal'):
        metadata = {'kind': 'receipt', 'event_id': event_id, 'harness': 'codex', 'refs': refs, 'visibility': visibility}
        if created_at is not None:
            metadata['created_at'] = created_at
        return self.write('receipts/' + hashlib.sha256(event_id.encode()).hexdigest() + '.md',
                          '---\n' + json.dumps(metadata, indent=2) + '\n---\nKayıt ' + event_id + '\n')


class CountsTest(JourneyCase):
    def test_two_months_of_notes_threads_and_receipts_without_writing(self):
        self.write('notes/ilk-not.md', '---\ncreated_at: 2026-08-10\n---\n# İlk Not\n\nAğustos öğrenimi.\n')
        self.write('knowledge/concepts/ikinci-kavram.md',
                   '---\ncreated: 2026-09-12\n---\n# İkinci Kavram\n\nEylül kavram notu.\n')
        self.threads.write_text('# Threads\n\n## Active Threads\n### Açık konu\n**Status:** active\n\n'
                                '## Closed Threads\n### Eski konu\n- Tamamlandı: 2026-09-20\n', encoding='utf-8')
        self.receipt('ev-aug', ['notes/ilk-not.md'], '2026-08-15T12:00:00Z')
        self.receipt('ev-sep', ['knowledge/concepts/ikinci-kavram.md'], '2026-09-25T12:00:00Z')
        before = snapshot(self.vault)
        # The real installed command, once in each form.
        done = run_python(self.vault / 'beyin.py', ['journey', '--json'], self.vault, self.env)
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        payload = json.loads(done.stdout)
        self.assertIs(payload['read_only'], True)
        fields = ('notes', 'knowledge_notes', 'completed_tasks', 'closed_threads', 'journal_entries', 'receipts',
                  'total')
        self.assertEqual(payload['months'], [dict(zip(fields, (1, 0, 0, 0, 0, 1, 2)), month='2026-08'),
                                             dict(zip(fields, (1, 1, 0, 1, 0, 1, 3)), month='2026-09')])
        self.assertEqual(payload['totals'], dict(zip(fields, (2, 1, 0, 1, 0, 2, 5)), months=2))
        done = run_python(self.vault / 'beyin.py', ['journey', '--human'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        for line in ('## Aylık kayıt sayıları', '| 2026-08 | 1 | 0 | 0 | 0 | 0 | 1 | 2 |',
                     '| 2026-09 | 1 | 1 | 0 | 1 | 0 | 1 | 3 |', '| Toplam | 2 | 1 | 0 | 1 | 0 | 2 | 5 |'):
            self.assertIn(line, done.stdout.decode('utf-8'))
        # No journey.md, no daily views.
        self.assertEqual(snapshot(self.vault), before)

    def test_outside_vault_receipt_is_counted_like_recap_counts_it(self):
        """`receipt --evidence none` points at its own file; that is not a second-hand citation."""
        self.output('receipt', '--event-id', 'dis-is', '--summary', 'Dış hizmette inceleme yapıldı.',
                    '--evidence', 'none', '--reason', 'kasa dışı')
        # A receipt that cites another receipt as its source stays out.
        source = 'receipts/' + hashlib.sha256(b'dis-is').hexdigest() + '.md'
        self.receipt('ikinci-el', [source], '2026-08-15T12:00:00Z')
        self.output('sync')
        self.assertEqual(self.run_json('journey', '--json')['totals']['receipts'], 1)

    def test_only_a_verifiable_date_counts(self):
        """Rule history, filesystem times and invalid or template dates are left out and reported."""
        self.write('notes/undated.md', '# Tarihsiz Not\n\nTarih yok.\n')
        self.write('notes/bad-date.md', '---\ncreated: 2026-13-45\n---\nGeçersiz tarih.\n')
        self.write('notes/templater.md', '---\ncreated: "{{TODAY}}"\n---\nŞablon.\n')
        rules = self.threads.with_name('Kurallar.md')
        rules.write_text('---\nupdated_at: 2026-09-10\n---\n# Kurallar\n- İlk kural.\n', encoding='utf-8')
        self.output('sync')  # so that the next edit leaves a snapshot in the event history
        rules.write_text('---\nupdated_at: 2026-09-11\n---\n# Kurallar\n- İlk kural.\n- İkinci kural.\n',
                         encoding='utf-8')
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n```markdown\n## Closed Threads\n- Sahte 2026-09-01\n```\n\n'
            '## Kapanan konular\n(none)\n- Tarihsiz kapanan konu\n', encoding='utf-8')
        self.receipt('legacy-undated', ['notes/undated.md'], None)
        payload = self.run_json('journey', '--json')
        self.assertEqual(payload['months'], [])
        self.assertEqual(payload['totals']['total'], 0)
        undated = payload['omitted']['undated']  # the starter template Kisi.md is the fourth note
        self.assertEqual((undated['notes'], undated['closed_threads'], undated['receipts'], undated['total']),
                         (4, 1, 1, 6))
        # `date +%FT%T%z` and Templater's ZZ write the ISO 8601 basic offset.
        for name, offset in (('temel', '+0300'), ('gecersiz', '+2500')):
            self.write(f'notes/{name}-ofset.md', f'---\ncreated: 2026-08-10T12:00:00{offset}\n---\n# Ofset\n\nNot.\n')
        payload = self.run_json('journey', '--json')
        self.assertEqual([(row['month'], row['notes']) for row in payload['months']], [('2026-08', 1)])
        self.assertFalse((self.vault / 'knowledge/v3/journey.md').exists())

    def test_completed_tasks_journal_and_thread_variants(self):
        # One month per status, so each status is checked on its own.
        cases = (('emoji', 'done ✅', '2026-06', 1), ('kapali', 'kapalı', '2026-07', 1),
                 ('iptal', 'iptal', '2026-05', 0), ('cozuldu', 'Çözüldü', '2026-04', 1),
                 ('done', 'done', '2026-09', 1), ('cancelled', 'cancelled', '2026-03', 0),
                 ('open', 'active', '2026-02', 0))
        for name, status, month, _ in cases:
            self.write(f'tasks/{name}.md', f'---\nid: t-{name}\nkind: task\nstatus: {status}\ncreated_at: 2025-07-01\n'
                                           f'completed_at: {month}-18\n---\nGövde.\n')
        self.threads.with_name('Journal.md').write_text(
            '# Journal\n\n## {{TODAY}}\nŞablon başlık sayılmaz.\n\n'
            '## 2026-08-14 — 2026-07-01 toplantısının sonucu\nİlk gözlem.\n\n'
            '```markdown\n## 2026-07-01\nKod bloğu içi sayılmaz.\n```\n\n'
            '## 2026-09-22 — 2026-10-05 için hazırlık\nİkinci gözlem.\n', encoding='utf-8')
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n### Hala süren\n**Status:** active (2026-09-01)\n\n'
            '### Kapanan aktif bölüm\n**Status:** kapalı (2026-08-29)\n\n'
            '## Closed Threads\n- **Madde kapanış** (12 Ekim 2026): Tamamlandı.\n', encoding='utf-8')
        payload = self.run_json('journey', '--json', '--months', '12')
        completed = {month: 1 for _, _, month, counted in cases if counted}
        self.assertEqual(self.months(payload, 'completed_tasks'), completed)
        self.assertEqual(self.months(payload, 'journal_entries'), {'2026-08': 1, '2026-09': 1})
        self.assertEqual(self.months(payload, 'closed_threads'), {'2026-08': 1, '2026-10': 1})
        self.assertEqual(payload['totals']['notes'], 0)

    def test_dividers_and_comments_in_the_closed_section_are_not_threads(self):
        self.threads.write_text(
            '# Threads\n\n## Closed Threads\n\n<!-- Biten konular buraya. -->\n'
            '<!--\n- Örnek konu\n  **Status:** Closed: 2026-09-01\n-->\n\n'
            '- Konu bir\n  **Status:** ✅ Closed: 2026-10-14\n\n---\n\n* * *\n___\n\n'
            '- Tarihsiz konu <!-- not -->\n', encoding='utf-8')
        payload = self.run_json('journey', '--json')
        self.assertEqual(self.months(payload, 'closed_threads'), {'2026-10': 1})
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 1)

    def test_a_thread_or_task_counts_only_on_its_own_completion_date(self):
        # A status in the body is an example; a done task without a completion date is undated.
        self.write('tasks/active-with-body-example.md',
                   '---\nid: t-active-ex\nkind: task\nstatus: active\ncreated_at: 2025-04-10\n---\n'
                   'Örnek gövde satırı:\nstatus: done\ncompleted_at: 2025-04-12\n')
        self.write('tasks/done-without-completion-date.md',
                   '---\nid: t-done-nodate\nkind: task\nstatus: done\ncreated_at: 2025-05-01\n'
                   'updated_at: 2025-06-10\n---\nTamamlanma tarihi alanı yok.\n')
        self.write('tasks/done-with-completed-at.md',
                   '---\nid: t-done-ok\nkind: task\nstatus: done\ncreated_at: 2025-05-02\ncompleted_at: 2025-08-20\n'
                   'updated_at: 2025-09-01\n---\nTamamlandı.\n')
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n'
            '### Aktif bölümden kapanan iki tarihli\n'
            '**Status:** closed (15 Mart 2025)\n'
            'Açıklama: 30 Kasım 2027 takip denetimi yapılacak.\n\n'
            '### Thread: Şablon biçimiyle kapanan\n**Status:** ✅ Closed: 2026-10-14\n\n'
            '### Thread: Hâlâ açık\n**Status:** 🟢 Active: created 2026-09-01\n\n'
            '## Closed Threads\n'
            '### İki tarihli kapanan konu\n'
            '**Status:** kapalı (15 Mart 2025)\n'
            'Açıklama: 30 Kasım 2027 tarihli takip denetimi yazıldı.\n\n'
            '### Açık kapanış tarihi olmayan kapanan konu\n'
            '**Status:** closed\n'
            'Açıklama: 30 Kasım 2027 tarihli takip denetimi planlandı; önceki tur tamamlandı: 30 Kasım 2027.\n'
            '30 Kasım 2027: Kapalı denetim notu.\n'
            '### Follow-up audit\nStatus: closed (follow-up audit scheduled for 2027-11-30)\n'
            '### Separate milestone\nPrevious milestone completed: 2027-11-30\n\n'
            '### Thread: Kapalı bölümde\n**Status:** ✅ Closed: 2026-11-02\n\n'
            '### Thread: Türkçe durum\n**Durum:** 🔴 Kapandı — 2026-11-20\n\n'
            '### Thread: Başka bir tarihten söz eden\n**Status:** ✅ Closed: follow-up 2027-11-30\n', encoding='utf-8')
        payload = self.run_json('journey', '--json')
        self.assertEqual([row['month'] for row in payload['months']], ['2025-03', '2025-08', '2026-10', '2026-11'])
        self.assertEqual(self.months(payload, 'closed_threads'), {'2025-03': 2, '2026-10': 1, '2026-11': 2})
        self.assertEqual(self.months(payload, 'completed_tasks'), {'2025-08': 1})
        self.assertEqual((payload['totals']['closed_threads'], payload['totals']['completed_tasks']), (5, 1))
        undated = payload['omitted']['undated']
        self.assertEqual((undated['closed_threads'], undated['completed_tasks']), (4, 1))
        human = self.output('journey', '--human')
        self.assertIn('| 2025-03 | 0 | 0 | 0 | 2 | 0 | 0 | 2 |', human)
        self.assertIn('| 2025-08 | 0 | 0 | 1 | 0 | 0 | 0 | 1 |', human)
        self.assertNotIn('2027-11', human)
        self.assertIn('aylık sayıma dahil edilmedi', human)

    def test_privacy_exclusions_missing_receipts_and_months_window(self):
        for name, front in (('notes/public-sep', 'created: 2026-09-05'), ('notes/public-nov', 'created: 2026-11-05'),
                            ('notes/private-nov', 'visibility: private\ncreated: 2026-11-06'),
                            ('notes/alias-gizli', 'gizli: true\ncreated: 2026-11-06'),
                            ('notes/untrusted-nov', 'trust: untrusted\ncreated: 2026-11-06'),
                            ('excluded-dir/ignored', 'created: 2026-11-06')):
            self.write(name + '.md', f'---\n{front}\n---\nNot.\n')
        self.output('preferences', '--index-exclude-dir', 'excluded-dir')
        self.receipt('r-priv', ['notes/public-nov.md'], '2026-11-10T12:00:00Z', visibility='private')
        gone = self.receipt('r-gone', ['notes/public-nov.md'], '2026-11-11T12:00:00Z')
        self.receipt('r-ok', ['notes/public-nov.md'], '2026-11-12T12:00:00Z')
        self.output('sync')  # indexes r-gone before its file goes
        gone.unlink()
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            store = MemoryStore(self.state, self.vault, read_only=True)
            bounded = journey.collect_journey(self.vault, self.state, store, db, months=2, today=date(2026, 11, 30))
        self.assertEqual(bounded['window'], {'months': 2, 'from': '2026-10', 'through': '2026-11'})
        options = ['--vault', self.vault, '--state', self.state]
        done = run_python(CLI, [*options, '--json', 'journey', '--human'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        data = json.loads(done.stdout)
        for result, months in ((bounded, ['2026-11']), (data, ['2026-09', '2026-11'])):
            self.assertEqual([row['month'] for row in result['months']], months)
            self.assertEqual((result['months'][-1]['notes'], result['months'][-1]['receipts']), (1, 1))
            self.assertEqual(result['omitted']['missing_receipt_sources'], 1)
        # A receipt about a hidden or missing source contributes neither a row nor an omission signal.
        self.receipt('about-private', ['notes/private-nov.md'], '2027-01-01T12:00:00Z')
        self.receipt('about-missing', ['notes/missing.md'], '2027-01-01T12:00:00Z')
        self.assertEqual(self.run_json('journey', '--json'), data)
        self.assertNotEqual(beyin_here(self.vault, self.env, 'journey', '--months', '0').returncode, 0)
        # A stream that takes only ASCII gets the page without its accents.
        done = run_python(CLI, [*options, 'journey', '--human'], self.vault,
                          dict(self.env, PYTHONIOENCODING='ascii:strict'))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Aylik kayit sayilari', done.stdout.decode('ascii'))
        self.assertIn('2026-09', done.stdout.decode('ascii'))


class PublicationTest(JourneyCase):
    def publish(self, *options):
        return self.run_json('journey', '--write', *options)

    def test_optional_publication_and_live_details(self):
        vault = self.vault
        concept = self.write('knowledge/concepts/learning.md', '---\ncreated: 2026-04-01\nproject: workshop\n'
                             'tags: [hydraulics]\n---\n# PumpTitleCanary\n')
        self.write('knowledge/concepts/secret.md', '---\ncreated: 2020-01-01\nvisibility: private\nproject: workshop\n'
                   'tags: [secret-tag]\n---\n# SecretTitleCanary\n')
        self.threads.write_text('# Threads\n## Active Threads\n### Verified\nOpened: 2026-03-03\n'
                                '### Planned\nFollow-up: 2026-03-22\n', encoding='utf-8')
        self.receipt('first-client', ['knowledge/concepts/learning.md'], '2026-04-03T12:00:00Z')
        shared_moc = vault / 'knowledge/MOC.md'
        shared_moc.write_bytes(b'# Shared map\n')
        before = snapshot(vault)
        result = self.run_json('journey', '--details')
        self.assertEqual(result['opened_threads'], {'2026-03': 1})
        self.assertEqual(snapshot(vault), before)
        details = result['details']
        self.assertEqual([row['title'] for row in details['concepts']], ['PumpTitleCanary'])
        self.assertEqual(sorted((row['name'], row['date']) for row in details['first_observed']),
                         [('codex', '2026-04-03'), ('hydraulics', '2026-04-01'), ('workshop', '2026-04-01')])
        self.assertNotIn('SecretTitleCanary', str(details))
        self.assertNotIn('secret-tag', str(details))

        page, moc = vault / 'knowledge/v3/journey.md', vault / 'knowledge/v3/MOC.md'
        self.assertEqual(self.publish('--details')['publication']['files'],
                         {'knowledge/v3/journey.md': 'created', 'knowledge/v3/MOC.md': 'created'})
        for path in (page, moc):
            data = path.read_text(encoding='utf-8')
            self.assertIn('visibility: private', data)
            self.assertNotIn('Canary', data)
            self.assertNotIn('workshop', data)
        self.assertEqual(shared_moc.read_bytes(), b'# Shared map\n')
        self.assertIn('[[knowledge/v3/journey|', moc.read_text(encoding='utf-8'))
        self.assertIn('2026-04', page.read_text(encoding='utf-8'))
        self.assertEqual(set(self.publish()['publication']['files'].values()), {'unchanged'})
        for query in ('Aylık kayıt sayıları', 'Yolculuk'):
            self.assertTrue(all(r['source'] not in ('knowledge/v3/journey.md', 'knowledge/v3/MOC.md')
                                for r in self.run_json('context', query)['records']))
        concept.write_text(concept.read_text().replace('created:', 'visibility: private\ncreated:'))
        refreshed = self.publish('--details')
        self.assertEqual((refreshed['details']['concepts'], refreshed['details']['first_observed']), ([], []))
        self.assertNotIn('2026-04', page.read_text(encoding='utf-8'))
        for path in (page, moc):
            original = path.read_bytes()
            path.write_bytes(original + b'User annotations\n')
            checkpoint = snapshot(vault)
            self.assertEqual(self.publish()['publication']['status'], 'skipped_user_edit')
            self.assertEqual(snapshot(vault), checkpoint)
            path.write_bytes(original)
        # A CRLF checkout (core.autocrlf) is still our page: left alone while current, updated when not.
        for path in (page, moc):
            path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        checkpoint = snapshot(vault)
        self.assertEqual(set(self.publish()['publication']['files'].values()), {'unchanged'})
        self.assertEqual(snapshot(vault), checkpoint)
        concept.write_text(concept.read_text().replace('visibility: private\n', ''))
        self.assertEqual(self.publish()['publication']['files']['knowledge/v3/journey.md'], 'updated')
        self.assertIn('2026-04', page.read_text(encoding='utf-8'))
        page.write_bytes(page.read_bytes().replace(b'\n', b'\r\n') + b'Elle not\r\n')
        self.assertEqual(self.publish()['publication']['status'], 'skipped_user_edit')

    def test_write_refuses_redirected_page(self):
        folder = self.vault / 'knowledge/v3'
        folder.mkdir(parents=True, exist_ok=True)
        outside = self.root / 'outside.md'
        outside.write_bytes(b'untouched')
        try:
            (folder / 'journey.md').symlink_to(outside)
        except OSError:
            self.skipTest('symlinks unavailable')
        result = beyin_here(self.vault, self.env, 'journey', '--write')
        self.assertNotEqual(result.returncode, 0)
        # The refusal must come from the publication guard, not from an unknown --write option.
        self.assertIn('symlink or junction path rejected', result.stderr.decode('utf-8'))
        self.assertEqual(outside.read_bytes(), b'untouched')
        self.assertFalse((folder / 'MOC.md').exists())

    def test_counts_say_that_topics_moved_to_the_archive_are_left_out(self):
        """companion-compact takes closed topics out of Threads.md; the page must not lose them silently."""
        closed = ''.join(f'### Konu {n}\n**Status:** closed (2026-10-{n + 10})\n{"Ne yapıldığı burada. " * 25}\n\n'
                         for n in range(18))
        self.threads.write_text('# Threads\n\n## Active Threads\n### Sera\n**Next:** Vanayı ölç\n\n'
                                '## Closed Threads\n' + closed, encoding='utf-8')

        def publish():
            result = self.publish()
            page = (self.vault / 'knowledge/v3/journey.md').read_text(encoding='utf-8')
            return (result['totals']['closed_threads'], result['omitted']['archived_threads'],
                    'Arşivde kapanmış konu varsa sayılmaz' in page)

        self.assertEqual(publish(), (18, False, False))
        self.assertTrue(self.run_json('companion-compact')['files']['Threads.md']['archive'])
        count, archived, said = publish()
        self.assertLess(count, 18)
        self.assertEqual((archived, said), (True, True))


class CollectTest(unittest.TestCase):
    """The counting itself, without an installation."""

    def test_a_comment_or_divider_inside_a_closed_thread_does_not_split_it(self):
        for inside in ('  <!-- not -->', '<!-- not -->', '  <!--\n  iki satır\n  -->', '  ---'):
            with self.subTest(inside=inside):
                lines = ['- Konu', *inside.split('\n'), '  **Status:** ✅ Closed: 2026-10-14']
                entries = journey._split_closed_section_entries(lines)
                self.assertEqual(len(entries), 1, entries)
                self.assertIn('2026-10-14', entries[0])

    def add_note(self, vault, db, name, visibility, day):
        path = vault / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f'---\nvisibility: {visibility}\n---\n# Note\n', encoding='utf-8')
        record = {'id': name, 'source': name, 'visibility': visibility, 'trusted': True, 'created': day,
                  'source_sha256': 'a' * 64}
        db.execute('INSERT INTO records VALUES (?, ?)', (name, json.dumps(record)))
        db.execute('INSERT INTO markdown_sources VALUES (?, ?)', (name, name))

    def add_receipt(self, vault, db, ident, refs):
        path = vault / 'receipts' / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
        path.parent.mkdir(exist_ok=True)
        path.write_text('receipt', encoding='utf-8')
        event = {'event_id': ident, 'created_at': '2026-10-12T10:00:00Z', 'summary': 'Did work', 'refs': refs}
        db.execute('INSERT INTO receipts VALUES (?, ?)', (ident, json.dumps(event)))

    def test_each_reference_is_checked_once_and_a_private_one_withholds_its_receipt(self):
        real_filter, asked = recap.source_filter, []
        shared = ['notes/alpha.md', 'notes/beta.md']

        def counting_filter(*args, **kwargs):
            allowed = real_filter(*args, **kwargs)

            def ask(source, *, reference=False):
                if reference:
                    asked.append(source)
                return allowed(source, reference=reference)
            return ask

        with tempfile.TemporaryDirectory() as folder, closing(sqlite3.connect(':memory:')) as db:
            vault = Path(folder)
            for table in ('metadata(key TEXT PRIMARY KEY, value TEXT)', 'records(id TEXT PRIMARY KEY, payload TEXT)',
                          'markdown_sources(id TEXT PRIMARY KEY, source TEXT UNIQUE)',
                          'receipts(id TEXT PRIMARY KEY, payload TEXT)'):
                db.execute('CREATE TABLE ' + table)
            for name in shared:
                self.add_note(vault, db, name, 'internal', '2026-10-05')
            self.add_note(vault, db, 'notes/secret-item.md', 'private', '2026-10-06')
            for number in range(5):
                self.add_receipt(vault, db, f'ev-{number}', shared)
            self.add_receipt(vault, db, 'ev-priv', ['notes/secret-item.md'])
            with mock.patch.object(journey, 'source_filter', counting_filter):
                result = journey.collect_journey(vault, None, None, db, today=date(2026, 10, 20))
        self.assertEqual((result['totals']['receipts'], result['totals']['notes']), (5, 2))
        self.assertEqual(sorted(asked), shared)

    def test_companion_pages_are_structural_in_either_unicode_form(self):
        for folder_form, form in (('NFC', 'NFC'), ('NFC', 'NFD'), ('NFD', 'NFC')):
            for name, structural in (('Arşiv/eski-oturum.md', True), ('Last-Session.md', True),
                                     ('projeler/not.md', False)):
                with self.subTest(folder=folder_form, form=form, name=name):
                    folders = {unicodedata.normalize(folder_form, 'kasa-Şule')}
                    source = unicodedata.normalize(form, 'kasa-Şule/' + name)
                    self.assertEqual(journey._is_companion_structural(source, folders), structural)


if __name__ == '__main__':
    unittest.main()
