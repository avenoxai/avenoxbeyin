# İsteğe bağlı Jev danışmanı

Jev, yerel aramanın bulduğu notları bir modele sorup ilgisizleri eleyen, ilgili olanları öne alan isteğe bağlı bir danışmandır. Hazır bir iddianın kaynağıyla uyuşup uyuşmadığına da bakabilir. **Varsayılan kapalıdır**; kurulum sormaz, sen açmadıkça Jev'e not gönderilmez.

Jev not yazmaz, kayıt onaylamaz, proje veya gizlilik sınırını genişletmez. Yerel aramanın hiç bulmadığı bir notu da bulamaz. Hata verirse yerel sonuç kullanılır.

İçindekiler: [Aç ve kapat](#aç-ve-kapat) · [Gizlilik](#gizlilik) · [Sağlayıcılar](#sağlayıcı-seçimi) · [Komutlar](#komutlar) · [Her turda çalıştırma](#her-turda-otomatik-bağlam-auto_context) · [Yerel Laya](#yerel-laya-arka-ucu-isteğe-bağlı) · [Eşikler ve ölçümler](#eşikler-ve-ölçümler) · [Ayar dosyası ve sorunlar](#ayar-dosyası-ve-sorun-giderme)

## Aç ve kapat

Komutları kasa klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz.

1. Anahtarı kendi kabuk ortamına koy. TypeSafe için değişken `TYPESAFE_API_KEY`; ötekiler [tabloda](#sağlayıcı-seçimi). Anahtarı sohbete, nota veya komuta yazma: `jev` komutu anahtar kabul etmez ve göstermez.
2. Önce gölge modda dene, sonra aç. Gölgede de veri gider ve ücret doğabilir:

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py jev shadow` | Puanlar kaydedilir, sonuç değişmez |
| `python3 beyin.py jev status --human` | Mod, anahtar var mı, son 24 saat |
| `python3 beyin.py jev on` | Ölçülmüş modellerde puanlar sonuca uygulanır |
| `python3 beyin.py jev off` | Kapatır |

| Mod | Ne olur |
| --- | --- |
| `off` | Anahtar okunmaz, sağlayıcıya istek gitmez. |
| `shadow` | **İstek gider, ücret doğabilir.** Sonuç değişmez, puanlar yalnız görünür ve sayılır. |
| `on` | İstek gider, puanlar sonuca uygulanır. Ölçülmemiş modeller burada da gölge gibi çalışır; yalnız `typesafe` ve `vercel` hangi model cevap verirse versin puanı uygular. |

`jev status` kapalıyken anahtara bakmaz; anahtar tanımlı olsa da "Anahtar: yok" yazar. İstemci anahtarın tanımlı olduğu ortamdan başlamıyorsa [`env_file`](#ayar-dosyası-ve-sorun-giderme) kullan.

Özellikler ayrı ayrı açılıp kapanır. Seçim `jev off` ve `jev on` arasında korunur:

| Özellik | Kullanan | Varsayılan |
| --- | --- | --- |
| `context` | `context --jev` | açık |
| `review` | `jev-review`, `jev-memory` | açık |
| `answer` | `jev-answer` | açık |
| `auto_context` | [her mesajda çalışan kanca](#her-turda-otomatik-bağlam-auto_context) | kapalı |

```sh
python3 beyin.py jev on --enable auto_context
python3 beyin.py jev shadow --disable answer
```

### Acil kapatma

`python3 beyin.py doctor --json` çıktısında `state_location` altındaki `effective_state` yolunu bul. O klasöre `jev.disabled` adlı boş bir dosya koy. Jev bütün süreçlerde durur. `BEYIN_JEV_DISABLE=1` yalnız bu değişkeni taşıyan süreçlerde geçerlidir. Dosyayı ya da değişkeni kaldırınca eski moda dönülür.

<a id="gizlilik"></a>
## Gizlilik: ne, nereye gider

| Kullanım | Sağlayıcıya giden |
| --- | --- |
| `context --jev` | Sorgu; en çok 16 adayın kimliği, başlığı (160 karakter), metninden kesit (800 karakter), proje, durum, tür ve tarihi |
| `auto_context` | **Her mesajda** mesajın ilk 2.000 karakteri; en çok 8 adayın başlığı, notun herhangi bir yerinden seçilen kesit (600 karakter), proje, durum ve tarihi |
| `jev-review`, `jev-memory`, `jev-answer` | İddia, alıntılar ve kaynak notların **tam metni** (proje, durum, tür ve tarihle). `jev-memory` en çok dört eski kaydı da gönderir |

`shadow` ile `on` aynı veriyi gönderir. Hangi şirkete gittiği seçtiğin sağlayıcıya bağlıdır: [tablo](#sağlayıcı-seçimi). O şirketin veri politikası geçerlidir.

**Yukarıdaki kullanımların hiçbirinde gönderilmeyenler:**

- `visibility: private` notlar
- `remote_allowed: false` notlar ve `sensitivity` değeri `public`, `internal` ya da `normal` dışında olan notlar (başlıkları da gitmez)
- `daily/` oturum notları
- aşağıdaki [`.beyin-remote.json`](#klasörle-yerelde-tutma-isteğe-bağlı) listesindekiler
- içinde sır örüntüsü (API anahtarı gibi) bulunan notlar. Sorguda örüntü varsa istek hiç gitmez. Bu tarama her hassas bilgiyi tanıyamaz.

İsteğe bağlı [Rüya](../../extras/ruya/README.md) paketi ayrıdır: ayrıca izin verirsen oturum mesajlarını da gönderebilir. Elle çalışan ön elemesini `jev off` değil, yalnız [acil kapatma](#acil-kapatma) durdurur.

**Companion notları gidebilir.** `Core.md`, `Last-Session.md`, `Threads.md` gibi companion notları sıradan `internal` nottur; soruyla eşleşirlerse kesitleri gönderilir. İstemiyorsan companion klasörünü `.beyin-remote.json` listesine ekle.

`remote_allowed` değeri tırnaksız `true` veya `false` olmalıdır. Yalnız herkese açık notlarla çalışmak için `context --jev --audience public` kullan. Yerelde kalan notlar Jev'e sorulmaz ama yerel sonuçta çıkabilir, kodlama ajanın onları görmeye devam eder. İddiaya veya soruya kendi yazdığın metin yalnız sır taramasından geçer.

Yönlendirmeler izlenmez, uzak adresler HTTPS olmalıdır. İzinler, kaynak dosyalar ve ayar gönderimden hemen önce yeniden denetlenir; çağrı sürerken kaynak değişirse puan atılır.

**Bu bilgisayarda kalan kayıtlar** (state klasörü): `jev-calls.jsonl` her çağrının amacını, sağlayıcısını, süresini, token sayısını ve hata kodunu; `.cache/jev/` yalnız puanları tutar. İkisinde de soru, not metni veya anahtar yoktur.

### Klasörle yerelde tutma (isteğe bağlı)

Notlara dokunmadan bir klasörü veya dosyayı Jev'e kapatmak için kasa köküne `.beyin-remote.json` koy:

```json
{"local_only_folders": ["Yerel", "Arşiv/Kapalı"], "local_only_files": ["Taslak.md"]}
```

- Sonradan eklenen notlar ve alt klasörler de kapsamdadır. Bir notta `remote_allowed: true` yazması kuralı aşmaz.
- Yollar kasa köküne göredir. Büyük/küçük harf ve `ı`/`i` farkı gözetilmez. `*` ve `?` kullanılamaz.
- `jev status` çıktısındaki `remote_policy` alanına bak: `missing_folders` ve `missing_files` altındaki girdiler hiçbir şeyle eşleşmiyor, yani **hiçbir notu korumuyor**. `local_only_files` içine klasör yazma (`files_naming_folders`), bağlantı (symlink) yerine gerçek yolu yaz.
- **Dosya bozuksa hiçbir istek gitmez** (`remote_policy_invalid`). Bilinmeyen anahtar, mutlak yol, `..`, bağlantı olan veya 64 KB'ı aşan dosya da bozuk sayılır.
- 3.24.0 ve öncesi bu dosyayı tanımaz. O sürümlere dönmeden önce `jev off` çalıştır.

Adında `özel`, `gizli`, `kasa`, `şifre` gibi hassas sözcük geçen klasörler zaten indekse girmez.

## Sağlayıcı seçimi

Sağlayıcıyı yalnız `--provider` seçer ve seçim saklanır. Seçmezsen TypeSafe kullanılır. Ortamda bir anahtar bulunması sağlayıcıyı değiştirmez; bir sağlayıcının anahtarı başkasına gönderilmez, biri çalışmayınca başkasına geçilmez. ChatGPT veya Codex aboneliği API anahtarı yerine geçmez.

| `--provider` | Anahtar değişkeni | İstek nereye gider | `on` sonucu değiştirir mi |
| --- | --- | --- | --- |
| `typesafe` (varsayılan) | `TYPESAFE_API_KEY` | `TYPESAFE_BASE_URL`, yoksa `jev.json` içindeki `base_url`, o da yoksa `api.typesafe.ai` | evet |
| `openrouter` | `OPENROUTER_API_KEY` | `openrouter.ai`, oradan TypeSafe | yalnız ölçülen Jev sürümünün cevabı |
| `google` | `GEMINI_API_KEY` | `generativelanguage.googleapis.com` | `gemini-decision-2` (varsayılan) ve `gemini-decision-1` |
| `vercel` | `VERCEL_API_KEY` ve `VERCEL_BASE_URL` | verdiğin Vercel köprüsü | evet |
| `openai` | `OPENAI_API_KEY` | `api.openai.com` ([Decisions](https://developers.openai.com/api/reference/resources/decisions/methods/create)), `gpt-6-luna` | hayır, gölge |
| `anthropic` | `ANTHROPIC_API_KEY` | `api.anthropic.com` ([Messages](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)), `claude-sonnet-4-6` | hayır, gölge |
| `openai-compatible` | `OPENAI_COMPATIBLE_API_KEY` | `--base-url` ile verdiğin adres | hayır, gölge |
| `laya` | gerekmez | [bu bilgisayardaki Laya](#yerel-laya-arka-ucu-isteğe-bağlı) | hayır, gölge |

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py jev shadow --provider google` | Google'ı ölçer, sonuç değişmez |
| `python3 beyin.py jev shadow --provider openai-compatible --base-url https://example.invalid/v1 --model org/model` | Uyumlu başka bir sunucuyu ölçer |
| `python3 beyin.py jev on --provider typesafe` | TypeSafe'e döner |

`--model` TypeSafe ve Vercel dışındakilerde modeli seçer. `--base-url` yalnız `laya` ve `openai-compatible` içindir. Ücret her zaman anahtarın bağlı olduğu hesaba yazılır; harcama sınırını orada koy.

### TypeSafe ve yerel sunucular

`TYPESAFE_BASE_URL` Jev'in istek biçimini anlayan başka bir sunucuyu gösterebilir. HTTPS gerekir; düz HTTP yalnız `localhost`, `127.0.0.1` ve `[::1]` için kabul edilir. Bu adreslere giden istek proxy kullanmaz. `localhost` önce `127.0.0.1`, orada dinleyen yoksa `[::1]` olarak denenir; sunucun yalnız `[::1]` üzerindeyse onu yaz.

Yerel sunucu anahtar istemese de değişken boş kalamaz: `TYPESAFE_API_KEY=yerel` yeter. Model farklıysa `shadow` kullan, çünkü `on` ölçülmemiş puanları da uygular.

### Vercel

Anahtar ve adres birlikte gerekir; biri eksikse istek gitmez ve `jev status` eksik olanı söyler. 3.29.0 veya öncesinde kaydedilmiş bir `vercel` ayarı `TYPESAFE_*` değişkenleri veya kayıtlı `base_url` ile çalışmayı sürdürür. Onu açıp kapatmak için `--provider` verme: `--provider vercel` yeni `VERCEL_*` çiftini ister, başka sağlayıcıya geçmek eski köprü adresini siler.

### OpenRouter üzerinden Jev (isteğe bağlı)

TypeSafe hesabı olmayan ama OpenRouter hesabı olanlar içindir. Model yine TypeSafe'in Jev'idir; aynı metin önce OpenRouter'a, oradan TypeSafe'e gider ve iki şirketin politikası birlikte geçerlidir. AB içi yönlendirme yoktu (2026-12-02).

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py jev shadow --provider openrouter` | Puanlar kaydedilir, sonuç değişmez |
| `python3 beyin.py jev on --provider openrouter --model '~typesafe/jev-latest'` | İsteğe bağlı: en yeni sürüm |

Varsayılan model, eşiklerin ölçüldüğü `typesafe/jev-1.14-20261014`'tür. Her cevapta modelin adına bakılır: cevap başka bir sürümden geldiyse `on` modunda bile yalnız kaydedilir (`calibration: "unverified_for_model"`). Takma ad yeni sürüme geçince Jev bu yüzden sonuçları değiştirmeyi bırakabilir.

Ücreti her cevap bildirir (`usage.cost`, kayıtta `cost`). 2026-12-02'de istek başına ortalama yaklaşık 0,0001 USD tuttu. API `alpha` aşamasındadır; biçimi değişirse yerel sonuç kullanılır.

#### Uç nokta sabitleme (sıfır veri saklama)

Her istek, OpenRouter'ın sıfır veri saklama listesindeki `typesafe/zdr` uç noktasına sabitlenir ve bu kapatılamaz:

```json
"provider": {"only": ["typesafe/zdr"], "zdr": true, "allow_fallbacks": false}
```

Uç nokta kullanılamıyorsa OpenRouter 404 döndürür, istek başka yere gitmez. Cevaptaki sağlayıcı adı `TypeSafe` değilse cevap atılır.

Bilmen gereken sınırlar:

- "Eğitimde kullanmaz, saklamaz" OpenRouter'ın tanımıdır; Beyin bunu denetleyemez. OpenRouter'ın kendi istek kayıtları bu tanımın dışındadır.
- Decisions API `provider` alanını belgelemiyor. Davranış 2026-12-03'te canlı denendi:

| İstekteki `provider` | Sonuç |
| --- | --- |
| motorun gönderdiği biçim | 200, `TypeSafe` |
| modeli sunmayan sağlayıcı veya var olmayan uç nokta | 404 |
| `zdr: true`, `typesafe/zdr` dışlanmış | 404 |
| `data_collection: "deny"`, `typesafe/zdr` dışlanmış | 200: bu alan sıfır saklama listesinde olmayan uç noktayı elemiyor, o yüzden kullanılmaz |
| sıradan `typesafe` uç noktası | 200, yine `TypeSafe`: cevap iki uç noktayı ayırt etmez |
| bilinmeyen alan | 200, sessizce yok sayılır |

Son iki satır yüzünden, OpenRouter bu desteği kaldırırsa sabitleme sessizce etkisiz kalabilir. Gerekçe ve elle denetleme yolu: [karar notu](decisions/jev-openrouter.md).

### Google Gemini Decisions API (isteğe bağlı)

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py jev shadow --provider google` | Puanlar kaydedilir, sonuç değişmez |
| `python3 beyin.py jev on --provider google --model gemini-decision-1` | v1 modelini kullanır |

Gemini cevabı hangi modelin cevapladığını söylemez; eşikleri ayardaki model adı belirler. Ölçülmemiş bir ad (`gemini-decision-3` gibi) gölge çalışır. Google aynı adın arkasındaki modeli değiştirirse bu anlaşılamaz, bu yüzden önce `shadow` ile bak. Cevapta ücret bilgisi yoktur; ölçümde istek ortalama 2.400 girdi token'ı tuttu. Ayrıntı: [karar notu](decisions/jev-google.md).

<a id="openai-decisions-api-isteğe-bağlı-henüz-ölçülmedi"></a>
### OpenAI, Anthropic ve uyumlu hizmetler (yalnız gölge)

Bunlar deneme ve ölçüm içindir. `jev on` kabul edilir ama puanlar hiçbir sonucu değiştirmez; istekler yine gider ve ücret doğurabilir.

- **OpenAI:** hiçbir modeli ölçülmedi, canlı cevap da görülmedi; çeviri API belgesine göre yazıldı. `--model` biçimi `gpt-N-luna[-YYYY-AA-GG]`. Ayrıntı: [karar notu](decisions/jev-openai.md).
- **Anthropic:** olasılıklar modelin kendi tahminidir, Jev puanlarıyla aynı ölçekte değildir.
- **`openai-compatible`:** ilk seçimde adres ve model birlikte gerekir. Adresin sonuna `/chat/completions` eklenir. Hizmet JSON şemasını ve `top_logprobs` alanını desteklemelidir. Adres ve model `jev.json` dosyasına yazılır ve durum çıktısında görünür. İçinde tanınan bir anahtar varsa reddedilir (`credential_in_setting`), ama her anahtar biçimi tanınmaz.

## Komutlar

Hepsi `--project` ister. `--json` puanları ve teşhisleri de gösterir.

### `context --jev`

```sh
python3 beyin.py context "kısa notlar" --project demo --jev --json
```

`on` modunda puanı 1,0 altında kalan adaylar düşer, kalanlar puana göre sıralanır; yerelde kalması gereken güçlü eşleşmeler araya eklenir. Noktalı virgülle en çok üç alt soru sorulabilir. Adaylar tek isteğe sığmazsa en çok üç isteğe bölünür; biri başarısız olursa yerel sıra kullanılır. `--no-sync`, `--list` ve `--also` ile birlikte kullanılamaz.

`daily/` altındaki oturum notları sağlayıcıya gönderilmez, bu yüzden yerel aramada çıkan bir oturum notu `--jev` ile sonuçtan düşebilir. Bir sohbette konuştuğun şeyi arıyorsan `--jev` olmadan da dene.

### `jev-review` ve `jev-memory`

Kaydetmeden önce bir bilgi adayının kaynağıyla desteklenip desteklenmediğine bakar. `record_id` ve `source_sha256` değerlerini `context --json` çıktısındaki `id` ve `source_sha256` alanlarından al, `proposal.json` hazırla:

```json
{
  "status": "proposed",
  "project": "demo",
  "claim": "Demo projesinde kısa notlar tercih ediliyor.",
  "evidence": [{
    "record_id": "demo-notlar",
    "source_sha256": "KAYNAK_DOSYANIN_GUNCEL_SHA256_DEGERI",
    "quote": "Demo için kısa notlar kullanalım."
  }]
}
```

```sh
python3 beyin.py jev-review --project demo --file proposal.json --json
python3 beyin.py jev-memory --project demo --file proposal.json --json
```

1 ile 8 arası kanıt verilebilir. Alıntı kaynakta aynen bulunmalı, hash güncel olmalıdır.

- `jev-review` yalnız "alıntılar iddiayı destekliyor mu" puanını verir.
- `jev-memory` desteği, kesinliği, bilgi türünü ve eski kayıtlarla ilişkiyi birlikte değerlendirir. Eski kayıtları kendi seçer; `prior_record_ids` ile en çok dört kayıt verebilir, `[]` ile karşılaştırmayı kapatabilirsin. Seçilen kayıtlardan biri yerelde kalması gereken bir notsa değerlendirme yapılmaz (`source_local_only`).

`jev-memory` sonucundaki `route`:

| `route` | Anlamı |
| --- | --- |
| `candidate_for_agent_review` | Uygun aday. Yine de kaynağı ajan inceler ve kaydı kendisi yapar |
| `inspect_sources` | Belirsiz, desteklenmiyor, çelişiyor veya daha önce reddedilmiş |
| `local_source_review` | Jev kapalı, gölgede veya sonuç üretemedi |

Daha önce reddedilmiş bir çıkarımı yineleyen iddia, Jev kapalıyken de yerelde yakalanır (`previously_rejected`). Jev kapalıyken veya gölgedeyken `route` yine `local_source_review` kalır; `diagnostics` alanına bak. Karşılaştırma sözcük ortaklığına bakar (terimlerin en az %60'ı ve en az iki terim): başka sözcüklerle söyleneni kaçırabilir, reddedileni düzelten cümleyi de yakalayabilir.

### `jev-answer`

Hazır bir cevaptaki 1 ile 20 arası iddiayı kaynaklarıyla karşılaştırır. İddia başına en çok 8 atıf, dosyada toplam 32.000 karakter:

```json
[{
  "text": "Demo projesinde kısa notlar tercih ediliyor.",
  "citations": [{
    "record_id": "demo-notlar",
    "source_sha256": "KAYNAK_DOSYANIN_GUNCEL_SHA256_DEGERI",
    "quote": "Demo için kısa notlar kullanalım."
  }]
}]
```

```sh
python3 beyin.py jev-answer --project demo --file claims.json --json
```

| `verdict` | Anlamı |
| --- | --- |
| `supported`, `contradicted` | Kaynak iddiayı destekliyor veya tersini söylüyor (güven en az 0,8) |
| `insufficient` | Kaynak bu konuda bir şey söylemiyor, atıf yok ya da alıntı/hash uymuyor |
| `uncertain` | Güven 0,8 altında, Jev kapalı veya gölgede, kaynak yerelde kalmalı ya da çok uzun |
| `degraded` | Çağrı başarısız oldu, kaynak değişti veya çevredeki metinde sır örüntüsü var |

`mechanical_verified: true` yalnız alıntının kaynakta bulunduğunu söyler. Güven, doğruluk olasılığı değildir.

**Üç komutun ortak sınırları:** Kaynak metni kesilerek gönderilmez, çünkü alıntının devamı onu iptal ediyor olabilir. Kaynak bağlamı 4.000 karakteri (`jev-memory` için kayıt başına) aşarsa çağrı yapılmaz; `jev-answer` ve `jev-memory` uzun kaynakları `oversized_records` ile söyler (`source_context_incomplete`), `jev-review` yalnız `source_context_unavailable` der. Sonuçlar her zaman `approved: false` ve `memory_written: false` taşır; hiçbiri not yazmaz.

### Klasörle proje kapsamı (isteğe bağlı)

Notlarında `project` alanı yoksa kasa kökündeki `.beyin-projects.json` klasörleri projelere eşler:

```json
{"folders": {"Projeler/Oyun Kanalları": "oyun"}, "shared_unscoped": true}
```

Notun kendi `project` alanı önce gelir; iç içe klasörlerde en uzun eşleşme kazanır. `shared_unscoped: true`, hiçbir projeye ait olmayan notları her proje sorgusuna ekler. Bu notlar Jev'e de gidebilir. Dosyayı `project-scope` komutuyla yönet: [RUNTIME.md](RUNTIME.md#proje-klasörü-kapsamlarını-yönetme).

## Her turda otomatik bağlam (`auto_context`)

Diğer özellikleri sen veya ajan çağırır; bu özellik **her mesajında** kendiliğinden çalışır. Bu yüzden ayrıca açılır:

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py jev shadow --enable auto_context` | Önce ölç |
| `python3 beyin.py jev on --enable auto_context` | Sonra uygula |
| `python3 beyin.py jev on --disable auto_context` | Yalnız bunu kapat |

Yerel arama ortak sözcük arar; bu yüzden başka sözcüklerle sorulan soruyu kaçırabilir. `auto_context` güçlü eşleşmelerin yanına zayıf adaylar da ekleyip toplam en çok 8 notu tek istekte sorar. `on` modunda:

- Mesaj somut bir konu değilse (selam, onay) Jev'e sorulan notlar eklenmez. Yerelde tutulan güçlü eşleşmeler yine gelebilir.
- Alakasız çıkan güçlü eşleşme atılır, yüksek puan alan zayıf aday eklenir. Toplam en çok 5 not.

Puan sınırları [aşağıda](#eşikler-ve-ölçümler). `PREFERENCES.md` içindeki [`strict_keep`](PREFERENCES.md) yollarındaki notlar atılmaz.

İstek gitmeyen durumlar: 12 karakterden kısa mesaj, "onu da yap" gibi yalnız önceki konuyu gösteren mesaj, mesajda sır örüntüsü ve yerel hazırlığın süreyi bitirmesi. Yerel iş dahil en çok 2 saniye beklenir; yetişmezse yerel sonuç kullanılır. İstanbul'dan TypeSafe'e ölçülen ortanca süre 1,3 saniyeydi, isteklerin yaklaşık onda biri 2 saniyeyi aştı. `context_mode` ayarı `turn` değilse (örneğin `economical` profili) hiç çalışmaz; `jev status` bunu söyler.

Puanlanan turlarda `jev-calls.jsonl` dosyasındaki `auto_context` satırını şöyle oku.

- `local_strict` yerel sıkı eşleşme sayısıdır. `strict` bunlardan kaçının puanlamaya gittiğini gösterir. Örneğin yalnız yerelde tutulan bir not ilk sayıya girip ikinciye girmeyebilir.
- `dropped` ve `rescued` puanlama kararını gösterir. `applied_dropped` ve `applied_added` ise Jev adımının döndürdüğü bağlamda gerçekten kaç notun çıkıp girdiğini gösterir. Gölge kipinde son iki değer sıfırdır. Bir öneri bütçeye sığmadığında `rescued` bir, `applied_added` sıfır olabilir.
- Yerel sıkı sonuç yokken not eklenen turları bulmak için `local_strict == 0` ve `applied_added > 0` koşullarına birlikte bak. Bu sayılar notun ilgili olduğunu veya istemcinin onu gösterdiğini kanıtlamaz. Eski satırlarda bulunmayan alanları sıfır sayma.

Not not görmek için ayrıca `python3 beyin.py jev-audit on` çalıştır (`status`, `off` da var). State klasöründeki `jev-auto-context.log` dosyasına not kimliği, puan ve mesajın kısa özetini (hash) yazar; mesajın ve notun metnini yazmaz. Bu dosya kendiliğinden küçülmez.

## Yerel Laya arka ucu (isteğe bağlı)

[Laya](https://github.com/NandhaKishorM/laya), kendi bilgisayarında çalışan açık ağırlıklı bir karar modelidir. Anahtar ve ücret gerekmez, metin bilgisayardan çıkmaz. Ama bu işte Jev'den çok daha zayıf ölçüldü, bu yüzden **yalnız gölge modda** çalışır ve hiçbir sonucu değiştirmez.

Laya'yı ve PyTorch'u Beyin'in ortamına değil, ayrı bir araç ortamına kur (adımlar Laya 0.3.20 ile, 2026-09-24):

```sh
pipx install "laya[serve]"
LAYA_HOST=127.0.0.1 LAYA_PORT=8765 LAYA_MODELS=multilingual laya-serve
```

Windows PowerShell:

```powershell
$env:LAYA_HOST = "127.0.0.1"; $env:LAYA_PORT = "8765"; $env:LAYA_MODELS = "multilingual"; laya-serve
```

`LAYA_HOST=127.0.0.1` şarttır, yoksa sunucu yerel ağa açılır. İlk çalıştırma yaklaşık 650 MB model indirir. Sunucu 4,5 ile 5,9 GB bellek tuttu. İndirmeden sonra `HF_HUB_OFFLINE=1` ile başlatırsan ağa çıkmaz.

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py jev shadow --provider laya` | Puanlar kaydedilir, sonuç değişmez |
| `python3 beyin.py jev status --check --human` | Yalnız yerel sunucuyu yoklar |
| `python3 beyin.py jev on --provider typesafe` | Jev'e döner |

- `jev on --provider laya` reddedilir (`laya_shadow_only`). `jev.json` elle `on` yapılsa da gölge çalışır: `jev status` ve `doctor --human` çıktısında `gölge (yalnız)` görünür.
- Adres yalnız `127.0.0.1` veya `[::1]` olabilir, `localhost` kabul edilmez. Başka port için `--base-url http://127.0.0.1:PORT`.
- `--model multilingual` (varsayılan) veya `english`. `english` çok kısa İngilizce içerik içindir, sıradan notlar sığmaz.
- Sunucu `LAYA_API_KEY` ile çalışıyorsa aynı değişkeni Beyin'in ortamına da koy.
- [Gizlilik](#gizlilik) kuralları aynen geçerlidir: `private` ve yerelde tutulan notlar Laya'ya da gönderilmez.
- Uzun metin kesilmez: sınırı aşan istek yapılmaz (`laya_state_too_large`). İddia başına kaynak sınırı 4.000 yerine 1.200, `english` için 400 karakterdir.

## Eşikler ve ölçümler

Eşikler `beyin_v3_jev_client.py` içindeki `THRESHOLDS` tablosundadır; ayarla değiştirilemez.

| Sağlayıcı ve model | Konu kapısı | Güçlü eşleşmeyi tutma | Zayıf adayı ekleme | Güven |
| --- | ---: | ---: | ---: | ---: |
| TypeSafe, Vercel | 0,25 | 0,40 | 0,60 | 0,80 |
| OpenRouter, `typesafe/jev-1.14-20261014` | 0,25 | 0,40 | 0,60 | 0,80 |
| Google, `gemini-decision-1` | 0,20 | 0,40 | 0,60 | 0,80 |
| Google, `gemini-decision-2` | 0,30 | 0,40 | 0,70 | 0,80 |

İlk üç sütun `auto_context`, güven `jev-answer` ve `jev-memory` içindir. `context --jev` sınırı her sağlayıcıda 1,0'dır (0 ile 2 arası puan). Yeni bir modele satır eklemek o modelde ayrı ölçüm gerektirir; Laya satırları Jev'in kopyasıdır ve doğrulanmamıştır.

Bütün ölçümler küçük ve sentetiktir, çoğu Türkçedir. Kendi kasandaki başarıyı göstermez: önce `shadow` ile sayaçlara bak.

### TypeSafe ölçümü

2026-09-20, canlı `jev-1.13.0`. Selamlar konu kapısında en çok 0,16, gerçek konular en az 0,39; konu dışı notlar en çok 0,31, ilgili notlar en az 0,76 aldı. 26 mesajlık tek koşuda ilgili notu bulma 13/17'den 15/17'ye çıktı, alakasız not 2'den 1'e indi. `jev-answer` için 26 iddia ve 156 sonuçta 138 doğru, 18 `uncertain`, yanlış ama emin 0.

### OpenRouter ölçümü

2026-12-02, tek koşu, `typesafe/jev-1.14-20261014`:

| Ölçüt | Eşik | Sonuç |
| --- | ---: | --- |
| Selam ve teşekkür (12) | 0,25 | en çok 0,09 |
| Gerçek konular (150) | 0,25 | en az 0,39 |
| Konu dışı notlar (615) | 0,60 | en çok 0,14 |
| Hedef notlar (150) | 0,40 / 0,60 | 145 / 133 eşik üstünde |
| `jev-answer` (36 iddia) | 0,80 | 36 doğru, 34'ü emin, yanlış ama emin 0 |

Kurulu ürünle 40 soruda ilk kaydı doğru olanlar kancada 17'den 20'ye, `context --jev` ile 17'den 21'e çıktı. Nottakinden başka sözcüklerle sorulan 16 soru çözülmedi: Jev yalnız yerel aramanın bulduğu adayları süzer.

### Google ölçümü

2026-12-11 ve 2026-12-16, herkese açık [beyin-retrieval-eval](https://github.com/Pirkn/beyin-retrieval-eval) kümesi. Eşikler geliştirme bölümünde seçildi, ayrılmış bölüme değiştirilmeden uygulandı:

| Ölçüt | `gemini-decision-1` | `gemini-decision-2` |
| --- | ---: | ---: |
| Hedef not, tutma / ekleme (58) | 58 / 58 | 58 / 58 |
| Kontrol mesajlarında not teslimi (31) | 0 | 0 |
| Konu dışı not, ekleme eşiği üstünde (654) | 0 | 0 |
| Yanlış ama emin karar (45) | 0 | 0 |
| `context --jev` sınırını geçen hedef (65) / diğer (463) | 64 / 60 | 62 / 2 |
| Gecikme, ortanca | 360-375 ms | 313-375 ms |

v2 olasılıkları uçlara daha çok yayar. v1'in 0,20 kapısı v2'de 22 kontrolden 2'sini geçiriyordu, 0,30 hiçbirini geçirmedi; bu yüzden satırlar ayrıdır.

### Laya ölçümü

2026-09-24, Laya 0.3.20 (ince ayarsız) ile `jev-1.13.0`:

| Görev | Jev | En iyi Laya |
| --- | ---: | ---: |
| İddia ve kaynak doğruluğu (190) | 0,930 | 0,579 |
| Güveni geçen yanlış `supports` (190) | 6 | 42 |
| Hafıza ilişkisi doğruluğu (100) | 1,000 | 0,450 |
| Konu kapısı doğruluğu (279) | 0,866 | 0,652 |
| 1.285 ikili karar, AUC | 0,994 | 0,609 |

Setlerin bir kısmı daha önce Jev'e göre ayarlanmıştı. Laya olumsuzlukların çoğunu kaçırdı.

## Ayar dosyası ve sorun giderme

Ayar state klasöründeki `jev.json` dosyasındadır. Mod, sağlayıcı ve özellikleri komutla değiştir. İleri anahtarları elle ekleyebilirsin, komut onları korur:

```json
{"mode": "shadow", "provider": "typesafe", "timeout": 3, "env_file": "/mutlak/yol/jev.env"}
```

- `env_file`: seçtiğin sağlayıcının anahtarının okunacağı dosya (`TYPESAFE_API_KEY=...` gibi satırlar). `TYPESAFE_BASE_URL` ve `VERCEL_BASE_URL` de buraya yazılabilir. Mutlak yol olmalı. Ortam değişkeni dosyadakinden önce gelir. Dosyayı kasanın ve sürüm kontrolünün dışında tut.
- `base_url`: TypeSafe isteklerinin gideceği adres; `TYPESAFE_BASE_URL` tanımlıysa o geçerlidir. `jev status` bu adresi göstermez, `--provider typesafe` de silmez. TypeSafe'in kendi adresine dönmek için satırı elle sil.
- `timeout`: saniye, varsayılan 3, en çok 10. Laya'nınki kendi bloğundadır, varsayılan 8.
- `max_candidates` (32), `max_questions` (96), `max_input_chars` (24.000): istek sınırları.
- `cache_ttl` (3.600 saniye): aynı istek bu süre içinde yinelenirse eski puan kullanılır, istek gitmez, anahtar da gerekmez. `jev` ile ayar yazmak eski puanları geçersiz kılar.

Sık görülen kodlar:

| Kod | Ne yapmalı |
| --- | --- |
| `credentials_missing` | Anahtar bu sürecin ortamında yok. Ortama veya `env_file` dosyasına koy |
| `deadline_exceeded`, `http_rate_limited` | Sağlayıcı geç kaldı veya hız sınırı koydu. Yerel sonuç kullanıldı |
| `http_unauthorized`, `http_forbidden` | Anahtarı ve hesabını denetle |
| `http_error` | `http_status` alanına bak: 402 kredi, 404 uç nokta sorunu |
| `endpoint_invalid` | Adres HTTPS veya bu bilgisayar olmalı |
| `remote_policy_invalid` | `.beyin-remote.json` dosyasını düzelt |
| `source_local_only` | Kaynak yerelde kalmalı. Bu bir hata değildir |
| `config_invalid` | `jev.json` bozuk. Komut ona dokunmaz, elle düzelt |
| `provider_not_chosen` | Eski dosyadaki sağlayıcı adı seçim sayılmaz. `jev shadow --provider AD` çalıştır |

Beyin'i eski bir sürüme döndürürsen, `jev.json` içindeki sağlayıcı bloğunu tanımayan sürüm dosyayı geçersiz sayar ve Jev'i kapalı tutar. Orada açmak için o bloğu elle sil.

## Geliştiriciler için

- **Yeni hizmet:** Chat Completions konuşan sabit adresli bir hizmeti `beyin_v3_jev_client.py` içinde bir kez kaydet. Komut seçeneği, anahtar ve durum çıktısı bu kayıttan gelir; hizmet yalnız gölge çalışır.

  ```python
  register_provider(ProviderSpec('ornek', 'ORNEK_API_KEY',
                                 'https://example.invalid/v1/chat/completions', 'org/model'))
  ```

  Messages biçimi için `protocol='anthropic'`; başka biçim için `protocol='custom'` ile `encode(body)` ve `decode(raw, body)` ver.
- **Kaynak depodan çalıştırma:** `python3 scripts/beyin_v3.py --vault KASA --state STATE jev status`.
- **Lisans:** istemci Forn Hafıza OS'tan uyarlandı, [MIT atfı](THIRD-PARTY-JEV.txt).
- **Kararlar ve inceleme:** [OpenRouter](decisions/jev-openrouter.md), [Google](decisions/jev-google.md), [OpenAI](decisions/jev-openai.md), [PR 69 incelemesi](decision-quality/REVIEW.md).
