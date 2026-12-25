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
  text() { return [this.textContent, ...this.children.map(child => child.text())].filter(Boolean).join(' | '); }
}

const nodes = new Map();
const get = id => {
  if (!nodes.has(id)) { nodes.set(id, new Element()); }
  return nodes.get(id);
};
const window = { location: { hash: '#arama' }, addEventListener(name, handler) { this[name] = handler; } };
const document = {
  querySelector: () => ({ content: '1' }),
  querySelectorAll: () => [],
  getElementById: get,
  createElement: () => new Element(),
  createTextNode: text => Object.assign(new Element(), { textContent: text }),
  addEventListener(name, handler) { this[name] = handler; },
};
const answers = { '/api/durum': { kasa: 'sentetik' } };
const fetch = url => Promise.resolve({ ok: true, status: 200, json: async () => answers[url] });
vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, setTimeout });

const show = async (view, path, answer) => {
  answers[path] = answer;
  window.location.hash = '#' + view;
  window.hashchange();
  await new Promise(resolve => setTimeout(resolve, 20));
};

(async () => {
  document.DOMContentLoaded();
  // The inventory says how many files it leaves out, and nothing when it lists them all.
  const skills = { 'Skill’ler': [{ grup: 'Kasa', ad: 'rapor-yaz', yol: '/k/SKILL.md', bilgi: '10 bayt' }] };
  await show('envanter', '/api/envanter', { kategoriler: skills, gizlenen: 3 });
  assert.match(get('envanter-kategoriler').text(), /rapor-yaz.*\| 3 Markdown dosyası gösterilmiyor: /);
  await show('envanter', '/api/envanter', { kategoriler: skills, gizlenen: 0 });
  assert.match(get('envanter-kategoriler').text(), /rapor-yaz/);
  assert.doesNotMatch(get('envanter-kategoriler').text(), /gösterilmiyor/);

  // A receipt whose source was renamed or deleted hides its summary for that reason, not for a private source.
  const receipt = async gizlenen => {
    await show('makbuzlar', '/api/makbuzlar', { gun: 14, toplam: 1, makbuzlar: [{ ozet: 'YER TUTUCU', ozet_gizli: true, gizlenen }] });
    return get('makbuz-listesi').text();
  };
  const moved = await receipt({ private: 0, missing: 1 });
  assert.match(moved, /1 kaynak dosyası bulunamıyor \(taşınmış ya da silinmiş olabilir\) \| Özetin kaynağı bulunamıyor; gösterilmiyor\.$/);
  assert.doesNotMatch(moved, /gizli|YER TUTUCU/);
  const both = await receipt({ private: 1, missing: 2 });
  assert.match(both, /1 gizli kaynak gösterilmiyor \| 2 kaynak dosyası bulunamıyor .* \| Özet gizli bir kaynağa bağlı; gösterilmiyor\.$/);
  for (const gizlenen of [{ private: 1, missing: 0 }, {}]) {
    const text = await receipt(gizlenen);
    assert.match(text, /Özet gizli bir kaynağa bağlı; gösterilmiyor\.$/);
    assert.doesNotMatch(text, /bulunamıyor|YER TUTUCU/);
  }
})().catch(error => { console.error(error); process.exit(1); });
