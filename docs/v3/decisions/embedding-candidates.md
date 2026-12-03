# Karar notu: isteğe bağlı embedding aday kaynağı (faz 2)

Durum: uygulandı, dal `feat/embedding-candidates-jev-openrouter`, 2026-12-02. Kullanıcı belgesi: [EMBEDDING.md](../EMBEDDING.md). Faz 1: [jev-openrouter.md](jev-openrouter.md).

## Sorun

Her turdaki hook yalnız sözcük eşleşmesiyle aday bulur. Faz 1'in kurulu ürün ölçümünde Jev `auto_context` açıkken başka sözcüklerle sorulan (`para_a`, `para_b`) 16 sorunun hiçbiri çözülmedi: Jev yalnız yerel aramanın getirdiği adayları süzebilir. `beyin-retrieval-eval` deposundaki ölçümler (95 notluk sentetik Türkçe kasa, kardeş notlar) iki şey gösterdi:

- bge-m3 embedding'i hedefi ilk 5'te sorguların ~%95'inde, ilk sırada ~%84'ünde buluyor; ama embedding puanı tek başına susma kararı veremiyor (%25 gürültü eşiğinde "konuca yakın, cevapsız" istemlerin %56'sında not teslim ediyor; 15 kapı sinyali denendi).
- Embedding'in ilk 5'i → tek Jev isteği → eşik üstü teslim: doğru@1 %92, yanlış %1, gürültü %3; motorun kendi kapı 0,25 / kurtarma 0,60 eşikleriyle %90 / %0 gürültü.

İstenen: bu sonucu motora, varsayılan kapalı ve bugünkü davranışı değiştirmeden taşımak.

## Değerlendirilen seçenekler

1. **Embedding puanıyla doğrudan teslim (Jev'siz hook).** Reddedildi: ölçülen gürültü kabul edilemez; benchmark bunu açıkça gösterdi.
2. **Embedding adaylarını yalnız Jev `auto_context`'in gevşek havuzuna eklemek.** Seçildi. Teslim kararı bugünkü kodun aynısıdır: gevşek kayıt yalnız Jev puanı kurtarma eşiğini (0,60) geçerse ve sağlayıcı satırı `verified` ise eklenir. Embedding yalnız aday üretir.
3. **`retrieval.json` içine `dense` bloğu** (benchmark'ın entegrasyon notu). Reddedildi: eski sürümlerin `settings()` okuyucusu bilinmeyen anahtarı yok sayar ama ayarın tek yazıcısı, doğrulaması ve acil kapatması olmazdı; CONTRIBUTING'in "yeni kalıcı ayar `state/` altında ayrı dosyada" kuralı. Ayrı `embedding.json` ve `beyin.py embedding` komutu, `jev` komutunun kurallarını aynen izler.
4. **İndeksi hook'un beklediği işçide kurmak.** Reddedildi: `SessionStart`/`UserPromptSubmit` işçisini hook `SYNC_WAIT` kadar bekler; yavaş bir API turu geciktirirdi. İndeks yalnız `beyin.py sync`, `context --jev`/`--embedding` (embedding açıkken) ve hiçbir hook'un beklemediği bakım işçisinde (`--maintenance`) güncellenir.
5. **Yerel/loopback sağlayıcı (Ollama gibi).** Kullanıcı kararıyla kapsam dışı (aşağıda).
6. **Pasaj bölme için benchmark'ın kendi parçalayıcısı (700/1200 karakter).** Reddedildi: motorun `beyin_v3_passage.split_blocks` blokları (900 hedef, 200 örtüşme) zaten Jev kartının ve teslimin kanıt aralıklarıdır; en iyi pasaj doğrudan bu aralıklara eşlenir. Fark ölçüldü değil; belgede sınır olarak yazıldı.

## Karar

- Yeni modüller: `beyin_v3_embedding.py` (ayar, OpenRouter istemcisi, çağrı kaydı, durum) ve `beyin_v3_embedding_index.py` (indeks, sıralama, hook/elle arama birleştirmesi). Yalnız standart kütüphane. Paketleme `beyin_v3*.py` glob'uyla otomatik; güncelleyici izin listesi düzeni (`beyin_v3(?:_[a-z]+)*\.py`) kapsar.
- Ayar: `state/embedding.json`, tek yazıcı `beyin.py embedding status|off|shadow|on [--provider openrouter] [--model M]`. Atomik 0600 yazım, sıkı doğrulama, bozuk dosya → hata ve dosyaya dokunulmaz, bilinmeyen sağlayıcı → `provider_unknown` ile kapalı, acil kapatma `BEYIN_EMBEDDING_DISABLE=1` veya `embedding.disabled`. `--provider` yalnız `openrouter` kabul eder (dosya biçimi büyüyebilsin diye seçenek korundu). Sağlayıcı dosyaya her zaman açıkça yazılır.
- `embedding.json` ve indeks dosyası yoksa modül hiçbir yolda içe aktarılmaz (hook, `auto_context`, `advise_context`, `sync`, `context`); CLI çıktılarına yeni anahtar eklenmez. `doctor` yalnız acil kapatma açıkken (`embedding.disabled` veya `BEYIN_EMBEDDING_DISABLE=1`; Jev'inki gibi yalnız `1` sayılır) ayar modülünü durumu göstermek için yükler.
- Hook: `auto_context` içinde, yalnız Jev `on` + `auto_context` + ölçülmüş eşik satırı + Jev anahtarı varken, istem kapıdan geçiyorsa, boş gevşek yuva varsa, indeks bu modelle doluysa ve günlük bütçe yetiyorsa istem bir iş parçacığında embed edilir (sözcük adayları toplanırken). Sonuç gevşek havuza üçüncü liste olarak girer; sıra `HOOK_ORDER`, sayı `HOOK_POOL`. Embedding en çok `min(query_timeout, hook son tarihine kalan süre − 1 s)` bekler. Yalnız `on` modunda Jev'in bekleme sınırı hook'un son tarihiyle (`deadline` = başlangıç + 3,8 s − 0,3 s) de sınırlanır: Jev yine en çok 2 s bekler, ama embedding'in harcadığı süre son tarihe kalan süreyi bunun altına indirirse kalan süre kadar; `shadow` modunda Jev ne bekler ne süre kaybeder, gölge sayaç Jev'den sonra hook son tarihini aşmadan yazılır. Embedding yolundaki her hata yalnız embedding adaylarını kaybettirir. Yalnız anlamla bulunan notun kartı, embedding'in en iyi bulduğu pasajdan kurulur.
- `context --jev`: embedding açıkken ve Jev çağrılabiliyorken (anahtar, acil kapatma, mod, `context` özelliği) aynı istem bir kez embed edilir; aday listesi elle havuzun iki okumasına da (`before`/`current`) aynı biçimde katılır, `_signature` karşılaştırması bozulmaz.
- `context --embedding`: kullanıcının açıkça istediği, kapısız anlamsal sonuçlar; yerel kayıtlardan ayrı `embedding` alanında, `gated: false` ve açıklayıcı `notice` ile.
- İndeks: `state/embedding-index.sqlite3` (0600), float32 vektörler, kayıt kimliği, içerik hash'i ve pasaj aralıkları; not metni, başlık, yol, istem ve istem vektörü saklanmaz. Sıralama `0,5 × not + 0,5 × en iyi pasaj`.
- Gizlilik: indeks ve sorgu anında Jev'in uzak kuralları (`remote_allowed()` ile aynı kural, test eşler), `daily/`, `receipts/`, `strict_exclude`, superseded, hassas yol ve sır taraması; sorguda en az 12 karakter, onay/ack istemleri ve sır eşleşmesi dışarıda.
- İşletim: `embedding-calls.jsonl` yalnız sayaç (512 KB'ta `.1` adına döner); istek başına 32 metin, not başına en çok 31 pasaj vektörü, aynı anda 4 indeks isteği, güncelleme başına en çok 32 istek ve 30 saniyelik gerçek bir duvar saati sınırı; yerel takvim günü başına en çok 2.000 istek, ayrı ve atomik bir sayaçta (`embedding-budget.json`); sorgu zaman aşımı hook'ta 2 s (`query_timeout`), `context --jev` ve `context --embedding`'de sabit 5 s. Ağsız temizleme her güncellemede, embedding kapalıyken de çalışır; `embedding off` indeksi tutar, `embedding off --purge` siler.

## İnceleme düzeltmeleri (2026-12-02)

Bağımsız bir inceleme dokuz bulgu bildirdi; her biri bir regresyon testiyle (düzeltmeden önce başarısız, sonra başarılı; `tests/v3_embedding_test.py`, bulgu 9 `tests/v3_jev_openrouter_test.py`) düzeltildi:

1. **Büyük not indeksi tıkıyordu.** Bir notun vektörleri ancak bütün metinleri tek güncellemede embed edilince yazılıyordu (güncelleme başına en çok 1.024 metin); daha uzun bir not hiç yazılmıyor, kendinden sonra sıralanan notları bekletiyor ve her `sync`'te aynı metinleri günlük bütçe bitene dek yeniden gönderiyordu. Şimdi: not başına en çok `MAX_PASSAGES` = 31 pasaj vektörü (bütün-not vektörüyle 32 metin = tek istek; kalan pasajlar yalnız sözcükle bulunur, `status` bunları `capped_notes` ve nedeniyle sayar), notlar en kısadan uzuna sıralanır ve isteklere bütün olarak paketlenir, her biten istek hemen yazılır. Tasarım seçimi: kısmi ilerlemeyi saklamak yerine üst sınır; daha basit ve her güncellemenin en az bir notu bitirmesini garanti eder. Testler: `ProgressTest`.
2. **Günlük bütçe uygulanamıyordu.** `calls_today` 512 KB'ta yarıya inen kayıttan sayılıyordu (yoğun kullanımda sınıra hiç varılmıyordu) ve kırpma eklemelerle yarışan atomik olmayan bir yeniden yazımdı. Şimdi: ayrı `embedding-budget.json` sayacı, her istekten önce kilit altında okunup atomik yazılır (aşım payı 0); kayıt yeniden yazılmaz, kilit altında `.1` adına taşınır. Testler: `BudgetTest`.
3. **`context --embedding` insan çıktısı sonuçları düşürüyordu.** Şimdi anlamsal blok, kapısız uyarısı ve teşhis/ipucu yazılır. Test: `ExplicitCommandTest.test_human_context_output_shows_the_semantic_results`.
4. **Gölge mod teslimi ve Jev'i etkiliyordu.** Embedding beklemesi Jev'den önceydi ve Jev'in zaman sınırını kısaltıyordu. Şimdi gölge sorgu Jev'le eşzamanlıdır; Jev aynı gövdeyi ve aynı zaman sınırını alır. Test: `HookTest.test_shadow_logs_and_changes_neither_the_request_nor_the_result` (zaman sınırı da denetlenir).
5. **`context --jev` Jev çağrılamazken de istemi embed ediyor ve indeksi güncelliyordu.** Şimdi yalnız Jev çağrılabiliyorsa (`beyin_v3_jev.can_call`/`context_can_call`). Testler: `ManualGateTest`, `ExplicitCommandTest.test_context_jev_without_a_jev_key_neither_indexes_nor_embeds`.
6. **Ağsız temizleme yoktu.** Embedding kapalı veya anahtar yokken güncelleme hiçbir şeye dokunmuyordu. Şimdi indeks dosyası varsa her güncellemede (bakım işçisi `embedding.json` olmasa da) uygunluğunu yitiren notların vektörleri silinir; `embedding off` indeksi tuttuğunu söyler, `--purge` siler. Testler: `PurgeTest`, `ExplicitCommandTest.test_off_says_whether_the_index_is_kept_and_purge_deletes_it`, `MaintenanceWorkerTest`.
7. **Embedding hatası Jev'i de götürüyordu.** İndeks okuma/sıralama hatası `auto_context`'in dışına taşıyor, hook yerel sonuca dönüyordu. Şimdi her hata yalnız embedding adaylarını kaybettirir; bir notun bütün vektörleri indeks boyutunda değilse not sorguda atlanır ve yeniden embed edilir (kesilmiş iç çarpım yok). Testler: `LookupFailureTest`.
8. **Küçük maddeler.** `index_seconds` gerçek sınır (tur ancak 1 s kalmışsa başlar, istek sınırda zaman aşımına uğrar); `recover-views` indeksi yalnız ağsız temizler (görünüm onarımı ağ indekslemesi için açık bir niyet değil; `sync` bunun içindir); başarısız/gönderilmemiş istek başarı sayılmaz (`failed_requests`); Windows'ta `msvcrt` çakışması da `skipped/index_busy`; `doctor` yalnız `BEYIN_EMBEDDING_DISABLE=1` değerini ayar sayar; `env_file` 64 KB ile sınırlı. Anahtar ayrıştırması ve uzak gönderim kuralı paylaşılmadı: ortak bir yer, Jev istemcisini (veya yeni bir modülü) Jev kullanmayan kullanıcılara yüklemeden mümkün değildi; ikisi de testle sabitlendi (`IndexBoundsTest.test_env_file_parsing_is_the_jev_clients`, `PrivacyTest.test_remote_rule_is_jevs`). Testler: `IndexBoundsTest`, `ExplicitCommandTest`.
9. **Sağlayıcının kendiliğinden seçimi** açık sözle söylenir (karar notu [jev-openrouter.md](jev-openrouter.md)).

İnceleme ayrıca şu testlerin eksik olduğunu bildirdi; eklendi: gerçek `beyin_v3_hook.py` giriş noktasını ayrı süreçte çalıştıran testler (`HookProcessTest`: anlamla bulunan not Jev'e ulaşır ve teslim edilir; Jev kapalı/yokken çıktı embedding'siz ile aynı ve sıfır embedding çağrısı; embedding zaman aşımında Jev yine çalışır; son tarih hook bütçesini korur; bayat indekste görünürlüğü değişen not Jev'e gitmez; başka projenin notu önerilmez), bakım işçisi indeks yolu (`MaintenanceWorkerTest`) ve `test_jev_keeps_the_rest_of_the_turn`'ün gerçek aritmetiği.

## Deney: yalnız anlamla bulunan kartlara `contains` sorusu (2026-12-02, reddedildi)

**Hipotez.** (d) hook ölçümünde 5 ıskada hedef Jev kartındaydı ama motorun `auto_context` sorusu ("notu açmak isteğe gerçekten yardım eder mi") 0,06-0,51 verdi; benchmark harness'inin `contains` sorusu ("not, isteği cevaplamak için gereken bilgiyi içeriyor mu") bunların bir kısmını çözüyordu. Yalnız embedding'in bulduğu (hiçbir sözcük sırasının bulmadığı) kartlarda bu soru, aynı tek istekte o kartın sorusunun yerine sorulup kurtarma kararı bu cevaba uygulanırsa tune doğruluğu artar mı? İstemcinin sınırları (en çok 96 soru, kart sayısı 8) ek soruya da izin veriyordu; soru sayısı ve istek boyu değişmesin diye yerine koyma seçildi. Sözcükle eşleşen kartlar ve embedding `on` olmayan her istek kapsam dışıydı (testle sabitlendi).

**Yöntem.** Kurulu ürün (bu düzeltmelerin üstüne yalnız deney anahtarı eklenmiş release ZIP'i), yalnız (d) yapılandırması ve hook yolu, yalnız **tune** yarısı (sıralı niyet kimliklerinin çift sıraları; kontroller her grupta dosya sırasıyla): 70 teslim edilebilir soru + 5 günlük hedefli + 17 kontrol. Dört varyant istem başına dönüşümlü: `base` (bugünkü soru), `contains` + kurtarma eşiği 0,60 / 0,45 / 0,30. Eşikler aynı `contains` cevapları üzerinde karşılaştırıldı (aynı istek önbellekten). Betik ve ham veri: `beyin-retrieval-eval/engine_runs/embedding_contains_e2e.py`, `embedding-contains-tune.json`.

**Sonuç (tune).** Doğru@1: base 57/70, `contains`@0,60 57/70, @0,45 57/70, @0,30 57/70; kayıt gelen kontrol 0/17 dördünde de; doğru@1'i varyantlar arasında değişen soru sayısı 0. Her varyantta 141 kart `contains` ile soruldu. Bu kartların 20'si hedefti: 19'u iki soruyla da 0,60'ın üstündeydi (zaten kurtarılıyordu), biri (`kobi-sikayet/para_b`) bugünkü soruyla 0,46, `contains` ile 0,02 aldı. Hedef dışı 121 karttan bugünkü soruyla 0,60'ı geçen yoktu; `contains` ile 0,45'i bir kart geçti. Teşhis edilen beş düşük puanlı ıskanın dördünde hedef kartı **sözcükle** bulunmuştu (`pgmain-saklama/para_a` 0,26-0,29, `ios-kademeli/partial` 0,30, `kobi-sikayet/partial` 0,07, `marmara-indirim/para_b` 0,12-0,14; ayrıca `marmara-indirim/partial` 0,54-0,58), yani bu hipotezin kapsamı dışındaydı.

**Karar.** Tune iyileşmedi; kural gereği deney kodu tamamen geri alındı (istemci, `auto_context` ve testlerde hiçbir parça kalmadı) ve validate yarısı hiç koşulmadı. Bu ıskalar için soru değiştirmek sözcükle bulunan kartları da kapsamalıydı; bu, embedding açmayan Jev kullanıcılarının davranışını da değiştirir ve ayrı bir karar ister. Harcama: Jev 0,0165 USD, embedding 0,0004 USD. Aynı koşuda düzeltilmiş kodun bugünkü davranışı (base) tune'da 57/70 ve 0/17 kontrol verdi (düzeltmelerden önceki tek koşu: 56/70, 1 kontrol; tek koşular arası oynama bu boyuttadır).

## Ölçümler ve hangi koda ait oldukları

Hepsi kurulu ürün, gerçek hook komutu, canlı OpenRouter, `baai/bge-m3`, Jev `~typesafe/jev-latest`, tek koşu. Tek canlı koşular birbirinden birkaç soru farklı çıkar (eşiğe yakın Jev puanları, embedding zaman aşımları); birkaç soruluk fark iyileşme veya gerileme sayılmaz.

- **Geliştirme seti, inceleme düzeltmelerinden önce (2026-12-02).** EMBEDDING.md "Ek: geliştirme seti ölçümü", `HOOK_ORDER` ve `query_timeout` seçimleri ("Parametreler") bu koddandır. Ham veri: `beyin-retrieval-eval/engine_runs/embedding-e2e-dev.json`, `embedding-e2e-tune-order.json`.
- **Holdout, inceleme düzeltmelerinden önce (2026-12-02).** Jev tek başına 81/145, ilgisiz istemde not 3/31, hook 1,01 / 1,49 s; Jev + embedding 122/145, 1/31, 1,42 / 2,60 s; `context --jev` 140; `context --embedding` 125, 31/31.
- **Tune yarısı, düzeltmelerden sonra (2026-12-02).** Yukarıdaki "Deney"in `base` varyantı: 57/70, kontrol 0/17.
- **Holdout, düzeltilmiş kod (2026-12-02, commit `2871529d`, aynı betik ve dondurulmuş ayarlar).** 145 teslim edilebilir soru, 31 ilgisiz istem:

  | Yapılandırma | Doğru ilk sırada | Yalnız yanlış | İlgisiz istemde not | Hook ortanca / p95 |
  | --- | --- | --- | --- | --- |
  | her şey kapalı | 60 | 23 | 11 | 0,29 / 0,29 s |
  | Jev `auto_context`, embedding yok | 81 | 1 | 2 | 0,76 / 0,86 s |
  | Jev, embedding `shadow` | 82 | 1 | 1 | 0,93 / 1,76 s |
  | Jev + embedding `on` | 119 | 0 | 2 | 1,35 / 2,07 s |
  | embedding `on`, Jev kapalı | her şey kapalıyla birebir aynı, embedding isteği 0 | | | |
  | `context --jev`, embedding yok → `on` | 88 → 139 | 6 → 0 | 2 → 4 | |
  | `context --embedding` | 124 | 6 | 31 | |

  Tur başına Jev ≈ 0,000096 USD, embedding ≈ 0,00000016 USD; bütün koşu 0,161 USD. Hook'taki 181 embedding isteğinin 1'i zaman aşımına uğradı (gölge modda 3). Ham veri: `beyin-retrieval-eval/engine_runs/embedding-e2e-holdout-final.json`. Kullanıcı belgesindeki tablo bu koşudur.

## Kullanıcı kararıyla yapılan kapsam değişikliği

İlk tasarımda ikinci bir `local` sağlayıcı (loopback `/v1/embeddings`, anahtarsız) vardı. Kullanıcı OpenRouter'ı tek sağlayıcı olarak seçti: `local` sağlayıcı, `--base-url`, loopback adres işleme ve sahte loopback sunucu testleri yazılmadı. Yerel sağlayıcı için gizlilik sorusu (yalnız `remote_allowed: false` notlar yerelde embed edilebilir mi) bu yüzden geçersiz; tek kural seti Jev'in uzak kurallarıdır.

## Riskler

- **Veri yolu.** Uygun not metni (indeks kurulurken ve not değiştikçe) ve hook'ta Jev'in değerlendirebileceği her istem OpenRouter'a, oradan model sağlayıcısına (2026-12-02'de Parasail veya DeepInfra) gider. Jev açıkken istem zaten Jev'e gidiyordu; embedding bunu ikinci bir şirketin ikinci bir uç noktasına taşır.
- **Gecikme kuyruğu.** Embedding uç noktasının gecikmesi dönemsel olarak uzuyor (aynı gün ölçümde çoğunlukla 0,45-0,9 s, yavaş dönemde tekil istekler 5,9 s'ye kadar). Zaman aşımında o tur bugünkü davranışa döner; hook duvar saati Jev'in tek başına süresinden belirgin uzundur. Ayrıntı ve sayılar EMBEDDING.md'de.
- **Eşikler ve model.** Kurtarma eşiği 0,60 ve sıralama ağırlığı tek modelde (bge-m3), tek yazarın sentetik Türkçe kasasında ölçüldü. Başka model seçilebilir ama ölçülmedi.
- **Ölçek.** Kaba kuvvet saf Python: ~20.000 vektörde yükleme + puanlama ~0,3 s (bu makine) ve hook'un bütçesinden doğrudan düşer.
- **Elle `context --jev`.** Havuz 16 kartla sınırlı kaldı; embedding açıkken sözcük adaylarının bir kısmı (9.-16.) embedding adaylarına yer bırakır.

## Kapsam dışı

Yerel/loopback embedding sağlayıcısı (kullanıcı kararı: yalnız OpenRouter). OpenRouter sağlayıcı yönlendirme parametreleri. Embedding puanıyla Jev'siz teslim. İstem vektörü önbelleği (gizlilik). Yaklaşık en yakın komşu, int8 nicemleme, numpy hızlandırma, kalıcı yardımcı süreç. Jev eşiklerinin veya sorularının değiştirilmesi. Kullanıcı rehberi (ayrı iş; sonradan [EMBEDDING.md](../EMBEDDING.md) olarak yazıldı).

## Geri alma planı

- Sürümü değiştirmeden: `beyin.py embedding off` (ağ ve indeks sorgusu durur; indeks dosyası kalır ve yalnız ağsız temizlenir) veya `embedding off --purge` (indeksi de siler) veya acil kapatma. `embedding-index.sqlite3`, `embedding-index.lock`, `embedding-budget.json`, `embedding-budget.lock`, `embedding-calls.jsonl` ve `embedding-calls.jsonl.1` türetilmiş veridir, silinebilir.
- Önceki sürüme dönüş: önceki sürüm bu dosyaların hiçbirini okumaz. Bu dalın değişiklik öncesi koduyla (`git worktree`, HEAD `b10c7ae7`) denendi: bu dalın yazdığı `embedding.json`, dolu indeks, kilit ve çağrı kaydı bulunan bir state ile aynı state'in bu dosyalar olmadan kopyası, eski `doctor`, `jev status`, `context` (projeli ve projesiz), `sync`, `state-compact --dry-run` ve eski `auto_context`/`advise_context` (sahte Jev) yollarında birebir aynı çıktıyı ve aynı Jev isteklerini verdi; eski kod yeni dosyalara dokunmadı.
- Yayımlanmış bir release ZIP'iyle tam paket geri dönüş denemesi yapılmadı (taban ZIP yerelde yok).
