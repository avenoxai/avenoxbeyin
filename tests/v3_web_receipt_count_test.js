// Run via WebReviewNavigationTest; stdin is the real /app.js source.
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor() {
    this.children = [];
    this.textContent = '';
    this.classList = { add() {}, toggle() {} };
  }
  get firstChild() { return this.children[0]; }
  append(...children) { this.children.push(...children); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  setAttribute() {}
  addEventListener() {}
}

const nodes = new Map();
const get = id => {
  if (!nodes.has(id)) { nodes.set(id, new Element()); }
  return nodes.get(id);
};
const window = { location: { hash: '#makbuzlar' }, addEventListener(name, handler) { this[name] = handler; } };
const document = {
  querySelector: () => ({ content: '1' }),
  querySelectorAll: () => [],
  getElementById: get,
  createElement: () => new Element(),
  createTextNode: text => Object.assign(new Element(), { textContent: text }),
  addEventListener(name, handler) { this[name] = handler; },
};
// /api/makbuzlar counts every receipt of the window and sends only the newest ones.
const answer = (toplam, sayi) => ({ gun: 14, toplam, makbuzlar: Array.from({ length: sayi }, () => ({ ozet: 'is' })) });
const answers = { './api/durum': { kasa: 'sentetik' }, './api/makbuzlar': answer(35, 30) };
const fetch = url => Promise.resolve({ ok: true, status: 200, json: async () => answers[url] });
vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, setTimeout });
document.DOMContentLoaded();

const settle = () => new Promise(resolve => setTimeout(resolve, 20));

(async () => {
  await settle();
  const note = get('makbuz-notu');
  assert.match(note.textContent, /^Son 14 gün, 35 receipt\. En yeni 30 tanesi gösteriliyor\. Özetler/);
  for (const [toplam, sayi] of [[30, 30], [0, 0]]) {
    answers['./api/makbuzlar'] = answer(toplam, sayi);
    window.hashchange();
    await settle();
    assert.ok(note.textContent.startsWith(`Son 14 gün, ${toplam} receipt. Özetler`), note.textContent);
  }
})().catch(error => { console.error(error); process.exit(1); });
