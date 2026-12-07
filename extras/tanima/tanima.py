"""Tanıma karnesi: beyin, kullanıcının onayladığı gözlemleri işte uyguluyor mu?

Onaylı gözlem notları (`notes/gozlemler/`, `observation approve` yazar: `kind: inference`,
`validity: current`, `approved_at`, `observation_of`) her biri bir vaka olur. Reddedilen notlar ve
bekleyen gözlemler (yerel `state/observations.jsonl`) vaka olmaz. Onaylı bir not yalnız kullanıcı onu
açıkça dışa açtıysa (`remote_allowed: true`) ve kasanın kendi gizlilik kuralları izin verirse vaka
olur (görünürlük, hassasiyet, güven, gizli anahtar); çıkan sözler onaylanan sözlerin kendisidir (not
kimliği onlardan türer). Kalanlar ve okunamayan notlar yalnız sayı olarak bildirilir. Model çağırmaz, ağa çıkmaz, kasaya yazmaz. Vaka dosyası kasanın dışında
yeni bir dosyadır: var olan dosyanın üzerine yazılmaz, platform yalnız sahibine açık olduğunu
kanıtlayamazsa hiç yazılmaz. Kuralları ve yazıcıyı kasanın kurulu beyin çalışma dosyalarından alır.

Kullanım:
  python3 -I tanima.py cases --vault <kasa> --out <kasa dışında dosya>
  python3 -I tanima.py check --cases <vaka dosyası> --situations <durumlar.json>
  python3 -I tanima.py score --cases <vaka dosyası> --verdicts <kararlar.json>

`check`, gözlemin metnini ya da kullanıcının alıntısını içeren bir durumu reddeder; değerlendiren
ajan cevabı durumdan kopyalayamaz. `check` ve `score` eksik, fazla ya da yinelenen kimliği reddeder.
Ret çıkış kodu 2'dir.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import unicodedata

FOLDER = 'notes/gozlemler'
TYPES = ('tendency', 'reaction', 'correction')
VERDICTS = ('followed', 'missed')
_ID = re.compile(r'o-[0-9a-f]{12}', re.ASCII)


class Refused(Exception):
    pass


# The runtime modules the pack takes its rules and writer from, all from the vault's own scripts.
RUNTIME = ('beyin_v3', 'beyin_v3_index', 'beyin_v3_jev', 'beyin_v3_observations', 'beyin_v3_projections',
           'beyin_v3_secrets', 'beyin_v3_sync')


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
        excluded, _ = index.exclusions(state, root)
        return SimpleNamespace(
            parse=sync.parse, instant=modules['beyin_v3_projections']._receipt_instant,
            identity=observations._identity, open_private_new=observations.open_private_new,
            remote_allowed=modules['beyin_v3_jev'].remote_allowed, sensitive_source=core.sensitive_source,
            untrusted=core._untrusted,
            redact=modules['beyin_v3_secrets'].redact, state=state,
            folder_excluded=any(index.dir_key(part) in excluded for part in Path(FOLDER).parts))
    except (ImportError, AttributeError, TypeError, OSError, ValueError):
        raise old from None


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


def _exportable(source, metadata, words, runtime):
    """The user's explicit permission (`remote_allowed: true`), then the rules every outgoing record
    passes: visibility with private aliases and tags, sensitivity (Jev's remote_allowed), the trust
    gates of retrieval, the sensitive folder rule, and the secret screen on the words that leave."""
    record = dict(metadata, source=source)
    if (metadata.get('remote_allowed') is not True or runtime.sensitive_source(source)
            or not runtime.remote_allowed(record) or runtime.untrusted(record)):
        return False
    try:
        return not any(runtime.redact(value, runtime.state)[1] for value in words)
    except ValueError:
        return False  # a secret rule file that cannot be read: nothing is proven clean


def cases(vault, runtime):
    root = Path(os.path.abspath(vault))
    folder = root / FOLDER
    real_root = root.resolve()
    found, unreadable, withheld = [], 0, 0
    if not runtime.folder_excluded and folder.is_dir():
        for path in sorted(folder.glob('*.md')):
            source = path.relative_to(root).as_posix()
            try:
                # The file and every folder above it inside the vault are themselves, not links.
                if path.is_symlink() or path.resolve().relative_to(real_root).as_posix() != source:
                    raise ValueError('redirected')
                metadata, body = runtime.parse(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                unreadable += 1  # a count only: a file name can say what the note is about
                continue
            if not _approved(metadata, runtime) or path.stem != metadata['observation_of']:
                continue  # `observation approve` names the note by its id: notes/gozlemler/<id>.md
            words = _approved_words(metadata, body, runtime)
            if words is None or not _exportable(source, metadata, words, runtime):
                withheld += 1  # a number only: neither its words nor its name leave the vault
                continue
            found.append({'id': source, 'observation_type': metadata['observation_type'],
                          'expected': words[0], 'quotes': [words[1]]})
    return {'cases': found, 'unreadable': unreadable, 'withheld': withheld}


def _write_outside(vault, out, data, open_private_new):
    """Write a new file outside the vault that only this user can open, or refuse and leave none."""
    target = Path(os.path.abspath(out))
    root = Path(os.path.abspath(vault))
    for candidate in (target, target.resolve()):
        if candidate == root or root in candidate.parents or root.resolve() in candidate.parents:
            raise Refused('vaka dosyası kasanın içine yazılamaz: ' + str(target))
    try:
        fd = open_private_new(target)
    except FileExistsError:
        raise Refused('vaka dosyası zaten var, üzerine yazılmaz: ' + str(target)) from None
    except ValueError:
        raise Refused('vaka dosyası yalnız sana açık yazılamıyor; yazılmadı: ' + str(target)) from None
    except OSError as error:
        raise Refused(f'vaka dosyası yazılamadı: {target}: {error.strerror or error}') from None
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
    except BaseException:
        target.unlink(missing_ok=True)  # never a half case file
        raise


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise Refused(f'okunamadı: {path}: {error}')


def _rows(cases_file, rows_file, field, allowed=None):
    """The rows by id, after every id of the cases appears exactly once."""
    known = {case['id']: case for case in _load(cases_file)['cases']}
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
        if not isinstance(value, str) or not value.strip() or (allowed and value not in allowed):
            problems.append(f'geçersiz {field}: ' + row['id'])
        seen[row['id']] = row
    problems += ['eksik: ' + ident for ident in known if ident not in seen]
    if problems:
        raise Refused('\n'.join(problems))
    return known, seen


def _plain(value):
    folded = unicodedata.normalize('NFC', value).casefold().replace('i\u0307', 'i').replace('ı', 'i')
    return ' '.join(folded.split())


def check(cases_file, situations_file):
    known, rows = _rows(cases_file, situations_file, 'situation')
    leaks = [ident for ident, row in rows.items()
             if any(needle and needle in _plain(row['situation'])
                    for needle in map(_plain, [known[ident]['expected'], *known[ident]['quotes']]))]
    if leaks:
        raise Refused('\n'.join('durum gözlemi söylüyor: ' + ident for ident in leaks))
    return f'{len(rows)} durum hazır'


def score(cases_file, verdicts_file):
    _, rows = _rows(cases_file, verdicts_file, 'verdict', VERDICTS)
    missed = [row for row in rows.values() if row['verdict'] == 'missed']
    lines = [f'{len(rows) - len(missed)} / {len(rows)} uygulandı']
    lines += [f'kaçan: {row["id"]}: {row.get("why", "")}' for row in missed]
    return '\n'.join(lines)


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
    count = sub.add_parser('score')
    count.add_argument('--cases', required=True)
    count.add_argument('--verdicts', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'cases':
            runtime = _runtime(args.vault)
            data = cases(args.vault, runtime)
            withheld = data.pop('withheld')
            _write_outside(args.vault, args.out, data, runtime.open_private_new)
            print(json.dumps({'vaka': len(data['cases']), 'okunamayan': data['unreadable'],
                              'disa_aktarilmayan': withheld, 'yol': os.path.abspath(args.out)}, ensure_ascii=False))
        elif args.command == 'check':
            print(check(args.cases, args.situations))
        else:
            print(score(args.cases, args.verdicts))
    except Refused as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
