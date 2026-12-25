# Parça sözleşmesi

Beyin'in kasaya dokunan her işi, adı ve sınırı olan bir **parçadır**. Kendi düzeni olan bir kasada bir
parçayı kapatabilir ya da işini kendi betiğinize devredebilirsiniz. Ayar yapmayan kullanıcı için
bir şey değişmez: ayarsız kurulum tam kurulumdur.

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py parts --human` | Her parça açık mı, hangi ayarla kapanır |
| `python3 beyin.py --json parts` | Aynı liste, kasadaki yollarla |

Kapatmanın iki yolu vardır:

- Skill, adaptör, başlatıcı, Antigravity kancası ve kural bloğu:
  `beyin.py preferences --exclude-component AD` ([PREFERENCES.md](PREFERENCES.md#bileşen-ve-skill-hariç-tutma-susturma)).
- Kanca kayıtları, companion, kişi şablonu, skill eşitleme ve receipt kapısı: kasa kökündeki
  [`.beyin-parts.json`](#beyin-partsjson).

`parts` yalnız okur ve kurulu hali değil ayarı gösterir. Hariç tutma bir sonraki kurulumda ya da
daha yeni bir sürüme güncellerken uygulanır; o zamana kadar bekleyen farkı `doctor` `pending_exclusions` alanında verir.

## Parçalar

<!-- parts-table:start -->
| Kimlik | Tür | Kasada dokunduğu yer | Anahtar |
| --- | --- | --- | --- |
| `core/runtime` | core | `.claude/scripts/beyin_v3*.py`, `beyin.py`, `.beyin-runtime.json`, `.beyin-version`, aşağıdaki kök ayarları | yok (çekirdek) |
| `core/note-lock` | core | `.beyin-note-write/` | yok (çekirdek) |
| `hooks/claude` | region | `.claude/settings.local.json`, `.claude/settings.json` (yalnız varsa) | .beyin-parts.json |
| `hooks/codex` | region | `.codex/hooks.json`, `.codex/config.toml` | .beyin-parts.json |
| `harnesses/antigravity` | region | `.agents/hooks.json` | hariç tutma: harnesses/antigravity |
| `adapters/hermes` | files | `.claude/hermes-plugin/`, `.claude/hermes-compat/`, `.claude/scripts/beyin_v3_hermes_compat.py` | hariç tutma: adapters/hermes (ya da adapters) |
| `adapters/kiro` | files | `.kiro/hooks/beyin-v3.json` | hariç tutma: adapters/kiro (ya da adapters) |
| `adapters/omp` | files | `.omp/hooks/` | hariç tutma: adapters/omp (ya da adapters) |
| `adapters/opencode` | files | `.opencode/plugins/` | hariç tutma: adapters/opencode (ya da adapters) |
| `adapters/pi` | files | `.pi/extensions/beyin-v3.ts` | hariç tutma: yalnız adapters grubuyla |
| `launchers` | files | `Beyni Güncelle.command` (macOS), `Beyni Güncelle.sh` ve `.desktop` (Linux), `Beyni Guncelle.cmd` (Windows) | hariç tutma: launchers |
| `agents_block` | region | `AGENTS.md`, `CLAUDE.md` | hariç tutma: agents_block |
| `skills/beyin` | files | üç skill kökünde `beyin/` | hariç tutma: skills/beyin (ya da skills) |
| `skills/beyin-doktor` | files | üç skill kökünde `beyin-doktor/` | hariç tutma: skills/beyin-doktor (ya da skills) |
| `skills/beyin-guncelle` | files | üç skill kökünde `beyin-guncelle/` | hariç tutma: skills/beyin-guncelle (ya da skills) |
| `skills/beyin-kontrol` | files | üç skill kökünde `beyin-kontrol/` | hariç tutma: yalnız skills grubuyla |
| `skills/veri-cek` | files | üç skill kökünde `veri-cek/` | hariç tutma: yalnız skills grubuyla |
| `seed/person-template` | seed | `📋 Templates/Kisi.md` | .beyin-parts.json ve preferences --person-template |
| `seed/companion` | seed | `🔮 850-Companion/` altında altı başlangıç notu | .beyin-parts.json |
| `jobs/skill-mirror` | job | üç skill kökü (`.agents/skills/`, `.claude/skills/`, `.kiro/skills/`) ve yanlarındaki `.skill-backups/` klasörleri | .beyin-parts.json |
| `jobs/receipt-gate` | job | `daily/v3/` ve `knowledge/v3/outcomes.md` (ürün görünümleri) | .beyin-parts.json |
| `legacy/v2-runners` | files | `.claude/hooks/` altında dört eski kanca betiği (`.sh`, `.ps1`), `.claude/scripts/flush.py`, `compile.py` | yok (V2 göçü) |
<!-- parts-table:end -->

`adapters` ve `skills` grup adlarıdır: altlarındaki bütün parçaları birlikte kapatırlar. Üç skill
kökü `.agents/skills/`, `.claude/skills/` ve `.kiro/skills/` klasörleridir.

| Tür | Anlamı |
| --- | --- |
| `core` | Çekirdek. Kapatılamaz ve devralınamaz: indeks, kapsam ve yazma kuralları tek uygulamada kalır. |
| `files` | Kasada kendi dosyaları olan parça. |
| `region` | Kullanıcının dosyası içinde Beyin'e ait bölge. Dosyanın kalanı kullanıcınındır. |
| `seed` | Başlangıç içeriği. Var olan dosya değiştirilmez. Silinen kişi şablonu sonraki kurulumda geri gelir; companion notları yalnız ilk kez yazılır, sonradan silineni Beyin geri getirmez (yedekten alın). |
| `job` | Kanca ya da arka plan işçisinin koştuğu, kasaya yazan iş. |

- **Alan, sahiplik değildir.** Tablo bir parçanın yazdığı yeri gösterir; oradaki her dosyanın Beyin'e
  ait olduğunu söylemez ve bir silme listesi değildir. Silme ve üstüne yazma kararı kurulum
  manifestindeki dosya özetleriyle verilir.
- **`jobs/skill-mirror`** başlangıç skill'leri dışında köklerdeki her skill'i, sizinkileri de, üç kök
  arasında eşitler. `skills` grubunu kapatmak bunu durdurmaz. Bağ kuramadığı yerde (Windows'ta her
  zaman) kopyalar ve kökün yanına `.skill-backups/` açar.
- **`seed/companion`** notları varsayılan klasöre, kasada adı ya da içeriğiyle tanınan başka bir
  companion klasörü varsa oraya yazar. Kayıt yalnız varsayılan yeri bilir; gerçek yer durum
  klasöründeki `companion-bootstrap.json` içindedir. Birden çok aday arasından elle klasör seçme
  ayarı yoktur.
- **`jobs/receipt-gate`** için kayıtta varsayılan görünüm yolları vardır. `flat` günlük düzeninde
  yazılan `daily/YYYY-MM-DD.md` insan notu da olabildiği için parçaya bağlanmaz.
- **`legacy/v2-runners`**, V2'den geçişte değiştirilmemiş eski betiklerin yerine yazılan emekli
  taslaklardır. Değiştirilmiş betik yalnız kurucuya `--accept-customized-legacy` verilirse yeniden
  yazılır, `--keep-customized-legacy` ile kalır.
- **`core/runtime`** kök ayarları: `.beyin-exclusions.json`, `.beyin-parts.json`,
  `.beyin-preferences.json`, `.beyin-person-template.json`, `.beyin-daily-layout.json`,
  `.beyin-note-language.json`, `.beyin-projects.json`, `.beyin-workspaces.json` ve `.beyin-remote.json`.
  Kaldırma (`--uninstall`) bu kullanıcı kararlarını yerinde bırakır. `core/note-lock` dizinini yalnız içinde
  kilitten başka bir şey yoksa siler; not yedeği varsa ya da o anda bir not yazılıyorsa dizin kalır.

**Yol nasıl eşleşir** (`beyin_v3_parts.owners`). Kayıt girdisi ya tam dosya adıdır, ya `/` ile biten
klasördür ya da `*` içeren desendir (`*` tek adın içinde kalır). Dosya girdisi önek değildir:
`AGENTS.md.bak` kullanıcınındır. Birden çok girdi uyarsa en uzunu kazanır:
`.claude/scripts/beyin_v3_hermes_compat.py` çekirdeğin değil Hermes adaptörünündür. Hiçbirine uymayan
yol kullanıcınındır. Eşleşme büyük-küçük harfe duyarlıdır; duyarsız bir dosya sisteminde kurucunun
yazdığı küçük harfli `agents.md` kayıtta kullanıcının görünür (bilinen sınır).

## Durumlar

| Durum | Kurucu ve güncelleme | Doctor |
| --- | --- | --- |
| açık (`on`) | Kurar ve günceller. | Silinen ya da bozulan yönetilen dosyayı ve `Kurallar-Detay.md` dışındaki eksik companion notlarını bildirir. Silinen ya da boşaltılan kanca kaydını (Claude, Codex, Antigravity) o istemcide daha önce olay gözlendiyse bildirir. Silinen kişi şablonunu bildirmez. |
| kapalı (`off`) | Yazmaz. Önceden kurduğu ve değişmemiş dosyayı kaldırır, değiştirdiğiniz dosyayı bırakır (`AGENTS.md` ve `CLAUDE.md` içinden yalnız Beyin bloğunu çıkarır). `seed` ve `job` parçalarında var olan dosyaya dokunmaz. | Hata saymaz. Hariç tutulan adları, kapalı kanca kayıtlarını ve kapalı receipt kapısını bilgi olarak yazar; kapalı companion, kişi şablonu ve skill eşitleme için satır yazmaz. |
| devralındı (`replaced`, yalnız `hooks/claude` ve `hooks/codex`) | Yazmaz, kaldırmaz, karşılaştırmaz. | Hata saymaz, uygulamanızı denetlemez. |
| bilinmiyor | `.beyin-parts.json` okunamıyor ya da değer tanınmıyorsa parça [bekler](#beklemede). `.beyin-exclusions.json` ya da `.beyin-person-template.json` bozuksa kurulum durur (kişi şablonu `.beyin-parts.json` ile kapalıysa ikincisi durdurmaz). | Bozuk dosyayı bildirir. |

Bu ayar kurulum kapsamıdır: kasaya aittir ve kasayla eşitlenir. Yakala ya da zamanlanmış denetim gibi
isteğe bağlı özellikler ise bilgisayara özeldir ve durum klasöründeki kendi ayarlarıyla açılıp kapanır.

## `.beyin-parts.json`

Kasa köküne elle yazdığınız dosya. Beyin onu tek durumda yazar: gizli dosyaları silinmiş bir kasa kurucuyla
onarılırken bu dosya da yoksa, kurulum kaydında kapalı görünen istemci kancaları (`hooks/claude`, `hooks/codex`)
yeniden açılmasın diye. Öbür parçaların kararını kayıt tutmaz; onları yeniden yazın.

```json
{"version": 1, "parts": {"seed/person-template": "off", "seed/companion": "off", "jobs/skill-mirror": "off"}}
```

Değerler `on` ve `off`; kanca kayıtlarında ayrıca `replaced`. Dosyada olmayan parça açıktır.
Kanca kaydı ve kişi şablonu kararı bir sonraki kurulum ya da güncellemede, companion ve skill eşitleme
kararı ayrıca bir sonraki kanca işçisi turunda, receipt kapısı bir sonraki kanca olayında uygulanır.
Kapatmak silmez: önceki notlar ve skill kopyaları yerinde kalır.

- **`seed/person-template`** kapalıysa `📋 Templates/Kisi.md` yazılmaz; açıkken silinen şablon bir
  sonraki kurulumda geri gelir. `preferences --person-template off` da geçerlidir: şablonun yazılması
  için iki ayar da izin vermelidir.
- **`seed/companion`** kapalıysa başlangıç notları yazılmaz ve hiçbir klasör companion sayılmaz: açılış
  ve sıkıştırma sonrası devir kartı, düzenleme uyarıları, doctor, triage, recap, journey, talimat
  bağlantıları ve web envanteri onu kullanmaz, `companion-compact` taşıma yapmaz. Yönetilen talimat
  bloğu ve ürün skill'leri bir sonraki kurulumda değişir. Notlar indeksten çıkmaz.
- **`jobs/skill-mirror`** kapalıysa işçi kopyalamaz, bağ kurmaz, `.skill-backups/` açmaz.
  `beyin.py skill-sync` yazmadan kapalı olduğunu söyler, `beyin.py skill-import` yazmadan hata verir:
  skill klasörünü elle kopyalayın ya da parçayı açın. `skill-import --plan` bu engeli göstermez.
- **`hooks/claude`**, **`hooks/codex`**: [Kanca kayıtları](#kanca-kayıtları).
- **`jobs/receipt-gate`**: [Receipt kapısını devretmek](#receipt-kapısını-devretmek).

Tanınmayan parça adı ve üst düzey anahtar yok sayılır. Hariç tutma adları, çekirdek ve bu dosyayla
kapanmayan parçalar da yok sayılır; `parts` bunları nedeniyle listeler.

**Rollback sınırı.** Bu dosyayı tanımayan bir sürüme dönülürse o sürüm bütün parçaları açık sayar ve
yeniden kurabilir. Dosya silinmez; yeniden güncelleyince kararlar geri gelir.

### Beklemede

Beyin ne istediğinizi okuyamazsa parçayı açmaz, bekletir:

- Bozuk dosya bu dosyanın yönettiği altı parçayı bekletir: boş ya da geçersiz JSON veya UTF-8, nesne
  olmayan içerik ya da `parts`, iki kez yazılmış anahtar, sembolik bağ, klasör, okunamayan ya da
  64 KB'tan büyük dosya, git çakışma işaretli dosya.
- Bilinen bir parçanın desteklemediği değer (yazım hatası, `false`, `seed/companion` için `replaced`)
  yalnız o parçayı bekletir. Daha yeni bir sürümün yazdığı değer de böyledir.

Bekleyen parça yazılmaz, mevcut kanca kayıtları bulunduğu gibi kalır, indeks eşitlemesi sürer.
`skill-sync` ve `skill-import` yazmadan hata verir. `parts` parçayı `bilinmiyor` gösterir ve nedenini
yazar, `doctor` durumu `needs_attention` olur, kurulum çıktısında `companion` `held` görünür. Dosyayı
düzeltip `beyin.py doctor` çalıştırın. Dosyayı silmek içindeki kararları kaldırır, parçalar açılır.

Oturum açılışı da bekleyen kararların adlarını bir kez bildirir (Claude ve Codex'te ayrıca
`systemMessage`). Bilinçli `off` ve `replaced` uyarı üretmez. Kancayı devraldıysanız bu uyarı gelmeyebilir.

Yarım kalmış bir güncellemede dosya okuyucusu yüklenemezse, `.beyin-parts.json` bulunan kasada işçi
companion, skill eşitleme ve receipt kapısını atlar.

### Kanca kayıtları

Örneğin Claude için kendi dağıtıcınızı kullanıp Codex kaydını kapatın:

```json
{"version": 1, "parts": {"hooks/claude": "replaced", "hooks/codex": "off"}}
```

Önce `python3 scripts/install_v3.py --vault KASA --state DURUM --plan` çalıştırın
(yeni bir sürüm varsa `python3 beyin.py update --plan` da olur): `hook_ownership` her istemcinin durumunu ve dosya başına
yapılacak işi gösterir (`register`, `clean_legacy`, `enable`, `retire`, `skip`). `skip` görünen dosyaya
yazılmaz.

Kurulu sürüm zaten güncelse `update` ve `update --plan` `noop` döner; bekleyen kanca, kişi şablonu ve
hariç tutma kararını uygulamaz. O durumda aynı sürümün paketindeki `scripts/install_v3.py` dosyasını
aynı kasa ve durum yoluyla yeniden çalıştırın.

- **`replaced`**. Claude'un iki ayar dosyasını ya da Codex'in kanca dosyasını ve `config.toml` dosyasını
  siz yönetirsiniz. Önceden eklenmiş Beyin kaydı **kalır ve çalışır**: çift çağrıyı önlemek için onu
  kendi dağıtıcınızla değiştirin ya da önce `off` uygulayın. Kalan kaydı `--plan`
  (`hook_ownership.<parça>.registered`), `doctor` (`hook_registrations_left`) ve `--uninstall`
  sonucu gösterir. Kaldırma bu dosyaya dokunmaz; çalıştırıcı silindiği için girdiyi siz kaldırın.
  Kurulum kaydı kanıt olarak saklanır (`retained_hooks`), sonradan seçilen `off` onu kaldırabilir.
- **`off`**. Yeni kayıt eklenmez, doğrulanabilen eski kayıt kaldırılır (`retire`). Dosya kurulumdan
  sonra değişmediyse özgün baytları geri gelir; değiştiyse yalnız Beyin girdileri çıkarılır ve JSON
  biçimi değişebilir. Özgün dosyada Beyin'in eski bir kaydı varsa o da geri konmaz. Sahipliği
  doğrulanamayan dosya (örneğin sarılmış komut) ve sizin `-EncodedCommand` dağıtıcınız olduğu gibi
  kalır (`preserved_excluded`).
- **`on`**. Altı olaya birer grup eklenir, Claude'un varsa ortak ayarından eski kayıtlar temizlenir,
  Codex'te kancalar etkinleştirilir. Kaydın yerini ve pozitif tam sayı zaman aşımını değiştirebilirsiniz;
  güncelleme korur. Komutu sarmak, silmek ya da eşleştiriciyi değiştirmek çakışmadır ve kurulum
  yazmadan durur. Kendi komutunuz için `replaced` seçin.
  Kayıt dosyadan silindiyse (örneğin izinleri sıfırlarken) `python3 beyin.py hook-reconcile` Claude ve Codex
  girdilerini geri ekler. Dosyadaki öteki ayarlar kalır, önceki hali yanına `.bak` olarak yazılır.

Rollback kapalı, devralınmış ya da bekleyen istemcinin dosyalarını geri yazmaz. Yarıda kalan bir işlem
sürerken istemcinin kararı değiştiyse o istemcinin dosyalarına yazılmaz; kaldırma `on` ya da `off`
istemcide Beyin kaydını yine çıkarır. Bu ayar sistem genelindeki kayıtları ve diğer istemcileri
kapsamaz: Antigravity, Kiro, OMP, OpenCode ve Pi [hariç tutma](#parçalar) adlarıyla kapanır.

### Receipt kapısını devretmek

Kasanın kendi iş kaydı ve Stop kancası varsa:

```json
{"version": 1, "parts": {"jobs/receipt-gate": "off"}}
```

Yeniden kurulum gerekmez. Beyin öbür motorun kayıtlarını aramaz, yorumlamaz ve kancanızı sınamaz.
`beyin.py receipt` ile elle kayıt göndermek açık kalır.

| Yer | Kapalıyken |
| --- | --- |
| Kancalar ve global köprü | Düzenleme işareti açılmaz. Stop receipt ya da öğrenim için durdurmaz, bekleyen hatırlatma teslim edilmez. |
| Bildirimler | Receipt bildirimi ve tur sayacı, receipt isteyen bağlam doluluk uyarısı, Hermes'in 15 mesajlık hatırlatması ve açılıştaki bağlantısız öğrenim uyarısı susar. |
| İşçi ve eşitleme | Kontrol noktası, `receipt-gaps.json`, günlük receipt görünümü (`flat` düzeninde de) ve `knowledge/v3/outcomes.md` üretilmez; mevcut görünümler kalır. Kapalı dönemin olayları yeniden açınca da sayılmaz. |
| Doctor | Kapalı parçayı bilgi olarak yazar. `potential_missing_receipts` ve `receipt_coverage` `null` olur. |
| Ajan talimatları | Oturum açılışı ajana ürün receipt adımlarını atlamasını söyler. Yönetilen AGENTS.md bloğu bir sonraki kurulum ya da güncellemede aynı cümleyi taşır. Skill metinleri değişmez: kanca devralınmış ve `agents_block` kapalıysa hala receipt isteyebilirler. |

Olay kuyruğu, yazma günlüğü, `[kaydetme]` tercihi, alınmış receipt'ler ve son kayıt bağlamı korunur.
Açmak için `on` yazın ya da girdiyi silin; eski işaretçiler silinmediği için aynı oturumda yeniden
etkili olabilir. Dosya beklemedeyken kapı da bekler: kendi kancanız yoksa o sürede otomatik kontrol
yoktur, gerekirse elle kayıt gönderin.

`BEYIN_V3_NO_RECEIPT_REMINDER=1` yalnız o sürecin hatırlatmasını susturur; sayımı ve görünümleri
kapatmaz, `on` onu geçersiz kılmaz. Kapı kapalı ya da beklemedeyken `BEYIN_V3_RECEIPT_REMINDER=context`
dahil hiçbir hatırlatma tercihi kapıyı açmaz.

**Oturumda bir kez.** Bekleyen karar uyarısı ve istem bağlamı süre sınırını aştığında gelen uyarı, geçerli
bir oturum kimliği ve yazılabilir durum klasörü varsa oturum başına bir kez verilir. Oturum teslim kaydı
silinir ya da süresi dolarsa tekrar gelebilir.

## Dağıtıcıdan istem bağlamı alma

Kancaları devraldıysanız kendi dağıtıcınızdan kasa kökünde şunu çağırın:

```sh
printf '%s\n' '{"hook_event_name":"UserPromptSubmit","prompt":"Turnusol feneri","session_id":"abc"}' |
  python3 beyin.py hook run prompt-context --harness claude --budget-ms 800
```

Standart girdi tek bir UTF-8 JSON nesnesidir (en çok 1 MiB); yazıp akışı kapatın. `prompt` metin ya da
metin bloklarıdır. Olay adı verilirse `UserPromptSubmit` olmalıdır. `session_id`, `project` ve `cwd`
isteğe bağlıdır. Yanıt örneği (süre bitmiş):

```json
{"contract_version":1,"elapsed_ms":18.2,"timed_out":true,"context":"","truncated":false}
```

- **Çıkış kodu 0:** `contract_version` 1 ise dolu `context` alanını kaynak verisi olarak iletin.
  `truncated`, metnin kısaltıldığını ya da kaynak atlandığını bildirir. Bozuk olay, kapalı istem
  bağlamı, `no_memory: true`, `[kaydetme]`, okunamayan indeks ve sonuç bulunmaması boş metin verir.
- **2** komut kullanımı, **1** kurulum ya da çalıştırma hatasıdır; standart çıktı boştur. Hata,
  bilinmeyen sürüm ya da okunamayan yanıtta oturumu sürdürün.
- **Süre:** `--budget-ms` (tam sayı) ile 3800 ms'nin küçüğü uygulanır. Dolarsa `timed_out` doğru, metin
  boştur. Python açılışı ve kapanışı ölçümün dışındadır; kesin sınır için süreci kendiniz de zaman
  aşımıyla çağırın.
- **Yan etki yok:** kasaya ve durum klasörüne yazmaz, eşitlemez, işçi başlatmaz, Jev çağırmaz, receipt
  hatırlatmaz. Oturum özeti, teslim kaydı ve istemciye özel yanıt zarfı da yoktur.

### Pasaj önbelleğini ve indeksi güncel tutmak

Bütün istemcilerin kancaları `replaced` ya da `off` iken pasaj önbelleğini (durum klasöründe
`passages.sqlite3`) kimse kurmaz; `hook run prompt-context` indeksi de güncellemez. Önbellek yokken büyük kasada istem bağlamı süreye sığmaz ve her çağrıda boş döner.
Arka planda şunu çalıştırın:

```sh
python3 beyin.py sync --passages
```

- **Ne zaman:** kurulum ve güncellemeden sonra bir kez, sonra notlar değiştikçe. Önce düz `sync` gibi
  indeksi günceller, sonra önbelleği tamamlar.
- **Düz `sync` önbelleğe dokunmaz.** Değişen notların pasajları bir sonraki `--passages` çalışmasına
  kadar her istemde yeniden hesaplanır; değişiklik çoksa iş yine boş dönebilir.
- **Maliyet:** yalnız değişen notların satırlarını yazar, boyut sınırı yoktur. 8.000 notluk sentetik bir
  kasada ilk çalışma yaklaşık 20 saniye, değişmemiş kasada 2 saniye sürdü. Hazır önbellekle istem işi
  yaklaşık 0,9 saniye sürdü; 800 ms bütçe yetmedi. Kısa bütçe için indeks kapsamını daraltın
  ([PREFERENCES.md](PREFERENCES.md), `index.json`).
- **Kesilirse** ilerleme beş saniyelik adımlarla kayıtlıdır, sonraki çalışma kaldığı yerden sürer.
- **Sonuç:** `passages.status` `complete` ise hazırdır. `pending` önbelleğin tamamlanamadığını bildirir:
  durum klasörü yazılamıyor, disk dolu, başka bir süreç dosyayı kullanıyor ya da bir güncelleme yarım
  kalmış. Nedeni giderip biraz sonra yeniden deneyin. `error` beklenmeyen hatadır; indeks yine günceldir.
- **Kapsam:** önbellek `project` vermeyen istemler için tamamlanır. `project` veren istemler aynı
  pasajları kullanır, kelime sıklıklarını her çağrıda yeniden sayar.

## Birlikte yaşama kuralları

- **Klasör düzeni.** Arama, indeks ve bağlam belli bir klasör düzeni beklemez. Her zaman atlananlar:
  nokta ile başlayan klasör ve dosyalar; `node_modules`, `receipts`, `__pycache__`; kasa sınıfı adlar
  (`Kasa`, `Şifreler`, `Özel`, `Private` gibi); kural dosyaları (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`,
  `SKILL.md` gibi); `setup-` ile başlayan dosyalar; eşitleme servislerinin çakışma kopyaları. Ek adlar
  `index.json` ile dışlanır ([PREFERENCES.md](PREFERENCES.md)). Parça kapatmak gizlilik kapsamını
  değiştirmez.
- **Başka araçların kancaları.** Kurulum onları korur, kendi grubunu ekler, kaldırırken yalnız onu
  çıkarır. Beyin'in de kancası olan olaydaki yabancı kancayı `--plan` (`diger_hooklar`) ve `doctor`
  (`katman.diger_hooklar`) dosya, olay ve betik adıyla bilgi olarak gösterir; argümanlar gösterilmez.
  Öbür kanca da bir hafıza motoruysa bağlam iki kez eklenir ve Stop iki kez durur: kaydı `replaced` ya
  da `off` yapın.
- **Kural dosyaları.** `agents_block` kapalıyken Beyin `AGENTS.md` ve `CLAUDE.md` dosyalarına blok
  eklemez; var olan bloğu bir kez kaldırır.
  Oturum bağlamı yine de bu bloğa atıf yapabilir (bilinen eksik).
- **Aynı adlı skill.** Kendi `beyin-kontrol` ya da `veri-cek` skill'iniz korunur. `beyin`,
  `beyin-doktor` ya da `beyin-guncelle` yerinde sizin dosyanız varsa ilk kurulum çakışma bildirir ve
  hiçbir şey yazmadan durur.

## Yalnız bağlan

Kasaya hiçbir dosya yazmadan, kancalara ve kural dosyalarına dokunmadan indeks, arama ve bağlam almak için
ürün deposundan kurulumsuz çalıştırın:

```sh
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" init
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" sync
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" context "..."
```

Bu yol kanca, güncelleme ve rollback sunmaz.

<a id="dış-parçalar"></a>
Dışarıdan gelen skill ve paketler: [DIS-PARCALAR.md](DIS-PARCALAR.md).

## Değişmezler

Katkıcılar için. Kasaya yazan her değişiklik bu kurallara uyar. Numaraları testler anar, değiştirmeyin.
"Hedef" yazan madde henüz her parçada geçerli değildir.

1. **Ayarsız kurulum aynıdır.** Parça ayarı olmayan kasada yazılan dosyalar, kanca girdileri ve çıktılar
   önceki sürümle aynıdır. `tests/v3_hook_previous_release_test.py` bunu `PREVIOUS` sabitindeki
   sürümün kendi kurucusuyla karşılaştırır (etiketi olmayan sığ klonda atlanır). Bilinçli istisnalar:
   - Claude Code ve Kiro kanca komutları betiği bulamazsa (kasanın adı ya da yeri değiştiyse) hiçbir şey
     yapmadan 0 ile çıkar. Codex komutu aynıdır, çünkü değişen komut yeniden `/hooks` onayı isterdi.
   - Kullanıcının taşıdığı Beyin kanca girdisi ve pozitif tam sayıya değiştirdiği zaman aşımı korunur.
   - `--plan` JSON çıktısına alan eklenir: her zaman `hook_ownership` ve `diger_hooklar`; duruma göre
     `diger_hooklar_notu`, `preserved_rollback_version`, `rebind`, `restore_changed`, `restored_deleted`, `settings_notice` ve `index_scope`. Var olan
     alanların değeri aynıdır. İnsan okunur güncelleme önizlemesi açık kanca kayıtları için satır eklemez.
2. **Sahipsiz dosya yoktur.** Varsayılan düzende kurucunun ve bir tam kanca turunun kasaya yazdığı her
   dosya tam bir parçanın alanındadır (`tests/v3_parts_contract_test.py`). Yeni dosya yazan değişiklik onu
   bir parçaya bağlar. Kapsam dışı: komutların yazdıkları (`receipt`, `note-create` gibi), varsayılan
   dışındaki companion klasörü ve büyük-küçük harfe duyarsız sistemlerde küçük harfli kural dosyaları.
3. **Kayıt mevcut mekanizmayı kopyalamaz.** Hariç tutulabilen adlar ve yollar
   `beyin_v3_exclusions.EXCLUDABLE_COMPONENTS` ve `beyin_v3_managed.COMPONENT_PATHS` üzerinden okunur.
   Yukarıdaki tablo da kayıtla aynı kimlik ve anahtar metinlerini taşır; ikisini de test karşılaştırır.
4. **Kapalı parçaya dokunulmaz (hedef: bütün parçalar ve işlemler).** Kurulum ve güncelleme kapalı
   parçayı yazmaz. Rollback ise güncellemenin kaldırdığı hariç tutulmuş dosyaları geri getirir;
   kapalı ya da devralınmış kanca kayıtları bunun dışındadır.
5. **Kapalı ya da devralınmış parça hata değildir (hedef: doctor'da ayrı bilgi bölümü).** Sağlık durumunu
   bozmaz.
6. **Eski sürümün okuduğu dosyaya yeni ad yazılmaz.** `.beyin-exclusions.json` ve
   `.beyin-preferences.json` bilinmeyen adı ve anahtarı reddeder; rollback sonrası eski sürüm onları okur.
   Yeni parça adları `.beyin-parts.json` içine gider.
7. **Yeni dosya ileri uyumludur.** `.beyin-parts.json` okuyan kod bilmediği adı ve anahtarı yok sayar,
   bildiği parçada bilmediği değeri açık saymaz, bekletir; dosyaya dokunmaz, diğer komutları durdurmaz
   (`tests/v3_parts_file_test.py`).
8. **Bağımlılık açıktır, zincirleme sessiz değildir (hedef).** Başka bir açık parçanın bağlı olduğu parça
   kapatılmak istenirse komut durur ve hangilerinin de kapanacağını yazar.
9. **Kullanıcı verisi korunur.** Parça kapatmak kullanıcının yazdığı ya da değiştirdiği hiçbir dosyayı
   silmez; yalnız Beyin'in kurduğu ve değişmemiş dosyalar kaldırılır.
10. **Önce plan (hedef).** Parça durumunu değiştiren komut önce hiçbir şey yazmayan bir plan gösterir;
    uygulama ya tamamlanır ya da geri alınır. Sembolik bağ üzerinden yazılmaz.
11. **Kancaya ölçülmemiş iş eklenmez (hedef).** Parça durumunu kancada okumak gecikmesi ölçülmeden
    girmez; okunamayan ayar dosyası kancayı durdurmaz.

## Yol haritası

Henüz yok: parça kararını kurulum beklemeden uygulamak; kasaya yazmayan kanca işlerine ayrı anahtar;
doctor'da parça bölümü; kayıt, görev ve görünüm depoları için parça ve yer ayarı; companion klasörünü elle
seçmek; kurulu bir "yalnız bağlan" profili.
