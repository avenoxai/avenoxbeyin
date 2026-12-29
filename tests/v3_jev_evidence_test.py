"""The passage that an advisor card shows is the passage that is delivered. Synthetic."""
import json
import unittest

from v3_jev_auto_context_test import StoreCase
from v3_evidence_helpers import EvidenceFixture, rt, client, jev, continuity, os, patch
from beyin_v3_evidence import card_excerpt, delivered_ranges, loose_passages, reference

RESTORE = 'explain rollback restoration mechanism'

class RescueTest(EvidenceFixture):
    OPENING = 'Restore mode uses the amber profile.'
    MARKER = 'Rollback uses the copper switch.'

    def rescued(self, query, marker):
        local = self.local(query)
        self.assertFalse(local['records'])
        result = self.judge(query, local, marker)
        self.assertIn(marker, rt.render_context(result, 5000)[0])
        return result

    def guide(self, recovery):
        return self.note('guide', self.OPENING + '\n\n' + 'Unrelated background. ' * 300 +
                         '\n\n## Recovery\n\n' + recovery)

    def shown(self, result, budget, *present):
        text, delivered = rt.render_context(result, budget)
        self.assertLessEqual(len(text), budget)
        for part in present:
            self.assertIn(part, text)
        record = delivered['records'][0]
        return text, delivered, delivered_ranges(delivered.evidence[record['id']], record)

    def test_rescued_long_match_uses_card_sized_window_from_spare_room(self):
        self.guide('Background detail. ' * 20 + self.MARKER + ' Adjacent explanation. ' * 28)
        _, _, ranges = self.shown(self.rescued(RESTORE, self.MARKER), 4500, self.OPENING, self.MARKER)
        self.assertEqual(len(ranges), 2)
        self.assertEqual(ranges[1][1] - ranges[1][0], 500)

    def test_rescue_reserves_primary_evidence_before_the_opening_fills_the_envelope(self):
        condition = 'This is temporary; do not publish.'
        self.guide(condition + ' ' + self.MARKER + ' Adjacent explanation. ' * 30)
        _, _, ranges = self.shown(self.rescued(RESTORE, self.MARKER), 4100, self.OPENING, self.MARKER, condition)
        self.assertEqual(len(ranges), 2)

    def share_the_envelope(self, count, folder, line):
        for n in range(count):
            self.note(f'guide-{n}', f'Restore profile {n}. ' + line * 240 +
                      f'\n\n## Recovery\n\n{self.MARKER} Lever {n}.', source=f'{folder}guide-{n}.md')
        text, delivered = rt.render_context(self.rescued(RESTORE, self.MARKER), 5000)
        self.assertLessEqual(len(text), 5000)
        self.assertGreater(len(text), 4000)  # what the matches leave free still goes to the openings
        self.assertEqual(len(delivered['records']), count)
        for n in range(count):
            self.assertIn(f'Restore profile {n}.', text)
            self.assertIn(f'{self.MARKER} Lever {n}.', text)

    def test_every_rescued_note_keeps_its_match_when_they_share_the_envelope(self):
        self.share_the_envelope(4, '', 'Unrelated background. ')

    def test_long_paths_and_escaped_lines_do_not_push_the_match_out(self):
        self.share_the_envelope(2, 'projects/' + 'long-name/' * 12, '- a "quoted" line\n')

    def test_rescued_notes_share_what_the_strict_ones_leave(self):
        self.note('strict', f'# {RESTORE}\n\n{RESTORE} {self.MARKER}')
        for n in range(2):
            self.note(f'guide-{n}', f'Restore profile {n}. ' + 'Unrelated background. ' * 240 +
                      f'\n\n## Recovery\n\n{self.MARKER} Lever {n}.')
        local = self.local(RESTORE)
        self.assertEqual([r['id'] for r in local['records']], ['strict'])
        text, delivered = rt.render_context(self.judge(RESTORE, local, self.MARKER), 5000)
        self.assertEqual(len(delivered['records']), 3)
        self.assertGreater(len(text), 4000)
        for n in range(2):
            self.assertIn(f'{self.MARKER} Lever {n}.', text)

    def test_a_long_note_beside_short_ones_keeps_its_usual_opening(self):
        self.note('guide-0', 'Restore profile 0. ' + 'Unrelated background. ' * 200 + f'\n\n## Recovery\n\n{self.MARKER}')
        for n in range(1, 4):
            self.note(f'guide-{n}', f'Restore profile {n}. {self.MARKER}')
        text, delivered = rt.render_context(self.rescued(RESTORE, self.MARKER), 5000)
        self.assertEqual(len(delivered['records']), 4)
        long = next(r['text'] for r in delivered['records'] if r['id'] == 'guide-0')
        self.assertIn(self.MARKER, long)
        self.assertGreater(len(long), 2800)

    def test_rescued_loose_source_keeps_opening_and_matching_tail(self):
        source = self.guide(self.MARKER)['text']
        result = self.rescued(RESTORE, self.MARKER)
        _, delivered, ranges = self.shown(result, 5000, self.OPENING, self.MARKER)
        self.assertTrue(any(start == 0 for start, end in ranges))
        self.assertTrue(any(self.MARKER in source[start:end] for start, end in ranges))
        continuity.remember(self.store, 'claude', 'dual-window', RESTORE, delivered, now=100)
        follow, inherited = continuity.resolve(self.store, 'claude', 'dual-window', 'bunu detaylandır',
                                               rt.pack_context([]), budget_chars=5000, now=101)
        self.assertTrue(inherited)
        self.shown(follow, 5000, self.OPENING, self.MARKER)
        text, medium, _ = self.shown(result, 2400, self.OPENING)
        self.assertNotIn(self.MARKER, text)
        self.assertLess(len(medium['records'][0]['text']), len(delivered['records'][0]['text']))
        # Only the opening characters that fit after clipping are remembered.
        text, _, ranges = self.shown(result, 1400, self.OPENING)
        self.assertNotIn(self.MARKER, text)
        self.assertTrue(any(start == 0 for start, end in ranges))
        self.assertFalse(any(self.MARKER in source[start:end] for start, end in ranges))

    def test_loose_section_is_judged_and_delivered(self):
        # #507: skip the opening inventory, retain the section heading.
        marker = 'Undo a release, then deploy again.'
        self.note('guide', '# Ofis\n\n' + 'Ofis masasi ve sandalye.\n' * 80 + '\n## Geri Alma\n\n' + marker)
        self.rescued('Quartz deploy steps and pricing', marker)
        excerpt = self.calls[0]['state']['notes']['k0']['excerpt']
        self.assertIn('Geri Alma', excerpt)
        self.assertNotIn('Ofis masasi', excerpt)

    def test_late_match_in_one_long_paragraph(self):
        self.note('guide', '# General\n\n' + 'Ordinary unrelated filler. ' * 29 + 'Rollback deploy again.')
        self.rescued('Quartz deploy steps and pricing', 'deploy again')

    def test_long_matching_heading_keeps_the_body(self):
        # #534
        marker = 'Restore the previous release.'
        self.note('guide', '# ' + 'General background ' * 40 + '\n\nUnrelated furniture.\n\n## Rollback deploy\n\n' + marker)
        self.rescued('Quartz deploy steps and pricing', marker)
        self.assertIn('deploy', self.calls[0]['state']['notes']['k0']['excerpt'])

    def test_short_root_card_and_rescue_keep_same_hash_bound_body(self):
        marker = 'Boy: 180 cm.'
        self.note('guide', '# General\n\n' + 'Unrelated furniture. ' * 60 + '\n\n## Details\n\n' + marker)
        self.assertTrue(self.rescued('quartz boyum pricing', marker).evidence['guide']['variants'])

    def test_newly_selected_sensitive_tail_is_still_rejected_before_transport(self):
        secret = 'sk-' + 'x' * 40
        self.note('guide', 'Background. ' * 100 + '\n\nRollback access token: ' + secret)
        query = 'explain rollback restoration mechanism'
        local = self.local(query)
        client.set_mode(self.store.state_dir, 'on', enable=['auto_context'])
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic'}, clear=True), \
                patch.object(client, '_transport', side_effect=AssertionError('sensitive input left the machine')) as transport:
            result = jev.auto_context(self.store, 'claude', query, local, budget_chars=5000)
        transport.assert_not_called()
        self.assertIs(result, local)

class StrictMatchTest(EvidenceFixture):
    def test_strict_long_block_card_centres_on_query_evidence(self):
        marker = 'Quartz rollback uses the amber switch.'
        self.note('guide', 'Background context. ' * 36 + marker)
        query = 'explain quartz rollback switch'
        local = self.local(query)
        self.assertTrue(any(marker in r['text'] for r in local['records']))
        result = self.judge(query, local, marker)
        self.assertIn(marker, rt.render_context(result, 5000)[0])

    def test_jev_card_preserves_bracketed_headings_end_to_end(self):
        marker = 'Quartz rollback switch is amber.'
        filler = 'Unrelated filler context. ' * 20
        self.note('guide', '# [RFC-12] Plan [Onay]\n\nQuartz rollback instructions.\n\n' + filler +
                  '\n\n## [Faz 1] Switch [Onay]\n\n' + marker)
        query = 'quartz rollback instructions switch'
        local = self.local(query)
        self.assertTrue(local.wider)
        result = self.judge(query, local, marker)
        excerpt = self.calls[0]['state']['notes']['k0']['excerpt']
        self.assertIn('[RFC-12] Plan [Onay]\n\nQuartz rollback instructions.', excerpt)
        self.assertIn('[RFC-12] Plan [Onay] > [Faz 1] Switch [Onay]\n\n' + marker, excerpt)
        self.assertIn(marker, rt.render_context(result, 5000)[0])

class CardExcerptTest(EvidenceFixture):
    def test_short_matching_sentence_keeps_surrounding_card_context(self):
        text = 'Background detail. ' * 40 + 'Quartz rollback switch. ' + 'Adjacent explanation. ' * 30
        excerpt = card_excerpt('quartz rollback switch', dict(text=text), limit=600)
        self.assertIn('Quartz rollback switch.', excerpt)
        self.assertEqual(len(excerpt), 600)
        self.assertIn(excerpt, text)

    def test_a_gap_is_marked_and_a_literal_ellipsis_heading_is_not_taken_for_one(self):
        first, second = 'Intake ready.', 'Handoff complete.'
        # The last three: references written before gaps were recorded.
        for skipped, heading, recorded in (('', '[…]', True), ('Skipped paragraph.\n\n', '', True),
                                           ('Skipped paragraph.\n\n', '[taslak', True),
                                           ('Skipped paragraph.\n\n', 'Özet…', True),
                                           ('Skipped paragraph.\n\n', '[…]', True),
                                           ('Skipped paragraph.\n\n', '', False),
                                           ('Skipped paragraph.\n\n', 'Handoff', False),
                                           ('Skipped paragraph.\n\n', '[…]', False)):
            with self.subTest(skipped=skipped, heading=heading, recorded=recorded):
                text = first + '\n\n' + skipped + second
                record = dict(id='intake', source_sha256='0' * 64, revision=1, text=text)
                ref = reference(record, [('Intake', 0, len(first)), (heading, text.index(second), len(text))], 'strict')
                if not recorded:
                    ref['variants'][0].pop('gap_starts', None)
                self.assertEqual(card_excerpt('intake handoff', record, ref=ref),
                                 'Intake\n\n' + first + '\n[…]\n' + (heading + '\n\n' if heading else '') + second)

    def test_heading_match_cannot_replace_the_answer(self):
        # #534: one or two body matches with a competing heading.
        for word, text in [
            ('deploy', '# Quartz\n\nQuartz metadata.\n\n## Recovery\n\nQuartz deploy overview.\n\n{}'),
            ('rollback', '# Manual\n\n' + 'Background detail. ' * 12 + '{}\n\n## Quartz rollback\n\n' + 'Furniture. ' * 80),
        ]:
            with self.subTest(word=word):
                marker = f'Quartz {word} uses the copper switch.'
                record = self.note(word, text.format(marker))
                query = f'quartz {word} pricing'
                narrow, broad, ref = loose_passages(record, query)
                self.assertIn(marker, card_excerpt(query, narrow, broad, ref))

    def test_upstream_due_priority_survives_evidence_extensions(self):
        marker = 'Database migration rollback uses the amber switch.'
        for ident, due, updated in [('due', '2020-01-01', '2026-01-01'),
                                     ('future', '2099-01-01', '2026-10-01')]:
            self.note(ident, '# Guide\n\n' + marker, kind='task', due_at=due,
                      updated_at=updated, status='active')
        context = self.store.context_for('claude', 'database migration rollback', strict=True, limit=1)
        self.assertEqual([r['id'] for r in context['records']], ['due'])
        self.assertIn('due', context.evidence)

    def test_spare_room_delivers_source_condition_beyond_the_selected_passages(self):
        self.note('guide', '# Quartz Sapphire\n\n## Update\n\nTiny.\n\n'
                  '## Conditions\n\nThe prototype remains private until review.\n')
        context = self.local('quartz sapphire')
        self.assertEqual(len(context['records']), 1)
        text, _ = rt.render_context(context, 5000)
        self.assertIn('The prototype remains private until review.', text)

class ManualPassageTest(StoreCase):
    """`context --jev` sends the passage that matches the question, not the note opening (#1205)."""

    def setUp(self):
        super().setUp()
        client.set_mode(self.state, 'on', enable=['context'])

    def sent(self):
        return [json.loads(card['statement'])['text'] for body, _timeout in self.calls
                for card in body['state']['candidates']]

    def ask(self, text, query='Quartz rollback procedure', **extra):
        self.record('note', text, project='demo', **extra)
        return jev.advise_context(self.store, query, project='demo', transport=self.accept)

    def manual(self, text, query, **kw):
        out = jev.card_excerpt(dict(text=text), query, 'demo', jev.MANUAL_EXCERPT, **kw)
        self.assertLessEqual(len(out), jev.MANUAL_EXCERPT)
        return out

    def test_a_short_note_is_sent_unchanged(self):
        self.ask('Quartz rollback procedure: revert the commit.')
        self.assertEqual(self.sent(), ['Quartz rollback procedure: revert the commit.'])
        passage = '## Hedef Bolum\n\nPasaj metni.'
        self.assertEqual(jev.card_excerpt(dict(id='x', text=passage, text_truncated=True), 'farkli sorgu'), passage)

    def test_excerpt_never_exceeds_manual_limit(self):
        text = '# Log\n\n' + 'Filler sentence. ' * 200 + '\n\nQuartz rollback procedure here.\n'
        self.assertIn('rollback procedure', self.manual(text, 'Quartz rollback procedure'))
        self.assertEqual(self.manual(text, ''), text[:jev.MANUAL_EXCERPT])

    def test_excerpt_starts_at_the_matching_section_not_at_the_one_before_it(self):
        answer = 'It is 42.500 TL a month from January, paid to the owner on the fifth.'
        for size in (5, 15, 25):  # moves the matching heading inside the window of the section before it
            with self.subTest(size=size):
                text = ('# Minutes\n\n' + '## Marketing\n\n' + 'The poster is ready. ' * 60 + '\n\n## Garden\n\n' +
                        'The trees were cut. ' * size + '\n\n## Storage rent\n\n' + answer +
                        '\n\n## Other\n\n' + 'Nothing else was said. ' * 60)
                out = self.manual(text, 'storage rent', fill=True)
                self.assertTrue(out.startswith('Minutes > Storage rent\n\n' + answer), out[:80])
                self.assertEqual(len(out), jev.MANUAL_EXCERPT)

    AGENDA = ('# Kurul\n\n## Gündem\n\nDepo kirası toplantının sonunda konuşulacak.\n\n## Bahçe\n\n' +
              'Ağaçlar budandı, çitler boyandı. ' * 30)

    def test_a_passing_mention_does_not_hide_the_sections_that_answer_together(self):
        result = self.ask(self.AGENDA + '\n\n## Depo\n\nDepo bizde kalıyor.\n\n## Para\n\n'
                          'Kirası Ocak ayından itibaren 42.500 TL oldu.\n\n## Diğer\n\n' +
                          'Yeni sandalyeler geldi. ' * 10,
                          'ocak depo kirası ne kadar')
        self.assertIn('42.500 TL', '\n'.join(self.sent()))
        self.assertLessEqual(max(map(len, self.sent())), jev.MANUAL_EXCERPT)
        self.assertEqual(self.ids(result), ['note'])

    def test_a_heading_that_names_the_question_wins_over_an_equal_passing_mention(self):
        out = self.manual(self.AGENDA + '\n\n## Depo kirası\n\nAylık 42.500 TL ödenecek.\n',
                          'depo kirası ne kadar', fill=True)
        self.assertTrue(out.startswith('Kurul > Depo kirası\n\nAylık 42.500 TL'), out[:80])

    def test_a_secret_in_the_matching_window_blocks_remote_send(self):
        secret = 'sk-' + 'A1b2C3d4' * 5
        result = self.ask('# Log\n\n' + 'Filler line.\n' * 120 + '\nQuartz rollback procedure token ' + secret + '\n')
        self.assertNotIn(secret, json.dumps(self.calls))
        self.assertNotIn(secret, json.dumps(result.get('jev', {})))

    def test_remote_disallowed_note_is_never_sent(self):
        self.ask('# Log\n\n' + 'Filler line.\n' * 120 + '\nQuartz rollback procedure private.\n', remote_allowed=False)
        self.assertNotIn('procedure private.', json.dumps(self.calls))

    def test_excerpt_short_roots_keep_whole_words_and_project_exclusions(self):
        for query, project, tail in [('durum', None, 'Dur: red traffic light.'),
                                     ('boyum', 'boy', 'Boy: 180 cm.')]:
            with self.subTest(query=query, project=project):
                text = '# General\n\n' + ('Unrelated furniture records. ' * 45)
                text += '\n\n## Detail\n\n' + tail
                self.assertEqual(jev.card_excerpt({'text': text}, query, project),
                                 text[:jev.AUTO_EXCERPT])

if __name__ == '__main__':
    unittest.main()
