#!/usr/bin/env python3
"""Repo nabzı: proje klasörlerindeki Git depolarını salt okunur tarar, yarım kalan işi söyler.

Hiçbir dosya yazmaz, fetch yapmaz, ağa çıkmaz. Commit mesajı, dosya adı ve uzak depo adresi çıktıya girmez.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time

# Depo ayarındaki bir fsmonitor programı `git status` sırasında çalışırdı.
GIT = ('git', '--no-pager', '-c', 'core.fsmonitor=false', '-c', 'core.quotepath=false')
ATLA = {'node_modules', '.venv', 'venv', '__pycache__'}
YARIM = {'MERGE_HEAD': 'birleştirme', 'rebase-merge': 'rebase', 'rebase-apply': 'rebase',
         'CHERRY_PICK_HEAD': 'cherry-pick', 'REVERT_HEAD': 'revert'}


class GitHatasi(Exception):
    pass


def ortam():
    """Bir Git kancasından miras kalan GIT_DIR gibi değişkenler taramayı başka depoya yönlendirirdi."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    return {**env, 'GIT_OPTIONAL_LOCKS': '0', 'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_LAZY_FETCH': '1', 'LC_ALL': 'C'}


def git(depo, *arg, bos_olur=False):
    """Komutun çıktısı. `bos_olur`: komutun başarısız olması olağan bir durumdur (ör. commit'i olmayan depo)."""
    try:
        s = subprocess.run([*GIT, '-C', str(depo), *arg], stdin=subprocess.DEVNULL, capture_output=True, env=ortam(),
                           timeout=60, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as hata:
        raise GitHatasi(type(hata).__name__) from hata
    if s.returncode and not bos_olur:
        raise GitHatasi(f'git {arg[0]}: çıkış {s.returncode}')
    return '' if s.returncode else s.stdout.decode('utf-8', 'replace').rstrip('\r\n')


def baglanti(yol):
    """Sembolik bağlantı ya da Windows junction: aynı depoyu iki kez saymamak ve kökten çıkmamak için izlenmez."""
    bilgi = os.lstat(yol)
    return stat.S_ISLNK(bilgi.st_mode) or bool(
        getattr(bilgi, 'st_reparse_tag', 0) == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', -1))


def depolar(kok, derinlik):
    """Kökün kendisi ya da en çok `derinlik` kat altındaki depolar. Bir deponun içine girilmez."""
    if (kok / '.git').exists():
        return [kok]
    if derinlik <= 0:
        return []
    bulunan = []
    try:
        cocuklar = sorted(kok.iterdir())
    except OSError:
        return []
    for cocuk in cocuklar:
        try:
            if cocuk.name not in ATLA and cocuk.is_dir() and not baglanti(cocuk):
                bulunan += depolar(cocuk, derinlik - 1)
        except OSError:
            continue
    return bulunan


def tara(depo, gun):
    r = {'depo': depo.name, 'yol': str(depo), 'dal': None, 'son_commit': None, 'yeni_commit': 0, 'degisen': 0,
         'izlenmeyen': 0, 'itilmemis': {}, 'uzaksiz_dallar': [], 'uzak_yok': False, 'stash': 0, 'yarim': None,
         'ana_depo': None, 'hata': None}
    try:
        r['dal'] = git(depo, 'symbolic-ref', '--short', '-q', 'HEAD', bos_olur=True) or None
        son = git(depo, 'log', '-1', '--format=%ct', bos_olur=True)
        if son:
            r['son_commit'] = int(son)
            r['yeni_commit'] = int(git(depo, 'rev-list', '--count', '--no-merges', f'--since={gun}.days', 'HEAD'))
        durum = git(depo, 'status', '--porcelain', '--ignore-submodules=dirty').splitlines()
        r['izlenmeyen'] = sum(s.startswith('??') for s in durum)
        r['degisen'] = len(durum) - r['izlenmeyen']
        r['uzak_yok'] = not git(depo, 'remote')
        if not r['uzak_yok']:
            # %(upstream:track) ön ektir: "[ahead 2, behind 1]", "[gone]" ya da boş.
            bicim = '%(refname:short)%09%(upstream)%09%(upstream:track)'
            for satir in git(depo, 'for-each-ref', f'--format={bicim}', 'refs/heads').splitlines():
                dal, ust, iz = satir.split('\t')
                if ust and iz != '[gone]':
                    ileri = iz.strip('[]').split(',')[0]
                    if ileri.startswith('ahead '):
                        r['itilmemis'][dal] = int(ileri[6:])
                # Üst dalı yok: commit'leri hiçbir uzak dalda bulunmuyorsa yalnız bu bilgisayardadır.
                elif git(depo, 'rev-list', '-1', f'refs/heads/{dal}', '--not', '--remotes'):
                    r['uzaksiz_dallar'].append(dal)
        r['stash'] = len(git(depo, 'stash', 'list', '--format=%gd', bos_olur=True).splitlines())
        ozel = Path(git(depo, 'rev-parse', '--absolute-git-dir'))
        ortak = Path(depo, git(depo, 'rev-parse', '--git-common-dir')).resolve()
        if ortak != ozel.resolve():
            r['ana_depo'] = str(ortak.parent if ortak.name == '.git' else ortak)
        r['yarim'] = next((ad for dosya, ad in YARIM.items() if (ozel / dosya).exists()), None)
    except (GitHatasi, ValueError, OSError) as hata:
        r['hata'] = str(hata) if isinstance(hata, GitHatasi) else type(hata).__name__
    return r


def tekrari_sil(sonuc):
    """Dallar, stash ve uzak depo ana depo ile ek worktree'lerin ortağıdır; ana depo da tarandıysa orada bir kez yazılır."""
    taranan = {os.path.normcase(r['yol']) for r in sonuc if not r['hata']}
    for r in sonuc:
        if r['ana_depo'] and os.path.normcase(r['ana_depo']) in taranan:
            r.update(itilmemis={}, uzaksiz_dallar=[], uzak_yok=False, stash=0)


def ilk_bes(parcalar):
    fazla = len(parcalar) - 5
    return ', '.join(parcalar[:5]) + (f' ve {fazla} dal daha' if fazla > 0 else '')


def uyarilar(r):
    if r['hata']:
        return [f"okunamadı ({r['hata']})"]
    u = []
    if r['yarim']:
        u.append(f"yarım kalan {r['yarim']}")
    if r['degisen']:
        u.append(f"{r['degisen']} dosyada commit'siz değişiklik")
    if r['izlenmeyen']:
        u.append(f"{r['izlenmeyen']} yeni dosya Git'te değil")
    if r['itilmemis']:
        sirali = sorted(r['itilmemis'].items(), key=lambda x: -x[1])
        u.append('itilmemiş commit: ' + ilk_bes([f'`{dal}` {n}' for dal, n in sirali]))
    if r['uzaksiz_dallar']:
        u.append('yalnız bu bilgisayardaki dal: ' + ilk_bes([f'`{dal}`' for dal in r['uzaksiz_dallar']]))
    if r['uzak_yok']:
        u.append('uzak deposu yok, yedeği yalnız bu bilgisayarda')
    if r['stash']:
        u.append(f"{r['stash']} stash")
    if not r['dal']:
        u.append('hiçbir dalda değil (detached HEAD)')
    return u


def temiz(metin):
    """Klasör adındaki satır sonu ya da denetim karakteri çıktıya yeni satır ekleyemez."""
    return ''.join(c if c.isprintable() else '?' for c in metin).replace('`', "'")


def rapor(sonuc, gun):
    satirlar = [f'# Repo nabzı ({datetime.now():%Y-%m-%d %H:%M})', '']
    acik = [(r, u) for r in sonuc if (u := uyarilar(r))]
    satirlar.append(f'{len(sonuc)} depo tarandı, {len(acik)} tanesinde açık iş var. Fetch yapılmadı.')
    if acik:
        satirlar += ['', '## Açık iş', '']
        satirlar += [f"- **{temiz(r['depo'])}**: {'; '.join(u)}" for r, u in acik]
    aktif = [r for r in sonuc if r['yeni_commit']]
    if aktif:
        satirlar += ['', f'## Son {gun} günde çalışılan', '']
        for r in aktif:
            tarih = datetime.fromtimestamp(r['son_commit'])
            satirlar.append(f"- **{temiz(r['depo'])}**: {r['yeni_commit']} commit, sonuncusu {tarih:%Y-%m-%d}")
    return '\n'.join(satirlar) + '\n'


def main(arg=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('kok', nargs='+', type=Path, help='depo ya da depoların durduğu klasör')
    p.add_argument('--gun', type=int, default=7, help='"son çalışılan" penceresi, gün (varsayılan 7)')
    p.add_argument('--derinlik', type=int, default=2, help='kökün kaç kat altına bakılsın (varsayılan 2)')
    p.add_argument('--json', action='store_true', help='rapor yerine JSON yaz')
    a = p.parse_args(arg)
    if not 1 <= a.gun <= 3650:
        p.error('--gun 1 ile 3650 arasında olmalı')
    if not 0 <= a.derinlik <= 5:
        p.error('--derinlik 0 ile 5 arasında olmalı')
    for akis in (sys.stdout, sys.stderr):
        akis.reconfigure(encoding='utf-8', errors='replace')
    if not shutil.which('git'):
        print('git bulunamadı', file=sys.stderr)
        return 1
    bulunan, eksik = {}, []
    for kok in a.kok:
        kok = kok.expanduser()
        if not kok.is_dir():
            eksik.append(str(kok))
            continue
        for depo in depolar(kok.resolve(), a.derinlik):
            bulunan.setdefault(os.path.normcase(str(depo)), depo)
    for yol in eksik:
        print(f'klasör yok: {temiz(yol)}', file=sys.stderr)
    with ThreadPoolExecutor(max_workers=4) as havuz:
        sonuc = list(havuz.map(lambda d: tara(d, a.gun), bulunan.values()))
    tekrari_sil(sonuc)
    sonuc.sort(key=lambda r: -(r['son_commit'] or 0))
    if a.json:
        print(json.dumps({'tarandi': int(time.time()), 'gun': a.gun, 'depolar': sonuc}, ensure_ascii=False, indent=1))
    else:
        print(rapor(sonuc, a.gun), end='')
    return 1 if eksik else 0


if __name__ == '__main__':
    sys.exit(main())
