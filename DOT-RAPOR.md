# Dot: Ekler turu 2

28 Aralık 2026, 23:00 UTC. Taban: c7c3830be845133dc5e045a31cb926c312e11607.
İlk turun 12 kabulü main'e birleşti; önceki 26 kararın raporu: [dot/ekler](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler/DOT-RAPOR.md).

## Kararlar

- #3513 | bırak | 4de5448801d370372ff12d334ba9de091fcfde0e | Silme onayı sınırını değiştiren platforma bağlı davranış; düşük riskli sıradan hata olarak alınamaz.
- #3512 | bırak | 2ef642f81a765a3eaea68af0ef60dce2c39bdba3 | Koruyucu komut filtresi değişiyor; bağımsız güvenlik ve platform doğrulaması olmadan kabul edilmedi.
- #3511 | bırak | 2e95aeef2e8955f778f75475c2b7789029e9ddfe | Yazma sınırının geniş kapsamlı değişimi ve ek dokümantasyon; bağımsız güvenlik incelemesi gerektiriyor.

## Test ve belirsizlik

Üç PR'ın dosya kapsamı, başlığı, head ve değişiklik boyutu kontrol edildi. Güvenlik sınırı davranışlarını değiştirdikleri için düşük riskli bakım turunda kodları birleştirilmedi ve güvenlik açığı yeniden üretilmedi. Test çalıştırılmadı; doğruluk iddiası yok. Bu turda sadece bu rapor değişti.
#3515 Web Köprü ve #3508, #3509, #3514, #3516 çekirdek alanı Echo kapsamında.

## Katkıcı yanıt taslakları

**#3513:** Bu ayrıntı için teşekkürler, emek vermişsin. Silme onayı davranışını etkilediği için daha kapsamlı incelemeye ayırıyoruz.

**#3512:** Koruma tarafındaki katkın için teşekkürler. Bu değişikliği aceleye getirmeden bağımsız değerlendirmek istiyoruz.

**#3511:** Eline sağlık, bu konuyu gündeme taşıman değerli. Yazma sınırına dokunduğu için ayrı güvenlik değerlendirmesinde ele alacağız.

## 29 Aralık 2026, 00:00 UTC turu

Taban: c7c3830be845133dc5e045a31cb926c312e11607. Altı bağımsız Astra 6.2 incelemesi; 6.3 bu oturumda çalışmadı. 24 yeni kapsam içi PR, 12 kabul, 12 bırak. Birleşik ağacın her kabulünden sonra yalnız dot/ekler-2 dalına gönderildi. Katkıcı commitleri merge ebeveyni olarak korundu, kendi küçük düzeltmeler ayrı commit.

### Kararlar

- #3520 | al | head bbc3297d6be51210cd03c1df4c038a8524139f51, merge 84923b1ac442e82175bf2fb4f78e951ec8938b0c | Liste içi kod bloğu görev sayılmıyor; 3 yeni test main'de red (8 alt vaka), birleşik 15 Review testi yeşil.
- #3524 | al | head 63ab250785282902659e2bfa238765ed1830977d, merge 8ecd4918f6789d8395558af55616c70f84bf6c22 | Aynı özetli farklı beceri adımlarının kartı kayboluyor; 1 yeni test main'de red, birleşik 3/3. Önceki ret korunuyor.
- #3527 | al | head 72ba7e642faa73a90f9823db19883decc4a4d76a, merge 6962f3ce62d646b72c0b25124e44a426a54f1495 | BOM ile başlayan JSONL satırları özetten düşüyor; 2 alt vaka red, ilgili 5/5 yeşil.
- #3534 | sadeleştirip al | head 0f6b47abd1d75b0c1021b77f00a0559c17b7c9b7, merge 0129978aea95b94768dfd3dbc44561fdbbdbf1f1; ek 076664b83a491b271b6742e2c69e957639d768f2 | Aynı projenin kanıtı iki proje sayılmasın; 3 yeni test red, 16/16 yeşil. İkili taramayı doğrusal hale getiren ayrı commit aynı karar davranışını koruyor.
- #3573 | al | head 17918ab94168dacbf35a6144bbc0f108c4bd4013, merge 4c75cdffb0370968ef82276942332ac53dfb7292 | Model isteği gönderilmeden duran işin hakkı azalıyor; yeni test main'de red, 7/7 yeşil. Sürekli ön kontrol hatasının günlük taramayı yineleme olasılığı var.
- #3576 | bırak | head ede07150985fead2857b09df6754b19d858713a0 | Kalıcı oturum özetleri ve kaynak eşdeğerliği davranışını değiştiriyor; yeni gizlilik ve köken politikası. Statik inceleme, test yok.
- #3578 | bırak | head 2e05e4af78406f91e47a34b5822cf944d8cf3781 | Haftalık not/sohbet okumasını dört haftaya genişletiyor; dokuz dosya, yeni kalıcı başlangıç değeri. Statik inceleme, test yok.
- #3542 | al | head c72acea1127cb07986d982d0bf9fceabf9c5e63c, merge 11a9693c0f760535e2e416d49513129108e25338 | Gönderilmemiş zorunlu üretim eski görsel/ücret kaydını kaybediyor; iki yeni test red, birleşik 15 sahte sağlayıcı testi yeşil.
- #3571 | sadeleştirip al | head e715d77f7c66554aa51c589fde09a45d12e2c753, merge 1ed2b6ee05ad8fac1fece69ac58b98fff7f114d0; ek f9e3d769e083760717315951b0f3aa627c6b0353 | Yanıtı belirsiz ücretli iş tekrarlanıyor; sahte sağlayıcıda main red, katkıcı testi green. Ayrı düzeltme yalnız kesin bağlantı başarısızlığında tekrar; belirsiz bağlantı kesilme testi de yeşil.
- #3590 | bırak | head 2e93f17064139fd26f9b98298067de7fb16b5c8d | Sentetik eski yarım koşuda mevcut kayıtlı ücret 0.0305 iken PR toplamı sıfırlıyor; yeni test red/green olsa da eski veri kaybı karşı örneği var.
- #3574 | bırak | head f064be6c4e73b7b68a409ac25b18b72bf1fcf01d | Sentetik başarısız yenileme red/green; ancak statik inceleme yeni denemenin uyarı ve kullanım özetini eski kayıtla değiştirebildiğini gösterdi. Ayrı doğrulama gerekiyor.
- #3575 | bırak | head 381d397fe4bdea9158707843ff9cdc5229ccec13 | Sentetik farklı kanıta eski insan doğrulaması taşındı; mevcut PR'ın 23 testi bu durumu kapsamıyor. İnsan kararı eşleştirmesi hassas.
- #3581 | sadeleştirip al | head 4dcded2326f174e6a6cd05ac29a0009247b0119b, merge 21db912592cc18a955796658a1c632da1fb353e3; ek 2b6107bed80c7b58d8244514314e26caa949f272 | İstenen andaki değil sonraki VFR kare geliyordu; iki format red, yeşil. Ek küçük sınır düzeltmesi ile 19.999 saniye doğru; 46 ilgili test geçti.
- #3591 | sadeleştirip al | head 460b73a82f5aa01a5734c7e644110e75a1ce3780, merge c04375d5cd8b39633cd0284bc2b38ab3c8cc1ea1; ek 47f19b1091eaa9388e561995379b68a6d9b45b6e | Yakın zamanlarda kare dosyaları üst üste yazılıyor; main red, yeşil. Ayrı commit milisaniye hassasiyetiyle 4ms aralıkta testi geçirdi.
- #3587 | al | head 78e6bdc6cab1798684ccf25a74c960b0d36355d8, merge 89fa0e526486ee799949c8bc21a5574860b6953d | Uzun çıktıda dört yeni tanı ifadesi kırpılıyor; 4 alt vaka red, 17 test 16 geçti 1 mevcut skip.
- #3588 | al | head c1d506983f549392404c00de6a45d99f20c4bdd0, merge cfedfbdb44d33c7314e9210faca42b5551eed683 | Türkçe 5 yeni arıza ifadesi main'de red; 17/17 yeşil. Mevcut sezgisel dil eşleşmesinin kapsamı genişliyor.
- #3592 | bırak | head 1b8f759d0349df79fdad2a8c8a92ea584dd7f095 | Başka kanca durdurduğunda da kanıt incelemesini tümden atlayabilen denetim davranışı; tek test yeterli değil. Statik inceleme.
- #3582 | bırak | head c71ee620d4bc6bbaedaf3e85d4f4dfa1d88da831 | Zorunlu kalıcı günlük ve süreç genelinde stdout/stderr çoğaltma; dosya açılamazsa servis başlamayabilir, Windows doğrulanmadı. Statik inceleme.
- #3585 | bırak | head 6fac396d49ad01b30e4905330962fdb10350388d | README ve SKILL değişikliği, dışa dönük eş bildirim davranışı; kapsam geniş, test yok.
- #3579 | bırak | head a2ba199d5c858b2231446c30381d274b436e8a39 | Sıralama sorunu testle doğrulandı; fakat araç grubunun 25 satır sınırını kaldırıyor ve yeni kalan sayısı gösterimi ekliyor. Bu haliyle bırak.
- #3594 | al | head eeeedfd759c7e43e8836c4d20551b01499425141, merge 75b8ace3469f8fd4208b288debf30fc88ff49932 | 365 günlük grafiğin son günleri SVG dışında; main red, birleşik 21/21 yeşil.
- #3569 | bırak | head ec6fc8f6f52257eeb2a9ff68abf06da6910da7a4 | Silme onayı ve bileşik komut yorumlama sınırını değiştiriyor; güvenlik sınırı, test yok.
- #3584 | bırak | head 73d0e3dc0794b1efd36c2891ad8d785312d4f0c0 | Silme onayından istisna verilen geçici dosyaların kapsamını değiştiriyor; güvenlik sınırı, test yok.
- #3593 | bırak | head 986d162cd09236dec928e537f4c4b07563ac7319 | Silme onayı sınırında alıntı ayrıştırma, ek README; güvenlik sınırı ve yasak dosya için ayrı inceleme, test yok.

### Birleşik testler

- Linux Python 3.12, her test için ayrı geçici HOME; yalnız sentetik notlar, günlükler, videolar ve sahte yerel sağlayıcı. Gerçek ücretli istek, ağ dışı sağlayıcı veya kullanıcı kaydı yok.
- Rüya: `test_review.Review`, `test_strategy.StrategyTests`, BOM/haftalık özet 5, teslim 3, otomasyon ve paket özeti 7 seçili test; birleşik son ağaçta 46/46. PYTHONPATH tests:extras/ruya:extras/ruya/research:extras/ruya/auto:template/.claude/scripts; BEYIN_ENGINE_ROOT template/.claude/scripts. Bütün Rüya paket testlerinin ve gerçek sağlayıcıların sonucu değildir.
- Kapak: `tests.v3_extras_kapak_uretimi_test.ApiPathTest` içinden 15 sentetik yerel sağlayıcı/koşu/kayıt testi 15/15. Ücretli çağrı yapılmadı; JPG önizleme dönüştürücü uyarısı mevcut.
- Kulak-Göz: `python3 -m unittest tests.v3_extras_kulak_goz_input_test tests.v3_extras_kulak_goz_test` 46/46; sentetik ffmpeg video. Milisaniyeden daha yakın veya her kodek için garanti yok.
- Uzun çıktı: `python3 -m unittest tests.v3_extras_uzun_cikti_test` 17 test, 16 başarılı ve mevcut 1 skip. Geçiştirme: `python3 -m unittest tests.v3_extras_gecistirme_denetcisi_test` 17/17 (kapalı olmayan dosya ResourceWarning). Panel: `python3 -m unittest tests.v3_extras_kullanim_paneli_test tests.v3_panel_async_state_test` 21/21, sentetik DOM.
- Toplam 162 test, 161 geçti, 1 mevcut skip. İlk regresyon testleri c7c3830 main'de test-only olarak red, PR ve birleşik ağaçta green. Yalnız belirtilen testler koşuldu. Windows/macOS ve diğer Python sürümleri, tüm repo CI veya gerçek sağlayıcılar doğrulanmadı. Bırakılan güvenlik sınırı PR'larında güvenlik açığı deneyleri yok. Main, PR durumları, yorum ve sürüm değişmedi.

### Katkıcı yanıt taslakları

**#3520:** Kod bloklarındaki bu ayrıntıyı yakaladığın için sağ ol. Görev sayımı artık daha doğru.

**#3524:** Bu karışıklığı yakalaman çok iyi olmuş. Farklı becerilerin kartlarını ayrı tutan düzeltmeni aldık.

**#3527:** Döküm biçimindeki bu ayrıntı için teşekkürler. Özette kaybolan satırları koruyoruz.

**#3534:** Kanıtları ayıran düzeltmen için teşekkürler. Büyük geçmişlerde de hızlı kalması için taramayı küçülttük.

**#3573:** Deneme hakkının gereksiz harcanmasını fark ettiğin için teşekkürler. Gönderilmiş isteklerin mevcut sınırını koruduk.

**#3576:** Eski dökümlerle ilgili gözlemin için teşekkürler. Kaynak doğrulama davranışını değiştirdiği için ayrı inceleme gerekiyor.

**#3578:** Eksik haftaların rapora katılması fikri değerli, teşekkürler. Okuma kapsamını genişlettiği için ayrı değerlendireceğiz.

**#3542:** Eski görsel ve ücret kaydını koruyan katkın için sağ ol. Yarım kalan koşularda bu ayrıntı önemli.

**#3571:** Gereksiz ücret riskini fark ettiğin için teşekkürler. Belirsiz bağlantı hatalarında da tekrar isteğini sınırladık.

**#3590:** Ücret toplamındaki farkı yakaladığın için teşekkürler. Eski yarım koşuların ücretini de koruyan bir çözüm gerekli.

**#3574:** Eski yanıtları korumak önemli, teşekkürler. Başarısız yeni denemenin raporu da kaybolmamalı.

**#3575:** Geri bildirim kayıtlarını koruma fikri için teşekkürler. Değişen kanıta önceki kararı taşımamak gerekiyor.

**#3581:** Kare zamanlamasındaki sorunu yakaladığın için sağ ol. Bir milisaniye sınırını da düzelttik.

**#3591:** Yakın karelerin birbirini silmesini fark ettiğin için teşekkürler. Dosya adını milisaniye hassasiyetine çıkardık.

**#3587:** Tanı satırlarının görünür kalmasını sağladığın için sağ ol. Hataların anlaşılması için önemli bir katkı.

**#3588:** Türkçe ifadelerdeki boşluğu yakaladığın için teşekkürler. Testlerle doğrulayıp aldık.

**#3592:** Tekrar sayımı yakaladığın için teşekkürler. Diğer durdurma nedenlerindeki kanıt denetimi de korunmalı.

**#3582:** Günlüklerin tutarlı olmasına katkın için teşekkürler. Başlatmayı etkilememesi ve platform davranışı için ayrı inceleme gerekli.

**#3585:** Bildirim geri bildirimi için teşekkürler. Dışarıya gönderilen alındı bilgisini değiştirdiği için ayrı değerlendireceğiz.

**#3579:** Sıralama hatasını fark ettiğin için sağ ol. Sadece sıralamayı düzelten daha küçük değişiklik uygun olur.

**#3594:** Uzun dönem grafiğini düzeltmen için teşekkürler. Son günler artık grafiğe sığıyor.

**#3569:** Bu komut biçimini gündeme getirdiğin için sağ ol. Onay davranışı ayrı güvenlik incelemesi gerektiriyor.

**#3584:** Geçici dosyalardaki gereksiz soruları bildirdiğin için teşekkürler. Onay istisnalarını dikkatle değerlendirmek gerekiyor.

**#3593:** Telefon klavyesiyle ilgili ayrıntıyı bildirdiğin için sağ ol. Onay sınırını etkilediği için ayrı inceleyeceğiz.

## 29 Aralık 03:00 UTC karar güncellemesi

Main: 2f6b73472d77e498c54d6acd76142bd68ed62602. #3520 ve #3524 depo sahibi tarafından merge edilmeden kapatıldı. Gerekçeler, ilk red/green testlerimizin kapsamadığı gerçek kullanım karşı örnekleri içeriyor. Bu nedenle iki kabul kararını geri çekiyorum; aşağıdaki eski merge commitleri dal geçmişinde kayıt olarak duruyor, main'e taşınması önerilmiyor. Dalı yeniden yazmadım.

- #3520 | bırak (güncellendi) | bbc3297d6be51210cd03c1df4c038a8524139f51 | Liste içinde başlayan kod bloğu girintisiz kapanırsa gerçek görevler gözden kaçıyor. İlk test bu kullanıcı yazımını kapsamıyordu. Kapanış gerekçesi: https://github.com/avenoxai/avenoxbeyin/pull/3520
- #3524 | bırak (güncellendi) | 63ab250785282902659e2bfa238765ed1830977d | Aynı becerinin farklı ifadelerle yinelenmesi çok sayıda açık karta dönüşebiliyor. İlk test tekrar varyasyonlarını kapsamıyordu. Kapanış gerekçesi: https://github.com/avenoxai/avenoxbeyin/pull/3524

Yeni kod veya test çalıştırılmadı. İkinci turun on temel PR'ı main'de; üç kapak ve kare hassasiyeti tamamlayıcı commitindeki davranışlar henüz main'de doğrulanmadı. Eski dal bütün olarak birleştirilmemeli; kabul edilen eksik küçük düzeltmeler ayrı değerlendirilmelidir.

Katkıcı yanıt taslakları: #3520 için teşekkürler, girintisiz kapanışla gerçek işlerin kaybolmaması önemli. #3524 için teşekkürler, farklı öneriyi korurken aynı önerinin tekrarlarını da engellemeliyiz. İki kararın da karşı örnekle değiştiğini kaydetmek istedik.
