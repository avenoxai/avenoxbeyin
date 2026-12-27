"""Synthetic transcripts and isolated folders shared by the usage panel tests."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import jev
import panel
import usage

NOW = datetime(2026, 11, 30, 15, tzinfo=timezone.utc).timestamp()


def reply(key, inp=100, out=10, *, ts='2026-11-30T10:00:05Z', model='claude-x',
          short=0, long=0, read=0, **fields):
    counts = {'input_tokens': inp, 'output_tokens': out, 'cache_read_input_tokens': read,
              'cache_creation_input_tokens': short + long,
              'cache_creation': {'ephemeral_5m_input_tokens': short, 'ephemeral_1h_input_tokens': long}}
    message = {'id': f'm{key}', 'model': model, 'usage': counts, **fields}
    return {'type': 'assistant', 'timestamp': ts, 'requestId': f'r{key}', 'message': message}


def transcript(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as stream:
        for row in rows:
            print(row if isinstance(row, str) else json.dumps(row), file=stream)
    return path


class PanelCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / 'state'
        self.projects = self.root / 'projects'
        self.home = self.root / 'home'
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                                     APPDATA=str(self.home / 'AppData'), BEYIN_JEV_DISABLE=''))

    def ingest(self):
        return usage.ingest(self.state, projects_dir=self.projects)

    def summary(self, days=30, **filters):
        return usage.summary(self.state, days=days, projects_dir=self.projects, now=NOW, **filters)

    @contextmanager
    def database(self):
        with closing(sqlite3.connect(usage.db_path(self.state))) as db, db:
            yield db

    def cli(self, *args, script=PACK / 'panel.py', cwd=None, env=None, flags=('-I',), code=0):
        result = subprocess.run([sys.executable, *flags, script, *args], cwd=cwd or self.root,
                                env=env or inherited_env(), capture_output=True, timeout=60)
        self.assertEqual(result.returncode, code, result.stderr)
        return result


class ServerCase(PanelCase):
    def setUp(self):
        super().setUp()
        transcript(self.projects / '-tmp-demo/s1.jsonl',
                   {'type': 'user', 'timestamp': '2026-11-30T10:00:00Z',
                    'message': {'role': 'user', 'content': 'GIZLI_SUNUCU_CANARY_7744'}},
                   reply(1, 42, 18, read=10))
        self.core = panel.PanelCore(self.state, projects_dir=self.projects)

    def start(self):
        server = panel.PanelServer(0, self.core)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, timeout=10)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def request(self, server, path, status=200, headers=None, body=None):
        with closing(http.client.HTTPConnection('127.0.0.1', server.port, timeout=20)) as conn:
            conn.request('GET' if body is None else 'POST', path, body=body, headers=headers or {})
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            return response, response.read()
