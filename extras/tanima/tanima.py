"""Tanıma karnesi: beyin, kullanıcının onayladığı gözlemleri işte uyguluyor mu?

Onaylı gözlem notları (`notes/gozlemler/`, `observation approve` yazar: `kind: inference`,
`validity: current`, `approved_at`, `observation_of`) her biri bir vaka olur. Reddedilen notlar ve
bekleyen gözlemler (yerel `state/observations.jsonl`) vaka olmaz. Onaylı bir not da yalnız kasanın kendi
gizlilik kuralları izin verirse vaka olur (görünürlük, `remote_allowed`, hassasiyet, güven); kalanlar
yalnız sayı olarak bildirilir. Model çağırmaz, ağa çıkmaz, kasaya yazmaz. Vaka dosyası kasanın dışında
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

FOLDER = 'notes/gozlemler'
TYPES = ('tendency', 'reaction', 'correction')
VERDICTS = ('followed', 'missed')
_ID = re.compile(r'o-[0-9a-f]{12}', re.ASCII)


class Refused(Exception):
    pass


def _note(text):
    """(metadata, body) of a note with JSON frontmatter, the form note_create writes."""
    lines = text.lstrip('﻿').replace('\r\n', '\n').split('\n')
    if not lines or lines[0].strip() != '---':
        raise ValueError('no frontmatter')
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        raise ValueError('unterminated frontmatter')
    metadata = json.loads('\n'.join(lines[1:end]))
    if not isinstance(metadata, dict):
        raise ValueError('frontmatter must be an object')
    return metadata, lines[end + 1:]


def _approved(metadata):
    return (metadata.get('kind') == 'inference' and metadata.get('validity') == 'current'
            and metadata.get('status') != 'rejected' and isinstance(metadata.get('approved_at'), str)
            and isinstance(metadata.get('observation_of'), str) and bool(_ID.fullmatch(metadata['observation_of']))
            and metadata.get('observation_type') in TYPES)


def _runtime(vault):
    """The vault's own runtime (`.claude/scripts`): its privacy gates and its owner-only file writer."""
    scripts = Path(os.path.abspath(vault)) / '.claude' / 'scripts'
    sys.dont_write_bytecode = True  # the pack writes nothing into the vault, also no __pycache__
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    try:
        from beyin_v3 import sensitive_source
        from beyin_v3_jev import remote_allowed
        from beyin_v3_observations import open_private_new
    except ImportError:
        raise Refused('kasanın beyin çalışma dosyaları bulunamadı ya da bu paket için eski: ' + str(scripts)
                      + ' (beyin.py update)') from None

    def exportable(source, metadata):
        """The rules every outgoing record passes: visibility (with private aliases and tags),
        remote_allowed, sensitivity (remote_allowed of Jev), and the trust gates of retrieval."""
        record = dict(metadata, source=source)
        return (not sensitive_source(source) and remote_allowed(record)
                and record.get('trust') != 'untrusted' and record.get('trusted') is not False
                and record.get('status') != 'untrusted' and record.get('kind') != 'untrusted')

    return exportable, open_private_new


def cases(vault, exportable):
    vault = Path(vault)
    folder = vault / FOLDER
    found, unreadable, withheld = [], [], 0
    if folder.is_dir() and not folder.is_symlink():
        for path in sorted(folder.glob('*.md')):
            source = path.relative_to(vault).as_posix()
            try:
                if path.is_symlink():
                    raise ValueError('link')
                metadata, body = _note(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                unreadable.append(source)
                continue
            if not _approved(metadata) or path.stem != metadata['observation_of']:
                continue  # `observation approve` names the note by its id: notes/gozlemler/<id>.md
            if not exportable(source, metadata):
                withheld += 1  # a number only: neither its words nor its name leave the vault
                continue
            title = next((line[2:].strip() for line in body if line.startswith('# ')), '')
            if not title:
                unreadable.append(source)
                continue
            quotes = [item['quote'] for item in metadata.get('evidence') or []
                      if isinstance(item, dict) and isinstance(item.get('quote'), str)]
            found.append({'id': source, 'observation_type': metadata['observation_type'],
                          'expected': title, 'quotes': quotes})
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
    return ' '.join(value.casefold().split())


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
            exportable, open_private_new = _runtime(args.vault)
            data = cases(args.vault, exportable)
            withheld = data.pop('withheld')
            _write_outside(args.vault, args.out, data, open_private_new)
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
