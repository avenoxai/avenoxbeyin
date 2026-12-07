"""Synthetic evidence regressions."""
from v3_evidence_helpers import EvidenceFixture, rt, client, jev, continuity, os, patch


class JevEvidenceTest(EvidenceFixture):
    def test_rescued_long_match_uses_card_sized_window_from_spare_room(self):
        from beyin_v3_evidence import delivered_ranges
        opening = 'Restore mode uses the amber profile.'
        marker = 'Rollback uses the copper switch.'
        tail = 'Background detail. ' * 20 + marker + ' Adjacent explanation. ' * 28
        self.note('guide', opening + '\n\n' + 'Unrelated background. ' * 300
                  + '\n\n## Recovery\n\n' + tail)
        query = 'explain rollback restoration mechanism'
        local = self.local(query)
        self.assertFalse(local['records'])
        result = self.judge(query, local, marker)
        text, delivered = rt.render_context(result, 4500)
        self.assertLessEqual(len(text), 4500)
        self.assertIn(opening, text)
        self.assertIn(marker, text)
        record = delivered['records'][0]
        ranges = delivered_ranges(delivered.evidence[record['id']], record)
        self.assertEqual(len(ranges), 2)
        self.assertEqual(ranges[1][1] - ranges[1][0], 500)

    def test_rescue_reserves_primary_evidence_before_the_opening_fills_the_envelope(self):
        opening = 'Restore mode uses the amber profile.'
        marker = 'Rollback uses the copper switch.'
        condition = 'This is temporary; do not publish.'
        self.note('guide', opening + '\n\n' + 'Unrelated background. ' * 300
                  + '\n\n## Recovery\n\n' + condition + ' ' + marker + ' Adjacent explanation. ' * 30)
        query = 'explain rollback restoration mechanism'
        local = self.local(query)
        self.assertFalse(local['records'])
        result = self.judge(query, local, marker)
        text, delivered = rt.render_context(result, 4100)
        self.assertLessEqual(len(text), 4100)
        self.assertIn(opening, text)
        self.assertIn(marker, text)
        self.assertIn(condition, text)
        from beyin_v3_evidence import delivered_ranges
        ranges = delivered_ranges(delivered.evidence['guide'], delivered['records'][0])
        self.assertEqual(len(ranges), 2)

    def test_rescued_loose_source_keeps_opening_and_matching_tail(self):
        from beyin_v3_evidence import delivered_ranges
        opening = 'Restore mode uses the amber profile.'
        matching = 'Rollback uses the copper switch.'
        source = self.note('guide', opening + '\n\n' + ('Unrelated background. ' * 300)
                           + '\n\n## Recovery\n\n' + matching)
        query = 'explain rollback restoration mechanism'
        local = self.local(query)
        self.assertFalse(local['records'])
        result = self.judge(query, local, matching)
        text, delivered = rt.render_context(result, 5000)
        self.assertIn(opening, text)
        self.assertIn(matching, text)
        record = delivered['records'][0]
        ranges = delivered_ranges(delivered.evidence[record['id']], record)
        self.assertTrue(any(start == 0 for start, end in ranges))
        self.assertTrue(any(matching in source['text'][start:end] for start, end in ranges))
        continuity.remember(self.store, 'claude', 'dual-window', query, delivered, now=100)
        follow, inherited = continuity.resolve(self.store, 'claude', 'dual-window',
                                               'bunu detaylandır', rt.pack_context([]),
                                               budget_chars=5000, now=101)
        self.assertTrue(inherited)
        follow_text, _ = rt.render_context(follow, 5000)
        self.assertIn(opening, follow_text)
        self.assertIn(matching, follow_text)
        # A smaller final envelope must reconsider widening and only keep the
        # opening; the matching tail cannot displace the reserved prefix.
        text, medium = rt.render_context(result, 2400)
        self.assertLessEqual(len(text), 2400)
        self.assertIn(opening, text)
        self.assertNotIn(matching, text)
        self.assertLess(len(medium['records'][0]['text']), len(record['text']))
        # Remember only the opening characters that actually fit after clipping.
        text, delivered = rt.render_context(result, 1400)
        self.assertLessEqual(len(text), 1400)
        self.assertIn(opening, text)
        self.assertNotIn(matching, text)
        record = delivered['records'][0]
        ranges = delivered_ranges(delivered.evidence[record['id']], record)
        self.assertTrue(ranges)
        self.assertFalse(any(matching in source['text'][start:end] for start, end in ranges))
        self.assertTrue(any(start == 0 for start, end in ranges))

    def test_short_matching_sentence_keeps_surrounding_card_context(self):
        from beyin_v3_evidence import card_excerpt
        text = 'Background detail. ' * 40 + 'Quartz rollback switch. ' + 'Adjacent explanation. ' * 30
        excerpt = card_excerpt('quartz rollback switch', dict(text=text), limit=600)
        self.assertIn('Quartz rollback switch.', excerpt)
        self.assertEqual(len(excerpt), 600)
        self.assertIn(excerpt, text)

    def test_loose_tail_is_judged_and_the_same_passage_is_delivered(self):
        marker = 'Rollback uses the amber switch.'
        self.note('guide', '# Overview\n\n' + ('Unrelated background material. ' * 90) + '\n\n## Recovery\n\n' + marker)
        query = 'explain rollback restoration mechanism'
        local = self.local(query)
        self.assertFalse(local['records'])
        result = self.judge(query, local, marker)
        text, _ = rt.render_context(result, 5000)
        self.assertIn(marker, text)
        self.assertIn('Recovery', self.calls[0]['state']['notes']['k0']['excerpt'])

    def test_strict_long_block_card_centres_on_query_evidence(self):
        marker = 'Quartz rollback uses the amber switch.'
        self.note('guide', 'Background context. ' * 36 + marker)
        query = 'explain quartz rollback switch'
        local = self.local(query)
        self.assertTrue(any(marker in r['text'] for r in local['records']))
        result = self.judge(query, local, marker)
        self.assertIn(marker, rt.render_context(result, 5000)[0])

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

    def test_second_strict_passage_is_represented_on_card(self):
        marker = 'Quartz rollback switch is amber.'
        self.note('guide', '# Guide\n\nQuartz rollback instructions.\n\n## Switch\n\n' + marker)
        query = 'quartz rollback instructions switch'
        local = self.local(query)
        self.assertTrue(local.wider)
        result = self.judge(query, local, marker)
        self.assertIn('Quartz rollback instructions.', self.calls[0]['state']['notes']['k0']['excerpt'])
        self.assertIn(marker, rt.render_context(result, 5000)[0])

    def test_card_excerpt_preserves_brackets_and_ellipsis_in_headings(self):
        from beyin_v3_evidence import card_excerpt, reference

        text = (
            'Alpha.\nGap one.\nBeta.\nGap two.\nGamma.\nGap three.\nDelta.\n'
            'Gap four.\nEpsilon.\nGap five.\nZeta.'
        )
        words = ('Alpha.', 'Beta.', 'Gamma.', 'Delta.', 'Epsilon.', 'Zeta.')
        locs = [(text.index(w), text.index(w) + len(w)) for w in words]
        record = {'id': 'synthetic-1', 'source_sha256': '0' * 64, 'revision': 1, 'text': text}

        # Case 1: bracketed headings on both first span and post-gap span.
        ref_brackets = reference(
            record,
            [
                ('[RFC-12] Mimari [Onaylı]', locs[0][0], locs[0][1]),
                ('[Faz 1] Durum [Onaylı]', locs[1][0], locs[1][1]),
            ],
            'strict',
        )
        self.assertEqual(
            card_excerpt('alpha beta', record, ref=ref_brackets, limit=600),
            '[RFC-12] Mimari [Onaylı]\n\nAlpha.\n[…]\n[Faz 1] Durum [Onaylı]\n\nBeta.',
        )

        # Case 2: literal '[…]' heading at span 0 and repeated '[…]' prefix after a gap.
        ref_literal = reference(
            record,
            [
                ('[…]', locs[0][0], locs[0][1]),
                ('[…] Ek Not', locs[1][0], locs[1][1]),
            ],
            'strict',
        )
        self.assertEqual(
            card_excerpt('alpha beta', record, ref=ref_literal, limit=600),
            '[…]\n\nAlpha.\n[…]\n[…] Ek Not\n\nBeta.',
        )

        # Case 3: unclosed/malformed brackets, trailing ellipsis, and empty post-gap heading.
        ref_mixed = reference(
            record,
            [
                ('[taslak', locs[2][0], locs[2][1]),
                ('taslak]', locs[3][0], locs[3][1]),
                ('Özet…', locs[4][0], locs[4][1]),
                ('', locs[5][0], locs[5][1]),
            ],
            'strict',
        )
        self.assertEqual(
            card_excerpt('gamma delta epsilon zeta', record, ref=ref_mixed, limit=600),
            '[taslak\n\nGamma.\n[…]\ntaslak]\n\nDelta.\n[…]\nÖzet…\n\nEpsilon.\n[…]\nZeta.',
        )

    def test_card_excerpt_distinguishes_literal_heading_from_gap_marker(self):
        from beyin_v3_evidence import card_excerpt, reference

        first, second = 'Intake ready.', 'Handoff complete.'
        for skipped, heading, expected_heading in (
            ('', '[…]', '[…]\n\n'),
            ('Skipped paragraph.\n\n', '', ''),
            ('Skipped paragraph.\n\n', '[…]', '[…]\n\n'),
        ):
            with self.subTest(skipped=skipped, heading=heading):
                text = first + '\n\n' + skipped + second
                record = dict(id='intake', source_sha256='0' * 64, revision=1, text=text)
                start = text.index(second)
                ref = reference(record, [('Intake', 0, len(first)),
                                         (heading, start, len(text))], 'strict')
                self.assertEqual(
                    card_excerpt('intake handoff', record, ref=ref),
                    'Intake\n\n' + first + '\n[…]\n' + expected_heading + second,
                )

    def test_card_excerpt_handles_references_without_gap_metadata(self):
        from beyin_v3_evidence import card_excerpt, reference

        text = 'Intake ready.\n\nSkipped paragraph.\n\nHandoff complete.'
        record = dict(id='intake', source_sha256='0' * 64, revision=1, text=text)
        for heading in ('', 'Handoff', '[…]'):
            with self.subTest(heading=heading):
                ref = reference(record, [('Intake', 0, len('Intake ready.')),
                                         (heading, text.index('Handoff'), len(text))], 'strict')
                ref['variants'][0].pop('gap_starts', None)
                expected_heading = heading + '\n\n' if heading else ''
                self.assertEqual(
                    card_excerpt('intake handoff', record, ref=ref),
                    'Intake\n\nIntake ready.\n[…]\n' + expected_heading + 'Handoff complete.',
                )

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
