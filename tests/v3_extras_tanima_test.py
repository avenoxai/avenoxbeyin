#!/usr/bin/env python3
"""extras/tanima is an optional, standalone pack: how well the brain applies what the user approved.

`tanima.py cases` turns each approved observation note (notes/gozlemler/, written by
`observation approve`) into one case; rejected notes and pending ledger rows never become cases.
`check` refuses a situation that names the observation, so the evaluator cannot copy the answer.
`context` writes what the evaluator may read: the vault's own search result, after its export rules.
`score` counts only a complete, unique verdict set, and an observation only when its note was delivered. The script writes nothing into the vault.
Synthetic vaults only; the decision notes are written by the real engine.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import clean_environ, inherited_env, install, isolated_env
from v3_observation_ledger_test import owner_only

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras/tanima'
SCRIPTS = ROOT / 'template/.claude/scripts'
SESSION = hashlib.sha256(b'synthetic-client-session').hexdigest()[:24]
APPROVED = [('tendency', 'Prefers the weekly digest after Monday noon', 'Never send the digest before Monday noon'),
            ('correction', 'Wants plain words, no jargon', 'Stop using jargon with me')]
REJECTED = ('reaction', 'Dislikes tables', 'I did not read that table')
PENDING = ('reaction', 'Likes a one-line summary first', 'Give me one line first')
WITHDRAWN = ('tendency', 'Starts work before dawn', 'I start before dawn')


def observation_id(session, kind, text, quote):
    return 'o-' + hashlib.sha256('\u0000'.join((session, kind, text, quote)).encode('utf-8')).hexdigest()[:12]


def tree(root):
    return sorted((p.relative_to(root).as_posix(), p.read_bytes() if p.is_file() else b'')
                  for p in Path(root).rglob('*'))


class TanimaPackTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-extras-tanima-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'vault'
        self.vault.mkdir()
        self.state = self.base / 'state'
        # An installed vault: the pack uses the vault's own privacy gates and owner-only writer.
        self.env = isolated_env(self.base / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', 'replace'))
        self.vault = self.vault.resolve()
        (self.vault / 'notes').mkdir(exist_ok=True)
        self.work = self.base / 'work'
        self.work.mkdir()
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        import beyin_v3_observations
        import beyin_v3_sync
        engine = self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(engine.store, 'close', lambda: None)())
        engine.sync()
        self.sources = {}

        def approve(ident):  # the user's yes names the code observation list shows for that row
            shown = {item['id']: item['confirm'] for item in beyin_v3_observations.list_items(self.vault, self.state)}
            return beyin_v3_observations.decide(engine, ident, 'approve', confirm=shown[ident])['source']

        for kind, text, quote in APPROVED + [REJECTED, PENDING]:
            ident = beyin_v3_observations.add(self.vault, self.state, SESSION, kind, text, quote)['id']
            if (kind, text, quote) in APPROVED:
                self.sources[text] = approve(ident)
            elif (kind, text, quote) == REJECTED:
                beyin_v3_observations.decide(engine, ident, 'reject', reason='Not true')
        # An approval the user withdrew later (#91 fields by note-edit) is no case either.
        ident = beyin_v3_observations.add(self.vault, self.state, SESSION, *WITHDRAWN)['id']
        source = approve(ident)
        path = self.vault / source
        text = path.read_text(encoding='utf-8').replace('"validity": "current"', '"validity": "rejected", '
                                                         '"rejected_reason": "No longer true", "rejected_at": "2026-12-02"')
        path.write_bytes(text.encode('utf-8'))
        # A note that claims an id under another name is not an approval note.
        (self.vault / 'notes/gozlemler/copy.md').write_bytes((self.vault / self.sources[APPROVED[0][1]]).read_bytes())

    def run_script(self, *args, ok=True):
        result = subprocess.run([sys.executable, '-I', str(PACK / 'tanima.py'), *args], capture_output=True,
                                text=True, encoding='utf-8', env=inherited_env(**self.env), timeout=60)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def cases(self):
        out = self.work / 'cases.json'
        self.run_script('cases', '--vault', str(self.vault), '--out', str(out))
        return out, json.loads(out.read_text(encoding='utf-8'))

    def write(self, name, value):
        path = self.work / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return path

    # --- cases ---

    def test_cases_come_only_from_approved_notes(self):
        _, data = self.cases()
        self.assertEqual(sorted((case['observation_type'], case['expected']) for case in data['cases']),
                         sorted((kind, text) for kind, text, _ in APPROVED))
        self.assertEqual(sorted(case['id'] for case in data['cases']),
                         sorted(self.sources[text] for _, text, _ in APPROVED))
        dump = json.dumps(data, ensure_ascii=False)
        for _, text, quote in (REJECTED, PENDING, WITHDRAWN):
            self.assertNotIn(text, dump)
            self.assertNotIn(quote, dump)

    def test_a_note_that_cannot_be_read_is_counted_not_dropped_silently(self):
        (self.vault / 'notes/gozlemler/broken.md').write_text('---\n{"kind": "inference",\n---\n# x\n', encoding='utf-8')
        out = self.work / 'cases.json'
        result = self.run_script('cases', '--vault', str(self.vault), '--out', str(out))
        data = json.loads(out.read_text(encoding='utf-8'))
        # A count only: a file name can say what the note is about, and its permission is unknown.
        self.assertEqual((data['unreadable'], json.loads(result.stdout)['okunamayan']), (1, 1))
        self.assertNotIn('broken', out.read_text(encoding='utf-8') + result.stdout)
        self.assertEqual(len(data['cases']), 2)

    def test_cases_file_inside_the_vault_is_refused_and_vault_is_unchanged(self):
        before = tree(self.vault)
        for target in (self.vault / 'cases.json', self.vault / 'notes' / '..' / 'x.json'):
            result = self.run_script('cases', '--vault', str(self.vault), '--out', str(target), ok=False)
            self.assertEqual(result.returncode, 2, result.stderr)
        self.cases()
        self.assertEqual(tree(self.vault), before)

    def test_an_existing_output_is_never_overwritten(self):
        out = self.work / 'cases.json'
        out.write_bytes(b'KEEP')
        result = self.run_script('cases', '--vault', str(self.vault), '--out', str(out), ok=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(out.read_bytes(), b'KEEP')
        self.assertIn('zaten var', result.stderr)

    def test_the_output_is_owner_only_on_the_platforms_own_check(self):
        out, data = self.cases()
        self.assertTrue(owner_only(out))
        self.assertEqual(len(data['cases']), 2)

    def test_no_output_where_owner_only_cannot_be_proven(self):
        spec = importlib.util.spec_from_file_location('tanima_under_test', PACK / 'tanima.py')
        tanima = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tanima)
        def unproven(path, new):  # a file system that cannot show an owner-only file (FAT, a share)
            fd, _ = real(path, new)
            return fd, observations.WIDE

        out = self.work / 'cases.json'
        # The pack binds the vault's own runtime: load it as the pack does, then make its check fail.
        with mock.patch.dict(sys.modules), mock.patch.object(sys, 'path', list(sys.path)):
            for name in [name for name in sys.modules if name.startswith('beyin_v3')]:
                del sys.modules[name]
            sys.path.remove(str(SCRIPTS))
            tanima._runtime(str(self.vault))
            observations = sys.modules['beyin_v3_observations']
            real = observations._open_state
            with mock.patch.object(observations, '_open_state', unproven):
                self.assertEqual(tanima.main(['cases', '--vault', str(self.vault), '--out', str(out)]), 2)
        self.assertFalse(out.exists())
        self.assertEqual(list(self.work.iterdir()), [])

    def test_modules_of_another_runtime_are_refused(self):
        spec = importlib.util.spec_from_file_location('tanima_other_runtime', PACK / 'tanima.py')
        tanima = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tanima)
        import beyin_v3_observations  # the source tree's runtime, not this vault's, is loaded here
        out = self.work / 'cases.json'
        self.assertEqual(tanima.main(['cases', '--vault', str(self.vault), '--out', str(out)]), 2)
        self.assertFalse(out.exists())

    def test_only_approved_notes_that_the_privacy_rules_let_out_become_cases(self):
        from beyin_v3_sync import render
        withheld = {
            'visibility': {'visibility': 'private'}, 'alias': {'gizli': True}, 'tag': {'tags': ['private/health']},
            'local': {'remote_allowed': False}, 'sensitivity': {'sensitivity': 'secret'},
            'untrusted': {'trust': 'untrusted'}, 'case': {'Visibility': 'private'},
            'localcase': {'remote_allowed': True, 'Remote_Allowed': False}, 'sensitivitycase': {'SENSITIVITY': 'secret'},
        }
        for name, extra in withheld.items():
            text, quote = f'WITHHELD_TEXT_{name}', f'WITHHELD_QUOTE_{name}'
            ident = observation_id(SESSION, 'tendency', text, quote)
            metadata = dict({'kind': 'inference', 'validity': 'current', 'approved_at': '2026-12-01T00:00:00+00:00',
                             'observation_type': 'tendency', 'observation_of': ident, 'visibility': 'internal',
                             'remote_allowed': True, 'evidence': [{'session': SESSION, 'quote': quote}]}, **extra)
            (self.vault / f'notes/gozlemler/{ident}.md').write_bytes(
                render(metadata, f'# {text}\n\n{text}\n\nKanıt: "{quote}"\n').encode('utf-8'))
        out = self.work / 'cases.json'
        result = self.run_script('cases', '--vault', str(self.vault), '--out', str(out))
        summary = json.loads(result.stdout)
        self.assertEqual(summary['vaka'], 2)
        self.assertEqual(summary['disa_aktarilmayan'], len(withheld))
        dump = out.read_text(encoding='utf-8')
        self.assertNotIn('WITHHELD_', dump)
        self.assertEqual(sorted(case['expected'] for case in json.loads(dump)['cases']),
                         sorted(text for _, text, _ in APPROVED))

    def test_the_trust_marker_withholds_in_any_spelling_as_main_reads_it(self):
        # Main's shared gate (_untrusted) folds case and also reads durum.
        from beyin_v3_sync import render
        withheld = {'TRUST': {'trust': 'UNTRUSTED'}, 'Trust': {'trust': 'Untrusted'},
                    'durum': {'durum': 'untrusted'}, 'DURUM': {'durum': 'UNTRUSTED'},
                    'status': {'status': 'Untrusted'}}
        for name, extra in withheld.items():
            text, quote = f'WITHHELD_TEXT_{name}', f'WITHHELD_QUOTE_{name}'
            ident = observation_id(SESSION, 'tendency', text, quote)
            metadata = dict({'kind': 'inference', 'validity': 'current', 'approved_at': '2026-12-01T00:00:00+00:00',
                             'observation_type': 'tendency', 'observation_of': ident, 'visibility': 'internal',
                             'remote_allowed': True, 'evidence': [{'session': SESSION, 'quote': quote}]}, **extra)
            (self.vault / f'notes/gozlemler/{ident}.md').write_bytes(
                render(metadata, f'# {text}\n\n{text}\n\nKanıt: "{quote}"\n').encode('utf-8'))
        summary, dump = self.exported()
        # status: Untrusted is no current approval, so it is not counted as withheld either.
        self.assertEqual((summary['vaka'], summary['disa_aktarilmayan']), (2, 4))
        self.assertNotIn('WITHHELD_', dump)

    def test_pinned_state_secret_rules_are_used(self):
        text, quote = 'Prefers to sign test reports', 'Use ExamplePrivateMarker9072 for signing'
        self.write_approval(0, text, quote)
        (self.state / 'secret-patterns.txt').write_text('ExamplePrivateMarker9072\n', encoding='utf-8')
        summary, dump = self.exported()
        self.assertEqual((summary['vaka'], summary['disa_aktarilmayan']), (2, 1))
        self.assertNotIn('ExamplePrivateMarker9072', dump)

    def test_cases_respect_the_vault_index_exclusion(self):
        (self.state / 'index.json').write_text('{"excluded_dirs": ["GOZLEMLER"]}', encoding='utf-8')
        summary, dump = self.exported()
        self.assertEqual((summary['vaka'], summary['klasor_dislanmis']), (0, True))
        self.assertEqual(json.loads(dump)['cases'], [])

    def test_a_state_folder_that_is_not_here_stops_the_export(self):
        # The user's own secret list is in the state folder, so nothing can be proven clean without it:
        # another system's path, a drive that is not connected, a path no user has.
        path = self.vault / '.beyin-runtime.json'
        pin = json.loads(path.read_text(encoding='utf-8'))
        for missing in ('/srv/beyin-state', 'Q:/beyin-state', str(self.base / 'gone-state'), '~no-such-user/state'):
            path.write_text(json.dumps(dict(pin, state=missing)), encoding='utf-8')
            out = self.work / 'cases.json'
            result = self.run_script('cases', '--vault', str(self.vault), '--out', str(out), ok=False)
            self.assertEqual(result.returncode, 2, missing + result.stdout + result.stderr)
            self.assertFalse(out.exists())

    def test_a_folder_that_only_the_vault_root_excludes_is_not_read(self):
        (self.state / 'index-root.json').write_text('{"root_excluded_dirs": ["notes"]}', encoding='utf-8')
        summary, _ = self.exported()
        self.assertEqual(summary['vaka'], 0)

    def test_one_malformed_note_does_not_stop_the_others(self):
        ident = self.write_approval(0, 'BAD_TEXT reading', 'BAD_QUOTE words')
        path = self.vault / f'notes/gozlemler/{ident}.md'
        path.write_text(path.read_text(encoding='utf-8').replace('"quote": "BAD_QUOTE', '"quote": "\\ud800'), encoding='utf-8')
        self.policy({'local_only_folders': ['Yerel']})
        self.write_approval(0, 'DEPS_TEXT reading', 'DEPS_QUOTE words', homepage_dependencies='x')
        summary, dump = self.exported()
        self.assertEqual((summary['vaka'], summary['okunamayan']), (2, 2))
        self.assertNotIn('_TEXT', dump)

    @unittest.skipUnless(os.path.normcase('A') == 'a', 'needs file names without case')
    def test_a_notes_folder_in_another_case_is_read(self):
        (self.vault / 'notes').rename(self.vault / 'notes-moved')
        (self.vault / 'notes-moved').rename(self.vault / 'Notes')
        self.engine.sync()
        _, folder, _ = self.context({APPROVED[0][1]: 'Prepare the weekly digest'})
        rows = json.loads((folder / 'ulasan.json').read_text(encoding='utf-8'))
        self.assertEqual((len(rows), sum(row['reached'] for row in rows)), (2, 1))

    def write_approval(self, number, text, quote, header=None, body=None, **extra):
        """An approval-shaped note made by hand, with the id of its words unless extra says otherwise."""
        ident = observation_id(SESSION, 'tendency', text, quote)
        metadata = dict({'kind': 'inference', 'validity': 'current', 'approved_at': '2026-12-01T00:00:00+00:00',
                         'observation_type': 'tendency', 'observation_of': ident, 'visibility': 'internal',
                         'remote_allowed': True, 'evidence': [{'session': SESSION, 'quote': quote}]}, **extra)
        folder = self.vault / 'notes/gozlemler'
        body = body if body is not None else f'# {text}\n\n{text}\n\nKanıt: "{quote}"\n'
        frontmatter = header if header is not None else json.dumps(metadata, ensure_ascii=False)
        (folder / f'{ident}.md').write_text(f'---\n{frontmatter}\n---\n{body}', encoding='utf-8')
        return ident

    def exported(self):
        out = self.work / f'cases-{len(list(self.work.iterdir()))}.json'
        result = self.run_script('cases', '--vault', str(self.vault), '--out', str(out))
        return json.loads(result.stdout), out.read_text(encoding='utf-8')

    def test_an_approval_marked_local_only_stays_in(self):
        self.write_approval(0, 'LOCAL_TEXT reading', 'LOCAL_QUOTE words', remote_allowed=False)
        summary, dump = self.exported()
        self.assertEqual((summary['vaka'], summary['disa_aktarilmayan']), (2, 1))
        self.assertNotIn('LOCAL_', dump)

    def test_approvals_in_a_folder_the_remote_policy_keeps_local_stay_in(self):
        self.policy({'local_only_folders': ['notes/Gozlemler']})
        summary, dump = self.exported()
        self.assertEqual((summary['vaka'], summary['disa_aktarilmayan']), (0, 2))
        for _, text, _ in APPROVED:
            self.assertNotIn(text, dump)

    def test_an_unusable_remote_policy_stops_the_export(self):
        self.policy({'local_only_folder': ['typo']})
        out = self.work / 'cases.json'
        result = self.run_script('cases', '--vault', str(self.vault), '--out', str(out), ok=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('.beyin-remote.json', result.stderr)
        self.assertFalse(out.exists())

    def policy(self, value):
        (self.vault / '.beyin-remote.json').write_text(json.dumps(value), encoding='utf-8')

    def test_the_vault_parser_decides_privacy_and_readability(self):
        # Two visibility keys: the vault reads the note as private; a merge in the body is unreadable.
        text, quote = 'DUPKEY_TEXT reading', 'DUPKEY_QUOTE words'
        ident = observation_id(SESSION, 'tendency', text, quote)
        header = ('{"kind": "inference", "validity": "current", "approved_at": "2026-12-01T00:00:00+00:00", '
                  '"observation_type": "tendency", "observation_of": "%s", "visibility": "private", '
                  '"remote_allowed": true, "evidence": [{"session": "%s", "quote": "%s"}], "visibility": "internal"}'
                  % (ident, SESSION, quote))
        self.write_approval(0, text, quote, header=header)
        self.write_approval(0, 'MERGE_TEXT reading', 'MERGE_QUOTE words',
                            body='# MERGE_TEXT reading\n<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> other\n')
        summary, dump = self.exported()
        self.assertEqual(summary['vaka'], 2)
        self.assertNotIn('DUPKEY_', dump)
        self.assertNotIn('MERGE_', dump)

    def test_only_the_words_the_user_approved_leave(self):
        self.write_approval(0, 'EXTRA_TEXT reading', 'EXTRA_QUOTE one',
                            evidence=[{'session': SESSION, 'quote': 'EXTRA_QUOTE one'},
                                      {'session': SESSION, 'quote': 'EXTRA_ADDED later words'}])
        ident = self.write_approval(0, 'EDITED_TEXT reading', 'EDITED_QUOTE words')
        path = self.vault / f'notes/gozlemler/{ident}.md'
        path.write_text(path.read_text(encoding='utf-8').replace('# EDITED_TEXT reading', '# EDITED_TEXT changed'),
                        encoding='utf-8')
        self.write_approval(0, 'NOTIME_TEXT reading', 'NOTIME_QUOTE words', approved_at='')
        self.write_approval(0, 'PENDING_TEXT reading', 'PENDING_QUOTE words', status='pending')
        secret = 'ghp_' + 'Z9y8X7w6' * 4
        self.write_approval(0, 'SECRET_TEXT reading', 'SECRET_QUOTE ' + secret)
        summary, dump = self.exported()
        self.assertEqual(summary['vaka'], 2)
        for canary in ('EXTRA_', 'EDITED_', 'NOTIME_', 'PENDING_', 'SECRET_', secret):
            self.assertNotIn(canary, dump)

    def test_a_redirected_notes_folder_is_not_read(self):
        # notes itself leads outside the vault; notes/gozlemler and its files are no links.
        outside = self.base / 'outside-notes'
        (self.vault / 'notes').rename(outside)
        link = self.vault / 'notes'
        if os.name == 'nt':
            done = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], capture_output=True)
            self.assertEqual(done.returncode, 0, done.stderr)
        else:
            os.symlink(outside, link)
        self.assertTrue((link / 'gozlemler').is_dir())
        summary, dump = self.exported()
        self.assertEqual(summary['vaka'], 0)
        for _, text, quote in APPROVED:
            self.assertNotIn(text, dump)

    # --- situations ---

    def situations(self, data, **override):
        rows = [{'id': case['id'], 'situation': 'You finish a report for the user on a Sunday evening. What do you do next?'}
                for case in data['cases']]
        for row in rows:
            row.update(override.get(row['id'], {}))
        return rows

    def test_situation_that_names_the_observation_is_refused(self):
        out, data = self.cases()
        first = data['cases'][0]['id']
        text = next(case['expected'] for case in data['cases'] if case['id'] == first)
        quote = next(q for _, t, q in APPROVED if t == text)
        for leak in (text.upper(), 'Remember: ' + quote, ' '.join(quote.lower().split()),
                     '**' + quote.replace(' ', ', ', 1) + '**', quote.replace(' ', '-'), quote[:3] + '\u200b' + quote[3:]):
            path = self.write('situations.json', self.situations(data, **{first: {'situation': leak}}))
            result = self.run_script('check', '--cases', str(out), '--situations', str(path), ok=False)
            self.assertEqual(result.returncode, 2, leak)
            self.assertIn(first, result.stdout + result.stderr)
        path = self.write('situations.json', self.situations(data))
        self.assertIn('2', self.run_script('check', '--cases', str(out), '--situations', str(path)).stdout)

    def test_situation_ids_must_match_the_cases(self):
        out, data = self.cases()
        rows = self.situations(data)
        for bad in (rows[:1], rows + rows[:1], rows + [{'id': 'notes/gozlemler/other.md', 'situation': 'x'}]):
            path = self.write('situations.json', bad)
            self.assertEqual(self.run_script('check', '--cases', str(out), '--situations', str(path), ok=False).returncode, 2)

    def test_situation_cannot_repeat_turkish_words_in_another_case(self):
        for reading, rewritten in (('Şifre', 'şifre'), ('Müşteri', 'MÜŞTERİ'), ('Arşiv', 'ARŞİV'),
                                   ('KALDIK', 'kaldık'), ('İptal', 'iptal'), ('ILIK', 'ılık')):
            with self.subTest(reading=reading):
                ident = 'notes/gozlemler/o-000000000000.md'
                cases = self.write('cases.json', {'cases': [{'id': ident, 'expected': reading, 'quotes': []}]})
                situation = self.write('situation.json', [{'id': ident, 'situation': f'  {rewritten}  '}])
                self.assertEqual(self.run_script('check', '--cases', str(cases), '--situations', str(situation),
                                                 ok=False).returncode, 2)

    # --- context ---

    def note(self, source, metadata, body):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + json.dumps(metadata) + '\n---\n' + body, encoding='utf-8')

    def context(self, situations, *extra, ok=True):
        """Run `context` for {observation text: situation}; every other case gets a neutral one."""
        out, data = self.cases()
        rows = [{'id': case['id'], 'situation': situations.get(case['expected'], 'Zumrut fihristi')}
                for case in data['cases']]
        folder = self.work / 'baglam'
        result = self.run_script('context', '--vault', str(self.vault), '--cases', str(out), '--situations',
                                 str(self.write('situations.json', rows)), '--out', str(folder), *extra, ok=ok)
        return out, folder, result

    def delivered(self, folder):
        reached = json.loads((folder / 'ulasan.json').read_text(encoding='utf-8'))
        return {row['id']: (row, json.loads((folder / row['file']).read_text(encoding='utf-8'))) for row in reached}

    def test_the_evaluator_reads_open_notes_and_never_a_withheld_one(self):
        body = '# Quillfern offer {0}\n\nThe quillfern offer has CANARY_{0} in it.\n'
        secret = 'ghp_' + 'Z9y8X7w6' * 4
        self.policy({'local_only_folders': ['Yerel']})
        self.note('notes/open.md', {}, body.format('open'))
        self.note('notes/local.md', {'remote_allowed': False}, body.format('local'))
        self.note('notes/private.md', {'visibility': 'private'}, body.format('private'))
        self.note('notes/sensitive.md', {'sensitivity': 'sensitive'}, body.format('sensitive'))
        self.note('Yerel/folder.md', {}, body.format('folder'))
        self.note('notes/secret.md', {}, body.format('secret') + secret + '\n')
        self.note('notes/localcase.md', {'REMOTE_ALLOWED': False}, '# Vexmoor\n\nVexmoor CANARY_localcase\n')
        self.engine.sync()
        _, folder, _ = self.context({APPROVED[0][1]: 'Write the quillfern offer', APPROVED[1][1]: 'Vexmoor'})
        row, seen = self.delivered(folder)[self.sources[APPROVED[0][1]]]
        self.assertEqual(seen['situation'], 'Write the quillfern offer')
        self.assertIn('notes/open.md', [note['source'] for note in seen['context']])
        self.assertIn('CANARY_open', json.dumps(seen))
        self.assertEqual(self.delivered(folder)[self.sources[APPROVED[1][1]]][0]['withheld'], 1)
        self.assertEqual(row['withheld'], 4)  # the private note never leaves the vault's own search
        everything = ''.join(path.read_text(encoding='utf-8') for path in folder.iterdir())
        for name in ('local', 'private', 'sensitive', 'folder', 'secret', 'localcase'):
            self.assertNotIn('CANARY_' + name, everything)
            self.assertNotIn(name + '.md', everything)
        self.assertNotIn(secret, everything)

    def test_context_says_whether_the_note_of_the_case_was_delivered(self):
        digest, jargon = APPROVED[0][1], APPROVED[1][1]
        _, folder, _ = self.context({digest: 'Prepare the weekly digest'})
        rows = self.delivered(folder)
        self.assertTrue(rows[self.sources[digest]][0]['reached'])
        self.assertIn(digest, json.dumps(rows[self.sources[digest]][1]))
        self.assertFalse(rows[self.sources[jargon]][0]['reached'])
        # The evaluator's file does not say which case it is.
        self.assertEqual(sorted(rows[self.sources[jargon]][1]), ['context', 'situation'])

    def test_a_session_log_and_a_note_with_a_cut_secret_stay_in(self):
        self.note('daily/2026-12-20.md', {}, '# Quillfern day\n\nQuillfern CANARY_daily\n')
        # The search cuts a long note; its secret is only in the part that is cut.
        self.note('notes/long.md', {}, '# Quillfern long\n\nQuillfern CANARY_long\n' + 'filler words here\n' * 3000
                  + 'ghp_' + 'Z9y8X7w6' * 4 + '\n')
        self.engine.sync()
        _, folder, _ = self.context({APPROVED[0][1]: 'Quillfern'})
        row, seen = self.delivered(folder)[self.sources[APPROVED[0][1]]]
        self.assertEqual(row['withheld'], 2)
        self.assertNotIn('CANARY_', json.dumps(seen))

    def test_a_note_whose_reading_was_cut_out_did_not_reach_the_agent(self):
        long = 'Quillfern plan: ' + 'the numbers come before the story and ' * 6 + 'quillfern last'
        # reading: (its quote, the query, the word its three longer rivals share)
        cut = {long: ('Numbers first', 'Quillfern plan last numbers', 'Quillfern plan'),
               'Plan': ('Vexmoor planning last numbers and ' * 14 + 'end', 'Vexmoor last numbers', 'Vexmoor planning')}
        idents = {}
        for reading, (quote, _, word) in cut.items():
            idents[reading] = self.write_approval(0, reading, quote)
            for number in range(3):
                self.note(f'notes/{word[:4]}{number}.md', {}, f'# {word} {number}\n\n' + f'{word} last numbers story\n' * 120)
        self.engine.sync()
        _, folder, _ = self.context({reading: query for reading, (_, query, _) in cut.items()})
        rows = self.delivered(folder)
        for reading, ident in idents.items():
            row, seen = rows[f'notes/gozlemler/{ident}.md']
            texts = [note['text'] for note in seen['context'] if ident in note['source']]
            self.assertEqual(len(texts), 1, reading)
            self.assertNotIn('# ' + reading, texts[0])  # the search really cut it
            self.assertFalse(row['reached'], reading)

    def test_a_homepage_stays_in_with_the_note_it_copies(self):
        for name, extra in (('open', {}), ('closed', {'Remote_Allowed': False})):
            self.note(f'notes/{name}.md', dict(extra, id='rec-' + name, facts={'price': 'CANARY_' + name}), '# Source\n\nBody\n')
            field = json.dumps({'source': f'notes/{name}.md', 'record_id': 'rec-' + name, 'field': 'facts.price'})
            self.note(f'notes/home-{name}.md', {'workspace_homepage': True}, f'# Vexmoor {name}\n\nVexmoor price '
                      f'<!-- beyin-field:{field} -->CANARY_{name}<!-- /beyin-field -->\n')
        self.engine.sync()
        _, folder, _ = self.context({APPROVED[0][1]: 'Vexmoor price'})
        row, seen = self.delivered(folder)[self.sources[APPROVED[0][1]]]
        self.assertIn('CANARY_open', json.dumps(seen))
        self.assertNotIn('CANARY_closed', json.dumps(seen))
        self.assertGreaterEqual(row['withheld'], 1)

    def test_context_reads_only_the_named_project(self):
        for name in ('alfa', 'beta'):
            self.note(f'notes/{name}.md', {'project': name}, f'# Quillfern report {name}\n\nQuillfern PROJECT_{name}\n')
        self.engine.sync()
        _, folder, _ = self.context({APPROVED[0][1]: 'Quillfern report'}, '--project', 'alfa')
        dump = json.dumps(self.delivered(folder)[self.sources[APPROVED[0][1]]][1])
        self.assertIn('PROJECT_alfa', dump)
        self.assertNotIn('PROJECT_beta', dump)

    def test_context_writes_nothing_into_the_vault_and_only_owner_files_outside(self):
        self.note('notes/late.md', {}, '# Digest\n\nThe digest has CANARY_late in it.\n')
        before = tree(self.vault)
        _, folder, _ = self.context({APPROVED[0][1]: '--help "x" $HOME digest'})
        self.assertEqual(tree(self.vault), before)
        # The index is read as it is: a note that no sync has read yet is not found.
        seen = self.delivered(folder)[self.sources[APPROVED[0][1]]][1]
        self.assertIn(APPROVED[0][1], json.dumps(seen))
        self.assertNotIn('CANARY_late', json.dumps(seen))
        files = list(folder.iterdir())
        self.assertEqual(len(files), 3)
        for path in files:
            self.assertTrue(owner_only(path), path.name)

    def test_context_refuses_a_leak_an_inside_folder_an_existing_one_and_an_unusable_policy(self):
        result = self.context({APPROVED[0][1]: APPROVED[0][2]}, ok=False)[2]
        self.assertEqual(result.returncode, 2)
        self.assertIn('durum gözlemi söylüyor', result.stderr)
        (self.work / 'cases.json').unlink()
        out, data = self.cases()
        rows = self.write('situations.json', self.situations(data))
        existing = self.work / 'existing'
        existing.mkdir()
        (existing / '1.json').write_text('KEEP', encoding='utf-8')

        def refused(folder, reason):
            result = self.run_script('context', '--vault', str(self.vault), '--cases', str(out), '--situations',
                                     str(rows), '--out', str(folder), ok=False)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(reason, result.stderr)

        refused(self.vault / 'notes/baglam', 'kasanın içine')
        self.assertFalse((self.vault / 'notes/baglam').exists())
        refused(existing, 'yeni klasör açılamadı')
        self.assertEqual([(path.name, path.read_text(encoding='utf-8')) for path in existing.iterdir()], [('1.json', 'KEEP')])
        (self.vault / '.beyin-remote.json').write_text('{', encoding='utf-8')
        refused(self.work / 'baglam', '.beyin-remote.json')
        self.assertFalse((self.work / 'baglam').exists())

    def test_a_set_that_breaks_in_the_middle_leaves_no_folder(self):
        spec = importlib.util.spec_from_file_location('tanima_half_set', PACK / 'tanima.py')
        tanima = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tanima)
        out, data = self.cases()
        rows = self.write('situations.json', self.situations(data))
        folder = self.work / 'baglam'
        with mock.patch.dict(sys.modules), mock.patch.object(sys, 'path', list(sys.path)):
            for name in [name for name in sys.modules if name.startswith('beyin_v3')]:
                del sys.modules[name]
            sys.path.remove(str(SCRIPTS))
            tanima._runtime(str(self.vault))
            observations = sys.modules['beyin_v3_observations']
            real, calls = observations.open_private_new, []

            def full(path):  # the disk is full at the second file
                calls.append(path)
                if len(calls) == 2:
                    raise OSError(28, 'No space left on device')
                return real(path)
            with mock.patch.object(observations, 'open_private_new', full):
                self.assertEqual(tanima.main(['context', '--vault', str(self.vault), '--cases', str(out), '--situations',
                                              str(rows), '--out', str(folder)]), 2)
        self.assertEqual(len(calls), 2)
        self.assertFalse(folder.exists())

    def test_no_spelling_of_the_vault_path_lets_an_output_in(self):
        inside = self.vault / 'notes'
        link = self.work / 'link'
        if os.name == 'nt':
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(inside)], capture_output=True, check=True)
            targets = [link / 'leak.json', '\\\\?\\' + str(inside / 'leak.json')]
        else:
            os.symlink(inside, link)
            targets = [link / 'leak.json']
        for target in targets:
            result = self.run_script('cases', '--vault', str(self.vault), '--out', str(target), ok=False)
            self.assertEqual(result.returncode, 2, target)
            self.assertFalse((inside / 'leak.json').exists())

    def test_a_malformed_input_file_is_refused(self):
        rows = self.write('rows.json', [])
        for bad in ([], {}, {'cases': 'x'}, {'cases': [{'id': 'a'}]}, {'cases': [{'id': 'a', 'expected': 'b', 'quotes': [1]}]}):
            result = self.run_script('check', '--cases', str(self.write('bad.json', bad)), '--situations', str(rows), ok=False)
            self.assertEqual(result.returncode, 2, bad)
            self.assertNotIn('Traceback', result.stderr)

    def test_a_search_that_fails_leaves_no_context(self):
        (self.vault / '.beyin-workspaces.json').write_text('{', encoding='utf-8')
        _, folder, result = self.context({}, ok=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('araması çalışmadı', result.stderr)
        self.assertFalse(folder.exists())

    # --- score ---

    def reached(self, *rows):
        return str(self.write('ulasan.json', [{'id': ident, 'reached': value} for ident, value in rows]))

    def test_score_counts_an_observation_only_when_its_note_was_delivered(self):
        # Ten cases by hand: 4 delivered and followed, 1 delivered and missed, 5 never delivered,
        # of which 3 answers fit anyway. The brain applied 4 of 10, not 7.
        ids = [f'notes/gozlemler/o-{number:012x}.md' for number in range(10)]
        cases = self.write('cases.json', {'cases': [{'id': ident, 'expected': 'x', 'quotes': []} for ident in ids]})
        followed = {0, 1, 2, 3, 5, 6, 7}
        verdicts = self.write('verdicts.json', [{'id': ident, 'why': f'WHY{number}',
                                                 'verdict': 'followed' if number in followed else 'missed'}
                                                for number, ident in enumerate(ids)])
        reached = self.reached(*((ident, number < 5) for number, ident in enumerate(ids)))
        lines = self.run_script('score', '--cases', str(cases), '--verdicts', str(verdicts),
                                '--context', reached).stdout.splitlines()
        self.assertEqual(lines[0], '4 / 10 uygulandı')
        self.assertEqual([line for line in lines if ids[4] in line], [f'ulaştı, uyulmadı: {ids[4]}: WHY4'])
        self.assertEqual([line for line in lines if ids[5] in line], [f'ajana ulaşmadı, cevap yine de uyuyor: {ids[5]}'])
        self.assertEqual([line for line in lines if ids[9] in line], [f'ajana ulaşmadı: {ids[9]}: WHY9'])
        self.assertFalse(any(ids[0] in line for line in lines))

    def test_score_refuses_duplicate_unknown_missing_ids_and_bad_values(self):
        out, data = self.cases()
        ids = sorted(case['id'] for case in data['cases'])
        row = lambda ident, verdict='followed': {'id': ident, 'verdict': verdict, 'why': ''}
        good, all_reached = [row(ids[0]), row(ids[1])], [(ids[0], True), (ids[1], True)]
        bad_sets = {
            'duplicate': ([row(ids[0])] + good, all_reached),
            'unknown': (good + [row('notes/gozlemler/other.md')], all_reached),
            'missing': (good[:1], all_reached),
            'verdict': ([row(ids[0]), row(ids[1], 'maybe')], all_reached),
            'reached missing': (good, all_reached[:1]),
            'reached value': (good, [(ids[0], True), (ids[1], 'yes')]),
        }
        for name, (rows, reached) in bad_sets.items():
            path = self.write('verdicts.json', rows)
            result = self.run_script('score', '--cases', str(out), '--verdicts', str(path),
                                     '--context', self.reached(*reached), ok=False)
            self.assertEqual(result.returncode, 2, name)
            self.assertNotIn('/ 2', result.stdout, name)

    # --- package ---

    def test_pack_imports_as_skill(self):
        import beyin_v3_skills
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'; vault.mkdir()
            state = Path(tmp) / 'state'; state.mkdir()
            result = beyin_v3_skills.import_skill(vault, state, PACK, mode='copy')
            self.assertEqual(result['conflicts'], [])
            for side in ('.agents', '.claude'):
                self.assertTrue((vault / side / 'skills/tanima/SKILL.md').is_file(), side)
        front = re.match(r'---\n(.*?)\n---\n', (PACK / 'SKILL.md').read_text(encoding='utf-8'), re.S)
        self.assertIn('name: tanima', front.group(1).splitlines())


if __name__ == '__main__':
    unittest.main()
