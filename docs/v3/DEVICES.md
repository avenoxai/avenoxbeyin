# Çoklu cihaz düzeni (`devices`)

Beyin yerel önceliklidir ve varsayılan kurulum tek bilgisayar içindir. `beyin.py devices`
komutu, aynı vault'u birden çok cihazda kullanmak isteyenler için **isteğe bağlı ve kademeli**
bir düzenin ilk adımıdır. Komutu hiç çalıştırmazsan hiçbir şey değişmez.

Bu ilk adım git gerektirmeyen `solo`/`phone` kademeleriyle birlikte Git paylaşımı kullanan `computers`
kademesini ve tek turluk güvenli `--sync-once` eşitlemesini kapsar. Merkezi sunucu ve arka plan
zamanlayıcısı bu kapsamda değildir; git kuralları [MULTI-MACHINE.md](MULTI-MACHINE.md) içindedir.

## Kademeler

| Kademe | Kimin için | Gereken | Ek maliyet |
|---|---|---|---|
| `solo` | Tek bilgisayar. Varsayılan. | Yok | Yok |
| `phone` | Bir bilgisayar + telefon/tablet. Telefonda notları Obsidian ile okur ve düzenlersin; Beyin bilgisayarda çalışır. | Bir dosya eşitleme servisi: iCloud, Obsidian Sync ya da başka biri | iCloud: ücretsiz kotaya sığarsa yok. Obsidian Sync: ücretli abonelik |
| `computers` | Ortak Git uzak deposunu paylaşan birden çok bilgisayar. Tek turluk `--sync-once` ile güvenli fetch/rebase ve yerel indeks eşitlemesi yapar. | Git deposu, uzak depo (`remote`) ve izleyen dal (`upstream`) | Yok |

`--apply --level solo` her zaman geri dönüş yoludur: `devices.json` bozuksa ya da bu sürümün
tanımadığı bir ayar taşıyorsa (ör. daha yeni bir sürümden geri dönüldüyse) onu da varsayılana çevirir.
Diğer seçenekler böyle bir dosyanın üzerine yazmaz, durur.

### Telefon seçenekleri (`--phone-sync`)

| Değer | Nasıl çalışır | Sınırı |
|---|---|---|
| `icloud` | Vault, Mac'te iCloud Drive içindeki Obsidian klasöründe durur; iPhone/iPad Obsidian aynı klasörü açar. | Apple cihazları ister. Beyin Mac'te çalışır; Mac kapalıyken telefondaki değişiklik Beyin'in indeksine Mac açılınca girer. |
| `obsidian-sync` | Obsidian'ın kendi ücretli eşitlemesi. iOS, Android, Windows, macOS ve Linux arasında çalışır. | Ücretli. Gizli klasörleri (`.obsidian` dışında) eşitlemez; bu yüzden her bilgisayar kendi Beyin kurulum dosyalarını tutar. iCloud klasöründeki bir vault ile birlikte kullanma. |
| `other` | Syncthing, Dropbox, OneDrive gibi başka bir servis. | Servise göre değişir; Beyin yalnız çakışma kopyalarını raporlar. |

`phone` kademesinde Beyin'i **tek bilgisayarda** çalıştır. İki bilgisayar aynı dosya eşitleme
klasöründen Beyin çalıştırırsa kurulum dosyaları birbirinin yollarını taşır ve yeniden kurulum
`Reinstall conflict` ile durur.

## Akış: önce bak, sonra planla, sonra uygula

```sh
python3 beyin.py devices --detect          # bu makine neye hazır; hiçbir şey yazmaz
python3 beyin.py devices --plan  --level phone --phone-sync <seçenek>   # ne kalıyor; hiçbir şey yazmaz
python3 beyin.py devices --apply --level phone --phone-sync <seçenek>   # ayarı kaydeder
python3 beyin.py devices                   # şu anki ayar
```

Windows'ta `python3` yerine `py -3` kullan.

- `--detect` işletim sistemini, vault'un bir eşitleme klasöründe olup olmadığını, Obsidian ve
  Obsidian Sync izlerini ve vault bir git deposuysa git dizininin nerede olduğunu bildirir
  (uzak depolar okunmaz). `levels` alanı her kademe için eksikleri,
  `current_fit` ortamın şu an neye benzediğini söyler. Obsidian'ın Sync çekirdek eklentisinin
  açık olması abonelik kanıtı sayılmaz (`core-plugins.json` vault ile başka makinelere de taşınır);
  bu yüzden `obsidian-sync` önerilmez, `levels` altında doğrulaman gereken abonelik olarak görünür.
- `--plan` çıktısında `manual_steps` senin elle yapman gerekenleri (vault'u taşımak, telefonda
  Obsidian'ı açmak gibi), `warnings` bilmen gereken riskleri listeler.
- `--apply` yalnız seçilen kademeyi runtime state içindeki `devices.json` dosyasına yazar.
  Vault'a hiçbir şey yazmaz, dosya taşımaz, arka plan işi kurmaz.

Ajanla kuruyorsan ona şunu söylemen yeter: *"devices --detect çalıştır, bana kademeleri anlat,
seçtiğimin planını göster, onaylarsam uygula."*

## Örnekler

### Mac + iPhone, sunucusuz (iCloud)

```sh
python3 beyin.py devices --apply --level phone --phone-sync icloud
```

Komut ayarı kaydeder ve kalan adımları listeler: vault iCloud Drive/Obsidian klasöründe
değilse oraya taşımak ve kurucuyu `--rebind-state` ile yeniden çalıştırmak
([vault taşıma](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)), telefonda
Obsidian ile klasörü açmak. Runtime state iCloud'a konmaz.

### Her platform + telefon, sunucusuz (Obsidian Sync)

```sh
python3 beyin.py devices --apply --level phone --phone-sync obsidian-sync
```

### İki ya da daha çok bilgisayar, Git (`computers`)

```sh
python3 beyin.py devices --plan  --level computers
python3 beyin.py devices --apply --level computers
python3 beyin.py devices --sync-once          # fetch/rebase + yerel beyin sync
python3 beyin.py devices --sync-once --push   # temizse yereli de uzak depoya gönder
```

- Git rebase'i hiç başlatamazsa (ör. yarıda kalan bir git sürecinden `.git/index.lock` kalmışsa) `--sync-once` çakışma bildirmez; `git rebase did not start:` ile Git'in kendi hata satırını verir. Git kullanımda olan bir dosya yüzünden yarıda durduysa bunu ve nasıl geri dönüleceğini söyler; o arada commit atma.
- `--sync-once` arka plan işi kurmaz, kirli çalışma ağacını sessizce commit/stash etmez (`dirty_worktree`, çıkış `2`) ve rebase çakışmasını sessizce ezmez (`conflict`, çıkış `2` + elle çözüm adımları).
- `--sync-once` rebase'ten önce uzak depodan gelen değişikliğe bakar. Not düzenlemesinin üretmediği şu girdiler varsa hiçbir dosyaya dokunmadan durur (`unsafe_incoming`, çıkış `2`, yollar `unsafe_paths` içinde): sembolik bağ ya da alt modül (`link`, `submodule`); Yakala'nın bu makinede kalan `.ham/` ve `Yakala/dosyalar/` klasörlerindeki yollar (`yakala_local`); vault kökünde yeni bir Python modülü (`*.py`, `*.pyc`, `*.so`, `*.pyd` ya da `__init__` dosyası taşıyan bir paket klasörü), `yt-dlp.conf`, `.npmrc`, `package.json`, herhangi bir yerde yeni bir `node_modules/`, `__pycache__/` ya da `*.pyc` dosyası (`launch_file`); bu makinenin izlemediği ve `.gitignore` kurallarıyla dışarıda tuttuğu bir yol (yeni gelen ya da bu makinenin takipten çıkardığı), örneğin kurulum dosyaları ve `.claude/settings.local.json` (`ignored_here`); harf büyüklüğüne bakmayan diskte (Git'in `core.ignorecase` ayarı açık; Windows ve macOS varsayılanı) buradaki bir dosyadan yalnız büyük-küçük harfle ayrılan yeni bir ad (`case_clash`; gelen notu gönderen cihazda `git mv` ile gerçekten farklı bir adla, örneğin `rapor-ev.md`, yeniden adlandırıp commit'le ve gönder). Bu durumda `git log --stat HEAD..@{u}` ile gelen commit'lere bak ve yolları gönderen cihazda kaldır (`case_clash` hariç: o notu silme, adını değiştir). Zaten izlenen dosyalardaki değişiklikler ve silmeler bu kontrole takılmaz. Python önbelleğini (`__pycache__/`, `*.pyc`) Git'e koyma; `MULTI-MACHINE.md`'deki önerilen `.gitignore` onu dışarıda tutar. Kontrol Beyin'in kendi girdilerine bakar; ajan istemcilerinin kendiliğinden okuduğu başka kök dosyaları (örneğin `.mcp.json`, `.envrc`) incelemez.
- `--sync-once` fetch ve push için en çok 10'ar dakika bekler (ajanın kabuk aracı komutu daha erken kesebilir). Büyük ekler yavaş hatta daha uzun sürerse fetch hata verip durur (notlara dokunulmaz): vault içinde `git fetch` çalıştır, bitince komutu yinele. Süresi dolan push `push_timeout` döner (çıkış `2`); uzak depo reddetmedi, gönderim sonradan ulaşabilir. Biraz sonra yinele: `up_to_date` ulaştığını gösterir, ulaşmadıysa vault içinde `git push` çalıştır.
- `computers` kademesinde `devices`, `devices --plan --level computers`, `devices --sync-once` ve `doctor`, yerel Git sorgusu bekleyen stash girdileri bulursa sayılarını bildirir. Stash mesajları ve stash içindeki dosya adları gösterilmez.
- `--apply --level solo` ile her zaman varsayılana dönülebilir (`devices-sync-last.json` dahil makine-yerel özet temizlenir).

## Git deposu olan vault

Plan iki durumu uyarı olarak yazar; komut git'e dokunmaz:

- `.git` klasörü vault'un içinde: dosya eşitleme servisleri git verisini bozabilir ve onu diğer
  cihazlara taşır.
- `.git` bir dosya (`git init --separate-git-dir` düzeni): içinde bu makinenin git dizininin
  mutlak yolu yazar; eşitleme servisi onu, yolun yanlış olduğu diğer cihazlara taşır.

Uyarı `icloud` ve `other` seçeneklerinde, vault bir eşitleme klasöründeyse ya da Syncthing izi
(`.stfolder`) varsa verilir. Obsidian Sync gizli klasörleri eşitlemediği için tek başına uyarı
gerektirmez. Git dizinini eşitlenen klasörün dışında tut ya da bu vault'ta git kullanma.

## Neye dokunur, neye dokunmaz

- Ayar (`devices.json`) **state klasöründedir**; vault'a ve dolayısıyla diğer cihazlara gitmez.
  Bu komutu içermeyen eski bir motor sürümüne geri dönersen dosya yok sayılır.
- Vault'a hiçbir dosya yazmaz; notları taşımaz, silmez, yeniden adlandırmaz. Vault'u eşitleme
  klasörüne taşımak senin adımındır.
- `--detect`, `--plan` ve durum çıktısı yalnız yerel Git kontrolleri yapar.
- `doctor` kademe açıkken bir satırla gösterir; kapalıyken yalnız `{"enabled": false}` yazar.

## Gerçek cihazda denenenler

| Parça | Durum |
|---|---|
| macOS (Python 3.14), vault iCloud Drive/Obsidian klasöründe: `--detect`, `--plan`, `--apply --level phone --phone-sync icloud`, `doctor`, `--apply --level solo` | Bu sürümle denendi |
| `git init --separate-git-dir` ile kurulmuş kasada `.git` dosyası algılama ve uyarısı | Bu sürümle denendi |
| iPhone'da Obsidian ile aynı iCloud klasörü | Denendi (bu sürüm vault'a yazmadığı için telefon tarafı değişmez) |
| `obsidian-sync` ve `other` telefon seçenekleri | Denenmedi |
| Windows 11 (Python 3.14): `computers` kademesi (`--detect`, `--plan`, `--apply`, `--sync-once`, `--sync-once --push`, `--apply --level solo`) iki ayrı yerel klon yolunda sentetik bare repo ile çevrimdışı yazım, makbuz/indeks senkronu ve çakışma kurtarma testleri | Bu sürümle sınandı |
| Windows ve Linux'ta `phone --detect` | Birim testleriyle sınandı, gerçek makinede denenmedi |

## Bilinen sınırlar

- Bu düzen dosya düzeyinde eşitlemedir; cihazlar arası kayıt düzeyinde birleştirme, cihaz
  yetkilendirmesi ve onay protokolü #205 altında açık tasarım işidir.
- iCloud gizli klasörleri de yükler; `.beyin-note-write/` altındaki not yedekleri kendi iCloud
  hesabında durur.
