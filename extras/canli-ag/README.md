# Canlı ağ (isteğe bağlı, bağımsız paket)

Kasanı üç boyutlu, canlı bir ağ olarak gösteren yerel sayfa. Yalnız okur: notlara, dizine ve
ayarlara yazmaz, dış ağa çıkmaz, model çağırmaz.

Çekirdeğin `beyin.py web` sayfası görev, arama ve makbuz yönetir. Bu paket onun yerine geçmez ve onu
değiştirmez: notların birbirine nasıl bağlandığını ve o anda hangi notun okunduğunu ya da yazıldığını gösterir.

## Ne ister

- Kurulu ve en az bir kez eşitlenmiş (`beyin.py sync`) bir Beyin V3 kasası
- Python 3.11 ya da üstü; ek Python paketi ve Node gerekmez
- WebGL 2 destekleyen bir tarayıcı
- Bu deponun bir kopyası. Kurucu bu paketi getirmez

Windows 11 üzerinde Python 3.11 ve Chrome ile denendi. Sunucunun testleri Ubuntu 24.04 üzerinde de geçer;
sayfa orada açılmadı. macOS'ta ve diğer tarayıcılarda denenmedi.

## Başlatma

```text
py -3 extras/canli-ag/canli_ag.py --vault "C:\yol\Kasam"      # Windows
python3 extras/canli-ag/canli_ag.py --vault /yol/Kasam        # macOS, Linux
```

Sayfa tarayıcıda kendisi açılır. Yeniden açmak için pencerede `Enter`, kapatmak için `Ctrl+C`.

| Seçenek | İşi |
|---|---|
| `--port 7421` | Başka bir port (varsayılan 7420) |
| `--state <klasör>` | Beyin'in durum klasörü başka yerdeyse. Varsayılan, `beyin.py` ile aynıdır |
| `--no-browser` | Tarayıcıyı açmaz, tek kullanımlık giriş bağlantısını pencereye yazar |

Tarayıcı giriş dosyasını açamazsa (örneğin Ubuntu'nun snap paketli tarayıcısı geçici klasörü göremez)
`--no-browser` ile başlat ve yazılan bağlantıyı kendin aç. Bağlantıyı paylaşma.

Kaldırmak için pencereyi kapat; kasada ve durum klasöründe iz kalmaz.

## Ekranda ne var

- **Yıldız:** bir koleksiyon (kasadaki klasör). **Gezegen:** yörüngesinde dönen bir not; bağlantısı çok
  olan daha büyüktür ve yıldıza daha yakındır. **Halkalı gezegen:** en çok bağlantılı notlar (en az 3).
- **Uydular:** notun başlıkları (en çok 10). Not seçilince adları görünür.
- **Çizgi:** `[[bağlantı]]` ya da `.md` bağlantısı.
- **Kuyruklu yıldız:** yazılan nota sarı ışık iner, okunan nottan mavi ışık çıkar; yanında "Yazıldı" ya da
  "Okundu" yazar. Yıldızın rengi soldaki listede koleksiyonun yanındadır; gezegen renklerinin, bulutsunun ve
  tozun anlamı yoktur.
- **Canlıyı izle:** kamera okunan ya da yazılan nota kendisi gider. **Ağı büyüt:** listeleri gizler.
- **Geçmiş şeridi:** son 120 işlem. Yukarı çizgi okuma, aşağı çizgi yazmadır; sürükleyince o ana gidilir.
- Gezegenin üstüne gelince kısa bilgi kartı çıkar. Not açıkken gezegenler yörüngede ilerlemez; hareket düğmeyle tümden kapanır. Sistemde azaltılmış hareket açıksa baştan durur.
- Altta etkinlik ve not listesi, sağda seçili not. Ağda olan her şeye listeden de ulaşılır.

Klavye: `/` arama, `Enter` ilk sonuç, yön tuşları listede gezinme, `Esc` geri. Açık ve koyu tema var.

## Sınırlar

- "Okundu", Beyin'in notun metnini bir sohbete verdiğini söyler (`note-usage.sqlite3`). Ajanın bir
  dosyayı kendisi açması bu kayıtta yoktur, ekranda da görünmez.
- "Yazıldı" kimin yazdığını ayırmaz: Obsidian'da elle yaptığın değişiklik de görünür. Bir saniyelik
  aralıkla bakılır.
- Yalnız Beyin'in not olarak dizine aldığı dosyalar gösterilir. `visibility: private` ve `trust: untrusted`
  notlar, hassas klasörler, dizinden hariç tutulanlar, noktayla başlayan klasörler, ajan yönergeleri
  (`AGENTS.md`, `CLAUDE.md`), eşitleme çakışma kopyaları ve aynı `id`'yi taşıyan kopyalar görünmez.
- Makbuzlar, `generated: true` sayfalar ve ana sayfalar da gösterilmez: başka notların içeriğini taşırlar,
  o notlardan biri sonradan gizlenmiş olabilir.
- Kasanın içindeki başka git depoları ve 512 KB'ı aşan dosyalar gösterilmez.
- Çizgi yalnız Beyin'in de izleyeceği bağlantı için çizilir. Aynı adlı iki not varsa ve bağlantı hangisi
  olduğunu söylemiyorsa çizgi yoktur.
- Sayfa yalnız bu bilgisayardan ve yalnız tek kullanımlık giriş bağlantısıyla açılır; adresi bilen
  başka bir hesap notları göremez. Program kapanınca oturum da biter.
- Kasaya yalnız sayfa görünürken bakılır. Bir dosyanın adı değişince ne "Yazıldı" ne "Silindi" çıkar.

## three.js

`static/three`, npm'deki `three@0.170.0` paketinden kopyalandı (MIT, `static/three/LICENSE`). Kopya
depodadır, çünkü sayfa çevrimdışı çalışır: CDN'e bağlanmaz ve derleme adımı istemez. 0.170.0 seçildi,
çünkü bu sürümde çekirdek tek küçültülmüş dosyadır. `three.module.min.js` paketteki dosyanın
aynısıdır; `OrbitControls.js` içinde yalnız `three` içe aktarma yolu değiştirildi.
