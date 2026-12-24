"""The identity that opens keeps its floor beside a core that fills the budget (#1239, #1288, #1318).

Rules, the newest handoff card and the topic overview used to take the whole opening, so Core.md
opened as a read marker exactly where the complete rules started to fit. The vaults below have the
sizes measured in the three issues; the text is synthetic. A share of 0 turns that floor off: the
opening of 3.31.0.
"""
from collections import Counter
import hashlib
import io
from itertools import product
import json
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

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
        headed = 0
        for budget in (6000, 7000, 8000):
            with self.subTest(budget=budget):
                _, before, _ = self.opening(plain, budget)
                _, after, now = self.opening(pinned, budget)
                self.assertTrue(after['Core.md'].startswith(PIN), after['Core.md'][:80])
                headed += after['Core.md'].startswith(PIN + '# Kimlik\n')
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
        companion.save_context(store.state_dir, budget)
        output, path, render = io.StringIO(), [], companion.context
        argv = ['hook', '--vault', str(store.vault_root), '--state', str(store.state_dir), '--harness', harness]
        payload = dict(hook_event_name='SessionStart', session_id=SESSION, source=source)

        def context(*args, **kwargs):
            path.append(args[1])
            return render(*args, **kwargs)

        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), patch.object(hook, 'HOOK_BUDGET', 600), \
                patch.object(hook, 'receipt_context', return_value=receipt), \
                patch.object(companion, 'context', context), patch.object(companion, 'IDENTITY_TOPIC_SHARE', share), \
                patch.object(companion, 'receipt_header', return_value=HEADER), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
            hook.main()
        return json.loads(output.getvalue())['hookSpecificOutput']['additionalContext'], path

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
        for (kind, (line, plain)), rules in product(KINDS.items(), (4000, 5200)):
            files = {name: body.translate(plain) for name, body in CROWDED['#1239, short identity'].items()}
            files.update({
                'Core.md': lines('# K\n', line, 3000),
                'Kurallar.md': lines('# Kurallar\n', '- RULE_{i}: bu adımı her işte koru.\n'.translate(plain), rules),
                'Last-Session.md': lines(CARD.translate(plain), '- Yapılan iş {i}.\n'.translate(plain), 1900)})
            store = self.store(files)
            for harness, budget in product(CLIENTS, (2000, 5000, 8000, 9000, 9500)):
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
        for number in range(int(os.environ.get('BEYIN_FLOOR_VAULTS', '40'))):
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
            for harness, budget in product(CLIENTS, range(max(1000, middle - 90), middle + 91, 15)):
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
        for harness, budget in product(CLIENTS, range(2600, 4600, 100)):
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
            for budget in range(1400, 1600, 5):
                with self.subTest(harness=harness, budget=budget):
                    before, after = self.pair(store, harness, budget, receipt=RECEIPT)
                    self.assertEqual(after['Threads.md'], before['Threads.md'])
                    if after['Core.md'].startswith('[omitted'):
                        pointers += 1
                        self.assertEqual(after, before)
            self.assertTrue(pointers)


if __name__ == '__main__':
    unittest.main()
