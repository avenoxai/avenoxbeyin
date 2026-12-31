# Dot: ekler turu 7

29 Aralık 2026, 21:00 UTC. Taban `2cbad8ddbb10addc4455bab19202704c62c535ba`. Önceki 107 karar: [dot/ekler-6 arşivi](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler-6/DOT-RAPOR.md), bütünü merge edilmemeli. 50 yeni PR tarandı; 36 kapsam dışı, 14 ekler. Main, yorum, PR durumları ve sürüm Echo'ya ait. Kullanıcının bilgisayarı ve alt ajan kullanılmadı.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #4034 | bırak | f539576e279e5b9e61b25f5a28d3bd8412445fb7 (katkıcı) | Kanıt tekilleştirme ve kayıtlı karar uyumu değişiyor; yayın eşiğine ayrı inceleme gerekli. |
| #4037 | bırak | 8ebbe61ca39d4eeb540f243a603de1ef43b0984b (katkıcı) | Farklı eylem/kapsamı ayırma amaçlı karar/tekilleştirme sözleşmesi değişiyor. |
| #4040 | bırak | 40281b22b1e9b8d647b5ed66fb8b1c6d4c8a879b (katkıcı) | Son yetki/kota kontrolü ile ücretli deneme sayacı birlikte değişiyor; ayrı yetki ve çağrı denetimi gerekli. |
| #4041 | al | 24e005eeaa35c4432a850d3cb8e2ec9ba00d537e (merge); 34d154e4f519c2576b139c0a3874b0244e8697db (katkıcı) | Okuma sırasında indeksin kaybolması veya geçersiz kodlaması tamamlanmış aylık raporu kesiyor. Artık eski davranıştaki belirsiz sonuç korunuyor. |
| #4049 | bırak | 05a3b068ed78b15e7c814a04773069f02f30b29d (katkıcı) | Karşı örneklerin başarı kanıtı sayılmasına ilişkin araştırma ve yayın eşiği değişiyor. |
| #4054 | bırak | 34db030a6e93bc86aa3d37b7c7f13548c513c6a5 (katkıcı) | Model çıktısı düz metin/biçim güvenliği ve merkez etiketi filtresini değiştiriyor. |
| #4060 | bırak | 72efc829d751cb7bd4a9c533b9c6e015f2c30121 (katkıcı) | Ret kararlarının eşleşmesi ve kart kimliği/başlığı değişiyor; önceki kayıt uyumu incelenmeli. |
| #4065 | al | e35b42fd1532507333a14b8dcc324d67b5748787 (merge); 2909ef3de9e1619d6773ee09d2859580680117d8 (katkıcı) | Aynı başlıklı not, gerçek dosya adı bağlantısını gölgeliyor. Yerel sıralama okuyucunun dosya adı önceliğiyle hizalandı, açık göreli yol ve yalnız başlık geri dönüşü çalışıyor. |
| #4069 | bırak | 68aa0eb894bb0ca1d456115d04dacd5e14ec34f6 (katkıcı) | Yazma koruması sınırı; ayrı savunmacı inceleme gerekli, yeniden üretim/test yok. |
| #4070 | bırak | 747b60e1d2883b93de06792f24e0621fde3d5478 (katkıcı) | BOM/satır ayırıcı ve geçersiz kayıtlar birlikte ele alınmış; normal üreticiden gerçek örnek yok, isfinite çok büyük tamsayıda ayrıca taşabilir (#3929 benzeri). |
| #4071 | bırak | c31a633d43521d232e8758a02caa5c127a51b747 (katkıcı) | Performans değişikliği; yeniden taramadan kart elemek güncellik/kanıt kararını değiştirebilir. |
| #4077 | bırak | 3779963f17859668a61afce5fc32051e36c7fcb9 (katkıcı) | İmzalı miktar anahtarı hatası makul ancak eski ret eşleşmesi ve bilgi yeterliliği kararlarını birlikte değiştiriyor. |
| #4080 | bırak | eed12862ce54cedba542ca109c47f81ad946c59e (katkıcı) | Model denetim satırını yeniden yazıyor; açık görev ve eski karar eşleştirmesi için ayrı doğrulama gerekli. |
| #4082 | bırak | 81cd09e600e291029b08055130afdbe9f468d64b (katkıcı) | NFD hata mesajı için gerçek üretici çıktısı gösterilmemiş; önceki benzer nadir NFD düzeltmeleri geri çevrildi. Normal kullanıcı örneği bekleniyor. |

## Testler

Linux Python 3.12.16, geçici boş HOME, sentetik yerel veri ve taklit model. Gerçek API çağrısı yok.
- Exact main'e yalnız iki katkıcı test yaması: `test_runner.Flow.test_unreadable_knowledge_index_keeps_the_finished_monthly_review` (UnicodeDecodeError), `test_runner.Flow.test_knowledge_index_removed_during_read_is_unknown` (FileNotFoundError), `test_relative_links.RelativeLinks.test_a_filename_wins_over_another_notes_title_in_both_directions` (beklenen dosya bulunamadı) RED; `test_a_title_still_resolves_without_a_matching_file` PASS. Test yamaları kaldırıldı, baseline temiz.
- #4041 birleşik ağaç: yukarıdaki iki runner testi + `test_runner.Flow.test_knowledge_check_does_not_confirm_partial_words`, `test_knowledge_check_respects_token_boundaries_from_topic`, `test_knowledge_check_still_finds_whole_phrases`, `test_monthly_report_counts_decisions_in_the_runner_timezone`: 6/6 GREEN.
- #4065 sonrası birleşik ağaç: aynı 6 runner testi + `test_relative_links` (6 test) + `test_corpus.TestCorpus.test_ranking_follows_a_link_to_the_folder_it_names_and_no_web_address`, `test_ranking_resolves_note_links_like_the_reader`, `test_full_file_links_also_work_in_reverse`: 15/15 GREEN.
- Koşular `python3 -m unittest` ile ilgili Rüya test yollarında; iki merge diff --check temiz, uzak ağaç SHA'ları yerel test edilen ağaçlarla birebir aynı. Ortak upgrade.py 3.45.2 satırı yalnız bir kez eklendi, hash exact main paketinden hesaplanıp doğrulandı.
- 12 bırak için statik kapsam ve kod açıklaması incelemesi (4069 yalnız metadata), yeni test yok. Tam CI, tam modül, Windows/macOS ve paket yükseltme/geri alma doğrulaması yapılmadı. Dışarıya gerçek veri gönderilmedi.

## Katkıcı yanıt taslakları

**#4034:** Türkçe İ ayrıntısını yakaladığın için teşekkürler. Kanıt sayısı ve eski karar uyumu için ayrı inceleyelim.

**#4037:** Farklı eylemleri ayrı tutmayı düşündüğün için teşekkürler. Eski kart kararlarıyla uyumunu ayrıca değerlendirelim.

**#4040:** Gönderilmeyen isteğin sayılmasını fark ettiğin için sağ ol. Kota ve izin sınırını ayrı doğrulayalım.

**#4041:** Okuma hatasında raporun kaybolduğunu yakaladığın için teşekkürler. Düzeltme ile rapor kalıyor ve doğrulanamayan bilgi belirsiz gösteriliyor.

**#4049:** Çelişkili kanıta dikkat ettiğin için teşekkürler. Beceri kabul eşiğini ayrı inceleyelim.

**#4054:** C# adını korumayı düşündüğün için sağ ol. Çıktı biçimi sınırına dokunduğu için ayrı değerlendirelim.

**#4060:** Dil adlarını ayırt etmeye dikkat ettiğin için teşekkürler. Kayıtlı retlerle uyumu ayrıca doğrulayalım.

**#4065:** Dosya adıyla başlık çakışmasını yakaladığın için sağ ol. Okuyucu ve yerel bağlantı sıralaması artık aynı notu buluyor.

**#4069:** PowerShell ayrıntısını bildirdiğin için teşekkürler. Yazma korumasına dokunduğu için ayrı güvenlik incelemesine bıraktım.

**#4070:** Panelin bozuk kayıt davranışını düşündüğün için sağ ol. Normal kullanımdaki kayıt örneğiyle daha dar bir çözümü değerlendirelim.

**#4071:** Ölçüm yaptığın için teşekkürler. Yeni eşleşmenin ertelenmesi nedeniyle bunu ayrı performans değerlendirmesine bıraktım.

**#4077:** Eksi işaretinin ayrımını yakaladığın için sağ ol. Ret ve bilgi doğrulama anahtarlarını beraber inceleyelim.

**#4080:** Başlık harf farkını fark ettiğin için teşekkürler. Denetim ve kaynak eşleştirmesini ayrı inceleyelim.

**#4082:** Türkçe ayrışık harfleri düşündüğün için teşekkürler. Gerçek bir terminal çıktısında yaşandıysa örneğini görmek isterim.

21:00 turu sonunda 121 karar, 44 kabul (42 main, 2 bu dal), 77 bırak.


## 22:00 turu

Main aynı. 40 yeni açık PR tarandı; 35 kapsam dışı (test konsolidasyonu #4115 web-kopru'ya da dokunuyor), 5 ekler. #4041 ve #4065 aynı head ile açık. Önceki 12 bırak açık; #4069 yeni head `02a1d55edb4f84d24f84125fcf604172ff3dcecb` yine yazma koruması sınırı, ayrı değerlendirme, test yok.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #4089 | al | 5c6bcdad11d2a84c2327bee0e5a882667bfd40fb (merge); 40c62303539114da7cd8b74b2f35ceed7dc5030a (katkıcı) | Merkezde kapalı görev de çalışacakmış gibi tarih gösteriyordu; aylık başarısız denemenin bir sonraki günlük kontrolü görünmüyordu. Yalnız görünüm, izin veya zamanlayıcı davranışı değişmedi. |
| #4093 | bırak | 94a8a429338b1c10ce9635cd17ea0cf4667ab670 (katkıcı) | İlk rapor hatasında konuşma ve not taramasını 28 güne kadar genişletiyor. Kaynak kapsamı ve veri aktarımı etkisi ayrı değerlendirilmeli. |
| #4097 | bırak | d50cb848eb1d457a0ddc476b008c8bf343e7bb71 (katkıcı) | Sadece büyük JSON test girdilerini değiştiriyor; iddia edilen Python 3.15 macOS ortamı yok. Native doğrulama gerekli. |
| #4098 | bırak | fa523d0c261c8a948f452967b3c1c38f3dc7d31c (katkıcı) | Miktarı değişen önerinin önceki retle ilişkisini ve tarih normalleştirmesini değiştiriyor; karar uyumu ayrı inceleme ister. |
| #4103 | al | bed6d25170aadb31f99028dcf2f36e642e2bb70d (merge); fe40729e9aea86f1cdb2375cffa4aba9066120a4 (katkıcı) | Git 2.53 sürümünde bildirilen geçici fetch ref hatası mevcut üç denemelik mekanizmanın dışında kalıyor. Dar hata mesajı eklendi; diğer hata yeniden denenmiyor. |

### Testler

- Linux Python 3.12.16 / Git 2.56.1, boş geçici HOME, sentetik yerel kovan ve test verisi, gerçek servis yok.
- Exact main + yalnız test yamaları: `tests.v3_extras_hivemind_test.HivemindPackTest.test_a_fetch_lock_message_from_git_2_53_is_retried` RED (tek fetch, hata), mevcut gerçek yerel ref kilidi testi Git 2.56.1 ile PASS. `test_runner.Flow.test_center_shows_only_the_reports_that_can_run`, `test_center.CenterTests.test_monthly_retry_is_due_at_the_next_daily_check`, `test_research_date_disappears_when_the_next_cycle_is_no_longer_permitted` RED (yanlış takvim tarihleri), toplam 5 test/10 alt hata. Yamalar geri alındı, baseline temiz.
- #4089 birleşik: yukarıdaki üç merkez/runner testi, `test_center.CenterTests.test_next_research_time_follows_the_cadence_and_the_continuous_grant`, #4041 iki regresyon testi, `test_relative_links` altı test: 12/12 GREEN.
- #4103 birleşik: aynı 12 Rüya testi + `tests.v3_extras_hivemind_test.HivemindPackTest.test_a_fetch_that_meets_another_command_s_fetch_is_repeated`, `test_a_fetch_lock_message_from_git_2_53_is_retried`, `test_two_members_exchange_and_read_once`: 15/15 GREEN. Git 2.53 hata metni taklitle doğrulandı, native sürüm 2.56.1. Git diff --check temiz; uzak iki ebeveynli kod ağaçları yerelle aynı.
- Bırakılan üç PR statik değerlendirme, test yok. Tam CI, macOS/Windows, Git 2.53 native ve Python 3.15 doğrulanmadı.

### Katkıcı yanıt taslakları

**#4089:** Yanlış gösterilen çalışma tarihini yakaladığın için teşekkürler. Merkez artık kapalı işi planlı göstermiyor, aylık tekrar günü de doğru görünüyor.

**#4093:** İlk haftalık raporun eksik kalmasını fark ettiğin için sağ ol. Sonraki taramanın daha geniş kapsamını ayrıca doğrulamamız gerekiyor.

**#4097:** Farklı Python sürümlerindeki test sonucunu paylaştığın için teşekkürler. macOS 3.15 üzerinde doğrudan doğrulama gerekiyor.

**#4098:** Miktar değişikliğini fark ettiğin için teşekkürler. Önceki ret kararlarıyla uyumu ayrı inceleyelim.

**#4103:** Yeni Git hata mesajını yakaladığın için sağ ol. Geçici fetch hatası sınırlı yeniden deneniyor, diğer hata normal şekilde gösteriliyor.

22:00 turu sonunda 126 karar, 46 kabul (42 main, 4 bu dal), 80 bırak.


## 23:00 turu

Main aynı; #4041, #4065, #4089, #4103 açık ve önceki head'lerde. 26 yeni açık PR tarandı; 21 kapsam dışı, 5 ekler. Bu turda yeni kabul yok.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #4132 | bırak | e380b9e738c84d1cd9b9ba7b8f0c266ea1436f2f | Panel oturum açma belirtecinin eşzamanlı tüketimi, kimlik doğrulama sınırı. Ayrı güvenlik incelemesi gerekli. |
| #4142 | bırak | 4a784ca8f193861b39b3c81ffdfe35b546a71355 | Windows süreç ağacı sonlandırma ve kill yedeği üç modülde değişiyor. Native işlem temizliği doğrulanmadı. |
| #4160 | bırak | db373c004ed4d62f4ae15376ba275f2dc897adbb | Kurulum, skill-import ve araştırma döngüsünü zamanla kesiyor; gerçek askıda kalma örneği eksik, geçerli uzun işlem ve yarım kurulum etkisi değerlendirilmeli. |
| #4164 | bırak | d8205bca650d19987087b8591778e3f1e19bcf6e | Şema yardımcılarının refactor'u. Kullanıcı hatası veya veri kaybı için düzeltme değil. |
| #4166 | bırak | c033e09e668c3c6514283e5309462f70e710af3d | SQL sorgu sayısı optimizasyonu; gerçek süre etkisi gösterilmemiş, eski/ilişkisiz olayların toplu okunması davranışı değiştirebilir. |

### Testler

Beş PR için yalnız statik değerlendirme; #4132 ve #4142 metadata, diğer üçü kod yaması. Yeni kod/test koşusu yok; mevcut dalın önceki 15/15 sonucu kendi kapsamıyla sınırlıdır. Main'e yazılmadı.

### Katkıcı yanıt taslakları

**#4132:** Oturum belirteci ayrıntısını bildirdiğin için teşekkürler. Kimlik doğrulamasıyla ilgili bu değişikliği ayrı güvenlik incelemesine bıraktım.

**#4142:** Windows'ta süreç temizliğine dikkat ettiğin için sağ ol. Gerçek Windows ortamında süreç ağacının doğru kapandığını doğrulamak gerekiyor.

**#4160:** Bekleyen alt süreçleri düşündüğün için teşekkürler. Kesilen kurulum ve uzun araştırma işlemlerinin durumunu koruyan çözümü ayrı değerlendirelim.

**#4164:** Yinelenen yardımcıları fark ettiğin için sağ ol. Şimdilik işlevsel hata düzeltmelerine öncelik veriyoruz.

**#4166:** Sorgu sayısını ölçtüğün için teşekkürler. Kullanıcı tarafındaki süre etkisini ve eski kayıtların davranışını ayrı görmek isterim.

23:00 turu sonunda 131 karar, 46 kabul (42 main, 4 bu dal), 85 bırak.


## 30 Aralık 00:00 turu

Main aynı, 10 yeni açık PR; 7 kapsam dışı, 3 ekler. #4041, #4065, #4103 eski head ile açık. #4089 katkıcı head güncellendi; aynı PR'ın tamamlayıcı değişikliği alındı. #4049 yeni head `8861dfcb7e7db997a33b97f82e99bd39a90920d0`; önceki kanıt/karar sınırı kapsamında bırak sürüyor, yeni test yok.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #4089 | önceki kabul güncellendi | 422ff42c412503bb90be9eb18a16bd50a7e8c1bd (merge); 971b651a9c2e6a14541c1709af08b60e43f4ee21 (yeni katkıcı head) | Bilgisayar ayın ilk günlük kontrolünde kapalıysa merkez bir sonraki ayı değil sonraki günlük kontrolü göstermeli. Yalnız takvim görünümü. |
| #4167 | bırak | 4e74c40d9cb028b1d562c0d8c79f478d93e6eb74 | 24 test dosyasını 13'e taşıyan büyük konsolidasyon, işlevsel kullanıcı düzeltmesi değil; mevcut katkıcı testleriyle çakışma ve keşif kapsamı ayrı incelenmeli. |
| #4171 | bırak | 9f9afbb5a626ace8de94f6f28f082400d2e896a9 | Projeler arası aylık bağlam tekilleştirmesini değiştiriyor; kaynak kapsamı ve bütçe etkisi ayrıca doğrulanmalı. |
| #4173 | bırak | bb45840c1696e4ca53c8f125a019d9472def10a8 | Kartın iptal ve görünürlük kararını değiştiriyor. Karar/kanıt sınırı ayrı inceleme gerekli. |

### Testler

- Exact main ve önceki birleşik dal üzerinde yeni #4089 yalnız test yaması: `test_center.CenterTests.test_missed_first_monthly_check_is_not_a_month_of_waiting` RED iki ağaçta da (sonraki ay görünüyor). Test yamaları geri alındı, iki ağaç temiz.
- Yeni #4089 head ile birleşik ağaç: önceki turdaki 15 test + yeni test: 16/16 GREEN. Linux Python 3.12.16, Git 2.56.1, sentetik yerel test; gerçek model/servis yok. Diff --check temiz, uzak ağaç yerelde test edilenle aynı. Tam CI yok.
- Yeni üç bırak statik; #4173 ve #4167 metadata, #4171 kod yaması. Yeni test yok.

### Katkıcı yanıt taslakları

**#4089:** Ayın ilk kontrolü kaçtığında oluşan takvim hatasını da yakaladığın için sağ ol. Tamamlayıcı düzeltme hem önceki hem yeni testlerden geçti.

**#4167:** Test düzenine gösterdiğin emek için teşekkürler. Daha geniş test taşıma işini ayrı incelemeye bırakıyorum.

**#4171:** Aynı hedefin iki projeye ait olabileceğini düşündüğün için sağ ol. Aylık kaynak seçiminin kapsamını ayrıca doğrulayalım.

**#4173:** Açık iptal satırını fark ettiğin için teşekkürler. Eski kartların görünürlük kararını ayrı inceleyelim.

Toplam 134 karar, 46 kabul (42 main, 4 bu dal), 88 bırak. #4089 yeni head aynı kabulün güncellemesidir.

## 31 Aralık 00:00 UTC, arşiv kapanışı

#4041, #4065, #4089 (güncel head) ve #4103 Echo tarafından 30 Aralık 23:53:39 UTC'de main'e alınmış. GitHub PR durumu merged ve dört head de `0c62535d8f7442a321ba8b559362284c2dc72ef1` main'in atası olarak doğrulandı. Bu turda yeni kod veya test yok; bir sonraki sürümün tam CI'ı burada doğrulanmadı.

Önceden bırakılan 23 PR'ın 10'u Echo tarafından birleştirilmiş (#4034 #4040 #4049 #4054 #4060 #4093 #4097 #4164 #4166 #4171); 13'ü birleşmeden kapanmış. Önceki Dot kararları değişmiyor. Toplam 134 karar: 46 kabulün tümü main'de, 88 bırak. `dot/ekler-7` artık yalnız rapor arşivi; tamamını yeniden merge etmeyin. Yeni uygun PR gelirse güncel main'den `dot/ekler-8` açılacak.

## 31 Aralık 08:00 UTC, yeni performans önerileri

Güncel main: `0c62535d8f7442a321ba8b559362284c2dc72ef1`. Altı yeni açık PR, üçü Echo kapsamı (#4261 #4265 #4266), üçü ekler. Arşiv yalnız rapor için güncelleniyor; yeni kod dalı yok.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #4262 | bırak | 6589df12ab11dba23042825e3d15d8a743db0417 | Dosya bazlı commit yerine tüm tarama boyunca tek işlem. Beklenmedik hata/kesinti önce tamamlanmış dosyaların ilerlemesini de geri alır; yazma kilidi süresi değişir. Ölçülen performans kazancı ayrı değerlendirmeye uygun, kullanıcı hatası düzeltmesi değil. |
| #4263 | bırak | 496bfe4f596f8a75a6effb34bee70ae7d5851e50 | Maskeleme sonucunu çağrı içinde önbelleğe alıyor. Görünürlük ve gizlilik sınırında performans değişikliği; eşdeğerlik testi iki kez aynı yeni yolu çalıştırıyor, paket özeti de güncel değil. |
| #4264 | bırak | 0eb383b0fde7adeccb40d4de89ea32bf74b7ce42 | Şifreleme ve çözme uygulamasını performans için değiştiriyor. Hata düzeltmesi değil, kriptografik eşdeğerlik ve kaynak tüketimi ayrı uzman incelemesi gerektirir. |

### Testler

Üçü için statik kod ve test yaması okundu. Yeni test çalıştırılmadı; katkıcının Windows ölçümleri bağımsız doğrulanmadı. Kullanıcı verisi, güvenlik deneyi veya servis çağrısı yok.

### Katkıcı yanıt taslakları

**#4262:** Dosya alımının maliyetini ölçtüğün için teşekkürler. Bir dosya hatasından sonraki ilerleme ve kesinti durumundaki kalıcılığı ayrı incelemek istiyorum.

**#4263:** Rüya tablosundaki tekrarlanan hesapları bulduğun için sağ ol. Maskeleme eşdeğerliğini eski kodla doğrudan karşılaştırmak ve paket doğrulamasını tamamlamak gerekiyor.

**#4264:** Hız ölçümleri ve kapsamlı uyumluluk örnekleri için teşekkürler. Şifreleme yolundaki değişiklikleri ayrı güvenlik incelemesine bırakıyorum.

Toplam 137 karar, 46 kabul (tamamı main), 91 bırak. Arşivin bütünü tekrar merge edilmemeli.

## 31 Aralık 16:00 UTC

Main `cc569922d3fef19212cdea86560b4fe3fc9e8a1e` oldu. #4274 çekirdek yedek kapsamı, Echo alanında. #4262–4264 aynı head ile açık.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #4273 | bırak | d006c23061666f2fff9948a9df9b75157a18aab0 | Yeni Sinir Sistemi eklentisi ve 1702 satırlık özellik; mevcut hata düzeltmesi değil. Yerel gözlem, rapor yazımı ve veri kapsamı ayrı ürün incelemesine uygun. |

Test: yalnız metadata ve değişen dosya listesi incelendi; yeni test veya kod çalıştırılmadı. Katkıcı yanıt taslağı: Kasa sağlığı ve kullanım görünürlüğü üzerine emek verdiğin için teşekkürler. Bu tur yalnız hata düzeltmelerini alıyoruz, yeni eklentiyi ayrı ürün ve gizlilik değerlendirmesine bırakıyorum.

138 karar, 46 kabul main'de, 92 bırak. Arşiv bütünüyle merge edilmemeli; yeni uygun hata düzeltmesinde güncel main'den dot/ekler-8.
