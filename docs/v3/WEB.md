# İsteğe bağlı yerel web görünümü

`beyin.py web`, vault'un görevlerini, son receipt'lerini, hafıza dosyalarının boyutunu ve
doktor özetini tarayıcıda gösteren küçük bir yerel sunucudur ([#371](https://github.com/avenoxai/avenoxbeyin/issues/371),
[#423](https://github.com/avenoxai/avenoxbeyin/pull/423)). Tamamen isteğe bağlıdır: kurulum,
güncelleme ve hook'lar onu hiçbir zaman başlatmaz; masaüstü kısayolu ya da arka plan servisi
kurulmaz. Yalnız sen komutu çalıştırınca açılır.

```sh
python3 beyin.py web ac              # sunucuyu başlatır, tarayıcıyı açar
python3 beyin.py web ac --read-only  # yalnız okuma: görev, eşitleme ve sıkıştırma kapalı
python3 beyin.py web ac --no-browser # sunucuyu tarayıcı açmadan başlatır (tek kullanımlık giriş bağlantısı için --json ekleyin)
python3 beyin.py web durum
python3 beyin.py web durdur
```

Windows'ta `py -3 beyin.py web ac`. Varsayılan port 7373-7393 arasındaki ilk boş porttur; hepsi
doluysa işletim sisteminin verdiği boş bir port kullanılır. `--port` ile seçilebilir. Sunucu 30
dakika kullanılmazsa kendiliğinden kapanır, `Ctrl+C` ya da `beyin.py web durdur` da kapatır.
Beyin güncellenir ya da geri alınırsa çalışan sunucu bir sonraki istekte bunu fark eder, isteği
reddeder ve kapanır; yeni sürümle `beyin.py web ac` ile yeniden açılır.

## Ne gösterir, ne yazar

Görevler panosunda aynı durumdaki görevler son tarihe göre sıralanır. Aynı güne düşen görevlerde saat ve
saat dilimi farkı dikkate alınmaz, başlıklar `recap` özetindeki gibi Türk alfabesine göre sıralanır.

| Bölüm | Kaynak | Yazma |
| --- | --- | --- |
| Kokpit | `doctor` özeti, açık görev sayıları, son receipt'ler | yok |
| Görevler | `tasks/` altındaki görev kayıtları (`kind: task`) | yeni görev `task-create`, durum değişikliği `task-update` |
| Arama | ajanların bağlam için kullandığı dizin | yok |
| Gözden geçir | Gelen Kutusu klasör sayıları, bayat ve tarihsiz konular/görevler, taslaklar | yok |
| Receipt'ler | son 14 günün receipt'leri (en yeni 30'u listelenir, toplam sayı ayrıca yazılır) | yok |
| Hafıza | `companion-compact --dry-run` planı | `companion-compact` (eski girdileri arşive aynen taşır, silmez) |

Görevler panosu, standart sütunlara uymayan durumları **Diğer** sütununda gösterir.
Pano 500 görevle sınırlansa da Kokpit, görünmeye uygun açık görevlerin tamamını sayar.

Üst köşedeki **Eşitle** düğmesi `beyin.py sync` ile aynı işi yapar. Web görünümü vault'a kendi
başına dosya yazmaz: her yazma, CLI komutunun kendisi aynı süreçte çalıştırılarak yapılır; revizyon
denetimi, kilitler, sır süzgeci ve projeksiyon doğrulaması CLI'dakiyle aynıdır. Eşzamanlı bir
değişiklikte görev güncellemesi `revision conflict` ile reddedilir; sayfa yenilenip yeniden denenir.
Elle yazılmış bir görev dosyasında `id` ya da `revision` alanı yoksa durumu panodan değiştirilemez;
dosyadaki `status` satırı düzenlenip **Eşitle** kullanılır.

**Gözden geçir** görünümünde bayat ya da tarihsiz konu veya görevin kaynağı dizinde görünmeye uygunsa
mevcut salt okunur kayıt önizlemesi açılır; aksi halde kaynak yolu yalnız metin olarak
gösterilir. Gelen Kutusu bu görünümde notları tek tek değil, klasör bazında özetler.
Tarihi olmayan görev ve konuların yaşı bilinemez; bayat sayılmaz, **Tarihsiz** sayısıyla ayrı
gösterilir ve ilk 20'si listelenir.

## Gizlilik

Okumalar çekirdek dizinin kendi kapısından geçer: `visibility: private` notlar ve görevler,
`trust: untrusted` kayıtlar, kasa sınıfı klasörler (Kasa, Şifre, Müşteri, Finans...), dizinden
hariç tutulan klasörler ve kaynağı dizinden sonra değişmiş notlar arama sonuçlarında, görev
listesinde ve önizlemede görünmez; kimliği bilinse bile açılamaz ya da güncellenemez.
Receipt listesi eşitlemeyi beklemeden güncel gizlilik ve dizin dışlama ayarlarını uygular,
gizli, güvenilmeyen, dışlanan veya silinen kaynakların yollarını ve ilgili özetleri gizler.
Kaynak dosyası taşınmış ya da silinmişse özetin yerinde bunu yazar.
Kaynaklar için son eşitlemede kayda geçmiş kısıtlamalar da geçerliliğini korur. Receipt dosyasının
kendisi gizliyse listeden çıkar, dizin gizlilik ayarları okunamıyorsa liste geçici olarak kullanılamaz.
Herhangi bir vault yolu doğrudan istenemez; önizleme yalnız dizindeki bir kaydın kimliğiyle açılır.

## Güvenlik

- Sunucu yalnız `127.0.0.1` üzerinde dinler. Her istekte `Host` başlığı bu dinleyiciyi
  (`127.0.0.1:<port>` ya da `localhost:<port>`) göstermeli; `Origin` ve `Sec-Fetch-Site` varsa
  aynı kaynağı göstermeli. Başka bir site, DNS rebinding ile de olsa yanıt alamaz.
- Her açılışta iki ayrı belirteç üretilir: sunucu kontrol belirteci state klasöründeki
  `web/running.json` dosyasında tutulur ve sunucu kapanana kadar geçerlidir; bu dosyanın izni
  macOS ve Linux'ta 0600'dür, Windows bu izni uygulamaz. Tarayıcıya oturum açan tek kullanımlık
  giriş belirteci ise `--json` çıktısındaki `adres` alanında ve tarayıcı açılırken yazılan
  `web/ac-*.html` dosyasında yer alır (`--no-browser` bu dosyayı yazmaz); insan çıktısında terminale
  yazdırılmaz. Tarayıcı bu bağlantıyla ilk kez geldiğinde sunucu
  giriş belirtecini tüketir, `web/ac-*.html` dosyalarını siler, ayrı bir
  `HttpOnly; SameSite=Strict` oturum çerezi verir ve belirteci adres çubuğundan hemen kaldırır.
  Tek kullanımlık adres tarayıcı geçmişinde (ve geçmiş eşitleniyorsa diğer cihazlarda) kalabilir;
  kullanıldıktan sonra ya da sunucu kapanınca işe yaramaz.
- `web ac` tarayıcıya belirteçli adresi komut satırında vermez (Linux'ta başka kullanıcılar
  süreçlerin komut satırını görebilir). Adres, state klasöründe yalnız senin okuyabildiğin
  `web/ac-*.html` dosyasına yazılır ve tarayıcı bu dosyayı açar; belirteç kullanılınca ya da
  sunucu kapanınca dosya silinir. Sunucu bu tek sayfa yüklemesini başka bir kaynaktan gelse de
  kabul eder, çünkü oturumu yalnız belirteç açar. Linux'ta state klasörü `~/.local/state`
  altındadır; snap paketli tarayıcılar (Ubuntu'da Firefox ve Chromium) gizli klasörlerdeki
  dosyaları okuyamaz, WSL içinden açılan bir Windows tarayıcısı da `file:///home/...` adresine
  ulaşamaz. Tarayıcı "erişim reddedildi" derse ayrı bir terminalde
  `beyin.py web ac --no-browser --json` çalıştırıp JSON'daki adresi tarayıcıya yapıştır; `web ac`
  Linux'ta bunu ekrana da yazar. Aynısı `panel.py ac` için geçerlidir.
- `web durum`, `web durdur` ve `web ac`, kaydı yazan süreç artık yoksa kaydı eski sayar ve o
  porta hiç istek göndermez. Süreç yaşıyorsa portu tutan dinleyiciden önce belirteci bildiğini
  kanıtlamasını ister; belirteç ancak bu kanıttan sonra gönderilir. Başka bir program o portu
  almışsa web görünümü sanılmaz.
- Bir isteğin tamamı (istek satırı, başlıklar, gövde) 10 saniye içinde gelmelidir; baytlarını
  yavaş yavaş gönderen bir bağlantı bu sürede kesilir. İstekler ayrı ayrı okunur, bu yüzden yavaş
  bir bağlantı sayfayı, `web durum` ve `web durdur` komutlarını bekletemez; okunan isteklerin işi
  yine sırayla, birer birer yapılır. Sunucu kapanırken süren iş önce tamamlanır.
- Sayfadan gelen her yazma isteği oturum çerezi, aynı kaynaktan `Origin`, `application/json`
  gövdesi ve o oturumun CSRF belirtecini taşımalıdır. İki yerel CLI istisnası vardır:
  `beyin.py web durdur` (`/api/kapat`) ve zaten çalışan sunucuda yeni tek kullanımlık giriş
  bağlantısı isteyen `beyin.py web ac` (`/api/ac`). İkisi de `web/running.json` içindeki sunucu
  belirtecini `Authorization` başlığında gönderir, `Origin` taşımaz ve vault verisi yazmaz. CORS
  başlığı hiç gönderilmez.
- Çerezler porta göre ayrılmaz: tarayıcı oturum çerezini `127.0.0.1` üzerindeki başka portlara da
  gönderir. Başka bir sayfadan gelen istek `Origin` ve `Sec-Fetch-Site` denetimine takılır; ancak
  aynı bilgisayarda başka bir porttan yayın yapan bir yerel sunucu (bir geliştirme sunucusu ya da
  `127.0.0.1`'e açılmış bir konteyner) bu çerezi alıp oturumu kullanabilir. Böyle sunucular
  çalışırken `--read-only` kullan ve işin bitince `beyin.py web durdur` ile kapat.
- Sayfa, stil ve betik `beyin_v3_web_ui.py` içinden gelir; CDN, web fontu ya da uzak görsel yoktur.
  İçerik güvenlik politikası yalnız aynı kaynaktaki bu dosyalara izin verir; vault metni sayfaya
  her zaman düz metin olarak yazılır.

Python standart kütüphanesi dışında bağımlılık yoktur; dış ağa bağlanmaz.

### Envanter

Web menüsündeki **Envanter**, sekmeyi açtığınızda kasanın ve Claude Code'un kurallarını,
skill'lerini, hook olaylarını, MCP sunucu adlarını, eklentilerini, ajanlarını ve komutlarını
listeler. Kategoriyi, kaynağı ve öğeyi açarak yolu ve ayrıntısını görebilirsiniz.
Claude Code ayarları için `CLAUDE_CONFIG_DIR` veya varsayılan `~/.claude` kullanılır.
Zamanlanmış işlerde macOS kullanıcı LaunchAgents dosyaları, Linux kullanıcı systemd
timer tanımları veya Windows Tasks kökündeki okunabilir tanımlar ve son Beyin denetimi
gösterilir. Bir tanım dosyasının varlığı görevin etkin olduğunu kanıtlamaz.

Hafıza katmanlarında açılış zamanı ve yapılandırılmış dosya sınırı yer alır. Kırık
bağlantı denetimi düğmesine basıldığında kasa için mevcut lint taraması çalışır.
Özel olarak işaretlenmiş, bağlantılı, okunamayan veya 64 KiB üzerindeki Markdown
dosyaları kategorilerde listelenmez. Adında kasa sınıfı bir söz (fatura, şifre, müşteri...)
geçen bir klasörün içindekiler de listelenmez: her skill kendi klasöründe durduğu için `fatura-takip`
adlı bir skill kurulu olsa bile görünmez. Dosyanın kendi adına bakılmaz: `.claude/agents/fatura-takip.md` listelenir.
Bağlantılar dışında kalanların yalnız sayısı en altta yazar. İzin verilen dosyanın metin önizlemesi öğeye tıklanınca açılır; 2000 karakteri aşan metin `[Kısaltıldı]` ile biter. Özel notlar, ayar değerleri, hook komutları ve sağlayıcı kimlikleri gösterilmez.
Token ve gecikme ölçümü için bağımsız `extras/kullanim-paneli` kullanılır.

Envanter bölümünün kaynak ve kategori tasarımı @fahriburakaydin'in #1029 önerisinden gelir.


### Kullanım

**Kullanım** sekmesi bağımsız paneli başlatma komutunu gösterir. Paket yoksa
kaynak depodaki `extras/kullanim-paneli/` dizininin tamamını sekmede gösterilen kasa
yoluna kopyalayın. Sekmeyi tekrar açıp işletim sisteminize uygun komutu çalıştırın.
Panel kendi yerel tarayıcı oturumunu açar. Web sekmesi yalnız paket dosyalarının
varlığını kontrol eder. Dökümler kullanıcı paneli başlattığında okunur ve
ölçülen sayaçlar ile karakterden tahmin edilen değerler ayrı etiketlenir.
Kullanıcının başlattığı panelin SQLite ambarı kasa dışındaki state dizinindedir.
