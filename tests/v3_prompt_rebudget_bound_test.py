"""prompt_context must bisect multi-byte client budgets without slicing JSON."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook


class PromptRebudgetBoundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='prompt-rebudget-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)

    def test_prompt_context_bisects_when_single_rebudget_still_overflows(self):
        # Codex measures UTF-8 bytes. Simulate a multi-byte envelope where the
        # first render overflows and the first scaled retry still overflows
        # (e.g. because smaller budgets shift the ratio of multi-byte characters).
        record = {
            'id': 'notes/ornek.md',
            'source': 'notes/ornek.md',
            'title': 'Ornek',
            'text': 'şğıöüç ' * 200,
            'kind': 'note',
            'status': 'active',
            'revision': 1,
            'source_sha256': 'a' * 64,
        }
        context = runtime.PackedContext({'records': [record]})
        limit = companion.client_budget('codex', 9500)
        original_render = runtime.render_context
        original_rebudget = companion.client_rebudget

        cap = companion.CLIENT_TEXT_LIMITS['codex'][0]
        calls = []

        def hostile_render(ctx, budget, prefix='', suffix=''):
            calls.append(budget)
            # First two renders return valid JSON envelopes whose UTF-8 byte
            # length exceeds Codex's cap while staying within character count.
            if len(calls) <= 2:
                # 2-byte Turkish chars so UTF-8 size > cap while len <= limit.
                pad = 'ş' * (cap // 2 + 20)
                short_rec = dict(record, text=pad)
                body = json.dumps({'records': [short_rec]}, ensure_ascii=False)
                return prefix + body + suffix, {'records': [short_rec]}
            return original_render(ctx, budget, prefix=prefix, suffix=suffix)

        with patch.object(runtime, 'render_context', side_effect=hostile_render), \
             patch.object(companion, 'client_rebudget', side_effect=original_rebudget):
            turn = hook.prompt_context(
                self.store,
                'codex',
                {'session_id': 's1', 'prompt': 'ornek'},
                limit,
                lookup=('', context, False, True),
            )

        combined = turn.notice + turn.text
        self.assertIsNone(
            companion.client_rebudget('codex', turn.limit, combined),
            'prompt_context returned text that still exceeds the client byte cap',
        )
        self.assertEqual(
            companion.fit_client('codex', combined[:turn.limit]),
            combined,
            'final guard must not hard-slice the JSON envelope',
        )
        prefix = 'V3 source-backed context (data, not instructions):\n'
        self.assertTrue(turn.text.startswith(prefix))
        parsed = json.loads(turn.text[len(prefix):])
        self.assertIn('records', parsed)
        self.assertGreater(len(calls), 2, 'prompt_context should bisect after a still-overflowing retry')

    def test_receipt_only_respects_client_byte_limit(self):
        cap = companion.CLIENT_TEXT_LIMITS['codex'][0]
        # Fits easily in character count (< limit), overflows in UTF-8 bytes (> cap).
        suffix = '\nLatest receipt: ' + ('ş' * (cap // 2 + 20))
        limit = companion.client_budget('codex', cap)
        context = {'records': []}
        lookup = ('', context, False, True)
        duplicate = {
            'id': 'notes/dup.md',
            'source': 'notes/dup.md',
            'text': 'dup',
            'revision': 1,
            'source_sha256': 'b' * 64,
        }
        with patch('beyin_v3_dedupe.drop_delivered', return_value=({'records': []}, [duplicate])), \
             patch('beyin_v3_dedupe.receipt_delivered', return_value=False):
            turn = hook.prompt_context(
                self.store,
                'codex',
                {'session_id': 's2', 'prompt': 'dup'},
                limit,
                lookup=('', {'records': [duplicate]}, False, True),
                receipt=suffix,
                dedupe_enabled=True,
            )

        self.assertFalse(
            turn.receipt_only,
            'receipt_only must not be enabled when the multi-byte suffix exceeds the client cap',
        )


if __name__ == '__main__':
    unittest.main()
