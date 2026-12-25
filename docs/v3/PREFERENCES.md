# Otomatik kontrol ve bağlam tercihleri

Kullanıcı ayarı `.beyin-preferences.json` içinde; yönetilen release dosyası değildir. Installer, updater ve rollback bu dosyayı değiştirmez. Dosya yoksa normal profil geçerlidir; yalnız Claude Code ve Codex'te [oturum başı](#oturum-başı-hafıza-bağlamı) daha geniştir. Ortak Python uygulaması Windows, macOS ve Linux'ta aynı ayarları okur; yeni servis veya model bağımlılığı yoktur.

`.beyin-preferences.json`, `.beyin-daily-layout.json`, `.beyin-note-language.json`,
`.beyin-person-template.json` ve runtime klasöründeki şu ayar dosyalarının başında tek bir UTF-8 BOM
kabul edilir: `hygiene.json`, `inbox-report.json`, `context-fill.json`, `context-share.json`,
`context-dedupe.json`, `companion-limits.json`, `companion-context.json`, `parallel-sessions.json`,
`project-context.json`, `devices.json`, `hermes-platforms.json`, `chat-trace.json`,
`mutation-queue-settings.json`, `release-preferences.json`, `index.json`, `index-root.json`, `jev.json`,
`jev-auto-context-audit.json` ve `yakala/ajan/config.json`. Beyin bu ayarları BOM'suz UTF-8 olarak kaydeder.

`python3 beyin.py preferences --profile economical` ile ekonomik, `--profile normal` ile normal, `--profile manual` ile manuel kullanım. Argüman verilmezse ayarlar okunur. Ajan bunları beyin skill'i üzerinden uygular. `--human` okunabilir çıktı sağlar.

Alanlar: `auto_sync` boolean; `interval_minutes` 0–1440 (0 her olay); `context_mode` turn/session/off; `context_chars` 1000–12000. Karakter sınırı ek hook bağlamının tamamına uygulanır; token kotası değildir. Sayısal ve bilinmeyen alanlar doğrulanır, hatalı dosya sessizce ezilmez.

Dosya okunamazsa (elle düzenlemede kalan virgül, iki makineden gelen git çakışması, yarım kopya) kanca otomatik vault bağlamı vermez ve nedenini dosya adıyla söyler; `doctor` dosyayı `damaged_files` altında onarım adımıyla listeler ve raporun geri kalanını sürdürür. Tek alan değiştirmek (`--context-mode turn` gibi) bilinmeyen değerlerle birleşemeyeceği için reddedilir. Açıkça bir profil seçmek (`preferences --profile normal`) bozuk dosyayı silmeden `.beyin-preferences.json.invalid-<zaman>` adıyla yanına saklar ve profili yazar; eski dosyadaki sır süzgeci tercihi okunabiliyorsa korunur, okunamıyorsa açık yazılır. Yeni değerler önce doğrulanır ve yazılır, bozuk dosya ancak tek bir atomik değişimle yerini bırakır: reddedilen bir değer (`--context-chars 500` gibi) ya da yazılamayan bir dosya bozuk dosyayı olduğu gibi bırakır, arada varsayılan ayarlar hiç devreye girmez. Kayıt (receipt) ve not yazımı bu sürede durmaz; sır süzgeci açık sayılır. İlgisiz bir ayarı değiştirirken bozuk `.beyin-note-language.json`, `.beyin-daily-layout.json` ya da `.beyin-person-template.json` engel olmaz, `settings_notices` altında adıyla bildirilir; o ayarın kendisini değiştirmek bozuk dosyayı yine ezmez.

Runtime klasöründeki makineye özel ayar dosyalarında da bozuk dosya sessizce ezilmez. `hygiene.json`, `inbox-report.json`, `context-fill.json`, `context-share.json`, `companion-limits.json`, `companion-context.json`, `release-preferences.json`, `index.json` ve `index-root.json` bozukken ilgili bayrak reddedilir; dosyayı düzelt ya da sil. `parallel-sessions.json`, `context-dedupe.json`, `project-context.json` ve `hermes-platforms.json` için ilgili bayrak onarım yoludur: bozuk dosya önce `<dosya adı>.invalid-<zaman>` adıyla yanına saklanır (macOS ve Linux'ta 0600), sonra yeni değer yazılır ve saklanan ad `settings_notices` altında bildirilir. Bozuk `hermes-platforms.json` içindeki eski listeler okunamadığı için yeni dosyaya yalnız komutta verdiğin platformlar girer. Bu dört dosyadan biri sembolik bağ, klasör ya da okunamayan bir dosyaysa komut hiçbir şey kaydetmeden durur.

Bozuk `release-preferences.json` salt okunur `preferences` çağrısını durdurmaz: sürüm bildirimi kapalı
gösterilir ve dosya adıyla bildirilir. `doctor` dosyayı `damaged_files` altında onarım adımıyla listeler.
Dosyayı silersen ya da taşırsan bildirim varsayılana, yani açık duruma döner; kapalı kalsın istiyorsan ardından
`preferences --update-notifications off` çalıştır.

Ekonomik profil: auto_sync=true, interval_minutes=15, context_mode=session, context_chars=2000. Manuel: auto_sync=false ve context_mode=off. Mevcut ayarların yalnız bir alanını değiştirmek için örneğin `preferences --interval-minutes 30`; profil seçmek otomatik kontrol ve bağlam alanlarını o profile sıfırlar, bağımsız sır süzgeci tercihini korur. Aralık değiştirmek kapalı kontrolü açmaz.

## Günlük receipt düzeni

Kaydın başlığındaki damga, receipt'in yazıldığı yerin saati ve ofsetidir
(`2026-12-15T19:27:02.964740+01:00`). Kasa sonradan başka bir saat diliminde açılsa da
değişmez. 3.29.0 ve öncesinde yazılmış receipt'ler UTC (`+00:00`) damgasını korur. Dosya
adı ise açılan makinenin yerel günüdür.

`python3 beyin.py preferences --daily-layout flat` günlük receipt görünümlerini
`daily/YYYY-MM-DD.md` yoluna yazar. Varsayılan `v3`, mevcut `daily/v3/YYYY-MM-DD.md`
düzenini korur; geri dönmek için `--daily-layout v3` kullan. Tercih sonraki `sync` ile
uygulanır. Ayar vault kökündeki `.beyin-daily-layout.json` dosyasındadır; vault'u Git ile
eşitliyorsan bu dosyayı da eşitle. Makineye özel değildir, profil değişimleri etkilemez.

`python3 beyin.py preferences --daily-layout off` sonraki eşitlemede günlük receipt
görünümlerini ve `knowledge/v3/outcomes.md` üretimini durdurur. Takip edilen
değişmemiş görünümler kaldırılır; düzenlediğin veya sahipliği doğrulanamayan
dosyalar korunur. İnsan günlükleri, receipt dosyaları ve `recap` etkilenmez.
Geri dönmek için `--daily-layout v3` veya `flat` seç. Kasa birden fazla
makineye eşitleniyorsa `off` seçmeden önce yazan tüm makineleri güncelle.
Ayrı dosya eski sürümlerin sıkı `.beyin-preferences.json` şemasıyla uyumluluğu korur;
eski motorlar bu tercihi uygulamaz, aynı vault'a yazan tüm makineleri güncelle.
Düz görünüm sahipliği ayrı `receipt_flat_views` tablosunda tutulur; 3.11.0'a
`rollback` eski motorun görünüm tablosuna tanımadığı yollar bırakmaz. Eski motor
`daily/v3/` düzenini kullanır ve mevcut düz görünümleri korur. Yeniden güncelleme
sonrası tercih tekrar uygulanır. Obsidian günlük not eklentisi düz görünümü açarsa
oraya yazılan metin de elle düzenlenmiş görünüm sayılır ve kurtarmada arşivlenir.

Flat hedefinde motorun takip etmediği, generated olmayan bir insan günlüğü varsa dosya
korunur, görünüm yazılmaz ve çakışma oluşmaz.
`knowledge/v3/outcomes.md` yalnız en yeni 50 receipt'i gösterir; her receipt `receipts/`
klasöründe kalır. İnsan günlüğü olan bir günün kayıtları örneğin
`python3 beyin.py recap --since 2026-09-28 --until 2026-09-28 --limit 100` ile listelenir.
İnsan günlüğüne referans veren receipt'ler bağlamdan gizlenmez.
Düzen değişince eski takip edilen görünüm yalnız son yazılan baytlarla aynıysa kaldırılır.
Elle düzenlenmiş görünüm korunur ve `sync` ile `doctor` görünür uyarı verir.
`python3 beyin.py sync --recover-views` bu düzenlemeyi yanındaki `.archive/` içine
kayıpsız arşivleyip görünümü yeniden üretir veya eski görünümü kaldırır. Bu komut da
takip edilmeyen insan günlüğüne dokunmaz.

`preferences --human` etkin düzeni ve hedef yol kalıbını gösterir. Flat hedefi sembolik
bağlantıysa hedef dosyaya dokunulmaz; `sync` kaynak uyarısı ile diğer notları işlemeye
devam eder. State yeniden kurulduktan sonra eski düzende kalan `generated: true` ve
`kind: receipt-index` görünümleri de bulunur. Baytları yeni düzende üretilecek içerikle
aynıysa emekliye ayrılır; eşleşmiyorsa elle değiştirilmiş olabilecekleri için korunur
ve yalnız `--recover-views` ile kayıpsız arşivlenir. Flat dosya adı tek başına sahiplik
kanıtı değildir; state ve generated başlığı birlikte kaybolmuşsa insan notu sayılır.

Üretilmiş bir görünüme dayandığı için bağlamdan dışlanan receipt'in kimlik kanıtı
`receipts/<event-id-sha256>.md.view-provenance.json` içinde kalır. Receipt Markdown'ı
değişmez; işaret özet metni veya not içeriği taşımaz. State silinip yeniden kurulduğunda
ya da başka makineye geçildiğinde bu receipt dışarıda kalır; aynı eski günlük yolunu
sonradan kullanan insan notuna dayanan **yeni kimlikli** receipt'ler görünür olabilir.
`receipts/` eşitlenirken bu JSON dosyalarını da eşitle ve geçmiş kanıtı korumak için
silme. İşaret bozuksa sessizce onarılmaz; ilgili receipt dışarıda tutulur, uyarı verilir
ve mevcut görünümler korunur. İşaret yazılamadığında veya POSIX dizin `fsync` başarısız
olduğunda da görünümün son kopyası silinmez; sorun giderilip `sync` yeniden çalıştırılır.
Windows'ta Python'un standart API'siyle dizin `fsync` yoktur; dosya `fsync` ve atomik
yenileme uygulanır. Eski motorlar yeni JSON işaretlerini okuyamaz; dosya biçimi onları
bozmasa da state kaybından sonraki bu dışlama güvencesi için tüm makineleri güncelle.
Önceki sürümden kalan SQLite dışlama satırları ilk `sync` sırasında bu işaretlere
aktarılır. Güncellemeden önce hem state hem eski görünümün kanıtı zaten kaybolmuşsa
geçmiş güvenle çıkarılamaz; eski state veya vault yedeği gerekir. İnsan günlüklerini
yanlışlıkla gizlememek için yalnız dosya adından geçmiş sahiplik uydurulmaz.

### Obsidian grafiği ve receipt dosyaları

Her receipt `receipts/<event-id-sha256>.md` adıyla yazılır. Bu ad receipt'in kimliğidir:
aynı gönderimin tekrarı, yarım kalan yazmanın kurtarılması, başka makineden gelen kopyanın
eşleşmesi ve eski sürümler bu adla çalışır. Beyin bu yüzden receipt dosyalarını yeniden
adlandırmaz; elle de yeniden adlandırma, adı eşleşmeyen dosya receipt olarak okunmaz.

`daily/v3/` ve `knowledge/v3/outcomes.md` görünümleri receipt'e
`[[receipts/<hash>.md|<event_id>]]` biçiminde bağlanır, okuma görünümünde hash yerine
event id görünür. Özeti gizlenen receipt'te (özel, güvenilmeyen, okunamayan veya indeks
dışı bırakılan kaynağa bağlı) event id de gösterilmez; bağlantı yalnız hash adıyla kalır,
çünkü ajanın seçtiği id çoğu zaman özetle aynı işi anlatır. `recap` da event id göstermez.

Obsidian grafiği düğümleri dosya adıyla etiketler; `aliases` veya `title` özelliği çekirdek
grafikteki etiketi değiştirmez. Receipt düğümleri bu yüzden grafikte hash adıyla görünür ve
son kayıtlara bağlanan `outcomes` büyük bir merkez düğüm olur. Beyin `.obsidian/` ayarlarına
dokunmaz; receipt'leri grafikten çıkarmak Obsidian'da kullanıcının seçimidir:

- Yalnız grafikten gizlemek için Graph view ayarlarında (dişli simgesi) Filters > Search files
  alanına `-path:"receipts/"` yaz. Üretilmiş görünümleri de gizlemek için
  `-path:"receipts/" -path:"daily/v3/" -path:"knowledge/v3/"` kullan. `path:` yolun içinde
  arar; adı `receipts` ile biten başka bir klasör de gizlenir. Arama ve dosya gezgini değişmez.
- Grafikten ve aramadan birlikte çıkarmak için Settings > Files and links > Excluded files
  listesine `receipts/` ekle (istersen `daily/v3/` ve `knowledge/v3/` de). Obsidian bu
  kalıplara uyan dosyaları Graph view, Search ve unlinked mentions içinde göstermez, Quick
  Switcher ve bağlantı önerilerinde geri plana alır.

Bu ayarlar yalnız Obsidian'ı etkiler; `sync`, `recap`, `context` ve oturum açılış bağlamı
aynı kalır. Flat düzende görünümler insan günlükleriyle aynı `daily/` klasöründedir;
`daily/` klasörünü dışlarsan kendi günlüklerin de gizlenir.

## Hafıza dosyası sınırları

`Last-Session.md` varsayılan olarak 3.000, `Threads.md` 8.000 karakterle sınırlıdır.
`python3 beyin.py preferences --last-session-chars 4000 --threads-chars 12000` sınırları
1.000 ile 200.000 arasında değiştirir, `0` ilgili sınırı kapatır. Bu iki alan vault
tercih dosyasında değil, runtime klasöründeki `companion-limits.json` dosyasında tutulur:
eski sürümler bilinmeyen tercih alanını reddettiği için rollback güvenli kalır, ayar ise
makineye özeldir. Profil değişikliği sınırları sıfırlamaz. Hatalı değer veya bozuk sınır
dosyası hiçbir ayarı kaydettirmez. Sınır aşılınca oturum başındaki uyarı, `doctor` raporu
ve kayıpsız `companion-compact` komutu [companion incelemesinde](COMPANION-PARITY.md)
anlatılır.

`Last-Session.md` sınırı aşıldığında `companion-compact`, yeni oturumlara yer bırakmak
için dosyayı ayarlanan sınırın %70’ine indirmeyi hedefler. Örneğin 4.000 karakterde
arşivleme başlamaz. 4.001 karakterde hedef 2.800 olur. Kartlar bölünmez. En yeni kart
ve korunan oturumlar nedeniyle sonuç hedefin üzerinde kalabilir. `Threads.md` için
arşivleme kendi sınırına ulaşıldığında durur. Oradaki `## Beklemede` bölümü sınıra
sayılmaz ve taşınmaz ([ayrıntı](COMPANION-PARITY.md#bekleyen-konular-1284)).

## Oturum başı hafıza bağlamı

Oturum başındaki hafıza bağlamı (ve "nerede kaldık" gibi süreklilik soruları) `Core`, `Kurallar`,
`Last-Session`, `Threads` ve `Journal` dosyalarını birlikte taşır. Yalnız iki handoff dosyasının
sınırları 3.000 + 8.000 karakter olduğundan 12.000 tavanı dar kalabilir.
`python3 beyin.py preferences --companion-context-chars 24000` bu açılış bağlamına 1.000 ile
24.000 arasında ayrı bir bütçe verir; `0` yeniden `context_chars` değerini kullanır. Diğer
turlardaki bağlam `context_chars` ile sınırlı kalır.

Hiç boyut seçilmemişse bu bütçe Claude Code ve Codex'te 8.000 karakterdir (#1239), sınırı
ölçülmemiş istemcilerde `context_chars` (5.000). Seçilmemiş demek, ne kasada
`.beyin-preferences.json` ne runtime klasöründe `companion-context.json` var demektir; bu yüzden
kayıtlı hiçbir ayar değişmez ve 8.000 hiçbir dosyaya yazılmaz. Tercih dosyası bütün alanları
birlikte tutar: başka bir tercihi (örneğin sır süzgecini) ilk kez kaydedince de oturum başı
`context_chars` değerine döner. Komut bunu söyler; `--companion-context-chars 8000` geri açar,
`--companion-context-chars 5000` eski varsayılanı seçer.

Ayar vault tercih dosyasında değil, runtime klasöründeki `companion-context.json` dosyasında
tutulur: eski sürümler tercih dosyasındaki bilinmeyen alanı ya da aralık dışı değeri
reddettiği için rollback güvenli kalır. Bozuk dosya açılışı `context_chars` sınırına döndürür
ve kendiliğinden ezilmez.

İstemcinin kendi sınırı bu bütçeden önce gelir. Claude Code, hook'un `additionalContext`
metni 10.000 karakteri aşınca metni oturum klasöründe bir dosyaya yazar ve modele yalnız dosya
yolu ile ilk ~2.000 karakterlik önizlemeyi verir; bu sınırı yükselten bir ayar yoktur. Dolu
companion'da önizlemeye yalnız `Core` ve `Kurallar` sığar, `Last-Session`, `Threads` ve
`Journal` otomatik bağlamdan düşer (#175). Bu yüzden Claude Code oturumlarında hem açılış hem
tur bağlamı en fazla 9.500 karakterle üretilir (`context_chars` 12.000 olsa da); `preferences`
çıktısı bunu `client_context_notice` ile söyler. Codex de varsayılan olarak 10.000 UTF-8 baytı
(4 baytlık 2.500 yaklaşık token) aşan hook bağlamını dosyaya taşır ve modele yalnız baş ve son
önizlemeyi verir; ortası düşer (`codex-rs/hooks/src/output_spill.rs`). Türkçe harfler 2 bayt
tuttuğu için Codex oturumlarında bağlam aynı 9.500 karakter bütçesiyle üretilir, metin 10.000
baytı geçerse bütçe orantılı küçültülüp yeniden üretilir. Süre bütçesi içinde sığan bir
açılış bulunamazsa hook yeni kaynak okumadan eldeki metni sınırlar ve atlanan içeriği
tam bir `[truncated: read source]` işaretiyle belirtir. Antigravity, OpenCode, Hermes ve OMP için
böyle bir sınır ölçülmedi.

**Codex'te isteğe bağlı tam kimlik.** Varsayılan kurulum ek alan açmaz. Destekleyen Codex
sürümlerinde `.codex/hooks.json` içindeki yalnızca Beyin'e ait `SessionStart` komutuna
(`command` ile aynı düzeye) `"additionalContextLimit": 4500` ekleyebilirsin. Değişen komutu
Codex CLI'da `/hooks` üzerinden inceleyip yeniden onayla. Onaylanana kadar Codex bu komutu
atlayabilir. Aynı komut yeniden kurulurken ayar korunur. Kapatmak veya eski bir sürüme
dönmek için bu alanı kaldırıp değişen komutu tekrar incele.

2501 ile 4500 arasındaki tam sayılarda ek alan en fazla `min(6000, 4 × (limit − 2500))`
UTF-8 baytıdır. Doğrulanmış Core.md (tek kimlik Soul.md ise o) kaynak başlığıyla birlikte
sığarsa normal bütçeden çıkar ve aynı yanıtın sonunda bir kez gelir. Sığmazsa eski paylaşım
kullanılır. Bu seçenek açılıştaki token kullanımını artırabilir. Normal mesaj sınırı değişmez.
`doctor` JSON çıktısında `companion_opening.codex_identity.separate_block_bytes` örnek
üretimde ayrılan bloğun boyutudur. Sıfır, ayrı blok oluşmadığı anlamına gelir.
Bu ölçüm, istemcinin hook'u çalıştırdığını veya bağlamı teslim ettiğini kanıtlamaz.

Açılışta hafıza dosyaları kırpılıyorsa sorgusuz seçilen ilgisiz bir not eklenmez; kalan
bütçe kırpılan dosyalara döner. Dosyalar tam sığıyorsa en fazla 1.500 karakterlik bir
güncel not eklenebilir.

`Kurallar.md`'nin bu bütçede en fazla kaç karakterinin tam geldiğini `doctor`
`companion_rules_opening` altında söyler; kurallar kırpılıyorsa `--human` çıktısı bunu tek
satırla bildirir (#374). Sayı öbür companion dosyalarının boyutuyla ve receipt'le değişir.
Core 544, Last-Session 1.743, Threads 543 karakter ve bir receipt taşıyan örnek bir kasada
5.000 karakterlik açılış yaklaşık 1.550-1.750, varsayılan 8.000 yaklaşık 3.050-3.300
karakter gösterir; satır başına ~50 karakterlik kurallarla bu 30 ile 60 kural arasıdır.

## Opt-in sır süzgeci

`python3 beyin.py preferences --secret-filter on` komutu receipt özeti, note-create ve task-create gövdesi, bu komutların ve task-update değişikliklerinin yazarın doldurduğu üst bilgi alanlarında (`title`, `summary`, `tags`, `aliases`, `owner`, `facts` ve kendi eklediğin alanlar) yaygın erişim anahtarı biçimlerini yazmadan önce `[REDACTED]` ile değiştirir. Kaydı tanımlayan, bağlayan ya da gizliliğini belirleyen alanlar (`id`, `project`, `supersedes`, `evidence_refs`, tarih ve gizlilik alanları gibi) olduğu gibi yazılır; bu alanlara, alan adlarına ve sayı olarak yazılmış bir değere konan sır maskelenmez. Varsayılan kapalıdır; profil değişikliği bu bağımsız tercihi değiştirmez. Kapatmak için `--secret-filter off` kullan.

Tercih kapalıyken vault klasörünün dışındaki bir çalışma klasöründen gelen yazmalar ayrıca denetlenir (örneğin köprünün ya da Stop hatırlatmasının başka bir proje klasöründeki ajana not veya receipt yazdırdığı durum). Denetlenen işlemler yeni içerik ekleyenlerdir: `note-create`, `note-edit`, `homepage-create`, `task-create`, `task-update`, `receipt`, `checkpoint` (`--dry-run` önizlemesi hariç), `chat-trace write` ve özet veren `chat-trace backfill`, `mutation-queue --enqueue`. Bu isteklerdeki herhangi bir metin (gövde, başlık, etiket, `facts`, bağlantı, event id, bayrak değeri, `--file` ya da `--summary-file` dosya adı ve içeriği, stdin) tanınan bir sır içeriyorsa komut hiçbir şey yazmadan, kuyruğa almadan ve runtime klasörüne dokunmadan çıkış 1 ile reddedilir. JSON hata çıktısı `OutsideSecretRefused` adını ve sırrın bulunduğu alanı ya da seçeneği söyler, sırrın kendisini söylemez; `--human` çıktısı yalnız mesajı gösterir. Sırrı çıkarıp komutu yeniden çalıştır. Metin gerçekte sır değilse (örneğin bir anahtar biçimini anlatan örnek), tam değeri yazmadan anlat ya da aynı komutu vault klasörünün içinden çalıştır (`chat-trace backfill` özetini nereden çalışırsa çalışsın kendisi de denetler; orada tek yol tam değeri yazmamaktır). Hiçbir şey maskelenmediği için yazılan metin istenen metindir (sohbet izi her metni zaten tek satıra katlar); tekrar, kopya ve çakışma karşılaştırmaları eskisi gibi çalışır. İstek denetiminden geçen bir yazmada sync motoru, tercih açık olsaydı maskeleyeceği her metni yazacağı biçimiyle (sayılar, katlanmış sohbet izi paragrafı, düzenlemeden sonraki notun tamamı) aynı algılayıcıyla yeniden denetler ve sır bulursa maskelemek yerine reddeder. Bu ikinci denetim çok adımlı bir komutta önceki temiz adımlar yazıldıktan sonra devreye girebilir: sır hiçbir zaman yazılmaz, ama komut yarıda durabilir; `checkpoint` reddedilen adımı `steps` içinde hata olarak gösterir. Bu yüzden zaten sır içeren bir notu dışarıdan düzenlemek de (`note-edit`, sohbet izi) tercih açıkkenki gibi reddedilir. Dışarıdan çalışan bir komut tercihi bir kez okur; o anki değer bütün komut için geçerlidir. Okumalar, önizlemeler, ayarlar ve kuyruktaki bir kaydın `--retry`/`--dismiss` işlemi denetlenmez. Çalışma klasörü vault'la çözülmüş yoluyla ve klasör kimliğiyle karşılaştırılır: vault'a giden bir symlink içeride, vault altına bağlanmış bir proje klasörü dışarıda sayılır; silinmiş ya da okunamayan bir çalışma klasörü dışarıda sayılır. Kurulumda sır denetimi modülü eksikse dışarıdan gelen bu yazmalar reddedilir.

Vault içinden çalışan komutlar ve tercih açıkken her yerden çalışan komutlar eskisi gibidir. Tercih açıkken yalnız yukarıda sayılan alanlar maskelenir: receipt özeti (`checkpoint`'in receipt adımı dahil), `note-create` ve `task-create` gövdesi, bunların ve `task-update` değişikliklerinin üst bilgisinde kaydı tanımlayan alanlar dışındaki bütün alanlar; receipt'in event id ve bağlantı alanları olduğu gibi yazılır. `note-edit`, `homepage-create`, `chat-trace write` ve `checkpoint`'in kart, Threads ve sohbet izi adımları metni değiştirmez, sır içeren sonucu yazmadan reddeder; `mutation-queue --enqueue` kaydı olduğu gibi kuyruğa alır, `--replay` her kaydı hedef yazıcısının (not ya da görev yazıcısı) kuralıyla işler.

Bu denetim şu yazıcıları kapsamaz; her biri nereden çalıştırılırsa çalıştırılsın eskisi gibi davranır: Yakala yakalamaları (`yakala ekle`, `yakala bitti`, açılır pencere), `ingest-server` ve `workspace provision` metni sır süzgecinden geçirmeden yazar, tercih açık olsa bile (`workspace plan` yalnız önizleme döndürür, yazmaz); `beyin.py web` sayfasının görev yazmaları kişinin kendi kapısıdır, sunucu hangi klasörden başlatılırsa başlatılsın yalnız tercihe uyar; `learn` adayı her zaman maskeler; `ingest` yalnız runtime klasörüne yazar ve süzmez; `mutation-queue --replay` daha önce kabul edilmiş kayıtları tercihe göre işler. Yakalama yollarının da dışarıdan gelen sırrı reddetmesi ayrı bir sonraki iştir.

`TYPESAFE_API_KEY=...`, `OPENAI_API_KEY=...`, `MY_SECRET=...`, `DB_PASSWORD=...`, `AWS_SECRET_ACCESS_KEY=...` ve `PRIVATE_KEY=...` gibi ön ekli ortam değişkeni atamaları da tanınır; `export`, `set`, `$env:`, `os.environ["..."] = ...`, Go `:=`, Ruby/PHP/Perl `=>` ve tırnaklı yazım desteklenir. `Authorization` başlığının `Token` ve `ApiKey` değeri JSON, Python sözlüğü ya da YAML içinde tırnaklı yazıldığında da (`"Authorization": "Token ..."`) `Bearer` gibi yalnız değeriyle maskelenir, tırnaklar yerinde kalır. XML yapılandırma öğeleri (`<password>...</password>`, `<api_key>...</api_key>`, `<secret>...</secret>`, `<token>...</token>`, `<passphrase>...</passphrase>` gibi eşleşen tek satırlık etiketler; boş, kısa veya yer tutucu değerler hariç) ile `curl -u` / `--user` kimlik bilgileri (`kullanici:parola`; parolasız veya yer tutucu değerler hariç) de maskelenir. Kısa parola bayrakları yalnız kendi aracının argümanları arasında okunur: `sshpass -p`, MySQL/MariaDB istemcilerinin bitişik `-pPAROLA` biçimi, `docker login -p`, `redis-cli -a` ve SQL Server araçlarının (`sqlcmd`, `osql`, `bcp`) `-P` bayrağı; başka bir komutun `-p` bayrağı (port, `mkdir -p`), yer tutucular ve değişkenler metin kalır. Ad ile değer arasında `=` veya `:` olmayan Windows `setx` ve `[Environment]::SetEnvironmentVariable` ile fish `set -x` komutları da tanınır; bu komutlarda tırnaksız değer en az bir rakam içermelidir, böylece düz yazıdaki bir sonraki kelime karartılmaz. `wp-config.php` içindeki `define( 'DB_PASSWORD', '...' );` satırı ile SQL'in `CREATE` ya da `ALTER` ile başlayan `USER`, `ROLE` ve `LOGIN` komutlarındaki `IDENTIFIED BY '...'` ve `PASSWORD '...'` da tanınır; yalnız tırnakların içi maskelenir, `CREATE` ya da `ALTER` geçmeyen bir cümledeki `PASSWORD '...'` metin kalır. Tanınan sır adı değişkenin sonunda olmalıdır: `PUBLIC_API_KEY_NAME`, `API_KEY_COUNT` ve `SSH_PRIVATE_KEY_PATH` gibi yapılandırma adları bu nedenle karartılmaz. Hugging Face tokenizer alanları (`pad_token`, `eos_token`, `bos_token`, `unk_token`, `sep_token`, `cls_token`, `mask_token`) sır sayılmaz. Türkçe harf içeren bir adda (`KİŞİSEL_API_KEY=...`) değer karartılır, adın Türkçe kısmı korunur. Mevcut değer uzunluğu ve biçim sınırları geçerlidir; her ortam değişkeni veya kısa parola sır olarak algılanmaz. Tırnak veya ters tırnak içindeki boşluklu değerler (`password: "must be rotated every month"`, `şifre: "her ay değiştirilmeli"` gibi) düz yazıyı korumak için bilinçli olarak maskelenmez; boşluk içeren belirli bir sabit parolayı maskelemek için `secret-patterns.txt` kullanılabilir. Tek istisna, Google'ın gösterdiği biçimdeki uygulama şifresidir: bir sır etiketinden sonra tek boşluklarla ayrılmış, dörder küçük harflik (a-z) tam dört grup (`Gmail uygulama şifresi: ...`, `SMTP_PASSWORD="..."`) maskelenir; değer orada bitmiyorsa ya da gruplardan en az ikisi yaygın bir İngilizce sözcükse cümle sayılır.

Çıplak `token` etiketi bir istisnadır. Etiket iki nokta ile değerini adlandırdığında (`token: ...`) ve değer bir sözcük ya da bir yer tutucu olduğunda (`{token_ids}` gibi) düz yazı sayılır ve maskelenmez; böylece “dosya yaklaşık 5,2 bin token: özetlemeden sonra” cümlesi geçen bir notun düzenlenmesini engellemez. Aynı etiketin yanındaki binlik noktalı bir sayı da (`Toplam token: 12.500.000`, `**Token:** 1.250.000`) kullanım sayısıdır ve metin kalır; noktasız bir rakam dizisi (`Token: 48213907`) bir kod olabileceği için maskelenir. Atama (`token=...`, `token:=...`), ön ekli ad (`GITHUB_TOKEN`), öteki sır adları (`access_token`), Türkçe iyelik (`token'ı`) ve sır biçiminde bir değer (rakam ya da simge içeren) eskisi gibi maskelenir. Sağlayıcı biçimindeki bir anahtar (`ghp_...`) etiketten bağımsız olarak maskelenmeye devam eder.

`curl` kimlik bilgisi seçeneğin her yazımında aranır: birleşik `-su`, bitişik `-uKULLANICI:PAROLA`, `--proxy-user` / `-U` ve satır sonunda `\` ile sonraki satırda süren komut. Aynı seçenek bir komutta iki kez yazılırsa (`--next`) ikisi de maskelenir; üçüncüsü ve sonrası metin kalır.

Groq, xAI, Replicate ve NVIDIA anahtarları, Docker Hub ve Supabase kişisel erişim jetonları ve `ya29.` önekinden sonra tek parçalı bir değer taşıyan Google OAuth erişim jetonları tek başlarına yazıldıklarında da tanınır.

Etiket Markdown işaretiyle yazıldığında da tanınır: `**şifre:** ...`, `**şifre**: ...`, `*parola:* ...`, `__password:__ ...`, `==api_key:== ...` ve ters tırnak içindeki `token` etiketi; liste ve alıntı içinde de geçerlidir. Bu yazımda yalnız değer maskelenir, etiket ve işaretleri yerinde kalır. Notlar alanı çoğu zaman bu biçimde anlattığı için yalnız harflerden oluşan, 16 harften kısa tek bir sözcük (`**API key:** Settings sayfasından`, `**Şifre:** zorunlu`), web adresi ve yer tutucu (`${DB_PASSWORD}`, `OPENAI_API_KEY`) metin kalır; bu biçimde yazılmış, yalnız harften oluşan kısa bir parola bu yüzden maskelenmez.

Etiket ile ayırıcı arasında kısa bir ek de durabilir: `Wi-Fi şifresi (misafir): ...`, `**API key (prod):** ...`, `Şifre 2: ...`, `aws configure` çıktısındaki `AWS Secret Access Key [None]: ...`. Obsidian Dataview alanı (`şifre:: ...`) da tanınır. Bu yazımda da yalnız değer maskelenir ve değer en az bir rakam taşımalı ya da 16 veya daha çok küçük harften oluşmalıdır; tarih, `1Password`, `token` etiketinin yanındaki sayı (`Token (giriş): 48213907`, `Token (giriş/çıkış): 48.213/12.500`), anahtar ya da token etiketinin yanındaki model, tür ya da değişken adı (`API key (model): gpt-6.2-sol`, `Encryption key (algoritma): AES-256-GCM`), kısaltılmış anahtar (`sk-...9f3a`) ve bir yeri gösteren değer (`[[not]]` bağlantısı, dosya yolu, IP ya da sunucu adresi) metin kalır. Kod gibi okunan bitişik yazım (`create_token(user_id):`) etiket sayılmaz.

Tek etikette yazılan kullanıcı adı ve parola (`Kullanıcı adı / şifre: ahmet@ornek.com / ...`, `E-posta ve şifre: ...`, `username/password: ...`) birlikte okunur: parola maskelenir, e-posta adresi ya da düz bir sözcük olan kullanıcı adı kalır (rakam taşıyan ya da sır gibi duran bir ad da maskelenir). Kullanıcı adı boşluksuz olmalı, parola en az sekiz karakter olmalı ve bir rakam taşımalıdır; ikisi eğik çizgiyle ayrılmışsa rakamsız ama üretilmiş gibi duran bir parola da (`GizliParola`), virgülle ayrılmışsa simge taşıyan bir parola da (`Gizli!Parola`) maskelenir. Virgülden sonra başka bir alan geliyorsa (`admin, newPassword: ...`) o alan kendi etiketiyle okunur. Yalnız küçük harften oluşan kısa bir parola bu yazımda tanınmaz. Girişin nerede durduğunu söyleyen not (`Kullanıcı adı ve şifre: bkz [[hesaplar-2026]]`, `notlar/hesaplar-2026.md`) ve cihazın adresi (`admin 192.168.1.100`) metin kalır.

Tablo satırında bir hücre yalnız etiketten, sağındaki hücre yalnız tek parçalı bir değerden oluşuyorsa değer maskelenir (`| api_key | ... |`). Değer en az sekiz karakter olmalı ve harfle rakamı birlikte taşımalı ya da 16 veya daha çok küçük harften oluşmalıdır. Açıklama hücreleri (`| token | description |`, `| password | gerekli |`), ayırıcı satır, tür, model, algoritma ve tarih yazan hücreler (`varchar(255)`, `sha256-hmac`), adresler ve yollar metin kalır. Sözcük ve sayıların tire ya da noktayla birleştiği bir parola (`mavi-kapi-2026`), boşluklu bir hücre ve etiketi sütun başlığında duran bir değer tabloda tanınmaz.

Türkçe `şifre` ve `parola` etiketleri iyelik ekleriyle de tanınır: `Wi-Fi şifresi:`, `Geçici şifreniz:`, `Parolam:`, `şifremiz:` ve Türkçe harfsiz `sifreniz:` gibi. Çoğul bir başlık (`Şifreler:`) bir liste açtığı için etiket sayılmaz. Harfi ve işareti ayrı karakterlerle yazılmış Türkçe metin (ayrışık Unicode, NFD; macOS dosya adları ve bazı kopyalanan metinler) birleşik yazımı gibi okunur: etiketler aynı biçimde tanınır, `secret-patterns.txt` değerleri iki yazımda da eşleşir ve maskelenmeyen metin yazıldığı gibi kalır.

Bu sürümle gelen kurtarma kelimeleri kuralı bir cüzdanın kurtarma kelimelerini (BIP39 İngilizce listesindeki 2048 sözcükten art arda 12 ile 24 tanesi) bulur ve maskeler. Sözcük küçük harf, büyük harf ya da baş harfi büyük yazılabilir (telefon klavyesi satır başını büyütür). Sözcükler her türlü boşluk, virgül, noktalı virgül, nokta, eğik çizgi, tablo çizgisi, tırnak, parantez, tire, satır sonu, numara (`1.`, `1:`, sözcükten boşluk ya da noktayla ayrılmış `¹` ve `①`) ya da madde işaretiyle ayrılabilir; sözcüğe bitişik yazılmış bir numara (`①abandon`) sözcüğü listeden çıkarır ve böyle bir dizi bulunmaz; numaralı liste, Markdown tablosu, JSON dizisi, numaralı bir JSON nesnesi (`"1": "..."`) ve satırları `>` ile başlayan bir alıntı ya da Obsidian callout'u da okunur. Görünmeyen karakterler, Markdown kaçışları ve sayısal karakter başvuruları (`&#49;`) öteki sır kurallarında olduğu gibi önce okurun gördüğü metne çevrilir; sözcüklerin, numaraların ve etiketlerin hepsi bu metinden okunur. Listede olmayan bir sözcük ya da `=`, `_`, satır içindeki `<` ve `>`, numaradan sonra gelmeyen `:` gibi bir kod işareti diziyi böler; nokta, tire, parantez ve dikey çizgi bölmez, bu yüzden yalnız listedeki sözcüklerden oluşan bir kod satırı da maskelenebilir. En az 12 liste sözcüğünden oluşan bir dizi şu durumlarda maskelenir:

- **Etiketli ifade.** Dizinin hemen önünde (80 karakter içinde) ya da başında `seed`, `mnemonic`, `recovery`, `kurtarma`, `cüzdan`, `wallet`, `metamask`, `trezor`, `secret phrase`, `backup words` ya da `passphrase` gibi bir etiket varsa, ya da dizi bu adı taşıyan bir anahtarın altındaysa (`seed: [...]`, `GPG_PASSPHRASE`), dizi doğrulamaya bakılmadan bütün olarak maskelenir. Eksik yazılmış bir ifade ya da başka bir doğrulama kullanan bir cüzdanın kelimeleri de böyle yakalanır. Türkçe `gizli anahtar` ve `özel anahtar` bu anlamda etiket sayılmaz: `Özel anahtar kelimeler:` bir anahtar kelime listesidir.
- **Doğrulamadan geçen ifade.** Etiket olmasa da 12, 15, 18, 21 ya da 24 sözcüklük bir pencere BIP39 sağlama toplamından, ya da 12 veya 13 sözcüklük bir pencere Electrum sürüm önekinden geçerse bir ifadedir. Her pencere, dizinin neresinde başlarsa başlasın ayrı ayrı denetlenir; bu yüzden ifadenin önünde ve arkasında kaç liste sözcüğü olursa olsun ifade bulunur (`keep this safe <sözcükler> now`, bir etiket listesinin hemen yanı). Yalnız doğrulamadan geçen pencere maskelenir; aynı değerdeki öteki metin ve istekteki öteki değerler kalır.
- **Numaralı liste, kart ve tablo.** Doğrulama sözcükleri cüzdanın yazdığı sırayla okumayı gerektirir; numaralı bir liste ya da kart bu sırayı korumayabilir (iki sütunlu bir yedek kartın satır satır yazılması, metin gibi sıralanmış numaralar: `1, 10, 11, 2, ...`). Bu yüzden sözcüklerin arasında bir numara (sözcükten önce ya da sonra, `1.`, `(1)`, `#1`, `[1]`, `¹`, `①` gibi; rakam herhangi bir biçimde yazılabilir), tablo çizgisi ya da aynı satırdaki iki sözcük arasında bir sütun aralığı (sekme ya da en az iki boşluk; satır başı girintisi sayılmaz) bulunan dizi, doğrulamaya ve numaraların kendisine bakılmadan bütün olarak maskelenir.
- **İstekteki nesneler ve kayıtlar.** Bir istekte (örneğin `metadata.facts` içinde) isteğin bütün metin değerleri belge sırasıyla tek bir dizi olarak okunur; anahtar adları ve yalnız sayı olan değerler aradan çıkarılır. Bu yüzden her sözcüğü ayrı bir öğe ya da ayrı bir anahtar olan, ya da iki yarım listeye bölünmüş bir ifade de bulunur ve bir pencere bir değerden ötekine geçebilir. Bir nesnenin ya da kayıt listesinin sırası yoktur: dizi, rakam taşıyan bir anahtarın (`"7"`, `word7`, `kelime_07`, `"¹"`) altındaki değerlerden, bir nesnenin ya da kaydın tek sözcüklük değerlerinden ya da bir satırın (liste içindeki liste) tek sözcüklük hücrelerinden en az 12 liste sözcüğü taşıyorsa bütün olarak maskelenir. Dizinin ilk ve son değeri arasında, metindeki satır numarası gibi, bir sayı değeri, yalnız sayı olan bir değer ya da rakam taşıyan bir anahtar duruyorsa da bütün olarak maskelenir (`{"row": 7, "words": "..."}` kayıtları, `{"7": {"words": [...]}}`, `["1", "shift", "7", ...]`).

Kurtarma kelimeleri kuralının bilinen sınırları. Şunlar maskelenmez: etiketsiz ve doğrulamadan geçmeyen bir ifade (eksik ya da yanlış yazılmış bir sözcük); başka bir dilin ya da başka bir cüzdanın sözcük listesiyle yazılmış kelimeler (eski Electrum 1.x tohumları gibi) ve 12 ya da 13 dışında uzunlukta Electrum tohumları; aynı İngilizce listeyi kullanıp kendi doğrulamasını yapan bir cüzdanın düz yazılmış etiketsiz kelimeleri (25 sözcüklük Algorand ya da 24 sözcüklük LND aezeed gibi); listede olmayan sözcüklerle araya karışmış bir ifade; numarası satır sonunda (`shift (1)` satır satır) ya da kendi satırında duran ve bu yüzden her satırda kesilen bir liste; ayrı isteklere bölünmüş bir ifade. Numarasız bir kart da doğrulamaya kalır ve çoğu zaman maskelenmez, çünkü satır satır okunduğunda sözcük sırası tutmaz: sütunları tek bir boşluk, ` - `, ` / `, `, `, ` • ` ya da tek bir geniş boşlukla ayrılmış bir kart, rakam taşımayan anahtarların altındaki satır dizileri ya da satır metinleri (`{"a": ["shift", "tobacco"], ...}`, Roma rakamıyla ya da sözcükle yazılmış numaralar), düz bir satır metinleri dizisi; sözcükleri alfabetik sıralanmış ya da karıştırılmış bir ifade de öyle.

Sıradan listeler ne sıklıkla maskelenir. Bu listedeki sıradan İngilizce sözcüklerden oluşan numarasız bir etiket, alışveriş ya da durum listesi (tek satır, virgüllü liste, madde işaretli satırlar ya da bir istekteki dizi) çoğunlukla metin kalır; ama bir penceresi doğrulamadan şans eseri geçebilir ve o zaman o pencere maskelenir. Liste uzadıkça denetlenen pencere sayısı arttığı için oran da artar: 1.000 rastgele etiket listesinde ölçülen oran 12 sözcükte yaklaşık %5 ile %7, 16 sözcükte %37, 20 sözcükte %60, 24 sözcükte %77 ve 40 sözcükte %97'dir. En az 12 liste sözcüğü taşıyan numaralı bir liste, kart ya da tablo ve tek sözcüklük en az 12 değeri olan bir nesne ya da kayıt listesi (12 anahtarlı bir durum nesnesi `{"status": "open", ...}` gibi) ise her zaman (%100) maskelenir; tek sözcüklük değeri 12'den az olan bir nesne yanındaki dizilerle birlikte numarasız liste gibi denetlenir. Bir istekte iki sözcük dizisinin arasında bir sayı alanı ya da rakamlı bir anahtar varsa (`{"tags": [...], "count": 3, "labels": [...]}`) bunlar da birlikte 12 liste sözcüğüne ulaştığında her zaman maskelenir; dizinin önündeki ya da arkasındaki bir sayı (`{"year": 2024, "tags": [...]}`) bunu değiştirmez. Metinde 12 liste sözcüğünden oluşan bir cümlenin içindeki bir rakam ya da iki cümle arasındaki çift boşluk da numara ya da sütun sayılır. Gerçek bir ifadenin yanındaki birkaç liste sözcüğü de şans eseri geçen bir pencereyle birlikte maskelenebilir. Bir ifadenin gözden kaçmasındansa bir listenin fazladan maskelenmesi daha az zararlı olduğu için kural bu yönde seçildi.

Süzgeç, tırnaklı bir başlık, URL veya istek gövdesindeki sır maskelenmeden önce de özgün `curl` komutunda kimlik bilgisi arar. Bu erken tarama, aynı satırdaki ilk `-u` veya `--user` seçeneği öncesinde en çok 24 argümanı ve tırnaklı argüman başına en çok 512 karakteri kapsar.

Not ve görev metinlerinde ve receipt özetinde, tek başına bir satırdaki `Şifre: değiştirilmedi.` ve `Parola: yenilenecek.` gibi durum bildirimleri korunur. Etiketten sonra iki nokta ve bir boşluk gelmeli. Ardından küçük harfle yazılmış tek bir durum sözcüğü ve satır sonunda nokta olmalı. Durum sözcüğü `değiş`, `değiştiril`, `yenilen`, `sıfırlan`, `güncellen`, `doğrulan`, `belirlen`, `ertelen` veya `unutul` köküyle başlayan çekimli bir fiil (`değişti`, `güncellendi`, `sıfırlanacak`, `değiştirilmemiştir` gibi) ya da `yok` veya `unchanged` olur. `parola: zorbalikxq.` gibi başka her sözcük maskelenir. Aynı satır gerçekten bu biçimde bir parola içeriyorsa süzgeç bunu ayırt edemez. Böyle bir değeri nota yapıştırmadan önce `[REDACTED]` ile değiştir. Bir durum bildirimi yanlışlıkla maskelendiyse özgün kaynaktan “Şifre değiştirilmedi.” gibi bir cümleyle yeniden yazabilirsin.

Ek sabit sır değerleri vault dışındaki runtime klasöründe `secret-patterns.txt` dosyasına, satır başına bir değer olarak yazılabilir. Dosya regex çalıştırmaz; yorum satırları `#` ile başlar. Eşleşen metinler veya değerler sağlık kaydına yazılmaz, yalnız toplam eşleşme sayısı `doctor` sonucunda gösterilir. Bu önlem kazara kalıcı yazımı azaltır; tam bir DLP veya önceden yazılmış notları temizleme aracı değildir.

Süre en son otomatik başlatmaya göre yerel SQLite kaydıyla, istemciler arasında atomik olarak sınırlandırılır. Bir sonraki olay gelmedikçe kontrol çalışmaz. Yeni oturumda daima taze kontrol; kaydedilmiş worker hatasında yeniden deneme. Kayıt yazılamıyorsa (başka istemci kilidi tutuyor, kadans dosyası salt okunur ya da disk dolu) o turun otomatik kontrolü atlanır: hook hata üretmez, tur bağlamı önceki indeksten gelir ve uyarı sebebi söyler — aralık atlamasında "aralık tercihin" satırı, yazma reddinde kaydın yazılamadığını belirten ve `doctor`a yönlendiren satır. Yalnız kilit ve yazma reddi atlanır; bozuk kadans tablosu gibi gerçek hatalar görünür kalır. Runtime klasörünün bütünü yazılamıyorsa hook bu noktaya gelmeden olay kuyruğuna yazmayı dener; o durum ayrı bir hook davranışıdır ve bu kural onu kapsamaz. Bu düşük seviyeli kontrol model çağırmaz. Otomatik bağlam kapalı olsa bile açık not/görev/receipt ve context komutları çalışır. Kapatmadan önce başlatılmış bir işlem tamamlanabilir; önceden bekleyen metadata saklanır. Açık `--drain-queue` bakım komutu bu kuyruğu işler.

Aralığa takılmış bir kontrolde turn bağlamı istenirse eski kayıtları güncel diye sunmak yerine kısa tazeleme uyarısı verilir. Ekonomik modda sonraki mesajlarda tekrar bağlam eklenmez; beyin skill'i bilgi gerektiğinde kaynakları doğrudan tazeler.

Özel V2 cron/LaunchAgent/Task Scheduler işleri veya kullanıcının ayrı kurduğu 15 dakikalık ücretli ajan otomasyonları bu tercihlerle kapatılmaz. Önce ilgili işi tespit edip ayrı yönetmek gerekir. V3 kendiliğinden Luna/Sonnet çalıştırmaz.

## Projeyi tanıyan oturum başı

`python3 beyin.py preferences --project-context on` komutu, [global köprünün](GLOBAL-BRIDGE.md) vault dışındaki bir projede açılan oturumun başına o projeye ait kısa bir blok eklemesini sağlar. Varsayılan kapalıdır; kapalıyken köprünün çıktısı değişmez. Vault içindeki oturumlar etkilenmez. Açıldığında:

- Aynı `project_id`'ye (klasör yolunun hash'i) bağlı en yeni receipt özeti tek satır olarak eklenir, en fazla 600 karakter. Receipt'in kaynak dosyası silinmişse ya da receipt veya `refs` içindeki bir kaynak `private` ya da güvenilmez ise o receipt atlanır ve bir öncekine bakılır.
- O projenin tarihi gelmiş görevleri (`due_at` yerel tarihe göre bugün ya da geçmiş, durum `active`, `waiting`, `inbox` ya da Türkçe `aktif`, `açık`, `bekliyor`, `beklemede`) başlık ve sonraki adımla listelenir. Görevde açık `project_id` varsa yalnız aynı kanonik klasör kimliği eşleşir; farklı veya geçersiz kimlikte ada geri düşülmez. Bu alan yoksa eski davranış korunur: `project` alanı klasör adıyla (büyük/küçük harf duyarsız) eşleşir ve aynı adlı iki klasör aynı görevleri görür. CLI/web, görünen addan klasör kimliği üretmez. Bu kısmi koruma eski sürüme dönüldüğünde yoktur; kimlik ayrımı gerektiren kullanımda geri dönüş öncesi `--project-context off` kullanın.
- Görevler normal bağlamla aynı kapılardan geçer: `private` ve güvenilmez kayıt, supersede edilmiş görev ve indekslendikten sonra değişmiş kaynak girmez.
- Başka projelerin ya da projesiz görevlerin başlığı verilmez, yalnız sayı yazılır: `(bu proje disinda N tarihi gelmis gorev)`.
- Blok köprünün `--context-chars` bütçesinden geriye kalanla ve en fazla 1.200 karakterle sınırlıdır. Görev varsa receipt özeti bu alanın yarısını aşmaz. Satırlar bütün olarak eklenir; sığmayan görevler `(+N gorev sigmadi)` ile sayılır.
- Blok salt okunur SQLite okumasıyla kurulur; model çağrısı ve yazma yoktur. Okuma başarısız olursa yalnız bu blok düşer, köprünün başlangıç talimatı aynen verilir.
- Ayar, eski sürümler bilinmeyen tercih alanını reddettiği için `.beyin-preferences.json` içinde değil, runtime klasöründeki `project-context.json` dosyasında tutulur; makineye özeldir ve rollback güvenlidir. Kapatmak için `--project-context off`.

## Hassas klasörlerin korunması

Bir notu saklamanın üç yolu vardır:

| Koruma | Otomatik bağlamda gizli | Aramada gizli | İsteyince ajan okur | Ajan yazar |
| --- | --- | --- | --- | --- |
| Notta `visibility: private` | evet | evet | evet | evet |
| Klasör `--index-exclude-dir` listesinde | evet | evet | evet | evet, `note-create` ve `task-create` hariç |
| Klasörün adı `Özel`, `Müşteriler` gibi | evet | evet | hayır | hayır |

Son iki sütun Beyin'in `note-read` ve `note-edit` komutları içindir. Dosya erişimi verdiğin ajan, üç durumda da dosyayı kendi araçlarıyla açabilir; hiçbiri işletim sistemi ya da Git izni değildir.

### Sildiğin not indekste ne kadar kalır

Notu sildikten sonraki ilk `sync` onu aramadan ve bağlamdan çıkarır. Metni ise yerel indeksin geçmişinde (vault dışındaki `memory.sqlite3`) **en az 30 gün** durur; `state-compact` bu süreyi kısaltmaz. Süre dolunca arka plan bakımı kaydı siler, bunun için silmeden sonra başka bir notun da değişmiş olması gerekir. Dosyada iz kalmasın istiyorsan 30 günden sonra `python3 beyin.py state-compact` çalıştır.

Ajan notu `note-edit` ile değiştirdiyse önceki halleri vault'taki `.beyin-note-write/backups/` içinde kalır. Beyin bunları silmez, artık gerekmiyorsa sen silebilirsin. Kendi yedeklerin ve Git geçmişin ayrıdır.

### Hangi klasör adları aranmaz

Adında `Kasa`, `Şifre`, `Parola`, `Kimlik`, `Finans`, `Müşteri`, `Vergi`, `Fatura`, `Maaş`, `Özel`, `Gizli`, `Private`, `Secret`, `Password` ya da `Credential` sözcüğü geçen klasörler hafıza taramasına alınmaz. Alt klasörler, çoğul ve iyelik ekleri (`Şifrem`, `Müşterilerimiz`), büyük/küçük harf ve baştaki emoji ya da numara fark etmez. `Yazar Kasa` (satış cihazı), `Kasım` ve `Kasaba` hassas sayılmaz. Bu dosyalar silinmez ya da değiştirilmez; bu klasörlerdeki kaynaklara bağlı receipt özetleri de otomatik açılış bağlamına girmez. `doctor --human` üstteki klasörleri adıyla, alt klasörleri sayısıyla `Özel:` satırında gösterir. Görünür bir kayıt istiyorsan dosyayı böyle bir klasörün dışında tut.

Liste bir güncellemeyle sessizce genişletilmez, çünkü bugün aradığın notlar haber vermeden aramadan düşerdi. Onun yerine adı özel ya da finansal gibi görünen ama listeye girmeyen **üst klasörler** sana gösterilir: `vault`, `wallet`, `finance`/`financial`, `banking`, `tax`, `invoice`, `salary`/`payroll`, `passport`, `keychain`, `keys`, `passwd`, `confidential`, `sensitive`, `cüzdan`, `banka`, `pasaport`, `anahtarlar`, `hassas`, `mahrem`; danışan ve sağlık klasörleri için `patient`, `client`, `clinic`, `therapist`, `therapy`, `health`, `danışan`, `hasta`, `terapi`, `terapist`, `seans`, `klinik`, `sağlık`. Eşleşme tam sözcükledir (`Personal-Finance`, `MyWallet`, `Cüzdanım`); `Key Ideas`, `Memory Bank`, `Anahtar Kelimeler`, `Personal`, `Aile` ve `Günlük` **gösterilmez**, onları kendin düşün.

Bu klasörler `install_v3.py --plan` çıktısında `index_scope.review`, `doctor` çıktısında `Gizlilik (bilgi)` satırı ve `index_exclusions.sensitive_review` alanında (indeksli not sayısıyla) görünür; yanlarında kabuğa göre tırnaklanmış, olduğu gibi yapıştırılabilir `--index-exclude-dir=AD` komutu yazar. Plan, zaten atlanan üst klasörleri `index_scope.skipped` altında sayar. Bu çıktı kendi klasör adlarını taşır; herkese açık bir yere yapıştırmadan önce bak. Karar senindir; komutun ayrıntısı aşağıda, "İndeks dışı klasör adları (`index.json`)" bölümünde.

## Opt-in hijyen sinyalleri

Üç sinyal vardır ve üçü de varsayılan olarak kapalıdır; açılmadıkça hook çıktısı ve `doctor` raporu değişmez:

```bash
python3 beyin.py preferences --word-cap-warning on --max-words 800
python3 beyin.py preferences --folder-questions on
python3 beyin.py preferences --promotion on
```

- `--word-cap-warning`: Claude, Codex, Pi veya Antigravity bir notu yazdıktan sonra (PostToolUse) not tavanı aşıyorsa tek satırlık bir bölme sinyali verir (Antigravity'de PostToolUse `{}` döndüğünden uyarı aynı oturumun bir sonraki `PreInvocation` adımında bir kez iletilir). Bu bir sinyaldir, dosya bölünmez ya da taşınmaz. Companion dışındaki devir dosyalarında (`Threads.md`, `Last-Session.md`, örneğin proje klasöründeki `Threads.md`) sinyal bölmeyi değil, kapanan bölümleri aynı klasörün `Arsiv/` alt klasörüne taşımayı önerir (#707). Tavan `--max-words` ile 10 ile 100000 arasında ayarlanır (varsayılan 500). `status` ya da `durum` alanı notu arşivlenmiş, yerini başkasına bırakmış veya kapanmış gösteriyorsa (`archived`, `arşiv`, `superseded`, `done`, `bitti`, `tamamlandı` gibi) not ölçülmez. Codex'in `apply_patch` düzenlemeleri de ölçülür. OpenCode, OMP ve Hermes'te bu sinyal gösterilmez.
- `--folder-questions`: oturum başında 14 günden uzun süredir sessiz üst klasörler için en fazla üç soru ekler. Yalnız klasörün kendisine ve doğrudan içeriğine bakılır, vault taranmaz. Aynı klasör, yeniden hareketlenene kadar bir kez sorulur.
- `--promotion`: düzenlenen notların vault içi yollarını runtime klasöründeki `touch-log.tsv` dosyasına yazar; `doctor` bunlardan sıcak ve soğuk klasör raporu çıkarır. Taşıma kararı her zaman senindir.

Companion klasörü, kasa sınıfı adlar (`Kasa`, `Şifreler`, `Müşteriler`, `Özel`, `Private` gibi, emoji ya da numara önekli yazımlar dahil), arşiv, şablon ve kod klasörleri bu sinyallerin hepsinden muaftır. Ayarlar, eski sürümler bilinmeyen tercih alanını reddettiği için `.beyin-preferences.json` içinde değil, runtime klasöründeki `hygiene.json` dosyasında tutulur; makineye özeldir, profil değişimi onlara dokunmaz ve rollback güvenlidir. Kapatmak için aynı seçeneği `off` ile ver.


Kelime tavanı ve gelen kutusu raporu, UTF-8 BOM ile başlayan Markdown notlarının frontmatter bilgilerini de okur.

### Gelen kutusu raporu

```bash
python3 beyin.py preferences --inbox-report on --inbox-max-items 10 --inbox-max-days 7
```

Varsayılan kapalıdır. Açıkken `doctor`, adında `inbox` sözcüğü ya da `gelen kutusu` ifadesi geçen üst klasörlerdeki (`📥 000-Inbox`, `00_INBOX`, `Gelen Kutusu`) Markdown notlarını sayar ve en eski notun yaşını gösterir (`inbox` alanı). Yaş notun frontmatter `created` tarihinden alınır; tarih yoksa ya da gerçek bir tarih değilse dosya değişiklik zamanına düşer (klon ve eşitleme istemcileri bu zamanı sıfırlayabilir). Gelen kutun başka bir adla duruyorsa üst klasör adını kendin ver; liste ad tanımanın yerine geçer, büyük/küçük harf ve Unicode yazımı fark etmez:

```bash
python3 beyin.py preferences --inbox-folder "Yakalama" --inbox-folder "📥 Notlar"
python3 beyin.py preferences --inbox-folder=
```

Boş ad listeyi boşaltır, ad tanımaya döner. Listede olup vault'ta bulunmayan klasör `error: not_found` ile gösterilir. Not sayısı `--inbox-max-items` değerine ya da en eski not `--inbox-max-days` gününe ulaşan klasör `attention` ile işaretlenir; bu yalnız bir sinyaldir, `doctor` durumunu değiştirmez. Hiçbir not taşınmaz, sınıflandırılmaz ve ajan başlatılmaz; işleme kararı senindir. Okunamayan klasör boş sayılmaz, `error` ile listelenir. Companion ve kasa sınıfı klasörler muaftır, nokta klasörler ve sembolik bağlar sayılmaz. Eski sürümler bilinmeyen `hygiene.json` anahtarını reddettiği için ayar runtime klasöründe ayrı bir `inbox-report.json` dosyasında tutulur; rollback diğer hijyen sinyallerini kapatmaz. Kapatmak için `--inbox-report off`.

## Zamanlanmış sağlık denetimi ve bildirim

Otomatik kontroller bir istemci olayıyla çalışır; hiçbir istemci açılmazsa `doctor`'un gördüğü sorun (sync çakışması, bayat hook yolu, skill/talimat çakışması, görev ve geçerlilik sorunları) bir sonraki oturuma kadar görünmez (#267). `beyin.py scheduled-check` bunu senin kurduğun işletim sistemi zamanlayıcısıyla kapatır: önce `sync`, sonra `doctor` çalıştırır ve sonucu runtime klasöründeki `scheduled-check.json` dosyasına yazar. `doctor` son koşuyu `scheduled_check` alanında yaşıyla gösterir (hiç kurulmadıysa `never_run`); bu alan `doctor` durumunu değiştirmez. Son koşu dikkat gerektiren bir sonuç bulduysa ya da tamamlanamadıysa `doctor --human` özet satırı bunu bir madde sayar, bulunan türleri yazar, ayrıntı için `beyin.py sync`, düzelttikten sonra kaydı yenilemek için `beyin.py scheduled-check` önerir. Zamanlanmış koşunun `sync` sonucu etkileşimli `doctor`da yeniden hesaplanmaz; adını verdiği öbür türler (hook, skill/talimat, yönetilen dosya farkı, bozuk dosya, görev, geçerlilik) o an da sayılıyorsa ikinci kez sayılmaz. Komut model çağırmaz, servis kurmaz, hiçbir şeyi onarmaz; Beyin zamanlayıcı kurmaz.

Çıkış kodu: `0` sağlıklı, `4` dikkat gerekiyor, `1` denetimin kendisi tamamlanamadı, `3` başka bir denetim hâlâ çalışıyor. `2` argparse'ın kullanım hatasıdır (yanlış yazılmış komut, eski sürümde olmayan seçenek); "dikkat" anlamına gelmez. Kilit işletim sisteminin dosya kilididir: çöken bir koşunun kilidi onunla birlikte bırakılır, beklenecek bayat kilit yoktur.

Sonuç dikkat gerektirdiğinde satır runtime klasöründeki `scheduled-notice.json` dosyasına yazılır ve bir sonraki ajan oturumunun açılışında tek satır olarak bir kez söylenir. Bu kanal her zaman çalışır; `--notify` olsun olmasın.

`--notify` eklersen (varsayılan kapalı) aynı anlarda işletim sistemi bildirimi de gösterilir. Ek bağımlılık yoktur: Windows'ta Windows PowerShell 5.1 toast (`pwsh` 7'de bu türler yok), macOS'ta `osascript`, Linux'ta `notify-send` (yoksa bildirim sessizce atlanır, oturum açılışındaki satır yine çıkar). Bildirimin gerçekten görüldüğü bilinemez (`osascript` Odak modunda da başarı döner, Windows toast'ı sessizce düşebilir); bu yüzden bildirim ek kanaldır, oturum satırının yerini tutmaz.

- Yalnız durum değişince: sağlıklıdan dikkate geçişte bir kez, düzelince bir kez (`Beyin: sorunlar giderildi, kasa saglikli.`). Bir sorun açıkken daha önce söylenmemiş türde bir sorun eklenirse bu da bir kez söylenir; var olan türün sayısının artması yeni sayılmaz. Sorun sürdükçe her gece tekrar etmez; yedi günde bir hatırlatır. Denetimin kendisi tamamlanamazsa bildirim değişmez, `doctor` `error` gösterir.
- Yönetilen dosyalarda fark varsa `issues.managed_files` etkilenen dosya sayısını verir. Bildirimde ve oturum açılışında yalnızca tür ve sayı görünür. Dosyaları görmek için `beyin.py doctor` çalıştırın.
- `doctor`'un bozuk bulduğu ayar ve durum dosyaları `issues.damaged_files` alanında sayılır. Bozuk yerel indeks (`memory.sqlite3`) `sync`'i durdurur ama denetimi durdurmaz: `doctor` yine çalışır, sonuç dikkat gerektirir sayılır ve söylenir. Dosyanın adı ve onarım adımı `beyin.py doctor` çıktısındadır.
- Metin sabit kalıplardan ve sayılardan oluşur; not adı, yol ya da proje adı yazmaz: `Beyin: sync cakismasi (2), hook uyarisi (1) - ayrinti: beyin.py doctor`. Metin bildirim aracına kabuk üzerinden değil argüman olarak geçer; her alt süreçte zaman aşımı vardır.
- Oturum satırını ilk açılan oturum bir kez söyler; sorun düzelirse söylenmemiş satır geri alınır.
- Koşu, `Threads.md` içindeki açık konuları da `beyin.py triage` ile aynı kurala göre sayar (#1401): toplam, en az 14 gündür yeni tarih almayan ve hiç tarihi okunamayan konu sayısı. Sayılar kayıtta `threads` alanındadır; `doctor` bunları bilgi olarak gösterir. En az bir konu 14 gündür yeni tarih almadıysa bir sonraki oturum bunu haftada en çok bir kez, yalnız sayıyla söyler: `Beyin: 2 acik konuda en az 14 gundur yeni tarih yok (toplam 4, tarihsiz 1) - ayrinti: beyin.py triage`. Bu bir hatırlatmadır: durumu ve çıkış kodunu değiştirmez, işletim sistemi bildirimi göndermez, konu kapatmaz. Dosya okunamıyorsa, özelse ya da companion kapalıysa sıfır yazılmaz, yalnız neden sayılamadığı yazılır.
- Bütün durum (son koşu, son söyleme zamanı, bekleyen satır) makineye özel runtime klasöründe ayrı dosyalardadır, vault'a ve `.beyin-preferences.json`'a yazılmaz; rollback bu yüzden bozulmaz ve her makine kendi sağlığını kendisi bildirir. `doctor` bu dosyalardan yalnız bildiği alanları okur, hiçbirine yazmaz; oturum açılışı yalnız küçük satır dosyasını okur, vault taraması yapmaz.

Bildirim yalnız kullanıcı oturumunda çalışan bir zamanlayıcıdan ekrana gelir. Aşağıdaki örnekler bu yüzden kullanıcı oturumunda çalışır; yolları kendi vault'unla değiştir.

**Windows** (Görev Zamanlayıcı, "yalnız kullanıcı oturum açıkken çalıştır": `/RU` verilmeyen görev böyle kurulur; "oturum açık olsun olmasın" seçilirse toast ekrana gelmez). PowerShell'de `--%` satırın geri kalanını `schtasks`'a olduğu gibi geçirir; o olmadan Windows PowerShell 5.1 `/TR` içindeki `\"` kaçışlarını bozar ve vault yolu `/TR` değerinden kopar. `cmd.exe`'de `--%` yazılmaz:

```powershell
schtasks --% /Create /TN "Beyin saglik" /SC DAILY /ST 20:00 /TR "py -3 \"C:\Users\SEN\Beynim\beyin.py\" scheduled-check --notify"
```

**macOS** (LaunchAgent). `/usr/bin/python3` macOS'ta 3.9'dur; Beyin 3.11 ve üstünü ister. `python3 --version` ile 3.11+ olan yolu bul (Homebrew: `/opt/homebrew/bin/python3`, python.org: `/Library/Frameworks/Python.framework/Versions/3.13/bin/python3`). Vault iCloud Drive, Belgeler ya da Masaüstü altındaysa macOS bu klasörleri arka plan işlemlerine kapatır; Sistem Ayarları › Gizlilik ve Güvenlik › Tam Disk Erişimi'ne bu `python3`'ü ekle. Bildirim `osascript` üzerinden geldiği için Bildirim Merkezi'nde "Betik Düzenleyici" (Script Editor) adıyla görünür; ilk bildirimde izin isteyebilir. `~/Library/LaunchAgents/com.avenox.beyin-saglik.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.avenox.beyin-saglik</string>
  <key>ProgramArguments</key><array>
    <string>/opt/homebrew/bin/python3</string>
    <string>/Users/sen/Beynim/beyin.py</string>
    <string>scheduled-check</string><string>--notify</string>
  </array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>20</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>/Users/sen/Library/Logs/beyin-saglik.log</string>
  <key>StandardErrorPath</key><string>/Users/sen/Library/Logs/beyin-saglik.log</string>
</dict></plist>
```

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.avenox.beyin-saglik.plist
```

**Linux** (systemd user timer; çıktı `journalctl --user -u beyin-saglik` ile okunur). Beyin Python 3.11 ve üstünü ister; dağıtımın `/usr/bin/python3`'ü daha eski olabilir. `/usr/bin/python3 --version` ile bak, eskiyse `ExecStart`'a 3.11+ olan yolu yaz (ör. `command -v python3.11` çıktısı). `~/.config/systemd/user/beyin-saglik.service`:

```ini
[Unit]
Description=Beyin saglik denetimi

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /home/sen/Beynim/beyin.py scheduled-check --notify
SuccessExitStatus=4
```

`~/.config/systemd/user/beyin-saglik.timer`:

```ini
[Timer]
OnCalendar=*-*-* 20:00
Persistent=true

[Install]
WantedBy=timers.target
```

```sh
systemctl --user enable --now beyin-saglik.timer
```

Düz `cron` kullanıcı oturumu dışında çalışır; bildirim ekrana gelmez ama kayıt ve oturum açılışındaki satır yine çalışır. Çıktıyı `/dev/null`'a atma, bir günlük dosyasına yönlendir (`>> ~/beyin-saglik.log 2>&1`); macOS'ta cron için de Tam Disk Erişimi gerekir.

Kaldırmak için zamanlayıcı görevini sil; Beyin tarafında kapatılacak bir ayar yoktur.

Nerede nasıl doğrulandı:

| Platform | Gerçek masaüstünde | Yalnız testle |
|---|---|---|
| Windows 11 (PowerShell 5.1) | Görev Zamanlayıcı'dan `scheduled-check --notify`: bildirim Bildirim Merkezi'ne düştü, ama tam ekran video açıkken ekrana açılır pencere olarak gelmedi (Windows bu sırada bildirimleri yalnız merkezde tutar; komut yine 0 döndü). Oturum açılışında satır bir kez söylendi | Kilit çakışması, durum geçişleri, argüman literal'i (gerçek `powershell.exe` ile) |
| macOS | Denenmedi | `osascript` argv biçimi, sahte bildirim aracıyla |
| Linux | Denenmedi | `notify-send` argv biçimi ve yokken atlanması |

## Paralel oturum bildirimi

Aynı vault'ta birden çok oturum açıkken ajanlar ortak git index'ine, ortak geçici dosyalara ya da aynı nota dokunabilir. Kart tarafı companion protokolüyle çözülü; bu bildirim kartın dışında kalan ortak şeyler içindir (#170). Varsayılan kapalıdır:

```bash
python3 beyin.py preferences --parallel-sessions on
```

- Açıkken her gerçek kullanıcı isteminde (UserPromptSubmit; ilk istemi SessionStart olarak gönderen Hermes, OpenCode ve Antigravity'de SessionStart) oturum kendi işaretini yazar. Son 45 dakikada etkin olan ve bu oturumda henüz duyurulmamış başka oturum varsa bağlamın başına tek satır eklenir: `[Paralel oturum] Bu vault'ta 2 oturum daha acik: #3f9a1c2b (3 dk once), #e5f6a7b8 (14 dk once). Ayni dosyaya dokunmadan once diskten yeniden oku; commit oncesi git status.`
- Kimlik, o oturumun `Receipt session=` değerinin ilk 8 karakteridir; öbür oturumun Last-Session kartı başlığından bulunur. Satırda en fazla iki oturum adıyla yazılır, fazlası sayılır. Aynı oturum bir oturumda bir kez duyurulur; sonradan açılan bir oturum bir sonraki istemde bir kez söylenir. Alt ajan bildirimleri gibi sentetik turlar ne işaret yazar ne satır alır.
- İşaret runtime klasöründe `session-markers/<sha256(harness + "\0" + session_id)>.json` dosyasıdır ve yalnız `schema, harness, session, first_at, last_at, announced` taşır: istem metni ve çalışma klasörü yazılmaz. Runtime klasörü vault başına ve makineye özel olduğundan başka vault'taki ya da başka makinedeki oturumlar sayılmaz.
- SessionEnd kendi işaretini siler (`/clear` sonrası hayalet oturum kalmaz). Her yazımda 24 saatten eski işaretler silinir ve en fazla 128 işaret tutulur. Okunamayan işaret yok sayılır; işaret hatası hook'u düşürmez, yalnız satır düşer.
- Ayar, eski sürümler bilinmeyen tercih alanını reddettiği için `.beyin-preferences.json` içinde değil, runtime klasöründeki `parallel-sessions.json` dosyasında tutulur; rollback güvenlidir. Kapalıyken hook çıktısı değişmez ve işaret yazılmaz. `doctor` açıkken etkin işaret sayısını salt okunur olarak yazar. Kapatmak için `--parallel-sessions off`.

## Oturum içi bağlam tekrarını önleme (`--context-dedupe`)

`context_mode: turn` açıkken kanca her kullanıcı isteminde leksikal arama yapar. Uzun ve odaklı oturumlarda aynı notların her mesajda tekrar tekrar modele iletilmesi bağlam penceresini gereksiz yere doldurur (#363). Oturum içi tekrar önleme (de-duplication) etkinleştirildiğinde:

```bash
python3 beyin.py preferences --context-dedupe on
```

- Kanca, bu oturumda daha önce teslim ettiği kayıtları (`id`, `source_sha256` ve metin penceresi) runtime klasöründe `session-delivery/<sha256(harness + "\0" + session_id)>.json` dosyasında tutar. Oturum kimliğinin kendisi yazılmaz.
- Mesaj bağlamı pasaj tabanlıdır: uzun bir notun başka bir bölümü (aynı `id`, farklı pencere) yeni sayılır ve teslim edilir; aynı pencere kısaltılmış olsa da tekrar sayılır. Tamamı verilmiş notun hiçbir bölümü, not değişmedikçe ya da sohbet sıkıştırılmadıkça yeniden verilmez; sıkıştırmayı bildirmeyen Hermes ve Kiro'da yalnız aynı pencere tekrar sayılır. İstemcinin sınırında kesilen not verilmiş sayılmaz. Geri tutulan kayıtların bütçesi yeni kayıtlara kalır.
- Arama sonucunda gelen not daha önce iletildiyse ve dosya diskte değişmediyse filtrelenir; mesajda yalnızca yeni ya da güncellenen notlar modele teslim edilir.
- Notların ardından eklenen son receipt bloğu da aynı defterle izlenir; defterde receipt metninin yalnız sha256 değeri tutulur. Aynı receipt oturumda bir kez verilir; yeni bir receipt yazılınca ya da receipt dosyası değişince ve sıkıştırmadan sonra yeniden verilir. Bütçeye sığmadığı için gösterilmeyen receipt teslim edilmiş sayılmaz.
- Bir istemde hiç yeni not kalmazsa kanca boş ek bağlam (`{}`) döner; gereksiz token tüketimi ve dikkat dağınıklığı önlenir. Eşleşen notların hepsi geri tutulduğu halde son receipt bu oturum için yeniyse yalnız receipt verilir. Hiç not eşleşmeyen istemde, tekrar önleme kapalıyken olduğu gibi receipt de eklenmez.
- **Sıkıştırma (Compaction):** Model bağlamı sıkıştırdığında (`PreCompact` veya Claude Code `SessionStart` olayında `source: compact`), eski notlar pencereden düştüğü için teslimat defteri otomatik sıfırlanır. Antigravity bu olayları göndermez; kayıt dosyasının son kısmında yeni bir `CHECKPOINT` adımı görülünce defter bir sonraki kullanıcı mesajında bir kez sıfırlanır.
- `SessionEnd` oturumun teslimat defterini temizler. Dosya diskte düzenlenirse `source_sha256` değiştiği için not yeni sayılır ve tekrar teslim edilir.
- Tümü tekrar sayılan bir istem süreklilik çapasını (`topic-refs`) silmez; sıkıştırmadan sonra gelen kısa bir devam mesajı konuyu kaybetmez.
- Defter oturum başına en çok 512 kayıt ve kayıt başına 8 pencere tutar (en eskisi düşer). Her yazımda 24 saatten eski defterler silinir ve en fazla 128 defter tutulur.
- Ayar, rollback güvenliği için `.beyin-preferences.json` içinde değil, runtime klasöründeki `context-dedupe.json` dosyasında tutulur (varsayılan kapalı). Kapatmak için `--context-dedupe off`.
- `context-dedupe.json` ve oturum defterleri, UTF-8 BOM ile kaydedildiğinde de okunur.

## Açık aramada bütçe paylaşımı (`--context-share`) ve aday listesi (`--list`)

`beyin.py context` varsayılan olarak (`top`) bütçenin büyük payını ilk kayda verir, sonrakiler kısa bir pasaj alır (#79, #83). Doğru not sık sık 2-5. sıraya düşüyorsa `--share balanced` bütçeyi kayıtlar arasında eşit paylaştırır (#975). İkinci komut bunu bu makinede varsayılan yapar:

```bash
python3 beyin.py context "konu" --share balanced
python3 beyin.py preferences --context-share balanced
```

- Kırpma yine eşleşen pasaja ortalanır; payını doldurmayan kısa notun artanı uzun notlara geçer, toplam bütçe aşılmaz.
- İlk kaydın skoru ikincinin en az iki katıysa ya da eşit pay kırpılan bir kayda 1.000 karakterden az bırakacaksa (dar bütçe, geniş `--limit`) arama `top` gibi paketlenir.
- Yalnız açık `context` aramasını etkiler; mesaj başı ve oturum başı hook bağlamı değişmez. `--share` komutta verilirse kayıtlı ayarı geçersiz kılar; `--jev` ile kullanılamaz.
- Ayar, rollback güvenliği için `.beyin-preferences.json` içinde değil, runtime klasöründeki `context-share.json` dosyasında tutulur (varsayılan `top`). Geri almak için `--context-share top`.

Bir konuda çok aday varsa `context "konu" --list --limit 30` tam metin yerine her kayıt için `source`, `title`, `score` ve eşleşen yere ortalanmış en çok 150 karakterlik pasaj döner (#974). `--limit` liste modunda bütçeden bağımsızdır (varsayılan 20), kesilen aday sayısı `omitted_count` alanındadır; gizlilik ve kapsam kuralları normal aramayla aynıdır. Seçilen not sonra `note-read` ya da dar bir `context` ile açılır. Liste not metni taşımadığı için `--share` ile birlikte verilemez; kayıtlı paylaşım ayarı listeyi değiştirmez.

## Stop'ta receipt hatırlatması

Kurulum, Claude ve Codex için PostToolUse hook'unu yalnız dosya düzenleyen araçlara bağlar (`Edit|Write|apply_patch|MultiEdit|NotebookEdit`). Bu olay geldiğinde hook, vault dışındaki runtime klasörüne oturum kimliğinin hash'iyle adlandırılmış küçük bir düzenleme işareti yazar; transcript okunmaz. Kabuk komutları bu olayı tetiklemez; her komutta bir hook süreci başlatmamak için Bash eşleştiriciye eklenmez. Bunun yerine Claude Code'da ve Antigravity'de, turda editör düzenlemesi yoksa Stop kancası yalnız o oturumun kendi transcript dosyasının son 2 MB'ını okur ve turun başındaki kullanıcı mesajında (Antigravity'de `USER_INPUT` ya da `CHECKPOINT` adımında) durur (#212, #949). Turdaki bir Bash, PowerShell ya da Antigravity `run_command` komutunun adını açıkça verdiği (tırnaklı yol, düz yol ya da son parçada `*.md` gibi bir glob) bir vault Markdown dosyası, en son o komut çalışırken (çağrı ile sonuç kaydı arasında; Antigravity'de komutu çağıran adım ile sonraki planlayıcı adımı arasında) değiştiyse aynı düzenleme işareti o komutun zamanıyla açılır. Göreli bir ad önce komutun kendi çalışma klasöründen (Claude Code'da kaydın `cwd` alanı, Antigravity'de `run_command`'ın `Cwd` argümanı), sonra oturumun klasöründen (Antigravity'de çalışma alanlarından) ve kasa kökünden çözülür; aynı komuttaki `cd` klasörü de denenir. Antigravity'de yalnız adım metaverisi ile `run_command`'ın komut satırı ve çalışma klasörü okunur, araç çıktısı ayrıştırılmaz. Antigravity bu argümanları JSON tırnaklı yazar ve uzun bir komutu kısaltıp sonuna `<truncated N bytes>` ekler; kısaltılmış komuttan yalnız kesilmemiş kelimeler okunur. Antigravity penceresi komutu çağıran planlayıcı adımının zamanından başlar; bu zaman modelin o adımı üretme süresini de kapsayabildiği için pencere Claude Code'unkinden geniş olabilir: komut çalışmadan hemen önce editörde değiştirilen ve komutun adını verdiği bir not da sayılabilir. Komutun yalnız okuduğu bir notu daha sonra başka bir oturumun ya da editörün değiştirmesi bu oturuma yazılmaz. Komut metni hiçbir yere yazılmaz; yalnız zaman damgası tutulur. Değişkenle verilen yol, yolunu kendisi hesaplayan betik, arka planda yazan komut, taşıma ve silme görülmez; nokta klasörleri ve sync'in yeniden yazdığı receipt görünümleri sayılmaz. Task alt ajanlarının komutları (transcript'leri ayrı dosyadadır) ve aynı turda bir kesme, sıkıştırma ya da slash komutu kaydından önceki komutlar da görülmez. Codex'te kabuk komutları okunmaz. Claude Code'un Bash aracından ya da Antigravity'nin `run_command` adımından çalışan `note-create`, `note-edit`, `task-create` ve `task-update` oturumu `CLAUDE_CODE_SESSION_ID` ya da `ANTIGRAVITY_CONVERSATION_ID` ile bilir (#938; bu değişkenlerden ve `PI_SESSION_ID`'den birden fazlası tanımlıysa sıra Claude Code, Antigravity, Pi'dir, yani Antigravity komutundan başlatılan bir Pi kabuğundaki yazım dıştaki Antigravity konuşmasına sayılır): düzenleme işaretini kendisi açar ve küçük bir bayrak bırakır; o oturumun bir sonraki Stop'u bu yazmayı yazma zamanıyla `observed: cli` işaretli `PostToolUse` metadata'sı olarak kuyruğa alır, böylece receipt kapsamı bu turu da düzenlenmiş tur sayar. Stop'ta runtime kaydında aynı istemci ve aynı `session` değeriyle, düzenlemelerden sonra yazılmış bir receipt yoksa hook oturum başına bir kez Stop'u engeller ve `python3 beyin.py receipt --harness claude --session <değer> --event-id ... --summary ... --ref ...` komutunu (Codex için `--harness codex`, Antigravity için `--harness antigravity`, Windows'ta `py -3`; JSON alternatifi `--file RECEIPT_JSON`) `Receipt session=<değer>` bilgisiyle birlikte hatırlatır. Antigravity kabuğunda `--session` verilmeyen `receipt --harness antigravity` ve `checkpoint --harness antigravity` aynı değeri `ANTIGRAVITY_CONVERSATION_ID`'den hesaplar; `feedback` de bu değişken tek oturum kimliğiyse onu kullanır. Bu değer `--session` ile ya da receipt JSON'undaki `session` alanına yazılmazsa receipt bu checkpoint'i kapatmaz. Receipt'ten sonra başka bir not düzenlenirse yeni bir receipt istenir; yalnız oturum kartı (`850-Companion`), `knowledge/` notu ya da Claude'un kendi hafızası yazıldıysa istenmez.

Stop olayı hatırlatmadan önce kuyruğa alınır. Runtime kaydı okunamazsa akış durdurulmaz. `stop_hook_active` taşıyan ikinci Stop, manuel profil (`auto_sync: false`) ve `--metadata-only` hook çağrısı hatırlatma yapmaz; tek seferlik hakkı da harcamaz. Global köprü dış proje oturumu için aynı tek seferlik hatırlatmayı kendi düzenleme gözlemi ve mutlak CLI yoluyla verir ([global köprü](GLOBAL-BRIDGE.md#kaynaklı-kayıt-ve-doğrulama)). Kullanıcı mesajında `[kaydetme]` yazarak bu oturumdaki hatırlatmayı kapatabilir; `BEYIN_V3_NO_RECEIPT_REMINDER=1` özelliği tamamen kapatır.

Kasa içinde Claude Code kullanırken `BEYIN_V3_RECEIPT_REMINDER=context` ile receipt ve öğrenme hatırlatmalarını sonraki kullanıcı mesajına taşıyabilirsin. Stop bu hatırlatma için engellenmez. Sonraki gerçek kullanıcı mesajı aynı oturumdaysa ve hatırlatmanın nedeni sürüyorsa uyarı ek bağlam olarak bir kez görünür. Oturum kapanırsa bekleyen uyarı başka bir oturuma taşınmaz. `[kaydetme]` ve `BEYIN_V3_NO_RECEIPT_REMINDER=1` önceliklidir. Global köprü bunu yalnız `--event UserPromptSubmit` ile kurulduğunda yapar ([ertelenmiş hatırlatma](GLOBAL-BRIDGE.md#ertelenmiş-hatırlatma-isteğe-bağlı)). Codex ve Pi mevcut Stop akışını kullanır.

Receipt özetinde kalıcı bir öğrenim ayrı bir satırda, satır başında beyan edilir: `Öğrenilen: <tek cümle>` (ya da `Ders:`, `Learned:`, `Kalıcı öğrenim:`). Öğrenim yoksa gerekçe aynı satırda belirtilir: `Öğrenilen: yok (rutin kontrol)`. `yok`, `hiçbiri`, `bulunmadı`, `none` gibi cevaplar ve boş etiket öğrenim beyanı sayılmaz. Dosya düzenlenen bir oturumda gerekçesiz yalın `Öğrenilen: yok` cevabı bir kez sorgulanır; boş etiket liste başlığı olabileceğinden sorgulanmaz. Cevabın sonundaki parantezli açıklama da (`Öğrenilen: yok (rutin kontrol)`) cevabı değiştirmez; parantezden sonra gelen metin ise beyan sayılır. Özette böyle bir satır yoksa, biten bir cümlenin ardından büyük harfle başlayan `Öğrenilen:` ya da `Learned:` etiketi de (`Yedek alındı. Öğrenilen: ...`) okunur; `Ders:` için kendi satırı gerekir. Metin içinde geçen `machine learning:` gibi ifadeler beyan değildir. Receipt öğrenim beyan ettiği halde oturumda `knowledge/`, `🧠 500-Knowledge/` veya `500-Knowledge/` altında bir not yazılmadıysa ya da refs içinde böyle bir not yoksa, Stop kancası oturum başına bir kez ajana öğrenimi `knowledge/concepts/` altına damıtmasını hatırlatır. `knowledge/index.md`, `knowledge/log.md`, `knowledge/v3/` ve `moc` komutunun yazdığı `MOC.md` dosyaları damıtma sayılmaz; bunlar derleyici, git veya eşitleme tarafından da değişebilir. Receipt hatırlatmasına cevap olarak yazılan receipt, `stop_hook_active` taşıyan Stop'ta değil sonraki Stop'ta kontrol edilir. Kalıcı kavram gerekmiyorsa ajanın bunu tek cümleyle belirtmesi yeterlidir; kanca ikinci kez engellemez. Henüz kalıcı nota dönüşmemiş öğrenimler `python3 beyin.py learn --session SESSION --candidate "Öğrenim" --source notes/kaynak.md --scope PROJE` ile runtime içindeki `learning-state.jsonl` defterine kaydedilebilir; `learn --list` aktif adayları listeler. `--scope` verilmezse kapsam globaldir. Session değeri hook'un verdiği değer olmalıdır. Yalın `Öğrenilen: yok` hatırlatması komutu `--source PATH` ile verir: oturumun sonraki bir receipt'i aynı kaynağı `refs` içinde listelerse aday `distilled` olur; kaynaksız kaydedilen aday receipt tarafından kapatılmaz. Bu düzenleme penceresinin başlangıcından sonra kaydedilen bir aday, hem bilgi damıtımı hatırlatmasını hem de yalın `yok` sorgusunu karşılar; eski aday sonraki pencerelerde geçerli değildir. Gerekçeli `yok` cevabında, boş etikette ve hatırlatma gerekmeyen diğer receipt'lerde klasör taranmaz. Defter yerel bir ara kayıttır; otomatik damıtma yapmaz.

`beyin.py doctor` komutu sessiz durgunluğu görünür kılmak için son bilgi damıtmasının kaç gün önce yapıldığını ve o tarihten bu yana kaç receipt kaydedildiğini yazar. İnsan çıktısı Türkçe harflerle yazılır: `Son bilgi damıtması: 3 gün önce (o tarihten beri 12 oturum kaydı)`; hiç kavram notu yoksa `Son bilgi damıtması: henüz kavram notu damıtılmadı (toplam N oturum kaydı; çalıştıkça oluşur)`; ölçüm başarısız olursa `Son bilgi damıtması: ölçülemedi (<hata>); daha sonra tekrar deneyin.` Türkçe harf basamayan bir konsolda aynı satırlar ASCII karşılığıyla görünür (`Son bilgi damitmasi: ...`). Stop hatırlatıcısıyla aynı klasörler sayılır: `knowledge/`, `🧠 500-Knowledge/` ve `500-Knowledge/` altındaki Markdown notları. Bu yüzden elle düzenlenen bir `🧠 500-Knowledge/` notu da damıtma sayılır ve sayacı sıfırlar; 3.9.0 ve öncesinde doctor yalnız `knowledge/` klasörüne bakıyordu. Frontmatter'ında `generated: true` olan notu hem doctor hem Stop hatırlatıcısı dışarıda bırakır. Tarih notun frontmatter'ındaki `updated` ya da `modified` alanından, bu alan yoksa dosya zamanından okunur; çünkü git checkout ve iCloud geri yüklemesi dosya zamanını sıfırlar. `knowledge/index.md`, `knowledge/log.md`, `knowledge/v3/` ve `MOC.md` dosyaları sayılmaz, her nottan yalnız ilk 4 KB okunur.

Yönetilen blok dışında `AGENTS.md` ya da `CLAUDE.md` içinde `knowledge/` klasörünü derleyiciye bırakan V2 ifadesi (`derleyici yönetir`, `derleyici yazar`, `elle düzenlemeyin`, `compiler-managed` gibi) kalmışsa doctor `Talimat çelişkisi: ...` satırını yazar ve durumu `needs_attention` yapar. Bu ifade ajanın knowledge notu yazmaktan kaçınmasına yol açar; satırı kaldırmak uyarıyı kapatır.

### Yeni oturuma kalan öğrenimleri gözden geçirme

`Öğrenilen:` satırı eksik veya boşsa `receipt` komutu bir sonraki kayıt için örnek verir. Bir ders beyan edilmiş ama `refs` içinde elle yazılmış bir kavram notu yoksa `learn --review` komutunu önerir. Otomatik üretilmiş notlar bu öneriyi kapatmaz. Açılışta ayrıca her Markdown kaynağının güncel içeriği dizindeki parmak iziyle doğrulanır. Otomatik üretilen notlar dizine girmediği için bunlara atıf yapan kayıt açılışta gösterilmez. Bu kayıt görünürse `learn --review` komutuyla ayrıca incelenebilir. Komut öneriyi kaydedilmiş, görünür ve en fazla sekiz kaynaklı iş kaydından çıkarır. İş kaydı geçerliliğini korur. Örnekteki `<tek cümle>` yer tutucusu, Markdown alıntısı, kod bloğu veya boş başlık ders sayılmaz. Otomatik inceleme özeti 16.384 karaktere kadar okur.

Yeni bir oturum açılırken son görünür iş kaydı, açıkça beyan edilmiş bir derse karşılık kavram notu göstermiyorsa ajan bir satırlık hatırlatma görür. Açılışta haftalık tarama yapılmaz. Aynı istemci ve oturum için gösterilen hatırlatma, bağlamın tekrarını önleyen yerel dosyada yalnızca `learning: true` olarak işaretlenir. Oturum sonu ve sıkıştırma bu işareti temizler. `BEYIN_V3_NO_RECEIPT_REMINDER=1` bu hatırlatmayı da kapatır.

1. `python3 beyin.py learn --review` ile kaynakları inceleyin. `doctor --human` yalnız sayıları gösterir.
2. Önce belirtilen iş kaydını, ardından kaydın dayandığı notları okuyun. Dersin hala geçerli olduğunu ve hangi projeyle sınırlı olduğunu doğrulayın. Etiketsiz kayıttan otomatik olarak ders çıkarılmaz.
3. Aynı kapsamda bir kavram notu varsa onu güncelleyin. Yoksa doğrulanan kalıcı dersi `knowledge/concepts/` altında kaynak bağlantısıyla yazın ve `knowledge/index.md` dosyasına ekleyin. Kullanıcı hakkındaki çıkarımlar için `observation` onayı gerekir.
4. `sync` çalıştırın. Yeni iş kaydına aynı `Öğrenilen:` satırını yazın, `refs` listesine ilk kaydın dayandığı notları ve kavram notunu ekleyin. Önceki iş kaydına dokunmayın.

Yazmaya hazır olmadığınız bir ders için `learn --candidate` ile aday oluşturabilirsiniz. Bu adım ayrı bir karardır. İnceleme komutu yalnızca okur. [İncelemenin kapsamı ve sınırları](RUNTIME.md#öğrenim-incelemesi).

## Tur başı bağlam: pasaj düzeyinde strict arama

Her mesajda hook'un eklediği bağlam (`context_mode: turn`) strict aramadan gelir. Bu arama notun tamamını tek bir kelime kümesi olarak puanlamaz; notu Markdown bloklarına böler ve her kaynaktan soruyla en iyi eşleşen bloğu, başlık yoluyla birlikte teslim eder (#83). Cevap uzun bir notun ortasındaysa notun ilk karakterleri değil cevabı taşıyan blok gelir; neredeyse her kelimeyi içeren uzun bir oturum arşivi de her soruda öne çıkamaz. Model çağrısı ve yeni bağımlılık yoktur.

- Bölme: başlıklar (kod blokları içindekiler hariç) bölüm açar, boş satırlar paragrafları ayırır, yaklaşık 900 karakteri aşan bloklar cümle sınırından 200 karakter örtüşen pencerelere bölünür. Frontmatter okunmaz; başlık, takma ad ve `facts` alanları her bloğun arama kelimelerine eklenir.
- Sorgu ayıklama: sohbet dolgusu olan Türkçe edat ve yardımcı sözcükler (`da`, `daha`, `yeni`, `çok`, `tamam`, ...) tam yüzeyleriyle, köke indirmeden önce sorgudan çıkarılır (#722 ile aynı yöntem). En az üç harfli bir addan sonra kesme işaretiyle gelen hal eki (`Mustafa'nın`) ayrı sözcük sayılmaz. Notlar değişmeden indekslenir; `yenisi`, `yeniden` gibi başka sözcükler terim olarak kalır. Bir konuyu soran cümlede (`X hakkında`, `X konusunda`, `X ile ilgili`, `notlarımda X`) soru kalıpları da çıkarılır (`hakkında`, `notlarımda`, `neler`, `biliyoruz`, `ne var`, `ne yazıyor` ...): `Telegram hakkında ne var` sorusunda konu `Telegram` olur. Böyle bir kalıp yoksa sözcükler terim olarak kalır: `klasörde neler var`, `Hakkında sayfası`, `bu hata hakkında`. Yalnız kalıptan oluşan soru (`ne var`) not getirmez.
- Strict aramada şemalı URL'den şema, `www`, uzantı, IPv4 host ve sorgu/fragment ayıklanır; yol kalır. Çıplak host yalnız `www.`, genel uzantı (com, net, org, io, dev, app, ai, info, xyz) veya `co.uk` türü ikinci düzey uzantıyla ayıklanır; sorgu/fragment yalnız bu hostu bir yol izliyorsa ayıklanır. Sayfayı adlandıran `v` ve `id` değerleri (`watch?v=...`) kalır, böylece yapıştırılan bağlantı onu saklayan notu bulur. `main.py` gibi dosya adları kalır.
- Noktalı adlar adaylar arasında sıralamayı etkiler. Pasaj aramasında `api.fxtwitter.com` gibi tam eşleşme 2 puan, `fxtwitter.com` gibi anlamlı bir parça 1 puan alır. Açık aramada bu puanlar eşleşmenin derlemdeki seyrekliğine göre ağırlıklandırılır ve bir başlık kelimesinin katkısını aşmaz. Açık arama her adayın ilk 16.384 metin karakterine ve sınırlı üst verisine bakar. Sorguda en çok 8 ad ve her adda en çok 128 karakter değerlendirilir. Sayısal sürümler ve IPv4 adresleri bu sinyali üretmez. Eşleşme tek başına yeni aday eklemez.
- Bir HTTP veya HTTPS bağlantısının dışında en az iki konu kelimesi varsa, yalnız bağlantı içinde kalan ortak terimlerin sıralamaya toplam etkisi azalır. Bağlantının alan adı tek başına bir notu başlık veya noktalı ad eşleşmesiyle öne taşımaz. Otomatik bağlamın `unmatched_terms` alanı ve isteğe bağlı kapsama eşiği bu durumda sorunun bağlantı dışındaki metnini kullanır. Sadece bağlantı gönderirseniz arama bağlantıdaki kelimeleri kullanmaya devam eder.
- Onay mesajları: yalnız onay veya devam sözcüklerinden (`evet`, `tamam, devam`, `Yes, done`) oluşan bir mesaj bağlam eklemez. Tek bir konu sözcüğü (`durum`) ya da kimlik mesajı canlı tutar.
- Kimlikler: `D-68`, `ADR-0007`, `CVE-2026-109619` gibi tireli harf-rakam kimlikleri hem tireli hem bitişik yazımıyla (`d-68`, `d68`) eşleşebilir. Örneğin `ADR-0007` sorgusu, pasajda ayrıca `ADR` sözcüğü geçse de `ADR0007` yazımını bulur. Kısa sorguda tek bir tam kimlik iki ortak kelime kuralını karşılar ve `strict_floor` eşiğini aşar; sıralama ve 5 kaynak sınırı aynen geçerlidir. İlk sayısı tek haneli adlar (`utf-8`, `gpt-4`) kimlik sayılmaz. Uzun yapıştırmalarda kimliğin bitişik yazımı da nadir terim olarak seçilebilir.
- Kabul ve sıralama: bir blok en az iki ortak kelime ister. Ağırlık mevcut göreli idf ailesiyle hesaplanır, soru kapsamasıyla (`ortak kelime / soru kelimesi`, payda en fazla 4) çarpılır ve `strict_floor` altında kalırsa blok elenir. Kabul blok frekansıyla, kabul edilen kaynakların sıralaması kaynak frekansıyla yapılır; çok bölüme ayrılmış bir not kendi kelimelerini yaygın göstermez. Uzun, sohbet havasında yazılmış bir mesaj uzunluğu yüzünden elenmez (aşağıdaki yapıştırma sınırının altında). Proje seçiliyse proje kelimeleri eşleşme sayılmaz.
- Kısa bir istekte tek ad geçtiğinde ilk arama boş kalırsa aynı indekste ikinci bir deneme yapılabilir. Örneğin `MQTT’yi kısaca açıklar mısın?` sorusunda tek konu `MQTT` olur. Bu yol 160 karakteri ve 10 sözcüğü aşmayan, yalnız tanınan Türkçe istek kalıplarıyla çevrili kısaltmaları, kodları, kesme işaretiyle ek alan özel adları ve bazı dosya adlarını kapsar. Tam ad, büyük ve küçük harfleriyle birlikte, uygun kaynaklar içinde tek bir başlıkta ve o kaynaktan gönderilecek pasajın ilk 4.096 karakterinde geçmelidir. Başlık tek başına yetmez. Birden çok konu varsa bu deneme yapılmaz. Aynı `strict_floor` eşiği, kaynak izinleri ve metin bütçesi geçerlidir.
- Uzun yapıştırma: 1500 karakteri ya da 120 strict kelimeyi aşan bir mesaj (devir notu, rapor, brif) yazılmış bir soru değil yapıştırılmış metin sayılır; her ortak kelimeyi içerdiği için eşleşme kapısını doldurur ve alakasız notlar getirir. Bu mesajda en fazla bir kaynakta veya kaynakların en fazla %25’inde geçen kelimeler değerlendirilir, vault'ta geçen en nadir 12 kelime tutulur ve bir blok bunlardan dördünü paylaşmalıdır (kalan kelime dörtten azsa hepsini). Seçilen tireli kimlik doğrudan eşleştiğinde tek başına yeterlidir. Bitişik yazım kendi kaynak sıklığıyla nadirlik sınırına tabidir ve ortak kelime sayısına bir katkı yapar. Yalnız hook'un strict yolu etkilenir; sınırlar `LONG_CHARS`, `LONG_TERMS`, `LONG_SHARE`, `LONG_KEEP`, `LONG_MIN_SHARED` sabitleridir.
- Kapılar aynıdır: görünürlük, güven, proje, tazelik ve supersede kuralları not düzeyindeki yolla aynı `_eligible()` fonksiyonundan geçer; bütçe ve citation sözleşmesi aynı `pack_context`'tir.
- Boş sonuç bir cevaptır. Not düzeyindeki eski yola yalnız gerçek bir hata olduğunda ya da indeks ilk kez kurulurken dönülür.

İndeks türetilmiş veridir ve vault dışındaki runtime klasöründe `passages.sqlite3` olarak durur (düz SQLite tabloları, 0600 izin, boyut sınırı yoktur). İstem yalnız kendi kelimelerinin satırlarını okur. Yalnız değişen kayıtlar yeniden işlenir; kelime ayırıcı değişirse indeks kendiliğinden yeniden kurulur. Bozuk ya da yarım kalmış bir dosya cevap vermez, yeniden kurulur. İlk kurulumda pasajlar yaklaşık birer saniyelik adımlarla hazırlanır. Eşitleme işçisi eksik önbelleği arka planda tamamlar ([RUNTIME.md](RUNTIME.md#pasaj-önbelleği-ve-süre-sınırı)). İndeks hazır olana kadar aynı turda doğrulanmış notlarla arama yapılır. Kancanın başlangıcından itibaren 3,8 saniyelik bütçe dolarsa arama durur. Kısmen taranmış kaynaklar gönderilmez. Yazılabilir durumda `hook-error.json` dosyasına `ContextDeadlineExceeded` kaydedilir. Elle başlatılan aramalarda bu süre sınırı yoktur. Tek bir notun işi de kendi içinde sınırlıdır: başlık, takma ad ve facts kelimeleri 256 kelime ve 2.048 karakterle, her ara başlık 160 karakterle, pasajlara bölünen metin ilk 1.000.000 karakterle sınırlıdır. 1.024 bloktan fazlası olduğunda ya da her pasaja kopyalanan başlık yolu, başlık ve üst veri kelimelerinin kapladığı yer (JSON ve UTF-8 olarak, bayt cinsinden) toplamda 2.048 bayt artı metnin UTF-8 boyunun sekiz katını aştığında kısa komşu bloklar uzunluklarına bakılarak, azar azar birleştirilir (uzun bir paragraf kendi pasajı olarak kalır). Bu pay notun boyuyla büyür; bu yüzden çok sayıda küçük not başlıklarının kopyalarıyla indeksi dolduramaz. Sıradan yazılar, toplantı kayıtları ve SSS notları bu sınırların altında kalır; uzun başlık, takma ad ve etiketlerin altında çok sayıda tek satırlık blok taşıyan bir notta iki üç komşu satır aynı pasajda gelebilir.

Kanca bağlam ekleyecekse ve bir eşitleme işçisi başlattıysa, işçiyi en fazla 1,5 saniye bekler. Bu bekleme 3,8 saniyelik bütçeye dahildir; arama başladığında sayaç sıfırlanmaz. Bekleme bütçenin son 2,5 saniyesine girmez: kanca açılışı uzadıysa işçi daha kısa beklenir, arama payı korunur. Bekleme sınırı dolarsa eşitleme arka planda sürer ve kanca varsa son tamamlanan indeksi kullanır. Otomatik eşitleme açıkken `interval_minutes` değerini artırmak sonraki kontrolleri seyrekleştirebilir ama `SessionStart` kontrolünü ertelemez.

Uyarı tekrarlanırsa `beyin.py doctor` ile kontrol et. Sorun bildirirken Beyin, işletim sistemi, Python ve istemci sürümlerini; uyarının ilk istemde mi, sonraki istemlerde mi çıktığını belirt. İstemleri, notları veya ham günlükleri paylaşma.

### Eşleşmeyen terimler ve isteğe bağlı çekimserlik (#909)

Tur başı bağlam, teslim ettiği kayıtlarda geçmeyen soru kelimelerini JSON zarfında `unmatched_terms` alanıyla bildirir (açık `context` komutundaki #768 alanının hook karşılığı). Alan yalnız en az bir kayıt teslim edildiğinde ve en az bir kelime eksik kaldığında görünür; en fazla 8 kelime, mesajdaki sırasıyla. Kaydın metni, başlığı, `facts` değerleri ve takma adlarının yanında kendi `project` alanı ve dosya adı da sayılır; klasör adları ve uzantı sayılmaz (#930). Arama dosya adını da eşleştirdiği için `project: alpha` taşıyan `projects/alpha/deploy.md` notu `alpha deploy` sorusunda bu iki kelimeyi eksik göstermez. Çekimserlik eşiği de aynı sayımı kullanır. Alan hiçbir kayda mal olmaz: hook bağlamı özellik yokmuş gibi hazırlar ve alanı yalnız kayıtların bıraktığı boş yere ekler; yer yetmezse alan düşer, kayıtlar ve kırpılmaları aynı kalır. Soru kalıpları, durak kelimeleri, zamir ve yardımcı sözcükler (`should`, `we`, `gibi`, `daha`), tek harfler, bir iki haneli sayılar ve 64 karakterden uzun kelimeler (yapıştırılmış hash, hex calldata, base64) terim sayılmaz. Tireli bir ad (`claude-mem`, `e-posta`) aramadaki gibi tek terimdir (#430): kayıt onu bitişik yazımıyla (`claudemem`) ya da bütün parçalarıyla içeriyorsa eşleşmiş sayılır. Kısa Türkçe kökler de aramadaki gibi sayılır: `boyum`, `Boy: 180 cm` diyen kayıtla eşleşmiş olur; `boyum boyun` tek kökte tek terimdir, `durum` gibi kendi başına kelimeler ve `bunu` gibi zamirler köke düşmez. Bu bir kelime eşleşmesi teşhisidir: eş anlamlı bir sözcük ya da kırpılan bir paragraf da kelimeyi eksik gösterir. Kesme işaretinden sonraki ek de ayrı kelime sayılır (`API'sinin` içindeki `sinin`), bu yüzden kısa bir soruda kapsamayı düşürebilir.

Çekimserlik eşiği varsayılan olarak kapalıdır. Açmak için hook'un ortamına `BEYIN_V3_ABSTAIN_COVERAGE` değişkenini 0 ile 1 arasında bir değerle ver (Claude Code'da `settings.json` içindeki `"env"` bloğu; başlangıç için `0.6`). Kapsama, teslim edilecek kayıtlarda geçen soru terimlerinin, en fazla 4 olan paydaya oranıdır (pasaj kabulündeki payda sınırıyla aynı; uzun, sohbet havasındaki bir mesaj uzunluğu yüzünden elenmez). Kapsama eşiğin altındaysa kayıtlar yerine kısa bir zarf gelir: `"records": []`, `"abstained": true`, eksik terimler ve `No reliable related record: ...` notu. Hiç eşleşme olmayan mesaj eskisi gibi sessiz kalır; süreklilikten gelen devam mesajı ve SessionStart eşikten etkilenmez. Değer `0`, 1'den büyük ya da sayı değilse çıktı, değişken hiç yokmuş gibi bayt bayt aynıdır. Ayar `.beyin-preferences.json`'a yazılmaz, bu yüzden eski sürüme dönüşte hiçbir şeyi bozmaz.

Bedeli ölçüldü, ama yalnız sentetik veride (`scripts/evaluate_v3.py` hook'u ve bu değişkeni kullanmaz, eşiğin kanıtı değildir): depo içindeki pasaj korpusunu (`scripts/evaluate_v3_passages.py`, 42 kısa ve 42 uzun soru) hook'un teslim yolundan geçirip eşiği uyguladığımızda 0.6'da teslim edilen doğru kaynaklardan hiçbiri düşmedi; 0.75'te kısa sorularda 39 doğru kaynaktan 3'ü düştü, uzun sorularda kayıp olmadı. Bu sonuç başka bir kasaya genellenemez. Kasanın kelime dağarcığıyla yazılmış ama cevabı olmayan sorular (korpustaki `generic` kontroller) eşikten geçer; eşik eş anlamlıları ve İngilizce çekim farklarını (`ships` ile `ship` gibi) da tanımaz. Kendi kasanda denemek için önce `0.6` ile başla, doğru bağlamın düştüğünü görürsen değeri düşür.

### `retrieval.json`

Runtime klasöründeki (konumu için bkz. QUICKSTART) isteğe bağlı `retrieval.json` örneği:

```json
{"strict_floor": 0.2, "strict_exclude": ["📦 900-Archive/", "Arsiv/Oturumlar/"], "strict_keep": ["projects/İstanbul Arşivi/Kurallar.md"]}
```

- `strict_floor`: 0 ile 2 arası sayı, varsayılan 0,20. Yükseltmek yanlış eklemeyi azaltır, cevabı bulma oranını da düşürür.
- `strict_exclude`: vault köküne göre en fazla 64 yol öneki. Liste varsayılan `daily/` ve `receipts/` öneklerine eklenir. Karşılaştırma büyük/küçük harfe ve Unicode biçimine (NFC/NFD) duyarsızdır, `\` ayırıcısı da kabul edilir. Arşiv ya da oturum dökümü klasörleri için uygundur. Bu ayar strict arama yollarında, not düzeyi yedek arama dahil, sonuçları eler. `context_mode: session` açılışındaki companion kaynak seçimine uygulanmaz ve açık non-strict geçmiş aramasını engellemez. Arşiv klasörünü indeksten tamamen uzak tutmak için aşağıda anlatılan `--index-exclude-dir` tercih edilmelidir.
- `strict_keep`: varsayılanı boş olan, vault köküne göre en fazla 64 dosya veya klasör yolu. Önek tam yol bileşenleriyle eşleşir. Örneğin `proj`, `proj/x.md` ile eşleşir. Strict aramada eşleşen bir notu `strict_exclude` ve Jev `auto_context` puan elemelerinden korur. Jev, uzak değerlendirmeye uygun notları puanlamaya devam eder. `receipts/` dışarıda kalır. Görünürlük, güven, proje kapsamı, tazelik, supersede ve bağlam bütçesi kuralları uygulanmaya devam eder.
- `unscoped_min_shared` (1 ya da 2, varsayılan 1) ve `unscoped_dominant_weight` (0'dan büyük, en fazla 1; varsayılan 1): yalnız `--project` verilmeden çalışan açık `beyin.py context` aramasına iki isteğe bağlı kural ekler. İkisi de varsayılan olarak kapalıdır; ayrıntı aşağıdaki bölümde.
- Dosya bozuksa ya da bir değer geçersizse varsayılanlar kullanılır; hook bozulmaz.

Bu ayar makineye özeldir ve `.beyin-preferences.json` şemasına girmez: eski bir sürüme dönüldüğünde tanımadığı bir tercih alanı yüzünden hook'un durması istenmedi. Eski sürümler bu dosyada okumadıkları anahtarları yok sayar.

### Vadenin arama sırasına etkisi

`beyin.py context "<soru>"` ve otomatik bağlam aramasında vadesi gelen görev, yalnız ilgililik puanları eşitse öne geçer. Örneğin “kamera sensör temizliği” sorusunda temizlik notu, sadece “kamera sensör” kelimelerini paylaşan gecikmiş bir siparişin önüne geçebilir. Aynı kural proje içinde, varsayılan `beyin.py selftest` ölçümünde ve yerel web aramasında da geçerlidir. Açık aramada yalnız `next_action` veya `completion_criterion` alanından eşleşen görev bu önceliği almaz.

En az üç konu kelimesi bulunan bir aramada tümünü içeren bir sonuç varsa iki veya daha çok konu kelimesini kaçıran genel bir başlık ek ad puanı almaz. “Notu aç” gibi kalıplar ayrıntı sayılmaz. Örneğin “Kuzey festivali piyano akordu” aramasında tüm bu kelimeleri içeren ayrıntı, sadece “Kuzey festivali” başlığını taşıyan notun önüne geçebilir. Bu kural tek kelimelik aramayı etkilemez.

Vadesi gelen göreve aramada sabit bir sıra ayrılmaz. Açılış özeti ve sadece proje adıyla alınan listede vade önceliği korunur.

### Projesiz açık arama: iki isteğe bağlı kural (#532)

Proje kapsamı olmadan açık aramada sonuçlar BM25 ve ad eşleşmesiyle sıralanır. Soruyla tek bir kelime paylaşan not da sonuca girer. Notların çoğunu tek bir projede (ders notları, eski bir arşiv) tutan bir vault'ta bu iki şey olabilir: o proje her sorunun ilk beşini hacmiyle doldurur ve vault dışı bir soru tek ortak kelime yüzünden alakasız bir not getirir. İki kural bunlar için `retrieval.json` ile açılır:

```json
{"unscoped_min_shared": 2, "unscoped_dominant_weight": 0.25}
```

- `unscoped_min_shared: 2`: çok kelimeli bir soru, notla en az iki kelime paylaşmalıdır (hook'un strict yolundaki kapının aynısı). Tek ortak kelimeyle gelen not elenir; hiçbir not kalmazsa sonuç `records: []` ve `abstained: true` olur. Tam ad eşleşmesi (#354) ya da notun kendi projesini adlandıran bir kelime tek başına yeter ("tavla oyunu ne durumda" tavla notlarına ulaşır). Tek kelimelik soru tek ortak kelimeyle çalışmaya devam eder; yazım hatası düzeltmesi düzelttiği kelimenin yerine sayılır, ikinci kelime sayılmaz.
- `unscoped_dominant_weight`: uygun kayıtların yarısından fazlasını tek bir proje tutuyorsa (indeks en az 20 kayıt) o projenin kayıtlarının BM25 ağırlığı bu katsayıyla çarpılır. Kayıt silinmez, yalnız aşağı iner. Ad eşleşmesi ve kapalı görev düzeltmesi ölçeklenmez. Soruda projenin adı ya da `.beyin-projects.json` içinde ona eşlenen klasörün adı geçiyorsa düşürme uygulanmaz. Kaydın projesi önce kendi `project` alanından, yoksa `.beyin-projects.json` klasör eşlemesinden gelir; `--project` ile aynı mantık.
- Etkilemedikleri: `--project` verilen sorgular, her mesajdaki hook bağlamı (strict yol), oturum açılışındaki companion seçimi, Jev aday havuzları ve `--jev` yolu.

Neden kapalı: kazanç vault'un yapısına bağlı. Katkıyı getiren ölçümde (698 not, notların %83'ü tek bir ders projesinde) iki kural birlikte İngilizce 20 soruda top-1'i 14'ten 16'ya çıkardı, top-3'ü 18'den 17'ye indirdi; vault dışı 4 sorunun 4'ünde boş sonuç döndü (önce 0), sonradan okunan notu ilk beşte bulma 8'den 7'ye indi. Depodaki sabit fixture'lar aynı projesiz açık arama yolundan sorulduğunda:

| Ölçüm (projesiz açık `context`) | kapalı (varsayılan) | `unscoped_min_shared: 2` | `unscoped_dominant_weight: 0.25` |
|---|---|---|---|
| Arama benchmark'ı, 32 soru, proje yok: top-1 / top-3 | 30 / 32 | 30 / 32 | 30 / 32 |
| Aynı benchmark, üst klasör proje sayıldığında (`knowledge` %57): top-1 / top-3 | 30 / 32 | 30 / 32 | 21 / 26 |
| Pasaj korpusu, 42 kısa soru, cevaplar %71'lik projede: ilk beşte | 41 | 41 | 24 |
| Aynı korpus, proje %80: ilk beşte, kısa / uzun soru | 41 / 38 | 41 / 38 | 10 / 0 |
| Karar fixture'ı, 22 beklenen not: bulunan / fazladan teslim | 19 / 43 | 18 / 32 | 19 / 43 |
| Pasaj korpusu gürültüsü, 15 gündelik / 15 ajan komutu: sonuç dönen | 12 / 13 | 5 / 4 | 12 / 13 |
| Senaryo fixture'ı, 12 cevaplı soru: ilk beşte | 12 | 12 | 12 |

Düşürme, cevaplar baskın projenin içindeyken her katsayıda (0,25 ile 0,9 arası denendi) isabeti azaltıyor; eşiği yükseltmek yalnız sınırı kaydırıyor. İki kelime kuralı gürültüyü belirgin azaltıyor ama tek ortak kelimeyle doğru notu bulan bir soruyu ("aynı şekilde geri al") boş bırakıyor. Bu yüzden ikisi de açıkça seçilen ayarlar. Vault'unuzda notların çoğu tek bir projedeyse ve projesiz sorularınız genelde o projeyle ilgili değilse açmayı deneyin; önce ve sonra kendi sorularınızla ölçün.

### Ölçüm ve varsayılan `strict_floor`

`python3 scripts/evaluate_v3_passages.py` iki yolu hook'un teslim yolundan (`context_for(strict=True)` ve `render_context`) 2000 ve 5000 bütçede ölçer. Varsayılan korpus sentetik ve deterministiktir; `--vault DIR --questions FILE` aynı ölçümü kendi vault'unuzda salt okunur yapar. `answerable`, etiketli notun teslim edilmesi ve cevap cümlesinin teslim edilen metinde birebir geçmesidir; gürültü, karşılığı olmayan kontrol mesajlarından kaçında kayıt eklendiğidir.

Sentetik korpus (152 not, 42 soru, iki soru biçimi; 15 gündelik, 15 ajan komutu ve 10 genel kelime kontrolü), `strict_floor` 0,20:

| | not düzeyi 2000 | pasaj 2000 | not düzeyi 5000 | pasaj 5000 |
|---|---|---|---|---|
| kısa soru, answerable | 19/42 | 32/42 | 24/42 | 33/42 |
| uzun sohbet mesajı, answerable | 17/42 | 27/42 | 20/42 | 28/42 |
| gürültü: gündelik / ajan komutu | 0/15, 0/15 | 0/15, 1/15 | 0/15, 0/15 | 0/15, 1/15 |

Gerçek bir vault (1.285 not; 88 etiketli soru, her biri kısa, dolgu kelimeli ve uzun sohbet biçiminde, toplam 264 sorgu; 20 gündelik, 40 ajan komutu ve vault'un en sık kelimelerinden kurulmuş 20 kontrol mesajı), hook yolu:

| | not düzeyi | 0,15 | 0,20 | 0,25 | 0,20 ve arşiv dışlaması |
|---|---|---|---|---|---|
| answerable, 2000 | 28/264 | 141/264 | 130/264 | 124/264 | 138/264 |
| answerable, 5000 | 60/264 | 178/264 | 160/264 | 147/264 | 167/264 |
| uzun sohbet mesajı, 5000 | 1/88 | 39/88 | 39/88 | 39/88 | 42/88 |
| gürültü: gündelik | 4/20 | 5/20 | 1/20 | 0/20 | 2/20 |
| gürültü: ajan komutu | 16/40 | 23/40 | 13/40 | 8/40 | 12/40 |
| gürültü: vault'un sık kelimeleri | 0/20 | 19/20 | 16/20 | 5/20 | 16/20 |

Varsayılan 0,20 bu kurala göre seçildi: gündelik ve ajan komutu gürültüsünü bugünkü not düzeyindeki yolun üstüne çıkarmayan en düşük eşik. 0,15 cevabı biraz daha sık getiriyor ama iki gürültü türünde de bugünkü yolu geçiyor; 0,25 daha sessiz, daha az cevap getiriyor. Bedel açık: yalnız vault'un en sık kelimelerinden kurulmuş mesajlarda pasaj yolu çoğu zaman bir blok ekliyor (0,20'de 16/20, not düzeyinde 0/20). Bu size fazla geliyorsa `strict_floor` değerini 0,25 yapın.

Aynı vault'ta ilk indeks kurulumu yaklaşık 3 saniye (birkaç tura bölünür), önbellek 9,1 MB (arşiv dışlanınca 5,5 MB). Ağır yük altında (10 çekirdekte yük ortalaması 40 civarı) sorgu başına ortanca süre not düzeyinde 1,8 saniye, pasaj yolunda 0,5 saniye; ikisinin de yaklaşık 0,3 saniyesi kaynak tazeliği kontrolü. Tek vault ve Türkçe ağırlıklı bir korpus üzerinde ölçüldü; kendi vault'unuzda ölçüp eşiği ona göre ayarlayın.

## İndeks dışı klasör adları (`index.json`)

Vault'un içine gömülü bir kod deposu varsa, o deponun taşıdığı başka projelerin belgeleri (`3rdparty/SDL2/README.md`, `SECURITY.md` gibi) senin notların gibi indekse girer ve aramada gerçek notların önüne geçebilir. Hangi klasör adlarının indekse hiç girmeyeceğini sen söylersin:

```bash
python3 beyin.py preferences --index-exclude-dir 3rdparty --index-exclude-dir target
python3 beyin.py sync
```

Bir adı listeden `--index-include-dir target` çıkarır.

- **Kurulumda, ilk taramadan önce:** mevcut bir kasaya kurarken aynı adlar kurucuya verilebilir; böylece ilk tarama o klasörlere hiç girmez:

  ```bash
  python3 scripts/install_v3.py --vault /mutlak/kasa --index-exclude-dir "🔐 400-Vault" --index-exclude-dir Wallet
  ```

  Seçenek var olan listeye ekler. Komuta `--plan` da eklersen hiçbir şey yazmaz, listeyi `index_scope.excluded_dirs` alanında gösterir. Reddedilen bir ad (yol, korunan ad) kurulumu hiçbir dosya değişmeden durdurur. Liste ilk kancadan önce diske yazılır; kurulum sonradan başarısız olursa yerinde kalır, aynı komut aynı adları yeniden ekler. Kurucu kasayı taramaz; ilk tarama ilk istemci oturumunda ya da `beyin.py sync` ile olur. Seçenek verilmezse `index.json` yazılmaz.
- Liste klasör **adı** tutar, yol değil: `3rdparty` yazınca vault'un her derinliğindeki `3rdparty` klasörleri taranmaz. Eşleşme yol parçasının tamamıyla yapılır (`3rdparty-notlari` ya da `my3rdparty` etkilenmez), büyük/küçük harf ve Unicode biçimi (NFC/NFD) fark etmez, Türkçe `İ/i/I/ı` aynı harf sayılır. En fazla 64 ad.
- Yalnız **vault kökündeki** bir üst klasörü dışlamak için ayrı bir kök listesi vardır; bir ajanın vault köküne bıraktığı `tmp/` kopyası her derinlikteki `tmp` klasörlerini değil, sadece kökteki `tmp` klasörünü dışlar:

  ```bash
  python3 beyin.py preferences --index-exclude-root-dir tmp
  python3 beyin.py sync
  ```

  Bu adı `--index-include-root-dir tmp` çıkarır. `proje/tmp/` indekslenmeye devam eder. Kök listesi ayrı bir dosyada, `<state>/index-root.json` içinde durur (`{"schema": 1, "root_excluded_dirs": ["tmp"]}`): eski bir sürüme dönüldüğünde `index.json` geçerli kalır, dosyalardan biri bozulursa öbürünün listesi düşmez. Dosyalardan biri bozukken, son `sync`'te iki listeden birinde olan bir adın kökteki klasörü de dışarıda kalır. Öbür kurallar aynıdır; bozuk dosyada korunan kök klasörler `root_kept` altında görünür. Kurulumda da `--index-exclude-root-dir` ile verilebilir.
- Beyin kendiliğinden yalnız `node_modules`, `receipts`, `__pycache__`, nokta ile başlayan klasörleri ve sembolik bağları atlar. `vendor`, `external`, `third_party` gibi adlar **otomatik atlanmaz**, çünkü başka bir vault'ta tedarikçi notlarının klasörü olabilirler. `doctor`, bu adlardan birini taşıyan ve içinde `README.md`, `SECURITY.md`, `CONTRIBUTING.md` gibi yukarı akış belgeleri bulunan indeksli klasörleri sayısıyla birlikte gösterir (`İndeks kapsamı (bilgi): ...`) ve çalıştırılacak komutu yazar. Karar senindir.
- `notes`, `knowledge`, `tasks` ve companion klasörü listeye alınamaz: `note-create` ve `task-create` yazdığını indeksten geri okur, oturum başı hafıza bağlamı da companion dosyalarını indeksten alır. Komut bu adları gerekçesiyle reddeder. Aynı nedenle `note-create` ve `task-create`, listedeki bir adın altına düşen yeni bir kaynağı dosyayı yazmadan reddeder.
- Etkin liste her yerde görünür: `sync` çıktısında `index_exclusions` (`excluded_dirs`, varsa `root_excluded_dirs`, bu taramada atlanan klasör sayısı `pruned` ve ilk 20 yol `pruned_dirs`), `doctor` ve `preferences` çıktısında `İndeks dışı klasör adları` ve `İndeks dışı kök klasör adları` satırları. Listen yoksa bu çıktılar değişmez.
- Bir ad eklendiğinde bir sonraki `sync` o klasörlerdeki kayıtları indeksten siler (`deleted` sayısı, `delete` olayları) ve arama onları getirmez; dosyalara dokunulmaz. Ad listeden çıkarıldığında bir sonraki `sync` aynı dosyaları yeniden indeksler. Atlanan klasörler hiç listelenmez ve okunmaz, yani büyük bir ağaç `sync` süresine de yük olmaz.
- Ayar makineye özeldir ve runtime klasöründeki `index.json` dosyasında durur (`{"schema": 1, "excluded_dirs": ["3rdparty"]}`); `.beyin-preferences.json` şemasına girmez. Runtime klasörünün yolu `python3 beyin.py doctor --json` çıktısında `state_location.effective_state` alanındadır (varsayılan konumlar için bkz. QUICKSTART). Dosyayı elle de yazabilirsin; kurallar aynıdır.
- Geçersiz bir dosya indeksin kapsamını **genişletmez**. Tek bir giriş geçersizse (yol ayırıcı, `.`/`..`, boş ad, bilinmeyen anahtar, 64'ten fazla ad) listede geçerli ad olarak okunabilen her giriş uygulanmaya devam eder. Komutun reddettiği korunan bir ad (`notes`, `knowledge`, `tasks`, companion klasörü) dosyada duruyorsa da o klasör listeden çıkarılana kadar indeks dışında kalır; bu, örneğin companion kapalıyken dışlanan bir `... Echo` klasöründe companion yeniden açıldığında olur. Dosya hiç okunamıyorsa (bozuk JSON, sembolik bağ, 64 KB üstü, ad listesi yok) son `sync`'in dışarıda tuttuğu klasörler dışarıda kalır. Her durumda `sync` bozulmaz; neden `sync` çıktısındaki `index_exclusions.error` alanında (son taramadan korunanlar `kept` altında) ve `doctor`da `index.json geçersiz (...)` satırında görünür. Dosyayı düzeltene ya da silene kadar listeden çıkardığın bir ad da dışarıda kalır. Korunan bir adı `preferences --index-include-dir AD` ile listeden çıkarabilirsin; başka bir sorunu olan dosyayı komut yeniden yazmaz, elle düzeltilir.
- `doctor` indeks sorgusunu veya kayıtlarını okuyamazsa bu bölümü boş ve sağlıklı saymaz: `index_exclusions.status: unavailable` ve yalnız hata türünü bildirir. İnsan çıktısı `İndeks kapsamı denetlenemedi (...)` der; bu, `index.json` dosyasının geçersiz olduğu anlamına gelmez ve genel durumu ya da çıkış kodunu değiştirmez.
- Bu bir gizlilik sınırı değildir. İki liste de `sync` taramasını, indeksten beslenen aramayı ve bağlamı, bir de receipt özetlerini kapsar; klasörü her komuttan saklamaz: `note-read`, `history`, `lint`, `moc`, gelen kutusu raporu, adı verilen dosya için `audit` ve `ingest` ile elle eklenen kayıtlar oradaki bir notu yine gösterebilir. Bu ayarı tanımayan bir sürüme (3.9.0 ve öncesi) dönüldüğünde dosya yok sayılır ve o klasörler yeniden indekslenir; yeniden güncellendiğinde liste kaldığı yerden uygulanır. Kök listesini tanımayan bir sürüme (3.29.0 ve öncesi) dönüldüğünde de yalnız `index-root.json` yok sayılır: `index.json` listesi uygulanmaya devam eder, kökteki klasör ise yeniden güncelleyene kadar indekse döner. Bir kaynağı bağlamdan kesin olarak uzak tutan şey `visibility: private` alanıdır. İndekste olmayan bir dosyanın frontmatter'ı okunmadığı için görünürlüğü de bilinemez. Bu yüzden listedeki bir klasörün altındaki her dosya, bir receipt'e kaynak olarak verildiğinde özel bir kaynak gibi ele alınır: `recap` yolunu göstermez, yalnız sayar; oturum başı bağlamı ve proje köprüsü de o receipt'i göstermez. Klasör listeden çıkarılıp yeniden indekslendiğinde karar yine notun kendi `visibility` alanına döner.
- Listedeki bir klasörde duran not indekste olmadığı için öbür kurallara da katılmaz: başka bir notu `supersedes` ile emekliye ayırıyorsa o eski not yeniden güncel sayılır, `validity: rejected` taşıyorsa aynı iddianın yeniden önerilmesini artık engellemez. Bir klasörü listeye almadan önce içinde böyle notlar olup olmadığına bak.
- `retrieval.json` içindeki `strict_exclude` ile farkı: o strict aramada sonuçları eler; dosyalar yine taranır, indekslenir ve açık non-strict aramada bulunabilir. `index.json` ise taramanın kendisini keser.
- Opt-in kelime tavanı sinyali de listedeki klasörleri atlar. Gelen kutusu raporu, kapalı görev raporu ve bilgi damıtması tarihi diskteki dosyalara bakar, indekse değil; bu liste onları değiştirmez.

## Bileşen ve skill hariç tutma (susturma)

Kullanıcı gereksinim duymadığı başlangıç skill'lerini, adaptörleri, başlatıcıları veya kancaları susturabilir:

- `python3 beyin.py preferences --exclude-component skills/beyin-doktor`
- `python3 beyin.py preferences --include-component skills/beyin-doktor`

Hariç tutulabilen bileşenler:
`agents_block`, `adapters`, `adapters/hermes`, `adapters/kiro`, `adapters/omp`, `adapters/opencode`, `harnesses/antigravity`, `launchers`, `skills`, `skills/beyin`, `skills/beyin-doktor`, `skills/beyin-guncelle`.

`adapters` grubu Pi extension'ını (`.pi/extensions/beyin-v3.ts`) da kapsar. Pi için ayrı bir ad yoktur: `.beyin-exclusions.json` kasayla birlikte taşınır ve 3.12.0 ve öncesi bilinmeyen bir adı gördüğünde güncellemeyi durdurur.

`beyin-kontrol` skill'i yalnız kullanıcı açıkça istediğinde çalışır ve onay olmadan yazmaz; `veri-cek` de yalnız kullanıcı istediğinde başlar. İkisinin de tek başına hariç tutma adı yoktur, `skills` beş başlangıç skill'ini birlikte kaldırır. Yeni bir ad eski sürümlerin `.beyin-exclusions.json` doğrulamasını bozacağı için rollback uyumluluğu adına eklenmedi.

Hariç tutma tercihleri vault kökünde bağımsız `.beyin-exclusions.json` dosyasında saklanır. Böylece `.beyin-preferences.json` biçimi 3.4.0 ile uyumlu kalır.
Dosya başında isteğe bağlı bir UTF-8 BOM bulunabilir.
Salt okunur `beyin.py parts` her parçanın bu ayara göre açık mı kapalı mı olduğunu gösterir; parçaların kasadaki yolları `--json` çıktısındadır. Gösterilen kurulu hal değil ayardır: bekleyen fark `doctor` çıktısında `pending_exclusions` alanındadır ([parça sözleşmesi](PARTS.md)).

Kişi şablonunu (`seed/person-template`), companion işlevlerini (`seed/companion`) ve skill eşitlemeyi (`jobs/skill-mirror`) bu listeye yeni ad eklemeden, kasa kökündeki ayrı ve ileri uyumlu `.beyin-parts.json` dosyası kapatır ([biçimi ve rollback sınırı](PARTS.md#beyin-partsjson)).

Dosya vault ile eşitlendiğinde seçim öbür makineye de geçer. Her makine seçimi bir sonraki kurulumda veya daha yeni bir sürüme güncellenirken uygular. O zamana kadar `doctor` bekleyen farkı `pending_exclusions` alanında gösterir. Kurulum, hariç tutulan dosyalardan değişmemiş olanları kaldırır ve kullanıcının değiştirdiklerini korur. Ayrıntılar [çok makineli kullanım bölümünde](MULTI-MACHINE.md#ne-eşitlenir).

## Hermes platform tercihi (`hermes-platforms.json`)

Hermes Agent entegrasyonunda varsayılan olarak gözetimsiz (unattended / bot) sayılan kanallar (`a2a`, `cron`, `telegram`, `discord`, `slack`, `whatsapp`, `signal`, `matrix`, `email`, `sms`, `webhook`) için makbuz hatırlatması ve oturum sonu kontrol noktası üretilmez.

Hermes'i Slack gibi bir kanal üzerinden kişisel interaktif asistan olarak kullananlar için bu kanal gözetimli olarak işaretlenebilir:

- Slack'i gözetimli/insanlı say: `python3 beyin.py preferences --hermes-attended-platform slack`
- Özel bir bot kanalını gözetimsiz say: `python3 beyin.py preferences --hermes-unattended-platform custom-bot`
- Varsayılanlara dön: `python3 beyin.py preferences --hermes-reset-platforms`

Ayar runtime klasöründeki `hermes-platforms.json` dosyasında tutulur (`{"schema": 1, "attended": ["slack"], "unattended": []}`); `.beyin-preferences.json` şemasına girmez ve rollback güvenlidir.

### Claude Code ve Antigravity bağlam doluluğu

`python3 beyin.py preferences --context-fill on` ile kasa içindeki ve global köprüdeki Claude Code ve Antigravity oturumlarında devir kartı hatırlatmasını açabilirsin. Antigravity'de sayı, kayıt dosyasının (`transcriptPath`) son kısmındaki en yeni `PLANNER_RESPONSE` adımının giriş ve önbellek tokenlerinden okunur; hatırlatma `{"decision":"continue"}` olarak bir kez gelir, devam eden `Stop` yeniden sorulmaz. Varsayılan olarak kapalıdır. İlk uyarı 150.000 giriş ve önbellek tokeninde gelir. Son uyarıdan itibaren 75.000 token daha birikince tekrarlanır. Uyarı ulaşılan token sayısını ve aşılan eşiği yazar; pencerenin dolduğu anlamına gelmez, çünkü otomatik sıkıştırma pencere dolmadan da gelebilir. Eşikleri değiştirmek için `--context-fill-first` ve `--context-fill-repeat` kullan. Sıkıştırma (Antigravity'de yeni bir `CHECKPOINT` adımı) ve oturum sonu sayacı sıfırlar. Stop kaydının son kısmı okunabilirse yalnız sayaç ve zaman makineye özel durumda saklanır.

Claude Code `Stop` olayında sayı satır içi dökümden okunuyorsa son turdaki en yeni geçerli asistan sayımı kullanılır. Dökümde tur sınırı ya da ana oturuma ait bir asistan kaydı varsa üst düzey `usage` değerine dönülmez ve turu başlatan kullanıcı isteminde `[kaydetme]` varsa hatırlatma verilmez. Oturumda daha önce yazılmış `[kaydetme]` de bu hatırlatmayı kapatır; Claude Code köprüsü onu yalnız `--event UserPromptSubmit` ile kurulduysa görür.

## Kişi notu şablonu

`python3 beyin.py preferences --person-template off` kurulum ve güncellemenin `📋 Templates/Kisi.md` dosyasını yeniden oluşturmasını durdurur; var olan dosyaya dokunulmaz. Şablon klasörünü emojisiz ya da numaralı bir ada taşıdıysan (`Templates/Kisi.md`, `05-Templates/Kisi.md`) bu ayara gerek yoktur: içinde `Kisi.md` olan klasör tanınır ve emojili klasör yeniden açılmaz. Geri dönmek için `--person-template seed` seçin ve `.beyin-parts.json` içinde `seed/person-template` kapalıysa açın. Ayar vault kökündeki `.beyin-person-template.json` dosyasındadır; `.beyin-exclusions.json` ve `.beyin-preferences.json` şemasını değiştirmez. 3.20.0 ve öncesine rollback bu dosyayı okumaz: hata vermez, şablonu yeniden tohumlar.
