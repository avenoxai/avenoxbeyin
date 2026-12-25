#!/usr/bin/env python3
"""The Stop hook's shell-edit probe scans a command in linear time.

A command of the current turn is capped at 64 KiB, but the scan itself was quadratic on long runs
of blank lines and on a run of escaped double quotes, so one such command (written by an agent
that followed injected text) kept the Stop hook busy far past its 5 s limit. Synthetic vaults and
transcripts only.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
# The child process gets this long; the fixed probe needs milliseconds, the quadratic one minutes.
CHILD_TIMEOUT = 30
PROBE_LIMIT = 2.0

# The previous patterns, as the reference for what the probe must still find.
OLD_QUOTED = re.compile(r'"((?:[^"\\\n]|\\.)*)"|\'([^\'\n]*)\'')
OLD_CHANGE_DIR = re.compile(
    r'(?:^|[;&|(\n])\s*(?:cd|pushd|Set-Location|sl)\s+("[^"\n]+"|\'[^\'\n]+\'|[^\s;&|()<>]+)', re.I)

CHILD = r'''
import json, sys, time
sys.path.insert(0, sys.argv[1])
from beyin_v3_shell_edits import shell_edit
payload = json.loads(sys.argv[2])
started = time.perf_counter()
result = shell_edit(payload, sys.argv[3], sys.argv[4])
print(json.dumps({"elapsed": time.perf_counter() - started, "result": result}))
'''


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


class ShellEditLinearScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-shell-linear-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'Sentetik Kasa'
        (self.vault / 'notes').mkdir(parents=True)
        self.note = self.vault / 'notes' / 'a.md'
        self.note.write_text('# a\n', encoding='utf-8')
        self.state = self.root / 'state'
        home = self.root / 'home'
        home.mkdir()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1',
                                 BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')

    def transcript(self, command):
        now = time.time()
        called, answered = now - 10, now - 5
        os.utime(self.note, (now - 7, now - 7))  # written while the command ran
        rows = [
            {'type': 'user', 'timestamp': stamp(now - 20), 'message': {'role': 'user', 'content': 'devam et'}},
            {'type': 'assistant', 'timestamp': stamp(called), 'cwd': str(self.vault),
             'message': {'role': 'assistant', 'content': [
                 {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {'command': command}}]}},
            {'type': 'user', 'timestamp': stamp(answered), 'message': {'role': 'user', 'content': [
                {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'ok'}]}},
        ]
        path = self.root / 'session.jsonl'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        return {'hook_event_name': 'Stop', 'session_id': 'linear', 'cwd': str(self.vault),
                'transcript_path': str(path)}

    def probe(self, command):
        self.assertLessEqual(len(command), 64 * 1024)
        payload = self.transcript(command)
        try:
            result = subprocess.run([sys.executable, '-c', CHILD, str(SCRIPTS), json.dumps(payload),
                                     str(self.vault), str(self.state)],
                                    env=self.env, capture_output=True, text=True, timeout=CHILD_TIMEOUT)
        except subprocess.TimeoutExpired:
            self.fail('shell_edit still scanning after %d s on a %d-char command' % (CHILD_TIMEOUT, len(command)))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_long_whitespace_and_quote_runs_scan_in_linear_time(self):
        head, tail = 'cd notes\n', '\nprintf x >> a.md'
        room = 64 * 1024 - len(head) - len(tail) - 8
        shapes = {
            'blank lines': '\n' * room,
            'whitespace-only lines': '\n  ' * (room // 3),
            'CRLF blank lines': '\r\n' * (room // 2),
            'tab and blank lines': '\t\n' * (room // 2),
            'escaped double quotes': '"' + '\\"' * (room // 2 - 1),
            'backslashes after cd': 'cd ' + '\\' * (room - 3),
            'escaped blanks after cd': 'cd ' + 'a\\ ' * (room // 3 - 1),
            'cd and backslash runs': ';cd \\' * (room // 5),
        }
        for name, run in shapes.items():
            with self.subTest(shape=name):
                outcome = self.probe(head + run + tail)
                self.assertLess(outcome['elapsed'], PROBE_LIMIT, name)
                # The directory change before the run still counts: the edit is seen.
                self.assertIsNotNone(outcome['result'], name)

    def test_quoted_words_and_directory_changes_match_the_previous_patterns(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        import beyin_v3_shell_edits as module

        def old_tokens(command, powershell=False):
            found = []

            def add(text):
                text = text.strip()
                if (text and len(text) <= 4096 and text.casefold().endswith('.md') and '://' not in text
                        and not any(mark in text for mark in ('$', '`', '\0', '\n', '{', '}'))):
                    if text not in found and len(found) < module.MAX_TOKENS:
                        found.append(text)

            for match in OLD_QUOTED.finditer(command):
                if match.group(1) is not None:
                    add(match.group(1) if powershell else module._ESCAPE.sub(r'\1', match.group(1)))
                else:
                    add(match.group(2))
            rest = OLD_QUOTED.sub(' ', command)
            for match in (module._POWERSHELL_TOKEN if powershell else module._POSIX_TOKEN).finditer(rest):
                add(match.group(0) if powershell else module._ESCAPE.sub(r'\1', match.group(0)))
            return found

        pieces = ['"', "'", '\\', '\n', '\r', ' ', '\t', ';', '&', '|', '(', 'cd', 'CD ', 'pushd ', 'sl ',
                  'a.md', 'b c.md', 'x', '.md', '$', '>']
        rng = random.Random(212)
        for _ in range(4000):
            command = ''.join(rng.choice(pieces) for _ in range(rng.randint(0, 24)))
            if module._POWERSHELL_APOSTROPHE.search(command) or module._POSIX_APOSTROPHE.search(command):
                continue  # an apostrophe inside a name is read as one, unlike before
            for powershell in (False, True):
                self.assertEqual(module.markdown_tokens(command, powershell=powershell),
                                 old_tokens(command, powershell), repr(command))
            self.assertEqual([m.group(1) for m in module._CHANGE_DIR.finditer(command)],
                             [m.group(1) for m in OLD_CHANGE_DIR.finditer(command)], repr(command))
            plain = command.replace('\\', '')  # the POSIX pattern differs only in backslash escapes
            self.assertEqual([m.group(1) for m in module._POSIX_CHANGE_DIR.finditer(plain)],
                             [m.group(1) for m in OLD_CHANGE_DIR.finditer(plain)], repr(plain))


if __name__ == '__main__':
    unittest.main()
