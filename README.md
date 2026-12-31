<p align="right"><b>Türkçe</b> · <a href="README.en.md">English</a></p>

<p align="center"><img src="docs/assets/readme/kapak-tr.webp" alt="İkinci Beyin. Ajanın unutur, notların unutmaz." width="100%"></p>

<p align="center">
  <a href="https://github.com/avenoxai/avenoxbeyin/stargazers"><img src="https://img.shields.io/github/stars/avenoxai/avenoxbeyin?style=flat-square&amp;label=y%C4%B1ld%C4%B1z&amp;labelColor=1F1813&amp;color=F5C518" alt="yıldız"></a>
  <a href="https://github.com/avenoxai/avenoxbeyin/releases/latest"><img src="https://img.shields.io/github/v/release/avenoxai/avenoxbeyin?style=flat-square&amp;label=s%C3%BCr%C3%BCm&amp;labelColor=1F1813&amp;color=E8B23A" alt="sürüm"></a>
  <a href="docs/v3/PLATFORM-TESTS.md"><img src="https://img.shields.io/badge/macOS_%C2%B7_Windows_%C2%B7_Linux-1F1813?style=flat-square" alt="macOS, Windows, Linux"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-3.11+-E8B23A?style=flat-square&amp;labelColor=1F1813" alt="Python 3.11+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/lisans-MIT-E8B23A?style=flat-square&amp;labelColor=1F1813" alt="MIT"></a>
</p>

<p align="center">
  <b>Claude Code, Codex ve diğer AI ajanların için yerel hafıza.</b><br>
  Kararların, görevlerin ve notların kendi bilgisayarında, düz Markdown dosyalarında durur.<br>
  Ajan değişir, sohbet kapanır, hafıza kalır.
</p>

<p align="center">
  <a href="#kurulum"><b>Üç adımda kur</b></a> ·
  <a href="#ilk-5-dakika">İlk 5 dakika</a> ·
  <a href="#gizlilik">Gizlilik</a> ·
  <a href="docs/v3/KOMUTLAR.md">Komutlar</a> ·
  <a href="https://avenox.io/ikincibeyin">Görsel rehber</a> ·
  <a href="#belgeler">Belgeler</a>
</p>

<p align="center"><img src="docs/assets/readme/demo-tr.webp" alt="Claude Code'a söylenen kutu kararı nota yazılıyor. Yeni bir oturumda Codex aynı notu bulup rengi ve nedenini söylüyor." width="100%"></p>

<p align="center"><sub>Cevaplar gerçek: kararı Claude Code kaydetti, yeni bir oturumda Codex buldu. Fırın uydurma.</sub></p>

## Neden Beyin?

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/kaynak.webp" alt="Limon elindeki kartı ve kartın çıktığı çekmeceyi gösteriyor." width="100%">
      <h3>Cevap kaynağıyla gelir</h3>
      <p>“Kutuda hangi rengi seçmiştik?” diye sorarsın, rengi, nedenini ve hangi dosyadan geldiğini görürsün. İnanmak zorunda değilsin, notu açıp bakarsın.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/ajan.webp" alt="Üç farklı bilgisayar aynı not çekmecesine bağlı." width="100%">
      <h3>Ajan değişir, notlar kalır</h3>
      <p>Pazartesi Claude Code, salı Codex. İkisi de aynı klasörü okur, kaldığın yeri bilir. Geçmişin bir uygulamanın içinde kilitli kalmaz.</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/sessiz.webp" alt="Limon kapalı çekmecelerin önünde sessizce çay içiyor." width="100%">
      <h3>Söyleyecek şey yoksa susar</h3>
      <p>Beyin her mesaja not yapıştırmaz. Emin olduğu notu getirir, gerisini ajan gerekince kendisi arar. Sohbetin bağlamla dolmaz.</p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/assets/readme/yerel.webp" alt="Limon kart dolabını anahtarla kilitliyor." width="100%">
      <h3>Notların sende durur</h3>
      <p>Bulut hesabı yok, sürekli çalışan servis yok. Klasörünü Obsidian'da ya da istediğin metin editöründe açabilirsin. <a href="#gizlilik">Neyin nereye gittiği</a> aşağıda yazıyor.</p>
    </td>
  </tr>
</table>

> **V3.46.0** Artık notlarını ve dosya adlarını bilgisayarında şifreleyip ayrı bir Git deposunda yedekleyebilirsin. [Şifreli yedek nasıl kurulur?](docs/v3/BACKUP.md#şifreli-git-yedeği) · [Sürüm notu](docs/v3/releases/3.46.0.md) · [Önceki sürüm](docs/v3/releases/3.45.3.md)

<a id="kurulum"></a>
## Üç adımda kurulum

Terminale bir şey yazman gerekmez. **Claude Code** veya **Codex** kurulu, hesabın açık olsun. [Başka uygulamalar](#istemciler) da olur. Python 3.11 veya üstü gerekir, yoksa ajan kurmak için senden izin ister.

**1. Bir klasör seç.** Yeni başlıyorsan `Beynim` adında boş bir klasör oluştur. Zaten notların varsa (örneğin Obsidian'da) onların klasörünü kullan. Hiçbir dosyayı taşıman gerekmez, ama önce [bir yedek al](docs/v3/BACKUP.md).

**2. Klasörü uygulamanda aç.** Uygulamanda **klasör aç** ya da **proje ekle** seçeneğini bul. Klasöre güvenip güvenmediğini sorarsa adını kontrol et, doğruysa onayla.

**3. Bu mesajı sohbete yapıştır:**

```text
https://avenox.io/beyin.md adresini oku. Bu klasöre ikinci beynimi kur.
Mevcut kurulum varsa notlarımı koruyarak güncelle. Gerekli indirme ve
kurulum adımlarını sen yap. Sonunda uydurma bir örnek notu kaydet, aynı
sohbette Beyin'de ara ve cevabı notun dosya adıyla göster.
```

Ajan resmi paketi indirir, bozulmadan indiğini kontrol eder ve kurar. İndirme, komut çalıştırma ve dosya yazma için izin isterse oku, uygunsa onayla. Klasörde notların varsa kurmadan önce hangilerinin aranmamasını istediğini sorar.

**Oldu mu?** Aynı sohbette örnek sorunun cevabını ve altında dosyanın adını görürsün, örneğin `notes/ornek-piknik.md`. Görmezsen şunu yaz: “Beyin'i kontrol et. Örnek notu yeniden yazmadan ara, bulamazsan söyle.” Örnek dosyayı sonra silebilirsin.

**Sonraki sohbetler:** Hep aynı klasörü aç, Beyin ilgili notlarını kendisi getirir. Codex'te bunun için bir kez terminalde `/hooks` yaz ya da masaüstünde `Settings > Hooks` bölümünü aç ve listedeki Beyin komutlarını onayla.

<details>
<summary><strong>Terminalden kendim kurmak istiyorum</strong></summary>

Aşağıdaki adımlar macOS ve Linux içindir. Windows'ta [bu sayfayı](SETUP-WINDOWS.md) izle. Git, pip veya API anahtarı gerekmez.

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

Sonra not klasörünü uygulamanda aç, güven sorusunu yanıtla ve yeni bir sohbet başlat. [Ayrıntılı kurulum](SETUP-V3.md).

</details>

**Windows'ta** bu sayfanın kalanındaki komutlarda `python3` yerine `py -3`, `~/Beynim` yerine klasörün tam yolunu yaz (`"C:\Notlar\Beynim"`).

<a id="ilk-5-dakika"></a>
## İlk 5 dakika

Kurulumdan sonra ajanına şunları söyle. Bunlar örnek mesajlar; kendi bilgilerinle değiştirebilirsin.

| Adım | Ajanına söyle |
| --- | --- |
| **Tanış** | “Beni tanımak için birkaç kısa soru sor ve cevaplarımı Beyin'e kaydet.” |
| **Kaydet** | “Çınar Fırını için mavi kutu seçtik, çünkü rafta kolay görünüyor. Bunu karar notu olarak kaydet.” |
| **Geri bul** | Yeni bir sohbet aç: “Çınar Fırını için hangi kutuyu seçtik, neden? Kaynak notu göster.” |
| **Görev oluştur** | “Çınar Fırını kutularının siparişi için bir görev oluştur.” |
| **Keşfet** | “Beyinle neler yapabilirim?” |

Üçüncü adımda cevabı ve notun dosya adını görürsen yeni sohbet notlarına ulaşıyor demektir. Cevap gelmezse “Beyin'de ‘Çınar Fırını’ diye ara ve dosya adını göster” de. [Not bulunamıyorsa](docs/v3/KOMUTLAR.md#bir-not-bulunamıyorsa)

<details>
<summary><strong>Kurulan altı skill ve isteğe bağlı paketler</strong></summary>

| Skill | Kullanım |
| --- | --- |
| **beyin** | Not bulma, bilgi kaydetme, görev ve iş sonucu oluşturma |
| **beyin-doktor** | Bağlantı, kayıt ve kurulum sorunlarını kontrol etme |
| **beyin-guncelle** | Güncelleme, sürüm kontrolü ve geri alma |
| **beyin-kontrol** | Hafızadaki bilgi hala doğru mu; yalnız sen isteyince çalışır, onaysız yazmaz |
| **beyin-neler** | “Beyinle neler yapabilirim?” diye sorunca kendi işinden en çok üç örnek verir |
| **veri-cek** | ChatGPT, Claude ya da Gemini'nin senin hakkında bildiklerini beyne taşıma; yalnız sen isteyince çalışır |

Kendi skill'lerin sessizce ezilmez. **İsteğe bağlı paketleri** kurucu getirmez, her birinin kurulumu kendi sayfasında:

- **Üretim:** [Video motoru](extras/video-motoru/README.md) · [Kapak üretimi](extras/kapak-uretimi/README.md) · [Görsel tasarım](extras/gorsel-tasarim/README.md) · [three.js motoru](extras/threejs-motoru/README.md) · [Kulak ve göz](extras/kulak-goz/README.md) (ses ve video inceletme)
- **Ajanı sınırlama:** [Silme kapısı](extras/silme-kapisi/README.md) · [Kesin sınırlar](extras/kesin-sinirlar/README.md) · [Kanıt denetçisi](extras/kanit-denetcisi/README.md) · [Geçiştirme denetçisi](extras/gecistirme-denetcisi/README.md) · [Uzun çıktı](extras/uzun-cikti/README.md)
- **Notlar ve bağlantılar:** [Rüya](extras/ruya/README.md) (notlarından öneri) · [Web AI köprüsü](extras/web-kopru/README.md) (Gemini, ChatGPT, Claude Web) · [Hivemind](extras/hivemind/README.md) (arkadaşının ajanıyla mesajlaşma)

</details>

## Ölçtük

<p align="center"><img src="docs/assets/readme/sayilar-tr.webp" alt="60 sorunun 60'ı doğru, Beyin olmadan 57. Soru başına 1,6 araç çağrısı, Beyin olmadan 4,8. 20.000 notluk kasada mesaj başına arama 148 milisaniye." width="100%"></p>

<p align="center"><sub>Doğru cevap ve araç çağrısı: gerçek ajan (Sonnet 5.6), 760 uydurma not, 60 soru, <a href="docs/v3/releases/3.41.0.md">3.41.0</a>. Arama süresi: <a href="docs/v3/releases/3.40.0.md">3.40.0</a>, bir Mac'te ortanca.</sub></p>

<a id="istemciler"></a>
## Hangi istemcilerle kullanılır?

<p align="center"><img src="docs/assets/readme/istemciler-tr.webp" alt="Claude Code, Codex, Cursor, Antigravity, Kiro, OpenCode ve beş istemci daha." width="100%"></p>

<details>
<summary><strong>Her istemcide kurulumdan sonra ne yapılır?</strong></summary>

| İstemci | Kurulum sonrası |
| --- | --- |
| **Claude Code** | Vault klasöründe yeni oturum aç. |
| **Codex** | Yeni hook tanımlarını terminalde `/hooks`, masaüstünde `Settings > Hooks` ile incele; yeni oturum aç. |
| **Cursor masaüstü** | Kasa klasörünü aç. Cursor, Claude ayarlarını kullanabilir. Notların sohbete otomatik geldiği henüz doğrulanmadı. [Ayarı kontrol et](docs/v3/PLATFORM-TESTS.md#cursor) |
| **Google Antigravity** | Vault'u workspace olarak aç ve klasöre güven. [Kurulum](SETUP-ANTIGRAVITY.md) |
| **Kiro** | Hook'ları incele; yeni oturum aç. [Rehber](docs/v3/KIRO.md) |
| **Hermes Agent** | Profilde `beyin-v3` eklentisini etkinleştir. Normal CLI/TUI için paketle gelen dizin uyarlamasını kur. [Rehber](docs/v3/HERMES.md) |
| **OpenCode** | Vault klasöründe aç; eklenti yüklenir. [Rehber](docs/v3/OPENCODE.md) |
| **OMP / Oh My Pi** | Vault klasöründe aç; hook yüklenir. [Rehber](docs/v3/OMP.md) |
| **Pi** | Extension için proje güvenini onayla; yeni oturum aç. [Rehber](docs/v3/PI.md) |
| **OpenBot** | Açık CLI ile bağlam ve makbuz kullan. Yerel ajan klasörü için isteğe bağlı köprü bulunur. [Rehber](docs/v3/OPENBOT.md) |
| **DeepSeek Harness (DSH)** | Yalnız açık `context`/`receipt` CLI kullanımı; otomatik teslim doğrulanmadı. [Rehber](docs/v3/DSH.md) |

İstemcilerin hook ve güven akışları farklıdır. Codex Desktop'ta açık skill kullanımı ile otomatik hook teslimi aynı şey değildir; otomatik Desktop akışı henüz doğrulanmış sayılmaz. [Gerçek istemci kontrolleri](docs/v3/LIVE-CLIENTS.md).

Başka proje klasörlerinde çalışırken merkezi beynine erişmek için [isteğe bağlı genel köprü](docs/v3/GLOBAL-BRIDGE.md) var. Bir projeyi tek cümleyle bağlamak için bir kez `beyin.py kapi kur`, sonra proje klasöründe ajana "hafızamı burada kullan" de: [Kapı](docs/v3/KAPI.md). Birden çok bağımsız Git deposuyla çalışıyorsan her depoyu kendi yerinde bağlayıp son oturum özetini klasör yoluyla seçebilirsin. [İki depolu örnek](docs/v3/KAPI.md#birden-çok-git-deposuyla-çalışma)

</details>

## Biraz daha fazlası

### Bir kaynağı tek tuşla yakala

Video, tweet, makale, mail veya dosyayı gelen kutuna al. Sonra ajanına **“yakalananları işle”** de; metni çıkarıp notlarına bağlasın. Bir kez, **vault klasöründe** kur:

```sh
python3 beyin.py yakala kur
```

| macOS | Windows | Linux |
| --- | --- | --- |
| `Control + Option + B` | `Ctrl + Alt + B` | KDE Plasma'da `Ctrl + Alt + B`; diğer masaüstleri için [rehber](docs/v3/YAKALA.md) |

Varsayılan **Enter** yalnız kartı kaydeder. İstersen Claude Code veya Codex ajan modunu ayrıca açıp **Ctrl+Enter** ile o kartı ajana gönderebilirsin. Word (.docx) belgeleri desteklenir; YouTube sesini yazıya çevirme gibi ek işler ayrı araçlar gerektirebilir. [Yakala rehberi](docs/v3/YAKALA.md).

### Beynine tarayıcıdan bak

Görevlerini, son iş sonuçlarını ve doktor özetini tek ekranda gör. **Vault klasöründe** aç:

```sh
python3 beyin.py web ac
```

<img src="docs/assets/readme/web.webp" alt="Örnek verilerle gerçek Beyin web arayüzünün görev görünümü." width="100%">

<sub>Gerçek arayüz, uydurma görevler. Yalnız bu bilgisayarda açılır, 30 dakika kullanılmazsa kapanır. Sadece bakmak için `web ac --read-only` kullan. [Web rehberi](docs/v3/WEB.md)</sub>

### Başka proje klasörlerinde de hatırlasın

Bir kez vault klasöründe `beyin.py kapi kur`, sonra proje klasöründe ajanına **“hafızamı burada kullan”** de. [Kapı rehberi](docs/v3/KAPI.md)

## Gizlilik

[Şifreli yedek](docs/v3/BACKUP.md#şifreli-git-yedeği) isteğe bağlıdır. Açarsan seçilen özel notlar da şifrelenerek belirlediğin depoya gider. Yerel dosyalar ve önceden gönderdiğin Git geçmişi değişmez.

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
<summary><strong>Claude Code bu klasörde zararsız mesajları bile reddediyor</strong></summary>

Önce aynı mesajı boş bir klasörde dene. Orada geçiyorsa neden, istemcinin bu klasörde topladığı bağlam olabilir. Claude Code'un kendi hafızasını bir kez kapatıp bak: `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 claude -p "naber"`. Ret kesiliyorsa Beyin'i kaldırman gerekmez. Claude Code'un hafızasındaki (`~/.claude/projects/<proje>/memory/`) eski kayıtları arşivle, projeye ait olanları kasadaki nota taşı. Sürerse Claude Code içinde `/feedback` ile bildir. [Bir kullanıcının ölçümü](https://github.com/avenoxai/avenoxbeyin/issues/3103)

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

Avenox'un günlük ikinci beyin iş akışlarından geliştirildi. V2 bilgi derleme fikri için [Karpathy'nin bilgi tabanı deseninden](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) yararlanıldı.

### Katkı verenler

Hata bulan, düzelten ve deneyen herkese teşekkürler.

<a href="https://github.com/avenoxai/avenoxbeyin/graphs/contributors"><img src="https://contrib.rocks/image?repo=avenoxai/avenoxbeyin&amp;max=60&amp;columns=15" alt="Katkı verenlerin profil resimleri"></a>

### Yıldız geçmişi

<a href="https://github.com/avenoxai/avenoxbeyin/stargazers"><img src="docs/assets/readme/yildiz-tr.webp" alt="Temmuz'dan Aralık 2026'ya GitHub yıldızlarının artışı." width="100%"></a>

<p align="center"><sub>İşine yaradıysa bir yıldız bırak, başkalarının bulmasını kolaylaştırır. <a href="LICENSE">MIT lisansı</a></sub></p>
