# Kesin sınırlar (isteğe bağlı)

Claude Code ve Codex'te araç çalışmadan önce belirli işleri durdurur. `Kurallar.md` içinde
istediğiniz satıra aşağıdaki işareti ekleyin. Kanca yalnız işareti okur. İşareti silince engel kalkar.

```markdown
- Force-push ve reset --hard yok. <!-- beyin-guard: git-destructive -->
- Beyinde kod yazılmaz. <!-- beyin-guard: no-code-in-vault -->
```

- `git-destructive` zorla göndermeyi (`-f`, `--force-with-lease`, `--mirror` ve `+dal` dahil),
  `reset --hard`, `clean -f`, `filter-branch` ve `filter-repo` komutlarını durdurur.
- `no-code-in-vault` kasaya kod yazılmasını durdurur. Dosya araçları, yönlendirme, `tee`, `touch`,
  `sed -i`, `curl -o`, `wget -O`, `dd of=` ve PowerShell yazma komutlarına
  (`New-Item` ve `Invoke-WebRequest -OutFile` dahil) bakar.
  Noktayla başlayan klasörler, kökteki `beyin.py` ve `.cmd` dosyaları serbesttir.
  İzin vermek istediğiniz her klasör için komuta `--serbest Klasor` ekleyin.

## Kurulum

Yolları değiştirin. Mevcut kancaları koruyun. `PreToolUse` listesi varsa yalnız yeni öğeyi ekleyin.
Windows'ta `python3` yerine `py -3` yazın ve yollarda `/` kullanın.
Git Bash yoksa ve Windows'ta Codex kullanıyorsanız `test -f … &&` bölümünü silin.

**Claude Code** için kasanın `.claude/settings.local.json` dosyasını, bütün projelerde
çalışması için `~/.claude/settings.json` dosyasını kullanın.

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash|PowerShell|Write|Edit|MultiEdit|NotebookEdit",
  "hooks": [{"type": "command", "timeout": 10,
    "command": "test -f \"/tam/yol/extras/kesin-sinirlar/duvar.py\" && python3 \"/tam/yol/extras/kesin-sinirlar/duvar.py\" kanca --kurallar \"/kasa/🔮 850-Companion/Kurallar.md\" --kasa \"/kasa\""}]}]}}
```

**Codex** için kasanın `.codex/hooks.json` dosyasını kullanın. Windows'ta komutun sonuna
`--powershell` ekleyin. Codex orada PowerShell komutunu da `Bash` adıyla gönderir.

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash|apply_patch",
  "hooks": [{"type": "command", "timeout": 10,
    "command": "test -f \"/tam/yol/extras/kesin-sinirlar/duvar.py\" && python3 \"/tam/yol/extras/kesin-sinirlar/duvar.py\" kanca --kurallar \"/kasa/🔮 850-Companion/Kurallar.md\" --kasa \"/kasa\""}]}]}}
```

Proje güvenilir olmalı. Codex'te `/hooks` ekranında kancayı onaylayın. Değiştirince yeniden onaylayın.
**Onay yoksa komut çalışır.** `codex exec` uyarı vermeyebilir.

`python3 extras/kesin-sinirlar/duvar.py durum --kurallar "/kasa/🔮 850-Companion/Kurallar.md"`
işaretleri ve yazım hatalarını gösterir. Kurulumu doğrulamaz. Kaldırmak için kanca öğesini silin.

## Sınırlar

- **Güvenlik sınırı değildir.** Ajan işareti silebilir. Betik taşınırsa, kanca arızalanırsa veya
  süresi dolarsa araç çalışır.
- `rm` ve `git branch -D` gibi silmeleri, betik içini, MCP'yi, Git takma adlarını, `git reset --har`
  gibi kısaltılmış seçenekleri, bitişik `curl -oa.py` yazımını, `eval`, `ssh`,
  `docker exec`, `find -exec` ve Codex'te açık kabuğa sonradan yazılanları görmez.
- `cd` izlenir ama değişkenli hedefler, `cp`, `mv`, `curl -O` ve `Copy-Item` ile yazma gözden kaçabilir.
  PowerShell'de çalışmayan bir bloktaki komutu da durdurabilir. Bloktaki `cd` sonrasında da geçerli sayılır.
- Çift tırnak veya heredoc içindeki `$(...)`, `wsl`, `git rebase --exec` ve `cmd /c` içinde
  `if`, `call` veya `start` ile başlayan komutlar gözden kaçabilir.
- Tek komut için Claude Code'un `permissions.deny` listesi yeterli olabilir. Unutulan işi
  [Kanıt denetçisi](../kanit-denetcisi/README.md) izler.

Python 3.11+ yeterlidir. Dosya yazmaz, ağ veya model kullanmaz.
