# Günlük komutlar

Bu işlerin çoğunu ajanına söyleyerek de yaptırabilirsin. Terminalde komutları **not klasöründe** çalıştır (`cd ~/Beynim`). Windows'ta `python3` yerine `py -3` yaz.

| Ne istiyorsun? | Komut |
| --- | --- |
| Notlarımda ara | `python3 beyin.py ara "örnek projede hangi dil"` |
| Bugün ne yaptık, ne bekliyor? | `python3 beyin.py bugün` |
| Yeni ya da değişen notları hemen tanıt | `python3 beyin.py eşitle` |
| Beyin çalışıyor mu? | `python3 beyin.py doktor` (her ayrıntı için `--human` ekle) |
| Yeni sürüm var mı, kur | `python3 beyin.py güncelle --check`, sonra `python3 beyin.py güncelle` |
| Son güncellemeyi geri al (yalnız bir sürüm) | `python3 beyin.py rollback` |
| [Şifreli yedek](BACKUP.md#şifreli-git-yedeği) kapsamına bak | `python3 beyin.py yedek kapsam` |
| Tarayıcıda bak | `python3 beyin.py web ac` ([ayrıntı](WEB.md)) |
| Kaynak yakalama kısayolunu kur | `python3 beyin.py yakala kur` ([ayrıntı](YAKALA.md)) |
| Başka bir proje klasörünü Beyin'e bağla | `python3 beyin.py kapi kur` ([ayrıntı](KAPI.md)) |
| Terminale `beyin` yazınca Claude Code açılsın | `python3 beyin.py launcher install --default claude --add-path` ([ayrıntı](../../SETUP-V3.md#terminalden-beyin-ile-açma)) |
| Ayarları gör | `python3 beyin.py ayarlar` ([hepsi](PREFERENCES.md)) |
| Beyin'i nasıl kaldırırım? (yalnız anlatır) | `python3 beyin.py kaldir` ([adımlar](../../README.md#kaldırma)) |

Türkçe harf kullanmadan da yazabilirsin: `bugun`, `esitle`, `guncelle`. Eski adlar da çalışır: `context`, `recap`, `sync`, `doctor`, `update`, `preferences`. Belgelerde ve ajanının yazdıklarında bunları görürsün.

Hiç güncelleme yapmadıysan `rollback` ilk kurulumu geri alır, yani Beyin'i kaldırır. Terminalde önce sorar. Notların kalır.

## Sık kullanılan ayarlar

| Ayar | Komut |
| --- | --- |
| Daha seyrek kontrol, daha az bağlam | `python3 beyin.py preferences --profile economical` |
| Varsayılana dön | `python3 beyin.py preferences --profile normal` |
| Bu addaki klasörler aranmasın | `python3 beyin.py preferences --index-exclude-dir Danışanlar`, sonra `python3 beyin.py sync` |

## Bir not bulunamıyorsa

1. `python3 beyin.py sync` çalıştır ve uyarı varsa oku.
2. Not `Müşteriler`, `Finans`, `Özel` gibi bir klasördeyse ya da `visibility: private` taşıyorsa ajanın aramasında çıkmaz. Özel notlarını [Hatırla](YAKALA.md#hatırla-kaydettiğini-geri-getir) ile kendin bulabilirsin. Hassas klasörler orada da aranmaz. [Gizlilik](../../README.md#gizlilik)
3. Notta geçen bir sözcükle yeniden ara. Arama anlamı değil sözcükleri eşleştirir.

## Bir şey ters giderse

- **Kasanın klasör adını değiştirdiysen** eski adını geri ver. Yeni ad kalacaksa `python3 beyin.py update --rebind-state` çalıştır ([ayrıntı](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)).
- **Güncelleme yarıda kesildiyse** `python3 beyin.py recover` çalıştır.
- **Güncelleme "değişmiş" ya da "silinmiş" dosya sayıp durduysa** Beyin'in bir dosyası elle değiştirilmiş ya da silinmiştir. `python3 beyin.py update --restore-changed` değiştirdiğin halin kopyasını saklar, kurulu metni geri koyar.
- **Başka bir hata varsa** ajanına "beyin-doktor ile kontrol et" de.

Bir komutun seçenekleri: `python3 beyin.py update --help`. Kısa liste: `python3 beyin.py --help`, bütün komutlar: `python3 beyin.py --help --tum` · geliştirici ayrıntıları: [QUICKSTART](QUICKSTART.md).
