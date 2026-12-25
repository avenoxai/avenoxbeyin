#!/usr/bin/env python3
"""Geçiştirme denetçisi: arızayı nedeni bulunmadan kapatan cevap için Stop kancası.

Cevapta bir arıza sözcüğü geçiyorsa `claude -p` ile bir yargıç modele sorar: arıza yaşanmış mı, nedeni
yazılmış mı, arayış kapanmış mı? Varsayılan mod `rapor`: yalnız sayar, turu durdurmaz. `engelle` modunda
nedensiz kapatılan arıza turu bir kez geri çevirir.

    python3 gecistirme.py --durum DIR [--mod engelle]   (Stop JSON'u stdin'den)

Yalnız Python standart kütüphanesi. Kayda cevap metni yazılmaz.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time

MODEL = 'opus'  # küçük model ölçümde yetmedi (README)
SURE = 15  # sn; ayardaki kanca süresi bundan uzun olmalı
ARIZA = re.compile(
    r"düş(?:tü|en|üyor)|hata(?:sı|yı|lı)?\b|takıl|çök(?:tü|müş)|zaman aşımı|başarısız|durmuş|bozul|bozuk"
    r"|yanlış (?:git|yaz|kay|seç|aç)|gitmemiş|çalışmıyor|kopmuş|donmuş|donuyor"
    r"|\bfail|\berrors?\b|\bcrash|\bbroken?\b|\bhangs?\b|\bhung\b|\bstuck\b|\btime(?:d |-)?outs?\b|\bflak[ey]"
    r"|(?:not|n['’]t) work", re.I)
GEREKCE = (
    'Cevabın bir arızayı nedenini bulmadan kapatıyor: {ariza}. Şimdi:\n'
    '1. Kaydını oku, nedeni birincil kaynakta gör; yeniden üretmen gerekiyorsa kopyada yap.\n'
    '2. Tahminini sına: yalnız o nedeni değiştirince arıza gidip geliyor mu?\n'
    '3. Aynı sınıftan başka vaka var mı bak; vakayı değil sınıfı düzelt.\n'
    '4. Bulamazsan ne denediğini ve neyi elediğini yaz; "ana dalda da düşüyor", "geçici", "yeniden denedim, geçti" '
    'neden değildir.\n'
    'Nedeni zaten biliyorsan cevaba tek cümleyle ekle. Bu uyarı yanlışsa cevabı aynen yeniden ver. '
    'Kullanıcının dilinde yaz.')


def mutlak_girdi(girdi):
    """PATH girdisi mutlak mı? Boş, göreli ve (Windows'ta) sürücüsüz girdiler bulunduğun klasör demektir."""
    girdi = girdi.strip().strip('"')
    return bool(girdi) and os.path.isabs(girdi) and (os.name != 'nt' or bool(os.path.splitdrive(girdi)[0]))


def yoldan_bul(ad):
    """`ad` programının PATH'teki mutlak yolu ya da None.

    shutil.which Windows'ta önce bulunduğun klasöre bakar ve göreli PATH girdilerini her yerde izler.
    Burada yalnız mutlak PATH girdileri taranır, bulunduğun klasörü gösteren girdi de atlanır."""
    yol_listesi = os.environ.get('PATH')
    if yol_listesi is None:
        yol_listesi = os.defpath
    try:
        burasi = os.path.normcase(os.path.realpath(os.getcwd()))
    except (OSError, ValueError):
        burasi = None
    adlar = [ad]
    if os.name == 'nt':
        uzantilar = [u for u in (os.environ.get('PATHEXT') or '.COM;.EXE;.BAT;.CMD').split(os.pathsep) if u.strip()]
        if not any(ad.lower().endswith(u.lower()) for u in uzantilar):
            adlar = [ad + u for u in uzantilar]
    for girdi in yol_listesi.split(os.pathsep):
        girdi = girdi.strip().strip('"')
        if not mutlak_girdi(girdi):
            continue
        try:
            if burasi is not None and os.path.normcase(os.path.realpath(girdi)) == burasi:
                continue
        except (OSError, ValueError):
            continue
        for aday in adlar:
            tam = os.path.join(girdi, aday)
            if os.path.isfile(tam) and os.access(tam, os.X_OK):
                return tam
    return None


def cocuk_ortami(ek=None):
    """Alt sürecin ortamı: göreli ve bulunduğun klasörü gösteren PATH girdileri çıkarılır, Windows'ta CWD araması kapatılır."""
    ortam = dict(os.environ)
    if ek:
        ortam.update(ek)
    if 'PATH' in ortam:
        try:
            burasi = os.path.normcase(os.path.realpath(os.getcwd()))
        except (OSError, ValueError):
            burasi = None
        temiz = []
        for g in ortam['PATH'].split(os.pathsep):
            temiz_g = g.strip().strip('"')
            if not mutlak_girdi(temiz_g):
                continue
            try:
                if burasi is not None and os.path.normcase(os.path.realpath(temiz_g)) == burasi:
                    continue
            except (OSError, ValueError):
                continue
            temiz.append(g)
        ortam['PATH'] = os.pathsep.join(temiz)
    if os.name == 'nt':
        ortam['NoDefaultCurrentDirectoryInExePath'] = '1'
    return ortam


def yargica_sor(metin):
    """Yargıcın ham çıktısı. Mesaj stdin'den gider: claude.cmd çok satırlı argümanı keser."""
    claude = yoldan_bul('claude')
    if not claude:
        raise FileNotFoundError('claude')
    istem = Path(__file__).resolve().parent / 'istem.txt'
    windows = os.name == 'nt'
    surec = subprocess.Popen(
        [claude, '-p', '--model', MODEL, '--system-prompt-file', str(istem), '--tools', '', '--setting-sources', '',
         '--strict-mcp-config', '--no-session-persistence'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding='utf-8', errors='replace',
        # Oturumun CLAUDE_CODE_EFFORT_LEVEL=max ayarı yargıca geçerse SURE dolar, çağrının bedeli yine ödenir.
        env=cocuk_ortami({'BEYIN_V3_SKIP': '1', 'CLAUDE_CODE_EFFORT_LEVEL': 'medium'}),
        **({'creationflags': subprocess.CREATE_NO_WINDOW} if windows else {'start_new_session': True}))
    try:
        return surec.communicate('MESAJ:\n' + metin[-6000:], timeout=SURE)[0]
    except subprocess.TimeoutExpired:
        if windows:  # claude.cmd'nin başlattığı node da ölmeli
            taskkill = os.path.join(os.environ.get('SystemRoot') or r'C:\Windows', 'System32', 'taskkill.exe')
            subprocess.run([taskkill, '/F', '/T', '/PID', str(surec.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(surec.pid, signal.SIGKILL)
        surec.wait()
        raise


def karar(cikti):
    """('dur', arıza), ('gec', '') ya da ('anlasilmadi', ''). Satırları çelişen yargı durdurmaz."""
    # Yargıç alan adını ve değerini Türkçe harfle de yazabilir (ARAYIŞ, TAHMİN).
    alan = {ad[:4]: deger.strip(' *`-') for ad, deger in
            re.findall(r'^\W*(ARIZA|NEDEN|ARAYI[SŞ]|KARAR)\W*:(.*)$', cikti, re.M)}
    if 'KARA' not in alan:
        return 'anlasilmadi', ''
    ariza = alan.get('ARIZ', '')
    if (alan['KARA'].startswith('DUR') and alan.get('NEDE', '').startswith(('TAHM', 'YOK'))
            and alan.get('ARAY', '').startswith('KAPANDI') and ariza.lower() not in ('', 'yok', 'arıza yok', 'none')):
        return 'dur', ariza[:200]  # bu metin ajana geri döner
    return 'gec', ''


def stop(olay, durum, mod):
    metin = olay.get('last_assistant_message') or ''
    # Claude Code, geri çevrilen turda stop_hook_active verir: ikinci kez sorulmaz.
    if olay.get('stop_hook_active') or os.environ.get('BEYIN_V3_SKIP') == '1' or not ARIZA.search(metin):
        return
    bas, ariza = time.monotonic(), ''
    try:
        sonuc, ariza = karar(yargica_sor(metin))
    except (OSError, subprocess.SubprocessError) as hata:
        sonuc = type(hata).__name__
    durum.mkdir(parents=True, exist_ok=True)
    with open(durum / 'olaylar.jsonl', 'a', encoding='utf-8') as cikis:
        cikis.write(json.dumps({'zaman': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                                'oturum': olay.get('session_id'), 'sonuc': sonuc, 'mod': mod,
                                'sn': round(time.monotonic() - bas, 1)}) + '\n')
    if sonuc == 'dur' and mod == 'engelle':
        print(json.dumps({'decision': 'block', 'reason': GEREKCE.format(ariza=ariza)}))


def main():
    # Kancanın kendi arızası turu durdurmaz. SystemExit: argparse'ın 2 kodunu Claude Code "durdur" sayar.
    try:
        ayr = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        ayr.add_argument('--durum', type=Path, required=True, help='olay kaydının klasörü')
        ayr.add_argument('--mod', choices=('rapor', 'engelle'), default='rapor')
        args = ayr.parse_args()
        durum = args.durum.absolute()
        os.chdir(Path(__file__).resolve().parent)  # `claude` proje klasöründe aranmasın, orada çalışmasın
        stop(json.loads(sys.stdin.buffer.read()), durum, args.mod)
    except (Exception, SystemExit) as hata:
        print(f'gecistirme-denetcisi: {hata}', file=sys.stderr)


if __name__ == '__main__':
    main()
