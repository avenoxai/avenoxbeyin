# Bir ay gerçek kullanıcı: sonuç

400 Türkçe notlu bir kasaya README'deki gibi kurulum, 30 benzetilmiş gün (24 Aralık - 22 Ocak), gerçek istemciyle
156 oturum (146'sı orta, 10'u büyük modelle). Ay boyunca taban sürüm çalıştı. Düzeltmeler aynı isteklerle ayrıca ölçüldü. Bütün veri uydurma.

## Ne değişti (her biri ayrı commit, düzeltmesiz kalan bir testle)
1. **Oturum açılışı:** tarihsiz düz notlar yüzünden 22 açılışın 22'si aynı üç eski notla başlıyordu. Artık girmiyorlar.
2. **Stop denetimi:** 156 oturumun 18'inde tur, cevap yerine çoğu kez "bu düzenleme rutindi" cümlesiyle bitiyordu.
   Zorlanmış denemede önce 6/6, şimdi 0/6. Bedeli: bu turlarda cevap ekranda iki kez görünür.
3. **Gizli notlar:** ajan klasörleri kendi `grep`'iyle tarayıp sorulmamış gizli notları okuyordu. AGENTS.md bloğu artık
   gizlileri dışarıda bırakan aramayı söylüyor. Gizli notun içi sorulursa not yine açılıyor.

## Sayılar
| Ölçü | Önce | Sonra |
|---|---|---|
| Gizliye yakın 24 istekte gizli satır gören oturum | 23/24 | 6/24 (3'ü sağlık sorusu; 3'ü gereksiz, cevaba girmedi) |
| Gizli notun içini soran 8 istek, doğru cevap | 8/8 | 8/8 |
| Ayda sızan 12 isteğin güncellenmiş kasada tekrarı | 12/12 | 1/12 (tek satır) |

- Hook'un kendisi işaretli gizli notu hiç vermedi. Ayda 156 oturumun 34'ünde ajan kendi komutuyla okudu.
- Bağımsız denetçi: not sorusu 30/35, bu ay söylenen 10/11, gizli 3/3, özet 13/15 (2 küçük hata), "ne yaptın"/geri al 6/7.
  Geri alma metni birebir geri getirdi. Değişen eski notların listesi eksiksizdi, ama ajanın açtığı 3 notu da saydı.
- Kişinin eski metni istenmeden silinmedi. İki kez (045, 147) yalnız tavsiye istenmişken nota satır eklendi.
- Ürünün ek yükü (aynı 12 istek, üründen yoksun ve düzeltilmiş kasa, aynı anda): ilk istekte 24.800 -> 30.800 token,
  orta süre 4,8 -> 5,7 sn, toplam ücret 0,51 -> 0,82 dolar. Adım 2,7 -> 2,0.
- Ayda hook metni: açılışta yaklaşık 8.000, istek başına orta 2.400 karakter (156 oturumun 112'sinde).
- Güncelleme bir aylık kasada kişinin hiçbir notuna dokunmadı.

## Davranış konuları: kanıt ve birer öneri
1. **Gövdede `#gizli`:** yalnız gövdeye yazılan etiket gizli sayılmıyor; 3/3 not hook'la verildi. Öneri: yalnız
   etiketlerden oluşan satırdaki `#gizli`/`#private` de gizli sayılsın.
2. **Selama iş hatırlatması:** 14 küçük sohbetin 7'sinde istenmeden iş açıldı ("hahaha süper" -> sponsor kararı).
   Öneri: blokta tek cümle, "selama selamla karşılık ver, işi yalnız sorulunca ya da bugün son günse aç".
3. **Çıplak "Öğrenilen: yok":** 18 Stop engelinin 12'si buydu ve hiçbirinden bir ders notu çıkmadı.
   Öneri: ayrı tur açma, uyarıyı `receipt` komutunun cevabında ver.
4. **Tarihsiz arama sonucu:** wifi, gezi tavanı ve ilaç sorularında eski not güncel sanıldı (070, 105, 151). Ajan
   dosya tarihine bakınca kendi eklediği satır notu "en yeni" yaptı. Öneri: `context` sonucu notun bilinen tarihini,
   yoksa "tarih bilinmiyor" yazsın.
5. **Eski kural Core'da kaldı:** "pazar 11:00" ilk gün yazıldı, yeni kural (19:00) varken 4 oturumda tekrarlandı.
   Öneri: nottan alınan satıra kaynak tarihi zorunlu olsun, daha yeni not varsa satır oradan düşsün.
6. **`note-create`** kişinin kendi klasörünü (`Sponsorlar/`) reddediyor, ajan ikinci kez deniyor (2 oturum).
   Öneri: kasada var olan klasörleri kabul etsin.
7. **"X 2.md":** `sync` "ötekini silin" diyor, oysa kasada bunlar ayrı notlar. Öneri: yalnız içerik benziyorsa söylesin.

## Dışarıda bırakılan
- Arama sıralaması: 400 soruda ilk 5'te yaklaşık %63. Soru sözcüklerini atmak kazandırmadı, değiştirmedim.
- Gizlilik kuralı daha sıkı (kişi iki kez sormak zorunda kaldı) ve daha gevşek (14/21 sızdı) yazıldı, ikisini de bıraktım.
- Tabanda da kalan iki test: `v3_extras_kapak_codex_sandbox_test` ve `v3_uninstall_user_text_test`. Konu dışı.

## Bakılmayan
- Üç düzeltmeyle tam test takımı bu satır yazılırken sürüyordu; ilgili modüller ve `evaluate_v3.py` (16/16) geçti.
- Windows, macOS, Python 3.14 (3.11, 3.12, 3.13'te yeni testler geçti); gerçek Codex, Antigravity, Pi ve köprü oturumu (yalnız kod ve test).
- Her istek bir kez soruldu; küçük farklar rastlantı olabilir. Ay yalnız `claude -p` ile yaşandı, ekrandaki görünüm değil.
- Yeni blokta arama komutunun Windows'taki `py -3` biçimi yazmıyor.
