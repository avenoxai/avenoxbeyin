"""The identity that opens keeps a protected share of the opening (#1239, #1288, #1318).

A fixed 80-character identity head left the rest of Core.md to optional extras: the knowledge
map and the latest receipt took the room first, so a short identity file opened as one line
while the rules, the handoff and the topics opened whole. Synthetic data only.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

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
    def store(self, identity_chars=2000, rules=100, identity_name='Core.md', overrides=None):
        tmp = tempfile.TemporaryDirectory(prefix='identity-share-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault = root / 'vault'
        (vault / DIRECTORY).mkdir(parents=True)
        (vault / 'knowledge').mkdir()
        store = runtime.MemoryStore(root / 'state', vault)
        files = bodies(identity_chars, rules)
        files[identity_name] = files.pop('Core.md')
        files.update(overrides or {})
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

    def test_identity_share_never_turns_a_fitting_core_into_the_clipped_split(self):
        # A newest card shorter than the 80-character head the rules-only check counts: the core
        # fits while that check does not. The identity's share must yield there, not send the
        # opening to the 83% split that clips the rules beside a map and a receipt.
        for pad in range(0, 96, 3):
            with self.subTest(pad=pad):
                store = self.store(overrides={
                    'Kurallar.md': '# Kurallar\n' + ''.join(f'- RULE_{i:03d} kritik çalışma kuralı metni burada.\n'
                                                         for i in range(191)) + 'p' * pad + '\n',
                    'Last-Session.md': ('## 2026-10-01 10:00 · a · abcdef12\nkısa.\n\n## 2026-09-30 09:00 · eski · 12345678\n'
                                        + 'Eski kart. ' * 80 + '\n'),
                    'Threads.md': '# Threads\n'})
                with patch.object(companion, 'IDENTITY_SHARE', 0):
                    before = set(re.findall(r'RULE_\d{3}', self.opening(store)[0]))
                self.assertEqual(set(re.findall(r'RULE_\d{3}', self.opening(store)[0])), before)


class NarrowOpeningTest(unittest.TestCase):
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
        import shlex
        path = self.vault / '.codex/hooks.json'
        path.parent.mkdir(exist_ok=True)
        command = shlex.join(['python', str(self.vault / '.claude/scripts/beyin_v3_hook.py'),
                              '--vault', str(self.vault), '--state', str(self.state), '--harness', 'codex'])
        handler = {'type': 'command', 'command': command, 'additionalContextLimit': limit}
        path.write_text(json.dumps({'hooks': {'SessionStart': [{'hooks': [handler]}]}}), encoding='utf-8')

    def test_codex_separate_identity(self):
        self.configure_codex(4500)
        for source in ('startup', 'resume', 'compact'):
            text = self.hook_text('codex', BUDGET, source=source, session_id='extra-' + source)
            self.assertEqual(text.count('KIMLIK_23'), 1)
            self.assertEqual(text.count('KIMLIK_00'), 1)
            self.assertIn('KART_YENI', text)
            self.assertLessEqual(len(text.encode()), 16000)
            self.assertGreater(len(text.encode()), 10000)
        self.assertNotIn('KIMLIK_23', self.hook_text('claude', BUDGET))

    def test_no_room_or_invalid_limit_keeps_the_default(self):
        for limit in (0, 2500, 2501, True, '4500'):
            self.configure_codex(limit)
            text = self.hook_text('codex', BUDGET)
            self.assertLessEqual(len(text.encode()), 10000)
            self.assertNotIn('KIMLIK_23', text)

    def hook_text(self, harness, budget, **payload):
        companion.save_context(self.state, budget)
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', harness]
        payload = dict(dict(hook_event_name='SessionStart', session_id='synthetic-' + harness), **payload)
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1'), clear=True):
            hook.main()
        return json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']

    def opening(self, harness, budget, **payload):
        text = self.hook_text(harness, budget, **payload)
        return ({i for i in range(self.RULES) if re.search(rf'KURAL_{i:02d}: [^\n]*koru', text)},
                {i for i in range(self.TOPICS) if f'ADIM_{i:02d}: sentetik denetimi' in text},
                len(re.findall(r'KIMLIK_\d\d: [^\n]*ayırır\.', text)))

    def test_rules_and_next_steps_never_give_way_to_the_identity(self):
        for harness in ('claude', 'codex'):
            for budget in (2000, 5000, 7000, 9500):
                with self.subTest(harness=harness, budget=budget):
                    # A zero share leaves the identity the 80-character head it had before #1239.
                    with patch.object(companion, 'IDENTITY_SHARE', 0, create=True):
                        rules_before, steps_before, identity_before = self.opening(harness, budget)
                    rules, steps, identity = self.opening(harness, budget)
                    self.assertEqual(rules, rules_before)
                    self.assertEqual(steps, steps_before)
                    self.assertGreaterEqual(identity, identity_before)
                    if budget == 9500:
                        self.assertEqual(len(rules), self.RULES)
                        self.assertEqual(len(steps), self.TOPICS)
                        # Beyond the head it gets without the floor this path gives it too (#1239).
                        with patch.object(companion, 'IDENTITY_SHARE', 0), \
                                patch.dict(companion.FLOORS, {'Core.md': 0}):
                            head = self.opening(harness, budget)[2]
                        self.assertGreater(identity, head, 'the identity opens beyond its head')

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
                    with patch.object(companion, 'IDENTITY_SHARE', 0, create=True):
                        before = self.opening(harness, budget, session_id=session, source='compact')[:2]
                    text = self.hook_text(harness, budget, session_id=session, source='compact')
                    self.assertEqual(text.count(marker), 1)
                    self.assertLessEqual(companion.client_size(harness, text), 10000)
                    self.assertEqual(self.opening(harness, budget, session_id=session, source='compact')[:2], before)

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
                        with patch.object(companion, 'IDENTITY_SHARE', 0, create=True):
                            before = self.hook_text('codex', budget)
                        text = self.hook_text('codex', budget)
                        shown = [max(k for k in range(len(body) + 1) if body[:k] in opening)
                                 for opening in (before, text)]
                        self.assertGreater(shown[0], 0)
                        self.assertGreaterEqual(shown[1], shown[0])
                        self.assertLessEqual(companion.client_size('codex', text), 10000)


class CodexIdentityGuardTest(unittest.TestCase):
    """#1486 follow-up: the opt-in reader matches the installed command through the paths the
    hook resolves, never blocks on a non-regular hooks.json, and a separated Core.md leaves
    Soul.md the unfloored style note it is beside Core.md (#316)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='codex-identity-guard-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / '.codex').mkdir(parents=True)

    def write_hooks(self, vault, state, limit=4500):
        import shlex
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
        import shlex
        command = shlex.join(['python', 'vault/.claude/scripts/beyin_v3_hook.py', '--vault', 'vault',
                              '--state', 'state', '--harness', 'codex'])
        (self.vault / '.codex/hooks.json').write_text(json.dumps({'hooks': {'SessionStart': [
            {'hooks': [{'type': 'command', 'command': command, 'additionalContextLimit': 4500}]}]}}),
            encoding='utf-8')
        self.assertEqual(companion.codex_identity_bytes(self.vault, self.state), 0)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX named pipes')
    def test_a_named_pipe_hooks_json_returns_at_once(self):
        import threading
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
        directory = self.vault / 'Companion'
        directory.mkdir()
        store = runtime.MemoryStore(self.state, self.vault)
        identity = '# Kimlik\n' + 'IDENTITY_CANARY: düşünme ortağı ilkesi. ' * 60
        files = dict(bodies(0, 150), **{'Core.md': identity, 'Soul.md': '# Soul\n' + 'SOUL_CANARY ton notu. ' * 200})
        for name, body in files.items():
            source = f'Companion/{name}'
            (self.vault / source).write_text(body, encoding='utf-8')
            store.ingest(dict(id=source, source=source, text=body, kind='note', status='active', updated_at=STAMP))

        def soul(budget, identity_bytes):
            report = {}
            text = companion.context(store, budget, '0' * 24, 'codex', report=report, identity_bytes=identity_bytes)
            parts = re.split(r'\n\[Companion/([^\]\n]+)\]\n', text)
            return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}.get('Soul.md', ''), report

        for budget in (5000, 8000):
            with self.subTest(budget=budget):
                before, _ = soul(budget, 0)
                after, report = soul(budget, 6000)
                self.assertIn('IDENTITY_CANARY', report['identity_block'])
                # Codex review on #1486: Soul.md took Core.md's floor (80 -> 600 characters at
                # 8,000). The room Core.md leaves goes to the other sections instead.
                self.assertEqual(len(after), len(before))


if __name__ == '__main__':
    unittest.main()
