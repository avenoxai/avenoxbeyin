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
    # "hatasını", "hatadan", "hatayla" arızadır; "hatasız", "Hatay" ve "Hataylı" değildir
    r"düş(?:tü|en|üyor|müş)|\bhata(?!sız|y(?!(?:ı|a|la)\b))|takıl|çök(?:tü|müş|üyor|en)|zaman aşımı|başarısız|durmuş|bozul|bozuk"
    r"|yanlış (?:git|yaz|kay|seç|aç)|gitmemiş|çalışmıyor|kop(?:tu|muş|an)|don(?:du\b|muş|uyor)"
    r"|geçmedi\b|çalışmadı\b|patladı\b"
    # Arızanın adı hiç geçmeyebilir: "yeniden denedim, geçti", "ana dalda da var"
    r"|(?:yeniden|tekrar) (?:dene(?:dim|dik|yince)|çalıştır(?:dım|dık|ınca))|ikinci (?:deneme|sefer)de|ana dalda da\b"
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


def yargica_sor(metin):
    """Yargıcın ham çıktısı. Mesaj stdin'den gider: claude.cmd çok satırlı argümanı keser."""
    claude = shutil.which('claude')
    if not claude:
        raise FileNotFoundError('claude')
    windows = os.name == 'nt'
    surec = subprocess.Popen(
        [claude, '-p', '--model', MODEL, '--system-prompt-file', 'istem.txt', '--tools', '', '--setting-sources', '',
         '--strict-mcp-config', '--no-session-persistence'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding='utf-8', errors='replace',
        # Oturumun CLAUDE_CODE_EFFORT_LEVEL=max ayarı yargıca geçerse SURE dolar, çağrının bedeli yine ödenir.
        env={**os.environ, 'BEYIN_V3_SKIP': '1', 'CLAUDE_CODE_EFFORT_LEVEL': 'medium'},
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
    metin = (olay.get('last_assistant_message') or '')[-6000:]
    # Claude Code, geri çevrilen turda stop_hook_active verir: ikinci kez sorulmaz.
    if olay.get('stop_hook_active') or os.environ.get('BEYIN_V3_SKIP') == '1' or not ARIZA.search(metin):
        return
    bas, ariza = time.monotonic(), ''
    try:
        sonuc, ariza = karar(yargica_sor(metin))
    except (OSError, subprocess.SubprocessError) as hata:
        sonuc = type(hata).__name__
    kayit = durum / 'olaylar.jsonl'
    try:
        durum.mkdir(parents=True, exist_ok=True)
        with open(kayit, 'a', encoding='utf-8') as cikis:
            cikis.write(json.dumps({'zaman': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                                    'oturum': olay.get('session_id'), 'sonuc': sonuc, 'mod': mod,
                                    'sn': round(time.monotonic() - bas, 1)}) + '\n')
    except OSError as hata:
        neden = ('bir dosya değil, klasör. Klasörü başka yere taşı.' if os.path.isdir(kayit) else
                 f'yok ve klasörüne yazma izni yok. Klasörün iznini düzelt: '
                 f'{next(p for p in kayit.parents if os.path.exists(p))}'
                 if isinstance(hata, PermissionError) and not os.path.exists(kayit) else
                 'için yazma izni yok. Dosyanın iznini düzelt.' if isinstance(hata, PermissionError) else
                 f'yazılamadı ({type(hata).__name__}). --durum yolunu ve diski denetle.')
        raise RuntimeError(f'{kayit} {neden}') from None
    if sonuc == 'dur' and mod == 'engelle':
        print(json.dumps({'decision': 'block', 'reason': GEREKCE.format(ariza=ariza)}))


def main():
    for akis in (sys.stdout, sys.stderr):
        if hasattr(akis, 'reconfigure'):
            akis.reconfigure(encoding='utf-8', errors='replace')
    # Kancanın kendi arızası turu durdurmaz. SystemExit: argparse'ın 2 kodunu Claude Code "durdur" sayar.
    try:
        ayr = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        ayr.add_argument('--durum', type=Path, required=True, help='olay kaydının klasörü')
        ayr.add_argument('--mod', choices=('rapor', 'engelle'), default='rapor')
        args = ayr.parse_args()
        durum = args.durum.expanduser().absolute()
        os.chdir(Path(__file__).resolve().parent)  # `claude` proje klasöründe aranmasın, orada çalışmasın
        stop(json.loads(sys.stdin.buffer.read()), durum, args.mod)
    except (Exception, SystemExit) as hata:
        print(f'gecistirme-denetcisi: {hata}', file=sys.stderr)


if __name__ == '__main__':
    main()
