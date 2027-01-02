"""Run the panel script with real summary shapes and choose the order its requests finish."""
import json
import shutil
import subprocess
import unittest

from v3_kullanim_paneli_helpers import NOW, PACK, PanelCase, jev, reply, transcript, usage

NODE_SCRIPT = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const data = JSON.parse(fs.readFileSync(0, 'utf8'));

class Element extends EventTarget {
  constructor(tag, text = '') {
    super();
    this.tag = tag;
    this.textContent = text;
    this.children = [];
    this.attrs = {};
    this.style = {};
  }
  get firstChild() { return this.children[0]; }
  append(...items) { this.children.push(...items); }
  removeChild(child) { this.children.splice(this.children.indexOf(child), 1); }
  remove() { this.removed = true; }
  setAttribute(key, value) { this.attrs[key] = value; }
  querySelectorAll() { return []; }
  click() { this.dispatchEvent(new Event('click')); }
  all() { return [this, ...this.children.flatMap(c => c.all())]; }
}

const roots = new Map();
function get(id) {
  if (!roots.has(id)) roots.set(id, new Element(id));
  return roots.get(id);
}

const window = {location: {hash: '#usage'}, addEventListener(name, handler) { this[name] = handler; }};
const document = {
  body: new Element('body'),
  querySelector: sel => sel === 'meta[name="panel-csrf"]' ? { content: 'test' } : null,
  querySelectorAll: () => [],
  getElementById: get,
  createElement: tag => new Element(tag),
  createElementNS: (_, tag) => new Element(tag),
  createTextNode: text => new Element('#text', String(text)),
  addEventListener(name, handler) { this[name] = handler; },
};
const localStorage = {
  getItem: key => key === 'kullanim-paneli' ? JSON.stringify({proje: 'eski-proje'}) : null,
  setItem() {},
};

const pending = [];
function fetch(url) {
  if (url === 'api/durum') return Promise.resolve({ok: true, json: async () => ({kasa: 'demo'})});
  return new Promise(resolve => pending.push({url, resolve}));
}
function take(prefix) {
  const req = pending.shift();
  assert.ok(req && req.url.startsWith(prefix), 'Expected ' + prefix);
  return req;
}
async function respond(req, payload) {
  req.resolve({ok: true, status: 200, json: async () => payload});
  await new Promise(resolve => setImmediate(resolve));
}

function refresh(root, prefix) {
  const button = root.all().find(n => n.tag === 'button' && n.textContent === 'Yenile');
  button.click();
  return take(prefix);
}

// Complete the newer request first. Its result must still be visible after the older one finishes.
async function race(root, first, second, makePayload, fresh, stale) {
  await respond(second, makePayload(fresh));
  await respond(first, makePayload(stale));
  const texts = root.all().map(n => String(n.textContent));
  assert.ok(texts.includes(String(fresh)), 'New result missing');
  assert.ok(!texts.includes(String(stale)), 'Stale result visible');
}

vm.runInNewContext(data.script, {Node: Element, window, document, fetch, localStorage, setTimeout, clearTimeout});
async function main() {
  document.DOMContentLoaded();
  const usage = get('usage-icerik');
  const initial = take('api/usage?');
  assert.match(initial.url, /proje=eski-proje/);
  await respond(initial, data.usage);
  const select = usage.all().find(n => n.tag === 'select' && n.attrs['aria-label'] === 'Proje');
  const missing = select.children.find(n => n.tag === 'option' && n.attrs.value === 'eski-proje');
  assert.equal(missing.selected, true);

  const totals = taze => ({...data.usage, toplam: {...data.usage.toplam, taze}});
  await race(usage, refresh(usage, 'api/usage?'), refresh(usage, 'api/usage?'), totals, 222, 999);

  // A year of days must fit the drawing: what lies past the viewBox, the newest days first, is not shown.
  // A date such as 12-04 is 33 units wide; the month that opens first must not write one over the next.
  for (const count of [30, 365]) {
    const gunluk = Array.from({length: count}, (_, i) => ({...data.usage.gunluk[0], day: 'gun-' + i}));
    await respond(refresh(usage, 'api/usage?'), {...data.usage, gunluk});
    const chart = usage.all().find(n => n.attrs['aria-label'] === 'Günlük token');
    const days = chart.children.filter(n => n.attrs.class === 'alan');
    const width = Number(chart.attrs.viewBox.split(' ')[2]);
    assert.equal(days.length, count);
    assert.ok(days.every(n => Number(n.attrs.x) + Number(n.attrs.width) <= width), 'The last days lie outside the chart');
    const dates = chart.children.filter(n => n.attrs['text-anchor']).map(n => Number(n.attrs.x));
    assert.ok(dates.slice(1).every((x, i) => x - dates[i] > 34), 'The dates run into each other');
  }

  const rows = usage.all().filter(n => n.tag === 'tr' && n.className === 'tik');
  assert.ok(rows.length >= 2);
  rows[0].click();
  const first = take('api/oturum?id=');
  rows[1].click();
  const second = take('api/oturum?id=');
  assert.notEqual(first.url, second.url);
  const drawer = document.body.children.at(-1);
  const detail = prompt_idx => ({...data.detail, turlar: [{...data.detail.turlar[0], prompt_idx}]});
  await race(drawer, first, second, detail, 77, 88);

  // The server orders by total; the list shows fresh tokens, so the busiest project may be its last row.
  const proje = Array.from({length: 14}, (_, i) => ({...data.usage.proje[0], project: 'proje-' + i, out: 1000 * i, toplam: 1e6 - i}));
  await respond(refresh(usage, 'api/usage?'), {...data.usage, proje});
  const section = usage.all().find(n => n.className === 'bolum' && n.children[0].children[0].textContent === 'Proje');
  const names = section.all().filter(n => n.className === 'ad').map(n => n.textContent);
  assert.deepEqual([names.length, names[0], names[11]], [12, 'proje-13', 'proje-2']);

  window.location.hash = '#usage-jev';
  window.hashchange();
  const jev = get('jev-icerik');
  await respond(take('api/jev?'), data.jev);
  const calls = cagri => ({...data.jev, cagri});
  await race(jev, refresh(jev, 'api/jev?'), refresh(jev, 'api/jev?'), calls, 42, 99);
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
"""


@unittest.skipUnless(shutil.which('node'), 'node is required for panel.js test')
class PanelAsyncStateTest(PanelCase):
    def test_async_request_ordering_and_stale_project_filter(self):
        for name in ('a', 'b'):
            transcript(self.projects / 'aktif-proje' / f'{name}.jsonl', reply(name))
        self.ingest()
        transcript(self.state / 'jev-calls.jsonl', {'at': NOW, 'purpose': 'review'})
        data = {
            'script': (PACK / 'static/panel.js').read_text(encoding='utf-8'),
            'usage': self.summary(),
            'detail': usage.session_detail(self.state, 'a'),
            'jev': jev.summary(self.state, now=NOW),
        }
        result = subprocess.run(['node', '-e', NODE_SCRIPT], input=json.dumps(data),
                                capture_output=True, encoding='utf-8', timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
