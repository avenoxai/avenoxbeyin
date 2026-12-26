"""Local, conservative evidence revalidation for the daily research queue."""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from corpus import physical_lines
from delivery import (_ruya3_changed, _ruya3_conflict, _ruya3_guard, _ruya3_headings, _ruya3_inventory,
                      _ruya3_policy, _ruya3_read, _ruya3_text)


def _fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def _sections(lines):
    """Blank lines and a frontmatter modification date do not change a section."""
    headings, title, section = [], (), []
    marks = {number + 1: depth for number, depth, _ in _ruya3_headings(lines)}
    header = bool(lines and lines[0].strip() == "---")
    for number, raw in enumerate(lines, 1):
        text = raw.strip()
        if not text:
            continue
        if header and number > 1:
            if text == "---":
                header = False
            elif re.fullmatch(r"modified:\s*\d{4}-\d\d-\d\d", text):
                continue
        if number in marks:
            if section:
                yield title, section
            depth = marks[number]
            while headings and headings[-1][0] >= depth:
                headings.pop()
            headings.append((depth, text))
            title = tuple(headings)
            section = []
        section.append((number, text))
    if section:
        yield title, section


def anchors(lines):
    # Include the enclosing section, not just a matching sentence. A new qualification,
    # moved heading, duplicate section or removed exception must not silently pass.
    by_line, by_anchor = {}, defaultdict(list)
    for heading, section in _sections(lines):
        key = _fingerprint([heading, [line for _, line in section]])
        for i, (number, _) in enumerate(section):
            value = _fingerprint([key, i])
            by_line[number] = value
            by_anchor[value].append(number)
    return by_line, by_anchor


def anchor(lines, start, end):
    # Match the nonblank evidence used by span and sent. A chunk may start
    # or end with a paragraph separator that _sections deliberately omits.
    if not 1 <= start <= end <= len(lines):
        return None
    while start <= end and not lines[start - 1].strip():
        start += 1
    while start <= end and not lines[end - 1].strip():
        end -= 1
    if start > end:
        return None
    index, reverse = anchors(lines)
    return [index.get(start), index.get(end)] if all(
        len(reverse.get(index.get(n), ())) == 1 for n in (start,end)) else None


def _only_reference(parts):
    # A bare navigation link is not a new decision. Never strip a heading,
    # qualifier, alias, negation, rule or neighboring instruction to make it match.
    return len(parts) == 1 and not parts[0][0] and not parts[0][2] and bool(
        re.fullmatch(r"(?:[-*] )?\[\[[^\[\]|#\n]+\]\]", parts[0][1]))


def _safe_delta(c, vault, item, snapshot, inventory, old, files):
    roots = {str(Path(ref['path']).parent) for ref in item['refs']}
    for path in old.keys() | inventory.keys():
        if old.get(path) == inventory.get(path):
            continue
        sibling = str(Path(path).parent) in roots
        if sibling and Path(path).name.casefold() in ('kurallar.md','rules.md'):
            return False
        if path not in inventory:
            # Deletion of unrelated notes is assessed by the existing guard.
            continue
        if path not in files:
            files[path] = _ruya3_read(vault,path)
        parts = _ruya3_changed(c,snapshot,path,_ruya3_text(path,files[path]))
        if not parts:
            continue
        if path not in old and _only_reference(parts):
            continue
        if _ruya3_conflict(item,path,parts,sibling):
            return False
    return True


def _rebind(item, vault, docs, files):
    for ref in item['refs']:
        path = ref['path']
        if path not in files:
            files[path] = _ruya3_read(vault,path)
        raw = files[path]
        actual = sha256(raw).hexdigest()
        if docs or ref.get('record'):
            sha,record,sig,reason = docs[path]
            if reason or actual != sha or not record or record != ref.get('record'):
                return False
            if actual == ref['source_hash'] and ref.get('signature') != sig:
                return False
            ref['signature'] = sig
        if actual == ref['source_hash']:
            continue
        if not ref.get('anchors'):
            return False
        lines = physical_lines(raw)
        _, reverse = anchors(lines)
        first,last = (reverse[key] for key in ref['anchors'])
        if len(first) != 1 or len(last) != 1 or first[0] > last[0]:
            return False
        if _fingerprint([s.strip() for s in lines[first[0]-1:last[0]] if s.strip()]) != ref['span']:
            return False
        ref.update(start=first[0], end=last[0], source_hash=actual)
    return True


def review_pending(c,vault,state,docs,snapshot,rows,inventory,log):
    """No model calls. Only refresh evidence. The hook still checks it again at use."""
    check = _ruya3_guard(c,vault,state)
    policy = _ruya3_policy(vault)
    files, baseline, updates = {}, {}, []
    blocked = 0
    for key,raw,snap in rows:
        item = json.loads(raw)
        try:
            if check(item,snap):
                continue
            if snap not in baseline:
                baseline[snap] = json.loads(c.execute(
                    'SELECT stamp FROM delivery_snapshots WHERE id=?',(snap,)).fetchone()[0])
            if (item['policy'] != policy or not _rebind(item,vault,docs,files)
                    or not _safe_delta(c,vault,item,snap,inventory,baseline[snap],files)
                    or not check(item,snapshot)):
                blocked += 1
                continue
            updates.append((key,json.dumps(item,ensure_ascii=False,sort_keys=True),snap))
        except (KeyError,ValueError,TypeError,OSError,IndexError,sqlite3.Error):
            blocked += 1
    if updates and (_ruya3_inventory(vault) != inventory or _ruya3_policy(vault) != policy):
        return dict(refreshed=0,blocked=blocked+len(updates))
    for key,body,old in updates:
        c.execute('UPDATE cards SET body=?,snapshot=? WHERE id=?',(body,snapshot,key))
        log(c,'revalidated',id=key,previous=old,current=snapshot)
    return dict(refreshed=len(updates),blocked=blocked)
