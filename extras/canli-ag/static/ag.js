import { el, renderNote } from './metin.js';
import { createScene } from './sahne.js';

const $ = (id) => document.getElementById(id);
const WORD = { read: 'Okundu', write: 'Yazıldı', delete: 'Silindi' };
const fold = (text) => text.normalize('NFC').replace(/[İIı]/g, 'i').toLowerCase(); // Turkish and English spellings both match
const shortName = (name) => (name ? name.replace(/^[^\p{L}\p{N}]+/u, '').replace(/^\d{1,3}[-_ ]+(?=\p{L})/u, '') || name : 'Ana klasör');
const button = (text, onclick) => { const b = el('button', '', text); b.type = 'button'; b.onclick = onclick; return b; };
const byId = (list) => new Map(list.map((n) => [n.id, n]));
// Made once: a list of thousands of notes asks for a time in every row.
const CLOCK = new Intl.DateTimeFormat('tr-TR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const DAY = new Intl.DateTimeFormat('tr-TR', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
function when(at) {
  const date = new Date(at * 1000), today = new Date().toDateString() === date.toDateString();
  return (today ? CLOCK : DAY).format(date);
}

let graph = { vault: '', notes: [], links: [] };
let notes = new Map();
let links = [], history = [];
let folder = null, selected = null, query = '', tab = 'etkinlik', opener = null, replay = null;

let scene = null;
try { scene = createScene($('kutu'), $('sahne'), $('etiketler'), { onSelect: (id, heading) => select(id, heading), onFolder: (name) => setFolder(name === folder ? null : name), describe }); } catch {
  $('bos').hidden = false;
  $('bos').textContent = 'Bu tarayıcı üç boyutlu ağı çizemiyor. Tarayıcı ayarlarından donanım hızlandırmayı aç. Notlar aşağıdaki listede duruyor.';
  document.querySelector('.yakinlik').hidden = true;
}

/** What the small card beside a hovered planet or star says. */
function describe(note, name) {
  if (!note) {
    const own = [...notes.values()].filter((n) => n.folder === name);
    return [el('strong', '', shortName(name)), el('span', '', `${own.length} not`), el('span', '', `Son değişiklik ${when(Math.max(...own.map((n) => n.mtime)))}`)];
  }
  return [el('strong', '', note.title), el('span', '', shortName(note.folder)), el('span', '', `${note.links.length} bağlantı, ${note.headings.length} başlık, ${note.reads} okunma`), el('span', '', `Son değişiklik ${when(note.mtime)}`)];
}

// Data ----------------------------------------------------------------------
function build() {
  const back = holdFocus();
  notes = byId(graph.notes.map((n) => ({ ...n, links: [] })));
  links = graph.links.map(([p, q]) => [notes.get(p), notes.get(q)]).filter(([p, q]) => p && q);
  for (const [p, q] of links) { p.links.push(q); q.links.push(p); }
  if (folder !== null && ![...notes.values()].some((n) => n.folder === folder)) folder = null;
  if (selected && !notes.has(selected)) close();
  $('kasa').textContent = graph.vault;
  document.title = `${graph.vault}, canlı ağ`;
  if (scene) {
    scene.setData([...notes.values()], links, shortName);
    $('bos').hidden = notes.size > 0;
    $('bos').textContent = 'Kasada gösterilecek not yok. İlk notu yazınca burada belirir.';
  }
  $('oynat').disabled = !runnable().length;
  if (!replay) strip();
  collections(); refresh(); back();
}
const shown = () => history.filter((e) => notes.has(e.id) || (e.kind === 'delete' && e.title));
const matches = (n) => (folder === null || n.folder === folder) && (!query || [n.title, n.id, ...n.headings.map((h) => h.text)].some((t) => fold(t).includes(query)));

function refresh() {
  scene?.setFocus({ selected, folder, matches: query ? new Set([...notes.values()].filter(matches).map((n) => n.id)) : null });
  drawList(); summary();
}
/** Draws the list that is open; the other one is drawn when its tab is chosen. */
function drawList() { const back = holdFocus(); (tab === 'notlar' ? list : activity)(); back(); }
function summary() {
  if (replay) return;
  const last = shown().at(-1), counts = `${notes.size} not, ${links.length} bağlantı.`;
  $('ozet').textContent = last ? `${counts} Son ${({ read: 'okunan', write: 'yazılan', delete: 'silinen' })[last.kind]}: ${notes.get(last.id)?.title ?? last.title}, ${when(last.at)}` : counts;
}

function collections() {
  const counts = new Map([...new Set([...notes.values()].map((n) => n.folder))].sort((a, b) => shortName(a).localeCompare(shortName(b), 'tr')).map((name) => [name, 0]));
  for (const n of notes.values()) counts.set(n.folder, counts.get(n.folder) + 1);
  const rows = [[null, 'Tüm notlar', notes.size], ...[...counts].map(([name, count]) => [name, shortName(name), count])];
  $('koleksiyonlar').replaceChildren(...rows.map(([name, text, count]) => {
    const item = el('li'), b = button('', () => setFolder(name));
    b.setAttribute('aria-pressed', name === folder);
    if (name !== null && scene) { const dot = el('span', 'yildiz'); dot.style.background = scene.tint(name); b.append(dot); }
    b.append(el('span', 'ad', text), el('span', 'sayi', count));
    item.append(b);
    return item;
  }));
  $('koleksiyon').replaceChildren(...rows.map(([name, text, count]) => { const o = el('option', '', `${text} (${count})`); o.value = name ?? '*'; o.selected = name === folder; return o; }));
}
function setFolder(name) {
  const at = [...$('koleksiyonlar').querySelectorAll('button')].indexOf(document.activeElement);
  folder = name;
  if (selected) close();
  if (name !== null) show('notlar');
  collections(); refresh();
  if (at >= 0) $('koleksiyonlar').querySelectorAll('button')[at]?.focus();
}
$('koleksiyon').onchange = (e) => setFolder(e.target.value === '*' ? null : e.target.value);

// Tables ----------------------------------------------------------------------
function table(columns, rows, empty) {
  if (!rows.length) return el('p', 'bos', empty);
  const out = el('table'), head = el('tr'), body = el('tbody');
  for (const [text, cls] of columns) { const th = el('th', cls, text); th.scope = 'col'; head.append(th); }
  const top = el('thead'); top.append(head); body.append(...rows); out.append(top, body);
  return out;
}
function row(cells, id, current) {
  const tr = el('tr', current ? 'secili' : '');
  cells.forEach(([content, cls]) => { const td = el('td', cls); td.append(content); tr.append(td); });
  if (id) { tr.dataset.id = id; tr.onclick = () => select(id); }
  return tr;
}
const opening = (title, id) => { const b = button(title, (e) => { e.stopPropagation(); select(id); }); b.title = title; return b; };
function eventRow(event, fresh) {
  const note = notes.get(event.id), word = el('span', `olay ${event.kind}`), title = note?.title ?? event.title;
  word.append(el('i'), WORD[event.kind]);
  const tr = row([[when(event.at)], [word], [note ? opening(title, note.id) : title], [shortName(note?.folder ?? event.folder), 'kirp']], note?.id, note && note.id === selected);
  if (fresh) tr.classList.add('yeni');
  return tr;
}
const EVENTS = [['Saat', 's-saat'], ['İşlem', 's-islem'], ['Not'], ['Koleksiyon', 's-kol kirp']];
function activity() {
  const run = replay ? replay.run.slice(0, replay.done) : shown().filter((e) => folder === null || (notes.get(e.id)?.folder ?? e.folder) === folder);
  const fresh = replay ? run.at(-1) : null;
  $('etkinlik').replaceChildren(table(EVENTS, run.slice(-200).reverse().map((e) => eventRow(e, e === fresh || e.fresh)),
    folder === null ? 'Henüz etkinlik yok. Beyin bir notu sohbete verince ya da bir not değişince burada görünür.' : 'Bu koleksiyonda henüz etkinlik yok.'));
}
function list() {
  const rows = [...notes.values()].filter(matches).sort((p, q) => q.mtime - p.mtime).map((n) => {
    const name = document.createDocumentFragment(), heading = query && !fold(n.title).includes(query) ? n.headings.findIndex((h) => fold(h.text).includes(query)) : -1;
    name.append(opening(n.title, n.id));
    if (heading >= 0) name.append(el('small', '', `Başlık: ${n.headings[heading].text}`));
    return row([[name], [shortName(n.folder), 'kirp'], [when(n.mtime)], [String(n.reads), 'rakam kirp'], [String(n.links.length), 'rakam kirp']], n.id, n.id === selected);
  });
  $('notlar').replaceChildren(table([['Not'], ['Koleksiyon', 's-kol kirp'], ['Son değişiklik', 's-saat'], ['Okunma', 's-rakam rakam kirp'], ['Bağlantı', 's-rakam rakam kirp']], rows,
    query ? 'Eşleşen not yok. Daha kısa bir kelime dene.' : 'Gösterilecek not yok.'));
}
function show(name) {
  const other = tab !== name;
  tab = name;
  for (const id of ['etkinlik', 'notlar']) {
    $(id).hidden = id !== name;
    $(`sekme-${id}`).setAttribute('aria-selected', id === name);
    $(`sekme-${id}`).tabIndex = id === name ? 0 : -1;
  }
  if (other) drawList();
}
for (const id of ['etkinlik', 'notlar']) {
  $(`sekme-${id}`).onclick = () => show(id);
  $(`sekme-${id}`).onkeydown = (e) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    show(tab === 'notlar' ? 'etkinlik' : 'notlar'); $(`sekme-${tab}`).focus();
  };
}

// Search ------------------------------------------------------------------------
$('ara').oninput = (e) => { query = fold(e.target.value.trim()); if (query) { if (selected) close(false); show('notlar'); } refresh(); };
$('ara').onkeydown = (e) => {
  const first = $('notlar').querySelector('tbody button');
  if (!query || !first) return;
  if (e.key === 'Enter') first.click();
  if (e.key === 'ArrowDown') { e.preventDefault(); first.focus(); }
};
for (const id of ['etkinlik', 'notlar']) $(id).onkeydown = (e) => {
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key], all = [...$(id).querySelectorAll('tbody button')], at = all.indexOf(document.activeElement);
  if (!step || at < 0) return;
  e.preventDefault();
  (all[at + step] ?? (step < 0 ? $('ara') : all[at])).focus();
};

// Reading a note ------------------------------------------------------------------
const narrow = matchMedia('(max-width: 800px)');
/** On a small screen the note covers the page, so what lies under it cannot be reached. */
function cover() { for (const part of document.querySelectorAll('.atla, .ust, .bas, .dar, .ag, .alt')) part.inert = narrow.matches && selected !== null; }
narrow.onchange = cover;
/** Remembers the button that has the focus in a list about to be redrawn; the answer puts the focus back. */
function holdFocus() {
  const node = document.activeElement, box = node.closest('#etkinlik, #notlar, #koleksiyonlar, #okuma ul, #not-metni');
  if (!box || node === box) return () => {};
  const id = node.closest('tr')?.dataset.id, all = () => (id ? [...box.querySelectorAll('tr[data-id]')].filter((tr) => tr.dataset.id === id).map((tr) => tr.querySelector('button')) : [...box.querySelectorAll('button, h3')]);
  const fromEnd = all().length - all().indexOf(node); // new events come in at the top
  return () => { if (!node.isConnected) (all().at(-fromEnd) ?? (box.closest('#okuma') ? $('not-adi') : $(`sekme-${tab}`))).focus({ preventScroll: true }); };
}
let loaded = null, drawn = '', asked = 0, wanted; // a heading chosen before the text has arrived is opened when it does
function jump(index) {
  if (loaded !== selected) { wanted = index; return; }
  const target = $('not-metni').querySelector(`h3[data-satir="${notes.get(selected)?.headings[index]?.line}"]`);
  if (target) { target.scrollIntoView({ block: 'start' }); target.focus({ preventScroll: true }); }
}
async function select(id, heading, quiet) {
  const note = notes.get(id);
  if (!note) return;
  if (!selected) opener = document.activeElement === document.body ? null : { id: document.activeElement.closest('tr')?.dataset.id, node: document.activeElement };
  const back = quiet ? holdFocus() : null;
  selected = id;
  if (!quiet) { loaded = null; drawn = ''; wanted = heading; }
  cover();
  if (folder !== null && note.folder !== folder) { folder = null; collections(); }
  document.body.classList.add('okuyor');
  $('okuma').hidden = false;
  refresh();
  $('not-yeri').textContent = shortName(note.folder);
  $('not-adi').textContent = note.title;
  $('not-yolu').textContent = note.id;
  $('not-bilgi').replaceChildren(...[['Son değişiklik', when(note.mtime)], ['Okunma', note.reads], ['Kelime', note.words.toLocaleString('tr-TR')]].map(([k, v]) => { const d = el('div'); d.append(el('dt', '', k), el('dd', '', v)); return d; }));
  const item = (b) => { const li = el('li'); li.append(b); return li; };
  const linked = [...new Set(note.links)];
  $('not-bagli').replaceChildren(...linked.map((other) => { const b = button('', () => select(other.id)); b.append(el('span', '', other.title), el('span', '', shortName(other.folder))); return item(b); }));
  if (!linked.length) $('not-bagli').append(el('li', 'bilgi', 'Bu not başka bir nota bağlı değil.'));
  $('not-basliklar-kutu').hidden = !note.headings.length;
  $('not-basliklar').replaceChildren(...note.headings.map((h, i) => item(button(h.text, () => jump(i)))));
  back?.();
  if (!quiet) { $('okuma').scrollTop = 0; $('not-adi').focus({ preventScroll: true }); $('not-metni').replaceChildren(el('p', 'bilgi', 'Not açılıyor')); }
  const turn = ++asked; // a slow answer must not replace a newer one
  try {
    const { text, links: leads } = await getJson(`api/note?id=${encodeURIComponent(id)}`);
    if (selected !== id || turn !== asked) return;
    const known = byId(graph.notes), now = JSON.stringify([text, Object.entries(leads).map(([link, other]) => [link, known.get(other)?.title])]);
    if (now === drawn) return; // someone may be marking words in it
    const again = quiet ? holdFocus() : null, coded = (link) => link.replace(/`[^`\n]+`/g, (code) => ' '.repeat(code.length)); // the server reads links with the code blanked out
    $('not-metni').replaceChildren(renderNote(text, (link) => known.get(leads[link] ?? leads[coded(link)]), (note) => select(note.id)));
    drawn = now;
    again?.();
    if (!text.trim()) $('not-metni').append(el('p', 'bilgi', 'Bu notun metni boş.'));
    loaded = id;
    if (wanted !== undefined) jump(wanted);
    wanted = undefined;
  } catch { if (selected === id && turn === asked) $('not-metni').textContent = 'Not açılamadı. Dosya taşınmış ya da silinmiş olabilir.'; }
}
function close(refocus = true) {
  const here = document.activeElement === document.body || $('okuma').contains(document.activeElement); // typing elsewhere goes on
  selected = null;
  $('okuma').hidden = true;
  document.body.classList.remove('okuyor');
  cover(); refresh();
  if (refocus && here) {
    const row = opener?.id && [...document.querySelectorAll(`#${tab} tr[data-id]`)].find((tr) => tr.dataset.id === opener.id)?.querySelector('button');
    const back = row || (opener?.node.isConnected ? opener.node : null);
    (back ?? $(`sekme-${tab}`)).focus({ preventScroll: !back });
  }
  opener = null;
}
$('kapat').onclick = () => close();
addEventListener('keydown', (e) => {
  if (e.key === '/' && !/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName)) { e.preventDefault(); $('ara').focus(); }
  if (e.key !== 'Escape') return;
  if (selected) close();
  else if (query) { $('ara').value = ''; query = ''; refresh(); }
  else if (folder !== null) setFolder(null);
  else if (document.body.classList.contains('genis')) $('buyut').click();
  else scene?.home();
});
$('yakin').onclick = () => scene.zoom(0.8);
$('uzak').onclick = () => scene.zoom(1.25);
$('hepsi').onclick = () => { if (selected) close(); if (folder !== null) setFolder(null); scene.home(); };

function motionButton() {
  const text = scene.moving ? 'Hareketi durdur' : 'Hareketi başlat';
  $('hareket').setAttribute('aria-label', text); $('hareket').title = text;
  $('hareket-simge').setAttribute('d', scene.moving ? 'M5 3v10M11 3v10' : 'M5 3l8 5-8 5z');
}
$('hareket').onclick = () => { scene.setMotion(!scene.moving); motionButton(); };
if (scene) motionButton();

function toggle(button, on) { button.setAttribute('aria-pressed', on); return on; }
$('izle').onclick = () => { following = toggle($('izle'), !following); scene?.setFollow(following); };
$('buyut').onclick = () => { $('buyut').textContent = toggle($('buyut'), document.body.classList.toggle('genis')) ? 'Ağı küçült' : 'Ağı büyüt'; };

// Replay: the strip under the galaxy holds one mark for each of the last operations -------------
let following = false;
const runnable = () => history.filter((e) => notes.has(e.id) && e.kind !== 'delete').slice(-120);
function strip() {
  const run = replay?.run ?? runnable(), done = replay?.done ?? run.length;
  $('serit').hidden = !run.length;
  if ($('izler').children.length !== run.length || !replay) $('izler').replaceChildren(...run.map((e) => el('i', e.kind)));
  [...$('izler').children].forEach((mark, i) => mark.classList.toggle('oldu', i < done));
  const bar = $('serit-cubuk'), inset = `${50 / Math.max(1, run.length)}%`;
  bar.max = Math.max(1, run.length); bar.value = done; bar.style.left = inset; bar.style.width = `calc(100% - 2 * ${inset})`;
  const event = run[done - 1];
  if (event) bar.setAttribute('aria-valuetext', `${done} / ${run.length}, ${when(event.at)}, ${notes.get(event.id)?.title ?? ''} ${WORD[event.kind].toLocaleLowerCase('tr')}`);
  $('serit-yazi').textContent = replay ? `${done} / ${run.length} işlem` : `Son ${run.length} işlem`;
  $('serit-son').textContent = run.length ? (replay && event ? when(event.at) : `${when(run[0].at)} ile ${when(run.at(-1).at)} arası`) : '';
}
function begin() {
  const run = runnable();
  if (!run.length) return false;
  if (selected) close(false);
  replay = { run, done: 0, timer: 0 };
  show('etkinlik');
  $('oynat').textContent = 'Durdur';
  return true;
}
function stop() {
  clearTimeout(replay?.timer);
  replay = null;
  $('oynat').textContent = 'Geçmişi oynat';
  scene?.clearEvents();
  strip(); drawList(); summary();
}
function go(done) {
  replay.done = done;
  const event = replay.run[done - 1];
  $('ozet').textContent = `${when(event.at)}: ${notes.get(event.id)?.title ?? ''} ${event.kind === 'read' ? 'okundu' : 'yazıldı'}`;
  scene?.event(event.kind, event.id, true);
  strip(); drawList();
}
function step() {
  if (replay.done === replay.run.length) { stop(); return; }
  go(replay.done + 1);
  replay.timer = setTimeout(step, following ? 2400 : 900); // the camera needs time to arrive
}
$('oynat').onclick = () => { if (replay) stop(); else if (begin()) step(); };
$('serit-cubuk').oninput = (e) => {
  const at = Number(e.target.value);
  if (!replay && !begin()) return;
  clearTimeout(replay.timer);
  go(at);
};
$('serit-cubuk').onchange = () => { if (replay) { clearTimeout(replay.timer); replay.timer = setTimeout(step, 1500); } };

// Theme -------------------------------------------------------------------------------
function themeButton() { $('tema').textContent = document.documentElement.dataset.tema === 'acik' ? 'Koyu tema' : 'Açık tema'; }
$('tema').onclick = () => {
  const next = document.documentElement.dataset.tema === 'acik' ? 'koyu' : 'acik';
  document.documentElement.dataset.tema = next;
  try { localStorage.setItem('canli-ag-tema', next); } catch { /* the choice then lasts until the page closes */ }
  themeButton();
};
themeButton();

// Live data -----------------------------------------------------------------------------
async function getJson(path) { const answer = await fetch(path); if (!answer.ok) throw new Error(path); return answer.json(); }
function status(text, cls) { $('durum').textContent = text; $('durum').className = cls; }
async function load(own) {
  const [fresh, past] = await Promise.all([getJson('api/graph'), getJson('api/history')]);
  if (own !== stream) return; // the page was hidden meanwhile and has asked again
  graph = fresh;
  history = [...past, ...history.filter((e) => e.kind === 'delete')].sort((p, q) => p.at - q.at); // Beyin keeps no record of deletions, this page does
  update();
}
function update() { build(); if (selected) select(selected, undefined, true); }
/** Subscribe first, load second: what happens while the page is opening waits in line and is not lost. */
let stream = null;
function listen() {
  const own = stream = new EventSource('api/live');
  let work = Promise.resolve();
  stream.onopen = () => {
    work = work.then(async () => {
      try { await load(own); } catch {
        if (own !== stream) return;
        status('Kasaya ulaşılamıyor', 'koptu');
        $('ozet').textContent = 'Notlar yüklenemedi. Birkaç saniyede bir yeniden denenir.';
        own.close();
        setTimeout(() => { if (own === stream) listen(); }, 4000);
        return;
      }
      if (own.readyState === EventSource.OPEN) status('Canlı', 'canli');
    });
  };
  stream.onerror = () => status('Bağlantı koptu. Başlatma penceresini yeniden aç.', 'koptu');
  stream.onmessage = (message) => { work = work.then(() => receive(JSON.parse(message.data), own)).catch(() => {}); };
}
// A browser allows six connections to one address: a page nobody sees gives its own back and catches up later.
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { stream?.close(); stream = null; } else if (!stream) listen();
});
async function receive(all, own) {
  if (own !== stream) return;
  const before = byId(graph.notes), events = all.filter((event) => event.id); // the kind "change" only asks for a new graph
  for (const event of events) { const n = before.get(event.id); Object.assign(event, { title: n?.title, folder: n?.folder, fresh: true }); }
  const next = await getJson('api/graph');
  if (own !== stream) return; // the page was hidden meanwhile; the next load brings this too
  graph = next;
  // The history that came with the page can already hold an event that was waiting in line.
  const known = (event) => history.some((e) => e.fresh === undefined && e.kind === event.kind && e.id === event.id && Math.abs(e.at - event.at) < 1);
  history.push(...events.filter((event) => !known(event)));
  update();
  for (const event of events) { event.fresh = false; scene?.event(event.kind, event.id, false); }
}
if (!document.hidden) listen();
