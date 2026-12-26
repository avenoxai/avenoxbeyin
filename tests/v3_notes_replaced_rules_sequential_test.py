"""_replaced_rules must advance text across sequential edits even when in_context=False."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_notes as notes  # noqa: E402


class NotesReplacedRulesSequentialTest(unittest.TestCase):
    def test_sequential_edits_advance_text_without_in_context(self):
        original = '- eski kural\n- baska kural\n'
        edits = [
            {'old': '- eski kural', 'new': '- ara kural'},
            {'old': '- ara kural', 'new': '- yeni kural'},
        ]
        # Overall file diff removed '- eski kural' and added '- yeni kural'.
        # Edit 2 only matches after Edit 1 advances text.
        without_context = notes._replaced_rules(
            original, edits, {'- eski kural', '- ara kural'}, {'- ara kural', '- yeni kural'}, in_context=False
        )
        with_context = notes._replaced_rules(
            original, edits, {'- eski kural', '- ara kural'}, {'- ara kural', '- yeni kural'}, in_context=True
        )
        self.assertEqual(without_context, with_context)
        self.assertIn(('- ara kural', '- yeni kural'), without_context)


if __name__ == '__main__':
    unittest.main()
