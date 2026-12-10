#!/usr/bin/env node
// bak.mjs: sahneyi başlıksız Chrome ya da Edge'de açar, kare alır, istersen kayıt alır,
// konsol hatalarını, başarısız istekleri ve fps'i JSON rapor olarak basar.
// Kendi geçici sunucusunu açıp kapatır; ayrıca sunucu çalıştırman gerekmez. Ağa çıkmaz, bir şey kurmaz.
//
// Kullanım (proje klasöründen):
//   node <skill>/arac/bak.mjs <sahne> [--an 2,6,12] [--t 6,6.1,6.2] [--cikti ekran/<ad>] [--boyut 1280x720]
//        [--sorgu "?demo=1"] [--kayit 12] [--tus "ArrowUp:1500,Space:100"] [--tikla "640,360"]
//        [--webgpu] [--kok <klasör>] [--tarayici <yol>]
//
//   <sahne>     proje köküne göre sahne klasörü; kökteki index.html için "."
//   --an        sayfa yüklendikten sonra kare alınacak saniyeler (varsayılan 2,6,12)
//   --t         donmuş anlar: her biri için sayfa ?t=<sn> ile yeniden açılır (adımlı kare dizisi)
//   --cikti     kare klasörü (varsayılan ekran/<sahne adı>)
//   --sorgu     adrese eklenecek sorgu, ör. "?demo=1" ya da "?masa=1&aci=yan"
//   --kayit     bu kadar saniyelik webm kaydı (playwright'in ffmpeg'ini ister)
//   --tus       karelerden önce sırayla basılacak tuşlar, Tus:süre_ms
//   --tikla     yüklenince tıklanacak nokta (ses kilidini açmak, "başla" düğmesi)
//   --webgpu    WebGPU bayraklarını aç
//   --kok       proje kökü (varsayılan: çalıştırdığın klasör); node_modules burada aranır
//   --tarayici  Chrome ya da Edge yoksa kullanılacak Chromium yolu
// Çıkış kodu: 0 rapor temiz, 1 hata ya da başarısız istek var, 2 kurulum ya da kullanım sorunu, 3 beklenmedik hata.

import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const argv = process.argv.slice(2);
const hataVer = (mesaj, kod = 2) => { console.error(mesaj); process.exit(kod); };
if (!argv.length || argv[0] === '--yardim' || argv[0] === '-h' || argv[0].startsWith('--')) {
  hataVer('kullanım: node bak.mjs <sahne> [--an 2,6,12] [--t 6,6.1] [--cikti ekran/<ad>] [--boyut 1280x720] [--sorgu "?demo=1"] [--kayit 12] [--tus "Space:100"] [--tikla "640,360"] [--webgpu] [--kok <klasör>] [--tarayici <yol>]');
}
const sec = (ad, varsayilan) => {
  const i = argv.indexOf('--' + ad);
  if (i < 0) return varsayilan;
  const deger = argv[i + 1];
  return deger === undefined || deger.startsWith('--') ? true : deger;
};
const sayilar = (metin) => String(metin).split(',').map((s) => s.trim()).filter(Boolean).map(Number).filter(Number.isFinite);

const KOK = path.resolve(String(sec('kok', process.cwd())));
const sahne = argv[0].replace(/\\/g, '/').replace(/\/+$/, '').replace(/^\.\/?/, '');
const sahneAdi = sahne ? sahne.replace(/^sahneler\//, '').replace(/\//g, '-') : path.basename(KOK);
const anlar = sec('an', false) === false && sec('t', false) !== false ? [] : sayilar(sec('an', '2,6,12'));
const donuk = sec('t', false) === false ? [] : sayilar(sec('t', ''));
const [W, H] = String(sec('boyut', '1280x720')).split('x').map(Number);
const cikti = path.resolve(KOK, String(sec('cikti', path.join('ekran', sahneAdi))));
const tuslar = typeof sec('tus', '') === 'string' ? sec('tus', '') : '';
const tikla = typeof sec('tikla', '') === 'string' ? sec('tikla', '') : '';
const kayitSn = Number(sec('kayit', 0)) || 0;
const webgpu = sec('webgpu', false) === true;
const sorgu = typeof sec('sorgu', '') === 'string' ? sec('sorgu', '') : '';
const tarayiciYolu = typeof sec('tarayici', '') === 'string' ? sec('tarayici', '') : '';

if (!fs.existsSync(KOK) || !fs.statSync(KOK).isDirectory()) hataVer(`Proje kökü yok: ${KOK}`);
if (!Number.isFinite(W) || !Number.isFinite(H) || W < 16 || H < 16) hataVer('--boyut GENxYUK biçiminde olmalı, ör. 1280x720');
if (!fs.existsSync(path.join(KOK, sahne, 'index.html'))) hataVer(`Sahne bulunamadı: ${path.join(KOK, sahne, 'index.html')}. Sahne yolunu proje köküne göre ver ya da --kok kullan.`);

// playwright-core proje klasöründen çözülür (skill klasöründen değil); NODE_PATH de geçerli.
let chromium;
try {
  const gerek = createRequire(path.join(KOK, 'package.json'));
  const pw = await import(pathToFileURL(gerek.resolve('playwright-core')).href);
  chromium = pw.chromium || pw.default?.chromium;
  if (!chromium) throw new Error('chromium dışa aktarımı yok');
} catch {
  hataVer(`playwright-core bulunamadı (${KOK} ve üst klasörleri, NODE_PATH).\nProje klasöründe kullanıcıya sorup çalıştır: npm install three playwright-core\nÖnce durumu gör: python3 <skill>/arac/kontrol.py --proje "${KOK}"`, 2);
}

const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.json': 'application/json', '.png': 'image/png', '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.svg': 'image/svg+xml', '.glb': 'model/gltf-binary',
  '.gltf': 'model/gltf+json', '.wasm': 'application/wasm', '.hdr': 'application/octet-stream',
  '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.wav': 'audio/wav', '.woff2': 'font/woff2', '.ttf': 'font/ttf',
  '.glsl': 'text/plain; charset=utf-8', '.txt': 'text/plain; charset=utf-8',
};

const sunucu = http.createServer((istek, yanit) => {
  let p;
  try { p = decodeURIComponent(istek.url.split('?')[0]); } catch { yanit.writeHead(400); return yanit.end(); }
  if (p === '/favicon.ico') { yanit.writeHead(204); return yanit.end(); }
  if (p.endsWith('/')) p += 'index.html';
  const dosya = path.resolve(KOK, '.' + p);
  if (dosya !== KOK && !dosya.startsWith(KOK + path.sep)) { yanit.writeHead(403); return yanit.end(); }
  fs.readFile(dosya, (hata, veri) => {
    if (hata) { yanit.writeHead(404); return yanit.end('404'); }
    yanit.writeHead(200, { 'Content-Type': MIME[path.extname(dosya).toLowerCase()] || 'application/octet-stream', 'Cache-Control': 'no-store' });
    yanit.end(veri);
  });
});

const bekle = (ms) => new Promise((r) => setTimeout(r, ms));
const adresYap = (port, ekT) => {
  const q = new URLSearchParams(sorgu.replace(/^\?/, ''));
  if (ekT !== undefined) q.set('t', String(ekT));
  const s = q.toString();
  return `http://127.0.0.1:${port}/${sahne ? sahne + '/' : ''}${s ? '?' + s : ''}`;
};
const goreli = (p) => path.relative(KOK, p).split(path.sep).join('/');

async function tarayiciAc() {
  const args = ['--enable-gpu', '--ignore-gpu-blocklist', '--autoplay-policy=no-user-gesture-required', '--mute-audio'];
  if (process.platform === 'darwin') args.push('--use-angle=metal');
  if (webgpu) args.push('--enable-unsafe-webgpu', '--enable-features=Vulkan,WebGPU');
  const denemeler = tarayiciYolu ? [{ executablePath: tarayiciYolu }] : [{ channel: 'chrome' }, { channel: 'msedge' }];
  const hatalar = [];
  for (const d of denemeler) {
    try { return { tarayici: await chromium.launch({ ...d, headless: true, args }), ad: d.channel || d.executablePath }; }
    catch (e) { hatalar.push(`${d.channel || d.executablePath}: ${String(e.message || e).split('\n')[0]}`); }
  }
  hataVer(`Tarayıcı açılamadı. Chrome ya da Edge kurulu olmalı; Chromium için --tarayici <yol> ver.\n${hatalar.join('\n')}`, 2);
}

async function calis() {
  await new Promise((r) => sunucu.listen(0, '127.0.0.1', r));
  const port = sunucu.address().port;
  fs.mkdirSync(cikti, { recursive: true });
  const { tarayici, ad: tarayiciAdi } = await tarayiciAc();

  const rapor = {
    ok: false, sahne: sahne || '.', adres: adresYap(port).replace(`http://127.0.0.1:${port}`, ''), boyut: `${W}x${H}`,
    tarayici: tarayiciAdi, kareler: [], fps: null, motor: null, renderer: null,
    konsolHatalari: [], konsolUyarilari: [], sayfaHatalari: [], basarisizIstekler: [], kayit: null,
  };

  async function sayfaAc(adres, kayitla) {
    const baglam = await tarayici.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1,
      ...(kayitla ? { recordVideo: { dir: cikti, size: { width: W, height: H } } } : {}) });
    const sayfa = await baglam.newPage();
    sayfa.on('console', (m) => {
      const metin = m.text().slice(0, 400);
      if (m.type() === 'error') rapor.konsolHatalari.push(metin);
      else if (m.type() === 'warning') rapor.konsolUyarilari.push(metin);
    });
    sayfa.on('pageerror', (e) => rapor.sayfaHatalari.push(String(e.stack || e.message || e).slice(0, 600)));
    sayfa.on('requestfailed', (r) => rapor.basarisizIstekler.push(`${r.url()} (${r.failure()?.errorText || '?'})`));
    sayfa.on('response', (r) => { if (r.status() >= 400) rapor.basarisizIstekler.push(`${r.url()} (HTTP ${r.status()})`); });
    await sayfa.goto(adres, { waitUntil: 'load', timeout: 60000 });
    return { baglam, sayfa };
  }
  const motorHazir = (sayfa) => sayfa.waitForFunction(() => !window.__motor || window.__motor.hazir, null, { timeout: 15000 }).catch(() => {});
  async function etkiles(sayfa) {
    if (tikla) { const [x, y] = String(tikla).split(',').map(Number); await bekle(500); await sayfa.mouse.click(x, y); }
    if (tuslar) {
      for (const parca of String(tuslar).split(',')) {
        const [tus, ms] = parca.split(':');
        await sayfa.keyboard.down(tus.trim()); await bekle(Number(ms) || 100); await sayfa.keyboard.up(tus.trim());
      }
    }
  }

  // 1) Akan zamanda kareler, fps ve renderer bilgisi
  if (anlar.length || !donuk.length) {
    const { baglam, sayfa } = await sayfaAc(adresYap(port), false);
    const t0 = Date.now();
    await etkiles(sayfa);
    for (const s of [...anlar].sort((a, b) => a - b)) {
      const kalan = s * 1000 - (Date.now() - t0);
      if (kalan > 0) await bekle(kalan);
      const dosya = path.join(cikti, `an${String(s).padStart(2, '0')}.png`);
      await sayfa.screenshot({ path: dosya });
      rapor.kareler.push(goreli(dosya));
    }
    // fps: 2 sn boyunca requestAnimationFrame sayımı (60 çoğu ekranda tarayıcının tavanıdır)
    rapor.fps = await sayfa.evaluate(() => new Promise((bitti) => {
      let n = 0; const bas = performance.now();
      const adim = () => { n++; if (performance.now() - bas < 2000) requestAnimationFrame(adim); else bitti(Math.round((n / (performance.now() - bas)) * 1000)); };
      requestAnimationFrame(adim);
    })).catch(() => null);
    rapor.motor = await sayfa.evaluate(() => (window.__motor ? JSON.parse(JSON.stringify({
      fps: window.__motor.fps, T: window.__motor.T, hazir: window.__motor.hazir, kare: window.__motor.kare, kip: window.__motor.kip,
    })) : null)).catch(() => null);
    rapor.renderer = await sayfa.evaluate(() => {
      try {
        const c = document.createElement('canvas');
        const gl = c.getContext('webgl2') || c.getContext('webgl');
        const ek = gl && gl.getExtension('WEBGL_debug_renderer_info');
        return { webgl: gl ? (ek ? gl.getParameter(ek.UNMASKED_RENDERER_WEBGL) : 'var') : 'yok', webgpu: !!navigator.gpu,
          canvas: document.querySelectorAll('canvas').length };
      } catch (e) { return { hata: String(e) }; }
    }).catch(() => null);
    await baglam.close();
  }

  // 2) Donmuş anlar: her T için temiz yükleme; aynı T her seferinde aynı kareyi vermeli
  for (const t of donuk) {
    const { baglam, sayfa } = await sayfaAc(adresYap(port, t), false);
    await motorHazir(sayfa);
    await sayfa.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))).catch(() => {});
    const dosya = path.join(cikti, `T${t.toFixed(2).padStart(6, '0')}.png`);
    await sayfa.screenshot({ path: dosya });
    rapor.kareler.push(goreli(dosya));
    await baglam.close();
  }

  // 3) İsteğe bağlı kayıt; ffmpeg yoksa kareler geçerli kalır, kayit null olur
  if (kayitSn > 0) {
    try {
      const v = await sayfaAc(adresYap(port), true);
      await etkiles(v.sayfa);
      await bekle(kayitSn * 1000);
      const video = v.sayfa.video();
      await v.baglam.close();
      if (video) {
        const kaynak = await video.path();
        const hedef = path.join(cikti, 'kayit.webm');
        fs.renameSync(kaynak, hedef);
        rapor.kayit = goreli(hedef);
      }
    } catch (e) {
      rapor.kayit = null;
      rapor.kayitNotu = `Kayıt alınamadı: ${String(e.message || e).split('\n')[0]}. Playwright'in ffmpeg'i gerekir: npx playwright-core install ffmpeg (indirme yapar, kullanıcıya sor).`;
    }
  }

  await tarayici.close();
  sunucu.close();
  const tekil = (a) => [...new Set(a)].slice(0, 25);
  for (const k of ['konsolHatalari', 'konsolUyarilari', 'sayfaHatalari', 'basarisizIstekler']) rapor[k] = tekil(rapor[k]);
  rapor.ok = !rapor.konsolHatalari.length && !rapor.sayfaHatalari.length && !rapor.basarisizIstekler.length;
  console.log(JSON.stringify(rapor, null, 2));
  process.exit(rapor.ok ? 0 : 1);
}

calis().catch((e) => { console.error('bak.mjs beklenmedik hata:', e); try { sunucu.close(); } catch {} process.exit(3); });
