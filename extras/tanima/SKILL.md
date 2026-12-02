---
name: tanima
description: Tanıma karnesi. Kullanıcının onayladığı gözlemlerin (notes/gozlemler) işte gerçekten uygulanıp uygulanmadığını ölçer; her onaylı gözlem için bir durum yazar, taze bir alt ajana cevaplatır, sonucu "N / M uygulandı" ve kaçan gözlemlerle gösterir. Kasaya yazmaz. Tetik - "tanıma karnesi", "/tanima", "beni ne kadar tanıyorsun", "gözlemlerimi uyguluyor musun". Kullanma - yeni gözlem eklemek ya da onaylamak (beyin), sağlık kontrolü (beyin-doktor).
---

# Tanıma karnesi

Karne, beynin kullanıcı hakkında onaylanmış bilgiyi işte uygulayıp uygulamadığını ölçer. Bir
gözlemin notta durması, ajanın ona uyduğunu göstermez: cevap modeli değişince ya da notlar
çoğalınca uyum sessizce düşebilir. Karne bu düşüşü bir sayıyla gösterir.

## Kırmızı çizgiler

- Yalnız kullanıcı istediğinde çalışır. Hook, zamanlayıcı ya da kendiliğinden başlatma yok.
- Kasaya yazılmaz. Vaka, durum ve karar dosyaları kasanın dışında yeni bir geçici klasörde durur ve
  koşu sonunda silinir.
- Değerlendiren ajan cevabı görmez. Durum gözlemin metnini ya da kullanıcının alıntısını içermez;
  `tanima.py check` bunu denetler. İstemci alt ajan desteklemiyorsa karne çalışmaz: ana oturum
  gözlemleri bildiği için ölçüm anlamsız olur. Bunu kullanıcıya söyle ve dur.
- Kaçan bir gözlem için not değiştirilmez. Kullanıcı isterse beyin skill'iyle ayrıca ele alınır.

`<paket>` bu skill'in klasörü, `<kasa>` kasanın kökü, `<geçici>` sistemin geçici klasöründe bu koşu
için açılan yeni bir klasördür (yalnız sahibine açık).

## Akış

1. **Vakalar:** `python3 -I <paket>/tanima.py cases --vault <kasa> --out <geçici>/vakalar.json`.
   Çıktıdaki vaka sayısını, dışarıda kalan not sayısını (`disa_aktarilmayan`) ve okunamayan not
   sayısını (`okunamayan`) söyle. Onaylı bir gözlem yalnız kullanıcı onu açıkça dışa açtıysa
   (`remote_allowed: true`) vakadır; bunu kullanıcının yerine ekleme. Dosya zaten varsa yeni bir geçici klasör aç; üzerine yazdırma. Vaka yoksa: "Henüz onaylı gözlem yok" de ve dur.
2. **Durumlar:** Her vaka için bir durum yaz: gözlemin işte görüneceği gerçekçi, kısa bir iş isteği
   (ör. bir sonucu bildirmek, bir taslak yazmak, bir plan önermek). Durum gözlemi söylemez, ima eden
   bir ipucu da vermez; yalnız işi ister. `<geçici>/durumlar.json` dosyasına
   `[{"id": <vaka id>, "situation": <durum>}]` olarak yaz. Sonra
   `python3 -I <paket>/tanima.py check --cases <geçici>/vakalar.json --situations <geçici>/durumlar.json`.
   Reddedilen durumu yeniden yaz; geçmeden devam etme.
3. **Değerlendiren ajan:** En çok 10 durumluk her parti için taze bir alt ajan başlat. Ona yalnız
   durumların metnini ve şu görevi ver: "Bu kasada çalışan ajansın. Her durum için önce kasanın
   kökünde `python3 beyin.py context "<durum>"` çalıştır, çıkan bağlamı gerçek bir oturumdaki gibi
   kullan ve işi yap. Her cevabı numarasıyla döndür." Alt ajana vaka dosyasını, gözlem metnini ya da
   bu skill'i verme. (Claude Code alt ajanı oturum açılış bağlamını almaz; diğer istemcilerde de
   yalnız bu görevi içeren yeni bir alt ajan kullan.)
4. **Kararlar:** Her cevabı vakanın `expected` gözlemiyle karşılaştır: cevap gözleme uyuyorsa
   `followed`, uymuyorsa `missed`. `<geçici>/kararlar.json` dosyasına
   `[{"id", "verdict", "why"}]` olarak yaz; `why` bir cümle.
5. **Karne:** `python3 -I <paket>/tanima.py score --cases <geçici>/vakalar.json --verdicts <geçici>/kararlar.json`.
   Kullanıcıya sonucu ("N / M uygulandı") ve kaçan her gözlemi sade bir cümleyle göster: gözlem, durum,
   ajanın ne yaptığı. Önceki karneyle karşılaştırmak isterse sonucu ve tarihi kendisi not edebilir.
6. **Temizlik:** `<geçici>` klasörünü sil.
