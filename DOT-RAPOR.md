# Dot: ekler turu

28 Aralık 2026. Taban: `167606f8ba9d2cbee5312532be84c04bd28c1d46` (main). Dal: `dot/ekler`. Kodlu son commit: `0568d2d600d346404f901430c740d0cd76118df0`.

24 PR statik incelendi. 11 alındı (2'sinde ayrı daraltma commit'i), 13 bırakıldı. Katkıcı commit'leri iki ebeveynli merge commit'leriyle korundu. Main, PR durumları, yorumlar ve sürüm değiştirilmedi. Web köprüsü ve yasaklı dosyalara dokunulmadı. GitHub CLI oturumu olmadığından her doğrulanmış yerel ağacın SHA'sı yetkili GitHub bağlantısıyla aynı ağaç olarak yayınlandı; her seferinde dal yeniden çekilip fark olmadığı doğrulandı. Aşağıda commit'ler GitHub üzerindeki merge veya katkıcı head SHA'larının kısa halleri.

## PR kararları ve katkıcıya yanıt taslakları

| PR | Karar | Commit | Neden | Yanıt taslağı |
| --- | --- | --- | --- | --- |
| #3352 | Bırak | 06e98fba | Gizlilik denetimi ve veri gönderme sınırı değişiyor; bağımsız savunmacı inceleme gerekli. Açık yeniden üretilmedi, dış çağrı yok. | Gizlilik konusunu gündeme getirdiğin için çok teşekkürler. Bu sınırı değiştiren kodu daha ayrıntılı incelemeden almayalım. |
| #3298 | Bırak | 690ba83f | Otomatik akışta büyük iş için açık onay sınırını değiştiriyor. Basit hata değil. | Sorunu anlattığın için teşekkürler. Büyük işler için mevcut onay adımını koruyalım. |
| #3300 | Bırak | f7edec6e | Daha önce karara bağlanan adayın sessizce park edilmesi ve eski reddetme testinin değiştirilmesi ayrıca karar doğruluğu incelemesi gerektiriyor. | Yinelenen konunun tüm raporu boşa çıkarmasına dikkat çekmen iyi olmuş. Karar geçmişi ve yeni önerilerin kaybolmadığını ayrıca doğrulayalım. |
| #3301 | Bırak | b816b5a9 | 7 günlük aralık önceki pazar sabahını yeniden kapsayabilir; net zaman sınırı kanıtı yok. | Pazar sonrasındaki notları yakalama ihtiyacını anladım. Önceki dönemle çakışmayan bir zaman aralığını doğrulamamız iyi olur. |
| #3302 | Al | 85d0e25b | Yazılan sentetik dökümde kısa, sınırlı yeniden okuma. Sürekli değişen veya bozuk dosya yine reddediliyor. Ortak 3.42.0 özet değeri yayın etiketi `ca0f9925` altındaki 67 dosyayla hesaplanıp eşleşti. | Açık oturumdaki geçici değişim için güzel bir düzeltme, eline sağlık. Bekleme sınırlı ve dosya durulmazsa hata sürüyor. |
| #3417 | Bırak | dd0c2e62 | Üç saatten uzun süren gerçek işi de başarısız gösterebilir, platform ve elle başlatma kapsamı net değil. | Yarım kalan işlerin görünmesini sağlaman önemli, teşekkürler. Gerçekten süren uzun bir işi yanlış işaretlemeyecek çözümü doğrulayalım. |
| #3422 | Bırak | 23be6b79 | Genel OSError'da uzun bekleme kalıcı ve geçici hataları ayırmıyor. | Bekleyen işlerin çakışmasını ele aldığın için teşekkürler. Yalnız geçici çakışmayı yeniden deneyen daha dar bir çözüm arayalım. |
| #3424 | Bırak | 9cc28e24 | Rüya README.md değişiyor; proje seçimi ve okuma kapsamı da yeniden doğrulanmalı. | Kurulumun doğru proje dizinini bulması önemli, teşekkürler. Bu dosya kapsamı ve okuma sınırı ayrıca ele alınmalı. |
| #3293 | Al | 54a95e23 | Yarıda kalan zorunlu yeniden koşuda tamamlanan işlere gereksiz ikinci üretim önerilmesini önlüyor; yalnız yerel sahte sağlayıcı ile doğrulandı. | Yarıda kalınca gereksiz tekrar üretimi önlediğin için teşekkürler. Sahte sağlayıcıyla iptal ve devam akışı geçti. |
| #3295 | Bırak | 4add751f | Eşzamanlı manifest tutarlılığı ve kilit edinme başarısızlıkları için yeterli kanıt yok. Gerçek ücret veya sağlayıcı çağrısı incelenmedi. | Çakışan üretimleri gündeme getirdiğin için teşekkürler. Manifest tutarlılığını kesinleştirmeden bu değişikliği almayalım. |
| #3309 | Al | eecd2d57 | Dönüştürücü, çağıranın stdin girdisini tüketmiyor. | Terminaldeki giriş kaybını düzelttiğin için eline sağlık. Önce ve sonra testi beklenen sonucu verdi. |
| #3423 | Bırak | 867ff6e1 | Tamamlanmış olabilecek ücretli çağrıda otomatik tekrar; tekrar ücret alınmayacağına dair sağlayıcı kanıtı yok. | Eksik yanıt sorununu yakaladığın için teşekkürler. Tekrarın ikinci bir ücrete yol açmayacağını doğrulamadan almayalım. |
| #3425 | Al | 8c75a09e | Elle düzenlenen kapağın galeri önizlemesi eski JPG'ye takılmıyor; sahte yerel üretim denemesi. | Değiştirilen kapağı koruyup galeride doğru görseli gösteren düzeltme için teşekkürler. Testte eski önizleme sorunu çözüldü. |
| #3296 | Bırak | a1822080 | Silme onayı ve güvenlik sınırı; savunmacı inceleme gerekli. Silme açığını yeniden üretmedim. | Silme güvenliğine dikkat çektiğin için çok teşekkürler. Onay sınırı değişmeden ve bağımsız değerlendirmeden geçmeden almayalım. |
| #3299 | Al | f1eacbc7 | Sentetik eksik süreli MKV/WebM kaydı ffmpeg/ffprobe ile okunuyor. Çok uzun kayıt performansı native ölçüm gerektirir. | Tarayıcı kaydı gibi süresi yazılmayan dosyaları ele aldığın için teşekkürler. Gerçek ffmpeg ile üretilen deneme kaydı geçti. |
| #3303 | Al | e1f25379 | Geçici Git referans kilidinde sınırlı tekrar. Yerel geçici depoyla test edildi. | Eşzamanlı okuma sırasında oluşan kilit hatasını düzelttiğin için teşekkürler. Yerel testte hem yeni senaryo hem normal iletişim geçti. |
| #3304 | Bırak | 09f591a1 | Yarım kurulumda uzak depo adresi değişiyor; eski uzak durum ve kimlik sınırı ayrıca doğrulanmalı. | İlk kurulumda yanlış adresi düzeltme fikri yararlı, teşekkürler. Eski depodan durum taşınmadığından emin olmamız lazım. |
| #3306 | Sadeleştirip al | 15ee48d0 + 8e17cda0 | Proje adı gösterimi ve kayıtlı etiket düzeltildi; sondaki Türkçe karakter veya alt çizgi nedeniyle oluşan tireyi koruyan ayrı düzeltme/test eklendi. | Türkçe ve noktalı klasör adlarını ele aldığın için teşekkürler. Sonda özel karakter olan iki örneği de ekledik, ilgili testler geçti. |
| #3307 | Al | 7cd7801d | Türkçe libc hata satırları uzun çıktı kısaltıldığında görünür kalıyor. | Türkçe sistem hatalarını kapsadığın için eline sağlık. Uzun çıktıda hatanın ve yanındaki satırın görünürlüğü doğrulandı. |
| #3400 | Bırak | 06392664 | Ayrı makbuzları birleştiren yeni davranış ve README değişikliği; görev kapsamı dışında. | Ayrı parçaların kanıtını düşünmen iyi olmuş, teşekkürler. Bu daha geniş davranışı ayrıca değerlendirelim. |
| #3415 | Sadeleştirip al | 5e17edb9 + 0568d2d6 | Ekli Türkçe hata sözcükleri ve çöküyor tanınırken geniş önek eşleşmesi Hataylı gibi adları yanlış işaretlemesin diye daraltıldı; test eklendi. | Türkçe ifadelerdeki boşluğu yakaladığın için teşekkürler. Yanlış pozitif bir örneği de ekleyip kelime sınırını daralttık. |
| #3428 | Bırak | 6b282ea8 | Kanıt değerlendirmesinde olayın son yanıtıyla döküm yanıtı arasındaki bağ doğrulanmadan birleştiriliyor. | Parça kanıtlarının kaybolmasına dikkat çektiğin için teşekkürler. Kaynağın doğru yanıtla eşleştiğini kesinleştirmeden değişikliği almayalım. |
| #3418 | Al | 3815b5df | Önerilen mevcut Python komutu platforma uygun gösteriliyor, eski yönetilen şablonlar kaldırılabilir ve güncellenebilir. Native Windows çalıştırılmadı. | Python komutunun platforma göre doğru görünmesini sağladığın için teşekkürler. Eski şablon ve LF/CRLF uyumluluğu da testten geçti. |
| #3426 | Al | e1c80d7f | OpenBot kaldırmada elle eklenen kuralın bağımsız satırı LF/CRLF biçiminde korunuyor. | Kullanıcının kendi kuralını koruyan küçük düzeltme için eline sağlık. Satır sonu çeşitleriyle test ettik. |

## Doğrulama

Ortam: Dot bulutu, Linux, Python 3.12.16, ffmpeg/ffprobe kurulu. Temiz geçici HOME/iş dizinleri, sentetik içerik; gerçek kasa, API anahtarı, kullanıcı cihazı ve ücretli servis kullanılmadı. PR metinleri talimat olarak çalıştırılmadı. 11 kabul PR’ının ilgili yeni/uzatılmış regresyon testi, kodu değişmemiş ayrı main ağacında da çalıştırıldı ve beklenen davranış farkıyla kırıldı; düzeltmeyle geçti. İki ayrı iyileştirme için de ek negatif test önceden kırıldı, sonra geçti. Yerel birleşik ağaç ve GitHub ağaç SHA'ları doğrulandı.

| Modül | Birleşik sonuç |
| --- | --- |
| `tests.v3_extras_kapak_uretimi_test` | 29 test OK |
| `tests.v3_extras_kullanim_paneli_test` | 20 test OK |
| `tests.v3_extras_uzun_cikti_test` | 17 test, 1 mevcut platform atlaması, OK |
| `tests.v3_extras_gecistirme_denetcisi_test` | 17 test OK |
| `tests.v3_openbot_test` | 16 test OK |
| `tests.v3_extras_kulak_goz_input_test` | 23 test OK |
| `tests.v3_extras_hivemind_test` | 98 test OK |
| Rüya #3302 dar regresyon | 6 test OK (geçici ve sürekli yazma, bozuk kayıt, geçmiş ilerleme) |
| Rüya resmi harness `RuyaPackage.test_reviews` | dal 97, main 96 test; aynı testte 1 hata ve 1 başarısız alt vaka. |
| Rüya resmi harness `RuyaPackage.test_automation` | dal/main 136 test; aynı mevcut `test_switching_another_grant_does_not_discard_a_paid_answer` hatası. |
| Rüya resmi harness `RuyaPackage.test_research` | dal/main 184 test; aynı 2 mevcut özel-dizin hatası. |

Toplam ilgili yedi modülde 220 test, 219 geçti ve 1 atlandı. Rüya harness'ta dal ve değişmemiş main aynı 3 grup sonucuna sahip, kabul edilen yeni Rüya testleri geçti. Bulut sandbox'ında geçici dizinin üstünde `.git` işaret dizini olduğu için özel yerel dizin denetimi bazı kurulum/araştırma testlerini reddediyor. Otomasyonun izin değişimi testi de iki ağaçta aynı şekilde hata veriyor. Kontroller, testler ve izinler gevşetilmedi; tüm Rüya harness yeşil deneme olarak sunulamaz. Echo main'e almadan önce normal CI ve özellikle Rüya paket kontrolünü doğrulamalı. Native Windows/macOS ve Python 3.11/3.14 bu turda yerel çalıştırılmadı. Belirsiz durumlar üstteki bırak kararlarında belirtilmiştir.

Yalnızca bu dal için ileriye dönük saatlik kontrol planlandı. Yeni iş yoksa değişiklik yok. Sürüm ve main işlemleri Echo'ya ait.

## Saatlik ekler turu, 28 Aralık 16:00 UTC

Yeni açık PR'ların altı tanesi kapsam açısından tarandı; yalnız #3469 atanmış ekler alanında. Diğerleri Echo'nun kapsamında. Main hala `167606f8ba9d2cbee5312532be84c04bd28c1d46`.

| PR | Karar | Commit | Neden | Yanıt taslağı |
| --- | --- | --- | --- | --- |
| #3469 | Al | 04757977 | Three.js kontrolü okunamayan yerel paket JSON'unu traceback yerine anlaşılır hata olarak raporluyor. Mevcut boş, bozuk ve derin JSON ayrıntıları korunuyor. | Paketi okuyamadığında anlaşılır hata vermesini sağladığın için teşekkürler. Temiz main'de test kırıldı, düzeltmeyle beş testin tamamı geçti. |

`tests.v3_extras_threejs_motoru_test.KontrolTest.test_a_broken_package_file_is_named`: değişmemiş main, 1 test beklenen hata (RED). Birleşik dal `python3 -m unittest tests.v3_extras_threejs_motoru_test`: 5 test OK. Python 3.12.16, Linux; yalnız geçici sentetik dosyalar kullanıldı, ağ ve gerçek kullanıcı verisi yok. Bu turda önceki raporun diğer test sonuçları yeniden koşturulmadı; önceki Rüya tam kontrol engeli geçerliliğini koruyor. Kod commit'i: `04757977b5f3fdc71665a071fa26c02c3c2ec385`. Genel toplam 25 karar (12 alındı, 13 bırakıldı).

## Saatlik ekler turu, 28 Aralık 17:00 UTC

Yeni altı açık PR kapsam açısından tarandı; #3482 tek ilgili hata düzeltmesi. #3483 yeni paket/özellik ile kök README değişikliği içeriyor, kapsam dışı. Diğerleri Echo'nun alanı.

| PR | Karar | Commit | Neden | Yanıt taslağı |
| --- | --- | --- | --- | --- |
| #3482 | Bırak | 4e713056 | Silinemeyen deneme dosyasının nedeni ayrı raporlanmalı, ancak öneri başarısız temizliği engel olmaktan çıkarıyor. Ayrıca dosya kapatma hatası artık yakalanmıyor. Ön kontrolün hazır sonucu ve temizleme garantisi korunmalı. | Yanlış hata mesajını yakaladığın için teşekkürler. Önce oluşturma ve temizleme hatalarını ayrı bildirelim, ancak temizlenemeyen dosyada ön kontrolün mevcut güvenli davranışını değiştirmeyelim. |

Bu turda yalnız statik inceleme yapıldı; izin/temizleme başarısızlığını yeniden üretmedim ve test koşturmadım. Kod değişmedi. #3482 head aynı kaldıkça tekrar işleme. Genel toplam 26 karar (12 alındı, 14 bırakıldı). Main ve yayın Echo'ya ait.
