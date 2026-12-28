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

- Not klasöründeki `Beyni Güncelle` dosyasını (Windows'ta `Beyni Guncelle.cmd`) çift tıklamak da `beyin.py update` çalıştırır.
- `update --check` son kararlı paketi indirip geçici klasörde dener.
- Aynı sürümde `update --plan` dosyaları karşılaştırmadan `noop` dönebilir. Yerel değişiklikler için `python3 beyin.py doctor --human` çalıştır.
- Not klasörünü taşıdıysan [yeni yolu tanıt](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak).

### İnternetsiz güncelleme

Resmi ZIP'in [özetini doğrula](#paketin-kurucusuyla-güncelleme-ve-onarım). Bu yolda otomatik denetim yoktur. ZIP'in tam yolunu yaz.

```sh
python3 beyin.py update --package "/indirilen/beyin-v3-X.Y.Z.zip"
```

### Güncellemeden sonra

- Sonuçta "Güncelleme sonrası adımlar" varsa onları uygula.
- 3.39.0 ya da daha eski bir sürümden geldiysen ve kasan büyükse bir kez `python3 beyin.py sync --passages` çalıştır. Çalıştırmazsan arama dizini arkada kurulurken ilk birkaç mesaj notsuz kalabilir.
- Kullandığın eklentileri (`extras`) depodan yeniden al, `update` onları yenilemez. Beceri olarak içe aktardığını önce [elle kaldır](DIS-PARCALAR.md#skilli-elle-kaldırma), sonra yenisini içe aktar.
- [Yeni kancaların izinlerini incele](../../README.md#istemciler).
- Hermes kullanıyorsan gateway'i veya Desktop arka ucunu yeniden başlat ([Hermes adımları](HERMES.md#güncellemeden-sonra-yerel-oturumlar-ve-kanallar)).

## Neler değişir?

Güncelleme Beyin'in kurduğu kodu, becerileri ve istemci bağlantılarını yeniler. Notların kalır. Kendi talimatlarını `AGENTS.md` içindeki `<!-- beyin-v3:end -->` satırının altına, beceri eklerini `.agents/skills-local/<beceri-adı>.md` dosyasına yaz.

**Değişmiş veya silinmiş dosya uyarısı** alırsan değişikliklerini incele ve yedekle. Yalnız kurulu metne dönmeyi kabul ediyorsan şu komutu çalıştır.

```sh
python3 beyin.py update --restore-changed
```

Değiştirdiğin yönetilen dosyaların kopyası yerel durum klasöründe `changed-files/` altında kalır. Silinen sistem dosyaları yeniden yazılır.

## Kesinti veya sorun

### Güncelleme yarıda kaldıysa

```sh
python3 beyin.py recover
```

Önce başka bir güncellemenin sürmediğinden emin ol. `recover` planlanan işlemi tamamlar; sonra `doctor` ile kontrol et. Yarım işlem varken `doctor` ve `update --check` bunu söyler. Hata mesajı işlemin iptal edildiği anlamına gelmez, bazı dosyalar yazılmış olabilir.

`recover`, sonradan değişmiş bir dosyayla karşılaşırsa onu ezmez ve durur. O zaman `python3 beyin.py rollback` yarım işlemi iptal eder:

- geri alınabilen dosyalar önceki haline döner,
- sonradan değişenlere dokunulmaz, adları `kept_conflicts` altında listelenir.

Kaldırma (`--uninstall`) yarıda kaldıysa `rollback` onu iptal edemez; aynı `--uninstall` komutunu yeniden çalıştır.

### "runtime/updater busy"

İş bitince tekrar dene. Kilit dosyalarını silme. Mesaj state klasörüne yazılamadığını söylüyorsa diskte yer aç ya da klasörün iznini düzelt.

### Son güncellemeyi geri alma

**Hiç güncelleme yapmadıysan bu komut ilk kurulumu geri alır ve Beyin'i kaldırır.** Güncelleme yaptıysan yalnız son sistem işleminden önceki sürüme döner. Notların eski haline dönmez.

```sh
python3 beyin.py rollback
```

Güncellemeden sonra değiştirdiğin yönetilen bir dosya varsa `rollback conflict` ile durur ve dosyanın adını verir. Sonradan eklediğin izinler, kancalar, `AGENTS.md` ve `CLAUDE.md` içinde Beyin bloğunun dışına yazdıkların ve `.codex/config.toml` ayarların kalır.

Kasayı ya da state klasörünü son güncellemeden sonra taşıdıysan `rollback` durur ve hiçbir şeyi değiştirmez; sonraki güncelleme yeni bir yedek oluşturur.

Eski sürümler bazı gizlilik kurallarını tanımaz. [Makbuzların görünürlüğünü](MIGRATION.md#özel-notlara-dayanan-makbuzlar) kontrol et. Özellikle 3.24.0 ve öncesi [Jev klasör ayarını](JEV.md#klasörle-yerelde-tutma-isteğe-bağlı) yok sayar. Geri dönmeden önce Jev'i kapat.

<a id="bağlı-ana-sayfalardan-eski-sürüme-dönüş"></a>

#### Bağlı ana sayfa yüzünden duran rollback

Bağlı ana sayfaları tanımayan bir sürüme dönüş engellenebilir.

Mevcut sürümde kal ya da bu sayfaları vault dışına alıp tekrar dene. Yalnız bağlama işaretlerini silmek yetmez, kopyalanmış değerler sayfada kalır. Dosyaları elle eski sürümle değiştirmek veya eski kurucuyu çalıştırmak bu korumayı atlar.

<a id="invalid-legacy-skill-hashes-73"></a>

## Paketin kurucusuyla güncelleme ve onarım

Kurulu komut çalışmıyorsa, sistem dosyaları eksikse veya `invalid legacy skill hashes` ya da `transaction target escapes root` hatası aldıysan bu yolu kullan. Önce [yedek al](BACKUP.md) ve oturumları kapat.

1. [macOS ve Linux](../../README.md#kurulum) veya [Windows](../../SETUP-WINDOWS.md) adımlarıyla resmi ZIP'i indir ve SHA-256 özetini karşılaştır. Özet tutmuyorsa dur.
2. ZIP'i kasa dışında boş bir klasöre aç. Terminalde **paket klasörüne** geç. `/tam/yol/Beynim` yerine kendi not klasörünün yolunu yaz. Mevcut kurulumda `.beyin-runtime.json` içindeki `state` bu makinedeki kurulum klasörüyse iki komuta da `--state "/mevcut/state"` ekle ve gerçek yolu kullan.
3. Planı kontrol et.

   ```sh
   python3 scripts/install_v3.py --vault "/tam/yol/Beynim" --plan
   ```

   `index_scope` altında `skipped` aranmayan, `review` ise aranacak klasörleri gösterir. Liste eksik olabilir. Aranmasını istemediğin her klasör adı için sonraki komuta `--index-exclude-dir "Danışanlar"` gibi bir seçenek ekle.
4. Plan hata vermediyse kur.

   ```sh
   python3 scripts/install_v3.py --vault "/tam/yol/Beynim"
   ```

5. “Yarıda kalan kurulum tamamlandı” mesajını görürsen (`install_resumed: true`) kurulum komutunu bir kez daha çalıştır. Sonra not klasöründe `python3 beyin.py doctor` ile kontrol et.

Özel bir `state` yolu seçtiysen kurulum kaydı silinse de aynı yolu ver. [Eski klasöre ulaşamıyorsan](MULTI-MACHINE.md#eski-statee-artık-ulaşılamıyorsa) dosyaları ezme.

Silinen ayar dosyalarında son yedekten sonraki eklerin geri gelmeyebilir. `settings_notice` görürsen [gizlilik ve arama ayarlarını](PREFERENCES.md) yeniden kontrol et.

## Tam kaldırma: kalan bileşenleri kontrol et

Notların kalır. Bu komut yalnız adımları ve yolları gösterir.

```sh
python3 beyin.py kaldir
```

Kurmadığın parçaları atla. Kasanın yerini değiştirdiysen Yakala kısayolunu kaldırmadan önce eski konumu geri getir.

1. Not klasöründe `python3 beyin.py yakala kaldir`, `python3 beyin.py kapi kaldir` ve `python3 beyin.py launcher uninstall` adımlarından sana uyanları çalıştır. [Köprüyü](GLOBAL-BRIDGE.md#kaldır) ve [Hermes eklentisini](HERMES.md) ayrıca ayır.
2. [Doğruladığın ZIP'i](#paketin-kurucusuyla-güncelleme-ve-onarım) aç. **Paket klasöründe** kurucuyu kendi not klasörünün yoluyla çalıştır.

   ```sh
   python3 scripts/install_v3.py --vault "/tam/yol/Beynim" --uninstall
   ```

   `Uninstall conflict` elle değiştirdiğin bir sistem dosyasını adıyla söyler. Komutu `--restore-changed` ekleyerek yinele; senin halinin kopyası durum klasöründe `changed-files/` altında kalır.
3. Komut ayrı durum klasörünün yolunu gösterir. İçinde notlarının kopyası ve geçmiş bulunabilir. Silersen geri gelmez. **İçinde `changed-files/` varsa önce onu al:** elle değiştirdiğin Beyin dosyalarının tek kopyası odur. Makbuzlar, günlükler, kendi becerilerin ve ortak dosyalara eklediğin metin de kasada kalır.

## Sürüm bildirimleri

Varsayılan açıktır. Oturum açılınca kısa ömürlü bir süreç GitHub'dan günde en fazla bir kez sürüm bilgisini okur. Not veya istem gönderilmez, model çağrılmaz, kendiliğinden kurulum yapılmaz. Sonuç sonraki oturumda veya `doctor` çıktısında görünür; aynı sürüm 24 saatte en fazla bir kez hatırlatılır.

Kapatmak için not klasöründe çalıştır.

```sh
python3 beyin.py preferences --update-notifications off
```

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

   Plan temizse `--plan` olmadan tekrarla. Kurucu yeni yolu kaydeder. Kapı kurduysan kasada `py -3 beyin.py kapi kur` çalıştır, [genel köprü](GLOBAL-BRIDGE.md) kurduysan `bridge --install` komutunu önceki seçimlerinle yinele; ikisi de eski state yolunu taşır.
7. **İki taraftan doğrula.** `py -3 beyin.py doctor --json` komutunu hem ajan kabuğundan (paket içi) hem normal PowerShell'den (paket dışı) çalıştır. İkisinde de `state_location` altında `warnings` boş, `sibling_state_roots` boş ya da tek girdili olmalı. İnsan çıktısında (`doctor --human`) her uyarı `State konumu (bilgi):` ile başlar; hiç olmamalı.
8. **Eski klasörü ancak 7. adım geçtikten sonra sil.** Taşımadan önceki güncelleme artık `rollback` ile geri alınamaz.

### Bölünmüş state'i tanımak

İki klasör de sağlıklı bir kurulum gibi görünür; oturumun hangisini okuduğu paket içinde çalışıp çalışmadığına bağlıdır. Hangisinin güncel olduğuna `memory.sqlite3` tarihine ve receipt sayısına bakarak karar ver, onu yukarıdaki adımlarla taşı. Gerçek bölünme en güvenilir biçimde **paket dışından** görünür.

İki kopya farklıysa ikisini de yedekle. Hangi kayıtların eksik olduğunu karşılaştırmadan birini silme.

### Sandbox içindeki istemci state klasörünü listeleyemiyorsa (#1680)

Beyin `state`, içindeki `markdown-journal` ve vault'taki `.beyin-note-write` klasörlerini yalnız sahibine açık oluşturur. Kısıtlı yetkiyle çalışan bir istemci (örneğin Codex'in Windows `workspace-write` ortamı) bunları açamayabilir. Bu bozuk kurulum değildir. **Komutu sandbox dışında ya da normal bir terminalde çalıştır.** Yeniden kurma, state silme, klasör izinlerini genişletme.

- `state` kapalıysa `doctor` rapor üretmez, reddedilen klasörü söyler; `note-read` de çalışmaz.
- `.beyin-note-write` kapalıysa not yazma komutları çalışmaz.
- `markdown-journal` kapalıysa `note-create`, `task-create`, `task-update`, `receipt`, `observation approve` ve `checkpoint` içindeki receipt yazılamaz. `sync` çalışır ama yarım kalmış bir yazmayı tamamlayamaz.
- Son iki durumda `note-read` çalışır.
