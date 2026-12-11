"""The rule scans of the opening stay linear on hostile rules text.

`without_reasons` and `rule_scopes` run over every rules file the opening reads (the companion
`Kurallar.md`, a project's `Kurallar.md` / `.rules.md` / `rules.md`). A long run of blanks or a
stack of unclosed `[scope:` tags must not turn one SessionStart into a minute of CPU: the client
kills the hook after a few seconds and the session opens with no context at all. The scans must
also keep finding exactly what they found before.
"""
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_companion as companion

COMPANION = '🔮 850-Companion'
# Generous for a loaded CI runner; the quadratic scans took seconds to minutes at these sizes.
FAST = 2.0
HOOK_TIMEOUT = 40

# The 3.24.0 patterns, kept as the reference for what the scans find.
OLD_REASON = re.compile(r'(?:\n[ \t]*|[ \t]*)\*\*(?:neden|gerekçe|gerekce|why|reason)(?::\*\*|\*\*:)'
                        r'.*?(?=\n[ \t]*(?:[-*+][ \t]|\d+[.)][ \t]|#)|\n[ \t]*\n|\n?\Z)', re.S | re.I)
OLD_SCOPE_TAG = re.compile(r'(?i)(?:\[(?:scope|kapsam):\s*([^\]]+)\]|\b(?:scope|kapsam):\s*([a-zA-Z0-9_\-]+(?:\s*,\s*[a-zA-Z0-9_\-]+)*))')


def old_rule_scopes(rule_text):
    scopes = set()
    for match in OLD_SCOPE_TAG.finditer(rule_text):
        raw = match.group(1) or match.group(2)
        if raw:
            for item in raw.split(','):
                cleaned = companion.scope_key(item)
                if cleaned and cleaned not in ('global', 'genel', 'all', 'herkes'):
                    scopes.add(cleaned)
    return scopes


def timed(call, *args):
    started = time.monotonic()
    result = call(*args)
    return result, time.monotonic() - started


class ReasonScanTest(unittest.TestCase):
    def test_blank_runs_stay_linear(self):
        for blank in (' ', '\t'):
            for text in ('- kural' + blank * 50000 + 'x\n',
                         '# Kurallar\n\n- a\n' + blank * 50000 + '\n- b\n',
                         '- a |' + blank * 50000 + '| **neden:** y\n- b\n'):
                with self.subTest(blank=repr(blank), size=len(text)):
                    result, elapsed = timed(companion.without_reasons, text)
                    self.assertLess(elapsed, FAST)
                    self.assertNotIn('**neden:** y', result)

    def test_blank_run_before_a_reason_still_drops_with_the_reason(self):
        text = '- kural' + ' ' * 40000 + '**neden:** gerekçe\n- ikinci\n'
        result, elapsed = timed(companion.without_reasons, text)
        self.assertLess(elapsed, FAST)
        self.assertEqual(result, '- kural\n- ikinci\n[1 rule reasons (**neden:**) omitted to fit the opening; read source]\n')

    def test_same_spans_as_before(self):
        rng = random.Random(1210)
        pieces = (' ', '  ', '\t', '\n', '\n\n', '- ', '* ', '1. ', '# ', 'x', 'kural', '**', '**neden:**',
                  '**Why**:', '**gerekçe:**', '**reason:**', '`', ':')
        for _ in range(4000):
            text = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 24)))
            with self.subTest(text=text):
                self.assertEqual([m.span() for m in companion.REASON.finditer(text)],
                                 [m.span() for m in OLD_REASON.finditer(text)])


def backtick_ladder(size):
    """Backtick runs of lengths k, k-1, ..., 1 on one line: no run has a partner of its length."""
    k = int((2 * size) ** 0.5)
    return ''.join('`' * j + 'a' for j in range(k, 0, -1))


def old_inline_spans(line):
    """The 3.24.0 span walk, kept as the reference for what the code masking finds."""
    spans, i, n = [], 0, len(line)
    while i < n:
        if line[i] != '`':
            i += 1
            continue
        end = i
        while end < n and line[end] == '`':
            end += 1
        j, close = end, None
        while j < n:
            if line[j] != '`':
                j += 1
                continue
            k = j
            while k < n and line[k] == '`':
                k += 1
            if k - j == end - i:
                close = k
                break
            j = k
        if close is None:
            i = end
        else:
            spans.append((i, close))
            i = close
    return spans


class InlineCodeScanTest(unittest.TestCase):
    """without_reasons masks inline code first; that walk must stay linear too."""

    def test_unmatched_backtick_runs_stay_linear(self):
        for text in ('- Örnek: ' + backtick_ladder(1000000) + '\n',
                     '- a ' + backtick_ladder(1000000) + ' **neden:** y\n- b\n',
                     '- ' + ''.join('`' * j + ' ' for j in range(1, 1415)) + '\n'):
            with self.subTest(size=len(text)):
                _, elapsed = timed(companion.without_reasons, text)
                self.assertLess(elapsed, FAST)
                # The pin check strips inline code the same way (#890).
                pinned, elapsed = timed(companion._is_pinned, text.rstrip('\n') + ' <!-- beyin:pin -->')
                self.assertLess(elapsed, FAST)
                self.assertTrue(pinned)

    def test_same_spans_as_before(self):
        rng = random.Random(1210)
        pieces = ('`', '``', '```', '````', 'a', ' ', 'kod', '**neden:**', '<!-- beyin:pin -->')
        for _ in range(4000):
            line = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 20)))
            with self.subTest(line=line):
                self.assertEqual(companion._inline_spans(line), old_inline_spans(line))


class ScopeTagScanTest(unittest.TestCase):
    def test_unclosed_tags_stay_linear(self):
        for text in ('[scope: ' * 10000, '- [kapsam:' + ' ' * 40000, '- [scope: a' + '[' * 20000,
                     '- ' + '[scope: x ' * 8000 + ']'):
            with self.subTest(size=len(text)):
                _, elapsed = timed(companion.rule_scopes, text)
                self.assertLess(elapsed, FAST)
                _, elapsed = timed(companion.filter_scoped_rules, text, 'alpha')
                self.assertLess(elapsed, FAST)

    def test_same_scopes_as_before(self):
        samples = ['- Genel kural', '- [scope: global] Genel', '- [kapsam: frontend, ui] UI kuralı',
                   '- scope: mobile Mobil', '- [Scope:  Backend ] x', '- [scope: ]', '- [scope:]',
                   '- [kapsam: a,b] ve [scope: c] ve scope: d, e', '- [KAPSAM: İstanbul] x',
                   '- [scope: a\n b] x']
        rng = random.Random(1210)
        pieces = ('[', ']', 'scope:', 'kapsam:', ' ', ',', 'a', 'Be', '-', '\n', 'global')
        samples += [''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 16))) for _ in range(4000)]
        compared = 0
        for text in samples:
            # The one change: a bracket inside a bracket tag no longer belongs to its value.
            if any(match.group(1) and '[' in match.group(1) for match in OLD_SCOPE_TAG.finditer(text)):
                continue
            compared += 1
            with self.subTest(text=text):
                self.assertEqual(companion.rule_scopes(text), old_rule_scopes(text))
                self.assertEqual(companion.SCOPE_TAG.sub('', text), OLD_SCOPE_TAG.sub('', text))
        self.assertGreater(compared, 3000)
        self.assertEqual(companion.rule_scopes('- [scope: a[b] x'), {'a'})


class CheckpointHeadingScanTest(unittest.TestCase):
    OLD = re.compile(r'[ \t]*<!-- beyin-checkpoint:[0-9a-f]{64}:[0-9a-f]{64} -->$')

    def test_blank_runs_in_card_headings_stay_linear(self):
        text = '# Son oturum\n\n' + ''.join(f'## 2026-12-0{i} 10:00 · iş' + ' ' * 40000 + 'x\nkart\n\n'
                                             for i in range(1, 4)) + '## 2026-11-01 10:00 · iş · abcdef12\nOWN\n'
        card, elapsed = timed(companion.own_handoff_card, text, 'abcdef12')
        self.assertLess(elapsed, FAST)
        self.assertEqual(card, '## 2026-11-01 10:00 · iş · abcdef12\nOWN\n')

    def test_many_headings_stay_linear(self):
        for tail in ('## 2026-11-01 10:00 · iş · abcdef12\nOWN\n', '## 2026-11-01 10:00 · iş · abcdef12'):
            text = '# Son oturum\n\n' + '## a\n' * 100000 + tail
            with self.subTest(tail=tail):
                card, elapsed = timed(companion.own_handoff_card, text, 'abcdef12')
                self.assertLess(elapsed, FAST)
                self.assertEqual(card, tail.rstrip('\n') + '\n')

    def test_many_headings_with_other_line_ends_stay_linear(self):
        # headings() splits on every str.splitlines() line end, not only '\n' (a CR-only file
        # from another tool, a pasted U+2028); the heading line must still end at the card's end.
        for sep in ('\r', ' ', '\x0c', '\x85'):
            for tail in (f'## 2026-11-01 10:00 · iş · abcdef12{sep}OWN{sep}', '## 2026-11-01 10:00 · iş · abcdef12'):
                text = '# Son oturum' + sep * 2 + f'## 2026-12-01 10:00 · iş{sep}' * 8000 + tail
                with self.subTest(sep=sep, tail=tail):
                    card, elapsed = timed(companion.own_handoff_card, text, 'abcdef12')
                    self.assertLess(elapsed, FAST)
                    self.assertEqual(card, tail.rstrip() + '\n')
        # A card that is not this session's stays unmatched, wherever it sits.
        text = '# Son oturum\r\r' + '## 2026-12-01 10:00 · iş\r' * 3 + '## 2026-11-01 10:00 · iş · 12345678\rX\r'
        self.assertIsNone(companion.own_handoff_card(text, 'abcdef12'))

    def test_same_heading_as_before(self):
        marker = '<!-- beyin-checkpoint:' + 'a' * 64 + ':' + 'b' * 64 + ' -->'
        rng = random.Random(1210)
        pieces = (' ', '\t', 'x', '· abcdef12', marker, '<!--', ' -->')
        for _ in range(4000):
            line = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 12)))
            with self.subTest(line=line):
                self.assertEqual(companion.CHECKPOINT_HEADING_MARKER.sub('', line), self.OLD.sub('', line))


class OpeningHookTest(unittest.TestCase):
    """The real SessionStart hook still delivers the opening with a hostile rules file."""

    def run_hook(self, rules):
        with tempfile.TemporaryDirectory(prefix='reason-scan-') as tmp:
            base = Path(tmp)
            vault, state, home = base / 'vault', base / 'state', base / 'home'
            (vault / COMPANION).mkdir(parents=True)
            home.mkdir()
            (vault / COMPANION / 'Core.md').write_text('# Kimlik\nOrtak.\n', encoding='utf-8')
            (vault / COMPANION / 'Last-Session.md').write_text(
                '# Son oturum\n\n## 2026-12-01 10:00 · iş\nHANDOFF_CANARY\n', encoding='utf-8')
            (vault / COMPANION / 'Kurallar.md').write_text(rules, encoding='utf-8')
            env = inherited_env(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1',
                                BEYIN_UPDATES_OFF='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
            subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(vault),
                            '--state', str(state), 'sync'], capture_output=True, env=dict(
                                env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1'), cwd=vault, timeout=120, check=True)
            payload = dict(hook_event_name='SessionStart', session_id='reason-scan', source='startup', cwd=str(vault))
            started = time.monotonic()
            try:
                result = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_hook.py'), '--vault', str(vault),
                                         '--state', str(state), '--harness', 'claude'],
                                        input=json.dumps(payload), capture_output=True, text=True, encoding='utf-8',
                                        env=env, cwd=vault, timeout=HOOK_TIMEOUT)
            except subprocess.TimeoutExpired:
                self.fail(f'SessionStart hook still running after {HOOK_TIMEOUT}s')
            return result, time.monotonic() - started

    def test_blank_run_in_rules_does_not_stall_the_opening(self):
        result, elapsed = self.run_hook('# Kurallar\n\n- Kısa cevap ver.\n- Tablo: | a |' + ' ' * 40000 + '| b |\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('HANDOFF_CANARY', context)
        self.assertIn('Kısa cevap ver.', context)


if __name__ == '__main__':
    unittest.main()
