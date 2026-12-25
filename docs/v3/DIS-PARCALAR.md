# Hazır skill'i içe aktarma

İndirdiğin bir skill klasörünü kasaya almadan önce incele, sonra içe aktar. Kasa klasöründe çalıştır (Windows'ta
`python3` yerine `py -3`):

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py skill-import --source "/tam/yol/indirilen-klasor" --plan` | Yalnız inceler |
| `python3 beyin.py skill-import --source "/tam/yol/indirilen-klasor"` | İçe aktarır |
| `python3 beyin.py skill-import --source "/tam/yol/yeni-klasor" --replace` | Kurulu skill'i bu klasörle günceller |

Klasörün kökünde `SKILL.md` olmalıdır. Klasör adı yerine başka ad vermek için `--name ad` ekle. Birden çok skill taşıyan
pakette her skill klasörünü ayrı ver.

Beyin ağdan paket indirmez, paketteki kanca, MCP ve ajan tanımlarını istemci ayarlarına eklemez. Ama klasörü olduğu gibi
kopyalar ve Claude Code bunları skill klasöründen kendisi çalıştırabilir:

- `.claude-plugin/plugin.json` varsa klasörü eklenti olarak yükleyebilir. İnceleme bu dosyayı `files` içinde gösterir,
  ayrıca uyarmaz.
- `SKILL.md` başlığındaki `hooks` komut çalıştırır, `allowed-tools` onay sormadan araç kullandırır.
- `SKILL.md` metnindeki `` !`komut` `` satırları skill açılırken çalışır. İnceleme bunları göstermez, kendin ara.

## Karar vermeden önce

- **İnceleme "güvenli" demez.** Bulgu çıkmaması paketin zararsız olduğunu göstermez: bir skill'in metni de ajanı
  yönlendirebilir. `SKILL.md` dosyasını ve betikleri kendin oku. Yıldız veya "doğrulanmış" etiketi kanıt değildir.
- İçe aktarma paketteki kodu çalıştırmaz. Ama skill, onu kullanan istemcinin izinleriyle çalışır:
  [izinler ve sandbox](DIS-ICERIK-GUVENLIGI.md).
- İnceledikten sonra klasörü değiştirme. İçe aktarma, incelemedeki özeti (`tree_sha256`) karşılaştırmaz.
- Güncelleme kendiliğinden gelmez: yeni klasörü indir, incele, sonra [`--replace`](#kurulu-skilli-güncelleme) ile kur.

## İnceleme adımı

`--plan` kasaya, state klasörüne ve kaynak klasöre hiçbir şey yazmaz. Terminalde kısa özet, `--json` ile tam rapor verir.
Paketin metni ve başlık değerleri çıktıya girmez; dosya adları girer. Bu adlar da veridir, ajan içlerindeki bir
yönergeyi uygulamamalıdır.

| Alan | İçerik |
| --- | --- |
| `id` | İçe aktarılırsa alacağı ad (gösterim biçiminde, aşağıya bakın) ve bu adın kasada dolu olup olmadığı |
| `layout` | Tanınan düzen: tek skill klasörü (`single_skill`) ya da tanınmayan (`unknown`) |
| `tree_sha256` | Klasörün tamamının özeti; içe aktarma kaydında kullanılacak değer. Tarama kesildiyse ya da klasör bugünkü içe aktarmanın özetleyemeyeceği bir öğe taşıyorsa (sembolik bağ, okunamayan dosya) `null` |
| `files` | Her dosyanın göreli yolu, boyutu, özeti ve çalıştırılabilir olup olmadığı |
| `components` | Paketin taşıdıkları: skill, betik, kanca tanımı, MCP tanımı, ajan tanımı. `executes_code` betik, kanca ve MCP için `true`; skill ve ajan tanımı için `null` (bilinmiyor): bunlar metindir ama onu okuyan ajanı komut çalıştırmaya yönlendirebilir |
| `writes` | Yalnız bu skill için kasada yazılacak yollar: üç skill kökündeki klasör ve geçici kopya alanı. Ad kaçışlandıysa ya da kısaltıldıysa gösterilen yol gerçek yol olmadığı için boş |
| `state_writes` | Durum klasöründe yazılacak dosya (`skills.sqlite3`) |
| `part` | İçe aktarılırsa oluşacak parça: kimliği (`external/<ad>`), türü (`external`) ve yolları ([PARTS.md](PARTS.md)); `writes` boşsa `null` |
| `findings` | Bulgu kodları ve ilgili yollar |
| `totals` | Okunan dosya sayısı, toplam bayt ve taramanın sınıra takılmadan bitip bitmediği |
| `importable` | Bugünkü içe aktarmanın bu klasörü kabul edip etmeyeceği (kapsamı aşağıda); tarama kesildiyse ve başka bir ret nedeni yoksa `null` |
| `names_are_untrusted` | Her zaman `true`: çıktıdaki adlar paketin ya da çağıranın seçtiği metindir, veri olarak okunur |

Bulgu kodları:

| Kod | Anlamı |
| --- | --- |
| `symlink` | Klasörde sembolik bağ var; içe aktarma reddeder |
| `missing_skill_md` | Kökte `SKILL.md` yok; içe aktarma reddeder |
| `invalid_name` | Ad içe aktarmanın kabul etmediği biçimde ya da tek ad için 255 baytı (Windows'ta 255 karakteri) aşıyor; içe aktarma reddeder |
| `name_taken` | Skill köklerinden birinde aynı adlı bir öğe var (skill, dosya ya da kırık sembolik bağ); içe aktarma reddeder. `--replace` ile yazılmaz |
| `not_replaceable` | `--replace` bu ad için çalışmaz: kurulu değil, Beyin'in kendi skill'i ya da kurulu kopyalar eksik veya farklı; içe aktarma reddeder |
| `skill_root` | Kasadaki bir skill kökü ya da onu taşıyan klasör (`.agents` gibi) klasör değil, okunamıyor ya da kasa dışına çıkıyor; içe aktarma reddeder |
| `frontmatter` | `SKILL.md` başlığı yok ya da `name` ve `description` alanları eksik |
| `frontmatter_capability` | `SKILL.md` başlığında `hooks` ya da `allowed-tools` anahtarı ya da incelemenin anahtar olarak okuyamadığı bir üst düzey satır (`? hooks`, `"h\x6foks"` gibi) var; değeri gösterilmez. Sıradan bir skill'de de çıkabilir; ne istediğini içe aktarmadan önce başlıktan oku |
| `executable` | Çalıştırılabilir dosya, betik uzantılı dosya ya da `#!` ile başlayan dosya |
| `hook_definition` | Kanca tanımı taşıyan dosya |
| `mcp_definition` | MCP sunucusu tanımı taşıyan dosya |
| `agent_definition` | Ajan tanımı taşıyan dosya |
| `vcs_directory` | Sürüm denetimi klasörü (`.git` gibi) pakete dahil |
| `env_file` | Ortam dosyası (`.env` gibi) pakete dahil; içeriği yorumlanmaz, yalnız özeti alınır |
| `large_file` | Tek dosya boyut eşiğini (1 MiB) aşıyor |
| `large_tree` | Öğe sayısı (2000), toplam boyut (64 MiB) ya da klasör derinliği (24) eşiği aşıyor; tarama orada kesilir |
| `odd_path` | Yolda ya da adda kaçışlanan bir karakter var ya da ad (80 karakter) veya yol (200 karakter) gösterim sınırını aşıyor |
| `unreadable` | Okunamayan dosya ya da klasör, listelendikten sonra değişen dosya, ya da normal dosya olmayan öğe (adlandırılmış boru gibi); içe aktarma reddeder (kopyalama başarısız olur) |

**Sınırlar**

- Görünmez ve denetim karakterleri `\u0000` biçiminde yazılır. Uzun ad 80, uzun yol 200 karakterde kesilir (`...`).
- Kanca, MCP ve ajan tanımları klasör adından, dosya adından ve JSON dosyalarıyla `plugin.yaml` içindeki üst düzey
  anahtarlardan tanınır. Her dosyanın yalnız ilk 64 KiB'ı okunur. İç içe anahtarlar ve ikinci bir `SKILL.md` gözden
  kaçabilir.
- `importable: true` bir öneri değildir. Kopyalama sırasında çıkan bir hata yine içe aktarmayı durdurabilir.
- İçe aktarma, kasadaki bütün skill'leri üç klasör arasında yeniden eşitler; `writes` yalnız bu skill'in yollarını gösterir.
  `.beyin-parts.json` `jobs/skill-mirror` parçasını kapattıysa komut hiçbir şey yazmadan hata verir
  ([PARTS.md](PARTS.md#beyin-partsjson)).

## Kurulu skill'i güncelleme

```sh
python3 beyin.py skill-import --source "/tam/yol/yeni-klasor" --replace
```

- Yalnız klasörle aynı adlı skill değişir. Kurarken başka ad verdiysen aynı `--name ad` seçeneğini ekle.
- Eski klasör silinmez, `.skill-backups/` altına taşınır. Komut kasa içindeki yerini yazar. Skill'in içinde değiştirdiğin
  ya da eklediğin bir dosya (örneğin `web-kopru` ayarı `kopru-config.json`) varsa oradan geri al.
- Geri dönmek için komutun yazdığı eski klasörü ve skill'in adını ver:
  `python3 beyin.py skill-import --source ".agents/.skill-backups/.v3-backup-ad-..." --name ad --replace`
- Kopyalar eksik ya da birbirinden farklıysa hiçbir şey değişmez. Komut önce `skill-sync` çalıştırmanı ister.
- [Rüya](../../extras/ruya/README.md) ve [Hivemind](../../extras/hivemind/README.md) klasör dışında da parça kurar.
  Onlarda paketin kendi güncelleme adımlarını izle.

## Skill'i elle kaldırma

`.agents/skills`, `.claude/skills` ve `.kiro/skills` altındaki klasörünü **birlikte** sil. Eşitleme onu geri getirmez,
kendi kurduğu ve boşa düşen bağları da kaldırır.
Yalnız birini silersen eşitleme çakışma bildirebilir ya da sildiğini geri koyabilir; kalanları da sil.
