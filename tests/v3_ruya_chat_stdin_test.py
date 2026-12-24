"""The optional Rüya chat hook reads its event as UTF-8, whatever code page the pipe was opened with."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

RESEARCH = Path(__file__).resolve().parents[1] / 'extras/ruya/research'


class RuyaChatStdinTest(unittest.TestCase):
    def test_a_vault_path_with_turkish_letters_is_recognised_on_a_local_code_page(self):
        with tempfile.TemporaryDirectory(prefix='ruya-chat-') as tmp:
            root = Path(tmp).resolve()
            vault = root / 'Işık Günlüğü İş'
            folder = vault / '.agents/skills/ruya/research'
            folder.mkdir(parents=True)
            for name in ('chat.py', 'ruya_settings.py'):
                shutil.copyfile(RESEARCH / name, folder / name)
            # The offer itself has its own tests; here only the event has to reach it.
            (folder / 'delivery.py').write_text('def take(vault, *args, **options):\n    return "deneme önerisi"\n',
                                                encoding='utf-8')
            paths = {key: str(root / key) for key in ('state', 'private', 'trial', 'project', 'skill', 'auto_dir')}
            source = (folder / 'ruya_settings.py').read_text(encoding='utf-8')
            version = re.search(r'^VERSION = "(.+)"', source, re.M)[1]
            settings = root / 'settings.json'
            settings.write_text(json.dumps(dict(paths, version=version, research_dir=str(folder), vault=str(vault),
                                                chat=True, research=True)), encoding='utf-8')

            def hook(cwd):
                event = json.dumps({'hook_event_name': 'SessionStart', 'cwd': str(cwd)}, ensure_ascii=False)
                # A Windows pipe uses the ANSI code page; force one so every platform sees it.
                done = subprocess.run([sys.executable, '-B', str(folder / 'chat.py'), 'claude'], timeout=60,
                                      input=event.encode('utf-8'), capture_output=True, cwd=root,
                                      env=inherited_env(RUYA_CONFIG=str(settings), PYTHONIOENCODING='cp1254',
                                                        PYTHONUTF8='0', BEYIN_V3_SKIP='0', BEYIN_V3_INTERNAL=''))
                self.assertEqual((done.returncode, done.stderr), (0, b''))
                return done.stdout.decode('utf-8').strip()
            self.assertIn('deneme önerisi', json.loads(hook(vault))['hookSpecificOutput']['additionalContext'])
            self.assertEqual(hook(root), '')  # another folder still gets nothing


if __name__ == '__main__':
    unittest.main()
