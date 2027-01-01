"""Opt-in encrypted Git backups, invoked only by the installed 'yedek' command."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from beyin_v3_managed import within
from beyin_v3_scheduled import _lock
import beyin_v3_yedek_files as files
import beyin_v3_yedek_git as transport
import beyin_v3_yedek_pack as pack


def parser():
    cli = argparse.ArgumentParser(prog='beyin.py yedek', description='Şifreli yedek. Yerel notlar açık kalır.')
    commands = cli.add_subparsers(dest='action', required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, allow_abbrev=False)

    scope = command('kapsam', 'Yedeğe girecek dosyaları gönderim yapmadan say')
    scope.add_argument('--liste', action='store_true', help='Özel adları da ekranda gösterir')
    init = command('kur', 'Anahtarı oluştur ve dene. İlk gönderim için ayrıca al çalıştır')
    init.add_argument('--depo', required=True, help='Boş özel GitHub deposu veya yerel yalın Git deposu')
    init.add_argument('--anahtar', type=Path, required=True, help='Kasa dışında yeni dosya yolu')
    init.add_argument('--mevcut', action='store_true', help='Yeni anahtar oluşturmak yerine mevcut age dosyasını dene')
    init.add_argument('--yenile', action='store_true', help='Yeni boş depoya geç. Eski depo ve anahtar korunur')
    init.add_argument('--ayri-git', action='store_true', help='Mevcut Git geçmişi ve düz metin gönderimleri ayrı yönetiliyor')
    command('durum', 'Son gönderim ve geri yükleme bilgilerini yerelde oku')
    command('al', 'Şifrele ve değişiklikleri gönder').add_argument('--tam', action='store_true', help='Önbelleği kullanma')
    auto = command('otomatik', 'Ayrı süreçte düzenli yedekle. Durdurmak için Ctrl+C')
    auto.add_argument('--dakika', type=int, default=60, help='Gönderimler arası bekleme, en az 5 dakika')
    restore = command('ac', 'Kurtarılan dosyaları yeni bir klasöre yaz')
    restore.add_argument('--anahtar', type=Path, required=True, help='Kurtarma anahtarı dosyası')
    restore.add_argument('--hedef', type=Path, required=True, help='Henüz var olmayan, kasa dışında bir klasör')
    restore.add_argument('--depo', help='Kayıtlı depodan farklıysa veya bu yeni bir cihazsa gerekli')
    restore.add_argument('--surum', help='Belirli bir yedeğin tam Git commit kimliği')
    trust = restore.add_mutually_exclusive_group()
    trust.add_argument('--kanit', help='Yedek alırken verilen SHA-256 doğrulama kodu')
    trust.add_argument('--kaynak-guvenilir', action='store_true', help='Bağımsız doğrulama kodu olmadan kaynağa güven')
    return cli


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _json(path, default=None):
    if path.is_symlink():
        raise ValueError('Yerel yedek ayarı bağlantı olamaz.')
    if not path.exists():
        return default
    try:
        value = json.loads(path.read_bytes())
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise ValueError('Yerel yedek kaydı okunamadı.')
    return value


def _outside(path, vault, state):
    path = path.expanduser()
    if path.is_symlink():
        raise ValueError('Bağlantı yerine doğrudan bir dosya veya klasör yolu kullan.')
    path = path.resolve()
    if within(path, vault) or within(path, state):
        raise ValueError('Kasadan ve yerel durum klasöründen ayrı bir yol seç.')
    return path


def _in_git(path):
    return any(os.path.lexists(parent / '.git') for parent in (path, *path.parents))


def _remote(address, vault, state):
    remote = transport.validate_remote(address)
    if Path(remote).is_absolute():
        path = _outside(Path(remote), vault, state)
        if within(vault, path) or within(state, path):
            raise ValueError('Ayrı bir Git deposu seç.')
    return remote


def _identity(path, vault, state, remote):
    path = _outside(path, vault, state)
    if (_in_git(path.parent) or not path.parent.is_dir()
            or Path(remote).is_absolute() and within(path, Path(remote))):
        raise ValueError('Anahtar için Git dışında, var olan özel bir klasör seç.')
    return path


def _setup(args, vault, state, home, current):
    remote = _remote(args.depo, vault, state)
    if current and (not args.yenile or remote == current['remote']):
        raise ValueError('Zaten kurulu. Yeni hedef için --yenile ve ayrı bir boş depo gerekli.')
    if _in_git(vault) and not args.ayri_git:
        raise ValueError('Kasa Git içinde. Önce açık gönderimleri durdur. Yedek eski geçmişi korumaz. '
                         'Mevcut Git işlemlerini ayrı yönetiyorsan --ayri-git ile onayla.')
    identity = _identity(args.anahtar, vault, state, remote)
    recipient = pack.setup(identity, create=not args.mevcut)
    config = {'vault': str(vault), 'remote': remote, 'recipient': recipient,
              'profile': os.urandom(16).hex(), 'separate_git': args.ayri_git}
    files.write_file(home / 'config.json', pack.encode(config), mode=0o600)
    return {'status': 'ready', 'message': 'Deneme başarıyla açıldı. Henüz gönderim yapılmadı. '
            'Anahtarı ayrı bir yerde sakla. Kapsamı kontrol edip yedek al komutunu çalıştır.'}


def _restore(args, vault, state, home, config, last):
    remote = _remote(args.depo or config.get('remote'), vault, state)
    identity = _identity(args.anahtar, vault, state, remote)
    target = _outside(args.hedef, vault, state)
    if (os.path.lexists(target) or not target.parent.is_dir() or _in_git(target.parent)
            or Path(remote).is_absolute() and within(target, Path(remote))):
        raise ValueError('Git dışında yeni bir hedef seç. Üst klasör var olmalı.')
    proof = args.kanit
    if not proof and not args.kaynak_guvenilir and remote == config.get('remote'):
        if not args.surum or args.surum == last.get('revision'):
            proof = last.get('proof')
    if not args.kaynak_guvenilir and not re.fullmatch('[0-9a-f]{64}', proof or ''):
        raise ValueError('Bağımsız doğrulama için --kanit gerekli. Ayrıntılar için yedek ac --help çalıştır.')
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        store = Path(tmp)
        revision = transport.fetch(store, remote, args.surum)
        count, actual = pack.restore(store, target, identity, proof)
    verified = bool(proof)
    if config and remote == config['remote'] and verified:
        files.write_file(home / 'verified.json', pack.encode({'proof': actual, 'at': _now()}))
    return {'status': 'restored', 'files': count, 'revision': revision, 'verified_source': verified,
            'message': 'Dosyalar yeni klasöre yazıldı. Kullanmadan önce kişisel gizlilik ayarlarını yeniden kur.'}


def _run(args, vault, state, home):
    external = args.action == 'ac' and args.depo and (args.kanit or args.kaynak_guvenilir)
    config = {} if external else _json(home / 'config.json', {})
    if config and config['vault'] != str(vault) and not (args.action == 'kur' and args.yenile):
        raise ValueError('Bu yedek ayarı başka bir kasaya ait.')
    if args.action == 'kur':
        return _setup(args, vault, state, home, config)
    if config and not re.fullmatch('[0-9a-f]{32}', config['profile']):
        raise ValueError('Yerel yedek kaydı geçersiz.')
    profile = home / config['profile'] if config else None
    if profile and (profile.is_symlink() or (profile / 'cache').is_symlink()):
        raise ValueError('Yedek alanı bağlantı olamaz.')
    independent = (getattr(args, 'tam', False) or
                   args.action == 'ac' and (args.kanit or args.kaynak_guvenilir))
    last = _json(profile / 'last.json', {}) if profile and not independent else {}
    if args.action == 'ac':
        return _restore(args, vault, state, home, config, last)
    if not config:
        raise ValueError('Önce yedek kur ile bir hedef belirle.')
    if args.action == 'durum':
        verified = _json(home / 'verified.json', {})
        return {'status': 'configured', 'last_push': last.get('at'), 'revision': last.get('revision'),
                'proof': last.get('proof'), 'files': len(last.get('files', {})),
                'last_restore': verified.get('at') if verified.get('proof') == last.get('proof') else None,
                'pending': (profile / 'pending').exists()}
    profile.mkdir(mode=0o700, exist_ok=True)
    files.write_file(profile / 'pending', b'1')
    if not config['separate_git'] and _in_git(vault):
        raise ValueError('Kasa artık Git içinde. Açık gönderimleri denetle.')
    if _remote(config['remote'], vault, state) != config['remote']:
        raise ValueError('Yedek hedefi değişti.')
    manifest, changed = pack.publish(vault, state, profile, config, last)
    manifest['at'] = _now()
    files.write_file(profile / 'last.json', pack.encode(manifest), mode=0o600)
    files.remove_file(profile / 'pending')
    result = {'status': 'saved', 'files': len(manifest['files']), 'encrypted': changed,
              'revision': manifest['revision'], 'proof': manifest['proof'],
              'message': 'Gönderim tamamlandı. Kurtarma için sürüm kimliğini ve doğrulama kodunu depodan ayrı sakla.'}
    # The push and its local record are complete. Retry stale cache cleanup on the next backup.
    try:
        for item in (profile / 'cache').iterdir():
            if re.fullmatch(r'[a-f0-9]{32}\.age', item.name) and item.name not in manifest['objects']:
                files.remove_file(item)
    except OSError:
        result['warning'] = 'cache_cleanup_failed'
        result['message'] += ' Eski önbellek temizlenemedi. Sonraki yedekte yeniden denenecek.'
    return result


def execute(args, vault, state):
    if args.action == 'kapsam':
        skipped = []
        selected = files.scan(vault, state, skipped=skipped)
        result = {'status': 'preview', 'files': len(selected), 'bytes': sum(s[2] for s in selected.values()),
                  'skipped': len(skipped), 'vault_in_git': _in_git(vault)}
        if args.liste:
            result.update(included=sorted(selected), excluded=sorted(skipped))
        return result
    home = state / 'yedek'
    if home.is_symlink() or (home / 'lock').is_symlink() or _in_git(home):
        raise ValueError('Yedek ayarlarını Git dışında ayrı bir yerel durum klasöründe tut.')
    if args.action == 'durum':
        if not (home / 'config.json').exists():
            return {'status': 'off'}
        return _run(args, vault, state, home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (home / 'lock').open('a+b') as lock:
        if not _lock(lock):
            raise ValueError('Başka bir yedek işlemi sürüyor.')
        return _run(args, vault, state, home)


def _human(result):
    status = result['status']
    if status == 'off':
        return 'Şifreli yedek kapalı. Başlamak için beyin.py yedek kur --help çalıştır.'
    if status == 'preview':
        lines = [f"{result['files']} dosya ({result['bytes']} bayt) seçildi. "
                 f"{result['skipped']} dosya veya klasör kapsam dışında."]
        if result['vault_in_git']:
            lines.append('Kasa Git içinde. Mevcut gönderimler açık metin içerebilir.')
        for field, prefix in [('included', '+'), ('excluded', '-')]:
            lines.extend(prefix + ' ' + json.dumps(name, ensure_ascii=False) for name in result.get(field, []))
        return '\n'.join(lines)
    lines = [result['message']] if 'message' in result else []
    if status == 'configured':
        lines += ['Son gönderim: ' + (result['last_push'] or 'henüz yok'),
                  'Bu sürümün doğrulanmış kurtarma denemesi: ' + (result['last_restore'] or 'henüz yok')]
        if result['pending']:
            lines.append('Son deneme tamamlanmadı. Yeniden yedek al.')
    if status == 'restored' and not result['verified_source']:
        lines.append('Kaynak bağımsız olarak doğrulanmadı.')
    for key, label in [('files', 'Dosya'), ('encrypted', 'Yeniden şifrelenen'),
                       ('revision', 'Sürüm'), ('proof', 'Doğrulama kodu')]:
        if result.get(key) is not None:
            lines.append(f'{label}: {result[key]}')
    return '\n'.join(lines)


def main(argv, vault, state, human=False):
    args = parser().parse_args(argv)
    auto = args.action == 'otomatik'
    if auto and not 5 <= args.dakika <= 10080:
        raise ValueError('Bekleme 5 ile 10080 dakika arasında olmalı.')
    if args.action in ('otomatik', 'al') and hasattr(os, 'nice'):
        try:
            os.nice(10)
        except OSError:
            pass
    while True:
        try:
            result = execute(args, vault, state)
            code = 0
        except Exception as exc:
            message = (str(exc) if type(exc) is ValueError else
                       'Yedek işlemi tamamlanamadı. Dosya izinlerini, boş alanı ve yedek ayarlarını kontrol et.')
            result, code = {'status': 'error', 'message': message}, 1
        text = _human(result) if human else json.dumps(result, indent=2)
        print(text, file=sys.stderr if code else sys.stdout, flush=True)
        if not auto:
            return code
        try:
            time.sleep(args.dakika * 60)
        except KeyboardInterrupt:
            return 0
