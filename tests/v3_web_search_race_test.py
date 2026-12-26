"""Tests for out-of-order search and preview responses in beyin_v3_web_ui.py."""
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_web_ui as ui  # noqa: E402

NODE_SCRIPT = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(id) {
    this.id = id;
    this.children = [];
    this.textContent = '';
    this.value = '';
    this.events = new Map();
    this.classList = { add() {}, toggle() {} };
  }
  get firstChild() { return this.children[0]; }
  append(...items) {
    for (const item of items) {
      if (item === null || item === undefined || item === false) { continue; }
      this.children.push(item instanceof Element ? item : { textContent: String(item), children: [], text() { return this.textContent; } });
    }
  }
  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx >= 0) { this.children.splice(idx, 1); }
  }
  setAttribute() {}
  addEventListener(name, handler) {
    if (!this.events.has(name)) { this.events.set(name, []); }
    this.events.get(name).push(handler);
  }
  dispatch(name, event = {}) {
    for (const handler of this.events.get(name) || []) {
      handler(event);
    }
  }
  text() { return [this.textContent, ...this.children.map(c => (c.text ? c.text() : c.textContent))].join(' '); }
}

const nodes = new Map();
const get = id => {
  if (!nodes.has(id)) { nodes.set(id, new Element(id)); }
  return nodes.get(id);
};
const window = {
  location: { hash: '#arama', replace() {} },
  addEventListener(name, handler) { this[name] = handler; },
};
const document = {
  querySelector: () => ({ content: '1' }),
  querySelectorAll: selector => selector === '.gorunum' ? ['gorunum-arama', 'gorunum-makbuzlar'].map(get) : [],
  getElementById: get,
  createElement: tag => new Element(tag),
  createTextNode: text => {
    const n = new Element('#text');
    n.textContent = String(text);
    return n;
  },
  addEventListener(name, handler) { this[name] = handler; },
};
const pending = [];
const fetch = url => url === './api/durum'
  ? Promise.resolve({ ok: true, json: async () => ({ kasa: 'sentetik', bosta_kapanma_dk: 30 }) })
  : new Promise((resolve, reject) => pending.push({ url, resolve, reject }));

vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, setTimeout, clearTimeout });
document.DOMContentLoaded();

function next(prefix) {
  const idx = pending.findIndex(r => r.url.startsWith(prefix));
  assert.ok(idx >= 0, 'Expected request starting with ' + prefix);
  return pending.splice(idx, 1)[0];
}
function respond(req, data) {
  req.resolve({ ok: true, status: 200, json: async () => data });
}
const flush = () => new Promise(resolve => setImmediate(resolve));

async function main() {
  const form = get('arama-formu');
  const queryInput = get('arama-sorgu');
  const results = get('arama-sonuclari');
  const preview = get('onizleme');
  const previewTitle = get('onizleme-baslik');

  // 1) Overlapping searches must not concatenate/overwrite with stale results.
  queryInput.value = 'eski';
  form.dispatch('submit', { preventDefault() {} });
  const reqOld = next('./api/ara?q=eski');

  queryInput.value = 'yeni';
  form.dispatch('submit', { preventDefault() {} });
  const reqNew = next('./api/ara?q=yeni');

  respond(reqNew, { sonuclar: [
    { id: 'rec-new', baslik: 'Yeni Kayıt', kaynak: 'notes/new.md', tur: 'note', ozet: 'güncel' },
    { id: 'rec-other', baslik: 'Diğer Kayıt', kaynak: 'notes/other.md', tur: 'note', ozet: 'diğer' },
  ] });
  await flush();

  respond(reqOld, { sonuclar: [
    { id: 'rec-old', baslik: 'Eski Kayıt', kaynak: 'notes/old.md', tur: 'note', ozet: 'bayat' },
  ] });
  await flush();

  assert.equal(results.children.length, 2, 'Stale search response appended into current results');
  assert.match(results.text(), /Yeni Kayıt/);
  assert.doesNotMatch(results.text(), /Eski Kayıt/);

  // 2) Overlapping previews must keep the newest clicked record's title and text.
  results.children[0].dispatch('click');
  const prevOld = next('./api/kayit?id=rec-new');
  results.children[1].dispatch('click');
  const prevNew = next('./api/kayit?id=rec-other');

  respond(prevNew, { id: 'rec-other', baslik: 'Diğer Kayıt', kaynak: 'notes/other.md', metin: 'GÜNCEL METİN', kisaltildi: false });
  await flush();
  respond(prevOld, { id: 'rec-new', baslik: 'Yeni Kayıt', kaynak: 'notes/new.md', metin: 'BAYAT METİN', kisaltildi: false });
  await flush();

  assert.match(previewTitle.textContent, /Diğer Kayıt/);
  assert.equal(preview.textContent, 'GÜNCEL METİN');

  // Arama keeps its query when we visit another tab. The pending reply is still its only result.
  function navigate(hash) {
    window.location.hash = hash;
    window.hashchange();
    if (hash === '#makbuzlar') { respond(next('./api/makbuzlar'), { makbuzlar: [], toplam: 0, gun: 14 }); }
  }
  queryInput.value = 'izmir';
  form.dispatch('submit', { preventDefault() {} });
  const search = next('./api/ara?q=izmir');
  navigate('#makbuzlar');
  respond(search, { sonuclar: [{ id: 'izmir', baslik: 'İzmir', kaynak: 'İzmir.md' }] });
  await flush();
  navigate('#arama');
  assert.match(results.text(), /İzmir/);
  results.children[0].dispatch('click');
  const detail = next('./api/kayit?id=izmir');
  navigate('#makbuzlar');
  navigate('#arama');
  respond(detail, { baslik: 'İzmir', kaynak: 'İzmir.md', metin: 'Çeşme' });
  await flush();
  assert.equal(preview.textContent, 'Çeşme');
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
"""


@unittest.skipUnless(shutil.which('node'), 'node is required for web UI JS test')
class WebSearchRaceTest(unittest.TestCase):
    def test_search_and_preview_ignore_stale_responses(self):
        result = subprocess.run(
            ['node', '-e', NODE_SCRIPT],
            input=ui.APP_JS,
            text=True,
            capture_output=True,
            encoding='utf-8',
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
