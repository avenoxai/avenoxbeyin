"""How much of Core.md (or Soul.md alone) the opening shows beside rules, handoff and topics: its floor
and share (#591, #1239, #1288, #1318), pinned items, Codex' separate identity block and the notice about
missing files. A share of 0 turns that rule off, as before the issue. Synthetic text only."""
from collections import Counter
import hashlib
import io
from itertools import product
import json
import os
from pathlib import Path
import random
import re
import runpy
import shlex
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook
from beyin_v3_sync import SyncEngine

DIRECTORY = 'Companion'


def sections(text):
    parts = re.split(r'\n\[' + DIRECTORY + r'/([^\]\n]+)\]\n', text)
    return dict(zip(parts[1::2], parts[2::2]))


class VaultTest(unittest.TestCase):
    def store(self, files, **fields):
        tmp = tempfile.TemporaryDirectory(prefix='identity-crowded-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'vault'
        (root / DIRECTORY).mkdir(parents=True)
        store = runtime.MemoryStore(Path(tmp.name) / 'state', root)
        for name, body in files.items():
            source = f'{DIRECTORY}/{name}'
            (root / source).write_text(body, encoding='utf-8', newline='\n')
            store.ingest(dict(dict(id=source, source=source, text=body, kind='note', status='active',
                                   updated_at='2026-10-01T00:00:00Z'), **fields.get(name[:-3], {})))
        return store

    def opening(self, store, budget, share=None, harness='claude', **options):
        """(text, sections, report) of one opening; share replaces the identity's part of the topics."""
        report = {}
        with patch.object(companion, 'IDENTITY_TOPIC_SHARE',
                          companion.IDENTITY_TOPIC_SHARE if share is None else share):
            text = companion.context(store, budget, '0' * 24, harness, report=report, **options)
        self.assertLessEqual(len(text), budget)
        return text, sections(text), report['files']

    def hook_text(self, vault, state, harness, budget, **payload):
        """What the SessionStart hook hands to the client."""
        companion.save_context(state, budget)
        output = io.StringIO()
        argv = ['hook', '--vault', str(vault), '--state', str(state), '--harness', harness]
        payload = dict(dict(hook_event_name='SessionStart', session_id='synthetic-' + harness), **payload)
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), patch.object(hook, 'HOOK_BUDGET', 600), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
            hook.main()
        return json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']


IDENTITY_BODY = '# Kimlik\n' + 'IDENTITY_CANARY: Kullanıcının düşünme ortağı ve uzun kimlik ilkeleri. ' * 60
BODIES = {
    'Kurallar.md': '# Kurallar\n' + ''.join(f'- kural {i}: kritik çalışma kuralı.\n' for i in range(150)),
    'Last-Session.md': '# Son oturum\n' + 'HANDOFF_CANARY: Ayrıntılı oturum devir kartı ve yapılan işler. ' * 60,
    'Threads.md': '# Konular\n## Active Threads\n' + 'THREAD_CANARY: Çok oturum süren önemli proje başlığı. ' * 60,
    # Same length as the identity body: an unfloored file of that size is the yardstick.
    'Journal.md': '# Journal\n## 2026-10-12\n' + 'X' * (len(IDENTITY_BODY) - len('## 2026-10-12\n')),
}
BUDGETS = (2000, 3000, 5000, 8000)


class IdentityFloorTest(VaultTest):
    def seed(self, *identity):
        return self.store(dict({name: IDENTITY_BODY for name in identity}, **BODIES))

    def test_soul_alone_gets_the_identity_floor_core_gets(self):
        core, soul = self.seed('Core.md'), self.seed('Soul.md')
        for budget in BUDGETS:
            with self.subTest(budget=budget):
                core_open, soul_open = self.opening(core, budget)[1], self.opening(soul, budget)[1]
                self.assertIn('IDENTITY_CANARY', soul_open['Soul.md'])
                # Both identity files are clipped, so the floor decides their share.
                self.assertLess(len(soul_open['Soul.md']), len(IDENTITY_BODY))
                self.assertEqual(len(soul_open['Soul.md']), len(core_open['Core.md']))
                # An unfloored file of the same size gets less than the identity file; the
                # water-fill order alone can give the earlier file one character more.
                self.assertGreater(len(soul_open['Soul.md']), len(soul_open['Journal.md']) + 1)

    def test_soul_beside_core_stays_an_unfloored_style_note(self):
        # #316: with both files the floor stays on Core.md; Soul.md shares like Journal.md.
        both = self.seed('Core.md', 'Soul.md')
        for budget in BUDGETS:
            with self.subTest(budget=budget):
                opened = self.opening(both, budget)[1]
                self.assertLessEqual(abs(len(opened['Soul.md']) - len(opened['Journal.md'])), 1)
                self.assertGreater(len(opened['Core.md']), len(opened['Soul.md']) + 1)

    def test_soul_takes_the_floor_while_core_is_excluded_as_stale(self):
        # The floor belongs to the identity that opens: a stale Core.md stays out and is listed.
        store = self.seed('Core.md', 'Soul.md')
        (store.vault_root / DIRECTORY / 'Core.md').write_text(IDENTITY_BODY + 'edit\n', encoding='utf-8')
        for budget in BUDGETS:
            with self.subTest(budget=budget):
                text, opened, _ = self.opening(store, budget)
                self.assertIn('Missing/unavailable companion sources: Core.md.\n', text)
                self.assertNotIn('Core.md', opened)
                self.assertGreater(len(opened['Soul.md']), len(opened['Journal.md']) + 1)


class IdentityNoticeTest(VaultTest):
    """Core.md and Soul.md are alternative identity files: one alone is not a missing source."""

    OTHERS = 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md'

    def seed(self, *names):
        return self.store({name: f'# {name}\nSynthetic {name} body.\n' for name in names})

    def assert_missing(self, store, *names):
        notice = 'Missing/unavailable companion sources:'
        found = [line for line in self.opening(store, 9000)[0].splitlines() if line.startswith(notice)]
        self.assertEqual(found, [f'{notice} {", ".join(names)}.'] if names else [])

    def test_missing_files_are_named(self):
        for present, missing in ((('Core.md', *self.OTHERS), ()), (('Soul.md', *self.OTHERS), ()),
                                 (self.OTHERS, ('Core.md', 'Soul.md')), (('Core.md',), self.OTHERS)):
            with self.subTest(present=present):
                self.assert_missing(self.seed(*present), *missing)
        # A Core.md edited after the last sync is excluded as stale; Soul.md was never expected.
        store = self.seed('Core.md', *self.OTHERS)
        (store.vault_root / DIRECTORY / 'Core.md').write_text('# Core.md\nEdited after sync.\n', encoding='utf-8')
        self.assert_missing(store, 'Core.md')

    def test_identity_check_that_raises_does_not_cost_the_opening(self):
        # Python 3.11-3.13 raise PermissionError from is_file() in an unreadable directory.
        store = self.seed('Core.md', *self.OTHERS)
        real = Path.is_file

        def denied(path):
            if path.name in companion.IDENTITY:
                raise PermissionError(13, 'Permission denied', str(path))
            return real(path)

        with patch.object(Path, 'is_file', denied):
            self.assert_missing(store, 'Core.md', 'Soul.md')

    @unittest.skipIf(os.name == 'nt' or getattr(os, 'geteuid', lambda: 1)() == 0, 'POSIX permissions as non-root')
    def test_unreadable_companion_directory_still_opens(self):
        store = self.seed('Core.md', *self.OTHERS)
        folder = store.vault_root / DIRECTORY
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o755)
        self.assert_missing(store, 'Core.md', 'Soul.md', *self.OTHERS)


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
PIN_BODIES = {'Kurallar.md': RULES, 'Last-Session.md': LAST, 'Threads.md': THREADS,
              'Journal.md': '# Journal\n## 2026-12-01\n- Kısa giriş.\n'}


class IdentityPinTest(VaultTest):
    """Items marked beyin:pin in the identity that opens join the protected core right after the
    rules, within IDENTITY_PIN_SHARE of the budget: a crowded vault still shows them (#1239)."""

    def seed(self, core):
        return self.store({**PIN_BODIES, 'Core.md': core})

    def test_pinned_items_open_in_a_crowded_vault_and_cost_no_rule_or_newest_card(self):
        pinned, plain = self.seed(identity()), self.seed(identity(False))
        for budget in (2000, 3000, 4000, 5000, 7000, 9500):
            with self.subTest(budget=budget):
                before, after = self.opening(plain, budget)[1], self.opening(pinned, budget)[1]
                if budget >= 5000:
                    self.assertNotIn('PIN_NAME', before.get('Core.md', ''))
                    for canary in ('PIN_NAME', 'PIN_TONE', 'Devam satırı', 'PIN_LANG'):
                        self.assertIn(canary, after['Core.md'])
                rules = [set(re.findall(r'RULE_\d+', shown.get('Kurallar.md', ''))) for shown in (before, after)]
                self.assertEqual(*rules)
                if 'NEWEST_CARD satır 11' in before.get('Last-Session.md', ''):
                    self.assertIn('NEWEST_CARD satır 11', after['Last-Session.md'])

    def test_pins_and_truncation_marker_exactly_fill_the_identity_share(self):
        store = self.seed(identity())
        budget = 3200
        pins, _, _ = companion.identity_pins(identity(), int(budget * companion.IDENTITY_PIN_SHARE))
        _, shown, report = self.opening(store, budget)
        self.assertTrue(report['Core.md']['clipped'])
        self.assertEqual(report['Core.md']['share'], len(pins) + len(companion.CLIP_MARKER))
        self.assertEqual(shown['Core.md'], pins + companion.CLIP_MARKER)

    def test_pins_past_the_cap_are_counted(self):
        many = ''.join(f'- PIN_EXTRA_{i}: ' + 'uzun sabit kimlik maddesi ' * 6 + PIN.strip() + '\n'
                       for i in range(20))
        store = self.seed(identity(extra=many))
        _, opening = companion.opening_report(store, 5000)
        entry = opening['files']['Core.md']
        self.assertGreater(entry.get('pinned_omitted', 0), 0)
        self.assertLessEqual(entry['share'], 5000 * companion.IDENTITY_PIN_SHARE + len(companion.CLIP_MARKER) + 200)

    def test_a_single_pin_longer_than_the_cap_is_still_counted_and_shown_by_doctor(self):
        # At 5,000 characters one 1,532-character pinned item has no room under the 10% cap (#1464).
        long_pin = '- PIN_LONG: ' + ('uzun sabit kimlik maddesi metni ' * 48)[:1500] + PIN + '\n'
        store = self.seed(identity(False) + long_pin)
        self.assertGreater(len(long_pin), 5000 * companion.IDENTITY_PIN_SHARE)
        for budget in (9500, 5000):
            with self.subTest(budget=budget):
                self.assertNotIn('PIN_LONG', self.opening(store, budget)[0])
                _, opening = companion.opening_report(store, budget)
                self.assertEqual(opening['files']['Core.md'].get('pinned_omitted'), 1)
        entry = runpy.run_path(str(ROOT / 'scripts/beyin_entry.py'))
        lines = entry['companion_opening_lines'](opening)
        self.assertTrue(any('1 kimlik maddesi açılışa sığmıyor' in line and 'Core.md' in line for line in lines),
                        lines)
        self.assertEqual(entry['companion_opening_lines']({'files': {'Core.md': {'pinned_omitted': True}}}), [])

    def test_only_a_live_marker_in_the_identity_that_opens_pins(self):
        quoted = '- PIN_QUOTED: işaret örneği `<!-- beyin:pin -->` burada.\n'
        self.assertNotIn('PIN_QUOTED', self.opening(self.seed(identity(False) + quoted), 5000)[1].get('Core.md', ''))
        beside = self.store({**PIN_BODIES, 'Core.md': identity(False), 'Soul.md': identity()})
        self.assertNotIn('PIN_NAME', self.opening(beside, 5000)[1].get('Soul.md', ''))
        alone = self.store({**PIN_BODIES, 'Soul.md': identity()})
        self.assertIn('PIN_NAME', self.opening(alone, 5000)[1]['Soul.md'])


def lines(head, line, size):
    text, i = head, 0
    while len(text) < size:
        text, i = text + line.format(i=i), i + 1
    return text


def vault(core, rules, last, topics, topic_size):
    return {
        'Core.md': lines('# Kimlik\n', '- ILKE_{i}: açık ve sıcak konuşur, çıkarımı olgudan ayırır.\n', core),
        'Kurallar.md': lines('# Kurallar\n', '- RULE_{i}: çalışırken bu adımı koru ve öğrenilen düzeltmeyi uygula.\n', rules),
        'Last-Session.md': (lines('# Son oturum\n\n## 2026-12-20 10:00 · yeni · abcdef12\n', '- Yapılan iş {i}.\n', last // 2)
                            + 'NEWEST_CARD_END\n\n'
                            + lines('## 2026-12-19 10:00 · eski · 12345678\n', '- Eski iş {i}.\n', last // 2)),
        'Threads.md': '# Threads\n\n## Active Threads\n' + '\n'.join(
            lines(f'### Konu {i:02d}\n- **Durum:** ölçüm sürüyor, sonuç bekleniyor.\n'
                  f'- **Sonraki adım:** ADIM_{i:02d} denetimini çalıştır ve sonucu yaz.\n\n',
                  'Geçmiş ayrıntı {i}. ', topic_size) + '\n' for i in range(topics)) + '\n## Closed Threads\n',
        'Journal.md': '# Journal\n\n## 2026-12-01\nKısa gözlem.\n',
    }


CROWDED = {
    '#1239, 23 topics': vault(6612, 2090, 1945, 23, 330),
    '#1239, short identity': vault(1298, 3551, 2000, 20, 410),
    '#1288': vault(1905, 3055, 1560, 12, 280),
    '#1318, 15 topics': vault(2763, 2563, 1916, 15, 320),
    '#1318, 28 topics': vault(2769, 3241, 3418, 28, 270),
}
SMALL = vault(400, 500, 300, 3, 160)


class CrowdedOpeningTest(VaultTest):
    """Vaults of the sizes measured in the three issues, where Core.md opened as a read marker."""

    def setUp(self):
        frozen = patch.object(companion, 'receipt_header', return_value=companion.receipt_header('0' * 24))
        frozen.start()
        self.addCleanup(frozen.stop)

    def test_identity_never_drops_out_and_only_the_overview_pays(self):
        for name, files in CROWDED.items():
            store = self.store(files)
            paid = 0
            for harness in ('claude', 'hermes'):  # Codex re-renders on bytes: HookOpeningTest
                # Economical is 2,000, the default 5,000, Claude Code's ceiling 9,500.
                for budget in (2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000, 9500):
                    with self.subTest(vault=name, harness=harness, budget=budget):
                        _, before, then = self.opening(store, budget, 0, harness)
                        _, after, now = self.opening(store, budget, harness=harness)
                        self.assertFalse(now['Core.md']['omitted'])
                        self.assertGreaterEqual(now['Core.md']['share'], then['Core.md']['share'])
                        self.assertGreaterEqual(now['Core.md']['share'], min(
                            len(files['Core.md']), budget // 20,
                            int(then['Threads.md']['share'] * companion.IDENTITY_TOPIC_SHARE)))
                        self.assertEqual(after['Kurallar.md'], before['Kurallar.md'])
                        self.assertEqual('NEWEST_CARD_END' in after['Last-Session.md'],
                                         'NEWEST_CARD_END' in before['Last-Session.md'])
                        # The few characters an omission pointer saves went to the topics before.
                        self.assertGreaterEqual(now['Threads.md']['share'] + 5, int(
                            then['Threads.md']['share'] * (1 - companion.IDENTITY_TOPIC_SHARE)))
                        paid += now['Threads.md']['share'] < then['Threads.md']['share']
            self.assertTrue(paid, name + ' must cross the crowded range')

    def test_an_opening_that_shows_the_whole_identity_stays_byte_identical(self):
        # Nothing clipped at all, or only other files clipped: the floor has nothing to ask for.
        whole = partly = 0
        for files in (SMALL, *CROWDED.values()):
            store = self.store(files)
            for budget in range(1000, 12001, 1000):
                text, _, then = self.opening(store, budget, 0)
                if then['Core.md']['clipped']:
                    continue
                with self.subTest(budget=budget):
                    self.assertEqual(self.opening(store, budget)[0], text)
                if not any(item['clipped'] for item in then.values()):
                    whole += 1
                    self.assertIn(files['Core.md'], text)
                else:
                    partly += 1
        self.assertTrue(whole and partly, (whole, partly))

    def test_pins_open_first_and_share_the_floor_instead_of_adding_to_it(self):
        pin = '- PIN_NAME: Kullanıcının adı Deniz, "sen" diye konuş. <!-- beyin:pin -->\n'
        files = CROWDED['#1318, 28 topics']
        plain = self.store(files)
        pinned = self.store(dict(files, **{'Core.md': files['Core.md'] + pin}))
        headed = 0
        for budget in (6000, 7000, 8000):
            with self.subTest(budget=budget):
                _, before, _ = self.opening(plain, budget)
                _, after, now = self.opening(pinned, budget)
                self.assertTrue(after['Core.md'].startswith(pin), after['Core.md'][:80])
                headed += after['Core.md'].startswith(pin + '# Kimlik\n')
                self.assertNotIn('pinned_omitted', now['Core.md'])
                self.assertLessEqual(now['Core.md']['share'], int(budget * companion.FLOORS['Core.md']))
                self.assertEqual(after['Kurallar.md'], before['Kurallar.md'])
        self.assertTrue(headed, 'the head of the file follows the pins')

    def test_only_the_identity_that_opens_keeps_the_floor(self):
        files = dict(CROWDED['#1318, 28 topics'])
        soul = files.pop('Core.md')
        alone, beside = self.store(dict(files, **{'Soul.md': soul})), self.store(dict(files, **{'Core.md': '# Kimlik\nKısa.\n',
                                                                                              'Soul.md': soul}))
        self.assertTrue(self.opening(alone, 7000, 0)[2]['Soul.md']['omitted'])
        self.assertGreater(self.opening(alone, 7000)[2]['Soul.md']['share'], 80)
        # Beside Core.md it stays a style note (#316): a whole Core.md leaves the floor nothing to ask for.
        self.assertEqual(self.opening(beside, 7000)[0], self.opening(beside, 7000, 0)[0])

    def test_a_private_or_changed_identity_takes_no_room_and_shows_nothing(self):
        files = CROWDED['#1318, 28 topics']
        private = self.store(files, Core=dict(visibility='private'))
        changed = self.store(files)
        path = changed.vault_root / DIRECTORY / 'Core.md'
        path.write_text('---\nvisibility: private\n---\n' + files['Core.md'], encoding='utf-8', newline='\n')
        for store in (private, changed):
            text, _, report = self.opening(store, 7000)
            self.assertNotIn('ILKE_', text)
            self.assertNotIn('Core.md', report)
            self.assertEqual(text, self.opening(store, 7000, 0)[0])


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


class IdentityShareTest(VaultTest):
    """The knowledge map and the latest receipt are extras: the identity's share comes before them."""

    def seed(self, identity_chars=2000, rules=100, identity_name='Core.md', overrides=()):
        files = bodies(identity_chars, rules)
        files[identity_name] = files.pop('Core.md')
        store = self.store({**files, **dict(overrides)})
        (store.vault_root / 'knowledge').mkdir()
        (store.vault_root / 'knowledge/index.md').write_text(INDEX, encoding='utf-8', newline='\n')
        store.ingest(dict(id='knowledge', source='knowledge/index.md', text=INDEX, kind='note', status='active',
                          updated_at=STAMP))
        return store

    def full(self, store, harness='claude'):
        text, _, files = self.opening(store, BUDGET, harness=harness, receipt=RECEIPT)
        return text, files

    def test_identity_that_fits_beside_the_core_opens_whole_before_map_and_receipt(self):
        for name, harness in (('Core.md', 'claude'), ('Core.md', 'codex'), ('Soul.md', 'claude')):
            with self.subTest(name=name, harness=harness):
                text, files = self.full(self.seed(identity_name=name), harness)
                self.assertTrue('IDENTITY_END_CANARY' in text, 'the whole identity opens')
                self.assertFalse(files[name]['clipped'])
                # The rest of the protected core is untouched.
                self.assertFalse(files['Kurallar.md']['clipped'])
                self.assertIn('HANDOFF_CANARY', text)
                # Optional extras still use what is left.
                self.assertIn('[Knowledge map: knowledge/index.md]', text)

    def test_identity_takes_what_the_core_leaves_before_optional_extras(self):
        # Long rules, or a long identity: it does not fit beside rules, handoff card and overview. Those
        # stay whole; the identity gets the room they leave instead of an 80-character head.
        for options in (dict(rules=160), dict(identity_chars=6000)):
            with self.subTest(options=options):
                text, files = self.full(self.seed(**options))
                self.assertFalse(files['Kurallar.md']['clipped'], 'rules keep priority over the identity')
                self.assertIn('HANDOFF_CANARY', text)
                self.assertTrue(files['Core.md']['clipped'])
                self.assertGreater(files['Core.md']['share'], companion.IDENTITY_WARN_SHARE)
                self.assertLessEqual(files['Core.md']['share'], int(BUDGET * companion.IDENTITY_SHARE))

    def test_identity_share_never_turns_a_fitting_core_into_the_clipped_split(self):
        # A newest card shorter than the 80-character head the rules-only check counts: the core
        # fits while that check does not. The identity's share must yield there, not send the
        # opening to the 83% split that clips the rules beside a map and a receipt.
        for pad in range(0, 96, 6):
            with self.subTest(pad=pad):
                store = self.seed(overrides={
                    'Kurallar.md': '# Kurallar\n' + ''.join(f'- RULE_{i:03d} kritik çalışma kuralı metni burada.\n'
                                                         for i in range(191)) + 'p' * pad + '\n',
                    'Last-Session.md': ('## 2026-10-01 10:00 · a · abcdef12\nkısa.\n\n## 2026-09-30 09:00 · eski · 12345678\n'
                                        + 'Eski kart. ' * 80 + '\n'),
                    'Threads.md': '# Threads\n'})
                shown = []
                for share in (0, companion.IDENTITY_SHARE):
                    with patch.object(companion, 'IDENTITY_SHARE', share):
                        shown.append(set(re.findall(r'RULE_\d{3}', self.full(store)[0])))
                self.assertEqual(*shown)


class NarrowOpeningTest(VaultTest):
    """The identity's share comes out of optional extras only. Through the SessionStart hook, at
    narrow and wide budgets, every rule and every topic's next step the opening shows without it
    is still shown (Turkish text and emoji, which Codex measures in UTF-8 bytes)."""

    RULES, TOPICS = 34, 12

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='identity-share-hook-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        folder = self.vault / '🔮 850-Companion'
        folder.mkdir(parents=True)
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'notes').mkdir()
        files = {
            'Core.md': '# Kimlik 🪪\n' + ''.join(
                f'- KIMLIK_{i:02d}: düşünme ortağı açık, doğrudan ve sıcak konuşur; çıkarımı olgudan ayırır.\n'
                for i in range(24)),
            'Kurallar.md': '# Kurallar 📏\n' + ''.join(
                f'- **kural:** 🔧 KURAL_{i:02d}: çalışırken şu adımı koru, öğrenilen düzeltmeyi uygula. '
                f'**neden:** geçmişte yaşanan sorun ğüşıöç {i}, ayrıntılı gerekçe metni burada sürer.\n'
                for i in range(self.RULES)),
            'Last-Session.md': ('# Son oturum 🗂️\n\n## 2026-10-01 10:00 · deneme · abcdef12\nKART_YENI '
                                + 'Ayrıntı cümlesi. ' * 40 + '\n\n## 2026-09-30 09:00 · eski · 12345678\n'
                                + 'Eski kart. ' * 60 + '\n'),
            'Threads.md': '# Threads 🧵\n\n## Aktif\n' + ''.join(
                f'### 🎯 Konu {i:02d}\n**Durum:** çalışma sürüyor, ölçüm bekleniyor.\n'
                f'**Sonraki adım:** ADIM_{i:02d}: sentetik denetimi çalıştır ve sonucu yaz.\n'
                + 'Geçmiş ayrıntı: şu denendi, şu öğrenildi. ' * 5 + '\n\n' for i in range(self.TOPICS))
                + '## Kapalı\n- eski konu kapandı\n',
            'Journal.md': '# Günlük 📓\n## 2026-09-01\nKısa gözlem.\n',
        }
        for name, body in files.items():
            (folder / name).write_text(body, encoding='utf-8')
        (self.vault / 'knowledge/index.md').write_text(INDEX, encoding='utf-8')
        (self.vault / 'notes/sonuc.md').write_text('# Sonuç\nSentetik sonuç.\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync(full=True)
        engine.receipt('sonuc', 'Sentetik iş bitti. ' * 20, ['notes/sonuc.md'], 'claude')

    def test_codex_extra_is_scoped_and_source_checked(self):
        self.configure_codex(4500)
        path = self.vault / '.codex/hooks.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(companion.codex_identity_bytes(self.vault, self.state), 6000)
        self.assertEqual(companion.codex_identity_bytes(self.vault, self.state / 'other'), 0)
        data['hooks']['SessionStart'] *= 2
        path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(companion.codex_identity_bytes(self.vault, self.state), 0)
        self.configure_codex(4500)
        store = runtime.MemoryStore(self.state, self.vault)
        before = companion.opening_report(store, BUDGET)[1]['codex_identity']
        self.assertGreater(before['separate_block_bytes'], 0)
        (self.vault / '🔮 850-Companion/Core.md').write_text('unsynced', encoding='utf-8')
        after = companion.opening_report(store, BUDGET)[1]['codex_identity']
        self.assertEqual(after['separate_block_bytes'], 0)

    def test_extra_counts_label_and_utf8_and_supports_soul(self):
        records = [{'source': 'Companion/Soul.md', 'text': '🌟' * 8}]
        report = {}
        size = len('\n[Companion/Soul.md]\n'.encode()) + 32
        self.assertEqual(companion.separate_identity(records, size - 1, report), records)
        self.assertFalse(report)
        self.assertEqual(companion.separate_identity(records, size, report), [])
        self.assertEqual(len(report['identity_block'].encode()), size)

    def configure_codex(self, limit):
        path = self.vault / '.codex/hooks.json'
        path.parent.mkdir(exist_ok=True)
        command = shlex.join(['python', str(self.vault / '.claude/scripts/beyin_v3_hook.py'),
                              '--vault', str(self.vault), '--state', str(self.state), '--harness', 'codex'])
        handler = {'type': 'command', 'command': command, 'additionalContextLimit': limit}
        path.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [handler]}]}}), encoding='utf-8')

    def test_codex_separate_identity(self):
        self.configure_codex(4500)
        for source in ('startup', 'resume', 'compact'):
            text = self.shown('codex', BUDGET, source=source, session_id='extra-' + source)
            self.assertEqual(text.count('KIMLIK_23'), 1)
            self.assertEqual(text.count('KIMLIK_00'), 1)
            self.assertIn('KART_YENI', text)
            self.assertLessEqual(len(text.encode()), 16000)
            self.assertGreater(len(text.encode()), 10000)
        self.assertNotIn('KIMLIK_23', self.shown('claude', BUDGET))

    def test_no_room_or_invalid_limit_keeps_the_default(self):
        for limit in (0, 2500, 2501, True, '4500'):
            self.configure_codex(limit)
            text = self.shown('codex', BUDGET)
            self.assertLessEqual(len(text.encode()), 10000)
            self.assertNotIn('KIMLIK_23', text)

    def shown(self, harness, budget, **payload):
        return self.hook_text(self.vault, self.state, harness, budget, **payload)

    def counts(self, harness, budget, **payload):
        text = self.shown(harness, budget, **payload)
        return ({i for i in range(self.RULES) if re.search(rf'KURAL_{i:02d}: [^\n]*koru', text)},
                {i for i in range(self.TOPICS) if f'ADIM_{i:02d}: sentetik denetimi' in text},
                len(re.findall(r'KIMLIK_\d\d: [^\n]*ayırır\.', text)))

    def test_rules_and_next_steps_never_give_way_to_the_identity(self):
        for harness in ('claude', 'codex'):
            for budget in (2000, 5000, 7000, 9500):
                with self.subTest(harness=harness, budget=budget):
                    # A zero share leaves the identity the 80-character head it had before #1239.
                    # So does a zero topic share for the floor that may shorten the topics.
                    with patch.object(companion, 'IDENTITY_SHARE', 0), \
                            patch.object(companion, 'IDENTITY_TOPIC_SHARE', 0):
                        rules_before, steps_before, identity_before = self.counts(harness, budget)
                    rules, steps, identity = self.counts(harness, budget)
                    self.assertEqual(rules, rules_before)
                    self.assertEqual(steps, steps_before)
                    self.assertGreaterEqual(identity, identity_before)
                    if budget == 9500:
                        self.assertEqual(len(rules), self.RULES)
                        self.assertEqual(len(steps), self.TOPICS)
                        self.assertGreater(identity, identity_before, 'the identity opens beyond its head')

    def test_after_compaction_the_sessions_own_card_still_opens_once(self):
        # Older cards are optional detail, so the identity's share can move this session's own
        # card (below a parallel session's newest one) out of the opening. The compaction copy
        # (#1409, #1420) then carries it: once, inside the client's measure, and the rules and
        # next steps stay what they are without the share. A guard test: it also passes without the share.
        session = 'synthetic-compact'
        marker = 'OWN_STEP: sahne 25 yeniden çizilecek.'
        path = self.vault / '🔮 850-Companion' / 'Last-Session.md'
        own = (f'## 2026-09-30 12:00 · video · Kendi oturum · {hashlib.sha256(session.encode()).hexdigest()[:8]}\n'
               f'- {marker}\n\n')
        path.write_text(path.read_text(encoding='utf-8').replace('## 2026-09-30 09:00', own + '## 2026-09-30 09:00', 1),
                        encoding='utf-8', newline='\n')
        SyncEngine(self.vault, self.state).sync(full=True)
        for harness in ('claude', 'codex'):
            for budget in (5000, 7000, 9500):
                with self.subTest(harness=harness, budget=budget):
                    with patch.object(companion, 'IDENTITY_SHARE', 0):
                        before = self.counts(harness, budget, session_id=session, source='compact')[:2]
                    text = self.shown(harness, budget, session_id=session, source='compact')
                    self.assertEqual(text.count(marker), 1)
                    self.assertLessEqual(companion.client_size(harness, text), 10000)
                    self.assertEqual(self.counts(harness, budget, session_id=session, source='compact')[:2], before)

    def test_a_multibyte_identity_never_opens_shorter_than_its_head_for_codex(self):
        # Codex counts a CJK letter as three bytes and an emoji as four. A share counted in
        # characters overgrew the opening, the hook's one re-render shrank the budget below the
        # protected core and the identity fell to the omitted marker: shorter than without it.
        # First with the setUp's Turkish and emoji rules, handoff and threads (they already use
        # part of the client's room), then with plain ASCII ones, so only the identity is multi-byte.
        folder = self.vault / '🔮 850-Companion'
        path = folder / 'Core.md'
        for others in ('turkish', 'ascii'):
            if others == 'ascii':
                for name in ('Kurallar.md', 'Last-Session.md', 'Threads.md'):
                    text = (folder / name).read_text(encoding='utf-8').translate(str.maketrans('ğüşıöçİ', 'gusiocI'))
                    (folder / name).write_text(''.join(ch for ch in text if ord(ch) < 128),
                                               encoding='utf-8', newline='\n')
            for kind, line in (('cjk', '- 思考伙伴说话坦率直接而温暖，把推论和事实分开，先听再答。\n'),
                               ('emoji', '- 🧠🤝💬🔍📌🧭🪪✨🎯🧩 ' * 3 + '\n')):
                body = '# 身份 🪪\n' + line * 120
                path.write_text(body, encoding='utf-8', newline='\n')
                SyncEngine(self.vault, self.state).sync(full=True)
                for budget in (9000, 9500):
                    with self.subTest(others=others, kind=kind, budget=budget):
                        with patch.object(companion, 'IDENTITY_SHARE', 0):
                            before = self.shown('codex', budget)
                        text = self.shown('codex', budget)
                        shown = [max(k for k in range(len(body) + 1) if body[:k] in opening)
                                 for opening in (before, text)]
                        self.assertGreater(shown[0], 0)
                        self.assertGreaterEqual(shown[1], shown[0])
                        self.assertLessEqual(companion.client_size('codex', text), 10000)


class CodexIdentityGuardTest(VaultTest):
    """The opt-in reader matches the installed command through the paths the hook resolves, never blocks
    on a non-regular hooks.json, and a separated Core.md leaves Soul.md an unfloored style note (#316, #1486)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='codex-identity-guard-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / '.codex').mkdir(parents=True)

    def write_hooks(self, vault, state, limit=4500):
        command = shlex.join(['python', str(vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(vault),
                              '--state', str(state), '--harness', 'codex'])
        handler = {'type': 'command', 'command': command, 'commandWindows': command,
                   'additionalContextLimit': limit}
        (self.vault / '.codex/hooks.json').write_text(
            json.dumps({'hooks': {'SessionStart': [{'hooks': [handler]}]}}), encoding='utf-8')

    def test_installed_alias_path_matches_the_resolved_vault(self):
        # macOS hands the hook /private/var/... for a vault installed as /var/...: one directory,
        # two spellings. A symlinked alias of the temp root reproduces it on any POSIX runner.
        alias = Path(tempfile.mkdtemp(prefix='codex-identity-alias-'))
        self.addCleanup(os.rmdir, alias)
        link = alias / 'root'
        try:
            link.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.addCleanup(link.unlink)
        self.write_hooks(link / 'vault', link / 'state')
        self.assertEqual(companion.codex_identity_bytes(self.vault.resolve(), self.state.resolve()), 6000)
        self.assertEqual(companion.codex_identity_bytes(link / 'vault', link / 'state'), 6000)
        self.assertEqual(companion.codex_identity_bytes(self.vault.resolve(), self.root / 'other'), 0)

    def test_relative_installed_paths_never_match(self):
        command = shlex.join(['python', 'vault/.claude/scripts/beyin_v3_hook.py', '--vault', 'vault',
                              '--state', 'state', '--harness', 'codex'])
        (self.vault / '.codex/hooks.json').write_text(json.dumps({'hooks': {'SessionStart': [
            {'hooks': [{'type': 'command', 'command': command, 'additionalContextLimit': 4500}]}]}}),
            encoding='utf-8')
        self.assertEqual(companion.codex_identity_bytes(self.vault, self.state), 0)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX named pipes')
    def test_a_named_pipe_hooks_json_returns_at_once(self):
        os.mkfifo(self.vault / '.codex/hooks.json')
        result = []
        worker = threading.Thread(target=lambda: result.append(
            companion.codex_identity_bytes(self.vault, self.state)), daemon=True)
        worker.start()
        worker.join(5)
        if worker.is_alive():
            # Unblock the reader so the test process can exit, then fail.
            with open(self.vault / '.codex/hooks.json', 'wb'):
                pass
            worker.join(5)
            self.fail('codex_identity_bytes blocked on a named pipe')
        self.assertEqual(result, [0])

    def test_a_directory_or_oversized_hooks_json_is_ignored(self):
        (self.vault / '.codex/hooks.json').mkdir()
        self.assertEqual(companion.codex_identity_bytes(self.vault, self.state), 0)
        (self.vault / '.codex/hooks.json').rmdir()
        self.write_hooks(self.vault, self.state)
        with patch.object(companion, 'CODEX_HOOKS_MAX_BYTES', 64):
            self.assertEqual(companion.codex_identity_bytes(self.vault, self.state), 0)
        self.assertEqual(companion.codex_identity_bytes(self.vault, self.state), 6000)

    def test_soul_beside_a_separated_core_stays_unfloored(self):
        identity = '# Kimlik\n' + 'IDENTITY_CANARY: düşünme ortağı ilkesi. ' * 60
        store = self.store(dict(bodies(0, 150), **{
            'Core.md': identity, 'Soul.md': '# Soul\n' + 'SOUL_CANARY ton notu. ' * 200}))
        for budget in (5000, 8000):
            with self.subTest(budget=budget):
                before = self.opening(store, budget, harness='codex', identity_bytes=0)[1]
                report = {}
                after = sections(companion.context(store, budget, '0' * 24, 'codex',
                                                   report=report, identity_bytes=6000))
                self.assertIn('IDENTITY_CANARY', report['identity_block'])
                # The room Core.md leaves goes to the other sections, not to Soul.md.
                self.assertEqual(len(after['Soul.md']), len(before['Soul.md']))


SESSION = 'crowded'
OWN = '· ' + hashlib.sha256(SESSION.encode()).hexdigest()[:8]  # how a card names the session that wrote it
ASCII = str.maketrans('ğüşıöçİ·', 'gusiocI-')
CARD = '## 2026-12-20 10:00 · yeni · abcdef12\n'
KINDS = {
    # (identity line, everything else): what one character costs Codex (UTF-8) and Claude Code (UTF-16).
    'ascii': ('- Speaks openly and warmly, keeps facts and guesses apart.\n', ASCII),
    'turkish': ('- Açık, doğrudan ve sıcak konuşur; çıkarımı olgudan ayırır.\n', {}),
    'cjk': ('- 思考伙伴说话坦率直接而温暖，把推论和事实分开，先听再答。\n', ASCII),
    'emoji': ('- 🧠🤝💬🔍📌🧭🪪✨🎯🧩 🧠🤝💬🔍📌🧭🪪✨🎯🧩\n', ASCII),
    'cjk beside turkish': ('- 思考伙伴说话坦率直接而温暖，把推论和事实分开，先听再答。\n', {}),
}


TEXTS = ('Keep the step clear and short. ', 'Çalışırken şu adımı koru, ölçümü yaz. ', '把推论和事实分开，先听再答。', '🧠🤝💬🔍📌 ')


def random_vault(rng):
    """(files, receipt) of one synthetic vault; every size and script mix a real one may have."""
    voice, other = rng.choice(TEXTS), rng.choice(TEXTS[:3])

    def body(head, item, size):
        return lines(head, '- ' + item + ' {i} ' + rng.choice((voice, other)) + '\n', size)

    core = body('# K\n', 'ILKE', rng.choice((60, 400, 1300, 2700, 7000)))
    if rng.random() < .3:
        core += ''.join(f'- PIN {i} ' + voice * rng.randint(1, 8) + '<!-- beyin:pin -->\n' for i in range(3))
    quote = '```md\n## 2026-12-19 10:00 · eski ' + OWN + '\n- iş 0 ' + other + '\n```\n'
    if rng.random() < .3:  # an own card quoted as an example, near the head or further down
        core = core.replace('- ILKE %d ' % rng.choice((0, 2, 9)), quote + '- ILKE ', 1)
    rules = lines('# Kurallar\n', '- **kural:** RULE {i} ' + other + rng.choice(('', '**neden:** eski iş. ')) + '\n',
                  rng.randint(300, 7000))
    cards = [CARD] + ['## 2026-12-1%d 10:00 · eski %s\n' % (9 - i, rng.choice((OWN, '· 12345678')))
                      for i in range(rng.randint(0, 3))]
    title = rng.choice(('', '', ' ' + other * rng.randint(1, 6)))
    topics = '# Threads\n\n## Active Threads\n' + '\n'.join(
        f'### Konu {i}{title}\n- **Durum:** {other * rng.choice((1, 1, 2, 40))}\n- **Sonraki adım:** ADIM {i} {voice}\n\n'
        + other * rng.randint(0, 8) + '\n' for i in range(rng.randint(1, 45)))
    handoff = '\n'.join(body(card, 'iş', rng.choice((90, 500, 1500))) for card in cards)
    if rng.random() < .3:
        handoff = handoff.replace(CARD, CARD + quote, 1)
    if rng.random() < .3:
        handoff += '\n## Previous\nArchive: [[eski.md]]\n'
    files = {
        rng.choice(('Core.md', 'Core.md', 'Core.md', 'Soul.md')): core, 'Kurallar.md': rules,
        'Last-Session.md': handoff,
        'Threads.md': rng.choice((topics, topics, topics, '# Threads\n- Sonraki adım: ara.\n')),
        'Journal.md': '# Journal\n\n## 2026-12-01\n' + 'Kısa gözlem.\n' * rng.choice((1, 40)),
    }
    if rng.random() < .15:
        files.pop(rng.choice(('Threads.md', 'Last-Session.md', 'Journal.md')))
    receipt = 'Latest receipt (historical claim, receipts/x.md):\n' + other * rng.randint(3, 60) + '\n'
    return files, rng.choice(('', receipt))


SECTION = re.compile(r'\n(\[(?:' + DIRECTORY + r'/|Knowledge map|Related source)[^\]\n]*\]|Latest receipt \([^\n]*)\n')
CLIENTS = ('claude', 'codex', 'hermes')
HEADER = 'Receipt session=' + '0' * 24 + '; now=2026-12-24 10:00 +0300; '  # a cut clock would differ by the minute
RECEIPT = 'Latest receipt (historical claim, receipts/x.md):\n' + 'r' * 1150 + '\n'


class HookOpeningTest(VaultTest):
    """The delivered SessionStart text, re-render and client guard included, against the same text
    without the floor. pair() holds the whole contract: only the identity (longer) and the topics
    (shorter) may differ, and the hook takes the same path to it."""

    def delivered(self, store, harness, budget, share, source, receipt):
        path, render = [], companion.context

        def context(*args, **kwargs):
            path.append(args[1])
            return render(*args, **kwargs)

        with patch.object(hook, 'receipt_context', return_value=receipt), patch.object(companion, 'context', context), \
                patch.object(companion, 'IDENTITY_TOPIC_SHARE', share), \
                patch.object(companion, 'receipt_header', return_value=HEADER):
            text = self.hook_text(store.vault_root, store.state_dir, harness, budget, session_id=SESSION, source=source)
        return text, path

    def pair(self, store, harness, budget, source='startup', receipt=''):
        (before, path), (after, again) = (self.delivered(store, harness, budget, share, source, receipt)
                                          for share in (0, companion.IDENTITY_TOPIC_SHARE))
        self.assertEqual(again, path)
        self.assertLessEqual(len(after), budget)
        self.assertLessEqual(companion.client_size(harness, after) or 0, 10000)
        own_card = companion.compact_card_notice(store, SESSION)[1] if source == 'compact' else ''
        if own_card and own_card in before:
            self.assertIn(own_card, after)  # wherever it stood, it was the session's only whole copy
        before, after = (dict(zip(['head', *parts[1::2]], parts[::2])) for parts in map(SECTION.split, (before, after)))
        self.assertEqual(list(after), list(before))
        names = {label: label.strip('[]').rpartition('/')[2] for label in before}
        identity = 'Core.md' if 'Core.md' in names.values() else 'Soul.md'
        for label, name in names.items():
            old, new = before[label], after[label]
            if name == identity:
                longer = new != old
                self.assertTrue(new == old or len(new) > len(old))
                # Every whole line stays; a file that now fits has its pins back in their place.
                self.assertTrue(old.startswith('[omitted') or set(old.split('\n')[:-3]) <= set(new.split('\n')))
            elif name == 'Threads.md':
                self.assertTrue(new == old or longer and len(new) < len(old))
                kept = 1 - companion.IDENTITY_TOPIC_SHARE
                self.assertGreaterEqual(len(new) + companion.THREAD_SLICE, int(len(old) * kept))
                titles = [Counter(shown[start:].split('\n', 1)[0] for start in companion.headings(shown, 3))
                          for shown in (old, new)]
                self.assertGreaterEqual((titles[0] & titles[1]).total(), titles[0].total() * kept)
            else:
                self.assertEqual(new, old, label)
        return ({names[label]: text for label, text in shown.items()} for shown in (before, after))

    def test_only_the_identity_and_the_topics_move_in_any_client(self):
        lifted = set()
        # Long rules and one long card: near Codex's limit they are the first to go when the text is redrawn.
        budgets = {4000: (2000, 8000, 9500), 5200: (5000, 9000, 9500)}
        for (kind, (line, plain)), rules in product(KINDS.items(), budgets):
            files = {name: body.translate(plain) for name, body in CROWDED['#1239, short identity'].items()}
            files.update({
                'Core.md': lines('# K\n', line, 3000),
                'Kurallar.md': lines('# Kurallar\n', '- RULE_{i}: bu adımı her işte koru.\n'.translate(plain), rules),
                'Last-Session.md': lines(CARD.translate(plain), '- Yapılan iş {i}.\n'.translate(plain), 1900)})
            store = self.store(files)
            for harness, budget in product(CLIENTS, budgets[rules]):
                with self.subTest(kind=kind, rules=rules, harness=harness, budget=budget):
                    before, after = self.pair(store, harness, budget)
                    self.assertTrue(after['Core.md'].startswith('# K\n'), after['Core.md'][:60])
                    if len(after['Core.md']) > len(before['Core.md']):
                        lifted.add((kind, harness))
        self.assertEqual(lifted, set(product(KINDS, CLIENTS)))

    def test_random_vaults_keep_the_contract(self):
        # BEYIN_FLOOR_VAULTS and BEYIN_FLOOR_SEED widen the sweep by hand.
        rng = random.Random(int(os.environ.get('BEYIN_FLOOR_SEED', '1239')))
        lifted = 0
        for number in range(int(os.environ.get('BEYIN_FLOOR_VAULTS', '16'))):
            files, receipt = random_vault(rng)
            store = self.store(files)
            for harness in CLIENTS:
                budget, source = rng.choice((5000, 9500, rng.randint(1000, 12000))), rng.choice(('startup', 'compact'))
                with self.subTest(number=number, harness=harness, budget=budget, source=source):
                    before, after = self.pair(store, harness, budget, source, receipt)
                    lifted += before != after
            self.doCleanups()
        self.assertTrue(lifted)

    def test_reviewed_vaults_keep_the_contract(self):
        # The inputs of the third and fourth review (#1239), each over a band around its budget.
        def plain(size):
            return 'plain words here ' * (size // 17)

        own = '## 2026-12-19 10:00 · eski ' + OWN + '\n' + plain(100) + '\n'
        quoted = '```md\n' + own + '```\n'
        own_step = own + 'DO NOT PUBLISH.\n'
        core, rules = '# K\n' + plain(2000), '# R\n' + '- RULE keep this step in every job.\n' * 42
        topic = '## Active Threads\n### Topic\nNext: '

        def pin(size):
            return '- ' + 'p' * (size - 22) + ' <!-- beyin:pin -->\n'

        titles = ''.join(f'### {letter * 175}\nNext: {letter * size}\n\n' for letter, size in (('a', 1), ('b', 1), ('c', 1000)))
        reviewed = {
            'the newest card quotes the own card': (4323, {
                'Core.md': core, 'Kurallar.md': rules, 'Threads.md': topic + 'x' * 5000 + '\n',
                'Last-Session.md': CARD + quoted + plain(350) + 'NEWEST_CARD_END\n\n' + own}),
            'the identity quotes the own card': (4335, {
                'Core.md': plain(90) + '\n' + quoted + plain(1700), 'Kurallar.md': rules, 'Threads.md': topic + 'x' * 950 + '\n',
                'Last-Session.md': CARD + plain(1100) + '\n\n' + own, 'Journal.md': '# J\n## 2026-12-01\n' + plain(200)}),
            'long titles': (2511, {
                'Core.md': '# K\n' + plain(1000), 'Kurallar.md': rules + '- RULE last.\n', 'Threads.md': '## Active Threads\n' + titles}),
            'the topics quote the own card': (4323, {
                'Core.md': core, 'Kurallar.md': rules, 'Last-Session.md': CARD + plain(1100) + '\n\n' + own_step,
                'Threads.md': '## Active Threads\n' + plain(820) + '\n```md\n' + own_step + '```\n' + plain(2000)
                              + '\n### Topic\nNext: ' + 'x' * 5000 + '\n'}),
            'a fenced title beside long titles': (2490, {
                'Core.md': '# K\n' + plain(1000), 'Kurallar.md': '# R\n' + plain(1500),
                'Threads.md': '## Active Threads\n```md\n### Example\n```\n' + titles}),
            'an archive pointer': (4323, {
                'Core.md': core, 'Kurallar.md': rules, 'Threads.md': topic + 'x' * 5000 + '\n',
                'Last-Session.md': CARD + 'Done.\n\n## Previous\nArchive: [[old.md]]\n'}),
            'a pin longer than the floor': (4311, {
                'Core.md': pin(300) + plain(700), 'Kurallar.md': rules, 'Threads.md': topic + 'x' * 5000 + '\n'}),
            'a pin shorter than the pointer': (1011, {
                'Core.md': pin(31) + plain(1000), 'Kurallar.md': '# R\n' + '- RULE keep this step in every job.\n' * 15,
                'Last-Session.md': CARD + plain(34) + '\n\n' + own, 'Threads.md': topic + 'x' * 5000 + '\n'}),
        }
        for name, (middle, files) in reviewed.items():
            store = self.store(files)
            for harness, budget in product(CLIENTS, range(max(1000, middle - 90), middle + 91, 30)):
                with self.subTest(name, harness=harness, budget=budget):
                    self.pair(store, harness, budget, 'compact')

    def test_the_sessions_own_card_and_the_pins_stay_after_a_compaction(self):
        # The own card in the opening lets the hook drop its copy (#1409); cutting the card brought the
        # copy back, and the smaller second render lost the pins.
        files = vault(2000, 1500, 0, 0, 0)
        files.pop('Journal.md')
        files['Threads.md'] = ('## Active Threads\n### Konu\n**Durum:** ' + 'sürüyor ' * 300
                               + '\n**Sonraki adım:** ' + 'yaz ' * 400 + '\n')
        files['Core.md'] += '- PIN_ITEM: ' + 'bu maddeyi koru ' * 26 + '<!-- beyin:pin -->\n'
        files['Last-Session.md'] = lines(CARD, '- Yapılan iş {i}.\n', 100) + '\n' + lines(
            '## 2026-12-19 10:00 · eski ' + OWN + '\n', '- Kendi işim {i}.\n', 500)
        store = self.store(files)
        # The band where the own card just fits is a few characters wide.
        for harness, budget in product(CLIENTS, range(4900, 5061, 5)):
            with self.subTest(harness=harness, budget=budget):
                self.pair(store, harness, budget, 'compact')

    def test_the_text_never_outgrows_the_budget_beside_a_receipt(self):
        # The topics render shorter than their share and the receipt fills that room.
        files = dict(vault(2000, 1500, 0, 0, 0), **{
            'Threads.md': '## Active Threads\n### A\nNext: ' + 'x' * 4993 + '\n### B\nNext: y\n### C\nNext: z\n'})
        files.pop('Last-Session.md')
        store = self.store(files)
        for harness, budget in product(CLIENTS, range(2600, 4600, 200)):
            with self.subTest(harness=harness, budget=budget):
                self.pair(store, harness, budget, receipt=RECEIPT)

    def test_short_topics_give_nothing_and_a_pointer_takes_nothing(self):
        # Clipped, the one short step ended in a cut marker with no line break before the receipt.
        files = vault(1000, 950, 220, 1, 0)
        files.pop('Journal.md')
        files.update({'Last-Session.md': files['Last-Session.md'].replace('· 12345678', OWN),
                      'Threads.md': '- **Sonraki adım:** ara.\n'})
        store = self.store(files)
        for harness in CLIENTS:
            pointers = 0
            for budget in range(1400, 1600, 10):
                with self.subTest(harness=harness, budget=budget):
                    before, after = self.pair(store, harness, budget, receipt=RECEIPT)
                    self.assertEqual(after['Threads.md'], before['Threads.md'])
                    if after['Core.md'].startswith('[omitted'):
                        pointers += 1
                        self.assertEqual(after, before)
            self.assertTrue(pointers)


if __name__ == '__main__':
    unittest.main()
