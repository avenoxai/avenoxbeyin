"""Bad records must not cost the user neighboring requests or later files."""
from contextlib import suppress
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from v3_kullanim_paneli_helpers import PanelCase, panel, reply, transcript, usage

DEEP = '[' * 200000 + ']' * 200000


def user(part):
    return {'type': 'user', 'message': {'content': [part]}}


def tool_result(key, content='x'):
    return user({'type': 'tool_result', 'tool_use_id': key, 'content': content})


def tool_pair(key, name):
    use = {'type': 'tool_use', 'id': key, 'name': name}
    return [{'type': 'assistant', 'message': {'content': [use]}}, tool_result(key)]


def attachment(data, **fields):
    return {'type': 'attachment', 'attachment': data, **fields}


DEEP_USER = '{"type":"user","toolUseResult":' + DEEP + '}'
BAD_MODEL = reply('x', model=['m'])
BAD_LINES = {
    'deep_nesting': [DEEP_USER],
    'inf_tokens': [reply('x', float('inf'))],
    'tokens_str': [reply('x', 'abc')],
    'tokens_superscript': [reply('x', '²')],
    'tokens_huge': [reply('x', 10 ** 20)],
    'cache_list': [reply('x', usage={'cache_creation': [1]})],
    'tool_use_id_list': [tool_result(['a'])],
    'tool_name_dict': tool_pair('tx', {'x': 1}),
    'text_int': [user({'type': 'text', 'text': 5})],
    'tool_text_int': [tool_result('q', [{'type': 'text', 'text': 7}])],
    'ts_out_of_range': [reply('x', ts='9999-12-31T23:59:59-12:00')],
    'msg_id_int': [reply('x', id=5)],
    'ts_dict': [reply('x', ts={'a': 1})],
    'model_list': [BAD_MODEL],
    'instr_int': [attachment({'type': 'instructions', 'files': [{'content': 5}]})],
    'hookname_dict': [attachment({'type': 'hook_additional_context', 'hookName': {'a': 1}, 'content': 'x'})],
    'attachment_list': [attachment([1, 2])],
    'surrogate_model': [reply('x', model='claude\ud800')],
    'surrogate_timestamp': [reply('x', ts='2026-12-10T10:00:00Z\udfff')],
    'surrogate_request_id': [reply('\ud800', id='m\udc00')],
    'surrogate_uuid_key': [{'type': 'assistant', 'uuid': 'u\ud800', 'message': {'model': 'm', 'usage': {}}}],
    'surrogate_hookname': [attachment({'type': 'hook_additional_context', 'hookName': 'a\ud800'}, uuid='h\ud800')],
    'surrogate_tool_use_id': tool_pair('t\ud800', 'Bash\udfff'),
}


class HostileTranscriptTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.proj = self.projects / 'proj'
        self.sub = self.proj / 'sess/subagents'
        self.core = panel.PanelCore(self.state, projects_dir=self.projects)

    def stored(self, files, keys):
        with self.database() as db:
            self.assertCountEqual((Path(p).name for p, in db.execute('SELECT path FROM files')), files)
            self.assertCountEqual((k for k, in db.execute('SELECT key FROM requests')), keys)

    def sandwich(self, *rows):
        transcript(self.proj / 'a.jsonl', reply(1))
        transcript(self.proj / 'b.jsonl', *rows)
        transcript(self.proj / 'c.jsonl', reply(3))

    def test_each_hostile_line_is_skipped_and_later_files_are_ingested(self):
        for name, rows in BAD_LINES.items():
            with self.subTest(name):
                self.state = self.root / name
                self.sandwich(reply(2), *rows, reply(4))
                self.assertEqual(self.ingest()['durum'], 'tamam')
                with self.database() as db:
                    files = [Path(p).name for p, in db.execute('SELECT path FROM files')]
                    self.assertCountEqual(files, ['a.jsonl', 'b.jsonl', 'c.jsonl'])
                    keys = {k for k, in db.execute('SELECT key FROM requests')}
                    self.assertTrue({'m1:r1', 'm2:r2', 'm3:r3', 'm4:r4'} <= keys)
                self.assertGreaterEqual(self.summary(days=0)['toplam']['istek'], 4)

    def test_usage_endpoint_survives_hostile_transcript(self):
        self.sandwich(reply(2), DEEP_USER, BAD_MODEL)
        out = self.core.usage_summary({'gun': ['0'], 'yenile': ['1']})
        self.assertEqual(out['toplam']['istek'], 3)
        self.stored(['a.jsonl', 'b.jsonl', 'c.jsonl'], ['m1:r1', 'm2:r2', 'm3:r3'])

    def test_bad_hour_is_ignored(self):
        for hour in ('²', '25', 'x', '', '1' * 5000):
            for view in (self.core.usage_summary, self.core.jev_summary):
                with self.subTest(hour=hour[:5], view=view.__name__):
                    self.assertIsNone(view({'saat': [hour]})['suzgec']['saat'])

    def test_read_and_write_failures_skip_only_one_file_and_allow_retry(self):
        self.sandwich(reply(2))
        parse = usage.parse_file

        def flaky(path, agent):
            data = parse(path, agent)
            if path.name == 'b.jsonl':
                if stage == 'read':
                    raise RuntimeError('unreadable')
                data['requests']['m2:r2'][0] = object()  # SQLite cannot bind this value
            return data

        for stage in ('read', 'write'):
            with self.subTest(stage):
                self.state = self.root / stage
                with patch.object(usage, 'parse_file', flaky):
                    result = self.ingest()
                self.assertEqual((result['durum'], result['hatali']), ('tamam', 1))
                self.stored(['a.jsonl', 'c.jsonl'], ['m1:r1', 'm3:r3'])
                self.assertEqual(self.ingest().get('hatali', 0), 0)
                self.stored(['a.jsonl', 'b.jsonl', 'c.jsonl'], ['m1:r1', 'm2:r2', 'm3:r3'])

    def test_directory_named_like_a_transcript_is_skipped(self):
        (self.proj / 'a-dir.jsonl').mkdir(parents=True)
        transcript(self.proj / 'c.jsonl', reply(3))
        self.assertEqual(self.ingest()['durum'], 'tamam')
        self.stored(['c.jsonl'], ['m3:r3'])

    def test_bad_subagent_metadata_does_not_break_ingest(self):
        for i, raw in enumerate(('["Explore"]', DEEP, '"Explore\\ud800"'), 1):
            agent = transcript(self.sub / f'agent-{i}.jsonl', reply(i))
            agent.with_suffix('.meta.json').write_text('{"agentType":' + raw + '}', encoding='utf-8')
        transcript(self.proj / 'z.jsonl', reply(4))
        result = self.ingest()
        self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
        with self.database() as db:
            rows = sorted((Path(p).name, t) for p, t in db.execute('SELECT path, agent_type FROM files'))
        self.assertEqual(rows, [('agent-1.jsonl', 'bilinmeyen'), ('agent-2.jsonl', 'bilinmeyen'),
                                ('agent-3.jsonl', 'Explore\\ud800'), ('z.jsonl', None)])
        self.assertEqual(self.summary()['toplam']['istek'], 4)

    def workflow(self, session, *indices):
        run = self.proj / session / 'subagents/workflows/wf_1'
        for i in indices:
            agent = transcript(run / f'agent-{i}.jsonl', reply(i))
            agent.with_suffix('.meta.json').write_text('{"agentType":"workflow-subagent"}', encoding='utf-8')
        return run

    def test_workflow_agents_are_counted_in_their_session(self):
        transcript(self.proj / 'sess.jsonl', reply(1))
        transcript(self.sub / 'agent-2.jsonl', reply(2))
        run = self.workflow('sess', 3, 4)
        transcript(run / 'journal.jsonl', reply(5))
        self.assertEqual(self.ingest()['taranan'], 4)
        stats = self.summary()
        self.assertEqual((stats['toplam']['istek'], stats['toplam']['toplam']), (4, 440))
        self.assertEqual({a['ajan']: a['istek'] for a in stats['ajan']},
                         {'ana oturum': 1, 'bilinmeyen': 1, 'workflow-subagent': 2})
        self.assertEqual([(o['session'], o['ajan_toplam']) for o in stats['oturumlar']], [('sess', 330)])
        self.assertEqual(len(usage.session_detail(self.state, 'sess')['ajanlar']), 3)

    def test_workflow_folder_linked_from_another_session_is_counted_once(self):
        for i, session in enumerate(('a-first', 'b-resumed'), 1):
            transcript(self.proj / f'{session}.jsonl', reply(i, ts=f'2026-11-30T10:00:0{i}Z'))
        run = self.workflow('a-first', 3)
        linked = self.proj / 'b-resumed/subagents/workflows'
        linked.mkdir(parents=True)
        try:
            (linked / run.name).symlink_to(run.resolve(), target_is_directory=True)
        except OSError:
            self.skipTest('sembolik bağ izni yok')
        self.ingest()
        stats = self.summary()
        self.assertEqual(stats['toplam']['istek'], 3)
        self.assertEqual({o['session']: o['istek'] for o in stats['oturumlar']}, {'a-first': 2, 'b-resumed': 1})

    def test_non_utf8_file_and_folder_names_are_counted(self):
        self.projects.mkdir()
        folder = os.fsencode(self.projects) + b'/-proj\xff'
        try:
            os.mkdir(folder)
            with open(folder + b'/sess\xfe.jsonl', 'wb') as stream:
                stream.write(json.dumps(reply(2)).encode())
        except (OSError, UnicodeError, TypeError, ValueError):
            self.skipTest('dosya sistemi UTF-8 olmayan adı kabul etmiyor')
        transcript(self.proj / 'z.jsonl', reply(3))
        for _ in range(2):
            result = self.ingest()
            self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
        with self.database() as db:
            self.assertCountEqual((k for k, in db.execute('SELECT key FROM requests')), ['m2:r2', 'm3:r3'])
        self.assertEqual(result['guncellenen'], 0)
        self.assertEqual(self.summary()['toplam']['istek'], 2)

    def test_surrogateescape_names_from_discovery_are_stored(self):
        transcript(self.proj / 'a.jsonl', reply(1))
        transcript(self.sub / 'agent-x.jsonl', reply(2))
        transcript(self.proj / 'z.jsonl', reply(3))
        discover = usage._discover

        def odd_names(root):
            for path, session, project, agent_id, agent_type in discover(root):
                yield (path, session + '\udcff', project + '\udcfe',
                       None if agent_id is None else agent_id + '\udcfd', agent_type)

        with patch.object(usage, '_discover', odd_names):
            result = self.ingest()
        self.assertEqual((result['durum'], result.get('hatali', 0)), ('tamam', 0))
        self.assertEqual(self.summary()['toplam']['istek'], 3)
        self.stored(['a.jsonl', 'agent-x.jsonl', 'z.jsonl'], ['m1:r1', 'm2:r2', 'm3:r3'])

    def test_transcript_without_timestamps_can_be_ingested_again(self):
        row = reply(1)
        del row['timestamp']
        path = transcript(self.proj / 'sess.jsonl', row)
        self.assertEqual(self.ingest()['durum'], 'tamam')
        transcript(path, row, dict(row, requestId='r2'))
        result = self.ingest()
        self.assertEqual((result['durum'], result['guncellenen'], result.get('hatali', 0)), ('tamam', 1, 0))
        self.stored(['sess.jsonl'], ['m1:r1', 'm1:r2'])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'FIFO yalnız POSIX sistemlerde var')
    def test_fifo_named_like_a_transcript_does_not_hang_ingest(self):
        transcript(self.proj / 'c.jsonl', reply(3))
        pipe = self.proj / 'a-pipe.jsonl'
        os.mkfifo(pipe)
        result = {}
        worker = threading.Thread(target=lambda: result.update(self.ingest()), daemon=True)
        worker.start()
        worker.join(60)
        if worker.is_alive():
            with suppress(OSError):
                os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(30)
            self.fail('ingest bir FIFO üzerinde bekledi')
        self.assertEqual(result['durum'], 'tamam')
        self.stored(['c.jsonl'], ['m3:r3'])

    def test_bad_local_time_in_transcript_and_old_store(self):
        class WindowsTime(datetime):
            def astimezone(self, tz=None):
                if self.year < 1970:
                    raise OSError(22, 'Invalid argument')
                return super().astimezone(tz)

        now = datetime.now(timezone.utc).isoformat()
        cases = ('0001-01-01T00:00:00+01:00', '9999-12-31T23:59:59-14:00', '1969-07-20T20:17:40Z')
        for i, bad in enumerate(cases):
            clock = WindowsTime if bad.startswith('1969') else datetime
            with self.subTest(bad), patch.object(usage, 'datetime', clock):
                self.state = self.root / str(i)
                transcript(self.proj / 'a.jsonl', reply(1, ts=now))
                middle = transcript(self.proj / 'b.jsonl', reply(2, ts=bad), reply(4, ts=now))
                transcript(self.proj / 'c.jsonl', reply(3, ts=now))
                self.assertEqual(self.ingest().get('hatali', 0), 0)
                self.stored(['a.jsonl', 'b.jsonl', 'c.jsonl'], ['m1:r1', 'm2:r2', 'm3:r3', 'm4:r4'])
                self.check_views(now)
                with self.database() as db:
                    stamps = db.execute('SELECT ts FROM startup UNION SELECT ts FROM requests '
                                        'UNION SELECT first_ts FROM sessions UNION SELECT last_ts FROM sessions')
                    self.assertNotIn((bad,), stamps)
                    db.execute("UPDATE startup SET ts=? WHERE session='b'", (bad,))
                    self.assertEqual(db.total_changes, 1)
                middle.unlink()
                self.check_views(now)

    def check_views(self, now):
        core = panel.PanelCore(self.state, projects_dir=self.projects)
        out = core.usage_summary({})
        self.assertEqual(out['toplam']['istek'], 3)
        self.assertEqual(out['acilis']['oturum'], 2)
        self.assertEqual(usage.summary(self.state)['toplam']['istek'], 3)
        usage.summary(self.state, day=now[:10])
        usage.summary(self.state, hour=3)


if __name__ == '__main__':
    unittest.main()
