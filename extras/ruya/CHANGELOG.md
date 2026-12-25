# Rüya sürüm geçmişi

## Düzeltme · 24 Aralık 2026

- Özet ve haftalık okuyucu, çalışma sırasında yazılan `queued_command` insan mesajlarını mevcut süzgeçlerden geçirir. Yalnız `origin.kind: human` kabul edilir, istemcinin kullanıcı yazmadı dediği metin (düğme, ajan, özet) alınmaz; aynı mesajın birkaç saniye arayla yazılmış queued/user kopyası bir kez, yeniden yazılan mesaj her seferinde sayılır. Önceki 3.33.0 paketinin yükseltme hash’i korunur.
- `[kaydetme]`, `[nosave]` ve öteki saklama işaretlerini taşıyan mesaj, ona verilen cevapla birlikte günlük özetin, Jev önizlemesinin ve haftalık incelemenin dışında kalır; işaret `/komut [kaydetme] ...` biçiminde yazılsa da. İstemcinin `system-reminder` bloğunda ya da ajanın yazdığı mesajda geçen işaret kullanıcının sayılmaz; yazanı belli olmayan mesajdaki işaret geçerlidir. Cevap sürerken eklenen işaretsiz mesaj işareti kaldırmaz; o tur bitene kadar yazılanlar alınmaz. Günlük özet önceden işarete bakmıyordu, haftalık inceleme de cevabı alıyordu.
- Başka bir Claude oturumundan gelen mesaj ve istemcinin "[Request interrupted by user]" satırı artık kullanıcının sözü sayılmaz.
- Aynı isteği üç ayrı günde yazdıysanız Rüya bunu beceri taslağı için kanıt sayar; sözü birebir aynı olsa da.

## 0.6.0 · 22 Aralık 2026

Tek Rüya paketi, E5 kurulumu ve Jev rehberi, isteğe bağlı sürekli 48 saat, Windows görevleri, sohbet bağlantısı ve ayrı review_only sayımı. Eski deneyler kendiliğinden uzamaz. Yarıda kesilen yükseltme aynı komutla tamamlanır. continuous izni geri alınırsa araştırma ilk haftadan sonra durur. Hafızasız oturumlarda sohbet önerisi gösterilmez. Özel etiketlerin her yazımı, özel nottan kopyalanan cümleler ve V3 klasör dışlamaları istemlerin ve görünümlerin dışında kalır. Gizlilik kararı her gönderimde ve sayfa yazımında notların diskteki halinden verilir, dayanağı bulunamayan metin gizli kalır. Kaynaklar, izinler ve durdurma dosyası her gönderimden hemen önce yeniden okunur. İlgisiz bir izni kapatmak ödenmiş raporu geçersiz kılmaz.

## 0.5.7 · 21 Aralık 2026

- Yeni araştırmalar ve sohbet önerileri 48 saat arayla çalışır. Son 24 saat de rapora girer.
- Önceki deneylerin takvimi korunur. Haftalık ve aylık incelemeler değişmedi.
- Beceri, araştırma, otomasyon ve ayar sürümünü birlikte güncelleyin.

## 0.5.6 · 20 Aralık 2026

- Kaynak ve izin engelleri, açık ret ve sözcük eşleşmesi ayrı gösterilir. Yerel E5 yalnız incelemeye yardımcı olur. Yeni servis veya izin eklenmedi.
- Açık kart tekrarları, mevcut kararlar ve karşı kanıta bağlı plan hatırlatmaları ayrıldı. Kaynak değişikliği inceleme kaydını geçersiz kılar.
- Beceri, araştırma, otomasyon ve ayar sürümünü birlikte güncelleyin. 0.5.3–0.5.5 haftalık paketlerinde izin ve kanıt denetimi sürer.

## 0.5.5 · 20 Aralık 2026

- Haftalık inceleme, ileti bütçesi dolduğunda daha eski iletilere geri dönmez. Yalnız asistan iletileri model çağrısı başlatmaz. Eksik sohbet kapsamı incelemede belirtilir. Filtrelenen içerik ve atlama nedenleri yerel kalır.
- Merkez, eksik veya bilinmeyen kapsamı boş taramadan ayırır. Denetlenecek satır bulunmamasıyla doğrulanamayan paket farklı gösterilir. Daha yeni düşük güvenli aday, önceki bekleyen öneriyi gizlemez.
- Haftalık Jev, iletim öncesinde kaynakları ve izni yeniden kontrol eder. Süre dolmadan iletime başlamamış istekler iptal edilebilir. Kapalı ölçüm, boş kullanıcı seçimi ve tek başına istek sınırını aşan iletiler ayrılır.
- Beceri, araştırma ve otomasyonu birlikte güncelleyin. Ayarlarda yalnız sürüm 0.5.5 olduğunda ve bütün kaynak kontrolleri geçtiğinde 0.5.3 ve 0.5.4 haftalık paketleri yeniden incelenebilir. Karar, dönem ve izinler değişmez.

## 0.5.4 · 20 Aralık 2026

- Haftalık İncelemeler, düşük güvenli önerilerle durumu belirsiz iş satırlarını ayrı gösterir. Yeni rapor özetleri iş sayılarını karar paketi oluşmadığında da saklar. Eski raporlarda doğrulanmış paketin denetim satırları kullanılır.
- Merkez, sohbet taramasında uygun ileti bulunmamasıyla eksik taramayı ayırır. Haftalık Jev yalnız seçilmiş kullanıcı iletilerini ölçer.
- Beceriyi, araştırmayı ve otomasyonu birlikte güncelleyip yerel ayar sürümünü 0.5.4 yapın. 0.5.3 haftalık paketleri yalnızca sürüm alanı değiştiyse ve dayanaklar hâlâ doğrulanıyorsa kullanıcı kararıyla sonuçlandırılabilir. Geçmiş rapor ve kararlar yeniden yazılmaz.

## 0.5.3 · 19 Aralık 2026

- Otomatik sonuç dizini eski bir kaydı listeden çıkardığında, üstte kalan değişmemiş satır yeniden karar sayılmaz. Yeni kayıtlar denetlenmeye devam eder.

- Haftalık raporda notların dönem sonu ve sohbetin tarandığı an ayrı yazılır. Gecikmeli çalışmada tarihler farklı olabilir. Seçim kapsamı değişmez.
- Değerlendirmede olay toplamları korunur. Kart başına son karar ve son sonuç ayrı sayılır. Arşivdeki taslak ve önceki sürüm yanıtları ayrıca gösterilir.
- Geri dönüşte birden fazla yedek aynı metni farklı satır sonlarıyla içeriyorsa araç özgün dosyayı tahmin etmeden durur. Yedekler korunur.
- Güncellemede beceri, araştırma ve otomasyonu birlikte alın. İzinlerinizi gözden geçirip yerel ayar sürümünü 0.5.3 yapın. Deneme verisi 0.3.0 biçiminde kalır. Yeni izin veya zamanlayıcı eklenmez.

## 0.5.2 · 18 Aralık 2026

- Araştırma dizinine alınmayan dosyalarda başlangıç ve teslim anındaki içerik özetleri karşılaştırılır. Değişmeyen dosyalar yeni karar sayılmaz. Yeni ve değişmiş belgeler denetlenir. Bu karşılaştırma paylaşım iznini genişletmez.
- Tarihli farklı kayıtların ve “artık” kelimesinin yol açtığı iki yanlış eşleşme düzeltildi. Açık iptal ve kaynak değişikliği denetimleri sürüyor.
- Performans sayfasında yayımlanan kartlar ve karantina olayları ayrı sayılır. Yeni kayıtlarda metin içermeyen hata nedeni tutulur. Eski kartlar otomatik onaylanmaz.
- Yükseltirken araştırma ve otomasyon dosyalarıyla beceriyi aynı sürümden alın. Yerel ayarların sürümünü 0.5.2 yapın. Araştırma verisi 0.3.0 biçiminde kalır.

## 0.5.1 · 17 Aralık 2026

- Paket kapalıdır. Kurulum ve model paylaşımı ayrıca izin gerektirir.
- Yanıtsız önerilerin kanıtı değiştiğinde kart kimliği incelemede kalır. Yeni kartlarda günlük yayın adımı, aynı başlıktaki benzersiz kanıt aralığını, yeni kaynakları, izinleri ve karşı kararları yerelde karşılaştırır. Boş satırlar, bağımsız bir bölüm veya yalın bir bağlantı yüzünden kesilen öneri yeniden doğrulanabilir. Belirsiz veya değişen kanıt kendiliğinden onaylanmaz. Eski kartlarda gerekli kanıt özeti yoksa kaynak değişikliği elle incelenir.
- Hedef, eylem, kapsam ve kanıt karşılaştırması aynı önerinin başka sözlerle tekrarını azaltır. Yerel Türkçe sözcük eşlemesi sınırlıdır. Benzer öneri yeni kanıt içeriyorsa olağan otomatik teklif yerine önceki karta bağlı inceleme açılabilir. Açık ret, not veya deney izni uygulama sayılmaz.
- Kurulu sürüm ve önceki araştırma sürümleri merkezde ayrı gösterilir. Araştırma verisi 0.3.0 biçiminde kalır.

### Mevcut deneyler

İzinleri genişletmeden, önce devam eden işleri ve bekleyen raporları kontrol edin. Kendi kurulumunuzu yedekleyin. Özelleştirilmiş dosyaları koruyarak araştırma, otomasyon ve beceri kodunu birlikte güncelleyin. Önceki ayarları kullanacaksanız yerel `settings.json` içindeki `version` alanını yeni sürümle eşleştirin. Sürüm veya izin özeti farklı eski otomatik raporları elle inceleyin. Eski deney zamanlarını ya da kararları yeniden yazmayın.

## 0.5.0 · 16 Aralık 2026

İsteğe bağlı yerel araştırma, haftalık değerlendirme, aylık strateji ve özel inceleme merkezi.
