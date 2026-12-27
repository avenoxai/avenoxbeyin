# three.js motoru

Claude Code, Codex veya Antigravity ile 3B sahne kurabilirsin. Ajan sahneyi tarayıcıda
açar, kareleri inceleyip düzeltir. Hareket tek saate bağlıdır. Aynı ana dönebilir,
referans görselle karşılaştırabilir ve karakteri önce boş bir döner tablada görebilirsin.

## Kurulum

Bu isteğe bağlı paketi kurulu kasanda içe aktar. Windows'ta `python3` yerine `py -3` kullan.

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/threejs-motoru
```

Ajanına **"three.js motorunu kur"** de. Ajan kasa dışında bir proje açar, şablonu
kopyalar ve araçları denetler. Elle denetlemek için şu komutu kullan.

```text
python3 .agents/skills/threejs-motoru/arac/kontrol.py --proje <proje klasörü>
```

Python 3.11+, Node 18+, npm ve kurulu Chrome veya Edge gerekir. Projede
`npm install three playwright-core` ve [topluluk paketleri](TOPLULUK.md)
dışarıdan kod indirir. Ajan önce onayını alır. Playwright ffmpeg'i yalnız kayıt için gerekir.

## Denemek için

- "Şu görselden sahne yap. Her turda ikisini yan yana koy."
- "Parkta bisiklet süren bir karakter yap. Önce [döner tablada](KAHRAMAN.md) göster."
- "20 saniyelik kesintisiz döngü yap. [Işık, malzeme ve kamerayı](TAKTIKLER.md) incele."

[Çalışma düzenini](SKILL.md) kendi kopyanda değiştirebilirsin. Araçlar yalnız
127.0.0.1'de proje dosyalarını sunar. Dışarıdan görsel üretme kararı senindir.
Paket three r187 ile denendi. Windows ve Linux'ta yalnız birim testleri yapıldı.
Akıcılığı kendi donanımında dene. Kayıt sessizdir, sesi ayrıca dinle.
