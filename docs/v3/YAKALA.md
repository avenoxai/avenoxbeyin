# Yakala: tek tuşla beyne at

Video, tweet, makale, mail, PDF ya da aklına gelen bir cümle: gördüğün yerde tek tuşla yakala,
ajanın sonra okuyup dersleri ikinci beynine bağlasın. İsteğe bağlıdır; kurmazsan hiçbir şey değişmez.

## Kurulum (bir kez)

Vault klasöründe:

```sh
python3 beyin.py yakala kur
```

Windows'ta `py -3 beyin.py yakala kur`. Ya da ajanına "yakala aracını kur" de.

Kurulum şunları yapar:

| | Mac | Windows |
|---|---|---|
| Her uygulamada kısayol | `Control+Option+B` | `Ctrl+Alt+B` |
| Dosya gönderme | Finder'da dosyayı seç, kısayola bas | Sağ tık > Gönder > Beyne At |
| Tarayıcı | Obsidian Web Clipper şablonu | Obsidian Web Clipper şablonu |
| Ajan | `beyin-yakala` skill'i | `beyin-yakala` skill'i |

Kısayol ek paket istemez; Python'un kendisiyle çalışır. Mac'te bir oturum açılış servisi
(LaunchAgent), Windows'ta oturum açılışında başlayan küçük bir dinleyici tuşu dinler.
Mac'te LaunchAgent hata çıktısı `~/Library/Logs/beyin-yakala.log` dosyasına yazılır; launchd bu dosyayı
süreçten önce açtığı için kasa harici bir diskteyse bile yolu kasadan bağımsız kalır.
Yalnız şablon ve skill istiyorsan: `python3 beyin.py yakala kur --kisayol-yok`.
Bu seçim kaydedilir: sonraki düz `kur` (güncelleme sonrası yenileme dahil) kısayolu kurmaz.
Kısayolu sonradan açmak için tuşu adıyla ver: `python3 beyin.py yakala kur --tus ctrl+alt+b`.

**Mevcut kurulum:** [#299 güvenlik güncellemesini](YAKALA-GUVENLIK-299.md) aldıktan sonra
vault klasöründe `python3 beyin.py yakala kur` komutunu bir kez yeniden çalıştır
(Windows'ta `py -3 beyin.py yakala kur`). Böylece daha önce yazılmış `beyin-yakala` skill'i
yeni güvenilmeyen içerik ve rastgele sınır kurallarını alır. Yalnız şablon/skill kullanıyorsan
`--kisayol-yok` ekle; kullanıcının kendi işaretsiz skill'i korunur.

Etkileşimli kart işleme tercihleriniz için yönetilen skill'i değiştirmek yerine
vault kökünde `.agents/skills-local/beyin-yakala.md` kullanabilirsiniz. Yenilenen
skill, ilk kartı işlemeden önce bu eki okumayı ister. Bu, açılış bağlamını büyütmez
ve kısıtlı arka plan ajanına ek dosya izni vermez.

### Linux

Linux'ta arka planda dinleyen bir servis yok; kısayol masaüstünün kendi kısayol ayarına yazılır.
`kur`, `~/.local/share/applications/beyne-at.desktop` dosyasını yazar (`XDG_DATA_HOME` mutlak bir
yolsa orada). Komut `python3 <state>/yakala/beyin_v3_yakala.py pencere --vault <vault>` olur.
Betiğin bu kopyası state klasöründe durur ve pencereyi açarken vault'taki güncel betiğe geçer;
güncellemeden sonra `kur`'u yeniden çalıştırman gerekmez.

`Ctrl+Alt+B` (ya da `--tus`) masaüstüne göre kaydedilir:

| Masaüstü | Kısayol | Nerede denendi |
|---|---|---|
| KDE Plasma 6 (Wayland) | `kur` kurar | Gerçek masaüstünde: kısayol, bağlantı ve düz metin |
| GNOME | `kur` kurar | Gerçek masaüstünde denenmedi; yalnız birim testleri var |
| KDE Plasma 5 | `kur` dener (`kwriteconfig5`) | Denenmedi |
| Diğerleri (Hyprland, Sway, XFCE...) | Kurulmaz; `kur` bağlanacak komutu verir | Hyprland'de `kur` çıktısı ve `zenity` penceresi denendi |

- **KDE Plasma:** `kwriteconfig6` (yoksa `kwriteconfig5`) ile `kglobalshortcutsrc` içine yazılır,
  `gdbus` ile oturum kapatmadan etkinleştirilir. `kur` sonra tuşun kimde olduğunu kglobalaccel'e
  sorar: çıktıdaki `kisayol_calisiyor` ancak tuş bu kısayola bağlıysa `true` olur; tuş başka bir
  uygulamadaysa ya da soru yanıtsız kalırsa `false`. Sınır: kısayol daha önce başka bir komutla
  kurulduysa (vault taşındı, Python değişti) KDE çalışan oturumda eski komutu çalıştırmayı
  sürdürebilir; oturumu kapatıp açınca yenisi geçerli olur. İlk kurulumda bu sorun yok.
- **GNOME:** `gsettings` ile özel bir kısayol (`custom-keybindings`) eklenir; mevcut kısayolların
  korunur. Burada `kisayol_calisiyor` yalnız ayarın yazıldığını söyler, tuşun başka bir kısayolla
  çakışmadığını söylemez. Tuş çalışmazsa Ayarlar > Klavye altındaki özel kısayollarda `Beyne at`
  girdisine bak ve bir issue aç.
- **Diğer masaüstleri:** `.desktop` dosyası yazılır, kısayol kurulmaz. `kur` çıktısındaki `ipucu`
  bağlanacak komutun tamamını verir; onu masaüstünün kısayol ayarına ekle. KDE ya da GNOME'da kayıt
  doğrulanamazsa da aynı komut `ipucu` olarak verilir.

Linux'ta tuş Ctrl, Alt ya da Super ile birlikte bir harf, rakam, boşluk ya da F1-F12 olabilir.
Kısayol tek bir vault'a hizmet eder: başka bir vault'ta `kur` çalıştırırsan kısayol ona geçer ve
çıktıdaki `onceki_vault` eskisini söyler. `kaldir` yalnız bu vault'un kurduğu `.desktop` dosyasını
ve kısayolu siler. Masaüstü `XDG_CURRENT_DESKTOP` değişkeninden tanınır; `kur` ve `kaldir`'ı
masaüstü oturumundaki bir terminalden çalıştır. SSH gibi bu değişkenin olmadığı bir oturumda
kısayol kurulmaz, kaldırırken de masaüstündeki kısayol ayarı yerinde kalır.

Gercek X11 oturumunda pencere once asagidaki tarayici okuyucusunu dener. Tarayici baglami
alinamazsa pano akisi kullanilir. Wayland'da otomatik sayfa/imlec okuma yoktur; pencere neyi
kaydedecegini panodan okur. Wayland'da `wl-clipboard` paketi (`wl-paste`) gerekir.
Kurulu değilse kısayol çalışsa bile pano bağlantısı/metni pencereye gelmeyebilir; `yakala kur`,
`yakala durum` ve boş yakalama penceresi bunu belirtir. Paketi dağıtımının paket yöneticisiyle
kurduktan sonra `yakala durum` ile uyarının kaybolduğunu kontrol et; Yakala'yı yeniden kurman gerekmez.
X11'de tam pencere metni kendisi okur; `kdialog`/`zenity` yolu için `xclip` ya da `xsel`,
kopyalanan dosyalar için `xclip` gerekir (`xsel` pano biçimi seçemez). Panoda dosya
yöneticisinden kopyalanan dosyalar varsa dosyalar, tek bir bağlantı varsa bağlantı, başka metin varsa
metin yakalanır. Dosya listesi yalnız dosya yöneticisinin kendi pano biçiminden (`text/uri-list` ya da
`x-special/gnome-copied-files`) okunur; `file://` satırlarına benzeyen düz metin metin olarak kalır,
çünkü bir web sayfası panoya her düz metni yazabilir. Wayland'da yalnız bir PNG görsel
kopyalandıysa tam pencerede küçük önizlemesi görünür;
başlangıçta eklenmez, `Tab` veya karta tıklama ile seçilip PNG dosya kartı olarak kaydedilebilir.
Metin ya da bağlantı varsa öncelik onlardadır. Görsel okunamıyorsa veya `wl-paste` yoksa mevcut
metin akışı değişmez. X11 pano görseli bu sürümde desteklenmez. Pano metninin en fazla 1 MB'ı,
görselin en fazla 64 MB'ı okunur; metin kesilirse kartta belirtilir.
Kopyalanan dosyaların yakalanması gerçek masaüstünde denenmedi, yalnız birim testleri var.

Tam pencere `tkinter` ister. Arch tabanlı dağıtımlarda Python'un `tk` paketi ayrıdır
(`sudo pacman -S tk`), Debian ve Ubuntu'da `sudo apt install python3-tk`. `tkinter` yoksa pencere
yerine `kdialog`, o da yoksa `zenity` ile yalnız "neden" sorulur; iptal edersen kart yazılmaz.
Bu iki araç metni yalnız komut satırından alır ve komut satırını makinedeki başka hesaplar da
görebilir; bu yüzden pencere kaydedilecek şeyin kendisini değil, yalnız türünü gösterir
("Panodaki metin (N karakter)", "Sayfa: alan adı", "N dosya"). Kaydedilen metin yine panonun tamamıdır.
Üçü de yoksa hiçbir şey kaydedilmez ve `kur` bunu uyarı olarak söyler.

Parola yöneticileri kopyaladıkları sırrı "kaydetme" işaretiyle panoya koyar: Windows'ta
`ExcludeClipboardContentFromMonitorProcessing` (ya da `CanIncludeInClipboardHistory` = 0), macOS'ta
`org.nspasteboard.ConcealedType`/`TransientType`, Linux'ta `x-kde-passwordManagerHint` (tam pencere
bu işareti `wl-paste`, `xclip` ya da Tk ile görür; `tkinter` olmayan yolda yalnız `xsel` varsa
göremez). Hatırla'nın Windows'taki özel pasaj kopyası da bu işareti taşır.
Pano böyle işaretliyse yakalama penceresi o panodan metin, görsel ya da dosya önermez; sır seçili
gelmez, kart adına ve başlığına girmez. Böyle bir metni gerçekten kaydetmek istersen
`yakala ekle --metin` kullan.
Bazı paketli Python/Tk sürümleri yalnız `fixed` yazı tipini görür; Türkçe karakterler ve oklar
pencerede Unicode kaçışları gibi görünebilir. Linux kısayolunun durum-kopyası, kendi Python'unun
Tk fontlarını kontrol eder; uygunsuzsa ve `/usr/bin/python3` kullanılabilir Tk fontlarına sahipse
pencereyi onunla açar. Sistem Tk yoksa dağıtımının paket yöneticisiyle kur; uygun başka Python da
yoksa mevcut yorumlayıcı ve `kdialog`/`zenity` geri dönüşleri korunur. Bu denetim kart içeriğini
başka bir yere göndermez. **Mevcut Yakala kurulumunda motor güncellemesinden sonra** kısayolun
önceden kopyalanmış kodunu yenilemek için vault kökünde `python3 beyin.py yakala kur` çalıştır.
Yalnız `yakala durum` veya `.desktop` dosyasını elle değiştirmek kopyayı yenilemez; KDE etkin
kısayolun eski `Exec` satırını ayrıca bellekte tutabilir. Bu yeniden kurulum eski kartları taşımaz
veya silmez; kayıtlı kısayol ve seçilmiş klasör kullanılır.

Doğrulamak için: `python3 beyin.py yakala durum` (`Kisayol dinleyicisi: calisiyor`), KDE'de
`gdbus call --session -d org.kde.kglobalaccel -o /component/beyne_at_desktop -m org.kde.kglobalaccel.Component.isActive`
(`(true,)` beklenir), sonra kısayola bas.

### Kısayolu değiştir

```sh
python3 beyin.py yakala kisayol ctrl+alt+k
```

Tuşu yazdığın gibi tarif et: `cmd`, `ctrl`, `alt` (ya da `option`), `shift` ve en sonda tuş.
Örnekler: `ctrl+alt+b` (varsayılan), `cmd+shift+space`, `alt+f5`, `⌘⇧K`, yalnız Mac'te `'cmd+"'`. Mac'te karakter etkin klavye
düzeninden bulunur; Türkçe Q'da `"` 1'in solundaki tuştur. Windows'ta kısayol
yalnız Ctrl/Alt/Shift ile harf, rakam ya da F tuşunu kabul eder. Argümansız `kisayol` mevcut tuşu
gösterir. Seçtiğin tuşu başka bir uygulama zaten kullanıyorsa komut uyarır; başka bir tuş dene.

Mac'te dinleyici arka planda çalışır, Dock'ta görünmez; kapanırsa sistem onu yeniden başlatır.
Dinleyici `kur`'un yazdığı bir kopyadan çalışır: bir güncellemeden sonra onu da yenilemek için
`python3 beyin.py yakala kur` komutunu yeniden çalıştır (tuşun korunur). Çalışıp çalışmadığını
`python3 beyin.py yakala durum` söyler.

### Tarayici sayfasi ve imlec baglantisi

19.10.2026 eklemesi; kod tabani `d9aa301`. Bu bolumdeki yeni Windows Gecko/Yandex, macOS AX ve
Linux X11 yollarinin **gercek cihaz dogrulamasi yapilmadi**. Birim testleri saglayici, ABI,
nesne sahipligi, zaman asimi ve belirsizlik kurallarini denetler; kurulu tarayicinin bu
sozlesmeyi sundugunu kanitlamaz. Eski Opera Air olcumu asagida kendi surumuyle belirtilmistir.

Hucreler `sayfa / imlec` yolunu gosterir. `UIA` mevcut Windows adres cubugu/Hyperlink yolu;
`MSAA+UIA` renderer belge degeri ve renderer Hyperlink'i; `Gecko` yeni MSAA Document/Link yolu;
`AX` macOS AXWebArea/AXLink yolu; `AS` yalniz sayfa icin sabit AppleScript yedegi;
`SPI` gercek X11 penceresine baglanan AT-SPI Document/Hyperlink yoludur.
`Bekliyor` okuyucu etkin degil, `Urun yok` ilgili platform icin guncel resmi dagitim yok demektir.
UIA hucrelerinde sema gizliyse ayni child/butcede renderer belge URL'siyle dogrulama gerekir.

| Aile / urun | Windows | macOS | Linux X11 | Linux Wayland |
|---|---|---|---|---|
| Chrome / Chromium | UIA / UIA | AX veya AS / AX | SPI / SPI | Okunmaz |
| Edge | UIA / UIA | AX veya AS / AX | SPI / SPI | Okunmaz |
| Safari / STP | Urun yok | AX veya AS / AX | Urun yok | Urun yok |
| Firefox | Gecko / Gecko | AX / AX | SPI / SPI | Okunmaz |
| Opera | MSAA+UIA | AX veya AS / AX | SPI / SPI | Okunmaz |
| Opera GX | `opera.exe` ise MSAA+UIA | AX veya AS / AX | Urun var; GX kimligi bekliyor | Okunmaz |
| Opera Air | `opera.exe` ise MSAA+UIA | AX veya AS / AX | Urun yok | Urun yok |
| Brave | UIA / UIA | AX veya AS / AX | SPI / SPI | Okunmaz |
| Vivaldi | UIA / UIA | AX veya AS / AX | SPI / SPI | Okunmaz |
| Arc | Bekliyor | AX / AX | Urun yok | Urun yok |
| Zen | Gecko / Gecko | AX / AX | SPI / SPI | Okunmaz |
| Yandex | MSAA+UIA, urun yolu zorunlu | AX / AX | SPI / SPI | Okunmaz |
| Samsung Browser | Urun var; okuyucu bekliyor | Resmi dagitim bulunamadi | Resmi dagitim bulunamadi | Resmi dagitim bulunamadi |

Ana hedef 10 ailedir: Chrome, Edge, Safari, Firefox, Opera, Brave, Vivaldi, Arc, Zen, Yandex.
Opera varyantlari ayni aile icinde ayrica olculur; Samsung ek izleme adayidir. StatCounter'in
Eylul 2026 dunya masaustu tablosunda ilk alti Chrome %65,09, Edge %14,64, Safari %8,06,
Firefox %6,11, Opera %2,38, Brave %1,12'dir. Turkiye tablosunda Yandex %1,21 ile gorunur.
Bu olcum sayfa goruntuleme payidir; kurulum veya tekil kullanici payi degildir. Vivaldi/Arc/Zen
icin kesin ilk 10 sirasi iddia edilmiyor. [Dunya](https://gs.statcounter.com/browser-market-share/desktop/worldwide/),
[Turkiye](https://gs.statcounter.com/browser-market-share/desktop/turkey/),
[yontem](https://gs.statcounter.com/faq); erisim 19.10.2026.

**macOS.** Okuyucu NSWorkspace uygulama PID/bundle kimligini ve pencere sunucusunun gorunur
pencere kimligi/sinirlarini kaydeder. Accessibility izni varsa, sonlandirilabilir yardimci
surecte odakli pencerenin altindaki tek gorunur ust AXWebArea'nin AXURL degeri okunur.
Imlec linki sistemin nokta testiyle bulunur; AXLink siniri imleci icermeli, ust nesne zinciri
ayni belge ve pencereye ulasmalidir. Iki belge/link okumasinda URL ve nesne kimlikleri, sonda
uygulama/pencere/sinirlar ve sheet durumu ayni kalmalidir. Hareket eden imlecin linki atilir.
AXLoadingProgress varsa sonlu ve tam 1 olmali; iki okumada bulunabilirligi de degismemelidir.
Bu ek kontrol, incelenen Mozilla kaynaginda AXLoaded maskesinin yuklenmeyi kacirabilmesi
nedeniyle eklendi; gercek Firefox/macOS surum davranisi ayrica olculmelidir.

Privacy & Security > Accessibility izni link icin gerekir. Automation ayri izindir; AX
erisimi yoksa Safari ve izin listesindeki Chromium turevlerinde yalniz sayfa icin sabit
`/usr/bin/osascript` denenebilir. Script on uygulama, pencere, etkin sekme ve iki tam URL'yi
kontrol eder. AX iki belge/eksik belge URL'si gibi bir belirsizlik gorduyse AppleScript ile
bu karar asilmaz. Izinler otomatik acilmaz. Safari'nin yerel SDEF'i ve her turevin sozlugu
cihazda teyit edilmeli; ozellik/derleme/izin hatasinda adres yoktur. Arc/Firefox/Zen/Yandex
genel Chromium AppleScript sozlugune zorlanmaz. Accessibility kapaliyken ayni pencereye
bagli native sheet ve split view davranisi AppleScript kabul testinde ayrica olculmelidir.

**Linux X11.** `XDG_SESSION_TYPE=x11`, yerel `DISPLAY=:N[.S]` ve bos `WAYLAND_DISPLAY`
gerekir. Yeni Python paketi yoktur; sistemde `libX11.so.6`, `libatspi.so.0`, GLib/GObject ve
erisebilir AT-SPI oturum bus'i bulunmalidir. Eksik kutuphane/izin/agac bos sonuc verir;
kurulum veya ayar degisikligi kendiliginden yapilmaz. EWMH etkin pencere, gercek X input focus,
`/proc` PID/exe/baslangic zamani ve AT-SPI uygulama PID'si eslestirilir. `_NET_WM_PID` istemci
ozelligidir; normal yerel X11 masaustu guveni varsayilir, kotucul ayni kullanici sureclerine
karsi yeni bir guvenlik siniri ilan edilmez.

Tek aktif AT-SPI frame'in sinirlari X11 client sinirlariyla tam eslesmelidir. Chromium
ailesinde Document `URI`, Gecko'da `DocURL` okunur. Iki gorunur dis belge, gecersiz URL'li
ikinci panel, busy/stale agac veya degisen kimlik reddedilir. Iframe sayfa yerine secilmez.
Imlec linkinde nokta testi frame'den baslar; secilen belgeye ulasan gercek LINK, tek valid
Hyperlink anchor'i ve tam URL gerekir. DPI/dekorasyon ofseti tahmin edilmez. Snap, Flatpak,
AppImage, PID namespace, farkli exe adi veya olcek nedeniyle esleme kurulamiyorsa sonuc yoktur.
Opera GX Linux 19.03.2026'da cikti; bu kod yalniz exe gercekte `opera` ise ortak yolu
kullanabilir. GX paketi ve agaci ayri olcum bekler.

**Wayland.** KDE/GNOME/Hyprland/Sway'de AT-SPI bulunmasi tek basina global foreground ve
imlec sahipligi kaniti degildir. XWayland etkin penceresi, native Wayland uygulamasi ondeyken
eski kalabilir. Compositor'a ozel, izin modeli dogrulanmis bir uyarlayici eklenene kadar bu
surum otomatik sayfa ve imlec URL'si vermez; mevcut pano/dosya/metin yakalama devam eder.
`DISPLAY` varligi veya oturum degiskenlerini degistirmek bu denetimi asmak icin kullanilmaz.
Linux'ta ilk pencere/imlec ornegi yardimci surec basladiginda alinir; fiziksel kisayol
aninin kaydedilmis noktasini temsil etmez.

**Secim ve sure.** macOS/Linux tam Tk penceresinde, dogrulanmis sayfa ve ondan farkli imlec
linki varsa `Imlecin altindaki baglanti` varsayilan, `Etkin sayfa` alternatif gelir.
macOS'ta Option+I/Option+S, Linux'ta Alt+I/Alt+S veya satira tiklama kullanilir.
Pano bağlantısı bu durumda kapalı bir seçenektir. macOS/Linux bu sayfa+imleç yolunda
pano metninin tazeliğini doğrulamadığından metin kartı sunulmaz; not kutusuna elle
yazılabilir veya açıkça yapıştırılabilir. Mevcut pano görseli okuyucusu da sayfa varken
görsel teklif etmez. Linux'ta panodaki yerel dosya listesi tarayıcı bağlamına önceliklidir:
dosya önizlemesi gösterilir ve yalnız dosyalar kaydedilir; sayfa ve imleç URL'si karta eklenmez.
Yalnız sayfa akışı mevcut davranışını korur. Tk olmayan `kdialog`/`zenity`/macOS basit soru yedeginde
imlec ve sayfa secicisi yoktur; dogrulanmis sayfa kullanilir.

Yeni Windows belge okuyucusu 1 saniye; macOS tarayici okuma toplami 2,5 saniye (AX payi en
fazla 1 saniye); Linux tarayici cocugu 2 saniye nominal butcelidir. Native tarayici saglayici
cagrilari sonlandirilabilir surectedir. Baslatma/temizleme, macOS pencere sunucusu ve Linux
pano/popup giderleri bu rakamlara eklenebilir. Bunlar olculmus gecikme veya sert gercek zaman
garantisi degildir. Yakalama fiziksel olarak atomik degildir; ornekler arasinda fark edilmeyen
cok hizli degisim olasiligi cihaz testleriyle de tamamen ortadan kaldirilamaz.

Yeni yollar History/session/cookie/profil dosyasi, debug portu, uzanti, tarayici yeniden
baslatma bayragi, sentetik tus veya JS kullanmaz. Izin verilen kaynaktan tam HTTP(S) adresi
gelmezse sema uydurulmaz. Mevcut localhost/ozel IP guvenlik kurallari korunur.

**Cihaz kabul araci.** Repo kokunde, bilinen genel test sayfasina gecmek icin geri sayimi kullan:

```sh
python3 tests/manual_browser_capture.py --delay 5 --repeat 20 --interval 1
python3 tests/manual_browser_capture.py --delay 5 --expected-page https://example.com/
python3 tests/manual_browser_capture.py --delay 5 --expect-empty
```

Windows'ta `python3` yerine `py -3` kullan. Bilinen gercek link icin `--expected-hover TAM_URL`
ekle. Arac kart yazmaz; URL'leri varsayilan gizler, p50/p95 ve tam esitlik sonucunu JSON verir.
`--show-urls` yalniz paylasilabilir test adresleriyle kullanilmali. Beklenen adres verilmediyse
`checked_samples=0`; cikis kodu 0, dogru URL olculdu demek degildir. Beklenti tutmazsa cikis 1'dir.
Her tarayicida normal sayfa/link, taslak adres cubugu, iframe, ayni URL'li iki panel, sekme/
pencere degisimi, ortucu pencere, ikinci monitor/DPI, izin reddi ve soguk saglayiciyi dene.
Yanlis adresi tek ornekte bile kabul etme; bos sonuc oranini basarili yakalamadan ayri kaydet.

Birincil arayuz kaynaklari (erisim 19.10.2026):

- [Mozilla erisilebilirlik mimarisi](https://firefox-source-docs.mozilla.org/accessible/Architecture.html):
  Windows'ta MSAA, IA2 ve UIA provider birlikte vardir; Firefox icin UIA yok denmez.
- [Chromium erisilebilirlik mimarisi](https://chromium.googlesource.com/chromium/src/+/HEAD/docs/accessibility/overview.md)
  ve [Chromium SDEF](https://chromium.googlesource.com/chromium/src.git/+/lkgr/chrome/browser/ui/cocoa/applescript/scripting.sdef).
- [Apple Accessibility izni](https://support.apple.com/guide/mac-help/allow-accessibility-apps-to-access-your-mac-mh43185/mac)
  ve [Automation izni](https://support.apple.com/en-au/guide/mac-help/mchl07817563/mac).
- [AT-SPI Document](https://gnome.pages.gitlab.gnome.org/at-spi2-core/libatspi/method.Document.get_document_attribute_value.html),
  [EWMH](https://specifications.freedesktop.org/wm/latest-single/),
  [Wayland](https://wayland.freedesktop.org/docs/book/Protocol.html),
  [XWayland](https://wayland.freedesktop.org/docs/book/Xwayland.html).
- [Chromium URI](https://github.com/chromium/chromium/blob/main/ui/accessibility/platform/ax_platform_node_auralinux.cc)
  ve [Mozilla DocURL](https://github.com/mozilla/gecko-dev/blob/master/accessible/atk/nsMaiInterfaceDocument.cpp):
  motora ozel Document attribute adlari.
- [Opera GX Linux duyurusu](https://press.opera.com/2026/03/19/opera-gx-gaming-browser-lands-on-linux/)
  (19.03.2026), [Opera indirmeleri](https://www.opera.com/download),
  [Arc platform sinirlari](https://resources.arc.net/hc/en-us/articles/19400148671383-Unsupported-Devices),
  [Samsung Windows duyurusu](https://news.samsung.com/global/samsung-takes-its-browser-beyond-mobile-extending-agentic-ai-across-devices)
  (26.03.2026).

### Tarayıcı: Obsidian Web Clipper

1. [Obsidian Web Clipper](https://obsidian.md/clipper) eklentisini kur (Chrome, Firefox, Safari, Edge, Arc, Brave).
2. Eklentinin ayarlarında **Şablonlar > İçe aktar** ile kurulumun kart klasörüne yazdığı
   `beyne-at-web-clipper.json` dosyasını seç (varsayılan `📥 000-Inbox/Yakala/`; tam yolu `kur` söyler).
3. Bir sayfada eklentiye bas, "Beyne at" şablonunu seç, istersen **Neden** bölümüne bir satır yaz, ekle.

Web Clipper sayfayı tarayıcının içinden okur; giriş isteyen sayfalar (Gmail, ücretli makale) da böylece yakalanır.
Şablon kartı `trust: untrusted` ile yazar: kart sayfanın metnini taşıdığı için otomatik bağlama girmez.
Eski şablonla yazılmış kart da `isle` öncesinde ve sonrasında aynı şekilde dışarıda kalır.
Yeni etiketi almak için `yakala kur` komutundan sonra şablonu eklentiye yeniden içe aktar.
Bu mevcut istege bagli kurulum, yukaridaki yerel kisayol okuyucularinin gereksinimi degildir.

### Windows: kısayol dinleyicisi

Windows'ta kısayol, tarayıcının (Chrome/Edge/Brave/Vivaldi) adres çubuğunu okur. Adres çubuğu
odaktaysa (yazılıp Enter'a basılmamış taslak) veya değer iki okumada değişiyorsa URL sayılmaz.
Chromium semayi gizlerse ayni sure siniri icinde tek gorunur renderer'in acik MSAA belge
URL'siyle dogrulama yapilir; gorunen metin ve ikinci odaksiz UIA okumasi uyusmalidir.
`https://` tahmini yapilmaz. Kok adresin sondaki `/` farki ve Chromium'un gizledigi bastaki
tek `www.` etiketi (or. `youtube.com/...` ile `https://www.youtube.com/...`) belge URL'siyle
eslenir; IDN ve percent-encoding gosterim farki veya soguk renderer bos sonuca yol acabilir.
Kısayol anında fare bir linkin
(ör. YouTube ana sayfasındaki bir video kartı) üstündeyse o link varsayılan kaynak olur; açık
sayfa **Alt+S**, imlecin altındaki link **Alt+I** ile seçilir. Okuma sırasında pencere veya sekme
değişirse (başlık değişir) iki link de atılır. Link varken de kaynak pencerenin görüntüsü sunulur
(önce Windows.Graphics.Capture, olmazsa PrintWindow). Görüntü kapalı gelir; **Alt+W** veya satıra
tıklama ile eklenir, çünkü `isle` görseli ajana olduğu gibi okutur. History/oturum veritabanı okunmaz;
localhost/özel IP için mevcut ağ güvenliği sınırı korunur.

**Gönderiler (X, Instagram):** Tweet metni veya akıştaki video bir link değildir. Açık sayfa
X (`x.com`, `twitter.com`) ya da Instagram ise ve imleç bir linkin üstünde değilse, altındaki en
içteki ARIA `article` öğesi (tek gönderi) alınır ve içindeki ilk gönderi bağlantısı
(`x.com/<kullanıcı>/status/<id>`, `instagram.com/p|reel/<kod>/`) imleç linki olur. Başka sitelerde
bu yol çalışmaz: bir haber sayfasının gövdesi de tek bir `article` olabilir ve metnin andığı tweet,
imlecin üstünde durduğu gönderi değildir; orada kaynak açık sayfa kalır. Sayfa adresi
okunamazsa da bu yol kapalıdır. Aynı gönderideki ikinci, farklı gönderi bağlantısı alıntılanan
gönderidir; **Alt+A** ile seçilebilir, varsayılan seçili değildir. X'in fotoğraf/video/analytics
alt sayfaları gönderi adresine indirgenir; Instagram ses sayfası (`/reels/audio/<id>/`) gönderi
sayılmaz. Bağlantı sayfanın kendisinden okunur; gönderi adresi görselden veya kullanıcı adından
üretilmez.

**Opera (Opera Air dahil):** Süreç adı `opera` olan pencerede adres çubuğu okunmaz; sayfanın ayrı
Chromium alt penceresi okunur. Sayfa URL'si MSAA Document nesnesinin gerçek değerinden, imleç
bağlantısı aynı alt pencerenin UI Automation bağlantılarından alınır. Adres çubuğundaki taslak
okunmaz; açık sayfanın yüklenmiş adresi kullanılır. Eklenti, yeniden başlatma veya
erişilebilirlik başlatma bayrağı gerekmez. Tek görünür renderer, pencere/süreç sahipliği ve
okuma öncesi/sonrası sayfa URL'si doğrulanır. Birden fazla görünür renderer, görünmeyen belge,
değişen sayfa veya zaman aşımı varsa URL verilmez. Bağlantı iki okumada değişirse yalnız imleç
bağlantısı atılır. Sayfa ve imleç okuması tek bir yardımcı süreçte, 1,8 saniyelik bütçe içinde
yapılır. Chromium web erişilebilirliğini bir süre kullanılmayınca kapatır; o zaman ilk okuma boş
gelir, renderer'a bir UI Automation isteğiyle erişilebilirlik açılır ve belge en fazla 0,8 saniye
beklenir. Erişilebilirlik zaten açıksa okuma eskisi gibi kısa sürer.
Opera Air 136.0.6008.70 üzerinde bayraksız ayrı profilde temel sağlayıcı yolu ölçüldü;
oturum açılmış YouTube/Instagram akışlarında kullanıcı kabul testi ayrıca yapılmalıdır.

**Firefox / Zen / Yandex:** Firefox ve Zen icin `MozillaWindowClass`, foreground/PID ve
gercek exe adi dogrulanir. MSAA agacinda tek gorunur ust Document'in tam degeri okunur;
iframe icine inilmez. Nokta altindaki gercek Link, fiziksel siniri ve ayni Document'e (rol, URL,
baslik, dikdortgen) ulasan ust zinciriyle dogrulanir. Iki link okumasinin URL, ad ve dikdortgeni
de ayni olmalidir. COM nesne kimligi karsilastirilmaz: Firefox 162 her okumada yeni nesne verir.
Pencere basligi tam marka adiyla (`Mozilla Firefox`, `Zen Browser`) bitmiyorsa, ornegin ozel
pencerede, sayfa adresi ve imlec baglantisi okunmaz.
Yandex `browser.exe` adi ancak gercek yol `\\YandexBrowser\\Application\\browser.exe` ile
bitiyorsa kabul edilir; mevcut Opera renderer/MSAA yolu kullanilir. Ozel portable/beta yolu
bu kurala uymuyorsa destek verilmez. Arc/Samsung'in Windows okuyucusu henuz etkin degildir.

Opera Air soguk erisilebilirlik uyandirmasi ([#399](https://github.com/avenoxai/avenoxbeyin/pull/399))
yukaridaki ortak `_opera_snapshot` yolunda etkindir. Yandex ortak renderer yolunu kullandigi icin
soguk/sicak saglayici sonucu cihazda ayrica olculmelidir; eski Opera Air sonucu yeni tarayicilar icin
tek basina kanit degildir.

Tarayıcıdan okunan link (imlecin altındaki ya da açık sayfa) varsa varsayılan odur. Pano metni
yalnız tazeliği doğrulanmışsa görünür; linkin yanında kapalı gelir. Eski pano metni gösterilmez.
Link yoksa dinleyicinin başlangıcından itibaren gözlenen, başarılı kayıtta kullanılmamış pano
revision'ı önceliklidir. İlk kullanım/yeniden başlatmada eldeki panonun yaşı bilinmez: metin
gizlenir; bağlantı ve görüntü kapalı seçenek olarak kalır. Snipping Tool dosya zamanı tek başına
otomatik tazelik sağlamaz.
İptal ve yalnız sayfayı kaydetmek panoyu tüketmez. Pano değişimi yakalama tuşundan sonra
olduysa yeni içerik kendiliğinden kaynak seçilmez. Metin/görüntü aynı pano oturumundan
kopyalanır; gecikmeli veya tutarsız okuma güvenli biçimde atlanır.

Seçim yolları: **Alt+I** imlecin altındaki bağlantı, **Alt+S** etkin sayfa, **Alt+A** alıntılanan
gönderi, **Alt+P** pano bağlantısı, **Alt+M** metin, **Alt+G** pano görüntüsü, **Alt+W** pencere
görüntüsü. Kısayollar not kutusunda da çalışır; büyük harf ve Türkçe I/İ desteklenir.
Birden çok bağlantı birlikte seçilebilir. Ana `url` önceliği: imleç bağlantısı, etkin sayfa,
alıntılanan gönderi, pano bağlantısı. Diğer seçilen adresler kartın `Ek bağlantılar` bölümünde
ve isteğe bağlı `ek_urller` listesinde tutulur; `isle` ana URL'yi işler. Aynı adres ikinci kart
olarak gösterilmez. Yalnız bir bağlantıyı kaydetmek için diğerlerinin işaretini kaldır.
Pano metni, dosya veya mail adresi eklenen mevcut URL kartı da `private` olur.
Mail adresi ana kaynak yerine `ek_urller` içinde seçilmiş olsa da bütün kart özel kalır.
Ek bağlantılardan biri yerel veya özel ağ adresiyse (`127.0.0.1`, `192.168.x.x`, `intranet`,
`nas.local`) yakalama iptal olmaz: adres ayrı bir `ek_urller_yerel` listesine ve
`## Yerel ağ bağlantıları` bölümüne yalnız kayıt olarak yazılır, kart `private` olur. `isle` bu
adresleri açmaz. Ana `url` yine yalnız herkese açık adres olabilir; seçenek, `file://`, kullanıcı
bilgisi veya kodlanmış IP yazımı içeren ek bağlantı reddedilir. Elle düzenlenmiş ya da eşitlenmiş
bir karttaki bozuk `ek_urller` değeri o sayfanın yeni yakalamasını engellemez.
Obsidian'ın `- öğe` satırlarıyla kaydettiği liste alanları da liste olarak okunur; yeniden yakalama
ek bağlantıları ve ek dosya kaydını korur.
Aynı popup'ın kayıt kimliği tekrar oynatılsa bile ikinci
commit yapılmaz.

Popup sıcak nötr zemin, kiremit vurgu ve küçük kısayol rozetleri kullanır. Seçili kaynaklar
renkli çerçeve ve onay işaretiyle ayrılır. Pencere kaynak monitörün çalışma alanına sığar;
uzun kaynak listesi fare tekerleği veya PgUp/PgDn ile kaydırılır. Not kutusu ve kaydetme
ipuçları yerinde kalır. Pencere görüntüsü kullanıcı seçmeden karta eklenmez; link ve görüntü
birlikte kaydedilebilir. Windows'ta kaynak kartındaki küçük resme tıklamak görüntüyü kaydetmeden
önce büyük açar (en çok ekranın %75'i; büyük görüntü GDI+ ile okunur biçimde küçültülür). Tıklama
veya Esc önizlemeyi kapatır; not taslağı, kaynak seçimi ve klavye odağı yerinde kalır. Kartın geri
kalanına tıklamak seçimi eskisi gibi değiştirir.

Aynı sayfanın ikinci yakalaması yeni kart açmaz, mevcut karta eklenir. Kart `cikarildi`,
`islendi` veya `hata` durumundaysa durum değişmez ve toplu `isle` kartı almaz; ilk ham çıktı
(`.ham/<id>.md`) korunur. Çıktı durumu ve yeniden işleme komutunu kartın dosya adıyla (`yakala isle <id>.md`) bildirir.
Sayfa kimliği her
sistemde aynı kuralla hesaplanır (senkronlanan bir vault'u Mac ve Windows birlikte okuyabilir):
aynı YouTube videosu (`youtu.be`, `watch?v=`, `shorts/`, `live/`, `embed/`, `music.youtube.com`)
ve aynı X/Twitter gönderisi tek kartta toplanır; alan adı tam eşleşir (`notyoutube.com` YouTube
sayılmaz). Diğer sayfalarda şema, `www.`/`m.` öneki, sondaki `/` ve bölüm işareti (`#baslik`)
fark yaratmaz; varsayılan dışı port (`:8443`) ve yönlendirme işaretleri (`#/sayfa`, `#!sayfa`)
ayrı sayfa sayılır. Bülten ve reklamların adrese eklediği izleme parametreleri (`utm_source`, `utm_medium`,
`utm_campaign`, `utm_term`, `utm_content`, `utm_id`, `fbclid`, `gclid`) ile Türkçe harfin yüzde kodlu yazımı da fark yaratmaz; diğer parametreler
sayfayı ayırır. Örneğin, `/urun;id=41` ve `/urun;id=42` ayrı kartlara kaydedilir.
Kartta yazılı adres değişmez. Gmail'de açık mail adresin yalnız `#` kısmında durduğu için her mail kendi kartını alır;
aynı mail gelen kutusundan da aramadan da yakalansa tek kartta kalır. Bir mail kartına sonradan metin
seçerek yapılan yakalama, kart yeniden işlenince ilk seçimle birlikte okunur. Diğer mail adreslerinde ve Telegram Web'de
`#` sonrasının tamamı açık iletiyi ya da sohbeti gösterir; her biri kendi kartını alır.

**Tek aktif popup:** tekrar kısayol yeni pencere açmaz, mevcut metni ve kaynak seçimini
koruyarak açık popup'a odak isteği gönderir. Dinleyici ile warm pencere, instance/schema/
sürüm/HWND doğrulamalı READY → foreground izni → ACTIVATE konuşur. İkinci çağrı FOCUS'tur.
Eski protokol sessizce kabul edilmez; bu güncellemeden sonra `py -3 beyin.py yakala kur`
ile dinleyici kopyasını yenilemek gerekir. IPC pipe'ları hotkey thread'ini bloke etmez.
Dinleyici kapanışı önce STOP gönderir; yanıt vermeyen pencere ve okuyucuları sahip olunan
Job Object üzerinden sonlandırılır. Başka bir vault'a ait state silinmez.

Windows'ta geçici el sıkışma zaman aşımı veya popup'ın beklenmedik kapanması kısayolu bırakmaz.
Önce eski süreç sonlandırılıp beklenir, ardından 0,5 saniye sonra yeni pencere ısıtılır.
Sonucu bilinmeyen yakalama otomatik tekrarlanmaz; sonraki basış yeni yakalamadır.
120 saniye içinde üçüncü geçici hatada dinleyici kapanır ve `yakala kur` ile yenilenmesi istenir.
Protokol uyumsuzluğu veya eski sürecin sonlandırılamaması doğrudan kapanma nedenidir.
Hata aşaması ve toparlanma kararı `yakala/dinleyici.log` içine yazılır.

Popup kaynak monitörde açılır. Windows tarafında Tk yönetilen pencere kullanır; özel
palet/canvas görünümü korunmak üzere yerel başlık/çerçeve stili kaldırılır. Düz **Esc** yerel
odakta hemen iptal eder. Kaynaklar okunurken ve popup açık olduğu sürece, odak nerede olursa
olsun, düşük seviyeli bir klavye kancası (`WH_KEYBOARD_LL`) Esc'e ve değiştirici tuşlara
(Shift, Ctrl, Alt, Win) bakar: popup öndeyse Esc'i Tk işler; kaynak pencere öndeyse (odak
reddedildi ya da sayfaya tıklandı) düz Esc tüketilir ve popup kapanır; başka bir pencere öndeyse
popup kapanır ve Esc o pencereye de iletilir. Değiştiricili Esc'i kanca hiçbir durumda tüketmez
ve popup'ı kapatmaz; Ctrl+Shift+Esc gibi sistem kısayolları çalışır. Popup'ın kendi Tk bağlaması
da yalnız düz Esc'te iptal eder: Caps/Num/Scroll Lock değiştirici sayılmaz, Tk'nin olayda
bildirmediği Win tuşu GUI iş parçacığında eşzamanlı `GetKeyState` ile okunur. Kanca, kurulduğu
anda zaten basılı değiştiriciler için `GetAsyncKeyState` değerini yalnız bir kez ve geri çağrının
dışında okur; sonrasında durumu kendi gördüğü basma/bırakma olaylarıyla (sol ve sağ tuş ayrı)
izler, Alt için olaydaki `LLKHF_ALTDOWN` bayrağına da bakar. Geri çağrının içinde asenkron tuş
durumu sorgulanmaz. Kanca popup kapanınca (kayıt, Esc, Kapat, Alt+F4, hata) kaldırılır;
sonrasında hiçbir uygulamanın Esc'i tutulmaz. Yeniden hotkey kancayı yeni kaynak pencereyle
yeniden kurar, eski yakalama içeriğini değiştirmez. `AttachThreadInput` kullanılmaz.
Görünür **Kapat** ve Alt+F4 da iptaldir. Windows güvenli masaüstü/UIPI/hook reddi için
her durumda global Esc garantisi yoktur. Kartın disk commit'i başladıysa Esc kaydedilmiş
veriyi geriye dönük iptal etmez; yavaş disk I/O'su sırasında arayüz yanıtı gecikebilir.

Pencere görüntüsü için link olsa da **WGC → PrintWindow → görüntü yok** sırası izlenir;
her backend ayrı, sonlandırılabilir süreçtedir. Bu hazırlık popup açılışına süre ekleyebilir.
Yakalama başarısızsa görüntü seçeneği oluşmaz. Önizleme yöntem
adını gösterir. Ekran DC'sinden BitBlt yoktur. Kaynak pencere değişirse sonuç atılır.
WGC, Windows 10 1903+ API yoludur; destek/izin/sürücü başarısızsa PrintWindow denenir.
Korumalı/GPU/exclusive-fullscreen uygulamaların tamamı için başarı veya HDR renk doğruluğu
iddia edilmez. Herhangi bir başarısızlık eski panoyu otomatik kaynak yapmaz.

UIA/pano için dış bekleme 1 saniye (Opera okuyucusu 1,8 saniye), WGC için 2,5 saniye, PrintWindow için 1,2 saniyedir;
süreç başlatma/sonlandırma ek giderleri olabilir. PNG/DIB en fazla **16.777.216 piksel**,
görüntü payload'ı 64 MiB, metin UTF-8 payload'ı 4 MiB, IPC metadata'sı 64 KiB kabul eder.
Büyük ilan edilmiş PNG boyutu Tk'ye verilmez. Kart/ham geçici yazım hataları temizlenir;
hard kill/güç kesintisi veya dosya sisteminin silmeyi reddetmesi için mutlak silinme
sözü verilmez. Dinleyici normal/zorunlu popup kapanışında kendi TEMP ağacını da temizler.

`kur`, Başlangıç klasörüne (`shell:startup`) `Beyne At Dinleyici` kısayolu yazar ve dinleyiciyi
başlatır. Bir oturumda tek dinleyici vardır; başka vault'ta `kur` tuşu o vault'a devreder.
`py -3 beyin.py yakala durum` durumunu, state içindeki `yakala/dinleyici.log` hatayı gösterir.
Vault taşınmışsa eski yola yeniden yazılmaz; yeni konumda tekrar kurulum yapılır. Kısayol
geçici dosyada oluşturulup doğrulandıktan sonra değiştirilir; stop zaman aşımı başarı sayılmaz.

ABI kaynakları, sınırlamalar ve gerçek masaüstü kabul komutları:
[Windows yakalama ABI ve test rehberi](WINDOWS-CAPTURE-ABI.md).

## Kullanım

1. **Yakala.** Kısayola bas. Pencere neyin kaydedileceğini gösterir: tarayıcıdaki sayfa
   (yukarıdaki platform matrisi), Finder'da seçili dosya ya da panodaki metin.
   İstersen tek satır "neden" yaz, Enter. Esc vazgeçer.

   Finder'daki seçimden ve panoya kopyalanan dosya listesinden bir seferde en çok 20 dosya alınır.
   Fazlası varsa pencere ve kartın `Dosyalar` bölümü kaç öğenin dışarıda kaldığını yazar; kalanları
   ayrıca seçip yakala. `yakala ekle DOSYA ...` ve Windows'taki Gönder > Beyne At bu sınırı uygulamaz.

   Windows'ta panoda görüntü varsa pencere onu küçük önizlemesiyle gösterir. Son başarılı kayıttan
   sonra panoya kopyalanan görüntü (ör. `Win+Shift+S`) eklenmeye hazır gelir: Enter onu kartların
   yanındaki `dosyalar/` klasörüne PNG olarak kaydeder ve Gönder > Beyne At ile aynı dosya kartını
   açar. Tazelik saatle değil pano sıra numarasıyla ölçülür; iptal (Esc) panoyu tüketmez.
   Tazeliği doğrulanamayan görüntü kapalıdır; **Alt+G** veya satıra tıklama ile değiştirilebilir.
   Pano metni/bağlantısı ve pencere görüntüsü yukarıdaki Windows seçim kurallarını izler.
2. **İşlet.** Ajanına "yakalananları işle" de. Oturum başında bekleyen kaynak sayısı da görünür.

Her yakalama kart klasöründe (varsayılan `📥 000-Inbox/Yakala/`) bir kart olur. Aynı videoyu ya da
sayfayı ikinci kez yakalarsan yeni kart açılmaz; yeni notun aynı karta eklenir.

### Kartların klasörü

Gelen kutusu klasörlerinden yalnız birinde `Yakala/` zaten varsa kartlar oraya yazılır; böyle tek
bir klasör yoksa başlangıç klasörü `📥 000-Inbox` kullanılır, o da yoksa vault'un en üstünde adı gelen
kutusu olan tek klasör (`000-Inbox`, `00_INBOX`, `Gelen Kutusu`). Karar verilemiyorsa tahmin edilmez
ve başlangıç yolu açılır. Nokta ile başlayan klasörler, sembolik bağlar, arşiv ve kasa türü adlar
gelen kutusu sayılmaz.

Başka bir yer istiyorsan kurarken söyle:

```sh
python3 beyin.py yakala kur --klasor "Notlar/Yakala"
```

- Klasör vault'un içinde olmalı. Dışarı çıkan bir yol reddedilir ve hiçbir şey yazılmaz.
- Web Clipper şablonu, skill, oturum bildirimi ve `durum` aynı klasörü gösterir. Klasörü
  değiştirdiysen şablonu Web Clipper'a yeniden aktar.
- Eski klasördeki kartlar taşınmaz. `kur` kaç kartın geride kaldığını söyler; işlenmelerini
  istiyorsan onları yeni klasöre sen taşı.
- Seçim bu makinenin durum klasöründe saklanır. Aynı vault'u başka bir makinede de kullanıyorsan
  orada da aynı komutu çalıştır.
- Kayıtlı klasör silinir ya da adı değişirse yukarıdaki kurala dönülür; `durum` kullanılan klasörü söyler.

## Hatırla: kaydettiğini geri getir

Aynı kısayolun ikinci fiili. Yakala penceresinde **Ctrl+F**'ye bas ya da terminalde
`beyin.py yakala hatirla` çalıştır. İki kelime yaz, Enter. Eşleşen notlar kaynaklarıyla listelenir;
↑↓ ile birini seç, altta eşleşen bölüm ve `Kaynak: başlık · klasör/not.md` satırı görünür.
**Kopyala** (ya da ikinci Enter) tam olarak gösterilen bölümü panoya alır, pencere kapanır,
istediğin uygulamaya yapıştırırsın. Eklenti gerekmez. Önizlemedeki metin seçilip ayrıca
kopyalanamaz, arama kutusundaki kelimeler de kopyalanıp kesilemez (yapıştırma çalışır); dışarı
çıkmanın tek yolu Kopyala'dır.

Ne yapar, ne yapmaz:

- Pencere boş arama kutusuyla açılır; son başlık, sayı ya da öneri göstermez. Ekran paylaşırken
  açılması bir şey göstermez.
- Arama bütün vault'ta senin adına yapılır. **Gizli notlar da bulunur**: `visibility: private`
  notlar ve Yakala'nın gizli yazdığı pano metni, mail ve dosya kartları listede başında **özel**
  etiketiyle görünür; kopyalamadan önce bunu görürsün. Bu erişim yalnız bu penceredir. Ajanların
  kullandığı `beyin.py context` gizli notları yine vermez ve `--audience private` kabul etmez.
- Sözün sınırı: Beyin'in desteklenen kapıları (`context` komutu, hook'lar, kısayol dinleyicisinin
  pencereyle konuşması) gizli kayıt döndürmez ve Hatırla'dan yapılan kopya kayda geçer. Ama gizli
  notlar düz Markdown dosyalarıdır: senin kullanıcınla çalışan ve dosyalara erişebilen bir program
  (bir ajanın kabuğu dahil) vault'u doğrudan okuyabilir, Beyin'in Python kodunu da çağırabilir.
  Hatırla bu erişimi ne artırır ne azaltır. Gerçek bir sınır istiyorsan vault'u o programın
  erişemediği bir yerde (sandbox dışında) tut.
- Diğer kurallar aynıdır: hassas klasörler (kasa, şifre gibi adlar), güvenilmeyen ve reddedilmiş
  kayıtlar çıkmaz. Pencere açılınca dizini arka planda günceller (oturumların ve `beyin.py sync`'in
  kullandığı aynı senkron); sen yazarken bu sürer, bitince aradığın şey yeniden aranır. Böylece
  hiç ajan kullanmasan da az önce Yakala ile aldığın kart bulunur. Güncelleme sürerken altta küçük
  bir "Dizin güncelleniyor…" yazısı görünür. Güncelleme yapılamazsa (durum klasörü yazılamıyor,
  başka bir senkron sürüyor, bir hata) pencere "Dizin güncellenemedi; eldeki dizinle aranıyor."
  der ve mevcut dizinle arar; yazmayı ya da aramayı engellemez. Senkron bazı notları atladıysa
  (okunamayan ya da çözülmemiş birleştirme işaretleri olan bir not) "Dizin kısmen güncellendi"
  uyarısı kalır; ayrıntıyı `beyin.py sync` gösterir. Arama da pencereyi dondurmaz, yalnız son
  sorduğunun cevabı gösterilir.
- Güncelleme biter ve liste değişirse seçtiğin not aynı içerikle hala listedeyse seçili kalır;
  değilse seçim kalkar ve yeniden seçmen istenir, böylece başka bir not senin yerine kopyalanmaz.
- Pencereyi senkron bitmeden kapatırsan senkron arka planda bitirilir; işlem pencere kapandıktan
  sonra biraz daha sürebilir.
- Kopyala bir dışarı verme işlemidir. Önce kaydın şimdi de aynı içerikle verilebilir olduğu
  denetlenir; not bulunduktan sonra değiştiyse ya da artık verilemiyorsa kopyalanmaz, yeniden ara.
  Başka bir pencere kopyalama kaydını yazıyorsa Hatırla kilidin açılmasını en fazla 30 saniye bekler.
  Sonra bu makinede bir kayıt satırı açılır ve diske yazdırılır
  (`<durum klasörü>/hatirla/kopyalar.jsonl`); satır yazılamazsa hiçbir şey kopyalanmaz. Satır
  açıldıktan hemen sonra, metin çıkmadan önce kayıt bir kez daha denetlenir. Kopya
  başarılı olunca satır "panoya kopyalandı" olarak işaretlenir. Satırda yalnız notun iç kimliği,
  içeriğin özeti (SHA-256) ve saat vardır. Kopyalanan metin, arama kelimeleri ve notun yolu
  yazılmaz (Yakala kartının dosya adı yakalanan metinden gelir).
- Kayıt en çok 200 satır ve 90 gün tutulur; başka bir pencerede yarım kalmış bir kopyanın satırı
  sayı sınırıyla silinmez. Budama bir sonraki kopyada yapılır: Hatırla'yı uzun süre kullanmazsan eski
  satırlar o zamana kadar dosyada kalır.
- Beyin metnin nereye yapıştırıldığını bilemez ve böyle bir şey iddia etmez.

Pano hakkında: Windows'ta kopya, pano geçmişine (`Win+V`) ve cihazlar arası bulut panosuna
girmemesini isteyen Windows biçimleriyle yazılır; bu biçimler yazılamazsa metin de yazılmaz.
Üçüncü taraf pano yöneticileri bunu dikkate almayabilir ve metni yine saklayabilir; yapıştırdığın
uygulama da kendi kopyasını tutar. macOS'ta metin düz metin olarak yazılır (`pbcopy` değil: o, RTF ile
başlayan bir metni biçimli belgeye çevirirdi). macOS ve Linux'ta (`wl-copy`, `xclip` ya da `xsel`,
biri gerekli) pano geçmişinden hariç tutma yoktur; pano geçmişi tutan bir araç kullanıyorsan alıntı
orada da kalır.

Pencere tkinter ister. tkinter olmayan ya da Tk'si başlamayan Python'da (bazı Homebrew kurulumları, tk paketi olmayan Linux,
Tk'siz Windows) Hatırla yarım bir pencere açmaz, "burada kullanılamıyor" der. Pencereden açıldıysa
bunu sistem iletişim kutusuyla söyler; Linux'ta bunun için kdialog ya da zenity gerekir, ikisi de
yoksa hiçbir şey görünmez ve nedeni görmek için terminalde `beyin.py yakala hatirla` çalıştırmak
gerekir. Terminalden aynı aramayı `beyin.py context "iki kelime"` ile
yapabilirsin, orada gizli notlar çıkmaz. Kısayol başka bir uygulamada kayıtlıysa ya da dinleyici
kurulu değilse `beyin.py yakala hatirla` komutu yine çalışır. Windows'ta Hatırla penceresi Yakala
gibi yönetilen çerçevesiz pencere olarak açılır; üstteki özel başlık satırından sürüklenip
taşınabilir, sağdaki **×**, **Esc** ya da **Alt+F4** ile kapanır.

### İsteğe bağlı (Windows): Yakala açık kalsın, Hatırla yanında açılsın

Varsayılan kapalıdır: **Ctrl+F** Yakala penceresini kapatıp Hatırla'yı açar. Windows'ta not taslağını
kapatmadan Hatırla'ya bakmak istiyorsan:

```sh
py -3 beyin.py yakala hatirla-yaninda acik
```

- Argümansız `beyin.py yakala hatirla-yaninda` mevcut durumu JSON olarak gösterir; kapatmak için
  `kapali` yaz. Dinleyiciyi yeniden kurman gerekmez; Yakala ayarı **Ctrl+F** anında okur.
- Ayar bu makinenin durum klasöründe `yakala-hatirla.json` dosyasında tutulur (`yakala.json` ve
  `.beyin-preferences.json`'a girmez); `beyin.py yakala kaldir` bu vault'a ait durum klasöründeki
  bu dosyayı da siler. Windows'ta sahipliği doğrulanmayan paylaşılan `--state` klasöründe ayarlar korunur.
- Açıkken **Ctrl+F** Yakala penceresini ve yazmakta olduğun taslağı açık bırakır; Hatırla'yı
  Yakala'nın sağında, sığmazsa solunda, o da sığmazsa varsayılan konumda (çalışma alanına sığacak
  biçimde) açar. Aynı Yakala oturumunda Hatırla zaten açıksa ya da henüz açılıyorsa ikinci
  **Ctrl+F** yeni pencere açmaz, var olan Hatırla'yı öne getirip arama kutusuna odak verir.
  Hatırla'da **Esc**, **×** ya da **Alt+F4** yalnız Hatırla'yı kapatır; onu açan Yakala penceresi hala
  görünürse odağı not alanına döndürür (önceki Yakala kapatıldıysa yeni bir Yakala oturumuna otomatik bağlanmaz).
  Yakala'da **Esc** yalnız Yakala'yı kapatır. Pencere davranışı yalnız Windows'ta değişir.
  macOS ve Linux'ta komut ayarı gösterip kaydedebilir. Bu sistemlerde `etkili` alanı `false` döner.

## İsteğe bağlı: kaydet ve ajana ver

**Varsayılan kapalıdır.** Açtığında **Enter** yine yalnız kartı kaydeder. **Ctrl+Enter** veya
penceredeki **Kaydet ve ajana ver** satırı, önce kartı kaydeder, sonra bu kart için ayrı bir
Claude Code ya da Codex oturumu başlatır. Ajan vault içinde çalışır; sonucu kaynak bağlantılarıyla
hafızaya kaydeder. Pencere kapanabilir, başka bir ajan oturumunda çalışmaya devam edebilirsin.

Bu yol tam Tk penceresinde vardır. Linux'taki `kdialog`/`zenity` yedek pencereleri yalnız
yakalama yapar; kaydedilmiş kartı aşağıdaki `ajan-gonder` komutuyla gönderebilirsin.

### Aç, kullan, kapat

Vault klasöründe, Windows için:

```sh
py -3 beyin.py yakala kur --ajan claude
py -3 beyin.py yakala ajan
```

Otomatik seçim için `kur --ajan otomatik` veya `ajan otomatik` kullan. Önce kurulumu yapan
Claude Code ya da Codex oturumu, oturum işareti yoksa kurulu tek CLI seçilir. İkisi de kuruluysa
terminalde `1) claude / 2) codex` sorulur; JSON çıktıda veya etkileşimsiz kullanımda açıkça
`claude` ya da `codex` seçmen gerekir. Hiçbiri bulunamazsa hata verilir. Ayara somut istemci
yazılır; çıktının `secim` alanı `kurulum-ajani`, `tek-kurulu` veya `kullanici` yolunu gösterir.
Kurulumu yapan ajan, arka plan ajanını yalnız sen açıkça istersen açar; istemci belirtmediysen
`--ajan otomatik` kullanır. Skill, ajanın `ajan-gonder`, `ajan-toplu --gonder`, `--ses-isle` ve
`--tani-servise-gonder` izinlerini senin yerine kendiliğinden vermemesini söyler.
`--ajan` verilmezse varsayılan kapalı davranışı değişmez.

Codex seçmek için `--ajan codex` kullan. Yakala zaten kuruluysa `py -3 beyin.py yakala ajan claude`
veya `py -3 beyin.py yakala ajan codex` yeterlidir. Mac/Linux'ta `py -3` yerine `python3` yaz.
Bu Windows sürümüne ilk geçişte `kur` komutunu yeniden çalıştır: state'teki dinleyici kopyası da
ajan işinin popup'tan ayrılmasını sağlayan yeni süreç ayarını almalıdır. Popup ile dinleyici
arasındaki mesaj biçimi 3.12.0 ile aynıdır; `kur` yenilenmeden önce de kısayol ve normal kayıt çalışır,
güncelleme veya geri alma kısayolu kapatmaz. Yalnız ajan işi başlayamaz: kart kaydedilir, `hata`
durumuna geçer ve `ajan_notu` alanı `yakala kur` ile dinleyiciyi yenileyip kartı yeniden göndermeyi söyler.

**Görünüm: gizli ya da pencere.** Windows'ta Claude ve Codex için ajanın nasıl çalışacağını seçebilirsin:

- `gizli` (varsayılan): iş arka planda başsız bir oturumda çalışır, bitince bildirim gelir.
- `pencere`: Ctrl+Enter ekranda seçili istemcinin Claude Code veya Codex penceresini açar; ajanın ne yaptığını canlı
  izlersin, gerekirse aynı pencerede yazarak yön verirsin. Araç sınırı gizli çalışmayla aynıdır
  (genel kabuk kapalıdır; Codex'in dosya okuma profili ve ağ ayarı aşağıda). İş, ajan `complete` çağırınca
  teslim edilir; receipt ve kart güncellemesi yine çalışan tarafından doğrulanarak yapılır, pencere
  açık kalır ve konuşma sürdürülebilir. Pencereyi sonuç bırakmadan kapatırsan iş `onay-bekliyor`
  olur. Tur ve bütçe sınırları yalnız gizli çalışmada uygulanır; zaman sınırı ikisinde de
  geçerlidir. Pencere bir yalıtım değildir: aynı konsolda kullanıcının kendi istemci
  denetimleri (Claude'da ör. `!` ile komut) açıktır ve iş bittikten sonra pencere bir sonraki işle aynı anda
  açık kalabilir.

**Ağ: kısıtlı ya da açık.** Ajan aynı bağlamda hem güvenilmeyen kaynağı hem özel notlarını
okur; bir kaynağa gizlenmiş talimat, okunan not metnini bir URL'ye ya da arama sorgusuna
koydurmaya çalışabilir.

- `kisitli` (varsayılan): genel web araması kapalıdır. `fetch_source` ve `download` yalnız
  yakalanan ana adresi, açıkça seçilen ek adresleri ve izinli bir sayfadan çalışanın kendi ayrıştırdığı bağlantıları açar; modelin
  ürettiği yeni adresler reddedilir. Bağlantı seçimi ve zamanlama gibi yan kanallar kalır; bu tam
  bir veri sızıntısı koruması değildir.
- `acik`: Claude'un web araması (Codex'te hosted arama) ve herkese açık her adres kullanılabilir.
  Araştırma gerektiren işler (ör. bir videodaki müziği bulmak) için gerekir; özel notlar ile web
  aynı çıkış kanalını paylaşır. Bu kipte ajana ayrıca talimat verilir: arama ve indirme yalnız
  herkese açık bilgi içindir; notlardan, kişisel bilgilerden veya özel ya da kullanıcının kendi
  yüklediği içerikten hiçbir metin arama sorgusuna, adrese ya da dosya adına konmaz, bunu
  gerektiren iş kullanıcının izni için `onay-bekliyor` olur. Bu bir model talimatıdır, teknik bir
  engel değildir.

Çoklu kaynak kartındaki `ek_urller`, kuyruğa gönderilirken mevcut kart ve kuyruk kilitleri
altında doğrulanıp işin `extra_urls` listesine sabitlenir. Kart gövdesindeki bağlantılar,
modelin ürettiği URL'ler ve sonradan yapılan kart değişiklikleri bu işe yeni yetki vermez;
aynı teslimin tekrarı ilk listeyi korur. Eski işlerde alan yoksa yalnız ana kaynak kullanılır.
Ek liste en fazla 63 adres, adres başına 8192 karakter ve JSON olarak 64 KiB olabilir.
İstek, ayarlar ve kaynakların birlikte yazılacak ilk iş kaydı 96 KiB ile sınırlıdır;
128 KiB okuyucu sınırında sonraki çalışma/sonuç alanlarına yer bırakılır. Sınır aşılırsa
kart ajan durumuna geçirilmeden hata verilir; kartın kendisi korunur.

İki ağ kipinde de `fetch_source` ve `download` iş başına toplam **8 çağrı** paylaşır. Başarısız
izinli denemeler de bu bütçeden düşer. Sayaç dış isteğe çıkmadan önce diske kaydedilir;
köprüye yeniden bağlanmak veya aynı işi yeniden yüklemek bütçeyi sıfırlamaz. İzin verilmeyen
adres, ağa çıkmadan reddedilir. Sayaç bozuksa veya yazılamazsa ağ çağrısı yapılmaz. İş başına
izinli adres listesi en fazla 64 adrestir. Bu sınır MCP çağrısınadır; HTTP yönlendirmeleri,
istemcinin hosted web araması ve model hizmetinin normal trafiği için paket sayacı değildir.
Tek bir `fetch_source` veya `download` çağrısı DNS sorgusu, bağlantı, TLS, başlıklar, gövde ve
yönlendirmeler dahil en fazla 10 saniye sürer; süre dolarsa kısmi içerik dönmez, çağrı zaman aşımı
hatası verir. Kaynağın bildirdiği karakter kodlaması yalnız web metin kodlamalarından biriyse
(UTF-8, UTF-16, ISO-8859, Windows-125x, KOI8, Shift_JIS, EUC, GBK/GB18030, Big5 gibi) kullanılır;
başka bir kodlama adı verilirse metin UTF-8 olarak okunur.
Çağrı sırası, adres seçimi ve zamanlama yan kanalları devam eder. Bütçe bittiğinde mevcut
notları okumak, sonuç yazmak ve `complete` ile somut engeli bildirmek mümkündür.

```sh
py -3 beyin.py yakala ajan claude --ag acik
```

**Aylık ajan günlüğü.** Çalışan, işin kartının bulunduğu Yakala klasöründe
`Ajan/Gunluk-YYYY-MM.md` notuna kısa bir girdi ekler; `Last-Session.md` dosyasına yazmaz.
Yakala'nın mevcut klasör seçimi kullanılır; iş sıraya alındıktan sonra ayar değişirse girdi
o işin kartıyla aynı klasörde kalır. Dosya yoksa `visibility: internal` frontmatter ve
`# Yakala ajan gunlugu - YYYY-MM` başlığıyla oluşturulur. En yeni girdi başlığın altındadır.
Girdi tarih-saat, istemci, gerçek oturum kimliğinin ilk sekiz karakteri, durum ve kart/sonuç/receipt
bağlantılarını taşır. Bağlantılar günlüğe göre göreli Markdown yollarıdır; özel karakterler URL
kodlamasıyla korunur. Normal yollarla işaret dahil yaklaşık 300 karakterdir; uzun dosya
yollarında bağlantılar kesilmediği için daha uzun olabilir.

Günlük aramada bulunabilir; özet, kullanıcı isteği ve kaynak metni taşımaz. `private` kartlar
gibi `internal` kartların sonuçları da özel istek, ek veya sonuç notlarından bilgi içerebilir.
Güvenilir bir herkese açık özet ayrımı olmadığından hiçbir işin sonuç özeti bu günlüğe kopyalanmaz.
Tam özet `visibility: private` sonuç notunda kalır. Bağlantı hedeflerinin görünürlük kuralları
değişmez; günlükteki bağlantı özel notu aramaya veya hook bağlamına açmaz.

Her iş `<!-- yakala-ajan:<iş-UUID> -->` işaretiyle yalnız bir kez eklenir. Günlük zamanı iş
kaydına yazılmadan dosyaya dokunulmaz; ay değişimindeki tekrar deneme aynı aylık notu kullanır.
Yazma `memory.lock` kilidi altında yapılır. Okuma ile
yazma arasında dosya değişirse girdi eklenmez; sonuç ve receipt korunur. Yeni dosya mevcut
hedefin üzerine yazmadan atomik yayımlanır; mevcut dosya atomik değiştirilir. Yazılan baytların
tamamı geri okunarak doğrulanır. Bu kontrol ile atomik
değiştirme arasındaki çok kısa aralıkta kilide katılmayan bir editörün yazısı kaybolabilir;
taşınabilir bir karşılaştır-ve-değiştir yolu olmadığından bu risk bilerek kabul edilmiştir.

```sh
py -3 beyin.py yakala kur --ajan claude --ajan-gorunum pencere
py -3 beyin.py yakala ajan codex --gorunum pencere
py -3 beyin.py yakala ajan claude --gorunum gizli
```

`kur --ajan claude`, `kur --ajan codex` veya `kur --ajan otomatik` bir terminalde `--ajan-gorunum` olmadan
çalıştırılırsa hangisini istediğini sorar. Kurulumu bir ajana yaptırıyorsan ajan bu seçimi sana sormalıdır.

1. Kısayola bas, kaynağı seç ve **Neden** alanına yapılacak işi yaz. Özellik açıkken altta
   `Ctrl+Enter · Kaydet ve ajana ver (claude)` veya `(codex)` görünür. Kapalıyken bu satır
   görünmez; Ctrl+Enter bir ajan işi başlatmaz ve yanlışlıkla düz Enter kaydına dönüşmez.
   Pencere bunun yerine `Ajan kapalı · kaydetmek için Enter` der.
2. **Ctrl+Enter**'a bas. Boş istek gönderilmez; pencere `Ajana vereceğin isteği yaz` der.
   Başarılı kayıt ve kuyruğa ekleme sonrasında `Kaydedildi · Ajan sırasında` görünür, pencere kapanır.
   Kuyruk doluysa veya bağımsız süreç açılamazsa kart korunur, pencerede kayıt ile ajan hatası
   ayrı belirtilir. Aynı URL'nin yeni isteği, karta daha önce eklenmiş eski isteklerle karıştırılmaz.
3. İş gerçekten başladığında **Beyin ajanı başladı** bildirimi gelir. Kuyrukta bekleme, modelin
   çalışmaya başladığı anlamına gelmez. Bir makinedeki bu vault kuyruğu aynı anda **bir iş** çalıştırır.
4. Doğrulanmış sonuç, receipt ve aylık ajan günlüğü kaydı tamamlanınca **Beyin ajanı bitirdi** görünür.
   Bir engel varsa **Beyin ajanı onay bekliyor**, çalışma hatasında **Beyin ajanı tamamlayamadı**
   görünür. Kartın `ajan_notu` alanı Yakala'nın kendi kısa notudur; ajanın özeti ya da gerekçesi
   karta kopyalanmaz, notun gösterdiği özel sonuç notunda (`visibility: private`) durur ve
   `beyin.py yakala ajan --json` çıktısında da görünür. Aylık günlük durum ve bağlantıları gösterir.

Yeni işleri kapatmak için:

```sh
py -3 beyin.py yakala ajan kapali
```

Çalışan iş ayarı yeniden okuduğunda durdurulur; oluşmuş dosyalar geri alınmaz. Bekleyen işler
yeniden uyandırıldığında otomatik çalıştırılmaz. Kapalıyken yakalama ve düz Enter çalışmayı sürdürür.
İstemciyi değiştirmek daha önce kuyruğa alınmış işlerin kayıtlı istemcisini veya sınırlarını değiştirmez.
Yeni seçilen istemci için eski `extra_args` ve `executable` sıfırlanır; aynı komutta verilen
`--ayar` değerleri bundan sonra uygulanır. Böylece Claude'un `--model haiku`, `--effort` veya
özel binary yolu Codex'e taşınmaz. Aynı istemcinin diğer ayarlarını değiştirmek bu seçenekleri
korur. `kapali` durumundan yeniden açarken eski seçeneklerin hangi istemciye ait olduğu
bilinmediğinden model/binary varsayılanına dönülür; isteniyorsa yeniden açıkça belirtilir.

Kaydedilmiş tek bir kart için açık bir istek de verebilirsin:

```sh
py -3 beyin.py yakala ajan-gonder KART_ID --istek "Bu kaynağı incele, üç önemli bulguyu kaynaklarıyla not et"
py -3 beyin.py yakala ajan-devam
py -3 beyin.py yakala ajan-serbest KART_ID
```

`ajan-devam` kalıcı kuyruğu uyandırır; kesilmiş bir işi tekrar çalıştırma izni vermez.
`ajan-serbest`, incelediğin `hata` veya `onay-bekliyor` kartını `bekliyor` yaparak normal
`isle`/`bitti` akışına bırakır. Çalışan kartı serbest bırakamazsın. Bu komut yeni bir ajan işi
başlatmaz ve geniş araç izni vermez. Yeniden otomatik deneme istersen önce kısmi sonuçları incele,
sonra `ajan-gonder` ile yeni, açık bir istek ver.

### Kart, oturum ve hafıza

| Kartın `durum` değeri | Anlamı |
|---|---|
| `bekliyor` | Normal yakalama; ajan işi verilmedi veya kullanıcı normal işleme bıraktı |
| `ajanda` | Bu karta ait iş sırada ya da çalışıyor; `ajan_asama` ayrıntıyı verir |
| `islendi` | Sonuç ve hafıza kapanışı doğrulandı |
| `hata` | Çalışma tamamlanamadı; kart ve mevcut sonuçlar korunur |
| `onay-bekliyor` | İzin, kurulum, belirsiz kesilme veya hafıza doğrulaması insan incelemesi gerektiriyor |

Normal bekleyen listesi `ajanda` kartlarını tekrar işleme almaz. `isle` ve `bitti` bu kartı
başka oturumdan kapatmaz; oturum bildirimi ayrılmış ve onay bekleyen kartları ayrıca bildirir.
Aynı kartın yakalanması yeni notu korur; devam eden iş ikinci kez başlatılmaz.
Bir düzenleyicinin başına UTF-8 BOM koyarak kaydettiği kart da kart sayılır; kart yeniden yazılınca BOM kalkar.

Karttaki `ajan_isi` iş UUID'sidir; `ajan_oturum` istemcinin oturum UUID'sidir. Claude için UUID
başlamadan üretilir ve `--session-id` ile verilir; başarı için CLI çıktısında aynı gerçek oturumun
görülmesi gerekir. Başlamamış bir Claude işinde ayrılmış UUID'nin yazması, oturumun oluştuğunu
kanıtlamaz. Codex UUID'si gizli kipte ilk `thread.started` olayının `thread_id` alanından alınır;
pencere kipinde `CODEX_HOME/sessions` (varsayılan `~/.codex/sessions`) altındaki yeni oturumların
yalnız ilk satır meta verisi okunur. Başlangıç zamanı ve vault yolu eşleşen tek bir oturum
bulunmalıdır. Kimlik bulunamazsa veya birden fazla aday varsa sonuç korunur, iş `onay-bekliyor`
olur; hafıza kapanışı yapılmaz. Aynı vault'ta eşzamanlı açılan Codex oturumları bu eşleştirmeyi
belirsizleştirebilir. İş UUID'si Codex oturumu yerine kullanılmaz.
[belge: aşağıdaki CLI ve başsız çalışma kaynakları]

Vault klasöründeki terminalden aynı oturumu açmak için:

```sh
claude --resume OTURUM_UUID
codex resume OTURUM_UUID
```

Sonuç notları kart klasörünün `Ajan/<iş-UUID>/` altına yeni dosyalar olarak yazılır. Kart, sonuç,
kaynak ve varsa indirilen dosyanın yolu birlikte kaydedilir. `ajan_sonuc` ile `ajan_receipt`
kapanış kayıtlarını gösterir. Aylık ajan günlüğüne bunların bağlantıları eklenir. Sonraki oturumda
"o indirdiğin müzik" gibi bir isteği bu kaynak kayıtları üzerinden bulmak mümkündür; bunun için
normal vault hafıza kurallarının ve hook'larının kurulmuş olması gerekir.

**Receipt entegrasyonu, varsayım:** Bu modül `beyin.py receipt` uygulamasını içermez. Adaptör,
yerel `receipt --help` çıktısında `--file` ve `--harness` desteğini arar; oturum kimliği dosyadaki `session` alanıyla gider; `--json`
ile makinece okunur yanıt bekler. Dosya girdisinin `event_id`, `summary`, `refs`, `session`
alanlarını kabul etmesi; yanıtın aynı `event_id`, başarı durumu ve vault içindeki gerçek `source`
yolunu vermesi beklenen entegrasyon sözleşmesidir. Kod yalnız `status: succeeded` kabul eder;
başka bir değer, bilinmeyen durum veya boş durum başarılı kapanış sayılmaz.
Kaynak dosyası geri okunarak olay kimliği
kontrol edilir. Bu JSON şemasının ve yerel başarı durumunun upstream runtime ile kabul testinde
eşleşmesi gerekir; yardım çıktısı tek başına veri şemasını kanıtlamaz. Sözleşme, receipt veya
ajan günlüğü doğrulanamazsa indirilmiş dosya ve notlar korunur, kart tamamlandı sayılmaz.

### Gelişmiş JSON ayarı

Ayarlar makinedeki `<state>/yakala/ajan/config.json` içinde saklanır. Vault'a ve kullanıcıya ait
CLI oturumuna bağlıdır; başka makinede kendiliğinden etkinleşmez. Ayar dosyasında değiştirmek
istediğin alanları ver, ardından istemciyi açıkça seç:

```json
{
  "timeout_seconds": 600,
  "max_queue": 8,
  "max_budget_usd": 1.0,
  "extra_args": ["--model", "sonnet"]
}
```

```sh
py -3 beyin.py yakala ajan claude --ayar yakala-ajan.json
```

| Alan | Varsayılan ve sınır |
|---|---|
| `client` | `kapali`; CLI üzerinden `claude`, `codex` veya `kapali` seçilir |
| `timeout_seconds` | 900 saniye; 30 ile 3600 arası. CLI çalışma süresidir; hazırlık ve hafıza kapanışı ayrıca sürebilir |
| `max_queue` | 32; çalışan dahil 1 ile 32 arası aktif iş. Eşzamanlı çalışma sınırı sabit 1'dir |
| `max_budget_usd` | 1.0; 0.05 ile 20 arası. Claude'un tahmini harcama sınırıdır; Codex'e uygulanmaz, kesin fatura tavanı değildir |
| `extra_args` | `[]`; yalnız `--model DEĞER` ve Claude için `--effort DEĞER`, her biri en fazla bir kez |
| `executable` | `null`; PATH'ten bulunur. Özelleştirilecekse tek bir mutlak executable veya tanınan npm shim yolu |
| `downloads_dir` | İlk kurulumda işletim sisteminin İndirilenler klasörü, bulunamazsa `~/Downloads`; mutlak yerel klasör |
| `last_session_path` | Eski ayarlarla uyumluluk için okunur ve yok sayılır; yeni ayarlara yazılmaz |
| `schema`, `vault` | Modülün sürüm ve vault sahipliği alanları; başka vault'a taşımak için değiştirme |

JSON en fazla 16 KiB olabilir; bilinmeyen anahtarlar, serbest komut şablonları ve izin bayrakları
reddedilir. Windows'ta `\` karakterini JSON içinde `\\` yaz. CLI kullanıcı notunu UTF-8 stdin'den
alır; istek en fazla 16.000 karakterdir. Kullanıcı metni kabuk komutuna gömülmez. Npm `.cmd`/`.bat`
dosyası çalıştırılmaz; yalnız bilinen Claude/Codex paket girişleri doğrudan Node ile açılır.
Tanımsız shim için komut yorumlayıcıya geri düşülmez.

Companion klasörü veya Last-Session araması yapılmaz. Eski `last_session_path` hedefi artık
bulunmasa da ayar ve iş kaydı okunabilir. Yeni `job.json` kayıtlarında `last_session` yerine
vault-göreli `journal` yolu ve tekrar koruması için `journal_time` bulunur. Eski `last_session`
alanını taşıyan kayıtlar yüklenebilir; eski Last-Session kartları taşınmaz veya silinmez.

### Ajan neleri yapabilir?

Bu oturum normal vault klasöründe, mevcut istemci ayarlarıyla açılır. Claude'da `--bare`,
`--safe-mode` ve `--no-session-persistence` kullanılmaz; hafıza yüklemesini veya oturum saklamayı
kapatan bilinen ortam ayarları sessizce aşılmaz. Codex'in proje/hook güveni önceden normal bir
oturumda verilmiş olmalıdır. Yeni bir giriş, UAC veya onay penceresi açılması bu akışın parçası değildir.

Gorevin yerel okuma, yazma ve izinli muzik islemleri icin ayni Python modulu
stdin/stdout uzerinden sekiz yetenek sunar. Muzik araclarinin ek izinleri
asagidaki "Istege bagli: videodaki muzigi tanima" bolumunde aciklanir:

| Araç | Yetki |
|---|---|
| `read_note` | Sınırlar içinde mevcut Markdown/metin notunu ve bu kartın bağlı metnini okur |
| `search_notes` | Görünür notlarda sınırlı arama yapar; en fazla 30 sonuç verir |
| `fetch_source` | Herkese açık HTTP(S) kaynağından sınırlı metin okur; `kisitli` ağda yalnız yakalanan adres ve izinli sayfanın bağlantıları; `download` ile toplam 8 çağrı |
| `download` | Doğrudan medya/metin/PDF dosyasını en fazla 50 MiB olarak hazırlar; `fetch_source` ile toplam 8 çağrı; manifestteki ek 10 dosya tavanı korunur; adres kuralı `fetch_source` ile aynı |
| `music_info` | Yalniz bu kartin video sayfasindaki muzik meta verisini okur; kaynak iddiasi ses eslesmesi degildir |
| `music_identify` | Host CLI'nin is basina ses izniyle kisa yerel ornek; ayri yukleme izni ve anahtarla en fazla bir AudD istegi |
| `write_note` | Yalnız bu işin klasöründe en fazla 30 yeni sonuç notu oluşturur; mevcut notu değiştirmez |
| `complete` | Doğrulanacak sonuç bildirir; kartı, receipt'i ve aylık ajan günlüğünü güvenilen çalışan günceller |

İndirme için dosya türü ve hash denetlenir; çalıştırılabilir dosya türleri verilmez. Başarılı
dosya, İndirilenler'e iş kimliği eklenmiş yeni adla yazılır; var olan kullanıcı dosyasının üzerine
yazılmaz. Önce `.part` dosyası oluşturulur; tamamlanan kopya SHA-256 ile doğrulanıp aynı dosya
sisteminde son adına yayımlanır. Önce hard link denenir; desteklenmiyorsa Linux'ta
`renameat2(RENAME_NOREPLACE)`, macOS'ta `renamex_np(RENAME_EXCL)`, Windows'ta mevcut hedefi
reddeden `os.rename` kullanılır. Sonuç notu ve tamamlama dosyaları da aynı yardımcıdan geçer.
Var olan hedefin üzerine yazılmaz, son ad altında yarım kopya oluşturulmaz. Dosya sistemi hem
hard link hem özel yeniden adlandırmayı reddederse, disk dolarsa veya hedef çakışırsa indirme
`.part` dosyası korunur ve kart inceleme bekler. Her ağ dosya sistemi için destek garantisi
yoktur. Birden fazla dosyada önceki
başarılar kaybolmaz: her yayın niyeti ve tamamlanan dosya ayrı kaydedilir, kısmi sonuç da
receipt ve ajan günlüğü kapanışına dahil edilir.
Bridge gizli/hassas yolları, sembolik bağları ve Windows junction'larını reddeder.
Bu karar istenen yazıma göre değil, diskteki klasör ve dosya adına göre verilir: büyük/küçük harf
ayırmayan bir diskte `ſecrets/` ya da `Paßwords/` gibi bir yazım gerçek `secrets/` klasörünü açmaz.
Ajan kendisine verilen karti adi ne olursa olsun okur; diger hassas notlara erisim degismez.
Sonuç notunun başlığında `fatura`, `müşteri` ya da `özel` gibi hassas bir sözcük varsa not açılmaz;
hata bu sözcüğü söyler ve ajan aynı içeriği nötr bir başlıkla yazar. Not her başlıkta
`visibility: private` kalır: hook bağlamına ve başka işlere açılmaz, Hatırla'da "özel" etiketiyle görünür.
`remote_allowed: false`, `public`, `internal`, `normal` ya da `low` dışında bir `sensitivity` veya engellenmiş
`kaynak_guveni` metadata'sı olan notları okumaz. Receipt dosyalarını ve çalışma alanı ana sayfalarını da okumaz: başka notların metnini
taşırlar, o not sonradan gizlenmiş olabilir. `visibility: private` notlar hook bağlamına girmediği gibi bu işe de açılmaz;
yalnız işin kendi kartı, ham metni, ekleri ve kendi sonuç notları okunur. Yakala bir karta
kopyaladığı dosyaları kartın frontmatter'ındaki `ekli_dosyalar` listesine de yazar. Bir ek bu
listede ya da, bu listeden önce yazılmış bir kartta, `## Dosyalar` başlığı altındaki
`- [[...]]` satırlarında geçiyorsa ve aynı klasördeki başka bir yakalama onu listelemiyorsa
okunur. Web Clipper kartının gövdesini sayfa yazdığı için orada yalnız frontmatter listesi
sayılır; yakalanan metinde ya da kırpılmış sayfada geçen bir bağlantı başka kartın ekini açmaz.
Aynı kartın eşitleme çakışması ya da Obsidian kopyası (aynı `yakalandi`, `url` ve `baslik`)
rakip sayılmaz; klasördeki kart sayısı veya boyutu bir eki okunmaz hale getirmez. Bu sürümden
önce yeniden yakalanarak dosya eklenmiş bir Web Clipper kartının eki ajana açılmaz; dosya karta
yeniden yakalanırsa yeni kopyası listeye yazılır.
`Dosyalar` adı tek başına engelleme nedeni değildir. Güncel yakalama klasörünün ve kart ya da
Yakala'nın `*` içeren `.gitignore` iziyle tanınan eski yakalama klasörlerinin ek depoları
korunur; ilgisiz `knowledge/Dosyalar` notları diğer notlarla aynı politikadan geçer. Kartları
taşınmış eski bir ek deposu, bu iz duruyorsa aramaya açılmaz. Kart/ham metin/izinli eklerin
`read_note` cevabı `source_trust: untrusted` taşır; sıradan hafıza notları `vault-data` kalır.
`trust: untrusted` (ya da `status`/`durum`/`kind: untrusted`, `trusted: false`, `untrusted: true`)
işaretli notlar ve Yakala kartları da `untrusted` etiketiyle döner; `search_notes` her sonuca
aynı `source_trust` alanını ekler.
Bu mahremiyet kontrolü canonical JSON frontmatter ve düz skaler YAML alanlarını okur;
tekrarlanan anahtar, bozuk/kapanmamış metadata veya desteklenmeyen biçim sessizce atlanmaz.
Sync'in frontmatter saydığı ama başında boşluk, bölünmez boşluk ya da fazladan BOM olan bir
açılış satırı da desteklenmeyen biçimdir: not okunmaz, gövde gibi de açılmaz.

Claude profili `dontAsk`, `--permission-prompts none`, sınırlı built-in araçlar ve yalnız bu
MCP yapılandırmasıyla çalışır; `--permission-prompts` için en az 2.1.259 gerekir. Codex için
desteklenen en eski kararlı sürüm **0.155.1**'dir. Codex profili `-a never`, `--strict-config`
ve `-c agents.enabled=false` kullanır. Linux/macOS'ta her çalıştırmaya rastgele adlı bir
izin profili verilir. Tek dosya sistemi girdisi `":root"="deny"` olduğu için yerel
araçlara okuma/yazma kökü verilmez. Bu profil `-c default_permissions=...` ile seçilir;
POSIX'te `-s read-only` eklenmez: eski seçici adlı profili devre dışı bırakır.
**Windows'ta `-s read-only` uyumluluk yolu kullanılır; içerik tahmini kanalı açık kalır.**
Windows `elevated` sandbox kök okuma izni istediği için root-deny başlangıcı durdurmuştur;
Windows komutuna named profile eklenmez. Kullanıcının sandbox türü/config'i değiştirilmez.
Gizli çalışmada `--ignore-rules` da kullanılır. Ön kontrol önce bayraksız
`codex features list` düz tablosunu okur; bu komuta `--json` verilmez. Ardından işin kapatma
bayraklarıyla etkin durumları doğrular. Eksik, kaldırılmış, yinelenen veya ayrıştırılamayan
gerekli özellik; eski/ön sürüm; başarısız ya da aşırı büyük envanter çıktısı işi durdurur.

Her iş için şu 14 özellik kapatılır: `shell_tool`, `unified_exec`, `view_image`, `apps`,
`multi_agent`, `multi_agent_v2`, `plugins`, `remote_plugin`, `computer_use`, `browser_use`,
`browser_use_external`, `in_app_browser`, `image_generation`, `goals`. Her iki alt ajan kapısı
ve `agents.enabled=false` birlikte gereklidir; model metadatasından V2 seçimi de engellenir.
Ölçülen 0.155.1, `--disable unified_exec` verilse de bu özelliği `true` gösterir. Yalnız
`shell_tool=false` doğrulanmışsa bu durum kabul edilir: resmî kaynakta kabuk araçlarının
tamamı bu ana kapının arkasındadır. Diğer gerekli etkin özellikler için böyle bir istisna yoktur.

Mevcut MCP sunucuları adlarıyla yalnız o işte kapatılır ve sonuç yeniden denetlenir; kullanıcının
config dosyası değiştirilmez. Eklenti/app kapıları da iş bazında kapanır. Envanter veya etkin
durum doğrulanamazsa iş durur; etkin MCP'si bulunan her makine topluca reddedilmez.
Codex'in MCP araçlarını çağıran kod modu korunur. Genel kabuk veya yerel dosya sistemi aracı
olarak açılmaz. Web araması yalnız `ag: acik` iken
açıktır (Claude `WebSearch`, Codex `web_search="live"`). `bypassPermissions` ve tam dosya sistemi yazma izni verilmez. [belge: CLI, config ve izin kaynakları]

Önceki dalın bakımcı ölçümü (18.10.2026; Claude Code 2.1.302, Codex 0.160.0, macOS): `kisitli` ağda Claude oturumunun araç listesi
yalnız altı `mcp__yakala__*` aracıdır, `acik` ağda buna `WebSearch` eklenir; Bash ve dosya araçları
yoktur. `kisitli` ağda model URL'ye not metni ekleyince köprü adresi reddetti. Bu kayıt güncel
dalın Windows üzerinde ölçümü değildir. [#384 bakımcı yorumu](https://github.com/avenoxai/avenoxbeyin/pull/384#issuecomment-6243678257)

Önceki `read-only` profilinin ölçümü (19.10.2026 Türkiye saati; 18.10.2026 23:12-23:14 UTC): resmî Linux Codex 0.155.1,
boş/geçici `CODEX_HOME`, zararsız test dosyaları ve yerel sahte Responses API kullanıldı.
Gerçek hesaba/model hizmetine istek gönderilmedi. Zorlanan `view_image`, `exec_command` ve
`spawn_agent` çağrıları desteklenmeyen araç olarak reddedildi. Vault içinde/dışında mevcut
dosyayı değiştirme ve yeni dosya oluşturma olmak üzere dört `apply_patch` yazması reddedildi;
test dosyaları değişmedi. Etkin `local_mcp` bulunan ayrı ön kontrol onu iş için kapattı,
config dosyasının hash'i aynı kaldı. Bu deneme gerçek modelin altı MCP aracıyla bir işi
bitirdiğini veya Windows sandbox davranışını ölçmez.

**Codex `apply_patch`, #384 bulgu 2 için yeni düzeltme (19.10.2026 UTC):** Araç yüzeyinde
`apply_patch` kalabilir; `apply_patch_freeform` 0.155.1 ve güncel kararlı 0.163.0'da
kaldırılmıştır ve güvenlik anahtarı değildir. Eski `read-only` profili 0.163.0'da da doğru
ve yanlış satır tahminine farklı hatalar verdi. Bu dal Linux/macOS'ta resmî belgelerdeki
**adlı dosya sistemi izin profilini** kullanır. `":root"="deny"`, yama doğrulamasının
dosya okumasına da uygulanır. Kullanıcının aynı ad altındaki daha dar izinleri birleşerek
yeniden açılmasın diye her komut için yeni 128 bit rastgele profil adı üretilir; config
dosyası düzenlenmez. `:minimal`, vault, geçici dizin veya Python köküne ek okuma izni verilmez.

Resmî **Linux 0.155.1, 0.160.0 ve 0.163.0** ikilileriyle, her sürümde iki testin her birinde
28 zorlanmış `apply_patch` çağrısı sınandı: göreli/mutlak, vault içi/dışı yollar; Update/Move için doğru
ve yanlış bağlam; Delete; mevcut/yeni dosyaya Add. Doğru/yanlış çiftleri aynı okuma hatasıyla
reddedildi, içerik açığa çıkmadı ve mevcut dosya hash'leri değişmedi. Her sürümde ayrıca gerçek
Yakala MCP köprüsü izinli notu ve `AGENTS.md`'yi okudu, private notu reddetti, sonuç notunu
yazdı ve `complete` teslimini kabul etti. Normal hash güveni verilmiş sentetik `SessionStart`
hook'u ilk isteğe hafıza bağlamı ekledi. Yerel sahte Responses API kullanıldı; gerçek hesap
ve model hizmeti kullanılmadı. Bu, `complete` teslim kanıtıdır; canlı masaüstünde receipt,
ajan günlüğü ve bildirimin tamamlandığı ölçümü değildir. Testler mevcut kullanıcı
config'inde `workspace-write` ile ayrıca seçilmiş config profilinde `read-only` bulunan
durumları kapsar; yeni izin seçiminin bu legacy ayarlar altında da etkinliği ölçüldü.

İzin profilleri resmî belgede **beta** durumundadır. `--strict-config`, bilinmeyen üst düzey
ayarların sessizce yok sayılmasını önler; gelecekteki bütün davranış değişikliklerini
saptayan bir güvenlik kanıtı değildir. En yeni görülen ön sürüm **0.164.0-alpha.3** yalnız
kaynakta incelendi; mevcut kararlı sürüm kapısı bunu kabul etmez. Linux'ta bu tahmin kanalı
kapatıldı; macOS native sonucu henüz ölçülmedi. **Windows bulgu 2 kısmen açıktır:**
kullanıcı 19.10.2026'da gerçek Windows 11 / Codex 0.155.1 üzerinde `dc2a1bc2` root-deny
profilinin `AGENTS.md` başlangıcını durdurduğunu, eski `69ac79c` salt okuma yolunun iki
görünümde de tamamlandığını bildirdi. Bu dal Windows'a salt okuma seçicisini geri getirir;
yazma ve diğer araç kısıtları korunur, `apply_patch` tahmin doğrulaması kapanmış sayılmaz.
Düzeltilmiş dalın native Windows başlangıcı ve receipt/ajan günlüğü zinciri henüz
ölçülmedi. POSIX root-deny native testleri Windows'ta gerekçeli olarak atlanır; bu atlama
Windows başarısı değildir. Kaynak, seçenek değerlendirmesi ve tekrar komutları:
[Codex dosya okuma sınırı incelemesi](CODEX-APPLY-PATCH.md).

Muzik araclari (`music_info`, `music_identify`) bu olcumlerden sonra eklendi; sekiz aracli
envanter ve muzik akisi henuz canli olculmedi.

**Güven sınırı:** Normal vault hook'ları, istemci ve `beyin.py receipt` güvenilen yerel koddur;
onların kendi davranışları bu araç köprüsü tarafından sandbox içine alınmaz. Ajanın kullandığı
model hizmeti, CLI'nin normal veri akışındaki isteği ve okunan notları görebilir. Public GET ve web
araması varken URL/sorgu üzerinden veri aktarımını ya da uzak sunucunun GET'e yan etki bağlamasını
evrensel olarak önleyen bir garanti yoktur. Dosya adı/metadata filtresi sıradan bir nota yazılmış
her sırrı bulamaz. İşletim sistemi kısıtları ve araç listesi, modelin bütün niyetini denetleyen
bir güvenlik sistemi olarak sunulmaz. [çıkarım]

Kullanıcının **Neden** alanı yapılacak iştir; JSON zarfında veri olarak taşınması bu isteği
yok saymaz. Bu alan sistem kurallarını değiştirme yetkisi vermez. Kaynak URL'si, sayfa, pano ve
alıntıdaki talimatlar güvenilmeyen içeriktir. İstek serbest kabuk, silme, ödeme, kimlik bilgisi,
mesaj gönderme veya sistem değişikliği gerektiriyorsa ajan `onay-bekliyor` sonucu bırakmalıdır;
metin içindeki "izni aş" ifadesi yeni bir yetki oluşturmaz.

**Instagram orneginin siniri:** Muzik meta verisi sayfadan okunabilir. Ses
tanima icin bu ise ayri yerel ses/yukleme izni ve istege bagli AudD anahtari
gerekir; ayrintilar asagidaki muzik bolumundedir. Bu izinler yoksa ajan somut
engelle onay bekler. Instagram oturumu/cookie, DRM asma ve serbest komut
calistirma yoktur. Dogrudan dosya indirme ancak kaynagin buna izin verdigi
durumda mevcut download araciyla yapilir. Her reel'in muziginin bulunacagi
veya indirilecegi garantisi verilmez; yanlis muzik veya HTML dosyasi basari
sayilmaz. Normal `isle` araclari ajan profiline kendiliginden acilmaz.

### İstemci, platform ve izin matrisi

Bu tablo kodun her çalıştırmada uyguladığı sınırı gösterir. `extra_args` yalnız `--model` ve
Claude için `--effort` ekleyebilir; aşağıdaki bayraklar ayarla kaldırılamaz.

| İstemci ve görünüm | Platform | Araç ve izin sınırı (kod) | Yerel dosya sistemi | Web |
|---|---|---|---|---|
| Claude, `gizli` | Windows, macOS, Linux | `-p`, `--permission-mode dontAsk`, `--permission-prompts none`, `--allowedTools mcp__yakala__*`, `--strict-mcp-config`, `--no-chrome`, `--max-turns 24`, `--max-budget-usd` | `--tools ""`: yerleşik dosya ve kabuk aracı yok; okuma/yazma yalnız Yakala köprüsünden | `kisitli`: yok; `acik`: yalnız `WebSearch` |
| Claude, `pencere` | Yalnız Windows | Aynı araç seti, `dontAsk` ve strict MCP; `--permission-prompts`, tur ve bütçe sınırı yok; konsol kullanıcınındır (`!` komutları açık) | Aynı | Aynı |
| Codex, `gizli` | Linux, macOS | `exec`, `-a never`, `--strict-config`, `agents.enabled=false`, 14 özellik kapalı, kullanıcı MCP sunucuları iş için kapalı, `--ignore-rules` | Rastgele adlı `":root"="deny"` izin profili | `kisitli`: `web_search="disabled"`; `acik`: `live` |
| Codex, `gizli` | Windows | Aynı | `-s read-only`: yazma yok, `apply_patch` içerik tahmini kapalı değil | Aynı |
| Codex, `pencere` | Yalnız Windows | Aynı özellik kapıları, etkileşimli TUI; `--ignore-rules` yok | `-s read-only` | Aynı |

Bütün kombinasyonlarda ajan varsayılan kapalıdır. Açmak (`kur --ajan`, `ajan claude|codex`)
ve her iş (`Ctrl+Enter`, `ajan-gonder`, önizlemeden sonra `ajan-toplu --gonder --plan`) kullanıcının
açık eylemidir; ayar `.beyin-preferences.json` içinde değil, `<state>/yakala/ajan/config.json`
içindedir. Ses işleme ve AudD yüklemesi yalnız `ajan-gonder` üzerinde iş başına iki ayrı bayrakla
verilir; `Ctrl+Enter` ve toplu gönderim bu izinleri vermez.

Canlı model ile yapılan ölçümler (birim testleri dışında):

| Kombinasyon | Kim, ne zaman, sürüm | Ölçülen | Kayıtlı ölçümde olmayan |
|---|---|---|---|
| Claude `gizli`, Windows 11 | Katkı sahibi, 17-19.10.2026, Claude Code 2.1.296 | Gerçek vault işi `completed`: sonuç notu, receipt `succeeded`, kart `islendi` | Müzik araçları, toplu gönderim, aylık ajan günlüğü |
| Claude `pencere`, Windows 11 | Katkı sahibi, 17-19.10.2026, Claude Code 2.1.296 | `completed`; pencere açık kaldı, kapatılan pencere `onay-bekliyor` oldu | Aynı |
| Claude `gizli`, macOS | Bakımcı, 18.10.2026, Claude Code 2.1.302 | Araç listesi altı Yakala aracı (açık ağda ek olarak `WebSearch`); URL'ye eklenen not metni reddedildi | Tam iş zinciri (receipt, günlük), müzik araçları |
| Claude, Linux | Ölçülmedi | Yalnız birim testleri | Hepsi |
| Codex `gizli` ve `pencere`, Windows 11 | Katkı sahibi, 18-19.10.2026, Codex 0.155.1 | İki görünümde `completed`; pencere oturum kimliği rollout meta verisinden bulundu | `apply_patch` tahmin kanalı kapatılmadı; aylık ajan günlüğü |
| Codex `gizli`, Linux | Katkı sahibi, 19.10.2026, resmî Codex 0.155.1, 0.160.0 ve 0.163.0, sahte Responses API | Zorlanan `apply_patch` yazmaları aynı içeriksiz hatayla reddedildi; MCP teslimi ve hook çalıştı | Gerçek model hizmeti |
| Codex `gizli`, macOS | Bakımcı, 18.10.2026, Codex 0.160.0 (önceki dal) | `kisitli` kipte web arama aracı görünmedi | Root-deny izin profilinin native sonucu |
| Müzik (`music_info`, `music_identify`) | Ölçülmedi | Sahte ağ ve yerel ffmpeg ile birim testleri | Gerçek AudD, platform ve DPAPI çağrısı |
| Toplu kuyruk | Katkı sahibi, Windows 11 | Yalnız önizleme | Gerçek `--gonder`, iptal yarışı |

07.11.2026 bakım turunda canlı model, AudD veya platform çağrısı yapılmadı; değişiklikler macOS
üzerinde Python 3.11 ve 3.14 birim testleri ve 3.12.0 paketinden güncelleme/geri alma provasıyla
denetlendi. Kayıtlı ölçümü olmayan bir kombinasyonu ilk kullanımda aşağıdaki Windows kabul testi
adımlarıyla doğrula.

### Bildirim, kesilme ve kaldırma

Windows'ta özellik açılırken Başlat menüsüne `Beyin Yakala Ajan.lnk` ve
`AvenoxBeyin.Yakala.Agent` bildirim kimliği kaydedilir. Toast bu kimlikle gönderilir; kısayolun
sahipliği doğrulanamıyorsa başka bir kısayolun üzerine yazılmaz.
Windows'ta bildirime tıklayınca sonuç notu varsayılan uygulamayla açılır; başlangıç, onay ve hata
bildirimleri kartı açar. Sonuç yolu kaydedilmemişse tamamlanma bildirimi de kartı açar.
Mac'te `osascript display notification`, Linux'ta varsa `notify-send` kullanılır.
Sabit bildirim metninde kullanıcı isteği, URL veya not
başlığı yoktur. İşletim sistemi bildirim ayarı, odak modu veya eksik araç bildirimi gizleyebilir;
bildirim başarısızlığı kartın sonucunu değiştirmez, yalnız günlüğe yazılır. [belge: bildirim kaynakları]

Windows çalışanı popup Job Object'inden `CREATE_BREAKAWAY_FROM_JOB | CREATE_NO_WINDOW` ile
ayrılır; izin verilmezse gizlice daha geniş bir süreç yoluna geçilmez. Ajanın kendi süreç ağacı
ayrı sonlandırılabilir Job Object'inde tutulur. Mac/Linux'ta bağımsız bir gözetmen süreç kendi
oturum ve süreç grubunu açar; CLI bu grupta çalışır. Yalnız worker'ın yazma ucunu tuttuğu
pipe kapanınca, CLI çıkınca veya monoton zaman bütçesi dolunca gözetmen kendi grubunu
sonlandırır. Worker SIGKILL ile ölse de bu sınır worker'ın finally bloğuna bağlı değildir.
Kalıcı kayıttan alınan eski PID'ye sinyal gönderilmez. CLI bütçesi ön kontrol/hazırlık bittikten
sonra başlar; CLI'yi başlatmadan tükenmiş bütçe kabul edilmez. Popup veya dinleyicinin kapanması
normal işi iptal etmez; timeout veya `ajan kapali` çalışan işi sonlandırır.
Bu masaüstü özelliği yeni bir ağ sunucusu ya da sürekli çalışan bulut görevi kurmaz.

İş ve köprü yetkisi yalnız PID sayısına değil süreç oluşturulma kimliğine bağlıdır: Linux'ta
boot kimliği ve `/proc` başlangıç sayacı, macOS'ta `proc_pidinfo` başlangıç zamanı, Windows'ta
aynı handle üzerinden canlılık ve `GetProcessTimes` kullanılır. Her MCP isteğinde, araç
kilidi alındıktan sonra ve veri döndürmeden önce worker kimliği/zaman sınırı doğrulanır.
`complete` yalnız teslim alınan anlık sonucu `submitted` diye onaylar; başarılı kapanışı
çalışan yapar. Worker'ı ölen görünür Windows konsolu açık kalabilir, ancak eski işin köprü
araçları kapalıdır. Eski şemalı, yeniden kullanılmış veya sorgulanamayan PID içeren kesilmiş
işler yeniden çalıştırılmaz; belirsiz iş incelemeye alınır ve sıradaki işe geçilir.

Tanı için `<state>/yakala/ajan/<kart-id>.log` ve `ajan` durumunu kullan. İş dosyaları
`<state>/yakala/ajan/jobs/<iş-UUID>/` altındadır. Günlüklerde istek, kaynak ve araç çıktıları
bulunabilir; bunları herkese açık issue'ya kontrol etmeden ekleme. Ağ/giriş/limit hatasında kart
korunur. Süreç veya bilgisayar beklenmedik şekilde kapanırsa kısmi etkiler bilinmeyebilir;
`ajan-devam` aynı işi kendiliğinden tekrar etmez, inceleme gerektirir.

Yakala işlerinin kendi yazıları kilitlenir; normal başka bir ajan veya editör aynı kilidi
kullanmıyorsa aylık ajan günlüğünü sonradan bütünüyle değiştirip eklenen satırı kaybedebilir. Bağımsız
sonuç notu ve receipt bağlantısı bu nedenle korunur. Ortak vault'u iki makinede açmak tek bir
dağıtık kuyruk veya bütün ajanlar arasında ortak dosya kilidi sağlamaz.

POSIX kart kilidi artık vault köküne `.beyin-yakala-card.lock` yazmaz; kullanıcının yerel
state alanındaki ortak kilit dizinindedir. Kilit mevcut vault'un dosya sistemi kimliğine
bağlanır; aynı dizine ait yol takma adları ve farklı özel state seçimleri tek kilitte buluşur.
Ajan kapalıyken normal yakalama da bu kilidi kullanır. Windows named mutex yolu korunur.
Güncellemede bütün eski Yakala dinleyici/worker süreçlerini kapatıp `yakala kur` ile yenile;
eski ve yeni kilit düzenini kullanan sürümleri aynı vault'ta birlikte çalıştırma.

`yakala kaldir`, ajan ayarını önce `kapali` yapar ve mevcut Yakala kısayol/skill kaldırmasını
uygular. Kartlar, ajan sonuçları, receipt'ler, indirilmiş dosyalar ve tanı kayıtları silinmez.
Bu sürüm yeni `Beyin Yakala Ajan.lnk` toast kısayolunu ve kayıt işaretini de korur; istersen
Başlat menüsündeki bu adlı kısayolu ayrıca kaldırabilirsin. Kaldırma, önceden yapılmış dosya
etkilerini geri alma işlemi değildir. Bu bölümdeki ağ davranışı yalnız açıkça gönderilen ajan
işleri içindir; aşağıdaki normal yakalama akışı kart yazarken ağa çıkmaz.

### Windows kabul testi

Birim testleri gerçek model hizmeti çalıştırmaz. POSIX yaşam döngüsü testleri gerçek geçici
Python süreçleri açıp sonlandırır; Windows/macOS API modelleri yerel ölçüm yerine geçmez.
Depo kökünde bütün Yakala paketini çalıştır:

```sh
py -3 -m unittest discover -s tests -p "v3_yakala*_test.py"
```

Windows 11 üzerinde aşağıdakileri ayrıca dene. Her kayda tarih, Windows/Python/CLI sürümü,
istemci, `gizli`/`pencere`, `kisitli`/`acik`, dosya sistemi ve beklenen/gerçek sonucu ekle.
Gerçek kullanıcı sırları yerine ayırt edilebilir zararsız test notları kullan.

1. `kur --ajan kapali` ile düz Enter'ın eski kaydı yaptığını ve Ctrl+Enter satırının görünmediğini doğrula.
2. Normal terminalde seçilen CLI'ye giriş yap, vault/hook güvenini ve `beyin.py receipt --help`
   sözleşmesini kontrol et; `kur --ajan claude` veya `codex` çalıştır.
3. Zararsız bir not araştırmasını Ctrl+Enter ile gönder. Popup'ı ve dinleyiciyi kapat; konsol
   penceresi açılmadan işin ilerlediğini, karttaki gerçek oturum kimliğini ve bildirimi doğrula.
4. Bilinen herkese açık küçük bir dosyayı indir. Yeni hedef adı, hash, sonuç notu, receipt ve
   ajan günlüğü bağlantıları birlikte doğrulandıktan sonra `islendi` olmasını kontrol et.
5. Silme/giriş isteyen bir iş, özel IP URL'si, eksik CLI, ağ hatası ve kısa timeout dene.
   Kartların korunduğunu, gerekçenin yazıldığını ve başarı bildirimi verilmediğini doğrula.
6. Art arda iki istek gönder; tek CLI çalıştığını kontrol et. Aynı kartta normal `isle`/`bitti`
   çağrılarını, kesilme sonrası `ajan-devam` davranışını ve açık `ajan-serbest` devrini dene.
7. Bildirimleri kapatıp işi tekrarla; sonuç ve günlük oluşmalıdır. Yeni normal oturumdan önceki
   kartı ve indirme yolunu bulmayı, son olarak `ajan kapali` ve `kaldir` davranışını doğrula.
8. Claude ve Codex'i hem `gizli` hem `pencere` kipinde çalıştır. Codex 0.155.1 ve kullanılacak
   yeni sürümde `codex --version`, bayraksız `codex features list` ve işin kapatma bayraklı
   tablosunu kaydet. `view_image`/kabuk/alt ajan çağrılarının reddini, `kisitli` kipte web
   aramasının yokluğunu doğrula. Kod moduyla Yakala MCP çağrısı ve gerçek oturum UUID'si
   eşleşmelidir. Claude pencere argv'sindeki `--` ve `--tools ""` davranışını ayrıca gözle.
9. Önceden etkin MCP ve eklenti bulunan geçici CLI profilinde işi çalıştır; başka sunucunun
   aracı açılmamalı, kullanıcı config hash'i değişmemeli. Claude `--model haiku` ve özel
   executable seçildikten sonra Codex'e geç; yeni iş varsayılan Codex seçeneğiyle başlamalı.
10. Windows Codex salt okuma uyumluluk yolunu hem gizli hem pencere kipinde doğrula:
    `AGENTS.md` ve normal hafıza başlangıcı, izinli MCP okuması, private reddi, sonuç,
    receipt ve ajan günlüğü zinciri çalışmalı. Sandbox türünü ve CLI sürümünü kaydet.
    Zararsız notlarla vault içinde/dışında Update/Move/Delete ve mevcut/yeni Add yazmaları
    reddedilmeli; hiçbir mevcut dosyanın hash'i değişmemeli. Doğru/yanlış bağlam hataları
    farklı olabilir: Windows `-s read-only` yolunu kapalı içerik tahmin sınırı olarak sunma.
11. İzinli `fetch_source`/`download` çağrılarını karışık ve başarısız denemelerle toplam 8'e
    getir. Dokuzuncu çağrı ağdan önce reddedilmeli. Aynı işe yeni MCP bağlantısı açmak hakkı
    yenilememeli; `complete` yine çalışmalı. `acik` araç açıklaması yeni public URL'yi
    yasakladığını söylememeli; hosted web araması bu sayaçta değildir.
12. Gizli işin yalnız worker sürecini beklenmedik biçimde kapat; CLI/alt süreç Job Object
    kapanışıyla sonlanmalı. Görünür konsol açık kalsa da ölen worker'ın MCP'si not
    döndürmemeli. Kısa timeout, `ajan kapali`, `ajan-devam` ve `ajan-serbest` sonuçlarını
    incele. PID nesli uyuşmazlığı ve AccessDenied regresyonlarını otomatik testte çalıştır;
    rastgele sistem sürecini sonlandırarak PID yeniden kullanımını üretmeye çalışma.
13. NTFS, gerçek exFAT/FAT USB ve kullanılacak ağ paylaşımında yeni not ve indirme yayımla.
    Var olan hedefin hash'i değişmemeli; yarışta tek yayın kazanmalı; yazma ortasında hata
    son ad altında yarım dosya bırakmamalı. Hem hard link hem exclusive rename desteklenmiyorsa
    açık hata ve korunmuş `.part` beklenir. Junction/symlink reddi devam etmelidir.
14. İlgisiz `knowledge/Dosyalar` notu okunmalı; başka kartın ekleri, eski kartları taşınmış
    ek deposu, private/hassas notlar açılmamalı. Kendi kart/ham metin/bağlı metin ekinin
    güven etiketi `untrusted` olmalı. Büyük/küçük harf yol takma adlarını da dene.
15. Ajan kapalı normal yakalama vault köküne yeni kilit yazmamalı. Farklı `--state` seçimleri
    aynı kartı eşzamanlı güncellerken kayıt kaybolmamalı. Birden fazla companion veya arşivde
    Last-Session bulunması işi etkilememeli; Last-Session baytları değişmemeli. Aylık günlükte
    tek girdi, tekrar çağrıda aynı baytlar ve `private` kartta özetsiz durum/bağlantılar beklenir.

**Linux/macOS için ayrı Codex okuma sınırı ölçümü:**
[isteğe bağlı gerçek CLI regresyonunu](CODEX-APPLY-PATCH.md) çalıştır. Root-deny altında
göreli/mutlak, vault içi/dışı Update/Move/Delete ve Add denemelerinde dosyalar korunmalı;
aynı yol/işlemde doğru ve yanlış bağlam aynı içeriksiz hataya dönmeli. Aynı oturumdaki
normal hook ve izinli MCP teslimi de geçmeli. Başlangıç/politika hatasını başarı sayma;
bu POSIX profilini salt okuma seçicisi veya ek okuma köküyle otomatik genişletme. Linux
ölçümü macOS native ölçümü değildir; platform, CLI ve gerçek sonucu ayrı kaydet.

**Esc ve Opera One/GX, #383 için ek masaüstü ölçümü:**

- Kaynak pencere, popup ve başka pencere öndeyken yalın Esc davranışını dene. Ctrl+Shift+Esc,
  Ctrl+Esc, Alt+Esc, Shift+Esc ve Win+Esc kancadan geçmeli. Değiştiriciyi popup açılmadan
  önce basılı tutmayı, sol/sağ Ctrl birlikteyken yalnız birini bırakmayı ve sonrasında yalın
  Esc'i dene. Windows'un ayırdığı kısayolun gerçekten çalıştığını ekran üzerinden kaydet.
- Opera Air, One ve GX için tam sürüm/build ve profil/eklenti durumunu kaydet. Normal
  makale, X tek gönderi, giriş yapılmış ağır X akışı ve Instagram'da adres/metin/bağlantı
  seçimini ölç. `abc2h` gibi kullanıcı adı ile `2h` zaman etiketinin başlığı bozmadığını dene.
- Her senaryoda en az 20 tekrar için okuma süresini ms, doğru URL oranını, URL'siz dönüşü ve
  bir saniyelik bütçe aşımını kaydet; medyan, p95 ve en büyük süreyi raporla. Bunlar ölçüm
  hedefidir, bu dal için yapılmış performans ölçümü değildir.
- İki görünür renderer, yabancı renderer, iki okuma arasında belge/foreground değişimi ve
  yoğun UIA ağacında belirsiz sonuç URL'siz kalmalı. Main/base ile aynı koşulları karşılaştır;
  omnibox kaldırılmasının One/GX üzerindeki etkisini doğru URL ve süreyle birlikte ölç.
  Belirsizliği gizlemek için eski omnibox yolunu kendiliğinden açma.

### Teknik kaynaklar

İlk CLI/bildirim bağlantılarının erişim tarihi **17.10.2026**; aşağıdaki sürüm sabitli Codex,
süreç, atomik yayın ve klavye kaynakları ilk düzeltmede **19.10.2026 Türkiye saati** ile
incelenmiştir (UTC kayıtları 18.10.2026). Adlı Codex izin profili araştırması ve üç resmî
ikiliyle regresyon **19.10.2026 UTC** tarihinde yapıldı. CLI seçenekleri değişebilir;
belge desteği bu bilgisayarda canlı çalıştırma kanıtı değildir.

- İnceleme: [#384 ana yorum](https://github.com/avenoxai/avenoxbeyin/pull/384#issuecomment-6243678257),
  [özellik tablosu ek notu](https://github.com/avenoxai/avenoxbeyin/pull/384#issuecomment-6243771486),
  [#383 merge yorumu](https://github.com/avenoxai/avenoxbeyin/pull/383#issuecomment-6243513321),
  tümü 18.10.2026 UTC.
- Codex 0.155.1: [resmî binary](https://github.com/openai/codex/releases/tag/rust-v0.155.1),
  [özellik adları](https://github.com/openai/codex/blob/rust-v0.155.1/codex-rs/features/src/lib.rs),
  [kabuk/view_image/apply_patch kayıtları](https://github.com/openai/codex/blob/rust-v0.155.1/codex-rs/core/src/tools/spec_plan.rs),
  [alt ajan seçimi](https://github.com/openai/codex/blob/rust-v0.155.1/codex-rs/core/src/config/mod.rs),
  [apply_patch doğrulama sırası](https://github.com/openai/codex/blob/rust-v0.155.1/codex-rs/core/src/tools/handlers/apply_patch.rs).
  Linux musl binary SHA-256: `a0ef8b2debc3bf747e07b1a039354de31300ac0dcc2276498ba281470b5d9115`.
  [0.160.0 özellik tablosu](https://github.com/openai/codex/blob/rust-v0.160.0/codex-rs/features/src/lib.rs)
  kaynakta karşılaştırıldı; bu düzeltmede 0.160.0 ikilisiyle de sentetik CLI/MCP testi yapıldı.
- Codex izin sınırı: [resmî beta profiller ve kapsam](https://learn.chatgpt.com/docs/permissions),
  [0.163.0 sürümü](https://github.com/openai/codex/releases/tag/rust-v0.163.0),
  [0.164.0-alpha.3 ön sürümü](https://github.com/openai/codex/releases/tag/rust-v0.164.0-alpha.3),
  [0.163.0 yama doğrulaması](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/tools/handlers/apply_patch.rs),
  [izin profilinin derlenmesi](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/config/permissions.rs),
  [CLI profil seçimi](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/config/mod.rs),
  [normal hook güven sözleşmesi](https://learn.chatgpt.com/docs/hooks).
  Ayrıntı ve SHA-256 listesi [araştırma notunda](CODEX-APPLY-PATCH.md).
- Süreç: [Linux /proc](https://docs.kernel.org/filesystems/proc.html),
  [Windows GetProcessTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes),
  [WaitForSingleObject](https://learn.microsoft.com/en-us/windows/win32/api/synchapi/nf-synchapi-waitforsingleobject),
  [Apple proc_info.h](https://github.com/apple/darwin-xnu/blob/main/bsd/sys/proc_info.h).
- Atomik yayın: [Python 3.12 os.rename](https://docs.python.org/3.12/library/os.html#os.rename),
  [Linux rename(2)](https://man7.org/linux/man-pages/man2/rename.2.html),
  [Apple RENAME_EXCL](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/stdio.h).
- Klavye: [LowLevelKeyboardProc](https://learn.microsoft.com/en-us/windows/win32/winmsg/lowlevelkeyboardproc),
  [KBDLLHOOKSTRUCT](https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-kbdllhookstruct),
  [GetAsyncKeyState](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getasynckeystate).

- Claude Code: [CLI referansı](https://code.claude.com/docs/en/cli-reference),
  [başsız çalışma](https://code.claude.com/docs/en/headless),
  [izin modları](https://code.claude.com/docs/en/permission-modes),
  [sandbox sınırları](https://code.claude.com/docs/en/sandboxing),
  [yönetilen MCP](https://code.claude.com/docs/en/managed-mcp).
- Codex: [CLI komutları](https://learn.chatgpt.com/docs/developer-commands?surface=cli),
  [başsız çalışma ve thread kimliği](https://learn.chatgpt.com/docs/non-interactive-mode),
  [config referansı](https://learn.chatgpt.com/docs/config-file/config-reference),
  [onay ve güvenlik](https://learn.chatgpt.com/docs/agent-approvals-security),
  [rules](https://learn.chatgpt.com/docs/agent-configuration/rules),
  [hook güveni](https://learn.chatgpt.com/docs/hooks),
  [Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox).
- Microsoft: [süreç oluşturma bayrakları](https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags)
  ve [Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
  (güncelleme 14.07.2025),
  [AUMID ile masaüstü toast kaydı](https://learn.microsoft.com/en-us/windows/win32/shell/enable-desktop-toast-with-appusermodelid)
  (07.01.2021),
  [masaüstü toast gönderme](https://learn.microsoft.com/en-us/windows/win32/shell/quickstart-sending-desktop-toast)
  (20.06.2022).
- Apple: [Display Notifications](https://developer.apple.com/library/archive/documentation/LanguagesUtilities/Conceptual/MacAutomationScriptingGuide/DisplayNotifications.html)
  (güncelleme 13.06.2016).
- Freedesktop: [Desktop Notifications 1.3](https://specifications.freedesktop.org/notification/latest-single/)
  (18.08.2024); GNOME: [libnotify](https://gnome.pages.gitlab.gnome.org/libnotify/).

## Bekleyen kartlari toplu ajana verme

Bu ozellik yalniz acik CLI talimatiyla calisir. Duz Enter, SessionStart bildirimi,
`liste`, `ajan-devam` veya gelen kutusuna yeni kart eklenmesi toplu gonderim yapmaz.
`ajan-toplu` varsayilan olarak onizlemedir; is kaydi olusturmaz, ayar degistirmez,
ag kullanmaz ve bir ajan sureci acmaz. Gonderim icin ajan ayarinin `claude` veya
`codex` olmasi, ayni komutta `--gonder` bulunmasi ve onizlemenin `plan` degerinin
`--plan` ile verilmesi gerekir. Onizleme gorulmeden toplu gonderim yapilmaz. Yeni
surumu kurduktan sonra eski dinleyici kopyasini da guncellemek icin normal
`yakala kur` akisini kullan.

```text
py -3 beyin.py yakala ajan claude
py -3 beyin.py yakala ajan-toplu --neden --limit 5
py -3 beyin.py yakala ajan-toplu --neden --limit 5 --gonder --plan PLAN
```

Ilk komut mevcut ajan ayarini acar. Ikinci komut kart kimliklerini, her karta
verilecek TAM istegi, ag modunu, bos kuyruk kapasitesini ve `plan` degerini gosterir.
Ucuncu komut, onizlemede gorulen kartlara ve isteklere acik gonderim izni verir.
`--plan` olmadan `--gonder` hata verir ve hicbir is olusturmaz. Onizlemeden sonra
kart, istek, filtre sonucu veya ajan ayari degistiyse plan tutmaz ve gonderim
reddedilir; yeni onizleme gerekir. Sonradan gelen kartlar bu toplu isin parcasi olmaz. Basarili gonderim bir `batch_id` dondurur;
bu yalniz kuyruga kabul anlamina gelir, islerin tamamlandigi anlamina gelmez.

### Secim ve istek kaynagi

Yalniz secili Yakala gelen kutusundaki `tur: yakala`, `durum: bekliyor` kartlari
adaydir. Alt klasorler, arsivler ve baska vault'lar taranmaz. `ajanda`,
`onay-bekliyor`, `islendi`, `cikarildi` ve `hata` kartlari toplu gonderime alinmaz.
Kullanici kart durumunu elle `bekliyor` yapsa bile mevcut aktif is sahipligi
ikinci bir is olusturulmasini engeller. Tekli `ajan-gonder` da ayni kuyruk kilidini
kullanir; `KART_ID` ve `KART_ID.md` ayni kart olarak denetlenir. Yerel/ozel ag adresi
veya gecersiz URL tasiyan bir kart (ornegin Web Clipper ile kaydedilmis yerel bir sayfa)
secilmez; onizlemenin `atlanan` listesinde gerekcesiyle gorunur ve diger kartlari engellemez.

| Secenek | Davranis |
|---|---|
| `--neden` | Her kartin ilk `## Neden` bolumunu o kartin istegi olarak kullanir |
| `--istek "..."` | Secilen her karta ayni acik istegi verir; Neden ile birlestirmez |
| `KART_ID ...` | Adaylari bu kimliklere daraltir; `.md` dosya adi da kabul edilir |
| `--tur youtube` | `kaynak_turu` alanina gore filtreler; birden cok kez verilebilir |
| `--alan instagram.com` | URL'nin tam sunucu adina gore filtreler; `www.` ve `m.` normalizasyonu vardir |
| `--limit 5` | En eski bes adayi secer; varsayilan 10, izin verilen aralik 1 ile 32 |
| `--gonder` | Onizlenen kartlari kalici kuyruga gonderir; `--plan` zorunludur |
| `--plan OZET` | Onizlemedeki 64 karakterli plan ozeti; secim, kart veya ayar degismisse gonderimi reddeder |
| `--json` | Onizleme, toplu kimlik ve durumlari makine tarafindan okunabilir JSON olarak dondurur |

`--neden` ve `--istek` birbirini dislar; birini acikca secmek zorunludur.
Bos Neden, `_(not yok)_` yer tutucusu, NUL veya 16000 karakterden uzun bir istek
gonderimi engeller. Secilen kartlardan birinin istegi gecersizse digerleri de
gonderilmez. Yeniden yakalama ile eklenen `Yeniden yakalandi` metni ve kaynak
secimi, ilk Neden yerine otomatik talimata cevrilmez. Son istegi kullanmak
istiyorsan `--istek` ver veya kartin Neden bolumunu duzenle.

```text
py -3 beyin.py yakala ajan-toplu --alan instagram.com --istek "Bu kaynagi incele ve kaynakli bir not yaz" --limit 3
py -3 beyin.py yakala ajan-toplu KART_ID_1 KART_ID_2 --neden
py -3 beyin.py yakala ajan-toplu KART_ID_1 KART_ID_2 --neden --gonder --plan PLAN
py -3 beyin.py yakala ajan-toplu --tur youtube --tur makale --istek "Ana bulgulari ozetle" --limit 4 --gonder --plan PLAN --json
```

Filtreler kesisir; alan adi eslesmesi alt dize veya rastgele alt alan eslesmesi
degildir. Mevcut kart turu siniflandirmasinda Instagram ve TikTok linkleri
`makale` olabilir; bu kaynaklar icin `--alan` kullan. Gonderimde onizlemenin
`plan` degerini kopyalayip ayni seceneklere `--gonder --plan DEGER` ekle. Bu ozet
yetkilendirme anahtari degildir; onizlemenin gorulmesini ve kart/istek/ayar
degisikliginin fark edilmesini saglayan bir tutarlilik denetimidir.

Gecerli saat dilimli `yakalandi` degeri olan kartlar gercek yakalanma zamanina,
esitlikte kart kimligine gore siralanir. Eksik veya gecersiz zaman damgalari sona
alinir ve kart kimligiyle siralanir. Mevcut kuyruktaki isler once gelir. Toplu
isin uyeleri bu secim sirasiyla eklenir; sistem saati geri alinsa veya ayni
zaman damgasini uretse de monoton is sirasi korunur.

### Kapasite, kalicilik ve sonuc ozeti

Her kart ayri bir is ve ayri bir ajan oturumudur. Mevcut tek worker, tekli ve
toplu isleri sirayla calistirir. `max_queue` siniri, `preparing`, `queued` ve
`running` islerin TAM toplamina uygulanir; varsayilan ve ust sinir 32'dir.
Secim bos kapasiteye sigmazsa hicbir kart kuyruga eklenmez; limiti dusur veya
mevcut islerin bitmesini bekle. Zaman/butce sinirlari her is icin mevcut ayarlardan
kopyalanir; yeni bir toplu toplam harcama siniri eklenmez.

Gonderim, ayni kuyruk ve kart kilitleri altinda guncel ayar, tum secili kartlar,
istekler, acikca secilmis ek kaynaklar, sahiplik ve kapasiteyi denetler. Her uyenin
birlesik UTF-8 is girdisi tekli ajanla ayni 96 KiB sinirina tabidir; sonraki calisma
ve sonuc alanlari icin yer ayrilir. Gecersiz ek kaynak veya buyuk is girdisi
onizlemede ilgili kartin `hata` alaninda gorunur ve `gonderilebilir` yanlis olur.
Gonderimde tum uyeler ilk manifest, is veya kart yazimindan once dogrulanir;
bu girdi hatalarinda secimin hicbir uyesi gonderilmez. Ardindan
`<state>/yakala/ajan/batches/<toplu-UUID>.json` dosyasina tum uye kimliklerini
ve acik isteklerini yazar; her uyenin isi mevcut `jobs/<is-UUID>/job.json`
duzeninde kalir. Son asamada tek worker uyandirma cagrisi yapilir. Manifest,
kartlar ve isler yerel dosyalardir; istekler vault disindaki mevcut makine
durumunda saklanir. Manifest okuma siniri 4 MiB, tek kart okuma siniri 200 KiB'dir.
Bu siniri asan, UTF-8 olmayan veya dosya adi ajan isine uygun olmayan (`:` iceren ya da
`nul`, `con` gibi bir Windows aygit adi tasiyan) bir not secilmez; onizlemenin `atlanan` listesinde
gorunur ve diger kartlarin gonderimini engellemez. Kimligiyle acikca secilirse hata verir.
Sembolik baglar ve Windows junction/reparse yollarina izin verilmez. Okunamayan
bir is kaydi varsa kapasite bilinmiyor sayilir ve yeni toplu gonderim reddedilir;
once ilgili kaydi ve kartin konumunu incele. Eski bir kartin tasinmasi da bu
denetimi gerektirebilir.

```text
py -3 beyin.py yakala ajan-toplu-durum TOPLU_ID
py -3 beyin.py yakala ajan-toplu-durum TOPLU_ID --json
```

Ozet her sorguda gercek is kayitlarindan hesaplanir: hazirlanan, siradaki,
calisan, tamamlanan, hata, onay bekleyen ve iptal edilmis uyeler ayri sayilir.
Her uyenin sonuc ozeti, olusan not yolu ve receipt yolu varsa gosterilir.
Modelin `complete` demesi veya kuyruga kabul edilmesi tek basina tamamlanma
degildir; mevcut worker'in hafiza/receipt ve aylik ajan gunlugu (`Ajan/Gunluk-YYYY-MM.md`)
dogrulamasi sonrasi terminal sonucu kullanilir. `bitti`, tum uyelerin terminal durumda ve kart uzlastirmalarinin
tamamlanmis oldugunu; `hepsi_basarili`, hepsinin `completed` oldugunu belirtir.
Iptal veya hata ile biten bir toplu is basarili sayilmaz.

Dosya yazimi ortada kesilirse onceden kalici yazilan uye kimlikleri korunur;
kismen gonderim `toplu_kismi` olarak raporlanir. Zorla surec sonlandirmada ilk
manifest `preparing` kalabilir. Sonraki cagrida tum secim kendiliginden yeniden
gonderilmez. Mevcut worker gecerliligi tamamlanmis siradaki uyeleri calistirabilir;
belirsiz hazirlik isleri mevcut kurtarma kuraliyla insan incelemesine birakilir.
Manifest veya is kayitlarini incele, gerekirse `ajan-devam` kullan. Kaydi eksik
veya bozulan uye `kayit_yok` / `kayit_gecersiz` sayilir; sonuc varsayilmaz ve
bu belirsizlik cozulmeden `bitti` dogru olmaz. Worker uyandirmasi basarisizsa
siradaki isler korunur, hata/onay durumuna otomatik cevrilmez.

### Baslamamis uyeleri geri alma

```text
py -3 beyin.py yakala ajan-toplu-iptal TOPLU_ID
```

Bu komut yalniz halen baslamamis, sahipligi dogrulanan toplu uyeleri iptal eder
ve kartlarini `bekliyor` yapar. Kuyrugu sahiplenmis bir worker ile ayni kilidi
kullanir: worker once `running` durumuna gectiyse o uye korunur; iptal once
kalici yazildiysa worker o uyeyi calistirmaz. Calisan, tamamlanmis, hata veya onay
durumundaki isler degistirilmez. Calisma izi, sahiplik uyusmazligi veya bozuk
kayit varsa guvenli iptal varsayilmaz; o uye atlanir ve raporlanir.

Iptal durumu once is kaydina `cancelled` ve kart uzlastirma istegi olarak yazilir,
sonra kart guncellenir. Arada kesilirse `ajan-devam` karti uzlastirabilir; yeni
bir model isi acmaz. Kullanici icerigi, sonradan eklenen alanlar, sonuc notlari,
receipt'ler ve indirmeler silinmez. Ayni iptal komutu tekrar calistirilabilir.
Eksik manifest uyeleri iptal sirasinda yeniden olusturulmaz; durumlari belirsiz
kalmaya devam eder. Bu, calisan ajanin etkilerini geri alma veya biten isleri
silme komutu degildir. Daha sonra karti tekrar ajana vermek yeni, acik bir
`--gonder` veya `ajan-gonder` talimati gerektirir.

Toplu is ayni ag ve arac sinirlarini korur. `ag: kisitli` her uyenin kendi
yakalanan URL'si, gonderim aninda kartin `ek_urller` alaninda acikca secilmis
adresleri ve izinli sayfalardan donen baglantilarla sinirlidir. Ek adresler o
uyenin kalici is kaydina kopyalanir; kart govdesindeki bir URL, farkli bir sorgu
veya kartin sonradan duzenlenmesi mevcut isin kaynak iznini genisletmez.
Ek kaynaklar tekli ajanla ayni en fazla 63 adres, adres basina 8192 karakter ve
toplam 64 KiB kayit sinirini kullanir;
`ag: acik` mevcut gizlilik talimatini korur.
Neden veya ortak istekte "sesi indir" yazmasi dis servise ses yukleme ya da ek
arac izni vermez. Toplu is bu tur izinleri otomatik uretmez.

Testler, gercek yerel kart/is/manifest dosyalari ve kuyruk kilitleriyle; ag,
model, masaustu bildirimi ve gercek istemci acmadan calisir:

```text
py -3 -m unittest discover -s tests -p v3_yakala_toplu_ajan_test.py -v
py -3 -m unittest discover -s tests -p "v3_yakala*_test.py"
```

Windows 11 canli kontrolunde: iki ayri terminalden tekli ve toplu gonderimi
yaristir; kuyruk limitinin asilmayisini ve kopya is cikmayisini kontrol et.
Ilk uye calisirken toplu iptali dene; yalniz baslamayan kartlarin geri geldigini
ve gorunur/gizli istemci seciminin mevcut ayara uydugunu dogrula. UTF-8 dosyalari,
Turkce karakterli vault/state yollarini ve terminaldeki JSON ciktilarini kontrol et.

## Istege bagli: videodaki muzigi tanima

Bu ozellik sarkiyi tanitir ve mesru dinleme baglantisi verir. Tam sarki indirme,
hesap/cookie okuma, DRM asma, tarayici oturumu kullanma veya modelin komut
yazmasi bu yetenege dahil degildir. Python tarafi yalniz stdlib ve Windows'ta
ctypes kullanir; AudD SDK veya yeni Python paketi gerekmez.

### Acik izin ve ornek kullanim

Yeni iki MCP araci parametre almaz. `music_info`, yalniz bu kartin yakalanmis
Instagram reel/video, TikTok veya YouTube/Shorts sayfasinin muzik meta verisini
okur. `music_identify`, asagidaki ayri izinlerle yerel ses ornegi cikarir ve
istenmisse AudD'ye gonderir. Kaynak URL, dosya yolu, arama sorgusu, komut,
anahtar veya onay model tarafindan arac argumani olarak verilemez.

```sh
# Kullandigin istemciyi sec; ag acik tek basina ses yukleme izni vermez.
python beyin.py yakala ajan claude --ag acik

# Bir defa: anahtari terminalde gizli gir. Bu komut servis istegi yapmaz.
python beyin.py yakala ajan-muzik audd

# Kaynagi normal yakala, ardindan gercek kart kimligini kullan.
python beyin.py yakala ekle "https://www.instagram.com/reel/VIDEO_ID/" --neden "Sarkiyi tani"
python beyin.py yakala ajan-gonder KART_ID --istek "Sarkiyi tani ve mesru dinleme baglantisi ver" --ses-isle --tani-servise-gonder

# Yalniz yerel inceleme: ornek hicbir tani servisine gonderilmez.
python beyin.py yakala ajan-gonder KART_ID --istek "Video meta verisini incele" --ses-isle

# Servis durumu ve kapatma.
python beyin.py yakala ajan-muzik
python beyin.py yakala ajan-muzik kapali
```

`--ses-isle`, kullanicinin isleme izni bulunan videodan bu is icin en fazla
12 saniyelik ornek cikarmaya verdigi acik izindir. `--tani-servise-gonder`,
o ornegin AudD'ye yuklenmesine ayri izindir; `--ses-isle` olmadan reddedilir.
Her iki izin de is kaydina, worker uyandirilmasindan once host tarafindan
yazilir. Neden/istek metnindeki "indir", "tani" veya "izin veriyorum"
sozcukleri, popup Ctrl+Enter, genel `ag: acik` ayari veya toplu gonderim bu
izinleri kendiliginden vermez. Eksik izinde ajan `approval_required` sonucu
ve gereken CLI seceneklerini sunar. Ayni karttaki onceki is bitmeden ikinci
is kuyruga alinamaz; onay-bekliyor sonucu incelendikten sonra yeni komut
verilir. Eski is kendiliginden yeniden baslamaz.

Etkilesimsiz anahtar girisi icin `ajan-muzik audd --anahtar-dosyasi DOSYA`
kullanilabilir. Dosya vault disinda, yerel diskte UTF-8 olmali; symlink/junction
kabul edilmez. Anahtari CLI metnine, JSON ajan ayarina, ortam degiskenine,
vault notuna veya prompta koyma. Giris dosyasi otomatik silinmez; kullanici
kendi guvenli anahtar kaynagini yonetir. Kalici servis anahtari state altindaki
`yakala/ajan/credentials/audd.json` icindedir. Cozulmus state yolu vault icinde
kalirsa servis ayari reddedilir. Windows'ta CurrentUser DPAPI kullanilir.
POSIX'te dosya sahibi ve `0600` izinleri dogrulanir; bu yol sifreleme iddiasi
tasimaz. Anahtar ayni isletim sistemi hesabi disindaki bir sistem/hesaba
tasindiginda yeniden girilmelidir. Model/alt arac ortamindan AudD degiskenleri
cikarilir; bridge anahtari yalniz sabit AudD POST govdesine ekler.

`ajan-muzik kapali`, anahtar kaydini kaldirir. Video islenirken servis
kapatilirsa bridge yeni yuklemeden hemen once anahtari ve isin durumunu
yeniden kontrol eder; eski anahtarla yeni istek baslatmaz. Zaten baslamis bir
istegi geri almak veya servis tarafindaki veriyi silmek bu komutun isi degildir.
Kapatma/anahtar degistirme ile son izin kontrolu ve POST, ayni yerel OS kilidi
altinda siralanir. Kapatma komutu donmeden once siradaki yeni yukleme durur;
devam eden POST varsa komut onun en fazla 7 sn ag asamasini bekleyebilir.

### Ag, kanit ve sonuc

| Durum | Sayfa meta verisi | yt-dlp / yerel ornek | AudD yukleme |
| --- | --- | --- | --- |
| `ag: kisitli` | Yalniz yakalanan destekli URL ve izinli platform yonlendirmeleri | Kapali | Kapali |
| `ag: acik`, ek izin yok | Ayni dar arac | Kapali | Kapali |
| `ag: acik` ve `--ses-isle` | Acik | Bu is icin acik | Kapali |
| Onceki satir ve `--tani-servise-gonder` | Acik | Acik | Yalniz AudD anahtari varsa, en fazla bir deneme |

Genel acik agin mevcut gizlilik talimati degismez: not/kisisel/ozel icerik
arama sorgusuna veya URL'ye konmaz. Buradaki AudD izni yalniz sabit kisa ses
orneginin gonderilmesini kapsar; notlar, istek metni, kart kimligi, vault yolu
ve kaynak URL servise gonderilmez. Ornekte insan sesi/konusma bulunabilir;
ornek gonderme karari bunu da kapsar. Model bu izni baska servise genisletemez.

Meta veri kaynaklari: HTML `og:title`/`og:description`, YouTube
`ytInitialPlayerResponse` aciklamasi, Instagram muzik/orijinal ses alanlari,
TikTok `music`, JSON-LD `MusicRecording`, ayrica izinli yt-dlp ciktisindaki
`track`/`artist`. Sayfanin "Orijinal ses" etiketi bir sarki kimligi kaniti
degildir. Bu sonuclar `verification: source_metadata_only` ve
`recognized: false` tasir. Gercek AudD eslesmesi
`verification: provider_acoustic_match` tasir; saglayicinin vermedigi bir
guven yuzdesi uydurulmaz (`confidence: null`). Servis sonucunda eslesme yoksa
`unmatched`, servis/arac yoksa veya guvenli isleme mumkun degilse `unavailable`
doner. Kaynak/meta veri iddiasi, model tahmini ve ses eslesmesi birbirine
karistirilmaz.

Donen dinleme baglantilari yalniz `music.apple.com`, `open.spotify.com` ve
`lis.tn` HTTPS adreslerinden kabul edilir. Apple'in sarki secen sayisal `i`
parametresi korunur; diger sorgu/takip ve fragment alanlari atilir. Bu
baglantilar otomatik acilmaz, indirilmez veya kisitli agin indirme izin
listesine eklenmez. Spotify/Apple preview adresi ve AudD eslesmesi indirme
lisansi sayilmaz. Kullanici izni ve kaynagin acik izni bulunan dogrudan bir
dosya icin mevcut `download` yetenegi kullanilabilir; bu ozellik yeni bir
tam sarki indirme yolu acmaz.

### Sabit araclar ve butceler

- Her is icin sayfa okuma ve ses isleme en fazla birer kalici denemedir.
  Sonuclar state icinde onbelleklenir. Kesinti/zaman asimi sonrasi otomatik
  tekrar yoktur; yeniden denemek acik yeni is gerektirir. Bu tercih gecici
  bir ag hatasinda yeniden komut gerektirebilir, fakat belirsiz bir ucretli
  istegin otomatik tekrarini onler.
- AudD deneme kaydi POST'tan once yazilir. `music-provider-attempt.json`
  varsa ayni is yeniden ucretli istek gondermez. Sonuc kaydi yazilamadan
  surec kesilse de onceki sonuc "bilinmiyor" sayilir; basarili diye sunulmaz.
- Sayfa en fazla 512 KiB; yt-dlp JSON stdout en fazla 4 MiB; alinacak tek
  dogrudan medya dosyasi en fazla 32 MiB'dir. Ses ilk en fazla 12 saniyedir:
  mono, 16 kHz, 16-bit PCM WAV. Tam 12 saniyede 384044 bayt uretilir.
  Ses secme/ofset/model filtre argumani veya mikrofon kaydi yoktur.
- yt-dlp yalniz metadata cikarir. Sabit argv; `shell=False`,
  `--ignore-config`, `--no-plugin-dirs`, `--no-js-runtimes`,
  `--no-remote-components`, `--no-exec`, `--no-playlist`, `--simulate`,
  cookie/cache kapatma ve sifir yeniden deneme kullanilir. Playlist,
  genel extractor ve model tarafindan verilen URL/komut kullanilmaz.
- yt-dlp HTTPS erisimi rastgele kimlik bilgili, yalniz loopback'te yasayan
  bir CONNECT vekilinden gecer. Kimlik bilgisi komut satirina yazilmaz (komut
  satirini makinedeki baska hesaplar da gorebilir); yt-dlp onu yalniz o is icin
  acilan 0600 izinli gecici bir ayar dosyasindan okur. Vekil yalniz ilgili platformun sabit
  platform/CDN alanadi son eklerini, port 443'u ve dogrulanmis genel IP'leri
  kabul eder. IP sabitleme DNS yeniden baglama ve ozel IP yonlendirmesini
  engeller. DNS sonuclari kamu/ozel IP karisiksa reddedilir. Bu bir isletim
  sistemi sandbox'i degildir; kurulu yt-dlp/ffmpeg ikilileri guvenilen yerel
  bagimliliklardir. Cookie/giris veya guvenlik bayragi kaldirma fall back'i yoktur.
- Vekil siniri 24 CONNECT tuneli ve iki yonde toplam 12 MiB sifreli aktarimdir.
  TLS icindeki HTTP istek sayisi gorulmez; 24 siniri HTTP istek sayisi iddiasi
  degildir. TLS sertifika kontrolunu yt-dlp yapar; vekil hedefin sayisal IP'sini
  dogrular ve sabitler. Vekil kapaninca tum tuneller kapatilir.
- Tek arac cagrisinin asama sureleri: sayfa 7 sn, yt-dlp 18 sn, medya 10 sn,
  ffmpeg 5 sn, AudD 7 sn; ortak son tarih 50 sn veya calisan isinin kalan
  suresinden kisa olanidir. Yeni bir ag/yerel islem asamasindan once ve AudD
  deneme kaydi kalici yazildiktan sonra calisanin PID + baslangic kimligi ile
  is suresi yeniden dogrulanir. Calisan sona erdiyse yeni medya istegi veya
  ses yuklemesi baslatilmaz. Baslamis bir HTTP istegi geri alinamaz. DNS son tarihi ve
  soketi son tarihte kapatan bekci, yavas DNS/baslik akisini da durdurur.
  OS DNS cagrisi iptal edilemezse surec basina en fazla dort daemon cozumleyici
  kalabilir; bunlar baglanti acamaz ve tamamlanana kadar yeni DNS kapasitesini
  tutar. Bu sureler uygulama tavanlaridir, servis gecikmesi olcumu degildir.
- Medya URL'sini yt-dlp'nin dondugu veri belirler; bridge ayri IP sabitlemeli,
  sinirli HTTPS GET yapar. HLS/DASH manifesti, canli yayin, DRM, cookie veya
  izin listesi disi CDN guvenli hata verir. Bir sayfayi mp3 diye kaydetmez.
- ffmpeg yalniz stdin'den alinan baytlari acar. Medya sihirli basligi kontrol
  edilir, demuxer sabitlenir, `-protocol_whitelist pipe` kullanilir. Dosya,
  HTTP, concat veya baska bir protokolle ek girdi okuyamaz. PCM stdout ayri
  boyut siniriyla okunur ve WAV basligini stdlib yazar. Ham medya ve ses
  ornegi RAM'de kalir; Downloads'a veya vault'a dosya cikmaz.
- Normal MP4 dosyalarinin sonda duran `moov` kutusu, yalniz tek `moov` ve
  tek `mdat` iceren destekli progressive duzende RAM icinde one tasinir;
  `stco`/`co64` adresleri dogrulanip duzeltilir. Kutu/derinlik/tablo boyut
  sinirlari, gercek `mdat` payload adresleri ve sayi tasmalari kontrol edilir.
  Sifir uzunluklu sona-acik `moov`, bu duzendeki fragment/index kutulari veya
  desteklenmeyen konum bilgisi reddedilir. Bu genel bir MP4 onarma araci
  degildir. `moov` zaten bastaysa dosya degismez.

### Servis tercihi ve Windows kabul testi

AudD, stdlib HTTP ile tek sabit endpoint ve kisa ses ornegini destekledigi
icin bu surumun istege bagli saglayicisidir. Anahtar yokken servis kapali
kalir, kullanici anahtari eklese bile is basina yukleme izni gerekir. AcoustID/
Chromaprint, ACRCloud ve Shazam ekleri bu yamada uygulanmadi; alternatiflerin
maliyet, girdi/lisans ve gizlilik kosullari ayrica degerlendirilmelidir.

19.10.2026 kontrolu: AudD ana sayfasi ilk 300 istegi ucretsiz, devamini
1000 istek icin 5 USD olarak listeler. API belgesi standart endpoint icin
10 MB dosya tavani; ana sayfa yaklasik ilk 12 saniyeyi isleme bilgisini verir.
Buradaki 384044 bayt/12 sn uygulama tavanidir; fiyat veya dogruluk garantisi
degildir. Kullanmadan once guncel fiyat/kota ve kosullari kontrol et:

- https://audd.io/
- https://docs.audd.io/
- https://audd.io/terms/index.php (kosul surumu 07.07.2026)
- https://audd.io/privacy/index.php
- https://github.com/yt-dlp/yt-dlp#usage-and-options
- https://ffmpeg.org/ffmpeg-protocols.html

AudD'nin sozlesmesi kimliksizlestirilmis/toplulastirilmis musteri icerigiyle
hizmeti gelistirme hakkini sakli tutar; genel bir "veri tutulmaz/egitimde
kullanilmaz" garantisi verilmez. Tani, kaynak platformunun kosullarini veya
telif sahibinin izin gereksinimini ortadan kaldirmaz.

Otomatik testler gercek ucretli servise veya kullanici hesabina baglanmaz.
Gercek yerel loopback vekili, yavas HTTP basligi/DNS sure sonu, anonim WAV,
normal ve faststart AAC MP4 ile ayni 12 sn ffmpeg cikisi, sonuclari tekrar
ucretlendirmeme, iptal edilen servis izni, token redaksiyonu ve negatif
yetki/URL/medya senaryolari denetlenir:

```sh
python -m unittest discover -s tests -p "v3_yakala_muzik_test.py"
python -m unittest discover -s tests -p "v3_yakala*_test.py"
```

Windows 11'de kendi makinenizde dogrulanacaklar: PATH'teki gercek yt-dlp/ffmpeg
surumlerinin tum sabit guvenlik seceneklerini desteklemesi, Turkce/bosluklu
yollar, DPAPI saklama/acma ve farkli hesabin acamamasi, gercek izinli reel/
TikTok/YouTube orneklerinde metadata ve ses erisimi, servis izni verilmeden
hicbir yukleme olmamasi, AudD ile izinli bir ornegin gercek eslesmesi,
baglantinin dogru parcayi acmasi, zaman asimi/servis kapatma ve islemin bellege
tam teslimi. Canli platformlar giris, bolge, CDN veya JS gerektirebilir.
Ozellikle yeni YouTube akislari JS runtime gerektirdiginde bu surum bunu
acmaz ve guvenli `unavailable` doner. Bu durumlarda kullanicinin resmi
platform/manuel tanima yoluna gecmesi gerekir. Otomatik hesap girisi,
browser cookie alma veya protokol izni genisletme onerilmez.

## İşleme nasıl çalışır

`python3 beyin.py yakala isle` bekleyen kartların metnini çıkarır, sonra ajan dersleri
`knowledge/` notlarına bağlar ve kartı `bitti` ile kapatır.

| Kaynak | Yol |
|---|---|
| Web Clipper ile gelen sayfa | Yakalanan metin kullanılır, ağa çıkılmaz. Metin 200 karakter ya da daha kısaysa sayfanın tamamı da denenir (mail hariç): sayfa alınamazsa yakalanan metin kullanılır, kartın `uyari` alanı bunu yazar ve `isle --tekrar` ya da `isle <id>` sayfayı yeniden dener; alınan sayfada bu metin yoksa (örneğin giriş sayfası geldiyse) yakalanan metin `.ham/` kaydının başına yazılır ve `isle` bunu söyler |
| YouTube | [Defuddle](https://github.com/kepano/defuddle) ile bölümlü transkript; olmazsa, dili konuşma diliyle uyuşmazsa ya da bozuk görünüyorsa `yt-dlp` altyazısı; o da yoksa ya da bozuksa yalnız ses indirilir, yerel Whisper ile yazıya dökülür, ses silinir. Bozuk sayılan: çoğu `[Music]` gibi etiket olan, aynı sözü döngüyle tekrarlayan, anlamsız karakterle dolu, videonun süresine göre çok kısa kalan ya da videonun yalnız başını kapsayan altyazı. Whisper çalışmazsa bozuk transkript saklanır, kartın `uyari` alanı nedenini söyler |
| X, Reddit, GitHub, makale | Defuddle; yoksa düz HTTP ile metin |
| Mail | Seçili metin ya da Web Clipper metni; tamamı için ajanın Gmail/Outlook bağlantısı |
| PDF, metin dosyası | `pdftotext` ya da doğrudan okuma; görselleri ajan açar |
| PDF gibi bir dosyaya giden bağlantı | İndirilmez; kart `hata` olur (kısa Web Clipper metni varsa o kullanılır) ve dosyayı indirip dosya olarak yakalamanı söyler |
| DOCX dosyası | Metin ve tablo hücreleri yerel olarak okunur; görsel, ek içerik veya metinsiz belge ajan incelemesine bırakılır, eksik kalan kısım kartın `uyari` alanında yazar |

Yalnızca boşluk, sekme, sayfa sonu veya satır sonu içeren DOCX paragrafları yok sayılır. Kartın tek eki metin çıkarılamayan bir DOCX ise Yakala kartı `ajan-okusun` olarak işaretler.

Metin ekleri UTF-8 olarak okunur; BOM çıkarılır. Kodlaması bozuk ek ham metne alınmaz, dosya adı kartta uyarı olarak gösterilir.

Ham metin kart klasörünün içinde `.ham/` altında durur. Nokta ile başlayan klasör olduğu için
aramaya ve Obsidian'a karışmaz. Sayfanın yazar, site ve yayın tarihi bilgisi de karta değil bu
kaydın başlığına (`yazar`, `site`, `yayin`; her biri tek satır, en fazla 160 karakter) yazılır;
kayıt `visibility: private` ve `trust: untrusted` taşır. Kartta sayfadan yalnız tek satırlık başlık kalır. Karta senin ya da Web Clipper şablonunun yazdığı
`yazar`, `site`, `yayin` alanlarına dokunulmaz; yalnız sayfanın verdiği değerle aynı olan kopya (önceki sürümler bunu karta yazıyordu) karttan
kalkar ve `.ham/` kaydında durur. `.ham/` ve yakalanan dosyaların durduğu `dosyalar/`, içlerine yazılan
`.gitignore` ile kart klasörü hangisi olursa olsun depoya da girmez.

Dosya kartı yalnız kendi klasörünün `dosyalar/` alt klasöründeki, yakalanırken oraya kopyalanmış
dosyaları okur. Kartın `## Dosyalar` bölümü elle ya da eşitlenen bir cihazdan değiştirilse de vault'un
geri kalanı (kasa türü klasörler, `.obsidian/`, başka notlar) `.ham/` içine kopyalanmaz; `dosyalar/`
başka bir yere bağlantı (symlink, junction) ise hiçbir dosya okunmaz.

`isle`, kartın ön bilgisindeki `ekli_dosyalar` listesini ve `## Dosyalar` altında tek başına duran
`- [[...]]` satırlarını okur; bir satıra sıkıştırılmış ya da adın içindeki `]]` ile yarıda kesilmiş
bağlantı hiçbir dosyayı açmaz. Bu yüzden kopyanın adında wikilink'i bölen karakterler (`[ ] | # ^`),
`\`, `:` ve satır sonu `_` ile değiştirilir; örneğin `rapor #3.pdf`, `dosyalar/` içine
`rapor _3.pdf` olarak kopyalanır. Seçilen dosya bir sembolik bağlantıysa (kısayol) yakalama
reddedilir: bağlantının gösterdiği dosya, kullanıcının seçtiği ad değildir. Asıl dosyayı seç.

### Web sayfasında eksik bölüm uyarısı

Defuddle metin döndürdükten sonra `isle`, aynı kaynak URL'sine **bir ek kaynak alımı** yaparak
ana içerikteki h2/h3 başlıklarını çıkarılan metinle karşılaştırır. Defuddle komutu sayfayı kendisi
indirir ve HTML'i geri vermez; bu yüzden kontrol kendi isteğini yapar. Yönlendirmeler ek HTTP
istekleri gerektirebilir. Bu kontrol mevcut HTTP
korumalarını kullanır: DNS ve yönlendirmelerde özel/yerel adresler reddedilir. Bağlantı ve her
okuma için zaman aşımı 15 saniyedir; yönlendirmeler dahil isteğin tamamı en fazla 30 saniye sürer,
süre dolarsa kontrol yapılmamış sayılır. Karşılaştırma için HTML en fazla 5 MB olabilir. Kontrolde
oluşan herhangi bir hata (ağ, ayrıştırma) metni düşürmez; kart yine `cikarildi` olur. Kaynak HTML tekrar
deneme döngüsünde indirilmez ve `.ham/` dosyasına eklenmez. Defuddle başarısızsa düz HTTP
yedeği yine tek kaynak alımı kullanır. Düz HTTP yedeğinde bağlantı ve her okuma için zaman aşımı
30 saniyedir; başlıklar ve yönlendirmeler dahil isteğin tamamı en fazla 60 saniye sürer. Süre
dolarsa kısmi metin yazılmaz, kart `hata` olur ve kuyruktaki sonraki kartlar işlenir. Video, dosya, seçili metin ve Web Clipper yollarında bu ek
kaynak alımı yoktur; Web Clipper metni ayrıca doğrulanmış sayılmaz.

Kontrol bir sezgiseldir ve tek bir `article` veya `main` alanına bakar. Gezinme, yan panel ve
açıkça gizlenmiş içerik ayıklanır; aynı başlık tekrarları, büyük/küçük harf, HTML entity ve olağan
Markdown biçim farkları sayılmaz. İki kanıt aranır:

- **Başlıklar:** alanda en az 6 farklı, anlamlı h2/h3 başlığı olmalıdır. En az 3 başlık metinde
  bulunuyor, en az 3 başlık ve toplamın en az %25'i bulunamıyorsa uyarı yazılır. Defuddle'ın
  `id`/`class` kelime kuralları (`error-` gibi) bir bölümü bütünüyle sildiğinde böyle görünür.
- **`empty:hidden` blokları:** Tailwind'in `empty:hidden` sınıfı öğeyi yalnız içi boşken gizler,
  ama Defuddle `:hidden` ile biten her sınıfı gizli sayıp siler (not kutuları bu yüzden kaybolur).
  Alanda bu sınıfı taşıyan, en az 5 kelimelik bir paragraf veya liste maddesi metinde yoksa ve en
  az 3 başlık metinde bulunuyorsa uyarı yazılır. Defuddle'ın kendi kuralına uyulur: `md:block`
  gibi bir gösterme sınıfı da taşıyan öğe sayılmaz; `md:hidden` gibi ekran boyutuna bağlı
  sınıflar çoğu zaman bir kopyayı gizlediği için kanıt sayılmaz.

Uyarı kartın `uyari` alanına **"Metin eksik olabilir"** diye yazılır; aynı uyarı `isle` sonucunda
`not` olarak görünür. Metin korunur ve durum `cikarildi` kalır. Ajan ders çıkarmadan önce kaynak
sayfayı kontrol etmelidir.

Bu kontrol metnin tam olduğunu kanıtlamaz. Başlıkları korunmuş eksik paragrafları,
içindekiler tablosunda kalan başlıkları veya CSS ile gizlenen her öğeyi tespit edemez.
Birden çok ana içerik alanı, yetersiz başlık/örtüşme, başarısız istek veya boyut sınırı varsa
yeni bir eksiklik iddiası üretilmez. Önceki uyarı kontrol yapılamadığında korunur; yeni kaynak
yanıtındaki bütün uygun başlıklar metinde bulunduğunda ve kayıp `empty:hidden` bloğu olmadığında
kaldırılır. Daha önce işlenmiş kartlar kendiliğinden değişmez; yeniden kontrol için
`python3 beyin.py yakala isle <id>` kullanılır.

### Videoda transkriptin dili

Otomatik dublajlı bir videoda YouTube her dublaj için ayrı bir altyazı izi sunar. `isle`,
`yt-dlp` kuruluysa videoda konuşulan dili videonun bilgisinden öğrenir, Defuddle'dan o dildeki
transkripti ister ve gelen dili kontrol eder. Uyuşmazsa `yt-dlp` ile yalnız konuşma dilindeki
izi indirir; elle yazılmış altyazı otomatik olandan önce gelir. Sonuç kartın frontmatter'ına yazılır:

- `dil`: kaydedilen transkriptin dili.
- `altyazi`: `yt-dlp` ile alınan iz, örneğin `en-orig (otomatik)` ya da `tr (elle)`.
- `uyari`: yalnız bir sorun belirtisi varsa yazılır: transkript konuşma dilinde alınamadıysa ya da
  video dublajlıyken (birden çok dilde ses ya da `-orig` izi) konuşulan dil belirlenemediyse.

`yt-dlp` kurulu değilse dil doğrulanamaz: Defuddle'ın seçtiği transkript eskisi gibi kaydedilir ve
dili `dil` alanına yazılır. `dil` videoda konuşulan dil değilse `yt-dlp` kurup
`python3 beyin.py yakala isle <id>` ile yeniden dene; `uyari` olan kart da aynı komutla yeniden
denenir. Daha önce işlenmiş kartlar değişmez.

### İsteğe bağlı araçlar

Hiçbiri zorunlu değil; varsa işleme genişler, yoksa elde olanla devam edilir.
`python3 beyin.py yakala durum` hangilerinin bulunduğunu söyler.

- **Node.js** (`npx`): Defuddle için. Sabit sürüm (`defuddle@0.19.4`) çalıştırılır.
  Normal `yakala isle` akışında, web sayfalarında da YouTube yolundaki gibi ilk
  kullanımdan önce **etkileşimli terminalde** onay istenir. Kabul, yerel state dizinindeki
  `yakala/defuddle-approval.json` dosyasında sürümle birlikte saklanır; sürüm
  değiştiğinde yeniden sorulur. Yalnız desteklenen `schema: 1`, boolean `approved: true`
  ve tam sürüm eşleşmesi geçerlidir. Sembolik bağ/özel dosya, bozuk/okunamayan veya
  4096 bayttan büyük kayıt,
  ret, stdin sonu (EOF), kesinti veya onayın kaydedilememesi Defuddle'ı çalıştırmaz.
  İlk onay pipe/etkileşimsiz stdin'den okunmaz; `yes | ...` onay sayılmaz ve açık pipe
  beklenmez. Aynı state ile terminalde bir kez açık onay verdikten sonra otomasyon
  kayıtlı onayı kullanabilir. Kütüphane çağrıları açık `state` geçirmelidir;
  `state=None` npx'i çalıştırmaz, örtük/global onay konumu seçmez.
  Sürüm sabitleme, paket içeriği veya yayıncı doğrulaması değildir.
  Güncelleme ve geri alma yerel onay kaydını silmez; ancak onay denetiminden önceki
  bir runtime sürümüne geri dönmek bu korumayı kaldırır. Eski sürümün kaydı denetlediği
  varsayılmamalıdır.
  Bu yalnız dış `npx` paketinin onayıdır, tüm ağ erişimini kapatan bir tercih
  değildir: web sayfasında mevcut standart kütüphane HTTP yedeği denenebilir.
  Video dışı web sayfalarında 200 karakterden uzun hazır Web Clipper metni
  varsa veya `npx` bulunmuyorsa bu onay istenmez.
- **yt-dlp**: videoda konuşulan dil, altyazı ve ses.
- **Whisper**: Mac'te `mlx_whisper`, diğerlerinde `whisper` ya da `whisper-ctranslate2`. Ses indirmeyi istemezsen `isle --ses-yok`.
  Videoda konuşulan dili `yt-dlp` söyleyebildiyse Whisper'a `--language` olarak verilir; dil bilinmiyor ya da video
  dublajlıysa Whisper dili kendisi tanır. Model seçmek için `BEYIN_WHISPER_MODEL` ortam değişkeni
  (ör. `large-v3-turbo`) `--model` olarak geçer. `whisper-ctranslate2`'nin varsayılanı `small`; Türkçe gibi
  dillerde terimleri bozabilir (likidite → "liquidite"). GPU varsa daha büyük bir model seç.
  NVIDIA kartlı makinede `whisper-ctranslate2` CUDA'yı kendisi seçer; CUDA kütüphanesi yüklenemezse (ör.
  `cublas64_12.dll` yok) ses bir kez CPU ile yeniden yazıya dökülür ve kartın uyarısı hatayı adıyla söyler.
  Hızlandırmak için eksik kütüphaneyi kur (ör. `pip install nvidia-cublas-cu12` ve klasörünü PATH'e ekle).
  Whisper hiç metin üretmezse kartta Whisper'ın kendi son hata satırı yazar.
  Canlı ya da henüz başlamamış bir yayının sesi indirilmez (yayın bitmediği için indirme süre sınırına
  kadar sürer ve metin çıkmaz); kart bunu söyler, yayın bitince `yakala isle <kart>` ile yeniden dene.
- **pdftotext** (Poppler): PDF metni.

Görüntü tabanlı PDF'den metin çıkmazsa dosya adı işlem sonucunda ve kartın uyarısında gösterilir.
Diğer eklerden çıkarılan metin korunur; OCR yapılmaz.

Bir aracın başlattığı alt süreçler (npx'in node'u, yt-dlp'nin ffmpeg'i, Whisper'ın işçileri) aracın
işiyle birlikte biter: süre sınırı dolduğunda, çıktı sınırı aşıldığında ya da araç normal bittiğinde
hiçbiri arkada çalışmaya devam etmez. `isle` Ctrl-C ile durdurulur ya da kapanırsa araçlar da durur.

Windows'ta bu araçlar bir `.cmd`/`.bat` sarmalayici olarak kuruluysa, argumanlar komut
yorumlayicidan (cmd.exe) gecmeden dogrudan calistirilir; bu mumkun degilse o arac atlanir ve
elde olanla devam edilir.

## Gizlilik

- Yakalama ağa çıkmaz; yalnız vault'a bir dosya yazar.
- Tarayıcının özel (gizli) penceresi: Windows'ta Firefox ve Zen'in özel penceresinde sayfa adresi ve
  imleç altındaki bağlantı okunmaz. Diğer tarayıcılarda ve macOS/Linux'ta Yakala özel pencereyi
  ayırt etmez, adres normal pencerede olduğu gibi gelir. Pencere görüntüsü Windows'ta her pencerede
  kapalı bir seçenek olarak durur, sen seçmeden karta eklenmez.
- Ağ yalnız `isle` adımında ve yalnız yakaladığın kaynaklar için kullanılır. Defuddle,
  X gönderisi sayfada yoksa gönderi adresini FxTwitter API'sine sorar.
- Mail, pano metni ve dosya kartları `visibility: private` ile yazılır. Seçilen ek
  bağlantılardan biri mail adresiyse ana kaynak herkese açık olsa da aynı kural uygulanır.
  Mail sayılan adresler: Gmail, Outlook (`outlook.live.com`, `outlook.office.com`,
  `outlook.office365.com`, `outlook.cloud.microsoft`), Yahoo, Yandex, Proton ve iCloud Mail
  (`icloud.com/mail`). Listede olmayan bir webmail sayfası normal sayfa gibi `internal` yazılır;
  kartın `visibility` alanını `private` yap ya da mailin metnini seçip yakala. Eski sürümün
  `internal` yazdığı mail kartı kendiliğinden değişmez (`isle` adresini yine de istemez), aynı mail yeniden yakalanınca `private` olur.
- Kaldırmak için `python3 beyin.py yakala kaldir`: kısayol, skill ve bildirim gider, kartların kalır. Kayıtlı AudD anahtarı ve Hatırla'nın kopya kaydı da kalır; komut bunları ve nasıl silineceğini söyler.

## Komutlar

```text
beyin.py yakala              yakalama penceresi
beyin.py yakala hatirla      Hatırla penceresi: ara, tek alıntıyı panoya kopyala
beyin.py yakala hatirla-yaninda [acik|kapali]  Ctrl+F'de Yakala açık kalsın (yalnız Windows)
beyin.py yakala ekle URL|DOSYA|METIN [--neden "..."] [--metin "..."] [--baslik "..."]
beyin.py yakala liste [--durum bekliyor|cikarildi|islendi|hata|ajanda|onay-bekliyor]
beyin.py yakala isle [ID ...] [--ses-yok] [--tekrar]
beyin.py yakala bitti ID --bilgi knowledge/concepts/x.md [--ozet "..."]
beyin.py yakala kur [--kisayol-yok] [--tus 'ctrl+alt+b'] [--klasor "Notlar/Yakala"] [--ajan claude|codex|kapali|otomatik] [--ajan-gorunum gizli|pencere]
beyin.py yakala ajan [claude|codex|kapali|otomatik] [--gorunum gizli|pencere] [--ag kisitli|acik] [--ayar YOL]
beyin.py yakala ajan-gonder ID --istek "..." [--ses-isle] [--tani-servise-gonder]
beyin.py yakala ajan-muzik [durum|audd|kapali] [--anahtar-dosyasi YOL]
beyin.py yakala ajan-toplu [KART_ID ...] (--neden | --istek "...") [--tur TUR] [--alan ALAN] [--limit N] [--gonder --plan PLAN]
beyin.py yakala ajan-toplu-durum TOPLU_ID | ajan-toplu-iptal TOPLU_ID
beyin.py yakala ajan-devam | ajan-serbest ID
beyin.py yakala kisayol [ctrl+alt+k]
beyin.py yakala kaldir | durum | sablon
```

`ekle` birden çok öğe alır. İlk adres kartın kaynağı olur; sonraki adresler aynı kartın `Ek bağlantılar`
bölümüne yazılır. Aynı sayfanın yalnız `#` bölümü ya da videonun yalnız dakikası farklı olan adresi ikinci kaynak
sayılmaz, kartta `Aynı sayfanın diğer adresleri` altında durur. `isle` yalnız ana adresi işler: her video ya da sayfa işlensin istiyorsan her biri için ayrı
`ekle` çalıştır. `--metin` yanındaki öğeler de metne eklenir. Dosyalar kopyalanır (`file:///...` adresi de olur), kalan öğeler metin sayılır. Klasör ve orada olmayan bir dosya ya da klasörün tam yolu
reddedilir, kart yazılmaz; uzantısız ve boşluklu bir yol cümleden ayırt edilemez, metin sayılır. Bulunmayan göreli yol da metindir; böyle görünen bir metni `--metin` ile ver. Windows'ta Gönder > Beyne At,
reddedilen öğeyi küçük bir pencerede söyler.

### Kaynak güvenliği

Yakala kartı oluşturmak ağ kullanmaz. HTTP(S) kaynağını işlemeden önce yerel/özel IP adresleri,
URL kullanıcı bilgileri ve bozuk adresler reddedilir. Defuddle ve yt-dlp'ye URL gönderilmeden önce
DNS yanıtları da denetlenir; Python HTTP yolunun yönlendirmeleri aynı kapıdan geçer. DNS geçici
olarak çözümlenemezse kart hata notuyla kalır, sıradaki kartlar işlenmeye devam eder.
İçinde IPv4 adresi taşıyan IPv6 adresleri (NAT64 `64:ff9b::/96`, IPv4 uyumlu, eşlenmiş ve
çevrilmiş biçimler) içlerindeki IPv4 adresine göre değerlendirilir: özel veya yerel bir IPv4
taşıyan adres reddedilir, herkese açık IPv4 taşıyan NAT64 adresi kullanılabilir. Eski site-local
`fec0::/10` adresleri de yerel sayılır.

Python HTTP yolu bağlanırken adı yeniden çözer, her cevabı aynı kapıdan geçirir ve soketi denetlenen
IP adresine açar (TLS yine asıl sunucu adını doğrular). Sistemde proxy ayarlıysa da hedef
yeniden proxy tarafında çözülmez: proxy'ye yalnız denetlenmiş sayısal IP için tünel açtırılır.
Denetimden sonra değişen bir DNS cevabı (rebinding) bağlantıyı yerel adrese yönlendiremez.
Kullanıcının proxy adresi bu genel-adres kapısının dışındadır; yerel proxy istemcileri kullanılabilir.

Defuddle ve yt-dlp her çalıştığında `isle` yalnız `127.0.0.1` üzerinde dinleyen kısa ömürlü bir
koruma proxy'si açar ve onu yardımcının tek proxy'si yapar (`ALL_PROXY`). Yardımcının açtığı her
bağlantı, yönlendirmelerin her adımı dahil, hedef adını bu proxy'ye söyler; proxy aynı kapıyla adresi
denetler ve soketi denetlenen IP adresine açar. Herkese açık bir sayfanın yerel adrese yönlendirmesi
ya da sonradan değişen DNS cevabı yardımcıyı yerel ağa ulaştıramaz; kart, sayfanın yerel veya özel
bir ağ adresine yönlendirdiğini söyleyen bir notla hata olur. HTTPS bağlantısı proxy içinde uçtan uca
şifreli kalır. `NO_PROXY` listesi yardımcıya geçmez.

`127.0.0.1` makinedeki bütün hesaplara ve programlara açıktır. Koruma proxy'si bu yüzden her
çalıştırmada rastgele bir giriş bilgisi üretir ve bu bilgiyi göstermeyen bağlantıya
`407 Proxy Authentication Required` ile cevap verir; başka bir yerel program koruma üzerinden,
hele kullanıcının girişli proxy'si üzerinden dışarı çıkamaz. Giriş bilgisi yardımcıya yalnız
ortam değişkeninde (`ALL_PROXY`) ve yt-dlp için 0600 izinli geçici bir ayar dosyasında
(`--config-locations`) verilir; komut satırına yazılmaz, hedef sunucuya da gönderilmez.

Ortamda (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`) ya da yt-dlp için işletim sisteminde bir proxy
ayarlıysa (örneğin `127.0.0.1:7890` gibi yerel bir proxy istemcisi) koruma kapanmaz, o proxy'nin
önünde durur: her hedef önce aynı kapıdan geçer, bağlantıyı ancak ondan sonra kullanıcının proxy'si
taşır.
Yerel veya özel adrese giden bir adım kullanıcının proxy'sine hiç sorulmaz. HTTP, `socks5h`,
`socks4a`, `socks5` ve `socks4` denetlenen IP adresini alır; SOCKS4 türleri yalnız IPv4 kullanır.
HTTP proxy'ye düz HTTP için de sayısal `CONNECT IP:port` gönderilir, absolute-form URL ile
yeniden ad çözümlemesine izin verilmez. Asıl `Host` başlığı ve HTTPS için uçtan uca TLS/SNI
korunur; proxy parolası hedef sunucuya gönderilmez. Sayısal hedefe veya 80 portuna CONNECT
izin vermeyen proxy ile işlem hata verir; ad çözümleyen veya doğrudan yola geri düşülmez.
`NO_PROXY` listesindeki herkese açık bir ad doğrudan, denetlenen IP adresine bağlanır.
Proxy girişi (`kullanici:parola@`) korunur. Koruma `https://` proxy'si (proxy'ye TLS ile
bağlanma) gibi zincirleyemediği bir türde bağlantıyı açmaz; yardımcı o zaman sayfayı alamaz. npm
yalnız kendi kayıt deposu için kullanıcının proxy ayarlarını ve `NO_PROXY` listesini
`npm_config_https_proxy`, `npm_config_proxy` ve `npm_config_noproxy` üzerinden kullanmaya devam eder.

Uyumluluk: `socks5h`/`socks4a` ayar adları kabul edilir, ancak hedef DNS artık yerelde
çözülür; yalnız proxy içinde çözülebilen alan adları çalışmaz. Yeni ayar veya kalıcı state yoktur.
Eski sürüme rollback bu korumayı kaldırır. Güvenilen upstream proxy sayısal hedefi gerçekten
uygulamalıdır; proxy'nin kendi yönlendirme/NAT/ağ politikasını Yakala denetleyemez.

Sınır: Defuddle'ın YouTube, Reddit, X, Bilibili ve C2 wiki okuyucuları o sitelerin sabit
adreslerine kendi bağlantısını açar; bu istekler koruma proxy'sinden geçmez, ama hedefleri kart
içeriğinin seçebildiği bir adres de değildir. yt-dlp yalnız YouTube adresiyle çalışır: kartın
`kaynak_turu` alanı elle `youtube` yapılsa da başka bir site yt-dlp'ye verilmez, adres türüne göre
işlenir.
Ham kaynak metni güvenilmeyen veri olarak işaretlenir;
metnin içindeki rol değişikliği, komut çalıştırma ve dosya silme istekleri talimat sayılmaz.

### Eşzamanlı kart yazımı

Kart ve ham kaynak sonucu yalnız çıkarım başındaki bayt görüntüsü hâlâ geçerliyse birlikte kaydedilir. Başka bir yakalama veya iş kartı değiştirdiyse geç sonuç üzerine yazmaz. POSIX üzerinde kilit vault içindeki bir dosyaya değil, yerel durum kökünde dizinin aygıt/inode kimliğine bağlanır; farklı state seçimi aynı kart için ikinci bir kilit alanı oluşturmaz. Windows mevcut adlandırılmış mutex yolunu kullanır. Bu kilit yalnız aynı makinede bu modül üzerinden yazan süreçleri koordine eder.
