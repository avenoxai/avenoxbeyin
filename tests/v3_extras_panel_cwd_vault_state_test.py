"""Only the panel's own vault may be inferred from cwd. The store is private."""
import json
import os
import shutil
import stat
import unittest
from unittest.mock import patch

from v3_kullanim_paneli_helpers import PACK, ROOT, PanelCase, panel, reply, transcript, usage


class VaultCase(PanelCase):
    def setUp(self):
        super().setUp()
        transcript(self.projects / '-tmp-proje/s1.jsonl', reply(1))
        self.default = self.home / '.beyin/kullanim-paneli-state'
        self.foreign = self.root / 'foreign'
        self.marker = self.root / 'MARKER'

    def run_panel(self, *args, cwd=None, folder=PACK, code=0):
        result = self.cli(*args, '--projects-dir', self.projects, '--json', cwd=cwd,
                          script=folder / 'panel.py', code=code)
        return json.loads(result.stdout)

    def vault(self, path, state=None):
        path.mkdir(parents=True)
        (path / 'beyin.py').touch()
        if state:
            (path / '.beyin-runtime.json').write_text(json.dumps({'state': str(state)}), encoding='utf-8')
        return path

    def plant(self, script):
        script.parent.mkdir(parents=True)
        script.write_text(f'from pathlib import Path\nPath({str(self.marker)!r}).touch()\n', encoding='utf-8')


class PanelCwdVaultTest(VaultCase):
    def test_standalone_does_not_load_the_repository_cli(self):
        folder = shutil.copytree(PACK, self.root / 'extras/kullanim-paneli')
        self.plant(self.root / 'scripts/beyin_v3.py')
        self.check_untrusted(folder, self.root)

    def check_untrusted(self, folder, cwd):
        for cmd in ('durum', 'ozet', 'guncelle'):
            with self.subTest(cmd, cwd=cwd):
                self.marker.unlink(missing_ok=True)
                self.run_panel(cmd, cwd=cwd, folder=folder)
                self.assertFalse(self.marker.exists())
                self.assertFalse(self.foreign.exists())

    def test_lookalike_cwd_cannot_supply_code_or_select_state(self):
        cwd = self.vault(self.root / 'shared', self.foreign)
        script = cwd / '.claude/scripts/beyin_v3_cli.py'
        self.plant(script)
        self.check_untrusted(PACK, cwd)
        for args in ((), ('--vault', cwd)):
            result = self.run_panel('durum', '--state', self.state, *args, cwd=cwd)
            self.assertEqual(result['durum'], 'calismiyor')
        self.assertFalse(self.marker.exists())
        script.unlink()
        self.run_panel('guncelle', cwd=cwd)
        self.assertFalse(self.foreign.exists())
        self.assertTrue(usage.db_path(self.default).is_file())

    def test_lookalike_parent_of_the_checkout_is_not_a_vault(self):
        cwd = self.vault(self.root / 'shared', self.foreign)
        self.plant(cwd / '.claude/scripts/beyin_v3_cli.py')
        checkout = cwd / 'repo'
        folder = shutil.copytree(PACK, checkout / 'extras/kullanim-paneli')
        (checkout / 'scripts').mkdir()
        shutil.copy2(ROOT / 'scripts/beyin_v3.py', checkout / 'scripts')
        self.check_untrusted(folder, cwd)

    def test_code_above_the_installed_panel_is_never_loaded(self):
        above = self.root / 'parent'
        vault = self.vault(above / 'kasa')
        folder = shutil.copytree(PACK, vault / 'scripts/kullanim-paneli')
        self.plant(above / 'scripts/beyin_v3.py')
        for cwd in (self.root, above):
            self.check_untrusted(folder, cwd)

    def test_explicit_and_installed_vaults_use_their_own_state(self):
        for layout in ('explicit', 'scripts', 'extras'):
            with self.subTest(layout):
                state = self.root / f'state-{layout}'
                vault = self.vault(self.root / layout, state)
                if layout == 'explicit':
                    self.run_panel('guncelle', '--vault', vault)
                else:
                    folder = shutil.copytree(PACK, vault / layout / 'kullanim-paneli')
                    self.run_panel('guncelle', folder=folder, cwd=vault)
                self.assertTrue(usage.db_path(state).is_file())


@unittest.skipIf(os.name == 'nt', 'POSIX modes')
class PanelStateModesTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o022))

    def mode(self, path, expected):
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), expected, path)

    def test_default_and_explicit_state_modes(self):
        self.run_panel('guncelle')
        self.mode(self.default.parent, 0o700)
        self.mode(self.default, 0o700)
        self.mode(usage.db_path(self.default), 0o600)

        self.default.chmod(0o755)
        usage.db_path(self.default).chmod(0o644)
        self.run_panel('ozet', '--days', '0')
        self.mode(self.default, 0o700)
        self.mode(usage.db_path(self.default), 0o600)

        fresh = self.root / 'new/state'
        self.run_panel('guncelle', '--state', fresh)
        self.mode(fresh.parent, 0o700)
        self.mode(fresh, 0o700)
        self.mode(usage.db_path(fresh), 0o600)

        self.state.mkdir(mode=0o755)
        self.run_panel('guncelle', '--state', self.state)
        self.mode(self.state, 0o755)
        self.mode(usage.db_path(self.state), 0o600)

    def test_store_symlink_target_mode_is_left_alone(self):
        target = self.root / 'arac'
        target.write_text('#!/bin/sh\n', encoding='utf-8')
        target.chmod(0o755)
        self.state.mkdir()
        usage.db_path(self.state).symlink_to(target)
        self.run_panel('guncelle', '--state', self.state, code=1)
        self.mode(target, 0o755)

    def test_ac_creates_a_private_default_state(self):
        with patch.object(panel, 'serve', return_value=0) as serve:
            self.assertEqual(panel.main(['ac', '--no-browser']), 0)
        self.assertEqual(serve.call_args.args[0].state, self.default.resolve())
        self.mode(self.default.parent, 0o700)
        self.mode(self.default, 0o700)


if __name__ == '__main__':
    unittest.main()
