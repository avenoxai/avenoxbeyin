// Run via WebTaskBoardTest; stdin is the real /app.js source.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.textContent = '';
    this.value = '';
    this.className = '';
    this.hidden = false;
    this.disabled = false;
    this.selected = false;
    this.title = '';
    this.classList = { add() {}, toggle() {} };
  }
  get firstChild() { return this.children[0]; }
  get options() { return this.children; }
  append(...children) { this.children.push(...children); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  setAttribute() {}
  addEventListener(name, handler) { this[name] = handler; }
  all() { return [this, ...this.children.flatMap(child => (child.all ? child.all() : []))]; }
}

// What /api/gorevler sends for hand-written tasks: `durum` as the core reads it, `acik` from the core.
const gorevler = {
  durumlar: ['inbox', 'active', 'waiting', 'blocked', 'done', 'cancelled'],
  toplam: 8, kisaltildi: false, eski: 0,
  acik_sayilari: { toplam: 5, aktif: 1, engellenmis: 1 },
  gorevler: [
    { id: 'a', baslik: 'Aktif', durum: 'active', acik: true, proje: 'Atlas' },
    { id: 'b', baslik: 'Engelli', durum: 'blocked', acik: true },
    { id: 't', baslik: 'Yapilacak', durum: 'todo', acik: true },
    { id: 'n', baslik: 'Durumsuz', durum: '   ', acik: true },
    { id: 'u', baslik: 'Unicode boşluk', durum: '\u0085\u001c\u001d\u001e\u001f', acik: true },
    { id: 'p', baslik: 'Ödendi', durum: 'open', acik: false },
    { id: 'i', baslik: 'İptal', durum: null, acik: false },
    { id: 'd', baslik: 'Bitmis', durum: 'done', acik: false },
  ],
};
const nodes = new Map();
const get = id => {
  if (!nodes.has(id)) { nodes.set(id, new Element(id)); }
  return nodes.get(id);
};
const window = { location: { hash: '#gorevler' }, addEventListener(name, handler) { this[name] = handler; } };
const document = {
  querySelector: () => ({ content: '1' }),
  querySelectorAll: () => [],
  getElementById: get,
  createElement: tag => new Element(tag),
  createTextNode: text => Object.assign(new Element('#text'), { textContent: text }),
  addEventListener(name, handler) { this[name] = handler; },
  body: new Element('body'),
};
const answers = {
  './api/gorevler': gorevler, './api/durum': { kasa: 'sentetik' }, './api/doktor': { durum: 'observed_metadata' },
  './api/makbuzlar': { makbuzlar: [], gun: 7 },
};
const fetch = url => Promise.resolve(answers[url] ? { ok: true, status: 200, json: async () => answers[url] }
  : { ok: false, status: 401, json: async () => ({ mesaj: 'Oturum yok' }) });
vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, setTimeout });
document.DOMContentLoaded();

const settle = () => new Promise(resolve => setTimeout(resolve, 20));

(async () => {
  await settle();
  const columns = get('gorev-pano').children;
  const cards = column => column.all().filter(node => node.className === 'gorev').map(node => node.children[0].textContent);
  const titled = name => columns.find(column => column.children[0].children[0].textContent === name);
  // Every task the server sent is on the board; a word without a column of its own goes to "Diğer".
  assert.deepEqual(columns.flatMap(cards).sort(), ['Aktif', 'Bitmis', 'Durumsuz', 'Engelli', 'Unicode boşluk', 'Yapilacak', 'Ödendi', 'İptal']);
  assert.deepEqual(cards(titled('Diğer')), ['Yapilacak', 'Durumsuz', 'Unicode boşluk', 'Ödendi', 'İptal']);
  const [select, blank, unicodeBlank, paid, cancelled] = titled('Diğer').all().filter(node => node.tag === 'select');
  assert.equal(select.options[0].textContent, 'todo');
  assert.equal(select.options[0].disabled, true);
  assert.equal(select.options.length, gorevler.durumlar.length + 1);
  assert.equal(blank.options[0].textContent, 'durum yok');
  assert.equal(unicodeBlank.options[0].textContent, 'durum yok');
  for (const closed of [paid, cancelled]) {
    assert.equal(closed.options[0].textContent, 'Kapalı (görev metni)');
    assert.equal(closed.options[0].disabled, true);
    assert.equal(closed.options[0].selected, true);
    assert.equal(closed.options.length, gorevler.durumlar.length + 1);
  }
  // One column per known status, and the one extra column.
  assert.equal(columns.length, gorevler.durumlar.length + 1);

  window.location.hash = '#kokpit';
  window.hashchange();
  await settle();
  const open = get('kokpit-kartlar').children.find(card => card.children[0].textContent === 'Açık görev');
  assert.equal(open.children[1].textContent, '5');

  answers['./api/gorevler'] = {
    ...gorevler, toplam: 8, kisaltildi: true, gorevler: [gorevler.gorevler[0]],
    acik_sayilari: { toplam: 7, aktif: 3, engellenmis: 2 },
  };
  window.hashchange();
  await settle();
  const total = get('kokpit-kartlar').children.find(card => card.children[0].textContent === 'Açık görev');
  assert.deepEqual(total.children.slice(1).map(node => node.textContent), ['7', '3 aktif · 2 engellenmiş']);

  // The server was started again: the old tab keeps a task that is not saved yet, an empty form goes to the login page.
  const form = get('yeni-gorev');
  form.baslik = { value: 'Kira' };
  form.aciklama = { value: '' };
  let left = 0;
  window.location.replace = () => { left += 1; };
  delete answers['./api/gorevler'];
  for (const expected of [0, 1]) {
    window.location.hash = '#gorevler';
    window.hashchange();
    await settle();
    assert.equal(left, expected);
    if (!left) {
      // A draft keeps the tab open. Filtering must not bring back the previous session's tasks.
      const board = get('gorev-pano');
      assert.equal(board.firstChild.textContent, 'Oturum yok');
      get('proje-filtre').change();
      assert.equal(board.firstChild.textContent, 'Oturum yok');
      assert.equal(get('proje-filtre').options.length, 0);
      assert.equal(get('proje-onerileri').options.length, 0);
      assert.equal(form.baslik.value, 'Kira');
    }
    form.baslik.value = '';
  }
})().catch(error => { console.error(error); process.exit(1); });
