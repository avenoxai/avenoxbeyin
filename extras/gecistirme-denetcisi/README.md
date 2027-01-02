# Geçiştirme denetçisi (isteğe bağlı)

Claude Code bir arızayı “ana dalda da düşüyor” ya da “yeniden denedim, geçti” diye kapatırsa
bu `Stop` kancası nedenini sorabilir. Yargıç model nedeni yazılmış, araştırması süren veya
denemelere rağmen çözülememiş arızayı geçirir. Nedenin doğruluğunu sınayamaz.

## Kurmadan önce

- **Yanıttaki notlar da modele gidebilir.** Kanca son 6.000 karakterde arıza sözcüğü bulursa
  bu bölümü ve `istem.txt` dosyasını `claude -p --model opus` ile hesabınızdan gönderir.
  Yargıç araç kullanmaz, ayarlarınızı ve kancalarınızı yüklemez, oturumunu kaydetmez.
- **Her çağrı kotanızdan veya API hesabınızdan düşer.** Tur yanıtı bekler. “Hata yok” ve “0 failed”
  da çağrı yapabilir. Günlük sınır yoktur. Sözcük yoksa denetim de yoktur.
  İlk denemelerde bir çağrı yaklaşık 3 saniye sürdü. Süre ve ücret hesabınıza göre değişir.
- Bir kullanıcının Türkçe örneklerinde, istemi düzeltmek için kullanılmayan 17 durdurmanın
  12'si yerindeydi. Küçük model Opus ile yaklaşık üçte birinde anlaştı. İngilizce ölçülmedi.
- Betik taşınmışsa, `claude` bulunamazsa, 15 saniyede yanıt gelmezse veya sonuç anlaşılmazsa tur biter.
  `BEYIN_V3_SKIP=1` denetimi susturur. Alt ajanları ve Codex'i kapsamaz.

## Kurulum

Kasanın `.claude/settings.local.json` dosyasındaki `hooks` altında `Stop` listesine şu öğeyi ekleyin.
Beyin'in kancasını koruyun. Yolları değiştirin ve durum klasörünü kasa dışında tutun.
Windows'ta `python3` yerine `py -3` yazın ve yollarda `/` kullanın.
Git Bash yoksa `test -f … &&` bölümünü silin.

```json
{"hooks": [{"type": "command", "timeout": 20,
  "command": "test -f \"/tam/yol/extras/gecistirme-denetcisi/gecistirme.py\" && python3 \"/tam/yol/extras/gecistirme-denetcisi/gecistirme.py\" --durum \"/home/kullanici/.local/state/gecistirme\""}]}
```

Varsayılan `rapor` modu yalnız sayar. `olaylar.jsonl` içinde zaman, oturum kimliği, sonuç, mod
ve süre vardır. Yanıt metni yoktur. `dur` kayıtları için ilgili oturumu açıp cevaba bakın.
Kararlar yerindeyse komuta `--mod engelle` ekleyin. Kanca turu en çok bir kez geri çevirir.
Ajanın ek araştırması da kotadan düşer. `doctor` bunu “Başka kancalar” arasında gösterir.

Kaldırmak için eklediğiniz öğeyi ve `--durum` klasörünü silin.
