# Rüya 0.5.7 · Araştırma ve inceleme

**Kapalı başlar.** [Elle inceleme](../ruya/README.md) için model, ek Python paketi veya görev gerekmez. Bu klasör zamanlayıcı kurmaz. Bir özelliğin ayarını açmak izin verir, çalıştırmak için ilgili komut gerekir. Temel V3 aramasını ve sohbet kancasını değiştirmez.

## Kısa başlangıç

Ajanına “Rüya için önce yerel kurulum planını göster” diyebilirsin. Kaynak dizini bulunan bir bilgisayarda, [elle inceleme](../ruya/README.md) için aşağıdaki ilk adım yeterli. Otomatik araştırma ayrı izinlerle açılır ve model kotası veya ücret kullanabilir.

[0.5.7 değişiklikleri ve yükseltme notları](CHANGELOG.md)

## Kurulum

Python 3.11+ ile bir kaynak kopyasını kasa dışında tutun. Komutlarda çalışma dizini bu klasör, KASA ve diğer büyük harfli yer tutucular tırnak içinde mutlak yollardır.

1. Kurulu güncel V3 kasasını eşitleyin. İlk kurulumda kasanın kökünde `python beyin.py skill-import --source PAKET --plan` çalıştırın. PAKET bu depodaki `extras/ruya` dizinidir. Planı inceleyip aynı komutu `--plan` olmadan çalıştırın. Yalnız elle inceleyecekseniz burada durun.
2. Mevcut dört dosyalı resmî pakette ikinci içe aktarma ad çakışması verir. İstemcileri ve Rüya görevlerini durdurun. `python -I -B upgrade.py KASA` ile hedefleri görün, ardından `--apply` ekleyin. Yardımcı yalnız doğrulanmış özgün dosyaları olan istemci dizinlerini taşır, özgün kopyaları skills dışında saklar. Fazladan dosya, özel değişiklik veya farklı sürüm varsa durur. İçe aktarma geçmişini ve eski inceleme notlarını değiştirmez. Eski özet aracı kendi izini korur. Yeni incelemenin ilk penceresi son yedi gündür. İlkinde ortak konular yeniden görünebilir.
3. Otomasyon için yalnız hesap sahibinin eriştiği, depo, kasa, sohbet ve bulut dışında iki ayrı yerel dizin oluşturun. `trial` araştırmayı, `private` dönem raporları ile karar geçmişini taşır. Dizinde içerik, konuşma eşlemesi ve yerel yollar bulunabilir. Vektör dosyası Windows DPAPI kullanır, diğer dosyalar için işletim sistemi erişim izinleri gerekir.
4. [Örnek ayarları](settings.example.json) kendi ev dizininizde `.ruya/settings.json` olarak saklayın veya `RUYA_CONFIG` ile ayrı bir mutlak dosya seçin. Her yolu kendi kurulumunuza göre değiştirin. `skill` kurulu ruya klasörü, `project` Claude projeleri altındaki seçili **tek** dizin, `state` doğru V3 durum dizinidir. Yanlış veya başka kasanın durum dizinini kullanmayın. `auto_dir` ve `research_dir` bu klasördeki güvenilir kod dizinlerine bağlanır. Bu ayarlar yürütülebilir program seçtiğinden başkasından gelen dosyayı çalıştırmayın.
5. `trial/remote-identities.json` dosyasını yerelde oluşturun. Örnek `{"hard":["Örnek Soyadı"],"aliases":["KurguKullanıcı"]}` içindeki adları değiştirin. İlk grupta eşleşen metin elenir, ikinci grupta takma ad uygulanır. Önce hangi not ve proje içeriklerini paylaşma izniniz olduğunu belirleyin. Otomatik maskeleme anonimlik garantisi vermez.

## İzinler ve maliyet

| Ayar | İşlev |
| --- | --- |
| astra | Oturumu açık, yapılandırılan modeli destekleyen Codex CLI üzerinden seçili metni OpenAI'a gönderir. Çalıştırılabilir dosyanın yolunu ve bağımsız doğruladığınız SHA-256 değerini girin. İkili değişince tekrar doğrulayana kadar gönderim durur. Kota okunamazsa çalışmaz. |
| weekly | Seçilen Claude projesinin kullanıcı ve asistan iletilerini izinli notlarla karşılaştırır. Ham Codex geçmişi okunmaz. |
| monthly | Önceki ayı görevler ve tarihli kayıtlarla değerlendirir. Döküm okumaz. Belirsiz proje ayrı proje sayılmaz. |
| expanded_astra | Yalnız haftalık ve aylık Astra yolunda olağan kişisel kayıtları ve çalışma notlarını genişletir. Core, tanınabilen kopyalar, açık gizlilik işaretleri ve sırlar korunur. Genel V3 ayarı ve Jev'in not kapsamı değişmez. |
| research | İki ayrı geçici model oturumu, kaynak denetimi, aday kuyruğu ve pasif taslaklar. İki okuyucu aynı model ailesindendir. |
| research_jev | V3 izinlerinden geçen dar araştırma pasajları için ek sıralama sinyali. |
| weekly_jev | Astra'nın ilk değerlendirmesinden sonra yalnız seçilmiş, ayıklanmış kullanıcı mesajlarını TypeSafe'e gönderir. Asistan, not ve öneri içeriklerini göndermez. |
| center | Yedi özel görünümün yönetilen kısımlarını günceller. İnsan kararlarını ve kaynak notlarını değiştirmez. |

İki Jev seçimi mevcut V3 TypeSafe ayarı, context yetkisi ve kimlik bilgilerini gerektirir. Sağlayıcı kapatma anahtarı geçerlidir. Haftalık ölçümde eşik 0,30, paket başına en çok sekiz mesaj, toplam en çok 32 istek ve 90 saniyelik bütçe vardır. Ölçüm bozulsa da inceleme sürebilir. Kapsama puanlanan / uygun, işaretleme işaretlenen / puanlanan, yakalama yakalanan / puanlanmış Astra dayanağıdır. Boş payda ölçülemedi anlamına gelir. Model uyumu, kullanıcı faydası ve parasal tasarruf farklı ölçülerdir.

Sağlayıcı kullanım kotası ve varsa ücretleri size aittir. Kullanım kayıtları mevcut olduğunda girdi, önbellekten girdi ve çıktı ayrı görünür. Önbellek girdisi toplam girdiye dahildir. Eksik veya başarısız çağrıların tüketimi bilinmeyebilir. Önceden sabit ücret vaat edilmez. İnceleme çıktıları güvenilmeyen önerilerdir. Doğrudan komut olarak yürütmeyin.

## Kasa düzeni

Merkez, kasanın kökünde sabit `🌙 860-Ruya` dizinini kullanır. Bu adı özel notlarınız için kullanmayın. Araştırmada V3 paylaşım kurallarına ek olarak üst klasör adında `400-`, `700-` ve `800-` geçen alanlar dar kapsamın dışında kalır. Farklı klasör düzenlerinde yalnızca ada güvenmeyin. Özel notlarda `remote_allowed: false` kullanın. Geniş Astra izninin kapsamını ayrıca inceleyin.

## Dönem raporları

İlk pazar ve ayın ilk günü tarihlerini ayarlayın. Örnekte iki tarih de kapalıdır. Yerel saat farkı dakika cinsinden sabittir. Yaz saati kullanan bölgelerde tarih ve saat farkını kontrol edin. Pazar 12.00 ve ayın ilk günü 12.30 itibarıyla yeni dönem başlar. Python komutları bu dizinde çalışır.

~~~text
python -I -B -X utf8 auto/runner.py probe weekly
python -I -B -X utf8 auto/runner.py probe monthly
python -I -B -X utf8 auto/runner.py status weekly
python -I -B -X utf8 auto/runner.py run weekly
python -I -B -X utf8 auto/runner.py run monthly
python -I -B -X utf8 auto/runner.py view
~~~

`probe` yerel seçimi ve güncelliği dener, özel indeks yazabilir. `run` için hem astra hem ilgili dönem etkin olmalıdır. Dönem başına ilk başarılı sonuç korunur. Başarısız model denemesi en fazla bir kez tekrar edilebilir ve ücret doğurabilir. `view` için `center` izni gerekir. Bu komut yalnız görünümü yeniler. Özel rapor oluşmadıysa boş takvimi gösterir. Kaynak not, erişim kuralı veya yönetilen metin değiştiğinde işlemin durma nedenini araştırın. Merkezi yeniden kurmak için ücretli akışı tekrarlamayın.

Özel raporun yanındaki packet.json ile kurulu becerinin review ve close komutlarını çalıştırın. Aynı project yolunu ve state için **private/history** yolunu kullanın. Yalnız o koşudaki seçilmiş iletiler kapatılır. Sohbet taraması başarısız olursa yalnız notları içeren rapordan karar paketi oluşturulmaz. Tarama başarılı ama uygun ileti yoksa notlar yine bir karar paketine bağlanabilir. 0.5.7, diğer tüm ayarlar ve kanıtlar doğrulanırsa 0.5.3, 0.5.4, 0.5.5 ve 0.5.6 paketlerini de inceleyebilir. Kullanıcının her öneri için açık kararı gerekir. Onay, uygulama ve sonraki fayda bildirimi ayrı kayıtlardır.

## Yedi günlük araştırma

Araştırma işçisi Windows gerektirir. Ayrı ve kalıcı bir Python ortamında numpy, onnxruntime, tokenizers ve pywin32 kullanır. Başka bir deneyin geçici ortamını seçerseniz o ortam kaldırıldığında araştırma durur. Güvenilir yerel çok dilli E5-base ONNX modelinin 768 boyutlu model.onnx ve tokenizer.json dosyalarını e5_dir altına koyun. e5_python bu ortamın yorumlayıcısıdır. Ağırlıklar dağıtıma girmez. Çevrimdışı işçi öneklerle kodlar, 192 token sınırı ve ortalama havuzlama kullanır.

~~~text
python -E -s -B -X utf8 research/trial.py init
python -E -s -B -X utf8 research/trial.py start
python -E -s -B -X utf8 research/engine.py cycle
python -E -s -B -X utf8 research/trial.py status
python -E -s -B -X utf8 research/evaluate.py --home TRIAL
python -E -s -B -X utf8 research/queue_store.py --vault KASA --home TRIAL show
~~~

Sadece yeni dizinde init ve start çalıştırın. Başlamadan önce `research` ve `astra` izinlerini, CLI özetini ve kimlik filtresini kontrol edin. `cycle` bir zaman aralığını ayırdıktan sonra başarısız olursa o aralık yeniden kullanılmaz. Yeni deneyde ilk cycle hemen, sonraki çağrılar 48 saatte bir yapılabilir. 168 saatte dört fırsat vardır. Son aralık 24 saat sürer. Öneri sunumları arasında da 48 saat beklenir. Eski deneyler 12 saatlik araştırma ve 24 saatlik sunum aralığını korur. Harici zamanlayıcıyı ayrıca ayarlayın. Atlanan fırsatlar geriye doldurulmaz. Sonuç raporunda 0.3.0 deneme veri biçimi korunur. Yeni koşular ayrıca yazılım sürümünü kaydeder. show görünümü ve eskiyen durumları günceller. Salt ölçüm için evaluate kullanın. Teslim için delivery.take yerel bağlayıcıdır, çağrısı teklif hakkını tüketebilir. Temel kancaya otomatik eklenmez. Görünüm teslim sayılmaz.

Karar için show yerine kullanıcının açık seçimiyle `answer KART beklet --hours 24`, `answer KART reddet --note GEREKÇE` veya `answer KART uygula` kullanın. Ayrı sonuç örneği `outcome KART faydali --note KANIT`. Kaynak düzenlemesi ve beceri etkinleştirmesi ayrıca onay gerektirir.

### Geri bildirim ve kaynak kontrolü

Kaynak, izin, proje kuralı veya açık ret nedeniyle engellenen kartların içeriği gizlenir. Sadece sözcük eşleşmesinde doğrulanmış kartın kısa konusu ve inceleme nedeni ayrı görünür. Araştırma sırasında son 12 açık karttan en çok üçü için yerel E5, öneriyi değişen bölümlerle karşılaştırır. Kart başına en fazla sekiz satır, toplam 25 kısa parça alınır. En yüksek kosinüs benzerliği 0,83 altında ise düşük benzerlik işaretlenir. Bu deneysel eşik karar vermez. Eksik ölçüm, yakın anlam veya fazla uzun metin elle incelemeye kalır. İstem kancası model çağırmaz. Sonuçlar teslim veya uygulama yetkisi vermez.

Elle çalıştırılan `runner.py view --local-compare`, araştırma izni varsa en çok 12 eşleşen kartı yerel E5 ile yeniden karşılaştırır. Görünümde tetikleyici sözcükler sabit bir listeden seçilir. Aynı hedef satırı ve aynı ikinci kaynak bölümünü paylaşan kartlar kimlikleri korunarak gruplandırılır. Bu komut araştırma kuyruğuna yazmaz.

Akran denetimi aynı kapsam ve eylemdeki mevcut kararı yeni bulgu olarak sunmaz. Plan çelişkisi hatırlatması için önceki karar ve güncel plan iki bağımsız kanıtla gösterilmelidir. Açık kartın aynı kanıt ve işlemle tekrarı ikinci teklif oluşturmaz. Yeni eylem ayrı değerlendirilir. Yerel inceleyici, kaynakları denetledikten sonra açık kart için özel veritabanında `queue_store.record_review` ile gerekçe ve varsa önceki kartı bağlayabilir. Girdi olarak `delivery._ruya3_guard(...).inspect(...)` ile alınan belirli sürümün belirtecini kullanır. Bu sınıflandırma kullanıcı adına karar kaydetmez.

Güncelliği doğrulanamayan kartın metni ve bağlantıları gizlenir. Kimliği bekleyenler sayfasında kalır. Kaynak tekrar doğrulanmadan uygulama yapılamaz. Yerel bağlayıcıda `delivery.take(..., notify_review=True)` seçeneği, günlük sunum sınırına uyarak bu kartlar için yalnızca sayıyı bir kez hatırlatır. Selamlama için `greeting=True` verilirse günlük sınırın içinde de yeni yanıtsız kayıtların yalnızca sayısı bir defa iletilir. Hatırlatma, gösterim veya karar sayılmaz.

Kullanıcının açık yanıtı bir uygulama talimatı değilse `close KART not --note GEREKÇE` ile kapatılır. Seçenekler `reddet`, `not`, `test`, `kosullu`, `kapsam`. Bu işlem eski kanıta dayanarak kaynak düzenlemez. Gerekçeler yerel kalır. `archive_feedback` daha önceki taslak ve arşiv kararlarını yeni kart üretmeden kaydeder. Aynı kanıtla yinelenen hedef ve eylem, bilinen ifade değişiklikleriyle birlikte süzülür. Eylem değiştiğinde veya karşı kanıt geldiğinde önceki kararın kapsamını kontrol edin. İsteğe bağlı, en az üç sözcükten oluşan yerel eşleşme kümeleri farklı ifade edilmiş tekrarları azaltır. Anlam eşitliği garanti edilmez.

### Karar sayılarını okuma

Değerlendirme dosyasındaki `decisions` ve `outcomes` olayları sayar. Aynı kartı önce bekletip sonra kabul etmek iki olaydır. `latest_card_decisions` ve `latest_card_outcomes` her kart için yalnız son kaydı sayar. `archived_feedback` önceki sürüm ve taslaklara verilen yanıtları kartlardan ayırır.

## Durdurma ve geri dönüş

Önce zamanlayıcılarınızı durdurun. Araştırma için trial, dönemler için private altına boş DUR dosyası koyun. Başlamış çağrı tamamlanabilir. İzinleri kapatın. `upgrade.py KASA --rollback` ile önce planı okuyun, sonra --apply ekleyin. Özgün yedekler satır sonları açısından birbirinden farklıysa otomatik geri dönüş durur. Bu durumda yükseltmede bildirilen yedeği kontrol edin. Geri dönüş özgün beceri dosyalarını getirir, kararları, raporları veya yönetim sayfalarını silmez. Merkezi dışlamayan eski araştırma işçisini bu sayfalar dururken yeniden çalıştırmayın. Eski özel kurulumu olanlar dışlama düzeltmesini korumalıdır.

## Testler

Depo kökünde `python -B -m unittest discover -s tests -p "v3_*ruya*test.py"` çalıştırın. Yeni modüller bağımsız süreçlerde sentetik veriler ve taklit sağlayıcılarla sınanır. Ölçümün tasarımını ve açık deneyi [#1552](https://github.com/avenoxai/avenoxbeyin/issues/1552) içinde tartışıyoruz.
