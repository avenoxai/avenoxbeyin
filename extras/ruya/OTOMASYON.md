# Rüya 0.6.0 · Otomasyon

Önce [tek kurulum rehberini](README.md) uygulayın. Aşağıda bağımsız çalıştırma ve yükseltme ayrıntıları var. Programları kurulu Rüya dizininden çağırın. Ek görevler ve sohbet bağlantısı açık seçim gerektirir.

## Geçiş

0.5.7 ve daha eski sürümlerdeki ayrı kaynak dizinlerini ve görevlerin komutlarını yedekleyin. Eski araştırmayı kendiliğinden uzatmıyoruz. Açık hafta varsa bitirin veya durdurun. Özel kurulumda yedekleri ve ayarları koruyun. Yeni deneyi ayrı boş dizinlerle kurun. Yeniden taramada geçmişteki konular tekrar çıkabilir. Zamanlayıcılar varsayılan ayar dosyasını kullanır. Elle çalıştırmada RUYA_CONFIG ayrı bir mutlak yola işaret edebilir. Önceki ayar, izinler ve görevler otomatik taşınmaz.

Kurucu, Beyin 3.28.2 ve sonraki sürümlerle gelen Rüya paketini değiştirilmemişse yedekleyip yükseltir. Düzenlenmiş kopyaya dokunmaz, hangi klasör olduğunu ve ne yapacağınızı yazar. Daha eski dört dosyalı paketler, özel dosyalar ve birbirinden farklı istemci kopyaları elle inceleme gerektirir. Kasa dışındaki kaynak dizininden `python -I -B upgrade.py KASA` planı gösterir. --apply seçeneği tanınan dosyaları yedekler ve tüm paketi birlikte değiştirir. KASA tam yol olmalı. Farklı yedekler varsa geri dönüş elle inceleme gerektirir. Yükseltme veya geri dönüş yarıda kesilirse aynı komutu yeniden çalıştırın, kaldığı yerden tamamlar.

Bekleyen haftalık karar paketlerini geçişten önce eski sürümle kapatın. `prepare` ile hazırlanan yeni ayar dosyası eski paketin ayar özetiyle eşleşmez, 0.6.0 o paketi kabul etmez.

## İzinler ve maliyet

| Ayar | İşlev |
| --- | --- |
| astra | Oturumu açık, yapılandırılan modeli destekleyen Codex CLI üzerinden seçili metni OpenAI'a gönderir. Çalıştırılabilir dosyanın yolunu ve bağımsız doğruladığınız SHA-256 değerini girin. İkili değişince tekrar doğrulayana kadar gönderim durur. Kota okunamazsa çalışmaz. |
| weekly | Seçilen Claude projesinin kullanıcı ve asistan iletilerini izinli notlarla karşılaştırır. Ham Codex geçmişi okunmaz. |
| monthly | Önceki ayı görevler ve tarihli kayıtlarla değerlendirir. Döküm okumaz. Belirsiz proje ayrı proje sayılmaz. |
| expanded_astra | Yalnız haftalık ve aylık Astra yolunda olağan kişisel kayıtları ve çalışma notlarını genişletir. Core, tanınabilen kopyalar, açık gizlilik işaretleri ve sırlar korunur. Genel V3 ayarı ve Jev'in not kapsamı değişmez. |
| research | İki ayrı geçici model oturumu, kaynak denetimi, aday kuyruğu ve pasif taslaklar. İki okuyucu aynı model ailesindendir. |
| continuous | Yalnız yeni başlatılan araştırmada seçilir, ilk haftadan sonra 48 saatte bir sürmesini sağlar. Sonradan kapatılırsa ilk haftayı geçmiş araştırma yeni döngü başlatmaz. |
| chat | Eklediğiniz kanca, yeni oturumda güncel kartların kısa başlıklarını istemcinin bağlamına verir. research da açık olmalıdır. |
| research_jev | V3 izinlerinden geçen dar araştırma pasajları için ek sıralama sinyali. |
| weekly_jev | Astra'nın ilk değerlendirmesinden sonra yalnız seçilmiş, ayıklanmış kullanıcı mesajlarını TypeSafe'e gönderir. Asistan, not ve öneri içeriklerini göndermez. |
| center | Yedi özel görünümün yönetilen kısımlarını günceller. Dayanak notu veya onun kaynağı özel olan, dışlanan, silinen ya da artık bulunamayan kararların yalnız kimliği kalır. İnsan kararlarını ve kaynak notlarını değiştirmez. |

İki Jev seçimi mevcut V3 TypeSafe ayarı, context yetkisi ve kimlik bilgilerini gerektirir. Sağlayıcı kapatma anahtarı geçerlidir. Haftalık ölçümde eşik 0,30, paket başına en çok sekiz mesaj, toplam en çok 32 istek ve 90 saniyelik bütçe vardır. Ölçüm bozulsa da inceleme sürebilir. Kapsama puanlanan / uygun, işaretleme işaretlenen / puanlanan, yakalama yakalanan / puanlanmış Astra dayanağıdır. Boş payda ölçülemedi anlamına gelir. Model uyumu, kullanıcı faydası ve parasal tasarruf farklı ölçülerdir.

Sağlayıcı kullanım kotası ve varsa ücretleri size aittir. Kullanım kayıtları mevcut olduğunda girdi, önbellekten girdi ve çıktı ayrı görünür. Önbellek girdisi toplam girdiye dahildir. Eksik veya başarısız çağrıların tüketimi bilinmeyebilir. Önceden sabit ücret vaat edilmez. İnceleme çıktıları güvenilmeyen önerilerdir. Doğrudan komut olarak yürütmeyin.

## Kasa düzeni

Merkez, kasanın kökünde sabit `🌙 860-Ruya` dizinini kullanır. Bu adı özel notlarınız için kullanmayın. Araştırmada V3 paylaşım kurallarına ek olarak üst klasör adında `400-`, `700-` ve `800-` geçen alanlar dar kapsamın dışında kalır. Farklı klasör düzenlerinde yalnızca ada güvenmeyin. Özel notlarda `remote_allowed: false` kullanın. `tag` veya `tags` içindeki özel etiketler (örneğin gizli, kisisel, hassas, sensitive) ve V3 klasör dışlamaları da sonraki eşitleme beklenmeden uygulanır. Metindeki `#gizli` gibi bir etiket paragrafını, tek başına bir satırdaysa bütün notu yerelde tutar. Karar her gönderimden, bildirimden ve sayfa yazımından önce notların diskteki haline bakılarak yeniden verilir. Özel bir notun satırı, cümlesi, başlığı veya tablo hücresi başka bir nota aynen kopyalanmışsa o satır gönderilmez. Satırların farklı bölünmesi, büyük harf, eksik Türkçe harf, bağlantı adresi, blok kimliği, etiket ve görev tarihi fark etmez. Bir proje veya konu adı, özel bir notta geçtiği için özel sayılmaz: olağan bir notun dosya adı, klasörü, `title` veya `aliases` alanı aynı adı taşıyorsa o ad serbesttir. `project`, `area`, `category`, `tags`, `up`, `parent` ve `related` değerleri de tek başına özel metin değildir. Yalnız özel notların ve klasörlerin taşıdığı ad özel kalır. Frontmatter alanı okunamayan not ve `sources` ile özel bir nota dayanan not da özel sayılır. Farklı sözcüklerle anlatım, cümlenin yalnız bir parçası ve 18 karakterden kısa metin bu korumaya girmez. `.git` içeren alt klasörlerdeki notlar, V3 onları tanımıyorsa taranmaz. `.trash` altındaki notlar yalnız karşılaştırma için okunur, arama dizinine eklenmez. Çöpteki not kendi işaretiyle özeldir: `remote_allowed: false`, özel etiket, `[private]` işareti, okunamayan frontmatter ya da klasörüyle birlikte silinmişse o klasör. Yalnız klasörü yüzünden özel sayılan bir notu tek başına silerseniz Obsidian klasör adını tutmaz ve bu bilgi kaybolur. Sembolik bağlı klasörlere girilmez, oradaki notlar karşılaştırılmaz. Tarama okunamayan bir nota veya klasöre rastlarsa o taramada not paylaşımı, haftalık sohbet iletilerinin gönderimi ve kart gösterimi durur. Yeri Rüya Merkezi sayfasında yazar, okunabildiğinde sonraki tarama yeniden dener. Merkez yenilendiğinde haftalık ve aylık raporların kaynak notları yeniden denetlenir. Notlardan biri özel olduysa raporun bağlantısı gizlenir, satır dosyanın yerini söyler. Not yeniden paylaşılabilir olunca bağlantı geri gelir. Taşınan veya silinen sıradan bir not bağlantıyı gizlemez. Not özel yapılmadan önce yazılmış `REPORT.md`, `packet.json` ve beceri taslakları kendiliğinden değişmez ve silinmez, istemediğiniz raporu kendiniz silebilirsiniz. Geniş Astra izninin kapsamını ayrıca inceleyin.

## Dönem raporları

İlk pazar ve ayın ilk günü tarihlerini ayarlayın. Örnekte iki tarih de kapalıdır. Yerel saat farkı dakika cinsinden sabittir. Yaz saati kullanan bölgelerde tarih ve saat farkını kontrol edin. Pazar 12.00 ve ayın ilk günü 12.30 itibarıyla yeni dönem başlar. Pazar günü yazılan sıradan notlar sonraki haftalık rapora girer. Bir haftanın raporu çıkmadıysa sonraki rapor onu da kapsar, en çok dört hafta geriye gider. Python komutları bu dizinde çalışır.

~~~text
python -I -B -X utf8 auto/runner.py probe weekly
python -I -B -X utf8 auto/runner.py probe monthly
python -I -B -X utf8 auto/runner.py status weekly
python -I -B -X utf8 auto/runner.py run weekly
python -I -B -X utf8 auto/runner.py run monthly
python -I -B -X utf8 auto/runner.py view
~~~

`probe` yerel seçimi ve güncelliği dener, özel indeks yazabilir. `run` için hem astra hem ilgili dönem etkin olmalıdır. Dönem başına ilk başarılı sonuç korunur. Başarısız model denemesi en fazla bir kez tekrar edilebilir ve ücret doğurabilir. Kota, oturum veya değişen Codex CLI yüzünden istek gönderilmeden duran çalışma deneme sayılmaz. Haftalık rapor hazırlanırken seçili projede yazmayı sürdürebilirsiniz: tarama anından sonraki mesajlar raporu durdurmaz, sonraki haftaya kalır. Yalnız çok büyük (onlarca MB) bir döküme ara vermeden yazılıyorsa son denetim tamamlanamayabilir ve rapor yazılmaz. `view` için `center` izni gerekir. Bu komut yalnız görünümü yeniler. Özel rapor oluşmadıysa boş takvimi gösterir. Kaynak not, erişim kuralı veya yönetilen metin değiştiğinde işlemin durma nedenini araştırın. Merkezi yeniden kurmak için ücretli akışı tekrarlamayın.

Özel raporun yanındaki packet.json ile kurulu becerinin review ve close komutlarını çalıştırın. Aynı project yolunu ve state için **private/history** yolunu kullanın. Yalnız o koşudaki seçilmiş iletiler kapatılır. Birden çok haftanın raporu bekliyorsa önce en eskisini karara bağlayın: bir inceleme kapanınca ondan önce taranmış öteki paketler geçersiz olur ve kapatılamaz, raporları okunabilir kalır. En eski rapor önce kapatıldıysa ötekilerin karar verilmemiş iletileri sonraki incelemede yeniden gelir. Yeni rapor önce kapatılırsa eski haftanın iletileri kapsam dışında kalabilir. Sohbet taraması başarısız olursa yalnız notları içeren rapordan karar paketi oluşturulmaz. Tarama başarılı ama uygun ileti yoksa notlar yine bir karar paketine bağlanabilir. 0.6.0, diğer tüm ayarlar ve kanıtlar doğrulanırsa 0.5.3, 0.5.4, 0.5.5, 0.5.6 ve 0.5.7 paketlerini de inceleyebilir. 0.6.0 paketi kasaya ve klasörlere bağlıdır: rapordan sonra başka bir izni kapatmak veya Codex sürümünü değiştirmek kapanışı engellemez, `weekly` ve `astra` ise açık kalmalıdır. Notları geniş kapsamla seçilmiş paket için `expanded_astra` da gerekir. Kapanıştan sonra packet.json dosyasını silmeyin veya taşımayın: nottan gelen kararın kaynağı oradan bulunur, dosya yoksa merkez konuyu ve gerekçeyi gizler. Yalnız sohbete dayanan kararlar görünür kalır. `ruya.py review`, `history --show-local` ve `preview --show-local` aynı kuralı uygular: ertelenmiş konunun notu özel olduysa yerine `Gizli konu` ile başlayan bir ad yazılır, karar bu adla verilir. Kullanıcının her öneri için açık kararı gerekir. Onay, uygulama ve sonraki fayda bildirimi ayrı kayıtlardır.

## Araştırma ve ilk hafta ölçümü

Araştırma işçisi Windows gerektirir. Ayrı ve kalıcı bir Python ortamında sürümleri sabitlenmiş `numpy==2.3.5`, `onnxruntime==1.32.0`, `tokenizers==0.23.3` ve `pywin32==312` paketlerini kullanır (`e5.py --apply` bunları `--only-binary=:all:` ile kurar; geçişli bağımlılıklar ve PyPI paket özetleri ayrıca kilitlenmez). Başka bir deneyin geçici ortamını seçerseniz o ortam kaldırıldığında araştırma durur. Güvenilir yerel çok dilli E5-base ONNX modelinin 768 boyutlu model.onnx ve tokenizer.json dosyalarını e5_dir altına koyun. e5_python bu ortamın yorumlayıcısıdır. Ağırlıklar dağıtıma girmez. Çevrimdışı işçi öneklerle kodlar, 192 token sınırı ve ortalama havuzlama kullanır.

~~~text
python -E -s -B -X utf8 research/trial.py init
python -E -s -B -X utf8 research/trial.py start
python -E -s -B -X utf8 research/engine.py cycle
python -E -s -B -X utf8 research/trial.py status
python -E -s -B -X utf8 research/evaluate.py --home TRIAL
python -E -s -B -X utf8 research/queue_store.py --vault KASA --home TRIAL show
~~~

Sadece yeni dizinde init ve start çalıştırın. Başlamadan önce `research` ve `astra` izinlerini, CLI özetini ve kimlik filtresini kontrol edin. `cycle` bir zaman aralığını ayırdıktan sonra başarısız olursa o aralık yeniden kullanılmaz. Yeni deneyde ilk cycle hemen, sonraki çağrılar 48 saatte bir yapılabilir. İlk raporda 168 saatte dört fırsat vardır. continuous kapalıysa son aralık 24 saat sürer. Açıksa aynı takvim devam eder. Öneri sunumları arasında da 48 saat beklenir. Eski deneyler 12 saatlik araştırma ve 24 saatlik sunum aralığını korur. Harici zamanlayıcıyı ayrıca ayarlayın. Atlanan fırsatlar geriye doldurulmaz. Sonuç raporunda 0.3.0 deneme veri biçimi korunur. Yeni koşular ayrıca yazılım sürümünü kaydeder. show görünümü ve eskiyen durumları günceller. Salt ölçüm için evaluate kullanın. Teslim için delivery.take yerel bağlayıcıdır, çağrısı teklif hakkını tüketebilir. Hangi yoldan çağrılırsa çağrılsın bu kasanın ayarında `chat` ve `research`, ilk haftadan sonra `continuous` açık olmalıdır. Temel kancaya otomatik eklenmez. Görünüm teslim sayılmaz.

`evaluate` ilk haftadaki koşuları deneyin başlangıcından beri geçen süreye göre sayar. Saat farkını değiştirirseniz önceki koşular da raporda kalır ve takvim yeni saat farkıyla gösterilir.

Karar için show yerine kullanıcının açık seçimiyle `answer KART beklet --hours 24`, `answer KART reddet --note GEREKÇE` veya `answer KART uygula` kullanın. Ayrı sonuç örneği `outcome KART faydali --note KANIT`. Kaynak düzenlemesi ve beceri etkinleştirmesi ayrıca onay gerektirir.

### Geri bildirim ve kaynak kontrolü

Kaynak, izin, proje kuralı veya açık ret nedeniyle engellenen kartların içeriği gizlenir. Sadece sözcük eşleşmesinde doğrulanmış kartın kısa konusu ve inceleme nedeni ayrı görünür. Araştırma sırasında son 12 açık karttan en çok üçü için yerel E5, öneriyi değişen bölümlerle karşılaştırır. Kart başına en fazla sekiz satır, toplam 25 kısa parça alınır. En yüksek kosinüs benzerliği 0,83 altında ise düşük benzerlik işaretlenir. Bu deneysel eşik karar vermez. Eksik ölçüm, yakın anlam veya fazla uzun metin elle incelemeye kalır. İstem kancası model çağırmaz. Sonuçlar teslim veya uygulama yetkisi vermez.

Elle çalıştırılan `runner.py view --local-compare`, araştırma izni varsa en çok 12 eşleşen kartı yerel E5 ile yeniden karşılaştırır. Görünümde tetikleyici sözcükler sabit bir listeden seçilir. Aynı hedef satırı ve aynı ikinci kaynak bölümünü paylaşan kartlar kimlikleri korunarak gruplandırılır. Bu komut araştırma kuyruğuna yazmaz.

Akran denetimi aynı kapsam ve eylemdeki mevcut kararı yeni bulgu olarak sunmaz. Plan çelişkisi hatırlatması için önceki karar ve güncel plan iki bağımsız kanıtla gösterilmelidir. Açık kartın aynı kanıt ve işlemle tekrarı ikinci teklif oluşturmaz. Yeni eylem ayrı değerlendirilir. Yerel inceleyici, kaynakları denetledikten sonra açık kart için özel veritabanında `queue_store.record_review` ile gerekçe ve varsa önceki kartı bağlayabilir. Girdi olarak `delivery._ruya3_guard(...).inspect(...)` ile alınan belirli sürümün belirtecini kullanır. Bu sınıflandırma kullanıcı adına karar kaydetmez.

Güncelliği doğrulanamayan kartın metni ve bağlantıları gizlenir. Kimliği bekleyenler sayfasında kalır. Kaynak tekrar doğrulanmadan uygulama yapılamaz. Yerel bağlayıcıda `delivery.take(..., notify_review=True)` seçeneği, sunum aralığına uyarak bu kartlar için yalnızca sayıyı bir kez hatırlatır. Selamlama için `greeting=True` verilirse günlük sınırın içinde de yeni yanıtsız kayıtların yalnızca sayısı bir defa iletilir. Hatırlatma, gösterim veya karar sayılmaz.

Kullanıcının açık yanıtı bir uygulama talimatı değilse `close KART not --note GEREKÇE` ile kapatılır. Seçenekler `reddet`, `not`, `test`, `kosullu`, `kapsam`. Bu işlem eski kanıta dayanarak kaynak düzenlemez. Gerekçeler yerel kalır. `archive_feedback` daha önceki taslak ve arşiv kararlarını yeni kart üretmeden kaydeder. Aynı kanıtla yinelenen hedef ve eylem, bilinen ifade değişiklikleriyle birlikte süzülür. Eylem değiştiğinde veya karşı kanıt geldiğinde önceki kararın kapsamını kontrol edin. İsteğe bağlı, en az üç sözcükten oluşan yerel eşleşme kümeleri farklı ifade edilmiş tekrarları azaltır. Anlam eşitliği garanti edilmez.

### Karar sayılarını okuma

Değerlendirme dosyasındaki `decisions` ve `outcomes` olayları sayar. Aynı kartı önce bekletip sonra kabul etmek iki olaydır. `latest_card_decisions` ve `latest_card_outcomes` her kart için yalnız son kaydı sayar. `archived_feedback` önceki sürüm ve taslaklara verilen yanıtları kartlardan ayırır.

`delivery.outcome_coverage`, ilk hafta raporunda son kararı `uygula`, `düzenle` veya `duzenle` olan kartları birer kez sayar (`action_cards`). Raporun kesim anına kadar en az bir sonuç bildirilen kart sayısı `with_outcome`, kalan sayı `pending` alanındadır. `ratio`, sonuç bildirilen kartların toplam karar kartlarına oranıdır. Örneğin dört karttan ikisine sonuç girildiyse oran 0,5 olur. Uygulama veya düzenleme kararı yoksa oran `null` olur.

`belirsiz` dahil her sonuç bildirimi sayılır. Bu oran ne kadar geri bildirim toplandığını gösterir. Bir işlemin yapıldığını veya fayda sağladığını tek başına kanıtlamaz. Bu bölümde yalnız toplamlar ve oran yer alır.

## Durdurma ve geri dönüş

Önce zamanlayıcılarınızı durdurun. Araştırma için trial, dönemler için private altına boş DUR dosyası koyun. Başlamış çağrı tamamlanabilir. İzinleri kapatın. Kasa dışındaki kaynak dizininden `upgrade.py KASA --rollback` ile önce planı okuyun, sonra --apply ekleyin. Özgün yedekler satır sonları açısından birbirinden farklıysa otomatik geri dönüş durur. Bu durumda yükseltmede bildirilen yedeği kontrol edin. Geri dönüş özgün beceri dosyalarını getirir, kararları, raporları veya yönetim sayfalarını silmez. Merkezi dışlamayan eski araştırma işçisini bu sayfalar dururken yeniden çalıştırmayın. Eski özel kurulumu olanlar dışlama düzeltmesini korumalıdır.

Tamamen kaldırmak için sırayı koruyun. Önce `powershell -NoProfile -ExecutionPolicy Bypass -File .\schedule.ps1 -Disable -Apply` ile bu kurulumun görevlerini durdurun ve `Get-ScheduledTask -TaskName 'Beyin-Ruya-*' | Unregister-ScheduledTask` ile kayıtlarını silin. Eklediğiniz sohbet kancasını çıkarın. Ardından kasadaki `.agents/skills`, `.claude/skills` ve `.kiro/skills` altındaki üç `ruya` girişini birlikte silin. Yükseltme yaptıysanız aynı üç istemci dizininde `.ruya-backup-*` ve yarıda kesilmiş bir yükseltmeden kalan `.ruya-stage-*` dizinleri durur. Bunları kurucu silmez, içlerinde kendi düzenlemeniz yoksa siz silebilirsiniz. `~/.ruya` ile `🌙 860-Ruya` sizde kalır, istemiyorsanız ayrıca silin.

## Testler

Depo kökünde `python -B -m unittest discover -s tests -p "v3_*ruya*test.py"` çalıştırın. Yeni modüller bağımsız süreçlerde sentetik veriler ve taklit sağlayıcılarla sınanır. Ölçümün tasarımını ve açık deneyi [#1552](https://github.com/avenoxai/avenoxbeyin/issues/1552) içinde tartışıyoruz.
