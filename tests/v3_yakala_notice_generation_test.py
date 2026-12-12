"""The hook reader must keep the standalone source's implementation and globals."""
import builtins
import json
from pathlib import Path
import subprocess
import symtable
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'scripts'), *sys.path]):
    from generate_v3_yakala_notice import DIRECTORY, render
from v3_package_helpers import inherited_env


class YakalaNoticeGenerationTest(unittest.TestCase):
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

    def test_each_matching_card_is_opened_once_and_notice_wording_is_preserved(self):
        with patch.object(sys, 'path', [str(DIRECTORY), *sys.path]):
            import beyin_v3_yakala_notice as reader
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            state = Path(tmp) / 'state'
            folder = vault / reader.DEFAULT_INBOX
            folder.mkdir(parents=True)
            cards = {'one.md': "'bekliyor'", 'two.md': '"ajanda"', 'three.md': 'onay-bekliyor',
                     'other.md': '[]', 'four.MD': 'bekliyor', 'five.MD': 'ajanda'}
            for name, status in cards.items():
                (folder / name).write_text(f"---\ntur: yakala\ndurum: {status}\n---\n", encoding='utf-8')
            expected_files = sorted(folder.glob('*.md'))
            reads = []
            open_file = reader.os.open

            def observe(path, *args, **kwargs):
                if Path(path).parent == folder:
                    reads.append(Path(path))
                return open_file(path, *args, **kwargs)

            # Cards are opened with os.open (no link following, no blocking on a pipe).
            with patch.object(reader.os, 'open', observe):
                notice = reader.session_notice(vault, state)
            self.assertEqual(sorted(reads), expected_files)
            active = 1 + int((folder / 'five.MD') in expected_files)
            self.assertEqual(notice, f"Yakalanan 1 kaynak bekliyor ({reader.DEFAULT_INBOX}). "
                             "Kullanici isterse beyin-yakala skill'iyle isle; kendiliginden baslama.\n"
                             f"{active} Yakala karti ajana ayrildi; ikinci kez isleme.\n"
                             "1 Yakala isi onay/inceleme bekliyor; karttaki ajan_notu alanini kullaniciya bildir.\n")


    def test_notice_uses_the_pinned_inbox_with_a_bom_runtime_file(self):
        with patch.object(sys, 'path', [str(DIRECTORY), *sys.path]):
            import beyin_v3_yakala_notice as reader
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'state'
            folder = vault / 'custom-cards'
            folder.mkdir(parents=True)
            state.mkdir()
            (state / 'yakala.json').write_text(json.dumps({'klasor': folder.name}), encoding='utf-8')
            (folder / 'sample.md').write_text('---\ntur: yakala\ndurum: bekliyor\n---\n', encoding='utf-8')
            pin = vault / '.beyin-runtime.json'
            text = json.dumps({'state': str(state)})
            pin.write_text(text, encoding='utf-8')
            plain = reader.session_notice(vault)
            self.assertIn(f'Yakalanan 1 kaynak bekliyor ({folder.name}).', plain)

            pin.write_text(text, encoding='utf-8-sig')
            self.assertEqual(reader.session_notice(vault), plain)


class YakalaNoticeInstalledHookTest(unittest.TestCase):
    def test_installed_hook_says_the_same_notice_with_or_without_the_reader(self):
        with tempfile.TemporaryDirectory(prefix='v3-yakala-notice-') as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                HOME=str(root / 'home'), APPDATA=str(root / 'appdata'))
            installed = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(vault),
                                        '--state', str(state)], capture_output=True, text=True, encoding='utf-8',
                                       env=env, timeout=120)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            scripts = vault / '.claude/scripts'
            self.assertTrue((scripts / 'beyin_v3_yakala_notice.py').is_file())
            (state / 'yakala.json').write_text('{"schema": 1}\n', encoding='utf-8')
            folder = vault / '\U0001f4e5 000-Inbox/Yakala'
            folder.mkdir(parents=True)
            (folder / 'kart.md').write_text('---\ntur: yakala\ndurum: bekliyor\n---\n', encoding='utf-8')
            notice = 'Yakalanan 1 kaynak bekliyor (\U0001f4e5 000-Inbox/Yakala).'

            def session_start(event):
                payload = {'hook_event_name': 'SessionStart', 'session_id': 's1', 'event_id': event, 'cwd': str(vault)}
                result = subprocess.run([sys.executable, str(scripts / 'beyin_v3_hook.py'), '--vault', str(vault),
                                         '--state', str(state), '--harness', 'claude'], input=json.dumps(payload),
                                        capture_output=True, text=True, encoding='utf-8', env=env, cwd=vault, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)['hookSpecificOutput']['additionalContext']

            self.assertIn(notice, session_start('s1-1'))
            # A mixed install (helper missing) falls back to the standalone module.
            (scripts / 'beyin_v3_yakala_notice.py').unlink()
            self.assertIn(notice, session_start('s1-2'))


if __name__ == '__main__':
    unittest.main()
