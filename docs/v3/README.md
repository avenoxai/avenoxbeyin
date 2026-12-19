# İkinci Beyin V3

Vault dışındaki seçili proje oturumları için: [opsiyonel global köprü](GLOBAL-BRIDGE.md).
Bir proje klasörünü içinden, tek cümleyle bağlamak için: [Kapı](KAPI.md).

V3'te Markdown kaynak, SQLite yerel indeks, Codex/Claude Code/Antigravity, [Hermes Agent](HERMES.md), [OpenCode](OPENCODE.md), [OMP](OMP.md), [Kiro](KIRO.md), [Pi](PI.md) ve [OpenBot](OPENBOT.md) ise aynı motora bağlanan istemcilerdir. Python 3.11+ dışında ek Python paketi gerekmez. Varsayılan akışta Mem0, API anahtarı, daemon veya ayrı sunucu kurulmaz. [Jev danışmanı](JEV.md) isteğe bağlıdır ve varsayılan kapalıdır; `beyin.py jev` ile açılmadıkça normal arama ve hook akışını değiştirmez. Aynı danışman ayrı kurulan yerel Laya sunucusunu da yalnız gölge modda, ölçüm için kullanabilir (`jev shadow --provider laya`). Jev'e TypeSafe yerine [OpenRouter üzerinden de ulaşılabilir](JEV.md#openrouter-üzerinden-jev-isteğe-bağlı); bu yalnız açık seçimle olur (`jev on --provider openrouter`), ortamda `OPENROUTER_API_KEY` bulunması tek başına hiçbir şeyi değiştirmez. İsteğe bağlı [embedding gölge ölçümü](EMBEDDING.md) de varsayılan kapalıdır; açıldığında yalnız sayaç tutar, teslim edilen bağlamı değiştirmez ve not metnini yalnız elle çalıştırılan `embedding index ... --apply` ile gönderir.

[Yeni kullanıcı başlangıcı](../../README.md) · [Ajanla kurulum](../../SETUP-V3.md) · [Güncelleme/geri alma](UPDATE.md) · [Birden çok makine](MULTI-MACHINE.md) · [Kademeli çoklu cihaz düzeni](DEVICES.md) · [Kasa yedeği](BACKUP.md) · [Kaynak şeması](MARKDOWN.md) · [Runtime](RUNTIME.md)

[Hedeften işe ve isteğe bağlı Obsidian görünümlerine](examples/obsidian/README.md) · Kurgusal örnek, görev ve bilgi listeleri.

[Sorgu değişikliklerini karşılaştırma ve kendi kasanızda ölçüm](QUERY-EXPERIMENTS.md).

Geliştiriciler için: [kaynak ve dağıtım sınırları envanteri](MODULE-BOUNDARIES.md) · [kanıt projeksiyonu](EVIDENCE.md) · [parça sözleşmesi](PARTS.md) · [dış parçalar](DIS-PARCALAR.md).

Üçüncü taraf [topluluk araçları](../COMMUNITY-TOOLS.md): proje tarafından desteklenmez ve denetlenmez.

Ajana link veya web sayfası inceletirken: [dış içerik güvenliği](DIS-ICERIK-GUVENLIGI.md) (prompt injection, izinler, Claude Code sandbox'ı).

## Kullanıcı paketi

Kurucu ortak motoru, `beyin`, `beyin-doktor`, `beyin-guncelle`, `beyin-kontrol`, `veri-cek` skill'lerini, kurulu `beyin.py` girişini ve işletim sistemine uygun güncelleme kısayolunu dağıtır. Paket ZIP olarak açılıp kullanılabilir; Git gerekmez. Kurulu vault kaynak repo klasöründen bağımsız çalışır.

[Son kararlı sürüm](https://github.com/avenoxai/avenoxbeyin/releases/latest) içindeki `beyin-v3-X.Y.Z.zip` dosyası resmi dağıtım paketidir. V3.28.2 için 470 modülde 7552 çevrimdışı test ile 10 geliştirme ve 6 bağımsız değerlendirme senaryosu bulunur. Platforma özel testler uygun sistemde çalışır. CI aynı paketi Windows, macOS ve Linux üzerinde doğrular.

## Davranış

- Markdown ekleme, düzenleme, silme ve yeniden adlandırma indeksle birleşir. Task metadata güncellemesi effective revision ve kaynak hash kontrolü kullanır; gövde korunur.
- Kısa lifecycle hook'ları kalıcı metadata kuyruğuna yazar. İş gerektiğinde başlar; istemciler kapalıyken sürekli çalışan servis yoktur.
- Kaynak bağlantılı receipt tekrar denemede aynı sonucu verir. Önceki sonuç sonraki oturumda tarihsel iddia olarak bulunur; ham sohbet doğrulanmış bilgiye çevrilmez.
- Yeni sonuçlar varsayılan olarak `daily/v3/` ve `knowledge/v3/outcomes.md` altında receipt bağlantılarıyla görünür. `preferences --daily-layout flat` ile günlükler `daily/` altında tek listede gösterilebilir; ayrıntılar [günlük receipt düzeninde](PREFERENCES.md#günlük-receipt-düzeni). Eski günlük ve bilgi metinleri yeniden yazılmaz. Receipt dosya adı kimlik olduğu için hash olarak kalır; Obsidian grafiğinde gizlemek için [Obsidian grafiği ve receipt dosyaları](PREFERENCES.md#obsidian-grafiği-ve-receipt-dosyaları).
- Ortak skill kaynakları `.agents/skills` içindedir. Claude ve Kiro kendi proje kopyalarına erişir; kişisel skill çakışmaları gizlenmez.
- Updater yalnız resmi stable release veya açıkça verilen yerel paketi kullanır. Yönetilen dosya yedekleri, kesinti journal'ı, checksum ve runtime ön kontrolleri uygulanır; başarılı sürüm kaydı en son yazılır.

### Haftalık bilgi özeti

Triage, son `--digest-days` gündeki (varsayılan 7) bilgi ve karar notlarını listeler.
`doctor` gibi `knowledge/v3/` altındaki receipt görünümlerini, `knowledge/index.md`
ve `knowledge/log.md` dosyalarını sayıma katmaz.

### Yeniden bakılacak notlar

`python beyin.py triage --human` (ve JSON çıktısı), `review_at` tarihi gelmiş
notları `review` bölümünde en eski tarihten başlayarak bildirir. Bu yalnız
bilgidir: görev oluşturmaz, notu değiştirmez veya terfi ettirmez. JSON en fazla
20 kaynak, insan çıktısı ilk 5 kaynağı gösterir; toplam sayı ayrıca verilir.

Triage otomatik `sync` yapmaz. Yalnız indeksteki, kaynak hash'i hâlâ aynı olan,
güvenilir public/internal notlar sayılır; özel, emekli, reddedilmiş veya başka
notla geçersiz kılınmış kaynaklar dışarıda kalır. Değişmiş/okunamayan kaynaklar
`stale_count` ile belirtilir; yeni veya değiştirilmiş notların güncel sayımı için
önce `python beyin.py sync` çalıştırın. Boş veya şablon tarihleri atlanır;
geçersiz tarihler ayrı sayılır. Oturum açılışına yeni satır veya otomatik hatırlatma
eklenmez; `doctor` mevcut tanılama davranışını korur.
İndeks henüz oluşturulmamışsa triage diğer taramaları yapar ve bu bölümü
taranamadı olarak gösterir. Kasa ve yerel çalışma durumu salt okunur kalır.

Eşlikçi özetinde `Kurallar.md`, `Threads.md` veya `Last-Session.md` okunamazsa
JSON'da `companion.status: partial` ve `unreadable_sources` listesi döner.
İnsan çıktısı okunamayan alanı sıfır yerine `taranamadi` olarak gösterir.
Geçersiz UTF-8 içeren kaynaklar ve dosya yerindeki dizinler okunamayanlar
arasında listelenir.
Bulunmayan isteğe bağlı dosyalar hata sayılmaz. Triage çıkış kodu değişmez;
çıktı, hata metnini ve dosyanın içeriğini kopyalamaz.
Zorunlu `beyin_v3_hygiene` modülü yüklenemezse triage, yükleme hatasını standart hata
akışına yazar ve `1` çıkış koduyla sonlanır.

## V2 geçişi

[V2 migration rehberi](MIGRATION.md) eski kaynakların korunmasını ve writer geçişini anlatır. Tanınan V2 özetleyici/derleyici devreden çıkarılır. Modelle bilgi damıtmayı artık aktif ajan, `beyin` skill'i üzerinden bilinçli olarak yapar; deterministic görünümler bunun yerine bilgi uydurmaz. Özelleştirilmiş veya harici eski işler ayrıca değerlendirilir.

İlk kurulum/geçiş dahil son sistem işlemi `rollback` ile geri alınabilir; yeni kullanıcı notları kalır. Yarım işlemi `recover` tamamlar. [Komutlar ve sınırlar](UPDATE.md).

## Doğrulama sınırı

[Platform testleri](PLATFORM-TESTS.md) ve [gerçek istemci oturumları](LIVE-CLIENTS.md) ayrı kanıtlardır. Runtime'ın daha önceki native CI başarısı yeni updater paketinin final CI veya release kanıtı yerine geçmez. Codex CLI kontrolü de Codex Desktop cold-session kontrolünün yerine geçmez.

Önceden sabitlenen [semantik sözleşme](SEMANTIC-TEST-CONTRACT.md) küçük, sentetik bir kaynak bulma/durum testidir. Motor kelime tabanlı arama kullanır; embedding veya genel doğal dil anlama başarısı iddia edilmez. Fixture'a göre kodlama yapılmaz; development ve holdout sonuçları ayrı kaydedilir. [Temel karşılaştırma](BASELINE.md).

Gerçek kullanımda kancanın enjekte ettiği kaynakların sonradan açılıp açılmadığını Claude Code transkriptlerinden salt okunur sayan geliştirici aracı: [kullanım raporu](USAGE-REPORT.md). Yayın paketine girmez.

## Teknik ve tarihsel kayıt

[Ürünleştirme durumu](PRODUCTIZATION-PLAN.md) · [Komut detayları](QUICKSTART.md) · [Serai desenleri](SERAI-PATTERNS.md).

İlk incelenen public taban `2e074cc` idi. [Public mimari](public-architecture.md), [yerel mimari](local-runtime-architecture.md), [eşitlik/migration değerlendirmesi](parity-and-migration.md) ve [sorun incelemeleri](issue-validation.md) tasarım geçmişidir; mevcut uygulamanın yerine kullanılmaz.

### Kasanın verdiği cevabı sınama

`beyin.py selftest --mode context --limit 3 --budget 8000` mevcut indeks üzerinde, `context --no-sync` ile aynı kayıt metnini puanlar. Sorunun `sentence` değeri bütçeye sığmayan bölümde kaldıysa sonuçta `truncated` sayılır. Soru dosyasında bir `source` veya kabul ettiğin yolları içeren bir `sources` listesi kullanabilirsin. Bu mod önceki ölçümü değiştirmez.

Selftest, soru dosyasını ve aday modunda kullanılan `selftest-last.json` özetini UTF-8 BOM ile de okuyabilir.
