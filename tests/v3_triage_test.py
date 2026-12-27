"""Unit tests for triage and digestion routines (Issue #288 Item 3)."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE_SCRIPTS = str(ROOT / 'template/.claude/scripts')
if _TEMPLATE_SCRIPTS not in sys.path:
    sys.path.insert(0, _TEMPLATE_SCRIPTS)
_SCRIPTS = str(ROOT / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.append(_SCRIPTS)

import beyin_v3_triage as triage_module
import beyin_v3_hygiene as hygiene_module
from beyin_entry import human_result
from tests.v3_package_helpers import ScratchDirectory, inherited_env, isolated_env, run_installer


class TriageTest(unittest.TestCase):
    def test_flat_yaml_values_match_sync_parser(self):
        # A `#` starts a YAML comment only after whitespace; quotes inside a value are text.
        from beyin_v3_sync import parse
        lines = ['title: C# notları', 'baslik: "Bekir\'in planı" # yorum', "durum: Bekir's plan",
                 'status: done # bitti', 'type:', 'tur: 2 # high']
        text = '---\n' + '\n'.join(lines) + '\n---\nGövde\n'
        expected = {'title': 'C# notları', 'baslik': "Bekir'in planı", 'durum': "Bekir's plan",
                    'status': 'done', 'type': '', 'tur': '2'}
        metadata, _ = parse(text)
        self.assertEqual({key: '' if value is None else str(value) for key, value in metadata.items()},
                         expected)
        self.assertEqual(triage_module._front_values(text, tuple(expected), fold_values=False), expected)
        self.assertEqual(hygiene_module._front_values(text, tuple(expected)),
                         {key: hygiene_module.fold(value) for key, value in expected.items()})

    def test_frontmatter_reader_never_consumes_unbounded_body(self):
        import io
        from unittest.mock import Mock
        limit = 1024 * 1024
        for separator in ('\n', '\x85', '\u2028', '\u2029', '\v'):
            for visibility in ('private', 'public', 'internal'):
                with self.subTest(separator=separator, visibility=visibility):
                    reads = []
                    class BoundedReader(io.StringIO):
                        def readline(self, size=-1):
                            self_check.assertGreater(size, 0)
                            self_check.assertLessEqual(size, limit + 1)
                            value = super().readline(size)
                            reads.append(len(value))
                            return value
                    self_check = self
                    text = separator.join(('---', 'visibility: ' + visibility, '---', '')) + 'x' * (2 * limit)
                    path = Mock()
                    path.open.return_value = BoundedReader(text)
                    self.assertEqual(triage_module._scan_front_values(path, ('visibility',)),
                                     {'visibility': visibility})
                    self.assertLessEqual(sum(reads), limit + 1)

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-triage-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = (Path(self.tmp.name) / 'vault').resolve()
        self.vault.mkdir()
        self.state = (Path(self.tmp.name) / 'state').resolve()
        self.state.mkdir()

        # Initialize mock runtime for beyin.py entry tests
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state), 'schema': 1}), encoding='utf-8')
        (self.vault / '.beyin-version').write_text('3.10.0\n', encoding='utf-8')
        shutil.copy2(ROOT / 'scripts/beyin_entry.py', self.vault / 'beyin.py')

        claude_scripts = self.vault / '.claude' / 'scripts'
        claude_scripts.mkdir(parents=True)
        shutil.copy2(ROOT / 'scripts/beyin_v3.py', claude_scripts / 'beyin_v3_cli.py')
        for f in (ROOT / 'template/.claude/scripts').glob('*.py'):
            shutil.copy2(f, claude_scripts / f.name)

        # Reference timestamp: 2026-10-12 12:00:00 UTC
        self.now = datetime(2026, 10, 12, 12, 0, 0, tzinfo=timezone.utc).timestamp()

    def set_age(self, path: Path, days: float):
        t = self.now - (days * 86400)
        os.utime(path, (t, t))

    def thread_source(self, text, directory='Personal Echo', marker=False):
        target = self.vault / directory
        target.mkdir(parents=True, exist_ok=True)
        (target / 'Core.md').write_text('# Synthetic identity\n', encoding='utf-8')
        source = target / 'Threads.md'
        source.write_text(text, encoding='utf-8')
        if marker:
            (self.state / 'companion-bootstrap.json').write_text(json.dumps({'directory': directory}), encoding='utf-8')
        return source

    def test_thread_report_survives_a_date_outside_local_timestamp_range(self):
        self.thread_source('# Threads\n## Active Threads\n### Topic\n1900-01-01 and 2026-09-01\n')
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual(report['open_count'], 1)
        self.assertEqual([row['last_date'] for row in report['stale_threads']], ['2026-09-01'])

    def test_unsupported_local_timestamps_are_ignored_in_each_date_format(self):
        from unittest.mock import patch
        with patch.object(triage_module, 'datetime') as dates:
            dates.return_value.timestamp.side_effect = OSError('outside platform range')
            for value in ('1900-01-01', '01.01.1900', '1900/01/01'):
                with self.subTest(value=value):
                    self.assertIsNone(triage_module._parse_timestamp(value))

    def test_threads_in_comments_and_item_code_are_not_topics(self):
        for hidden in ('<!--\n### Örnek konu\n2020-01-01\n-->', '%%\n### Eski konu\n\n### Daha eski\n%%',
                       '- ```md\n  ### Örnek\n  ```'):
            with self.subTest(hidden=hidden):
                self.thread_source(f'# Threads\n## Active Threads\n### Taşınma ###\n{hidden}\n2026-10-10 anahtar\n'
                                   '### Vergi <!-- kart -->\n2026-10-11\n')
                report = triage_module.scan_stale_threads(self.vault, self.now, stale_days=0, state=self.state)
                self.assertEqual([(row['title'], row['last_date']) for row in report['stale_threads']],
                                 [('Taşınma', '2026-10-10'), ('Vergi', '2026-10-11')])
                self.assertEqual(triage_module.scan_companion(self.vault, self.state)['active_threads'], 2)

    def test_indented_dates_and_headings_belong_to_their_topic(self):
        self.thread_source('# Threads\n## Active Threads\n### Kira\n\t- 2026-10-02: ev sahibiyle konuşuldu\n')
        report = triage_module.scan_stale_threads(self.vault, self.now, stale_days=0, state=self.state)
        self.assertEqual([(row['title'], row['last_date']) for row in report['stale_threads']], [('Kira', '2026-10-02')])
        self.thread_source('# Threads\n## Active Threads\n- Kira\n  ### Alt not\n  2026-10-02\n- Vergi\n')
        report = triage_module.scan_stale_threads(self.vault, self.now, stale_days=0, state=self.state)
        self.assertEqual([row['title'] for row in report['stale_threads'] + report['undated_threads']], ['Kira', 'Vergi'])

    def test_properties_comments_and_code_are_not_rules(self):
        rules = self.thread_source('# Threads\n').with_name('Kurallar.md')
        rules.write_text('---\ntags:\n- kural\n---\n- **kural:** Kısa yaz.\n  ```yaml\n  - örnek\n  ```\n'
                         '%%\n- eski kural\n%%\n- **kural:** Önce oku.\n\n## Yazı\n\t- **kural:** Türkçe yaz.\n', encoding='utf-8')
        self.assertEqual(triage_module.scan_companion(self.vault, self.state)['rules_count'], 3)

    def test_thread_dates_are_latest_valid_iso_mentions_never_mtime(self):
        source = self.thread_source('# Threads\n## Active Threads\n'
            '### Old topic (2026-09-01)\nUpdated 2026-09-27. Invalid 2026-99-01.\n'
            '### Fresh 2026-10-11\n##   \nOld reference 2020-01-01.\n'
            '### Undated\n28 Ekim; invalid 2026-02-30 and 12026-10-01.\n'
            '### Future 2027-01-01\n'
            '## Closed Threads\n### Closed 2020-01-01\n')
        before = source.read_bytes()
        self.set_age(source, 1000)
        report = triage_module.scan_stale_threads(self.vault, self.now, stale_days=14, state=self.state)
        self.assertEqual((report['open_count'], report['stale_count'], report['undated_count']), (4, 1, 1))
        self.assertEqual(report['stale_threads'][0]['last_date'], '2026-09-27')
        self.assertEqual(report['stale_threads'][0]['title'], 'Old topic (2026-09-01)')
        self.assertIsNone(report['undated_threads'][0]['age_days'])
        self.assertIsNone(report['undated_threads'][0]['last_date'])
        self.set_age(source, 0)
        self.assertEqual(report, triage_module.scan_stale_threads(self.vault, self.now, state=self.state))
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(triage_module.scan_stale_threads(self.vault, self.now, stale_days=16, state=self.state)['stale_count'], 0)

    def test_thread_dates_written_out_or_dotted_count(self):
        self.thread_source('# Threads\n## Active Threads\n### A\n- 1 Eylül 2026: başladı\n- 02.09.2026: arandı\n'
                           '### B\n- 11.10.2026: yeni\n### C\n- 25.12: yılsız\n')
        report = triage_module.scan_stale_threads(self.vault, self.now, stale_days=14, state=self.state)
        self.assertEqual([(row['title'], row['last_date']) for row in report['stale_threads']], [('A', '2026-09-02')])
        self.assertEqual([row['title'] for row in report['undated_threads']], ['C'])

    def test_thread_parser_ignores_fences_and_closed_sections(self):
        self.thread_source('# Threads\n## Açık konular\n### Real 2026-09-01\n'
            '```md\n### Fake 2026-10-12\n## Closed Threads\n```\n'
            '~~~~text\n### Fake too 2026-10-12\n~~~\n2026-10-12\n~~~~\n'
            '## Kapalı konular\n### Private history 2020-01-01\n'
            '## ActiveAgain\n### Not an active section 2020-01-01\n'
            '## Aktif konular\n### Second\n```inline```\nUpdated 2026-09-02\n')
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual(report['open_count'], 2)
        self.assertEqual([r['last_date'] for r in report['stale_threads']], ['2026-09-01', '2026-09-02'])

    def test_bullet_threads_counting_and_parsing_issue_783(self):
        # Test counting top-level list items when no ### headings exist, respecting active sections, ignoring - [x], counting - [ ] and plain bullets, merging nested sub-bullets into body, mixed ### + bullets counting ONLY ###, and fenced code blocks ignored.
        content = (
            '# Threads\n'
            '## Active Threads\n'
            '- [x] Closed task 2026-10-01\n'
            '- [ ] Open task with checkbox 2026-10-02\n'
            '- **Örnek konu:** Açık iş 2026-10-03\n'
            '  - Nested sub-bullet detail 2026-10-04\n'
            '  - Another detail line\n'
            '```markdown\n'
            '- [ ] Fenced bullet should be ignored 2026-10-05\n'
            '```\n'
            '## Closed / Kapananlar\n'
            '- Closed section bullet 2026-10-06\n'
        )
        source = self.thread_source(content, 'Personal Echo', marker=True)
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        comp_report = triage_module.scan_companion(self.vault, state=self.state, now=self.now)

        # Should count exactly 2 threads (- [ ] and - **Örnek konu:**), ignoring - [x] and closed section
        self.assertEqual(report['open_count'], 2)
        self.assertEqual(comp_report['active_threads'], 2)

        # Test mixed ### headings + bullets: should count ONLY ### headings
        content_mixed = (
            '# Threads\n'
            '## Active Threads\n'
            '- Unindented bullet 2026-10-01\n'
            '### Heading thread 2020-01-01\n'
        )
        self.thread_source(content_mixed, 'Personal Echo', marker=True)
        report_mixed = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        comp_report_mixed = triage_module.scan_companion(self.vault, state=self.state, now=self.now)
        self.assertEqual(report_mixed['open_count'], 1)
        self.assertEqual(report_mixed['stale_threads'][0]['title'], 'Heading thread 2020-01-01')
        self.assertEqual(comp_report_mixed['active_threads'], 1)

    def test_completed_top_level_bullet_does_not_refresh_previous_open_topic(self):
        for marker in ('-', '*', '+', '1.', '2)'):
            for checked in ('x', 'X'):
                with self.subTest(marker=marker, checked=checked):
                    source = self.thread_source(
                        '# Threads\n## Active Threads\n'
                        '- Open old topic 2026-09-01\n'
                        f'{marker} [{checked}] Finished topic 2026-10-11\n'
                        '  Finished detail 2026-10-12\n'
                        '\nFinished continuation 2026-10-12\n', marker=True)
                    before = source.read_bytes()
                    report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
                    self.assertEqual((report['open_count'], report['stale_count']), (1, 1))
                    self.assertEqual(report['stale_threads'][0]['last_date'], '2026-09-01')
                    self.assertEqual(report['stale_threads'][0]['title'], 'Open old topic 2026-09-01')
                    self.assertEqual(triage_module.scan_companion(
                        self.vault, state=self.state, now=self.now)['active_threads'], 1)
                    self.assertEqual(source.read_bytes(), before)

    def test_completed_bullets_keep_adjacent_open_topics_separate(self):
        self.thread_source(
            '# Threads\n## Active Threads\n'
            '- [x] Finished first 2026-10-12\n'
            '  First finished detail 2026-10-12\n'
            '- Undated open topic\n'
            '- [X] Finished between topics 2026-10-12\n'
            '  Finished detail 2026-10-12\n'
            '- [ ] Other open topic 2026-09-02\n'
            '  Open detail 2026-09-03\n'
            '- [x]\n'
            '  Final finished detail 2026-10-12\n', marker=True)
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual((report['open_count'], report['stale_count'], report['undated_count']), (2, 1, 1))
        self.assertEqual(report['undated_threads'][0]['title'], 'Undated open topic')
        self.assertEqual(report['stale_threads'][0]['last_date'], '2026-09-03')
        self.assertEqual(triage_module.scan_companion(
            self.vault, state=self.state, now=self.now)['active_threads'], 2)

    def test_cancelled_box_is_not_an_open_topic(self):
        # Obsidian shows any mark in the box as closed; the Tasks plugin writes [-] for cancelled.
        text = ('## Active\n- [ ] Open 2026-09-01\n- [-] Cancelled 2026-10-20\n  detail 2026-10-21\n'
                '1. [-] Numbered cancelled\n- [/] In progress\n- [-](https://example.com) A link\n- [ - ] Plain\n')
        titles = [title for title, _body in triage_module._thread_topics(text)]
        self.assertEqual(titles, ['Open 2026-09-01', '[/] In progress', '[-](https://example.com) A link',
                                  '[ - ] Plain'])
        self.assertNotIn('2026-10-2', ''.join(body for _title, body in triage_module._thread_topics(text)))

    def test_nested_completed_bullet_remains_part_of_its_open_topic(self):
        self.thread_source(
            '# Threads\n## Active Threads\n'
            '- Open topic 2026-09-01\n'
            '  - [x] Nested completed step 2026-09-03\n'
            '  Remaining detail 2026-09-04\n', marker=True)
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual((report['open_count'], report['stale_count']), (1, 1))
        self.assertEqual(report['stale_threads'][0]['last_date'], '2026-09-04')

    def test_bullet_section_boundaries_do_not_refresh_previous_topic(self):
        source = self.thread_source(
            '# Threads\n## Active Threads\n- Old open 2026-09-01\n'
            '## Closed Threads\n- Closed 2026-10-12\n'
            '## Active Threads\nSection reviewed 2026-10-11\n'
            '- Another open 2026-09-02\n', marker=True)
        before = (source.read_bytes(), source.stat().st_mtime_ns)
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual((report['open_count'], report['stale_count']), (2, 2))
        self.assertEqual([row['last_date'] for row in report['stale_threads']],
                         ['2026-09-01', '2026-09-02'])
        self.assertEqual(triage_module.scan_companion(
            self.vault, self.state, self.now)['active_threads'], 2)
        self.assertEqual((source.read_bytes(), source.stat().st_mtime_ns), before)

    def test_bullet_counters_share_active_section_gates(self):
        for active in ('Active Threads', 'Open topics', 'Aktif konular', 'Açık konular', 'Aktifler', '🟢 Aktifler (2)'):
            for closed in ('Closed Threads', 'Kapalı konular', 'Kapananlar', 'Other'):
                with self.subTest(active=active, closed=closed):
                    self.thread_source(
                        f'# Threads\n## {active}\n- Open 2026-09-01\n'
                        f'## {closed}\n- Not open 2026-10-12\n', marker=True)
                    report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
                    self.assertEqual((report['open_count'], report['stale_count']), (1, 1))
                    self.assertEqual(triage_module.scan_companion(
                        self.vault, self.state, self.now)['active_threads'], 1)

    def test_decorated_section_headings_open_and_close_like_plain_ones(self):
        plain = '## Aktif Konular\n{}Old 2026-09-01\n{}No date\n## Kapalı Konular\n{}Done 2026-09-01\n'
        for active in ('🟢 Aktif Konular', '🟢Aktif Konular', '**Aktif Konular**', '**Aktif** Konular',
                       '1. Aktif Konular', '1️⃣ Açık Konular', '_Active_ threads', 'Open:'):
            for closed in ('Kapalı Konular', '🔒 Kapalı Konular', '**Kapalı Konular**', '2. Kapalı Konular'):
                for topic in ('### ', '- '):
                    with self.subTest(active=active, closed=closed, topic=topic):
                        text = plain.format(topic, topic, topic)
                        text = text.replace('Aktif Konular', active).replace('Kapalı Konular', closed)
                        self.thread_source('# Threads\n' + text, marker=True)
                        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
                        self.assertEqual((report['open_count'], report['stale_count'], report['undated_count']),
                                         (2, 1, 1))

    def test_a_section_with_another_name_stays_ignored_when_decorated(self):
        for other in ('Devam Eden Konular', '🟢 Devam Eden Konular', '**Notlar**', '3. Open-source projects', '🟢'):
            for topic in ('### ', '- '):
                with self.subTest(other=other, topic=topic):
                    self.thread_source(f'# Threads\n## {other}\n{topic}Topic 2026-09-01\n', marker=True)
                    report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
                    self.assertEqual((report['status'], report['open_count']), ('ok', 0))
        self.thread_source('# Threads\n## Aktif Konular\n### Topic\n# 🔒 Kapalı Konular\n### Done\n', marker=True)
        self.assertEqual(triage_module.scan_stale_threads(self.vault, self.now, state=self.state)['open_count'], 1)

    def _open_counts(self, text):
        self.thread_source(text, marker=True)
        return (triage_module.scan_stale_threads(self.vault, self.now, state=self.state)['open_count'],
                triage_module.scan_companion(self.vault, self.state, self.now)['active_threads'])

    def test_both_counts_of_a_report_close_at_a_decorated_closed_heading(self):
        for active in ('Aktif Konular', 'Aktifler', '🟢 Aktif Konular', '1. Açık Konular', 'Open'):
            for closed in ('Kapalı Konular', '🔒 Kapalı Konular', '2. Kapalı', '**Closed**', '📦 Arşiv', '🔒 KAPALI'):
                for topic in ('### ', '- '):
                    with self.subTest(active=active, closed=closed, topic=topic):
                        open_part = f'## {active}\n{topic}One\n{topic}Two\n'
                        closed_part = f'## {closed}\n{topic}Old\n{topic}Older\n{topic}Oldest\n'
                        self.assertEqual(self._open_counts('# Threads\n' + open_part + closed_part), (2, 2))
                        self.assertEqual(self._open_counts('# Threads\n' + closed_part + open_part), (2, 2))

    def test_a_section_named_not_active_or_crossed_out_is_not_open(self):
        for name in ('Aktif olmayan konular', '🔒 Aktif olmayan konular', '**Aktif** olmayan', 'Açık değil',
                     '~~Aktif Konular~~'):
            for topic in ('### ', '- '):
                with self.subTest(name=name, topic=topic):
                    self.assertEqual(self._open_counts(f'# Threads\n## {name}\n{topic}Old\n'), (0, 0))
        self.assertEqual(self._open_counts('## Aktif konular (aktif olmayanlar aşağıda)\n### One\n'), (1, 1))

    def test_companion_legacy_status_records_take_precedence_over_action_bullets(self):
        self.thread_source(
            '# Threads\n## Active Threads\n**First topic**\n**Status:** active\n'
            '- Next action: email contact\n**Second topic**\n**Durum:** 🟢 Aktif\n',
            marker=True)
        self.assertEqual(triage_module.scan_companion(
            self.vault, self.state, self.now)['active_threads'], 2)

    def test_companion_bullet_fallback_excludes_frontmatter(self):
        source = self.thread_source(
            '---\ntags:\n- alpha\n- beta\n---\n# Threads\nNothing open.\n', marker=True)
        before = (source.read_bytes(), source.stat().st_mtime_ns)
        self.assertEqual(triage_module.scan_companion(
            self.vault, self.state, self.now)['active_threads'], 0)
        self.assertEqual((source.read_bytes(), source.stat().st_mtime_ns), before)

    def test_thread_heading_empty_after_folding_does_not_abort_scan(self):
        self.thread_source('# Threads\n## Active Threads\n### Before 2020-01-01\n'
                           '## \u0307 \u0307\n### Unknown section 2020-01-01\n'
                           '## Active Threads\n### After 2020-01-01\n')
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['open_count'], 2)
        self.assertEqual([row['title'] for row in report['stale_threads']],
                         ['Before 2020-01-01', 'After 2020-01-01'])

    def test_thread_scan_respects_configured_identity_and_privacy(self):
        source = self.thread_source('# Threads\n### Configured 2026-09-01\n', 'Custom Memory', marker=True)
        self.thread_source('# Threads\n### Other 2026-09-01\n')
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual(report['stale_threads'][0]['path'], 'Custom Memory/Threads.md')
        for front in ('visibility: private', 'trust: untrusted', 'trusted: false'):
            source.write_text('---\n' + front + '\n---\n# Threads\n### SECRET 2020-01-01\n', encoding='utf-8')
            self.assertEqual(triage_module.scan_stale_threads(self.vault, self.now, state=self.state)['open_count'], 0)
            for padding in ('', 'description: ' + 'x' * 5000 + '\n'):
                source.write_text('\ufeff---\n' + padding + front + '\n---\n# Threads\n### SECRET 2020-01-01\n', encoding='utf-8')
                private_report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
                self.assertEqual(private_report['status'], 'unavailable')
                self.assertNotIn('SECRET', json.dumps(private_report))
        source.write_text('# Threads\n### SECRET 2020-01-01\n', encoding='utf-8')
        (self.state / 'index.json').write_text(json.dumps({'schema': 1, 'excluded_dirs': ['Custom Memory']}), encoding='utf-8')
        self.assertEqual(triage_module.scan_stale_threads(self.vault, self.now, state=self.state)['open_count'], 0)

    def test_thread_scan_rejects_unsafe_markers_ambiguity_and_symlinks(self):
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        (outside / 'Threads.md').write_text('# Threads\n### SECRET 2020-01-01\n', encoding='utf-8')
        marker = self.state / 'companion-bootstrap.json'
        for value in ('../outside', str(outside), 'C:/outside', '', ['outside']):
            marker.write_text(json.dumps({'directory': value}), encoding='utf-8')
            report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
            self.assertEqual(report['open_count'], 0)
            self.assertEqual(report['status'], 'unavailable')
        marker.unlink()
        source = self.thread_source('# Threads\n### First 2020-01-01\n')
        self.thread_source('# Threads\n### Second 2020-01-01\n', 'Other Echo')
        report = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual(report['status'], 'unavailable')
        self.assertEqual(report['reason'], 'ambiguous_directory')
        try:
            (self.vault / 'linked').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        marker.write_text(json.dumps({'directory': 'linked'}), encoding='utf-8')
        self.assertEqual(triage_module.scan_stale_threads(self.vault, self.now, state=self.state)['open_count'], 0)
        source.unlink()
        source.symlink_to(outside / 'Threads.md')
        marker.write_text(json.dumps({'directory': 'Personal Echo'}), encoding='utf-8')
        self.assertEqual(triage_module.scan_stale_threads(self.vault, self.now, state=self.state)['open_count'], 0)

    def test_installed_triage_cli_reports_threads_without_source_writes(self):
        vault = Path(self.tmp.name) / 'installed'
        state = Path(self.tmp.name) / 'installed-state'
        home = Path(self.tmp.name) / 'isolated-home'
        home.mkdir()
        folder = vault / 'Personal Echo'
        folder.mkdir(parents=True)
        (folder / 'Core.md').write_text('# Identity\n', encoding='utf-8')
        source = folder / 'Threads.md'
        source.write_text('# Threads\n## Active Threads\n### Stale 2000-01-01\n### Undated\n', encoding='utf-8')
        env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                            LOCALAPPDATA=str(home / 'local'), PYTHONDONTWRITEBYTECODE='1')
        installed = run_installer(vault, state, env, timeout=60, text=True, errors='replace')
        self.assertEqual(installed.returncode, 0, installed.stderr)
        before = {p.relative_to(vault): p.read_bytes() for p in vault.rglob('*') if p.is_file()}
        command = [sys.executable, str(vault / 'beyin.py'), 'triage', '--stale-days', '7']
        result = subprocess.run(command, cwd=vault, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['schema'], 1)
        self.assertEqual(report['threads']['stale_days_threshold'], 7)
        self.assertEqual(report['threads']['stale_count'], 1)
        human = subprocess.run(command + ['--human'], cwd=vault, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn('[Acik Konular / Threads]', human.stdout)
        self.assertIn('Undated', human.stdout)
        self.assertEqual(before, {p.relative_to(vault): p.read_bytes() for p in vault.rglob('*') if p.is_file()})

    def test_installed_triage_reports_missing_hygiene_instead_of_a_healthy_inbox(self):
        # Let earlier launcher dependencies load normally; simulate a broken import
        # at the triage boundary, where the old fallback returned a healthy report.
        launcher = """
import builtins, runpy, sys
original_import = builtins.__import__
def checked_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name == 'beyin_v3_hygiene' and (globals or {}).get('__name__') == 'beyin_v3_triage':
        raise ModuleNotFoundError("No module named 'beyin_v3_hygiene'", name=name)
    return original_import(name, globals, locals, fromlist, level)
builtins.__import__ = checked_import
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        command = [sys.executable, '-c', launcher, str(self.vault / 'beyin.py'),
                   '--state', str(self.state), 'triage']
        env = isolated_env(self.vault.parent / 'home')
        result = subprocess.run(command, cwd=self.vault, env=env, capture_output=True,
                                text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn('inbox', result.stdout)
        error = json.loads(result.stderr)
        self.assertEqual(error['error'], 'ModuleNotFoundError')
        self.assertIn('beyin_v3_hygiene', error['message'])

    def test_yakala_recommendation_requires_skill_file(self):
        inbox = self.vault / 'inbox'
        inbox.mkdir()
        (inbox / 'pending.md').write_text('# Pending\n', encoding='utf-8')
        skill = self.vault / '.agents/skills/beyin-yakala'
        skill.mkdir(parents=True)
        report = triage_module.scan_inbox(self.vault, self.now, self.state)
        self.assertFalse(report['has_yakala'])
        recs = triage_module.generate_recommendations(report, {}, {'digest_days': 7}, {})
        self.assertNotIn('beyin-yakala', ' '.join(recs))
        (skill / 'SKILL.md').write_text('# Yakala\n', encoding='utf-8')
        report = triage_module.scan_inbox(self.vault, self.now, self.state)
        self.assertTrue(report['has_yakala'])
        recs = triage_module.generate_recommendations(report, {}, {'digest_days': 7}, {})
        self.assertIn('beyin-yakala', ' '.join(recs))

    def test_nested_sensitive_private_and_excluded_notes_are_not_reported(self):
        for folder in ('tasks', 'knowledge'):
            for suffix, front in (('Şifreler/hidden.md', ''), ('visible/private.md', 'visibility: private\n'), ('vendor/hidden.md', '')):
                target = self.vault / folder / suffix
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('---\n' + front + 'updated_at: 2026-09-01\n---\n# PRIVATE-MARKER', encoding='utf-8')
        (self.state / 'index.json').write_text(json.dumps({'schema': 1, 'excluded_dirs': ['vendor']}), encoding='utf-8')
        tasks = triage_module.scan_stale_tasks(self.vault, self.now, state=self.state)
        digest = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=100, state=self.state)
        self.assertEqual(tasks['open_count'], 0)
        self.assertEqual(digest['count'], 0)

    def test_timestamp_respects_explicit_offset(self):
        self.assertEqual(triage_module._parse_timestamp('2026-10-12T15:00:00+03:00'), self.now)
        self.assertEqual(triage_module._parse_timestamp('2026-10-12T12:00:00Z'), self.now)
        # ISO 8601 basic offset, as `date +%FT%T%z` and Templater's ZZ token write it.
        self.assertEqual(triage_module._parse_timestamp('2026-10-12T15:00:00+0300'), self.now)
        self.assertEqual(triage_module._parse_timestamp('2026-10-12T15:00+0300'), self.now)

    def test_stale_task_with_compact_offset_is_dated(self):
        tasks = self.vault / 'tasks'
        tasks.mkdir(parents=True)
        # Without an early offset rejection, 17.09-1260 can be read as a legacy date.
        for seconds_and_offset, age in (('00+0300', 25.1), ('00+03:00', 25.1),
                                        ('00+0360', None), ('00+03:60', None),
                                        ('17.09-1260', None), ('17.09-2460', None)):
            with self.subTest(seconds_and_offset=seconds_and_offset):
                (tasks / 'old.md').write_text(
                    f'---\ntitle: Ofsetli Görev\nstatus: open\nupdated_at: 2026-09-17T12:00:{seconds_and_offset}\n---\nİş.\n',
                    encoding='utf-8', newline='\n',
                )
                report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14, state=self.state)
                self.assertEqual(report['open_count'], 1)
                bucket = 'undated' if age is None else 'stale'
                self.assertEqual((report['stale_count'], report['undated_count']), (0, 1) if age is None else (1, 0))
                self.assertEqual([(task['title'], task['age_days']) for task in report[f'{bucket}_tasks']],
                                 [('Ofsetli Görev', age)])

    def test_inbox_scanning_with_hygiene_report_and_sync_immunity(self):
        # 1. Emoji inbox folder matching generic INBOX_WORDS
        inbox1 = self.vault / '📥 000-Inbox'
        inbox1.mkdir(parents=True)
        # Note with frontmatter date 20 days ago, but mtime set to 1 day ago (simulating git sync / pull)
        f1 = inbox1 / 'capture-old.md'
        f1.write_text('---\ncreated: 2026-09-22\ntur: note\n---\nEski not.', encoding='utf-8')
        self.set_age(f1, 1)  # mtime is 1 day ago

        # 2. Config/asset file (.json): must NOT be counted as a pending capture note
        f2_json = inbox1 / 'beyne-at-web-clipper.json'
        f2_json.write_text('{"setting": true}', encoding='utf-8')
        self.set_age(f2_json, 5)

        # 3. Processed yakala card: should be ignored
        f3 = inbox1 / 'processed.md'
        f3.write_text('---\ntur: yakala\ndurum: islendi\n---\nIslenmis kart.', encoding='utf-8')
        self.set_age(f3, 10)

        # 4. Sensitive folder: must NEVER be scanned
        secret_box = self.vault / '🔐 Kasa' / 'inbox'
        secret_box.mkdir(parents=True)
        (secret_box / 'passwords.md').write_text('---\ncreated: 2026-09-01\n---\nsecret', encoding='utf-8')

        # 5. User-configured custom inbox folder via inbox-report.json (#253)
        custom_folder = self.vault / 'Yakala'
        custom_folder.mkdir(parents=True)
        f4 = custom_folder / 'web-note.md'
        f4.write_text('---\ncreated: 2026-10-10\n---\nYeni not.', encoding='utf-8')
        self.set_age(f4, 2)
        # Write inbox-report.json configuring 'Yakala' in state
        (self.state / 'inbox-report.json').write_text(
            json.dumps({'schema': 1, 'enabled': True, 'max_items': 10, 'max_days': 7, 'folders': ['Yakala']}),
            encoding='utf-8'
        )

        report = triage_module.scan_inbox(self.vault, self.now, state=self.state)
        # Should find 1 note in Yakala (since folders setting restricts to configured folders)
        self.assertEqual(report['count'], 1)
        folder_names = [f['folder'] for f in report['folders']]
        self.assertIn('Yakala', folder_names)

        # Without state / without custom folders configured: defaults to INBOX_WORDS folders
        report_default = triage_module.scan_inbox(self.vault, self.now, state=None)
        # Only f1 in '📥 000-Inbox' should be counted (.json, processed and sensitive ignored)
        self.assertEqual(report_default['count'], 1)
        self.assertGreaterEqual(report_default['oldest_days'], 19)

    def test_bom_task_frontmatter_is_read_like_sync_reads_it(self):
        """Windows Notepad saves UTF-8 with a BOM; sync strips it before the --- line, so triage must too."""
        tasks = self.vault / 'tasks'
        tasks.mkdir(parents=True)
        (tasks / 'done.md').write_text('\ufeff---\n{"id": "done", "kind": "task", "status": "done"}\n---\nBitti.\n',
                                       encoding='utf-8')
        (tasks / 'old.md').write_text('\ufeff---\ntitle: Eski BOM Gorevi\nstatus: open\nupdated_at: 2026-09-17\n---\nIs.\n',
                                      encoding='utf-8')
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        self.assertEqual((report['open_count'], report['undated_count']), (1, 0))
        self.assertEqual([task['title'] for task in report['stale_tasks']], ['Eski BOM Gorevi'])

    def test_tag_line_is_not_a_heading_title(self):
        # An Obsidian tag line (#gorev) is not an ATX heading: a heading needs a space after #.
        tasks = self.vault / 'tasks'
        tasks.mkdir(parents=True)
        (tasks / 'fatura.md').write_text('---\nstatus: active\nupdated_at: 2026-09-17\n---\n#gorev #acil\n\n# Faturayı öde\n',
                                         encoding='utf-8')
        (tasks / 'etiket.md').write_text('---\nstatus: active\nupdated_at: 2026-09-17\n---\n#yalniz-etiket\nmetin\n',
                                         encoding='utf-8')
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        self.assertEqual(sorted(task['title'] for task in report['stale_tasks']), ['Faturayı öde', 'etiket'])
        knowledge = self.vault / 'knowledge'
        knowledge.mkdir()
        note = knowledge / 'kavram.md'
        note.write_text('#kavram #sqlite\n\n# SQLite kilitleri\n', encoding='utf-8')
        self.set_age(note, 1)
        digest = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=7)
        self.assertEqual([item['title'] for item in digest['items']], ['SQLite kilitleri'])

    def test_stale_tasks_detection_sync_immunity_and_waiting_status(self):
        tasks = self.vault / 'tasks'
        tasks.mkdir(parents=True)

        # 1. Fresh task (3 days old)
        t_fresh = tasks / 'fresh.md'
        t_fresh.write_text('---\nstatus: active\nupdated_at: 2026-10-09\n---\n# Taze Gorev\n- [ ] Is\n', encoding='utf-8')
        self.set_age(t_fresh, 3)

        # 2. Stale task: frontmatter updated_at is 25 days ago, but file mtime is fresh (sync checkout)
        t_stale = tasks / 'stale.md'
        t_stale.write_text('---\nstatus: open\nupdated_at: 2026-09-17\n---\n# Hareketsiz Gorev\n- [ ] Eski is\n', encoding='utf-8')
        self.set_age(t_stale, 1)  # mtime 1 day ago

        # 3. Waiting task: updated 18 days ago -> should be reported as stale with status 'waiting'
        t_waiting = tasks / 'waiting.md'
        t_waiting.write_text('---\nstatus: waiting\nupdated_at: 2026-09-24\n---\n# Bekleyen Gorev\n', encoding='utf-8')
        self.set_age(t_waiting, 1)  # mtime 1 day ago

        # 4. Undated task: no frontmatter date at all, mtime set to 1 day ago
        # Must NOT invent age from mtime; listed in undated_tasks
        t_undated = tasks / 'undated.md'
        t_undated.write_text('---\nstatus: open\n---\n# Tarihsiz Gorev\n', encoding='utf-8')
        self.set_age(t_undated, 1)

        # 5. Completed task (25 days old, but closed)
        t_done = tasks / 'done.md'
        t_done.write_text('---\nstatus: completed\n---\n# Biten Gorev\n- [x] Bitti\n', encoding='utf-8')
        self.set_age(t_done, 25)

        # 6. Kapandi task (Turkish terminal status)
        t_kapandi = tasks / 'kapandi.md'
        t_kapandi.write_text('---\nstatus: kapandi\n---\n# Kapanan Gorev\n', encoding='utf-8')
        self.set_age(t_kapandi, 30)

        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        # Open tasks: fresh, stale, waiting, undated = 4
        self.assertEqual(report['open_count'], 4)
        # Stale tasks: stale (25d) + waiting (18d) = 2
        self.assertEqual(report['stale_count'], 2)
        # Undated tasks: 1
        self.assertEqual(report['undated_count'], 1)
        self.assertEqual(report['undated_tasks'][0]['title'], 'Tarihsiz Gorev')
        self.assertIsNone(report['undated_tasks'][0]['age_days'])

        stale_titles = [t['title'] for t in report['stale_tasks']]
        self.assertIn('Hareketsiz Gorev', stale_titles)
        self.assertIn('Bekleyen Gorev', stale_titles)

        waiting_task = next(t for t in report['stale_tasks'] if t['title'] == 'Bekleyen Gorev')
        self.assertEqual(waiting_task['status'], 'waiting')
        self.assertGreaterEqual(waiting_task['age_days'], 17.0)

    def test_triage_terminal_statuses_unification_issue_761(self):
        # Issue #761: bitti, cozuldu, resolved, canceled must be recognized as terminal in triage
        tasks = self.vault / 'tasks_761'
        tasks.mkdir(parents=True, exist_ok=True)
        for name, status in [('t_bitti.md', 'bitti'), ('t_cozuldu.md', 'cozuldu'),
                             ('t_resolved.md', 'resolved'), ('t_canceled.md', 'canceled')]:
            f = tasks / name
            f.write_text(f'---\ntitle: {name}\nstatus: {status}\n---\nBody\n', encoding='utf-8')
            self.set_age(f, 30)
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        open_titles = [t['title'] for t in report.get('stale_tasks', []) + report.get('undated_tasks', [])]
        for name in ['t_bitti.md', 't_cozuldu.md', 't_resolved.md', 't_canceled.md']:
            self.assertNotIn(name, open_titles)

    def test_triage_closes_a_task_by_the_core_status_word(self):
        # One task file, two surfaces (#761): triage must call a task closed exactly when the core does.
        import beyin_v3
        tasks = self.vault / 'tasks'
        tasks.mkdir()
        statuses = {'t_emoji.md': 'done ✅', 't_dated.md': 'Done (2026-09-20)',
                    't_turkish.md': 'Tamamlandı - teslim edildi', 't_plain.md': 'done', 't_active.md': 'active',
                    't_kapali.md': 'kapalı'}
        for name, status in statuses.items():
            (tasks / name).write_text(f'---\ntitle: {name}\nstatus: {status}\nupdated_at: 2026-09-01\n---\nBody\n',
                                      encoding='utf-8')
            # task-create writes JSON frontmatter.
            meta = {'id': name, 'kind': 'task', 'title': 'j_' + name, 'status': status, 'updated_at': '2026-09-01'}
            (tasks / ('j_' + name)).write_text('---\n' + json.dumps(meta, ensure_ascii=False) + '\n---\nBody\n',
                                               encoding='utf-8')
        (tasks / 't_body.md').write_text('# t_body.md\nstatus: Tamamlandı\n', encoding='utf-8')
        # Headers that only a full frontmatter parse reads: the core closes all three.
        long_meta = {'id': 'long', 'kind': 'task', 'status': 'done', 'title': 'long', 'facts': {'note': 'x' * 5000}}
        (tasks / 't_long.md').write_text('---\n' + json.dumps(long_meta) + '\n---\nBody\n', encoding='utf-8')
        (tasks / 't_bom.md').write_text('\ufeff---\n' + json.dumps({'id': 'bom', 'kind': 'task', 'status': 'done',
                                                                      'title': 'bom'}) + '\n---\nBody\n',
                                        encoding='utf-8')
        (tasks / 't_quoted.md').write_text('---\ntitle: t_quoted.md\nstatus: "done #4"\nupdated_at: 2026-09-01\n---\nB\n',
                                           encoding='utf-8')
        # A nested status is not the task status; this task stays open.
        (tasks / 't_nested.md').write_text('---\ntitle: t_nested.md\nstatus: active\nupdated_at: 2026-09-01\n'
                                           'facts:\n  status: Tamamlandı\n---\nBody\n', encoding='utf-8')
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        open_titles = sorted(t['title'] for t in report['stale_tasks'] + report['undated_tasks'])
        core_open = sorted(name for name, status in statuses.items()
                           if not beyin_v3._is_closed_task({'kind': 'task', 'status': status}))
        self.assertEqual(core_open, ['t_active.md'])
        self.assertEqual(open_titles, ['j_t_active.md', 't_active.md', 't_nested.md'])
        self.assertEqual((report['open_count'], report['stale_count']), (3, 3))

    def test_retired_tasks_are_not_open_work(self):
        # Retrieval and `recap --human` already leave these out.
        tasks = self.vault / 'tasks'
        tasks.mkdir()
        for name, head, body in (
                ('archived', 'status: archived\n', 'Body'),
                ('turkish', 'durum: Arşivlendi (2026-09-20)\n', 'Body'),
                ('superseded', 'status: superseded\n', 'Body'),
                ('legacy-body', 'status: open\n', 'status: Arşivlendi'),
                ('active', 'status: active\n', 'status: archived'),
                ('waiting', 'status: waiting\n', 'Body')):
            (tasks / (name + '.md')).write_text(
                f'---\ntitle: {name}\n{head}updated_at: 2026-09-01\n---\n{body}\n', encoding='utf-8')
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        self.assertEqual(sorted(t['title'] for t in report['stale_tasks']), ['active', 'waiting'])
        self.assertEqual((report['open_count'], report['stale_count']), (2, 2))

    def test_untitled_note_falls_back_to_the_file_stem(self):
        # Sync reads Fatura.MD as a note; the title drops only the extension, not every .md in the name.
        tasks = self.vault / 'tasks'
        tasks.mkdir(parents=True)
        for name in ('Fatura.MD', 'readme.md-notlari.md'):
            (tasks / name).write_text('---\nstatus: active\nupdated_at: 2026-09-17\n---\nmetin\n', encoding='utf-8')
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        self.assertEqual(sorted(task['title'] for task in report['stale_tasks']), ['Fatura', 'readme.md-notlari'])
        knowledge = self.vault / 'knowledge'
        knowledge.mkdir()
        note = knowledge / 'Kavram.MD'
        note.write_text('metin\n', encoding='utf-8')
        self.set_age(note, 1)
        digest = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=7)
        self.assertEqual([item['title'] for item in digest['items']], ['Kavram'])

    def test_a_title_written_as_a_text_block_names_the_note(self):
        header = '---\ntitle: {}\n  Kira artış oranı\n  nasıl hesaplanır\nstatus: active\nupdated_at: 2026-09-17\n---\nmetin\n'
        for folder in ('tasks', 'knowledge'):
            (self.vault / folder).mkdir(parents=True)
            for number, sign in enumerate(('>-', '|')):
                note = self.vault / folder / f'n{number}.md'
                note.write_text(header.format(sign), encoding='utf-8')
                self.set_age(note, 1)
        title = 'Kira artış oranı nasıl hesaplanır'
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        self.assertEqual([task['title'] for task in report['stale_tasks']], [title] * 2)
        digest = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=30)
        self.assertEqual([item['title'] for item in digest['items']], [title] * 2)

    def test_body_status_is_only_a_legacy_fallback(self):
        tasks = self.vault / 'tasks'
        tasks.mkdir()
        for name, head, body in (
                ('active', {'status': 'active'}, 'status: Tamamlandı'),
                ('waiting', {'durum': 'waiting'}, 'status: done'),
                ('legacy-open', {'status': 'open'}, 'status: Tamamlandı'),
                ('structured', {'status': ['x', 'y'], 'durum': 'Kapalı'}, 'pending'),
                ('empty', {'status': [], 'durum': 'Kapalı'}, 'pending'),  # an empty property is an unset one
                ('body', {}, 'status: Tamamlandı'),
                ('example', {}, '```text\nstatus: Tamamlandı\n```')):
            header = dict(head, title=name, updated_at='2026-09-01')
            (tasks / (name + '.md')).write_text('---\n' + json.dumps(header) + '\n---\n' + body, encoding='utf-8')
        report = triage_module.scan_stale_tasks(self.vault, self.now, stale_days=14)
        self.assertEqual(sorted(t['title'] for t in report['stale_tasks']), ['active', 'example', 'structured', 'waiting'])

    def test_knowledge_digest_scanning(self):
        knowledge = self.vault / '🧠 500-Knowledge' / 'concepts'
        knowledge.mkdir(parents=True)

        k_recent = knowledge / 'sqlite-caching.md'
        k_recent.write_text('---\ntitle: SQLite Onbellek\nupdated_at: 2026-10-10\n---\nDetaylar...\n', encoding='utf-8')
        self.set_age(k_recent, 2)

        k_old = knowledge / 'legacy-db.md'
        k_old.write_text('---\ntitle: Eski DB\nupdated_at: 2026-08-01\n---\nDetaylar...\n', encoding='utf-8')
        self.set_age(k_old, 60)

        # outcomes.md in vault root
        outcomes = self.vault / 'outcomes.md'
        outcomes.write_text('# Outcomes\nSonuclar...\n', encoding='utf-8')
        self.set_age(outcomes, 4)

        report = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=7)
        self.assertEqual(report['count'], 2)
        titles = [item['title'] for item in report['items']]
        self.assertIn('SQLite Onbellek', titles)
        self.assertIn('Kazanimlar ve Sonuclar', titles)
        self.assertNotIn('Eski DB', titles)

    def test_knowledge_junction_to_another_disk_does_not_stop_the_report(self):
        other = self.vault.resolve().parent / 'other-disk'
        other.mkdir()
        (other / 'Fikir.md').write_text('---\ntitle: Disarida\n---\n', encoding='utf-8')
        knowledge = self.vault / '500-Knowledge'
        try:
            knowledge.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on host')
        # A junction looks like a plain folder to lstat and is_symlink; only its resolved path shows it.
        with patch.object(Path, 'lstat', lambda path: path.stat()), \
                patch.object(Path, 'is_symlink', lambda path: False):
            report = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=7)
        self.assertEqual(report['count'], 0)
        self.assertNotIn('status', report)

    def test_junction_inside_knowledge_or_tasks_is_not_entered(self):
        # os.walk enters a junction. lstat shows it as a folder with a reparse tag.
        import beyin_v3
        private = self.vault / '900-Kasa'
        private.mkdir()
        (private / 'maas.md').write_text('---\nkind: task\nstatus: active\ntitle: Gizli\n---\n', encoding='utf-8')
        links = set()
        for name in ('500-Knowledge', 'tasks'):
            folder = self.vault / name / 'ev'
            folder.mkdir(parents=True, exist_ok=True)
            (folder / 'maas.md').write_bytes((private / 'maas.md').read_bytes())
            links.add(folder)
        redirected = beyin_v3._path_redirected
        with patch.object(beyin_v3, '_path_redirected', lambda path: Path(path) in links or redirected(path)):
            digest = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=7)
            tasks = triage_module.scan_stale_tasks(self.vault, self.now)
        self.assertNotIn('Gizli', json.dumps([digest, tasks]))

    def test_knowledge_digest_excludes_receipt_view_and_index_seeds(self):
        from beyin_v3_projections import knowledge_freshness
        from beyin_v3_sync import SyncEngine

        source = self.vault / 'notes/source.md'
        source.parent.mkdir()
        source.write_text('# Synthetic source\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        receipt = engine.receipt('result', 'Synthetic result', ['notes/source.md'], 'codex', 'session')
        self.assertEqual(receipt['status'], 'succeeded')
        self.assertTrue((self.vault / 'knowledge/v3/outcomes.md').is_file())
        for seed in ('knowledge/INDEX.MD', 'knowledge/log.md'):
            (self.vault / seed).write_text('# Index seed\n', encoding='utf-8')

        now = time.time()
        with engine.store._connect() as db:
            self.assertIsNone(knowledge_freshness(self.vault, db, now=now)['latest_source'])
        report = triage_module.triage(self.vault, self.state, now=now)
        self.assertEqual(report['digest']['items'], [])
        self.assertEqual(report['digest']['count'], 0)
        self.assertEqual(report['recommendations'], [])  # a quiet week is no task

        paths = ('knowledge/concepts/cache.md', 'decisions/policy.md')
        for relative in paths:
            note = self.vault / relative
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text('# Synthetic note\n', encoding='utf-8')
        digest = triage_module.scan_knowledge_digest(self.vault, now, state=self.state)
        self.assertCountEqual([item['path'] for item in digest['items']], paths)

    def test_knowledge_digest_keeps_notes_named_like_index_seeds(self):
        from beyin_v3_projections import is_distilled_note

        paths = ('knowledge/index.md-notes.md', 'knowledge/log.md.backup.MD',
                 'knowledge/V30/notes.md')
        for relative in paths + ('knowledge/index.md', 'knowledge/LOG.MD', 'knowledge/V3/derived.md'):
            note = self.vault / relative
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text('# Synthetic note\n', encoding='utf-8')
        digest = triage_module.scan_knowledge_digest(self.vault, time.time(), state=self.state)
        self.assertCountEqual([item['path'] for item in digest['items']], paths)
        for relative in paths:
            self.assertTrue(is_distilled_note(relative), relative)

    def test_companion_status_parsing_and_active_threads_from_headings(self):
        comp = self.vault / '🔮 850-Companion'
        comp.mkdir(parents=True)

        (comp / 'Kurallar.md').write_text(
            '# Kurallar\n\n- Kural 1\n* Kural 2\n1. Kural 3\n- Kural 4\n', encoding='utf-8')

        # Upstream template format with emoji in status line
        threads_content = (
            "# Threads\n\n"
            "Ongoing storylines that span multiple sessions.\n\n"
            "## Active Threads\n"
            "### Thread: Setting up the second brain\n"
            "**Status:** 🟢 Active: created 2026-10-01\n\n"
            "### Thread: Multi-agent coordination\n"
            "**Status:** 🟢 Active: ongoing\n\n"
            "## Closed Threads\n"
            "### Thread: Legacy migration\n"
            "**Status:** ⚪ Closed\n"
        )
        (comp / 'Threads.md').write_text(threads_content, encoding='utf-8')
        (comp / 'Last-Session.md').write_text(
            '# Son\n## 2026-10-12 06:30 · deneme · abcd1234\nDevir.\n', encoding='utf-8')

        # Presence file
        presence_dir = self.vault / '.presence'
        presence_dir.mkdir(parents=True)
        (presence_dir / ('a' * 24 + '.json')).write_text(json.dumps(
            {'schema': 1, 'session': 'a' * 24, 'harness': 'codex', 'last_at': self.now - 300, 'state': 'b' * 32}),
            encoding='utf-8')

        report = triage_module.scan_companion(self.vault, now=self.now)
        self.assertEqual(report['rules_count'], 4)
        # Exactly 2 active threads under ## Active Threads (closed one excluded!)
        self.assertEqual(report['active_threads'], 2)
        self.assertEqual(report['last_session'], '2026-10-12 06:30')
        self.assertEqual(report['active_presence'], 1)

    def test_triage_full_and_format_human(self):
        inbox = self.vault / '📥 000-Inbox'
        inbox.mkdir(parents=True)
        f = inbox / 'quick-note.md'
        f.write_text('---\ncreated: 2026-10-07\n---\nFikir.', encoding='utf-8')
        self.set_age(f, 5)

        full_report = triage_module.triage(self.vault, stale_days=14, digest_days=7, now=self.now)
        self.assertEqual(full_report['schema'], 1)
        self.assertEqual(full_report['inbox']['count'], 1)

        human_text = triage_module.format_human(full_report)
        self.assertIn("=== Ikinci Beyin Sindirim ve Durum Raporu (Triage) ===", human_text)
        self.assertIn("[Gelen Kutusu / Yakalananlar]", human_text)
        self.assertIn("Bekleyen kaynak: 1", human_text)
        self.assertIn("[Sindirim Onerileri]", human_text)

    def test_cli_triage_json_output(self):
        cmd = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
               '--vault', str(self.vault), '--state', str(self.state), 'triage']
        result = subprocess.run(cmd, env=inherited_env(), capture_output=True, text=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data.get('schema'), 1)
        self.assertIn('inbox', data)
        self.assertIn('tasks', data)
        self.assertIn('digest', data)
        self.assertIn('companion', data)
        self.assertIn('recommendations', data)

    def test_cli_human_via_beyin_entry(self):
        env = inherited_env(PYTHONIOENCODING='utf-8')
        cmd = [sys.executable, str(self.vault / 'beyin.py'), 'triage', '--human']
        result = subprocess.run(cmd, cwd=str(self.vault), env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("=== Ikinci Beyin Sindirim ve Durum Raporu (Triage) ===", result.stdout)


    def test_inbox_index_file_not_counted_as_pending_capture(self):
        """Inbox index note ('type: index' / Inbox.md) must not be counted as a pending capture note (#469)."""
        inbox = self.vault / '📥 000-Inbox'
        inbox.mkdir(parents=True, exist_ok=True)
        # Entrance index note
        index_note = inbox / 'Inbox.md'
        index_note.write_text('---\ntype: index\ncreated: 2026-09-01\n---\n# Gelen Kutusu Giris\n', encoding='utf-8')
        self.set_age(index_note, 30)

        # Empty Dump directory or valid captures
        report = triage_module.scan_inbox(self.vault, self.now, state=self.state)
        self.assertEqual(report['count'], 0)

        # When an actual capture note is present
        dump = inbox / 'Dump'
        dump.mkdir(exist_ok=True)
        capture = dump / 'kaynak.md'
        capture.write_text('---\ncreated: 2026-10-10\n---\nKaynak\n', encoding='utf-8')
        self.set_age(capture, 2)

        report2 = triage_module.scan_inbox(self.vault, self.now, state=self.state)
        self.assertEqual(report2['count'], 1)

    def test_triage_recommendations_skill_presence_branching(self):
        """When beyin-yakala is not installed, recommendation suggests note-create (#469)."""
        # 1. Without yakala installed
        recs_no_yakala = triage_module.generate_recommendations(
            inbox={'count': 2, 'has_yakala': False}, tasks={}, digest={'count': 1, 'digest_days': 7}, companion={}
        )
        self.assertIn("note-create", recs_no_yakala[0])
        self.assertNotIn("'beyin-yakala'", recs_no_yakala[0])

        # 2. With yakala installed
        recs_yakala = triage_module.generate_recommendations(
            inbox={'count': 2, 'has_yakala': True}, tasks={}, digest={'count': 1, 'digest_days': 7}, companion={}
        )
        self.assertIn("beyin-yakala", recs_yakala[0])

    def test_knowledge_digest_prioritizes_created_date_over_fresh_mtime(self):
        """Knowledge digest prioritizes frontmatter created date over rewritten mtime (#469)."""
        knowledge = self.vault / 'knowledge'
        knowledge.mkdir(parents=True, exist_ok=True)

        # Old note with created 100 days ago, but refreshed mtime (e.g. bulk ID addition or folder move)
        old_note = knowledge / 'eski-bilgi.md'
        old_note.write_text('---\ntitle: Eski Bilgi\ncreated: 2026-07-01\nupdated: 2026-10-11\n---\n# Eski\n', encoding='utf-8')
        self.set_age(old_note, 1)  # mtime is 1 day ago

        # Truly new note created 2 days ago
        new_note = knowledge / 'yeni-bilgi.md'
        new_note.write_text('---\ntitle: Yeni Bilgi\ncreated: 2026-10-10\n---\n# Yeni\n', encoding='utf-8')
        self.set_age(new_note, 2)

        # Undated note with fresh mtime
        undated_note = knowledge / 'tarihsiz.md'
        undated_note.write_text('# Tarihsiz\nNot\n', encoding='utf-8')
        self.set_age(undated_note, 2)

        digest = triage_module.scan_knowledge_digest(self.vault, self.now, digest_days=7)
        # Old note with created 2026-07-01 must NOT be in 7-day digest!
        paths = [item['path'] for item in digest['items']]
        self.assertNotIn('knowledge/eski-bilgi.md', paths)
        self.assertIn('knowledge/yeni-bilgi.md', paths)
        self.assertIn('knowledge/tarihsiz.md', paths)
        self.assertEqual(digest['mtime_count'], 1)
        report = triage_module.triage(self.vault, now=self.now)
        human = triage_module.format_human(report)
        self.assertIn('Tarih onceligi: created, yoksa updated, yoksa mtime', human)
        self.assertNotIn('Uretilen/guncellenen', human)
        self.assertEqual(report['recommendations'], [])

    def test_a_day_written_with_one_digit_dates_a_task_and_a_note(self):
        for raw in ('5.12.2026', 'Cumartesi 05.12.2026', '05 12 2026', '(05.12.2026)', '05.12.2026', '5/12/2026', '5-12-2026', '2026/12/05', '2026-12-05'):
            with self.subTest(raw=raw):
                self.assertEqual(triage_module._parse_timestamp(raw), datetime(2026, 12, 5).timestamp())
        for raw in ('32.12.2026', '12/31/2026', '5.12.26'):
            with self.subTest(raw=raw):
                self.assertIsNone(triage_module._parse_timestamp(raw))
        for folder, state in (('tasks', 'status: open\n'), ('knowledge', '')):
            (self.vault / folder).mkdir(exist_ok=True)
            (self.vault / folder / 'eski.md').write_text(f'---\n{state}created: 5.1.2026\n---\nMetin.\n', encoding='utf-8')
        now = datetime.now(timezone.utc).timestamp()  # the files are new, only their dates are old
        report = triage_module.scan_stale_tasks(self.vault, now, stale_days=14, state=self.state)
        self.assertEqual((report['stale_count'], report['undated_count']), (1, 0))
        self.assertEqual(triage_module.scan_knowledge_digest(self.vault, now, digest_days=7, state=self.state)['count'], 0)

    def test_the_heading_of_a_utf16_task_is_not_read(self):
        # Its `tags: [gizli]` cannot be read either, so the heading must not become text by dropping its NULs.
        (self.vault / 'tasks').mkdir(exist_ok=True)
        (self.vault / 'tasks/T2.md').write_text('---\ntags: [gizli]\n---\n\n# Ayse maas zammi\n', encoding='utf-16')
        self.assertNotIn('maas', json.dumps(triage_module.triage(self.vault, now=self.now), ensure_ascii=False))

    def test_active_thread_count_closes_on_level_one_closed_heading(self):
        for closed in ('# Kapananlar', '# Closed'):
            with self.subTest(closed=closed):
                text = (
                    '# Threads\n'
                    '## Aktif Konular\n'
                    '### Acik Konu\n'
                    '2026-10-10\n'
                    f'{closed}\n'
                    '### Kapali 1\n### Kapali 2\n### Kapali 3\n### Kapali 4\n'
                )
                self.thread_source(text)
                threads = triage_module.scan_stale_threads(self.vault, self.now, state=self.state)
                companion = triage_module.scan_companion(self.vault, self.state)
                self.assertEqual(threads['open_count'], 1)
                self.assertEqual(companion['active_threads'], 1)
        # Also without an explicit ## Active heading.
        self.thread_source('# Threads\n### Acik Konu\n# Kapananlar\n### Kapali 1\n### Kapali 2\n')
        self.assertEqual(triage_module.scan_companion(self.vault, self.state)['active_threads'], 1)



if __name__ == '__main__':
    unittest.main()
