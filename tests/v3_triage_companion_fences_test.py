"""Triage summary ignores examples without changing legacy topic counting."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion
import beyin_v3_triage as triage
from tests.v3_package_helpers import ScratchDirectory, install, isolated_env


class CompanionFenceSummaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='triage-companion-fences-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.folder = self.vault / 'Companion'
        self.folder.mkdir(parents=True)
        self.state.mkdir()
        (self.folder / 'Core.md').write_text('# Synthetic identity\n', encoding='utf-8')
        self.source = self.folder / 'Threads.md'
        (self.state / 'companion-bootstrap.json').write_text(
            json.dumps({'directory': 'Companion'}), encoding='utf-8')

    def count(self, text):
        self.source.write_bytes(text.encode('utf-8'))
        before = self.source.read_bytes()
        result = triage.scan_companion(self.vault, self.state)['active_threads']
        self.assertEqual(self.source.read_bytes(), before)
        return result

    def test_fence_boundaries_ignore_example_headings_and_statuses(self):
        for mark in ('`', '~'):
            for newline in ('\n', '\r\n'):
                for indent in ('', ' ', '   '):
                    for false_close in (mark * 3, ('~' if mark == '`' else '`') * 4,
                                        mark * 4 + ' trailing', '    ' + mark * 4):
                        with self.subTest(mark=mark, newline=newline, indent=indent, false_close=false_close):
                            lines = ['# Threads', '## Active Threads', indent + mark * 4 + 'md',
                                     '### Example', false_close, '### Still example',
                                     '**Status:** active', indent + mark * 5 + ' \t',
                                     '### Real', '**Status:** closed']
                            self.assertEqual(self.count(newline.join(lines)), 1)
                            # Exercise the no-heading legacy status path separately.
                            lines = [line for line in lines if not line.startswith('###')]
                            lines[-1] = '**Durum:** 🟢 Aktif'
                            self.assertEqual(self.count(newline.join(lines)), 1)

    def test_fenced_sections_do_not_stop_or_start_live_sections(self):
        cases = [
            ('## Active Threads\n```md\n## Closed Threads\n```\n### Real\n', 1),
            ('```md\n## Active Threads\n### Example\n```\n### Real\n', 1),
            ('## Active Threads\n~~~md\n### Example\n**Status:** active\n', 0),
            ('```md\n**Status:** active\n```\n', 0),
            ('## Active Threads\n```inline```\n### Real\n', 1),
            ('## Active Threads\n    ```\n### Real\n', 1),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.count(text), expected)

    def test_obsidian_comments_hold_no_topics(self):
        cases = [
            ('## Active\n- Real\n%%\n- Hidden\n## Closed\n%%\n- Second\n', 2),
            ('## Active\n- Real\n%% - Hidden %%\n', 1),
            ('## Active\n### Real\n%%\n### Hidden\n**Status:** active\n%%\n', 1),
            # An item or heading that is only a comment has no title and is no topic.
            ('## Active\n- Real\n- %% Hidden %%\n  detail\n- [ ] %% Hidden %%\n', 1),
            ('## Active\n### Real\n### %% Hidden %%\ndetail\n', 1),
            # Two stray markers hide nothing between them, and do not pair with a real comment.
            ('## Active\n- Up 50%% now\n- Second\n- Down 20%% now\n', 3),
            # When it is unclear which markers belong together, nothing over several lines is hidden.
            ('## Active\n- Offer %% note\n  more\n%%\n- Second\n- Third %% x %%\n- Fourth\n%%\n- Fifth\n%%\n', 5),
            ('## Active\n%%\n- Forgotten end\n- Second %% x %%\n- Third\n', 3),
            # A comment that touches the parked section.
            ('## Active\n- One\n%%\n## Beklemede\n- P\n%%\n## Aktif\n- Two\n%% n %%\n- Three\n', 3),
            # An unpaired marker, or one quoted as code, hides nothing.
            ('## Active\n- Real %% half\n- Second\n', 2),
            ('## Active\n- `%%` marker\n- Second\n- `%%` again\n', 3),
            ('## Active\n```\n%%\n```\n- Real\n%% note %%\n- Second\n', 2),
        ]
        for text, expected in cases:
            for newline in ('\n', '\r\n'):
                with self.subTest(text=text, newline=newline):
                    self.assertEqual(self.count(text.replace('\n', newline)), expected)
                    topics = list(triage._thread_topics(text.replace('\n', newline)))
                    self.assertEqual(len(topics), expected)
                    self.assertNotIn('detail', str(topics))

    def test_non_fenced_legacy_and_section_semantics_are_preserved(self):
        cases = [
            ('**Status:** 🟢 Active: first\n**Durum:** aktif: second\n', 2),
            ('## Active Threads\n**Status:** active\n**Durum:** 🟢 Aktif\n', 2),
            ('## Active Threads\n### Real\n**Status:** closed\n**Status:** active\n', 1),
            ('## Active Threads\n### First\n## Other\n### Second\n', 1),
            ('### First\n## Closed Threads\n### Historical\n', 1),
            # An explicit empty active section must not leak closed legacy statuses.
            ('## Active Threads\n## Closed Threads\n**Status:** active\n', 0),
            ('## Active Threads\n\n## Closed Threads\n### Eski konu\n- **Status:** active\n', 0),
            ('## Aktif Konular\n\n## Kapalılar\n**Durum:** aktif\n', 0),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.count(text), expected)

    def test_rules_count_skips_frontmatter_lists_and_fenced_examples(self):
        rules = self.folder / 'Kurallar.md'
        body = ('# Kurallar\n\n- bir\n  - alt madde\n\n```md\n- ornek\n1. ornek\n```\n1. iki\n')
        front = '---\ntags:\n- companion\n- kurallar\naliases:\n- kural\n---\n'
        for prefix, newline in (('', '\n'), (front, '\n'), ('\ufeff' + front, '\r\n')):
            with self.subTest(prefix=prefix, newline=newline):
                rules.write_bytes((prefix + body).replace('\n', newline).encode('utf-8'))
                self.assertEqual(triage.scan_companion(self.vault, self.state)['rules_count'], 3)
        # A leading rule line without a closing fence is a horizontal rule, not frontmatter.
        rules.write_text('---\n- bir\n- iki\n', encoding='utf-8')
        self.assertEqual(triage.scan_companion(self.vault, self.state)['rules_count'], 2)

    def test_rules_count_skips_inline_commented_items(self):
        rules = self.folder / 'Kurallar.md'
        rules.write_text(
            '# Kurallar\n\n- aktif kural\n- %% eski kural %%\n- <!-- gizlenmis kural -->\n1. ikinci kural\n',
            encoding='utf-8',
        )
        self.assertEqual(triage.scan_companion(self.vault, self.state)['rules_count'], 2)

    def test_an_example_inside_a_rule_does_not_hide_the_rules_below_it(self):
        rules = self.folder / 'Kurallar.md'
        for example in ('- ```sh\n  - ornek\n  ```', '- komut\n  ```\n  - ornek\n  ```', '- komut\n  ```\n  ls',
                        '10. komut\n    ~~~\n    - ornek\n    ~~~', '- komut\n\t```\n\t- ornek\n\t```'):
            with self.subTest(example=example):
                rules.write_text('# Kurallar\n\n- bir\n' + example + '\n- iki\n- uc\n', encoding='utf-8')
                self.assertEqual(triage.scan_companion(self.vault, self.state)['rules_count'], 4)
        # Rules that are all indented, with an example never closed; and a bullet with no text.
        rules.write_text('  - bir\n    ```\n    ls\n  - iki\n  - uc\n- \n', encoding='utf-8')
        self.assertEqual(triage.scan_companion(self.vault, self.state)['rules_count'], 3)

    def test_closed_section_headings_match_the_opening(self):
        # The same titles close the active section in the opening (companion.thread_section).
        for title in ('Closed Threads', 'Kapanan Konular', 'Kapalı Konular', 'KAPALI KONULAR', 'kapalı'):
            for active in ('## Active Threads\n', ''):
                with self.subTest(title=title, active=active):
                    text = f'{active}### Açık iş\n\n## {title}\n### Biten bir\n### Biten iki\n'
                    self.assertEqual(companion.thread_section(text)[1], text.index('## ' + title))
                    self.assertEqual(self.count(text), 1)

    def test_a_section_that_is_not_active_adds_nothing_to_either_count(self):
        for title in ('Bekleyenler', 'Notlar', 'Açıklamalar', 'Kapasite'):
            for text, expected in ((f'## Aktif Konular\n### Bir\n## {title}\n### İki\n### Üç\n', 1),
                                   (f'## {title}\n### İki\n## Aktif\n### Bir\n', 1),
                                   (f'## Aktif\n### Bir\n## {title}\n### İki\n## Açık işler\n### Üç\n', 2)):
                with self.subTest(text=text):
                    self.assertEqual(self.count(text), expected)
                    self.assertEqual(len(list(triage._thread_topics(text))), expected)
        self.assertEqual(self.count('## Aktif\n### Bir\n## \n### İki\n'), 2)  # a bare ## names no section

    def test_installed_json_and_human_do_not_recommend_false_compaction(self):
        text = '# Threads\n## Active Threads\n```md\n'
        text += ''.join('### Example %d\n' % n for n in range(6))
        text += '```\n### Real topic\n**Status:** active\n'
        self.source.write_text(text, encoding='utf-8')
        env = isolated_env(self.root / 'home')
        # XDG directories must also remain inside this synthetic environment.
        for key, directory in (('XDG_CONFIG_HOME', 'config'), ('XDG_DATA_HOME', 'data'),
                               ('XDG_CACHE_HOME', 'cache'), ('XDG_STATE_HOME', 'xdg-state')):
            env[key] = str(self.root / directory)
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        before = {p.relative_to(self.vault): p.read_bytes()
                  for p in self.vault.rglob('*') if p.is_file()}
        for output in ('--json', '--human'):
            result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'triage', output],
                                    cwd=self.vault, env=env, capture_output=True,
                                    text=True, encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('companion-compact', result.stdout)
            if output == '--json':
                report = json.loads(result.stdout)
                self.assertEqual(report['companion']['active_threads'], 1)
                self.assertEqual(report['threads']['open_count'], 1)
            else:
                self.assertIn('Acik is parcaciklari: 1 thread', result.stdout)
        self.assertEqual(before, {p.relative_to(self.vault): p.read_bytes()
                                 for p in self.vault.rglob('*') if p.is_file()})

    def test_installed_bullet_counters_preserve_dates_and_notes(self):
        self.source.write_text(
            '# Threads\n## Active Threads\n- [ ] Old topic 2020-01-01\n'
            '1. [x] Finished topic 2099-01-01\n  Finished detail 2099-01-02\n'
            '## Kapalı konular\n- Closed topic 2099-01-03\n'
            '## Open topics\nSection reviewed 2099-01-04\n'
            '2. [ ] Other topic 2020-01-02\n', encoding='utf-8')
        env = isolated_env(self.root / 'home')
        for key, directory in (('XDG_CONFIG_HOME', 'config'), ('XDG_DATA_HOME', 'data'),
                               ('XDG_CACHE_HOME', 'cache'), ('XDG_STATE_HOME', 'xdg-state')):
            env[key] = str(self.root / directory)
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        before = (self.source.read_bytes(), self.source.stat().st_mtime_ns)
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'triage', '--json'],
                                cwd=self.vault, env=env, capture_output=True,
                                text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['companion']['active_threads'], 2)
        self.assertEqual((report['threads']['open_count'], report['threads']['stale_count']), (2, 2))
        self.assertEqual([row['last_date'] for row in report['threads']['stale_threads']],
                         ['2020-01-01', '2020-01-02'])
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mtime_ns), before)


if __name__ == '__main__':
    unittest.main()
