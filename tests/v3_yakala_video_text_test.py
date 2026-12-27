"""The text of a video: the spoken language, the caption track, broken captions and the audio fallback.

`npx defuddle`, `yt-dlp` and `whisper` are one stand-in script that never opens a socket.
"""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import itertools
import json
import os
from pathlib import Path
import random
import shlex
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import (
    ScratchDirectory, clean_environ, inherited_env, isolate_user_state, isolated_path, run_installer)
from v3_yakala_defuddle_consent_test import approved_test_state

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root

# Stands in for `npx defuddle`, `yt-dlp` and `whisper`. It answers from
# scenario.json next to it, logs every command line to calls.jsonl and never opens a socket. A subtitle
# request behaves like yt-dlp: --sub-langs is a comma list of regexes, a manual track wins over an
# automatic one of the same name, and each matching track becomes sub.<track>.vtt.
FAKE_TOOL = r'''
import json, re, sys
from pathlib import Path

here = Path(__file__).resolve().parent
name, args = sys.argv[1], sys.argv[2:]
scenario = json.loads((here / 'scenario.json').read_text(encoding='utf-8'))
with open(here / 'calls.jsonl', 'a', encoding='utf-8') as log:
    log.write(json.dumps([name] + args) + '\n')


def value(flag):
    return args[args.index(flag) + 1] if flag in args else None


def too_many():
    sys.stderr.write('ERROR: Unable to download video subtitles: HTTP Error 429: Too Many Requests\n')
    raise SystemExit(1)


if name == 'npx':
    answers = scenario.get('defuddle') or {}
    answer = answers.get(value('--lang') or '', answers.get(''))
    if not answer:
        raise SystemExit(1)
    sys.stdout.write(json.dumps(answer))
elif name.startswith('whisper'):
    if scenario.get('whisper_error') and value('--device') != scenario.get('whisper_works_on'):
        sys.stderr.write('Detecting language...\n' + scenario['whisper_error'] + '\n')
        if scenario.get('whisper_empty_output'):
            Path(value('--output_dir'), 'ses.txt').write_text(' \n', encoding='utf-8')
        raise SystemExit(scenario.get('whisper_exit', 0))
    Path(value('--output_dir'), 'ses.txt').write_text(scenario['audio'], encoding='utf-8')
elif '-J' in args:
    if not scenario.get('video'):
        too_many()
    sys.stdout.write(json.dumps(scenario['video']))
elif '--sub-langs' in args:
    if '--load-info-json' in args:
        json.loads(Path(value('--load-info-json')).read_text(encoding='utf-8'))
    video, offered = scenario.get('video') or {}, {}
    if '--write-subs' in args:
        offered.update({track: 'manual' for track in video.get('subtitles') or {}})
    if '--write-auto-subs' in args:
        for track in video.get('automatic_captions') or {}:
            offered.setdefault(track, 'auto')
    earlier = sum('--sub-langs' in json.loads(line) for line in (here / 'calls.jsonl').read_text(encoding='utf-8').splitlines()) - 1
    if earlier < scenario.get('fail_first', 0):
        too_many()
    for track, kind in offered.items():
        if any(re.fullmatch(pattern, track) for pattern in value('--sub-langs').split(',')):
            words = scenario.get('speech', {}).get(kind + ':' + track) or (kind + ' track ' + track + ' ') * 8
            Path(value('-o').replace('%(ext)s', track + '.vtt')).write_text(
                'WEBVTT\nKind: captions\n\n00:00:01.000 --> 00:00:09.000\n' + words + '\n', encoding='utf-8')
elif '-f' in args and scenario.get('audio'):
    Path(value('-o').replace('%(ext)s', 'webm')).write_bytes(b'ses')
else:
    raise SystemExit(1)
'''

VIDEO = 'https://www.youtube.com/watch?v=Wqq0mwYmhcQ'
DUBS = ('ar', 'bn', 'de-DE', 'es-US', 'fr-FR', 'hi', 'id', 'it', 'iw', 'ja', 'ko', 'ml', 'nl-NL', 'pa', 'pl', 'pt-BR',
        'ru', 'ta', 'te', 'uk')
ENGLISH = 'So, I gave the same prompt to both models across four different builds and wrote down what every run cost.'
ARABIC = 'لذا، قمتُ بتطبيق نفس التعليمات على النموذجين في أربع تجارب مختلفة، ثم سجّلتُ تكلفة كل تجربة منها بالتفصيل.'
TURKISH = 'Aynı istemi iki modele de verdim; ölçtüğüm maliyeti şöyle yazdım: İstanbul, Iğdır, Çorum, Şırnak, Ödemiş, Ünye.'


def caption(source, target=None):
    """One automatic caption entry as yt-dlp lists it; `tlang` marks a machine translation of `source`."""
    url = 'https://www.youtube.com/api/timedtext?v=Wqq0mwYmhcQ&kind=asr&lang=' + source + ('&tlang=' + target if target else '')
    return [{'ext': ext, 'url': url + '&fmt=' + ext} for ext in ('json3', 'vtt')]


def video(language=None, audio=(), manual=(), recognised=(), translated=()):
    """The part of a `yt-dlp -J` answer the capture reads. `audio` is (language, language_preference) pairs."""
    automatic = {track: caption(track.removesuffix('-orig')) for track in recognised}
    for track in translated:  # the untranslated entry, if any, comes first; yt-dlp takes the last one
        automatic[track] = automatic.get(track, []) + caption('uk', track)
    return {'id': 'Wqq0mwYmhcQ', 'title': 'I Tested Two Models', 'language': language,
            'formats': [{'format_id': '251-' + str(index), 'acodec': 'opus', 'language': code, 'language_preference': mark}
                        for index, (code, mark) in enumerate(audio)],
            'subtitles': {track: [{'ext': 'vtt', 'url': 'https://www.youtube.com/api/timedtext?lang=' + track}] for track in manual},
            'automatic_captions': automatic}


def dubbed():
    """Like the video in #277: spoken English, 20 automatic dubs, one `-orig` track per audio track."""
    return video('en-US', audio=[('en-US', 10)] + [(code, -1) for code in DUBS],
                 recognised=['en', 'en-orig'] + [code + '-orig' for code in DUBS],
                 translated=['en', 'tr'] + [code for code in DUBS])


def defuddle(language, words=None):
    """A `defuddle parse --json` answer; without words the video has no transcript, only its description."""
    body = '## Transcript\n\n### Intro\n\n**0:00** · ' + words if words else 'Video description without a transcript. ' * 4
    return {'title': 'I Tested Two Models', 'author': 'Kanal', 'published': '2026-09-16T05:37:48-07:00', 'site': 'YouTube',
            'language': language, 'content': '![](' + VIDEO + ')\n\n' + body}


class YakalaVideoLanguageTest(unittest.TestCase):
    """#277: the transcript is in the language spoken in the video; the card names the language it stored
    and warns only on evidence of a wrong one (a known mismatch, or a dubbed video of unknown language)."""

    real_process = False  # a few tests start the stand-in as a real child process, behind the egress guard

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-yakala-dil-')
        self.addCleanup(self.tmp.cleanup)
        self.vault, self.bin = Path(self.tmp.name) / 'Örnek Beyin', Path(self.tmp.name) / 'bin'
        self.vault.mkdir()
        self.bin.mkdir()
        script = self.bin / 'fake_tool.py'
        script.write_text(FAKE_TOOL, encoding='utf-8')
        real_run, guard = yakala._run, yakala._HelperNetwork

        def run(command, timeout, cwd=None):
            self.assertGreater(timeout, 0)
            args = [str(script), Path(command[0]).name, *command[1:]]
            if self.real_process:
                return real_run([sys.executable, *args], timeout, cwd)
            out, err, code = io.StringIO(), io.StringIO(), 0
            with patch.object(sys, 'argv', args), redirect_stdout(out), redirect_stderr(err):
                try:
                    exec(FAKE_TOOL, {'__name__': '__main__', '__file__': str(script)})
                except SystemExit as stop:
                    code = stop.code
            return code, out.getvalue(), err.getvalue()
        for patcher in (clean_environ(), patch.object(yakala, '_run', run),
                        patch.object(yakala, '_HelperNetwork', lambda **options: guard(**options) if self.real_process
                                     else nullcontext()),
                        patch.object(socket, 'getaddrinfo', return_value=[
                            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])):
            patcher.start()
            self.addCleanup(patcher.stop)

    def isle(self, scenario, npx=True, yt_dlp=True, whisper=False, url=VIDEO, **options):
        """Capture `url` once, process the queue against `scenario`; returns (result entry, card meta, raw text)."""
        (self.bin / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
        (self.bin / 'calls.jsonl').write_text('', encoding='utf-8')
        found = {'npx': 'npx' if npx else None, 'yt_dlp': 'yt-dlp' if yt_dlp else None,
                 'whisper': (whisper if isinstance(whisper, str) else 'whisper') if whisper else None,
                 'pdftotext': None, 'ffmpeg': None}
        card = next((card['id'] for card in yakala.cards(self.vault) if card['meta'].get('url') == url), None) \
            or yakala.capture(self.vault, url=url)['id']
        with patch.object(yakala, 'tools', return_value=found):
            entry = yakala.process(self.vault, [card], state=approved_test_state(self), **options)['kartlar'][0]
        raw = (self.vault / entry['ham']).read_text(encoding='utf-8') if entry.get('ham') else ''
        return entry, yakala.find_card(self.vault, card)['meta'], raw

    def calls(self, tool=None):
        lines = (self.bin / 'calls.jsonl').read_text(encoding='utf-8').splitlines()
        return [call for call in map(json.loads, lines) if tool in (None, call[0])]

    def track_requests(self):
        """What each yt-dlp subtitle request asked for: (--sub-langs value, automatic?)."""
        return [(call[call.index('--sub-langs') + 1], '--write-auto-subs' in call) for call in self.calls('yt-dlp')
                if '--sub-langs' in call]

    def tracks(self, data):
        """What youtube_tracks() makes of one `yt-dlp -J` answer."""
        with patch.object(yakala, '_run', return_value=(0, json.dumps(data), '')):
            return yakala.youtube_tracks(VIDEO, {'yt_dlp': 'yt-dlp'}, self.bin)

    def test_dubbed_video_asks_defuddle_for_the_spoken_language(self):
        answers = {'': defuddle('ar', ARABIC), 'en-US': defuddle('en', ENGLISH)}
        entry, meta, raw = self.isle({'video': dubbed(), 'defuddle': answers})
        self.assertIn(ENGLISH, raw)
        self.assertNotIn(ARABIC, raw)
        self.assertEqual((entry['durum'], entry['yontem'], entry['dil']), ('cikarildi', 'defuddle', 'en'))
        self.assertEqual(meta['dil'], 'en')
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)
        self.assertEqual(self.track_requests(), [])  # the language matched: no subtitle download at all
        self.assertEqual(len(self.calls('yt-dlp')), 1)
        # An article never costs a yt-dlp request and its card gains no language field.
        page = {'title': 'Yazı', 'language': 'tr', 'content': 'Uzun makale metni. ' * 20}
        with patch.object(yakala, '_fetch_html', return_value=None):
            entry, meta, _raw = self.isle({'video': dubbed(), 'defuddle': {'': page}}, url='https://ornek.com/yazi')
        self.assertEqual(entry['yontem'], 'defuddle')
        self.assertEqual(self.calls('yt-dlp'), [])
        self.assertNotIn('--lang', self.calls('npx')[0])
        self.assertFalse({'dil', 'altyazi', 'uyari'} & set(meta))

    def test_wrong_defuddle_language_gives_way_to_the_spoken_track(self):
        # Defuddle keeps answering with the Arabic dub even when asked for en-US.
        self.real_process = True
        entry, meta, raw = self.isle({'video': dubbed(), 'defuddle': {'': defuddle('ar', ARABIC)}, 'speech': {'auto:en-orig': ENGLISH}})
        self.assertIn(ENGLISH, raw)
        self.assertNotIn(ARABIC, raw)
        self.assertEqual((entry['yontem'], entry['dil'], entry['altyazi']), ('yt-dlp-altyazi', 'en', 'en-orig (otomatik)'))
        self.assertIn('![](' + VIDEO + ')\n\n## Transcript\n\n**0:01** So, I gave', raw)
        self.assertEqual((meta['dil'], meta['altyazi']), ('en', 'en-orig (otomatik)'))
        self.assertNotIn('uyari', meta)
        self.assertEqual(self.track_requests(), [('en-orig', True)])
        self.assertIn('--lang', self.calls('npx')[0])

    def test_dubbed_video_without_defuddle_requests_one_track_not_every_orig(self):
        entry, meta, raw = self.isle({'video': dubbed(), 'speech': {'auto:en-orig': ENGLISH}}, npx=False)
        self.assertEqual((entry['durum'], entry.get('yontem')), ('cikarildi', 'yt-dlp-altyazi'))
        self.assertIn(ENGLISH, raw)  # not `ar-orig`, the first `-orig` track in the alphabet
        self.assertEqual(self.track_requests(), [('en-orig', True)])  # asking for all 21 is what drew HTTP 429
        self.assertEqual((meta.get('dil'), meta.get('altyazi')), ('en', 'en-orig (otomatik)'))

    def test_http_429_on_the_first_track_request_moves_to_the_next_track(self):
        self.real_process = True
        scenario = {'video': video('tr', audio=[('tr', -1)], manual=['tr'], recognised=['tr-orig', 'tr'], translated=['en']),
                    'speech': {'auto:tr-orig': TURKISH}, 'fail_first': 1}
        entry, meta, raw = self.isle(scenario, npx=False)
        self.assertEqual((entry['durum'], entry.get('altyazi')), ('cikarildi', 'tr-orig (otomatik)'))
        self.assertIn(TURKISH, raw)
        self.assertEqual(self.track_requests(), [('tr', False), ('tr-orig', True)])
        self.assertEqual(meta['dil'], 'tr')
        self.assertNotIn('uyari', meta)

    def test_wrong_language_is_kept_only_with_a_warning(self):
        # Every track request is refused: the dub transcript is all there is.
        scenario = {'video': dubbed(), 'defuddle': {'': defuddle('ar', ARABIC)}, 'fail_first': 9}
        entry, meta, raw = self.isle(scenario, whisper=True)
        self.assertEqual((entry['durum'], entry['yontem'], meta.get('dil')), ('cikarildi', 'defuddle', 'ar'))
        self.assertIn(ARABIC, raw)
        for part in ('konusma dilinde olmayabilir', 'video en-US', 'transkript ar'):
            self.assertIn(part, meta.get('uyari', ''))
        self.assertEqual(entry['not'], meta['uyari'])
        self.assertEqual(self.track_requests(), [('en-orig', True)])
        # Audio stays the last resort for a video with no transcript at all; nothing was downloaded here.
        self.assertEqual([call for call in self.calls('yt-dlp') if '-f' in call], [])
        # A later run that gets the track replaces the warning it wrote.
        entry, meta, raw = self.isle(dict(scenario, fail_first=0, speech={'auto:en-orig': ENGLISH}))
        self.assertEqual((meta['dil'], meta['altyazi']), ('en', 'en-orig (otomatik)'))
        self.assertNotIn('uyari', meta)
        self.assertNotIn(ARABIC, raw)

    def test_unknown_language_of_a_single_language_video_is_recorded_without_a_warning(self):
        # Like jNQXAC9IVRw: manual tracks only, no speech recognition, so yt-dlp names no language.
        # Nothing points at a dub, so the stored language on the card is enough.
        scenario = {'video': video(None, audio=[(None, -1)], manual=['de', 'en']), 'defuddle': {'': defuddle('en', ENGLISH)},
                    'speech': {'manual:en': ENGLISH}}
        entry, meta, raw = self.isle(scenario)
        self.assertEqual((entry['yontem'], meta.get('dil')), ('defuddle', 'en'))
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)
        self.assertNotIn('--lang', self.calls('npx')[0])
        self.assertEqual(self.track_requests(), [])
        # Without Defuddle a track is still taken, and the card names it.
        entry, meta, raw = self.isle(scenario, npx=False)
        self.assertEqual((entry['yontem'], meta.get('dil'), meta.get('altyazi')), ('yt-dlp-altyazi', 'en', 'en (elle)'))
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)
        self.assertEqual(self.track_requests(), [('en', False)])

    def test_unknown_language_of_a_dubbed_video_warns(self):
        # Two audio languages and neither marked original: whatever is stored may be a dub.
        scenario = {'video': video('tr', audio=[('tr', 5), ('en', -1)], recognised=['en-orig', 'tr-orig'], translated=['de']),
                    'defuddle': {'': defuddle('en', ENGLISH)}}
        entry, meta, raw = self.isle(scenario)
        self.assertEqual((entry['yontem'], meta.get('dil')), ('defuddle', 'en'))
        for part in ('dublajli', 'konusulan dil belirlenemedi', 'transkript dili: en'):
            self.assertIn(part, meta.get('uyari', ''))
        self.assertEqual(entry['not'], meta['uyari'])
        self.assertNotIn('--lang', self.calls('npx')[0])
        # No audio language at all, but speech recognised in two languages: the track taken is named.
        scenario = {'video': video(None, recognised=['en-orig', 'tr-orig']), 'speech': {'auto:tr-orig': TURKISH}}
        entry, meta, raw = self.isle(scenario, npx=False)
        self.assertEqual((entry['yontem'], meta.get('dil'), meta.get('altyazi')), ('yt-dlp-altyazi', 'tr', 'tr-orig (otomatik)'))
        for part in ('dublajli', 'kullanilan altyazi izi: tr-orig (otomatik)'):
            self.assertIn(part, meta.get('uyari', ''))
        self.assertEqual(self.track_requests(), [('tr-orig', True)])

    def test_audio_fallback_warns_only_for_a_dubbed_video_of_unknown_language(self):
        # No captions of any kind: the audio is transcribed. With two audio languages and no original it may be a dub.
        scenario = {'video': video(None, audio=[('tr', 5), ('en', -1)]), 'audio': TURKISH}
        entry, meta, raw = self.isle(scenario, npx=False, whisper=True)
        self.assertEqual((entry['durum'], entry.get('yontem')), ('cikarildi', 'ses-whisper'))
        self.assertIn(TURKISH, raw)
        for part in ('dublajli', 'ses asil dilde olmayabilir'):
            self.assertIn(part, meta.get('uyari', ''))
        self.assertNotIn('dil', meta)
        # One audio language: its transcript is the spoken language, nothing to warn about.
        entry, meta, raw = self.isle(dict(scenario, video=video('tr', audio=[('tr', -1)])), npx=False, whisper=True)
        self.assertEqual((entry['yontem'], meta.get('dil'), meta.get('uyari')), ('ses-whisper', 'tr', None))
        self.assertNotIn('not', entry)

    def whisper_call(self):
        return next(call for call in self.calls() if call[0].startswith('whisper'))

    def test_audio_fallback_names_the_spoken_language_and_the_chosen_model(self):
        # yt-dlp named the spoken language: Whisper is told it instead of guessing from the intro.
        scenario = {'video': video('tr', audio=[('tr', -1)]), 'audio': TURKISH}
        with patch.dict(os.environ, {'BEYIN_WHISPER_MODEL': ''}):
            entry, meta, raw = self.isle(scenario, npx=False, whisper=True)
        call = self.whisper_call()
        self.assertEqual((entry['yontem'], call[call.index('--language') + 1]), ('ses-whisper', 'tr'))
        self.assertNotIn('--model', call)  # the tool's own default unless the user picks one
        with patch.dict(os.environ, {'BEYIN_WHISPER_MODEL': 'large-v3-turbo'}):
            self.isle(scenario, npx=False, whisper=True)
        call = self.whisper_call()
        self.assertEqual(call[call.index('--model') + 1], 'large-v3-turbo')
        # Unknown or dubbed: no language flag, Whisper detects it as before.
        with patch.dict(os.environ, {'BEYIN_WHISPER_MODEL': ''}):
            self.isle(dict(scenario, video=video(None, audio=[('tr', 5), ('en', -1)])), npx=False, whisper=True)
        self.assertNotIn('--language', self.whisper_call())

    def test_cuda_failure_in_whisper_ctranslate2_is_retried_on_the_cpu(self):
        self.real_process = True
        # ctranslate2 picks CUDA itself; without cuBLAS it fails yet exits 0. The CPU run is kept and the card says why.
        cublas = 'RuntimeError: Library cublas64_12.dll is not found or cannot be loaded'
        scenario = {'video': video('tr', audio=[('tr', -1)]), 'audio': TURKISH, 'whisper_error': cublas,
                    'whisper_works_on': 'cpu'}
        entry, meta, raw = self.isle(scenario, npx=False, whisper='whisper-ctranslate2')
        self.assertEqual((entry['yontem'], meta.get('dil')), ('ses-whisper', 'tr'))
        self.assertIn(TURKISH, raw)
        runs = self.calls('whisper-ctranslate2')
        self.assertEqual([call[call.index('--device') + 1] if '--device' in call else None for call in runs], [None, 'cpu'])
        self.assertIn('--language', runs[1])  # the retry keeps the language and model it was given
        for part in ('CPU ile', 'cublas64_12.dll'):
            self.assertIn(part, meta.get('uyari', ''))

    def test_empty_whisper_output_also_retries_cuda_and_reports_failure(self):
        scenario = {'video': video('tr', audio=[('tr', -1)]), 'audio': TURKISH,
                    'whisper_error': 'RuntimeError: Library cublas64_12.dll is not found',
                    'whisper_works_on': 'cpu', 'whisper_empty_output': True}
        entry, meta, raw = self.isle(scenario, npx=False, whisper='whisper-ctranslate2')
        self.assertEqual(entry['yontem'], 'ses-whisper')
        self.assertIn(TURKISH, raw)
        self.assertEqual(len(self.calls('whisper-ctranslate2')), 2)
        entry, meta, _raw = self.isle(dict(scenario, whisper_works_on='never'),
                                    npx=False, whisper='whisper-ctranslate2')
        self.assertEqual(entry['durum'], 'hata')
        self.assertIn('Whisper metin uretmedi', entry.get('not', ''))

    def test_whisper_failure_names_whisper_error_instead_of_a_missing_tool(self):
        # Both runs fail (or the tool is not ctranslate2): the card carries Whisper's own last error line.
        scenario = {'video': video('tr', audio=[('tr', -1)]), 'audio': TURKISH,
                    'whisper_error': 'RuntimeError: CUDA failed with error out of memory', 'whisper_works_on': 'never'}
        entry, meta, raw = self.isle(scenario, npx=False, whisper='whisper-ctranslate2')
        self.assertEqual(len(self.calls('whisper-ctranslate2')), 2)
        self.assertIn('Whisper metin uretmedi: RuntimeError: CUDA failed', entry.get('not', '') + meta.get('uyari', ''))
        self.assertNotIn('bulunamadi', entry.get('not', ''))
        # openai-whisper falls back to the CPU on its own: no retry, only the error is named.
        entry, meta, raw = self.isle(dict(scenario, whisper_error='Killed', whisper_exit=1), npx=False, whisper=True)
        self.assertEqual(len(self.calls('whisper')), 1)
        self.assertIn('Whisper metin uretmedi: Killed', entry.get('not', '') + meta.get('uyari', ''))

    def test_whisper_language_flag_takes_only_a_plain_language_code(self):
        self.assertEqual(yakala._whisper_options('pt-BR')[1], ['--language', 'pt'])
        for odd in (None, '', 'und&calc', 'x' * 9):
            self.assertEqual(yakala._whisper_options(odd)[1], [])

    def test_refused_metadata_request_keeps_defuddle_and_asks_for_no_track(self):
        entry, meta, raw = self.isle({'video': None, 'defuddle': {'': defuddle('ar', ARABIC)}})
        self.assertEqual((entry['yontem'], meta.get('dil')), ('defuddle', 'ar'))
        self.assertNotIn('uyari', meta)  # an unanswered request is no evidence of a dub
        self.assertNotIn('not', entry)
        self.assertEqual(self.track_requests(), [])  # no blind request for tracks it could not list
        self.assertEqual(len(self.calls('yt-dlp')), 1)

    def test_turkish_video_manual_track_beats_automatic(self):
        tracks = {'recognised': ['tr-orig', 'tr'], 'translated': ['en', 'ar']}
        scenario = {'video': video('tr', audio=[('tr', -1)], manual=['en', 'tr'], **tracks),
                    'speech': {'manual:tr': TURKISH, 'auto:tr-orig': 'otomatik ' * 20}}
        entry, meta, raw = self.isle(scenario, npx=False)
        self.assertIn(TURKISH, raw)  # the manual track, with Ş, ğ, ü, ç, ö, İ and ı intact
        self.assertEqual((meta.get('dil'), meta.get('altyazi')), ('tr', 'tr (elle)'))
        self.assertEqual(self.track_requests(), [('tr', False)])
        # No manual Turkish track: the recognised one, never the English translation or the manual `en`.
        scenario = {'video': video('tr', audio=[('tr', -1)], manual=['en'], **tracks), 'speech': {'auto:tr-orig': TURKISH}}
        entry, meta, raw = self.isle(scenario, npx=False)
        self.assertEqual((meta['dil'], meta['altyazi']), ('tr', 'tr-orig (otomatik)'))
        self.assertIn(TURKISH, raw)
        self.assertNotIn('uyari', meta)
        # With Defuddle the Turkish transcript is verified and no track is downloaded.
        entry, meta, raw = self.isle(dict(scenario, defuddle={'tr': defuddle('tr', TURKISH)}))
        self.assertEqual((entry['yontem'], meta['dil'], meta.get('altyazi'), meta.get('uyari')), ('defuddle', 'tr', None, None))
        self.assertEqual(self.track_requests(), [])

    def test_without_ytdlp_defuddle_stands_and_its_language_is_recorded(self):
        entry, meta, raw = self.isle({'defuddle': {'': defuddle('ar', ARABIC)}}, yt_dlp=False)
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'defuddle'))
        self.assertIn(ARABIC, raw)  # as before: there is nothing to check it against
        self.assertEqual((meta.get('dil'), entry.get('dil')), ('ar', 'ar'))  # visible on the card, which is enough
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)
        self.assertEqual(self.calls('yt-dlp'), [])
        self.assertNotIn('--lang', self.calls('npx')[0])
        # No transcript and no yt-dlp: the old note, no language claim.
        entry, meta, raw = self.isle({'defuddle': {'': defuddle('en')}}, yt_dlp=False)
        self.assertIn('Altyazi bulunamadi', entry['not'])
        self.assertFalse({'dil', 'altyazi', 'uyari'} & set(meta))

    def test_spoken_language_and_track_order_from_metadata(self):
        tracks = self.tracks
        self.assertEqual(tracks(dubbed()), {'dil': 'en-US', 'dublaj': True, 'adaylar': [('en-orig', True)]})
        # Region codes: the exact track, then the bare language, then another region; a manual one first.
        german = video('de-DE', audio=[('de-DE', -1)], manual=['de', 'en'], recognised=['de-DE-orig', 'de-DE', 'de-orig'], translated=['de'])
        self.assertEqual(tracks(german), {'dil': 'de-DE', 'dublaj': False,
                                          'adaylar': [('de', False), ('de-DE-orig', True), ('de-orig', True)]})
        # No `language`, one recognised track: that is what is spoken.
        self.assertEqual(tracks(video(None, recognised=['ja-orig', 'ja'], translated=['en', 'tr'])),
                         {'dil': 'ja', 'dublaj': False, 'adaylar': [('ja-orig', True), ('ja', True)]})
        # Several audio languages and none marked original: nothing to go on, Turkish and English first.
        unmarked = video('tr', audio=[('tr', 5), ('en', -1), ('en-desc', -10)], recognised=['en-orig', 'tr-orig', 'ar-orig'], translated=['de'])
        self.assertEqual(tracks(unmarked), {'dil': None, 'dublaj': True,
                                            'adaylar': [('tr-orig', True), ('en-orig', True), ('ar-orig', True)]})
        # Evidence of a dub, each kind alone: two audio languages, or speech recognised in two languages.
        self.assertEqual(tracks(video(None, audio=[('tr', 5), ('en', -1)])), {'dil': None, 'dublaj': True, 'adaylar': []})
        self.assertEqual(tracks(video(None, recognised=['en-orig', 'tr-orig'])),
                         {'dil': None, 'dublaj': True, 'adaylar': [('tr-orig', True), ('en-orig', True)]})
        # No evidence: one language throughout. An audio description (`en-desc`) and a second recognised
        # track of the same language are not dubs, and neither is a video that names no language at all.
        described = video(None, audio=[('en', -1), ('en-desc', -10)], recognised=['en-orig', 'en-US-orig'])
        self.assertEqual(tracks(described), {'dil': None, 'dublaj': False, 'adaylar': [('en-US-orig', True), ('en-orig', True)]})
        self.assertEqual(tracks(video(None, audio=[(None, -1)], manual=['de', 'en'])),
                         {'dil': None, 'dublaj': False, 'adaylar': [('en', False), ('de', False)]})
        # A language that is not a language code is not passed on to a command line.
        self.assertIsNone(tracks(video('--evil', recognised=['en-orig', 'tr-orig']))['dil'])
        odd = video('en', manual=['live_chat', 'all', '-en', 'en.*', 'en'], recognised=['en-orig'])
        self.assertEqual(tracks(odd)['adaylar'], [('en', False), ('en-orig', True)])
        # A playlist address answers with its videos; the first one stands for it.
        self.assertEqual(tracks({'_type': 'playlist', 'entries': [dubbed(), german]})['dil'], 'en-US')
        for unusable in (['not', 'a', 'video'], {'_type': 'playlist', 'entries': []}):
            self.assertIsNone(tracks(unusable))
        self.assertIsNone(yakala.youtube_tracks(VIDEO, {'yt_dlp': None}, self.tmp.name))

    def test_video_length_reaches_the_subtitle_check(self):
        self.assertEqual(self.tracks(dict(video('en', recognised=['en-orig']), duration=754.5))['sure'], 754.5)
        for unusable in (None, 0, -3, 'long', True):
            self.assertNotIn('sure', self.tracks(dict(video('en', recognised=['en-orig']), duration=unusable)))

    def test_garbled_captions_give_way_to_a_clean_track_or_whisper(self):
        # Captions that are there but unusable do not count as found.
        spoken = video('en', audio=[('en', -1)], recognised=['en-orig'])
        tags, garbled = '[Music] ' * 40, defuddle('en', '[Music] [Applause] ' * 10)
        for name, scenario, tools, method, warning in (
                ('track', {'video': dict(spoken, duration=600), 'speech': {'auto:en-orig': tags}, 'audio': ENGLISH},
                 {'npx': False, 'whisper': True}, 'ses-whisper', 'Altyazi bozuk gorunuyordu (altyazida konusma yok)'),
                ('defuddle and track', {'video': spoken, 'defuddle': {'': garbled}, 'speech': {'auto:en-orig': tags},
                                        'audio': ENGLISH},
                 {'whisper': True}, 'ses-whisper', 'Altyazi bozuk gorunuyordu (altyazinin cogu [Music] gibi etiket)'),
                ('defuddle', {'video': spoken, 'defuddle': {'': garbled}, 'speech': {'auto:en-orig': ENGLISH}}, {},
                 'yt-dlp-altyazi', None)):
            with self.subTest(name=name):
                entry, meta, raw = self.isle(scenario, **tools)
                self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', method))
                self.assertIn(ENGLISH, raw)
                self.assertNotIn('[Music]', raw)
                self.assertIn(warning or '', meta.get('uyari', ''))
                self.assertEqual('uyari' in meta, bool(warning))
                self.assertEqual(self.track_requests(), [('en-orig', True)])

    def test_garbled_track_is_kept_with_a_warning_when_whisper_is_missing(self):
        loop = 'thank you for watching ' * 30
        scenario = {'video': video('en', audio=[('en', -1)], recognised=['en-orig']), 'speech': {'auto:en-orig': loop}}
        entry, meta, raw = self.isle(scenario, npx=False)
        self.assertEqual((entry['durum'], entry['yontem'], meta.get('altyazi')), ('cikarildi', 'yt-dlp-altyazi', 'en-orig (otomatik)'))
        self.assertIn('thank you for watching', raw)
        for part in ('Altyazi bozuk gorunuyor (altyazida ayni sozler tekrar tekrar geciyor)', 'yakala isle'):
            self.assertIn(part, meta.get('uyari', ''))
        self.assertEqual(entry['not'], meta['uyari'])


class YakalaSubtitleTextTest(unittest.TestCase):
    def test_vtt_text(self):
        raw = ('WEBVTT\nKind: captions\n\n00:00:00.000 --> 00:00:02.000\nmerhaba <c>dunya</c>\n\n'
               '00:00:02.000 --> 00:00:04.000\nmerhaba dunya\nikinci satir\n\n00:00:40.000 --> 00:00:42.000\nyeni paragraf\n'
               '\n01:00:05.000 --> 01:00:06.000\nsaat\n')
        text = yakala.vtt_text(raw)
        self.assertEqual(text.count('merhaba dunya'), 1)
        self.assertIn('**0:00** merhaba dunya ikinci satir', text)
        self.assertIn('**0:40** yeni paragraf', text)
        self.assertIn('**1:00:05** saat', text)

    def test_vtt_text_keeps_spoken_numbers_and_decodes_entities(self):
        raw = ('WEBVTT\nKind: captions\nLanguage: tr\n\nNOTE çevirmen notu\n\n'
               '1\n00:00:01.000 --> 00:00:02.000\n&gt;&gt; Ar&amp;Ge bütçesi&nbsp;ne kadar\n\n'
               '2\n00:00:02.000 --> 00:00:03.000\n \n1500\n\n'
               '3\n00:00:03.000 --> 00:00:04.000\nNOTER onayı <c>da</c> gerekli\n')
        self.assertEqual(yakala.vtt_text(raw), '**0:01** >> Ar&Ge bütçesi ne kadar 1500 NOTER onayı da gerekli')

    def test_vtt_text_drops_cue_numbers_and_timings_without_clean_blank_lines(self):
        cues = ['1\n00:00:01,000 --> 00:00:02,000\nkaç lira\n', '2\n00:00:02,000 --> 00:00:03,000\n1500\n',
                '3\n00:00:03.000-->00:00:04.000\noldu\n']
        for separator in ('', ' \n', '\t\n', '\n'):
            with self.subTest(separator=separator):
                self.assertEqual(yakala.vtt_text(separator.join(cues)), '**0:01** kaç lira 1500 oldu')


class YakalaBrokenSubtitleTest(unittest.TestCase):
    """bozuk_altyazi: cheap signs that a transcript is unusable. A false alarm costs one Whisper run."""

    @staticmethod
    def transcript(lines, step=30):
        return '\n\n'.join('**%d:%02d** %s' % (divmod(index * step, 60) + (line,)) for index, line in enumerate(lines))

    def test_ordinary_transcripts_pass(self):
        talk = [ENGLISH, 'Then I compared the bills line by line and the cheaper model needed two more retries.',
                'In the end the difference was smaller than the marketing suggested, about twelve percent.'] * 4
        self.assertIsNone(yakala.bozuk_altyazi(self.transcript(talk), 360))
        self.assertIsNone(yakala.bozuk_altyazi(self.transcript([TURKISH] * 8), 240))
        self.assertIsNone(yakala.bozuk_altyazi(ENGLISH))  # no length known: the length checks are skipped
        # Japanese has no spaces between words: judged by letters, not by a word count.
        japanese = '今日は二つのモデルに同じ指示を与えて、四つの異なる構築で費用を比較しました。'
        self.assertIsNone(yakala.bozuk_altyazi(self.transcript([japanese] * 6), 180))
        # Song lyrics are captioned with a ♪ around each sung line: words, not tags.
        lyrics = ['♪ Bir gün gelecek sen de anlayacaksın ♪ ♪ Gözlerimde kalan o son bakışı ♪',
                  '♪ Şarkılar seni söyler hala ♪ ♪ Yollar uzun geceler soğuk ♪',
                  '♪ İstanbul sokaklarında yürürken ♪ ♪ Arşivde kalan fotoğraflar ♪',
                  '♪ Rüzgâr eser denizden yana ♪ ♪ Çiçekler açar baharda yine ♪',
                  '♪ Unutma beni gittiğin yerde ♪ ♪ Kalbim seninle her zaman ♪',
                  '♪ Işıklar söner şehir uyurken ♪ ♪ Ben hala seni beklerim ♪']
        self.assertIsNone(yakala.bozuk_altyazi(self.transcript(lyrics, step=30), 180))

    @staticmethod
    def hour():
        """An hour of varied speech: 9000 words over 1000 distinct ones."""
        vocabulary = [''.join(letters) for letters in itertools.product('abcdefghij', repeat=3)]
        chooser = random.Random(1219)
        return [' '.join(chooser.choice(vocabulary) for _ in range(75)) for _ in range(120)]

    def test_guards_keep_long_short_and_partly_looping_transcripts(self):
        # An hour repeats its vocabulary (under 12% distinct words), yet every 500-word stretch is varied speech.
        self.assertIsNone(yakala.bozuk_altyazi(self.transcript(self.hour()), 3600))
        # One looping stretch (a chorus, an outro) in an otherwise varied hour is not a looping caption.
        self.assertIsNone(yakala.bozuk_altyazi(self.transcript(self.hour() + ['thank you for watching ' * 125]), 3600))
        # A couple of tags among a few words is not "mostly tags": five are needed.
        self.assertIsNone(yakala.bozuk_altyazi('Evet [Alkış] tamam, başlıyoruz.'))
        # Under 60 words the variety checks do not run: a short chant is speech.
        self.assertIsNone(yakala.bozuk_altyazi('Gol! ' * 20))
        # Under three minutes the length and coverage checks do not run either.
        self.assertIsNone(yakala.bozuk_altyazi(self.transcript([ENGLISH]), 120))

    def test_each_sign_of_a_broken_transcript(self):
        cases = {
            'altyazida konusma yok': '[Music]\n\n♪♪',
            'altyazinin cogu [Music] gibi etiket': 'okay [Music] [Music] [Applause] [Music] [Music] [Music]',
            'altyazi anlamsiz karakterlerle dolu': 'ab ' + '#%&*@!?+=~ ' * 10,
            'altyazida ayni sozler tekrar tekrar geciyor': 'thank you for watching ' * 30,
        }
        # Each repetition sign on its own: five words shuffled (no 4-word group dominates), and one
        # short phrase looping between otherwise distinct words (most words are still distinct).
        chooser = random.Random(1219)
        shuffled = ' '.join(chooser.choice(('alpha', 'beta', 'gamma', 'delta', 'omega')) for _ in range(300))
        distinct = [''.join(letters) for letters in itertools.product('abcdefghij', repeat=3)]
        phrase = ' '.join(word + ' ' + ' '.join(distinct[4 * index:4 * index + 4])
                          for index, word in enumerate(['come back next week'] * 30))
        for text in (shuffled, phrase):
            with self.subTest(text=text[:40]):
                self.assertEqual(yakala.bozuk_altyazi(text), 'altyazida ayni sozler tekrar tekrar geciyor')
        for reason, text in cases.items():
            with self.subTest(reason=reason):
                self.assertEqual(yakala.bozuk_altyazi(text), reason)
        self.assertEqual(yakala.bozuk_altyazi(self.transcript([ENGLISH]), 1200), 'video 20 dk, altyazida yalniz 85 harf var')
        stops_early = self.transcript([ENGLISH, TURKISH] * 3, step=20)  # 0:00 to 1:40 of a ten-minute video
        self.assertEqual(yakala.bozuk_altyazi(stops_early, 600), 'altyazi videonun yalniz ilk %16 kismini kapsiyor')


@unittest.skipUnless(os.name == 'posix', 'the stand-in tools are shell wrappers on PATH')
class InstalledVideoTest(unittest.TestCase):
    def test_isle_stores_the_spoken_language_of_a_dubbed_video(self):
        tmp = ScratchDirectory(prefix='v3-yakala-video-')
        self.addCleanup(tmp.cleanup)
        vault, state, tools = (Path(tmp.name) / name for name in ('Örnek Beyin', 'state', 'bin'))
        vault.mkdir()
        tools.mkdir()
        env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                            HOME=str(Path(tmp.name) / 'home'), PYTHONPATH=str(tools), PATH=isolated_path(tools))
        installed = run_installer(vault, state, env, timeout=120, text=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        (tools / 'fake_tool.py').write_text(FAKE_TOOL, encoding='utf-8')
        scenario = {'video': dubbed(), 'defuddle': {'': defuddle('ar', ARABIC)}, 'speech': {'auto:en-orig': ENGLISH}}
        (tools / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
        for name in ('npx', 'yt-dlp'):
            (tools / name).write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, str(tools / 'fake_tool.py'), name])
                                      + ' "$@"\n', encoding='utf-8')
            (tools / name).chmod(0o755)
        # The entry is a new interpreter: its DNS answers travel through a sitecustomize beside the stand-in tools.
        (tools / 'sitecustomize.py').write_text(
            "import socket\n"
            "socket.getaddrinfo = lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', port))]\n",
            encoding='utf-8')
        yakala._grant_defuddle_approval(state)
        card = yakala.capture(vault, url=VIDEO, why='dublaj', state=state)
        result = subprocess.run([sys.executable, str(vault / 'beyin.py'), 'yakala', 'isle', '--ses-yok'],
                                capture_output=True,
                                text=True, encoding='utf-8', env=env, cwd=vault, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = json.loads(result.stdout)['kartlar'][0]
        self.assertEqual((entry['durum'], entry.get('yontem'), entry.get('dil')), ('cikarildi', 'yt-dlp-altyazi', 'en'))
        meta = yakala.find_card(vault, card['id'], state)['meta']
        self.assertEqual((meta.get('dil'), meta.get('altyazi'), meta.get('uyari')), ('en', 'en-orig (otomatik)', None))
        raw = (vault / entry['ham']).read_text(encoding='utf-8')
        self.assertIn(ENGLISH, raw)
        self.assertNotIn(ARABIC, raw)
        calls = [json.loads(line) for line in (tools / 'calls.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual([call[0] for call in calls], ['yt-dlp', 'npx', 'yt-dlp'])
        self.assertEqual([call[call.index('--sub-langs') + 1] for call in calls if '--sub-langs' in call], ['en-orig'])


if __name__ == '__main__':
    unittest.main()
