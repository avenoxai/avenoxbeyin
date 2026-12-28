"""Tests for out-of-order search and preview responses in beyin_v3_web_ui.py."""
import shutil
import subprocess
import unittest

from v3_web_test import ui

NODE_SCRIPT = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor() {
    this.children = [];
    this.value = this.textContent = '';
    this.events = {};
    this.classList = { add() {}, toggle() {} };
  }
  get firstChild() { return this.children[0]; }
  append(...items) { this.children.push(...items.filter(Boolean)); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  setAttribute() {}
  addEventListener(name, handler) { (this.events[name] ??= []).push(handler); }
  dispatch(name) { for (const f of this.events[name]) f({ preventDefault() {} }); }
  text() { return [this.textContent, ...this.children.map(c => c.text ? c.text() : c)].join(' '); }
}
const nodes = {};
const get = id => nodes[id] ??= Object.assign(new Element(), { id });
function listen(name, handler) { this[name] = handler; }
const window = { location: { hash: '#arama', replace() {} }, addEventListener: listen };
const document = {
  querySelector: () => ({ content: '1' }),
  querySelectorAll: s => s === '.gorunum' ? ['gorunum-arama', 'gorunum-makbuzlar'].map(get) : [],
  getElementById: get, createElement: () => new Element(), addEventListener: listen,
  createTextNode: text => Object.assign(new Element(), { textContent: String(text) }),
};
const pending = new Map();
const fetch = url => url === './api/durum'
  ? Promise.resolve({ ok: true, json: async () => ({ kasa: 'sentetik', bosta_kapanma_dk: 30 }) })
  : new Promise(resolve => pending.set(url, resolve));
vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, setTimeout, clearTimeout });
document.DOMContentLoaded();

function next(prefix) {
  const url = [...pending.keys()].find(key => key.startsWith('./api/' + prefix));
  assert.ok(url, prefix);
  const resolve = pending.get(url);
  pending.delete(url);
  return async data => {
    resolve({ ok: true, status: 200, json: async () => data });
    await new Promise(done => setImmediate(done));
  };
}
function search(query) {
  get('arama-sorgu').value = query;
  get('arama-formu').dispatch('submit');
  return next('ara?q=' + query);
}
async function main() {
  const results = get('arama-sonuclari');
  const note = (id, baslik) => ({ id, baslik, kaynak: 'notes/' + id + '.md', tur: 'note', ozet: baslik });
  const a = note('a', 'Yeni Kayıt'), b = note('b', 'Diğer Kayıt');
  const old = search('eski'), recent = search('yeni');
  await recent({ sonuclar: [a, b] });
  await old({ sonuclar: [note('c', 'Eski Kayıt')] });
  assert.equal(results.children.length, 2);
  assert.match(results.text(), /Yeni Kayıt/);
  assert.doesNotMatch(results.text(), /Eski Kayıt/);

  results.children[0].dispatch('click');
  results.children[1].dispatch('click');
  await next('kayit?id=b')({ ...b, metin: 'GÜNCEL METİN' });
  await next('kayit?id=a')({ ...a, metin: 'BAYAT METİN' });
  assert.match(get('onizleme-baslik').textContent, /Diğer Kayıt/);
  assert.equal(get('onizleme').textContent, 'GÜNCEL METİN');

  // Arama keeps its query when we visit another tab. The pending reply is still its only result.
  async function navigate(hash) {
    window.location.hash = hash;
    window.hashchange();
    if (hash === '#makbuzlar') await next('makbuzlar')({ makbuzlar: [], toplam: 0, gun: 14 });
  }
  const izmir = search('izmir');
  await navigate('#makbuzlar');
  await izmir({ sonuclar: [note('izmir', 'İzmir')] });
  await navigate('#arama');
  assert.match(results.text(), /İzmir/);
  results.children[0].dispatch('click');
  const detail = next('kayit?id=izmir');
  await navigate('#makbuzlar');
  await navigate('#arama');
  await detail({ baslik: 'İzmir', kaynak: 'İzmir.md', metin: 'Çeşme' });
  assert.equal(get('onizleme').textContent, 'Çeşme');
}
main().catch(err => { console.error(err); process.exit(1); });
"""


@unittest.skipUnless(shutil.which('node'), 'node is required for web UI JS test')
class WebSearchRaceTest(unittest.TestCase):
    def test_search_and_preview_ignore_stale_responses(self):
        result = subprocess.run(['node', '-e', NODE_SCRIPT], input=ui.APP_JS, encoding='utf-8',
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
