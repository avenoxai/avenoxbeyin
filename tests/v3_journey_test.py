"""#971. Monthly counts and optional publication for journey."""
from contextlib import closing
from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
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
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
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
    def test_each_reference_is_checked_once_and_a_private_one_withholds_its_receipt(self):
        shared = ['notes/alpha.md', 'notes/beta.md']

        checked = mock.Mock()

        def counting_filter(*args, **kwargs):
            checked.side_effect = recap.source_filter(*args, **kwargs)
            return checked

        for name in shared:
            self.write(name, '---\ntrusted: true\ncreated: 2026-10-05\n---\nNot.\n')
        private = 'notes/secret-item.md'
        self.write(private, '---\nvisibility: private\ncreated: 2026-10-06\n---\nNot.\n')
        for number in range(5):
            self.receipt(f'ev-{number}', shared, '2026-10-12T10:00:00Z')
        self.receipt('ev-priv', [private], '2026-10-12T10:00:00Z')
        self.output('sync')
        store = MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(store.close)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, \
                mock.patch.object(journey, 'source_filter', counting_filter):
            # One receipt predates tracking the visibility of its references.
            db.execute('DELETE FROM receipt_ref_origins WHERE digest=?', (hashlib.sha256(b'ev-0').hexdigest(),))
            result = journey.collect_journey(self.vault, self.state, store, db, today=date(2026, 10, 20))
        self.assertEqual((result['totals']['receipts'], result['totals']['notes']), (5, 2))
        asked = [c.args[0] for c in checked.call_args_list if c.kwargs.get('reference')]
        self.assertCountEqual(asked, shared)

    def test_two_months_of_notes_threads_and_receipts_without_writing(self):
        self.write('notes/ilk-not.md', '---\ncreated_at: 2026-08-10\n---\n# İlk Not\n\nAğustos öğrenimi.\n')
        self.write('knowledge/concepts/ikinci-kavram.md',
                   '---\ncreated: 2026-09-12\n---\n# İkinci Kavram\n\nEylül kavram notu.\n')
        self.threads.write_text('# Threads\n\n## Active Threads\n### Açık konu\n**Status:** active\n\n'
                                '## 🔒 Closed Threads\n### Eski konu\n- Tamamlandı: 2026-09-20\n', encoding='utf-8')
        self.receipt('ev-aug', ['notes/ilk-not.md'], '2026-08-15T12:00:00Z')
        self.receipt('ev-sep', ['knowledge/concepts/ikinci-kavram.md'], '2026-09-25T12:00:00Z')
        before = snapshot(self.vault)
        payload = self.run_json('journey', '--json')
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
        self.assertEqual((payload['months'], payload['totals']['total']), ([], 0))
        undated = payload['omitted']['undated']  # the starter template Kisi.md is the fourth note
        self.assertEqual((undated['notes'], undated['closed_threads'], undated['receipts'], undated['total']),
                         (4, 1, 1, 6))
        # `date +%FT%T%z` and Templater's ZZ write the ISO 8601 basic offset.
        for name, offset in (('temel', '+0300'), ('gecersiz', '+2500')):
            self.write(f'notes/{name}-ofset.md', f'---\ncreated: 2026-08-10T12:00:00{offset}\n---\n# Ofset\n\nNot.\n')
        payload = self.run_json('journey', '--json')
        self.assertEqual([(row['month'], row['notes']) for row in payload['months']], [('2026-08', 1)])
        self.assertFalse((self.vault / 'knowledge/v3/journey.md').exists())

    def test_single_digit_day_first_fields_keep_the_written_month(self):
        self.write('notes/plan.md', '---\ncreated: 5.4.2026\nmodified: 2026-11-05\nproject: Atlas\n---\nPlan.\n')
        for name, value in (('sent', '8/06/2026'), ('paid', '19-7-2026'), ('invalid', '31.2.2026'),
                            ('mixed', '1/2-2026'), ('version', '1.2.2026.5')):
            self.write(f'tasks/{name}.md', f'---\nkind: task\nstatus: done\ncompleted_at: {value}\n---\nİş.\n')
        result = self.run_json('journey', '--details')
        for field, expected in (('notes', {'2026-04': 1}), ('completed_tasks', {'2026-06': 1, '2026-07': 1})):
            with self.subTest(field=field):
                self.assertEqual(self.months(result, field), expected)
        self.assertEqual(result['omitted']['undated']['completed_tasks'], 3)
        self.assertEqual([row['date'] for row in result['details']['first_observed'] if row['name'] == 'Atlas'],
                         ['2026-04-05'])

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
            '## 2026-09-22 — 2026-10-05 için hazırlık\nİkinci gözlem.\n\n'
            '## 21/09/2026\nÜçüncü.\n\n## 20-09-2026 Pazar\nDördüncü.\n\n## 19.09.2026\nBeşinci.\n\n'
            '## 18/09-2026 ve 917/09/2026\nTarih değil.\n', encoding='utf-8')
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n### Hala süren\n**Status:** active (2026-09-01)\n\n'
            '### Kapanan aktif bölüm\n**Status:** kapalı (2026-08-29)\n\n'
            '## Closed Threads\n- **Madde kapanış** (12 Ekim 2026): Tamamlandı.\n', encoding='utf-8')
        payload = self.run_json('journey', '--json')
        completed = {month: 1 for _, _, month, counted in cases if counted}
        self.assertEqual(self.months(payload, 'completed_tasks'), completed)
        self.assertEqual(self.months(payload, 'journal_entries'), {'2026-08': 1, '2026-09': 4})
        self.assertEqual(payload['omitted']['undated']['journal_entries'], 1)
        self.assertEqual(self.months(payload, 'closed_threads'), {'2026-08': 1, '2026-10': 1})
        self.assertEqual(payload['totals']['notes'], 0)

    def test_single_digit_dotted_and_nfd_thread_dates_are_counted(self):
        self.threads.with_name('Journal.md').write_text(
            '# Journal\n\n## 5.4.2026\nNisan bir.\n\n## 12.4.2026\nNisan iki.\n\n'
            '## 5.05.2026\nMayıs.\n\n## 3.1.12.2026 Sürüm notu\nTarih değil.\n', encoding='utf-8')
        subat_nfd = unicodedata.normalize('NFD', '12 Şubat 2026')
        agustos_nfd = unicodedata.normalize('NFD', '5 Ağustos 2026')
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n'
            '### Konu A\nOpened: 5.4.2026\n**Status:** active\n\n'
            f'### Konu B\n**Status:** kapalı ({subat_nfd})\n\n'
            '## Closed Threads\n'
            f'- **Konu D** ({agustos_nfd}): Tamamlandı.\n\n'
            '### Konu C\n- Tamamlandı: 12.4.2026\n', encoding='utf-8')
        payload = self.run_json('journey', '--details')
        self.assertEqual(self.months(payload, 'journal_entries'), {'2026-04': 2, '2026-05': 1})
        self.assertEqual(payload['omitted']['undated']['journal_entries'], 1)
        self.assertEqual(self.months(payload, 'closed_threads'), {'2026-02': 1, '2026-04': 1, '2026-08': 1})
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 0)
        self.assertEqual(payload['opened_threads'], {'2026-04': 1})

    def test_zero_padded_version_components_are_not_journal_dates(self):
        self.threads.with_name('Journal.md').write_text(
            '# Journal\n## 3.01.12.2026 sürüm notu\n## 02.03.2026.7 sürüm notu\n'
            '## 3.04.05.2026 yayımlandı (2026-06-21)\n## 07.08.2026. Gözlem\n', encoding='utf-8')
        payload = self.run_json('journey', '--json')
        self.assertEqual(self.months(payload, 'journal_entries'), {'2026-06': 1, '2026-08': 1})
        self.assertEqual(payload['omitted']['undated']['journal_entries'], 2)

    def test_active_thread_status_handles_negation_and_decomposed_turkish(self):
        resolved = unicodedata.normalize('NFD', 'Çözüldü')
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n'
            '### Taslak\nDurum: Tamam değil\n'
            '### Hazırlık\nStatus: done_later\n'
            '### İnceleme\n**Durum:** Kapalı DEĞİL\nKapanış tarihi: 2026-04-01\n'
            f'### Onarım\n**Durum:** ✅ {resolved} (2026-05-02)\n'
            '### Başvuru\nDurum: Tamam\n', encoding='utf-8')
        payload = self.run_json('journey', '--json')
        self.assertEqual(self.months(payload, 'closed_threads'), {'2026-05': 1})
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 1)

    def test_a_space_before_the_colon_does_not_hide_the_opening_date(self):
        self.threads.write_text(
            '# Threads\n\n## Active Threads\n### Konu\n**Opened:** 2026-03-03\n\n'
            '### Başka konu\n**Opened :** 2026-03-04\n\n## Closed Threads\n', encoding='utf-8')
        self.assertEqual(self.run_json('journey', '--details')['opened_threads'], {'2026-03': 2})

    def test_dividers_and_comments_in_the_closed_section_are_not_threads(self):
        dividers = ('  <!-- not -->', '<!-- not -->', '  <!--\n  iki satır\n  -->', '  ---')
        topics = ''.join(f'- Konu {i}\n{inside}\n  **Status:** ✅ Closed: 2026-10-14\n' for i, inside in enumerate(dividers))
        self.threads.write_text(
            '# Threads\n\n## Closed Threads\n\n<!-- Biten konular buraya. -->\n'
            '<!--\n- Örnek konu\n  **Status:** Closed: 2026-09-01\n-->\n\n'
            + topics + '\n---\n\n* * *\n___\n\n'
            '- Tarihsiz konu <!-- not -->\n', encoding='utf-8')
        payload = self.run_json('journey', '--json')
        self.assertEqual(self.months(payload, 'closed_threads'), {'2026-10': 4})
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 1)

    def test_a_fence_behind_a_line_separator_hides_no_closed_topic_and_no_entry(self):
        self.threads.write_text('# Threads\n\n## Active Threads\n### Pompa\n- vana\u2028```\n\n## Closed Threads\n'
                                '### Kira\n**Status:** closed (2026-08-29)\n', encoding='utf-8')
        self.threads.with_name('Journal.md').write_text('# Journal\n\n## 2026-08-01\nNot\u2028```\n\n## 2026-08-02\nİki.\n',
                                                        encoding='utf-8')
        payload = self.run_json('journey', '--json')
        self.assertEqual(self.months(payload, 'closed_threads'), {'2026-08': 1})
        self.assertEqual(self.months(payload, 'journal_entries'), {'2026-08': 2})

    def test_personal_daily_notes_count_but_a_receipt_index_never_does(self):
        def counts():
            self.output('sync')
            result = self.run_json('journey')
            return result['totals']['notes'], result['omitted']['undated']['notes'], result['totals']['receipts']

        self.output('preferences', '--daily-layout', 'flat')
        dated, undated, receipts = counts()
        self.write('daily/2026-08-10.md', '---\ncreated: 2026-08-10\n---\nAğustos günlüğü.\n')
        self.write('daily/2026-08-11.md', 'Tarih alanı olmayan günlük.\n')
        self.receipt('gunluk-1', ['daily/2026-08-10.md'], '2026-09-12T10:00:00+00:00')
        expected = dated + 1, undated + 1, receipts + 1
        self.assertEqual(counts(), expected)
        view = 'daily/2026-09-12.md'
        self.assertIn('receipt-index', (self.vault / view).read_text(encoding='utf-8'))
        self.write(view, '---\ncreated: 2026-09-12\n---\nElle değişti.\n')
        self.assertEqual(counts(), expected)

    # #1039. The status field and completion date win over other dates.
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
        for month in ('2025-03', '2025-08'):
            self.assertIn(month, human)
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
            self.addCleanup(store.close)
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

    def test_journey_guards_archive_junctions_private_threads_and_lowercase_archive(self):
        # 1. Lowercase archive/ inside companion directory is structural, not a user note.
        self.write('🔮 850-Companion/archive/old-note.md', '---\ncreated: 2026-08-10\n---\nEski.\n')
        self.assertTrue(journey._is_companion_structural(
            '🔮 850-Companion/archive/old-note.md', {'🔮 850-Companion'}))
        self.output('sync')
        self.assertEqual(self.run_json('journey', '--json')['totals']['notes'], 0)

        # 2. NTFS junction on Arşiv/ must not be traversed for archived_threads.
        arch_dir = self.threads.parent / 'Arşiv'
        arch_dir.mkdir(parents=True, exist_ok=True)
        (arch_dir / 'Threads-2026-10.md').write_text('### Eski\n', encoding='utf-8')
        real_lstat = Path.lstat

        def fake_lstat(path, *args, **kwargs):
            info = real_lstat(path, *args, **kwargs)
            if path == arch_dir:
                return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0xA0000003)
            return info

        store = MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(store.close)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            with mock.patch.object(Path, 'lstat', fake_lstat):
                junction_result = journey.collect_journey(
                    self.vault, self.state, store, db, today=date(2026, 10, 20))
            self.assertFalse(junction_result['omitted']['archived_threads'])

            # 3. Private Threads.md must not leak archived_threads from a real Arşiv/.
            self.threads.write_text('---\nvisibility: private\n---\n# Threads\n', encoding='utf-8')
            private_result = journey.collect_journey(
                self.vault, self.state, store, db, today=date(2026, 10, 20))
            self.assertFalse(private_result['omitted']['archived_threads'])

        # 4. Real symlinked Arşiv/ pointing outside vault must not be traversed either.
        (arch_dir / 'Threads-2026-10.md').unlink()
        arch_dir.rmdir()
        outside = self.root / 'outside-archive'
        outside.mkdir()
        (outside / 'Threads-2026-10.md').write_text('### Outside\n', encoding='utf-8')
        self.threads.write_text('# Threads\n', encoding='utf-8')
        try:
            arch_dir.symlink_to(outside, target_is_directory=True)
        except OSError:
            return
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            symlink_result = journey.collect_journey(
                self.vault, self.state, store, db, today=date(2026, 10, 20))
        self.assertFalse(symlink_result['omitted']['archived_threads'])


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

    def test_details_mask_secrets_when_secret_filter_is_on_and_fail_closed(self):
        from beyin_v3_sync import SyncEngine
        ghp = 'ghp_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'
        aws = 'AKIA' + 'IOSFODNN7EXAMPLE'
        custom = 'ZIRKON-GIZLI-CANARY'
        rule_line = f'- Her zaman {aws} ve {custom} kontrol et.'
        self.write('knowledge/concepts/tokenli.md',
                   f'---\ncreated: 2026-04-01\nproject: proje-{custom}\ntags: [etiket-{ghp}, normal-etiket]\n---\n'
                   f'# Not {ghp} {custom}\n')
        self.write('knowledge/concepts/temiz.md',
                   '---\ncreated: 2026-04-02\nproject: atolye\ntags: [hidrolik]\n---\n# Temiz Kavram\n')
        kurallar = '🔮 850-Companion/Kurallar.md'
        self.write(kurallar, f'# Kurallar\n\n{rule_line}\n')
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        snap = engine.note_read(kurallar)
        engine.note_edit({'source': kurallar, 'expected_sha256': snap['sha256'],
                          'edits': [{'old': rule_line, 'new': rule_line + '\n' + rule_line}]})

        # Negative control: with secret_filter off (default), text stays unchanged.
        unfiltered = self.run_json('journey', '--details')
        self.assertIn(ghp, json.dumps(unfiltered['details']))
        self.assertIn(aws, json.dumps(unfiltered['details']))
        self.assertIn(custom, json.dumps(unfiltered['details']))

        self.write('.beyin-preferences.json', json.dumps({'secret_filter': True}))
        (self.state / 'secret-patterns.txt').write_text(f'{custom}\n', encoding='utf-8')
        filtered = self.run_json('journey', '--details')
        human = self.output('journey', '--details', '--human')
        for text in (json.dumps(filtered, ensure_ascii=False), human):
            for secret in (ghp, aws, custom):
                self.assertNotIn(secret, text)
            self.assertIn('[REDACTED]', text)
            self.assertIn('Temiz Kavram', text)
            self.assertIn('atolye', text)
            self.assertIn('hidrolik', text)
        self.assertEqual(len(filtered['details']['last_observed_rule_repeats']), 1)
        self.assertIn('[REDACTED]', filtered['details']['last_observed_rule_repeats'][0]['line'])

        # Damaged preferences fail closed (mask secrets rather than leaking).
        self.write('.beyin-preferences.json', '{broken')
        damaged_pref = self.run_json('journey', '--details')
        for secret in (ghp, aws, custom):
            self.assertNotIn(secret, json.dumps(damaged_pref, ensure_ascii=False))

        # Damaged secret-patterns.txt fails closed (exits non-zero, never echoes secrets).
        self.write('.beyin-preferences.json', json.dumps({'secret_filter': True}))
        (self.state / 'secret-patterns.txt').write_bytes(b'\xff\xfe')
        failed = beyin_here(self.vault, self.env, 'journey', '--details')
        self.assertNotEqual(failed.returncode, 0)
        for secret in (ghp, aws, custom):
            self.assertNotIn(secret, failed.stdout.decode('utf-8', errors='replace'))


class CollectTest(unittest.TestCase):
    def test_companion_pages_are_structural_in_either_unicode_form(self):
        for folder_form, form in (('NFC', 'NFC'), ('NFC', 'NFD'), ('NFD', 'NFC')):
            for name, structural in (('Arşiv/eski-oturum.md', True), ('Last-Session.md', True),
                                     ('projeler/not.md', False)):
                with self.subTest(folder=folder_form, form=form, name=name):
                    folders = {unicodedata.normalize(folder_form, 'kasa-Şule')}
                    source = unicodedata.normalize(form, 'kasa-Şule/' + name)
                    self.assertEqual(journey._is_companion_structural(source, folders), structural)

    def test_version_checks_only_apply_to_dotted_dates_inside_text(self):
        for version in ('09.01.2141', '01.02.2026.5', '3.01.12.2026'):
            with self.subTest(version=version):
                self.assertIsNone(journey._first_inline_date(version))
        # An explicit field is unambiguous. Other inline separators keep their year range.
        self.assertEqual(journey._closing_date('09.01.2141'), date(2141, 1, 9))
        for text in ('Plan 09/01/2141', 'Plan 09-01-2141'):
            self.assertEqual(journey._first_inline_date(text), date(2141, 1, 9))

    def test_single_digit_dotted_dates_and_nfd_month_names_parse(self):
        self.assertEqual(journey._first_inline_date('5.4.2026'), date(2026, 4, 5))
        self.assertEqual(journey._first_inline_date('12.4.2026'), date(2026, 4, 12))
        self.assertEqual(journey._first_inline_date('5.04.2026'), date(2026, 4, 5))
        for version in ('9.1.2141', '1.2.2026.5', '3.1.12.2026'):
            with self.subTest(version=version):
                self.assertIsNone(journey._first_inline_date(version))
        self.assertEqual(journey._closing_date('5.4.2026'), date(2026, 4, 5))
        self.assertEqual(journey._closing_date('(12.4.2026)'), date(2026, 4, 12))
        for text, expected in (
            ('12 Şubat 2026', date(2026, 2, 12)),
            ('(5 Ağustos 2026)', date(2026, 8, 5)),
            ('3 Eylül 2026', date(2026, 9, 3)),
        ):
            with self.subTest(text=text):
                self.assertEqual(journey._closing_date(unicodedata.normalize('NFD', text)), expected)


if __name__ == '__main__':
    unittest.main()
