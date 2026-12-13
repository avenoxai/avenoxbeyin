# Görünüm taktikleri (three.js r187)

Sahneyi "çalışıyor"dan "film karesi"ne taşıyan kurallar. Kalite poligondan çok ışıktan, atmosferden
ve ölçülü post'tan gelir. API adları three r187 kaynağında okundu; kod parçaları r187 ile başlıksız
Chrome'da hatasız çalıştı. Sayılar başlangıç değeridir: her sahnede karede yeniden ayarla. Burada
geçmeyen bir API'yi kullanmadan önce `node_modules/three` içinde ara.

## 1. Hero kare ve kamera

Rotadan önce tek bir kahraman kare kur: tek kamera, donmuş zaman (`?t=`). Sıra: gök ve ana ışık,
kahraman, atmosfer, en son post. Kare `?nopost=1` ile de iyi görünmeli; grade eksik ışığı onarmaz.
Önce `NOTLAR.md`'deki yedi satırlık görünüm notunu doldur ("güzel görünsün" değil, fiziksel talimat:
"anahtar ışık soldan, 35 derece yüksekten, sıcak"). Lens: geniş 24-28 mm, normal 35-40 mm, yakın 50-85 mm.

- Lens `camera.setFocalLength(mm)` ile. Ufuk üçte bir çizgisinde, kahraman üçler kuralında; ortada,
  göz hizasında, varsayılan açılı kamera "demo" der. Hiçbir çekim tam durağan olmasın; kamera araziye,
  suya, nesneye girmesin.

Rota T'nin saf fonksiyonu olmalı (aynı T, aynı kare). Çekim içinde sabit hız:

```js
const V = (x, y, z) => new THREE.Vector3(x, y, z);
const CEKIMLER = [                                   // sn, mm, başlangıç, bitiş, bakış
  { sure: 9, mm: 28, bas: V(-9, 2, 12), son: V(-6, 1.8, 9.5), bak: V(0, 1, 0) },
  { sure: 7, mm: 50, bas: V(3, 1.2, 4), son: V(2.4, 1.3, 3), bak: V(0, 1.1, 0) },
];
const TOPLAM = CEKIMLER.reduce((a, c) => a + c.sure, 0), bakis = new THREE.Vector3();
function kameraAt(T) {
  let u = T % TOPLAM, c = CEKIMLER[0];
  for (c of CEKIMLER) { if (u < c.sure) break; u -= c.sure; }
  kamera.position.lerpVectors(c.bas, c.son, u / c.sure);
  kamera.position.y += Math.sin(T * 0.7) * 0.03 + Math.sin(T * 1.9) * 0.01;   // el kamerası nefesi
  kamera.setFocalLength(c.mm);
  kamera.lookAt(bakis.copy(c.bak));
}
```

## 2. Işık

Tek kural: tek bir ana ışık vektörü. Gökteki güneş ya da ay diski, `DirectionalLight` konumu, gölge
yönü ve sudaki parıltı hep aynı vektörden türesin.

- **Dolgu:** düşük şiddetli `HemisphereLight`. Formu görmek için dolguyu değil anahtarı düzelt; tek
  beyaz `AmbientLight` düz ve plastik gösterir.
- **Gölge:** yalnız ana ışık gölge versin, `shadow.mapSize` 2048, kutu kahramana sıkı. Akne varsa
  `normalBias`'ı artır, nesne gölgesinden kopuyorsa azalt. Tam siyah gölgede `light.shadow.intensity`
  (r187, varsayılan 1) ile hafiflet. `PointLight` gölgesi açma; sahneyi altı kez daha çizer.
- **Fiziksel birim:** `PointLight` decay varsayılanı 2; istediğin aydınlık için şiddet yaklaşık
  `hedef × uzaklık²`. `new THREE.PointLight(0xffffff, 1, 100)` gibi eski örnekler neredeyse görünmez.
- **HDR yalnız kaynakta:** `new THREE.Color(r, g, b)` doğrusaldır, 1'i aşabilir. Küçük çekirdekler
  (ampul, LED) 1'in üstünde, geniş ışıklı yüzeyler 1'in altında; yoksa bloom kareyi sütleştirir.
- Üretilmiş referans görselde güneş kadrajdayken kameraya bakan yüzler de aydınlık olabilir; fiziksel
  değildir. Eşlemek istersen bilerek gölgesiz zayıf bir dolgu ekle ve notlara yaz.

## 3. Malzeme

- Her yüzeye aynı stok `MeshStandardMaterial` verme. Malzeme sınıfı başına pürüzlülük: boyalı metal
  0,35-0,5; ıslak yüzey 0,1-0,2; taş ve beton 0,8-0,95. Bu aralıklar genel zanaat kuralıdır, ölçüm değil.
- Renk dokusu `tex.colorSpace = THREE.SRGBColorSpace`; normal, pürüzlülük ve veri dokuları varsayılanda
  (`NoColorSpace`) kalır. `renderer.outputColorSpace` zaten sRGB; dokunma.
- `DataTexture` varsayılanı `NearestFilter`, mipmap kapalı: bloklu, uzakta titrer. Kodla ürettiğin
  dokuda `LinearFilter`, `LinearMipmapLinearFilter`, `generateMipmaps = true`, `needsUpdate = true`.
- Küre ve silindir yığını yerine `LatheGeometry`, `ExtrudeGeometry`, pah ve ölçek ipuçları.
- Kendi `ShaderMaterial`'ının fragment sonuna `#include <tonemapping_fragment>` ve
  `#include <colorspace_fragment>`; ekrana doğrudan çizerken (`?nopost=1`) çevrim kendiliğinden olmaz.

## 4. Atmosfer ve pus

- `scene.fog = new THREE.FogExp2(ufukRengi, d)`. r187 formülü `1 - exp(-(d × mesafe)²)`. Uzaklık D'de
  sis payı f istiyorsan `d = Math.sqrt(-Math.log(1 - f)) / D`.
- Sis rengi = göğün ufuk rengi, yoksa ufukta sert çizgi kalır; kubbede `fog: false`. Üç katman: ön
  koyu ve ayrıntılı, orta kahraman ve en yüksek kontrast, arka gökten koyu siluet.
- Ortam yansıması için kendi göğünü PMREM'le (`fromScene`'in `far` varsayılanı 100, kubbeyi keser).
  Gök kubbesi gece örneğidir; gündüz için renkleri değiştir ya da `three/addons/objects/Sky.js` kullan:

```js
const pmrem = new THREE.PMREMGenerator(renderer);
const ortamSahnesi = new THREE.Scene(); ortamSahnesi.add(gok.clone());   // aşağıdaki kubbe
sahne.environment = pmrem.fromScene(ortamSahnesi, 0.04, 0.5, 20000).texture;
sahne.environmentIntensity = 0.25;   // material.envMapIntensity yalnız material.envMap varken okunur
```

```js
const ayYonu = new THREE.Vector3(-0.45, 0.42, -0.79).normalize();   // TEK ana ışık vektörü
const gok = new THREE.Mesh(new THREE.SphereGeometry(5000, 48, 24), new THREE.ShaderMaterial({
  side: THREE.BackSide, depthWrite: false, fog: false,
  uniforms: { uAy: { value: ayYonu }, uTepe: { value: new THREE.Color(0x0b1230) }, uUfuk: { value: new THREE.Color(0x26355f) } },
  vertexShader: `varying vec3 vYon;
    void main() { vYon = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: `uniform vec3 uAy, uTepe, uUfuk; varying vec3 vYon;
    void main() {
      vec3 d = normalize(vYon), c = mix(uUfuk, uTepe, pow(clamp(d.y, 0.0, 1.0), 0.5));
      float m = dot(d, uAy);
      c += vec3(0.75, 0.82, 1.0) * (smoothstep(0.99985, 0.9999, m) * 8.0 + pow(max(m, 0.0), 400.0) * 0.4);
      gl_FragColor = vec4(c, 1.0);
      #include <tonemapping_fragment>
      #include <colorspace_fragment>
    }` }));
gok.renderOrder = -1; sahne.add(gok);   // guncelle(T): gok.position.copy(kamera.position)
```

## 5. Su (kısa)

- **Uzak su:** `three/addons/objects/Water.js` ve kodla üretilmiş normal dokusu; yüzey düz, yalnız
  normaller oynar. `sunColor`'ı 1'in üstüne çıkarma: aynı renk dağınık terimde de kullanılıyor.
  `distortionScale` varsayılanı 20; küçük başla. `Water2.js` normal dokusu verilmezse
  `textures/water/*.jpg` yüklemeye çalışır, 404 verir.
- **Yakın su:** kendi `ShaderMaterial`'ın; aynı Gerstner toplamı vertex'te yer değiştirme, fragment'ta
  normal için. Normali vertex'ten alırsan uzakta parıltı kaybolur.

```glsl
const int NW = 4;                       // yön (x, y), genlik A (m), dalga boyu L (m)
const vec4 W[NW] = vec4[](vec4(1.0, 0.0, 0.35, 38.0), vec4(0.82, 0.57, 0.22, 23.0),
                          vec4(0.6, -0.8, 0.12, 14.0), vec4(-0.3, 0.95, 0.07, 8.5));
const float QS = 0.6;                   // toplam diklesme payı 1'in altında: yüzey katlanmaz
vec3 gerstner(vec2 p, float t, float iz, out vec3 n) {
  vec3 o = vec3(p.x, 0.0, p.y), s = vec3(0.0);
  for (int i = 0; i < NW; i++) {
    vec2 d = normalize(W[i].xy); float L = W[i].w, k = 6.2831853 / L, q = QS / (k * W[i].z * float(NW));
    float A = W[i].z * (1.0 - smoothstep(0.18 * L, 0.5 * L, iz));   // piksel izinden kısa dalgayı söndür
    float th = k * dot(d, p) - sqrt(9.81 * k) * t, c = cos(th), sn = sin(th);
    o += vec3(d.x * q * A * c, A * sn, d.y * q * A * c);
    s += vec3(d.x * k * A * c, q * k * A * sn, d.y * k * A * c);
  }
  n = normalize(vec3(-s.x, 1.0 - s.y, -s.z)); return o;
}
```

Vertex'te `iz = 0.0`; fragment'ta `iz = 2.0 * (fwidth(xz.x) + fwidth(xz.y))` (`xz` yer değiştirmemiş
dünya konumu). Fresnel `0.02 + 0.98 * pow(1.0 - max(dot(n, v), 0.0), 5.0)`; yansıma yönünde
`R.y = abs(R.y) + 0.002` ki aşağı bakan dalga sırtı gri leke yapmasın. Yüzen nesne aynı dalgayı JS'te
okusun. Köpük ve iz dalgadan türesin, bağımsız kayan doku olmasın.

## 6. Post zinciri ve sırası

Sıra: `RenderPass` -> `UnrealBloomPass` (doğrusal HDR) -> `OutputPass` (tone mapping ve sRGB, bir kez)
-> bitiş geçişi (renk, vinyet, gren, dither). Composer'ı `motorKur({ ..., post: composer })` ile ver;
`?nopost=1` onu atlar.

```js
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
// renderer: new THREE.WebGLRenderer({ antialias: false }); MSAA composer hedefinde
const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(1, 1, { type: THREE.HalfFloatType, samples: 4 }));
composer.addPass(new RenderPass(sahne, kamera));
const bloom = new UnrealBloomPass(new THREE.Vector2(innerWidth, innerHeight), 0.3, 0.3, 1.0); // güç, yarıçap, eşik
composer.addPass(bloom);
composer.addPass(new OutputPass());
const bitis = new ShaderPass({
  uniforms: { tDiffuse: { value: null }, uZaman: { value: 0 }, uGren: { value: 0.035 }, uVinyet: { value: 0.22 } },
  vertexShader: `varying vec2 vUv;
    void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: `uniform sampler2D tDiffuse; uniform float uZaman, uGren, uVinyet; varying vec2 vUv;
    float h(vec2 p) { return fract(sin(dot(p, vec2(12.9898, 78.233))) * 43758.5453); }
    void main() {
      vec3 c = texture2D(tDiffuse, vUv).rgb; float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
      c *= mix(vec3(0.97, 1.0, 1.04), vec3(1.04, 1.0, 0.95), smoothstep(0.15, 0.75, l)); // serin gölge, sıcak ışık
      vec2 q = vUv - 0.5; c *= 1.0 - uVinyet * dot(q, q) * 2.0;
      c += (h(gl_FragCoord.xy + fract(uZaman * 24.0) * 97.0) - 0.5) * uGren * (0.35 + 2.6 * l * (1.0 - l));
      c += (h(gl_FragCoord.xy * 1.37 + 11.0) - 0.5) * 0.003;                                // bantlaşmaya karşı
      gl_FragColor = vec4(c, 1.0);
    }` });
composer.addPass(bitis);   // guncelle(T): bitis.uniforms.uZaman.value = T;
```

- `EffectComposer`'ın kendi hedefi HalfFloat ama MSAA'sız; canvas'taki `antialias: true` composer'da
  işlemez. Hedefi yukarıdaki gibi `samples: 4` ile ver.
- Bloom eşiği Rec.709 luminansına bakar (0,2126 R + 0,7152 G + 0,0722 B). Geniş yüzey eşiği aşarsa kare
  sütleşir. Başlangıç: güç 0,2-0,4, yarıçap 0,2-0,4, eşik 1,0. En yakın çekimde bloom açık ve kapalı
  kıyasla; ortalama parlaklık belirgin artıyorsa düşür.
- Bir NaN bloom üzerinden bütün ekrana yayılır (ilk kare siyah ya da tek renk blok). `pow`'dan önce
  `max(x, 0.0)`, bölmeden önce `max(payda, 1e-4)`.
- Kromatik sapma, lens kiri, glitch ilk turların tipik kusurudur; gerekçesi yoksa ekleme. Alan
  derinliği yalnız yakın planda; `BokehPass`'in `maxblur` varsayılanı 1,0 (ekranın tamamı bulanır).
- Her efekti tek tek kapatıp aynı karede kıyasla. Çıkarınca kare kötüleşmiyorsa efekti sil.
- **WebGPU yolu:** `import * as THREE from 'three/webgpu'`, `await renderer.init()`,
  `new THREE.RenderPipeline(renderer)` (`PostProcessing` r183'ten beri eski ad), `pass` `three/tsl`'den,
  `bloom` `three/addons/tsl/display/BloomNode.js`'den. Bu yolda `ShaderMaterial` ve `EffectComposer`
  çalışmaz. Import map'e `three/webgpu` ve `three/tsl` ekle, `bak.mjs`'e `--webgpu` ver.

## 7. Performans bütçesi

- Hedef: 1280x720'de `bak.mjs` fps'i 50'nin üstünde. 60 çoğu ekranda tarayıcının tavanıdır; güçlü
  makinede 60 zayıf donanımda 60 demek değil, notlara donanımı yaz. Piksel oranı tavanı 1,5 (`motor.js`).
- Çizim çağrısı sahne geçişi başına 100'ün altında kalsın (`renderer.info.render.calls`). Composer bir
  karede birkaç kez render eder: `renderer.info.autoReset = false` ve karede bir `renderer.info.reset()`.
- Tekrarlayan her şey tek çağrıda: aynı geometri `InstancedMesh` (`setMatrixAt`, `setColorAt`); farklı
  geometri aynı malzeme `BatchedMesh` (`addGeometry`, `addInstance`, `setMatrixAt`); durağan parçalar
  `mergeGeometries` (`three/addons/utils/BufferGeometryUtils.js`); binlerce uzak ışık tek `Points`.
- Gerçek ışık az, gölge veren bir; diğer lambalar emissive ve bloom. Döngüde `new` ile ayırma yapma.

## 8. Denetim parametreleri

Şablonun `motor.js`'i şunları verir; kendi sahnende sahneye özel olanları ekle:

| Parametre | Ne yapar |
|---|---|
| `?t=6.5` | Zamanı dondurur; aynı T her yüklemede aynı kare |
| `?demo=1` | Etkileşimli sahne kendi kendine oynar |
| `?nopost=1` | Post zincirini atlar |
| `?masa=1&aci=yan` | Döner tabla, yalnız kahraman ([KAHRAMAN.md](KAHRAMAN.md)) |
| `?yakin=1` | Masada yakın plan |

Sık eklenenler: `?debug=1`, `?nobloom=1`, `?cam=2` (tek çekime kilitle). `console.warn` satırları
`bak.mjs` raporunun `konsolUyarilari` alanına düşer, `ok`'u bozmaz. Ölçüm render'dan hemen sonra
(`motorKur({ ..., sonra })`; `renderer.info.autoReset = false` ile):

```js
const DEBUG = new URLSearchParams(location.search).has('debug');
const prob = Object.assign(document.createElement('canvas'), { width: 64, height: 36 });
const pctx = prob.getContext('2d', { willReadFrequently: true });
let sonraki = 2;
function sonra(T) {
  if (DEBUG && performance.now() / 1000 >= sonraki) {
    pctx.drawImage(renderer.domElement, 0, 0, 64, 36);
    const px = pctx.getImageData(0, 0, 64, 36).data, L = [];
    for (let i = 0; i < px.length; i += 4) L.push((0.2126 * px[i] + 0.7152 * px[i + 1] + 0.0722 * px[i + 2]) / 255);
    L.sort((a, b) => a - b);
    console.warn(`[durum] T=${T.toFixed(2)} ort=${(L.reduce((a, b) => a + b) / L.length).toFixed(3)} ` +
      `p1=${L[23].toFixed(3)} p99=${L[2280].toFixed(3)} cagri=${renderer.info.render.calls}`);
    sonraki = performance.now() / 1000 + 2;
  }
  renderer.info.reset();
}
```

`p1` sıfıra yakınsa siyahlar ezik, belirgin yüksekse siyah sütleşmiş. `cagri` turdan tura artıyorsa
nesne ya da malzeme çoğalıyor.

## 9. Sık hatalar

| Belirti | Neden | Çözüm |
|---|---|---|
| İlk kare siyah ya da tek renk blok | Shader'da NaN, bloom yayıyor | `?nopost=1` ile bak; `pow` ve bölmeyi koru |
| Bir efekt hiç görünmüyor | GLSL `smoothstep(a, b, x)`'te a > b: tanımsız, bizim denemede Metal'de 0 döndü | Her zaman a < b; ters eğri için `1.0 - smoothstep(a, b, x)` |
| JS'te geçiş ters ya da sabit | `THREE.MathUtils.smoothstep(x, min, max)` imzası GLSL'den farklı sırada | Önce `x` |
| Konsolda Clock uyarısı | `THREE.Clock` r183'ten beri eski | Zamanı `motor.js` saatinden al; gerekirse `THREE.Timer` |
| "PCFSoftShadowMap has been removed" uyarısı | r187'de kaldırıldı, PCF'e düşüyor | `PCFShadowMap` (varsayılan) |
| `outputEncoding`, `sRGBEncoding` etkisiz | r187'de yok, atama boşa gider | Sil; dokuda `tex.colorSpace` |
| `examples/js/...` ya da `three.min.js` 404 | Paket yalnız modül build ve `examples/jsm` içerir | `three/addons/...` |
| Composer'la kenarlar tırtıklı | Composer hedefinde MSAA varsayılan 0 | Hedefe `samples: 4` |
| Renkler soluk ya da fazla doygun | Zincirde `OutputPass` yok ya da iki kez tone mapping | Zincirin sonunda bir `OutputPass` |
| Bütün kare süt beyazı | Geniş yüzey HDR, bloom eşiği aşılıyor | Geniş yüzey 1'in altında, HDR yalnız küçük kaynakta |
| İki turun kıyası anlamsız | Yerleşim `Math.random` ile her yüklemede değişiyor | `motor.js`'teki `tohumlu()` |
| `?t=` aynı kareyi vermiyor | Hareket önceki kareye bağlı (birikimli durum) | Her şeyi T'den hesapla; fizik gerekiyorsa sabit adımla T'ye kadar yeniden koştur |

Kuralların bir kısmı topluluk skill'lerinden ([TOPLULUK.md](TOPLULUK.md)) ve deneme notlarından damıtıldı.
