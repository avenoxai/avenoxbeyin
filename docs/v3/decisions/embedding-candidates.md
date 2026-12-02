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
- Dosya yoksa modül hiçbir yolda içe aktarılmaz (hook, `auto_context`, `advise_context`, `sync`, `doctor`, `context`); CLI çıktılarına yeni anahtar eklenmez.
- Hook: `auto_context` içinde, yalnız Jev `on` + `auto_context` + ölçülmüş eşik satırı + Jev anahtarı varken, istem kapıdan geçiyorsa, boş gevşek yuva varsa, indeks bu modelle doluysa ve günlük bütçe yetiyorsa istem bir iş parçacığında embed edilir (sözcük adayları toplanırken). Sonuç gevşek havuza üçüncü liste olarak girer; sıra `HOOK_ORDER`, sayı `HOOK_POOL`. Jev'in bekleme sınırı embedding'in harcadığı süre kadar kısalır (`deadline`). Yalnız anlamla bulunan notun kartı, embedding'in en iyi bulduğu pasajdan kurulur.
- `context --jev`: embedding açıkken aynı istem bir kez embed edilir; aday listesi elle havuzun iki okumasına da (`before`/`current`) aynı biçimde katılır, `_signature` karşılaştırması bozulmaz.
- `context --embedding`: kullanıcının açıkça istediği, kapısız anlamsal sonuçlar; yerel kayıtlardan ayrı `embedding` alanında, `gated: false` ve açıklayıcı `notice` ile.
- İndeks: `state/embedding-index.sqlite3` (0600), float32 vektörler, kayıt kimliği, içerik hash'i ve pasaj aralıkları; not metni, başlık, yol, istem ve istem vektörü saklanmaz. Sıralama `0,5 × not + 0,5 × en iyi pasaj`.
- Gizlilik: indeks ve sorgu anında Jev'in uzak kuralları (`remote_allowed()` ile aynı kural, test eşler), `daily/`, `receipts/`, `strict_exclude`, superseded, hassas yol ve sır taraması; sorguda en az 12 karakter, onay/ack istemleri ve sır eşleşmesi dışarıda.
- İşletim: `embedding-calls.jsonl` yalnız sayaç; istek başına 32 metin, aynı anda 4 indeks isteği, güncelleme başına en çok 32 istek ve 30 saniye, günde en çok 2.000 istek; sorgu zaman aşımı 2 s.

## Kullanıcı kararıyla yapılan kapsam değişikliği

İlk tasarımda ikinci bir `local` sağlayıcı (loopback `/v1/embeddings`, anahtarsız) vardı. Kullanıcı OpenRouter'ı tek sağlayıcı olarak seçti: `local` sağlayıcı, `--base-url`, loopback adres işleme ve sahte loopback sunucu testleri yazılmadı. Yerel sağlayıcı için gizlilik sorusu (yalnız `remote_allowed: false` notlar yerelde embed edilebilir mi) bu yüzden geçersiz; tek kural seti Jev'in uzak kurallarıdır.

## Riskler

- **Veri yolu.** Uygun not metni (indeks kurulurken ve not değiştikçe) ve hook'ta Jev'in değerlendirebileceği her istem OpenRouter'a, oradan model sağlayıcısına (2026-12-02'de Parasail veya DeepInfra) gider. Jev açıkken istem zaten Jev'e gidiyordu; embedding bunu ikinci bir şirketin ikinci bir uç noktasına taşır.
- **Gecikme kuyruğu.** Embedding uç noktasının gecikmesi dönemsel olarak uzuyor (aynı gün ölçümde çoğunlukla 0,45-0,9 s, yavaş dönemde tekil istekler 5,9 s'ye kadar). Zaman aşımında o tur bugünkü davranışa döner; hook duvar saati Jev'in tek başına süresinden belirgin uzundur. Ayrıntı ve sayılar EMBEDDING.md'de.
- **Eşikler ve model.** Kurtarma eşiği 0,60 ve sıralama ağırlığı tek modelde (bge-m3), tek yazarın sentetik Türkçe kasasında ölçüldü. Başka model seçilebilir ama ölçülmedi.
- **Ölçek.** Kaba kuvvet saf Python: ~20.000 vektörde yükleme + puanlama ~0,3 s (bu makine) ve hook'un bütçesinden doğrudan düşer.
- **Elle `context --jev`.** Havuz 16 kartla sınırlı kaldı; embedding açıkken sözcük adaylarının bir kısmı (9.-16.) embedding adaylarına yer bırakır.

## Kapsam dışı

Yerel/loopback embedding sağlayıcısı (kullanıcı kararı: yalnız OpenRouter). OpenRouter sağlayıcı yönlendirme parametreleri. Embedding puanıyla Jev'siz teslim. İstem vektörü önbelleği (gizlilik). Yaklaşık en yakın komşu, int8 nicemleme, numpy hızlandırma, kalıcı yardımcı süreç. Jev eşiklerinin veya sorularının değiştirilmesi. Kullanıcı rehberi (ayrı iş).

## Geri alma planı

- Sürümü değiştirmeden: `beyin.py embedding off` (ağ ve indeks erişimi durur) veya acil kapatma. `embedding-index.sqlite3`, `embedding-index.lock` ve `embedding-calls.jsonl` türetilmiş veridir, silinebilir.
- Önceki sürüme dönüş: önceki sürüm bu dosyaların hiçbirini okumaz. Bu dalın değişiklik öncesi koduyla (`git worktree`, HEAD `b10c7ae7`) denendi: bu dalın yazdığı `embedding.json`, dolu indeks, kilit ve çağrı kaydı bulunan bir state ile aynı state'in bu dosyalar olmadan kopyası, eski `doctor`, `jev status`, `context` (projeli ve projesiz), `sync`, `state-compact --dry-run` ve eski `auto_context`/`advise_context` (sahte Jev) yollarında birebir aynı çıktıyı ve aynı Jev isteklerini verdi; eski kod yeni dosyalara dokunmadı.
- Yayımlanmış bir release ZIP'iyle tam paket geri dönüş denemesi yapılmadı (taban ZIP yerelde yok).
