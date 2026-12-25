# OpenBot ile açık CLI kullanımı

OpenBot için otomatik hook yoktur. Ajana kasa yolunu oturumda söyle; ajan kasa kökünde şu iki
komutu çalıştırır (Windows'ta `python3` yerine `py -3`):

```sh
python3 beyin.py context "<soru>" --harness openbot --json
python3 beyin.py receipt --harness openbot --event-id "<tekil>" --summary "<özet>" --ref "<not-yolu>" --json
```

Bu kadarı tek başına yeterlidir. İlk komut notu bulup getiriyorsa bağlantı çalışıyor demektir.

## İsteğe bağlı çalışma alanı köprüsü

Köprü, ajanın klasörüne bu komutları anlatan kısa bir talimat yazar; hook kurmaz. Yalnız kendin
yönettiğin ve o sırada başka bir işlemin düzenlemediği yerel ajan klasöründe kullan.

```sh
python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --print-config
python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --install
```

İlk komut yalnız planı gösterir: değişecek dosyalar (`files`) ve alınacak yedekler (`backup_files`).
Birden çok ajan için `--project-root` tekrarlanabilir. Kurulum şunları yazar:

- `AGENTS.md` içinde işaretli bir blok
- `.agents/skills/beyin-v3/SKILL.md`
- `.claude/skills/beyin-v3/SKILL.md`

Bunlar kasa yolunu içermez, yalnız yolun özetini sahiplik işareti olarak taşır; ajan yolu yine
oturumda senden öğrenir. Kendi satırların değişmez. İlk kurulumda eklenen blok LF
kullanır; blok ve beceriler yenilenirken kendi LF veya CRLF biçimleri korunur.

**Yedekler:** Var olan `AGENTS.md` değişmeden önce aynı klasöre `AGENTS.md.bak` veya numaralı bir
kopya olarak yazılır, kaldırma da yeni bir yedek alır. Yedekler talimatlarının tam kopyasıdır;
klasörü paylaşmadan önce gözden geçir.

**Reddedilen yerler:** Kasanın içi, kasayı kapsayan klasörler, ev klasörü ve kök dizin gibi geniş
yerler, sembolik bağlantı veya junction içeren yollar. Senin düzenlediğin blok veya beceri dosyası
üzerine yazılmaz.

**Başka kasaya geçiş veya kasayı taşıma:** Yeni kasadan önce `--print-config --replace`, sonra
`--install --replace` çalıştır.

## Çevrimdışı veritabanı incelemesi

Gerekli değildir. OpenBot'un sağlayıcı, erişim ve yerleşik hafıza ayarını görmek istersen, elindeki
bağımsız bir SQLite yedeğini plana ver. Canlı veritabanının ana dosyasını tek başına kopyalama; WAL
içindeki işlemler kaybolabilir.

```sh
python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --print-config --openbot-db "<çevrimdışı-yedek.db>"
```

`db_status` değeri: verilmediyse `skipped`, dosya yoksa `absent`, okunduysa `ok`; WAL biçimi, yanında
günlük dosyası, 64 MiB üstü dosya, okurken değişme veya tanınmayan şemada `unavailable`. Dosya salt
okunur açılır, sorgu bellekteki kopyada çalışır.

Çıktı kasanın ek klasörler arasında olup olmadığını da söyler. Claude'da `Workspace only` modu
kullanıcı hook'larını sınırlar (`allowManagedHooksOnly`); hook'lar için `Full access` ve
`Use my Claude Code setup` ikisi birden gerekir. Yukarıdaki açık CLI komutları bu genişletmeyi
kendiliğinden gerektirmez. Sağlayıcının kendi köprüsü ayrı kurulur: [global köprü](GLOBAL-BRIDGE.md).

## Kaldırma ve eski sürüme dönme

```sh
python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --uninstall
```

- OpenBot'u tanımayan bir sürüme (3.19 ve öncesi) `rollback` yapmadan **önce** her ajan klasöründen,
  köprüyü kuran kasanın CLI'ı ile kaldır; eski CLI köprüyü tanımaz. Sonra `rollback` ve `sync`
  çalıştır. Notların ve makbuzların yerinde kalır.
- Makbuz kaynakta `harness: manual` ve `client: openbot` yazar. Eski sürüm onu `manual` olarak okur.
- Zaten geri döndüysen kasayı yeniden güncelleyip kaldırabilirsin. Elle temizlemek için `AGENTS.md`
  içinde `<!-- beyin-v3-openbot:start -->` satırından `<!-- beyin-v3-openbot:end -->` satırına kadar
  olan bölümü, bu iki satır dahil sil; sonradan eklediğin metni koru. İki `SKILL.md` dosyasını yalnız içinde `beyin-v3-openbot-skill`
  işareti varsa ve sen değiştirmediysen kaldır.
- Boş klasörler ve yedekler kalabilir.

Yazma hatasında köprü o işlemde değiştirdiği dosyaları geri yükler. Bilgisayar işlem sırasında
kapanırsa ajan klasöründe `.beyin-openbot.lock` kalabilir: başka köprü işlemi çalışmadığından emin
ol, dosyaları yedekleriyle karşılaştır, kilidi sil, planı yeniden kontrol edip komutu tekrarla.

OpenBot masaüstü uygulamasıyla, barındırılan sunucusuyla ve sağlayıcı hook'larıyla canlı deneme
yapılmadı; testler yalnız CLI'yı ve çalışma alanı dosyalarını kapsar.
