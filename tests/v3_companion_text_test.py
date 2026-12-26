"""What the companion reads out of one note, without a vault: whole-line cuts, headings and code
blocks, the newest journal entry and handoff card, topic overviews, continuity questions. Synthetic text."""
from pathlib import Path
import random
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion
from beyin_v3_companion import clip, ends, fold, relevant

MARKER = re.compile(r'\n\[truncated: (rules \d+-\d+ \(\d+ of \d+\)|\d+ characters) omitted here; read source\]\n')


def split(text, result):
    match = MARKER.search(result)
    head, closing = result[:match.start()], result[match.end():]
    return head, closing, match[1]


class EndsTest(unittest.TestCase):
    def rules(self, seed, count, widths):
        rng = random.Random(seed)
        return '# Kurallar\n' + ''.join(f'- kural {i}: ' + 'x' * rng.randint(0, rng.choice(widths)) + '\n'
                                        for i in range(count))

    def test_text_that_fits_is_returned_untouched(self):
        text = self.rules(1, 5, (40,))
        self.assertEqual(ends(text, len(text)), text)
        self.assertEqual(ends(text, len(text) + 500), text)

    def test_ends_keep_whole_lines_and_leave_no_whole_line_unused(self):
        cases = 0
        for seed in range(400):
            text = self.rules(seed, 10 + seed % 90, (20, 60, 200))
            budget = random.Random(seed).randint(200, len(text) - 1)
            result = ends(text, budget)
            if result is None:
                continue
            cases += 1
            with self.subTest(seed=seed, budget=budget):
                self.assertLessEqual(len(result), budget)
                head, closing, named = split(text, result)
                self.assertTrue(text.startswith(head))
                self.assertTrue(text.endswith(closing))
                # The marker names the rules that start in the gap, or the characters
                # when no rule starts there.
                start = len(text) - len(closing)
                self.assertGreater(start - len(head), 0)
                rules = [match.start() for match in re.finditer(r'^- ', text, re.M)]
                kept = sum(rule < len(head) for rule in rules)
                dropped = sum(len(head) <= rule < start for rule in rules)
                self.assertEqual(named, f'rules {kept + 1}-{kept + dropped} ({dropped} of {len(rules)})'
                                 if dropped else f'{start - len(head)} characters')
                # Whole lines, unless one line alone is longer than its end's share.
                self.assertTrue(head.endswith('\n') or '\n' not in head)
                self.assertTrue(text[:len(text) - len(closing)].endswith('\n') or '\n' not in closing[:-1])
                # Maximal: neither the next opening line nor the previous closing line fits
                # in what the widest possible marker leaves.
                total = len(rules)
                widest = max(len(f'\n[truncated: {len(text)} characters omitted here; read source]\n'),
                             len(f'\n[truncated: rules {total}-{total} ({total} of {total}) omitted here; read source]\n'))
                slack = budget - widest - len(head) - len(closing)
                following = text[len(head):text.find('\n', len(head)) + 1]
                previous = text[text.rfind('\n', 0, start - 1) + 1:start]
                self.assertTrue(len(following) >= start - len(head) or len(following) > slack, following)
                self.assertTrue(len(previous) >= start - len(head) or len(previous) > slack, previous)
        self.assertGreater(cases, 300)

    def test_short_lines_fill_the_budget(self):
        text = ''.join(f'- kural {i:03d}: kisa bir kural\n' for i in range(300))
        for budget in (500, 1000, 2000, 3000, 5000):
            with self.subTest(budget=budget):
                result = clip(text, budget, both=True)
                self.assertLessEqual(len(result), budget)
                self.assertGreaterEqual(len(result), budget - 2 * 26)
                self.assertIn('kural 000', result)
                self.assertIn('kural 299', result)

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

    def test_text_without_list_items_reserves_only_the_character_marker(self):
        text = ''.join(f'duz paragraf satiri {i:02d} ' + 'y' * 50 + '\n' for i in range(400))
        widest = len(f'\n[truncated: {len(text)} characters omitted here; read source]\n')
        line = len(text.split('\n', 1)[0]) + 1
        for budget in range(1500, 1500 + line):
            with self.subTest(budget=budget):
                head, closing, named = split(text, ends(text, budget))
                self.assertEqual(named, f'{len(text) - len(head) - len(closing)} characters')
                # Every line is the same length: the ends fill all that this one marker leaves.
                self.assertGreater(len(head) + len(closing) + line, budget - widest)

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

    def test_heading_offsets_ignore_examples_until_a_bare_matching_close(self):
        for level in (2, 3):
            for newline in ('\n', '\r\n'):
                for opener, invalid_close, closer in self.CASES:
                    with self.subTest(level=level, newline=newline, opener=opener,
                                      invalid_close=invalid_close):
                        first, example, later = ('#' * level + ' ' + label
                                                 for label in ('Current', 'Example', 'Later'))
                        text = newline.join((first, opener, invalid_close, example,
                                             'Example content.', closer, later, 'Live content.'))
                        self.assertEqual(companion.headings(text, level),
                                         [text.index(first), text.index(later)])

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
        # Code at the margin has left its item; the closing line still ends it and hides no topic.
        text = '### Kurulum\n- ```sh\nnpm test\n```\n### Fatura\n'
        self.assertEqual(companion.headings(text, 3), [0, text.index('### Fatura')])
        # A list line or a comment inside the code is no end of it.
        for code in ('- name: x', '# yorum'):
            text = '### Eski\n- ```sh\nnpm test\n```\n- ```yaml\n' + code + '\n```\n\n### Tez\nYarın teslim.\n'
            with self.subTest(code):
                self.assertEqual(companion.headings(text, 3), [0, text.index('### Tez')])

    def test_latest_handoff_keeps_current_tail_after_a_suffixed_fence(self):
        for opener, invalid_close, closer in self.CASES:
            with self.subTest(opener=opener, invalid_close=invalid_close):
                current = ('# Handoff\n## 2026-11-10 12:00\nCurrent work.\n' + opener + '\n' +
                           invalid_close + '\n## 2026-01-01 Example\nExample card.\n' + closer +
                           '\nCURRENT_NEXT_STEP: request the review.\n')
                text = current + '\n## 2026-11-09 12:00\nOLDER_HANDOFF_CANARY\n'
                self.assertEqual(companion.handoff_card(text), current)

    def test_journal_examples_neither_win_the_date_nor_split_the_entry(self):
        for opener, invalid_close, closer in self.CASES:
            with self.subTest(opener=opener):
                example = f'{opener}\n{invalid_close}\n## 2099-01-01\nExample.\n{closer}\n'
                current = '## 2026-11-10\nCurrent.\n' + example + 'Still current.\n'
                older = '## 2026-11-09\nOlder.\n' + example
                for entries in (current + older, older + current):
                    self.assertEqual(companion.excerpt('Journal.md', '\ufeff' + entries), current)

    def test_handoff_keeps_tail_and_only_the_real_archive_pointer(self):
        for title in ('## Previous sessions', '## Önceki oturumlar'):
            with self.subTest(title=title):
                example = f'```markdown\n{title}\nArchive: sample.md\n```\n'
                current = '## 2026-11-10\nCurrent.\n' + example + 'Next: review.\n'
                history = title + '\n' + example + 'Archive: real.md\n## 2026-11-09\nOlder.\n'
                self.assertEqual(companion.excerpt('Last-Session.md', '\ufeff' + current + history),
                                 current + title + '\nArchive: real.md\n')

    def test_inline_fence_after_unicode_line_separator_does_not_hide_real_heading(self):
        for separator in ('\u2028', '\x0c', '\r'):
            with self.subTest(separator=separator):
                old = '## 2026-11-09\nExample' + separator + '```md\n'
                new = '## 2026-11-10\nCurrent.\n'
                self.assertEqual(companion.excerpt('Journal.md', old + new), new)
                history = '## Previous sessions\n## 2026-11-08\nOld.\n'
                self.assertEqual(companion.excerpt('Last-Session.md', old + history), old)

    def test_mid_line_headings_stay_in_the_body(self):
        for separator in ('\u2028', '\x0c', '\r'):
            with self.subTest(separator=separator):
                current = f'## 2026-11-10\nNote{separator}## 2099-01-01\nCurrent.\n'
                self.assertEqual(companion.excerpt('Journal.md', current), current)
                card = f'## 2026-11-10\nNote{separator}## Previous\nNext: review.\n'
                self.assertEqual(companion.excerpt('Last-Session.md', card), card)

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
        # The closed heading right after the BOM bounds the section too: with no active heading
        # a new thread goes before the closed section, as it does in a file without a BOM.
        self.assertEqual(companion.thread_section('\ufeff## Closed Threads\n### Eski iş\n- b\n'), (None, 1))
        # A BOM is only a marker at the start of the file, not a heading prefix elsewhere.
        self.assertEqual(companion.headings('# T\n\ufeff## Not\n', 2), [])
        # Without a BOM the section bounds stay as before: a heading after U+2028 or a form
        # feed is not a Markdown line start, so it does not open or close the section.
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
        self.assertEqual([whole.split('\n', 1)[0] for whole, _ in cards],
                         ['### Current', '### Later'])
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
                         ('2026-12-25', '9 December 2026')):
            entries = [(new + ' · bugün', NEW), (old + ' · eski', OLD)]
            journals += [entries, entries[::-1]]
        # One date, or none, gives no direction: the bottom is the newest (#163).
        journals += [[('2026-09-30 (sabah)', OLD), ('2026-09-30 (öğlen)', NEW)], [('Sabah', OLD), ('Öğlen', NEW)]]
        # An undated entry at the writing end is the newest (#134), one at the other end is older.
        undated, day, before = ('Yeni gözlem', NEW), ('2026-09-20', OLD), ('2026-09-01', OLD)
        journals += [[undated, day], [day, undated], [undated, day, before], [before, day, undated],
                     [('Nasıl yazılır', OLD), before, ('2026-09-20', NEW)],
                     [('2026-09-20', NEW), before, ('Eski gözlem', OLD)]]
        # A heading that only mentions a date is not that day's entry.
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

    def test_written_and_dotted_dates_order_the_handoff_cards(self):
        for new, old in (('25 Aralık 2026', '9 Aralık 2026'), ('25.12.2026', '09.12.2026'),
                         ('2026-12-25', '9 December 2026')):
            with self.subTest(new=new):
                cards = f'# Son oturum\n\n## {new} 10:00 · yeni\nLATEST_CARD\n\n## {old} 09:00 · eski\nOLDER_CARD\n'
                self.assertNotIn('OLDER_CARD', companion.handoff_card(cards))

    def test_other_sources_are_returned_untouched(self):
        self.assertEqual(companion.excerpt('Core.md', '# Kimlik\n## 2026-09-18\nx\n'), '# Kimlik\n## 2026-09-18\nx\n')


class ThreadsExcerptTest(unittest.TestCase):
    """Active threads end at the closed section under every heading the engine writes."""
    def test_turkish_and_english_active_headings_stop_at_closed(self):
        for active in ('## Active Threads', '## Aktif konular', '## Açık konular', '## AÇIK KONULAR',
                       '## Acik konular', '## Açık', '## Open', '## Active topics',
                       '## Open questions', '## ACTIVE TOPICS'):
            for closed in ('## Closed Threads', '## Kapanan konular', '## Kapalı'):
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

    def test_explicit_current_fields_take_precedence_over_dated_history(self):
        text = ('## Active Threads\n### Topic\nStatus: ready\nNext: verify\n\n'
                '**Durum (2026-09-01):** old status\nOld history.\n')
        result = companion.thread_overview(text)
        self.assertIn('Status: ready\nNext: verify', result)
        self.assertNotIn('old status', result)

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
                # Affordable full cards still carry their exact original examples.
                self.assertEqual(companion.thread_view(text, len(text)), text)

    def test_thread_prose_fallback_does_not_promote_fenced_pending_actions(self):
        text = ('## Active Threads\n### Topic\nPrototype ready.\n\n'
                '```text\nNext: EXAMPLE_NEXT.\n```\n\nPending: REAL_NEXT.\n')
        result = companion.thread_overview(text)
        self.assertIn('Prototype ready.', result)
        self.assertIn('Pending: REAL_NEXT.', result)
        self.assertNotIn('EXAMPLE_', result)
        # An unfinished example is not a live action either.
        unfinished = '## Active Threads\n### Topic\nPrototype ready.\n```text\nNext: EXAMPLE_NEXT.'
        result = companion.thread_overview(unfinished)
        self.assertIn('Prototype ready.', result)
        self.assertNotIn('EXAMPLE_', result)

    def test_section_clipping_is_bounded_and_spreads_room_across_topics(self):
        text = '## Active Threads\n' + '\n'.join(
            f'### Topic {i}\nStatus: ' + 'state ' * 80 + '\nNext: ' + 'step ' * 80 for i in range(9))
        for budget in (0, 1, 80, 500, 1000, 3000, 20000):
            with self.subTest(budget=budget):
                result = companion.clip_threads(text, budget)
                self.assertLessEqual(len(result), budget)
                if 500 <= budget < len(text):
                    for i in range(9):
                        self.assertIn(f'### Topic {i}', result)
                    self.assertIn('read source', result)

    def test_a_shorter_overview_marker_can_preserve_all_fields_at_the_boundary(self):
        source = '## Active Threads\n' + '\n\n'.join(
            f'### Topic {i}\nStatus: ready {i}\nNext: verify {i}' for i in range(9))
        overview = companion.thread_overview(source)
        text = companion.clip_threads(overview, len(overview) - 1)
        self.assertLessEqual(len(text), len(overview) - 1)
        for i in range(9):
            self.assertIn(f'Status: ready {i}', text)
            self.assertIn(f'Next: verify {i}', text)

    def test_thread_view_is_whole_overview_or_marked(self):
        text = '## Active Threads\n' + '\n\n'.join(
            f'### Topic {i}\nStatus: ready {i}\nNext: verify {i}\n\nHISTORY_{i} ' + 'old ' * 30 for i in range(5))
        overview = companion.thread_overview(text)
        self.assertEqual(companion.thread_view(text, len(text)), text)
        self.assertEqual(companion.thread_view(text, len(overview)), overview)
        for budget in range(0, len(text) + 1, 37):
            with self.subTest(budget=budget):
                view = companion.thread_view(text, budget)
                self.assertLessEqual(len(view), budget)
                self.assertEqual(view, companion.thread_view(text, budget))
                if len(overview) <= budget < len(text):
                    for i in range(5):
                        self.assertIn(f'Status: ready {i}', view)
                        self.assertIn(f'Next: verify {i}', view)
                    self.assertIn('read source', view)

    def test_clip_threads_never_starves_status_for_headings(self):
        overview = companion.thread_overview('## Açık konular\n' + '\n\n'.join(
            f'### Konu {i:03d}\n**Durum:** DURUM_{i:03d}.\n**Sonraki adım:** ADIM_{i:03d}.' for i in range(300)))
        previous = 0
        for budget in range(3000, 12001, 250):
            text = companion.clip_threads(overview, budget)
            self.assertLessEqual(len(text), budget)
            self.assertIn('read source', text)
            steps = sum(f'ADIM_{i:03d}.' in text for i in range(300))
            # More room never shows fewer next steps (the headings-only cliff, review 7 Nov).
            self.assertGreaterEqual(steps, previous, budget)
            previous = steps
        self.assertGreater(previous, 100)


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
            'kişiliğim',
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
            'kişi listesi', 'Make a catchy title', 'what does this do', 'where is the config',
        ):
            with self.subTest(query=query):
                self.assertFalse(relevant(query))

    def test_fold_keeps_turkish_words_readable(self):
        self.assertEqual(fold('İSTANBUL Şifre Müşteri Arşiv ığdır â'), 'istanbul sifre musteri arsiv igdir a')


if __name__ == '__main__':
    unittest.main()
