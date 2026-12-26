"""Pending observations in a machine-local ledger, the user's decisions as notes (#94).

`observation add` keeps what the user showed in a session (the agent's one-line reading and the
user's exact words) as a pending row of `state/observations.jsonl`. `observation approve` or
`reject` writes one ordinary `kind: inference` note under notes/gozlemler/ and then appends the
decision row. Synthetic vaults only: the engine tests call the module, the CLI tests go through
the installed public entry point.
"""
from contextlib import closing
from datetime import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, clean_environ, isolated_env, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_observations as observations
from beyin_v3_sync import SyncEngine, parse, render
from beyin_v3_writelog import session_key

SESSION = hashlib.sha256(b'synthetic-client-session').hexdigest()[:24]
QUOTE = 'Please never send the weekly digest before Monday noon'
TEXT = 'Prefers the weekly digest after Monday noon'
OTHER = dict(kind='correction', text='Wants plain words, no jargon', quote='Stop using jargon with me')
FOLDER = 'notes/gozlemler'
UNKNOWN = 'unknown observation id'
NOT_PRIVATE = 'observation ledger cannot be made private to this user'
SECRET = 'token ghp_' + 'A1b2C3d4' * 4


def observation_id(session, kind, text, quote):
    return 'o-' + hashlib.sha256('\u0000'.join((session, kind, text, quote)).encode('utf-8')).hexdigest()[:12]


def note_of(ident):
    return f'{FOLDER}/{ident}.md'


class LedgerCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-observation-ledger-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'Synthetic Vault', self.root / 'state'
        self.vault.mkdir()
        self.ledger = self.state / 'observations.jsonl'

    def rows(self):
        if not self.ledger.exists():
            return []
        return [json.loads(line) for line in self.ledger.read_text(encoding='utf-8').splitlines() if line.strip()]

    def statuses(self):
        return [row['status'] for row in self.rows()]

    def stored(self):
        """Everything a refused command has to leave as it was."""
        return snapshot(self.vault), self.ledger.read_bytes() if self.ledger.exists() else None


class EngineCase(LedgerCase):
    def setUp(self):
        super().setUp()
        self.note('notes/task.md', '# Synthetic task\n')
        self.enterContext(clean_environ())
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
        self.engine.sync()

    def note(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def add(self, kind='tendency', text=TEXT, quote=QUOTE, session=SESSION):
        return observations.add(self.vault, self.state, session, kind, text, quote)

    def listed(self, include_decided=False):
        return observations.list_items(self.vault, self.state, include_decided=include_decided)

    def waiting(self):
        return [item['id'] for item in self.listed()]

    def decide(self, ident, decision, reason=None):
        """The user's decision as the CLI passes it: an approval names the code list shows for that row."""
        confirm = None
        if decision == 'approve':
            confirm = {item['id']: item['confirm'] for item in self.listed(include_decided=True)}.get(ident)
        return observations.decide(self.engine, ident, decision, reason=reason, confirm=confirm)

    def refused(self, message):
        """The whole message: it may not hold a word of the user."""
        return self.assertRaisesRegex(ValueError, '^' + re.escape(message) + '$')

    def decision_notes(self):
        return sorted(path.relative_to(self.vault).as_posix() for path in (self.vault / FOLDER).glob('*.md'))


class AddTest(EngineCase):
    def test_add_appends_one_pending_row_and_the_same_input_is_unchanged(self):
        ident = observation_id(SESSION, 'tendency', TEXT, QUOTE)
        self.assertEqual(self.add(), {'status': 'added', 'id': ident, 'decision': 'pending'})
        [row] = self.rows()
        self.assertEqual(list(row), ['id', 'session', 'type', 'text', 'quote', 'created_at', 'status', 'note'])
        self.assertIsNotNone(datetime.fromisoformat(row.pop('created_at')).tzinfo)
        self.assertEqual(row, {'id': ident, 'session': SESSION, 'type': 'tendency', 'text': TEXT, 'quote': QUOTE,
                               'status': 'pending', 'note': None})
        before = self.stored()
        self.assertEqual(self.add(), {'status': 'unchanged', 'id': ident, 'decision': 'pending'})
        self.assertEqual(self.stored(), before)
        [listed] = self.listed()
        self.assertEqual([listed[key] for key in ('id', 'type', 'text', 'quote', 'decision', 'note')],
                         [ident, 'tendency', TEXT, QUOTE, 'pending', None])
        self.assertRegex(listed['date'], r'^\d{4}-\d{2}-\d{2}$')
        # Another session, type, text or quote is another observation.
        for other in (dict(session=hashlib.sha256(b'other-session').hexdigest()[:24]), dict(kind='reaction')):
            self.assertEqual(self.add(**other)['status'], 'added')
        self.assertEqual(len(self.rows()), 3)
        # No vault file and no receipt: the ledger is state.
        self.assertFalse((self.vault / FOLDER).exists())
        self.assertFalse((self.vault / 'receipts').exists())

    def test_line_breaks_in_the_quote_fold_to_one_space(self):
        result = self.add(quote='Please never send\r\n\r\nthe weekly digest\u2028before\x85Monday\vnoon')
        self.assertEqual(result['id'], observation_id(SESSION, 'tendency', TEXT, QUOTE))
        self.assertEqual(self.rows()[0]['quote'], QUOTE)
        self.assertEqual(self.add()['status'], 'unchanged')

    def test_invalid_input_is_refused_and_nothing_is_written(self):
        for case in (dict(kind='opinion'), dict(kind=None), dict(text=''), dict(text='   '), dict(text='two\nlines'),
                     dict(text='x' * 301), dict(quote=''), dict(quote=' \r\n '), dict(quote='y' * 501),
                     dict(session='not-a-session-key'), dict(session=SESSION.upper()), dict(session=''),
                     dict(text='broken \udc80 text'), dict(quote='broken \ud83d quote'), dict(text=7)):
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.add(**case)
        self.assertFalse(self.ledger.exists())
        # The limits are inclusive.
        self.assertEqual(self.add(text='x' * 300, quote='y' * 500)['status'], 'added')

    def test_secret_in_the_original_or_the_folded_text_is_refused(self):
        (self.state / 'secret-patterns.txt').write_text('violet harbor\n', encoding='utf-8')
        for case in (dict(text=SECRET),
                     # Matches the detector only before folding: the header value must end the line.
                     dict(quote='Use authorization: apikey Zq7Yw3Vb9Tx2\r\nwhen you call it'),
                     # Matches only after folding: a custom literal with a space.
                     dict(quote='the phrase violet\nharbor opens it')):
            with self.subTest(case=case), self.refused('observation contains a secret'):
                self.add(**case)
        self.assertFalse(self.ledger.exists())

    def test_the_51st_pending_observation_is_refused_until_one_is_decided(self):
        first, *_ = [self.add(text=f'Synthetic reading {number}')['id'] for number in range(50)]
        before = self.stored()
        with self.refused('at most 50 observations can wait for a decision'):
            self.add(text='Synthetic reading 50')
        self.assertEqual(self.stored(), before)
        # A repeat of a waiting one is still answered.
        self.assertEqual(self.add(text='Synthetic reading 0')['status'], 'unchanged')
        self.decide(first, 'approve')
        self.assertEqual(self.add(text='Synthetic reading 50')['status'], 'added')

    def test_a_torn_last_line_is_skipped_and_the_next_row_starts_on_its_own_line(self):
        kept = self.add()['id']
        with self.ledger.open('ab') as handle:
            handle.write(b'{"id": "o-0123456789ab", "session": "' + SESSION.encode() + b'", "type": "tend')
        self.assertEqual(self.waiting(), [kept])
        added = self.add(**OTHER)['id']
        self.assertEqual(self.waiting(), [kept, added])
        lines = self.ledger.read_bytes().split(b'\n')
        self.assertEqual(lines[-1], b'')
        self.assertEqual(json.loads(lines[-2])['id'], added)
        self.assertTrue(lines[1].endswith(b'"tend'))

    def test_a_torn_multibyte_line_and_foreign_rows_never_hide_a_valid_row(self):
        kept = self.add(text='Prefers Turkish words: şimdi')['id']
        with self.ledger.open('ab') as handle:
            handle.write('{"id": "o-0123456789ab", "text": "ş'.encode('utf-8')[:-1])
        self.assertEqual(self.waiting(), [kept])
        with self.ledger.open('ab') as handle:
            handle.write(b'\n' + json.dumps({'id': kept}).encode() + b'\n')
            row = dict(observations._rows(self.state)[kept], text='Other words', status='approved')
            handle.write(json.dumps(row).encode() + b'\n')
        self.assertEqual([(item['id'], item['text'], item['decision']) for item in self.listed()],
                         [(kept, 'Prefers Turkish words: şimdi', 'pending')])
        self.assertEqual(self.decide(kept, 'approve')['status'], 'written')

    def test_an_id_collision_is_refused_not_reported_as_a_repeat(self):
        first = self.add()['id']
        with mock.patch.object(observations, '_identity', return_value=first):
            with self.assertRaisesRegex(ValueError, 'collision'):
                self.add(**OTHER)
        self.assertEqual([(row['text'], row['quote']) for row in self.rows()], [(TEXT, QUOTE)])


class DecisionTest(EngineCase):
    def setUp(self):
        super().setUp()
        self.ident = self.add()['id']
        self.source = note_of(self.ident)

    def test_approve_writes_the_decision_note_then_the_ledger_row(self):
        ident, source = self.ident, self.source
        other = self.add(**OTHER)['id']
        result = self.decide(ident, 'approve')
        self.assertEqual((result['status'], result['decision'], result['id'], result['source']),
                         ('written', 'approved', ident, source))
        self.assertEqual(result['source_sync']['status'], 'succeeded')
        self.assertEqual(self.decision_notes(), [source])
        raw = (self.vault / source).read_bytes()
        self.assertEqual(result['sha256'], hashlib.sha256(raw).hexdigest())
        approved_at = parse(raw.decode('utf-8'))[0]['approved_at']
        self.assertIsNotNone(datetime.fromisoformat(approved_at).tzinfo)
        expected = render(
            {'kind': 'inference', 'validity': 'current', 'approved_at': approved_at, 'observation_type': 'tendency',
             'observation_of': ident, 'evidence': [{'session': SESSION, 'quote': QUOTE}], 'visibility': 'internal'},
            f'# {TEXT}\n\n{TEXT}\n\nKanıt: "{QUOTE}"\n')
        self.assertEqual(raw, expected.encode('utf-8'))
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            [record] = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                                  'WHERE m.source=?', (source,)).fetchone()
        self.assertEqual(json.loads(record)['validity'], 'current')
        last = self.rows()[-1]
        self.assertEqual((len(self.rows()), last['id'], last['status'], last['note']), (3, ident, 'approved', source))
        self.assertEqual(self.waiting(), [other])
        self.assertEqual({item['id']: (item['decision'], item['note']) for item in self.listed(include_decided=True)},
                         {ident: ('approved', source), other: ('pending', None)})
        # An approved inference note is retrievable like any note.
        self.assertIn(TEXT, json.dumps(self.engine.store.retrieve('weekly digest Monday noon', explicit=True),
                                       ensure_ascii=False))

    def test_reject_keeps_the_users_words_out_of_the_vault(self):
        ident = self.add('correction', 'Markerreading 5521 likes it', 'Markerquote 7730 said once')['id']
        result = self.decide(ident, 'reject', reason='Only said once, as a joke')
        self.assertEqual(result, {'status': 'recorded', 'decision': 'rejected', 'id': ident})
        self.assertFalse((self.vault / FOLDER).exists())
        for path in self.vault.rglob('*'):  # only the shared note-writer lock folder may appear
            if path.is_file():
                self.assertNotIn(b'Marker', path.read_bytes(), path)
        last = self.rows()[-1]
        self.assertEqual((last['id'], last['status'], last['note'], last['reason']),
                         (ident, 'rejected', None, 'Only said once, as a joke'))
        self.assertNotIn('Markerquote', json.dumps(self.engine.store.retrieve('Markerquote said once', explicit=True)))
        for reason in (None, '', '   '):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                self.decide(self.ident, 'reject', reason=reason)
        with self.refused('reason contains a secret'):
            self.decide(self.ident, 'reject', reason=SECRET)

    def test_repeat_is_idempotent_and_the_other_decision_is_refused(self):
        ident, other = self.ident, self.add(**OTHER)['id']
        first = self.decide(ident, 'approve')
        before = self.stored()
        again = self.decide(ident, 'approve')
        self.assertEqual((again['status'], again['decision'], again['source'], again['sha256']),
                         ('unchanged', 'approved', first['source'], first['sha256']))
        with self.assertRaisesRegex(ValueError, 'already approved; withdraw it with note-edit'):
            self.decide(ident, 'reject', reason='Changed my mind')
        self.assertEqual(self.stored(), before)
        self.decide(other, 'reject', reason='Not me')
        before = self.stored()
        with self.assertRaisesRegex(ValueError, 'already rejected'):
            self.decide(other, 'approve')
        self.assertEqual(self.decide(other, 'reject', reason='Other words')['status'], 'unchanged')
        self.assertEqual(self.stored(), before)
        # The ledger keeps the decision: an unreadable or removed approval note never makes it pending again.
        note = self.vault / first['source']
        for change in (lambda: note.write_text('---\n{"kind": \n---\n', encoding='utf-8'), note.unlink):
            change()
            self.assertEqual({i['id']: i['decision'] for i in self.listed(include_decided=True)}[ident], 'approved')
        self.assertEqual(self.waiting(), [])

    def test_the_note_name_comes_from_the_id_so_every_reading_has_a_valid_name(self):
        for number, text in enumerate(('CON', 'Config', 'Setup Monday', TEXT, TEXT)):
            session = hashlib.sha256(f'session {number}'.encode()).hexdigest()[:24]
            ident = self.add(text=text, session=session)['id']
            self.assertEqual(self.decide(ident, 'approve')['source'], note_of(ident))
        self.assertEqual(len(self.decision_notes()), 5)

    def test_unknown_and_malformed_ids_are_refused_alike(self):
        known, before = self.ident, self.stored()
        for ident in ('o-000000000000', known.upper(), known + '0', known[2:], 'o-', '', None, known + '#0'):
            for decision, reason in (('approve', None), ('reject', 'No')):
                with self.subTest(ident=ident, decision=decision), self.refused(UNKNOWN):
                    self.decide(ident, decision, reason=reason)
        with mock.patch.object(observations, '_rows', side_effect=AssertionError('unexpected ledger read')):
            with self.refused(UNKNOWN):
                observations.decide(self.engine, 'malformed', 'approve')
        self.assertEqual(self.stored(), before)

    def test_approve_reads_the_ledger_once_before_and_once_under_the_lock(self):
        rows, before = observations._rows(self.state), self.stored()
        for confirm, message in (('invalid', 'approve needs --confirm'),
                                 (observations.confirmation(rows[self.ident]), '^' + UNKNOWN + '$')):
            with self.subTest(message), mock.patch.object(observations, '_rows', side_effect=[rows, {}]):
                with self.assertRaisesRegex(ValueError, message):
                    observations.decide(self.engine, self.ident, 'approve', confirm=confirm)
            self.assertEqual(self.decision_notes(), [])
            self.assertEqual(self.stored()[1], before[1])

    def test_a_crash_between_the_note_and_the_ledger_row_is_reconciled_from_the_note(self):
        ident, other = self.ident, self.add(**OTHER)['id']
        with mock.patch.object(observations, '_append', side_effect=OSError('simulated crash')):
            with self.assertRaises(OSError):
                self.decide(ident, 'approve')
        self.assertEqual(self.decision_notes(), [self.source])
        self.assertEqual(self.statuses(), ['pending', 'pending'])  # the ledger missed the decision
        # The next list reads the approval note and records it, once.
        for _ in range(2):
            self.assertEqual(self.waiting(), [other])
            last = self.rows()[-1]
            self.assertEqual((last['id'], last['status'], last['note']), (ident, 'approved', self.source))
            self.assertEqual(len(self.rows()), 3)
        self.assertEqual(self.decide(ident, 'approve')['status'], 'unchanged')
        with self.assertRaisesRegex(ValueError, 'already approved'):
            self.decide(ident, 'reject', reason='No')

    def test_only_the_notes_own_file_can_decide_a_row(self):
        # A foreign note that claims the id in another file decides nothing.
        self.note(FOLDER + '/foreign.md', render({'kind': 'inference', 'observation_of': self.ident}, '# Foreign\n'))
        self.assertEqual(self.waiting(), [self.ident])
        # An unreadable file at the id's own path decides nothing either, and blocks the approval loudly.
        self.note(self.source, '---\n{"kind": \n---\n')
        self.assertEqual(self.waiting(), [self.ident])
        with self.assertRaisesRegex(ValueError, 'source exists'):
            self.decide(self.ident, 'approve')
        self.assertEqual(self.statuses(), ['pending'])

    def test_a_note_with_words_the_user_never_confirmed_never_decides_the_row(self):
        for heading, quote, more in (
                ('# Some reading', 'Words nobody confirmed',
                 {'validity': 'current', 'approved_at': '2026-12-01T00:00:00+00:00'}),
                ('# Another reading', QUOTE, {})):
            with self.subTest(heading):
                self.engine.note_create(self.source, heading, {
                    'kind': 'inference', **more, 'observation_type': 'tendency', 'observation_of': self.ident,
                    'evidence': [{'session': SESSION, 'quote': quote}], 'visibility': 'internal'})
                self.assertEqual([(item['id'], item['decision']) for item in self.listed()], [(self.ident, 'pending')])
                self.assertEqual(self.statuses(), ['pending'])
                (self.vault / self.source).unlink()

    def test_a_list_during_an_approval_records_the_decision_once(self):
        create = self.engine.note_create

        def create_then_list(*args, **kwargs):
            written = create(*args, **kwargs)
            self.listed()  # another process lists after the note lands, before the writer's row
            return written

        with mock.patch.object(self.engine, 'note_create', side_effect=create_then_list):
            self.decide(self.ident, 'approve')
        self.assertEqual(self.statuses(), ['pending', 'approved'])

    def test_a_secret_rule_added_after_add_stops_the_approval(self):
        ident = self.add(quote='the codeword violet harbor opens it')['id']
        (self.state / 'secret-patterns.txt').write_text('violet harbor\n', encoding='utf-8')
        with self.refused('observation contains a secret'):
            self.decide(ident, 'approve')
        self.assertFalse((self.vault / FOLDER).exists())
        self.assertEqual(self.statuses(), ['pending', 'pending'])

    def test_an_approval_never_publishes_the_quote_when_the_ledger_cannot_take_the_decision(self):
        os.link(self.ledger, self.root / 'outside-copy.jsonl')  # the ledger now fails the check
        with self.refused(NOT_PRIVATE):
            self.decide(self.ident, 'approve')
        self.assertFalse((self.vault / FOLDER).exists())
        self.assertEqual(self.statuses(), ['pending'])

    def test_approve_without_the_shown_code_writes_nothing(self):
        ident, other = self.ident, self.add(**OTHER)['id']
        shown = {item['id']: item['confirm'] for item in self.listed()}
        self.assertRegex(shown[ident], r'^[0-9a-f]{8}$')
        self.assertNotEqual(shown[ident], shown[other])
        before = self.stored()
        for confirm in (None, '', shown[other], shown[ident].upper(), shown[ident] + '0', ident):
            with self.subTest(confirm=confirm), self.refused(
                    'approve needs --confirm with the code that observation list shows for this reading and quote'):
                observations.decide(self.engine, ident, 'approve', confirm=confirm)
        self.assertEqual(self.stored(), before)
        self.assertFalse((self.vault / FOLDER).exists())
        written = observations.decide(self.engine, ident, 'approve', confirm=shown[ident])
        self.assertEqual(written['status'], 'written')
        # The code of one row never approves another, also after the first is decided.
        with self.assertRaises(ValueError):
            observations.decide(self.engine, other, 'approve', confirm=shown[ident])
        self.assertEqual(self.decision_notes(), [self.source])
        # Reject keeps the user's words out of the vault, so it needs only the reason.
        self.assertEqual(observations.decide(self.engine, other, 'reject', reason='No')['decision'], 'rejected')
        with self.assertRaises(ValueError):
            observations.decide(self.engine, other, 'reject', reason='No', confirm=shown[other])


def windows_sddl(path):
    """The owner and DACL of a file as Windows itself reports them (SDDL), read apart from the runtime."""
    import ctypes
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor, text = ctypes.c_void_p(), wintypes.LPWSTR()
    error = advapi.GetNamedSecurityInfoW(ctypes.c_wchar_p(str(path)), 1, 5, None, None, None, None,
                                         ctypes.byref(descriptor))
    if error:
        raise ctypes.WinError(error)
    try:
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 5, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.LocalFree(descriptor)


def windows_user_sid():
    done = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], capture_output=True, text=True, check=True)
    return done.stdout.strip().rsplit(',', 1)[1].strip('"')


def windows_sddl_name(sid):
    """The SID as Windows writes it in SDDL: some accounts get a short alias (`LA` for RID 500)."""
    import ctypes
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor, text = ctypes.c_void_p(), wintypes.LPWSTR()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(f'O:{sid}', 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 1, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value.removeprefix('O:')
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.LocalFree(descriptor)


def owner_only(path):
    """True when the platform reports that only the current user can open the file."""
    if os.stat(path).st_nlink != 1:
        return False  # a second name can sit anywhere, also in the vault
    if os.name == 'nt':
        owner, _, dacl = windows_sddl(path).partition('D:')
        flags, _, aces = dacl.partition('(')
        entries = ('(' + aces).strip('()').split(')(') if aces else []
        sid = windows_sddl_name(windows_user_sid())
        return (owner == 'O:' + sid and 'P' in flags and bool(entries)
                and all(entry.split(';')[0] == 'A' and entry.split(';')[-1] == sid for entry in entries))
    info = os.stat(path)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        return False
    if sys.platform == 'darwin':
        done = subprocess.run(['ls', '-le', str(path)], capture_output=True, text=True, check=True)
        return len(done.stdout.strip().splitlines()) == 1  # `ls -le` lists each extended ACL entry below
    if hasattr(os, 'listxattr'):
        try:
            return 'system.posix_acl_access' not in os.listxattr(path)
        except OSError as error:
            if error.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                return True  # no extended attributes on this file system, so no extended ACL
            raise
    return True


class OwnerOnlyLedgerTest(EngineCase):
    """The pending ledger holds the user's raw words: only the user's own account may open it."""

    def widen(self):
        """A ledger as an earlier build or a copy left it: inherited ACL or umask mode."""
        self.ledger.write_bytes(b'')
        if os.name != 'nt':
            os.chmod(self.ledger, 0o644)
        self.assertFalse(owner_only(self.ledger))

    def assert_no_quote(self, quote=QUOTE):
        self.assertFalse(self.ledger.exists() and quote.encode() in self.ledger.read_bytes())

    def test_the_ledger_is_owner_only_on_the_platforms_own_check(self):
        self.add()
        self.assertTrue(owner_only(self.ledger), windows_sddl(self.ledger) if os.name == 'nt' else '')

    @unittest.skipUnless(os.name == 'nt', 'Windows SDDL')
    def test_the_owner_check_reads_the_users_sid_as_windows_writes_it(self):
        # The GitHub Windows runner is the machine's built-in administrator (RID 500), which Windows writes as `LA`.
        path = self.state / 'probe'
        path.write_bytes(b'')
        machine = windows_user_sid().rsplit('-', 1)[0]
        module = sys.modules[owner_only.__module__]
        with mock.patch.object(module, 'windows_sddl', return_value='O:LAD:P(A;;FA;;;LA)'):
            with mock.patch.object(module, 'windows_user_sid', return_value=machine + '-500'):
                self.assertTrue(owner_only(path))
            # An ordinary account of the same machine; the user that runs the test can be RID 500 itself.
            with mock.patch.object(module, 'windows_user_sid', return_value=machine + '-1000'):
                self.assertFalse(owner_only(path))

    def test_an_older_ledger_with_wider_access_is_narrowed_before_the_next_row(self):
        self.widen()
        self.add()
        self.assertTrue(owner_only(self.ledger))
        self.assertEqual([row['quote'] for row in self.rows()], [QUOTE])

    def test_a_reader_of_the_older_ledger_never_sees_a_new_row(self):
        self.widen()
        with open(self.ledger, 'rb') as reader:  # another reader opened it while it was still wide
            try:
                self.add()
                added = True
            except ValueError as error:
                self.assertEqual(str(error), NOT_PRIVATE)
                added = False
            self.assertNotIn(QUOTE.encode(), reader.read())
        if os.name != 'nt':
            self.assertTrue(added)  # the rows moved to a fresh private file; the reader keeps the old one
        if added:
            self.assertTrue(owner_only(self.ledger))
            self.assertEqual([row['quote'] for row in self.rows()], [QUOTE])

    def test_a_ledger_with_a_second_name_takes_no_row(self):
        self.add()
        os.link(self.ledger, self.vault / 'notes/ledger-copy.jsonl')  # a hard link into the vault
        with self.refused(NOT_PRIVATE):
            self.add(**OTHER)
        self.assert_no_quote(OTHER['quote'])
        self.assertNotIn(OTHER['quote'].encode(), (self.vault / 'notes/ledger-copy.jsonl').read_bytes())

    @unittest.skipUnless(sys.platform.startswith('linux'), 'the ACL attributes are read with listxattr on Linux')
    def test_no_row_is_written_without_proof_that_no_acl_opens_the_file(self):
        for case, answer in (('nfs4', {'return_value': ['system.nfs4_acl']}),
                             ('richacl', {'return_value': ['system.richacl']}),
                             ('read error', {'side_effect': OSError(errno.EIO, 'simulated read error')})):
            with self.subTest(case), mock.patch.object(os, 'listxattr', **answer), self.refused(NOT_PRIVATE):
                self.add()
            self.assert_no_quote()
        with mock.patch.object(os, 'listxattr', new=None):  # a platform without it
            del os.listxattr
            with self.assertRaises(ValueError):
                self.add()
        self.assertTrue(hasattr(os, 'listxattr'))
        self.assert_no_quote()

    def test_a_new_private_file_whose_check_fails_is_not_left_behind(self):
        target = self.root / 'new-output.json'
        with mock.patch.object(os, 'fstat', side_effect=OSError(errno.EIO, 'simulated inspection error')):
            with self.assertRaises((OSError, ValueError)):
                observations.open_private_new(target)
        self.assertFalse(target.exists())


class CliCase(LedgerCase):
    def setUp(self):
        super().setUp()
        self.env = isolated_env(self.root / 'home')
        installed = install_here(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/task.md').write_text('# Task\n', encoding='utf-8')

    def cli(self, *args, code=0, cwd=None, start=run_here, **env):
        """What the command printed, on both streams."""
        done = start(self.vault / 'beyin.py', args, cwd or self.vault, dict(self.env, **env))
        self.assertEqual(done.returncode, code, done.stderr + done.stdout)
        return done.stdout + done.stderr

    def observe(self, *args, **options):
        return json.loads(self.cli('observation', *args, '--json', **options))

    def add(self, text=TEXT, quote=QUOTE, kind='tendency', session=SESSION, **options):
        chosen = ['--session', session] if session else []
        return self.observe('add', *chosen, '--type', kind, '--text', text, '--quote', quote, **options)

    def every(self):
        return {item['id']: item for item in self.observe('list', '--all')['observations']}

    def approve(self, ident, **options):
        return self.observe('approve', ident, '--confirm', self.every()[ident]['confirm'], **options)


class ObservationCliTest(CliCase):
    def test_add_list_approve_reject_through_the_entry_point(self):
        first, second = self.add(start=run_python)['id'], self.add(**OTHER)['id']
        self.assertEqual(first, observation_id(SESSION, 'tendency', TEXT, QUOTE))
        listed = self.observe('list', start=run_python)['observations']
        self.assertEqual([(i['id'], i['type'], i['text'], i['quote']) for i in listed],
                         [(first, 'tendency', TEXT, QUOTE), (second, *OTHER.values())])
        approved = self.approve(first)
        self.assertEqual((approved['status'], approved['decision']), ('written', 'approved'))
        self.assertEqual(self.observe('reject', second, '--reason', 'Said once')['decision'], 'rejected')
        self.assertEqual(self.observe('list')['observations'], [])
        self.assertEqual({ident: (item['decision'], item['note']) for ident, item in self.every().items()},
                         {first: ('approved', approved['source']), second: ('rejected', None)})
        self.assertEqual(self.add()['status'], 'unchanged')
        before = self.stored()
        for code, args in ((1, ('reject', first, '--reason', 'No')),
                           (1, ('approve', 'o-000000000000', '--confirm', '00000000')),
                           (1, ('approve', 'other', '--confirm', '00000000')),
                           (2, ('reject', first)), (2, ('approve',)), (2, ('approve', first, '--reason', 'x')),
                           (2, ('list', first)), (2, ('list', '--text', TEXT)),
                           (2, ('add', '--session', SESSION, '--type', 'tendency', '--text', TEXT))):
            with self.subTest(args=args):
                self.cli('observation', *args, code=code)
        self.assertEqual(self.stored(), before)

    def test_refused_words_are_never_echoed_or_stored(self):
        text, quote, secret = 'MARKERTEXT7319', 'MARKERQUOTE8426', 'ghp_' + 'Q9w8E7r6' * 4
        chosen = 'add', '--session', SESSION, '--type'
        for args in ((*chosen, 'tendency', '--text', text, '--quoet', quote),
                     (*chosen, text, '--text', text, '--quote', quote), (*chosen, 'tendency', '--text', text),
                     ('add', text, '--quote', quote), (text, '--quote', quote)):
            for extra in ((), ('--json',)):
                with self.subTest(args=args, extra=extra):
                    output = self.cli('observation', *args, *extra, code=2)
                    self.assertNotIn(text.encode(), output)
                    self.assertNotIn(quote.encode(), output)
                    self.assertIn(b'observation usage:', output)
        for words in ((TEXT, '--quote', 'He said ' + secret), ('Uses ' + secret, '--quote', QUOTE)):
            with self.subTest(words=words):
                output = self.cli('observation', *chosen, 'tendency', '--text', *words, code=1)
                self.assertNotIn(secret.encode(), output)
        self.assertFalse(self.ledger.exists())

    def test_session_key_is_made_as_the_write_log_makes_it(self):
        raw = 'raw-client-session'
        outside = self.root / 'project'
        outside.mkdir()
        self.add('hook key')  # the 24-hex value the hook prints is kept as given
        self.add('raw inside', session=raw)
        self.add('raw outside', session=raw, cwd=outside)
        # No --session: this shell's client session, also when Pi runs inside a Claude Code shell.
        self.add('env claude', session=None, CLAUDE_CODE_SESSION_ID='outer-claude')
        self.observe('add', '--harness', 'pi', '--type', 'tendency', '--text', 'env nested pi', '--quote', QUOTE,
                     CLAUDE_CODE_SESSION_ID='outer-claude', PI_SESSION_ID='inner-pi')
        sessions = {row['text']: row['session'] for row in self.rows()}
        self.assertEqual(sessions['raw inside'], session_key(raw, self.vault, self.vault))
        # From a folder outside the vault the raw ID is scoped to that folder first.
        for text, source in (('raw inside', raw), ('raw outside', json.dumps([str(outside), raw])),
                             ('env claude', 'outer-claude'), ('env nested pi', 'inner-pi')):
            self.assertEqual(sessions[text], hashlib.sha256(source.encode()).hexdigest()[:24], text)
        self.assertEqual(sessions['hook key'], SESSION)
        # No session anywhere: refused, nothing guessed.
        self.cli('observation', 'add', '--type', 'tendency', '--text', 'no session', '--quote', QUOTE, code=1)
        self.assertEqual(len(self.rows()), 5)

    def test_a_decision_from_a_client_shell_is_in_the_write_log(self):
        approved = self.approve(self.add()['id'], CLAUDE_CODE_SESSION_ID='deciding-session')
        writes = json.loads(self.cli('session-writes', '--session', 'deciding-session', '--json',
                                     start=run_python))['writes']
        self.assertEqual([row['source'] for row in writes], [approved['source']])

    def test_concurrent_approve_and_reject_write_exactly_one_note(self):
        ident = self.add()['id']
        command = [sys.executable, str(self.vault / 'beyin.py'), 'observation']
        processes = [subprocess.Popen(command + args, cwd=self.vault, env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE)
                     for args in (['approve', ident, '--confirm', self.every()[ident]['confirm']],
                                  ['reject', ident, '--reason', 'Not me'])]
        outcomes = [process.communicate(timeout=120) + (process.returncode,) for process in processes]
        self.assertEqual(sorted(code for *_, code in outcomes), [0, 1], outcomes)
        [winner] = [json.loads(out)['decision'] for out, _, code in outcomes if code == 0]
        [loser] = [err.decode('utf-8') for _, err, code in outcomes if code == 1]
        notes = list((self.vault / FOLDER).glob('*.md'))
        self.assertEqual(len(notes), 1 if winner == 'approved' else 0, outcomes)
        self.assertIn('already ' + winner, loser)
        self.assertEqual(self.every()[ident]['decision'], winner)
        self.assertEqual(self.statuses(), ['pending', winner])


PENDING_MARK = ('Pendingreading Kvatea Kvbtea', 'Pendingquote Kvctea Kvdtea')
REJECTED_MARK = ('Rejectedreading Kvecoffee Kvfcoffee', 'Rejectedquote Kvgcoffee Kvhcoffee')
APPROVED_MARK = ('Approvedreading Kviwater Kvjwater', 'Approvedquote Kvkwater Kvlwater')


class FlowBoundaryTest(CliCase):
    """One vault with a pending, a rejected and an approved observation, made through the entry point."""

    def setUp(self):
        super().setUp()
        self.pending = self.add(*PENDING_MARK)['id']
        self.rejected = self.add(*REJECTED_MARK, kind='correction')['id']
        self.observe('reject', self.rejected, '--reason', 'Not true')
        self.approved = self.add(*APPROVED_MARK, kind='reaction')['id']

    def assert_withheld(self, output, label):
        for word in ' '.join(PENDING_MARK + REJECTED_MARK).split():
            self.assertNotIn(word.encode(), output, label)

    def assert_vault_withheld(self):
        for path in self.vault.rglob('*'):
            if path.is_file():
                self.assert_withheld(path.read_bytes(), path)

    def hook(self, event, *options, start=run_here, **extra):
        payload = dict(hook_event_name=event, session_id='synthetic-observation-hook', **extra)
        done = start(self.vault / '.claude/scripts/beyin_v3_hook.py',
                     ['--vault', self.vault, '--state', self.state, '--harness', 'claude', *options],
                     self.vault, self.env, payload=payload)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
        self.assert_withheld(done.stdout + done.stderr, event)
        return done.stdout

    def test_terminal_commands_never_carry_pending_or_rejected_words_and_approve_needs_the_code(self):
        every, before = self.every(), self.stored()
        # A person's terminal shows the reading, the quote and the code together.
        listed = {item['id']: item for item in json.loads(self.cli('observation', 'list', '--human'))['observations']}
        self.assertEqual([listed[self.approved][key] for key in ('text', 'quote', 'confirm')],
                         [*APPROVED_MARK, every[self.approved]['confirm']])
        # The approval boundary: no code, a wrong code or another row's code changes nothing.
        self.cli('observation', 'approve', self.approved, code=2)
        for code in ('00000000', every[self.pending]['confirm']):
            self.assertIn(b'approve needs --confirm',
                          self.cli('observation', 'approve', self.approved, '--confirm', code, code=1))
        self.cli('observation', 'reject', self.pending, '--reason', 'x', '--confirm', 'x', code=2)
        self.assertEqual(self.stored(), before)
        approved = self.approve(self.approved)
        self.assertEqual(approved['status'], 'written')
        # Context, sync, recap and doctor in the terminal: no pending or rejected word, in output or vault.
        for args in (('context', 'tea coffee water'), ('context', 'Kvatea Kvgcoffee'),
                     ('sync',), ('recap', '--days', '7'), ('doctor',)):
            with self.subTest(args=args):
                self.assert_withheld(self.cli(*args, start=run_python), args)
        self.assert_vault_withheld()
        self.assertIn(APPROVED_MARK[1].encode(), (self.vault / approved['source']).read_bytes())
        self.assertEqual({ident: item['decision'] for ident, item in self.every().items()},
                         {self.pending: 'pending', self.rejected: 'rejected', self.approved: 'approved'})

    def test_the_automatic_hooks_never_carry_pending_or_rejected_words_and_never_approve(self):
        ledger = self.ledger.read_bytes()
        self.assertIn(b'V3 source-backed context', self.hook('SessionStart'))  # a real opening, not an empty answer
        read = {'tool_name': 'Read', 'tool_input': {'file_path': str(self.vault / 'notes/task.md')}}
        for start in (run_python, run_here):
            for event, extra in (('SessionStart', {}), ('UserPromptSubmit', {'prompt': 'Do I like tea or coffee?'}),
                                 ('PostToolUse', read), ('Stop', {}), ('PreCompact', {}), ('SessionEnd', {})):
                with self.subTest(event=event):
                    self.hook(event, start=start, **extra)
            # The background worker (sync and queued work) runs in the foreground here.
            self.hook('Stop', '--drain-queue', start=start)
        # No hook decides: every row keeps its state and no decision note appears.
        self.assertEqual(self.ledger.read_bytes(), ledger)
        self.assertFalse((self.vault / FOLDER).exists())
        self.assert_vault_withheld()
        # After the user's approval with the code, the hooks still carry no pending or rejected word.
        self.assertEqual(self.approve(self.approved)['status'], 'written')
        self.hook('SessionStart')
        self.hook('UserPromptSubmit', prompt='tea coffee water')
        self.assert_vault_withheld()


if __name__ == '__main__':
    unittest.main()
