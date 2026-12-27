#!/usr/bin/env python3
"""Linux'ta kurulu kancaları karşılaştırmak için depo kökünde çalıştır.
DIR yerine kasanın dışında yeni bir klasör, REPO yerine karşılaştıracağın kaynak
deposunun yolunu yaz. Bütün adımlarda aynı not sayısını kullan.

  python3 bench/hook_speed.py prepare --notes 3000 --work DIR
  python3 bench/hook_speed.py measure --notes 3000 --work DIR --label before --profiles warm --only UserPromptSubmit --runs 7
  python3 bench/hook_speed.py trace --notes 3000 --work DIR --label before --only UserPromptSubmit
  python3 bench/hook_speed.py install --notes 3000 --work DIR --source .
  python3 bench/hook_speed.py answers --notes 3000 --work DIR --label before --prompts 10
  python3 bench/hook_speed.py install --notes 3000 --work DIR --source REPO
  python3 bench/hook_speed.py answers --notes 3000 --work DIR --label after --prompts 10
  python3 bench/hook_speed.py diff --work DIR before after

prepare deneme kasasını silip yeniden kurar. trace için strace, answers için C derleyicisi
gerekir. --profiles warm seçimini kaldırırsan measure sistem önbelleğini boşaltmayı ve
işlemciyi sınırlamayı da dener. Bu işlemler yönetici yetkisi ister.

Her answers adımından önce install ile başlangıç durumuna dön. diff iki dosyanın satır
sayılarını ve ilk beş farkın satır numaralarını gösterir. İlk satırın numarası 0'dır. Aynı sürümde
bile doctor çıktısındaki worker_pid değişebilir. Boş çıktı karşılaştırma yapıldığını göstermez.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import time

EPOCH = 1764579600  # 2025-12-01, before every run; notes are older
TR = '''kalibrasyon kaynak deney sonuç karar toplantı müşteri arşiv görev bütçe takvim sürüm ölçüm oturum bağlam
bahçe domates sulama tohum gübre kompost mutfak tarif ekmek maya hamur fırın yoğurt zeytin peynir çorba seyahat uçuş bilet
otel rezervasyon pasaport vize valiz kitap roman yazar bölüm özet alıntı çeviri sözlük dilbilgisi ders sınav öğrenci öğretmen
sigorta poliçe fatura vergi ödeme banka kredi taksit kira sözleşme madde imza avukat dava dilekçe sağlık doktor randevu ilaç
reçete tahlil uyku egzersiz koşu yüzme bisiklet kamp çadır harita rota dağ göl deniz liman gemi balık ağaç orman yangın
yağmur rüzgar sıcaklık enerji pil güneş paneli elektrik tesisat boya duvar zemin parke mobilya masa sandalye lamba perde
yazılım sunucu veritabanı yedek şifreleme günlük hata düzeltme test yayın dağıtım izleme uyarı eşik gecikme önbellek kuyruk
müzik gitar akor ritim kayıt mikrofon stüdyo film senaryo kamera kurgu ışık renk tasarım logo afiş baskı kağıt mürekkep
rapor sunum hedef strateji pazar rakip fiyat indirim kampanya reklam abonelik destek talep şikayet iade kargo depo stok'''.split()
EN = '''calibration source experiment decision meeting customer archive budget schedule release measure session context garden
tomato irrigation seed compost kitchen recipe bread yeast oven olive cheese soup travel flight ticket hotel booking passport
luggage book novel author chapter summary quote translation dictionary grammar lesson exam student teacher insurance policy
invoice tax payment bank loan rent contract clause signature lawyer health doctor appointment medicine blood sleep exercise
running swimming bicycle camping tent map route mountain lake harbour ship fish forest fire rain wind temperature energy
battery solar panel wiring paint wall floor furniture table chair lamp curtain software server database backup encryption
log error fix test deployment monitoring alert threshold latency cache queue music guitar chord rhythm recording microphone
studio film script camera editing light colour design logo poster print paper ink report slide goal strategy market competitor
price discount campaign subscription support request complaint refund shipping warehouse stock'''.split()
STOP = 've ile için bir bu daha çok sonra önce ama the and of for with this then after before next'.split()
SYL = 'ba ke li mo nu ra se ti vo zu da fe gi ho ju ka le mi no pu'.split()
QUESTION = ('{} nerede kaldı?', '{} hakkında ne karar verdik?', 'What did we decide about {}?', '{} notunu bul',
            'Where is the note on {}?', '{} için sonraki adım nedir', 'summarise {} please', '{}', 'Fix the {} in the code',
            '{} ile ilgili kaynakları listeler misin?', 'How does {} relate to our plan?', 'dün {} konuşmuştuk, devam edelim')
PLAIN = ('devam et', 'tamam', 'nerede kalmıştık?', 'where were we?', 'bunu biraz daha detaylandır', 'evet', 'thanks', 'run the tests',
         'son oturumda ne yaptık', 'what is next?', 'merhaba', 'bu notu [kaydetme]', '<task-notification>done</task-notification>',
         'peki bunun kaynağı ne', 'commit et ve pushla', '1', '?', 'açık konular neler')


def name(rng):
    return ''.join(rng.choice(SYL) for _ in range(3)).capitalize()


def generate(vault, count, seed=20261225):
    rng = random.Random(seed)
    names = [name(rng) for _ in range(max(40, count // 10))]
    folders = ['notes/' + f for f in ('işler', 'ev', 'okul', 'health', 'travel', 'software', 'müzik', 'finans')] + [
        'knowledge/concepts', '🏰 300-Projects/' + names[0], '🏰 300-Projects/' + names[1], '🧠 500-Knowledge']
    titles = []
    for i in range(count):
        words = TR if rng.random() < .6 else EN
        topic = rng.sample(words, 6)
        who = rng.choice(names)
        title = f'{who} {topic[0]} {topic[1]} {i}'
        folder = folders[i % len(folders)]
        day = 1 + i % 28
        text = []
        if i % 5:
            text += ['---', f'title: {title}', f'created: 2025-{1 + i % 11:02d}-{day:02d}', f'type: note',
                     f'tags: [{topic[0]}, {topic[2]}]', '---', '']
        text += [f'# {title}', '']
        for section in range(rng.choice((1, 2, 2, 3, 5))):
            if section:
                text += [f'## {rng.choice(topic).capitalize()} {rng.choice(words)}', '']
            for _ in range(rng.randrange(1, 4)):
                body = [rng.choice(topic if rng.random() < .3 else STOP if rng.random() < .4 else words)
                        for _ in range(rng.randrange(12, 60))]
                if titles and rng.random() < .3:
                    body.append(f'[[{rng.choice(titles)}]]')
                text += [' '.join(body).capitalize() + '.', '']
        titles.append(title)
        path = vault / folder / f'{title}.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(text), encoding='utf-8')
        os.utime(path, (EPOCH - 86400 * (1 + i % 300),) * 2)
    companion = vault / '🔮 850-Companion'
    companion.mkdir(exist_ok=True)
    cards = ''.join(f'## 2025-11-{28 - k:02d} 1{k % 10}:00 · {rng.choice(names)} · {k:08x}\n' + '\n'.join(
        '- ' + ' '.join(rng.choice(TR) for _ in range(14)) for _ in range(5)) + '\n\n' for k in range(12))
    (companion / 'Last-Session.md').write_text('# Last Session\n\n' + cards, encoding='utf-8')
    (companion / 'Threads.md').write_text('# Threads\n\n## Active Threads\n' + ''.join(
        f'### Thread: {rng.choice(names)} {rng.choice(TR)}\n**Status:** 🟢 Active: 2025-11-{1 + k:02d}\n'
        f'{" ".join(rng.choice(TR) for _ in range(25))}\n\n' for k in range(12)) + '## Closed Threads\n(none)\n', encoding='utf-8')
    (companion / 'Kurallar.md').write_text('# Kurallar\n\n' + ''.join(
        f'- {" ".join(rng.choice(TR) for _ in range(12))}\n' for _ in range(20)), encoding='utf-8')
    return titles


def prompts(titles, count, seed=7):
    """Different prompts: words of real notes, other words, mixed languages, vague and automatic turns."""
    rng = random.Random(seed)
    found, seen = [], set()
    while len(found) < count:
        kind = rng.random()
        if kind < .5:
            text = rng.choice(QUESTION).format(' '.join(rng.choice(titles).split()[:rng.choice((1, 2, 3, 4))]))
        elif kind < .85:
            text = rng.choice(QUESTION).format(' '.join(rng.choice(TR + EN) for _ in range(rng.choice((1, 2, 2, 3, 5)))))
        elif kind < .95:
            text = ' '.join(rng.choice(TR + EN + STOP) for _ in range(rng.randrange(20, 160)))
        else:
            text = rng.choice(PLAIN) + rng.choice(('', ' ', '!', ' ' + rng.choice(TR), ' ' + rng.choice(EN)))
        if text not in seen:
            seen.add(text)
            found.append(text)
    return found


class Bench:
    def __init__(self, args):
        self.count = args.notes
        self.root = Path(args.work).resolve() / f'n{args.notes}'
        self.vault, self.home = self.root / 'live/vault', self.root / 'live/home'
        self.python = args.python
        self.env = dict(HOME=str(self.home), PATH=f'{self.home}/bin:/usr/local/bin:/usr/bin:/bin', LANG='C.UTF-8', TZ='UTC',
                        BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1', CLAUDE_PROJECT_DIR=str(self.vault))
        self.out = Path(args.work).resolve() / 'results'
        self.out.mkdir(parents=True, exist_ok=True)

    @property
    def state(self):
        return next(p for p in (self.home / '.local/state/beyin-v3').iterdir() if p.is_dir())

    def cli(self, *arguments, **options):
        return subprocess.run([self.python, 'beyin.py', *arguments], cwd=self.vault, env=self.env, capture_output=True, **options)

    def restore(self, source):
        shutil.rmtree(self.root / 'live')
        shutil.copytree(self.root / 'pristine', self.root / 'live', symlinks=True)
        self.install(source)
        self.cli('sync')
        self.warm()

    def install(self, source):
        client = self.home / 'bin/claude'  # `open` starts the client; this one ends at once
        client.parent.mkdir(parents=True, exist_ok=True)
        client.write_text('#!/bin/sh\nexit 0\n')
        client.chmod(0o755)
        done = subprocess.run([self.python, str(Path(source) / 'scripts/install_v3.py'), '--vault', str(self.vault)],
                              env=self.env, capture_output=True, text=True)
        if done.returncode:
            raise SystemExit(done.stdout + done.stderr)

    def prepare(self, source):
        shutil.rmtree(self.root, ignore_errors=True)
        self.vault.mkdir(parents=True)
        self.install(source)
        titles = generate(self.vault, self.count)
        (self.root / 'titles.json').write_text(json.dumps(titles), encoding='utf-8')
        started = time.monotonic()
        done = self.cli('sync')
        if done.returncode:
            raise SystemExit(done.stderr.decode())
        self.receipts(titles)
        self.cli('launcher', 'install', '--default', 'claude')
        self.warm()
        shutil.copytree(self.root / 'live', self.root / 'pristine', symlinks=True)
        print('prepared', self.count, 'notes; sync and warm-up', round(time.monotonic() - started, 1), 's')

    def receipts(self, titles):
        refs = sorted(p.relative_to(self.vault).as_posix() for p in (self.vault / 'notes').rglob('*.md'))
        for i in range(8):
            self.cli('receipt', '--harness', 'claude', '--session', f'old-{i}', '--event-id', f'e{i}', '--summary',
                     f'{titles[i]} güncellendi. Öğrenilen: yok (rutin)', '--ref', refs[i])

    def warm(self):
        """The background warm-up a client's first turns start, run to its end."""
        self.hook('SessionStart', session='warm', source='startup')
        self.drain()
        subprocess.run([self.python, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                        '--state', str(self.state), '--harness', 'claude', '--worker', '--warm-passages', '--maintenance'],
                       env=self.env, capture_output=True)
        self.hook('UserPromptSubmit', session='warm', prompt='takvim')
        self.drain()

    def command(self, event):
        for file in ('settings.local.json', 'settings.json'):
            path = self.vault / '.claude' / file
            if path.exists():
                hooks = json.loads(path.read_text(encoding='utf-8')).get('hooks', {})
                if event in hooks:
                    return hooks[event][0]['hooks'][0]['command']
        raise SystemExit('no hook for ' + event)

    def payload(self, event, session='s', **fields):
        return dict(hook_event_name=event, session_id=session, cwd=str(self.vault), transcript_path='', **fields)

    def hook(self, event, env=None, **fields):
        return subprocess.run(['/bin/sh', '-c', self.command(event)], cwd=self.vault, env=env or self.env, capture_output=True,
                              input=json.dumps(self.payload(event, **fields)).encode())

    def drain(self):
        """Wait for the detached workers, so one run never pays for the one before."""
        mark = str(self.vault).encode()
        while True:
            alive = 0
            for entry in os.listdir('/proc'):
                if entry.isdigit() and int(entry) != os.getpid():
                    try:
                        line = Path('/proc', entry, 'cmdline').read_bytes()
                    except OSError:
                        continue
                    alive += b'beyin_v3' in line and mark in line
            if not alive:
                return
            time.sleep(.01)

    def note(self, k):
        folder = self.vault / 'notes/ev'
        files = sorted(folder.glob('*.md'))
        return files[k % len(files)]


def cases(bench, k):
    """(label, prepare, argv, payload) of run k; every run uses another prompt, session and note."""
    titles = json.loads((bench.root / 'titles.json').read_text(encoding='utf-8'))
    words = prompts(titles, 400, seed=99)
    words = [w for w in words if len(w) > 12 and '<' not in w and not w.startswith(PLAIN) and not w.startswith('-')]
    text = words[k % len(words)]

    def edit():
        path = bench.note(k)
        path.write_text(path.read_text(encoding='utf-8') + f'\nEk satır {time.time_ns()} ölçüm.\n', encoding='utf-8')
        return path

    def shell(event, **fields):
        return ['/bin/sh', '-c', bench.command(event)], json.dumps(bench.payload(event, **fields)).encode()

    def cli(*arguments):
        return [bench.python, 'beyin.py', *arguments], b''
    return {
        'SessionStart': lambda: shell('SessionStart', session=f'n{time.time_ns()}', source='startup'),
        'UserPromptSubmit': lambda: shell('UserPromptSubmit', session=f'n{k // 5}', prompt=text),
        'PostToolUse': lambda: shell('PostToolUse', session=f'n{k // 5}', tool_name='Edit', tool_input=dict(file_path=str(edit()))),
        'Stop': lambda: shell('Stop', session=f'n{k // 5}'),
        'PreCompact': lambda: shell('PreCompact', session=f'n{k // 5}', trigger='auto'),
        'SessionEnd': lambda: shell('SessionEnd', session=f'n{k // 5}', reason='exit'),
        # No command is called open, status or search: these are the ones that do it.
        'open': lambda: cli('user-launch'), 'status': lambda: cli('durum'), 'search': lambda: cli('context', text), 'sync': lambda: cli('sync'), 'sync-edit': lambda: (edit(), cli('sync'))[1],
        'doctor': lambda: cli('doctor'),
    }


def slow_groups():
    base = Path('/sys/fs/cgroup')
    cpu, cpus = base / 'cpu/beyinslow', base / 'cpuset/beyinslow'
    for folder in (cpu, cpus):
        folder.mkdir(exist_ok=True)
    (cpu / 'cpu.cfs_period_us').write_text('10000')
    (cpu / 'cpu.cfs_quota_us').write_text('5000')
    (cpus / 'cpuset.mems').write_text('0')
    (cpus / 'cpuset.cpus').write_text('3')
    return [cpu / 'cgroup.procs', cpus / 'cgroup.procs']


def timed(bench, argv, stdin, groups):
    """Wall, CPU and peak memory of the process the client waits for."""
    read, write = os.pipe()
    os.write(write, stdin) if len(stdin) < 60000 else None
    os.close(write)
    null = os.open(os.devnull, os.O_WRONLY)
    if groups:
        for group in groups:
            group.write_text(str(os.getpid()))
    started = time.perf_counter()
    pid = os.posix_spawn(argv[0], argv, bench.env, file_actions=[(os.POSIX_SPAWN_DUP2, read, 0), (os.POSIX_SPAWN_DUP2, null, 1),
                                                               (os.POSIX_SPAWN_DUP2, null, 2)])
    _, status, usage = os.wait4(pid, 0)
    wall = time.perf_counter() - started
    if groups:
        for group in groups:
            (group.parent.parent / 'cgroup.procs').write_text(str(os.getpid()))
    os.close(read), os.close(null)
    return wall * 1000, (usage.ru_utime + usage.ru_stime) * 1000, usage.ru_maxrss / 1024, os.waitstatus_to_exitcode(status)


def measure(bench, args):
    os.chdir(bench.vault)
    path = bench.out / f'{args.label}-n{bench.count}.json'
    found = json.loads(path.read_text()) if path.exists() else {}
    only = args.only.split(',') if args.only else list(cases(bench, 0))
    for profile in args.profiles.split(','):
        slow, cold = 'slow' in profile, 'cold' in profile
        groups = slow_groups() if slow else None
        for label in only:
            rows = []
            for k in range(args.runs + 1):
                argv, stdin = cases(bench, k)[label]()
                bench.drain()
                if cold:
                    os.sync()
                    Path('/proc/sys/vm/drop_caches').write_text('3')
                row = timed(bench, argv, stdin, groups)
                bench.drain()
                if row[3] not in (0, 1):
                    raise SystemExit(f'{label}: exit {row[3]}')
                rows.append(row)
            rows = rows[1:]
            cell = {}
            for i, key in enumerate(('wall', 'cpu', 'rss')):
                values = sorted(r[i] for r in rows)
                cell[key] = round(statistics.median(values), 1)
                cell[key + '95'] = round(values[min(len(values) - 1, int(len(values) * .95))], 1)
            cell['runs'] = len(rows)
            found[f'{profile}/{label}'] = cell
            print(f'{args.label} n{bench.count} {profile:10} {label:17} {cell["wall"]:8} ms  p95 {cell["wall95"]:8}  '
                  f'cpu {cell["cpu"]:7}  {cell["rss"]:6} MB', flush=True)
            path.write_text(json.dumps(found, indent=1))


def trace(bench, args):
    """Counted apart from the timing: strace slows what it watches. Workers the hook leaves behind are counted too."""
    os.chdir(bench.vault)
    log = bench.root / 'strace.txt'
    found = {}
    for label in args.only.split(',') if args.only else list(cases(bench, 0)):
        rows = []
        for k in range(3):
            argv, stdin = cases(bench, k)[label]()
            bench.drain()
            subprocess.run(['strace', '-f', '-o', str(log), '-e', 'trace=openat,open,read,pread64,write,pwrite64,execve,fsync,fdatasync', '-e', 'signal=none',
                            *argv], env=bench.env, input=stdin, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            bench.drain()
            text = log.read_text(errors='replace')
            first = text.split(None, 1)[0]
            rows.append(dict(
                files=len(re.findall(r'openat?\(.*O_RDONLY(?!.*O_DIRECTORY).* = \d+$', text, re.M)),
                read_kb=sum(int(n) for n in re.findall(r'(?:read|pread64)\(.* = (\d+)$', text, re.M)) // 1024,
                written=sum(int(n) for n in re.findall(r'write(?:64)?\((?!1,|2,).* = (\d+)$', text, re.M)),
                fsync=len(re.findall(r'f(?:data)?sync\(', text)),
                started=len(re.findall(r'execve\(.* = 0$', text, re.M))))
        found[label] = {key: sorted(r[key] for r in rows)[1] for key in rows[0]}
        print(args.label, f'n{bench.count}', label, found[label], flush=True)
    (bench.out / f'{args.label}-trace-n{bench.count}.json').write_text(json.dumps(found, indent=1))


CLOCK = r'''
#define _GNU_SOURCE
#include <time.h>
#include <sys/time.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <stdlib.h>
static long now(void){const char*v=getenv("BENCH_NOW");return v?atol(v):0;}
int clock_gettime(clockid_t c,struct timespec*t){long n=now();
 if(n&&(c==CLOCK_REALTIME||c==CLOCK_REALTIME_COARSE)){t->tv_sec=n;t->tv_nsec=0;return 0;}
 return syscall(SYS_clock_gettime,c,t);}
int gettimeofday(struct timeval*t,void*z){struct timespec s;clock_gettime(CLOCK_REALTIME,&s);t->tv_sec=s.tv_sec;t->tv_usec=0;return 0;}
time_t time(time_t*t){struct timespec s;clock_gettime(CLOCK_REALTIME,&s);if(t)*t=s.tv_sec;return s.tv_sec;}
'''


def answers(bench, args):
    """The full stdout of every event for the same scripted days, with the wall clock frozen per turn."""
    library = bench.root / 'clock.so'
    if not library.exists():
        subprocess.run(['cc', '-shared', '-fPIC', '-O1', '-x', 'c', '-', '-o', str(library)], input=CLOCK.encode(), check=True)
    titles = json.loads((bench.root / 'titles.json').read_text(encoding='utf-8'))
    asked = prompts(titles, args.prompts, seed=args.seed)
    rng = random.Random(args.seed)
    out = (bench.out / f'{args.label}-answers-n{bench.count}-{args.seed}.jsonl').open('w', encoding='utf-8')
    edits = 0
    files = sorted((bench.vault / 'notes').rglob('*.md'))
    # The same clock for both releases, a month after the vault was made. It must be ahead of the real
    # one: an index that finds its notes changed in the future trusts no cache, and the comparison would
    # never reach the paths that skip work.
    base = int((bench.root / 'titles.json').stat().st_mtime) + 30 * 86400

    def say(kind, done):
        out.write(json.dumps([kind, done.returncode, done.stdout.decode('utf-8', 'replace'),
                              re.sub(r'\d+\.\d+ ?s', 'T', done.stderr.decode('utf-8', 'replace'))], ensure_ascii=False) + '\n')

    def turn(event, **fields):
        nonlocal base
        base += 7
        env = dict(bench.env, LD_PRELOAD=str(library), BENCH_NOW=str(base))
        say(event, bench.hook(event, env=env, **fields))
        bench.drain()
    for k in range(0, len(asked), 10):
        session = f'cmp-{args.seed}-{k}'
        turn('SessionStart', session=session, source=('startup', 'resume', 'compact', 'clear')[k // 10 % 4])
        for i, text in enumerate(asked[k:k + 10]):
            turn('UserPromptSubmit', session=session, prompt=text)
            if i % 10 == 4 or i % 20 == 9:
                path = files[rng.randrange(len(files))]
                if edits % 9 == 8:
                    path = bench.vault / 'notes/ev' / f'Yeni {args.seed} {edits}.md'
                    path.write_text(f'# Yeni {edits}\n\n{rng.choice(TR)} {rng.choice(EN)} {rng.choice(TR)}\n', encoding='utf-8')
                else:
                    path.write_text(path.read_text(encoding='utf-8') + f'\n{rng.choice(TR)} {rng.choice(EN)} {edits}.\n', encoding='utf-8')
                os.utime(path, (base, base))
                edits += 1
                turn('PostToolUse', session=session, tool_name=('Edit', 'Write')[edits % 2], tool_input=dict(file_path=str(path)))
        turn('Stop', session=session)
        if k % 30 == 0:
            turn('PreCompact', session=session, trigger='auto')
        turn('SessionEnd', session=session, reason='exit')
        if k % 500 == 0:
            env = dict(bench.env, LD_PRELOAD=str(library), BENCH_NOW=str(base))
            for command in (['durum'], ['context', asked[k]], ['sync'], ['doctor'], ['doctor', '--human']):
                say(' '.join(command[:1]), subprocess.run([bench.python, 'beyin.py', *command], cwd=bench.vault, env=env, capture_output=True))
            print(args.label, k, 'prompts', edits, 'edits', flush=True)
    out.close()
    print(args.label, len(asked), 'prompts', edits, 'edits', hashlib.sha256(Path(out.name).read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('prepare', 'install', 'measure', 'trace', 'answers', 'diff'))
    parser.add_argument('labels', nargs='*')
    parser.add_argument('--notes', type=int, default=300)
    parser.add_argument('--work', required=True)
    parser.add_argument('--source', default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--label', default='run')
    parser.add_argument('--runs', type=int, default=30)
    parser.add_argument('--profiles', default='warm,cold,slow-cold')
    parser.add_argument('--only')
    parser.add_argument('--prompts', type=int, default=3000)
    parser.add_argument('--seed', type=int, default=1)
    args = parser.parse_args()
    bench = Bench(args)
    if args.action == 'diff':
        same = True
        for path in sorted(bench.out.glob(args.labels[0] + '-answers-*')):
            other = bench.out / path.name.replace(args.labels[0], args.labels[1], 1)
            a, b = path.read_text('utf-8').splitlines(), other.read_text('utf-8').splitlines()
            wrong = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
            print(path.name, len(a), len(b), 'different:', len(wrong), wrong[:5])
            same = same and a == b
        raise SystemExit(not same)
    if args.action in ('prepare', 'install'):
        (bench.prepare if args.action == 'prepare' else bench.restore)(args.source)
    else:
        globals()[args.action](bench, args)


if __name__ == '__main__':
    main()
