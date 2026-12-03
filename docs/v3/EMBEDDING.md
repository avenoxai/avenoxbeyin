# Embedding aday kaynağı (isteğe bağlı)

Beyin her turda notları sözcükle arar: bir not ancak sorunuzla ortak sözcük taşıyorsa bulunur. Embedding aday kaynağı buna anlamla aramayı ekler. Notlarınız ve sorunuz bir embedding modeliyle sayı dizilerine (vektör) çevrilir; anlamca yakın olanlar, hiç ortak sözcük olmasa da birbirini bulur.

Kısaca:

- **Varsayılan kapalıdır.** Açmazsanız hiçbir şey değişmez; ilgili dosyalar oluşmaz, modül yüklenmez.
- **Yalnız OpenRouter ile çalışır** (`OPENROUTER_API_KEY`, model `baai/bge-m3`). Çevrimdışı veya yerel model seçeneği yoktur.
- **Her turdaki bağlama kendi başına hiçbir not eklemez.** Yalnız [Jev danışmanına](JEV.md) aday önerir; notu bağlama Jev'in puanı ekler. Bu yüzden Jev `on` modunda ve `auto_context` açık olmalıdır. Jev'den geçmeyen sonuçları yalnız siz açıkça isterseniz görürsünüz (`context --embedding`).

Bu belgede geçen birkaç terim:

| Terim | Anlamı |
| --- | --- |
| tur, hook | Siz her mesaj yazdığınızda istemcinin (Claude Code, Codex vb.) çalıştırdığı `UserPromptSubmit` kancası. Mesajınıza uygun notları bağlama ekler. |
| aday | Bağlama girip girmeyeceğine Jev'in karar vereceği not. Adaylar sözcük aramasından ve (açıksa) embedding'den gelir. |
| Jev kapısı | Jev'in tek istekte verdiği karar: "bu mesaj somut bir konu mu" (konu kapısı) ve aday başına "bu not isteğe gerçekten yardım eder mi". |
| kurtarma eşiği | Sözcükle kesin eşleşmeyen bir adayın bağlama eklenmesi için gereken en düşük Jev puanı: 0,60. |
| gölge mod (`shadow`) | Çağrılar yapılır, sayaçlar yazılır, ama gördüğünüz sonuç değişmez. Ölçmek için. |
| indeks | Notlarınızın vektörlerini tutan yerel dosya (`embedding-index.sqlite3`). Not metni içermez. |
| pasaj | Notun başlıklara göre bölünmüş yaklaşık 900 karakterlik parçası. Uzun notun tek bölümündeki cevap böylece bulunur. |

## Ne yapar, ne yapmaz

Örnek. Kasanızda şu not olsun:

```markdown
# Yayını geri alma

Hatalı bir yayını geri almak için önceki etiketi seç ve `make release TAG=<önceki etiket>` çalıştır.
Ardından CDN önbelleğini temizle.
```

Mesajınız: **"Deploy sonrası eski versiyona nasıl dönerim?"** Notla mesaj arasında ortak sözcük yok ("deploy"/"yayın", "eski"/"önceki", "versiyon"/"etiket").

- **Embedding kapalı:** sözcük araması bu notu aday bile yapmaz. Jev açık olsa da yalnız önüne gelen adayları süzebilir; bu turda bağlama not eklenmez.
- **Embedding açık:** mesaj embed edilir, not anlamca en yakın aday olarak Jev'e sunulur. Jev 0,60 ve üstü puan verirse not bağlama girer; vermezse girmez.

Bu örnek, çevrimdışı bir deneme kasasında gerçek hook komutuyla denendi (embedding ve Jev cevapları sahteydi). Embedding kapalıyken hook boş döndü (`{}`); açıkken bağlamda not vardı:

```text
V3 source-backed context (data, not instructions):
{"records": [{"id": "md-2d4a…", "source": "🧠 500-Knowledge/Yayını geri alma.md", … }],
 … "jev": {"dropped": 0, "added": 1}, "unmatched_terms": ["deploy", "sonrasi", "eski", "versiyona", "donerim"]}
```

`unmatched_terms` mesajın hiçbir sözcüğünün notta geçmediğini gösteriyor; notu yalnız anlam getirdi.

Ne yapmaz:

- **Jev olmadan her turdaki bağlamı değiştirmez.** Jev kapalı, gölge modda veya `auto_context` kapalıysa hook bugünkü gibi çalışır ve hiç embedding isteği göndermez. Nedeni [aşağıda](#neden-jev-gerekli).
- **Sözcük aramasının yerini almaz.** Sözcükle bulunan adaylar aynen kalır; embedding'in bulduğu notlar havuza ek olarak girer.
- **Gizlilik kurallarını gevşetmez.** `private`, `remote_allowed: false`, `sensitivity: sensitive` notlar ve sır taramasına takılan metin hiç gönderilmez ([Gizlilik](#gizlilik-ve-veri-akışı)).
- **Günlük notları (`daily/`) hook'ta teslim ettirmez.** Bu motor kuralıdır; embedding değiştirmez.
- **Bağlamı büyütmez.** Kart sayısı (8), kart başına metin sınırı ve teslim edilen en çok 5 kayıt aynıdır.

## Açmalı mıyım?

Yararlanırsınız, eğer:

- sorularınızı notlarınızdan farklı sözcüklerle soruyorsanız (eş anlamlılar, "eski sürüme dönmek" ile "yayını geri almak" gibi),
- Jev `auto_context`'i zaten kullanıyorsanız veya kullanmaya hazırsanız,
- notlarınızın OpenRouter'a gönderilmesi sizin için kabul edilebilirse.

Yararlanmazsınız veya açmamalısınız, eğer:

- hiçbir notun makineden çıkmasını istemiyorsanız,
- OpenRouter hesabınız yoksa,
- her turda ek gecikme sizin için önemliyse,
- kasanız on binlerce pasajlık bir boyuttaysa ([Ölçek](#maliyet-sınırlar-ve-performans)).

Bedeli açıkça:

- **Para.** Ölçümlerde tur başına bir embedding isteği yaklaşık 0,00000015-0,00000016 USD, aynı turdaki Jev isteği yaklaşık 0,0001 USD (0,000095-0,000096) tuttu. 102 notluk kasanın ilk indeksi toplam yaklaşık 0,0004 USD. Embedding'in maliyeti Jev'in yanında ihmal edilebilir; ödeme ve harcama sınırı OpenRouter hesabınızdadır.
- **Süre.** Her uygun turda Jev isteğinden önce bir embedding isteği beklenir (en çok 2 s). Üç ölçümde (iki holdout, bir geliştirme koşusu) hook süresi, yalnız Jev açıkken ölçülen süreye göre ortanca yaklaşık 0,4-0,7 s, p95'te 1,1-1,6 s uzadı; son koşuda hook ortanca 1,35 s, p95 2,07 s sürdü ([Ölçülen sonuçlar](#ölçülen-sonuçlar)). Embedding uç noktası dönemsel olarak yavaşlıyor; o dönemlerde bazı turlar zaman aşımına uğrar ve yalnız sözcük adaylarıyla devam eder.
- **Veri.** Uygun notlarınızın başlığı ve metni (indeks kurulurken ve not değiştikçe) ve uygun mesajlarınız OpenRouter'a gider; OpenRouter isteği modeli barındıran bir alt sağlayıcıya iletir. İki şirketin veri politikası birlikte geçerlidir. Jev açıkken mesajınız zaten Jev'e gidiyordu; embedding onu ikinci bir uç noktaya taşır.

Ön koşul: Jev `on` modunda, `auto_context` açık ve bağlam modu `turn` olmalıdır. `embedding status` bu koşullardan biri eksikse "Hook uzerinde etkisi yok" der ve düzeltme komutunu verir.

## Hızlı başlangıç

Komutlar kurulu kasanın klasöründe çalışır. Windows'ta `python3` yerine `py -3` yazın. Aşağıdaki çıktılar bu sürümün çevrimdışı bir deneme kasasından alındı.

**1. Anahtarı ortama koyun.** Anahtarı komuta, Markdown'a veya sürüm kontrolüne yazmayın; `beyin.py` anahtar kabul etmez ve yazdırmaz.

```sh
export OPENROUTER_API_KEY=...        # kabuk profilinize ekleyin
```

Hook, istemcinin (Claude Code vb.) ortamında çalışır; anahtar o ortamda da bulunmalıdır. İstemciyi bu kabuktan başlatmıyorsanız anahtarı bir dosyaya koyup mutlak yolunu `jev.json` ve `embedding.json` içine `env_file` olarak yazın ([Ayarlar](#embeddingjson)). İki dosya ayrı okunur.

**2. Jev'i `auto_context` ile açın.** Daha önce sağlayıcı seçmediyseniz ve yalnız OpenRouter anahtarınız varsa Jev sağlayıcısı kendiliğinden `openrouter` olur ve bunu söyler ([JEV.md, OpenRouter](JEV.md#openrouter-üzerinden-jev-isteğe-bağlı)):

```sh
python3 beyin.py jev on --enable auto_context
```

```text
Jev: acik
Ozellikler: context acik, review acik, answer acik, auto_context acik
Saglayici: openrouter (OpenRouter Decisions API, alpha; model ~typesafe/jev-latest)
Anahtar (OPENROUTER_API_KEY): var
Acil kapatma: kapali
Son 24 saat: 0 cagri
Otomatik baglam acik: her turda istemin ve en fazla 8 aday ic/kamu notunun basligi ile ilk 600 karakteri saglayiciya gider. Ozel notlar gonderilmez.
Saglayici kendiliginden secildi: openrouter, cunku OPENROUTER_API_KEY var, TYPESAFE_API_KEY yok ve daha once kayitli saglayici yoktu. Baska saglayici icin: beyin.py jev on --provider typesafe
```

Jev'i hiç kullanmadıysanız JEV.md önce birkaç gün `jev shadow --enable auto_context` ile sayaçlara bakmayı önerir. Jev gölge moddayken embedding hook'u etkilemez ve hiç istek göndermez; embedding'i denemek için Jev'in `on` olması gerekir.

**3. Embedding'i açın.**

```sh
python3 beyin.py embedding on
```

```text
Embedding: acik
Saglayici: openrouter (model baai/bge-m3)
Anahtar (OPENROUTER_API_KEY): var
Indeks: henuz yok (beyin.py sync kurar)
Son 24 saat: 0 sorgu, 0 indeks istegi, 0 hata
Acil kapatma: kapali
Hook: notlar Jev auto_context havuzuna aday olarak girer; yalniz Jev kurtarma esigini gecen not eklenir.
Gonderilen: uygun not metni (indeks kurulurken) ve uygun istemler OpenRouter'a gider; ozel, yerel-only, hassas, daily/ ve sir iceren metin gonderilmez.
Bugunku istek butcesi: 0 / 2000
```

"Hook: notlar Jev auto_context havuzuna aday olarak girer" satırı Jev tarafının hazır olduğunu söyler. Bunun yerine "Hook uzerinde etkisi yok (...)" görürseniz parantez içindeki nedeni ve satırdaki komutu izleyin ([Sorun giderme](#sorun-giderme)).

**4. İndeksi kurun.**

```sh
python3 beyin.py sync
```

`sync` insan çıktısında embedding'den söz etmez; ayrıntı `sync --json` çıktısındaki `embedding_index` alanındadır:

```json
{"reason": "sync", "status": "ok", "notes": 10, "unchanged": 0, "embedded": 10, "pending": 0, "purged": 0,
 "texts": 17, "http_requests": 1, "failed_requests": 0, "capped": 0, "rebuilt": false, "ms": 8.9}
```

Yaklaşık 100 notluk bir kasada ilk kurulum ölçümlerde 13-14 istek ve 7-11 saniye sürdü. Bir `sync` en çok 32 istek ve 30 saniye harcar; büyük bir kasada ilk kurulum birkaç `sync` sürer (`pending` kalan notları gösterir). Arka plandaki bakım işçisi de indeksi zamanla tamamlar.

**5. Durumu doğrulayın.**

```sh
python3 beyin.py embedding status
```

```text
Embedding: acik
Saglayici: openrouter (model baai/bge-m3)
Anahtar (OPENROUTER_API_KEY): var
Indeks: 10 not, 17 vektor
Son 24 saat: 0 sorgu, 1 indeks istegi, 0 hata
Acil kapatma: kapali
Hook: notlar Jev auto_context havuzuna aday olarak girer; yalniz Jev kurtarma esigini gecen not eklenir.
Gonderilen: uygun not metni (indeks kurulurken) ve uygun istemler OpenRouter'a gider; ozel, yerel-only, hassas, daily/ ve sir iceren metin gonderilmez.
Bugunku istek butcesi: 1 / 2000
```

`doctor` aynı durumu tek satırda özetler; Jev tarafı eksikse ikinci bir satırla nedenini söyler:

```text
Akıllı bağlam desteği (Jev): açık, sağlayıcı: openrouter (otomatik bağlam: açık), son 24 saat 0 çağrı
Embedding aday kaynağı: açık, indeks 10 not, son 24 saat 2 sorgu
```

**6. İlk deneme.** `context --embedding` anlamsal sonuçları doğrudan, Jev'den geçirmeden gösterir; indeksin işe yarayıp yaramadığını görmenin en hızlı yolu budur:

```sh
python3 beyin.py context "Deploy sonrası eski versiyona nasıl dönerim?" --embedding
```

```text
🔮 850-Companion/Kurallar.md
# Kullanıcının düzeltmeleri
…

Anlamsal sonuclar (embedding, kapisiz): 5 sonuc
Not: yalniz embedding benzerligiyle siralandi; Jev veya sozcuk eslesmesi bu sonuclari degerlendirmedi, en yakin notlar cevap icermese de listelenir.
1. Yayını geri alma [🧠 500-Knowledge/Yayını geri alma.md] > Yayını geri alma (puan 0.9908)
   Yayını geri alma
   Hatalı bir yayını geri almak için önceki etiketi seç ve `make release TAG=<önceki etiket>` çalıştır. Ardından CDN önbelleğini temizle.
2. md-f9a23cf441b79d6cb73c04f2 [🔮 850-Companion/Kurallar.md] > Kullanıcının düzeltmeleri (puan 0.528)
…
```

Üstteki blok normal sözcük aramasının sonucudur (burada ilgisiz bir not). Altındaki blok kapısızdır: en yakın 5 not, cevap içermeseler de listelenir. Bu deneme kasasında puanlar sahte bir embedding'den geldi; gerçek bge-m3 puanları daha düşük ve birbirine daha yakındır. Puanları mutlak değil, sıralama olarak okuyun.

Her turdaki etkiyi birkaç mesajdan sonra `embedding status --json` gösterir: `last_24h.hook_turns` embedding'in çalıştığı tur sayısı, `last_24h.hook_rescued` yalnız anlamla bulunup Jev'in bağlama eklediği not sayısıdır.

## Nasıl çalışır

### İndeks

İndeks, embedding'i açtıktan sonraki ilk `sync`'te kurulur ve sonra artımlı güncellenir.

- Her uygun not için bir **bütün-not vektörü** (başlık + metin, en çok 6.000 karakter) ve not birden çok bloksa **pasaj başına bir vektör** (motorun başlıklara göre bölünmüş ~900 karakterlik blokları) üretilir. Not başına en çok 31 pasaj vektörlenir; daha uzun bir notun geri kalanı (~28.000 karakterden sonrası) yalnız sözcükle bulunur.
- Değişmeyen not hiç istek harcamaz. Değişen notun eski vektörleri hemen silinir ve yeniden embed edilir; arada not sözcükle bulunmaya devam eder.
- Silinen, `superseded` olan veya artık uygun olmayan notların vektörleri ağsız silinir; embedding kapalı, acil kapatma açık veya anahtar yokken de.
- Model değişirse indeks boşaltılıp yeniden kurulur.

İndeks şu durumlarda güncellenir: `beyin.py sync`; embedding `off` değilken `context --embedding`; embedding `off` değilken ve Jev çağrılabiliyorken `context --jev`; hiçbir hook'un beklemediği arka plan bakım işçisi. Her turdaki hook ve oturum açılışı indeksi güncellemez, beklemez. `beyin.py recover-views` yalnız ağsız temizlik yapar.

### Her turda

Embedding yalnız Jev'in `auto_context` yoluna ek aday verir:

```mermaid
flowchart TD
    P[Mesaj] --> S[Sözcük araması:<br/>kesin eşleşmeler ve gevşek adaylar]
    P --> Q{Jev on + auto_context,<br/>embedding on/shadow,<br/>mesaj uygun?}
    Q -- hayır --> N[Embedding isteği yok]
    Q -- evet --> E[Mesaj OpenRouter'da embed edilir<br/>en çok 2 s, sözcük aramasıyla aynı anda]
    E --> R[İndeksteki en yakın 5 uygun not]
    R -- "on" --> H[Jev'in aday havuzu<br/>en çok 8 kart]
    R -- "shadow" --> C[Yalnız sayaç yazılır]
    S --> H
    N --> H
    H --> J[Tek Jev isteği:<br/>konu kapısı + not başına puan]
    J --> D{Puan ≥ 0,60?}
    D -- evet --> A[Not bağlama eklenir]
    D -- hayır --> X[Eklenmez]
```

1. Mesaj uygunsa bir iş parçacığında embed edilir; bu sırada sözcük adayları toplanır.
2. İndeksteki notlar `0,5 × bütün-not benzerliği + 0,5 × en iyi pasaj benzerliği` ile sıralanır. Yalnız Jev'in gevşek havuzuna zaten girebilecek notlar aday olur (aynı görünürlük, güven, tazelik, `superseded`, `daily/` ve hariç klasör kuralları, uzak gönderim kuralları ve sorgu anında yeniden sır taraması). En çok 5 not.
3. Bu notlar havuzda sözcükle bulunan gevşek adaylardan önce gelir; kesin eşleşmeler her zaman ilk sıradadır. Havuz yine en çok 8 karttır. Yalnız anlamla bulunan notun kartı embedding'in en iyi bulduğu pasajdan kurulur.
4. Jev hepsini tek istekte puanlar. Konu kapısı 0,25'in altındaysa hiçbir not eklenmez; gevşek aday yalnız 0,60 ve üstünde eklenir.
5. Embedding isteği zaman aşımına uğrar, hata verir, günlük bütçe dolmuşsa veya indeks okunamazsa o tur yalnız sözcük adaylarıyla devam eder. Jev yine çalışır; kayda bir teşhis kodu yazılır.

Zaman: hook'un bütçesi 3,8 s'dir ve Jev en geç başlangıçtan 3,5 s sonra bitmelidir. Embedding en çok `min(query_timeout, kalan süre − 1 s)` bekler; Jev'e her zaman en az yaklaşık 1 s kalır. Jev yine en çok 2 s bekler. Bu sınırlar gerçek hook süreciyle test edilir.

Embedding isteği şu durumlarda **hiç gönderilmez**: Jev `on` değil veya `auto_context` kapalı; Jev sağlayıcısının eşikleri ölçülmemiş; Jev anahtarı veya `OPENROUTER_API_KEY` yok; mesaj 12 karakterden kısa, yalnız onay sözcüklerinden oluşuyor ("tamam devam et") veya sır taramasına takılıyor; kesin eşleşmeler 8 kartlık havuzu doldurmuş; indeks boş veya başka bir modelle kurulmuş; günlük bütçe dolmuş; turda Jev için yeterli süre kalmamış.

### Modlar

| Mod | İndeks | Her turdaki hook | `context --jev` | `context --embedding` |
| --- | --- | --- | --- | --- |
| `off` | güncellenmez; varsa yalnız ağsız temizlenir | bugünkü gibi, istek yok | bugünkü gibi | sonuç yok (`embedding_off`), istek yok |
| `shadow` | kurulur ve güncellenir | mesaj embed edilir, kaç notun havuza gireceği sayılır; Jev isteği, Jev'in süresi ve sonuç değişmez, hook Jev'den sonra sayaç için biraz bekler | mesaj embed edilir, havuz değişmez, sayaç yazılır | mesaj embed edilir ama sonuç gösterilmez (`embedding_shadow`) |
| `on` | kurulur ve güncellenir | anlamla bulunan notlar Jev'e aday olur | anlamla bulunan notlar havuza katılır | kapısız anlamsal sonuçlar |

Gölge mod, kendi kasanızda embedding'in kaç turda yeni aday getireceğini görmek içindir: `embedding-calls.jsonl` içindeki `auto_context_shadow` satırlarında `new_to_pool` sayısı. Gölge modda da mesajlar ve not metni OpenRouter'a gider.

### Elle aramalar

- **`context "<soru>" --project P --jev`**: embedding `on` iken ve Jev gerçekten çağrılabiliyorsa (mod `off` değil, acil kapatma yok, `context` özelliği açık, Jev sağlayıcısının anahtarı var) soru bir kez embed edilir. Bu proje ve kitledeki en çok 8 not, sözcük adaylarıyla dönüşümlü olarak Jev'in elle havuzuna katılır (havuz yine en çok 16 kart). Puanlama `context --jev`'in kuralıdır ([JEV.md](JEV.md)); kartlar notun ilk 800 karakterini taşır. Jev çağrılamıyorsa soru embed edilmez ve indeks ağa çıkılarak güncellenmez.
- **`context "<soru>" --embedding`**: sizin açıkça istediğiniz **kapısız** anlamsal arama. Sözcük araması sonuçları (`records`) değişmez; yanında ayrı bir `embedding` bloğu gelir: varsayılan 5, `--limit` ile en çok 10 sonuç; her biri için başlık, kaynak, puan, not ve pasaj benzerliği, en iyi pasajın başlığı ve en çok 600 karakterlik kesit. Bu sonuçlar Jev'den geçmez; en yakın notlar soruyu cevaplamasa da listelenir. `--project`, `--audience` ve `--status` süzgeçleri uygulanır. `--jev`, `--list`, `--no-sync` ve `--also` ile birlikte kullanılamaz. Elle aramalarda embedding isteği en çok 5 s bekler.

### Neden Jev gerekli

Embedding puanı "konuya yakın" ile "cevabı içeriyor" arasını ayıramıyor. `beyin-retrieval-eval` deposundaki bağımsız ölçümde (95 notluk sentetik Türkçe kasa, geliştirme seti) embedding puanı eşiği, ilgisiz istemlerin en çok %25'inde not verecek şekilde ayarlandığında, konuya yakın ama kasada cevabı olmayan istemlerin %60'ında (10'da 6) yine not teslim etti ("doğum izni kaç hafta" gibi). Aynı embedding adayları motorun eşikleriyle (konu kapısı 0,25, kurtarma 0,60) Jev'e sorulunca doğru not ilk sırada %92, ilgisiz istemde not %0 oldu. Bu yüzden embedding hook'ta yalnız aday üretir; karar Jev'indir.

## Gizlilik ve veri akışı

| Ne gider | Ne zaman | Nereye |
| --- | --- | --- |
| Uygun notun başlığı ve metni (bütün not en çok 6.000 karakter) ve pasajları | indeks kurulurken ve not değiştikçe (`sync`, bakım işçisi, elle aramalar) | `POST https://openrouter.ai/api/v1/embeddings` |
| Mesaj veya soru (en çok 2.000 karakter) | uygun hook turları (yukarıdaki koşullar), `context --jev` ve `context --embedding` | aynı uç nokta |

Uç nokta sabittir; yönlendirme (redirect) reddedilir; tanımlı bir HTTPS proxy kullanılır. İstek gövdesi yalnız model adı ve metinlerdir. OpenRouter isteği modeli barındıran bir alt sağlayıcıya iletir; Beyin cevaptan yalnız vektörleri, token sayısını ve ücreti alır.

Hiç gönderilmeyenler (indeks kurulurken ve her sorguda yeniden denetlenir; kural Jev'inkiyle aynıdır ve testle eşlenir):

- `private` notlar, `remote_allowed: false` ve `sensitivity: sensitive` kayıtlar,
- `daily/` ve `receipts/` altındaki notlar, `retrieval.json` `strict_exclude` klasörleri, `superseded` kayıtlar, hassas klasör adları (`sifre`, `vergi` vb.), güvenilmeyen ve kaynağı değişmiş kayıtlar,
- başlığı veya metni yerel sır taramasına takılan notlar,
- 12 karakterden kısa, yalnız onay sözcüklerinden oluşan veya sır taramasına takılan mesajlar; arka plan görev bildirimi gibi sentetik istemlerde hook bağlam aramaz.

Sır taraması bütün hassas bilgileri tanıma garantisi değildir. Bir notu hiç göndermemek için `remote_allowed: false` veya `visibility: private` kullanın.

Makinede kalanlar (state dizininde, hepsi 0600):

| Dosya | İçerik |
| --- | --- |
| `embedding.json` | ayarlar; yalnız `beyin.py embedding` yazar |
| `embedding-index.sqlite3` | vektörler (float32), kayıt kimlikleri, içerik hash'leri, pasaj aralıkları, vektör boyutu. **Not metni, başlık, dosya yolu, mesaj veya mesaj vektörü yoktur.** Mesaj vektörleri hiç saklanmaz. |
| `embedding-budget.json` | bugünkü istek sayısı (`{"day": "...", "calls": n}`) |
| `embedding-calls.jsonl` (ve `.1`) | yalnız sayaçlar: amaç, yol, metin sayısı, hata kodu, gecikme, token, ücret. Mesaj, not metni, vektör, kimlik ve anahtar yazılmaz. 512 KB'ta `.1` adına taşınır. |
| `embedding-index.lock`, `embedding-budget.lock` | kilit dosyaları |

Silme ve kapatma:

- `python3 beyin.py embedding off`: ağ ve sorgu durur. İndeks dosyası kalır, artık güncellenmez; yalnız uygunluğunu yitiren notların vektörleri silinmeye devam eder. Çıktı bunu söyler:

  ```text
  Indeks dosyasi korundu (embedding-index.sqlite3): artik guncellenmez, uygunlugunu yitiren notlarin vektorleri yine silinir. Silmek icin: beyin.py embedding off --purge
  ```

- `python3 beyin.py embedding off --purge`: ayrıca indeks dosyasını siler ("Indeks dosyasi silindi"). Bir güncelleme indeksi yazarken `index_busy` ile reddedilir; biraz sonra tekrar deneyin.
- Acil kapatma: `BEYIN_EMBEDDING_DISABLE=1` ortam değişkeni (yalnız `1` değeri sayılır) veya state dizinine boş bir `embedding.disabled` dosyası. Kayıtlı mod değişmez; `status` "Embedding: kapali (kayitli: acik)" gösterir. Değişkeni kaldırınca veya dosyayı silince kayıtlı moda dönülür.
- Yukarıdaki dosyaların hepsi türetilmiş veridir ve elle silinebilir. `embedding.json` silinip indeks kalırsa `sync` ve bakım işçisi indeksi yalnız ağsız temizlemeye devam eder. Bu özellikten önceki sürümler bu dosyaları okumaz.

## Maliyet, sınırlar ve performans

| Sınır | Varsayılan | Ne olur |
| --- | --- | --- |
| Hook'ta embedding bekleme (`query_timeout`) | 2,0 s (en çok 2,0) | Aşılırsa o tur sözcük adaylarıyla devam eder (`deadline_exceeded`). |
| Elle aramalarda embedding bekleme | 5 s (ayarlanmaz) | Aşılırsa anlamsal sonuç veya aday gelmez. |
| İndeks isteği başına (`index_timeout`) | 20 s | İstek başarısız sayılır, o güncelleme biter. |
| Bir indeks güncellemesinin toplam süresi (`index_seconds`) | 30 s | Kalan notlar sonraki güncellemeye kalır (`deadline_reached`). |
| Güncelleme başına istek (`max_calls_per_sync`) | 32 istek (istek başına 32 metin) | Kalan notlar bekler (`sync_budget_reached`). |
| Günlük istek (`max_calls_per_day`) | 2.000 (yerel takvim günü; indeks + sorgu, başarısızlar dahil) | Hiçbir istek gönderilmez (`daily_budget_exhausted`). |

- Her istek gönderilmeden önce kilit altında günlük sayaca işlenir; eşzamanlı turlar ve komutlar sınırı aşamaz.
- Başarısız veya yavaş bir API hiçbir zaman `sync`'i, bir komutu veya turu başarısız yapmaz. Bitmiş notlar korunur, kalanlar `pending` olarak sonraki güncellemeye kalır.
- Aynı anda en çok 4 indeks isteği gider. Notlar en kısadan uzuna işlenir ve bir not hiçbir zaman iki isteğe bölünmez; uzun bir not ötekileri bekletemez.
- 402 (kredi yok), 403 (harcama sınırı) ve 429 cevapları istek başarısız sayılır; sonuç yerel kalır.

Kasa büyüklüğü: hook'ta indeks her turda baştan okunur ve saf Python ile kaba kuvvetle puanlanır (ek kütüphane yok). Geliştirme makinesinde (macOS, Python 3.14) sentetik 1.024 boyutlu vektörlerle yükleme + puanlama ortancası:

| Vektör (yaklaşık not) | İndeks dosyası | Süre |
| --- | --- | --- |
| ~400 (100 not) | 1,9 MB | 7 ms |
| ~2.000 (500 not) | 9,3 MB | 34 ms |
| ~20.000 (5.000 not) | 93 MB | 337 ms |

Birkaç yüz nota kadar bu süre önemsizdir. ~20.000 vektörde 0,3 s doğrudan Jev'in süresinden düşer; yavaş bir embedding cevabıyla birleşince tur bütçeye sığmayabilir. Bu ölçekte açmanızı önermiyoruz. Python 3.12'de süreler benzer (6 / 30 / 302 ms). Ham veri: `beyin-retrieval-eval/engine_runs/embedding-scale-3.*.json`.

İlk kurulum süresi: bir `sync` en çok 32 × 32 = 1.024 metin embed eder. Ölçülen kasada not başına ortalama 4 metin vardı (102 not, 401 vektör); buna göre bir `sync` yaklaşık 250 not işler. Daha büyük bir kasada ilk kurulum birkaç `sync` veya bakım işçisi turu sürer.

## Ölçülen sonuçlar

Sınırlar (bir kez, hepsi için): tek bir sentetik Türkçe kasa (95 bilgi notu + 10 günlük not, tek yazar), tek model (`baai/bge-m3`), canlı OpenRouter, yapılandırma başına tek koşu. Gerçek bir kasada (binlerce not, kod, tablo, karışık dil) isabet daha düşük, benzer notların karışması daha sık olabilir. Tek canlı koşular birbirinden birkaç soru farklı çıkar: Jev'in puanı eşiğe yakın notlarda koşudan koşuya eşiğin iki yanına düşebilir ve embedding zaman aşımları her koşuda başka turlara denk gelir. Bu yüzden birkaç soruluk farkları iyileşme veya gerileme olarak okumayın. Windows'ta ve Python 3.11'de ölçülmedi.

Aşağıdaki tablo kurulu üründe, kurulumun yazdığı gerçek hook komutuyla ölçüldü (2026-12-02, commit `2871529d`, inceleme düzeltmelerinden sonra). Sorular hiçbir uygulayıcının görmediği **holdout** setinden geldi. "Doğru not ilk sırada" teslim edilebilir 145 sorudan kaçında doğru notun ilk sırada geldiği; "yalnız yanlış not" doğru not gelmeden başka not gelen soru sayısı; "ilgisiz istemde not" 31 ilgisiz istemden kaçına not eklendiğidir.

<!-- HOLDOUT-TABLE: kurulu ürün, holdout seti, son koşu (engine_runs/embedding-e2e-holdout-final.json). Sayılar değişirse bu blokla birlikte "Açmalı mıyım?" ve aşağıdaki okuma notlarındaki aralıkları da güncelleyin. -->
| Yapılandırma | Doğru not ilk sırada (145) | Yalnız yanlış not | İlgisiz istemde not (31) | Hook süresi ortanca / p95 |
| --- | --- | --- | --- | --- |
| Her şey kapalı | 60 (%41) | 23 | 11 | 0,29 / 0,29 s |
| Jev açık (`auto_context`), embedding kapalı | 81 (%56) | 1 | 2 | 0,76 / 0,86 s |
| Jev açık, embedding `shadow` | 82 (%57) | 1 | 1 | 0,93 / 1,76 s |
| **Jev açık + embedding açık** | **119 (%82)** | **0** | **2** | **1,35 / 2,07 s** |
| Embedding açık, Jev kapalı | her soru ve istemde "her şey kapalı" ile aynı; embedding isteği 0 | | | |
| `context --jev`, embedding kapalı → açık | 88 → 139 | 6 → 0 | 2 → 4 | |
| `context --embedding` (kapısız) | 124 | 6 | 31 | |

Aynı holdout seti düzeltmelerden önceki kodla da bir kez ölçüldü: Jev + embedding 122 (%84), ilgisiz istemde not 1, hook 1,42 / 2,60 s; Jev tek başına 81, 3 ve 1,01 / 1,49 s. 122 ile 119 arasındaki fark tek koşular arasındaki olağan oynamadır (gölge mod teslimi hiç değiştirmediği hâlde son koşuda Jev tek başına satırından bir soru ve bir istem farklı çıktı).
<!-- /HOLDOUT-TABLE -->

Okuma notları:

- **Asıl kazanç farklı sözcüklerle sorulan sorulardadır.** Notla hiç ortak sözcüğü olmayan 58 soruda Jev tek başına holdout'ta 2'sini, geliştirme setinde 0'ını; Jev + embedding holdout'ta 36'sını, geliştirme setinde 44'ünü çözdü.
- **Gürültü artmadı.** Jev açıkken ilgisiz istemlerden not alanların sayısı embedding eklenince artmadı (holdout son koşu 31'de 2 → 2, önceki koşu 3 → 1; geliştirme setinde 32'de 2 → 2). Holdout son koşuda ve geliştirme setinde bu istemlerin hepsi konu kapısını geçen ajan komutlarıydı.
- **`context --embedding` bir arama aracıdır, kapı değildir.** Çok soruyu doğru bulur ama ilgisiz her isteme de sonuç döndürür; tasarım gereği.
- **Jev kapalıyken embedding açık olmak hiçbir şeyi değiştirmez** ve hiç istek göndermez.
- **Gölge mod teslimi değiştirmez ama hook'u biraz uzatır:** Jev cevap verdikten sonra hook, sayacı yazmak için embedding cevabını kendi sınırı kadar bekler (son koşuda Jev tek başına göre ortanca +0,17 s, p95 +0,9 s).
- **Zaman aşımı:** hook'taki embedding isteklerinden 2 s sınırında zaman aşımına uğrayanlar: geliştirme koşusunda 180'de 8, holdout son koşuda 181'de 1 (gölge modda 181'de 3). O turlar sözcük adaylarıyla devam etti.
- **İndeks:** 102 uygun not 401 vektör, 1,9 MB; ilk `sync` 13-14 istek ve 7-11 s (iki koşu); değişiklik yokken sonraki `sync` 37 ms ve 0 istek.

Geliştirme setinin ayrıntılı tablosu, ıskaların teşhisi ve parametrelerin nasıl seçildiği bu belgenin sonundaki [Ek](#ek-geliştirme-seti-ölçümü) bölümlerindedir.

## Komut ve ayar başvurusu

### Komutlar

| Komut | Ne yapar |
| --- | --- |
| `beyin.py embedding status` | Yalnız okur; hiçbir dosya yazmaz. |
| `beyin.py embedding on` / `shadow` / `off` | Modu yazar (`embedding.json`), durumu ve `"changed": true` döndürür. |
| `beyin.py embedding off --purge` | Kapatır ve indeks dosyasını siler. `--purge` yalnız `off` ile kabul edilir. |
| `… on --model M` | Embedding modelini seçer (`sağlayıcı/model` biçimi, varsayılan `baai/bge-m3`). Başka modeller kabul edilir ama ölçülmedi; model değişince indeks yeniden kurulur. |
| `… on --provider openrouter` | Tek geçerli değer; dosya biçimi ileride büyüyebilsin diye vardır. |
| `beyin.py context "<soru>" --embedding` | Kapısız anlamsal sonuçlar (yukarıda). |
| `beyin.py context "<soru>" --project P --jev` | Embedding `on` iken anlamla bulunan notlar da Jev'in havuzuna girer. |
| `beyin.py sync` | İndeksi kurar ve günceller; sonuç `--json` çıktısında `embedding_index`. |
| `beyin.py doctor` | Embedding açıksa tek satır özet ve hook'ta etkisizse nedeni. |

Komut anahtar kabul etmez ve yazdırmaz. Kaynak depodan aynı komutlar: `python3 scripts/beyin_v3.py --vault /yol/kasa --state /yol/state embedding status`.

Hatalar (çıkış kodu 1, `embedding.json` değişmez): `embedding_model_invalid` (model adı biçimi), `provider_unknown` (bu sürümün tanımadığı sağlayıcı), `config_invalid` (bozuk dosya; komut üzerine yazmaz), `--purge works only with embedding off`, `index_busy` (`--purge` sırasında süren güncelleme).

### `embedding.json`

Komut dosyayı atomik ve 0600 izinle yazar, elle eklenmiş geçerli anahtarları korur. Bilinmeyen bir anahtar dosyayı geçersiz yapar; geçersiz dosya embedding'i kapalı sayar ve komut ona dokunmaz. Komutun yazdığı en küçük dosya:

```json
{"provider": "openrouter", "mode": "on"}
```

| Anahtar | Varsayılan | İzin verilen | Anlamı |
| --- | --- | --- | --- |
| `mode` | `off` | `off`, `shadow`, `on` | Yukarıdaki modlar. |
| `provider` | `openrouter` | `openrouter` | Her zaman açıkça yazılır; tanınmayan değer `provider_unknown` ile kapalı demektir. |
| `model` | `baai/bge-m3` | `sağlayıcı/model` | Yalnız `baai/bge-m3` ölçüldü. |
| `env_file` | yok | mutlak yol, en çok 64 KB | `OPENROUTER_API_KEY=...` satırı olan dosya; ortam değişkeni varsa o kazanır. |
| `query_timeout` | 2,0 | 0,1-2,0 s | Hook'ta embedding bekleme sınırı. |
| `index_timeout` | 20,0 | 1-60 s | İndeks isteği başına sınır. |
| `index_seconds` | 30 | 1-600 s (tam sayı) | Bir indeks güncellemesinin toplam süresi. |
| `max_calls_per_sync` | 32 | 1-1.000 (tam sayı) | Güncelleme başına istek. |
| `max_calls_per_day` | 2.000 | 1-100.000 (tam sayı) | Yerel takvim günü başına bütün istekler. |

### `embedding status` alanları

| Alan | Anlamı |
| --- | --- |
| `mode`, `saved_mode`, `kill_switch` | Geçerli mod, dosyadaki mod, acil kapatma. Acil kapatma açıkken `mode` `off` olur. |
| `configured`, `config_valid`, `diagnostics`, `warning` | `embedding.json` var mı, geçerli mi; geçersizse neden (`config_invalid`, `provider_unknown`). |
| `provider`, `model`, `endpoint`, `budgets` | Etkin ayarlar ve sınırlar. |
| `key_variable`, `key_checked`, `key_present` | Anahtar değişkeninin adı ve var olup olmadığı. Mod `off` iken anahtara bakılmaz: `key_checked: false`, `key_present: false` ve insan çıktısında "Anahtar: yok" görünür. |
| `index.present`, `notes`, `passages`, `vectors`, `bytes`, `dim` | İndeksin boyu. |
| `index.model`, `index.matches_config` | İndeksin kurulduğu model ve ayarla uyuşup uyuşmadığı; `false` ise sonraki `sync` yeniden kurar. |
| `index.last_indexed_at`, `capped_notes`, `capped_reason` | Son güncelleme zamanı; 31 pasaj sınırına takılan not sayısı ve açıklaması. |
| `last_24h.query_calls`, `index_calls`, `http_requests`, `texts`, `degraded`, `codes`, `cost` | Son 24 saatteki istekler, başarısızlar, hata kodları ve OpenRouter'ın bildirdiği ücret (USD). |
| `last_24h.query_median_latency_ms`, `query_p95_latency_ms` | Başarılı sorgu isteklerinin gecikmesi. |
| `last_24h.hook_turns`, `hook_rescued` | Embedding'in Jev'e aday verdiği turlar ve yalnız anlamla bulunup eklenen notlar. |
| `last_24h.last_index_update` | Son indeks güncellemesinin sonucu, kodu, biten ve bekleyen not sayısı. |
| `budget_today.calls`, `limit`, `exhausted` | Bugünkü istek sayacı. |
| `notice` | Mod `off` değilken neyin nereye gittiğinin özeti. |
| `hook_effect.active`, `reason`, `fix`, `message` | Embedding her turdaki hook'u etkiliyor mu; etkilemiyorsa neden ve düzeltme komutu (aşağıda). |
| `index_file.kept`, `deleted`, `next` | Yalnız `embedding off` çıktısında: indeks dosyası kaldı mı, silindi mi, silme komutu. |

### `hook_effect.reason`

| Kod | Anlamı | Düzeltme |
| --- | --- | --- |
| `jev_not_configured` | `jev.json` yok | `beyin.py jev on --enable auto_context` |
| `jev_config_invalid` | `jev.json` bozuk | dosyayı düzeltin veya silin, sonra `jev on --enable auto_context` |
| `jev_off` | Jev kapalı | `beyin.py jev on --enable auto_context` |
| `jev_kill_switch` | Jev acil kapatması açık | `jev.disabled` dosyasını silin veya `BEYIN_JEV_DISABLE`'ı kaldırın |
| `auto_context_disabled` | `auto_context` kapalı | `beyin.py jev on --enable auto_context` |
| `jev_shadow` | Jev gölge modda | `beyin.py jev on` |
| `jev_thresholds_unverified` | Jev sağlayıcısının eşikleri ölçülmemiş | `beyin.py jev on --provider openrouter` (veya `typesafe`) |
| `jev_key_missing` | Jev sağlayıcısının anahtarı yok | `beyin.py jev status` hangi değişkeni beklediğini gösterir |
| `context_mode_not_turn` | bağlam modu `turn` değil | `beyin.py preferences --context-mode turn` |
| `embedding_key_missing` | `OPENROUTER_API_KEY` yok | anahtarı ortama veya `env_file`'a koyun |

### Teşhis kodları

| Kod | Nerede | Anlamı ve yapılacak |
| --- | --- | --- |
| `embedding_not_configured` | `context --embedding` | `embedding.json` yok; `embedding on`. |
| `embedding_off` | `context --embedding` | Mod `off`; istek gönderilmedi. |
| `embedding_shadow` | `context --embedding` | Gölge mod: soru gönderildi, sonuç gösterilmez; `embedding on`. |
| `query_too_short`, `query_acknowledgement`, `query_sensitive` | sorgular | Soru 12 karakterden kısa, yalnız onay sözcükleri veya sır taramasına takıldı; gönderilmedi. |
| `credentials_missing` | sorgular, indeks | `OPENROUTER_API_KEY` yok; gönderilmedi. |
| `daily_budget_exhausted` | her yer | Günlük sınır doldu; ertesi gün açılır veya `max_calls_per_day` yükseltilir. |
| `budget_unavailable` | her yer | Bütçe sayacı kilitlenemedi veya yazılamadı (ör. salt okunur state); gönderilmedi. |
| `deadline_exceeded` | sorgular, indeks | Zaman aşımı. |
| `http_unauthorized`, `http_payment_required`, `http_forbidden`, `http_rate_limited`, `http_server_error`, `http_error` | sorgular, indeks | OpenRouter 401, 402, 403, 429, 5xx veya başka bir HTTP hatası verdi. |
| `response_invalid`, `response_too_large`, `redirect_rejected`, `request_failed` | sorgular, indeks | Cevap kullanılamadı veya bağlantı kurulamadı. |
| `index_unreadable` | sorgular | İndeks okunamadı; o turda yalnız embedding adayları kaybolur. `sync` yeniden kurar. |
| `network_not_requested` | indeks | Bu yol ağa çıkmaz (`recover-views`, Jev çağrılamazken `context --jev`); yalnız ağsız temizlik yapıldı. |
| `sync_budget_reached`, `deadline_reached` | indeks | Güncelleme sınırı doldu; kalanlar sonraki `sync`'te. |
| `index_busy` | indeks | Başka bir güncelleme sürüyor; bu güncelleme atlandı. |
| `index_unavailable`, `index_failed` | indeks | İndeks dosyası açılamadı veya güncelleme beklenmedik bir hata verdi; `sync` başarısız olmaz. |
| `dimension_changed` | indeks | Model farklı boyutta vektör döndürdü; indeks baştan kuruluyor. |

`sync --json` çıktısındaki `embedding_index.status`: `ok`, `off` (mod kapalı, yalnız temizlik), `skipped` (anahtar yok, ağ istenmedi veya kilit dolu), `degraded` (bir istek başarısız) veya `config_invalid`.

## Sorun giderme

| Belirti | Olası neden | Ne yapmalı |
| --- | --- | --- |
| Embedding açık ama sonuçlar değişmedi | Jev kapalı, gölge modda, `auto_context` kapalı veya bağlam modu `turn` değil | `beyin.py embedding status`; "Hook uzerinde etkisi yok (...)" satırındaki komutu çalıştırın. |
| `status` "Indeks: henuz yok" diyor | `sync` hiç çalışmadı veya anahtar yoktu | `beyin.py sync`, sonra `embedding status`. |
| İndeks var ama hiç aday gelmiyor | indeks başka bir modelle kuruldu (`index.matches_config: false`) | `beyin.py sync` yeniden kurar; o zamana kadar aday yoktur. |
| "Son indeks guncellemesi: N not bekliyor" | büyük kasa, güncelleme sınırı veya bütçe | Birkaç kez `beyin.py sync`; `last_24h.last_index_update.code` nedeni söyler. |
| "Anahtar (OPENROUTER_API_KEY): yok" | anahtar bu kabukta yok; veya mod `off` (anahtara bakılmaz) | Kabukta `echo ${OPENROUTER_API_KEY:+var}`; istemci başka bir ortamdan başlıyorsa `env_file`. |
| Komutta çalışıyor, hook'ta çalışmıyor | istemcinin ortamında anahtar yok | Anahtarı `env_file` ile verin (hem `jev.json` hem `embedding.json`). |
| "Bugunku istek butcesi: … (doldu)" | `max_calls_per_day` doldu | Ertesi gün kendiliğinden açılır; gerekirse `embedding.json` içinde yükseltin. |
| `last_24h.codes` içinde `http_unauthorized` | anahtar geçersiz | OpenRouter'da anahtarı kontrol edin. |
| `http_payment_required` veya `http_forbidden` | kredi bitti veya harcama sınırı | OpenRouter hesabını kontrol edin; bu arada sonuçlar yereldir. |
| `http_rate_limited` | OpenRouter hız sınırı | Bekleyin; turlar yerel sonuçla devam eder. |
| Hook yavaşladı | her uygun turda iki ağ isteği art arda | `query_p95_latency_ms`'e bakın; `query_timeout`'u düşürün (zaman aşımında tur yerel devam eder) veya `embedding off`. |
| Sık `deadline_exceeded` | embedding uç noktasının yavaş dönemi | Kendiliğinden geçer; sürekliyse `embedding off`. |
| `budget_unavailable` | state dizini yazılamıyor | State dizininin yazılabilir olduğunu kontrol edin. |
| `embedding off --purge` `index_busy` verdi | o anda bir güncelleme sürüyor | Biraz sonra tekrarlayın. |
| Tamamen kaldırmak | | `beyin.py embedding off --purge`, sonra isterseniz `embedding.json` ve `embedding-*` dosyalarını silin. |

## Sık sorulanlar

**Jev olmadan çalışır mı?** Her turdaki bağlamda hayır: Jev `on` ve `auto_context` açık değilse hook hiç embedding isteği göndermez. `context --embedding` Jev'siz çalışır, ama sonuçları kapısızdır.

**Çevrimdışı veya yerel bir modelle çalışır mı?** Hayır. Tasarım kararıyla tek sağlayıcı OpenRouter'dır ([karar notu](decisions/embedding-candidates.md)).

**Jev'i TypeSafe'ten kullanıyorum; embedding için ne gerekir?** Yalnız `OPENROUTER_API_KEY`. Jev sağlayıcısı değişmez; embedding kendi anahtarını okur.

**Hangi model? Değiştirebilir miyim?** Varsayılan `baai/bge-m3`; Türkçe ve İngilizce dahil çok dilli bir modeldir. `beyin.py embedding on --model sağlayıcı/model` ile değiştirilebilir, ama eşikler ve sıralama yalnız bge-m3 ile ölçüldü. Model değişince indeks baştan kurulur.

**Notlarımı değiştirince ne olur?** Değişen notun vektörleri hemen silinir ve sonraki güncellemede yeniden üretilir; arada not sözcükle bulunur. Sorgu anında içerik hash'i de karşılaştırılır; eski bir vektör yeni metne uygulanmaz.

**Bir notu `private` yaptım; indekste kalır mı?** Sorgu anında hemen dışarıda kalır; vektörleri sonraki güncellemede (embedding kapalı olsa da) silinir.

**Kapatınca ne olur?** `embedding off` ile ağ ve sorgu durur, hook bugünkü gibi çalışır. İndeks dosyası kalır; `--purge` siler.

**Ücreti nereden görürüm?** `embedding status --json` içinde `last_24h.cost` (OpenRouter'ın bildirdiği USD). Jev'in ücreti `jev-calls.jsonl` içindeki `cost` alanındadır.

**Hangi platformlarda denendi?** Ölçümler macOS'ta (Python 3.14, ölçek ölçümü ayrıca 3.12) yapıldı. Kod Windows'a özgü kilit yolunu içerir ve çevrimdışı testler onu taklit eder, ama özellik Windows'ta ve Python 3.11'de çalıştırılmadı.

## Ek: geliştirme seti ölçümü

Bu bölüm ve sonraki "Parametreler" bölümü tasarımın kaydıdır; özelliği kullanmak için okumanız gerekmez.

Ölçüm (2026-12-02, canlı OpenRouter, tek koşu, inceleme düzeltmelerinden önceki kod). Bu daldan üretilen release ZIP'i yönlendirilmiş bir ev dizininde temiz kuruldu; `beyin-retrieval-eval` deposunun geliştirme setleri (`paraphrase_v2_dev`: 105 sentetik Türkçe not, 30 niyet × 5 ifade = 150 soru; `controls_v2_dev`: 32 ilgisiz istem) gerçek Markdown dosyası olarak yazılıp `beyin.py sync` ile indekslendi. Sorular kurulumun yazdığı `UserPromptSubmit` hook komutundan ve kurulu `beyin.py context` komutundan soruldu. Jev: OpenRouter, `~typesafe/jev-latest` (cevap veren `typesafe/jev-1.14-20261014`). Hedefi `daily/` olan 5 soru ayrı sayıldı; aşağıdaki 145 teslim edilebilir sorudur. Betik ve ham veri: `beyin-retrieval-eval/engine_runs/embedding_e2e.py`, `embedding-e2e-dev.json`.

| Yapılandırma / yol | Doğru not ilk sırada (145) | Yalnız yanlış not | Boş | Tune / validate doğru (70 / 75) | Not gelen kontrol (32): everyday / agent / near_miss | Ortanca / p95 süre |
| --- | --- | --- | --- | --- | --- | --- |
| (a) her şey kapalı, hook | 63 | 23 | 57 | 28 / 35 | 5 (1 / 0 / 4) | 330 / 343 ms |
| (b) Jev on + `auto_context`, embedding yok, hook | 75 | 6 | 64 | 32 / 43 | 2 (0 / 2 / 0) | 883 / 1.162 ms |
| (c) Jev on, embedding `shadow`, hook | 75 | 6 | 64 | 32 / 43 | 2 (0 / 2 / 0) | 1.638 / 2.867 ms |
| **(d) Jev on, embedding `on`, hook** | **125** | **2** | **17** | **56 / 69** | **2 (0 / 2 / 0)** | **1.587 / 2.771 ms** |
| (e) embedding `on`, Jev kapalı, hook | 63 | 23 | 57 | 28 / 35 | 5 (1 / 0 / 4) | 352 / 360 ms |
| (b) `context --project eval --jev` | 80 | 8 | 57 | 38 / 42 | 3 (0 / 3 / 0) | 816 / 1.201 ms |
| (d) `context --project eval --jev` | 134 | 2 | 8 | 66 / 68 | 3 (0 / 3 / 0) | 1.756 / 2.926 ms |
| (d) `context --embedding` (kapısız) | 126 | 6 | 1 | 55 / 71 | 31 (11 / 10 / 10) | 982 / 2.160 ms |

İfade başına doğru not ilk sırada (29'ar soru; `lexical` ve `inflected` notun sözcüklerini, `partial` en az bir ortak kökü, `para_a` ve `para_b` hiç ortak kök taşımaz):

| Yapılandırma / yol | lexical | inflected | partial | para_a | para_b |
| --- | --- | --- | --- | --- | --- |
| (a) hook | 29 | 29 | 5 | 0 | 0 |
| (b) hook | 29 | 29 | 17 | 0 | 0 |
| (d) hook | 29 | 29 | 23 | 22 | 22 |
| (b) `context --jev` | 29 | 28 | 23 | 0 | 0 |
| (d) `context --jev` | 29 | 28 | 26 | 26 | 25 |
| (d) `context --embedding` | 29 | 29 | 22 | 24 | 22 |

- **(e) = (a).** Hook (a) ile soru ve kontrol başına birebir aynı kayıtları verdi ve hiç embedding isteği yapmadı.
- **(c) eski gölge mod davranışıdır.** Ölçülen kod gölge modda embedding beklemesini Jev'den önce ekliyor ve Jev'in zaman sınırını kısaltıyordu (süreler (b)'nin neredeyse iki katı). İnceleme bunu düzeltti: gölge modda Jev beklemez ve zaman sınırı kısalmaz (test: `test_shadow_logs_and_changes_neither_the_request_nor_the_result`). Düzeltilmiş kodla holdout son koşuda gölge mod Jev tek başına göre ortanca 0,17 s, p95 0,9 s ekledi (sayaç için Jev'den sonraki bekleme). Gölge mod 172 turda anlamla bulunan 406 notun havuza gireceğini kaydetti.
- **(d) hook:** başka sözcüklerle sorulan 58 sorunun 44'ü çözüldü ((b)'de 0). Yalnız yanlış not 6'dan 2'ye indi; kontrol istemlerindeki 2 kayıt (b) ile aynı iki ajan komutudur. 180 turda Jev 71 notu kurtardı ((b): 18), bunların 42'si yalnız anlamla bulunan notlardı.
- **Günlük hedefli 5 soru:** hiçbir yolda hook doğru notu getirmez (tasarım). (d)'de 4'ünde kullanıcının diş tedavisi notu geldi; soru kedinin diş temizliği hakkındaydı.
- **Çağrılar ve süre:** (d)'de hook turu başına 1 embedding + 1 Jev isteği. Hook'ta 180 embedding isteğinin 8'i 2 s sınırında zaman aşımına uğradı. Başarılı embedding isteklerinin gecikmesi ortanca 740 ms, p95 1,78 s (bütün yollar); Jev `auto_context` ortanca 444 ms, p95 679 ms.
- **Harcama (bu koşu):** Jev 0,163 USD (hook ve `context --jev`), embedding 0,0005 USD; embedding'in yaklaşık 0,0004 USD'si ilk indeksti. Tur başına embedding 1,5e-7 USD, Jev 9,5e-5 USD. Çalışma dizinindeki 2.271 dosyanın hiçbirinde anahtar yoktu; gerçek ev dizini değişmedi.
- **Düzeltmelerden sonra** (d) hook yolu yalnız tune yarısında yeniden ölçüldü: 57/70 doğru, not gelen kontrol 0/17 ([karar notu](decisions/embedding-candidates.md), "Deney"). Düzeltilmiş kodun bütün yapılandırmaları holdout setinde ölçüldü ([Ölçülen sonuçlar](#ölçülen-sonuçlar)).

**Benchmark'la karşılaştırma ve teşhis.** Benchmark'ın bağımsız düzeneği (embedding ilk 5 → tek Jev isteği) motorun eşikleriyle %92 doğru, %0 gürültü ölçmüştü (tune %93, validate %92). Ürün yolu (d) hook'ta %86 (validate %92, tune %80), gürültü 2/32. (d) hook'taki 20 ıska (neden teşhisi tune kurulumunda `jev-audit on` ile ayrı bir koşuda yapıldı):

- 3 soruda hedef hiç karta girmedi (`retro-aksiyon/para_a,para_b`, `backend-mulakat/para_b`): embedding ıskası. Benchmark'ta da bu hedefler embedding'in ilk 5'inde değildi.
- 5 soruda hedef karttaydı ama Jev düşük puan verdi (`pgmain-saklama/para_a` 0,27, `ios-kademeli/partial` 0,27, `kobi-sikayet/partial` 0,06, `kobi-sikayet/para_b` 0,51, `marmara-indirim/para_b` 0,13). Motorun `auto_context` sorusu "notu açmak isteğe gerçekten yardım eder mi" diye sorar; benchmark'ın `contains` sorusu bunların bir kısmını çözüyordu. Yalnız anlamla bulunan kartlara `contains` sorusunu sormak tune'da denendi ve kazanç göstermedi (karar notu, "Deney").
- 2 soruda embedding isteği 2 s sınırında zaman aşımına uğradı.
- 3 soru `monstera` (validate): Jev "deve tabanı" ile "monstera" eşdeğerliğini kurmuyor; benchmark'ta da aynı.
- 3 soru embedding'den bağımsız (kesin eşleşen hedefin Jev'den düşük puan alması, companion açılış yoluna düşen bir istem, benzer not karışıklığı).
- 4 soru teşhis edilmedi.

## Parametreler

Ölçüme dayanan her değer, benchmark belgeleriyle aynı bölme kuralıyla yalnız **tune** yarısında seçildi: niyet kimlikleri sıralanır, çift sıradakiler tune, tek sıradakiler validate; kontroller her grupta dosya sırasıyla. Tune: 15 niyet (70 teslim edilebilir soru + 5 günlük hedefli), 17 kontrol. Validate yalnız doğrulamak için okundu.

| Parametre | Değer | Dayanak |
| --- | --- | --- |
| `NOTE_WEIGHT` | 0,5 | Benchmark "Tur 2" (R4-R7): tune + v1 + uzun not setinde 0 / 0,25 / 0,5 / 0,75 / 1 → 55+98+95 / 56+98+97 / 57+98+98 / 57+97+95 / 58+97+86; validate 71'e 68 ile doğruladı. Motorda yeniden ayarlanmadı. |
| `HOOK_ORDER` | `meaning_block` | Kurulu ürün, (d), yalnız tune; üç sıra aynı kurulumda istem başına dönüşümlü. Doğru: `lexical_first` 48, `meaning_first` 51, `meaning_block` 53 / 70; not gelen kontrol 1 / 0 / 0 (17'de). Embedding cevabı zamanında gelen turlarda 41/55, 47/58, 47/56. Bu koşuda sorgu zaman aşımı 1,5 s idi. |
| `HOOK_POOL` | 5 | Benchmark'ın Jev kapısı K=5 ile ölçüldü; motorda ayrıca denenmedi. |
| `query_timeout` | 2,0 s | Tune koşusunda 1,5 s'lik sınırda 270 sorgunun 43'ü (%16) zaman aşımına uğradı; bunların yarıdan fazlası hedefi kaçırdı. 2,0 s, hook bütçesinin Jev'e en az 1 s bıraktığı üst sınırdır. |
| `INDEX_CONCURRENCY`, `max_calls_per_sync`, `index_seconds` | 4, 32, 30 s | İlk tune koşusunda (tek istek, güncelleme başına 8 istek) ilk `sync` 102 notun yalnız 62'sini 25 s'de indeksledi. Yeni değerlerle aynı kasa tek `sync`'te indekslendi (13 istek, 401 metin). Tek koşu gözlemiyle seçildi. |
| `MAX_PASSAGES` | 31 | Tasarım sınırı: bütün-not vektörüyle bir not en çok 32 metin, yani tek istek olur ve her güncelleme en az bir notu bitirir. Dev kasasında 31'i aşan not yoktu. |
| `MIN_INDEX_REQUEST` | 1 s | Bir istek turunun anlamlı bir zaman aşımıyla başlayabilmesi için alt sınır; ölçülmedi. |
| Kurtarma eşiği, konu kapısı, Jev sorusu | değişmedi (0,60 / 0,25 / `auto_context` sorusu) | Yukarıdaki teşhis ve karar notundaki "Deney". Bunları değiştirmek embedding açmayan Jev kullanıcılarının davranışını da değiştirirdi. |

Diğer sınırlar: pasaj bölme motorun 900/200 karakterlik bloklarıdır, benchmark'ın ölçtüğü 700 karakterlik parçalardan biraz uzundur (fark ölçülmedi). `context --jev` kartları notun ilk 800 karakterini taşır; uzun notun derindeki cevap için embedding'in seçtiği pasaj yalnız hook'ta kullanılır. Ölçekte daha ileri adımlar (vektör nicemleme, ön süzgeç, kalıcı yardımcı süreç) kapsam dışıdır; numpy veya yaklaşık en yakın komşu kitaplığı sıfır bağımlılık ilkesi gereği ancak isteğe bağlı olabilir.

## Daha fazlası

- Tasarım kararı, reddedilen seçenekler, inceleme düzeltmeleri ve geri alma: [decisions/embedding-candidates.md](decisions/embedding-candidates.md).
- Jev'e OpenRouter üzerinden erişim kararı: [decisions/jev-openrouter.md](decisions/jev-openrouter.md).
- Jev danışmanı, `auto_context` ve OpenRouter sağlayıcısı: [JEV.md](JEV.md).
- Dosyaların teknik özeti: [RUNTIME.md](RUNTIME.md).
