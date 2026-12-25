#!/usr/bin/env python3
"""Manual `context --jev` sends the query-matching passage, not the note opening (#1205)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3 import MemoryStore
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
from v3_package_helpers import clean_environ


class JevManualPassageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-jev-manual-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.state.mkdir()
        self.store = MemoryStore(self.state, self.vault)
        self.addCleanup(lambda: getattr(self.store, 'close', lambda: None)())
        self.env = clean_environ(TYPESAFE_API_KEY='synthetic-key')
        self.env.start()
        self.addCleanup(self.env.stop)
        client.set_mode(self.state, 'on', enable=['context'])
        self.bodies = []

    def record(self, ident, text, **extra):
        path = self.vault / (ident + '.md')
        path.write_text(text, encoding='utf-8')
        fields = dict(visibility='internal', status='active', project='demo')
        fields.update(extra)
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=path.name, **fields))

    def transport(self, url, body, key, timeout):
        self.bodies.append(body)
        answers = {'topical': {'type': 'noul', 'noul': 0.9}}
        for key_ in body['state']['notes']:
            answers[key_] = {'type': 'noul', 'noul': 0.85}
        return {'answers': answers, 'usage': {'input_tokens': 10}}

    def sent(self):
        # Only the note text delivered to the advisor, not the query echoed in the request.
        return '\n'.join(json.loads(c['statement'])['text'] for b in self.bodies
                         for c in b['state']['candidates'])

    def run_query(self, query='Quartz rollback procedure'):
        return advisor.advise_context(self.store, query, project='demo', transport=self.transport)

    def test_match_late_in_long_note_reaches_jev_within_budget(self):
        filler = 'Unrelated office furniture inventory line.\n' * 60
        self.record('long', '# Log\n\n' + filler + '\n## Rollback\n\nQuartz rollback procedure: revert the commit.\n')
        self.run_query()
        sent = self.sent()
        self.assertIn('Quartz rollback procedure: revert the commit', sent)
        for body in self.bodies:
            for card in body['state']['candidates']:
                self.assertLessEqual(len(json.loads(card['statement'])['text']), advisor.MANUAL_EXCERPT)

    def test_short_note_is_sent_unchanged(self):
        self.record('short', 'Quartz rollback procedure: revert the commit.')
        self.run_query()
        self.assertIn('revert the commit', self.sent())

    def test_excerpt_never_exceeds_manual_limit(self):
        text = '# Log\n\n' + 'Filler sentence. ' * 200 + '\n\nQuartz rollback procedure here.\n'
        out = advisor.card_excerpt(dict(text=text), 'Quartz rollback procedure', 'demo', advisor.MANUAL_EXCERPT)
        self.assertLessEqual(len(out), advisor.MANUAL_EXCERPT)
        self.assertIn('rollback procedure', out)
        self.assertEqual(advisor.card_excerpt(dict(text=text), '', 'demo', advisor.MANUAL_EXCERPT),
                         text[:advisor.MANUAL_EXCERPT])

    def test_excerpt_starts_at_the_matching_section_not_at_the_one_before_it(self):
        answer = 'It is 42.500 TL a month from January, paid to the owner on the fifth.'
        for size in (5, 15, 25):  # moves the matching heading inside the window of the section before it
            with self.subTest(size=size):
                text = ('# Minutes\n\n' + '## Marketing\n\n' + 'The poster is ready. ' * 60 + '\n\n## Garden\n\n' +
                        'The trees were cut. ' * size + '\n\n## Storage rent\n\n' + answer +
                        '\n\n## Other\n\n' + 'Nothing else was said. ' * 60)
                out = advisor.card_excerpt(dict(text=text), 'storage rent', 'demo', advisor.MANUAL_EXCERPT, fill=True)
                self.assertTrue(out.startswith('Minutes > Storage rent\n\n' + answer), out[:80])
                self.assertEqual(len(out), advisor.MANUAL_EXCERPT)

    def test_excerpt_prefers_the_window_that_holds_the_words_of_neighbouring_blocks(self):
        # Each section holds one word of the question; only the last two hold both, side by side.
        text = ('# Minutes\n\n## Printer\n\n' + 'The storage of the printer is full. ' + 'The poster is ready. ' * 60 +
                '\n\n## Depot\n\nThe storage stays with us.\n\n## Money\n\nThe rent is 42.500 TL.\n')
        out = advisor.card_excerpt(dict(text=text), 'storage rent', 'demo', advisor.MANUAL_EXCERPT, fill=True)
        self.assertTrue(out.startswith('Minutes > Depot'), out[:80])
        self.assertIn('The rent is 42.500 TL.', out)

    def test_a_passing_mention_does_not_hide_the_sections_that_answer_together(self):
        # The agenda has two of the three words; "Depo" and "Para" hold all three side by side.
        text = ('# Kurul\n\n## Gündem\n\nDepo kirası toplantının sonunda konuşulacak.\n\n## Bahçe\n\n' +
                'Ağaçlar budandı, çitler boyandı. ' * 30 + '\n\n## Depo\n\nDepo bizde kalıyor.\n\n## Para\n\n'
                'Kirası Ocak ayından itibaren 42.500 TL oldu.\n\n## Diğer\n\n' + 'Yeni sandalyeler geldi. ' * 10)
        self.record('kurul', text)
        result = self.run_query('ocak depo kirası ne kadar')
        self.assertIn('42.500 TL', self.sent())
        self.assertEqual([r['id'] for r in result['records']], ['kurul'])

    def test_a_heading_that_names_the_question_wins_over_an_equal_passing_mention(self):
        text = ('# Kurul\n\n## Gündem\n\nDepo kirası toplantının sonunda konuşulacak.\n\n## Bahçe\n\n' +
                'Ağaçlar budandı, çitler boyandı. ' * 30 + '\n\n## Depo kirası\n\nAylık 42.500 TL ödenecek.\n')
        out = advisor.card_excerpt(dict(text=text), 'depo kirası ne kadar', 'demo', advisor.MANUAL_EXCERPT, fill=True)
        self.assertTrue(out.startswith('Kurul > Depo kirası\n\nAylık 42.500 TL'), out[:80])

    def test_secret_in_matching_window_blocks_remote_send(self):
        secret = 'sk-' + 'A1b2C3d4' * 5
        self.record('leaky', '# Log\n\n' + 'Filler line.\n' * 120 +
                    '\nQuartz rollback procedure token ' + secret + '\n')
        result = self.run_query()
        self.assertNotIn(secret, json.dumps(self.bodies))
        self.assertNotIn(secret, json.dumps(result.get('jev', {})))

    def test_remote_disallowed_note_is_never_sent(self):
        self.record('local', '# Log\n\n' + 'Filler line.\n' * 120 + '\nQuartz rollback procedure private.\n',
                    remote_allowed=False)
        self.run_query()
        self.assertNotIn('private.', self.sent())


if __name__ == '__main__':
    unittest.main()
