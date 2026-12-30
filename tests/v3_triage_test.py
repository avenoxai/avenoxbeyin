"""#288. Tasks, new notes and inbox scans must report errors without leaking the sources."""
from datetime import datetime, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

from v3_package_helpers import ROOT, ScratchDirectory

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3
import beyin_v3_hygiene as hygiene
import beyin_v3_triage as triage
from beyin_v3_projections import is_distilled_note, knowledge_freshness
from beyin_v3_sync import SyncEngine, parse

SPEC = importlib.util.spec_from_file_location('triage_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


class TriageCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='v3-triage-'))).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.now = datetime(2026, 10, 12, 12, 0, 0, tzinfo=timezone.utc).timestamp()

    def note(self, relative, text, days=None, encoding='utf-8'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding=encoding)
        if days is not None:
            os.utime(path, (self.now - days * 86400,) * 2)
        return path

    def exclude(self, *folders):
        (self.state / 'index.json').write_text(json.dumps({'schema': 1, 'excluded_dirs': folders}), encoding='utf-8')

    def tasks(self):
        return triage.scan_stale_tasks(self.vault, self.now, state=self.state)

    def stale_titles(self):
        return sorted(task['title'] for task in self.tasks()['stale_tasks'])

    def digest(self, days=7):
        return triage.scan_knowledge_digest(self.vault, self.now, digest_days=days, state=self.state)

    def digest_titles(self, days=7):
        return sorted(item['title'] for item in self.digest(days)['items'])

    def command(self):
        """(answer, exit code) of the triage command, with every date inside its window."""
        return cli.main(['--vault', str(self.vault), '--state', str(self.state), 'triage', '--stale-days', '0',
                         '--digest-days', '36500'], return_result=True)

    def inbox(self):
        return triage.scan_inbox(self.vault, self.now, self.state)


class FrontmatterTest(TriageCase):
    def test_flat_yaml_values_match_sync_parser(self):
        lines = ['title: C# notları', 'baslik: "Bekir\'in planı" # yorum', "durum: Bekir's plan",
                 'status: done # bitti', 'type:', 'tur: 2 # high']
        text = '---\n' + '\n'.join(lines) + '\n---\nGövde\n'
        expected = {'title': 'C# notları', 'baslik': "Bekir'in planı", 'durum': "Bekir's plan",
                    'status': 'done', 'type': '', 'tur': '2'}
        metadata, _ = parse(text)
        self.assertEqual({key: '' if value is None else str(value) for key, value in metadata.items()}, expected)
        self.assertEqual(triage._front_values(text, tuple(expected), fold_values=False), expected)
        self.assertEqual(hygiene._front_values(text, tuple(expected)),
                         {key: hygiene.fold(value) for key, value in expected.items()})

    def test_frontmatter_reader_never_consumes_unbounded_body(self):
        limit = 1024 * 1024
        check, reads = self, []

        class BoundedReader(io.StringIO):
            def readline(self, size=-1):
                check.assertGreater(size, 0)
                check.assertLessEqual(size, limit + 1)
                value = super().readline(size)
                reads.append(len(value))
                return value
        for separator in ('\n', '\x85', '\u2028', '\u2029', '\v'):
            for visibility in ('private', 'public', 'internal'):
                with self.subTest(separator=separator, visibility=visibility):
                    reads.clear()
                    text = separator.join(('---', 'visibility: ' + visibility, '---', '')) + 'x' * (limit + 100)
                    path = Mock()
                    path.open.return_value = BoundedReader(text)
                    self.assertEqual(triage._scan_front_values(path, ('visibility',)), {'visibility': visibility})
                    self.assertLessEqual(sum(reads), limit + 1)

    def test_timestamp_respects_explicit_offset(self):
        # The last two: ISO 8601 basic offset, as `date +%FT%T%z` and Templater's ZZ token write it.
        for value in ('2026-10-12T15:00:00+03:00', '2026-10-12T12:00:00Z', '2026-10-12T15:00:00+0300',
                      '2026-10-12T15:00+0300'):
            self.assertEqual(triage._parse_timestamp(value), self.now, value)

    def test_unsupported_local_timestamps_are_ignored_in_each_date_format(self):
        with patch.object(triage, 'datetime') as dates:
            dates.return_value.timestamp.side_effect = OSError('outside platform range')
            for value in ('1900-01-01', '01.01.1900', '1900/01/01'):
                with self.subTest(value=value):
                    self.assertIsNone(triage._parse_timestamp(value))

    def test_partial_dates_do_not_create_stale_tasks(self):
        for name, value in (('day', '123.01.2026'), ('year', '03/01/20260'),
                            ('iso', '2026-01-017'), ('prefix', 'Tarih: 12026-01-01')):
            self.note(f'tasks/{name}.md', f'---\nstatus: open\nupdated_at: {value}\n---\nGörev.\n')
        report = self.tasks()
        self.assertEqual(report['stale_count'], 0)
        self.assertEqual(report['undated_count'], 4)

    def test_local_dates_of_a_task_and_a_note(self):
        for date in ('5.12.2026', 'Cumartesi 05.12.2026', '05 12 2026', '(05.12.2026)', '05.12.2026',
                     '5/12/2026', '5-12-2026', '2026/12/05', '2026-12-05', '[[2026-12-05]]', '(2026-12-05)', 'Cumartesi 2026-12-05'):
            self.assertEqual(triage._parse_timestamp(date), datetime(2026, 12, 5).timestamp(), date)
        for bad in ('32.12.2026', '12/31/2026', '5.12.26'):
            self.assertIsNone(triage._parse_timestamp(bad), bad)
        for folder in ('tasks', 'knowledge'):
            self.note(f'{folder}/eski.md', '---\nstatus: open\ncreated: 5.1.2026\n---\nMetin.\n', 1)
        self.assertEqual(self.stale_titles(), ['eski'])
        self.assertEqual(self.digest_titles(), [])


class TaskTest(TriageCase):
    def test_sync_conflict_does_not_reopen_a_finished_task(self):
        self.note('tasks/Kira.md', '---\nstatus: done\n---\n# Kira')
        self.note('tasks/Kira.sync-conflict-20261006-ABCDEF7.md', '# Kira')
        self.note('tasks/Fatura.md', '# Fatura')
        report = self.tasks()
        self.assertEqual(report['open_count'], 1)
        self.assertEqual([t['title'] for t in report['undated_tasks']], ['Fatura'])

    def test_age_comes_from_the_frontmatter_and_waiting_tasks_count(self):
        for name, header, title, file_days in (
                ('fresh', 'status: active\nupdated_at: 2026-10-09', 'Taze Gorev', 3),
                ('stale', 'status: open\nupdated_at: 2026-09-17', 'Hareketsiz Gorev', 1),  # e.g. a new checkout
                ('waiting', 'status: waiting\nupdated_at: 2026-09-24', 'Bekleyen Gorev', 1),
                ('undated', 'status: open', 'Tarihsiz Gorev', 1),  # no age is made up from the file time
                ('done', 'status: completed', 'Biten Gorev', 25),
                ('kapandi', 'status: kapandi', 'Kapanan Gorev', 30),
                *((word, f'status: {word}\ndue_at: 2026-09-01', word, 30)
                  for word in ('Yapıldı', 'tamam', 'Kapatıldı', 'complete', 'Finished'))):
            self.note(f'tasks/{name}.md', f'---\n{header}\n---\n# {title}\n- [ ] Is\n', file_days)
        report = self.tasks()
        self.assertEqual((report['open_count'], report['stale_count'], report['undated_count']), (4, 2, 1))
        self.assertEqual([(task['title'], task['age_days']) for task in report['undated_tasks']],
                         [('Tarihsiz Gorev', None)])
        stale = {task['title']: task for task in report['stale_tasks']}
        self.assertEqual(sorted(stale), ['Bekleyen Gorev', 'Hareketsiz Gorev'])
        self.assertEqual(stale['Bekleyen Gorev']['status'], 'waiting')
        self.assertGreaterEqual(stale['Bekleyen Gorev']['age_days'], 17.0)

    def test_stale_task_with_compact_offset_is_dated(self):
        # Without an early offset rejection, 17.09-1260 can be read as a legacy date.
        for seconds_and_offset, age in (('00+0300', 25.1), ('00+03:00', 25.1),
                                        ('00+0360', None), ('00+03:60', None),
                                        ('17.09-1260', None), ('17.09-2460', None)):
            with self.subTest(seconds_and_offset=seconds_and_offset):
                self.note('tasks/old.md', '---\ntitle: Ofsetli Görev\nstatus: open\n'
                                          f'updated_at: 2026-09-17T12:00:{seconds_and_offset}\n---\nİş.\n')
                report = self.tasks()
                self.assertEqual(report['open_count'], 1)
                self.assertEqual((report['stale_count'], report['undated_count']), (0, 1) if age is None else (1, 0))
                self.assertEqual([(task['title'], task['age_days'])
                                  for task in report['stale_tasks'] + report['undated_tasks']],
                                 [('Ofsetli Görev', age)])

    def test_triage_closes_a_task_by_the_core_status_word(self):
        # #761 One task file, two surfaces: triage must call a task closed exactly when the core does.
        statuses = {'t_emoji.md': 'done ✅', 't_emoji_first.md': '✅ Bitti', 't_dated.md': 'Done (2026-09-20)',
                    't_turkish.md': 'Tamamlandı - teslim edildi', 't_plain.md': 'done', 't_active.md': 'active',
                    't_kapali.md': 'kapalı', 't_bitti.md': 'bitti', 't_cozuldu.md': 'cozuldu',
                    't_resolved.md': 'resolved', 't_canceled.md': 'canceled'}
        for name, status in statuses.items():
            self.note(f'tasks/{name}', f'---\ntitle: {name}\nstatus: {status}\nupdated_at: 2026-09-01\n---\nBody\n')
            meta = {'id': name, 'kind': 'task', 'title': 'j_' + name, 'status': status, 'updated_at': '2026-09-01'}
            self.note(f'tasks/j_{name}', '---\n' + json.dumps(meta, ensure_ascii=False) + '\n---\nBody\n')
        self.note('tasks/t_body.md', '# t_body.md\nstatus: Tamamlandı\n')
        long = {'id': 'long', 'kind': 'task', 'status': 'done', 'title': 'long', 'facts': {'note': 'x' * 5000}}
        self.note('tasks/t_long.md', '---\n' + json.dumps(long) + '\n---\nBody\n')
        self.note('tasks/t_bom.md', '\ufeff---\n{"id": "bom", "kind": "task", "status": "done"}\n---\nBody\n')
        self.note('tasks/t_quoted.md',
                  '---\ntitle: t_quoted.md\nstatus: "done #4"\nupdated_at: 2026-09-01\n---\nB\n')
        self.note('tasks/t_nested.md', '---\ntitle: t_nested.md\nstatus: active\nupdated_at: 2026-09-01\n'
                                       'facts:\n  status: Tamamlandı\n---\nBody\n')
        self.assertEqual([name for name, status in statuses.items()
                          if not beyin_v3._is_closed_task({'kind': 'task', 'status': status})], ['t_active.md'])
        self.assertFalse(beyin_v3._is_closed_task({'kind': 'task', 'status': 'Tamam değil'}))
        self.assertEqual(self.stale_titles(), ['j_t_active.md', 't_active.md', 't_nested.md'])
        self.assertEqual(self.tasks()['open_count'], 3)

    def test_retired_tasks_are_not_open_work_and_a_body_status_is_only_a_legacy_fallback(self):
        for name, head, body in (
                ('archived', {'status': 'archived'}, 'Body'),
                ('turkish', {'durum': 'Arşivlendi (2026-09-20)'}, 'Body'),
                ('superseded', {'status': 'superseded'}, 'Body'),
                ('legacy-body', {'status': 'open'}, 'status: Arşivlendi'),
                ('active', {'status': 'active'}, 'status: archived'),
                ('active-done', {'status': 'active'}, 'status: Tamamlandı'),
                ('waiting', {'durum': 'waiting'}, 'status: done'),
                ('legacy-open', {'status': 'open'}, 'status: Tamamlandı'),
                ('structured', {'status': ['x', 'y'], 'durum': 'Kapalı'}, 'pending'),
                ('empty', {'status': [], 'durum': 'Kapalı'}, 'pending'),  # an empty property is an unset one
                ('body', {}, 'status: Tamamlandı'),
                ('body-durum', {}, 'Durum: Tamamlandı'),
                ('body-bold', {}, '**Durum:** ✅ Bitti (24.12.2026)'),
                ('body-month', {}, 'Durum: Tamamlandı (24 Aralık 2026)'),
                ('prose', {}, 'Durum: eski vana hâlâ sızdırıyor'),
                ('prose-month', {}, 'Durum: Bitti sanıldı, fayans 24 Aralık 2026 gelecek'),
                ('sections', {}, '## Banyo\nDurum: Bitti\n## Mutfak\nDurum: Fayans bekleniyor'),
                ('example', {}, '```text\nstatus: Tamamlandı\n```'),
                ('reopened', {}, 'Status: done\nTekrar açıldı.\n**Status:** active'),  # recap lists it too
                ('closed-again', {}, 'Status: active\nStatus: done\n```text\nStatus: active\n```')):
            header = dict(head, title=name, updated_at='2026-09-01')
            self.note(f'tasks/{name}.md', '---\n' + json.dumps(header) + '\n---\n' + body)
        self.assertEqual(self.stale_titles(), ['active', 'active-done', 'example', 'prose', 'prose-month', 'reopened',
                                               'sections', 'structured', 'waiting'])
        self.assertEqual(self.tasks()['open_count'], 9)
        self.note('tasks/yaml.md', '---\ntitle: yaml\ndurum: Arşivlendi (2026-09-20)\n---\nBody\n')
        self.assertEqual(self.tasks()['open_count'], 9)

    def test_titles_of_tasks_and_notes(self):
        folded = 'title: {}\n  Kira artış oranı\n  nasıl hesaplanır\n'
        title = 'Kira artış oranı nasıl hesaplanır'
        for name, header, expected in (
                ('Kira.MD', '', 'Kira'), ('readme.md-notlari.md', '', 'readme.md-notlari'),
                ('folded.md', folded.format('>-'), title), ('literal.md', folded.format('|'), title),
                ('bom.md', 'title: Eski BOM Gorevi\n', 'Eski BOM Gorevi')):
            with self.subTest(name=name):
                bom = '\ufeff' if name == 'bom.md' else ''
                text = f'{bom}---\n{header}status: active\nupdated_at: 2026-09-17\n---\nmetin\n'
                for folder, titles in (('tasks', self.stale_titles), ('knowledge', lambda: self.digest_titles(30))):
                    path = self.note(f'{folder}/{name}', text, 1)
                    self.assertEqual(titles(), [expected])
                    path.unlink()

    def test_a_key_in_the_title_of_a_task_is_masked_as_in_context(self):
        key = 'gh' + 'p_' + 'A1b2' * 9
        task = '---\n{}status: active\nupdated_at: 2026-09-17\n---\n# Modem ' + key + '\n'
        self.note('tasks/a.md', task.format('title: Kira ' + key + '\n'))
        self.note('tasks/b.md', task.format(''))
        titles = lambda: sorted(task['title'] for task in self.command()[0]['tasks']['stale_tasks'])
        self.assertEqual(titles(), ['Kira ' + key, 'Modem ' + key])
        self.note('.beyin-preferences.json', '{"secret_filter": true}')
        self.assertEqual(titles(), ['Kira [REDACTED]', 'Modem [REDACTED]'])
        (self.state / 'secret-patterns.txt').write_text('abc\n', encoding='utf-8')  # too short: refused
        self.assertEqual((self.command()[1], self.command()[0]['message']), (1, 'invalid secret literal at line 1'))

    def test_a_key_in_thread_or_digest_title_is_masked_as_in_context(self):
        key_gh = 'gh' + 'p_' + 'A1b2' * 9
        key_aws = 'AKIA' + 'IOSFODNN7EXAMPLE'
        custom = 'Zx9CorpSecretLiteral99'
        (self.state / 'secret-patterns.txt').write_text(custom + '\n', encoding='utf-8')
        self.note('🔮 850-Companion/Threads.md',
                  f'# Threads\n\n## Active Threads\n### Deploy {key_aws} {custom}\n- 2026-09-01\n')
        self.note('knowledge/a.md', f'---\ntitle: API {key_gh}\ncreated_at: 2026-10-14\n---\nMetin\n')
        self.note('knowledge/b.md', f'---\ncreated_at: 2026-10-14\n---\n# Modem {custom}\n')
        # Negative control: with secret_filter off (default), raw titles stay unchanged.
        def titles():
            report = self.command()[0]
            return ([topic['title'] for topic in report['threads']['stale_threads']],
                    sorted(item['title'] for item in report['digest']['items']))
        self.assertEqual(titles(), ([f'Deploy {key_aws} {custom}'], [f'API {key_gh}', f'Modem {custom}']))

        self.note('.beyin-preferences.json', '{"secret_filter": true}')
        self.assertEqual(titles(), (['Deploy [REDACTED] [REDACTED]'], ['API [REDACTED]', 'Modem [REDACTED]']))
        # Damaged secret-patterns.txt fails closed for both threads and knowledge digest.
        (self.state / 'secret-patterns.txt').write_text('abc\n', encoding='utf-8')
        broken, code = self.command()
        self.assertEqual(code, 1)
        for secret in (key_gh, key_aws, custom):
            self.assertNotIn(secret, json.dumps(broken))

    def test_the_heading_of_a_utf16_task_is_not_read(self):
        # Its `tags: [gizli]` cannot be read either, so the heading must not become text by dropping its NULs.
        self.note('tasks/T2.md', '---\ntags: [gizli]\n---\n\n# Ayse maas zammi\n', encoding='utf-16')
        self.assertNotIn('maas', json.dumps(triage.triage(self.vault, now=self.now), ensure_ascii=False))

    def test_utf16_untrusted_notes_are_rejected_by_triage_and_recap_filter(self):
        import beyin_v3_recap as recap
        self.note('tasks/untrusted-utf16.md', '---\ntrust: untrusted\nupdated_at: 2026-01-01\n---\n# Untrusted task\n',
                  encoding='utf-16')
        self.note('knowledge/untrusted-utf16.md', '---\ntrusted: false\n---\n# Untrusted note\n', encoding='utf-16')
        self.assertEqual(self.tasks()['open_count'], 0)
        self.assertEqual(self.digest(100)['count'], 0)
        allowed = recap.source_filter(self.vault, self.state)
        self.assertFalse(allowed('tasks/untrusted-utf16.md'))
        self.assertFalse(allowed('knowledge/untrusted-utf16.md'))

    def test_private_untrusted_and_excluded_sources_are_neither_reported_nor_errors(self):
        for folder in ('tasks', 'knowledge'):
            for name, front in (('visible/private.md', 'visibility: private\n'), ('untrusted.md', 'trust: untrusted\n'),
                                ('malformed.md', 'visibility: [private]\n'), ('vendor/hidden.md', ''),
                                ('Şifreler/hidden.md', '')):
                self.note(f'{folder}/{name}', f'---\nstatus: open\n{front}updated_at: 2026-09-01\n---\n# PRIVATE\n')
        self.exclude('vendor')
        for report, count in ((self.tasks(), 'open_count'), (self.digest(100), 'count')):
            self.assertEqual(report[count], 0)
            self.assertNotIn('status', report)


class TaskExampleTest(TriageCase):
    def scan(self, body, header='status: open\nupdated_at: 2026-09-01', newline='\n'):
        source = self.note('tasks/open-task.md', '')
        source.write_bytes(f'---\n{header}\n---\n{body}'.replace('\n', newline).encode('utf-8'))
        before = source.read_bytes(), source.stat().st_mtime_ns
        report = self.tasks()
        self.assertEqual((source.read_bytes(), source.stat().st_mtime_ns), before)
        return report

    def assertOpen(self, report, title, status='open'):
        self.assertEqual((report['open_count'], report['stale_count']), (1, 1))
        self.assertEqual([(task['title'], task['status']) for task in report['stale_tasks']], [(title, status)])

    def test_fenced_terminal_status_never_closes_a_live_task(self):
        for mark in ('`', '~'):
            for newline in ('\n', '\r\n'):
                for indent in ('', ' ', '   '):
                    for false_close in (mark * 3, ('~' if mark == '`' else '`') * 4,
                                        mark * 4 + ' trailing', '    ' + mark * 4):
                        with self.subTest(mark=mark, newline=newline, indent=indent, false_close=false_close):
                            body = (indent + mark * 4 + 'yaml\n# Example heading\n' + false_close
                                    + '\nstatus: done\n' + indent + mark * 5 + ' \t\n# Real task\n')
                            self.assertOpen(self.scan(body, newline=newline), 'Real task')

    def test_fenced_heading_does_not_become_a_live_task_title(self):
        for mark in ('```', '~~~'):
            with self.subTest(mark=mark):
                self.assertOpen(self.scan(mark + 'yaml\n# Example heading\nstatus: closed\n'), 'open-task')  # unclosed
                example = mark + 'md\n# Example heading\n' + mark + '\n'
                self.assertOpen(self.scan(example + '# Real task\n'), 'Real task')
                titled = 'title: Metadata title\nstatus: waiting\nupdated_at: 2026-09-01'
                self.assertOpen(self.scan(example + '# Body heading\n', header=titled), 'Metadata title', 'waiting')

    def test_indented_code_does_not_supply_task_status_or_title(self):
        # Wider than Markdown on purpose: under a list item or right after a paragraph line a
        # four-space line is not a code block, yet reading it would let an example close a live task.
        for lead in ('', '- Example:\n', '1. Example:\n\n', 'Example:\n'):
            for indent in ('    ', '\t', '  \t', '      '):
                for newline in ('\n', '\r\n'):
                    with self.subTest(lead=lead, indent=indent, newline=newline):
                        body = f'{lead}{indent}# Example heading\n{indent}status: done\n\n   # Real task\n'
                        self.assertOpen(self.scan(body, newline=newline), 'Real task')
        for newline in ('\n', '\r\n'):
            for body in ('   status: done\n', '# Real task\n- Meta\n  status: done\n'):
                self.assertEqual(self.scan(body, newline=newline)['open_count'], 0)

    def test_a_durum_section_with_its_text_below_keeps_a_task_open(self):
        finished = '## Banyo\nDurum: Bitti\n'
        pending = '## Mutfak\nDurum:\nFayans bekleniyor.\n'
        for sections in (finished + pending, pending + finished):
            with self.subTest(sections=sections):
                self.assertOpen(self.scan('# Tadilat\n' + sections), 'Tadilat')

    def test_a_durum_heading_preserves_explicit_and_unanimous_closure(self):
        body = '# Tadilat\n## Banyo\nDurum: Bitti\n## Mutfak\n'
        for ending in ('Durum: Tamamlandı\n', 'Durum:\nFayans döşendi.\nstatus: done\n',
                       '```text\nDurum:\n```\n'):
            with self.subTest(ending=ending):
                self.assertEqual(self.scan(body + ending)['open_count'], 0)

    def test_frontmatter_comment_is_not_a_fallback_title(self):
        self.assertOpen(self.scan('# Real task\n', header='status: open\n# yaml comment\nupdated_at: 2026-09-01'),
                        'Real task')

    def test_real_frontmatter_and_unfenced_legacy_statuses_are_preserved(self):
        for status in ('done', 'completed', 'cancelled', 'closed', 'tamamlandi', 'iptal', 'kapandi'):
            with self.subTest(status=status):
                self.assertEqual(self.scan('# Real task\nstatus: ' + status + '\n')['open_count'], 0)
                self.assertEqual(self.scan('```yaml\nstatus: open\n```\n', header='status: ' + status)['open_count'], 0)
        for opener in ('```inline```', '    ```'):
            with self.subTest(opener=opener):
                self.assertEqual(self.scan(opener + '\nstatus: done\n')['open_count'], 0)
        report = self.scan('```yaml\nstatus: done\n```\n# Waiting task\n', header='status: blocked')
        self.assertEqual((report['open_count'], report['undated_count']), (1, 1))
        self.assertEqual(report['undated_tasks'][0]['status'], 'blocked')


class ScanErrorTest(TriageCase):
    def task(self, relative='tasks/readable.md'):
        return self.note(relative, '---\nstatus: open\nupdated_at: 2020-01-01\n---\n# Synthetic task\n')

    def refuse(self, method, *paths, on_call=1):
        original = getattr(Path, method)
        self.calls = 0

        def fail(path, *args, **kwargs):
            if path in paths:
                self.calls += 1
                if self.calls >= on_call:
                    raise PermissionError('SECRET-PATH')
            return original(path, *args, **kwargs)
        return patch.object(Path, method, fail)

    def refuse_walk(self):
        def walk(top, *args, onerror=None, **kwargs):
            if onerror:
                onerror(PermissionError('SECRET-PATH'))
            return iter(())
        return patch.object(triage.os, 'walk', walk)

    def assertPartial(self, expected=0):
        report = self.tasks()
        self.assertEqual((report.get('status'), report.get('reason'), report.get('errors')),
                         ('partial', 'task_scan_incomplete', ['PermissionError']))
        self.assertEqual((report['open_count'], report['stale_count'], report['undated_count']),
                         (expected, expected, 0))
        human = triage.format_human({'tasks': report})
        self.assertIn('Gorev taramasi eksik', human)
        self.assertIn('Taranabilen acik gorev:', human)
        self.assertNotIn('Acik gorev: 0, Hareketsiz: 0', human)
        self.assertNotIn('SECRET-PATH', json.dumps(report) + human)
        recs = triage.generate_recommendations({}, report, {'digest_days': 7}, {})
        self.assertIn('Gorev taramasi eksik', ' '.join(recs))

    def test_an_unreadable_task_makes_the_scan_partial(self):
        self.assertEqual(self.tasks()['open_count'], 0)
        blocked = self.task('tasks/blocked.md')
        self.task()
        # The header, the body, and the date (the third time the file is opened).
        for method, call in (('open', 1), ('read_text', 1), ('open', 3)):
            with self.subTest(method=method, call=call), self.refuse(method, blocked, on_call=call):
                self.assertPartial(1)
                self.assertEqual(self.calls, call)

    def test_an_unreadable_folder_makes_the_scan_partial(self):
        with self.refuse('iterdir', self.vault):
            self.assertPartial()
        folder = self.task('project-tasks/hidden.md').parent
        with self.refuse_walk():
            self.assertPartial()
        for method in ('lstat', 'resolve'):
            with self.subTest(method=method), self.refuse(method, folder):
                self.assertPartial()
        folder.rename(self.vault / 'tasks')
        with self.refuse('lstat', self.vault / 'tasks'):
            self.assertPartial()

    @unittest.skipUnless(os.name == 'posix', 'POSIX permission fixture')
    def test_real_discovery_without_search_permission(self):
        self.task('project-tasks/hidden.md')
        self.vault.chmod(0o400)
        self.addCleanup(self.vault.chmod, 0o700)
        try:
            (self.vault / 'project-tasks').stat()
        except PermissionError:
            self.assertPartial()
        else:
            self.skipTest('Current user can search chmod(0400) directory')

    def test_excluded_directories_and_non_markdown_are_not_probed(self):
        hidden = self.task('tasks/vendor/hidden.md')
        self.exclude('vendor')
        with self.refuse('lstat', hidden.parent, hidden, self.task('tasks/attachment.txt')):
            report = self.tasks()
        self.assertEqual(report['open_count'], 0)
        self.assertNotIn('status', report)
        (self.vault / 'tasks').rename(self.vault / 'project-tasks')
        self.exclude('project-tasks')
        with self.refuse('lstat', self.vault / 'project-tasks'):
            report = self.tasks()
        self.assertEqual(report['open_count'], 0)
        self.assertNotIn('status', report)

    def test_an_unreadable_knowledge_note_does_not_look_like_an_empty_digest(self):
        self.task('knowledge/readable.md')
        blocked = self.task('knowledge/SECRET-PATH.md')
        generated = self.task('knowledge/v3/outcomes.md')
        excluded = self.task('knowledge/ara/taslak.md')
        self.assertEqual(self.digest(100_000)['count'], 3)
        self.assertNotIn('status', self.digest(100_000))  # a missing outcomes.md is no error
        with self.refuse('open', blocked):
            report = self.digest(100_000)
        self.assertEqual((report['count'], report['status'], report['reason'], report['errors']),
                         (2, 'partial', 'digest_scan_incomplete', ['PermissionError']))
        self.assertNotIn('SECRET-PATH', json.dumps(report))
        self.assertIn('Bilgi notu taramasi eksik', triage.format_human({'digest': report}))
        recs = ' '.join(triage.generate_recommendations({}, {}, dict(report, count=0), {}))
        self.assertIn('Bilgi notu taramasi eksik', recs)
        self.assertNotIn('uretilmedi', recs)
        self.exclude('ara')
        with self.refuse('open', generated, excluded):
            report = self.digest(100_000)
        self.assertEqual(report['count'], 2)
        self.assertNotIn('status', report)
        with self.refuse_walk():
            self.assertEqual(self.digest()['status'], 'partial')
            self.exclude('knowledge')
            self.assertNotIn('status', self.digest())


class DigestTest(TriageCase):
    def test_sync_conflict_is_not_a_second_new_note(self):
        self.note('knowledge/Plan.md', '# Plan', days=1)
        self.note('knowledge/Plan (çakışan kopya).md', '# Eski plan', days=1)
        self.note('knowledge/Plan (taslak).md', '# Taslak', days=1)
        self.assertEqual(self.digest_titles(), ['Plan', 'Taslak'])

    def test_new_notes_and_outcomes_are_listed(self):
        self.note('🧠 500-Knowledge/concepts/sqlite-caching.md',
                  '---\ntitle: SQLite Onbellek\nupdated_at: 2026-10-10\n---\nDetaylar...\n', 2)
        self.note('🧠 500-Knowledge/concepts/legacy-db.md',
                  '---\ntitle: Eski DB\nupdated_at: 2026-08-01\n---\nDetaylar...\n', 60)
        self.note('outcomes.md', '# Outcomes\nSonuclar...\n', 4)
        self.assertEqual(self.digest()['count'], 2)
        self.assertEqual(self.digest_titles(), ['Kazanimlar ve Sonuclar', 'SQLite Onbellek'])

    def test_the_created_date_wins_over_a_fresh_file_time(self):
        self.note('knowledge/eski-bilgi.md',
                  '---\ntitle: Eski Bilgi\ncreated: 2026-07-01\nupdated: 2026-10-11\n---\n# Eski\n', 1)
        self.note('knowledge/yeni-bilgi.md', '---\ntitle: Yeni Bilgi\ncreated: 2026-10-10\n---\n# Yeni\n', 2)
        self.note('knowledge/tarihsiz.md', '# Tarihsiz\nNot\n', 2)
        for key in ('last_modified', 'date_modified'):
            self.note(f'knowledge/{key}.md', f'---\n{key}: 2026-07-01\n---\nEski.\n', 1)
        self.assertEqual(self.digest_titles(), ['Tarihsiz', 'Yeni Bilgi'])
        self.assertEqual(self.digest()['mtime_count'], 1)
        report = triage.triage(self.vault, now=self.now)
        human = triage.format_human(report)
        self.assertIn('Tarih onceligi: created, yoksa updated, yoksa mtime', human)
        self.assertNotIn('Uretilen/guncellenen', human)
        self.assertEqual(report['recommendations'], [])

    def test_knowledge_junction_to_another_disk_does_not_stop_the_report(self):
        other = self.root / 'other-disk'
        other.mkdir()
        (other / 'Fikir.md').write_text('---\ntitle: Disarida\n---\n', encoding='utf-8')
        try:
            (self.vault / '500-Knowledge').symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on host')
        # A junction looks like a plain folder to lstat and is_symlink; only its resolved path shows it.
        with patch.object(Path, 'lstat', lambda path: path.stat()), \
                patch.object(Path, 'is_symlink', lambda path: False):
            report = self.digest()
        self.assertEqual(report['count'], 0)
        self.assertNotIn('status', report)

    def test_junction_inside_knowledge_or_tasks_is_not_entered(self):
        # os.walk enters a junction. lstat shows it as a folder with a reparse tag.
        links = {self.note(f'{name}/ev/maas.md', '---\nkind: task\nstatus: active\ntitle: Gizli\n---\n').parent
                 for name in ('500-Knowledge', 'tasks')}
        redirected = beyin_v3._path_redirected
        with patch.object(beyin_v3, '_path_redirected', lambda path: Path(path) in links or redirected(path)):
            self.assertNotIn('Gizli', json.dumps([self.digest(100_000), self.tasks()]))

    def test_receipt_views_and_index_seeds_are_not_new_notes(self):
        self.note('notes/source.md', '# Synthetic source\n')
        engine = SyncEngine(self.vault, self.state)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        receipt = engine.receipt('result', 'Synthetic result', ['notes/source.md'], 'codex', 'session')
        self.assertEqual(receipt['status'], 'succeeded')
        self.assertTrue((self.vault / 'knowledge/v3/outcomes.md').is_file())
        for seed in ('knowledge/INDEX.MD', 'knowledge/index.md', 'knowledge/log.md', 'knowledge/LOG.MD',
                     'knowledge/V3/derived.md'):
            self.note(seed, '# Index seed\n')
        self.now = time.time()
        with engine.store._connect() as db:
            self.assertIsNone(knowledge_freshness(self.vault, db, now=self.now)['latest_source'])
        report = triage.triage(self.vault, self.state, now=self.now)
        self.assertEqual((report['digest']['items'], report['digest']['count']), ([], 0))
        self.assertEqual(report['recommendations'], [])

        named_alike = ('knowledge/index.md-notes.md', 'knowledge/log.md.backup.MD', 'knowledge/V30/notes.md')
        for relative in named_alike:
            self.assertTrue(is_distilled_note(relative), relative)
        paths = ('knowledge/concepts/cache.md', 'decisions/policy.md', *named_alike)
        for relative in paths:
            self.note(relative, '# Synthetic note\n')
        self.assertCountEqual([item['path'] for item in self.digest()['items']], paths)


class InboxTest(TriageCase):
    """#253 and #469. Count captures, respect configured folders and check the skill file."""
    def test_only_pending_captures_count_and_a_configured_folder_replaces_discovery(self):
        self.note('📥 000-Inbox/capture-old.md', '---\ncreated: 2026-09-22\ntur: note\n---\nEski not.', 1)
        self.note('📥 000-Inbox/beyne-at-web-clipper.json', '{"setting": true}', 5)
        self.note('📥 000-Inbox/processed.md', '---\ntur: yakala\ndurum: islendi\n---\nIslenmis kart.', 10)
        self.note('📥 000-Inbox/Inbox.md', '---\ntype: index\ncreated: 2026-09-01\n---\n# Gelen Kutusu Giris\n', 30)
        self.note('🔐 Kasa/inbox/passwords.md', '---\ncreated: 2026-09-01\n---\nsecret')
        self.note('Yakala/web-note.md', '---\ncreated: 2026-10-10\n---\nYeni not.', 2)
        report = self.inbox()
        self.assertEqual(report['count'], 1)
        self.assertGreaterEqual(report['oldest_days'], 19)
        self.assertLess(report['oldest_days'], 21)
        self.note('📥 000-Inbox/Dump/kaynak.md', '---\ncreated: 2026-10-10\n---\nKaynak\n', 2)
        self.assertEqual(self.inbox()['count'], 2)
        (self.state / 'inbox-report.json').write_text(json.dumps(
            {'schema': 1, 'enabled': True, 'max_items': 10, 'max_days': 7, 'folders': ['Yakala']}), encoding='utf-8')
        report = self.inbox()
        self.assertEqual((report['count'], [row['folder'] for row in report['folders']]), (1, ['Yakala']))

    def test_the_capture_skill_is_recommended_only_when_its_file_exists(self):
        self.note('inbox/pending.md', '# Pending\n')
        (self.vault / '.agents/skills/beyin-yakala').mkdir(parents=True)
        for installed in (False, True):
            if installed:
                self.note('.agents/skills/beyin-yakala/SKILL.md', '# Yakala\n')
            report = self.inbox()
            self.assertEqual(report['has_yakala'], installed)
            first = triage.generate_recommendations(report, {}, {'count': 1, 'digest_days': 7}, {})[0]
            self.assertEqual('beyin-yakala' in first, installed)
            if not installed:
                self.assertIn('note-create', first)

    def test_unreadable_settings_do_not_start_a_scan(self):
        self.assertEqual(self.inbox()['count'], 0)
        with patch.object(triage, 'read_inbox_settings', side_effect=PermissionError('SECRET-PATH')), \
                patch.object(triage, 'inbox_report') as scan:
            report = self.inbox()
        scan.assert_not_called()
        self.assertEqual((report['status'], report['reason'], report['error']),
                         ('unavailable', 'inbox_settings_unreadable', 'PermissionError'))
        self.assertNotIn('SECRET-PATH', json.dumps(report))

    def test_a_failed_scan_is_not_an_empty_inbox(self):
        for failure in ({'return_value': {'folders': [], 'error': 'PermissionError', 'attention': False}},
                        {'side_effect': PermissionError('SECRET-PATH')}):
            with self.subTest(failure=failure), patch.object(triage, 'inbox_report', **failure):
                report = self.inbox()
                self.assertEqual((report['status'], report['reason'], report['error'], report['attention']),
                                 ('unavailable', 'inbox_scan_failed', 'PermissionError', True))
                human = triage.format_human({'inbox': report})
                self.assertIn('Taranamadi:', human)
                self.assertNotIn('Bekleyen kaynak: 0', human)
                self.assertNotIn('SECRET-PATH', json.dumps(report) + human)
        with patch.object(triage, 'inbox_report', return_value={'folders': [], 'error': 'SECRET-PATH'}):
            self.assertNotIn('SECRET-PATH', json.dumps(self.inbox()))

    def test_a_partial_count_survives(self):
        rows = [{'folder': 'inbox', 'notes': 2, 'oldest_days': 3, 'attention': False, 'error': 'PermissionError'}]
        with patch.object(triage, 'inbox_report', return_value={'folders': rows, 'attention': True}):
            report = self.inbox()
        self.assertEqual((report['count'], report['status'], report['folders']), (2, 'partial', rows))
        human = triage.format_human({'inbox': report})
        self.assertIn('Taranabilen bekleyen kaynak: 2 (eksik tarama)', human)
        self.assertIn('inbox: 2 not sayilabildi', human)


if __name__ == '__main__':
    unittest.main()
