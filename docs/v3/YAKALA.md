# Yakala: tek tuşla beyne at

Video, tweet, makale, mail, PDF ya da aklına gelen bir cümle: gördüğün yerde tek tuşla yakala,
ajanın sonra okuyup dersleri ikinci beynine bağlasın. İsteğe bağlıdır; kurmazsan hiçbir şey değişmez.

| Ne istiyorsun? | Komut |
|---|---|
| Kur | `python3 beyin.py yakala kur` |
| Yakala | Kısayola bas ya da `python3 beyin.py yakala ekle "https://example.com/yazi"` |
| İşlet | Ajanına "yakalananları işle" de |
| Geri bul | Yakala penceresinde **Ctrl+F** ya da `python3 beyin.py yakala hatirla` |
| Durumu gör | `python3 beyin.py yakala durum` |
| Kaldır | `python3 beyin.py yakala kaldir` |

Komutları vault klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz.

## Kurulum (bir kez)

```sh
python3 beyin.py yakala kur
```

Ya da ajanına "yakala aracını kur" de. Kurulum şunları yapar:

| | Mac | Windows | Linux |
|---|---|---|---|
| Her uygulamada kısayol | `Control+Option+B` | `Ctrl+Alt+B` | KDE ve GNOME'da `Ctrl+Alt+B`; diğerlerinde [komutu sen bağlarsın](#linux) |
| Dosya gönderme | Finder'da dosyayı seç, kısayola bas | Sağ tık > Gönder > Beyne At | Dosya yöneticisinde kopyala, kısayola bas |
| Tarayıcı | Obsidian Web Clipper şablonu | Aynı | Aynı |
| Ajan | `beyin-yakala` skill'i | Aynı | Aynı |

Kısayol ek Python paketi istemez. Mac'te bir oturum açılış servisi (LaunchAgent), Windows'ta oturum
açılışında başlayan küçük bir dinleyici tuşu dinler. Linux'ta tuşu masaüstünün kendisi dinler.

Yalnız şablon ve skill istiyorsan `kur --kisayol-yok` kullan. Kısayol hiç kurulmadıysa bu seçim
saklanır ve sonraki düz `kur` da kısayol kurmaz; açmak için tuşu adıyla ver: `kur --tus ctrl+alt+b`.
`--kisayol-yok` kurulu bir kısayolu kaldırmaz: önce `kaldir`, sonra `kur --kisayol-yok` çalıştır.

**Güncellemeden sonra** `kur` komutunu bir kez yeniden çalıştır. Skill, şablon ve Mac/Windows
dinleyicisi yenilenir; tuşun, klasör seçimin ve kendi yazdığın işaretsiz skill korunur. Linux'ta
pencere vault'taki güncel betiği kendiliğinden kullanır. Eski kurulum için ayrıca:
[güvenlik güncellemesi](YAKALA-GUVENLIK-299.md).

## Yakala

1. Kısayola bas. Pencere neyin kaydedileceğini gösterir: tarayıcıdaki sayfa, seçili dosya ya da
   panodaki bağlantı, metin veya görüntü.
2. İstersen tek satır "neden" yaz.
3. **Enter** kaydeder, **Esc** vazgeçer.

Terminalden de olur:

```sh
python3 beyin.py yakala ekle "https://example.com/yazi" --neden "Fiyat tablosu için"
python3 beyin.py yakala ekle ~/Downloads/rapor.pdf
python3 beyin.py yakala ekle "Aklıma gelen cümle"
python3 beyin.py yakala ekle --metin "Uzun not" --baslik "Toplantı"
```

Bir `ekle` komutu tek kart yazar. Birden çok bağlantı verirsen ilki işlenir, diğerleri aynı kartın
`Ek bağlantılar` bölümüne yazılır; her biri işlensin istiyorsan ayrı `ekle` çalıştır. Dosyalar
(`file:///...` adresi de olur) kopyalanır, kalan her şey metin sayılır. Klasör ya da bulunamayan tam dosya
yolu reddedilir, kart yazılmaz. `ekle`, `kur` çalıştırılmadan da kart yazar.

Her yakalama kart klasöründe (varsayılan `📥 000-Inbox/Yakala/`) bir kart olur. Aynı sayfayı ikinci
kez yakalarsan yeni kart açılmaz, notun aynı karta eklenir. Gmail'de her mail ayrı karttır. Kart daha önce işlendiyse durumu değişmez;
çıktı yeniden işleme komutunu (`yakala isle <id>.md`) söyler.

Dosyanın bir kopyası kart klasörünün `dosyalar/` alt klasörüne yazılır. Addaki `[ ] | # ^ \ :`
karakterleri `_` olur (`rapor #3.pdf`, `rapor _3.pdf` olarak kopyalanır). Sembolik bağlantı (kısayol)
reddedilir; asıl dosyayı seç. Finder seçimi ve panoya kopyalanan dosya listesi tek seferde en çok 20 dosya
alır; kaçının dışarıda kaldığı pencerede ve kartta yazar. `ekle` ve Windows'taki **Gönder** menüsünde bu
sınır yoktur.

### Penceredeki seçenekler

Kaynağı satıra tıklayarak ya da tuşla açıp kapatırsın:

| Kaynak | Windows | Mac | Linux |
|---|---|---|---|
| İmlecin altındaki bağlantı | **Alt+I** | **Option+I** | **Alt+I** |
| Etkin sayfa | **Alt+S** | **Option+S** | **Alt+S** |
| Alıntılanan gönderi | **Alt+A** | yok | yok |
| Pano bağlantısı | **Alt+P** | **Option+P** (yalnız sayfa ve imleç bağlantısı birlikteyken) | **Alt+P** (aynı koşulla) |
| Pano metni / görüntüsü | **Alt+M** / **Alt+G** | **Tab** | **Tab** |
| Pencere görüntüsü | **Alt+W** | yok | yok |

- Fare bir bağlantının üstündeyse varsayılan kaynak odur; açık sayfa ikinci seçenek olarak durur.
- Birden çok bağlantı seçersen ana `url` sırası şudur: imleç bağlantısı, etkin sayfa, alıntılanan
  gönderi, pano bağlantısı. Diğerleri kartın `Ek bağlantılar` bölümüne ve `ek_urller` listesine
  yazılır; `isle` yalnız ana adresi işler.
- Yerel ya da özel ağ adresi (`192.168.x.x`, `nas.local`) ana kaynak olamaz. Ek bağlantı olarak
  seçilirse `ek_urller_yerel` listesine yalnız kayıt olarak yazılır, kart `private` olur ve `isle` onu
  açmaz.
- Windows'ta panoya son kayıttan sonra kopyalanan metin veya görüntü (ör. `Win+Shift+S`), sayfa ya da imleç
  bağlantısı okunmadıysa seçili gelir; okunduysa kapalı seçenektir.
  Yaşı bilinmeyen pano metni gösterilmez, görüntü ve bağlantı kapalı seçenek olarak kalır. Esc panoyu
  tüketmez.
- Windows'ta pencere görüntüsü sen seçmeden karta eklenmez. Küçük resme tıklamak onu büyük gösterir.
- Mac ve Linux'ta sayfa ile imleç bağlantısı birlikte geldiğinde pano bağlantısı kapalı bir satır olur
  (tıkla ya da Option/Alt+P), pano metni sunulmaz; not kutusuna yapıştırabilirsin. Linux'ta kopyalanmış dosya listesi tarayıcı sayfasından önce gelir.

**X ve Instagram:** Windows'ta imleç bir gönderinin üstündeyse o gönderinin bağlantısı seçilir;
alıntılanan gönderi ayrı ve kapalı bir seçenektir.

**Parola yöneticisi:** Panodaki içerik "kaydetme" işareti taşıyorsa pencere onu hiç önermez. Yine de
kaydetmek istersen `yakala ekle --metin` kullan. Linux'ta tkinter olmayan yolda yalnız `xsel` varsa bu
işaret görülemez.

### Tarayıcı: Obsidian Web Clipper

Giriş isteyen sayfalar (Gmail, ücretli makale) için bunu kullan: eklenti sayfayı tarayıcının içinden okur.

1. [Obsidian Web Clipper](https://obsidian.md/clipper) eklentisini kur.
2. Eklentinin ayarlarında **Şablonlar > İçe aktar** ile kart klasöründeki `beyne-at-web-clipper.json`
   dosyasını seç (tam yolu `kur` söyler).
3. Bir sayfada eklentiye bas, "Beyne at" şablonunu seç, istersen **Neden** bölümüne bir satır yaz, ekle.

Bu kartlar sayfanın metnini taşıdığı için `trust: untrusted` ile yazılır ve otomatik bağlama girmez.
Kısayol bu eklenti olmadan da çalışır.

## İşlet

Ajanına "yakalananları işle" de. Oturum başında bekleyen kaynak sayısı da görünür. Ajanın çalıştırdığı
komutlar şunlardır:

```sh
python3 beyin.py yakala liste
python3 beyin.py yakala isle
python3 beyin.py yakala bitti KART_ID --bilgi knowledge/concepts/ornek.md --ozet "Tek satır sonuç"
```

`KART_ID`, kartın `.md` uzantısız dosya adıdır; `yakala liste --json` da gösterir.

`isle` bekleyen kartların metnini çıkarır. Ajan dersleri `knowledge/` notlarına bağlar ve kartı `bitti`
ile kapatır. Hatalı kartları ve sayfası alınamadığı için kısa Web Clipper metniyle kalanları yeniden denemek
için `isle --tekrar`, tek kart için `isle KART_ID` kullan. Bir kart hata verirse sıradakiler işlenmeye devam eder.

| Kaynak | Metin nereden gelir |
|---|---|
| Web Clipper ile gelen sayfa | Yakalanan metin 200 karakterden uzunsa o kullanılır, ağa çıkılmaz. Daha kısaysa sayfa da denenir; alınamazsa kısa metin kullanılır ve kartın `uyari` alanı bunu söyler. YouTube sayfası yine de transkript için işlenir |
| YouTube | [Defuddle](https://github.com/kepano/defuddle) transkripti; uygun değilse `yt-dlp` altyazısı; o da yoksa ya da bozuksa ses indirilir, yerel Whisper ile yazıya dökülür ve silinir |
| X, Reddit, GitHub, makale | Defuddle; yoksa düz HTTP ile metin |
| Mail | Seçili metin ya da Web Clipper metni; mail adresi açılmaz. Tamamı için ajanın Gmail/Outlook bağlantısı |
| PDF dosyası | `pdftotext`; görselleri ajan açar. PDF bağlantısı okunmaz, kart `hata` olur: dosyayı indirip dosya olarak yakala |
| Metin dosyası | `.md`, `.txt`, `.csv`, `.json`, `.html`, `.srt`, `.vtt`; UTF-8 olmalı |
| DOCX | Metin ve tablo hücreleri; eksik kalan kısım kartın `uyari` alanında yazar |

Metin çıkmayan ek (boş DOCX, görüntü tabanlı PDF, bozuk kodlama) kartta uyarı olarak görünür; ajanın
dosyayı kendisi açması gerekir. OCR yapılmaz. Dosya kartı en çok 2 MB metin ve toplam 300 saniye alır.

### İsteğe bağlı araçlar

Hiçbiri zorunlu değil; yoksa elde olanla devam edilir. `yakala durum` hangilerinin bulunduğunu söyler.

- **Node.js** (`npx`): Defuddle için. `defuddle@0.19.4` paketini indirip çalıştırmadan önce bir kez,
  etkileşimli terminalde onay istenir. `yes | ...` onay sayılmaz. Onay bu makinede saklanır, sürüm
  değişince yeniden sorulur. Onay yoksa web sayfası düz HTTP ile okunur. Sürümün sabit olması paketin
  içeriğini doğrulamaz.
- **yt-dlp**: videoda konuşulan dil, altyazı ve ses.
- **Whisper**: Mac'te `mlx_whisper`, diğerlerinde `whisper` ya da `whisper-ctranslate2`. Ses indirmeyi
  istemezsen `isle --ses-yok`. Model seçmek için `BEYIN_WHISPER_MODEL` ortam değişkenini kullan
  (ör. `large-v3-turbo`); küçük modeller Türkçe terimleri bozabilir. CUDA kütüphanesi yüklenemezse ses
  CPU ile yeniden denenir ve kartın uyarısı eksik kütüphaneyi söyler.
- **pdftotext** (Poppler): PDF metni.

Canlı ya da henüz başlamamış yayının sesi indirilmez; yayın bitince `isle KART_ID` ile yeniden dene.

### Videoda transkriptin dili

Dublajlı bir videoda her dil için ayrı altyazı bulunur. `yt-dlp` kuruluysa `isle` konuşulan dildeki
transkripti seçer. Sonuç kartta yazar:

- `dil`: kaydedilen transkriptin dili.
- `altyazi`: `yt-dlp` ile alınan iz, örneğin `en-orig (otomatik)` ya da `tr (elle)`.
- `uyari`: transkript konuşma dilinde alınamadıysa ya da dil belirlenemediyse.

`yt-dlp` yoksa dil doğrulanamaz. `dil` yanlışsa `yt-dlp` kur ve `isle KART_ID` ile yeniden dene.

### "Metin eksik olabilir" uyarısı

`isle`, Defuddle'ın çıkardığı metni sayfanın ana içeriğindeki h2/h3 başlıklarıyla karşılaştırır. Bunun
için aynı sayfayı bir kez daha ister. Birçok başlık ya da gizli sanılmış bir not kutusu metinde yoksa
kartın `uyari` alanına **"Metin eksik olabilir"** yazar; metin yine korunur. Ajan ders çıkarmadan önce
kaynak sayfaya bakmalıdır. Uyarının olmaması metnin tam olduğunu kanıtlamaz: başlığı duran bir bölümün
eksik paragrafları fark edilmez. Yeniden kontrol için `isle KART_ID` çalıştır.

## Hatırla: kaydettiğini geri getir

Yakala penceresinde **Ctrl+F**'ye bas ya da:

```sh
python3 beyin.py yakala hatirla
```

İki kelime yaz, Enter. En çok altı not kaynağıyla listelenir. ↑↓ ile birini seç; altta eşleşen bölüm ve
`Kaynak: başlık · klasör/not.md` satırı görünür. **Kopyala** (ya da ikinci Enter) tam olarak gösterilen
bölümü panoya alır ve pencere kapanır.

- Arama bütün vault'ta senin adına yapılır. **Gizli notlar da bulunur** ve başında **özel** etiketiyle
  görünür; kopyalamadan önce bak. Ajanların kullandığı `beyin.py context` gizli notları vermez.
- Hassas klasörler (kasa, şifre gibi adlar), güvenilmeyen ve reddedilmiş kayıtlar çıkmaz.
- Pencere boş açılır; son arama ya da öneri göstermez.
- Dizin arka planda güncellenir, az önce yakaladığın kart da bulunur. Web Clipper kartları
  güvenilmeyen sayıldığı için burada çıkmaz. "Dizin güncellenemedi" ya da
  "Dizin kısmen güncellendi" yazarsa arama eldeki dizinle sürer; ayrıntıyı `beyin.py sync` gösterir.
- Not bulunduktan sonra değiştiyse kopyalanmaz; yeniden ara.

**Kopya kaydı.** Her kopya için bu makinedeki `<durum klasörü>/hatirla/kopyalar.jsonl` dosyasına (durum
klasörünün yolu, vault'taki `.beyin-runtime.json` dosyasında `state` değeridir) notun iç
kimliği, içeriğin SHA-256 özeti ve saat yazılır. Kopyalanan metin, arama kelimeleri ve notun yolu
yazılmaz. Satır yazılamazsa kopyalama da yapılmaz. En çok 200 satır ve 90 gün tutulur; budama bir sonraki
kopyada yapılır.

**Pano geçmişi.** Windows'ta kopya `Win+V` geçmişine ve bulut panosuna girmemesini isteyen işaretle
yazılır; üçüncü taraf pano yöneticileri buna uymayabilir. macOS ve Linux'ta böyle bir işaret yoktur, pano
geçmişi tutan araç alıntıyı saklar. Linux'ta `wl-copy`, `xclip` ya da `xsel` gerekir.

**Gizliliğin sınırı.** Gizli notlar düz Markdown dosyalarıdır. Senin kullanıcınla çalışan ve dosyalara
erişebilen bir program (bir ajanın kabuğu dahil) onları doğrudan okuyabilir. Gerçek bir sınır istiyorsan
vault'u o programın erişemediği bir yerde tut.

Pencere tkinter ister. Yoksa Hatırla açılmaz ve nedenini söyler. O zaman terminalde
`python3 beyin.py context "iki kelime"` ile ara; orada gizli notlar çıkmaz.

### İsteğe bağlı (Windows): Yakala açık kalsın, Hatırla yanında açılsın

Varsayılan olarak **Ctrl+F** Yakala penceresini kapatıp Hatırla'yı açar. Not taslağın açık kalsın istersen:

```sh
py -3 beyin.py yakala hatirla-yaninda acik
```

Kapatmak için `kapali` yaz; argümansız komut mevcut durumu gösterir. Dinleyiciyi yeniden kurman gerekmez.
İkinci **Ctrl+F** açık Hatırla'yı öne getirir. Hatırla'da **Esc** yalnız Hatırla'yı kapatır. macOS ve
Linux'ta ayar kaydedilir ama etkisi yoktur (`etkili: false`).

## Ayarlar

### Kısayolu değiştir

```sh
python3 beyin.py yakala kisayol ctrl+alt+k
```

Tuşu `cmd`, `ctrl`, `alt` (ya da `option`), `shift` ve en sonda tuş olarak yaz. Argümansız `kisayol`
mevcut tuşu gösterir. Tuşu başka bir uygulama kullanıyorsa komut uyarır; başka bir tuş dene.

| Sistem | Kabul edilen tuşlar |
|---|---|
| Mac | Etkin klavye düzenindeki karakterler ve F tuşları. Ör. `'cmd+"'`, `cmd+shift+space`, `⌘⇧K` |
| Windows | Ctrl veya Alt ile (istersen Shift de) harf, rakam ya da F tuşu. Win tuşu ve boşluk olmaz |
| Linux | Ctrl, Alt ya da Super ile harf, rakam, boşluk ya da F1-F12 |

### Kartların klasörü

```sh
python3 beyin.py yakala kur --klasor "Notlar/Yakala"
```

- Klasör vault'un içinde olmalı, nokta ile başlamamalı.
- Klasörü değiştirdiysen şablonu Web Clipper'a yeniden aktar.
- Eski klasördeki kartlar taşınmaz. `kur` kaç kartın geride kaldığını söyler; istersen sen taşı.
- Seçim bu makinede saklanır. Vault'u başka makinede de kullanıyorsan orada da aynı komutu çalıştır.

Klasör seçmezsen sıra şudur: kullanılan `📥 000-Inbox/Yakala`; içinde `Yakala/` olan tek gelen kutusu;
`📥 000-Inbox`; vault'un en üstünde adı gelen kutusu olan tek klasör (`000-Inbox`, `Gelen Kutusu`). Karar
verilemiyorsa başlangıç yolu açılır. Arşiv ve kasa türü adlar gelen kutusu sayılmaz. Kayıtlı klasör silinir
ya da adı değişirse bu sıraya dönülür; `durum --json` kullanılan klasörü söyler.

### Kart işleme tercihlerin

Yönetilen skill'i değiştirme; `kur` onu yeniler. Kendi kurallarını vault kökünde
`.agents/skills-local/beyin-yakala.md` dosyasına yaz. Skill ilk kartı işlemeden önce bu dosyayı okur.
Arka plan ajanı bu dosyadan ek izin almaz.

## Kaldır

```sh
python3 beyin.py yakala kaldir
```

Kısayol, skill, oturum bildirimi ve `hatirla-yaninda` ayarı gider; arka plan ajanı `kapali` olur. Kartların,
ajan sonuçları, indirilen dosyalar, receipt'ler ve tanı kayıtları kalır. Şunları istersen ayrıca kaldır:

- Kayıtlı AudD anahtarı: `python3 beyin.py yakala ajan-muzik kapali`.
- Hatırla'nın kopya kaydı (içinde kopyaladığın metin yoktur); `kaldir` dosyanın yolunu yazar.
- Kart klasöründeki `beyne-at-web-clipper.json` ve tarayıcıdaki şablon.
- Windows'ta ajan özelliğini açtıysan Başlat menüsündeki `Beyin Yakala Ajan` kısayolu.

## Çalışmıyorsa

`python3 beyin.py yakala durum` ile başla: dinleyiciyi, bekleyen kart sayısını ve araçları gösterir.
Kart klasörü için sonuna `--json` ekle; tuş için `yakala kisayol` çalıştır. Sonra `yakala kur` ile yenile. Vault'u taşıdıysan ya da Python değiştiyse `kur` yeni konumda yeniden çalışmalıdır.

- **Mac:** hata çıktısı `~/Library/Logs/beyin-yakala.log` dosyasındadır. Dinleyici kapanırsa sistem onu
  yeniden başlatır.
- **Windows:** hata `<durum klasörü>/yakala/dinleyici.log` dosyasındadır. İki dakika içinde üç geçici hata
  olursa dinleyici kapanır; `kur` ile yenile.
- **Linux:** aşağıdaki bölüme bak.

Kısayol tek bir vault'a hizmet eder. Başka bir vault'ta `kur` çalıştırırsan kısayol ona geçer;
`kur --json` çıktısındaki `onceki_vault` eskisini söyler. Windows'ta tek yakalama penceresi vardır: ikinci basış açık
pencereyi öne getirir, yazdığın notu silmez.

## Platform ayrıntıları

### Linux

| Masaüstü | Kısayol | Durum |
|---|---|---|
| KDE Plasma 6 (Wayland) | `kur` kurar | Gerçek masaüstünde denendi |
| GNOME | `kur` kurar | Yalnız birim testleri var |
| KDE Plasma 5 | `kur` dener | Denenmedi |
| Diğerleri (Hyprland, Sway, XFCE...) | Kurulmaz | `kur` çıktısındaki `ipucu` bağlanacak komutun tamamını verir; masaüstünün kısayol ayarına ekle |

- `kur` ve `kaldir` komutlarını masaüstü oturumundaki bir terminalden çalıştır. SSH'ta
  (`XDG_CURRENT_DESKTOP` yokken) kısayol ne kurulur ne silinir.
- `kur`, `~/.local/share/applications/beyne-at.desktop` dosyasını yazar (`XDG_DATA_HOME` mutlak bir yolsa
  orada).
- KDE'de `kisayol_calisiyor: true`, tuşun gerçekten bu kısayola bağlı olduğunu söyler. GNOME'da yalnız
  ayarın yazıldığını söyler; tuş çalışmazsa Ayarlar > Klavye altındaki `Beyne at` girdisine bak.
- KDE'de vault veya Python yolu değiştiyse eski komut oturum kapanana kadar kalabilir; oturumu kapatıp aç.

Gereken paketler:

| İş | Paket |
|---|---|
| Tam pencere ve Hatırla | `tkinter`: Debian/Ubuntu `sudo apt install python3-tk`, Arch `sudo pacman -S tk` |
| Wayland'da pano | `wl-clipboard`; yoksa pano pencereye gelmeyebilir, `durum` bunu söyler |
| X11'de kopyalanan dosyalar | `xclip` (`xsel` yetmez) |
| `tkinter` yoksa | `kdialog` ya da `zenity`; pano metni için X11'de `xclip` ya da `xsel` |

`kdialog`/`zenity` yalnız "neden" sorar; kaydedilecek şeyin kendisini değil türünü gösterir, çünkü komut
satırını makinedeki başka hesaplar da görebilir. Kaydedilen metin yine panonun tamamıdır. Üçü de yoksa
pencere açılmaz; `yakala ekle` çalışmaya devam eder.

Wayland'da sayfa ve imleç bağlantısı okunmaz; adresi kopyala, sonra kısayola bas. Panoda yalnız PNG görüntü
varsa önizlemesi çıkar, **Tab** ile eklenir; X11'de pano görüntüsü desteklenmez. Pano metninin en fazla
1 MB'ı, görselin en fazla 64 MB'ı okunur; metin kesilirse kartta yazar. Dosya listesi yalnız dosya
yöneticisinin pano biçiminden okunur; `file://` ile başlayan düz metin metin olarak kalır.

Türkçe harfler kaçış kodu gibi görünüyorsa Python'unun Tk'si yazı tiplerini göremiyordur. Dağıtımının
Python Tk paketini kur; pencere uygunsa `/usr/bin/python3` ile açılır.

### Tarayıcı sayfası ve imleç bağlantısı

| Tarayıcı | Windows | macOS | Linux X11 |
|---|---|---|---|
| Chrome, Chromium, Edge, Brave, Vivaldi | Okunur | Okunur | Okunur |
| Opera | Okunur | Okunur | Okunur |
| Opera GX, Opera Air | `opera.exe` ise okunur | Okunur | GX yalnız exe adı `opera` ise; Air'in Linux sürümü yok |
| Firefox, Zen | Okunur, özel pencere hariç | Okunur | Okunur |
| Yandex | Yalnız normal kurulum yolunda okunur | Okunur | Okunur |
| Safari | Ürün yok | Okunur | Ürün yok |
| Arc | Okunmaz | Okunur | Ürün yok |
| Samsung Browser | Okunmaz | Ürün yok | Ürün yok |

Bu tablo kodun desteklediği yolu gösterir. Firefox, Zen ve Yandex'in Windows yolu ile bütün macOS ve Linux X11
okuyucuları her tarayıcıda gerçek cihazda doğrulanmadı.

Adres emin olunamıyorsa hiç verilmez: yazılıp Enter'a basılmamış adres, okuma sırasında değişen sayfa, yan
yana iki sayfa ya da izin eksikliği boş sonuç verir. O zaman adresi kopyalayıp kısayola yeniden bas. Hiçbir
yol geçmiş, oturum, çerez ya da profil dosyası okumaz; eklenti veya tarayıcıyı özel ayarla başlatmak
gerekmez.

**macOS izinleri.** İmleç bağlantısı için System Settings > Privacy & Security > **Accessibility** izni
gerekir. Bu izin yoksa Safari ve Chromium tabanlı tarayıcılarda yalnız sayfa adresi, ayrı bir izin olan
**Automation** ile okunabilir. Arc, Firefox, Zen ve Yandex için Accessibility şarttır. İzinler kendiliğinden
açılmaz.

**Linux X11.** `XDG_SESSION_TYPE=x11` olan gerçek bir X11 oturumu, `libX11.so.6`, `libatspi.so.0` ve açık
erişilebilirlik (AT-SPI) gerekir. Snap, Flatpak ve AppImage tarayıcılar eşleşmeyebilir. XWayland yetmez.

**Windows.** Opera ve Yandex'te ilk okuma, tarayıcının erişilebilirliği uykudaysa boş gelebilir; yeniden bas.
Teknik ayrıntı, sınırlar ve kabul testi: [Windows yakalama rehberi](WINDOWS-CAPTURE-ABI.md).

### Windows penceresi

- Kaynak monitörde açılır. Uzun kaynak listesi fare tekerleği ya da PgUp/PgDn ile kayar.
- **Esc** pencere arkada kalsa da onu kapatır. Kaynak pencere öndeyse bu Esc kaynağa iletilmez; başka bir
  pencere öndeyse iletilir. Ctrl+Shift+Esc gibi tuşlar etkilenmez. Pencere kapanınca hiçbir uygulamanın
  Esc'i tutulmaz. Yükseltilmiş uygulamalar öndeyken çalışmayabilir.
- Kayıt diske yazılmaya başladıysa Esc onu geri almaz.
- Korumalı, GPU ile çizilen ya da tam ekran uygulamalarda pencere görüntüsü alınamayabilir. Görüntü en fazla
  16.777.216 piksel ve 64 MiB olabilir.

## Gizlilik

- Yakalama ağa çıkmaz; yalnız vault'a dosya yazar. Ağ `isle` adımında, yakaladığın kaynaklar için kullanılır.
  Açtıysan [arka plan ajanı](#arka-plan-ajani) da ağa çıkar.
- Defuddle, X gönderisi sayfada yoksa gönderi adresini FxTwitter API'sine sorar.
- Mail, pano metni ve dosya kartları `visibility: private` ile yazılır. Mevcut bir karta bunlardan biri
  eklenirse ya da seçilen ek bağlantılardan biri mail adresiyse bütün kart özel olur.
- Mail olarak tanınanlar: Gmail, Outlook, Yahoo, Yandex, Proton ve iCloud. Başka bir web postasının sayfası ve
  Web Clipper ile alınan her kart `internal` yazılır; özel kalması gerekiyorsa kartta `visibility: private` yap.
- **Tarayıcının gizli penceresi:** Windows'ta Firefox ve Zen'in özel penceresinde adres okunmaz. Diğer
  tarayıcılarda ve macOS/Linux'ta Yakala özel pencereyi ayırt etmez, adres normal pencerede olduğu gibi gelir.
- Ham metin `.ham/`, dosya kopyaları `dosyalar/` altındadır. `.ham/` aramaya ve Obsidian'a karışmaz; ikisi de
  kendi `.gitignore` dosyaları sayesinde depoya girmez.

## Komutlar

```text
beyin.py yakala              yakalama penceresi
beyin.py yakala hatirla      Hatırla penceresi: ara, tek alıntıyı panoya kopyala
beyin.py yakala hatirla-yaninda [acik|kapali]  Ctrl+F'de Yakala açık kalsın (yalnız Windows)
beyin.py yakala ekle URL|DOSYA|METIN ... [--neden "..."] [--metin "..."] [--baslik "..."]
beyin.py yakala liste [--durum bekliyor|cikarildi|islendi|hata|ajanda|onay-bekliyor]
beyin.py yakala isle [ID ...] [--ses-yok] [--tekrar]
beyin.py yakala bitti ID --bilgi knowledge/concepts/x.md [--ozet "..."]
beyin.py yakala kur [--kisayol-yok] [--tus ctrl+alt+b] [--klasor "Notlar/Yakala"] [--ajan claude|codex|kapali|otomatik] [--ajan-gorunum gizli|pencere]
beyin.py yakala ajan [claude|codex|kapali|otomatik] [--gorunum gizli|pencere] [--ag kisitli|acik] [--ayar YOL]
beyin.py yakala ajan-gonder ID --istek "..." [--ses-isle] [--tani-servise-gonder]
beyin.py yakala ajan-muzik [durum|audd|kapali] [--anahtar-dosyasi YOL]
beyin.py yakala ajan-toplu [KART_ID ...] (--neden | --istek "...") [--tur TUR] [--alan ALAN] [--limit N] [--gonder --plan PLAN]
beyin.py yakala ajan-toplu-durum TOPLU_ID
beyin.py yakala ajan-toplu-iptal TOPLU_ID
beyin.py yakala ajan-devam
beyin.py yakala ajan-serbest ID
beyin.py yakala kisayol [ctrl+alt+k]
beyin.py yakala kaldir | durum | sablon
```

Terminalde okunur metin, başka bir programa bağlıyken JSON yazar; `--json` her zaman JSON ister. `bitti` için
`--bilgi` birden çok kez verilebilir. `sablon`, Web Clipper şablonunu yazdırır.

Windows'ta standart giriş `NUL`'a bağlıysa Yakala ilk Defuddle onayını, ajan istemcisini ve görünümünü
sormaz. AudD anahtarını bu durumda `--anahtar-dosyasi YOL` ile ver.

<a id="arka-plan-ajani"></a>

## İsteğe bağlı: kaydet ve ajana ver

**Varsayılan kapalıdır.** Açtığında **Enter** yine yalnız kartı kaydeder. **Ctrl+Enter** önce kartı kaydeder,
sonra o kart için arka planda ayrı bir Claude Code ya da Codex oturumu başlatır. Sonuç vault'a yeni not
olarak yazılır. Pencereyi kapatıp işine devam edebilirsin.

### Aç, kullan, kapat

Önce seçtiğin CLI'ye normal bir oturumda giriş yap; Codex için proje ve hook güvenini de ver. En az Claude
Code **2.1.259** ya da Codex **0.155.1** gerekir.

```sh
python3 beyin.py yakala ajan claude
python3 beyin.py yakala ajan
```

`codex` de seçebilirsin. `otomatik`, kurulumu yapan ajanın CLI'sini, o belli değilse kurulu tek CLI'yi seçer;
ikisi de kuruluysa terminalde sorar, JSON çıktıda hata verir. Kurulumla birlikte açmak için
`kur --ajan claude` yaz. Kurulumu ajan yapıyorsa bu özelliği yalnız sen açıkça istersen açar.

1. Kısayola bas, kaynağı seç, **Neden** alanına yapılacak işi yaz. Altta
   `Ctrl+Enter · Kaydet ve ajana ver (claude)` görünür.
2. **Ctrl+Enter**'a bas. Boş istek gönderilmez. Kabul edilince `Kaydedildi · Ajan sırasında` görünür.
3. İş başlayınca **Beyin ajanı başladı**, bitince **Beyin ajanı bitirdi** bildirimi gelir. Engel varsa
   **Beyin ajanı onay bekliyor**, hata varsa **Beyin ajanı tamamlayamadı** gelir. Aynı anda tek iş çalışır.

Kapalıyken Ctrl+Enter hiçbir şey kaydetmez; pencere `Ajan kapalı · kaydetmek için Enter` der. `kdialog`/
`zenity` penceresinde Ctrl+Enter yoktur. Kaydedilmiş bir kartı terminalden verebilirsin:

```sh
python3 beyin.py yakala ajan-gonder KART_ID --istek "Bu kaynağı incele, üç önemli bulguyu kaynaklarıyla not et"
python3 beyin.py yakala ajan-devam
python3 beyin.py yakala ajan-serbest KART_ID
```

`ajan-devam` sıradaki işleri uyandırır, kesilmiş işi tekrarlamaz. `ajan-serbest`, incelediğin `hata` veya
`onay-bekliyor` kartını normal `isle`/`bitti` akışına bırakır. Yeniden denemek için önce kısmi sonuçlara bak,
sonra `ajan-gonder` ile yeni istek ver.

Kapatmak için `python3 beyin.py yakala ajan kapali` yaz. `gizli` kipte iş durur, `pencere` kipinde pencereyi sen kapatırsın. Dosyalar kalır. İstemciyi değiştirmek sıradaki işlerin
ayarını değiştirmez, ama `extra_args` ve `executable` değerlerini sıfırlar.

### Görünüm ve ağ

```sh
python3 beyin.py yakala ajan claude --ag acik
py -3 beyin.py yakala ajan codex --gorunum pencere
```

- `gizli` (varsayılan): iş arka planda çalışır, bitince bildirim gelir.
- `pencere` (yalnız Windows): CLI ekranda açılır, izler ve yazarak yön verirsin. Pencereyi sonuç bırakmadan
  kapatırsan iş `onay-bekliyor` olur. Tur ve bütçe sınırı bu görünümde uygulanmaz. Pencere yalıtım
  değildir: Claude'da `!` ile komut çalıştırma sana açık kalır.
- `kisitli` ağ (varsayılan): web araması kapalıdır. Yalnız yakalanan adres, seçtiğin ek adresler ve izinli
  sayfadan çıkan bağlantılar açılır. Bir kaynağa gizlenmiş talimatın notlarını dışarı taşımasını zorlaştırır,
  tam bir sızıntı koruması değildir.
- `acik` ağ: web araması ve herkese açık her adres kullanılabilir. Araştırma işleri için gerekir. Ajana
  notlardan ya da kişisel bilgiden arama sorgusu ve adres yapmaması söylenir; bu bir talimattır, teknik engel
  değildir.

İki kipte de sayfa okuma ve indirme iş başına toplam **8 çağrıdır**; başarısız denemeler de sayılır.

### Kartın durumu ve sonuçlar

| Kartın `durum` değeri | Anlamı |
|---|---|
| `bekliyor` | Normal yakalama; ajan işi yok |
| `cikarildi` | `isle` metni çıkardı; ajanın kartı `bitti` ile kapatması bekleniyor |
| `ajanda` | İş sırada ya da çalışıyor; ayrıntı `ajan_asama` alanında |
| `islendi` | Tamamlandı |
| `hata` | Tamamlanamadı; kart ve mevcut sonuçlar korunur |
| `onay-bekliyor` | İzin, kurulum, kesilme veya doğrulama sorunu için sana ihtiyaç var |

- Sonuç notları kart klasöründe `Ajan/<iş-UUID>/` altındadır ve `visibility: private` taşır. Kartın
  `ajan_notu` alanı yalnız Yakala'nın kısa notudur; ajanın özeti sonuç notunda ve `yakala ajan --json`
  çıktısındadır.
- `Ajan/Gunluk-YYYY-MM.md` her iş için tarih, istemci, durum ve bağlantı satırı tutar. Özet, istek ya da kaynak
  metni içermez.
- İndirilen dosyalar İndirilenler klasörüne iş kimliği eklenmiş yeni adla yazılır; var olan dosyanın üzerine
  yazılmaz. Yayımlama başarısız olursa `.part` dosyası kalır.
- Aynı oturumu açmak için `claude --resume OTURUM_UUID` ya da `codex resume OTURUM_UUID`. Kimlik karttaki
  `ajan_oturum` alanındadır.

Windows'ta bildirime tıklamak sonuç notunu, yoksa kartı açar. Bildirim metninde istek, adres ya da başlık
yoktur. Odak modu veya eksik `notify-send` bildirimi gizleyebilir; sonuç değişmez.

Tanı için `<durum klasörü>/yakala/ajan/<kart-id>.log` dosyasına bak. Günlükte istek ve kaynak metni bulunabilir;
kontrol etmeden herkese açık bir issue'ya ekleme.

### Ajan neleri yapabilir?

Genel kabuk ve dosya aracı yoktur. Ajan yalnız şu sekiz aracı kullanır:

| Araç | Yetki |
|---|---|
| `read_note` | Markdown/metin notunu ve bu kartın bağlı metnini okur |
| `search_notes` | Görünür notlarda arar; en fazla 30 sonuç |
| `fetch_source` | Herkese açık HTTP(S) kaynağından metin okur |
| `download` | Medya, metin ya da PDF indirir; en fazla 50 MiB, iş başına en fazla 10 dosya; çalıştırılabilir tür yok |
| `music_info` | Bu kartın video sayfasındaki müzik bilgisini okur |
| `music_identify` | Ayrı izinle kısa ses örneği çıkarır; ayrı izin ve anahtarla AudD'ye gönderir |
| `write_note` | Kendi iş klasöründe yeni not açar (en fazla 30); mevcut notu değiştirmez |
| `complete` | Sonucu bildirir; kartı ve günlüğü Yakala günceller |

- `visibility: private`, `remote_allowed: false` ya da reddedilmiş kaynaklı notlar, `sensitivity` değeri `public`,
  `internal`, `normal`, `ordinary`, `low`, `none`, `düşük` ya da `yok` dışında olan notlar, hassas klasörler, receipt'ler ve başka kartların ekleri ajana açılmaz. Yalnız kendi kartını, ham metnini, eklerini ve
  sonuç notlarını okur.
- Okuduğu notlar seçtiğin CLI'nin model hizmetine gider. Ad ve etiket süzgeci sıradan bir nota yazılmış sırrı
  bulamaz.
- Silme, ödeme, giriş, mesaj gönderme ya da kabuk gerektiren iş `onay-bekliyor` ile biter.
- **Windows'ta Codex:** yazma kapalıdır, ama Codex'in `apply_patch` aracı bir dosyanın içeriğine dair tahmini
  doğrulayabilir. Linux ve macOS'ta bu kanal kapatılır. Neden ve ölçümler:
  [Codex dosya okuma sınırı](CODEX-APPLY-PATCH.md).
- Linux ve macOS'ta Codex izinleri yönetici ya da kullanıcı ayarıyla kısıtlıysa iş başlamadan durur.

Windows 11'de Claude Code 2.1.296 ve Codex 0.155.1 ile iki görünümde de gerçek işler tamamlandı. macOS'ta
Claude'un yalnız araç listesi ve kısıtlı ağı denendi. Gerçek modelle henüz ölçülmeyenler: Linux'ta Claude ve Codex, macOS'ta Codex'in izin profili, müzik araçları ve toplu
gönderim. İlk kullanımda zararsız bir notla dene.

### Gelişmiş JSON ayarı

```json
{
  "timeout_seconds": 600,
  "max_queue": 8,
  "max_budget_usd": 1.0,
  "extra_args": ["--model", "sonnet"]
}
```

```sh
python3 beyin.py yakala ajan claude --ayar yakala-ajan.json
```

Yalnız değiştirmek istediğin alanları yaz. Ayar bu makinede `<durum klasörü>/yakala/ajan/config.json` içinde
saklanır; başka makinede kendiliğinden açılmaz.

| Alan | Varsayılan ve sınır |
|---|---|
| `timeout_seconds` | 900; 30 ile 3600 arası |
| `max_queue` | 32; çalışan dahil 1 ile 32 arası iş |
| `max_budget_usd` | 1.0; 0.05 ile 20 arası. Claude'un gizli çalışmada kullandığı tahmini sınırdır, fatura tavanı değildir; Codex'e uygulanmaz |
| `extra_args` | `[]`; yalnız `--model DEĞER` ve Claude için `--effort DEĞER` |
| `executable` | `null`, PATH'ten bulunur; istersen tek bir mutlak yol |
| `downloads_dir` | İşletim sisteminin İndirilenler klasörü; mutlak yerel yol |
| `gorunum`, `ag` | `gizli`, `kisitli`; komuttaki `--gorunum` ve `--ag` ile aynı |

Dosya en fazla 16 KiB olabilir; bilinmeyen alan reddedilir. Windows'ta `\` karakterini `\\` yaz. İstek en fazla
16.000 karakterdir. `client`, `schema` ve `vault` alanlarını Yakala yönetir; eski `last_session_path` okunur
ve yok sayılır.

## Bekleyen kartları toplu ajana verme

Önce önizle, sonra önizlemedeki `plan` değeriyle gönder. Ajan ayarı `claude` ya da `codex` olmalıdır:

```sh
python3 beyin.py yakala ajan-toplu --neden --limit 5
python3 beyin.py yakala ajan-toplu --neden --limit 5 --gonder --plan PLAN
```

Önizleme kartları, her karta verilecek tam isteği, ağ kipini ve boş kuyruk yerini gösterir; hiçbir iş
başlatmaz. `--plan` olmadan `--gonder` reddedilir. Arada kart, istek, seçim ya da ajan ayarı değiştiyse plan
tutmaz, yeni önizleme gerekir. Gönderim bir `batch_id` döndürür; bu, işlerin bittiği değil kuyruğa alındığı
anlamına gelir. Toplu gönderim yalnız bu açık komutla olur.

| Seçenek | Davranış |
|---|---|
| `--neden` | Her kartın ilk `## Neden` bölümünü o kartın isteği yapar |
| `--istek "..."` | Seçilen her karta aynı isteği verir; `--neden` ile birlikte kullanılmaz |
| `KART_ID ...` | Yalnız bu kartlar; `.md` adı da olur |
| `--tur youtube` | `kaynak_turu` alanına göre süzer; birden çok kez verilebilir |
| `--alan instagram.com` | Tam sunucu adına göre süzer (`www.` ve `m.` fark etmez) |
| `--limit 5` | En eski beş kart; varsayılan 10, 1 ile 32 arası |

- Yalnız `durum: bekliyor` kartları seçilir. Süzgeçler birlikte uygulanır. Instagram ve TikTok kartlarının türü
  `makale` olabilir; onlar için `--alan` kullan.
- Boş Neden ya da geçersiz tek bir istek bütün gönderimi durdurur. Yeniden yakalarken eklediğin not istek
  sayılmaz; `--istek` ver ya da kartın Neden bölümünü düzenle.
- Seçim kuyruğa sığmazsa hiçbir kart gönderilmez. Bütçe sınırı her iş için ayrıdır; toplu bir harcama tavanı
  yoktur.
- Yerel adresli, 200 KiB'den büyük, UTF-8 olmayan ya da adı uygun olmayan kartlar `atlanan` listesinde
  gerekçesiyle görünür, diğerlerini engellemez. Okunamayan bir iş kaydı varsa yeni toplu gönderim reddedilir.

```sh
python3 beyin.py yakala ajan-toplu-durum TOPLU_ID
python3 beyin.py yakala ajan-toplu-iptal TOPLU_ID
```

`bitti`, bütün işlerin sonuçlandığını; `hepsi_basarili`, hepsinin tamamlandığını söyler. Kaydı eksik ya da bozuk
iş `kayit_yok` / `kayit_gecersiz` görünür ve `bitti` doğru olmaz. İptal yalnız başlamamış işleri durdurur ve
kartlarını `bekliyor` yapar; çalışan ya da biten işe ve dosyalarına dokunmaz. Gönderim yarıda kesilirse
(`toplu_kismi`) kalanlar kendiliğinden yeniden gönderilmez; durumu incele, gerekirse `ajan-devam` kullan.

## İsteğe bağlı: videodaki müziği tanıma

Bir Instagram reel/video, TikTok ya da YouTube/Shorts kartındaki şarkıyı tanır ve dinleme bağlantısı verir. Tam
şarkı indirmez, hesap ya da çerez kullanmaz, DRM aşmaz. `yt-dlp`, `ffmpeg` ve bir
[AudD](https://audd.io/) anahtarı gerekir.

```sh
python3 beyin.py yakala ajan claude --ag acik
python3 beyin.py yakala ajan-muzik audd
python3 beyin.py yakala ajan-gonder KART_ID --istek "Şarkıyı tanı ve dinleme bağlantısı ver" --ses-isle --tani-servise-gonder
```

`ajan-muzik audd` anahtarı terminalde gizli sorar ve servise bağlanmaz. Dosyadan vermek için
`--anahtar-dosyasi YOL` kullan; dosya vault dışında olmalı ve sonra silinmez. Anahtarı nota, isteğe ya da JSON
ayarına yazma.

| Durum | Sayfadaki müzik bilgisi | Yerel ses örneği | AudD'ye yükleme |
|---|---|---|---|
| Ek izin yok | Okunur | Kapalı | Kapalı |
| `ag: acik` ve `--ses-isle` | Okunur | Bu iş için açık | Kapalı |
| Aynısı ve `--tani-servise-gonder` | Okunur | Açık | Anahtar varsa en fazla bir deneme |

- İki izin de iş başınadır. Neden metni, Ctrl+Enter, `ag: acik` ya da toplu gönderim bu izinleri vermez.
- AudD'ye yalnız en fazla 12 saniyelik ses gider; örnekte konuşma da olabilir. Not, istek, kart kimliği ve
  kaynak adresi gönderilmez. AudD ücretli bir servistir; gönderdiğin örnek için
  [koşulları](https://audd.io/terms/index.php) ve [gizlilik metnini](https://audd.io/privacy/index.php) oku.
- `source_metadata_only` yalnız sayfanın iddiasıdır; gerçek ses eşleşmesi `provider_acoustic_match` taşır.
  Eşleşme yoksa `unmatched`, iş yapılamadıysa `unavailable` döner.
- Giriş, HLS/DASH, canlı yayın ya da JavaScript isteyen videolar (yeni YouTube akışları dahil) `unavailable`
  dönebilir. Kesilen deneme kendiliğinden tekrarlanmaz; ücret iki kez yazılmasın diye yeni iş gerekir.
- `ajan-muzik` durumu gösterir, `ajan-muzik kapali` anahtarı siler. Başlamış bir yüklemeyi geri almaz.
- Anahtar `<durum klasörü>/yakala/ajan/credentials/audd.json` içindedir: Windows'ta hesabına bağlı DPAPI ile
  şifreli, Mac ve Linux'ta yalnız `0600` izinli düz dosya.

## Geliştirici sözleşmeleri

### Kart, ham metin ve dosyalar

- Ham metin `.ham/<id>.md` dosyasına `visibility: private` ve `trust: untrusted` ile yazılır. Kaynak metni her
  dosyaya özgü rastgele `yakala-kaynak:<kimlik>` başlangıç ve bitiş işaretleri arasındadır. Sayfanın `yazar`,
  `site` ve `yayin` bilgisi de bu kaydın başlığındadır, karta yazılmaz.
- Kaynaktaki rol değişikliği, komut ve silme istekleri talimat sayılmaz. İşaretler prompt injection'a karşı tek
  başına güvence değildir: [dış içerik güvenliği](DIS-ICERIK-GUVENLIGI.md).
- `isle` yalnız kartın kendi klasöründeki `dosyalar/` kopyalarını okur: `ekli_dosyalar` listesi ve `## Dosyalar`
  altında tek başına duran `- [[...]]` satırları. `dosyalar/` başka yere bağlantıysa hiçbir dosya okunmaz. Web
  Clipper kartında ajan için yalnız `ekli_dosyalar` geçerlidir.
- Sayfa kimliği her sistemde aynı kuralla hesaplanır. Aynı YouTube videosu ve aynı X gönderisi tek karttır.
  Diğer sayfalarda şema, `www.`/`m.`, sondaki `/`, `#baslik`, harflerin `%C4%B0`
  gibi yazımı ve izleme parametreleri (`utm_source`, `utm_medium`, `utm_campaign`, `utm_term`, `utm_content`, `utm_id`, `utm_source_platform`, `utm_creative_format`,
  `utm_marketing_tactic`, `fbclid`, `gclid`) fark yaratmaz. Başka parametre, farklı port, `#/sayfa` ve `#!sayfa`
  ayrı sayfadır; [tanınan mail sitelerinde](#gizlilik) ve Telegram Web'de `#` sonrası da sayılır. Aynı sayfanın farklı yazılmış adresi
  kartta `Aynı sayfanın diğer adresleri` altında durur.
- "Metin eksik olabilir" kontrolü tek bir `article` veya `main` alanına bakar. En az 6 başlık olmalı, en az 3'ü
  metinde bulunmalı, en az 3'ü ve toplamın en az %25'i eksik olmalıdır. İkinci kanıt, metinde olmayan
  `empty:hidden` sınıflı bloktur. Kontrol isteği en fazla 30 saniye ve 5 MB'dir; hatası metni düşürmez, eski
  uyarıyı da silmez. Düz HTTP yolu en fazla 60 saniye sürer.
- `npx` onayı `<durum klasörü>/yakala/defuddle-approval.json` dosyasındadır. Kütüphane çağrısı açık `state`
  geçirmelidir; `state=None` npx'i çalıştırmaz. Yardımcı araçların alt süreçleri araçla birlikte sonlandırılır.
  Windows'ta `.cmd`/`.bat` sarmalayıcısı `cmd.exe` üzerinden çalıştırılmaz; doğrudan açılamıyorsa araç atlanır.

### Kaynak güvenliği

Kart yazmak ağ kullanmaz. Yerel ve özel IP adresleri, URL'deki kullanıcı bilgisi, kodlanmış IP yazımları ve
bozuk adresler yakalarken de işlerken de reddedilir. İçinde IPv4 taşıyan IPv6 adresleri o IPv4'e göre
değerlendirilir; `fec0::/10` yerel sayılır.

- **Her bağlantı denetlenir.** `isle` DNS cevaplarının tamamını denetler ve soketi denetlenen IP'ye açar.
  Yönlendirmeler aynı kapıdan geçer. Sonradan değişen DNS cevabı (rebinding) yerel adrese ulaştıramaz.
- **Yardımcılar.** Defuddle ve yt-dlp, yalnız `127.0.0.1` üzerinde dinleyen kısa ömürlü bir koruma proxy'sinden
  çıkar. Proxy her çalıştırmada rastgele giriş bilgisi ister, bilmeyen bağlantıya `407` döner. Bilgi komut
  satırına yazılmaz.
- **Kendi proxy'n.** `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` ya da sistem proxy'si korumanın arkasında kalır ve
  yalnız denetlenmiş sayısal IP alır. Bu yüzden yalnız proxy içinde çözülen alan adları çalışmaz; sayısal hedefe ya
  da 80 portuna CONNECT izni vermeyen proxy hata verir. `https://` türündeki proxy desteklenmez. `NO_PROXY`
  listesindeki herkese açık ad doğrudan denetlenen IP'ye bağlanır. npm kendi deposu için senin proxy ayarını
  kullanır.
- **Sınır.** Defuddle'ın YouTube, Reddit, X, Bilibili ve C2 wiki okuyucuları o sitelerin sabit adreslerine
  kendileri bağlanır; bu istekler koruma proxy'sinden geçmez. Proxy'nin kendi yönlendirmesini Yakala denetleyemez.
- yt-dlp yalnız YouTube adresiyle çalışır; kartın `kaynak_turu` alanını değiştirmek bunu aşmaz.

### Eşzamanlı kart yazımı

Kart ve ham metin yalnız kart, çıkarım başladığından beri değişmediyse birlikte kaydedilir; geç sonuç yeni
yakalamanın üzerine yazmaz. Mac ve Linux'ta kilit vault'ta değil yerel durum kökündedir ve klasörün aygıt/inode
kimliğine bağlıdır; farklı `--state` seçimleri aynı kilidi kullanır. Windows adlandırılmış mutex kullanır. Kilit
yalnız bu makinede bu modülle yazan süreçleri koordine eder: iki makine ya da başka bir editör kapsam dışıdır.

### Arka plan ajanı

Aşağıdaki sınırlar ayarla kaldırılamaz:

| İstemci ve görünüm | Araç ve izin sınırı | Yerel dosyalar |
|---|---|---|
| Claude, `gizli` | `dontAsk`, `--permission-prompts none`, yalnız Yakala MCP'si, `--max-turns 24`, bütçe sınırı | `--tools ""`: yalnız Yakala köprüsü |
| Claude, `pencere` (Windows) | Aynı araçlar; tur ve bütçe sınırı yok | Aynı |
| Codex, `gizli`, Linux/macOS | `-a never`, `--strict-config`, `--ignore-rules`, 14 özellik ve kullanıcının MCP sunucuları bu iş için kapalı | Rastgele adlı `":root"="deny"` profili |
| Codex, `gizli`, Windows | Aynı | `-s read-only` |
| Codex, `pencere` (Windows) | Aynı özellik kapıları; `--ignore-rules` yok | `-s read-only` |

- Açık ağda Claude'a `WebSearch`, Codex'e `web_search="live"` eklenir. Kullanıcının config dosyası değiştirilmez.
  Ön kontrol özellik durumunu doğrulayamazsa iş başlamaz.
- İş kaydı `<durum klasörü>/yakala/ajan/jobs/<iş-UUID>/`, toplu kayıt `batches/<toplu-UUID>.json` altındadır. Ek
  kaynaklar (en fazla 63 adres, toplam 64 KiB) gönderim anında sabitlenir; ilk iş kaydı en fazla 96 KiB'dir.
- `fetch_source` ve `download` çağrısı en fazla 10 saniye sürer. Sayaç istekten önce diske yazılır; yeniden
  bağlanmak hakkı yenilemez.
- `complete` yalnız sonucu teslim eder. Kartı `islendi` yapan, Yakala'nın sonuç notunu, receipt'i ve aylık
  günlüğü doğrulamasıdır. `receipt` komutu `--file`, `--harness` ve `--json` desteklemeli; girdideki
  `event_id`, `summary`, `refs`, `session` alanlarını almalı; aynı `event_id`, `status: succeeded` ve gerçek
  `source` yolunu döndürmelidir.
- Codex oturum kimliği `gizli` kipte `thread.started` olayından, `pencere` kipinde `CODEX_HOME/sessions` altındaki
  tek eşleşen kayıttan alınır. Aynı vault'ta aynı anda açılan başka Codex oturumu eşleşmeyi bozarsa iş
  `onay-bekliyor` olur.
- `gizli` kipte çalışan ölürse, süre dolarsa ya da ajan kapatılırsa CLI de sonlandırılır. `pencere` kipinde süre
  dolunca ya da ajan kapatılınca pencere açık kalır, iş `onay-bekliyor` olur. Kesilmiş iş kendiliğinden tekrarlanmaz.
- Müzik araçları parametre almaz; adres, dosya yolu ve izin modelden gelmez. Sınırlar: sayfa 512 KiB, medya 32 MiB,
  yt-dlp proxy'sinde 24 tünel ve 12 MiB, çağrı başına 50 saniye. Ham ses bellekte kalır.

### Testler ve cihaz kabulü

Depo kökünde:

```sh
python3 -m unittest discover -s tests -p "v3_yakala*_test.py"
python3 tests/manual_browser_capture.py --delay 5 --expected-page https://example.com/
```

İkinci komut kart yazmaz; beş saniye içinde tarayıcıya geç. `--expected-hover TAM_URL` imleç bağlantısını,
`--expect-empty` boş sonucu denetler. Beklenen adres verilmezse `checked_samples` 0 kalır ve çıkış kodu 0 doğru
okuma anlamına gelmez. Windows adımları: [Windows yakalama rehberi](WINDOWS-CAPTURE-ABI.md); Codex dosya sınırı:
[Codex testi](CODEX-APPLY-PATCH.md).

Birim testleri gerçek model, AudD ya da masaüstü çalıştırmaz. Ajan koduna dokunduysan gerçek cihazda, zararsız
notlarla şunları dene ve platform, CLI sürümü, görünüm ve ağ kipini kaydet:

1. Ajan kapalıyken Enter kaydeder, Ctrl+Enter iş başlatmaz.
2. Gönderilen iş, pencere ve dinleyici kapansa da biter; sonuç notu, receipt, günlük ve oturum kimliği doğrudur.
3. Özel IP adresi, eksik CLI, ağ hatası ve kısa zaman sınırı kartı korur, başarı bildirimi vermez.
4. İki istekten yalnız biri aynı anda çalışır. `ajan kapali`, `ajan-devam`, `ajan-serbest` ve toplu iptal yukarıdaki
   gibi davranır.
5. Gizli not, başka kartın eki, kabuk ve kısıtlı ağda web araması açılmaz; kullanıcı config'i değişmez.
6. Dokuzuncu ağ çağrısı reddedilir, `complete` yine çalışır.
7. NTFS dışındaki diskte (exFAT, ağ paylaşımı) indirme var olan dosyanın üzerine yazmaz.
