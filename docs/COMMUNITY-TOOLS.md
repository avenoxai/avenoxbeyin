# Topluluk araçları

Bu sayfadaki araçlar üçüncü taraf topluluk araçlarıdır; yapımı ve bakımı sahiplerine aittir. avenoxbeyin projesi
bunları desteklemez, güvenlik açısından denetlemez ve davranışlarını doğrulamaz. Listede yer almak bir onay ya da
öneri değildir. Kurmadan önce kendin incele.

Ekleme ölçütü: araç vault'u okuyorsa [Markdown sözleşmesine](v3/MARKDOWN.md) göre okur, belirli klasörlerin var
olduğunu varsaymaz. Her araç iddialarını kendi deposunda nasıl doğrulayacağını gösterir.

## Beyin (macOS)

[yigit2015/beyin-mac](https://github.com/yigit2015/beyin-mac) · MIT · macOS 26+ · üçüncü taraf, denetlenmedi

Vault'u ağ, küre ve genel bakış olarak gösteren salt okunur bir uygulama. avenoxbeyin kodunu içermez ve çalıştırmaz.

- Okuma kuralları için [MARKDOWN.md](v3/MARKDOWN.md)'yi esas alır; neyi okuyup neyi atladığı:
  [docs/UYUMLULUK.md](https://github.com/yigit2015/beyin-mac/blob/main/docs/UYUMLULUK.md).
- Vault'a yazmadığı ve ağa çıkmadığı söylenir. Bu iddialar bağımsız olarak denetlenmedi; kendin
  [`Scripts/verify_offline.sh`](https://github.com/yigit2015/beyin-mac/blob/main/Scripts/verify_offline.sh) ile
  kontrol edebilirsin.
- Aracın README'si uygulamanın App Sandbox kullanmadığını (ağ erişimini macOS sınırlamaz) ve dağıtılan sürümün
  Apple tarafından onaylanmadığını (notarize edilmediğini) belirtir; güncel durumu orada kontrol et.
- Klasör sözleşmesi [#478](https://github.com/avenoxai/avenoxbeyin/issues/478)'de tartışılıyor; sözleşme değişirse
  uyum aracın sahibinin sorumluluğundadır.
- Sorunlar için: [beyin-mac issues](https://github.com/yigit2015/beyin-mac/issues).

## Kovan (Linux)

[xdaxer/kovan](https://github.com/xdaxer/kovan) · MIT · Linux, systemd, Python 3.10+ · üçüncü taraf, denetlenmedi

Kendi Linux sunucularında çalışan iki kodlama ajanını şifreli bir WebSocket hattıyla konuşturur: mesaj, izin verilen
araç çağrısı, dosya. avenoxbeyin kodunu içermez ve vault'u kendiliğinden okumaz; isteğe bağlı otomatik modda kasa yolu
verirsen ajan kasayı salt okunur görür ve okuduğu karşı tarafa giden yanıta geçebilir.

- Kurulum root ister; taraflardan birinde herkese açık bir alan adı ve web sunucusu gerekir. Yalnız Python ve git ile
  çalışan yol için depodaki [Hivemind paketi](../extras/hivemind/README.md) var.
- Uçtan uca şifreleme aracın kendi iddiasıdır. README'si bu şifreleme düzeninin projeye özgü olduğunu ve bağımsız
  olarak denetlenmediğini söyler. Sınırlarını kurmadan önce aynı README'nin güvenlik bölümünden oku.
- Testleri ağ istemez ve iki gerçek süreci yerel bağlantıda konuşturur; komutu README'nin geliştirme bölümünde.
- Sorunlar için: [kovan issues](https://github.com/xdaxer/kovan/issues).
