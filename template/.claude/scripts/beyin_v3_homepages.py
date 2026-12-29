"""Selected facts on a trusted homepage. Per-cell baselines make interrupted edits replayable."""
from contextlib import suppress
import html
from html.entities import html5
import json
import os
from pathlib import Path
import posixpath
import re
import sqlite3
from urllib.parse import quote

from beyin_v3 import BLOCKED_SCOPE, _trusted_record, _status_allowed, read_project_scopes, record_scope, resolve_supersedes
from beyin_v3_notes import NoteConflict, locked, source_path, require_utf8_values
from beyin_v3_sync import _hash, atomic, parse, render, rewrite_header
try:
    from beyin_v3_preferences import read_settings_bytes
except ImportError:  # a 3.25.1 beyin_v3_preferences.py beside this file (interrupted update, rollback)
    def read_settings_bytes(path):
        return Path(path).read_bytes()

# Reader capability used by rollback preflight; old readers lose dependency policy.
HOMEPAGE_ROLLBACK_POLICY = 1

CELL_KEYS = ('source', 'record_id', 'field')
CELL = re.compile(r'<!-- beyin-field:(\{[^\r\n]*?\}) -->([^\r\n]*?)<!-- /beyin-field -->')
GROUPED = re.compile(r'-?[1-9][0-9]{0,2}\.[0-9]{3}')
CREATION = re.compile(r'<!-- beyin-homepage-create:([0-9a-f]{64}) -->')
# Only a selection in machine-local state authorizes a write, never markers in a note: any writer can
# produce those. That the file exists also marks the one-time adoption of older homepages.
SELECTIONS = 'homepage-selections.json'
SELECTIONS_MAX_BYTES = 4 * 1024 * 1024
UNSELECTED = ('homepage-create did not select this field; source not written (if you moved the page, '
              'move it back; then rerun homepage-create with the same request)')
EMPTY_FACT = 'an empty fact cannot be filled from the homepage; write the value in its source note'
FACT_TYPE = 'keep the selected fact scalar type'
OPEN_ROWS = 'homepage_open_rows'  # metadata row for doctor, which refreshes nothing itself
UNCONFIRMED = ('homepage shows values that were not written to their source; set them back to the source '
               'values, rerun homepage-create with the same request, then edit again')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _display(value):
    if isinstance(value, (dict, list)) or '\n' in str(value) or '\r' in str(value):
        raise ValueError('homepage fields require single-line scalar facts')
    return _markdown_text(value if isinstance(value, str) else _json(value), '|`[]*')


# A closed reference such as &amp; or &#124;, the only kind Markdown decodes.
_REFERENCE = re.compile(r'&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|([A-Za-z][A-Za-z0-9]*));')


def _shown(displayed):
    """The value a cell shows. html.unescape alone would also change a pasted link with &copy=2."""
    return _REFERENCE.sub(lambda match: html.unescape(match[0]) if not match[1] or match[1] + ';' in html5
                          else match[0], displayed)


def _markdown_text(value, specials='\\`*_[]#|'):
    escapes = {ord(character): '&#' + str(ord(character)) + ';' for character in specials}
    return html.escape(value, quote=False).translate(escapes)


def _binding(text):
    try:
        return json.loads(re.sub(r'(?<!\\)\\u002d', '-', text))  # _cell writes it for the minus of a number too
    except RecursionError:
        raise ValueError('homepage binding nested too deeply') from None


def _source_title(source, metadata, body):
    title = metadata.get('title')
    if isinstance(title, str) and title.strip() and not any(c in title for c in '\r\n'):
        return title.strip()
    from beyin_v3 import _naming_lines
    first = next(_naming_lines(body), '')
    heading = re.fullmatch(r'# +(.+?)(?: +#+)?', first)
    return heading[1] if heading else source.rsplit('/', 1)[-1][:-3]


def cell(source, record_id, field, value, *, editable=False):
    binding = dict(source=source, record_id=record_id, field=field, base=value, editable=editable)
    return _cell(binding, value)


def _cell(binding, value):
    # Escaped hyphens prevent a fact value from terminating its HTML comment.
    marker = _json(binding).replace('-', '\\u002d').replace('<', '\\u003c')
    return '<!-- beyin-field:' + marker + ' -->' + _display(value) + '<!-- /beyin-field -->'


def _fact(metadata, field):
    facts = metadata.get('facts', {})
    if not (isinstance(field, str) and field.startswith('facts.') and field[6:] and
            isinstance(facts, dict) and field[6:] in facts):
        raise ValueError('select an existing facts.<name> field')
    value = facts[field[6:]]
    _display(value)
    return value


def _writable(metadata):
    return (_trusted_record(metadata) and _status_allowed(metadata, None) and not metadata.get('generated') and
            metadata.get('kind') not in ('task', 'receipt', 'receipt-index'))


def _eligible(home, source, page, path, scopes, *, check_remote=True):
    scopes = scopes or {'folders': []}
    owner = record_scope(dict(home, source=page), scopes)
    source_owner = record_scope(dict(source, source=path), scopes)
    return (_writable(home) and _writable(source) and not is_projection(source) and owner is not BLOCKED_SCOPE and
            source_owner is not BLOCKED_SCOPE and source_owner == owner and
            home.get('visibility', 'internal') == source.get('visibility', 'internal') and
            (not check_remote or _remote(home) == _remote(source)))


def _remote(record):
    from beyin_v3_jev import remote_allowed
    return remote_allowed(record)


def is_projection(record):
    return (record.get('workspace_homepage') is True or
            '<!-- beyin-field:' in record.get('text', '') or
            CREATION.search(record.get('text', '')) is not None)


def scope_stamp(root):
    path = root / '.beyin-projects.json'
    if path.is_symlink():
        raise ValueError('project scope file must not be redirected')
    return _hash(read_settings_bytes(path)) if path.exists() else None


def project_records(store, records, available=None):
    """Withhold a whole page until sync verifies every dependency, none of which may be a projection (_eligible).
    Local-only dependencies still allow local retrieval, never remote context."""
    pages, projected = {}, []
    for record in records:
        if is_projection(record):
            record = pages.setdefault(record['source'], dict(record))
        projected.append(record)
    if not pages:
        return records
    sources = {r['source']: r for r in (available if available is not None else records)}
    superseded = resolve_supersedes(list(sources.values()))[0]
    check_link = store._link_check()
    for page, result in pages.items():
        try:
            raw = (store.vault_root / store._source(page)).read_bytes()
            if _hash(raw) != result['source_sha256']:
                raise ValueError('stale homepage')
            home, body = parse(raw.decode('utf-8'))
            # Empty means unset here, as in the index; an empty remote_allowed or sensitivity still restricts.
            home = {key: value for key, value in home.items()
                    if value is not None or key not in ('project', 'kind', 'status')}
            # Discard prior index-only restrictions before deriving current ones.
            for key in ('project', 'trust', 'trusted', 'status', 'remote_allowed', 'sensitivity'):
                result.pop(key, None)
                if key in home:
                    result[key] = home[key]
            result['visibility'] = home.get('visibility', 'internal')
            result['kind'] = home.get('kind', 'note')
            matches = list(CELL.finditer(body))
            if not matches or body.count('<!-- beyin-field:') != len(matches):
                raise ValueError('missing or malformed homepage bindings')
            scopes = read_project_scopes(store.vault_root)
            dependencies = {}
            for match in matches:
                binding = _binding(match[1])
                source = store._source(binding['source'])
                check_link(source)
                dependency = sources.get(source)
                if (dependency is None or source == page or
                        dependency['id'] != binding['record_id'] or dependency['id'] in superseded or
                        _hash((store.vault_root / source).read_bytes()) != dependency['source_sha256']):
                    raise ValueError('missing, changed or stale homepage dependency')
                _fact(dependency, binding['field'])  # the file may survive without the selected fact
                if not _eligible(home, dependency, page, source, scopes, check_remote=False):
                    raise ValueError('homepage dependency policy narrowed')
                if not _remote(dependency):
                    result['remote_allowed'] = False
                dependencies[source] = dict(source=source, sha256=dependency['source_sha256'])
                dependencies.update({d['source']: d for d in dependency.get('homepage_dependencies', [])})
            result['homepage_dependencies'] = [dependencies[key] for key in sorted(dependencies)]
            result['homepage_scope_sha256'] = scope_stamp(store.vault_root)
        except (ValueError, KeyError, TypeError, OSError, UnicodeError, RecursionError):
            result.update(trusted=False, remote_allowed=False)
    return projected


def _is_cell(item):
    return (isinstance(item, dict) and type(item.get('editable')) is bool and
            all(isinstance(item.get(key), str) for key in CELL_KEYS))


def _selections(engine):
    """{page: {(source, record_id, field): editable}}; anything unreadable selects nothing."""
    path = Path(engine.state) / SELECTIONS
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > SELECTIONS_MAX_BYTES:
            return {}
        data = json.loads(path.read_bytes().decode('utf-8-sig'))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}
    pages = data.get('pages') if isinstance(data, dict) and data.get('version') == 1 else None
    if not isinstance(pages, dict):
        return {}
    for page, cells in pages.items():
        pages[page] = {(c['source'], c['record_id'], c['field']): c['editable']
                       for c in (cells if isinstance(cells, list) else ()) if _is_cell(c)}
    return pages


def _selections_text(current):
    pages = {name: [dict(source=s, record_id=r, field=f, editable=e) for (s, r, f), e in sorted(selected.items())]
             for name, selected in sorted(current.items())}
    return _json(dict(version=1, pages=pages)) + '\n'


def _select(engine, page, selected):
    current = _selections(engine)
    previous = current.pop(page, None)
    if selected is not None:
        current[page] = selected
    if selected != previous:
        atomic(Path(engine.state) / SELECTIONS, _selections_text(current))
    return previous


def _held_pages(engine):
    """Adopt only cells between two indexed Markdown records, using the indexed text."""
    with engine.store._connect() as db:
        indexed = set(db.execute('SELECT source, id FROM markdown_sources'))
        rows = list(db.execute('SELECT id, payload FROM records'))
    pages = {}
    for record_id, payload in rows:
        try:
            record = json.loads(payload)
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict):
            continue
        page, text = record.get('source'), record.get('text')
        if (record.get('workspace_homepage') is not True or (page, record_id) not in indexed or
                not isinstance(text, str) or _page_gone(engine, page)):
            continue
        selected = {}
        for match in CELL.finditer(text):
            try:
                binding = _binding(match[1])
                if not _is_cell(binding):
                    continue
                binding['field'].encode('utf-8')  # a lone surrogate cannot be stored
            except ValueError:
                continue
            source, record_id = binding['source'], binding['record_id']
            if source != page and (source, record_id) in indexed:
                selected[(source, record_id, binding['field'])] = binding['editable']
        if selected:
            pages[page] = selected
    return pages


def adopt_existing(engine):
    """Before the first scan, adopt pre-3.25.2 pages once. Never replace another writer's selection."""
    path = Path(engine.state) / SELECTIONS
    if os.path.lexists(path):
        return None
    warning = None
    try:
        text = _selections_text(_held_pages(engine))
        text.encode('utf-8')
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error) as exc:
        # Fail closed: the pages stay read-only until homepage-create is replayed.
        text, warning = _selections_text({}), 'existing homepages not adopted: ' + str(exc)
    temporary = path.with_name('.beyin-' + os.urandom(4).hex())
    try:
        atomic(temporary, text)
        try:
            os.link(temporary, path)
        except FileExistsError:
            return None
        except (AttributeError, OSError):
            # Without hard links, a torn exclusive write selects nothing.
            with open(path, 'xb') as handle:
                handle.write(text.encode('utf-8'))
                handle.flush()
                os.fsync(handle.fileno())
    except FileExistsError:
        return None
    finally:
        with suppress(OSError):
            os.unlink(temporary)
    return warning


def _page_gone(engine, page):
    try:
        return not source_path(engine, page).is_file()
    except (ValueError, OSError, NoteConflict):
        return True


def _forget_gone_pages(engine):
    """A new note at the path of a deleted page must not inherit its permissions."""
    if not any(_page_gone(engine, page) for page in _selections(engine)):
        return
    with locked(engine):
        current = _selections(engine)
        kept = {page: selected for page, selected in current.items() if not _page_gone(engine, page)}
        if kept != current:
            atomic(Path(engine.state) / SELECTIONS, _selections_text(kept))


def create(engine, request):
    """Reject malformed and unsafe requests before sync can recover prior work."""
    if not isinstance(request, dict) or set(request) - {'source', 'expected_sha256', 'title', 'project', 'selections'}:
        raise ValueError('homepage-create requires source, expected_sha256, title/project, and selections')
    require_utf8_values(request, 'homepage-create')
    page = source_path(engine, request.get('source')).relative_to(engine.root).as_posix()
    if 'expected_sha256' not in request:
        raise ValueError('expected_sha256 is required; use note-read first')
    expected = request['expected_sha256']
    if expected is not None and (not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected)):
        raise ValueError('expected_sha256 must be a SHA-256 hex digest or null')
    selections = request.get('selections')
    if not isinstance(selections, list) or not selections:
        raise ValueError('select at least one existing fact')
    if expected is None and (not isinstance(request.get('title'), str) or not request['title'].strip() or
                             'project' not in request):
        raise ValueError('new homepage requires a title and explicit project (or null)')
    for key in ('title', 'project'):
        if key in request and not (key == 'project' and request[key] is None) and (
                not isinstance(request[key], str) or not request[key].strip() or any(c in request[key] for c in '\r\n')):
            raise ValueError(key + ' must be one nonempty line')
    keys, stored = set(), []
    for selection in selections:
        if not isinstance(selection, dict) or set(selection) != {'source', 'fields'}:
            raise ValueError('each selection needs source and fields')
        source = source_path(engine, selection['source']).relative_to(engine.root).as_posix()
        if source == page:
            raise ValueError('selected source must differ from homepage')
        fields = selection['fields']
        stored.append({'source': source, 'fields': fields})
        if not isinstance(fields, list) or not fields:
            raise ValueError('select at least one fact from each source')
        for selected in fields:
            if not isinstance(selected, dict) or set(selected) != {'field', 'label', 'editable'}:
                raise ValueError('each field needs field, label, and editable')
            field, label, editable = selected['field'], selected['label'], selected['editable']
            if not isinstance(field, str) or not field.startswith('facts.') or not field[6:] or any(c in field for c in '\r\n'):
                raise ValueError('select an existing facts.<name> field')
            if not isinstance(label, str) or not label.strip() or any(c in label for c in '\r\n'):
                raise ValueError('field label must be one nonempty line')
            if type(editable) is not bool:
                raise ValueError('editable must be true or false')
            key = (source, field)
            if key in keys:
                raise ValueError('duplicate selected fact')
            keys.add(key)

    # Index newly added notes before checking their identities, without touching existing homepages.
    previous = getattr(engine, '_homepage_busy', False)
    engine._homepage_busy = True
    try:
        engine.sync()
    finally:
        engine._homepage_busy = previous
    with locked(engine):
        return _create_locked(engine, request, expected, stored)


def _indexed_ids(engine):
    with engine.store._connect() as db:
        return dict(db.execute('SELECT source,id FROM markdown_sources'))


def _check_source(home, metadata, body, page, source, record_id, superseded, scopes, error):
    if (metadata.get('id', 'md-' + _hash(source)[:24]) != record_id or record_id in superseded or
            not _eligible(home, dict(metadata, text=body), page, source, scopes)):
        raise error('selected source identity or scope changed')


def _create_locked(engine, request, expected, selections):
    scopes = read_project_scopes(engine.root)
    superseded = engine.store._superseded_ids()
    indexed = _indexed_ids(engine)
    canonical = {key: request.get(key) for key in ('source', 'title', 'project', 'selections')}
    fingerprint = _hash(_json(canonical))
    # The fingerprint uses the requested spelling. Selection keys use the stored spelling.
    target = engine.note_read(request['source'])
    page = target['source']

    def selected_note(source, error):
        if source == page or source not in indexed:
            if error is NoteConflict:
                raise error('selected source is no longer indexed')
            raise error('selected source must be a separate indexed human note')
        current = engine.note_read(source)
        if not current['exists']:
            raise error('selected source is missing')
        metadata, body = parse(current['content'])
        _check_source(home, metadata, body, page, source, indexed[source], superseded, scopes, error)
        return metadata, body

    if target['exists'] and (matches := CREATION.findall(target['content'])):
        if matches != [fingerprint]:
            raise NoteConflict('homepage already has a different creation selection')
        home, _ = parse(target['content'])
        if (home.get('workspace_homepage') is not True or not _writable(home) or
                ('project' in request and home.get('project') != request['project'])):
            raise NoteConflict('homepage configuration changed')
        expected_cells = {(part['source'], field['field'], field['editable'])
                          for part in selections for field in part['fields']}
        actual_cells = list(CELL.finditer(target['content']))
        cells = {}
        for match in actual_cells:
            binding = _binding(match[1])
            cells[(binding.get('source'), binding.get('field'), binding.get('editable'))] = binding, _shown(match[2])
        if (target['content'].count('<!-- beyin-field:') != len(actual_cells) or
                len(actual_cells) != len(expected_cells) or set(cells) != expected_cells):
            raise NoteConflict('homepage selections changed')
        for source, field, editable in expected_cells:
            binding, shown = cells[(source, field, editable)]
            metadata, _ = selected_note(source, NoteConflict)
            if binding.get('record_id') != indexed[source]:
                raise NoteConflict('selected source identity or scope changed')
            value = _fact(metadata, field)
            # Replay cannot authorize an unconfirmed change waiting on another device.
            base = binding.get('base')
            try:
                proposed = _proposed(shown, base, value)
            except ValueError:
                raise NoteConflict(UNCONFIRMED) from None
            if _json(proposed) not in (_json(base), _json(value)):
                raise NoteConflict(UNCONFIRMED)
        _select(engine, page, {(source, indexed[source], field): editable
                               for source, field, editable in expected_cells})
        return {'status': 'unchanged', 'source': page, 'sha256': target['sha256']}
    if target['sha256'] != expected:
        raise NoteConflict('homepage changed; note-read again and rebuild the selection')
    if target['exists']:
        home, body = parse(target['content'])
        if home.get('workspace_homepage') is True or '<!-- beyin-field:' in target['content']:
            raise NoteConflict('homepage already has selections')
        if not _writable(home):
            raise ValueError('target must be a writable human note')
        if home.get('project') is None and 'project' not in request:
            raise ValueError('existing homepage without a project requires explicit project (or null)')
        if 'project' in request and home.get('project') not in (None, request['project']):
            raise ValueError('homepage project differs from the selected project')
        if request.get('title') is not None and home.get('title') not in (None, request['title']):
            raise ValueError('homepage title differs from the selected title')
    else:
        home, body = {'title': request['title'], 'visibility': 'internal'}, ''
    for key in ('project', 'title'):  # what the page already says is the same
        if request.get(key) is not None:
            home[key] = request[key]
    home['workspace_homepage'] = True
    groups = {}
    cells = {}
    for selection in selections:
        source = selection['source']
        metadata, source_body = selected_note(source, ValueError)
        record_id = indexed[source]
        if source not in groups:
            relative = posixpath.relpath(source, posixpath.dirname(page) or '.')
            link = quote(relative, safe='/')
            groups[source] = ['### [' + _markdown_text(_source_title(source, metadata, source_body)) + '](' + link + ')', '']
        for selected in selection['fields']:
            field, label, editable = selected['field'], selected['label'], selected['editable']
            value = _fact(metadata, field)
            cells[(source, record_id, field)] = editable
            groups[source].append('- **' + _markdown_text(label) + ':** ' +
                                  cell(source, record_id, field, value, editable=editable) +
                                  (' _(düzenlenebilir)_' if editable else ' _(salt okunur)_'))
    blocks = ['\n'.join(lines) + '\n\n**Kişisel notum:**\n' for lines in groups.values()]
    section = ('## Seçilen bilgiler\n\n'
               'Düzenlenebilir değerleri bu notta değiştirebilirsin; değişiklikler olağan '
               'eşitlemede esas kayda işlenir. Kişisel notların yalnız bu sayfada kalır.\n\n' +
               CREATION.pattern.replace('([0-9a-f]{64})', fingerprint) + '\n\n' + '\n'.join(blocks))
    if target['exists']:
        newline = '\r\n' if '\r\n' in target['content'] else '\n'
        new_header = rewrite_header(target['content'], body, home)
        body = body.removeprefix('\ufeff')
        # Keep the human body byte for byte, then append the new section.
        separator = newline * (0 if body.endswith(newline * 2) else 1 if body.endswith(newline) else 2)
        write = {'source': page, 'expected_sha256': expected,
                 'edits': [{'old': target['content'], 'new': new_header + body + separator + section.replace('\n', newline)}]}
    else:
        write = {'source': page, 'expected_sha256': None,
                 'content': render(home, '# ' + _markdown_text(request['title']) + '\n\n' + section)}
    # The post-write refresh already needs the selection.
    previous = _select(engine, page, cells)
    try:
        return engine.note_edit(write)
    except BaseException as exc:
        # A partial write already published the page. It must keep its selection.
        if not getattr(exc, 'write_occurred', False):
            with suppress(OSError):
                _select(engine, page, previous)
        raise


def _edit(engine, snapshot, old, new):
    return engine.note_edit(dict(source=snapshot['source'], expected_sha256=snapshot['sha256'],
                                 edits=[dict(old=old, new=new)]))


def _proposed(displayed, base, value):
    if displayed == _shown(_display(value)) or (value is None and not displayed):
        return value  # both sides show the same, whatever type the fact had before
    if isinstance(base, str):
        return displayed
    try:
        proposed = _binding(displayed)
    except json.JSONDecodeError:
        raise ValueError(EMPTY_FACT if base is None else FACT_TYPE) from None
    if type(proposed) is not type(base) and not {type(proposed), type(base)} <= {int, float}:
        raise ValueError(EMPTY_FACT if base is None else FACT_TYPE)
    return proposed


def remember_open(store, outcome):
    rows = {key: outcome[key][:20] for key in ('conflicts', 'warnings') if outcome[key]}
    with store._connect() as db:
        if remembered_open(db) != rows:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (OPEN_ROWS, json.dumps(rows)))


def remembered_open(db):
    stored = db.execute('SELECT value FROM metadata WHERE key=?', (OPEN_ROWS,)).fetchone()
    return json.loads(stored[0]) if stored else None


def reconcile(engine, *, on_write=None):
    """Re-read live files for every cell; report only divergent fields for choice."""
    def live_note(source):
        snapshot = engine.note_read(source)
        if snapshot['content'] is None:
            raise NoteConflict('homepage or selected note disappeared during sync')
        return snapshot

    def write(snapshot, old, new):
        written = _edit(engine, snapshot, old, new)
        if on_write:
            on_write(written)

    scopes = read_project_scopes(engine.root)
    with engine.store._connect() as db:
        # The condition is that of sync's index records_homepages, with every escaped spelling and
        # non-text row. Sorted here: ORDER BY rowid would make SQLite read the whole table instead.
        rows = db.execute(r"""SELECT rowid, payload FROM records WHERE typeof(payload) != 'text'
                              OR instr(payload, '"workspace_homepage"') OR instr(payload, '\u00')""")
        records = [json.loads(payload) for _, payload in sorted(rows, key=lambda row: row[0])]
        pages = [record['source'] for record in records if record.get('workspace_homepage') is True]
    result = dict(updated=0, conflicts=[], warnings=[])
    # Without a page a selection is still pruned: a later note at that path must not inherit it.
    if not pages:  # Skip a missing or empty selection file on warm sync.
        try:
            if os.stat(Path(engine.state) / SELECTIONS).st_size == len(_selections_text({})):
                return result
        except OSError:
            return result
    try:
        _forget_gone_pages(engine)
    except (OSError, NoteConflict) as exc:
        result['warnings'].append(dict(reason='homepage selections not pruned: ' + str(exc)))
    if not pages:
        return result
    indexed = _indexed_ids(engine)
    superseded = engine.store._superseded_ids()
    selections = _selections(engine)
    # A later page can update a field already displayed on another page in this scan.
    settled = {}
    for page in pages:
        selected = selections.get(page, {})
        unselected = False
        cell_of = {}  # the source and field a warning is about, once they are read
        try:
            snapshot = live_note(page)
            home, _ = parse(snapshot['content'])
            if home.get('workspace_homepage') is not True or not _writable(home):
                continue
            matches = list(CELL.finditer(snapshot['content']))
            if snapshot['content'].count('<!-- beyin-field:') != len(matches):
                raise ValueError('ambiguous or malformed homepage field markers')
            # Decode each binding once and reject duplicates before any write.
            cells = {}
            for match in matches:
                binding = _binding(match[1])
                key = _json({k: binding.get(k) for k in CELL_KEYS})
                cells[key] = match, binding
            if len(cells) != len(matches):
                raise ValueError('duplicate homepage field binding')
            for original, binding in cells.values():
                cell_of = {}
                field, source = binding['field'], binding['source']
                cell_of = dict(source=source, field=field)
                if source not in indexed or source == page:
                    raise ValueError('selected source must be a separate indexed human note')
                current = live_note(source)
                metadata, body = parse(current['content'])
                _check_source(home, metadata, body, page, source, binding['record_id'], superseded, scopes, ValueError)
                value = _fact(metadata, field)
                base = binding['base']
                base_display = _display(base)
                displayed = _shown(original[2])
                allowed = selected.get((source, binding['record_id'], field))
                editable = allowed and binding.get('editable') is True
                try:
                    proposed = _proposed(displayed, base, value)
                    _display(proposed)
                    if (type(base) in (int, float) and GROUPED.fullmatch(displayed.strip())
                            and not GROUPED.fullmatch(base_display) and displayed != _shown(_display(value))):
                        raise ValueError('18.500 is eighteen thousand in Turkish, not 18.5')
                    problem = 'choose_value' if _json(value) != _json(base) else None
                except ValueError:
                    # One mistyped value ("4,5") must not hold back the page's other facts.
                    proposed, problem = displayed, 'invalid_value'
                if problem == 'invalid_value' or _json(proposed) not in (_json(base), _json(value)):
                    if allowed is None:
                        unselected = True
                        continue
                    if not editable:
                        problem = 'read_only_field'
                    if problem:
                        result['conflicts'].append(dict(
                            homepage=page, source=source, field=field, reason=problem,
                            **({'base': base} if problem == 'choose_value' else {}),
                            source_value=value, homepage_value=proposed))
                        continue
                    metadata['facts'][field[6:]] = proposed
                    # Anchor the whole note. Its body may repeat the header as an example.
                    write(current, current['content'], rewrite_header(current['content'], body, metadata) + body)
                    value = proposed
                    for earlier, header, old_cell, prior in settled.pop((source, binding['record_id'], field), ()):
                        try:
                            latest = live_note(earlier)
                            if parse(latest['content'])[0] != header:
                                raise NoteConflict('homepage configuration changed; rerun sync')
                            write(latest, old_cell, _cell(dict(prior, base=value), value))
                            result['updated'] += 1
                        except (ValueError, OSError, NoteConflict) as exc:
                            result['warnings'].append(dict(homepage=earlier, **cell_of, reason=str(exc)))
                updated = _cell(dict(binding, base=value), value)
                if updated != original[0]:
                    latest = live_note(page)
                    latest_home, _ = parse(latest['content'])
                    if latest_home != home:
                        raise NoteConflict('homepage configuration changed; rerun sync')
                    write(latest, original[0], updated)
                    result['updated'] += 1
                if len(pages) > 1:
                    settled.setdefault((source, binding['record_id'], field), []).append((page, home, updated, binding))
            if unselected:
                result['warnings'].append(dict(homepage=page, reason=UNSELECTED))
        except (ValueError, KeyError, TypeError, OSError, NoteConflict) as exc:
            result['warnings'].append(dict(homepage=page, **cell_of, reason=str(exc)))
    return result
