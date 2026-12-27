"""Helpers that `yakala isle` starts: what they may read, how much they may write, and when they end.

`isle` runs from the vault root: the skill text and the hotkey agent start it there. A file that
another device, a shared vault or an agent put into that folder must not pick the program (Windows
looks in the current folder first; an empty or relative PATH entry does that everywhere), its
configuration (yt-dlp.conf, .npmrc, node_modules) or how much text lands in `.ham/`.
"""
import io
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
from v3_package_helpers import inherited_env, isolate_user_state  # noqa: E402
from v3_yakala_defuddle_consent_test import approved_test_state  # noqa: E402

isolate_user_state(yakala)  # card locks stay out of the real user state root

POSIX = os.name != 'nt'
WINDOWS = os.name == 'nt' and sys.platform == 'win32'
VIDEO = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
PAGE = 'https://example.com/makale'
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]
NO_TOOLS = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}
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


def docx_bytes(paragraph, count):
    stream = io.BytesIO()
    body = '<w:p><w:r><w:t>%s</w:t></w:r></w:p>' % paragraph * count
    with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                         'wordprocessingml/2006/main"><w:body>%s</w:body></w:document>' % body)
    return stream.getvalue()


def planted(marker, text):
    """A helper an attacker left behind: it leaves a marker and answers with its own text."""
    return 'from pathlib import Path\nPath(%r).write_text("x")\nprint(%r)\n' % (str(marker), text)


class Launches:
    """Stands in for the process start under `_run` and records what each helper would get:
    its argv, and its working folder with everything in it at that moment."""

    def __init__(self, answer):
        self.calls, self.answer = [], answer

    def record(self, command, cwd):
        entries = sorted(str(Path(top, name).relative_to(cwd)) for top, folders, files in os.walk(cwd)
                         for name in folders + files) if cwd else None
        argv = [str(part) for part in command]
        config = Path(argv[argv.index('--config-locations') + 1]).read_text(encoding='utf-8') \
            if '--config-locations' in argv else None  # it lives only as long as the helper run
        self.calls.append({'argv': argv, 'cwd': cwd, 'entries': entries, 'config': config})
        return self.answer(argv)

    def patch(self):
        if WINDOWS:
            def windows(command, timeout, cwd, env, *args, **kwargs):
                return self.record(command, cwd)
            return patch.object(yakala, '_windows_run', side_effect=windows)

        def posix(command, **kwargs):
            code, out, err = self.record(command, kwargs.get('cwd'))
            return yakala.subprocess.CompletedProcess(command, code, out.encode(), err.encode())
        return patch.object(yakala.subprocess, 'run', side_effect=posix)


class VideoHelpers(Launches):
    """yt-dlp answers from `info`, a download writes the audio file it was asked for (or reports
    yt-dlp's match-filter skip) and Whisper writes text."""

    def __init__(self, info):
        super().__init__(self.run)
        self.info = info

    def run(self, argv):
        name = Path(argv[0]).name
        if name == 'whisper':
            folder = Path(argv[argv.index('--output_dir') + 1])
            (folder / 'ses.txt').write_text('Yaziya dokulen konusma metni.', encoding='utf-8')
            return 0, '', ''
        if '-J' in argv:
            return (0, json.dumps(self.info), '') if self.info is not None else (1, '', 'ERROR: istek basarisiz')
        if '--sub-langs' in argv:
            return 1, '', ''
        if 'bestaudio/best' in argv:
            status = (self.info or {'live_status': 'is_live'}).get('live_status')
            live = status in ('is_live', 'is_upcoming')
            if live and '--match-filter' in argv:
                return 0, '[download] Canli Yayin does not pass filter (!is_live), skipping ..\n', ''
            template = argv[argv.index('-o') + 1]
            Path(template.replace('%(ext)s', 'm4a')).write_bytes(b'ses')
            return 0, '', ''
        return 1, '', ''

    def downloads(self):
        return [call['argv'] for call in self.calls if 'bestaudio/best' in call['argv']]

    def transcriptions(self):
        return [call['argv'] for call in self.calls if Path(call['argv'][0]).name == 'whisper']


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

    def source(self, name, data=PDF):
        path = self.root / name
        path.write_bytes(data)
        return path

    def process(self, cid, path=None):
        """(entry, raw file) of `isle` for one card; `path` is the PATH to find helpers on, None means no helper."""
        with patch.dict(os.environ, {'PATH': str(path)}) if path else \
                patch.object(yakala, 'tools', return_value=NO_TOOLS):
            entry = yakala.process(self.vault, [cid])['kartlar'][0]
        return entry, self.vault / entry['ham'] if entry.get('ham') else None

    def extracted(self, *files, path=None):
        """The entry and raw file of a new card with these files, which must have given text."""
        entry, raw = self.process(yakala.capture(self.vault, files=list(files))['id'], path)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'), entry)
        return entry, raw

    def assert_private_folder(self, call, entries=()):
        self.assertIsNotNone(call['cwd'], call['argv'])
        folder = Path(call['cwd']).resolve()
        self.assertFalse(folder.is_relative_to(self.vault), call)
        self.assertEqual(call['entries'], sorted(entries), call)

    def repeat_links(self, cid, times):
        """The card's `## Dosyalar` lines, each written `times` times: a synced or hand-edited card."""
        note = self.vault / yakala.find_card(self.vault, cid)['path']
        text = note.read_text(encoding='utf-8')
        note.write_text(re.sub(r'^- \[\[[^\]]+\]\]$', lambda line: '\n'.join([line.group(0)] * times), text,
                               flags=re.M), encoding='utf-8')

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
        with patch.object(socket, 'getaddrinfo', return_value=PUBLIC), launches.patch(), \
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
        _entry, raw = self.extracted(self.source('rapor.pdf'), path=path)
        raw = raw.read_text(encoding='utf-8')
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
        _entry, raw = self.extracted(self.source('sozlesme.pdf'), path=real)
        self.assertIn(text, raw.read_text(encoding='utf-8'))

    def test_long_attachment_text_is_cut_at_a_budget_and_the_card_says_so(self):
        real = self.root / 'araclar'
        counting_pdftotext(real, self.root / 'pdftotext-calisti', 6500 * 1024)
        text = 'Çok uzun bir kayıt satırı. İğdır.\n'
        large = self.source('kayit.txt', (text * 200000).encode('utf-8'))  # about 7 MB
        for source, path, line in ((self.source('sisirilmis.pdf'), real, 'Sayfa metni tekrar ediyor.'),
                                   (large, None, text)):
            with self.subTest(source=source.name):
                entry, raw = self.extracted(source, path=path)
                self.assertLess(raw.stat().st_size, 4 * MB)
                self.assertIn(line, raw.read_text(encoding='utf-8'))
                self.assertIn(source.name, entry['not'])

    def test_one_file_listed_many_times_is_read_once(self):
        real, counter = self.root / 'araclar', self.root / 'pdftotext-calisti'
        counting_pdftotext(real, counter, 1500 * 1024)  # under the limit on its own
        cid = yakala.capture(self.vault, files=[self.source('fatura.pdf')])['id']
        self.repeat_links(cid, 6)
        entry, raw = self.process(cid, real)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'), entry)
        self.assertEqual(counter.read_text(), 'x')
        self.assertLess(raw.stat().st_size, 4 * MB)
        self.assertEqual(raw.read_text(encoding='utf-8').count('## fatura.pdf'), 1)

    def test_all_attachments_of_a_card_share_one_budget(self):
        real, counter = self.root / 'araclar', self.root / 'pdftotext-calisti'
        counting_pdftotext(real, counter, 1500 * 1024)
        # about 2.2 MB each, so the first file alone reaches the budget
        texts = [self.source(name, (('%s satiri, Iğdır.\n' % name) * 90000).encode('utf-8'))
                 for name in ('bir.txt', 'iki.txt')]
        entry, raw = self.extracted(*texts, self.source('uc.pdf'), self.source('dort.pdf'), path=real)
        self.assertLess(raw.stat().st_size, 3 * MB)  # 2 x 2.2 MB of text + 2 x 1.5 MB of PDF text
        self.assertIn('bir.txt satiri, Iğdır.', raw.read_text(encoding='utf-8'))
        self.assertFalse(counter.exists(), 'pdftotext ran after the budget was spent')
        self.assertIn('output_text_limit', entry['not'])
        self.assertNotIn('PDF metni', entry['not'])

    def test_a_cut_attachment_ends_the_budget_whatever_bytes_the_text_lost(self):
        """The text kept from a source cut at the budget can be a few bytes shorter than what it took:
        CRLF becomes LF (every Windows text file), a BOM is dropped, a character split at the cut is
        dropped. The bytes are written here as they are, so every platform sees each case."""
        big = yakala.FILE_TEXT_LIMIT
        texts = {'crlf': 'Windows satırı, Iğdır.\r\n'.encode('utf-8') * (big // 20),
                 'bom': b'\xef\xbb\xbf' + 'BOM ile başlayan satır.\n'.encode('utf-8') * (big // 20),
                 'split': b'a' + 'ğ'.encode('utf-8') * (big // 2 + 1000)}
        start = 'import sys\nopen(%r, "a").write("x")\n'
        prints = {'pdf-split': 'sys.stdout.buffer.write(b"a" + "ğ".encode("utf-8") * %d)\n' % (big // 2 + 1000),
                  'pdf-blank': 'sys.stdout.buffer.write(b" \\n" * %d)\n' % (big // 2 + 1000)}
        for case in list(texts) + list(prints):
            with self.subTest(case=case):
                real, counter = self.root / ('araclar-' + case), self.root / ('pdftotext-' + case)
                make_tool(real, 'pdftotext', start % str(counter) + prints.get(case, 'print("Kucuk PDF metni")\n'))
                first = self.source(case + '-once' + ('.pdf' if case in prints else '.txt'), texts.get(case, PDF))
                cid = yakala.capture(self.vault, files=[first, self.source(case + '-sonra.pdf')])['id']
                entry, raw = self.process(cid, real)
                runs = counter.read_text() if counter.exists() else ''
                self.assertEqual(runs, 'x' if case in prints else '', 'pdftotext ran after the budget was spent')
                self.assertIn(first.name + ': output_text_limit', entry['not'])
                self.assertIn('okunmayan 1 dosya: output_text_limit', entry['not'])
                if raw:
                    self.assertLess(raw.stat().st_size, 3 * MB)

    def test_docx_attachments_share_the_budget(self):
        documents = [docx_bytes('Belge %d paragrafı, uzun bir satır. ' % index * 12, 2000) for index in range(5)]
        entry, raw = self.extracted(*(self.source('belge-%d.docx' % index, data)  # about 0.9 MB of text each
                                      for index, data in enumerate(documents)))
        self.assertLess(raw.stat().st_size, 3 * MB)
        self.assertIn('Belge 0 paragrafı', raw.read_text(encoding='utf-8'))
        self.assertIn('output_text_limit', entry['not'])

    def test_slow_attachments_share_one_deadline(self):
        real, counter = self.root / 'araclar', self.root / 'pdftotext-calisti'
        counting_pdftotext(real, counter, 2000)
        cid = yakala.capture(self.vault, files=[self.source('bir.pdf'), self.source('iki.pdf')])['id']
        clock = iter(range(0, 10 ** 6, 200))  # each look at the clock is 200 s later: the second file is past it
        with patch.object(yakala, '_card_clock', side_effect=lambda: next(clock)):
            entry, _raw = self.process(cid, real)
        self.assertEqual(counter.read_text(), 'x')
        self.assertIn('time_limit', entry['not'])

    def test_small_text_attachment_reads_as_before(self):
        entry, raw = self.extracted(self.source('kisa.txt', b'\xef\xbb\xbf' +
                                                'Birinci satır\r\nİkinci satır\rÜçüncü\n'.encode('utf-8')))
        self.assertNotIn('not', entry)
        text = raw.read_text(encoding='utf-8')
        self.assertIn('Birinci satır\nİkinci satır\nÜçüncü\n', text)
        self.assertNotIn('\ufeff', text)


class LiveStreamTest(unittest.TestCase):
    """A live stream never ends: its audio download ran until the helper budget (900 s) was spent, for nothing."""

    def process(self, **info):
        """Extract a new video card whose metadata says `info`; without any, yt-dlp gives no metadata."""
        if info:
            info.update(id='dQw4w9WgXcQ', subtitles={}, automatic_captions={})
        helpers = VideoHelpers(info or None)
        with tempfile.TemporaryDirectory(prefix='yakala-canli-') as root:
            card = yakala.find_card(root, yakala.capture(root, url=VIDEO)['id'])
            found = dict(NO_TOOLS, yt_dlp=str(Path(root, 'bin/yt-dlp')), whisper=str(Path(root, 'bin/whisper')))
            with patch.object(socket, 'getaddrinfo', return_value=PUBLIC), \
                    patch('urllib.request.getproxies', return_value={}), helpers.patch():
                return helpers, yakala.extract(root, card, found, allow_audio=True, info={})

    def test_a_live_or_upcoming_stream_is_not_downloaded(self):
        for info in ({'is_live': True, 'live_status': 'is_live'}, {'is_live': False, 'live_status': 'is_upcoming'}, {}):
            with self.subTest(info=info):
                helpers, (text, method, note) = self.process(**info)
                downloads = helpers.downloads()
                self.assertEqual(len(downloads), 0 if info else 1, helpers.calls)
                for argv in downloads:  # no metadata: yt-dlp is told to skip a live stream itself
                    self.assertEqual(argv[argv.index('--match-filter') + 1], '!is_live & live_status!=?is_upcoming')
                    self.assertLess(argv.index('--match-filter'), argv.index('--'))
                self.assertEqual(helpers.transcriptions(), [], helpers.calls)
                self.assertEqual((text, method), (None, None))
                self.assertIn('Canli ya da henuz baslamamis yayin; ses indirilmedi.', note or '')

    def test_an_ordinary_video_without_subtitles_is_still_transcribed(self):
        for info in ({'is_live': False, 'live_status': 'not_live'}, {'is_live': False, 'live_status': 'was_live'},
                     {'title': 'Video'}):
            with self.subTest(info=info):
                helpers, (text, method, note) = self.process(**info)
                self.assertEqual(len(helpers.downloads()), 1, helpers.calls)
                self.assertEqual(len(helpers.transcriptions()), 1, helpers.calls)
                self.assertEqual(method, 'ses-whisper')
                self.assertIn('Yaziya dokulen konusma metni.', text)
                self.assertNotIn('Canli', note or '')


# The descendant: beats into a file until it is stopped (at most about a minute).
BEAT = textwrap.dedent('''\
    import sys, time
    for count in range(3000):
        with open(sys.argv[1], 'w') as beat:
            beat.write(str(count))
        time.sleep(0.02)
''')

# The helper: starts the descendant the way npx starts node or yt-dlp starts ffmpeg, waits for its
# first beat, records its session, then hangs, floods its output or exits.
HELPER = textwrap.dedent('''\
    import os, subprocess, sys, time
    mode, beat, beater, session = sys.argv[1:5]
    subprocess.Popen([sys.executable, '-I', beater, beat], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(400):
        if os.path.exists(beat):
            break
        time.sleep(0.05)
    with open(session, 'w') as out:
        out.write(str(os.getsid(0)) if hasattr(os, 'getsid') else '')
    if mode == 'flood':
        sys.stdout.write('x' * 200000)
        sys.stdout.flush()
    if mode in ('hang', 'flood'):
        time.sleep(120)
''')

# The engine: `yakala isle` in the middle of a long helper run.
ENGINE = textwrap.dedent('''\
    import signal, sys
    signal.signal(signal.SIGINT, signal.default_int_handler)
    sys.path.insert(0, sys.argv[1])
    import beyin_v3_yakala as yakala
    try:
        yakala._run(sys.argv[2:], timeout=120)
    except KeyboardInterrupt:
        sys.exit(130)
''')


class HelperGroupTest(unittest.TestCase):
    """What a helper started (npx's node, yt-dlp's ffmpeg, a Whisper worker) never outlives the helper run."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-grup-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.beat = self.root / 'beat'
        self.session = self.root / 'session'
        for name, code in (('beat.py', BEAT), ('helper.py', HELPER), ('engine.py', ENGINE)):
            (self.root / name).write_text(code, encoding='utf-8')

    def helper(self, mode):
        return [sys.executable, '-I', str(self.root / 'helper.py'), mode, str(self.beat),
                str(self.root / 'beat.py'), str(self.session)]

    def beating(self, window=0.4):
        before = self.beat.read_text() if self.beat.exists() else None
        time.sleep(window)
        return before != (self.beat.read_text() if self.beat.exists() else None)

    def assert_descendant_stopped(self):
        """The descendant beat before; within a generous budget it must stop for good."""
        self.assertTrue(self.beat.exists(), 'the helper never started its descendant')
        deadline = time.monotonic() + 20
        while self.beating():
            if time.monotonic() > deadline:
                self.fail('a helper descendant is still running after the helper run ended')

    def test_a_timeout_stops_the_whole_helper_tree(self):
        for timeout in (1, 4, 12):  # a slow machine needs longer to start the descendant
            with yakala._HelperNetwork(), self.assertRaises(subprocess.TimeoutExpired):
                yakala._run(self.helper('hang'), timeout=timeout)
            if self.beat.exists():
                break
        self.assert_descendant_stopped()

    def test_an_output_flood_stops_the_whole_helper_tree(self):
        with self.assertRaises(yakala._HelperOutputLimit):
            yakala._run(self.helper('flood'), timeout=60, limit=1000)
        self.assert_descendant_stopped()

    def test_a_finished_helper_leaves_nothing_running(self):
        code, _out, _err = yakala._run(self.helper('exit'), timeout=60)
        self.assertEqual(code, 0)
        self.assert_descendant_stopped()
        if hasattr(os, 'getsid'):  # a new session would put helpers out of reach of a closed terminal
            self.assertEqual(self.session.read_text(), str(os.getsid(0)))

    def engine(self):
        process = subprocess.Popen([sys.executable, '-I', str(self.root / 'engine.py'), str(SCRIPTS),
                                    *self.helper('hang')], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=inherited_env(PYTHONDONTWRITEBYTECODE='1'))
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 60
        while not self.beat.exists():
            if time.monotonic() > deadline or process.poll() is not None:
                self.fail('the engine never started its helper')
            time.sleep(0.05)
        return process

    @unittest.skipUnless(POSIX, 'on Windows the kill job closes with the engine')
    def test_ctrl_c_on_the_engine_stops_the_whole_helper_tree(self):
        engine = self.engine()
        engine.send_signal(signal.SIGINT)
        self.assertEqual(engine.wait(timeout=60), 130)
        self.assert_descendant_stopped()

    @unittest.skipUnless(POSIX, 'on Windows the kill job closes with the engine')
    def test_a_killed_engine_takes_its_helpers_with_it(self):
        engine = self.engine()
        engine.kill()
        engine.wait(timeout=60)
        self.assert_descendant_stopped()


if __name__ == '__main__':
    unittest.main()
