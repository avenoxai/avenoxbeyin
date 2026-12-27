"""Cooperative note reads and edits: exact bytes, conflicts, rule hints, real processes and the CLI contract."""
import base64
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_notes as notes
import beyin_v3_sync as sync
from beyin_v3_companion import DEFAULT_DIRECTORY, ends, hook_limit_notice, save_limits
from beyin_v3_notes import (LOCAL_DIRECTORY, NoteConflict, Utf8InputError, _anchor_matches, _source_name, locked,
                            repeated_rules)
from beyin_v3_parallel import save_settings
from beyin_v3_preferences import save
from beyin_v3_recap import source_filter
from beyin_v3_sync import SyncEngine
from v3_in_process import as_text, run_here
from v3_package_helpers import ScratchDirectory, inherited_env, run_installer, run_python

SPEC = importlib.util.spec_from_file_location('note_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)

RULES = 'companion/Kurallar.md'


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = ScratchDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.temp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        # Never inherit the real agent's session into tests or child processes.
        self.environment = patch.dict(os.environ)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
        os.environ.pop('ANTIGRAVITY_CONVERSATION_ID', None)
        os.environ.pop('PI_SESSION_ID', None)
        os.environ.pop('BEYIN_V3_NO_RECEIPT_REMINDER', None)

    def write(self, source='Threads.md', raw=b'alpha\nbeta\n'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def request(self, old='alpha', new='ALPHA', source='Threads.md'):
        return {'source': source, 'expected_sha256': self.engine.note_read(source)['sha256'],
                'edits': [{'old': old, 'new': new}]}

    def edit(self, *edits, source='Threads.md', **options):
        """One request; each edit is an (old, new) pair."""
        return self.engine.note_edit({
            'source': source, 'expected_sha256': self.engine.note_read(source)['sha256'],
            'edits': [{'old': old, 'new': new} for old, new in edits], **options})

    def command(self, command, *args, state=None):
        return [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                '--state', str(state or self.state), command, *args]

    def run_cli(self, command, request=None, *args, cwd=ROOT, run=run_here):
        _, script, *options = self.command(command, *args)
        return as_text(run(script, options, cwd, os.environ.copy(), request))

    def invoke(self, *args, data=b''):
        """(result, exit code) of a command that finds these bytes on its stdin."""
        with patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(data), encoding='utf-8')):
            return cli.main(self.command(*args)[2:], return_result=True)

    def note_edit_cli(self, source, *edits):
        """The note-edit command; each edit is an (old, new) pair of one request."""
        request = {'source': source, 'expected_sha256': self.engine.note_read(source)['sha256'],
                   'edits': [{'old': old, 'new': new} for old, new in edits]}
        done = self.run_cli('note-edit', request, '--file', '-')
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        return json.loads(done.stdout)

    def assert_no_backup(self):
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())


class HygieneNoticeTest(Base):
    def test_note_edit_warns_when_written_threads_exceeds_limit(self):
        source = 'Çağrı Companion/Threads.md'
        path = self.write(source, b'seed\r\n')
        save_limits(self.state, {'Threads.md': 1000})
        visible = ('# Threads\r\n' + 'şğüöçıİ' * 140).ljust(998, 'ğ') + '\r\n'
        marker = '<!-- beyin-checkpoint-thread:' + 'a' * 64 + ' -->\r\n'
        at_limit = self.note_edit_cli(source, ('seed\r\n', visible + marker))
        self.assertNotIn('hygiene_notice', at_limit)

        longer = visible[:-2] + '🔮\r\n'
        result = self.note_edit_cli(source, (visible, longer))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(path.read_bytes(), (longer + marker).encode('utf-8'))
        event = {'hook_event_name': 'PostToolUse', 'cwd': str(self.vault)}
        edit = dict(event, tool_name='Edit', tool_input={'file_path': str(path)})
        bash = dict(event, tool_name='Bash', tool_input={'command': 'beyin.py note-edit --file req.json'})
        expected = hook_limit_notice(self.vault, self.state, edit, harness='claude')
        self.assertIn('Memory hygiene: Threads.md is 1001 chars (limit 1000).', expected)
        self.assertEqual(hook_limit_notice(self.vault, self.state, bash, harness='claude'), '')
        self.assertEqual(result.get('hygiene_notice'), expected.strip())

        unchanged = self.note_edit_cli(source, (longer, longer))
        self.assertEqual(unchanged['status'], 'unchanged')
        self.assertNotIn('hygiene_notice', unchanged)

    def test_note_edit_counts_threads_markers_after_bare_cr_like_hook(self):
        source = f'{DEFAULT_DIRECTORY}/Threads.md'
        path = self.write(source, b'seed')
        save_limits(self.state, {'Threads.md': 1000})
        marker = '<!-- beyin-checkpoint-thread:' + 'a' * 64 + ' -->\r\n'
        at_limit = 'ş' * 998 + '\r' + marker + '\n'
        event = {'hook_event_name': 'PostToolUse', 'cwd': str(self.vault),
                 'tool_name': 'Edit', 'tool_input': {'file_path': str(path)}}

        result = self.note_edit_cli(source, ('seed', at_limit))
        self.assertEqual(hook_limit_notice(self.vault, self.state, event, harness='claude'), '')
        self.assertNotIn('hygiene_notice', result)

        result = self.note_edit_cli(source, (at_limit, 'İ' + at_limit))
        expected = hook_limit_notice(self.vault, self.state, event, harness='claude')
        self.assertIn('Threads.md is 1001 chars (limit 1000).', expected)
        self.assertEqual(result.get('hygiene_notice'), expected.strip())

    def test_note_edit_uses_parallel_last_session_guidance_and_respects_disabled_limit(self):
        source = f'{DEFAULT_DIRECTORY}/Last-Session.md'
        self.write(source, b'seed')
        save_limits(self.state, {'Last-Session.md': 1200})
        save_settings(self.state, True)
        result = self.note_edit_cli(source, ('seed', 'ş' * 1243))
        notice = result.get('hygiene_notice', '')
        self.assertIn('Memory hygiene: Last-Session.md is 1243 chars (limit 1200).', notice)
        self.assertIn('Only edit your own card', notice)
        self.assertNotIn('companion-compact', notice)

        save_limits(self.state, {'Last-Session.md': 0})
        disabled = self.note_edit_cli(source, ('ş' * 1243, 'ğ' * 1244))
        self.assertNotIn('hygiene_notice', disabled)

    def test_note_edit_ignores_same_named_file_outside_main_companion(self):
        self.write(f'{DEFAULT_DIRECTORY}/Last-Session.md', b'seed')
        source = 'projects/örnek/Last-Session.md'
        self.write(source, b'seed')
        save_limits(self.state, {'Last-Session.md': 1200})
        result = self.note_edit_cli(source, ('seed', 'ş' * 1243))
        self.assertNotIn('hygiene_notice', result)


class RuleHintTest(Base):
    """A rule file: how often a rule was repeated, which rule an edit replaced, and which rule is similar."""
    ENCRYPT, ARCHIVE, BADGES = '- Encrypt payroll exports', '- Archive payroll exports', '- Verify staff badges'
    SHORT, LONG = '- Cevaplar en fazla üç satır olsun; uzun yazma.', '- Cevaplar en az on satır olsun; uzun yaz.'
    OLD, NEW = '- Şablon A kullan.', '- B biçimine geç.'

    def rules(self, *lines):
        return self.write(RULES, ('\n'.join(lines) + '\n').encode())

    def rule_counts(self):
        return {row['line']: row['count'] for row in repeated_rules(self.engine.store, self.vault, self.state)}

    def edit(self, *edits, source=RULES, **options):
        return super().edit(*edits, source=source, **options)

    def counted_once(self, line):
        """line repeated once (count 2), then the duplicate removed: one line in the file, count 2."""
        self.edit((line, line + '\n' + line))
        self.edit((line + '\n' + line, line))
        self.assertEqual(self.rule_counts().get(line), 2)

    def assert_similar(self, result, existing, count):
        self.assertEqual((result['similar_rule']['existing'], result['similar_rule']['count']), (existing, count))

    def test_similar_rules_count_only_in_the_same_scope(self):
        # Similarity is a hint only: a similar new line changes no count, also not the older line's.
        first, second = '- Dosya adlarını İngilizce yaz', '- Dosya isimleri İngilizce olsun'
        self.rules(first)
        self.assert_similar(self.edit((first, first + '\n' + second)), first, 1)
        self.assertEqual(self.rule_counts(), {})
        self.assertNotIn('similar_rule', self.edit((second, second + '\n- [scope: X] ' + second[2:])))

    def test_an_independent_similar_rule_added_through_note_edit_takes_no_priority(self):
        # Two rules that hold together share most words (similarity 0.5). Adding one changes no count.
        encrypt, twice = self.ENCRYPT, self.ENCRYPT + '\n' + self.ENCRYPT
        self.rules(encrypt)
        self.edit((encrypt, twice))
        observation, = repeated_rules(self.engine.store, self.vault, self.state, with_evidence=True)
        self.assertEqual((observation['line'], observation['count'], observation['source']), (encrypt, 2, RULES))
        self.assertGreater(observation['last_at'], 0)
        result = self.edit((twice, twice + '\n' + self.ARCHIVE))
        self.assert_similar(result, encrypt, 2)
        self.assertEqual(result['similar_rule']['similarity'], 0.5)
        self.assertEqual(self.rule_counts(), {encrypt: 2})

    def test_a_deletion_and_an_unrelated_append_in_one_request_move_no_count(self):
        self.rules(self.ENCRYPT, '', '## HR', self.BADGES)
        self.counted_once(self.ENCRYPT)
        self.edit((self.ENCRYPT + '\n', ''), (self.BADGES, self.BADGES + '\n' + self.ARCHIVE))
        self.assertNotIn(self.ARCHIVE, self.rule_counts())

    def test_a_rule_replaced_in_the_same_edit_hands_its_count_to_the_new_wording(self):
        old, new = self.SHORT, self.LONG
        self.rules(old)
        self.counted_once(old)
        # A rule appended beside the counted one takes nothing, and the hint says how to replace.
        appended = self.edit((old, old + '\n' + new))
        self.assert_similar(appended, old, 2)
        self.assertIn('değiştirin', appended['similar_rule']['suggestion'])
        self.assertEqual(self.rule_counts(), {old: 2})
        self.edit((old + '\n' + new, old))
        # The count moves with the replacement and does not grow, also when the old wording returns.
        self.assert_similar(self.edit((old, new)), old, 2)
        self.assertEqual(self.rule_counts(), {new: 2})
        filler = ''.join(f'- Background example {i} adds context.\n' for i in range(14))
        text = filler + new + '\n' + filler
        self.assertNotIn(new, ends(text, 240))
        self.assertIn(new, ends(text, 240, repeated={digest(new.encode()): 2}))
        self.assertEqual(self.edit((new, old))['similar_rule']['count'], 2)
        self.assertEqual(self.rule_counts(), {old: 2})

    def test_a_typo_fix_and_a_reversal_report_the_rule_change(self):
        # rule_change only informs. Word overlap cannot see a reversal, so its count does not move.
        for old, new, count in (('- Cevaplarda tablo kulanma.', '- Cevaplarda tablo kullanma.', 2),
                                ('- Cevaplar en fazla üç satır olsun.', '- Cevaplar ayrıntılı olsun.', None)):
            with self.subTest(new=new):
                path = self.rules(old)
                self.counted_once(old)
                result = self.note_edit_cli(RULES, (old, new))
                self.assertEqual((result['status'], result['rule_change']), ('written', [{'old': old, 'new': new}]))
                self.assertEqual(result.get('similar_rule', {}).get('count'), count)
                self.assertEqual(self.rule_counts(), {new: 2} if count else {})
                self.assertEqual(path.read_text(encoding='utf-8'), new + '\n')

    def test_a_rule_change_is_reported_only_for_a_rule_that_was_replaced(self):
        old, new, other, other_new = self.OLD, self.NEW, '- Dosyaları aç.', '- Arşive kaldır.'
        for name, text, edits, changes in (
                ('append', old, [(old, old + '\n' + new)], None),
                ('trailing space', old, [(old, old + '  ')], None),
                ('start of a BOM note', '\ufeff' + old + '\r', [(old, new)], [(old, new)]),
                ('order of the rules, not of a quote', f'Alıntı: {other}\n{old}\n{other}',
                 [('\n' + old, '\n' + new), ('\n' + other, '\n' + other_new)], [(old, new), (other, other_new)]),
                ('fenced example beside independent edits', f'\ufeff{old}\n```\n{old}\n```\nSon',
                 [(f'```\n{old}\n```', f'```\n{new}\n```'), (f'\ufeff{old}\n', '\ufeff'), ('Son', f'Son\n{new}')],
                 None),
                ('fence added by an earlier edit', f'Baş\r\n{old}\nSon',
                 [('Baş', 'Baş\n```'), (old, new), (f'{new}\nSon', f'{new}\n```\n{new}\nSon')], None),
                ('ambiguous block', f'{old}\n{other}', [(f'{old}\n{other}', f'{new}\n{other_new}')], None)):
            with self.subTest(name):
                path = self.rules(text)
                result = self.edit(*edits)
                self.assertEqual(result['status'], 'written')
                self.assertEqual(result.get('rule_change'),
                                 changes and [{'old': before, 'new': after} for before, after in changes])
                if name == 'start of a BOM note':
                    self.assertEqual(path.read_bytes(), ('\ufeff' + new + '\r\n').encode())

    def test_rule_change_context_budget_does_not_block_the_write(self):
        prefix = '```\nÖrnek\n```\n'
        path = self.rules(prefix + self.OLD)
        with patch.object(notes, '_RULE_CHANGE_CONTEXT_BUDGET', len(prefix)):
            result = self.edit((self.OLD, self.NEW))
        self.assertEqual(result['status'], 'written')
        self.assertNotIn('rule_change', result)
        self.assertEqual(path.read_bytes(), f'{prefix}{self.NEW}\n'.encode())

    def replayed(self, old, new, key):
        """The first answer of a keyed edit; its journal and its replay keep no rule text."""
        request = dict(self.request(old, new, RULES), idempotency_key=key)
        result = self.engine.note_edit(request)
        record = self.vault / LOCAL_DIRECTORY / 'idempotency' / (digest(key.encode()) + '.json')
        replay = self.engine.note_edit(request)
        self.assertTrue(replay['idempotent'])
        self.assertEqual(replay['sha256'], result['sha256'])
        for kept in (json.loads(record.read_text(encoding='utf-8')), replay):
            self.assertNotIn('rule_change', kept)
            self.assertNotIn('similar_rule', kept)
        return result

    def test_rule_text_is_not_kept_in_the_retry_journal(self):
        self.rules(self.OLD)
        self.assertEqual(self.replayed(self.OLD, self.NEW, 'keyed-rule-change')['rule_change'],
                         [{'old': self.OLD, 'new': self.NEW}])

    def test_a_removed_secret_is_not_echoed_by_a_hint(self):
        secret = ' sk-' + 'SyntheticOnly' * 3
        for old, new, count in (
                ('- Dosya şablonunu her zaman kullan' + secret, '- Dosya şablonunu her zaman kullan.', 2),
                ('- Kaldırılacak anahtar' + secret, '- Yalnız örnek değer kullan.', None)):
            with self.subTest(new=new):
                save(self.vault, {'secret_filter': False})
                path = self.rules(old)
                if count:
                    self.counted_once(old)
                save(self.vault, {'secret_filter': True})
                result = self.replayed(old, new, f'hint-{count}')
                self.assertEqual(result['status'], 'written')
                self.assertNotIn('rule_change', result)
                self.assertNotIn('similar_rule', result)
                self.assertEqual(self.rule_counts().get(new), count)
                self.assertEqual(path.read_bytes(), (new + '\n').encode())
        # The command, started outside the vault, gives no hint either.
        self.rules(old)
        result = self.note_edit_cli(RULES, (old, new))
        self.assertEqual(result['status'], 'written')
        self.assertNotIn('rule_change', result)

    def test_similar_rule_and_repeat_counts_work_at_the_start_of_a_bom_note(self):
        first, similar = '- Dosya adlarını İngilizce yaz', '- Dosya isimleri İngilizce olsun'
        path = self.write(RULES, ('\ufeff' + first + '\r\n').encode())
        self.assert_similar(self.edit((first, first + '\n' + similar)), first, 1)
        self.assertTrue(path.read_bytes().startswith(b'\xef\xbb\xbf'))
        self.assert_similar(self.edit((first + '\r\n' + similar, first + '\n' + first)), first, 2)
        self.assertEqual(self.rule_counts(), {first: 2})
        # Without its duplicate, the counted rule hands the count to a similar wording.
        self.edit((first + '\r\n' + first, first))
        self.assertEqual(self.rule_counts(), {first: 2})
        moved = self.edit((first, first + '.'))
        self.assert_similar(moved, first, 2)
        self.assertEqual(moved.get('rule_change'), [{'old': first, 'new': first + '.'}])
        self.assertEqual(self.rule_counts(), {first + '.': 2})
        self.assertEqual(path.read_bytes(), ('\ufeff' + first + '.\r\n').encode())
        # An anchor with the BOM passes the secret check of a command started outside the vault.
        self.note_edit_cli(RULES, ('\ufeff' + first + '.', '\ufeff' + similar))
        self.assertEqual(path.read_bytes(), ('\ufeff' + similar + '\r\n').encode())

    def test_each_exact_repeat_counts_and_keeps_the_count_of_a_similar_rule(self):
        stop = '- Stop'
        self.rules(self.ENCRYPT, self.ARCHIVE, '', '## HR', self.BADGES, '', '## Short', stop)
        self.edit((self.ARCHIVE, self.ARCHIVE + '\n' + self.ARCHIVE))
        self.edit(*[(line, line + '\n' + line) for line in (self.ENCRYPT, self.BADGES, stop)])
        self.assertEqual(self.rule_counts(), {self.ARCHIVE: 2, self.ENCRYPT: 2, self.BADGES: 2, stop: 2})


class SecretTest(Base):
    def test_an_agent_can_replace_a_yaml_value_with_the_filter_mask(self):
        source = 'notes/İş listesi.md'
        before = '---\r\nParola: yenilenecek.\r\n---\r\nBugün.\r\n'.encode()
        path = self.write(source, before)
        request = self.request('yenilenecek.', '[REDACTED]', source)
        result = self.run_cli('note-edit', request, cwd=self.temp.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_bytes(), before.replace(b'yenilenecek.', b'[REDACTED]'))

    def test_a_secret_only_the_header_fields_show_is_refused(self):
        save(self.vault, {'secret_filter': True})
        words = 'abandon ability able about above absent absorb abstract absurd abuse access accident'.split()
        phrase = 'facts:\n' + ''.join(f'  kelime{n}: {word}\n' for n, word in enumerate(words, 1))
        listed = 'parola:\n  - mavi-Kapi-4821\n  - yesil-Kapi-7733\n'
        for name, fields in (('phrase', phrase), ('list', listed)):
            with self.subTest(name), self.assertRaisesRegex(ValueError, 'secret_filter rejected'):
                self.engine.note_edit({'source': f'notes/{name}.md', 'expected_sha256': None,
                                       'content': '---\n' + fields + '---\nmetin\n'})
            self.assertFalse((self.vault / f'notes/{name}.md').exists())
        # Eleven words are no phrase; the twelfth completes one although the header held that word already.
        short = 'facts:\n' + ''.join(f'  kelime{n}: abandon\n' for n in range(1, 11)) + '  kelime12: about\n'
        self.write('notes/on-bir.md', ('---\n' + short + '---\nalpha\n').encode())
        with self.assertRaisesRegex(ValueError, 'secret_filter rejected'):
            self.engine.note_edit(self.request('  kelime12', '  kelime11: abandon\n  kelime12', 'notes/on-bir.md'))
        # Text that shares a line with an old word of the phrase can change.
        self.write('notes/yer.md', ('---\n' + phrase.replace('accident', 'accident - Istanbul') + '---\nalpha\n').encode())
        self.assertEqual(self.engine.note_edit(self.request('Istanbul', 'Ankara', 'notes/yer.md'))['status'], 'written')
        # The person wrote one by hand: the rest of that note stays editable, also from outside the
        # vault with the filter off, and one of two old secrets can go. A new one is still refused.
        path = self.write('notes/elle.md', ('---\ndurum: eski\n' + phrase + '  renk: mavi\n' + listed + '---\nalpha\n').encode())
        for policy, refusal in ((None, 'secret_filter rejected'), ('refuse', '')):
            save(self.vault, {'secret_filter': policy is None})
            self.engine.secret_policy = policy
            for old, new in (('alpha', 'beta'), ('eski', 'yeni'), ('mavi\n', 'yesil\n'), ('  - mavi-Kapi-4821\n', '')):
                with self.subTest(policy=policy, old=old):
                    kept = path.read_bytes()
                    self.assertEqual(self.engine.note_edit(self.request(old, new, 'notes/elle.md'))['status'], 'written')
                    path.write_bytes(kept)
            with self.assertRaisesRegex(ValueError, refusal):
                self.engine.note_edit(self.request('mavi-Kapi-4821', 'mor-Kapi-9950', 'notes/elle.md'))
            self.assertNotIn(b'9950', path.read_bytes())
            self.assertEqual(self.engine.secret_policy, policy)


class NoteEditTest(Base):
    def test_missing_read_and_create_do_not_overwrite(self):
        missing = {'source': 'project/Journal.md', 'exists': False, 'sha256': None, 'content': None}
        self.assertEqual(self.engine.note_read(missing['source']), missing)
        request = {'source': missing['source'], 'expected_sha256': None, 'content': '# Journal\r\n'}
        result = self.engine.note_edit(request)
        self.assertEqual(result['status'], 'written')
        self.assertIsNone(result['backup'])
        self.assertEqual((self.vault / missing['source']).read_bytes(), b'# Journal\r\n')
        with self.assertRaises(NoteConflict):
            self.engine.note_edit(request)
        self.assertFalse((self.state / 'receipt-reminders').exists())

    def test_a_new_note_may_not_take_a_record_id_in_use(self):
        # Two sources with one id are both quarantined: the write would take the old note, or an
        # overdue task, out of the index.
        self.engine.note_create('notes/old.md', 'Zirkon old note', {'id': 'karar-1'})
        self.engine.task_create('tasks/pay.md', 'Zirkon pay', {
            'id': 'is-1', 'owner': 'Reviewer', 'status': 'active', 'due_at': '2026-01-01'})
        before = {p.relative_to(self.vault).as_posix() for p in self.vault.rglob('*.md')}

        def create(ident, **key):
            return self.engine.note_create(f'notes/create-{ident}.md', 'Zirkon new', {'id': ident}, **key)

        def edit(ident, **key):
            return self.engine.note_edit(dict(key, source=f'notes/edit-{ident}.md', expected_sha256=None,
                                              content=f'---\nid: {ident}\n---\nZirkon new\n'))
        for write in (create, edit):
            for ident in ('karar-1', 'is-1'):
                with self.subTest(write=write.__name__, ident=ident):
                    with self.assertRaisesRegex(ValueError, 'record id already in use'):
                        write(ident, idempotency_key=f'{write.__name__}-{ident}')
                    self.assertEqual({p.relative_to(self.vault).as_posix() for p in self.vault.rglob('*.md')}, before)
                    self.assertEqual(self.engine.sync()['conflicts'], [])
                    self.assertEqual({r['source'] for r in self.engine.store.retrieve('zirkon')['records']},
                                     {'notes/old.md', 'tasks/pay.md'})
        self.assertEqual(self.engine.update_task('is-1', 1, {'status': 'done'})['status'], 'done')
        # The refused keys were not used up: the same request succeeds once the id is free.
        (self.vault / 'notes/old.md').unlink()
        self.assertEqual(create('karar-1', idempotency_key='create-karar-1')['status'], 'succeeded')

    def test_a_retried_create_and_an_id_whose_source_is_gone_still_succeed(self):
        def create(source, key):
            return self.engine.note_create(source, 'Zirkon note', {'id': 'karar-1'}, idempotency_key=key)

        def edit(source, key):
            return self.engine.note_edit({'source': source, 'expected_sha256': None, 'idempotency_key': key,
                                          'content': '---\nid: karar-1\n---\nZirkon note\n'})
        for write in (create, edit):
            with self.subTest(write=write.__name__):
                name = write.__name__
                write(f'notes/{name}.md', name + '-1')
                self.assertTrue(write(f'notes/{name}.md', name + '-1')['idempotent'])
                # Deleted outside, not synced yet: the index row alone does not hold the id.
                (self.vault / f'notes/{name}.md').unlink()
                write(f'notes/{name}-moved.md', name + '-2')
                self.assertEqual([r['source'] for r in self.engine.store.retrieve('zirkon')['records']],
                                 [f'notes/{name}-moved.md'])
                (self.vault / f'notes/{name}-moved.md').unlink()

    def test_a_body_edit_does_not_parse_the_old_note_twice(self):
        before = '---\ntitle: Yolculuk\n---\nİzmir gezisi.\n'
        path = self.write(raw=before.encode())
        request = self.request('İzmir', 'Aydın')
        with patch.object(sync, 'parse', wraps=sync.parse) as parse:
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), before.replace('İzmir', 'Aydın').encode())
        self.assertLessEqual(sum(call.args[0] == before for call in parse.call_args_list), 1)

    def test_bom_crlf_and_backup_are_exact_and_index_is_current(self):
        original = b'\xef\xbb\xbf# Journal\r\nalpha\r\nbeta\r\n'
        path = self.write(raw=original)
        snapshot = self.engine.note_read('Threads.md')
        self.assertEqual(snapshot['content'].encode('utf-8'), original)
        self.assertEqual(snapshot['sha256'], hashlib.sha256(original).hexdigest())
        result = self.engine.note_edit(self.request())
        self.assertEqual(result['status'], 'written')
        self.assertEqual(path.read_bytes(), original.replace(b'alpha', b'ALPHA'))
        backup = json.loads((self.vault / result['backup']).read_text(encoding='utf-8'))
        self.assertEqual(base64.b64decode(backup['bytes_base64']), original)
        self.assertEqual(backup['sha256'], snapshot['sha256'])
        self.assertEqual(backup['source'], 'Threads.md')
        with self.engine.store._connect() as db:
            record = json.loads(db.execute('SELECT payload FROM records').fetchone()[0])
        self.assertEqual(record['source_sha256'], result['sha256'])

    @unittest.skipUnless(os.name == 'posix', 'POSIX permissions')
    def test_private_backup_directory_with_an_interactive_umask(self):
        self.addCleanup(os.umask, os.umask(0o022))
        self.write(raw=b'---\nvisibility: private\n---\nalpha\n')
        result = self.engine.note_edit(self.request())
        backup = self.vault / result['backup']
        self.assertEqual(stat.S_IMODE(backup.parent.stat().st_mode) & 0o077, 0)

    def test_staged_note_and_backup_are_flushed_before_replacement(self):
        raw = 'ilk satır\r\n'.encode()
        path = self.write('notes/karar.md', raw)
        request = self.request('ilk', 'ikinci', 'notes/karar.md')
        backups = self.vault / LOCAL_DIRECTORY / 'backups'
        fsync, sizes = os.fsync, []

        def full_at_backup(fd):
            # A full disk can be reported only when the backup reaches the filesystem.
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode):
                for backup in backups.iterdir() if backups.is_dir() else ():
                    self.assertEqual(base64.b64decode(json.loads(backup.read_bytes())['bytes_base64']), raw)
                    raise OSError(errno.ENOSPC, 'backup full')
                sizes.append(info.st_size)
            return fsync(fd)

        with patch.object(os, 'fsync', side_effect=full_at_backup), self.assertRaises(OSError) as caught:
            self.engine.note_edit(request)
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertIn(len('ikinci satır\r\n'.encode()), sizes)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_external_write_before_and_after_replace_is_reported(self):
        path = self.write()
        request = self.request()
        original = tempfile.mkstemp
        def change_before(*args, **kwargs):
            result = original(*args, **kwargs)
            path.write_bytes(b'external before')
            return result
        with patch.object(tempfile, 'mkstemp', side_effect=change_before):
            with self.assertRaisesRegex(NoteConflict, 'before replace'):
                self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), b'external before')
        self.assertEqual(list(self.vault.glob('.beyin-note-*.tmp')), [])
        self.write()
        original_replace = os.replace
        def change_after(src, dst):
            original_replace(src, dst)
            if Path(dst).name == path.name:  # not the backup
                path.write_bytes(b'external after')
        with patch.object(os, 'replace', side_effect=change_after):
            with self.assertRaisesRegex(NoteConflict, 'after replace'):
                self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), b'external after')

    def test_stale_hash_and_missing_or_repeated_anchor_leave_bytes_untouched(self):
        self.write()
        stale = dict(self.request(), expected_sha256='0' * 64)
        with self.assertRaises(NoteConflict):
            self.engine.note_edit(stale)
        missing = r'edit anchor not found; must occur exactly once'
        # Overlapping matches and every line-ending spelling count. In a note with CRLF endings an LF
        # anchor means "these lines": a bare-LF copy and a CRLF copy are both occurrences (#951).
        for raw, old, message in (
                (b'alpha\nbeta\n', 'missing\nanchor', missing),
                (b'alpha\r\nbeta\r\n', 'alpha\ngamma', missing),
                (b'alpha alpha\nbeta\n', 'alpha', 'occurs 2 times; must occur exactly once'),
                (b'alpha\r\nbeta\r\nalpha\r\nbeta\r\n', 'alpha\nbeta', 'occurs 2 times'),
                (b'- item\n- item\n- item\n', '- item', 'occurs 3 times'),
                (b'aaa', 'aa', 'occurs 2 times'),
                (b'x\r\nx\r\nx\r\n', 'x\nx', 'occurs 2 times'),
                (b'# A\r\n- x\n- y\r\n# B\r\n- x\r\n- y\r\n', '- x\n- y', 'occurs 2 times'),
                (b'a\r\nb\nb\r\n', '\nb', 'occurs 2 times'),
                (b'p\r\nq\r\np\nq\n', 'p\r\nq', 'occurs 2 times')):
            with self.subTest(raw=raw, old=old):
                path = self.write(raw=raw)
                with self.assertRaisesRegex(NoteConflict, message):
                    self.edit((old, 'x'))
                self.assertEqual(path.read_bytes(), raw)
        self.assert_no_backup()

    def test_sequential_edits_and_unchanged_have_no_backup(self):
        path = self.write()
        self.assertEqual(self.edit(('alpha', 'alpha'))['status'], 'unchanged')
        self.assert_no_backup()
        self.assertEqual(self.edit(('alpha', 'gamma'), ('gamma', 'delta'))['status'], 'written')
        self.assertEqual(path.read_bytes(), b'delta\nbeta\n')

    def test_invalid_requests_are_errors_without_source_writes(self):
        path = self.write()
        good = self.request()
        bare = {'source': 'Threads.md', 'expected_sha256': good['expected_sha256']}
        new = {'source': 'new.md', 'expected_sha256': None}
        pairs = 'each edit requires nonempty old and string new'
        for request, message in (
                ([], ''), ({}, ''), ({'source': 'Threads.md'}, ''), (dict(good, expected_sha256=7), ''),
                (bare, 'nonempty targeted edits'), (dict(good, edits=[]), 'nonempty targeted edits'),
                *[(dict(good, edits=edits), 'edits must be a list')
                  for edits in ({'old': 'alpha', 'new': 'ALPHA'}, 'alpha->ALPHA', 123, None)],
                *[({**edits, field: 'replacement'}, 'existing source requires nonempty targeted edits, not ' + field)
                  for field in ('content', 'text') for edits in (bare, good)],
                (dict(good, edits=['bad']), 'each edit must be an object'), (dict(good, edits=[{}]), pairs),
                (dict(good, edits=[{'old': '', 'new': 'x'}]), pairs),
                (dict(good, edits=[{'old': 'alpha', 'new': 1}]), pairs),
                (dict(good, edits=[{'old_text': 'alpha', 'new_text': 'ALPHA'}]), pairs),
                *[({**new, **body}, r'new source requires content \(or text\)')
                  for body in ({}, {'edits': []}, {'text': None}, {'text': 123}, {'text': 'hi', 'edits': []})]):
            with self.subTest(request=request), self.assertRaisesRegex(ValueError, message) as caught:
                self.engine.note_edit(request)
            if 'content' not in message:  # the message must not claim a content field that was not sent
                self.assertNotIn('not content', str(caught.exception))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertFalse((self.vault / 'new.md').exists())
        self.assert_no_backup()

    def test_a_new_file_accepts_the_text_alias_with_the_same_retry_identity(self):
        def create(source='notes/yeni.md', key='edit-create-alias-1', **body):
            return self.engine.note_edit({'source': source, 'expected_sha256': None, 'idempotency_key': key, **body})
        # Conflicting values are refused before the lock: not even the lock folder appears.
        for content, text in (('a', 'b'), (None, 'b'), (1, True)):
            with self.subTest(content=content), self.assertRaisesRegex(ValueError, 'not both with different values'):
                create(content=content, text=text)
        self.assertEqual(list(self.vault.iterdir()), [])
        body = '# Created via text\r\n'
        first = create(text=body)
        self.assertEqual(first['status'], 'written')
        self.assertEqual((self.vault / 'notes/yeni.md').read_bytes(), body.encode())
        for same in ({'content': body}, {'content': body, 'text': body}):
            retry = create(**same)
            self.assertEqual((retry.get('idempotent'), retry['sha256']), (True, first['sha256']))
        with self.assertRaisesRegex(ValueError, 'different request'):
            create(text='# Modified\r\n')
        for name, fields, written in (('empty', {'text': ''}, b''), ('null', {'content': 'C\n', 'text': None}, b'C\n')):
            self.assertEqual(create(f'notes/{name}.md', name, **fields)['status'], 'written')
            self.assertEqual((self.vault / f'notes/{name}.md').read_bytes(), written)

        # On an existing note a null alias neither refuses targeted edits nor changes the retry identity.
        path = self.write()
        request = dict(self.request(), idempotency_key='null-alias-edit')
        self.assertEqual(self.engine.note_edit(dict(request, text=None))['status'], 'written')
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        self.assertTrue(self.engine.note_edit(request).get('idempotent'))


class SourcePathTest(Base):
    def test_evidence_filter_allows_root_alias_but_rejects_links_under_it(self):
        note = self.write('notes/visible.md')
        alias = self.vault.parent / 'vault-alias'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
            (self.vault / 'redirect').symlink_to(note.parent, target_is_directory=True)
            (self.vault / 'linked.md').symlink_to(note)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        allowed = source_filter(alias, self.state)
        self.assertTrue(allowed('notes/visible.md'))
        self.assertFalse(allowed('redirect/visible.md'))
        self.assertFalse(allowed('linked.md'))
        self.assertFalse(allowed('../vault/notes/visible.md'))

    def test_managed_configuration_hidden_outside_and_device_paths_rejected(self):
        cases = ['tasks/a.md', 'TASKS/a.md', 'receipts/a.md', 'daily/v3/a.md',
                 'knowledge/v3/outcomes.md', 'AGENTS.md', 'nested/CLAUDE.md', 'SKILL.md',
                 'config.md', 'GEMINI.md', 'setup-custom.md', '.hidden/a.md', 'notes/.a.md',
                 '../outside.md', '/outside.md', 'C:/outside.md', 'notes\\a.md',
                 'a.md:stream.md', 'notes//a.md', 'notes/../a.md', 'notes./a.md',
                 'notes /a.md', 'NUL.md', 'notes/COM1/a.md', 'notes/a.txt']
        for source in cases:
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    self.engine.note_read(source)
                with self.assertRaises(ValueError):
                    self.engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'x'})
        self.assertEqual(list(self.vault.iterdir()), [])

    @unittest.skipIf(os.name == 'nt', 'Windows drops a dot or space at the end of a name.')
    def test_existing_notes_in_a_folder_that_ends_with_a_dot_or_space_read_and_edit(self):
        # `Örnek A.Ş.` is an ordinary company folder on macOS and Linux, and sync indexes its notes.
        for folder in ('Projeler/Örnek A.Ş.', 'notes/Dr.', 'notes/Ek '):
            source = folder + '/plan.md'
            with self.subTest(source=source):
                path = self.write(source, 'Teslim salı günü.\n'.encode('utf-8'))
                self.assertEqual(self.engine.note_read(source)['source'], source)
                edited = self.engine.note_edit(self.request('salı', 'çarşamba', source))
                self.assertEqual((edited['status'], edited['source']), ('written', source))
                self.assertEqual(path.read_text(encoding='utf-8'), 'Teslim çarşamba günü.\n')
                # Only a note that is there: no new name beside it, and nothing on Windows.
                for missing in (folder + '/yeni.md', folder + './plan.md'):
                    with self.assertRaises(ValueError):
                        self.engine.note_edit({'source': missing, 'expected_sha256': None, 'content': 'x'})
                with patch.object(os, 'name', 'nt'), self.assertRaisesRegex(ValueError, 'only visible'):
                    _source_name(source, creating=False, root=self.vault)
                self.assertEqual([entry.name for entry in path.parent.iterdir()], ['plan.md'])

    def test_managed_frontmatter_rejected_even_with_bom_crlf_or_new_content(self):
        headers = ['kind: task', 'kind: receipt', 'kind: receipt-index', 'generated: true',
                   '{"kind":"task"}', '{"generated":true}']
        for header in headers:
            raw = ('\ufeff---\r\n' + header + '\r\n---\r\nalpha').encode('utf-8')
            path = self.write(raw=raw)
            with self.subTest(header=header):
                with self.assertRaises(ValueError):
                    self.engine.note_read('Threads.md')
                with self.assertRaises(ValueError):
                    self.engine.note_edit({'source': 'Threads.md',
                                          'expected_sha256': hashlib.sha256(raw).hexdigest(),
                                          'edits': [{'old': 'alpha', 'new': 'changed'}]})
                # Removing the marker in the edit must not turn a managed file into a human note.
                with self.assertRaises(ValueError):
                    self.engine.note_edit({'source': 'Threads.md', 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                                           'edits': [{'old': header, 'new': 'title: Günlük'}]})
                with self.assertRaises(ValueError):
                    self.engine.note_edit({'source': 'new.md', 'expected_sha256': None,
                                          'content': raw.decode('utf-8')})
            self.assertEqual(path.read_bytes(), raw)
        self.assertFalse((self.vault / 'new.md').exists())

    def test_symlink_and_linked_local_storage_rejected(self):
        target = Path(self.temp.name) / 'outside'
        target.mkdir()
        (target / 'note.md').write_bytes(b'alpha')
        try:
            (self.vault / 'link').symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest('symlink creation unavailable: ' + str(exc))
        for source in ('link/note.md', 'link/new.md'):
            with self.assertRaises(ValueError):
                self.engine.note_read(source)
            with self.assertRaises(ValueError):
                self.engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'x'})
        safe = self.write()
        (self.vault / 'alias.md').symlink_to(safe)
        with self.assertRaises(ValueError):
            self.engine.note_read('alias.md')
        (self.vault / LOCAL_DIRECTORY).symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.engine.note_read('new.md')
        self.assertEqual((target / 'note.md').read_bytes(), b'alpha')
        self.assertFalse((target / 'new.md').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows junction test')
    def test_windows_junction_rejected_on_python_311_too(self):
        # An inside-vault target still has to be rejected as a junction.
        target = self.vault / 'real'
        target.mkdir()
        junction = self.vault / 'junction'
        done = subprocess.run(['cmd', '/c', 'mklink', '/J', str(junction), str(target)],
                              capture_output=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.addCleanup(lambda: os.rmdir(junction))
        with self.assertRaises(ValueError):
            self.engine.note_read('junction/new.md')
        with self.assertRaises(ValueError):
            self.engine.note_edit({'source': 'junction/new.md', 'expected_sha256': None, 'content': 'x'})

    def test_linked_lock_or_backups_are_rejected(self):
        self.write()
        request = self.request()
        local = self.vault / LOCAL_DIRECTORY
        lock = local / 'writer.lock'
        lock.unlink()
        outside = Path(self.temp.name) / 'outside.lock'
        outside.write_bytes(b'\0')
        try:
            lock.symlink_to(outside)
        except OSError as exc:
            self.skipTest('symlink creation unavailable: ' + str(exc))
        with self.assertRaises(ValueError):
            self.engine.note_edit(request)
        lock.unlink()
        target = Path(self.temp.name) / 'outside-backups'
        target.mkdir()
        (local / 'backups').symlink_to(target, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.engine.note_edit(request)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual((self.vault / 'Threads.md').read_bytes(), b'alpha\nbeta\n')

    def test_revalidate_path_after_lock_wait(self):
        self.write()
        real = notes.source_path
        calls = []
        def validate(*args):
            calls.append(True)
            if len(calls) == 2:
                raise ValueError('path changed while waiting')
            return real(*args)
        with patch.object(notes, 'source_path', side_effect=validate):
            with self.assertRaisesRegex(ValueError, 'while waiting'):
                self.engine.note_read('Threads.md')

    def test_note_read_and_edit_under_index_excluded_directory(self):
        source, closed = '📦 900-Archive/Arşiv.md', '🔐 Kasa/Gizli.md'
        note = self.write(source, 'Eski proje durumu: aktif.\n'.encode())
        (self.state / 'index.json').write_text(
            json.dumps({'schema': 1, 'excluded_dirs': ['📦 900-Archive']}), encoding='utf-8')
        self.assertIn('durumu: aktif.', self.engine.note_read(source)['content'])
        self.assertEqual(self.edit(('aktif', 'bırakıldı'), source=source)['status'], 'written')
        self.assertIn('bırakıldı', note.read_text(encoding='utf-8'))
        # A sensitive directory stays closed.
        self.write(closed, b'# Gizli\n')
        with self.assertRaisesRegex(ValueError, 'sensitive directory'):
            self.engine.note_read(closed)
        with self.assertRaisesRegex(ValueError, 'sensitive directory'):
            self.engine.note_edit({'source': closed, 'expected_sha256': None, 'content': '# X'})

    def test_managed_source_refusal_says_what_to_run_for_each_kind(self):
        self.write('notes/a.md')
        self.write('notes/gorev.md', b'---\nkind: task\n---\nx\n')
        self.write('notes/makbuz.md', b'---\nkind: receipt\n---\nx\n')
        self.write('notes/gorunum.md', b'---\nkind: receipt-index\ngenerated: true\n---\nx\n')
        self.write('notes/uretilmis.md', b'---\ngenerated: true\n---\nx\n')
        cases = {'task-create or task-update': ('tasks/a.md', 'Tasks/a.md', 'notes/gorev.md'),
                 'receipt writes a new one': ('receipts/a.md', 'notes/makbuz.md'),
                 'sync writes this view': ('daily/v3/2026-12-23.md', 'knowledge/v3/outcomes.md', 'notes/gorunum.md'),
                 'the command that generated this file': ('notes/uretilmis.md',)}
        for step, sources in cases.items():
            for source in sources:
                with self.subTest(source):
                    result, code = self.invoke('note-read', source)
                    self.assertEqual(code, 1, result)
                    self.assertTrue(result['message'].startswith('managed source; use the dedicated V3 command: ' + step),
                                    result['message'])
                    self.assertIn('open the file itself', result['message'])

    def test_a_tracked_flat_daily_view_is_named_as_a_view(self):
        self.write('daily/2026-12-23.md', b'x\n')
        with self.engine.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_flat_views(path TEXT PRIMARY KEY, hash TEXT)')
            db.execute("INSERT INTO receipt_flat_views VALUES ('daily/2026-12-23.md', '')")
        result, code = self.invoke('note-read', 'daily/2026-12-23.md')
        self.assertEqual(code, 1, result)
        self.assertIn('sync writes this view', result['message'])


class LockTest(Base):
    def test_os_lock_timeout_is_a_conflict_and_process_death_releases_lock(self):
        code = '''import sys
from beyin_v3_sync import SyncEngine
from beyin_v3_notes import locked
engine = SyncEngine(sys.argv[1], sys.argv[2])
with locked(engine):
    print('locked', flush=True)
    sys.stdin.read()
'''
        env = dict(os.environ, PYTHONPATH=str(ROOT / 'template/.claude/scripts'))
        child = subprocess.Popen([sys.executable, '-c', code, str(self.vault), str(self.state)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env=env)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'locked')
            with self.assertRaisesRegex(NoteConflict, 'writer busy'):
                with locked(self.engine, timeout=0.1):
                    self.fail('OS lock was not held by the child')
        finally:
            child.kill()
            child.communicate(timeout=10)
        self.assertIsNone(self.engine.note_read('new.md')['sha256'])

    def test_two_real_processes_one_wins_other_conflicts_then_merges(self):
        self.write()
        requests = [self.request('alpha', 'ALPHA'), self.request('beta', 'BETA')]
        # Both children have the same snapshot and are started while the OS lock
        # is held. Different state roots must still share this vault's lock.
        with locked(self.engine):
            children = [subprocess.Popen(self.command('note-edit', '--file', '-',
                                                      state=Path(self.temp.name) / ('state-' + str(i))),
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, encoding='utf-8',
                                         env=os.environ.copy()) for i in range(2)]
            for child, request in zip(children, requests):
                child.stdin.write(json.dumps(request))
                child.stdin.close()
                child.stdin = None
        outputs = [child.communicate(timeout=30) for child in children]
        self.assertEqual(sorted(child.returncode for child in children), [0, 2], outputs)
        loser = next(i for i, child in enumerate(children) if child.returncode == 2)
        self.assertEqual(json.loads(outputs[loser][0])['status'], 'conflict')
        request = requests[loser]
        request['expected_sha256'] = self.engine.note_read('Threads.md')['sha256']
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        self.assertEqual((self.vault / 'Threads.md').read_bytes(), b'ALPHA\nBETA\n')
        self.assertEqual(len(list((self.vault / LOCAL_DIRECTORY / 'backups').glob('*.json'))), 2)

    @unittest.skipIf(os.name == 'nt', 'POSIX permits unlinking an open lock file')
    def test_replaced_lock_reopens_and_locks_current_inode(self):
        import fcntl
        lock = self.vault / LOCAL_DIRECTORY / 'writer.lock'
        original = os.fstat
        calls = []
        def replace_first(fd):
            info = original(fd)
            calls.append(info.st_ino)
            if len(calls) == 1:
                lock.unlink()
                lock.touch()
            return info
        with patch('os.fstat', side_effect=replace_first):
            with locked(self.engine):
                self.assertGreaterEqual(len(calls), 2)
                self.assertNotEqual(calls[0], calls[-1])
                with lock.open('a+b') as contender:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(contender.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_repeated_stale_inode_respects_deadline(self):
        original = os.fstat
        def stale(fd):
            info = original(fd)
            return SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino + 1)
        with patch('os.fstat', side_effect=stale):
            with self.assertRaises(NoteConflict):
                with locked(self.engine, timeout=0.01):
                    self.fail('stale lock must not enter critical section')

    @unittest.skipIf(os.name == 'nt', 'POSIX permits unlinking an open lock file')
    def test_lock_replaced_by_symlink_is_rejected_on_retry(self):
        lock = self.vault / LOCAL_DIRECTORY / 'writer.lock'
        outside = self.vault.parent / 'outside.lock'
        outside.write_bytes(b'preserve')
        original = os.fstat
        calls = []
        def replace_first(fd):
            info = original(fd)
            calls.append(info.st_ino)
            if len(calls) == 1:
                lock.unlink()
                lock.symlink_to(outside)
            return info
        with patch('os.fstat', side_effect=replace_first):
            with self.assertRaises(ValueError):
                with locked(self.engine):
                    self.fail('symlink lock must be rejected')
        self.assertEqual(outside.read_bytes(), b'preserve')

    def test_writer_lock_toctou_staleness_retries_on_inode_mismatch(self):
        orig_fstat = os.fstat
        calls = []

        def mock_fstat(fd):
            real_st = orig_fstat(fd)
            if not calls:
                calls.append(True)
                class MockStat:
                    st_dev = real_st.st_dev
                    st_ino = real_st.st_ino + 999999
                return MockStat()
            return real_st

        with patch('os.fstat', side_effect=mock_fstat):
            with locked(self.engine):
                self.assertTrue((self.vault / LOCAL_DIRECTORY / 'writer.lock').exists())
        self.assertEqual(len(calls), 1)

    def test_invalid_timeouts_are_rejected(self):
        cases = [float('nan'), float('inf'), float('-inf'), True, -1, -5.0, '15', None]
        for timeout in cases:
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    with locked(self.engine, timeout=timeout):
                        pass


class CliTest(Base):
    def test_sha_only_omits_content_and_keeps_validation(self):
        def read(source, *options, code=0):
            done = self.run_cli('note-read', None, source, *options)
            self.assertEqual(done.returncode, code, done.stderr)
            return json.loads(done.stdout)
        raw = 'alpha\r\nçığ\n'.encode()
        self.write(raw=raw)
        self.assertEqual(read('Threads.md', '--sha-only'),
                         {'source': 'Threads.md', 'exists': True, 'sha256': digest(raw)})
        self.assertEqual(read('Threads.md')['content'], raw.decode())
        self.assertEqual(read('missing.md', '--sha-only'), {'source': 'missing.md', 'exists': False, 'sha256': None})
        self.write('broken.md', b'\xff')
        for source, *options in (('missing.md', '--must-exist'), ('broken.md',), ('../outside.md',)):
            with self.subTest(source=source):
                self.assertEqual(read(source, '--sha-only', *options, code=1)['status'], 'error')

    def test_json_file_stdin_and_exit_codes(self):
        self.write()
        read = self.run_cli('note-read', None, 'Threads.md', run=run_python)
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(json.loads(read.stdout)['content'], 'alpha\nbeta\n')
        request = self.request()
        file = Path(self.temp.name) / 'request.json'
        file.write_text(json.dumps(request), encoding='utf-8-sig')
        listed = dict(request, edits={'old': 'alpha', 'new': 'ALPHA'})
        for given, args, run, code, status in (
                (listed, (), run_here, 1, 'error'),
                (None, ('--file', str(file)), run_here, 0, 'written'),
                (request, ('--file', '-'), run_python, 2, 'conflict'),
                ({'source': '../bad.md'}, (), run_here, 1, 'error'),
                ({'source': 'new.md', 'expected_sha256': None, 'text': 'Alias.\n'}, (), run_here, 0, 'written')):
            with self.subTest(args=args, status=status):
                done = self.run_cli('note-edit', given, *args, run=run)
                self.assertEqual(done.returncode, code, done.stderr + done.stdout)
                self.assertEqual(json.loads(done.stdout)['status'], status)

    def test_installed_entry_ships_helper_and_keeps_json_in_human_mode(self):
        installed = run_installer(self.vault, self.state, dict(os.environ, BEYIN_V3_NO_SPAWN='1'),
                                  timeout=40, text=True)
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        self.assertTrue((self.vault / '.claude/scripts/beyin_v3_notes.py').is_file())
        source = 'proje/Journal.md'
        request = {'source': source, 'expected_sha256': None, 'content': 'new journal\r\n'}

        def beyin(*args, payload=None, run=run_python, code=0):
            done = as_text(run(self.vault / 'beyin.py', args, ROOT, os.environ.copy(), payload))
            self.assertEqual(done.returncode, code, done.stdout + done.stderr)
            return json.loads(done.stdout)
        self.assertEqual(beyin('note-edit', '--human', '--file', '-', payload=request)['status'], 'written')
        read = beyin('note-read', source, '--human')
        self.assertEqual(read.pop('content'), request['content'])
        self.assertEqual(beyin('note-read', source, '--sha-only', '--human', run=run_here), read)
        stale = beyin('note-edit', '--file', '-', payload=request, run=run_here, code=2)
        self.assertEqual(stale['status'], 'conflict')

    def test_local_backup_and_lock_are_git_ignored_in_existing_vault(self):
        done = subprocess.run(['git', 'init', str(self.vault)], capture_output=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.write()
        result = self.engine.note_edit(self.request())
        for source in (LOCAL_DIRECTORY + '/writer.lock', result['backup'],
                       LOCAL_DIRECTORY + '/request.json'):
            ignored = subprocess.run(['git', '-C', str(self.vault), 'check-ignore', source],
                                     capture_output=True, timeout=10)
            self.assertEqual(ignored.returncode, 0, ignored.stderr)

    def test_only_successful_write_with_session_calls_marker(self):
        self.write()

        def invoke(request):
            return self.invoke('note-edit', data=json.dumps(request).encode())
        with patch.object(cli, 'mark_session_edit') as mark:
            self.assertEqual(invoke(self.request())[1], 0)
            mark.assert_not_called()
            os.environ['CLAUDE_CODE_SESSION_ID'] = 'synthetic-note-session'
            self.assertEqual(invoke(self.request('ALPHA', 'ALPHA'))[0]['status'], 'unchanged')
            mark.assert_not_called()
            self.assertEqual(invoke(self.request('missing', 'x'))[1], 2)
            self.assertEqual(invoke({'source': '../bad.md'})[1], 1)
            mark.assert_not_called()
            with patch.object(SyncEngine, 'sync', return_value={'status': 'succeeded'}):
                # No matching index row: the source was written but readback failed.
                self.assertEqual(invoke(self.request('ALPHA', 'unindexed'))[1], 2)
            mark.assert_not_called()
            self.engine.sync()
            self.assertEqual(invoke(self.request('unindexed', 'merged'))[0]['status'], 'written')
            mark.assert_called_once()
            # The CLI resolves the state root; macOS /var and Windows 8.3 temp names differ.
            self.assertEqual(Path(mark.call_args.args[0]).resolve(), self.state.resolve())

    def test_a_written_edit_marks_the_session_of_the_client(self):
        """In the vault the raw session id; from another project the bridge namespace [cwd, id]."""
        reminders = self.state / 'receipt-reminders'
        concept = 'knowledge/concepts/ag-note.md'

        def run(old, new, cwd, status='written', source='Threads.md', process=run_here):
            done = self.run_cli('note-edit', self.request(old, new, source), cwd=cwd, run=process)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(json.loads(done.stdout)['status'], status)
        for variable, process in (('CLAUDE_CODE_SESSION_ID', run_python), ('ANTIGRAVITY_CONVERSATION_ID', run_here)):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: 'synthetic-' + variable}):
                self.write()
                self.write(concept, b'# Concept\nold body\n')
                own = digest(b'synthetic-' + variable.encode())
                bridge = digest(json.dumps([str(ROOT.resolve()), 'synthetic-' + variable]).encode())
                run('alpha', 'alpha', self.vault, status='unchanged')
                for suffix in ('.edited', '.cli'):
                    self.assertFalse((reminders / (own + suffix)).exists())
                run('alpha', 'ALPHA', self.vault, process=process)
                self.assertTrue((reminders / (own + '.cli')).is_file())
                edited = json.loads((reminders / (own + '.edited')).read_text(encoding='utf-8'))
                self.assertIn('at', edited)
                self.assertNotIn('knowledge', edited)
                # Editing a distilled concept note adds knowledge=True to the same marker.
                run('old body', 'new body', self.vault, source=concept)
                edited = json.loads((reminders / (own + '.edited')).read_text(encoding='utf-8'))
                self.assertIs(edited.get('knowledge'), True)
                run('ALPHA', 'EXTERNAL', ROOT)
                for suffix in ('.edited', '.cli'):
                    self.assertTrue((reminders / (bridge + suffix)).is_file())


class Utf8Test(Base):
    def run_raw(self, *args, data=None):
        return subprocess.run(self.command(*args), input=data, capture_output=True,
                              timeout=30, env=inherited_env())

    def test_invalid_utf8_is_rejected_without_changing_source(self):
        cases = ((b'\xed\xa0\xbd\xed\xb8\x8a\n',
                  r'CESU-8 encoded U\+1F60A \(surrogate pair U\+D83D U\+DE0A\) at byte 0'),
                 (b'ok \xed\xa0\x80\n', r'encoded lone surrogate U\+D800 at byte 3'),
                 (b'\xff\n', r'invalid UTF-8 sequence starting with byte 0xFF at byte 0'))
        for raw, message in cases:
            with self.subTest(raw=raw):
                path = self.vault / 'surrogate.md'
                path.write_bytes(raw)
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_read('surrogate.md')
                request = {'source': 'surrogate.md', 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                           'edits': [{'old': '\n', 'new': ' appended\n'}]}
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_edit(request)
                self.assertEqual(path.read_bytes(), raw)
                result = self.run_cli('note-read', None, 'surrogate.md')
                self.assertEqual(result.returncode, 1, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual((output['status'], output['error']), ('error', 'Utf8InputError'))
                self.assertRegex(output['message'], message)
                self.assertNotIn('Traceback', result.stderr)
                # Sync skips the source with the same named reason and never rewrites it.
                warnings = self.engine.sync()['warnings']
                self.assertTrue(any(warning.get('source') == 'surrogate.md' and
                                    re.search(message, warning['reason']) for warning in warnings), warnings)
                self.assertEqual(path.read_bytes(), raw)
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())

    def test_unpaired_surrogate_cannot_create_a_partial_note(self):
        # Two separate code points, as surrogatepass decodes CESU-8; JSON would join them.
        split = b'\xed\xa0\xbd\xed\xb8\x80'.decode('utf-8', 'surrogatepass')
        for field, content, message in (
                ('content', 'new lone surrogate \ud800',
                 r'content is not valid UTF-8: unpaired surrogate U\+D800 at character 19'),
                ('content', 'x ' + split, r'surrogate pair U\+D83D U\+DE00 instead of U\+1F600 at character 2'),
                ('content', '\ude00\ud83d', r'unpaired surrogate U\+DE00 at character 0'),
                ('text', 'lone \ud800 surrogate', r'text is not valid UTF-8: unpaired surrogate U\+D800')):
            with self.subTest(content=ascii(content)), self.assertRaisesRegex(Utf8InputError, message):
                self.engine.note_edit({'source': 'broken.md', 'expected_sha256': None, field: content})
        # Rejected before the note lock: not even the local lock folder is created.
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_surrogate_edits_leave_source_and_backups_untouched(self):
        path = self.write()
        request = self.request()
        cases = (({'old': 'alpha', 'new': 'x\ud800'}, r'edits\[1\]\.new is not valid UTF-8: unpaired surrogate U\+D800'),
                 ({'old': 'alpha\udcff', 'new': 'x'}, r'edits\[1\]\.old .* \(undecodable input byte 0xFF\)'),
                 ({'old': 'alpha', 'new': '\udced\udca0\udcbd\udced\udcb8\udc80'},
                  r'CESU-8 encoded U\+1F600 .* at character 0 \(undecodable input bytes\)'))
        for edit, message in cases:
            with self.subTest(edit=ascii(edit)):
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_edit(dict(request, edits=[{'old': 'beta', 'new': 'BETA'}, edit]))
                self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())
        # A JSON escape pair is one valid character and is written as standard UTF-8.
        emoji = json.loads('"\\ud83d\\ude00 Şifre"')
        result = self.engine.note_edit(dict(request, edits=[{'old': 'alpha', 'new': emoji}]))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(path.read_bytes(), '\U0001F600 Şifre\nbeta\n'.encode('utf-8'))

    def test_surrogate_sources_are_rejected_before_any_filesystem_access(self):
        # A surrogate source would reach the filesystem as a raw CESU-8 byte name on
        # POSIX or an unpaired UTF-16 name on Windows.
        sources = ('\ud800.md', 'notes/\udced\udca0\udcbd\udced\udcb8\udc80.md', 'a\udcff.md',
                   b'notes/\xed\xa0\xbd\xed\xb8\x80.md'.decode('utf-8', 'surrogatepass'))
        for source in sources:
            with self.subTest(source=ascii(source)):
                with self.assertRaisesRegex(Utf8InputError, 'source is not valid UTF-8'):
                    self.engine.note_read(source)
                with self.assertRaisesRegex(Utf8InputError, 'source is not valid UTF-8'):
                    self.engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'x'})
                with self.assertRaisesRegex(Utf8InputError, 'source is not valid UTF-8'):
                    self.engine.note_create('notes/' + source.rsplit('/', 1)[-1], 'x')
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(list(self.state.glob('markdown-journal/*')), [])

    def test_note_create_rejects_surrogate_text_and_metadata_before_journal(self):
        cases = ((('notes/a.md', 'body \ud800'), r'text is not valid UTF-8: unpaired surrogate U\+D800'),
                 (('notes/a.md', 'body', {'title': 'T\udced\udca0\udc80'}),
                  r'metadata\.title .* encoded lone surrogate U\+D800'),
                 (('notes/a.md', 'body', {'facts': {'k\ud800': 'v'}}), r'metadata\.facts key'),
                 (('notes/a.md', 'body', {'facts': {'k': ['ok', '\ude00']}}), r'metadata\.facts\.k\[1\]'))
        for args, message in cases:
            with self.subTest(args=ascii(args)):
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_create(*args)
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(list(self.state.glob('markdown-journal/*')), [])
        self.assertEqual(self.engine.note_create('notes/a.md', 'Müşteri \U0001F600')['status'], 'succeeded')

    def test_surrogate_evidence_refs_are_rejected_before_the_lock(self):
        # Integration of #543 with the note evidence contract (#443): refs are paths hashed
        # into the retry identity, so they get the same named, write-nothing rejection.
        path = self.write()
        request = self.request()
        before = sorted(item.relative_to(self.vault) for item in self.vault.rglob('*'))
        for refs, message in ((['notes/\udcff.md'], r'evidence_refs\[0\] .* \(undecodable input byte 0xFF\)'),
                              (['Threads.md', 'n/\ud800.md'], r'evidence_refs\[1\] is not valid UTF-8: unpaired surrogate U\+D800')):
            with self.subTest(refs=ascii(refs)):
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_edit(dict(request, evidence_refs=refs))
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_create('notes/new.md', 'body', evidence_refs=refs)
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_create('notes/new.md', 'body', {'evidence_refs': refs})
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        # Nothing new in the vault: no lock folder, backup, idempotency record or note.
        self.assertEqual(sorted(item.relative_to(self.vault) for item in self.vault.rglob('*')), before)
        self.assertEqual(list(self.state.glob('markdown-journal/*')), [])

    def test_cli_rejects_cesu8_and_surrogates_from_args_stdin_and_files(self):
        cesu = b'\xed\xa0\xbd\xed\xb8\x80'
        raw_json = b'{"source": "new.md", "expected_sha256": null, "content": "x ' + cesu + b'"}'
        request_file = Path(self.temp.name) / 'request.json'
        request_file.write_bytes(b'\xef\xbb\xbf' + raw_json)
        lone = json.dumps({'source': 'new.md', 'expected_sha256': None, 'content': 'x \ud800'})
        escaped_source = json.dumps({'source': '\udced\udca0\udcbd\udced\udcb8\udc80.md',
                                     'expected_sha256': None, 'content': 'x'})
        created = json.dumps({'source': 'notes/a.md', 'text': 'body', 'metadata': {'facts': {'k': '\udfff'}}})
        cesu_message = r'JSON input is not valid UTF-8: CESU-8 encoded U\+1F600 \(surrogate pair U\+D83D U\+DE00\)'
        create_raw = b'{"source": "notes/a.md", "text": "x \xed\xb0\x80"}'
        create_message = r'JSON input is not valid UTF-8: encoded lone surrogate U\+DC00'
        # A source argument: Windows passes UTF-16 with unpaired surrogates as they are,
        # POSIX passes undecodable bytes as U+DC80..U+DCFF.
        for args, data, message in (
                (('note-edit',), raw_json, cesu_message),
                (('note-edit', '--file', str(request_file)), b'', cesu_message),
                (('note-edit',), lone.encode('ascii'), r'content is not valid UTF-8: unpaired surrogate U\+D800'),
                (('note-edit',), escaped_source.encode('ascii'),
                 r'source is not valid UTF-8: CESU-8 encoded U\+1F600 .*\(undecodable input bytes\)'),
                (('note-create',), created.encode('ascii'), r'metadata\.facts\.k is not valid UTF-8'),
                (('note-create',), create_raw, create_message),
                (('note-read', '\ud800.md'), b'', 'source is not valid UTF-8'),
                (('note-read', '\udced\udca0\udcbd\udced\udcb8\udc80.md'), b'', 'source is not valid UTF-8')):
            with self.subTest(args=ascii(args), data=data):
                result, code = self.invoke(*args, data=data)
                self.assertEqual((code, result['error']), (1, 'Utf8InputError'))
                self.assertRegex(result['message'], message)
        # Real processes: note JSON commands answer on stdout, note-create reports errors on stderr.
        real = [(('note-edit',), raw_json, 'stdout', cesu_message),
                (('note-create',), create_raw, 'stderr', create_message)]
        if os.name != 'nt':
            real.append((('note-read', cesu + b'.md'), None, 'stdout',
                         r'source is not valid UTF-8: CESU-8 encoded U\+1F600'))
        for args, data, stream, message in real:
            with self.subTest(process=args):
                done = self.run_raw(*args, data=data)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                output = json.loads(getattr(done, stream))
                self.assertEqual(output['error'], 'Utf8InputError')
                self.assertRegex(output['message'], message)
                self.assertNotIn(b'Traceback', done.stderr)
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(list(self.state.glob('markdown-journal/*')), [])

    def test_nul_bytes_are_rejected_on_write_but_existing_corrupt_notes_can_be_repaired(self):
        for field in ('content', 'text'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field + ' .*NUL'):
                self.engine.note_edit({'source': 'new.md', 'expected_sha256': None, field: 'ok \x003_file.json\n'})
        with self.assertRaisesRegex(ValueError, r'text .*NUL'):
            self.engine.note_create('notes/bad-nul.md', 'body \x00 end')
        with self.assertRaisesRegex(ValueError, r'metadata\.title .*NUL'):
            self.engine.note_create('notes/bad-nul.md', 'body', {'title': 'bad\x00title'})
        for command, payload in (('note-edit', {'source': 'new.md', 'expected_sha256': None, 'content': 'a\x00b'}),
                                 ('note-create', {'source': 'notes/bad-nul.md', 'text': 'a\x00b'})):
            with self.subTest(command=command):
                result, code = self.invoke(command, data=json.dumps(payload).encode())
                self.assertEqual((code, result['error']), (1, 'ValueError'))
                self.assertIn('NUL', result['message'])
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(list(self.state.glob('markdown-journal/*')), [])

        path = self.write()
        with self.assertRaisesRegex(ValueError, r'edits\[0\]\.new .*NUL'):
            self.edit(('alpha', 'alpha\x00'))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        # Repairing a corrupted note: NUL is allowed in edits[].old when new is clean.
        corrupt = self.write('corrupt.md', b'before \x003_file.json\nafter\n')
        self.assertIn('\x00', self.engine.note_read('corrupt.md')['content'])
        self.edit(('before \x003_file.json', 'before 03_file.json'), source='corrupt.md')
        self.assertEqual(corrupt.read_bytes(), b'before 03_file.json\nafter\n')


class LineEndingTest(Base):
    def test_an_edit_adapts_to_the_line_endings_of_the_note(self):
        """LF anchors match CRLF lines and new text takes CRLF; an LF note stays LF; the BOM stays (#951)."""
        crlf, bom = b'# List\r\n- bread\r\n', b'\xef\xbb\xbf'
        mixed = b'# Header\r\n- bread\n- butter\r\n- keep\n'
        for raw, edits, after in (
                (bom + crlf, [('- bread', '- bread\n- butter\n- milk')], bom + crlf + b'- butter\r\n- milk\r\n'),
                (bom + crlf + b'- milk\r\n', [('- bread\n- milk', '- rye\n- salt')],
                 bom + b'# List\r\n- rye\r\n- salt\r\n'),
                # A leading-LF anchor must not split CRLF into CR+CRLF.
                (bom + crlf + b'- milk\r\n', [('\n- milk', '\n- oat milk')], bom + crlf + b'- oat milk\r\n'),
                # The second edit matches the lines the first one added.
                (crlf, [('- bread', '- bread\n- butter'), ('- bread\n- butter', '- bread\n- butter\n- milk')],
                 crlf + b'- butter\r\n- milk\r\n'),
                (b'# List\n- bread\n- butter\n', [('- bread', '- bread\n- milk')],
                 b'# List\n- bread\n- milk\n- butter\n'),
                (b'# List\n- bread\n- milk\n', [('- bread\n- milk', '- rye\n- oat')], b'# List\n- rye\n- oat\n'),
                # A mixed note: the edited span is healed to CRLF, also when the anchor crosses both endings.
                (mixed, [('- bread\n- butter', '- bread\n- jam')], b'# Header\r\n- bread\r\n- jam\r\n- keep\n'),
                (b'- apples\r\n- bread\n- butter\r\n- tea\r\n', [('- apples\n- bread\n- butter', '- fruit\n- dairy')],
                 b'- fruit\r\n- dairy\r\n- tea\r\n'),
                # Internal writers replace the whole note and later verify exactly these bytes.
                (b'# Title\r\n\r\nbefore\r\n', [('# Title\r\n\r\nbefore\r\n', '---\n{}\n---\nafter\nsecond\n')],
                 b'---\n{}\n---\nafter\nsecond\n')):
            with self.subTest(raw=raw, edits=edits):
                path = self.write(raw=raw)
                self.assertEqual(self.edit(*edits)['status'], 'written')
                self.assertEqual(path.read_bytes(), after)
        backups = self.vault / LOCAL_DIRECTORY / 'backups'
        before = sorted(backups.glob('*.json'))
        for raw, same in ((bom + crlf, '# List\n- bread'), (mixed, '- bread\n- butter')):
            with self.subTest(unchanged=raw):
                path = self.write(raw=raw)
                self.assertEqual(self.edit((same, same))['status'], 'unchanged')
                self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(sorted(backups.glob('*.json')), before)

    def test_whole_note_anchor_in_long_crlf_note_skips_the_line_ending_scan(self):
        # The lookahead scan took seconds on a long repetitive CRLF note (20k equal lines); the
        # whole-note anchor of the internal writers is found directly, with the same result.
        for text in ('same line\r\n' * 20000, '\r\n' * 20000, 'a\r\nb\nc\r', '\r\n'):
            with self.subTest(size=len(text)):
                with patch.object(notes.re, 'finditer', side_effect=AssertionError('scanned')):
                    self.assertEqual(_anchor_matches(text, text, True), [(0, len(text))])
                    self.assertEqual(_anchor_matches(text, text, False), [(0, len(text))])
        raw = ('- item\r\n' * 20000).encode('utf-8')
        path = self.write(source='Long.md', raw=raw)
        result = self.engine.note_edit(self.request(raw.decode('utf-8'), '# Done\n', source='Long.md'))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(path.read_bytes(), b'# Done\n')

    def test_line_ending_grid_matches_lf_semantics(self):
        # Invariants over a fixed grid, checked in-process on the matcher and end to end:
        # 1. a note without CRLF is searched exactly as before (literal, overlapping, byte for byte);
        # 2. a pure CRLF note behaves as its LF form edited with LF old/new, then written as CRLF.

        def literal(text, old):
            found, start = [], text.find(old)
            while start >= 0:
                found.append(start)
                start = text.find(old, start + 1)
            return found

        lines = ('a', 'b', 'a b', '')
        texts = set()
        for first in lines:
            for second in lines:
                for third in lines:
                    texts.add('\n'.join((first, second, third)) + '\n')
                    texts.add('\n'.join((first, second, third)))
        olds = ('a', 'b', '\n', 'a\n', '\na', 'a\nb', 'b\na', '\n\n', 'a\n\n', 'a b\na', 'b\n', ' b\n')
        checked = 0
        for lf_text in sorted(texts):
            crlf_text = lf_text.replace('\n', '\r\n')
            for old in olds:
                self.assertEqual([start for start, _ in _anchor_matches(lf_text, old, False)],
                                 literal(lf_text, old))
                self.assertEqual(_anchor_matches(lf_text, old.replace('\n', '\r\n'), False),
                                 [(start, start + len(old) + old.count('\n'))
                                  for start in literal(lf_text, old.replace('\n', '\r\n'))])
                self.assertEqual(len(_anchor_matches(crlf_text, old, '\r\n' in crlf_text)),
                                 len(literal(lf_text, old)))
                checked += 1
        self.assertGreater(checked, 500)

        # End to end on a sample: identical bytes to the LF semantics, LF notes untouched otherwise.
        samples = [('a\nb\na b\n', 'a\nb', 'x\ny'), ('a\nb\na b\n', 'b', 'b\nc'), ('a\na\n', 'a\n', 'z'),
                   ('a b\n\nb\n', '\nb', '\nc'), ('a\n\nb', '\n\n', '\n'), ('a\nb\n', 'a\nb', 'a\nb')]
        for index, (lf_text, old, new) in enumerate(samples):
            occurrences = len(literal(lf_text, old))
            expected = lf_text.replace(old, new, 1) if occurrences == 1 else None
            for crlf in (False, True):
                with self.subTest(text=lf_text, old=old, crlf=crlf):
                    source = 'Grid%d%s.md' % (index, 'C' if crlf else 'L')
                    raw = (lf_text.replace('\n', '\r\n') if crlf else lf_text).encode('utf-8')
                    path = self.write(source=source, raw=raw)
                    if expected is None:
                        with self.assertRaisesRegex(NoteConflict, 'occurs %d times' % occurrences):
                            self.engine.note_edit(self.request(old, new, source=source))
                        self.assertEqual(path.read_bytes(), raw)
                        continue
                    self.engine.note_edit(self.request(old, new, source=source))
                    written = expected.replace('\n', '\r\n') if crlf else expected
                    self.assertEqual(path.read_bytes(), written.encode('utf-8'))

    def test_multi_edit_grid_reads_line_endings_once_per_request(self):
        # The note's line endings are read once, before the request. An earlier edit that puts a
        # CRLF pair into an LF note (CRLF in new, or a lone CR joined to an LF) must not switch
        # later edits to line-ending-insensitive matching. Invariants over a fixed grid:
        # 1. a note without CRLF gives the exact bytes or conflict of 3.18.0, edit after edit;
        # 2. a pure CRLF note edited with LF old/new behaves as its LF form, written as CRLF.
        def as_3_18(text, edits):
            # The 3.18.0 edit loop: literal search, overlapping occurrences, first one replaced.
            for old, new in edits:
                position = text.find(old)
                if position < 0 or text.find(old, position + 1) >= 0:
                    return None
                text = text.replace(old, new, 1)
            return text

        backups = self.vault / LOCAL_DIRECTORY / 'backups'

        def check(raw_text, edits, expected):
            source = 'Batch.md'  # One note rewritten per case: each write rescans the whole vault.
            raw = raw_text.encode('utf-8')
            path = self.write(source=source, raw=raw)
            request = {'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                       'edits': [{'old': old, 'new': new} for old, new in edits]}
            with self.subTest(text=raw_text, edits=edits):
                if expected is None:
                    before = sorted(backups.glob('*.json')) if backups.exists() else []
                    with self.assertRaises(NoteConflict):
                        self.engine.note_edit(request)
                    self.assertEqual(path.read_bytes(), raw)
                    self.assertEqual(sorted(backups.glob('*.json')) if backups.exists() else [], before)
                    return
                result = self.engine.note_edit(request)
                self.assertEqual(result['status'], 'unchanged' if expected == raw_text else 'written')
                self.assertEqual(path.read_bytes(), expected.encode('utf-8'))

        def anchors(text):
            # Every 1-3 character piece holding a line break or a CR: unique and repeated ones.
            return sorted({text[i:i + size] for size in (1, 2, 3) for i in range(len(text) - size + 1)
                           if '\n' in text[i:i + size] or '\r' in text[i:i + size]})

        # Invariant 1. Second anchors come from the text as edit 1 left it, so most apply.
        lf_notes = ('a\nb\nc\n', 'x\ry\nz\n', 'a\rb\nc', 'p\nq\r', 'a b\nc\n\nd', 'm\n\rn\no\n', 'k\nk\rk\n')
        firsts = (('c', 'a\r\nb'), ('y', ''), ('b\n', 'b\r\n'), ('q', 'q\r\nr'), ('a', 'A'),
                  ('\r', '\r\n'), ('c', 'c\r\nd'), ('\nz', '\r\nb\nz'))
        cases = writes = conflicts = triggered = 0
        for text in lf_notes:
            self.assertNotIn('\r\n', text)
            for first in firsts:
                after = as_3_18(text, (first,))
                if after is None:
                    continue
                for old in anchors(after):
                    edits = (first, (old, ('Q', 'R\r\nS')[cases % 2]))
                    expected = as_3_18(text, edits)
                    cases += 1
                    if expected is not None and cases % 3:  # a write is slow: every third one is enough
                        continue
                    writes += expected not in (None, text)
                    conflicts += expected is None
                    triggered += '\r\n' in after and '\n' in old
                    check(text, edits, expected)
        # Not vacuous: both outcomes, and many second edits run after a CRLF entered the text.
        self.assertGreater(writes, 50)
        self.assertGreater(conflicts, 20)
        self.assertGreater(triggered, 33)
        # The two shapes found in review: a conflict and a different write before the fix.
        check('a\nb\nc\n', (('c', 'a\r\nb'), ('a\nb', 'A')), 'A\na\r\nb\n')
        check('x\ry\nz\n', (('y', ''), ('\nz', 'Q')), 'x\rQ\n')

        # Invariant 2, for batches whose anchors never cover the whole note (those keep bytes).
        lf_forms = ('a\nb\nc\n', 'a\n\nb', 'a b\nb\n', '- x\n- y\n- x\n')
        lf_firsts = (('b', 'b\nc'), ('a\nb', 'z'), ('\n\n', '\n'), ('- y', '- y\n- w'), ('c\n', ''))
        cases = 0
        for text in lf_forms:
            for first in lf_firsts:
                after = as_3_18(text, (first,))
                if after is None or first[0] == text:
                    continue
                for old in anchors(after):
                    if old == after:
                        continue
                    edits = (first, (old, ('Q', 'R\nS')[cases % 2]))
                    expected = as_3_18(text, edits)
                    cases += 1
                    check(text.replace('\n', '\r\n'), edits,
                          None if expected is None else expected.replace('\n', '\r\n'))
        self.assertGreater(cases, 40)


if __name__ == '__main__':
    unittest.main()
