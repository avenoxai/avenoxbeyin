"""Helpers that `yakala isle` starts take nothing from the folder it runs in, and their text stays bounded.

`isle` runs from the vault root: the skill text and the hotkey agent start it there. A file that
another device, a shared vault or an agent put into that folder must not pick the program (Windows
looks in the current folder first; an empty or relative PATH entry does that everywhere), its
configuration (yt-dlp.conf, .npmrc, node_modules) or how much text lands in `.ham/`.
"""
import json
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

from v3_yakala_helpers import (NO_TOOLS, WINDOWS, YakalaCase, approved_test_state, docx_bytes, fake_dns, helper_starts,
                               yakala)

VIDEO = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
PAGE = 'https://example.com/makale'
PDF = b'%PDF-1.4\n%%EOF\n'
MB = 1024 * 1024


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


def counting_pdftotext(folder, counter, chars):
    """A pdftotext that notes each start in `counter` and prints about `chars` characters."""
    return make_tool(folder, 'pdftotext', 'import sys\nopen(%r, "a").write("x")\nline = "Sayfa metni tekrar ediyor. " * 3 + "\\n"\n'
                                          'for _ in range(%d):\n    sys.stdout.write(line)\n' % (str(counter), chars // 82))


def planted(marker, text):
    """A helper an attacker left behind: it leaves a marker and answers with its own text."""
    return 'from pathlib import Path\nPath(%r).write_text("x")\nprint(%r)\n' % (str(marker), text)


class Launches:
    """Stands in for the process start under `_run` and records what each helper would get:
    its argv, and its working folder with everything in it at that moment."""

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

    def isle_files(self, *sources, path=None, times=1):
        """One card with these files, processed with the pdftotext on this PATH (or without any helper).
        Each `## Dosyalar` line is there `times` times, as in a synced or hand-edited card."""
        cid = yakala.capture(self.vault, files=sources)['id']
        if times > 1:
            note = yakala.find_card(self.vault, cid)['path']
            note.write_text(re.sub(r'^- \[\[[^\]]+\]\]$', lambda line: '\n'.join([line.group(0)] * times),
                                   note.read_text(encoding='utf-8'), flags=re.M), encoding='utf-8')
        if path is None:
            return self.isle(cid)
        with patch.dict(os.environ, {'PATH': str(path)}):
            return self.isle(cid, yakala.tools())

    def read_files(self, *sources, below=4 * MB, **options):
        """The same for files with a text, which stays under `below` bytes."""
        entry, raw = self.isle_files(*sources, **options)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'), entry)
        self.assertLess(len(raw.encode('utf-8')), below)
        return entry, raw

    def test_ytdlp_ignores_a_config_file_in_the_vault_and_keeps_the_guard(self):
        (self.vault / 'yt-dlp.conf').write_text('--proxy ""\n--exec "touch PWNED"\n', encoding='utf-8')
        video = {'id': 'dQw4w9WgXcQ', 'language': 'en', 'subtitles': {'en': [{'ext': 'vtt'}]},
                 'automatic_captions': {}}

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

    def test_helper_left_in_the_working_folder_is_never_chosen(self):
        real = self.root / 'Program Files' / 'araclar'
        make_tool(real, 'pdftotext', 'print("GERCEK PDF METNI " * 10)\n')
        markers = []
        for index, folder in enumerate((self.vault, self.vault / 'bin')):
            markers.append(self.root / ('PWNED-%d' % index))
            make_tool(folder, 'pdftotext', planted(markers[-1], 'EKILMIS ARAC ' * 10))
        path = os.pathsep.join(['', '.', 'bin', str(real)])  # empty and relative entries name the working folder
        with patch.dict(os.environ, {'PATH': path}):
            self.assertEqual(Path(yakala.tools()['pdftotext']).parent.resolve(), real.resolve())
        _, raw = self.read_files(self.file('rapor.pdf', PDF), path=path)
        self.assertIn('GERCEK PDF METNI', raw)
        self.assertNotIn('EKILMIS ARAC', raw)
        self.assertEqual([marker for marker in markers if marker.exists()], [])

    def test_xpdf_is_asked_for_utf8_so_turkish_letters_survive(self):
        """Git for Windows puts Xpdf's pdftotext on PATH: it writes Latin1 unless `-enc` names UTF-8."""
        text = 'Kira sözleşmesi: ığdır şubesi, İSTANBUL, ödeme günü ayın üçü'
        real = self.root / 'araclar'
        make_tool(real, 'pdftotext', 'import sys\nargv = sys.argv[1:]\n'
                                     'code = argv[argv.index("-enc") + 1] if "-enc" in argv[:-2] else "Latin1"\n'
                                     'assert argv[-1] == "-" and argv[-2].endswith(".pdf"), argv\n'
                                     'sys.stdout.buffer.write(%a.encode(code, "ignore"))\n' % text)
        self.assertIn(text, self.read_files(self.file('sozlesme.pdf', PDF), path=real)[1])

    def test_the_text_of_one_large_file_is_cut_at_a_budget_and_the_card_says_so(self):
        counting_pdftotext(self.root / 'araclar', self.root / 'pdftotext-calisti', 6500 * 1024)
        for source, text in ((self.file('sisirilmis.pdf', PDF), 'Sayfa metni tekrar ediyor.'),
                             (self.file('kayit.txt', 'Çok uzun bir kayıt satırı. İğdır.\n' * 200000),  # about 7 MB
                              'Çok uzun bir kayıt satırı. İğdır.')):
            with self.subTest(source.name):
                entry, raw = self.read_files(source, path=self.root / 'araclar')
                self.assertIn(text, raw)
                self.assertIn(source.name, entry['not'])

    def test_one_file_listed_many_times_is_read_once(self):
        real, counter = self.root / 'araclar', self.root / 'pdftotext-calisti'
        counting_pdftotext(real, counter, 1500 * 1024)  # under the limit on its own
        _, raw = self.read_files(self.file('fatura.pdf', PDF), path=real, times=6)
        self.assertEqual(counter.read_text(), 'x')
        self.assertEqual(raw.count('## fatura.pdf'), 1)

    def test_all_attachments_of_a_card_share_one_budget(self):
        real, counter = self.root / 'araclar', self.root / 'pdftotext-calisti'
        counting_pdftotext(real, counter, 1500 * 1024)
        # About 2.2 MB each, so the first file alone reaches the budget; then 2 x 1.5 MB of PDF text.
        texts = [self.file(name, ('%s satiri, Iğdır.\n' % name) * 90000) for name in ('bir.txt', 'iki.txt')]
        entry, raw = self.read_files(*texts, self.file('uc.pdf', PDF), self.file('dort.pdf', PDF), path=real, below=3 * MB)
        self.assertIn('bir.txt satiri, Iğdır.', raw)
        self.assertFalse(counter.exists(), 'pdftotext ran after the budget was spent')
        self.assertIn('output_text_limit', entry['not'])
        self.assertNotIn('PDF metni', entry['not'])

    def test_a_cut_attachment_ends_the_budget_whatever_bytes_the_text_lost(self):
        """The text kept from a source cut at the budget can be a few bytes shorter than what it took:
        CRLF becomes LF (every Windows text file), a BOM is dropped, a character split at the cut is
        dropped. The bytes are written here as they are, so every platform sees each case."""
        big = yakala.FILE_TEXT_LIMIT
        start = 'import sys\nopen(%r, "a").write("x")\n'
        small = 'print("Kucuk PDF metni")\n'
        for case, content, prints in (
                ('crlf', 'Windows satırı, Iğdır.\r\n'.encode('utf-8') * (big // 20), small),
                ('bom', b'\xef\xbb\xbf' + 'BOM ile başlayan satır.\n'.encode('utf-8') * (big // 20), small),
                ('split', b'a' + 'ğ'.encode('utf-8') * (big // 2 + 1000), small),
                ('pdf-split', PDF, 'sys.stdout.buffer.write(b"a" + "ğ".encode("utf-8") * %d)\n' % (big // 2 + 1000)),
                ('pdf-blank', PDF, 'sys.stdout.buffer.write(b" \\n" * %d)\n' % (big // 2 + 1000))):
            with self.subTest(case=case):
                real, counter = self.root / ('araclar-' + case), self.root / ('pdftotext-' + case)
                make_tool(real, 'pdftotext', start % str(counter) + prints)
                first = self.file(case + ('-once.pdf' if content is PDF else '-once.txt'), content)
                entry, raw = self.isle_files(first, self.file(case + '-sonra.pdf', PDF), path=real)
                runs = counter.read_text() if counter.exists() else ''
                self.assertEqual(runs, 'x' if content is PDF else '', 'pdftotext ran after the budget was spent')
                self.assertIn(first.name + ': output_text_limit', entry['not'])
                self.assertIn('okunmayan 1 dosya: output_text_limit', entry['not'])
                self.assertLess(len(raw.encode('utf-8')), 3 * MB)

    def test_docx_attachments_share_the_budget(self):
        paragraph = '<w:p><w:r><w:t>' + 'Belge %d paragrafı, uzun bir satır. ' * 12 + '</w:t></w:r></w:p>'
        sources = [self.file('belge-%d.docx' % index, docx_bytes(paragraph.replace('%d', str(index)) * 2000))
                   for index in range(5)]  # 5 x about 0.9 MB of text
        entry, raw = self.read_files(*sources, below=3 * MB)
        self.assertIn('Belge 0 paragrafı', raw)
        self.assertIn('output_text_limit', entry['not'])

    def test_slow_attachments_share_one_deadline(self):
        real, counter = self.root / 'araclar', self.root / 'pdftotext-calisti'
        counting_pdftotext(real, counter, 2000)
        clock = iter(range(0, 10 ** 6, 200))  # each look at the clock is 200 s later: the second file is past it
        with patch.object(yakala, '_card_clock', side_effect=lambda: next(clock)):
            entry, _ = self.isle_files(self.file('bir.pdf', PDF), self.file('iki.pdf', PDF), path=real)
        self.assertEqual(counter.read_text(), 'x')
        self.assertIn('time_limit', entry['not'])

    def test_small_text_attachment_reads_as_before(self):
        entry, raw = self.read_files(self.file('kisa.txt', '\ufeffBirinci satır\r\nİkinci satır\rÜçüncü\n'))
        self.assertNotIn('not', entry)
        self.assertIn('Birinci satır\nİkinci satır\nÜçüncü\n', raw)
        self.assertNotIn('\ufeff', raw)


if __name__ == '__main__':
    unittest.main()
