"""Cooperative note writes: real processes, exact bytes and CLI/session contracts."""
import base64
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine
from beyin_v3_notes import LOCAL_DIRECTORY, NoteConflict, NotePartialWrite, Utf8InputError, _source_name, locked
from v3_package_helpers import ScratchDirectory, inherited_env, run_installer

SPEC = importlib.util.spec_from_file_location('note_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


class NoteEditTest(unittest.TestCase):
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

    def command(self, command, *args, state=None):
        return [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                '--state', str(state or self.state), command, *args]

    def run_cli(self, command, request=None, *args, cwd=None):
        return subprocess.run(self.command(command, *args),
                              input=json.dumps(request) if request is not None else None,
                              text=True, encoding='utf-8', capture_output=True, timeout=30,
                              env=os.environ.copy(), cwd=cwd)

    def test_evidence_filter_allows_root_alias_but_rejects_links_under_it(self):
        from beyin_v3_recap import source_filter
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

    def rule_counts(self):
        from beyin_v3_notes import repeated_rules
        return {row['line']: row['count'] for row in repeated_rules(self.engine.store, self.vault, self.state)}

    def note_edit_cli(self, source, *edits):
        """The real note-edit command; each edit is an (old, new) pair of one request."""
        request = {'source': source, 'expected_sha256': self.engine.note_read(source)['sha256'],
                   'edits': [{'old': old, 'new': new} for old, new in edits]}
        done = self.run_cli('note-edit', request, '--file', '-')
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        return json.loads(done.stdout)

    def test_note_edit_warns_when_written_threads_exceeds_limit(self):
        from beyin_v3_companion import hook_limit_notice, save_limits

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

    def test_note_edit_counts_older_threads_markers_like_the_hook(self):
        from beyin_v3_companion import DEFAULT_DIRECTORY, hook_limit_notice, save_limits

        source = f'{DEFAULT_DIRECTORY}/Threads.md'
        path = self.write(source, b'seed')
        save_limits(self.state, {'Threads.md': 1000})
        marker = '<!-- beyin-checkpoint-thread:' + 'a' * 64 + ' -->\r\n'
        at_limit = 'ş' * 998 + '\n' + marker + '\n'
        event = {'hook_event_name': 'PostToolUse', 'cwd': str(self.vault),
                 'tool_name': 'Edit', 'tool_input': {'file_path': str(path)}}

        result = self.note_edit_cli(source, ('seed', at_limit))
        self.assertEqual(hook_limit_notice(self.vault, self.state, event, harness='claude'), '')
        self.assertNotIn('hygiene_notice', result)

        result = self.note_edit_cli(source, (at_limit, 'İ' + at_limit))
        expected = hook_limit_notice(self.vault, self.state, event, harness='claude')
        self.assertIn('Threads.md is 1001 chars (limit 1000).', expected)
        self.assertEqual(result.get('hygiene_notice'), expected.strip())

    def test_note_edit_names_the_limit_and_respects_a_disabled_one(self):
        from beyin_v3_companion import DEFAULT_DIRECTORY, save_limits

        source = f'{DEFAULT_DIRECTORY}/Last-Session.md'
        self.write(source, b'seed')
        save_limits(self.state, {'Last-Session.md': 1200})
        notice = self.note_edit_cli(source, ('seed', 'ş' * 1243)).get('hygiene_notice', '')
        self.assertIn('Memory hygiene: Last-Session.md is 1243 chars (limit 1200).', notice)
        self.assertIn('beyin.py companion-compact', notice)

        save_limits(self.state, {'Last-Session.md': 0})
        disabled = self.note_edit_cli(source, ('ş' * 1243, 'ğ' * 1244))
        self.assertNotIn('hygiene_notice', disabled)

    def test_note_edit_ignores_same_named_file_outside_main_companion(self):
        from beyin_v3_companion import DEFAULT_DIRECTORY, save_limits

        self.write(f'{DEFAULT_DIRECTORY}/Last-Session.md', b'seed')
        source = 'projects/örnek/Last-Session.md'
        self.write(source, b'seed')
        save_limits(self.state, {'Last-Session.md': 1200})
        result = self.note_edit_cli(source, ('seed', 'ş' * 1243))
        self.assertNotIn('hygiene_notice', result)

    def counted_once(self, source, line):
        """line repeated once (count 2), then the duplicate removed: one line in the file, count 2."""
        self.note_edit_cli(source, (line, line + '\n' + line))
        self.note_edit_cli(source, (line + '\n' + line, line))
        self.assertEqual(self.rule_counts().get(line), 2)

    def test_similar_rules_count_only_in_the_same_scope(self):
        # Similarity is a hint only: a similar new line changes no count, also not the older line's.
        source = 'companion/Kurallar.md'
        first = '- Dosya adlarını İngilizce yaz'
        second = '- Dosya isimleri İngilizce olsun'
        self.write(source, (first + '\n').encode())
        res = self.engine.note_edit(self.request(first, first + '\n' + second, source))
        self.assertEqual(res['similar_rule']['existing'], first)
        self.assertEqual(res['similar_rule']['count'], 1)
        from beyin_v3_companion import ends
        rules = ''.join(f'- Background example {i} adds context.\n' for i in range(14))
        body = rules + first + '\n' + rules
        self.assertNotIn(first, ends(body, 240))
        self.assertIn(first, ends(body, 240, repeated={hashlib.sha256(first.encode()).hexdigest(): 2}))
        self.assertEqual(self.rule_counts(), {})
        other = self.engine.note_edit(self.request(second, second + '\n- [scope: X] ' + second[2:], source))
        self.assertNotIn('similar_rule', other)

    def test_an_independent_similar_rule_added_through_note_edit_takes_no_priority(self):
        # The maintainer's case: two rules that hold together share most words (similarity 0.5).
        # Adding the second one changes no count at all.
        source = 'companion/Kurallar.md'
        encrypt = '- Encrypt payroll exports'
        archive = '- Archive payroll exports'
        self.write(source, (encrypt + '\n').encode())
        self.note_edit_cli(source, (encrypt, encrypt + '\n' + encrypt))
        before = self.rule_counts()
        self.assertEqual(before, {encrypt: 2})
        from beyin_v3_notes import repeated_rules
        observation, = repeated_rules(self.engine.store, self.vault, self.state, with_evidence=True)
        self.assertEqual((observation['line'], observation['count'], observation['source']), (encrypt, 2, source))
        self.assertGreater(observation['last_at'], 0)
        res = self.note_edit_cli(source, (encrypt + '\n' + encrypt, encrypt + '\n' + encrypt + '\n' + archive))
        self.assertEqual(res['similar_rule']['existing'], encrypt)
        self.assertEqual(res['similar_rule']['similarity'], 0.5)
        self.assertEqual(res['similar_rule']['count'], 2)
        self.assertEqual(self.rule_counts(), before)

    def test_repeated_rules_masks_secrets_when_secret_filter_is_on(self):
        source = 'companion/Kurallar.md'
        token = 'ghp_1234567890abcdef1234567890abcdef1234'
        custom = 'AcmeProdSecret9988'
        rule = f'- Deploy icin {token} ve {custom} kullanma'
        prefs = self.vault / '.beyin-preferences.json'
        prefs.write_text('{"secret_filter": false}', encoding='utf-8')
        self.write(source, (rule + '\n').encode())
        self.engine.note_edit(self.request(rule, rule + '\n' + rule, source))
        # Negative control: secret_filter off keeps the rule text as written.
        self.assertEqual(self.rule_counts(), {rule: 2})

        (self.state / 'secret-patterns.txt').write_text(custom + '\n', encoding='utf-8')
        prefs.write_text('{"secret_filter": true}', encoding='utf-8')
        def doctor():
            done = self.run_cli('doctor')
            return done.returncode, done.stdout + done.stderr
        code, shown = doctor()
        shown, = (rule['line'] for rule in json.loads(shown)['repeated_rules'])
        self.assertEqual(code, 0)
        self.assertIn('[REDACTED]', shown)
        self.assertNotIn(token, shown)
        self.assertNotIn(custom, shown)
        # Unreadable preferences fail closed as secret_filter on.
        prefs.write_text('{broken', encoding='utf-8')
        code, shown = doctor()
        self.assertIn('repeated_rules', shown)
        self.assertNotIn(token, shown)
        # Damaged secret-patterns.txt fails closed instead of leaking raw rule text.
        (self.state / 'secret-patterns.txt').write_bytes(b'\xff\xfe')
        code, shown = doctor()
        self.assertEqual(code, 1)
        self.assertNotIn(token, shown)

    def test_a_deletion_and_an_unrelated_append_in_one_request_move_no_count(self):
        source = 'companion/Kurallar.md'
        encrypt = '- Encrypt payroll exports'
        archive = '- Archive payroll exports'
        badges = '- Verify staff badges'
        self.write(source, (encrypt + '\n\n## HR\n' + badges + '\n').encode())
        self.counted_once(source, encrypt)
        self.note_edit_cli(source, (encrypt + '\n', ''), (badges, badges + '\n' + archive))
        self.assertNotIn(archive, self.rule_counts())

    def test_rewording_after_a_heading_edit_keeps_the_repeat_count(self):
        source = 'companion/Kurallar.md'
        old = '- Haftalık raporu cuma günü ekibe gönder.'
        new = old.replace('cuma', 'pazartesi')
        self.write(source, ('# Plan\n' + old + '\n').encode())
        self.counted_once(source, old)
        result = self.note_edit_cli(source, ('# Plan', '# Ekip'),
                                    ('# Ekip\n' + old, '# Ekip\n' + new))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(self.rule_counts(), {new: 2})

    def test_a_rule_replaced_in_the_same_edit_hands_its_count_to_the_new_wording(self):
        # The old line replaced by the new one inside one edit is the explicit evidence; the
        # count moves and does not grow.
        from beyin_v3_companion import ends
        source = 'companion/Kurallar.md'
        old = '- Cevaplar en fazla üç satır olsun; uzun yazma.'
        new = '- Cevaplar en az on satır olsun; uzun yaz.'
        self.write(source, (old + '\n').encode())
        self.counted_once(source, old)
        res = self.note_edit_cli(source, (old, new))
        self.assertEqual(res['similar_rule']['existing'], old)
        self.assertEqual(res['similar_rule']['count'], 2)
        self.assertEqual(self.rule_counts(), {new: 2})
        counts = {hashlib.sha256(new.encode()).hexdigest(): 2}
        filler = ''.join(f'- Background example {i} adds context.\n' for i in range(14))
        self.assertIn(new, ends(filler + new + '\n' + filler, 240, repeated=counts))
        # The old wording returns: the count moves back, no larger.
        res = self.note_edit_cli(source, (new, old))
        self.assertEqual(self.rule_counts(), {old: 2})
        self.assertEqual(res['similar_rule']['count'], 2)

    def test_an_appended_reversal_moves_no_priority_and_says_how_to_replace(self):
        source = 'companion/Kurallar.md'
        old = '- Cevaplar en fazla üç satır olsun; uzun yazma.'
        new = '- Cevaplar en az on satır olsun; uzun yaz.'
        self.write(source, (old + '\n').encode())
        self.counted_once(source, old)
        res = self.note_edit_cli(source, (old, old + '\n' + new))
        self.assertEqual(res['similar_rule']['existing'], old)
        self.assertIn('değiştirin', res['similar_rule']['suggestion'])
        self.assertEqual(self.rule_counts(), {old: 2})

    def test_a_typo_fix_reports_the_rule_change_and_still_hands_over_the_count(self):
        # rule_change only informs: the write and the count move stay as they were.
        source = 'companion/Kurallar.md'
        old = '- Cevaplarda tablo kulanma.'
        new = '- Cevaplarda tablo kullanma.'
        self.write(source, (old + '\n').encode())
        self.counted_once(source, old)
        res = self.note_edit_cli(source, (old, new))
        self.assertEqual(res['status'], 'written')
        self.assertEqual(res['rule_change'], [{'old': old, 'new': new}])
        self.assertEqual(res['similar_rule']['count'], 2)
        self.assertEqual(self.rule_counts(), {new: 2})

    def test_a_reversed_rule_reports_the_rule_change_without_a_similarity_hint(self):
        # Word overlap cannot see a reversal; the replaced pair is reported as it is, no count moves.
        source = 'companion/Kurallar.md'
        old = '- Cevaplar en fazla üç satır olsun.'
        new = '- Cevaplar ayrıntılı olsun.'
        self.write(source, (old + '\n').encode())
        self.counted_once(source, old)
        res = self.note_edit_cli(source, (old, new))
        self.assertEqual(res['status'], 'written')
        self.assertEqual(res['rule_change'], [{'old': old, 'new': new}])
        self.assertNotIn('similar_rule', res)
        self.assertEqual(self.rule_counts(), {})
        self.assertEqual((self.vault / source).read_text(encoding='utf-8'), new + '\n')

    def test_an_append_or_a_trailing_space_reports_no_rule_change(self):
        source = 'companion/Kurallar.md'
        old = '- Cevaplar en fazla üç satır olsun.'
        new = '- Cevaplar ayrıntılı olsun.'
        self.write(source, (old + '\n').encode())
        res = self.note_edit_cli(source, (old, old + '\n' + new))
        self.assertNotIn('rule_change', res)
        res = self.note_edit_cli(source, (new, new + '  '))
        self.assertNotIn('rule_change', res)

    def test_a_rule_change_does_not_echo_a_removed_secret(self):
        from beyin_v3_preferences import save
        save(self.vault, {'secret_filter': True})
        source = 'companion/Kurallar.md'
        old = '- Kaldırılacak anahtar sk-' + 'SyntheticOnly' * 3
        new = '- Yalnız örnek değer kullan.'
        self.write(source, (old + '\n').encode())
        res = self.note_edit_cli(source, (old, new))
        self.assertEqual(res['status'], 'written')
        self.assertNotIn('rule_change', res)
        self.assertEqual((self.vault / source).read_bytes(), (new + '\n').encode())

    def test_a_body_edit_does_not_parse_the_old_note_twice(self):
        import beyin_v3_sync as sync
        before = '---\ntitle: Yolculuk\n---\nİzmir gezisi.\n'
        path = self.write(raw=before.encode())
        request = self.request('İzmir', 'Aydın')
        with patch.object(sync, 'parse', wraps=sync.parse) as parse:
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), before.replace('İzmir', 'Aydın').encode())
        self.assertLessEqual(sum(call.args[0] == before for call in parse.call_args_list), 1)

    def test_an_agent_can_replace_a_yaml_value_with_the_filter_mask(self):
        source = 'notes/İş listesi.md'
        before = '---\r\nParola: yenilenecek.\r\n---\r\nBugün.\r\n'.encode()
        path = self.write(source, before)
        request = self.request('yenilenecek.', '[REDACTED]', source)
        result = self.run_cli('note-edit', request, cwd=self.temp.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(path.read_bytes(), before.replace(b'yenilenecek.', b'[REDACTED]'))

    def test_a_secret_only_the_header_fields_show_is_refused(self):
        from beyin_v3_preferences import save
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

    def test_rule_change_text_is_not_kept_in_the_retry_journal(self):
        source = 'companion/Kurallar.md'
        old = '- Şablon A kullan.'
        new = '- B biçimine geç.'
        self.write(source, (old + '\n').encode())
        request = dict(self.request(old, new, source), idempotency_key='keyed-rule-change')
        res = self.engine.note_edit(request)
        self.assertEqual(res['rule_change'], [{'old': old, 'new': new}])
        journal = self.vault / LOCAL_DIRECTORY / 'idempotency'
        record = journal / (hashlib.sha256(b'keyed-rule-change').hexdigest() + '.json')
        self.assertNotIn('rule_change', json.loads(record.read_text(encoding='utf-8')))
        replay = self.engine.note_edit(request)
        self.assertTrue(replay['idempotent'])
        self.assertEqual(replay['sha256'], res['sha256'])
        self.assertNotIn('rule_change', replay)

    def test_a_rule_change_at_the_start_of_a_bom_note_is_reported(self):
        source = 'companion/Kurallar.md'
        old = '- Şablon A kullan.'
        new = '- B biçimine geç.'
        path = self.write(source, ('\ufeff' + old + '\r\n').encode())
        res = self.note_edit_cli(source, (old, new))
        self.assertEqual(res['rule_change'], [{'old': old, 'new': new}])
        self.assertEqual(path.read_bytes(), ('\ufeff' + new + '\r\n').encode())

    def test_similar_rule_and_repeat_counts_work_at_the_start_of_a_bom_note(self):
        source = 'companion/Kurallar.md'
        first = '- Dosya adlarını İngilizce yaz'
        similar = '- Dosya isimleri İngilizce olsun'
        replaced = '- Dosya adlarını İngilizce yaz.'
        path = self.write(source, ('\ufeff' + first + '\r\n').encode())

        # Similar rule appended after line-1 BOM rule returns similar_rule hint without changing count.
        hinted = self.note_edit_cli(source, (first, first + '\n' + similar))
        self.assertEqual(hinted.get('similar_rule', {}).get('existing'), first)
        self.assertEqual(hinted['similar_rule']['count'], 1)
        self.assertTrue(path.read_bytes().startswith(b'\xef\xbb\xbf'))

        # Exact repeat of line-1 BOM rule increments repeated_rules and is read back via repeated_rules().
        repeated = self.note_edit_cli(source, (first + '\r\n' + similar, first + '\n' + first))
        self.assertEqual(repeated.get('similar_rule', {}).get('existing'), first)
        self.assertEqual(repeated['similar_rule']['count'], 2)
        self.assertEqual(self.rule_counts(), {first: 2})
        self.assertTrue(path.read_bytes().startswith(b'\xef\xbb\xbf'))

        # Remove duplicate, then replace counted line-1 BOM rule with similar wording: count moves.
        self.note_edit_cli(source, (first + '\r\n' + first, first))
        self.assertEqual(self.rule_counts(), {first: 2})
        moved = self.note_edit_cli(source, (first, replaced))
        self.assertEqual(moved.get('similar_rule', {}).get('existing'), first)
        self.assertEqual(moved['similar_rule']['count'], 2)
        self.assertEqual(moved.get('rule_change'), [{'old': first, 'new': replaced}])
        self.assertEqual(self.rule_counts(), {replaced: 2})
        self.assertEqual(path.read_bytes(), ('\ufeff' + replaced + '\r\n').encode())

    def test_rule_changes_follow_the_order_of_rules_rather_than_prose_quotes(self):
        source = 'companion/Kurallar.md'
        first, second = '- Şablon A kullan.', '- Dosyaları aç.'
        first_new, second_new = '- B biçimine geç.', '- Arşive kaldır.'
        self.write(source, f'Alıntı: {second}\n{first}\n{second}\n'.encode())
        res = self.note_edit_cli(source, ('\n' + first, '\n' + first_new),
                                ('\n' + second, '\n' + second_new))
        self.assertEqual(res['rule_change'], [{'old': first, 'new': first_new},
                                            {'old': second, 'new': second_new}])

    def test_a_fenced_example_cannot_pair_independent_live_rule_edits(self):
        source = 'companion/Kurallar.md'
        old, new = '- Şablon A kullan.', '- B biçimine geç.'
        self.write(source, f'\ufeff{old}\n```\n{old}\n```\nSon\n'.encode())
        res = self.note_edit_cli(source, (f'```\n{old}\n```', f'```\n{new}\n```'),
                                (f'\ufeff{old}\n', '\ufeff'), ('Son', f'Son\n{new}'))
        self.assertEqual(res['status'], 'written')
        self.assertNotIn('rule_change', res)

    def test_rule_changes_respect_fences_added_by_earlier_edits(self):
        source = 'companion/Kurallar.md'
        old, new = '- Şablon A kullan.', '- B biçimine geç.'
        self.write(source, f'Baş\r\n{old}\nSon\n'.encode())
        res = self.note_edit_cli(source, ('Baş', 'Baş\n```'), (old, new),
                                (f'{new}\nSon', f'{new}\n```\n{new}\nSon'))
        self.assertEqual(res['status'], 'written')
        self.assertNotIn('rule_change', res)

    def test_rule_change_context_budget_does_not_block_the_write(self):
        source = 'companion/Kurallar.md'
        old, new = '- Şablon A kullan.', '- B biçimine geç.'
        prefix = '```\nÖrnek\n```\n'
        path = self.write(source, f'{prefix}{old}\n'.encode())
        request = self.request(old, new, source)
        with patch('beyin_v3_notes._RULE_CHANGE_CONTEXT_BUDGET', len(prefix)):
            res = self.engine.note_edit(request)
        self.assertEqual(res['status'], 'written')
        self.assertNotIn('rule_change', res)
        self.assertEqual(path.read_bytes(), f'{prefix}{new}\n'.encode())

    def test_an_ambiguous_block_replacement_does_not_claim_individual_pairs(self):
        source = 'companion/Kurallar.md'
        old = '- Şablon A kullan.\n- Listeyi aç.'
        new = '- B biçimine geç.\n- Arşive kaldır.'
        self.write(source, (old + '\n').encode())
        res = self.note_edit_cli(source, (old, new))
        self.assertEqual(res['status'], 'written')
        self.assertNotIn('rule_change', res)

    def test_a_removed_secret_is_not_exposed_by_a_repeat_count_hint(self):
        from beyin_v3_preferences import save
        source = 'companion/Kurallar.md'
        old = '- Dosya şablonunu her zaman kullan sk-' + 'SyntheticOnly' * 3
        new = '- Dosya şablonunu her zaman kullan.'
        self.write(source, (old + '\n').encode())
        doubled = old + '\n' + old
        self.engine.note_edit(self.request(old, doubled, source))
        self.engine.note_edit(self.request(doubled, old, source))
        self.assertEqual(self.rule_counts(), {old: 2})
        save(self.vault, {'secret_filter': True})
        request = dict(self.request(old, new, source), idempotency_key='repeat-count-hint')
        res = self.engine.note_edit(request)
        self.assertEqual(res['status'], 'written')
        self.assertNotIn('similar_rule', res)
        self.assertNotIn('rule_change', res)
        record = self.vault / LOCAL_DIRECTORY / 'idempotency'
        record /= hashlib.sha256(b'repeat-count-hint').hexdigest() + '.json'
        self.assertNotIn('similar_rule', json.loads(record.read_text(encoding='utf-8')))
        replay = self.engine.note_edit(request)
        self.assertTrue(replay['idempotent'])
        self.assertNotIn('similar_rule', replay)
        self.assertEqual(self.rule_counts(), {new: 2})

    def test_each_exact_repeat_in_one_request_counts(self):
        source = 'companion/Kurallar.md'
        encrypt = '- Encrypt payroll exports'
        badges = '- Verify staff badges'
        stop = '- Stop'
        self.write(source, (encrypt + '\n\n## HR\n' + badges + '\n\n## Short\n' + stop + '\n').encode())
        self.note_edit_cli(source, (encrypt, encrypt + '\n' + encrypt), (badges, badges + '\n' + badges),
                           (stop, stop + '\n' + stop))
        self.assertEqual(self.rule_counts(), {encrypt: 2, badges: 2, stop: 2})

    def test_repeating_one_rule_keeps_the_count_of_an_independent_similar_rule(self):
        source = 'companion/Kurallar.md'
        encrypt = '- Encrypt payroll exports'
        archive = '- Archive payroll exports'
        self.write(source, (encrypt + '\n' + archive + '\n').encode())
        self.engine.note_edit(self.request(archive, archive + '\n' + archive, source))
        self.engine.note_edit(self.request(encrypt, encrypt + '\n' + encrypt, source))
        self.assertEqual(self.rule_counts(), {archive: 2, encrypt: 2})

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

    def test_an_edit_may_not_give_a_note_the_id_of_another(self):
        self.engine.note_create('notes/a.md', 'Zirkon bir', {'id': 'a-id'})
        note = self.engine.note_create('notes/b.md', 'Zirkon iki', {'id': 'b-id'})
        path = self.vault / 'notes/b.md'
        before = path.read_bytes()
        edit = lambda sha, old, new: self.engine.note_edit(
            {'source': 'notes/b.md', 'expected_sha256': sha, 'edits': [{'old': old, 'new': new}]})
        with self.assertRaisesRegex(ValueError, 'record id already in use'):
            edit(note['sha256'], 'b-id', 'a-id')
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(list(self.vault.rglob('backups/*.json')))
        self.assertEqual((self.engine.sync()['status'], self.engine.sync()['indexed']), ('succeeded', 2))
        result = edit(note['sha256'], 'b-id', 'c-id')  # a free id is fine
        self.assertEqual(result['status'], 'written')
        # A copy that already shares the id stays editable, and may take its own id.
        path.write_bytes(path.read_bytes().replace(b'c-id', b'a-id'))
        result = edit(hashlib.sha256(path.read_bytes()).hexdigest(), 'a-id', 'b-id')
        self.assertEqual((result['status'], self.engine.sync()['status']), ('written', 'succeeded'))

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

    @unittest.skipUnless(os.name == 'nt', 'Windows file attributes')
    def test_a_read_only_note_is_refused_by_name(self):
        path = self.write()
        request = self.request()
        path.chmod(stat.S_IREAD)
        self.addCleanup(path.chmod, stat.S_IREAD | stat.S_IWRITE)
        with self.assertRaisesRegex(OSError, 'note is read-only and was not changed: .*Threads[.]md'):
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual([p.name for p in self.vault.glob('.beyin-note-*.tmp')], [])

    def test_the_read_only_refusal_leaves_the_lock_to_the_user(self):
        from beyin_v3_note_metadata import _attribute_refusal
        locked = str(_attribute_refusal('Threads.md', stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_ARCHIVE))
        # journey can have written its first page before it meets a locked second one: speak of this note only.
        self.assertIn('note is read-only and was not changed: Threads.md; ask the user', locked)
        self.assertNotIn('read-only', str(_attribute_refusal('Threads.md', stat.FILE_ATTRIBUTE_HIDDEN)))

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX note metadata')
    def test_note_edit_preserves_sharing_and_keeps_new_notes_private(self):
        path = self.write()
        path.chmod(0o654)
        original = path.stat()
        self.engine.note_edit(self.request())
        final = path.stat()
        self.assertNotEqual(final.st_ino, original.st_ino)
        self.assertEqual((final.st_uid, final.st_gid, stat.S_IMODE(final.st_mode)),
                         (original.st_uid, original.st_gid, 0o654))
        created = self.vault / 'new.md'
        self.engine.note_edit({'source': created.name, 'expected_sha256': None, 'content': 'new'})
        self.assertEqual(stat.S_IMODE(created.stat().st_mode), 0o600)

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'native user xattrs')
    def test_note_edit_preserves_binary_user_xattr(self):
        path = self.write()
        key, value = 'user.beyin_probe', bytes(range(32))
        if sys.platform == 'darwin':
            result = subprocess.run(['/usr/bin/xattr', '-wx', key, value.hex(), path], capture_output=True)
            if result.returncode:
                self.skipTest('fixture filesystem refused user xattr')
        else:
            try:
                os.setxattr(path, key, value)
            except OSError as exc:
                if exc.errno not in (errno.ENOTSUP, errno.EPERM):
                    raise
                self.skipTest('fixture filesystem refused user xattr')
        path.chmod(0o440)
        self.engine.note_edit(self.request())
        if sys.platform == 'darwin':
            output = subprocess.check_output(['/usr/bin/xattr', '-px', key, path])
            actual = bytes.fromhex(output.decode('ascii'))
        else:
            actual = os.getxattr(path, key)
        self.assertEqual(actual, value)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux host for modeled Darwin xattr names')
    def test_decmpfs_refusal_names_attribute_and_preserves_original(self):
        path = self.write()
        path.chmod(0o640)
        original = path.stat()
        def names(fd):
            if os.fstat(fd).st_ino == original.st_ino:
                return {b'com.apple.provenance', b'com.apple.decmpfs'}
            return set()
        with patch('beyin_v3_note_metadata._LinuxAttributes.names', side_effect=names):
            with self.assertRaisesRegex(OSError, r'com[.]apple[.]decmpfs'):
                self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual((path.stat().st_ino, stat.S_IMODE(path.stat().st_mode)), (original.st_ino, 0o640))
        self.assertEqual(set(self.vault.glob('.beyin-note-*')), {self.vault / LOCAL_DIRECTORY})

    @unittest.skipUnless(sys.platform == 'darwin', 'real Darwin extended attributes')
    def test_note_edit_names_darwin_compression_attribute_on_refusal(self):
        path = self.write()
        key, value = 'com.apple.decmpfs', 'beyin-synthetic-only'
        result = subprocess.run(['/usr/bin/xattr', '-w', key, value, path], capture_output=True)
        if result.returncode:
            self.skipTest('fixture filesystem refused synthetic Darwin compression attribute')
        original = path.stat()
        if original.st_flags:
            self.skipTest('fixture has file flags; this test requires an attribute-only note')
        completed = self.run_cli('note-edit', self.request(), '--file', '-')
        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
        self.assertIn(key, completed.stdout + completed.stderr)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(path.stat().st_ino, original.st_ino)
        self.assertEqual(subprocess.check_output(['/usr/bin/xattr', '-p', key, path]).strip(), value.encode())
        self.assertTrue(set(self.vault.glob('.beyin-note-*')) <= {self.vault / LOCAL_DIRECTORY})

    @unittest.skipUnless(sys.platform == 'darwin', 'real Darwin extended attributes')
    def test_note_edit_preserves_cocoa_and_finder_attributes(self):
        path = self.write()
        values = {
            'com.apple.TextEncoding': b'utf-8;134217984',
            'com.apple.FinderInfo': bytes(9) + b'\x0c' + bytes(22),  # a color label
            'com.apple.metadata:_kMDItemUserTags': plistlib.dumps(['Beyin\n6'], fmt=plistlib.FMT_BINARY),
            'com.apple.metadata:kMDItemWhereFroms': plistlib.dumps(['https://example.com/'], fmt=plistlib.FMT_BINARY),
        }
        for key, value in values.items():
            result = subprocess.run(['/usr/bin/xattr', '-wx', key, value.hex(), path], capture_output=True)
            if result.returncode:
                self.skipTest(f'fixture filesystem refused {key}')
        self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        for key, value in values.items():
            with self.subTest(key=key):
                output = subprocess.check_output(['/usr/bin/xattr', '-px', key, path])
                self.assertEqual(bytes.fromhex(output.decode('ascii')), value)

    @unittest.skipUnless(sys.platform == 'darwin', 'real Darwin extended attributes')
    def test_note_edit_names_the_refused_darwin_attribute(self):
        path = self.write()
        key = 'com.apple.quarantine'
        result = subprocess.run(['/usr/bin/xattr', '-w', key, '0081;00000000;Beyin;', path], capture_output=True)
        if result.returncode:
            self.skipTest('fixture filesystem refused synthetic quarantine attribute')
        original, value = path.stat(), subprocess.check_output(['/usr/bin/xattr', '-px', key, path])
        completed = self.run_cli('note-edit', self.request(), '--file', '-')
        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
        self.assertIn(f'non-user note extended attribute: {key}', completed.stdout + completed.stderr)
        self.assertEqual((path.stat().st_ino, path.read_bytes()), (original.st_ino, b'alpha\nbeta\n'))
        self.assertEqual(subprocess.check_output(['/usr/bin/xattr', '-px', key, path]), value)

    @unittest.skipUnless(sys.platform == 'darwin', 'real Darwin extended attributes')
    def test_note_edit_accepts_google_drive_attributes_without_copying_them(self):
        path = self.write()
        drive = 'com.google.drivefs.item-id#S'
        for key in (drive, 'com.apple.lastuseddate#PS'):
            result = subprocess.run(['/usr/bin/xattr', '-w', key, 'beyin-synthetic', path], capture_output=True)
            if result.returncode:
                self.skipTest('fixture filesystem refused synthetic Google Drive attributes')
        self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        self.assertNotIn(drive, subprocess.check_output(['/usr/bin/xattr', path], text=True).splitlines())

    @unittest.skipUnless(sys.platform == 'darwin', 'real Darwin extended attributes')
    def test_staged_note_with_its_own_drive_id_is_not_published(self):
        from beyin_v3_note_metadata import NoteReplacementRefused, staged_note

        path = self.write()
        original = path.stat().st_ino
        with staged_note(path, b'ALPHA\n', expected_exists=True) as publish:
            staged, = self.vault.glob('.beyin-note-*/beyin-note-*.tmp')
            result = subprocess.run(['/usr/bin/xattr', '-w', 'com.google.drivefs.item-id#S', 'synthetic', staged],
                                    capture_output=True)
            if result.returncode:
                self.skipTest('fixture filesystem refused synthetic Google Drive attributes')
            with self.assertRaisesRegex(NoteReplacementRefused, 'own Google Drive item id'):
                publish()
        self.assertEqual((path.stat().st_ino, path.read_bytes()), (original, b'alpha\nbeta\n'))
        self.assertEqual(list(self.vault.glob('.beyin-note-*/*.tmp')), [])

    @unittest.skipUnless(sys.platform == 'darwin', 'real Darwin extended attributes')
    def test_note_edit_refuses_oversized_darwin_access_label(self):
        from beyin_v3_note_metadata import _DarwinAttributes

        path = self.write()
        with path.open('r+b') as handle:
            try:
                _DarwinAttributes().set(handle.fileno(), b'com.apple.macl', bytes(1024 * 1024 + 1))
            except OSError as exc:
                self.skipTest(f'fixture filesystem refused oversized Darwin access label: {exc}')
        original = path.stat()
        with self.assertRaisesRegex(OSError, 'extended attribute exceeds the supported copy size'):
            self.engine.note_edit(self.request())
        self.assertEqual(path.stat().st_ino, original.st_ino)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin extended ACL')
    def test_note_edit_refuses_extended_acl(self):
        path = self.write()
        acl = subprocess.run(['/bin/chmod', '+a', 'everyone allow read', path], capture_output=True)
        if acl.returncode:
            self.skipTest('fixture filesystem refused extended ACL')
        original = path.stat()
        with self.assertRaisesRegex(OSError, 'ACL'):
            self.engine.note_edit(self.request())
        self.assertEqual(path.stat().st_ino, original.st_ino)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    @unittest.skipUnless(os.name == 'posix', 'POSIX private staging directory')
    def test_darwin_exfat_style_stage_does_not_make_visible_note_hidden(self):
        from types import SimpleNamespace
        import beyin_v3_note_metadata as metadata

        path = self.write('notes/normal.md')
        real_fstat, real_mkstemp = os.fstat, tempfile.mkstemp
        hidden, staged = getattr(stat, 'UF_HIDDEN', 0x8000), {}
        attrs = SimpleNamespace(check_acl=lambda _fd: None, names=lambda _fd: set())

        def tempfile_with_hidden_dot_names(*args, **kwargs):
            fd, name = real_mkstemp(*args, **kwargs)
            stage = Path(name)
            self.assertTrue(stage.parent.name.startswith('.beyin-note-'))
            self.assertEqual(stage.parent.stat().st_mode & 0o077, 0)
            staged[fd] = hidden if stage.name.startswith('.') else 0
            return fd, name

        def fstat_with_flags(fd):
            info = real_fstat(fd)
            fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
            fields['st_flags'] = staged.get(fd, 0)
            return SimpleNamespace(**fields)

        # Model only exFAT's dot-name flag; use an actual staged write and rename.
        with patch.object(metadata.sys, 'platform', 'darwin'), \
                patch.object(metadata, '_DarwinAttributes', return_value=attrs), \
                patch.object(metadata.tempfile, 'mkstemp', side_effect=tempfile_with_hidden_dot_names), \
                patch.object(metadata.os, 'fstat', side_effect=fstat_with_flags):
            with metadata.staged_note(path, b'visible replacement', expected_exists=True) as publish:
                self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
                publish()
        self.assertEqual(path.read_bytes(), b'visible replacement')
        self.assertEqual(list(path.parent.iterdir()), [path])

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX metadata')
    def test_failed_metadata_copy_preserves_source_and_cleans_stage(self):
        path = self.write()
        path.chmod(0o640)
        original = path.stat()
        with patch('beyin_v3_note_metadata._apply_permissions_and_attributes', side_effect=PermissionError('metadata denied')):
            with self.assertRaisesRegex(PermissionError, 'metadata denied'):
                self.engine.note_edit(self.request())
        self.assertEqual((path.stat().st_ino, stat.S_IMODE(path.stat().st_mode)), (original.st_ino, 0o640))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(list(self.vault.glob('.beyin-note-*')), [self.vault / LOCAL_DIRECTORY])

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX metadata')
    def test_pending_stage_is_private_and_permission_change_cancels_publish(self):
        from beyin_v3_note_metadata import staged_note
        path = self.write()
        path.chmod(0o664)
        with staged_note(path, b'changed') as publish:
            stage, = self.vault.glob('.beyin-note-*/*.tmp')
            self.assertEqual(stat.S_IMODE(stage.parent.stat().st_mode), 0o700)
            path.chmod(0o600)
            with self.assertRaisesRegex(OSError, 'permissions changed'):
                publish()
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX metadata')
    def test_note_edit_refuses_multiple_links_and_special_bits(self):
        path = self.write()
        alias = self.vault / 'alias.md'
        os.link(path, alias)
        with self.assertRaisesRegex(OSError, 'single-link'):
            self.engine.note_edit(self.request())
        self.assertTrue(path.samefile(alias))
        alias.unlink()
        path.chmod(0o1640)
        with self.assertRaisesRegex(OSError, 'special permission bits'):
            self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    def test_staging_directory_may_not_be_more_open_than_the_note(self):
        from beyin_v3_note_metadata import _staging_is_private

        # A private staging directory next to an ordinary note.
        self.assertTrue(_staging_is_private(0o40700, 0o100644))
        # A filesystem that reports every entry as 0777: as open as the note itself.
        self.assertTrue(_staging_is_private(0o40777, 0o100777))
        # More open than the note: still refused.
        self.assertFalse(_staging_is_private(0o40755, 0o100644))
        self.assertFalse(_staging_is_private(0o40777, 0o100600))
        self.assertFalse(_staging_is_private(0o40777, 0o100644))

    @unittest.skipUnless(os.name == 'posix', 'POSIX private staging directory')
    def test_staging_directory_as_open_as_the_note_is_accepted(self):
        """WSL drvfs without the metadata option reports every entry as 0777 (#1124)."""
        import tempfile
        import beyin_v3_note_metadata as metadata

        path = self.write()
        path.chmod(0o777)
        real_mkdtemp = tempfile.mkdtemp

        def mkdtemp_with_open_mode(*args, **kwargs):
            directory = real_mkdtemp(*args, **kwargs)
            os.chmod(directory, 0o777)
            return directory

        with patch.object(metadata.tempfile, 'mkdtemp', side_effect=mkdtemp_with_open_mode):
            with metadata.staged_note(path, b'ALPHA\n', expected_exists=True) as publish:
                publish()
        self.assertEqual(path.read_bytes(), b'ALPHA\n')

    @unittest.skipUnless(os.name == 'posix', 'POSIX private staging directory')
    def test_staging_directory_more_open_than_the_note_is_refused(self):
        import tempfile
        import beyin_v3_note_metadata as metadata

        path = self.write()
        path.chmod(0o600)
        real_mkdtemp = tempfile.mkdtemp

        def mkdtemp_with_open_mode(*args, **kwargs):
            directory = real_mkdtemp(*args, **kwargs)
            os.chmod(directory, 0o777)
            return directory

        with patch.object(metadata.tempfile, 'mkdtemp', side_effect=mkdtemp_with_open_mode):
            with self.assertRaisesRegex(OSError, 'private staging directory'):
                with metadata.staged_note(path, b'ALPHA\n', expected_exists=True):
                    pass
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    @unittest.skipUnless(os.name == 'posix', 'POSIX private staging directory')
    def test_open_staging_directory_owned_by_someone_else_is_refused(self):
        """The drvfs exception (#1124) covers the mode only; the directory must still be ours."""
        import beyin_v3_note_metadata as metadata

        path = self.write()
        path.chmod(0o777)
        with patch.object(metadata.os, 'geteuid', return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(OSError, 'private staging directory'):
                with metadata.staged_note(path, b'ALPHA\n', expected_exists=True):
                    pass
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    def without_links(self, info):
        """The stat a virtual filesystem reports for a file it serves: no link count."""
        from types import SimpleNamespace
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
        fields['st_nlink'] = 0
        return SimpleNamespace(**fields)

    def test_zero_link_count_counts_as_a_single_link_only_on_windows(self):
        """Google Drive for desktop serves every file without a link count (#1163)."""
        from beyin_v3_note_metadata import _snapshot

        path = self.write()
        without_links = self.without_links(path.lstat())
        with patch.object(os, 'name', 'nt'), patch.object(Path, 'lstat', return_value=without_links):
            self.assertIsNotNone(_snapshot(path))
        with patch.object(os, 'name', 'posix'), patch.object(Path, 'lstat', return_value=without_links):
            with self.assertRaisesRegex(OSError, 'single-link'):
                _snapshot(path)

    def test_a_second_link_is_refused_on_windows_too(self):
        from beyin_v3_note_metadata import _snapshot

        path = self.write()
        alias = self.vault / 'alias.md'
        os.link(path, alias)
        with patch.object(os, 'name', 'nt'):
            with self.assertRaisesRegex(OSError, 'single-link'):
                _snapshot(path)
        alias.unlink()

    @unittest.skipUnless(os.name == 'nt', 'Windows virtual filesystem without a link count')
    def test_note_edit_writes_a_note_the_filesystem_reports_without_links(self):
        path = self.write()
        real_lstat = Path.lstat

        def lstat_without_links(self_path, *args, **kwargs):
            info = real_lstat(self_path, *args, **kwargs)
            return self.without_links(info) if self_path == path else info

        with patch.object(Path, 'lstat', lstat_without_links):
            self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin file flags')
    def test_note_edit_ignores_only_the_icloud_tracked_flag(self):
        path = self.write()
        os.chflags(path, 0x40)  # UF_TRACKED: iCloud Drive sets it on every synced file (#1068)
        self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        os.chflags(path, 0x40 | stat.UF_NODUMP)
        with self.assertRaisesRegex(OSError, 'file flags'):
            self.engine.note_edit(self.request(old='ALPHA', new='alpha'))
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX ownership')
    def test_owner_and_group_must_match_before_publication(self):
        from types import SimpleNamespace
        from beyin_v3_note_metadata import _prepare_posix
        source = SimpleNamespace(st_uid=10, st_gid=20, st_mode=stat.S_IFREG | 0o640)
        target = SimpleNamespace(st_uid=11, st_gid=21, st_mode=stat.S_IFREG | 0o600)
        with patch.object(os, 'fstat', return_value=target), patch.object(os, 'fchmod') as chmod:
            with self.assertRaisesRegex(OSError, 'owner'):
                _prepare_posix(1, 2, source, None)
            chmod.assert_not_called()
        target.st_uid = source.st_uid
        with patch.object(os, 'fstat', return_value=target), patch.object(os, 'fchown') as chown, \
                patch.object(os, 'fchmod'), patch('beyin_v3_note_metadata._apply_permissions_and_attributes'):
            with self.assertRaisesRegex(OSError, 'verify'):
                _prepare_posix(1, 2, source, None)
            chown.assert_called_once_with(2, -1, source.st_gid)

    def test_only_darwin_provenance_may_differ_on_the_staged_note(self):
        from beyin_v3_note_metadata import _DarwinAttributes, _LinuxAttributes, _apply_permissions_and_attributes

        def api(kind, source, staged):
            files = {1: source, 2: staged}

            class Fake:
                system_managed = getattr(kind, 'system_managed', frozenset())
                system_restamped = getattr(kind, 'system_restamped', frozenset())
                provider_identity = getattr(kind, 'provider_identity', frozenset())
                names = staticmethod(lambda fd: set(files[fd]))
                get = staticmethod(lambda fd, name: files[fd][name])
                set = staticmethod(lambda fd, name, value: files[fd].__setitem__(name, value))

            return Fake()

        provenance, other = b'com.apple.provenance', b'com.apple.quarantine'
        with patch.object(os, 'fchmod', create=True) as fchmod:
            # Another application created the note: only the system's own stamp differs.
            _apply_permissions_and_attributes(
                api(_DarwinAttributes, {provenance: b'A', b'user.tag': b'x'}, {provenance: b'B'}), 1, 2, 0o600)
            # Any other differing value is still refused, and the message names it alone.
            with self.assertRaisesRegex(OSError, r'permissions: com\.apple\.quarantine$'):
                _apply_permissions_and_attributes(
                    api(_DarwinAttributes, {provenance: b'A', other: b'1'}, {provenance: b'B', other: b'2'}),
                    1, 2, 0o600)
            # The system decides who gets a stamp: a launchd job or git writes none.
            _apply_permissions_and_attributes(api(_DarwinAttributes, {provenance: b'A'}, {}), 1, 2, 0o600)
            staged = {provenance: b'B'}
            _apply_permissions_and_attributes(api(_DarwinAttributes, {b'user.tag': b'x'}, staged), 1, 2, 0o600)
            self.assertEqual(staged, {provenance: b'B', b'user.tag': b'x'})
            # Any other missing or added attribute is still refused beside it.
            with self.assertRaisesRegex(OSError, 'non-user'):
                _apply_permissions_and_attributes(api(_DarwinAttributes, {other: b'1'}, {provenance: b'B'}), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'inherited different'):
                _apply_permissions_and_attributes(api(_DarwinAttributes, {provenance: b'A'}, {other: b'1'}), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'non-user'):
                _apply_permissions_and_attributes(api(_LinuxAttributes, {provenance: b'A'}, {}), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'inherited different'):
                _apply_permissions_and_attributes(api(_LinuxAttributes, {}, {provenance: b'B'}), 1, 2, 0o600)
            # An existing macOS access label may be absent or differ on the staged copy.
            macl = b'com.apple.macl'
            _apply_permissions_and_attributes(
                api(_DarwinAttributes, {provenance: b'A', macl: b'L'}, {provenance: b'B'}), 1, 2, 0o600)
            _apply_permissions_and_attributes(
                api(_DarwinAttributes, {provenance: b'A', macl: b'L'}, {provenance: b'B', macl: b'M'}), 1, 2, 0o600)
            # A staged note may not gain it when the original lacks it, and other attributes stay strict.
            with self.assertRaisesRegex(OSError, 'inherited different'):
                _apply_permissions_and_attributes(api(_DarwinAttributes, {provenance: b'A'}, {provenance: b'B', macl: b'M'}), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'non-user'):
                _apply_permissions_and_attributes(api(_DarwinAttributes, {macl: b'L', other: b'1'}, {}), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'non-user'):
                _apply_permissions_and_attributes(api(_LinuxAttributes, {macl: b'L'}, {}), 1, 2, 0o600)
            # Google Drive's item id and macOS's last-used date are absent from the staged copy (#1411).
            # Neither may be copied: a staged file carrying the note's Drive id is a second claimant to it.
            drive, used = b'com.google.drivefs.item-id#S', b'com.apple.lastuseddate#PS'
            staged = {provenance: b'B'}
            _apply_permissions_and_attributes(
                api(_DarwinAttributes, {provenance: b'A', drive: b'I', used: b'D'}, staged), 1, 2, 0o600)
            self.assertEqual(staged, {provenance: b'B'})
            with self.assertRaisesRegex(OSError, 'own Google Drive item id'):
                _apply_permissions_and_attributes(api(_DarwinAttributes, {drive: b'I'}, {drive: b'J'}), 1, 2, 0o600)
            for name in (drive, used, b'com.google.drivefs.other'):
                with self.subTest(name=name):
                    # Not the original's: a staged note may not gain it. Other Drive names and Linux stay strict.
                    with self.assertRaisesRegex(OSError, 'inherited different'):
                        _apply_permissions_and_attributes(api(_DarwinAttributes, {}, {name: b'X'}), 1, 2, 0o600)
                    with self.assertRaisesRegex(OSError, 'non-user'):
                        _apply_permissions_and_attributes(api(_LinuxAttributes, {name: b'X'}, {}), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'non-user'):
                _apply_permissions_and_attributes(
                    api(_DarwinAttributes, {drive: b'I', b'com.google.drivefs.other': b'X'}, {}), 1, 2, 0o600)
            # The exception is Darwin's alone.
            with self.assertRaisesRegex(OSError, r'permissions: com\.apple\.provenance$'):
                _apply_permissions_and_attributes(
                    api(_LinuxAttributes, {provenance: b'A'}, {provenance: b'B'}), 1, 2, 0o600)
            with self.subTest(macl='added while applying permissions'):
                staged = {provenance: b'B'}
                fchmod.side_effect = lambda *_: staged.update({macl: b'M'})
                with self.assertRaises(OSError) as refused:
                    _apply_permissions_and_attributes(
                        api(_DarwinAttributes, {provenance: b'A'}, staged), 1, 2, 0o600)
                self.assertEqual(str(refused.exception),
                                 'could not verify note extended attributes after applying permissions')

    def test_only_darwin_copies_the_named_cocoa_and_finder_attributes(self):
        from beyin_v3_note_metadata import _DarwinAttributes, _LinuxAttributes, _apply_permissions_and_attributes

        def apply(kind, source, staged, store=lambda value: value):
            files = {1: source, 2: staged}

            class Fake:
                system_managed = getattr(kind, 'system_managed', frozenset())
                system_restamped = getattr(kind, 'system_restamped', frozenset())
                copied = getattr(kind, 'copied', frozenset())
                names = staticmethod(lambda fd: set(files[fd]))
                get = staticmethod(lambda fd, name: files[fd][name])
                set = staticmethod(lambda fd, name, value: files[fd].__setitem__(name, store(value)))

            _apply_permissions_and_attributes(Fake(), 1, 2, 0o600)

        with patch.object(os, 'fchmod', create=True):
            for name in (b'com.apple.TextEncoding', b'com.apple.FinderInfo',
                         b'com.apple.metadata:_kMDItemUserTags', b'com.apple.metadata:kMDItemWhereFroms'):
                with self.subTest(name=name):
                    staged = {}
                    apply(_DarwinAttributes, {name: b'A'}, staged)
                    self.assertEqual(staged, {name: b'A'})
                    # A value the file system did not keep, a name the note lacks and Linux are refused.
                    with self.assertRaisesRegex(OSError, f'permissions: {os.fsdecode(name)}$'):
                        apply(_DarwinAttributes, {name: b'A'}, {}, store=lambda value: b'B')
                    with self.assertRaisesRegex(OSError, 'inherited different'):
                        apply(_DarwinAttributes, {}, {name: b'A'})
                    with self.assertRaisesRegex(OSError, f'non-user .*: {os.fsdecode(name)}$'):
                        apply(_LinuxAttributes, {name: b'A'}, {})
            # Names match exactly, and the message says which one blocks the note.
            for name in (b'com.apple.quarantine', b'com.apple.textencoding', b'com.apple.metadata:other'):
                with self.subTest(name=name), self.assertRaisesRegex(OSError, f'non-user .*: {os.fsdecode(name)}$'):
                    apply(_DarwinAttributes, {b'com.apple.TextEncoding': b'A', name: b'X'}, {})

    def test_linux_ntfs3_permission_attributes_may_differ_on_the_staged_note(self):
        """ntfs3 stamps $LX* on files Linux creates, not on notes Windows wrote (#1601)."""
        from beyin_v3_note_metadata import _LinuxAttributes, _apply_permissions_and_attributes

        def api(source, staged):
            files = {1: source, 2: staged}

            class Fake:
                system_managed = getattr(_LinuxAttributes, 'system_managed', frozenset())
                names = staticmethod(lambda fd: set(files[fd]))
                get = staticmethod(lambda fd, name: files[fd][name])
                set = staticmethod(lambda fd, name, value: files[fd].__setitem__(name, value))

            return Fake()

        lx = {b'$LXUID': b'\xe8\x03\x00\x00', b'$LXGID': b'\xe8\x03\x00\x00', b'$LXMOD': b'\x80\x81\x00\x00'}
        with patch.object(os, 'fchmod', create=True):
            # A note Windows wrote has none; the staged file has them; owner, group and mode are checked apart.
            _apply_permissions_and_attributes(api({}, dict(lx)), 1, 2, 0o600)
            staged = dict(lx)
            _apply_permissions_and_attributes(api({b'user.tag': b'x', b'$LXDEV': b'0'}, staged), 1, 2, 0o600)
            self.assertEqual(staged, {**lx, b'user.tag': b'x'})
            # Any other name ntfs3 or anything else adds is still refused.
            with self.assertRaisesRegex(OSError, 'inherited different'):
                _apply_permissions_and_attributes(api({}, {**lx, b'$LXOTHER': b'1'}), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'non-user'):
                _apply_permissions_and_attributes(api({b'trusted.x': b'1'}, dict(lx)), 1, 2, 0o600)
            with self.assertRaisesRegex(OSError, 'extended ACL'):
                _apply_permissions_and_attributes(
                    api({}, {**lx, b'system.posix_acl_access': b'A'}), 1, 2, 0o600)

    @unittest.skipUnless(os.name == 'nt', 'Windows named stream')
    def test_note_edit_refuses_windows_named_stream(self):
        path = self.write()
        stream = Path(str(path) + ':synthetic')
        try:
            stream.write_bytes(b'marker')
        except OSError:
            self.skipTest('fixture filesystem lacks named streams')
        with self.assertRaisesRegex(OSError, 'alternate data streams'):
            self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(stream.read_bytes(), b'marker')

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

    def test_stale_hash_and_unique_anchor_leave_bytes_untouched(self):
        path = self.write(raw=b'alpha alpha\nbeta\n')
        request = self.request()
        for value in (request, dict(request, expected_sha256='0' * 64),
                      dict(request, edits=[{'old': 'absent', 'new': 'new'}])):
            with self.subTest(value=value):
                with self.assertRaises(NoteConflict):
                    self.engine.note_edit(value)
        self.assertEqual(path.read_bytes(), b'alpha alpha\nbeta\n')
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())

    def test_sequential_edits_and_unchanged_have_no_backup(self):
        self.write()
        request = self.request(new='alpha')
        self.assertEqual(self.engine.note_edit(request)['status'], 'unchanged')
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())
        request['edits'] = [{'old': 'alpha', 'new': 'gamma'}, {'old': 'gamma', 'new': 'delta'}]
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        self.assertEqual((self.vault / 'Threads.md').read_bytes(), b'delta\nbeta\n')

    def test_overlapping_anchors_are_not_unique(self):
        path = self.write(raw=b'aaa')
        with self.assertRaises(NoteConflict):
            self.engine.note_edit(self.request('aa', 'x'))
        self.assertEqual(path.read_bytes(), b'aaa')

    def test_invalid_requests_are_errors_without_source_writes(self):
        path = self.write()
        good = self.request()
        cases = [[], {}, {'source': 'Threads.md'}, dict(good, expected_sha256=7),
                 dict(good, content='replacement'), dict(good, edits=[]),
                 dict(good, edits=[{}]), dict(good, edits=['bad']),
                 dict(good, edits=[{'old': '', 'new': 'x'}]),
                 dict(good, edits=[{'old': 'alpha', 'new': 1}]),
                 {'source': 'new.md', 'expected_sha256': None, 'edits': []}]
        for request in cases:
            with self.subTest(request=request), self.assertRaises(ValueError):
                self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    def test_an_edit_with_other_field_names_is_told_the_right_ones(self):
        path = self.write()
        with self.assertRaisesRegex(ValueError, r'nonempty old and string new \(fields: old, new\)$'):
            self.engine.note_edit(dict(self.request(), edits=[{'old_text': 'alpha', 'new_text': 'x'}]))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    def test_invalid_frontmatter_is_rejected_before_writing_or_consuming_idempotency(self):
        orig = b'---\ntitle: Alpha\nproject: alpha\nvisibility: internal\n---\nImportant decisions.\n'
        path = self.write('notes/alpha.md', orig)
        self.engine.sync()
        sha = self.engine.note_read('notes/alpha.md')['sha256']
        with self.assertRaises(ValueError):
            self.engine.note_edit({
                'source': 'notes/alpha.md', 'expected_sha256': sha,
                'edits': [{'old': 'visibility: internal', 'new': 'visibility: team'}],
                'idempotency_key': 'bad-vis-1',
            })
        with self.assertRaises(ValueError):
            self.engine.note_edit({
                'source': 'notes/alpha.md', 'expected_sha256': sha,
                'edits': [{'old': 'project: alpha', 'new': 'project: 2026'}],
            })
        with self.assertRaises(ValueError):
            self.engine.note_edit({
                'source': 'notes/gamma.md', 'expected_sha256': None,
                'content': '---\ntitle: Gamma\nfacts:\n  - a\n  - b\n---\nBody.\n',
            })
        self.assertEqual(path.read_bytes(), orig)
        self.assertFalse((self.vault / 'notes/gamma.md').exists())
        with self.engine.store._connect() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM markdown_sources WHERE source='notes/alpha.md'").fetchone()[0], 1)
        # Rejected edit must not consume its idempotency key.
        edited = self.engine.note_edit({
            'source': 'notes/alpha.md', 'expected_sha256': sha,
            'edits': [{'old': 'visibility: internal', 'new': 'visibility: private'}],
            'idempotency_key': 'bad-vis-1',
        })
        self.assertEqual(edited['status'], 'written')
        # Scalar string alias normalized to a list by sync remains accepted.
        aliased = self.engine.note_edit({
            'source': 'notes/alias.md', 'expected_sha256': None,
            'content': '---\ntitle: Alias\naliases: Ali\n---\nBody.\n',
        })
        self.assertEqual(aliased['status'], 'written')
        # The person's own header may be refused already: the text below it is still written, as before.
        old = self.write('notes/eski.md', b'---\nproject: 2026\n---\nBir.\n')
        with self.assertRaises(NotePartialWrite):
            self.engine.note_edit({
                'source': 'notes/eski.md', 'expected_sha256': self.engine.note_read('notes/eski.md')['sha256'],
                'edits': [{'old': 'Bir.', 'new': 'Iki.'}],
            })
        self.assertEqual(old.read_bytes(), b'---\nproject: 2026\n---\nIki.\n')

    def test_frontmatter_lone_surrogate_escape_rejected_before_writing_or_consuming_idempotency(self):
        orig = b'---\ntitle: Alpha\n---\nBody.\n'
        path = self.write('notes/alpha.md', orig)
        self.engine.sync()
        sha = self.engine.note_read('notes/alpha.md')['sha256']
        with self.assertRaisesRegex(ValueError, 'surrogate'):
            self.engine.note_edit({
                'source': 'notes/alpha.md', 'expected_sha256': sha,
                'idempotency_key': 'surrogate-yaml-1',
                'edits': [{'old': 'title: Alpha', 'new': 'title: "\\ud800"'}],
            })
        self.assertEqual(path.read_bytes(), orig)
        with self.engine.store._connect() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM markdown_sources WHERE source='notes/alpha.md'").fetchone()[0], 1)
        edited = self.engine.note_edit({
            'source': 'notes/alpha.md', 'expected_sha256': sha,
            'idempotency_key': 'surrogate-yaml-1',
            'edits': [{'old': 'title: Alpha', 'new': 'title: Beta'}],
        })
        self.assertEqual(edited['status'], 'written')

        for source, content in (
            ('notes/yaml_surrogate.md', '---\ntitle: "\\udc80"\n---\nBody.\n'),
            ('notes/json_surrogate.md', '---\n{"title": "\\ud800"}\n---\nBody.\n'),
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, 'surrogate'):
                    self.engine.note_edit({
                        'source': source, 'expected_sha256': None, 'content': content,
                    })
                self.assertFalse((self.vault / source).exists())

        emoji = self.engine.note_edit({
            'source': 'notes/valid_pair.md', 'expected_sha256': None,
            'content': '---\ntitle: "\\ud83d\\ude00"\n---\nBody.\n',
        })
        self.assertEqual(emoji['status'], 'written')

        old = self.write('notes/eski_surrogate.md', b'---\ntitle: "\\ud800"\n---\nBir.\n')
        with self.assertRaises(NotePartialWrite):
            self.engine.note_edit({
                'source': 'notes/eski_surrogate.md',
                'expected_sha256': self.engine.note_read('notes/eski_surrogate.md')['sha256'],
                'edits': [{'old': 'Bir.', 'new': 'Iki.'}],
            })
        self.assertEqual(old.read_bytes(), b'---\ntitle: "\\ud800"\n---\nIki.\n')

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
        import beyin_v3_notes as notes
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

    def test_external_write_before_and_after_replace_is_reported(self):
        import beyin_v3_sync as sync
        import beyin_v3_notes as notes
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

    def test_cli_sha_only_omits_content_and_preserves_exact_hash(self):
        raw = 'alpha\r\nçığ\n'.encode('utf-8')
        self.write(raw=raw)
        result = self.run_cli('note-read', None, 'Threads.md', '--sha-only')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            'source': 'Threads.md', 'exists': True,
            'sha256': hashlib.sha256(raw).hexdigest()})
        default = self.run_cli('note-read', None, 'Threads.md')
        self.assertEqual(json.loads(default.stdout)['content'], raw.decode('utf-8'))

    def test_cli_sha_only_missing_and_must_exist(self):
        result = self.run_cli('note-read', None, 'missing.md', '--sha-only')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            'source': 'missing.md', 'exists': False, 'sha256': None})
        result = self.run_cli('note-read', None, 'missing.md', '--sha-only', '--must-exist')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'error')

    def test_cli_sha_only_does_not_bypass_source_validation(self):
        self.write(raw=b'\xff')
        for source in ('Threads.md', '../outside.md'):
            result = self.run_cli('note-read', None, source, '--sha-only')
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)['status'], 'error')

    def test_cli_json_file_stdin_and_exit_codes(self):
        self.write()
        read = self.run_cli('note-read', None, 'Threads.md')
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(json.loads(read.stdout)['content'], 'alpha\nbeta\n')
        request = self.request()
        file = Path(self.temp.name) / 'request.json'
        file.write_text(json.dumps(request), encoding='utf-8-sig')
        done = self.run_cli('note-edit', None, '--file', str(file))
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(json.loads(done.stdout)['status'], 'written')
        stale = self.run_cli('note-edit', request, '--file', '-')
        self.assertEqual(stale.returncode, 2, stale.stderr + stale.stdout)
        self.assertEqual(json.loads(stale.stdout)['status'], 'conflict')
        error = self.run_cli('note-edit', {'source': '../bad.md'})
        self.assertEqual(error.returncode, 1)
        self.assertEqual(json.loads(error.stdout)['status'], 'error')

    def test_installed_entry_ships_helper_and_keeps_json_in_human_mode(self):
        installed = run_installer(self.vault, self.state, dict(os.environ, BEYIN_V3_NO_SPAWN='1'),
                                  timeout=40, text=True)
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        self.assertTrue((self.vault / '.claude/scripts/beyin_v3_notes.py').is_file())
        source = 'proje/Journal.md'
        request = {'source': source, 'expected_sha256': None, 'content': 'new journal\r\n'}
        def run(*args, payload=None):
            return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args],
                                  input=json.dumps(payload) if payload else None,
                                  capture_output=True, text=True, encoding='utf-8',
                                  env=os.environ.copy(), timeout=30)
        result = run('note-edit', '--human', '--file', '-', payload=request)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'written')
        read = run('note-read', source, '--human')
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual(json.loads(read.stdout)['content'], request['content'])
        sha = run('note-read', source, '--sha-only', '--human')
        self.assertEqual(sha.returncode, 0, sha.stderr)
        expected = json.loads(read.stdout)
        del expected['content']
        self.assertEqual(json.loads(sha.stdout), expected)
        stale = run('note-edit', '--file', '-', payload=request)
        self.assertEqual(stale.returncode, 2, stale.stdout + stale.stderr)
        self.assertEqual(json.loads(stale.stdout)['status'], 'conflict')

    def test_local_backup_and_lock_are_git_ignored_in_existing_vault(self):
        done = subprocess.run(['git', 'init', str(self.vault)], capture_output=True, timeout=10, env=inherited_env())
        self.assertEqual(done.returncode, 0, done.stderr)
        self.write()
        result = self.engine.note_edit(self.request())
        for source in (LOCAL_DIRECTORY + '/writer.lock', result['backup'],
                       LOCAL_DIRECTORY + '/request.json'):
            ignored = subprocess.run(['git', '-C', str(self.vault), 'check-ignore', source],
                                     capture_output=True, timeout=10, env=inherited_env())
            self.assertEqual(ignored.returncode, 0, ignored.stderr)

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

    def test_only_successful_write_with_session_calls_marker(self):
        self.write()
        args = self.command('note-edit')[2:]
        def invoke(request):
            with patch.object(sys, 'stdin', io.StringIO(json.dumps(request))):
                return cli.main(args, return_result=True)
        self.assertEqual(invoke(self.request())[1], 0)
        self.assertFalse((self.state / 'receipt-reminders').exists())  # no session, no marker
        with patch.object(cli, 'mark_session_edit') as mark:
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
        # A local vault CLI write keeps the raw session identity.
        marker = self.run_cli('note-edit', self.request('merged', 'final'), cwd=self.vault)
        self.assertEqual(marker.returncode, 0, marker.stdout + marker.stderr)
        key = hashlib.sha256(b'synthetic-note-session').hexdigest()
        self.assertTrue((self.state / 'receipt-reminders' / (key + '.edited')).is_file())
        # The same successful write from an external project belongs to the bridge namespace.
        external = self.run_cli('note-edit', self.request('final', 'external'), cwd=ROOT)
        self.assertEqual(external.returncode, 0, external.stdout + external.stderr)
        external_id = json.dumps([str(ROOT.resolve()), 'synthetic-note-session'])
        external_key = hashlib.sha256(external_id.encode()).hexdigest()
        self.assertTrue((self.state / 'receipt-reminders' / (external_key + '.edited')).is_file())

    def test_antigravity_conversation_id_note_edit_marks_edited_cli_knowledge_and_bridge(self):
        self.write()
        self.write('knowledge/concepts/ag-note.md', b'# Concept\nold body\n')
        os.environ['ANTIGRAVITY_CONVERSATION_ID'] = 'ag-conv-note-edit'
        # Unchanged edit must not create markers.
        unchanged = self.run_cli('note-edit', self.request('alpha', 'alpha'), cwd=self.vault)
        self.assertEqual(unchanged.returncode, 0, unchanged.stdout + unchanged.stderr)
        self.assertEqual(json.loads(unchanged.stdout)['status'], 'unchanged')
        key = hashlib.sha256(b'ag-conv-note-edit').hexdigest()
        reminders = self.state / 'receipt-reminders'
        self.assertFalse((reminders / (key + '.edited')).exists())
        self.assertFalse((reminders / (key + '.cli')).exists())
        # Written edit inside vault records both .edited and .cli without knowledge flag.
        written = self.run_cli('note-edit', self.request('alpha', 'ALPHA'), cwd=self.vault)
        self.assertEqual(written.returncode, 0, written.stdout + written.stderr)
        self.assertEqual(json.loads(written.stdout)['status'], 'written')
        self.assertTrue((reminders / (key + '.cli')).is_file())
        edited = json.loads((reminders / (key + '.edited')).read_text(encoding='utf-8'))
        self.assertIn('at', edited)
        self.assertNotIn('knowledge', edited)
        # Editing a distilled concept note adds knowledge=True to the same marker.
        k_req = self.request('old body', 'new body', source='knowledge/concepts/ag-note.md')
        k_written = self.run_cli('note-edit', k_req, cwd=self.vault)
        self.assertEqual(k_written.returncode, 0, k_written.stdout + k_written.stderr)
        self.assertIs(json.loads((reminders / (key + '.edited')).read_text(encoding='utf-8')).get('knowledge'), True)
        # An edit from an external project cwd uses the [str(cwd), conv_id] bridge namespace.
        external = self.run_cli('note-edit', self.request('ALPHA', 'EXTERNAL'), cwd=ROOT)
        self.assertEqual(external.returncode, 0, external.stdout + external.stderr)
        external_id = json.dumps([str(ROOT.resolve()), 'ag-conv-note-edit'])
        external_key = hashlib.sha256(external_id.encode('utf-8')).hexdigest()
        self.assertTrue((reminders / (external_key + '.edited')).is_file())
        self.assertTrue((reminders / (external_key + '.cli')).is_file())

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
        from types import SimpleNamespace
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

    def test_note_read_and_edit_under_index_excluded_directory(self):
        """note-read and note-edit allow reading and modifying notes in index-excluded directories (#468)."""
        archive_dir = self.vault / '📦 900-Archive'
        archive_dir.mkdir(parents=True, exist_ok=True)
        note = archive_dir / 'Arşiv.md'
        note.write_text('# Arşiv\nEski proje durumu: aktif.\n', encoding='utf-8')

        # Configure 📦 900-Archive as excluded in state/index.json
        (self.state / 'index.json').write_text(
            json.dumps({'schema': 1, 'excluded_dirs': ['📦 900-Archive']}),
            encoding='utf-8'
        )

        # 1. note-read must succeed and return content and sha256
        read_res = self.engine.note_read('📦 900-Archive/Arşiv.md')
        self.assertEqual(read_res['source'], '📦 900-Archive/Arşiv.md')
        self.assertIn('Eski proje durumu: aktif.', read_res['content'])

        # 2. note-edit must succeed and update the note on disk safely
        edit_req = {
            'source': '📦 900-Archive/Arşiv.md',
            'expected_sha256': read_res['sha256'],
            'edits': [{'old': 'aktif', 'new': 'bırakıldı'}]
        }
        edit_res = self.engine.note_edit(edit_req)
        self.assertEqual(edit_res['status'], 'written')
        self.assertIn('bırakıldı', note.read_text(encoding='utf-8'))

        # 3. Sensitive directories (🔐 Kasa) must still be strictly refused
        kasa_dir = self.vault / '🔐 Kasa'
        kasa_dir.mkdir(parents=True, exist_ok=True)
        (kasa_dir / 'Gizli.md').write_text('# Gizli\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'sensitive directory'):
            self.engine.note_read('🔐 Kasa/Gizli.md')
        with self.assertRaisesRegex(ValueError, 'sensitive directory'):
            self.engine.note_edit({'source': '🔐 Kasa/Gizli.md', 'expected_sha256': None, 'content': '# X'})



    def test_a_captured_file_outside_the_index_is_edited_without_a_false_failure(self):
        copy = self.write('Yakala/dosyalar/rapor.md', 'Eski satır.\n'.encode())
        request = dict(self.request('Eski', 'Yeni', 'Yakala/dosyalar/rapor.md'), idempotency_key='rapor-1')
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        self.assertTrue(self.engine.note_edit(request)['idempotent'])
        self.assertEqual(copy.read_bytes(), 'Yeni satır.\n'.encode())
        self.assertEqual(self.engine.sync()['indexed'], 0)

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
        cases = (('new lone surrogate \ud800', r'content is not valid UTF-8: unpaired surrogate U\+D800 at character 19'),
                 ('x ' + split, r'surrogate pair U\+D83D U\+DE00 instead of U\+1F600 at character 2'),
                 ('\ude00\ud83d', r'unpaired surrogate U\+DE00 at character 0'))
        for content, message in cases:
            with self.subTest(content=ascii(content)):
                with self.assertRaisesRegex(Utf8InputError, message):
                    self.engine.note_edit({'source': 'broken.md', 'expected_sha256': None, 'content': content})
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
        cases = ((('note-edit',), raw_json, cesu_message),
                 (('note-edit', '--file', str(request_file)), None, cesu_message),
                 (('note-edit',), lone.encode('ascii'), r'content is not valid UTF-8: unpaired surrogate U\+D800'),
                 (('note-edit',), escaped_source.encode('ascii'),
                  r'source is not valid UTF-8: CESU-8 encoded U\+1F600 .*\(undecodable input bytes\)'),
                 (('note-create',), created.encode('ascii'), r'metadata\.facts\.k is not valid UTF-8'),
                 (('note-create',), b'{"source": "notes/a.md", "text": "x \xed\xb0\x80"}',
                  r'JSON input is not valid UTF-8: encoded lone surrogate U\+DC00'))
        for args, data, message in cases:
            with self.subTest(args=args, data=data):
                done = self.run_raw(*args, data=data)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                # Note JSON commands answer on stdout; note-create reports errors on stderr.
                output = json.loads(done.stdout if args[0] == 'note-edit' else done.stderr)
                self.assertEqual(output['error'], 'Utf8InputError')
                self.assertRegex(output['message'], message)
                self.assertNotIn(b'Traceback', done.stderr)
        # A source argument: Windows passes UTF-16 with unpaired surrogates as they are,
        # POSIX passes undecodable bytes as U+DC80..U+DCFF.
        for source in ('\ud800.md', '\udced\udca0\udcbd\udced\udcb8\udc80.md'):
            with self.subTest(source=ascii(source)):
                result, code = cli.main(self.command('note-read', source)[2:], return_result=True)
                self.assertEqual((code, result['status'], result['error']), (1, 'error', 'Utf8InputError'))
        if os.name != 'nt':
            done = self.run_raw('note-read', cesu + b'.md')
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            output = json.loads(done.stdout)
            self.assertEqual(output['error'], 'Utf8InputError')
            self.assertRegex(output['message'], r'source is not valid UTF-8: CESU-8 encoded U\+1F600')
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(list(self.state.glob('markdown-journal/*')), [])

    def test_nul_bytes_are_rejected_on_write_but_existing_corrupt_notes_can_be_repaired(self):
        # 1. Creating via note-edit (content or text) or note-create (text or metadata) rejects NUL
        for req, pattern in (
            ({'source': 'new.md', 'expected_sha256': None, 'content': 'ok \x003_file.json\n'}, r'content .*NUL'),
            ({'source': 'new-text.md', 'expected_sha256': None, 'text': 'ok \x003_file.json\n'}, r'text .*NUL'),
        ):
            with self.subTest(req=req):
                with self.assertRaisesRegex(ValueError, pattern):
                    self.engine.note_edit(req)
        with self.assertRaisesRegex(ValueError, r'text .*NUL'):
            self.engine.note_create('notes/bad-nul.md', 'body \x00 end')
        with self.assertRaisesRegex(ValueError, r'metadata\.title .*NUL'):
            self.engine.note_create('notes/bad-nul.md', 'body', {'title': 'bad\x00title'})

        # CLI path returns exit 1 with clean JSON error and no traceback
        for args, payload in (
            (('note-edit',), json.dumps({'source': 'new.md', 'expected_sha256': None, 'content': 'a\x00b'})),
            (('note-create',), json.dumps({'source': 'notes/bad-nul.md', 'text': 'a\x00b'})),
        ):
            with self.subTest(cli=args):
                done = self.run_raw(*args, data=payload.encode('utf-8'))
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                out = json.loads(done.stdout if args[0] == 'note-edit' else done.stderr)
                self.assertEqual(out['error'], 'ValueError')
                self.assertIn('NUL', out['message'])
                self.assertNotIn(b'Traceback', done.stderr)
        self.assertEqual(list(self.vault.iterdir()), [])
        self.assertEqual(list(self.state.glob('markdown-journal/*')), [])

        # 2. Editing an existing note with NUL in edits[].new is rejected without changing bytes
        path = self.write(raw=b'alpha\nbeta\n')
        with self.assertRaisesRegex(ValueError, r'edits\[0\]\.new .*NUL'):
            self.engine.note_edit(self.request('alpha', 'alpha\x00'))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

        # 3. Repairing a previously corrupted note: NUL is allowed in edits[].old when new is clean
        corrupt = self.write('corrupt.md', raw=b'before \x003_file.json\nafter\n')
        read_back = self.engine.note_read('corrupt.md')
        self.assertIn('\x00', read_back['content'])
        repaired = self.engine.note_edit({
            'source': 'corrupt.md',
            'expected_sha256': read_back['sha256'],
            'edits': [{'old': 'before \x003_file.json', 'new': 'before 03_file.json'}],
        })
        self.assertEqual(repaired['status'], 'written')
        self.assertEqual(corrupt.read_bytes(), b'before 03_file.json\nafter\n')

    def test_invalid_timeouts_are_rejected(self):
        from beyin_v3_notes import locked
        cases = [float('nan'), float('inf'), float('-inf'), True, -1, -5.0, '15', None]
        for timeout in cases:
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    with locked(self.engine, timeout=timeout):
                        pass

    def test_crlf_note_edit_adapts_lf_anchors_and_replacements_preserving_bom(self):
        original = b'\xef\xbb\xbf# List\r\n- bread\r\n'
        path = self.write(raw=original)
        # Step 1 (#951): single-line old + multi-line LF new must keep pure CRLF (0 lone LF).
        first = self.engine.note_edit(self.request('- bread', '- bread\n- butter\n- milk'))
        self.assertEqual(first['status'], 'written')
        after_first = path.read_bytes()
        self.assertEqual(after_first, b'\xef\xbb\xbf# List\r\n- bread\r\n- butter\r\n- milk\r\n')
        self.assertNotIn(b'\n', after_first.replace(b'\r\n', b''))

        # Step 2 (#951): subsequent multi-line LF old + LF new matches CRLF lines and preserves BOM.
        second = self.engine.note_edit(
            self.request('- bread\n- butter', '- sourdough\n- salted butter')
        )
        self.assertEqual(second['status'], 'written')
        after_second = path.read_bytes()
        self.assertEqual(after_second, b'\xef\xbb\xbf# List\r\n- sourdough\r\n- salted butter\r\n- milk\r\n')
        self.assertNotIn(b'\n', after_second.replace(b'\r\n', b''))

        # Step 3: leading-LF anchor in a CRLF file must not split CRLF into CR+CRLF.
        third = self.engine.note_edit(self.request('\n- milk', '\n- oat milk'))
        self.assertEqual(third['status'], 'written')
        after_third = path.read_bytes()
        self.assertEqual(after_third, b'\xef\xbb\xbf# List\r\n- sourdough\r\n- salted butter\r\n- oat milk\r\n')
        self.assertNotIn(b'\r\r\n', after_third)
        self.assertNotIn(b'\n', after_third.replace(b'\r\n', b''))

        # Step 4: LF no-op edit on a CRLF file reports unchanged and adds no backup.
        backups_before = list((self.vault / LOCAL_DIRECTORY / 'backups').glob('*.json'))
        noop = self.engine.note_edit(self.request('- sourdough\n- salted butter', '- sourdough\n- salted butter'))
        self.assertEqual(noop['status'], 'unchanged')
        self.assertEqual(path.read_bytes(), after_third)
        self.assertEqual(list((self.vault / LOCAL_DIRECTORY / 'backups').glob('*.json')), backups_before)

    def test_crlf_note_edit_batch_and_mixed_line_endings(self):
        # Sequential edits in one request stay pure CRLF when edit 2 matches lines added by edit 1.
        path = self.write(raw=b'# List\r\n- bread\r\n')
        request = {
            'source': 'Threads.md',
            'expected_sha256': self.engine.note_read('Threads.md')['sha256'],
            'edits': [
                {'old': '- bread', 'new': '- bread\n- butter'},
                {'old': '- bread\n- butter', 'new': '- bread\n- butter\n- milk'},
            ],
        }
        self.assertEqual(self.engine.note_edit(request)['status'], 'written')
        written = path.read_bytes()
        self.assertEqual(written, b'# List\r\n- bread\r\n- butter\r\n- milk\r\n')
        self.assertNotIn(b'\n', written.replace(b'\r\n', b''))

        # Pre-existing mixed file: exact LF anchor matches and exact no-op leaves bytes untouched.
        mixed = b'# Header\r\n- bread\n- butter\r\n- keep\n'
        path = self.write(source='Mixed.md', raw=mixed)
        self.assertEqual(
            self.engine.note_edit(self.request('- bread\n- butter', '- bread\n- butter', source='Mixed.md'))['status'],
            'unchanged',
        )
        self.assertEqual(path.read_bytes(), mixed)
        self.assertEqual(
            self.engine.note_edit(self.request('- bread\n- butter', '- bread\n- jam', source='Mixed.md'))['status'],
            'written',
        )
        self.assertEqual(path.read_bytes(), b'# Header\r\n- bread\r\n- jam\r\n- keep\n')

    def test_lf_only_note_edit_preserves_pure_lf_bytes(self):
        original = b'# List\n- bread\n- butter\n'
        path = self.write(raw=original)
        first = self.engine.note_edit(self.request('- bread', '- bread\n- milk'))
        self.assertEqual(first['status'], 'written')
        self.assertEqual(path.read_bytes(), b'# List\n- bread\n- milk\n- butter\n')
        self.assertNotIn(b'\r', path.read_bytes())

        second = self.engine.note_edit(self.request('- bread\n- milk', '- sourdough\n- oat milk'))
        self.assertEqual(second['status'], 'written')
        self.assertEqual(path.read_bytes(), b'# List\n- sourdough\n- oat milk\n- butter\n')
        self.assertNotIn(b'\r', path.read_bytes())

    def test_anchor_conflict_distinguishes_missing_from_repeated_occurrences(self):
        # Missing anchor (0 occurrences) on LF and CRLF notes.
        lf_path = self.write(source='LF.md', raw=b'alpha\nbeta\n')
        with self.assertRaisesRegex(NoteConflict, r'edit anchor not found; must occur exactly once'):
            self.engine.note_edit(self.request('missing\nanchor', 'x', source='LF.md'))
        self.assertEqual(lf_path.read_bytes(), b'alpha\nbeta\n')

        crlf_path = self.write(source='CRLF.md', raw=b'alpha\r\nbeta\r\n')
        with self.assertRaisesRegex(NoteConflict, r'edit anchor not found; must occur exactly once'):
            self.engine.note_edit(self.request('alpha\ngamma', 'x', source='CRLF.md'))
        self.assertEqual(crlf_path.read_bytes(), b'alpha\r\nbeta\r\n')

        # Repeated anchor (2 and 3 occurrences), including CRLF normalized and overlapping matches.
        self.write(source='Dup2.md', raw=b'alpha\r\nbeta\r\nalpha\r\nbeta\r\n')
        with self.assertRaisesRegex(NoteConflict, r'edit anchor occurs 2 times; must occur exactly once'):
            self.engine.note_edit(self.request('alpha\nbeta', 'x', source='Dup2.md'))

        self.write(source='Dup3.md', raw=b'- item\n- item\n- item\n')
        with self.assertRaisesRegex(NoteConflict, r'edit anchor occurs 3 times; must occur exactly once'):
            self.engine.note_edit(self.request('- item', '- done', source='Dup3.md'))

        self.write(source='Overlap.md', raw=b'aaa')
        with self.assertRaisesRegex(NoteConflict, r'edit anchor occurs 2 times; must occur exactly once'):
            self.engine.note_edit(self.request('aa', 'x', source='Overlap.md'))

        self.write(source='OverlapCRLF.md', raw=b'x\r\nx\r\nx\r\n')
        with self.assertRaisesRegex(NoteConflict, r'edit anchor occurs 2 times; must occur exactly once'):
            self.engine.note_edit(self.request('x\nx', 'y', source='OverlapCRLF.md'))
        self.assertFalse((self.vault / LOCAL_DIRECTORY / 'backups').exists())

    def test_crlf_anchor_counts_every_line_ending_spelling(self):
        # In a note with CRLF endings an LF anchor means "these lines": a bare-LF copy left by an
        # older LF edit and a CRLF copy are both occurrences, so neither wins silently (#951).
        cases = (
            ('Ambiguous.md', b'# A\r\n- x\n- y\r\n# B\r\n- x\r\n- y\r\n', '- x\n- y', 2),
            ('Lead.md', b'a\r\nb\nb\r\n', '\nb', 2),
            ('Spelled.md', b'p\r\nq\r\np\nq\n', 'p\r\nq', 2),
        )
        for source, raw, old, count in cases:
            with self.subTest(source=source):
                path = self.write(source=source, raw=raw)
                with self.assertRaisesRegex(NoteConflict, 'edit anchor occurs %d times' % count):
                    self.engine.note_edit(self.request(old, 'z', source=source))
                self.assertEqual(path.read_bytes(), raw)

        # An anchor spanning a CRLF and a bare-LF ending (a note mixed by 3.18.0) still matches,
        # and the replacement takes CRLF endings, healing that span.
        path = self.write(source='Span.md', raw=b'- apples\r\n- bread\n- butter\r\n- tea\r\n')
        result = self.engine.note_edit(self.request('- apples\n- bread\n- butter', '- fruit\n- dairy',
                                                    source='Span.md'))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(path.read_bytes(), b'- fruit\r\n- dairy\r\n- tea\r\n')
        self.assertNotIn(b'\r\r\n', path.read_bytes())

    def test_whole_note_replacement_in_crlf_note_keeps_requested_bytes(self):
        # Internal writers (mutation queue, checkpoint, chat trace, homepages) replace the whole
        # note and then verify or replay their exact bytes; only partial edits adapt endings.
        raw = b'# Title\r\n\r\nbefore\r\n'
        path = self.write(source='Whole.md', raw=raw)
        content = self.engine.note_read('Whole.md')['content']
        replacement = '---\n{}\n---\nafter\nsecond\n'
        result = self.engine.note_edit(self.request(content, replacement, source='Whole.md'))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(path.read_bytes(), replacement.encode('utf-8'))

    def test_whole_note_anchor_in_long_crlf_note_skips_the_line_ending_scan(self):
        # The lookahead scan took seconds on a long repetitive CRLF note (20k equal lines); the
        # whole-note anchor of the internal writers is found directly, with the same result.
        import beyin_v3_notes
        for text in ('same line\r\n' * 20000, '\r\n' * 20000, 'a\r\nb\nc\r', '\r\n'):
            with self.subTest(size=len(text)):
                with patch.object(beyin_v3_notes.re, 'finditer', side_effect=AssertionError('scanned')):
                    self.assertEqual(beyin_v3_notes._anchor_matches(text, text, True), [(0, len(text))])
                    self.assertEqual(beyin_v3_notes._anchor_matches(text, text, False), [(0, len(text))])
        raw = ('- item\r\n' * 20000).encode('utf-8')
        path = self.write(source='Long.md', raw=raw)
        result = self.engine.note_edit(self.request(raw.decode('utf-8'), '# Done\n', source='Long.md'))
        self.assertEqual(result['status'], 'written')
        self.assertEqual(path.read_bytes(), b'# Done\n')

    def test_line_ending_grid_matches_lf_semantics(self):
        # Invariants over a fixed grid, checked in-process on the matcher and end to end:
        # 1. a note without CRLF is searched exactly as before (literal, overlapping, byte for byte);
        # 2. a pure CRLF note behaves as its LF form edited with LF old/new, then written as CRLF.
        from beyin_v3_notes import _anchor_matches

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
                    writes += expected not in (None, text)
                    conflicts += expected is None
                    triggered += '\r\n' in after and '\n' in old
                    check(text, edits, expected)
        # Not vacuous: both outcomes, and many second edits run after a CRLF entered the text.
        self.assertGreater(writes, 150)
        self.assertGreater(conflicts, 20)
        self.assertGreater(triggered, 100)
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
