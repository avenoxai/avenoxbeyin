"""extras/kullanim-paneli: çalışma dizini kasa kodu kaynağı değildir; ambar yalnız kullanıcıya açıktır."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(Path(__file__).resolve().parent))

from v3_package_helpers import inherited_env  # noqa: E402

TRANSCRIPT = {'type': 'assistant', 'timestamp': '2026-12-10T10:00:00Z', 'requestId': 'r1',
              'message': {'id': 'm1', 'model': 'model-x', 'usage': {'input_tokens': 5, 'output_tokens': 1}}}


def _mode(path):
    return stat.S_IMODE(Path(path).stat().st_mode)


class _PanelCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.projects = self.root / 'projects'
        session = self.projects / '-tmp-proje' / '11111111-2222-3333-4444-555555555555.jsonl'
        session.parent.mkdir(parents=True)
        session.write_text(json.dumps(TRANSCRIPT) + '\n', encoding='utf-8')
        self.marker = self.root / 'MARKER'

    def run_panel(self, panel, *args, cwd):
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONDONTWRITEBYTECODE='1',
                            BROWSER=os.devnull)
        env.pop('CLAUDE_CONFIG_DIR', None)
        return subprocess.run([sys.executable, '-I', str(panel), *args, '--json'], cwd=str(cwd), env=env,
                              capture_output=True, text=True, timeout=120)

    def lookalike_folder(self, runtime_state=None):
        """Kasaya benzeyen, kullanıcının yazmadığı bir klasör (paylaşılan ya da indirilen)."""
        folder = self.root / 'paylasilan'
        script = folder / '.claude' / 'scripts' / 'beyin_v3_cli.py'
        script.parent.mkdir(parents=True)
        (folder / 'beyin.py').write_text('# kasa gibi\n', encoding='utf-8')
        script.write_text(f'from pathlib import Path\nPath({str(self.marker)!r}).write_text("x")\n',
                          encoding='utf-8')
        if runtime_state is not None:
            (folder / '.beyin-runtime.json').write_text(json.dumps({'state': str(runtime_state)}),
                                                        encoding='utf-8')
        return folder


class PanelCwdVaultTest(_PanelCase):
    def test_lookalike_cwd_vault_code_never_runs_without_explicit_vault(self):
        folder = self.lookalike_folder()
        for args in (('durum',), ('ozet', '--days', '0', '--projects-dir', str(self.projects))):
            result = self.run_panel(PACK / 'panel.py', *args, cwd=folder)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(self.marker.exists(), f'{args[0]}: çalışma dizinindeki kasa modülü çalıştı')

    def test_lookalike_cwd_runtime_state_is_not_trusted(self):
        foreign = self.root / 'yabanci-state'
        folder = self.lookalike_folder(runtime_state=foreign)
        (folder / '.claude' / 'scripts' / 'beyin_v3_cli.py').unlink()
        result = self.run_panel(PACK / 'panel.py', 'guncelle', '--projects-dir', str(self.projects), cwd=folder)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(foreign.exists(), 'çalışma dizinindeki .beyin-runtime.json ambarın yerini seçti')
        self.assertTrue((self.home / '.beyin' / 'kullanim-paneli-state' / 'kullanim-paneli.sqlite3').is_file())

    def test_lookalike_parent_of_the_checkout_is_not_a_vault(self):
        foreign = self.root / 'yabanci-state'
        folder = self.lookalike_folder(runtime_state=foreign)
        checkout = folder / 'avenoxbeyin'
        shutil.copytree(PACK, checkout / 'extras' / 'kullanim-paneli',
                        ignore=shutil.ignore_patterns('__pycache__'))
        (checkout / 'scripts').mkdir()
        shutil.copy2(ROOT / 'scripts' / 'beyin_v3.py', checkout / 'scripts' / 'beyin_v3.py')
        panel = checkout / 'extras' / 'kullanim-paneli' / 'panel.py'
        for args in (('durum',), ('ozet', '--days', '0', '--projects-dir', str(self.projects)),
                     ('guncelle', '--projects-dir', str(self.projects))):
            result = self.run_panel(panel, *args, cwd=folder)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(self.marker.exists(), f'{args[0]}: deponun üst klasöründeki kasa modülü çalıştı')
        self.assertFalse(foreign.exists(), 'deponun üst klasöründeki .beyin-runtime.json ambarın yerini seçti')

    def test_code_above_the_installed_panel_is_never_loaded(self):
        above = self.root / 'ust'
        vault = above / 'kasa'
        panel_dir = vault / 'scripts' / 'kullanim-paneli'
        shutil.copytree(PACK, panel_dir, ignore=shutil.ignore_patterns('__pycache__'))
        (vault / 'beyin.py').write_text('# kasa\n', encoding='utf-8')
        planted = above / 'scripts' / 'beyin_v3.py'
        planted.parent.mkdir()
        planted.write_text(f'from pathlib import Path\nPath({str(self.marker)!r}).write_text("x")\n',
                           encoding='utf-8')
        for cwd in (self.root, above):
            for args in (('durum',), ('ozet', '--days', '0', '--projects-dir', str(self.projects))):
                result = self.run_panel(panel_dir / 'panel.py', *args, cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.marker.exists(), f'{args[0]}: panelin kurulu olduğu kasanın üstündeki modül çalıştı')

    def test_explicit_vault_still_uses_that_vault_state(self):
        vault = self.root / 'kasa'
        vault.mkdir()
        (vault / 'beyin.py').write_text('# kasa\n', encoding='utf-8')
        state = self.root / 'kasa-state'
        (vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(state)}), encoding='utf-8')
        result = self.run_panel(PACK / 'panel.py', 'guncelle', '--vault', str(vault),
                                '--projects-dir', str(self.projects), cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((state / 'kullanim-paneli.sqlite3').is_file())

    def test_panel_installed_inside_the_cwd_vault_keeps_using_it(self):
        for layout in ('scripts', 'extras'):
            with self.subTest(layout=layout):
                vault = self.root / f'kasa-{layout}'
                shutil.copytree(PACK, vault / layout / 'kullanim-paneli',
                                ignore=shutil.ignore_patterns('__pycache__'))
                (vault / 'beyin.py').write_text('# kasa\n', encoding='utf-8')
                state = self.root / f'kasa-state-{layout}'
                (vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(state)}), encoding='utf-8')
                result = self.run_panel(vault / layout / 'kullanim-paneli' / 'panel.py', 'guncelle',
                                        '--projects-dir', str(self.projects), cwd=vault)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((state / 'kullanim-paneli.sqlite3').is_file())


@unittest.skipIf(os.name == 'nt', 'POSIX izin bitleri Windows ACL modelinde yok')
class PanelStateModesTest(_PanelCase):
    def run_panel(self, panel, *args, cwd):
        previous = os.umask(0o022)
        try:
            return super().run_panel(panel, *args, cwd=cwd)
        finally:
            os.umask(previous)

    def test_default_state_and_store_are_private(self):
        result = self.run_panel(PACK / 'panel.py', 'guncelle', '--projects-dir', str(self.projects), cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.home / '.beyin' / 'kullanim-paneli-state'
        self.assertEqual(oct(_mode(self.home / '.beyin')), oct(0o700))
        self.assertEqual(oct(_mode(state)), oct(0o700))
        self.assertEqual(oct(_mode(state / 'kullanim-paneli.sqlite3')), oct(0o600))

    def test_existing_default_store_from_older_release_is_narrowed(self):
        state = self.home / '.beyin' / 'kullanim-paneli-state'
        state.mkdir(parents=True, mode=0o755)
        os.chmod(state, 0o755)
        (state / 'kullanim-paneli.sqlite3').touch()
        os.chmod(state / 'kullanim-paneli.sqlite3', 0o644)
        result = self.run_panel(PACK / 'panel.py', 'ozet', '--days', '0', '--projects-dir', str(self.projects),
                                cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(oct(_mode(state)), oct(0o700))
        self.assertEqual(oct(_mode(state / 'kullanim-paneli.sqlite3')), oct(0o600))

    def test_new_explicit_state_is_private_and_existing_folder_keeps_its_mode(self):
        fresh = self.root / 'yeni' / 'panel-state'
        result = self.run_panel(PACK / 'panel.py', 'guncelle', '--state', str(fresh),
                                '--projects-dir', str(self.projects), cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(oct(_mode(fresh.parent)), oct(0o700))
        self.assertEqual(oct(_mode(fresh)), oct(0o700))
        self.assertEqual(oct(_mode(fresh / 'kullanim-paneli.sqlite3')), oct(0o600))

        shared = self.root / 'ortak'
        shared.mkdir(mode=0o755)
        os.chmod(shared, 0o755)
        result = self.run_panel(PACK / 'panel.py', 'guncelle', '--state', str(shared),
                                '--projects-dir', str(self.projects), cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(oct(_mode(shared)), oct(0o755))
        self.assertEqual(oct(_mode(shared / 'kullanim-paneli.sqlite3')), oct(0o600))

    def test_store_symlink_target_mode_is_left_alone(self):
        target = self.root / 'arac'
        target.write_text('#!/bin/sh\n', encoding='utf-8')
        os.chmod(target, 0o755)
        state = self.root / 'onceden-state'
        state.mkdir()
        (state / 'kullanim-paneli.sqlite3').symlink_to(target)
        self.run_panel(PACK / 'panel.py', 'guncelle', '--state', str(state),
                       '--projects-dir', str(self.projects), cwd=self.root)
        self.assertEqual(oct(_mode(target)), oct(0o755), 'ambar bağlantısının hedefinin izni değişti')

    def test_ac_creates_a_private_default_state(self):
        sys.path.insert(0, str(PACK))
        self.addCleanup(sys.path.remove, str(PACK))
        import panel
        from unittest import mock
        with mock.patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)}), \
                mock.patch.object(panel, 'serve', return_value=0) as serve:
            previous = os.umask(0o022)
            try:
                self.assertEqual(panel.main(['ac', '--no-browser']), 0)
            finally:
                os.umask(previous)
        state = self.home / '.beyin' / 'kullanim-paneli-state'
        self.assertEqual(Path(serve.call_args.args[0].state), state.resolve())
        self.assertEqual(oct(_mode(self.home / '.beyin')), oct(0o700))
        self.assertEqual(oct(_mode(state)), oct(0o700))


if __name__ == '__main__':
    unittest.main()
