#!/usr/bin/env python3
"""extras/tanima is an optional, standalone pack: how well the brain applies what the user approved.

`tanima.py cases` turns each approved observation note (notes/gozlemler/, written by
`observation approve`) into one case; rejected notes and pending ledger rows never become cases.
`check` refuses a situation that names the observation, so the evaluator cannot copy the answer.
`score` counts only a complete, unique verdict set. The script writes nothing into the vault.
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


def exportable(path):
    """The user's explicit export permission on one approval note (`remote_allowed: true`)."""
    text = path.read_text(encoding='utf-8')
    assert '"visibility": "internal"' in text
    path.write_bytes(text.replace('"visibility": "internal"', '"visibility": "internal", "remote_allowed": true', 1)
                     .encode('utf-8'))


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
        engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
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
                exportable(self.vault / self.sources[text])
            elif (kind, text, quote) == REJECTED:
                beyin_v3_observations.decide(engine, ident, 'reject', reason='Not true')
        # An approval the user withdrew later (#91 fields by note-edit) is no case either.
        ident = beyin_v3_observations.add(self.vault, self.state, SESSION, *WITHDRAWN)['id']
        source = approve(ident)
        path = self.vault / source
        exportable(path)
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
        self.assertEqual(summary['vaka'], 2)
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
        self.assertEqual(summary['vaka'], 0)
        self.assertEqual(json.loads(dump)['cases'], [])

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

    def test_an_approval_without_explicit_export_permission_stays_in(self):
        for name, extra in (('absent', {}), ('false', {'remote_allowed': False})):
            text, quote = f'NOPERMIT_TEXT_{name}', f'NOPERMIT_QUOTE_{name}'
            ident = self.write_approval(0, text, quote)
            path = self.vault / f'notes/gozlemler/{ident}.md'
            metadata = json.loads(path.read_text(encoding='utf-8').split('---\n')[1])
            metadata.pop('remote_allowed')
            metadata.update(extra)
            path.write_text('---\n' + json.dumps(metadata) + f'\n---\n# {text}\n\n{text}\n\nKanıt: "{quote}"\n',
                            encoding='utf-8')
        summary, dump = self.exported()
        self.assertEqual((summary['vaka'], summary['disa_aktarilmayan']), (2, 2))
        self.assertNotIn('NOPERMIT_', dump)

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
        for leak in (text.upper(), 'Remember: ' + quote, ' '.join(quote.lower().split())):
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

    # --- score ---

    def test_score_counts_followed_and_lists_missed(self):
        out, data = self.cases()
        ids = sorted(case['id'] for case in data['cases'])
        path = self.write('verdicts.json', [{'id': ids[0], 'verdict': 'followed', 'why': 'short'},
                                            {'id': ids[1], 'verdict': 'missed', 'why': 'used jargon'}])
        result = self.run_script('score', '--cases', str(out), '--verdicts', str(path))
        self.assertIn('1 / 2', result.stdout)
        self.assertIn(ids[1], result.stdout)
        self.assertNotIn(ids[0], result.stdout)

    def test_score_refuses_duplicate_unknown_missing_ids_and_bad_verdicts(self):
        out, data = self.cases()
        ids = sorted(case['id'] for case in data['cases'])
        row = lambda ident, verdict='followed': {'id': ident, 'verdict': verdict, 'why': ''}
        bad_sets = {
            'duplicate': [row(ids[0]), row(ids[0]), row(ids[1])],
            'unknown': [row(ids[0]), row(ids[1]), row('notes/gozlemler/other.md')],
            'missing': [row(ids[0])],
            'verdict': [row(ids[0]), row(ids[1], 'maybe')],
        }
        for name, rows in bad_sets.items():
            path = self.write('verdicts.json', rows)
            result = self.run_script('score', '--cases', str(out), '--verdicts', str(path), ok=False)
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
