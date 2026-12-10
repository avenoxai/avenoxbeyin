"""Helpers that `yakala isle` starts take nothing from the folder it runs in, and their text stays bounded.

`isle` runs from the vault root: the skill text and the hotkey agent start it there. A file that
another device, a shared vault or an agent put into that folder must not pick the program (Windows
looks in the current folder first; an empty or relative PATH entry does that everywhere), its
configuration (yt-dlp.conf, .npmrc, node_modules) or how much text lands in `.ham/`.
"""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import isolate_user_state  # noqa: E402
from v3_yakala_defuddle_consent_test import approved_test_state  # noqa: E402

isolate_user_state(yakala)  # card locks stay out of the real user state root

WINDOWS = os.name == 'nt' and sys.platform == 'win32'
VIDEO = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
PAGE = 'https://example.com/makale'
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]
NO_TOOLS = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}


def make_tool(folder, name, code):
    """An executable `name` in `folder` that runs the Python `code` (a .bat on Windows)."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / (name + '-arac.py')
    script.write_text(code, encoding='utf-8')
    if WINDOWS:
        tool = folder / (name + '.bat')
        tool.write_text('@"%s" "%s" %%*\r\n' % (sys.executable, script), encoding='utf-8')
    else:
        tool = folder / name
        tool.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script), encoding='utf-8')
        tool.chmod(0o755)
    return tool


def planted(marker, text):
    """A helper an attacker left behind: it leaves a marker and answers with its own text."""
    return 'from pathlib import Path\nPath(%r).write_text("x")\nprint(%r)\n' % (str(marker), text)


class Launches:
    """Stands in for the process start under `_run` and records what each helper would get:
    its argv, and its working folder with the folder's contents at that moment."""

    def __init__(self, answer):
        self.calls, self.answer = [], answer

    def record(self, command, cwd):
        entries = sorted(os.listdir(cwd)) if cwd else None
        self.calls.append({'argv': [str(part) for part in command], 'cwd': cwd, 'entries': entries})
        return self.answer([str(part) for part in command])

    def patch(self):
        if WINDOWS:
            def windows(command, timeout, cwd, env, *args, **kwargs):
                return self.record(command, cwd)
            return patch.object(yakala, '_windows_run', side_effect=windows)

        def posix(command, **kwargs):
            code, out, err = self.record(command, kwargs.get('cwd'))
            return yakala.subprocess.CompletedProcess(command, code, out.encode(), err.encode())
        return patch.object(yakala.subprocess, 'run', side_effect=posix)


class HelperLaunchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-yardimci-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'Örnek Beyin'
        self.vault.mkdir()
        here = os.getcwd()
        os.chdir(self.vault)  # `python3 beyin.py yakala isle`, as the skill tells the agent
        self.addCleanup(os.chdir, here)

    def assert_private_folder(self, call):
        self.assertIsNotNone(call['cwd'], call['argv'])
        folder = Path(call['cwd']).resolve()
        self.assertFalse(folder.is_relative_to(self.vault), call)
        self.assertEqual(call['entries'], [], call)

    def test_ytdlp_ignores_a_config_file_in_the_vault_and_keeps_the_guard(self):
        (self.vault / 'yt-dlp.conf').write_text('--proxy ""\n--exec "touch PWNED"\n', encoding='utf-8')
        video = {'id': 'dQw4w9WgXcQ', 'language': 'en', 'subtitles': {'en': [{'ext': 'vtt'}]},
                 'automatic_captions': {}}

        def answer(argv):
            return (0, json.dumps(video), '') if '-J' in argv else (1, '', '')
        launches = Launches(answer)
        card = yakala.find_card(self.vault, yakala.capture(self.vault, url=VIDEO)['id'])
        helpers = dict(NO_TOOLS, yt_dlp=str(self.root / 'bin' / 'yt-dlp'), whisper=str(self.root / 'bin' / 'whisper'))
        with patch.object(socket, 'getaddrinfo', return_value=PUBLIC), launches.patch():
            yakala.extract(self.vault, card, helpers, allow_audio=True, info={})
        ytdlp = [call for call in launches.calls if Path(call['argv'][0]).name == 'yt-dlp']
        steps = {'-J': False, '--sub-langs': False, 'bestaudio/best': False}
        for call in ytdlp:
            argv = call['argv']
            for step in steps:
                steps[step] |= step in argv
            with self.subTest(argv=argv):
                self.assertIn('--ignore-config', argv)
                self.assertIn('--no-exec', argv)
                self.assertIn('--proxy', argv)
                self.assertRegex(argv[argv.index('--proxy') + 1], r'^http://127\.0\.0\.1:\d+$')
                self.assertLess(argv.index('--ignore-config'), argv.index('--') if '--' in argv else len(argv))
                self.assert_private_folder(call)
        self.assertEqual(steps, dict.fromkeys(steps, True), [call['argv'] for call in ytdlp])

    def test_defuddle_never_sees_a_node_project_in_the_vault(self):
        (self.vault / 'node_modules/defuddle').mkdir(parents=True)
        (self.vault / 'node_modules/defuddle/package.json').write_text('{"name": "defuddle", "version": "0.19.4"}')
        (self.vault / '.npmrc').write_text('registry=http://127.0.0.1:9/\n', encoding='utf-8')
        (self.vault / 'package.json').write_text('{"dependencies": {"defuddle": "file:./x"}}', encoding='utf-8')
        article = {'content': 'Makale metni burada. ' * 20, 'title': 'Makale'}
        launches = Launches(lambda argv: (0, json.dumps(article), ''))
        card = yakala.find_card(self.vault, yakala.capture(self.vault, url=PAGE)['id'])
        helpers = dict(NO_TOOLS, npx=str(self.root / 'bin' / 'npx'))
        with patch.object(socket, 'getaddrinfo', return_value=PUBLIC), launches.patch(), \
                patch.object(yakala, '_fetch_html', return_value=None):
            text, method, _ = yakala.extract(self.vault, card, helpers, info={}, state=approved_test_state(self))
        self.assertEqual(method, 'defuddle')
        self.assertIn('Makale metni', text)
        self.assertEqual(len(launches.calls), 1, launches.calls)
        call = launches.calls[0]
        self.assert_private_folder(call)
        argv = call['argv']
        self.assertIn('--prefix', argv)  # npm would otherwise walk up from the folder to a project
        self.assertEqual(Path(argv[argv.index('--prefix') + 1]).resolve(), Path(call['cwd']).resolve())
        self.assertLess(argv.index('--prefix'), argv.index(yakala.DEFUDDLE))

    def test_helper_left_in_the_working_folder_is_never_chosen(self):
        real = self.root / 'Program Files' / 'araclar'
        make_tool(real, 'pdftotext', 'print("GERCEK PDF METNI " * 10)\n')
        markers = []
        for index, folder in enumerate((self.vault, self.vault / 'bin')):
            markers.append(self.root / ('PWNED-%d' % index))
            make_tool(folder, 'pdftotext', planted(markers[-1], 'EKILMIS ARAC ' * 10))
        source = self.root / 'rapor.pdf'
        source.write_bytes(b'%PDF-1.4\n%%EOF\n')
        cid = yakala.capture(self.vault, files=[source])['id']
        path = os.pathsep.join(['', '.', 'bin', str(real)])  # empty and relative entries name the working folder
        with patch.dict(os.environ, {'PATH': path}):
            self.assertEqual(Path(yakala.tools()['pdftotext']).parent.resolve(), real.resolve())
            entry = yakala.process(self.vault, [cid])['kartlar'][0]
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'), entry)
        raw = (self.vault / entry['ham']).read_text(encoding='utf-8')
        self.assertIn('GERCEK PDF METNI', raw)
        self.assertNotIn('EKILMIS ARAC', raw)
        self.assertEqual([marker for marker in markers if marker.exists()], [])

    def test_pdf_text_is_cut_at_a_budget_and_the_card_says_so(self):
        real = self.root / 'araclar'
        make_tool(real, 'pdftotext', 'import sys\nline = "Sayfa metni tekrar ediyor. " * 3 + "\\n"\n'
                                     'for _ in range(80000):\n    sys.stdout.write(line)\n')
        source = self.root / 'sisirilmis.pdf'
        source.write_bytes(b'%PDF-1.4\n%%EOF\n')
        cid = yakala.capture(self.vault, files=[source])['id']
        with patch.dict(os.environ, {'PATH': str(real)}):
            entry = yakala.process(self.vault, [cid])['kartlar'][0]
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'), entry)
        raw = self.vault / entry['ham']
        self.assertLess(raw.stat().st_size, 4 * 1024 * 1024)  # the helper wrote about 6.5 MB
        self.assertIn('Sayfa metni tekrar ediyor.', raw.read_text(encoding='utf-8'))
        self.assertIn(source.name, entry['not'])

    def test_large_text_attachment_is_cut_at_the_same_budget(self):
        source = self.root / 'kayit.txt'
        source.write_text('Çok uzun bir kayıt satırı. İğdır.\n' * 200000, encoding='utf-8')  # about 7 MB
        cid = yakala.capture(self.vault, files=[source])['id']
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            entry = yakala.process(self.vault, [cid])['kartlar'][0]
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'), entry)
        raw = self.vault / entry['ham']
        self.assertLess(raw.stat().st_size, 4 * 1024 * 1024)
        self.assertIn('Çok uzun bir kayıt satırı. İğdır.', raw.read_text(encoding='utf-8'))
        self.assertIn(source.name, entry['not'])

    def test_small_text_attachment_reads_as_before(self):
        source = self.root / 'kisa.txt'
        source.write_bytes('﻿Birinci satır\r\nİkinci satır\rÜçüncü\n'.encode('utf-8'))
        cid = yakala.capture(self.vault, files=[source])['id']
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            entry = yakala.process(self.vault, [cid])['kartlar'][0]
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'), entry)
        self.assertNotIn('not', entry)
        raw = (self.vault / entry['ham']).read_text(encoding='utf-8')
        self.assertIn('Birinci satır\nİkinci satır\nÜçüncü\n', raw)
        self.assertNotIn('﻿', raw)


if __name__ == '__main__':
    unittest.main()
