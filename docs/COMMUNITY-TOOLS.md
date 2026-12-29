# Topluluk araçları

Bu araçların bakımını sahipleri yapar. Beyin ekibi bunları desteklemez ve güvenliklerini doğrulamadı. Kasanı açmadan önce neyi okuyup nereye gönderdiklerini incele.

## Beyin (macOS)

[yigit2015/beyin-mac](https://github.com/yigit2015/beyin-mac) · MIT · macOS 26+ · üçüncü taraf, denetlenmedi

Notlarını ağ ve küre görünümünde sunar. Geliştiricisi salt okunur çalıştığını belirtiyor. [Okuma kurallarını](https://github.com/yigit2015/beyin-mac/blob/main/docs/UYUMLULUK.md) [Markdown sözleşmesiyle](v3/MARKDOWN.md) karşılaştır.

- Aracın README'si uygulamanın App Sandbox kullanmadığını (ağ erişimini macOS sınırlamaz) ve dağıtılan sürümün
  Apple tarafından onaylanmadığını (notarize edilmediğini) belirtir; güncel durumu orada kontrol et.

## Kovan (Linux)

[xdaxer/kovan](https://github.com/xdaxer/kovan) · MIT · Linux, systemd, Python 3.10+ · üçüncü taraf, denetlenmedi

Kendi Linux sunucularında çalışan iki kodlama ajanını şifreli bir WebSocket hattıyla konuşturur: mesaj, izin verilen
araç çağrısı, dosya. avenoxbeyin kodunu içermez ve vault'u kendiliğinden okumaz; isteğe bağlı otomatik modda kasa yolu
verirsen ajan kasayı salt okunur görür ve okuduğu karşı tarafa giden yanıta geçebilir.

- Kurulum root ister; taraflardan birinde herkese açık bir alan adı ve web sunucusu gerekir. Yalnız Python ve git ile
  çalışan yol için depodaki [Hivemind paketi](../extras/hivemind/README.md) var.
- Uçtan uca şifreleme aracın kendi iddiasıdır. README'si bu şifreleme düzeninin projeye özgü olduğunu ve bağımsız
  olarak denetlenmediğini söyler. Sınırlarını kurmadan önce aynı README'nin güvenlik bölümünden oku.

## Yanıtay

[fariskaya/yanitay](https://github.com/fariskaya/yanitay) · MIT · Python 3.11+ (Beyin kasasıyla) · üçüncü taraf, denetlenmedi

"Kimden cevap bekliyorum, kime dönmeliyim?" listesini tutar. Kasadaki `kind: task` notlarını okur; yeni görevi ve
değişikliği `beyin.py task-create` ve `task-update` ile yazar. Mesaj göndermez, model çağırmaz.
[Okuma kurallarını](https://github.com/fariskaya/yanitay/blob/main/docs/UYUMLULUK.md) [Markdown sözleşmesiyle](v3/MARKDOWN.md) karşılaştır.

- Kişi adresleri ve temas zamanları kasada değil, kendi yerel veritabanında durur. Listeyi bir ajan okursa kişi ve iş
  adları o ajanın modeline gider.
- İsteğe bağlı mail ve WhatsApp bağlantıları yalnız sahte sunucularla sınandı. macOS'ta denenmedi.
- Aynı geliştiricinin [Yansı](https://github.com/fariskaya/yansi) aracı kuruluysa hatırlatma için üslup bilgisi ekler. Yansı
  kasayı okumaz, tek başına da çalışır.
