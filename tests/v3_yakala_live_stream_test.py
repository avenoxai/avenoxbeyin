"""A live or upcoming YouTube stream is never downloaded on the audio path of `yakala isle`: it never ends.

The metadata yt-dlp already wrote says when a video is live; without that metadata yt-dlp is told to
skip live videos itself. Either way the card says why there is no audio transcript.
"""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from v3_yakala_helpers import NO_TOOLS, YakalaCase, fake_dns, helper_starts, yakala

VIDEO = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
SKIPPED = '[download] Canli Yayin does not pass filter (!is_live), skipping ..\n'


class Helpers:
    """Stands in for the process start under `_run`: yt-dlp answers from `info`, a download writes
    the audio file it was asked for (or reports yt-dlp's match-filter skip) and Whisper writes text."""

    def __init__(self, info):
        self.info, self.calls = info, []

    def answer(self, argv, cwd, env):
        self.calls.append(argv)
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
            live = self.info is None or self.info.get('is_live') or self.info.get('live_status') in ('is_live', 'is_upcoming')
            if live and '--match-filter' in argv:
                return 0, SKIPPED, ''
            template = argv[argv.index('-o') + 1]
            Path(template.replace('%(ext)s', 'm4a')).write_bytes(b'ses')
            return 0, '', ''
        return 1, '', ''

    def downloads(self):
        return [argv for argv in self.calls if 'bestaudio/best' in argv]

    def transcriptions(self):
        return [argv for argv in self.calls if Path(argv[0]).name == 'whisper']


class LiveStreamTest(YakalaCase):
    def process(self, info):
        helpers = Helpers(info)
        card = yakala.find_card(self.vault, yakala.capture(self.vault, url=VIDEO)['id'])
        found = dict(NO_TOOLS, yt_dlp=str(self.root / 'bin' / 'yt-dlp'), whisper=str(self.root / 'bin' / 'whisper'))
        with fake_dns(), patch('urllib.request.getproxies', return_value={}), helper_starts(helpers.answer):
            result = yakala.extract(self.vault, card, found, allow_audio=True, info={})
        return helpers, result

    def assert_refused(self, helpers, result):
        text, method, note = result
        self.assertEqual(helpers.transcriptions(), [], helpers.calls)
        self.assertIsNone(text)
        self.assertIsNone(method)
        self.assertIn('Canli ya da henuz baslamamis yayin; ses indirilmedi.', note or '')

    def test_a_live_or_upcoming_stream_is_not_downloaded(self):
        for live, status in (True, 'is_live'), (False, 'is_upcoming'):
            with self.subTest(status):
                helpers, result = self.process({'id': 'dQw4w9WgXcQ', 'is_live': live, 'live_status': status,
                                                'subtitles': {}, 'automatic_captions': {}})
                self.assertEqual(helpers.downloads(), [], helpers.calls)
                self.assert_refused(helpers, result)

    def test_without_metadata_yt_dlp_itself_skips_a_live_stream(self):
        helpers, result = self.process(None)
        downloads = helpers.downloads()
        self.assertEqual(len(downloads), 1, helpers.calls)
        argv = downloads[0]
        self.assertIn('--match-filter', argv)
        self.assertEqual(argv[argv.index('--match-filter') + 1], '!is_live & live_status!=?is_upcoming')
        self.assertLess(argv.index('--match-filter'), argv.index('--'))
        self.assert_refused(helpers, result)

    def test_an_ordinary_video_without_subtitles_is_still_transcribed(self):
        for live_status in ('not_live', 'was_live', None):
            with self.subTest(live_status=live_status):
                info = {'id': 'dQw4w9WgXcQ', 'subtitles': {}, 'automatic_captions': {}}
                if live_status:
                    info.update(is_live=False, live_status=live_status)
                helpers, (text, method, note) = self.process(info)
                self.assertEqual(len(helpers.downloads()), 1, helpers.calls)
                self.assertEqual(len(helpers.transcriptions()), 1, helpers.calls)
                self.assertEqual(method, 'ses-whisper')
                self.assertIn('Yaziya dokulen konusma metni.', text)
                self.assertNotIn('Canli', note or '')


if __name__ == '__main__':
    unittest.main()
