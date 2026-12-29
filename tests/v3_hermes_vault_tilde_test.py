"""Expand ~ in BEYIN_VAULT for the Hermes plugin shim."""
from contextlib import chdir
import importlib.util
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env

SCRIPTS = ROOT / 'template/.claude/scripts'
MODULE = SCRIPTS / 'beyin_v3_hermes.py'


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeCtx:
    def __init__(self):
        self.hooks = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)


class HermesVaultTildeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.home = self.root / 'home'
        self.cwd = self.root / 'workdir'
        self.vault = self.home / 'Beyin Vault'
        self.state = self.home / 'state'
        for folder in (self.home, self.cwd, self.vault, self.state):
            folder.mkdir(parents=True)
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state)}), encoding='utf-8'
        )
        scripts_dir = self.vault / '.claude/scripts'
        scripts_dir.mkdir(parents=True)
        shutil.copy2(MODULE, scripts_dir / 'beyin_v3_hermes.py')
        shutil.copy2(SCRIPTS / 'beyin_v3_files.py', scripts_dir / 'beyin_v3_files.py')
        self.env = isolated_env(self.home)
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.hermes = _load(MODULE, 'test_hermes_tilde_module')

    def register(self, vault):
        shim_path = self.root / 'shim_init.py'
        shim_path.write_bytes(self.hermes.plan_plugin(self.root / 'baska', self.state)['.claude/hermes-plugin/__init__.py'])
        ctx = FakeCtx()
        with chdir(self.cwd), patch.dict(os.environ, {'BEYIN_VAULT': vault}):
            _load(shim_path, 'test_hermes_shim').register(ctx)
        self.assertFalse((self.cwd / '~').exists())
        return set(ctx.hooks)

    def test_plugin_shim_expands_tilde_vault(self):
        # Hermes reads its .env file as it is written, so ~ arrives unexpanded.
        self.assertEqual(self.register('~/Beyin Vault'), {'pre_llm_call', 'on_session_finalize'})
        self.assertEqual(self.register(str(self.vault)), {'pre_llm_call', 'on_session_finalize'})
        self.assertTrue((self.state / self.hermes.LOCAL_CONTEXT_FILE).is_file())

    def test_missing_tilde_vault_stays_silent(self):
        self.assertEqual(self.register('~/olmayan-kasa'), set())


if __name__ == '__main__':
    unittest.main()
