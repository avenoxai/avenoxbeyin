#!/usr/bin/env python3
"""Eski notlarını kasaya taşır: Notion, Google Keep, düz metin klasörü, ChatGPT ve Claude sohbetleri.

    python3 aktar.py ARSIV --vault ~/Beynim           yalnız ne geleceğini gösterir
    python3 aktar.py ARSIV --vault ~/Beynim --yaz     Eski Notlar klasörüne yazar

Arşivi değiştirmez, internete bağlanmaz. Geri almak için oluşan klasörü sil.
"""
import argparse
import csv
import datetime
import io
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
import zipfile
import zlib

LIMIT = 1 << 30           # açılmış hali bundan büyük tek dosya okunmaz
CHAT_FILE = 150_000       # bir sohbet dosyasının yaklaşık en büyük boyu, harf
NOTION_ID = re.compile(r' [0-9a-f]{32}(?=_all\b|\.|/|$)')
NOTION_LINK = re.compile(r'%20[0-9a-f]{32}(?=[./)#])')
FORBIDDEN = {'con', 'prn', 'aux', 'nul', *(f'{n}{i}' for n in ('com', 'lpt') for i in range(1, 10))}


def archive_files(data, nested=False):
    with zipfile.ZipFile(data) as archive:
        for entry in archive.infolist():
            if entry.is_dir() or entry.file_size > LIMIT:
                continue
            if entry.filename.lower().endswith('.zip'):
                if not nested:  # Notion dışa aktarımı zip içinde zip verir
                    yield from archive_files(io.BytesIO(archive.read(entry)), True)
            elif entry.filename.lower().endswith(('.json', '.md', '.txt', '.csv')):
                name = entry.filename
                if not entry.flag_bits & 0x800:  # bazı araçlar UTF-8 adı işaretlemeden yazar
                    try:
                        name = name.encode('cp437').decode('utf-8')
                    except ValueError:
                        pass
                name = name.replace('\\', '/')
                if not any(part.startswith('.') and part.strip('.') or part == '__MACOSX' for part in name.split('/')):
                    yield name, archive.read(entry)


def source_files(path):
    """(ad, içerik) çiftleri. Bağlantılar ve gizli klasörler izlenmez."""
    if path.is_file():
        if zipfile.is_zipfile(path):
            yield from archive_files(path)
        else:
            yield path.name, path.read_bytes()
        return
    for folder, folders, names in os.walk(path):
        folders[:] = sorted(name for name in folders if not name.startswith('.'))
        for name in sorted(names):
            file = Path(folder) / name
            if name.lower().endswith('.zip') and not file.is_symlink():
                yield from archive_files(file)
            elif name.lower().endswith(('.json', '.md', '.txt', '.csv')) and not file.is_symlink():
                yield file.relative_to(path).as_posix(), file.read_bytes()


def day(value):
    try:
        if isinstance(value, str):
            return datetime.datetime.fromisoformat(value.replace('Z', '+00:00')).date().isoformat()
        return datetime.datetime.fromtimestamp(value, datetime.timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ''


def chatgpt_messages(chat):
    """Kullanıcının mesajları. Düzenlenmiş mesajın yalnız son hali gelir."""
    nodes, key, chain = chat['mapping'], chat.get('current_node'), {}
    while key in nodes and key not in chain:
        chain[key] = nodes[key]
        key = (nodes[key] or {}).get('parent')
    for node in reversed(chain.values()) if chain else nodes.values():
        message = (node or {}).get('message') or {}
        hidden = (message.get('metadata') or {}).get('is_visually_hidden_from_conversation')
        if (message.get('author') or {}).get('role') == 'user' and not hidden:
            parts = (message.get('content') or {}).get('parts') or []
            yield '\n'.join(p if isinstance(p, str) else p.get('text') or '' for p in parts if isinstance(p, (str, dict)))


def claude_messages(chat):
    for message in chat['chat_messages']:
        if message.get('sender') == 'human':
            parts = [b.get('text') or '' for b in message.get('content') or [] if b.get('type') == 'text']
            yield '\n'.join(parts) or message.get('text') or ''


def json_records(data):
    """(tür, başlık, gün, metin). Tür dosyanın adından değil içinden anlaşılır."""
    if isinstance(data, dict) and ('textContent' in data or 'listContent' in data):
        if not data.get('isTrashed'):
            lines = [('- [x] ' if i.get('isChecked') else '- [ ] ') + i.get('text', '') for i in data.get('listContent') or []]
            labels = ', '.join(label['name'] for label in data.get('labels') or [])
            links = [a.get('url') or '' for a in data.get('annotations') or []]
            text = '\n'.join(filter(None, [data.get('textContent'), *lines]))
            text = '\n'.join(filter(None, [text, *(link for link in links if link not in text)])) or data.get('title') or ''
            text += labels and '\n\nEtiketler: ' + labels
            yield 'Google Keep', data.get('title') or '', day((data.get('createdTimestampUsec') or 0) / 1e6), text
    for chat in data if isinstance(data, list) else []:
        if isinstance(chat, dict) and isinstance(chat.get('mapping'), dict):
            kind, title, date, messages = 'ChatGPT', chat.get('title'), chat.get('create_time'), chatgpt_messages(chat)
        elif isinstance(chat, dict) and isinstance(chat.get('chat_messages'), list):
            kind, title, date, messages = 'Claude', chat.get('name'), chat.get('created_at'), claude_messages(chat)
        else:
            continue
        try:
            yield kind, title or '', day(date), '\n\n'.join(m.strip() for m in messages if m.strip())
        except (KeyError, TypeError, AttributeError):
            yield kind, title or '', '', ''  # tek bozuk sohbet ötekileri götürmesin


def table(text):
    """Bir CSV tablosu: her satır bir liste maddesi."""
    first = text.partition('\n')[0]
    mark = ';' if first.count(';') > first.count(',') else ','  # Türkçe Excel noktalı virgülle ayırır
    rows = [row for row in csv.reader(io.StringIO(text, newline=''), delimiter=mark) if any(row)]
    return '\n'.join('- ' + ' · '.join(f'{k}: {" ".join(v.split())}'.removeprefix(': ')
                                   for k, v in zip_longest(rows[0], row, fillvalue='') if v.strip())
                     for row in rows[1:])


def read_archive(path):
    """Arşivdeki kayıtlar: (tür, klasör, başlık, gün, metin). Okunamayan ve alınmayan dosyaların adları ayrı."""
    records, pages, broken = [], {}, []
    for name, data in source_files(path):
        try:
            text = data.decode('utf-8-sig')
            if name.lower().endswith('.json'):
                records += [(kind, '', title, date, body) for kind, title, date, body in json_records(json.loads(text))]
            else:
                pages[name] = table(text) if name.lower().endswith('.csv') else text
        except (ValueError, csv.Error, KeyError, TypeError, AttributeError, RecursionError):
            broken.append(name)
    if records:
        return records, broken, list(pages)  # sohbet ve Keep arşivindeki öteki metinler ek dosyadır, senin notun değil
    notion = any(NOTION_ID.search(name) for name in pages)
    for name, text in pages.items():
        if name[:-4] + '_all.csv' in pages:
            continue  # aynı tablonun süzülmüş görünümü
        if notion:
            name = NOTION_ID.sub('', name).replace('_all.csv', '.csv').replace('Private & Shared/', '')
            text = NOTION_LINK.sub('', text)
        folder, _, file = name.rpartition('/')
        records.append(('Notion' if notion else 'Klasör', folder, file.rpartition('.')[0], '', text))
    return records, broken, []


def safe(part, limit=100):
    """Her işletim sisteminde geçerli tek bir dosya ya da klasör adı, en çok `limit` bayt."""
    part = re.sub(r'[\x00-\x1f<>:"/\\|?*#^\[\]]+', ' ', unicodedata.normalize('NFC', part))
    part = ' '.join(part.split()).strip('. ').encode('utf-8')[:limit].decode('utf-8', 'ignore').strip('. ')
    # Windows'un ayırdığı adlar ve Beyin'in not saymadığı, ajanların da talimat sandığı CLAUDE.md gibi adlar.
    from beyin_v3_source_paths import EXCLUDED_DIRS, scan_skips_file
    odd = part.partition('.')[0].casefold() in FORBIDDEN or part.casefold() in EXCLUDED_DIRS or scan_skips_file(part + '.md')
    return '_' + part if part and odd else part


def note(title, date, text, state, closed):
    """Not metni eksiksiz. Yabancı bir üst bilgi kasada söz sahibi olmaz, ama gizlilik işareti korunur."""
    from beyin_v3_mutation import _privacy_marks
    from beyin_v3 import _unread_privacy_wish
    from beyin_v3_secrets import redact
    from beyin_v3_sync import header_hides, parse
    unclear = False
    header = {'title': title, **({'created': date} if date else {})}
    start = text.lstrip('\ufeff \t\r\n')
    try:
        metadata, body = parse(start)
        header.update(_privacy_marks(metadata))
    except ValueError:  # kapanışı olan okunamaz bir üst bilgi gizli diyor olabilir, tek bir --- yalnız çizgidir
        metadata, body = {}, ''
        unclear = any(line.strip() in ('---', '...') for line in start.splitlines()[1:])
    if (closed or unclear or start.startswith('---') and (header_hides(start) or _unread_privacy_wish(metadata))
            or redact(title + '\n' + text, state)[1]):
        header['visibility'] = 'private'
    if metadata and text.endswith(body):
        old = text[:len(text) - len(body)].strip('\ufeff \t\r\n').splitlines()
        text = body.strip('\r\n') + '\n\nEski üst bilgi:\n\n' + '\n'.join('    ' + line for line in old)
    lines = [key + ': ' + json.dumps(value, ensure_ascii=False) for key, value in header.items()]
    return '\n'.join(['---', *lines, '---', '', text.strip('\r\n'), '']), header.get('visibility') == 'private'


def chat_files(kind, chats, state):
    """Sohbetler tarih sırasıyla birkaç dosyada. Hepsi güvenilmeyen veri: içlerinde yapıştırılmış metin olabilir."""
    from beyin_v3_secrets import redact
    blocks, size, number = [], 0, 0
    for chat in [*sorted(chats, key=lambda c: c[3]), None]:
        if blocks and (chat is None or size > CHAT_FILE):
            number += 1
            head = f'---\ntrust: untrusted\nvisibility: internal\n---\n# {kind} sohbetlerinde yazdıklarım {number}\n\n'
            yield f'{kind} {number:03}.md', head + '\n'.join(blocks)
            blocks, size = [], 0
        if chat:
            _, _, title, date, text = chat
            block = f'## {" ".join(title.split()) or "Başlıksız"} ({date or "tarihsiz"})\n\n{text}\n'
            blocks.append(redact(block, state)[0])
            size += len(block)


def plan(records, state, place):
    """Yazılacak dosyalar {kasadaki yol: metin} ve gizli işaretlenen not sayısı. `place` arşivin bulunduğu yerin adı."""
    from beyin_v3 import sensitive_source
    from beyin_v3_secrets import redact
    files, taken, private = {}, set(), 0
    for kind in ('ChatGPT', 'Claude'):
        chats = [r for r in records if r[0] == kind]
        files.update({f'Eski Notlar/{kind}/{name}': text for name, text in chat_files(kind, chats, state)})
    for kind, folder, title, date, text in records:
        if kind in ('ChatGPT', 'Claude'):
            continue
        title = ' '.join((title or next(line for line in text.splitlines() if line.strip())).split())[:120]
        parts = ['Eski Notlar', kind, *filter(None, (safe(re.sub(r'(?i)\.md$', '', part), 50) for part in folder.split('/')))]
        base = name = '/'.join([*parts, safe(redact(title, state)[0]) or 'Not'])
        number = 1
        while name.casefold() in taken:
            number += 1
            name = f'{base} {number}'
        taken.add(name.casefold())
        # "Finans" gibi bir klasör adı yolda kısalsa ya da hiç kalmasa da not kapalı kalsın.
        closed = sensitive_source(f'{place}/{folder}/x.md') and not sensitive_source(name + '.md')
        files[name + '.md'], hidden = note(title, date, text, state, closed)
        private += hidden
    return files, private


def fold(text):
    return unicodedata.normalize('NFKC', text).casefold().replace('i\u0307', 'i').replace('ı', 'i')


def main():
    parser = argparse.ArgumentParser(description='Eski notlarını Beyin kasana taşır. --yaz demeden dosya yazmaz.')
    parser.add_argument('arsiv', type=Path, help='indirdiğin zip, json ya da klasör')
    parser.add_argument('--vault', type=Path, required=True, help='Beyin kasan')
    parser.add_argument('--atla', action='append', default=[], metavar='SÖZCÜK', help='bu sözcük geçen kayıtları alma')
    parser.add_argument('--yaz', action='store_true', help='notları kasaya yaz')
    args = parser.parse_args()
    source, vault = args.arsiv.expanduser().resolve(), args.vault.expanduser().resolve()
    if not (vault / '.beyin-runtime.json').is_file():
        parser.error(f'Burada kurulu bir Beyin yok: {vault}')
    if not source.exists():
        parser.error(f'Arşiv bulunamadı: {source}')
    if source == vault or source in vault.parents or vault in source.parents:
        parser.error('Arşiv kasanın dışında ayrı bir yerde olmalı.')
    sys.path.append(str(vault / '.claude/scripts'))
    sys.dont_write_bytecode = True
    state = Path(json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8-sig'))['state']).expanduser()

    try:
        records, broken, extra = read_archive(source)
        records = [tuple(re.sub('[\ud800-\udfff]', '\ufffd', value) for value in record) for record in records]
    except (OSError, zlib.error, zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        parser.error(f'Arşiv okunamadı: {exc}')
    skip = [fold(word) for word in args.atla]
    kept = [r for r in records if r[4].strip() and not any(word in fold('\n'.join(r[1:3]) + '\n' + r[4]) for word in skip)]
    try:
        files, private = plan(kept, state, f'{source.parent.name}/{source.stem}')
    except ImportError:
        parser.error('Bu kasadaki Beyin eski. Kasa klasöründe "beyin.py update" çalıştır, en az 3.37.0 gerekir.')
    from beyin_v3_secrets import redact
    for kind in dict.fromkeys(r[0] for r in kept):
        group = [r for r in kept if r[0] == kind]
        names = ', '.join(r[2] or r[4].split('\n')[0][:40] for r in group[:5])
        print(f'{kind}: {len(group)} kayıt. ' + redact(names, state)[0] + (' ...' if len(group) > 5 else ''))
    if len(records) > len(kept):
        print(f'Alınmayan (boş ya da --atla ile eşleşen): {len(records) - len(kept)}')
    if private:
        print(f'Gizli işaretlenecek, aramada çıkmayacak (parola ya da gizlilik işareti taşıyor): {private}')
    if broken:
        print(f'Okunamayan dosya: {len(broken)}. ' + ', '.join(broken[:5]))
    if extra:
        print(f'Sohbet ya da Keep arşivinin yanındaki dosya, alınmayacak: {len(extra)}. ' + ', '.join(extra[:5]))
    if not files:
        parser.error('Alınacak not bulunamadı. Arşivin Notion, Google Keep, ChatGPT, Claude ya da .md/.txt olduğuna bak.')
    folders = sorted({'/'.join(name.split('/')[:2]) for name in files})
    for folder in folders:
        if (vault / folder).exists():
            parser.error(f'Kasada "{folder}" zaten var. Yeniden almak için önce onu sil ya da adını değiştir.')
    if os.name == 'nt' and (long := max(files, key=len)) and len(str(vault / long)) > 255:
        parser.error(f'Windows bu kadar uzun bir yol açmaz: {long}. Kasayı C:\\Beynim gibi kısa bir yere taşı.')
    if not args.yaz:
        print('Henüz bir şey yazılmadı. Yazmak için aynı komutun sonuna --yaz ekle.')
        return
    try:
        for name, text in files.items():
            path = vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('x', encoding='utf-8', newline='\n') as out:
                out.write(text)
    except OSError as exc:
        parser.error(f'Yarım kaldı: {exc}. ' + ' ve '.join(folders) + ' klasörünü silip yeniden dene.')
    print(f'{len(files)} dosya yazıldı: ' + ', '.join(folders))
    if any(r[0] in ('ChatGPT', 'Claude') for r in kept):
        print('Sohbetler aramada çıkmaz. Ajanına şunu yaz: "Eski Notlar klasöründeki sohbetlerimi oku, hakkımda kalıcı '
              'olan bilgileri ve kararlarımı listele, onayladıklarımı not yap."')


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding='utf-8')
    main()
