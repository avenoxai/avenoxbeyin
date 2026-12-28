"""Write log through an installed vault: the installed CLI and the real hook worker (#771 item 4, #967, #968)."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
import unittest
from v3_in_process import as_text, run_here
from v3_package_helpers import HANG_GUARD, INSTALLER, ROOT, ScratchDirectory, install, isolated_env, run_python
from v3_write_log_test import session_key
from v3_update_test import PreparedFolder

# Loaded only by a child that names this folder in PYTHONPATH: it slows the reads of one note,
# as a slow or remote disk would, without touching the installed runtime.
SLOW_READ = '''
import os, pathlib, sys
_real = pathlib.Path.read_bytes
def read_bytes(self):
    if self.name == os.environ.get('SLOW_NOTE'):
        pathlib.Path(os.environ['READER_READY']).touch()
        sys.stdin.buffer.read()  # The parent closes the pipe after the write.
    return _real(self)
pathlib.Path.read_bytes = read_bytes
'''


class InstalledWriteLogTest(unittest.TestCase):
    separate_process = False

    @classmethod
    def setUpClass(cls):
        temp = ScratchDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.env = isolated_env(cls.root / 'home')
        cls.vault, cls.state = cls.install('vault')
        cls.prepared = PreparedFolder(cls.root)

    @classmethod
    def install(cls, name):
        vault, state = cls.root / name, cls.root / (name + '-state')
        vault.mkdir()
        done = install(vault, state, cls.env)
        if done.returncode:
            raise AssertionError(done.stderr)
        return vault, state

    def setUp(self):
        self.prepared.restore()

    def rebind(self, vault, state, *args, code=0):
        result = run_python(INSTALLER, ['--vault', vault, '--state', state, '--rebind-state', *args], ROOT, self.env)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr

    def cli(self, *args, request=None, session=None, vault=None, cwd=None, env=None):
        vault = vault or self.vault
        environment = self.env | (env or {})
        if session:
            environment['CLAUDE_CODE_SESSION_ID'] = session
        # Keep a real process for tests about independent readers and writer deadlines.
        runner = run_python if self.separate_process else run_here
        done = as_text(runner(vault / 'beyin.py', args, cwd or vault, environment, request))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def json(self, *args, **kwargs):
        return json.loads(self.cli(*args, **kwargs).stdout)

    def create(self, source, text, session=None, **kwargs):
        return self.cli('note-create', '--file', '-', request={'source': source, 'text': text}, session=session, **kwargs)

    def receipt(self, event_id, refs, session, **kwargs):
        return self.json('receipt', '--harness', 'claude', '--file', '-', session=session,
                         request={'event_id': event_id, 'summary': 'synthetic work', 'refs': refs}, **kwargs)

    def hook(self, *args, payload=None):
        flags = ['--vault', self.vault, '--state', self.state, '--harness', 'claude', *args]
        result = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py', flags, self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)

    def observed(self, source, session, tool='Write'):
        self.hook(payload=dict(hook_event_name='PostToolUse', session_id=session, cwd=str(self.vault),
                               tool_name=tool, tool_input=dict(file_path=str(source))))

    def test_a_slow_reader_never_blocks_a_note_write(self):
        self.separate_process = True
        self.create('notes/slow.md', 'slow body', session='reader-s')
        inject = self.root / 'inject'
        inject.mkdir()
        (inject / 'sitecustomize.py').write_text(SLOW_READ, encoding='utf-8')
        ready = self.root / 'reader-ready'
        # Keep hashing suspended until the independent write finishes.
        reader = subprocess.Popen([sys.executable, str(self.vault / 'beyin.py'), 'session-writes', '--session', 'reader-s'],
                                  cwd=str(self.vault), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True,
                                  env=dict(self.env, PYTHONPATH=str(inject), SLOW_NOTE='slow.md',
                                           READER_READY=str(ready)))
        self.addCleanup(reader.kill)
        deadline = time.monotonic() + 30
        while not ready.exists() and reader.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(ready.exists(), 'reader did not reach the slow note')
        self.assertIsNone(reader.poll(), 'the reader should still be hashing the slow note')
        started = time.monotonic()
        self.create('notes/during.md', 'written while the reader hashes')
        self.assertLess(time.monotonic() - started, 8)
        out, err = reader.communicate(timeout=120)
        self.assertEqual(reader.returncode, 0, err)
        self.assertEqual([row['source'] for row in json.loads(out)['writes']], ['notes/slow.md'])

    @unittest.skipIf(os.name == 'nt', 'Windows does not remove the working directory of a running process')
    def test_a_receipt_whose_project_key_is_lost_stays_unknown(self):
        self.create('notes/local.md', 'inside the vault', session='shared-raw')
        project = self.root / 'project'
        project.mkdir()
        # Remove the actual cwd after chdir, restoring the test runner's directory on exit.
        args = ['receipt', '--harness', 'claude', '--file', '-']
        payload = dict(event_id='lost-project', summary='synthetic', refs=['notes/local.md'])
        done = run_here(self.vault / 'beyin.py', args, project, dict(self.env, CLAUDE_CODE_SESSION_ID='shared-raw'),
                        payload, prepare=project.rmdir)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual((result['status'], result['evidence']['status']), ('succeeded', 'unknown'))

    def test_a_log_of_another_vault_is_never_read_and_a_rebind_keeps_its_own(self):
        self.create('notes/same.md', 'identical body', session='writer')
        other, other_state = self.install('other')
        self.create('notes/same.md', 'identical body', vault=other)
        shutil.copyfile(self.state / 'writes.sqlite3', other_state / 'writes.sqlite3')  # a restored copy
        result = self.json('session-writes', '--source', 'notes/same.md', vault=other)
        self.assertEqual((result['log'], result['writes']), ('unavailable', []))
        receipt = self.receipt('copied-log', ['notes/same.md'], 'writer', vault=other)
        self.assertEqual(receipt['evidence']['status'], 'unknown')
        # The supported move: the index and its log follow the vault to its new root.
        moved = self.root / 'moved'
        os.replace(self.vault, moved)
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as locked:
            locked.execute('BEGIN EXCLUSIVE')
            self.assertIn(b'retry', self.rebind(moved, self.state, '--version', '3.0.0', code=1))
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0], str(self.vault))
        self.rebind(moved, self.state, '--version', '3.0.0')
        result = self.json('session-writes', '--source', 'notes/same.md', vault=moved.resolve())
        self.assertEqual((result['log'], len(result['writes'])), ('present', 1))

    def test_restoring_a_log_after_reinstall_at_the_same_root_cannot_verify_a_receipt(self):
        self.create('notes/same.md', 'identical body', session='writer')
        self.state.rename(self.root / 'old-state')
        self.vault.rename(self.root / 'old-vault')
        self.install('vault')
        self.create('notes/same.md', 'identical body')
        shutil.copyfile(self.root / 'old-state/writes.sqlite3', self.state / 'writes.sqlite3')
        result = self.json('session-writes', '--source', 'notes/same.md')
        self.assertEqual((result['log'], result['writes']), ('unavailable', []))
        receipt = self.receipt('restored-log', ['notes/same.md'], 'writer')
        self.assertEqual(receipt['evidence']['status'], 'unknown')

    def test_index_recovery_logs_new_writes_and_index_rollback_reads_only_its_own_log(self):
        self.create('notes/original.md', 'original', session='original-writer')
        original_log = self.state / 'writes.sqlite3'
        original_bytes = original_log.read_bytes()
        index = self.state / 'memory.sqlite3'
        original_index = self.root / 'original-index.sqlite3'
        index.rename(original_index)

        with closing(sqlite3.connect(original_log)) as locked:
            locked.execute('BEGIN EXCLUSIVE')
            self.create('notes/rebuilt.md', 'rebuilt', session='fresh-writer')
            rows = self.json('session-writes', '--session', 'fresh-writer')['writes']
            self.assertEqual([r['source'] for r in rows], ['notes/rebuilt.md'])
            self.assertEqual(self.json('session-writes', '--session', 'original-writer')['writes'], [])
            self.assertEqual(self.receipt('fresh', ['notes/rebuilt.md'], 'fresh-writer')['evidence']['status'], 'verified')
        self.assertEqual(original_log.read_bytes(), original_bytes)

        rebuilt_index = self.root / 'rebuilt-index.sqlite3'
        index.rename(rebuilt_index)
        original_index.rename(index)
        rows = self.json('session-writes', '--session', 'original-writer')['writes']
        self.assertEqual([r['source'] for r in rows], ['notes/original.md'])
        self.assertEqual(self.json('session-writes', '--session', 'fresh-writer')['writes'], [])

        index.rename(original_index)
        rebuilt_index.rename(index)
        moved = self.root / 'recovered-move'
        self.vault.rename(moved)
        with closing(sqlite3.connect(original_log)) as locked:
            locked.execute('BEGIN EXCLUSIVE')
            self.rebind(moved, self.state)
        rows = self.json('session-writes', '--session', 'fresh-writer', vault=moved)['writes']
        self.assertEqual([r['source'] for r in rows], ['notes/rebuilt.md'])
        self.assertEqual(original_log.read_bytes(), original_bytes)

    def test_codex_and_opencode_shells_match_their_hook_keys(self):
        # OpenCode's shell tool exports the ID handed to the hook (#1385, #1487).
        for client, variable in (('codex', 'CODEX_THREAD_ID'), ('opencode', 'OPENCODE_SESSION_ID')):
            with self.subTest(client=client):
                self.separate_process = client == 'codex'
                raw = 'ses_' + client
                env, key = {variable: raw}, session_key(raw)
                source = 'notes/example.md' if client == 'codex' else 'notes/opencode.md'
                if client == 'codex':
                    edit = dict(source=source, expected_sha256=None, content='first body')
                else:
                    self.create(source, 'first body', env=env)
                    digest = hashlib.sha256((self.vault / source).read_bytes()).hexdigest()
                    edit = dict(source=source, expected_sha256=digest, edits=[dict(old='first body', new='second body')])
                self.json('note-edit', '--file', '-', env=env, request=edit)
                rows = self.json('session-writes', '--session-key', key, '--client', client)['writes']
                self.assertEqual([(r['source'], r['harness'], r['kind']) for r in rows],
                                 [(source, client, 'cli')] * (1 if client == 'codex' else 2))
                self.assertEqual(self.json('session-writes', '--harness', client, env=env)['writes'], rows)
                payload = dict(summary='synthetic', refs=[source])
                for event, fields in [('env', {}), ('hook', {'session': key})]:
                    result = self.json('receipt', '--harness', client, '--file', '-', env=env,
                                       request=dict(payload, event_id=client + event, **fields))
                    evidence = result['evidence']
                    self.assertEqual((evidence['status'], evidence['refs']), ('verified', {source: 'written'}))
        for name, extra, expected in [('nested', dict(CLAUDE_CODE_SESSION_ID='outer'), 'verified'),
                                      ('other', dict(OPENCODE_SESSION_ID='ses_other'), 'claim_only')]:
            result = self.json('receipt', '--harness', 'opencode', '--event-id', name, '--summary', 'synthetic',
                               '--ref', 'notes/opencode.md', env={'OPENCODE_SESSION_ID': 'ses_opencode'} | extra)
            self.assertEqual(result['evidence']['status'], expected)

    def test_an_omp_receipt_is_verified_only_by_the_write_of_its_own_shell(self):
        # OMP's shell exports PI_SESSION_ID, so its rows carry `pi`; its receipts say `omp` (#1736).
        self.create('notes/omp.md', 'written in OMP', env={'PI_SESSION_ID': 'omp-one'})
        self.create('notes/diger-istemci.md', 'written in Claude', session='omp-one')

        def evidence(event_id, harness, raw, ref='notes/omp.md'):
            return self.json('receipt', '--harness', harness, '--session', session_key(raw), '--event-id', event_id,
                             '--summary', 'synthetic', '--ref', ref, env={'PI_SESSION_ID': raw})['evidence']
        own = evidence('own', 'omp', 'omp-one')
        self.assertEqual((own['status'], own['refs']), ('verified', {'notes/omp.md': 'written'}))
        for name, harness, raw, ref in (('other session', 'omp', 'omp-two', 'notes/omp.md'),
                                        ('other client', 'claude', 'omp-one', 'notes/omp.md'),
                                        ('row of another client', 'omp', 'omp-one', 'notes/diger-istemci.md'),
                                        ('pi reads no claude row', 'pi', 'omp-one', 'notes/diger-istemci.md')):
            with self.subTest(name):
                self.assertEqual(evidence(name.replace(' ', '-'), harness, raw, ref)['status'], 'claim_only')
        # Without --session the receipt takes the ID of the OMP shell, never the one of an outer Claude Code.
        for name, env in (('bare', {}), ('nested', {'CLAUDE_CODE_SESSION_ID': 'outer'})):
            with self.subTest(name):
                bare = self.json('receipt', '--harness', 'omp', '--event-id', name, '--summary', 'synthetic', '--ref',
                                 'notes/omp.md', env=dict(env, PI_SESSION_ID='omp-one'))
                self.assertEqual(bare['evidence']['status'], 'verified')
        # The other readers of the log agree with the receipt.
        listed = self.json('session-writes', '--session-key', session_key('omp-one'), '--client', 'omp')['writes']
        self.assertEqual([(row['source'], row['harness']) for row in listed], [('notes/omp.md', 'pi')])
        self.assertEqual(self.json('session-writes', '--session-key', session_key('omp-two'), '--client', 'omp')['writes'], [])
        checkpoint = self.json('checkpoint', '--harness', 'omp', '--session', session_key('omp-one'), '--file', '-',
                               env={'PI_SESSION_ID': 'omp-one'}, request={'card': {'label': 'OMP', 'body': 'synthetic'}})
        self.assertEqual([note['source'] for note in checkpoint['touched']['notes']], ['notes/omp.md'])

    def test_opencode_bridge_verifies_a_write_after_cd_into_the_vault(self):
        project = self.root / 'outside'
        project.mkdir()
        self.cli('bridge', '--harness', 'opencode', '--project-root', str(project), '--install')
        bridge = json.loads((self.root / 'home/.config/opencode/beyin-v3-bridge.json').read_text(encoding='utf-8'))
        start = dict(hook_event_name='SessionStart', session_id='ses_project', cwd=str(project))
        opened = subprocess.run([bridge['python'], *bridge['command']], cwd=project, env=self.env,
                                input=json.dumps(start), text=True, encoding='utf-8', capture_output=True,
                                timeout=HANG_GUARD, check=True)
        key = json.loads(opened.stdout)['hookSpecificOutput']['additionalContext'].split('Receipt session=')[1][:24]
        env = {'OPENCODE_SESSION_ID': start['session_id']}
        self.create('notes/pompa.md', 'pompa testi', env=env)
        receipt = self.json('receipt', '--harness', 'opencode', '--session', key, '--event-id', 'project-write',
                            '--summary', 'pompa', '--ref', 'notes/pompa.md', cwd=project, env=env)
        self.assertEqual(receipt['evidence']['status'], 'verified')

    def test_nested_clients_do_not_attribute_writes_to_either_client(self):
        self.create('notes/seed.md', 'seed', session='seed')
        for inner in ('CODEX_THREAD_ID', 'OPENCODE_SESSION_ID'):
            for outer in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID', 'CODEX_THREAD_ID'):
                if inner != outer:
                    with self.subTest(inner=inner, outer=outer):
                        source = f'notes/{inner}-{outer}.md'
                        self.create(source, 'synthetic', env={outer: 'outer', inner: 'inner'})
                        self.assertEqual(self.json('session-writes', '--source', source)['writes'], [])

    def bridge_hook(self, event, cwd, session):
        """The installed global bridge command, run through the shell as Claude Code runs it."""
        settings = json.loads((self.root / 'home/.claude/settings.json').read_text(encoding='utf-8'))
        done = subprocess.run(settings['hooks'][event][0]['hooks'][0]['command'], shell=True, cwd=str(cwd), env=self.env,
                              input=json.dumps({'hook_event_name': event, 'session_id': session, 'cwd': str(cwd)}),
                              text=True, encoding='utf-8', capture_output=True, timeout=HANG_GUARD)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def bridged_start(self, cwd, session):
        text = self.bridge_hook('SessionStart', cwd, session)['hookSpecificOutput']['additionalContext']
        return text.split('Receipt session=')[1][:24]

    def bridged_projects(self):
        projects = self.root / 'projeler'
        mine, other = projects / 'Müşteri işi', projects / 'diğer'
        mine.mkdir(parents=True)
        other.mkdir()
        self.cli('bridge', '--harness', 'claude', '--project-root', str(projects), '--install')
        return mine, other

    def evidence(self, event_id, session_key, ref, **kwargs):
        return self.json('receipt', '--harness', 'claude', '--session', session_key, '--event-id', event_id,
                         '--summary', 'synthetic', '--ref', ref, **kwargs)['evidence']['status']

    def test_a_bridged_session_that_writes_from_the_vault_root_is_still_that_session(self):
        # #1738: `cd <vault> && beyin.py note-create` in a session opened in an outside project.
        mine, other = self.bridged_projects()
        key = self.bridged_start(mine, 'raw-one')
        self.create('notes/pompa.md', 'pompa testi', session='raw-one')
        reminder = self.bridge_hook('Stop', mine, 'raw-one')
        self.assertEqual(reminder.get('decision'), 'block')
        self.assertIn(key, reminder['reason'])
        self.assertEqual(self.evidence('from-vault', key, 'notes/pompa.md', session='raw-one'), 'verified')
        self.assertEqual(self.evidence('from-project', key, 'notes/pompa.md', session='raw-one', cwd=mine), 'verified')
        # No other session, project or client earns it.
        second = self.bridged_start(mine, 'raw-two')
        self.assertEqual(self.evidence('second', second, 'notes/pompa.md', session='raw-two'), 'claim_only')
        self.assertEqual(self.evidence('elsewhere', 'raw-one', 'notes/pompa.md', session='raw-one', cwd=other), 'claim_only')
        self.create('notes/codex-notu.md', 'codex', env={'CODEX_THREAD_ID': 'raw-one'})
        rows = self.json('session-writes', '--source', 'notes/codex-notu.md')['writes']
        self.assertEqual([(row['session'], row['harness']) for row in rows],
                         [(session_key('raw-one'), 'codex')])
        # A session the bridge never opened keeps the vault's own key.
        self.create('notes/yerel.md', 'yerel', session='raw-local')
        self.assertEqual(self.evidence('local', session_key('raw-local'), 'notes/yerel.md',
                                       session='raw-local'), 'verified')

    def test_a_bridged_session_resumed_inside_the_vault_uses_the_vault_key_again(self):
        mine, _ = self.bridged_projects()
        outside = self.bridged_start(mine, 'moved')
        self.hook(payload=dict(hook_event_name='SessionStart', session_id='moved', source='resume', cwd=str(self.vault)))
        self.create('notes/tasinan.md', 'kasada yazildi', session='moved')
        inside = session_key('moved')
        self.assertEqual(self.evidence('inside', inside, 'notes/tasinan.md', session='moved'), 'verified')
        self.assertEqual(self.evidence('outside', outside, 'notes/tasinan.md', session='moved'), 'claim_only')

    def test_implicit_nested_receipt_does_not_claim_a_prior_codex_write(self):
        source = 'notes/earlier.md'
        env = {'CODEX_THREAD_ID': 'outer-codex'}
        self.create(source, 'synthetic', env=env)
        env['CLAUDE_CODE_SESSION_ID'] = 'inner-claude'
        payload = {'summary': 'synthetic', 'refs': [source]}
        implicit = self.json('receipt', '--file', '-', env=env,
                             request=dict(payload, event_id='implicit'))
        self.assertEqual(implicit['evidence']['status'], 'unknown')
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            saved, = db.execute('SELECT payload FROM receipts WHERE id=?', ('implicit',)).fetchone()
        self.assertNotIn('session', json.loads(saved))
        named = self.json('receipt', '--harness', 'codex', '--file', '-', env=env,
                          request=dict(payload, event_id='named'))
        self.assertEqual(named['evidence']['status'], 'verified')

    def test_nested_antigravity_writes_never_verify_an_outer_clients_receipt(self):
        self.create('notes/seed.md', 'seed', session='seed')
        for harness, name in [('claude', 'CLAUDE_CODE_SESSION_ID'), ('pi', 'PI_SESSION_ID')]:
            with self.subTest(harness=harness):
                source = 'notes/nested-' + harness + '.md'
                outer = {name: 'outer-' + harness}
                self.create(source, 'nested', env=dict(outer, ANTIGRAVITY_CONVERSATION_ID='inner'))
                rows = self.json('session-writes', '--harness', harness, env=outer)['writes']
                self.assertEqual(rows, [])
                receipt = self.json('receipt', '--harness', harness, '--file', '-', env=outer,
                                    request={'event_id': 'nested-' + harness, 'summary': 'nested', 'refs': [source]})
                self.assertEqual(receipt['evidence']['status'], 'claim_only')

    def test_a_forked_state_cannot_attribute_a_write_made_after_the_fork(self):
        self.create('notes/seed.md', 'seed', session='writer')
        fork, fork_state = self.root / 'fork', self.root / 'fork-state'
        shutil.copytree(self.vault, fork, symlinks=True)
        shutil.copytree(self.state, fork_state)
        self.rebind(fork, fork_state)
        self.create('notes/same.md', 'identical body', session='after-fork')
        self.create('notes/same.md', 'identical body', vault=fork)
        shutil.copyfile(self.state / 'writes.sqlite3', fork_state / 'writes.sqlite3')
        result = self.json('session-writes', '--session', 'after-fork', vault=fork)
        self.assertEqual((result['log'], result['writes']), ('unavailable', []))

    def test_the_worker_drains_valid_entries_beside_a_malformed_write_fact(self):
        for name in ('kept', 'damaged'):
            path = self.vault / 'notes' / (name + '.md')
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'# ' + name.encode() + b'\n')
            self.observed(path, 'editor-' + name)
        damaged_key = session_key('notes/damaged.md')
        damaged = [p for p in (self.state / 'hook-queue').glob('*.json')
                   if json.loads(p.read_text(encoding='utf-8'))['writes'][0]['source'] == damaged_key]
        self.assertEqual(len(damaged), 1)
        entry = json.loads(damaged[0].read_text(encoding='utf-8'))
        entry['writes'] = [{'source': 'notes/damaged.md', 'sha256': 'private text'}, 'not a fact', None]
        damaged[0].write_text(json.dumps(entry), encoding='utf-8')
        self.hook('--drain-queue')
        self.assertEqual(list((self.state / 'hook-queue').glob('*.json')), [])
        kept = self.json('session-writes', '--session', 'editor-kept')
        self.assertEqual([(row['source'], row['kind']) for row in kept['writes']], [('notes/kept.md', 'editor')])
        self.assertEqual(self.json('session-writes', '--session', 'editor-damaged')['writes'], [])
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db:
            self.assertNotIn('private text', json.dumps(db.execute('SELECT * FROM write_log').fetchall()))

    def test_a_locked_log_costs_a_write_or_receipt_at_most_a_moment(self):
        self.separate_process = True
        self.create('notes/seed.md', 'seed', session='lock-s')
        started = time.monotonic()
        self.create('notes/free.md', 'written beside a free log', session='lock-s')
        self.receipt('free-log', ['notes/seed.md'], 'lock-s')
        unlocked = time.monotonic() - started  # the same two commands: what this machine needs anyway
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as holder:
            holder.execute('BEGIN EXCLUSIVE')
            started = time.monotonic()
            self.create('notes/locked.md', 'written beside a locked log', session='lock-s')
            receipt = self.receipt('locked-log', ['notes/seed.md'], 'lock-s')
            elapsed = time.monotonic() - started
        self.assertIn(b'beside a locked log', (self.vault / 'notes/locked.md').read_bytes())
        self.assertEqual((receipt['status'], receipt['evidence']['status']), ('succeeded', 'unknown'))
        # The index's busy timeout made these two wait about 33 seconds.
        self.assertLess(elapsed - unlocked, 8)

    def test_compaction_ages_out_receipt_contexts_too(self):
        self.create('notes/r.md', 'receipt target', session='context-s')
        for event_id in ('first', 'second'):
            self.receipt(event_id, ['notes/r.md'], 'context-s')
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db, db:
            db.execute('UPDATE receipt_write_context SET cutoff=cutoff-31*86400')
        self.assertEqual(self.json('state-compact', '--dry-run')['write_log_prunable'], 2)
        self.assertEqual(self.json('state-compact')['write_log_removed'], 2)
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipt_write_context').fetchone()[0], 0)

    def test_a_receipt_alone_creates_the_log_file_without_a_write_table(self):
        self.create('notes/plain.md', 'written outside any client')
        self.assertFalse((self.state / 'writes.sqlite3').exists())
        receipt = self.receipt('receipt-only', ['notes/plain.md'], 'only-a-receipt')
        self.assertEqual(receipt['evidence']['status'], 'unknown')
        self.assertEqual(self.json('session-writes', '--session', 'only-a-receipt')['log'], 'absent')

    def test_a_note_in_a_folder_named_by_finder_is_observed_and_proven_by_its_typed_name(self):
        # Finder stores ç as c + cedilla (NFD); a client and an agent type the composed letter (NFC).
        self.create('notes/duz.md', 'plain name', session='plain-s')
        stored, typed = (unicodedata.normalize(form, 'notes/Bahçe Düzeni/Sulama.md') for form in ('NFD', 'NFC'))
        (self.vault / stored).parent.mkdir()
        (self.vault / stored).write_bytes(b'# Sulama\n')
        if not (self.vault / typed).exists():
            self.skipTest('on this volume the two forms are different names')
        self.cli('sync')

        def edit(session, source):
            (self.vault / source).write_bytes(b'# Sulama\n' + session.encode() + b'\n')
            self.observed(self.vault / source, session, 'Edit')
            self.hook('--drain-queue')

        for number, (path, ref) in enumerate(((typed, typed), (stored, typed), (typed, stored))):
            session = f'editor-{number}'
            with self.subTest(path=ascii(path), ref=ascii(ref)):
                edit(session, path)
                writes = self.json('session-writes', '--session', session)['writes']
                self.assertEqual([(row['source'], row['kind']) for row in writes], [(stored, 'editor')])
                evidence = self.receipt(session, [ref], session)['evidence']
                self.assertEqual((evidence['status'], evidence['refs']), ('partial', {ref: 'observed'}))
        # The CLI writes by the typed name too; one such ref no longer hides the evidence of the other.
        current = hashlib.sha256((self.vault / stored).read_bytes()).hexdigest()
        self.cli('note-edit', '--file', '-', session='plain-s',
                 request={'source': typed, 'expected_sha256': current, 'edits': [{'old': '# Sulama', 'new': '# Damla sulama'}]})
        evidence = self.receipt('both', ['notes/duz.md', typed], 'plain-s')['evidence']
        self.assertEqual((evidence['status'], evidence['refs']),
                         ('verified', {'notes/duz.md': 'written', typed: 'written'}))

    def test_a_case_variant_editor_path_is_no_observation_rather_than_a_wrong_one(self):
        self.create('notes/İş Planı.md', 'plan body')
        spelled = self.vault / 'NOTES' / 'İş Planı.md'
        if not spelled.exists():
            self.skipTest('case-sensitive volume: the two spellings are different files')
        self.observed(spelled, 'case-s')
        entries = [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertTrue(entries)
        self.assertTrue(all('writes' not in entry for entry in entries))
        self.hook('--drain-queue')
        self.assertEqual(self.json('session-writes', '--session', 'case-s')['writes'], [])
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertGreater(db.execute('SELECT COUNT(*) FROM markdown_sources').fetchone()[0], 0)
        self.assertFalse((self.state / 'writes.sqlite3').exists())
        self.assertEqual(self.json('session-writes', '--source', 'notes/İş Planı.md')['writes'], [])


if __name__ == '__main__':
    unittest.main()
