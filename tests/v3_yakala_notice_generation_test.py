"""The hook reader must keep the standalone source's implementation and globals."""
import builtins
import json
from pathlib import Path
import symtable
import sys
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_yakala_helpers import ROOT, InstalledCase, YakalaCase, yakala
import beyin_v3_yakala_notice as reader
with patch.object(sys, 'path', [str(ROOT / 'scripts'), *sys.path]):
    from generate_v3_yakala_notice import DIRECTORY, render

class YakalaNoticeGenerationTest(YakalaCase):
    def test_notice_matches_source_and_has_no_missing_globals(self):
        expected = render((DIRECTORY / 'beyin_v3_yakala.py').read_text(encoding='utf-8'))
        self.assertEqual((DIRECTORY / 'beyin_v3_yakala_notice.py').read_text(encoding='utf-8'), expected,
                         'stale: run python3 scripts/generate_v3_yakala_notice.py')
        module = symtable.symtable(expected, 'beyin_v3_yakala_notice.py', 'exec')
        available = {symbol.get_name() for symbol in module.get_symbols()
                     if symbol.is_assigned() or symbol.is_imported()} | set(vars(builtins))
        tables = [module]
        while tables:
            table = tables.pop()
            tables.extend(table.get_children())
            for symbol in table.get_symbols():
                if symbol.is_global() and symbol.is_referenced():
                    self.assertIn(symbol.get_name(), available, table.get_name())

    def test_each_matching_card_is_opened_once_and_counted_by_status(self):
        folder = self.vault / reader.DEFAULT_INBOX
        folder.mkdir(parents=True)
        cards = {'one.md': "'bekliyor'", 'two.md': '"ajanda"', 'three.md': "'onay-bekliyor'",
                 'body.md': 'islendi', 'other.md': '[]', 'four.MD': 'bekliyor', 'five.MD': 'ajanda'}
        for name, status in cards.items():
            (folder / name).write_text(f"---\ntur: yakala\ndurum: {status}\n---\ndurum: ajanda\n", encoding='utf-8')
        expected_files = sorted(folder.glob('*.md'))
        reads = []
        open_file = reader.os.open

        def observe(path, *args, **kwargs):
            if Path(path).parent == folder:
                reads.append(Path(path))
            return open_file(path, *args, **kwargs)

        # Cards are opened with os.open (no link following, no blocking on a pipe).
        with patch.object(reader.os, 'open', observe):
            notice = reader.session_notice(self.vault, self.state)
        self.assertEqual(sorted(reads), expected_files)
        self.assertEqual(yakala.session_notice(self.vault, self.state), notice)
        active = 1 + int((folder / 'five.MD') in expected_files)
        self.assertIn(f'1 kaynak bekliyor ({reader.DEFAULT_INBOX})', notice)
        self.assertIn('kendiliginden baslama', notice)
        self.assertIn(f'{active} Yakala karti ajana ayrildi; ikinci kez isleme', notice)
        self.assertIn('1 Yakala isi onay/inceleme bekliyor; karttaki ajan_notu alanini kullaniciya bildir', notice)

    def test_notice_uses_the_pinned_inbox_with_a_bom_runtime_file(self):
        folder = self.vault / 'custom-cards'
        folder.mkdir()
        self.state.mkdir()
        (self.state / 'yakala.json').write_text(json.dumps({'klasor': folder.name}), encoding='utf-8')
        (folder / 'sample.md').write_text('---\ntur: yakala\ndurum: bekliyor\n---\n', encoding='utf-8')
        pin, text = self.vault / '.beyin-runtime.json', json.dumps({'state': str(self.state)})
        pin.write_text(text, encoding='utf-8')
        plain = reader.session_notice(self.vault)
        self.assertIn(f'Yakalanan 1 kaynak bekliyor ({folder.name}).', plain)
        pin.write_text(text, encoding='utf-8-sig')
        self.assertEqual(reader.session_notice(self.vault), plain)

class YakalaNoticeInstalledHookTest(InstalledCase):
    def test_installed_hook_says_the_same_notice_with_or_without_the_reader(self):
        helper = self.vault / '.claude/scripts/beyin_v3_yakala_notice.py'
        self.assertEqual((helper.parent / 'beyin_v3_yakala.py').read_bytes(),
                         (DIRECTORY / 'beyin_v3_yakala.py').read_bytes())
        self.assertTrue(helper.is_file())
        (self.state / 'yakala.json').write_text('{"schema": 1}\n', encoding='utf-8')
        folder = self.vault / '\U0001f4e5 000-Inbox/Yakala'
        folder.mkdir(parents=True)
        (folder / 'kart.md').write_text('---\ntur: yakala\ndurum: bekliyor\n---\n', encoding='utf-8')
        for event in ('s1-1', 's1-2'):
            payload = {'hook_event_name': 'SessionStart', 'session_id': 's1', 'event_id': event, 'cwd': str(self.vault)}
            res = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py',
                           ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                           self.vault, self.env, payload=payload)
            self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
            context = json.loads(res.stdout)['hookSpecificOutput']['additionalContext']
            self.assertIn('Yakalanan 1 kaynak bekliyor (\U0001f4e5 000-Inbox/Yakala).', context)
            helper.unlink(missing_ok=True)  # a mixed install (helper missing) falls back to the standalone module

if __name__ == '__main__':
    unittest.main()
