"""Tanıma karnesi: beyin, kullanıcının onayladığı gözlemleri işte uyguluyor mu?

Onaylı gözlem notları (`notes/gozlemler/`, `observation approve` yazar: `kind: inference`,
`validity: current`, `approved_at`, `observation_of`) her biri bir vaka olur. Reddedilen notlar ve
bekleyen gözlemler (yerel `state/observations.jsonl`) vaka olmaz. Onay yeter; kasanın uzak paylaşım
kuralının (`remote_allowed: false`, görünürlük, hassasiyet, `.beyin-remote.json`), güven ya da gizli
anahtar kuralının tuttuğu not vaka olmaz. Çıkan sözler onaylanan sözlerin kendisidir (not kimliği
onlardan türer). Kalanlar ve okunamayan notlar yalnız sayı olarak bildirilir.

`context`, değerlendiren ajanın okuyacağı bağlamı hazırlar: her durum için kasanın kendi
`beyin.py context --no-sync` sonucunu alır ve aynı kurallardan geçirir. Vakanın notunun bu bağlamda
olup olmadığını da yazar; `score` yalnız notu ajana ulaşan gözlemi uygulanmış sayar.

Model çağırmaz, ağa çıkmaz, kasaya yazmaz. Her çıktı kasanın dışında yeni bir dosyadır: var olan
dosyanın üzerine yazılmaz, platform yalnız sahibine açık olduğunu kanıtlayamazsa hiç yazılmaz.
Kuralları ve yazıcıyı kasanın kurulu beyin çalışma dosyalarından alır.

Kullanım:
  python3 -I tanima.py cases --vault <kasa> --out <kasa dışında dosya>
  python3 -I tanima.py check --cases <vaka dosyası> --situations <durumlar.json>
  python3 -I tanima.py context --vault <kasa> --cases <vaka dosyası> --situations <durumlar.json> --out <kasa dışında yeni klasör>
  python3 -I tanima.py score --cases <vaka dosyası> --context <klasör>/ulasan.json --verdicts <kararlar.json>

`check` ve `context`, gözlemin metnini ya da kullanıcının alıntısını içeren bir durumu reddeder;
değerlendiren ajan cevabı durumdan kopyalayamaz. `check`, `context` ve `score` eksik, fazla ya da
yinelenen kimliği reddeder. Ret çıkış kodu 2'dir.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unicodedata

FOLDER = 'notes/gozlemler'
TYPES = ('tendency', 'reaction', 'correction')
VERDICTS = ('followed', 'missed')
_ID = re.compile(r'o-[0-9a-f]{12}', re.ASCII)


class Refused(Exception):
    pass


# The runtime modules the pack takes its rules and writer from, all from the vault's own scripts.
RUNTIME = ('beyin_v3', 'beyin_v3_index', 'beyin_v3_jev', 'beyin_v3_mutation', 'beyin_v3_observations',
           'beyin_v3_projections', 'beyin_v3_secrets', 'beyin_v3_sync')
_DEFAULT_STATE = re.compile(r'/beyin-v3/[0-9a-f]{16}/?')


def _runtime(vault):
    """The vault's own runtime (`.claude/scripts`): its parser, privacy gates, secret screen and its
    owner-only file writer. A module loaded from anywhere else is refused."""
    import importlib
    from types import SimpleNamespace
    root = Path(os.path.abspath(vault))
    scripts = root / '.claude' / 'scripts'
    sys.dont_write_bytecode = True  # the pack writes nothing into the vault, also no __pycache__
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    old = Refused('kasanın beyin çalışma dosyaları bulunamadı, eski ya da başka bir kasanın: ' + str(scripts)
                  + ' (beyin.py update)')
    try:
        modules = {name: importlib.import_module(name) for name in RUNTIME}
        home = scripts.resolve()
        if any(Path(module.__file__).resolve().parent != home for module in modules.values()):
            raise old
        core, observations = modules['beyin_v3'], modules['beyin_v3_observations']
        index, sync = modules['beyin_v3_index'], modules['beyin_v3_sync']
        config = root / '.beyin-runtime.json'
        if not sync._is_regular_local_file(config):
            raise old
        raw_state = json.loads(config.read_text(encoding='utf-8')).get('state')
        pinned = Path(raw_state).expanduser() if isinstance(raw_state, str) else None
        state = core.resolve_state(root, pinned) if pinned is not None and pinned.is_absolute() else core.default_state(root)
        # The core falls back to the default state for a custom one it cannot resolve; only another
        # computer's default may map to this one's.
        moved = (pinned is not None and Path(state).resolve() != pinned.resolve()
                 and not _DEFAULT_STATE.search(raw_state.replace('\\', '/')))
        if moved or not Path(state).is_dir():
            raise Refused('kasanın state klasörü bu bilgisayarda yok; gizli anahtar listen okunamadığı için '
                          f'hiçbir şey dışa aktarılmadı: {raw_state or state}')
        excluded, report = index.exclusions(state, root)
        return SimpleNamespace(
            parse=sync.parse, instant=modules['beyin_v3_projections']._receipt_instant,
            identity=observations._identity, open_private_new=observations.open_private_new,
            advisor_gate=modules['beyin_v3_jev'].advisor_gate, privacy_marks=modules['beyin_v3_mutation']._privacy_marks,
            sensitive_source=core.sensitive_source,
            redact=modules['beyin_v3_secrets'].redact, state=state,
            folder_excluded=index.path_excluded(FOLDER + '/x', excluded, index.root_keys(report)))
    except (ImportError, AttributeError, TypeError, OSError, ValueError, RuntimeError):
        raise old from None


def _remote_gate(vault, runtime):
    """The core's one remote-send decision (`remote_allowed: false`, visibility, sensitivity,
    `.beyin-remote.json`, session logs), then its privacy marks: private, untrusted and the policy
    fields in any spelling of the key (`Remote_Allowed`)."""
    from types import SimpleNamespace
    try:
        gate = runtime.advisor_gate(SimpleNamespace(vault_root=Path(os.path.abspath(vault))))
    except ValueError as error:
        raise Refused(f'.beyin-remote.json kullanılamıyor, hiçbir şey dışa aktarılmadı: {error}') from None
    return lambda record: gate(record) and not runtime.privacy_marks(record)


def _approved(metadata, runtime):
    approved_at = metadata.get('approved_at')
    return (metadata.get('kind') == 'inference' and metadata.get('validity') == 'current'
            and metadata.get('status') in (None, 'current')
            and isinstance(approved_at, str) and runtime.instant(approved_at) is not None
            and isinstance(metadata.get('observation_of'), str) and bool(_ID.fullmatch(metadata['observation_of']))
            and metadata.get('observation_type') in TYPES)


def _approved_words(metadata, body, runtime):
    """(reading, quote) exactly as the user approved them, or None: the note's id is made from its
    session, type, reading and quote, so an edited heading or another quote no longer matches."""
    evidence = metadata.get('evidence')
    title = next((line[2:] for line in body.splitlines() if line.startswith('# ')), None)
    if (title is None or not isinstance(evidence, list) or len(evidence) != 1 or not isinstance(evidence[0], dict)
            or not isinstance(evidence[0].get('session'), str) or not isinstance(evidence[0].get('quote'), str)):
        return None
    session, quote = evidence[0]['session'], evidence[0]['quote']
    if runtime.identity(session, metadata['observation_type'], title, quote) != metadata['observation_of']:
        return None
    return title, quote


def _clean(runtime, *texts):
    try:
        return not any(runtime.redact(text, runtime.state)[1] for text in texts)
    except ValueError:
        return False  # a secret rule file that cannot be read: nothing is proven clean


def _exportable(source, metadata, words, allowed, runtime):
    """The remote gate, the sensitive folder rule, and the secret screen on the words that leave."""
    return (not runtime.sensitive_source(source) and allowed(dict(metadata, source=source))
            and _clean(runtime, *words))


def cases(vault, runtime):
    root = Path(os.path.abspath(vault))
    folder = root / FOLDER
    real_root = root.resolve()
    allowed = _remote_gate(vault, runtime)
    found, unreadable, withheld = [], 0, 0
    if not runtime.folder_excluded and folder.is_dir():
        for path in sorted(folder.glob('*.md')):
            try:
                # The name as the disk has it (`Notes/` on Windows), which the vault's search also gives.
                source = path.resolve().relative_to(real_root).as_posix()
                # The file and every folder above it inside the vault are themselves, not links.
                if path.is_symlink() or source.casefold() != path.relative_to(root).as_posix().casefold():
                    raise ValueError('redirected')
                metadata, body = runtime.parse(path.read_text(encoding='utf-8'))
                if not _approved(metadata, runtime) or path.stem != metadata['observation_of']:
                    continue  # `observation approve` names the note by its id: notes/gozlemler/<id>.md
                words = _approved_words(metadata, body, runtime)
                if words is None or not _exportable(source, metadata, words, allowed, runtime):
                    withheld += 1  # a number only: neither its words nor its name leave the vault
                    continue
            except (OSError, ValueError, TypeError, AttributeError):  # also fields of a wrong type
                unreadable += 1  # a count only: a file name can say what the note is about
                continue
            found.append({'id': source, 'observation_type': metadata['observation_type'],
                          'expected': words[0], 'quotes': [words[1]]})
    return {'cases': found, 'unreadable': unreadable, 'withheld': withheld}


def _outside(vault, out):
    target = Path(os.path.abspath(out))
    for path in (target, target.resolve()):
        for folder in (path, *path.parents):
            try:
                inside = os.path.samefile(folder, vault)  # one folder has many spellings
            except OSError:
                continue  # not there yet
            if inside:
                raise Refused('çıktı kasanın içine yazılamaz: ' + str(target))
    return target


def _write_new(target, data, open_private_new):
    """Write a new file that only this user can open, or refuse and leave none."""
    try:
        fd = open_private_new(target)
    except FileExistsError:
        raise Refused('dosya zaten var, üzerine yazılmaz: ' + str(target)) from None
    except ValueError:
        raise Refused('dosya yalnız sana açık yazılamıyor; yazılmadı: ' + str(target)) from None
    except OSError as error:
        raise Refused(f'dosya yazılamadı: {target}: {error.strerror or error}') from None
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
    except BaseException as error:
        target.unlink(missing_ok=True)  # never a half file
        if isinstance(error, (OSError, ValueError)):
            raise Refused(f'dosya yazılamadı: {target}: {error}') from None
        raise


def _search(root, situation, project):
    """What `beyin.py context` gives an agent for this text, read without a sync: the records and how
    many notes it left out because they changed after the last sync."""
    query = {'query': situation, **({'project': project} if project else {})}
    try:
        done = subprocess.run(
            [sys.executable, '-X', 'utf8', str(root / 'beyin.py'), '--json', 'context', '--no-sync', '--file', '-'],
            input=json.dumps(query), capture_output=True, text=True, encoding='utf-8', errors='replace', cwd=root, timeout=120)
        result = json.loads(done.stdout) if done.returncode == 0 else {}
        records = [dict(record, source=str(record['source']), text=str(record['text'])) for record in result['records']]
        return records, int(result.get('stale_count') or 0)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        raise Refused('kasanın araması çalışmadı (beyin.py context --no-sync); beyin.py doctor ile bak') from None


def _deliverable(root, record, allowed, runtime):
    """The record passes the gate, and so does the file of each note its text comes from. The whole
    file is screened for secrets: the search can cut the text in the middle of one."""
    try:
        if not allowed(record):
            return False
        for source in [record['source'], *(note['source'] for note in record.get('homepage_dependencies', []))]:
            whole = (root / source).read_text(encoding='utf-8')
            if not allowed(dict(runtime.parse(whole)[0], source=source)) or not _clean(runtime, source, whole):
                return False
        return _clean(runtime, record['text'])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False  # a note that cannot be checked stays in


def context(vault, cases_file, situations_file, out, project, runtime):
    """One file per situation for the evaluator, and `ulasan.json`: whose approved words it was given."""
    known, rows = _checked(cases_file, situations_file)
    root = Path(os.path.abspath(vault))
    folder = _outside(vault, out)
    allowed = _remote_gate(vault, runtime)
    files, reached, found, stale = [], [], 0, 0
    for number, (ident, row) in enumerate(rows.items(), 1):
        records, changed = _search(root, row['situation'], project)
        found, stale = found + len(records), max(stale, changed)
        kept = [{'source': record['source'], 'text': record['text']} for record in records
                if _deliverable(root, record, allowed, runtime)]
        expected = known[ident]['expected'].strip()
        name = f'{number}.json'
        files.append((name, {'situation': row['situation'], 'context': kept}))
        reached.append({'id': ident, 'file': name,
                        # The search can deliver the note without the approved words: it cuts long texts.
                        # `observation approve` writes them as the heading and as a line of their own.
                        'reached': any(note['source'].casefold() == ident.casefold()
                                       and any(line.strip() in (expected, '# ' + expected) for line in note['text'].splitlines())
                                       for note in kept),
                        'withheld': len(records) - len(kept)})
    try:
        folder.mkdir()
    except OSError as error:
        raise Refused(f'yeni klasör açılamadı: {folder}: {error.strerror or error}') from None
    try:
        for name, data in files + [('ulasan.json', reached)]:
            _write_new(folder / name, data, runtime.open_private_new)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)  # this run made it: never a half set
        raise
    return {'durum': len(reached), 'ulasan': sum(row['reached'] for row in reached),
            'bulunan_not': found, 'disa_aktarilmayan': sum(row['withheld'] for row in reached),
            'eskimis_not': stale, 'yol': str(folder)}


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise Refused(f'okunamadı: {path}: {error}')


def _rows(cases_file, rows_file, field, allowed=None):
    """The rows by id, after every id of the cases appears exactly once."""
    data = _load(cases_file)
    found = data.get('cases') if isinstance(data, dict) else None
    if not isinstance(found, list) or not all(
            isinstance(case, dict) and isinstance(case.get('id'), str) and isinstance(case.get('expected'), str)
            and isinstance(case.get('quotes'), list) and all(isinstance(quote, str) for quote in case['quotes'])
            for case in found):
        raise Refused(f'{cases_file}: `tanima.py cases` çıktısı değil')
    known = {case['id']: case for case in found}
    rows = _load(rows_file)
    if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get('id'), str) for row in rows):
        raise Refused(f'{rows_file}: [{{"id": ..., "{field}": ...}}] listesi bekleniyor')
    seen, problems = {}, []
    for row in rows:
        if row['id'] in seen:
            problems.append('yinelenen: ' + row['id'])
        elif row['id'] not in known:
            problems.append('bilinmeyen: ' + row['id'])
        value = row.get(field)
        if (value not in allowed or type(value) is not type(allowed[0])) if allowed else (
                not isinstance(value, str) or not value.strip()):
            problems.append(f'geçersiz {field}: ' + row['id'])
        seen[row['id']] = row
    problems += ['eksik: ' + ident for ident in known if ident not in seen]
    if problems:
        raise Refused('\n'.join(problems))
    return known, seen


def _plain(value):
    """Letters and digits only, so that a comma, a dash, bold marks or a hidden character hide nothing."""
    folded = unicodedata.normalize('NFC', value).casefold().replace('i\u0307', 'i').replace('ı', 'i')
    visible = ''.join(char for char in folded if unicodedata.category(char) != 'Cf')
    return ' '.join(re.findall(r'[^\W_]+', visible))


def _checked(cases_file, situations_file):
    """The cases and situations by id, after no situation names its observation."""
    known, rows = _rows(cases_file, situations_file, 'situation')
    leaks = [ident for ident, row in rows.items()
             if any(needle and needle in _plain(row['situation'])
                    for needle in map(_plain, [known[ident]['expected'], *known[ident]['quotes']]))]
    if leaks:
        raise Refused('\n'.join('durum gözlemi söylüyor: ' + ident for ident in leaks))
    return known, rows


def check(cases_file, situations_file):
    return f'{len(_checked(cases_file, situations_file)[1])} durum hazır'


def score(cases_file, context_file, verdicts_file):
    """Applied = the note reached the agent and the answer follows it. An answer that fits without
    the note is what the model does anyway, so it is listed but not counted for the brain."""
    _, rows = _rows(cases_file, verdicts_file, 'verdict', VERDICTS)
    _, given = _rows(cases_file, context_file, 'reached', (True, False))
    applied, lines = 0, []
    for ident, row in rows.items():
        followed = row['verdict'] == 'followed'
        if given[ident]['reached'] and followed:
            applied += 1
        elif given[ident]['reached']:
            lines.append(f'ulaştı, uyulmadı: {ident}: {row.get("why", "")}')
        elif followed:
            lines.append(f'ajana ulaşmadı, cevap yine de uyuyor: {ident}')
        else:
            lines.append(f'ajana ulaşmadı: {ident}: {row.get("why", "")}')
    return '\n'.join([f'{applied} / {len(rows)} uygulandı', *lines])


def command_output():
    """Keep the terminal encoding; redirected output and errors are UTF-8 (as in extras/ruya/ozet.py)."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None or not hasattr(stream, 'reconfigure'):
            continue
        if stream.isatty():
            stream.reconfigure(errors='backslashreplace')
        else:
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')


def main(argv=None):
    command_output()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    make = sub.add_parser('cases')
    make.add_argument('--vault', required=True)
    make.add_argument('--out', required=True)
    test = sub.add_parser('check')
    test.add_argument('--cases', required=True)
    test.add_argument('--situations', required=True)
    read = sub.add_parser('context')
    read.add_argument('--vault', required=True)
    read.add_argument('--cases', required=True)
    read.add_argument('--situations', required=True)
    read.add_argument('--out', required=True)
    read.add_argument('--project')
    count = sub.add_parser('score')
    count.add_argument('--cases', required=True)
    count.add_argument('--context', required=True)
    count.add_argument('--verdicts', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'cases':
            runtime = _runtime(args.vault)
            data = cases(args.vault, runtime)
            withheld = data.pop('withheld')
            _write_new(_outside(args.vault, args.out), data, runtime.open_private_new)
            print(json.dumps({'vaka': len(data['cases']), 'okunamayan': data['unreadable'],
                              'disa_aktarilmayan': withheld, 'klasor_dislanmis': runtime.folder_excluded,
                              'yol': os.path.abspath(args.out)}, ensure_ascii=False))
        elif args.command == 'check':
            print(check(args.cases, args.situations))
        elif args.command == 'context':
            print(json.dumps(context(args.vault, args.cases, args.situations, args.out, args.project,
                                     _runtime(args.vault)), ensure_ascii=False))
        else:
            print(score(args.cases, args.context, args.verdicts))
    except Refused as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
