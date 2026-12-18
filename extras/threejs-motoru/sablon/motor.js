// motor.js: sahnenin saati, URL kipleri, boyut, fps ölçer ve hata katmanı.
// Sahne yalnız guncelle(T) yazar; her hareket T'nin saf fonksiyonudur. Aynı T her yüklemede aynı kare.
//
// URL kipleri:
//   ?t=6.5     zamanı dondur (denetim, tekrar edilebilir kare)
//   ?demo=1    etkileşimli sahne kendi kendine oynar (kayıt ve otomatik denetim bununla)
//   ?nopost=1  post zincirini atla, düz render (post'un etkisini kıyaslamak için)
//   ?masa=1    döner tabla: yalnız kahraman, nötr ışık; ?aci=on|yan|arka|ust|ceyrek sabit açı
//   ?yakin=1   masada yakın plan (eller, eklemler, temas yerleri)
// bak.mjs window.__motor = { fps, T, hazir, kare, kip } nesnesini okur.

import * as THREE from 'three';

export const Q = new URLSearchParams(location.search);
const sayi = (ad) => { const v = parseFloat(Q.get(ad)); return Number.isFinite(v) ? v : null; };

export const kip = {
  t: Q.has('t') ? sayi('t') ?? 0 : null,
  demo: Q.has('demo'),
  nopost: Q.has('nopost'),
  masa: Q.has('masa'),
  aci: Q.get('aci'),
  yakin: Q.has('yakin'),
};

// Hata katmanı: sayfa hatası ekranda da görünsün (konsola bakmayan insan için).
function hataKatmani() {
  const kutu = document.createElement('pre');
  kutu.style.cssText = 'position:fixed;left:8px;bottom:8px;max-width:70vw;max-height:40vh;overflow:auto;margin:0;' +
    'padding:8px 10px;font:12px/1.4 monospace;color:#fff;background:rgba(160,20,20,.88);z-index:99;display:none;white-space:pre-wrap';
  const ekle = (metin) => { kutu.textContent += metin + '\n'; kutu.style.display = 'block'; if (!kutu.isConnected) document.body.appendChild(kutu); };
  addEventListener('error', (e) => ekle(String(e.message || e.error || e)));
  addEventListener('unhandledrejection', (e) => ekle('Promise: ' + String(e.reason?.message || e.reason)));
}
hataKatmani();

// Saat: ses varsa ses saati (görüntü sesle kaymaz), yoksa performance.now(). Geçişte T sıçramaz.
const saat = {
  baz: performance.now() / 1000, kayma: 0, ses: null,
  T() {
    if (kip.t !== null) return kip.t;
    if (this.ses && this.ses.state === 'running') return this.ses.currentTime + this.kayma;
    return performance.now() / 1000 - this.baz;
  },
  sesBagla(ctx) { const simdi = this.T(); this.ses = ctx; this.kayma = simdi - ctx.currentTime; },
};

// Döner tabla: kahramanı kutusuna göre sabit açılardan çerçeveler.
const ACILAR = { on: [0, 8], yan: [90, 8], arka: [180, 8], ust: [0, 80], ceyrek: [35, 20] };
function masaKur(kahraman, yakinHedef) {
  const sahne = new THREE.Scene();
  sahne.background = new THREE.Color(0x5a5d63);
  sahne.add(new THREE.HemisphereLight(0xdfe6f0, 0x3a3833, 1.2));
  const anahtar = new THREE.DirectionalLight(0xffffff, 2.2);
  anahtar.position.set(3, 5, 4);
  sahne.add(anahtar);
  const kutu = new THREE.Box3().setFromObject(kahraman);
  const merkez = new THREE.Vector3();
  const boy = kutu.getSize(new THREE.Vector3()).length() || 1;
  const tabla = new THREE.Mesh(new THREE.CylinderGeometry(boy * 0.6, boy * 0.6, boy * 0.02, 64),
    new THREE.MeshStandardMaterial({ color: 0x77797d, roughness: 0.9 }));
  sahne.add(tabla, kahraman);
  const kamera = new THREE.PerspectiveCamera(30, innerWidth / innerHeight, boy * 0.01, boy * 50);
  return {
    sahne, kamera,
    yerlestir(T) {
      kutu.setFromObject(kahraman).getCenter(merkez);                 // kahraman guncelle(T) ile oynayabilir
      tabla.position.set(merkez.x, kutu.min.y - boy * 0.01, merkez.z);
      const [az, el] = ACILAR[kip.aci] || [(T * 24) % 360, 15];       // açı yoksa tabla yavaş döner
      const hedef = kip.yakin && yakinHedef ? yakinHedef.getWorldPosition(new THREE.Vector3()) : merkez;
      const uzak = boy * (kip.yakin ? 0.7 : 1.9);
      const a = THREE.MathUtils.degToRad(az), e = THREE.MathUtils.degToRad(el);
      kamera.position.set(hedef.x + Math.sin(a) * Math.cos(e) * uzak, hedef.y + Math.sin(e) * uzak, hedef.z + Math.cos(a) * Math.cos(e) * uzak);
      kamera.lookAt(hedef);
    },
  };
}

/**
 * Motoru başlatır.
 * @param {object} o
 * @param {THREE.WebGLRenderer} o.renderer   setAnimationLoop olan bir renderer (WebGPURenderer da olur)
 * @param {THREE.Scene} o.sahne
 * @param {THREE.PerspectiveCamera} o.kamera
 * @param {(T:number)=>void} o.guncelle      her şey T'den türer; içeride Math.random ve birikimli durum yok
 * @param {{render:Function,setSize:Function}} [o.post]  EffectComposer gibi; ?nopost=1 bunu atlar
 * @param {THREE.Object3D} [o.kahraman]      ?masa=1 kipinde tek başına gösterilecek nesne
 * @param {THREE.Object3D} [o.yakinHedef]    ?yakin=1 kipinde kameranın bakacağı nokta (el, bilek)
 * @param {number} [o.pikselTavan=1.5]       Retina'da tampon boyunu sınırlar
 * @param {(ctx:AudioContext)=>void} [o.ses] ilk tıklamada ses kilidi açılınca çağrılır; saat sese geçer
 * @param {(T:number)=>void} [o.sonra]       her render'dan hemen sonra (ölçüm, ?debug=1 satırı)
 */
export function motorKur(o) {
  const { renderer, guncelle, post } = o;
  const pikselTavan = o.pikselTavan ?? 1.5;
  let sahne = o.sahne, kamera = o.kamera, masa = null;
  if (kip.masa && o.kahraman) { masa = masaKur(o.kahraman, o.yakinHedef); sahne = masa.sahne; kamera = masa.kamera; }

  const durum = { fps: 0, T: 0, hazir: false, kare: 0, kip, renderer: renderer.isWebGPURenderer ? 'webgpu' : 'webgl' };
  window.__motor = durum;

  function boyutla() {
    renderer.setPixelRatio(Math.min(devicePixelRatio, pikselTavan));
    renderer.setSize(innerWidth, innerHeight);
    kamera.aspect = innerWidth / innerHeight;
    kamera.updateProjectionMatrix();
    if (post) { post.setPixelRatio?.(Math.min(devicePixelRatio, pikselTavan)); post.setSize(innerWidth, innerHeight); }
  }
  boyutla();
  addEventListener('resize', boyutla);

  // Ses kilidi: tarayıcı sesi kullanıcı hareketi olmadan başlatmaz.
  if (o.ses) {
    const ac = async () => {
      removeEventListener('pointerdown', ac); removeEventListener('keydown', ac);
      const ctx = new AudioContext();
      await ctx.resume();
      o.ses(ctx);
      saat.sesBagla(ctx);
    };
    addEventListener('pointerdown', ac); addEventListener('keydown', ac);
  }

  let sayac = 0, pencere = performance.now();
  renderer.setAnimationLoop(() => {
    const T = saat.T();
    guncelle(T);
    if (masa) masa.yerlestir(T);
    if (post && !kip.nopost && !masa) post.render(); else renderer.render(sahne, kamera);
    o.sonra?.(T);
    durum.T = T; durum.kare++;
    if (durum.kare >= 2) durum.hazir = true;                          // ilk iki kare: derleme ve yükleme
    sayac++;
    const simdi = performance.now();
    if (simdi - pencere >= 1000) { durum.fps = Math.round((sayac * 1000) / (simdi - pencere)); sayac = 0; pencere = simdi; }
  });
  return durum;
}

// Tohumlu rastgele sayı: yerleşim her yüklemede aynı olsun (Math.random turlar arası kıyası bozar).
export function tohumlu(a = 1234) {
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
