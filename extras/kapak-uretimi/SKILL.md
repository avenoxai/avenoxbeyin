---
name: kapak-uretimi
description: YouTube kapağı ve benzeri görsel seçeneklerini toplu ve denetimli üretme akışı. Üç yol - OpenAI görsel API'si ile paralel (anahtar ister, ücretli), Codex alt ajanlarıyla (Codex üyeliğinin kotasından) ya da Antigravity CLI (agy) çağrılarıyla (Antigravity kotasından); Codex ve agy yolunda en çok 3 aynı anda. Brif, pilot, tarama, denetim, revizyon ve teslim adımlarını tek bir çıktı düzeniyle yürütür. Tetik - "kapak üret", "thumbnail", "kapak seçenekleri", "40 farklı açı", "A/B için kapak", "Codex ile görsel üret", "Antigravity ile görsel üret", "toplu görsel". Kullanma - video üretimi, tasarım defteri tutma (gorsel-tasarim paketi), tek not kaydetmek (beyin).
---

# Kapak üretimi

Bu skill stil, karakter ya da marka getirmez. Yalnız mekaniği taşır: iş tanımı, pilot, toplu üretim,
denetim, revizyon ve teslim. Stil kullanıcıdan gelir. Kasada `gorsel-tasarim` skill'i kuruluysa ve bu
proje için bir tasarım defteri varsa onu aç: onaylı kararları, referansları ve yasakları oradan al,
kullanıcının kabul ettiği düzeltmeyi oraya yaz. Kurulu değilse bu skill tek başına çalışır.

Bütün işi `uret.py` yapar (yalnız Python standart kütüphanesi). Komutları bu skill'in klasöründen
çalıştır ya da betiğin tam yolunu ver.

```text
python3 uret.py kontrol                         # hangi yol hazır
python3 uret.py api   <iş tanımı> --out <klasör> [--kuru]
python3 uret.py codex <iş tanımı> --out <klasör> [--kuru]
python3 uret.py agy   <iş tanımı> --out <klasör> [--kuru]
python3 uret.py denetle <klasör>
python3 uret.py teslim <klasör> <id> [<id> ...]
```

Windows'ta `python3` yerine `py -3` kullan.

## 1. Brif önce

Üretime geçmeden kullanıcıdan şunları netleştir: çıktı nerede kullanılacak, boyut, görselin üstündeki
yazı (harfi harfine), referans görseller, yasaklar (istenmeyen yazı, logo, renk, yüz). Görsel modeli
dosya açmaz ve sohbeti görmez: brifte olmayan şey model için yoktur. Bu yüzden her şeyi isteğin
içine yaz. Bütün işlere ortak olan kısmı bir dosyaya koy ve `--ortak` ile ver.

İstekte şunlar hep bulunsun: görselin kullanım yeri ve oranı, yazı tırnak içinde ve "exactly" ile,
başka yazı ve filigran olmaması, "fully opaque, no transparency". Referans verdiysen hangisinin ne
olduğunu sırayla söyle ("reference 1 is ..., reference 2 is ...").

## 2. İş tanımı

Üç biçimden biri:

- `--temel T.txt --acilar A.txt`: T ortak sahne, A'nın her dolu satırı bir varyasyon (`v01`, `v02`, ...).
  `#` ile başlayan satır yorumdur.
- `--prompts klasör/` ya da `--prompts a.txt b.txt`: her `.txt` bir iş, iş adı dosya adı.
- `--jobs isler.jsonl`: satır başına `{"id", "prompt" ya da "prompt_file", "refs", "model", "size", "quality"}`.
  Göreli yollar JSONL dosyasının klasörüne göredir. `prompt_file` o klasörün içinde olmalı; `refs`
  başka yerde olabilir ama PNG, JPEG ya da WebP görseli olmalı (en çok 50 MB). `--kuru` her işin okuyacağı
  dosyaları tam yoluyla gösterir. `model` yalnız API yolunda kullanılır.

`--refs` her işe aynı referansları ekler. Örnek dosyalar [ornek](ornek/) klasöründe.

## 3. Yol seçimi

`uret.py kontrol` hangi yolun hazır olduğunu söyler. Anahtarın değerini asla basmaz, sen de basma.

- Tek görsel ya da yorum isteyen bir konsept: Codex yolu ya da kendi görsel aracın yeter.
- 8 ve üstü seçenek, açı ya da poz taraması, A/B seti: API yolu (`--paralel` varsayılan 8).
- Anahtar yoksa: Codex yolu, aynı anda en çok 3 iş.
- Ne anahtar ne Codex var ama Antigravity hesabı var: agy yolu, aynı anda en çok 3 iş. Referans görsel
  gerekiyorsa agy yolu uygun değil (denenmedi, betik reddeder).

Üretimden ÖNCE aynı komutu `--kuru` ile çalıştır ve kullanıcıya iş sayısını ve neye mal olacağını
söyle. Para harcayan toplu işi kullanıcının onayı olmadan başlatma. Codex ve agy yolu para harcamaz ama
kullanıcının Codex ya da Antigravity kotasından düşer; bunu da söyle.

Üç yolun farkı:

| | API yolu | Codex yolu | agy yolu |
| --- | --- | --- | --- |
| Gereken | `OPENAI_API_KEY` ortam değişkeni | Kurulu ve oturum açık `codex` | Kurulu ve oturum açık `agy` |
| Ödeme | Kullandıkça, API hesabından | Codex üyeliğinin kotasından | Antigravity kotasından |
| Aynı anda | Varsayılan 8, en çok 32 | En çok 3 | En çok 3 (fazlası denenmedi) |
| İstek | Kelimesi kelimesine gider | Codex kendi aracına iletirken yeniden yazar | agy kendi görsel alt ajanına iletirken yeniden yazar |
| Boyut ve kalite | Sabit, istenen gider | Codex kendisi seçebilir | agy seçer, yalnız oran istenir |
| Referans görsel | Var | Var | Yok |

## 4. Pilot kuralı

Taramadan önce 2 ya da 3 görsel üret (örneğin `--acilar` dosyasının ilk üç satırı), aç, brife göre
denetle, kullanıcıya göster. Onaydan sonra taramayı başlat. Varyasyonlar farklı fikir, poz ya da
kadraj olmalı; aynı kapağın kırk farklı cümlesi değil.

## 5. Her tur yeni klasör

Her tur için yeni bir `--out` klasörü aç (`tur1`, `tur2-acilar`, ...). Önceki turun üstüne yazma.
Aynı komutu aynı klasörde yeniden çalıştırmak yalnız eksik, hatalı ve kopya işleri yeniden üretir;
bitmiş iş atlanır. Bitmiş bir görsel sonradan elle değiştirildiyse ya da bir işin `<id>.png` dosyasını
sen koyduysan o da atlanır ve üstüne yazılmaz (boş ya da yarım kalmış PNG dosyası yeniden üretilir); betik elle
değişen, hatalı işin yerine konan ya da içeriği PNG olmayan dosyayı uyarıyla bildirir. Yalnız o işi yeniden
üretmek için dosyayı klasörden taşı, aynı komutu çalıştır. Bu yarıda kalan turu tamamlamak içindir, yeni tur için değil. `--yeniden`
bitmiş işlerin de üstüne yazar; yalnız kullanıcı isterse kullan.

Çıktı düzeni üç yolda da aynı:

- `<id>.png`: asıl görsel
- `istek/<id>.txt`: gönderilen tam istek
- `manifest.json`: her işin durumu (`tamam`, `atlandi`, `hata`, `kopya`), gerçek boyut, alfa, md5, süre;
  API yolunda kullanım ve maliyet
- `index.html`: seti yan yana görmek için galeri
- `onizleme/<id>.jpg`: ffmpeg ya da macOS sips varsa 1280 genişlikte opak önizleme
- `kayit/<id>.log`: yalnız Codex ve agy yolunda, alt ajanın çıktısı; agy yolunda ayrıca `kayit/<id>.json`

Betik her işi biter bitmez diske ve manifest'e yazar. Kendi görsel aracınla üretiyorsan sen de öyle
yap: her görseli geldiği anda kaydet, aracın döndürdüğü TAM yolu kullan, "en yeni dosyayı seç"
yöntemini kullanma (paralel işler aynı önbelleği paylaşır).

## 6. Denetim

`uret.py denetle <klasör>` şunlara bakar: gerçek boyut ve oran (dosya başlığından), alfa kanalı,
kopya görsel (md5), dosya boyutu, manifest'te olup dosyası olmayan ya da hata almış iş. Hata varsa
çıkış kodu 1'dir.

Betik yazıyı ve içeriği göremez. Her görseli aç ve bak:

- Yazı birebir mi? Türkçe harflere tek tek bak, özellikle İ, Ş, Ğ, Ü, Ö, Ç. Büyük İ'nin noktası
  düşebilir; yazı bir harf bile farklıysa görsel reddedilir.
- Telefonda küçük boyutta okunuyor mu?
- Logo ve referanstaki kimlik doğru mu?
- İstenmeyen yazı, filigran, arayüz parçası var mı?

Tuzaklar:

- **İstenen boyut kanıt değildir.** Gerçek boyutu `denetle` ile ölç. Codex yolu istenenden farklı
  bir boyut döndürebilir, agy yolu istenen boyutu hiç dikkate almaz (ölçümde hep 1344x756, yalnız oranı
  uyar). Yükleme kopyası için `teslim` ölçekler.
- **Saydam arka plan.** Model bazen alfa kanallı (RGBA) PNG döndürür. Siyah zeminde temiz görünür ama
  düz JPG'ye çevirince saydam yerler gri leke olarak çıkabilir. `denetle` alfa kanalını işaretler;
  `teslim` ve önizleme görseli ffmpeg ile koyu bir zemine düzleştirir (sips bunu yapamaz, durur). Son kontrolü kullanıcının açacağı JPG üzerinde yap.
- **Kopya.** Paralel işlerde iki iş aynı dosyayı alabilir. Betik aynı md5'i taşıyan üretilmiş
  işleri `kopya` sayar; yeniden çalıştırınca onları yeniden üretir. Elle koyduğun aynı dosyaları `denetle` bildirir. Tekrar olursa `--paralel 1` kullan.
- **Çok küçük dosya.** 100 KB altı PNG, Codex'in görsel aracı yerine kodla çizdiği anlamına gelebilir.

## 7. Revizyon

Seçilen görselin TAM dosyasını referans ver, değişecek TEK şeyi adlandır, gerisinin aynı kalmasını
iste. Sonucu `-v2` ekiyle kaydet, aslın üstüne yazma. JSONL dosyasını turun klasörüne koyup aynı
klasörü `--out` verirsen revizyon aslının yanına yazılır ve manifest'e eklenir; diğer kayıtlar korunur.
Örnek bir `--jobs` satırı (göreli yol JSONL dosyasına göredir):

```json
{"id": "v03-v2", "prompt": "Keep everything in reference 1 exactly as it is. Change only the headline color to white.", "refs": ["v03.png"]}
```

Revizyonu iki görseli yan yana koyarak denetle.

## 8. Teslim

`uret.py teslim <klasör> <id> ...` seçilenlerden `teslim/<id>.jpg` yapar: varsayılan 1280x720, opak,
2 MB altı. Asıl PNG'ye dokunmaz. Oran tutmuyorsa esnetmez, durur; ortadan kırpmak için `--kirp`.
Kullanıcı seçmeden "bitti" deme. Teslimden sonra `denetle` teslim kopyalarını da kontrol eder.

## 9. Gizlilik ve hak

- İstek ve referans görseller API ve Codex yolunda OpenAI'ye, agy yolunda (yalnız istek, referans yok)
  Antigravity üzerinden Google'a gider; Google bunu koşullarına göre kullanabilir. Özel ya da başkasına ait bir görseli
  kullanıcının açık onayı olmadan referans verme.
- Gerçek kişilerin yüzü, tescilli logo ve karakter içeren isteklerde kullanıcıyı uyar.
- Anahtarı yalnız ortam değişkeninden oku. Sohbete, dosyaya, loga, manifest'e yazma; kullanıcı
  sohbete yapıştırırsa iptal edip yenilemesini öner.
- agy yolunda istek ajana komut olarak değil, işaret satırları arasında çizilecek resmin tarifi (veri) olarak
  gider. agy başsız koşuda kullanıcının kayıtlı agy ayarlarını uygular; betik bu koşu için onları daraltır:
  `--settings` ile `toolPermission: strict` (yalnız bu oturum, kaydedilmez; onay isteyen her araç reddedilir),
  `--sandbox`, `--disable-slash-commands`, `--mode accept-edits`. Ajan her iş için boş bir geçici klasörde,
  yalnız sistemin ve agy oturumunun ihtiyacı olan ortam değişkenleriyle çalışır (GH_TOKEN gibi anahtarlar
  verilmez). agy bir işlemi reddettiyse (`denied_actions`) iş `hata` olur ve görsel alınmaz: istekte ajana
  komut veren bir cümle olabilir, `istek/<id>.txt` dosyasına bak. Görseli betik agy'nin konuşma klasöründen
  kendisi alır. Bu daraltmayı aşmak için agy'nin ayarlarını gevşetme.
- Codex yolu varsayılan olarak `workspace-write` ile çalışır: ajanın kabuk komutları yalnız o işe ayrılmış
  geçici bir klasöre yazabilir, ağa çıkamaz; görseli çıktı klasörüne betik kopyalar (bağlantıyı kabul
  etmez). Sandbox'ın dışında çalışan yollar o koşu için
  kapatılır: yükseltme isteği (`approval_policy=never`), kullanıcının Codex ayarlarındaki MCP sunucuları,
  eklentiler, uygulama bağlayıcıları ve tarayıcı; kapatılamazsa ajan başlamaz ve betik
  nedenini yazar. Kullanıcının Codex izin kuralları bu kipte uygulanmaz (`--ignore-rules`), çünkü bir
  izin kuralı komutu sandbox dışında çalıştırır. Brif, not ya da
  başkasının görseli dışarıdan gelebilir; `--sandbox danger-full-access` diskte tam erişim verir,
  yalnız kullanıcı açıkça isterse ve istek ile referanslar ona aitse kullan, kullanıcıya söyle.

## Model adları ve ölçümler

Model adları ve fiyatlar `uret.py` dosyasının başında tek yerde, tarihleriyle durur. `--model` ile
tam ad verilebilir; varsayılanı `KAPAK_API_MODEL`, `KAPAK_CODEX_MODEL` ve `KAPAK_AGY_MODEL` ortam değişkenleri değiştirir.
`codex` PATH'te değilse `--codex-bin` ya da `KAPAK_CODEX_BIN`; `agy` için `--agy-bin` ya da `KAPAK_AGY_BIN`.
agy görselleri `~/.gemini/antigravity-cli/brain/<konuşma>/` altına yazar; başka yerdeyse `KAPAK_AGY_BRAIN`.

Bilinen tek karşılaştırmalı ölçüm (3 Aralık 2026, aynı istek ve 4 referans görsel): API yolunda
`gpt-image-2.6-sunburst` 35 sn, `gpt-image-2.6-flare` 13 sn, Codex yolu yaklaşık 2 dakika. 2048x1152
yüksek kalite ve 4 referansla görsel başı yaklaşık 0,08 $ (referanslar bunun yarısına yakın). Codex
yolu 1672x941 döndürdü. Fiyat tablosu (developers.openai.com/api/docs/pricing, aynı tarih): metin
girdi 5, görsel girdi 8, görsel çıktı 30 $ / 1M token. Bunlar tek bir ölçümdür; fiyatı kullanıcının
kendi hesabından doğrulat.

agy yolu ölçümü (9 Aralık 2026, Windows, agy 1.5.27, `gemini-4-neon-low`): 3 iş 3 paralel 44 sn,
iş başı 37 ile 44 sn, hepsi 1344x756 JPG döndü (betik PNG'ye çevirir), Türkçe başlıklar (İ dahil) doğru çıktı.
macOS ve Linux'ta ve 3'ten fazla paralelde denenmedi. 24 Aralık 2026'da bir hesapta (Windows, agy 1.6.3 ve
1.6.4) bu model tanınmadı; başka bir hesapta (Linux, agy 1.6.4) çalışıyor. Varsayılan `gemini-helium-low` oldu (tek iş, 30 sn, 1344x756). `agy models` hesabındaki model adlarını listeler.
