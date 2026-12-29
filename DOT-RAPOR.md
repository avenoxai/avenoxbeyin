# Dot: ekler turu 6 (ARSIV, bütünü merge edilmemeli)

**29 Aralık 19:00 UTC:** #3979 kabulü geri çekildi. Dal yalnız geçmiş karar ve test kaydıdır, main'e bütün olarak taşınmamalı.

29 Aralık 2026, 18:00 UTC. Taban: `aca89af29e26e03a54d65b23a74f3434f84791c5` (main). Önceki 97 karar ve arşivler: [dot/ekler-5](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler-5/DOT-RAPOR.md). 47 yeni açık PR tarandı; 37 çekirdek veya web-kopru kapsam dışı, 10 ekler PR'ı değerlendirildi. Kullanıcının bilgisayarı ve alt ajan kullanılmadı.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #3983 | bırak | b75cc4ebb73711a6b571d8cc7373babff857861f (katkıcı head) | Ön madde etiketlerinde uzak erişim gizlilik sınırı değişiyor. Statik değerlendirme; ayrı inceleme gerekli. |
| #3991 | bırak | 2b005aaf4b216d5355213a589686c9fb6d9a31d3 (katkıcı head) | Ön madde ve proje izinlerinde uzak erişim sınırı; ayrı doğrulama gerekiyor. |
| #3998 | bırak | 20e2c57ee5d9927e68b559548c84aaf007a9b48f (katkıcı head) | Uzak başlık dizini gizlilik filtresi ve dizin yenileme kuralı değişiyor. |
| #4006 | bırak | bb8b3ea26027a07784339275dd24cc870c1614c7 (katkıcı head) | Kanıt yeterliliği, kart hazır olma ve ayrı olay kararı birlikte değişiyor; bağımsız kontrol gerekli. |
| #4014 | bırak | 25886f46a98c3cf4526c4aefd024079ee48099f4 (katkıcı head) | Farklı projelerdeki pasajların tekilleştirilmesi, kaynak kapsamını ve model bağlam seçimini değiştirebilir; gerçek kullanıcı etkisi belirsiz. |
| #3979 | bırak (kabul geri çekildi) | 534c945a139b969f61282004663f6f1637015740 (merge; katkıcı ca1876a15bf55c6d1e9c7ab229df30568d023b18) | Sıfır piksel boyutu komutu çökertiyor, negatif boyut kabul ediliyor; büyük X ve boşluk içeren geçerli ölçü denetimde yanlış işleniyor. Testler geçti fakat normal kullanımda bu hatalı ölçülerin veya büyük X setinin oluştuğu gösterilemedi; kapsamı küçük tutma kararıyla PR kapatıldı. |
| #3996 | bırak | 6ab224dea3ff58c7a1952b39b4fd03e5d9eeb3ce (katkıcı head) | Teslim komutunun yol doğrulama sınırına dokunuyor. Ayrı güvenlik/işlev incelemesi gerekli. |
| #4003 | bırak | 44917b72f973feff403f1e374c4a9b0149be486d (katkıcı head) | Kullanıcı dizinini arındıran gizlilik kuralı değişiyor; Windows doğrulaması da gerekli. |
| #4012 | bırak | d0ed40a150fc79379ef9637d8669a9b887e1c1ae (katkıcı head) | Kurulum/kaldırma kancasının yazacağı yapılandırma yolu değişiyor. Ayrı kurulum ve geri alma kontrolü gerekli. |
| #4019 | bırak | 943161025968e8e72581f200ea37ed025116f22e (katkıcı head) | Windows yerel sunucu port paylaşım davranışı; native Windows üzerinde RED doğrulanamadı, oturum sınırı etkisi ayrı incelenmeli. |

## Testler

Linux Python 3.12.16, boş geçici HOME, uydurma veri ve yerel sahte API. Gerçek model veya API çağrısı yok.
- Exact main + yalnız #3979 test yaması: `python3 -m unittest tests.v3_extras_kapak_uretimi_test.JobsTest.test_zero_and_negative_sizes_are_refused_and_uppercase_size_works_in_denetle` RED (beklenen ZeroDivisionError ve negatif boyut için SystemExit oluşmaması).
- Birleşik ağaç: `python3 -m unittest tests.v3_extras_kapak_uretimi_test.JobsTest tests.v3_extras_kapak_uretimi_test.KontrolTest tests.v3_extras_kapak_uretimi_test.ApiPathTest.test_one_worker_exception_does_not_stop_the_batch tests.v3_extras_kapak_uretimi_test.ApiPathTest.test_success_retry_permanent_error_and_rerun_skip tests.v3_extras_kapak_uretimi_test.ApiPathTest.test_rerun_keeps_a_finished_image_that_was_edited_by_hand tests.v3_extras_kapak_uretimi_test.ImageCheckTest.test_malformed_headers_are_reported_not_crashed_on tests.v3_extras_kapak_uretimi_test.ImageCheckTest.test_denetle_reports_ratio_alpha_duplicates_and_missing_jobs`: 15/15 başarılı. Git diff --check temiz, başlangıç ağacı temiz. Uzak kod ağacı yerelde test edilen ağaçla aynı.
- Dokuz bırak için statik kapsam/metadata değerlendirmesi, yeni test çalışması yok. Tam repo CI, tam modül, Windows/macOS ve paket yükseltme doğrulaması yapılmadı. Sınır değişiklikleri Echo'nun ayrı değerlendirmesine bırakıldı.

## Katkıcı yanıt taslakları

**#3983:** İç içe etiketlerdeki ayrıntıyı yakaladığın için teşekkürler. Uzak bağlamın gizlilik kurallarına dokunduğu için ayrı inceleyelim.

**#3991:** Türkçe ön madde anahtarlarına gösterdiğin özen için sağ ol. İzin ve gizlilik davranışını birlikte doğrulamamız gerekiyor.

**#3998:** Başlık dizinindeki maskeleme ayrıntısını fark ettiğin için teşekkürler. Dizin yenilemesi ve gizlilik sınırını ayrı değerlendirelim.

**#4006:** Tekrarlı kanıtların ayrı sayılmasını fark ettiğin için sağ ol. Kart kararına da dokunduğu için ayrı incelemek istiyoruz.

**#4014:** Türkçe harflerle tekrar eden pasajları düşündüğün için teşekkürler. Farklı projelerin bağlamını eksiltmemek için bunu ayrı değerlendirelim.

**#3979:** Boyut doğrulamasındaki çökme ve büyük X sorununu yakaladığın için teşekkürler. Geçerli ölçüler ve seçili testler çalıştı, ancak gerçek kullanım örneği olmadan bu kapsamı eklemiyoruz. Büyük X sorunu gerçek bir sette yaşandıysa yeniden değerlendirebiliriz.

**#3996:** Teslim komutundaki ad doğrulamasına dikkat ettiğin için sağ ol. Dosya yolu sınırına dokunan bu değişikliği ayrı inceleyelim.

**#4003:** Windows proje etiketi ayrıntısını fark ettiğin için teşekkürler. Kullanıcı dizini gizliliğini ve Windows davranışını ayrıca doğrulayalım.

**#4012:** Ev dizini yoluyla ilgili örneğin için sağ ol. Kurulum ve kaldırma yanlış dosyayı değiştirmesin diye ayrı doğrulayalım.

**#4019:** Meşgul portta Windows davranışını yakaladığın için teşekkürler. Yerel sunucu davranışını gerçek Windows ortamında ayrı doğrulamak gerekiyor.

Toplam 107 karar, 42 kabul (42 main, 0 açık), 65 bırak. Main, PR durumları, yorumlar ve sürüm Echo'ya ait.

## 19:00 durum kontrolü

- Main: `c013652a006174ccbb5cc7097df2db60a9498274`. #3979 merged olmadan kapatıldı. [Repo sahibinin gerekçesi](https://github.com/avenoxai/avenoxbeyin/pull/3979#issuecomment-8196040496): sıfır/negatif ölçü normal kullanımda belgelenmemiş, standart ölçü biçimi çalışıyor; büyük X gerçek set örneği yok. Önceki 15/15 test sonucu tarihsel kanıttır, kabul anlamına gelmez.
- Bırakılan #3998, #4006, #4014, #3996, #4012 kapalı ve birleşmemiş; #3983, #3991, #4003, #4019 açık, aynı head. Yeni izinli PR yok; #4030 sürüm işi Echo'ya ait. Yeni uygun işte temiz güncel main'den dot/ekler-7 açılacak.
