# Örnek videodan öğrenme

Kullanıcıya videoda neyi beğendiğini sor. [Referanslar.md](sablonlar/Referanslar.md)
içine kendi sözleriyle yaz. Genelini beğendiyse incelemeyi daraltma.
Verdiği dosyayı kullan. Bağlantı verdiyse araç kurmadan ve indirmeden önce izin al.
Videoyu kasa dışındaki iş kökünde kısa, nötr bir adla sakla (`referanslar/sakin-anlatim-1/`).

## Kareleri incele

Dökümle yetinme. İlk komut her on saniyeden bir kare alıp yirmilik sayfalara dizer.
İkincisi kesim anlarını `kesimler.txt` içine `pts_time` olarak yazar.
Üçüncüsüyle ilgilendiğin anların karelerini al.

```text
ffmpeg -i kaynak.mp4 -vf "fps=1/10,scale=320:-1,tile=5x4" serit-%02d.jpg
ffmpeg -i kaynak.mp4 -vf "select='gt(scene,0.3)',showinfo" -f null - 2> kesimler.txt
ffmpeg -ss 00:01:23 -i kaynak.mp4 -frames:v 1 -vf scale=640:-1 kare-0123.jpg
```

- İlk on saniyeye, kesim sıklığına, yazı süre ve boyutlarına, renk sayısına, geçişlere,
  yakınlaştırmalara, boşluklara ve kapanışa bak. Ses önemliyse `npx hyperframes transcribe`
  ile döküm al. Müzik ve efektlerin giriş çıkışlarını konuşmayla karşılaştır.
- Her bulguya zaman aralığı, ölçü, izleyiciye etkisi ve markana nasıl uyarlanacağını yaz.
  Örneğin "Her rakam ortada 1,5 saniye kalıyor, altında bir satır açıklama var."
- Her bulgunun karesini defter yanında `referans-kareleri/<kaynak-adi>/` içine koy
  (JPEG, en çok 640 piksel genişlik). Açıp doğru anı gösterdiğini denetle.
  Kareler özel çalışma notudur. Paylaşma ve yayınlama.

## Onay al

Bulguları kısa liste halinde göster, hangilerinin alınacağını sor. `Marka.md` ile
çelişenleri ayrıca sor. Her kararın yerini veya ret nedenini `Referanslar.md` içine
yaz. Sonraki her videoda bu kayıtlara bak.

- Onaylanan genel kuralı `Marka.md` içine ekle.
- Sahneye özgü kuralı `Sahne-Envanteri.md` içine "referans" notuyla yaz.
- Denenecekleri `Acik-Isler.md` içine taşı. Reddedileni "alınmadı" diye işaretle.

Yalnız yöntemi öğren. Başkasının görüntüsünü, müziğini, logosunu, metnini veya
karakterini videona alma.
