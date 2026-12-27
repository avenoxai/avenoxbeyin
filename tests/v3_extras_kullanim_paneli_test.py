"""extras/kullanim-paneli (#1029): sayaçların doğruluğu, bozuk transkriptler, gizlilik, komutlar ve yerel sunucu."""
import ast
import builtins
import contextlib
from datetime import datetime, timedelta, timezone
import http.client
import http.cookiejar
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(PACK))

import jev  # noqa: E402
import panel  # noqa: E402
import usage  # noqa: E402
from v3_in_process import as_text, run_here  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402

TS = '2026-12-10T10:00:00Z'
NOW = datetime(2026, 11, 30, 15, 0, 0, tzinfo=timezone.utc).timestamp()
MESSAGE_CANARY = 'GIZLI_SUNUCU_CANARY_7744'


def assistant(n, ts=TS, model='claude-x', inp=100, out=10, **tokens):
    """Transkriptte bir API cevabı; ambardaki anahtarı m<n>:r<n>."""
    return {'type': 'assistant', 'timestamp': ts, 'requestId': f'r{n}', 'message': {
        'id': f'm{n}', 'model': model, 'usage': {'input_tokens': inp, 'output_tokens': out, **tokens}}}


def write_jsonl(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + '\n')


class PanelCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kullanim-paneli-')
        self.addCleanup(tmp.cleanup)
        # Panel gerçek klasörü yazar; geçici klasör bir bağlantının ardında olabilir.
        self.root = Path(tmp.name).resolve()
        self.state, self.projects, self.home = self.root / 'state', self.root / 'projects', self.root / 'home'
        self.proj = self.projects / '-tmp-proje'
        self.proj.mkdir(parents=True)
        self.home.mkdir()

    def ingest(self, state=None):
        return usage.ingest(state or self.state, projects_dir=self.projects)

    def summary(self, days=0, state=None, now=NOW, **filters):
        return usage.summary(state or self.state, days=days, projects_dir=self.projects, now=now, **filters)

    def rows(self, query, state=None):
        with contextlib.closing(sqlite3.connect(usage.db_path(state or self.state))) as con:
            return con.execute(query).fetchall()

    def stored(self, state=None):
        """Ambardaki dosya adları ve istek anahtarları."""
        return (sorted(Path(path).name for path, in self.rows('SELECT path FROM files', state)),
                sorted(key for key, in self.rows('SELECT key FROM requests', state)))

    def command(self, *args, script=PACK / 'panel.py', cwd=None, process=False, **env):
        """Komutu bu süreçte, process ile yalıtılmış (-I) gerçek bir süreçte çalıştırır."""
        inherited = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), BROWSER=os.devnull)
        inherited.pop('CLAUDE_CONFIG_DIR', None)
        env, cwd = {**inherited, **env}, cwd or self.root
        if process:
            return subprocess.run([sys.executable, '-I', str(script), *map(str, args)], cwd=cwd, env=env, text=True,
                                  capture_output=True, encoding='utf-8', timeout=60)
        return as_text(run_here(script, args, cwd, env))

    def panel(self, *args, **options):
        """panel.py ... --json: çıkış kodu ve yanıt."""
        done = self.command(*args, '--projects-dir', self.projects, '--json', **options)
        self.assertNotIn('Traceback', done.stderr)
        return done.returncode, json.loads(done.stdout)


class PackageContractTest(unittest.TestCase):
    def test_only_stdlib_and_sibling_imports(self):
        allowed = sys.stdlib_module_names | {path.stem for path in PACK.glob('*.py')}
        for path in sorted(PACK.glob('*.py')):
            imported = set()
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split('.')[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    imported.add(node.module.split('.')[0])
            self.assertEqual(imported - allowed, set(), path.name)

    def test_static_assets_follow_strict_csp_and_no_innerhtml(self):
        js = (PACK / 'static' / 'panel.js').read_text(encoding='utf-8')
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval('):
            self.assertNotIn(forbidden, js)
        for html_doc in (panel.index_page('tok'), panel.unlock_page(False)):
            self.assertNotIn('<style', html_doc.lower())
            self.assertIsNone(re.search(r'<script(?![^>]*\bsrc=)', html_doc, re.I))


def _line(kind, **fields):
    return json.dumps({'type': kind, 'timestamp': TS, **fields})


def _answer(**message):
    return _line('assistant', message={'model': 'm', 'id': 'a', 'usage': {}, **message})


def _tool_use(ident, name):
    return _line('assistant', message={'content': [{'type': 'tool_use', 'id': ident, 'name': name}]})


def _tool_result(ident, content='x'):
    return _line('user', message={'content': [{'type': 'tool_result', 'tool_use_id': ident, 'content': content}]})


# Her biri tek başına eski ayrıştırıcıyı ya da SQLite bağlamasını patlatan satırlar. Tek başına vekil
# (surrogate) kaçışı geçerli JSON'dur ama UTF-8'e çevrilemez.
HOSTILE = {
    'deep_nesting': '{"type":"user","timestamp":"%s","toolUseResult":%s%s}' % (TS, '[' * 200000, ']' * 200000),
    'inf_tokens': _answer(usage={'input_tokens': float('inf')}),
    'tool_use_id_list': _tool_result(['a']),
    'tool_name_dict': _tool_use('tx', {'x': 1}) + '\n' + _tool_result('tx'),
    'text_int': _line('user', message={'content': [{'type': 'text', 'text': 5}]}),
    'tool_text_int': _tool_result('q', [{'type': 'text', 'text': 7}]),
    'tokens_str': _answer(usage={'input_tokens': 'abc'}),
    'tokens_superscript': _answer(usage={'input_tokens': '\u00b2'}),
    'ts_out_of_range': _answer().replace(TS, '9999-12-31T23:59:59-12:00'),
    'tokens_huge': _answer(usage={'input_tokens': 10 ** 20}),
    'cache_list': _answer(usage={'cache_creation': [1]}),
    'msg_id_int': _answer(id=5),
    'ts_dict': _answer().replace(f'"{TS}"', '{"a": 1}'),
    'model_list': _answer(model=['m']),
    'instr_int': _line('attachment', attachment={'type': 'instructions', 'files': [{'content': 5}]}),
    'hookname_dict': _line('attachment', attachment={
        'type': 'hook_additional_context', 'hookName': {'a': 1}, 'content': 'x'}),
    'attachment_list': _line('attachment', attachment=[1, 2]),
    'surrogate_model': json.dumps(assistant('x', model='claude\ud800')),
    'surrogate_timestamp': json.dumps(assistant('x', ts=TS + '\udfff')),
    'surrogate_request_id': json.dumps(assistant('\ud800')),
    'surrogate_uuid_key': _line('assistant', uuid='u\ud800', message={'model': 'm', 'usage': {'input_tokens': 1}}),
    'surrogate_hookname': _line('attachment', uuid='h\ud800', attachment={
        'type': 'hook_additional_context', 'hookName': 'SessionStart\ud800', 'content': 'x'}),
    'surrogate_tool_use_id': _tool_use('t\ud800', 'Bash\udfff') + '\n' + _tool_result('t\ud800'),
}


class HostileTranscriptTest(PanelCase):
    """Bozuk ya da düşmanca bir satır paneli ve sonraki dosyaları düşürmesin."""

    def test_a_hostile_line_costs_only_itself(self):
        for name, hostile in HOSTILE.items():
            write_jsonl(self.proj / f'{name}.jsonl', assistant(name + '-1'), hostile, assistant(name + '-2'))
        (self.proj / 'klasor.jsonl').mkdir()
        result = self.ingest()
        self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
        files, keys = self.stored()
        self.assertEqual(files, sorted(name + '.jsonl' for name in HOSTILE))
        for name in HOSTILE:
            with self.subTest(name):
                self.assertLessEqual({f'm{name}-{n}:r{name}-{n}' for n in (1, 2)}, set(keys))
        # Özet sorguları da ambardaki değerlerle çalışır.
        out = panel.PanelCore(self.state, projects_dir=self.projects).usage_summary({'gun': ['0'], 'yenile': ['1']})
        self.assertGreaterEqual(out['toplam']['istek'], 2 * len(HOSTILE))

    def test_non_ascii_digit_hour_is_ignored_like_any_bad_hour(self):
        # '²' str.isdigit() içinde rakamdır ama int() onu okuyamaz; panel 500 yerine süzgeci bırakır.
        core = panel.PanelCore(self.state, projects_dir=self.projects)
        for hour in ('²', '25', 'x', '', '1' * 5000):
            with self.subTest(hour=hour[:5]):
                self.assertIsNone(core.usage_summary({'saat': [hour]})['suzgec']['saat'])
                self.assertIsNone(core.jev_summary({'saat': [hour]})['suzgec']['saat'])

    def test_an_error_in_one_file_does_not_block_the_rest(self):
        for n, name in enumerate(('a-good', 'b-bad', 'c-later'), 1):
            write_jsonl(self.proj / f'{name}.jsonl', assistant(n))
        real = usage.parse_file

        def unreadable(path, *args):
            if Path(path).name == 'b-bad.jsonl':
                raise RuntimeError('beklenmeyen bozukluk')
            return real(path, *args)

        def unbindable(path, *args):  # ayrıştırma geçer, ambar yazımı hata verir
            data = real(path, *args)
            if Path(path).name == 'b-bad.jsonl':
                data['requests'] = {k: (object(),) + tuple(r[1:]) for k, r in data['requests'].items()}
            return data

        for broken in (unreadable, unbindable):
            with self.subTest(broken.__name__):
                state = self.root / broken.__name__
                with mock.patch.object(usage, 'parse_file', broken):
                    result = self.ingest(state)
                self.assertEqual((result['durum'], result.get('hatali')), ('tamam', 1))
                # Yarım kalan yazım geri alınır: bozuk dosyadan satır kalmaz.
                self.assertEqual(self.stored(state), (['a-good.jsonl', 'c-later.jsonl'], ['m1:r1', 'm3:r3']))
                # Atlanan dosya sonraki taramada yeniden denenir.
                self.assertEqual(self.ingest(state).get('hatali', 0), 0)
                self.assertEqual(self.stored(state)[0], ['a-good.jsonl', 'b-bad.jsonl', 'c-later.jsonl'])

    def test_a_hostile_subagent_description_does_not_break_ingest(self):
        sub = self.proj / 'sess' / 'subagents'
        for n, kind in enumerate(('["Explore"]', '[' * 200000 + ']' * 200000, r'"Explore\ud800"'), 1):
            write_jsonl(sub / f'agent-{n}.jsonl', assistant(n))
            (sub / f'agent-{n}.meta.json').write_text('{"agentType":' + kind + '}', encoding='utf-8')
        write_jsonl(self.proj / 'z-later.jsonl', assistant(4))
        result = self.ingest()
        self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
        kinds = {Path(path).name: kind for path, kind in self.rows('SELECT path, agent_type FROM files')}
        self.assertEqual(len(kinds), 4)
        self.assertEqual((kinds['agent-1.jsonl'], kinds['agent-2.jsonl'], kinds['z-later.jsonl']),
                         ('bilinmeyen', 'bilinmeyen', None))
        self.assertEqual(self.summary()['toplam']['istek'], 4)

    def _workflow_agent(self, session, n):
        run = self.proj / session / 'subagents' / 'workflows' / 'wf_1'
        write_jsonl(run / f'agent-{n}.jsonl', assistant(n))
        (run / f'agent-{n}.meta.json').write_text('{"agentType":"workflow-subagent"}', encoding='utf-8')
        return run

    def test_workflow_agents_are_counted_in_their_session(self):
        write_jsonl(self.proj / 'sess.jsonl', assistant(1))
        write_jsonl(self.proj / 'sess' / 'subagents' / 'agent-2.jsonl', assistant(2))
        run = self._workflow_agent('sess', 3)
        self._workflow_agent('sess', 4)
        write_jsonl(run / 'journal.jsonl', assistant(5))  # ajan dökümü değil
        self.assertEqual(self.ingest()['taranan'], 4)
        stats = self.summary()
        self.assertEqual((stats['toplam']['istek'], stats['toplam']['toplam']), (4, 440))
        self.assertEqual({a['ajan']: a['istek'] for a in stats['ajan']},
                         {'ana oturum': 1, 'bilinmeyen': 1, 'workflow-subagent': 2})
        self.assertEqual([(o['session'], o['ajan_toplam']) for o in stats['oturumlar']], [('sess', 330)])
        self.assertEqual(len(usage.session_detail(self.state, 'sess')['ajanlar']), 3)

    def test_workflow_folder_linked_from_another_session_is_counted_once(self):
        for n, session in enumerate(('a-first', 'b-resumed'), 1):
            write_jsonl(self.proj / f'{session}.jsonl', assistant(n))
        run = self._workflow_agent('a-first', 3)
        linked = self.proj / 'b-resumed' / 'subagents' / 'workflows'
        linked.mkdir(parents=True)
        try:
            (linked / run.name).symlink_to(run, target_is_directory=True)
        except OSError:
            self.skipTest('sembolik bağ izni yok')
        self.ingest()
        self.assertEqual({o['session']: o['istek'] for o in self.summary()['oturumlar']},
                         {'a-first': 2, 'b-resumed': 1})

    def test_non_utf8_file_and_folder_names_are_counted(self):
        # Linux'ta UTF-8 olmayan ad surrogateescape ile çözülür; macOS ve Windows böyle adı kabul etmez.
        folder = os.fsencode(self.projects) + b'/-proj\xff'
        try:
            os.mkdir(folder)
            fd = os.open(folder + b'/sess\xfe.jsonl', os.O_WRONLY | os.O_CREAT, 0o600)
        except (OSError, UnicodeError, TypeError, ValueError):
            self.skipTest('dosya sistemi UTF-8 olmayan adı kabul etmiyor')
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps(assistant(2)) + '\n')
        write_jsonl(self.proj / 'z-later.jsonl', assistant(3))
        for updated in (2, 0):  # ikinci taramada değişmeyen dosya yeniden yazılmaz
            result = self.ingest()
            self.assertEqual((result['durum'], result.get('hatali', 0), result['guncellenen']), ('tamam', 0, updated))
        self.assertEqual(self.stored()[1], ['m2:r2', 'm3:r3'])
        self.assertEqual(self.summary()['toplam']['istek'], 2)

    def test_surrogateescape_names_from_discovery_are_stored(self):
        # Linux'taki UTF-8 olmayan adların taşınabilir benzeri: keşif vekil karakterli ad döndürür.
        write_jsonl(self.proj / 'a-good.jsonl', assistant(1))
        write_jsonl(self.proj / 'sess' / 'subagents' / 'agent-x.jsonl', assistant(2))
        real = usage._discover

        def odd_names(root):
            for path, session, project, agent_id, agent_type in real(root):
                yield (path, session + '\udcff', project + '\udcfe',
                       None if agent_id is None else agent_id + '\udcfd', agent_type)

        with mock.patch.object(usage, '_discover', odd_names):
            result = self.ingest()
            self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
            self.assertEqual(self.summary()['toplam']['istek'], 2)
        self.assertEqual(self.stored(), (['a-good.jsonl', 'agent-x.jsonl'], ['m1:r1', 'm2:r2']))

    def test_transcript_without_timestamps_can_be_ingested_again(self):
        first, second = assistant(1), assistant(2)
        del first['timestamp'], second['timestamp']
        write_jsonl(self.proj / 'sess.jsonl', first)
        self.assertEqual(self.ingest()['durum'], 'tamam')
        write_jsonl(self.proj / 'sess.jsonl', first, second)
        result = self.ingest()
        self.assertEqual((result['durum'], result['guncellenen'], result.get('hatali', 0)), ('tamam', 1, 0))
        self.assertEqual(self.stored()[1], ['m1:r1', 'm2:r2'])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'FIFO yalnız POSIX sistemlerde var')
    def test_fifo_named_like_a_transcript_does_not_hang_ingest(self):
        fifo = self.proj / 'a-pipe.jsonl'
        os.mkfifo(fifo)
        write_jsonl(self.proj / 'c-later.jsonl', assistant(3))
        box = {}
        worker = threading.Thread(target=lambda: box.update(result=self.ingest()), daemon=True)
        worker.start()
        worker.join(60)
        hung = worker.is_alive()
        if hung:
            # Okuyanı serbest bırak ki kilit sonraki testlere takılı kalmasın.
            with contextlib.suppress(OSError):
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(30)
        self.assertFalse(hung, 'ingest bir FIFO üzerinde bekledi')
        self.assertEqual(box['result']['durum'], 'tamam')


def _recent(minutes):
    """Varsayılan 30 günlük pencerenin içinde kalan, testin çalıştığı ana göre bir zaman damgası."""
    when = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return when.strftime('%Y-%m-%dT%H:%M:%S.000Z')


class _WindowsLikeDatetime(datetime):
    """Windows'ta localtime_s 1970 öncesini OverflowError değil OSError (EINVAL) ile reddeder."""

    def astimezone(self, tz=None):
        if self.year < 1970:
            raise OSError(22, 'Invalid argument')
        return super().astimezone(tz)


class OutOfRangeTimestampTest(PanelCase):
    """Sözdizimi geçerli ama yerel saate çevrilince tarih aralığının dışına taşan zaman damgaları."""
    BAD = ('0001-01-01T00:00:00+01:00', '9999-12-31T23:59:59-14:00')

    def write_transcripts(self, bad):
        write_jsonl(self.proj / 'a-good.jsonl', assistant(1, ts=_recent(30)))
        # Bozuk damga dosyanın ilk asistan satırında: açılış kaydının damgası olurdu.
        write_jsonl(self.proj / 'b-hostile.jsonl', assistant(2, ts=bad), assistant(4, ts=_recent(20)))
        write_jsonl(self.proj / 'c-later.jsonl', assistant(3, ts=_recent(10)))

    def assert_default_views(self, state):
        out = panel.PanelCore(state, projects_dir=self.projects).usage_summary({})
        self.assertEqual((out['toplam']['istek'], out['acilis']['oturum']), (3, 2))
        for filters in ({'day': _recent(0)[:10]}, {'days': 30, 'hour': 3}):
            usage.summary(state, projects_dir=self.projects, **filters)

    def test_out_of_range_timestamp_does_not_break_default_view(self):
        for n, bad in enumerate(self.BAD):
            with self.subTest(bad):
                state = self.root / f'state-{n}'
                self.write_transcripts(bad)
                self.assert_default_views(state)
                stamps = self.rows('SELECT ts FROM startup UNION SELECT ts FROM requests '
                                   'UNION SELECT first_ts FROM sessions UNION SELECT last_ts FROM sessions', state)
                # Kullanılamayan damga ambara hiç yazılmaz; dosya ve iyi satırları sayılır.
                self.assertNotIn((bad,), stamps)
                self.assertEqual(self.stored(state)[0], ['a-good.jsonl', 'b-hostile.jsonl', 'c-later.jsonl'])

    def store_startup(self, state, bad):
        with contextlib.closing(sqlite3.connect(usage.db_path(state))) as con, con:
            con.execute("UPDATE startup SET ts=? WHERE session='b-hostile'", (bad,))
            self.assertEqual(con.total_changes, 1)

    def test_out_of_range_timestamp_already_in_store_does_not_break_summary(self):
        # Önceki sürümün ambara yazdığı bozuk açılış damgası, transkript silinse de paneli kilitlemez.
        for n, bad in enumerate(self.BAD):
            with self.subTest(bad):
                state = self.root / f'state-{n}'
                self.write_transcripts(bad)
                self.ingest(state)
                self.store_startup(state, bad)
                (self.proj / 'b-hostile.jsonl').unlink()
                self.assert_default_views(state)

    def test_windows_style_oserror_from_timestamp_is_contained(self):
        bad = '1969-07-20T20:17:40Z'
        self.write_transcripts(bad)
        with mock.patch.object(usage, 'datetime', _WindowsLikeDatetime):
            result = self.ingest()
            self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
            # Satır bazında atlanır, dosyanın iyi satırları kaybolmaz.
            self.assertEqual(self.stored()[1], ['m1:r1', 'm2:r2', 'm3:r3', 'm4:r4'])
            self.store_startup(self.state, bad)
            self.assert_default_views(self.state)


class ContextJumpTest(PanelCase):
    def _contexts(self, project, contexts):
        """Her sayı bir isteğin toplam bağlamıdır (input + cache yazma + cache okuma)."""
        write_jsonl(self.projects / project / f'{project}-oturum.jsonl', *(
            assistant(f'{project}-{n}', ts=f'2026-11-30T12:{n:02d}:00Z', inp=10 if context else 0,
                      cache_creation_input_tokens=90 if context else 0, cache_read_input_tokens=max(context - 100, 0))
            for n, context in enumerate(contexts)))

    def _jumps(self, **filters):
        self.ingest()
        data = self.summary(days=30, **filters)
        return data['sicrama'], [t['metin'] for t in data['ipuclari'] if t['baslik'].startswith('Tek adımda')]

    def test_jumps_are_counted_per_project_from_measured_usage(self):
        self._contexts('dokum', [50_000, 180_000, 185_000, 400_000])
        self._contexts('tek', [20_000, 130_000])
        self._contexts('acilis', [300_000, 310_000])           # büyük açılış sıçrama değildir
        self._contexts('sikisma', [400_000, 40_000, 140_000])  # küçülme sayılmaz, tam 100 bin eşikte kalır
        jumps, (tip,) = self._jumps()
        self.assertEqual(jumps, [{'project': 'dokum', 'kez': 2, 'token': 345_000, 'en_buyuk': 215_000},
                                 {'project': 'tek', 'kez': 1, 'token': 110_000, 'en_buyuk': 110_000}])
        for part in ('3 istekte', '455 K', 'dokum projesinde: 2 kez'):
            self.assertIn(part, tip)
        self.assertEqual([jump['project'] for jump in self._jumps(project='tek')[0]], ['tek'])
        self.assertEqual(self._jumps(day='2026-11-29')[0], [])

    def test_tip_says_the_top_project_leads_by_tokens_not_by_count(self):
        self._contexts('buyuk', [10_000, 510_000])
        self._contexts('sik', [10_000, 111_000, 212_000, 313_000, 414_000])
        tip, = self._jumps()[1]
        self.assertIn('5 istekte', tip)
        self.assertIn('Token olarak en çoğu buyuk projesinde: 1 kez, 500 K.', tip)

    def test_steady_growth_and_a_return_after_a_small_side_request_are_no_jump(self):
        self._contexts('duz', [50_000, 90_000, 150_000, 249_000])
        self._contexts('sayacsiz', [150_000, 170_000, 0, 0, 175_000])
        self._contexts('bos-acilis', [0, 130_000])
        self._contexts('yan', [180_000, 20_000, 181_000, 21_000, 182_000])
        self.assertEqual(self._jumps(), ([], []))


class UsagePrivacyAndMetricsTest(PanelCase):
    SECRETS = {'prompt': 'GIZLI_MESAJ_CANARY_9871 banka sifreleri', 'title': 'BASLIK_CANARY_6543 ozel oturum basligi',
               'agent': 'ALT_AJAN_GOREV_CANARY_3210 gizli gorev', 'tool': 'ARAC_CIKTI_CANARY_1122 dosya icerigi',
               'hook': 'HOOK_CANARY_4455 baglam metni'}

    def setUp(self):
        super().setUp()

        def at(clock, kind, **fields):
            return {'type': kind, 'timestamp': f'2026-11-30T{clock}Z', **fields}

        def said(clock, content, **fields):
            return at(clock, 'user', message={'role': 'user', 'content': content}, **fields)

        def answer(clock, n, model, inp, out, written, read):
            return assistant(n, f'2026-11-30T{clock}Z', model, inp, out, cache_creation_input_tokens=written,
                             cache_read_input_tokens=read)

        prompt, title = self.SECRETS['prompt'], self.SECRETS['title']
        # Aynı cevap için akış (streaming) satırı: daha büyük output_tokens tutulmalı, çift sayılmamalı.
        streamed = [answer(clock, 1, 'claude-sonnet-4-5', 100, out, 500, 1000)
                    for clock, out in (('10:00:10', 20), ('10:00:12', 80))]
        for row in streamed:
            row['message']['content'] = [{'type': 'tool_use', 'id': 'tu-1', 'name': 'Read'}]
        self.main_jsonl = self.proj / 'sess-001.jsonl'
        write_jsonl(
            self.main_jsonl,
            at('10:00:00', 'custom-title', customTitle=title),
            at('10:00:01', 'summary', summary=title),
            at('10:00:02', 'attachment', uuid='att-inst',
               attachment={'type': 'instructions', 'files': [{'content': 'x' * 400}]}),
            at('10:00:03', 'attachment', uuid='att-hook-1', attachment={
                'type': 'hook_additional_context', 'hookEvent': 'SessionStart', 'hookName': 'beyin-start',
                'content': self.SECRETS['hook']}),
            said('10:00:05', prompt),
            *streamed,
            said('10:00:15', [{'type': 'tool_result', 'tool_use_id': 'tu-1', 'content': self.SECRETS['tool']}]),
            # Sentetik model ve meta kullanıcı satırı sayılmamalı.
            answer('10:00:16', 'syn', '<synthetic>', 9999, 9999, 0, 0),
            said('10:00:20', prompt, isMeta=True),
            said('10:01:00', [{'type': 'text', 'text': prompt}]),
            answer('10:01:05', 2, 'claude-haiku-4-5', 50, 40, 0, 2000),
            'bozuk-json-satiri')
        # Çatallanan oturum aynı cevabı kopyalarsa yalnız ilki sayılmalı.
        write_jsonl(self.proj / 'sess-002-fork.jsonl', said('11:00:00', prompt), streamed[1])
        sub = self.proj / 'sess-001' / 'subagents'
        write_jsonl(sub / 'agent-sub1.jsonl', answer('10:02:00', 3, 'claude-haiku-4-5', 30, 25, 200, 100))
        (sub / 'agent-sub1.meta.json').write_text(
            json.dumps({'agentType': 'Explore', 'description': self.SECRETS['agent']}), encoding='utf-8')

    def assert_no_text(self, data):
        for secret in self.SECRETS.values():
            self.assertNotIn(secret, data)

    def test_ingest_stores_no_raw_message_text_and_counts_accurately(self):
        # Eski şemadan kalma prompts tablosu varsa silinir.
        self.state.mkdir()
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as con, con:
            con.execute('CREATE TABLE prompts(file TEXT, idx INTEGER, session TEXT, ts TEXT, text TEXT)')
            con.execute("INSERT INTO prompts VALUES('f', 0, 's', 't', ?)", (self.SECRETS['prompt'],))
        result = self.ingest()
        self.assertEqual((result['durum'], result['taranan'], result['guncellenen']), ('tamam', 3, 3))
        self.assertEqual(self.ingest()['guncellenen'], 0)
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name='prompts'"), [])
        self.assert_no_text(usage.db_path(self.state).read_bytes().decode('utf-8', 'replace'))

        data = self.summary(days=30)
        self.assert_no_text(json.dumps(data, ensure_ascii=False))
        # Toplamlar: 100+80+500+1000=1680, 50+40+0+2000=2090, alt ajan 30+25+200+100=355
        total = data['toplam']
        self.assertEqual({name: total[name] for name in ('istek', 'inp', 'out', 'cc5', 'cr', 'taze', 'toplam')},
                         {'istek': 3, 'inp': 180, 'out': 145, 'cc5': 700, 'cr': 3100, 'taze': 180 + 145 + 700,
                          'toplam': 1680 + 2090 + 355})
        # Araç ve hook: ham metin değil, yalnız uzunluğu.
        tool, hook = data['araclar'][0], data['hooklar'][0]
        self.assertEqual((tool['tool'], tool['karakter']), ('Read', len(self.SECRETS['tool'])))
        self.assertEqual((hook['hook'], hook['karakter']), ('beyin-start', len(self.SECRETS['hook'])))
        self.assertEqual((data['acilis']['oturum'], data['acilis']['ortalama_baglam']), (1, 100 + 500 + 1000))

        detail = usage.session_detail(self.state, 'sess-001')
        self.assert_no_text(json.dumps(detail, ensure_ascii=False))
        self.assertEqual((len(detail['turlar']), detail['ajanlar'][0]['agent_type']), (2, 'Explore'))

        # Kaynak dosya silindikten sonra ambardaki satırlar korunur.
        self.main_jsonl.unlink()
        self.ingest()
        self.assertEqual(self.summary(days=30)['toplam']['toplam'], total['toplam'])

    def test_session_total_is_not_capped_by_the_list(self):
        for n in range(205):
            write_jsonl(self.proj / f'cok-{n:03}.jsonl', assistant(f'cok-{n}', ts='2026-11-30T12:00:00Z'))
        self.ingest()
        data = self.summary()
        self.assertEqual((len(data['oturumlar']), data['oturum_sayisi']), (200, 206))  # 205 ve sess-001
        text = panel._human_ozet({**data, 'gun': 7}, {})
        self.assertIn('Oturum: 206', text)
        self.assertIn('Token özeti (son 7 gün):', text)
        self.assertEqual(self.summary(day='2026-11-29')['oturum_sayisi'], 0)

    def test_refresh_and_v1_migration_keep_forked_tool_and_hook_ownership(self):
        fork = self.projects / 'other-project' / 'copied-session.jsonl'
        fork.parent.mkdir()
        shutil.copyfile(self.main_jsonl, fork)
        self.ingest()
        with contextlib.closing(sqlite3.connect(usage.db_path(self.state))) as db, db:
            # A v1 warehouse contains live measurements even after a transcript expires.
            db.execute("UPDATE meta SET value='1' WHERE key='schema'")
            for table in ('tools', 'hooks'):
                db.execute(f'DROP VIEW u{table}')
                db.execute(f'CREATE VIEW u{table} AS SELECT * FROM {table} WHERE rowid IN '
                           f'(SELECT MIN(rowid) FROM {table} GROUP BY id)')
        fork.unlink()
        with self.main_jsonl.open('a', encoding='utf-8') as stream:
            stream.write('\n')
        self.ingest()
        for table in ('tools', 'hooks'):
            self.assertEqual(self.rows(f'SELECT COUNT(*) FROM {table}'), [(2,)])
            self.assertEqual(self.rows(f'SELECT session FROM u{table}'), [('sess-001',)])
        stats = self.summary(project='other-project')
        self.assertEqual((stats['araclar'], stats['hooklar']), ([], []))

    def test_opening_median_of_an_even_count_is_between_the_two_middle_sessions(self):
        for name, tokens in (('a', 10_000), ('b', 90_000)):
            write_jsonl(self.projects / 'iki-oturum' / f'iki-{name}.jsonl',
                        assistant(name, ts='2026-11-30T12:00:05Z', inp=tokens))
        self.ingest()
        opening = self.summary(project='iki-oturum')['acilis']
        self.assertEqual((opening['oturum'], opening['ortalama_baglam'], opening['medyan_baglam']), (2, 50_000, 50_000))

    def _agent(self, name, *steps):
        """steps: (dakika, yazılan 5 dk cache, yazılan 1 saat cache, okunan cache)."""
        write_jsonl(self.proj / 'sess-001' / 'subagents' / f'agent-{name}.jsonl', *(
            assistant(f'{name}-{n}', ts=f'2026-11-30T{12 + minute // 60}:{minute % 60:02d}:00Z', inp=1,
                      cache_creation_input_tokens=short + long, cache_read_input_tokens=read,
                      cache_creation={'ephemeral_5m_input_tokens': short, 'ephemeral_1h_input_tokens': long})
            for n, (minute, short, long, read) in enumerate(steps)))

    def _waiting(self, **filters):
        self.ingest()
        data = self.summary(days=30, **filters)
        return data['ajan_bekleme'], [t['metin'] for t in data['ipuclari'] if t['baslik'].startswith('Bekleyen')]

    def test_waiting_subagents_that_rewrite_their_context_are_measured(self):
        self._agent('bekleyen', (0, 1000, 0, 0), (2, 100, 0, 1000), (12, 3200, 0, 0), (30, 3300, 0, 0))
        self._agent('hizli', (0, 1000, 0, 0), (1, 1100, 0, 0))        # bekleme yok: başka nedenle yeniden yazım
        self._agent('okuyan', (0, 1000, 0, 0), (20, 50, 0, 1000))     # bekledi ama cache duruyordu
        self._agent('saatlik', (0, 0, 1000, 0), (59, 0, 1100, 0))     # zaten bir saatlik cache
        waiting, (tip,) = self._waiting()
        self.assertEqual(waiting, {'yazma': 13050, 'yeniden': 6500, 'kez': 2})
        for part in ('2 kez', '%50', 'subagentPromptCacheTtl'):
            self.assertIn(part, tip)

    def test_waiting_subagent_tip_stays_silent_when_the_hour_cache_would_cost_more(self):
        self._agent('uzun', (0, 1000, 0, 0), (90, 5000, 0, 0), (200, 6000, 0, 0))  # bir saatlik cache de dolardı
        self._agent('az', (0, 9000, 0, 0), (10, 5000, 0, 0), (20, 5000, 0, 0))
        self.assertEqual(self._waiting(), ({'yazma': 31200, 'yeniden': 10000, 'kez': 2}, []))  # %32

    def test_waiting_subagent_tip_stays_silent_without_a_pattern(self):
        self._agent('tek', (0, 1000, 0, 0), (10, 1100, 0, 0))
        waiting, tips = self._waiting()
        self.assertEqual((waiting['kez'], tips), (1, []))
        self.assertEqual(self._waiting(project='yok')[0], {'yazma': 0, 'yeniden': 0, 'kez': 0})


class UsageCliTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.cwd = self.root / 'bos-calisma'
        self.cwd.mkdir()
        write_jsonl(self.proj / 's1.jsonl', assistant(1))

    def usage(self, *args, **env):
        done = self.command(*args, script=PACK / 'usage.py', cwd=self.cwd, **env)
        self.assertEqual(list(self.cwd.iterdir()), [])
        return done

    def test_help_and_wrong_arguments_write_nothing(self):
        for args, code in ((['--help'], 0), (['-h'], 0), ([], 2), (['--bilinmeyen-bayrak'], 2)):
            with self.subTest(args=args):
                done = self.usage(*args)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertIn('usage.py', done.stderr if code else done.stdout)
        done = subprocess.run([sys.executable, '-B', str(PACK / 'usage.py'), '--help'], cwd=self.cwd,
                              capture_output=True, env=inherited_env(PYTHONIOENCODING='cp1252'), timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(list(self.cwd.iterdir()), [])

    def test_transcripts_come_from_the_config_folder_or_the_named_one(self):
        state, named = self.root / 'state', self.root / 'state-named'
        done = subprocess.run([sys.executable, '-I', '-B', str(PACK / 'usage.py'), str(state)], cwd=self.cwd, text=True,
                              capture_output=True, encoding='utf-8', timeout=30,
                              env=inherited_env(CLAUDE_CONFIG_DIR=str(self.root)))
        self.assertEqual(done.returncode, 0, done.stderr)
        # --projects-dir alone must find the transcripts: the default folder here is empty.
        flag = self.usage(str(named), '--projects-dir', self.projects, CLAUDE_CONFIG_DIR=str(self.home))
        self.assertEqual(flag.returncode, 0, flag.stderr)
        for folder, answer in ((state, done), (named, flag)):
            result = json.loads(answer.stdout)
            self.assertEqual((result['durum'], result['taranan']), ('tamam', 1))
            self.assertTrue(usage.db_path(folder).is_file())
        self.assertEqual(list(self.cwd.iterdir()), [])


class JevStatsTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {'BEYIN_JEV_DISABLE': ''}))
        self.state.mkdir()
        call = {'mode': 'on', 'provider': 'typesafe', 'cache_hit': False, 'degraded': False}
        write_jsonl(
            self.state / 'jev-calls.jsonl',
            {**call, 'at': NOW - 3600, 'purpose': 'retrieval', 'latency_ms': 120, 'input_tokens': 1000,
             'output_tokens': 100, 'cache_hit': True},
            {**call, 'at': NOW - 1800, 'purpose': 'review', 'latency_ms': 400, 'input_tokens': 2000,
             'output_tokens': 200, 'degraded': True, 'code': 'timeout'},
            {**call, 'at': NOW - 900, 'purpose': 'retrieval', 'latency_ms': 200, 'input_tokens': 500},
            # auto_context kalibrasyon olayı API çağrısı değildir; atlanmalı.
            {'at': NOW - 600, 'event': 'auto_context', 'mode': 'on', 'outcome': 'scored', 'dropped': 1},
            # 14 günlük pencere dışı.
            {'at': NOW - 30 * 86400, 'purpose': 'answer', 'mode': 'on', 'latency_ms': 50, 'input_tokens': 100},
            'bozuk-satir')
        (self.state / 'jev.json').write_text(
            json.dumps({'mode': 'on', 'provider': 'typesafe', 'features': ['context', 'review']}), encoding='utf-8')

    def test_latency_errors_and_cache(self):
        stats = jev.summary(self.state, now=NOW)
        want = {'toplam_kayit': 4, 'pencere_cagri': 3, 'cagri': 3, 'gecikme_medyan_ms': 200, 'gecikme_p95_ms': 400,
                'degraded': 1, 'hata_sayisi': 1, 'hata_kodlari': [{'kod': 'timeout', 'adet': 1}], 'cache_hit': 1,
                'input_token': 3500, 'output_token': 300, 'fiyat_var': False, 'usd': None}
        self.assertEqual({name: stats[name] for name in want}, want)
        self.assertAlmostEqual(stats['degraded_oran'], 1 / 3)
        self.assertAlmostEqual(stats['cache_oran'], 1 / 3)
        self.assertEqual((stats['durum']['mod'], stats['durum']['saglayici']), ('on', 'typesafe'))

    def test_settings_and_prices_are_read_with_and_without_a_bom(self):
        settings, prices = self.state / 'jev.json', self.state / 'fiyat.json'
        settings.write_bytes(b'\xef\xbb\xbf' + settings.read_bytes())
        for encoding, rates, usd in (
                ('utf-8', {'usd_per_million_input_tokens': 2.0, 'usd_per_million_output_tokens': 10.0}, 0.01),
                ('utf-8-sig', {'usd_per_million_input_tokens': 2.0}, 0.007)):
            with self.subTest(encoding):
                prices.write_text(json.dumps(rates), encoding=encoding)
                stats = jev.summary(self.state, now=NOW, price_path=prices)
                self.assertTrue(stats['fiyat_var'])
                self.assertAlmostEqual(stats['usd'], usd)
                self.assertEqual((stats['durum']['mod'], stats['durum']['saglayici']), ('on', 'typesafe'))


class PanelCommandTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state.mkdir()
        write_jsonl(self.proj / 's1.jsonl', assistant(1, inp=42))
        write_jsonl(self.state / 'jev-calls.jsonl', {
            'at': time.time() - 60, 'purpose': 'retrieval', 'mode': 'on', 'latency_ms': 150, 'input_tokens': 250,
            'cache_hit': False, 'degraded': True, 'code': 'rate_limit'})

    def ozet(self):
        return self.panel('ozet', '--state', self.state)

    def test_broken_store_and_log_are_named_with_a_next_step(self):
        store, log = usage.db_path(self.state), self.state / 'jev-calls.jsonl'
        store.write_bytes(b'GIZLI-METIN' * 200)
        code, out = self.ozet()
        self.assertEqual((code, out['durum']), (1, 'hata'))
        self.assertTrue(out['mesaj'].startswith(f'{store} bozuk'), out)
        self.assertIn('taşıyıp', out['mesaj'])
        self.assertNotIn('GIZLI-METIN', out['mesaj'])
        store.unlink()
        store.mkdir()
        code, out = self.ozet()
        self.assertEqual((code, out['mesaj']), (1, f'{store} bir dosya değil, klasör. Klasörü başka yere taşıyın.'))
        store.rmdir()
        log.write_bytes('{"at": 1, "purpose": "GIZLI-METIN ş"}'.encode('cp1254'))
        code, out = self.ozet()
        self.assertEqual(code, 1)
        self.assertTrue(out['mesaj'].startswith(f'{log} UTF-8 değil.'), out)

    def test_a_dangling_store_link_is_not_called_a_permission_problem(self):
        store = usage.db_path(self.state)
        try:
            store.symlink_to(self.state / 'yok' / 'usage.sqlite3')
        except OSError:
            self.skipTest('no links here')
        code, out = self.ozet()
        self.assertEqual((code, out['mesaj']),
                         (1, f'{store} olmayan bir dosyaya bağlantı. Bağlantıyı düzeltin ya da kaldırın.'))

    def test_deeply_nested_state_counts_as_malformed(self):
        deep = '{"a":' * 60000 + '1' + '}' * 60000
        for path in (self.state / 'jev-calls.jsonl', panel._running_path(self.state)):
            path.parent.mkdir(exist_ok=True)
            path.write_text(deep, encoding='utf-8')
        self.assertEqual(self.ozet()[0], 0)
        self.assertIsNone(panel.read_running(self.state))

    def test_common_options_survive_both_positions(self):
        common = ('--state', self.state, '--vault', self.vault, '--projects-dir', self.projects, '--json')
        for args in ((*common, 'ozet', '--days', '0'), ('ozet', *common, '--days', '0')):
            done = self.command(*args)
            self.assertEqual(done.returncode, 0, done.stderr)
            used = json.loads(done.stdout)['usage']
            self.assertEqual((used['toplam']['inp'], used['oturumlar'][0]['project']), (42, 'geçici klasör'))
        self.assertEqual(self.command('--vault', self.vault / 'missing', 'durum').returncode, 2)

    def test_redirected_text_and_errors_are_utf8_under_a_legacy_code_page(self):
        env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='0', PYTHONIOENCODING='cp1252')
        for args, code, stream, said in (
                (['ozet', '--days', '0', '--state', self.state, '--projects-dir', self.projects], 0, 'stdout',
                 'Token özeti (tüm kayıtlar):'), (['ac', '--port', '1'], 2, 'stderr', 'arasında olmalı')):
            done = subprocess.run([sys.executable, str(PACK / 'panel.py'), *map(str, args)], capture_output=True,
                                  env=env, timeout=30)
            self.assertEqual(done.returncode, code, done.stderr)
            self.assertIn(said, getattr(done, stream).decode('utf-8'))

    def test_the_server_starts_answers_and_stops_from_the_installed_folder(self):
        env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='cp1252')
        installed = self.vault / 'scripts/kullanim-paneli'
        shutil.copytree(PACK, installed, ignore=shutil.ignore_patterns('__pycache__'))
        command = [sys.executable, str(installed / 'panel.py')]
        common = ['--state', str(self.state), '--projects-dir', str(self.projects)]

        def answer(*args):
            done = subprocess.run([*command, *args, '--json', *common], capture_output=True, env=env, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
            return json.loads(done.stdout.decode('utf-8'))

        summary = answer('ozet', '--days', '0')
        self.assertEqual((summary['usage']['toplam']['inp'], summary['jev']['cagri']), (42, 1))
        self.assertEqual(list(self.vault.iterdir()), [self.vault / 'scripts'])
        self.assertFalse((installed / '__pycache__').exists())
        self.assertEqual(self.panel('durum', '--state', self.state)[1], {'durum': 'calismiyor', 'eski_kayit': False})

        proc = subprocess.Popen([*command, 'ac', '--no-browser', *common], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.monotonic() + 20
        while True:
            if proc.poll() is not None:
                self.fail(proc.communicate()[1].decode('cp1252', 'replace'))
            running = panel.read_running(self.state)
            if running and panel.alive(running):
                break
            self.assertLess(time.monotonic(), deadline,
                            'listener did not answer' if running else 'running.json was never published')
            time.sleep(0.02)
        self.assertEqual(running['pid'], proc.pid)
        status, body = panel._request(running, 'GET', '/api/durum')
        self.assertEqual((status, Path(json.loads(body)['state'])), (200, self.state))
        self.assertEqual(self.panel('durum', '--state', self.state)[1]['durum'], 'calisiyor')
        self.assertEqual(answer('durdur')['durum'], 'durduruldu')
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err.decode('cp1252', 'replace'))
        self.assertTrue(out)

    def test_ozet_never_opens_env_file_or_reads_credentials(self):
        env_file = self.root / 'jev-secret.env'
        env_file.write_text('TYPESAFE_API_KEY=gizli_anahtar_canary_5511\n', encoding='utf-8')
        os.chmod(env_file, 0)
        self.addCleanup(os.chmod, env_file, 0o600)
        (self.state / 'jev.json').write_text(json.dumps({
            'mode': 'on', 'provider': 'typesafe', 'features': ['context', 'review'], 'env_file': str(env_file)}),
            encoding='utf-8')
        cli, opened, real_open = panel.load_cli(None), [], builtins.open

        def spy_open(file, *args, **kwargs):
            with contextlib.suppress(TypeError, OSError):
                if Path(file).resolve() == env_file:
                    opened.append(str(file))
            return real_open(file, *args, **kwargs)

        buf = io.StringIO()
        with mock.patch('builtins.open', side_effect=spy_open), contextlib.redirect_stdout(buf), \
                mock.patch.dict(os.environ, {'TYPESAFE_API_KEY': 'ortam_anahtar_canary'}):
            shown = [jev.status(self.state, cli=cli), jev.summary(self.state, cli=cli)['durum']]
            self.assertEqual(panel.main(['ozet', '--days', '0', '--json', '--state', str(self.state),
                                         '--projects-dir', str(self.projects)]), 0)
        shown.append(json.loads(buf.getvalue())['jev']['durum'])
        for status in shown:
            self.assertEqual((status['mod'], status['saglayici'], status['anahtar_var']), ('on', 'typesafe', None))
        self.assertEqual(opened, [])

    def test_ozet_with_vault_flag_writes_nothing_to_vault_without_dontwritebytecode(self):
        scripts = self.vault / '.claude' / 'scripts'
        scripts.mkdir(parents=True)
        shutil.copy2(ROOT / 'scripts' / 'beyin_v3.py', scripts / 'beyin_v3_cli.py')
        shutil.copy2(ROOT / 'template' / '.claude' / 'scripts' / 'beyin_v3_jev_client.py', scripts)
        (scripts / 'beyin_v3_sync.py').write_text('# marker\n', encoding='utf-8')
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        env_file = self.root / 'vault-jev.env'
        env_file.write_text('TYPESAFE_API_KEY=gizli_vault_canary\n', encoding='utf-8')
        (self.state / 'jev.json').write_text(json.dumps({
            'mode': 'on', 'provider': 'typesafe', 'features': ['context'], 'env_file': str(env_file)}),
            encoding='utf-8')

        def tree():
            return sorted((path.relative_to(self.vault).as_posix(), path.is_dir() or path.stat().st_size)
                          for path in self.vault.rglob('*'))

        before = tree()
        env = {key: value for key, value in inherited_env().items() if key != 'PYTHONDONTWRITEBYTECODE'}
        done = subprocess.run([sys.executable, str(PACK / 'panel.py'), 'ozet', '--vault', str(self.vault),
                               '--projects-dir', str(self.projects), '--days', '0', '--json'],
                              capture_output=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
        payload = json.loads(done.stdout.decode('utf-8'))
        self.assertEqual((payload['usage']['toplam']['inp'], payload['jev']['cagri']), (42, 1))
        self.assertEqual((payload['jev']['durum']['mod'], payload['jev']['durum']['anahtar_var']), ('on', None))
        self.assertEqual(tree(), before)


class PanelCwdVaultTest(PanelCase):
    """Çalışma dizini kasa kodu kaynağı değildir."""

    def setUp(self):
        super().setUp()
        self.marker = self.root / 'MARKER'
        write_jsonl(self.proj / 's1.jsonl', assistant(1))

    def plant(self, path):
        """Çalışırsa iz bırakan bir modül."""
        path.parent.mkdir(parents=True)
        path.write_text(f'from pathlib import Path\nPath({str(self.marker)!r}).write_text("x")\n', encoding='utf-8')

    def make_vault(self, name, state=None):
        vault = self.root / name
        vault.mkdir(parents=True)
        (vault / 'beyin.py').write_text('# kasa\n', encoding='utf-8')
        if state:
            (vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(state)}), encoding='utf-8')
        return vault

    def install_panel(self, folder):
        shutil.copytree(PACK, folder / 'kullanim-paneli', ignore=shutil.ignore_patterns('__pycache__'))
        return folder / 'kullanim-paneli' / 'panel.py'

    def assert_runs_no_planted_code(self, script, cwd, *commands):
        for args in commands:
            with self.subTest(script=script, cwd=cwd, command=args[0]):
                self.assertEqual(self.panel(*args, script=script, cwd=cwd, process=args[0] != 'ozet')[0], 0)
                self.assertFalse(self.marker.exists())

    def test_a_folder_that_looks_like_a_vault_runs_no_code_and_chooses_no_state(self):
        foreign = self.root / 'yabanci-state'
        folder = self.make_vault('paylasilan', foreign)
        self.plant(folder / '.claude' / 'scripts' / 'beyin_v3_cli.py')
        # Panel deponun kendisinde, ya da depo o klasörün içinde.
        checkout = folder / 'avenoxbeyin'
        nested = self.install_panel(checkout / 'extras')
        (checkout / 'scripts').mkdir()
        shutil.copy2(ROOT / 'scripts' / 'beyin_v3.py', checkout / 'scripts')
        for script in (PACK / 'panel.py', nested):
            self.assert_runs_no_planted_code(script, folder, ('durum',), ('ozet', '--days', '0'), ('guncelle',))
        self.assertFalse(foreign.exists())
        self.assertTrue(usage.db_path(self.home / '.beyin' / 'kullanim-paneli-state').is_file())

    def test_code_above_the_installed_panel_is_never_loaded(self):
        script = self.install_panel(self.make_vault('ust/kasa') / 'scripts')
        self.plant(self.root / 'ust' / 'scripts' / 'beyin_v3.py')
        for cwd in (self.root, self.root / 'ust'):
            self.assert_runs_no_planted_code(script, cwd, ('durum',), ('ozet', '--days', '0'))

    def test_a_named_state_needs_no_code_of_the_vault_the_panel_is_in(self):
        vault = self.make_vault('kasa')
        self.plant(vault / '.claude' / 'scripts' / 'beyin_v3_cli.py')
        self.assert_runs_no_planted_code(self.install_panel(vault / 'scripts'), vault, ('durum', '--state', self.state))

    def test_a_named_vault_or_the_one_the_panel_is_installed_in_chooses_the_state(self):
        for layout in ('--vault', 'scripts', 'extras'):
            with self.subTest(layout=layout):
                state = self.root / f'state-{layout}'
                vault = self.make_vault(f'kasa-{layout}', state)
                if layout == '--vault':
                    code, _ = self.panel('guncelle', '--vault', vault)
                else:
                    code, _ = self.panel('guncelle', script=self.install_panel(vault / layout), cwd=vault)
                self.assertEqual(code, 0)
                self.assertTrue(usage.db_path(state).is_file())
        with self.assertRaises(panel.PanelError) as ctx:
            panel.resolve_state(vault=vault, state=vault / 'ic-state')
        self.assertEqual(ctx.exception.status, 400)


@unittest.skipIf(os.name == 'nt', 'POSIX izin bitleri Windows ACL modelinde yok')
class PanelStateModesTest(PanelCase):
    """Ambar yalnız kullanıcıya açıktır."""

    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o022))
        self.default = self.home / '.beyin' / 'kullanim-paneli-state'

    def assert_modes(self, *expected):
        for path, mode in expected:
            self.assertEqual(oct(stat.S_IMODE(path.stat().st_mode)), oct(mode), path)

    def test_default_state_and_store_are_private(self):
        self.assertEqual(self.panel('guncelle')[0], 0)
        self.assert_modes((self.default.parent, 0o700), (self.default, 0o700), (usage.db_path(self.default), 0o600))

    def test_existing_default_store_from_older_release_is_narrowed(self):
        store = usage.db_path(self.default)
        self.default.mkdir(parents=True)
        store.touch()
        self.assert_modes((self.default, 0o755), (store, 0o644))
        self.assertEqual(self.panel('ozet', '--days', '0')[0], 0)
        self.assert_modes((self.default, 0o700), (store, 0o600))

    def test_new_explicit_state_is_private_and_existing_folder_keeps_its_mode(self):
        fresh, shared = self.root / 'yeni' / 'panel-state', self.root / 'ortak'
        shared.mkdir()
        for state in (fresh, shared):
            self.assertEqual(self.panel('guncelle', '--state', state)[0], 0)
            self.assert_modes((usage.db_path(state), 0o600))
        self.assert_modes((fresh.parent, 0o700), (fresh, 0o700), (shared, 0o755))

    def test_store_symlink_target_mode_is_left_alone(self):
        target = self.root / 'arac'
        target.write_text('#!/bin/sh\n', encoding='utf-8')
        os.chmod(target, 0o755)
        self.state.mkdir()
        usage.db_path(self.state).symlink_to(target)
        self.panel('guncelle', '--state', self.state)
        self.assert_modes((target, 0o755))

    def test_ac_creates_a_private_default_state(self):
        with mock.patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)}), \
                mock.patch.object(panel, 'serve', return_value=0) as serve:
            self.assertEqual(panel.main(['ac', '--no-browser']), 0)
        self.assertEqual(Path(serve.call_args.args[0].state), self.default)
        self.assert_modes((self.default.parent, 0o700), (self.default, 0o700))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ServerCase(PanelCase):
    USAGE_MARK = b'"session": "s1"'

    def setUp(self):
        super().setUp()
        write_jsonl(self.proj / 's1.jsonl',
                    {'type': 'user', 'timestamp': TS, 'message': {'role': 'user', 'content': MESSAGE_CANARY}},
                    assistant(1, inp=42, out=18))
        write_jsonl(self.state / 'jev-calls.jsonl', {
            'at': time.time() - 60, 'purpose': 'retrieval', 'mode': 'on', 'latency_ms': 150, 'degraded': True,
            'code': 'rate_limit'})
        self.core = panel.PanelCore(self.state, projects_dir=self.projects)

    def start(self):
        server = panel.PanelServer(0, self.core)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(timeout=10)))
        self.port, self.origin = server.port, f'http://127.0.0.1:{server.port}'
        return server

    def request(self, method, path, body=None, **headers):
        """Yanıt, gövdesiyle; başlık adlarındaki _ yerine - gider."""
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            headers = {name.replace('_', '-'): value for name, value in headers.items()}
            conn.request(method, path, body=body, headers={'Host': f'127.0.0.1:{self.port}', **headers})
            response = conn.getresponse()
            return response, response.read()
        finally:
            conn.close()

    def assert_owner_gets_in(self, server):
        response, _ = self.request('GET', '/api/durum', Authorization='Bearer ' + server.token)
        self.assertEqual(response.status, 200)


class ServerSecurityTest(ServerCase):
    """Tarayıcı çerezleri porta göre ayırmaz: 127.0.0.1 üzerindeki her port aynı çerezi alır. Bu yüzden oturum
    çerezi yalnız sunucunun rastgele yolunda geçerlidir; `http.cookiejar` tarayıcının bu davranışını temsil eder."""

    def test_server_auth_security_headers_and_endpoints(self):
        server = self.start()
        for path in ('/', '/api/durum', '/api/usage', '/api/jev', '/api/oturum?id=s1'):
            self.assertEqual(self.request('GET', path)[0].status, 401, path)
        for headers in ({'Host': 'evil.example:80'}, {'Origin': 'http://evil.example'},
                        {'Sec_Fetch_Site': 'cross-site'}):
            self.assertEqual(self.request('GET', '/', **headers)[0].status, 403, headers)

        # Tek kullanımlık giriş bağlantısı
        login = '/?token=' + server.new_launch_token()
        response, _ = self.request('GET', login)
        app = server.app_path
        self.assertEqual((response.status, response.getheader('Location')), (303, app))
        for part in ('HttpOnly', 'SameSite=Strict', 'Path=' + app):
            self.assertIn(part, response.getheader('Set-Cookie'))
        cookie = response.getheader('Set-Cookie').split(';')[0]
        self.assertEqual(self.request('GET', login)[0].status, 401)

        response, page = self.request('GET', app, Cookie=cookie)
        self.assertEqual(response.status, 200)
        self.assertIn("script-src 'self'", response.getheader('Content-Security-Policy'))
        self.assertEqual((response.getheader('X-Content-Type-Options'), response.getheader('X-Frame-Options')),
                         ('nosniff', 'DENY'))
        csrf = re.search(rb'name="panel-csrf" content="([^"]+)"', page).group(1).decode()
        for path in ('/panel.css', '/panel.js'):
            response, body = self.request('GET', path)
            self.assertEqual((response.status, bool(body)), (200, True), path)

        answers = {}
        for path in ('api/usage?gun=0', 'api/jev', 'api/oturum?id=s1'):
            response, raw = self.request('GET', app + path, Cookie=cookie)
            self.assertEqual(response.status, 200, path)
            self.assertNotIn(MESSAGE_CANARY.encode(), raw)
            answers[path] = json.loads(raw)
        total, calls = answers['api/usage?gun=0']['toplam'], answers['api/jev']
        self.assertEqual((total['inp'], total['out']), (42, 18))
        self.assertEqual((calls['cagri'], calls['hata_kodlari']), (1, [{'kod': 'rate_limit', 'adet': 1}]))

        for token, status in (('yanlis', 403), (csrf, 200)):
            response, _ = self.request('POST', app + 'api/etkinlik', b'{}', Cookie=cookie, Origin=self.origin,
                                       Content_Type='application/json', X_Panel_CSRF=token)
            self.assertEqual(response.status, status)

    def browser(self):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect())

        def visit(url):
            try:
                with opener.open(url, timeout=20) as response:
                    return response.status, response.headers, response.read()
            except urllib.error.HTTPError as error:
                return error.code, error.headers, error.read()
        return jar, visit

    def test_other_local_ports_never_receive_the_session_cookie(self):
        server = self.start()
        jar, visit = self.browser()
        status, headers, _ = visit(self.origin + '/?token=' + server.launch_token)
        app = headers['Location']
        self.assertEqual((status, len(jar)), (303, 1))
        self.assertTrue(app.startswith('/') and app != '/', app)
        # Aynı bilgisayarda başka bir porttan yayın yapan bir sunucunun sayfası ve alt istekleri.
        other = socket.socket()
        self.addCleanup(other.close)
        other.bind(('127.0.0.1', 0))
        for path in ('/', '/favicon.ico', '/beacon', '/api/usage', app.rstrip('/'), '/s/'):
            request = urllib.request.Request(f'http://127.0.0.1:{other.getsockname()[1]}{path}')
            jar.add_cookie_header(request)
            self.assertIsNone(request.get_header('Cookie'), path)
        # Panelin kendisi oturumu kendi yolunda tanır ve çalışır.
        for path, mark in (('', b'panel-csrf'), ('api/usage?gun=0&yenile=1', self.USAGE_MARK)):
            status, _, body = visit(self.origin + app + path)
            self.assertEqual(status, 200)
            self.assertIn(mark, body)

    def test_a_copied_cookie_outside_the_app_path_opens_nothing(self):
        server = self.start()
        headers = self.browser()[1](self.origin + '/?token=' + server.launch_token)[1]
        cookie = headers['Set-Cookie'].split(';')[0]
        for path in ('/', '/api/durum', '/api/usage?gun=0', '/api/jev', '/api/oturum?id=s1'):
            response, body = self.request('GET', path, Cookie=cookie)
            self.assertEqual(response.status, 401, path)
            self.assertNotIn(b'panel-csrf', body)
            self.assertNotIn(self.USAGE_MARK, body)
        response, _ = self.request('POST', '/api/kapat', b'{}', Cookie=cookie, Origin=self.origin,
                                   Content_Type='application/json')
        self.assertEqual(response.status, 401)
        self.assertTrue(panel.alive({'port': server.port, 'token': server.token}))

    def test_loopback_start_never_requires_reverse_dns(self):
        with mock.patch('socket.getfqdn', side_effect=AssertionError('unnecessary reverse DNS')):
            with panel.PanelServer(0, self.core) as server:
                self.assertEqual(server.server_name, '127.0.0.1')
                self.assertEqual(server.server_port, server.socket.getsockname()[1])

    def test_a_port_in_use_is_never_shared(self):
        # Windows'ta SO_REUSEADDR, dinlenen bir portu ikinci bir sunucuya da açardı (#2829).
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            with self.assertRaises(panel.PanelError):
                panel.bind(self.core, other.getsockname()[1]).server_close()


class SlowClientTest(ServerCase):
    """Boşta ya da yarım bağlantılar sunucuyu tutmaz."""

    def setUp(self):
        super().setUp()
        # Paketin kendi varsayılanı bir zaman aşımıdır; testi hızlandırmak için yalnız kısaltılır.
        shipped = panel.PanelHandler.timeout
        self.assertTrue(isinstance(shipped, (int, float)) and 0 < shipped <= 30, shipped)
        self.enterContext(mock.patch.object(panel.PanelHandler, 'timeout', 1))

    def connect(self, payload=''):
        sock = socket.create_connection(('127.0.0.1', self.port), timeout=20)
        self.addCleanup(sock.close)
        sock.sendall(payload.encode())
        return sock

    def closed_by_server(self, sock):
        sock.settimeout(15)
        try:
            while sock.recv(4096):
                pass
        except TimeoutError:
            return False
        except OSError:
            pass
        return True

    def test_idle_connections_are_dropped_and_those_beyond_the_cap_turned_away_at_once(self):
        server = self.start()
        held = [self.connect('GET /api/durum HTTP/1.1\r\nHost: 127.0.0.1\r\n'),
                self.connect(f'POST /api/kapat HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                             'Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{"a"')]
        held += [self.connect() for _ in range(panel.MAX_CONNECTIONS - len(held))]
        extra = self.connect()
        started = time.monotonic()
        self.assertTrue(self.closed_by_server(extra))
        self.assertLess(time.monotonic() - started, 0.9)  # zaman aşımından önce, sıra beklemeden
        for index, sock in enumerate(held):
            self.assertTrue(self.closed_by_server(sock), index)
        self.assert_owner_gets_in(server)

    def test_a_reset_connection_is_not_reported_as_a_server_error(self):
        server = self.start()
        finished, shutdown_request = threading.Semaphore(0), server.shutdown_request

        def finish(sock):
            shutdown_request(sock)
            finished.release()

        with mock.patch.object(server, 'handle_error') as handle_error, \
                mock.patch.object(server, 'shutdown_request', finish):
            sock = self.connect('GET /api/durum HTTP/1.1\r\n')
            # Winsock linger iki short, POSIX iki int kullanır.
            linger = struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            sock.close()
            self.assert_owner_gets_in(server)
            for _ in range(2):  # iki bağlantı da bitsin; hata bitişten önce bildirilirdi
                self.assertTrue(finished.acquire(timeout=20))
        handle_error.assert_not_called()


if __name__ == '__main__':
    unittest.main()
