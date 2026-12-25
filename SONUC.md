# 3.36.0 için inceleme: #2089 ile #2109 arası (on bir PR)

Taban: `553851e7` (`maint/train-20261225-3350`). On bir PR'ın hepsi `--no-ff` ile alındı, katkıcının commit'leri değişmedi.
Kapatılan ya da sana bırakılan PR yok. Yanıt taslakları `replies/` altında.

**Yapman gereken:** `git apply patches/*.patch` (sekizi birlikte ve tek tek uygulanıyor). Yamalar dalda uygulanmış değil.

| PR | Karar | Yama | Neden |
| --- | --- | --- | --- |
| #2089 iz kilidi | düzeltmeyle al | 2089 | kilit desteği olmayan ağ klasöründe 15 sn bekleyip yanlış neden söylüyor |
| #2091 BOM ve CRLF | al | yok | 74 dosya denendi, fark yok |
| #2093 iç içe kart | düzeltmeyle al, **önemli** | 2093 | araya giren elle yazılmış kart hâlâ siliniyor; işaret alıntılayan kart her kayıtta çoğalıyor |
| #2095 harf büyüklüğü | düzeltmeyle al | 2095 | yalnız metin: kullanıcı notu silmesin, gerçekten farklı ad versin |
| #2097 rollback | düzeltmeyle al, **önemli** | 2097 | düzenlenmiş `config.toml` izni 600 iken 644 oluyor (içinde anahtar olabilir) |
| #2099 arama | düzeltmeyle al, **önemli** | 2099 | "altının fiyatı" sorusuna "Altı aylık paket" geliyor, altın notu düşebiliyor |
| #2101 kod girintisi | düzeltmeyle al | 2101 | boş kod kutulu sayfa makale sayılıyor |
| #2103 yarım sayfa | al | yok | 3.11.1, 3.11.3, 3.11.7, 3.12.0, 3.12.1, 3.14.6 ile de geçti |
| #2105 bitişik bloklar | düzeltmeyle al | 2105 | hücresinde `div` olan tablo satırı bölünüyor |
| #2107 gizli kaynak | düzeltmeyle al | 2107 | taşınan nota "artık yok" demek yanlış |
| #2109 saatsiz tarih | al | yok | Node ve Chromium'da birkaç saat dilimi |

Belge düzeltmeleri dalda normal commit: `MULTI-MACHINE.md` (#2093), `DEVICES.md` (#2095).

## Sayılar

- **#2099:** 3 yapay kasa, 5.100 soru (4.771 farklı). Doğru not / yanlış not: taban 295 / 116, PR 479 / 126, PR ve yama 474 / 116.
  Süre (ortanca, yan yana koşu): 33,3 ms ve 33,7 ms. 3 genel istem ("yazının sonunu kısalt") artık bir not getiriyor.
- **#2093:** gerçek Git birleşmeleriyle öbür makinenin satırı tabanda 114 denemenin 42'sinde silindi, PR'da 75 denemede hiç.
- **#2089:** 10 eşzamanlı yazım: tabanda 2'si, PR'da 10'u yazıldı.
- **#2105, #2101:** 9.000 rastgele sayfada kelime kaybı yok.
- **Testler:** değişen modüller 3.11 ve 3.13 ile geçti. Tam takım koşulmadı.
- **Yamalar:** `.claude` dışında düz bir kopyada sınandı; her yeni test yama olmadan kalıyor, yamayla geçiyor.
  Bağımsız ikinci inceleme üç yamamızda yeni hata buldu (2093, 2099, 2105); düzeltildi ve yeniden incelendi.
  #2093 yamasının son hali denetçinin önerdiği satırı içeriyor: onun 19.944 rastgele birleşmesinde kayıp yok.

## Bilerek bırakılanlar

- #2093: kapanış işareti kaybolmuş kart her kayıtta açık hata veriyor (tabanda da var). Kartın içindeki `###` ya da tarihsiz
  başlıklı elle yazılmış metin korunmuyor (tabandaki gibi). İki makine çekmeden yazarsa dosya biraz daha hızlı büyüyor.
- #2095: dosya ile klasör adının harf farkı ve macOS'taki birleşik/ayrık harf farkı yakalanmıyor (tabanda da öyle).
- #2099: "sorunun", "kazanın", "tavanın" gibi iki anlamlı sözcüklerde kasada sık geçen kazanıyor.
- #2109: `2026-02-31` 3 Mart görünüyor, `2026-12` hâlâ saatli (tabanda da öyle).

## Denetlenmeyenler

- İzin penceresi iki kez açıldı, ikisi de bırakıldı: #2095 için harfe bakmayan disk taklidi; #2093 için iç içe kart ile yeni kart
  aynı dosyadayken oturum açılışının hangi kartı gösterdiği ve o durumda sıkıştırma. Bu ikisi **sınanmadı**.
- Windows, macOS, gerçek ağ klasörü, gerçek Codex istemcisi, gerçek siteler ve gerçek kasalar.
- Yamalı ağaçta kurulum yapan testler (düz kopyada çalışmıyor): yamaları uygulayınca değişen modülleri bir kez koş.
