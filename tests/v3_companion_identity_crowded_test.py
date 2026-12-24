"""The identity that opens keeps its floor beside a core that fills the budget (#1239, #1288, #1318).

Rules, the newest handoff card and the topic overview used to take the whole opening, so Core.md
opened as a read marker exactly where the complete rules started to fit. The vaults below have the
sizes measured in the three issues; the text is synthetic. A share of 0 turns that floor off: the
opening of 3.31.0.
"""
import hashlib
import io
from itertools import product
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, without_hook_clock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook

DIRECTORY = 'Companion'
BUDGETS = range(2000, 9501, 500)  # economical is 2,000, the default 5,000, Claude Code's ceiling 9,500
PIN = '- PIN_NAME: Kullanıcının adı Deniz, "sen" diye konuş. <!-- beyin:pin -->\n'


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


class CrowdedOpeningTest(VaultTest):
    def setUp(self):
        frozen = patch.object(companion, 'receipt_header', return_value=companion.receipt_header('0' * 24))
        frozen.start()
        self.addCleanup(frozen.stop)

    def opening(self, store, budget, share=None, harness='claude'):
        report = {}
        with patch.object(companion, 'IDENTITY_TOPIC_SHARE',
                          companion.IDENTITY_TOPIC_SHARE if share is None else share):
            text = companion.context(store, budget, '0' * 24, harness, report=report)
        self.assertLessEqual(len(text), budget)
        parts = re.split(r'\n\[' + DIRECTORY + r'/([^\]\n]+)\]\n', text)
        return text, dict(zip(parts[1::2], parts[2::2])), report['files']

    def test_identity_never_drops_out_and_only_the_overview_pays(self):
        for name, files in CROWDED.items():
            store = self.store(files)
            paid = 0
            for harness in ('claude', 'hermes'):  # Codex re-renders on bytes: HookOpeningTest
                for budget in BUDGETS:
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
            for budget in range(1000, 12001, 250):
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
        files = CROWDED['#1318, 28 topics']
        plain = self.store(files)
        pinned = self.store(dict(files, **{'Core.md': files['Core.md'] + PIN}))
        for budget in (6000, 7000, 8000):
            with self.subTest(budget=budget):
                _, before, then = self.opening(plain, budget)
                _, after, now = self.opening(pinned, budget)
                self.assertTrue(after['Core.md'].startswith(PIN + '# Kimlik\n'), after['Core.md'][:80])
                self.assertNotIn('pinned_omitted', now['Core.md'])
                self.assertGreaterEqual(now['Core.md']['share'], then['Core.md']['share'])
                self.assertLessEqual(now['Core.md']['share'], int(budget * companion.FLOORS['Core.md']))
                self.assertEqual(after['Kurallar.md'], before['Kurallar.md'])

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


class HookOpeningTest(VaultTest):
    """The delivered SessionStart text, re-render and client guard included. The floor may never cost
    a rule, the newest card or the client's limit, whatever a character weighs there."""

    def delivered(self, store, harness, budget, share):
        companion.save_context(store.state_dir, budget)
        output = io.StringIO()
        argv = ['hook', '--vault', str(store.vault_root), '--state', str(store.state_dir), '--harness', harness]
        payload = dict(hook_event_name='SessionStart', session_id=SESSION)
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), patch.object(hook, 'HOOK_BUDGET', 60), \
                patch.object(companion, 'IDENTITY_TOPIC_SHARE', share), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
            hook.main()
        text = without_hook_clock(json.loads(output.getvalue())['hookSpecificOutput']['additionalContext'])
        self.assertLessEqual(companion.client_size(harness, text) or 0, 10000)
        self.assertLessEqual(len(text), budget)
        parts = re.split(r'\n\[' + DIRECTORY + r'/([^\]\n]+)\]\n', text)
        return dict(zip(parts[1::2], parts[2::2]))

    def test_the_floor_never_costs_a_rule_or_the_newest_card_in_any_client(self):
        lifted = set()
        # Long rules and one long card: near Codex's limit they are the first to go when the text is redrawn.
        for (kind, (line, plain)), rules in product(KINDS.items(), (4000, 5200)):
            files = {name: body.translate(plain) for name, body in CROWDED['#1239, short identity'].items()}
            files.update({
                'Core.md': lines('# K\n', line, 3000),
                'Kurallar.md': lines('# Kurallar\n', '- RULE_{i}: bu adımı her işte koru.\n'.translate(plain), rules),
                'Last-Session.md': lines(CARD.translate(plain), '- Yapılan iş {i}.\n'.translate(plain), 1900)
                + 'NEWEST_CARD_END\n'})
            store = self.store(files)
            for harness, budget in product(('claude', 'codex', 'hermes'), (2000, 5000, 8000, 9000, 9500)):
                with self.subTest(kind=kind, rules=rules, harness=harness, budget=budget):
                    before = self.delivered(store, harness, budget, 0)
                    after = self.delivered(store, harness, budget, companion.IDENTITY_TOPIC_SHARE)
                    self.assertEqual(after['Kurallar.md'], before['Kurallar.md'])
                    self.assertEqual('NEWEST_CARD_END' in after['Last-Session.md'],
                                     'NEWEST_CARD_END' in before['Last-Session.md'])
                    self.assertTrue(after['Core.md'].startswith('# K\n'), after['Core.md'][:60])
                    if len(after['Core.md']) > len(before['Core.md']):
                        lifted.add((kind, harness))
        self.assertEqual(lifted, set(product(KINDS, ('claude', 'codex', 'hermes'))))

    def test_older_cards_pay_before_the_topics_but_never_this_sessions_own(self):
        files = vault(2769, 3241, 1300, 28, 270)
        files['Last-Session.md'] = lines(CARD, '- Yapılan iş {i}.\n', 300) + 'NEWEST_CARD_END\n\n' + lines(
            '## 2026-12-19 10:00 · eski · 12345678\n', '- Eski iş {i}.\n', 1500)
        own = dict(files, **{'Last-Session.md': files['Last-Session.md'].replace('· 12345678', OWN)})
        paid = 0
        for older, harness in product((True, False), ('claude', 'codex', 'hermes')):
            store = self.store(files if older else own)
            for budget in range(5000, 9501, 500):
                with self.subTest(older=older, harness=harness, budget=budget):
                    before = self.delivered(store, harness, budget, 0)
                    after = self.delivered(store, harness, budget, companion.IDENTITY_TOPIC_SHARE)
                    self.assertIn('NEWEST_CARD_END', after['Last-Session.md'])
                    # Nobody else pays, up to the few characters an omission pointer had saved.
                    if not older:
                        self.assertGreaterEqual(len(after['Last-Session.md']) + 5, len(before['Last-Session.md']))
                    elif 'Eski iş' in after['Last-Session.md']:
                        self.assertGreaterEqual(len(after['Threads.md']) + 5, len(before['Threads.md']))
                        paid += len(after['Core.md']) > len(before['Core.md'])
        self.assertTrue(paid, 'older cards alone cover the floor somewhere')

    def test_an_identity_that_stays_a_pointer_takes_nothing_from_the_topics(self):
        # One short next step beside rules that just fit: what it could give still leaves only the
        # pointer. The older card is this session's own, so it does not pay (#1409).
        files = vault(1000, 950, 220, 1, 0)
        files.update({'Last-Session.md': files['Last-Session.md'].replace('· 12345678', OWN),
                      'Threads.md': '- **Sonraki adım:** laboratuvarı ara.\n'})
        store = self.store(files)
        low, high = 1000, 5000  # the smallest budget that shows every rule
        while low < high:
            budget = (low + high) // 2
            low, high = ((low, budget) if self.delivered(store, 'claude', budget, 0)['Kurallar.md'] == files['Kurallar.md']
                         else (budget + 1, high))
        for harness in ('claude', 'codex', 'hermes'):
            pointers = 0
            for budget in range(low, low + 30):
                with self.subTest(harness=harness, budget=budget):
                    before = self.delivered(store, harness, budget, 0)
                    after = self.delivered(store, harness, budget, companion.IDENTITY_TOPIC_SHARE)
                    if after['Core.md'].startswith('[omitted'):
                        pointers += 1
                        self.assertEqual(after, before)
            self.assertTrue(pointers)


if __name__ == '__main__':
    unittest.main()
