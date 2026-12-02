# İsteğe bağlı embedding aday kaynağı

Yerel arama bir notu ancak istemle ortak sözcük taşıyorsa bulur. "Deploy sonrası eski sürüme nasıl dönerim" diye soran kullanıcı, içinde "geri alma" yazan notu alamaz. Embedding aday kaynağı notları ve istemi bir embedding modeliyle vektöre çevirir; böylece hiç ortak sözcüğü olmayan not da **aday** olarak bulunabilir.

Eklenti **varsayılan kapalıdır**, ayrı bir anahtarla açılır ve bir **OpenRouter anahtarı** (`OPENROUTER_API_KEY`) ister. Açıkken uygun not metni ve uygun istemler OpenRouter'a gönderilir (aşağıda ayrıntılı). Çevrimdışı bir seçenek yoktur. `embedding.json` ve daha önce kurulmuş bir indeks dosyası (`embedding-index.sqlite3`) yoksa modül içe aktarılmaz; hook, `context`, `sync` ve `doctor` bugünkü gibi çalışır, çıktılarına yeni alan eklenmez. Tek istisna `doctor`'dur: acil kapatma açıksa (`embedding.disabled` dosyası veya `BEYIN_EMBEDDING_DISABLE=1`) modülü yalnız durumu göstermek için yükler. Değişkenin `1` dışındaki değerleri (`0`, boş, `false`) ayar sayılmaz; Jev'in `BEYIN_JEV_DISABLE` acil kapatması da yalnız `1` değerine uyar.

Tasarım kararı ve geri alma: [decisions/embedding-candidates.md](decisions/embedding-candidates.md).

## Neden Jev'e bağlı

Embedding puanı "konuca yakın" ile "cevabı içeriyor" arasını ayıramıyor. 95 notluk sentetik ölçümde, ilgisiz istemlerin en çok %25'ine not veren embedding eşiği, konuca yakın ama kasada cevabı olmayan istemlerin (ör. "doğum izni kaç hafta veriliyor") %56'sına yine not verdi; 15 farklı kapı sinyali bu boşluğu kapatmadı. Aynı adaylar [Jev danışmanına](JEV.md) sorulunca ilgisiz istemlerde susma mümkün oldu.

Bu yüzden her turdaki hook'ta embedding **yalnız aday üretir**: anlamla bulunan notlar Jev `auto_context`'in gevşek aday havuzuna girer ve yalnız Jev puanı kurtarma eşiğini (0,60) geçerse bağlama eklenir. Kapı, eşikler ve teslim kuralı Jev'in bugünkü kodudur; embedding hiçbir notu kapısız teslim etmez.

## Komutlar

```sh
export OPENROUTER_API_KEY=...            # ya da embedding.json içinde env_file
python beyin.py embedding status
python beyin.py embedding shadow
python beyin.py embedding on
python beyin.py embedding off           # indeks dosyası kalır (aşağıda)
python beyin.py embedding off --purge   # indeks dosyasını da siler
python beyin.py sync                     # indeksi kurar / günceller
```

Kaynak depodan aynı komut: `python scripts/beyin_v3.py --vault /yol/kasa --state /yol/state embedding status`.

- `status` yalnız okur; `off|shadow|on` ayarı yazar ve `"changed": true` döndürür. Komut anahtar kabul etmez ve yazdırmaz; `status` yalnız değişkenin adını (`key_variable`) ve var olup olmadığını (`key_present`) gösterir.
- `--provider openrouter` tek geçerli değerdir (dosya biçimi ileride büyüyebilsin diye seçenek durur). `--model` OpenRouter model adı alır, varsayılan `baai/bge-m3`; başka bir model kabul edilir ama **ölçülmemiştir** ve modeli değiştirmek indeksi baştan kurdurur.
- Ayar dosyası `state/embedding.json`; komut tek yazıcıdır, 0600 izinle atomik yazar. Dosya bozuksa komut hata verir ve dosyaya dokunmaz; embedding kapalı sayılır. Sağlayıcı her zaman açıkça yazılır: `{"mode":"on","provider":"openrouter"}`. Bu sürümün tanımadığı bir sağlayıcı adı (`provider_unknown`) da kapalı demektir.
- Elle eklenebilen ileri anahtarlar ve varsayılanları: `model` (`baai/bge-m3`), `env_file` (mutlak yol, en çok 64 KB; daha büyük dosya okunmaz ve anahtar yok sayılır), `query_timeout` (2,0 s, en çok 2,0), `index_timeout` (istek başına 20 s), `index_seconds` (bir güncellemenin duvar saati sınırı, 30 s; aşağıda), `max_calls_per_sync` (32 istek), `max_calls_per_day` (yerel takvim günü başına 2.000 istek, indeks + sorgu). Bilinmeyen anahtar dosyayı geçersiz yapar.
- Acil kapatma: `BEYIN_EMBEDDING_DISABLE=1` ortam değişkeni (yalnız `1` değeri sayılır) veya state dizinindeki `embedding.disabled` dosyası. Kayıtlı mod değişmez; `status` `mode: "off"`, `saved_mode` ve `kill_switch: true` gösterir.
- `embedding off` ayarı kapatır ama türetilmiş indeks dosyasını silmez: çıktıdaki `index_file` dosyanın kalıp kalmadığını (`kept`) ve silme komutunu (`next`) söyler. Kalan indeks artık güncellenmez ve sorgulanmaz; yalnız silinen veya artık uygun olmayan notların vektörleri her `sync` ve bakım işçisinde ağsız temizlenir. `embedding off --purge` dosyayı hemen siler (`--purge` yalnız `off` ile kabul edilir; bir güncelleme indeksi yazarken `index_busy` ile reddedilir).

### Modlar

| Mod | Ağ / indeks | Hook | `context --jev` | `context --embedding` |
| --- | --- | --- | --- | --- |
| `off` | yok | bugünkü gibi | bugünkü gibi | `embedding_off` teşhisi, sonuç yok |
| `shadow` | indeks kurulur, istemler embed edilir | sonuç, Jev isteğinin gövdesi ve Jev'in zaman sınırı değişmez; Jev embedding'i beklemez. Embedding sorgusu Jev'le aynı anda çalışır; Jev cevap verdikten sonra hook en çok embedding'in kendi zaman sınırı kadar (hook süresi sınırını aşmadan) bekler ve havuza kaç notun gireceğini sayaç olarak yazar | havuz değişmez, sayaç yazılır | `embedding_shadow` teşhisi, sonuç yok |
| `on` | aynı | anlamla bulunan notlar Jev'e aday olur | Jev çağrılabiliyorsa aynı, elle havuza katılır | kapısız anlamsal sonuçlar |

### Hook ne zaman etkilenir

Embedding her turdaki hook'u **yalnız** şu koşulların hepsi varken etkiler; aksi halde hook bugünkü gibi çalışır ve **hiç embedding çağrısı yapmaz** (sonucu kullanılamayacak bir istek gönderilmez):

- Jev `on` modunda ve `auto_context` açık (`beyin.py jev on --enable auto_context`); gölge modda Jev teslimi değiştirmediği için embedding sorgusu da yapılmaz,
- Jev sağlayıcısının eşik satırı ölçülmüş (`verified`; TypeSafe ve OpenRouter evet, Laya hayır),
- Jev anahtarı ve `OPENROUTER_API_KEY` var, acil kapatmalar kapalı, `context_mode` `turn`,
- istem en az 12 karakter, onay/ack değil ("tamam devam et") ve yerel sır taramasına takılmıyor,
- sıkı (strict) eşleşmeler 8 kartlık havuzu doldurmamış, indeks bu modelle dolu ve günlük bütçe yetiyor.

`embedding status` ve `doctor` embedding açık ama hook'ta etkisizse bunu nedeni ve düzeltme komutuyla söyler (`hook_effect.reason`: `jev_not_configured`, `jev_off`, `jev_shadow`, `auto_context_disabled`, `jev_thresholds_unverified`, `jev_key_missing`, `context_mode_not_turn`, `embedding_key_missing`, `jev_kill_switch`, `jev_config_invalid`).

### Hook'ta ne olur

1. Jev'in `auto_context` yolu başlarken istem bir iş parçacığında embed edilir; bu sırada yerel sözcük adayları toplanır.
2. İndeksteki notlar `0,5 × bütün-not benzerliği + 0,5 × en iyi pasaj benzerliği` ile sıralanır. Yalnız Jev'in gevşek havuzuna zaten girebilecek notlar (aynı görünürlük, güven, tazelik, supersede, `daily/` ve `strict_exclude` kapıları, uzak gönderim kuralları ve sorgu anında yeniden sır taraması) aday olur; en çok 5 not.
3. Bu notlar gevşek havuza üçüncü bir liste olarak girer (`HOOK_ORDER`, aşağıda). Kart sayısı (8), kart başına metin sınırı (başlık + 600 karakter) ve Jev sorusu değişmez. Yalnız anlamla bulunan notun kartı, embedding'in en iyi bulduğu pasajdan kurulur.
4. Jev tek istekte puanlar; gevşek kayıt yalnız 0,60 ve üstünde eklenir. Yalnız `on` modunda Jev'in bekleme süresi, embedding'in harcadığı süre kadar kısalır: embedding en çok `min(query_timeout, kalan süre − 1 s)` bekler, Jev hook son tarihine (`başlangıç + 3,8 s − 0,3 s`) kadar kalan süreyi alır; hook'un 3,8 saniyelik bütçesi aşılmaz. `shadow` modunda Jev hiç beklemez ve süresi kısalmaz (yukarıdaki tablo).
5. Embedding çağrısı zaman aşımına uğrar, hata verir veya bütçe dolmuşsa o tur bugünkü gibi (yalnız sözcük adaylarıyla) devam eder; kayda teşhis kodu yazılır. İndeks okunamazsa (ör. `sqlite3.OperationalError`), bir vektör bozuksa veya embedding yolunda başka bir hata olursa da yalnız embedding adayları kaybedilir: Jev o turda sözcük adaylarını yine puanlar (`index_unreadable` veya `auto_context_degraded` kaydı).

### Elle aramalar

- `beyin.py context "<soru>" --project P --jev`: embedding `on` iken ve Jev gerçekten çağrılabiliyorsa (mod `off` değil, acil kapatma yok, `context` özelliği açık, sağlayıcının anahtarı var) istem bir kez embed edilir, bu proje ve kitledeki en çok 8 not elle havuza sözcük adaylarıyla dönüşümlü katılır (havuz yine en çok 16 kart). Kartlar ve puanlama `context --jev`'in bugünkü kuralıdır (notun ilk 800 karakteri). Jev çağrılamıyorsa istem embed edilmez ve komut indeksi ağa çıkarak güncellemez; yalnız uygunluğunu yitiren notların vektörleri yerelde silinir (`embedding_index.code: network_not_requested`).
- `beyin.py context "<soru>" --embedding`: kullanıcının açıkça istediği **kapısız** anlamsal arama. Yerel kayıtlar (`records`) değişmez; ek `embedding` alanında `gated: false`, bir uyarı (`notice`) ve en çok 10 sonuç döner: kimlik, başlık, kaynak, hash, puan, not ve pasaj benzerliği, en iyi pasajın başlığı ve en çok 600 karakterlik kesiti. Bu sonuçlar Jev'den veya sözcük eşleşmesinden geçmez; en yakın notlar cevap içermese de listelenir. `--jev`, `--list`, `--no-sync` ve `--also` ile birlikte kullanılamaz. `embedding.json` yoksa yalnız `embedding_not_configured` teşhisi döner, ağa çıkılmaz. İnsan çıktısında (kurulu `beyin.py` ile terminalde) yerel kayıtların ardından "Anlamsal sonuclar (embedding, kapisiz)" bloğu gelir: her sonucun başlığı, kaynağı, pasaj başlığı, puanı ve kesiti, sonuçların Jev veya sözcük eşleşmesinden geçmediği notu ve sonuç yoksa nedeni (teşhis ve ipucu). Yerel eşleşme yoksa ilk satır "Sozcukle eslesen kaynak bulunamadi." olur.

## İndeks

- Dosya: `state/embedding-index.sqlite3` (0600, şema 2). Türetilmiş veridir, her an silinebilir; bir sonraki güncelleme yeniden kurar. İçinde vektörler (float32), kayıt kimlikleri, içerik hash'leri, pasaj aralıkları ve indeksin vektör boyutu vardır; **not metni, başlık, dosya yolu, istem veya istem vektörü saklanmaz**. İstem vektörleri hiç önbelleğe alınmaz. Bu dalın önceki bir derlemesinin yazdığı şema-1 dosyası ilk güncellemede silinip yeniden kurulur.
- Her uygun not için bir bütün-not vektörü (`başlık + metin`, en çok 6.000 karakter) ve not birden çok bloksa motorun kendi pasaj blokları (`beyin_v3_passage.split_blocks`, ~900 karakter, başlık yoluyla) için birer vektör, **not başına en çok 31 pasaj** (`MAX_PASSAGES`; bütün-not vektörüyle birlikte en çok 32 metin, yani tek istek). Daha uzun bir notun ilk 31 pasajı vektörlenir; geri kalanı (~28.000 karakterden sonrası) yalnız sözcük aramasıyla bulunur. `embedding status` bu notları `index.capped_notes` ve `capped_reason` ile sayar. Tek bloklu notta ayrı pasaj vektörü yoktur; pasaj puanı not puanıdır.
- Artımlı: içerik hash'i (başlık, metin, kaynak, blok parametreleri, pasaj sınırı) değişmeyen not hiç istek harcamaz. Değişen notun eski vektörleri hemen silinir (not o arada sözcük aramasıyla bulunur) ve yeniden embed edilir. Satırları indeksin boyutuyla uyuşmayan (bozuk veya eksik yazılmış) bir not sorguda hiç karşılaştırılmaz ve sonraki güncellemede değişmiş sayılıp yeniden embed edilir. Sağlayıcı, model veya uç nokta değişirse indeks boşaltılıp yeniden kurulur.
- Temizleme ağsızdır: silinen, superseded olan veya artık uygun olmayan (`private`, `remote_allowed: false`, `sensitivity: sensitive`, hariç tutulan veya hassas bir klasöre taşınan, sır taramasına takılan) notun vektörleri, indeks dosyası olan her güncellemede silinir; embedding `off` olsa, acil kapatma açık olsa veya anahtar olmasa da. Sorgu anında aynı kurallar ayrıca yeniden uygulanır, bu yüzden bayat bir indeks bile böyle bir notu Jev'e göndermez.
- Ne zaman güncellenir: `beyin.py sync`; embedding açıkken `context --embedding`; embedding açık ve Jev çağrılabiliyorken `context --jev`; ve hook'un hiç beklemediği arka plan bakım işçisi (`Stop`, `PostToolUse` gibi olaylardan sonra; `embedding.json` veya indeks dosyası varken). `SessionStart`/`UserPromptSubmit` işçisinde güncellenmez: hook o işçiyi bekler. `beyin.py recover-views` görünümleri onarır; indeks için yalnız ağsız temizlemeyi yapar, yeni not embed etmez (`code: network_not_requested`).
- Sıra ve ilerleme: bekleyen notlar en kısadan uzuna sıralanır ve isteklere bütün olarak paketlenir (bir not iki isteğe bölünmez); her biten istek hemen yazılır. Böylece uzun bir not kendinden sonraki notları bekletemez ve her güncellemede aynı metinleri yeniden göndermez.
- Sınırlar: istek başına 32 metin, aynı anda en çok 4 istek, güncelleme başına en çok 32 istek. Bir güncellemenin duvar saati sınırı `index_seconds` (30 s): yeni bir istek turu ancak en az 1 s kalmışsa başlar ve istekleri bu sınırda zaman aşımına uğrar, bu yüzden güncelleme sınırı (iş parçacığı payı dışında) aşmaz. Günlük sınır aşağıda. İlk kurulum büyük bir kasada birkaç `sync` sürer; `sync` çıktısındaki `embedding_index.pending` kalan notları, `code` nedenini (`sync_budget_reached`, `deadline_reached`, `daily_budget_exhausted` veya bir HTTP hatası) söyler; `embedding status` son güncellemeyi `last_24h.last_index_update` ile gösterir. `http_requests` gönderilen istekleri (başarısızlar dahil), `failed_requests` bunların başarısız olanlarını sayar; gönderilmeyen (anahtar yok, bütçe dolu) istek sayılmaz. İstek başarısız olursa o güncelleme biter, bitmiş notlar korunur; `sync` hiçbir zaman bu yüzden başarısız olmaz.
- Günlük bütçe: `max_calls_per_day` (2.000) yerel takvim günü başına bütün istekleri (indeks + sorgu, başarısızlar dahil) sayar. Sayaç `embedding-budget.json` dosyasındadır (`{"day": "YYYY-MM-DD", "calls": n}`, 0600); her istek gönderilmeden önce `embedding-budget.lock` kilidi altında okunup atomik olarak yeniden yazılır. Eşzamanlı hook turları, indeks iş parçacıkları ve komutlar bu yüzden sınırı aşamaz (aşım payı 0 istek). Kilit 0,5 s içinde alınamaz veya dosya yazılamazsa istek gönderilmez (`budget_unavailable`). `embedding status` bugünkü sayacı `budget_today` ile gösterir.

## Ne gönderilir, ne zaman

| Ne | Ne zaman | Nereye |
| --- | --- | --- |
| Uygun notun başlığı ve metni (bütün not, en çok 6.000 karakter) ve pasajları | indeks kurulurken ve not değiştikçe | `POST https://openrouter.ai/api/v1/embeddings` |
| İstem (en çok 2.000 karakter) | hook turu (yalnız yukarıdaki koşullarda), `context --jev` ve `context --embedding` (embedding açıkken) | aynı uç nokta |

Uç nokta sabittir; yönlendirme (redirect) reddedilir; tanımlı HTTPS proxy, Jev'in uzak çağrıları gibi kullanılır. OpenRouter isteği bir model sağlayıcısına iletir (2026-12-02'deki ölçümde Parasail veya DeepInfra); iki şirketin veri politikası birlikte geçerlidir. Jev açıkken istem zaten Jev'e gidiyordu; embedding istemi ikinci bir uç noktaya taşır.

## Gizlilik kuralları

Uzak gönderim kuralları Jev'inkilerle aynıdır (`beyin_v3_jev.remote_allowed`, test aynı kuralı eşler), hem indeks hem sorgu anında:

- `private` notlar, `remote_allowed: false` ve `sensitivity: sensitive` kayıtlar gönderilmez,
- `daily/`, `receipts/` ve `retrieval.json` `strict_exclude` klasörleri, superseded kayıtlar, hassas klasör adları (`sifre`, `vergi` vb.), güvenilmeyen ve kaynağı değişmiş kayıtlar gönderilmez,
- başlık veya metni yerel sır taramasına takılan not gönderilmez ve sorgu anında yeniden taranır,
- istem 12 karakterden kısaysa, yalnız onay/ack sözcükleri taşıyorsa, sır taramasına takılıyorsa veya sentetik bir istemse (arka plan görev bildirimi gibi) gönderilmez.

Sır taraması bütün hassas bilgileri tanıma garantisi değildir.

## Çağrı kaydı

Her istek state dizinindeki `embedding-calls.jsonl` dosyasına tek satırlık sayaç yazar: amaç (`index`/`query`), yol (`hook`, `jev_context`, `context`, `index`), metin sayısı, HTTP istek sayısı, hata kodu, gecikme, token ve OpenRouter'ın bildirdiği ücret (`cost`). Hook ve elle havuz için ayrıca aday, gönderilen ve kurtarılan not sayıları; indeks güncellemeleri için biten, bekleyen, silinen ve pasaj sınırına takılan not sayıları. İstem, not metni, vektör, kimlik ve anahtar yazılmaz. Dosya 512 KB'ı aşınca bütçe kilidi altında `embedding-calls.jsonl.1` adına taşınır (öncekinin yerine); yeni satırlar boş bir dosyaya yazılır, aynı anda yazılan bir satır iki dosyadan birine düşer, kaybolmaz. `embedding status` ve `doctor` son 24 saati iki dosyadan özetler. Günlük bütçe bu kayıttan **sayılmaz** (yukarıda, `embedding-budget.json`).

## Ücret

OpenRouter her cevapta `usage.cost` bildirir; değer kayıtta `cost` olarak durur. 2026-12-02'de `baai/bge-m3` 1 milyon giriş token'ı için yaklaşık 0,01 USD idi (tek kısa istem 11 token, 1,1e-7 USD). Ölçümde: 102 notluk kasanın ilk indeksi (401 metin, 13 istek) yaklaşık 0,0002 USD; hook turu başına embedding 1,5e-7 USD, aynı turdaki Jev isteği 9,5e-5 USD. Embedding'in maliyeti Jev'in yanında ihmal edilebilir; asıl bedel gecikme ve verinin ikinci bir uç noktaya gitmesidir. Ödeme ve harcama sınırı OpenRouter hesabındadır; 402 (`http_payment_required`) ve 403 yerel sonuca düşer.

## Ölçüm

> **Bu bölümdeki sayılar inceleme düzeltmelerinden önceki koddan ölçüldü** (dal HEAD `eb1a557e`). Düzeltmeler (karar notunda "İnceleme düzeltmeleri") `on` modunda sıralamayı, kartları ve teslim kuralını değiştirmez; bu kasada pasaj sınırına (31) takılan not yoktu. Değişen davranışlar: (c) gölge modu artık Jev'i bekletmez ve süresini kısaltmaz (aşağıdaki (c) süreleri eski davranıştır), günlük bütçe ayrı sayaçtan sayılır, indeks en kısa notlardan başlar. Düzeltmelerden sonra (d) hook yolu yalnız tune yarısında yeniden ölçüldü: 57/70 doğru@1, kayıt gelen kontrol 0/17 (tek koşu; [karar notu](decisions/embedding-candidates.md), "Deney"). Validate yarısı ve tam tablo yeniden ölçülmedi.

Ölçüm (2026-12-02, canlı OpenRouter, tek koşu). Bu daldan üretilen release ZIP'i yönlendirilmiş bir ev dizininde temiz kuruldu; `beyin-retrieval-eval` deposunun yalnız geliştirme setleri (`paraphrase_v2_dev`: 105 sentetik Türkçe not, 30 niyet × 5 ifade = 150 soru; `controls_v2_dev`: 32 ilgisiz istem) gerçek Markdown dosyası olarak yazılıp `beyin.py sync` ile indekslendi. Sorular kurulumun yazdığı `UserPromptSubmit` hook komutundan (Claude Code gibi) ve kurulu `beyin.py context` komutundan soruldu. Jev: OpenRouter, `~typesafe/jev-latest` (cevap veren `typesafe/jev-1.14-20261014`). Her yapılandırmadan önce Jev önbelleği silindi. Hedefi `daily/` olan 5 soru ayrı sayıldı (hook onları tasarım gereği teslim etmez); aşağıdaki 145 teslim edilebilir sorudur. Betik ve ham veri: `beyin-retrieval-eval/engine_runs/embedding_e2e.py`, `embedding-e2e-dev.json`.

| Yapılandırma / yol | İlk kayıt doğru (145) | Yalnız yanlış not | Boş | Tune / validate doğru (70 / 75) | Kayıt gelen kontrol (32): everyday / agent / near_miss | Ortanca / p95 süre |
| --- | --- | --- | --- | --- | --- | --- |
| (a) her şey kapalı, hook | 63 | 23 | 57 | 28 / 35 | 5 (1 / 0 / 4) | 330 / 343 ms |
| (b) Jev on + `auto_context`, embedding yok, hook | 75 | 6 | 64 | 32 / 43 | 2 (0 / 2 / 0) | 883 / 1.162 ms |
| (c) Jev on, embedding `shadow`, hook | 75 | 6 | 64 | 32 / 43 | 2 (0 / 2 / 0) | 1.638 / 2.867 ms |
| **(d) Jev on, embedding `on`, hook** | **125** | **2** | **17** | **56 / 69** | **2 (0 / 2 / 0)** | **1.587 / 2.771 ms** |
| (e) embedding `on`, Jev kapalı, hook | 63 | 23 | 57 | 28 / 35 | 5 (1 / 0 / 4) | 352 / 360 ms |
| (b) `context --project eval --jev` | 80 | 8 | 57 | 38 / 42 | 3 (0 / 3 / 0) | 816 / 1.201 ms |
| (d) `context --project eval --jev` | 134 | 2 | 8 | 66 / 68 | 3 (0 / 3 / 0) | 1.756 / 2.926 ms |
| (d) `context --embedding` (kapısız sonuçlar) | 126 | 6 | 1 | 55 / 71 | 31 (11 / 10 / 10) | 982 / 2.160 ms |

İfade başına ilk kayıt doğru (29'ar soru):

| Yapılandırma / yol | lexical | inflected | partial | para_a | para_b |
| --- | --- | --- | --- | --- | --- |
| (a) hook | 29 | 29 | 5 | 0 | 0 |
| (b) hook | 29 | 29 | 17 | 0 | 0 |
| (d) hook | 29 | 29 | 23 | 22 | 22 |
| (b) `context --jev` | 29 | 28 | 23 | 0 | 0 |
| (d) `context --jev` | 29 | 28 | 26 | 26 | 25 |
| (d) `context --embedding` | 29 | 29 | 22 | 24 | 22 |

- **(e) = (a); (c) bu koşuda (b) ile aynı sayıları verdi ama o kodda genel olarak (b)'ye eşit değildi.** (e)'de hook (a) ile soru ve kontrol başına birebir aynı kayıtları verdi ve hiç embedding sorgusu yapmadı. (c)'de Jev isteğinin gövdesi (b) ile aynıydı, ancak ölçülen kod gölge modda embedding beklemesini Jev'den önce ekliyor ve Jev'in zaman sınırını o kadar kısaltıyordu (hook süresi (b)'nin neredeyse iki katı: 1.638 / 2.867 ms); yavaş bir embedding cevabı böylece Jev'i zaman aşımına düşürüp uygulanacak bir Jev sonucunu yerel sonuca çevirebilirdi. Bu inceleme bulgusu düzeltildi: gölge modda Jev beklemez ve zaman sınırı kısalmaz (test: `test_shadow_logs_and_changes_neither_the_request_nor_the_result`). Gölge mod 172 turda anlamla bulunan 406 notun havuza gireceğini kaydetti.
- **(d) hook:** başka sözcüklerle sorulan 58 sorunun (`para_a`, `para_b`) 44'ü çözüldü (faz 1'de 0). Yalnız yanlış not 6'dan 2'ye indi; kontrol istemlerindeki 2 kayıt (b) ile aynı iki ajan komutudur. 180 turda Jev 71 notu kurtardı (b: 18), bunların 42'si yalnız anlamla bulunan notlardı.
- **Günlük hedefli 5 soru:** hiçbir yolda hook doğru notu getirmez (tasarım). (d)'de 4'ünde kullanıcının diş tedavisi notu (`saglik-dis`) geldi; soru kedinin diş temizliği hakkında. Benchmark'ın Jev kapısında da aynı yanlış teslim (3/5) görülmüştü. (b)'de bu sayı 2'ydi.
- **İndeks:** 102 uygun not (3 not uygunluk kapısında elendi), 299 pasaj, 401 vektör, 1,9 MB; tek `sync`'te 13 istek, 10,9 s. Değişiklik yokken sonraki `sync` 37 ms, 0 istek.
- **Çağrılar ve süre:** (d)'de hook turu başına 1 embedding + 1 Jev isteği. Hook'ta 180 embedding sorgusunun 8'i 2 s sınırında zaman aşımına uğradı (o turlar sözcük adaylarıyla devam etti); başarılı sorguların gecikmesi ortanca 740 ms, p95 1,78 s (bütün yollar). Jev `auto_context` ortanca 444 ms, p95 679 ms. Hook duvar saati ortancası 0,88 s'den 1,59 s'ye, p95 1,16 s'den 2,77 s'ye çıktı.
- **Harcama (bu koşu):** Jev 0,163 USD (hook ve `context --jev`), embedding 0,0005 USD. Çalışma dizinindeki 2.271 dosyanın hiçbirinde anahtar yoktu; gerçek ev dizini değişmedi.

**Benchmark'la karşılaştırma ve teşhis.** Benchmark'ın bağımsız harness'i (embedding ilk 5 → tek Jev isteği) motorun eşikleriyle (kapı 0,25, kurtarma 0,60) %92 doğru@1, %0 gürültü ölçmüştü (tune %93, validate %92). Ürün yolu (d) hook'ta %86 (validate %92, tune %80), gürültü 2/32. Tune yarısında fark büyük. (d) hook'taki 20 ıska:

Neden teşhisi, tune seçim kurulumunda `jev-audit on` ile aynı soruların yeniden sorulmasıyla yapıldı (kart puanları, konu kapısı); yalnız tune sorularını kapsar ve ayrı bir koşudur.

- 3 soruda hedef hiç karta girmedi (`retro-aksiyon/para_a,para_b`, `backend-mulakat/para_b`): embedding ıskası. Benchmark'ta da `retro-aksiyon` ve `backend-mulakat/para_b` hedefi embedding'in ilk 5'inde değildi.
- 5 soruda hedef karttaydı ama Jev düşük puan verdi (`pgmain-saklama/para_a` 0,27, `ios-kademeli/partial` 0,27, `kobi-sikayet/partial` 0,06 ve yerine kardeş not geldi, `kobi-sikayet/para_b` 0,51, `marmara-indirim/para_b` 0,13). Motorun `auto_context` sorusu "notu açmak isteğe gerçekten yardım eder mi" diye sorar; benchmark'ın seçtiği `contains` sorusu ("not istenen bilgiyi içeriyor mu") bunların bir kısmını çözüyordu. Aynı benchmark motorun sorusu için tune'da t=0,52'yi seçmişti, motor 0,60 kullanır. Soru veya eşik değiştirmek embedding açmayan kullanıcıların Jev davranışını da değiştirirdi; tune'da tek tek sorular dışında bir kazanç gösterilemedi, değiştirilmedi.
- 2 soruda embedding sorgusu 2 s sınırında zaman aşımına uğradı (`retro-aksiyon/partial`, `izin-devir/para_a`).
- 3 soru `monstera` (validate): Jev "deve tabanı" ile "monstera" eşdeğerliğini kurmuyor; benchmark'ta da aynı.
- 3 soru embedding'den bağımsız: strict bir hedef Jev'in 0,2 puanıyla düştü (`10k-kahvalti/partial`, faz 1 davranışı), bir istem companion açılış yoluna düştü (`marmara-indirim/para_a`, `auto_context` çalışmaz), bir kardeş not karışıklığı (`fiyat-2025/para_b`, 2026 notu önde).
- 4 soru teşhis edilmedi (`eksi-maya-su/para_a,para_b`, `ingiltere-dokum/para_a` validate; `marmara-indirim/partial`). Benchmark'ta `eksi-maya-su/para_b` hedefi embedding'in ilk 5'inde değildi.

Bu tek bir koşudur; Jev ve embedding uç noktası her seferinde biraz farklı cevap ve gecikme verir. Tune seçimi koşusu ile bu koşu arasında aynı tune sorularında sonuç 53'ten 56'ya değişti (sorgu zaman aşımı 1,5 s'den 2,0 s'ye çıktı).

## Parametreler

Ölçüme göre seçilen her değer, benchmark belgeleriyle aynı bölme kuralıyla yalnız **tune** yarısında seçildi: niyet kimlikleri sıralanır, çift sıradakiler tune, tek sıradakiler validate; kontroller her grupta dosya sırasıyla. Tune: 15 niyet (70 teslim edilebilir soru + 5 günlük hedefli), 17 kontrol. Validate yalnız doğrulamak için okundu.

| Parametre | Değer | Dayanak |
| --- | --- | --- |
| `NOTE_WEIGHT` | 0,5 | Benchmark "Tur 2" (R4-R7): tune + v1 + uzun not setinde 0 / 0,25 / 0,5 / 0,75 / 1 → 55+98+95 / 56+98+97 / 57+98+98 / 57+97+95 / 58+97+86; validate 71'e 68 ile doğruladı. Motorda yeniden ayarlanmadı. |
| `HOOK_ORDER` | `meaning_block` | Kurulu ürün, (d) yapılandırması, yalnız tune; üç sıra aynı kurulumda istem başına dönüşümlü (API'nin yavaş dönemi üçünü aynı etkilesin diye). Doğru@1: `lexical_first` 48, `meaning_first` 51, `meaning_block` 53 / 70; kayıt gelen kontrol 1 / 0 / 0 (17'de). Embedding cevabı zamanında gelen turlarda 41/55, 47/58, 47/56. Bu koşuda sorgu zaman aşımı fiilen 1,5 s idi (aşağıda). |
| `HOOK_POOL` | 5 | Benchmark'ın Jev kapısı K=5 ile ölçüldü; motorda ayrıca denenmedi. |
| `query_timeout` | 2,0 s | Tune koşusunda 1,5 s'lik sınırda 270 sorgunun 43'ü (%16) zaman aşımına uğradı; zaman aşımı olan turların yarıdan fazlası hedefi kaçırdı. 2,0 s hook bütçesinin Jev'e en az 1 s bıraktığı üst sınırdır. Yalnız embedding açık kurulumları etkiler. |
| `INDEX_CONCURRENCY`, `max_calls_per_sync`, `index_seconds` | 4, 32, 30 s | İlk tune koşusunda (tek istek, güncelleme başına 8 istek) ilk `sync` 102 notun yalnız 62'sini 25 s'de indeksledi ve tune hedeflerinin 30'u indekste yoktu; o koşu bu yüzden seçimde kullanılmadı. Yeni değerlerle aynı kasa tek `sync`'te 7,0 s'de (13 istek, 401 metin) indekslendi. Ölçülerek değil, tek koşu gözlemiyle seçildi. |
| `MAX_PASSAGES` | 31 | Ölçülmedi; tasarım sınırı: bütün-not vektörüyle bir not en çok 32 metin, yani tek istek olur ve her güncelleme en az bir notu bitirir (inceleme bulgusu 1). Dev kasasında 31'i aşan not yok. |
| `MIN_INDEX_REQUEST` | 1 s | Ölçülmedi; bir istek turunun anlamlı bir zaman aşımıyla başlayabilmesi için alt sınır. |
| Kurtarma eşiği, konu kapısı, Jev sorusu | değişmedi (0,60 / 0,25 / `auto_context` sorusu) | Yukarıdaki teşhis. Yalnız anlamla bulunan kartlara benchmark'ın `contains` sorusunu sorup kurtarmayı ona uygulamak (eşik 0,60 / 0,45 / 0,30) tune'da denendi: dört varyant da 57/70, kontrol 0/17, değişen soru 0; düşük puanlı ıskaların hedefleri çoğunlukla sözcükle bulunmuş kartlardı. Benimsenmedi, kod geri alındı ([karar notu](decisions/embedding-candidates.md), "Deney"). |

## Sınırlar

- **Ölçek.** Puanlama saf Python, kaba kuvvettir ve hook'ta embedding cevabından sonra çalışır. Sentetik 1.024 boyutlu vektörlerle geliştirme makinesinde (macOS) indeks yükleme + puanlama ortancası: ~400 vektör 7 ms (DB 1,9 MB), ~2.000 vektör 34 ms (9,3 MB), ~20.000 vektör 337 ms (93 MB) (Python 3.14; 3.12'de 6 / 30 / 302 ms; betik ve ham veri `beyin-retrieval-eval/engine_runs/embedding_scale.py`, `embedding-scale-3.*.json`). Birkaç yüz nota (~2.000 vektör) kadar bu hook'ta önemsizdir. ~20.000 vektörde 0,3 s doğrudan Jev'in süresinden düşer ve yavaş bir embedding cevabıyla birleşince tur bütçeye sığmaz; o ölçekte sırasıyla: vektörleri int8'e nicemleyip not başına tek blob tutmak, puanlamayı hook'tan önce tamamlanan bir ön filtreyle (ör. yalnız gevşek havuza girebilecek notlar) daraltmak, vektörleri bellekte tutan kalıcı bir yardımcı süreç; numpy veya yaklaşık en yakın komşu kitaplığı ise yalnız isteğe bağlı olabilir (sıfır bağımlılık ilkesi).
- **Tek model, tek dil, sentetik kasa.** Bütün ölçümler bge-m3, tek yazarın Türkçesiyle yazılmış 95 bilgi notu + 10 günlük notu, 30 niyet ve 32 kontrol istemi üzerindedir. Gerçek kasada (binlerce not, kod, tablo, karışık dil) isabet daha düşük, kardeş not karışıklığı daha sık olabilir.
- **Günlük notlar.** Hedefi `daily/` olan sorular hook'ta hiçbir zaman teslim edilemez (motor kuralı); embedding bunu değiştirmez.
- **Elle havuz kartı.** `context --jev` kartları notun ilk 800 karakterini taşır; uzun notun derindeki cevabı için embedding'in seçtiği pasaj kullanılmaz (hook'ta kullanılır).
- **Pasaj bölme.** Motorun blokları (900/200) benchmark'ın ölçtüğü 700 karakterlik parçalardan biraz uzundur; fark ayrıca ölçülmedi.
- **Gecikme kuyruğu.** Embedding uç noktası dönemsel olarak yavaşlıyor; o dönemlerde turların bir kısmı zaman aşımına uğrar ve sözcük adaylarıyla devam eder.

## Sorun giderme

- **`status` "Hook üzerinde etkisi yok" diyor:** `hook_effect.reason` ve `fix` alanındaki komutu çalıştırın (çoğunlukla `beyin.py jev on --enable auto_context`).
- **İndeks boş veya `pending` azalmıyor:** `OPENROUTER_API_KEY` var mı (`embedding status` → `key_present`), günlük bütçe dolmuş mu (`budget_today.exhausted`), son güncellemenin nedeni (`last_24h.last_index_update.code`), son hatalar (`last_24h.codes`: `http_unauthorized`, `http_payment_required`, `http_rate_limited`, `deadline_exceeded`). Birkaç kez `beyin.py sync` çalıştırın.
- **Model değiştirdim, sonuçlar boş:** `index.matches_config: false` ise bir sonraki `sync` indeksi yeni modelle kurar; o zamana kadar embedding adayı yoktur.
- **Hook yavaşladı:** embedding `on` iken hook her uygun turda iki ağ isteğini art arda bekler (`shadow` modunda ikisi aynı anda çalışır). `last_24h.query_p95_latency_ms` yüksekse `query_timeout` düşürülebilir (zaman aşımında tur bugünkü gibi devam eder) ya da `embedding off`.
- **Tamamen kapatmak:** `beyin.py embedding off --purge` (ayarı kapatır ve indeksi siler) veya acil kapatma. Kalan dosyalar türetilmiş veridir ve elle silinebilir: `embedding-index.sqlite3`, `embedding-index.lock`, `embedding-budget.json`, `embedding-budget.lock`, `embedding-calls.jsonl`, `embedding-calls.jsonl.1`. `embedding.json` silinirse ama indeks kalırsa, `sync` ve bakım işçisi indeksi yalnız ağsız temizlemeye devam eder. Önceki sürüme dönüşte bu dosyalar okunmaz.
- **`budget_unavailable`:** bütçe sayacı kilitlenemedi veya yazılamadı (ör. salt okunur state); istek gönderilmez. State dizininin yazılabilir olduğunu kontrol edin.
