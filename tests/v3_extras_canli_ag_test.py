"""extras/canli-ag: the page shows only what Beyin itself would show, only to the browser that logged in,
and its events come only from what the vault and the state really hold. Only synthetic vaults."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACK, SCRIPTS = ROOT / 'extras/canli-ag', ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(PACK))
import beyin_v3
import beyin_v3_usage
from beyin_v3_sync import SyncEngine
from beyin_v3_writelog import session_key
import canli_ag
from v3_package_helpers import inherited_env

BASE = {'knowledge/firin.md', 'knowledge/Sır.md', 'notes/ders.md'}


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='canli-ag-test-', ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'kasa', self.root / 'state'
        self.vault.mkdir(), self.state.mkdir()
        self.note('knowledge/firin.md', '# Fırın\n\nBak: [[Sır|sır notu]] ve [ders](../notes/ders.md).\n\n## Isı\n\nAltı.\n')
        self.note('knowledge/Sır.md', '# Sır karışımı\n\n```\n[[firin]]\n# kod\n```\n')
        self.note('notes/ders.md', '# Ders\n\n[[knowledge/firin#Isı]] [[yok-boyle]]\n')
        self.source = canli_ag.Source(self.vault, self.state)

    def note(self, name, text, at=None):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        if at is not None:
            os.utime(path, (at, at))

    def ids(self):
        return {note['id'] for note in self.source.graph()['notes']}

    def links(self):
        return {tuple(pair) for pair in self.source.graph()['links']}

    def events(self):
        return [(event['kind'], event.get('id')) for event in self.source.poll()]

    def deliver(self, source, at, row=None):
        """Beyin's own record of a note whose text went into a conversation."""
        record = {'id': row or 'md-' + hashlib.sha256(source.encode()).hexdigest()[:24], 'source': source}
        beyin_v3_usage.record_injected(self.state, [record], session='s', turn=str(at),
                                       now=datetime.fromtimestamp(at, timezone.utc))


class NotesTest(Case):
    def test_titles_headings_and_links(self):
        notes = {note['id']: note for note in self.source.graph()['notes']}
        self.assertEqual(set(notes), BASE)
        self.assertEqual((notes['knowledge/firin.md']['title'], notes['knowledge/firin.md']['folder']), ('Fırın', 'knowledge'))
        self.assertEqual(notes['knowledge/firin.md']['headings'], [{'text': 'Isı', 'level': 2, 'line': 4}])
        self.assertEqual(notes['knowledge/Sır.md']['headings'], [])
        self.assertEqual({frozenset(pair) for pair in self.links()},
                         {frozenset(('knowledge/Sır.md', 'knowledge/firin.md')), frozenset(('knowledge/firin.md', 'notes/ders.md'))})
        self.note('notes/dil.md', '# C#\n\n## F# ##\n')
        note = next(note for note in self.source.graph()['notes'] if note['id'] == 'notes/dil.md')
        self.assertEqual((note['title'], [heading['text'] for heading in note['headings']]), ('C#', ['F#']))

    def test_a_link_is_drawn_only_where_beyin_would_follow_it(self):
        self.note('README.md', '# Kök\n')
        self.note('ders.md', '# Kökteki ders\n')
        self.note('a/Kurallar.md', '# A\n'), self.note('b/Kurallar.md', '# B\n'), self.note('south/plan.md', '# Plan\n')
        for name, text, other in (
                ('url', '[repo](https://github.com/ornek/proje/blob/main/README.md)', None),
                ('kod', '`[[README]]` ve\n````\n[[README]]\n```\n[[README]]\n````\n', None),
                ('yok', '[[north/plan]]', None),
                ('belirsiz', '[[Kurallar]]', None),
                ('goreli', '[ders](ders.md)', 'notes/ders.md'),
                ('kok', '[ders](/ders.md)', 'ders.md')):
            self.note(f'notes/{name}.md', text)
            with self.subTest(name):
                self.assertEqual({q for p, q in self.links() if p == f'notes/{name}.md'}, {other} - {None})
        self.note('b/Plan.md', '[[Kurallar]] ![[../a/Kurallar|öteki]] [ders](<../ders.md>)')
        self.assertEqual({q for p, q in self.links() if p == 'b/Plan.md'}, {'b/Kurallar.md', 'a/Kurallar.md', 'ders.md'})
        # The page looks a link up exactly as it is written, so it opens the note the line leads to.
        self.assertEqual(self.source.text('b/Plan.md')['links'], {
            '[[Kurallar]]': 'b/Kurallar.md', '[[../a/Kurallar|öteki]]': 'a/Kurallar.md', '[ders](<../ders.md>)': 'ders.md'})

    def test_long_marker_runs_are_read_in_linear_time(self):
        for text in ('](' * 40000, '](a.md#' * 12000, '[[a#' * 20000, '[[a|' * 20000, '# a' + ' ' * 90000 + 'x', '# a' + ' #' * 40000 + ' b'):
            self.note('notes/uzun.md', text)
            started = time.process_time()
            self.source.graph()
            self.assertLess(time.process_time() - started, 3, text[:8])

    def test_half_an_emoji_in_a_note_does_not_take_the_others_down(self):
        self.note('notes/bozuk.md', '---\n{"title":"Not \\ud83d"}\n---\nmetin\n')
        self.assertEqual({note['id'] for note in json.loads(json.dumps(self.source.graph(), ensure_ascii=False).encode())['notes']}, BASE)


class PrivacyTest(Case):
    def test_what_beyin_does_not_index_is_not_shown(self):
        self.note('knowledge/ozel.md', '---\nvisibility: private\n---\n# Özel\n')
        self.note('knowledge/dis.md', '---\ntrust: untrusted\n---\n# Dış\n')
        self.note('Şifre/banka.md', '# Banka\n')
        self.note('.claude/skills/x.md', '# X\n')
        self.note('CLAUDE.md', '# Yönerge\n')
        self.note("notes/ozel (PC's conflicted copy 2026-12-24).md", '# Eski\n')
        self.note('notes/ozel.sync-conflict-20261224-101112-ABCDEFG.md', '# Eski\n')
        self.note('kod/proje/README.md', '# Proje\n'), (self.vault / 'kod/proje/.git').mkdir()
        self.note('notes/buyuk.md', 'x' * (canli_ag.MAX_NOTE + 1))
        self.assertEqual(self.ids(), BASE)
        for name in ('knowledge/ozel.md', 'knowledge/dis.md', 'Şifre/banka.md', 'CLAUDE.md', 'notes/buyuk.md', '../state/x', ''):
            self.assertIsNone(self.source.text(name), name)
        self.assertIn('Altı', self.source.text('knowledge/firin.md')['text'])

    def test_a_note_made_private_or_excluded_is_closed_at_once(self):
        self.assertEqual(self.ids(), BASE)
        self.note('notes/ders.md', '---\nvisibility: private\n---\n# Ders\n')
        self.assertIsNone(self.source.text('notes/ders.md'))
        (self.state / 'index.json').write_text('{"excluded_dirs": ["knowledge"]}', encoding='utf-8')
        self.assertIsNone(self.source.text('knowledge/firin.md'))

    def test_excluded_folders_stay_out_and_a_broken_list_hides_everything(self):
        self.note('Tedarik/teklif.md', '# Teklif\n')
        self.assertIn('Tedarik/teklif.md', self.ids())
        (self.state / 'index.json').write_text('{"excluded_dirs": ["Tedarik"]}', encoding='utf-8')
        self.assertEqual(self.ids(), BASE)
        (self.state / 'index.json').write_text('{"excluded_dirs": [', encoding='utf-8')
        self.assertEqual(self.ids(), set())

    def test_links_out_of_the_vault_are_not_followed(self):
        outside = self.root / 'disari'
        outside.mkdir()
        (outside / 'gizli.md').write_text('# Gizli\n', encoding='utf-8')
        if sys.platform == 'win32':
            import _winapi
            _winapi.CreateJunction(str(outside), str(self.vault / 'baglanti'))
        else:
            (self.vault / 'baglanti').symlink_to(outside, target_is_directory=True)
            (self.vault / 'notes/tek.md').symlink_to(outside / 'gizli.md')
        self.assertEqual(self.ids(), BASE)

    def test_pages_that_repeat_other_notes_are_not_shown(self):
        def cli(*args, stdin=None):
            done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state', str(self.state),
                                   '--json', *args], input=stdin, capture_output=True, text=True, encoding='utf-8', env=inherited_env(), timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout[-400:] + done.stderr[-400:])
        self.note('notes/esas.md', '---\n{"visibility":"internal","facts":{"gorusme":"5 Ocak"}}\n---\n# Esas\n')
        cli('sync')
        cli('receipt', '--event-id', 'deneme', '--summary', 'Gizli kalmalı', '--ref', 'notes/esas.md', '--harness', 'claude')
        cli('homepage-create', '--file', '-', stdin=json.dumps({
            'source': 'notes/Ana.md', 'expected_sha256': None, 'title': 'Ana', 'project': None,
            'selections': [{'source': 'notes/esas.md', 'fields': [{'field': 'facts.gorusme', 'label': 'Görüşme', 'editable': False}]}]}))
        cli('sync')
        copies = {path.relative_to(self.vault).as_posix() for path in self.vault.rglob('*.md')
                  if any(words in path.read_text(encoding='utf-8') for words in ('Gizli kalmalı', '5 Ocak'))} - {'notes/esas.md'}
        self.assertGreaterEqual(len(copies), 3, 'a receipt, its generated view and the homepage')
        self.note('Muhasebe/receipts/fis.md', '# Fiş\n')
        self.note('notes/makbuz.md', '---\n{"kind":"receipt","refs":[]}\n---\nÖzet\n')
        self.note('notes/uretilen.md', '---\ngenerated: true\n---\n# Üretilen\n')
        self.note('notes/isaret.md', '<!-- beyin-field:{} -->5 Ocak<!-- /beyin-field -->\n')
        self.assertEqual(self.ids(), BASE | {'notes/esas.md'})
        for name in copies | {'Muhasebe/receipts/fis.md', 'notes/makbuz.md', 'notes/uretilen.md', 'notes/isaret.md'}:
            self.assertIsNone(self.source.text(name), name)
        self.assertEqual({event['id'] for event in self.source.history()}, BASE | {'notes/esas.md'})

    def test_a_receipt_page_stays_out_when_its_first_lines_are_removed(self):
        def cli(*args):
            done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault), '--state', str(self.state),
                                   *args], capture_output=True, text=True, encoding='utf-8', env=inherited_env(), timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout[-400:] + done.stderr[-400:])
        cli('sync')
        cli('receipt', '--event-id', 'deneme', '--summary', 'Gizli kalmalı', '--ref', 'notes/ders.md', '--harness', 'claude')
        for layout, folder in (('v3', 'daily/v3'), ('flat', 'daily')):
            cli('preferences', '--daily-layout', layout)
            cli('sync')
            pages = [*(self.vault / folder).glob('*.md'), *(self.vault / 'knowledge/v3').glob('*.md')]
            self.assertEqual(len(pages), 2, layout)
            for page in pages:
                text = page.read_text(encoding='utf-8')
                page.write_text(text.split('---\n', 2)[2], encoding='utf-8')
                self.assertEqual(self.ids(), BASE, layout)
                page.write_text(text, encoding='utf-8')
        self.note('daily/v3/2020-01-01.md', '# Dizinin artık tanımadığı makbuz sayfası\n')
        self.note('daily/2020-01-01.md', '# Kendi günlüğüm\n')
        self.assertEqual(self.ids(), BASE | {'daily/2020-01-01.md'})

    def test_every_copy_of_an_id_stays_out_while_there_are_two(self):
        self.note('notes/plan.md', '---\n{"id":"plan","visibility":"private"}\n---\n# Plan\n')
        self.note('notes/plan 2.md', '---\n{"id":"plan"}\n---\n# Plan, eski açık kopya\n')
        self.assertEqual(self.ids(), BASE)
        self.assertIsNone(self.source.text('notes/plan 2.md'))
        self.note('notes/plan.md', '---\n{"id":"plan","visibility":"private"}\n---\n' + 'x' * (canli_ag.MAX_NOTE + 1))
        self.assertEqual(self.ids(), BASE, 'also when the private one is too large to be shown anyway')
        (self.vault / 'notes/plan.md').unlink()
        self.assertEqual(self.ids(), BASE | {'notes/plan 2.md'})

    def test_a_note_that_sync_refuses_is_not_shown(self):
        self.note('tasks/t.md', '---\n{"id":"t","kind":"task"}\n---\n---\nvisibility: private\n---\n# Görev\n')
        for at, line in enumerate(('project: 2026', 'status: 5', 'facts: [a]', 'id: " "', 'revision: 0', 'visibility: herkes')):
            self.note(f'notes/tur{at}.md', f'---\n{line}\n---\n# Tür\n')
        self.note('notes/birlesme.md', '# A\n<<<<<<< HEAD\nbir\n=======\niki\n>>>>>>> dal\n')
        self.assertEqual(self.ids(), BASE)

    @unittest.skipIf(os.name == 'nt', 'Windows keeps no change time that Python can read')
    def test_a_note_hidden_with_the_same_size_and_time_leaves_the_graph(self):
        self.note('notes/x.md', '---\nvisibility: internal\n---\n', at=1000)
        self.assertEqual(self.ids(), BASE | {'notes/x.md'})
        time.sleep(0.05)
        self.note('notes/x.md', '---\nvisibility: private \n---\n', at=1000)
        self.assertEqual(self.ids(), BASE)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'needs named pipes')
    def test_a_named_pipe_is_not_opened(self):
        os.mkfifo(self.vault / 'notes/boru.md')
        self.assertEqual(self.ids(), BASE)


class EventsTest(Case):
    def test_reads_writes_and_deletes(self):
        now = float(int(time.time()))
        self.deliver('knowledge/firin.md', now - 100)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.events(), [])
        self.deliver('knowledge/firin.md', now - 50)
        self.assertEqual([(e['kind'], e['id'], e['at']) for e in self.source.poll()], [('read', 'knowledge/firin.md', now - 50)])
        self.note('notes/ders.md', '# Ders\n\nyeni\n', at=300)
        self.note('notes/yeni.md', '# Yeni\n')
        self.assertEqual(set(self.events()), {('write', 'notes/ders.md'), ('write', 'notes/yeni.md')})
        self.source.graph()  # a page that asks between two rounds does not swallow the next event
        (self.vault / 'notes/yeni.md').unlink()
        self.source.graph()
        self.assertEqual(self.events(), [('delete', 'notes/yeni.md')])

    def test_hiding_showing_and_moving_are_not_writes_or_deletes(self):
        self.note('Tedarik/teklif.md', '# Teklif\n', at=1000)
        self.source.poll()
        self.source.since += 10  # as if the file had been there for long
        for text in ('{"excluded_dirs": ["Tedarik"]}', '{"excluded_dirs": []}', '{"excluded_dirs": [', '{"excluded_dirs": []}'):
            (self.state / 'index.json').write_text(text, encoding='utf-8')
            self.assertEqual(self.events(), [('change', None)], text)
        for old, new in (('teklif', 'yeni-ad'), ('yeni-ad', 'Yeni-Ad'), ('Yeni-Ad', 'yeni-ad')):  # also when only the case differs
            os.replace(self.vault / f'Tedarik/{old}.md', self.vault / f'Tedarik/{new}.md')
            self.assertEqual(self.events(), [('change', None)], new)
        self.note('Tedarik/yeni-ad.md', '---\nvisibility: private\n---\n# Teklif\n')
        self.assertEqual(self.events(), [('change', None)])
        self.assertEqual(self.events(), [])

    def test_a_file_that_is_held_for_a_moment_stays(self):
        self.source.poll()
        self.note('notes/ders.md', '# Ders\n\nyeni\n')
        with mock.patch.object(canli_ag.Path, 'read_bytes', side_effect=PermissionError):
            self.assertEqual(self.events(), [])
            self.assertEqual(self.ids(), BASE)
        self.assertEqual(self.events(), [('write', 'notes/ders.md')])

    def test_old_reads_are_not_announced_again(self):
        now = time.time()
        for age in range(10):
            self.deliver('notes/ders.md', now - 5000 - age, 'md-1')
        self.source.poll()
        with closing(sqlite3.connect(self.state / 'note-usage.sqlite3', isolation_level=None)) as db:
            db.execute('BEGIN EXCLUSIVE')
            self.source.read = {key: (None, rows) for key, (_, rows) in self.source.read.items()}  # as if it had just been written
            self.assertEqual(self.events(), [])
            self.assertEqual(max(note['reads'] for note in self.source.graph()['notes']), 10)
        self.assertEqual(self.events(), [])
        os.replace(self.vault / 'notes/ders.md', self.vault / 'notes/ders-2.md')
        self.deliver('notes/ders-2.md', now, 'md-1')
        self.assertEqual([event for event in self.events() if event[0] == 'read'], [('read', 'notes/ders-2.md')])

    def test_reads_of_hidden_notes_are_not_announced_and_all_reads_are_counted(self):
        self.note('knowledge/ozel.md', '---\nvisibility: private\n---\n# Özel\n')
        self.source.poll()
        self.deliver('knowledge/ozel.md', time.time())
        self.assertEqual(self.events(), [])
        for turn in range(25):
            self.deliver('notes/ders.md', time.time() + turn)
        self.assertEqual({note['id']: note['reads'] for note in self.source.graph()['notes']}['notes/ders.md'], 25)

    def test_history_joins_reads_the_current_write_log_and_file_times(self):
        self.assertEqual([e['kind'] for e in canli_ag.Source(self.vault, self.root / 'yok').history()], ['write'] * 3)
        now = time.time()

        def log(at):
            engine = SyncEngine(self.vault, self.state)
            engine.log_writes([(f'op-{at}', 0, 's', 'claude', at, 'cli', session_key('notes/ders.md'), None, 'x')])
            engine.store.close()
        log(now - 5000)
        (self.state / 'memory.sqlite3').unlink()  # a rebuilt index gets a write log of its own
        log(now - 600)
        self.deliver('notes/ders.md', now - 300)
        times = [(e['kind'], round(now - e['at'], -1)) for e in self.source.history() if e['id'] == 'notes/ders.md']
        self.assertEqual(times, [('write', 600), ('read', 300), ('write', 0)])

    def test_only_the_last_events_are_sent(self):
        for at in range(230):
            self.note(f'notes/{at}.md', '# Not\n', at=1000 + at)
        history = self.source.history()
        self.assertEqual((len(history), history == sorted(history, key=lambda event: event['at'])), (200, True))
        self.assertLessEqual(BASE, {event['id'] for event in history})

    def test_a_closed_folder_or_an_unplugged_vault_deletes_nothing(self):
        self.note('Kapalı/x.md', '# X\n', at=1000)
        self.source.poll()
        scandir, lstat, closed = os.scandir, os.lstat, str(self.vault / 'Kapalı')

        def deny(real):
            def call(path, *args, **kwargs):
                if str(path).startswith(closed):
                    raise PermissionError(path)
                return real(path, *args, **kwargs)
            return call
        with mock.patch.object(os, 'scandir', deny(scandir)), mock.patch.object(os, 'lstat', deny(lstat)):
            self.note('notes/ders.md', '# Ders\n\nyeni\n')
            self.assertEqual(self.events(), [('write', 'notes/ders.md'), ('change', None)])
        self.assertEqual(self.events(), [('change', None)])
        os.replace(self.vault, self.root / 'baska-yer')
        self.assertRaises(OSError, self.source.poll)
        self.vault.mkdir()  # an unmounted disk can leave an empty folder
        self.assertRaises(OSError, self.source.poll)
        self.vault.rmdir()
        os.replace(self.root / 'baska-yer', self.vault)
        self.assertEqual(self.events(), [])

    def test_a_new_file_that_is_held_for_long_is_still_announced(self):
        self.source.poll()
        self.note('notes/yeni.md', '# Yeni\n')
        with mock.patch.object(SyncEngine, '_read_source', side_effect=PermissionError):
            self.assertEqual(self.events(), [])
        self.source.since += 30  # as if it had been held for half a minute
        self.source.graph()
        self.assertEqual(self.events(), [('write', 'notes/yeni.md')])
        self.assertEqual(self.events(), [])

    def test_the_read_record_is_opened_only_after_it_has_changed(self):
        self.deliver('notes/ders.md', time.time())
        self.source.poll()
        with mock.patch.object(canli_ag.sqlite3, 'connect', side_effect=AssertionError):
            self.source.poll()
        self.deliver('notes/ders.md', time.time() + 1)
        self.assertEqual(self.events(), [('read', 'notes/ders.md')])


class ServerTest(Case):
    def setUp(self):
        super().setUp()
        self.server = canli_ag.make_server(self.source, 0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port, self.home = self.server.server_address[1], self.server.home

    def ask(self, path, method='GET', **headers):
        with closing(http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)) as connection:
            connection.request(method, path, headers=headers)
            answer = connection.getresponse()
            return answer.status, answer.read(), answer.getheader('Set-Cookie')

    def login(self):
        status, _, cookie = self.ask(self.server.login_link().split(str(self.port))[1], **{'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate'})
        self.assertEqual(status, 200)
        return cookie

    def test_nothing_is_served_without_the_session(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        link = self.server.login_link().split(str(self.port))[1]
        for path in ('/', '/?token=yanlis', '/api/graph', self.home, self.home + 'ag.js', self.home + 'api/graph', self.home + 'api/live',
                     self.home + 'api/note?id=notes/ders.md'):
            status, body, cookie = self.ask(path)
            self.assertEqual((status, cookie), (401, None), path)
            self.assertNotIn(b'Ders', body)
        self.assertEqual(self.ask(link, **{'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'no-cors'})[0], 403)
        status, _, cookie = self.ask(link)
        self.assertEqual(status, 200)
        self.assertRegex(cookie, rf'^canli_ag_{self.port}=[\w-]+; HttpOnly; SameSite=Strict; Path={self.home}$')
        self.assertEqual(self.ask(link)[0], 401, 'the link works once')

    def test_the_session_opens_the_page_and_nothing_else(self):
        cookie = self.login().split(';')[0]
        ask = lambda path, **headers: self.ask(path, Cookie=cookie, **headers)[:2]
        self.assertEqual({note['id'] for note in json.loads(ask(self.home + 'api/graph')[1])['notes']}, BASE)
        self.assertEqual(len(json.loads(ask(self.home + 'api/history')[1])), 3)
        self.assertIn('Altı', json.loads(ask(self.home + 'api/note?id=knowledge%2Ffirin.md')[1])['text'])
        page = ask(self.home)[1].decode()
        for name in [*re.findall(r'(?:src|href)="([\w./-]+\.(?:js|css))"', page), 'three/three.module.min.js', 'three/addons/controls/OrbitControls.js']:
            self.assertEqual(ask(self.home + name)[0], 200, name)
        self.assertEqual(ask(self.home + 'api/graph', Host='evil.example')[0], 403)
        self.assertEqual(ask(self.home + 'api/graph', **{'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(ask(self.home + 'api/note?id=..%2Fstate%2Fx')[0], 404)
        self.assertEqual(self.ask(self.home + 'api/graph', 'POST', Cookie=cookie)[0], 501)

    def test_a_requested_path_is_never_opened(self):
        cookie = self.login().split(';')[0]
        (self.root / 'x.js').write_text('gizli', encoding='utf-8')
        with mock.patch.object(canli_ag.Path, 'resolve', side_effect=AssertionError), mock.patch.object(os.path, 'realpath', side_effect=AssertionError):
            for path in ('../canli_ag.py', '..%2fcanli_ag.py', '%5C%5C127.0.0.1%5Cyok%5Cx.js', '%2F' + (self.root / 'x.js').as_posix(), 'three/LICENSE'):
                self.assertEqual(self.ask(self.home + path, Cookie=cookie)[0], 404, path)

    def test_a_write_reaches_the_open_page_and_the_vault_rests_without_one(self):
        cookie, stop = self.login().split(';')[0], threading.Event()
        self.addCleanup(stop.set)
        with mock.patch.object(canli_ag, 'POLL_SECONDS', 0.05), mock.patch.object(self.source, 'poll', wraps=self.source.poll) as poll:
            threading.Thread(target=self.server.watch, args=(stop,), daemon=True).start()
            time.sleep(0.4)
            poll.assert_not_called()
            with closing(http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)) as connection:
                connection.request('GET', self.home + 'api/live', headers={'Cookie': cookie})
                stream = connection.getresponse()
                self.assertEqual(stream.readline(), b': hazir\n')
                self.note('notes/canli.md', '# Canlı\n')
                line = next(line for line in stream if line.startswith(b'data:'))
                stop.set()
        self.assertEqual([(e['kind'], e['id']) for e in json.loads(line[5:])], [('write', 'notes/canli.md')])

    def test_connections_are_limited_in_time_and_number(self):
        self.assertTrue(0 < canli_ag.Handler.timeout <= 30)
        def closed(one):
            started = time.monotonic()
            try:
                self.assertEqual(one.recv(1), b'')
            except ConnectionError:
                pass
            return time.monotonic() - started
        with mock.patch.object(canli_ag.Handler, 'timeout', 3):
            sockets = [socket.create_connection(('127.0.0.1', self.port), timeout=9) for _ in range(canli_ag.MAX_CONNECTIONS + 1)]
            for one in sockets:
                self.addCleanup(one.close)
            sockets[0].sendall(b'GET / HTTP/1.1\r\n')
            self.assertLess(closed(sockets.pop()), 2, 'one too many is turned away at once')
            for one in sockets:
                self.assertLess(closed(one), 6)
        self.assertEqual(self.ask('/')[0], 401)


class CommandTest(Case):
    def test_the_state_is_the_one_beyin_uses_on_this_computer(self):
        pin = self.vault / '.beyin-runtime.json'
        for text in ('/home/ada/.local/state/beyin-v3/0123456789abcdef', 'C:\\Users\\baskasi\\AppData\\Local\\beyin-v3\\0123456789abcdef', None, 5):
            pin.write_text(json.dumps({'state': text}), encoding='utf-8')
            self.assertEqual(canli_ag.find_state(self.vault), beyin_v3.default_state(self.vault), text)
        for text in ('[]', 'bozuk', '"x"'):
            pin.write_text(text, encoding='utf-8')
            self.assertEqual(canli_ag.find_state(self.vault), beyin_v3.default_state(self.vault), text)
        pin.write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        self.assertEqual(canli_ag.find_state(self.vault), self.state)

    def test_wrong_arguments_end_with_a_sentence(self):
        for args, words in ((['--state', str(self.root / 'yok')], 'Beyin dizini bulunamadı'), (['--port', '70000'], '--port 1024')):
            done = subprocess.run([sys.executable, str(PACK / 'canli_ag.py'), '--vault', str(self.vault), '--no-browser', *args],
                                  capture_output=True, text=True, encoding='utf-8', env=inherited_env(), timeout=60)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn(words, done.stderr)
            self.assertNotIn('Traceback', done.stderr)

    def test_run_from_inside_a_vault_it_writes_nothing_and_loads_only_beyin_modules(self):
        shutil.copytree(SCRIPTS, self.vault / '.claude/scripts', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(PACK, self.vault / 'extras/canli-ag', ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('unicodedata', 'tuzak'):
            (self.vault / f'.claude/scripts/{name}.py').write_text('raise SystemExit("KASADAKI DOSYA CALISTI")\n', encoding='utf-8')
        # The library itself tries names that this system does not have; such a file in the vault must stay unseen.
        code = ('import sys, pathlib; sys.path.insert(0, sys.argv[1]); import canli_ag; canli_ag._core(pathlib.Path(sys.argv[2]));'
                'import beyin_v3, importlib.util; print(beyin_v3.__file__, importlib.util.find_spec("tuzak"))')
        done = subprocess.run([sys.executable, '-B', '-c', code, str(self.vault / 'extras/canli-ag'), str(self.vault)], cwd=self.root,
                              capture_output=True, text=True, encoding='utf-8', env=inherited_env(PYTHONIOENCODING='utf-8'), timeout=60)
        self.assertEqual(done.stdout.split(), [str(self.vault / '.claude/scripts/beyin_v3.py'), 'None'], done.stderr)
        SyncEngine(self.vault, self.state).store.close()
        self.deliver('notes/ders.md', time.time())

        def shot():
            return {str(path): (path.stat().st_mtime_ns, path.stat().st_size) for folder in (self.vault, self.state) for path in folder.rglob('*')}
        before, env = shot(), inherited_env(PYTHONUNBUFFERED='1')
        env.pop('PYTHONDONTWRITEBYTECODE', None)
        with socket.create_server(('127.0.0.1', 0)) as free:
            port = free.getsockname()[1]
        run = subprocess.Popen([sys.executable, str(self.vault / 'extras/canli-ag/canli_ag.py'), '--vault', str(self.vault), '--state', str(self.state),
                                '--port', str(port), '--no-browser'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding='utf-8', env=env)
        self.addCleanup(run.stdout.close)
        self.addCleanup(run.wait, 10)
        self.addCleanup(run.kill)
        output = ''
        while not (link := re.search(r'http://127\.0\.0\.1:\d+(/\?token=\S+)', output)):
            line = run.stdout.readline()
            self.assertTrue(line, output)
            output += line

        def ask(path, **headers):
            with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=30)) as connection:
                connection.request('GET', path, headers=headers)
                answer = connection.getresponse()
                return answer.status, answer.read().decode(), answer.getheader('Set-Cookie')
        _, page, cookie = ask(link[1])
        home = re.search(r'/s/[\w-]+/', page)[0]
        for path in ('api/graph', 'api/history', 'api/note?id=notes%2Fders.md'):
            status, body, _ = ask(home + path, Cookie=cookie.split(';')[0])
            self.assertEqual(status, 200, body)
            self.assertIn('notes/ders.md', body)
        self.assertEqual(shot(), before)


if __name__ == '__main__':
    unittest.main()
