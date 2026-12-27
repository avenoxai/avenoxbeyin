"""Tell the user which lines repeat a field in Threads.md, without exposing its contents (#1534)."""
import json
import sys
import unittest
from unittest.mock import patch

from v3_product_test import InstalledVault
from v3_package_helpers import ROOT, patient_hook
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_sync as sync  # noqa: E402

BODY = '\n# Threads\n\n## Active Threads\n### REPEATED_BODY_CANARY\nNext: adım.\n'
REPEATED = '---\ntitle: Konular\nmodified: 2026-12-01\ntags: [a]\nmodified: 2026-12-20\n---\n'

class ParserTest(unittest.TestCase):
    def refusal(self, text):
        with self.assertRaises(ValueError) as caught:
            sync.parse(text)
        return str(caught.exception)

    def test_the_lines_are_those_of_the_file(self):
        for text, again, first in ((REPEATED, 5, 3), ('\ufeff' + REPEATED.replace('\n', '\r\n'), 5, 3),
                                   ('---\n\n# not\na: 1\nb:\n  a: x\n\na:\n---\n', 8, 4),
                                   ('---\nmodified:\nmodified-at: 1\nmodified: 2\n---\n', 4, 2)):
            self.assertIn(f'line {again} repeats the field of line {first};', self.refusal(text + 'x'), text)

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

class InstalledTest(InstalledVault):
    def setUp(self):
        super().setUp()
        [self.threads] = self.vault.glob('*/Threads.md')
        # Six notes with a fault of their own, earlier in the alphabet than the companion folder.
        for number in range(6):
            self.seed(f'aaa/n{number}.md', '---\ntitle: acik\n')

    def opening(self, **options):
        return json.loads(self.session_start(**options))['hookSpecificOutput']['additionalContext']

    def write(self, text):
        self.threads.write_text(text, encoding='utf-8')
        self.output('sync')

    def test_the_opening_and_doctor_name_the_file_and_the_lines(self):
        for size in (1, 400):  # below and above the size limit of Threads.md
            with self.subTest(size=size):
                self.write(REPEATED + BODY + 'Geçmiş satırı uzun.\n' * size)
                text = self.opening()
                self.assertRegex(text, r'Threads\.md.*line 5 .*line 3')
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertNotIn('private or untrusted', text)
                self.assertEqual('1 unreadable handoff file is over its limit' in text, size == 400)
                human = self.human('doctor').splitlines()
                at = next(i for i, line in enumerate(human) if line.startswith('Okunamayan'))
                self.assertRegex(human[at + 1], r'Threads\.md: .*3\. .*5\. satır')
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
        text = self.opening(process=True, launcher=launcher)
        self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
        self.assertIn('Threads.md exists, but the file could not be read just now', text)
        self.assertNotIn('read it again', text)  # it may be private: the opening cannot know
        self.assertNotIn('front matter is broken', text)

    def test_other_faults_point_to_doctor_and_a_hidden_file_gets_no_explanation(self):
        for header, broken in (('---\ntitle: x\n', True), ('---\ntitle: [a\n---\n', True),
                             ('---\nvisibility: private\n---\n', False), ('---\nvisibility: gizli\n---\n', False),
                             ('---\nmeta:\n  visibility: private\n---\n', False)):
            with self.subTest(header):
                self.write(header + BODY + 'Geçmiş satırı uzun.\n' * 400)
                text = self.opening()
                self.assertNotIn('REPEATED_BODY_CANARY', text)
                self.assertIn('Missing/unavailable companion sources: Threads.md.', text)
                self.assertEqual('it cannot be read; `beyin.py doctor' in text, broken)
                self.assertEqual('front matter is broken' in text, broken)
                self.assertEqual('1 private or untrusted handoff file is over its limit' in text, not broken)

if __name__ == '__main__':
    unittest.main()
