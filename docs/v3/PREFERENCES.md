# Otomatik kontrol ve bağlam tercihleri

Beyin'in ne sıklıkta kontrol yapacağını, ajana ne kadar not vereceğini ve hangi klasörleri arayacağını buradan ayarlarsın. Hiçbirini değiştirmek zorunda değilsin.

Tek bir mesaja kendiliğinden not eklenmesin istiyorsan o mesaja “notlarımı kullanma” yaz. Elle arama ve kayıt ayarları değişmez, sohbete daha önce gelen notlar da kalır.

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py preferences --human` | Ayarları gösterir, hiçbir şeyi değiştirmez |
| `python3 beyin.py preferences --help` | Bütün seçenekleri gösterir |

Komutları kasa klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz. Ajandan da isteyebilirsin; aynı komutları `beyin` skill'i kullanır.

| Ne istiyorum | Komut (`python3 beyin.py preferences ...`) |
|---|---|
| Daha az kontrol ve bağlam ya da hiçbiri | [`--profile economical`, `--profile manual`](#profiller-kontrol-aralığı-ve-bağlam) |
| Oturum başında hafızadan daha çoğu gelsin | [`--companion-context-chars 9500`](#oturum-başı-hafıza-bağlamı) |
| `Last-Session.md`, `Threads.md` sınırını değiştirmek | [`--last-session-chars`, `--threads-chars`](#hafıza-dosyası-sınırları) |
| Aynı notlar her mesajda tekrarlanmasın | [`--context-dedupe on`](#oturum-içi-bağlam-tekrarını-önleme) |
| Aramada daha çok not metni ya da yalnız liste | [`--context-share balanced`](#aramada-bütçe-paylaşımı-ve-aday-listesi) |
| Anahtar ve parolalar maskelensin | [`--secret-filter on`](#opt-in-sır-süzgeci) |
| Bir klasör aramaya hiç girmesin | [`--index-exclude-dir AD`](#indeks-dışı-klasörler) |
| Günlük receipt sayfalarını taşımak ya da kapatmak | [`--daily-layout flat`, `--daily-layout off`](#günlük-receipt-düzeni) |
| Bir skill'i, istemci dosyasını ya da kişi şablonunu istemiyorum | [`--exclude-component AD`](#bileşen-ve-skill-hariç-tutma-susturma), [`--person-template off`](#kişi-notu-şablonu) |
| Başka oturum açıksa haber ver | [`--parallel-sessions on`](#paralel-oturum-bildirimi) |
| Bağlam dolarken devir kartını hatırlat | [`--context-fill on`](#bağlam-doluluğu-hatırlatması) |
| Kasa dışındaki projede o projenin işleri gelsin | [`--project-context on`](#projeyi-tanıyan-oturum-başı) |
| Uzun not, sessiz klasör, dolu gelen kutusu uyarısı | [Hijyen sinyalleri](#hijyen-sinyalleri) |
| İstemciler kapalıyken de denetlensin | [Zamanlanmış sağlık denetimi](#zamanlanmış-sağlık-denetimi-ve-bildirim) |
| Receipt hatırlatması gelmesin | [Stop'ta receipt hatırlatması](#stopta-receipt-hatırlatması) |
| Sürüm bildirimi, not dili, oturum hedefi, Hermes kanalları | [Öbür ayarlar](#öbür-ayarlar) |

## Profiller, kontrol aralığı ve bağlam

```bash
python3 beyin.py preferences --profile economical
python3 beyin.py preferences --interval-minutes 30
```

| Ayar | Seçenek | Normal (varsayılan) | Ekonomik | Manuel |
|---|---|---|---|---|
| Otomatik kontrol | `--auto-sync on\|off` | açık | açık | kapalı |
| İki kontrol arası en az dakika | `--interval-minutes` 0-1440 | 0 (her olay) | 15 | 15 |
| Otomatik bağlam | `--context-mode turn\|session\|off` | `turn`: her mesajda | `session`: yalnız oturum başında | `off` |
| Bağlam üst sınırı, karakter | `--context-chars` 1000-12000 | 5000 | 2000 | 2000 |

- Profil seçmek bu dört ayarı sıfırlar, sır süzgecine ve öbür ayarlara dokunmaz. Tek ayarı değiştirmek ötekileri korur; aralığı değiştirmek kapalı kontrolü açmaz.
- Aralık bir zamanlayıcı değildir: kontrol yalnız istemci bir olay gönderince çalışır. Yeni oturum her zaman taze kontrol yapar. Son kontrol hata verdiyse aralık beklenmez.
- Aralık yüzünden kontrol atlanırsa notlar son indeksten gelir ve başına bunu söyleyen kısa bir uyarı eklenir. Kontrol zamanı kaydedilemezse (dosya kilitli, disk dolu) o turun kontrolü atlanır ve uyarı nedenini söyler.
- Karakter sınırı kancanın eklediği bağlamın tamamı içindir, token kotası değildir.
- Bağlam ve kontrol kapalıyken de not, görev, receipt ve `context` komutları çalışır.
- Bu kontroller model çağırmaz. Kendi kurduğun cron, LaunchAgent, Görev Zamanlayıcı ya da ücretli ajan otomasyonlarını bu ayarlar kapatmaz.

## Oturum başı hafıza bağlamı

```bash
python3 beyin.py preferences --companion-context-chars 9500
```

Oturum başında ve (`--context-mode turn` iken) "nerede kaldık" gibi sorularda `Core`, `Kurallar`, `Last-Session`, `Threads` ve `Journal` birlikte gelir. Bu ayar o açılışa 1.000 ile 24.000 arasında ayrı bir bütçe verir; `0` yeniden `--context-chars` değerini kullanır. Öbür mesajlar `--context-chars` ile sınırlı kalır.

- **Varsayılan.** Hiçbir boyut seçilmemişse Claude Code ve Codex'te 8.000, öbür istemcilerde 5.000 karakterdir.
- **8.000 ne zaman düşer.** Kasada `.beyin-preferences.json` oluşunca, yani profilleri ya da sır süzgecini ilk kez kaydedince açılış `--context-chars` değerine iner. Komut bunu söyler; `--companion-context-chars 8000` geri açar.
- **Claude Code ve Codex'te tavan 9.500.** Claude Code 10.000 karakteri, Codex 10.000 baytı aşan kanca bağlamını dosyaya taşıyıp modele yalnız önizleme gösterir. Bu yüzden bu iki istemcide açılış ve mesaj bağlamı 9.500 karakteri geçmez, daha büyük değer yazsan da. Codex'te Türkçe harf 2 bayt tuttuğu için metin gerekirse biraz daha kısalır. Öbür istemcilerde böyle bir sınır ölçülmedi.
- **Sığmazsa.** Dosyalar kırpılır ve okunacak kaynak yazılır. Kırpılan bir dosya varken ilgisiz not eklenmez; hepsi sığarsa en çok 1.500 karakterlik güncel bir not eklenebilir.
- **Kuralların ne kadarı geliyor.** `doctor` bunu `companion_rules_opening` altında gösterir; kırpılma varsa `--human` tek satırla bildirir. Yaklaşık 50 karakterlik kurallarla bu 30 ile 60 kural arasıdır, öbür dosyaların boyutuna göre değişir.

**Codex'te kimlik için ek alan (isteğe bağlı).** `.codex/hooks.json` içinde Beyin'in `SessionStart` komutuna, `command` ile aynı düzeye `"additionalContextLimit": 4500` ekle. Sonra Codex CLI'da `/hooks` ile yeniden onayla; onaylanana kadar Codex komutu atlayabilir. `Core.md` (yoksa tek kimlik `Soul.md`) ek alana sığarsa normal bütçeden çıkar ve bütün gelir. 2501-4500 arası değer geçerlidir; ek alan en çok `min(6000, 4 × (limit − 2500))` bayttır ve açılış token'ını artırabilir. Yeniden kurulum ayarı korur, kaldırmak için alanı silip yeniden onayla. Ayrılan boyut `doctor` çıktısında `companion_opening.codex_identity.separate_block_bytes` alanındadır; `0` ek blok yok demektir.

**Claude Code'da çok skill kuruluysa.** Skill açıklamaları da açılışta yer tutar, Beyin'in ayarları onları küçültmez. Az kullandığın skill'i `/skills` menüsünde seçip Boşluk tuşuyla `name-only` yap, Esc ile kaydet: yalnız adı listelenir ([Claude Code belgesi](https://code.claude.com/docs/en/skills#override-skill-visibility-from-settings)). Model böyle bir skill'i kendiliğinden daha az seçebilir.

## Hafıza dosyası sınırları

```bash
python3 beyin.py preferences --last-session-chars 4000 --threads-chars 12000
```

Varsayılan `Last-Session.md` için 3.000, `Threads.md` için 8.000 karakterdir. 1.000 ile 200.000 arasını kabul eder; `0` sınırı kapatır. Sınır metni silmez: aşılınca oturum başı ve `doctor` uyarır, `companion-compact` eskileri kayıpsız arşivler ([boyut sınırı ve arşivleme](COMPANION-PARITY.md#boyut-sınırı-ve-arşivleme-96)).

`Last-Session.md` arşivlemesi sınırın %70'ini hedefler (4.000 sınırında 2.800). Kart bölünmez; en yeni kart ve korunan oturumlar yüzünden sonuç bunun üstünde kalabilir. `Threads.md` kendi sınırına inince durur; `## Beklemede` bölümü sayılmaz ve taşınmaz ([ayrıntı](COMPANION-PARITY.md#bekleyen-konular-1284)).

<a id="oturum-içi-bağlam-tekrarını-önleme---context-dedupe"></a>

## Oturum içi bağlam tekrarını önleme

```bash
python3 beyin.py preferences --context-dedupe on
```

Varsayılan kapalıdır; Claude Code ve Codex'te yalnız son receipt, `off` seçilmedikçe, oturumda bir kez gelir. Açıkken bir oturumda verilmiş not parçası, son receipt dahil, yeniden verilmez; boşalan yer yeni kayıtlara kalır. Yeni bir şey yoksa bağlam eklenmez. "Nerede kalmıştık?" sorusuna gelen devir kartı ve konular her seferinde yeniden gelir.

- Not ya da receipt değişirse yeniden gelir. Uzun notun henüz verilmemiş bölümü yeni sayılır.
- Bağlam sıkıştırılınca ve oturum bitince defter sıfırlanır. Antigravity'de sıkıştırma, kayıttaki yeni `CHECKPOINT` adımından anlaşılır. Hermes ve Kiro sıkıştırmayı bildirmez; orada yalnız aynı parça tekrar sayılır.
- OpenCode'da ayar bir şey değiştirmez: eklentisi modele yalnız açılışı ve son mesajın bağlamını gönderir, önceki mesajda gelen not sonraki istekte yoktur.
- Defter runtime klasöründe `session-delivery/` altındadır. Oturum kimliği ve metin yerine özetleri (hash) tutulur, 24 saatten eskiler silinir.
- `BEYIN_V3_CONTEXT_DEDUPE=1` ortam değişkeni aynı özelliği dosyaya yazmadan açar.

<a id="açık-aramada-bütçe-paylaşımı---context-share-ve-aday-listesi---list"></a>

## Aramada bütçe paylaşımı ve aday listesi

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py context "konu" --share balanced` | Yalnız bu aramada |
| `python3 beyin.py preferences --context-share balanced` | Bu makinede varsayılan |
| `python3 beyin.py context "konu" --list --limit 30` | Yalnız aday listesi |

- `top` (varsayılan) bütçenin büyük payını ilk kayda verir. `balanced` kayıtlar arasında eşit paylaştırır; doğru not sık sık 2-5. sıradaysa işe yarar. İlk kaydın puanı ikincinin en az bir buçuk katıysa ya da kırpılan kayda 1.000 karakterden az düşecekse yine `top` gibi davranır.
- Ayar yalnız `context` komutunu etkiler, kanca bağlamını değiştirmez. Komuttaki `--share` ayardan önce gelir; `--jev` ve `--list` ile birlikte verilemez.
- `--list` her aday için kaynak, başlık, puan, varsa notun tarihi (`updated_at`) ve en çok 150 karakterlik parça verir. Varsayılan 20 adaydır, sığmayanların sayısı `omitted_count` alanındadır. Gizlilik ve kapsam kuralları normal aramayla aynıdır. Seçtiğin notu `note-read` ile aç.

<a id="tur-başı-bağlam-pasaj-düzeyinde-strict-arama"></a>
## Mesaj yazınca ne zaman not gelir?

`--context-mode turn` iken mesajla çok iyi eşleşen en çok üç not gelir: kısa not bütün, uzun notun eşleşen bölümü çevresiyle. Ayarlanacak bir şey yoktur; eşik ve klasörler için [`retrieval.json`](#retrievaljson).

**Ne zaman not gelmez:**

- Mesaj yalnız selam, onay ya da tek kelimelik komutsa (`merhaba`, `tamam, devam`, `kaydet`) ya da soru kalıbıysa (`ne var`).
- Arama yeterince emin değilse. Az notta geçen kelime çok, her konuşmada geçen kelime (`bugün`, `yaz`, `dosya`) az sayılır. Geçmişte konuşulan bir şeyi soran cümle (`neydi`, `kaça anlaşmıştık`) daha kolay, kod isteği ve uzun mesaj daha zor not getirir. `ADR-0007`, `D68`, `2026/481` gibi tam bir kod tek başına yeter; `utf-8`, `gpt-4` kod sayılmaz.
- Büyük bir kasada arama dizini ilk kez kurulurken.
- Not `receipts/` altındaysa ya da `daily/` altında ve tek başınaysa, özel, güvenilmeyen, eskimiş ya da başka notla değiştirilmişse.
- Arama 3,8 saniyede bitmezse ([süre sınırı ve dizin](RUNTIME.md#arama-dizini-ve-süre-sınırı)). Kanca eşitlemeyi en çok 1,5 saniye bekler; bitmezse eşitleme arkada sürer, son indeks kullanılır.

**Bilmen yararlı olanlar:**

- `Telegram hakkında ne var` sorusunda konu `Telegram` sayılır; dolgu sözcükleri aranmaz.
- Notu adıyla isteyebilirsin: `KVKK notunu göster`, `Web sitesi notumu aç`. Adı `İş` ya da `Su` olan notu da böyle iste, tek başına yazılan "iş" not getirmez. Aynı adda iki ya da üç not varsa birlikte gelir; dört ve fazlası, bir de birden çok notun taşıdığı `Kurallar` gibi genel bir ad not getirmez. Adayları `python3 beyin.py context "Kira" --list` gösterir.
- Kişiyi unvanıyla sorabilirsin: `Türkan Hanım kim`, `Necdet Bey'in numarası`. Unvanın ve sorulan şeyin notta geçmesi gerekmez.
- `kira ne kadar`, `nişan ne zaman` gibi sorular yalnız adında o kelime geçen notu getirir; `dolar ne kadar` dünyayla ilgilidir.
- Kısa bir istekteki tek ad da (`MQTT'yi kısaca açıklar mısın?`) yalnız bir notun başlığında geçiyorsa o notu getirir.
- Eski bir karar notu gelirken aynı soruya daha zayıf uyan ama daha yeni tarihli bir not varsa o da gelir; karar değişmiş olabilir. Tarih `updated_at` ya da `updated` alanından, yoksa dosya adının başından (`2026-05-03.md`), birinde o da yoksa iki dosyanın değişme gününden okunur.
- Yeni karar yalnız günlükteyse `daily/` altındaki en çok bir gün aynı kuralla gelir: hep başka bir notun arkasından, yalnız eşleşen satırlarıyla (yaklaşık 300 karakter). İstemiyorsan `retrieval.json` içindeki `strict_exclude` listesine `daily/` yaz.
- Yapıştırılan bağlantıda sayfa yolu ile `v` ve `id` değerleri aranır. Yanında en az iki konu kelimesi yazarsan soru metni öne geçer.
- `api.fxtwitter.com` gibi noktalı adlar eşleşen notu öne taşır, tek başına yeni aday getirmez.
- 1.500 karakteri ya da 120 kelimeyi aşan mesaj yapıştırılmış metin sayılır: en nadir 12 kelimeye bakılır ve bölüm bunlardan dördünü paylaşmalıdır.
- Bölümler yaklaşık 900 karakterdir. Başlık, takma ad ve `facts` da aranır; öbür üst bilgi alanları aranmaz.

Not gelmediyse içinde geçen bir sözcükle [kendin ara](RUNTIME.md#açık-arama). Yanlış ya da eksik not gelmeye devam ederse `python3 beyin.py doctor` çalıştır. Sorun bildirirken sürümleri ve uyarının ilk mesajda mı sonra mı çıktığını yaz; not, istem ve ham günlük paylaşma.

<a id="eşleşmeyen-terimler-ve-isteğe-bağlı-çekimserlik-909"></a>

### Eşleşmeyen terimler ve zayıf eşleşmeyi tutma

Mesaj bağlamındaki `unmatched_terms`, getirilen kayıtlarda geçmeyen en çok 8 soru kelimesidir. Kaydın metni, başlığı, `facts` değerleri, takma adları, projesi ve dosya adı sayılır. Bu bir kelime eşleşmesidir: eş anlamlı sözcük, kırpılmış paragraf ya da kesme işaretinden sonraki ek (`API'sinin` içindeki `sinin`) eksik görünebilir. Yer yoksa alan düşer, kayıtlar azalmaz.

Zayıf eşleşen kayıtlar hiç gelmesin istersen kancanın ortamına `BEYIN_V3_ABSTAIN_COVERAGE=0.6` ver (Claude Code'da `settings.json` içindeki `env`). Varsayılan kapalıdır.

- Değer 0'dan büyük, en çok 1 olmalıdır; başka değer kapalı sayılır. Soru kelimelerinin (payda en çok 4) bu oranı kayıtlarda geçmiyorsa kayıtlar yerine `"abstained": true` ve eksik kelimeler gelir.
- Oturum başı ve kısa devam mesajları etkilenmez.
- Bedeli yalnız sentetik 42 soruda ölçüldü: 0,6'da doğru not kaybı olmadı, 0,75'te kısa sorularda 39 doğru nottan 3'ü düştü. Kendi kasanda farklı olabilir; doğru not düşüyorsa değeri azalt. Kasada sık geçen kelimelerle sorulan yanıtsız soru yine eşikten geçebilir.

### `retrieval.json`

Runtime klasöründe elle yazılan, isteğe bağlı ve makineye özel dosyadır ([yeri](#ayarlar-nerede-durur)):

```json
{"strict_floor": 0.2, "strict_exclude": ["📦 900-Archive/", "Arsiv/Oturumlar/"], "strict_keep": ["projects/İstanbul Arşivi/Kurallar.md"]}
```

| Alan | Değer | Etkisi |
|---|---|---|
| `strict_floor` | 0-2, varsayılan 0,20 | Yükseltmek ilgisiz notu da doğru notu da azaltır. |
| `strict_exclude` | en çok 64 yol başlangıcı | Mesaj bağlamına girmez; `context` ile yine bulunur, indekste kalır. `receipts/` zaten dışarıdadır; `daily/` yazarsan günlük hiç gelmez. Oturum başını etkilemez. |
| `strict_keep` | en çok 64 dosya ya da klasör | `strict_exclude` ve Jev puan elemesinden korur. `receipts/` yine girmez; gizlilik, proje, eşik ve bütçe kuralları sürer. |

Yollar kasa köküne göredir; büyük/küçük harf ve Unicode yazımı fark etmez. Bozuk dosyada ya da geçersiz değerde varsayılan kullanılır. Dosyayı UTF-8 kaydet. Klasörü her aramadan çıkarmak için [`--index-exclude-dir`](#indeks-dışı-klasörler) kullan.

### Ölçüm ve varsayılan `strict_floor`

`strict_floor` otomatik bağlamın emin olma eşiğini aynı oranda taşır: 0,25 eşiği dörtte bir yükseltir, 0,15 dörtte bir indirir. İlgisiz not çok geliyorsa 0,25 dene.

Varsayılan eşik, depodaki `bench/search_eval.py` ile ölçülerek seçildi: iki ayrı grup insanın elle yazdığı 760 dağınık not ve 577 gündelik mesaj, yarıya yakını hiç not istemiyor. Seçim kuralı, not gerekmeyen mesajların en çok beşte birinde not getirmekti. Kendi kasanda ölçmek için `beyin.py selftest` kullan.

## Opt-in sır süzgeci

```bash
python3 beyin.py preferences --secret-filter on
```

Varsayılan kapalıdır, profil değiştirmek etkilemez. Açıkken tanınan anahtar ve parolalar yazılmadan önce `[REDACTED]` olur. Eskiden yazılmış sır notta durur, ama Beyin onu gösterirken maskeler: komut çıktısında, oturuma eklenen bağlamda, web sayfasında ve Yakala ajanının okuduğu notta. Yollar, dosya adları ve kimlikler olduğu gibi kalır. `note-read` maskelemez, çünkü ajan notu o metinle düzenler. Süzgeç her sırrı yakalamaz, kazara yazmayı ve göstermeyi azaltır.

| Komut | Süzgeç açıkken |
|---|---|
| `receipt` özeti; `note-create`, `task-create` gövdesi; bunların ve `task-update`'in başlık, özet, etiket, takma ad, sahip, `facts` ve kendi eklediğin alanları | Maskeler |
| Kimlik, proje, bağlantı, tarih ve gizlilik alanları, alan adları, receipt'in event id ve bağlantıları | Olduğu gibi yazar |
| `note-edit`, `homepage-create`, `chat-trace write`, `checkpoint`'in kart, Threads ve sohbet izi adımları | Sonuçta sır varsa yazmayı reddeder |
| `mutation-queue` | `--enqueue` olduğu gibi kuyruğa alır, `--replay` yukarıdaki kurallarla yazar; notta zaten duran bir sırrı yeniden yazacak güncellemeyi reddeder |
| `learn` adayı | Süzgeç kapalıyken de maskeler |
| Yakala, `ingest-server`, `workspace provision`, `ingest` | **Süzmez** |

**Süzgeç kapalıyken kasa dışından yazma.** Kasa klasörünün dışından çalışan not, görev, receipt, `observation`, `homepage-create`, `checkpoint`, `chat-trace` (`write` ve özet veren `backfill`) ve `mutation-queue --enqueue` isteğinde sır varsa komut `OutsideSecretRefused` ile çıkış 1 verir. Hangi alanda olduğunu söyler, sırrı göstermez. Sırrı çıkarıp yeniden dene. Metin sır değilse tam değeri yazmadan anlat ya da komutu kasa içinden çalıştır; `chat-trace backfill` için ikincisi işe yaramaz. İstek kaydedilmeden önce denetlenir; ama çok adımlı bir komut (`checkpoint`), var olan notta sır bulursa önceki temiz adımları yazdıktan sonra durabilir. Web sayfası, Yakala, `ingest-server` ve `ingest` bu denetimin dışındadır. Kasaya giden symlink içeride, okunamayan çalışma klasörü dışarıda sayılır.

**Kendi sabit sırların.** Runtime klasörüne `secret-patterns.txt` koy, her satıra bir değer yaz (4-1000 karakter, en çok 100 değer; `#` yorumdur, regex çalışmaz). `doctor` yalnız toplam eşleşme sayısını gösterir.

### Neyi tanır

- Bilinen sağlayıcı anahtarları (`ghp_...`, Groq, xAI, Replicate, NVIDIA, Docker Hub, Supabase, Cloudflare, Vercel, `ya29.` ve benzeri), nerede geçerse geçsin.
- Sonu sır adı olan atamalar: `OPENAI_API_KEY=...`, `DB_PASSWORD: ...`, `DbPassword = "..."`, `export`, `set`, `$env:`, `setx`, fish `set -x`. `API_KEY_COUNT`, `SSH_PRIVATE_KEY_PATH` ve `pad_token` gibi adlar sır sayılmaz. Yalnız değişkenin adını yazan değer de kalır: `${DB_PASSWORD}`, `os.environ["DB_PASSWORD"]`.
- `wp-config.php` içindeki `define('DB_PASSWORD', '...')` ve SQL'de `CREATE` ya da `ALTER` ile başlayan kullanıcı komutunun tırnaklı parolası.
- `Authorization` başlığı, `<password>...</password>` gibi XML öğeleri (değer ayrı satırda ya da CDATA içinde olsa da), `curl -u kullanici:parola` ve `--proxy-user` (aynı seçenek üç kez yazılırsa üçüncüsü kalır).
- `sshpass -p`, bitişik `mysql -pPAROLA`, `docker login -p`, `redis-cli -a`, `sqlcmd`, `osql` ve `bcp -P`. Başka komutların `-p` bayrağı metin kalır.
- `şifre`, `parola` ve ekli biçimleri (`Wi-Fi şifresi:`, `Parolam:`), Markdown etiketleri (`**şifre:** ...`), Dataview alanı (`şifre:: ...`) ve tablo satırı (`| api_key | ... |`).
- Kısa ek almış etiketler: `Wi-Fi şifresi (misafir): ...`, `Şifre 2: ...`, `AWS Secret Access Key [None]: ...`.
- Etiketin altındaki satıra tek başına yazılan değer: `Şifre:` altında liste maddesi, `## Şifre` başlığının altında düz satır ya da madde, ikisinde de kod bloğundaki tek satır.
- Tek etikette kullanıcı adı ve parola (`Kullanıcı adı / şifre: ahmet@ornek.com / ...`): parola maskelenir, e-posta ya da düz sözcük olan ad kalır.
- Etiketin yanında boşluklu yazılmış Google uygulama şifresi (dörder küçük harflik dört grup).

### Neyi kaçırır ya da fazladan maskeler

- Tırnak içindeki boşluklu değer, Google uygulama şifresi dışında maskelenmez (`password: "must be rotated every month"`). Böyle bir parolayı `secret-patterns.txt` dosyasına yaz.
- `token: sözcük`, `Şifreler: ...`, Markdown etiketinden sonra 16 harften kısa ve yalnız harften oluşan değer (`**parola:** kisaparola`) metin kalır. Ek almış etikette ve kullanıcı adıyla birlikte yazılan kısa, yalnız küçük harfli parola da kalır.
- `DbPassword`, `ResetPassword` gibi büyük harfle başlayan birleşik adda yalnız harfle rakamı birlikte taşıyan, sözcüklerden oluşmayan değer maskelenir. Bunlar ekran ve bileşen adı da olur: `ResetPassword: ekranı bitti` metin kalır.
- `Toplam token: 12.500.000` gibi binlik noktalı sayı kalır; noktasız sayı (`Token: 48213907`) maskelenir.
- Tabloda `mavi-kapi-2026` gibi sözcüklü parola, boşluklu hücre ve etiketi sütun başlığında duran değer tanınmaz. Etiketin altındaki satırda da sözcüklü parola, sıradan sözcüğe benzeyen ya da yalnız rakam olan değer ve ilkinden sonraki maddeler, kod bloğunda birden çok satır kalır.
- Kendi satırındaki `Şifre: değiştirilmedi.` ve `Parola: yenilenecek.` gibi durum cümleleri korunur; parola gerçekten böyle bir sözcükse süzgeç ayırt edemez. `parola: zorbalikxq.` maskelenir. Yanlış maskelenen durumu `Şifre değiştirilmedi.` diye yazabilirsin.

### Cüzdan kurtarma kelimeleri

BIP39 İngilizce listesinden art arda en az 12 sözcük şu durumlarda maskelenir: yakınında `seed`, `kurtarma`, `cüzdan`, `mnemonic` gibi bir etiket varsa; sözcükler BIP39 (12, 15, 18, 21, 24) ya da Electrum (12, 13) doğrulamasından geçiyorsa; numaralı liste, kart ya da tablo biçimindeyse; bir istekte her sözcük ayrı bir anahtar ya da kayıttaysa.

**Kaçırdıkları:** etiketsiz ve eksik ya da yanlış yazılmış ifade; başka dilde ya da listeyle yazılmış kelimeler (eski Electrum 1.x); kendi doğrulamasını kullanan cüzdanın etiketsiz kelimeleri (Algorand, LND aezeed); numarası satır sonunda duran liste (`shift (1)`); sütunları satır satır okunmuş numarasız kart; karıştırılmış, araya başka sözcük girmiş ya da ayrı isteklere bölünmüş ifade. En güvenlisi bu kelimeleri kasaya hiç yazmamaktır.

**Fazladan maskelediği:** bu listedeki sıradan sözcüklerden oluşan numarasız etiket listesi şans eseri doğrulamadan geçebilir. 1.000 rastgele listede oran 12 sözcükte yaklaşık %7, 16'da %37, 20'de %60, 24'te %77, 40'ta %97'dir. En az 12 liste sözcüklü numaralı liste, tablo ve tek sözcüklük en az 12 değerli nesne her zaman maskelenir.

## Hassas klasörlerin korunması

Adında `Kasa`, `Şifre`, `Parola`, `Kimlik`, `Finans`, `Müşteri`, `Vergi`, `Fatura`, `Maaş`, `Özel`, `Gizli`, `Private`, `Secret`, `Password` ya da `Credential` sözcüğü geçen klasörler, her derinlikte, hafızaya alınmaz. Çoğul ve iyelik ekleri de sayılır (`Şifrem`, `Müşterilerimiz`); emoji, numara ve büyük/küçük harf fark etmez. `Kasım` ve `Yazar Kasa` sayılmaz. Bu kaynaklara bağlı receipt özetleri de otomatik açılışa girmez.

Bir notu saklamanın üç yolu vardır:

| Koruma | Otomatik bağlamda gizli | Aramada gizli | `note-read` okur | `note-edit` yazar |
|---|---|---|---|---|
| Notun başında `visibility: private` | evet | evet | evet | evet |
| Klasör [`--index-exclude-dir`](#indeks-dışı-klasörler) listesinde | evet | evet | evet | evet, `note-create` ve `task-create` hariç |
| Klasörün adı yukarıdaki listede (`Özel` gibi) | evet | evet | hayır | hayır |

- Dosya erişimi verdiğin ajan üç durumda da dosyayı kendi araçlarıyla açabilir. Dosyalar silinmez, taşınmaz ve şifrelenmez; işletim sistemi ve Git izinleri değişmez.
- `doctor --human`, `Özel:` satırında özel not sayısını ve aranmayan klasörleri gösterir (üst klasörler adıyla, alt klasörler sayısıyla). Listedeki bir adı ayarla aramaya açamazsın; notu başka klasöre taşı ya da klasörün adını değiştir.
- `vault`, `wallet`, `finance`, `tax`, `invoice`, `salary`, `passport`, `keys`, `confidential`, `cüzdan`, `banka`, `pasaport`, `hassas`, `mahrem` ile `patient`, `client`, `clinic`, `therapy`, `health`, `danışan`, `hasta`, `terapi`, `seans`, `klinik`, `sağlık` gibi adlar kendiliğinden **dışlanmaz**. Kurulum planı (`index_scope.review`) ve `doctor` (`Gizlilik (bilgi)` satırı) böyle üst klasörleri dışlama komutuyla birlikte gösterir; karar senindir. `Personal`, `Aile`, `Günlük` gibi adlar gösterilmez, onları kendin düşün. Plan zaten atlananları `index_scope.skipped` altında sayar.
- `doctor` çıktısı klasör adlarını içerir. Herkese açık yere yapıştırmadan önce bak.

### Sildiğin not ne kadar kalır

Sildikten sonraki ilk `sync` notu aramadan ve bağlamdan çıkarır. Metni bu makinedeki indeksin geçmişinde en az 30 gün durur; sonra arka plan bakımı siler, bunun için silmeden sonra başka bir notun da değişmiş olması gerekir. Dosyada iz kalmasın istiyorsan 30 günden sonra `python3 beyin.py state-compact` çalıştır; bu komut süreyi kısaltmaz ([saklama süreleri](RUNTIME.md#geçmiş-ve-saklama-süresi)).

Ajan notu `note-edit` ile değiştirdiyse eski halleri kasadaki `.beyin-note-write/backups/` içinde kalır. Beyin bunları silmez, gerekmiyorsa sen silebilirsin. Kendi yedeklerin ve Git geçmişin ayrıdır.

<a id="indeks-dışı-klasör-adları-indexjson"></a><a id="indeks-dışı-klasörler"></a>

## İndeks dışı klasörler

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py preferences --index-exclude-dir 3rdparty` | Bu addaki klasörü her derinlikte dışlar |
| `python3 beyin.py preferences --index-exclude-root-dir tmp` | Yalnız kasa kökündekini dışlar |
| `python3 beyin.py preferences --index-include-dir 3rdparty` | Listeden çıkarır (kök için `--index-include-root-dir`) |
| `python3 beyin.py sync` | Seçimi uygular |

İlk taramadan önce dışlamak için aynı iki seçeneği kurucuya ver; `--plan` hiçbir şey yazmaz:

```bash
python3 scripts/install_v3.py --vault /mutlak/kasa --plan --index-exclude-dir "🔐 400-Vault"
```

- Yol değil klasör **adı** ver, her listede en çok 64. Ad bütün olarak eşleşir; büyük/küçük harf, `İ/i/I/ı` ve Unicode yazımı fark etmez. Seçenekler yinelenebilir.
- `notes`, `knowledge`, `tasks` ve companion klasörü dışlanamaz. Dışlanan klasöre `note-create` ve `task-create` de yazmaz.
- `sync` o klasörün kayıtlarını indeksten siler, dosyalara dokunmaz. Listeden çıkarınca bir sonraki `sync` geri alır.
- `node_modules`, `receipts`, `__pycache__`, nokta ile başlayan klasörler ve sembolik bağlar zaten atlanır. `vendor`, `external` gibi adlar atlanmaz; içinde yabancı proje belgeleri varsa `doctor` `İndeks kapsamı (bilgi): ...` satırında komutu önerir.
- Liste `sync`, `doctor` ve `preferences` çıktısında görünür (`İndeks dışı klasör adları`).

**Gizlilik sınırı değildir.** Klasör aramaya, bağlama ve receipt özetlerine girmez; ama `note-read`, `history`, `lint`, `moc`, adı verilen `audit`, gelen kutusu raporu ve elle `ingest` oradaki notu gösterebilir. Bağlama kesin girmesin istiyorsan nota `visibility: private` yaz. Dışlanan nota bağlı receipt, oturum başında ve proje köprüsünde gösterilmez; `recap` yolunu yazmaz, yalnız sayar.

**Dışlamadan önce bak:** klasörde `supersedes` ile başka notu emekliye ayıran ya da `validity: rejected` taşıyan not varsa etkisi kalkar; eski not yeniden güncel sayılır.

**Dosya bozulursa kapsam genişlemez.** `index.json` ya da `index-root.json` geçersizse okunabilen adlar ve son `sync`'in dışladığı klasörler dışarıda kalır. `doctor` `index.json geçersiz (...)` yazar; dosyayı düzelt ya da sil. `İndeks kapsamı denetlenemedi (...)` satırı ise dosyanın değil indeksin okunamadığını söyler ve durumu değiştirmez.

## Günlük receipt düzeni

```bash
python3 beyin.py preferences --daily-layout flat
python3 beyin.py sync
```

| Değer | Üretilen günlük |
|---|---|
| `v3` (varsayılan) | `daily/v3/YYYY-MM-DD.md` |
| `flat` | `daily/YYYY-MM-DD.md` |
| `off` | Yok; `knowledge/v3/outcomes.md` de üretilmez |

- Kendi yazdığın günlükler, `receipts/` ve `recap` hiçbir düzende değişmez. `flat` hedefinde kendi günlüğün varsa Beyin ona yazmaz; o günü `python3 beyin.py recap --since 2026-09-28 --until 2026-09-28 --limit 100` ile oku (`--limit` yazmazsan yalnız en yeni 20 kayıt gelir).
- Üretilen sayfaya elle yazma. Yazdıysan korunur, `sync` ve `doctor` uyarır; `sync --recover-views` metnini yanındaki `.archive/` klasörüne alıp sayfayı yeniden üretir ([kurtarma](RUNTIME.md#receipt-görünümü-çakışması-ve-kurtarma)). `flat` düzende Obsidian günlük not eklentisi aynı dosyayı açabilir.
- Düzen değişince eski sayfa yalnız değiştirilmemişse kaldırılır.
- `outcomes.md` en yeni 50 receipt'i gösterir; tümü `receipts/` altında kalır.
- Dosya adı makinenin yerel günü, kayıttaki saat receipt'in yazıldığı yerin saatidir.
- Seçim kasa kökündeki `.beyin-daily-layout.json` dosyasındadır ve kasayla eşitlenir; bütün makinelerin sürümü bu seçeneği tanımalıdır.
- `receipts/*.md.view-provenance.json` dosyalarını silme ve receipt'lerle birlikte eşitle. Üretilmiş sayfaya dayanan bir receipt'in dışarıda kalması gerektiğini tutar. Dosya bozuksa o receipt dışarıda kalır ve uyarı gelir.

### Obsidian grafiği ve receipt dosyaları

Receipt dosyasının adı (`receipts/<hash>.md`) kimliğidir. Yeniden adlandırma; adı eşleşmeyen dosya receipt olarak okunmaz. Obsidian grafiği dosya adını gösterdiği için receipt'ler hash olarak, `outcomes` büyük bir merkez olarak görünür. Beyin `.obsidian/` ayarlarına dokunmaz; gizlemek için:

- **Yalnız grafikte:** Graph view > Filters > Search files alanına `-path:"receipts/" -path:"daily/v3/" -path:"knowledge/v3/"` yaz. Yolun içinde arar; adı `receipts` ile biten başka klasör de gizlenir.
- **Grafikte ve aramada:** Settings > Files and links > Excluded files listesine `receipts/` ekle; istersen `daily/v3/` ve `knowledge/v3/` de.

`flat` düzende `daily/` klasörünü dışlarsan kendi günlüklerin de gizlenir. Bu ayarlar Beyin'in aramasını değiştirmez. Özeti gizlenen receipt'in bağlantısında event id de gösterilmez.

## Bileşen ve skill hariç tutma (susturma)

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py preferences --exclude-component skills/beyin-doktor` | Bileşeni hariç tutar |
| `python3 beyin.py preferences --include-component skills/beyin-doktor` | Geri alır |
| `python3 beyin.py parts` | Neler açık, gösterir |

Adlar: `agents_block`, `adapters`, `adapters/hermes`, `adapters/kiro`, `adapters/omp`, `adapters/opencode`, `harnesses/antigravity`, `launchers`, `skills`, `skills/beyin`, `skills/beyin-doktor`, `skills/beyin-guncelle`.

- Seçim **daha yeni bir sürüme güncellenince ya da kurucu yeniden çalıştırılınca** uygulanır; o zamana kadar `doctor` farkı `pending_exclusions` altında gösterir. Değiştirmediğin dosyalar kaldırılır, değiştirdiklerin kalır.
- `adapters` Pi eklentisini, `skills` altı skill'in hepsini kapsar; Pi eklentisinin, `beyin-kontrol`, `beyin-neler` ve `veri-cek` skill'lerinin ayrı adı yoktur. Grup kapalıyken tek üyeyi açamazsın.
- Seçim kasa kökündeki `.beyin-exclusions.json` dosyasındadır ve [öbür makinelere de geçer](MULTI-MACHINE.md#ne-eşitlenir).
- Kişi şablonunu, companion'ı, skill eşitlemeyi, receipt hatırlatmasını ve Claude ile Codex kancalarını [`.beyin-parts.json`](PARTS.md#beyin-partsjson) kapatır.

## Kişi notu şablonu

```bash
python3 beyin.py preferences --person-template off
```

Geri dönmek için `off` yerine `seed` yaz.

Kurulum ve güncelleme `📋 Templates/Kisi.md` dosyasını yeniden oluşturmaz; var olana dokunmaz. Şablon klasörünü yalnız başka ada taşıdıysan (`Templates/Kisi.md`, `05-Templates/Kisi.md`) gerek yoktur, tanınır. `.beyin-parts.json` içinde `seed/person-template` kapalıysa geri açmak için onu da aç.

## Paralel oturum bildirimi

```bash
python3 beyin.py preferences --parallel-sessions on
```

Varsayılan kapalıdır. Açıkken son 45 dakikada etkin başka bir oturum varsa ajan sonraki mesajında bir kez uyarılır:

`[Paralel oturum] Bu vault'ta 1 oturum daha acik: #3f9a1c2b (3 dk once). Ayni dosyaya dokunmadan once diskten yeniden oku; commit oncesi git status.`

- `#` sonrası, öbür oturumun `Last-Session` kartındaki ve `Receipt session` değerindeki ilk 8 karakterdir. En çok iki oturum adıyla yazılır; her oturum bir kez duyurulur.
- İşaretler makinedeki runtime klasöründe ve kasadaki `.presence/` klasöründedir. **Kasa eşitleniyorsa `.presence/` öbür makinelere gider ve oradaki oturumlar da duyurulur.** İçinde istemci adı, oturum ve makine özeti ile son zaman vardır; istem ve çalışma klasörü yoktur.
- Oturum kapanınca işareti silinir, kalanlar 24 saat sonra temizlenir. Aynı makinede çalışma kuralları: [Aynı makinede birden çok ajan](MULTI-MACHINE.md#aynı-makinede-birden-çok-ajan).

<a id="claude-code-ve-antigravity-bağlam-doluluğu"></a>

## Bağlam doluluğu hatırlatması

```bash
python3 beyin.py preferences --context-fill on --context-fill-first 150000 --context-fill-repeat 75000
```

Varsayılan kapalıdır; Claude Code ve Antigravity'de kasada ve global köprüde çalışır. Bağlam ilk eşiğe ulaşınca ajandan devir kartını güncellemesi ve receipt yazması istenir; sonra her tekrar eşiğinde yinelenir. Yazılı değerler varsayılandır, 1.000-1.000.000 token kabul edilir.

Uyarı pencerenin dolduğu anlamına gelmez; istemci daha önce de sıkıştırabilir. Sıkıştırma ve oturum sonu sayacı sıfırlar. Oturumda `[kaydetme]` yazdıysan ya da `BEYIN_V3_NO_RECEIPT_REMINDER=1` ise uyarı gelmez. Claude Code köprüsü önceki mesajlardaki `[kaydetme]` yazısını yalnız `--event UserPromptSubmit` ile kurulduysa görür. Yalnız sayaç ve zaman saklanır.

## Projeyi tanıyan oturum başı

```bash
python3 beyin.py preferences --project-context on
```

Varsayılan kapalıdır ve [global köprü](GLOBAL-BRIDGE.md) ister. Kasa dışındaki bir projede oturum açılınca şunlar gelir:

- o klasöre ait son görünür receipt özeti, en çok 600 karakter;
- o projenin günü gelmiş ya da geçmiş görevleri (`active`, `waiting`, `inbox` ya da `aktif`, `açık`, `bekliyor`, `beklemede`), sonraki adımıyla;
- başka projelerin görevlerinden yalnız sayı: `(bu proje disinda N tarihi gelmis gorev)`.

Özel, güvenilmeyen, yerine yenisi geçmiş ya da indekslendikten sonra değişmiş kaynaklar girmez. Blok köprünün `--context-chars` bütçesinden kalanla, en çok 1.200 karakterdir; sığmayan görevlerin sayısı yazılır.

Görevde `project_id` varsa yalnız aynı klasör eşleşir. Yoksa görevin `project` alanı klasör adıyla karşılaştırılır; aynı adlı iki klasör aynı görevleri görür.

<a id="opt-in-hijyen-sinyalleri"></a>

## Hijyen sinyalleri

```bash
python3 beyin.py preferences --word-cap-warning on --max-words 800
python3 beyin.py preferences --folder-questions on
python3 beyin.py preferences --promotion on
```

Hepsi varsayılan olarak kapalıdır, dosya taşımaz ve bölmez; `off` ile kapanır.

- **`--word-cap-warning`:** ajan uzun bir not yazınca bölmeyi önerir; `doctor` da sınırı aşanları listeler (özel notların yalnız sayısını). Sınır 10-100.000 kelimedir, varsayılan 500. Uyarı Claude Code, Codex, Pi ve Antigravity'de çıkar (Antigravity'de bir sonraki adımda); OpenCode, OMP ve Hermes'te çıkmaz. Arşivlenmiş ya da kapanmış (`done`, `bitti`) notlar, `AGENTS.md` gibi talimat dosyaları, `moc` haritaları ile `daily`, `knowledge`, `receipts`, `raw`, `tasks` ve indeks dışı klasörler ölçülmez. Şablon klasörleri ölçülür. Companion dışındaki `Threads.md` ve `Last-Session.md` için bölme yerine kapanan bölümleri `Arsiv/` altına taşıma önerilir.
- **`--folder-questions`:** oturum başında, 14 gündür sessiz en çok üç üst klasör için "yazmaya değer bir not var mı" diye sorar. Yalnız klasöre ve ilk düzeyine bakar. Klasör yeniden hareketlenene kadar bir kez sorulur.
- **`--promotion`:** düzenlenen notların yolunu makinedeki `touch-log.tsv` dosyasına yazar; `doctor` son 30 günün sıcak ve soğuk klasörlerini gösterir.

Companion, hassas adlı, arşiv, indeks dışı ve nokta klasörleri üçünden de muaftır. Klasör soruları ve sıcak/soğuk raporu ayrıca şu üst klasörleri atlar: `notes`, `knowledge` (`🧠 500-Knowledge` dahil), `daily`, `tasks`, `receipts`, `raw`, `docs`, gelen kutusu, şablon, ek, `scripts`, `tests`. `src` gibi başka kod klasörleri atlanmaz.

### Gelen kutusu raporu

```bash
python3 beyin.py preferences --inbox-report on --inbox-max-items 10 --inbox-max-days 7
python3 beyin.py preferences --inbox-folder "Yakalama" --inbox-folder "📥 Notlar"
python3 beyin.py preferences --inbox-folder=
```

Son komut listeyi boşaltır, klasör yine adından tanınır.

Varsayılan kapalıdır. `doctor`, adında `inbox` ya da `gelen kutusu` geçen üst klasörlerdeki Markdown notlarını ve en eskisinin yaşını gösterir. `--inbox-folder` ad tanımanın yerine geçer (en çok 20 klasör). 10 not ya da 7 gün sınırına ulaşan klasör `attention` alır; `doctor` durumu değişmez, not taşınmaz.

Yaş notun `created` tarihinden, yoksa dosya zamanından alınır; klonlama ve eşitleme dosya zamanını sıfırlayabilir. İşlenmiş Yakala kartları ve `Inbox.md` gibi dizin notları sayılmaz. Bulunamayan klasör `not_found`, okunamayan başka bir `error` ile listelenir. Companion ve hassas klasörler sayılmaz.

## Zamanlanmış sağlık denetimi ve bildirim

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py scheduled-check` | `sync`, sonra `doctor` çalıştırır |
| `python3 beyin.py scheduled-check --notify` | Sonuç değişince masaüstü bildirimi de gösterir |

Otomatik kontroller istemci açılınca çalışır. İstemciler kapalıyken de denetim istersen bu komutu işletim sisteminin zamanlayıcısına sen eklersin; Beyin zamanlayıcı kurmaz. Komut model çağırmaz. `sync` olağan eşitlemesini yapar, okuyamadığı bozuk bir arama dizinini de notlardan yeniden kurar; başka sorunu onarmaz.

| Çıkış kodu | Anlamı |
|---|---|
| `0` | sağlıklı |
| `4` | dikkat gerekiyor |
| `1` | denetim tamamlanamadı |
| `3` | başka bir denetim henüz bitmedi |
| `2` | komut yanlış yazılmış |

- Son sonuç `doctor` çıktısında `scheduled_check` alanındadır. Hiç çalışmadıysa `never_run` görünür.
- Son kayıt okunamıyorsa `scheduled_check.status` değeri `unreadable` olur. `doctor --human` bu durumu bildirir. Yeni bir denetim için `python3 beyin.py scheduled-check` çalıştırabilirsin.
- Sorun bulununca bir sonraki ajan oturumunun başında bir kez söylenir, `--notify` olmasa da. Düzelirse söylenmemiş satır geri alınır.
- `--notify` sorun çıkınca ve düzelince bir kez, sürerse 7 günde bir bildirir. Sorun sürerken yeni türde bir sorun eklenirse onu da bir kez söyler; sayının artması yeni sayılmaz. Metinde yalnız tür ve sayı vardır, not adı ve yol yoktur. Bildirimin görüldüğü bilinemez (Odak modu, tam ekran video); oturum satırı bu yüzden ayrıca çıkar.
- 14 gündür yeni tarih almayan `Threads.md` konuları varsa haftada en çok bir kez sayısı söylenir. Bu çıkış kodunu değiştirmez ve masaüstü bildirimi göndermez; ayrıntı `beyin.py triage`.
- Bozuk ayar dosyası da `4` verir; dosyanın adı ve onarım adımı `doctor` çıktısındadır. Arama dizini yeniden kurulduysa o denetim de bir kez `4` verir.
- Kayıtlar runtime klasöründedir; her makine kendi sağlığını bildirir.

Aşağıdaki örneklerde yolları değiştir. Beyin Python 3.11 ve üstünü ister. Bildirim yalnız kullanıcı oturumunda çalışan zamanlayıcıdan ekrana gelir.

**Windows.** PowerShell'de `--%` gereklidir, `cmd.exe`'de yazılmaz. "Oturum açık olsun olmasın" seçilirse bildirim görünmez.

```powershell
schtasks --% /Create /TN "Beyin saglik" /SC DAILY /ST 20:00 /TR "py -3 \"C:\Users\SEN\Beynim\beyin.py\" scheduled-check --notify"
```

**macOS.** `/usr/bin/python3` 3.9'dur; 3.11+ olan yolu yaz (Homebrew: `/opt/homebrew/bin/python3`). Kasa iCloud Drive, Belgeler ya da Masaüstü altındaysa Sistem Ayarları > Gizlilik ve Güvenlik > Tam Disk Erişimi'ne bu `python3`'ü ekle. Bildirim "Betik Düzenleyici" adıyla görünür, ilkinde izin isteyebilir. `~/Library/LaunchAgents/com.avenox.beyin-saglik.plist`:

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

**Linux.** `/usr/bin/python3 --version` eskiyse `ExecStart` içine 3.11+ olan yolu yaz. `notify-send` yoksa bildirim atlanır. `~/.config/systemd/user/beyin-saglik.service`:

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

| Komut | Ne yapar |
| --- | --- |
| `systemctl --user enable --now beyin-saglik.timer` | Zamanlayıcıyı açar |
| `journalctl --user -u beyin-saglik` | Çıktıyı gösterir |

`cron` ile de çalışır ama bildirim ekrana gelmez; çıktıyı bir dosyaya yönlendir (`>> ~/beyin-saglik.log 2>&1`). macOS'ta cron da Tam Disk Erişimi ister. Kaldırmak için zamanlayıcı görevini sil.

Bildirim gerçek masaüstünde yalnız Windows 11'de denendi; macOS ve Linux yalnız otomatik testlerle denetlendi.

## Stop'ta receipt hatırlatması

Ajan kasada bir not düzenleyip o oturuma receipt yazmadan durursa Stop kancası onu durdurup receipt ister. Claude Code, Codex, Pi ve Antigravity'de çalışır. Her düzenleme dönemi için bir kez hatırlatır; receipt'ten sonraki yeni düzenleme yeni bir dönem açar. Ajan aynı cevapta receipt'ten sonra yalnız oturum kartını, `knowledge/` notunu ya da Claude'un kendi hafızasını yazdıysa yeni receipt istenmez.

Hatırlatmadan sonra ajan sohbette cevabını ikinci kez yazmaz, kısa bir satırla bitirir. Yalnız son mesajı açık gösteren yerlerde ise cevabın tamamıyla bitirir: Codex masaüstü uygulaması, Codex'in VS Code eklentisi, `claude -p`, `codex exec` ve `pi -p`.

Claude Code arka planda çalışan bir alt ajanı ya da iş akışını beklerken Beyin receipt istemez; bunu iş bittikten sonraki ilk duruşta yapar. Bu sırada receipt yazıldıysa ve sonrasında yeni düzenleme olmadıysa hiç istemez.

**Kapatmak ya da ertelemek:**

| Ne istiyorsun | Yap |
|---|---|
| Yalnız bu oturumda | Mesajına `[kaydetme]` yaz |
| Hep kapalı | `BEYIN_V3_NO_RECEIPT_REMINDER=1` ortam değişkeni |
| Bu kasada kapalı | [`.beyin-parts.json`](PARTS.md#receipt-kapısını-devretmek) içinde `jobs/receipt-gate` |
| Receipt ve [bağlam doluluğu](#bağlam-doluluğu-hatırlatması) uyarılarını sonraki mesajıma ertele (kasada, yalnız Claude Code) | `BEYIN_V3_RECEIPT_REMINDER=context` |
| Aynısını kasa dışında | [Köprüde ertelenmiş hatırlatma](GLOBAL-BRIDGE.md#ertelenmiş-hatırlatma-isteğe-bağlı) |

Manuel profilde (`auto_sync` kapalı) hatırlatma yoktur. Ertelenen uyarı başka oturuma taşınmaz.

`--context-fill on` ile ertelemeyi birlikte seçersen doluluk uyarısı Stop kancasını engellemez. Uyarı aynı oturumdaki bir sonraki mesajında bir kez gelir. Arada bağlam sıkıştırılırsa bu uyarı silinir. Uyarı kaydedilemezse Stop kancası eskisi gibi `block` döndürür.

**Receipt'in sayılması için** hatırlatmadaki `session` değeri verilmelidir: `python3 beyin.py receipt --harness claude --session DEĞER --event-id ... --summary ... --ref ...`. JSON dosyasında aynı değer `session` alanına yazılır. Antigravity'nin kendi kabuğunda `--session` gerekmez.

**Neler düzenleme sayılır:**

- İstemcinin dosya düzenleme araçları ve ajanın kabuğundan çalışan `note-create`, `note-edit`, `task-create`, `task-update` (Claude Code, Antigravity, Pi).
- Claude Code ve Antigravity'de, kabuk komutunun adını açıkça verdiği ve komut çalışırken değişen kasa notu. Bunun için oturum kaydının yalnız son 2 MB'ı okunur; komut metni saklanmaz. Komut bir bilgi notu yazdıysa, aynı turda sonradan başka bir dosya editörle düzenlense de öğrenim kanıtı sayılır.
- Codex'te, ajanın aynı turda `note-create` ya da `note-edit` ile yazdığı ve receipt'te gösterdiği bilgi notu, sonradan başka bir dosya editörle düzenlense de öğrenim kanıtı sayılır. Bu yazma tek başına receipt istetmez.
- Codex'te öbür kabuk komutlarıyla yapılan değişiklik, değişkenle verilen yol, arka plan yazması, taşıma, silme ve alt ajan komutları görülmez. Bu işlerden sonra receipt'i ajandan iste.

**Öğrenim satırı.** Receipt özetinde kalıcı ders ayrı satıra yazılır: `Öğrenilen: <tek cümle>` (`Ders:`, `Learned:` ve `Kalıcı öğrenim:` de olur). Ders yoksa gerekçesiyle: `Öğrenilen: yok (rutin kontrol)`. Özet tek satırsa, biten bir cümleden sonra gelen etiket de okunur (`Yedek alındı. Öğrenilen: ...`); `Ders:` hep kendi satırını ister.

- Ders yazılmış ama bu dönemde `knowledge/`, `🧠 500-Knowledge/` ya da `500-Knowledge/` altında kavram notu düzenlenmemişse Stop bir kez `knowledge/concepts/` altına yazmayı hatırlatır. Gerekmiyorsa ajanın tek cümleyle söylemesi yeter. Ders bir `Kurallar.md`'ye yazıldıysa ve receipt o dosyayı gösteriyorsa hatırlatmaz.
- Gerekçesiz `Öğrenilen: yok` bir kez sorgulanır.
- Hazır olmayan ders `learn --candidate` ile bekletilebilir; bu dönemde eklenen aday iki hatırlatmayı da karşılar ([öğrenim adayları](RUNTIME.md#öğrenim-adayları)).

**`doctor` ne gösterir.** Son kavram notunun tarihini ve sonrasındaki receipt sayısını:

- `Son bilgi damıtması: 3 gün önce (o tarihten beri 12 oturum kaydı)`
- `Son bilgi damıtması: henüz kavram notu damıtılmadı (toplam N oturum kaydı; çalıştıkça oluşur)`
- `Son bilgi damıtması: ölçülemedi (<hata>); daha sonra tekrar deneyin.`

Türkçe harf basamayan konsolda satır `Son bilgi damitmasi: ...` diye başlar. Tarih notun `updated` ya da `modified` alanından, yoksa dosya zamanından gelir. `generated: true` olan notlar, `knowledge/index.md`, `knowledge/log.md`, `knowledge/v3/` ve `moc` komutunun `MOC.md` dosyaları sayılmaz.

`Talimat çelişkisi: ...` satırı, `AGENTS.md` ya da `CLAUDE.md` içinde `knowledge/` klasörünü derleyiciye bırakan eski bir ifade (`derleyici yönetir`, `elle düzenlemeyin`) kaldığını söyler. Ajan bu yüzden bilgi notu yazmaktan kaçınabilir; o satırı kaldır.

### Yeni oturuma kalan öğrenimleri gözden geçirme

Son görünür receipt bir ders bildirip kavram notu göstermiyorsa yeni oturumda bir satırlık hatırlatma çıkar. `BEYIN_V3_NO_RECEIPT_REMINDER=1` bunu da kapatır. İzlenecek yol:

1. `python3 beyin.py learn --review` ile kaynakları gör ([kapsamı ve sınırları](RUNTIME.md#öğrenim-incelemesi)). Komut yalnız okur; `doctor --human` yalnız sayı verir.
2. Önce receipt'i, sonra dayandığı notları oku. Ders bugün de geçerli mi, hangi projeyle sınırlı, doğrula. Etiketsiz kayıttan ders çıkarma.
3. Aynı kapsamda kavram notu varsa güncelle. Yoksa `knowledge/concepts/` altına kaynak bağlantısıyla yaz ve `knowledge/index.md` dosyasına ekle. Kullanıcı hakkındaki çıkarım için `observation` onayı gerekir.
4. `sync` çalıştır. Yeni receipt'e aynı `Öğrenilen:` satırını, `refs` alanına ilk kaydın notlarını ve kavram notunu yaz. Eski receipt'e dokunma.

## Öbür ayarlar

### Sürüm bildirimi

`python3 beyin.py preferences --update-notifications off`. Varsayılan açıktır: günde en çok bir kez GitHub'dan sürüm bilgisi okunur. Not gönderilmez, kendiliğinden güncelleme kurulmaz. `BEYIN_UPDATES_OFF=1` ortam değişkeni de kapatır.

### Not dili

`python3 beyin.py preferences --note-language en`. Notlarının dilini kaydeder; yerel aramada sonuç çıkmazsa ajana sorguyu bu dilde denemesi hatırlatılır. `--note-language=` temizler. Notları çevirmez.

### Oturum hedefi ve düzenleme sayısı

- `preferences --session-goal on`: oturumun ilk isteğini kısa hedef olarak makinede tutar ve sıkıştırmadan sonra hatırlatır ([ayrıntı](RUNTIME.md#oturum-hedefi)).
- `preferences --receipt-notice on`: Claude Code ve Codex'te tur sonunda düzenlenen dosya sayısını ve ajana giden receipt hatırlatmasını sana da gösterir ([ayrıntı](RUNTIME.md#kayıt-bildirimi-ve-kasa-dışı-iş)).

İkisi de varsayılan kapalıdır.

<a id="hermes-platform-tercihi-hermes-platformsjson"></a>

### Hermes kanalları

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py preferences --hermes-attended-platform slack` | Başında sen varsın |
| `python3 beyin.py preferences --hermes-unattended-platform custom-bot` | Bot kanalı olarak ayarlar |
| `python3 beyin.py preferences --hermes-reset-platforms` | Varsayılana döner |

`a2a`, `cron`, `telegram`, `discord`, `slack`, `whatsapp`, `signal`, `matrix`, `email`, `sms` ve `webhook` varsayılan olarak gözetimsizdir: receipt hatırlatması ve oturum sonu kaydı üretmezler. Kişisel asistanın bunlardan birindeyse gözetimli yap ([ayrıntı](HERMES.md#kanal-ayarı)).

## Ayarlar nerede durur

| Yer | Ayarlar |
|---|---|
| Kasa kökünde, kasayla birlikte taşınır | `.beyin-preferences.json` (profil, bağlam, sır süzgeci), `.beyin-daily-layout.json`, `.beyin-note-language.json`, `.beyin-person-template.json`, `.beyin-exclusions.json`, `.beyin-parts.json` |
| Runtime klasöründe, yalnız bu makine | Öbür bütün ayarlar, `retrieval.json`, `secret-patterns.txt` |

Runtime klasörünün yolunu `python3 beyin.py doctor --json` çıktısındaki `state_location.effective_state` gösterir. Birkaç davranış yalnız ortam değişkeniyle değişir (örneğin `BEYIN_V3_SKIP=1` bütün kancaları kapatır); listesi `preferences --help` sonundadır, etkin olanları `doctor` gösterir. Kurulum, güncelleme ve geri alma bu ayarları değiştirmez. Eski sürüm tanımadığı ayrı ayar dosyalarını yok sayar: örneğin dışladığın klasör yeniden indekslenebilir; yeniden güncelleyince ayar geri gelir.

### Ayar dosyası bozulursa

Bozuk dosya sessizce ezilmez. Geçersiz bir değer verirsen komut hiçbir şey kaydetmez.

- **`.beyin-preferences.json`:** otomatik kasa bağlamı durur ve nedeni söylenir; `doctor` onarım adımını `damaged_files` altında gösterir. Dosyayı düzelt ya da `preferences --profile normal` çalıştır: eskisi `.beyin-preferences.json.invalid-<zaman>` adıyla saklanır. Eski sır süzgeci seçimi okunamazsa açık yazılır. Düzelene kadar not ve receipt yazılabilir, sır süzgeci açık sayılır.
- **Kasadaki öbür dosyalar:** ilgisiz bir ayarı değiştirmeyi engellemezler, `settings_notices` ya da `exclusion_notice` altında adları yazılır; bozuk `.beyin-parts.json` dosyasını yalnız `doctor` gösterir (`damaged_files`). O ayarın kendisini değiştirmek için dosyayı düzelt ya da sil.
- **`parallel-sessions.json`, `context-dedupe.json`, `project-context.json`, `hermes-platforms.json`:** ayarı yeniden vermek onarır; bozuk dosya `.invalid-<zaman>` adıyla saklanır. Hermes'te eski listeler geri gelmez.
- **`secret-patterns.txt`:** süzgeç açıkken okunamazsa komutlar ve otomatik kasa bağlamı durur, hata dosyanın yerini söyler. `note-read` çalışır; `preferences --secret-filter off` da çıkış yoludur.
- **`release-preferences.json`:** sürüm bildirimi kapalı sayılır ve düzeltene kadar **hiçbir tercih değiştirilemez**. Silersen bildirim açık hale döner; kapalı kalsın istiyorsan ardından `--update-notifications off` çalıştır.
- **Öbür runtime ayar dosyaları:** ayar kapalı ya da varsayılan sayılır, ilgili seçenek reddedilir. Düzelt ya da sil. `index.json` için [yukarı bak](#indeks-dışı-klasörler).
