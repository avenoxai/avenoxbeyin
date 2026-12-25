"""Tests for async request ordering and stale project filter state in kullanim-paneli/static/panel.js."""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PANEL_JS = ROOT / 'extras' / 'kullanim-paneli' / 'static' / 'panel.js'

NODE_SCRIPT = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(tagOrId) {
    this.id = tagOrId;
    this.tagName = String(tagOrId).toUpperCase();
    this.children = [];
    this.textContent = '';
    this.value = '';
    this.checked = false;
    this.selected = false;
    this.hidden = false;
    this.style = {};
    this.attrs = {};
    this.events = new Map();
    this.classList = { add() {}, toggle() {} };
  }
  get firstChild() { return this.children[0]; }
  get options() { return this.children.filter(c => c.tagName === 'OPTION'); }
  append(...items) {
    for (const item of items) {
      if (item === null || item === undefined || item === false) { continue; }
      if (Array.isArray(item)) { this.append(...item); continue; }
      this.children.push(item instanceof Element ? item : { textContent: String(item), children: [], text() { return this.textContent; } });
    }
  }
  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx >= 0) { this.children.splice(idx, 1); }
  }
  remove() { this.removed = true; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  querySelectorAll() { return []; }
  addEventListener(name, handler) {
    if (!this.events.has(name)) { this.events.set(name, []); }
    this.events.get(name).push(handler);
  }
  dispatch(name, event = {}) {
    for (const handler of this.events.get(name) || []) {
      handler(event);
    }
  }
  text() {
    return [this.textContent, ...this.children.map(c => (c.text ? c.text() : c.textContent))].join(' ');
  }
  findAll(predicate, out = []) {
    if (predicate(this)) { out.push(this); }
    for (const c of this.children) {
      if (c instanceof Element) { c.findAll(predicate, out); }
    }
    return out;
  }
}

const nodes = new Map();
const get = id => {
  if (!nodes.has(id)) { nodes.set(id, new Element(id)); }
  return nodes.get(id);
};
const bodyChildren = [];
const storageData = new Map([
  ['kullanim-paneli', JSON.stringify({ gun: '30', proje: 'eski-proje' })],
]);
const localStorage = {
  getItem: key => storageData.get(key) || null,
  setItem: (key, val) => storageData.set(key, String(val)),
};
const window = {
  location: { hash: '#usage', replace() {} },
  innerWidth: 1200,
  innerHeight: 800,
  confirm: () => true,
  addEventListener(name, handler) { this[name] = handler; },
};
const document = {
  body: {
    append(node) { bodyChildren.push(node); },
  },
  querySelector: sel => sel === 'meta[name="panel-csrf"]' ? { content: 'csrf-1' } : null,
  querySelectorAll: sel => sel === '.gorunum' ? ['gorunum-usage', 'gorunum-usage-jev'].map(get) : [],
  getElementById: get,
  createElement: tag => new Element(tag),
  createElementNS: (_ns, tag) => new Element(tag),
  createTextNode: text => {
    const n = new Element('#text');
    n.textContent = String(text);
    return n;
  },
  addEventListener(name, handler) { this[name] = handler; },
};

const pending = [];
const fetch = url => {
  if (url === 'api/durum') {
    return Promise.resolve({ ok: true, json: async () => ({ kasa: 'demo', bosta_kapanma_dk: 30 }) });
  }
  return new Promise((resolve, reject) => pending.push({ url, resolve, reject }));
};

function take(prefix) {
  const idx = pending.findIndex(req => req.url.startsWith(prefix));
  assert.ok(idx >= 0, 'Expected pending request starting with ' + prefix + ', got: ' + pending.map(r => r.url).join(', '));
  return pending.splice(idx, 1)[0];
}
function respond(req, data) {
  req.resolve({ ok: true, status: 200, json: async () => data });
}
const flush = () => new Promise(resolve => setImmediate(resolve));

function usagePayload(freshTokens, projects, sessions = []) {
  return {
    son_okuma: '2026-12-25T10:00:00+03:00',
    ilk_gun: '2026-12-01',
    gun_sayisi: 1,
    projeler: projects,
    toplam: { taze: freshTokens, inp: freshTokens, out: 0, cc5: 0, cc1h: 0, cr: 0, toplam: freshTokens, istek: 1 },
    oturum_sayisi: sessions.length,
    acilis: { oturum: 0, ortalama_baglam: null, parcalar: [], seri: [] },
    ipuclari: [],
    gunluk: [{ day: '2026-12-25', inp: freshTokens, out: 0, cc5: 0, cc1h: 0, cr: 0, toplam: freshTokens, istek: 1 }],
    saatlik: [],
    model: [],
    proje: [],
    ajan: [],
    oturumlar: sessions,
    top_tur: [],
    top_ajan: [],
    araclar: [],
    hooklar: [],
    ambar: '/tmp/ambar.sqlite3',
    kaynak: '/tmp/projects',
  };
}

function jevPayload(callCount) {
  return {
    gun: 14,
    pencere_cagri: callCount,
    cagri: callCount,
    toplam_kayit: callCount,
    fiyat_var: false,
    fiyat: { dosya: 'jev-fiyat.json', input: null, output: null },
    output_kayitli: false,
    durum: { mod: 'on', kayitli_mod: 'on', saglayici: 'typesafe', ozellikler: [] },
    gunluk: [],
    saatlik: [],
    amaclar: [],
    amac_tablo: [],
    son_cagrilar: [],
    hata_kodlari: [],
    hata_sayisi: 0,
    degraded: 0,
    degraded_oran: 0,
    cache_hit: 0,
    cache_oran: 0,
    input_token: 0,
    output_token: 0,
    gecikme_medyan_ms: 10,
    gecikme_p95_ms: 20,
    dosya: '/tmp/jev-calls.jsonl',
  };
}

vm.runInNewContext(fs.readFileSync(0, 'utf8'), { Node: Element, window, document, fetch, localStorage, setTimeout, clearTimeout });
document.DOMContentLoaded();

async function main() {
  // 1) Stale project from localStorage must remain explicitly visible and selected (not disguised as "Tümü").
  const initialUsage = take('api/usage?');
  assert.match(initialUsage.url, /proje=eski-proje/);
  respond(initialUsage, usagePayload(111, ['aktif-proje']));
  await flush();

  const usageRoot = get('usage-icerik');
  const projectSelect = usageRoot.findAll(n => n.tagName === 'SELECT' && n.attrs['aria-label'] === 'Proje')[0];
  assert.ok(projectSelect, 'Project select must be rendered');
  const missingOption = projectSelect.options.find(o => o.attrs.value === 'eski-proje');
  assert.ok(missingOption, 'Stale project filter from localStorage must be shown as an explicit option');
  assert.equal(missingOption.selected, true, 'Stale project option must be selected so UI matches active filter');

  // 2) Out-of-order usage responses: older slow response must NOT overwrite newer response.
  const refreshBtn = usageRoot.findAll(n => n.tagName === 'BUTTON' && n.textContent === 'Yenile')[0];
  refreshBtn.dispatch('click');
  const staleUsage = take('api/usage?');
  refreshBtn.dispatch('click');
  const freshUsage = take('api/usage?');

  respond(freshUsage, usagePayload(222, ['aktif-proje'], [
    { session: 'sess-a', project: 'aktif-proje', son: '2026-12-25T10:00:00Z', tur: 1, inp: 1, out: 0, cc5: 0, cc1h: 0, cr: 0, toplam: 1 },
    { session: 'sess-b', project: 'aktif-proje', son: '2026-12-25T11:00:00Z', tur: 2, inp: 2, out: 0, cc5: 0, cc1h: 0, cr: 0, toplam: 2 },
  ]));
  await flush();
  respond(staleUsage, usagePayload(999, ['aktif-proje']));
  await flush();

  const usageText = usageRoot.text();
  assert.match(usageText, /222/, 'Newer usage response must remain visible');
  assert.doesNotMatch(usageText, /999/, 'Stale usage response must not overwrite newer usage response');

  // 3) Out-of-order session drawer responses: slow session A must NOT overwrite session B drawer.
  const rows = usageRoot.findAll(n => n.tagName === 'TR' && n.className === 'tik');
  assert.ok(rows.length >= 2, 'Expected two session rows');
  rows[0].dispatch('click');
  const reqA = take('api/oturum?id=');
  rows[1].dispatch('click');
  const reqB = take('api/oturum?id=');

  respond(reqB, { istekler: [], turlar: [{ prompt_idx: 77, ts: '2026-12-25T11:00:00Z', inp: 2, out: 0, cc5: 0, cc1h: 0, cr: 0, toplam: 2 }], ajanlar: [], araclar: [], acilis: null });
  await flush();
  respond(reqA, { istekler: [], turlar: [{ prompt_idx: 88, ts: '2026-12-25T10:00:00Z', inp: 1, out: 0, cc5: 0, cc1h: 0, cr: 0, toplam: 1 }], ajanlar: [], araclar: [], acilis: null });
  await flush();

  const drawer = bodyChildren[bodyChildren.length - 1];
  const drawerText = drawer.text();
  assert.match(drawerText, /77/, 'Newer session detail must remain in drawer');
  assert.doesNotMatch(drawerText, /88/, 'Stale session detail must not overwrite newer drawer');

  // 4) Out-of-order Jev responses: older slow response must NOT overwrite newer response.
  window.location.hash = '#usage-jev';
  window.hashchange();
  const staleJev = take('api/jev?');
  // Trigger a second Jev load via refresh button after initial load? Instead, emit a hashchange? Wait:
  // yuklendi['usage-jev'] is true, so respond stale first then verify or click Yenile after first render.
  respond(staleJev, jevPayload(10));
  await flush();
  const jevRoot = get('jev-icerik');
  const jevRefresh = jevRoot.findAll(n => n.tagName === 'BUTTON' && n.textContent === 'Yenile')[0];
  jevRefresh.dispatch('click');
  const oldJev = take('api/jev?');
  jevRefresh.dispatch('click');
  const newJev = take('api/jev?');

  respond(newJev, jevPayload(42));
  await flush();
  respond(oldJev, jevPayload(99));
  await flush();

  const jevText = jevRoot.text();
  assert.match(jevText, /42/, 'Newer Jev response must remain visible');
  assert.doesNotMatch(jevText, /99/, 'Stale Jev response must not overwrite newer Jev response');
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
"""


@unittest.skipUnless(shutil.which('node'), 'node is required for panel.js test')
class PanelAsyncStateTest(unittest.TestCase):
    def test_async_request_ordering_and_stale_project_filter(self):
        result = subprocess.run(
            ['node', '-e', NODE_SCRIPT],
            input=PANEL_JS.read_text(encoding='utf-8'),
            text=True,
            capture_output=True,
            encoding='utf-8',
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
