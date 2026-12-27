"""Synthetic transcripts and an isolated folder for v3_panel_async_state_test."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import jev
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
