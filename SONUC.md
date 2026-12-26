# 3.39.0 için beş önerinin sonucu

Ölçü: kendi yapay kasam (yaklaşık 180 not, 9 görev, 35 kayıt), 30 ilk mesaj, 40 gerekli bilgi.

| Öneri | Karar |
|---|---|
| b13 oturum açılışı | Küçük hali: yakın görevler ve kısa kayıt başlığı (yama) |
| b15 skill metinleri | Küçük hali: tekrarlar çıktı, yanlış ve çelişen cümleler düzeldi (commit) |
| b16 sıkıştırma | Küçük hali: oturumun kendi kaydı (yama) |
| b17 kasa dışı | Hayır |
| a10 zaman soruları | Yeni modül yok; metin var olan `recap` komutuna gönderiyor (commit) |

## Dalda olanlar
- `scripts/install_v3.py`: AGENTS bloğu 6847 bayttan 5834 bayta indi. Dönem ve açık iş soruları `recap` komutuna, karar soruları tarih gösteren aramaya gidiyor.
- Kurulum, AGENTS.md ve CLAUDE.md içinde bloğun üstündeki metnin son satırındaki boşlukları artık silmiyor.
- `beyin` skill'i: komutların `sync` gerektirip gerektirmediği tek yerde ve doğru yazıyor. Boş aramadan sonra klasörlerde grep önermiyor.
- Ürün kodu dalda 1 satır kısaldı, yamalarla birlikte 21 satır uzuyor (sınır 250).

## Left for the maintainer (yalnız yama, dalda uygulanmadı)
Üçü de tek başına ve bu sırayla birlikte `git apply` ile uygulanıyor, testleri içinde.
1. `patches/acilis-gorevleri.patch`: açılışta bugünkü ve geciken görevlerin hepsi görünür.
2. `patches/sikistirma-kendi-kaydi.patch`: sıkıştırmadan sonra oturum paralel oturumun değil, kendi son kaydını görür.
3. `patches/son-kayit-tek-satir.patch`: kayıt JSON başlığı yerine tek satır başlık ve metniyle görünür. Çok kaynaklı kayıt metnini kaybediyordu.

## Sayılar
| | Taban | Dal ve yamalar | b13 | a10 |
|---|---|---|---|---|
| Açılış (karakter) | 5705 | 5800 | 2735 | 5705 |
| Gerekli bilgi | 35/40 | 38/40 | 37/40 | 37/40 |
| 30 mesajdaki bağlam | 73.592 | 71.555 | not edilmedi | 62.254 |

- b13 daha kısa, ama fayans kararını ve dünkü ikinci kartı kaybediyor. a10 daha kısa, ama "Dün ne yaptık" açılışı kaybediyor ve 339 satır ekliyor.
- b16 sıkıştırmada aynı sonucu daha çok kodla veriyor. b17 araması 11 sorudan 10'unu, var olan `context` 11'ini buldu.
- Açılışta eksik kalan iki bilgi "Açık işler neler?" sorusunda; `recap` ikisini de gösteriyor.

## Alınmayanlar ve nedeni
- b13: eski kartları ve konu geçmişini kesmek. Gereken bilgi gidiyor.
- b15: metnin tamamını yeniden yazmak. Telgraf gibi okunuyor. Kendi sayılarını yeniden ölçmedim.
- b15: CRLF dosyayı CRLF bırakmak. Denedim ve geri aldım: LF'ye dönmek bilinçli bir kural, üç var olan test buna dayanıyor.
- b16: sıkıştırma öncesi devir dosyası ve düzenlenen dosya listesi.
- b17: ev klasöründeki genel dosyalara yazıyor, ikinci kayıt biçimini eski sürüm okuyamıyor. Üst klasörlü köprü bu işi zaten görüyor.
- Sonraya fikir: `recap` dönemin kararlarını da saysın, `context --list` tarih göstersin.

## Bağımsız saldırı
- Gizlilik sızıntısı yok. Eski kasa güncellendi, geri alındı ve kaldırıldı; notlar yerinde, AGENTS.md ve CLAUDE.md geri almada aynen döndü.
- Bulduğu ve düzelttiğim: tarihsiz notlar kaydı ve görev metnini açılıştan itiyordu, bozuk `refs` alanı açılışı düşürüyordu, karar araması tarih göstermiyordu.
- Kalan: açılış neredeyse doluysa (yaklaşık son 200 karakter) bugünkü görev kaydın önüne geçer. Kaydın `links` alanı açılışta artık görünmez.

## Testler
- Python 3.13, dal ve üç yama: 654 modül, 10.103 test, 2 modülde birer hata. `v3_companion_opening_framing` kesme işaretinin eski biçimini bekliyordu; beklenti yamada düzeltildi, modül şimdi geçiyor. Bütün takımı bundan sonra yeniden çalıştırmadım, ürün kodu aynı.
- `v3_extras_kapak_codex_sandbox` hatası bu makinede değişmemiş tabanda da 3 denemede 3 kez çıkıyor.
- Python 3.11: değişen yedi test modülü geçti. Yeni testler düzeltme olmadan kalıyor.
- Değişen var olan testler: blok metnini, kayıt başlığını, kesme işaretini ve kaldırılan ikinci receipt cümlesini bekleyen satırlar.

## Denenmeyenler
- Canlı Claude Code, Codex ve diğer istemciler. Metinlerin gerçek bir modelin davranışına etkisi ölçülmedi.
- Gerçek Windows ve macOS, Python 3.12 ve 3.14, çok büyük kasalar.
- Dosya okuyan bir komut cevapsız izin penceresinde kaldı; sonra başka onay isteği çıkmadı.
