# İsteğe bağlı Jev danışmanı

Normal `context`, lifecycle hook'ları ve otomatik işler yerel kalır. Bu eklenti **varsayılan kapalıdır**. Jev bellek kaydetmez, kullanıcı onayı vermez veya kaynak/proje sınırını genişletmez.

## Sağlayıcı seçimi

`jev --provider` seçimi saklar. Anahtar eklemek seçimi değiştirmez. İlk kurulumda Jev kapalıdır. Sağlayıcı seçmeden açarsanız TypeSafe kullanılır. Eski dosyalardaki tanınmayan sağlayıcı adları TypeSafe gibi çalışır. Komut satırında yalnız kayıtlı sağlayıcılar seçilebilir.

Seçim, `jev.json` içindeki sağlayıcı bloğudur (`google`, `openai`, `anthropic`, `openai-compatible`, `vercel`) ve onu yalnız `--provider` yazar. 3.29.0 ve öncesi `provider` alanındaki her adı kabul edip TypeSafe'e giderdi. Bu yüzden bloğu olmayan bir dosyadaki yeni sağlayıcı adı seçim sayılmaz: danışman kapalı kalır, hiçbir hizmete istek gitmez ve `jev status` sağlayıcı seçmenizi ister (`provider_not_chosen`). Eski sürüme dönülürse o sürüm bloğu tanımadığı için danışmanı kapalı tutar, istekleri başka bir hizmete yönlendirmez.

| Sağlayıcı | Anahtar değişkeni | İstek ve karar |
| --- | --- | --- |
| `typesafe` | `TYPESAFE_API_KEY` | TypeSafe Jev, mevcut varsayılan |
| `vercel` | `VERCEL_API_KEY` | Jev köprüsü |
| `laya` | `LAYA_API_KEY` | Yerel sunucu isterse anahtar gerekir. Yalnız gölge |
| `openrouter` | `OPENROUTER_API_KEY` | Yanıtta ölçülen Jev sürümü doğrulanır |
| `google` | `GEMINI_API_KEY` | Gemini Decisions v1 ve v2 ayrı eşikler kullanır |
| `openai` | `OPENAI_API_KEY` | [Decisions](https://developers.openai.com/api/reference/resources/decisions/methods/create), ölçülene kadar gölge |
| `anthropic` | `ANTHROPIC_API_KEY` | [Messages](https://platform.claude.com/docs/en/build-with-claude/structured-outputs), yalnız gölge |
| `openai-compatible` | `OPENAI_COMPATIBLE_API_KEY` | [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create), yalnız gölge |

**Vercel.** Vercel kendi çiftini kullanır: `VERCEL_API_KEY` ve `VERCEL_BASE_URL`. İkisi de her çağrıda gerekir. Biri eksikse istek gitmez (`credentials_missing` ya da `endpoint_invalid`) ve `jev status` eksik olanı söyler. TypeSafe'in anahtarı, `TYPESAFE_BASE_URL` ve kayıtlı `base_url` Vercel için kullanılmaz, `api.typesafe.ai` Vercel adresi sayılmaz. `jev status` kullanılan anahtar değişkenini ve adresin sunucu kısmını gösterir.

Vercel'i `TYPESAFE_API_KEY` ve bir köprü adresiyle (`TYPESAFE_BASE_URL` ya da kayıtlı `base_url`) kurduysanız `--provider vercel` komutunu yeniden verebilirsiniz. Kendi çifti tam değilse köprü adresi o anda `vercel` bloğuna yazılır ve `TYPESAFE_API_KEY` yalnız bu adrese gider; sonradan değişen ortam değişkenleri onu başka bir adresle eşleştirmez. Adresi değiştirmek için `VERCEL_*` çiftini tanımlayıp komutu yeniden verin. Bu kolaylık 3.29.0'dan kalan `vercel` dosyaları ve hiç ayar yokken yapılan ilk seçim içindir. TypeSafe kurulu bir dosyada Vercel seçilirse TypeSafe'in adresi Vercel'e geçmez. Eski `vercel` dosyasından başka bir sağlayıcıya geçince de köprü adresi TypeSafe'e kalmaz, blokta saklanır.

3.29.0 veya öncesinde kaydedilmiş bir `vercel` ayarı (dosyada `vercel` bloğu yoktur) aynen çalışmaya devam eder: `TYPESAFE_API_KEY` ile `TYPESAFE_BASE_URL` ya da kayıtlı `base_url` kullanılır, adres yoksa istek `api.typesafe.ai` adresine gider, `VERCEL_*` değişkenleri okunmaz. `jev off` ve `jev on` bunu değiştirmez. Yukarıdaki kural `--provider vercel` yeniden verilince başlar.

```sh
python beyin.py jev shadow --provider anthropic --model claude-sonnet-4-6
python beyin.py jev shadow --provider openai-compatible --base-url https://example.invalid/v1 --model org/model
python beyin.py jev status
python beyin.py jev off
```

Örnek adresi güvendiğiniz hizmetin API köküyle değiştirin. Model kimliği ve adres ilk seçimde gereklidir. İstemci adrese `/chat/completions` ekler. HTTPS veya yalnız yerel geri döngü için HTTP kullanın. Adreste kullanıcı bilgisi, sorgu, fragment ya da yüzde kodlu sunucu adı kabul edilmez. Sır süzgecinin tanıdığı biçimde bir anahtar ya da o anda tanımlı bir sağlayıcı anahtarının değerini içeren adres veya model adı kaydedilmez, gösterilmez ve gönderilmez (`credential_in_setting`). İkisine de uymayan bir belirteç kaydedilir ve görünür, bu yüzden anahtarı yalnız ortam değişkeninde verin. Adres ve model yerel ayara yazılır. Adres durum çıktısında da görünür.

**Gölge modunda da istek gider ve ücret doğabilir.** Soru ve uygun not kesitleri seçtiğiniz hizmete gönderilir. Ölçülmemiş yanıtlar sıralamayı, teslim edilen notları veya doğrulama sonucunu değiştirmez. Codex veya ChatGPT aboneliği API anahtarı sağlamaz.

Uyumlu hizmetin JSON şemasını ve `top_logprobs` alanını desteklemesi gerekir. İstemci her seçeneğin log olasılığını aynı konumda karşılaştırıp toplam olasılığı bire eşitler. İkili soruda ikinci seçenek “evet”tir. Bir seçenek eksikse veya yanıt güvenle eşlenemezse yerel sonuç korunur. Claude için yapılandırılmış çıktıdaki dağılım modelin kendi tahminidir. İki yöntem aynı ölçekte kabul edilmez. Başka hizmete otomatik geçiş yapılmaz.

### Yeni hizmet ekleme

Chat Completions protokolüyle çalışan sabit adresli bir hizmeti `beyin_v3_jev_client.py` içinde bir kez kaydedin. Komut seçenekleri, ayar doğrulaması, anahtar seçimi ve durum çıktısı bu kaydı kullanır.

```python
register_provider(ProviderSpec('ornek', 'ORNEK_API_KEY',
                               'https://example.invalid/v1/chat/completions', 'org/model'))
```

Messages biçimi için `protocol='anthropic'` seçilebilir. Bearer anahtarı kullanan farklı bir protokol için aynı kayıtta `protocol='custom'`, `encode(body)` ve `decode(raw, body)` işlevlerini verin. İlk işlev gönderilecek JSON nesnesini, ikincisi Jev biçimindeki yanıtı döndürür. Kayıtlar güvenilen uygulama kodunda tanımlanır. Kullanıcı ayarından kod yüklenmez. Eski sürüme dönmeden önce Jev'i kapatın ve `jev.json` dosyanızı yedekleyin. Önceki sürümün tanımadığı bloklar danışmanı kapalı tutar.

## Açık etkinleştirme

Kurucu bu eklentiyi sormaz ve kurmaz. Açmak, kapatmak ve durumu görmek için kurulu kasada:

```sh
python beyin.py jev status
python beyin.py jev shadow
python beyin.py jev on
python beyin.py jev off
```

Kaynak depodan aynı komut: `python scripts/beyin_v3.py --vault /path/to/vault --state /path/to/state jev status`.

`status` yalnız okur; `off|shadow|on` ayarı yazıp sonucu ve `"changed": true` döndürür. Komut kasa indeksine veya kaynak senkronizasyonuna ihtiyaç duymaz. Anahtar kabul etmez ve yazdırmaz; `--key` benzeri bir seçenek bilerek yoktur.

Özellikler ayrı ayrı açılıp kapanır; `--enable` ve `--disable` tekrarlanabilir ve `status` ile birlikte kullanılamaz:

```sh
python beyin.py jev on --enable auto_context
python beyin.py jev shadow --disable answer
```

| Özellik | Kullanan komut | Varsayılan |
| --- | --- | --- |
| `context` | `context --jev` | açık |
| `review` | `jev-review`, `jev-memory` | açık |
| `answer` | `jev-answer` | açık |
| `auto_context` | her turdaki hook yolu; [aşağıda](#her-turda-otomatik-bağlam-auto_context), açıkça etkinleştirilmedikçe kapalı | kapalı |

Kapalı bir özelliğin amacı çağrılırsa istemci anahtar okumadan ve ağa çıkmadan `off` modu ile `feature_disabled` teşhisi döndürür.

`auto_context` açıkken `status` çıktısında `automatic_model_calls: true` olur; komut buna, her turda istemin ve en fazla 8 aday `internal`/`public` notun başlığı ile sorguya göre seçilen en fazla 600 karakterlik pasaj görünümünün sağlayıcıya gittiğini söyleyen bir `notice` ekler. Bu metin notun herhangi bir bölümünden gelebilir. `private` notlar gönderilmez. Mod `off` değilken anahtar yoksa `warning` eklenir ve çağrılar yerel sonuca düşer. Önbellek bunun dışındadır: aynı istek `cache_ttl` süresi içinde (varsayılan bir saat) yinelenirse önceki puan anahtar olmadan da kullanılır, sağlayıcıya istek gitmez. Puanları hemen bırakmak için `jev off` kullanın.

### Acil kapatma

`BEYIN_JEV_DISABLE=1` ortam değişkeni veya state dizinindeki `jev.disabled` dosyası, kayıtlı modu değiştirmeden çağrıları durdurur. `status` bu durumda `mode: "off"`, eski değeriyle `saved_mode` ve `kill_switch: true` gösterir; `kill_switch_source` dosya için `file`, değişken için `env` olur. Değişken yalnız onu taşıyan süreçleri durdurur; değişken olmadan başlamış bir istemci hook'u kendi ayarına göre çalışır. Değişken kaldırılınca veya dosya silinince kayıtlı moda dönülür.

### Çağrı kaydı

Her çağrı state dizinindeki `jev-calls.jsonl` dosyasına tek satırlık sayaç yazar: amaç, mod, sağlayıcı (`provider`), önbellek isabeti, `degraded`, hata kodu, gecikme, giriş token sayısı, HTTP istek sayısı (`http_requests`) ve zaman; OpenRouter sağlayıcısında ayrıca cevabı veren model (`reported_model`, ör. `typesafe/jev-1.14-20261014`), OpenRouter'ın bildirdiği sağlayıcı adı (`reported_provider`, ör. `TypeSafe`) ve ücret (`cost`, OpenRouter'ın `usage.cost` değeri). Diğer sağlayıcıların satırları değişmedi. Sorgu metni, aday metni, yanıt içeriği ve anahtar yazılmaz. Dosya sınırı aşarsa eski yarısı atılır. `jev status` ve `doctor` son 24 saati buradan özetler.

### Elle düzenleme

`jev.json` hala elle düzenlenebilir; `timeout`, `max_candidates`, `base_url`, `env_file` gibi ileri anahtarlar komut yazarken korunur. Komut bu dosyanın tek yazıcısıdır: 0600 izinle atomik yazar. Dosya bozuksa komut hata döndürür ve dosyaya dokunmaz.

```json
{"mode":"shadow","model":"jev-1.13.0","provider":"typesafe","timeout":3,"max_candidates":32,"max_questions":96,"max_input_chars":24000,"cache_ttl":3600}
```

Jev'e TypeSafe yerine OpenRouter hesabıyla da ulaşılabilir; bu yalnız `--provider openrouter` ile açıkça seçilince olur, bkz. [OpenRouter bölümü](#openrouter-üzerinden-jev-isteğe-bağlı). Ortamda `OPENROUTER_API_KEY` bulunması tek başına sağlayıcıyı, istekleri veya çıktıları değiştirmez.

Google'ın Gemini Decisions API'si de yalnız `--provider google` ile açıkça seçilince kullanılır (anahtar `GEMINI_API_KEY`), bkz. [Google bölümü](#google-gemini-decisions-api-isteğe-bağlı). Ortamda `GEMINI_API_KEY` bulunması tek başına hiçbir şeyi değiştirmez.

TypeSafe seçiliyken `TYPESAFE_API_KEY` ortam değişkeninde olmalıdır. Anahtarı Markdown'a, sürüm kontrolüne veya komut argümanına yazmayın. `env_file` kullanılırsa mutlak yol gerekir. Sağlayıcı URL'si `base_url` veya `TYPESAFE_BASE_URL` ile seçilir; HTTPS ve yerel HTTP desteklenir. Yerel HTTP adresi `http://localhost:<port>`, `http://127.0.0.1:<port>` veya `http://[::1]:<port>` olabilir. `localhost` adı hiç çözülmez: hosts dosyası, arama alanı veya DNS onu başka bir adrese yönlendirebilir ve anahtar ile not alıntıları makineden düz metin olarak çıkabilir. Çağrı önce `127.0.0.1` adresine, orada dinleyen yoksa `[::1]` adresine gider. Yerel sunucu `Host: localhost:<port>` başlığını, yani yazılan adı alır. Köprünüz yalnız `[::1]` üzerinde dinliyorsa adresi `http://[::1]:<port>` olarak yazın; böylece aynı porttaki `127.0.0.1` adresini başka bir yerel hesap tutsa bile istek ona gitmez. Başka adlar (`ornek.localhost`, `localhost.localdomain` dahil) düz HTTP ile `endpoint_invalid` olarak reddedilir. Yönlendirmeler izlenmez. Yerel adreslere (`localhost`, `127.0.0.1`, `::1`) giden çağrılar `HTTP_PROXY`, `ALL_PROXY` veya sistem proxy ayarlarını kullanmaz; uzak HTTPS adresleri tanımlı proxy üzerinden gitmeye devam eder. Vercel uyumlu bir köprü kullanılıyorsa `provider: "vercel"` seçilebilir; bu bir Vercel hesap/anahtar kurucusu değildir. Anahtarsız, yerelde çalışan açık ağırlıklı model için [Laya bölümüne](#yerel-laya-arka-ucu-isteğe-bağlı) bakın.

```sh
python scripts/beyin_v3.py --vault /path/to/vault --state /path/to/state context "kısa notlar" --project demo --jev
```

Kurulu kasada karşılığı: `python beyin.py context "kısa notlar" --project demo --jev --json`. `--json`, danışman teşhislerini de gösterir. İnceleme için `python beyin.py jev-review --project demo --file proposal.json --json` kullanın.

`--jev` ve açık proje kimliği birlikte gerekir. Bu çağrı yerel aramanın en fazla 16 adayından uzaktan değerlendirmeye izin verilenlerin başlıklarını (160 karakter), metin kesitlerini (800 karakter), proje/durum/tarih bilgisini ve sorguyu gönderir. Son çıktıdaki kayıt sayısı ayrı bir sınırdır. Havuz tek isteğin sınırlarına (`max_candidates`, `max_questions`, `max_input_chars`) sığmazsa sırasıyla en fazla üç pakete bölünür; varsayılan 24.000 karakterde 800 karakterlik kesitli 16 aday tek isteğe sığmaz. Her paket bir kez gönderilir, tekrar denenmez; biri başarısız olursa bütün puanlar atılır ve yerel sıra kullanılır. Üç pakete sığmayan havuz için hiç çağrı yapılmaz (`budget_exceeded`). `internal` görünürlük de gönderilebilir; yalnız kamu metni için `--audience public` kullanın. `private`, kapsam dışı, güvenilmeyen, değişmiş ve superseded kayıtlar gönderilmez. Sır taraması kesite değil notun tam indeks metnine bakar: herhangi bir yerinde yerel sır örüntüsü eşleşen not gönderilmez ve yerel-only kayıt gibi yerelde kalır. Sorguda eşleşme varsa çağrı yapılmaz. Örüntü taraması tüm hassas bilgileri tanıma garantisi değildir.

- `off`: ağ/anahtar/cache erişimi yok.
- `shadow`: puanlar `jev` alanında; yerel sonuç ve sıralama korunur.
- `on`: aday havuzundan seçim yapılır; ilk yerel çıktıya sığmayan ilgili aday alınabilir. Noktalı virgülle ayrılmış en fazla üç alt istek ayrı değerlendirilir. Karakter bütçesi değişmez. Yerel aday aramasının hiç bulmadığı kaydı Jev bulamaz.

`remote_allowed: false` veya `sensitivity: sensitive` kaynak metaverisi, başlık dahil kaydın Jev'e gönderilmesini engeller. Notlara dokunmadan bütün bir klasörü yerelde tutmak için [`.beyin-remote.json`](#klasörle-yerelde-tutma-isteğe-bağlı) kullanılır. `daily/` oturum notları hiçbir yolda gönderilmez: `context --jev`, `jev-review`, `jev-memory`, `jev-answer` ve `auto_context` bunları, `strict_keep` ile aramaya alınmış ya da bir çalışma alanı sayfasına kopyalanmış olsalar bile yerelde tutar. Bu yüzden `on` modunda `context --jev` bir oturum notunu yalnız `strict_keep` ile aramaya alındıysa döndürür; ötekiler için `--jev` olmadan arayın. `remote_allowed` için metin değil JSON/YAML boolean kullanın. Yerelde uygun bulunan böyle kaynaklar, uzakta seçilenlerle dönüşümlü paketlenir; bütün kotayı baştan kaplayamazlar. `aliases: ["ses ofseti", "audio offset"]` yerel aday aramasını genişletir; izin kapılarını aşmaz.

İstek yalnız gizlilik denetiminin yapıldığı ayarla gönderilir: denetim sürerken Jev açılır ya da sağlayıcı değişirse o çağrıda hiçbir şey gitmez. Kaynak dosyalar ve `.beyin-remote.json` gönderimden hemen önce bir kez daha okunur. Çağrıdan sonra kaynak hashleri, indeks revizyonları ve erişim koşulları yeniden kontrol edilir. Değişim varsa puan atılır ve güncel yerel sonuç kullanılır. Timeout, 429, eksik anahtar veya bozuk yanıt yerel sonuçları engellemez. Teşhislerde ham servis hataları bulunmaz.

### Klasörle proje kapsamı (isteğe bağlı)

Proje kapsamı varsayılan olarak kaydın kendi `project` alanıdır. Notlarını klasörle düzenleyen ve bu alanı hiç yazmayan bir kasada `--project` alan her komutun (`context --jev`, `jev-review`, `jev-memory`, `jev-answer`) kapsamı boş kalır. Vault kökündeki `.beyin-projects.json` bunu notlara dokunmadan çözer:

```json
{
  "folders": {"Projeler/Oyun Kanalları": "oyun", "Projeler/Arşiv": "arsiv"},
  "shared_unscoped": true
}
```

- `folders`: vault'a göreli klasör → proje. Kaydın boş olmayan kendi `project` alanı her zaman önce gelir; iç içe klasörlerde en uzun eşleşme kazanır. Eşleşme klasör sınırında durur (`Projeler/Oyun` klasörü `Projeler/Oyun Eski` içindekileri kapsamaz); yollar Unicode NFC, `/` ve büyük/küçük harf farkı gözetmeden karşılaştırılır (macOS ve Windows kasaları gibi). Yazılan her klasör kasada gerçekten bulunmalıdır: yanlış yazılmış ya da yeniden adlandırılmış bir klasör hiçbir notu eşlemez. Bulunamayan klasör uyarı verir ama eşlemesi sınır olarak korunur; eski indeks satırları `shared_unscoped` ile her projeye ortak kayıt olarak açılmaz.
- `shared_unscoped`: `true` ise hiçbir projeye düşmeyen kayıtlar (kurallar, genel notlar) her açık proje sorgusunda ortak kayıt olarak kapsama girer. Başka bir projenin kaydı hiçbir durumda girmez. Varsayılan `false`.
- Dosya yalnız açık proje verilen çağrılarda okunur. Proje göndermeyen her tur bağlamı ve dosyası olmayan kasalar eskisiyle birebir aynı çalışır. Görünürlük, güven, güncellik ve superseded kapıları kapsamın içinde de aynen uygulanır.
- Bozuk dosya (geçersiz JSON, bilinmeyen anahtar, nesne olmayan `folders`, mantıksal değer olmayan `shared_unscoped`) açık proje çağrısını hata ile durdurur. Tek bir hatalı girdi (mutlak ya da `..`/`.` içeren yol, boş proje adı, iki projeye atanmış klasör) ise stderr uyarısıyla atlanır ve diğer eşlemeler çalışmaya devam eder: girdinin kasa içinde işaret edebileceği klasör hiçbir projeye açılmaz, üst klasörün projesine de düşmez ve girdi düzeltilene kadar `shared_unscoped` kapalı sayılır. Kapsam sessizce genişlemez; `doctor` ve `project-scope list` atlanan girdileri adıyla gösterir. Proje klasörünü yeniden adlandırınca dosyayı da güncelleyin.
- Kasa dışındaki kardeş bir depo (örneğin `../depo`) kapsam dosyasına yazılmaz; böyle bir girdi atlanır. Çalışma dizininin ya da üst dizinlerinden birinin adı bir projenin adına veya eşlenen klasörün son adına eşitse oturum kuralları için o proje seçilir.
- `shared_unscoped: true` açıkken dış proje köprüsünden yapılan `context --project` aramaları da ortak kayıtları görür; kişisel notlar ortak rafta kalacaksa `private` görünürlük kullanın.

### Klasörle yerelde tutma (isteğe bağlı)

Vault kökündeki `.beyin-remote.json`, listelenen klasör ve dosyalardaki kayıtları notlara frontmatter yazmadan Jev'e kapatır (#1206):

```json
{"local_only_folders": ["Yerel", "Arşiv/Kapalı"], "local_only_files": ["Taslak.md"]}
```

- Kural yol tabanlıdır ve gönderim anında uygulanır: klasöre sonradan eklenen notlar da, indekste ya da Jev önbelleğinde daha önce bulunan kayıtlar da kapsamdadır. Kart listesi değiştiği için listelenen kaydı içeren eski önbellek cevabı kullanılmaz.
- Elle çağrılar (`context --jev`, `jev-review`, `jev-answer`, `jev-memory`) ve her turdaki `auto_context` aynı kararı uygular. Çalışma alanı ana sayfası listelenen bir kaynaktan alan taşıyorsa ana sayfa da gönderilmez. Kayıtlar yerel aramada kalır; yalnız uzak paylaşım daralır. `context --jev` ve `auto_context` bu kayıtları diğer yerel-only kayıtlar gibi paketler: `on` modunda `context --jev` yalnız güçlü yerel eşleşmesi olanları tutar, yalnız zayıf eşleşen bir kayıt Jev'e sorulamadığı için sonuçtan düşebilir; `jev-review`, `jev-answer` ve `jev-memory` `source_local_only` döner.
- Kural yalnız daraltır: `private`, `remote_allowed: false`, `sensitivity: sensitive` ve diğer kapılar aynen uygulanır; listede olmayan hiçbir kayıt bu dosya yüzünden gönderilebilir olmaz. Listelenen klasördeki bir notun `remote_allowed: true` yazması kuralı aşmaz; not yerelde kalır.
- Eşleşme `.beyin-projects.json` ile aynıdır: vault'a göreli yol, Unicode NFC, `/` ve `\` eşdeğer, büyük/küçük harf farkı gözetilmez, klasör sınırında durur (`Yerel`, `Yerelxyz` içindekileri kapsamaz). Türkçe `ı` ve `İ`, `i` ile aynı sayılır: `kaldık` kuralı `KALDIK` klasörünü de kapsar; bu fazladan eşleşme yalnız daha çok notu yerelde tutar. Dosya girdisi tam yolu eşler. Girdiler desen değildir: `*` ya da `?` içeren girdi dosyayı geçersiz kılar. Listelenen klasörün ya da dosyanın bulunmaması hata değildir, kural yazıldığı gibi uygulanır; ama böyle bir girdi hiçbir notu yerelde tutmaz. `jev status` bulunmayan klasörleri `missing_folders`, aynı eşleşmeyle dosya bulunamayan dosya girdilerini `missing_files` altında gösterir; insan çıktısı ikisinin toplamını "bulunamayan" diye söyler. Not yeniden adlandırıldıysa girdiyi yeni ada göre düzeltin. Bir bağlantı (symlink) üzerinden yazılmış dosya girdisi de bulunamayan sayılır, çünkü notlar indekse bağlantının gösterdiği gerçek yolla girer; girdiye gerçek yolu yazın. `local_only_files` altına yazılmış bir klasör yalnız tam yolu eşlediği için içindeki notları kapsamaz; `missing_files` ile birlikte `files_naming_folders` altında da görünür, onu `local_only_folders` listesine taşıyın.
- **Bozuk dosya hiçbir uzak istek yaptırmaz.** Geçersiz JSON, nesne olmayan içerik, bilinmeyen anahtar, liste olmayan değer, metin olmayan girdi, mutlak ya da `..`/`.` içeren yol, yinelenen anahtar, 64 KB'tan büyük dosya, okunamayan dosya (ör. izin hatası; yalnız gerçekten bulunmayan dosya "yok" sayılır), bağlantı (symlink), klasör ya da düzenli dosya olmayan herhangi bir şey bütün kuralı geçersiz kılar. UTF-8 BOM kabul edilir. Bu durumda elle çağrılar `remote_policy_invalid` teşhisiyle yerel sonuca döner, `auto_context` çağrı yapmaz ve çağrı kaydına `skipped_remote_policy` yazar. `.beyin-projects.json`'dan farklı olarak tek hatalı girdi atlanmaz; dosya düzeltilene kadar Jev ağa çıkmaz.
- Dosya yoksa davranış öncekiyle aynıdır. Jev `off` iken çağrı yolları dosyayı okumaz; bozuk dosya yerel bağlamı etkilemez.
- Dosya her çağrının başında bir kez okunur; okuma sırasında değişirse geçersiz sayılır. Çağrı sürerken yapılan bir değişiklik bir sonraki çağrıda uygulanır.
- Kural yalnız Jev isteklerini (uzak paylaşımı) kapsar; kodlama ajanının hook ile aldığı yerel bağlamı kapsamaz, listelenen notlar orada görünmeye devam eder.
- Kural notların yoluna bakar; kasa içindeki bir klasör bağlantısı (symlink) üzerinden yazılmış kaynak, bağlantının gösterdiği yolla da eşlenir. Sorguya, iddiaya ya da öneriye kullanıcının doğrudan yazdığı veya yapıştırdığı metin bu kuralın kapsamında değildir; o metne yalnız yerel sır örüntüsü taraması uygulanır.
- `jev status` ve Jev yapılandırılmışken `doctor` dosya varsa durumunu `remote_policy` altında gösterir; dosya yoksa bu alan çıktıda yer almaz. Değerler: `ok` (klasör ve dosya listesi, bulunmayan klasörler ve dosyalar) ya da `error` (neden ve `remote_requests: "blocked"`). İnsan çıktısı geçersiz dosyayı ayrıca söyler.
- **Eski sürüme dönüş bu korumayı kaldırır.** Bu desteği içermeyen sürümler (3.24.0 ve öncesi) `.beyin-remote.json` dosyasını tanımaz ve sessizce yok sayar; hata vermez ama listelenen klasörlerdeki notlar Jev açıksa yeniden gönderilebilir. `rollback` öncesinde Jev'i kapatın (`jev off`) ya da bu notlara `remote_allowed: false` yazın.
- Adında `özel`, `gizli`, `kasa`, `şifre` gibi hassas sözcük geçen klasörler bu dosyadan bağımsız olarak zaten indekse ve bağlama girmez.

## Kaydedilmemiş bilgi adayını inceleme

Önce normal `context` ile kaynak kaydının `id` ve `source_sha256` değerlerini alın. Ayrı bir JSON dosyası hazırlayın:

```json
{
  "status":"proposed",
  "project":"demo",
  "claim":"Demo projesinde kısa notlar tercih ediliyor.",
  "evidence":[{
    "record_id":"demo-notlar",
    "source_sha256":"KAYNAK_DOSYANIN_GUNCEL_SHA256_DEGERI",
    "quote":"Demo için kısa notlar kullanalım."
  }]
}
```

```sh
python scripts/beyin_v3.py --vault /path/to/vault --state /path/to/state jev-review --project demo --file proposal.json
```

1–8 kanıt, tam alıntı, aynı proje ve güncel hash zorunludur; alıntı hem indeks metninde hem gerçek kaynakta bulunmalıdır. Kaynak senkronizasyonu eksikse inceleme durur. Yanıt her zaman `approved: false`, `memory_written: false` içerir. Sonuç yalnız iddianın alıntıyla desteklenme puanıdır; başka kartlarla otomatik birleştirme/çelişki çözümü yapmaz. Ayrı inceleyen kişi/ajan kapsam ve zaman sınırını değerlendirir, gerekirse mevcut `note-create` akışını kullanır.

## Kaynaklı hafıza değerlendirmesi (`jev-memory`)

`review` özelliğini kullanır ve aynı `proposal.json` biçimini kabul eder:

```sh
python beyin.py jev-memory --project demo --file proposal.json --json
```

İsteğe bağlı `prior_record_ids: ["eski-karar"]` alanıyla en fazla dört eski kayıt
belirtilebilir. Alan yoksa aynı projedeki uygun yerel adaylardan seçilir; boş liste
eski kayıt karşılaştırmasını kapatır. Bir istekte üç bağımsız Choice sorusu
(destek, kesinlik/niyet, bilgi türü) ve eski kayıt başına bir ilişki sorusu sorulur.
İlişkiler: tekrar, ayrıntılandırma, değişen karar, çelişki veya ilgisiz kayıt.

Herhangi bir cevap düşük güvenliyse, kaynak iddiayı desteklemiyorsa, ifade kesin
değilse veya eski kayıtla çelişiyorsa `route: inspect_sources` döner. Değişen karar
için kaynak tarihleri ayrıca kodda kontrol edilir. Uygun aday bile yalnız
`candidate_for_agent_review` olur; `approved`, `memory_written`, `task_created`
ve `task_completed` her zaman `false` kalır. Aktif ajan kaynağı inceler ve mevcut
yetkisi kapsamında normal kayıt akışını kullanır.

İddia aynı proje ve kitle sınırında reddedilmiş bir `inference` veya `preference`
kaydını yeniden söylüyorsa sonuç `previously_rejected` tanısını ve bu kayıtların
kimliklerini taşır; `candidate_for_agent_review` yerine `inspect_sources` döner.
Bu kontrol her modda, `off` dahil, yerel çalışır: model çağrısı ve yazma yoktur,
reddedilmiş metin ve gerekçe sağlayıcı isteğine girmez. Eşleşme sözcükseldir:
`rejected_matches(store, text, project, audience)` (`beyin_v3.py`) iki taraftaki
metni bağlam aramasıyla aynı biçimde normalleştirir (küçük harf, Unicode biçimi,
Türkçe ekler) ve reddedilen ifadenin, başlığı ya da metniyle, en az %60'ı ve en az
iki terimi yeni iddiada geçiyorsa eşleşir. Başlık ancak en az üç terim taşıyorsa
sayılır; "Kahve tercihi" gibi kısa bir başlık konu etiketidir, iddia değildir.
Anlamca aynı ama başka sözcüklerle yazılmış iddiayı yakalamaz. Olumsuzluğu da
ayırt etmez: reddedilen iddiayı düzelten yeni bir cümle aynı terimleri taşıdığı
için eşleşebilir. Sonuç yalnız yönlendirmeyi `inspect_sources`'a çevirir, hiçbir
şeyi engellemez; son karar kaynağı okuyan ajandadır. Aynı işlev aday üreten başka yollar için de çağrılabilir.

`off` modunda kaynak/alıntı kontrolü yereldir; anahtar, Jev cache veya sağlayıcı
erişimi olmaz. `shadow` değerlendirme yapabilir ama boyutları ve yönlendirmeyi
uygulamaz. İzinli kanıtların ve eski kayıtların tam metni gönderilir; kayıt
başına sınır (Jev'de 4.000, Laya'da modele göre 1.200 veya 400 karakter) aşılırsa
`source_context_incomplete` ile yerel incelemeye dönülür. Bu durumda sonuçta
`context_limit`, sınırı tek başına aşan kayıtların kimlikleri (`oversized_records`) ve
her biri için seri hâle getirilmiş kaynak bağlamının ölçülen karakter sayısını veren
`oversized_record_chars` (`{kayıt_kimliği: karakter_sayısı}`) döner; kaynak metni ve
dosya yolu çıktıya eklenmez. Toplam istek bütçesi aşılırsa da yerel incelemeye dönülür.
Bir kaynak yerel-only ise bütün anlamsal değerlendirme atlanır.

## Jev olmadan devam bağlamı

Hook'un gerçekten teslim ettiği en fazla üç kaynak, aynı harness ve oturumda
"onu da test et" gibi kısa devamlar için hatırlanır. Ham mesaj veya transcript
kaydedilmez; yalnız kaynak kimliği, hash, revizyon, proje ve zaman tutulur.
Somut konudan itibaren 20 dakika sonra süre dolar; belirsiz devamlar süreyi
uzatmaz. Farklı proje, yeni konu, kaynak değişikliği veya izin kaybında kaynak
devralınmaz. Konu ayırımı sınırlı Türkçe/İngilizce kelime kurallarıdır; genel
dil anlama garantisi değildir. Bu yerel özellik Jev modlarından bağımsızdır.

“Onu da yap” veya “Şuna bir bakar mısın?” gibi bir komutta doğrulanmış önceki
kaynak yoksa kanca, sırf aynı sözcükleri içeren notları aramaz ve Jev'e danışmaz.
Bu dar kural, hedefi yalnız bir zamirle belirtilen kısa Türkçe komutlar için geçerli.
“Sunu aç”, “ONU kontrol et”, “Bunu.md aç” gibi bir ad veya dosya içeren istekler
normal aramaya gider. Elle çalıştırılan `context` komutu değişmez.

Örneğin “Sunu aç” bir sunum notu döndürdüyse “Onu da yap” o sunuma
dönebilir. Adı zamirle karışabilen bu tür kısa isteklerde tek bir kaynak
gelmeli ve ad, gösterilen metinde ayrı bir sözcük olarak yer almalıdır.
“Sunu” ile “şunu”, “ONU” ile “onu” aynı kanıt sayılmaz. Birkaç olası
kaynak geldiyse veya ad yalnız başlıktaysa önceki konuya geri dönülmez.

İstemci bir proje belirttiyse o kapsam geçerlidir. Proje belirtmediyse ve çalışma
dizininden başka bir proje açıkça belirlenebiliyorsa önceki konu devralınmaz.
Notun kendi proje alanı ve klasör eşlemesi dikkate alınır. Kapsamı olmayan ortak
bir not, tek başına klasör değişimi yüzünden kaybolmaz. Dizin denetimi normal
aramayı o projeyle sınırlamaz.

Güncel uygulama, araştırma bağlantıları, ölçüm ve sınırlar:
[PR 69 inceleme kanıtı](decision-quality/REVIEW.md).

## Aktarılan çözümler ve ölçüm

Forn Hafıza OS `524fd07` sürümünden bütçeli istemci, kaynak/scope bağlı puan önbelleği, strict skor doğrulaması ve Vercel'in iki ondalığa yuvarlanmış olasılıkları için dar tolerans aktarıldı. Tolerans yalnız Vercel'de matematiksel olarak mümkün dağılımlara uygulanır; doğrudan TypeSafe doğrulaması gevşetilmez. MIT atfı istemcinin içinde ve [lisans dosyasında](THIRD-PARTY-JEV.txt) bulunur.

Önbellek yalnız doğrulanmış puanları ve sınırlı metaveriyi state dizininde saklar; sorgu, kaynak metni ve anahtar saklamaz. Cache anahtarı kaynak sürümü, proje, amaç, model, endpoint ve rubriğe bağlıdır. Token sayaçları sağlayıcıdan gelirse raporlanır; karakter bütçesi token/fatura değildir. İstemcide özel 400 çağrı sınırı yoktur; önceki deney köprüsünün sayacı sağlayıcı hesap kotası değildi.

Öğrenme değişikliklerini ölçerken kaynakları ve soruları yazımdan önce dondurun. Aynı kod/yönlendirmeyle önce/sonra nihai bağlam teslimini ve proje dışına taşmayı ölçün; model açık/kapalı karşılaştırmasını ayrı yapın. Özel kasadaki kartlar ve deney sonuçları bu depoya taşınmadı. Buradaki sentetik offline testler genel anlamsal başarı veya canlı Jev bağlantısı kanıtı değildir.

## Cevaptaki iddiaları kaynaklarıyla denetleme

`jev-answer`, hazırlanmış bir cevaptaki 1–20 iddiayı ayrı ayrı değerlendirir.
Forn Hafıza OS yerel `jev_answer.py` akışındaki kaynak kapısı ve destek/çelişki
ayrımı V3 kayıt kimliği, proje kapsamı ve revizyon sözleşmesine uyarlandı.
Kişisel kayıtlar ve diğer hafıza sistemi güncellemeleri aktarılmadı.

Önce `context` çıktısından kayıt kimliğini ve güncel hash'i alın. `claims.json`:

```json
[
  {
    "text": "Demo projesinde kısa notlar tercih ediliyor.",
    "citations": [
      {
        "record_id": "demo-notlar",
        "source_sha256": "KAYNAK_DOSYANIN_GUNCEL_SHA256_DEGERI",
        "quote": "Demo için kısa notlar kullanalım."
      }
    ]
  }
]
```

```sh
python beyin.py jev-answer --project demo --file claims.json --json
```

Kaynak depodan kullanım:

```sh
python scripts/beyin_v3.py --vault /path/to/vault --state /path/to/state jev-answer --project demo --file claims.json
```

İddia başına en fazla 8 atıf, toplam 32.000 giriş karakteri kabul edilir.
İddialar sağlayıcıya 8'li paketlerle gider (aynı anda en fazla 4 istek). Paket
içinde her iddia kendi anahtarıyla durur (`items.k3`) ve sorusu o yolu
backtick içinde adresler; liste sırası ve dolaylı atıfla adreslemede canlı
Jev'de puanlar komşu iddialara sızıyordu. Bir paket `max_input_chars` sınırını
aşarsa ağ çağrısı yapılmadan ikiye bölünür. Hata veren bir istek yalnız kendi
paketindeki iddiaları `degraded` yapar.

Alıntıyla birlikte kaynak kayıtlarının tam indeks metni ve sınırlı kapsam
metaverisi gönderilir (iddia başına toplam 4.000 karakter). Tam bağlam sığmazsa
kesilmez: iddia `uncertain` ve `source_context_incomplete` ile yerel incelemeye döner. Sonuçta
`context_chars`, `context_limit`, tek başına sınırı aşan kayıtların kimlikleri (`oversized_records`)
ve her biri için ölçülen karakter sayısını veren `oversized_record_chars` (`{kayıt_kimliği: karakter_sayısı}`)
yer alır; listeyle eşlemi boşsa sınırı yalnız alıntılanan kaynakların toplamı aşmıştır. Not metni ve
dosya yolu bu alanlarda tekrarlanmaz. Alıntı birebir
doğru olup notun devamı tersini söyleyebilir ("eski plan ... bu plan iptal
edildi"); yalnız alıntı gönderildiğinde böyle iddialar `supported` çıkıyordu.
Bu bağlam da aynı sır taramasından geçer; eşleşme varsa o iddia gönderilmez ve
`context_sensitive` ile `degraded` olur.

Boş atıf veya eşleşmeyen hash/alıntı `insufficient` döndürür ve o iddia
sağlayıcıya gönderilmez. Alıntı hem indeks kaydında hem gerçek kaynakta aynen
bulunmalıdır. Diğer Jev komutlarındaki proje, görünürlük, güven ve sır
kontrolleri geçerlidir. Bu açık komut `internal` kayıt alıntılarını ve çevresindeki
metni sağlayıcıya gönderebilir; `private` kayıtlar elenir. Normal bağlam ve hook akışı değişmez.

`mechanical_verified`, kaynak/alıntı eşleşmesini
bildirir; anlamsal doğrulama değildir. `off` ve `shadow` modlarında anlamsal
sonuç `uncertain` kalır. `on` modunda her iddia için tek bir seçim sorusu
sorulur: kanıt iddiayı destekliyor mu, iddiayla çelişiyor mu, yoksa iddia
hakkında bir şey söylemiyor mu. Bu, sağlayıcının kendi atıf denetimi tarifidir.

| Seçim | Güven ≥ 0,8 | Güven < 0,8 |
|---|---|---|
| `supports` | `supported` | `uncertain` |
| `contradicts` | `contradicted` | `uncertain` |
| `says_nothing` | `insufficient` | `uncertain` |

Sonuçta `relation` ve `confidence` alanları da döner; `uncertain` sonuçlarda
teşhis `low_confidence` olur. Güven, sağlayıcının seçenek olasılıklarından
türettiği değerdir; doğruluk olasılığı değildir.

0,8 eşiği sağlayıcı tarifindeki başlangıç değeridir; kalibre edilmiş doğruluk
olasılığı veya genel başarı ölçümü değildir. Çağrıdan sonra
kaynak, indeks revizyonu, erişim koşulları veya yapılandırma değişirse sonuç
`degraded` olur. Servis hataları da doğrulanmış sonuç üretmez. Komut cevabı
yeniden yazmaz, aday onaylamaz veya kanonik hafıza kaydı oluşturmaz;
`approved`, `memory_written` ve `rewrites` daima `false` olur. CLI'nin normal
kaynak senkronizasyonu yerel indeksi yenileyebilir; Jev puan önbelleği de
state dizininde güncellenebilir.

Testler sentetik kaynaklar ve offline transport ile çalışır. Tasarım
2026-09-20'de canlı `jev-1.13.0` üzerinde 26 sentetik Türkçe/İngilizce iddiayla
(olumsuzluk eki, farklı sayı/gün, kapsam genişletme, ilgisiz alıntı, birebir
alıntı ama notun devamı tersini söylüyor) seçildi. Uçtan uca, iki sıralama ve
üçer tekrarla 156 sonuç: 138 beklenen net etiket, 18 `uncertain`, yanlış net
etiket yok; 26 iddia 4 istek ve iddia başına yaklaşık 250 giriş token'ı. İki
Score sorulu ve yalnız alıntı gönderen önceki hal iddia başına yaklaşık 750
token harcıyor ve iptal edilmiş plandan alıntı içeren 4 iddianın 3'ünü
kaçırıyordu. Paketleme bedelsiz değildir: zor iddialar paketin sonlarında
güven kaybedip `uncertain` olabiliyor (iddia başına tek istekte 24/24, pakette
18-21/24). Bu küçük bir yapılandırma denemesidir; gerçek kasalarda genel
doğruluk, maliyet avantajı veya kullanıcı kabulü iddia edilmez.

## Her turda otomatik bağlam (`auto_context`)

Diğer üç özellik elle çağrılır. Bu özellik hook'un içinde, her mesajda çalışır; bu yüzden bir mod seçmek onu **açmaz**, ayrıca istenir:

```sh
python beyin.py jev shadow --enable auto_context   # önce ölç
python beyin.py jev on --enable auto_context       # sonra uygula
python beyin.py jev on --disable auto_context      # yalnız bunu kapat
```

Neden var: yerel "strict" eşleşme bir notu ancak iki ortak kelimeyle getirir. Bu, alakasız notu dışarıda tutar ama başka kelimelerle sorulan soruyu da kaçırır ("deploy sonrası eski sürüme nasıl dönerim" sorusu, içinde "geri alma" yazan notu bulamaz). Açıkken hook iki aşamalı çalışır:

1. Yerel arama strict eşleşmelere ek olarak gevşek adaylar bulur. Uzaktan değerlendirmeye izinli en fazla 8 kayıt seçilir: önce strict eşleşmeler, kalan yerlere gevşek adaylar. Gevşek adaylar iki sıranın dönüşümlü birleşimidir: bütün notun sözcük ağırlığı ve notun isteme en çok uyan bölümünün ağırlığı (strict bölüm puanı, eşiksiz). Böylece uzun bir notun tek bölümündeki cevap, istemin genel bir sözcüğünü tekrar eden kısa notların arkasında kalmaz; sözcük sırasının ilk adayı da yerini korur (#533). Bölüm sırası aynı turda strict aramanın kurduğu bölüm dizinini kullanır; dizin henüz hazır değilse yalnız sözcük sırası kullanılır. Her sıradan en fazla 64 aday bakılır. `daily/`, hariç tutulan klasörler, yerel-only ve zaten strict'te olan kayıtlar sıra kesilmeden önce ayıklanır, yer tüketmez. Havuz aynı görünürlük, güven, tazelik ve supersede kapılarından geçer; `daily/` ve `private` kayıtlar havuza girmez. Sağlayıcıya giden kart sayısı ve kart başına metin sınırı değişmedi.
2. Tek bir Jev isteği bir konu kapısı ("bu mesaj somut bir konu mu, selam/onay mı") ve aday başına bir evet/hayır sorar.

Sonuç `on` kipinde şöyle uygulanır: konu kapısı 0,25 altındaysa hiçbir not eklenmez. Strict eşleşme 0,4 altına düşerse çıkarılır. Gevşek aday yalnız 0,6 ve üstünde eklenir. En fazla 5 kayıt, aynı karakter bütçesi. Hiçbir şey değişmiyorsa yerel sonuç olduğu gibi kullanılır. `shadow` kipinde çağrı yapılır, sonuç değişmez, yalnız sayaçlar yazılır (`dropped`, `rescued`).

Yerel sonuca geri dönülen durumlar: 12 karakterden kısa mesaj, yerel sır örüntüsü eşleşmesi, eksik anahtar, zaman aşımı, 429, bozuk yanıt, çağrı sırasında değişen kaynak, kill switch. Hook'un verdiği süre (en fazla 2 saniye) yerel hazırlığı da kapsar (aday seçimi ve uzun notların sır taraması dahil): sağlayıcı yalnız yerel işten kalan süre kadar beklenir, süre yerel işte biterse çağrı yapılmaz ve yerel sonuç kullanılır. Hook kendi 5 saniyelik sınırına yaklaşmışsa hiç çağırmaz. Tam metninde sır örüntüsü eşleşen not karta alınmaz, yerel sonuçta kalır. `jev.json` yoksa Jev modülü içe aktarılmaz.

Bedeli açıkça: her mesajda mesaj metni ve aday notların başlığı ile sorguya göre seçilen en fazla 600 karakterlik pasaj görünümü sağlayıcıya gider. Strict aramanın iki pasajı varsa ikisine de yer ayrılır; uzun pasajlarda sorguyla eşleşen pencere seçilir. Gevşek adayın da ilgili bölümü yerelde seçilir. Kurtarılırsa son zarf en fazla 3.300 karakterlik açılışa öncelik verir. Notun tamamını, açılışla birincil eşleşen pasajı veya açılışla bu pasajın sorguya göre seçilen en fazla 600 karakterlik penceresini taşıyan görünümlerden kalan bütçeye tam sığan ilkini kullanır (`pack_widened`). Hiçbiri sığmazsa açılış kalır. Bu yerel teslim tercihi Jev kartını büyütmez. Bölüm başlığı ve aralıklar arasındaki `[…]` işareti bu 600 karaktere dahildir. Kart şeması, aday sayısı, istemin 2.000 karakterlik sınırı, metadata alanları ve son gönderimden önceki sır taraması değişmez. `private` / `remote_allowed` kontrolleri her zamanki gibi uygulanır. İstanbul'dan daha önce ölçülen tek atımlık çağrı ortanca 1,3 saniye, yüzde onu 2 saniyenin üstündeydi (sunucu ABD batı kıyısında); yeni pasaj görünümü için canlı gecikme ve eşik davranışı ayrıca ölçülmelidir.

Ölçüm (2026-09-20, canlı Jev, 12 sentetik Türkçe/İngilizce not, 26 mesaj, tek koşu): ilgili notu bulma 13/17'den 15/17'ye çıktı, alakasız not enjeksiyonu 2'den 1'e indi, strict'in bulduğu hiçbir ilgili not kaybedilmedi, bir çağrı zaman aşımına uğrayıp yerel sonuca döndü. Bir yanlış ekleme oldu ("bu fonksiyonu test için refactor et" mesajına test stratejisi notu). Bu sentetik bir ölçümdür ve Jev aynı isteğe her seferinde biraz farklı puan verir; gerçek kasada isabet daha düşük çıkabilir. Kendi notlarınızda önce `shadow` ile birkaç gün sayaçlara bakın, sonra `on` yapın.

## OpenRouter üzerinden Jev (isteğe bağlı)

Jev'e TypeSafe API'si yerine OpenRouter'ın Decisions API'si üzerinden de ulaşılabilir. Model aynıdır (TypeSafe'in Jev'i); değişen, isteğin gittiği adres, kullanılan anahtar ve faturadır. TypeSafe hesabı olmayan ama OpenRouter hesabı olan kullanıcı içindir. Varsayılan sağlayıcı (`typesafe`) ve varsayılan kapalı mod değişmez.

### Yalnız açık seçimle

OpenRouter not metnini alan bir sağlayıcıdır; bu yüzden yalnız kullanıcı açıkça seçince kullanılır:

```sh
export OPENROUTER_API_KEY=...                   # ya da env_file içinde
python beyin.py jev shadow --provider openrouter # önce ölç
python beyin.py jev on --provider openrouter
python beyin.py jev status
```

`--provider openrouter` `jev.json`'a yazılır ve sonraki `jev on|shadow|off` ve `--enable/--disable` komutlarında korunur. Ortamda (ya da `env_file` içinde) `OPENROUTER_API_KEY` bulunması onay sayılmaz: sağlayıcı seçilmemişse bu değişken hiç okunmaz; seçilen sağlayıcı, gönderilen istekler, `jev.json`, `jev status` (JSON ve insan çıktısı; `doctor` aynı durumu okur), danışman sonuçları ve çağrı kaydı değişkenin olmadığı durumla birebir aynıdır (`tests/v3_jev_openrouter_test.py`, `ExplicitChoiceTest`, `CommandTest`). TypeSafe ve OpenRouter anahtarları birlikte varsa da sağlayıcı `typesafe` kalır.

OpenRouter seçiliyken anahtar yoksa ya da sonradan kaybolursa çağrı, diğer sağlayıcılardaki gibi `credentials_missing` ile yerel sonuca düşer; `TYPESAFE_API_KEY` yerine kullanılmaz ve sağlayıcı kendiliğinden değişmez. `jev status` bunu `warning` (`OPENROUTER_API_KEY is not set; calls degrade to local results.`) ve insan çıktısında `OPENROUTER_API_KEY yok: cagrilar yerel sonuca duser.` ile söyler. TypeSafe'e dönmek için `jev on --provider typesafe`.

- Anahtar: `OPENROUTER_API_KEY`, ortamda ya da `env_file` içinde (diğer anahtarlarla aynı ayrıştırma: `export`, tırnak, kabuk genişletmesi yok). Ortam değişkeni dosyadakine üstün gelir. Komut anahtarı kabul etmez, yazdırmaz; `status` yalnız değişkenin adını (`key_variable`) ve var olup olmadığını (`key_present`) gösterir.
- Ayar `jev.json` içinde ayrı bir `openrouter` bloğunda durur; üst düzeydeki TypeSafe `model` değeri korunur. Komutun yazdığı dosya:

  ```json
  {"mode": "on", "provider": "openrouter", "openrouter": {"model": "typesafe/jev-1.14-20261014"}}
  ```

- `jev status --check` OpenRouter'ı yoklamaz (`server.reason: not_applicable`); her yoklama ücretli bir karar isteği olurdu. `doctor` ağa çıkmaz; Jev satırında sağlayıcıyı gösterir ("sağlayıcı: openrouter").

### Ne gönderilir, nereye

Adres sabittir: `POST https://openrouter.ai/api/alpha/decisions`. `base_url` ve `TYPESAFE_BASE_URL` bu sağlayıcıda kullanılmaz; yönlendirme (redirect) reddedilir; tanımlı HTTPS proxy, uzak TypeSafe çağrılarında olduğu gibi kullanılır. `TYPESAFE_API_KEY` OpenRouter'a hiç gönderilmez, `OPENROUTER_API_KEY` de TypeSafe'e.

OpenRouter'a TypeSafe'e gidenle aynı metin gider; gövde aynıdır, yalnız `model` alanı OpenRouter model adıdır ve gövdeye uç nokta sabitlemesi (`provider` alanı, [aşağıda](#uç-nokta-sabitleme-sıfır-veri-saklama)) eklenir. Amaca göre:

- `auto_context` (her tur, `--enable auto_context` ile): istem (en çok 2.000 karakter) ve en çok 8 `internal`/`public` notun başlığı ile en çok 600 karakterlik pasaj görünümü, proje/durum/tarih bilgisi.
- `context --jev`: sorgu ve en çok 16 adayın başlığı (160 karakter), metin kesiti (800 karakter), proje/durum/tarih bilgisi.
- `jev-answer`, `jev-review`, `jev-memory`: iddia ya da öneri metni, tam alıntılar ve kaynağın bu bölümlerde anlatılan bağlam penceresi.

Gizlilik kuralları değişmez: `private`, `remote_allowed: false`, `sensitivity: sensitive`, `.beyin-remote.json` ile yerelde tutulan, `daily/` kayıtları ve sır taramasına takılan metin gönderilmez; acil kapatma, özellik anahtarları, zaman aşımı ve hook'un 2 saniyelik sınırı aynen uygulanır. Fark, verinin önce OpenRouter'a, oradan TypeSafe'e gitmesidir: iki şirketin veri politikası birlikte geçerlidir. OpenRouter bu model için AB içi yönlendirme sunmuyor (2026-12-02).

### Uç nokta sabitleme (sıfır veri saklama)

OpenRouter Jev'i TypeSafe'in iki uç noktasından sunuyor: `typesafe` ve `typesafe/zdr` (`GET /api/v1/models/typesafe/jev-1.14/endpoints`, 2026-12-03; iki satırın `provider_name` değeri de `TypeSafe`, listede veri politikası alanı yok). OpenRouter'ın sıfır veri saklama listesinde (`GET /api/v1/endpoints/zdr`) bu modelden yalnız `typesafe/zdr` var; OpenRouter arayüzü bu uç noktayı, sağlayıcının istemlerle eğitim yapmadığı ve istem verisini saklamadığı bir uç nokta olarak tanımlıyor. Her OpenRouter isteği bu uç noktaya sabitlenir; gövdeye şu alan eklenir ve ayarla kapatılamaz:

```json
"provider": {"only": ["typesafe/zdr"], "zdr": true, "allow_fallbacks": false}
```

- `only` yalnız bu uç noktaya izin verir, `zdr: true` OpenRouter'ın ZDR listesinde olmayan uç noktaları eler, `allow_fallbacks: false` başka sağlayıcıya geçişi kapatır. İki süzgeç birbirinden bağımsız olarak canlı denendi (aşağıda). Koşul karşılanamazsa OpenRouter isteği başka bir uç noktaya göndermez, 404 döndürür; danışman yerel sonuca düşer (`http_error`, `http_status: 404`) ve ikinci istek göndermez.
- Cevaptaki `provider` alanı `TypeSafe` olmalıdır. Eksikse ya da başka bir ad taşıyorsa cevap atılır ve yerel sonuç kullanılır (`answers_invalid`, `answer_issue: provider_mismatch`). Bu alan şirketi adlandırır, uç noktayı değil: `typesafe` uç noktasına yönlendirilen istek de `TypeSafe` döndü. Cevap tarafındaki denetim bu yüzden ZDR uç noktasını kanıtlamaz, yalnız cevabın TypeSafe'ten geldiğini gösterir; uç noktayı belirleyen istekteki sabitlemedir ve onu OpenRouter uygular.
- Bildirilen ad sonuçta ve kayıtta `reported_provider` olarak durur ve önbelleğe yazılır. Sabitleme önbellek anahtarına girer, bu yüzden sabitlemeden önce yazılmış cevaplar bulunmaz. Sağlayıcı adı olmayan ya da `TypeSafe` olmayan bir önbellek kaydı kullanılmaz, istek yeniden gönderilir (`cache_provider_unverified`).
- TypeSafe, Vercel ve Laya istekleri değişmedi; `provider` alanı yalnız OpenRouter'a gider.

Canlı gözlem (2026-12-03, sentetik metin, model `typesafe/jev-1.14-20261014`, 20 Decisions isteği; ham gözlemler bu depoya alınmadı):

| İstekteki `provider` | HTTP | Gözlem |
| --- | --- | --- |
| yok | 200 | cevapta `provider: "TypeSafe"` |
| `only: ["typesafe/zdr"]`, `allow_fallbacks: false` | 200 | `TypeSafe` |
| `zdr: true` | 200 | `TypeSafe` |
| motorun gönderdiği biçim (yukarıda), motorun kendi istemcisiyle | 200 | `TypeSafe`, `typesafe/jev-1.14-20261014`; ikinci çağrı önbellekten |
| `only: ["parasail"]` (modeli sunmayan sağlayıcı) | 404 | "No allowed providers are available for the selected model" |
| `only: ["typesafe/no-such-variant"]` | 404 | aynı ileti: uç nokta kısmı da denetleniyor |
| `only` ve `ignore` ikisi de `typesafe/zdr` | 404 | OpenRouter'ın yönlendirme dökümü `only` adımında 2 uç noktayı 1'e indirdi |
| `zdr: true`, `ignore: ["typesafe/zdr"]` | 404 | "No endpoints found matching your data policy (Zero data retention)" |
| `data_collection: "deny"`, `ignore: ["typesafe/zdr"]` | 200 | `deny` ZDR olmayan `typesafe` uç noktasını elemiyor; bu yüzden kullanılmadı |
| `only: ["typesafe"]`, `ignore: ["typesafe/zdr"]` | 200 | yine `provider: "TypeSafe"`: cevap iki uç noktayı ayırt etmiyor |
| `{"no_such_field": true}` | 200 | bilinmeyen yönlendirme alanı hata vermeden yok sayılıyor |
| `"typesafe/zdr"` (nesne yerine dize) | 400 | şema hatası |
| `only: ["parasail"]`, motorun istemcisiyle | 404 | yerel sonuç, `http_error`, tek istek |

Ne söylenebilir, ne söylenemez:

- "Eğitim yapmaz, saklamaz" ifadesi OpenRouter'ın bu uç nokta için verdiği tanımdır. Motor bunu denetleyemez; yalnız isteğin bu uç noktayı istediğini ve cevabın TypeSafe adıyla döndüğünü bilir. OpenRouter'ın kendi tuttuğu kayıtlar (istek meta verisi, ücret, üretim kaydı) bu tanımın dışındadır; iki şirketin politikası geçerli olmaya devam eder.
- Decisions API (`alpha`) `provider` alanını belgelemiyor; OpenRouter belgesi bu alanı sohbet ve yanıt API'leri için anlatıyor. Davranış 2026-12-03'teki canlı gözlemdir. Bilinmeyen yönlendirme alanları sessizce yok sayıldığından, OpenRouter bu API'de `provider` desteğini kaldırırsa sabitlemenin de hata vermeden etkisiz kalabileceği varsayılmalıdır (çıkarım; denenmedi). Cevap tarafındaki denetim bunu yakalamaz. Sabitlemenin hâlâ uygulandığını görmenin yolu, modeli sunmayan bir sağlayıcıya sabitlenmiş tek bir isteğin 404 döndüğünü yeniden denemektir.
- OpenRouter'ın üretim kaydı sorgusu (`GET /api/v1/generation?id=...`) iki uç nokta için farklı `endpoint_id` gösterdi; bu kimlikler herkese açık uç nokta listesinde yok ve her çağrıya ikinci bir istek eklerdi. Motor bunu kullanmaz.

Decisions API Jev'in `{model, state, questions}` biçimini ve `noul`/`choice`/`score` soru tiplerini aynen kabul ediyor; anahtarlı öğeler ve backtick içindeki yollar (`notes.k3`, `items.k1`), faset ve paketleme sınırları değişmez. Cevaplar da aynı tiplerle döner ve aynı doğrulamadan geçer. Farklar yalnız OpenRouter sağlayıcısında geçerlidir:

- Olasılıklar iki ondalığa yuvarlanmış gelir (canlı: `{"0":0.07,"1":0.04,"2":0.89}`). Vercel köprüsü için kullanılan dar tolerans OpenRouter'a da uygulanır: yalnız bağımsız yuvarlamanın üretebileceği dağılımlar kabul edilir, toplamı tutmayan veya puanla çelişen dağılım reddedilir. Doğrudan TypeSafe doğrulaması gevşetilmez.
- Sağlayıcı soruyu reddedebilir (`type: "refusal"`); o istek atılır ve yerel sonuç kullanılır (`answer_issue: answer_refusal`). Cevaptaki `legend`, `id` ve `cost_details` alanları saklanmaz.
- Cevaptaki `model` alanı denetlenir: Jev ailesinden gelmeyen ya da sabitlenen sürümle uyuşmayan cevap atılır (`answers_invalid`, `answer_issue: model_mismatch`).
- Cevaptaki `provider` alanı denetlenir: `TypeSafe` değilse ya da yoksa cevap atılır (`answers_invalid`, `answer_issue: provider_mismatch`). Ad, sınırlı bir tanımlayıcıysa `reported_provider` olarak sonuçta, kayıtta ve önbellekte durur. Bu denetimin neyi kanıtlamadığı [Uç nokta sabitleme](#uç-nokta-sabitleme-sıfır-veri-saklama) bölümündedir.

**Alpha API.** Yol `alpha`'dır: biçim veya hata davranışı haber vermeden değişebilir. Böyle bir değişiklik yanlış puan değil, doğrulama hatası ve yerel sonuç üretir. HTTP hataları mevcut kodlara eşlenir: 401 `http_unauthorized`, 402 `http_error`, 403 `http_forbidden`, 404 `http_error` (ör. sabitlenen uç nokta kullanılamıyor), 429 `http_rate_limited`, 5xx `http_server_error`.

### Model ve modele göre kalibrasyon

Eşikler (kapı 0,25, tutma 0,4, kurtarma 0,6, güven 0,8) OpenRouter üzerinden yalnız bir modelde ölçüldü: `typesafe/jev-1.14-20261014` (ölçüm sırasında `~typesafe/jev-latest` takma adı buna gidiyordu). `THRESHOLDS` içinde yalnız `('openrouter', 'typesafe/jev-1.14-20261014')` satırı `verified: true`'dur; `('openrouter', '*')` gibi bütün modelleri kapsayan bir satır yoktur.

Hangi satırın geçerli olduğuna ayardaki ad değil, **cevabı veren model** karar verir: Decisions API her cevapta modeli bildirir (canlı, 2026-12-03: `typesafe/jev-1.14-20261014`, `~typesafe/jev-latest` ve `typesafe/jev-1.14` istekleri bu adla döndü). Cevap ölçülen modelden gelmediyse (takma ad yeni bir sürüme geçtiyse, `typesafe/jev-1.13` gibi başka bir sürüm sabitlendiyse ya da model alanı okunamadıysa) o cevap ölçülmemiş sayılır ve `on` modunda bile `shadow` gibi işlenir: puanlar sonuçta ve kayıtta görünür, hiçbir şeyi değiştirmez. Mevcut "ölçülmemiş" işareti yalnız `auto_context`'i durduruyordu (`context --jev` ona bakmıyor, `jev-answer` yalnız işaret ekliyordu); OpenRouter için bu yetmediğinden kural bütün yollarda geçerlidir:

| Yol | Ölçülen modelin cevabı | Başka modelin cevabı |
| --- | --- | --- |
| `auto_context` | eşiklerle uygulanır | bağlam değişmez; kayıtta `outcome: scored_unverified` |
| `context --jev` | sıralama/süzme uygulanır | yerel sonuç; `jev.mode: "shadow"`, `jev.calibration: "unverified_for_model"` |
| `jev-answer` | etiket ve güven uygulanır | her iddia `uncertain` (`semantic_shadow`); `calibration: "unverified_for_model"` |
| `jev-memory` | yol (`route`) hesaplanır | `shadow_not_applied`; `calibration: "unverified_for_model"` |

Danışman sonucunda (`evaluate`) bu durum `mode: "shadow"`, `calibration: "unverified_for_model"`, `diagnostics` içinde `model_unverified` olarak görünür; ölçülen modelin cevabı `calibration: "measured"` taşır. Kayıttaki `reported_model` takma adın ne zaman başka sürüme geçtiğini gösterir. Paketlere bölünen bir `context --jev` havuzunda tek bir paket bile başka modelden geldiyse havuzun tamamı uygulanmaz. Önbellek, cevabı veren modeli ve sağlayıcı adını da saklar: önbellekten okunan cevap aynı kurallara tabidir.

Varsayılan model sabit `typesafe/jev-1.14-20261014`'tür (OpenRouter bu adı istek modeli olarak kabul etti ve aynı adla cevap verdi, 2026-12-03). Takma ad ya da başka sürüm `--model` ile seçilebilir:

```sh
python beyin.py jev on --provider openrouter --model '~typesafe/jev-latest'   # en yeni Jev; yalnız ölçülen modelden gelen cevaplar uygulanır
python beyin.py jev on --model typesafe/jev-1.14                              # sürüm; aynı kural
python beyin.py jev on --model typesafe/jev-1.14-20261014                     # varsayılana dönüş
```

`--model` OpenRouter sağlayıcısında (kayıtlı veya aynı komutta seçilmiş) Jev ailesini (`~typesafe/jev-latest` veya `typesafe/jev-X.Y[.Z][-YYYYMMDD]`) kabul eder; Laya'da checkpoint seçer. Laya checkpoint'i ya da Jev adı olmayan değer, önceki sürümdeki gibi argparse tarafından reddedilir (çıkış 2); OpenRouter'da Laya checkpoint adı `openrouter_model_invalid` ile reddedilir ve `jev.json` değişmez. `--base-url` yalnız Laya içindir.

`jev status` ayardaki modele göre ne bekleneceğini söyler (`openrouter.measured_model`, `calibration`, `calibration_notice`):

| Ayardaki model | `calibration` | Anlamı |
| --- | --- | --- |
| `typesafe/jev-1.14-20261014` (varsayılan) | `measured` | cevaplar ölçülen modelden gelir ve uygulanır |
| `~typesafe/jev-latest`, `typesafe/jev-1.14` | `checked_per_answer` | yalnız ölçülen modelden gelen cevaplar uygulanır; takma ad başka sürüme geçerse puanlar yalnız kaydedilir |
| başka her model | `jev_thresholds_unverified_for_openrouter` | puanlar hiçbir zaman uygulanmaz, yalnız kaydedilir (`auto_context_applied: false`) |

Yeni bir modeli ölçülmüş saymak, onun için `THRESHOLDS`'a ayrı bir satır eklemek demektir; bu, o model üzerinde aşağıdaki gibi bir ölçüm gerektirir.

### Ücret

OpenRouter her cevapta `usage.cost` bildirir; değer sonuçta `usage.cost`, kayıtta `cost` olarak durur. 2026-12-02'deki kalibrasyonda 458 istek (çoğu 8 kartlık `auto_context` isteği) 0,047 USD tuttu, istek başına ortalama yaklaşık 0,0001 USD; ücret neredeyse yalnız giriş token'ına bağlı (iki kısa notlu bir istek 504 token, 0,000021 USD). Bu fiyatlar OpenRouter'ın o günkü fiyatıdır ve takma ad yeni sürüme geçince değişebilir. Ödeme ve harcama sınırı OpenRouter hesabındadır; 402 (kredi yok) ve 403 (harcama sınırı) yerel sonuca düşer.

### Ölçüm

Ölçüm (2026-12-02, canlı OpenRouter, tek koşu). Motorun kendi istek kurucuları ve doğrulayıcıları kullanıldı; sorular `beyin-retrieval-eval` deposunun yalnız geliştirme setlerinden (`paraphrase_v2_dev`, `controls_v2_dev`) ve 12 sentetik selamlaşmadan geldi. Her soruya 8 kart: hedef not, aynı klasörden kardeş notlar (aynı konu, başka ayrıntı) ve başka konulardan notlar. İki model ölçüldü: takma ad (`jev-1.14-20261014`) ve sabit `typesafe/jev-1.13` (TypeSafe API'sinde eşiklerin ayarlandığı sürüm ailesi).

| Ölçüt | Eşik | jev-latest (1.14) | jev-1.13 | TypeSafe API, 2026-09-20 |
| --- | --- | --- | --- | --- |
| Konu kapısı, selam/teşekkür (12) | 0,25 | en çok 0,09 | en çok 0,11 | ≤ 0,16 |
| Konu kapısı, gerçek konular (150 soru) | 0,25 | en az 0,39, ortanca 0,95 | en az 0,53, ortanca 0,90 | ≥ 0,39 |
| Konu kapısı, ajan komutları (11) | 0,25 | 6/11 geçti, en çok 0,71 | 6/11 geçti, en çok 0,67 | ölçülmedi |
| Konu dışı notlar (615) | tutma 0,4 / kurtarma 0,6 | en çok 0,14 | en çok 0,18 | ≤ 0,31 |
| Kontrol istemlerindeki notlar (352) | kurtarma 0,6 | en çok 0,55, 0 geçti | en çok 0,47, 0 geçti | ölçülmedi |
| Kardeş notlar (435) | kurtarma 0,6 | ortanca 0,01, 2 geçti | ortanca 0,02, 2 geçti | ölçülmedi |
| Hedef notlar (150) | tutma 0,4 / kurtarma 0,6 | ortanca 0,96; 145 tutma, 133 kurtarma üstünde | ortanca 0,91; 147 / 136 | ≥ 0,76 |
| `context --jev` puanı, hedef (30) / diğer (210) | 1,0 | hedef en az 1,53; diğerlerinden 1'i ≥ 1 | hedef en az 1,71; 4'ü ≥ 1 | ölçülmedi |
| `jev-answer`, 36 sentetik iddia | güven 0,8 | 36/36 doğru seçim, 34 güvenli, yanlış güvenli 0 | 36/36, 33 güvenli, 0 | 26 iddia, yanlış net etiket 0 |
| Gecikme (bu makineden, n=224) | | ortanca 447 ms, p90 612 ms | ortanca 415 ms, p90 657 ms | ortanca 1,3 s (İstanbul) |

Selam ile gerçek konu arasındaki boşluk, konu dışı notlar ile kurtarma eşiği arasındaki boşluk iki sürümde de en az TypeSafe API ölçümündeki kadar geniş; iki sürüm birbirine yakın. Bu yüzden eşikler değiştirilmedi. Ölçülmüş sayılan satır yalnız `typesafe/jev-1.14-20261014` içindir; `typesafe/jev-1.13` sütunu karşılaştırma içindir ve bu sürüm `THRESHOLDS`'ta doğrulanmış değildir. Ajan komutlarının yarısı konu kapısını geçiyor ("bu SQL sorgusunu daha hızlı hale getir"); ikinci aşamada bu istemlerin hiçbir notu kurtarma eşiğini geçmedi. Hedef notların yaklaşık onda biri kurtarma eşiğinin altında kaldı (en düşük 0,17); gevşek aday olarak gelselerdi eklenmezlerdi.

Sınırlar: tek koşu, sentetik ve Türkçe; sorular ile notları aynı yazar hazırladı. TypeSafe API ile aynı istekler yan yana çalıştırılmadı (bu ortamda TypeSafe anahtarı yoktu); karşılaştırma eski ölçümün belgelenmiş aralıklarıyladır. Takma adın gideceği sonraki sürümler ölçülmedi; yukarıdaki kural onların cevaplarını uygulamaz. Kendi notlarınızda önce `shadow` ile sayaçlara bakın. Ham veri ve betik: `beyin-retrieval-eval/engine_runs/jev_openrouter_calibration.py`, `jev-openrouter-calibration.json`.

**Kurulu ürün üzerinden (2026-12-02, tek koşu).** Ölçüm, bu değişikliğin öncülü olan daldan üretilen release ZIP'iyle yapıldı; o dalda sağlayıcı ortamdaki anahtara göre kendiliğinden seçiliyordu, bu sürümde aynı ayar için `--provider openrouter` gerekir. Paket yönlendirilmiş bir ev dizininde temiz kuruldu; 105 sentetik not gerçek Markdown dosyası olarak yazılıp `beyin.py sync` ile indekslendi; Jev `shadow --enable auto_context` ile, sağlayıcı `openrouter` ve model `~typesafe/jev-latest` (cevaplayan `typesafe/jev-1.14-20261014`) olarak açıldı. Her modda 40 soru (ifade başına 8) ve 32 kontrol istemi iki yoldan soruldu: kurulumun yazdığı `UserPromptSubmit` hook komutu (`auto_context`) ve `beyin.py context "<soru>" --project eval --jev` (proje kapsamı notlara dokunmadan `.beyin-projects.json` ile verildi).

| Yol / mod | İlk kayıt doğru (40) | Yalnız yanlış not | Boş | Kayıt gelen kontrol (32) | Ortanca / p95 süre |
| --- | --- | --- | --- | --- | --- |
| hook, off | 17 | 5 | 18 | 5 | 292 / 351 ms |
| hook, shadow | 17 | 5 | 18 | 5 | 777 / 1.140 ms |
| hook, on | 20 | 0 | 20 | 2 | 816 / 1.036 ms |
| `context --jev`, off | 17 | 20 | 0 | 32 | 188 / 195 ms |
| `context --jev`, shadow | 17 | 20 | 0 | 32 | 773 / 1.051 ms |
| `context --jev`, on | 21 | 1 | 18 | 3 | 762 / 1.064 ms |

Shadow ve on modlarında 72'şer `auto_context` ve 80'er `retrieval` isteği gitti (bazı `context --jev` havuzları iki pakete bölündü); hiçbiri `degraded` olmadı, zaman aşımı yok; sağlayıcının bildirdiği gecikme ortanca 419-498 ms. Toplam ücret 0,053 USD (mod başına `auto_context` 0,0067, `context --jev` 0,0199 USD). Hook'ta `on` üç `partial` soruyu kurtardı, hedefin gelmediği beş soruda gelen yanlış notları çıkardı, hedefin geldiği dört soruda yanındaki ilgisiz notları da çıkardı, kontrol istemlerindeki yanlış notları 5'ten 2'ye indirdi; ikisi de konu kapısını geçen ajan komutlarıydı (biri kurulumun `Kurallar.md` notunu getirdi). `context --jev` `on` modunda 1,0 altındaki kartları attığı için cevapsız sorular boş döndü; bir `inflected` soruda yerel sıranın ilk kaydı olan hedef 1,0 altında puanlanıp düştü. Başka sözcüklerle sorulan (`para_a`, `para_b`) 16 sorunun hiçbiri çözülmedi: bu aşamada adaylar hâlâ yalnız yerel sözcük aramasından geliyor, Jev yalnız bu adayları süzer. Çalışma dizinindeki 1.124 dosyanın hiçbirinde anahtar yoktu; gerçek ev dizini değişmedi. Shadow modunun bir bölümünde aynı makinede ilgisiz bir dosya sistemi taraması çalıştı; o moddaki süreler biraz yüksek olabilir. Betik ve ham veri: `beyin-retrieval-eval/engine_runs/jev_openrouter_e2e.py`, `jev-openrouter-e2e.json`.

### Geri alma

OpenRouter seçildiğinde `jev.json` her zaman `openrouter` bloğunu taşır. Bu bloğu tanımayan önceki sürümler (Laya bloğunu tanıyanlar dahil) dosyayı geçersiz sayar ve danışmanı kapatır (`config_invalid`, `mode: "off"`): model adını veya bir anahtarı TypeSafe'e göndermez, ağa çıkmaz, yerel sonuç değişmez. Eski sürümde Jev'i yeniden açmak için bloğu `jev.json`'dan silin (eski `jev` komutu da geçersiz dosyaya yazmaz). `typesafe`'e dönüş (`jev on --provider typesafe`) bloğu saklar; bu yüzden dönüşten sonra da önceki sürüm danışmanı kapalı tutar. Elle yazılmış, bloksuz `{"provider":"openrouter"}` yeni sürümde varsayılan modelle çalışır; önceki sürümler ise bilinmeyen sağlayıcı adını `typesafe` gibi okur, bu yüzden elle yazmak yerine komutu kullanın.

## Google Gemini Decisions API (isteğe bağlı)

Google'ın Gemini API'sindeki Decisions uç noktası (`gemini-decision-1`, `gemini-decision-2`) Jev'in sorduğu tipli soruları (`noul`, ölçütlü `score`, ölçütlü `choice`) aynı biçimde cevaplar. Bu sağlayıcı yalnız açıkça seçilince kullanılır; varsayılan sağlayıcı değişmez. Eşikler iki model için ayrı ölçüldü; başka her Gemini Decisions modeli `on` modunda bile gölge gibi çalışır.

```sh
export GEMINI_API_KEY=...                   # ya da env_file içinde
python beyin.py jev shadow --provider google                          # önce kendi notlarınızda gölge
python beyin.py jev status
python beyin.py jev on --provider google                              # varsayılan model gemini-decision-2
python beyin.py jev on --provider google --model gemini-decision-1    # v1'de kalmak için
```

- `GEMINI_API_KEY` yalnız kayıtlı sağlayıcı `google` iken okunur (ortamdan ya da `env_file`'dan). Ortamda bulunması tek başına hiçbir şeyi değiştirmez; başka sağlayıcıların anahtarı Google'a gitmez, Google anahtarı da başka sağlayıcıya gitmez. Anahtar yoksa çağrı `credentials_missing` ile yerel sonuca düşer. Anahtar `jev.json`'a, kayda ya da önbelleğe yazılmaz.
- Adres sabittir: `POST https://generativelanguage.googleapis.com/v1beta/decisions`. Anahtar `x-goog-api-key` başlığında gider, adreste değil. `base_url` ve `TYPESAFE_BASE_URL` bu sağlayıcıyı yönlendirmez; yönlendirme reddedilir.
- Ayar `jev.json` içinde ayrı bir `google` bloğundadır (`{"model": "gemini-decision-2"}`); üst düzeydeki TypeSafe `model` değeri korunur. `--model` Google sağlayıcısında `gemini-decision-N[-sürüm]` biçimini kabul eder; başka bir değer argparse tarafından reddedilir (çıkış 2) ya da `google_model_invalid` ile `jev.json` değişmeden döner.

### Google'a ne gönderilir

API `state` alanını kabul etmez (canlı, 2026-12-11: `Unknown parameter 'state'`). Motor Jev için kurduğu gövdeyi aynen kurar; yalnız `state` nesnesi JSON metni olarak `input` alanına yazılır, `questions` değişmez:

```json
{"model": "gemini-decision-2", "input": "{\"request\": \"...\", \"scope\": \"auto\", \"notes\": {\"k0\": {\"title\": \"...\", \"excerpt\": \"...\"}}}", "questions": {"topical": {...}, "k0": {...}}}
```

Giden metin Jev'e gidenle aynıdır: istem, aday notların başlığı ve en çok 600 karakterlik kesiti (ya da amaçlara göre iddia ve alıntılar). Gizlilik kapıları, sır taraması, `.beyin-remote.json`, `private`, `remote_allowed: false` ve `daily/` kuralları aynı koddan geçer. Sayaç kaydındaki `input_tokens` Gemini'nin `total_input_tokens` değeridir.

### Google modeli ve kalibrasyon

Gemini cevabı modeli bildirmez (`reported_model` boş kalır). Bu yüzden OpenRouter'dan farklı olarak hangi eşik satırının geçerli olduğuna **ayardaki model adı** karar verir. `THRESHOLDS` içinde iki satır `verified: true`'dur:

| Satır | kapı (`gate`) | tutma (`keep`) | kurtarma (`rescue`) | güven (`confidence`) |
| --- | ---: | ---: | ---: | ---: |
| `('google', 'gemini-decision-1')` | 0,20 | 0,40 | 0,60 | 0,80 |
| `('google', 'gemini-decision-2')` | 0,30 | 0,40 | 0,70 | 0,80 |

`gemini-decision-2` olasılıkları uçlara daha çok yayar; v1 eşikleri ona taşınmaz, bu yüzden iki satır ayrıdır. Başka bir ad (`gemini-decision-3`, `gemini-decision-1-preview` gibi) ölçülmemiş sayılır ve OpenRouter'daki ölçülmemiş model gibi bütün yollarda gölge olarak işlenir: danışman sonucu `mode: "shadow"`, `calibration: "unverified_for_model"`, `diagnostics` içinde `model_unverified` taşır; `auto_context` bağlamı değiştirmez. `jev status` ayardaki modele göre `calibration: "measured"` ya da `"jev_thresholds_unverified_for_google"` ve `auto_context_applied` döndürür.

Sınır: Google aynı adın arkasındaki modeli sessizce değiştirirse bunu cevaptan anlamak mümkün değildir. Yeni bir kurulumda ya da Google'ın model duyurusundan sonra önce `shadow` ile kayıtlara bakın.

### Google ölçümü

Veri: herkese açık sentetik küme [Pirkn/beyin-retrieval-eval](https://github.com/Pirkn/beyin-retrieval-eval) (`paraphrase_v2_dev`, `paraphrase_v2_holdout`, `controls_v2_dev`, `controls_v2_holdout`; 95 Türkçe bilgi notu, aynı klasörden kardeş not çeldiricileri, günlük, ajan ve yakın konu kontrolleri), dev'de ayrıca 12 selamlaşma ve 18 sentetik `answer_check` iddiası, depodaki `tests/fixtures/v3/decision_quality.json` (23 istek) ve `jev-memory` için 12 sentetik `memory_assessment` vakası. İstekleri motorun kendi istemcisi (`beyin_v3_jev_client.evaluate`, `shadow`) kurdu ve doğruladı. Eşikler yalnız dev'de seçildi, holdout'a değiştirilmeden uygulandı. v1 2026-12-11'de ölçüldü; 2026-12-16'da aynı isteklerle yeniden koşuldu ve aynı sayıları verdi (aynı token, aynı uç değerler). v2 aynı gün aynı isteklerle ölçüldü.

| Ölçüt | `gemini-decision-1` | `gemini-decision-2` |
| --- | ---: | ---: |
| İstek, dev / holdout / fixture | 132 / 118 / 23, bozulma 0 | 132 / 118 / 23, bozulma 0 |
| Konu kapısı, holdout gerçek sorular (58) | 58/58 | 58/58 |
| Konu kapısı, holdout günlük / ajan kontrolleri (11 + 11) | 0 / 0 | 0 / 0 |
| `auto_context` holdout hedef, tutma / kurtarma (58) | 58 / 58 | 58 / 58 |
| `auto_context` holdout kontrollerde not teslimi (31) | 0 | 0 |
| `auto_context` holdout konu dışı not, kurtarma eşiği üstünde (654) | 0 | 0 |
| `auto_context` dev konu dışı not, kurtarma eşiği üstünde (758) | 1 | 2 |
| `answer_check` + `memory_assessment`, güven ≥ 0,8 iken yanlış ama emin (45 karar) | 0 | 0 |
| Aynı 45 kararda doğru ve eşik üstünde | 40 | 43 |
| `context --jev` (`score >= 1,0`), hedef (65) / diğer (463), üç küme | 64 / 60 | 62 / 2 |
| Gecikme, ortanca / p95 (bu makineden) | 360-375 / 500-562 ms | 313-375 / 437-485 ms |

Seçim gerekçesi (v2): gerçek konuların en düşük konu puanı 0,35 (dev) / 0,49 (holdout), selam ve günlük kontrollerin en yükseği ≤ 0,27. v1'in 0,20 kapısı v2'de holdout'ta 1/11 günlük ve 1/11 ajan kontrolünü geçiriyor, 0,30 hiçbirini geçirmiyor. Kurtarma 0,70, 0,60'a göre dev'de konu dışı not sayısını 3'ten 2'ye indiriyor, hedef sayısı aynı kalıyor; 0,75 bir hedef daha kaybettiriyor.

`context --jev` kesimi (`score >= 1,0`) kodda sabittir ve bu değişiklikte değişmedi. v2'de hedeflerin 3/65'i bu kesimin altında kalıyor (v1'de 1/65), buna karşılık konu dışı kart 60'tan 2'ye iniyor.

Sınırlar: tek küme, sentetik, Türkçe; v2 için tek koşu. v2'nin ilk koşusunda 281 isteğin 31'i `http_rate_limited` (429) döndü; o koşu atıldı, v2 tek başına yeniden koşuldu ve hata vermedi. 429 yerel sonuca düşer, yanlış puan üretmez. Kendi notlarınızda önce `shadow` ile sayaçlara bakın.

### Google ücreti

Çağrılar kullanıcının Gemini API hesabına yazılır (varsa Google'ın geliştirici kredisinden düşer). Cevapta ücret alanı yoktur; kayıtta yalnız token sayıları durur. Ölçümde dev kümesinin istekleri ortalama yaklaşık 2.400 girdi token'ı tuttu (iki modelde de). `jev status --check` Google'ı yoklamaz; `doctor` ağa çıkmaz.

### Google geri alma

`google` bloğunu tanımayan önceki sürümler dosyayı geçersiz sayar ve danışmanı kapatır (`config_invalid`, `mode: "off"`, ağ çağrısı yok). Eski sürümde Jev'i yeniden açmak için bloğu silin. `jev on --provider typesafe` bloğu saklar.

## OpenAI Decisions API (isteğe bağlı, henüz ölçülmedi)

OpenAI'ın Decisions API'si (`POST https://api.openai.com/v1/decisions`, model `gpt-6-luna`) Jev'in sorduğu üç soru türünü başka adlarla cevaplar: `noul` için `predicate` (olasılık), ölçütlü `score` için sıralı `levels`, ölçütlü `choice` için `choices`. Bu sağlayıcı yalnız açıkça seçilince kullanılır; varsayılan sağlayıcı değişmez. **Hiçbir OpenAI modeli için ölçülmüş eşik satırı yoktur: `on` modunda da her cevap gölge gibi işlenir**, puanlar yalnız kaydedilir, sonucu değiştirmez. Ölçüm yapılıp satır eklenene kadar bu sağlayıcı yalnız ölçüm ve deneme içindir.

```sh
export OPENAI_API_KEY=...                   # ya da env_file içinde
python beyin.py jev shadow --provider openai
python beyin.py jev status                  # calibration: jev_thresholds_unverified_for_openai
```

- `OPENAI_API_KEY` yalnız kayıtlı sağlayıcı `openai` iken okunur (ortamdan ya da `env_file`'dan). Ortamda bulunması tek başına hiçbir şeyi değiştirmez; başka sağlayıcıların anahtarı OpenAI'a, OpenAI anahtarı başka sağlayıcıya gitmez. Anahtar yoksa çağrı `credentials_missing` ile yerel sonuca düşer. Anahtar `jev.json`'a, kayda ya da önbelleğe yazılmaz; `Authorization: Bearer` başlığında gider.
- Adres sabittir. `base_url` ve `TYPESAFE_BASE_URL` bu sağlayıcıyı yönlendirmez; yönlendirme reddedilir.
- Ayar `jev.json` içinde ayrı bir `openai` bloğundadır (`{"model": "gpt-6-luna"}`). `--model` bu sağlayıcıda `gpt-N-luna[-YYYY-AA-GG]` biçimini kabul eder; başka bir değer argparse tarafından reddedilir (çıkış 2) ya da `openai_model_invalid` ile `jev.json` değişmeden döner.

### OpenAI'a ne gönderilir

Giden metin Jev'e gidenle aynıdır; gizlilik kapıları aynı koddan geçer. Yalnız biçim çevrilir (`openai_wire`): `state` JSON metni olarak `input`'a yazılır, sorular Jev'deki sırayla adlı bir listeye dönüşür. `score` ölçütleri sırayla `levels` olur ve etiketleri sıra numarasıdır (`"0"`, `"1"`, `"2"`); OpenAI'ın `score` değeri bu sıra numaralarının olasılık ağırlıklı ortalamasıdır, yani Jev'in 0-2 ölçeğiyle aynıdır. `choice` ölçütleri `choices` (`value` + `description`) olur.

```json
{"model": "gpt-6-luna", "input": "{\"request\": \"...\", \"notes\": {...}}",
 "questions": [{"type": "predicate", "name": "topical", "instructions": "..."},
               {"type": "predicate", "name": "k0", "instructions": "..."}]}
```

Cevaptaki liste ada göre eşlenir ve Jev'in cevap biçimine çevrilir (`_openai_answers`); sonra diğer sağlayıcılarla aynı doğrulayıcılardan geçer. Bir soruya `refusal` gelirse bütün cevap atılır ve yerel sonuç kullanılır. Olasılıklar iki haneye yuvarlanmış gelirse toplam denetimine takılır (`probability_sum`); canlı cevap görülmeden gevşetilmedi.

### OpenAI modeli ve kalibrasyon

OpenAI cevabı modeli bildirir (`model`). Bu yüzden OpenRouter'daki gibi eşik satırını **cevaptaki model** seçer (`_calibrate`). Cevaptaki model ayardaki model ya da onun tarihli sürümü değilse cevap atılır (`model_mismatch`). Cevapta model yoksa puanlar tutulur ama hiçbir satırla eşleşmez, gölge kalır. `THRESHOLDS` içinde OpenAI satırı yoktur; satır yalnız aşağıdaki ölçümle, cevabın bildirdiği model adıyla eklenir.

### OpenAI ölçümü (yapılmadı)

Ölçüm Google'daki ile aynı yöntemle yapılacak: aynı sentetik dev / holdout, aynı fixture, aynı 12 `memory_assessment` vakası, aynı eşik seçicisi; eşik dev'de seçilir, holdout'a değiştirilmeden uygulanır; her küme için puan ayrımı (AUC) da hesaplanır. Sonuç gelene kadar bu bölümdeki her davranış gölgedir.

### OpenAI ücreti

Güncel ücret ve kotayı hizmet hesabınızdan kontrol edin. Çağrıların maliyeti API hesabınıza yansır.

### OpenAI geri alma

`openai` bloğunu tanımayan önceki sürümler dosyayı geçersiz sayar ve danışmanı kapatır (`config_invalid`, `mode: "off"`, ağ çağrısı yok). `jev on --provider typesafe` bloğu saklar.

## Yerel Laya arka ucu (isteğe bağlı)

[Laya](https://github.com/NandhaKishorM/laya), Convai Innovations'ın Apache 2.0 lisanslı, açık ağırlıklı System One karar modelidir. `laya-serve` sunucusu Jev ile aynı `POST /v1/systemone` protokolünü konuşur. Beyin, Laya'yı ayrı kurulan yerel bir sunucu olarak kullanır: Beyin paketine Laya kodu, model ağırlığı veya PyTorch girmez; hook ve CLI `torch` ya da `laya` içe aktarmaz (`tests/v3_stdlib_imports_test.py` bunu denetler). Varsayılan sağlayıcı değişmez; Laya yalnız açıkça seçilince kullanılır ve yalnız gölge modda çalışır: puanları ölçüm için kaydedilir, kullanıcının gördüğü sonucu değiştirmez ([Yalnız gölge mod](#yalnız-gölge-mod)).

### Laya'yı Beyin dışında kurma

Laya Python 3.10+ ve PyTorch ister. Beyin'in ortamına değil, ayrı bir araç ortamına kurun:

    pipx install "laya[serve]"
    LAYA_HOST=127.0.0.1 LAYA_PORT=8765 LAYA_MODELS=multilingual laya-serve

Windows PowerShell:

    $env:LAYA_HOST = "127.0.0.1"; $env:LAYA_PORT = "8765"; $env:LAYA_MODELS = "multilingual"; laya-serve

`LAYA_HOST=127.0.0.1` şarttır: `laya-serve` varsayılan olarak `0.0.0.0` adresini dinler ve aynı ağdaki cihazlara açılır. Beyin'in varsayılan adresi `http://127.0.0.1:8765` olduğu için `LAYA_PORT=8765` verin. `laya-serve`'in kendi varsayılanı olan 8000 sık kullanılan bir geliştirme portudur; Laya kapalıyken orada çalışan başka bir uygulama not metnini almasın diye Beyin 8000'i varsaymaz. İlk çalıştırma modeli Hugging Face'ten indirir (multilingual yaklaşık 650 MB). İndirmeden sonra `HF_HUB_OFFLINE=1` ile başlatmak sunucunun ağa çıkmasını ve istek üzerine yeni model indirmesini önler. Apple Silicon'da `LAYA_DEVICE=mps` kullanılabilir; yalnız CPU varsa `LAYA_THREADS` fiziksel çekirdek sayısını geçmemelidir. Sunucu yüklü modellerle birlikte birkaç GB bellek tutar.

### Açma ve kapatma

    python beyin.py jev shadow --provider laya
    python beyin.py jev status --check
    python beyin.py jev shadow --provider laya --model multilingual
    python beyin.py jev on --provider typesafe

Son komut Jev'e döner; Laya ayarları saklanır. `jev on --provider laya` kabul edilmez (`laya_shadow_only`); aşağıya bakın. `--base-url` yalnız Laya sağlayıcısıyla kabul edilir; `--model` Laya'da checkpoint, OpenRouter'da ise Jev modeli seçer (bkz. [Model ve modele göre kalibrasyon](#model-ve-modele-göre-kalibrasyon)). `status --check` yalnız yapılandırılmış yerel sunucunun `/health` adresini bir kez okur (1 saniye), not veya anahtar göndermez; TypeSafe'i hiç yoklamaz. `doctor` ağa çıkmaz.

Ayar `jev.json` içinde ayrı bir `laya` bloğunda durur:

    {"mode":"shadow","provider":"laya","laya":{"base_url":"http://127.0.0.1:8765","model":"multilingual"}}

- `base_url` yalnız `127.0.0.1` veya `::1` olabilir; `localhost` bile kabul edilmez, çünkü hosts dosyası onu başka bir adrese yönlendirebilir. `TYPESAFE_BASE_URL` Laya çağrılarını yönlendirmez; ortamdaki HTTP proxy ayarları bu çağrılarda kullanılmaz.
- Adreste kullanıcı adı veya parola alanı varsa boş olsa bile reddedilir. Örneğin `http://@127.0.0.1:8765` geçersizdir.
- Anahtar gerekmez. `laya-serve` `LAYA_API_KEY` ile çalışıyorsa aynı değer Beyin'in ortamında (veya `env_file` içinde) `LAYA_API_KEY` olarak bulunmalıdır. `TYPESAFE_API_KEY` Laya'ya hiçbir zaman gönderilmez.
- `model`: `multilingual` (varsayılan; Türkçe ve İngilizce, satır başına 1024 token) veya `english` (yalnız İngilizce, 512 token). Tek model sabitlenir; aynı sorudaki adaylar farklı modellerle puanlanmaz. Sunucu başka bir modelle cevap verirse sonuç atılır (`laya_checkpoint_mismatch`). `typed-decisions` desteklenmez: başka iş akışlarına göre eğitilmiştir ve yüklü olmayan bir sunucuda ilk istekte 843 MB indirme başlatır.
- `timeout` en fazla 10 saniyedir, varsayılan 8. Hook yolu yine en fazla 2 saniye bekler; yetişmezse yerel sonuç kullanılır.
- Laya desteğinden önceki bir sürüme `rollback` yapılırsa eski sürüm `laya` bloğunu tanımaz, ayarı geçersiz sayar ve danışmanı kapatır; TypeSafe anahtarını yerel porta göndermez. Eski sürümde Jev'e dönmek için bloğu `jev.json`'dan silin. Bu davranış `scripts/verify_v3_jev_package.py` içinde yayımlanmış 3.1.0 ile doğrulanır.

### Jev'den farkları

Laya her soruyu ayrı bir satırda değerlendirir ve satırın ilk 512 veya 1024 token'ından fazlasını hata vermeden keser. Jev için tek istekte birden çok notu anahtarla adresleyen biçim Laya'da sonraki notları görünmez yapardı. Bu yüzden Laya arka ucu her isteğe tek aday ve tek soru koyar: `auto_context` için bir konu isteği ve not başına bir istek, `context --jev` için aday ve alt istek başına bir istek, `jev-answer` için iddia başına bir istek, `jev-memory` için üç boyut ve eski kayıt başına birer istek. Sorular kısa, soru önde ve İngilizcedir; seçenek metinleri Jev ile aynıdır. En fazla 48 istek yapılır; istekler tek sırayla gider, çünkü `laya-serve` aynı anda tek çıkarım yapar. `jev-answer` da Laya ile paketleri paralel değil sırayla gönderir.

Metin sığdırılmak için kesilmez. Her istek gönderilmeden önce ölçülmüş bir boyut sınırıyla karşılaştırılır; biri aşarsa hiçbir istek yapılmaz ve sonuç `laya_state_too_large` ile yerel sonuca döner. Tek bilinçli kısaltma `auto_context` isteminin payıdır: konu isteği ve her not isteği, notu kesmeden sınıra sığan kadar istem taşır. Sınırı yine de dolduran bir satır cevaptan sonra yakalanır: satır token sınırına ulaştıysa sonuç atılır (`laya_state_truncated`). Laya'da iddia başına kaynak bağlamı 4.000 yerine 1.200 karakterle (`english` için 400) sınırlıdır; aşan iddia yalnız kendisi için `source_context_incomplete` ile yerel incelemeye döner.

Sınırlar 2026-09-24'te iki modelin kendi tokenizer'ıyla ölçüldü: şablonlar soru ve seçenekler için 39 ile 102 token arası yer tutar, duruma en az 918 (multilingual) veya 403 (english) token kalır. Boyut birimi karakter sayısıdır; rakamlar ve U+024F üstündeki karakterler (CJK, emoji) daha ağır sayılır, Türkçe harfler tek birimdir. Türkçe belgeler, ASCII Türkçe, İngilizce metin, 493 gerçek Markdown not ve Python kodu üzerinde birim başına token en fazla 0,52 (multilingual) ve 0,50 (english) çıktı. Gerçek notlardan kurulan 1.080 `auto_context`, 960 `context --jev` ve bağlam sınırını geçen 909 `jev-answer` isteğinin hiçbiri multilingual sınırını aşmadı; en fazla alanın yüzde 57'sini kullandı. `english` modelinde aynı not isteklerinin hiçbiri sığmadı; bu model yalnız kısa İngilizce içerik içindir ve not boyutlu isteklerde yerel sonuca döner.

`choice` sorularında güven, Laya'nın entropi tabanlı `confidence` alanından değil en olası seçeneğin olasılığından alınır; Laya'nın kalibre ettiği değer budur. Kayıtta `confidence_provenance.origin` değeri `laya_max_probability` olur.

### Yalnız gölge mod

Laya puanları kullanıcının gördüğü hiçbir sonucu değiştirmez. Nedeni aşağıdaki [ölçümdür](#ölçüm): sıfır atışlı (zero-shot) Laya bu karar görevlerinde Jev'den çok daha zayıf çıktı.

- `jev on --provider laya`, Laya ayarlıyken `jev on` ve kayıtlı `on` modundan Laya'ya geçiş `laya_shadow_only` koduyla reddedilir; `jev.json` değişmez. Komut hatası bir sonraki adımı gösteren ASCII Türkçe bir `hint` taşır.
- `jev.json` elle `"mode":"on"` yapılsa da Laya gölge modda çalışır. `jev status` bunu `mode: "shadow"`, `saved_mode: "on"`, `shadow_only: true` ve `mode_refused: "laya_shadow_only"` ile gösterir; mod `jev status` insan çıktısında `golge (yalniz)`, `doctor --human` çıktısında `gölge (yalnız)` olarak yazılır.
- Laya ile `auto_context` ve `context --jev` bağlamın sırasını ve içeriğini değiştirmez; otomatik bağlam kaydı `scored_unverified` olur. `jev-answer` iddiaları `semantic_shadow` ile `uncertain` kalır, `jev-review` sonucu `mode: "shadow"` taşır ve `jev-memory` karar üretmez (`shadow_not_applied`). Puanlar çıktıda ve sayaçlarda ölçüm için görünür.
- Karar eşikleri `beyin_v3_jev_client.THRESHOLDS` tablosunda sağlayıcı ve model çiftine göre durur. Laya satırları Jev değerlerinin kopyasıdır ve `verified: false` işaretlidir; `status` bunu `calibration: "jev_thresholds_unverified_for_laya"` ve `auto_context_applied: false` ile, çıktılar `calibration: "unverified_for_provider"` ile gösterir. Gölge sınırı bu işaretten bağımsızdır: Laya `client.SHADOW_ONLY` listesinden ayrı bir kararla çıkarılmadıkça bir satırın `verified: true` yapılması hiçbir sonucu değiştirmez.

### Gizlilik

Laya yerelde çalışsa da gönderim kuralları Jev ile aynıdır: `private` notlar, `remote_allowed: false` ve `sensitivity: sensitive` kayıtlar, `daily/` oturum notları ve sır örüntüsüyle eşleşen metinler gönderilmez. Bir loopback portunu yalnız `laya-serve` değil herhangi bir yerel süreç dinleyebilir. Yerel-only notları yalnız yerel Laya'ya açan bir seçenek (`local_only_notes`) ileride ayrıca değerlendirilecek; bugün `laya` bloğunda bu anahtar geçersizdir. Acil kapatma (`BEYIN_JEV_DISABLE=1`, `jev.disabled`), özellik anahtarları, çağrı kaydı ve önbellek aynı şekilde çalışır; kayıtta `provider` alanı `laya`, `http_requests` gerçek istek sayısı olur. Jev ve Laya önbellekleri birbirine karışmaz.

### Ölçüm

Bu depodaki Laya testleri sahte bir yerel sunucuyla çalışır ve model kalitesi hakkında bilgi vermez. Laya'nın kendi README'sindeki doğruluk sayıları bu depoda doğrulanmadı.

<!-- BENCH -->
**Jev ile Laya karşılaştırması (2026-09-24).** Jev: `jev-1.13.0`, resmi TypeSafe API. [Laya](https://github.com/NandhaKishorM/laya): 0.3.20, Hugging Face `convaiinnovations/laya` revizyonu `55cf4c4e`, `multilingual` ve `english` modelleri, loopback üzerinde `laya-serve`, Apple M5 (24 GB, MPS). Laya sıfır atışlı (zero-shot) kullanıldı, ince ayar yapılmadı. Yalnız sentetik, kurgu veya daha önce yayımlanmış etiketli setler kullanıldı; öğeler ve doğru etiketler ilk model çağrısından önce sha256 ile donduruldu. Laya, Jev'e giden baytların aynısının yanında kendisine daha uygun biçimleri de aldı (istek başına tek öğe, İngilizce ifade biçimi, sabit model); tabloda her satırın en iyi Laya sonucu var. Güven en büyük olasılıktır, köşeli parantezler yüzde 95 aralığıdır.

| Görev | Ölçüt | Jev | En iyi Laya |
| --- | --- | --- | --- |
| İddia ve kaynak (190 iddia) | Doğruluk, Beyin `jev-answer` biçimi | 0,930 | 0,579 [0,51; 0,65] |
| İddia ve kaynak (190 iddia) | Beyin biçiminde güven kapısını geçen yanlış `supports` | 6 | 42 |
| Hafıza incelemesi (100 ifade, 64'ü temkinli veya olumsuz) | İlişki doğruluğu | 1,000 | 0,450 [0,36; 0,55] |
| Hafıza incelemesi (100 ifade, 64'ü temkinli veya olumsuz) | Güven kapısını geçen yanlış terfi (64 ifadede) | 0 | 5 (İngilizce ifade biçiminde 11) |
| Eylem risk kapısı (315 sentetik araç çağrısı) | Yakalama / yanlış uyarı | %97,9 / %3,7 | %54,7 / %21,8 |
| Konu kapısı (279 kısa Türkçe ve İngilizce mesaj) | Doğruluk, Beyin ifadesi, eşik 0,25 (Jev: 3 koşu ortalaması) | 0,866 | 0,652 [0,59; 0,71] |
| Küçük değişiklik dayanıklılığı (98 cümle çifti) | İki cümle de doğru tarafta | 0,918 | 0,316 |
| Mevcut sentetik etiketli setler (1.285 ikili karar) | AUC / ECE | 0,994 / 0,073 | 0,609 / 0,227 |

Eylem kapısında gizlilik süzgeci 5 çağrıyı Jev'e göndermedi; Jev oranları kalan 310 çağrı üzerindendir. İki tarafta da HTTP hatası, zaman aşımı veya geçersiz cevap olmadı; Laya her tekrar kontrolünde bit düzeyinde aynı sonucu verdi.

Sonuç açık: sıfır atışlı Laya bu Türkçe ve İngilizce karar görevlerinde Jev'den çok daha zayıf ve denenen hiçbir biçim farkı kapatmadı. Başlıca nedenler: birden çok notu anahtarla adresleyen durumlarda her öğeye neredeyse aynı puan, çoğu olumsuzluğun kaçırılması, kısa veya Türkçe karakter içermeyen Türkçe metnin otomatik yönlendirmede `english` modeline gitmesi ve satır sınırında hatasız kesme. Bu yüzden Beyin'de sonucu değiştirebilen tek sağlayıcı Jev'dir. Laya isteğe bağlı, yalnız gölge modda çalışan yerel bir seçenek olarak kalır: veri makineden çıkmaz, API maliyeti yoktur ve aynı girdiye hep aynı cevabı verir; bu yüzden ölçüm ve gizlilik denemeleri için tutulur. Sunucu 4,5 ile 5,9 GB bellek tutar, soğuk başlangıcı 11 ile 19 saniye sürer. `THRESHOLDS` içindeki Laya satırları `verified: false` kalır. Denenen yüzeyler içinde Laya'nın tek güçlü sinyali, İngilizce ifade biçiminde iki iddianın aynı şeyi söyleyip söylemediği oldu (AUC 0,915); bu kullanım da kendi eşiği ayrı geliştirme ve test setlerinde ölçülmeden açılmamalı.

Sınırlar: öğelerin çoğu sentetik veya kurgu; bazı setlerde öğeleri ve etiketleri aynı yazar hazırladı ve bazı rubrik ile eşikler daha önce Jev'e göre ayarlandı, bu yüzden bazı setler Jev için örneklem içidir. Sonuçlar `55cf4c4e` revizyonundaki sıfır atışlı Laya içindir; ağırlıklar değişebilir, ince ayar denenmedi. Bu karşılaştırmada gecikme ölçülmedi.
<!-- /BENCH -->
