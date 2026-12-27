"""The passage that an advisor card shows is the passage that is delivered. Synthetic."""
from v3_evidence_helpers import EvidenceFixture, rt, client, jev, continuity, os, patch
from beyin_v3_evidence import card_excerpt, delivered_ranges, loose_passages, reference

RESTORE = 'explain rollback restoration mechanism'


class RescueTest(EvidenceFixture):
    OPENING = 'Restore mode uses the amber profile.'
    MARKER = 'Rollback uses the copper switch.'

    def rescued(self, query, marker):
        """What the advisor adds for a query without a strict local match."""
        local = self.local(query)
        self.assertFalse(local['records'])
        return self.judge(query, local, marker)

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
        # A smaller envelope keeps the opening only: the matching tail cannot displace the reserved prefix.
        text, medium, _ = self.shown(result, 2400, self.OPENING)
        self.assertNotIn(self.MARKER, text)
        self.assertLess(len(medium['records'][0]['text']), len(delivered['records'][0]['text']))
        # Only the opening characters that fit after clipping are remembered.
        text, _, ranges = self.shown(result, 1400, self.OPENING)
        self.assertNotIn(self.MARKER, text)
        self.assertTrue(any(start == 0 for start, end in ranges))
        self.assertFalse(any(self.MARKER in source[start:end] for start, end in ranges))

    def test_loose_tail_is_judged_and_the_same_passage_is_delivered(self):
        marker = 'Rollback uses the amber switch.'
        self.note('guide', '# Overview\n\n' + ('Unrelated background material. ' * 90) + '\n\n## Recovery\n\n' + marker)
        self.shown(self.rescued(RESTORE, marker), 5000, marker)
        self.assertIn('Recovery', self.calls[0]['state']['notes']['k0']['excerpt'])

    def test_long_matching_heading_keeps_body_and_other_selected_passage(self):
        marker = 'Restore the previous release.'
        text = '# ' + 'General background ' * 40 + '\n\nUnrelated furniture.\n\n'
        self.note('guide', text + '## Rollback deploy\n\n' + marker)
        self.shown(self.rescued('Quartz deploy steps and pricing', marker), 5000, marker)
        card = self.calls[0]['state']['notes']['k0']['excerpt']
        self.assertIn('deploy', card)
        self.assertIn(marker, card)

    def test_short_root_card_and_rescue_keep_same_hash_bound_body(self):
        marker = 'Boy: 180 cm.'
        self.note('guide', '# General\n\n' + 'Unrelated furniture. ' * 60 + '\n\n## Details\n\n' + marker)
        result = self.rescued('quartz boyum pricing', marker)
        self.shown(result, 5000, marker)
        self.assertTrue(result.evidence['guide']['variants'])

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

    def test_second_strict_passage_is_represented_on_card(self):
        marker = 'Quartz rollback switch is amber.'
        self.note('guide', '# Guide\n\nQuartz rollback instructions.\n\n## Switch\n\n' + marker)
        query = 'quartz rollback instructions switch'
        local = self.local(query)
        self.assertTrue(local.wider)
        result = self.judge(query, local, marker)
        self.assertIn('Quartz rollback instructions.', self.calls[0]['state']['notes']['k0']['excerpt'])
        self.assertIn(marker, rt.render_context(result, 5000)[0])

    def test_jev_card_preserves_bracketed_headings_end_to_end(self):
        marker = 'Quartz rollback switch is amber.'
        filler = 'Unrelated filler context. ' * 20
        self.note(
            'guide',
            '# [RFC-12] Plan [Onay]\n\nQuartz rollback instructions.\n\n'
            + filler
            + '\n\n## [Faz 1] Switch [Onay]\n\n'
            + marker,
        )
        query = 'quartz rollback instructions switch'
        local = self.local(query)
        self.assertTrue(local.wider)
        result = self.judge(query, local, marker)
        excerpt = self.calls[0]['state']['notes']['k0']['excerpt']
        self.assertIn('[RFC-12] Plan [Onay]\n\nQuartz rollback instructions.', excerpt)
        self.assertIn('[RFC-12] Plan [Onay] > [Faz 1] Switch [Onay]\n\n' + marker, excerpt)
        self.assertIn(marker, rt.render_context(result, 5000)[0])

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


class CardExcerptTest(EvidenceFixture):
    def test_short_matching_sentence_keeps_surrounding_card_context(self):
        text = 'Background detail. ' * 40 + 'Quartz rollback switch. ' + 'Adjacent explanation. ' * 30
        excerpt = card_excerpt('quartz rollback switch', dict(text=text), limit=600)
        self.assertIn('Quartz rollback switch.', excerpt)
        self.assertEqual(len(excerpt), 600)
        self.assertIn(excerpt, text)

    def test_card_scoring_preserves_project_root_exclusion(self):
        text = 'Ordinary furniture records. ' * 30 + 'Boy: 180 cm.'
        self.assertNotIn('180 cm', card_excerpt('boyum', dict(text=text), project='boy'))

    def test_a_matching_heading_does_not_displace_the_matching_body(self):
        overlap = 'Quartz deploy uses the copper switch.'
        sibling = 'Quartz rollback uses the copper switch.'
        for ident, query, marker, text in (
                ('overlap', 'quartz deploy pricing', overlap,
                 '# Quartz\n\nQuartz metadata.\n\n## Recovery\n\nQuartz deploy overview.\n\n' + overlap),
                ('sibling', 'quartz rollback pricing', sibling,
                 '# Manual\n\n' + 'Background detail. ' * 12 + sibling +
                 '\n\n## Quartz rollback\n\n' + 'Unrelated furniture. ' * 50)):
            with self.subTest(ident=ident):
                self.note(ident, text)
                record = next(r for r in self.store._records() if r['id'] == ident)
                narrow, broad, ref = loose_passages(record, query)
                self.assertIn(marker, card_excerpt(query, narrow, broad, ref))
        self.assertIsNone(broad)  # the last sibling that matches by its heading only

    def test_headings_with_brackets_and_ellipsis_are_kept(self):
        names = ('Alpha', 'Beta', 'Gamma', 'Delta', 'Epsilon', 'Zeta')
        text = '\nGap.\n'.join(name + '.' for name in names)
        record = {'id': 'synthetic-1', 'source_sha256': '0' * 64, 'revision': 1, 'text': text}
        for headings, expected in (
                ({'Alpha': '[RFC-12] Mimari [Onaylı]', 'Beta': '[Faz 1] Durum [Onaylı]'},
                 '[RFC-12] Mimari [Onaylı]\n\nAlpha.\n[…]\n[Faz 1] Durum [Onaylı]\n\nBeta.'),
                ({'Alpha': '[…]', 'Beta': '[…] Ek Not'}, '[…]\n\nAlpha.\n[…]\n[…] Ek Not\n\nBeta.'),
                ({'Gamma': '[taslak', 'Delta': 'taslak]', 'Epsilon': 'Özet…', 'Zeta': ''},
                 '[taslak\n\nGamma.\n[…]\ntaslak]\n\nDelta.\n[…]\nÖzet…\n\nEpsilon.\n[…]\nZeta.')):
            with self.subTest(headings=headings):
                spans = [(heading, text.index(name), text.index(name) + len(name) + 1)
                         for name, heading in headings.items()]
                ref = reference(record, spans, 'strict')
                self.assertEqual(card_excerpt(' '.join(headings).lower(), record, ref=ref, limit=600), expected)

    def test_a_gap_is_marked_and_a_literal_ellipsis_heading_is_not_taken_for_one(self):
        first, second = 'Intake ready.', 'Handoff complete.'
        # The last three: references written before gaps were recorded.
        for skipped, heading, recorded in (('', '[…]', True), ('Skipped paragraph.\n\n', '', True),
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
