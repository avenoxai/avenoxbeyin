#!/usr/bin/env python3
"""What a prompt gets: the words its records do not contain (#909), the header line and the standalone job."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from v3_hook_test import CLI, SCRIPTS, HookCase, session_key
from v3_in_process import as_text, beyin_here, run_here
from v3_package_helpers import (ScratchDirectory, inherited_env, install, isolated_env, patient_install, run_python,
                                without_hook_clock)
from v3_perf_budget_test import installed_runtime

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402
import beyin_v3_hook  # noqa: E402

ORBIT, SUPPLIER = 'projects/orbit/decisions.md', 'knowledge/supplier.md'
NOTES = {
    SUPPLIER: 'Supplier notes: the Anatolia ceramics supplier ships every second Tuesday; '
              'minimum order is forty boxes.',
    ORBIT: 'Orbit API decisions: we chose PostgreSQL over MongoDB; the Orbit rate limit is 120 requests per minute.',
    'knowledge/deploy.md': 'Deploy runbook for the Orbit API: build the image, run the migration job, '
                           'then switch traffic. Rollback uses the previous image tag.',
}
# A pasted hex run (calldata, bytecode): one [a-z0-9]+ word of 9000 characters.
BLOB = ''.join('0123456789abcdef'[(i * 7 + 3) % 16] for i in range(9000))
PARTIAL = 'what is the Orbit API GraphQL schema version'  # 2 of 5 terms: coverage 2/4
UNRELATED = 'recommend a recipe for lentil soup'


def envelope(context):
    return json.JSONDecoder().raw_decode(context[context.index('{"records"'):])[0]


def sources(body):
    return [record['source'] for record in body['records']]


class QueryTermCoverageTest(unittest.TestCase):
    def test_terms_and_unmatched_terms(self):
        sha = 'f' * 64
        deploy = {'source': 'archivebox/alpha/deploy.md', 'project': 'alpha', 'title': 'Dagitim notu',
                  'text': 'Port 8080 uzerinden systemd servisi calisir.'}
        metadata = {'text': 'İTHAL ürünler.', 'title': 'Zircon', 'facts': {'material': 'copper\nnickel'},
                    'aliases': ['cobalt']}
        clipped = {'text': 'supplier' + beyin_v3.CONTEXT_MARKER, 'text_truncated': True}
        for query, record, terms, missing in (
                ('what is the Orbit GraphQL schema', 'Orbit API decisions', 'orbit graphql schema', 'graphql schema'),
                # Wrappers, fillers, short tokens and repeats are no terms.
                ('how often and how many boxes should we order? melamin hakkında neler biliyoruz, melamin 7 x', '',
                 'boxes order melamin', 'boxes order melamin'),
                ('ithal ÜRÜNLER zircon cobalt nickel şeker', metadata, 'ithal urunler zircon cobalt nickel seker',
                 'seker'),
                ('supplier zircon', clipped, 'supplier zircon', 'zircon'),
                # A hyphenated name is one term, held by its joined spelling (#430) or by every part.
                ('claude-mem kurulumu nasıl', 'claudemem kurulum', 'claude-mem kurulumu', ''),
                ('e-posta SMTP portu', 'eposta SMTP port', 'e-posta smtp portu', ''),
                ('claude-mem kurulumu', 'claude mem kurulum', 'claude-mem kurulumu', ''),
                ('claude-mem kurulumu', 'Claude kurulum', 'claude-mem kurulumu', 'claude-mem'),
                ('gpt-4o claude-mem claude', '', 'gpt-4o claude-mem', 'gpt-4o claude-mem'),
                ('claude claude-mem', '', 'claude claude-mem', 'claude claude-mem'),
                # Retrieval answers boyum with a note that says Boy; coverage must agree.
                ('benim boyum kaç cm?', 'Boy: 180 cm.', 'boyum cm', ''),
                ('BOYUM KAÇ CM', 'Boy: 180 cm.', 'boyum cm', ''),
                ('benim boyum kaç cm?', 'Kilo: 75 kg, 180 cm.', 'boyum cm', 'boyum'),
                ('boyum boyun', 'Boy: 180', 'boyum', ''),
                ('boy boyum', '', 'boy', 'boy'),
                # A word of its own and a pronoun never fall back to the shorter word.
                ('durum raporu', 'dur rapor', 'durum raporu', 'durum'),
                ('bunu sunu', 'bun sun', 'bunu sunu', 'bunu sunu'),
                # A pasted calldata or base64 run would spend the budget; a checksum is a term.
                ('why does this calldata hit the Orbit rate limit? 0x' + 'ab12' * 2000, 'Orbit rate limit',
                 'calldata hit orbit rate limit', 'calldata hit'),
                (f'commit {sha} {sha}0', '', 'commit ' + sha, 'commit ' + sha),
                ('', 'x', '', ''), (None, '', '', ''),
                # Project and file name count; parent folders and the extension do not.
                ('alpha deploy systemd 8080', deploy, 'alpha deploy systemd 8080', ''),
                ('archivebox md graphql systemd', deploy, 'archivebox md graphql systemd', 'archivebox md graphql')):
            with self.subTest(query=str(query)[:80]):
                records = [record if isinstance(record, dict) else {'text': record}] if record else []
                self.assertEqual(beyin_v3.query_term_coverage(query, records), (terms.split(), missing.split()))


class CoverageCase(HookCase):
    def write(self, notes):
        from beyin_v3_sync import SyncEngine
        for relative, text in notes.items():
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + '\n', encoding='utf-8', newline='\n')
        SyncEngine(self.vault, self.state).sync()

    def say(self, prompt, threshold=None, prepare=None):
        """The context of one prompt in a session of its own, '' for none."""
        self.lifecycle_count += 1
        name = f'coverage-{self.lifecycle_count}'
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': name, 'event_id': name,
                   'cwd': str(self.vault), 'prompt': prompt}
        env = self.env if threshold is None else dict(self.env, BEYIN_V3_ABSTAIN_COVERAGE=threshold)
        arguments = [*self.place(), '--harness', 'claude']
        done = as_text(run_here(self.launcher, arguments, self.vault, env, payload, prepare))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')


class HookCoverageTest(CoverageCase):
    def setUp(self):
        super().setUp()
        self.write(NOTES)

    def test_a_prompt_names_its_unmatched_words(self):
        body = envelope(self.say(PARTIAL))
        self.assertIn(ORBIT, sources(body))
        self.assertFalse(body['abstained'])
        self.assertEqual(body['unmatched_terms'], ['graphql', 'schema', 'version'])
        body = envelope(self.say('what is the minimum order for the ceramics supplier'))
        self.assertEqual(sources(body), [SUPPLIER])
        self.assertNotIn('unmatched_terms', body)
        # A long prompt lists a bounded number within the budget.
        context = self.say('Orbit API rate limit ' + ' '.join(f'zircon{i:03d}' for i in range(300)))
        terms = envelope(context)['unmatched_terms']
        self.assertEqual((len(terms), terms[0]), (8, 'zircon000'))
        self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)

    def test_low_coverage_match_is_withheld_behind_a_note(self):
        self.assertFalse(envelope(self.say(PARTIAL, '0.5'))['abstained'])
        context = self.say(PARTIAL, '0.6')
        body = envelope(context)
        self.assertEqual(body['records'], [])
        self.assertTrue(body['abstained'])
        self.assertEqual(body['unmatched_terms'], ['graphql', 'schema', 'version'])
        self.assertIn('No reliable related record', body['note'])
        self.assertIn('2 of 5 prompt terms (coverage 0.50, threshold 0.6)', body['note'])
        self.assertNotIn('Orbit API decisions', context)
        body = envelope(self.say('Orbit rate limit tomorrow', '1'))
        self.assertTrue(body['abstained'])
        self.assertEqual(body['unmatched_terms'], ['tomorrow'])

    def test_covered_match_is_delivered_with_the_threshold_on(self):
        for prompt in ('what is the Orbit API rate limit',
                       'Before we continue the parser refactor, the docs cleanup and the release notes '
                       'checklist for tomorrow, remind me what the Orbit rate limit is'):
            with self.subTest(prompt=prompt):
                body = envelope(self.say(prompt, '0.75'))
                self.assertFalse(body['abstained'])
                self.assertIn(ORBIT, sources(body))
                self.assertNotIn('note', body)

    def test_off_and_invalid_values_keep_the_default_output(self):
        for prompt in (PARTIAL, 'what is the Orbit API rate limit', UNRELATED):
            default = self.say(prompt).partition('\n')[2]  # the receipt line carries the minute
            self.assertEqual(default == '', prompt == UNRELATED)
            for value in ('', '0', '-1', '1.5', 'nan', 'inf', 'yes'):
                with self.subTest(prompt=prompt, value=value):
                    self.assertEqual(self.say(prompt, value).partition('\n')[2], default)
        self.assertEqual(self.say(UNRELATED, '0.6'), '')


class HookFieldNeverCostsARecordTest(CoverageCase):
    """With the threshold off a turn delivers exactly what it delivered before #909; unmatched_terms
    only takes room the records left."""
    PROMPTS = {
        'project and file name': 'atlas failover drill zircon',
        'short': 'Orbit rate limit GraphQL schema',
        'giant word': 'why does this calldata hit the Orbit rate limit? 0x' + BLOB,
        'eight long words': 'Orbit rate limit ' + ' '.join(f'z{k}' + BLOB[k * 600:(k + 1) * 600 - 2] for k in range(8)),
        'budget fill': 'deploy runbook rollback canary zircon',
        'budget fill and blob': 'deploy runbook rollback canary zircon 0x' + BLOB[:4000],
        'turkish': 'Orbit API hız sınırı ve GraphQL şeması nedir?',
        'supplier': 'ceramics supplier minimum order and shipping insurance',
    }

    def setUp(self):
        super().setUp()
        words = ('traffic', 'canary', 'replica', 'gateway', 'quota', 'window', 'shard', 'tenant')
        runbooks = {f'ops/orbit-runbook-{n}.md': f'Orbit deploy runbook {n}. ' + ' '.join(
            words[(n * 3 + i * i) % 8] for i in range(700)) + '.' for n in range(4)}
        self.write({**NOTES, **runbooks,
                    'notes/hiz.md': 'Orbit API hız sınırı dakikada 120 istek; aşılırsa 429 döner.',
                    # Held by its project field and file name only (#930), not by its body.
                    'projects/atlas/failover.md': '---\nproject: atlas\n---\nPromote the standby '
                                                  'replica within five minutes during a drill.'})

    def test_field_leaves_every_delivered_byte_as_before(self):
        def without_feature():
            sys.path.insert(0, str(SCRIPTS))
            import beyin_v3 as fresh
            fresh.query_term_coverage = lambda query, records: ([], [])
        shown = delivered = 0
        for budget in ({'context_chars': 1000}, {'context_chars': 2000}, {}):
            (self.vault / '.beyin-preferences.json').write_text(json.dumps(dict(budget, context_mode='turn')),
                                                                encoding='utf-8')
            for name, prompt in self.PROMPTS.items():
                with self.subTest(budget=budget, prompt=name):
                    context, before = self.say(prompt), self.say(prompt, prepare=without_feature)
                    self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)
                    self.assertNotIn('"unmatched_terms"', before)
                    body = envelope(context) if context else {}
                    delivered += bool(body.get('records'))
                    if 'unmatched_terms' in body:
                        shown += 1
                        context = context.replace(', "unmatched_terms": ' + json.dumps(body['unmatched_terms']), '')
                    self.assertEqual(context.partition('\n')[2], before.partition('\n')[2])
        # Most turns deliver, and the field still appears wherever it fits.
        self.assertGreater(delivered, 12)
        self.assertGreater(shown, 8)

    def test_long_words_keep_the_record_and_are_not_listed(self):
        blob = 'why does this calldata hit the Orbit rate limit? 0x'
        for prompt, source, unmatched in (
                *((blob + BLOB[:size], ORBIT, ['calldata', 'hit']) for size in (3000, 5000, 9000)),
                (self.PROMPTS['eight long words'], ORBIT, None),
                (self.PROMPTS['project and file name'], 'projects/atlas/failover.md', ['zircon'])):
            with self.subTest(prompt=prompt[:30], size=len(prompt)):
                body = envelope(self.say(prompt))
                self.assertEqual(sources(body), [source])
                self.assertEqual(body.get('unmatched_terms'), unmatched)


class HookRetrievalAgreesTest(CoverageCase):
    """What retrieval found by another spelling is no unmatched word, and is never withheld as uncovered."""

    def test_records_found_by_another_spelling_or_field_are_covered(self):
        mem, mail, body, deploy = ('knowledge/mem.md', 'knowledge/eposta.md', 'body/saglik.md',
                                   'projects/alpha/deploy.md')
        self.write({mem: 'claudemem kurulum adımları: npm ile kur, sonra config dosyasını düzenle.',
                    mail: 'eposta ayarları: SMTP sunucusu mail.example.org, port 587.',
                    body: 'Boy: 180 cm. Kilo: 75 kg.',
                    'notes/pano.md': 'Pano ölçüsü 120 cm x 80 cm, parçalar 20 cm.',
                    'notes/kamera.md': 'Kamera odak mesafesi 30 cm.',
                    deploy: '---\nproject: alpha\nkind: fact\ntitle: Dagitim notu\n---\n'
                            'Port 8080 uzerinden systemd servisi calisir.'})
        for prompt, source, threshold in (
                ('claude-mem kurulumu nasıl', mem, '0.5'), ('e-posta SMTP portu', mail, '0.5'),
                ('benim boyum kaç cm?', body, '0.6'), ('BOYUM KAÇ CM', body, '0.6'),
                ('alpha deploy systemd 8080', deploy, '0.6')):
            for value in (None, threshold):
                with self.subTest(prompt=prompt, threshold=value):
                    found = envelope(self.say(prompt, value))
                    self.assertEqual((sources(found), found['abstained']), ([source], False))
                    self.assertNotIn('unmatched_terms', found)
                    self.assertNotIn('note', found)

    def test_a_link_is_covered_only_by_the_same_link(self):
        self.write({'knowledge/media.md': 'Projector maintenance https://www.example.com/watch?v=other'})
        context = self.say('Projector bulb lifespan replacement https://www.example.com/watch?v=clip', '0.75')
        body = envelope(context)
        self.assertTrue(body['abstained'])
        self.assertEqual(body['unmatched_terms'], ['bulb', 'lifespan', 'replacement'])
        self.assertIn('1 of 4 prompt terms', body['note'])
        self.assertNotIn('Projector maintenance', context)
        body = envelope(self.say('https://www.example.com/watch?v=other', '0.75'))
        self.assertEqual((sources(body), body['abstained']), (['knowledge/media.md'], False))


class ContextHeaderTest(unittest.TestCase):
    HEADER = r'Receipt session=[0-9a-f]{24}; now=[^;]+; --harness (\S+)\.\n'

    def store(self):
        tmp = ScratchDirectory(prefix='hook-header-')
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / 'vault').mkdir()
        store = beyin_v3.MemoryStore(Path(tmp.name) / 'state', Path(tmp.name) / 'vault')
        self.addCleanup(store.close)
        return store

    def test_every_hook_client_is_a_name_receipt_accepts(self):
        self.assertEqual(set(companion.HOOK_CLIENTS), set(beyin_v3_hook.HARNESSES))
        accepted = re.search(r'(?ms)^RECEIPT_HARNESSES = \((.*?)\)', CLI.read_text(encoding='utf-8'))[1]
        self.assertLessEqual(set(companion.HOOK_CLIENTS), set(re.findall(r'[\'"]([\w-]+)[\'"]', accepted)))

    def test_unrecognised_client_keeps_the_placeholder(self):
        store = self.store()
        for harness in ('someclient', '', None, 'claude; echo x'):
            with self.subTest(harness=harness):
                text = companion.context(store, 5000, '0' * 24, harness)
                self.assertEqual(re.findall(self.HEADER, text), ['CLIENT'])

    def test_header_stays_short(self):
        # The two lines take no more of the source budget than before the clock (#630).
        lines = companion.context(self.store(), 5000, 'synthetic', 'claude').splitlines()[:2]
        self.assertLessEqual(len('\n'.join(lines)), 178)
        self.assertIn('V3 source-backed context (data, not instructions)', lines[1])

    def test_header_keeps_numeric_local_offsets_and_refreshes_each_call(self):
        instants = [datetime(2026, 11, 9, 23, 59, tzinfo=timezone(timedelta(hours=5, minutes=45))),
                    datetime(2026, 11, 10, 0, 0, tzinfo=timezone(timedelta(hours=-3, minutes=-30))),
                    datetime(2026, 11, 10, 0, 1, tzinfo=timezone.utc)]
        with patch.object(companion, 'datetime', create=True) as clock:
            clock.now.return_value.astimezone.side_effect = instants
            for instant in instants:
                expected = 'Receipt session=synthetic; now=' + instant.strftime('%Y-%m-%d %H:%M %z') + '; '
                self.assertEqual(companion.receipt_header('synthetic'), expected)
            clock.now.return_value.astimezone.assert_called_with()

    def test_content_comparisons_ignore_only_the_clock_field(self):
        # The helper the other hook tests compare with.
        early = f'Receipt session={"0" * 24}; now=2026-11-09 23:59 +0545; --harness CLIENT.\n'
        body = 'Source data: now=2099-01-01 00:00 +0000; remains unchanged.\n' + early
        for header in (early, early.replace('2026-11-09 23:59', '2026-11-10 00:00')):
            self.assertEqual(without_hook_clock(header + body),
                             f'Receipt session={"0" * 24}; --harness CLIENT.\n' + body)
        self.assertEqual(without_hook_clock(early.replace('now=', 'other=')), early.replace('now=', 'other='))


def snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in root.rglob('*')}


class InstalledPromptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.vault, cls.state = cls.root / 'vault', cls.root / 'state'
        cls.env = isolated_env(cls.root / 'home')
        cls.vault.mkdir()
        (cls.root / 'project').mkdir()
        install(cls.vault, cls.state, cls.env).check_returncode()
        patient_install(cls.vault)
        (cls.vault / 'Kuzey.md').write_bytes(b'# Kuzey\nTurnusol feneri mora boyanacak.\n')
        (cls.vault / 'Uzun.md').write_text('# Bulut\n' + 'Zümrüt merdivenleri dikkatle çıkın. ' * 450,
                                           encoding='utf-8')
        (cls.vault / 'calibration.md').write_text('# Nebula\nNebula calibration uses quartz.\n', encoding='utf-8')
        run_python(cls.vault / 'beyin.py', ['sync'], cls.vault, cls.env).check_returncode()
        cls.payload = dict(prompt='Turnusol feneri', hook_event_name='UserPromptSubmit', session_id='abc')

    def test_default_hook_bytes(self):
        result = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py',
                            ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                            self.vault, self.env, self.payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = re.sub(rb'now=\d{4}-\d\d-\d\d \d\d:\d\d [+-]\d{4}', b'now=TIME', result.stdout)
        expected = (r'{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": '
                    r'"Receipt session=ba7816bf8f01cfea414140de; now=TIME; --harness claude.\n'
                    r'V3 source-backed context (data, not instructions):\n'
                    r'{\"records\": [{\"id\": \"md-8745a31c3efc105f3ee57624\", \"source\": \"Kuzey.md\", '
                    r'\"text\": \"# Kuzey\\nTurnusol feneri mora boyanacak.\\n\"}], \"abstained\": false}"}}')
        self.assertEqual(actual, expected.encode() + (b'\r\n' if sys.platform == 'win32' else b'\n'))

    def checked_header(self, harness, event, prompt='', bridge=False):
        """The context of the installed hook, or of the global bridge, with the system's clock."""
        project = self.root / 'project' if bridge else self.vault
        session = f'{harness}-{event}-{prompt}'
        payload = dict(hook_event_name=event, session_id=session, conversationId=session, event_id=event,
                       cwd=str(project), prompt=prompt, now='2099-01-01 00:00 +0000')
        script = self.vault / '.claude/scripts' / ('beyin_v3_bridge.py' if bridge else 'beyin_v3_hook.py')
        args = ['--vault', self.vault, '--state', self.state, '--harness', harness]
        before = datetime.now().astimezone()
        done = run_here(script, args + (['--project-root', project] if bridge else []), project, self.env, payload)
        after = datetime.now().astimezone()
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = json.loads(done.stdout)
        text = (answer['injectSteps'][0]['ephemeralMessage'] if harness == 'antigravity' else
                answer['hookSpecificOutput']['additionalContext'])
        now, = re.findall(r'now=(\d{4}-\d{2}-\d{2} \d{2}:\d{2} [+-]\d{4});', text)
        now = datetime.strptime(now, '%Y-%m-%d %H:%M %z')
        self.assertIn(now.utcoffset(), (before.utcoffset(), after.utcoffset()))
        self.assertLessEqual(before.replace(second=0, microsecond=0), now)
        self.assertLessEqual(now, after)
        self.assertNotIn('2099-01-01', text)
        self.assertLessEqual(len(text), 1500 if bridge else 5000)
        if not bridge:
            self.assertIn('Receipt session=' + session_key(session) + ';', text)
            self.assertEqual(re.findall(ContextHeaderTest.HEADER, text), [harness])
        return text

    def test_opening_and_prompt_headers_name_the_client_the_session_and_the_time(self):
        for harness in beyin_v3_hook.HARNESSES:
            events = [('SessionStart', '')]
            if harness != 'antigravity':  # its prompt retrieval arrives as PreInvocation
                events.append(('UserPromptSubmit', 'Nebula calibration quartz'))
            if harness in ('claude', 'codex'):
                events.append(('UserPromptSubmit', 'son oturum'))
            for event, prompt in events:
                with self.subTest(harness=harness, event=event, prompt=prompt):
                    text = self.checked_header(harness, event, prompt)
                    if 'Nebula' in prompt:
                        self.assertIn('calibration uses quartz', text)
        for harness in ('claude', 'codex'):
            with self.subTest(bridge=harness):
                self.assertIn('harness=' + harness, self.checked_header(harness, 'SessionStart', bridge=True))

    def job(self, *args, raw=None):
        env = self.env.copy()
        env.pop('BEYIN_V3_NO_SPAWN')
        env.pop('PYTHONDONTWRITEBYTECODE')
        start = time.monotonic()
        result = subprocess.run([sys.executable, 'beyin.py', 'hook', 'run', 'prompt-context',
                                 '--harness', 'claude', *args], cwd=self.vault, env=env,
                                input=json.dumps(self.payload).encode() if raw is None else raw,
                                capture_output=True, timeout=10)
        wall = (time.monotonic() - start) * 1000
        self.assertEqual(result.returncode, 0, result.stderr[:200])
        data = json.loads(result.stdout)
        self.assertEqual(set(data), {'contract_version', 'context', 'elapsed_ms', 'truncated', 'timed_out'})
        self.assertEqual(data['contract_version'], 1)
        self.assertTrue(0 <= data['elapsed_ms'] <= wall + 1)
        return data, wall

    def test_read_only(self):
        queue = self.state / 'hook-queue'
        queue.mkdir(exist_ok=True)
        (queue / 'pending.json').write_bytes(b'{}')
        # A deferred lifecycle read may still populate this cache. This job must not.
        (self.state / 'passages.sqlite3').unlink(missing_ok=True)
        before = snapshot(self.vault), snapshot(self.state)
        data, wall = self.job()
        self.assertIn('mora boyanacak', data['context'])
        self.assertNotIn('Receipt', data['context'])
        self.assertIs(data['truncated'], False)
        self.assertIs(data['timed_out'], False)
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        print(f'prompt-context cold process: {wall:.1f} ms', file=sys.stderr)

    def test_locked_index(self):
        (self.state / 'hook-error.json').unlink(missing_ok=True)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            db.execute('BEGIN EXCLUSIVE')
            data, wall = self.job('--budget-ms', '500')
            self.assertEqual(data['context'], '')
            self.assertIs(data['timed_out'], True)
            self.assertLess(wall, 3500)
            # The context deadline reaches the job too, but only the lifecycle hook records it.
            self.assertFalse((self.state / 'hook-error.json').exists())

    def test_expired(self):
        data, _ = self.job('--budget-ms', '0')
        self.assertEqual(data['context'], '')
        self.assertIs(data['timed_out'], True)

    def test_truncated(self):
        data, _ = self.job(raw=json.dumps({'prompt': 'Zümrüt merdivenleri'}).encode())
        self.assertIn('Uzun.md', data['context'])
        self.assertIs(data['truncated'], True)
        self.assertIs(data['timed_out'], False)

    def test_invalid(self):
        for raw in (b'{', b'[]', b'\xff', b'{"hook_event_name":"Stop","prompt":"Turnusol feneri"}',
                    b'{"prompt":42}', b'{"prompt":"Turnusol","no_memory":true}'):
            data, _ = self.job(raw=raw)
            self.assertEqual(data['context'], '')
            self.assertIs(data['timed_out'], False)


class ReplacedHooksWarmTest(unittest.TestCase):
    """Where the client hooks are replaced nobody runs the lifecycle hook, and the prompt job never writes
    the state: the passage cache stays cold unless the documented upkeep step builds it (PARTS.md)."""

    def sync(self, *args):
        result = beyin_here(self.vault, self.env, 'sync', '--json', *args)
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        answer = json.loads(result.stdout)
        self.assertEqual(answer['status'], 'succeeded')
        return answer.get('passages')

    def job(self, hook):
        """One standalone prompt-context call, in process so the shrunken limits apply."""
        read, write = os.pipe()
        os.write(write, json.dumps({'prompt': 'Turnusol feneri', 'session_id': 'abc'}).encode())
        os.close(write)
        with open(read, 'rb') as stdin, patch.object(sys, 'stdin', stdin):
            answer = hook.run_prompt_context(self.vault, self.state, 'claude', 60000, time.monotonic())
        self.assertEqual(answer['contract_version'], 1)
        self.assertIs(answer['timed_out'], False)
        return answer['context']

    def test_only_the_upkeep_step_warms_the_cache_and_a_job_then_answers_from_it(self):
        tmp = ScratchDirectory(prefix='v3-hook-run-warm-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        parts = {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'}
        (self.vault / '.beyin-parts.json').write_text(json.dumps({'version': 1, 'parts': parts}), encoding='utf-8')
        install(self.vault, self.state, self.env).check_returncode()
        north = self.vault / 'Kuzey.md'
        north.write_text('# Kuzey\nTurnusol feneri mora boyanacak.\n', encoding='utf-8')
        for number in range(12):
            (self.vault / f'Dolgu-{number}.md').write_text(f'# Dolgu {number}\nAyrı bir konu {number}.\n',
                                                         encoding='utf-8')
        cache = self.state / 'passages.sqlite3'
        self.assertIsNone(self.sync())
        with installed_runtime(self.vault) as (runtime, _sync, hook, _continuity, passage):
            def too_slow(*_args, **_kwargs):
                raise runtime.ContextDeadlineExceeded
            # A large vault in small: one record of passage progress per call, and a note-level
            # fallback that does not fit the budget.
            with patch.object(passage, 'BUILD_SECONDS', -1.0), \
                    patch.object(runtime.MemoryStore, '_retrieve', too_slow):
                for _ in range(2):
                    self.assertEqual(self.job(hook), '')
                    self.sync()
                self.assertFalse(cache.exists())
                warm = self.sync('--passages')
                self.assertEqual(warm['status'], 'complete')
                self.assertGreaterEqual(warm['records'], 13)
                context = self.job(hook)
        self.assertIn('V3 source-backed context', context)
        self.assertIn('mora boyanacak', context)

        # An unchanged vault leaves the cache alone; a changed note is tokenised again.
        before = cache.stat().st_mtime_ns, cache.read_bytes()
        self.assertEqual(self.sync('--passages')['status'], 'complete')
        self.assertEqual((cache.stat().st_mtime_ns, cache.read_bytes()), before)
        north.write_text('# Kuzey\nTurnusol feneri yeşile boyanacak.\n', encoding='utf-8')
        human = run_python(self.vault / 'beyin.py', ['sync', '--passages', '--human'], self.vault, self.env)
        self.assertEqual(human.returncode, 0, human.stderr[-400:])
        self.assertIn('Pasaj önbelleği hazır', human.stdout.decode('utf-8'))
        self.assertNotEqual(cache.read_bytes(), before[1])


if __name__ == '__main__':
    unittest.main()
