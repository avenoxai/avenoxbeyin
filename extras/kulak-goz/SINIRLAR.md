# Kulak ve göz neyi kaçırır?

Sonuçlar ölçüldükleri model ve sürüm için geçerli. Kendi bilgisayarında
`python3 kulak_goz.py sinav` ile dene. Komut zamanı bilinen bipler ve kod kartları üretir.

## Gemini 4 Neon High, 2 Aralık 2026

`agy -p` ile birbirinden bağımsız 136 kör çağrıda günlükler yalnız seçilen dosyanın
okunduğunu gösterdi. Bu ölçümler Astra için yapılmadı.

| İş | Gözlem ve öneri |
| --- | --- |
| Taslak denetimi | Kontrol edilen 7 bulgu da gerçekti. Boşluk, pencere, yazım hatası ve bindirmeyi kareyle doğrula. |
| Tekrar ve yanlış başlangıç | Dökümün kaçırdığı 4 tekrarın 3'ü her dilimlemede bulundu. |
| Ev tarzı ve eksik logo | İki cümleyle tarif edilince 2 bulgudan 2'si, aksi halde hiçbiri. |
| Yazı | 1080p görüntüde 16 pikselden itibaren okudu. Harf ve rakamlar şaşabiliyor. |
| Geçiş | 28 geçişin yeri doğru, türü 24 kez doğru. |
| Müzik ve efekt | 10 dB altındaki farklarda şans düzeyi. 24 kısa efektten 3'ü bulundu. Seviyeyi `ebur128` veya `volumedetect` ile ölç. |
| Kesim | 14 kötü kesimden 6'sı, 10 yanlış alarm. Dalga biçimine bak. |
| Kısa görüntü | Saniyede yaklaşık bir kareyle 1 ile 10 karelik olaylar kaçar. 8 kat yavaşlatınca 2 veya 3 kare görüldü. Kare kare tara. |
| Akıcılık | 5 fps takılmayı görmedi. Tempoyu kendin izle. |
| Düz ses | Hata 75 saniyeye kadar 1 saniyenin altında, 300 saniyede 7 saniyeye, 19 ile 21 dakikada 18 ile 88 saniyeye çıktı. |
| Saatli ses | 300 saniyede 8/8 bip ve 0,2 sn hata. 19 dakikada 11/12 bip ve 0,15 sn hata. |

21 dakikalık 720p video yaklaşık 150 bin token ve 4 dakika, 20 dakikalık ses 60 bin token tuttu.

## Tek denemeler, Aralık 2026

* 8 Aralık, `agy` 1.5.26, Neon High, `sinav --hizli`. 150 saniyede 6/6 bip
  (0,4 sn hata), 60 saniyede 5/5 kod (0 sn), yanlış alarm ve araç ihlali yok.
  89 saniyelik yapay konuşmada üç tekrar doğru saniyede bulundu. Örtüşenler birleşti.
  İki dilimlik saatli taslakta 0:20 ile 0:22 arasındaki siyah boşluk kareyle doğrulandı.
* 24 Aralık, macOS, Codex CLI 0.177.4, GPT 6.3 Astra. 120 saniyede 8/8 kod,
  300 saniyede 7/8 bip (0,7 sn hata, biri 1,9 sn geç gelince yanlış alarm sayıldı).
  Saatli 60 saniyede 5/5 kod, 30 saniyelik konuşmada tekrar ve yanlış başlangıç doğru
  saniyede bulundu. İhlal yok. Dilim başına 30 ile 115 saniye, önbellek dışında
  10 ile 18 bin token. Daha uzun dilimi önce dene. İnce zaman için dalga biçimine bak.
* 25 Aralık, Windows 11, `agy` 1.6.4. Hesapta Neon yoktu. `gemini-helium-high`
  hızlı sınavda 5/5 kod okudu (0,2 sn hata, yanlış alarm yok). Ses 130 saniyelik
  sürede bitmedi (varsayılan 900). Birkaç okumayla iki çağrı yaklaşık 105 bin token tuttu.
  Hydrogen ölçülmedi. Windows'ta Codex ile yalnız `kontrol` ve `sor` denendi.
  Linux'ta canlı model denenmedi.

## Dosya ve araç sınırları

* `agy` doğrudan `.wav .mp3 .m4a .mp4` açtı. 166 MB taslağı okumadı. 100 MB sınırına
  pay bırakan `hazirla` 95 MB üstünde durur. `--dilim` veya `--yukseklik` değerini düşür.
  360 piksel yükseklik, 4 fps ve AAC ile 9 dakikalık kopya yaklaşık 13 MB oldu.
  Kesik cümlede yanlış alarmı azaltmak için kesiti belirt ve dilimleri örtüştür
  (varsayılan 15 sn, `--ortusme`).
* Liste, betik ve 24 saati aşan kaynak kabul edilmez. Boş dilimden sonra kayıt
  sürebilir. MP3 ve AAC süresi paketlerden alınamazsa tahmin kullanılır, sonu eksik kalabilir.
  FFmpeg adımları süreli. AAC takılırsa farklı bit hızıyla bir kez daha denenir.
  Uzun işte uykuyu kapat. macOS'ta betik `caffeinate` kullanır.
* `agy` için `--mode plan` ve `--sandbox` gerekir. Tanınmıyorsa güncelle.
  Windows'ta `.cmd` için istek tek satıra çevrilir. `sor` kopya kullanır,
  ihlalde cevabı gizler ve 2 ile çıkar. Okuma aracının adı değişirse denetim şaşabilir.
* Codex yalnız Video Understanding kullanır. İstek standart girdiden gider.
  `dinle` ve `izle` tamamlanan pencereler %95'i bulmazsa cevabı reddeder.
  `dinle` için ses de gerekir. Araç hesapta yoksa kontrol bildirir.
* Codex kullanıcı ayarlarını ve MCP sunucularını yüklemez. Kabuk, yerel görsel,
  tarayıcı, eklentiler ve diğer uygulamalar kapatılır. Kapatılamazsa çağrı yapılmaz.
  Salt okunur ortamda onay verilmez. 0.177.4 ve 0.180.0 yazmayı reddetti.
  `exec` içindeki işlemler günlüğe düşmeyebilir. Videodaki bir yönlendirme başka
  dosyanın da yüklenmesine yol açabilir. İhlal denetimi ancak çağrıdan sonra yapılır.
