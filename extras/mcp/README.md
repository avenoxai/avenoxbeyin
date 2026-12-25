# Beyin'i Claude Desktop, Cursor ve Gemini CLI'ye bağla

Claude Desktop'ta "Kuyumcuyla ne konuşmuştuk?" diye sorarsın, uygulama Beyin'indeki notu bulur. "Bunu not al" dersin,
not kasana yazılır. Her uygulama aynı kasayı kullanır.

Tek bir Python dosyasıdır. Hesap, anahtar, ek paket ya da açık port gerekmez. Uygulama dosyayı kendisi başlatır ve
kapatır. Bilgisayarında Python 3.11 veya üstü ve kurulu bir Beyin (3.37.0 veya üstü) olmalı.

## Kurulum

1. [beyin_mcp.py](beyin_mcp.py) dosyasını indir ve kalıcı bir yere koy, örneğin kasanın yanına. Kasanın içine koyma.
2. O klasörde şunu çalıştır, `~/Beynim` yerine kendi kasanı yaz. Windows'ta `python3` yerine `py -3` kullan:

   ```bash
   python3 beyin_mcp.py --vault ~/Beynim --ayar
   ```

3. Ekrana çıkan metni uygulamanın ayar dosyasına yapıştır, uygulamayı tamamen kapatıp aç. Dosyada başka ayarların varsa
   yalnız `"beyin"` kaydını `mcpServers` içine ekle.

| Uygulama | Ayar dosyası |
| --- | --- |
| Claude Desktop | Settings, Developer, Edit Config düğmesinin açtığı `claude_desktop_config.json` |
| Cursor | Kullanıcı klasöründe `.cursor/mcp.json` |
| Gemini CLI | Kullanıcı klasöründe `.gemini/settings.json` |

ChatGPT'nin web sitesi bilgisayarındaki bir programa bağlanamaz, orada çalışmaz. ChatGPT'nin masaüstü uygulaması yerel
sunucuları Codex'in ayar dosyasından okur: `.codex/config.toml` içine `[mcp_servers.beyin]` başlığını, altına aynı
`command` ve `args` değerlerini `command = "..."` ve `args = [...]` biçiminde yaz.

Kaldırmak için ayar dosyasından `"beyin"` kaydını sil. Notların yerinde kalır.

## Ne yapabilir?

| Araç | İş |
| --- | --- |
| `search` | Notlarda arar, en çok 8 sonuç verir |
| `read` | Bulunan bir notun tamamını okur |
| `today` | Günü gelmiş ve gecikmiş görevleri, bugünün tarihini taşıyan notları listeler |
| `remember` | `notes/` klasörüne yeni bir not yazar. Var olan bir notu değiştiremez ya da silemez |

Her çağrı önce kasayı eşitler, az önce yazdığın not da bulunur. Bir çağrı küçük bir kasada bir saniyeden kısa sürer.

## Gizlilik

Uygulama bulduğu notu kendi şirketinin modeline gönderir. Bu yüzden şu notlar hiç verilmez, adları da söylenmez:

- `visibility: private`, `remote_allowed: false`, `sensitivity: high` ya da `trust: untrusted` taşıyanlar
- Beyin'in "gizlilik uyarısı" verdiği notlar (`gizlilik: gizli` gibi, isteği belli ama notu gizlemeyen satırlar)
- `.beyin-remote.json` içinde yerel kalsın dediğin klasörler, Beyin'in aramadığı klasörler (`Finans`, `Özel` gibi)
- `daily/` günlükleri ve iş kayıtları
- içinde tanınan bir parola ya da anahtar olan notlar. Bu süzgeç her sırrı tanımaz

Uygulama `remember` için onay sorarsa kaydedilecek metne bak. Kaydedilen not, öteki notların gibi bütün ajanlarına görünür.
