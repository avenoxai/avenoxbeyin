"""Tanıma karnesi: beyin, kullanıcının onayladığı gözlemleri işte uyguluyor mu?

Onaylı gözlem notları (`notes/gozlemler/`, `observation approve` yazar: `kind: inference`,
`validity: current`, `approved_at`, `observation_of`) her biri bir vaka olur. Reddedilen notlar ve
bekleyen gözlemler (yerel `state/observations.jsonl`) vaka olmaz. Model çağırmaz, ağa çıkmaz,
kasaya yazmaz. Vaka dosyası kasanın dışına, yalnız sahibine açık (0600) yazılır.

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


def cases(vault):
    vault = Path(vault)
    folder = vault / FOLDER
    found, unreadable = [], []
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
            title = next((line[2:].strip() for line in body if line.startswith('# ')), '')
            if not title:
                unreadable.append(source)
                continue
            quotes = [item['quote'] for item in metadata.get('evidence') or []
                      if isinstance(item, dict) and isinstance(item.get('quote'), str)]
            found.append({'id': source, 'observation_type': metadata['observation_type'],
                          'expected': title, 'quotes': quotes})
    return {'cases': found, 'unreadable': unreadable}


def _write_outside(vault, out, data):
    target = Path(os.path.abspath(out))
    root = Path(os.path.abspath(vault))
    for candidate in (target, target.resolve()):
        if candidate == root or root in candidate.parents or root.resolve() in candidate.parents:
            raise Refused('vaka dosyası kasanın içine yazılamaz: ' + str(target))
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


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
            data = cases(args.vault)
            _write_outside(args.vault, args.out, data)
            print(json.dumps({'vaka': len(data['cases']), 'okunamayan': data['unreadable'],
                              'yol': os.path.abspath(args.out)}, ensure_ascii=False))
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
