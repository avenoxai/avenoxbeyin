import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_extras_video_motoru_test import load_module
from v3_package_helpers import ROOT, clean_environ, inherited_env
from v3_in_process import run_here

DUVAR = ROOT / 'extras/kesin-sinirlar/duvar.py'
duvar = load_module('kesin_sinirlar', DUVAR)

HEPSI = set(duvar.GUARDS)
METIN = ('# Kurallar\n- Force-push yok. <!-- beyin-guard: git-destructive -->\n'
         '- Kod yok. <!-- beyin-guard: no-code-in-vault -->\n')

class KesinSinirlarTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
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
        args = ['kanca', '--kurallar', str(kurallar or self.kurallar), *ek]
        if isinstance(olay, bytes):
            return subprocess.run([sys.executable, DUVAR, *args], input=olay,
                                  capture_output=True, env=inherited_env(), timeout=60)
        return run_here(DUVAR, args, self.root, inherited_env(), payload=olay)

    def durum(self, yol=None):
        return run_here(DUVAR, ['durum', '--kurallar', yol or self.kurallar], self.root, inherited_env())

    def test_commands_by_decision(self):
        self.hepsi('git-destructive', (
            'git push --force', 'git push -f origin main', 'git push -uf origin main', 'git push origin +main',
            'git push --force-with-lease', 'git push --mirror', 'git push "--force"', 'git reset --hard HEAD~1',
            'git clean -fd', 'git clean --force', 'git filter-branch --all', 'git filter-repo --path x',
            'git -C "bir klasör" reset --hard', 'git -c a.b=c push -f', 'git --git-dir x/.git reset --hard',
            'cd x && git push -f', 'git fetch; git reset --hard origin/main', 'git status\ngit reset --hard',
            'sudo git clean -f', 'X=1 git push -f', '/usr/bin/git push -f', 'if true; then git push -f; fi',
            '(git reset --hard)', 'echo $(git reset --hard)', "bash -c 'git push --force'", 'git push \\\n --force',
            'bash <<EOF\ngit reset --hard\nEOF', 'powershell.exe -NoProfile -Command git reset --hard',
            'powershell -exec bypass -c git push -f', 'powershell -Comm git push -f', 'sudo -u ali git reset --hard',
            'timeout 60 git push -f', 'timeout -k 5 1.5m git push -f', 'nice -n 5 git push -f',
            'env -u A B=1 git push -f', 'ls | xargs -n 1 git push -f', 'sudo -n git push -f', 'sudo -- git push -f',
            'cat <<E | bash\ngit reset --hard\nE', 'cat <<E | sudo bash -s\ngit reset --hard\nE',
            'runuser -u user -- git push --force', 'flock /tmp/kilit git push --force',
            "busybox sh -c 'git push --force'", 'systemd-run --scope git reset --hard',
            'git clean -fd -enotlar', 'git push -fo ci.skip', 'git push origin -- +main',
            'git push origin $(git branch --show-current) --force',
            'git push -u origin $(git branch --show-current) --force-with-lease',
            'git push origin `git branch --show-current` -f', 'git push origin HEAD:$(git branch --show-current) -f',
            'git -C $(git rev-parse --show-toplevel) reset --hard', 'git -C `pwd` clean -fd',
            'git reset $(git merge-base main HEAD) --hard', 'git push origin $(echo $(echo `echo main`)) --force',
            'git push origin v$((1 + 2)) -f', 'X=$(date) git push -f',
            'git push origin $(case $a in x) echo b;; (y) echo c;; esac) --force',
            'git push origin +`git branch --show-current`', 'git push origin $(git reset --hard)', 'echo `git push -f`',
            'ls $(pwd); git push -f', 'ls `pwd` && git push -f', 'echo $(case x in a) ls;; b) git push -f;; esac)',
            'echo $(case x in a) ls;; esac); git push -f', 'git push -f $(ls', 'env $(cat .env | xargs) git push -f',
            'env `cat .env` git reset --hard', 'env $(cat a)$(cat b) git push -f', '$(command -v sudo) git push --force',
            'timeout $(cat sure) git push -f', '$(brew --prefix)/bin/git push -f',
            'git submodule foreach git reset --hard', 'git submodule foreach --recursive git clean -ffdx',
            "git submodule foreach 'git reset --hard && git clean -fd'",
            "git submodule --quiet foreach -q 'git push -f'",
            'git -C alt submodule foreach --recursive "git reset --hard"', 'cmd /c "git reset --hard"',
            'cmd.exe /d /c git push --force', 'cmd //c "cd alt && git clean -fd"',
            "bash -c 'git submodule foreach git reset --hard'", 'cmd /s/c "git reset --hard"', 'cmd /c"git push -f"',
            'cmd /cgit clean -fd', 'cmd /c "echo a & git reset --hard"', 'cmd /c "echo (a) 2>&1 && git push -f"',
            'cmd /c "(git reset --hard)"', 'cmd /c "echo a | git push -f"',
            'cat > a.md <<\\EOF\nx\nEOF\ngit push --force',
            "cat > a.md <<'END-OF-NOTE'\nx\nEND-OF-NOTE\ngit push --force",
            'cat > a.md <<EOF\nEOF\ngit push --force\nEOF', 'bash <<\\EOF\ngit reset --hard\nEOF',
            'cat <<< selam\ngit push --force\nselam', 'pwsh -c "try {git push --force} catch {}"',
            'cat <<< $(git push --force)', 'cat < <(git push --force)', 'git push < a.md --force',
            'git < a.md push --force', 'cat <<< `git push --force`'))
        self.hepsi('git-destructive', (
            'git.exe push --force', "git -C 'C:\\a b' reset --hard", 'pwsh -Command "git push -f"',
            'pwsh -c git push -f', 'git push origin $(git branch --show-current) --force',
            'git push origin (git branch --show-current) --force',
            'if (git status) { git fetch } elseif ($a) { git reset --hard }',
            'if ($a) { git push origin (git branch --show-current) --force }',
            '$x = git push origin (git branch --show-current) --force',
            'try {git push origin (git branch --show-current) -f} catch {}',
            '[string]$x = git push origin $(git branch) -f', 'cmd /c "git reset --hard"',
            'cmd /C C:\\Git\\bin\\git.exe push -f', 'try {git push --force} catch {}',
            'try { git push --force } catch { $_ }', 'if ($true) {git reset --hard}',
            '1..2 | ForEach-Object {git reset --hard}', '& {git clean -fd}', 'if ($a) {ls} else {git push -f}',
            '$x = git push --force', '$x=git push --force', '$x += git push -f', '[string]$x = git push -f',
            '$script:x = git reset --hard', '${x y} = git push -f', '$x = cmd /c "git reset --hard"',
            'try {$x = git push -f 2>&1} catch {}', '[string[]]$x = git push -f', '[string] $x = git push -f',
            '$a, $b = git push -f', '$a[0] = git push -f', '$h["k"] = git reset --hard', '$x ??= git push -f'), arac='PowerShell')
        self.hepsi(None, (
            'git push', 'git push -u origin feat/f', 'git reset --soft HEAD~1', 'git reset HEAD a.md', 'git clean -n',
            'git clean -nfd', 'git revert HEAD', "git commit -m 'git reset --hard yasak'", 'echo git push --force',
            'grep -rn "git push --force" .', 'git log --grep=--force', '# git push --force',
            'git commit -F - <<EOF\ngit reset --hard anlatımı\nEOF', "git commit -m 'a; git push -f'",
            "bash -c 'git status' git push -f", 'pwsh -File not.ps1 -Desc x -Metin "yasak; git push -f"',
            'git push --dry-run --force', 'git push -nf', 'git push -o ci.fast origin main',
            'git push -oforce origin main', 'git push --force-if-includes origin main', 'git reset -- --hard',
            'timeout 60 git push', 'sudo -u git ls', '-f git push -f', 'ls # sonra; git push -f',
            'bash a.sh; git commit -F - <<E\ngit reset --hard anlatımı\nE',
            'cat > a.md <<E; bash a.sh\ngit reset --hard\nE', 'git push origin $(git branch --show-current)',
            'echo $(date) git push --force', 'echo `date` git push -f', 'echo x > $(date +%F).py',
            'echo $(cd ../proje; echo x > a.py)', 'env $(cat .env | xargs) git push', 'env $(cat .env) echo git push -f',
            '$(cat a)', 'env $(cat .env)', 'git submodule foreach git status', "git submodule foreach 'git clean -nfd'",
            'git submodule update --init --force', "git submodule foreach 'echo git reset --hard'",
            "git submodule foreach 'echo x > a.py'", 'git submodule foreach', 'cmd /c dir', 'cmd /c "echo x > a.md"',
            'cmd /c', 'echo cmd /c git push --force', 'git commit -m "submodule foreach git reset --hard"',
            'cmd /s/c "echo git reset --hard"', 'cmd /c"git status"', 'cmd /t:0c git reset --hard',
            'cmd /c "echo (git reset --hard) yasak > a.md"', 'cmd /c "echo yasak; git push -f > a.md"',
            'cmd /c "cd notlar && @echo it\'s (git push -f) >> a.md"', 'cmd /c "rem (git push -f)"',
            'cat > a.md <<\\EOF\ngit push --force\nEOF', "cat > a.md <<'END-OF-NOTE'\ngit push --force\nEND-OF-NOTE",
            "cat > a.md <<'SON NOT'\ngit reset --hard\nSON NOT", 'cat > a.md <<"EOF.1"\ngit reset --hard\nEOF.1',
            'cat > a.md <<EOF\n  EOF\ngit push --force\nEOF', 'cat > a.md <<EOF\nEOF \ngit push --force\nEOF',
            'cat > a.md <<-EOF\n\tgit push --force\n\tEOF', 'cat > a.md <<EOF\r\ngit push --force\r\nEOF\r\n',
            'echo {git push --force}', 'git show HEAD@{1}', 'echo a{b,c}',
            'tee -a notlar/gunluk.md <<< "Değişen dosya: beyin_v3.py"', 'tee notlar/kopya.md < a.py',
            'tee notlar/kopya.md <a.py', 'tee 0< a.py notlar/kopya.md', 'cat < a.py > notlar/kopya.md',
            'touch notlar/a.md < a.py', 'tee notlar/a.md <<EOF\nbeyin_v3.py\nEOF'))
        self.hepsi(None, (
            "git commit -m @'\ngit push --force\n'@", 'pwsh -c git push',
            '$x = git push origin (git branch --show-current)', '$x = (git status) -f', '(git status)',
            'Push-Location ../proje; try { Set-Content a.py x } finally { Pop-Location }',
            'Push-Location -Path ../proje; Set-Content a.py x; Pop-Location', 'Set-Content -Path a.py -Value x -WhatIf',
            'Set-Content a.md -Value b.py', 'Set-Content -Value b.py a.md', 'Set-Content', 'Set-Content -Path',
            "$x -replace 'a=b','git push -f'", "[string[]] $x = 'git push -f', 'b'", '$x[0] = 1', '[string]$x',
            "$a, $b = 'git push -f'", "$x = 'git push --force'", '$x="git push --force"', '$x = git push',
            'try {git push} catch {}', "$x = @{ad = 'git push --force'}", "Write-Output '{git push --force}'", '$x',
            '$x = ', '$x -eq 1', '${x}', "'x' > ${klasor}/a.py", '$x = "{0}" -f 1', 'git show HEAD@{1}', 'echo ${', '}{',
            "'x' | Tee-Object a.md", "'x' | Tee-Object -Variable a.py", "'x' | Tee-Object -FilePath a.md"), arac='PowerShell')
        self.hepsi('no-code-in-vault', (
            'echo $(cd ..; pwd) > a.py', 'echo `cd ..` > a.py', 'cmd /c "echo x > a.py"', 'cmd /c "echo (x) > a.py"',
            'tee a.py <<< metin', 'tee < girdi.md a.py', 'cat < girdi.md > a.py',
            'tee notlar/a.md < girdi.md; echo x > a.py', 'cat 3<> a.py', 'tee a.py <<EOF\nx\nEOF',
            'tee b.md <<< $(cat x.md) a.py', 'tee b.md <<< $(echo x > a.py)'))
        self.hepsi('no-code-in-vault', (
            'Push-Location ../proje; try { ls } finally { Pop-Location }; Set-Content a.py x',
            'Push-Location; Set-Content a.py x', 'Push-Location; cd ../proje; Pop-Location; Set-Content a.py x',
            'Set-Content -Force a.ps1 -Value x', 'Add-Content -Encoding utf8 a.ps1 x', "'x' | Out-File -Append a.py",
            'Set-Content -Path a.md,b.py -Value x', 'Set-Content a.py,b.md x', 'Set-Content -Value x -LiteralPath a.py',
            'Set-Content a.py -Value b.md', "if ($true) {'x' > a.py}", "try {Set-Content a.py x} catch {}",
            "'x' | Tee-Object a.py", "'x' | Tee-Object -FilePath notlar/a.ps1",
            'Tee-Object -InputObject x -LiteralPath a.py', 'gc a.md | tee-object -Append a.py'), arac='PowerShell')

    def test_nested_commands(self):
        self.assertIsNone(self.bak('git submodule foreach "echo ' + "<<'a " * 4000 + '"'))
        self.assertIsNone(self.bak('$(a ' * 5000))
        self.assertEqual(duvar.isaretler('<!-- beyin-guard: ' * 3000), [])

        for arac in ('Bash', 'PowerShell'):  # boşluklu sözcük iç komutta da tek sözcüktür
            self.hepsi('git-destructive', (
                'cmd /c git -C "a b" reset --hard', 'cmd /c "C:\\Program Files\\Git\\bin\\git.exe" push -f'), arac=arac)
            self.hepsi(None, ('cmd /c git -C "a b" status', 'cmd /c git commit -m "a && git reset --hard"'), arac=arac)

    def test_code_written_into_the_vault_stops(self):
        self.hepsi('no-code-in-vault', (
            'echo x > a.py', 'echo x >> notlar/a.sh', 'echo x > "notlar/a b.py"', 'echo x | tee -a a.js', 'echo x &> a.py',
            f'echo x > {(self.kasa / "a.py").as_posix()}', f'cd {self.kasa.as_posix()} && echo x > a.py',
            'cat > a.py <<EOF\nprint(1)\nEOF', "bash -c 'echo x > a.py'"))
        self.assertEqual(self.bak('cd ../kasa && echo x > a.py', cwd=self.proje), 'no-code-in-vault')
        self.hepsi('no-code-in-vault', ("'x' | Out-File a.ps1", "Set-Content -Path notlar/a.py -Value 'x'",
                                        "'x' > notlar\\a.py" if os.name == 'nt' else "'x' > notlar/a.py"),
                   arac='PowerShell')

    def test_downloads_and_in_place_edits(self):
        kod = (self.kasa / 'app.py').as_posix()
        not_ = (self.kasa / 'not.md').as_posix()
        dis = (self.proje / 'app.py').as_posix()
        self.hepsi('no-code-in-vault', (
            f"sed -i 's/a/b/' {kod}", f"sed -i'' -e 's/a/b/' {kod}", f"sed -i '' 's/a/b/' {kod}",
            f"sed --in-place=.bak 's/a/b/' {kod}", f"sed -i -e's/a/b/' {kod}",
            f"sed -i --expression='s/a/b/' {kod}", f"sed --in-place --file=degisim.sed {kod}",
            f'dd if=/dev/zero of={kod} count=1', f'touch {kod}'))
        for secenek in ('curl -o ', 'curl --output=', 'curl -fsSLo ', 'wget -O ', 'wget -qO ', 'wget --output-document='):
            self.hepsi('no-code-in-vault', (f'{secenek}{kod} https://example.com/a.py',))
            self.hepsi(None, (f'{secenek}{not_} https://example.com/a.md', f'{secenek}{dis} https://example.com/a.py'))
        self.hepsi(None, (
            f"sed -i 's/a/b/' {not_}", f"sed -i '' 's/eski.py/yeni.py/' {not_}", f"sed 's/a/b/' {kod}",
            f"sed -i -e's/eski.py/yeni.py/' {not_}", f"sed -e'i\\\\baslik' {kod}",
            f'dd if=/dev/zero of={dis} count=1', f'touch {not_}', f'touch {dis}'))

    def test_powershell_parameter_spellings(self):
        self.hepsi('no-code-in-vault', (
            'Set-Content -Path:a.py -Value x', 'Set-Content -Path: a.py -Value x', 'Set-Content -Lit a.py x',
            'Set-Content -PSPath a.py x', 'Set-Content -LP a.py x', 'Add-Content -Value:x -Pat a.py', 'Set-Content -Fo a.py x',
            'Set-Content -Encoding:utf8 a.py x', "'x' | Out-File -File a.py", "'x' | Tee-Object -FilePath:a.py",
            'Set-Content -Path:a.md,b.py -Value x'), arac='PowerShell')
        self.hepsi(None, (
            'Set-Content -Path:a.md -Value b.py', 'Set-Content -Value:b.py a.md', 'Set-Content -Lit a.md b.py', 'Set-Content -Path:',
            'Set-Content -Encoding:utf8 a.md b.py', "'x' | Tee-Object -Variable:a.py", 'Set-Content -Path:a.py x -WhatIf'),
            arac='PowerShell')

    def test_powershell_new_item_and_aliases(self):
        self.hepsi('no-code-in-vault', (
            'sc a.py x', "'x' | ac notlar/a.ps1", 'New-Item a.py', 'ni a.py -Value x', 'New-Item -ItemType File -Path a.py',
            'New-Item -Path notlar -Name a.py -ItemType File', 'New-Item -Name a.py -Value b.md', 'New-Item -Force -Type file a.md,b.py',
            f'New-Item -Path {self.kasa.as_posix()} -Name a.py'), arac='PowerShell')
        self.hepsi(None, (
            'sc a.md b.py', 'New-Item a.md -Value b.py', 'New-Item -ItemType Directory a.py', 'mkdir a.py', 'New-Item', 'ni a.py -WhatIf',
            'New-Item -Path ../proje -Name a.py', 'New-Item -Path .claude/scripts -Name a.py', 'New-Item -Name notlar -ItemType Directory',
            'sc.exe query a.py'), arac='PowerShell')

    def test_powershell_downloads(self):
        self.hepsi('no-code-in-vault', (
            'Invoke-WebRequest https://example.com/a -OutFile a.py', 'iwr https://example.com/a -UseBasicParsing -OutFile a.py',
            'Invoke-RestMethod -Uri https://example.com/a -OutFile:a.py', 'irm https://example.com/a -OutF notlar/a.ps1',
            'curl https://example.com/a -OutFile a.py', 'wget https://example.com/a -OutFile a.py', 'curl.exe -o a.py https://example.com/a'),
            arac='PowerShell')
        self.hepsi(None, (
            'iwr https://example.com/a.py', 'iwr https://example.com/a.py -OutFile a.md', 'irm https://example.com/a.py | iex',
            'iwr https://example.com/a.py -OutFile ../proje/a.py', 'curl.exe https://example.com/a.py'), arac='PowerShell')

    def test_download_name_joined_to_the_letter(self):
        self.hepsi('no-code-in-vault', (
            'curl -oa.py https://example.com/a', 'curl -fsSLonotlar/a.sh https://example.com/a', 'curl https://example.com/a -#oa.py',
            'wget -Oa.py https://example.com/a', 'wget -qOnotlar/a.py https://example.com/a'))
        self.hepsi(None, (
            'curl -oa.md https://example.com/a.py', 'curl -o../proje/a.py https://example.com/a', 'curl -dfoo.py https://example.com',
            'curl -do.py https://example.com', 'curl -uoya:o.py https://example.com', 'curl -HX-Foo:o.py https://example.com',
            'wget -O- https://example.com/a.py', 'wget -PO.py https://example.com/a', 'wget -oO.py https://example.com/a.md'))

    def test_both_streams_into_a_file(self):
        self.hepsi('no-code-in-vault', ('echo x >&a.py', 'echo x >& a.py', 'python a.py >&notlar/b.sh; ls'))
        self.hepsi(None, ('python a.py >&2', 'python a.py 2>&1 | tee a.md', 'python a.py >&- b.py', 'python a.py 1>& 2 b.py',
                          'echo x >&a.md', 'echo x >&../proje/a.py', 'python a.py >&$fd'))

    def test_directory_is_followed_back(self):
        yer = self.proje.as_posix()
        self.hepsi('no-code-in-vault', (f'cd {yer} && cd - && echo x > a.py', f'pushd {yer}; ls; popd; echo x > a.py'))
        self.hepsi(None, (f'cd {yer} && cd - && cd - && echo x > a.py', 'cd - && echo x > a.py', 'cd && echo x > a.py'))

    def test_popd_returns_to_the_pushed_directory(self):
        yer = self.proje.as_posix()
        self.hepsi('no-code-in-vault', (
            f'pushd {yer}; cd src; ls; popd; echo x > a.py', f'pushd {yer}; pushd src; popd; popd; echo x > a.py',
            f'pushd {yer}; (pushd src; ls); popd; echo x > a.py', 'popd; echo x > a.py'))
        self.hepsi(None, (f'pushd {yer}; pushd src; popd; echo x > a.py', f'cd {yer}; popd; echo x > a.py'))

    def test_backtick_continues_a_windows_line(self):
        self.hepsi('git-destructive', ('git push `\r\n  --force', 'git `\r\n  reset `\r\n  --hard', 'pwsh -c "git push `\r\n -f"'),
                   arac='PowerShell')
        self.hepsi('no-code-in-vault', ('Set-Content `\r\n  -Path a.py `\r\n  -Value x',), arac='PowerShell')
        self.hepsi(None, ('git push\r\n--force', 'git push `\r\n  origin main\r\necho -f'), arac='PowerShell')
        self.assertIsNone(self.bak('git push \\\r\n --force'))  # Bash'te \ yalnız \r'yi kaçırır, komut satır sonunda biter

    def test_abbreviated_git_options(self):
        self.hepsi('git-destructive', (
            'git reset --har', 'git reset --h HEAD~1', 'git push --force-w', 'git push --force-w=main:abc', 'git push --mir',
            'git clean --forc', 'git clean -d --f'))
        self.hepsi(None, (
            'git push --force-i origin main', 'git push --follow', 'git push --dry --force', 'git clean --dr --force',
            'git push --forc',  # git de "ambiguous option" der, çalıştırmaz
            'git clean -n --f', 'git reset --soft', 'git reset -- --har'))

    def test_winpty_runs_the_command_after_it(self):
        self.hepsi('git-destructive', ('winpty git push -f', 'winpty -Xallow-non-tty git reset --hard', "winpty bash -c 'git clean -fd'",
                                       '/usr/bin/winpty.exe git.exe push --force'))
        self.hepsi(None, ('winpty git push', 'winpty', 'winpty python a.py'))

    def test_braces_are_ordinary_characters_in_cmd(self):
        for arac in ('Bash', 'PowerShell'):
            self.hepsi('git-destructive', (
                'cmd /c "git reset HEAD@{1} --hard"', 'cmd /c "git reset @{u} --hard"',
                'cmd //c "git push origin HEAD@{1}:main -f"', 'cmd /c "xargs -I{} git -C {} push -f"',
                'cmd /c \'pwsh -c "try {git push -f} catch {}"\''), arac=arac)
            self.hepsi('no-code-in-vault', ('cmd /c "echo x > {a}.py"',), arac=arac)
            self.hepsi(None, ('cmd /c "git log {git push --force}"',), arac=arac)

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
        self.assertIsNone(yaz(self.kasa / 'notlar/.araclar/a.py'))
        self.assertTrue(yaz(self.kasa / '.yardimci.py'))  # noktayla başlayan dosya, klasör değil

    def test_codex_apply_patch(self):
        def yama(*satirlar, cwd=None, acik=HEPSI):
            metin = '\n'.join(('*** Begin Patch', *satirlar, '*** End Patch'))
            return self.bak(metin, cwd, acik, 'apply_patch')
        for satirlar in (('*** Add File: a.py', '+print(1)'), ('*** Update File: notlar/a.py', '@@', '-x', '+y'),
                         ('*** Update File: a.md', '*** Move to: a.py', '@@', '-x', '+y'),
                         ('*** Add File: a.md', '+x', '*** Add File: notlar/b.js', '+x'),
                         (f'*** Add File: {self.kasa / "a.py"}', '+x'), ('*** Add File: a.py\r', '+x\r')):
            with self.subTest(satirlar=satirlar):
                self.assertEqual(yama(*satirlar), 'no-code-in-vault')
        for satirlar in (('*** Add File: a.md', '+merhaba'), ('*** Add File: a.md', '+*** Add File: a.py'),
                         ('*** Delete File: a.py',), ('*** Add File: .agents/a.py', '+x'),
                         ('*** Update File: a.py', f'*** Move to: {self.proje / "a.py"}', '@@', '-x', '+y'),
                         ('*** Update File: a.py\r', '*** Move to: a.md\r', '@@\r', '-x\r', '+y\r'),
                         (f'*** Add File: {self.proje / "a.py"}', '+x')):
            with self.subTest(satirlar=satirlar):
                self.assertIsNone(yama(*satirlar))
        self.assertIsNone(yama('*** Add File: a.py', '+x', cwd=self.proje))
        self.assertIsNone(yama('*** Add File: a.py', '+x', acik={'git-destructive'}))

    def test_codex_on_windows_sends_powershell_as_bash(self):
        # ` PowerShell'de satırı sürdürür, Bash'te komutu böler
        olay = {'tool_name': 'Bash', 'cwd': str(self.kasa), 'tool_input': {'command': 'git push `\n --force'}}
        self.assertEqual(self.kanca(olay, '--kasa', str(self.kasa)).returncode, 0)
        self.assertEqual(self.kanca(olay, '--kasa', str(self.kasa), '--powershell').returncode, 2)

    def test_event_with_a_powershell_bom_is_read(self):
        olay = {'tool_name': 'Bash', 'cwd': str(self.kasa), 'tool_input': {'command': 'git push --force'}}
        self.assertEqual(self.kanca(b'\xef\xbb\xbf' + json.dumps(olay).encode(), '--kasa', str(self.kasa)).returncode, 2)

    def test_tilde_in_vault_rules_and_write_targets(self):
        kasa = self.root / 'kasa-Şule'
        kasa.mkdir()
        yaz = {'tool_name': 'Write', 'cwd': str(self.proje)}
        yama = '*** Begin Patch\n*** Add File: ~/kasa-Şule/betik.py\n+print(1)\n*** End Patch'
        with clean_environ(HOME=str(self.root), USERPROFILE=str(self.root)):
            self.assertTrue(duvar.kasada_kod(str(kasa / 'app.py'), '~/kasa-Şule'))
            for olay, kok, kural in (
                ({**yaz, 'tool_input': {'file_path': str(kasa / 'script.py')}}, '~/kasa-Şule', '~/kasa/Kurallar.md'),
                ({**yaz, 'tool_input': {'file_path': '~/kasa-Şule/arac.py'}}, str(kasa), self.kurallar),
                ({**yaz, 'tool_name': 'apply_patch', 'tool_input': {'command': yama}}, str(kasa), self.kurallar),
            ):
                with self.subTest(olay):
                    sonuc = self.kanca(olay, '--kasa', kok, kurallar=kural)
                    self.assertEqual(sonuc.returncode, 2, sonuc.stderr)
                    self.assertIn(b'no-code-in-vault', sonuc.stderr)

    def test_tilde_in_a_patch_may_be_a_folder_in_the_vault(self):
        olay = {'tool_name': 'apply_patch', 'cwd': str(self.kasa),
                'tool_input': {'command': '*** Begin Patch\n*** Add File: ~/a.py\n+x\n*** End Patch'}}
        self.assertEqual(duvar.karar(olay, HEPSI, str(self.kasa)), ('no-code-in-vault', './~/a.py'))
        yaz = {'tool_name': 'Write', 'cwd': str(self.kasa), 'tool_input': {'file_path': '~/proje/a.py'}}
        self.assertIsNone(duvar.karar(yaz, HEPSI, str(self.kasa)))  # Write ~ işaretini açar: kasanın dışı

    def test_turkish_folder_names_match_in_either_unicode_form(self):
        nfc, nfd = (unicodedata.normalize(b, 'Müşteri Arşivi') for b in ('NFC', 'NFD'))
        for yol, serbest in ((nfc, nfd), (nfd, nfc)):
            self.assertTrue(duvar.kasada_kod(str(self.kasa / yol / 'a.py'), str(self.kasa)))
            self.assertFalse(duvar.kasada_kod(str(self.kasa / yol / 'a.py'), str(self.kasa), [serbest]))
            self.assertTrue(duvar.kasada_kod(str(self.root / yol / 'a.py'), str(self.root / serbest)))

    def test_only_marked_guards_are_active(self):
        self.assertIsNone(self.bak('git push -f', acik={'no-code-in-vault'}))
        self.assertIsNone(self.bak('echo x > a.py', acik={'git-destructive'}))
        yaz = {'tool_name': 'Write', 'tool_input': {'file_path': str(self.kasa / 'a.py')}, 'cwd': str(self.kasa)}
        self.assertIsNone(duvar.karar(yaz, {'git-destructive'}, str(self.kasa)))
        isaret = '<!-- beyin-guard: git-destructive -->'
        for ornek, satir in (('```\n@\n```\n', 0), ('```\n```py\n@\n```\n', 0),
                             ('````\n```\n@\n```\n@\n````\n@\n', 7), ('~~~\n```\n@\n~~~\n@\n', 5),
                             ('```npm test``` ile doğrula\n@\n', 2), ('1. ```bash\n   @\n   ```\n- @\n', 4),
                             ('```\n- ```\n@\n```\n@\n', 5)):
            self.assertEqual(duvar.isaretler(ornek.replace('@', isaret)), [(satir, 'git-destructive')] if satir else [])
        for once in ('- Örnek:\n- ```\n- git push\n- ```\n', '1. ```bash\n   git push --force\n2. Sonraki adım\n\n## Kurallar\n',
                     '- ```\n', '- ~~~Eski kural~~~ kalktı\n', '- [ ] ```bash\n  git push\n  ```\n', '```bash\ngit push\n- ```\n'):
            with self.subTest(once=once):
                self.assertEqual(duvar.isaretler(f'{once}- Zorla push yok. {isaret}\n'),
                                 [(once.count('\n') + 1, 'git-destructive')])

    def test_only_marked_guards_stop_the_command_across_encodings(self):
        def git(command):
            return self.kanca({'tool_name': 'Bash', 'tool_input': {'command': command}}, '--kasa', str(self.kasa))

        for encoding in ('utf-8', 'cp1254', 'utf-16', 'utf-16-le', 'utf-16-be'):
            with self.subTest(encoding=encoding):
                self.kurallar.write_bytes(METIN.replace('Kod yok.', 'Kod yazılmaz.').encode(encoding))
                result = git('git push -f')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b'DUVAR (git-destructive)', result.stderr)
                self.assertIn('no-code-in-vault: işaretli (satır 3)', self.durum().stdout.decode())
        self.assertEqual(git('git push').returncode, 0)
        self.kurallar.write_bytes('- Force-push yok, işaretsiz.\n'.encode('cp1254'))
        self.assertEqual(git('git push -f').returncode, 0)
        self.kurallar.write_text('- x <!-- beyin-guard: git-destructve -->\n', encoding='utf-8')
        status = self.durum()
        self.assertEqual((status.returncode, git('git push -f').returncode), (1, 0))
        self.assertIn('"git-destructve" tanınmıyor', status.stdout.decode())

    def test_bad_input_warns_without_blocking(self):
        event = {'tool_name': 'Bash', 'tool_input': {'command': 'git push -f'}}
        for result in (self.kanca(b'{', '--kasa', str(self.kasa)), self.kanca(event), self.kanca(event, '--yok')):
            self.assertEqual(result.returncode, 1)
            self.assertTrue(result.stderr)
        for path, reason in ((self.root, 'klasör.'), (self.root / 'yok.md', 'bulunamadı.')):
            for result in (self.durum(path), self.kanca(event, '--kasa', str(self.kasa), kurallar=path)):
                self.assertEqual(result.returncode, 1)
                self.assertIn(str(path), result.stderr.decode())
                self.assertIn(reason, result.stderr.decode())

if __name__ == "__main__":
    unittest.main()
