import json
import os
from pathlib import Path
import shutil
import stat
import unittest
from unittest import mock

from v3_extras_kullanim_paneli_test import PanelCase, assistant, write_jsonl, PACK, ROOT, panel, usage

class PanelCwdVaultTest(PanelCase):
    def setUp(self):
        super().setUp()
        self.marker = self.root / 'MARKER'
        write_jsonl(self.proj / 's1.jsonl', assistant(1))

    def plant(self, path):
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

    def test_a_panel_without_a_vault_does_not_load_the_repository_cli(self):
        checkout = self.root / 'depo'
        self.plant(checkout / 'scripts' / 'beyin_v3.py')
        self.assert_runs_no_planted_code(self.install_panel(checkout / 'extras'), checkout,
                                         ('durum',), ('ozet', '--days', '0'), ('guncelle',))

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

if __name__ == "__main__":
    unittest.main()
