"""Expand ~ in BEYIN_VAULT and vault argument for Hermes register() and plugin shim."""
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

    def test_register_and_plugin_shim_expand_tilde_vault(self):
        shim_bytes = self.hermes.plan_plugin(self.vault, self.state)['.claude/hermes-plugin/__init__.py']
        shim_path = self.root / 'shim_init.py'
        shim_path.write_bytes(shim_bytes)

        with chdir(self.cwd), patch.dict(os.environ, {'BEYIN_VAULT': '~/Beyin Vault'}, clear=False):
            ctx_direct = FakeCtx()
            self.hermes.register(ctx_direct)
            self.assertEqual(set(ctx_direct.hooks), {'pre_llm_call', 'on_session_finalize'})
            self.assertTrue((self.state / self.hermes.LOCAL_CONTEXT_FILE).is_file())

            ctx_arg = FakeCtx()
            self.hermes.register(ctx_arg, vault='~/Beyin Vault')
            self.assertEqual(set(ctx_arg.hooks), {'pre_llm_call', 'on_session_finalize'})

            shim = _load(shim_path, 'test_hermes_shim')
            ctx_shim = FakeCtx()
            shim.register(ctx_shim)
            self.assertEqual(set(ctx_shim.hooks), {'pre_llm_call', 'on_session_finalize'})

        self.assertFalse((self.cwd / '~').exists())

    def test_missing_tilde_vault_stays_silent(self):
        with chdir(self.cwd), patch.dict(os.environ, {'BEYIN_VAULT': '~/olmayan-kasa'}, clear=False):
            ctx = FakeCtx()
            self.hermes.register(ctx)
            self.assertEqual(ctx.hooks, {})
        self.assertFalse((self.cwd / '~').exists())


if __name__ == '__main__':
    unittest.main()
