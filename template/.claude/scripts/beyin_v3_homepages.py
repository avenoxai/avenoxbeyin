"""Opt-in, field-sized Workspace projections using the ordinary human-note writer.

Only facts explicitly selected on a trusted homepage are writable. Baselines live
beside each cell, so a crash after a source write converges without repeating it.
"""
import errno
import html
import hashlib
from html.entities import html5
import json
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import tempfile
from urllib.parse import quote

from beyin_v3 import BLOCKED_SCOPE, _trusted_record, _status_allowed, read_project_scopes, record_scope, resolve_supersedes
from beyin_v3_notes import NoteConflict, locked, source_path, require_utf8_values
from beyin_v3_sync import atomic, parse, render, rewrite_header
try:
    from beyin_v3_preferences import read_settings_bytes
except ImportError:  # a 3.25.1 beyin_v3_preferences.py beside this file (interrupted update, rollback)
    def read_settings_bytes(path):
        return Path(path).read_bytes()

# Reader capability used by rollback preflight; old readers lose dependency policy.
HOMEPAGE_ROLLBACK_POLICY = 1

CELL = re.compile(r'<!-- beyin-field:(\{[^\r\n]*?\}) -->([^\r\n]*?)<!-- /beyin-field -->')
CREATION = re.compile(r'<!-- beyin-homepage-create:([0-9a-f]{64}) -->')
# The selections homepage-create recorded, in the runtime state outside the vault. A page's
# own flag and cell markers are vault text any writer can produce; only this file lets a
# cell write back to its source. Older runtimes ignore the file, so rollback is unaffected.
# The file's existence also marks the one-time adoption of the homepages this state's index
# already held when this runtime first synced it (adopt_existing).
SELECTIONS = 'homepage-selections.json'
SELECTIONS_MAX_BYTES = 4 * 1024 * 1024
UNSELECTED = ('homepage-create did not select this field; source not written (if you moved the page, '
              'move it back; then rerun homepage-create with the same request)')
EMPTY_FACT = 'an empty fact cannot be filled from the homepage; write the value in its source note'
FACT_TYPE = 'keep the selected fact scalar type'
# metadata row: what the last refresh could not apply, for doctor, which refreshes nothing itself.
OPEN_ROWS = 'homepage_open_rows'
UNCONFIRMED = ('homepage shows values that were not written to their source; set them back to the source '
               'values, rerun homepage-create with the same request, then edit again')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _display(value):
    if isinstance(value, (dict, list)) or '\n' in str(value) or '\r' in str(value):
        raise ValueError('homepage fields require single-line scalar facts')
    displayed = html.escape(value if isinstance(value, str) else _json(value), quote=False)
    for character in '|`[]*':
        displayed = displayed.replace(character, '&#' + str(ord(character)) + ';')
    return displayed


# A closed reference such as &amp; or &#124;, the only kind Markdown decodes.
_REFERENCE = re.compile(r'&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|([A-Za-z][A-Za-z0-9]*));')


def _shown(displayed):
    """The value a cell shows. html.unescape alone also reads names without a semicolon: a pasted
    link with &region=tr or &copy=2 would reach the source with a sign in place of the name."""
    return _REFERENCE.sub(lambda match: html.unescape(match[0]) if not match[1] or match[1] + ';' in html5
                          else match[0], displayed)


def _markdown_text(value):
    """Keep generated headings and labels literal inside Markdown formatting."""
    escapes = {ord(character): '&#' + str(ord(character)) + ';' for character in '\\`*_[]#|'}
    return html.escape(value, quote=False).translate(escapes)


def _binding(text):
    """Decode JSON taken from a note body; nesting too deep is malformed, not a crash."""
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
    """Render one selected fact; place its source link and personal note outside it."""
    binding = dict(source=source, record_id=record_id, field=field, base=value, editable=editable)
    return _cell(binding, value)


def _cell(binding, value):
    # Escaped hyphens prevent a fact value from terminating its HTML comment.
    return '<!-- beyin-field:' + _json(binding).replace('-', '\\u002d').replace('<', '\\u003c') + ' -->' + _display(value) + '<!-- /beyin-field -->'


def _fact(metadata, field):
    if not isinstance(field, str) or not field.startswith('facts.') or not field[6:]:
        raise ValueError('select an existing facts.<name> field')
    facts = metadata.get('facts', {})
    if not isinstance(facts, dict) or field[6:] not in facts:
        raise ValueError('select an existing facts.<name> field')
    value = facts[field[6:]]
    _display(value)
    return value


def _same(left, right):
    return _json(left) == _json(right)


def _writable(metadata):
    return (_trusted_record(metadata) and _status_allowed(metadata, None) and not metadata.get('generated') and
            metadata.get('kind') not in ('task', 'receipt', 'receipt-index'))


def _scope(metadata, source, scopes):
    return record_scope(dict(metadata, source=source), scopes or {'folders': []})


def _eligible(home, source, page, path, scopes, *, check_remote=True):
    # Use the same explicit-project precedence and blocked-folder rules as retrieval.
    owner = _scope(home, page, scopes)
    source_owner = _scope(source, path, scopes)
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
    return hashlib.sha256(read_settings_bytes(path)).hexdigest() if path.exists() else None


def project_records(store, records, available=None):
    """Narrow derived copies at index/read time without rewriting human Markdown.

    A stale or missing dependency withholds the whole page until sync verifies it.
    Local-only dependencies still allow local retrieval, but never remote context.
    """
    if not any(is_projection(record) for record in records):
        return records
    sources = {r['source']: r for r in (available if available is not None else records)}
    superseded = resolve_supersedes(list(sources.values()))[0]
    memo, active = {}, set()
    check_link = store._link_check()

    def protect(record):
        if not is_projection(record):
            return record
        page = record['source']
        if page in memo:
            return memo[page]
        result = dict(record)
        try:
            if page in active or len(active) >= 64:
                raise ValueError('cyclic homepage dependency')
            active.add(page)
            raw = (store.vault_root / store._source(page)).read_bytes()
            if hashlib.sha256(raw).hexdigest() != record['source_sha256']:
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
                        hashlib.sha256((store.vault_root / source).read_bytes()).hexdigest() != dependency['source_sha256']):
                    raise ValueError('missing, changed or stale homepage dependency')
                dependency = protect(dependency)
                # A surviving source file does not authorize a removed/scalar-invalid fact.
                _fact(dependency, binding['field'])
                if not _eligible(home, dependency, page, source, scopes, check_remote=False):
                    raise ValueError('homepage dependency policy narrowed')
                if not _remote(dependency):
                    result['remote_allowed'] = False
                dependencies[source] = dict(source=source, sha256=dependency['source_sha256'])
                dependencies.update({d['source']: d for d in dependency.get('homepage_dependencies', [])})
            result['homepage_dependencies'] = [dependencies[key] for key in sorted(dependencies)]
            result['homepage_scope_sha256'] = scope_stamp(store.vault_root)
        except (ValueError, KeyError, TypeError, OSError, UnicodeError, RecursionError):
            # Keep the original file and its audit history; gate its derived copy.
            result.update(trusted=False, remote_allowed=False)
        finally:
            active.discard(page)
        memo[page] = result
        return result

    return [protect(record) for record in records]


def _source_id(source, metadata):
    return metadata.get('id', 'md-' + hashlib.sha256(source.encode('utf-8')).hexdigest()[:24])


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
    result = {}
    for page, cells in pages.items():
        selected = result.setdefault(page, {})
        for item in cells if isinstance(cells, list) else ():
            if (isinstance(item, dict) and type(item.get('editable')) is bool and
                    all(isinstance(item.get(key), str) for key in ('source', 'record_id', 'field'))):
                selected[(item['source'], item['record_id'], item['field'])] = item['editable']
    return result


def _selections_text(current):
    pages = {name: [dict(source=s, record_id=r, field=f, editable=e) for (s, r, f), e in sorted(selected.items())]
             for name, selected in sorted(current.items())}
    return _json(dict(version=1, pages=pages)) + '\n'


def _save_selections(engine, current):
    atomic(Path(engine.state) / SELECTIONS, _selections_text(current))


def _select(engine, page, cells):
    """Record (or with None, forget) one page's selection; return its previous entry."""
    current = _selections(engine)
    previous = current.get(page)
    if cells is None:
        current.pop(page, None)
    else:
        current[page] = {(c['source'], c['record_id'], c['field']): c['editable'] for c in cells}
    if current.get(page) != previous:
        _save_selections(engine, current)
    return None if previous is None else [dict(source=s, record_id=r, field=f, editable=e)
                                          for (s, r, f), e in previous.items()]


def _held_pages(engine):
    """Cells of the homepages this state's index holds, read from the indexed text, not the files.
    Only a Markdown page's own record counts, and only cells bound to another indexed note
    under that note's indexed id, with names that can be stored as UTF-8."""
    with engine.store._connect() as db:
        indexed = {}
        for record_id, source in db.execute('SELECT id, source FROM markdown_sources'):
            indexed.setdefault(source, set()).add(record_id)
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
        if (record.get('workspace_homepage') is not True or record_id not in indexed.get(page, ()) or
                not isinstance(text, str) or _page_gone(engine, page)):
            continue
        selected = {}
        for match in CELL.finditer(text):
            try:
                binding = _binding(match[1])
            except ValueError:
                continue
            if not (isinstance(binding, dict) and type(binding.get('editable')) is bool and
                    all(isinstance(binding.get(key), str) for key in ('source', 'record_id', 'field'))):
                continue
            source, field = binding['source'], binding['field']
            if source == page or binding['record_id'] not in indexed.get(source, ()):
                continue
            try:
                field.encode('utf-8')
            except UnicodeError:
                continue
            selected[(source, binding['record_id'], field)] = binding['editable']
        if selected:
            pages[page] = selected
    return pages


def adopt_existing(engine):
    """Once per state, before this runtime's first scan: keep write-back for the homepages
    the index already held, which an older runtime was reconciling. Pages indexed later
    need homepage-create. Runs while no selections file exists and creates it exclusively,
    so it never repeats; an interrupted run leaves no file and repeats before the scan (on a
    volume without hard links a torn write leaves a malformed file, which selects nothing).
    Returns a warning, or None."""
    path = Path(engine.state) / SELECTIONS
    if os.path.lexists(path):
        return None
    warning = None
    try:
        pages = _held_pages(engine)
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error) as exc:
        # Fail closed: the existing pages become read-only until homepage-create is replayed.
        pages, warning = {}, 'existing homepages not adopted: ' + str(exc)
    try:
        text = _selections_text(pages).encode('utf-8')
    except (ValueError, TypeError, RecursionError) as exc:
        # A value the index held cannot be stored; never let it stop the scan. Fail closed.
        text, warning = _selections_text({}).encode('utf-8'), 'existing homepages not adopted: ' + str(exc)
    fd, temporary = tempfile.mkstemp(prefix='.beyin-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            if not hasattr(os, 'link'):  # Termux CPython has no os.link; same as a volume without hard links
                raise OSError(errno.ENOSYS, 'hard links are not available on this platform')
            os.link(temporary, path)  # Creates the complete file or fails; never replaces one.
        except FileExistsError:
            return None  # Another process adopted first, from the same pre-scan index.
        except OSError:
            # No hard links on this volume: exclusive create, then write.
            with open(path, 'xb') as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
    except FileExistsError:
        return None
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass
    return warning


def _selects_anything(engine):
    """Without reading it: False when the file is missing or holds the empty selection this
    module writes, so a vault without homepages reads nothing extra on a warm sync."""
    try:
        return os.stat(Path(engine.state) / SELECTIONS).st_size != len(_selections_text({}).encode('utf-8'))
    except OSError:
        return False


def _page_gone(engine, page):
    try:
        return not source_path(engine, page).is_file()
    except (ValueError, OSError, NoteConflict):
        return True


def _forget_gone_pages(engine):
    """A selection ends with its page file: a note later made at a deleted or renamed
    page's path is not the page the user selected. Checked against the file, not the
    index, so a selection homepage-create is still writing under the lock survives."""
    if not any(_page_gone(engine, page) for page in _selections(engine)):
        return
    with locked(engine):
        current = _selections(engine)
        kept = {page: selected for page, selected in current.items() if not _page_gone(engine, page)}
        if kept != current:
            _save_selections(engine, kept)


def _validate_request(engine, request):
    """Reject malformed and unsafe requests before sync can recover prior work."""
    if not isinstance(request, dict) or set(request) - {'source', 'expected_sha256', 'title', 'project', 'selections'}:
        raise ValueError('homepage-create requires source, expected_sha256, title/project, and selections')
    require_utf8_values(request, 'homepage-create')
    page = request.get('source')
    source_path(engine, page)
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
    keys = set()
    for selection in selections:
        if not isinstance(selection, dict) or set(selection) != {'source', 'fields'}:
            raise ValueError('each selection needs source and fields')
        source = selection['source']
        source_path(engine, source)
        if source == page:
            raise ValueError('selected source must differ from homepage')
        fields = selection['fields']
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


def create(engine, request):
    """Create or attach one explicit selection using the ordinary CAS note writer."""
    _validate_request(engine, request)
    # Index newly added ordinary notes before checking their effective identities.
    # This scan does not reconcile or edit any existing homepage.
    previous = getattr(engine, '_homepage_busy', False)
    engine._homepage_busy = True
    try:
        engine.sync()
    finally:
        engine._homepage_busy = previous
    with locked(engine):
        return _create_locked(engine, request)


def _create_locked(engine, request):
    scopes = read_project_scopes(engine.root)
    superseded = engine.store._superseded_ids()
    page = request['source']
    expected = request['expected_sha256']
    selections = request['selections']
    canonical = {key: request.get(key) for key in ('source', 'title', 'project', 'selections')}
    fingerprint = hashlib.sha256(_json(canonical).encode('utf-8')).hexdigest()
    target = engine.note_read(page)
    # The stored spelling (case, Unicode form), which sync indexes and reconcile looks up.
    # The fingerprint above keeps the request's own spelling, as older pages recorded it.
    page = target['source']
    if target['exists'] and CREATION.search(target['content']):
        matches = CREATION.findall(target['content'])
        if len(matches) != 1 or matches[0] != fingerprint:
            raise NoteConflict('homepage already has a different creation selection')
        home, _ = parse(target['content'])
        if (home.get('workspace_homepage') is not True or not _writable(home) or
                ('project' in request and
                home.get('project') != request['project'])):
            raise NoteConflict('homepage configuration changed')
        expected_cells = {(part['source'], field['field'], field['editable'])
                          for part in selections for field in part['fields']}
        actual_cells = []
        bindings, shown = {}, {}
        for match in CELL.finditer(target['content']):
            binding = _binding(match[1])
            key = (binding.get('source'), binding.get('field'), binding.get('editable'))
            actual_cells.append(key)
            bindings[key] = binding
            shown[key] = _shown(match[2])
        if (target['content'].count('<!-- beyin-field:') != len(actual_cells) or
                len(actual_cells) != len(expected_cells) or set(actual_cells) != expected_cells):
            raise NoteConflict('homepage selections changed')
        with engine.store._connect() as db:
            indexed = {row[0]: row[1] for row in db.execute('SELECT source,id FROM markdown_sources')}
        for source, field, editable in expected_cells:
            source_path(engine, source)
            if source == page or source not in indexed:
                raise NoteConflict('selected source is no longer indexed')
            current = engine.note_read(source)
            if not current['exists']:
                raise NoteConflict('selected source is missing')
            metadata, source_body = parse(current['content'])
            metadata = dict(metadata, text=source_body)
            if (_source_id(source, metadata) != indexed[source] or indexed[source] in superseded or
                    bindings[(source, field, editable)].get('record_id') != indexed[source] or
                    not _eligible(home, metadata, page, source, scopes)):
                raise NoteConflict('selected source identity or scope changed')
            value = _fact(metadata, field)
            # The next sync would write a value shown here that is neither the cell's base nor
            # the source's; this replay would make it the user's choice without the user seeing it.
            base = bindings[(source, field, editable)].get('base')
            try:
                proposed = shown[(source, field, editable)] if isinstance(base, str) else _binding(shown[(source, field, editable)])
                _display(proposed)
            except ValueError:
                raise NoteConflict(UNCONFIRMED) from None
            if not _same(proposed, base) and not _same(proposed, value):
                raise NoteConflict(UNCONFIRMED)
        # The user's own replay records a page made after this state adopted its homepages (on
        # another device that shares this vault, or a moved page put back); it is not rewritten.
        _select(engine, page, [dict(source=source, record_id=indexed[source], field=field, editable=editable)
                               for source, field, editable in expected_cells])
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
        if home.get('project') is None and request.get('project') is not None:
            home['project'] = request['project']
        if home.get('title') is None and request.get('title') is not None:
            home['title'] = request['title']
    else:
        home, body = {'title': request['title'], 'visibility': 'internal'}, ''
        if request['project'] is not None:
            home['project'] = request['project']
    home['workspace_homepage'] = True
    with engine.store._connect() as db:
        indexed = {row[0]: row[1] for row in db.execute('SELECT source,id FROM markdown_sources')}
    groups = {}
    cells = []
    for selection in selections:
        source = selection['source']
        if source == page or source not in indexed:
            raise ValueError('selected source must be a separate indexed human note')
        snapshot = engine.note_read(source)
        if not snapshot['exists']:
            raise ValueError('selected source is missing')
        metadata, source_body = parse(snapshot['content'])
        metadata = dict(metadata, text=source_body)
        record_id = _source_id(source, metadata)
        if record_id != indexed[source] or record_id in superseded or not _eligible(home, metadata, page, source, scopes):
            raise ValueError('selected source identity or scope changed')
        if source not in groups:
            relative = posixpath.relpath(source, posixpath.dirname(page) or '.')
            link = quote(relative, safe='/')
            groups[source] = ['### [' + _markdown_text(_source_title(source, metadata, source_body)) + '](' + link + ')', '']
        fields = selection['fields']
        for selected in fields:
            field, label, editable = selected['field'], selected['label'], selected['editable']
            value = _fact(metadata, field)
            cells.append(dict(source=source, record_id=record_id, field=field, editable=editable))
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
        # Keep the human body byte for byte, then append the new section. A
        # single SHA-checked anchor also handles an empty or header-only note.
        separator = newline * (0 if body.endswith(newline * 2) else 1 if body.endswith(newline) else 2)
        write = {'source': page, 'expected_sha256': expected,
                 'edits': [{'old': target['content'], 'new': new_header + body + separator + section.replace('\n', newline)}]}
    else:
        write = {'source': page, 'expected_sha256': None,
                 'content': render(home, '# ' + _markdown_text(request['title']) + '\n\n' + section)}
    # Recorded before the write, so the refresh that follows it already knows the page.
    previous = _select(engine, page, cells)
    try:
        return engine.note_edit(write)
    except BaseException as exc:
        # A write that never replaced the file selects nothing; replaying records it again.
        # When replacement already occurred (NotePartialWrite), keep the selection so the
        # homepage on disk does not silently degrade to read-only.
        if not getattr(exc, 'write_occurred', False):
            try:
                _select(engine, page, previous)
            except OSError:
                pass  # The selection is still the user's own; keep the write's error.
        raise


def _edit(engine, snapshot, old, new):
    return engine.note_edit(dict(source=snapshot['source'], expected_sha256=snapshot['sha256'],
                                 edits=[dict(old=old, new=new)]))


def _proposed(displayed, base, value):
    """The value typed into a cell, as the scalar its base is."""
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
    """Keep what this refresh could not apply; a state whose pages never had such a row stores nothing."""
    rows = {key: outcome[key][:20] for key in ('conflicts', 'warnings') if outcome[key]}
    with store._connect() as db:
        stored = db.execute('SELECT value FROM metadata WHERE key=?', (OPEN_ROWS,)).fetchone()
        if stored is None or json.loads(stored[0]) != rows:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (OPEN_ROWS, json.dumps(rows)))


def remembered_open(db):
    """The rows of remember_open, or None when no refresh by this release had one."""
    stored = db.execute('SELECT value FROM metadata WHERE key=?', (OPEN_ROWS,)).fetchone()
    return json.loads(stored[0]) if stored else None


def reconcile(engine, *, on_write=None):
    """Re-read live files for every cell; report only divergent fields for choice."""
    def live_note(source):
        snapshot = engine.note_read(source)
        if snapshot['content'] is None:
            raise NoteConflict('homepage or selected note disappeared during sync')
        return snapshot

    scopes = read_project_scopes(engine.root)
    with engine.store._connect() as db:
        # The writer emits literal ASCII field names. Keep all possible
        # escaped spellings and non-text rows on the ordinary JSON decoder.
        # The condition is that of sync's index records_homepages. Sorted here: ORDER BY rowid
        # would make SQLite read the whole table instead.
        rows = db.execute(r"""SELECT rowid, payload FROM records WHERE typeof(payload) != 'text'
                              OR instr(payload, '"workspace_homepage"') OR instr(payload, '\u00')""")
        records = [json.loads(payload) for _, payload in sorted(rows, key=lambda row: row[0])]
        pages = [record['source'] for record in records if record.get('workspace_homepage') is True]
        if pages:
            indexed = {row[0] for row in db.execute('SELECT source FROM markdown_sources')}
    result = dict(updated=0, conflicts=[], warnings=[])
    # Also when the last homepage is gone, so nothing is left at its path to inherit.
    try:
        if pages or _selects_anything(engine):
            _forget_gone_pages(engine)
    except (OSError, NoteConflict) as exc:
        result['warnings'].append(dict(reason='homepage selections not pruned: ' + str(exc)))
    if not pages:
        return result
    superseded = engine.store._superseded_ids()
    selections = _selections(engine)
    for page in pages:
        # Only a cell homepage-create recorded for this page may write its source.
        selected = selections.get(page, {})
        unselected = False
        cell_of = {}  # the source and field a warning is about, once they are read
        try:
            snapshot = live_note(page)
            home, _ = parse(snapshot['content'])
            if home.get('workspace_homepage') is not True or not _writable(home):
                continue
            text = snapshot['content']
            if text.count('<!-- beyin-field:') != len(list(CELL.finditer(text))):
                raise ValueError('ambiguous or malformed homepage field markers')
            # Ambiguous duplicate bindings fail before any write on this page.
            matches = list(CELL.finditer(text))
            keys = [_json({k: _binding(m[1]).get(k) for k in ('source', 'record_id', 'field')}) for m in matches]
            if len(keys) != len(set(keys)):
                raise ValueError('duplicate homepage field binding')
            for original in matches:
                cell_of = {}
                binding = _binding(original[1])
                field = binding['field']
                source = binding['source']
                cell_of = dict(source=source, field=field)
                if source not in indexed or source == page:
                    raise ValueError('selected source must be a separate indexed human note')
                current = live_note(source)
                metadata, body = parse(current['content'])
                if (_source_id(source, metadata) != binding['record_id'] or binding['record_id'] in superseded or
                        not _eligible(home, dict(metadata, text=body), page, source, scopes)):
                    raise ValueError('selected source identity or scope changed')
                value = _fact(metadata, field)
                base = binding['base']
                _display(base)
                displayed = _shown(original[2])
                allowed = selected.get((source, binding['record_id'], field))
                try:
                    proposed = _proposed(displayed, base, value)
                    _display(proposed)
                    grouped = re.compile(r'-?[1-9][0-9]{0,2}\.[0-9]{3}')
                    if type(base) in (int, float) and grouped.fullmatch(displayed.strip()) and not grouped.fullmatch(_display(base)):
                        raise ValueError('18.500 is eighteen thousand in Turkish, not 18.5')
                except ValueError:
                    # One mistyped value ("4,5") must not hold back the page's other facts.
                    if allowed is None:
                        unselected = True
                    else:
                        result['conflicts'].append(dict(homepage=page, source=source, field=field,
                            reason='invalid_value' if allowed and binding.get('editable') is True else 'read_only_field',
                            source_value=value, homepage_value=displayed))
                    continue
                local_changed = not _same(proposed, base)
                remote_changed = not _same(value, base)
                if local_changed and allowed is None and not _same(proposed, value):
                    # A read-only projection: the page's own markers are not the user's selection.
                    unselected = True
                    continue
                if local_changed and not _same(proposed, value) and (
                        binding.get('editable') is not True or allowed is False):
                    result['conflicts'].append(dict(homepage=page, source=source, field=field,
                        reason='read_only_field', source_value=value, homepage_value=proposed))
                    continue
                if local_changed and remote_changed and not _same(proposed, value):
                    result['conflicts'].append(dict(homepage=page, source=source, field=field,
                        reason='choose_value', base=base, source_value=value, homepage_value=proposed))
                    continue
                if local_changed and not _same(proposed, value):
                    metadata['facts'][field[6:]] = proposed
                    # Keep body and unrelated facts; use the existing CAS writer and backup. The whole
                    # note is the anchor: a body may show the same front matter again as an example.
                    written = _edit(engine, current, current['content'],
                                    rewrite_header(current['content'], body, metadata) + body)
                    if on_write:
                        on_write(written)
                    value = proposed
                updated = _cell(dict(binding, base=value), value)
                if updated != original[0]:
                    latest = live_note(page)
                    latest_home, _ = parse(latest['content'])
                    if latest_home != home:
                        raise NoteConflict('homepage configuration changed; rerun sync')
                    # Latest personal text is never part of this exact anchor.
                    written = _edit(engine, latest, original[0], updated)
                    if on_write:
                        on_write(written)
                    result['updated'] += 1
            if unselected:
                result['warnings'].append(dict(homepage=page, reason=UNSELECTED))
        except (ValueError, KeyError, TypeError, OSError, NoteConflict) as exc:
            result['warnings'].append(dict(homepage=page, **cell_of, reason=str(exc)))
    return result
