"""Kesin sınırlar (extras/kesin-sinirlar): Kurallar.md işaretleri PreToolUse engeline dönüşür.

Sentetik olaylar ve geçici klasörler; denenen komutların hiçbiri çalıştırılmaz.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DUVAR = ROOT / 'extras/kesin-sinirlar/duvar.py'
spec = importlib.util.spec_from_file_location('kesin_sinirlar', DUVAR)
duvar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(duvar)

HEPSI = set(duvar.GUARDS)
METIN = ('# Kurallar\n- Force-push yok. <!-- beyin-guard: git-destructive -->\n'
         '- Kod yok. <!-- beyin-guard: no-code-in-vault -->\n')


class KesinSinirlarTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='duvar-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.kasa = self.root / 'kasa'
        self.proje = self.root / 'proje'
        (self.kasa / 'notlar').mkdir(parents=True)
        self.proje.mkdir()
        self.kurallar = self.kasa / 'Kurallar.md'
        self.kurallar.write_text(METIN, encoding='utf-8')

    def bak(self, komut, cwd=None, acik=HEPSI, arac='Bash', serbest=()):
        olay = {'tool_name': arac, 'tool_input': {'command': komut}, 'cwd': str(cwd or self.kasa)}
        sonuc = duvar.karar(olay, acik, str(self.kasa), serbest)
        return sonuc and sonuc[0]

    def hepsi(self, beklenen, komutlar, **ek):
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertEqual(self.bak(komut, **ek), beklenen)

    def kanca(self, olay, *ek, kurallar=None):
        girdi = olay if isinstance(olay, bytes) else json.dumps(olay).encode()
        return subprocess.run([sys.executable, str(DUVAR), 'kanca', '--kurallar', str(kurallar or self.kurallar), *ek],
                              input=girdi, capture_output=True, env=inherited_env(), timeout=60)

    def test_destructive_git_stops(self):
        self.hepsi('git-destructive', (
            'git push --force', 'git push -f origin main', 'git push -uf origin main', 'git push origin +main',
            'git push --force-with-lease', 'git push --mirror', 'git push "--force"', 'git reset --hard HEAD~1',
            'git clean -fd', 'git clean --force', 'git filter-branch --all', 'git filter-repo --path x',
            'git -C "bir klasör" reset --hard', 'git -c a.b=c push -f', 'git --git-dir x/.git reset --hard',
            'cd x && git push -f', 'git fetch; git reset --hard origin/main', 'git status\ngit reset --hard',
            'sudo git clean -f', 'X=1 git push -f', '/usr/bin/git push -f', 'if true; then git push -f; fi',
            '(git reset --hard)', 'echo $(git reset --hard)', "bash -c 'git push --force'", 'git push \\\n --force',
            'bash <<EOF\ngit reset --hard\nEOF'))
        self.hepsi('git-destructive', ('git.exe push --force', "git -C 'C:\\a b' reset --hard",
                                       'pwsh -Command "git push -f"'), arac='PowerShell')

    def test_ordinary_git_passes(self):
        self.hepsi(None, (
            'git push', 'git push -u origin feat/f', 'git reset --soft HEAD~1', 'git reset HEAD a.md', 'git clean -n',
            'git clean -nfd', 'git revert HEAD', "git commit -m 'git reset --hard yasak'", 'echo git push --force',
            'grep -rn "git push --force" .', 'git log --grep=--force', '# git push --force',
            'git commit -F - <<EOF\ngit reset --hard anlatımı\nEOF', "git commit -m 'a; git push -f'"))
        self.hepsi(None, ("git commit -m @'\ngit push --force\n'@",), arac='PowerShell')

    def test_code_written_into_the_vault_stops(self):
        self.hepsi('no-code-in-vault', (
            'echo x > a.py', 'echo x >> notlar/a.sh', 'echo x > "notlar/a b.py"', 'echo x | tee -a a.js', 'echo x &> a.py',
            f'echo x > {(self.kasa / "a.py").as_posix()}', f'cd {self.kasa.as_posix()} && echo x > a.py',
            'cat > a.py <<EOF\nprint(1)\nEOF', "bash -c 'echo x > a.py'"))
        self.assertEqual(self.bak('cd ../kasa && echo x > a.py', cwd=self.proje), 'no-code-in-vault')
        self.hepsi('no-code-in-vault', ("'x' | Out-File a.ps1", "Set-Content -Path notlar/a.py -Value 'x'",
                                        "'x' > notlar\\a.py" if os.name == 'nt' else "'x' > notlar/a.py"),
                   arac='PowerShell')

    def test_other_writes_pass(self):
        self.hepsi(None, (
            'echo x > a.md', 'echo x > .claude/scripts/a.py', 'echo x > beyin.py', 'python a.py 2>&1',
            'python a.py 2>/dev/null', f'cd {self.proje.as_posix()} && echo x > a.py', 'cd ../proje && echo x > a.py',
            'cd "$HEDEF" && echo x > a.py', 'echo x > "$HEDEF/a.py"', "echo 'a > b.py'", 'cat a.py',
            'echo x > ../kasa-yedek/a.py'))
        self.assertIsNone(self.bak('(cd ../kasa && ls); echo x > a.py', cwd=self.proje))
        self.assertEqual(self.bak('(cd ../proje && ls); echo x > a.py'), 'no-code-in-vault')

    def test_file_tools(self):
        def yaz(yol, arac='Write', alan='file_path', serbest=()):
            olay = {'tool_name': arac, 'tool_input': {alan: str(yol)}, 'cwd': str(self.kasa)}
            return duvar.karar(olay, HEPSI, str(self.kasa), serbest)
        self.assertTrue(yaz(self.kasa / 'a.py'))
        self.assertTrue(yaz(self.kasa / 'notlar/A.PY', 'Edit'))
        self.assertTrue(yaz(self.kasa / 'a.ipynb', 'NotebookEdit', 'notebook_path'))
        self.assertIsNone(yaz(self.kasa / 'a.md'))
        self.assertIsNone(yaz(self.proje / 'a.py'))
        self.assertIsNone(yaz(self.kasa / '.agents/skills/x/a.py'))
        self.assertIsNone(yaz(self.kasa / 'Video-Motoru/a.py', serbest=['Video-Motoru']))
        self.assertTrue(yaz(self.kasa / 'Video-Motoru-2/a.py', serbest=['Video-Motoru']))

    def test_only_marked_guards_are_active(self):
        self.assertIsNone(self.bak('git push -f', acik={'no-code-in-vault'}))
        self.assertIsNone(self.bak('echo x > a.py', acik={'git-destructive'}))
        self.assertEqual(duvar.isaretler('```\n<!-- beyin-guard: git-destructive -->\n```\n- Force-push yok.\n'), [])

    def test_hook_exit_codes(self):
        push = {'tool_name': 'Bash', 'tool_input': {'command': 'git push -f'}, 'cwd': str(self.kasa)}
        sonuc = self.kanca(push, '--kasa', str(self.kasa))
        self.assertEqual(sonuc.returncode, 2)
        self.assertIn('DUVAR (git-destructive)', sonuc.stderr.decode('utf-8'))
        duz = {**push, 'tool_input': {'command': 'git push'}}
        self.assertEqual(self.kanca(duz, '--kasa', str(self.kasa)).returncode, 0)
        self.kurallar.write_text(METIN.replace('<!-- beyin-guard: git-destructive -->', ''), encoding='utf-8')
        self.assertEqual(self.kanca(push, '--kasa', str(self.kasa)).returncode, 0)

    def test_own_failure_is_visible_but_does_not_block(self):
        olay = {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}
        for ad, sonuc in {
            'bozuk stdin': self.kanca(b'{', '--kasa', str(self.kasa)),
            'kural dosyası yok': self.kanca(olay, '--kasa', str(self.kasa), kurallar=self.root / 'yok.md'),
            'eksik --kasa': self.kanca(olay),
            'bilinmeyen bayrak': self.kanca(olay, '--yok'),
        }.items():
            with self.subTest(ad):
                self.assertEqual(sonuc.returncode, 1)
                self.assertTrue(sonuc.stderr)

    def test_status_lists_walls_and_unknown_names(self):
        def durum():
            return subprocess.run([sys.executable, str(DUVAR), 'durum', '--kurallar', str(self.kurallar)],
                                  capture_output=True, env=inherited_env(), timeout=60)
        sonuc = durum()
        self.assertEqual(sonuc.returncode, 0)
        self.assertIn('git-destructive: işaretli (satır 2)', sonuc.stdout.decode('utf-8'))
        self.kurallar.write_text('- x <!-- beyin-guard: git-destructve -->\n', encoding='utf-8')
        sonuc = durum()
        self.assertEqual(sonuc.returncode, 1)
        self.assertIn('"git-destructve" tanınmıyor', sonuc.stdout.decode('utf-8'))
        self.assertIn('git-destructive: işaret yok', sonuc.stdout.decode('utf-8'))

        isaret = '<!-- beyin-guard: git-destructive -->'
        self.assertEqual(duvar.isaretler(f'````\n```\n{isaret}\n```\n{isaret}\n````\n{isaret}\n'), [(7, 'git-destructive')])
        self.assertEqual(duvar.isaretler(f'```\n```py\n{isaret}\n```\n'), [])
        self.assertEqual(duvar.isaretler(f'~~~\n```\n{isaret}\n~~~\n{isaret}\n'), [(5, 'git-destructive')])

    def test_a_broken_marker_does_not_stall_every_tool_call(self):
        for satir in ('<!-- beyin-guard:' + ' ' * 3000, '<!-- beyin-guard:' + ' x' * 3000, '<!-- beyin-guard: ' * 3000):
            basla = time.monotonic()
            self.assertEqual(duvar.isaretler(satir), [])
            self.assertLess(time.monotonic() - basla, 2, satir[:20])

if __name__ == '__main__':
    unittest.main()
