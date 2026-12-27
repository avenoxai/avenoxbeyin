# Kurulum, güncelleme ve geri alma

Komutları vault klasöründe çalıştır. Örneklerdeki `python3` yerine Windows'ta `py -3` yaz. `/tam/yol/Beynim` örnektir, yerine kendi klasörünün yolunu yaz. Python 3.11+ gerekir.

| İstediğin | Komut |
| --- | --- |
| Durumu görmek | `python3 beyin.py doctor` |
| Yeni sürüm var mı bakmak | `python3 beyin.py update --check` |
| Hangi dosyaların değişeceğini görmek | `python3 beyin.py update --plan` |
| Güncellemek | `python3 beyin.py update` |
| Yarım kalan işlemi tamamlamak | `python3 beyin.py recover` |
| Son güncellemeyi geri almak | `python3 beyin.py rollback` |
| Tamamen kaldırmak | [Tam kaldırma](#tam-kaldırma-kalan-bileşenleri-kontrol-et) |
| State klasörünü taşımak | [State dizinini taşımak](#state-dizinini-taşımak) |

Bu komutlar vault'un içindeki kodu çalıştırır; yalnız bu makinede kendin kurduğun vault'ta kullan. Başka cihazdan, paylaşımdan ya da klondan gelen vault'ta [paketin kurucusunu](#paketin-kurucusuyla-güncelleme-ve-onarım) çalıştır.

## Kontrol ve güncelleme

- **`update --check`** son kararlı sürümü indirir ve geçici bir klasörde dener. Vault'a dokunmaz. Yönetilen dosyalardaki çakışmaları göstermez, onları `--plan` bulur.
- **`update --check --metadata-only`** yalnız sürüm bilgisini okur, paket indirmez. Paketin kurulabildiğini kanıtlamaz.
- **`update --plan`** değişecek, eklenecek ve kaldırılacak dosyaları listeler; hiçbir şey yazmaz. Çakışan dosyaların tümünü tek seferde söyler. `--json` çıktısında `files`, `trust_review_files` ve `excluded_components` alanları vardır.
- **`update --rebind-state`** kasanın klasörünü taşıdıysan ya da adını değiştirdiysen bağları yeni yola çevirir ([ayrıntı](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)).
- **`update`** aynı denetimlerden sonra yeni sürümü kurar. Zaten o sürümdeysen `noop` döner ve bekleyen bileşen ya da `.beyin-parts.json` kararlarını da uygulamaz; onlar için paketin kurucusunu aynı sürümle çalıştır. Eski paketle sürüm düşürülmez (`downgrade requires rollback`).

Paket yalnız `avenoxai/avenoxbeyin` deposunun kararlı GitHub sürümünden iner. Paket kodu çalışmadan önce GitHub'ın SHA-256 özeti ve varsa resmi checksum dosyası karşılaştırılır. Checksum bozulmayı yakalar, bağımsız bir imza değildir. Ağ hatası "güncelsin" demek değildir.

### İnternetsiz güncelleme

Önceden indirdiğin resmi ZIP'i ver. Bu yolda yayımlanan özet denetlenmez: yalnız resmi sayfadan indirdiğin ZIP'i kullan ve özetini [kurucu bölümündeki](#paketin-kurucusuyla-güncelleme-ve-onarım) gibi kendin karşılaştır. `--check` ve `--plan` ile de çalışır:

```sh
python3 beyin.py update --package "/indirilen/beyin-v3-X.Y.Z.zip"
```

### Güncellemeden sonra

- Sonuçta "Güncelleme sonrası adımlar" varsa onları uygula.
- 3.39.0 ya da daha eski bir sürümden geldiysen ve kasan büyükse bir kez `python3 beyin.py sync --passages` çalıştır. Çalıştırmazsan arama dizini arkada kurulurken ilk birkaç mesaj notsuz kalabilir.
- Kullandığın eklentileri (`extras`) depodan yeniden al, `update` onları yenilemez. Beceri olarak içe aktardığını önce kaldır, sonra yenisini içe aktar: `skill-import` var olan adın üstüne yazmaz ([nasıl yapılır](DIS-PARCALAR.md#karar-vermeden-önce)).
- `trust_review_required: true` ise kanca tanımları değişmiştir. `trust_review_files` hangileri olduğunu söyler: `.codex/hooks.json` için Codex'te `/hooks`, `.kiro/hooks/beyin-v3.json` için Kiro Agent Hooks paneli veya CLI `/hooks`, `.agents/hooks.json` için Antigravity klasör güveni, `.claude/settings.local.json` için Claude Code'da yeni oturum. Beyin güven kaydını senin yerine yazmaz.
- Hermes kullanıyorsan gateway'i veya Desktop arka ucunu yeniden başlat ([Hermes adımları](HERMES.md#güncellemeden-sonra-yerel-oturumlar-ve-kanallar)).

### Tıklanabilir başlatıcılar

Kurucu vault'a platformuna uygun başlatıcıyı koyar; hepsi `beyin.py update` çalıştırır.

| Platform | Başlatıcı |
| --- | --- |
| macOS | `Beyni Güncelle.command` |
| Windows | `Beyni Guncelle.cmd` |
| Linux | `Beyni Güncelle.desktop` ve `Beyni Güncelle.sh` |

İşletim sistemi açmak için izin isteyebilir. Python'un yolu kurulumda kaydedilir; Python'u taşıdıysan kurucuyu yeniden çalıştır.

## Neler değişir?

Güncelleme yalnız Beyin'in yönettiği dosyaları yazar: motor betikleri, `beyin.py`, başlatıcılar, beş resmi beceri (`beyin`, `beyin-doktor`, `beyin-guncelle`, `beyin-kontrol`, `veri-cek`) ve istemci bağlantıları. Notların, companion dosyaların ve ilgisiz istemci ayarların değişmez.

Değiştirdiğin yönetilen bir dosya ezilmez: güncelleme hiçbir şey yazmadan durur ve dosyaları sayar. Terminalde yanlarında `değişmiş` ya da `silinmiş` yazar, JSON'da `content differs` ya da `deleted`. Yalnız satır sonu (CRLF) farkı değişiklik sayılmaz. Sürdürmek için:

```sh
python3 beyin.py update --restore-changed
```

Senin halinin kopyası önce state klasöründe `changed-files/` altına konur, sonra kurulu metin geri gelir; silinmiş yönetilen dosyalar da yeniden yazılır. Kendi kurallarını `AGENTS.md` içinde `<!-- beyin-v3:end -->` satırının altına yaz: orası güncellemede ve `rollback` sırasında kalır.

`AGENTS.md`, `CLAUDE.md` ya da bir istemci ayar dosyası UTF-8 değilse veya JSON ayarı bozuksa güncelleme durur, dosyaya dokunmaz ve adını söyler.

**Becerilere kendi kuralını ekle:** `.agents/skills-local/<beceri-adı>.md` dosyasına yaz, örneğin `.agents/skills-local/beyin-doktor.md`. Bu ek bütün istemcilerde geçerlidir; güncelleme ve geri alma ona dokunmaz. Güvenlik ve onay kuralları dışında çelişkide ek önceliklidir. Eki daha önce `SKILL.md` içine yazdıysan metni bu dosyaya taşı ve `SKILL.md` dosyasını kurulu haline döndür; `python3 beyin.py doctor --human` ekleri ve değişmiş dosyaları gösterir. Ekleri tanımayan eski bir sürüme dönersen beceriler eki okumaz.

**Bileşen hariç tutma:** `beyin.py preferences --exclude-component <ad>` seçimi yeni sürüme güncellerken ya da kurucu çalışınca uygulanır. Değiştirmediğin dosyalar kaldırılır, değiştirdiklerin korunur ve sonuçta bildirilir. Adlar: [bileşen hariç tutma](PREFERENCES.md#bileşen-ve-skill-hariç-tutma-susturma).

V2'den geçiş: [geçiş rehberi](MIGRATION.md).

## Kesinti veya sorun

### Güncelleme yarıda kaldıysa

```sh
python3 beyin.py recover
```

Önce başka bir güncellemenin sürmediğinden emin ol. `recover` planlanan işlemi tamamlar; sonra `doctor` ile kontrol et. Yarım işlem varken `doctor` ve `update --check` bunu söyler. Hata mesajı işlemin iptal edildiği anlamına gelmez, bazı dosyalar yazılmış olabilir.

`recover`, sonradan değişmiş bir dosyayla karşılaşırsa onu ezmez ve durur. O zaman `python3 beyin.py rollback` yarım işlemi iptal eder:

- geri alınabilen dosyalar önceki haline döner,
- sonradan değişenlere dokunulmaz, adları `kept_conflicts` altında listelenir,
- işlemin kaydı state klasöründe `update-journal.abandoned-<zaman>.json` olarak kalır,
- önceki başarılı güncellemenin yedeği silinmez.

Kaldırma (`--uninstall`) yarıda kaldıysa `rollback` onu iptal edemez; aynı `--uninstall` komutunu yeniden çalıştır.

### "runtime/updater busy"

Başka bir güncelleyici ya da yazıcı çalışıyor. Komut güncelleme kilidini en fazla 30, veritabanını 5 saniye bekler. İş bitince tekrar dene; kilit dosyalarını silme. Mesaj state klasörüne yazılamadığını söylüyorsa beklemek yetmez: diskte yer aç ya da klasörün iznini düzelt.

### Son güncellemeyi geri alma

```sh
python3 beyin.py rollback
```

Yalnız son sistem işlemini geri alır, bir adım geriye gider; ikinci kez çalıştırınca `no update backup available` der. Notların silinmez, vault geçmişi geri sarılmaz. Hiç güncelleme yapmadıysan `rollback` ilk kurulumu geri alır: Beyin'i kaldırır, Kapı'yı da istemcilerden siler ve `uninstalled` döner. Terminalde önce sorar. Yakala kuruluysa durur, önce `yakala kaldir` ister. Aynı sürümü kurucuyla yeniden kurmak yedeği korur; kurucunun `--plan` çıktısındaki `preserved_rollback_version` hangi sürüme dönebileceğini gösterir.

Güncellemeden sonra değiştirdiğin yönetilen bir dosya varsa `rollback conflict` ile durur ve dosyanın adını verir. Sonradan eklediğin izinler, kancalar, `AGENTS.md` ve `CLAUDE.md` içinde Beyin bloğunun dışına yazdıkların ve `.codex/config.toml` ayarların kalır.

Kasayı ya da state klasörünü son güncellemeden sonra taşıdıysan `rollback` durur ve hiçbir şeyi değiştirmez; sonraki güncelleme yeni bir yedek oluşturur.

**Çok eski bir sürüme dönmeden önce:**

| Dönülen sürüm | Önce yap |
| --- | --- |
| 3.24.0 ve öncesi | [`.beyin-remote.json`](JEV.md#klasörle-yerelde-tutma-isteğe-bağlı) yok sayılır, listelediğin klasörlerdeki notlar Jev açıksa gönderilebilir. `jev off` çalıştır ya da notlara `remote_allowed: false` yaz. |
| 3.12.0 ve öncesi | [Pi](PI.md) ayarına veya `pi -e` takma adına eklediğin Beyin yolunu kaldır, yoksa Pi açılmaz. |
| 3.9.0 ve öncesi | Antigravity köprüsü kurduysan `~/.gemini/config/hooks.json` içindeki `beyin-v3-bridge` anahtarını kaldır. |
| 3.1.0 ve öncesi | [Genel köprüyü](GLOBAL-BRIDGE.md#kaldır) kaldır. |
| Kapı veya OpenBot'u tanımayan sürüm | [Kapı](KAPI.md#görmek-ve-geri-almak) ve [OpenBot](OPENBOT.md) adımlarına bak. |

<a id="bağlı-ana-sayfalardan-eski-sürüme-dönüş"></a>

#### Bağlı ana sayfa yüzünden duran rollback

`homepage-create` ile yapılan sayfalar kaynak notların güncel gizliliğine bağlıdır. Bu bağı bilmeyen bir sürüm (3.12.0 dahil) sayfayı sıradan not sayardı. Bu yüzden `rollback`, vault'ta bağlı sayfa varken böyle bir sürüme dönmez: hiçbir sistem dosyasını değiştirmeden durur ve sayfaları adıyla sayar. `recover` da aynı denetimi yapar. Okunamayan bir Markdown dosyası da işlemi durdurur.

Mevcut sürümde kal ya da bu sayfaları vault dışına alıp tekrar dene. Yalnız bağlama işaretlerini silmek yetmez, kopyalanmış değerler sayfada kalır. Dosyaları elle eski sürümle değiştirmek veya eski kurucuyu çalıştırmak bu korumayı atlar.

## Paketin kurucusuyla güncelleme ve onarım

Bu yolu şu durumlarda kullan:

- Yönetilen dosyalar silindi (gizli klasörler olmadan kopyalanmış vault, silinmiş `.claude`, eksik `.beyin-runtime.json`). `update` silinen dosyayı kendiliğinden geri koymaz, adını söyleyip durur.
- `update` ve `recover` kendi eski koduna takılıyor (aşağıdaki iki hata).
- Vault başka bir yerden geldi.

1. [Son kararlı sürüm sayfasından](https://github.com/avenoxai/avenoxbeyin/releases/latest) `beyin-v3-X.Y.Z.zip` ve `.sha256` dosyasını indir. Açmadan önce özeti karşılaştır: macOS `shasum -a 256 DOSYA`, Linux `sha256sum DOSYA`, Windows `Get-FileHash DOSYA -Algorithm SHA256`.
2. Ajan oturumlarını kapat. ZIP'i vault dışında yeni, boş bir klasöre aç.
3. `.beyin-runtime.json` dosyasındaki `state` yolunu oku ve önce planı gör:

   ```sh
   python3 scripts/install_v3.py --vault "/tam/yol/Beynim" --state "/mevcut/state" --plan
   ```

4. Plan temizse aynı komutu `--plan` olmadan çalıştır, sonra vault'ta `python3 beyin.py doctor`.

`.beyin-runtime.json` yoksa ve state varsayılan yerdeyse `--state` yazma. State'i kurulumda kendin seçtiysen o durumda yolunu vermelisin; vermezsen kurucu kaydı bulamaz ve `Unmanaged file conflict` ile durur. Eski state'e ulaşamıyorsan: [Eski state'e artık ulaşılamıyorsa](MULTI-MACHINE.md#eski-statee-artık-ulaşılamıyorsa).

Kurucu silinmiş dosyaları yeniden yazar ve `restored_deleted` altında listeler. Değiştirilmiş bir yönetilen dosya da varsa durur; komutu `--restore-changed` ekleyerek yinele, senin halinin kopyası state klasöründe kalır.

Silinen ayarlardan geri gelenler ve gelmeyenler:

- `AGENTS.md`, `CLAUDE.md` ve istemci ayar dosyaları son kurulum ya da güncelleme anındaki halleriyle döner; sonradan eklediklerin gelmez. Sildiğin `.claude/settings.json` silinmiş kalır.
- Kapattığın bileşenler ve istemci kancaları kapalı kalır.
- `.beyin-preferences.json` ile öbür parça kararları geri gelmez, varsayılana döner. Kurucu bunu `settings_notice` ile söyler: sır süzgecini, bağlam kipini ve kapattığın öbür parçaları yeniden ayarla.

<a id="invalid-legacy-skill-hashes-73"></a>

### `invalid legacy skill hashes` (#73)

Eylül 2026'da `main` dalından kurulmuş, `3.0.2` damgası taşıyan bazı vault'ların paket doğrulayıcısı V3.1.0 ve V3.2.0 paketlerini reddeder. Güncel paket biçimi bu doğrulayıcıyla uyumludur, normal `update` ile son sürüme geç. Hata sürerse yukarıdaki kurucu adımlarını uygula. `.beyin-version` veya kurulu Python dosyalarını elle değiştirme.

### `transaction target escapes root` (#139)

3.5.1 ve öncesinin güncelleyicisi, Windows'ta MSIX paketi olarak kurulu bir istemcide (örneğin Claude masaüstü) bu hatayla takılır; kendi `recover` komutu da aynı yerde durur. Yukarıdaki kurucu komutunu **paket içinden** (ajan kabuğundan) mevcut `--state` ile iki kez çalıştır: ilki yarım işlemi tamamlar (`install_resumed: true`), ikincisi yeni sürümü kurar. Kök dışına çıkan gerçek bir bağlantı (symlink, junction) hala reddedilir.

## Tam kaldırma: kalan bileşenleri kontrol et

Notların kalır. Vault klasöründe şunu çalıştır; hiçbir şeyi kaldırmaz, aşağıdaki adımları senin yollarınla yazar:

```sh
python3 beyin.py kaldir
```

`rollback` kaldırmanın yerine geçmez: güncellenmiş bir vault'ta yalnız önceki sürüme döner. Kurmadığın parçanın adımını atla.

1. **Yakala, Kapı ve köprüler** (vault klasöründe). Kasanın adını ya da yerini değiştirdiysen önce eski haline getir, yoksa Yakala kısayolu kalır.
   - Yakala: `python3 beyin.py yakala kaldir`. Kartlar ve indirilen dosyalar kalır.
   - [Kapı](KAPI.md): `python3 beyin.py kapi kaldir`.
   - Kendi kurduğun genel köprü: `python3 beyin.py bridge --harness codex --uninstall` (her istemci adıyla tekrarla; OpenBot için `--project-root` da ver). 3.25.1 ve öncesinden kalan köprü kancası, betik silinince her oturumda istemci hatası verir.
   - Terminaldeki `beyin` komutu: `python3 beyin.py launcher uninstall`. Hermes'e bağladığın eklentiyi [elle ayır](HERMES.md).
2. **Paketi indir.** Kurucu vault'ta durmaz: [son sürümün](https://github.com/avenoxai/avenoxbeyin/releases/latest) ZIP'ini aç. Daha yeni bir paket eski kurulumu da kaldırır.
3. **Paket klasöründe kaldır:**

   ```sh
   python3 scripts/install_v3.py --vault "/tam/yol/Beynim" --uninstall
   ```

   Kurucu state klasörünü vault'taki kayıttan bulur, kalan Kapı kancalarını ve skill'ini de siler. `kaldırılacak bir Beyin kurulumu bulunamadı` derse hiçbir şey değişmemiştir: yolu düzelt. `Uninstall conflict` elle değiştirilmiş bir sistem dosyasını adıyla söyler: komutu `--restore-changed` ekleyerek yinele, senin halinin kopyası state klasöründe `changed-files/` altında kalır.
4. **State klasörü ayrı bir karardır.** Komut yolunu yazar. İçinde yerel indeks, geçmiş ve notlarının bir kopyası vardır; istemiyorsan sil, geri gelmez. İçinde `changed-files/` varsa önce onu al: elle değiştirdiğin Beyin dosyalarının tek kopyası odur. Varsayılan konumda yanındaki `beyin-v3-modules/` yalnız derlenmiş modül taşır, silinebilir.

Geride kalanlar: notların, companion dosyaları, `receipts/`, receipt özetlerini taşıyan `daily/v3/` ve `knowledge/v3/`, hariç tuttuğun ama değiştirdiğin dosyalar, `📋 Templates/`, `.agents/skills-local/`, kendi becerilerin, `.beyin-exclusions.json`, not yedeği varsa `.beyin-note-write/`, istemci ayarlarının `.bak` kopyaları ve `AGENTS.md` gibi ortak dosyalara eklediğin metin (`kept_user_text`).
Kurucunun `.codex/config.toml` içinde `[features]` altına yazdığı `hooks = true` satırının sonuna eklediğin yorum da ayrı bir satırda kalır.

## Git kullanmadan ilk kurulum

Adım adım anlatım: [ana sayfa](../../README.md#kurulum) ve [Windows'ta kurulum](../../SETUP-WINDOWS.md).

1. [Son kararlı sürüm sayfasından](https://github.com/avenoxai/avenoxbeyin/releases/latest) `beyin-v3-X.Y.Z.zip` paketini indir ve yeni, boş bir klasöre aç. GitHub'ın otomatik "Source code" arşivi bu paket değildir.
2. Vault olacak klasörü seç, yoksa önce oluştur; kurucu onu açmaz.
3. Açtığın paketin içinde önce plana bak. Bu komut hiçbir şey yazmaz; `index_scope` alanı hangi klasörlerin aranacağını gösterir ([nasıl okunur](../../README.md#kurulum)):

   ```sh
   python3 scripts/install_v3.py --vault "/tam/yol/Beynim" --plan
   ```

4. Kur:

   ```sh
   python3 scripts/install_v3.py --vault "/tam/yol/Beynim"
   ```

   ```powershell
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim"
   ```

5. Vault'u istemcinde aç, istenirse [kanca güvenini](#güncellemeden-sonra) onayla ve yeni oturum başlat.

State (yerel veritabanı) vault dışında, işletim sisteminin uygulama verisi alanında tutulur. Başka yer istersen `--state "/ayrı/yerel/dizin"` ver; yalnız Beyin'e ayrılmış bir klasör olsun. Seçimin vault'taki `.beyin-runtime.json` dosyasında durur; `beyin.py`, başlatıcılar ve paketin kurucusu yolu oradan okur.

Windows'ta normal bir terminal kullan. Yönetici penceresinde oluşturulan klasörlere istemciler erişemeyebilir (`WinError 5`); kurucu bu durumda durmaz, sonuca `elevated_shell_warning` ekler.

## Sürüm bildirimleri

Varsayılan açıktır. Oturum açılınca kısa ömürlü bir süreç GitHub'dan günde en fazla bir kez sürüm bilgisini okur. Not veya istem gönderilmez, model çağrılmaz, kendiliğinden kurulum yapılmaz. Sonuç sonraki oturumda veya `doctor` çıktısında görünür; aynı sürüm 24 saatte en fazla bir kez hatırlatılır.

```sh
python3 beyin.py preferences --update-notifications off
python3 beyin.py update --dismiss X.Y.Z
```

İlki bildirimi ve otomatik ağ erişimini kapatır (`on` açar). İkincisi yalnız o sürümün oturum hatırlatmasını susturur, `doctor` göstermeye devam eder. `BEYIN_UPDATES_OFF=1` ortam değişkeni tercihten önce gelir.

GitHub hesabınla da izleyebilirsin: depo sayfasında **Watch > Custom > Releases** ya da [Announcements kategorisi](https://github.com/avenoxai/avenoxbeyin/discussions/categories/announcements).

## State dizinini taşımak

Şu durumlarda state'i varsayılan yerden almak gerekir:

- `doctor` bölünmüş state (`state_split`) ya da MSIX kapsayıcısı (`pinned_in_package_container`) uyarısı veriyor. MSIX paketi olarak kurulu istemcide Windows `%LOCALAPPDATA%` yolunu `...\Packages\<paket>\LocalCache\Local\...` altına yönlendirir. Paket içi ve dışı süreçler farklı klasöre gidebilir; paket sıfırlanırsa klasör kaybolur.
- `%LOCALAPPDATA%` bulutla eşitleniyor. State eşitlenmemelidir.

Bu bölüm vault yerinde dururken state'i taşımak içindir. Vault'un kendisini taşıdıysan: [vault'u taşımak](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak).

### Adımlar

1. **Ajan oturumlarını kapat.**
2. **Mevcut yolu oku.** Vault kökündeki `.beyin-runtime.json` dosyasının `state` alanı. Dosyayı elle değiştirme.
3. **Yarım işlem bırakma.** State klasöründe `update-journal.json` varsa önce `python3 beyin.py recover` çalıştır. Journal'ı yeni yere kopyalama; kopyalarsan kurucu önce eski işlemi tamamlar ve eski yolu sabitler (`install_resumed: true`), komutu bir kez daha çalıştırman gerekir.
4. **Hedefi seç.** Vault dışında, yalnız Beyin'e ayrılmış, yerel ve buluta eşitlenmeyen bir klasör. Örnek: `F:\beyin-v3-state`.
5. **Klasörün tamamını kopyala** ve kopyayı doğrula. Eskisini henüz silme.
6. **Kurucuyu yeni yolla çalıştır.** Açılmış resmi pakette önce plan:

   ```powershell
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim" --state "F:\beyin-v3-state" --plan
   ```

   Plan temizse `--plan` olmadan tekrarla. Kurucu yeni yolu kaydeder.
7. **İki taraftan doğrula.** `py -3 beyin.py doctor --json` komutunu hem ajan kabuğundan (paket içi) hem normal PowerShell'den (paket dışı) çalıştır. İkisinde de `state_location` altında `warnings` boş, `sibling_state_roots` boş ya da tek girdili olmalı. İnsan çıktısında (`doctor --human`) her uyarı `State konumu (bilgi):` ile başlar; hiç olmamalı.
8. **Eski klasörü ancak 7. adım geçtikten sonra sil.** Taşımadan önceki güncelleme artık `rollback` ile geri alınamaz.

### Bölünmüş state'i tanımak

İki klasör de sağlıklı bir kurulum gibi görünür; oturumun hangisini okuduğu paket içinde çalışıp çalışmadığına bağlıdır. Hangisinin güncel olduğuna `memory.sqlite3` tarihine ve receipt sayısına bakarak karar ver, onu yukarıdaki adımlarla taşı. Gerçek bölünme en güvenilir biçimde **paket dışından** görünür.

`doctor` uyarıları `state_location.warnings` altında:

| Kod | Anlamı |
| --- | --- |
| `state_split` | Aynı vault için birden çok kurulu state var (`sibling_state_roots`). |
| `pinned_in_package_container` | Kayıtlı yol MSIX kapsayıcısının içinde. |
| `pin_resolves_elsewhere` | Bu süreç kayıtlı yolu başka klasöre çözüyor. Uyarı yalnız Windows'ta verilir. |
| `pinned_state_empty` | Kayıtlı klasörde kurulum yok. Klasörü taşıdıysan 6. adımı uygula. |
| `effective_state_differs` | Bu çalışma kayıtlı yer yerine başka state okuyor (örneğin farklı `--state`). |
| `invalid_state_path` | Kayıtlı yol bu makinede çözülemiyor; varsayılan kullanılıyor. |
| `pinned_state_not_absolute`, `foreign_default_state` | Yol başka makineden ya da hesaptan gelmiş; varsayılan kullanılıyor. Bkz. [Birden çok makine](MULTI-MACHINE.md). |
| `note_folder_refused`, `journal_folder_refused` | Bu istemci klasörü açamıyor (sonraki bölüm). |

Bu uyarılar JSON sağlık durumunu değiştirmez.

### Sandbox içindeki istemci state klasörünü listeleyemiyorsa (#1680)

Beyin `state`, içindeki `markdown-journal` ve vault'taki `.beyin-note-write` klasörlerini yalnız sahibine açık oluşturur. Kısıtlı yetkiyle çalışan bir istemci (örneğin Codex'in Windows `workspace-write` ortamı) bunları açamayabilir. Bu bozuk kurulum değildir. **Komutu sandbox dışında ya da normal bir terminalde çalıştır.** Yeniden kurma, state silme, klasör izinlerini genişletme.

- `state` kapalıysa `doctor` rapor üretmez, reddedilen klasörü söyler; `note-read` de çalışmaz.
- `.beyin-note-write` kapalıysa not yazma komutları çalışmaz.
- `markdown-journal` kapalıysa `note-create`, `task-create`, `task-update`, `receipt`, `observation approve` ve `checkpoint` içindeki receipt yazılamaz. `sync` çalışır ama yarım kalmış bir yazmayı tamamlayamaz.
- Son iki durumda `note-read` çalışır.

### Yönlendirme öncesi yolla sabitlenmiş eski kurulumlar

3.4.0 ve öncesiyle MSIX içinden kurulmuş vault'ta kayıtlı yol yönlendirilmemiş olabilir. Kopyalama gerekmez: güncel paketin kurucusunu **paket içinden** (ajan kabuğundan) mevcut `--state` değeriyle, önce `--plan` ile çalıştır. Bekleyen `update-journal.json` varsa önce `beyin.py recover`.

## Güvenlik ve sınırlar

Her paketin dosya listesi, SHA-256 özetleri, sürümü ve şeması denetlenir; yeni kod önce geçici, sentetik bir vault'ta denenir, senin notların kullanılmaz. Değişecek dosyaların önceki hali state'te saklanır ve sürüm damgası en son yazılır. Bu koruma başka cihazlardaki eşitlemeyi veya açık editörleri kilitlemez.

## Geliştiriciler için paket üretimi

```sh
python3 scripts/build_v3_release.py --output "/tmp/beyin-v3.zip"
```

Yalnız yerel ZIP ve yanına `.sha256` dosyası üretir, yayınlamaz. Sürümü `VERSION` dosyasından okur; `--version X.Y.Z` ile değiştirilir. `beyin-kontrol` ve `veri-cek` becerileri ayrı dosya olarak değil, kurucunun içinde gömülüdür.

## Bakımcı için yayın

`VERSION` ve `docs/v3/releases/X.Y.Z.md` aynı sürümü taşımalıdır. [Release workflow](../../.github/workflows/release.yml) paketi bir kez üretir; aynı ZIP'i Ubuntu, macOS ve Windows'ta temiz kurulum, eski sürümlerden geçiş, rollback ve recover ile dener. PR çalışması yayın yapmaz.

Yayın, main üzerinde elle `workflow_dispatch` ve `publish=true` ile yapılır: önce draft, sonra stable; ardından yayınlanan dosya tekrar indirilip doğrulanır. Var olan sürümün üzerine yazılmaz. Sonra Announcements duyurusu açılır; açılamazsa yayın geri alınmaz, duyuru release sayfasından elle bağlanır.
