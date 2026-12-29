"""What the companion reads out of one note, without a vault: whole-line cuts, headings and code
blocks, the newest journal entry and handoff card, topic overviews, continuity questions. Synthetic text."""
from pathlib import Path
import random
import re
import sys
import unittest
import io
import json
import os
import tempfile
from unittest.mock import patch
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook
from beyin_v3_companion import clip, ends, relevant

MARKER = re.compile(r'\n\[truncated: (rules \d+-\d+ \(\d+ of \d+\)|\d+ characters) omitted here; read source\]\n')

def split(text, result):
    match = MARKER.search(result)
    head, closing = result[:match.start()], result[match.end():]
    return head, closing, match[1]

class EndsTest(unittest.TestCase):
    def test_ends_keep_whole_rules_and_report_the_missing_range(self):
        text = '# Kurallar\n' + ''.join(f'- kural {i:03d}: ' + 'ş' * (i % 61) + '\n' for i in range(1, 81))
        self.assertEqual(ends(text, len(text)), text)
        for budget in (300, 501, 1234, len(text) - 1):
            with self.subTest(budget=budget):
                result = ends(text, budget)
                self.assertLessEqual(len(result), budget)
                first, last, omitted, total = map(int, re.findall(r'\d+', split(text, result)[2]))
                self.assertEqual((omitted, total), (last - first + 1, 80))
                head, tail, _ = split(text, result)
                self.assertEqual(head, ''.join(text.splitlines(True)[:first]))
                self.assertEqual(tail, ''.join(text.splitlines(True)[last + 1:]))

    def test_short_lines_fill_the_budget(self):
        text = ''.join(f'- kural {i:03d}: kisa bir kural\n' for i in range(300))
        for budget in (500, 1000, 2000, 3000, 5000):
            with self.subTest(budget=budget):
                result = clip(text, budget, both=True)
                self.assertLessEqual(len(result), budget)
                self.assertGreaterEqual(len(result), budget - 2 * 26)
                self.assertIn('kural 000', result)
                self.assertIn('kural 299', result)

    def test_plain_rules_leave_less_than_one_line_unused(self):
        line = 'Önce kaynağı oku.\n'
        text = line * 100 + 'Sonra notları düzenle.\n' * 100
        for budget in range(500, 525):
            self.assertLess(budget - len(ends(text, budget)), len(line))

    def test_list_lines_in_a_code_block_are_not_counted_as_rules(self):
        # A rule with an example command block: its `- ` lines must not shift the numbers.
        example = '```\n- ornek satir\n- ornek satir\n```\n~~~~\n1. ornek\n```\n- hala ornek\n~~~~\n'
        text = '- kural 01: once oku\n' + example + ''.join(
            f'- kural {i:02d}: ' + 'x' * 60 + '\n' for i in range(2, 31))
        result = ends(text, 900)
        match = re.search(r'\[truncated: rules (\d+)-(\d+) \((\d+) of (\d+)\) omitted', result)
        self.assertIsNotNone(match, result)
        first, last, omitted, counted = (int(group) for group in match.groups())
        self.assertEqual(counted, 30)
        self.assertIn(f'- kural {first - 1:02d}:', result)
        self.assertNotIn(f'- kural {first:02d}:', result)
        self.assertNotIn(f'- kural {last:02d}:', result)
        self.assertIn(f'- kural {last + 1:02d}:', result)
        self.assertEqual(omitted, last - first + 1)
        self.assertLessEqual(len(result), 900)

    def test_multiline_rules_never_split_and_counter_is_accurate(self):
        # #535: no continuation line or sub-item without the first line of its rule.
        wrapped = [f'- **kural:** Rule {i} first line of a long rule that wraps\n'
                   f'  onto a second line {i}\n  and a third line {i}.\n' for i in range(1, 11)]
        cases = [(wrapped, budget) for budget in range(150, 1050, 25)]
        for seed in range(50):
            rng = random.Random(seed)
            rules = [f'{i}. **kural {i}:** baslik satiri\n' + ''.join(
                f'   - alt madde {sub}: detay ' + 'z' * rng.randint(10, 30) + '\n' for sub in range(rng.randint(1, 3)))
                for i in range(1, rng.randint(5, 20) + 1)]
            cases.append((rules, rng.randint(200, len('# Rules\n\n' + ''.join(rules)) - 1)))
        cut = 0
        for rules, budget in cases:
            with self.subTest(first=rules[0], count=len(rules), budget=budget):
                result = ends('# Rules\n\n' + ''.join(rules), budget)
                if result is None:
                    continue
                cut += 1
                self.assertLessEqual(len(result), budget)
                head, closing, named = split('# Rules\n\n' + ''.join(rules), result)
                first, last, omitted, total = map(int, re.findall(r'\d+', named))
                self.assertEqual((omitted, total), (last - first + 1, len(rules)))
                self.assertEqual(head.strip(), ('# Rules\n\n' + ''.join(rules[:first - 1])).strip())
                self.assertEqual(closing, ''.join(rules[last:]))
        self.assertGreater(cut, 60)

class FenceHeadingsTest(unittest.TestCase):
    CASES = (
        ('```markdown', '```not-a-close', '```'),
        ('~~~markdown', '~~~ not-a-close', '~~~'),
        ('````markdown', '```', '`````'),
        ('```markdown', '~~~', '```'),
        ('   ```markdown', '   ``` not-a-close', '   ``` \t'),
    )

    def test_examples_cannot_split_a_handoff_or_win_a_journal_date(self):
        for start, invalid, end in self.CASES:
            for newline in ('\n', '\r\n'):
                with self.subTest(start=start, invalid=invalid, newline=newline):
                    for level in ('##', '###'):
                        text = newline.join((level + ' A', start, invalid, level + ' B', end, level + ' C'))
                        self.assertEqual(companion.headings(text, len(level)), [0, text.index(level + ' C')])
            example = f'{start}\n{invalid}\n## 2099-01-01\nExample.\n{end}\n'
            current = '## 2026-11-10 12:00\nCurrent.\n' + example + 'Still current.\n'
            older = '## 2026-11-09\nOlder.\n' + example
            for entries in (current + older, older + current):
                self.assertEqual(companion.excerpt('Journal.md', '\ufeff' + entries), current)
            self.assertEqual(companion.handoff_card(current + older), current)

    def test_a_block_on_the_line_of_a_list_item_hides_only_itself(self):
        for name, block in (
                ('bullet', '- ```sh\n  npm test\n  ```'), ('number', '1. ~~~\n   npm test\n   ~~~'),
                ('tab', '-\t```sh\n\tnpm test\n\t```'), ('nested', '- - ```sh\n    npm test\n    ```'),
                ('other fence inside', '- ````md\n  ```\n  ````'), ('blank line inside', '- ```sh\n\n  npm test\n  ```'),
                ('ends with its item', '- ```sh\n  npm test\n- sonraki madde'),
                ('inside another block', '~~~md\n- ```sh\n~~~')):
            for newline in ('\n', '\r\n'):
                with self.subTest(name, newline=newline):
                    text = f'### Kurulum\n{block}\nDevam.\n### Fatura\n- KDV\n'.replace('\n', newline)
                    self.assertEqual(companion.headings(text, 3), [0, text.index('### Fatura')])
                    prose = companion.thread_prose(text)
                    self.assertIn('Devam.', prose)
                    self.assertNotIn('npm test', prose)
        text = '### Kurulum\n- ```sh\nnpm test\n```\n### Fatura\n'
        self.assertEqual(companion.headings(text, 3), [0, text.index('### Fatura')])
        for code in ('- name: x', '# yorum'):
            text = '### Eski\n- ```sh\nnpm test\n```\n- ```yaml\n' + code + '\n```\n\n### Tez\nYarın teslim.\n'
            with self.subTest(code):
                self.assertEqual(companion.headings(text, 3), [0, text.index('### Tez')])

    def test_handoff_keeps_tail_and_only_the_real_archive_pointer(self):
        for title in ('## Previous sessions', '## Önceki oturumlar'):
            with self.subTest(title=title):
                example = f'```markdown\n{title}\nArchive: sample.md\n```\n'
                current = '## 2026-11-10\nCurrent.\n' + example + 'Next: review.\n'
                history = title + '\n' + example + 'Archive: real.md\n## 2026-11-09\nOlder.\n'
                self.assertEqual(companion.excerpt('Last-Session.md', '\ufeff' + current + history),
                                 current + title + '\nArchive: real.md\n')

    def test_only_a_markdown_line_break_starts_a_heading_or_fence(self):
        for sep in ('\u2028', '\x0c', '\r'):
            for name, heading in (('Journal.md', '## 2099-01-01'), ('Last-Session.md', '## Previous')):
                text = f'## 2026-11-10\nNote{sep}{heading}\nCurrent.\n'
                self.assertEqual(companion.excerpt(name, text), text)
            old, new = f'## 2026-11-09\nExample{sep}```md\n', '## 2026-11-10\nCurrent.\n'
            self.assertEqual(companion.excerpt('Journal.md', old + new), new)
            self.assertEqual(companion.excerpt('Last-Session.md', old + '## Previous sessions\n' + new), old)

    def test_leading_bom_does_not_hide_the_first_heading(self):
        # #1412: Windows editors save Threads.md with a BOM; the opening and checkpoint
        # must still see the heading on the first line.
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                text = newline.join(('\ufeff## Active Threads', '### Açık', '- a', '',
                                     '## Closed Threads', '### Eski iş', '- b', ''))
                closed = text.index('## Closed Threads')
                self.assertEqual(companion.headings(text, 2), [1, closed])
                self.assertEqual(companion.thread_section(text), (1, closed))
                self.assertEqual(companion.excerpt('Threads.md', text), text[1:closed])
                self.assertEqual(companion.headings('\ufeff### Açık\n- a\n', 3), [1])
        self.assertEqual(companion.thread_section('\ufeff## Closed Threads\n### Eski iş\n- b\n'), (None, 1))
        self.assertEqual(companion.headings('# T\n\ufeff## Not\n', 2), [])
        for separator in ('\u2028', '\x0c'):
            with self.subTest(separator=separator):
                text = f'## Active Threads\n### Açık\n- a{separator}## Closed Threads\n- b\n'
                self.assertEqual(companion.thread_section(text), (0, None))
                self.assertEqual(companion.thread_section(f'x{separator}## Active Threads\n'),
                                 (None, None))

    def test_unterminated_example_does_not_create_another_handoff(self):
        text = ('## 2026-11-10 12:00\nCurrent work.\n```markdown\n```not-a-close\n'
                '## 2026-01-01 Example\nThis heading is still in the example.\n')
        self.assertEqual(companion.headings(text, 2), [0])
        self.assertEqual(companion.handoff_card(text), text)

    def test_thread_cards_use_real_topic_boundaries_after_a_suffixed_fence(self):
        text = ('## Active Threads\n### Current\nStatus: current.\nNext: review.\n\n'
                '```markdown\n```not-a-close\n### Example\nExample text.\n```\n\n'
                '### Later\nStatus: waiting.\nNext: follow up.\n')
        prefix, cards = companion.thread_cards(text)
        self.assertEqual(prefix, '## Active Threads\n')
        self.assertEqual([whole.split('\n', 1)[0] for whole, _ in cards], ['### Current', '### Later'])
        self.assertIn('### Example', cards[0][0])  # The full card keeps its source example.
        self.assertEqual(companion.thread_view(text, len(text)), text)

    def test_threads_excerpt_ignores_section_headings_in_examples(self):
        # An example of the file's own layout neither starts nor ends the open topics (#1001).
        live = ('## Active Threads\n### Current\nNext: review.\n'
                '```markdown\n## Closed Threads\n```\n### Later\nNext: follow up.\n\n')
        text = ('# Threads\n```markdown\n## Active Threads\nExample.\n```\n\n' + live +
                '## Closed Threads\nOLD_THREAD_CANARY\n')
        self.assertEqual(companion.excerpt('Threads.md', text), live)
        self.assertEqual(companion.thread_section(text),
                         (text.index(live), text.index('## Closed Threads\nOLD_THREAD_CANARY')))
        archive_first = '# Threads\n## Closed Threads\nOLD_THREAD_CANARY\n## Active Threads\nCurrent.\n'
        self.assertEqual(companion.excerpt('Threads.md', archive_first), '## Active Threads\nCurrent.\n')

NEW, OLD = 'LATEST_ENTRY', 'OLDER_ENTRY'

class JournalExcerptTest(unittest.TestCase):
    def test_the_newest_entry_opens_alone(self):
        noon, morning, ancient = ('2026-09-18 (öğlen)', NEW), ('2026-09-18 (sabah)', OLD), ('2026-08-01', OLD)
        timed = [('2026-09-18 (öğlen, 14:00)', NEW), ('2026-09-18 (sabah, 09:00)', OLD), ancient]
        journals = [[noon, morning, ancient], [ancient, morning, noon], timed, timed[::-1],
                    [('2026-09-17', NEW), ('2020-01-01', OLD)], [('2020-01-01', OLD), ('2026-09-17', NEW)]]
        for new, old in (('25 Aralık 2026', '9 Aralık 2026'), ('25.12.2026', '09.12.2026'),
                         ('2026-12-25', '9 December 2026'), ('Cuma, 25 Aralık 2026', 'Çarşamba, 9 Aralık 2026'),
                         ('📅 25 Aralık 2026', '📅 9 Aralık 2026'), ('Friday 25 December 2026', 'Wednesday 9 December 2026')):
            entries = [(new + ' · bugün', NEW), (old + ' · eski', OLD)]
            journals += [entries, entries[::-1]]
        # One date, or none, gives no direction: the bottom is the newest (#163).
        journals += [[('2026-09-30 (sabah)', OLD), ('2026-09-30 (öğlen)', NEW)], [('Sabah', OLD), ('Öğlen', NEW)]]
        # An undated entry at the writing end is the newest (#134), one at the other end is older.
        undated, day, before = ('Yeni gözlem', NEW), ('2026-09-20', OLD), ('2026-09-01', OLD)
        journals += [[undated, day], [day, undated], [undated, day, before], [before, day, undated],
                     [('Nasıl yazılır', OLD), before, ('2026-09-20', NEW)],
                     [('2026-09-20', NEW), before, ('Eski gözlem', OLD)]]
        plans = '15.01.2099 için plan', '15 Ocak 2099 için plan', 'Doğum günü (14.03.2021)'
        journals += [[('2026-10-12', NEW), (plan, OLD), ('2026-10-09', OLD)] for plan in plans]
        for entries in journals:
            with self.subTest(headings=[heading for heading, _ in entries]):
                newest = next(f'## {heading}\n{body}\n' for heading, body in entries if body == NEW)
                text = '# Journal\n' + ''.join(f'## {heading}\n{body}\n' for heading, body in entries)
                self.assertEqual(companion.excerpt('Journal.md', text), newest)
        for plan in plans:
            self.assertIsNone(companion.stamp('## ' + plan), plan)
        self.assertEqual(companion.stamp('## 14.03.2021 10:05 · eski'), ('2021-03-14', '10:05'))

class ThreadsExcerptTest(unittest.TestCase):
    def test_turkish_and_english_active_headings_stop_at_closed(self):
        for active in ('## Active Threads', '## Aktif konular', '## Açık konular', '## AÇIK KONULAR',
                       '## Acik konular', '## Açık', '## Open', '## Active topics',
                       '## Open questions', '## ACTIVE TOPICS'):
            for closed in ('## Closed Threads', '## Kapanan konular', '## Kapalı', '## Tamamlananlar', '## ✅ Biten konular',
                           '## BİTTİ', '## Done', '## Completed topics', '## Tamamlanmış işler (12)'):
                with self.subTest(active=active, closed=closed):
                    text = f'# Konular\n\n{active}\n### ACTIVE_THREAD\n\n{closed}\n### CLOSED_THREAD\n'
                    excerpt = companion.excerpt('Threads.md', text)
                    self.assertTrue(excerpt.startswith(active))
                    self.assertIn('ACTIVE_THREAD', excerpt)
                    self.assertNotIn('CLOSED_THREAD', excerpt)

    def test_heading_that_only_starts_like_open_is_not_the_active_section(self):
        for heading in ('Açıklama', 'Activity', 'Opening'):
            with self.subTest(heading=heading):
                text = f'# Konular\n## {heading}\nINTRO\n## Kapanan konular\n### CLOSED_THREAD\n'
                self.assertEqual(companion.excerpt('Threads.md', text), text)

    def test_work_that_is_not_finished_ends_no_section(self):
        for heading in ('Tamamlanacaklar', 'Tamamlanması gerekenler', 'Tamamlanmayanlar', 'Bitecek işler', 'Bitmeyenler',
                        'Bittikten sonra', 'Bitki bakımı', 'Biten haftadan kalanlar', 'Tamamlananlar ve kalanlar',
                        'Done, fatura bekleniyor'):
            with self.subTest(heading=heading):
                text = f'## Aktif konular\n### ACTIVE_THREAD\n## {heading}\n### OTHER\n'
                self.assertEqual(companion.excerpt('Threads.md', text), text)

    def test_open_work_below_the_finished_topics_is_still_shown(self):
        text = '## Aktif konular\n### ACTIVE_THREAD\n## {}\n### DONE_THREAD\n## Bekleyen işler\n### WAITING_THREAD\n'
        for heading in ('Tamamlananlar', '✅ Biten konular (3)', 'Done'):
            with self.subTest(heading=heading):
                excerpt = companion.excerpt('Threads.md', text.format(heading))
                self.assertIn('ACTIVE_THREAD', excerpt)
                self.assertIn('WAITING_THREAD', excerpt)
                self.assertNotIn('DONE_THREAD', excerpt)

class HandoffAndPersonExcerptTest(unittest.TestCase):
    def test_last_session_keeps_the_archive_pointer_and_drops_the_old_cards(self):
        latest = '## 2026-10-18 10:00 · latest · 12345678\n- **Ne yapıldı:** En son çalışma yapıldı.\n\n'
        pointer = 'Arşivlenen metin: `🔮 850-Companion/Arşiv/Last-Session-2026-10.md`'
        text = companion.excerpt('Last-Session.md', latest + '## Önceki oturumlar\n' + pointer + '\n')
        self.assertIn(latest, text)
        self.assertIn('## Önceki oturumlar\n' + pointer, text)
        text = companion.excerpt('Last-Session.md', latest + '## Önceki oturumlar\n'
                                 '## 2026-10-10 12:00 · old · 87654321\n- Eski oturum gövdesi uzun metin.\n')
        self.assertIn('latest', text)
        self.assertNotIn('old', text)
        self.assertNotIn('Eski oturum gövdesi', text)

    def test_excerpt_person_strips_empty_placeholders(self):
        cleaned = companion.excerpt_person(
            '# Ayşe Yılmaz\n\n## Beyan\n- 2026-10-12 (kullanıcı): Danışman hocam.\n\n'
            '## Çıkarım (onay bekliyor)\n<!-- Boş tahminler -->\n\n'
            '## Temaslar\n- 2026-10-15: Tez toplantısı.\n\n## Kaynaklar\n<!-- Kaynak bağlantıları -->\n')
        self.assertIn('# Ayşe Yılmaz', cleaned)
        self.assertIn('Danışman hocam.', cleaned)
        self.assertIn('Tez toplantısı.', cleaned)
        self.assertNotIn('Çıkarım (onay bekliyor)', cleaned)
        self.assertNotIn('Kaynaklar', cleaned)
        self.assertNotIn('<!--', cleaned)

class ThreadOverviewTest(unittest.TestCase):
    def test_legacy_overview_keeps_pending_sentence_without_inventing_fields(self):
        text = ('## Açık konular\n### Bir\n**Durum (2026-10-01):** Deneme bitti. '
                'Eski ayrıntı. Açık: onay bekliyor.\n\n'
                '### Two\nPrototype ready. History detail. Next: run the check.\n')
        result = companion.thread_overview(text)
        self.assertIn('**Durum (2026-10-01):** Deneme bitti.', result)
        self.assertIn('Açık: onay bekliyor.', result)
        self.assertIn('Next: run the check.', result)
        self.assertNotIn('Eski ayrıntı.', result)
        self.assertNotIn('History detail.', result)
        self.assertIn('read source', result)
        # Without a topic heading outside a code block the notes stay as written.
        text = '## Active Threads\nNo headings.\n```md\n### Example\n```\n'
        self.assertEqual(companion.thread_overview(text), text)

    def test_history_list_item_does_not_extend_the_current_status_or_next_step(self):
        for history in ('- Geçmiş:', '* History:', '+ GEÇMİŞ:'):
            with self.subTest(history=history):
                source = ('## Active Threads\n### Topic\n- Status: READY\n  Wrapped state.\n'
                          f'{history} OLD_STATE\n- Sonraki adım: CHECK\n  Wrapped action.\n'
                          '  - History: nested argument\n- Geçmiş zaman: keep this too\n'
                          f'{history} OLD_STEP\n  Old detail.\n')
                for brief in (False, True):
                    view = companion.thread_overview(source, brief=brief)
                    self.assertIn('READY\n  Wrapped state.', view)
                    self.assertIn('CHECK\n  Wrapped action.\n  - History: nested argument', view)
                    self.assertIn('Geçmiş zaman: keep this too', view)
                    self.assertNotIn('OLD_', view)
                    self.assertNotIn('Old detail.', view)
                    self.assertEqual(companion.thread_view(source, len(source), brief=brief), source)

    def test_fenced_example_fields_never_replace_current_thread_fields(self):
        status = '**Status:** REAL_STATE\n  Wrapped current status.'
        step = '**Next step:** REAL_NEXT\n  Wrapped current step.'
        cases = (
            ('```text', '', '```'),
            ('~~~markdown', '```\nNext: EXAMPLE_OTHER_MARK\n', '~~~'),
            ('````text', '```\nNext: EXAMPLE_SHORT_CLOSE\n', '`````'),
            ('   ```text', '', '   ```'),
            ('```text', '```not-a-close\nNext: EXAMPLE_SUFFIX_CLOSE\n', '```'),
        )
        for opener, inside, closer in cases:
            with self.subTest(opener=opener, inside=inside):
                text = ('## Active Threads\n### Topic\nExample field syntax:\n' + opener +
                        '\nStatus: EXAMPLE_STATE\nNext: EXAMPLE_NEXT\n' + inside + closer + '\n\n' +
                        status + '\n' + step + '\n\n' + 'Old history. ' * 300)
                for brief in (False, True):
                    for result in (companion.thread_overview(text, brief=brief),
                                   companion.thread_view(text, 500, brief=brief)):
                        self.assertIn(status, result)
                        self.assertIn(step, result)
                        self.assertNotIn('EXAMPLE_', result)
                        self.assertNotIn('```', result)
                        self.assertNotIn('~~~', result)
                        self.assertIn('read source', result)
                self.assertEqual(companion.thread_view(text, len(text)), text)

    def test_thread_prose_fallback_does_not_promote_fenced_pending_actions(self):
        text = ('## Active Threads\n### Topic\nPrototype ready.\n\n'
                '```text\nNext: EXAMPLE_NEXT.\n```\n\nPending: REAL_NEXT.\n')
        result = companion.thread_overview(text)
        self.assertIn('Prototype ready.', result)
        self.assertIn('Pending: REAL_NEXT.', result)
        self.assertNotIn('EXAMPLE_', result)
        unfinished = '## Active Threads\n### Topic\nPrototype ready.\n```text\nNext: EXAMPLE_NEXT.'
        result = companion.thread_overview(unfinished)
        self.assertIn('Prototype ready.', result)
        self.assertNotIn('EXAMPLE_', result)

    def test_a_list_below_a_label_that_stands_alone_is_shown(self):
        def shown(body):
            return companion.thread_overview('## Active Threads\n### Konu\n' + body)
        for body in ('**Durum:** Bekliyor.\n\n**Sonraki adımlar:**\n\n- Faturayı kes\n- Depoya sor\n\nOLD.\n',
                     '**Next steps:**\n- **Faturayı** kes\n- **Depoya** sor\n- 2026-10-01: OLD\n',
                     '**Sonraki adımlar:**\n\n- 5 Ocak 2099: Faturayı kes\n- 2099-01-06: Depoya sor\n- 1 Ekim 2026: OLD\n',
                     '**Sonraki adımlar:**\n- **Faturayı** kes\n- **Depoya** sor\n**Kaynak:** OLD\n',
                     'Sonraki adım:\n\n1. Faturayı kes\n\n2. Depoya sor\n\n- **Dosyalar:** OLD\n'):
            with self.subTest(body=body):
                view = shown(body)
                for word in ('Faturayı', 'Depoya'):
                    self.assertIn(word, view)
                self.assertNotIn('OLD', view)
        for rest in ('2026-10-01: OLD\n', '- 01.10.2026: OLD\n', '#### Geçmiş\nOLD\n', '- Geçmiş: OLD\n',
                     '**Kaynak:** OLD\n', '---\nOLD\n', '<!-- OLD -->\n'):
            with self.subTest(rest=rest):
                view = shown('**Durum:** Bekliyor.\n\n**Sonraki adım:**\n\n' + rest)
                self.assertIn('Bekliyor.', view)
                self.assertNotIn('OLD', view)

    def test_a_shorter_overview_marker_can_preserve_all_fields_at_the_boundary(self):
        source = '## Active Threads\n' + '\n\n'.join(
            f'### Topic {i}\nStatus: ready {i}\nNext: verify {i}' for i in range(9))
        overview = companion.thread_overview(source)
        text = companion.clip_threads(overview, len(overview) - 1)
        self.assertLessEqual(len(text), len(overview) - 1)
        for i in range(9):
            self.assertIn(f'Status: ready {i}', text)
            self.assertIn(f'Next: verify {i}', text)

    def test_clip_threads_never_starves_status_for_headings(self):
        overview = companion.thread_overview('## Açık konular\n' + '\n\n'.join(
            f'### Konu {i:03d}\n**Durum:** DURUM_{i:03d}.\n**Sonraki adım:** ADIM_{i:03d}.' for i in range(300)))
        previous = 0
        for budget in range(3000, 12001, 250):
            text = companion.clip_threads(overview, budget)
            self.assertLessEqual(len(text), budget)
            self.assertIn('read source', text)
            steps = sum(f'ADIM_{i:03d}.' in text for i in range(300))
            self.assertGreaterEqual(steps, previous, budget)
            previous = steps
        self.assertGreater(previous, 100)

    def test_a_cut_topic_line_keeps_the_link_to_its_note(self):
        links = [f'[[Projeler/Klasor-{i:02d}/Durum-2026-12-{i + 10}|durum]]' for i in range(12)]
        overview = companion.thread_overview('## Active Threads\n' + '\n\n'.join(
            f'### Konu {i:02d}\n**Durum:** {"rapor hazır " * 6}. {link}\n\n**Sonraki adım:** {"liste gönder " * 9}.'
            for i, link in enumerate(links)))
        for budget in range(1000, len(overview), 100):
            with self.subTest(budget=budget):
                text = companion.clip_threads(overview, budget)
                self.assertLessEqual(len(text), budget)
                self.assertEqual(len(companion.headings(text, 3)), 12)
        text = companion.clip_threads(overview, 2800)
        for i, link in enumerate(links):
            self.assertIn(link, text)
        self.assertEqual(text.count('**Durum:** rapor hazır'), 12)
        self.assertEqual(text.count('**Sonraki adım:** liste gönder'), 12)

    def test_the_words_before_a_link_are_shortened_to_save_it(self):
        words, link = 'rapor hazır ' * 10, '[[Projeler/Ev/Durum|durum]]'
        least = 42 + len(link)
        for size in (len(words + link) - 1, 100, least):
            with self.subTest(size=size):
                text = companion.cut_line(words + link + ' sonra', size)
                self.assertLessEqual(len(text), size)
                self.assertTrue(text.endswith('… ' + link), text)
                self.assertTrue(words.startswith(text.removesuffix('… ' + link) + ' '), 'cut inside a word')
        self.assertEqual(companion.cut_line('**Sonraki adım:** Raporu müşteriye gönderme. ' + link, 70),
                         '**Sonraki adım:** Raporu müşteriye… ' + link)

    def test_a_line_is_cut_as_before_when_no_link_can_be_saved(self):
        words, link = 'rapor hazır ' * 10, '[[Projeler/Ev/Durum|durum]]'
        for line, size in ((words + link, 68), (words + link, 0), (words, 100), (words + '![[kroki.png]]', 125),
                           ('rapor hazır ' * 5 + '[[Ev|yeni durum]] ' + link, 85)):  # the first link stays whole
            with self.subTest(line=line[-20:], size=size):
                self.assertEqual(companion.cut_line(line, size), line[:size])


class ContinuityQuestionTest(unittest.TestCase):
    def test_returning_after_a_break_is_a_continuity_question(self):
        for query in (
            'Nerede kaldık?', 'Nerede kalmıştık?', 'nerede kaldığımızı hatırlıyor musun?', 'Nerede kalmıştım?',
            'Nerede kalmışız?', 'Kod incelemesinde nerede kaldım?', 'nerede kaldigimizi hatırlat',
            'Nerede kaldik acaba?', 'nerede kalmistik', 'nerde kaldık', 'nerde kalmıştık', 'nerede kaldıydık',
            'nerede kaldıydım',
            'nerde kaldigimizi soyle', 'en son nerede kaldığım yeri göster', 'nerede kalmışım',
            'nerede kaldıysak oradan devam edelim', 'NERDE KALMIŞTIK', 'NEREDE KALDIĞIMIZI SÖYLE',
            'nerde kaldıgımızı hatırlat', 'ne yaptık', 'son oturum', 'beni hatırla', 'sen kimsin',
            'where did we leave off', 'who are you', 'bir haftalık tatilden döndük, neler yapmıştık',
            'bir haftalik tatilden donduk, neler yapmistik', 'neredeydik', 'kaldığımız yer neresi', 'son durum ne',
            'ne olmuştu', 'neler yaptık', 'what did we do', 'catch me up', 'hatirlat bana nerede kaldik',
            'Tatilden döndüm, özet geç', 'Son durumumuz nedir?', 'What did we work on yesterday?', 'where were we?',
            'kisiligim', 'kişiligim', 'NEREDEYDİK', 'KALDIĞIMIZ YER', 'NELER YAPMIŞTIK', 'where did we leave',
            'kişiliğim', 'Nerede bırakmıştık?', 'NERDE BIRAKTIK', 'en son nerede bıraktım', 'kaldığım yerden devam edelim',
            'bıraktığımız yerden sürdürelim', 'continue where we left off',
        ):
            with self.subTest(query=query):
                self.assertTrue(relevant(query))

    def test_third_person_and_ordinary_questions_stay_out(self):
        for query in (
            'Kargo nerede kaldı acaba, kontrol eder misin?', 'Bu ürün nerede kaldı, hâlâ gelmedi mi?',
            'Siparişim nerede kalıyor?', 'Kargo nerede kalmış?', 'Paket nerede kalacak?', 'Bugün toplantı nerede?',
            "Python'da liste nasıl sıralanır?", 'Kargonun nerede kaldığını kontrol eder misin?',
            'Paketin nerede kaldığı belli değil', 'nerde kaldı bu kargo', 'Kargoların nerede kaldıklarını kontrol et',
            'Paketlerin nerede kaldiklarini bul', 'Misafirler nerede kalacaklar?', 'Kargonun son durumu ne?',
            'Siparişin son durumu nedir', 'Bu fonksiyon ne yapıyor?', 'Neden olmuştu bu hata, logu aç', 'Ne yapalım?',
            'Kargoyu nerede bırakmışlar?', 'Bu satır nerede bırakılıyor?', 'add the item we left off the list',
            'Yedek anahtarı nerede bıraktım?', 'arabayı nerde bırakmıştım',
            'kişi listesi', 'Make a catchy title', 'what does this do', 'where is the config',
        ):
            with self.subTest(query=query):
                self.assertFalse(relevant(query))

DIRECTORY = '🔮 850-Companion'
POINTER = '@import; not repeated here]'


class ClientImportsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='client-imports-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        (self.vault / DIRECTORY).mkdir(parents=True)
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        if source.startswith(DIRECTORY):
            self.store.ingest(dict(id=source, source=source, text=text, kind='note', status='active',
                                   updated_at='2026-11-01T00:00:00Z'))

    def link(self, link, target):
        path = self.vault / link
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Windows stores relative symlink targets verbatim: use native separators.
            os.symlink(Path(target), path)
        except (OSError, NotImplementedError):
            self.skipTest('symbolic links unavailable')
        self.assertTrue(path.is_symlink())
        self.assertEqual(path.resolve(strict=True), (path.parent / target).resolve(strict=True))

    def seed(self):
        self.rules = [f'- Kural {i}: Şifre ve Müşteri ayrıntısını koru, sentetik talimat {i}.' for i in range(30)]
        self.write(f'{DIRECTORY}/Kurallar.md', '# Kurallar\n' + '\n'.join(
            rule + ' **neden:** ' + 'Gerekçe ayrıntısı. ' * 10 for rule in self.rules) + '\n')
        self.write(f'{DIRECTORY}/Core.md', '# Kimlik\nCORE_CANARY ' + 'Kimlik ayrıntısı. ' * 60 + '\n')
        self.write(f'{DIRECTORY}/Threads.md', '## Active Threads\n' + '\n\n'.join(
            f'### Konu {i}\n**Durum:** DURUM_{i} hazır.\n**Sonraki adım:** ADIM_{i} çalıştır.\n\n'
            + 'Geçmiş ayrıntı. ' * 50 for i in range(14)) + '\n')
        self.write(f'{DIRECTORY}/Last-Session.md', '# Son oturum\n## 2026-11-01 10:00 · a · 11111111\nKART_A '
                   + 'devir. ' * 120 + '\n## 2026-10-31 09:00 · b · 22222222\nKART_B ' + 'devir. ' * 120 + '\n')

    def run_hook(self, cwd, harness='claude', event='SessionStart', **extra):
        payload = dict(hook_event_name=event, session_id='imports-' + harness, cwd=str(cwd), **extra)
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.store.state_dir), '--harness', harness]
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
            hook.main()
        result = json.loads(output.getvalue())
        text = (result['injectSteps'][0]['ephemeralMessage'] if harness == 'antigravity' else
                result['hookSpecificOutput']['additionalContext'])
        cap = companion.CLIENT_TEXT_LIMITS.get(harness)
        if cap:
            self.assertLessEqual(companion.client_size(harness, text), cap[0])
        return text

    def test_alias_inside_and_outside_the_vault(self):
        self.seed()
        companion.save_context(self.store.state_dir, 9500)
        self.link('.claude/kurallar.md', f'../{DIRECTORY}/Kurallar.md')
        self.write('CLAUDE.md', '# Vault\n@.claude/kurallar.md\n')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        for cwd, client in ((self.vault, 'claude'), (self.vault, 'codex'), (outside, 'claude')):
            text = self.run_hook(cwd, client)
            self.assertIn(self.rules[0], text)
            self.assertNotIn(POINTER, text)

    def test_session_start_keeps_rules_whatever_the_import_line_says(self):
        self.seed()
        baseline = companion.rules_opening(self.store, 1000)
        original = {path: path.read_bytes() for path in (self.vault / DIRECTORY).glob('*.md')}
        self.assertTrue(baseline['clipped'])
        path = DIRECTORY.replace(' ', chr(92) + ' ') + '/Kurallar.md'
        for line in (f'@{path}', f'| Kurallar | @{path} |', f'Bkz. `@./{path}`', f'@./{path}'):
            self.write('CLAUDE.md', '# Vault\n' + line + '\n')
            self.assertIn(self.rules[0], self.run_hook(self.vault))
            self.assertEqual(companion.rules_opening(self.store, 1000), baseline)
        for settings in ('settings.json', 'settings.local.json'):
            self.write('.claude/' + settings, json.dumps({'claudeMdExcludes': [str(self.vault / 'CLAUDE.md')]}))
            self.assertIn(self.rules[0], self.run_hook(self.vault))

        self.assertEqual({p: p.read_bytes() for p in original}, original)

    def test_all_clients_keep_sources_at_start_resume_compact_and_continuity(self):
        self.seed()
        companion.save_context(self.store.state_dir, 9500)
        self.write('CLAUDE.md', f'@./{DIRECTORY.replace(" ", chr(92) + " ")}/Kurallar.md\n')
        for harness in ('claude', 'codex', 'hermes', 'antigravity', 'opencode', 'omp', 'kiro', 'pi'):
            for source in ('startup', 'resume', 'compact'):
                with self.subTest(harness=harness, source=source):
                    text = self.run_hook(self.vault, harness, source=source)
                    self.assertIn(self.rules[0], text)
                    self.assertNotIn(POINTER, text)
            with self.subTest(harness=harness, event='UserPromptSubmit'):
                text = self.run_hook(self.vault, harness, event='UserPromptSubmit', prompt='Where did we leave off?')
                self.assertIn(self.rules[0], text)
                self.assertNotIn(POINTER, text)

    def test_import_candidates_do_not_bypass_privacy_trust_or_freshness(self):
        self.seed()
        for filename, fields in (('Core.md', {'visibility': 'private'}),
                                 ('Soul.md', {'trust': 'untrusted'})):
            source = f'{DIRECTORY}/{filename}'
            text = filename.upper() + '_HIDDEN_CANARY'
            path = self.vault / source
            path.write_text('---\n' + json.dumps(fields) + '\n---\n' + text, encoding='utf-8')
            with self.store._connect() as db:
                db.execute('DELETE FROM records WHERE id=?', (source,))
            self.store.ingest(dict(id=source, source=source, text=text, kind='note', status='active',
                                   updated_at='2026-11-01T00:00:00Z', **fields))
        (self.vault / DIRECTORY / 'Last-Session.md').write_text('CHANGED_HANDOFF_CANARY')
        escaped = DIRECTORY.replace(' ', chr(92) + ' ')
        self.write('CLAUDE.md', ''.join(f'@./{escaped}/{name}\n' for name in companion.NAMES))
        for harness in ('claude', 'codex', 'hermes', 'antigravity', 'opencode', 'omp', 'kiro', 'pi'):
            with self.subTest(harness=harness):
                text = companion.context(self.store, 9500, 's' * 24, harness)
                for canary in ('CORE.MD_HIDDEN_CANARY', 'SOUL.MD_HIDDEN_CANARY',
                               'CHANGED_HANDOFF_CANARY', 'KART_A', 'KART_B'):
                    self.assertNotIn(canary, text)
                self.assertIn(self.rules[0], text)
                self.assertNotIn(POINTER, text)
                self.assertIn('Missing/unavailable companion sources', text)
                self.assertIn('Changed companion sources excluded', text)


if __name__ == '__main__':
    unittest.main()
