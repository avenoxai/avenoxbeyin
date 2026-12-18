# Sahne kuralları

Bu klasörde sahne yapan her ajan için aynı sözleşme. İlk çalışan sürümde durma; çıktına bak ve düzelt.

## Alan

- Proje klasörü not kasasının dışındadır. `node_modules` kasaya girmez.
- Yalnız bu proje klasörüne yaz. Ev klasörüne, ayar dosyalarına, başka projeye dokunma.
- `npm install` ya da başka bir kurulumdan önce kullanıcıya sor.

## Teknik çerçeve

- Giriş noktası `index.html`. Sayfa, kökü proje klasörü olan statik bir sunucudan açılır (`bak.mjs`
  kendi sunucusunu açar; elle izlemek için `sunucu.py`). Birden çok sahne varsa her biri kendi
  klasöründe (`sahneler/<ad>/index.html`); kodu istediğin kadar ES modülüne bölebilirsin.
- Build adımı yok: bundler, vite, esbuild kullanma.
- three yerel `node_modules`'tan, import map ile:

```html
<script type="importmap">
{ "imports": {
  "three": "/node_modules/three/build/three.module.js",
  "three/addons/": "/node_modules/three/examples/jsm/"
} }
</script>
```

- WebGPU ve TSL için ek olarak `"three/webgpu": "/node_modules/three/build/three.webgpu.js"` ve
  `"three/tsl": "/node_modules/three/build/three.tsl.js"`; `bak.mjs`'e `--webgpu` ver.
- Dış varlık varsayılan olarak yok: model, doku, HDRI, yazı tipi, ses, görsel indirme. Geometri, doku ve
  ses kodla üretilir. Kullanıcı açıkça isterse eklenir ve `NOTLAR.md`'ye kaynağı ve lisansıyla yazılır.
- Başka bir kütüphane gerçekten gerekiyorsa önce kullanıcıya sor; eklenirse sürümü sabitlenir ve notlara yazılır.
- Sayfa 1280x720 ve 1920x1080 pencerede düzgün görünür, pencere boyutu değişince uyum sağlar.
- API'den emin değilsen `node_modules/three` kaynağına bak. Hafızadaki eski örnek sürüm farkı taşır.

## Zaman ve kipler

- Her hareket tek saatin (`T`) saf fonksiyonudur. `Math.random` yerine tohumlu rastgele sayı.
- `?t=<sn>` zamanı dondurur; aynı T her yüklemede aynı kareyi verir.
- `?demo=1` etkileşimli sahneyi kendi kendine oynatır. Kayıt ve otomatik denetim bununla yapılır.
- `?nopost=1` post zincirini atlar. `?masa=1` ve `?aci=` kahramanı döner tablada gösterir.
- `motor.js` bunları verir; sahne yalnız `guncelle(T)` yazar.

## Kendi çıktına bakma (zorunlu)

```text
node <skill>/arac/bak.mjs <sahne> --an 2,6,12
node <skill>/arac/bak.mjs <sahne> --t 6,6.1,6.2,6.3
```

- Kareleri aç ve gerçekten bak: kompozisyon, ışık, renk, ölçek, okunabilirlik, boş ya da bozuk alan.
  Referans varsa yanına koy. Eleştir, sonra düzelt.
- En az üç tur "bak, eleştir, düzelt". İlk turda kararsız kaldığın şeyi ikinci turda başka bir andan
  yeniden kontrol et.
- Rapor iddiadır, kare kanıttır. "Düzelttim" demeden önce düzeltmeyi karede gör.
- Bitirmeden önce rapor `ok: true` (konsol hatası yok, 404 yok) ve fps 1280x720'de 50'nin üstünde.
- Tam ekran parlaklık yanıp sönmesi saniyede 3'ü geçmesin; doygun kırmızı flaş olmasın.

## Teslim

- `index.html` ve gerekiyorsa yanında modüller.
- `NOTLAR.md`: görünüm notu, ne yapıldığı, tur tur ne görülüp ne düzeltildiği, son `bak.mjs` raporunun
  `ok` ve `fps` değerleri ve donanım, bilinen kusurlar, doğrulanamayanlar. Ses dinlenmediyse "ses
  dinlenmedi" diye yaz; dinlenmeden "çalışıyor" denmez. Eksik kalanı saklama.
