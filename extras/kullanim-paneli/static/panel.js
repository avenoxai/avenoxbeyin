'use strict';
/* Kullanım Paneli arayüzü: ham mesaj metni saklamaz, yalnız sayaç/gecikme/hata istatistiklerini çizer.
   Her metin textContent ile yazılır; ham HTML dizgisi kullanılmaz. */
(function () {
  const BOLUMLER = ['usage', 'usage-jev'];
  const SVG = 'http://www.w3.org/2000/svg';
  const RENK = { inp: 'var(--girdi)', cc: 'var(--yazma)', out: 'var(--cikti)', cr: 'var(--okuma)' };
  const meta = function (name) { const n = document.querySelector('meta[name="' + name + '"]'); return n ? n.content : ''; };
  const CSRF = meta('panel-csrf');
  if (!CSRF) { return; }

  function el(tag, props) {
    const node = document.createElement(tag);
    Object.entries(props || {}).forEach(function (p) {
      const k = p[0], v = p[1];
      if (v === undefined || v === null || v === false) { return; }
      if (k === 'text') { node.textContent = String(v); }
      else if (k === 'class') { node.className = v; }
      else if (k === 'on') { Object.entries(v).forEach(function (e) { node.addEventListener(e[0], e[1]); }); }
      else if (k === 'style') { node.style.cssText = v; }
      else { node.setAttribute(k, String(v)); }
    });
    for (let i = 2; i < arguments.length; i += 1) {
      const c = arguments[i];
      if (c === null || c === undefined || c === false) { continue; }
      if (Array.isArray(c)) { c.forEach(function (x) { if (x) { node.append(x instanceof Node ? x : document.createTextNode(String(x))); } }); }
      else { node.append(c instanceof Node ? c : document.createTextNode(String(c))); }
    }
    return node;
  }
  function svg(tag, attrs) {
    const node = document.createElementNS(SVG, tag);
    Object.entries(attrs || {}).forEach(function (p) { node.setAttribute(p[0], String(p[1])); });
    return node;
  }
  function bosalt(n) { while (n.firstChild) { n.removeChild(n.firstChild); } return n; }
  function $(id) { return document.getElementById(id); }
  function bildir(text, hata) {
    const item = el('div', { class: hata ? 'hata' : '', role: hata ? 'alert' : 'status', text: text });
    $('bildirim').append(item);
    setTimeout(function () { item.remove(); }, hata ? 7000 : 3500);
  }
  // Yollar görelidir: oturum çerezi yalnız sayfanın kendi uygulama yolunda (/s/<rastgele>/) geçerli.
  async function api(yol, body) {
    const opts = { method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', headers: { Accept: 'application/json' } };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.headers['X-Panel-CSRF'] = CSRF;
      opts.body = JSON.stringify(body);
    }
    const r = await fetch(yol, opts);
    let veri = null;
    try { veri = await r.json(); } catch (e) { veri = null; }
    if (r.status === 401) { window.location.replace('/'); }
    if (!r.ok) { throw new Error((veri && veri.mesaj) || ('HTTP ' + r.status)); }
    return veri;
  }
  function kisa(n) {
    n = Number(n || 0);
    if (n >= 1e9) { return (n / 1e9).toFixed(2) + ' B'; }
    if (n >= 1e6) { return (n / 1e6).toFixed(1) + ' M'; }
    if (n >= 1e3) { return (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + ' K'; }
    return String(Math.round(n));
  }
  function sayiTam(n) { return Math.round(Number(n || 0)).toLocaleString('tr-TR'); }
  function tarih(ts) {
    if (!ts) { return ''; }
    const d = new Date(ts);
    return isNaN(d) ? String(ts) : d.toLocaleString('tr-TR', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
  }
  function taze(r) { return (r.inp || 0) + (r.out || 0) + (r.cc5 || 0) + (r.cc1h || 0); }
  function tahmin() { return el('span', { class: 'tahmin', title: 'Karakter sayısından tahmin (4 karakter ≈ 1 token)', text: 'tahmin' }); }
  function rozet(text, sinif) { return text ? el('span', { class: 'rozet' + (sinif ? ' ' + sinif : ''), text: text }) : null; }
  function hataGoster(kap, e) { bosalt(kap).append(el('p', { class: 'bos', text: 'Yüklenemedi: ' + e.message })); }

  // --- gezinme ----------------------------------------------------------------
  const yuklendi = {};
  function goster() {
    let ad = window.location.hash.replace('#', '');
    if (BOLUMLER.indexOf(ad) < 0) { ad = 'usage'; }
    document.querySelectorAll('.gorunum').forEach(function (g) { g.hidden = g.id !== 'gorunum-' + ad; });
    document.querySelectorAll('.yan nav a').forEach(function (a) { a.classList.toggle('secili', a.dataset.gorunum === ad); });
    if (!yuklendi[ad]) {
      yuklendi[ad] = true;
      (ad === 'usage' ? usageYukle : jevYukle)();
    }
  }

  // --- oturum detay çekmecesi -------------------------------------------------
  let cekmece = null;
  let sonOturumIstek = 0;
  function kapatCekmece() { sonOturumIstek += 1; if (cekmece) { cekmece.remove(); cekmece = null; } }
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') { kapatCekmece(); } });
  function ac(baslik, alanlar) {
    kapatCekmece();
    const govde = el('div');
    cekmece = el('aside', { class: 'cekmece', role: 'dialog', 'aria-label': baslik },
      el('header', {}, el('h3', { text: baslik }), el('button', { class: 'ikincil', type: 'button', text: 'Kapat', on: { click: kapatCekmece } })),
      el('dl', { class: 'alanlar' }, alanlar.filter(function (a) { return a[1] !== undefined && a[1] !== null && a[1] !== ''; })
        .map(function (a) { return [el('dt', { text: a[0] }), el('dd', { text: a[1] })]; }).flat()),
      govde);
    document.body.append(cekmece);
    return govde;
  }

  // --- tooltip ----------------------------------------------------------------
  let kutucuk = null;
  function ipucuGoster(e, satirlar) {
    if (!kutucuk) { kutucuk = el('div', { class: 'panel-ipucu', role: 'tooltip' }); document.body.append(kutucuk); }
    bosalt(kutucuk);
    satirlar.forEach(function (s) {
      kutucuk.append(s.baslik ? el('strong', { text: s.baslik })
        : el('div', { class: 'ip-satir' }, el('span', {}, s.renk ? el('i', { style: 'background:' + s.renk }) : null, s.ad), el('b', { text: s.deger })));
    });
    kutucuk.hidden = false;
    const x = Math.min(e.clientX + 14, window.innerWidth - kutucuk.offsetWidth - 8);
    const y = Math.min(e.clientY + 14, window.innerHeight - kutucuk.offsetHeight - 8);
    kutucuk.style.left = x + 'px'; kutucuk.style.top = y + 'px';
  }
  function ipucuGizle() { if (kutucuk) { kutucuk.hidden = true; } }

  // --- Kullanım ---------------------------------------------------------------
  const ayar = { gun: '30', proje: '', cr: false, olcu: 'taze', gorunum: 'gun', jevUsd: false };
  try { Object.assign(ayar, JSON.parse(localStorage.getItem('kullanim-paneli') || '{}')); } catch (e) { /* kapalı */ }
  function kaydet() { try { localStorage.setItem('kullanim-paneli', JSON.stringify(ayar)); } catch (e) { /* kapalı */ } }
  let USAGE = null;
  const suz = { tarih: '', saat: null };
  function suzVar(x) { return !!(x.tarih || (x.saat !== null && x.saat !== undefined)); }
  function suzSorgu(x) { return (x.tarih ? '&tarih=' + encodeURIComponent(x.tarih) : '') + (x.saat !== null && x.saat !== undefined ? '&saat=' + x.saat : ''); }
  function suzCubugu(x, temizle, not) {
    if (!suzVar(x)) { return null; }
    const parcalar = [];
    if (x.tarih) { parcalar.push('gün: ' + x.tarih); }
    if (x.saat !== null && x.saat !== undefined) {
      parcalar.push('saat: ' + String(x.saat).padStart(2, '0') + ':00 ile ' + String((x.saat + 1) % 24).padStart(2, '0') + ':00 arası');
    }
    return el('div', { class: 'suzgec' }, el('strong', { text: 'Süzgeç' }), ' ', parcalar.join(' · '), ' ',
      el('button', { type: 'button', class: 'ikincil', text: 'Süzgeci temizle', on: { click: temizle } }),
      not ? el('small', { class: 'aciklama', text: ' ' + not }) : null);
  }
  let sonUsageIstek = 0;
  async function usageYukle(yenile) {
    const istek = ++sonUsageIstek;
    const kap = $('usage-icerik');
    if (!USAGE) { bosalt(kap).append(el('p', { class: 'bos', text: 'Transkript metrikleri okunuyor…' })); }
    try {
      const veri = await api('api/usage?gun=' + encodeURIComponent(ayar.gun) + '&proje=' + encodeURIComponent(ayar.proje) + suzSorgu(suz) + (yenile ? '&yenile=1' : ''));
      if (istek !== sonUsageIstek) { return; }
      USAGE = veri;
      usageCiz();
    } catch (e) {
      if (istek === sonUsageIstek) { hataGoster(kap, e); }
    }
  }
  function olc(r) { return ayar.olcu === 'taze' ? taze(r) : (ayar.olcu === 'out' ? (r.out || 0) : (r.toplam || 0)); }
  const OLCU_AD = { taze: 'taze token (input + output + cache yazma)', toplam: 'toplam (cache okuma dahil)', out: 'output' };

  function usageCiz() {
    const v = USAGE, kap = bosalt($('usage-icerik'));
    const secim = function (ad, degerler, deger, degis) {
      const s = el('select', { 'aria-label': ad, on: { change: function () { degis(s.value); } } });
      degerler.forEach(function (d) { const o = el('option', { value: d[0], text: d[1] }); if (String(d[0]) === String(deger)) { o.selected = true; } s.append(o); });
      return el('label', {}, ad + ' ', s);
    };
    const projeSecenekleri = [['', 'Tümü']].concat(v.projeler.map(function (p) { return [p, p]; }));
    if (ayar.proje && v.projeler.indexOf(ayar.proje) < 0) {
      projeSecenekleri.push([ayar.proje, ayar.proje + ' (kayıt yok)']);
    }
    kap.append(el('div', { class: 'arac-cubugu' },
      secim('Dönem', [['1', 'Bugün'], ['7', '7 gün'], ['14', '14 gün'], ['30', '30 gün'], ['90', '90 gün'], ['0', 'Tümü']], ayar.gun, function (x) { ayar.gun = x; kaydet(); usageYukle(); }),
      secim('Proje', projeSecenekleri, ayar.proje, function (x) { ayar.proje = x; kaydet(); usageYukle(); }),
      secim('Ölçü', [['taze', 'Taze token'], ['toplam', 'Toplam'], ['out', 'Output']], ayar.olcu, function (x) { ayar.olcu = x; kaydet(); usageCiz(); }),
      el('button', { type: 'button', class: 'ikincil', text: 'Yenile', on: { click: function () { usageYukle(true); } } }),
      el('span', { class: 'aciklama', text: 'Son okuma ' + tarih(v.son_okuma) + ' · ambardaki ilk gün ' + (v.ilk_gun || '?') })));
    const t = v.toplam;
    kap.append(el('div', { class: 'izgara' }, [
      ['Taze token', kisa(t.taze), 'input + output + cache yazma'],
      ['Cache okuma', kisa(t.cr), Math.round(100 * (t.cr || 0) / Math.max(t.toplam || 1, 1)) + '% toplamın'],
      ['Output', kisa(t.out), (t.istek || 0) + ' API cevabı'],
      ['Cache yazma', kisa((t.cc5 || 0) + (t.cc1h || 0)), '1 saatlik: ' + kisa(t.cc1h) + ' · 5 dk: ' + kisa(t.cc5)],
      ['Oturum', String(v.oturum_sayisi), 'en çok 200 listelenir'],
      ['Açılış bağlamı', v.acilis.ortalama_baglam ? kisa(v.acilis.ortalama_baglam) : '?', 'oturum başına ortalama, ölçülen'],
    ].map(function (c) { return el('div', { class: 'kart' }, el('div', { class: 'etiket', text: c[0] }), el('div', { class: 'deger', text: c[1] }), el('small', { class: 'aciklama', text: c[2] })); })));
    if (v.ipuclari.length) {
      kap.append(el('div', { class: 'bolum' }, el('h2', {}, 'Dikkat noktaları', el('small', { text: 'ölçümden çıkan gözlemler; karar senin' })),
        v.ipuclari.map(function (i) { return el('div', { class: 'ipucu' }, el('strong', { text: i.baslik }), el('span', { text: i.metin })); })));
    }
    kap.append(gunlukGrafik(v.gunluk));
    const uc = suzCubugu(suz, function () { suz.tarih = ''; suz.saat = null; usageYukle(); }, 'Araç çıktıları ve hook bağlamı saat taşımaz, yalnız güne göre süzülür.');
    if (uc) { kap.append(uc); }
    kap.append(el('div', { class: 'iki-sutun' },
      yatayBolum('Model', v.model, 'model'), yatayBolum('Proje', v.proje, 'project'), yatayBolum('Ana oturum ve subagent', v.ajan, 'ajan')));
    kap.append(acilisBolum(v.acilis));
    kap.append(oturumTablosu(v.oturumlar));
    kap.append(el('div', { class: 'iki-sutun' }, topTurlar(v.top_tur), topAjanlar(v.top_ajan)));
    kap.append(el('div', { class: 'iki-sutun' },
      karakterBolum('Araç çıktıları', 'Bağlama giren araç sonucu; her turda cache\'ten yeniden okunur.', v.araclar, 'tool', 'cagri'),
      karakterBolum('Hook bağlamı', 'Hook\'ların her olayda eklediği metin.', v.hooklar, 'hook', 'adet')));
    kap.append(el('p', { class: 'aciklama', text: 'Ambar: ' + v.ambar + ' · kaynak: ' + v.kaynak }));
  }

  function sutunDetay(baslik, g, bolen) {
    const b = bolen || 1;
    const f = function (v) { return kisa((v || 0) / b) + ' (' + sayiTam((v || 0) / b) + ')'; };
    return [{ baslik: baslik },
      { ad: 'Input', renk: RENK.inp, deger: f(g.inp) },
      { ad: 'Cache yazma', renk: RENK.cc, deger: f((g.cc5 || 0) + (g.cc1h || 0)) },
      { ad: 'Output', renk: RENK.out, deger: f(g.out) },
      { ad: 'Cache okuma', renk: RENK.cr, deger: f(g.cr) },
      { ad: 'Taze toplam', deger: f(taze(g)) },
      { ad: 'Genel toplam', deger: f(g.toplam) },
      { ad: 'API cevabı', deger: bolen && bolen !== 1 ? ((g.istek || 0) / b).toFixed(1) : String(g.istek || 0) }];
  }

  function gunlukGrafik(gunler) {
    const v = USAGE;
    const saatlik = ayar.gorunum === 'saat';
    const kutu = el('div', { class: 'bolum grafik' });
    const crKutu = el('input', { type: 'checkbox' }); crKutu.checked = !!ayar.cr;
    crKutu.addEventListener('change', function () { ayar.cr = crKutu.checked; kaydet(); usageCiz(); });
    const sec = function (ad, deger) {
      return el('button', { type: 'button', class: (saatlik ? deger === 'saat' : deger !== 'saat') ? '' : 'ikincil', text: ad,
        on: { click: function () { ayar.gorunum = deger; kaydet(); usageCiz(); } } });
    };
    const bolen = saatlik ? Math.max(v.gun_sayisi || 1, 1) : 1;
    const t = v.toplam;
    kutu.append(el('h2', {}, el('span', { class: 'gecis' }, sec('Günlük', 'gun'), sec('Saatlik', 'saat')),
      el('label', { class: 'aciklama' }, crKutu, ' cache okumayı da göster (çok büyük, ölçeği ezer)')));
    kutu.append(el('p', { class: 'aciklama', text: saatlik
      ? 'Günün her saatinde ortalama kullanım: dönemdeki toplam, verisi olan ' + v.gun_sayisi + ' güne bölündü. Bir saate tıklayınca alttaki listeler o saate daralır.'
      : 'Gün gün kullanım. Sütunun üzerine gel, bütün rakamlar görünür; tıklayınca alttaki listeler o güne daralır.' }));
    kutu.append(el('div', { class: 'lejant' }, [['Input', RENK.inp, t.inp], ['Cache yazma', RENK.cc, (t.cc5 || 0) + (t.cc1h || 0)], ['Output', RENK.out, t.out]]
      .concat(ayar.cr ? [['Cache okuma', RENK.cr, t.cr]] : [])
      .map(function (x) { return el('span', {}, el('i', { style: 'background:' + x[1] }), x[0] + ' ' + kisa(x[2])); })));
    let seri;
    if (saatlik) {
      const harita = {}; (v.saatlik || []).forEach(function (h) { harita[h.saat] = h; });
      seri = [];
      for (let h = 0; h < 24; h += 1) {
        seri.push({ tur: 'saat', anahtar: h, etiket: String(h).padStart(2, '0'), veri: harita[h] || {},
          baslik: String(h).padStart(2, '0') + ':00 ile ' + String((h + 1) % 24).padStart(2, '0') + ':00 arası, günlük ortalama' });
      }
    } else {
      seri = gunler.map(function (g) { return { tur: 'tarih', anahtar: g.day, etiket: g.day.slice(5), veri: g, baslik: g.day }; });
    }
    if (!seri.length || !gunler.length) { kutu.append(el('p', { class: 'bos', text: 'Bu dönemde veri yok.' })); return kutu; }
    const W = 900, H = 220, P = 40, adim = (W - P - 10) / seri.length, bw = Math.max(1, adim - 3);
    const deger = function (g) { return ((g.inp || 0) + (g.cc5 || 0) + (g.cc1h || 0) + (g.out || 0) + (ayar.cr ? (g.cr || 0) : 0)) / bolen; };
    const max = Math.max.apply(null, seri.map(function (s) { return deger(s.veri); }).concat([1]));
    const s = svg('svg', { viewBox: '0 0 ' + W + ' ' + (H + 24), role: 'img', 'aria-label': saatlik ? 'Saatlik ortalama token' : 'Günlük token' });
    [0, 0.5, 1].forEach(function (f) {
      const y = H - f * (H - 10);
      s.append(svg('line', { x1: P, x2: W, y1: y, y2: y, stroke: 'var(--cizgi)', 'stroke-width': 1 }));
      const tx = svg('text', { x: 0, y: y + 3 }); tx.textContent = kisa(max * f); s.append(tx);
    });
    seri.forEach(function (sut, i) {
      const g = sut.veri, x = P + 4 + i * adim;
      let y = H;
      [['inp', g.inp], ['cc', (g.cc5 || 0) + (g.cc1h || 0)], ['out', g.out]].concat(ayar.cr ? [['cr', g.cr]] : []).forEach(function (p) {
        const h = (p[1] || 0) / bolen / max * (H - 10);
        if (h <= 0) { return; }
        y -= h;
        s.append(svg('rect', { x: x, y: y, width: bw, height: h, fill: RENK[p[0]], class: 'bar' }));
      });
      const alan = svg('rect', { x: x - 1, y: 0, width: bw + 2, height: H, fill: 'transparent', class: 'alan' });
      alan.addEventListener('mousemove', function (e) { ipucuGoster(e, sutunDetay(sut.baslik, g, bolen)); });
      alan.addEventListener('mouseleave', ipucuGizle);
      alan.addEventListener('click', function () {
        if (sut.tur === 'saat') { suz.saat = suz.saat === sut.anahtar ? null : sut.anahtar; }
        else { suz.tarih = suz.tarih === sut.anahtar ? '' : sut.anahtar; }
        ipucuGizle(); usageYukle();
      });
      if (suz[sut.tur] === sut.anahtar) { s.append(svg('rect', { x: x - 1, y: 0, width: bw + 2, height: H, fill: 'none', stroke: 'var(--limon)', 'stroke-width': 1.5 })); }
      s.append(alan);
      if (seri.length <= 31 || i % Math.ceil(seri.length / 20) === 0) {
        const tx = svg('text', { x: x + bw / 2, y: H + 14, 'text-anchor': 'middle' }); tx.textContent = sut.etiket; s.append(tx);
      }
    });
    kutu.append(s);
    return kutu;
  }

  function kalan(kutu, satirlar, sinir) {
    if (satirlar.length > sinir) { kutu.append(el('p', { class: 'aciklama', text: '… ve ' + (satirlar.length - sinir) + ' satır daha' })); }
    return kutu;
  }

  function yatayBolum(baslik, satirlar, anahtar) {
    const kutu = el('div', { class: 'bolum' }, el('h2', {}, baslik, el('small', { text: OLCU_AD[ayar.olcu] })));
    if (!satirlar.length) { kutu.append(el('p', { class: 'bos', text: 'Veri yok.' })); return kutu; }
    const max = Math.max.apply(null, satirlar.map(olc).concat([1]));
    const top = satirlar.reduce(function (a, r) { return a + olc(r); }, 0) || 1;
    satirlar = satirlar.slice().sort(function (a, b) { return olc(b) - olc(a); });  // sunucu toplama göre sıralar
    kutu.append(el('div', { class: 'yatay' }, satirlar.slice(0, 12).map(function (r) {
      const parca = ayar.olcu === 'taze' ? [['inp', r.inp], ['cc', (r.cc5 || 0) + (r.cc1h || 0)], ['out', r.out]] : [[ayar.olcu === 'out' ? 'out' : 'cr', olc(r)]];
      return el('div', { class: 'satir', title: (r.istek || 0) + ' istek · toplam ' + kisa(r.toplam) + ' · cache okuma ' + kisa(r.cr) },
        el('span', { class: 'ad', text: r[anahtar] }),
        el('span', { class: 'izi' }, parca.map(function (p) { return el('span', { style: 'width:' + (100 * (p[1] || 0) / max).toFixed(2) + '%;background:' + RENK[p[0]] }); })),
        el('span', { class: 'sayi', text: kisa(olc(r)) + ' · ' + Math.round(100 * olc(r) / top) + '%' }));
    })));
    return kalan(kutu, satirlar, 12);
  }

  function acilisBolum(a) {
    const kutu = el('div', { class: 'bolum' }, el('h2', {}, 'Oturum açılış yükü', el('small', { text: a.oturum + ' ana oturum' })));
    if (!a.oturum) { kutu.append(el('p', { class: 'bos', text: 'Bu dönemde açılış yok.' })); return kutu; }
    kutu.append(el('p', { class: 'aciklama', text: 'İlk cevaptan önceki bağlam (ölçülen): ortalama ' + kisa(a.ortalama_baglam) + ', medyan ' + kisa(a.medyan_baglam) + ', en büyük ' + kisa(a.en_buyuk) +
      '. Bileşenler ek uzunluklarından tahmin; kalan kısım ölçülemeyen araç tanımları ve yerleşik istemdir.' }));
    const satirlar = a.parcalar.map(function (p) { return { ad: p.ad, tok: p.ortalama_karakter / 4, tahmin: true }; });
    if (a.olculmeyen_kalan) { satirlar.push({ ad: 'Ölçülmeyen kalan (araç tanımları vb.)', tok: a.olculmeyen_kalan, tahmin: true }); }
    const max = Math.max.apply(null, satirlar.map(function (s) { return s.tok; }).concat([1]));
    const denom = a.ortalama_baglam || 1;
    kutu.append(el('div', { class: 'yatay' }, satirlar.map(function (s) {
      return el('div', { class: 'satir' }, el('span', { class: 'ad' }, s.ad, s.tahmin ? tahmin() : null),
        el('span', { class: 'izi' }, el('span', { style: 'width:' + (100 * s.tok / max).toFixed(1) + '%;background:var(--yazma)' })),
        el('span', { class: 'sayi', text: '~' + kisa(s.tok) + ' · ' + Math.round(100 * s.tok / denom) + '%' }));
    })));
    if (a.seri.length > 1) {
      const W = 900, H = 90, max2 = Math.max.apply(null, a.seri.map(function (x) { return x.baglam; }).concat([1]));
      const s = svg('svg', { viewBox: '0 0 ' + W + ' ' + (H + 6), 'aria-label': 'Açılış bağlamı zaman içinde' });
      const pts = a.seri.map(function (x, i) { return (i / (a.seri.length - 1) * (W - 10) + 5).toFixed(1) + ',' + (H - x.baglam / max2 * (H - 10)).toFixed(1); });
      s.append(svg('polyline', { points: pts.join(' '), fill: 'none', stroke: 'var(--limon)', 'stroke-width': 2 }));
      a.seri.forEach(function (x, i) {
        const c = svg('circle', { cx: (i / (a.seri.length - 1) * (W - 10) + 5), cy: H - x.baglam / max2 * (H - 10), r: 3, fill: 'var(--limon)' });
        const ti = svg('title'); ti.textContent = tarih(x.ts) + ' · ' + kisa(x.baglam); c.append(ti); s.append(c);
      });
      kutu.append(el('div', { class: 'grafik' }, el('small', { class: 'aciklama', text: 'Son ' + a.seri.length + ' oturumun açılış bağlamı' }), s));
    }
    return kutu;
  }

  function tablo(kolonlar, satirlar, tikla, varsayilan) {
    let sira = varsayilan || kolonlar.find(function (k) { return k.sayi; }).ad, ters = sira !== '#';
    const govde = el('tbody'), bas = el('tr');
    function ciz() {
      const s = satirlar.slice().sort(function (a, b) {
        const k = kolonlar.find(function (x) { return x.ad === sira; });
        const va = k.deger(a), vb = k.deger(b);
        return (typeof va === 'number' ? va - vb : String(va).localeCompare(String(vb), 'tr')) * (ters ? -1 : 1);
      });
      bosalt(govde);
      s.forEach(function (r) {
        govde.append(el('tr', { class: tikla ? 'tik' : '', on: tikla ? { click: function () { tikla(r); } } : null },
          kolonlar.map(function (k) {
            const v = k.goster ? k.goster(r) : k.deger(r);
            return el('td', { class: k.sol ? 'sol' : '' }, v instanceof Node ? v : (k.sayi ? kisa(v) : String(v === null || v === undefined ? '' : v)));
          })));
      });
      bas.querySelectorAll('th').forEach(function (th) { th.classList.toggle('sirali', th.dataset.ad === sira); });
    }
    kolonlar.forEach(function (k) {
      bas.append(el('th', { class: k.sol ? 'sol' : '', 'data-ad': k.ad, title: 'Sırala', text: k.ad,
        on: { click: function () { if (sira === k.ad) { ters = !ters; } else { sira = k.ad; ters = true; } ciz(); } } }));
    });
    ciz();
    return el('div', { class: 'tablo-kutu' }, el('table', { class: 'tablo' }, el('thead', {}, bas), govde));
  }

  function oturumTablosu(satirlar) {
    const kutu = el('div', { class: 'bolum' }, el('h2', {}, 'Oturumlar', el('small', { text: 'satıra tıkla: tur sayıları ve bağlam büyümesi (metin yok)' })));
    kutu.append(tablo([
      { ad: 'Oturum', sol: true, deger: function (r) { return String(r.session || '').slice(0, 12); } },
      { ad: 'Proje', sol: true, deger: function (r) { return r.project; } },
      { ad: 'Son', deger: function (r) { return r.son || ''; }, goster: function (r) { return tarih(r.son); } },
      { ad: 'Tur', deger: function (r) { return r.tur || 0; } },
      { ad: 'Taze', sayi: true, deger: taze },
      { ad: 'Output', sayi: true, deger: function (r) { return r.out || 0; } },
      { ad: 'Cache okuma', sayi: true, deger: function (r) { return r.cr || 0; } },
      { ad: 'Toplam', sayi: true, deger: function (r) { return r.toplam || 0; } },
      { ad: 'Subagent', sayi: true, deger: function (r) { return r.ajan_toplam || 0; } },
      { ad: 'En büyük bağlam', sayi: true, deger: function (r) { return r.en_buyuk_baglam || 0; } },
      { ad: 'Model', sol: true, deger: function (r) { return (r.modeller || '').replace(/claude-/g, ''); } },
    ], satirlar, oturumDetay, ayar.olcu === 'taze' ? 'Taze' : (ayar.olcu === 'out' ? 'Output' : 'Toplam')));
    return kutu;
  }

  function topTurlar(satirlar) {
    const kutu = el('div', { class: 'bolum' }, el('h2', {}, 'En çok token tüketen 10 tur', el('small', { text: 'oturum + tur numarası (mesaj metni tutulmaz)' })));
    kutu.append(tablo([
      { ad: 'Tur', sol: true, deger: function (r) { return (r.project || '') + ' · #' + r.prompt_idx + ' (' + String(r.session || '').slice(0, 8) + ')'; } },
      { ad: 'Zaman', deger: function (r) { return r.ts || ''; }, goster: function (r) { return tarih(r.ts); } },
      { ad: 'Taze', sayi: true, deger: taze },
      { ad: 'Toplam', sayi: true, deger: function (r) { return r.toplam || 0; } },
      { ad: 'Cevap', deger: function (r) { return r.istek || 0; } },
    ], satirlar, function (r) { oturumDetay(r); }, 'Toplam'));
    return kutu;
  }

  function topAjanlar(satirlar) {
    const kutu = el('div', { class: 'bolum' }, el('h2', {}, 'En maliyetli 10 subagent'));
    kutu.append(tablo([
      { ad: 'Ajan', sol: true, deger: function (r) { return (r.agent_type || 'bilinmeyen') + ' · ' + (r.project || '') + ' (' + String(r.session || '').slice(0, 8) + ')'; } },
      { ad: 'Taze', sayi: true, deger: taze },
      { ad: 'Toplam', sayi: true, deger: function (r) { return r.toplam || 0; } },
      { ad: 'Cevap', deger: function (r) { return r.istek || 0; } },
    ], satirlar, function (r) { oturumDetay(r); }, 'Toplam'));
    return kutu;
  }

  function karakterBolum(baslik, aciklama, satirlar, anahtar, adetAd) {
    const kutu = el('div', { class: 'bolum' }, el('h2', {}, el('span', {}, baslik, tahmin()), el('small', { text: aciklama })));
    if (!satirlar.length) { kutu.append(el('p', { class: 'bos', text: 'Veri yok.' })); return kutu; }
    const max = Math.max.apply(null, satirlar.map(function (s) { return s.karakter; }).concat([1]));
    kutu.append(el('div', { class: 'yatay' }, satirlar.slice(0, 15).map(function (s) {
      return el('div', { class: 'satir' }, el('span', { class: 'ad', text: s[anahtar].replace(/^mcp__/, '') }),
        el('span', { class: 'izi' }, el('span', { style: 'width:' + (100 * s.karakter / max).toFixed(1) + '%;background:var(--cikti)' })),
        el('span', { class: 'sayi', text: '~' + kisa(s.karakter / 4) + ' · ' + s[adetAd] + '×' }));
    })));
    return kalan(kutu, satirlar, 15);
  }

  async function oturumDetay(r) {
    const govde = ac('Oturum ' + String(r.session || '').slice(0, 12), [['Oturum', r.session], ['Proje', r.project]]);
    const istek = ++sonOturumIstek;
    govde.append(el('p', { class: 'bos', text: 'Yükleniyor…' }));
    try {
      const d = await api('api/oturum?id=' + encodeURIComponent(r.session));
      if (istek !== sonOturumIstek) { return; }
      bosalt(govde);
      const ist = d.istekler;
      if (ist.length > 1) {
        const W = 600, H = 150, max = Math.max.apply(null, ist.map(function (x) { return x.inp + x.cc5 + x.cc1h + x.cr; }).concat([1]));
        const s = svg('svg', { viewBox: '0 0 ' + W + ' ' + (H + 18), 'aria-label': 'Bağlam büyümesi' });
        const pts = ist.map(function (x, i) { return (i / (ist.length - 1) * (W - 10) + 5).toFixed(1) + ',' + (H - (x.inp + x.cc5 + x.cc1h + x.cr) / max * (H - 10)).toFixed(1); });
        s.append(svg('polyline', { points: pts.join(' '), fill: 'none', stroke: 'var(--yazma)', 'stroke-width': 1.5 }));
        const tx = svg('text', { x: 5, y: 10 }); tx.textContent = 'en büyük bağlam ' + kisa(max); s.append(tx);
        const tx2 = svg('text', { x: 5, y: H + 14 }); tx2.textContent = ist.length + ' API cevabı boyunca bağlam'; s.append(tx2);
        govde.append(el('div', { class: 'grafik' }, el('h2', { text: 'Bağlam büyümesi' }), s));
      }
      if (d.acilis) {
        govde.append(el('p', { class: 'aciklama', text: 'Açılış bağlamı ' + kisa(d.acilis.baglam) + ' (ölçülen).' }));
      }
      govde.append(el('h2', { text: 'Turlar' }), tablo([
        { ad: '#', deger: function (x) { return x.prompt_idx; } },
        { ad: 'Zaman', sol: true, deger: function (x) { return x.ts || ''; }, goster: function (x) { return tarih(x.ts); } },
        { ad: 'Taze', sayi: true, deger: taze },
        { ad: 'Toplam', sayi: true, deger: function (x) { return x.toplam || 0; } },
        { ad: 'Cevap', deger: function (x) { return x.istek || 0; } },
      ], d.turlar, null, '#'));
      if (d.ajanlar.length) {
        govde.append(el('h2', { text: 'Subagent\'lar' }), tablo([
          { ad: 'Ajan türü', sol: true, deger: function (x) { return x.agent_type || 'bilinmeyen'; } },
          { ad: 'Taze', sayi: true, deger: taze },
          { ad: 'Toplam', sayi: true, deger: function (x) { return x.toplam || 0; } },
        ], d.ajanlar, null, 'Toplam'));
      }
      if (d.araclar.length) {
        govde.append(el('h2', {}, 'Araç çıktıları', tahmin()), tablo([
          { ad: 'Araç', sol: true, deger: function (x) { return x.tool; } },
          { ad: 'Çağrı', deger: function (x) { return x.cagri; } },
          { ad: '~Token', sayi: true, deger: function (x) { return x.karakter / 4; } },
        ], d.araclar, null, '~Token'));
      }
    } catch (e) {
      if (istek === sonOturumIstek) { hataGoster(govde, e); }
    }
  }

  // --- Kullanım-Jev -----------------------------------------------------------
  const jevSuz = { tarih: '', saat: null };
  let JEV = null;
  let sonJevIstek = 0;
  async function jevYukle() {
    const istek = ++sonJevIstek;
    const kap = $('jev-icerik');
    if (!JEV) { bosalt(kap).append(el('p', { class: 'bos', text: 'Yükleniyor…' })); }
    try {
      const veri = await api('api/jev?x=1' + suzSorgu(jevSuz));
      if (istek !== sonJevIstek) { return; }
      JEV = veri;
      jevCiz();
    } catch (e) {
      if (istek === sonJevIstek) { hataGoster(kap, e); }
    }
  }
  function yuzde(x) { return x === null || x === undefined ? '?' : (100 * x).toFixed(1).replace('.', ',') + '%'; }
  function ms(x) { return x === null || x === undefined ? '?' : Math.round(x).toLocaleString('tr-TR') + ' ms'; }
  function evetHayir(x) { return x === true ? 'evet' : (x === false ? 'hayır' : '?'); }
  function dolar(x) { return '$' + Number(x).toFixed(Math.abs(x) < 0.01 ? 4 : 2).replace('.', ','); }
  function jevUsd() { return !!ayar.jevUsd; }
  function jevDeger(r) {
    if (jevUsd()) { return JEV.fiyat_var ? r.usd : null; }
    return (r.input_token || 0) + (r.output_token || 0);
  }
  function jevYaz(r) {
    if (jevUsd()) { return JEV.fiyat_var ? dolar(r.usd || 0) : 'fiyat girilmedi'; }
    return sayiTam((r.input_token || 0) + (r.output_token || 0));
  }
  function jevGrafik(baslik, seri, secili, tikla, aciklama) {
    const kutu = el('div', { class: 'bolum grafik' }, el('h2', {}, baslik, el('small', { text: jevUsd() ? 'USD' : 'token (input + output)' })));
    if (aciklama) { kutu.append(el('p', { class: 'aciklama', text: aciklama })); }
    if (jevUsd() && !JEV.fiyat_var) { kutu.append(el('p', { class: 'bos', text: 'fiyat girilmedi' })); return kutu; }
    const W = 900, H = 160, P = 40, bw = Math.max(4, (W - P - 10) / seri.length - 3);
    const max = Math.max.apply(null, seri.map(function (x) { return jevDeger(x.veri) || 0; }).concat([jevUsd() ? 1e-9 : 1]));
    const s = svg('svg', { viewBox: '0 0 ' + W + ' ' + (H + 24), role: 'img', 'aria-label': baslik });
    [0, 0.5, 1].forEach(function (f) {
      const y = H - f * (H - 10);
      s.append(svg('line', { x1: P, x2: W, y1: y, y2: y, stroke: 'var(--cizgi)', 'stroke-width': 1 }));
      const tx = svg('text', { x: 0, y: y + 3 }); tx.textContent = jevUsd() ? dolar(max * f) : kisa(max * f); s.append(tx);
    });
    seri.forEach(function (sut, i) {
      const x = P + 4 + i * (bw + 3), d = jevDeger(sut.veri) || 0, h = d / max * (H - 10);
      if (h > 0) { s.append(svg('rect', { x: x, y: H - h, width: bw, height: h, fill: RENK.out, class: 'bar' })); }
      const alan = svg('rect', { x: x - 1, y: 0, width: bw + 2, height: H, fill: 'transparent', class: 'alan' });
      alan.addEventListener('mousemove', function (e) {
        ipucuGoster(e, [{ baslik: sut.baslik }, { ad: 'Çağrı', deger: String(sut.veri.cagri || 0) },
          { ad: 'Input token', deger: sayiTam(sut.veri.input_token) },
          { ad: 'Output token', deger: JEV.output_kayitli ? sayiTam(sut.veri.output_token) : 'günlükte yok' },
          { ad: 'Maliyet', deger: JEV.fiyat_var ? dolar(sut.veri.usd || 0) : 'fiyat girilmedi' }]);
      });
      alan.addEventListener('mouseleave', ipucuGizle);
      alan.addEventListener('click', function () { ipucuGizle(); tikla(sut.anahtar); });
      if (secili === sut.anahtar) { s.append(svg('rect', { x: x - 1, y: 0, width: bw + 2, height: H, fill: 'none', stroke: 'var(--limon)', 'stroke-width': 1.5 })); }
      s.append(alan);
      if (seri.length <= 14 || i % 2 === 0) { const tx = svg('text', { x: x + bw / 2, y: H + 14, 'text-anchor': 'middle' }); tx.textContent = sut.etiket; s.append(tx); }
    });
    kutu.append(s);
    return kutu;
  }
  function jevCiz() {
    const j = JEV, kap = bosalt($('jev-icerik'));
    const kart = function (c) { return el('div', { class: 'kart' }, el('div', { class: 'etiket', text: c[0] }), el('div', { class: 'deger', text: c[1] }), el('small', { class: 'aciklama', text: c[2] })); };
    const anahtar = el('input', { type: 'checkbox', role: 'switch' }); anahtar.checked = jevUsd();
    anahtar.addEventListener('change', function () { ayar.jevUsd = anahtar.checked; kaydet(); jevCiz(); });
    kap.append(el('div', { class: 'arac-cubugu' },
      el('label', { class: 'anahtar' }, el('span', { class: jevUsd() ? 'soluk' : 'acik', text: 'token' }), anahtar, el('i', { class: 'dugme' }), el('span', { class: jevUsd() ? 'acik' : 'soluk', text: 'USD' })),
      el('button', { type: 'button', class: 'ikincil', text: 'Yenile', on: { click: jevYukle } }),
      el('span', { class: 'aciklama', text: 'son ' + j.gun + ' gün · kaynak: jev-calls.jsonl' })));
    if (!j.fiyat_var) {
      kap.append(el('p', { class: 'aciklama', text: 'Fiyat girilmedi. USD için ' + j.fiyat.dosya + ' dosyasına dolar / milyon token değerlerini yaz.' }));
    }
    if (!j.output_kayitli) {
      kap.append(el('p', { class: 'aciklama', text: 'Jev çağrı günlüğü output token yazmıyor; maliyet yalnız input token ile hesaplanır.' }));
    } else if (j.fiyat_var && j.fiyat.output === null) {
      kap.append(el('p', { class: 'aciklama', text: 'Output token fiyatı girilmedi; maliyet yalnız input token ile hesaplanır.' }));
    }
    const d = j.durum || {};
    if (d.okunamadi) {
      kap.append(el('p', { class: 'bos', text: 'Jev durumu okunamadı (' + d.okunamadi + '); günlük özeti aşağıda.' }));
    } else {
      kap.append(el('div', { class: 'izgara' }, [
        ['Mod', d.mod || '?', 'kayıtlı mod: ' + (d.kayitli_mod || '?') + (d.kill_switch ? ' · kapatma anahtarı açık' : '')],
        ['Sağlayıcı', d.saglayici || '?',
          d.anahtar_var === null || d.anahtar_var === undefined ? 'kimlik bilgisi okunmaz' : 'anahtar var: ' + evetHayir(d.anahtar_var)],
        ['Otomatik model çağrısı', evetHayir(d.otomatik_model_cagrisi), 'auto_context açıksa evet'],
      ].map(kart)));
      kap.append(el('div', { class: 'lejant' }, (d.ozellikler || []).map(function (o) {
        return rozet(o.ad + ': ' + (o.acik ? 'açık' : 'kapalı'), o.acik ? '' : 'soluk');
      })));
    }
    if (!j.pencere_cagri) {
      kap.append(el('p', { class: 'bos', text: j.toplam_kayit ? 'Son ' + j.gun + ' günde çağrı yok (günlükte toplam ' + j.toplam_kayit + ' kayıt).' : 'Henüz Jev çağrısı kaydı yok.' }));
      return;
    }
    const temizle = function () { jevSuz.tarih = ''; jevSuz.saat = null; jevYukle(); };
    kap.append(jevGrafik('Günlük', j.gunluk.map(function (g) { return { anahtar: g.gun, etiket: g.gun.slice(5), veri: g, baslik: g.gun }; }), jevSuz.tarih,
      function (k) { jevSuz.tarih = jevSuz.tarih === k ? '' : k; jevYukle(); }, 'Sütuna tıkla: alttaki kartlar ve tablolar o güne daralır.'));
    kap.append(jevGrafik('Saatlik', j.saatlik.map(function (h) { return { anahtar: h.saat, etiket: String(h.saat).padStart(2, '0'), veri: h, baslik: String(h.saat).padStart(2, '0') + ':00 ile ' + String((h.saat + 1) % 24).padStart(2, '0') + ':00 arası, ' + j.gun + ' günün toplamı' }; }),
      jevSuz.saat, function (k) { jevSuz.saat = jevSuz.saat === k ? null : k; jevYukle(); }, 'Saat bu bilgisayarın yerel saati; son ' + j.gun + ' günün toplamı.'));
    const jc = suzCubugu(jevSuz, temizle);
    if (jc) { kap.append(jc); }
    kap.append(el('div', { class: 'izgara' }, [
      ['Çağrı', String(j.cagri), suzVar(jevSuz) ? 'süzgece göre' : 'son ' + j.gun + ' gün'],
      ['Gecikme medyan', ms(j.gecikme_medyan_ms), 'p95: ' + ms(j.gecikme_p95_ms)],
      ['Degraded oranı', yuzde(j.degraded_oran), j.degraded + ' çağrı'],
      ['Hata kodu', String(j.hata_sayisi), j.hata_kodlari.length ? j.hata_kodlari.map(function (h) { return h.kod + ' ×' + h.adet; }).join(', ') : 'hata kodu yok'],
      ['Cache isabeti', yuzde(j.cache_oran), j.cache_hit + ' çağrı'],
      jevUsd() ? ['Maliyet', j.fiyat_var ? dolar(j.usd || 0) : 'fiyat girilmedi', j.output_kayitli ? 'input + output' : 'yalnız input token'] : ['Token', kisa(j.input_token + j.output_token), 'input ' + kisa(j.input_token) + ' · output ' + (j.output_kayitli ? kisa(j.output_token) : 'günlükte yok')],
    ].map(kart)));
    if (!j.cagri) { kap.append(el('p', { class: 'bos', text: 'Bu süzgeçte çağrı yok.' })); return; }
    const bas = el('tr', {}, el('th', { class: 'sol', text: 'Amaç' }), el('th', { text: 'Çağrı' }), el('th', { text: 'Gecikme medyan' }), el('th', { text: jevUsd() ? 'Maliyet' : 'Token' }));
    kap.append(el('div', { class: 'bolum' }, el('h2', {}, 'Amaca göre', el('small', { text: jevUsd() ? 'USD' : 'input + output token' })),
      el('table', { class: 'tablo' }, el('thead', {}, bas), el('tbody', {}, j.amac_tablo.map(function (a) {
        return el('tr', {}, el('td', { class: 'sol', text: a.amac }), el('td', { text: String(a.cagri) }), el('td', { text: ms(a.gecikme_medyan_ms) }), el('td', { text: jevYaz(a) }));
      })))));
    const bas2 = el('tr', {}, ['Zaman', 'Amaç', 'Mod', 'Gecikme', 'Input', 'Output', 'Maliyet', 'Degraded', 'Cache', 'Kod'].map(function (b, i) { return el('th', { class: i < 3 ? 'sol' : '', text: b }); }));
    kap.append(el('div', { class: 'bolum' }, el('h2', {}, 'Son çağrılar', el('small', { text: 'en yeni 100' })),
      el('div', { class: 'tablo-kutu' }, el('table', { class: 'tablo' }, el('thead', {}, bas2), el('tbody', {}, j.son_cagrilar.map(function (c) {
        return el('tr', {}, el('td', { class: 'sol', text: tarih(c.at * 1000) }), el('td', { class: 'sol', text: c.amac }), el('td', { class: 'sol', text: c.mod || '' }),
          el('td', { text: ms(c.gecikme_ms) }), el('td', { text: sayiTam(c.input_token) }), el('td', { text: j.output_kayitli ? sayiTam(c.output_token) : 'yok' }),
          el('td', { text: j.fiyat_var ? dolar(c.usd || 0) : 'fiyat girilmedi' }), el('td', { text: c.degraded ? 'evet' : 'hayır' }), el('td', { text: c.cache_hit ? 'evet' : 'hayır' }), el('td', { text: c.kod || '' }));
      }))))));
    kap.append(el('div', { class: 'bolum' }, el('h2', {}, 'Günlük tablo', el('small', { text: 'süzülmez, bütün dönem' })),
      el('div', { class: 'tablo-kutu' }, el('table', { class: 'tablo' }, el('thead', {}, el('tr', {}, el('th', { class: 'sol', text: 'Gün' }), j.amaclar.map(function (a) { return el('th', { text: a }); }),
        el('th', { text: 'Toplam' }), el('th', { text: jevUsd() ? 'Maliyet' : 'Token' }))),
        el('tbody', {}, j.gunluk.slice().reverse().map(function (g) {
          return el('tr', { class: 'tik' + (jevSuz.tarih === g.gun ? ' secili' : ''), on: { click: function () { jevSuz.tarih = jevSuz.tarih === g.gun ? '' : g.gun; jevYukle(); } } },
            el('td', { class: 'sol', text: g.gun }), j.amaclar.map(function (a) { return el('td', { text: String(g.amac[a] || 0) }); }), el('td', { text: String(g.cagri) }), el('td', { text: jevYaz(g) }));
        }))))));
    kap.append(el('p', { class: 'aciklama', text: 'Fiyat dosyası: ' + j.fiyat.dosya + ' · günlük: ' + j.dosya }));
  }

  async function kapat() {
    if (!window.confirm('Kullanım paneli sunucusu kapatılsın mı?')) { return; }
    try { await api('api/kapat', {}); } catch (error) { bildir(error.message, true); return; }
    document.body.append(el('div', { class: 'kapandi', text: 'Sunucu kapandı.' }));
  }
  let sonEtkinlik = 0;
  function etkinlik() {
    const simdi = Date.now();
    if (simdi - sonEtkinlik < 60000) { return; }
    sonEtkinlik = simdi;
    api('api/etkinlik', {}).catch(function () {});
  }

  document.addEventListener('DOMContentLoaded', function () {
    $('kapat').addEventListener('click', kapat);
    ['keydown', 'pointerdown', 'wheel'].forEach(function (name) { window.addEventListener(name, etkinlik, { passive: true }); });
    window.addEventListener('hashchange', goster);
    api('api/durum').then(function (d) {
      $('state-adi').textContent = d.kasa || d.state || '';
      $('bosta-notu').textContent = d.bosta_kapanma_dk + ' dakika kullanılmazsa kapanır.';
    }).catch(function () {});
    goster();
  });
})();
