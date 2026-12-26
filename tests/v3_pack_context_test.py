#!/usr/bin/env python3
"""What fits into one answer: fair packing (#79), `context --list` (#974) and `context --share` (#975)."""
import hashlib
import json
import os
from pathlib import Path
import random
import re
import string
import sys
import tempfile
import unicodedata
import unittest

from v3_in_process import as_text, beyin_here, run_here
from v3_package_helpers import (ROOT, ScratchDirectory, inherited_env, install, isolated_env, patient_hook, run_python,
                                snapshot)

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path[:0] = [str(SCRIPTS), str(ROOT / 'scripts')]
import beyin_entry  # noqa: E402
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_preferences as preferences  # noqa: E402
from beyin_v3 import _json, pack_context, render_context  # noqa: E402

CLI = ROOT / 'scripts/beyin_v3.py'
MARKER = runtime.CONTEXT_MARKER
HOOK_PREFIX = ('Receipt session=000000000000000000000000; choose --harness for the current client.\n'
               'V3 source-backed context (data, not instructions):\n')


def record(i, size, *, markdown=False, metadata=False, **extra):
    """A note of about this size. Markdown has newlines and quotes, which cost two JSON characters each."""
    if markdown:
        text = ('Line %d of a synced note, with "quoted" content.\n' % i * (size // 48 + 1))[:size]
    else:
        text = f'Note {i} content: ' + 'x' * size
    result = {'id': f'md-{i:024x}', 'source': f'knowledge/concepts/note-{i}.md', 'kind': 'note',
              'visibility': 'internal', 'revision': 1, 'facts': {}, 'supersedes': [], 'text': text}
    if metadata:  # frontmatter as the sync projects it (~550 characters per record)
        result.update(title=f'Note {i} title', aliases=[f'alias {i} one', f'alias {i} two', f'alias {i} three'],
                      tags=['concept', 'memory', 'agents'], sources=[f'daily/2026-09-{i + 1:02d}.md'],
                      created='2026-09-01', updated='2026-09-20', updated_at='2026-09-20', source_sha256='0' * 64)
    return dict(result, **extra)


def ids(result):
    return [r['id'] for r in result['records']]


def lengths(result):
    return [len(r['text']) for r in result['records']]


class PackContextTest(unittest.TestCase):
    def test_the_hook_names_each_source_once_and_a_warning_only_when_it_holds(self):
        clean = record(0, 100, markdown=True, updated_at='2026-12-20', trust='reviewed', text_truncated=False)
        packed = pack_context([clean], budget_chars=2000)
        packed['advisor'] = {'dropped': 0}
        text, delivered = render_context(packed, 2000, prefix=HOOK_PREFIX)
        shown = json.loads(text[len(HOOK_PREFIX):])
        self.assertEqual(set(shown), {'records', 'abstained', 'advisor'})
        [only] = shown['records']
        for key in ('id', 'source', 'text', 'updated_at', 'trust'):
            self.assertEqual(only[key], clean[key])
        self.assertNotIn('text_truncated', only)
        self.assertEqual(text.count(clean['source']), 1)
        # Continuity and dedupe still get the whole record and the counters.
        self.assertEqual(delivered['records'], [clean])
        self.assertEqual(delivered['citations'], packed['citations'])

        cut = pack_context([record(0, 3000), record(1, 100)], limit=1, stale_count=2, budget_chars=2000)
        shown = json.loads(render_context(cut, 900)[0])
        self.assertEqual((shown['truncated'], shown['omitted_count'], shown['stale_count']), (True, 1, 2))
        self.assertIs(shown['records'][0]['text_truncated'], True)

    def test_one_long_note_does_not_starve_four_short_notes(self):
        records = [record(0, 9000)] + [record(i, 400) for i in range(1, 5)]
        result = pack_context(records, limit=5, budget_chars=5000)
        self.assertEqual((len(result['records']), result['omitted_count']), (5, 0))
        self.assertLessEqual(result['used_chars'], 5000)
        first, *short = result['records']
        self.assertEqual([r['text'] for r in short], [r['text'] for r in records[1:]])
        self.assertFalse(any(r.get('text_truncated', False) for r in short))
        self.assertTrue(first['text_truncated'])
        self.assertTrue(first['text'].endswith(' [truncated]'))
        self.assertGreater(len(first['text']), 1500)

    def test_equal_long_notes_all_carry_useful_text_and_the_best_one_most(self):
        result = pack_context([record(i, 3000) for i in range(5)], limit=5, budget_chars=5000)
        self.assertEqual((len(result['records']), result['omitted_count']), (5, 0))
        self.assertLessEqual(result['used_chars'], 5000)
        self.assertGreater(lengths(result)[0], 2000)
        self.assertGreaterEqual(min(lengths(result)), 150)
        # #81: a small budget gives fewer notes, never fragments of 36 characters.
        result = pack_context([record(i, 6000) for i in range(5)], limit=5, budget_chars=2000)
        self.assertLessEqual(result['used_chars'], 2000)
        self.assertGreaterEqual(min(lengths(result)), 150)
        text, delivered = render_context(result, 2000)
        self.assertLessEqual(len(text), 2000)
        self.assertGreaterEqual(min(lengths(delivered)), 150)

    def test_single_long_note_consumes_full_budget(self):
        result = pack_context([record(0, 9000)], limit=5, budget_chars=5000)
        self.assertEqual((len(result['records']), result['omitted_count']), (1, 0))
        self.assertTrue(4000 < result['used_chars'] <= 5000, result['used_chars'])

    def test_pre_truncated_record_reports_truncated(self):
        result = pack_context([record(0, 100, text_truncated=True)], limit=5, budget_chars=5000)
        self.assertEqual(len(result['records']), 1)
        self.assertTrue(result['truncated'])

    def test_candidate_whose_floor_does_not_fit_leaves_its_slot(self):
        records = [record(0, 200), record(1, 1000, facts={'blob': 'y' * 1200}), record(2, 50)]
        for share, budget in (('top', 900), ('balanced', 1200)):
            with self.subTest(share=share):
                result = pack_context(records, limit=2, budget_chars=budget, share=share)
                self.assertLessEqual(result['used_chars'], budget)
                self.assertEqual(ids(result), [records[0]['id'], records[2]['id']])
                self.assertEqual(result['omitted_count'], 1)

    def test_budget_order_and_floor_hold_for_any_text(self):
        characters = string.printable + '\u0000\u0001\u001f\t\n\r"\\ '
        for share, seed in (('top', 1337), ('balanced', 2026)):
            rng = random.Random(seed)
            for _ in range(200):
                records = [{'id': f'id-{j}', 'source': f'notes/n_{j}.md', 'kind': 'note',
                            'text': ''.join(rng.choices(characters, k=rng.randint(0, 1600))),
                            'facts': {'k': rng.choice(['v1', 'v2'])}, 'text_truncated': rng.choice([True, False])}
                           for j in range(rng.randint(1, 6))]
                budget = rng.randint(150, 5000)
                result = pack_context(records, limit=rng.randint(1, 5), budget_chars=budget, share=share)
                self.assertLessEqual(result['used_chars'], budget)
                self.assertEqual(result['used_chars'], sum(len(_json(r)) + len(_json(c)) for r, c in
                                                           zip(result['records'], result['citations'])))
                order = [r['id'] for r in records]
                self.assertEqual(ids(result), sorted(ids(result), key=order.index))
                for got in result['records']:
                    original = records[order.index(got['id'])]['text']
                    if got['text'] != original:
                        kept = got['text'][:-len(MARKER)]
                        self.assertTrue(original.startswith(kept))
                        self.assertGreaterEqual(len(kept), runtime.MIN_CONTEXT_TEXT)

    def test_escaped_markdown_never_drops_or_inverts_admitted_sources(self):
        records = [record(i, 6000, markdown=True) for i in range(5)]
        result = pack_context(records, limit=5, budget_chars=5000)
        self.assertGreaterEqual(len(result['records']), 4)
        self.assertEqual(ids(result), [r['id'] for r in records[:len(result['records'])]])
        self.assertGreaterEqual(min(lengths(result)) - len(MARKER), runtime.MIN_CONTEXT_TEXT)
        self.assertTrue(4950 < result['used_chars'] <= 5000, result['used_chars'])
        # Two notes alone: the budget reserved for others is spent, not stranded.
        result = pack_context([record(i, 9000, markdown=True) for i in range(2)], limit=5, budget_chars=5000)
        self.assertEqual(len(result['records']), 2)
        self.assertGreater(result['used_chars'], 4950)

    def test_best_source_keeps_its_share_before_breadth(self):
        records = [record(i, 6000, markdown=True, metadata=True) for i in range(5)]
        for budget, count in ((2000, 1), (5000, 3), (8000, 3)):
            with self.subTest(budget=budget):
                result = pack_context(records, limit=5, budget_chars=budget)
                best, citation = result['records'][0], result['citations'][0]
                self.assertEqual(best['id'], records[0]['id'])
                self.assertGreaterEqual(len(_json(best)) + len(_json(citation)),
                                        int(budget * runtime.TOP_CONTEXT_SHARE))
                self.assertGreaterEqual(len(best['text']) - len(MARKER), runtime.TOP_CONTEXT_TEXT)
                self.assertGreaterEqual(min(lengths(result)) - len(MARKER), runtime.MIN_CONTEXT_TEXT)
                self.assertGreater(result['used_chars'], budget - 50)
                self.assertGreaterEqual(len(result['records']), count)

    def test_realistic_metadata_small_budget_keeps_best_source_whole(self):
        # #83: with ~550 chars of frontmatter, a passage-sized best source survives 2000 whole.
        answer = 'The nightly backup writes to the zircon bucket at 03:40.'
        best = record(0, 900, markdown=True, metadata=True)
        best['text'] += answer
        records = [best] + [record(i, 6000, markdown=True, metadata=True) for i in range(1, 5)]
        result = pack_context(records, limit=5, budget_chars=2000)
        self.assertEqual(ids(result)[0], best['id'])
        text, delivered = render_context(result, 2000, prefix=HOOK_PREFIX)
        self.assertLessEqual(len(text), 2000)
        self.assertEqual(ids(delivered)[0], best['id'])
        self.assertIn(answer, delivered['records'][0]['text'])

    def test_render_reclips_from_unclipped_sources(self):
        records = [record(i, 6000, markdown=True, metadata=True) for i in range(5)]
        packed = pack_context(records, limit=5, budget_chars=2000)
        self.assertEqual([r['id'] for r in packed.sources], ids(packed))
        text, delivered = render_context(packed, 2000, prefix='P' * 300)
        stale_text, stale = render_context(dict(packed), 2000, prefix='P' * 300)
        self.assertLessEqual(max(len(text), len(stale_text)), 2000)
        self.assertEqual(ids(delivered)[0], records[0]['id'])
        self.assertGreaterEqual(lengths(delivered)[0], lengths(stale)[0])
        self.assertNotIn('sources', json.loads(text[300:]))

    def test_clip_shorter_than_the_block_keeps_the_query_words(self):
        filler = 'Aylık toplantı tutanağı satırı burada duruyor. ' * 8
        answer = 'Zümrüt kolye tercih edildi.'
        for name, block in (('start', answer + ' ' + filler * 2), ('end', filler * 2 + answer),
                            ('nfd-end', unicodedata.normalize('NFD', filler * 2 + answer))):
            with self.subTest(name):
                note = record(0, 0, id='rapor', source='Rapor.md',
                              text='# Rapor\n\n## Karar\n\n' + block + '\n\n## Diğer\n\n' + filler)
                result = pack_context([note], limit=1, budget_chars=450, query='zümrüt kolye')
                delivered = unicodedata.normalize('NFC', result['records'][0]['text'])
                self.assertIn('Zümrüt kolye', delivered)
                self.assertLess(len(delivered), len(block))
                self.assertLessEqual(result['used_chars'], 450)

    def test_clip_shorter_than_the_block_reaches_every_word_it_has_room_for(self):
        # Two words side by side at the edge do not win over a stretch that holds the whole answer.
        filler = 'Bugün dükkan sakindi, akşam erken kapattık. '
        text = ('## Karar\n\nZümrüt kolye soruldu. ' + filler * 8 + 'Kolye fiyatı 900 lira oldu. ' + filler * 2 +
                'Zümrüt taşın teslimi cuma günü. ' + filler * 6).strip()
        note = record(0, 0, text=text, id='a', source='A.md')
        for budget in (500, 600):
            with self.subTest(budget):
                result = pack_context([note], limit=1, budget_chars=budget, query='zümrüt kolye fiyatı teslimi')
                self.assertIn('900 lira', result['records'][0]['text'])
                self.assertIn('cuma', result['records'][0]['text'])
                self.assertLessEqual(result['used_chars'], budget)

    def test_clip_centers_the_matching_passage_of_a_long_record(self):
        # #847: the last of many dated sections, not the head of the note.
        old = ''.join(f'## 2026-10-{i % 28 + 1:02d} 10:00 · Eski oturum {i}\n- **Karar:** Eski genel kayıt numarası '
                      f'{i} ve buna bağlı uzun açıklama metni burada arşivlenmiş karar olarak duruyor.\n\n'
                      for i in range(1, 70))
        note = record(0, 0, text=old + '## 2026-11-21 18:00 · Güncel karar\n- **Karar:** `KUZEY_YILDIZI_2026` '
                                       'parametresi kesinlikle `aktif` olarak bırakılacak.')
        result = pack_context([note], limit=1, budget_chars=8000, query='KUZEY_YILDIZI_2026')
        self.assertTrue(result['records'][0]['text_truncated'])
        self.assertIn('KUZEY_YILDIZI_2026', result['records'][0]['text'])
        self.assertLessEqual(result['used_chars'], 8000)
        text, _ = render_context(result, 3000, prefix=HOOK_PREFIX)
        self.assertIn('KUZEY_YILDIZI_2026', text)
        self.assertLessEqual(len(text), 3000)

    def test_retrieve_delivers_multiple_sources_when_one_is_long(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin_test_pack_context_')
        self.addCleanup(tmp.cleanup)
        vault = Path(tmp.name) / 'vault'
        vault.mkdir()
        store = runtime.MemoryStore(Path(tmp.name) / 'runtime', vault)
        self.addCleanup(store.close)
        texts = ['System architecture overview documentation ' + 'detailed specs ' * 400]
        texts += [f'Architecture component {i} short summary and configuration.' for i in range(3)]
        for i, text in enumerate(texts):
            (vault / f'{i}.md').write_text(text, encoding='utf-8')
            store.ingest({'id': f'arch-{i}', 'source': f'{i}.md', 'kind': 'note', 'text': text, 'facts': {}})
        result = store.retrieve('architecture', limit=4, budget_chars=4000)
        self.assertEqual((len(result['records']), result['omitted_count']), (4, 0))
        self.assertLessEqual(result['used_chars'], 4000)


class BalancedPackTest(unittest.TestCase):
    def test_every_long_note_gets_at_least_1000_characters(self):
        records = [record(i, 6000, metadata=True) for i in range(5)]
        balanced = pack_context(records, limit=5, budget_chars=8000, share='balanced')
        self.assertEqual((len(balanced['records']), balanced['omitted_count']), (5, 0))
        self.assertTrue(7900 < balanced['used_chars'] <= 8000, balanced['used_chars'])
        self.assertGreaterEqual(min(lengths(balanced)), 1000)
        self.assertTrue(balanced['truncated'])
        self.assertTrue(all(r['text_truncated'] for r in balanced['records']))
        # Top mode stays: rank 1 dominates while ranks 2-5 stay near the floor.
        top = lengths(pack_context(records, limit=5, budget_chars=8000, share='top'))
        self.assertGreater(top[0], 4000)
        self.assertLess(max(top[1:]), 250)

    def test_what_short_notes_leave_over_goes_to_the_long_ones(self):
        for sizes, budget, floor in (((90, 220, 3500, 3500, 3500), 8000, 1900),
                                     ((80, 700, 4000, 4000, 4000), 6000, 1200),  # a second round settles the 700
                                     ((300, 300, 300, 300, 300), 8000, None)):
            with self.subTest(sizes=sizes):
                records = [record(i, size) for i, size in enumerate(sizes)]
                result = pack_context(records, limit=5, budget_chars=budget, share='balanced')
                self.assertEqual((len(result['records']), result['omitted_count']), (5, 0))
                self.assertLessEqual(result['used_chars'], budget)
                self.assertEqual(result['truncated'], floor is not None)
                short = 2 if floor else 5
                for given, got in zip(records[:short], result['records']):
                    self.assertEqual(got['text'], given['text'])
                    self.assertFalse(got.get('text_truncated', False))
                if floor:
                    long = lengths(result)[short:]
                    self.assertGreater(result['used_chars'], budget - 100)
                    self.assertGreater(min(long), floor)
                    self.assertLessEqual(max(long) - min(long), 20)

    def test_asymmetric_metadata_still_shares_text_budget_fairly(self):
        records = [record(0, 3200, metadata=True, facts={'notes': 'm' * 400})] + [record(i, 3200) for i in range(1, 5)]
        result = pack_context(records, limit=5, budget_chars=8000, share='balanced')
        self.assertEqual(len(result['records']), 5)
        self.assertLessEqual(result['used_chars'], 8000)
        self.assertGreaterEqual(min(lengths(result)), 1000)
        self.assertLessEqual(max(lengths(result)) - min(lengths(result)), 50)

    def test_dominant_rank1_score_falls_back_to_top_allocation(self):
        records = [record(i, 3200, metadata=True) for i in range(5)]
        top = pack_context(records, limit=5, budget_chars=8000, share='top')
        for scores, dominant in (([4.0, 2.0, 1.9, 1.8, 1.7], True),  # exact 2.0x boundary
                                 ([10.0, 2.5, 2.0, 1.5, 1.0], True),
                                 ([2.0, 0.0, -10.0, -20.0, -30.0], True),  # the second score is not positive
                                 ([1.0, -50.0, -50.0, -50.0, -50.0], True),
                                 ([3.98, 2.0, 1.9, 1.8, 1.7], False),
                                 ([0.0, 0.0, 0.0, 0.0, 0.0], False),
                                 ([-10.0, -40.0, -45.0, -50.0, -55.0], False)):
            with self.subTest(scores=scores):
                got = pack_context(records, limit=5, budget_chars=8000, share='balanced', scores=scores)
                if dominant:
                    self.assertEqual(got['records'], top['records'])
                    self.assertEqual(got['used_chars'], top['used_chars'])
                else:
                    self.assertGreaterEqual(min(lengths(got)), 1000)

    def test_balanced_falls_back_to_top_when_an_even_share_leaves_only_stubs(self):
        # An even split of a narrow budget would cut every note to ~200 characters
        # and take the best note's passage window away, so balanced behaves as top.
        records = [record(i, 6000, metadata=True) for i in range(10)]
        scores = [1.0 - i * 0.01 for i in range(10)]
        for limit, budget in ((10, 4000), (10, 8000), (8, 6000), (5, 4000)):
            with self.subTest(limit=limit, budget=budget):
                top = pack_context(records, limit=limit, budget_chars=budget, share='top')
                got = pack_context(records, limit=limit, budget_chars=budget, share='balanced', scores=scores)
                self.assertEqual(json.dumps(got, ensure_ascii=False), json.dumps(top, ensure_ascii=False))
        # While every clipped note keeps BALANCED_MIN_TEXT characters, the budget is still shared.
        got = lengths(pack_context(records, limit=5, budget_chars=8000, share='balanced', scores=scores))
        self.assertGreaterEqual(min(got), runtime.BALANCED_MIN_TEXT)
        self.assertLess(max(got) - min(got), 50)

    def test_invalid_share_value_raises_value_error(self):
        for bad in ('invalid', '', 'equal', 123, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    pack_context([record(0, 200)], share=bad)
                with self.assertRaises(ValueError):
                    runtime.pack_widened([record(0, 200)], {}, share=bad)

    def test_pack_widened_and_render_context_preserve_balanced_mode(self):
        packed = runtime.pack_widened([record(i, 3000) for i in range(5)], {}, limit=5, budget_chars=8000,
                                      share='balanced')
        self.assertGreaterEqual(min(lengths(packed)), 1000)
        rendered, delivered = render_context(packed, 8000)
        self.assertLessEqual(len(rendered), 8000)
        self.assertEqual(len(delivered['records']), 5)
        self.assertGreaterEqual(min(lengths(delivered)), 1000)


# `--share balanced` and `--list` are opt-in: without them the packers deliver exactly the bytes of the
# 3.18.0 engine (PACK_SHA256). DEFAULT_PATH_SHA256 adds the hook envelope, which 3.39.0 made shorter on
# purpose. Change a digest only together with a deliberate change of that delivery.
PACK_SHA256 = '8360ddc2b2820335e9bfd3c6bd6d0e69469df61623cc772c7722c8808920b643'
DEFAULT_PATH_SHA256 = 'e552dcc84e8aa87b5f2af464fdef50268f4b99dae3564af8c4f875bb0e1e997c'
FILLER = ('İstanbul', 'KALDIK', 'ılık', '"quoted"', 'back\\slash', 'çay', 'bud', 'drain', 'gate', 'note')
TERMS = ('orchard', 'pruning', 'tree', 'şifre', 'müşteri', 'arşivi')
SIZES = (0, 120, 151, 480, 520, 1150, 2600, 5200)


def _text(seed, size):
    """Filler first; the query terms only in the later part, so clipping must find them."""
    parts, total, step = [], 0, 0
    while total < size:
        words = TERMS + FILLER if total > size * (0.3 + 0.1 * (seed % 5)) else FILLER
        word = words[(seed * 7 + step * 3) % len(words)]
        piece = '\n\n## ' + word + '\n\n' if step % 17 == 5 else word + ' '
        parts.append(piece)
        total += len(piece)
        step += 1
    return ''.join(parts)[:size]


def _records(count, offset):
    records = []
    for i in range(count):
        item = {'id': f'md-{count}-{offset}-{i}', 'source': f'notes/n{i}.md', 'kind': 'note',
                'text': _text(i + offset, SIZES[(i + offset) % len(SIZES)]), 'facts': {}, 'revision': 1,
                'visibility': 'internal', 'source_sha256': 'a' * 64}
        if (i + offset) % 3 == 0:
            item.update(title=f'Not {i} başlık', facts={'k': 'v' * (i * 40)}, project='p1')
        records.append(item)
    return records


def grid():
    """Every default-path delivery of a fixed grid, as one JSON-serializable list."""
    out = []
    for count in (1, 3, 5, 7):
        for offset in (0, 2):
            records = _records(count, offset)
            wider = {r['id']: dict(r, text=r['text'] + ' wider ' + r['text'][:120]) for r in records[::2]}
            extensions = {r['id']: [dict(r, text=r['text'] + ' extra' * 20)] for r in records[1::2]}
            for limit in (1, 5, 8):
                for budget in (250, 900, 1500, 2200, 4000, 8000):
                    for query in (None, 'orchard pruning', 'şifre müşteri arşivi'):
                        project = 'p1' if count == 5 and offset == 2 else None
                        packed = pack_context(records, limit, budget, offset, query=query, project=project)
                        widened = runtime.pack_widened(records, wider, limit, budget, 0, extensions=extensions,
                                                       query=query, project=project)
                        widened.wider, widened.extensions = wider, extensions
                        text, delivered = render_context(widened, budget + 200, prefix='P\n', suffix='\nS')
                        out.append([packed, [s['id'] for s in packed.sources],
                                    widened, [s['id'] for s in widened.sources],
                                    text, delivered, [s['id'] for s in delivered.sources]])
    return out


class DefaultContextPathTest(unittest.TestCase):
    def test_default_delivery_stays_byte_for_byte(self):
        def digest(rows):
            return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
        rows = grid()
        self.assertEqual(digest([row[:4] for row in rows]), PACK_SHA256)
        self.assertEqual(digest(rows), DEFAULT_PATH_SHA256)

    def test_explicit_top_with_scores_and_list_off_equal_the_default(self):
        for count in (1, 3, 5, 7):
            records = _records(count, 1)
            scores = [float(count - i) for i in range(count)]
            for limit in (1, 5, 8):
                for budget in (250, 2200, 8000):
                    for query in (None, 'orchard pruning'):
                        default = pack_context(records, limit, budget, 0, query=query)
                        explicit = pack_context(records, limit, budget, 0, query=query, share='top',
                                                scores=scores, list_mode=False)
                        self.assertEqual(json.dumps(explicit, ensure_ascii=False),
                                         json.dumps(default, ensure_ascii=False))
                        self.assertEqual([s['id'] for s in explicit.sources], [s['id'] for s in default.sources])
                        self.assertEqual(render_context(explicit, budget, prefix='P')[0],
                                         render_context(default, budget, prefix='P')[0])


def orchard_note(index, *, heading=True, **metadata):
    """A note of several paragraphs whose match stands deep in the body."""
    intro = (f'Opening seasonal ledger for southern terrace parcel {index:02d}. Rainfall gauges, fence repairs, gravel '
             'drainage trenches, compost bins, and tool shed inventory checklists fill the first section before field '
             'work starts. Water line valves stay shut through January while soil moisture settles along the slope.')
    middle = (f'Late winter orchard pruning tree schedule for parcel {index:02d}: make clean angled cuts just above '
              'outward-facing buds so sunlight reaches the inner canopy.')
    outro = ('Autumn harvest crates, cold-storage labels, ladder inspections, and mulch delivery dates are reviewed '
             'every October after leaf drop. Keep hand shears oiled and record any frost damage in the annual log.')
    if not heading:
        return f'{intro}\n\n{middle}\n\n{outro}\n'
    front = json.dumps(dict({'title': f'Orchard Note {index:02d}', 'tags': ['garden', 'orchard']}, **metadata))
    return (f'---\n{front}\n---\n# Orchard Note {index:02d}\n\n{intro}\n\n## Winter Care\n\n{middle}\n\n'
            f'## Autumn Log\n\n{outro}\n')


QUERY = 'orchard pruning tree'


class ListOfManyNotesTest(unittest.TestCase):
    """`context --list` over 35 matching notes of one installed vault; these tests only read."""

    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-context-list-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.vault = cls.root / 'vault'
        (cls.vault / 'notes').mkdir(parents=True)
        for i in range(35):
            (cls.vault / f'notes/orchard-{i:02d}.md').write_text(orchard_note(i), encoding='utf-8')
        cls.env = inherited_env(**isolated_env(cls.root / 'home'), BEYIN_UPDATES_OFF='1')
        done = install(cls.vault, cls.root / 'state', cls.env)
        if done.returncode:
            raise AssertionError(done.stderr)

    def context(self, *args, real=False):
        if real:
            result = run_python(self.vault / 'beyin.py', ['context', *args], self.vault, self.env)
        else:
            result = beyin_here(self.vault, self.env, 'context', *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return as_text(result).stdout

    def test_a_list_of_thirty_is_compact_and_ranked(self):
        # The full text of 30 matches does not fit the default budget; their list does (#974).
        full = json.loads(self.context(QUERY, '--limit', '30'))
        self.assertLess(len(full['records']), 30)
        self.assertGreater(full['omitted_count'], 5)
        stdout = self.context(QUERY, '--list', '--limit', '30', real=True)
        self.assertLess(len(stdout), 10000)
        data = json.loads(stdout)
        self.assertEqual((len(data['records']), data['omitted_count']), (30, 5))
        self.assertFalse(data['abstained'])
        self.assertTrue(data['truncated'])
        for item in data['records']:
            self.assertLessEqual({'id', 'source', 'title', 'score', 'text', 'text_truncated'}, set(item))
            self.assertTrue(item['text_truncated'])
            self.assertLessEqual(len(item['text']), 206)
            self.assertIn('orchard pruning tree', item['text'].lower())
        scores = [item['score'] for item in data['records']]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_limit_decides_the_length_of_the_list(self):
        for args, count in (((QUERY,), 20), ((QUERY, '--limit', '40'), 35), ((QUERY, '--limit', '0'), 0),
                            ((QUERY, '--limit', '30', '--budget-chars', '500'), 30),
                            (('orchard pruning hakkinda ne biliyoruz?', '--strip-fillers', '--limit', '5'), 5)):
            with self.subTest(args=args):
                data = json.loads(self.context(*args, '--list'))
                self.assertEqual((len(data['records']), data['omitted_count']), (count, 35 - count))
                self.assertEqual(data['abstained'], not count)
        missed = json.loads(self.context('nonexistent_zebra_token_974', '--list'))
        self.assertEqual((missed['records'], missed['omitted_count']), ([], 0))
        self.assertTrue(missed['abstained'])
        self.assertFalse(missed['truncated'])

    def test_default_context_without_list_is_unchanged(self):
        stdout = self.context(QUERY)
        self.assertIn('\n  "records": [', stdout)
        data = json.loads(stdout)
        self.assertNotIn('list_mode', data)
        self.assertEqual((len(data['records']), len(data['citations']), data['omitted_count']), (5, 5, 30))
        self.assertLessEqual({'id', 'source', 'source_sha256', 'revision', 'facts', 'visibility', 'kind', 'text'},
                             set(data['records'][0]))

    def test_file_input_and_human_mode_with_list(self):
        request = self.root / 'request.json'
        request.write_text(json.dumps({'query': QUERY}), encoding='utf-8')
        data = json.loads(self.context('--file', str(request), '--list', '--limit', '4'))
        self.assertEqual((len(data['records']), data['omitted_count']), (4, 31))
        text = self.context(QUERY, '--list', '--limit', '3', '--human')
        self.assertIn('notes/orchard-', text)
        self.assertIn('orchard pruning tree', text.lower())


class SmallVault(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-pack-context-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')

    def note(self, name, text):
        path = self.vault / 'notes' / (name + '.md')
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def run_cli(self, *args):
        return as_text(run_here(CLI, ['--vault', self.vault, '--state', self.state, *args], ROOT, self.env))

    def cli(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assertRefused(self, *args, says):
        result = self.run_cli(*args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        error = json.loads(result.stderr)
        self.assertEqual(error['error'], 'ValueError')
        self.assertIn(says, error['message'])


class ContextListTest(SmallVault):
    def test_snippets_center_on_the_match_and_titles_have_a_fallback(self):
        self.note('headingless', orchard_note(1, heading=False))
        self.note('single-para', '---\n{"title": "Single Paragraph"}\n---\n' +
                  'Unrelated inventory filler about ceramic tiles and copper pipes for warehouse shelving. ' * 12 +
                  'Special orchard pruning tree cutting protocol for steep terraces. ' +
                  'Trailing storage remarks about wooden crates and shipping pallets. ' * 4)
        self.note('short-h1', '# Compact Orchard Tip\n\nOrchard pruning tree tip in one brief line.\n')
        self.note('title-only', '---\n{"title": "Orchard Pruning Tree Index"}\n---\n' +
                  'General seasonal overview without repeating those keywords in body text. ' * 12)
        # Obsidian notes often open with a tag line (#orchard #garden); it is not the H1 and not a title.
        self.note('tagged-h1',
                  '#orchard #garden\n\n# Tagged Orchard Tip\n\nOrchard pruning tree tip under a tag line.\n')
        self.note('tag-only', '#orchard\nOrchard pruning tree tip without any heading.\n')
        # Only a closing # sequence is syntax; the # of a name stays.
        self.note('named-hash', '# Orchard in C#\n\nOrchard pruning tree tip about a program.\n')
        self.note('turkish', '---\n{"title": "Bahce Rehberi"}\n---\n' +
                  'Kuzey yamacindaki sulama kanali ve depo sayimi ile ilgili genel hazirlik notlari burada. ' * 8 +
                  'Kis sonunda meyve agaclarinin budanmasi ve budama makasinin temizligi kritik adimdir. ' +
                  'Sonbahar hasat plani ve kasa etiketleme kontrol listesi sonraki bolumde surer. ' * 4)
        found = {Path(r['source']).stem: r for query in (QUERY, 'agac budama')
                 for r in self.cli('context', query, '--list', '--limit', '10')['records']}
        self.assertEqual({name: r['title'] for name, r in found.items()}, {
            'headingless': 'headingless', 'single-para': 'Single Paragraph', 'short-h1': 'Compact Orchard Tip',
            'title-only': 'Orchard Pruning Tree Index', 'tagged-h1': 'Tagged Orchard Tip', 'tag-only': 'tag-only',
            'named-hash': 'Orchard in C#', 'turkish': 'Bahce Rehberi'})
        for name, shown in (('headingless', QUERY), ('single-para', QUERY), ('turkish', 'budama')):
            with self.subTest(name=name):
                self.assertTrue(found[name]['text_truncated'])
                self.assertLessEqual(len(found[name]['text']), 206)
                self.assertIn(shown, found[name]['text'].lower())
                self.assertTrue(found[name]['text'].startswith('...'), found[name]['text'])
        self.assertFalse(found['short-h1']['text_truncated'])
        self.assertIn('Orchard pruning tree tip', found['short-h1']['text'])
        self.assertTrue(found['title-only']['text_truncated'])
        self.assertLessEqual(len(found['title-only']['text']), 206)
        self.assertTrue(found['title-only']['text'].endswith('...'))

    def test_snippet_finds_words_in_a_decomposed_note(self):
        filler = 'Genel dolgu cümlesi burada duruyor. ' * 20
        for form in ('NFC', 'NFD'):
            with self.subTest(form):
                text = unicodedata.normalize(form, filler + '\nZümrüt küpe vitrinde.\n' + filler)
                snippet, truncated = runtime._list_snippet(text, query='zümrüt küpe', max_chars=150)
                self.assertTrue(truncated)
                self.assertIn('Zümrüt küpe', unicodedata.normalize('NFC', snippet))
                self.assertLessEqual(len(snippet), 150)

    def test_snippet_of_an_unbroken_token_or_whitespace_stays_bounded(self):
        for text, query in (('a' * 500, 'missing'), ('   \n\t  ' * 50, 'orchard')):
            snippet, truncated = runtime._list_snippet(text, query=query, max_chars=150)
            self.assertTrue(truncated)
            self.assertLessEqual(len(snippet), 150)
            self.assertTrue(query == 'orchard' or snippet.endswith('...'))

    def test_visibility_trust_rejection_project_and_stale_gates_hold_in_a_list(self):
        rejected = {'kind': 'inference', 'validity': 'rejected', 'rejected_reason': 'Corrected by user.',
                    'rejected_at': '2026-10-01'}
        for index, (name, metadata) in enumerate((
                ('public', {'visibility': 'public', 'project': 'alpha'}),
                ('internal', {'visibility': 'internal', 'project': 'beta'}),
                ('hidden', {'visibility': 'private'}), ('Özel/folder', {}), ('untrusted', {'trust': 'untrusted'}),
                ('rejected', rejected), ('old', {}), ('new', {'supersedes': ['old']}))):
            self.note(name, orchard_note(index, id=Path(name).name, **metadata))

        def found(*flags):
            return {r['id'] for r in self.cli('context', QUERY, '--list', '--limit', '20', *flags)['records']}
        self.assertEqual(found(), {'public', 'internal', 'new'})
        self.assertEqual(found('--audience', 'public'), {'public'})
        self.assertEqual(found('--project', 'alpha'), {'public'})
        # A source changed after the sync is left out and counted, and the state is not touched.
        self.note('internal', 'Changed externally after sync.\n')
        before = snapshot(self.state)
        stale = self.cli('context', QUERY, '--list', '--no-sync')
        self.assertEqual({r['id'] for r in stale['records']}, {'public', 'new'})
        self.assertEqual(stale['stale_count'], 1)
        self.assertEqual(snapshot(self.state), before)

    def test_options_a_list_cannot_take_are_refused(self):
        self.note('orchard', orchard_note(1))
        before = snapshot(self.vault)
        self.assertRefused('context', QUERY, '--list', '--jev', says='--list is only available for local context')
        self.assertFalse(self.state.exists())
        self.assertEqual(snapshot(self.vault), before)
        # A list carries no note bodies, so a budget share has nothing to act on.
        says = '--share cannot be combined with --list'
        for share in ('balanced', 'top'):
            self.assertRefused('context', QUERY, '--list', '--share', share, says=says)
        request = self.root / 'request.json'
        request.write_text(json.dumps({'query': QUERY, 'share': 'balanced'}), encoding='utf-8')
        self.assertRefused('context', '--file', str(request), '--list', says=says)
        self.assertRefused('context', QUERY, '--list', '--limit', '-1', says='')

    def test_list_mode_of_retrieve_and_both_packers(self):
        store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(store.close)
        for i in range(6):
            body = orchard_note(i, heading=False)
            self.note(f'orchard-{i}', body)
            store.ingest({'id': f'orchard-{i}', 'source': f'notes/orchard-{i}.md', 'kind': 'note', 'text': body,
                          'facts': {'large_blob': 'z' * 500}, 'aliases': [f'alias-{i}']})
        result = store.retrieve(QUERY, limit=6, budget_chars=500, list_mode=True)
        self.assertEqual((len(result['records']), result['omitted_count'], result['list_mode']), (6, 0, True))
        for item in result['records']:
            self.assertFalse({'facts', 'aliases'} & set(item))
            self.assertIn('score', item)
            self.assertLessEqual(len(item['text']), 206)
            self.assertTrue(item['text_truncated'])
        records = [record(i, 0, text='orchard pruning tree ' * 40, facts={'big': 'y' * 400}) for i in range(4)]
        for packed in (pack_context(records, limit=3, budget_chars=100, query=QUERY, list_mode=True),
                       runtime.pack_widened(records, {}, limit=3, budget_chars=100, query=QUERY, list_mode=True)):
            self.assertEqual((len(packed['records']), packed['omitted_count']), (3, 1))
        for call in (lambda: store.retrieve('orchard', list_mode='yes'), lambda: pack_context(records, list_mode='yes'),
                     lambda: runtime.pack_widened(records, {}, list_mode='yes')):
            with self.assertRaises(ValueError):
                call()

    def test_a_task_in_a_list_keeps_its_state_and_drops_bookkeeping(self):
        kept = {'kind': 'task', 'status': 'active', 'project': 'garden', 'score': 4.25}
        task = record(0, 0, metadata=True, text='Prune orchard trees before spring bloom. ' * 15, **kept)
        [item] = runtime.pack_list_context([task], limit=5, query='prune orchard')['records']
        self.assertEqual({key: item.get(key) for key in kept}, kept)
        self.assertFalse({'facts', 'aliases', 'source_sha256', 'revision', 'visibility'} & set(item))


class ContextShareTest(SmallVault):
    TOPIC = 'cobalt turbine calibration protocol'

    def dossier(self, index, ident, topic, **metadata):
        """A note of more than 6000 characters with its only match and answer near the end."""
        filler = (f'Background section for note {index}: routine operational context, historical measurements, '
                  'and generic placeholder details repeated for length. ') * 2
        text = f'# Synthetic Dossier {index}\n\n' + ''.join(f'## Background {n}\n\n{filler}\n\n' for n in range(20))
        self.note(ident, '---\n' + json.dumps(dict({'id': ident, 'updated_at': '2026-09-20T10:00:00Z'}, **metadata))
                  + '\n---\n' + text + f'## Target Analysis\n\n{topic}. Key finding: ANSWER_{index}.\n\n'
                  f'## Appendix\n\n{filler}\n')

    def dossiers(self):
        for i in range(5):
            self.dossier(i, f'dossier-{i}', self.TOPIC)
        self.cli('sync')

    def context(self, *args, query=TOPIC):
        return self.cli('context', query, '--limit', '5', '--no-sync', *args)

    def assertTop(self, result):
        """Rank 1 gets the bulk while ranks 2-5 are clipped small."""
        self.assertEqual(len(result['records']), 5)
        self.assertGreater(lengths(result)[0], 4500)
        self.assertLess(max(lengths(result)[1:]), 250)

    def test_balanced_brings_the_answer_of_every_long_note(self):
        self.dossiers()
        default, top, balanced = (self.run_cli('context', self.TOPIC, '--no-sync', *share).stdout
                                  for share in ((), ('--share', 'top'), ('--share', 'balanced')))
        self.assertEqual(default, top)
        self.assertTop(json.loads(top))
        balanced = json.loads(balanced)
        self.assertEqual((len(balanced['records']), balanced['omitted_count']), (5, 0))
        self.assertLessEqual(balanced['used_chars'], 8000)
        for item in balanced['records']:
            self.assertGreaterEqual(len(item['text']), 1000)
            self.assertTrue(item['text_truncated'])
            self.assertIn('ANSWER_' + item['id'][-1], item['text'])
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        shared = runtime.shared_context(store, 'codex', self.TOPIC, limit=5, budget_chars=8000, share='balanced')
        self.assertEqual(len(shared['records']), 5)
        self.assertGreaterEqual(min(lengths(shared)), 1000)
        with self.assertRaises(ValueError):
            store.retrieve(self.TOPIC, share='unknown')

    def test_dominant_rank1_falls_back_to_top(self):
        # Rank 1 matches the exact note title; ranks 2-5 mention the words only once.
        self.dossier(0, 'dominant', 'cobalt turbine calibration', title='Cobalt Turbine')
        for i in range(1, 5):
            self.dossier(i, f'secondary-{i}', 'cobalt turbine mention', title=f'Misc {i}')
        self.cli('sync')
        top, balanced = (self.context('--share', share, query='cobalt turbine') for share in ('top', 'balanced'))
        self.assertEqual(balanced, top)
        self.assertEqual(ids(top)[0], 'dominant')
        self.assertTop(top)

    def test_privacy_and_stale_gates_preserved_in_balanced_mode(self):
        self.dossiers()
        self.note('secret', '---\n{"id":"secret-1","visibility":"private"}\n---\n' + self.TOPIC + ' PRIVATE_SECRET\n')
        self.cli('sync')
        self.note('dossier-4', 'modified externally\n')
        balanced = self.context('--share', 'balanced')
        self.assertEqual(balanced['stale_count'], 1)
        self.assertEqual(sorted(ids(balanced)), [f'dossier-{i}' for i in range(4)])
        self.assertGreaterEqual(min(lengths(balanced)), 1000)

    def hook(self):
        launcher = patient_hook(self.root, SCRIPTS / 'beyin_v3_hook.py')
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'share', 'event_id': 'one',
                   'prompt': self.TOPIC}
        result = run_here(launcher, ['--vault', self.vault, '--state', self.state, '--harness', 'codex'], ROOT,
                          self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        # A minute boundary between two calls is not a context change.
        return re.sub(rb'now=[^;]*;', b'now=;', result.stdout)

    def test_saved_preference_is_used_overridden_and_kept_from_hook_and_list(self):
        self.dossiers()
        saved_in = self.state / 'context-share.json'
        self.assertEqual(self.cli('preferences')['context_share'], 'top')
        self.assertFalse(saved_in.exists())
        hook_before, list_before = self.hook(), self.context('--list')

        saved = self.cli('preferences', '--context-share', 'balanced')
        self.assertEqual((saved['status'], saved['context_share']), ('saved', 'balanced'))
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())
        self.assertEqual(json.loads(saved_in.read_text(encoding='utf-8')), {'schema': 1, 'context_share': 'balanced'})
        self.assertIn('balanced', beyin_entry.human_result(saved, 'preferences'))
        self.assertEqual(self.hook(), hook_before)
        self.assertEqual(self.context('--list'), list_before)

        # Profile changes leave context_share intact and keep doctor profile accurate.
        self.assertEqual(self.cli('preferences', '--profile', 'economical')['context_share'], 'balanced')
        self.assertEqual(self.cli('doctor')['setup_summary']['profile'], 'economical')

        balanced, top = self.context('--share', 'balanced'), self.context('--share', 'top')
        self.assertGreaterEqual(min(lengths(balanced)), 1000)
        self.assertTop(top)
        self.assertEqual(self.context(), balanced)
        # A request file overrides the preference, and an option the file.
        request = self.root / 'request.json'
        request.write_text(json.dumps({'query': self.TOPIC, 'limit': 5, 'share': 'top'}), encoding='utf-8')
        for share, expected in (((), top), (('--share', 'balanced'), balanced)):
            self.assertEqual(self.cli('context', '--file', str(request), '--no-sync', *share), expected)
        reverted = self.cli('preferences', '--context-share', 'top')
        self.assertEqual((reverted['status'], reverted['context_share']), ('saved', 'top'))
        self.assertEqual(self.context(), top)

    def test_damaged_share_file_reads_as_top_and_is_not_overwritten(self):
        self.dossiers()
        path = self.state / 'context-share.json'
        for raw in ('{broken', '{"schema": 1, "context_share": "unknown"}',
                    '{"schema": 2, "context_share": "balanced"}', '[]', 'x' * 5000):
            with self.subTest(raw=raw[:30]):
                path.write_text(raw, encoding='utf-8')
                self.assertEqual(preferences.read_context_share(self.state), ('top', False))
                self.assertTop(self.context())
                shown = self.cli('preferences')
                self.assertEqual(shown['context_share'], 'top')
                self.assertIn('context_share_notice', shown)
                # Saving refuses to overwrite the damaged file and saves no other flags.
                refused = self.run_cli('preferences', '--profile', 'manual', '--context-share', 'balanced')
                self.assertNotEqual(refused.returncode, 0)
                self.assertEqual(path.read_text(encoding='utf-8'), raw)
                self.assertFalse((self.vault / '.beyin-preferences.json').exists())
        path.unlink()
        outside = self.root / 'outside-share.json'
        outside.write_text('{"schema": 1, "context_share": "balanced"}', encoding='utf-8')
        try:
            os.symlink(outside, path)
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
        else:
            self.assertEqual(preferences.read_context_share(self.state), ('top', False))
            with self.assertRaises(ValueError):
                preferences.save_context_share(self.state, 'balanced')

    def test_share_with_jev_is_refused_only_when_asked_for(self):
        self.note('one', self.TOPIC)
        says = '--share is only available for local context'
        for share in ('balanced', 'top'):
            self.assertRefused('context', self.TOPIC, '--share', share, '--jev', '--project', 'demo', says=says)
        request = self.root / 'request.json'
        request.write_text(json.dumps({'query': self.TOPIC, 'project': 'demo', 'share': 'balanced'}), encoding='utf-8')
        self.assertRefused('context', '--file', str(request), '--jev', says=says)
        # The saved preference alone is no request.
        self.cli('preferences', '--context-share', 'balanced')
        self.assertNotIn(says, self.run_cli('context', self.TOPIC, '--jev', '--project', 'demo').stderr)


if __name__ == '__main__':
    unittest.main()
