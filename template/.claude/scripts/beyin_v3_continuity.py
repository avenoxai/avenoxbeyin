"""Reuse only delivered ranges. Follow-ups never extend the original session and project deadline."""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
import unicodedata

try:
    from beyin_v3_files import remove_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
from beyin_v3 import HARNESSES, STOPWORDS, CONTEXT_MARKER, _tokens, pack_context

TTL_SECONDS = 1200
MAX_SESSIONS = 128
MAX_REFS = 3
MAX_RANGES = 8
# Word classes, not a list of prompts. A new content word vetoes inheritance: a miss is safer than a wrong project.
ACTIONS = _tokens('yap et incele araştır kurcala takıl dene test anlat raporla göster uygula '
                  'kaydır geri al devam kontrol bak aç detaylandır değiştir do inspect test '
                  'check investigate explain report continue apply move undo try')
DEICTIC = _tokens('onu bunu şunu aynı şekilde bizimkinde bizimkini biraz birlikte beraber '
                 'bunun onun bunları onları orada böyle sonra şimdi daha da peki it that '
                 'this those same together further then more')
GENERIC = _tokens('genel fayda faydaları faydalarını sonuç sonucu detay ayrıntı kısaca nasıl olur '
                 'eder misin yapar mısın acaba lütfen general benefits result details please')
FAREWELL = _tokens('teşekkür teşekkürler sağol görüşürüz teşekkür ederim thanks goodbye bye')
SHIFT = _tokens('başka farklı konu instead unrelated')
NON_TOPIC = ACTIONS | DEICTIC | GENERIC
# By their spelling: the stems of özetle and çevir are also those of the nouns özet and çeviri, which name a note.
COMMAND = re.compile(r'(?<!\w)(?:(?:özetle|listele)(?:(?:r|yebilir) misin)?|'
                     r'(?:düzelt|çevir|sadeleştir)(?:(?:ir|ebilir) misin)?|kısalt(?:(?:ır|abilir) m[ıi]s[ıi]n)?)(?!\w)', re.I)


# Keep exact spelling to distinguish şunu from Sunu and onu from ONU.
_OBJECTS = frozenset('bunu onu şunu bunları onları şunları buna ona şuna bunlara onlara şunlara'.split())
_MODIFIERS = frozenset('da de bir biraz daha tekrar ayrıca şimdi lütfen peki tamam evet kısaca kısa basit sade'.split())
_ACTIONS = frozenset({
    'yap', 'yapalım', 'yapar mısın', 'yapabilir misin', 'uygula', 'uygular mısın',
    'bak', 'bakar mısın', 'kontrol et', 'test et', 'test eder misin', 'incele', 'dene', 'dener misin',
    'aç', 'açar mısın', 'açıkla', 'açıklar mısın', 'anlat', 'anlatır mısın',
    'detaylandır', 'detaylandırır mısın', 'göster', 'gösterir misin', 'devam ettir',
    'bakabilir misin', 'açabilir misin', 'anlatabilir misin', 'açıklayabilir misin',
    'detaylandırabilir misin', 'inceleyebilir misin', 'uygulayabilir misin',
    'deneyebilir misin', 'gösterebilir misin', 'kontrol eder misin', 'kontrol edebilir misin',
    'özetle', 'özetler misin', 'özetleyebilir misin', 'düzelt', 'düzeltir misin', 'düzeltebilir misin',
    'tamamla', 'tamamlar mısın', 'tamamlayabilir misin', 'listele', 'listeler misin', 'listeleyebilir misin',
    'çevir', 'çevirir misin', 'çevirebilir misin', 'kısalt', 'kısaltır mısın', 'kısaltabilir misin',
    'sadeleştir', 'sadeleştirir misin', 'sadeleştirebilir misin',
})


def _topic_words(query):
    """The words that name a topic, and whether the prompt has a command that is known by its spelling."""
    rest, commands = COMMAND.subn(' ', unicodedata.normalize('NFC', query))
    return _tokens(rest) - STOPWORDS - NON_TOPIC, bool(commands)


def _literal_object(query):
    for word in unicodedata.normalize('NFC', query).strip().rstrip('!?.…').split():
        plain = word.removesuffix(',')
        if (plain.casefold() == 'sunu' or (len(plain) > 1 and plain.isupper())
                or not plain.isalpha() or not _tokens(plain)):
            return True
    return False


def reference_only(query):
    if not query or len(query) > 160:
        return False
    words = unicodedata.normalize('NFC', query).strip().rstrip('!?.…').split()
    if not 2 <= len(words) <= 12:
        return False
    words[0] = words[0][:1].replace('İ', 'i').lower() + words[0][1:]
    words = [word.removesuffix(',') for word in words]
    content = [word for word in words if word not in _MODIFIERS]
    return bool(content and content[0] in _OBJECTS and (
        ' '.join(content[1:]) in _ACTIONS or (len(content) == 1 and words[-1] in ('da', 'de'))))


def _is_link_or_reparse(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))


def _path(store, harness, session, create=False):
    if harness not in HARNESSES or not isinstance(session, str) or session in ('', 'unknown') or len(session) > 512:
        return None
    if _is_link_or_reparse(store.state_dir):
        return None
    folder = store.state_dir / 'topic-refs'
    if _is_link_or_reparse(folder):
        return None
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _is_link_or_reparse(folder):
            return None
    digest = hashlib.sha256((harness + '\0' + session).encode()).hexdigest()
    path = folder / (digest + '.json')
    return None if _is_link_or_reparse(path) else path


def _read(path, now):
    try:
        if path is None:
            return None
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_reparse_tag', 0) or info.st_size > 16000:
            return None
        with path.open('r', encoding='utf-8') as handle:
            raw = handle.read(16001)
        if len(raw) > 16000:
            return None
        value = json.loads(raw)
        if (not isinstance(value, dict) or value.get('version') != 2 or
                type(value.get('at')) not in (int, float) or not 0 <= now - value['at'] < TTL_SECONDS or
                'project' not in value or (value['project'] is not None and not isinstance(value['project'], str)) or
                not isinstance(value.get('refs'), list) or not 1 <= len(value['refs']) <= MAX_REFS):
            return None
        return value
    except (OSError, ValueError, TypeError):
        return None


def _current(store, saved):
    if any(not isinstance(ref, dict) or not isinstance(ref.get('id'), str)
           or not ref['id'] for ref in saved['refs']):
        return []
    ids = {ref['id'] for ref in saved['refs']}
    try:
        from beyin_v3_learning import topic_records
    except ImportError:
        indexed = None  # Older installed component.
    else:
        indexed = topic_records(store, ids)
    if indexed is None:
        indexed = store._records()
    # A hidden superseder still retires its target. Use the full snapshot for supersession.
    eligible, _ = store._eligible('internal', saved['project'], records=[r for r in indexed if r['id'] in ids])
    superseded = store._superseded_ids(indexed)
    from beyin_v3_passage import pool, settings
    config = settings(store.state_dir)
    eligible = pool(store, eligible, None, config['exclude'], superseded, config.get('strict_keep', ()))
    by_id = {r['id']: r for r in eligible if not r.get('text_truncated')}
    records = []
    for ref in saved['refs']:
        record = by_id.get(ref['id'])
        if record is None or record.get('project') != saved['project']:
            return []
        if any(record.get(k) != ref.get(k) for k in ('revision', 'source_sha256')):
            return []
        records.append(record)
    return records


def _restore(record, ref):
    """Only after _current verified hash, revision and policy."""
    from beyin_v3_evidence import reference
    from beyin_v3_passage import split_blocks, _partial
    ranges = ref.get('ranges')
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= MAX_RANGES:
        return None
    spans, blocks, previous = [], split_blocks(record['text']), -1
    for item in ranges:
        if (not isinstance(item, list) or len(item) != 2 or
                any(type(offset) is not int for offset in item)):
            return None
        start, end = item
        if not 0 <= start < end <= len(record['text']) or start < previous:
            return None
        head = next((head for head, left, right in blocks if left <= start < right), '')
        spans.append((head, start, end))
        previous = end
    proof = reference(record, spans, 'continuity')
    partial = _partial(record, [(record, h, s, e, '') for h, s, e in spans])
    return dict(record, text=proof['variants'][0]['text'], text_truncated=partial), proof


def resolve(store, harness, session, query, local, *, budget_chars, project=None, now=None):
    now = time.time() if now is None else now
    terms = _tokens(query) - STOPWORDS
    # The farewell stem in teşekkür ederim also occurs in kontrol eder misin.
    plain = reference_only(query)
    if not terms or terms & SHIFT or (terms & FAREWELL and not plain):
        return local, False
    saved = _read(_path(store, harness, session), now)
    if saved is None or (project is not None and saved['project'] != project):
        return local, False
    unknown, commanded = _topic_words(query)
    continuation = bool(commanded or terms & DEICTIC or terms & ACTIONS) and len(terms) <= 16
    if not plain and (not continuation or (terms & DEICTIC and _literal_object(query))):
        return local, False
    try:
        records = _current(store, saved)
    except (ValueError, OSError):
        return local, False
    if not records:
        return local, False
    selected, evidence = [], {}
    screen = store.task_screen()
    for record, ref in zip(records, saved['refs']):
        restored = _restore(record, ref)
        if restored is None:
            return local, False
        excerpt, proof = restored
        selected.append(screen(excerpt))
        evidence[record['id']] = proof
        # Only words in a delivered excerpt or its title can explain a new term.
        title = excerpt.get('title')
        title_text = '' if title is None else str(title)
        unknown -= _tokens(title_text + ' ' + excerpt['text'])
    if unknown and not plain:
        return local, False
    context = pack_context(selected, MAX_REFS, budget_chars)
    context['continuity'] = 'local_source_refs'
    context.evidence = {r['id']: evidence[r['id']] for r in context['records']}
    return context, True


def _delivered_literal(query, records):
    """Exactly one literal name in the prompt, also present in the delivered excerpt."""
    if len(records) != 1 or len(query) > 160:
        return False

    def names(text):
        for raw in unicodedata.normalize('NFC', text).split():
            word = raw.rstrip('.,:;!?…')
            if word.casefold() == 'sunu':
                yield 'sunu'
            elif word == 'ONU':
                yield word

    asked = list(names(query))
    text = records[0].get('text')
    return len(asked) == 1 and isinstance(text, str) and asked[0] in names(text)


def remember(store, harness, session, query, delivered, *, inherited=False, now=None):
    """Persist hash-bound delivered ranges, never source text or a raw prompt."""
    path = _path(store, harness, session)
    if path is None or inherited:
        return  # an inherited turn never refreshes the deadline of the concrete topic
    terms = _tokens(query) - STOPWORDS
    from beyin_v3_passage import pool, settings
    config = settings(store.state_dir)
    # A diary note shown behind the answer is not its topic: _current would refuse it, and the topic with it.
    records = pool(store, delivered.get('records', []), None, config['exclude'], (), config.get('strict_keep', ()))
    projects = {r.get('project') for r in records}
    project = next(iter(projects), None)
    if (not terms or terms & (FAREWELL | SHIFT) or not records or len(projects) != 1
            or project is not None and not isinstance(project, str)
            or not _topic_words(query)[0] and not _delivered_literal(query, records)):
        remove_file(path)
        return
    now = time.time() if now is None else now
    from beyin_v3_evidence import delivered_ranges
    refs, indexed = [], None
    for record in records[:MAX_REFS]:
        if not all(k in record for k in ('id', 'revision', 'source_sha256')):
            remove_file(path)
            return
        ref = getattr(delivered, 'evidence', {}).get(record['id'])
        ranges = delivered_ranges(ref, record) if ref else []
        if ref is None:
            # Without evidence, accept only a verified prefix of the same revision.
            if indexed is None:
                indexed = {r['id']: r for r in store._records()}
            original = indexed.get(record['id'])
            text = record['text']
            if record.get('text_truncated'):
                text = text.removesuffix(CONTEXT_MARKER)
            if (text and original and all(original.get(k) == record[k] for k in ('revision', 'source_sha256'))
                    and original['text'].startswith(text)):
                ranges = [[0, len(text)]]
        if not ranges or len(ranges) > MAX_RANGES:
            remove_file(path)
            return  # Never silently replace one member of an ambiguous topic.
        refs.append(dict({k: record[k] for k in ('id', 'revision', 'source_sha256')}, ranges=ranges))
    value = dict(version=2, at=now, project=project, refs=refs)
    previous = None
    with suppress(OSError):
        previous = path.stat(follow_symlinks=False)
    try:
        path = _path(store, harness, session, create=True)
        if path is None:
            return
        candidates = []
        for candidate in path.parent.glob('*.json'):
            if candidate == path:
                continue
            try:
                info = candidate.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_reparse_tag', 0):
                candidates.append((info.st_mtime, candidate))
        candidates.sort(key=lambda item: item[0], reverse=True)
        for _, candidate in candidates[MAX_SESSIONS - 1:]:
            remove_file(candidate)
        write_file(path, json.dumps(value).encode('utf-8'), mode=0o600, durable=False)
    except (OSError, ValueError):
        # Invalidate the old topic only if no other turn replaced it.
        with suppress(OSError):
            if previous is not None and os.path.samestat(previous, path.stat(follow_symlinks=False)):
                remove_file(path)
