"""Import references do not prove client delivery or permit dropping companion context.

Real temporary files only; no Claude process or live instruction-loading claim. Openings keep
their normal source and budget gates whatever CLAUDE.md imports.
"""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook

DIRECTORY = '🔮 850-Companion'
POINTER = '@import; not repeated here]'

class ClientImportsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='client-imports-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        (self.vault / DIRECTORY).mkdir(parents=True)
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        if source.startswith(DIRECTORY):
            self.store.ingest(dict(id=source, source=source, text=text, kind='note', status='active',
                                   updated_at='2026-11-01T00:00:00Z'))

    def link(self, link, target):
        path = self.vault / link
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Windows stores relative symlink targets verbatim: use native separators.
            os.symlink(Path(target), path)
        except (OSError, NotImplementedError):
            self.skipTest('symbolic links unavailable')
        self.assertTrue(path.is_symlink())
        self.assertEqual(path.resolve(strict=True), (path.parent / target).resolve(strict=True))

    def seed(self):
        self.rules = [f'- Kural {i}: Şifre ve Müşteri ayrıntısını koru, sentetik talimat {i}.' for i in range(30)]
        self.write(f'{DIRECTORY}/Kurallar.md', '# Kurallar\n' + '\n'.join(
            rule + ' **neden:** ' + 'Gerekçe ayrıntısı. ' * 10 for rule in self.rules) + '\n')
        self.write(f'{DIRECTORY}/Core.md', '# Kimlik\nCORE_CANARY ' + 'Kimlik ayrıntısı. ' * 60 + '\n')
        self.write(f'{DIRECTORY}/Threads.md', '## Active Threads\n' + '\n\n'.join(
            f'### Konu {i}\n**Durum:** DURUM_{i} hazır.\n**Sonraki adım:** ADIM_{i} çalıştır.\n\n'
            + 'Geçmiş ayrıntı. ' * 50 for i in range(14)) + '\n')
        self.write(f'{DIRECTORY}/Last-Session.md', '# Son oturum\n## 2026-11-01 10:00 · a · 11111111\nKART_A '
                   + 'devir. ' * 120 + '\n## 2026-10-31 09:00 · b · 22222222\nKART_B ' + 'devir. ' * 120 + '\n')

    def run_hook(self, cwd, harness='claude', event='SessionStart', **extra):
        payload = dict(hook_event_name=event, session_id='imports-' + harness, cwd=str(cwd), **extra)
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.store.state_dir), '--harness', harness]
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
            hook.main()
        result = json.loads(output.getvalue())
        text = (result['injectSteps'][0]['ephemeralMessage'] if harness == 'antigravity' else
                result['hookSpecificOutput']['additionalContext'])
        cap = companion.CLIENT_TEXT_LIMITS.get(harness)
        if cap:
            self.assertLessEqual(companion.client_size(harness, text), cap[0])
        return text

    def test_alias_inside_and_outside_the_vault(self):
        self.seed()
        companion.save_context(self.store.state_dir, 9500)
        self.link('.claude/kurallar.md', f'../{DIRECTORY}/Kurallar.md')
        self.write('CLAUDE.md', '# Vault\n@.claude/kurallar.md\n')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        for cwd, client in ((self.vault, 'claude'), (self.vault, 'codex'), (outside, 'claude')):
            text = self.run_hook(cwd, client)
            self.assertIn(self.rules[0], text)
            self.assertNotIn(POINTER, text)

    def test_session_start_keeps_rules_whatever_the_import_line_says(self):
        self.seed()
        baseline = companion.rules_opening(self.store, 1000)
        original = {path: path.read_bytes() for path in (self.vault / DIRECTORY).glob('*.md')}
        self.assertTrue(baseline['clipped'])
        path = DIRECTORY.replace(' ', chr(92) + ' ') + '/Kurallar.md'
        for line in (f'@{path}', f'| Kurallar | @{path} |', f'Bkz. `@./{path}`', f'@./{path}'):
            self.write('CLAUDE.md', '# Vault\n' + line + '\n')
            self.assertIn(self.rules[0], self.run_hook(self.vault))
            self.assertEqual(companion.rules_opening(self.store, 1000), baseline)
        for settings in ('settings.json', 'settings.local.json'):
            self.write('.claude/' + settings, json.dumps({'claudeMdExcludes': [str(self.vault / 'CLAUDE.md')]}))
            self.assertIn(self.rules[0], self.run_hook(self.vault))

        self.assertEqual({p: p.read_bytes() for p in original}, original)

    def test_all_clients_keep_sources_at_start_resume_compact_and_continuity(self):
        self.seed()
        companion.save_context(self.store.state_dir, 9500)
        self.write('CLAUDE.md', f'@./{DIRECTORY.replace(" ", chr(92) + " ")}/Kurallar.md\n')
        for harness in ('claude', 'codex', 'hermes', 'antigravity', 'opencode', 'omp', 'kiro', 'pi'):
            for source in ('startup', 'resume', 'compact'):
                with self.subTest(harness=harness, source=source):
                    text = self.run_hook(self.vault, harness, source=source)
                    self.assertIn(self.rules[0], text)
                    self.assertNotIn(POINTER, text)
            with self.subTest(harness=harness, event='UserPromptSubmit'):
                text = self.run_hook(self.vault, harness, event='UserPromptSubmit', prompt='Where did we leave off?')
                self.assertIn(self.rules[0], text)
                self.assertNotIn(POINTER, text)

    def test_import_candidates_do_not_bypass_privacy_trust_or_freshness(self):
        self.seed()
        for filename, fields in (('Core.md', {'visibility': 'private'}),
                                 ('Soul.md', {'trust': 'untrusted'})):
            source = f'{DIRECTORY}/{filename}'
            text = filename.upper() + '_HIDDEN_CANARY'
            path = self.vault / source
            path.write_text('---\n' + json.dumps(fields) + '\n---\n' + text, encoding='utf-8')
            with self.store._connect() as db:
                db.execute('DELETE FROM records WHERE id=?', (source,))
            self.store.ingest(dict(id=source, source=source, text=text, kind='note', status='active',
                                   updated_at='2026-11-01T00:00:00Z', **fields))
        (self.vault / DIRECTORY / 'Last-Session.md').write_text('CHANGED_HANDOFF_CANARY')
        escaped = DIRECTORY.replace(' ', chr(92) + ' ')
        self.write('CLAUDE.md', ''.join(f'@./{escaped}/{name}\n' for name in companion.NAMES))
        for harness in ('claude', 'codex', 'hermes', 'antigravity', 'opencode', 'omp', 'kiro', 'pi'):
            with self.subTest(harness=harness):
                text = companion.context(self.store, 9500, 's' * 24, harness)
                for canary in ('CORE.MD_HIDDEN_CANARY', 'SOUL.MD_HIDDEN_CANARY',
                               'CHANGED_HANDOFF_CANARY', 'KART_A', 'KART_B'):
                    self.assertNotIn(canary, text)
                self.assertIn(self.rules[0], text)
                self.assertNotIn(POINTER, text)
                self.assertIn('Missing/unavailable companion sources', text)
                self.assertIn('Changed companion sources excluded', text)
