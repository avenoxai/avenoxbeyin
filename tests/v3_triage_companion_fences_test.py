"""Companion topics, dates, and presence. A partial scan must keep private text out."""
import json
import os
from pathlib import Path
import sys
import unicodedata
import unittest
from unittest.mock import patch

from v3_triage_test import TriageCase

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_companion as companion
import beyin_v3_parallel as parallel
import beyin_v3_triage as triage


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

    def test_directory_junction_is_rejected_for_companion_and_presence(self):
        import stat
        import subprocess
        from types import SimpleNamespace

        secret_dir = self.vault / 'Şifreler'
        secret_dir.mkdir()
        (secret_dir / 'Threads.md').write_text('## Active Threads\n### JUNCTION-LEAK\n', encoding='utf-8')
        (secret_dir / 'Kurallar.md').write_text('- rule 1\n', encoding='utf-8')
        (secret_dir / 'Last-Session.md').write_text('## 2026-10-12 09:00\n', encoding='utf-8')

        presence_dir = self.vault / '.presence'
        presence_dir.mkdir()
        (presence_dir / ('e' * 24 + '.json')).write_text(json.dumps(
            {'schema': 1, 'session': 'e' * 24, 'harness': 'codex', 'last_at': self.now - 300, 'state': 'b' * 32}),
            encoding='utf-8')

        comp_alias = self.vault / '90-Companion'
        comp_alias.mkdir()
        (comp_alias / 'Threads.md').write_text('## Active Threads\n### JUNCTION-LEAK\n', encoding='utf-8')
        self.mark('90-Companion')

        real_lstat = os.lstat

        def fake_lstat(path, *args, **kwargs):
            if Path(path) in (comp_alias, presence_dir):
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0xA0000003)
            return real_lstat(path, *args, **kwargs)

        with patch('beyin_v3_triage.os.lstat', side_effect=fake_lstat):
            threads_report = triage.scan_stale_threads(self.vault, self.now, state=self.state)
            self.assertEqual(threads_report['status'], 'unavailable')
            self.assertNotIn('JUNCTION-LEAK', json.dumps(threads_report))
            summary = self.summary()
            self.assertEqual(summary['active_presence'], 0)
            self.assertEqual(summary['active_threads'], 0)

        if os.name == 'nt':
            for path in (comp_alias, presence_dir):
                for child in list(path.iterdir()):
                    child.unlink()
                path.rmdir()
            outside_presence = self.root / 'outside-presence'
            outside_presence.mkdir()
            (outside_presence / ('f' * 24 + '.json')).write_text(json.dumps(
                {'schema': 1, 'session': 'f' * 24, 'harness': 'codex', 'last_at': self.now - 300, 'state': 'b' * 32}),
                encoding='utf-8')
            alias_link = self.vault / '90-Companion'
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(alias_link), str(secret_dir)], check=True, capture_output=True)
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(presence_dir), str(outside_presence)], check=True, capture_output=True)
            self.addCleanup(lambda: alias_link.rmdir() if alias_link.exists() else None)
            self.addCleanup(lambda: presence_dir.rmdir() if presence_dir.exists() else None)
            threads_report = triage.scan_stale_threads(self.vault, self.now, state=self.state)
            self.assertEqual(threads_report['status'], 'unavailable')
            self.assertNotIn('JUNCTION-LEAK', json.dumps(threads_report))
            summary = self.summary()
            self.assertEqual(summary['active_presence'], 0)
            self.assertEqual(summary['active_threads'], 0)


if __name__ == '__main__':
    unittest.main()
