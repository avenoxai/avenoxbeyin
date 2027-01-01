# Çoklu cihaz düzeni (`devices`)

`devices`, aynı kasayı telefonda, tablette veya başka bir bilgisayarda da kullanmak için isteğe bağlı bir yardımcıdır.
Çalıştırmazsan hiçbir şey değişmez. Merkezi sunucu ve arka plan işi yoktur. Eşitlenecek dosyalar ve Git kuralları:
[MULTI-MACHINE.md](MULTI-MACHINE.md).

```sh
python3 beyin.py devices --detect
python3 beyin.py devices --plan --level phone --phone-sync icloud
python3 beyin.py devices --apply --level phone --phone-sync icloud
python3 beyin.py devices
```

Windows'ta `python3` yerine `py -3` yaz.

1. `--detect` bu makineyi inceler ve her kademe için eksikleri (`levels`) gösterir. Hiçbir şey yazmaz.
2. `--plan` senin elle yapacağın adımları (`manual_steps`) ve riskleri (`warnings`) gösterir. Hiçbir şey yazmaz.
3. `--apply` seçimi yalnız kasa dışındaki yerel durum klasöründe `devices.json` dosyasına yazar. Kasayı taşımaz ve
   kasaya yazmaz; elle yapılacak adımlar yine sana kalır.
4. Seçeneksiz `devices` kayıtlı ayarı gösterir.

Ajana şunu söylemen yeter: *"devices --detect çalıştır, bana kademeleri anlat, seçtiğimin planını göster, onaylarsam
uygula."*

## Kademeler

| Kademe | Kimin için | Gereken |
| --- | --- | --- |
| `solo` | Tek bilgisayar. Varsayılan. | Yok |
| `phone` | Bir bilgisayar ile telefon veya tablet. Telefonda notları Obsidian ile okur ve düzenlersin; Beyin bilgisayarda çalışır. | Bir dosya eşitleme servisi |
| `computers` | Ortak bir Git deposunu kullanan birden çok bilgisayar | Git deposu, uzak depo ve izlenen dal (`upstream`) |

Varsayılana dönmek için `python3 beyin.py devices --apply --level solo` çalıştır. `devices.json` bozuksa ya da daha yeni
bir sürümden kaldıysa da çıkış yolu budur; diğer seçimler o dosyanın üstüne yazmaz.

## Telefon seçenekleri (`--phone-sync`)

| Değer | Nasıl çalışır | Sınırı |
| --- | --- | --- |
| `icloud` | Kasa, Mac'te iCloud Drive içindeki Obsidian klasöründe durur. iPhone veya iPad'deki Obsidian aynı klasörü açar. | Mac gerekir. Mac kapalıyken yapılan değişiklik, Mac açılınca indekse girer. iCloud gizli klasörleri de yükler; `.beyin-note-write/` içindeki not yedekleri buna dahildir. |
| `obsidian-sync` | Obsidian'ın ücretli eşitlemesi. | Abonelik gerekir; Beyin aboneliği göremez, bu yüzden bu seçeneği kendisi önermez. `.obsidian` dışındaki gizli klasörler eşitlenmez. iCloud ile birlikte kullanma. |
| `other` | Syncthing, Dropbox, OneDrive gibi başka bir servis. | `.beyin-note-write/` ve `.git` klasörlerini serviste dışla. Beyin çakışma kopyalarını bildirir, birleştirmez. |

- Bu kademede Beyin'i **tek bilgisayarda** çalıştır. İki bilgisayar aynı eşitlenen klasörden çalıştırırsa kurulum
  dosyaları birbirinin yollarını taşır ve kurulum `Reinstall conflict` ile durur.
- Kasayı iCloud klasörüne taşıdıysan yeni yerde `python3 beyin.py update --rebind-state` çalıştır
  ([kasayı taşımak](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)). Telefonda Obsidian'da "Open folder as
  vault" ile iCloud Drive/Obsidian altındaki klasörü aç.
- State klasörünü eşitlenen bir yere koyma; SQLite indeksi bozulabilir.

iCloud düzeni bir Mac ve iPhone ile denendi. `obsidian-sync` ve `other` gerçek telefonda denenmedi.

## Git deposu olan kasa ve dosya eşitleme

Dosya eşitleme servisleri `.git` klasörünü bozabilir. `git init --separate-git-dir` kullandıysan kasadaki `.git` dosyası
bu makinenin yolunu taşır ve öbür cihazda yanlış olur. `--plan` iki durumu da uyarı olarak yazar, Git'e dokunmaz. Git
dizinini eşitlenen klasörün dışında tut ya da o kasada yalnız bir yöntem kullan.

## İki ya da daha çok bilgisayar (`computers`)

Önce [iki makineli Git kurulumunu](MULTI-MACHINE.md#başlangıç-iki-makine-git) yap. Sonra her bilgisayarda:

```sh
python3 beyin.py devices --apply --level computers
python3 beyin.py devices --sync-once
python3 beyin.py devices --sync-once --push
```

`--sync-once` bir kez `fetch` ve gerekiyorsa `rebase` yapar, ardından yerel indeksi yeniler. `--push` eklersen bekleyen
commit'lerini de gönderir. Commit atmaz; değişikliklerini önce sen commit et.
Gönderim, indeks yenilenmeden hemen önceki commit ile sınırlıdır. Son anda eklenen bir commit yerelde
kalabilir. Bu durumda `synced` sonucunda da `ahead_after` sıfırdan büyük olabilir.

| `status` | Çıkış | Anlamı ve çözümü |
| --- | --- | --- |
| `synced`, `up_to_date` | 0 | Tamam. `up_to_date` iken `ahead_after` 0'dan büyükse gönderilmemiş commit vardır. |
| `dirty_worktree` | 2 | Commit edilmemiş değişiklik var. İncele, commit et ve yeniden çalıştır. [Yeni makbuzlar](#makbuzlar) da buna dahil. |
| `conflict` | 2 | `conflicts` içindeki dosyaları düzelt, `recovery_steps` içinde yazan Git komutunu çalıştır, sonra komutu yinele. Vazgeçme komutu da oradadır; `git rebase --abort` durduktan sonra yazdıklarını da siler, önce `git status` listesindeki değişen dosyaları başka yere kopyala. |
| `unsafe_incoming` | 2 | Uzak depodan beklenmeyen bir dosya geliyor. Hiçbir dosya değişmedi; aşağıya bak. |
| `sync_degraded` | 2 | Git adımı bitti ama indeks uyarı verdi, gönderim yapılmadı. `python3 beyin.py sync` ile nedenini gör. |
| `push_rejected` | 2 | Uzak depo gönderimi kabul etmedi, çoğunlukla yeni commit gelmiştir. Aynı komutu yeniden çalıştır. |
| `push_timeout` | 2 | Gönderim 10 dakikada bitmedi; sonradan ulaşmış olabilir. Biraz sonra aynı komutu yinele: `up_to_date` ulaştığını gösterir. Ulaşmadıysa kasada `git push` çalıştır. |
| `busy` | 2 | Bu makinede başka bir `--sync-once` sürüyor veya indeks yenilenirken dal değişti. Bekleyen commitleri inceleyip yeniden dene. |

Git yoksa, dal bir uzak dalı izlemiyorsa ya da ağ hatası olursa komut çıkış 1 ile durur ve nedeni yazar. İki neden sık
görülür:

- `git fetch` da en çok 10 dakika beklenir. Büyük dosyalar yavaş hatta daha uzun sürüyorsa kasada `git fetch` çalıştır,
  bitince komutu yinele.
- `git rebase did not start` çakışma değildir; ardında Git'in kendi nedeni yazar (örneğin yarıda kalan bir işten
  `.git/index.lock` kalmıştır). Onu düzelt, komutu yinele. Git, kullanımda olan bir dosya yüzünden yarıda durduysa mesajdaki
  adımlarla geri dön, o arada commit atma.

`devices`, `--plan`, `--sync-once` ve `doctor`, bekleyen Git stash kaydı varsa sayısını bildirir; içeriğini göstermez.
`doctor` ayrıca eksik [`.gitattributes` kurallarını](MULTI-MACHINE.md#önerilen-gitattributes) söyler.

### `unsafe_incoming`

`unsafe_paths` ilk 30 yolu nedeniyle yazar, toplam sayı `unsafe_count` içindedir:

| Neden | Ne geliyor |
| --- | --- |
| `link`, `submodule` | Sembolik bağ ya da Git alt modülü |
| `yakala_local` | Yakala'nın bu makinede kalması gereken `.ham/` ve `Yakala/dosyalar/` içeriği |
| `launch_file` | Yeni bir kök Python modülü (`beyin.py` dahil), içinde `__init__.py` olan kök klasör, `__pycache__/`, `*.pyc`, `node_modules/` ya da kökte `package.json`, `.npmrc`, `yt-dlp.conf` |
| `ignored_here` | Bu makinenin dışladığı ve izlemediği bir dosya. Kural `.gitignore`, `.git/info/exclude` veya genel Git ayarından gelebilir. |
| `case_clash` | Windows veya macOS'ta, buradaki bir dosyadan yalnız büyük küçük harfle ayrılan yeni bir not |

`git log --stat 'HEAD..@{u}'` ile gelen commit'lere bak. Yanlışlıkla eklenmiş yerel dosyaları gönderen makinede
[Git'ten çıkar](MULTI-MACHINE.md#daha-önce-izlenen-kurulum-dosyalarını-ayırmak). `case_clash` için notu silme: gönderen
makinede `git mv` ile gerçekten farklı bir ad ver (örneğin `rapor-ev.md`), commit et ve gönder. Bu denetimi aşmak için elle
`git pull` yapma; Git dışlanan yerel dosyanın üstüne yazabilir.

### Makbuzlar

[Çoklu makine düzeninde](MULTI-MACHINE.md) `receipts/` içindeki makbuzlar ve gizlilik bilgilerini taşıyan JSON
dosyaları birlikte eşitlenir. `daily/v3/` ve `knowledge/v3/` görünümlerini her bilgisayar kendi üretir.

- `dirty_worktree` içinde `?? receipts/` görürsen bu klasörde Git'in henüz izlemediği dosyalar var. Komut `fetch` öncesinde
  durur. `--push` versen bile önceki commit'ler de bekler.
- `unsafe_incoming` içinde makbuzun nedeni `ignored_here` ise öbür bilgisayarın gönderdiği yolu bu bilgisayar
  dışlıyor. Komut `fetch` yaptı ama `rebase` başlamadı. Tek bilgisayarda `receipts/` klasörünü dışlamak bu duruma yol açar.

1. `git status --short --untracked-files=all -- receipts/` ile yerel değişikliklere bak. Dışlanan dosyalar bu listede
   görünmez. `ignored_here` varsa önce yerel `receipts/` klasörünün bir kopyasını güvenli bir yere, kasa dışına al.
   `git check-ignore -v -- receipts/DOSYA` komutunda `DOSYA` yerine `unsafe_paths` içindeki makbuzun adını yaz.
   Gelen dosyaları inceledikten sonra yalnızca paylaşılan makbuzları yanlışlıkla dışlayan kuralı düzelt ve listeyi yeniden al.
2. Yeni makbuzları ve ilgili JSON dosyalarını incele. Paylaşmak istediklerini birlikte Git'e ekle,
   `git diff --cached --stat` ile commit'e girecek tüm dosyaları kontrol et ve commit et.
3. `git status --short` temizse `python3 beyin.py devices --sync-once --push` komutunu yeniden çalıştır.
   Aynı makbuzun iki sürümü çakışırsa [eşitleme çakışmaları](MULTI-MACHINE.md#eşitleme-çakışmaları) adımlarını izle.

Denetim, zaten izlenen dosyalardaki sıradan değişiklikleri ve silmeleri durdurmaz. Başka araçların okuduğu kök
dosyalarını (`.mcp.json`, `.envrc` gibi) da incelemez; yalnız güvendiğin bir depoyu kullan.
