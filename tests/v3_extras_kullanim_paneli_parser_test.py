import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest import mock

from v3_extras_kullanim_paneli_test import PACK, PanelCase, assistant, write_jsonl, TS, panel, usage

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
        core = panel.PanelCore(self.state, projects_dir=self.projects)
        out = core.usage_summary({'gun': ['0'], 'yenile': ['1'], 'saat': ['²']})
        self.assertGreaterEqual(out['toplam']['istek'], 2 * len(HOSTILE))
        self.assertIsNone(core.jev_summary({'saat': ['²']})['suzgec']['saat'])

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
                self.assertEqual(self.stored(state), (['a-good.jsonl', 'c-later.jsonl'], ['m1:r1', 'm3:r3']))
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
            write_jsonl(Path(os.fsdecode(folder + b'/sess\xfe.jsonl')), assistant(2))
            write_jsonl(Path(os.fsdecode(folder + b'/sess\xfe/subagents/agent-\xfd.jsonl')), assistant(1))
        except (OSError, UnicodeError, TypeError, ValueError):
            self.skipTest('dosya sistemi UTF-8 olmayan adı kabul etmiyor')
        write_jsonl(self.proj / 'z-later.jsonl', assistant(3))
        for updated in (3, 0):  # ikinci taramada değişmeyen dosya yeniden yazılmaz
            result = self.ingest()
            self.assertEqual((result['durum'], result.get('hatali', 0), result['guncellenen']), ('tamam', 0, updated))
        self.assertEqual((self.stored()[1], self.summary()['toplam']['istek']), (['m1:r1', 'm2:r2', 'm3:r3'], 3))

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
        # A subprocess bounds the wait if discovery follows the pipe.
        result = self.command(self.state, '--projects-dir', self.projects, script=PACK / 'usage.py', process=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.stored()[1], ['m3:r3'])

def _recent(minutes):
    when = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return when.strftime('%Y-%m-%dT%H:%M:%S.000Z')

class _WindowsLikeDatetime(datetime):
    """Windows'ta localtime_s 1970 öncesini OverflowError değil OSError (EINVAL) ile reddeder."""

    def astimezone(self, tz=None):
        if self.year < 1970:
            raise OSError(22, 'Invalid argument')
        return super().astimezone(tz)

class OutOfRangeTimestampTest(PanelCase):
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
                self.assertNotIn((bad,), stamps)
                self.assertEqual(self.stored(state)[0], ['a-good.jsonl', 'b-hostile.jsonl', 'c-later.jsonl'])
                # A previous version may have stored the bad timestamp before the transcript expired.
                self.store_startup(state, bad)
                (self.proj / 'b-hostile.jsonl').unlink()
                self.assert_default_views(state)

    def store_startup(self, state, bad):
        with contextlib.closing(sqlite3.connect(usage.db_path(state))) as con, con:
            con.execute("UPDATE startup SET ts=? WHERE session='b-hostile'", (bad,))
            self.assertEqual(con.total_changes, 1)

    def test_windows_style_oserror_from_timestamp_is_contained(self):
        bad = '1969-07-20T20:17:40Z'
        self.write_transcripts(bad)
        with mock.patch.object(usage, 'datetime', _WindowsLikeDatetime):
            result = self.ingest()
            self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
            self.assertEqual(self.stored()[1], ['m1:r1', 'm2:r2', 'm3:r3', 'm4:r4'])
            self.store_startup(self.state, bad)
            self.assert_default_views(self.state)

if __name__ == "__main__":
    unittest.main()
