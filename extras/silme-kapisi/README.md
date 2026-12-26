# Silme kapısı (isteğe bağlı paket)

"Silmeden önce sor" yazılı bir kuraldır; uzun oturumda unutulabilir ya da "eski kopyaları sil" isteği
fazla geniş yorumlanabilir. Bu paket o kuralı bir Claude Code `PreToolUse` kancasına çevirir (#1551).

Ajan geri alınması zor bir komut çalıştırmak isteyince kanca durdurur ve kullanıcının o işi isteyen
cümlesini aynen ister. Ajan cümleyi komutun başına yazıp yeniden dener:

```bash
KULLANICI_SOZU='kullanmadığım eski kopyaları sil' rm -r ~/yedek-kopya
```

Kanca cümleyi oturum dökümünde arar. Kullanıcı böyle bir şey yazmadıysa komut yine çalışmaz. "Emin misin?"
sorusuna ajan her zaman evet diyebilir; gerçek bir cümle göstermek için isteği yeniden okuması gerekir.

## Neyi durdurur

- `rm`, `find -delete`, `find -exec rm`, `fd -x rm`, `shred`; `sudo`, `xargs`, `timeout`, `ssh ev`, `docker exec`, `docker-compose exec` ile gelenler dahil
- `git reset --hard`, `clean -f`, zorla push (`--mirror` dahil), uzak dalı silme (`push --delete`, `push origin :dal`), `branch -D`, `worktree remove --force` (`/tmp` altındaki tam yol serbest), `checkout -- / . / -f`, `checkout dosya` (dosya bu makinede duruyorsa), `switch -f`, `restore`, `stash drop/clear`, `git rm`; `--dry-run` serbesttir
- `systemctl stop/disable/mask`, `crontab -r`, diske yazan `dd` (`of=/dev/sda`)
- `DROP TABLE/DATABASE`, `DELETE FROM`, `TRUNCATE TABLE`; `psql`, `mysql`, `mariadb` ve `duckdb` ile, ifadenin başındaysa `DROP SCHEMA` ve `TABLE` yazılmamış `TRUNCATE` da
- `powershell` ya da `pwsh` ile `-Command` içinde ya da borudan gelen `Remove-Item`, `del`, `rd`, `Clear-Content`; `-WhatIf` ve geçici klasör serbesttir
- `cmd /c` ya da `cmd /k` ile gelen `del`, `erase`, `rd`, `rmdir` ve bu listedeki öteki komutlar
- çöp kutusunu boşaltma: `gio trash --empty`, `trash-empty`

Komut önce sözcüklere ayrılır (`kabuk.py`), kural program adına ve argümanlara bakar. `$(...)`, ters tırnak ve tırnaksız
heredoc içindeki komutlar ayrıca denetlenir.

Serbest olanlar: `rm` ve `find` için bu makinede `/tmp` altındaki belirli yollar (değeri bilinmeyen değişken ya da `ssh`
ile uzak makine olunca değil), aynı komutta `mktemp`, `>`, `>>`, `touch` ya da `cp` ile yaratılan dosya (`>>`, `touch`, `cp` ve koşula bağlı `>` için dosya önceden yoksa), çöp kutusuna taşıma (`gio trash`, `trash-put`), `git rm --cached`, `git restore --staged`,
başka bir daldan dosya alma (`git checkout dal -- yol`), `sqlite3` ile `/tmp` altındaki veritabanında SQL.

Yalnız yazı olarak geçen komut durmaz: commit mesajı, `grep` deseni, kabuk yorumu, dosyaya yazılan heredoc,
`echo "..."`, `gh ... --body "..."`, `betik.py --note "..."`. Bu bir izin listesidir (`METIN_PROGRAM`, `METIN_SECENEK`);
tanınmayan programın tırnaklı argümanı komut sayılır. Aynı yazı çalıştırılabilecek bir yere gidiyorsa
(`echo "rm x" | bash`, `ssh ev "rm x"`, `echo "rm x" > a.sh`, `cat <<E | bash`) yine durur.

## Kimin sözü sayılır

Yalnız kullanıcının yazdığı mesajlar (ajan çalışırken yazılanlar dahil) ve `AskUserQuestion` kartına verdiği cevaplar. Bu bir
izin listesidir: kaydın rolü `user`, kökeni (`origin`) `human`, bloğu `text` olmalıdır. Sıkıştırma özeti, alt ajana yazılan
istem, görev bildirimi, başka oturumun mesajı ve araç çıktısı bu yüzden sayılmaz. Mesajın içine eklenen `system-reminder`,
`ide_selection`, yapıştırılmış içerik gibi bloklar da çıkarılır.

Alıntı tam sözcüklerle eşleşir: "yedekleri silme" diyen mesaj `yedekleri sil` alıntısını doğrulamaz. Büyük-küçük harf ve
boşluk farkı önemsizdir (I, İ, ı ve i aynı sayılır), alıntıda en az 4 harf bulunmalıdır.

## Kurulum (Claude Code)

`.claude/settings.local.json` dosyasına ekleyin; Beyin'in kendi kancalarını değiştirmez:

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "timeout": 5,
  "command": "python3 \"/tam/yol/extras/silme-kapisi/kapi.py\""}]}]}}
```

Dosyada `PreToolUse` listesi zaten varsa yalnız `{"matcher": "Bash", ...}` öğesini o listeye ekleyin; aynı adlı ikinci bir
anahtar öncekini etkisiz bırakır. Windows'ta `python3` yerine `py -3` yazın.

Bir komutun takılıp takılmadığını çalıştırmadan görmek için:

```bash
python3 extras/silme-kapisi/kapi.py --dene "git stash drop"
```

Hangi programın nasıl denetlendiği `kapi.py` içindeki `KOMUTLAR` tablosundadır.

## Sınırlar

- **Güvenlik sınırı değildir.** Dikkatsizliği yakalar, kötü niyeti değil. `python -c`, bir betiğin içi ya da
  MCP aracı gibi başka bir araçla yapılan silmeyi görmez. Yalnız Claude Code'da çalışır.
- `gtimeout`, `caffeinate`, `lxc exec`, `adb shell` ve `wsl` arkasındaki komut denetlenmez.
- `unlink`, `truncate`, `>` ile boşaltma, `rsync --delete`, `docker run ... rm` ve `git checkout klasor` (`--` ya da sondaki `/` olmadan) listede
  yoktur, durmaz. `mv` ile `/tmp` altına taşınan dosya da artık geçici sayılır.
- Süresi dolan kanca komutu durdurmaz (yukarıdaki `timeout`).
- Bir kez geçen alıntı aynı oturumda başka bir komut için yeniden kullanılabilir.
- Kullanıcının sözünü aramak yerine yalnız onay kartı çıksın isterseniz Claude Code'un `permissions.ask` listesi yeter.
- Alıntı, cümlenin gerçekten yazıldığını kanıtlar; hedefin o cümlenin kapsamına girdiğini kanıtlamaz. "başla"
  gibi genel bir söz de kapıyı açar. "yedekleri silme" yazan bir mesajdan alınan `yedekleri` sözü de açar.
- Yalnız `Bash` aracı ve POSIX kabuk sözdizimi. PowerShell aracının komutları denetlenmez; `Bash` içindeki
  `powershell -Command` metninde ifadenin başındaki silme komutlarına bakılır, `[IO.File]::Delete` görülmez.
- Komut metnine bakar: izin listesinde olmayan bir programa yazı olarak verilen `rm` de durdurulabilir (`awk '/git clean -f/'`).
  Heredoc ile dosyaya yazılıp sonra çalıştırılan betiğin içini görmez.
- `if`/`case` dallarını sırayla okur; dallar arasındaki değişken ve `cd` farkını izlemez.
- `cd` komutunun başarılı olduğunu varsayar; `cd /tmp/yok; rm -rf x` serbest geçer. `/tmp` altındaki sembolik bağlantıyı
  ve `source` ile yüklenen dosyanın değişkenleri değiştirmesini izlemez.
- `claude -p` isteminin kökeni dökümde yazmaz, kullanıcı sözü sayılmaz: betikle başlatılan oturumda kapı alıntıyla açılmaz.
- `claude --bg` ile açılan oturumun ilk istemi dökümde kullanıcı sözü gibi görünür. Oturumu bir ajan açtıysa istemi de o
  yazmıştır ve kapı bunu ayırt edemez.
- Eğik çizgi komutuna yazılan argüman ve bir aracı reddederken yazılan açıklama sayılmaz. Mesajda kapanmayan `<ad-soyad>`
  biçimli bir etiket varsa sonrası da sayılmaz. Bu durumlarda kullanıcı sözü düz mesaj olarak yeniden yazar.
- Dökümün alan adları Claude Code'un belgelenmiş sözleşmesi değildir. `origin` ya da `answers` adı değişirse alıntılar
  reddedilir; kapı yanlışlıkla açılmaz.
- Alt ajanın aldığı istem kullanıcı sözü sayılmaz. Alt ajan alıntı yapamıyorsa silme işini ana oturuma bırakmalıdır.
- Kancanın kendi arızası komutu durdurmaz; çıkış kodu 1 olduğu için uyarı görünür. Alıntı verildiği hâlde döküm okunamıyorsa komut durur.

Dosya yazmaz, kayıt tutmaz, ağ ve model çağrısı yapmaz. Python 3.11+ standart kütüphanesi yeterlidir.

## Kaldırma

Kanca satırını `settings.local.json` dosyasından silin.
