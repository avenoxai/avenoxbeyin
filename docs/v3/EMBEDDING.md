# Embedding gölge ölçümü (isteğe bağlı)

Beyin notları sözcükle arar: bir not ancak sorunuzla ortak sözcük taşıyorsa bulunur. Embedding, notları ve sorunuzu bir modelle sayı dizilerine (vektör) çevirip anlamca yakın olanları ortak sözcük olmadan da bulmaya yarar.

Bu sürümde embedding **yalnız ölçer, hiçbir şey teslim etmez**:

- **Varsayılan kapalıdır.** `beyin.py embedding shadow` çalıştırılmadıkça hiçbir dosya oluşmaz, embedding modülü yüklenmez, hiçbir şey gönderilmez. Ortamda `OPENROUTER_API_KEY` bulunması tek başına hiçbir şeyi değiştirmez.
- **İki mod vardır: `off` ve `shadow`.** `on` yoktur; komut satırı reddeder, elle yazılmış `"mode": "on"` geçersiz sayılır ve hiçbir şey gönderilmez.
- **Gördüğünüz bağlam değişmez.** Hook'un teslim ettiği bağlam, `context` çıktısı ve Jev'in isteği, kararı ve önbelleği embedding kapalıyken neyse odur. Jev'in süre sınırı (`timeout_cap`) embedding'den önce hesaplanır ve aynıdır; Jev'in isteği sürerken hook sürecinde hiçbir embedding işi çalışmaz. Hook'un toplam süresine eklenen pay sınırlıdır (bkz. [Sınırlar ve gecikme](#sınırlar-ve-gecikme)); bu bir üst sınırdır, sıfır değildir.
- **Not metni yalnız elle indekslediğinizde gönderilir.** `embedding index --folder KLASÖR` önce ne gideceğini gösterir; `--apply PLAN_KİMLİĞİ` vermeden hiçbir not metni gönderilmez. Eşitleme (`sync`) ve arka plan işçileri indekslemez.

Karar kaydı: [decisions/embedding-candidates.md](decisions/embedding-candidates.md). Bakımcı koşulları: #1195.

## Gölge mod ne yapar

Gölge mod iki yerde ölçer:

1. **Hook turu.** Yalnız [Jev](JEV.md) `on` ya da `shadow` modunda ve `auto_context` açıkken, ve yalnız Jev'in **o turda istemi taşıyan bir ağ isteğini gerçekten gönderdiği** turlarda (kural aşağıda). Hook, Jev'in cevabı geldikten ve teslim edilecek bağlam kesinleştikten sonra turu ayrı, bağımsız bir sürece (`beyin_v3_embedding_index.py --measure-turn`) devreder ve **beklemez**. O süreç istemi embed eder, yerel indeksi tarar, adayları hook'un sözcük adaylarına uyguladığı kapsam süzgecinden geçirir ve yalnız **sayaçları** `embedding-calls.jsonl` dosyasına yazar. Hook çıktısına hiçbir şey eklenmez. Jev kapalıysa, `auto_context` kapalıysa veya Jev anahtarı yoksa hook hiç embedding isteği göndermez. `BEYIN_V3_NO_SPAWN=1` (arka plan işçilerini kapatan ayar) bu süreci de başlatmaz; o durumda hook turları ölçülmez.
2. **`beyin.py context "SORU" --embedding`.** Elle, Jev olmadan da çalışır. Kayıtlar `--embedding` olmadan dönenlerle aynıdır; altına yalnız sayaçlar eklenir (kaç aday, kaçı sonuçlarda, kaçı değil, ilk aday sonuçlarda mı). Aday kimlikleri ve başlıkları gösterilmez. `--jev`, `--list`, `--no-sync` ve `--also` ile birlikte kullanılamaz.

Hook turunda kaydedilen sayaçlar (not kimliği, başlık, metin veya istem yazılmaz):

| Alan | Anlamı |
| --- | --- |
| `outcome` | `measured`, `skipped` (ör. indeks yok, istem kısa, ölçüm süreci başladığında veya göndermeden hemen önce acil kapatma ya da `embedding off`), `degraded` (HTTP hatası, süre aşımı, sağlayıcı uyuşmazlığı, çok büyük cevap), `late` (sıralama ölçüm süresini aştı) |
| `candidates`, `compared` | Kapsam süzgecinden geçen embedding adayı sayısı (en çok 5) ve taranan vektör sayısı |
| `in_strict`, `in_jev_pool`, `new` | Adaylardan kaçı sözcükle kesin eşleşenlerde, kaçı Jev'e sunulan havuzda, kaçı hiçbirinde değil |
| `in_delivered`, `delivered`, `top1_delivered` | Kaçı gerçekten teslim edilen kayıtlarda; teslim edilen kayıt sayısı; ilk aday teslim edildi mi |
| `jev_mode`, `jev_verified`, `jev_judged`, `jev_accepted` | Jev'in modu, eşiklerinin doğrulanmış olup olmadığı, Jev'in bu turda zaten puanladığı adaylardan kaçının Jev `on` + doğrulanmış eşikle kabul edileceği |
| `latency_ms`, `rank_ms`, `cost`, `input_tokens`, `reported_provider` | Embedding isteğinin süresi, yerel sıralama süresi, OpenRouter'ın bildirdiği maliyet ve token, cevabı veren sağlayıcı |

Acil kapatma ve `embedding off` için kayıt kuralı: hook turunun başında zaten açıksa tur devredilmez ve satır yazılmaz (ölçüm açık değildir). Hook devrettikten sonra, ölçüm süreci başladığında veya istemi göndermeden hemen önce görülürse yalnız sayaç taşıyan bir `skipped` satırı yazılır (`code`: `embedding_kill_switch` ya da `embedding_off`); istem gönderilmez, satırda istem yoktur.

`jev_accepted` yalnız Jev'in **zaten** puanladığı adaylar için hesaplanır. Gölge mod Jev'e ek soru sormaz; Jev'in havuzunda olmayan embedding adayları (`new`) için Jev kararı ölçülmez. Ek Jev çağrısı yapmak Jev'in isteğini ve bütçesini değiştireceği için bu dilimde yoktur.

`beyin.py embedding status` son 24 saatin özetini verir: ölçülen tur, sorgu ve indeks istekleri, hatalar, sorgu süresinin ortancası ve p95'i, aday sayaçlarının toplamı (aday, Jev havuzunda, teslim edilende, yeni, Jev'in puanladığı, Jev'in kabul edeceği), OpenRouter'ın bildirdiği maliyet ve bugünkü istek sayısı. `--json` aynı alanları ve son `--apply` sonucunu verir.

## Ne, nereye, ne zaman gönderilir

| Ne | Nereye | Ne zaman |
| --- | --- | --- |
| Uygun her notun başlığı ve metni, birlikte en çok 6.000 karakter (not başına tek istek girdisi) | Seçilen uç nokta | Yalnız `embedding index --folder ... --apply PLAN_KİMLİĞİ` ile; yalnız seçilen klasörlerdeki, yalnız değişmiş veya yeni notlar |
| İstem, en çok 2.000 karakter | Seçilen uç nokta | Gölge modda, indeks varken: Jev'in istemi gerçekten gönderdiği hook turlarından sonra (kural aşağıda) ve `context --embedding` ile |
| `OPENROUTER_API_KEY` | Yalnız `openrouter.ai` (`Authorization` başlığı) | Uç nokta `openrouter` iken; yerel uç noktada anahtar okunmaz ve gönderilmez |

Gönderilmeyenler: notların yolu, kimliği, frontmatter'ı, proje adı, oturum bilgisi, Jev'in cevabı. İstekte yalnız `model`, `input` (metinler) ve OpenRouter için `provider` (sabitleme) alanı bulunur.

İstem şu durumlarda hiç gönderilmez: 12 karakterden kısaysa, yalnız onay sözcüklerinden oluşuyorsa ("evet tamam"), yerel sır taraması bir şey bulursa, indeks yoksa veya başka bir uç nokta/model için kurulmuşsa, günlük bütçe dolmuşsa veya bütçe dosyası okunamıyorsa, acil kapatma açıksa.

### Hook turunda istem ne zaman gider

Kural: embedding isteği yalnız Jev'in **aynı turda istemi taşıyan bir ağ isteğini gerçekten gönderdiği** turda yapılır. Karar Jev döndükten sonra, Jev'in kendi kaydındaki alanlarla verilir:

- Jev bir HTTP isteği başlattı (`http_requests ≥ 1`) ve cevap önbellekten gelmedi.
- Jev göndermeden önce durduysa istem gitmez: bütçe sınırları (`max_input_chars`, `max_candidates` → `budget_exceeded`), anahtar yok, süre yok, kaynak değişti, bağlantı reddedildi (`provider_unreachable`).
- Jev'in cevabı bozuk veya HTTP hatası ise istem Jev'e zaten gitmiştir; bu turlar sayılır.
- **Laya** (Jev'in yerel sağlayıcısı) istemi makineden çıkarmaz. Bu yüzden uç nokta `openrouter` iken Laya turlarında istem **gönderilmez** (`jev_provider_local`). Uç nokta `local` iken istem de makinede kaldığı için Laya turları sayılır; bu, "istem yalnız zaten gittiği yere gider" kuralının yerel karşılığıdır (yerel uç nokta geri döngü adresinden başka yere bağlanmaz).

Bu kural "istem zaten Jev sağlayıcısına gitti" demektir, "embedding sağlayıcısı Jev sağlayıcısıyla aynıdır" demek değildir: OpenRouter ayrı bir şirkettir ve istemin bir kopyasını ek olarak alır.

Jev'in o turda hangi sağlayıcıyı kullandığı diskten sonradan okunmaz: `auto_context` turu hangi Jev ayarıyla açtıysa o sağlayıcı alınır ve Jev'in cevabıyla karşılaştırılır (OpenRouter cevabı her zaman `reported_provider` taşır, başkası taşımaz; Laya cevabının kaynağı `laya_max_probability`, uzak sağlayıcınınki `provider_response_unverified` olur). Uyuşmazlık varsa veya Jev ayarı tur sırasında değiştiyse tur devredilmez.

### Ölçüm süreci kuralları yeniden uygular

Hook turu devrederken kararını da yazar: Jev'in ne yaptığı (sağlayıcı, istek gitti mi, önbellek, hata kodları), hangi uç nokta, model ve adres için karar verildiği ve devir zamanı. Ölçüm süreci istemi göndermeden önce bütün kuralları **kullanacağı uç noktaya göre** yeniden uygular ve biri tutmazsa hiçbir şey göndermez (`skipped` ve neden kaydedilir):

- `embedding.json`'daki uç nokta, model veya adres hook'un karar verdiğinden farklıysa: `configuration_changed`.
- Yukarıdaki kural (Jev istemi gerçekten gönderdi mi, Laya ise uç nokta uzak mı) yeniden hesaplanır: `jev_did_not_send`, `jev_provider_local`, `jev_provider_unknown`.
- Jev hâlâ açık, `auto_context` açık ve aynı sağlayıcıda olmalı: değilse `jev_off` veya `configuration_changed`.
- Mod, acil kapatma, anahtar, indeks, yerel sır taraması, istem kuralları, `.beyin-remote.json`, günlük bütçe: hook'taki gibi.
- **Gönderim penceresi:** istem, hook'un turu devretmesinden en geç **3 sn** sonra gönderilir. Süreç geç başladıysa veya bir kilit bekleyip bu süreyi geçtiyse istem gönderilmez (`send_window_passed`); bu denetim isteğin hemen öncesinde de yapılır.

## Hangi notlar gönderilmez

Uzak ve yerel uç nokta için **aynı kurallar** geçerlidir (yerel sunucuya da uzak kadar az veri gider):

- `visibility: private`, `remote_allowed: false`, `sensitivity: sensitive` notlar,
- [`.beyin-remote.json`](JEV.md) ile yerelde tutulan klasör ve dosyalar; dosya bozuksa hiçbir şey gönderilmez,
- kasa kökündeki `daily/` ve `receipts/`, ayarlardaki hariç klasörler, hassas klasör adları,
- yerine yenisi gelmiş (`supersedes`), güvenilmeyen, reddedilmiş veya indekslendikten sonra değişmiş notlar,
- başlığında veya metninde yerel sır taramasının bir şey bulduğu notlar,
- boş notlar.

Önizleme her nedeni sayıyla gösterir. İndekslendikten sonra özel yapılan veya silinen bir notun vektörü bir sonraki `--apply`'a kadar yerel dosyada kalır, ama aday olarak hiç sayılmaz (sorgu anında yeniden süzülür). Adaylar hook'un sözcük adaylarıyla aynı proje kapsamı süzgecinden geçer: bir projenin turunda başka projenin notu sayılmaz.

## Kurulum

### 1. Uç noktayı seçip gölge modu açın

Uzak (varsayılan), OpenRouter:

```bash
beyin.py embedding shadow
```

`embedding.json` içine `"endpoint": "openrouter"` açıkça yazılır. Anahtar ortamdan okunur (`OPENROUTER_API_KEY`; isterseniz `embedding.json` içine elle yazılan mutlak yollu bir `env_file` dosyasından, ortam önceliklidir). Ayar dosyasına yazılmaz, çıktıda ve kayıtta görünmez.

Yerel, OpenAI uyumlu bir sunucu (ör. `llama.cpp`, Ollama, vLLM):

```bash
beyin.py embedding shadow --endpoint local --base-url http://127.0.0.1:8080/v1 --model bge-m3
```

### 2. Önizleyin, sonra onaylayın

```text
$ beyin.py embedding index --folder notes --folder other
Onizleme: hicbir sey gonderilmedi.
Klasorler: notes, other
Klasorlerdeki not: 4, uygun: 2, degismemis: 0
Gonderilmeyecek: yerelde kalacak (remote_allowed/sensitivity) 1, ozel 1
Gonderilecek: 2 not, yaklasik 63 karakter, 1 istek -> yerel http://127.0.0.1:8080/v1/embeddings (model bge-m3)
Gonderilecek notlar:
  notes/proj/deploy.md
  other/o.md
Onaylamak icin: beyin.py embedding index --folder notes --folder other --apply 61d11a7932f87bcc
```

(Çıktı çevrimdışı bir deneme kasasından; sayılar örnektir.) Önizleme metni gönderilecek notların yollarını tam olarak listeler (insan çıktısında ilk 20'si; tamamı `--json` çıktısındaki `send` alanında, gönderim sırasıyla). `--dry-run` aynı önizlemeyi verir. Önizleme önce yerel eşitleme yapar, hiçbir şey göndermez. `--apply` yalnız önizlemenin plan kimliğiyle çalışır; aradaki bir not, klasör seçimi, uç nokta veya model değişikliği kimliği değiştirir ve komut `embedding_plan_changed` ile hiçbir şey göndermeden durur. Önizleme uygulanamıyorsa (ör. mod `off`, bütçe dolu) "Uygulanamaz: NEDEN" yazar ve onay komutu göstermez. Onay komutu kabuğa göre tırnaklanır (Windows'ta `cmd.exe` kuralı, diğerlerinde POSIX).

`--folder` birden çok verilebilir ve şu kurallarla eşleşir:

- Kasaya göredir; mutlak yol, `..` ve `.` reddedilir (`embedding_folder_invalid`).
- Eşleşme **yol parçası parçası ve birebirdir**: büyük/küçük harf ve noktalı/noktasız i ayrı sayılır (`kitap`, `kıtap`, `Kitap` üç ayrı klasördür; `notes` `Notes/`'u seçmez, büyük/küçük harfe duyarsız dosya sisteminde de). Tek normalleştirme Unicode NFC'dir: macOS'un ayrışık (NFD) yazdığı `çalışma` ile yazdığınız birleşik `çalışma` aynı sayılır.
- Ters eğik çizgi (`notes\sub`) yalnız Windows'ta ayırıcıdır; diğer sistemlerde dosya adında geçebilen bir karakter olduğundan `--folder` içinde reddedilir (`embedding_folder_invalid`), `/` kullanın. Aynı kural not yollarına da uygulanır: Windows dışında adı tam olarak `a\b` olan bir klasördeki notlar `a/b` klasörünün içinde sayılmaz ve `--folder a/b` ile gönderilmez. Adında ters eğik çizgi olan bir klasör bu sistemlerde seçilemez.
- Klasör kasada tam bu yazımla, gerçek bir klasör olarak bulunmalıdır; yoksa veya bir sembolik bağlantıysa `embedding_folder_missing` ile durur. Eşitleme de bağlantı klasörlerinin içine girmez; kasa dışındaki dosyalar hiçbir yoldan gönderilmez.

Her çalıştırma seçimi yeniden belirler: verilen klasörlerin dışında kalan notlar indeksten silinir. Yeniden çalıştırmak yalnız değişen notları gönderir; silinen veya artık uygun olmayan notları yerel indeksten düşürür.

### 3. Ölçümü izleyin

```bash
beyin.py embedding status
beyin.py context "deploy sonrası eski sürüme nasıl dönerim" --embedding
```

`status`, hook'un şu an ölçüp ölçmediğini ve ölçmüyorsa nedenini ve düzeltme komutunu gösterir (ör. "Jev auto_context kapali").

## Uç noktalar

### OpenRouter (varsayılan)

- `POST https://openrouter.ai/api/v1/embeddings`, model `baai/bge-m3` (sabit; başka model seçilemez, çünkü sağlayıcı listesi bu model için ölçüldü).
- Her istekte sağlayıcı sabitlenir: `"provider": {"zdr": true, "only": ["parasail", "deepinfra/fp32"], "order": ["deepinfra/fp32", "parasail"], "allow_fallbacks": true}`. OpenRouter bu modeli bu iki uç noktada sunar; ikisi de ZDR listesindedir. `only` cevap verebilecek uç noktaları bu ikisiyle sınırlar, `allow_fallbacks: true` yalnız bu ikisi **arasında** geçişe izin verir: önce DeepInfra (`order`), o hata verirse Parasail. Sabitleme karşılanamazsa OpenRouter 404 döner; Beyin başka sağlayıcı denemez ve isteği kendisi yinelemez.
- Neden geçişe izin veriliyor: `allow_fallbacks: false` iken OpenRouter iki uç noktadan birini seçip yalnız onu dener. 2026-12-11'de Parasail aşırı yüklüydü; sabitli isteklerin %22'si (87'de 19) `429` döndü ve OpenRouter DeepInfra'ya geçmedi. Canlı denemede `only` geçiş açıkken de süzdü: `only: ["parasail"]` + `allow_fallbacks: true` 3 istekte 3 kez `429` döndü, hiç DeepInfra cevabı gelmedi; karşılanamayan `only` (`no-such-provider`) geçiş açıkken de 404 döndü (ayrıntı: [Canlı ölçüm](#canlı-ölçüm-2026-12-11)).
- Cevapta adı geçen sağlayıcı (`"Parasail"` veya `"DeepInfra"`) izin listesiyle karşılaştırılır. Uymuyorsa veya hiç yoksa vektörler kullanılmaz (`provider_mismatch`), bildirilen ad kayda yazılır.
- OpenRouter bilinmeyen yönlendirme alanlarını sessizce yok sayar (canlı: `provider` içine konan bilinmeyen alan 200 ile kabul edildi); bu yüzden cevaptaki sağlayıcı ayrıca denetlenir.
- `http_rate_limited` (HTTP 429): adı Jev'in koduyla aynı tutuldu. Canlı ölçümde her 429 OpenRouter'ın sağlayıcıdan aktardığı "The engine is currently overloaded" cevabıydı, yani **sağlayıcı aşırı yüklü**; anahtarınızın bir sınırı değildi. Geçiş açıkken bu ancak iki uç nokta birden doluysa görülür. Hook turunda o tur ölçülmez (`degraded`); `--apply` o çalıştırmayı durdurur, kalan notlar sonraki çalıştırmaya kalır. Beyin isteği kendisi yinelemez.
- **"Veri saklanmaz" (ZDR) OpenRouter'ın ve sağlayıcıların kendi beyanıdır; Beyin bunu denetleyemez.** Beyin'in denetleyebildiği tek şey isteğin sabitlemeyi taşıması ve cevabın izinli bir sağlayıcıdan geldiğini söylemesidir.

### Yerel sunucu

- `--base-url` yalnız `localhost`, `127.0.0.1` veya `::1` olabilir; başka adres `local_endpoint_not_loopback` ile reddedilir. Kullanıcı adı/parola, sorgu ve parça içeren adres reddedilir. `/v1` ile biterse `/embeddings`, bitmezse `/v1/embeddings` eklenir.
- Her istekte ad **bir kez** çözülür (bütçeye dokunmadan önce); çözülen adreslerin hepsi geri döngü değilse istek gönderilmez. Bağlantı yalnız bu denetlenmiş adreslere, çözümleyicinin sırasıyla açılır (ad ikinci kez çözülmez), böylece denetim ile bağlantı arasında adın başka yere dönmesi (DNS rebinding) işe yaramaz. `Host` başlığı yazdığınız ad olarak kalır.
- `localhost` macOS'ta (ve Windows'ta) önce `::1`'e çözülür; yalnız `127.0.0.1`'de dinleyen bir sunucuya bir sonraki adresle ulaşılır. Sonraki bir adres varken her deneme en çok 0,25 sn bağlantı bekler, son adres kalan süreyi alır: Windows dinlenmeyen bir geri döngü portunu ancak ~2 sn yeniden denedikten sonra reddeder ve önceden `::1` denemesi 2 sn'lik isteğin tamamını harcıyordu (Windows CI). Böyle bir sunucuda Windows'ta istek başına en çok 0,25 sn kaybedilir; `--base-url http://127.0.0.1:...` bunu da önler. İstek gövdesi ancak bir bağlantı kurulduktan sonra yazılır.
- Bütçe kuralı: yerel bir istek **yalnız gövdesi yazıldıysa** günlük bütçeye sayılır ve istek kaydına yazılır. "Yazıldı", bağlantı kurulduktan sonra gövdenin işletim sistemine teslim edilmesidir; sunucu onu hiç okumasa veya cevap vermese de sayılır (ör. kabul etmeyen ama bağlantıyı çekirdekte tamamlayan bir dinleyici). Sayılmayanlar: hiçbir adrese bağlanılamadı (`local_endpoint_unreachable`); bekleme süresi dolduğunda bağlantı hâlâ kuruluyordu (`deadline_exceeded`, gönderilmedi): o noktadan sonra arka plandaki bağlantı kurulsa bile gövde **hiç yazılmaz**; bütçe ayrıldıktan sonra son anda durduruldu (acil kapatma, `embedding off`, gönderim penceresi). Uzak uç noktada istek `urllib`'e verildiği anda sayılır.
- Vekil sunucu (`HTTP_PROXY`, `ALL_PROXY`, sistem vekili) kullanılmaz, yönlendirmeler izlenmez (`redirect_rejected`).
- Anahtar okunmaz, gönderilmez; yeni bağımlılık yoktur (yalnız Python standart kütüphanesi).
- Model adı ayarlarda tutulur (`--model`). Uç nokta veya model değişirse indeks eskir; hook ve `context --embedding` onu kullanmaz, `embedding index` yeniden kurar.

## Sınırlar ve gecikme

| Ayar | Varsayılan | Not |
| --- | --- | --- |
| Not başına metin | 6.000 karakter | Başlık + metin; daha uzun notun yalnız başı gönderilir, indeksi durdurmaz |
| İstem | 2.000 karakter | Daha kısa istemler (12 karakter altı) gönderilmez |
| İstek başına not | 32 | İndeks istekleri parçalı ve en çok 4 eşzamanlı |
| `max_calls_per_run` | 64 | Bir `--apply` çalıştırmasındaki en çok istek; kalanlar bir sonraki çalıştırmaya kalır |
| `max_calls_per_day` | 2000 | Hook, `context --embedding` ve indeks istekleri birlikte; dolunca hiçbir şey gönderilmez |
| `query_timeout` | 2,5 sn (0,2–5 sn) | İstem isteği (hook'tan sonraki ölçüm süreci ve `context --embedding`). Hook bunu beklemez. 2,5 sn, hook için kabul edilen p95 bütçesidir; canlı sorgu p95'i ~1,1–1,2 sn, tek tük 3,5 sn'ye kadar istekler görüldü ve önceki 1,5 sn 32 sorgudan 9'unu kesti. İstem devirden en geç 3 sn sonra gider; en büyük izinli değerle (5 sn) bile istek 10 sn'lik yumuşak süreden ve 12 sn'lik ömürden önce biter |
| `index_timeout` | 20 sn | İndeks isteği başına |
| Cevap boyutu | 64 KiB + metin başına 256 KiB (en çok 16 MiB) | Okunurken kesilir, ayrıştırılmaz (`response_too_large`); tek istemde 320 KiB |

**Hook'a etkisi.** Jev'in isteği sürerken hook sürecinde hiçbir embedding kodu çalışmaz: gözlemci yalnız Jev'in cevabını döndükten sonra kopyalar. Hook'a eklenen işler ve sınırları:

- `auto_context`'ten önce embedding modülünün yüklenmesi (ölçülen: ~10 ms, önbelleksiz ilk yükleme). Jev'in `timeout_cap`'i bundan önce hesaplanır ve değişmez.
- Jev döndükten sonra ayar dosyalarının okunması, ölçüm yuvalarının yoklanması, ölçüm sürecinin başlatılması ve turun ona boru üzerinden yazılması; yazma en çok 0,25 sn beklenir, sonra hook devam eder (ölçüm o tur için kaybolur).
- Embedding uç noktasının yavaşlığı veya cevabı hook'u **hiç** bekletmez. Seçenekler arasında kullanıcıya en az görünen maliyet buydu: beklemek (önceki taslakta en çok 2,5 sn'ye kadar) her turu yavaşlatıyordu.

**Ölçüm sürecinin sınırları.**

| Sınır | Değer | Not |
| --- | --- | --- |
| Gönderim penceresi | 3 sn | Devirden sonra bu süre geçtiyse istem gönderilmez (`send_window_passed`) |
| Yumuşak süre | 10 sn | Adımlar arasında denetlenir; aşılırsa tur `late` kaydedilir |
| Kesin ömür | 12 sn | POSIX'te çekirdek zamanlayıcısı (`SIGALRM`) süreci sonlandırır; süreç önce sinyali varsayılan eylemine döndürür ve maskesinden çıkarır (üst süreçten engelli veya yok sayılır gelse de çalışır), bir C çağrısı GIL'i tutsa da işler. Durdurulmuş (`SIGSTOP`) bir süreç ancak devam ettiğinde sonlanır. Windows'ta bekçi iş parçacığı `os._exit` çağırır (Windows CI'da uyuyan bir süreci sonlandırdı); GIL'i tutan uzun bir C çağrısı onu geciktirebilir, bu Windows'ta denenmedi. O turun kaydı yazılmayabilir |
| Eşzamanlı süreç | 2 | Her biri bir kilit dosyası tutar; ikisi de doluysa tur ölçülmez, `measure_busy` olarak sayılır (`embedding status`: "Olculmeyen tur") |
| Bellek veritabanı | salt okunur, en çok 1 sn kilit beklemesi | Yazan bir işlem kilidi tutuyorsa tur `store_unavailable` ile atlanır |

Süreç hook'un ortamının tamamını almaz; yalnız tam adıyla sayılan şu değişkenleri alır (ön ek eşleşmesi yoktur): Python ayarları `PYTHONHOME`, `PYTHONPATH`, `PYTHONSAFEPATH`, `PYTHONNOUSERSITE`, `PYTHONUSERBASE`, `PYTHONDONTWRITEBYTECODE`, `PYTHONPYCACHEPREFIX`, `PYTHONUTF8`, `PYTHONIOENCODING`; dil `LANG`, `LANGUAGE`, `LC_ALL`, `LC_CTYPE`, `TZ`; platform `PATH`, `HOME`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `APPDATA`, `LOCALAPPDATA`, `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `PATHEXT`, `TMPDIR`, `TEMP`, `TMP`, `XDG_STATE_HOME`; sertifika `SSL_CERT_FILE`, `SSL_CERT_DIR`; vekil `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY` (küçük harfli biçimleri de); acil kapatmalar `BEYIN_EMBEDDING_DISABLE`, `BEYIN_JEV_DISABLE`; ve yalnız uç nokta `openrouter` iken `OPENROUTER_API_KEY`. `TYPESAFE_API_KEY`, `LAYA_API_KEY` ve başka hiçbir değişken geçmez.

Tasarımın sınırları: ölçülen her tur ayrı bir Python süreci başlatır (yük altında maliyeti ölçülmedi). Windows'ta süreç ayırma bayrakları, boru üzerinden devir ve gerçek ölçüm süreci yalnız CI testlerinde (`windows-latest`, Python 3.11 ve 3.13) çalıştı: süreç 0,5 sn'den kısa sürede devredildi, `127.0.0.1` üzerindeki sunucuya karşı ölçüp satırını yazdı; ölçüm yuvası kilitleri (`msvcrt`) en çok iki süreci geçirdi. Gerçek bir Windows makinesinde elle denenmedi. Sınırlar çevrimdışı sahte sunucularla test edildi; canlı gecikme aşağıda.

## Canlı ölçüm (2026-12-11)

Gerçek OpenRouter anahtarıyla, yalnız sentetik metinle, macOS'ta. Jev sağlayıcısı TypeSafe. Sayılar ölçümdür; parantez içindeki `n` istek ya da tur sayısıdır.

**API davranışı.**

- Yukarıdaki `provider` nesnesinin önceki biçimi (`allow_fallbacks: false`) kabul edildi (200). Bütün başarılı cevaplarda `provider` `"DeepInfra"`, `model` `"BAAI/bge-m3"`, vektörler 1024 boyutlu ve birim uzunluktaydı. Tek istemlik cevap ~22 KB'tır (sınır 320 KiB).
- Karşılanamayan sabitleme (`only: ["no-such-provider"]` veya `["typesafe"]`) 404 döndü; gövdede `available_providers: ["parasail", "deepinfra"]` vardı (n=4; ikisi geçiş açıkken).
- `provider` içindeki bilinmeyen alan sessizce yok sayıldı (200).
- `"Parasail"` adı yalnız modelin uç nokta listesinde görüldü, hiçbir başarılı cevapta görülmedi: yalnız Parasail'e izin veren her istek 429 döndü (n=6).

**Yönlendirme seçenekleri** (n=24, tek istemlik istekler):

| `provider` nesnesi (hepsinde `zdr: true`) | Sonuç |
| --- | --- |
| `only` ikisi, `allow_fallbacks: false` (önceki) | 4'te 2 kez 200 DeepInfra, 2 kez 429 |
| `only` ikisi, `allow_fallbacks: true` | 5'te 5 kez 200 DeepInfra (406–1114 ms) |
| `only` ikisi, `order` DeepInfra önce, `allow_fallbacks: true` (seçilen) | 3'te 3 kez 200 DeepInfra (731–950 ms) |
| `only` ikisi, `order` Parasail önce, `allow_fallbacks: true` | 3'te 3 kez 200 DeepInfra (621–949 ms): dolu Parasail'den sonra DeepInfra cevap verdi |
| `only` ikisi, `order` DeepInfra önce, `allow_fallbacks: false` | 3'te 3 kez 200 DeepInfra; DeepInfra dolarsa geçiş olmaz |
| `only: ["parasail"]`, `allow_fallbacks: true` (biri ayrıca `order` DeepInfra önce ile) | 4'te 4 kez 429; DeepInfra hiç cevap vermedi |
| `only: ["no-such-provider"]`, `allow_fallbacks: true` (biri ayrıca `order` ile) | 2'de 2 kez 404 |

Seçilen nesne, iki ZDR uç noktası dışında hiçbir yerin cevap veremeyeceği güvencesini korur (`only` süzer, cevaptaki ad denetlenir) ve uç noktalardan biri dolu olduğunda da cevap alır. İstemci tarafında yineleme eklenmedi: tek uç noktanın dolması OpenRouter'da tek istek içinde karşılanıyor; yineleme `--apply` önizlemesindeki istek sayısını ve çalıştırma bütçesini değiştirirdi ve hook'ta 3 sn'lik gönderim penceresine sığmaz.

**Hook, düzeltmelerden önce** (40 istem; A embedding kapalı, B gölge mod):

- Hook çıktısı 40 istemde A ile B arasında aynıydı. Yalnız Jev'in istemi gönderdiği turlar devredildi, sayaçlar doğruydu.
- Jev'in gönderdiği turlarda hook süresi (ortanca / p95): A 0,768 / 0,865 sn (n=64), B 0,797 / 1,236 sn (n=32). Aynı istemde B − A farkı ortanca +0,023 sn, p95 +0,392 sn. Açıklanamayan bir 0,995 sn'lik aykırı değer var.
- Ölçüm süreci isteği hook çıktıktan ortanca 0,11 sn sonra gönderdi; kaydını hook çıktıktan ortanca 0,84 sn, p95 1,61 sn sonra yazdı.
- 32 devirden 14'ü ölçüldü, 9'u `http_rate_limited` (Parasail dolu, geçiş kapalıydı), 9'u `deadline_exceeded` (eski 1,5 sn sınırı). Başarılı sorgularda süre ortanca ~0,65–0,71 sn, p95 ~1,1–1,2 sn; tek istekler 3,5 sn'ye kadar çıktı.
- İndeks: 26 not tek istekte, 2,55 sn, 0,0000144 $.

**Düzeltmelerden sonra yeniden ölçüm.** Gerçek istemci (`beyin_v3_embedding.embed`, `purpose='query'`, `query_timeout` 2,5 sn), seçilen yönlendirmeyle, 20 sentetik istem: 20'si de başarılı, ortanca 0,607 sn, p95 1,058 sn, en çok 1,135 sn; hepsine DeepInfra cevap verdi. Ayrıca 2 indeks isteği (4'er not): ikisi de DeepInfra, 0,74 ve 0,87 sn. Bu 22 isteğin maliyeti 0,00000565 $. Hook üzerinden A/B bu turda yeniden ölçülmedi.

**Gölge ölçümün bilinen sınırı.** Hook yalnız Jev'in istemi gönderdiği turları ölçer. Jev'e sözcük adayı gitmeyen istemler (embedding'in en çok işe yarayacağı, sözcük ortaklığı olmayan istemler) hook'ta hiç ölçülmez. Canlı denemede 16 başka sözcüklerle sorulmuş istemden yalnız 1'i hook'ta ölçüldü. Aynı istemlerde doğrudan sıralama, hedef notu 15 istemin 15'inde embedding'in ilk 5 adayında buldu; sözcük tabanlı teslim 16'nın 2'sinde buldu. Bu yüzden hook sayaçları embedding'in faydasını olduğundan az gösterir; o istemler için `context --embedding` elle kullanılabilir.

**Windows.** Yalnız CI (`windows-latest`, Python 3.11 ve 3.13, çevrimdışı testler; gerçek bir Windows makinesinde elle denenmedi). İlk koşuda bir ürün sorunu görüldü ve düzeltildi: `localhost` için `::1` denemesi 2 sn'lik isteğin tamamını harcıyordu (yukarıda, yerel sunucu). Kodu okurken bir benzeri bulundu ve düzeltildi, CI'da görülmedi: bir okuyucu dosyayı o anda açık tutarken `os.replace` Windows'ta başarısız olur; bütçe ve ayar dosyası yazımı bu durumda artık en çok 225 ms yeniden dener (depodaki `_safe_replace` gibi), önceden istek `budget_unavailable` alabilirdi. Diğer başarısızlıklar testlerin POSIX varsayımlarıydı: dosya kipi `0600` ve `--apply` durdurma testlerinin 0,2 sn'lik zamanlaması. Düzeltmelerden sonra Windows'ta yeniden koşu bu çalışmada yapılmadı.

**Doğrulanmayanlar.** Windows bekçisinin GIL'i tutan uzun bir C çağrısındaki davranışı; ölçüm süreci indeks dosyasını okurken `embedding off --purge`'ün Windows'ta silme hatası vermesi olasılığı. Süresi dolan (`deadline_exceeded`) veya 429 alan isteklerin OpenRouter'da ücretlendirilip ücretlendirilmediği bilinmiyor (cevapta maliyet yok). Parasail'in başarılı bir cevapta kendini hangi adla bildirdiği görülmedi; `"Parasail"` dışında bir ad gelirse vektörler kullanılmaz (`provider_mismatch`). Seçilen sırayla Parasail yalnız DeepInfra hata verdiğinde cevap verir.

## Kapatma, acil kapatma, silme

```bash
beyin.py embedding off           # mod kapalı; indeks dosyası korunur
beyin.py embedding off --purge   # indeks dosyasını da siler (embedding-index.sqlite3)
```

Acil kapatma: `state/embedding.disabled` dosyası veya `BEYIN_EMBEDDING_DISABLE=1`. Ayar dosyası değişmeden mod `off` okunur; hiçbir istek gönderilmez, `--apply` reddedilir.

Acil kapatma, `embedding off` ve ayar değişikliği (uç nokta, model) **her istekten hemen önce** yeniden okunur; çalışan bir `--apply` da buna uyar. O anda yolda olan istekler (en çok 4 eşzamanlı) tamamlanır ve sonuçları tutarlı biçimde indekse yazılır; sonraki istekler gönderilmez. Sonuç `Durduruldu (acil kapatma, embedding off ya da ayar degisti): ...` satırıyla (gönderilmeyen istek sayısıyla) ve JSON'da `status: "stopped"`, `requests_not_sent` ile bildirilir. Ölçüm süreci de istemi göndermeden hemen önce aynı denetimi yapar.

Günlük bütçe dosyası (`embedding-budget.json`) okunamıyor, bozuk, bir bağlantı veya beklenmeyen biçimdeyse hiçbir şey gönderilmez (`budget_unavailable`); `embedding status` bunu ve dosyanın adını gösterir. Düzeltmek için dosyayı silin (başka günün geçerli sayacı ve dosyanın yokluğu 0 sayılır).

Dosyalar (hepsi `state/` altında, `0600`): `embedding.json` (ayar), `embedding-index.sqlite3` (vektörler, not kimliği ve içerik özeti; not metni yok), `embedding-calls.jsonl` (yalnız sayaçlar), `embedding-budget.json` (günlük sayaç), `embedding-budget.lock`, `embedding-index.lock` ve `embedding-measure-0.lock` / `embedding-measure-1.lock` (eşzamanlı çalışmaları sıraya koyan kilit dosyaları). Hepsini silmek embedding'i tamamen kaldırır.

## Sürüm ve geri alma

- `embedding.json` bir `version` alanı taşır (şu an `1`). Başka sürüm, eksik sürüm, bilinmeyen alan, bilinmeyen uç nokta veya `on` modu: dosya geçersiz sayılır, mod `off` okunur, hiçbir şey gönderilmez ve dosya üzerine yazılmaz.
- İndeks şeması `3`'tür; başka şemadaki (ör. eski taslak dalın `2`) dosya kullanılmaz, bir sonraki `--apply` onu yeniden kurar.
- Bu dalı içermeyen bir Beyin sürümüne dönüldüğünde `embedding.json` ve indeks okunmaz; o sürümde embedding kodu yoktur, hiçbir şey gönderilmez. Bu, testte embedding modülleri yüklenemezken hook ve `context` çıktısının embedding dosyaları olmayan bir kasayla aynı olmasıyla, ayrıca `origin/main` üzerinde elle denendi.

## Ölçüm sonuçları (ayrı değerlendirme)

Bu dilim hiçbir şey teslim etmez. Aşağıdaki sayılar ayrı bir değerlendirme düzeneğinden ([Pirkn/beyin-retrieval-eval](https://github.com/Pirkn/beyin-retrieval-eval)) gelir; o düzenek sentetik veriyle ve **teslimli** (adayların bağlama girdiği) bir yolu ölçer. Bu sürümdeki gölge modun sonuçları değildir:

- Holdout, 150 soru: sözcük tabanlı hook yolu 60 soruda doğru notu ilk sırada verdi; yalnız bge-m3 126, bge-m3 + Jev 133.
- 31 kontrol sorusu (kasada cevabı olmayan): yalnız bge-m3 hepsinde bir not döndürdü; bge-m3 + Jev 1'inde.
- #1175 kümeleri: bge-m3 + Jev Recall@3 0,964 / 0,960, cevapsız sorularda 0 yanlış pozitif.

Gölge modun amacı, bu farkın gerçek kasalarda ve gerçek gecikmeyle görülüp görülmediğini teslim etmeden ölçmektir.

## Bu dilimde olmayanlar

- `on` modu: embedding adaylarının Jev'e sunulması veya bağlama girmesi.
- Otomatik indeksleme (eşitleme, işçi, zamanlanmış görev).
- Pasaj (not içi parça) vektörleri; not başına tek vektör vardır.
- Jev'e embedding adayları için ek soru.
- OpenRouter'da `baai/bge-m3` dışında model.
