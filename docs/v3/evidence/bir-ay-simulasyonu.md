# Bir kullanıcının bir ayı (yapay veri, gerçek istemci)

Türkiye'de çalışan kurgusal bir serbest yazılımcı, üç proje, 23 Aralık 2026 - 21 Ocak 2027 (saat kaydırılarak).
152 gerçek Claude Code oturumu, 173 istem, 4 kabuk adımı. Kurulum README'deki gibi 3.33.0 paketiyle yapıldı,
10. günde 3.34.0 adayına (tabandaki kod) güncellendi. Dalın düzeltmeleri bu kasada **yoktu**; ölçülen, tabanın davranışıdır.
Her oturum [bir-ay-simulasyonu.csv](bir-ay-simulasyonu.csv) dosyasında bir satırdır (`beklenen`: aranan doğru yanıt metni geçti mi).

**Sınır:** 18. günde ayar dosyasına bilerek fazladan bir virgül kondu. Ajan sorunu doğru buldu ama
gözetimsiz istemcide o dosyaya yazma izni alamadı, senaryodaki kişi de virgülü silmedi. Bu yüzden 18-30. günler
kancasız geçti. Bu bölüm kancaları değil, notları ve skill'i ölçer; eksik kalan karşılaştırma ayın sonunda
kasanın kopyalarında ayrıca yapıldı.

## Sonuç

| Soru | Bulgu |
| --- | --- |
| Doğru şey geri geliyor mu | Yanıtı aranan 42 oturumun 41'inde evet. 20. gündeki 6 soru da doğru. Kaçan 097: proje klasörü Beyin'e bağlı değildi, ajan uydurmadı, sordu. |
| Eski bilgi güncel diye sunuldu mu | Aranan sorularda hayır. iyzico, React Native, UTC, 30 dakika, Hetzner ve 750 TL hep "eskisi" diye anıldı. |
| Unutulan görev | Alan adı görevi istenmeden 9, 10 ve 18. günlerde öne çıktı. Tarihi olmayan logo görevi yalnız sorulunca geldi. |
| İlgisiz not | 1-17. günlerdeki 12 genel sorunun 3'üne not gitti (çorba, doğum günü mesajı, git). Yanıtları bozmadı. Çorba düzeltildi. |
| Dosyalar | Kurallar 1.013, Last-Session 2.855, Threads 6.566, Core 765 karakter. Journal bütün ay boş kaldı. |
| Kanca süresi | Açılış ortanca 0,30 sn, istem 0,28 sn, en uzunu 1,27 sn. Kanca hatası 0. |
| Güncelleme | 26 sn, 10 adım, sorunsuz. |

## Aynı sorular, dört kurulum (ay sonundaki kasanın kopyası, 10 oturum, 13 istem, birer kez)

| | sn/istem | adım/istem | yeni token/istem | okunan token/istem |
| --- | --- | --- | --- | --- |
| Hafıza soruları (10), kancalar açık | 5,5 | 2,0 | 12.298 | 48.377 |
| aynı, `--context-dedupe on` | 6,1 | 2,3 | 10.498 | 53.526 |
| aynı, kancalar bozuk | 7,3 | 3,8 | 11.901 | 88.775 |
| aynı, Beyin'siz klasörde aynı notlar | 6,5 | 3,2 | 10.934 | 63.138 |
| Genel sorular (3), kancalar açık | 3,0 | 1,0 | 9.393 | 16.147 |
| aynı, Beyin'siz klasör | 2,9 | 1,0 | 4.409 | 16.147 |

Yanıtlar dört kurulumda da doğruydu. Kancalar hafıza sorusunu kısaltıyor; genel soruda süre eklemiyor ama
yaklaşık 5.000 yeni token ekliyor. Tek koşudur: küçük farklar gürültü olabilir.

## Davranış konuları: kanıt ve birer öneri

1. **Bozuk ayar dosyası hafızayı sessizce kapatıyor.** 091 ve 092'de hiçbir uyarı yoktu; kişi 093'te kendisi fark etti.
   O sırada `~/.claude/settings.json` içindeki genel Kapı kancası kasada çalışıyor ve boş dönüyordu.
   *Öneri:* genel kanca kasadayken `.claude/settings.local.json` okunamıyorsa dosyayı ve satırı söyleyen tek cümle versin. Dosya sağlamsa sussun.
2. **Açılış aynı pencerede ikinci kez gidiyor.** Bağlam alan 59 istemde 184.737 karakterin %56'sı zaten pencerede vardı;
   "nerede kalmıştık", "bugün ne yaptık" gibi istemlerde bu %95-100. `--context-dedupe on` bunu değiştirmedi
   (gönderilen karakter birebir aynı): defter yalnız aranan notları izliyor.
   *Öneri:* açılış dosyalarının özeti de deftere yazılsın; dosyalar değişmediyse ve sohbet sıkıştırılmadıysa aynı açılış yeniden gönderilmesin.
3. **"Last-Session'dan taşınan açık işler" temizlenmiyor.** Ay sonunda 15 madde, 3.519 karakter; Threads'in yarısından fazlası.
   1.655 karakteri kart adı ve arşiv yolu. Bitmiş işler de duruyor (sipariş akışı, Fatura Botu soruları iki kez).
   *Öneri:* yolu başlıkta bir kez yaz, maddeye yalnız tarih koy; `companion-compact` 14 günden eski taşınmış maddeyi listeden çıkarsın (metin arşivde kalıyor).
4. **`Kararlar.md` değişen kararları işaretlemiyor.** iyzico, "her yerde UTC", React Native ve Hetzner yenilerinin yanında işaretsiz duruyor.
   Bu ay yanlış yanıta yol açmadı; 094'te ajan çelişkiyi kendisi bildirdi.
   *Öneri:* dosyanın başındaki açıklamaya "bu bir geçmiştir, güncel karar proje notundadır" cümlesi eklensin.
5. **`beyin.py bagla` pencere açılamayan makinede çıkmaz.** Hata, aynı komutu kendi terminalinde çalıştırmayı söylüyor; orada da aynı hata çıkıyor
   (SSH, WSL, tkinter'sız Python). Proje klasörü bu yüzden ay boyunca bağlanamadı (061, 097).
   *Öneri:* pencere yoksa hata bunu açıkça söylesin; gerçek bir terminalde evet/hayır onayı kabul edilip edilmeyeceğine bakım sahibi karar versin, çünkü pencere bilinçli bir güvenlik adımı.
6. **Dosyaya yazılmayan Journal.** 30 günde tek satır yazılmadı, kimse eksikliğini hissetmedi.
   *Öneri:* boş başlangıç metni açılışa konmasın; dosya kalsın.
