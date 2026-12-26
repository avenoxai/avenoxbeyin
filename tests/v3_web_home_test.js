// Run via WebReviewNavigationTest; stdin is the real /app.js source.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.textContent = ''; this.className = ''; this.value = ''; this.handlers = {};
    this.classList = { add() {}, toggle() {} };
  }
  get firstChild() { return this.children[0]; }
  append(...children) { this.children.push(...children); }
  contains(node) { return this === node || this.children.some(child => child.contains(node)); }
  querySelectorAll(tag) { return this.children.flatMap(c => c.tag === tag ? [c] : c.querySelectorAll(tag)); }
  focus() { document.activeElement = this; }
  remove() {}
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  setAttribute() {}
  addEventListener(name, handler) { this.handlers[name] = handler; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  text() { return [this.textContent, ...this.children.map(child => child.text())].filter(Boolean).join(' | '); }
}

const day = offset => {
  const now = new Date();
  return new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate() + offset)).toISOString().slice(0, 10);
};
const task = (id, bitis, acik = true) => ({ id, baslik: id, durum: 'active', acik, bitis });
const nodes = new Map();
const get = id => {
  if (!nodes.has(id)) { nodes.set(id, new Element(id)); }
  return nodes.get(id);
};
const keys = [];
const window = {
  location: { hash: '' },
  addEventListener(name, handler) {
    if (name === 'keydown') { keys.push(handler); } else { this[name] = handler; }
  },
};
const press = key => keys.forEach(handler => handler({ key, target: document.activeElement, preventDefault() {} }));
const document = {
  querySelector: selector => ({ content: selector.includes('salt-okunur') ? '0' : '1' }),
  querySelectorAll: () => [],
  getElementById: get,
  createElement: tag => new Element(tag),
  createTextNode: text => Object.assign(new Element('#text'), { textContent: text }),
  addEventListener(name, handler) { this[name] = handler; },
};
const answers = {
  './api/durum': { kasa: 'sentetik' },
  './api/gorevler': {
    durumlar: ['active', 'done'], toplam: 8, eski: 0, kisaltildi: false, acik_sayilari: { toplam: 7, aktif: 7, engellenmis: 0 },
    gorevler: [task('tarihsiz', ''), task('yarin', day(1)), task('eski', day(-400)), task('bitmis', day(0), false),
      task('dun', day(-1) + 'T23:30:00Z'), task('bugun', day(0)), task('okunmaz', '03.04.2026'), task('olmayan', '2026-02-31')],
  },
  './api/makbuzlar': { gun: 14, toplam: 4, makbuzlar: ['bir', 'iki', 'üç', 'dört'].map(ozet => ({ ozet, zaman: '' })) },
  './api/kayit?id=olmayan': { baslik: 'olmayan', kaynak: 'tasks/olmayan.md', metin: 'Tam metin' },
};
const asked = [];
const waiting = {};
const fetch = url => {
  asked.push(url);
  const reply = json => ({ ok: true, status: 200, json: async () => json });
  if (url.startsWith('./api/ara')) { return new Promise(resolve => { waiting[url] = json => resolve(reply(json)); }); }
  return Promise.resolve(reply(answers[url]));
};
// Let a reply arrive between a keypress and the next search without racing a real clock.
const timers = new Set();
const tick = () => { for (const fn of [...timers]) { timers.delete(fn); fn(); } };
vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch,
  setTimeout(fn) { timers.add(fn); return fn; }, clearTimeout(fn) { timers.delete(fn); } });
const settle = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  document.DOMContentLoaded();
  await settle();
  // The slow doctor check belongs to the cockpit; the home page does not wait for it.
  assert.deepEqual(asked.sort(), ['./api/durum', './api/gorevler', './api/makbuzlar']);
  const rows = get('bugun-gorevler').children;
  assert.deepEqual(rows.map(row => row.children[0].children[0].textContent), ['bugun', 'dun', 'eski', 'yarin', 'tarihsiz']);
  assert.match(rows[0].text(), /Bugün/);
  assert.match(rows[1].text(), /\| 1 gün gecikti/);
  assert.match(rows[3].text(), /Yarın/);
  assert.match(get('bugun-gorev-notu').textContent, /7 açık görev/);
  assert.equal(get('bugun-makbuzlar').children.length, 3);

  // A date the page cannot read is shown as written: 03.04 is not guessed to be the 4th of March.
  answers['./api/gorevler'].gorevler = [task('okunmaz', '03.04.2026'), task('olmayan', '2026-02-31')];
  window.hashchange();
  await settle();
  assert.match(get('bugun-gorevler').text(), /okunmaz \| bitiş 03\.04\.2026.*olmayan \| bitiş 2026-02-31/);

  // A page left open overnight asks again when the tab comes back; on the same day it does not.
  asked.length = 0;
  document.visibilitychange();
  assert.deepEqual(asked, []);
  get('bugun-tarih').textContent = 'dün';
  document.visibilitychange();
  assert.notEqual(get('bugun-tarih').textContent, 'dün');
  await settle();
  assert.deepEqual(asked, ['./api/gorevler', './api/makbuzlar']);

  rows[1].children[0].handlers.click();
  await settle();
  assert.equal(get('kutu').open, true);
  assert.equal(get('kutu-metin').textContent, 'Tam metin');
  window.hashchange();
  assert.equal(get('kutu').open, false);

  // Typing searches by itself, and a slow answer to an earlier text does not replace the later one.
  const input = get('bugun-sorgu');
  const type = text => { input.value = text; input.handlers.input(); };
  const found = baslik => ({ sonuclar: [{ id: baslik, baslik, tur: 'note', kaynak: 'n.md', ozet: '<b>' }] });
  type('ka'); tick();
  type('kapak'); tick();
  assert.equal(get('bugun-isler').hidden, true);
  waiting['./api/ara?q=kapak'](found('yeni'));
  await settle();
  get('bugun-sonuclar').children[0].children[0].focus();
  type('kapakl'); tick();
  waiting['./api/ara?q=kapakl'](found('yeni'));
  await settle();
  assert.equal(document.activeElement, get('bugun-sorgu'));  // the focused row was replaced
  waiting['./api/ara?q=ka'](found('eski'));
  await settle();
  assert.match(get('bugun-sonuclar').text(), /^yeni \|.*<b>$/);
  press('ArrowDown');
  assert.equal(document.activeElement, get('bugun-sonuclar').children[0].children[0]);
  press('ArrowUp');
  assert.equal(document.activeElement, input);

  // Down followed by Enter must never open the last query's note while the new one is pending.
  type('iz');
  press('ArrowDown');
  assert.equal(document.activeElement, input);
  tick();
  type('izmir');
  waiting['./api/ara?q=iz'](found('İznik'));
  await settle();
  assert.equal(get('bugun-sonuclar').children.length, 0);
  press('Enter');
  waiting['./api/ara?q=izmir'](found('İzmir'));
  tick();
  await settle();
  assert.match(get('bugun-sonuclar').text(), /İzmir/);
  assert.equal(asked.filter(url => url === './api/ara?q=izmir').length, 1);

  // Eşitle must refresh the results currently on screen, even when the query has not changed.
  answers['./api/esitle'] = { durum: 'succeeded', dizinlenen: 1, cakisma: 0 };
  await get('esitle').handlers.click();
  assert.equal(get('bugun-sonuclar').children.length, 0);
  tick();
  waiting['./api/ara?q=izmir']({ sonuclar: [] });
  await settle();
  assert.match(get('bugun-sonuc-notu').textContent, /Sonuç yok/);
  type(''); tick();
  assert.equal(get('bugun-sonuclar').children.length, 0);
  assert.equal(get('bugun-isler').hidden, false);
})().catch(error => { console.error(error); process.exit(1); });
