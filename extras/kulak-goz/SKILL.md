---
name: kulak-goz
description: Ajanın ses dinleyememe ve video izleyememe eksiğini Antigravity CLI (agy, Gemini) ya da Codex CLI (GPT Astra) ile kapatır. Dosyayı modelin okuyabileceği hale getirir, modele dinletir ya da izletir, cevabı zaman damgalı bulgu listesine çevirir ve her bulguyu kaynaktan doğrulatır. Tetik - "videoyu izle", "sesi dinle", "taslağı denetle", "tekrarları bul", "bu videodan öğren", "kulak göz kur", "agy ile izle", "Astra ile izle", "Codex ile dinle". Kullanma - yalnız döküm çıkarmak (Whisper gibi yerel araç daha ucuz), görsel ya da video üretmek, ses seviyesi ölçmek.
---

# Kulak ve göz

Sen ses dinleyemez, video izleyemezsin. Antigravity CLI (`agy`) ses ve video dosyasını doğrudan
okuyan Gemini modellerini terminalden çağırabilir. Bu skill onu senin alt ajanın gibi kullanmanın
standart yoludur. Bütün işi bu klasördeki `kulak_goz.py` yapar; yalnız Python standart kütüphanesi,
ffmpeg ve `agy` ister. `agy` yerine Codex CLI de kullanılabilir: aşağıdaki "Motor seçimi" bölümü.

Komutlarda `kulak_goz.py` bu skill klasöründeki dosyadır (ör. `.agents/skills/kulak-goz/kulak_goz.py`).
Windows'ta `python3` yerine `py -3` kullan.

## Motor seçimi

| | `--motor agy` (varsayılan) | `--motor codex` |
| --- | --- | --- |
| Model | Gemini (`gemini-4-neon-high`) | GPT Astra (`gpt-6.3-astra`) |
| Ne ister | Antigravity CLI ve açık oturum | Codex CLI, `codex login` ve hesapta OpenAI'ın Video Understanding aracı |
| Dosya nereye gider | Google | OpenAI |
| Kota | Antigravity | Codex |
| Dosyayı nasıl okur | Tamamını tek seferde | Pencere pencere; baktığı kısım denetlenir |
| Dilim | ses 10 dk, video 4 dk | ses 5 dk, video 2 dk |

Kullanıcı motor söylemediyse varsayılanı kullan. "Astra ile", "Codex ile" derse `--motor codex` ver. `agy` kurulu
değilse Codex'e kendin geçme: dosyanın OpenAI'a yükleneceğini ve Codex kotasından düşeceğini söyle, kabul ederse
`--motor codex` ver. Motor değişince dosyanın gittiği şirket de değişir: bir motor için alınan onay ötekini
kapsamaz. Kalıcı seçim için `KULAK_GOZ_MOTOR=codex` ortam değişkeni yeter. Bütün komutlar aynıdır:

```text
python3 kulak_goz.py kontrol --motor codex
python3 kulak_goz.py dinle <dosya> --motor codex --istek dinle-tekrar
python3 kulak_goz.py izle <dosya> --motor codex --istek izle-taslak
```

Codex motorunda model yalnız video aracını kullanır. Betik her çağrıda kabuğu, eklentileri, tarayıcıyı ve hesaba
bağlı öteki uygulamaları (e-posta, takvim, dosyalar) kapatır, kullanıcının Codex ayarlarını ve MCP sunucularını
yüklemez, salt okunur kum havuzunda ve onaysız çalıştırır. Araçlar kapatılamazsa model hiç çağrılmaz.

## Akış

1. **Kontrol.** Oturumda ilk kez kullanıyorsan `python3 kulak_goz.py kontrol` çalıştır. ffmpeg,
   ffprobe ve `agy` var mı, oturum açık mı, kota ne kadar, seçili model listede mi, hepsini söyler.
   Eksik zorunlu araç varsa çıkış kodu 1'dir; kurulum ipucunu kullanıcıya ilet, onun adımı olanı
   onun yerine yapma.
2. **Gizlilik ve kota.** Aşağıdaki "Gizlilik" bölümünü uygula. Uzun işten önce tahmini çağrı sayısını
   söyle (`--kuru` bunu ve ilk isteği gösterir, çağrı yapmaz).
3. **Sor.**
   - Konuşma, podcast, seslendirme: `python3 kulak_goz.py dinle <dosya> --istek dinle-tekrar`
     (ya da `dinle-icerik`). Ses, ekranında yalnız kaynağın mutlak saati akan küçük bir videoya
     sarılır; model zamanı saatten okur.
   - Video: `python3 kulak_goz.py izle <dosya> --istek izle-taslak` (ya da `izle-soguk`,
     `referans-ses`, `referans-goruntu`). 640x360 (yükseklik 360), 4 fps, AAC sesli kopya ve
     örtüşen 4 dakikalık dilimler hazırlanır.
   - Kendi görevin: `--soru "..."`. Hazır isteklerin listesi: `python3 kulak_goz.py istekler`.
   - Kısa bir dosyaya tek soru: `python3 kulak_goz.py sor <dosya> "soru"`.
4. **Oku.** Komut sonunda `bulgular.md` yolunu basar; `bulgular.json` aynı klasörde yanındadır. Her bulguda `an`, `tur`,
   `not`, varsa `alinti`, `guven`, `dilim` ve `dogrulama: "bekliyor"` vardır. Örtüşmede iki dilim
   aynı yerde farklı şey söylediyse ikincisi `birlesen` altında durur. `zaman_notu` varsa zaman
   dilimin dışına düştü ya da saatten okunmadı; o anı `--cevre` ile geniş tara.
5. **Doğrula.** Aşağıdaki "Bulgu iddiadır" kuralı. Doğruladığın bulgunun `dogrulama` alanını
   `"dogru"` ya da `"yanlis"` yap.
6. **Söyle.** Kullanıcıya yalnız doğruladıklarını kesin dille söyle. Doğrulayamadıklarını "model
   böyle dedi, karede göremedim" diye ayrı yaz.

Yeniden çalıştırınca biten dilimler atlanır; kota bitip yarım kalan iş, sıfırlanmadan sonra aynı
komutla tamamlanır.

## Bulgu iddiadır

Model "3:12'de özel bir pencere görünüyor" dediyse bunu kullanıcıya hemen aktarma.

- **Görüntü bulgusu:** `python3 kulak_goz.py kare <kaynak-video> 3:12` ile o anın tam çözünürlüklü
  karesini (o an ya da hemen sonraki kare) çıkar ve kareye kendin bak. Bütün bulgular için: `kare <kaynak-video> --bulgular
  <bulgular.json>`. Zaman ±1 sn kayabilir; görmezsen `--cevre 1` ile önceki ve sonraki saniyeye bak.
  Modelin okuduğu harf ve rakamlar yanlış olabilir; metni kareden oku.
- **Söz bulgusu:** Alıntı verdiyse alıntıyı dökümde ya da dalga biçiminde ara. Zaman damgasına değil
  söze güven; kesim sınırını sözün kelime zamanlarından çıkar.
- `ihlal` işaretli bulgu: model verilen dosya dışında bir araç kullandı. Bu dilimin sonucunu
  kullanıcıya bildir, bulgularına ayrıca kuşkuyla bak.
- Dilim durumu `okunmadi`: model dosyayı hiç açmadan cevap verdi ya da (Codex motorunda) dilimin tamamına
  bakmadı. Bu dilimin cevabı kullanılmaz, "bulgu yok" da sayılmaz; yeniden çalıştırınca tekrar sorulur. Okunamayan (JSON olmayan) cevap da
  böyledir.

## Neye güvenilir, neye güvenilmez

Ayrıntı ve tarih [SINIRLAR.md](SINIRLAR.md) içinde. Özet (2 Aralık 2026, Gemini 4 Neon High):

| İş | Güven | Güvenilmezse ne yap |
| --- | --- | --- |
| Taslakta saniye ölçekli hata (boş kare, kalan pencere, yazım hatası, örten bindirme) | Güven, kareyle doğrula | |
| Tekrar ve yanlış başlangıç | Güven (4'te 3; "tekrar kalmadı" garantisi değil) | |
| Ev tarzına uyum | Tarz isteğe yazılırsa | `--tarz` ver |
| Ekrandaki yazı | Yeri doğru, harfleri kareden oku | `kare` |
| Geçişin yeri ve türü | Yardımcı | |
| Müzik ve efekt seviyesi | Güvenme | ffmpeg ile ölç (ör. `ebur128`, `volumedetect`) |
| Kısa ses efekti | Güvenme | Dalga biçimine ya da kulağa bırak |
| Kesim ek yerinin temizliği | Güvenme | Dalga biçimine bak |
| 1-10 karelik sızıntı | Güvenme | Şüpheli aralığı kare kare tara |
| Takılma, akıcılık, tempo | Güvenme | Kullanıcı gözüyle izlesin |

## Kötü soru sorma

Seviye ("müzik yüksek mi"), akıcılık ("takılıyor mu") ve tek karelik olay ("bir anlık bir şey var mı")
sorma. Model bunlara kendinden emin ama rastgele cevap verir. Hazır istekler her çağrıya "seviyeyi
yargılama, yalnız içeriği anlat, emin değilsen uncertain de" kuralını ekler; kendi `--soru` metnine de
bu tür soru koyma.

## Hazırlık kuralları

`dinle` ve `izle` bunları kendisi uygular. Elle `agy` çağıracaksan da aynı kurallar geçerli:

- Dosya 100 MB'tan küçük olmalı; daha büyüğü okunmuyor. `hazirla` her dilimi 95 MB altında tutar,
  aşarsa durur ve `--dilim` ya da `--yukseklik` önerir.
- Uzun dosya örtüşen dilimlere bölünür (varsayılan 15 sn örtüşme) ve istekte dosyanın bir kesit olduğu
  yazılır. Böylece "ses kelime ortasında başlıyor" türü sahte bulgu azalır; örtüşmede iki dilimin
  bildirdiği aynı bulgu teke indirilir.
- 75 saniyeden uzun ses tek başına verilmez: saatli videoya sarılır (`dinle` bunu yapar). `dinle`
  varsayılan olarak 10 dakikalık dilim kullanır; saatli yöntem 300 sn ve 19 dakikalık dosyada
  ölçüldü, 10 dakika bu ikisinin arasında seçilmiş bir varsayılandır.
- Videoda kaynağın mutlak zamanını köşede görmek istersen `izle --saat`.
- Ev tarzı varsa iki üç cümleyle bir dosyaya yaz ve `--tarz <dosya>` ver.
- Çalışma kopyaları ve `kare` ile çıkarılan kareler varsayılan olarak `~/kulak-goz-is/` altında durur. Vault
  içine koyma; `--is` ile vault dışında bir klasör seç. İş bitince kullanıcıya bu klasörü silebileceğini söyle.

## Gizlilik

**`agy` motoru:** Dosya Google'a gider. Antigravity koşullarına göre (8 Aralık 2026'da okundu,
https://antigravity.google/terms, madde 5) Google gönderilen içeriği, etkileşim verisini ve geri
bildirimi ürünlerini ve makine öğrenimi teknolojilerini değerlendirmek, geliştirmek ve iyileştirmek
için kullanır; Google çalışanları ve yüklenicileri bunları görebilir. Sayfa gizli bilgi ya da bir
incelemecinin görmesini istemeyeceğin bir şey göndermemeyi söyler. Bu kullanımı ayarlardan
değiştirmek mümkündür; Google veriyi hizmeti sunmak için yine kullanır. İş hesapları (Gemini iş
planları, Google Cloud, Workspace) yöneticilerinin koşullarına tabidir. Sayfa ücretsiz ve ücretli
bireysel planı ayırmaz; ayrım varmış gibi konuşma.

**`codex` motoru:** Dosya OpenAI'a yüklenir. OpenAI'ın yardım sayfasına göre (24 Aralık 2026'da okundu,
https://help.openai.com/en/articles/5722486) bireysel ChatGPT hesaplarında içerik model eğitiminde
kullanılabilir; ChatGPT'deki "Improve the model for everyone" tercihi Codex konuşmalarına da uygulanır ve
ayarlardan kapatılabilir. ChatGPT Business, Enterprise ve Edu ile API içeriği varsayılan olarak eğitimde
kullanılmaz. Yüklenen dosyanın ne kadar saklandığı burada doğrulanmadı; sorulursa bilmediğini söyle.

Bu yüzden:

- Yayımlanmamış ya da özel bir kaydı ilk kez göndermeden önce kullanıcıya bir cümleyle söyle:
  "Bu dosya Antigravity üzerinden Google'a gidecek; koşullara göre insan incelemecisi görebilir.
  Göndereyim mi?" Codex motorunda: "Bu dosya Codex üzerinden OpenAI'a yüklenecek; hesap ayarına göre model
  eğitiminde kullanılabilir. Göndereyim mi?" Açık onay gelmeden gönderme. Aynı oturumda aynı tür malzeme için tekrar sorma.
- İçinde parola, anahtar, token, müşteri verisi ya da kişisel veri olduğunu bildiğin dosyayı hiç
  gönderme. Önce o bölümü kes ya da bulanıklaştır.
- Kullanıcının planının veri koşullarını bilmiyorsan bilmediğini söyle.

## Kota

`kontrol` kalan haftalık ve beş saatlik Gemini kotasını gösterir (kota harcamaz). Uzun işten önce
bak ve tahmini çağrı sayısını söyle: her dilim bir çağrıdır. Ölçüm: 21 dakikalık 720p video yaklaşık
150 bin token, 20 dakikalık ses yaklaşık 60 bin token. Kota bitince komut kalan dilimleri çağırmaz,
"kota doldu" der ve 2 ile çıkar; sıfırlanınca aynı komutu yeniden çalıştır.

`kontrol --motor codex` Codex kotasını gösterir ve model çağırmaz. Codex her adımda önceki kareleri ve sesi
bağlamda taşır; rapordaki token sayısı önbellekten gelen kısmı içermez.

## Antigravity koşulları

8 Aralık 2026'da https://antigravity.google/terms sayfasında okunan hali (sayfada yürürlük ya da
güncelleme tarihi yazmıyor), madde 6:

- İzinli: değiştirilmemiş Antigravity'yi desteklenen arayüzleriyle çalıştırmak. Buna başka bir
  ajandan araç ya da alt ajan olarak çağırmak, CLI'ı başsız (`agy -p`) kullanmak, ACP ile üçüncü taraf
  arayüze sarmak ve desteklenen özelleştirme yollarıyla yapılandırmak dahildir. Bu skill bunu yapar.
- Yasak: OAuth jetonu gibi yetki ve kimlik bilgilerini resmi çalışma ortamı dışında başka yazılımda
  kullanmak; çalışma ortamını değiştirmek ya da atlatmak; CLI'ı dış bir ajan döngüsüne ham model
  vekili ya da çıkarım arka ucu yapmak; bir hakkı kullanıcılar arasında paylaşmak, havuzlamak ya da
  satmak. Yaptırım: Antigravity erişiminin askıya alınması, itiraz yolu açık.

Kullanımın bu çizgiye yaklaşıyorsa (ör. `agy`'yi sürekli çalışan bir hizmetin arkasına koymak)
koşulları yeniden oku.

## Komutlar

| Komut | İşi |
| --- | --- |
| `kontrol [--json]` | Araç, oturum, kota ve model kontrolü; zorunlu eksikte çıkış 1 |
| `istekler` | Hazır istekleri listeler |
| `hazirla <dosya> [--is K] [--tur ses/video] [--saat]` | Dilim kopyaları ve `plan.json` |
| `dinle <dosya> [--istek ad / --soru "..."]` | Sesi saatli videoya sarıp dinletir |
| `izle <dosya> [--istek ad / --soru "..."] [--saat]` | Videoyu dilim dilim izletir |
| `sor <dosya> "soru"` | Kısa dosyaya tek soru, tek çağrı; Codex motorunda yalnız `.mp4` |
| `kare <video> [an ...] [--bulgular dosya] [--cevre sn]` | Kaynaktan tam çözünürlüklü kare |
| `sinav [--hizli] [--tohum N]` | Bu makinede, bu modelle ölçüm (2 ya da 3 çağrı, Codex motorunda 2); `--tohum` aynı sınavı tekrarlar |

Ortak seçenekler: `--motor agy/codex` (varsayılan `agy`, ya da `KULAK_GOZ_MOTOR`), `--model` (`agy` için
varsayılan `gemini-4-neon-high` ya da `KULAK_GOZ_MODEL`; `codex` için `gpt-6.3-astra` ya da
`KULAK_GOZ_CODEX_MODEL`), `--dil tr/en`, `--tarz <dosya>`, `--paralel 2`, `--dilim`, `--ortusme`, `--yeniden`,
`--kuru`. Model adları eskir: `kontrol` seçili model listede yoksa uyarır.

Kendi isteğini `istekler/` klasörüne `.txt` olarak ekleyebilirsin. `#` ile başlayan satırlar açıklamadır,
modele gitmez. Komut her isteğe dosya adını, "başka araç kullanma", kesit notunu, zaman biçimini,
"seviyeyi yargılama, emin değilsen uncertain de" kuralını ve JSON cevap biçimini kendisi ekler.
