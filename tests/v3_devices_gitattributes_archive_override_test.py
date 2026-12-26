"""_gitattributes_summary must honor later merge overrides on archive patterns."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_devices as devices  # noqa: E402


class DevicesGitattributesArchiveOverrideTest(unittest.TestCase):
    def _summary(self, content):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / '.gitattributes').write_text(content, encoding='utf-8')
            return devices._gitattributes_summary(vault)

    def test_later_merge_override_clears_archive_union_conflict(self):
        cases = (
            ('**/Arşiv/*.md merge=union -merge\n', False),
            ('**/Arşiv/*.md merge=union\n**/Arşiv/*.md binary\n', False),
            ('**/Arşiv/*.md merge=union\n**/Arşiv/*.md !merge\n', False),
            ('**/Arşiv/*.md merge=union\n**/Arşiv/*.md -text\n', True),
        )
        for content, expected in cases:
            with self.subTest(content=content):
                summary = self._summary(content)
                self.assertIs(summary['archive_union_conflict'], expected)


if __name__ == '__main__':
    unittest.main()
