Teşekkürler @aykq, @omerkocgit ve @zPfizer. Defender güncellemesiyle açıklanamayan uyarılar için bir neden daha bulduk. Düzeltmesi 3.34.0'a hazırlanıyor.

**Neden:** Son eşitlemeden sonra tek bir not bile değiştiyse, sıradaki mesajda Beyin bütün notları yokluyordu. Üstelik her not için, içinde durduğu klasörleri de yeniden kontrol ediyordu. 3.900 notta bu yaklaşık 45 bin dosya sorgusu ediyor. Mesajınız bunu en çok 1,3 saniye bekliyor, sonra arama başlıyor. İşlemci meşgulse, arkada süren eşitleme aramayı da yavaşlatıyor.

**Düzeltme:** Klasörler artık her not için değil, bir kez kontrol ediliyor. Değişen not eskisi gibi tam kontrolden geçiyor.

Windows bilgisayarımız olmadığı için her dosya sorgusuna sabit bir gecikme ekleyip yavaş diski Linux'ta taklit ettik. Kasa uydurma, 3.900 not, her mesajdan önce bir not değişiyor. Mesajları tek işlemci çekirdeğiyle denedik:

| | Önce | Sonra |
| --- | --- | --- |
| Bir not değiştikten sonraki eşitleme | 5,0 sn | 0,62 sn |
| Mesaj başına süre (ortanca) | yaklaşık 4,0 sn | 2,3 sn |
| Süreye takılan mesaj | 20'de 16 | 20'de 2 |

Bu büyük fark tek çekirdekte çıktı. Dört çekirdek boştayken iki sürüm de süreye takılmadı, mesaj 2,7 yerine 2,5 saniye sürdü. Yani düzeltme en çok bilgisayar meşgulken işe yarar.

Bu bir taklit, gerçek Windows'taki sayılar farklı olacaktır. Bilgisayar başka işlerle çok yüklüyken aşımlar bizde de sürdü. Birkaç yüz notluk kasada bu düzeltmenin payı daha az. Güncellemeden sonraki ilk mesajlar da yavaş olabilir, çünkü Beyin o sırada notları baştan okuyor.

3.34.0'a geçtikten bir hafta sonra kasa klasöründe şunu çalıştırır mısınız? Sayım son yedi günü gösterdiği için daha erken bakınca eski uyarılar da sayılır.

```text
py -3 beyin.py doctor --human
```

`Kanca süreleri` satırı ile varsa `Süre sınırı` satırını buraya yapıştırmanız yeterli. İçlerinde not ya da mesaj metni yok. Aşım kalmadıysa kaydı kapatırız, kaldıysa sıradaki işi bu sayılara bakarak seçeriz.
