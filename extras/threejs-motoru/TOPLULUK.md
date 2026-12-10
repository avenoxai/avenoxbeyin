# Topluluk skill'leri ve kütüphaneler

Durum: 10 Aralık 2026. Hiçbiri bu pakete kopyalanmadı; yalnız ne işe yaradıkları ve bağlantıları.

**Kurmadan önce oku.** Skill bir talimat dosyasıdır; ajanın ona uyar. İçinde ne yazdığını bilmeden
kurma. Bir skill'i ya da npm paketini kurmak dışarıdan kod indirmektir; ajan bunu senden onay almadan
yapmaz.

| Ne | Ne verir | Ne vermez, dikkat |
|---|---|---|
| [CloudAI-X/threejs-skills](https://github.com/CloudAI-X/threejs-skills) (MIT) | Güncel API bilgisi, "Common Mistakes" listeleri (r186) | Görünüm kararı vermez. İçeriğini okuduk, sahnede denemedik. |
| [michaelheina/threejs-cinematic-skill-for-agents](https://github.com/michaelheina/threejs-cinematic-skill-for-agents) (MIT) | Post zinciri, kamera dili, altın saat ışığı; örnek kaynak | Sayılar tek bir örnek sahneden; her yeni sahnede yeniden ayar gerekti. Su, kaya, karakter yok. CDN ve bundle varsayar. Belge ile örnek kodda uyuşmayan sayı var (ışık izi gücü 0,085 ve 0,9). Üç sahnede denedik. |
| [gaussian-splat-lite](https://www.npmjs.com/package/gaussian-splat-lite) (Apache-2.0) | three.js içinde Gaussian splat sahnesi, WebGPU ve WebGL2, SDF ile renklendirme ve gizleme | Portal ve fizik hazır değil (sosyal medyada öyle tanıtıldı; portalı kendimiz yazdık). Bir sahnede denedik. |

## Denediğimizde ne gördük

- **Sinematik skill, üç sahne:** post zinciri r187'de değişiklik istemeden çalıştı ve görünümü belirgin
  iyileştirdi. Varsayılan sayıları üç sahnenin üçünde de yeniden ayarlamak gerekti. Su, kaya, kumaş
  ve ağaç modellemesinde yol göstermedi. Özet: görünümü verdi, geometriyi vermedi. Geometri ve
  kahraman ayrı iş ([KAHRAMAN.md](KAHRAMAN.md)).
- **API skill'i:** "Common Mistakes" listelerindeki eski API uyarılarının bir kısmı
  [TAKTIKLER.md](TAKTIKLER.md)'nin "Sık hatalar" tablosunda, r187 kaynağına karşı yeniden okunmuş
  halde var.
- **Splat kütüphanesi:** splat sahnesi, WebGPU ve WebGL2 arka ucu ve SDF ile renklendirme çalıştı.
  Splatlar arasında portal ve splat başına fizik kütüphanede yok.

## three.js'in kendi belgesi

three.js, dil modelleri için bir giriş dosyası yayımlıyor: https://threejs.org/llms.txt (10 Aralık
2026'da açıldı). Oradan tam belgeye (`docs/llms.txt`, `docs/llms-full.txt`) bağlantı veriyor. Yine de
son söz kurulu sürümün kaynağı: `node_modules/three`.
