"""extras/kullanim-paneli: bozuk ya da düşmanca transkript satırı paneli ve sonraki dosyaları düşürmesin."""
import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import panel  # noqa: E402
import usage  # noqa: E402

TS = '2026-12-10T10:00:00Z'


def _assistant(i, **message):
    body = {'id': f'm{i}', 'model': 'claude-x', 'usage': {'input_tokens': 100, 'output_tokens': 10}}
    body.update(message)
    return json.dumps({'type': 'assistant', 'timestamp': f'2026-12-10T10:00:0{i}Z', 'requestId': f'r{i}',
                       'message': body})


def _line(obj):
    return json.dumps(obj)


# Her biri tek başına eski ayrıştırıcıyı ya da SQLite bağlamasını patlatan satırlar.
HOSTILE = {
    'deep_nesting': '{"type":"user","timestamp":"%s","toolUseResult":%s%s}' % (TS, '[' * 200000, ']' * 200000),
    'inf_tokens': ('{"type":"assistant","timestamp":"%s","message":{"model":"m","id":"a",'
                   '"usage":{"input_tokens":Infinity}}}' % TS),
    'tool_use_id_list': _line({'type': 'user', 'timestamp': TS, 'message': {
        'content': [{'type': 'tool_result', 'tool_use_id': ['a'], 'content': 'x'}]}}),
    'tool_name_dict': _line({'type': 'assistant', 'timestamp': TS, 'message': {
        'content': [{'type': 'tool_use', 'id': 'tx', 'name': {'x': 1}}]}}) + '\n' + _line(
        {'type': 'user', 'timestamp': TS, 'message': {
            'content': [{'type': 'tool_result', 'tool_use_id': 'tx', 'content': 'x'}]}}),
    'text_int': _line({'type': 'user', 'timestamp': TS, 'message': {'content': [{'type': 'text', 'text': 5}]}}),
    'tool_text_int': _line({'type': 'user', 'timestamp': TS, 'message': {
        'content': [{'type': 'tool_result', 'tool_use_id': 'q', 'content': [{'type': 'text', 'text': 7}]}]}}),
    'tokens_str': _line({'type': 'assistant', 'timestamp': TS, 'message': {
        'model': 'm', 'id': 'a', 'usage': {'input_tokens': 'abc'}}}),
    'tokens_superscript': _line({'type': 'assistant', 'timestamp': TS, 'message': {
        'model': 'm', 'id': 'a', 'usage': {'input_tokens': '\u00b2'}}}),
    'ts_out_of_range': _line({'type': 'assistant', 'timestamp': '9999-12-31T23:59:59-12:00', 'message': {
        'model': 'm', 'id': 'a', 'usage': {}}}),
    'tokens_huge': _line({'type': 'assistant', 'timestamp': TS, 'message': {
        'model': 'm', 'id': 'a', 'usage': {'input_tokens': 10 ** 20}}}),
    'cache_list': _line({'type': 'assistant', 'timestamp': TS, 'message': {
        'model': 'm', 'id': 'a', 'usage': {'cache_creation': [1]}}}),
    'msg_id_int': _line({'type': 'assistant', 'timestamp': TS, 'message': {'model': 'm', 'id': 5, 'usage': {}}}),
    'ts_dict': _line({'type': 'assistant', 'timestamp': {'a': 1}, 'message': {'model': 'm', 'id': 'a', 'usage': {}}}),
    'model_list': _line({'type': 'assistant', 'timestamp': TS, 'message': {'model': ['m'], 'id': 'a', 'usage': {}}}),
    'instr_int': _line({'type': 'attachment', 'timestamp': TS, 'attachment': {
        'type': 'instructions', 'files': [{'content': 5}]}}),
    'hookname_dict': _line({'type': 'attachment', 'timestamp': TS, 'attachment': {
        'type': 'hook_additional_context', 'hookName': {'a': 1}, 'content': 'x'}}),
    'attachment_list': _line({'type': 'attachment', 'timestamp': TS, 'attachment': [1, 2]}),
    # Tek başına vekil (surrogate) kaçışı geçerli JSON'dur ama UTF-8'e çevrilemez; SQLite bağlaması patlar.
    'surrogate_model': _line({'type': 'assistant', 'timestamp': TS, 'requestId': 'rx', 'message': {
        'id': 'mx', 'model': 'claude\ud800', 'usage': {'input_tokens': 1}}}),
    'surrogate_timestamp': _line({'type': 'assistant', 'timestamp': TS + '\udfff', 'requestId': 'rx',
                                  'message': {'id': 'mx', 'model': 'm', 'usage': {'input_tokens': 1}}}),
    'surrogate_request_id': _line({'type': 'assistant', 'timestamp': TS, 'requestId': 'r\ud800', 'message': {
        'id': 'm\udc00', 'model': 'm', 'usage': {'input_tokens': 1}}}),
    'surrogate_uuid_key': _line({'type': 'assistant', 'timestamp': TS, 'uuid': 'u\ud800', 'message': {
        'model': 'm', 'usage': {'input_tokens': 1}}}),
    'surrogate_hookname': _line({'type': 'attachment', 'timestamp': TS, 'uuid': 'h\ud800', 'attachment': {
        'type': 'hook_additional_context', 'hookName': 'SessionStart\ud800', 'content': 'x'}}),
    'surrogate_tool_use_id': _line({'type': 'assistant', 'timestamp': TS, 'message': {
        'content': [{'type': 'tool_use', 'id': 't\ud800', 'name': 'Bash\udfff'}]}}) + '\n' + _line(
        {'type': 'user', 'timestamp': TS, 'message': {
            'content': [{'type': 'tool_result', 'tool_use_id': 't\ud800', 'content': 'x'}]}}),
}


class HostileTranscriptTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.projects = self.tmp / 'projects'
        self.proj = self.projects / '-proj'
        self.proj.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _stored(self, state):
        with contextlib.closing(sqlite3.connect(usage.db_path(state))) as con:
            files = sorted(Path(r[0]).name for r in con.execute('SELECT path FROM files'))
            keys = sorted(r[0] for r in con.execute('SELECT key FROM requests'))
        return files, keys

    def test_each_hostile_line_is_skipped_and_later_files_are_ingested(self):
        for name, hostile in HOSTILE.items():
            with self.subTest(name):
                case = self.tmp / name
                proj = case / 'projects' / '-proj'
                proj.mkdir(parents=True)
                (proj / 'a-good.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
                (proj / 'b-hostile.jsonl').write_text(
                    _assistant(2) + '\n' + hostile + '\n' + _assistant(4) + '\n', encoding='utf-8')
                (proj / 'c-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
                state = case / 'state'
                result = usage.ingest(state, projects_dir=case / 'projects')
                self.assertEqual(result['durum'], 'tamam')
                files, keys = self._stored(state)
                self.assertEqual(files, ['a-good.jsonl', 'b-hostile.jsonl', 'c-later.jsonl'])
                # Düşmanca satırın komşusu olan iyi satırlar kaybolmaz.
                for key in ('m1:r1', 'm2:r2', 'm3:r3', 'm4:r4'):
                    self.assertIn(key, keys)
                # Özet sorguları da ambardaki değerlerle çalışır.
                stats = usage.summary(state, days=0, projects_dir=case / 'projects')
                self.assertGreaterEqual(stats['toplam']['istek'], 4)

    def test_usage_endpoint_survives_hostile_transcript(self):
        (self.proj / 'a-good.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
        (self.proj / 'b-hostile.jsonl').write_text(
            _assistant(2) + '\n' + HOSTILE['deep_nesting'] + '\n' + HOSTILE['model_list'] + '\n', encoding='utf-8')
        (self.proj / 'c-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        core = panel.PanelCore(self.tmp / 'state', projects_dir=self.projects)
        out = core.usage_summary({'gun': ['0'], 'yenile': ['1']})
        self.assertEqual(out['toplam']['istek'], 3)
        files, _ = self._stored(self.tmp / 'state')
        self.assertIn('c-later.jsonl', files)

    def test_non_ascii_digit_hour_is_ignored_like_any_bad_hour(self):
        # '²' str.isdigit() içinde rakamdır ama int() onu okuyamaz; panel 500 yerine süzgeci bırakır.
        core = panel.PanelCore(self.tmp / 'state', projects_dir=self.projects)
        for hour in ('²', '25', 'x', '', '1' * 5000):
            with self.subTest(hour=hour[:5]):
                self.assertIsNone(core.usage_summary({'saat': [hour]})['suzgec']['saat'])
                self.assertIsNone(core.jev_summary({'saat': [hour]})['suzgec']['saat'])

    def test_one_unreadable_file_does_not_block_the_rest(self):
        (self.proj / 'a-good.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
        (self.proj / 'b-bad.jsonl').write_text(_assistant(2) + '\n', encoding='utf-8')
        (self.proj / 'c-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        real = usage.parse_file

        def flaky(path, *args):
            if Path(path).name == 'b-bad.jsonl':
                raise RuntimeError('beklenmeyen bozukluk')
            return real(path, *args)

        with mock.patch.object(usage, 'parse_file', flaky):
            result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual(result['durum'], 'tamam')
        self.assertEqual(result.get('hatali'), 1)
        files, _ = self._stored(self.tmp / 'state')
        self.assertEqual(files, ['a-good.jsonl', 'c-later.jsonl'])
        # Atlanan dosya sonraki taramada yeniden denenir.
        result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual(result.get('hatali', 0), 0)
        files, _ = self._stored(self.tmp / 'state')
        self.assertEqual(files, ['a-good.jsonl', 'b-bad.jsonl', 'c-later.jsonl'])

    def test_directory_named_like_a_transcript_is_skipped(self):
        (self.proj / 'a-dir.jsonl').mkdir()
        (self.proj / 'c-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual(result['durum'], 'tamam')
        files, _ = self._stored(self.tmp / 'state')
        self.assertEqual(files, ['c-later.jsonl'])

    def test_hostile_subagent_meta_does_not_break_ingest(self):
        sub = self.proj / 'sess' / 'subagents'
        sub.mkdir(parents=True)
        (sub / 'agent-x.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
        (sub / 'agent-x.meta.json').write_text('{"agentType":["Explore"]}', encoding='utf-8')
        (sub / 'agent-y.jsonl').write_text(_assistant(2) + '\n', encoding='utf-8')
        (sub / 'agent-y.meta.json').write_text('{"agentType":' + '[' * 200000 + ']' * 200000 + '}',
                                               encoding='utf-8')
        (self.proj / 'z-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual(result['durum'], 'tamam')
        with contextlib.closing(sqlite3.connect(usage.db_path(self.tmp / 'state'))) as con:
            rows = sorted((Path(p).name, t) for p, t in con.execute('SELECT path, agent_type FROM files'))
        self.assertEqual(rows, [('agent-x.jsonl', 'bilinmeyen'), ('agent-y.jsonl', 'bilinmeyen'),
                                ('z-later.jsonl', None)])

    def test_surrogate_in_subagent_meta_does_not_break_ingest(self):
        sub = self.proj / 'sess' / 'subagents'
        sub.mkdir(parents=True)
        (sub / 'agent-x.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
        (sub / 'agent-x.meta.json').write_text('{"agentType":"Explore\\ud800"}', encoding='utf-8')
        (self.proj / 'z-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
        files, keys = self._stored(self.tmp / 'state')
        self.assertEqual(files, ['agent-x.jsonl', 'z-later.jsonl'])
        self.assertEqual(keys, ['m1:r1', 'm3:r3'])
        stats = usage.summary(self.tmp / 'state', days=0, projects_dir=self.projects)
        self.assertEqual(stats['toplam']['istek'], 2)

    def _workflow_agent(self, session, i):
        run = self.proj / session / 'subagents' / 'workflows' / 'wf_1'
        run.mkdir(parents=True, exist_ok=True)
        (run / f'agent-{i}.jsonl').write_text(_assistant(i) + '\n', encoding='utf-8')
        (run / f'agent-{i}.meta.json').write_text('{"agentType":"workflow-subagent"}', encoding='utf-8')
        return run

    def test_workflow_agents_are_counted_in_their_session(self):
        (self.proj / 'sess.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
        sub = self.proj / 'sess' / 'subagents'
        sub.mkdir(parents=True)
        (sub / 'agent-2.jsonl').write_text(_assistant(2) + '\n', encoding='utf-8')
        run = self._workflow_agent('sess', 3)
        self._workflow_agent('sess', 4)
        (run / 'journal.jsonl').write_text(_assistant(5) + '\n', encoding='utf-8')  # ajan dökümü değil
        self.assertEqual(usage.ingest(self.tmp / 'state', projects_dir=self.projects)['taranan'], 4)
        stats = usage.summary(self.tmp / 'state', days=0, projects_dir=self.projects)
        self.assertEqual((stats['toplam']['istek'], stats['toplam']['toplam']), (4, 440))
        self.assertEqual({a['ajan']: a['istek'] for a in stats['ajan']},
                         {'ana oturum': 1, 'bilinmeyen': 1, 'workflow-subagent': 2})
        self.assertEqual([(o['session'], o['ajan_toplam']) for o in stats['oturumlar']], [('sess', 330)])
        self.assertEqual(len(usage.session_detail(self.tmp / 'state', 'sess')['ajanlar']), 3)

    def test_workflow_folder_linked_from_another_session_is_counted_once(self):
        for i, session in enumerate(('a-first', 'b-resumed'), 1):
            (self.proj / f'{session}.jsonl').write_text(_assistant(i) + '\n', encoding='utf-8')
        run = self._workflow_agent('a-first', 3)
        linked = self.proj / 'b-resumed' / 'subagents' / 'workflows'
        linked.mkdir(parents=True)
        try:
            (linked / run.name).symlink_to(run, target_is_directory=True)
        except OSError:
            self.skipTest('sembolik bağ izni yok')
        usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        stats = usage.summary(self.tmp / 'state', days=0, projects_dir=self.projects)
        self.assertEqual(stats['toplam']['istek'], 3)
        self.assertEqual({o['session']: o['istek'] for o in stats['oturumlar']}, {'a-first': 2, 'b-resumed': 1})

    def test_write_error_in_one_file_does_not_block_the_rest(self):
        # Ayrıştırma geçse de ambar yazımında çıkan veri kaynaklı hata yalnız o dosyayı atlatır.
        (self.proj / 'a-good.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
        (self.proj / 'b-bad.jsonl').write_text(_assistant(2) + '\n', encoding='utf-8')
        (self.proj / 'c-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        real = usage.parse_file

        def unbindable(path, *args):
            data = real(path, *args)
            if Path(path).name == 'b-bad.jsonl':
                data['requests'] = {k: (object(),) + tuple(r[1:]) for k, r in data['requests'].items()}
            return data

        with mock.patch.object(usage, 'parse_file', unbindable):
            result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual((result['durum'], result.get('hatali')), ('tamam', 1))
        files, keys = self._stored(self.tmp / 'state')
        self.assertEqual(files, ['a-good.jsonl', 'c-later.jsonl'])
        # Yarım kalan yazım geri alınır: bozuk dosyadan satır kalmaz.
        self.assertEqual(keys, ['m1:r1', 'm3:r3'])
        result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual(result.get('hatali', 0), 0)
        files, _ = self._stored(self.tmp / 'state')
        self.assertEqual(files, ['a-good.jsonl', 'b-bad.jsonl', 'c-later.jsonl'])

    def test_non_utf8_file_and_folder_names_are_counted(self):
        # Linux'ta UTF-8 olmayan ad surrogateescape ile çözülür; macOS ve Windows böyle adı kabul etmez.
        folder = os.fsencode(self.projects) + b'/-proj\xff'
        try:
            os.mkdir(folder)
            fd = os.open(folder + b'/sess\xfe.jsonl', os.O_WRONLY | os.O_CREAT, 0o600)
        except (OSError, UnicodeError, TypeError, ValueError):
            self.skipTest('dosya sistemi UTF-8 olmayan adı kabul etmiyor')
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(_assistant(2) + '\n')
        (self.proj / 'z-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        for _ in range(2):
            result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
            self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
        _, keys = self._stored(self.tmp / 'state')
        self.assertEqual(keys, ['m2:r2', 'm3:r3'])
        # İkinci taramada değişmeyen dosya yeniden yazılmaz.
        self.assertEqual(result['guncellenen'], 0)
        stats = usage.summary(self.tmp / 'state', days=0, projects_dir=self.projects)
        self.assertEqual(stats['toplam']['istek'], 2)

    def test_surrogateescape_names_from_discovery_are_stored(self):
        # Linux'taki UTF-8 olmayan adların taşınabilir benzeri: keşif vekil karakterli ad döndürür.
        (self.proj / 'a-good.jsonl').write_text(_assistant(1) + '\n', encoding='utf-8')
        sub = self.proj / 'sess' / 'subagents'
        sub.mkdir(parents=True)
        (sub / 'agent-x.jsonl').write_text(_assistant(2) + '\n', encoding='utf-8')
        (self.proj / 'z-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        real = usage._discover

        def odd_names(root):
            for path, session, project, agent_id, agent_type in real(root):
                yield (path, session + '\udcff', project + '\udcfe',
                       None if agent_id is None else agent_id + '\udcfd', agent_type)

        with mock.patch.object(usage, '_discover', odd_names):
            result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
            self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
            stats = usage.summary(self.tmp / 'state', days=0, projects_dir=self.projects)
        self.assertEqual(stats['toplam']['istek'], 3)
        files, keys = self._stored(self.tmp / 'state')
        self.assertEqual(files, ['a-good.jsonl', 'agent-x.jsonl', 'z-later.jsonl'])
        self.assertEqual(keys, ['m1:r1', 'm2:r2', 'm3:r3'])

    def test_transcript_without_timestamps_can_be_ingested_again(self):
        no_ts = json.dumps({'type': 'assistant', 'requestId': 'r1', 'message': {
            'id': 'm1', 'model': 'claude-x', 'usage': {'input_tokens': 1}}})
        path = self.proj / 'sess.jsonl'
        path.write_text(no_ts + '\n', encoding='utf-8')
        self.assertEqual(usage.ingest(self.tmp / 'state', projects_dir=self.projects)['durum'], 'tamam')
        with path.open('a', encoding='utf-8') as stream:
            stream.write(no_ts.replace('r1', 'r2') + '\n')
        result = usage.ingest(self.tmp / 'state', projects_dir=self.projects)
        self.assertEqual((result['durum'], result['guncellenen'], result.get('hatali', 0)), ('tamam', 1, 0))
        _, keys = self._stored(self.tmp / 'state')
        self.assertEqual(keys, ['m1:r1', 'm1:r2'])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'FIFO yalnız POSIX sistemlerde var')
    def test_fifo_named_like_a_transcript_does_not_hang_ingest(self):
        fifo = self.proj / 'a-pipe.jsonl'
        os.mkfifo(fifo)
        (self.proj / 'c-later.jsonl').write_text(_assistant(3) + '\n', encoding='utf-8')
        box = {}
        worker = threading.Thread(target=lambda: box.update(
            result=usage.ingest(self.tmp / 'state', projects_dir=self.projects)), daemon=True)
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


def _assistant_at(ts, i):
    return json.dumps({'type': 'assistant', 'timestamp': ts, 'requestId': f'r{i}', 'message': {
        'id': f'm{i}', 'model': 'claude-x', 'usage': {'input_tokens': 100, 'output_tokens': 10}}})


# Sözdizimi geçerli ama yerel saate çevrilince tarih aralığının dışına taşan zaman damgaları.
OUT_OF_RANGE_TS = ('0001-01-01T00:00:00+01:00', '9999-12-31T23:59:59-14:00')


class _WindowsLikeDatetime(datetime):
    """Windows'ta localtime_s 1970 öncesini OverflowError değil OSError (EINVAL) ile reddeder."""

    def astimezone(self, tz=None):
        if self.year < 1970:
            raise OSError(22, 'Invalid argument')
        return super().astimezone(tz)


class OutOfRangeTimestampTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _case(self, name, bad_ts):
        case = self.tmp / name
        proj = case / 'projects' / '-proj'
        proj.mkdir(parents=True)
        (proj / 'a-good.jsonl').write_text(_assistant_at(_recent(30), 1) + '\n', encoding='utf-8')
        # Bozuk damga dosyanın ilk asistan satırında: açılış kaydının damgası olurdu.
        (proj / 'b-hostile.jsonl').write_text(
            _assistant_at(bad_ts, 2) + '\n' + _assistant_at(_recent(20), 4) + '\n', encoding='utf-8')
        (proj / 'c-later.jsonl').write_text(_assistant_at(_recent(10), 3) + '\n', encoding='utf-8')
        return case

    def _assert_default_views(self, case):
        state, projects = case / 'state', case / 'projects'
        core = panel.PanelCore(state, projects_dir=projects)
        out = core.usage_summary({})
        self.assertEqual(out['toplam']['istek'], 3)
        self.assertEqual(out['acilis']['oturum'], 2)
        stats = usage.summary(state, days=30, projects_dir=projects)
        self.assertEqual(stats['toplam']['istek'], 3)
        for kwargs in ({'day': _recent(0)[:10]}, {'days': 30, 'hour': 3}):
            usage.summary(state, projects_dir=projects, **kwargs)

    def test_out_of_range_timestamp_does_not_break_default_view(self):
        for i, bad in enumerate(OUT_OF_RANGE_TS):
            with self.subTest(bad):
                case = self._case(f'c{i}', bad)
                self._assert_default_views(case)
                with contextlib.closing(sqlite3.connect(usage.db_path(case / 'state'))) as con:
                    stored = {r[0] for r in con.execute(
                        'SELECT ts FROM startup UNION SELECT ts FROM requests '
                        'UNION SELECT first_ts FROM sessions UNION SELECT last_ts FROM sessions')}
                    files = sorted(Path(r[0]).name for r in con.execute('SELECT path FROM files'))
                # Kullanılamayan damga ambara hiç yazılmaz; dosya ve iyi satırları sayılır.
                self.assertNotIn(bad, stored)
                self.assertEqual(files, ['a-good.jsonl', 'b-hostile.jsonl', 'c-later.jsonl'])

    def test_out_of_range_timestamp_already_in_store_does_not_break_summary(self):
        # Önceki sürümün ambara yazdığı bozuk açılış damgası, transkript silinse de paneli kilitlemez.
        for i, bad in enumerate(OUT_OF_RANGE_TS):
            with self.subTest(bad):
                case = self._case(f's{i}', bad)
                usage.ingest(case / 'state', projects_dir=case / 'projects')
                with contextlib.closing(sqlite3.connect(usage.db_path(case / 'state'))) as con, con:
                    con.execute("UPDATE startup SET ts=? WHERE session='b-hostile'", (bad,))
                    self.assertEqual(con.total_changes, 1)
                (case / 'projects' / '-proj' / 'b-hostile.jsonl').unlink()
                self._assert_default_views(case)

    def test_windows_style_oserror_from_timestamp_is_contained(self):
        case = self._case('w', '1969-07-20T20:17:40Z')
        with mock.patch.object(usage, 'datetime', _WindowsLikeDatetime):
            result = usage.ingest(case / 'state', projects_dir=case / 'projects')
            self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
            with contextlib.closing(sqlite3.connect(usage.db_path(case / 'state'))) as con, con:
                # Satır bazında atlanır, dosyanın iyi satırları kaybolmaz.
                keys = sorted(r[0] for r in con.execute('SELECT key FROM requests'))
                self.assertEqual(keys, ['m1:r1', 'm2:r2', 'm3:r3', 'm4:r4'])
                con.execute("UPDATE startup SET ts='1969-07-20T20:17:40Z' WHERE session='b-hostile'")
                self.assertEqual(con.total_changes, 1)
            self._assert_default_views(case)


if __name__ == '__main__':
    unittest.main()
