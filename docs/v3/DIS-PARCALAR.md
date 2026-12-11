# Dış parçalar: hazır skill ve paketleri içe aktarma (taslak)

Pazaryerlerinde ve açık depolarda hazır skill'ler, ajan tanımları ve eklenti paketleri var.
Bu belge, böyle bir öğenin Beyin kasasına nasıl gireceğini tarif eder. İçe aktarılan öğe de
bir parçadır ([PARTS.md](PARTS.md)): kimliği, dokunduğu yollar, kökeni ve durumu bilinir;
kapatılabilir ve kaldırılabilir.

**Durum.** Bu sürümde üç dilim var: içe aktarmadan önce çalışan, hiçbir şey yazmayan inceleme
adımı (`beyin.py skill-import --source <klasör> --plan`), incelemeyle içe aktarmayı birbirine
bağlayan sabitleme ve köken kaydı (`--expect-sha256`, `.beyin-imports.json`) ve içe aktarılanların
listelenmesi ve kaldırılması (`beyin.py parts`, `beyin.py skill-remove`). "Hedef" diye işaretlenen
maddeler sonraki dilimlerde gelir.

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
5. **Sabitlenmiş içerik.** İçe aktarılan öğe, kasaya yazılan baytların özetiyle kaydedilir.
   `--expect-sha256` verilirse incelenen ile içe aktarılan aynı değilse içe aktarma durur. Dal,
   etiket ya da "en son sürüm" bir sabitleme değildir.
6. **Güncelleme yeni bir içe aktarmadır.** Otomatik güncelleme yoktur. Yeni sürüm yeniden
   incelenir; inceleme kayıttaki özeti, kasadaki bugünkü hali ve eklenen, çıkan, değişen dosyaları
   gösterir. Yeni kod taşıyan bileşenlerin ayrıca işaretlenmesi hedeftir.
7. **Kod taşıyan bileşen varsayılan kapalıdır (hedef).** Kanca, MCP sunucusu ve betik içeren
   paketlerde bu bileşenler kendiliğinden etkinleşmez; her biri tam komutu gösterilerek ayrı ayrı
   açılır.
8. **Geri alınabilir.** İçe aktarılan öğe `skill-remove` ile kaldırılır; kaldırma yalnız o öğenin
   kayıttakiyle aynı kalan dosyalarını siler, kullanıcının değiştirdiği ya da eklediği dosyayı
   kökün yanındaki yedek klasörüne taşıyıp orada bırakır. Silmeden kapatıp yeniden açma hedeftir.

Bu kurallar bir yalıtım katmanı değildir. İçe aktarılmış bir skill, onu çalıştıran istemcinin
izinleriyle çalışır; istemci tarafındaki izin ve korumalı alan ayarları için
[DIS-ICERIK-GUVENLIGI.md](DIS-ICERIK-GUVENLIGI.md) belgesine bakın.

## İnceleme adımı

```sh
python3 beyin.py skill-import --source "/tam/yol/indirilen-klasor" --plan
```

Windows'ta `python3` yerine `py -3`. `--name` verilirse inceleme o adla yapılır, `--allow-large` verilirse
sınırları aşan klasör sonuna kadar okunur (aşağıya bakın). Komut terminalde kısa bir özet, `--json` ile
tam raporu yazar; kasaya, durum klasörüne ve kaynak klasöre hiçbir şey yazmaz.

| Alan | İçerik |
| --- | --- |
| `id` | İçe aktarılırsa alacağı ad (gösterim biçiminde, aşağıya bakın) ve bu adın kasada dolu olup olmadığı |
| `layout` | Tanınan düzen: tek skill klasörü (`single_skill`) ya da tanınmayan (`unknown`) |
| `tree_sha256` | Klasörün tamamının özeti (tanımı aşağıda, "Özet neyi sabitler"): `--expect-sha256` ile sabitlenen ve köken kaydına yazılan değer. Tarama kesildiyse ya da klasör içe aktarmanın özetleyemeyeceği bir öğe taşıyorsa (sembolik bağ, okunamayan dosya) `null` |
| `files` | Her dosyanın göreli yolu, boyutu, özeti ve çalıştırılabilir olup olmadığı |
| `components` | Paketin taşıdıkları: skill, betik, kanca tanımı, MCP tanımı, ajan tanımı. `executes_code` betik, kanca ve MCP için `true`; skill ve ajan tanımı için `null` (bilinmiyor): bunlar metindir ama onu okuyan ajanı komut çalıştırmaya yönlendirebilir |
| `writes` | Yalnız bu skill için kasada yazılacak yollar: üç skill kökündeki klasör, geçici kopya alanı ve köken kaydı (`.beyin-imports.json`). Ad kaçışlandıysa ya da kısaltıldıysa gösterilen yol gerçek yol olmadığı için boş |
| `state_writes` | Durum klasöründe yazılacak dosya (`skills.sqlite3`) |
| `part` | İçe aktarılırsa oluşacak parça: kimliği (`external/<ad>`), türü (`external`) ve yolları ([PARTS.md](PARTS.md)); `writes` boşsa `null` |
| `findings` | Bulgu kodları ve ilgili yollar |
| `totals` | Okunan dosya sayısı, toplam bayt ve taramanın sınıra takılmadan bitip bitmediği |
| `imported` | Bu ad köken kaydında varsa kayıttaki özet, içe aktarma zamanı, sabitlenip sabitlenmediği, üç kökteki bugünkü hal (`same`, `changed`, `missing`, `unreadable`; bağ ise `link` asıl kopyaya, `link_other` kasadaki başka bir klasöre, `link_outside` kasa dışına ya da hiçbir yere), kasadaki halin kayıttan sapıp sapmadığı (`changed`) ve gelen klasörün kayda göre eklediği, çıkardığı ve değiştirdiği dosyalar; yoksa `null` |
| `importable` | Aynı bayraklarla içe aktarmanın bu klasörü kabul edip etmeyeceği (kapsamı aşağıda) |
| `names_are_untrusted` | Her zaman `true`: çıktıdaki adlar paketin ya da çağıranın seçtiği metindir, veri olarak okunur |

Bulgu kodları:

| Kod | Anlamı |
| --- | --- |
| `symlink` | Klasörde sembolik bağ var; içe aktarma reddeder |
| `missing_skill_md` | Kökte `SKILL.md` yok; içe aktarma reddeder |
| `invalid_name` | Ad içe aktarmanın kabul etmediği biçimde ya da tek ad için 255 baytı (Windows'ta 255 karakteri) aşıyor; içe aktarma reddeder |
| `name_taken` | Skill köklerinden birinde aynı adlı bir öğe var (skill, dosya ya da kırık sembolik bağ); içe aktarma reddeder |
| `skill_root` | Kasadaki bir skill kökü ya da onu taşıyan klasör (`.agents` gibi) klasör değil, okunamıyor ya da kasa dışına çıkıyor; içe aktarma reddeder |
| `import_record` | Kasadaki `.beyin-imports.json` okunamıyor, bozuk, bağ, 8 MiB'tan büyük ya da bu sürümün tanımadığı biçimde; içe aktarma onu ezmemek için reddeder |
| `import_record_full` | Bu içe aktarmayla köken kaydı boyut sınırını (8 MiB, `--origin` için 4 KiB pay ayrılarak) aşar; içe aktarma reddeder |
| `frontmatter` | `SKILL.md` başlığı yok ya da `name` ve `description` alanları eksik |
| `frontmatter_capability` | `SKILL.md` başlığında `hooks` ya da `allowed-tools` anahtarı var; değeri gösterilmez |
| `executable` | Çalıştırılabilir dosya, betik uzantılı dosya ya da `#!` ile başlayan dosya |
| `hook_definition` | Kanca tanımı taşıyan dosya |
| `mcp_definition` | MCP sunucusu tanımı taşıyan dosya |
| `agent_definition` | Ajan tanımı taşıyan dosya |
| `vcs_directory` | Sürüm denetimi klasörü (`.git` gibi) pakete dahil |
| `env_file` | Ortam dosyası (`.env` gibi) pakete dahil; içeriği yorumlanmaz, yalnız özeti alınır |
| `large_file` | Tek dosya boyut eşiğini (1 MiB) aşıyor |
| `large_tree` | Öğe sayısı (2000), toplam boyut (64 MiB) ya da klasör derinliği (24) eşiği aşıyor; tarama orada kesilir ve içe aktarma `--allow-large` olmadan reddeder |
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

**`importable` neyi yansıtır.** İçe aktarmanın kaynak klasör (sembolik bağ, `SKILL.md`, okunamayan
öğe, boyut sınırları), ad (biçim, uzunluk), kasadaki skill kökleri (klasör mü, kasa içinde mi, ad dolu
mu) ve köken kaydı için yaptığı denetimleri. Kapsam dışı: dosya sisteminin reddettiği adlar,
durum klasörü tarafındaki retler, `--origin` denetimi ve kopyalama sırasında oluşan hatalar.
`importable` bir öneri değildir.

**İçe aktarma ne yazar.** `skill-import` yalnız bu skill'i kopyalamaz: kasadaki bütün skill'leri üç
kök arasında eşitler (başka skill'lerin eksik aynaları da yazılır, eski yedekler `.skill-backups/`
altına taşınır, orada `.gitignore` oluşur), durum klasöründeki `skills.sqlite3` kaydını günceller ve
kasa kökündeki `.beyin-imports.json` köken kaydına bir girdi ekler. `writes` yalnız bu skill'in
yollarını, köklerin yanındaki `.skill-backups/` klasörlerini ve köken kaydını gösterir; yedek
klasörleri eşitleme kopyaladığında (Windows'ta her zaman) açılır.

**Eşzamanlı değişiklik.** İnceleme bir dosyayı açınca listelediği dosyayla aynı olduğunu denetler
ve sembolik bağı izlemez. Bu, kaynak klasörü aynı anda değiştiren yerel bir saldırgana karşı tam
koruma değildir; üst klasörlerin yer değiştirmesi gibi yarışlar kapsanmaz.

## Sabitleme ve köken kaydı

```sh
python3 beyin.py skill-import --source "/tam/yol/indirilen-klasor" --plan
python3 beyin.py skill-import --source "/tam/yol/indirilen-klasor" --expect-sha256 <tree_sha256> --origin "nereden geldiği"
```

**Sabitleme.** `--expect-sha256`, incelemenin verdiği `tree_sha256` değerini alır; özet tek bir
hesaplamadan gelir, inceleme ve içe aktarma aynı işlevi kullanır. İçe aktarma önce kaynak klasörün
özetini alır; uymazsa ya da değer 64 onaltılık karakter değilse kasaya ve durum klasörüne hiçbir şey
yazmadan durur. Uyarsa klasörü kasadaki geçici kopya alanına kopyalar ve kopyalanan baytların
özetini yeniden alır: skill'in yerine geçen ve kayda yazılan, kasaya gerçekten yazılan baytlardır.
Kaynak iki adım arasında değiştiyse içe aktarma burada durur, geçici kopya silinir ve skill
köklerine bir şey girmez (bu durumda yalnız her içe aktarmanın önce açtığı kökler, yedek klasörü ve
`skills.sqlite3` kalabilir). `--expect-sha256` verilmezse içe aktarma bugünkü gibi çalışır; kayıt
yine kopyalanan baytların özetini tutar.

**Özet neyi sabitler.** Özet klasördeki her alt klasörü ve dosyayı göreli yoluyla, bayt sırasına
göre kapsar: klasör için yolu, dosya için yolu, boyutu ve kendi sha256 özetini. Her alan uzunluk
önekiyle çerçevelenir; bir dosyanın baytları sonraki dosyanın adı ya da sınırı gibi okunamaz, boş
bir klasör de özeti değiştirir. Kip bitleri (çalıştırma biti dahil) ve zaman damgaları özete girmez:
platforma göre değişirler (Windows'ta çalıştırma biti uzantıdan türetilir) ve bir makinede alınan
özet başka makinede tutmazdı. Çalıştırma biti incelemenin bulgusudur (`executable`), sabitlemenin
kapsamında değildir. Bu tanım ilk dilimdeki `tree_sha256` tanımından farklıdır (orada dosya adı ve
içeriği art arda, çerçevesiz özetleniyordu; o değerle sabitleme yapılamaz) ve skill eşitlemenin
durum klasöründe tuttuğu özetle aynı değildir. Aynı paket farklı yoldan açılırsa özeti değişebilir:
bazı dosya sistemleri adları başka bir Unicode biçimine çevirir, git satır sonlarını değiştirebilir,
bazı arşiv açıcılar boş klasörleri atar. Bu her zaman ret yönündedir; özeti, paketi içe aktaracağın
makinede aldığın `--plan` çıktısından al.

**Boyut sınırları.** Öğe sayısı, toplam boyut ya da derinlik sınırını aşan klasör `--allow-large`
olmadan, hiçbir şey yazılmadan reddedilir. `--allow-large` ile hem inceleme hem içe aktarma
klasörü sonuna kadar okur; `large_tree` bulgusu yine görünür. `extras/` altındaki paketlerin hiçbiri
bu sınırlara yaklaşmaz.

**Köken kaydı.** Başarılı her içe aktarma kasa kökündeki `.beyin-imports.json` dosyasına bir girdi
ekler. Dosya kasayla birlikte eşitlenir; durum klasöründe değildir.

```json
{
  "version": 1,
  "names_are_untrusted": true,
  "imports": {
    "ornek-skill": {
      "name": "ornek-skill",
      "tree_sha256": "<64 onaltılık karakter>",
      "files": [{"path": "SKILL.md", "size": 412, "sha256": "<64 onaltılık karakter>"}],
      "imported_at": "2026-01-01T12:00:00Z",
      "source": {"folder": "indirilen-klasor", "origin": "nereden geldiği"},
      "pinned": true
    }
  }
}
```

- Anahtar skill'in adıdır. Ad kaçışlanarak ya da kısaltılarak gösteriliyorsa anahtar gösterilen
  ad, `#` ve gerçek adın özetinin ilk 16 karakteridir; iki farklı ad aynı anahtara düşmez.
- `name`, `files[].path`, `source.folder` ve `source.origin` incelemedeki gibi kaçışlanmış ve
  kısaltılmış adlardır; dosya içeriği kayda girmez. `source.folder` kaynak klasörün yalnız son
  adıdır: tam yerel yol yazılmaz, çünkü kasa eşitlenir ve ev dizininin yolu sızar.
- `--origin` serbest metindir ve veri olarak saklanır: bir yol gibi kaçışlanır ve kısaltılır (`/` ile
  ayrılan parça başına 80, toplam 200 karakter). Tanınan
  bir gizli değer (anahtar, parolalı adres gibi) taşıyorsa içe aktarma hiçbir şey yazmadan durur.
- `pinned`, içe aktarmanın `--expect-sha256` ile yapılıp yapılmadığıdır.
- Kayıt atomik yazılır (geçici dosya ve yer değiştirme) ve skill kökteki yerine geçmeden hemen önce
  yazılır. O yer değiştirme başarısız olursa kaydın önceki baytları geri konur (ya da yeni dosya
  silinir); geri koyma da başarısız olursa hata bunu açıkça söyler. Kayıt yazılamazsa skill köklere
  girmez.
- Okuyan kod bilmediği alanı ve girdiyi reddetmez, korur. Dosya bozuksa, bir bağsa, aynı anahtarı
  iki kez taşıyorsa (yeniden yazmak birini sessizce düşürürdü) ya da `version` değeri 1 değilse içe
  aktarma onu ezmez, açık bir hatayla durur; inceleme bunu `import_record` bulgusuyla gösterir.
- Kayıt en çok 8 MiB olur: her inceleme ve içe aktarma onu baştan okur. Varsayılan sınırlarla bir
  içe aktarma en çok 2000 dosya, yaklaşık 250 KiB kayıt getirir; sıradan bir skill 1 KiB civarıdır.
  Yazan kod okuyanın reddedeceği bir kayıt yazmaz: içe aktarma kaydı sınırın ötesine taşıyacaksa
  hiçbir şey yazmadan durur ve bunu söyler (`import_record_full`).
- Kayıttan okunan metin çıktıya girmeden önce kesilir, sonra kaçışlanır: eşitlenen bir kasada
  kurcalanmış bir kayıt da dış metin gibi okunur.
- Aynı adla yeni bir içe aktarma ancak o skill köklerden kaldırıldıktan sonra mümkündür ve eski
  girdinin yerine geçer. Kaldırmanın desteklenen yolu `skill-remove`'dur (aşağıda).

**Sapma.** Kayıt sessizce güncellenmez: kasadaki skill sonradan düzenlenirse kayıt aynı kalır.
Skill eşitlemenin durum klasöründe tuttuğu özet ayrıdır ve kayıt ona bağlı değildir. Adı kayıtlı bir
içe aktarmaya denk gelen klasörün incelemesi `imported` alanında kayıttaki özeti, üç kökteki bugünkü
hali ve gelen klasörün kayda göre farkını gösterir. Bağ olan kökün yalnız hedefine bakılır: hedef
asıl kopya (`.agents/skills/<ad>`, bağ olmayan bir klasör) değilse ya da hiçbir kök kayıttaki
özetle aynı değilse kasadaki hal kayıttan sapmış sayılır. Bu karşılaştırma yalnız okur.

**Bilinen sınırlar.**

- Kilit durum klasöründedir: aynı kasaya iki ayrı durum klasöründen (iki bilgisayar ya da iki
  kurulum) aynı anda içe aktarma yapılırsa birinin kayıt güncellemesi kaybolabilir; skill gelir,
  kaydı olmaz.
- `--origin` ne yazılırsa onu saklar: tam bir yerel yol yazılırsa o da kasayla eşitlenir.
- Kayıt yazıldıktan sonra, skill yerine geçmeden süreç ölürse kayıt kalır, skill gelmez; geçici kopya
  `.skill-backups/` altında kalır. Sonraki inceleme bunu kökte `missing` ve sapma olarak gösterir.
- İnceleme çıktısı ve kayıt her dosyanın sha256 özetini taşır, `.env` gibi dosyalar dahil. Kısa ya
  da tahmin edilebilir bir sır özetinden deneyerek geri bulunabilir ve kayıt kasayla eşitlenir:
  klasöre kendi sırrını yazdıysan içe aktarmadan önce çıkar. `env_file` bulgusu bu dosyaları
  gösterir.
- Kanca, MCP ve ajan tanımı tespiti ile `SKILL.md` başlığı dosyanın ilk 64 KiB'ına bakar; daha
  ileride duran bir tanım bulgu vermez.

**Rollback.** `.beyin-imports.json` dosyasını tanımayan önceki bir sürüme dönülürse dosya yerinde
kalır; o sürüm onu okumaz ve yazmaz. Yeniden güncelleyince kayıt kaldığı yerden kullanılır.
Dosya hiçbir kurulum manifestinde olmadığı için güncelleme ve rollback ona dokunmaz.

## Listeleme ve kaldırma

```sh
python3 beyin.py parts
python3 beyin.py skill-remove --name ornek-skill
python3 beyin.py skill-remove --name ornek-skill --apply <plan_sha256>
```

**Listeleme.** `beyin.py parts` köken kaydındaki her girdiyi bir parça olarak gösterir: kimlik
`external/<kayıt anahtarı>`, tür `external`, durum `on`, yollar (üç kökte `<ad>/`), kayıttan
`imported_at`, `pinned`, `tree_sha256` ve `origin`, ayrıca `roots` alanında her kökte ne durduğu
(`missing`, `folder`, `link`, `other`, `unreadable`). Bu bakış yalnız `lstat` kullanır: özet
hesaplamaz, sapmayı göstermez (onu `skill-import --plan` gösterir). Kayıttan gelen her metin kesilir
ve kaçışlanır; anahtarı düz bir skill adı olmayan girdinin yolları boş, kökleri `null` kalır. İnsan
çıktısı en çok 20 dış parçayı gösterir ve kalanları sayar; `--json` hepsini verir. Kayıt yoksa
çıktı önceki sürümle bayt bayt aynıdır. Kayıt okunamıyorsa (bozuk, yeni sürüm, bağ) dış parçalar
listelenmez ve `imports_error` alanı nedenini söyler; diğer parçalar etkilenmez.

**Plan.** `skill-remove --name <ad>` bayraksız ya da `--plan` ile hiçbir şey yazmaz: kasaya, kayda
ve durum klasörüne dokunmaz (durum klasörü yoksa oluşturmaz), ağ kullanmaz, kod çalıştırmaz.
Yalnız köken kaydında girdisi olan ad kabul edilir. Geçersiz ad (`..`, `/` içeren, nokta ile
başlayan), kullanıcının kendi skill'i, Beyin'in kurduğu skill'ler ve okunamayan kayıt hiçbir şey
yazmadan reddedilir. Beyin'in skill adlarıyla karşılaştırma büyük-küçük harf ve Unicode biçimi
gözetmeden yapılır (`Beyin-Doktor` da reddedilir).

| Alan | İçerik |
| --- | --- |
| `id` | Parça kimliği (`external/<kayıt anahtarı>`) |
| `roots` | Her kök için durum (`missing`, `folder`, asıl kopyaya giden bağ `link` ya da aşağıdaki reddedilen durumlardan biri), gösterilen yol ve klasörün taşınacağı yedek klasörü (`moved_to`) |
| `delete` | Silinecek dosyalar: kök, yol, boyut, sha256 |
| `keep` | Korunacak dosyalar: kök, yol, nedeni (`reason`), okunabildiyse boyut ve sha256 |
| `links` | Kaldırılacak bağlar |
| `record_only` | Üç kökte de skill yoksa `true`: yalnız kayıt girdisi ve eşitlemenin taban çizgisindeki satırı silinir |
| `removable`, `refused` | Planın uygulanıp uygulanamayacağı; uygulanamıyorsa kodlar ve yollar |
| `plan_sha256` | Kök başına durumların, silinecek ve korunacak yolların ve özetlerinin, kayıt girdisinin alan ayrımlı özeti; `--apply` bunu ister |
| `names_are_untrusted` | Her zaman `true`: yollar kasanın ve kaydın metnidir, veri olarak okunur |

Plan dosya içeriği taşımaz: yalnız yollar (kaçışlı ve kesik), boyutlar, özetler ve kodlar.

**Ne silinir, ne korunur.** Bir dosya ancak yolu kayıtta olduğu gibi duruyorsa ve boyutu ile
sha256 özeti kayıttaki aynı yolun değerleriyle aynıysa silinir. Karar yalnız kayda dayanır;
eşitlemenin durum klasöründeki taban çizgisine bakılmaz. Geri kalan her şey korunur:

| Kod | Anlamı |
| --- | --- |
| `changed` | Kayıttaki dosya, baytları değişmiş |
| `added` | Kayıtta olmayan dosya (kullanıcının eklediği) |
| `unmatched_name` | Yolu kaçışlanarak ya da kesilerek gösteriliyor; kayıttaki kaçışlı ya da kesik bir yol hiçbir dosyayı adlandırmaz |
| `link` | Sembolik bağ; izlenmez, arkasındaki klasöre girilmez |
| `not_file` | Normal dosya değil |
| `unreadable` | Okunamayan dosya ya da klasör |
| `changed_after_plan` | Yalnız uygulamada: silmeden hemen önce yeniden okununca kayıttan farklı çıktı |
| `delete_failed` | Yalnız uygulamada: silinemedi |

Klasörler kayıtta yoktur; içi boşalan klasörler silinir.

**Reddedilen kök durumları.** Bir kökte bunlardan biri varsa plan `removable: false` der ve
`--apply` hiçbir şey yazmadan durur; kökü kullanıcı düzeltir, sonra planı yeniden alır:
`link_other` (kasadaki başka bir klasöre bağ), `link_outside` (kasa dışına ya da boşa giden bağ; asıl
kopyanın kendisi bağsa da bu ikisinden biri), `unreadable`, `not_folder`, `root_not_plain` (skill kökü
ya da onu taşıyan klasör bağ ya da kasa dışında), `backup_folder` (kökün yanındaki yedek klasörü düz
bir klasör değil), `name_differs` (kökte bu ad tam olarak yok; büyük-küçük harfe ya da Unicode
biçimine duyarsız bir dosya sistemi başka yazılışlı bir klasörü buluyor: kayıttaki `ad` anahtarı
kullanıcının `Ad` skill'ine ulaşamaz). Sembolik bağ üzerinden hiçbir şey yazılmaz ve silinmez.

**Korunanların yeri.** Korunan dosya skill kökünde bırakılmaz: yarım bir skill eşitlemede kalıcı
çakışma olur ve istemciler onu yükleyebilir. Uygulama her kökteki klasörü önce yanındaki yedek
klasörüne (`.agents/.skill-backups/` gibi) `.v3-removed-<ad>-<kimlik>` adıyla tek bir yeniden
adlandırmayla taşır ve silmeyi orada yapar. Geriye dosya kalırsa klasör orada kalır, sonuç
(`moved`, `left_in`, `kept`) yerini ve nedenini söyler; kalmazsa boş klasör silinir. Yedek
klasörleri eşitlenmez ve istemcilerce yüklenmez; korunan bir dosyayı istersen elle geri taşırsın.

**Sıra ve geri alma.** `--apply <plan_sha256>` önce planı yeniden hesaplar: uygulanamıyorsa ya da
özet verilenle aynı değilse hiçbir şey yazmadan, durum klasörü yoksa onu da oluşturmadan durur.
Sonra skill kilidini (durum klasöründeki `skills.sqlite3`) alır ve:

1. Planı kilit altında yeniden hesaplar ve özeti karşılaştırır.
2. Asıl kopyaya giden bağları hedeflerini yeniden doğrulayarak kaldırır, her kökteki klasörü yedek
   klasörüne taşır.
3. Köken kaydını bu girdi olmadan atomik yazar.
4. Eşitlemenin taban çizgisindeki satırı siler ve işlemi kaydeder.

2 ile 4 arasında bir hata olursa her adım ters sırayla geri alınır: klasörler geri taşınır, bağlar
yeniden kurulur, kayıt eski baytlarına döner, taban çizgisindeki satır yerinde kalır, bu işlemin
açtığı yedek klasörü ya da `.gitignore` kaldırılır; aynı plan yeniden uygulanabilir. Her geri alma
adımı, adımın kendisinden önce kaydedilir ve yalnız yapılmış olanı geri alır: yarıda kesilen bir adım
(Ctrl-C dahil) da geri alınır. Geri alma da başarısız olursa hata bunu açıkça söyler. Hata iletisi
yerel yol taşımaz; yalnız hatanın türünü ve kodunu söyler (`PermissionError`, `EACCES` gibi).

Dosyalar ancak bundan sonra, taşınmış klasörün içinde silinir: her dosya silinmeden hemen önce bağ
izlenmeden açılır ve özeti yeniden doğrulanır. POSIX'te (macOS, Linux) silme dosyaya tanıtıcılarla
iner: kasadan başlayarak her klasör bağ izlenmeden açılır, dosya o klasörün içinde açılıp okunur ve
silmeden hemen önce girdinin hala okunan dosya olduğu doğrulanarak aynı klasörden silinir; bir ara
klasör o anda bağla değiştirilse de kasa dışına ulaşılmaz. Silinemeyen ya da artık yerinde olmayan bir
dosya `deleted` listesine girmez. Bu adımda bir hata olursa dosya yedek klasöründe kalır ve sonuç onu
gösterir; yarım kalma veri kaybı yönünde değil, koruma yönündedir.

**Süreç yarıda ölürse.** Geri alma ancak süreç yaşıyorsa çalışır; elektrik kesilmesi ya da süreci
öldürmek geri almayı da durdurur. Hangi adımda ölündüğüne göre:

- Bağlar kaldırıldıktan ya da bir klasör taşındıktan sonra, kayıt yazılmadan önce: kayıt girdisi
  durur, bazı kökler boştur, taşınan klasör yedek klasöründe tam kopya olarak durur. Eşitleme bu adı
  çakışma sayar. `skill-remove --name <ad>` yeniden koşulur: plan kalan kökleri gösterir, uygulama
  kaldırmayı tamamlar. Yedek klasöründeki tam kopya kendiliğinden silinmez.
- Kayıt yazıldıktan sonra: kayıtta girdi yoktur, kökler boştur; yedek klasöründe değişmemiş dosyalar
  dahil tam bir kopya kalır. Hiçbir komut onu temizlemez; içindekini istersen elle silersin ya da geri
  taşırsın. Eşitleme temizdir, aynı ad yeniden içe aktarılabilir.
- Silme sırasında: silinmemiş dosyalar yedek klasöründe kalır; kasada başka bir yarım iş yoktur.

Kaldırmadan sonra aynı ad yeniden içe aktarılabilir. Eşitleme kaldırılan adı geri getirmez, taze bir
durum klasörüyle de: köklerde ondan bir şey kalmaz.

**Bilinen sınırlar.**

- Kilit makineye özeldir. Eşitlenen bir kasada başka bir makinede aynı anda çalışan içe aktarma ya
  da eşitleme bu kilidi görmez. Diğer makinenin durum klasöründeki taban çizgisi satırı, oradaki
  eşitleme adı hiçbir kökte bulamayınca kendiliğinden düşer.
- Windows'ta tanıtıcıyla silme (`dir_fd`) yoktur: silme yol üzerinden yapılır, yoldaki her klasör
  önce düz klasör olarak denetlenir. Denetim ile silme arasında bir ara klasörün bağla ya da junction
  ile değiştirildiği bir yarış orada kapsanmaz.
- Doğrulama ile silme arasında AYNI dosyaya (aynı girdiye, yerinde) yazılan bir değişiklik kapsanmaz:
  o değişiklik dosyayla birlikte silinir. Dosyayı açık tutup yazan bir program varsa kaldırmayı
  çalıştırma.
- Yedek klasöründe kalan `.v3-removed-*` klasörleri kendiliğinden silinmez.
- Adı görünmez karakter taşıyan ya da gösterim sınırını aşan dosyalar kayıtta kaçışlı ya da kesik
  yazılır; değişmemiş olsalar da silinmez, yedek klasöründe kalır.
- Kayıt yeniden yazılırken içe aktarmanın yazdığı biçime döner (girinti, ASCII kaçış); bilinmeyen
  alanlar ve girdiler korunur.
- Windows'ta başka bir programın açık tuttuğu dosya silinemez (`delete_failed`, yedek klasöründe
  kalır); içinde açık dosya olan klasör taşınamazsa uygulama geri alınır.

## Hangi öğe nasıl girer

| Öğe | Bugün | Hedef |
| --- | --- | --- |
| Tek skill klasörü (`SKILL.md` ve yanındaki dosyalar) | `skill-import` ile inceleme, sabitleme ve köken kaydıyla kopyalanır; `beyin.py parts` içinde listelenir, `skill-remove` ile kaldırılır | Silmeden kapatma ve yeniden açma |
| Birden çok skill taşıyan paket | Her skill klasörü ayrı ayrı | Paket düzenini tanıyıp skill'leri tek tek sunma |
| Ajan tanımı (Markdown) | Yol yok | Yalnız metin dosyası olarak, kapalı başlayarak |
| Kanca ya da MCP taşıyan paket | Yol yok | Kod taşıyan bileşenler içe aktarılmaz; listelenir. Etkinleştirme ayrı ve açık bir adımdır |
| Ağdan indirme | Çekirdekte yok | İsteğe bağlı ek pakette; indirilen klasör yine bu incelemeden geçer |

## Yol haritası

1. İnceleme adımı (`--plan`) ve bu belge (var).
2. Sabitleme ve köken kaydı: `--expect-sha256`, içe aktarılanın kaynağı ve özetiyle kaydı (var).
3. Dış parçaların listelenmesi (`beyin.py parts`) ve kaldırılması (`skill-remove`) (var).
4. Dış parçaların silinmeden kapatılması ve yeniden açılması.
5. Yaygın paket düzenlerinin tanınması (çok skill'li paketler); kod taşıyan bileşenler listelenir, içe aktarılmaz.
6. Ajan tanımları.
7. Kanca taşıyan paketler: varsayılan kapalı, bileşen başına açık onay.
8. İsteğe bağlı indirme paketi (`extras/`): sabit commit ya da özetle indirir, incelemeye verir.
