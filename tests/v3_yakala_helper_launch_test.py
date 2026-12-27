import json
import os
from pathlib import Path
import re
import sys
from unittest.mock import patch

from v3_yakala_helpers import (NO_TOOLS, WINDOWS, YakalaCase, approved_test_state, docx_bytes, fake_dns, helper_starts,
                               yakala)

VIDEO = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
PAGE = 'https://example.com/makale'
PDF = b'%PDF-1.4\n%%EOF\n'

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

class Launches:
    def __init__(self, answer):
        self.calls, self.answer = [], answer

    def record(self, argv, cwd, env):
        entries = sorted(str(Path(top, name).relative_to(cwd)) for top, folders, files in os.walk(cwd)
                         for name in folders + files) if cwd else None
        config = Path(argv[argv.index('--config-locations') + 1]).read_text(encoding='utf-8') \
            if '--config-locations' in argv else None  # it lives only as long as the helper run
        self.calls.append({'argv': argv, 'cwd': cwd, 'entries': entries, 'config': config})
        return self.answer(argv)

    def patch(self):
        return helper_starts(self.record)

class HelperLaunchTest(YakalaCase):
    def setUp(self):
        super().setUp()
        here = os.getcwd()
        os.chdir(self.vault)  # `python3 beyin.py yakala isle`, as the skill tells the agent
        self.addCleanup(os.chdir, here)

    def assert_private_folder(self, call, entries=()):
        self.assertIsNotNone(call['cwd'], call['argv'])
        folder = Path(call['cwd']).resolve()
        self.assertFalse(folder.is_relative_to(self.vault), call)
        self.assertEqual(call['entries'], sorted(entries), call)

    def files(self, *sources, pdf=None):
        cid = yakala.capture(self.vault, files=sources)['id']
        return self.isle(cid, dict(NO_TOOLS, pdftotext=pdf))

    def test_ytdlp_ignores_a_config_file_in_the_vault_and_keeps_the_guard(self):
        (self.vault / 'yt-dlp.conf').write_text('--proxy ""\n--exec "touch PWNED"\n', encoding='utf-8')
        video = {'id': 'dQw4w9WgXcQ', 'language': 'en', 'subtitles': {'en': [{'ext': 'vtt'}]}, 'automatic_captions': {}}
        def answer(argv):
            return (0, json.dumps(video), '') if '-J' in argv else (1, '', '')
        launches = Launches(answer)
        card = yakala.find_card(self.vault, yakala.capture(self.vault, url=VIDEO)['id'])
        helpers = dict(NO_TOOLS, yt_dlp=str(self.root / 'bin' / 'yt-dlp'), whisper=str(self.root / 'bin' / 'whisper'))
        with fake_dns(), launches.patch():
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
                # The guard is yt-dlp's --proxy through its private config file: its URL carries the
                # run's login, which must stay off the command line (s29).
                self.assertNotIn('--proxy', argv)
                self.assertRegex(call['config'], r'^--proxy http://yakala:[0-9a-f]{48}@127\.0\.0\.1:\d+\n$')
                self.assertFalse(any(call['config'].split(':')[2].split('@')[0] in part for part in argv))
                self.assertLess(argv.index('--ignore-config'), argv.index('--config-locations'))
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
        with fake_dns(), launches.patch(), \
                patch.object(yakala, '_fetch_html', return_value=None):
            text, method, _ = yakala.extract(self.vault, card, helpers, info={}, state=approved_test_state(self))
        self.assertEqual(method, 'defuddle')
        self.assertIn('Makale metni', text)
        self.assertEqual(len(launches.calls), 1, launches.calls)
        call = launches.calls[0]
        # npm walks up from the working folder to the first one with node_modules or package.json;
        # an empty node_modules stops it there. `--prefix` would also move npm's global config.
        self.assert_private_folder(call, ['node_modules'])  # and nothing inside it
        self.assertNotIn('--prefix', call['argv'])

    def test_only_trusted_pdf_helper_runs_and_returns_utf8(self):
        real = self.root / 'Program Files' / 'tools'
        text = 'Kira sözleşmesi: ığdır şubesi, İSTANBUL, ödeme günü ayın üçü'
        make_tool(real, 'pdftotext', 'import sys\na = sys.argv\nassert a[-1] == "-" and a[-2].endswith(".pdf")\n'
                  'sys.stdout.buffer.write(%a.encode(a[a.index("-enc") + 1]))\n' % text)
        marker = self.root / 'planted'
        for directory in (self.vault, self.vault / 'bin'):
            make_tool(directory, 'pdftotext', 'from pathlib import Path\nPath(%r).touch()\n' % str(marker))
        with patch.dict(os.environ, PATH=os.pathsep.join(['', '.', 'bin', str(real)])):
            pdf = yakala.tools()['pdftotext']
            self.assertEqual(Path(pdf).parent.resolve(), real.resolve())
            self.assertIn(text, self.files(self.file('sozlesme.pdf', PDF), pdf=pdf)[1])
        self.assertFalse(marker.exists())

    def test_cut_text_exhausts_the_budget_even_after_normalization(self):
        for case, data in [('crlf', ('Windows satırı, Iğdır.\r\n' * 100).encode()),
                           ('bom', b'\xef\xbb\xbf' + b'a' * 1024), ('split', b'a' + 'ğ'.encode() * 600)]:
            with patch.object(yakala, 'FILE_TEXT_LIMIT', 1024), patch.object(yakala, '_run') as run:
                entry, raw = self.files(self.file(case + '.txt', data), self.file(case + '.pdf', PDF), pdf='pdftotext')
            run.assert_not_called()
            self.assertIn('output_text_limit', entry['not'])
            self.assertIn('Iğdır' if case == 'crlf' else 'aaa' if case == 'bom' else 'ğ', raw)
            self.assertNotIn('\ufffd', raw)

    def test_pdf_flood_stops_at_the_shared_limit(self):
        for case, data in [('blank', b' \n'), ('split', 'ğ'.encode())]:
            folder = self.root / case
            counter = self.root / (case + '.count')
            code = 'import sys\nopen(%r, "a").write("x")\n' % str(counter)
            code += 'sys.stdout.buffer.write(%r + %r * 200000)\n' % (b'' if case == 'blank' else b'a', data)
            pdf = make_tool(folder, 'pdftotext', code)
            with patch.object(yakala, 'FILE_TEXT_LIMIT', 65536):
                entry, raw = self.files(self.file(case + '.pdf', PDF), self.file(case + '2.pdf', PDF), pdf=str(pdf))
            self.assertEqual(counter.read_text(), 'x')
            self.assertIn(case + '.pdf: output_text_limit', entry['not'])
            self.assertIn('okunmayan 1 dosya', entry['not'])
            if case == 'split':
                self.assertIn('ğ', raw)
                self.assertLess(len(raw.encode()), 70000)

    def test_duplicate_attachment_and_expired_deadline_do_not_start_another_process(self):
        saved = yakala.capture(self.vault, files=[self.file('fatura.pdf', PDF), self.file('son.pdf', PDF)])
        path = self.vault / saved['path']
        text = re.sub(r'^- \[\[[^\]]+\]\]$', lambda m: (m.group() + '\n') * 2, path.read_text(encoding='utf-8'), flags=re.M)
        path.write_text(text, encoding='utf-8')
        with patch.object(yakala, '_run', return_value=(0, 'Ödeme günü', '')) as run:
            _, raw = self.isle(saved['id'], dict(NO_TOOLS, pdftotext='pdftotext'))
        self.assertEqual((run.call_count, raw.count('## fatura.pdf')), (2, 1))
        with patch.object(yakala, '_card_clock', side_effect=range(0, 10**6, 200)), \
                patch.object(yakala, '_run', return_value=(0, 'Ödeme günü', '')) as run:
            entry, _ = self.files(self.file('bir.pdf', PDF), self.file('iki.pdf', PDF), pdf='pdftotext')
        run.assert_called_once()
        self.assertIn('time_limit', entry['not'])

    def test_docx_attachments_share_the_budget(self):
        data = docx_bytes('<w:p><w:r><w:t>Belge paragrafı uzun bir satır.</w:t></w:r></w:p>' * 30)
        with patch.object(yakala, 'FILE_TEXT_LIMIT', 1500):
            entry, raw = self.files(*(self.file(f'belge{i}.docx', data) for i in range(3)))
        self.assertIn('Belge paragrafı', raw)
        self.assertIn('output_text_limit', entry['not'])
