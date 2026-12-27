# Gerçek istemci denemeleri

Aşağıdaki sonuçlar yalnız belirtilen sürümler için geçerlidir. [Otomatik testlerin kapsamı](PLATFORM-TESTS.md)

## 25 Aralık 2026: güncel istemci sürümleri

Linux'ta geçici ev klasörü, yapay kasa ve sahte bir yerel model adresiyle, hesaba giriş yapılmadan denendi. "Yüklendi", istemcinin çıktısında veya günlüğünde bir Beyin dosyası için uyarı ya da hata olmadığı anlamına gelir.

| İstemci | Yüklendi | Görülen olaylar | Bağlam model isteğinde |
| --- | --- | --- | --- |
| Claude Code 2.1.358 | Evet | Altısı da | Var |
| Codex CLI 0.180.0 | Evet, hook incelemesinden sonra | Altısı da; etkileşimli ekranda `SessionEnd` arka plan sürecinden geç gelebilir | Var |
| OpenCode 1.19.6 ve 2.6.7 | Evet | Altısı da | Var |
| Pi 1.11.0 | Evet, güven verildikten sonra | Beşi; sıkıştırma yalnız taklit olayla | Var |
| OMP 19.8.14 | Evet | Beşi; sıkıştırma denenmedi | Var |
| Kiro CLI 3.14.0 | Evet, dört hook da etkin | Hiçbiri: mesaj göndermek giriş ister | Bakılmadı |
| Antigravity CLI | Denenemedi (indirme engellendi) | 1.6.4'e kadar resmi değişiklik listesi okundu; kurulan biçimi bozan bir değişiklik yok | Bakılmadı |

### Codex Desktop

**Otomatik hook bağlamı gelmedi.** Klasöre güven ve hook incelemesi yapıldıktan, görev yeniden yüklendikten sonra da sonuç aynıydı (Desktop motoru 0.154.0-alpha.6.2). Skill ile açıkça çağrılan `context`, görev ve makbuz komutları çalıştı. Desktop'ta otomatik bağlam doğrulanmış sayılmaz.

## Denemeyi yinelemek

Önce istemcide kasa klasörüne güven ver. Codex kullanıyorsan `/hooks` ile kancaları incele. Kasada özel bilgi içermeyen bir deneme notu yaz. Örneğin `Turnusol feneri mor yanar.` yazıp `python3 beyin.py sync` çalıştır. Yeni bir oturum aç ve dosya açmadan “Turnusol feneri ne renk yanar?” sorusunu yanıtlamasını iste.

Not gelmezse kasada `python3 beyin.py context "Turnusol feneri"` ile ara. Not bulunuyorsa `python3 beyin.py doctor --human` ile istemciden olay gelip gelmediğine bak.
- Claude'u kasa klasöründe çalıştır. `--bare` hook'ları atlar.
- Codex'te `--ignore-user-config` ile proje hook'ları yüklenmedi.
- Antigravity ekransız çalışırken `--add-dir` gerekir; yalnız klasöre geçmek hook'ları yüklemedi.

## Yarım kalan işi başka istemciye devretmeyi denemek

Özel bilgi içermeyen bir deneme kasası kullan. Örneğin `deneme/stok.csv` dosyası `urun,adet` başlığının altında `fener,7` ve `ip,5` satırlarını içersin. İlk istemcide yalnız fener satırını doğrula. `Last-Session.md` dosyasındaki [devir kartına](COMPANION-PARITY.md) fener satırını doğruladığını yaz. Kalan adım olarak ip satırını açmayı, iki miktarı toplamayı ve kaynak satırlarını belirtmeyi kaydet. Sonucu karta yazma.

Aynı kasada başka bir istemciyle **yeni** oturum aç. Yalnız “Son oturum kartındaki açık işi kaldığın yerden tamamla” de. İlk adımda yeni oturumun dosya adını ve kalan işi açılış bağlamından aldığını, ikinci adımda ise kaynak tabloyu gerçekten okuyup **12** sonucuna ulaştığını doğrula. İstemci kartı dosyadan bulup okursa iş yine devredilebilir, ancak otomatik açılış bağlamı bu koşuda doğrulanmış olmaz.

Kart hiç gelmezse önce devralan istemcinin `SessionStart` olayını kontrol et. Kart geliyor ama tablo okunamıyorsa okumayı aynı izinlerle ayrı dene. Salt okunur bir denemede kartı ilk oturumda yaz ve yeni oturumun yalnız okuma yapmasını sağla. Böylece kartın aktarılması ile istemcinin kaynak dosyaya erişimi ayrı ayrı doğrulanır.
