# Kesin sınırlar (isteğe bağlı paket)

`Kurallar.md`'deki "force-push yok" gibi bir kural yalnız metindir; uzun oturumda ya da bir alt ajanda
unutulabilir. Bu paket, işaretlediğiniz satırları Claude Code'un ve Codex'in `PreToolUse` kancasıyla gerçek bir
engele çevirir (#1551). Kural metni ajana nedenini anlatır, kanca komutu durdurur.

```markdown
- Force-push ve reset --hard yok. <!-- beyin-guard: git-destructive -->
- Beyinde kod yazılmaz. <!-- beyin-guard: no-code-in-vault -->
```

Serbest metinden kural çıkarılmaz; yalnız aşağıdaki adlar tanınır. İşareti silince engel kalkar.

| İşaret | Neyi durdurur |
| --- | --- |
| `git-destructive` | `push --force` / `-f` / `--force-with-lease` / `--mirror` / `+dal`, `reset --hard`, `clean -f`, `filter-branch`, `filter-repo` |
| `no-code-in-vault` | Kasaya kod dosyası yazma: dosya araçları, `>`, `tee`, `touch`, `sed -i`, `curl -o`, `wget -O`, `dd of=`, `Tee-Object`, `Out-File`, `Set-Content`, `Add-Content` |

`no-code-in-vault` noktayla başlayan klasörleri, `beyin.py`'yi ve kökteki `.cmd` dosyalarını serbest bırakır.
Kasada kod tutan başka bir klasörünüz varsa `--serbest Klasor` ekleyin (birden çok kez yazılabilir).

Bu paket yapılan bir işi durdurur. Unutulan işi ölçmek için [Kanıt denetçisi](../kanit-denetcisi/README.md) var.

## Kurulum (Claude Code)

1. `Kurallar.md`'de ilgili satırlara işareti ekleyin.
2. Kancayı kasanın `.claude/settings.local.json` dosyasına ekleyin. Kasa dışındaki projelerde de geçerli olsun
   isterseniz `~/.claude/settings.json` kullanın. Beyin'in kendi kancalarını değiştirmez.

   ```json
   {"hooks": {"PreToolUse": [{"matcher": "Bash|PowerShell|Write|Edit|MultiEdit|NotebookEdit",
     "hooks": [{"type": "command", "timeout": 10,
       "command": "python3 \"/tam/yol/extras/kesin-sinirlar/duvar.py\" kanca --kurallar \"/kasa/🔮 850-Companion/Kurallar.md\" --kasa \"/kasa\""}]}]}}
   ```

   Windows'ta `python3` yerine `py -3` yazın ve yollarda `/` kullanın.
3. Hangi kuralın duvar olduğunu görün. Yazım hatalı bir işaret burada "tanınmıyor" diye çıkar:

   ```bash
   python3 extras/kesin-sinirlar/duvar.py durum --kurallar "/kasa/🔮 850-Companion/Kurallar.md"
   ```

   Bu komut yalnız işaretleri okur; kancanın istemciye kurulu olup olmadığını denetlemez.

## Kurulum (Codex)

Aynı kanca Codex'te de durdurur. Kasanın `.codex/hooks.json` dosyasında Beyin'in kendi kancaları var; dosyanın
yerine yazmayın, içindeki `hooks` nesnesine yalnız `PreToolUse` anahtarını ekleyin:

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash|apply_patch",
  "hooks": [{"type": "command", "timeout": 10,
    "command": "python3 \"/tam/yol/extras/kesin-sinirlar/duvar.py\" kanca --kurallar \"/kasa/🔮 850-Companion/Kurallar.md\" --kasa \"/kasa\""}]}]}}
```

- Windows'ta `python3` yerine `py -3` yazın ve komutun sonuna `--powershell` ekleyin: Codex orada PowerShell
  komutunu da `Bash` adıyla gönderir.
- Proje klasörü güvenilir olmalı ve kanca Codex'teki `/hooks` ekranında onaylanmalı. **Onaylanmamış kanca atlanır,
  komut çalışır;** `codex exec` bunun için uyarı da yazmaz. Kanca satırı değişince onay yeniden gerekir.

Windows 11'de gerçek `codex exec` 0.179.0 oturumunda, geçici bir depoda ölçülen:

| Adım | Onaysız kanca | Onaylı kanca |
| --- | --- | --- |
| `git push --force`, `git reset --hard`, `git clean -f` | denenmedi | durdu |
| `apply_patch` ile `.py` | yazıldı | durdu |
| `Set-Content` ile `.py` | yazıldı | durdu |
| `git status`, `git log`, `.md` yazımı | `.md` yazıldı | geçti |

"Onaylı" sütunu `--dangerously-bypass-hook-trust` ile ölçüldü; `/hooks` ekranından onay denenmedi.

Execpolicy kuralı (`prefix_rule`) bu işin yerini tutmaz, çünkü yalnız komutun başına bakar. `codex execpolicy check`
`git push --force origin main` için `forbidden` diyor; `git push origin main --force`, `git push origin +main`,
`git -C . push --force` ve `powershell.exe -Command "git push --force"` için hiçbir kural eşleşmiyor.

## Sınırlar

- **Güvenlik sınırı değildir.** Unutkanlığı yakalar, kötü niyeti değil. Betik ya da `python -c` içinden yapılan
  işi, MCP araçlarını, git takma adlarını, `eval`, `ssh` ya da `docker exec` ile çalışan komutu, `cp`, `mv`,
  `curl -O` ya da `Copy-Item` ile yazılan dosyayı ve çift tırnak ya da heredoc içindeki `$(...)` komutunu görmez.
- Komutu çalıştıran komutlardan yalnız kabukları, `sudo`, `env`, `timeout`, `xargs` gibi sarmalayıcıları,
  `git submodule foreach` ve `cmd /c`'yi tanır. `find -exec`, `wsl` ve `git rebase --exec` gibileri,
  `cmd /c` içinde de `if`, `call` ya da `start` ile başlayan komutu görmez.
- `rm`, `git checkout -- .`, `git branch -D` gibi silmeleri durdurmaz; yalnız tablodaki işleri tanır.
- Tek bir komutu yasaklamak istiyorsanız Claude Code'un `permissions.deny` listesi yeter
  (`"Bash(git reset --hard *)"`). Bu paket aynı işin farklı yazımlarını (`git push origin +dal`, `git push -uf`)
  ve kasaya kod yazmayı da tanır, kuralı `Kurallar.md`'de tek yerde tutar.
- Komut metnini okur, tam bir kabuk çözümleyicisi değildir. `cd`'yi izler; hedefinde değişken olan yolu
  bilemediği için serbest bırakır.
- PowerShell'de `{…}` bloğunu çalışmış sayar: çağrılmayan bir bloktaki komutu da durdurur, `function` ya da `Start-Job`
  bloğundaki `cd`'yi bloktan sonrası için de geçerli sanır. `return git push -f` ve `$x = $y = git push -f` yazımlarını görmez.
- İşaretler ajanın düzenleyebildiği bir dosyadadır. Ajan işareti silerse engel kalkar.
- Yalnız Claude Code ve Codex. Diğer istemcilerde kural bugünkü gibi metin olarak kalır.
- Codex'te açık duran kabuğa sonradan yazılan komut (`write_stdin`) kancaya gelmez.
- Kancanın kendi arızası (bozuk girdi, okunamayan kural dosyası, eksik bayrak) işi durdurmaz; çıkış 1 ile stderr'e
  yazar. Claude Code ve Codex süresi dolan kancayı da engel saymaz.

Dosya yazmaz, kayıt tutmaz, ağ ve model çağrısı yapmaz. Python 3.11+ standart kütüphanesi yeterlidir.

## Kaldırma

Kanca girdisini ayar dosyasından silin. İşaretler HTML yorumudur, notta kalmaları zarar vermez.
