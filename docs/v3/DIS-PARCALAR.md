# Dış parçalar: hazır skill ve paketleri içe aktarma (taslak)

Pazaryerlerinde ve açık depolarda hazır skill'ler, ajan tanımları ve eklenti paketleri var.
Bu belge, böyle bir öğenin Beyin kasasına nasıl gireceğini tarif eder. İçe aktarılan öğe de
bir parçadır ([PARTS.md](PARTS.md)): kimliği ve dokunduğu yollar bilinir; elle
[kaldırılabilir](#skilli-elle-kaldırma).

**Durum.** Bu sürümde ilk dilim var: içe aktarmadan önce çalışan, hiçbir şey yazmayan inceleme
adımı (`beyin.py skill-import --source <klasör> --plan`). İçe aktarmanın kendisi bu dilimde
değişmez. "Hedef" diye işaretlenen maddeler sonraki dilimlerde gelir.

## Güven modeli

Dış içerik güvenilmezdir. Bir pazaryerinin "doğrulanmış" etiketi, yıldız sayısı ya da indirme
sayısı güven kanıtı değildir. Beyin bu yüzden şu kurallarla çalışır:

1. **İçe aktarma kod çalıştırmaz ve ağ kullanmaz.** Paketin içindeki kurulum betiği, "önce şunu
   çalıştır" yönergesi ya da bağımlılık listesi içe aktarma sırasında işletilmez. Paketi indirmek
   kullanıcının ya da isteğe bağlı bir ek paketin işidir; çekirdek yalnız diskteki klasörü okur.
2. **Önce inceleme, sonra yazma.** İnceleme adımı ne yazılacağını, paketin ne taşıdığını ve
   hangi bulguların çıktığını gösterir; kasaya ve durum klasörüne dokunmaz.
3. **İnceleme "güvenli" demez.** Bulgular listelenir, karar kullanıcınındır. Bulgu çıkmaması
   paketin zararsız olduğu anlamına gelmez: bir skill'in metni de ajanı yönlendirebilir.
4. **İnceleme çıktısı paketin içeriğini taşımaz, adlarını taşır.** Paketin açıklaması, gövdesi,
   dosya içerikleri ve başlık değerleri çıktıya girmez. Dosya ve klasör adları, kaynak klasörün
   adı ve `--name` ise paketin ya da çağıranın seçtiği metindir ve çıktıya girer: görünmez ve
   denetim karakterleri kaçışlanır, adlar kısaltılır, ama kısa bir ad yine de bir yönerge
   taşıyabilir. Çıktı bu adları veri olarak işaretler; çıktıyı okuyan ajan onları yönerge
   olarak uygulamamalıdır.
5. **Sabitleme kullanıcının işidir.** İnceleme klasörün özetini (`tree_sha256`) gösterir ama içe
   aktarma bu özeti denetlemez. İnceledikten sonra klasörü değiştirmeden içe aktar. Dal, etiket ya
   da "en son sürüm" bir sabitleme değildir.
6. **Güncelleme yeni bir içe aktarmadır.** Otomatik güncelleme yoktur: eski klasörleri kaldır, yeni
   sürümü yeniden incele, sonra içe aktar.
7. **Kod taşıyan bileşen varsayılan kapalıdır (hedef).** Kanca, MCP sunucusu ve betik içeren
   paketlerde bu bileşenler kendiliğinden etkinleşmez; her biri tam komutu gösterilerek ayrı ayrı
   açılır.
8. **Geri alınabilir.** İçe aktarılan öğe [elle kaldırılır](#skilli-elle-kaldırma); ayrı bir
   kaldırma komutu yoktur.

Bu kurallar bir yalıtım katmanı değildir. İçe aktarılmış bir skill, onu çalıştıran istemcinin
izinleriyle çalışır; istemci tarafındaki izin ve korumalı alan ayarları için
[DIS-ICERIK-GUVENLIGI.md](DIS-ICERIK-GUVENLIGI.md) belgesine bakın.

## İnceleme adımı

```sh
python3 beyin.py skill-import --source "/tam/yol/indirilen-klasor" --plan
```

Windows'ta `python3` yerine `py -3`. `--name` verilirse inceleme o adla yapılır. Komut terminalde kısa
bir özet, `--json` ile tam raporu yazar; kasaya, durum klasörüne ve kaynak klasöre hiçbir şey yazmaz.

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
| `name_taken` | Skill köklerinden birinde aynı adlı bir öğe var (skill, dosya ya da kırık sembolik bağ); içe aktarma reddeder |
| `skill_root` | Kasadaki bir skill kökü ya da onu taşıyan klasör (`.agents` gibi) klasör değil, okunamıyor ya da kasa dışına çıkıyor; içe aktarma reddeder |
| `frontmatter` | `SKILL.md` başlığı yok ya da `name` ve `description` alanları eksik |
| `frontmatter_capability` | `SKILL.md` başlığında `hooks` ya da `allowed-tools` anahtarı ya da incelemenin anahtar olarak okuyamadığı bir üst düzey satır (`? hooks`, `"h\x6foks"` gibi) var; değeri gösterilmez. Sıradan bir skill'de de çıkabilir: içe aktarmadan önce başlığa bakman yeter |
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

**Adların gösterimi.** Her ad NFC biçimine çevrilir ve yalnız görünür karakterlerle yazılır.
Ters bölü, denetim ve biçim karakterleri, boşluk dışındaki ayırıcılar, görünmeyen kod noktaları
(değişken seçiciler, Hangul doldurucular gibi) ve adın başında ya da boşluktan sonra gelen
birleştirici işaretler `\u0000` ya da `\U00000000` biçiminde kaçışlanır. Türkçe harfler olduğu gibi
görünür. Bir ad 80, bir yol 200 karakterde kesilir ve sonuna `...` eklenir.

**Tanımanın sınırları.** Kanca, MCP ve ajan tanımları dosyanın yerinden (`hooks/`, `agents/`),
adından (`hooks.json`, `.mcp.json`) ya da JSON dosyalarının ve `plugin.yaml` dosyasının üst düzey
anahtarlarından tanınır. Yalnız her dosyanın ilk 64 KiB'ı okunur; iç içe anahtarlar, başka YAML
ya da TOML dosyaları ve iç içe ikinci bir `SKILL.md` tanınmaz. Tanıma eksik kalabilir.

**`importable` neyi yansıtır.** Bugünkü içe aktarmanın kaynak klasör (sembolik bağ, `SKILL.md`,
okunamayan öğe), ad (biçim, uzunluk) ve kasadaki skill kökleri (klasör mü, kasa içinde mi, ad dolu
mu) için yaptığı denetimleri. Kapsam dışı: dosya sisteminin reddettiği adlar,
durum klasörü tarafındaki retler ve kopyalama sırasında oluşan hatalar. `importable` bir öneri
değildir.

**İçe aktarma ne yazar.** `skill-import` yalnız bu skill'i kopyalamaz: kasadaki bütün skill'leri üç
kök arasında eşitler (başka skill'lerin eksik aynaları da yazılır, eski yedekler `.skill-backups/`
altına taşınır, orada `.gitignore` oluşur) ve durum klasöründeki `skills.sqlite3` kaydını
günceller. `writes` yalnız bu skill'in yollarını ve köklerin yanındaki `.skill-backups/` klasörlerini
gösterir; bu klasörler eşitleme kopyaladığında (Windows'ta her zaman) açılır. `.beyin-parts.json`
`jobs/skill-mirror` parçasını kapattıysa ya da bekletiyorsa `skill-import` hiçbir şey yazmadan
hata verir ([PARTS.md](PARTS.md#beyin-partsjson)).

**Eşzamanlı değişiklik.** İnceleme bir dosyayı açınca listelediği dosyayla aynı olduğunu denetler
ve sembolik bağı izlemez. Bu, kaynak klasörü aynı anda değiştiren yerel bir saldırgana karşı tam
koruma değildir; üst klasörlerin yer değiştirmesi gibi yarışlar kapsanmaz.

## Skill'i elle kaldırma

Bir skill'i kaldırmak için `.agents/skills`, `.claude/skills` ve `.kiro/skills` altındaki klasörünü
**birlikte** sil. Eşitleme onu geri getirmez; yalnız birini silersen eşitleme o ad için çakışma bildirir.
Klasörler silindiğinde boşa düşen, eşitlemenin kendi kurduğu bağları eşitleme kaldırır.

## Hangi öğe nasıl girer

| Öğe | Bugün | Hedef |
| --- | --- | --- |
| Tek skill klasörü (`SKILL.md` ve yanındaki dosyalar) | `skill-import` ile kopyalanır, elle kaldırılır | Değişiklik planlanmıyor |
| Birden çok skill taşıyan paket | Her skill klasörü ayrı ayrı | Paket düzenini tanıyıp skill'leri tek tek sunma |
| Ajan tanımı (Markdown) | Yol yok | Yalnız metin dosyası olarak, kapalı başlayarak |
| Kanca ya da MCP taşıyan paket | Yol yok | Kod taşıyan bileşenler içe aktarılmaz; listelenir. Etkinleştirme ayrı ve açık bir adımdır |
| Ağdan indirme | Çekirdekte yok | İsteğe bağlı ek pakette; indirilen klasör yine bu incelemeden geçer |

## Yol haritası

1. İnceleme adımı (`--plan`) ve bu belge (var).
2. Sabitleme ve köken kaydı (`--expect-sha256`): yapılmayacak. Kasa köküne yeni bir kayıt dosyası
   getiriyordu, isteyen çıkmadı.
3. Dış parçaları kapatma ve kaldırma komutları: yapılmayacak, [elle kaldırma](#skilli-elle-kaldırma)
   aynı işi görüyor.
4. Yaygın paket düzenlerinin tanınması (çok skill'li paketler); kod taşıyan bileşenler listelenir, içe aktarılmaz.
5. Ajan tanımları.
6. Kanca taşıyan paketler: varsayılan kapalı, bileşen başına açık onay.
7. İsteğe bağlı indirme paketi (`extras/`): sabit commit ya da özetle indirir, incelemeye verir.
