# Silme kapısı (isteğe bağlı)

Claude Code'un Bash aracında geri alınması zor bir komuttan önce ajan durur.
İsteğinizi yeniden okuyup komutun başına sizin sözünüzü eklemesi gerekir.

```bash
KULLANICI_SOZU='kullanmadığım eski kopyaları sil' rm -r ~/yedek-kopya
```

Kanca oturumda bu sözü bulamazsa komut çalışmaz. Alıntı en az dört harf ve tam sözcükler
içermelidir. “Yedekleri silme” içinde “yedekleri sil” geçmez. Boşluk, büyük harf ve
kıvrık tırnak farkı önemsizdir. I, İ, ı ve i aynı sayılır.

**Bu bir güvenlik sınırı değildir.** Alıntı, hedefin doğru olduğunu kanıtlamaz.
“Başla” veya “yedekleri” gibi genel bir söz yetebilir. Ajan aynı alıntıyı tekrar kullanabilir.
Yalnız onay kartı istiyorsanız Claude Code'un `permissions.ask` listesi yeterlidir.

## Kurulum

Kasadaki `.claude/settings.local.json` dosyasına ekleyin. `PreToolUse` varsa yalnız yeni öğeyi
listeye ekleyin. İki yolu da değiştirin. Windows'ta `python3` yerine `py -3` yazın.
Git Bash yoksa `test -f … &&` bölümünü silin, PowerShell bu yazımı çalıştırmaz.

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "timeout": 5,
  "command": "test -f \"/tam/yol/extras/silme-kapisi/kapi.py\" && python3 \"/tam/yol/extras/silme-kapisi/kapi.py\""}]}]}}
```

`python3 extras/silme-kapisi/kapi.py --dene "git stash drop"` komutu çalıştırmadan kararı gösterir.
Python 3.11+ yeterlidir. Kanca kayıt tutmaz, ağ veya model kullanmaz. Kaldırmak için eklediğiniz öğeyi silin.

## Hangi işlemlerde durur

- `rm`, `find -delete`, `find -exec rm`, `fd -x rm`, `shred`, `gio trash --empty`, `trash-empty`.
  Çöpe taşımak serbesttir. `sudo`, `xargs`, `timeout`, `ssh` ve `docker exec` içindeki komutlara da bakar.
- Git'te zorla gönderme, uzak dalı silme, `reset --hard`, `clean -f`, `branch -D`, `worktree remove --force`,
  yerel değişikliği atan `checkout`, `switch -f`, `restore`, `stash drop`, `stash clear` ve `git rm`.
  `git rm --cached`, `restore --staged` ve başka daldan dosya alma serbesttir.
- `systemctl stop`, `disable`, `mask`, `crontab -r` ve cihaza yazan `dd`.
- `DROP TABLE`, `DROP DATABASE`, `DELETE FROM`, `TRUNCATE TABLE`. Ayrıca `psql`, `mysql`, `mariadb`
  ve `duckdb` içinde ifade başındaki `DROP SCHEMA` ve `TRUNCATE`.
- Bash içinden çağrılan `powershell`, `pwsh` ve `cmd` ile silme (`Remove-Item`, `del`, `rd` gibi).
  `-WhatIf` geçer. Ayrı PowerShell aracını ve `[IO.File]::Delete` çağrısını görmez.

`rm` ve `find` için yerel `/tmp` altındaki belirli yollar ve aynı komutta oluşturulan dosyalar serbesttir.
`touch`, `cp`, `>>` veya koşullu `>` ile yazılan dosya önceden varsa kanca yine durur.
Geçici SQLite dosyasındaki işlem ve `/tmp` altında tam yolla verilen Git çalışma ağacını kaldırma geçer.

## Sınırlar

- Yalnız kendi mesajlarınız, tur sırasında yazdıklarınız ve `AskUserQuestion` cevaplarınız sayılır.
  Yapıştırılan bloklar, editör ekleri, bildirimler, özetler, araç çıktıları ve alt ajan istemleri sayılmaz.
  Eğik çizgi komutu, araç reddi açıklaması ve kapanmamış `<ad-soyad>` etiketi sonrası da sayılmaz.
  Döküm biçimi değişirse alıntı doğrulanamayabilir. İsteği ana oturumda düz mesaj olarak yazın.
- `claude -p` isteminde yazar bilgisi yoktur. `claude --bg` ilk istemini ajan yazsa da sizden gelmiş görünebilir.
- Commit mesajı ve `grep` deseni geçer, `echo "rm x" | bash` durur. Tanınmayan programa yazı olarak
  verilen komut da durabilir. Betik içini, MCP'yi, `unlink`, `rsync --delete`, `wsl` ve `git reset --har`
  gibi kısaltılmış seçenekleri görmez.
- `gtimeout`, `caffeinate`, `lxc exec`, `adb shell`, `docker run`, `truncate` ve `>` ile boşaltma
  kapsam dışındadır. `git checkout klasor` sonunda `/` yoksa geçebilir. `/tmp` altına taşınan
  eski dosya da geçici sayılır.
- `cd` başarılı sayılır. Geçici klasördeki bağlantıları, koşul dallarındaki tüm değişkenleri ve
  `source` ile değişen yolları izlemez. Tam liste için `kapi.py` içindeki `KOMUTLAR` tablosuna bakın.
- Betik taşınmış veya silinmişse, süre aşılırsa ya da kanca arızalanırsa komut
  denetlenmeden çalışır. Alıntı verilip döküm okunamazsa komut durur.
