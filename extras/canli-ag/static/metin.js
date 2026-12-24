// Turns a note's Markdown into DOM nodes. Note text only ever reaches the page as text, never as HTML.
export const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
};

const INLINE = /!?\[\[([^[\]|#\n]*)(#[^[\]|\n]*)?(?:\|([^[\]\n]*))?\]\]|!?\[([^\]\n]{1,500})\]\((?:[^()\n]|\([^()\n]{0,500}\)){1,500}\)|\*\*([^*\n]+)\*\*|`([^`\n]+)`/g;
const LINES = /\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/; // the same line ends as Python, which counted the headings
const FENCE = /^ {0,3}(`{3,}(?=[^`]*$)|~{3,})/;

/** `find` gives the note that a link leads to, by the link exactly as it is written; the server has looked it up. */
function inline(parent, text, find, open) {
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    parent.append(text.slice(last, m.index));
    last = m.index + m[0].length;
    const [raw, name, heading, alias, label, bold, code] = m;
    if (bold) { inline(parent.appendChild(el('strong')), bold, find, open); continue; }
    if (code) { parent.append(el('code', '', code)); continue; }
    const target = find(raw.replace(/^!/, '')), words = label?.replaceAll('`', '') || alias || target?.title || name || heading?.slice(1) || raw;
    if (!target) { parent.append(words); continue; }
    const link = el('button', 'metin-bag', words);
    link.type = 'button';
    link.onclick = () => open(target);
    parent.append(link);
  }
  parent.append(text.slice(last));
}

function headingOf(line) {
  const start = line.match(/^ {0,3}#{1,6}(?=[ \t])/);
  if (!start) return '';
  const title = line.slice(start[0].length).trim();
  let end = title.length;
  while (title[end - 1] === '#') end--;
  return end > 0 && end < title.length && /\s/.test(title[end - 1]) ? title.slice(0, end).trim() : title; // "## Title ##"
}

export function renderNote(text, find, open) {
  const out = document.createDocumentFragment();
  let list = null, code = null, fence = '', table = null, paragraph = [];
  const add = (parent, value) => { inline(parent, value, find, open); return parent; };
  const flush = () => { if (paragraph.length) { out.append(add(el('p'), paragraph.join(' '))); paragraph = []; } };
  text.split(LINES).forEach((line, at) => {
    const mark = line.match(FENCE)?.[1];
    if (code) {
      if (mark && mark[0] === fence[0] && mark.length >= fence.length && !line.trim().slice(mark.length)) { out.append(el('pre', '', code.join('\n'))); code = null; } else code.push(line);
      return;
    }
    if (mark) { flush(); list = table = null; code = []; fence = mark; return; }
    if (/^\s*\|.*\|\s*$/.test(line)) {
      flush(); list = null;
      if (/^[\s|:-]+$/.test(line)) return;
      if (!table) { table = el('table'); const box = el('div', 'metin-tablo'); box.append(table); out.append(box); }
      const row = el('tr');
      // Inside a table "\|" is a plain bar; a link keeps it, because the server knows the link by that spelling.
      for (const cell of line.trim().slice(1, -1).split(/(?<!\\)\|/)) row.append(add(el('td'), cell.trim().replace(/(\[\[[^[\]\n]*\]\])|\\\|/g, (all, link) => link ?? '|')));
      table.append(row);
      return;
    }
    table = null;
    const heading = headingOf(line), item = line.match(/^\s*(?:[-*+]|(\d{1,9})[.)])\s+(.*)$/);
    if (heading) { flush(); list = null; const h = add(el('h3'), heading); h.tabIndex = -1; h.dataset.satir = at; out.append(h); }
    else if (item) {
      flush();
      const kind = item[1] ? 'OL' : 'UL';
      if (list?.tagName !== kind) { list = el(kind); if (item[1]) list.start = Number(item[1]); out.append(list); }
      list.append(add(el('li'), item[2]));
    } else if (!line.trim() || /^<!--.*-->$/.test(line.trim())) { flush(); list = null; }
    else if (list && /^\s/.test(line)) add(list.lastChild, ` ${line.trim()}`);
    else { list = null; paragraph.push(line.trim()); }
  });
  flush();
  if (code) out.append(el('pre', '', code.join('\n')));
  return out;
}
