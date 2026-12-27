# Sahne kuralları

## Proje

- Kasanın dışında çalış. Yalnız projeye yaz. Ev klasörüne, ayarlara ve diğer
  projelere dokunma. Her kurulum için önce izin al. Ek kütüphane gerekirse sürümü
  sabitle ve notlara yaz.
- `index.html` dosyasını projenin kökünden sun (`bak.mjs` otomatik, `sunucu.py` elle).
  Birden çok sahnede `sahneler/<ad>/index.html` kullan. ES modüllerine bölebilirsin.
  Derleme ve CDN yok. Şablondaki yerel import map ve `/motor.js` yollarını koru.
  API'yi kurulu `node_modules/three` kaynağından doğrula.
- WebGPU için import map'e `"three/webgpu": "/node_modules/three/build/three.webgpu.js"`
  ve `"three/tsl": "/node_modules/three/build/three.tsl.js"` ekle, `bak.mjs` aracına `--webgpu` ver.
- Model, doku, HDRI, yazı tipi, ses veya görsel indirme. Kodla üret. Dış varlık yalnız
  açık istekle eklenir. Kaynağı ve lisansı `NOTLAR.md` içine yaz.
- Pencere değişimine uyum sağla. 1280x720 ve 1920x1080 boyutlarında dene.

## Zaman ve denetim

- Her hareketi `guncelle(T)` içinde yalnız zamandan hesapla. `Math.random` yerine
  `tohumlu()` kullan. [motor.js](motor.js) kiplerini koru. `?t=<sn>` aynı kareyi
  vermeli, `?demo=1` kendi kendine oynamalı. `?nopost=1` efektleri atlar.
  `?masa=1` ve `?aci=` kahramanı döner tablada gösterir.
- `node <skill>/arac/bak.mjs <sahne> --an 2,6,12` ile kare al. Geçişler için
  `--t 6,6.1,6.2,6.3` kullan. En az üç tur bak, eleştir, düzelt ve karede doğrula.
  Kompozisyonu, ışığı, rengi, ölçeği, okunabilirliği ve bozuk alanları incele.
  Referansı yanına koy. Kararsızsan sonraki tur başka bir ana bak.
- Tam ekran parlaklık saniyede en fazla üç kez yanıp sönsün. Doygun kırmızı flaş kullanma.
- Teslimde `ok: true` ve 1280x720'de 50 fps üstü gerekir. `index.html` yanında modülleri
  ve [NOTLAR.md](NOTLAR.md) dosyasını ver. Tüm alanları doldur. Kusurları belirt.
  Ses dinlenmediyse "ses dinlenmedi" yaz.
