"""The identity that opens keeps a protected share of the opening (#1239, #1288, #1318).

A fixed 80-character identity head left the rest of Core.md to optional extras: the knowledge
map and the latest receipt took the room first, so a short identity file opened as one line
while the rules, the handoff and the topics opened whole. Synthetic data only.
"""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402

DIRECTORY = 'Companion'
BUDGET = 9500
STAMP = '2026-10-01T00:00:00Z'


def identity_body(chars):
    lines = ''.join(f'- ilke {i}: düşünme ortağının sentetik çalışma ilkesi.\n' for i in range(chars // 52))
    return '# Kimlik\n' + lines + 'IDENTITY_END_CANARY\n'


def bodies(identity_chars, rules):
    return {
        'Core.md': identity_body(identity_chars),
        'Kurallar.md': '# Kurallar\n' + ''.join(f'- kural {i}: kritik çalışma kuralı metni.\n' for i in range(rules)),
        'Last-Session.md': ('# Son oturum\n\n## 2026-10-01 10:00 · deneme · abcdef12\nHANDOFF_CANARY '
                            + 'Yapılan iş ayrıntısı. ' * 60 + '\n\n## 2026-09-30 09:00 · eski · 12345678\n'
                            + 'Eski kart. ' * 80 + '\n'),
        'Threads.md': '# Threads\n\n## Active Threads\n' + ''.join(
            f'### Konu {i}\n**Durum:** sürüyor.\nAyrıntı metni ' + 'x' * 250 + '\n\n' for i in range(10))
            + '## Closed Threads\n',
        'Journal.md': '# Journal\n## 2026-09-01\nGözlem.\n',
    }


RECEIPT = 'Latest receipt (historical claim, receipts/x.md):\n' + 'Sentetik receipt gövdesi. ' * 30
INDEX = '# Index\n' + ''.join(f'- [[kavram-{i}]] sentetik kavram özeti satırı.\n' for i in range(30))


class IdentityShareTest(unittest.TestCase):
    def store(self, identity_chars=2000, rules=100, identity_name='Core.md'):
        tmp = tempfile.TemporaryDirectory(prefix='identity-share-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault = root / 'vault'
        (vault / DIRECTORY).mkdir(parents=True)
        (vault / 'knowledge').mkdir()
        store = runtime.MemoryStore(root / 'state', vault)
        files = bodies(identity_chars, rules)
        files[identity_name] = files.pop('Core.md')
        files = {f'{DIRECTORY}/{name}': body for name, body in files.items()}
        files['knowledge/index.md'] = INDEX
        for source, body in files.items():
            (vault / source).write_text(body, encoding='utf-8')
            store.ingest(dict(id=source, source=source, text=body, kind='note', status='active', updated_at=STAMP))
        return store

    def opening(self, store, harness='claude'):
        report = {}
        text = companion.context(store, BUDGET, '0' * 24, harness, receipt=RECEIPT, report=report)
        self.assertLessEqual(len(text), BUDGET)
        return text, report['files']

    def test_identity_that_fits_beside_the_core_opens_whole_before_map_and_receipt(self):
        store = self.store()
        for harness in ('claude', 'codex'):
            with self.subTest(harness=harness):
                text, files = self.opening(store, harness)
                self.assertTrue('IDENTITY_END_CANARY' in text, 'the whole identity opens')
                self.assertFalse(files['Core.md']['clipped'])
                # The rest of the protected core is untouched.
                self.assertFalse(files['Kurallar.md']['clipped'])
                self.assertIn('HANDOFF_CANARY', text)
                # Optional extras still use what is left.
                self.assertIn('[Knowledge map: knowledge/index.md]', text)

    def test_soul_alone_gets_the_same_protected_share(self):
        text, files = self.opening(self.store(identity_name='Soul.md'))
        self.assertTrue('IDENTITY_END_CANARY' in text, 'the whole identity opens')
        self.assertFalse(files['Soul.md']['clipped'])

    def test_identity_takes_what_the_core_leaves_before_optional_extras(self):
        # Long rules: the whole identity does not fit beside them, the handoff card and the
        # topic overview. Those stay whole; the identity gets the room they leave instead of
        # an 80-character head next to a knowledge map and a receipt.
        text, files = self.opening(self.store(rules=160))
        self.assertFalse(files['Kurallar.md']['clipped'], 'rules keep priority over the identity')
        self.assertIn('HANDOFF_CANARY', text)
        self.assertGreater(files['Core.md']['share'], companion.IDENTITY_WARN_SHARE)

    def test_a_long_identity_is_capped_and_leaves_the_rules_and_handoff_whole(self):
        text, files = self.opening(self.store(identity_chars=6000))
        self.assertTrue(files['Core.md']['clipped'])
        self.assertLessEqual(files['Core.md']['share'], int(BUDGET * companion.IDENTITY_SHARE))
        self.assertGreater(files['Core.md']['share'], companion.IDENTITY_WARN_SHARE)
        self.assertFalse(files['Kurallar.md']['clipped'])
        self.assertIn('HANDOFF_CANARY', text)


if __name__ == '__main__':
    unittest.main()
