"""The page, script and style of the web view, and the script of the usage panel (extras/kullanim-paneli)."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_web_ui as ui  # noqa: E402

PANEL_JS = ROOT / 'extras/kullanim-paneli/static/panel.js'
needs_node = unittest.skipUnless(shutil.which('node'), 'Node.js is only needed for this browser-side test')

# A page of plain objects: the script under test arrives on stdin and its requests wait in `pending`.
DOM = r"""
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
const stored = new Map();
const localStorage = {
  getItem: key => stored.get(key) || null,
  setItem: (key, value) => stored.set(key, String(value)),
};
const window = { location: { hash: '', replace() {} }, addEventListener(name, handler) { this[name] = handler; } };
const document = {
  body: { append(node) { bodyChildren.push(node); } },
  querySelector: () => ({ content: '1' }),
  querySelectorAll: () => [],
  getElementById: get,
  createElement: tag => new Element(tag),
  createElementNS: (_ns, tag) => new Element(tag),
  createTextNode: text => Object.assign(new Element('#text'), { textContent: String(text) }),
  addEventListener(name, handler) { this[name] = handler; },
};

const pending = [];
const fetch = url => url.endsWith('api/durum')
  ? Promise.resolve({ ok: true, json: async () => ({ kasa: 'sentetik', bosta_kapanma_dk: 30 }) })
  : new Promise((resolve, reject) => pending.push({ url, resolve, reject }));
function take(prefix) {
  const idx = pending.findIndex(req => req.url.startsWith(prefix));
  assert.ok(idx >= 0, 'Expected request starting with ' + prefix + ', got: ' + pending.map(r => r.url).join(', '));
  return pending.splice(idx, 1)[0];
}
function respond(req, data) {
  req.resolve({ ok: true, status: 200, json: async () => data });
}
const flush = () => new Promise(resolve => setImmediate(resolve));

function open(hash, views) {
  window.location.hash = hash;
  document.querySelectorAll = selector => selector === '.gorunum' ? views.map(name => get('gorunum-' + name)) : [];
  const globals = { Node: Element, window, document, fetch, localStorage, setTimeout, clearTimeout };
  vm.runInNewContext(fs.readFileSync(0, 'utf8'), globals);
  document.DOMContentLoaded();
}
"""

SEARCH_RACE = r"""
async function main() {
  open('#arama', ['arama', 'makbuzlar']);
  const form = get('arama-formu');
  const queryInput = get('arama-sorgu');
  const results = get('arama-sonuclari');
  const preview = get('onizleme');
  const previewTitle = get('onizleme-baslik');

  // 1) Overlapping searches must not concatenate/overwrite with stale results.
  queryInput.value = 'eski';
  form.dispatch('submit', { preventDefault() {} });
  const reqOld = take('./api/ara?q=eski');

  queryInput.value = 'yeni';
  form.dispatch('submit', { preventDefault() {} });
  const reqNew = take('./api/ara?q=yeni');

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
  const prevOld = take('./api/kayit?id=rec-new');
  results.children[1].dispatch('click');
  const prevNew = take('./api/kayit?id=rec-other');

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
    if (hash === '#makbuzlar') { respond(take('./api/makbuzlar'), { makbuzlar: [], toplam: 0, gun: 14 }); }
  }
  queryInput.value = 'izmir';
  form.dispatch('submit', { preventDefault() {} });
  const search = take('./api/ara?q=izmir');
  navigate('#makbuzlar');
  respond(search, { sonuclar: [{ id: 'izmir', baslik: 'İzmir', kaynak: 'İzmir.md' }] });
  await flush();
  navigate('#arama');
  assert.match(results.text(), /İzmir/);
  results.children[0].dispatch('click');
  const detail = take('./api/kayit?id=izmir');
  navigate('#makbuzlar');
  navigate('#arama');
  respond(detail, { baslik: 'İzmir', kaynak: 'İzmir.md', metin: 'Çeşme' });
  await flush();
  assert.equal(preview.textContent, 'Çeşme');
}
"""

PANEL_RACE = r"""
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

async function main() {
  stored.set('kullanim-paneli', JSON.stringify({ gun: '30', proje: 'eski-proje' }));
  open('#usage', ['usage', 'usage-jev']);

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
  respond(take('api/jev?'), jevPayload(10));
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
"""

END = r"""
main().catch(err => {
  console.error(err);
  process.exit(1);
});
"""


class NodeTest(unittest.TestCase):
    def run_node(self, script, source=''):
        """The output of this script; `source` is its stdin. The limit is a hang guard: the first Node
        start on a busy Windows runner has taken longer than 15 seconds."""
        done = subprocess.run(['node', *script], input=source, encoding='utf-8', capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout


class WebAssetTest(NodeTest):
    def test_page_script_and_style_load_nothing_from_the_network(self):
        assets = ui.index_page('csrf', False) + ui.unlock_page(True) + ui.APP_JS + ui.APP_CSS
        self.assertNotRegex(assets, r'(?i)https?://|//[a-z0-9.-]+\.[a-z]{2,}/|@import|url\(')
        self.assertNotIn('innerHTML', ui.APP_JS)
        self.assertNotIn('insertAdjacentHTML', ui.APP_JS)
        self.assertNotRegex(ui.APP_JS, r'\beval\(|new Function|document\.write')
        for page in (ui.index_page('csrf', False), ui.unlock_page(False)):
            self.assertNotRegex(page, r'<script>|<style|\sstyle=|\son[a-z]+=')  # CSP has no unsafe-inline

    def test_csrf_value_is_escaped_into_the_page(self):
        self.assertIn('content="a&quot;b"', ui.index_page('a"b', False))

    def test_every_status_of_doctor_and_sync_has_a_label(self):
        doctor = re.search(r'const DOKTOR = \{(.*?)\};', ui.APP_JS, re.S).group(1)
        self.assertEqual(sorted(re.findall(r'(\w+): \[', doctor)),
                         ['needs_attention', 'never_seen', 'observed_metadata', 'pending'])
        self.assertIn("observed_metadata: ['Sağlıklı', 'iyi']", doctor)
        sync = re.search(r'const ESITLEME = \{(.*?)\};', ui.APP_JS, re.S).group(1)
        self.assertEqual(sorted(re.findall(r'(\w+): ', sync)), ['conflict', 'degraded', 'succeeded'])

    def test_style_hides_what_is_hidden_and_never_the_vault_name_or_write_mode(self):
        # The new-task form is hidden in read-only mode, and `form.form` sets its own display.
        self.assertIn("$('yeni-gorev').hidden = SALT_OKUNUR;", ui.APP_JS)
        self.assertIn('[hidden] { display: none !important; }', ui.APP_CSS)
        # With two vaults side by side, these are the only labels identifying each window.
        for selectors in re.findall(r'([^{}]+)\{[^{}]*\bdisplay:\s*none\b', ui.APP_CSS):
            self.assertNotRegex(selectors, r'#kasa-adi\b|#mod-rozeti\b|\.yan\b[^,]*\.(?:marka|rozet)\b')

    def test_page_opens_on_the_home_view_only(self):
        page = ui.index_page('x', False)
        sections = re.findall(r'<section id="gorunum-([a-z-]+)" class="[^"]+"( hidden)?>', page)
        self.assertEqual([name for name, hidden in sections if not hidden], ['bugun'])
        self.assertEqual(sorted(name for name, _ in sections), sorted(re.findall(r'data-gorunum="([a-z-]+)"', page)))

    @needs_node
    def test_receipt_row_does_not_call_a_missing_source_private(self):
        row = re.search(r'  function makbuzSatiri.*?\n  }\n', ui.APP_JS, re.S).group(0)
        script = ("""
            const zaman = v => v;
            const el = (tag, props, ...kids) => ({ text: (props || {}).text || '', kids: kids.filter(Boolean),
              append(k) { this.kids.push(k); } });
            const all = n => [n.text, ...n.kids.flatMap(all)].filter(Boolean);
        """ + row + """
            const cases = [{ missing: 1, private: 0 }, { private: 2, missing: 0 }, { private: 1, missing: 1 }, {}];
            console.log(JSON.stringify(cases.map(g => all(makbuzSatiri({ ozet_gizli: true, kaynaklar: [], gizlenen: g })))));
        """)
        private = 'Özet gizli bir kaynağa bağlı; gösterilmiyor.'
        self.assertEqual(json.loads(self.run_node(['-'], script)), [
            ['1 kaynak dosyası bulunamıyor', 'Özet artık bulunamayan bir kaynağa bağlı; gösterilmiyor.'],
            ['2 gizli kaynak gösterilmiyor', private],
            ['1 gizli kaynak gösterilmiyor', '1 kaynak dosyası bulunamıyor', private],
            [private],
        ])

    @needs_node
    def test_a_date_without_a_time_is_shown_as_that_day(self):
        function = re.search(r'  function zaman\(value\).*?\n  }\n', ui.APP_JS, re.S).group(0)
        values = ['2026-12-24', '2026-12-24T12:30:00+00:00', 'bir ara', '']
        for zone, clock in (('Europe/Istanbul', '15:30'), ('America/New_York', '07:30')):
            with self.subTest(zone=zone):
                # Set inside the script: Windows shells do not all pass TZ through to Node.
                script = (f'process.env.TZ = {zone!r};\n' + function
                          + f'console.log(JSON.stringify({json.dumps(values)}.map(zaman)));')
                self.assertEqual(json.loads(self.run_node(['-'], script)),
                                 ['24 Ara 2026', f'24 Ara 2026 {clock}', 'bir ara', ''])


@needs_node
class WebReviewNavigationTest(NodeTest):
    def test_page_scripts(self):
        # Each file says in its messages what the page should have done.
        for name in ('review_navigation', 'home', 'receipt_count', 'task_board', 'withheld'):
            with self.subTest(script=name):
                self.run_node([str(Path(__file__).with_name(f'v3_web_{name}_test.js'))], ui.APP_JS)

    def test_search_and_preview_ignore_stale_responses(self):
        self.run_node(['-e', DOM + SEARCH_RACE + END], ui.APP_JS)

    def test_panel_ignores_stale_responses_and_shows_a_stored_project_filter(self):
        self.run_node(['-e', DOM + PANEL_RACE + END], PANEL_JS.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
