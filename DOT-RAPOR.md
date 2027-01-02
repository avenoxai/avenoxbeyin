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

## 1 Ocak 2027, 10:00 UTC turu

- #4300 AL | katkıcı `1655d7d18ed40b0229ae64349faa1a056108733a` | merge `580ad7102aa973f05fba9dbe72b99694a4141966` | oturum yazılırken yeni satır yarım kalınca haftalık tarama hemen kesiliyordu. Mevcut sınırlı tekrar, yalnız okuma sırasında eklenen ve tamamlanmamış satır için kullanılıyor; baştan bozuk satır konumlu hata vermeye devam ediyor.
- #4304 AL | katkıcı `6722abab1b22279be3a7d6eac4bd007cd7bcbd4d` | merge `c37ea5b982c21327bea9d8c4ccb6ed10eef616dd` | aylık yerel metriklerde bekletilip kapatılan kart artık eski erteleme kararı olarak sayılmıyor. Kart kaynaklı ret ve karar dışı kapanış ayrılıyor, arşiv ve taslak geri bildirimi karışmıyor; kaynak veritabanı değişmiyor.
- #4310 AL | katkıcı `3e463a2c3a7717c9196dcb3717a78279b9120aed` | merge `3138ada9e30df43057795e1f8f1acfda1fc3cbf6` | model çağrısından önce yerel okuma başarısızsa dönem haksız yere tükeniyordu. Girdi toplama yerel okuma ve dizinleme ile sınırlı; oturum başladıktan sonraki hata, izin, kota ve kesinti yolu değişmiyor.
- #4315 BIRAK | `10252c12c085dbf89d74ac35c15195bd5c2323a7` | kimlik ilkesi kurulum doğrulamasında hata teşhisi yararlı, fakat gizlilik dosyasının kabul ölçütleri değişiyor. Araştırma okuyucusu eksik isteğe bağlı alanları kabul ediyor ve dosyanın alias durumunu başka yolla denetliyor; iki okuyucunun eşitlendiği iddiası tam değil. Ayrı güvenlik incelemesi gerekli; statik yalnız.
- #4308 BIRAK | `658080ce6301a149edc181dbbabac3ee66211b3d` | farklı saat diliminde yeniden inceleme gerçek bir ihtiyaç, ancak beceri önerisinin kanıt yeterliliği ve kapanış kararı değişiyor. Eski kayıtlarla uyumluluk ve karar kapsamını ayrıca incelemek gerekir; statik yalnız.

### Testler

- Üç yeni katkıcı testi yalnız test yaması olarak exact main `3322db79b563893efa10eba190a45747e1d59b11` üzerinde RED: #4300 satır 2 DosyaHatasi; #4304 beklet/ret/kabul 3/0/0, beklenen 1/1/0; #4310 iki yerel PermissionError sonunda deneme 1/2, beklenen 0/0. Baseline yamaları geri alındı.
- #4300 `test_weekly` 29/29; #4304 `test_strategy` 19/19; #4310 yeni yerel hata ve kaynak yok regresyonu 2/2. Tam `test_runner`: main 40, birleşik 41, her ikisinde aynı mevcut `test_switching_another_grant_does_not_discard_a_paid_answer` hatası; yeni hata yok. Diğer 09:00 tam harness engelleri bu turda yeniden doğrulanmadı.
- Son birleşik kod ağacı `42498f47ff67c3c173be29560d63d982c217b271`: `test_delivery test_weekly test_strategy test_runner.Flow.test_local_read_failures_leave_the_period_available test_runner.Flow.test_a_period_can_recover_after_two_empty_scans v3_extras_ruya_test v3_extras_kulak_goz_test v3_extras_threejs_motoru_test` ve `v3_ruya_package_test.RuyaPackage.test_every_published_package_is_known_before_the_package_changes`, `test_roundtrip`: 198 test, 197 geçti, 1 mevcut Windows NTFS skip. Paket özeti satırı tek kaldı.
- Linux Python 3.12.16, Git 2.56.1, yalnız ayrı geçici HOME, sentetik ve taklit akışlar. Gerçek sağlayıcı veya ücretli çağrı yok. Tam repo CI ve native Windows/macOS doğrulaması Echo'da; testler gevşetilmedi.

### Katkıcıya önerilen yanıtlar (gönderilmedi)

- #4300: Yazımı devam eden satırın taramayı durdurması gerçek bir sorun. Yarım satırı yeniden üretip düzeltmenin kalıcı bozuk satırı gizlemediğini de doğruladım, teşekkürler.
- #4304: Kapanmış kartın aylık özette beklemeye devam etmesi yanıltıcıydı. Ret ile not olarak kapanışı ayıran testi doğruladım, emeğine teşekkürler.
- #4310: Model hiç çağrılmadığında dönemin deneme hakkını koruması iyi bir tespit. İki yerel okuma hatası ve sonraki taklit çağrıyı doğruladım, teşekkürler.
- #4315: Kurulumda daha erken ve anlaşılır hata vermek çok yararlı. Kimlik dosyasının iki okuyucusunun bütün kabul koşullarını ayrı güvenlik incelemesinde karşılaştıralım, katkın için teşekkürler.
- #4308: Aynı raporun başka saat diliminde farklı sonuç vermesi sorunlu. Beceriye yeterli kanıt ve kapanış kararını etkilediği için eski kayıtlarla birlikte daha kapsamlı doğrulama yapmak istiyorum, emeğine teşekkürler.

## 2 Ocak 2027, 02:00 UTC turu

- #4330 BIRAK | `cdfff0e39761f8ee0f00cc3e9aa076c0a071da5b` | taşınan betikler nedeniyle kullanıcıların çalışması kesiliyor; ancak koruyucu kancaların denetim yapılmadan devam etmesi güvenlik sınırını değiştiriyor. Bu karar ayrı güvenlik incelemesi ve istemci davranışının bağımsız doğrulanmasını gerektiriyor. Yalnız dosya listesi ve PR açıklaması incelendi; yeni test veya kod değişikliği yok.

### Katkıcıya önerilen yanıt (gönderilmedi)

- #4330: Taşınan eklerin kullanıcıyı sürekli durdurduğunu bildirmen ve Windows deneyini belgelemene teşekkürler. Koruyucu kancaların davranışını değiştirdiği için bu düzeltmeyi ayrı güvenlik incelemesine bırakıyorum.

## 2 Ocak 2027, 11:00 UTC turu

- #4408 AL | katkıcı `7a38b008d6e4562c88f4349a35acd41183402e15` | merge `f36182eca1ac30ddfeffa163d164fa7beeb07fc7` | 30 günlük panelde tarih etiketleri çakışıyor; 24 üst sınırı ve mevcut sütun/ipuçları korunarak seyreltiliyor. Saf görünüm düzeltmesi.
- #4402 SADELEŞTİRİP AL | katkıcı `a426352542db797025b65c7aa92a4bbd6f4dda31` | merge `2d252c745966c4425e59a5d2ec43995ef8dc6134`, ek `5c8d867332ef3d4cf76b3f481254b6db2c72587b` | sessiz MP4 sor ve ses bittikten sonraki video diliminde boş ses izi yoktu. Görüntü kopyalanarak iz ekleniyor; ek commit boyut sınırını ve başarısız/araç yok fallback'ini koruyor, geçici remux kalıntısını temizliyor. Daha önce hazırlanmış planlar olduğu gibi kalıyor.
- #4404 BIRAK | `e0cd1cf32d9d0bf832f315bf93a3774c97546091` | gerçek ikinci boyut ezme hatası main'de yeniden üretildi ancak önerilen düz adlandırma başka kapağın çıktısını ezebiliyor: sentetik `kare-1080x1080.png` varsayılan 1280x720 tesliminden sonra `kare.png` 1080x1080 teslimi aynı yolu yazıyor; ikisi de başarılı yazmasına rağmen ilk çıktı kayıp. Boyut ile kaynak kimliği çakışmayacak bir yerleşim tasarımı gerekli. Bu dalda kod yok.
- #4405 BIRAK | `59dab092632ada27516c817833acf2f1ba111e26` | geçici dizin kullanımında koruyucu silme kapısının karar ve izin sınırını değiştiriyor; ortam değişkeninin çalışma anındaki değerine dair belirsizlik PR'da da belirtilmiş. Ayrı güvenlik incelemesi, yalnız metadata; test ve kod yok.
- #4409 BIRAK | `4d2786e8b859ef47e37739563ab92ba4a86feb23` | düzeltme kalıbı model çağrısı kapsamını genişletiyor, katkıcı arızasız cümlede de fazla çağrı örneğini belgelemiş. Kota/gizlilik ve karar kapsamı ayrı değerlendirilmelidir; yalnız metadata, test ve kod yok.

### Testler

- Exact main `3322db79b563893efa10eba190a45747e1d59b11` üstünde üç PR'ın yalnız test yamaları: 4/4 beklenen RED (panel etiket aralığı, kapak dosya adı, sessiz sor kopyası, sesi biten dilim). #4404 aday ağacında ek yukarıdaki iki-kapak karşı örneği gerçek ffmpeg ile doğrulandı.
- #4408 birleşik panel modülleri 22/22 GREEN. #4402 birleşik iki Kulak-Göz modülü 54/54; ek sınır testi katkıcı ağacında RED (remux sonucu mevcut boyut sınırını aştı), araç yok ve asıl dosya korunması ile iki katkıcı testi ek committe 4/4 GREEN. Testler sentetik video ve taklit agy ile, gerçek sağlayıcı çağrısı yok.
- Son birleşik kod ağacı `3ceb2c2054b0a9459f3e2259637af395c8e5b142`: `v3_extras_kulak_goz_input_test v3_extras_kulak_goz_test v3_panel_async_state_test v3_extras_kullanim_paneli_test test_delivery test_weekly test_strategy test_runner.Flow.test_local_read_failures_leave_the_period_available test_runner.Flow.test_a_period_can_recover_after_two_empty_scans v3_extras_ruya_test v3_extras_threejs_motoru_test v3_ruya_package_test.RuyaPackage.test_every_published_package_is_known_before_the_package_changes v3_ruya_package_test.RuyaPackage.test_roundtrip`: 249 test, 248 geçti, 1 mevcut Windows NTFS skip. Linux Python 3.12.16, Node 24.24.0, ffmpeg 7.1.6. Tam repo CI, gerçek agy/Codex ve macOS/Windows doğrulanmadı; önceki Rüya tam harness engelleri bu turda tekrar sınanmadı.

### Katkıcıya önerilen yanıtlar (gönderilmedi)

- #4408: Tarih etiketlerinin varsayılan görünümde çakıştığını yeniden gördüm. İki panel modülünün de geçtiğini doğruladım, teşekkürler.
- #4402: Sessiz ekran kaydı ve erken biten ses iki gerçek kullanım örneği. İkisini de sentetik videolarla doğruladım; büyük remux ve araç yok durumunu da kontrol ettim. Eline sağlık.
- #4404: İki farklı boyutun birbirini ezmesini yakalaman çok değerli. Başka bir kapağın adı boyut ekiyle aynı olunca yeni düzende de kayıp oluşuyor. Kaynak kimliklerini ayrı tutan bir çıktı yolu üzerinde anlaşmak daha güvenli, teşekkürler.
- #4405: Geçici dizinlerde gereksiz soruları azaltma ihtiyacını anlıyorum. Silme iznini etkilediği için bunu ayrı güvenlik incelemesine bıraktım, emeğine teşekkürler.
- #4409: Arıza ifadelerinin kaçması gerçek bir sorun. Fazladan model çağrılarını ve hangi cevabın arıza sayıldığını ayrıca tartmak gerekiyor. Örnekleri ve ölçümü paylaştığın için teşekkürler.

## 2 Ocak 2027, 12:00 UTC turu

- #4436 BIRAK | `e7096af47ea7027e4e48f4272765ccdee3882d33` | kişisel sayıların araştırmaya gönderilmemesi önemli; araştırma ve haftalık özet süzgeci ile paket politikası birlikte değişiyor. Daraltma iddiasının normal tarih, not kimliği ve diğer sayı biçimleri üzerindeki etkisini bağımsız gizlilik incelemesi doğrulamalı. Bu turda yalnız PR açıklaması ve dosya listesi, gerçek ya da sentetik hassas veri gönderimi ve kod/test yok.
- #4441 BIRAK | `edf84d16bbd880e11dd94f7459c9a1a4914ee8cb` | adres kabulünde kimlik bilgisi koruması değişiyor. Parolasız normal adres uyumluluğu ve farklı adres biçimlerinin sınırı ayrı güvenlik incelemesinde doğrulanmalı; bu tur yalnız açıklama/dosya listesi, kimlik bilgisi işleme, ağ çağrısı, kod/test yok.

### Katkıcıya önerilen yanıtlar (gönderilmedi)

- #4436: Kişisel bilgilerin araştırma paketinden çıkarılması önemli, örnekleri ve sınırları yazdığın için teşekkürler. Araştırma ve özet süzgeçlerinin birlikte doğru çalıştığını ayrıca doğrulamamız gerekiyor.
- #4441: Adres doğrulamasındaki eksikliği yakalaman için teşekkürler. Normal adresleri bozmadan kimlik bilgisi korumasını doğrulamak üzere ayrı güvenlik incelemesine bırakıyorum.
