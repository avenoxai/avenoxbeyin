"""Regression tests for unquoted PowerShell colon-parameter paths in beyin_v3_shell_edits."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_shell_edits as shell_edits


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace('+00:00', 'Z')


class ShellEditsPowerShellColonParamTest(unittest.TestCase):
    def test_markdown_tokens_extracts_unquoted_powershell_colon_parameters(self):
        self.assertEqual(
            shell_edits.markdown_tokens('Set-Content -Path:notes/a.md hi', powershell=True),
            ['notes/a.md'],
        )
        self.assertEqual(
            shell_edits.markdown_tokens('Add-Content -LiteralPath:notes/b.md hi', powershell=True),
            ['notes/b.md'],
        )
        self.assertEqual(
            shell_edits.markdown_tokens('Out-File -FilePath:C:\\kasa-ornek\\notes\\c.md', powershell=True),
            ['C:\\kasa-ornek\\notes\\c.md'],
        )

    def test_markdown_tokens_preserves_drive_paths_and_skips_urls(self):
        self.assertEqual(
            shell_edits.markdown_tokens('Get-Content C:\\kasa-ornek\\notes\\a.md', powershell=True),
            ['C:\\kasa-ornek\\notes\\a.md'],
        )
        self.assertEqual(
            shell_edits.markdown_tokens('Invoke-WebRequest -Uri:https://example.com/a.md', powershell=True),
            [],
        )

    def test_shell_edit_detects_powershell_colon_parameter_write(self):
        with tempfile.TemporaryDirectory(prefix='avx-shell-ps-colon-') as tmp:
            base = Path(tmp).resolve()
            vault = base / 'kasa-ornek'
            note = vault / 'notes' / 'a.md'
            note.parent.mkdir(parents=True)
            note.write_text('eski', encoding='utf-8')
            now = time.time()
            note.write_text('yeni', encoding='utf-8')
            transcript = base / 'session.jsonl'
            rows = [
                {'type': 'user', 'message': {'content': 'notu guncelle'}},
                {
                    'type': 'assistant',
                    'timestamp': _iso(now - 1),
                    'cwd': str(vault),
                    'message': {
                        'content': [
                            {
                                'type': 'tool_use',
                                'id': 'call_1',
                                'name': 'PowerShell',
                                'input': {'command': 'Set-Content -Path:notes/a.md yeni'},
                            }
                        ]
                    },
                },
                {
                    'type': 'user',
                    'timestamp': _iso(now + 1),
                    'message': {
                        'content': [
                            {'type': 'tool_result', 'tool_use_id': 'call_1', 'content': ''}
                        ]
                    },
                },
            ]
            transcript.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
            result = shell_edits.shell_edit(
                {'transcript_path': str(transcript), 'cwd': str(vault)},
                vault,
            )
            self.assertIsNotNone(result)


if __name__ == '__main__':
    unittest.main()
