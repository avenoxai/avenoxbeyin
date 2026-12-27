"""Automatic context names the prompt words its records do not contain (#909, after #768)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import isolated_env
from v3_hook_test import SCRIPTS, hook_output

sys.path.insert(0, str(SCRIPTS))
import beyin_v3
from beyin_v3_sync import SyncEngine

NOTES = {
    'knowledge/supplier.md': 'Supplier notes: the Anatolia ceramics supplier ships every second Tuesday; '
                             'minimum order is forty boxes.',
    'projects/orbit/decisions.md': 'Orbit API decisions: we chose PostgreSQL over MongoDB; the Orbit rate '
                                   'limit is 120 requests per minute.',
    'knowledge/deploy.md': 'Deploy runbook for the Orbit API: build the image, run the migration job, '
                           'then switch traffic. Rollback uses the previous image tag.',
}
BLOB = '0123456789abcdef' * 563


def envelope(context):
    start = context.find('{"records"')
    if start < 0:
        return None
    return json.JSONDecoder().raw_decode(context[start:])[0]


class TermCoverageTest(unittest.TestCase):
    def test_terms_and_omissions_in_prompt_order(self):
        record = dict(text='İTHAL ürünler.', title='Zircon', facts={'material': 'copper\nnickel'}, aliases=['cobalt'])
        file = dict(source='archivebox/alpha/deploy.md', project='alpha', text='Port 8080 systemd')
        sha = 'f' * 64
        for prompt, note, terms, missing in [
            ('what is the Orbit GraphQL schema', 'Orbit API decisions', 'orbit graphql schema', 'graphql schema'),
            ('how often and how many boxes should we order? melamin hakkında neler biliyoruz, melamin 7 x',
             None, 'boxes order melamin', 'boxes order melamin'),
            ('ithal ÜRÜNLER zircon cobalt nickel şeker', record, 'ithal urunler zircon cobalt nickel seker', 'seker'),
            ('supplier zircon', dict(text='supplier' + beyin_v3.CONTEXT_MARKER, text_truncated=True), 'supplier zircon', 'zircon'),
            ('claude-mem kurulumu', 'claude mem kurulum', 'claude-mem kurulumu', ''),
            ('claude-mem kurulumu', 'Claude kurulum', 'claude-mem kurulumu', 'claude-mem'),
            ('gpt-4o claude-mem claude', None, 'gpt-4o claude-mem', 'gpt-4o claude-mem'),
            ('claude claude-mem', None, 'claude claude-mem', 'claude claude-mem'),
            ('benim boyum kaç cm?', 'Kilo: 75 kg, 180 cm.', 'boyum cm', 'boyum'),
            ('boyum boyun', 'Boy: 180', 'boyum', ''), ('boy boyum', None, 'boy', 'boy'),
            ('durum raporu', 'dur rapor', 'durum raporu', 'durum'),
            ('bunu sunu', 'bun sun', 'bunu sunu', 'bunu sunu'),
            (f'commit {sha} {sha}0', None, f'commit {sha}', f'commit {sha}'),
            ('archivebox md graphql systemd', file, 'archivebox md graphql systemd', 'archivebox md graphql'),
            ('', 'x', '', ''), (None, None, '', ''),
        ]:
            with self.subTest(prompt):
                notes = [] if note is None else [dict(text=note) if isinstance(note, str) else note]
                self.assertEqual(beyin_v3.query_term_coverage(prompt, notes), (terms.split(), missing.split()))


class HookVault(unittest.TestCase):
    notes = NOTES

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.env = isolated_env(root / 'home')
        for relative, text in self.notes.items():
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + '\n', encoding='utf-8', newline='\n')
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        self.turn = 0

    def invoke(self, prompt, threshold=None):
        env = self.env if threshold is None else dict(self.env, BEYIN_V3_ABSTAIN_COVERAGE=threshold)
        self.turn += 1
        payload = dict(hook_event_name='UserPromptSubmit', session_id=f'coverage-{self.turn}',
                       event_id=f'coverage-{self.turn}', cwd=str(self.vault), prompt=prompt)
        output = json.loads(hook_output(self.vault, self.state, env, 'claude', payload))
        return output.get('hookSpecificOutput', {}).get('additionalContext', '')


class HookCoverageTest(HookVault):
    PARTIAL = 'what was the Orbit rate limit in the GraphQL schema version'  # 3 of 6 terms
    COVERED = 'what is the Orbit API rate limit'
    CHATTY = ('Before we continue the parser refactor, the docs cleanup and the release notes '
              'checklist for tomorrow, remind me what the Orbit rate limit is')

    def test_results_and_silence_by_threshold(self):
        for query, threshold, source, missing in [
            (self.PARTIAL, None, 'projects/orbit/decisions.md', ['graphql', 'schema', 'version']),
            (self.PARTIAL, '0.5', 'projects/orbit/decisions.md', ['graphql', 'schema', 'version']),
            (self.PARTIAL, '0.8', None, ['graphql', 'schema', 'version']),
            ('Orbit rate limit tomorrow', '1', None, ['tomorrow']),
            (self.COVERED, '0.75', 'projects/orbit/decisions.md', []),
            (self.CHATTY, '0.75', 'projects/orbit/decisions.md', None),
            ('minimum order for the ceramics supplier', None, 'knowledge/supplier.md', []),
        ]:
            with self.subTest(query=query, threshold=threshold):
                context = self.invoke(query, threshold)
                body = envelope(context)
                self.assertEqual(body['abstained'], not source)
                self.assertEqual('note' in body, not source)
                if missing is not None:
                    self.assertEqual(body.get('unmatched_terms', []), missing)
                if source:
                    self.assertIn(source, [r['source'] for r in body['records']])
                else:
                    self.assertEqual(body['records'], [])
                    self.assertNotIn('Orbit API decisions', context)
        for threshold in (None, '0.6'):
            self.assertEqual(self.invoke('recommend a recipe for lentil soup', threshold), '')

    def test_long_prompt_lists_a_bounded_number_within_the_budget(self):
        words = ' '.join(f'zircon{i:03d}' for i in range(300))
        context = self.invoke('Orbit API rate limit ' + words)
        body = envelope(context)
        self.assertEqual(len(body['unmatched_terms']), 8)
        self.assertEqual(body['unmatched_terms'][0], 'zircon000')
        self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)

    def test_off_and_invalid_values_keep_the_default_output(self):
        for prompt in (self.PARTIAL, self.COVERED, 'recommend a recipe for lentil soup'):
            default = self.invoke(prompt).partition('\n')[2]
            for value in ('', '0', '-1', '1.5', 'nan', 'inf', 'yes'):
                with self.subTest(prompt=prompt, value=value):
                    self.assertEqual(self.invoke(prompt, value).partition('\n')[2], default)


class HookFieldNeverCostsARecordTest(HookVault):
    notes = dict(NOTES, **{
        f'ops/orbit-runbook-{n}.md': f'Orbit deploy runbook {n}. ' + ' '.join(
            ('traffic', 'canary', 'replica', 'gateway', 'quota', 'window', 'shard', 'tenant')[(n * 3 + i * i) % 8]
            for i in range(700)) + '.'
        for n in range(4)}, **{'notes/hiz.md': 'Orbit API hız sınırı dakikada 120 istek; aşılırsa 429 döner.',
                                # Held by its project field and file name only (#930), not by its body.
                                'projects/atlas/failover.md': '---\nproject: atlas\n---\nPromote the standby '
                                                              'replica within five minutes during a drill.'})

    def test_prompt_metadata_never_displaces_a_record(self):
        cases = [
            ('atlas failover drill zircon', 'projects/atlas/failover.md', ['zircon']),
            ('why does this calldata hit the Orbit rate limit? 0x' + BLOB, 'projects/orbit/decisions.md', ['calldata', 'hit']),
            ('Orbit rate limit ' + ' '.join(f'z{i}' + BLOB[:598] for i in range(8)), 'projects/orbit/decisions.md', []),
            ('deploy runbook rollback canary zircon 0x' + BLOB[:4000], None, None),
            ('Orbit API hız sınırı ve GraphQL şeması nedir?', None, None),
        ]
        for budget in (1000, 2000, None):
            if budget:
                (self.vault / '.beyin-preferences.json').write_bytes(json.dumps(dict(context_chars=budget)).encode())
            else:
                (self.vault / '.beyin-preferences.json').unlink()
            for query, source, missing in cases:
                with self.subTest(budget=budget, prompt=query[:30]):
                    context = self.invoke(query)
                    with patch.object(beyin_v3, 'query_term_coverage', return_value=([], [])):
                        baseline = envelope(self.invoke(query))
                    body = envelope(context)
                    self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)
                    if not budget and source:
                        self.assertEqual([r['source'] for r in body['records']], [source])
                        self.assertEqual(body.get('unmatched_terms', []), missing)
                    if body:
                        body.pop('unmatched_terms', None)
                    self.assertEqual(body, baseline)


class HookNamesTest(HookVault):
    notes = {
        'knowledge/media.md': 'Projector maintenance https://www.example.com/watch?v=other',
        'knowledge/mem.md': 'claudemem kurulum adımları: npm ile kur, sonra config dosyasını düzenle.',
        'knowledge/eposta.md': 'eposta ayarları: SMTP sunucusu mail.example.org, port 587.',
        'body/saglik.md': 'Boy: 180 cm. Kilo: 75 kg.',
        'notes/pano.md': 'Pano ölçüsü 120 cm x 80 cm, parçalar 20 cm.',
        'notes/kamera.md': 'Kamera odak mesafesi 30 cm.',
        'projects/alpha/deploy.md': '---\nproject: alpha\nkind: fact\ntitle: Dagitim notu\n---\n'
                                    'Port 8080 uzerinden systemd servisi calisir.',
    }

    def test_turkish_roots_names_and_metadata_survive_abstention(self):
        # #430, #909, #930
        for prompt, source, threshold in [
            ('claude-mem kurulumu nasıl', 'knowledge/mem.md', '0.5'),
            ('e-posta SMTP portu', 'knowledge/eposta.md', '0.5'),
            ('benim boyum kaç cm?', 'body/saglik.md', '0.6'), ('BOYUM KAÇ CM', 'body/saglik.md', '0.6'),
            ('alpha deploy systemd 8080', 'projects/alpha/deploy.md', '0.6'),
            ('https://www.example.com/watch?v=other', 'knowledge/media.md', '0.75'),
        ]:
            for limit in (None, threshold):
                with self.subTest(prompt=prompt, limit=limit):
                    body = envelope(self.invoke(prompt, limit))
                    self.assertEqual([r['source'] for r in body['records']], [source])
                    self.assertFalse(body['abstained'])
                    self.assertNotIn('unmatched_terms', body)
                    self.assertNotIn('note', body)

    def test_different_link_cannot_satisfy_the_opt_in_coverage_threshold(self):
        prompt = 'Projector bulb lifespan replacement https://www.example.com/watch?v=clip'
        context = self.invoke(prompt, '0.75')
        body = envelope(context)
        self.assertTrue(body['abstained'])
        self.assertEqual(body['unmatched_terms'], ['bulb', 'lifespan', 'replacement'])
        self.assertIn('1 of 4 prompt terms', body['note'])
        self.assertNotIn('Projector maintenance', context)


if __name__ == '__main__':
    unittest.main()
