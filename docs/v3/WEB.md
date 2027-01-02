# İsteğe bağlı yerel web görünümü

Vault'un görevlerini, son receipt'lerini, hafıza dosyalarını ve doktor özetini tarayıcıda gösterir.
Vault klasöründe çalıştır:

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py web ac` | Sunucuyu başlatır, tarayıcıyı açar |
| `python3 beyin.py web ac --read-only` | Yalnız okuma: görev, eşitleme ve sıkıştırma kapalı |
| `python3 beyin.py web durum` | Açık mı, hangi adreste |
| `python3 beyin.py web durdur` | Kapatır |

Windows'ta `py -3 beyin.py web ac`. Kurulum, güncelleme ve hook'lar sunucuyu hiçbir zaman
başlatmaz. Terminal açık kalır; `Ctrl+C`, `web durdur` ya da 30 dakika kullanılmaması kapatır. Beyin
güncellenir ya da geri alınırsa sunucu bir sonraki istekte kapanır; yeniden `web ac` çalıştır.

- **Port:** 7373-7393 arasındaki ilk boş port; hepsi doluysa sistemin verdiği boş port. `--port`
  1024-65535 arasında bir port seçer.
- **Zaten çalışıyorsa** `web ac` aynı sunucuyu açar. Yazma açık sunucuya `--read-only` ile
  bağlanılmaz; önce `web durdur`.
- **Tarayıcı açılmazsa** ya da "erişim reddedildi" derse ayrı bir terminalde
  `python3 beyin.py web ac --no-browser --json` çalıştır ve çıktıdaki `adres` değerini tarayıcıya yapıştır.
  Bu, tek kullanımlık giriş bağlantısıdır; paylaşma. Linux'ta snap paketli tarayıcılar (Ubuntu'da
  Firefox ve Chromium) ve WSL içinden açılan Windows tarayıcısı için gerekir, çünkü açılış dosyasını
  okuyamazlar.

## Ne gösterir, ne yazar

| Bölüm | Kaynak | Yazma |
| --- | --- | --- |
| Bugün | açılış sayfası: arama kutusu, sıradaki 5 açık görev, son 3 çalışma özeti | yok |
| Kokpit | `doctor` özeti, açık görev sayıları, son receipt'ler | yok |
| Görevler | `kind: task` kayıtları, en çok 500 | yeni görev (`task-create`), durum değişikliği (`task-update`) |
| Gözden geçir | Gelen Kutusu klasör sayıları, bayat ve tarihsiz konular/görevler, taslaklar | yok |
| Arama | ajanların bağlam için kullandığı dizin; en çok 20 sonuç | yok |
| Receipt'ler | son 14 günden en yeni 30 receipt; daha çoksa toplam sayı da yazar | yok |
| Hafıza | `companion-compact --dry-run` planı | `companion-compact` (eski girdileri arşive aynen taşır, silmez) |
| Envanter | kurallar, skill'ler, hook'lar, MCP, zamanlanmış işler | yok |
| Kullanım | bağımsız kullanım panelini açma komutu | yok |

- **Bugün** sayfasında yazdıkça arar. `/` arama kutusuna gider, ok tuşları sonuçlarda gezer, `Enter` açar,
  `Esc` kapatır. Önce bugün biten, sonra geciken, sonra tarihi yaklaşan görevler gelir.
- **Eşitle** düğmesi `beyin.py sync` ile aynıdır.
- Her yazma, CLI komutunun kendisi çalıştırılarak yapılır; revizyon denetimi, kilitler ve sır süzgeci
  aynıdır.
- Görev bu arada değiştiyse güncelleme `revision conflict` ile reddedilir: Eşitle, sayfayı yenile,
  yeniden dene ([görevler](MARKDOWN.md#görevler)).
- Elle yazdığın `aktif`, `bekliyor`, `bitti` gibi durumlar kendi sütununda, sütunu olmayanlar **Diğer**
  sütununda görünür. Kokpit sayıları 500 sınırından etkilenmez.
- Tarihi olmayan görev ve konu bayat sayılmaz, **Tarihsiz** olarak ayrı gösterilir; ilk 20'si listelenir.

## Gizlilik

`visibility: private` notlar ve görevler, `trust: untrusted` kayıtlar, kasa sınıfı klasörler (Kasa,
Şifre, Müşteri, Finans...), dizinden hariç tutulan klasörler ve son eşitlemeden sonra değişmiş notlar
aramada, görev listesinde ve önizlemede görünmez; kimliği bilinse bile açılamaz ya da güncellenemez.
Vault yolu doğrudan istenemez; not önizlemesi yalnız dizindeki bir kaydın kimliğiyle açılır.

Receipt listesi gizli, güvenilmeyen, dışlanan veya silinen kaynakların yollarını ve ilgili özetleri
gizler. Güncel ayarları eşitlemeyi beklemeden uygular; son eşitlemede kayda geçmiş kısıtlamalar da
geçerli kalır. Dizin gizlilik ayarları okunamıyorsa liste gösterilmez. Kaynak dosyası taşınmış ya da
silinmişse özetin yerinde bunu yazar.

## Güvenlik

- Sunucu yalnız `127.0.0.1` üzerinde dinler; dış ağa bağlanmaz, CDN veya uzak font kullanmaz ve Python
  standart kütüphanesinden başka bağımlılığı yoktur.
- Her istekte `Host` bu sunucuyu göstermeli; `Origin` ve `Sec-Fetch-Site` varsa aynı kaynağı
  göstermelidir. Başka bir site, DNS rebinding ile de olsa yanıt alamaz. CORS başlığı gönderilmez.
- Sayfadan gelen yazma isteği ayrıca oturum çerezi, `Origin`, JSON gövdesi ve CSRF belirteci taşımalıdır.
- Giriş bağlantısı tek kullanımlıktır. İlk açılışta `HttpOnly; SameSite=Strict` oturum çerezine çevrilir
  ve adres çubuğundan kalkar. Tarayıcı geçmişinde kalabilir ama yeniden işe yaramaz. Terminale yalnız
  `--json` ile yazılır; tarayıcı onu state klasöründeki geçici `web/ac-*.html` dosyasından okur ve
  dosya kullanılınca silinir.
- `web durdur` ve `web ac` çalışan sunucuya `web/running.json` içindeki ayrı belirteçle bağlanır.
  Belirteç, porttaki program onu bildiğini kanıtlamadan gönderilmez. Bu dosyaların izni macOS ve
  Linux'ta 0600'dür; Windows bu izni uygulamaz.
- Bir isteğin tamamı 10 saniye içinde sunucuya ulaşmalıdır; ulaşmazsa bağlantı kesilir. Başlamış iş
  (örneğin uzun bir eşitleme) kesilmez; işler sırayla yapılır.

**Oturumu yeniden açmak için** `beyin.py web ac` çalıştır. Kök adres yalnız giriş ekranını gösterir.
Her açılışta sunucu rastgele bir yol seçer. Tarayıcı çerezi yalnız bu yola gönderir.
Çerezler porta göre ayrılmaz. Yol tarayıcı geçmişinde görünebilir ve aynı bilgisayarda bu yolu bilen
başka bir sunucu da çerezi alabilir. Adresi paylaşma, işin bitince `beyin.py web durdur` ile kapat.

### Envanter

Vault'un ve Claude Code'un (`CLAUDE_CONFIG_DIR` ya da `~/.claude`) hafıza katmanlarını, kurallarını,
skill'lerini, hook olaylarını, MCP sunucu adlarını, eklentilerini, ajanlarını ve komutlarını listeler.
Bir öğeyi açınca yolu ve ayrıntısı görünür. Zamanlanmış işlerde macOS LaunchAgents, Linux kullanıcı
systemd timer veya Windows Tasks tanımları ve son Beyin denetimi gösterilir; bir tanım dosyasının
bulunması görevin etkin olduğunu kanıtlamaz. Bir kural, skill, ajan ya da komut klasörü okunamıyorsa
o bölümde "Okunamayan klasör var, liste eksik" satırı çıkar.

Ayar değerleri, hook komutları ve sağlayıcı kimlikleri gösterilmez. Gizli işaretli, bağlantılı,
okunamayan veya 64 KiB üzerindeki Markdown dosyaları listelenmez. Adında `fatura`, `şifre` veya `müşteri`
gibi bir söz geçen klasörün içi de listelenmez; bu yüzden `fatura-takip` adlı bir skill kurulu olsa
bile görünmez. Dosyanın kendi adına bakılmaz: `.claude/agents/fatura-takip.md` listelenir. Bağlantılar dışında kalanların sayısı en altta yazar. Metin önizlemesi öğeye tıklanınca
açılır, sır süzgecinden geçer ve ilk 2.000 karakteri gösterir; kesildiyse `[Kısaltıldı]` ile biter. Kırık bağlantı düğmesi `lint` taramasını
çalıştırır.

### Kullanım

Token ve gecikme ölçümü bağımsız `extras/kullanim-paneli` paketindedir. Paket kasada yoksa sekme onu
hangi klasöre kopyalayacağını, varsa çalıştıracağın komutu gösterir. Web görünümü dökümleri okumaz ve
paneli başlatmaz; panel kendi oturumunu açar, verisini kasa dışındaki state klasöründe tutar.
Ayrıntı: [panel rehberi](../../extras/kullanim-paneli/README.md).
