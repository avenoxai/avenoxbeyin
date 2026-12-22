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

- `rm`, `find -delete`, `find -exec rm`, `fd -x rm`, `shred`; `sudo`, `xargs`, `timeout`, `ssh ev`, `docker exec` ile gelenler dahil
- `git reset --hard`, `clean -f`, zorla push, uzak dalı silme (`push --delete`, `push origin :dal`), `branch -D`, `checkout -- / . / -f`, `restore`, `stash drop/clear`, `git rm`
- `systemctl stop/disable/mask`, `crontab -r`
- `DROP TABLE/DATABASE`, `DELETE FROM`, `TRUNCATE TABLE`

Serbest olanlar: `/tmp` altındaki belirli yollar, aynı komutta `mktemp`, `>`, `touch` ya da `cp` ile yaratılan
dosya (`touch` için dosya önceden yoksa), çöp kutusuna taşıma (`gio trash`, `trash-put`), `git rm --cached`, `git restore --staged`,
başka bir daldan dosya alma (`git checkout dal -- yol`), `/tmp` altındaki veritabanında SQL.

Yalnız yazı olarak geçen komut durmaz: commit mesajı, `grep` deseni, kabuk yorumu, dosyaya yazılan heredoc,
`echo "..."`, `gh ... --body "..."`, `betik.py --note "..."`. Bu bir izin listesidir (`METIN_PROGRAM`, `METIN_SECENEK`);
tanınmayan programın tırnaklı argümanı komut sayılır. Aynı yazı çalıştırılabilecek bir yere gidiyorsa
(`echo "rm x" | bash`, `ssh ev "rm x"`, `echo "rm x" > a.sh`, `cat <<E | bash`) yine durur.

## Kimin sözü sayılır

Yalnız kullanıcının yazdığı mesajlar (ajan çalışırken yazılanlar dahil) ve `AskUserQuestion` kartına verdiği cevaplar. Dökümde aynı `user`
türüyle duran sıkıştırma özeti, alt ajana yazılan istem, görev bildirimi, `system-reminder`,
yapıştırılmış içerik ve araç çıktısı sayılmaz; bunlar kullanıcının kendi cümlesi değildir. Büyük-küçük harf ve boşluk farkı önemsizdir, alıntı en az 4 harftir.

## Kurulum (Claude Code)

`.claude/settings.local.json` dosyasına ekleyin; Beyin'in kendi kancalarını değiştirmez:

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "timeout": 5,
  "command": "python3 /tam/yol/extras/silme-kapisi/kapi.py"}]}]}}
```

Bir komutun takılıp takılmadığını çalıştırmadan görmek için:

```bash
python3 extras/silme-kapisi/kapi.py --dene "git stash drop"
```

Kapıya takılacak işlemler `kapi.py` içindeki `KURALLAR` listesindedir.

## Sınırlar

- **Güvenlik sınırı değildir.** Dikkatsizliği yakalar, kötü niyeti değil. `python -c`, bir betiğin içi ya da
  başka bir araçla yapılan silmeyi görmez.
- Alıntı, cümlenin gerçekten yazıldığını kanıtlar; hedefin o cümlenin kapsamına girdiğini kanıtlamaz. "başla"
  gibi genel bir söz de kapıyı açar.
- Yalnız `Bash` aracı ve POSIX kabuk sözdizimi. PowerShell komutları denetlenmez.
- Komut metnine bakar: izin listesinde olmayan bir programa yazı olarak verilen `rm` de durdurulabilir (`awk '/git clean -f/'`).
  Heredoc ile dosyaya yazılıp sonra çalıştırılan betiğin içini görmez.
- `cd` komutunun başarılı olduğunu varsayar; `cd /tmp/yok; rm -rf x` serbest geçer.
- `claude -p` isteminin kökeni dökümde yazmaz ve kullanıcı sözü sayılır. Oturumu bir betik ya da başka bir ajan
  başlattıysa sözü de o vermiş olur.
- Dökümün alan adları Claude Code'un belgelenmiş sözleşmesi değildir. Özet ya da alt ajan işaretinin adı değişirse o
  metinler kullanıcı sözü sayılmaya başlar.
- Alt ajanın aldığı istem kullanıcı sözü sayılmaz. Alt ajan alıntı yapamıyorsa silme işini ana oturuma bırakmalıdır.
- Kancanın kendi arızası komutu durdurmaz. Alıntı verildiği hâlde döküm okunamıyorsa komut durur.

Dosya yazmaz, kayıt tutmaz, ağ ve model çağrısı yapmaz. Python 3.11+ standart kütüphanesi yeterlidir.

## Kaldırma

Kanca satırını `settings.local.json` dosyasından silin.
