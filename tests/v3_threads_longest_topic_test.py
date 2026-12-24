"""The write warning and doctor name the longest open topic when the opening cuts Threads.md (#1484).

Synthetic data only."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) in sys.path:
    sys.path.remove(str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as engine  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

spec = importlib.util.spec_from_file_location('beyin_entry_issue1484', ROOT / 'scripts/beyin_entry.py')
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)

SOURCE = '🔮 850-Companion/Threads.md'
FILLER = 'Ayrıntı burada uzun uzun anlatılıyor. '
SENTENCE = 'Longest topic: '


def headed(sizes, closed=''):
    return '# Threads\n\n## Aktif\n' + ''.join(
        f'### Konu {i}\n**Durum:** sürüyor.\n**Sonraki adım:** adım {i}.\n\n{FILLER * n}\n\n'
        for i, n in enumerate(sizes)) + '## Kapanan\n' + closed


class LongestTopicTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-longest-')
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.vault, self.state = base / 'Kasa', base / 'state'
        self.path = self.vault / SOURCE
        self.path.parent.mkdir(parents=True)
        (self.path.parent / 'Core.md').write_text('# Ortak\nKısa kimlik.\n', encoding='utf-8')
        self.sync = SyncEngine(self.vault, self.state)

    def write(self, text, sync=True):
        self.path.write_bytes(text.encode('utf-8'))
        if sync:
            self.sync.sync()
        return text

    def edited(self):
        event = {'hook_event_name': 'PostToolUse', 'tool_input': {'file_path': str(self.path)}}
        return companion.hook_limit_notice(self.vault, self.state, event, 'claude')

    def doctor(self):
        opening = companion.opening_report(engine.MemoryStore(self.state, self.vault, read_only=True), 8000)[1]
        return opening['files']['Threads.md'], [line for line in entry.companion_opening_lines(opening) if 'Threads.md' in line]

    def test_both_name_the_same_topic_and_the_visible_characters(self):
        text = self.write(headed((5, 5, 220, 5), 'x' * 900 + '\n'))
        measured, lines = self.doctor()
        self.assertEqual(measured['longest_topic'], 'Konu 2')
        self.assertGreater(measured['longest_topic_chars'], 220 * len(FILLER))
        self.assertLess(measured['visible_chars'], measured['chars'])
        self.assertEqual(len(lines), 1)
        self.assertIn('"Konu 2" ({} karakter)'.format(measured['longest_topic_chars']), lines[0])
        self.assertIn('{} karakterinden {} karakteri'.format(measured['chars'], measured['visible_chars']), lines[0])
        notice = self.edited()
        self.assertTrue(notice.startswith('Memory hygiene: Threads.md is '))
        self.assertEqual(notice.count('\n'), 1)
        self.assertIn(SENTENCE + '"Konu 2" ({} chars); the opening shows {} of {} open-topic chars.'.format(
            measured['longest_topic_chars'], measured['visible_chars'], measured['chars']), notice)
        self.assertEqual(companion.note_edit_limit_notice(self.vault, self.state, SOURCE, text), notice.strip())

    def test_a_list_or_plain_lines_name_their_longest_entry_shortly(self):
        long_line = '**Rapor yazımı** ' + FILLER * 110
        self.write('# Threads\n\n## Aktif\n- kısa iş\n- ' + long_line + '\n- ' + FILLER * 104 + '\n')
        topic = self.doctor()[0]['longest_topic']
        self.assertTrue(topic.startswith('Rapor yazımı'), topic)
        self.assertLessEqual(len(topic), 60)
        self.write('# Threads\n\n## Aktif\nKısa.\n' + long_line + '\nBir kısa satır daha.\n' + FILLER * 104 + '\n')
        self.assertTrue(self.doctor()[0]['longest_topic'].startswith('Rapor yazımı'))

    def test_a_list_beside_headings_and_a_later_section_are_measured_apart(self):
        listed, card = '- Uzun liste maddesi ' + FILLER * 200 + '\n', '### Kısa konu\n' + FILLER * 90 + '\n\n'
        for text in (listed + card, card + '## Notlar\n' + listed, card + '# Ek\n' + listed):
            self.write('# Threads\n\n## Aktif\n' + text)
            measured = self.doctor()[0]
            self.assertTrue(measured['longest_topic'].startswith('Uzun liste maddesi'), measured['longest_topic'])
            self.assertLess(measured['longest_topic_chars'], len(listed) + 1)

    def test_nothing_is_said_when_nothing_is_cut(self):
        self.write(headed((5, 5), 'Kapanan satır.\n' * 700))
        measured, lines = self.doctor()
        self.assertNotIn('longest_topic', measured)
        self.assertEqual(lines, [])
        notice = self.edited()
        self.assertIn('Memory hygiene: Threads.md is ', notice)
        self.assertNotIn(SENTENCE, notice)

    def test_a_direct_edit_is_measured_before_the_next_sync(self):
        self.write(headed((5, 5)))
        self.write(headed((5, 260)), sync=False)
        self.assertIn(SENTENCE + '"Konu 1"', self.edited())

    def test_a_private_file_or_a_secret_never_reaches_the_notice(self):
        self.write(headed((5, 5)))
        self.write('---\nvisibility: private\n---\n' + headed((5, 260)), sync=False)
        self.assertNotIn('Konu', self.edited())
        self.assertNotIn(SENTENCE, companion.note_edit_limit_notice(
            self.vault, self.state, SOURCE, self.path.read_text(encoding='utf-8')))
        secret = 'AKIA' + 'SYNTHETICKEY0042'
        self.write(headed((5, 5)))
        self.write(headed((5, 260)).replace('### Konu 1', '### Konu ' + secret), sync=False)
        notice = self.edited()
        self.assertIn(SENTENCE, notice)
        self.assertNotIn(secret, notice)
        self.sync.sync()  # the index keeps the note as its user wrote it
        measured, lines = self.doctor()
        self.assertIn(SENTENCE, self.edited())
        self.assertNotIn(secret, self.edited() + str(measured) + ''.join(lines))


if __name__ == '__main__':
    unittest.main()
