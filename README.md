# İkinci Beyin

![İkinci Beyin: farklı ajanlar aynı Markdown notlarına bağlanır.](docs/assets/readme/cover.png)

**AI istemcin değişse de notların, kararların ve görevlerin aynı yerde kalsın.**

AvenoxBeyin, AI ajanlarınla kullanabileceğin yerel bir hafıza sistemi. Önemli bilgiyi Markdown dosyalarına kaydettirir, sonraki oturumda kaynağıyla bulursun. Klasörünü Obsidian'da veya istediğin metin editöründe açabilirsin.

**[Kurulum](#kurulum)** · [Gizlilik](#gizlilik) · [Günlük komutlar](docs/v3/KOMUTLAR.md) · [Kaldırma](#kaldırma) · [Görsel kurulum rehberi](https://avenox.io/ikincibeyin) · [Belgeler](#belgeler)

macOS · Windows · Linux &nbsp; | &nbsp; Python 3.11+ &nbsp; | &nbsp; [MIT lisansı](LICENSE)

## Ne işe yarar?

| İstediğin | Beyin ile yapabileceğin |
| --- | --- |
| Yeni oturumda kaldığın yerden devam etmek | Son işin sonucunu, açık konuları ve sonraki adımı kaynak notlara kaydetmek |
| Daha önce verdiğin kararı bulmak | Notlarda aramak, kararın geçtiği dosyayı açmak |
| Bir kaynağı kaybetmemek | Video, makale veya dosyayı **Yakala** ile gelen kutuna almak |
| Claude'dan Codex'e geçmek | Aynı klasördeki not ve görevleri başka bir desteklenen istemciyle kullanmak |

Kasanın ayrı bir kopyasını sakla: [Git bilmeden veya özel Git deposuyla yedekleme](docs/v3/BACKUP.md).

### Nasıl çalışır?

```mermaid
flowchart TB
    A["Sen ve AI ajanın"] -->|"Bilgiyi kaydet"| B["Yerel Markdown notları"]
    B -->|"Yerel arama"| C["İlgili notlar ve kaynakları"]
    C -->|"Sonraki oturumda bağlam"| A
```

Asıl kaynak dosyaların. Beyin bunların yerel indeksini tutar ve seçilen bağlamı kullandığın AI istemcisine verir. Sohbet geçmişinin tamamını kendiliğinden bilgiye dönüştürmez; kalıcı olmasını istediğin şeyi nota yazdırırsın.

> **V3.37.0** Beyin hızlandı: Mac'teki ölçümde mesajdan önceki bekleme yaklaşık beşte bir, `sync` yarıya yakın kısaldı. `özel: true` notu gizliyor, `up: [[Not]]` ve `tags: #proje` yazan notlar okunuyor. Görev ya da ana sayfa güncellenince başlıktaki yorumların silinmiyor. OneDrive ve Google Drive'daki kasalar için düzeltmeler var. [Sürüm notu](docs/v3/releases/3.37.0.md) · [Önceki sürüm](docs/v3/releases/3.36.0.md).

<a id="kurulum"></a>
## Üç adımda kurulum

**Gerekenler:** Python **3.11+** ve desteklenen bir AI istemcisi (kurulumu ve hesabı ayrı). Git, pip, ek API anahtarı veya sürekli açık sunucu gerekmez. Obsidian isteğe bağlıdır.

**Windows:** Bu sayfadaki komutlarda `python3` yerine `py -3`, `~/Beynim` yerine klasörün tam yolunu yaz (`"C:\Notlar\Beynim"`). Adımların tamamı: [Windows'ta kurulum](SETUP-WINDOWS.md).

### 1. Bir klasör seç

Yeni bir klasör veya mevcut Obsidian vault'un olabilir. Notlarını başka yere taşıman gerekmez.

### 2. AI istemcinde o klasörü aç

Claude Code, Codex veya aşağıdaki [istemcilerden](#istemciler) birini kullan. Kurulumu istediğin klasörde çalıştığından emin ol.

### 3. Bu mesajı yapıştır

```text
https://avenox.io/beyin.md adresini oku. Bu klasöre ikinci beynimi kur.
Mevcut kurulum varsa notlarımı koruyarak güncelle. Gerekli indirme ve
kurulum adımlarını sen yap. Sonunda örnek bir bilgiyi kaydedip yeni
oturumda geri okuyarak birlikte doğrulayalım.
```

Ajan resmi kararlı paketi indirir, checksum'u doğrular, mevcut bir kurulumu da bu paketin kurucusuyla günceller ve kurulumu kontrol eder. Klasörde zaten duran kodu kurulumdan önce çalıştırmaz. İstemcinin gösterdiği klasör veya hook güven incelemesini tamamla. Ardından **aynı klasörde yeni bir oturum aç**; Codex'te yeni hook tanımlarını `/hooks` ekranında incele.

<details>
<summary><strong>Terminalden kendim kurmak istiyorum</strong></summary>

Aşağıdaki adımlar macOS ve Linux içindir. Windows'ta [bu sayfayı](SETUP-WINDOWS.md) izle.

1. **Python'a bak:** `python3 --version` 3.11 veya üstünü göstermeli. Mac'in kendi Python'u 3.9'dur, yetmez. Yenisini [python.org](https://www.python.org/downloads/) adresinden kur, sonra yeni terminal aç.
2. [Son sürümden](https://github.com/avenoxai/avenoxbeyin/releases/latest) **`beyin-v3-X.Y.Z.zip`** ve yanındaki **`.sha256`** dosyasını indir (**Source code** arşivini değil). Terminalde indirdiğin klasöre geç (`cd ~/Downloads`), `X.Y.Z` yerine indirdiğin sürümü yazıp doğrula, sonuç `OK` olmalı:

   ```sh
   shasum -a 256 -c beyin-v3-X.Y.Z.zip.sha256
   ```

3. ZIP'i aç, terminalde **açtığın paket klasörüne** geç: `cd` ve bir boşluk yaz, klasörü pencereye sürükle, Enter'a bas. Aşağıda **`~/Beynim` yerine kendi not klasörünün yolunu yaz**; yolda boşluk varsa tam yolu tırnak içinde ver. Not klasörün yoksa önce oluştur, kurucu onu açmaz: `mkdir -p ~/Beynim`.
4. **Plana bak.** Bu komut hiçbir şey yazmaz:

   ```sh
   python3 scripts/install_v3.py --vault ~/Beynim --plan | python3 -m json.tool --no-ensure-ascii
   ```

   Çıktı uzundur, yalnız sonuna bak. Sondaki `index_scope` içinde `skipped` aranmayacak, `review` adı özel görünen ama aranacak klasörlerdir. Alan yoksa bu listelere giren klasör yoktur. Listeler her özel adı tanımaz; `Aile`, `Günlük` gibi klasörlere kendin de bak.
5. **Kur.** Aranmasını istemediğin her klasör için komutun sonuna `--index-exclude-dir "Danışanlar"` ekle:

   ```sh
   python3 scripts/install_v3.py --vault ~/Beynim
   ```

Sonra vault'u istemcinde aç, güven incelemesini tamamla ve yeni oturum başlat. [Ayrıntılı kurulum](SETUP-V3.md).

</details>

<a id="ilk-5-dakika"></a>
## İlk 5 dakika

Ajanına sırayla şunları söyle. Bunlar örnek mesajlar; kendi bilgilerinle değiştirebilirsin.

| Adım | Ajanına söyle |
| --- | --- |
| **Tanış** | “Beyin skill'ini kullan. Beni tanımak için birkaç kısa soru sor ve cevaplarımı notlara kaydet.” |
| **Kaydet** | “Örnek proje için Python seçtim, çünkü ekip Python biliyor. Bunu karar notu olarak kaydet.” |
| **Geri bul** | Yeni oturum aç: “Örnek projede hangi dili seçmiştik, neden? Kaynak notu göster.” |
| **Görev oluştur** | “Örnek projenin ilk taslağını hazırlamam için bir görev oluştur.” |

Kaydı dosyada, geri çağırmayı yeni oturumda kontrol et. Böylece kendi istemcinde bağlantının çalıştığını da görürsün.

<details>
<summary><strong>Kurulan beş skill ve isteğe bağlı paketler</strong></summary>

| Skill | Kullanım |
| --- | --- |
| **beyin** | Not bulma, bilgi kaydetme, görev ve iş sonucu oluşturma |
| **beyin-doktor** | Bağlantı, kayıt ve kurulum sorunlarını kontrol etme |
| **beyin-guncelle** | Güncelleme, sürüm kontrolü ve geri alma |
| **beyin-kontrol** | Hafızadaki bilgi hala doğru mu; yalnız sen isteyince çalışır, onaysız yazmaz |
| **veri-cek** | ChatGPT, Claude ya da Gemini'nin senin hakkında bildiklerini beyne taşıma; yalnız sen isteyince çalışır |

Kendi skill'lerin sessizce ezilmez. **İsteğe bağlı paketleri** kurucu getirmez, her birinin kurulumu kendi sayfasında:

- **Üretim:** [Video motoru](extras/video-motoru/README.md) · [Kapak üretimi](extras/kapak-uretimi/README.md) · [Görsel tasarım](extras/gorsel-tasarim/README.md) · [three.js motoru](extras/threejs-motoru/README.md) · [Kulak ve göz](extras/kulak-goz/README.md) (ses ve video inceletme)
- **Ajanı sınırlama:** [Silme kapısı](extras/silme-kapisi/README.md) · [Kesin sınırlar](extras/kesin-sinirlar/README.md) · [Kanıt denetçisi](extras/kanit-denetcisi/README.md) · [Geçiştirme denetçisi](extras/gecistirme-denetcisi/README.md) · [Uzun çıktı](extras/uzun-cikti/README.md)
- **Notlar ve bağlantılar:** [Rüya](extras/ruya/README.md) (notlarından öneri) · [Web AI köprüsü](extras/web-kopru/README.md) (Gemini, ChatGPT, Claude Web) · [Hivemind](extras/hivemind/README.md) (arkadaşının ajanıyla mesajlaşma)

</details>

<a id="istemciler"></a>
## Hangi istemcilerle kullanılır?

| İstemci | Kurulum sonrası |
| --- | --- |
| **Claude Code** | Vault klasöründe yeni oturum aç. |
| **Codex** | Yeni hook tanımlarını `/hooks` ile incele; yeni oturum aç. |
| **Google Antigravity** | Vault'u workspace olarak aç ve klasöre güven. [Kurulum](SETUP-V3.md) |
| **Kiro** | Hook'ları incele; yeni oturum aç. [Rehber](docs/v3/KIRO.md) |
| **Hermes Agent** | Profilde `beyin-v3` eklentisini etkinleştir. Normal CLI/TUI için paketle gelen dizin uyarlamasını kur. [Rehber](docs/v3/HERMES.md) |
| **OpenCode** | Vault klasöründe aç; eklenti yüklenir. [Rehber](docs/v3/OPENCODE.md) |
| **OMP / Oh My Pi** | Vault klasöründe aç; hook yüklenir. [Rehber](docs/v3/OMP.md) |
| **Pi** | Extension için proje güvenini onayla; yeni oturum aç. [Rehber](docs/v3/PI.md) |
| **OpenBot** | Açık CLI ile bağlam ve makbuz kullan. Yerel ajan klasörü için isteğe bağlı köprü bulunur. [Rehber](docs/v3/OPENBOT.md) |
| **DeepSeek Harness (DSH)** | Yalnız açık `context`/`receipt` CLI kullanımı; otomatik teslim doğrulanmadı. [Rehber](docs/v3/DSH.md) |

İstemcilerin hook ve güven akışları farklıdır. Codex Desktop'ta açık skill kullanımı ile otomatik hook teslimi aynı şey değildir; otomatik Desktop akışı henüz doğrulanmış sayılmaz. [Gerçek istemci kontrolleri](docs/v3/LIVE-CLIENTS.md).

Başka proje klasörlerinde çalışırken merkezi beynine erişmek için [isteğe bağlı genel köprü](docs/v3/GLOBAL-BRIDGE.md) var. Bir projeyi tek cümleyle bağlamak için bir kez `beyin.py kapi kur`, sonra proje klasöründe ajana "hafızamı burada kullan" de: [Kapı](docs/v3/KAPI.md). Birden çok bağımsız Git deposuyla çalışıyorsan her depoyu kendi yerinde bağlayıp son oturum özetini klasör yoluyla seçebilirsin. [İki depolu örnek](docs/v3/KAPI.md#birden-çok-git-deposuyla-çalışma)

## Bir kaynağı tek tuşla yakala

Video, tweet, makale, mail veya dosyayı gelen kutuna al. Sonra ajanına **“yakalananları işle”** de; metni çıkarıp notlarına bağlasın.

**Bir kez, vault klasöründe:**

```sh
python3 beyin.py yakala kur
```

| macOS | Windows | Linux |
| --- | --- | --- |
| `Control + Option + B` | `Ctrl + Alt + B` | KDE Plasma'da `Ctrl + Alt + B`; diğer masaüstleri için [rehber](docs/v3/YAKALA.md) |

Varsayılan **Enter** yalnız kartı kaydeder. İstersen Claude Code veya Codex ajan modunu ayrıca açıp **Ctrl+Enter** ile o kartı ajana gönderebilirsin. Word (.docx) belgeleri desteklenir; YouTube sesini yazıya çevirme gibi ek işler ayrı araçlar gerektirebilir. [Yakala rehberi](docs/v3/YAKALA.md).

## Beynine tarayıcıdan bak

Görevlerini, son iş sonuçlarını ve doktor özetini tek ekranda gör. İsteğe bağlı web görünümünü **vault klasöründe** aç:

```sh
python3 beyin.py web ac
```

![Örnek verilerle gerçek Beyin web arayüzünün görev görünümü.](docs/assets/readme/web-tasks.png)

*Gerçek arayüz, örnek not ve görevlerle, salt okunur modda görüntülendi. Kişisel veri içermez.*

Yalnız bu bilgisayarda açılır; 30 dakika kullanılmazsa kapanır. Kurulum sırasında kendiliğinden başlamaz. Sadece görüntülemek için `web ac --read-only` kullan. [Web rehberi](docs/v3/WEB.md).

## Güncelleme ve yardım

Ajanına **“beynimi güncelle”**, sorun varsa **“beyin-doktor ile kontrol et”** de. Terminalde, **vault klasöründe** (`cd ~/Beynim`):

```sh
python3 beyin.py update
python3 beyin.py doctor
```

Beyin günde en fazla bir kez GitHub'daki sürüm bilgisine bakar ve yeni sürümü oturum açılışında hatırlatır. Not göndermez, kendiliğinden kurmaz. GitHub'dan bildirim istersen depo sayfasında **Watch > Custom > Releases** seç. Sürümle ilgili sorunu [Discussions](https://github.com/avenoxai/avenoxbeyin/discussions/categories/announcements) altına yazabilirsin.

Güncelleme notlarına dokunmaz. Yönetilen bir dosyayı elle değiştirdiysen ezmez, çakışmayı bildirir. **Yakala kullanıyorsan** güncellemeden sonra `python3 beyin.py yakala kur` komutunu yeniden çalıştır. [Günlük komutlar](docs/v3/KOMUTLAR.md) · [Çevrimdışı güncelleme, `rollback` ve `recover`](docs/v3/UPDATE.md)

## Kaldırma

Notların yerinde kalır. **Vault klasöründe** `python3 beyin.py kaldir` çalıştır: hiçbir şeyi kaldırmaz, sana uyan adımları yollarıyla yazar. Özeti:

1. Kapı ya da Yakala kurduysan **vault klasöründe** önce onları kaldır. Kasanın adını değiştirdiysen önce eski adını geri ver, yoksa Yakala kısayolu yerinde kalır:

   ```sh
   python3 beyin.py kapi kaldir
   python3 beyin.py yakala kaldir
   ```

2. [Son sürümün](https://github.com/avenoxai/avenoxbeyin/releases/latest) ZIP'ini indirip aç, **paket klasöründe** kendi klasörünün yoluyla çalıştır. Kurulu sürümün daha eski olması sorun değil:

   ```sh
   python3 scripts/install_v3.py --vault ~/Beynim --uninstall
   ```

Vault dışındaki state klasörü de kalır, içinde notlarının bir kopyası vardır. Komut yolunu yazar; istemiyorsan sil. Ayrıntılar: [Tam kaldırma](docs/v3/UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et).

## Gizlilik

Notların ve arama indeksi bu bilgisayarda durur. Ajanın bulduğu notlar, kullandığın AI istemcisinin sağlayıcısına gider.

**Bir notu gizlemek için** en üstüne şu üç satırı koy (not zaten `---` ile başlıyorsa yalnız ortadaki satırı o bloğa ekle). Not aramada ve otomatik bağlamda görünmez:

```text
---
visibility: private
---
```

- Adı `Müşteriler`, `Finans`, `Fatura`, `Özel` gibi olan klasörler **hiç aranmaz**.
- `Danışanlar` ya da `Sağlık` gibi klasörler **aranır**. İstemiyorsan vault klasöründe `python3 beyin.py preferences --index-exclude-dir Danışanlar`, ardından `python3 beyin.py sync` çalıştır.
- `remote_allowed: false` notu, metni dışarı çıkaran isteğe bağlı parçalardan (Jev, web köprüsü gibi) saklar. AI istemcin notu yine görür.

Bunlar Beyin'in süzgeçleridir. Klasöre erişim verdiğin ajan dosyayı kendisi açabilir. [Korumaların karşılaştırması](docs/v3/PREFERENCES.md#hassas-klasörlerin-korunması)

## Merak edilenler

<details>
<summary><strong>Ek maliyet veya sürekli çalışan bir servis var mı?</strong></summary>

Yerel kontroller model çağırmaz. Ajana yaptırdığın işler ve eklenen bağlam istemcinin normal tüketimine girer. “Ekonomik moda geç” veya “otomatik kontrolleri kapat” diyebilirsin.

Sürekli çalışan bir servis yoktur. Yakala dinleyicisi, web görünümü ve Jev isteğe bağlıdır, kapalı gelir.

[Normal / Ekonomik / Manuel modlar](docs/v3/PREFERENCES.md) · [Jev](docs/v3/JEV.md)

</details>

<details>
<summary><strong>Her şeyi hatırlar mı? Eski sohbetlerim ne olur?</strong></summary>

Arama yerel kelime eşleştirmesine dayanır; her soruda doğru hatırlama garantisi yoktur. Önemli kararları nota yazdır, gerektiğinde kaynağını açtır. İş sonucu kaydı da ajanın yazdığı bir iddiadır; bağımsız doğrulama yerine geçmez.

Eski sohbetlerin otomatik alınmaz. İsteğe bağlı sohbet izi ve geçmişten özet: [chat-trace rehberi](docs/v3/CHAT-TRACE.md).

</details>

<details>
<summary><strong>V2'den geliyorum veya vault'u başka bilgisayara taşıyorum</strong></summary>

V2'den geçişte aynı kurucuyu mevcut vault üzerinde çalıştırırsın. Notlar ve eski günlükler korunur; tanınan eski otomatik yazıcılar geri alınabilir biçimde devreden çıkarılır. Özelleştirilmiş dosyalar varsa kurucu durup açıklar. V2'nin arka planda model çağıran derleyicisi V3'te çalışmaz.

Vault'u taşımak ve birden çok makinede kullanmak ayrı adımlar gerektirir; çalışma veritabanını sıradan bir eşitlenen dosya gibi paylaşma.

[V2 geçişi](docs/v3/MIGRATION.md) · [Birden çok makine](docs/v3/MULTI-MACHINE.md) · [Kademeli çoklu cihaz düzeni](docs/v3/DEVICES.md) · [Tarihsel V2 rehberi](docs/V2-README.md)

</details>

<a id="belgeler"></a>
## Belgeler ve katkı

| Aradığın | Rehber |
| --- | --- |
| Günlük komutlar | [Komut sayfası](docs/v3/KOMUTLAR.md) |
| Açılış hafızası, kişilik ve arşivleme | [Companion](docs/v3/COMPANION-PARITY.md) |
| Çalışma alanları ve not bağlantıları | [V3.13.0 yenilikleri](docs/v3/releases/3.13.0.md) |
| Teknik mimari ve kaynak biçimi | [V3 belgeleri](docs/v3/README.md) · [Runtime](docs/v3/RUNTIME.md) · [Markdown](docs/v3/MARKDOWN.md) |
| Neler test edildi? | [Platform testleri](docs/v3/PLATFORM-TESTS.md) · [Gerçek istemciler](docs/v3/LIVE-CLIENTS.md) |
| Bir hata veya katkı | [Issue aç](https://github.com/avenoxai/avenoxbeyin/issues) · [Katkı rehberi](CONTRIBUTING.md) |
| Soru, fikir ve sürüm duyuruları | [Discussions](https://github.com/avenoxai/avenoxbeyin/discussions) |

Avenox'un günlük ikinci beyin iş akışlarından geliştirildi. Katkı veren herkese teşekkürler. V2 bilgi derleme fikri için [Karpathy'nin bilgi tabanı deseninden](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) yararlanıldı.
