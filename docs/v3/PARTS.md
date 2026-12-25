# Parça sözleşmesi (taslak)

Beyin tek parça bir kurulum olmak zorunda değil. Bu belge, Beyin'in kasaya dokunan her
işini adı, sınırı ve anahtarı olan bir **parça** olarak tarif eder. Amaç şu üç şeyi
desteklenen bir yol haline getirmek:

- **Kapat:** İstemediğin parçayı kurma, güncelleme de onu geri getirmesin.
- **Devral:** Bir parçanın işini kendi dosyanla ya da kendi betiğinle yap; Beyin o yere
  dokunmasın ve bunu hata saymasın.
- **Yalnız bağlan:** Kasanın klasör düzenine, kural dosyalarına ve kancalarına dokunmadan
  indeks, arama ve bağlam al.

Hiçbir ayar yapmayan kullanıcı için bir şey değişmez: ayarsız kurulum bugünkü tam kurulumdur.

**Durum.** Parça kaydı (`beyin_v3_parts.py`), salt okunur `beyin.py parts` ve sözleşme
testleri var. [`.beyin-parts.json`](#beyin-partsjson) ile kişi şablonunu, companion başlangıç
notlarını, skill eşitlemeyi, iki istemcinin [kanca kayıtlarını](#kanca-kayıtları) ve
[receipt kapısını](#receipt-kapısını-devretmek) yönetebilirsiniz. Bu dosya olmayan kasada kurulum,
güncelleme, rollback ve kanca davranışı
değişmez. Aşağıda "hedef" diye işaretlenen maddeler sonraki dilimlerde gelir; sırası
[Yol haritası](#yol-haritası) bölümünde.

## Kavramlar

**Parça.** Beyin'in kasaya ya da oturuma yaptığı tek bir iş. Bu dilimde her parçanın kayıtta
şu alanları vardır: kimlik (`id`), tür (`kind`), kasada dokunduğu yollar (`paths`), anahtarı
(`switch`) ve varsa grubu (`group`). Bağlandığı kanca olayları, tuttuğu durum dosyaları,
getirdiği komutlar ve bağımlı olduğu parçalar sonraki dilimlerde eklenir (hedef).

Bir yol bir parçanın alanındadır, eğer kayıttaki bir dosya girdisine tam eşitse, `/` ile biten
bir klasör girdisinin içindeyse ya da açıkça desen olarak yazılmış bir girdiye uyuyorsa
(`.claude/scripts/beyin_v3*.py`; `*` tek bir adın içinde kalır). Dosya girdisi önek değildir:
`AGENTS.md.bak` ya da `beyin.py-notlar.md` kullanıcınındır. Birden çok girdi uyarsa en uzunu
kazanır: `.claude/scripts/beyin_v3_hermes_compat.py` çekirdeğin değil, Hermes adaptörünündür.
Hiçbir girdiye uymayan yol kullanıcınındır. Karşılaştırma büyük-küçük harfe duyarlıdır; büyük-küçük
harfe duyarsız bir dosya sisteminde kurucu küçük harfli bir `agents.md` dosyasına da yazar, kayıt
onu kullanıcının sayar (bilinen sınır).

**Tür.**

| Tür | Anlamı | Örnek |
| --- | --- | --- |
| `core` | Çekirdek. Kapatılamaz; diğer bütün parçalar buna bağlıdır. | `core/runtime` |
| `files` | Kasada kendi dosyaları olan parça. | `launchers`, `skills/beyin` |
| `region` | Kullanıcının dosyası içinde Beyin'e ait bir bölge. | `agents_block`, `hooks/claude` |
| `seed` | Kullanıcıya bırakılan başlangıç içeriği. Beyin onu yalnız yoksa yazar (companion notlarını yalnız ilk kurulumda); var olan dosyayı değiştirmez. | `seed/companion` |
| `job` | Kanca ya da arka plan işçisinin koştuğu, kasaya yazan iş. | `jobs/skill-mirror` |

Sonraki dilimlerde iki tür daha eklenir: kasaya yazmayan kanca işleri (bağlam, hatırlatma,
bildirim) ve dışarıdan içe aktarılan parçalar (bkz. [Dış parçalar](#dış-parçalar)).

**Durum.**

| Durum | Kurucu ve güncelleme | Doctor |
| --- | --- | --- |
| açık (`on`) | Parçayı kurar ve günceller. | Eksik ya da bozuksa uyarır (kişi şablonu hariç: silinen şablon için uyarmaz). |
| kapalı (`off`) | Yazmaz. Önceden kurduğu ve değişmemiş dosyayı kaldırır; kullanıcının değiştirdiği dosyayı yerinde bırakır. `seed` parçasında mevcut dosyaya dokunmaz. | Hata saymaz. Hariç tutulan adları listeler; kişi şablonu ayarı için satır yazmaz. |
| devralındı (`replaced`, Claude ve Codex kanca kayıtları) | Yazmaz, kaldırmaz, karşılaştırmaz. O yol ya da iş kullanıcınındır. | Hata saymaz; kullanıcının uygulamasını denetlemez. |

"Devralındı" yeni bir davranış değil, bugün dağınık duran sonuçların parça düzeyindeki adıdır:
kapalı bir parçanın kullanıcı tarafından değiştirilmiş dosyası yerinde kalır, kurucunun gömdüğü
skill'lerle (`beyin-kontrol`, `veri-cek`) aynı adlı kullanıcı skill'i korunur, yönetilen skill'e
yerel ek ayrı dosyada tutulur. Çekirdek devralınamaz:
indeks, kapsam ve yazma kuralları tek uygulamada kalır.

**İki eksen.** Bu sözleşme kurulum kapsamını tarif eder: hangi parça bu kasaya kurulur. Karar
kasaya aittir ve kasayla birlikte eşitlenir. İsteğe bağlı özelliklerin çalışıp çalışmadığı
(örnek: Yakala, zamanlanmış denetim) ayrı bir eksendir; bilgisayara özeldir ve bugünkü gibi
durum klasöründeki kendi ayar dosyalarıyla açılıp kapanır.

Bir parçayı kapatmak kullanıcının kararıdır ve geri alınır. Ürünün bir parçayı emekli etmesi
ayrı bir iştir: kurulu kopyaların kaldırılması kendi planını ve rollback yolunu ister.

**Anahtar.** Bir parçanın durumunun nerede tutulduğu. Bugün dört anahtar var:

- `.beyin-exclusions.json` içindeki on iki ad (`beyin.py preferences --exclude-component`,
  `--include-component`; [PREFERENCES.md](PREFERENCES.md)).
- Kendi ayar dosyası olan parçalar (örnek: `beyin.py preferences --person-template off`).
- `.beyin-parts.json` içindeki yeni parça adları: `seed/person-template`, `seed/companion`,
  `jobs/skill-mirror`, `jobs/receipt-gate`, `hooks/claude` ve `hooks/codex`
  ([aşağıda](#beyin-partsjson)).
- Anahtarı olmayan parçalar. Bunlar bugün kapatılamaz; kayıtta `switch: none` olarak görünür
  ve hangi dilimde anahtar alacakları yol haritasında yazar.

## Değişmezler

Sözleşmenin her dilimi bu kurallara uyar. İkincisi, üçüncüsü ve yedincisi bugün testle sabittir
(`tests/v3_parts_contract_test.py`, `tests/v3_parts_file_test.py`). Birincisi için
`tests/v3_hook_previous_release_test.py` önceki sürümün (bugün `v3.26.0`) kendi kurucusunu git
etiketinden çıkarıp aynı kasa yolunda çalıştırır ve kanca dosyalarını, kural dosyalarını, planı ve
güncelleme önizlemesini karşılaştırır; etiketi olmayan sığ bir klonda atlanır. O sürüme rollback
her dilimde elle koşulur.

1. **Ayarsız kurulum aynıdır.** Parça ayarı olmayan kasada kurulumun yazdığı dosyalar, kanca
   girdileri ve çıktılar bir önceki sürümle aynıdır. Bilinçli istisnalar:
   - Kullanıcı Beyin'in kanca girdisini başka bir gruba ya da sıraya taşıdıysa veya zaman aşımını
     pozitif bir tam sayıya değiştirdiyse yeniden kurulum ve güncelleme bunu korur (aşağıda
     [Kanca kayıtları](#kanca-kayıtları), Açık). Önceki sürüm girdiyi sona yeniden kuruyor, zaman
     aşımı değişikliğinde ise çakışma verip duruyordu. Dokunulmamış kasada baytlar aynıdır.
   - `--plan` JSON çıktısına alan eklenir: her zaman `hook_ownership` ve `diger_hooklar`; duruma göre
     `diger_hooklar_notu`, `preserved_rollback_version` ve `index_scope`. Var olan alanların değeri
     aynıdır. İnsan okunur güncelleme önizlemesi açık (`on`) kanca kayıtları için satır eklemez.
   - Claude Code ve Kiro kanca komutları betiği bulamazsa (kasanın adı ya da yeri değiştiyse)
     hiçbir şey yapmadan 0 ile çıkar. Codex komutu aynı kalır: değişen bir komut için Codex
     yeniden `/hooks` onayı isterdi.
2. **Sahipsiz dosya yoktur.** Varsayılan düzendeki bir kasada kurucunun ve bir tam kanca turunun
   (Claude Code'un bütün olayları ve ardından işçi) kasaya yazdığı her dosya tam bir parçanın
   alanındadır. Kasaya yeni bir dosya yazan değişiklik, o dosyayı bir parçaya bağlamadan giremez
   (`tests/v3_parts_contract_test.py`). Bugün kapsam dışında kalanlar: komutların yazdıkları
   (`receipt` ve `note-create` gibi, aşağıdaki kök ayarları hariç), adından ya da
   içeriğinden keşfedilen başka bir companion klasörü (gerçek yer durum klasöründeki
   `companion-bootstrap.json` içindedir) ve büyük-küçük harfe duyarsız dosya sistemlerinde küçük
   harfli kural dosyaları.
3. **Kayıt mevcut mekanizmayı kopyalamaz.** Hariç tutulabilen adlar ve yolları
   `beyin_v3_exclusions.EXCLUDABLE_COMPONENTS` ve `beyin_v3_managed.COMPONENT_PATHS`
   üzerinden okunur; kayıt bunlarla çelişirse test düşer.
4. **Kapalı parçaya dokunulmaz (hedef: bütün parçalar için).** Kurulum, güncelleme ve rollback
   kapalı parçanın dosyasını yazmaz. Bugün bu kurulum ve güncelleme için `.beyin-exclusions.json`
   adları ve kişi şablonu ayarı için, kurulum ve kanca işçisi için de `.beyin-parts.json`
   parçaları için doğrudur; okunamayan dosya bu parçaları açmaz, bekletir. Rollback ise önceki
   sürümün dosyalarını geri getirir; güncellemenin kaldırdığı hariç tutulmuş dosyalar da buna
   dahildir.
5. **Kapalı ya da devralınmış parça hata değildir (hedef).** Doctor bunları ayrı bir bilgi
   bölümünde gösterir; sağlık durumu bozulmaz.
6. **Eski sürümün okuduğu dosyaya yeni ad yazılmaz.** `.beyin-exclusions.json` ve
   `.beyin-preferences.json` bilinmeyen adı ve anahtarı reddeder; rollback sonrası eski sürüm
   bu dosyaları okur. Yeni parça adları ayrı bir dosyada tutulur (aşağıda).
7. **Yeni dosya ileri uyumludur.** Yeni parça dosyasını okuyan kod bilmediği parça adını,
   durum değerini ve üst düzey anahtarı reddetmez, dosyaya dokunmaz ve hiçbir komutu durdurmaz.
   Bilmediği ad ve anahtarı yok sayar; bildiği parçada bilmediği değeri "açık" saymaz, o parçayı
   bekletir. Böylece aynı tuzak bir daha kurulmaz.
8. **Bağımlılık açıktır, zincirleme sessiz değildir (hedef).** Başka bir açık parçanın bağlı
   olduğu parça kapatılmak istenirse komut durur ve hangi parçaların da kapatılması gerektiğini
   yazar. Çekirdek kapatılamaz.
9. **Kullanıcı verisi korunur.** Bir parçayı kapatmak kullanıcının yazdığı ya da değiştirdiği
   hiçbir dosyayı silmez; yalnız Beyin'in kurduğu ve değişmemiş dosyalar kaldırılır.
10. **Önce plan (hedef).** Parça durumunu değiştiren her komut önce hiçbir şey yazmayan bir
    plan gösterir; uygulama ya tamamlanır ya da hiç başlamamış gibi geri alınır. Sembolik bağ
    üzerinden yazılmaz.
11. **Kancaya ölçülmemiş iş eklenmez (hedef).** Parça durumunu kancada okumak, gecikme bütçesi
    ölçülmeden girmez; okunamayan ayar dosyası kancayı durdurmaz.

## Parçalar

Bu dilimin kapsamı kasaya dokunan parçalardır. Güncel liste her zaman `beyin.py parts`
çıktısıdır; aşağıdaki tablo onunla aynı kimlikleri ve anahtar metinlerini taşır (test bunu
karşılaştırır). Komutun gösterdiği durum ayardır, kurulu hal değil: hariç tutma bir sonraki
kurulum ya da güncellemede uygulanır, o zamana kadar bekleyen farkı `beyin.py doctor`
`pending_exclusions` alanında gösterir. Her parçanın yolları `--json` çıktısındadır.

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

`adapters` ve `skills` grup adlarıdır: altlarındaki bütün parçaları birlikte kapatırlar.

**Alan, sahiplik değildir.** Kayıt bir parçanın yazdığı alanı gösterir; alanın içindeki her
dosyanın Beyin'e ait olduğunu söylemez. `region` parçalarında dosyanın Beyin bölgesi dışındaki
kısmı, `jobs/skill-mirror` alanında kullanıcının skill'leri kullanıcınındır; kullanıcının
gömülü bir skill'le aynı adlı kendi skill'i de o skill parçasının alanında görünür. Sonraki
dilimler silme ya da üstüne yazma kararını bu eşleşmeyle vermez; o karar bugünkü gibi kurulum
manifestindeki dosya özetleriyle verilir.

`legacy/v2-runners`, V2'den geçen bir kasada eski çalıştırıcı betiklerin yerine yazılan emekli
taslaklardır. Değiştirilmemiş eski betikler için yazılır; değiştirilmiş bir betik yalnız kurucuya
`--accept-customized-legacy` verilirse yeniden yazılır, `--keep-customized-legacy` ile yerinde
kalır (kayıtta yine bu parçanın alanında görünür). Anahtarı yoktur.

Üç skill kökü `.agents/skills/`, `.claude/skills/` ve `.kiro/skills/` klasörleridir. Başlangıç
skill'lerinin klasörleri kendi parçalarınındır; köklerdeki diğer her şey, kullanıcının kendi
skill'i de, `jobs/skill-mirror` parçasının alanındadır: işçi bu skill'leri üç kök arasında
eşitler. `skills` grubunu kapatmak bu eşitlemeyi durdurmaz; onu `.beyin-parts.json` içinde
`jobs/skill-mirror` kapatır. Eşitleme bağ kurabildiği yerde
bağ kurar; kopyaladığı yerde (Windows'ta her zaman) yazdığı kökün yanındaki `.skill-backups/`
klasörünü de açar.

`seed/companion` başlangıç notlarını varsayılan klasöre yazar. Kasada adı ya da içeriğiyle
tanınan başka bir companion klasörü varsa notlar oraya yazılır; kayıt bugün yalnız varsayılan
yeri bilir.

**Klasör seçimi önerisi (henüz uygulanmadı).** Birden çok aday bulunan veya başka bir
sistemin de `echo` adlı klasörü olan kasalar için `.beyin-parts.json` üst düzeyinde
`"companion_directory": "Hafıza"` tek bir mevcut kök klasörü seçebilir. Seçim ad sezgisinden
önce gelmeli. Geçersiz ad, bağlantı, eksik klasör veya eski `companion-bootstrap.json` ile
uyuşmazlıkta seçim beklemeli ve `--plan` nedenini göstermeli. Bu karar kurucu, işçi, triage
ve hijyenin bugün ayrı okuduğu işaretçiyi birlikte ele almayı gerektirir. Hiçbir dosya taşınmaz.

Kendi düzenini kullanan bir kasada en çok sürtünme çıkaran dört iş companion başlangıç notları,
skill eşitleme, Claude Code ve Codex kanca girdileridir. Dördü de `.beyin-parts.json` ile kapanır.

### Kök dosyaları ve kaldırma

`core/runtime` kasanın `.beyin-exclusions.json`, `.beyin-parts.json`, `.beyin-preferences.json`,
`.beyin-person-template.json`, `.beyin-daily-layout.json`, `.beyin-note-language.json`,
`.beyin-projects.json`, `.beyin-workspaces.json` ve `.beyin-remote.json` ayarlarını tanır.
Kayıt yalnız bu adları kapsar. Kaldırma kullanıcı kararlarını yerinde bırakır. `core/note-lock`
dizinini (`.beyin-note-write/`) yalnız içinde kilitten başka bir şey yoksa siler; not yedeği varsa ya
da o anda bir yazıcı çalışıyorsa dizin kalır. Kayıt bir silme listesi değildir.
Kurucunun yönettiği çalışma zamanı işaretçisi için mevcut manifest kuralları geçerlidir.

## Ayarın yeri

| Dosya | Ne tutar | Kim okur |
| --- | --- | --- |
| `.beyin-exclusions.json` (kasa) | Bugünkü on iki ad. Biçimi ve ad listesi değişmez. | Hariç tutma dosyasını tanıyan her kurulu sürüm |
| `.beyin-parts.json` (kasa) | Yeni parça adlarının durumu (`on`, `off`, kanca kayıtlarında ayrıca `replaced`). Bilinmeyen parça adı ve anahtar yok sayılır; bilinen parçada bilinmeyen değer o parçayı bekletir. Dosyaya dokunulmaz. | Bu dosyayı tanıyan sürümler; eski sürüm dosyayı hiç okumaz |

Yeni dosyanın kasada durmasının nedeni: parça kararı kasanın özelliğidir. Aynı kasayı açan
ikinci bir bilgisayarda kurucu, o bilgisayarın durum klasörü henüz yokken çalışır; karar durum
klasöründe olsaydı kurucu ilk çalıştığında kapalı parçayı kasaya yazardı. Ayarı farklı iki
bilgisayar da aynı kasadaki dosyaları birbirine karşı kaldırıp yeniden kurardı.

Bilinen sınır: bu dosyayı tanımayan bir sürüme rollback yapılırsa o sürüm yeni adlarla
kapatılan parçaları açık sayar ve yeniden kurar. `.beyin-exclusions.json` adları rollback'te
bugünkü gibi çalışır. Dosya rollback'te silinmez; yeniden güncelleyince karar geri uygulanır.

### `.beyin-parts.json`

Kasanın kökünde, kasayla birlikte eşitlenen, kullanıcının elle yazdığı dosya. `beyin.py parts` ve
`doctor` yalnız okur. Beyin onu tek durumda yazar: gizli dosyaları silinmiş bir kasa kurucuyla
onarılırken dosya da yoksa, kurulum kaydının kapalı gösterdiği istemci kancaları (`hooks/claude`,
`hooks/codex`) yeniden açılmasın diye. Öbür parçaların kararı kayıtta durmaz, onları yeniden yazman gerekir.

```json
{"version": 1, "parts": {"seed/person-template": "off", "seed/companion": "off", "jobs/skill-mirror": "off"}}
```

- Bu dosyanın yönettiği parçalarda `off` ve `on` geçerlidir. Kanca kayıtlarında `replaced` de
  geçerlidir. Dosyada olmayan parça açıktır; `on` yazmak da aynıdır.
- `seed/person-template` kapalıysa kurulum planı, kurulum ve güncelleme `📋 Templates/Kisi.md`
  dosyasını atlar. Şablonu silip geri gelmesini istemiyorsanız bu parçayı kapatın. Eski
  `preferences --person-template off` kararı da geçerlidir. Yeniden tohumlamak için iki ayar da
  izin vermelidir. Ayarsız kasada eskisi gibi eksik şablon oluşturulur.
- `seed/companion` kapalıysa kurucu ve işçi başlangıç notlarını oluşturmaz. Klasör adının
  `echo` ile bitmesi, içindeki kimlik dosyaları veya eski `companion-bootstrap.json` onu seçtirmez.
  Açılış ve sıkıştırma sonrası devir kartı, düzenleme uyarıları, doctor, triage, recap, journey,
  talimat bağlantıları ve web envanteri bu klasörü companion olarak kullanmaz.
  `companion-compact` taşıma yapmaz. Genel kelime sınırı da devir dosyalarını arşivlemeyi önermez.
  Yönetilen talimat bloğu ve ürünün skill'leri bir sonraki kurulum veya güncellemede değişir.
  Kullanıcının yazdığı talimatlar korunur. Bu seçim indeks dışlama sağlamaz.
- `jobs/skill-mirror` kapalıyken kanca işçisi skill'leri kökler arasında kopyalamaz,
  bağ kurmaz ve `.skill-backups/` açmaz; `beyin.py skill-sync` hiçbir şey yazmadan kapalı
  olduğunu söyler. `beyin.py skill-import` bütün kökleri eşitlediği için parça kapalıyken hiçbir
  şey yazmadan hata verir; skill klasörünü elle kopyalayın ya da parçayı açın (`--plan` incelemesi
  bunu henüz göstermez).
- Kapatmak silmez: daha önce oluşturulmuş notlar ve skill kopyaları yerinde kalır; Beyin yalnız
  onları yazmayı ve yeniden oluşturmayı bırakır. Karar kurulumda ve bir sonraki kanca işçisi
  turunda uygulanır. Açılış ve düzenleme denetimleri de güncel kararı okur. Receipt kapısı kararı
  ayrıca her kanca olayında okunur. Yarım bir güncellemede okuyucu yüklenemezse kasada
  `.beyin-parts.json` olduğu sürece işçi isteğe bağlı işlerini (companion, skill eşitleme,
  receipt kapısı) atlar ve açılış companion bölümünü göstermez. Eşitleme sürer.
- Bu sürümün tanımadığı parça adı ya da üst düzey anahtar hata değildir: yok sayılır. Hariç
  tutma adları (`.beyin-exclusions.json` tek yeridir), çekirdek parçalar ve bu dosyayla
  kapatılamayan parçalar da yok sayılır; `beyin.py parts` bunları nedeniyle listeler.
- **Beklemede.** Kasa kapalı bir parçanın yeniden açılıp kasaya yazmasından korunur:
  - Bozuk dosya (boş, geçersiz JSON ya da UTF-8, nesne olmayan içerik ya da `parts`, iki kez
    yazılmış anahtar, sembolik bağ, klasör, okunamayan ya da 64 KB'tan büyük dosya, git çakışma
    işaretli dosya) bu dosyanın açıp kapattığı her parçayı bekletir.
  - Bilinen bir parçanın desteklemediği değer (yazım hatası, `false`, `seed/companion` için
    `replaced`) o parçayı bekletir. Böylece daha yeni sürümlü ikinci bir
    makinenin ya da rollback'in bıraktığı karar "açık" diye okunmaz.

  Bekleyen parçaya dokunulmaz. Mevcut kanca kayıtları korunur. Skill eşitleme beklemedeyse
  `skill-sync` ve `skill-import` yazmadan hata verir. Kancalar ve eşitleme çökmeden sürer. `beyin.py
  parts` parçayı `bilinmiyor` gösterir ve nedenini yazar; `doctor` bozuk dosyayı "Bozuk dosya"
  satırında, bilinmeyen değeri ayrı bir satırda bildirir ve sağlık durumu `needs_attention` olur;
  kurulum çıktısında `companion` `held` görünür. Dosya düzelince bir sonraki kurulum ya da işçi
  turu parçayı yeniden çalıştırır. Dosyayı silmek bu dosyadaki kararları kaldırır.

  Neden açık değil de beklemede: açık kalmak kullanıcının kapattığı parçayı sessizce geri getirir;
  companion notları ve skill kopyaları kasaya yazılır, kullanıcının aynı yerdeki dosyalarıyla
  çakışabilir ve geri alınması elle iş ister. Beklemek bu isteğe bağlı işleri dosya
  düzelene kadar erteler; hiçbir şey silinmez. Aynı ilke Jev'in uzak istek kuralında da geçerli
  ([JEV.md](JEV.md)): bozuk dosya izin vermez.

### Kanca kayıtları

Örneğin Claude için kendi dağıtıcınızı kullanıp Codex kaydını kapatabilirsiniz.

```json
{"version": 1, "parts": {"hooks/claude": "replaced", "hooks/codex": "off"}}
```

Önce yeni kurucuyla `python3 scripts/install_v3.py --vault KASA --state DURUM --plan` çalıştırın.
`hook_ownership` her istemcinin durumunu ve dosya başına yapılacak işi gösterir.
Bu sürümden itibaren `beyin.py update --plan` da aynı bölümü gösterir. Eski güncelleyici
bu alanı gösteremez. Karar bir sonraki kurulum veya güncellemede uygulanır.

- **Devralındı** (`replaced`). Claude'un iki ayar dosyasını veya Codex'in hem kanca dosyasını
  hem `config.toml` dosyasını kullanıcı yönetir. Beyin bu dosyaları karşılaştırmaz, düzeltmez,
  kaldırmaz. Önceden eklenmiş bir kayıt varsa o da olduğu gibi kalır. Çift çağrıyı önlemek için
  eski kaydı kendi dağıtıcınızla değiştirin veya `off` uygulayın. Kayıt dosyada durdukça kurulum
  kaydı kanıt olarak saklanır (`retained_hooks`), böylece sonradan seçilen `off` onu yine
  kaldırabilir. `--plan` (`hook_ownership.<parça>.registered`), `doctor`
  (`hook_registrations_left`, yalnız bilgi) ve `--uninstall` sonucu hala Beyin'i çağıran dosyayı
  ve olayları gösterir. Kaldırma bu dosyaya dokunmaz; çalıştırıcı silindiği için girdiyi siz
  kaldırın.
- **Kapalı** (`off`). Yeni kayıt eklenmez. Kurucu önceki kurulumdan doğrulayabildiği kaydı
  kaldırır (`retire`). Kullanıcı dosyası kurulumdan önceki haline dönebiliyorsa özgün baytları
  geri gelir. Özgün dosyada Beyin'in eski bir kaydı varsa (başka bir makineden eşitlenmiş ya da
  kaydı kaybolmuş bir kurulumun) özgün baytlar geri gelmez: dosya Beyin kayıtları çıkarılmış
  haliyle kalır, yoksa `off` o çalıştırıcıyı yeniden kaydederdi. Sonradan eklenmiş kullanıcı alanları varsa kaldırmadaki JSON birleştirme kuralı
  geçerlidir, biçim değişebilir. Sahipliği doğrulanamayan değişmiş dosya olduğu gibi kalır
  (`preserved_excluded`). Yalnız doğrulanan kayıt kaldırılır: kurulumun kaydetmediği bir
  `-EncodedCommand` dağıtıcısı Beyin'in çalıştırıcısını çağırsa da kullanıcınındır ve kalır
  (kaldırmada da). Yalnız `skip` görünen dosyalara yazılmaz.
- **Açık** (`on`). İlk kayıtta altı olaya birer grup eklenir (`register`). Claude'un varsa
  ortak ayarından eski kayıtlar temizlenir (`clean_legacy`), Codex'te kancalar etkinleştirilir
  (`enable`). Güncelleme kayıtlı komutun grup ve grup içindeki yerini, pozitif tam sayı
  zaman aşımını korur. Komutu sarmak, silmek veya eşleştiriciyi değiştirmek sahipliği belirsiz
  kılar. Açıkken çakışmada yazmadan durulur. Kendi komutunuz için `replaced` seçin.
  Girdi dosyadan silindiyse (örneğin izinleri sıfırlamak için dosya silindiğinde) `doctor`, o
  istemcide daha önce olay gözlendiyse bunu `hook_paths.missing` altında dosya ve olaylarla
  gösterir. `python3 beyin.py hook-reconcile` kurulumun yazdığı girdileri geri ekler; dosyadaki
  öteki ayarlarınız kalır, önceki hali `.bak` olarak saklanır.

Doctor kapalı ve devralınmış kayıtları bilgi olarak gösterir. Bu ayarlar çalışan bir betiği
durdurmaz. Kanca işleri, diğer istemciler ve sistem genelindeki kayıtlar ayrıdır.
Geri alma kapalı, devralınmış veya bekleyen istemci dosyalarını yedekten geri yazmaz.
Yarıda kalan bir kurulum, güncelleme, geri alma ya da kaldırma kaldığı yerden sürerken, bu arada
bir istemcinin kararı değiştiyse (örneğin başka bir makineden `replaced` geldiyse) o istemcinin
kanca dosyalarına yazmaz; kurulum kaydı dosyanın o anki haline uyar. Kaldırma, `on` ya da `off`
istemcide Beyin kaydını yine çıkarır.
Geri dönülen eski sürüm bu ayarları bilmez. Eski kurucuyla tekrar kurarsanız kayıtları
yeniden ekleyebilir.

Antigravity için `harnesses/antigravity`, Kiro için `adapters/kiro`, OMP için `adapters/omp`,
OpenCode için `adapters/opencode` eski hariç tutma adlarıdır. Pi yalnız `adapters` grubuyla
kapanır. Codex yapılandırması `hooks/codex` ile birlikte yönetilir, ayrı anahtarı yoktur.

### Receipt kapısını devretmek

Kasanın kendi iş kaydı ve Stop kancası varsa kökteki `.beyin-parts.json` dosyasında
`parts` nesnesine şu kararı ekleyin. Diğer parça kararlarını koruyun.

```json
{"version": 1, "parts": {"jobs/receipt-gate": "off"}}
```

Yeniden kurulum gerekmez. Karar bir sonraki kanca olayı ve eşitlemede geçerlidir.
`python3 beyin.py parts --human` ile kontrol edin. Beyin başka bir motorun kayıtlarını
aramaz, biçimini yorumlamaz ve kendi oturum kimliğiyle eşleştirmez. Kullanıcının
kancasını kurmaz veya sınamaz. İsterseniz `beyin.py receipt` ile ürünün kendi
deposuna elle kayıt gönderebilirsiniz.

| Yol | Kapalıyken davranış |
| --- | --- |
| Kasa ve global köprü | PostToolUse ve CLI yazmaları düzenleme işareti açmaz. Stop kabuk düzenlemesi aramaz, oturum receipt'ini sorgulamaz, receipt veya öğrenim için bloklamaz. Sonraki istemde bekleyen hatırlatmayı teslim etmez. |
| Ek bildirimler | Receipt bildirimi ve tur sayacı, receipt isteyen bağlam doluluk uyarısı, Hermes'in 15 mesajlık hatırlatması ve açılıştaki bağlantısız öğrenim uyarısı susar. |
| İşçi ve eşitleme | Receipt kontrol noktası kaydetmez. Kuyrukta kalan kapalı dönem olaylarını yeniden açınca da saymaz. `receipt-gaps.json`, günlük receipt görünümü ve `knowledge/v3/outcomes.md` üretmez, mevcut görünümleri kaldırmaz. |
| Açılış ve doctor | Eski kanca raporundaki sayıları kullanmaz. Açılışta eksik kayıt uyarısı yoktur. Doctor kapalı parçayı bilgi olarak gösterir. `potential_missing_receipts` ve `receipt_coverage` değeri `null` olur. |
| Ajan talimatları | Köprü açılışı ürün receipt'i istemez. Normal SessionStart bağlamı gelirse ajana AGENTS.md, CLAUDE.md ve skill'lerdeki ürün receipt talimatlarını atlamasını söyler. Kancası devralınmış kasada bu açılış gelmediği için yönetilen AGENTS.md bloğu da bir sonraki kurulum veya güncellemede receipt istemeyi bırakır ve aynı atlama cümlesini taşır. Skill metinleri ve OpenBot skill metni değişmez; blok yoksa (`agents_block` kapalı) bu metinler hala receipt isteyebilir. |

Olay kuyruğu, bağımsız yazma günlüğü, `[kaydetme]` tercihi, ürünün daha önce aldığı
receipt'ler ve son kayıt bağlamı korunur. İşaretçiler durum klasöründedir. Kayıtta
varsayılan görünüm yolları bulunur. `flat` düzeninde `daily/YYYY-MM-DD.md` üretimi de
durur. Bu yol insan notu da olabildiği için yalnız adına bakarak parçaya bağlanmaz.
Eski işaretçiler ve sayım dosyası silinmez. Aynı oturumda yeniden açarsanız önceki
işaretçiler yeniden etkili olabilir. Açmak için `on` yazın veya yalnız bu girdiyi kaldırın.
Bu adı tanımayan sürüme dönünce kapı yeniden çalışır.

`BEYIN_V3_NO_RECEIPT_REMINDER=1` eskisi gibi süreç düzeyinde hatırlatmayı susturur.
Tek başına kapsam sayımını ve görünüm üretimini kapatmaz. `on` bu değişkeni geçersiz
kılmaz. `off` veya beklemede durumunda `BEYIN_V3_RECEIPT_REMINDER=context` dahil
hiçbir hatırlatma tercihi kapıyı açmaz.

Okunamayan dosyada kapı da **bekler**. Sahibinin kim olduğunu bilemediğimiz için
ikinci bir Stop engeli ve yanlış eksik kayıt uyarıları üretmeyiz. Kendi kancası olmayan
kasada bu sürede otomatik kontrol yoktur. Doctor bu nedenle ayar sorununu
`needs_attention` olarak bildirir. Dosyayı düzeltene kadar gerekirse elle kayıt gönderin.

Normal oturum açılışında okunamayan `.beyin-parts.json` için bekleyen kararların
adları gösterilir. Yalnız bir değer tanınmıyorsa uyarıda sadece o parça yer alır.
Örneğin `hooks/codex` beklerken mevcut kanca kaydı korunur. Bilinçli `off` ve
`replaced` seçimleri uyarı üretmez. Dosyanın JSON sözdizimini ve parça değerlerini
düzeltip `beyin.py doctor` çalıştırın.

Uyarı açılış bağlamında, Claude ve Codex için ayrıca `systemMessage` alanında yer alır.
İstem bağlamı süre sınırını aşarsa ayrı bir uyarı gelir. İstemci geçerli bir oturum
kimliği gönderdiğinde ve durum dizini yazılabildiğinde her uyarı oturum teslim
kaydında bir kez işaretlenir. Kayıt silinirse veya süresi dolarsa uyarı tekrar gelebilir.
Kancayı devralan sistemlerde ürünün açılışı çalışmayabilir.

Kanca maliyeti için macOS üzerinde Python 3.15 ile geçici kasada, yedi kez biner çağrının
ortancası ölçüldü. `receipt_gate_enabled` dosya yokken tek `lstat` ile yaklaşık 7 µs,
kapalı ayarda 54 µs, bozuk JSON'da 76 µs sürdü. Modül yüklemesiyle ilk kapalı okuma
8,2 ms sürdü. Bunlar yalnız karar süresidir. İşçi her turda tek okuma yapar.

## Birlikte yaşama kuralları

Kendi düzeni olan bir kasada Beyin şu kurallarla çalışır. "Bugün" yazanlar bu sürümde
geçerlidir.

- **Klasör düzeni.** Arama, indeks ve bağlam Markdown notlarını belli bir klasör düzeni
  beklemeden okur; yalnız şunları her zaman atlar: nokta ile başlayan klasör ve dosyalar,
  `node_modules`, `receipts` ve `__pycache__` klasörleri, kasa sınıfı adlar taşıyan klasörler (`Kasa`, `Şifreler`, `Özel`, `Private` gibi),
  kural ve ayar dosyası adları (`AGENTS.md`, `CLAUDE.md`, `SKILL.md` gibi), `setup-` ile başlayan
  dosyalar ve dosya eşitleme servislerinin çakışma kopyaları. Ek klasör adları `index.json` ile
  dışarıda bırakılır (bugün). Beyin'in kendi klasör açan parçaları ayrı parçalardır: `seed/*`
  bugün kapatılabilir; sonraki dilimlerde kayıt, görev ve görünüm depoları da kapatılabilir ya
  da yeri gösterilebilir olmalıdır (hedef).
- **Kullanıcının kancaları.** İstemci başına [kanca kayıtları](#kanca-kayıtları) ayarı geçerlidir.
  Ayar yoksa aynı olaya bağlı kullanıcı kancaları korunur; Beyin kendi grubunu sona ekler ve
  kaldırırken yalnız kendi grubunu çıkarır. Beyin'in de kancası olan bir olayda başka bir aracın
  kancası varsa kurucunun `--plan` çıktısı (`diger_hooklar`) ve `doctor` (`katman.diger_hooklar`)
  bunu dosya, olay ve kısaltılmış ad (programın ya da yorumlayıcının çalıştırdığı betiğin dosya
  adı; yalnız bu konumlardan okunur, betiğe benzeyen bir argüman bile ad sayılmaz, argüman ve
  ortam değişkeni gösterilmez) ile bildirir. Yalnız bilgidir: sağlık durumunu değiştirmez, kurulum o
  kancalara dokunmaz. Öbür kanca da bir hafıza motoruysa ve kayıt açıksa iki motor aynı olaylarda
  çalışır: bağlam iki kez eklenir, Stop iki kez durur. Bunu önlemek için kaydı `replaced` ya da
  `off` yapın.
- **Kural dosyaları.** `agents_block` kapalıyken Beyin `AGENTS.md` ve `CLAUDE.md` dosyalarına
  yazmaz (bugün). Kapalıyken oturum bağlamı da bu bloğa atıf yapmamalıdır (hedef).
- **Skill'ler.** Kurucunun gömdüğü skill'lerle (`beyin-kontrol`, `veri-cek`) aynı adlı
  kullanıcı skill'i korunur, üstüne yazılmaz. Yönetilen başlangıç skill'leriyle (`beyin`,
  `beyin-doktor`, `beyin-guncelle`) aynı yerde kullanıcı dosyası varsa ilk kurulum çakışma
  bildirip durur ve hiçbir şey yazmaz (bugün). Kullanıcı
  skill'lerinin kökler arasında eşitlenmesi ayrı bir parçadır (`jobs/skill-mirror`) ve
  `.beyin-parts.json` ile kapatılır (bugün).
- **Gizli alanlar.** Parça kapatmak gizlilik kapsamını değiştirmez; indeks dışı klasörler
  ayrı ayardır ([PREFERENCES.md](PREFERENCES.md), `index.json`).

## Dağıtıcıdan istem bağlamı alma

Kendi dağıtıcınızdan kurulu kasanın kökünde şu komutu çağırın.

```sh
printf '%s\n' '{"hook_event_name":"UserPromptSubmit","prompt":"Turnusol feneri","session_id":"abc"}' |
  python3 beyin.py hook run prompt-context --harness claude --budget-ms 800
```

Standart girdiye tek bir UTF-8 JSON nesnesi yazıp akışı kapatın (en çok 1 MiB).
`prompt` metin veya metin bloklarıdır. Olay adı verilirse `UserPromptSubmit` olmalıdır.
`session_id`, `project` ve `cwd` isteğe bağlıdır. Standart çıktı her zaman JSON'dur.
Örneğin süre bitmişse şu biçimde döner.

```json
{"contract_version":1,"elapsed_ms":18.2,"timed_out":true,"context":"","truncated":false}
```

- **0** ile dönen sürüm 1 yanıtında yalnızca dolu `context` alanını kaynak verisi olarak
  iletin. `truncated` metin sınırı nedeniyle kısaltmayı veya kaynak atlandığını bildirir.
  Bozuk olay, kapalı istem bağlamı, `no_memory: true`, okunamayan indeks veya sonuç
  bulunmaması normalde boş metin verir. **2** komut kullanımı, **1** kurulum veya
  çalıştırma hatasıdır. Hata, bilinmeyen sürüm veya okunamayan yanıtta oturumu sürdürün.
- `elapsed_ms` CLI işinin süresidir. İsteğe bağlı tam sayı `--budget-ms` ile 3800 ms
  sınırının küçüğü uygulanır. Süre dolarsa `timed_out` doğru olur ve metin boş döner.
  Python açılışı, kurulum ayarını okuma ve süreç kapanışı bu ölçümün dışındadır.
  Kesin duvar saati sınırı için dağıtıcı da süreci zaman aşımıyla çağırmalıdır.
- İş mevcut yerel indeksi ve pasaj önbelleğini okur. Kasaya veya durum klasörüne yazmaz,
  eşitleme yapmaz, kuyruk işlemez, işçi başlatmaz, Jev çağırmaz, receipt hatırlatmaz.
  İndeksin ve önbelleğin güncelliğini dağıtıcı yönetir (aşağıda). Tam kancanın oturum özeti,
  teslim kaydı ve istemciye özel yanıt zarfı bu işin kapsamı dışındadır. Komut kanca kaydını
  değiştirmez.

### Pasaj önbelleğini ve indeksi güncel tutmak

Kancalar ürünün elindeyken istem kancası pasaj önbelleğini (durum klasöründe
`passages.sqlite3`) turdan tura kendisi kurar. Kancalar `replaced` ya da `off` iken bunu
yapan kimse yoktur (arka plandaki ısıtma da kancanın işçisindendir) ve iş önbelleğe yazmaz. Önbellek eksikken büyük bir kasada iş süreye
sığmaz ve her çağrıda boş döner; kendiliğinden ısınmaz. Dağıtıcınız bu yüzden istem yolunun
dışında, arka planda şu komutu çalıştırmalıdır:

```sh
python3 beyin.py sync --passages
```

- **Ne zaman.** Kurulumdan ve güncellemeden sonra bir kez, sonra kasada notlar değiştikçe (örneğin
  projeksiyon işçiniz her geçişten sonra). Komut önce düz `sync` gibi indeksi günceller,
  sonra önbelleği tamamlar. Bitince sıradaki `hook run prompt-context` çağrısı önbellekten
  cevap verir.
- **Düz `sync` önbelleğe dokunmaz** ve eskisi kadar hızlı kalır. Değişen notların pasajları
  bir sonraki `--passages` çalışmasına kadar her istemde yeniden hesaplanır. Birkaç not için
  bu yalnız yavaşlatır; çok sayıda değişiklikte iş yine boş dönebilir.
- **Maliyet.** `--passages` her kaynağı bir kez daha okur ve yalnız değişen notların
  satırlarını yazar. Boyut sınırı yoktur. Değişmemiş kasada önbellek yeniden yazılmaz. Gerçek bir kasanın kopyasında ölçülen süreler aşağıda.
- **Durdurulursa.** Çalışma beş saniyelik adımlarla ilerler ve her adımda ilerlemeyi kaydeder.
  Kesilen bir ısıtma sonraki çalışmada kaldığı yerden sürer.
- **Sonuç.** JSON çıktısında `passages.status`: `complete` önbellek hazır demektir.
  `pending`, önbelleğin yazılamadığını (durum klasörü yazılamıyor, disk dolu ya da dosya o sırada
  başka bir süreçte açık) bildirir. `error` beklenmeyen bir hatadır;
  indeks yine güncellenmiştir.
- **Kapsam.** Önbellek, `project` vermeyen istemlerin havuzu için tamamlanır. `project`
  veren istemler aynı pasajları kullanır, yalnız kelime sıklıklarını her çağrıda yeniden sayar.

**Ölçüm** (gerçek bir kasanın kopyası, 8.664 not, 8.433 kayıtlık pasaj havuzu; macOS,
Python 3.11, başka test koşuları süren makinede yük ortalaması 6-12; tek koşu). Her istem ayrı
süreçte `hook run prompt-context --budget-ms 3800` ile çalıştı.

| Durum | Komut süresi | İstem bağlamı |
| --- | ---: | --- |
| Önbellek yok, her istem arasında düz `sync` (0,7-1,5 sn) | | 15/15 zaman aşımı, önbellek oluşmadı |
| `sync --passages`, soğuk | 9,9 sn (ısıtma 9,2 sn), önbellek 110 MB | sonraki 45 istemin 45'i, ilki dahil; iş p50 1,5 sn, p95 2,5 sn |
| `sync --passages`, bir not değişmiş | 3,2 sn (ısıtma 2,5 sn) | 10/10 |
| `sync --passages`, değişmemiş kasa | 1,8 sn (ısıtma 1,1 sn); düz `sync` 0,7 sn | önbellek yeniden yazılmadı |

Önbellek dolu olsa da bu kasada 1.200 ms bütçe yetmedi (45/45 zaman aşımı): sürenin çoğu
kaynakların tazelik denetimine gidiyor. Kısa bütçe için indeks kapsamını daraltın
([PREFERENCES.md](PREFERENCES.md), `index.json`).

## Yalnız bağlan

Hedef tanım: kasaya hiçbir dosya yazmadan, kural dosyalarına ve kancalara dokunmadan indeks,
arama ve bağlam. Bu ayrı bir çalışma kipi değildir: `core` dışındaki bütün parçaların kapalı
olduğu ve çekirdeğin kasa dışında durduğu bir profildir. Aynı çekirdek, aynı kapsam ve gizlilik
kuralları çalışır; değişen yalnız kasaya ne kurulduğudur.

Bugün buna en yakın yol kurulumsuz kaynak komutudur:

```sh
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" init
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" sync
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" context "..."
```

Bu yol kasaya yazmaz, ama kanca, güncelleme ve rollback sunmaz. Kurulu bir "yalnız bağlan"
profili için çekirdeğin kasa dışında durabilmesi gerekir; bu ayrı bir tasarımdır ve Workspace,
Köprü ve Kapı'nın tek modelde birleşmesi tartışmasıyla birlikte ele alınır.

## Dış parçalar

Dışarıdan gelen bir skill ya da paket de bir parçadır: kimliği ve dokunduğu yollar bilinir, elle
kaldırılabilir. Dış içerik güvenilmezdir; içe aktarma kod çalıştırmaz ve ağ kullanmaz. Ayrıntı:
[DIS-PARCALAR.md](DIS-PARCALAR.md).

## Yol haritası

Her dilim ayrı ve küçük bir PR'dır; sıra bağımlılığa göredir.

1. Parça kaydı, `beyin.py parts`, sözleşme testleri.
2. `.beyin-parts.json` ve ilk yeni anahtarlar: `seed/person-template`, `seed/companion`, `jobs/skill-mirror` (var).
3. Aynı sürümde uygulama: parça durumu değişince bir sonraki sürümü beklemeden uygulanması.
4. `hooks/claude` ve `hooks/codex` için kapalı ve devralındı durumları (var).
5. Kasaya yazmayan kanca işlerinin kaydı ve iş başına anahtar. Bugün var olanlar: tek bağımsız iş
   `hook run prompt-context` ve receipt kapısı anahtarı `jobs/receipt-gate`.
6. Doctor'da parça bölümü: kapalı ve devralınmış parçalar bilgi olarak.
7. Kayıt, görev ve görünüm depoları için parça ve yer ayarı.
8. Yalnız bağlan profili.
