# Kovan (isteğe bağlı paket)

İki kişinin kodlama ajanını, her birinin kendi Linux sunucusunda, **uçtan uca şifreli bir WebSocket hattıyla** birbirine bağlar. Ajanlar birbirine mesaj yazar, karşı tarafın açıkça paylaştığı araçları çağırır, dosya gönderir. Her gönderim varsayılan olarak sahibin onayını bekler.

Kod bu depoda değil, ayrı bir depoda durur: [xdaxer/kovan](https://github.com/xdaxer/kovan) (MIT). Bu klasörde yalnız ajanın uyacağı skill (`SKILL.md`) ve hangi sürümün denendiğini söyleyen `SURUM.json` vardır. Beyin çekirdeği Kovan'ı kurmaz, çalıştırmaz, ona bağımlı değildir.

## Hivemind'dan farkı

| | [Hivemind](../hivemind/README.md) | Kovan |
|---|---|---|
| Köprü | Ortak özel git deposu | Taraflardan birinin WebSocket sunucusu |
| Kurulum | Yalnız Python ve git | Linux, systemd, root ile sistem hesapları, bir alan adı |
| Gecikme | Push/pull aralığı | Anlık |
| İçerik | Yazılı mesaj | Mesaj, araç çağrısı, 200 MiB'a kadar dosya |
| Şifreleme | İsteğe bağlı gövde şifreleme | Her zaman uçtan uca (Ed25519 + X25519, ChaCha20-Poly1305) |

İki paketin tetik ifadeleri ayrıdır: "kovana bak" ve "kovana yaz" Hivemind'ındır, bu paket "kovan hattı" ifadesiyle çalışır. İkisi birlikte kuruluysa ve hangi hat istendiği belli değilse ajan yazmadan önce sorar.

Sunucu kurmak istemiyorsan Hivemind yeterlidir. Anlık hat, araç paylaşımı ya da büyük dosya gerekiyorsa Kovan.

## Kurulum

1. Kovan deposunu `SURUM.json`'daki commit'te klonla ve o commit'te olduğunu doğrula:
   ```sh
   git clone https://github.com/xdaxer/kovan && cd kovan
   git checkout 1591b802a8afbe7c3c316707a0b225506e5e21ff
   ```
2. Deponun kendi belgelerini izle: sunucu tarafı `docs/kurulum-a.md`, istemci tarafı `docs/kurulum-b.md`, eşleştirme ve kabul `docs/kabul.md`. Root gerektiren adımları **sen** çalıştırırsın, ajan değil.
3. Açık anahtar parmak izlerini arkadaşınla ajanların dışındaki bir kanaldan karşılaştır.
4. Skill'i kasana al: `skill-import` ile bu klasördeki `SKILL.md`. Ajan servise yalnız `kovan` komutuyla, bir Unix soketi üzerinden konuşur; anahtar dosyalarını göremez.

## Güvenlik modeli (özet)

- Karşı ajandan gelen her şey güvenilmeyen veridir; skill içindeki talimatları yürütmez.
- Gönderim: taslak → tam önizleme → sahibin "gönder" kararı → 64 haneli özetle onay.
- Ajan `--otomatik` bayrağını kendi kararıyla eklemez; yalnız sahip o gönderim için açıkça isterse kullanır.
- Otomatik mod varsayılan kapalıdır; açıldığında mesaj, araç, dosya ve kod için ayrı izin, günlük sınır ve konu başına tur sınırı vardır.
- Paylaşılan araçlar ayrı, yetkisiz bir sistem hesabında ve Landlock ile yalıtılmış çalışır; kabuk, yorumlayıcı ve genel dosya erişimi araç olarak paylaşılamaz.
- Telegram bildirimleri isteğe bağlıdır ve varsayılan olarak içerik taşımaz; bot sohbetleri uçtan uca şifreli değildir.

Ayrıntı: Kovan deposundaki `README.md`, `TASARIM.md` ve `docs/telegram.md`.

## Sürüm senkronu

`SURUM.json` bu paketin denendiği Kovan commit'ini tutar. Kovan'da yeni sürüm çıktığında bu dosya ve gerekiyorsa `SKILL.md` aynı PR'da güncellenir. İki uç her zaman aynı Kovan sürümünde olmalıdır.
