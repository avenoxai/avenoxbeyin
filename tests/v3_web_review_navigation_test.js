// Run via WebReviewNavigationTest; stdin is the real /app.js source.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(id) {
    this.id = id; this.children = []; this.textContent = '';
    this.events = new Map(); this.classList = { add() {} };
  }
  get firstChild() { return this.children[0]; }
  append(...children) { this.children.push(...children.filter(c => c != null && c !== false)); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  setAttribute() {}
  addEventListener(name, handler) { this.events.set(name, handler); }
  text() { return [this.textContent, ...this.children.map(child => child.text())].join(' '); }
}

const nodes = new Map();
const get = id => nodes.get(id) ?? nodes.set(id, new Element(id)).get(id);
const window = { location: { hash: '#gozden-gecir' }, addEventListener(name, handler) { this[name] = handler; } };
const document = {
  querySelector: () => ({ content: '1' }),
  querySelectorAll: s => s === '.gorunum' ? ['gorunum-gozden-gecir', 'gorunum-arama'].map(get) : [],
  getElementById: get, createElement: tag => new Element(tag),
  addEventListener(name, handler) { this[name] = handler; },
};
const pending = [];
const fetch = url => url === './api/durum'
  ? Promise.resolve({ ok: true, json: async () => ({ kasa: 'sentetik' }) })
  : new Promise((resolve, reject) => pending.push({ url, resolve, reject }));
vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, setTimeout() {} });
document.DOMContentLoaded();

function navigate(hash) { window.location.hash = hash; window.hashchange(); }
function next(path) {
  const request = pending.shift();
  assert.equal(request && request.url, path);
  return request;
}
function respond(request, data) { request.resolve({ ok: true, json: async () => data }); }
const flush = () => new Promise(resolve => setImmediate(resolve));
const route = './api/gozden-gecir';
const inbox = get('gozden-inbox');
const preview = get('gozden-onizleme');

async function test() {
  const first = next(route);
  navigate('#arama');
  navigate('#gozden-gecir');
  respond(next(route), { inbox: { count: 8 }, bayat_konular: [
    { path: 'notes/current.md', title: 'Current', record_id: 'current' },
  ] });
  await flush();
  respond(first, { inbox: { count: 99 } });
  await flush();
  assert.equal(inbox.children.length, 1, 'late first response appended to the current panel');
  assert.match(inbox.text(), /Öğe sayısı: 8/);
  assert.doesNotMatch(inbox.text(), /99/);

  const topic = get('gozden-konular').children[0];
  const button = topic.children[1].children[0];
  button.events.get('click')();
  const oldPreview = next('./api/kayit?id=current');
  navigate('#arama');
  respond(oldPreview, { baslik: 'Late', kaynak: 'notes/current.md', metin: 'Late preview' });
  await flush();
  assert.equal(preview.textContent, 'Kayıt seçin…', 'preview completed after leaving the panel');

  // After opening a result, a different search must not keep that note beside an empty list.
  const search = query => {
    get('arama-sorgu').value = query;
    get('arama-formu').events.get('submit')({ preventDefault() {} });
    return next('./api/ara?q=' + query);
  };
  respond(search('fatura'), { sonuclar: [{ id: 'jan', baslik: 'Ocak', ozet: 'Fatura' }] });
  await flush();
  get('onizleme').scrollTop = 300;  // the note opened before was read to its end
  get('arama-sonuclari').children[0].events.get('click')();
  respond(next('./api/kayit?id=jan'), { baslik: 'Ocak', kaynak: 'ocak.md', metin: 'Ocak faturası' });
  await flush();
  assert.equal(get('onizleme').textContent, 'Ocak faturası');
  assert.equal(get('onizleme').scrollTop, 0, 'the next note opens at its start');
  respond(search('tatil'), { sonuclar: [] });
  await flush();
  assert.match(get('arama-sonuclari').text(), /Sonuç yok/);
  assert.equal(get('onizleme').textContent, '');
  assert.equal(get('onizleme-baslik').textContent, 'Önizleme');

  navigate('#gozden-gecir');
  const rejected = next(route);
  navigate('#arama');
  navigate('#gozden-gecir');
  respond(next(route), { inbox: { count: 9 } });
  await flush();
  rejected.reject(new Error('Obsolete error'));
  await flush();
  assert.equal(inbox.children.length, 1, 'stale failure appended to the current panel');
  assert.doesNotMatch(inbox.text(), /Obsolete error/);

  navigate('#arama');
  navigate('#gozden-gecir');
  const abandoned = next(route);
  navigate('#arama');
  respond(abandoned, { inbox: { count: 27 } });
  await flush();
  assert.equal(inbox.children.length, 0, 'panel rendered after navigating away');

  navigate('#gozden-gecir');
  next(route).reject(new Error('Current error'));
  await flush();
  assert.match(inbox.text(), /Current error/, 'current fetch errors must still be shown');

  // Undated tasks and topics are counted, and the first 20 are listed.
  navigate('#arama');
  navigate('#gozden-gecir');
  const rows = Array.from({ length: 21 }, (_, i) => ({ path: 'tasks/' + i + '.md', title: 'Row ' + i + '.', age_days: null }));
  respond(next(route), {
    gorevler: { open_count: 21, stale_count: 0, undated_count: 21, undated_tasks: rows }, tarihsiz_konular: rows.slice(0, 1),
  });
  await flush();
  const tasks = get('gozden-gorevler').text();
  assert.match(tasks, /Açık: 21 · Bayat: 0 · Tarihsiz: 21/);
  assert.match(tasks, /Row 19\./);
  assert.doesNotMatch(tasks, /Row 20\./);
  assert.match(tasks, /… ve 1 kayıt daha/);
  assert.match(get('gozden-tarihsiz-konular').text(), /Tarihsiz: 1 .*Row 0\./);

  // A task's review chip uses the same Turkish status word as the board.
  navigate('#arama');
  navigate('#gozden-gecir');
  respond(next(route), {
    gorevler: { open_count: 2, stale_count: 1, undated_count: 1,
      stale_tasks: [{ path: 'tasks/bayat.md', title: 'Bayat görev', status: 'active', age_days: 20 }],
      undated_tasks: [{ path: 'tasks/tarihsiz.md', title: 'Tarihsiz görev', status: 'inbox', age_days: null }] },
  });
  await flush();
  const chips = get('gozden-gorevler').text();
  assert.match(chips, /Aktif/);
  assert.match(chips, /Gelen/);
  assert.doesNotMatch(chips, /\bactive\b/);
  assert.doesNotMatch(chips, /\binbox\b/);

  // A view that is opened again while its first load is on the way shows its rows once.
  for (const [hash, path, boxId, fresh, stale, keepRe, dropRe] of [
    ['#envanter', './api/envanter', 'envanter-kategoriler',
      { kategoriler: { Hafıza: [{ grup: 'C', ad: 'Core.md', yol: '/c/Core.md', bilgi: 'yeni' }] }, gizlenen: 0 },
      { kategoriler: { Hafıza: [{ grup: 'C', ad: 'Eski.md', yol: '/c/Eski.md', bilgi: 'eski' }] }, gizlenen: 2 },
      /Core\.md/, /Eski\.md|gösterilmiyor/],
    ['#makbuzlar', './api/makbuzlar', 'makbuz-listesi',
      { gun: 14, toplam: 1, makbuzlar: [{ zaman: '', ozet: 'Güncel özet', kaynaklar: [] }] },
      { gun: 14, toplam: 1, makbuzlar: [{ zaman: '', ozet: 'Bayat özet', kaynaklar: [] }] },
      /Güncel özet/, /Bayat özet/],
    ['#hafiza', './api/hafiza', 'hafiza-listesi',
      { durum: 'ok', dizin: 'C', dosyalar: [{ ad: 'Threads.md', karakter: 100, sinir: 8000, durum: 'within_limit' }] },
      { durum: 'ok', dizin: 'C', dosyalar: [{ ad: 'Eski.md', karakter: 999, sinir: 8000, durum: 'planned' }] },
      /Threads\.md/, /Eski\.md/],
    ['#kullanim', './api/kullanim', 'kullanim-kurulum',
      { kurulu: false, hedef: '/guncel-panel' },
      { kurulu: false, hedef: '/bayat-panel' },
      /\/guncel-panel/, /\/bayat-panel/],
  ]) {
    navigate(hash);
    const oldReq = next(path);
    navigate('#arama');
    navigate(hash);
    const newReq = next(path);
    respond(oldReq, stale);
    await flush();
    respond(newReq, fresh);
    await flush();
    const box = get(boxId);
    assert.match(box.text(), keepRe, hash + ' lost fresh data');
    assert.doesNotMatch(box.text(), dropRe, hash + ' rendered stale data');
    assert.equal(box.children.length, hash === '#kullanim' ? 2 : 1, hash + ' duplicated children');
  }
}

test().catch(error => { console.error(error); process.exitCode = 1; });
