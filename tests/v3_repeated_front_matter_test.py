#!/usr/bin/env python3
"""A front matter that writes one field twice stays refused, and the user learns which file and lines (#1534).

A Threads.md with two `modified` lines never opened, and the only word about it was "private or untrusted".
"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, install, isolated_env, patient_hook, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_sync as sync  # noqa: E402

BODY = '\n# Threads\n\n## Active Threads\n### REPEATED_BODY_CANARY\nNext: adım.\n'
REPEATED = '---\ntitle: Konular\nmodified: 2026-12-01\ntags: [a]\nmodified: 2026-12-20\n---\n'
FAULT = 'Threads.md exists, but its front matter is broken: '


class ParserTest(unittest.TestCase):
    def refusal(self, text):
        with self.assertRaises(ValueError) as caught:
            sync.parse(text)
        return str(caught.exception)

    def test_the_lines_are_those_of_the_file(self):
        for text, again, first in ((REPEATED, 5, 3), ('\ufeff' + REPEATED.replace('\n', '\r\n'), 5, 3),
                                   ('---\n\n# not\na: 1\nb:\n  a: x\n\na:\n---\n', 8, 4),
                                   ('---\nmodified:\nmodified-at: 1\nmodified: 2\n---\n', 4, 2)):
            with self.subTest(text):
                self.assertIn(f'line {again} repeats the field of line {first};', self.refusal(text + 'x'))

    def test_a_long_mapping_is_not_compared_pairwise(self):
        lines = '---\nfacts:\n' + ''.join(f'  alan{i}: {i}\n' for i in range(100)) + '  iş: açık\n'
        with patch.object(sync, '_nfc', wraps=sync._nfc) as normalize:
            self.assertEqual(sync.parse(lines + '---\n')[0]['facts']['iş'], 'açık')
        self.assertLess(normalize.call_count, 200)
        self.assertIn('line 104', self.refusal(lines + '  is\u0327: kapalı\n---\n'))

    def test_no_repeated_field_is_accepted(self):
        # The last value would turn a private note into an internal one, the first one a trusted one untrusted.
        for field, one, two in (('visibility', 'private', 'internal'), ('visibility', 'internal', 'private'),
                                ('trust', 'untrusted', 'trusted'), ('title', 'a', 'a')):
            with self.subTest(field=field, one=one):
                reason = self.refusal(f'---\n{field}: {one}\nx: 1\n{field}: {two}\n---\nbody')
                self.assertIn('line 4 repeats the field of line 2', reason)
                self.assertNotIn(field, reason)
                self.assertNotIn(one + ' ', reason)


class InstalledTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-repeated-field-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))
        [self.threads] = self.vault.glob('*/Threads.md')
        # Six notes with a fault of their own, earlier in the alphabet than the companion folder.
        for number in range(6):
            path = self.vault / f'aaa/n{number}.md'
            path.parent.mkdir(exist_ok=True)
            path.write_text('---\ntitle: acik\n', encoding='utf-8')

    def run_ok(self, *args, payload=None):
        done = run_python(args[0], args[1:], self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))
        return done.stdout.decode('utf-8')

    def opening(self):
        hook = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        output = self.run_ok(hook, '--vault', self.vault, '--state', self.state, '--harness', 'claude', payload={
            'hook_event_name': 'SessionStart', 'session_id': 'one', 'event_id': 'start', 'cwd': str(self.vault)})
        return json.loads(output)['hookSpecificOutput']['additionalContext']

    def write(self, text):
        self.threads.write_text(text, encoding='utf-8')
        self.run_ok(self.vault / 'beyin.py', 'sync')

    def test_the_opening_and_doctor_name_the_file_and_the_lines(self):
        for size in (1, 400):  # below and above the size limit of Threads.md
            with self.subTest(size=size):
                self.write(REPEATED + BODY + 'Geçmiş satırı uzun.\n' * size)
                text = self.opening()
                self.assertIn(FAULT + 'line 5 repeats the field of line 3; keep the right one.', text)
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertNotIn('private or untrusted', text)
                self.assertEqual('1 unreadable handoff file is over its limit' in text, size == 400)
                human = self.run_ok(self.vault / 'beyin.py', 'doctor', '--human').splitlines()
                at = next(i for i, line in enumerate(human) if line.startswith('Okunamayan'))
                self.assertIn('Threads.md: üst bilgide aynı alan iki kez yazılı (3. ve 5. satır); '
                              'doğru olanı bırakıp diğerini silin', human[at + 1])
        self.write(REPEATED.replace('modified: 2026-12-01\n', '') + BODY)
        text = self.opening()
        self.assertIn('REPEATED_BODY_CANARY', text)
        self.assertNotIn('front matter is broken', text)

    def test_a_file_that_cannot_be_read_is_not_called_broken_front_matter(self):
        self.write(BODY)
        # A sync service holding the file, or a cloud file not downloaded yet: every read fails.
        launcher = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        locked = ('import builtins, io\n'
                  'real = io.open\n'
                  'def held(file, *args, **kwargs):\n'
                  "    if str(file).endswith('Threads.md'):\n"
                  "        raise PermissionError(13, 'Permission denied', str(file))\n"
                  '    return real(file, *args, **kwargs)\n'
                  'io.open = builtins.open = held\n')
        launcher.write_text(locked + launcher.read_text(encoding='utf-8'), encoding='utf-8')
        output = self.run_ok(launcher, '--vault', self.vault, '--state', self.state, '--harness', 'claude', payload={
            'hook_event_name': 'SessionStart', 'session_id': 'held', 'event_id': 'held', 'cwd': str(self.vault)})
        text = json.loads(output)['hookSpecificOutput']['additionalContext']
        self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
        self.assertIn('Threads.md exists, but the file could not be read just now', text)
        self.assertNotIn('read it again', text)  # it may be private: the opening cannot know
        self.assertNotIn('front matter is broken', text)

    def test_other_faults_point_to_doctor_and_a_hidden_file_gets_no_explanation(self):
        for header, said in (('---\ntitle: x\n', 'it cannot be read; `beyin.py doctor --human` says why'),
                             ('---\ntitle: [a\n---\n', 'it cannot be read; `beyin.py doctor --human` says why'),
                             ('---\nvisibility: private\n---\n', None), ('---\nvisibility: gizli\n---\n', None),
                             ('---\nmeta:\n  visibility: private\n---\n', None)):
            with self.subTest(header):
                self.write(header + BODY + 'Geçmiş satırı uzun.\n' * 400)
                text = self.opening()
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
                self.assertEqual(FAULT + str(said) in text, said is not None)
                self.assertEqual('front matter is broken' in text, said is not None)
                self.assertEqual('1 private or untrusted handoff file is over its limit' in text, said is None)


if __name__ == '__main__':
    unittest.main()
