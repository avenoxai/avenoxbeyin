# Sınırlar: model neyi duyuyor, neyi görüyor

Bu sayfadaki sayılar kesin hüküm değildir. Belli bir tarihte, belli bir modelde, az sayıda denemeyle
ölçüldü. Model ve `agy` sürümü değiştikçe eskir. Kendi makinende `python3 kulak_goz.py sinav` ile
yeniden ölç; sınav cevabı bilinen sentetik malzeme üretir, modele sorar ve puan tablosu basar.

## 2 Aralık 2026 ölçümü

Model: Gemini 4 Neon (High), `agy -p` ile. Cevabı bilinen 136 kör çağrı; her biri sıfır bağlamlı ayrı
bir konuşma. Her çağrıda araç kullanımı denetlendi: 136'sında da model yalnız verilen dosyayı okudu,
komut çalıştırmadı.

| İş | Sonuç | Hüküm |
| --- | --- | --- |
| Taslak videoyu baştan sona izleyip saniye ölçekli hata bulmak (boş kare, ekranda kalan pencere, yazım hatası, içeriği örten bindirme) | Kaynak kareyle kontrol edilen 7 bulgunun 7'si gerçek | Güven, kareyle doğrula |
| Döküm aracının (Whisper) yuttuğu tekrar ve yanlış başlangıçları duymak | Bilinen 4 tekrardan 3'ü, her dilimleme koşulunda | Güven |
| Ev tarzına uyum, eksik logo | Tarz istekte iki cümleyle verilince 2'de 2, verilmeyince 0 | Tarzı isteğe yaz |
| Ekrandaki yazıyı okumak | 1080p'de 16 px ve üstü okunuyor; tek tek harf ve rakam yanlış çıkabiliyor | Kareyle doğrula |
| Geçişin yeri ve türü | Yer 28'de 28, tür 28'de 24 | Yardımcı |
| Müzik seviyesi | 10 dB'den küçük farkı şans düzeyinde ayırt ediyor | GÜVENME, ölç |
| Kısa ses efektlerini duymak | 24 efektten 3'ü | GÜVENME |
| Kesim ek yerinin temizliği | 14 kötü kesimden 6'sı, 10 yanlış alarm | GÜVENME, dalga biçimine bak |
| 1-10 karelik görüntü sızıntısı | Normal hızda şansa kalıyor (video saniyede yaklaşık 1 kare örnekleniyor); 8 kat yavaşlatılmış kopyada 2-3 karelik olay görünüyor | GÜVENME, kare kare tara |
| Takılma, akıcılık, animasyon temposu | 5 fps takılmayı fark etmedi | GÜVENME |
| Uzun seste zaman damgası | 75 sn'ye kadar hata 1 sn'nin altında; 300 sn'de +7 sn'ye varan kayma; 19-21 dakikalık seste 18-88 sn | Sesi saatli videoya sar |
| Saatli video (ekranda yalnız akan saat, altında ses) | 300 sn: 8 bipten 8'i, hata 0,2 sn; 19 dk: 12 bipten 11'i, hata 0,15 sn | Standart yol bu |

Ek olgular (aynı ölçüm):

- `agy -p` `.wav .mp3 .m4a .mp4` dosyalarını, istekte dosya adı geçince kendi dosya okuma aracıyla açıyor.
- 100 MB üstü dosya okunmuyor (166 MB'lik 720p taslak okunmadan döndü). 640x360, 4 fps, AAC sesli
  kopya 9 dakika için yaklaşık 13 MB.
- Dilim cümle ortasında başlar ya da biterse "ses kelime ortasında başlıyor" türü yanlış bulgu çıkıyor.
  Dilimler örtüşmeli ve istekte dosyanın bir kesit olduğu yazmalı.
- Maliyet: 21 dakikalık 720p video yaklaşık 150 bin token ve 4 dakika; 20 dakikalık ses yaklaşık
  60 bin token.
- Uzun toplu işin ortasında bilgisayar uyursa çağrı takılıyor. `kulak_goz.py` macOS'ta iş sürerken
  `caffeinate -i` çalıştırır; Linux ve Windows'ta bunu sen ayarla.
- Kota bitince çağrı hata durumuyla dönüyor ("Individual quota reached ... Resets in ...").
- Model seviye ve süre hakkında konuşmaya meyilli. İstekte "seviyeyi dB olarak yargılama, yalnız içeriği
  anlat" demek gürültüyü azalttı. Hazır istekler bunu her çağrıya ekler.

## 8 Aralık 2026: bu paketin kendi sınavı

`kulak_goz.py sinav --hizli`, `agy` 1.5.26, Gemini 4 Neon (High), tek deneme:

| Test | Sonuç | Ortalama zaman hatası | Yanlış alarm |
| --- | --- | --- | --- |
| Kulak: 150 sn gürültü yatağı, 6 bip, saatli videoya sarılı | 6/6 bip | 0,4 sn | 0 |
| Göz: 60 sn, 5 tam ekran kod kartı (2 sn) | 5/5 kod doğru | 0,0 sn (kart ekrandayken) | 0 |

Aynı gün, sentetik malzemeyle birer deneme:

- `dinle --istek dinle-tekrar`: 89 sn'lik sentetik Türkçe konuşma (bilgisayar sesi), 45 sn'lik üç
  dilim, 15 sn örtüşme. Bilinen üç tekrarın (iki tekrar cümlesi, bir yanlış başlangıç) üçü de bulundu,
  saatten okunan zaman bilinen başlangıçlarla aynı saniyedeydi. Örtüşmede iki dilimin bildirdiği aynı
  tekrar teke indi.
- `izle --istek izle-taslak --saat`: 89 sn'lik sentetik taslak, iki dilim. 0:20-0:22 arasındaki siyah
  boşluk 0:20'de bulundu ve kaynak kareyle doğrulandı. Aynı izlemede seslendirmedeki üç tekrar da
  bildirildi.
- Hiçbir çağrıda araç ihlali olmadı (okuma aracı `read_file`).
- `agy --json-schema` bir kez denendi: yanıt şemaya uyan saf JSON geldi ve sonuçta ayrıca
  `structured_output` alanı vardı. Tek denemedir; paket bu bayrağı kullanmaz.

Bunlar tek denemedir; oranı değil, yöntemin bu makinede çalıştığını gösterir.

## 24 Aralık 2026: Codex motoru (GPT Astra)

`--motor codex`, `codex-cli` 0.177.4 (0.180.0 ile `sor` ayrıca denendi), `gpt-6.3-astra` (orta akıl yürütme), macOS. Malzeme sentetik, her satır tek
deneme. Hepsinde araç ihlali yok ve dilimin tamamına bakıldı.

| Test | Sonuç | Zaman | Yanlış alarm |
| --- | --- | --- | --- |
| Göz: 120 sn, 8 kod kartı (`sinav`) | 8/8 kod doğru | hata 0,0 sn (kart ekrandayken) | 0 |
| Kulak: 300 sn, 8 bip, saatli videoya sarılı (`sinav`) | 7/8 bip | ortalama hata 0,7 sn | 1 |
| Göz: 60 sn, 5 kod kartı, iki dilim, `izle --saat` | 5/5 kod doğru, örtüşen iki kart teke indi | aynı saniye | 0 |
| Kulak: 30 sn sentetik Türkçe konuşma, `dinle-tekrar` | 1 tekrar ve 1 yanlış başlangıcın ikisi de | aynı saniye | 0 |

- Kaçan bip aslında 1,9 sn geç bildirildi (hem kaçan hem yanlış alarm sayıldı). Yukarıdaki Gemini ölçümünde aynı
  uzunlukta hata 0,2 sn idi. Seste saniyeden ince zaman gerekiyorsa `agy` motorunu kullan ya da dalga biçimine bak.
- Codex'in video aracı düz `.wav` dosyasını açmadı ("Try a personal MP4 or WebM attachment"). `dinle` sesi zaten
  videoya sarar; `sor` bu motorda yalnız `.mp4` kabul eder, `sinav` saatsiz ses testini atlar.
- Dilim süresi (ses 5 dk, video 2 dk) bu ölçümlerdeki en uzun dosyalardır. `--dilim` ile uzatırsan önce kendi
  makinende ölç.
- Dilim başına süre 30-115 sn, önbellek dışı 10-18 bin token.
- Gemini'nin güçlü ve zayıf yanlarını gösteren ilk tablo Astra ile ölçülmedi.

## 25 Aralık 2026: Windows'ta Gemini Helium (High)

`kulak_goz.py sinav --hizli --model gemini-helium-high`, `agy` 1.6.4, Windows 11, tek deneme. Bu hesapta
`gemini-4-neon-high` yoktu; `agy` onu "invalid model selection" ile reddetti.

| Test | Sonuç | Ortalama zaman hatası | Yanlış alarm |
| --- | --- | --- | --- |
| Göz: 60 sn, 5 kod kartı | 5/5 kod doğru | 0,2 sn | 0 |
| Kulak: 150 sn, 6 bip, saatli videoya sarılı | Ölçülmedi: `--zaman-asimi 130` ile çağrı yarıda kesildi (varsayılan 900) | - | - |

- Helium dosyayı tek seferde değil, aralık aralık birkaç kez okudu. İki çağrı yaklaşık 105 bin token tuttu;
  uzun işten önce `kontrol` ile kotaya bak.
- Hydrogen hiç ölçülmedi.

## Bu paketin kendi sınırları

- Codex motorunda model dosyanın hangi penceresine bakacağını kendisi seçer. Betik sonuna kadar alınan pencereleri
  toplar; dilimin %95'inden azına bakıldıysa (`dinle` için: sesiyle birlikte) dilim `okunmadi` olur. Kareler
  seyrek örneklenir (ölçümde saniyede 1): kısa olaylar burada da kaçar.
- Codex'in video aracı OpenAI'ın barındırdığı bir uygulamadır ve hesaba bağlıdır; `kontrol --motor codex` görünmüyorsa
  söyler. Aracın adı ya da cevap biçimi değişirse dilimler `okunmadi` ya da ihlal görünür; paketi güncelle.
- Codex'te kabuk, yerel görsel açma, eklentiler, tarayıcı ve öteki uygulamalar kapatılır; dosya düzenleme aracı
  listede kalabilir. Kum havuzu salt okunurdur ve onay verilmez: 0.177.4 ve 0.180.0 ile denendi, dosya yazma
  reddedildi. 0.180.0'da Codex'in araç sarmalı (`exec`) içindeki düz JavaScript dosya ve ağ açamadı.
  Sarmal olayı neyin çağrıldığını yazmıyor ve reddedilen dosya yazma ayrıca görünmedi: asıl koruma bu kapatmalar
  ve salt okunur kum havuzudur, ihlal denetimi ikinci kattır.
- Codex'in video aracının yalnız verilen dosyayı açabildiği doğrulanmadı. İzlenen dosyadaki bir yazı modeli
  bilgisayardaki başka bir videoya yönlendirirse o video da OpenAI'a yüklenebilir; betik bunu ancak çağrı bitince
  ihlal olarak gösterir.
- Ölçümler tek modelde yapıldı. `--model` ile başka model seçersen yukarıdaki tablo geçerli olmayabilir;
  önce `sinav` çalıştır.
- `agy` motorunda araç ihlali denetimi `stream-json` olaylarına dayanır. Okuma aracının adı değişirse
  (bugün `read_file`) her çağrı ihlal görünür ve dilim `okunmadi` olur; bu durumda sonucu kullanma,
  paketi güncelle. Dosyayı hiç açmadan gelen cevap da `okunmadi` sayılır, "bulgu yok" sayılmaz.
- Aynı iş klasöründe aynı anda iki komut çalıştırma; dilim dosyaları birbirinin üstüne yazılır.
- "Dosya dışında araç kullanma" isteği bir davranış isteğidir. Ayrıca `agy` her çağrıda `--mode plan`
  (düzenleme araçları kapalı) ve `--sandbox` ile çalışır; bu bayrakları tanımayan eski `agy` sürümünde
  çağrı hata verir, `agy`'yi güncelle. Denetim olayı sonradan görür. `sor` modele asıl dosyanın değil
  bir kopyasının yerini verir ve okumadan başka araç çağrısını hata sayar (çıkış 2, cevap gösterilmez).
- Yalnız gerçek ses ve video dosyası dilimlenir. Başka dosyaları açan liste ya da betik biçimleri
  (ffconcat, HLS `.m3u8`, DASH ve benzeri) reddedilir. Bildirdiği süre 24 saati aşan dosya da
  reddedilir; dosya bildirdiği süreden önce biterse dilimleme gerçek sonda durur. Mp3 ve aac dosyası
  süresini kesin yazmayabilir: süre ses paketlerinden okunur, okunamazsa ffprobe'un tahmini kullanılır
  ve komut bunun tahmin olduğunu yazar. Ses ya da görüntü olmayan dilim (kayıttaki bir boşluk) modele
  gönderilmez, sonrasındaki içerik dilimlenmeye devam eder.
- Her ffmpeg adımının süre sınırı var; takılırsa durdurulur ve açık bir hata verilir. ffmpeg 9.1'in
  AAC kodlayıcısı bir denemede 24 kHz mono seste takıldı; paket bu yüzden sesi 48 kHz'e çevirir ve
  takılmada bir kez başka bit hızıyla dener.
- Windows'ta `agy` bir `.cmd` sarmalayıcıysa istek metni tek satıra ve güvenli karakterlere indirilir; Codex'e
  istek stdin'den verilir. `agy` motorunda Windows'ta yalnız kısa göz sınavı canlı
  denendi. Codex motorunda yalnız `kontrol` ve `sor` Windows 11'de denendi (npm kurulumu, `codex.cmd`); Linux'ta denenmedi.
