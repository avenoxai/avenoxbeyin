# Dot: ekler turu 8

31 Aralık 2026, 19:00 UTC turu. Taban: `3322db79b563893efa10eba190a45747e1d59b11`.
Önceki kararlar: [dot/ekler-7 raporu](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler-7/DOT-RAPOR.md). Önceki dal yalnız arşivdir.

## Kararlar

- #4278 AL | katkıcı `c6beccf7aceb21b09f69ba150b11263f400d56a7` | merge `ebb568269d1174edf903f813e120b013535968a5` | XDG_CACHE_HOME ve PLAYWRIGHT_BROWSERS_PATH=0 için yanlış ffmpeg yok uyarısı, gerçek kontrol komutunda yeniden üretildi.
- #4277 AL | katkıcı `d949f4618149b32cf5a5a958eaad9e12df68bc2f` | merge `3701c571f3695b4cda0ce145c87b5e5c6aa4734b` | liste özeti, çok satırlı özet ve okunamayan JSON cevabındaki çitler rapor görünümünü bozuyor; üç test RED/GREEN. Bu yalnız rapor biçimi iyileştirmesidir, güvenlik sınırı garantisi değildir.
- #4276 BIRAK | `15ea70cdcdcd5175e787657b8097e5623d223b12` | üç ayrı yorumlama değişikliği; yüzde ölçeği açık bir değerde çift ölçek dönüşümü mümkün, aralık doğrulaması kısmi, birbirine yakın farklı bulguların bitişi uzayabilir. Ölçüm doğruluğu için ayrı dar düzeltmeler tercih edilir.
- #4279 BIRAK | `2c1a0e510175289865f1a5882268a2b290941b49` | arızasız yargıdaki yazım hatası anlaşılır, ancak engelleme kararının bütün alanlarına yeni noktalama normalizasyonu uygulanıyor. Yalnız ARIZA alanına daraltılmış karar ve bağımsız inceleme gerekir; bu turda engelleme davranışı değiştirilmedi.
- #4280 BIRAK | `61305f58652ae7261c776a442fdbc540864f5bf6` | gerçek Windows UNC paylaşımı üzerinde bağımsız RED/GREEN doğrulayamıyorum; değişiklik birden çok kalıcı veritabanı açma yolunu etkiliyor ve Rüya paket özeti güncellemesi bu PR'da yok. Yerel Linux doğrulaması Windows kanıtının yerine geçmez.

## Testler

Linux Python 3.12.16, Git 2.56.1; ayrı geçici HOME, sentetik veri.
- #4278: `kontrol.py --proje <geçici proje> --json` üç durum; exact main XDG ve paket içi ffmpeg için yok (RED), eksik için yok; birleşik ağaçta iki mevcut için tamam ve eksik için yok (GREEN). İndirme yapılmadı.
- #4278: `PYTHONPATH=tests python3 -m unittest -v v3_extras_threejs_motoru_test` 8/8.
- #4277: yalnız test yaması exact main'e uygulandı; yeni üç testin üçü de beklenen biçim farkı nedeniyle düştü. Yama baseline'dan geri alındı. Birleşik ağaçta aynı üç ve ilgili iki mevcut akış testi GREEN.
- Son birleşik ağaç `a76c1e63b350a18aa44cf26662848969ca8e8f3e`: `PYTHONPATH=tests python3 -m unittest -v v3_extras_kulak_goz_test v3_extras_threejs_motoru_test` 35/35, 0 skip.
- #4276, #4279, #4280 yalnız statik inceleme; gerçek yargıç, sağlayıcı çağrısı veya ağ paylaşımı yok. Yerel Windows/macOS ve tam repo CI doğrulanmadı.

## Katkıcıya önerilen yanıtlar (gönderilmedi)

- #4278: Kaan, bu iki önbellek yolunu yakalaman çok iyi olmuş. Gerçek kontrol komutunda önce hatayı gördüm, düzeltmeyle ikisi de geçti; teşekkürler.
- #4277: Kaan, özellikle yarım JSON cevabının sonraki bölümün görünümünü bozması gerçek bir sorun. Üç örneği ayrı doğruladım, katkın için teşekkürler.
- #4276: Kaan, eksik zaman ve güven bilgisi kullanıcı için önemli. Yüzde ölçeği ve aralık sınırlarını ayrı ayrı daraltırsak daha güvenle alabiliriz, emeğine teşekkürler.
- #4279: Kaan, modelin arızasız cevapta farklı yazımları kullanması iyi bir tespit. Normalizasyonu yalnız arıza metnine sınırlayıp engelleme kararının diğer alanlarını olduğu gibi tutmayı tercih ederim.
- #4280: Kaan, Windows ağ paylaşımındaki hatayı ve deneyini belgelemen çok değerli. Benim ortamımda gerçek UNC testi yapılamıyor; paket özeti ve Windows doğrulaması ile birlikte değerlendirmek daha güvenli, teşekkürler.

## 1 Ocak 2027, 09:00 UTC turu

- #4296 AL | katkıcı `94475f00706b59307948c08f9665feb9f41936b3` | merge `439c91b7e5769624aa8ff3109f7a2df6bb8635a3` | başka kartın yanıtı, eski beceri taslağının okunması hata verdiğinde geri alınıyordu. Yalnız taslak doğrulamasındaki okuma hatası görünür uyarıya dönüşüyor; taslak değişmiyor, doğrulanmayan bağlantı gösterilmiyor. Gerçek Windows dosya kilidi katkıcı tarafından bildirilmiş; yerel sentetik PermissionError aynı uygulama yolunda yeniden üretildi.
- #4294 BIRAK | `ad5195e5416b7dc73e042367fd9a1e7ec071c533` | açık ret ifadelerinin tanınması önemli, ancak değişiklik kaynak kapsamı ve karar geçerliliği süzgecinde yeni dil kalıpları ekliyor. Eylemin hangi öneriye ait olduğu ve daha sonraki kararın önceliği bağımsız olarak incelenmeli. Bu turda yalnız statik inceleme, test ve kod değişikliği yok.

### Testler

- #4296 exact main `3322db79b563893efa10eba190a45747e1d59b11`: test-only yama, `test_delivery.Delivery.test_unreadable_draft_does_not_roll_back_another_answer` RED (PermissionError, inceleme sayfasında taslak okuma). Baseline test yaması geri alındı; temiz.
- Birleşik: aynı yeni test ve mevcut taslak sayacı testi 2/2 GREEN. Sonra `test_delivery v3_extras_ruya_test v3_extras_kulak_goz_test v3_extras_threejs_motoru_test` ve iki paket testi: 148 test, 147 geçti, 1 Windows NTFS skip, 0 hata.
- Paket özeti exact main ve yayımlanan 3.45.3/3.46.0 için aynı `2c9ecf295f0274be6b4dbba72c1d6a21255d8708e7892a71a54c94c79b7dcd8a`. Katkıcının tek satırı her iki sürümün aynı paketini tanıyor; `test_every_published_package_is_known_before_the_package_changes` ve `test_roundtrip` geçti.
- Rüya'nın tam üç paket harness'i ayrı temiz HOME ile iki ağaçta denendi. Research 218/219 test: her ikisinde aynı iki Consent hatası; reviews 114: aynı Setup hata ve başarısız alt durum; auto 161: aynı Flow izin değişti hatası. Yeni test dışında sayı farkı yok, hata listeleri birebir eşit. Tam harness yeşil değil; bu mevcut engelleri gevşetmedim. Dalda yalnız dar düzeltme var; Echo'nun native Windows/macOS ve normal CI doğrulaması devam etmeli.
- Linux Python 3.12.16, Git 2.56.1, sentetik veriler ve taklit sağlayıcılar. Gerçek sağlayıcı, ücret, ağ paylaşımı veya native Windows kilidi denenmedi. Ana dal, PR durumu ve sürüm değiştirilmedi.

### Katkıcıya önerilen yanıtlar (gönderilmedi)

- #4296: Bir taslak okunamadığında başka kartın yanıtının kaybolduğunu yakalaman çok değerli. Aynı okuma hatasını Linux'ta taklit ederek önce hatayı gördüm, sonra yanıtın ve taslağın korunduğunu doğruladım. Windows deneyini ayrıca belgelediğin için teşekkürler.
- #4294: Açık ret ifadesinin gözden kaçması önemli bir sorun, emeğine teşekkürler. Yeni kalıpların her zaman aynı öneriye ve güncel karara bağlandığından emin olmamız gerekiyor. Bu yüzden bunu karar kapsamıyla birlikte ayrı incelemeye bırakıyorum.
