"""Pinned identity items reach a crowded opening (#1239).

A vault with many rules and open topics fills the protected core, so Core.md opens as a
short head or only as a read marker. Items marked <!-- beyin:pin --> in the identity that
opens join the protected core right after the rules, within IDENTITY_PIN_SHARE of the budget.
"""
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_companion as companion

DIRECTORY = 'Companion'
PIN = ' <!-- beyin:pin -->'
FILLER = ''.join(f'- Kimlik ayrıntısı {i}: uzun bir çalışma biçimi açıklaması burada duruyor.\n'
                 for i in range(80))


def identity(pinned=True, extra=''):
    pin = PIN if pinned else ''
    return ('# Düşünme ortağı\n\n## Ayrıntılar\n' + FILLER +
            '\n## Temel\n'
            f'- PIN_NAME: Kullanıcının adı Umut, "sen" diye konuş.{pin}\n'
            f'- PIN_TONE: Sıcak, doğrudan, kendi görüşünü söyle.{pin}\n'
            '  Devam satırı: yalnız onaylama.\n'
            f'- PIN_LANG: Her zaman Türkçe yaz.{pin}\n' + extra)


RULES = '# Kurallar\n' + ''.join(f'- 2026-10-{i % 28 + 1:02d}: RULE_{i} kısa bir çalışma kuralı.\n'
                                 for i in range(30))
LAST = ('# Son oturum\n\n## 2026-12-10 10:00 · Kart · abcdef12\n'
        + ''.join(f'- NEWEST_CARD satır {i}: yapılan iş ve sonraki adım.\n' for i in range(12))
        + '\n## 2026-12-09 10:00 · Eski · 12345678\n' + '- Eski kart ayrıntısı.\n' * 40)
THREADS = '# Threads\n## Active Threads\n' + ''.join(
    f'### Konu {i}\n- **Sonraki adım:** TOPIC_{i} için yapılacak iş burada yazıyor.\n' for i in range(28))
BODIES = {'Kurallar.md': RULES, 'Last-Session.md': LAST, 'Threads.md': THREADS,
          'Journal.md': '# Journal\n## 2026-12-01\n- Kısa giriş.\n'}
BUDGETS = (5000, 7000, 9500)


def sections(text):
    parts = re.split(r'\n\[' + DIRECTORY + r'/([^\]\n]+)\]\n', text)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


class IdentityPinTest(unittest.TestCase):
    def store(self, files):
        tmp = tempfile.TemporaryDirectory(prefix='identity-pin-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault = root / 'vault'
        (vault / DIRECTORY).mkdir(parents=True)
        store = runtime.MemoryStore(root / 'state', vault)
        for name, body in dict(BODIES, **files).items():
            source = f'{DIRECTORY}/{name}'
            (vault / source).write_text(body, encoding='utf-8')
            store.ingest(dict(id=source, source=source, text=body, kind='note', status='active',
                              updated_at='2026-10-01T00:00:00Z'))
        return store

    def opening(self, store, budget):
        text = companion.context(store, budget, '0' * 24, 'claude')
        self.assertLessEqual(len(text), budget)
        return sections(text)

    def test_pinned_items_open_in_a_crowded_vault(self):
        pinned, plain = self.store({'Core.md': identity()}), self.store({'Core.md': identity(False)})
        for budget in BUDGETS:
            with self.subTest(budget=budget):
                before, after = self.opening(plain, budget), self.opening(pinned, budget)
                self.assertNotIn('PIN_NAME', before.get('Core.md', ''))
                for canary in ('PIN_NAME', 'PIN_TONE', 'Devam satırı', 'PIN_LANG'):
                    self.assertIn(canary, after['Core.md'])

    def test_pins_and_truncation_marker_exactly_fill_the_identity_share(self):
        body = identity()
        store = self.store({'Core.md': body})
        budget = 3200
        pins, _, _ = companion.identity_pins(body, int(budget * companion.IDENTITY_PIN_SHARE))
        report = {}
        text = companion.context(store, budget, '0' * 24, 'claude', report=report)
        entry = report['files']['Core.md']
        self.assertTrue(entry['clipped'])
        self.assertEqual(entry['share'], len(pins) + len(companion.CLIP_MARKER))
        self.assertEqual(sections(text)['Core.md'], pins + companion.CLIP_MARKER)
        self.assertLessEqual(len(text), budget)

    def test_pins_never_cost_a_rule_or_the_newest_card(self):
        pinned, plain = self.store({'Core.md': identity()}), self.store({'Core.md': identity(False)})
        for budget in (2000, 3000, 4000, *BUDGETS):
            with self.subTest(budget=budget):
                before, after = self.opening(plain, budget), self.opening(pinned, budget)
                rules = lambda s: set(re.findall(r'RULE_\d+', s.get('Kurallar.md', '')))
                self.assertEqual(rules(before), rules(after))
                if 'NEWEST_CARD satır 11' in before.get('Last-Session.md', ''):
                    self.assertIn('NEWEST_CARD satır 11', after['Last-Session.md'])

    def test_vault_without_pins_opens_as_before(self):
        plain = self.store({'Core.md': identity(False)})
        # The opening names the current minute; the two builds must not straddle a rollover.
        header = companion.receipt_header
        frozen = patch.object(companion, 'receipt_header', return_value=header('0' * 24))
        frozen.start()
        self.addCleanup(frozen.stop)
        for budget in (2000, *BUDGETS):
            with self.subTest(budget=budget):
                text = companion.context(plain, budget, '0' * 24, 'claude')
                original = companion.identity_pins
                companion.identity_pins = lambda body, room: ('', [], [])
                try:
                    self.assertEqual(text, companion.context(plain, budget, '0' * 24, 'claude'))
                finally:
                    companion.identity_pins = original

    def test_pins_past_the_cap_are_counted(self):
        many = ''.join(f'- PIN_EXTRA_{i}: ' + 'uzun sabit kimlik maddesi ' * 6 + PIN.strip() + '\n'
                       for i in range(20))
        store = self.store({'Core.md': identity(extra=many)})
        _, opening = companion.opening_report(store, 5000)
        entry = opening['files']['Core.md']
        self.assertGreater(entry.get('pinned_omitted', 0), 0)
        self.assertLessEqual(entry['share'], 5000 * companion.IDENTITY_PIN_SHARE + len(companion.CLIP_MARKER) + 200)

    def test_a_single_pin_longer_than_the_cap_is_still_counted_and_shown_by_doctor(self):
        # Review of #1464: at 5,000 characters one 1,532-character pinned item has no room under
        # the 10% cap. It vanished from the opening and doctor said nothing.
        long_pin = '- PIN_LONG: ' + ('uzun sabit kimlik maddesi metni ' * 48)[:1500] + PIN + '\n'
        store = self.store({'Core.md': identity(False) + long_pin})
        self.assertGreater(len(long_pin), 5000 * companion.IDENTITY_PIN_SHARE)
        for budget in (5000, 9500):
            with self.subTest(budget=budget):
                self.assertNotIn('PIN_LONG', companion.context(store, budget, '0' * 24, 'claude'))
                _, opening = companion.opening_report(store, budget)
                self.assertEqual(opening['files']['Core.md'].get('pinned_omitted'), 1)
        import runpy
        entry = runpy.run_path(str(ROOT / 'scripts/beyin_entry.py'))
        _, opening = companion.opening_report(store, 5000)
        lines = entry['companion_opening_lines'](opening)
        self.assertTrue(any('1 kimlik maddesi açılışa sığmıyor' in line and 'Core.md' in line for line in lines),
                        lines)
        self.assertEqual(entry['companion_opening_lines']({'files': {'Core.md': {'pinned_omitted': True}}}), [])

    def test_marker_in_code_does_not_pin(self):
        quoted = identity(False) + '- PIN_QUOTED: işaret örneği `<!-- beyin:pin -->` burada.\n'
        store = self.store({'Core.md': quoted})
        self.assertNotIn('PIN_QUOTED', self.opening(store, 5000).get('Core.md', ''))

    def test_only_the_identity_that_opens_pins(self):
        soul_beside_core = self.store({'Core.md': identity(False), 'Soul.md': identity()})
        self.assertNotIn('PIN_NAME', self.opening(soul_beside_core, 5000).get('Soul.md', ''))
        soul_alone = self.store({'Soul.md': identity()})
        self.assertIn('PIN_NAME', self.opening(soul_alone, 5000)['Soul.md'])


if __name__ == '__main__':
    unittest.main()
