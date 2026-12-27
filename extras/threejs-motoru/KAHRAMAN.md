# Kahramanı önce döner tablada dene

Karakteri, aracı veya ana nesneyi `motorKur({ ..., kahraman })` ile ver.
`?masa=1` nesneyi gri fonda, yumuşak dolguyla ve tek ana ışıkla döndürür.
Sabit açı için `aci` değerini `on`, `yan`, `arka`, `ust` ve hafif yukarıdan
`ceyrek` olarak sırayla dene. Her açıya ayrı çıktı klasörü ver.

```text
node <skill>/arac/bak.mjs . --sorgu "?masa=1&aci=on" --t 0,2,4 --cikti ekran/masa-on
```

`&yakin=1` ile el veya bilek gibi `yakinHedef` noktasına yaklaş.
Kusurları giderdikten sonra sahneye koy, ana kadrajda da yakından bak.

## Karakter

Her pozu ve geçişi önden ve yandan incele. Geçişleri 0,1 saniye arayla tara
(`--t 6,6.1,6.2`). Kolu elin tutacağı noktadan bilek, dirsek ve omuza doğru hesapla.

- Omuz yerinde mi, dirsek doğru yöne bükülüyor mu, kol ele kadar kesintisiz mi?
- Parmaklar nesneye değiyor mu? Eller ayrı görünüyor mu? Yüz açık mı?
- Uzuvlar gövdeye veya nesneye giriyor mu? Boyları değişiyor mu, poz sıçrıyor mu?
- İstersen `?kol=1` gibi bir kipte döngüyü küçük adımlarla tarayıp çakışmaları
  ölç. Sonucu yine karede denetle.

## Araç

- Siyah siluetten tanınıyor mu? Camlar ve farlar yerinde mi? Gece farlar ışık veriyor mu?
- Tekerlek yuvaları oyulmuş mu? Tekerlekler yere değiyor mu, temas gölgesi var mı?
- Tekerleklerin dönüşü alınan yola uyuyor mu? Ön tekerlekler direksiyonu izliyor mu?
- Gövde virajda dışa, frende öne yatıyor mu?

Benzer yöntem [André Felipe Souza, 5 Aralık 2026](https://x.com/AndrFelipe45548/status/2129240613082030090).
