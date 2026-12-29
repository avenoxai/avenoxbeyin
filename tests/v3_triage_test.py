"""#288. Tasks, new notes and inbox scans must report errors without leaking the sources."""
import builtins
import contextlib
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock
from unittest.mock import Mock, patch

import tempfile
import unicodedata
from v3_in_process import as_text, beyin_here, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python, snapshot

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
                ('example', {}, '```text\nstatus: Tamamlandı\n```')):
            header = dict(head, title=name, updated_at='2026-09-01')
            self.note(f'tasks/{name}.md', '---\n' + json.dumps(header) + '\n---\n' + body)
        self.assertEqual(self.stale_titles(), ['active', 'active-done', 'example', 'prose', 'prose-month', 'sections',
                                               'structured', 'waiting'])
        self.assertEqual(self.tasks()['open_count'], 8)
        self.note('tasks/yaml.md', '---\ntitle: yaml\ndurum: Arşivlendi (2026-09-20)\n---\nBody\n')
        self.assertEqual(self.tasks()['open_count'], 8)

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




THREADS = ('# Threads\n## Active Threads\n### Stale 2000-01-01\n### Undated\n**Status:** active\n```md\n'
           + ''.join(f'### Example {number}\n' for number in range(6)) + '```\n')
TASK = ('---\nstatus: open\nupdated_at: 2020-01-01\n---\n```yaml\n# Example heading\nstatus: done\n```\n\n'
        '    # Example heading\n    status: done\n\n# Real task\n')
SEPARATORS = ('\n', '\r', '\r\n', '\x85', '\u2028', '\u2029', '\v', '\f', '\x1c', '\x1d', '\x1e')
HEADER_LIMIT = 1024 * 1024


class InstalledCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-triage-installed-')
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        cls.vault, cls.state, cls.env = root / 'vault', root / 'state', isolated_env(root / 'home')
        cls.companion = cls.vault / 'Personal Echo'
        cls.companion.mkdir(parents=True)
        for name, text in (('Core.md', '# Identity\n'), ('Threads.md', THREADS),
                           ('Kurallar.md', '- Şifre\n- ılık\n'),
                           ('Last-Session.md', '## 2026-11-10 12:30 · İstanbul\n')):
            (cls.companion / name).write_text(text, encoding='utf-8')
        result = install(cls.vault, cls.state, cls.env)
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', errors='replace'))

    def put(self, path, content):
        before = path.read_bytes() if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode('utf-8'))
        self.addCleanup(path.unlink if before is None else lambda: path.write_bytes(before))
        return path

    @contextlib.contextmanager
    def unchanged(self):
        def files():
            times = {path: path.stat().st_mtime_ns for path in self.vault.rglob('*.md')}
            return snapshot(self.vault), snapshot(self.state), times
        before = files()
        yield
        self.assertEqual(files(), before)

    def triage(self, *options, process=False):
        run = run_python if process else run_here
        result = as_text(run(self.vault / 'beyin.py', ['triage', *options], self.vault, self.env))
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout if '--human' in options else json.loads(result.stdout)


class InstalledTriageTest(InstalledCase):
    def test_every_report_form_of_a_healthy_vault_and_no_write(self):
        self.put(self.vault / 'tasks/open-task.md', TASK)
        with self.unchanged():  # the very first run
            first = self.triage('--stale-days', '7', process=True)
        with self.unchanged():
            as_json = self.triage('--json', '--stale-days', '7')
            human = self.triage('--human', process=True)
        for report in (first, as_json):
            self.assertLessEqual({'inbox', 'tasks', 'digest', 'companion', 'threads', 'recommendations'}, set(report))
            self.assertEqual((report['schema'], report['threads']['stale_days_threshold']), (1, 7))
            self.assertEqual([report['threads'][key] for key in ('open_count', 'stale_count', 'undated_count')],
                             [2, 1, 1])
            self.assertEqual(report['companion'], {'rules_count': 2, 'active_threads': 2, 'active_presence': 0,
                                                   'last_session': '2026-11-10 12:30'})
            self.assertEqual((report['tasks']['open_count'], report['tasks']['stale_count']), (1, 1))
            self.assertEqual(report['tasks']['stale_tasks'][0]['title'], 'Real task')
        for line in ('Threads', 'Undated', 'tasks/open-task.md', 'Real task'):
            self.assertIn(line, human)
        for output in (json.dumps([first, as_json]), human):
            self.assertNotIn('companion-compact', output)
            self.assertNotIn('Example', output)

    def test_bullet_topics_and_their_dates(self):
        self.put(self.companion / 'Threads.md',
                 '# Threads\n## Active Threads\n- [ ] Old topic 2020-01-01\n'
                 '1. [x] Finished topic 2099-01-01\n  Finished detail 2099-01-02\n'
                 '## Kapalı konular\n- Closed topic 2099-01-03\n'
                 '## Open topics\nSection reviewed 2099-01-04\n2. [ ] Other topic 2020-01-02\n')
        report = self.triage()
        self.assertEqual((report['companion']['active_threads'], report['threads']['open_count']), (2, 2))
        self.assertEqual([row['last_date'] for row in report['threads']['stale_threads']], ['2020-01-01', '2020-01-02'])

    def test_a_broken_import_is_an_error_not_a_healthy_inbox(self):
        original = builtins.__import__

        def checked(name, globals=None, locals=None, fromlist=(), level=0):
            if name == 'beyin_v3_hygiene' and (globals or {}).get('__name__') == 'beyin_v3_triage':
                raise ModuleNotFoundError("No module named 'beyin_v3_hygiene'", name=name)
            return original(name, globals, locals, fromlist, level)
        with mock.patch.object(builtins, '__import__', checked):
            result = as_text(beyin_here(self.vault, self.env, '--state', self.state, 'triage'))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn('inbox', result.stdout)
        error = json.loads(result.stderr)
        self.assertEqual(error['error'], 'ModuleNotFoundError')
        self.assertIn('beyin_v3_hygiene', error['message'])

    def test_private_and_unreadable_metadata_never_reaches_the_output(self):
        # Yesterday in UTC is inside the seven days in every local zone: age never hides a private note.
        date = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()

        def header(**metadata):
            return '---\n' + json.dumps(dict(metadata, updated_at=date)) + '\n---\n'
        visible = {
            'public': header(title='CANARY-PUBLIC', visibility='internal') + 'Public body.\n',
            'default': header(title='CANARY-DEFAULT') + 'Default body.\n',
            'long-body': '---\nvisibility: public\n---\n# CANARY-LONG-BODY\n' + 'x' * (HEADER_LIMIT + 100),
            'plain': '# CANARY-PLAIN\n' + 'x' * (HEADER_LIMIT + 100)}
        private = header(visibility='private')
        hidden = {
            'private': private, 'bom': '\ufeff' + private,
            'long': header(title='CANARY-HIDDEN', filler='x' * 5000, visibility='private'),
            'unterminated': private.removesuffix('---\n'),
            'malformed': '---\n{"visibility": "private", broken}\n---\n',
            'deep': '---\n{"visibility": "private", "nested": ' + '[' * 30000 + '0' + ']' * 30000 + '}\n---\n',
            'near-limit': '---\n' + json.dumps({'pad': 'x' * (HEADER_LIMIT - 100), 'visibility': 'private'})
                          + '\n---\n',
            'over-limit': '---\n' + json.dumps({'pad': 'x' * HEADER_LIMIT, 'visibility': 'public'}) + '\n---\n',
            'secret': '---\nvisibility: secret\n---\n', 'restricted': header(visibility='restricted'),
            'list': header(visibility=['private']), 'status': header(status='untrusted'),
            'kind': header(kind='untrusted'),
            **{f'separator-{number}': separator.join(('---', 'visibility: private', '---', ''))
               for number, separator in enumerate(SEPARATORS)}}
        for name, text in visible.items():
            self.put(self.vault / f'knowledge/{name}.md', text)
        for name, text in hidden.items():
            self.put(self.vault / f'knowledge/hidden-{name}.md', text + '# CANARY-HIDDEN\n')
        with self.unchanged():
            report, human = self.triage(), self.triage('--human')
        items = {item['title']: item for item in report['digest']['items']}
        self.assertEqual({title: item['path'] for title, item in items.items()},
                         {'CANARY-' + name.upper(): f'knowledge/{name}.md' for name in visible})
        self.assertEqual(items['CANARY-PUBLIC']['date_source'], 'updated')
        self.assertGreaterEqual(items['CANARY-PUBLIC']['age_days'], 0)
        self.assertLess(items['CANARY-PUBLIC']['age_days'], 3)
        self.assertIn('yeni sayilan not: 4 ', human)
        self.assertIn('CANARY-PUBLIC', human)
        for output in (json.dumps(report), human):
            self.assertNotIn('CANARY-HIDDEN', output)
            self.assertNotIn('hidden-', output)


class IncompleteScanTest(InstalledCase):
    def reports(self):
        return self.triage(), self.triage('--human')

    @contextlib.contextmanager
    def without_permission(self, path, mode, probe):
        allowed = path.stat().st_mode & 0o777
        path.chmod(mode)
        try:
            try:
                probe()
            except PermissionError:
                pass
            else:
                self.skipTest('Current user can read sources without permission (e.g. root)')
            yield
            self.assertEqual(path.stat().st_mode & 0o777, mode)
        finally:
            path.chmod(allowed)

    def test_invalid_inbox_settings_do_not_fall_back_to_discovery(self):
        self.put(self.vault / 'inbox/pending.md', '# Pending\n')
        for value in ('{broken SECRET-PATH', '{"folders": "bad"}'):
            with self.subTest(value=value):
                self.put(self.state / 'inbox-report.json', value)
                with self.unchanged():
                    report, human = self.reports()
                inbox = report['inbox']
                self.assertEqual((inbox['status'], inbox['reason'], inbox['attention'], inbox['folders']),
                                 ('unavailable', 'inbox_settings_invalid', True, []))
                self.assertIn('inbox-report.json', human)
                self.assertIn('Taranamadi:', human)
                self.assertNotIn('Bekleyen kaynak: 0', human)
                self.assertNotIn('SECRET-PATH', json.dumps(report) + human)

    def test_a_missing_inbox_folder_does_not_look_empty(self):
        self.put(self.vault / 'inbox/pending.md', '# Pending\n')
        self.put(self.state / 'inbox-report.json', '{"folders": ["inbox", "Missing Captures"]}')
        with self.unchanged():
            report, human = self.reports()
        self.assertEqual((report['inbox']['status'], report['inbox']['count']), ('partial', 1))
        self.assertEqual(report['inbox']['folders'][1]['error'], 'not_found')
        self.assertIn('not_found', human)
        self.assertNotIn('Missing Captures: 0 not', human)
        self.assertIn('(eksik tarama)', human)

    @unittest.skipUnless(os.name == 'posix', 'POSIX directory permission fixture')
    def test_an_unreadable_inbox_folder(self):
        note = self.put(self.vault / 'inbox/pending.md', '# Pending\n')
        inbox = note.parent
        with self.unchanged(), self.without_permission(inbox, 0, lambda: list(inbox.iterdir())):
            report, human = self.reports()
        self.assertEqual(report['inbox']['status'], 'partial')
        self.assertEqual(report['inbox']['folders'][0]['error'], 'PermissionError')
        self.assertIn('PermissionError', human)
        self.assertNotIn('inbox: 0 not', human)
        self.assertIn('(eksik tarama)', human)
        self.assertEqual(note.read_text(encoding='utf-8'), '# Pending\n')

    @unittest.skipUnless(os.name == 'posix', 'POSIX permission fixture')
    def test_unreadable_companion_files(self):
        for name, label in (('Kurallar.md', 'Kurallar'), ('Threads.md', 'Acik is parcaciklari'),
                            ('Last-Session.md', 'Son oturum')):
            source = self.companion / name
            with self.subTest(name=name), self.unchanged(), \
                    self.without_permission(source, 0, source.read_bytes):
                report, human = self.reports()
                self.assertEqual((report['companion']['status'], report['companion']['unreadable_sources']),
                                 ('partial', [name]))
                self.assertIn('Eslikci taramasi eksik', human)
                self.assertIn(label + ': taranamadi', human)

    @unittest.skipUnless(os.name == 'posix', 'POSIX permission fixture')
    def test_unreadable_task_file_and_folders(self):
        self.put(self.vault / 'tasks/readable.md', TASK)
        blocked = self.put(self.vault / 'tasks/blocked/hidden.md', TASK)
        for target, mode, expected in ((blocked, 0, 1), (blocked.parent, 0, 1), (blocked.parent.parent, 0o400, 0)):
            with self.subTest(target=target.name), self.unchanged(), \
                    self.without_permission(target, mode, blocked.read_bytes):
                report, human = self.reports()
                tasks = report['tasks']
                self.assertEqual((tasks['status'], tasks['reason'], tasks['errors']),
                                 ('partial', 'task_scan_incomplete', ['PermissionError']))
                self.assertEqual((tasks['open_count'], tasks['stale_count']), (expected, expected))
                self.assertNotIn('blocked', json.dumps(tasks))
                self.assertIn('Gorev taramasi eksik', ' '.join(report['recommendations']))
                self.assertIn('Gorev taramasi eksik', human)
                self.assertIn(f'Taranabilen acik gorev: {expected}', human)


class ReviewTest(unittest.TestCase):
    """Recheck due reviews against the source (#658)."""

    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='v3-triage-review-'))).resolve()
        self.vault, self.state, self.env = root / 'vault', root / 'state', isolated_env(root / 'home')
        (self.vault / 'notes').mkdir(parents=True)

    def note(self, name, review_at='2020-01-01', **metadata):
        path = self.vault / 'notes' / (name + '.md')
        path.write_text('---\n' + json.dumps(dict(id=name, review_at=review_at, **metadata))
                        + '\n---\nSynthetic idea.\n', encoding='utf-8')
        return path

    def cli(self, *args, installed=False):
        script, place = ((self.vault / 'beyin.py', ()) if installed else
                         (ROOT / 'scripts/beyin_v3.py', ('--vault', self.vault, '--state', self.state)))
        result = as_text(run_here(script, [*place, *args], self.vault, self.env))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout if '--human' in args else json.loads(result.stdout)

    def test_a_due_review_is_visible_and_fresh_privacy_gates_apply(self):
        self.note('old')
        self.note('private-canary', visibility='private')
        self.note('untrusted-canary', trust='untrusted')
        self.note('retired-canary', status='archived')
        self.note('superseded-canary')
        self.note('replacement', supersedes=['[[superseded-canary]]'])
        stale = self.note('stale-canary')
        self.cli('sync')
        installed = install_here(self.vault, self.state, self.env, repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        stale.write_text(stale.read_text(encoding='utf-8').replace('Synthetic idea.', 'Changed private detail.'),
                         encoding='utf-8')
        before = snapshot(self.vault)
        for use_installed in (False, True):
            with self.subTest(installed=use_installed):
                report = self.cli('triage', installed=use_installed)
                review = report['review']
                self.assertEqual([row['source'] for row in review['due']], ['notes/old.md', 'notes/replacement.md'])
                self.assertEqual((review['due_count'], review['stale_count']), (2, 1))
                self.assertTrue(any('review_at' in item for item in report['recommendations']))
                # Only the review section; the digest has rules of its own.
                self.assertNotIn('canary', json.dumps(review))
        human = self.cli('triage', '--human', installed=True)
        self.assertIn('[Yeniden Bakilacak Notlar]', human)
        self.assertIn('notes/old.md', human)
        self.assertEqual(snapshot(self.vault), before)

    def test_review_bounds_and_invalid_dates(self):
        self.cli('sync')
        report = self.cli('triage')
        self.assertEqual(report['review']['due_count'], 0)
        self.assertFalse(any('review_at' in item for item in report['recommendations']))
        for number in range(25):
            self.note(f'due-{number:02}')
        self.note('future', '2999-01-01')
        self.note('invalid', 'not-a-date')
        self.cli('sync')
        review = self.cli('triage')['review']
        self.assertEqual((review['due_count'], len(review['due']), review['truncated']), (25, 20, True))
        self.assertEqual((review['invalid_count'], review['invalid'][0]['source']), (1, 'notes/invalid.md'))
        self.assertEqual(review['stale_count'], 0)



import beyin_v3_companion as companion
import beyin_v3_parallel as parallel

class CompanionCase(TriageCase):
    def setUp(self):
        super().setUp()
        self.folder = self.vault / 'Personal Echo'
        self.folder.mkdir(parents=True)
        (self.folder / 'Core.md').write_text('# Synthetic identity\n', encoding='utf-8')
        self.marker = self.state / 'companion-bootstrap.json'
        self.mark('Personal Echo')
        self.source = self.folder / 'Threads.md'

    def mark(self, directory):
        self.marker.write_text(json.dumps({'directory': directory}), encoding='utf-8')

    def summary(self):
        return triage.scan_companion(self.vault, self.state, self.now)

    def topics(self, text=None, stale_days=14):
        if text is not None:
            self.source.write_bytes(text.encode('utf-8'))
        before = self.source.read_bytes(), self.source.stat().st_mtime_ns
        report = triage.scan_stale_threads(self.vault, self.now, stale_days=stale_days, state=self.state)
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mtime_ns), before)
        return report

    def dated(self, report):
        return [(row['title'], row['last_date']) for row in report['stale_threads']]

    def open_counts(self, text):
        return self.topics(text)['open_count'], self.summary()['active_threads']

    def count(self, text):
        return self.open_counts(text)[1]


class TopicDateTest(CompanionCase):
    def test_a_date_outside_the_local_timestamp_range_is_skipped(self):
        report = self.topics('# Threads\n## Active Threads\n### Topic\n1900-01-01 and 2026-09-01\n')
        self.assertEqual(self.dated(report), [('Topic', '2026-09-01')])

    def test_dates_are_latest_valid_mentions_never_the_file_time(self):
        report = self.topics('# Threads\n## Active Threads\n'
                             '### Old topic (2026-09-01)\nUpdated 2026-09-27. Invalid 2026-99-01.\n'
                             '### Fresh 2026-10-11\n##   \nOld reference 2020-01-01.\n'
                             '### Undated\n28 Ekim; invalid 2026-02-30 and 12026-10-01.\n'
                             '### Future 2027-01-01\n'
                             '## Closed Threads\n### Closed 2020-01-01\n')
        self.assertEqual((report['open_count'], report['stale_count'], report['undated_count']), (4, 1, 1))
        self.assertEqual(self.dated(report), [('Old topic (2026-09-01)', '2026-09-27')])
        undated, = report['undated_threads']
        self.assertEqual((undated['title'], undated['age_days'], undated['last_date']), ('Undated', None, None))
        for age in (1000, 0):
            os.utime(self.source, (self.now - age * 86400,) * 2)
            self.assertEqual(self.topics(), report)
        self.assertEqual(self.topics(stale_days=16)['stale_count'], 0)

    def test_dates_written_out_or_dotted_count(self):
        report = self.topics('# Threads\n## Active Threads\n### A\n- 1 Eylül 2026: başladı\n- 02.09.2026: arandı\n'
                             '### B\n- 11.10.2026: yeni\n### C\n- 25.12: yılsız\n')
        self.assertEqual(self.dated(report), [('A', '2026-09-02')])
        self.assertEqual([row['title'] for row in report['undated_threads']], ['C'])

    def test_indented_dates_and_headings_belong_to_their_topic(self):
        report = self.topics('# Threads\n## Active Threads\n### Kira\n\t- 2026-10-02: ev sahibiyle konuşuldu\n', 0)
        self.assertEqual(self.dated(report), [('Kira', '2026-10-02')])
        report = self.topics('# Threads\n## Active Threads\n- Kira\n  ### Alt not\n  2026-10-02\n- Vergi\n', 0)
        self.assertEqual([row['title'] for row in report['stale_threads'] + report['undated_threads']],
                         ['Kira', 'Vergi'])


class TopicTest(CompanionCase):
    def test_comments_and_item_code_are_not_topics(self):
        for hidden in ('<!--\n### Örnek konu\n2020-01-01\n-->', '%%\n### Eski konu\n\n### Daha eski\n%%',
                       '- ```md\n  ### Örnek\n  ```'):
            with self.subTest(hidden=hidden):
                report = self.topics(f'# Threads\n## Active Threads\n### Taşınma ###\n{hidden}\n2026-10-10 anahtar\n'
                                     '### Vergi <!-- kart -->\n2026-10-11\n', 0)
                self.assertEqual(self.dated(report), [('Taşınma', '2026-10-10'), ('Vergi', '2026-10-11')])
                self.assertEqual(self.summary()['active_threads'], 2)

    def test_obsidian_comments_hold_no_topics(self):
        cases = [
            ('## Active\n- Real\n%%\n- Hidden\n## Closed\n%%\n- Second\n', 2),
            ('## Active\n- Real\n%% - Hidden %%\n', 1),
            ('## Active\n### Real\n%%\n### Hidden\n**Status:** active\n%%\n', 1),
            ('## Active\n- Real\n- %% Hidden %%\n  detail\n- [ ] %% Hidden %%\n', 1),
            ('## Active\n### Real\n### %% Hidden %%\ndetail\n', 1),
            # Two stray markers hide nothing between them, and do not pair with a real comment.
            ('## Active\n- Up 50%% now\n- Second\n- Down 20%% now\n', 3),
            # When it is unclear which markers belong together, nothing over several lines is hidden.
            ('## Active\n- Offer %% note\n  more\n%%\n- Second\n- Third %% x %%\n- Fourth\n%%\n- Fifth\n%%\n', 5),
            ('## Active\n%%\n- Forgotten end\n- Second %% x %%\n- Third\n', 3),
            ('## Active\n- One\n%%\n## Beklemede\n- P\n%%\n## Aktif\n- Two\n%% n %%\n- Three\n', 3),
            ('## Active\n- Real %% half\n- Second\n', 2),
            ('## Active\n- `%%` marker\n- Second\n- `%%` again\n', 3),
            ('## Active\n```\n%%\n```\n- Real\n%% note %%\n- Second\n', 2),
        ]
        for text, expected in cases:
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, newline=newline):
                    self.assertEqual(self.count(text.replace('\n', newline)), expected)
                    topics = list(triage._thread_topics(text.replace('\n', newline)))
                    self.assertEqual(len(topics), expected)
                    self.assertNotIn('detail', str(topics))

    def test_a_fence_behind_a_line_separator_hides_no_topic_and_no_rule(self):
        # As in the opening: a code block opens only at a real line break.
        for newline in ('\n', '\r\n'):
            for separator in ('\u2028', '\x0c', '\x85'):
                with self.subTest(newline=newline, separator=separator):
                    self.assertEqual(self.open_counts(
                        f'## Active Threads\n### Pompa\n- vana{separator}```\n\n### Kira\nDekont.\n'.replace('\n', newline)),
                        (2, 2))
                    self.note(self.folder / 'Kurallar.md', f'- bir{separator}```\n- iki\n- üç\n'.replace('\n', newline))
                    self.assertEqual(self.summary()['rules_count'], 3)

    def test_fences_and_closed_sections_hold_no_topics(self):
        report = self.topics('# Threads\n## Açık konular\n### Real 2026-09-01\n'
                             '```md\n### Fake 2026-10-12\n## Closed Threads\n```\n'
                             '~~~~text\n### Fake too 2026-10-12\n~~~\n2026-10-12\n~~~~\n'
                             '## Kapalı konular\n### Private history 2020-01-01\n'
                             '## ActiveAgain\n### Not an active section 2020-01-01\n'
                             '## Aktif konular\n### Second\n```inline```\nUpdated 2026-09-02\n')
        self.assertEqual(report['open_count'], 2)
        self.assertEqual([row['last_date'] for row in report['stale_threads']], ['2026-09-01', '2026-09-02'])

    def test_bullets_are_topics_only_without_headings(self):
        report = self.topics('# Threads\n## Active Threads\n'
                             '- [x] Closed task 2026-10-01\n'
                             '- [ ] Open task with checkbox 2026-09-02\n'
                             '- **Örnek konu:** Açık iş 2026-09-03\n'
                             '  - Nested sub-bullet detail 2026-09-04\n  - Another detail line\n'
                             '```markdown\n- [ ] Fenced bullet should be ignored 2026-10-05\n```\n'
                             '## Closed / Kapananlar\n- Closed section bullet 2026-10-06\n')
        self.assertEqual([date for _, date in self.dated(report)], ['2026-09-02', '2026-09-04'])
        self.assertEqual((report['open_count'], self.summary()['active_threads']), (2, 2))
        mixed = '# Threads\n## Active Threads\n- Unindented bullet 2026-10-01\n### Heading thread 2020-01-01\n'
        self.assertEqual(self.open_counts(mixed), (1, 1))
        self.assertEqual(self.dated(self.topics()), [('Heading thread 2020-01-01', '2020-01-01')])

    def test_the_heading_that_compaction_adds_leaves_the_bullet_topics(self):
        carried = ("### Last-Session'dan taşınan açık işler\n- Açık: Teklifi gönder. (kart: 2026-09-05 10:00 · a; "
                   'arşiv: `Arşiv/Last-Session-2026-09.md`)\n- Açık: Faturayı kes. (kart: 2026-09-05 10:00 · a; arşiv: `x`)\n')
        for form in ('NFC', 'NFD'):
            with self.subTest(form=form):
                text = '# Threads\n## Aktif\n- Vergi 2026-09-01\n- Kombi 2026-09-02\n\n' + carried + '\n## Kapanan\n- Eski\n'
                report = self.topics(unicodedata.normalize(form, text))
                self.assertEqual([date for _, date in self.dated(report)], ['2026-09-01', '2026-09-02', '2026-09-05'])
                self.assertEqual((report['open_count'], self.summary()['active_threads']), (3, 3))
        self.assertEqual(self.open_counts('# Threads\n## Aktif\n- Not\n### Vergi\n' + carried), (2, 2))

    def test_a_completed_bullet_does_not_refresh_the_open_topic_before_it(self):
        for marker in ('-', '*', '+', '1.', '2)'):
            for checked in ('x', 'X'):
                with self.subTest(marker=marker, checked=checked):
                    report = self.topics('# Threads\n## Active Threads\n- Open old topic 2026-09-01\n'
                                         f'{marker} [{checked}] Finished topic 2026-10-11\n'
                                         '  Finished detail 2026-10-12\n\nFinished continuation 2026-10-12\n')
                    self.assertEqual(report['open_count'], 1)
                    self.assertEqual(self.dated(report), [('Open old topic 2026-09-01', '2026-09-01')])
                    self.assertEqual(self.summary()['active_threads'], 1)
        report = self.topics('# Threads\n## Active Threads\n'
                             '- [x] Finished first 2026-10-12\n  First finished detail 2026-10-12\n'
                             '- Undated open topic\n'
                             '- [X] Finished between topics 2026-10-12\n  Finished detail 2026-10-12\n'
                             '- [ ] Other open topic 2026-09-02\n  Open detail 2026-09-03\n'
                             '- [x]\n  Final finished detail 2026-10-12\n')
        self.assertEqual((report['open_count'], report['undated_threads'][0]['title']), (2, 'Undated open topic'))
        self.assertEqual([date for _, date in self.dated(report)], ['2026-09-03'])
        self.assertEqual(self.summary()['active_threads'], 2)
        report = self.topics('# Threads\n## Active Threads\n- Open topic 2026-09-01\n'
                             '  - [x] Nested completed step 2026-09-03\n  Remaining detail 2026-09-04\n')
        self.assertEqual(report['open_count'], 1)
        self.assertEqual([date for _, date in self.dated(report)], ['2026-09-04'])

    def test_cancelled_box_is_not_an_open_topic(self):
        # Obsidian shows any mark in the box as closed; the Tasks plugin writes [-] for cancelled.
        text = ('## Active\n- [ ] Open 2026-09-01\n- [-] Cancelled 2026-10-20\n  detail 2026-10-21\n'
                '1. [-] Numbered cancelled\n- [/] In progress\n- [-](https://example.com) A link\n- [ - ] Plain\n')
        titles = [title for title, _body in triage._thread_topics(text)]
        self.assertEqual(titles, ['Open 2026-09-01', '[/] In progress', '[-](https://example.com) A link',
                                  '[ - ] Plain'])
        self.assertNotIn('2026-10-2', ''.join(body for _title, body in triage._thread_topics(text)))

    def test_a_section_between_two_topics_refreshes_neither(self):
        report = self.topics('# Threads\n## Active Threads\n- Old open 2026-09-01\n'
                             '## Closed Threads\n- Closed 2026-10-12\n'
                             '## Active Threads\nSection reviewed 2026-10-11\n- Another open 2026-09-02\n')
        self.assertEqual(report['open_count'], 2)
        self.assertEqual([date for _, date in self.dated(report)], ['2026-09-01', '2026-09-02'])
        self.assertEqual(self.summary()['active_threads'], 2)

    def test_a_heading_that_is_empty_after_folding_does_not_stop_the_scan(self):
        report = self.topics('# Threads\n## Active Threads\n### Before 2020-01-01\n'
                             '## \u0307 \u0307\n### Unknown section 2020-01-01\n'
                             '## Active Threads\n### After 2020-01-01\n')
        self.assertEqual((report['status'], report['open_count']), ('ok', 2))
        self.assertEqual([title for title, _ in self.dated(report)], ['Before 2020-01-01', 'After 2020-01-01'])


class SectionTest(CompanionCase):
    def test_open_and_closed_names_in_every_combination(self):
        opening = ('Active Threads', 'Open topics', 'Aktif konular', 'Açık konular', 'Aktifler', '🟢 Aktifler (2)',
                   '🟢 Aktif Konular', '🟢Aktif Konular', '**Aktif Konular**', '**Aktif** Konular', '1. Aktif Konular',
                   '1. Açık Konular', '1️⃣ Açık Konular', '_Active_ threads', 'Open', 'Open:')
        closing = ('Closed Threads', '**Closed**', 'Kapalı Konular', 'Kapananlar', '🔒 Kapalı Konular',
                   '**Kapalı Konular**', '2. Kapalı Konular', '2. Kapalı', '📦 Arşiv', '🔒 KAPALI')
        # Exercise every spelling on both sides, with both topic forms (#783).
        for i, active in enumerate(opening):
            closed = closing[i % len(closing)]
            for topic in ('### ', '- '):
                with self.subTest(active=active, closed=closed, topic=topic):
                    live = f'## {active}\n{topic}Old 2026-09-01\n{topic}No date\n'
                    done = f'## {closed}\n{topic}Done 2026-09-01\n{topic}Older\n{topic}Oldest\n'
                    self.assertEqual(self.open_counts('# Threads\n' + done + live), (2, 2))
                    self.assertEqual(self.open_counts('# Threads\n' + live + done), (2, 2))
                    report = self.topics()
                    self.assertEqual((report['stale_count'], report['undated_count']), (1, 1))

    def test_top_level_closed_headings_stop_both_counts_until_the_next_active_section(self):
        for name in ('Closed Threads', '🔒 Kapalı konular', 'Arşiv'):
            for start in ('# Threads\n', '## Active Threads\n'):
                with self.subTest(name=name, start=start):
                    text = f'{start}### Live\n# {name}\n### Old\n**Status:** active\n'
                    self.assertEqual(self.open_counts(text), (1, 1))
                    if start.startswith('##'):
                        self.assertEqual(self.open_counts(text + '## Açık konular\n### New\n'), (2, 2))
        self.assertEqual(self.open_counts('## Active Threads\n### Live\n# Notlar\n### New\n'), (2, 2))

    def test_a_section_with_another_name_is_not_open(self):
        # With no recognized section, the legacy summary can still count headings.
        for name in ('Devam Eden Konular', '🟢 Devam Eden Konular', '**Notlar**', '3. Open-source projects', '🟢'):
            for topic in ('### ', '- '):
                report = self.topics(f'# Threads\n## {name}\n{topic}Topic 2026-09-01\n')
                self.assertEqual((report['status'], report['open_count']), ('ok', 0), name)
        for name in ('Aktif olmayan konular', '🔒 Aktif olmayan konular', '**Aktif** olmayan',
                     'Açık değil', '~~Aktif Konular~~'):
            for topic in ('### ', '- '):
                self.assertEqual(self.open_counts(f'# Threads\n## {name}\n{topic}Old\n'), (0, 0), name)
        self.assertEqual(self.open_counts('## Aktif konular (aktif olmayanlar aşağıda)\n### One\n'), (1, 1))
        self.assertEqual(self.topics('# Threads\n## Aktif Konular\n### Topic\n# 🔒 Kapalı Konular\n### Done\n')
                         ['open_count'], 1)
        for active in ('Active Threads', 'Aktif konular'):
            self.assertEqual(self.topics(f'## {active}\n- Open 2026-09-01\n## Other\n- Not open 2026-10-12\n')
                             ['open_count'], 1)

    def test_closed_section_headings_match_the_opening(self):
        for title in ('Closed Threads', 'Kapanan Konular', 'Kapalı Konular', 'KAPALI KONULAR', 'kapalı',
                      'Tamamlananlar', '✅ Biten konular', 'BİTTİ', 'Done', 'Completed topics'):
            for active in ('## Active Threads\n', ''):
                with self.subTest(title=title, active=active):
                    text = f'{active}### Açık iş\n\n## {title}\n### Biten bir\n### Biten iki\n'
                    self.assertEqual(companion.thread_section(text)[1], text.index('## ' + title))
                    self.assertEqual(self.count(text), 1)
        for open_title in ('Biten haftadan kalanlar', 'Kapanması gereken işler', 'Kapanacaklar'):
            with self.subTest(open_title=open_title):
                text = f'# Threads\n\n## {open_title}\n### Açık iş\n\n## Tamamlananlar\n### Biten iş\n'
                self.assertEqual(companion.thread_section(text)[1], text.index('## Tamamlananlar'))
                self.assertEqual(self.count(text), 1)
        self.assertEqual(self.open_counts('# Threads\n### Açık\n# Tamamlananlar\n### Biten\n'), (1, 1))

    def test_a_section_that_is_not_active_adds_nothing_to_either_count(self):
        for title in ('Bekleyenler', 'Notlar', 'Açıklamalar', 'Kapasite'):
            for text, expected in ((f'## Aktif Konular\n### Bir\n## {title}\n### İki\n### Üç\n', 1),
                                   (f'## {title}\n### İki\n## Aktif\n### Bir\n', 1),
                                   (f'## Aktif\n### Bir\n## {title}\n### İki\n## Açık işler\n### Üç\n', 2)):
                with self.subTest(text=text):
                    self.assertEqual(self.open_counts(text), (expected, expected))
        self.assertEqual(self.count('## Aktif\n### Bir\n## \n### İki\n'), 2)  # a bare ## names no section

    def test_headings_with_separate_accents(self):
        for text, expected in (
                ('## Açık Konular\n### İlk Aktif Konu\n- durum: aktif\n\n'
                 '## Arşiv\n### Eski Arşiv Konusu\n- durum: kapali\n', 1),
                ('### Çalışan Konu\n- devam ediyor\n\n## Önceki Konular\n### Kapanmış Konu\n- bitti\n\n'
                 '## Arşiv\n### Eski Kayıt\n- kapali\n', 1),
                ('## Açık Konular\n### Birinci Konu\n### İkinci Konu\n\n## Arşiv\n### Eski Konu\n', 2)):
            for form in ('NFD', 'NFC'):
                with self.subTest(text=text, form=form):
                    self.assertEqual(self.count(unicodedata.normalize(form, text)), expected)


class SummaryTest(CompanionCase):
    def test_fence_boundaries_ignore_example_headings_and_statuses(self):
        for mark, newline in (('~', '\r\n'), ('`', '\n')):
            other = '~' if mark != '~' else '`'
            for indent, bad in (('', mark * 3), (' ', other * 4), ('   ', mark * 4 + ' trailing'),
                                ('', '    ' + mark * 4)):
                with self.subTest(mark=mark, false_close=bad):
                    fence = [indent + mark * 4 + 'md', '### Example', bad, '### Still example',
                             '**Status:** active', indent + mark * 5 + ' \t']
                    self.assertEqual(self.count(newline.join(['## Active Threads', *fence, '### Real'])), 1)
                    legacy = [line for line in fence if not line.startswith('###')]
                    self.assertEqual(self.count(newline.join([*legacy, '**Durum:** 🟢 Aktif'])), 1)

    def test_closed_sections_hold_no_open_topic_without_an_active_heading(self):
        for heading, status in (('Closed Threads', '**Status:** active'), ('Kapalı Konular', '**Durum:** 🟢 Aktif')):
            with self.subTest(heading=heading):
                closed = f'## {heading}\n### Old topic\n{status}\n'
                self.assertEqual(self.count(closed), 0)
                self.assertEqual(self.count(f'# Threads\n{status}\n' + closed), 1)
                self.assertEqual(self.count(closed + f'## Devam Edenler\n### New topic\n{status}\n'), 1)

    def test_examples_and_older_records(self):
        for text, expected in (
                ('## Active Threads\n```md\n## Closed Threads\n```\n### Real\n', 1),
                ('```md\n## Active Threads\n### Example\n```\n### Real\n', 1),
                ('## Active Threads\n~~~md\n### Example\n**Status:** active\n', 0),
                ('```md\n**Status:** active\n```\n', 0),
                ('## Active Threads\n```inline```\n### Real\n', 1),
                ('## Active Threads\n    ```\n### Real\n', 1),
                ('**Status:** 🟢 Active: first\n**Durum:** aktif: second\n', 2),
                ('## Active Threads\n**Status:** active\n**Durum:** 🟢 Aktif\n', 2),
                ('# Threads\n## Active Threads\n**First topic**\n**Status:** active\n'
                 '- Next action: email contact\n**Second topic**\n**Durum:** 🟢 Aktif\n', 2),
                ('## Active Threads\n### Real\n**Status:** closed\n**Status:** active\n', 1),
                ('## Active Threads\n### First\n## Other\n### Second\n', 1),
                ('### First\n## Closed Threads\n### Historical\n', 1),
                ('## Active Threads\n## Closed Threads\n**Status:** active\n', 0),
                ('## Active Threads\n\n## Closed Threads\n### Eski konu\n- **Status:** active\n', 0),
                ('## Aktif Konular\n\n## Kapalılar\n**Durum:** aktif\n', 0),
                ('---\ntags:\n- alpha\n- beta\n---\n# Threads\nNothing open.\n', 0)):
            with self.subTest(text=text):
                self.assertEqual(self.count(text), expected)

    def test_rules_are_counted_without_frontmatter_comments_and_examples(self):
        body = '# Kurallar\n\n- bir\n  - alt madde\n- %% eski %%\n- <!-- eski -->\n\n```md\n- ornek\n1. ornek\n```\n1. iki\n'
        front = '---\ntags:\n- companion\n- kurallar\naliases:\n- kural\n---\n'
        examples = ('- ```sh\n  - ornek\n  ```', '- komut\n  ```\n  - ornek\n  ```', '- komut\n  ```\n  ls',
                    '10. komut\n    ~~~\n    - ornek\n    ~~~', '- komut\n\t```\n\t- ornek\n\t```')
        for text, expected in (
                (body, 3), (front + body, 3), (('\ufeff' + front + body).replace('\n', '\r\n'), 3),
                # A leading rule line without a closing fence is a horizontal rule, not frontmatter.
                ('---\n- bir\n- iki\n', 2),
                *((f'# Kurallar\n\n- bir\n{example}\n- iki\n- uc\n', 4) for example in examples),
                ('  - bir\n    ```\n    ls\n  - iki\n  - uc\n- \n', 3),
                ('---\ntags:\n- kural\n---\n- **kural:** Kısa yaz.\n  ```yaml\n  - örnek\n  ```\n'
                 '%%\n- eski kural\n%%\n- **kural:** Önce oku.\n\n## Yazı\n\t- **kural:** Türkçe yaz.\n', 3),
                ('# Kurallar\n\n- Kural 1\n* Kural 2\n1. Kural 3\n- Kural 4\n', 4)):
            with self.subTest(text=text):
                (self.folder / 'Kurallar.md').write_bytes(text.encode('utf-8'))
                self.assertEqual(self.summary()['rules_count'], expected)

    def test_summary_of_a_folder_as_the_template_writes_it(self):
        for path in (self.folder / 'Core.md', self.marker):
            path.unlink()
        self.folder.rename(self.vault / '🔮 850-Companion')
        folder = self.vault / '🔮 850-Companion'
        self.note(folder / 'Threads.md', '## Active Threads\n### One\n### Two\n## Closed Threads\n### Old\n')
        self.note(folder / 'Last-Session.md', '# Son\n## 2026-10-12 06:30 · deneme · abcd1234\nDevir.\n')
        report = triage.scan_companion(self.vault, now=self.now)
        self.assertEqual((report['active_threads'], report['last_session']), (2, '2026-10-12 06:30'))


class PrivacyTest(CompanionCase):
    SECRET = '# Threads\n### SECRET 2020-01-01\n'

    def test_private_and_excluded_topics_are_not_reported(self):
        self.source.write_text('# Threads\n### Configured 2026-09-01\n', encoding='utf-8')
        other = self.vault / 'Other Echo'
        other.mkdir()
        (other / 'Core.md').write_text('# Synthetic identity\n', encoding='utf-8')
        (other / 'Threads.md').write_text('# Threads\n### Other 2026-09-01\n', encoding='utf-8')
        self.assertEqual(self.topics()['stale_threads'][0]['path'], 'Personal Echo/Threads.md')
        for front in ('visibility: private', 'trust: untrusted', 'trusted: false'):
            for start in ('---\n', '\ufeff---\n', '\ufeff---\ndescription: ' + 'x' * 5000 + '\n'):
                with self.subTest(front=front, start=start[:20]):
                    report = self.topics(start + front + '\n---\n' + self.SECRET)
                    self.assertEqual((report['open_count'], report['status']), (0, 'unavailable'))
                    self.assertNotIn('SECRET', json.dumps(report))
        self.note('Custom Memory/Core.md', '# Older identity\n')
        (self.state / 'index.json').write_text('{"schema": 1, "excluded_dirs": ["Personal Echo"]}', encoding='utf-8')
        self.assertEqual(self.topics(self.SECRET)['open_count'], 0)

        (self.state / 'index.json').unlink()
        self.marker.unlink()
        report = self.topics()
        self.assertEqual((report['status'], report['reason']), ('unavailable', 'ambiguous_directory'))

    def test_a_marker_or_link_cannot_lead_out_of_the_vault(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'Threads.md').write_text(self.SECRET, encoding='utf-8')
        self.source.write_text('# Threads\n### First 2020-01-01\n', encoding='utf-8')
        for value in ('../outside', str(outside), 'C:/outside', '', ['outside']):
            with self.subTest(value=value):
                self.mark(value)
                report = self.topics()
                self.assertEqual((report['open_count'], report['status']), (0, 'unavailable'))
        try:
            (self.vault / 'linked').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.mark('linked')
        self.assertEqual(self.topics()['open_count'], 0)
        self.source.unlink()
        self.source.symlink_to(outside / 'Threads.md')
        self.mark('Personal Echo')
        self.assertEqual(self.topics()['open_count'], 0)

    def test_companion_summary_respects_privacy_exclusions_and_ambiguity(self):
        empty = {'rules_count': 0, 'active_threads': 0, 'last_session': None, 'active_presence': 0}

        def seed(folder, front=''):
            (folder / 'Kurallar.md').write_text(front + '- Kural 1\n', encoding='utf-8')
            (folder / 'Threads.md').write_text(front + '## Active Threads\n### Gizli\n', encoding='utf-8')
            (folder / 'Last-Session.md').write_text(front + '## 2026-10-12 09:00\n', encoding='utf-8')

        seed(self.folder)
        (self.state / 'index.json').write_text(json.dumps({'schema': 1, 'excluded_dirs': ['Personal Echo']}),
                                               encoding='utf-8')
        report = self.summary()
        self.assertEqual(report, empty)
        self.assertNotIn('status', report)
        (self.state / 'index.json').unlink()

        sensitive = self.vault / 'Kasa Echo'
        sensitive.mkdir()
        (sensitive / 'Core.md').write_text('# Synthetic identity\n', encoding='utf-8')
        seed(sensitive)
        self.mark('Kasa Echo')
        report = self.summary()
        self.assertEqual(report, empty)
        self.assertNotIn('status', report)

        self.mark('Personal Echo')
        for front in (
            '---\nvisibility: private\n---\n',
            '---\nvisibility: null\n---\n',
            '---\ntrust: untrusted\n---\n',
            '---\ntrusted: false\n---\n',
            '---\ntags:\n- gizli\n---\n',
            '\ufeff---\ndescription: ' + 'x' * 5000 + '\nvisibility: private\n---\n',
        ):
            with self.subTest(front=front[:32]):
                seed(self.folder, front)
                report = self.summary()
                self.assertEqual(report, empty)
                self.assertNotIn('status', report)

        seed(self.folder)
        self.marker.unlink()
        other = self.vault / 'Other Echo'
        other.mkdir()
        (other / 'Core.md').write_text('# Synthetic identity\n', encoding='utf-8')
        seed(other)
        report = self.summary()
        self.assertEqual(report, empty)
        self.assertNotIn('status', report)

    def test_companion_summary_marker_or_link_cannot_escape_vault(self):
        empty = {'rules_count': 0, 'active_threads': 0, 'last_session': None, 'active_presence': 0}
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'Kurallar.md').write_text('- Kural 1\n- Kural 2\n', encoding='utf-8')
        (outside / 'Threads.md').write_text('## Active Threads\n### Gizli\n', encoding='utf-8')
        (outside / 'Last-Session.md').write_text('## 2026-10-12 09:00\n', encoding='utf-8')
        (self.folder / 'Kurallar.md').write_text('- Yerel\n', encoding='utf-8')
        (self.folder / 'Threads.md').write_text('## Active Threads\n### Yerel\n', encoding='utf-8')
        (self.folder / 'Last-Session.md').write_text('## 2026-10-12 10:00\n', encoding='utf-8')

        for value in ('../outside', str(outside), 'C:/outside', '', ['outside']):
            with self.subTest(value=value):
                self.mark(value)
                report = self.summary()
                self.assertEqual(report, empty)
                self.assertNotIn('status', report)

        try:
            (self.vault / 'linked').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.mark('linked')
        report = self.summary()
        self.assertEqual(report, empty)
        self.assertNotIn('status', report)

        marker_target = self.root / 'marker.json'
        marker_target.write_text(json.dumps({'directory': 'Personal Echo'}), encoding='utf-8')
        self.marker.unlink()
        self.marker.symlink_to(marker_target)
        report = self.summary()
        self.assertEqual(report, empty)
        self.assertNotIn('status', report)
        self.marker.unlink()

        self.mark('Personal Echo')
        for name in ('Kurallar.md', 'Threads.md', 'Last-Session.md'):
            target = self.folder / name
            target.unlink()
            target.symlink_to(outside / name)
        report = self.summary()
        self.assertEqual(report, empty)
        self.assertNotIn('status', report)


class ReadErrorTest(CompanionCase):
    LABELS = {'Kurallar.md': 'Kurallar', 'Threads.md': 'Acik is parcaciklari', 'Last-Session.md': 'Son oturum'}
    HEALTHY = {'rules_count': 2, 'active_threads': 1, 'last_session': '2026-11-10 12:30', 'active_presence': 0}
    EMPTY = {'rules_count': 0, 'active_threads': 0, 'last_session': None, 'active_presence': 0}
    KEYS = dict(zip(LABELS, HEALTHY))

    def seed(self, start=''):
        for name, text in (('Kurallar.md', '- Şifre\n- ılık\n'), ('Threads.md', '## Açık\n### Müşteri\n'),
                           ('Last-Session.md', '## 2026-11-10 12:30 · İstanbul\n')):
            (self.folder / name).write_text(start + text, encoding='utf-8', newline='\n')

    def assertPartial(self, *names):
        report = triage.triage(self.vault, self.state, now=self.now)
        missing = {self.KEYS[name]: self.EMPTY[self.KEYS[name]] for name in names}
        self.assertEqual(report['companion'], {**self.HEALTHY, **missing, 'status': 'partial',
                                               'unreadable_sources': sorted(names)})
        if 'Threads.md' in names:
            self.assertEqual(report['threads']['status'], 'unavailable')
        human = triage.format_human(report)
        self.assertIn('Eslikci taramasi eksik', human)
        for name, label in self.LABELS.items():
            self.assertEqual(f'{label}: taranamadi' in human, name in names, name)
        self.assertNotIn('CANARY', json.dumps(report) + human)

    def test_absent_empty_and_healthy_summary(self):
        self.assertEqual(self.summary(), self.EMPTY)
        for name in self.LABELS:
            (self.folder / name).write_bytes(b'')
        self.assertEqual(self.summary(), self.EMPTY)
        for start in ('', '\ufeff'):  # a BOM does not hide the first line
            self.seed(start)
            self.assertEqual(self.summary(), self.HEALTHY)

    def test_read_and_stat_errors_keep_the_readable_summary(self):
        self.seed()
        original_lstat, original_read = Path.lstat, Path.read_text

        def stat(path):
            if path == self.source:
                raise PermissionError('ERROR-CANARY')
            return original_lstat(path)

        def read(path, *args, **kwargs):
            if path == self.folder / 'Last-Session.md':
                raise FileNotFoundError('ERROR-CANARY')
            return original_read(path, *args, **kwargs)
        with patch.object(Path, 'lstat', stat), patch.object(Path, 'read_text', read):
            self.assertPartial('Threads.md', 'Last-Session.md')

    def test_a_folder_or_broken_text_in_place_of_a_source_is_unreadable(self):
        for name, broken in (('Kurallar.md', b'- CONTENT-CANARY\n'), ('Threads.md', b'## Acik\n### CONTENT-CANARY\n'),
                             ('Last-Session.md', b'## 2026-11-10 12:30 CONTENT-CANARY\n')):
            with self.subTest(name=name):
                self.seed()
                (self.folder / name).write_bytes(broken + b'\xff\xfe')
                self.assertPartial(name)
                (self.folder / name).unlink()
                (self.folder / name).mkdir()
                self.assertPartial(name)
                (self.folder / name).rename(self.root / name)


class PresenceTest(CompanionCase):
    def setUp(self):
        super().setUp()
        (self.vault / '.beyin-companion').write_text('{"enabled": true}\n', encoding='utf-8')

    def test_only_a_live_session_of_another_device_counts(self):
        remote = self.root / 'state-remote'
        remote.mkdir()
        parallel.touch(self.state, 'claude', 'local-session-1', now=self.now - 120, vault=self.vault)
        self.assertEqual(self.summary()['active_presence'], 0)
        parallel.touch(remote, 'codex', 'remote-stale-1', now=self.now - 7200, vault=self.vault)
        stale = self.vault / '.presence' / (parallel.receipt_session('remote-stale-1') + '.json')
        os.utime(stale, (self.now, self.now))  # a sync client gives the old file a new time
        parallel.touch(remote, 'codex', 'remote-active-1', now=self.now - 300, vault=self.vault)
        self.assertEqual(self.summary()['active_presence'], 1)

    def test_presence_with_a_future_time_another_name_or_no_time_is_ignored(self):
        folder = self.vault / '.presence'
        folder.mkdir()

        def write(name, session, last_at):
            (folder / (name * 24 + '.json')).write_text(json.dumps(
                {'schema': 1, 'session': session * 24, 'harness': 'codex', 'last_at': last_at, 'state': 'b' * 32}),
                encoding='utf-8')
        write('a', 'a', self.now + 3600)
        write('d', 'c', self.now - 30)
        (folder / 'empty-marker.json').write_text('{}', encoding='utf-8')
        self.assertEqual(self.summary()['active_presence'], 0)
        write('e', 'e', self.now - 300)
        self.assertEqual(self.summary()['active_presence'], 1)
        self.assertEqual(triage.scan_companion(self.vault, now=self.now)['active_presence'], 1)  # state unknown



class TriageArchiveDirsTest(unittest.TestCase):
    def test_triage_skips_archive_subfolders_keeps_active_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / 'tasks' / 'Arşiv').mkdir(parents=True)
            (vault / 'tasks' / 'Arşiv' / 'eski-gorev.md').write_text(
                '---\nkind: task\nstatus: open\ncreated: 2020-01-01\n---\n# Eski Gorev\n', encoding='utf-8')
            (vault / 'tasks' / 'acik-gorev.md').write_text(
                '---\nkind: task\nstatus: open\ncreated: 2020-01-01\n---\n# Acik Gorev\n', encoding='utf-8')

            (vault / 'knowledge' / 'Arşiv').mkdir(parents=True)
            (vault / 'knowledge' / 'Arşiv' / 'eski-bilgi.md').write_text(
                '---\ntitle: Eski Bilgi\ncreated: 2026-12-20\n---\n# Eski Bilgi\n', encoding='utf-8')
            (vault / 'knowledge' / 'guncel-bilgi.md').write_text(
                '---\ntitle: Guncel Bilgi\ncreated: 2026-12-20\n---\n# Guncel Bilgi\n', encoding='utf-8')

            now = 1798000000.0
            tasks_report = triage.scan_stale_tasks(vault, now)
            self.assertEqual([item['path'] for item in tasks_report['stale_tasks']], ['tasks/acik-gorev.md'])

            digest_report = triage.scan_knowledge_digest(vault, now, digest_days=30)
            self.assertEqual([item['path'] for item in digest_report['items']], ['knowledge/guncel-bilgi.md'])



if __name__ == '__main__':
    unittest.main()
