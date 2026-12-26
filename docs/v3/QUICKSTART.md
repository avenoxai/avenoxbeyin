# Komut rehberi

Her komutun ayrıntısı bu sayfadadır; günlük işler için [Günlük komutlar](KOMUTLAR.md) yeter. Komutları vault klasöründe çalıştır, Windows'ta `python3` yerine `py -3` yaz. Kısa liste: `python3 beyin.py --help`, bütün komutlar: `python3 beyin.py --help --tum`, tek komut: `python3 beyin.py recap --help`.

| İstediğin | Komut |
| --- | --- |
| Bugün ne yapıldı, ne bekliyor | `python3 beyin.py recap --human` |
| Notlarda aramak | `python3 beyin.py context "aranacak konu"` |
| Yeni ve değişen notları indekse almak | `python3 beyin.py sync` |
| Yapılan işi kaydetmek | [`receipt`](#receipt) |
| Oturumu toplu kapatmak | [`checkpoint`](#oturum-kontrol-noktası) |
| Bekleyen ve bayatlayan konuları görmek | `python3 beyin.py triage --human` |
| Benzer ve çelişen notları bulmak | `python3 beyin.py audit --human` |
| Sağlık kontrolü | `python3 beyin.py doctor --human` |

Terminalde okunur metin, boruya veya dosyaya yazarken JSON üretilir; `--human` ve `--json` ile seçebilirsin. Hata olursa çıkış kodu sıfır değildir. Boş arama sonucu (`"abstained": true`) hata değildir ve bilginin yanlış olduğunu göstermez.

Kurulum ve güncelleme: [UPDATE.md](UPDATE.md). Not okuma ve düzenleme (`note-read`, `note-edit`): [aynı makinede birden çok ajan](MULTI-MACHINE.md#aynı-makinede-birden-çok-ajan). Tercihler: [PREFERENCES.md](PREFERENCES.md).

## Arama: `context`

```sh
python3 beyin.py context "lansman sorumlusu" --project demo --limit 5
python3 beyin.py context "lansman sorumlusu" --list
python3 beyin.py context "lansman sorumlusu" --no-sync
python3 beyin.py context --file sorgu.json
```

- Aramadan önce yerel indeks tazelenir. `--no-sync` hiçbir şey yazmadan mevcut indeksi okur: yeni notları kaçırabilir, değişmiş veya silinmiş kaynağı yine göstermez. İndeks hiç oluşmadıysa hata verir ve `--jev` ile birlikte kullanılamaz.
- `--limit` varsayılanı 5 (`--list` ile 20), `--budget-chars` varsayılanı 8000'dir. `--status` tekrarlanabilir. `--list` gövde yerine kısa aday listesi verir.
- `--audience internal` (varsayılan) `visibility: private` notları dışarıda bırakır; `public` yalnız herkese açık işaretlileri gösterir. İç notlar yine hassas olabilir.
- `sorgu.json` alanları: `query`, `project`, `audience`, `statuses`, `limit`, `budget_chars`, `share`. JSON alanları komut satırından önce gelir; yalnız `--project` ve `--share` açıkça yazılırsa JSON'u geçer.

<a id="receipt"></a>

## İş kaydı: `receipt`

```sh
python3 beyin.py receipt --event-id toplanti-notu --summary "Toplantı notu yazıldı." --ref knowledge/toplanti.md --harness claude
```

- `--event-id`, `--summary` (ya da UTF-8 `--summary-file DOSYA`) ve en az bir `--ref` gerekir. `--ref` var olan bir vault dosyası olmalı, tekrarlanabilir. Kasa dışı iş için `--ref` yerine `--evidence none --reason "kısa neden"` yaz.
- Aynı kaydı aynı `event_id` ile yeniden göndermek zararsızdır. Aynı kimlikle farklı içerik `event id collision` hatası verir.
- `--link https://...` pull request veya yayımlanmış sayfa ekler. Yalnız http(s) kabul edilir, adres okunmaz, `--ref` yerine geçmez. Kimlik bilgisi veya sır taşıyan bağlantı reddedilir.
- `--session` isteğe bağlıdır. Verdiğin kimlik en çok 64 karakterse ve yalnız ASCII harf, rakam, `_`, `-` içeriyorsa receipt dosyasına olduğu gibi yazılır; değilse 24 karakterlik anahtarı saklanır. Boş değer reddedilir.
- `--harness` verilmezse `codex` sayılır; ortamdaki tek istemci kimliği `CLAUDE_CODE_SESSION_ID` ise ve oturum vermediysen `claude`.
- `--summary` içindeki `\n` satır sonuna çevrilmez.
- JSON ile: `receipt --file receipt.json` (`event_id`, `summary`, `refs`, isteğe bağlı `links`, `session`, `harness`). `--file` diğer kayıt seçenekleriyle birleştirilemez; komut satırındaki `--harness` JSON'dakini geçer.

Kayıt `receipts/` altına bir Markdown dosyası olarak yazılır. `evidence` alanı yalnız yazım gözlemini anlatır, işin doğru yapıldığını göstermez.

### Bir receipt'i unutturmak

Önce bak, sonra uygula. `HASH`, `receipts/` altındaki dosyanın 64 haneli adıdır.

```sh
python3 beyin.py receipt-forget --hash HASH
python3 beyin.py receipt-forget --hash HASH --apply
```

İlk komut hiçbir şey yazmaz; dosyayı, indeks satırını, etkilenebilecek görünümleri ve Git'te izini gösterir (uzak dallar son `fetch` anındaki haliyle). `--apply` dosyayı ve indeks satırlarını siler, üretilen görünümleri yeniler. Elle değiştirilmiş kaynağa dokunmaz. Yarıda kalırsa aynı komutu tekrarla. `view_sync` görünümlerin tamamlanıp tamamlanmadığını söyler.

- Boş `receipts/HASH.forgotten` dosyasını silme ve cihazlar arasında eşitle: aynı kaydın geri gelmesini önler. Başka cihaz kaydı bu dosya yüzünden kaldırırsa bir kez `receipt_forgotten_by_marker` uyarısı verir. Kaydı kimse unutturmadıysa işaret dosyasını silmek yeter; kaynak duruyorsa sonraki `sync` onu yeniden alır.
- Başka cihazda eski kaynak duruyorsa komutu orada da uygula. Eski sürümlü cihazı önce güncelle.
- Bu güvenli silme değildir. Metin kendi notlarında, not sürümlerinde, yedeklerde, arşivlerde ve Git geçmişinde kalabilir.

`receipt-forget-preview --hash HASH` (ya da `--event-id KIMLIK`) yalnız dosya bilgisini ve indeks sayısını gösterir. Kimlik hassassa `--hash` kullan, kabuk geçmişi komutu saklayabilir. `indexed_rows: null` indeksin hiç oluşmadığını, `0` satır bulunmadığını anlatır. `candidate_views_from_index` olası görünümlerdir, metnin orada olduğunun kanıtı değildir.

## Son işler: `recap`

```sh
python3 beyin.py recap --human
python3 beyin.py recap --human --days 7
python3 beyin.py recap --since 2026-09-24 --until 2026-09-24
```

`--human` bugünü (ya da son `--days` yerel günü), bekleyenleri ve ilgi isteyenleri Türkçe gösterir; yalnız yerel indeksi yeniler, vault dosyası değiştirmez. Yakala'da bekleyen kaynakların yalnız sayısını yazar. JSON çıktısı varsayılan olarak bugün dahil son 7 UTC gününü ve en çok 20 kaydı verir (`--days 1..366`, `--limit 1..100`) ve `daily/v3/` görünümlerini de yeniler.

Özetler ajanların kendi kayıtlarıdır, bağımsız doğrulanmış bilgi değildir. Kaynağı silinmiş, gizli ya da güvenilmeyen kayıtta kaynak yolu ve özet gizlenir (`refs_withheld`, `summary_withheld`). Tarihsiz eski kayıtlar tahmin edilmez, `undated_omitted` altında sayılır.

Tarih aralığı:

- `YYYY-MM-DD` bu makinenin yerel günüdür ve `--until` o günün tamamını kapsar. Saat vereceksen `Z` veya fark ekle: `2026-09-24T18:30:00+03:00`.
- Yalnız `--until` verirsen alt sınır yoktur (`from: null`); yalnız `--since` bugüne kadar gelir.
- Bu kipte `timezone` değeri `local` olur ve her kayıt yerel `day` alanını taşır; `created_at` UTC kalır.
- `--days` ile birleşmez. Geçersiz ya da ters aralıkta çıkış kodu 2, ileti stderr'dedir.

İndeks başka bir işlemle kilitliyse `recap`, `history` ve `journey` yaklaşık 10 saniye bekleyip hata verir; tekrar çalıştır veya hiç beklememek için `--no-wait` ekle. `observation list`, `learn --list` ve `audit` ilk `sync` tamamlandıktan sonra bu kilidi beklemez.

## Görevler ve kayıt geçmişi

```sh
python3 beyin.py task-create --file gorev.json
python3 beyin.py task-update --file degisiklik.json
python3 beyin.py history demo-gorev
```

```json
{"source": "tasks/demo-gorev.md", "text": "# Demo\n", "metadata": {"id": "demo-gorev", "status": "active", "owner": "Ada"}}
```

```json
{"id": "demo-gorev", "expected_revision": 1, "changes": {"status": "done"}}
```

`expected_revision` görevin şu anki `revision` değeridir. `revision conflict` alırsan görevi yeniden oku ve değişikliğini ona göre kur. Görev dosyasını elle yeni eklediysen önce `sync` çalıştır, yoksa `task-update` `task not found` der. Alanlar ve sıkı bitirme kuralı: [Görevler](MARKDOWN.md#görevler).

`history` önce eşitler, sonra kaydın sürümlerini sırayla verir: `ingest`, `update` ve kaynak silindiyse `delete`.

`ingest --file kayit.json` tek kaydı ya da listeyi doğrudan indekse ekler. Günlük kullanım için değildir; not yazıp `sync` çalıştırmak yeterlidir. Liste önce bütünüyle denetlenir ama tek işlem değildir: yazma sırasında hata olursa öncekiler kalabilir (`written_ids`). Kaynak var olan, vault'a göreli bir yol olmalıdır; yol, kaydın doğru olduğunu göstermez.

## Bekleyen konular: `triage`

```sh
python3 beyin.py triage --human
python3 beyin.py triage --stale-days 30
```

Gelen kutusunu, açık görevleri, `Threads.md` konularını ve son bilgi notlarını raporlar. Hiçbir dosyayı değiştirmez. Varsayılan eşik 14 gündür. Haftalık özet ve `review_at` bölümleri: [README](README.md#yeniden-bakılacak-notlar).

- **Konular:** aktif bölümlerdeki (Active, Open, Aktif, Açık; `## 🟢 Aktif Konular` da olur) veya sayfa başlığı altındaki `###` başlıkları sayılır. Hiç yoksa üst düzey liste maddeleri ve boş `[ ]` kutular konu sayılır; `[x]` ve iptal edilen `[-]` sayılmaz. Obsidian'da `%%` arasına yazılan yorum okunmaz. Tek bir biçim kullan.
- **Tarih:** başlık ya da gövdedeki en yeni tarih alınır: `2026-12-25`, `25.12.2026` ya da `25 Aralık 2026`. Bu yalnız tarih anmasıdır, **durumun doğrulandığını göstermez**. Tarih yoksa `last_date: null`; dosya tarihi kullanılmaz.
- **Görevler:** kod örnekleri okunmaz; dört boşluk veya sekmeyle girintili satır da örnek sayılır. Bitmiş, iptal ve arşiv durumları açık sayılmaz.
- **Eksik tarama:** bir bölümde `status: partial` veya `unavailable` varsa sayılar tam değildir. Komut yine 0 ile çıkar, önce duruma bak. `status: absent`, `Threads.md` olmadığını söyler. Gizli, güvenilmeyen ve hariç tutulan kaynaklar bilerek atlanır.

## Benzer ve çelişen notlar: `audit`

```sh
python3 beyin.py audit --human
python3 beyin.py audit knowledge/not.md
```

Notları birbirine benzerlik ve olası durum çelişkisi için karşılaştırır, değiştirmez. Bulgular öneridir. Liste `--limit` (varsayılan 20) ile kesilir, o zaman toplam sayı da yazar (`findings_total`). Arşiv ve şablon klasörleri vault taramasında atlanır. Sıralama notun kendi `created`/`updated` tarihinden gelir, dosya tarihinden değil; tarih eşit, geçersiz ya da eksikse durum değişikliği çıkarılmaz.

## Gözlemler: `observation`

Ajanın, kullanıcının bir oturumda gösterdiği eğilimi önce yerelde bekletmesi, ancak kullanıcı onaylarsa nota yazması içindir.

```sh
python3 beyin.py observation add --session OTURUM --type tendency --text "Kısa yanıt sever" --quote "kısa yaz"
python3 beyin.py observation list
python3 beyin.py observation approve KIMLIK --confirm KOD
python3 beyin.py observation reject KIMLIK --reason "yanlış yorum"
```

- `--type`: `tendency`, `reaction` ya da `correction`. `--text` en çok 300, kullanıcının sözü olan `--quote` en çok 500 karakterdir. En çok 50 gözlem bekleyebilir.
- Bekleyenler yalnız bu makinede, state içindeki `observations.jsonl` dosyasındadır; notlara, bağlama veya başka cihaza geçmez. Dosyayı yalnız sen okuyabiliyorsan yazılır. Sır içeren metin reddedilir.
- `KOD`, `list` çıktısındaki `confirm` değeridir. Onay `notes/gozlemler/KIMLIK.md` notunu yazar. Ret yalnız yerel defterde kalır. `list --all` karar verilmişleri de gösterir.
- Verilen karar tersine çevrilemez. Onayı geri çekmek için notta `note-edit` ile `validity: rejected` yaz; not aramadan çıkar.

### Oturum kontrol noktası

`checkpoint` kartı, açık konunun sonraki adımını, öğrenileni ve receipt'i tek çağrıda yazar. Örneği `kontrol.json` olarak kaydet, kaynak yolunu var olan kendi notunla değiştir. Her alan isteğe bağlıdır. Tanınmayan bir alan adı (`body` yerine `text` gibi) ya da metin yerine sayı gelen bir alan hiçbir şey yazmadan hata verir; boş istek de bir şey yazmaz, sonucu `failed` olur ama çıkış kodu 0 kalır.

```json
{
  "card": {"label": "Müşteri görüşmesi", "body": "Toplantı notu doğrulandı."},
  "threads": [{"heading": "Aktif İşler", "next_step": "Toplantı notunu gözden geçir."}],
  "learn": [{"candidate": "Kararı kaynak notuna bağla.", "source": "knowledge/toplanti.md"}],
  "receipt": {"event_id": "toplanti-2026-11-21", "summary": "Toplantı notu doğrulandı.", "refs": ["knowledge/toplanti.md"]}
}
```

```sh
python3 beyin.py checkpoint --file kontrol.json --harness claude --session OTURUM_KIMLIGI --dry-run
python3 beyin.py checkpoint --file kontrol.json --harness claude --session OTURUM_KIMLIGI --json
```

`--dry-run` hiçbir şey yazmaz. `--file -` JSON'u standart girdiden okur.

- **Sonuç:** her adımın durumu `steps` altındadır. `partial` bazı adımların, `failed` hiçbirinin tamamlanmadığını söyler. Aynı istek, oturum kimliği ve `event_id` ile tekrar çalıştırabilirsin; yazılmış adımlar ikinci kez yazılmaz.
- **Oturum:** gerçek kimliği ver; verilmezse desteklenen istemcinin ortam değişkeni kullanılır. Aynı kimlikle sonraki çağrı aynı kartı günceller; karta elle bir satır eklediysen eski kart silinmez, yenisinin altında kalır. Kart başlığında ham kimlik değil, oturum anahtarının ilk sekiz karakteri görünür.
- **`threads`:** başlık tam eşleşmelidir, yoksa yeni konu açılır. Konu kapalı veya bekleyen bir bölümdeyse isteğin hiçbir Threads adımı yazılmaz (`needs_attention`). Var olan metni değiştirmek için `next_step` yerine aynı öğeye `"old": "eski metin", "new": "yeni metin"` yaz. Daha önce yazılıp dosyadan çıkmış bir adım yeniden eklenmez, `threads_not_written` altında döner; hala gerekiyorsa farklı sözcüklerle gönder.
- **Özel kaynak:** receipt ya da `learn` özel bir notu veya aranmayan bir klasörü kaynak gösteriyorsa kart ve Threads yazılmaz (`needs_attention`), çünkü her açılışta düz metin görünürler. O bilgiyi metinden çıkar, kartı o kaynağı içermeyen ayrı bir istekle gönder.
- **`learn`:** `source` verilirse görünür bir vault dosyası olmalıdır. Aynı çağrıdaki receipt, bu çağrıda eklenen adayı sonuçlandırmaz.
- **`chat_trace`:** kısa bir metindir ve [sohbet izi](CHAT-TRACE.md) açık değilse hata verir.
- **Sıkıştırma:** kart ve Threads yazıldıktan sonra dosya sınırı aşarsa eski kayıtlar arşive taşınır; bu çağrının kartı canlı dosyada kalır. Taşınacak eski kayıt yoksa `steps.compact` `needs_rewrite`, sonuç `partial` olur. Ayrıntı: [boyut sınırı ve arşivleme](COMPANION-PARITY.md#boyut-sınırı-ve-arşivleme-96).

<a id="install-lifecycle-adapters"></a>

## İstemci bağlantılarını kurma

```sh
python3 scripts/install_v3.py --vault "/tam/yol/Beynim"
```

Kurucu Claude Code, Codex, Antigravity, Kiro, Hermes, OpenCode, OMP ve Pi bağlantılarını vault'a yazar. Servis kurmaz, hesap bağlamaz, model çağırmaz, genel ayarları değiştirmez. Tekrar çalıştırmak güvenlidir. İstemediğin parça için `--exclude-component launchers` gibi tekrarlanabilir seçenek ver ([adlar](PREFERENCES.md#bileşen-ve-skill-hariç-tutma-susturma)).

`AGENTS.md` içine sınırları işaretli bir blok ekler. `CLAUDE.md` yoksa tek satır `@AGENTS.md` ile oluşturur; `CLAUDE.md` onu zaten içeri alıyorsa dokunmaz, almıyorsa aynı bloğu ona da yazar. Bloğun dışındaki metnin senindir, güncelleme ve kaldırmada kalır.

Sonra vault'u istemcide aç, onayını ver ve yeni oturum başlat:

| İstemci | Bir kez yap |
| --- | --- |
| Claude Code | Yeni oturum aç. |
| Codex | Terminalde `/hooks`, masaüstünde `Settings > Hooks` içinde tanımları incele ve güven. |
| Antigravity | Vault klasörüne güven. Terminalde `--add-dir` ver (aşağıda). |
| Kiro | Agent Hooks paneli veya CLI `/hooks` ([KIRO.md](KIRO.md)). |
| Hermes | Eklentiyi bağla ve etkinleştir ([HERMES.md](HERMES.md)). |
| Pi | Proje güvenini onayla ([PI.md](PI.md)). |
| OpenCode, OMP | Vault klasöründe yeni oturum aç ([OPENCODE.md](OPENCODE.md), [OMP.md](OMP.md)). |

Antigravity'yi terminalde yalnız klasörün içinden başlatmak yetmeyebilir; klasörü açıkça ver:

```text
agy --add-dir "/tam/yol/Beynim" -p "Araç kullanmadan, verilen Beyin bağlamını özetle."
```

Dosyaların diskte olması istemcinin bağlamı aldığını kanıtlamaz. `doctor` gerçek oturum gözleyince bunu gösterir. Vault dışındaki projeler için: [Kapı](KAPI.md). Kaldırma: [Tam kaldırma](UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et).

### Kancalar ne yapar?

- Yalnız olay bilgisini kuyruğa alır; istem veya konuşma metnini saklamaz. Sürekli çalışan servis yoktur, bütün istemciler kapalıyken indeks tazelenmez.
- Bağlam vermeden önce eşitlemeyi en fazla 1,5 saniye bekler. Yetişmezse önceki indeksi okur ve bunu belirtir; indeks hiç yoksa yalnız beklemede olduğunu yazar.
- İşçi başarısız olursa olay kuyrukta kalır, sonraki olay yeniden dener. `doctor` bekleyen sayısını ve son sonucu gösterir.
- State'e yazamayan istemci (sandbox) mevcut indeksten yanıt alır ve eşitleme yapılamadığını bildirir. Klasörü hiç açamıyorsa: [sandbox notu](UPDATE.md#sandbox-içindeki-istemci-state-klasörünü-listeleyemiyorsa-1680).

**Bir alt ajan veya başsız çalıştırmada kapatmak için** o süreçte `BEYIN_V3_SKIP=1` ayarla: olay yazılmaz, bağlam verilmez. Codex 0.180.0'ın etkileşimli ekranı kancaları ortak bir arka plan sürecinde çalıştırır ve bu değişkeni görmez; `codex exec` ya da `codex --no-daemon` kullan. Yalnız `1` geçerlidir; `0`, `true` veya boş değer kancaları kapatmaz. Alt süreçlere geçtiği için kabuk profiline yazma, ana oturumu da susturur. Çevrimdışı testlerde `BEYIN_V3_NO_SPAWN=1` arka plan işçisini başlatmaz; günlük kullanımda ayarlama.

## Beceriler

```sh
python3 beyin.py skill-sync
python3 beyin.py skill-import --source "/seçtiğin/beceri-klasörü"
```

Ortak yer `.agents/skills/`; Claude ve Kiro kendi klasörlerinde karşılığını görür (macOS/Linux'ta bağlantı, Windows'ta kopya). `skill-import` yalnız verdiğin klasörü alır, bilgisayarını taramaz.

- İki kopya farklı değiştiyse hiçbiri ezilmez, `conflicts` altında görünür. Bu, not eşitlemesini durdurmaz.
- `sync` kopyaları yenilemez; bunu kasada açılan oturumun kancaları ve `skill-sync` yapar. O zamana kadar `doctor`, tek yerde düzenlenen beceriyi `skill_copies_behind` altında bilgi olarak gösterir.
- Beceriyi silmek için **üç klasörden de** sil (`.agents/skills`, `.claude/skills`, `.kiro/skills`), sonra `skill-sync` çalıştır; boşa düşen bağlantıları da kaldırır. Yalnız birinden silmek çakışma sayılır.
- Resmi beceriye kendi kuralını eklemek: [`.agents/skills-local`](UPDATE.md#neler-değişir).

## `doctor` neleri denetler?

- `instruction_references`: `AGENTS.md`, `CLAUDE.md`, `Kurallar.md` ve beceri dosyalarında vault içinde karşılığı olmayan `[[bağlantı]]` ve Markdown bağlantıları. Kod örnekleri ve adresler atlanır. `status: unavailable` ise denetim tamamlanmamıştır.
- `global_bridge_paths`: vault taşındıktan sonra eski yolda kalan ya da silinmiş bir Python'u çağıran (`python_missing`) genel köprüler. Köprüyü yeniden kur ([Genel köprü](GLOBAL-BRIDGE.md#vaultun-yeri-değiştiğinde)). `hook-reconcile` yalnız vault içindeki kancaları onarır.
- `skill_conflicts`, `skill_copies_behind`, `skill_unmanaged`: beceri çakışmaları, kopyası eski kalmış beceriler ve beceri olmayan komşu klasörler.
- `state_location`: yerel veritabanının yeri ([State dizinini taşımak](UPDATE.md#state-dizinini-taşımak)).

## Depodan, kurulum yapmadan çalıştırma

Geliştirme için kaynak CLI depo kökünden doğrudan çalışır. `--vault` ve `--state` komuttan önce yazılır:

```sh
python3 scripts/beyin_v3.py --vault "/tam/yol/Deneme" --state "/tmp/beyin-state" init
python3 scripts/beyin_v3.py --vault "/tam/yol/Deneme" --state "/tmp/beyin-state" sync
```

Vault var olmalı, state vault dışında ve eşitlenmeyen bir yerde olmalıdır. `init` kanca kurmaz. Varsayılan state klasörü, vault yoluna göre ayrılır:

| Platform | Konum |
| --- | --- |
| macOS | `~/Library/Application Support/beyin-v3` |
| Linux | `$XDG_STATE_HOME/beyin-v3` ya da `~/.local/state/beyin-v3` |
| Windows | `%LOCALAPPDATA%\beyin-v3` |

Veritabanı vault'un tam yoluna bağlıdır, taşınan vault'ta açılmaz: [vault'u taşımak](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak).

Çıktıyı betikle okuyorsan hata JSON'unu UTF-8 olarak çöz (`subprocess.run(..., encoding="utf-8")`); hatalarda Türkçe karakterler olduğu gibi yazılır, başarılı JSON ise `\u015f` gibi ASCII kaçışlar kullanır. Motorun sınırları ve ölçülen davranışı: [test sözleşmesi](SEMANTIC-TEST-CONTRACT.md).
