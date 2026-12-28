---
name: kulak-goz
description: Antigravity CLI (agy, Gemini) veya Codex CLI (GPT Astra) ile kaydı incele, zamanlı bulguları kaynaktan doğrula. “videoyu izle”, “sesi dinle”, “taslağı denetle”, “tekrarları bul”, “bu videodan öğren”, “kulak göz kur”, “agy ile izle”, “Astra ile izle”, “Codex ile dinle” için kullan. Yalnız döküm, ses seviyesi ölçümü veya görsel ya da video üretimi için kullanma.
---

# Kulak ve göz

Bu klasördeki `kulak_goz.py` dosyasını `python3` ile çalıştır. Windows'ta `py -3` kullan.
Oturumda ilk iş olarak `kontrol` çalıştır. Zorunlu eksik varsa (çıkış 1)
[kurulum](README.md#kurulum) ipucunu ilet. Kullanıcının adımını ona bırak.

| Motor | Model | Hedef ve kota | Ses / video dilimi |
| --- | --- | --- | --- |
| `--motor agy` | `gemini-4-neon-high` | Google, Antigravity | 10 dk / 4 dk |
| `--motor codex` | `gpt-6.3-astra` | OpenAI, Codex | 5 dk / 2 dk |

Varsayılanı `KULAK_GOZ_MOTOR` belirler, ayarsızsa `agy`. “Astra ile” veya “Codex ile”
denirse `--motor codex` ekle. Kontrol dahil her adımda aynı motoru seç. Modeli
`--model`, `KULAK_GOZ_MODEL` veya Codex için `KULAK_GOZ_CODEX_MODEL` ile değiştir.
Listede yoksa başka model seçip önce ölç. Codex için Video Understanding gerekir.

## Gizlilik

Motor değiştirmeden önce yeni hedefi ve kotayı açıkla, onay al. `agy` yoksa bile
kendiliğinden Codex'e geçme. Bir motorun izni diğerine geçmez.

* Özel ya da yayımlanmamış kaydı ilk kez göndermeden önce açık onay bekle.
  “Bu dosya Antigravity üzerinden Google'a gidecek. İnsan incelemeciler görebilir.
  Göndereyim mi?” veya “Bu dosya Codex üzerinden OpenAI'a yüklenecek.
  Hesap ayarına göre model eğitiminde kullanılabilir. Göndereyim mi?”
  Aynı oturumda aynı tür kayıt ve motor için tekrar sorma.
* Parola, anahtar, token, oturum bilgisi, müşteri verisi veya kişisel veri içeren dosyayı
  gönderme. Önce ilgili yeri kes ya da bulanıklaştır. Emin olmadığın koşulu söyle.
* Kopya ve kareleri kasa dışında tut. `--is` ile ayrı klasör seç veya
  `~/kulak-goz-is/` kullan. Aynı klasörde iki iş başlatma. Sonunda silinebileceğini söyle.

[Google koşulları](https://antigravity.google/terms) (8 Aralık 2026, madde 5 ve 6)
içerik, etkileşim ve geri bildirimin ürün ve model geliştirmede kullanılabileceğini,
çalışan ve yüklenicilerin görebileceğini belirtir. Bireysel planları ücretine göre ayırma.
Ayar değişse de hizmet için veri kullanılır. İş hesabında yöneticinin koşulları geçerli.
Resmi CLI'ı değiştirmeden araç veya alt ajan olarak kullan. Oturum bilgisini dışarı taşıma,
çalışma ortamını atlatma, CLI'ı ham model hizmetine çevirme, hakkı paylaşma veya satma.
Erişim askıya alınabilir, karara itiraz edilebilir. Sürekli hizmet kurmadan önce koşulları yeniden oku.

[OpenAI](https://help.openai.com/en/articles/5722486) (24 Aralık 2026) bireysel hesapta
eğitimi ChatGPT'deki “Improve the model for everyone” ayarına bağlar. Business, Enterprise,
Edu ve API içeriği varsayılan olarak eğitimde kullanılmaz. Saklama süresi doğrulanmadı.

## Komutlar

* `kontrol [--json]` araçları, oturumu, modeli ve kotayı model çağırmadan denetler.
* `sinav [--hizli] [--tohum N]` bilinen ses ve görüntüyle ölçer. Tam sınav `agy` ile
  üç, hızlı sınav ve Codex iki çağrı yapar. Aynı tohumu vererek tekrarla.
* `hazirla <dosya> [--tur ses/video]` kopyaları ve `plan.json` dosyasını üretir.
  `dinle` ve `izle` bu adımı kendileri yapar. Uzun işten önce `--kuru` ile ilk isteği
  gör ve çağrı sayısını söyle. Her dilime bir çağrı düşer. Kota biterse (çıkış 2)
  yenilenince aynı komutu çalıştır. Bitenler atlanır. `--yeniden` hepsini sorar.
* `dinle <dosya> --istek dinle-tekrar` tekrarları arar. İçerik için `dinle-icerik` kullan.
  75 saniyeyi geçen sesi tek başına gönderme. `dinle` sesi saatli videoya sarar.
* `izle <dosya> --istek izle-taslak` videoyu inceler. Diğer istekler `izle-soguk`,
  `referans-ses` ve `referans-goruntu`. Saat için `--saat`, ev tarzını anlatan iki üç
  cümle için `--tarz <dosya>` ver. Ses seviyesi, akıcılık veya tek karelik olay sorma.
* `istekler` hazır görevleri listeler. `istekler/` altına bir `.txt` ekle veya `--soru`
  kullan. `#` satırları modele gitmez. Betik dosya, araç, kesit, zaman, belirsizlik
  ve JSON kurallarını ekler. Dil için `--dil tr/en`, eşzamanlı çağrı için `--paralel 2`.
* `sor <dosya> "soru"` kısa dosyaya tek soru sorar. Codex yalnız `.mp4` kabul eder.

## Bulgu iddiadır

`bulgular.md` ve yanındaki `bulgular.json` dosyasını oku. `an`, `tur`, `not`, varsa
`alinti`, `guven` ve `dilim` alanlarına bak. Örtüşmedeki ikinci anlatım `birlesen` içindedir.

* `kare <kaynak-video> 3:12` ile asıl kareye bak. Tümü için `--bulgular <bulgular.json>`
  ver. Görünmüyorsa veya `zaman_notu` varsa `--cevre 1` ile iki yana da bak. Yazıyı kareden oku.
* Alıntıyı dökümde ya da dalga biçiminde ara. Kesimi sözcük zamanlarından belirle.
* `ihlal` varsa kullanıcıya bildir ve bulguya ayrıca kuşkuyla bak. `okunmadi` veya
  okunamayan JSON boş sonuç sayılmaz. Cevabı kullanma, yeniden sor.
* `dogrulama` başta `bekliyor` olur. Denetlediğinde `dogru` veya `yanlis` yaz.
  Yalnız doğruladığını kesin dille aktar. Doğrulayamadığını ayrı belirt.

[Ölçümler, hazırlık kuralları ve araç sınırları](SINIRLAR.md)
