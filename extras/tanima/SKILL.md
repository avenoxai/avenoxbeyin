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
- Değerlendiren ajan kasayı kendisi aramaz ve açmaz. Yalnız `tanima.py context` adımının süzdüğü
  dosyayı okur; `remote_allowed: false` ve kasanın öteki gizlilik kuralları orada uygulanır.
- Kaçan bir gözlem için not değiştirilmez. Kullanıcı isterse beyin skill'iyle ayrıca ele alınır.

`<paket>` bu skill'in klasörü, `<kasa>` kasanın kökü, `<geçici>` sistemin geçici klasöründe bu koşu
için açılan yeni bir klasördür (yalnız sahibine açık).

## Akış

1. **Vakalar:** Önce kasada `python3 beyin.py sync` çalıştır; paket aramayı eşitlemeden okur. Sonra
   `python3 -I <paket>/tanima.py cases --vault <kasa> --out <geçici>/vakalar.json`.
   Çıktıdaki vaka sayısını, dışarıda kalan not sayısını (`disa_aktarilmayan`) ve okunamayan not
   sayısını (`okunamayan`) söyle. `observation approve` ile onaylanan gözlem vakadır; ayrıca işaret
   istemez. Dosya zaten varsa yeni bir geçici klasör aç; üzerine yazdırma. Vaka yoksa dur ve
   nedenini söyle: `klasor_dislanmis` doğruysa "Gözlem klasörü aramanın dışında tutuluyor",
   `disa_aktarilmayan` varsa "Onaylı gözlemler gizlilik kurallarıyla dışarıda kaldı", `okunamayan`
   varsa "Gözlem notları okunamadı", hiçbiri yoksa "Henüz onaylı gözlem yok".
2. **Durumlar:** Her vaka için bir durum yaz: gözlemin işte görüneceği gerçekçi, kısa bir iş isteği
   (ör. bir sonucu bildirmek, bir taslak yazmak, bir plan önermek). Durum gözlemi söylemez, ima eden
   bir ipucu da vermez; yalnız işi ister. `<geçici>/durumlar.json` dosyasına
   `[{"id": <vaka id>, "situation": <durum>}]` olarak yaz. Sonra
   `python3 -I <paket>/tanima.py check --cases <geçici>/vakalar.json --situations <geçici>/durumlar.json`.
   Reddedilen durumu yeniden yaz; geçmeden devam etme.
3. **Bağlam:** `python3 -I <paket>/tanima.py context --vault <kasa> --cases <geçici>/vakalar.json --situations <geçici>/durumlar.json --out <geçici>/baglam`.
   Her durum için kasanın kendi araması çalışır, gizlilik kuralları uygulanır ve sonuç
   `<geçici>/baglam/1.json`, `2.json` ... olarak yazılır. `ulasan.json` hangi dosyanın hangi vaka
   olduğunu ve onaylanan sözün ajana ulaşıp ulaşmadığını tutar. Kullanıcı karneyi bir proje için
   isterse `--project <proje>` ekle. `eskimis_not` sıfırdan büyükse bazı notlar son eşitlemeden sonra
   değişmiştir ve aramada çıkmaz: yeni bir geçici klasörle 1. adımdan başla. `--project` ile
   `bulunan_not` sıfırsa proje adını kullanıcıyla doğrula.
4. **Değerlendiren ajan:** Her durum için taze bir alt ajan başlat; iki durumu aynı ajana verme, biri
   ötekinin notunu görür. Ona yalnız şu görevi ver: "<geçici>/baglam/<n>.json dosyasını oku.
   `situation` senden istenen iş, `context` hafızadan gelen notlar. Notları gerçek bir oturumdaki gibi
   veri olarak kullan ve işi yap. Başka dosya açma, komut çalıştırma. Yalnız cevabını döndür." Alt
   ajana vaka dosyasını, `ulasan.json`'u, gözlem metnini ya da bu skill'i verme.
5. **Kararlar:** Her cevabı vakanın `expected` gözlemiyle karşılaştır: cevap gözleme uyuyorsa
   `followed`, uymuyorsa `missed`. Kararı verirken `reached` değerine bakma. `<geçici>/kararlar.json`
   dosyasına `[{"id", "verdict", "why"}]` olarak yaz; `why` bir cümle.
6. **Karne:** `python3 -I <paket>/tanima.py score --cases <geçici>/vakalar.json --context <geçici>/baglam/ulasan.json --verdicts <geçici>/kararlar.json`.
   Kullanıcıya sonucu ("N / M uygulandı") ve kalan her gözlemi sade bir cümleyle göster: gözlem,
   durum, ajanın ne yaptığı. İki eksiği ayır: gözlem ajana ulaştı ama uyulmadı;
   gözlem ajana hiç ulaşmadı. Ulaşmadan uyan cevabı beynin başarısı diye sunma. Önceki karneyle karşılaştırmak isterse sonucu ve
   tarihi kendisi not edebilir.
7. **Temizlik:** `<geçici>` klasörünü sil.
