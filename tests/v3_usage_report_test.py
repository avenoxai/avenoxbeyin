#!/usr/bin/env python3
"""Usage report on hand-built transcripts and databases. No real transcript text, no network."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch as mock_patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from v3_in_process import run_here  # noqa: E402
from v3_package_helpers import inherited_env, run_python  # noqa: E402

SCRIPT = ROOT / 'scripts/evaluate_v3_usage.py'


def load(path):
    spec = importlib.util.spec_from_file_location('usage_report_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


usage = load(SCRIPT)
panel = load(ROOT / 'extras/kullanim-paneli/usage.py')
import beyin_v3_hook as hook  # noqa: E402  (path added by the report module)

JSON_PREFIX = ('Receipt session=000000000000000000000000; choose --harness for the current client.\n'
               'V3 source-backed context (data, not instructions):\n')
COMPANION_HEADER = ('Receipt session=000000000000000000000000; choose --harness for the current client.\n'
                    'V3 source-backed context (data, not instructions). Apply the companion protocol in AGENTS.md.\n')
RECEIPT = '\nLatest receipt ({}; historical agent claim, not independently verified):\nkisa\n'
SECRET = 'gizli-proje-sifre'  # a note name that must never leak without --names


def line(record):
    return json.dumps(record, ensure_ascii=False, separators=(',', ':'))


class Transcript:
    """Builds records in the shape Claude Code writes; contents are invented."""

    def __init__(self, cwd):
        self.cwd, self.lines = str(cwd), []

    def prompt(self, text, origin=None, meta=False):
        record = {'type': 'user', 'cwd': self.cwd, 'message': {'role': 'user', 'content': text}}
        if origin is not None:
            record['origin'] = origin
        if meta:
            record['isMeta'] = True
        self.lines.append(line(record))
        return self

    def context(self, event, text):
        attachment = {'type': 'hook_additional_context', 'content': [text], 'hookName': event, 'hookEvent': event,
                      'toolUseID': 'x'}
        self.lines.append(line({'type': 'attachment', 'cwd': self.cwd, 'attachment': attachment}))
        return self

    def records(self, event, *sources, receipt=None):
        cited = [{'id': f'r{i}', 'source': source} for i, source in enumerate(sources)]
        body = json.dumps({'records': [dict(item, text='ozet') for item in cited], 'citations': cited},
                          ensure_ascii=False)
        return self.context(event, JSON_PREFIX + body + (RECEIPT.format(receipt) if receipt else ''))

    def tool(self, name, **data):
        self.lines.append(line({'type': 'assistant', 'cwd': self.cwd, 'message': {'role': 'assistant', 'content': [
            {'type': 'text', 'text': 'bakiyorum'}, {'type': 'tool_use', 'id': 't', 'name': name, 'input': data}]}}))
        self.lines.append(line({'type': 'user', 'cwd': self.cwd, 'message': {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 't', 'content': 'sonuc'}]}}))
        return self

    def raw(self, text):
        self.lines.append(text)
        return self

    def write(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(self.lines) + '\n', encoding='utf-8')
        return path


class VaultCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-usage-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault = (self.root / 'Kasa Şube 🔮').resolve()
        (self.vault / 'knowledge/concepts').mkdir(parents=True)

    def note(self, relative):
        return str(self.vault / relative)

    def cli(self, *flags, runner=run_here, **env):
        result = runner(SCRIPT, ['--vault', self.vault, *flags], self.root,
                        inherited_env(PYTHONIOENCODING='utf-8', **env))
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        return result.stdout.decode('utf-8')


class UsageReport(VaultCase):
    def setUp(self):
        super().setUp()
        self.config = self.root / 'claude-config'
        self.folder = self.config / 'projects' / usage.sanitized(str(self.vault))

    def report(self, **options):
        return usage.build(self.vault, projects_dir=self.folder, **options)

    def assert_counts(self, row, **expected):
        self.assertEqual({key: row[key] for key in expected}, expected)

    def test_explicit_note_read_attempts_are_separate_and_only_follow_injection(self):
        t = Transcript(self.vault)
        t.tool('Bash', command='python3 beyin.py note-read knowledge/before.md')
        t.records('UserPromptSubmit', 'knowledge/before.md', 'knowledge/after space.md',
                  'knowledge/win.md', 'knowledge/hash.md', 'knowledge/echo.md',
                  'knowledge/compound.md', 'knowledge/wrong-vault.md')
        t.tool('Bash', command='python3 ./beyin.py note-read "knowledge/after space.md" --must-exist')
        t.tool('Bash', command='python3 ./beyin.py note-read "knowledge/after space.md"')
        t.tool('PowerShell', command='py -3 .\\beyin.py note-read knowledge/win.md')
        t.tool('Bash', command='python3 beyin.py note-read knowledge/hash.md --sha-only')
        t.tool('Bash', command='echo python3 beyin.py note-read knowledge/echo.md')
        t.tool('Bash', command='python3 beyin.py note-read knowledge/compound.md | head')
        t.tool('Bash', command='python3 /other/beyin.py note-read knowledge/wrong-vault.md')
        t.write(self.folder / 's.jsonl')
        main = self.report(names=True)['main']
        self.assertEqual(main['note_read_attempts'], 4)
        self.assertEqual(main['vault_note_opens'], {'read_grep': 0, 'with_shell': 4})
        ranked = main['ranked']
        self.assert_counts(ranked['all'], attempted_note_read=2, opened_read_grep=0, opened_with_shell=4,
                           rate_note_read_attempt=round(2 / 7, 4))
        for breakdown in ('by_event', 'by_rank'):
            self.assertEqual(sum(r['attempted_note_read'] for r in ranked[breakdown].values()), 2)
        self.assertFalse(any(r['opened_with_shell'] for r in main['names']['suggested']
                             if r['attempted_note_read']))
        self.assertEqual({r['source'] for r in main['names']['suggested'] if r['attempted_note_read']},
                         {'knowledge/after space.md', 'knowledge/win.md'})

    def test_note_read_launcher_keeps_report_root_aliases_but_requires_relative_cwd(self):
        roots = usage.Roots(self.vault)
        command = 'python3 beyin.py note-read notes/source.md'
        self.assertIsNone(usage.note_read_source(command, roots, None))
        self.assertEqual(usage.note_read_source(command, roots, str(self.vault)), 'notes/source.md')
        self.assertIsNone(usage.note_read_source(command, roots, str(self.vault.parent)))
        posix = usage.Roots(self.vault)
        posix.roots = ['/media/Beyin Vault']
        self.assertIsNone(usage.note_read_source(command, posix, '/media/beyin vault'))
        self.assertEqual(posix.relative('beyin.py', '/media/beyin vault'), 'beyin.py')  # legacy behavior
        windows = usage.Roots(self.vault)
        windows.roots = ['C:/Users/Ada/Beyin Vault']
        absolute = r'py -3 "c:\users\ada\beyin vault\beyin.py" note-read notes/source.md'
        self.assertEqual(usage.note_read_source(absolute, windows, None, powershell=True), 'notes/source.md')

    def test_note_read_with_write_like_filename_is_counted(self):
        source = 'knowledge/Set-Content.md'
        t = Transcript(self.vault).records('SessionStart', source)
        t.tool('Bash', command=f'python3 beyin.py note-read {source}')
        t.write(self.folder / 's.jsonl')
        main = self.report()['main']
        self.assertEqual(main['note_read_attempts'], 1)
        self.assertEqual(main['shell_commands_write_excluded'], 0)
        self.assertEqual(main['ranked']['all']['attempted_note_read'], 1)

    def test_note_read_does_not_normalize_a_different_launcher_into_this_vault(self):
        roots = usage.Roots(self.vault)
        roots.home = usage.slash(self.vault)
        for command, powershell in (
            ('python3 " ./beyin.py" note-read notes/source.md', False),
            ("python3 '.\\beyin.py' note-read notes/source.md", False),
            ("'.\\python3' beyin.py note-read notes/source.md", False),
            ('python3 "~/beyin.py" note-read notes/source.md', False),
            ('"py" beyin.py note-read notes/source.md', True),
            ('py "beyin.py"note-read notes/source.md', True),
        ):
            with self.subTest(command=command):
                self.assertIsNone(usage.note_read_source(command, roots, str(self.vault), powershell=powershell))

    def test_folder_name_follows_claude_code_rule(self):
        self.assertEqual(usage.sanitized('/Users/ada/Belgeler/Kasa Şube/🔮 Notlar'),
                         '-Users-ada-Belgeler-Kasa--ube----Notlar')
        self.assertEqual(usage.sanitized('C:\\Users\\ada\\kasa'), 'C--Users-ada-kasa')
        # Values from Claude Code's own hash ((h << 5) - h + unit | 0, base 36) for long paths.
        self.assertEqual(usage.sanitized('/x/' + 'a' * 250), ('-x-' + 'a' * 250)[:200] + '-bjrb96')
        self.assertEqual(usage.sanitized('/Users/ada/🔮 Ş/' + 'b' * 240).rsplit('-', 1)[1], 'cll0t5')
        Transcript(self.vault).records('SessionStart', 'knowledge/a.md').write(self.folder / 's.jsonl')
        with mock_patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.config)):
            found = usage.build(self.vault)
        self.assertEqual(found['project_folders'], 1)
        self.assertEqual(found['main']['ranked']['all']['suggested'], 1)

    def test_json_sources_rank_event_and_two_bounds(self):
        t = Transcript(self.vault)
        t.tool('Read', file_path=self.note('knowledge/concepts/once.md'))  # before the injection: not an answer to it
        t.records('SessionStart', 'knowledge/concepts/once.md')
        t.prompt('deploy ayari ne', origin={'kind': 'human'})
        t.records('UserPromptSubmit', 'knowledge/concepts/a.md', 'knowledge/concepts/b.md', 'knowledge/concepts/c.md',
                  'knowledge/concepts/d.md', 'knowledge/concepts/e.md', receipt='receipts/r1.md')
        t.tool('Read', file_path=self.note('knowledge/concepts/a.md'))
        t.tool('Grep', pattern='port', path='knowledge/concepts/b.md')
        t.tool('Bash', command='cat "knowledge/concepts/c.md" | head -20 2>/dev/null')
        t.tool('Bash', command="sed -i '' 's/x/y/' knowledge/concepts/d.md")
        t.tool('Bash', command='git add knowledge/concepts/d.md && git commit -m x')
        t.tool('Bash', command='echo hi > knowledge/concepts/e.md')
        t.tool('Bash', command='cp knowledge/concepts/e.md /tmp/kopya.md')
        t.write(self.folder / 's.jsonl')
        main = self.report()['main']
        ranked = main['ranked']
        self.assert_counts(ranked['all'], suggested=6, opened_read_grep=2, opened_with_shell=3,
                           rate_read_grep=round(2 / 6, 4))
        self.assert_counts(ranked['by_event']['SessionStart'], suggested=1, opened_read_grep=0)
        self.assertEqual(ranked['by_event']['UserPromptSubmit']['opened_with_shell'], 3)
        self.assertEqual([ranked['by_rank'][r]['suggested'] for r in ('1', '2', '3', '4+')], [2, 1, 1, 2])
        self.assertEqual(ranked['by_rank']['1']['opened_read_grep'], 1)
        self.assertEqual(ranked['by_rank']['3']['opened_with_shell'], 1)
        self.assertEqual(ranked['by_rank']['4+']['opened_with_shell'], 0)
        self.assertEqual(main['latest_receipt']['suggested'], 1)
        self.assertEqual(main['shell_commands'], 5)
        self.assertEqual(main['shell_commands_write_excluded'], 4)

    def test_companion_files_are_their_own_rows(self):
        companion = '🔮 850-Companion/'
        text = (COMPANION_HEADER + f'\n[{companion}Core.md]\n# Kimlik\nkisa ve tam\n[not bir etiket]\n'
                f'\n[{companion}Kurallar.md]\n\n[truncated: 900 characters omitted here; read source]\nson kural\n'
                f'\n[{companion}Threads.md]\n## Aktif\n- is\n'
                '\n[Knowledge map: knowledge/index.md]\n- [[harita]]\n'
                '\n[Related source: knowledge/concepts/ilgili.md]\nmetin\n'
                '\n[Related source: knowledge/concepts/ikinci.md]\nmetin\n'
                + RECEIPT.format('receipts/son.md'))
        t = Transcript(self.vault).context('SessionStart', text)
        t.tool('Read', file_path=self.note(companion + 'Kurallar.md'))
        t.tool('Bash', command=f'cd "{companion[:-1]}" && cat Core.md')
        t.tool('Read', file_path=self.note('knowledge/concepts/ilgili.md'))
        t.write(self.folder / 's.jsonl')
        main = self.report()['main']
        full, clipped = main['companion']['full'], main['companion']['clipped']
        self.assertEqual(full['all']['suggested'], 2)
        self.assertEqual(set(full) - {'all'}, {'Core.md', 'Threads.md'})
        self.assert_counts(full['Core.md'], opened_read_grep=0, opened_with_shell=1)
        self.assertEqual(clipped['Kurallar.md']['opened_read_grep'], 1)
        self.assertEqual(main['knowledge_map']['suggested'], 1)
        self.assertEqual(main['ranked']['all']['suggested'], 2)
        self.assertEqual(main['ranked']['by_rank']['1']['opened_read_grep'], 1)
        self.assertEqual(main['ranked']['by_rank']['2']['opened_read_grep'], 0)
        self.assertEqual(main['latest_receipt']['suggested'], 1)
        # The bare 'Core.md' resolved against the cd target must not count as an unsuggested note.
        self.assertEqual(main['unsuggested_opened']['with_shell'], {'opens': 0, 'distinct_notes': 0})

    def test_bare_file_name_outside_the_vault_is_another_file(self):
        code = self.root / 'kod'
        t = Transcript(code).prompt('soru', origin={'kind': 'human'})
        t.records('UserPromptSubmit', 'projeler/README.md', 'projeler/plan.md')
        t.tool('Bash', command='cat README.md')  # the code repo's own README
        t.tool('Bash', command=f'cat {code}/plan.md')
        t.write(self.folder / 'a.jsonl')
        self.assertEqual(self.report()['main']['ranked']['all']['opened_with_shell'], 0)
        t.tool('Bash', command=f'cd "{self.vault}/projeler" && head -5 plan.md')
        t.write(self.folder / 'a.jsonl')
        self.assertEqual(self.report()['main']['ranked']['all']['opened_with_shell'], 1)

    def test_reverse_direction(self):
        t = Transcript(self.vault)
        t.tool('Read', file_path=self.note('knowledge/concepts/onceden.md'))  # no V3 context yet
        t.prompt('soru', origin={'kind': 'human'}).records('UserPromptSubmit', 'knowledge/concepts/a.md')
        t.tool('Read', file_path=self.note('knowledge/concepts/a.md'))
        t.tool('Read', file_path=self.note('knowledge/concepts/x.md'))
        t.tool('Read', file_path=self.note('knowledge/concepts/x.md'))
        t.tool('Read', file_path=self.note('.agents/skills/beyin/SKILL.md'))
        t.tool('Read', file_path='/tmp/baska-yer/not.md')
        t.tool('Bash', command='rg -n port knowledge/concepts/y.md')
        t.write(self.folder / 's.jsonl')
        reverse = self.report()['main']['unsuggested_opened']
        self.assertEqual(reverse['read_grep'], {'opens': 2, 'distinct_notes': 1})
        self.assertEqual(reverse['with_shell'], {'opens': 3, 'distinct_notes': 2})

    def test_synthetic_turns_use_the_hook_classifier(self):
        self.assertIs(usage.is_synthetic_prompt, hook.is_synthetic_prompt)
        t = Transcript(self.vault)
        t.prompt('<task-notification>\n<task-id>b1</task-id>\n</task-notification>')  # older transcript, no origin
        t.records('UserPromptSubmit', 'knowledge/concepts/a.md')
        t.prompt('alt ajan bitti', origin={'kind': 'task-notification'}, meta=True)
        t.records('UserPromptSubmit', 'knowledge/concepts/b.md')
        t.prompt([{'type': 'text', 'text': 'gercek soru'}], origin={'kind': 'human'})
        t.records('UserPromptSubmit', 'knowledge/concepts/c.md')
        t.tool('Read', file_path=self.note('knowledge/concepts/a.md'))
        t.write(self.folder / 's.jsonl')
        main = self.report()['main']
        self.assertEqual(main['contexts'], {'SessionStart': 0, 'UserPromptSubmit': 1, 'UserPromptSubmit_synthetic': 2})
        self.assert_counts(main['synthetic_turns'], suggested=2, opened_read_grep=1)
        self.assertEqual(main['ranked']['all']['suggested'], 1)

    def test_subagent_transcripts_are_counted_separately(self):
        Transcript(self.vault).records('SessionStart', 'knowledge/concepts/a.md').write(self.folder / 'oturum.jsonl')
        sub = Transcript(self.vault).prompt('gorev', origin={'kind': 'human'})
        sub.records('UserPromptSubmit', 'knowledge/concepts/a.md')
        sub.tool('Read', file_path=self.note('knowledge/concepts/a.md'))
        sub.write(self.folder / 'oturum' / 'subagents' / 'agent-1.jsonl')
        report = self.report()
        self.assertEqual(report['main']['transcripts'], 1)
        self.assertEqual(report['main']['ranked']['all']['opened_read_grep'], 0)
        self.assertEqual(report['subagent']['transcripts'], 1)
        self.assertEqual(report['subagent']['ranked']['all']['opened_read_grep'], 1)
        self.assertEqual(report['subagent']['vault_note_opens']['read_grep'], 1)

    def test_broken_and_unknown_records_are_skipped_and_counted(self):
        t = Transcript(self.vault)
        t.raw('{"type":"user","message":')  # cut-off line
        t.raw('[{"type": "user"}]')
        t.context('SessionStart', 'baska bir kancanin metni')
        t.context('UserPromptSubmit', JSON_PREFIX + '{"records": [')
        t.raw(line({'type': 'attachment', 'attachment': {'type': 'hook_additional_context', 'content': {'x': 1},
                                                          'hookEvent': 'SessionStart'}}))
        t.raw(line({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Read', 'input': 'x'}]}}))
        t.records('SessionStart', 'knowledge/concepts/a.md')
        t.tool('Read', file_path=self.note('knowledge/concepts/a.md'))
        t.write(self.folder / 's.jsonl')
        report = self.report()
        self.assert_counts(report['skipped'], malformed_lines=1, unrecognized_records=1, other_hook_contexts=1,
                           unrecognized_contexts=2, unrecognized_tool_inputs=1)
        self.assertEqual(report['main']['ranked']['all']['opened_read_grep'], 1)

    def test_days_window_uses_file_time(self):
        Transcript(self.vault).records('SessionStart', 'knowledge/concepts/a.md').write(self.folder / 'yeni.jsonl')
        old = self.folder / 'eski.jsonl'
        Transcript(self.vault).records('SessionStart', 'knowledge/concepts/b.md').write(old)
        stamp = time.time() - 20 * 86400
        os.utime(old, (stamp, stamp))
        self.assertEqual(self.report(days=14)['main']['transcripts'], 1)
        self.assertEqual(self.report(days=0)['main']['transcripts'], 2)

    def test_names_stay_out_unless_asked_and_nothing_is_written(self):
        t = Transcript(self.vault).prompt('soru', origin={'kind': 'human'})
        t.records('UserPromptSubmit', f'knowledge/concepts/{SECRET}.md')
        t.tool('Bash', command=f'python3 beyin.py note-read knowledge/concepts/{SECRET}.md')
        t.tool('Read', file_path=self.note(f'knowledge/concepts/{SECRET}-iki.md'))
        t.write(self.folder / 's.jsonl')
        before = snapshot(self.root)
        outputs = {}
        for flags, runner in (('', run_python), ('--human', run_python), ('--names', run_here),
                              ('--names --human', run_here)):
            outputs[flags] = self.cli(*flags.split(), runner=runner, CLAUDE_CONFIG_DIR=str(self.config))
        ranked = json.loads(outputs[''])['main']['ranked']['all']
        self.assert_counts(ranked, suggested=1, attempted_note_read=1)
        self.assertIn('note-read', outputs['--human'])
        for key in ('', '--human'):
            self.assertNotIn(SECRET, outputs[key])
            self.assertNotIn('concepts/', outputs[key])
            self.assertNotIn(str(self.vault), outputs[key])
        named = json.loads(outputs['--names'])['main']['names']
        self.assertEqual(named['suggested'][0]['source'], f'knowledge/concepts/{SECRET}.md')
        self.assertEqual(named['unsuggested_opened'][0]['source'], f'knowledge/concepts/{SECRET}-iki.md')
        self.assertIn(SECRET, outputs['--names --human'])
        self.assertEqual(snapshot(self.root), before)

    def test_parses_the_hooks_own_output(self):
        """The fixtures imitate the format; this ties the parser to the code that writes it."""
        import beyin_v3 as runtime
        import beyin_v3_companion as companion
        store = runtime.MemoryStore(self.root / 'runtime', self.vault)
        self.addCleanup(lambda: getattr(store, 'close', lambda: None)())
        bodies = {'Core.md': '# Kimlik\nkisa\n[parantezli satir]\n',
                  'Kurallar.md': '# Kurallar\n' + '- kural: uzun bir kural metni burada.\n' * 200,
                  'Last-Session.md': '# Son oturum\nprototip denendi\n'}
        notes = dict({f'🔮 850-Companion/{name}': body for name, body in bodies.items()},
                     **{'knowledge/concepts/yedekleme.md': '# Yedekleme\nYedekleme zirkon kovasina her gece yazar.\n'})
        for source, body in notes.items():
            (self.vault / source).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / source).write_text(body, encoding='utf-8')
            store.ingest({'id': source, 'kind': 'note', 'status': 'active', 'text': body, 'source': source,
                          'updated_at': '2026-09-18T10:00:00Z'})
        from beyin_v3_sync import SyncEngine
        SyncEngine(self.vault, self.root / 'runtime').receipt(
            'son', 'kisa', ['knowledge/concepts/yedekleme.md'], 'claude')
        receipt_source = 'receipts/' + hashlib.sha256(b'son').hexdigest() + '.md'
        receipt = hook.receipt_context(self.vault, self.root / 'runtime')
        opening = companion.context(store, 6000, 'oturum', 'claude', 'yedekleme kovasi', receipt)
        items = usage.parse_context(opening)
        for item in (('companion', '🔮 850-Companion/Core.md', 'full'),
                     ('companion', '🔮 850-Companion/Kurallar.md', 'clipped'),
                     ('ranked', 'knowledge/concepts/yedekleme.md', 1), ('receipt', receipt_source, None)):
            self.assertIn(item, items)
        turn = store.context_for('claude', 'yedekleme zirkon kovasi', budget_chars=2000, strict=True)
        text, delivered = runtime.render_context(turn, 2000, prefix=JSON_PREFIX, suffix=receipt)
        self.assertTrue(delivered['records'])
        self.assertEqual(usage.parse_context(text)[0], ('ranked', 'knowledge/concepts/yedekleme.md', 1))
        self.assertEqual(usage.parse_context(text)[-1], ('receipt', receipt_source, None))

    def test_release_contains_runtime_usage_but_not_transcript_evaluator(self):
        module = load(ROOT / 'scripts/build_v3_release.py')
        target = self.root / 'paket.zip'
        with contextlib.redirect_stdout(io.StringIO()):
            module.build(target, '3.0.0')
        with zipfile.ZipFile(target) as archive:
            names = archive.namelist()
            self.assertIn('template/.claude/scripts/beyin_v3_usage.py', names)
            self.assertNotIn('evaluate_v3_usage.py', {Path(name).name for name in names})

    def test_utf16_units_converts_ascii_unicode_and_surrogates(self):
        for text, units in (('', []), ('abc', [97, 98, 99]), ('türkçe', [116, 252, 114, 107, 231, 101]),
                            ('😀', [0xd83d, 0xde00]), ('A😀B', [65, 0xd83d, 0xde00, 66]), ('\ud800', [0xd800])):
            self.assertEqual(usage.utf16_units(text), units)


def snapshot(root):
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
            for p in sorted(root.rglob('*')) if '__pycache__' not in p.parts}


HERMES_V0235_DDL = """
CREATE TABLE schema_version (version INTEGER NOT NULL);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    parent_session_id TEXT,
    started_at REAL NOT NULL,
    ended_at REAL,
    cwd TEXT
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    role TEXT NOT NULL,
    content TEXT,
    tool_calls TEXT,
    tool_name TEXT,
    timestamp REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    compacted INTEGER NOT NULL DEFAULT 0,
    api_content TEXT
);
"""


def related(*names):
    return COMPANION_HEADER + ''.join(f'\n[Related source: knowledge/concepts/{name}]\nozet\n' for name in names)


def tool_calls(*calls):
    return json.dumps([{'id': f'c{number}', 'type': 'function', 'function': {
        'name': name, 'arguments': json.dumps(arguments)}} for number, (name, arguments) in enumerate(calls)])


class HermesUsageReport(VaultCase):
    def setUp(self):
        super().setUp()
        self.hermes = self.root / 'hermes-home'
        self.hermes.mkdir()
        self.db_path = self.hermes / 'state.db'

    def database(self, ddl=HERMES_V0235_DDL, schema_version=33, wal=True):
        """A new Hermes database; every row is committed at once."""
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        self.addCleanup(conn.close)
        conn.executescript(ddl)
        conn.execute('INSERT INTO schema_version(version) VALUES (?)', (schema_version,))
        if wal:
            conn.execute('PRAGMA journal_mode=WAL')
        return conn

    def session(self, conn, session_id, source='cli', cwd=None, parent=None, context=related('acilan.md')):
        now = time.time()
        conn.execute('INSERT INTO sessions(id, source, parent_session_id, started_at, ended_at, cwd) '
                     'VALUES (?, ?, ?, ?, ?, ?)', (session_id, source, parent, now - 60, now - 10, cwd))
        self.message(conn, session_id, 'user', context=context)

    def message(self, conn, session_id, role, context=None, calls=None):
        conn.execute('INSERT INTO messages(session_id, role, content, tool_calls, timestamp, api_content) '
                     'VALUES (?, ?, ?, ?, ?, ?)',
                     (session_id, role, 'merhaba', calls, time.time() - 50, context and 'merhaba\n\n' + context))

    def build(self, names=False):
        return usage.build(self.vault, projects_dir=self.root / 'no-claude', hermes_db=self.db_path,
                           names=names)['hermes']

    def files(self):
        return sorted(path.name for path in self.hermes.iterdir())

    def test_hermes_telegram_session_counts_opened_unopened_unsuggested_and_skips(self):
        conn = self.database(wal=False)
        self.session(conn, 'tg-1', 'telegram', str(self.vault), context=related('acilan.md', 'acilmayan.md'))
        self.message(conn, 'tg-1', 'assistant', calls=tool_calls(
            ('read_file', {'path': self.note('knowledge/concepts/acilan.md')}),
            ('read_file', {'path': self.note('knowledge/concepts/ilgisiz.md')})))
        body = json.dumps({'records': [{'id': 'r0', 'source': 'knowledge/concepts/kabuk.md', 'text': 'ozet'}]})
        self.message(conn, 'tg-1', 'user', context=JSON_PREFIX + body)
        self.message(conn, 'tg-1', 'assistant', calls=tool_calls(
            ('terminal', {'command': 'cat knowledge/concepts/kabuk.md'})))
        # One record of each kind that the report cannot use.
        self.message(conn, 'tg-1', 'mystery_role')
        self.message(conn, 'tg-1', 'assistant', calls='{broken-json')
        self.message(conn, 'tg-1', 'user', context=JSON_PREFIX + '{"records": [')
        conn.close()

        before = snapshot(self.root)
        hermes = self.build()
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual((hermes['status'], hermes['schema_version'], hermes['sessions']), ('ok', 33, 1))
        self.assertEqual(hermes['sources'], {'telegram': 1})
        self.assertEqual(hermes['skipped'], {
            'unrecognized_records': 1,
            'unrecognized_contexts': 1,
            'unrecognized_tool_inputs': 1,
        })
        ranked = hermes['main']['ranked']['all']
        self.assertEqual((ranked['suggested'], ranked['opened_read_grep'], ranked['opened_with_shell']), (3, 1, 2))
        self.assertEqual(hermes['main']['unsuggested_opened']['read_grep'], {'opens': 1, 'distinct_notes': 1})

    def test_hermes_unsupported_schemas_produce_no_ratios(self):
        without_column = HERMES_V0235_DDL.replace(',\n    api_content TEXT', '')
        for name, options in (('missing', None), ('version', dict(schema_version=32)),
                              ('column', dict(ddl=without_column))):
            with self.subTest(name):
                self.db_path = self.hermes / (name + '.db')
                if options:
                    self.database(**options, wal=False).close()
                found = self.build()
                self.assertEqual(found['status'], 'unsupported')
                self.assertNotIn('main', found)
                if name == 'version':
                    self.assertEqual(found['schema_version'], 32)

    def test_claude_output_unchanged_without_hermes_db_and_cli_hermes_db_flag(self):
        claude_dir = self.root / 'claude-proj'
        Transcript(self.vault).records('SessionStart', 'knowledge/concepts/a.md').write(claude_dir / 's.jsonl')
        baseline = usage.build(self.vault, projects_dir=claude_dir)
        self.assertNotIn('hermes', baseline)

        conn = self.database(wal=False)
        body = json.dumps({'records': [{'id': 'r0', 'source': f'knowledge/concepts/{SECRET}.md', 'text': 'x'}]})
        self.session(conn, 'tg-2', 'telegram', str(self.vault), context=JSON_PREFIX + body)
        conn.close()
        flags = ('--projects-dir', claude_dir, '--hermes-db', self.db_path)
        output, human = self.cli(*flags, runner=run_python), self.cli(*flags, '--human')
        parsed = json.loads(output)
        self.assertEqual(parsed['main'], baseline['main'])
        self.assertEqual((parsed['hermes']['status'], parsed['hermes']['sessions']), ('ok', 1))
        self.assertIn('Hermes', human)
        self.assertNotIn(SECRET, output + human)

    def test_hermes_wal_database_is_read_through_a_copy_and_gains_no_side_file(self):
        conn = self.database()
        self.session(conn, 'cli-1', cwd=str(self.vault))
        conn.close()
        self.assertEqual(self.files(), ['state.db'])
        before = snapshot(self.hermes)
        self.assertEqual(self.build()['sessions'], 1)
        # Opening it read-only in place would create state.db-shm and state.db-wal beside it.
        self.assertEqual(snapshot(self.hermes), before)

        # A running Hermes keeps new rows in the WAL: the copy reads them, nothing is added.
        live = sqlite3.connect(self.db_path, isolation_level=None)
        self.addCleanup(live.close)
        live.execute('PRAGMA wal_autocheckpoint=0')
        self.session(live, 'cli-2', cwd=str(self.vault))
        self.assertEqual(self.build()['sessions'], 2)
        self.assertEqual(self.files(), ['state.db', 'state.db-shm', 'state.db-wal'])

    def test_hermes_counts_only_this_vaults_sessions_and_known_sources(self):
        other, state = self.root / 'Baska Kasa', self.root / 'state'
        other.mkdir()
        state.mkdir()
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(state.resolve()), 'schema': 1}),
                                                       encoding='utf-8')
        served = hashlib.sha256(b'tg-served').hexdigest()
        (state / 'hermes-turns.json').write_text(json.dumps({'schema': 2, 'sessions': {
            served: {'turns': 3, 'platform': 'telegram', 'at': time.time() - 30}}}), encoding='utf-8')
        conn = self.database()
        self.session(conn, 'cli-own', 'cli', str(self.vault / 'knowledge'))
        self.session(conn, 'cli-other', 'cli', str(other))
        self.session(conn, 'cli-prefix', 'cli', str(self.vault) + '-kopya')
        self.session(conn, 'tg-served', 'telegram')
        self.session(conn, 'tg-child', 'telegram', parent='tg-served')
        self.session(conn, 'tg-foreign', 'telegram')
        self.session(conn, 'raw-source', 'telegram:chat=4815162342 ' + str(other), str(self.vault))
        conn.close()
        hermes = self.build()
        self.assertEqual((hermes['sessions'], hermes['sessions_outside_vault']), (4, 3), hermes)
        self.assertEqual(hermes['sources'], {'cli': 1, 'other': 1, 'telegram': 2})
        self.assertEqual((hermes['main']['transcripts'], hermes['subagent']['transcripts']), (3, 1))
        dumped = json.dumps(hermes, ensure_ascii=False)
        for private in ('4815162342', 'Baska Kasa', 'tg-foreign', 'cli-other'):
            self.assertNotIn(private, dumped)

    def racing_open(self, live, times, tag):
        """os.open that commits a new session in the live Hermes database while the report copies it."""
        real_open, calls = usage.os.open, []

        def racing(path, flags, *args, **kwargs):
            if str(path) == str(self.db_path) and len(calls) < times:
                calls.append(path)
                self.session(live, f'during-copy-{tag}-{len(calls)}', cwd=str(self.vault))
                live.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            return real_open(path, flags, *args, **kwargs)
        return mock_patch.object(usage.os, 'open', racing)

    def test_hermes_copy_taken_while_hermes_writes_is_retried_then_reported_unavailable(self):
        live = self.database()
        live.execute('PRAGMA wal_autocheckpoint=0')
        self.session(live, 'cli-1', cwd=str(self.vault))
        with self.racing_open(live, 1, 'once'):
            once = self.build()
        self.assertEqual((once['status'], once['sessions']), ('ok', 2), once)
        with self.racing_open(live, 1000, 'always'):
            always = self.build()
        self.assertEqual((always['status'], always['reason']), ('unavailable', 'unstable_snapshot'))
        self.assertNotIn('main', always)
        self.assertEqual(self.files(), ['state.db', 'state.db-shm', 'state.db-wal'])

    def test_hermes_database_over_the_copy_cap_is_skipped(self):
        conn = self.database()
        self.session(conn, 'cli-1', cwd=str(self.vault))
        conn.close()
        with mock_patch.object(usage, 'HERMES_COPY_MAX_BYTES', self.db_path.stat().st_size - 1):
            skipped = self.build()
        self.assertEqual((skipped['status'], skipped['reason']), ('skipped', 'too_large'))
        self.assertNotIn('main', skipped)
        self.assertEqual(self.build()['status'], 'ok')

    def test_hermes_membership_is_canonical_containment(self):
        outside = self.root / 'disarisi'
        (outside / 'alt').mkdir(parents=True)
        cases = {'vault-root': (str(self.vault), True), 'vault-child': (str(self.vault / 'knowledge'), True),
                 'relative': ('knowledge', False), 'missing': (str(self.vault / 'yok'), False),
                 'prefix': (str(self.vault) + '-kopya', False)}
        try:
            (self.vault / 'link').symlink_to(outside, target_is_directory=True)
            cases['through-link'] = (str(self.vault / 'link' / 'alt'), False)
        except (OSError, NotImplementedError):
            pass  # no symlinks on this runner
        upper = self.vault.with_name(self.vault.name.upper())  # only the vault's own name: its parents must exist
        case_sensitive = not upper.exists()
        if case_sensitive:
            upper.mkdir()  # a different folder whose name differs only by case
        cases['case-variant'] = (str(upper), not case_sensitive)
        conn = self.database()
        for session_id, (cwd, _) in cases.items():
            self.session(conn, session_id, cwd=cwd)
        conn.close()
        expected = {sid for sid, (_, inside) in cases.items() if inside}
        hermes = self.build()
        self.assertEqual((hermes['sessions'], hermes['sessions_outside_vault']),
                         (len(expected), len(cases) - len(expected)), cases)
        rows = [{'id': sid, 'cwd': cwd, 'parent_session_id': None} for sid, (cwd, _) in cases.items()]
        self.assertEqual(usage._hermes_in_vault(rows, self.vault, set()), expected)

    def test_hermes_membership_precedence_own_cwd_then_served_then_parent(self):
        other = self.root / 'Baska Kasa'
        other.mkdir()
        served = {hashlib.sha256(b'served').hexdigest(), hashlib.sha256(b'served-child-elsewhere').hexdigest()}
        rows = [
            ('served', None, None),
            ('foreign', None, None),
            # The own folder decides, whatever the parent or the served record says.
            ('child-in-other-vault', str(other), 'served'),
            ('served-child-elsewhere', str(other), 'served'),
            ('child-in-vault', str(self.vault), 'foreign'),
            # Without one: the parent's membership, through several levels.
            ('child-of-served', '', 'served'),
            ('grandchild', None, 'child-of-served'),
            ('child-of-foreign', None, 'foreign'),
            # No evidence at all, including a parent cycle and a missing parent.
            ('cycle-a', None, 'cycle-b'),
            ('cycle-b', None, 'cycle-a'),
            ('orphan', None, 'gone'),
        ]
        rows = [{'id': sid, 'cwd': cwd, 'parent_session_id': parent} for sid, cwd, parent in rows]
        self.assertEqual(usage._hermes_in_vault(rows, self.vault, served),
                         {'served', 'child-in-vault', 'child-of-served', 'grandchild'})

    def test_hermes_session_outside_the_vault_adds_no_names_or_counts(self):
        other = self.root / 'Baska Kasa'
        other.mkdir()
        conn = self.database()
        self.session(conn, 'own', cwd=str(self.vault))
        alone = self.build(names=True)
        self.session(conn, 'foreign', cwd=str(other), context=related('DISARI_ONERI.md'))
        self.message(conn, 'foreign', 'assistant', calls=tool_calls(
            ('read_file', {'path': self.note('knowledge/concepts/DISARI_OKUMA.md')})))
        with_foreign = self.build(names=True)
        self.assertEqual(with_foreign['sessions_outside_vault'], 1)
        for scope in ('main', 'subagent'):
            self.assertEqual(with_foreign[scope], alone[scope])
        self.assertNotIn('DISARI_', json.dumps(with_foreign, ensure_ascii=False))


class UsagePanelStoreTest(VaultCase):
    """extras/kullanim-paneli/usage.py"""

    def test_the_store_keeps_the_version_that_3_38_reads(self):
        # An older panel drops the sessions, tools and hooks of a store with a newer version, also those whose
        # transcripts are gone. A change that needs a new version must be worth that.
        with contextlib.closing(panel.connect(self.root / 'state')) as con:
            self.assertEqual(con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0], '2')

    def test_a_summary_reads_the_slow_request_view_once(self):
        state, day = self.root / 'state', '2026-12-10'
        with contextlib.closing(panel.connect(state)) as con, con:
            con.execute('INSERT INTO sessions VALUES(?, ?, ?, ?)',
                        ('s1', 'proj', day + 'T10:00:00Z', day + 'T12:00:00Z'))
            con.executemany('INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', [
                ('/f/s1.jsonl', f'k{i}', f'{day}T10:{i:02d}:00Z', day, 's1', 'proj', 'm1', None, i // 10, i + 1,
                 100, 50, 0, 0, 1000) for i in range(60)])
        statements, connect = [], panel.connect

        def traced(state):
            con = connect(state)
            con.set_trace_callback(statements.append)
            return con

        with mock_patch.object(panel, 'connect', traced):
            found = panel.summary(state, days=30, now=1796900000)
        self.assertEqual(found['toplam']['istek'], 60)
        self.assertTrue(statements)
        self.assertLessEqual(len([sql for sql in statements if 'from ureq' in sql.lower()]), 1)


if __name__ == '__main__':
    unittest.main()
