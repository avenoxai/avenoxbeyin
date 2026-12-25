# Günlük komutlar

Bu işlerin çoğunu ajanına söyleyerek de yaptırabilirsin. Terminalde komutları **not klasöründe** çalıştır (`cd ~/Beynim`). Windows'ta `python3` yerine `py -3` yaz.

| Ne istiyorsun? | Komut |
| --- | --- |
| Beyin çalışıyor mu? | `python3 beyin.py doctor` |
| Bugün ne yaptık, ne bekliyor? | `python3 beyin.py recap` |
| Bu hafta ne oldu? | `python3 beyin.py hafta` |
| Notlarımda ara | `python3 beyin.py context "örnek projede hangi dil"` |
| Yeni ya da değişen notları hemen tanıt | `python3 beyin.py sync` |
| Yeni sürüm var mı, kur | `python3 beyin.py update --check`, sonra `python3 beyin.py update` |
| Son güncellemeyi geri al (yalnız bir sürüm) | `python3 beyin.py rollback` |
| Tarayıcıda bak | `python3 beyin.py web ac` ([ayrıntı](WEB.md)) |
| Kaynak yakalama kısayolunu kur | `python3 beyin.py yakala kur` ([ayrıntı](YAKALA.md)) |
| Başka bir proje klasörünü Beyin'e bağla | `python3 beyin.py kapi kur` ([ayrıntı](KAPI.md)) |
| Terminale `beyin` yazınca Claude Code açılsın | `python3 beyin.py launcher install --default claude --add-path` ([ayrıntı](../../SETUP-V3.md#terminalden-beyin-ile-açma)) |
| Ayarları gör | `python3 beyin.py preferences` ([hepsi](PREFERENCES.md)) |
| Beyin'i nasıl kaldırırım? (yalnız anlatır) | `python3 beyin.py kaldir` ([adımlar](../../README.md#kaldırma)) |

Hiç güncelleme yapmadıysan `rollback` ilk kurulumu geri alır, yani Beyin'i kaldırır. Terminalde önce sorar. Notların kalır.

## Sık kullanılan ayarlar

| Ayar | Komut |
| --- | --- |
| Daha seyrek kontrol, daha az bağlam | `python3 beyin.py preferences --profile economical` |
| Varsayılana dön | `python3 beyin.py preferences --profile normal` |
| Bu addaki klasörler aranmasın | `python3 beyin.py preferences --index-exclude-dir Danışanlar`, sonra `python3 beyin.py sync` |

## Bir not bulunamıyorsa

1. `python3 beyin.py sync` çalıştır ve uyarı varsa oku.
2. Not `Müşteriler`, `Finans`, `Özel` gibi bir klasördeyse ya da `visibility: private` taşıyorsa bilerek aranmaz. [Gizlilik](../../README.md#gizlilik)
3. Notta geçen bir sözcükle yeniden ara. Arama anlamı değil sözcükleri eşleştirir.

## Bir şey ters giderse

- **Kasanın klasör adını değiştirdiysen** eski adını geri ver. Yeni ad kalacaksa `python3 beyin.py update --rebind-state` çalıştır ([ayrıntı](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)).
- **Güncelleme yarıda kesildiyse** `python3 beyin.py recover` çalıştır.
- **Güncelleme "değişmiş" ya da "silinmiş" dosya sayıp durduysa** Beyin'in bir dosyası elle değiştirilmiş ya da silinmiştir. `python3 beyin.py update --restore-changed` değiştirdiğin halin kopyasını saklar, kurulu metni geri koyar.
- **Başka bir hata varsa** ajanına "beyin-doktor ile kontrol et" de.

Bir komutun seçenekleri: `python3 beyin.py update --help`. Kısa liste: `python3 beyin.py --help`, bütün komutlar: `python3 beyin.py --help --tum` · geliştirici ayrıntıları: [QUICKSTART](QUICKSTART.md).
