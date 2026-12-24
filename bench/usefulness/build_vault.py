#!/usr/bin/env python3
"""Build one synthetic vault (s, m or l): both content parts, two session cards and generated filler. Deterministic."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import random
import re

HERE = Path(__file__).resolve().parent
SIZES = dict(s=300, m=2000, l=8000)
ENGLISH = dict(s=0.10, m=0.35, l=0.30)  # share of English filler
COMPANION = '🔮 850-Companion'
FIRST = ('Ahmet Ayşe Mehmet Fatma Mustafa Elif Emre Zeynep Can Merve Burak Selin Kerem Derya Onur Gizem Tolga Pınar Serkan Ece Hakan İrem Volkan Seda '
         'Barış Nazlı Umut Esra Cem Büşra Okan Tuğçe Levent Aslı Murat Sibel Deniz Yasemin Kaan Hande').split()
LAST = ('Yılmaz Kaya Demir Şahin Çelik Yıldız Aydın Öztürk Arslan Doğan Kılıç Aslan Çetin Kara Koç Kurt Özdemir Polat Erdoğdu Güneş '
        'Bulut Taş Aksoy Korkmaz Tekin Sönmez Avcı Uçar Bozkurt Duman').split()
PROJECT = ('Akasya Balıkçıl Cumba Defne Erguvan Fesleğen Gelincik Hanımeli Ihlamur İskele Kaktüs Leylak Manolya Nilüfer Orkide Palmiye Reyhan Saksağan '
           'Turkuaz Uskumru Vapur Yakamoz Zambak Atlas Beacon Compass Driftwood Ember Foxglove Granite Harbor Juniper Kestrel Lantern Meadow Nimbus').split()
CITY = 'Ankara İzmir Bursa Adana Konya Trabzon Kayseri Mersin Denizli Samsun Muğla Çanakkale Edirne Van Berlin Lizbon Selanik'.split()
WEEKDAY = dict(tr='pazartesi salı çarşamba perşembe cuma cumartesi pazar'.split(), en='Monday Tuesday Wednesday Thursday Friday Saturday Sunday'.split())
MONTH = dict(tr='ocak şubat mart nisan mayıs haziran temmuz ağustos eylül ekim kasım aralık'.split(),
             en='January February March April May June July August September October November December'.split())
TOOL = 'Docker Postgres Redis Figma Excel Notion Grafana Nginx Terraform Slack Trello Obsidian Python Rust Kafka Jenkins Sentry SQLite VS-Code Blender'.split()
ITEM = dict(tr=('lamba matkap defter kulaklık çanta tencere halı monitör klavye termos bisiklet valiz raf fırça battaniye masa sandalye kamera şarj-aleti bardak').split(),
            en=('lamp drill notebook headset backpack kettle rug monitor keyboard flask bicycle suitcase shelf brush blanket desk chair camera charger mug').split())
GENERAL = [('nerede kalmıştık?', 'held'), ('en son ne yapıyorduk, devam edelim', 'dev'), ('where were we?', 'held')]


def parts(size):
    return [json.loads((HERE / 'content' / f'{size}-{half}.json').read_text('utf-8')) for half in ('dev', 'held')]


def newest(size):
    return max(parts(size), key=lambda part: (part['card']['date'], part['card']['time']))


def questions(size):
    """Every question of a vault: vault, half, note paths instead of keys."""
    out = []
    for part, half in zip(parts(size), ('dev', 'held')):
        paths = {note['key']: note['path'] for note in part['notes']}
        for q in part['questions']:
            out.append(dict(q, vault=size, half=half, **{name: [paths[key] for key in q[name]] for name in ('target', 'stale', 'related')}))
    part = newest(size)
    expected = next(q for q in part['questions'] if q['kind'] == 'where')['expected']
    for number, (text, half) in enumerate(GENERAL, 1):
        out.append(dict(id=f'{size}-general-where-{number}', kind='where', question=text, target=[], stale=[], related=[], expected=expected,
                        forbidden=[], evidence=part['card']['next'], names_shared=False, vault=size, half=half))
    return out


def private_marks(size):
    """(path, marker values) of every private note."""
    marks = []
    for part in parts(size):
        paths = {note['key']: note['path'] for note in part['notes']}
        marks += [(paths[q['target'][0]], q['expected']) for q in part['questions'] if q['kind'] == 'private']
    return marks


def front(fields):
    def value(v):
        return ('true' if v else 'false') if isinstance(v, bool) else '[' + ', '.join(json.dumps(x, ensure_ascii=False) for x in v) + ']' \
            if isinstance(v, list) else v if re.fullmatch(r'\d{4}-\d\d-\d\d|[a-z]+', str(v)) else json.dumps(v, ensure_ascii=False)
    return ['---', *(f'{key}: {value(v)}' for key, v in fields.items()), '---', ''] if fields else []


def write(root, path, lines, day):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('\n'.join(lines).rstrip() + '\n', encoding='utf-8')
    stamp = dt.datetime.fromisoformat(day + 'T09:00:00+00:00').timestamp()
    os.utime(target, (stamp, stamp))


def filler(rng, domain):
    lang, day = domain['lang'], (dt.date(2025, 1, 5) + dt.timedelta(days=rng.randrange(710))).isoformat()
    project = rng.choice(PROJECT)
    money = rng.choice([rng.randrange(3, 99) * 10, rng.randrange(10, 400) * 100])

    def fill(text):
        values = dict(person=lambda: f'{rng.choice(FIRST)} {rng.choice(LAST)}', project=lambda: project, city=lambda: rng.choice(CITY),
                      n=lambda: str(rng.randrange(2, 100)), money=lambda: f'{money + rng.randrange(20) * 10:,}'.replace(',', '.') + (' TL' if lang == 'tr' else ' EUR'),
                      date=lambda: (dt.date.fromisoformat(day) + dt.timedelta(days=rng.randrange(-40, 60))).isoformat(),
                      weekday=lambda: rng.choice(WEEKDAY[lang]), month=lambda: rng.choice(MONTH[lang]), tool=lambda: rng.choice(TOOL), item=lambda: rng.choice(ITEM[lang]))
        return re.sub(r'\{(\w+)\}', lambda m: values[m.group(1)](), text)

    title = fill(rng.choice(domain['titles']))
    kind = rng.choices(('short', 'middle', 'long'), (35, 40, 25))[0]
    count = dict(short=rng.randint(1, 3), middle=rng.randint(5, 10), long=rng.randint(15, 40))[kind]
    said = [fill(s) for s in rng.sample(domain['sentences'], min(count, len(domain['sentences'])))]
    body = [f'# {title}', '', fill(rng.choice(domain['openers']))]
    heads = rng.sample(domain['headings'], 6)
    for index, sentence in enumerate(said):
        if kind == 'long' and index % 7 == 0:
            body += ['', f'## {fill(heads[index // 7])}', '']
        elif index % 4 == 0:
            body.append('')
        body.append(('- ' if rng.random() < 0.3 else '') + sentence)
    fields = dict(created=day, tags=[domain['domain'].split()[0].lower()]) if rng.random() < 0.4 else {}
    return fill(domain['folder']), title, front(fields) + body, day


def build(size, root):
    root = Path(root)
    rng = random.Random(f'usefulness-{size}')
    used, count = set(), 0
    for part in parts(size):
        for note in part['notes']:
            fields = note['frontmatter']
            text = '\n'.join(note['body'])
            found = re.search(r'\b202[56]-[01]\d-[0-3]\d\b', text)
            day = str(fields.get('modified') or fields.get('created') or (found.group() if found else '2026-06-01'))
            write(root, note['path'], front(fields) + note['body'], day)
            used.add(note['path'].casefold())
            count += 1
    cards = sorted((part['card'] for part in parts(size)), key=lambda c: (c['date'], c['time']), reverse=True)
    lines = ['# Son oturum', '']
    for number, card in enumerate(cards):
        lines += [f"## {card['date']} {card['time']} · {card['label']} · {number}a7c31e{number}", '', f"**Proje:** {card['project']}", f"**Yapılan:** {card['done']}",
                  f"**Sonraki adım:** {card['next']}", f"**Açık:** {card['open']}", '']
    write(root, f'{COMPANION}/Last-Session.md', lines, cards[0]['date'])
    write(root, f'{COMPANION}/Threads.md', ['# Threads', '', '## Active Threads', ''] + [
        line for card in cards for line in (f"### {card['project']}", f"{card['open']} (son güncelleme {card['date']})", '')], cards[0]['date'])
    domains = [d for path in sorted((HERE / 'filler').glob('*.json')) for d in json.loads(path.read_text('utf-8'))['domains']]
    groups = {lang: [d for d in domains if d['lang'] == lang] for lang in ('tr', 'en')}
    while count < SIZES[size]:
        domain = rng.choice(groups['en' if rng.random() < ENGLISH[size] else 'tr'])
        folder, title, body, day = filler(rng, domain)
        name = re.sub(r'[\\/:*?"<>|]', '-', title).strip(' .')
        path = f'{folder}/{name}.md'
        if path.casefold() in used:
            path = f'{folder}/{name} {day}.md'
        if path.casefold() in used:
            continue
        used.add(path.casefold())
        write(root, path, body, day)
        count += 1
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('size', choices=SIZES)
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    print(build(args.size, args.folder), 'notes')
