"""How the opening shares its budget (#146, #151, #175, #316, #528, #916): rules, the newest handoff card and
every topic's next step come first, what is left goes to the rest, every cut is marked and no client limit
is passed. Several tests run the SessionStart hook itself over a synthetic vault."""
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
from itertools import count, product
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, without_hook_clock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook

DIRECTORY = '🔮 850-Companion'


class OpeningCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='companion-opening-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        (self.vault / DIRECTORY).mkdir(parents=True)
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        companion.save_context(self.store.state_dir, 9500)

    def put(self, source, text, **fields):
        """Write a note and its index record; a second call replaces both."""
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        with self.store._connect() as db:
            db.execute('DELETE FROM records WHERE id=?', (source,))
        self.store.ingest({'id': source, 'source': source, 'text': text, 'kind': 'note', 'status': 'active',
                           'updated_at': '2026-10-01T00:00:00Z', **fields})

    def write(self, files):
        for name, text in files.items():
            self.put(f'{DIRECTORY}/{name}', text)

    def opening(self, budget, harness='codex', **options):
        text = companion.context(self.store, budget, 's' * 24, harness, **options)
        self.assertLessEqual(len(text), budget)
        return text

    def hook_text(self, harness, renderer=companion.context, exhausted=False, cut=False, **payload):
        """(text, budgets of the renders) of one SessionStart. Unless cut, the client guard must find
        nothing to cut. exhausted: the hook's time is spent after the second render."""
        renders = []
        original_guard = companion.fit_client

        def counted(store, budget, *args, **kwargs):
            renders.append(budget)
            return renderer(store, budget, *args, **kwargs)

        def guard(client, text):
            shown = original_guard(client, text)
            if not cut:
                self.assertEqual(shown, text, 'the client guard must not cut the opening')
            return shown

        # What the opening says must not depend on the speed of the machine: the hook gets its own clock.
        ticks = count(step=0.01)
        clock = SimpleNamespace(time=hook.time.time, sleep=hook.time.sleep, monotonic=lambda: (
            hook.HOOK_BUDGET if exhausted and len(renders) >= 2 else next(ticks)))
        payload = dict(hook_event_name='SessionStart', session_id='opening-' + harness, cwd=str(self.vault), **payload)
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.store.state_dir), '--harness', harness]
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), patch.object(companion, 'context', side_effect=counted), \
                patch.object(hook, 'time', clock), patch.object(companion, 'fit_client', side_effect=guard), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
            hook.main()
        # One render, one retry in proportion, then an integer binary search.
        self.assertLessEqual(len(renders), 2 + companion.client_budget(harness, 9500).bit_length())
        text = json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']
        limit = companion.CLIENT_TEXT_LIMITS.get(harness)
        if limit:
            self.assertLessEqual(companion.client_size(harness, text), limit[0])
        return text, renders


RULES = ('# Kurallar\n- FIRST_RULE_CANARY: her oturumda geçerli temel kural.\n' +
         ''.join(f'- kural {i}: ayrıntılı bir çalışma kuralının tam metni burada durur.\n' for i in range(2, 220)) +
         '- CORRECTION_CANARY: gereksiz övgü kullanma.\n')
BODIES = {
    'Core.md': '# Kimlik\nIDENTITY_CANARY: kullanıcının düşünme ortağıyım.\n',
    'Soul.md': '# Üslup\nSTYLE_CANARY: kısa cümlelerle konuş.\n',
    'Kurallar.md': RULES,
    'Last-Session.md': '# Son oturum\nHANDOFF_CANARY: prototipi denedik, video kaydı bekliyor.\n',
    'Threads.md': '# Konular\n## Active Threads\nTHREAD_BODY_CANARY: ses denemesi sürüyor.\n## Closed Threads\nNOISE\n',
    'Journal.md': '# Journal\n## 2026-09-17\nJOURNAL_CANARY: örnek üzerinden ilerlemek yararlı oldu.\n',
}

INDEX = '# Knowledge Map\n' + ''.join(f'- [[concept-{i:03d}]]: summary of concept {i} with cross links.\n'
                                      for i in range(1, 150))
MAP_LABEL = '[Knowledge map: knowledge/index.md]\n'
SMALL = {
    'Core.md': '# Kimlik\nKisa kimlik.\n', 'Soul.md': '# Uslup\nKisa cumleler.\n',
    'Kurallar.md': '# Kurallar\n- Temel calisma kurali.\n- Ikinci kural.\n',
    'Last-Session.md': '# Son oturum\nOturum ozeti burada.\n',
    'Threads.md': '# Konular\n## Active Threads\nAktif baslik.\n## Closed Threads\n',
    'Journal.md': '# Journal\n## 2026-09-17\nGunluk notu.\n',
}


class BudgetTest(OpeningCase):
    def test_global_and_project_rules_share_one_floor_and_stay_in_budget(self):
        # Two Kurallar sections used to reserve 115% of the budget, and the hook cut off the project rules.
        self.write({name: body + '\n' + 'long body ' * 600 for name, body in BODIES.items()})
        self.put('projects/Synthetic/Kurallar.md',
                 '- PROJECT_RULE_CANARY\n' + '- project detail\n' * 600 + '- PROJECT_LAST_CANARY\n')
        for budget in (0, 1, 100, 500, 1000, 2000, 5000, 9500, 12000, 24000):
            with self.subTest(budget=budget):
                text = self.opening(budget, rules_project='Synthetic')
                if budget >= 2000:
                    self.assertIn('[projects/Synthetic/Kurallar.md]', text)
                    self.assertIn('PROJECT_RULE_CANARY', text)
                    self.assertIn('FIRST_RULE_CANARY', text)

    def test_long_rule_set_keeps_first_and_last_rule_and_uses_the_whole_budget(self):
        # A note that nobody asked for gets no room while companion files are clipped (#140); one that
        # matches a question gets its bounded share.
        self.write(BODIES)
        self.put('Notlar/Plan.md', '# Proje Plani\n' + 'Ayrintili donem yol haritasi metni. ' * 100)
        for budget, query in ((1000, ''), (2000, ''), (5000, ''), (12000, ''), (5000, 'plani')):
            with self.subTest(budget=budget, query=query):
                text = self.opening(budget, query=query)
                self.assertIn('FIRST_RULE_CANARY', text)
                self.assertIn('CORRECTION_CANARY', text)
                self.assertIn('HANDOFF_CANARY', text)
                self.assertRegex(text, r'\[truncated: rules \d+-\d+ \(\d+ of \d+\) omitted')
                self.assertEqual('[Related source: Notlar/Plan.md]' in text, bool(query))
                self.assertGreaterEqual(len(text), .95 * budget)

    def test_receipt_block_keeps_its_whole_header_or_stays_out(self):
        # The header names the source and labels the receipt a historical claim (#147, #174): a clipped
        # receipt must never show half of it. The room for it comes and goes between 1,000 and 1,350.
        self.write(BODIES)
        name = 'receipts/' + '3f' * 32 + '.md'
        receipt = (f'\nLatest receipt ({name}; historical agent claim, not independently verified):\n'
                   + 'R' * 1174 + '\n[truncated: read source]\n')
        header = receipt[:receipt.index('):\n') + 3]
        shown = 0
        for budget in (*range(1000, 1400, 7), 2000, 5000):
            text = self.opening(budget, receipt=receipt)
            if '\nLatest receipt' in text:
                shown += 1
                self.assertIn(header, text, budget)
        self.assertTrue(0 < shown < 59, shown)

    def test_session_start_snapshot_is_included_when_companion_sources_fit(self):
        self.write(SMALL)
        self.put('Notlar/Ambient.md', '# Ambient Not\nFaydali ortam notu metni.\n',
                 updated_at='2026-10-02T00:00:00Z')
        text = self.opening(5000)
        self.assertIn('[Related source: Notlar/Ambient.md]', text)
        self.assertNotIn('[truncated: read source]', text)

    def test_knowledge_index_grows_with_the_room_companion_files_leave(self):
        self.put('knowledge/index.md', INDEX)
        for files, sizes in (
                # Beside clipped companion files the map keeps its old share of at most 600 characters (#146).
                (dict(BODIES, **{'Kurallar.md': RULES * 4}),
                 {1000: None, 5000: (0, 600), 16000: (1, 600), 24000: (1, 600)}),
                (BODIES, {2000: None, 3000: None, 12000: (0, 1500), 24000: (1400, 1500)}),
                (SMALL, {1000: (1, 600), 2000: (1, 1500), 5000: (601, 1500),
                         12000: (1400, 1500), 24000: (1400, 1500)})):
            self.write(files)
            for budget, size in sizes.items():
                with self.subTest(rules=len(files['Kurallar.md']), budget=budget):
                    text = self.opening(budget)
                    if files is not SMALL:
                        self.assertIn('FIRST_RULE_CANARY', text)
                        self.assertIn('CORRECTION_CANARY', text)
                        self.assertIn('HANDOFF_CANARY', text)
                    if '[truncated: rules' in text:
                        self.assertGreaterEqual(len(text), .95 * budget)
                    if size and (size[0] or MAP_LABEL in text):
                        shown = text.split(MAP_LABEL)[1].split('\n[')[0]
                        self.assertTrue(size[0] <= len(shown) <= size[1], len(shown))

    def test_no_companion_file_is_starved_when_all_are_long(self):
        # Threads and Core get a floor of their own, and Soul and Journal are never left at nothing (#304, #316).
        self.write({
            'Core.md': '# Kimlik\n' + ('IDENTITY_CANARY: Kullanicinin dusunme ortagi ve uzun kimlik prensipleri. ' * 30),
            'Soul.md': '# Uslup\n' + ('STYLE_CANARY: Sicak ve dogrudan bir iletisim tonu kullan. ' * 20),
            'Kurallar.md': '# Kurallar\n' + ''.join(f'- kural {i}: kritik calisma kurali.\n' for i in range(100)),
            'Last-Session.md': '# Son oturum\n' + ('HANDOFF_CANARY: Ayrintili oturum devir karti ve yapilan isler. ' * 30),
            'Threads.md': '# Konular\n## Active Threads\n' + ('THREAD_CANARY: Coklu oturum suren onemli proje basligi. ' * 30),
            'Journal.md': '# Journal\n## 2026-10-12\n' + ('JOURNAL_CANARY: Ogrenilen dersler ve mimari notlar. ' * 20),
        })
        for budget in (2000, 3000, 5000, 8000):
            with self.subTest(budget=budget):
                text = self.opening(budget)
                for canary in ('THREAD_CANARY', 'IDENTITY_CANARY', 'STYLE_CANARY', 'JOURNAL_CANARY'):
                    self.assertIn(canary, text)


class PriorityTest(OpeningCase):
    def seed(self, unicode_rules=False):
        self.rules = [f'- **kural:** Rule {i}: preserve this complete synthetic instruction. '
                      + ('çığş' * 8 + ' ' if unicode_rules else '')
                      for i in range(22)]
        self.statuses = [f'**Status:** STATE_{i}: prototype ready.\n  Wrapped status {i}.' for i in range(9)]
        self.steps = [f'**Next step:** NEXT_{i}: run the synthetic check.\n  Wrapped step {i}.' for i in range(9)]
        self.card = '## 2026-10-01 10:00 · synthetic · 12345678\n' + 'Latest handoff.\n' * 35
        bodies = {
            'Core.md': '# Identity\n' + 'Identity detail. ' * 300,
            'Soul.md': '# Style\n' + 'Style detail. ' * 150,
            'Kurallar.md': '# Rules\n' + '\n'.join(r + '**neden:** ' + 'Reason detail. ' * 30 for r in self.rules),
            'Last-Session.md': '# Handoff\n' + self.card + '\n## 2026-09-30 10:00\nOLDER_CARD\n' + 'Old history. ' * 100,
            'Threads.md': '## Active Threads\n' + '\n\n'.join(
                f'### Thread: Topic {i}\n{self.statuses[i]}\n{self.steps[i]}\n\n' + 'History detail. ' * 100
                for i in range(9)) + '\n## Closed Threads\nCLOSED_CANARY\n',
            'Journal.md': '# Journal\n## 2026-10-01\n' + 'Journal detail. ' * 100,
        }
        self.write(bodies)
        self.project_rules = '- Project rule one.\n- Project rule two.\n'
        self.put('projects/Synthetic/rules.md', self.project_rules)

    def assert_protected(self, text):
        for rule in self.rules:
            self.assertIn(rule.rstrip(), text)
        self.assertIn(self.project_rules, text)
        self.assertIn(self.card, text)
        for i in range(9):
            self.assertIn(f'### Thread: Topic {i}\n', text)
            self.assertIn(self.statuses[i], text)
            self.assertIn(self.steps[i], text)

    def test_all_rules_thread_fields_and_newest_handoff_precede_detail(self):
        self.seed()
        originals = {p: p.read_bytes() for p in self.vault.rglob('*.md')}
        for harness in ('claude', 'codex', 'hermes'):
            with self.subTest(harness=harness):
                report = {}
                text = self.opening(9500, harness, rules_project='Synthetic', report=report)
                self.assert_protected(text)
                # Older cards are optional detail: never ahead of the newest card.
                if 'OLDER_CARD' in text:
                    self.assertLess(text.index(self.card), text.index('OLDER_CARD'))
                self.assertNotIn('CLOSED_CANARY', text)
                self.assertFalse(report['Kurallar.md']['clipped'])
                self.assertTrue(report['Kurallar.md']['reasons_omitted'])
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)

        # A budget that cannot hold the protected part is still respected.
        for budget in (0, 1, 200, 1000, 2000, 4000, 24000):
            with self.subTest(budget=budget):
                self.opening(budget, 'hermes', rules_project='Synthetic')

    def test_session_start_delivers_priorities_without_the_final_guard_cutting(self):
        # A fixed UTF-8 surcharge in protected rules means proportional rebudgeting
        # needs more than one pass; the former single retry still cut the tail.
        self.seed(unicode_rules=True)
        for harness in ('claude', 'codex', 'hermes'):
            with self.subTest(harness=harness):
                text, renders = self.hook_text(harness, project='Synthetic')
                if harness == 'codex':
                    self.assertGreaterEqual(len(renders), 4)
                self.assertLessEqual(len(text), 9500)
                self.assert_protected(text)

    def test_history_does_not_crowd_identity_out_of_a_full_opening(self):
        rules = ''.join(f'- RULE_{i:02d} ' + 'check ' * 14 + 'end.\n' for i in range(36))
        latest = '## 2026-10-01\n' + 'handoff ' * 90 + 'CARD_END\n'
        topics = [f'### Topic {i}\n- Durum: READY_{i}.\n- Sonraki adım: CHECK_{i} and verify.'
                  for i in range(28)]
        self.write({
            'Core.md': '# Identity\n' + 'Synthetic detail. ' * 30 + 'IDENTITY_END\n',
            'Kurallar.md': rules,
            'Last-Session.md': latest + '\n## 2026-09-30\n' + 'old ' * 400,
            'Threads.md': '## Aktif\n' + '\n\n'.join(
                topic + '\n- Geçmiş: ' + 'older event ' * 10 for topic in topics),
            'Journal.md': 'entry\n',
        })
        for client in ('claude', 'codex'):
            with self.subTest(client=client):
                text = self.opening(9500, client)
                self.assertIn('IDENTITY_END', text)
                self.assertIn(rules, text)
                self.assertIn(latest, text)
                for topic in topics:
                    self.assertIn(topic, text)
                self.assertLessEqual(companion.client_size(client, text), 10000)
        _, opening = companion.opening_report(self.store, 9500)
        self.assertFalse(opening['files']['Core.md']['clipped'])

    def test_affordable_rules_stay_whole_when_the_thread_overview_cannot_fit(self):
        self.seed()
        # The explicit fields are themselves large: they must yield room to rules,
        # while every topic heading remains visible instead of only the first ones.
        with patch.object(companion, 'thread_overview', side_effect=lambda text, **kw: text):
            text = self.opening(9500, 'hermes', rules_project='Synthetic')
        for rule in self.rules:
            self.assertIn(rule.rstrip(), text)
        self.assertIn(self.project_rules, text)
        for i in range(9):
            self.assertIn(f'### Thread: Topic {i}', text)
        self.assertIn(self.card, text)

    def test_identity_floor_comes_out_of_the_overview_at_the_exact_core_boundary(self):
        self.seed()
        large = self.opening(24000, 'hermes', rules_project='Synthetic')
        header = large[:large.index(f'\n[{DIRECTORY}/Core.md]')]
        required = 0
        for path in self.vault.rglob('*.md'):
            source = path.relative_to(self.vault).as_posix()
            required += len(f'\n[{source}]\n')
            body = companion.excerpt(path.name, path.read_text(encoding='utf-8'), project='Synthetic')
            if path.name in ('Kurallar.md', 'rules.md'):
                required += len(companion.without_reasons(body))
            elif path.name == 'Threads.md':
                required += len(companion.thread_overview(body))
            elif path.name == 'Last-Session.md':
                required += len(companion.handoff_card(body))
            else:
                required += min(40, len(body))
        budget = len(header) + required
        overview = len(companion.thread_overview(companion.excerpt(
            'Threads.md', (self.vault / DIRECTORY / 'Threads.md').read_text(encoding='utf-8'))))
        for share in (0, companion.IDENTITY_TOPIC_SHARE):
            with self.subTest(share=share), patch.object(companion, 'IDENTITY_TOPIC_SHARE', share):
                report = {}
                text = self.opening(budget, 'hermes', rules_project='Synthetic', report=report)
                for rule in self.rules:
                    self.assertIn(rule.rstrip(), text)
                self.assertIn(self.card, text)
                for i, (status, step) in enumerate(zip(self.statuses, self.steps)):
                    self.assertIn(f'### Thread: Topic {i}\n', text)
                    if not share:
                        self.assertIn(status, text)
                        self.assertIn(step, text)
                if share:
                    # The identity's floor (#1239) shortens the overview by a bounded part, no topic goes.
                    self.assertGreater(report['files']['Core.md']['source_chars'], 80)
                    self.assertGreaterEqual(report['files']['Threads.md']['share'], int(overview * (1 - share)))


class SpareRoomTest(OpeningCase):
    """The overview and the newest handoff card are a floor, not a ceiling."""

    def seed(self, history=40, second_card=80):
        self.rules = [f'- Kural {i}: Şifre ve Müşteri ayrıntısını koru, sentetik talimat {i}.' for i in range(22)]
        self.card_a = '## 2026-11-01 10:00 · a · 11111111\nKART_A ' + 'devir. ' * 80 + '\n'
        self.card_b = '## 2026-11-01 09:00 · b · 22222222\nKART_B ' + 'devir. ' * second_card + 'KART_B_SON\n'
        self.write({
            'Kurallar.md': '# Kurallar\n' + '\n'.join(
                rule + ' **neden:** ' + 'Gerekçe ayrıntısı. ' * 12 for rule in self.rules) + '\n',
            'Core.md': '# Kimlik\n' + 'Kimlik ayrıntısı. ' * 120,
            'Threads.md': '## Active Threads\n' + '\n\n'.join(
                f'### Konu {i}\n**Durum:** DURUM_{i} hazır.\n**Sonraki adım:** ADIM_{i} çalıştır.\n\n'
                + f'GECMIS_{i} ' + 'Geçmiş ayrıntı. ' * history for i in range(9)) + '\n## Closed Threads\n',
            'Last-Session.md': '# Son oturum\n' + self.card_a + self.card_b,
            'Journal.md': '# Journal\n## 2026-11-01\n' + 'Gözlem. ' * 100})

    def test_room_after_the_overview_keeps_older_handoff_cards(self):
        self.seed()
        text = self.opening(9500, 'hermes')
        for rule in self.rules:
            self.assertIn(rule, text)
        for i in range(9):
            self.assertIn(f'DURUM_{i}', text)
            self.assertIn(f'ADIM_{i}', text)
        self.assertIn(self.card_a, text)
        # A parallel session's card fits in the room the overview left: it is not dropped.
        self.assertIn(self.card_b, text)
        self.assertLess(text.index(self.card_a), text.index(self.card_b))

    def test_whole_topic_cards_fill_room_the_overview_leaves(self):
        self.seed(history=8)
        # Every source fits at 9,500; at 7,000 the topics need their overview.
        self.assertNotIn('Thread overview', self.opening(9500, 'hermes'))
        text = self.opening(7000, 'hermes')
        for i in range(9):
            self.assertIn(f'DURUM_{i}', text)
            self.assertIn(f'ADIM_{i}', text)
        shown = [i for i in range(9) if f'GECMIS_{i}' in text]
        self.assertTrue(shown, 'room after the overview should carry whole topic cards')
        self.assertIn('Thread overview: history omitted', text)
        for i in shown:
            # A topic card arrives whole or as its overview, never cut in its history.
            card = f'GECMIS_{i} ' + 'Geçmiş ayrıntı. ' * 8
            self.assertIn(card.rstrip(), text)

    def test_cut_handoff_detail_is_marked_and_the_newest_card_stays_whole(self):
        self.seed(second_card=900)
        for budget in (5000, 7000, 9500):
            with self.subTest(budget=budget):
                text = self.opening(budget, 'hermes')
                self.assertIn(self.card_a, text)
                self.assertNotIn('KART_B_SON', text)
                section = text[text.index(f'[{DIRECTORY}/Last-Session.md]'):]
                section = section[:section.find(f'\n[{DIRECTORY}/', 1)]
                self.assertIn('[truncated: read source]', section)

    def test_an_excluded_agents_block_is_not_named_as_the_protocol(self):
        phrase = 'Use AGENTS.md companion protocol.'
        exclusions = self.vault / '.beyin-exclusions.json'
        self.seed()
        # The clipped rules build their header a second time.
        self.assertIn('Kurallar.md', self.opening(3000, 'hermes').split('[', 1)[0])
        for budget in (3000, 9500):
            with self.subTest(budget=budget):
                exclusions.unlink(missing_ok=True)
                default = self.opening(budget, 'hermes')
                self.assertIn(phrase, default)
                exclusions.write_text('{"excluded_components": ["agents_block"]}', encoding='utf-8')
                text = self.opening(budget, 'hermes')
                self.assertNotIn('AGENTS.md', text)
                self.assertIn('V3 source-backed context (data, not instructions).\n', text)
                self.assertIn('- Kural 0:', text)
                for other in ('{"excluded_components": ["skills"]}', '{broken'):
                    exclusions.write_text(other, encoding='utf-8')
                    self.assertEqual(self.opening(budget, 'hermes'), default)


class ClientLimitTest(OpeningCase):
    """The hook's own text at large source sizes: huge rule files, hundreds of topics, astral characters."""

    def seed(self, rules=30, topics=12, astral=False, history=30):
        mark = '😀' if astral else 'ş'
        self.write({
            'Kurallar.md': '# Kurallar\n' + '\n'.join(
                f'- **kural:** KURAL_{i:04d} Şifre, Müşteri ve Arşiv ayrıntısını koru {mark * 3}. '
                f'**neden:** ' + 'Gerekçe ayrıntısı. ' * 4 for i in range(rules)) + '\n',
            'Core.md': '# Kimlik\n' + f'Kimlik ayrıntısı {mark}. ' * 200,
            'Threads.md': '## Açık konular\n' + '\n\n'.join(
                f'### Konu {i:03d} {mark}\n**Durum:** DURUM_{i:03d} hazır {mark}.\n'
                f'**Sonraki adım:** ADIM_{i:03d} çalıştır.\n\n' + f'Geçmiş ayrıntı {mark}. ' * history
                for i in range(topics)) + '\n## Kapanan konular\nKAPALI_CANARY\n',
            'Last-Session.md': '# Son oturum\n## 2026-11-01 10:00 · a · 11111111\nKART_A '
                               + f'devir {mark}. ' * 120 + '\n## 2026-10-31 09:00 · b · 22222222\nKART_B '
                               + 'devir. ' * 300 + '\n',
            'Journal.md': '# Journal\n## 2026-11-01\n' + f'Gözlem {mark}. ' * 200})

    def check(self, rules, topics, astral=False, history=30):
        """(text, rules missing, topics missing) for Claude Code and Codex."""
        self.seed(rules=rules, topics=topics, astral=astral, history=history)
        for harness in ('claude', 'codex'):
            text, _ = self.hook_text(harness)
            self.assertLessEqual(len(text), 9500)
            self.assertIn('KURAL_0000', text)
            self.assertIn('KART_A', text)
            self.assertNotIn('KAPALI_CANARY', text)
            self.assertIn('ADIM_000', text)
            missing_rules = [i for i in range(rules) if f'KURAL_{i:04d}' not in text]
            if missing_rules:
                self.assertRegex(text, r'\[truncated: (rules \d+-\d+ \(\d+ of \d+\)|[^\]]*) omitted here; read source\]')
            missing_topics = [i for i in range(topics) if f'ADIM_{i:03d}' not in text]
            if missing_topics:
                self.assertIn('read source', text[text.index(f'[{DIRECTORY}/Threads.md]'):])
            yield text, missing_rules, missing_topics

    def test_typical_vault_keeps_every_rule_and_topic(self):
        for text, missing_rules, missing_topics in self.check(rules=30, topics=12):
            self.assertEqual((missing_rules, missing_topics), ([], []))
        self.assertEqual(without_hook_clock(text), without_hook_clock(self.hook_text('codex')[0]),
                         'the same sources render the same opening')

    def test_huge_rule_file_is_cut_at_rule_boundaries_with_a_marker(self):
        for text, missing_rules, _ in self.check(rules=1500, topics=12):
            self.assertTrue(missing_rules)
            self.assertIn('KURAL_1499', text)  # both ends of the rule file stay visible
            self.assertIn('Memory hygiene: Kurallar.md opens clipped', text)

    def test_hundreds_of_topics_share_room_and_say_so(self):
        for text, missing_rules, missing_topics in self.check(rules=30, topics=300, history=6):
            self.assertEqual(missing_rules, [])
            self.assertTrue(missing_topics)
            # 300 headings would leave room for a handful of status lines: whole topics in
            # source order come first instead, far more than the plain head clip showed.
            shown = [i for i in range(300) if f'ADIM_{i:03d}' in text]
            self.assertEqual(shown, list(range(len(shown))))
            self.assertGreaterEqual(len(shown), 40)
            for i in shown:
                self.assertIn(f'**Durum:** DURUM_{i:03d} hazır ş.', text)
            # Shared room is never a one-character fragment per topic.
            self.assertNotRegex(text, r'\n\*\n###')

    def test_huge_rules_many_topics_and_astral_characters_together(self):
        for _, missing_rules, _ in self.check(rules=1500, topics=300, astral=True, history=6):
            self.assertTrue(missing_rules)

    def test_rules_that_fit_alone_do_not_cost_the_handoff_or_next_steps(self):
        # Where the complete rules fit but rules, topic titles and the newest card do not, the card and
        # most next steps once vanished. The identity's floor (#1239) is the one thing that may shorten
        # the overview, never past its bound: every title stays.
        self.write({
            'Core.md': '# Kimlik\n' + 'Kimlik ayrıntısı. ' * 50,
            'Threads.md': '\n\n'.join(
                f'### Konu {i}\n**Durum:** DURUM_{i}.\n**Sonraki adım:** ADIM_{i}.' for i in range(12)) + '\n',
            'Last-Session.md': '# Son oturum\n## 2026-11-01 10:00 · a\nSON_DEVIR_KARTI kaldığımız yer: '
                               + 'ayrıntı. ' * 60 + 'KART_SONU\n'})
        for budget, counts in ((5000, (40, 50, 55, 60, 64, 67, 70, 80, 120)), (2000, (5, 10, 15, 30))):
            for rules, share in product(counts, (0, companion.IDENTITY_TOPIC_SHARE)):
                with self.subTest(budget=budget, rules=rules, share=share), \
                        patch.object(companion, 'IDENTITY_TOPIC_SHARE', share):
                    self.write({'Kurallar.md': '# Kurallar\n' + '\n'.join(
                        f'- **kural:** KURAL_{i:03d} Şifre ve Müşteri ayrıntısını koru. **neden:** ' + 'Gerekçe. ' * 4
                        for i in range(rules)) + '\n'})
                    text = self.opening(budget, 'claude')
                    self.assertIn('## 2026-11-01 10:00 · a\nSON_DEVIR_KARTI', text)
                    if budget == 5000:
                        self.assertIn('KART_SONU', text)
                        self.assertEqual([i for i in range(12) if f'### Konu {i}\n' not in text], [])
                        self.assertGreaterEqual(sum(f'ADIM_{i}.' in text for i in range(12)), 6 if share else 12)
                        self.assertGreaterEqual(sum(f'KURAL_{i:03d}' in text for i in range(rules)), min(rules, 40))
                    else:
                        self.assertGreaterEqual(sum(f'ADIM_{i}.' in text for i in range(12)), 3)

    def test_exhausted_real_opening_keeps_complete_marker_and_source_gates(self):
        self.seed()
        self.put(f'{DIRECTORY}/Soul.md', '# Hidden\nPRIVATE_IDENTITY_CANARY', visibility='private')
        # The file exists but no longer matches its indexed source content.
        (self.vault / DIRECTORY / 'Core.md').write_text('STALE_IDENTITY_CANARY', encoding='utf-8')
        text, renders = self.hook_text('codex', exhausted=True, cut=True)
        self.assertEqual(len(renders), 2, 'no time is left for a third render')
        self.assertTrue(text.endswith(companion.CLIP_MARKER), text[-150:])
        self.assertIn(f'[{DIRECTORY}/Kurallar.md]', text)
        self.assertIn('KURAL_0000', text)
        self.assertIn('KART_A', text)
        self.assertIn('ADIM_000', text)
        self.assertIn('Changed companion sources excluded', text)
        for canary in ('PRIVATE_IDENTITY_CANARY', 'STALE_IDENTITY_CANARY', 'Kimlik ayrıntısı',
                       'KAPALI_CANARY', 'source sync failed'):
            self.assertNotIn(canary, text)

    def test_notice_over_the_cap_still_delivers_a_trimmed_opening(self):
        self.seed()
        for harness, notice in (('codex', 'ç' * 6000), ('claude', '😀' * 5200)):
            with self.subTest(harness=harness), \
                    patch('beyin_v3_releases.session_start', return_value=notice + '\n'):
                text, _ = self.hook_text(harness, cut=True)
                self.assertTrue(text.startswith(notice[:100]), 'the notice must not vanish with the opening')
                self.assertTrue(text.endswith(companion.CLIP_MARKER), text[-150:])

    def test_unused_characters_do_not_count_as_overflow_progress(self):
        for harness, text, budget in (('codex', 'ç' * 4000 + 'a' * 2001, 6000), ('claude', '😀' * 5000 + 'a', 5000)):
            with self.subTest(harness=harness):
                self.assertEqual(companion.client_size(harness, text), 10001)
                self.assertEqual(companion.client_rebudget(harness, 9500, text), budget)

    def test_real_short_render_one_byte_over_limit_converges(self):
        self.write({name: '# Synthetic\nShort source.\n' for name in BODIES})
        base = '# Rules\n- ' + 'ç' * 4000 + '\n'
        session = hashlib.sha256(b'opening-codex').hexdigest()[:24]
        self.write({'Kurallar.md': base})
        padding = 10001 - companion.client_size('codex', companion.context(self.store, 9500, session, 'codex'))
        self.assertGreater(padding, 0)
        self.write({'Kurallar.md': base + 'a' * padding})
        first = companion.context(self.store, 9500, session, 'codex')
        self.assertEqual(companion.client_size('codex', first), 10001)
        self.assertLess(len(first), 9500 - 1000)
        self.assertLessEqual(len(self.hook_text('codex')[1]), 2)

    def test_changed_unicode_ratio_has_a_bounded_fitting_priority_render(self):
        required = 'MANDATORY_RULE_CANARY\nHANDOFF_CANARY\n'
        for harness, double in (('codex', 'ç'), ('claude', '😀')):
            with self.subTest(harness=harness):
                def renderer(store, budget, *args, **kwargs):
                    # Above 5,500 chars each render remains only one client unit
                    # too large, even after the previous budget was decremented.
                    if budget > 5500:
                        extra = 10001 - budget
                        return required + double * extra + 'a' * (budget - len(required) - extra)
                    return (required + 'a' * budget)[:budget]

                text, _ = self.hook_text(harness, renderer)
                self.assertIn(required, text)
                self.assertEqual(len(text), 5500)
        # A client without a limit gets the first render.
        text, renders = self.hook_text('hermes', lambda store, budget, *args, **kwargs: 'ç' * 7000)
        self.assertEqual((text, len(renders)), ('ç' * 7000, 1))


spec = importlib.util.spec_from_file_location('beyin_entry_opening', ROOT / 'scripts/beyin_entry.py')
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)
LABEL = re.compile(r'\n\[' + re.escape(DIRECTORY) + r'/([^\]\n]+)\]\n')
STUB = re.compile(r'\[omitted(?: \(\d+ chars\))?(?::)?(?: read (?:full )?source)?(?:; read source)?\]\n')


def pad(head, line, size):
    text = head
    while len(text) < size:
        text += line
    return text[:size - 1] + '\n'


def topics(count, width):
    return '## Active Threads\n' + ''.join(
        f'### Konu {i:02d}\n- [ ] 2026-11-27: Durum özeti {i}. ' + 'x' * width + '\n' for i in range(count))


FULL_RULES = pad('# Kurallar\n\n', '- Kural metni burada durur, kısa ve tek satır.\n', 3769)
REASONED = pad('# Kurallar\n\n', '- **kural:** Kısa yaz. **neden:** uzun gerekçe metni burada durur ve sürer.\n', 6190)
LAST = pad('## 2026-11-27 10:00 · handoff · 12345678\n', 'Son oturum ayrıntısı ve açık adım.\n', 1976)
# Both field measurements from #916 (3.17.0, Claude Code), and variants around them.
SHAPES = {
    'field_one': {'Core.md': pad('# Düşünme ortağı\n\n', 'Kimlik tercihi ve çalışma bağlamı notu.\n', 4880),
                  'Kurallar.md': FULL_RULES, 'Last-Session.md': LAST, 'Threads.md': topics(11, 600),
                  'Journal.md': pad('## 2026-11-27 · Gözlem\n', 'Uzun gözlem ve öğrenim notu.\n', 6530)},
    'field_two': {'Core.md': pad('# Kimlik\n\n', 'Kimlik ve ton notu satırı burada.\n', 6726),
                  'Kurallar.md': REASONED, 'Threads.md': topics(11, 700),
                  'Journal.md': pad('## 2026-11-27\n', 'Kısa gözlem.\n', 288)},
    'short_identity': {'Core.md': '# Kimlik\nKısa kimlik notu, tek satır ve biraz daha.\n',
                       'Kurallar.md': FULL_RULES, 'Last-Session.md': LAST, 'Threads.md': topics(11, 600)},
    'soul_only': {'Soul.md': pad('# Soul\n\n', 'Ton ve üslup notu satırı.\n', 3000),
                  'Kurallar.md': FULL_RULES, 'Last-Session.md': LAST, 'Threads.md': topics(4, 600),
                  'Journal.md': pad('# Journal\n', 'Gözlem satırı.\n', 1200)},
    'roomy': {'Core.md': pad('# Kimlik\n\n', 'Kimlik satırı.\n', 600), 'Kurallar.md': FULL_RULES[:900] + '\n',
              'Last-Session.md': LAST[:500] + '\n', 'Threads.md': topics(2, 80),
              'Journal.md': pad('## 2026-11-27\n', 'Gözlem.\n', 300)},
}
BUDGETS = (1000, 2500, 5000, 8000, 9500)


def sections(text):
    parts = LABEL.split(text)
    return {Path(parts[i]).name: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


class OpeningReportTest(OpeningCase):
    """A source whose share cannot hold an excerpt arrives as one omission pointer, and doctor reports
    every companion file's share (#916)."""

    def write(self, files):
        for path in (self.vault / DIRECTORY).iterdir():
            path.unlink()
        with self.store._connect() as db:
            db.execute('DELETE FROM records')
        super().write(files)

    def render(self, budget):
        report = {}
        return self.opening(budget, 'claude', report=report), report

    # The pointer alone, without the identity's floor (#1239) that lifts most of these.
    @patch.object(companion, 'IDENTITY_TOPIC_SHARE', 0)
    @patch.object(companion, 'datetime')
    def test_pointer_replaces_only_shares_too_small_for_an_excerpt(self, clock):
        # Both openings include the current local minute in their text.
        clock.now.return_value = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)
        # Invariants per shape and budget: inside the budget; with no file omitted the opening is
        # byte for byte the 3.18.0 one (the same code with the pointer off); an omitted file shows
        # only the pointer and every other source keeps at least its 3.18.0 text; and a file is
        # clipped exactly when its share is below its size.
        omitted_seen = set()
        for shape, files in SHAPES.items():
            self.write(files)
            for budget in BUDGETS:
                with self.subTest(shape=shape, budget=budget):
                    text, report = self.render(budget)
                    with patch.object(companion, 'MIN_USABLE_EXCERPT', -1):
                        before, _ = self.render(budget)
                    self.assertLessEqual(len(text), budget)
                    entries = report['files']
                    self.assertEqual(set(entries), set(files))
                    omitted = {name for name, item in entries.items() if item['omitted']}
                    omitted_seen |= {(shape, name) for name in omitted}
                    if not omitted:
                        self.assertEqual(text, before)
                    now, then = sections(text), sections(before)
                    for name, item in entries.items():
                        self.assertEqual(item['chars'], len(files[name]))
                        self.assertEqual(item['clipped'], item['omitted'] or item['share'] < item['chars'], item)
                        if item['omitted']:
                            self.assertEqual(item['share'], 0)
                            self.assertNotIn(name, ('Kurallar.md', 'Last-Session.md', 'Threads.md'))
                            if budget >= 2500:
                                self.assertEqual(now[name], f'[omitted ({len(files[name])} chars); read source]\n')
                            else:
                                self.assertTrue(now[name] == '' or STUB.fullmatch(now[name])
                                                or '[omitted: read source]'.startswith(now[name]), now[name])
                        else:
                            self.assertGreaterEqual(len(now[name]), len(then[name]), name)
        # The field shapes starve the identity even when it is one short line: its own size
        # never earns it room beside the protected core, which is what doctor has to say.
        self.assertTrue({('field_one', 'Core.md'), ('field_two', 'Core.md'),
                         ('short_identity', 'Core.md'), ('soul_only', 'Soul.md')} <= omitted_seen, omitted_seen)
        self.assertNotIn(('roomy', 'Core.md'), omitted_seen)

    def test_doctor_status_names_what_it_measured(self):
        self.write(SHAPES['field_one'])
        for budget, status in ((5000, 'warn'), (8000, 'clipped')):  # the floor passes 400 characters in between
            _, opening = companion.opening_report(self.store, budget)
            self.assertEqual((opening['status'], opening['identity']), (status, 'Core.md'))
        self.write(SHAPES['roomy'])
        _, opening = companion.opening_report(self.store, 9500)
        self.assertEqual(opening['status'], 'ok')
        # An empty companion folder measures nothing; "ok" would hide that.
        self.write({})
        _, opening = companion.opening_report(self.store, 8000)
        self.assertEqual((opening['status'], opening['files']), ('no_sources', {}))

    # The measurement covers an omitted identity too: without its floor (#1239) one is left out here.
    @patch.object(companion, 'IDENTITY_TOPIC_SHARE', 0)
    def test_reference_reports_rendered_size_and_identity_source_text_separately(self):
        files = dict(SHAPES['field_one'])
        files['Core.md'] = pad('# Kimlik\n\n', 'Kimlik notu 🍋. Sakin ve açık yaz.\n', 2763)
        self.write(files)
        seen = set()
        for budget in (5000, 7000, 8500, 9500):
            text, _ = self.render(budget)
            _, opening = companion.opening_report(self.store, budget)
            self.assertEqual(opening['rendered_chars'], len(text))
            self.assertEqual(opening['client_units'], len(text.encode('utf-16-le')) // 2)
            self.assertEqual(opening['client_unit'], 'utf-16')
            blocks = sections(text)
            identity = opening['files']['Core.md']
            self.assertEqual(identity['rendered_chars'], len(blocks['Core.md']))
            self.assertEqual(identity['source_chars'], 0 if identity['omitted'] else
                             len(blocks['Core.md'].removesuffix(companion.CLIP_MARKER)))
            for name, entry in opening['files'].items():
                self.assertEqual(entry['rendered_chars'], len(blocks[name]), name)
            seen.add('omitted' if identity['omitted'] else 'clipped' if identity['clipped'] else 'whole')
        self.assertIn('omitted', seen)
        self.assertIn('clipped', seen)

    def human(self, opening):
        result = {'status': 'ok', 'companion_opening': opening}
        lines = entry.human_result(result, 'doctor', '3.21.0').splitlines()
        return [line for line in lines if line.startswith('Core.md')], entry.doctor_attention_count(result)

    def test_identity_warning_counts_source_text_not_truncation_marker(self):
        self.write(SHAPES['field_one'])
        _, opening = companion.opening_report(self.store, 5700)
        core = opening['files']['Core.md']
        self.assertGreaterEqual(core['share'], opening['identity_warn_share'])
        self.assertLess(core['source_chars'], opening['identity_warn_share'])
        self.assertEqual(opening['status'], 'warn')
        self.assertIn(f"yalnız {core['source_chars']} karakteri görünüyor", '\n'.join(self.human(opening)[0]))

    def test_less_than_half_an_identity_is_information_not_a_warning(self):
        self.write(SHAPES['field_one'])
        _, opening = companion.opening_report(self.store, 8000)
        core = opening['files']['Core.md']
        self.assertEqual(opening['status'], 'clipped')
        [line], warnings = self.human(opening)
        self.assertIn(f"açılışta yarıdan az görünüyor (bilgi): {core['chars']} karakterin {core['source_chars']} karakteri", line)
        self.assertIn('beyin:pin', line)
        self.assertEqual(warnings, self.human(None)[1])
        for shown, lines in ((core['chars'] // 2 - 1, 1), (core['chars'] // 2 + 1, 0)):
            files = {'Core.md': dict(core, source_chars=shown)}
            self.assertEqual(len(self.human(dict(opening, files=files))[0]), lines, shown)
        # A starved identity already has its own warning, and a whole one nothing to say.
        _, starved = companion.opening_report(self.store, 5000)
        self.assertEqual([line.count('(uyarı)') for line in self.human(starved)[0]], [1])
        self.write(SHAPES['roomy'])
        self.assertEqual(self.human(companion.opening_report(self.store, 9500)[1])[0], [])

    # The line for an identity left out whole: here that takes switching its floor off (#1239).
    @patch.object(companion, 'IDENTITY_TOPIC_SHARE', 0)
    def test_human_warning_points_at_the_protected_core_not_the_identity(self):
        self.write(SHAPES['short_identity'])
        _, opening = companion.opening_report(self.store, 8000)
        self.assertEqual(opening['status'], 'warn')
        [line] = self.human(opening)[0]
        self.assertTrue(line.startswith('Core.md açılışa sığmıyor (uyarı)'), line)
        self.assertIn('Açılış payını önce Kurallar.md, Last-Session.md ve Threads.md alıyor', line)
        self.assertNotIn('dosyayı kısalt', line)


if __name__ == '__main__':
    unittest.main()
