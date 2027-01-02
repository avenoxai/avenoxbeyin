# Birden çok makinede kullanım

Beyin'in kendi eşitleme servisi yoktur. Kasayı Git ile ya da bir dosya eşitleme servisiyle taşırsın. Kural kısadır:
**notlar eşitlenir, kurulum dosyaları ve yerel durum klasörü (state) eşitlenmez.** Her makinede Beyin'i ayrı kur ve
ayrı güncelle; makine kendi indeksini kasadaki Markdown'dan kurar.

Telefon, tablet ve hazır Git eşitleme komutu için: [DEVICES.md](DEVICES.md). Windows'ta `python3` yerine `py -3` yaz.
Aşağıdaki `scripts/install_v3.py` komutlarını, indirip doğruladığın sürüm paketinin klasöründe çalıştır
([SETUP-V3.md](../../SETUP-V3.md)).

## Hangi mesajı gördün?

| Mesaj | Bak |
| --- | --- |
| `Git makineye özel kurulum dosyalarını izliyor`, `tracked_machine_files` | [İzlenen makine dosyaları](#doctor-gitte-izlenen-makine-dosyaları) |
| `Reinstall conflict: managed file changed` | [Öbür makinenin dosyası geldiyse](#kurulum-dosyası-çakışması) |
| `Oturum kaydı satır sonu`, `receipt_line_endings` | [Satır sonu](#satır-sonu-coreautocrlftrue-ve-receiptler) |
| `dirty_worktree` ya da `conflict`, dosya hep `.obsidian/workspace.json` | [Dosyayı Git'ten çıkar](#daha-önce-izlenen-kurulum-dosyalarını-ayırmak) |
| `.gitattributes` eksik ya da `merge=union` uyarısı | [Önerilen `.gitattributes`](#önerilen-gitattributes) |
| Komutlar iki kasa yolu yazıp duruyor; `runtime belongs to another vault`, `State is bound to another vault path`, `Rebind refused` | Taşıdıysan [Kasayı taşımak](#vaultu-başka-klasöre-ya-da-hesaba-taşımak), taşımadıysan [Öbür makinenin dosyası](#kurulum-dosyası-çakışması) |
| `Unmanaged file conflict`, `kurulum kaydı yok` | [Eski state yoksa](#eski-statee-artık-ulaşılamıyorsa) |
| State yolu `mutlak bir yol değil` ya da başka bir kullanıcının klasörü | [Başka makinenin yolu](#başka-makinenin-state-yolu) |
| `Kanca (hook) yolları başka bir kuruluma işaret ediyor`, `hook_paths: stale` | [Başka makinenin yolu](#başka-makinenin-state-yolu) |
| Aynı klasörü iki işletim sistemi açıyor | [İki işletim sistemi](#aynı-klasörü-iki-işletim-sistemi-kullanıyorsa) |
| `unresolved git conflict markers`, `file sync conflict copy`, `receipt_divergence` | [Eşitleme çakışmaları](#eşitleme-çakışmaları) |
| `untracked receipt view preserved`, `manual receipt view edit preserved` | [Üretilen görünümler](#dosya-eşitlemesinde-üretilen-görünümleri-dışarıda-bırakmak) |

## Başlangıç: iki makine, Git

1. Birinci makinede Beyin'i kur. [`.gitignore`](#önerilen-gitignore) ve [`.gitattributes`](#önerilen-gitattributes)
   bloklarını kasanın köküne ekle, sonra commit et ve kendi **özel** uzak depona gönder.
2. İkinci makinede depoyu klonla ve Beyin'i o klasöre kur.
3. İki makinede de kurulumdan sonra `git status --short` kurulum dosyası göstermemelidir. `core.autocrlf=true` iken
   `AGENTS.md` değişmiş görünüp `git diff` boşsa fark yalnız satır sonudur; `git add AGENTS.md` bunu temizler.

## Ne eşitlenir

| Yol | Eşitle | Not |
| --- | --- | --- |
| Notlar, görevler, companion klasörü ve içindeki `Arşiv/` | evet | `companion-compact` eski metni arşive taşır; arşiv eşitlenmezse öbür makinede metin eksik kalır. |
| `receipts/` (yanındaki JSON dosyaları dahil) | evet | Receipt yazıldıktan sonra değişmez. Öbür makine yenisini sonraki `sync` ile alır. `*.view-provenance.json` ve `*.private-*.json` dosyalarını silme: özel nota dayanan özetleri gizli tutar, dışarıda kalacak receipt'leri belirtirler. |
| `AGENTS.md`, `CLAUDE.md` | evet | Senin satırların da buradadır. Beyin bloğu makine yolu taşımaz. `<!-- beyin-v3:start -->` ile `<!-- beyin-v3:end -->` arasını düzenleme: kurulum `Reinstall conflict` ile durur. Kendi satırlarını bloğun dışına yaz. |
| `.beyin-preferences.json`, `.beyin-daily-layout.json`, `.beyin-exclusions.json`, `.beyin-parts.json`, `.beyin-projects.json`, `.beyin-workspaces.json` ve kökteki öbür `.beyin-*.json` ayarları | evet | Kasanın ortak ayarlarıdır. Hariç tutma seçimi öbür makinede sonraki kurulum veya sürüm güncellemesinde uygulanır; o zamana kadar `doctor` onu `pending_exclusions` alanında gösterir. `.beyin-runtime.json` bir ayar değildir, eşitlenmez. |
| `knowledge/conversations/` | sen seç | Konuşma özetleridir, içerik taşır. |
| `.presence/` | sen seç | Yalnız [paralel oturum bildirimi](PREFERENCES.md#paralel-oturum-bildirimi) açıksa oluşur. Oturum kimliğinin özeti, istemci adı, zaman ve rastgele cihaz kimliği taşır; istem metni taşımaz. |
| `daily/v3/`, `knowledge/v3/` | hayır | Her makine receipt'lerden kendisi üretir. `knowledge/v3/` içine kendin yazdığın `selftest.json` ve `query-aliases.json` da dışarıda kalır; onları ayrıca yedekle. |
| Kurulum dosyaları | hayır | Bu makinenin yollarını ve sürümünü taşır. |
| State klasörü | hayır | Kasanın dışındadır; SQLite indeksi eşitlenirse bozulabilir. |

Aynı kasaya yazan makinelerde aynı Beyin sürümünü kullan; eski sürüm yeni ayarları tanımayabilir. Kasayla gelen
receipt'ler yeni makinenin günlük görünümünde de yer alır. Görünümün gün adı makinenin saat dilimine göredir, bu yüzden
iki makinenin görünümleri aynı olmayabilir.

`--daily-layout flat` kullanıyorsan üretilen günlükler doğrudan `daily/` içindedir. Kendi günlüklerin de orada
olabileceği için bütün `daily/` klasörünü dışlama ([günlük receipt düzeni](PREFERENCES.md#günlük-receipt-düzeni)).

### Gizlilik seçimi

`visibility: private` notun otomatik bağlama girmesini engeller; dosyanın Git'e veya buluta gitmesini engellemez.
Göndermeden önce `git status --short` ile bak. Açık oturum işaretlerini ve konuşma özetlerini yerelde tutmak için
`.gitignore` dosyana şunları da ekle:

```text
.presence/
knowledge/conversations/
```

İlk satır, öbür cihazdaki açık oturumların görünmesini de kapatır. Bulut servisi `.gitignore` okumaz; aynı klasörleri
orada ayrıca dışla.

## Önerilen `.gitignore`

```gitignore
# Beyin kurulumu: her makine Beyin'i kendisi kurar ve günceller
.beyin-runtime.json
.beyin-version
beyin.py
Beyni Guncelle.cmd
/Beyni Güncelle.command
!/Beyni Güncelle.command/
/Beyni Güncelle.sh
!/Beyni Güncelle.sh/
/Beyni Güncelle.desktop
!/Beyni Güncelle.desktop/
# Yerel ayarlar ve yedekleri anahtar taşıyabilir: hook-reconcile ile köprü yedekleri,
# eski sürümlerin numaralı kopyaları (.bak.1) dahil
.claude/settings.local.json*
*.bak
*.bak.[0-9]*
.claude/scripts/
.claude/hermes-plugin/
.claude/hermes-compat/
.claude/skills/beyin/
.claude/skills/beyin-doktor/
.claude/skills/beyin-guncelle/
.claude/skills/beyin-kontrol/
.claude/skills/beyin-yakala/
.claude/skills/beyin-neler/
.claude/skills/veri-cek/
.agents/hooks.json
.agents/skills/beyin/
.agents/skills/beyin-doktor/
.agents/skills/beyin-guncelle/
.agents/skills/beyin-kontrol/
.agents/skills/beyin-yakala/
.agents/skills/beyin-neler/
.agents/skills/veri-cek/
.codex/config.toml
.codex/hooks.json
.kiro/hooks/beyin-v3.json
.kiro/skills/beyin/
.kiro/skills/beyin-doktor/
.kiro/skills/beyin-guncelle/
.kiro/skills/beyin-kontrol/
.kiro/skills/beyin-yakala/
.kiro/skills/beyin-neler/
.kiro/skills/veri-cek/
.opencode/plugins/beyin-v3.js
.omp/hooks/pre/beyin-v3.ts
.pi/extensions/beyin-v3.ts
# companion-compact süreçler arası kilidi; kalıcıdır ama kullanıcı verisi değildir
**/.beyin-compact.lock
# Aynı makinedeki not yazarlarının yerel kilidi, istekleri ve tam bayt yedekleri
.beyin-note-write/
# Python önbelleği: her makine kendisininkini üretir; başka cihazdan gelirse devices --sync-once durur
__pycache__/
*.pyc
*.pyo
# Yerel veritabanından üretilen görünümler: her makine kendisininkini üretir
daily/v3/
knowledge/v3/
# Obsidian'ın açık sekmeleri ve Finder kayıtları: her makinede durmadan değişir, eşitlenirse her gün çakışır
.obsidian/workspace*
.DS_Store
```

`.gitignore`, Git'in zaten izlediği dosyayı bırakmaz; onun için
[aşağıdaki adımlara](#daha-önce-izlenen-kurulum-dosyalarını-ayırmak) bak. Kendi skill'lerin ve `.claude/settings.json`
listede yoktur; eşitleyip eşitlememek senin kararındır.

### Aynı klasörde kullanıcı betikleri varsa

`.claude/scripts/` satırı kendi betiğini de dışlar. Örneğin `kendi-senkron.py` eşitlensin istiyorsan o satırı
şu ikisiyle değiştir:

```text
.claude/scripts/*
!.claude/scripts/kendi-senkron.py
```

`git status --short -uall` artık dosyayı göstermelidir. Göstermiyorsa engelleyen kuralı
`git check-ignore -v -- .claude/scripts/kendi-senkron.py` söyler.

## Doctor: Git'te izlenen makine dosyaları

`doctor`, bilinen kurulum dosyalarından Git'in izlediklerini `tracked_machine_files` alanında listeler. Yalnız
bilgidir: genel durumu değiştirmez, hiçbir dosyayı düzeltmez. Liste tam değildir; örneğin `beyin.py`, skill'ler ve
`.claude/scripts/beyin_v3*.py` denetlenmez. `skipped`: Git ya da depo yok. `unavailable`: denetlenemedi, temiz demek
değildir (sparse checkout dahil).

### Daha önce izlenen kurulum dosyalarını ayırmak

`git rm --cached` dosyayı yalnız bu makinede bırakır. Bu yüzden **aynı işi her makinede yap.** Yapmadan `pull` edersen
Git ya `Your local changes` diyerek durur ya da kurulum dosyalarını siler.

1. Her makinede kasayı ve state klasörünü yedekle. `.beyin-runtime.json` içindeki `state` yolunu bir yere yaz.
   `.claude/settings.local.json`, `.codex/hooks.json` gibi dosyalara kendi satırlarını eklediysen onları yedekten
   geri alman gerekebilir.
2. Bir makinede önerilen `.gitignore` bloğunu ekle ve izlenenleri listele:

   ```sh
   git -c core.quotepath=false ls-files -ci --exclude-standard
   ```

   Bu, `.gitignore` kurallarına uyduğu halde izlenen dosyalardır. Kendi dosyanı çıkarma.
3. Seçtiklerini `git rm --cached -- "DOSYA"` ile çıkar; klasörün tamamı için
   `git rm -r --cached -- ".claude/scripts"` biçimini kullan. `.gitignore` dosyasını `git add` ile ekle,
   `git status --short` ile bak, commit et ve gönder.
4. Öbür makinelerde `pull` yapmadan önce 2. ve 3. adımı orada da yap, ama henüz gönderme. Commit'ten sonra
   `git pull --rebase`, sonra `git push` çalıştır; dosyalar yerinde kalır. `pull` yine de kurulum dosyalarını sildiyse
   pakette o makinenin **kendi** state yoluyla kurucuyu çalıştır:

   ```text
   python3 scripts/install_v3.py --vault "KASA_YOLU" --state "BU_MAKİNENİN_STATE_YOLU"
   ```

   Sonuçtaki `restored_deleted` geri yazılan dosyalardır. Kasada `python3 beyin.py doctor --json` çalıştır; `hook_paths`
   altındaki `status` `ok` olmalıdır.

Başka makinenin `.beyin-runtime.json` ya da `v3-install.json` dosyasını kopyalama.

<a id="kurulum-dosyası-çakışması"></a>
### Öbür makinenin kurulum dosyası geldiyse

`git pull`, `.gitignore` içindeki yerel dosyanın üstüne sormadan yazar. Öbür makine kurulum dosyalarını yanlışlıkla
gönderdiyse burada `Reinstall conflict: managed file changed` ya da `runtime belongs to another vault` görebilirsin.
Önce gönderen makinede yukarıdaki 2. ve 3. adımı yap. Sonra burada `pull` ve 4. adımdaki kurucuyu çalıştır: `pull`
yabancı dosyaları siler, kurucu bu makineninkileri yazar. State yolunu bilmiyorsan bu makinenin varsayılan yolu için
kurucuyu `--state` vermeden çalıştır.

Git kullanmıyorsan aynı kurucu komutunu `--restore-changed` ekleyerek çalıştır; Beyin kendi dosyalarını geri yazar.
Kendi eklediğin satırları state klasöründeki `changed-files/` kopyasından al. `devices --sync-once` böyle dosyaları almadan durur ([DEVICES.md](DEVICES.md)).

## Önerilen `.gitattributes`

```gitattributes
# Receipt ve arşiv dosyaları bayt/uzunluk doğrulamalıdır: satır sonu dönüştürülmez
receipts/** -text
**/Arşiv/*.md -text
# Kart ve kayıt düzenindeki companion dosyaları: iki makinenin eklemeleri birlikte kalır
**/Last-Session.md merge=union
**/Journal.md merge=union
**/Kararlar.md merge=union
```

- **`-text`:** Git satır sonlarına dokunmaz. Companion arşivin `Arsiv` ya da `Archive` adlıysa aynı kuralı o adla da
  ekle. Arşivde `eol=lf` kullanma, var olan CRLF baytlarını değiştirir.
- **`merge=union`:** iki makinenin eklediği kartlar çakışmadan yan yana kalır. Sıraları zamana göre olmayabilir;
  sıkıştırma başlıktaki tarihe bakar. İki kart iç içe geçtiyse `checkpoint` metinlerine dokunmaz, yeni kartı en üste ekler.
- **`**/Arşiv/*.md` için `merge=union` kullanma.** Ortak `<!-- /beyin-compact-v1 -->` kapanış satırını teke indirir ve
  arşiv doğrulaması bozulur. Varsa sil, yerine `-text` yaz.
- `Threads.md`, `Kurallar.md` ve `Core.md` bilerek listede yoktur: iki makine aynı satırı değiştirirse görünür bir
  çakışma, çelişen iki satırdan iyidir.

Bir dosyaya hangi kuralın uygulandığını `git check-attr text eol merge -- DOSYA` gösterir.

## Satır sonu: `core.autocrlf=true` ve receipt'ler

Windows'ta Git genellikle `core.autocrlf=true` ile gelir ve receipt'leri CRLF olarak çıkarabilir. Güncel Beyin yalnız
satır sonu farkını (ve yalnız hedefi değişmiş [not bağlantısını](RUNTIME.md#receipt-görünümü-çakışması-ve-kurtarma)) aynı receipt sayar; 3.12.0 ve öncesi `event id collision` verebilir. `doctor` uyarısı bilgidir,
durumu değiştirmez. `.gitattributes` dosyasını ikinci makinede klonlamadan **önce** eklemek en iyisidir. 3.37.0 ve
öncesi, CRLF ile gelen kasa dışı işlerin özetlerini bütün makinelerde gizleyebilir. 3.38.0 öncesinde
kurulan ikinci makinede günlük sayfa eksikse, güncelledikten sonra bir kez `python3 beyin.py sync --recover-views` çalıştır.

1. `.gitattributes` dosyasına `receipts/** -text` ekle (`eol=lf` de olur).
2. Receipt klasöründe commit edilmemiş değişiklik varsa önce commit et. Sonra sırayla çalıştır; izlenen receipt'ler
   depodaki haline döner:

   ```sh
   git rm -r -q --cached receipts
   git reset -q -- receipts
   git checkout -- receipts
   ```

3. `python3 beyin.py sync` çalıştır.

`memory.sqlite3` dosyasını silmek gerekmez.

## Aynı gün iki makinede çalışmak

- Başlarken `git pull --rebase`. Bitince commit, `git pull --rebase`, `git push`. Aynı kasada birden çok oturum açıksa
  Git komutlarını yalnız birinden çalıştır. Bu turu tek komutla yapmak için [`devices --sync-once`](DEVICES.md).
- Her oturum kendi Last-Session kartını açar, başkasınınkini düzenlemez. Kartlar union ile birleşir.
- **Receipt `event_id` değeri makineler arasında tek olmalı.** Sonuna `Receipt session=` değerinin ilk 8 karakterini
  ekle: `ortak-konu-2026-09-27-3f9a1c2b`.
- Başka oturum açıkken uyarı almak için iki makinede de `python3 beyin.py preferences --parallel-sessions on` çalıştır.
  Makineler birbirini ancak `.presence/` eşitlenirse görür.

### Eşitleme çakışmaları

`sync` hiçbir dosyayı taşımaz, birleştirmez veya silmez. Hangi tarafın doğru olduğuna sen karar verirsin.

| Belirti | Ne olur | Ne yapmalı |
| --- | --- | --- |
| `unresolved git conflict markers` | Dosya çözülene kadar bağlama girmez, `sync` `degraded` olur. Kod bloğunda alıntılanan üç işaret de sayılır. | Dosyayı düzelt, `git add`, `git rebase --continue` (birleştirmede `git commit`), sonra `sync`. Bitmeden yeni oturum açma. |
| `file sync conflict copy` (`… conflicted copy …`, `(Case Conflict)`, `.sync-conflict-…`) | Kopya indekslenmez, asıl not indekslenir, durum `degraded` olur. | İki sürümü asıl notta birleştir, sonra kopyayı kasanın dışına taşı. |
| `possible file sync copy` (`Not 2.md`, `Not (1).md`, OneDrive'da `Not-DESKTOP-4F7K2QX.md`, yanında `Not.md`) | İkisi de indekslenir, durum değişmez. `sync_copy_candidates` içeriklerin aynı olup olmadığını gösterir. | Kopyaysa ve içerik aynıysa birini sil; farklıysa iki sürümü asıl notta birleştir, sonra kopyayı kasanın dışına taşı. Gerçek bir notsa uyarının kalkması için adını değiştir. |
| `duplicate source id` | Kopya notun `id` değerini de taşıyordur. İkisi de indeksten çıkar, kasanın geri kalanı çalışır, durum `degraded` olur. | Fazla kopyayı sil ya da ona kendi `id` değerini ver. |
| `file sync copy of a receipt` | Kopya indekslenmez. | Asılla karşılaştır, kopyayı sil. |
| `receipts/` içinde `CONFLICT (add/add)` | İki makine aynı `event_id` ile farklı özet yazmıştır. | Aşağıdaki adımlar. |
| `receipt_divergence` | Kasadaki receipt, bu makinenin indeksindekinden farklıdır. Çözülene kadar `context` ve `recap` durur. | Aşağıdaki adımlar. |

Aynı `event_id` iki farklı receipt'e verildiyse:

1. Kendi receipt'inin özetini bir yere kopyala. Birleştirmede uzak depodaki dosyayı tut (`pull --rebase` sırasında
   `git checkout --ours -- receipts/DOSYA`), `git add` ve `git rebase --continue` yap.
2. `python3 beyin.py sync` çalıştır. `receipt_divergence` çıkarsa bütün istemcileri kapat ve state klasöründeki
   `memory.sqlite3` dosyasını (varsa `-wal` ve `-shm` ile birlikte) başka bir klasöre taşı. İndeks kasadan yeniden
   kurulur; yalnız bu dosyada duran yerel olay geçmişi taşıdığın kopyada kalır.
3. `python3 beyin.py sync --recover-views` çalıştır.
4. Kendi özetini yeni ve tek bir `event_id` ile yeniden yaz.

### Dosya eşitlemesinde üretilen görünümleri dışarıda bırakmak

Syncthing gibi servislerde de `daily/v3/` ve `knowledge/v3/` eşitlenmemelidir. Eşitlenirse yabancı görünüm korunur,
`sync` `degraded` kalır ve oturum başında `V3 sync needs attention` görünür.

1. İki makinede de bu klasörleri eşitlemeden çıkar. Syncthing'de her makinenin kasa kökündeki `.stignore` dosyasına yaz:

   ```text
   /daily/v3
   /knowledge/v3
   ```

2. Uyarının göründüğü makinede bir kez `python3 beyin.py sync --recover-views` çalıştır. Eski görünümler yanlarındaki
   `.archive/` klasörüne taşınır, yenileri üretilir.

Servis tek bir klasörü dışarıda bırakamıyorsa (OneDrive gibi) bu sayfaları kapat:
`python3 beyin.py preferences --daily-layout off`. Ardından her makinede bir kez
`python3 beyin.py sync --recover-views` çalıştır. Kayıtların kalır, aynı özeti
`python3 beyin.py recap --human --days 7` gösterir.

Dosya eşitleme servisi kurulum dosyalarını da taşır. Servis `.gitignore` listesindeki yolları dışlayamıyorsa Beyin'i
yalnız bir makinede çalıştır.

### İkinci kopyadan elle bağlam okumak

İkinci makinede Beyin kuruluysa ama kasaya yazmasını istemiyorsan, eşitleme bitince kasada şunları çalıştır:

```sh
python3 beyin.py recap --human
python3 beyin.py context --no-sync "aranacak konu"
```

İlki yerel indeksi yeniler ama kasaya görünüm yazmaz, ikincisi o indeksten okur. Bu bir yazma koruması değildir:
kancalar açıksa veya normal `sync` çalışırsa kasaya yine yazılır.

### Last-Session kartlarını başka bir araçla birleştirme

`checkpoint` kartı başlığıyla başlar, sonraki `# ` ya da `## ` başlığında biter. `kısa-id` oturum kimliğinin ilk 8 karakteridir:

```text
## YYYY-MM-DD HH:MM · etiket · kısa-id
kart gövdesi
```

Başlığı ve gövdeyi birlikte taşı. Aynı `kısa-id` ile iki farklı kart varsa ikisini de incelemeye bırak, hiçbirini
kendiliğinden silme. Etiketi `(önceki)` ile biten kart, elle düzenlendiği için yenisinin altında bırakılmış eski karttır.

Bir kartın elle düzenlenip düzenlenmediğini her makine kendi durum klasöründeki `checkpoint-saved.json` dosyasından bilir.
Bu dosya eşitlenmez: başka makinede sürdürdüğün oturum eski kartın yerine yazmaz, üstüne yeni kart açar. 3.44 ve öncesinin
kart çevresine ve `Threads.md` başına koyduğu `<!-- beyin-checkpoint… -->` satırlarını Beyin o dosyaya bir sonraki yazışında
kaldırır. Eski sürümde kalan makine izsiz kartını tanımaz, bir kez ikinci kart açar; makineleri birlikte güncelle.

## Aynı makinede birden çok ajan

Claude Code ve Codex aynı kasadaysa insan notlarını doğrudan yazmak yerine `note-read` ve `note-edit` kullanır. Araya
başka bir yazar girerse komut üstüne yazmaz, `conflict` ile durur. Kullanım ve kurallar:
[Notu komutla değiştirme](MARKDOWN.md#notu-komutla-değiştirme). Görevler için `task-update` kullanılır.

- `note-read "proje/Threads.md" --sha-only` yalnız özeti verir. Olmayan dosyada `exists: false` ve çıkış 0 döner;
  `--must-exist` bunu hataya çevirir. Çakışmadan sonra yalnız özeti yenileme, metni yeniden oku.
- Çıkış kodları: 0 yazıldı veya aynı, 1 hata, 2 çakışma, 64 yanlış kullanım.
- Kilit yalnız aynı klasörü kullanan ve bu komutlarla yazan ajanları sıraya sokar. Obsidian, doğrudan dosya yazan
  araçlar ve başka makinedeki kopya kilidi tanımaz; aynı notu onlarla aynı anda düzenleme.
- `.beyin-note-write/` kilidi ve notların tam yedeklerini taşır. Git ve bulut eşitlemesine koyma; yedekler
  kendiliğinden silinmez.

## Vault'u başka klasöre ya da hesaba taşımak

**En kısa yol klasöre eski adını ve yerini geri vermektir.** Beyin yeniden çalışır, başka bir adım gerekmez. Yeni ad ya da
yer kalacaksa yeni klasörde çalıştır:

```text
python3 beyin.py update --rebind-state
```

Komut sürüm paketini indirir, internet gerekir. Sonra yeni oturum aç. [Genel köprü](GLOBAL-BRIDGE.md#vaultun-yeri-değiştiğinde),
Kapı (`kapi kur`) ya da Yakala (`yakala kur`) kurduysan onu da yenile.

Kanca dosyaları ve indeks kasanın eski yolunu taşır, notların sağlamdır. Onarana kadar `beyin.py` komutları iki yolu yazıp
durur; Claude Code ve Kiro hata göstermez ama hafıza da gelmez. Codex'te kancaları onarımdan **sonra** onayla: eski yolu
taşıyan kanca onaylanırsa Codex her mesajı engeller. 3.36.0 ve öncesinin kancaları istemcide hata verir.

### Kurucuyla taşımak

Bu komut 3.37.0 ile geldi. Kurulu sürüm daha eskiyse, kasa başka bir makineden ya da hesaptan geldiyse veya state'in bir
kopyasını kullanıyorsan paketi [indir](https://github.com/avenoxai/avenoxbeyin/releases/latest) ve kurucuyu çalıştır. Yeni
hesapta ya da makinede `doctor` bunu `hook_paths: stale` olarak gösterir.

1. Kasadaki `.beyin-runtime.json` dosyasında `state` yolunu bul. Yeni bir hesaba veya makineye geçtiysen o klasörü de
   yerel diske kopyala ve kopyanın yolunu kullan.
2. Paket klasöründe önce planı al; hiçbir şey yazmaz ve `rebind` alanında eski ile yeni yolu gösterir:

   ```text
   python3 scripts/install_v3.py --vault "/yeni/yol/Beynim" --state "ESKİ_STATE_YOLU" --rebind-state --plan
   ```

3. Aynı komutu `--plan` olmadan çalıştır. Sonuçta `"status": "installed"` ve `rebound` görünür.
4. Yeni klasörde `python3 beyin.py doctor --json` çalıştır; `hook_paths` altındaki `status` `ok` olmalıdır.
5. [Genel köprü](GLOBAL-BRIDGE.md#vaultun-yeri-değiştiğinde) kurduysan her istemci için `bridge --install` komutunu
   önceki seçimlerinle yeniden çalıştır. `hook_paths: ok` köprüyü kapsamaz.

Bayrağı yalnız kasayı gerçekten taşıdıysan ver; bağlı olmayan bir disk de "yok" görünür. Kurucu değişiklikten önce
indeksi state klasörüne `memory-before-rebind.sqlite3` adıyla yedekler. Her şey çalışınca bu dosyayı silebilirsin; not
metni taşır, eşitleme.

`Rebind refused` nedenleri:

- **`still exists or cannot be checked`:** eski yerde bu state'i kullanan bir kasa daha olabilir. Kalıntıysa adını
  değiştir ve yeniden dene. İki kopyayı da kullanacaksan yeni kasayı state klasörünün bir **kopyasıyla** ve yine
  `--rebind-state` ile kur.
- **`is not the one this state's install record wrote`:** yanlış state klasörünü verdin. Kasanın
  `.beyin-runtime.json` dosyasındaki yolu kullan.
- **`is not an absolute path on this machine`:** state başka bir işletim sisteminden geldi, bağlanamaz.
  [Yeni kayıt oluştur](#eski-statee-artık-ulaşılamıyorsa).

`beyin.py rollback` taşımadan önceki yedeğe dönmez: bunu söyler ve hiçbir şeyi değiştirmeden durur. Sonraki güncelleme
yeni bir yedek alır.

### Eski state'e artık ulaşılamıyorsa

Eski makine yoksa ya da state silindiyse bu makinede yeni bir kurulum kaydı oluşturursun. Notlarına dokunulmaz. Aynı
klasörü başka bir işletim sistemi hala açıyorsa bunu yapma, [bir sonraki bölüme](#aynı-klasörü-iki-işletim-sistemi-kullanıyorsa)
bak.

1. Kasayı yedekle.
2. Planı al; hiçbir şey yazmaz:

   ```text
   python3 scripts/install_v3.py --vault "/yol/Beynim" --plan
   ```

3. Mesajda `Unmanaged file conflict` ile başlayan her dosyayı, klasör düzenini koruyarak kasanın **dışına** taşı.
   Silme; kendi eklediğin satırlar yalnız orada kalır. `G\u00fcncelle` görünen ad `Güncelle`dir.
4. Komutu `--plan` olmadan çalıştır, sonra kasada `python3 beyin.py doctor --json` çıktısında `hook_paths` altındaki `status` değerinin `ok` olduğuna bak.
5. Kendi satırlarını geri ekle. Bir skill'e eklediğin metnin yeri `.agents/skills-local/SKILL_ADI.md` dosyasıdır.

Başka cihazdan gelen kasada `beyin.py update` çalıştırma; doğruladığın paketin kurucusunu kullan.

### Başka makinenin state yolu

`.beyin-runtime.json` başka bir işletim sisteminden veya kullanıcıdan geldiyse `beyin.py` bu makinenin varsayılan state
klasörünü kullanır ve bunu stderr'e yazar. `doctor` bunu `pinned_state_not_absolute` ya da `foreign_default_state`
olarak, öbür makinenin kancalarını `hook_paths: stale` olarak gösterir.

- Bu makinede Beyin daha önce kuruluysa: [öbür makinenin dosyası geldiyse](#kurulum-dosyası-çakışması) adımlarını izle.
- Hiç kurulmadıysa: [yeni kayıt oluştur](#eski-statee-artık-ulaşılamıyorsa).
- Yalnız kanca yolları eskiyse `python3 beyin.py hook-reconcile` onları bu makineye çevirir ve `.bak` yedeği bırakır.
- İki sistem aynı klasörü açıyorsa hiçbirini yapma, sonraki bölümü oku.

Windows yolu (`E:\...`, `C:/...`) macOS ve Linux'ta `--state` olarak kabul edilmez.

### Aynı klasörü iki işletim sistemi kullanıyorsa

Örnek: Windows ve Linux aynı diskteki kasayı sırayla açıyor. Kurulum dosyaları yalnız bir sisteme bağlanabilir.
**Kurulumu ve güncellemeyi yalnız birinde yap.** İkincisinde kurucunun `Unmanaged file conflict` ile durması beklenir;
dosyaları taşıyarak aşma.

İkinci sistemde komutları yerel bir state klasörüyle çalıştır. `--state` alt komuttan **önce** yazılır; klasör boş ya
da bu kasaya ait olmalıdır:

```text
python3 beyin.py --state "/yerel/beyin-state" sync
python3 beyin.py --state "/yerel/beyin-state" context "aranan konu"
```

`--state` vermezsen varsayılan klasör kullanılır ve her komut uyarı yazar. `yakala` ile `web` bu bayrağı almaz, `kapi kur`
ile `bagla` yalnız varsayılan klasörü kabul eder.

Kasa dışındaki proje oturumları için [genel köprüyü](GLOBAL-BRIDGE.md) ikinci sistemde `--state` vermeden kur; kullanıcı
ayarına yazılır, kasadaki kurulumu değiştirmez. Kasanın içinde açılan oturumda ise ikinci sistemin kancası yoktur,
yukarıdaki komutları elle kullan.

Kancaları ikinci sisteme çevirmek istersen `python3 beyin.py hook-reconcile` çalıştırabilirsin. O zaman Claude Code,
Antigravity ve Kiro kancaları ilk sistemde çalışmaz; oraya dönünce orada da `hook-reconcile` gerekir, yoksa kurulum
`Reinstall conflict` ile durur. Öbür sistemin özel state yolu korunur. OpenCode, OMP, Pi ve Hermes eklentileri state'i o
yoldan okuduğu için ikinci sistemde çalışmayabilir.

Kasayı bu makineye temelli taşıdıysan ve öbür sistem artık kullanmıyorsa `python3 beyin.py hook-reconcile --force`
state yolunu da bu makineye çevirir. Önceki dosyaların `.bak` kopyası yanlarında kalır.

## Çevrimdışı mutasyon kuyruğu (isteğe bağlı, yalnız bu makine)

Betiklerin not, görev ve receipt yazımlarını sonra uygulamak üzere bu makinede sıraya koyar. Cihazlar arasında veri
taşımaz ve varsayılan olarak kapalıdır.

```sh
python3 beyin.py mutation-queue --enable
python3 beyin.py mutation-queue --enqueue --file istek.json
python3 beyin.py mutation-queue --replay
python3 beyin.py mutation-queue
```

```json
{"action": "note_update", "source": "notes/toplanti.md", "mutation_id": "toplanti-0001",
 "payload": {"text": "# Toplantı\n\nSalı yapılacak.\n", "expected_hash": "NOTE_READ_CIKTISINDAKI_SHA256"}}
```

| `action` | `payload` |
| --- | --- |
| `note_create` | `text`, isteğe bağlı `metadata` |
| `note_update` | `text` (gövdenin tamamı), `expected_hash`, isteğe bağlı `metadata` |
| `task_create` | `text`, `metadata` (`id`, `status`, `owner`) |
| `task_update` | `id`, `expected_revision`, `changes` |
| `receipt` | `event_id`, `summary`, `refs`, isteğe bağlı `harness`, `session`, `links` |

- `source` her istekte bulunmalıdır, `task_update` ve `receipt` dahil.
- `mutation_id` (8-64 İngilizce harf, rakam, `_`, `-`) verirsen aynı istek ikinci kez sıraya girmez. Aynı kimlik farklı
  istekle gelirse reddedilir.
- Hedef not değiştiyse `--replay` ona dokunmaz, yanına `.sync-conflict-*.md` kopyası açar. Kopya notun gizlilik
  alanlarını taşır. `task_update` çakışmasında kopya açılmaz.
- Çakışan veya başarısız kayıtları `--list --status conflict` (ya da `failed`) ile incele. `--retry KİMLİK` yeniden
  sıraya alır, `--dismiss KİMLİK` kapatır. `--clear-applied` uygulanan ve kapatılan kayıtları siler; en yeni 1024 kimliği
  hatırladığı için aynı istek yeniden uygulanmaz.
- `status: succeeded` kuyruğun işlendiğini söyler, her kaydın uygulandığını değil: `applied`, `conflicts` ve `failed`
  sayılarına bak. Çıktıda `source_sync` varsa son indeks yenilemesi uyarı verdi; `python3 beyin.py sync` ile nedenine bak.
- `--replay` yarıda kesilirse yeniden çalıştır. Hedef değişikliği zaten taşıyorsa kayıt `reconciled: true` ile kapanır,
  ikinci kez yazılmaz.
- `--disable` kuyruğu kapatır, bekleyen kayıtları silmez. Bozuk kuyruk dosyası bildirilir ve olduğu gibi bırakılır.

Kuyruk state klasöründeki `mutation-queue.jsonl` dosyasındadır ve not metni taşır; eşitleme.
