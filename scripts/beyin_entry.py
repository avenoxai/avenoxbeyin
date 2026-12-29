#!/usr/bin/env python3
"""Vault-local entry point; configuration contains no credentials."""
import sys

if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    # Keep vault files such as json.py out of standard library imports.
    del sys.path[0]

if __name__ == "__main__" and sys.version_info < (3, 11):
    import os
    import shlex
    import shutil
    import subprocess

    executable = next(filter(None, (shutil.which("python3.%d" % minor) for minor in range(11, 21))), None)
    command = ([executable] if executable else
               (["py", "-3.11"] if os.name == "nt" else ["python3.11"]))
    command.extend(sys.argv)
    example = subprocess.list2cmdline(command) if os.name == "nt" else " ".join(map(shlex.quote, command))
    sys.exit("Beyin için Python 3.11+ gerekir. Desteklenen Python ile yeniden deneyin:\n" + example)

import importlib.util
import json
from pathlib import Path
import unicodedata
sys.dont_write_bytecode = True


_TURKISH_SAMPLE = 'çÇğĞıİöÖşŞüÜ'
_TURKISH_ASCII = str.maketrans(_TURKISH_SAMPLE + 'âÂîÎûÛ', 'cCgGiIoOsSuUaAiIuU')


REPO_URL = 'https://github.com/avenoxai/avenoxbeyin'
DOCS_URL = REPO_URL + '/blob/main/docs/v3/'  # the docs are not installed: a bare docs/v3 path leads nowhere
INSTALL_URL = REPO_URL + '#kurulum'


def python_command():
    """What a person types before beyin.py on this system."""
    if sys.platform != 'win32':
        return 'python3'
    import shutil
    return 'py -3' if shutil.which('py') else 'python'  # Conda, uv and Scoop bring no py launcher


def release_notes_url(result):
    """The notes page of the release a result names; a version outside the stable form gets the releases page."""
    import re
    given, version = result.get('release_url'), str(result.get('version', ''))
    if isinstance(given, str) and given.startswith('https://github.com/avenoxai/'):
        return given
    return REPO_URL + '/releases/' + ('tag/v' + version if re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) else 'latest')


def _part(result, key):
    value = result.get(key)
    return value if isinstance(value, dict) else {}


def _names(values):
    return ', '.join(plain_text(value) for value in values)


def update_lines(result):
    status = result.get('status', 'unknown')
    command = python_command()
    if status == 'available':
        lines = ['Yeni sürüm: ' + str(result['version']),
                 'Sürüm notları: ' + str(result['release_url']),
                 'Güncellemek için: ' + command + ' beyin.py update']
    else:
        messages = {'disabled': 'Sürüm bildirimleri kapalı (bir şey yapmanıza gerek yok).',
                    'unknown': 'Sürüm kontrolü henüz yapılmadı (bir şey yapmanıza gerek yok).',
                    'recovery_required': 'Tamamlanmamış güncelleme veya geri alma var. Kurtarmak için: ' + command + ' beyin.py recover',
                    'unavailable': 'Sürüm kontrolü yapılamadı; güncellik doğrulanmadı.',
                    'up_to_date': 'Beyin güncel: ' + str(result.get('current_version', '?')),
                    'ahead': 'Kurulu sürüm resmi kararlı sürümden ileride.'}
        lines = [messages.get(status, 'Sürüm bilgisi alınamadı.')]
    if result.get('checked_at'):
        from datetime import datetime, timezone
        lines.append('Son kontrol: ' + datetime.fromtimestamp(result['checked_at'], timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M'))
    return lines


def turkish_to_ascii(value):
    """Transliterate Turkish diacritics to ASCII equivalents without introducing '?'.

    NFC first: a decomposed name (as macOS file names often arrive) would keep its combining mark and
    print as 's?'. A mark NFC cannot compose ('İ'.lower() is i + U+0307) is dropped after an ASCII letter."""
    text = unicodedata.normalize('NFC', str(value if value is not None else '?')).translate(_TURKISH_ASCII)
    if not any(unicodedata.combining(ch) for ch in text):
        return text
    kept = []
    for ch in text:
        if unicodedata.combining(ch) and kept and kept[-1].isascii() and kept[-1].isalpha():
            continue
        kept.append(ch)
    return ''.join(kept)


def stream_supports_turkish(stream=None):
    """Return True when stream can encode Turkish diacritics without replacement."""
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, 'encoding', None)
    if not encoding:
        return True
    try:
        _TURKISH_SAMPLE.encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def safe_stream_text(text, stream=None):
    """Adapt text for stream encoding: keep UTF-8 Turkish when supported, else transliterate safely."""
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, 'encoding', None)
    if not encoding:
        return text
    adapted = text if stream_supports_turkish(target) else turkish_to_ascii(text)
    try:
        adapted.encode(encoding)
        return adapted
    except LookupError:
        return adapted.encode('ascii', 'replace').decode('ascii')
    except UnicodeEncodeError:  # composing first keeps decomposed Turkish letters on cp1254/cp857
        return unicodedata.normalize('NFC', adapted).encode(encoding, 'replace').decode(encoding)


def print_human(text, stream=None):
    """Write human output safely for stream encoding without raising UnicodeEncodeError."""
    target = sys.stdout if stream is None else stream
    print(safe_stream_text(terminal_text(text), target), file=target)


# Bidirectional overrides can reorder what a terminal shows (Trojan Source); category Cc covers ESC/BEL.
_BIDI_CONTROLS = frozenset('\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')


# Category Cc is exactly U+0000-U+001F and U+007F-U+009F; newline and tab keep the layout.
_TERMINAL_CONTROLS = {code: '?' for code in [*range(0x20), *range(0x7f, 0xa0), *map(ord, _BIDI_CONTROLS)]
                      if code not in (0x09, 0x0a)}
_ONE_LINE = {**_TERMINAL_CONTROLS, **dict.fromkeys(map(ord, '\n\r\u2028\u2029\x85'), ' / '), 0x09: ' '}


def plain_text(value):
    """One terminal line from stored text: newlines fold, control and bidi characters become '?'."""
    return str(value if value is not None else '?').replace('\r\n', '\n').translate(_ONE_LINE)


def terminal_text(value):
    """Multi-line terminal text: lines and tabs stay, every other control and bidi character becomes '?'."""
    return str(value if value is not None else '?').replace('\r\n', '\n').translate(_TERMINAL_CONTROLS)


def search_index_left_line(result):
    """What a rollback says about a search index it could neither delete nor empty."""
    if not result.get('search_index_left'):
        return ''
    return ('\nArama dizini silinemedi, başka bir program onu açık tutuyor. İçinde notlarının kelimeleri var ve bu sürüm'
            ' onu temizlemez. Açık istemcileri kapatıp bu dosyayı elle sil: ' +
            ', '.join(plain_text(name) for name in result['search_index_left']))


MOVED_VAULT_ERRORS = ('runtime belongs to another vault', 'journal belongs to another vault', 'backup belongs to another vault')


def update_conflict_text(message):
    """Turkish view of the installer's refusal: every blocked file and the next step (#995)."""
    if not isinstance(message, str):
        return None
    outside = 'Managed destination escapes vault: '
    if message.startswith(outside) and ' leads outside the vault' in message:
        return ('Güncelleme durdu, kasada hiçbir dosya değişmedi. Bir bağlantı kasanın dışına çıkıyor: ' +
                plain_text(message[len(outside):].split(' leads outside the vault', 1)[0]) +
                '. Beyin yalnız kasanın içindeki dosyaları yönetir; bağlantının gösterdiği dosyayı ya da '
                'klasörü kasanın içine alıp güncellemeyi yeniden çalıştırın.')
    if message.startswith('cannot write to the state folder'):
        return ('Beyin state klasörüne yazamıyor: disk dolu ya da bu klasöre yazma izni yok. Yer açın ya da klasörün '
                'iznini düzeltin, sonra komutu yeniden çalıştırın. Klasörün yeri .beyin-runtime.json dosyasındaki '
                '"state" değeridir.')
    import re
    unread = re.fullmatch(r"(.+?) is not (UTF-8 \((.*)\)|valid JSON: (.*)|a JSON object .*?); [^;]*This file was not changed\.",
                          message, re.DOTALL)
    if unread:
        name, what, place, slip = unread.groups()
        if what.startswith('UTF-8'):
            said, step = ' UTF-8 olarak kaydedilmemiş', 'Dosyayı düzenleyicinizde UTF-8 kodlamasıyla kaydedip'
        else:
            said, step = ' geçerli JSON değil', 'Dosyadaki yazım hatasını düzeltip'
        detail = place or slip
        return ('Güncelleme durdu: ' + plain_text(name) + said + (' (' + plain_text(detail) + ')' if detail else '') +
                '. Beyin bu dosyayı değiştirmedi. ' + step + ' güncellemeyi yeniden çalıştırın.')
    if not message.startswith(('Reinstall conflict', 'Unmanaged file conflict')):
        return None
    rows, unmanaged = [], False
    for part in message.split('. Nothing was changed', 1)[0].split('; '):
        if part.startswith('Reinstall conflict: managed file changed ') and part.endswith(')'):
            path, _, case = part[len('Reinstall conflict: managed file changed '):-1].rpartition(' (')
            rows.append('  - ' + plain_text(path) + (' (silinmiş)' if case == 'deleted' else ' (değişmiş)'))
        elif part.startswith('Unmanaged file conflict '):
            unmanaged = True
            rows.append('  - ' + plain_text(part[len('Unmanaged file conflict '):]) + ' (kurulum kaydında yok)')
        else:
            return None
    lines = ['Güncelleme durdu, kasada hiçbir dosya değişmedi. Kurulu sürümden farklı dosyalar:', *rows,
             'Bir beceriye kendi metninizi eklediyseniz o metni .agents/skills-local/<beceri-adı>.md '
             'dosyasına taşıyın; hangi satırların ek olduğunu beyin.py doctor --human gösterir. '
             'Dosyaların hepsi kurulu haline dönünce güncellemeyi yeniden çalıştırın.']
    if any(not row.endswith(' (kurulum kaydında yok)') for row in rows):
        lines += ["Ya da Beyin'in metnini tek komutla geri koyun: " + python_command() + ' beyin.py update --restore-changed',
                  'Değiştirdiğiniz hal silinmez, bir kopyası kayıt klasöründe kalır.']
    if any(row.endswith(' (silinmiş)') for row in rows):
        lines.append('Silinmiş dosyalar da aynı komutla geri gelir; notlarınıza dokunmaz.')
    if unmanaged:
        lines.append('Kurulum kaydında olmayan dosyayı kasanın dışına taşıyın; güncelleme yerine kendi dosyasını kurar.')
        if any('.beyin-runtime.json' in row for row in rows):
            lines.append('Aynı kasa klasörünü iki işletim sistemi kullanıyorsa dosyaları taşımayın; güncellemeyi '
                         'kurulumu yapan işletim sisteminde çalıştırın: ' + DOCS_URL + 'MULTI-MACHINE.md')
    return '\n'.join(lines)


OUTSIDE_PARTS = (  # what Beyin writes outside the vault, only when the user set it up, and the command that removes it
    ('Kapı', 'kapi kaldir'), ('Yakala', 'yakala kaldir'), ('`beyin` terminal komutu', 'launcher uninstall'),
    ('genel köprü', 'bridge --harness claude --uninstall (öteki istemciler için claude yerine codex, antigravity ya da opencode)'))


def _human_texts():
    """beyin_v3_human.py: every human text this file does not need for itself.

    Python compiles the file a person or an agent starts on every command; that one comes from the module cache, and
    only for a person. What update, rollback and recover say stays here: they replace that file or run without it."""
    try:
        import beyin_v3_human
        return beyin_v3_human.connect(globals())
    except Exception as exc:  # missing, damaged or from another release
        raise ImportError('beyin_v3_human.py: ' + str(exc), name='beyin_v3_human') from exc


def human_result(result, command, installed_version=None, *, brief=False):
    if result.get('error') and not (command == 'scheduled-check' and 'status' in result):
        if command in ('update', 'rollback', 'recover'):
            conflict = update_conflict_text(result.get('message'))
            if conflict:
                return conflict
        result = with_recovery_hint(result)
        message = str(result.get('message', result['error']))
        if result.get('hint') and (message.startswith(MOVED_VAULT_ERRORS) or ' blocked: source sync ' in message):
            return 'İşlem tamamlanamadı.\n' + terminal_text(result['hint'])  # the hint says it all, in Turkish
        return ('İşlem tamamlanamadı: ' + message + ('\n' + terminal_text(result['hint']) if result.get('hint') else '') +
                ('\nDosya: ' + plain_text(result['file']) if result.get('hint') and result.get('file') and
                 str(result['file']) not in message else ''))
    if command not in ('update', 'rollback', 'recover'):
        return _human_texts().result_text(result, command, installed_version, brief)
    status = result.get('status', '')
    if status == 'recovery_required':
        return '\n'.join(update_lines(result))
    if result.get('verification') == 'metadata_only':
        return '\n'.join(update_lines(result) + ['Yalnız sürüm bilgisi kontrol edildi; paket kurulumu denenmedi.'])
    if command == 'update' and status == 'plan':
        lines = [f"Güncelleme önizlemesi {result['current_version']} -> {result['version']}"]
        rebind = result.get('rebind')
        if isinstance(rebind, dict):  # update --plan --rebind-state
            lines.append('Kayıtlar bu klasöre bağlanacak: ' + plain_text(rebind.get('from')) + ' -> ' + plain_text(rebind.get('to')))
        if result.get('restore_changed'):  # update --plan --restore-changed
            lines.append('Kurulumdaki haline dönecek: ' + _names(result['restore_changed']) +
                         '. Sizin değiştirdiğiniz hali önce kayıt klasörüne kopyalanır.')
        if result.get('restored_deleted'):
            lines.append('Silinmiş, geri konacak: ' + _names(result['restored_deleted']))
        labels = {'added': 'Eklenecek', 'updated': 'Değişecek', 'removed': 'Kaldırılacak'}
        for name, action in result['files'].items():
            if action in labels:
                lines.append(labels[action] + ': ' + name)
        actions = {'register': 'kancaları kaydet', 'enable': 'kancaları etkinleştir',
                   'clean_legacy': 'eski kayıtları temizle', 'skip': 'dokunma', 'retire': 'ürün kaydını kaldır'}
        for part, entry in result.get('hook_ownership', {}).items():
            if entry['state'] == 'on':
                continue  # the default: the preview reads as the previous release's did
            for name, action in entry['files'].items():
                lines.append(f"{part} ({entry['state']}) {name} — {actions.get(action, action)}")
            for name, events in entry.get('registered', {}).items():
                lines.append(f"{part} ({entry['state']}) {name} — Beyin kaydı hala çalışıyor ({', '.join(events)})")
        if result.get('trust_review_files'):
            lines.append('Kanca onayı gerekecek: ' + ', '.join(result['trust_review_files']))
        return '\n'.join(lines)
    if status == 'updated':
        changed = result.get('from_version') != result['version']
        message = ('Beyin güncellendi: ' + str(result.get('from_version', installed_version or '?')) + ' -> ' + str(result['version'])
                   if changed else 'Beyin onarıldı; sürüm aynı: ' + str(result['version']))
        rebound = result.get('rebound')
        if isinstance(rebound, dict):  # update --rebind-state
            message += ('\nKayıtlar bu klasöre bağlandı: ' + plain_text(rebound.get('from')) + ' -> ' + plain_text(rebound.get('to')) +
                        ('\nEski dizinin yedeği: ' + plain_text(rebound['backup']) if rebound.get('backup') else ''))
        launcher = result.get('launcher')
        if isinstance(launcher, dict) and launcher.get('message'):  # the `beyin` command of a moved vault
            message += '\n' + plain_text(launcher['message'])
        for step in result.get('rebound_next') or ():  # what outside the vault still names the old folder
            message += '\n' + plain_text(step)
        restored = _part(result, 'restored_changed')  # update --restore-changed
        if restored.get('files'):
            message += ('\nKurulumdaki haline döndü: ' + _names(restored['files']) +
                        '. Sizin değiştirdiğiniz hali duruyor: ' + plain_text(restored.get('folder', '')))
        if restored.get('put_back'):
            message += '\nSilinmisti, geri kondu: ' + _names(restored['put_back'])

        def step_text(step):
            return (step.get('text') or step.get('summary', '')) + (f" ({step['command']})" if step.get('command') else '')

        steps = result.get('after_update_steps') or []
        privacy = [step for step in steps if is_privacy_step(step)]
        for step in privacy:  # before everything else: it says what may already have left the vault
            message += '\nGizlilik düzeltmesi: ' + step_text(step)
        if changed:
            message += '\nBu sürümde neler değişti: ' + release_notes_url(result)
        others = [step for step in steps if step not in privacy]
        if others:
            message += '\n' + '\n'.join(['Güncelleme sonrası adımlar:'] + ['  - ' + step_text(step) for step in others])
        if result.get('removed'):
            message += '\nHariç tutulan ya da artık kullanılmayan dosyalar kaldırıldı: ' + ', '.join(result['removed']) + '.'
        if result.get('preserved_excluded'):
            message += '\nHariç tutulan ya da artık kullanılmayan, ancak değiştirilmiş dosyalar korundu: ' + ', '.join(result['preserved_excluded']) + '.'
        if result.get('orphaned_legacy_state'):
            message += ('\nYarıda kesilmiş ' + str(len(result['orphaned_legacy_state'])) + ' V2 flush kaydı var (durumu inflight,'
                        ' yazan süreç artık çalışmıyor); engel sayılmadı, dosyalara dokunulmadı.'
                        ' O oturumların özeti daily/ altına yazılmamış olabilir.')
        if result.get('stale_legacy_locks'):
            message += ('\nSahipsiz kalmış ' + str(len(result['stale_legacy_locks'])) + ' V2 kilit klasörü var (prompt_count.*.lock,'
                        ' sekiz günden eski); engel sayılmadı, dokunulmadı.')
    elif status == 'available':
        message = ('Yeni sürüm var: ' + str(result.get('current_version', '?')) + ' -> ' + str(result['version']) +
                   '\nBu sürümde neler değişti: ' + release_notes_url(result) +
                   '\nGüncellemek için: ' + python_command() + ' beyin.py update')
    elif status == 'noop':
        message = 'Beyin güncel: ' + str(result.get('version', installed_version or '?'))
    elif status == 'dismissed':
        message = 'Bu sürümün oturum bildirimi susturuldu: ' + result['version']
    elif status in ('uninstalled', 'rolled_back'):
        message = ('Kurulum geri alındı: Beyin bu klasörden kaldırıldı. Notlarınız duruyor.\nYeniden kurmak için: ' + INSTALL_URL +
                   ('\n' + kept_state_text(result['state_folder']) if result.get('state_folder') else '')
                   if status == 'uninstalled' else 'Önceki sürüme dönüldü: ' + str(result.get('version', '?')))
        kapi = _part(result, 'kapi')
        if kapi.get('hooks') or kapi.get('skills'):
            message += '\nKapı da istemcilerden kaldırıldı.'
        if kapi.get('kept'):
            message += '\nKapıdan geride kalan dosyalar: ' + _names(kapi['kept'])
        if result.get('notice'):  # the hooks that came back name a folder the vault has left
            message += '\n' + plain_text(result['notice'])
        if result.get('kept_user_text'):
            message += '\nKendi eklediğiniz satırlar bu dosyalarda kaldı: ' + _names(result['kept_user_text'])
        if result.get('kept_conflicts'):
            message += ('\nYarım kalan işlemden sonra değişmiş olduğu için dokunulmayan dosyalar: ' + _names(result['kept_conflicts']) +
                        '. İşlem kaydı state klasöründe saklandı: ' + plain_text(str(result.get('abandoned_journal', ''))))
        if result.get('memory_left_in'):
            folder = plain_text(result['memory_left_in'])
            message += ('\nHafıza şu klasörde duruyor, ama kasa eski yerini gösteriyor: ' + folder +
                        '. Bağlamak için kurucuyu --state "' + folder + '" ile çalıştır.')
        message += search_index_left_line(result)
    elif status == 'recovered':
        message = ('Yarım kalan işlem kurtarıldı. Sürüm: ' + str(result.get('version', '?')) +
                   search_index_left_line(result))
    else:
        message = 'İşlem sonucu: ' + str(status or 'tamamlandı')
    if result.get('trust_review_required'):
        message += '\n' + trust_review_line(result.get('trust_review_files'))
    return message


TRUST_REVIEW = {
    '.codex/hooks.json': 'Codex: /hooks (masaüstünde Settings > Hooks) güven incelemesi',
    '.kiro/hooks/beyin-v3.json': 'Kiro: Agent Hooks paneli veya CLI /hooks incelemesi',
    '.agents/hooks.json': 'Antigravity: vault klasörüne güven',
    '.claude/settings.local.json': 'Claude Code: ek inceleme yok',
}


def trust_review_line(files):
    """Name only the clients whose hook definitions changed; an older updater gives no list."""
    changed = [name for name in TRUST_REVIEW if name in (files or ())]
    if not changed:
        return 'Hook tanımı değişti: kullandığın istemcide güven incelemesini tamamla ve yeni oturum aç.'
    return ('Hook tanımı değişti (' + ', '.join(changed) + '). ' +
            '; '.join(TRUST_REVIEW[name] for name in changed) + '. Ardından yeni oturum aç.')


_RECOVERY_REQUIRED_HINT = ('Tamamlanmamış güncelleme veya geri alma var; Beyin dosyaları iki sürüm arasında kalmış olabilir. '
                           'Kurtarmak için: beyin.py recover')


_MISSING_FILES_HINT = ("Kasadaki .claude/scripts klasöründe Beyin dosyaları eksik. Geri getirmek için resmi paketin kurucusunu "
                       "(scripts/install_v3.py) aynı --vault ve --state ile çalıştırın; notlarınıza dokunmaz.")


def is_privacy_step(step):
    """A release's after-update step about a privacy fix: its id starts with `privacy`, or its text with `Gizlilik`."""
    return (str(step.get('id', '')).startswith('privacy') or
            turkish_to_ascii(step.get('text') or step.get('summary', '')).lower().startswith('gizlilik'))


def with_recovery_hint(error):
    """An import failure while an update or rollback journal is pending names the recovery step.

    Files are replaced one at a time: until recover finishes, a module of one release can import a name the
    other release's module lacks. Here for the modules this entry imports and for an older CLI."""
    if (not isinstance(error, dict) or error.get('hint')
            or error.get('error') not in ('ImportError', 'ModuleNotFoundError', 'FileNotFoundError')):
        return error
    try:
        config = read_runtime_pin(Path(__file__).resolve().parent)  # bounded, never blocks, BOM accepted
        raw_state = config.get('state') if isinstance(config, dict) else None
        state = Path(raw_state).expanduser() if isinstance(raw_state, str) and raw_state else None
        import os
        pending = state is not None and state.is_absolute() and os.path.lexists(state / 'update-journal.json')
    except (OSError, ValueError, RuntimeError):
        pending = False
    if not pending:
        # Suggest reinstalling only for a missing Beyin module in the installed scripts folder.
        import re
        named = re.search(r"No module named '(beyin_v3\w*)'|[\\/]\.claude[\\/]+scripts[\\/]+(beyin_v3\w*)\.py",
                          str(error.get('message')))
        if not named or (Path(__file__).resolve().parent / '.claude/scripts' / ((named[1] or named[2]) + '.py')).is_file():
            return error
        return dict(error, hint=_MISSING_FILES_HINT)
    if error['error'] == 'FileNotFoundError':
        return error
    return dict({'status': 'recovery_required', 'command': 'beyin.py recover'}, **error, hint=_RECOVERY_REQUIRED_HINT)


def print_error(error):
    """--json error on stderr with real characters as UTF-8 (#587), like the CLI's print_error.
    Kept here because a broken .beyin-runtime.json fails before the CLI module is loaded."""
    error = with_recovery_hint(error)
    if hasattr(sys.stderr, 'reconfigure'):
        try:
            sys.stderr.reconfigure(encoding='utf-8')
        except (OSError, ValueError):
            pass
    # Keep terminal controls, line separators and lone surrogates escaped.
    text = ''.join(json.dumps(ch)[1:-1] if unicodedata.category(ch) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') else ch
                   for ch in json.dumps(error, ensure_ascii=False))
    try:
        print(text, file=sys.stderr)
    except UnicodeEncodeError:
        print(json.dumps(error, ensure_ascii=True), file=sys.stderr)


def explain_file(exc, vault):
    """{file, hint} when an error is about one settings file; {} otherwise."""
    try:
        _guard_scripts_folder(vault / '.claude/scripts')
        from beyin_v3_files import explain
        return explain(exc)
    except Exception:  # an incomplete runtime folder: the error itself is still reported
        return {}


RUNTIME_PIN_BYTES = 64 * 1024  # the installer writes about a hundred bytes


def read_runtime_pin(vault):
    """The parsed .beyin-runtime.json; a UTF-8 BOM (Notepad, PowerShell 5) is accepted.

    Only a regular file of at most RUNTIME_PIN_BYTES is read, and a pipe or device never blocks the reader.
    Raises OSError or ValueError."""
    import os
    import stat
    path = os.path.join(vault, '.beyin-runtime.json')
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError('.beyin-runtime.json normal bir dosya değil')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
    with open(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError('.beyin-runtime.json normal bir dosya değil')
        data = stream.read(RUNTIME_PIN_BYTES + 1)
    if len(data) > RUNTIME_PIN_BYTES:
        raise ValueError('.beyin-runtime.json beklenenden büyük')
    try:
        return json.loads(data.decode('utf-8-sig'))
    except RecursionError:  # as beyin_v3.load_json: nesting past the decoder's limit is malformed JSON
        raise json.JSONDecodeError('JSON nested too deeply', '', 0) from None


def _guard_scripts_folder(directory):
    """Only Beyin imports get priority. Without the guard, keep the vault behind the standard library."""
    folder = str(directory)
    path = Path(directory) / 'beyin_v3_import_guard.py'
    try:
        guard = sys.modules.get('beyin_v3_import_guard')
        known = getattr(guard, '__file__', None)
        if not known or Path(known).resolve() != path.resolve():
            guard = type(sys)('beyin_v3_import_guard')
            guard.__file__ = str(path)  # read by path, never written back as a bytecode cache
            exec(compile(path.read_bytes(), guard.__file__, 'exec', dont_inherit=True), guard.__dict__)
        protected = guard.protect(folder) is True
    except Exception:  # an older runtime folder without the guard
        protected = False
    if protected:
        sys.modules['beyin_v3_import_guard'] = guard
        if sys.path[:1] != [folder]:
            sys.path.insert(0, folder)
    elif folder not in sys.path:
        sys.path.append(folder)


def _cache_modules(state, vault):
    try:
        sys.modules['beyin_v3_import_guard'].cache_in(state if isinstance(state, str) else None, str(vault))
    except Exception:
        pass  # an older runtime folder: compile, as before


def load_cli(directory):
    """The installed CLI module, loaded from its file like every other entry-point command."""
    spec = importlib.util.spec_from_file_location('beyin_installed_cli', directory / 'beyin_v3_cli.py')
    guard = sys.modules.get('beyin_v3_import_guard')
    if getattr(guard, '_CACHE', [None])[0] is not None:
        guard._use_cache(spec)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    return cli


_GLOBAL_VALUE_FLAGS = frozenset(('--vault', '--state'))
# Dispatched below, not by the installed CLI, and working on exactly the vault and state they are given.
_ENTRY_COMMANDS = frozenset(('bagla', 'ayir', 'durum', 'kapi', 'update', 'rollback', 'recover'))


class UsageError(ValueError):
    """A flag this entry refuses before anything runs; exit 2, as argparse."""


_ALWAYS_JSON_COMMANDS = frozenset(('hook', 'note-read', 'note-edit', 'homepage-create', 'session-writes', 'session-undo', 'receipt-forget-preview',
                                   'receipt-forget', 'observation'))  # observation: the id, reading, quote and code stay together


def _scan_leading_argv(argv):
    """Return the command and whether argparse can safely default to doctor (#955)."""
    left, can_default = iter(argv), True
    for arg in left:
        if arg == '--':
            return next(left, None), False
        if arg in _GLOBAL_VALUE_FLAGS:
            value = next(left, None)
            if value is None or value == '-h' or value.startswith('--'):
                return None, False
        elif not arg.startswith('-') or arg == '-':
            return arg, False
        elif arg.partition('=')[0] not in _GLOBAL_VALUE_FLAGS and arg not in ('--json', '--human'):
            can_default = False
    return None, can_default


def _leading_values(argv):
    """Parse leading flags as argparse does, including abbreviations and repeated values."""
    values, short_json, i = {}, [], 0
    while i < len(argv):
        if argv[i] in ('--j', '--js', '--jso'):  # argparse reads these as --json; only the CLI takes them
            short_json.append(argv[i])
            i += 1
            continue
        typed, inline, value = argv[i].partition('=')
        flag = next((name for name in _GLOBAL_VALUE_FLAGS if len(typed) > 2 and name.startswith(typed)), None)
        if flag is None:
            break
        if not inline:
            i += 1
            if i == len(argv) or (argv[i].startswith('-') and argv[i] != '-'):
                break  # a flag without its value: argparse reports it
            value = argv[i]
        if not value:
            raise UsageError(flag + ' boş olamaz.')
        values[flag] = value
        i += 1
    return values, short_json + argv[i:]


def _refuse_other_vaults_state(cli, vault, state):
    """Check the journals first (#1769). Interrupted updates can leave the engine unable to open the index."""
    def recorded(name):
        try:
            owner = json.loads((state / name).read_text(encoding='utf-8-sig')).get('vault')
        except (OSError, ValueError, AttributeError):
            return None
        if not isinstance(owner, str):
            return None
        try:
            return owner == str(vault) or Path(owner).samefile(vault)
        except (OSError, ValueError):
            return False

    mine = recorded('update-journal.json')
    if mine is None:
        mine = recorded('last-update.json')
        if not mine:
            try:
                cli.load_engine().MemoryStore(state, vault, read_only=True)
                mine = True
            except ValueError as exc:
                if str(exc) == 'runtime belongs to another vault':
                    mine = False
    if mine is False:
        raise ValueError('Bu state klasörü başka bir kasaya ait, hiçbir şey yazılmadı: ' + str(state) +
                         '. Kasa taşındıysa kurucuyu aynı --state ve --rebind-state ile çalıştırın; değilse boş '
                         'bir klasör ya da bu kasanın klasörünü verin.')


def _known_command(cli, name):
    if name in _CLI_COMMANDS:
        return True
    import argparse
    try:
        return any(name in action.choices for action in cli.parser()._actions if isinstance(action, argparse._SubParsersAction))
    except (AttributeError, TypeError):  # an older CLI file: let it answer
        return True


_EVERYDAY = (
    ('context', 'ara "aradığım konu"', 'Notlarda ara'),
    ('recap', 'bugün', 'Bugün ne yapıldığını özetle'),
    ('sync', 'eşitle', 'Notları yeniden oku'),
    ('doctor', 'doktor', 'Bir sorun var mı, sıradaki adım ne?'),
    ('web', 'web ac', 'Notları tarayıcıda göster'),
    ('yakala', 'yakala --help', 'Video, makale ya da dosyayı gelen kutusuna al'),
    ('kapi', 'kapi --help', 'Başka proje klasörlerini bu beyne bağla'),
    ('launcher', 'launcher', 'Her klasörden çalışan `beyin` komutunun durumu'),
    ('preferences', 'ayarlar', 'Ayarları göster ya da değiştir'),
    ('update', 'güncelle', 'Yeni sürüme geç'),
    ('rollback', 'rollback', 'Son güncellemeyi geri al'),
    ('recover', 'recover', 'Yarıda kalan güncellemeyi tamamla'),
    ('kaldir', 'kaldir', "Beyin'in nasıl kaldırılacağını anlat"),
)
_TURKISH_NAMES = {'ara': 'context', 'bugun': 'recap', 'esitle': 'sync', 'doktor': 'doctor', 'ayarlar': 'preferences',
                  'guncelle': 'update'}
# Dispatched here, so the installed CLI's own command list does not hold them.
_ENTRY_ONLY = (('launcher', 'her klasörden çalışan `beyin` komutu: install, status, uninstall'),
               ('update / rollback / recover', 'güncelle, geri al, yarım kalan işlemi tamamla'),
               ('web', 'yerel web görünümü'), ('yakala', 'kaynak yakalama'),
               ('kapi / bagla / ayir / durum', 'başka proje klasörlerini bağlama'), ('kaldir', 'kaldırma adımları'))
_HELP_WORDS = frozenset(('help', 'yardim', 'yardım'))
_REMOVE_WORDS = frozenset(('kaldir', 'kaldır', 'uninstall'))
_ALL_FLAGS = ('--tum', '--tüm')
# Check unfamiliar names against the live parser too. An interrupted update may mix versions.
_CLI_COMMANDS = frozenset((
    'audit', 'bridge', 'chat-trace', 'checkpoint', 'companion-compact', 'context', 'devices', 'doctor', 'feedback', 'goal',
    'history', 'homepage-create', 'hook', 'hook-reconcile', 'ingest', 'ingest-server', 'init', 'jev', 'jev-answer', 'jev-audit',
    'jev-memory', 'jev-review', 'journey', 'learn', 'lint', 'moc', 'mutation-queue', 'note-create', 'note-edit', 'note-read',
    'observation', 'parts', 'preferences', 'project-scope', 'recap', 'receipt', 'receipt-forget', 'receipt-forget-preview',
    'recover-views', 'rehber', 'scheduled-check', 'selftest', 'session-undo', 'session-writes', 'skill-import', 'skill-sync',
    'state-compact', 'sync', 'task-create', 'task-update', 'triage', 'workspace'))
_MEANT = {**_TURKISH_NAMES, 'arama': 'context', 'search': 'context', 'bul': 'context', 'senkron': 'sync', 'onar': 'doctor',
          'status': 'doctor', 'upgrade': 'update', 'ozet': 'recap', 'ayar': 'preferences',
          'settings': 'preferences', 'geri-al': 'rollback', 'gerial': 'rollback', 'kurtar': 'recover',
          'remove': 'kaldir', 'sil': 'kaldir', 'bagla': 'bagla', 'ayir': 'ayir', 'durum': 'durum'}


def help_lines():
    py = python_command() + ' beyin.py '
    width = max(len(typed) for _, typed, _ in _EVERYDAY)
    return ['Beyin: notlarınızı AI ajanınızla kullanmanızı sağlar. Komutları kasa klasöründe çalıştırın.', '',
            *('  ' + py + typed.ljust(width + 2) + about for _, typed, about in _EVERYDAY), '',
            'Bir komutun seçenekleri: ' + py + '<komut> --help', 'Bütün komutlar: ' + py + '--help --tum']


def unknown_command_lines(name):
    """A mistyped command: the closest real one, then the everyday list."""
    import difflib
    typed = turkish_to_ascii(name).lower()
    names = {**{command: command for command in (*_CLI_COMMANDS, *(row[0] for row in _EVERYDAY))}, **_MEANT}
    close = difflib.get_close_matches(typed, names, n=1, cutoff=0.6)
    lines = ["'" + plain_text(name)[:60] + "' diye bir komut yok."]
    if close:
        meant = names[close[0]]
        lines[0] += ' Bunu mu demek istediniz: ' + python_command() + ' beyin.py ' + next(
            (shown for command, shown, _ in _EVERYDAY if command == meant), meant)
    return [*lines, '', *help_lines()]


def kept_state_text(state):
    """What a removal leaves outside the vault. Someone removing Beyin for privacy has to know it."""
    return ('Kayıt klasörü de yerinde kalır; içinde notlarınızın bir kopyası olabilir: ' + plain_text(state) +
            '. Beyin kaldırıldıktan sonra, yeniden kurmayacaksanız bu klasörü kendiniz silin.'
            ' İçinde changed-files klasörü varsa önce onu alın: elle değiştirdiğiniz Beyin dosyalarının tek kopyası odur.')


def removal_lines(vault, state):
    """How to take Beyin out, in order. Printing this removes nothing."""
    import shlex
    import subprocess
    py = python_command()
    quote = (lambda value: subprocess.list2cmdline([str(value)])) if sys.platform == 'win32' else (lambda value: shlex.quote(str(value)))
    return ["Beyin'i kaldırma adımları (bu komut hiçbir şeyi kaldırmaz):",
            '1. Kasanın dışına kurduğunuz bir parça varsa önce onu kaldırın:',
            *('   ' + name + ': ' + py + ' beyin.py ' + command for name, command in OUTSIDE_PARTS),
            '2. Son sürümün beyin-v3-X.Y.Z.zip paketini indirip açın: ' + REPO_URL + '/releases/latest',
            '3. Açtığınız paket klasöründe çalıştırın:',
            '   ' + py + ' scripts/install_v3.py --vault ' + quote(vault) + ' --state ' + quote(state) + ' --uninstall',
            'Notlarınız silinmez. Yeniden kurmak için: ' + INSTALL_URL, kept_state_text(state)]


def rollback_removes_beyin(state):
    """True when undoing the last operation leaves no Beyin: no release was installed before it."""
    for name in ('update-journal.json', 'last-update.json'):  # the order updater.rollback reads them in
        try:
            record = json.loads((Path(state) / name).read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return False  # the rollback itself names the problem
        if not isinstance(record, dict) or not isinstance(record.get('operations'), list):
            return False
        side = 'new' if record.get('direction') == 'rollback' else 'old'
        stamp = next((item for item in record['operations'] if isinstance(item, dict) and item.get('name') == '.beyin-version'), {})
        return side in stamp and stamp[side] is None
    return False


def _confirm_removal(human, state):
    print_human("Dikkat: bu kasada önceki bir Beyin sürümü yok. rollback ilk kurulumu geri alır, yani Beyin'i bu klasörden "
                'kaldırır. Notlarınız silinmez. Yeniden kurmak için: ' + INSTALL_URL + '\n' + kept_state_text(state), sys.stderr)
    if not (human and sys.stdin is not None and sys.stdin.isatty()):
        return True  # an agent or a script asked for exactly this command
    try:
        answer = input(safe_stream_text('Beyin kaldırılsın mı? [e/H] '))
    except (EOFError, KeyboardInterrupt):  # Ctrl-C is how a worried person leaves the question
        print(file=sys.stderr)
        answer = ''
    if turkish_to_ascii(answer).strip().lower() in ('e', 'evet', 'y', 'yes'):
        return True
    print_human('Vazgeçildi; hiçbir şey değişmedi.', sys.stderr)
    return False


def _with_command_name(argv, typed, human):
    command = _TURKISH_NAMES.get(turkish_to_ascii(typed).lower())
    if command is None:
        return argv
    try:
        tail = _leading_values(argv)[1]  # knows the short flags too, so `--v ara sync` keeps its folder
    except UsageError:
        return argv  # reported where the flags are read
    while tail[:1] and tail[0] in ('--', '--j', '--js', '--jso'):
        tail = tail[1:]
    if tail[:1] != [typed]:
        return argv
    at, rest = len(argv) - len(tail), tail[1:]
    if command == 'recap' and not human and not any(item.startswith(('--s', '--u', '--d', '--h', '-h')) for item in rest):
        # On a terminal recap shows today. Through a pipe it shows seven UTC days, which `bugün` does not promise.
        from datetime import date
        today = date.today().isoformat()
        rest = ['--since', today, '--until', today, *rest]
    return [*argv[:at], command, *rest]


def _print_version(as_json):
    """The installed version from .beyin-version, nothing else: no state, index or network (#1374)."""
    import re
    try:
        version = (Path(__file__).resolve().parent / '.beyin-version').read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        version = ''
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):  # a damaged stamp is not echoed
        message = 'Beyin sürümü bilinmiyor: .beyin-version okunamadı veya geçersiz.'
        print(json.dumps({'error': 'VersionUnknown', 'message': message}) if as_json else message, file=sys.stderr)
        return 1
    print(json.dumps({'version': version}) if as_json else 'Beyin ' + version)
    return 0


def _run_user_launcher(vault, args):
    module_path = vault / '.claude/scripts/beyin_v3_user_launcher.py'
    try:
        _guard_scripts_folder(module_path.parent)  # its messages come from the module beside it
    except (OSError, ValueError):
        pass
    spec = importlib.util.spec_from_file_location('beyin_user_launcher', module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.entry(vault, args)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    vault = Path(__file__).resolve().parent
    if argv[:1] == ['user-launch']:
        return _run_user_launcher(vault, argv[1:])
    force_json = '--json' in argv or '--print-config' in argv
    brief = '--human' not in argv
    human = (not brief or sys.stdout.isatty()) and not force_json
    argv = [arg for arg in argv if arg not in ('--human', '--json')]
    if argv[:1] == ['launcher']:
        return _run_user_launcher(vault, argv)
    if argv == ['--version']:
        return _print_version(force_json)
    found_command, default_doctor = _scan_leading_argv(argv)
    if found_command:
        argv = _with_command_name(argv, found_command, human)
        found_command = _scan_leading_argv(argv)[0]
    command = found_command if found_command is not None else 'doctor'
    if command in _ALWAYS_JSON_COMMANDS:
        human = False  # These commands have a JSON contract, including on a terminal.
    guide = command == 'rehber'
    helping = not force_json and (found_command in _HELP_WORDS or
                                  found_command is None and any(arg in ('-h', '--help') for arg in argv))
    everything = helping and any(arg in _ALL_FLAGS for arg in argv)
    removing = found_command in _REMOVE_WORDS
    prose = human or guide or helping or removing or command in ('bagla', 'ayir', 'durum', 'kapi', 'web')
    # Use UTF-8 for pipes on Windows and preserve the terminal's own encoding. What goes to stderr is always text.
    for stream in (sys.stderr, sys.stdout) if prose else (sys.stderr,):
        if hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(**({} if stream.isatty() else {'encoding': 'utf-8'}), errors='replace')
            except (OSError, ValueError):
                pass
    if helping and not everything:  # before the installation is read: help also works beside a broken one
        print_human('\n'.join(help_lines()))
        return 0
    if everything:
        print_human('\n'.join(['Beyin komutlarının tamamı.', *('  ' + name + ': ' + about for name, about in _ENTRY_ONLY), '']))
        argv = [arg for arg in argv if arg not in _ALL_FLAGS]
        if found_command is not None:  # `beyin.py yardim --tum`
            argv[argv.index(found_command)] = '--help'
    installed_version = cli = state = None
    try:
        if guide:  # The beyin skill's steps: text beside the runtime, so no state, index or CLI is needed.
            _guard_scripts_folder(vault / '.claude/scripts')
            import beyin_v3_rehber
            return beyin_v3_rehber.main(argv[argv.index(command) + 1:], vault, force_json, print_error)
        try:  # shown only; a stamp that does not decode is unknown, as in --version
            installed_version = (vault / '.beyin-version').read_text(encoding='utf-8').strip()
        except (OSError, UnicodeError):
            pass
        config_path = vault / '.beyin-runtime.json'
        try:
            if not config_path.is_file():
                raise ValueError('Kurulum ayarı eksik; resmi V3 installer ile bu vault kurulumunu tamamlayın.')
            try:
                config = read_runtime_pin(vault)
            except ValueError as exc:  # JSONDecodeError, UnicodeDecodeError or too large: name the file (#587)
                raise ValueError('Kurulum ayarı okunamadı: .beyin-runtime.json geçerli JSON değil (' + str(exc) + ').') from None
        except (OSError, ValueError) as exc:
            if config_path.is_symlink() or config_path.exists():  # a missing one is an unfinished installation
                exc.beyin_file = str(config_path)
            raise
        directory = vault / '.claude/scripts'
        _guard_scripts_folder(directory)
        raw_state = config.get('state') if isinstance(config, dict) else None
        _cache_modules(raw_state, vault)
        pinned_here = isinstance(raw_state, str) and raw_state and Path(raw_state).expanduser().is_absolute()
        given, rest = _leading_values(argv)
        leading = command if given and rest[:1] == [command] else None
        if leading in ('yakala', 'web'):
            raise UsageError(command + ' komutu --state ve --vault almaz; bu beyin.py dosyasının kasasını ve onun state '
                             'klasörünü kullanır. Bayrakları çıkarıp yeniden çalıştırın.')
        if '--vault' in given and (leading in _ENTRY_COMMANDS or '--state' not in given):
            # Without --state the pin read here would serve the other vault with this vault's state.
            named = Path(given['--vault']).expanduser().resolve()
            if (named.is_dir() or leading in _ENTRY_COMMANDS) and not (named.is_dir() and named.samefile(vault)):
                raise ValueError('--vault bu kasayı göstermiyor: ' + str(named) +
                                 '. Başka bir kasa için o kasadaki beyin.py dosyasını çalıştırın.')
        def own_state():
            return cli.resolve_state(vault, Path(raw_state)) if pinned_here else cli.default_state(vault)

        if '--state' in given:
            state = Path(given['--state'])  # chosen for this run: the pin is not used, so nothing to warn about
        else:
            cli = load_cli(directory)
            state, pinned_state = own_state(), None
            if pinned_here:
                try:
                    pinned_state = Path(raw_state).expanduser().resolve()
                except (OSError, ValueError, RuntimeError):
                    pass
            # Warn on stderr when a synced or edited pin does not apply to this machine.
            if state == pinned_state:
                pass
            elif command in ('receipt-forget-preview', 'receipt-forget'):
                print("Receipt preview uses this machine's default state directory.", file=sys.stderr)
            elif pinned_here:
                print('Uyarı: yabancı varsayılan state yolu bu makinenin yerel state klasörüne çözümlendi: ' +
                      plain_text(state) + '. Kalıcı düzeltme: bu makinede install_v3.py ile kur.', file=sys.stderr)
            else:
                print('Uyarı: .beyin-runtime.json içindeki state yolu (' + plain_text(raw_state) + ') bu makinede '
                      'mutlak bir yol değil; vault başka bir işletim sisteminden eşitlenmiş olabilir. Bu makinenin '
                      'varsayılan state klasörü kullanılıyor: ' + plain_text(state) + '. Kalıcı düzeltme: bu makinede '
                      'install_v3.py ile kur; hook komutları da böylece bu makineye bağlanır. Aynı kasa klasörünü '
                      'iki işletim sistemi kullanıyorsa kurma, komutlara --state ver: ' + DOCS_URL + 'MULTI-MACHINE.md', file=sys.stderr)
        if leading in _ENTRY_COMMANDS:
            argv = rest
            if '--state' in given:
                # These commands bypass cli.main and must also work during an interrupted update.
                import os
                import re
                if os.name != 'nt' and re.match(r'(?:[A-Za-z]:|\\|%\w+%(?:$|[\\/]))', given['--state']):
                    raise ValueError('--state cannot be a Windows drive or network path on POSIX. Pass a local --state path.')
                cli = load_cli(directory)
                state = state.expanduser().resolve()
                if cli.state_inside_vault(state, vault):
                    raise ValueError('--state must be outside the vault')
                own = own_state()
                if (command == 'bagla' or rest[:2] == ['kapi', 'kur']) and state != own.resolve():
                    # The bridge messages and the skill Kapi writes name beyin.py without a state.
                    raise UsageError('Kapının yazdığı komutlar --state taşımaz; ' + ' '.join(rest[:2 if command == 'kapi' else 1]) +
                                     ' yalnız bu makinede beyin.py komutunun kendi seçtiği klasörle çalışır: ' + str(own))
            if leading != 'update' or '--rebind-state' not in rest:  # the update checks a move itself
                _refuse_other_vaults_state(cli, vault, state)
        if removing:
            text = '\n'.join(removal_lines(vault, state))
            print(json.dumps({'status': 'manual', 'message': text}, indent=2)) if force_json else print_human(text)
            return 0
        own_command, own_args = argv[0] if argv else None, (['--json'] if force_json else []) + argv[1:]
        if own_command == 'yakala':
            import beyin_v3_yakala as yakala
            return yakala.main(own_args, vault=vault, state=state)
        if own_command in ('bagla', 'ayir', 'durum', 'kapi'):
            import beyin_v3_kapi as kapi
            return kapi.main(argv, vault=vault, state=state, as_json=force_json)
        if argv and argv[0] == 'web':
            import beyin_v3_web as web
            return web.main(own_args, vault=vault, state=state, cli=cli)
        if own_command in ('update', 'rollback', 'recover'):
            import argparse
            import beyin_v3_update as updater
            class _UpdateArgumentParser(argparse.ArgumentParser):
                def error(self, message):
                    if force_json:
                        print_error({'error': 'SystemExit', 'message': message})
                        self.exit(2)
                    super().error(message)

            parser = _UpdateArgumentParser()
            parser.add_argument('command', choices=('update', 'rollback', 'recover'))
            mode = parser.add_mutually_exclusive_group()
            mode.add_argument('--check', action='store_true')
            mode.add_argument('--plan', action='store_true')
            parser.add_argument('--package', type=Path)
            parser.add_argument('--metadata-only', action='store_true')
            parser.add_argument('--dismiss')
            parser.add_argument('--rebind-state', action='store_true',
                                help='the vault folder was moved or renamed: bind its state to this path')
            parser.add_argument('--restore-changed', action='store_true',
                                help='put changed Beyin files back to the installed text, keeping a copy of each')
            args = parser.parse_args(argv)
            repairs = {name: True for name in ('rebind_state', 'restore_changed') if getattr(args, name)}
            if args.command != 'update' and (args.check or args.plan or args.package or args.metadata_only or args.dismiss is not None
                                             or repairs):
                parser.error('update options require the update command')
            if repairs and (args.check or args.metadata_only or args.dismiss is not None):
                parser.error('--rebind-state and --restore-changed cannot use --check, --metadata-only or --dismiss')
            if args.metadata_only and (not args.check or args.package or args.dismiss is not None):
                parser.error('--metadata-only requires --check and cannot use --package or --dismiss')
            if args.dismiss is not None and (args.check or args.plan or args.package):
                parser.error('--dismiss cannot use --check, --plan or --package')
            if args.command == 'update':
                import beyin_v3_releases as releases
                package = args.package.expanduser() if args.package is not None else None
                if args.metadata_only: result = releases.check(vault, state)
                elif args.dismiss is not None: result = releases.dismiss(vault, state, args.dismiss)
                elif args.plan: result = updater.update(vault, state, package, preview=True, **repairs)
                else: result = updater.update(vault, state, package, args.check, **repairs)
            elif args.command == 'rollback':
                if not force_json and rollback_removes_beyin(state) and not _confirm_removal(human, state):
                    return 1
                result = updater.rollback(vault, state)
                if result.get('status') == 'uninstalled':
                    result = dict(result, reinstall=INSTALL_URL, state_folder=str(state))
            else: result = updater.recover(vault, state)
            if human:
                print_human(human_result(result, command, installed_version))
            else:
                print(json.dumps(result, ensure_ascii=True, indent=2))
            return 0
        cli = cli or load_cli(directory)
        if found_command is not None and not force_json and not everything and not _known_command(cli, found_command):
            print_human('\n'.join(unknown_command_lines(found_command)), sys.stderr)
            return 2
        cli_args = (['--vault', str(vault)] + ([] if '--state' in given else ['--state', str(state)]) +
                    (['--json'] if force_json else []) + argv + (['doctor'] if default_doctor else []))
        if command in ('recap', 'journey') and human:
            cli_args.append('--human')
        if not human or 'return_result' not in cli.main.__code__.co_varnames:  # half way back to 3.8.1 or older: JSON
            return cli.main(cli_args)
        result, code = cli.main(cli_args, return_result=True)
        try:
            message = human_result(result, command, installed_version, brief=brief)
        except Exception as exc:
            # A result without a text (history returns a list), or a half-updated runtime folder whose texts are missing
            # or of another release: JSON, not a failed command.
            message = ('İşlem tamamlanamadı; ayrıntı için aynı komutu --json ile çalıştır.'
                       if code and isinstance(exc, (ValueError, TypeError, AttributeError))
                       else json.dumps(result, ensure_ascii=True, indent=2))
        print_human(message, sys.stderr if code else sys.stdout)
        return code
    except Exception as exc:
        error = {'error': type(exc).__name__, 'message': str(exc)}
        if command in ('receipt-forget-preview', 'receipt-forget'):
            error = {'error': 'PreviewError', 'message': 'Could not load local receipt preview configuration'}
        elif state is not None and str(exc).startswith(MOVED_VAULT_ERRORS) and hasattr(cli, 'moved_vault_hint'):
            hint = cli.moved_vault_hint(state, vault)
            if not str(exc).startswith('backup') or 'Eski yol: ' + str(vault) + '\n' not in hint:
                error['hint'] = hint  # records bound here with only an older backup elsewhere have no such way out
        elif state is not None and hasattr(cli, 'state_write_refused') and cli.state_write_refused(exc, state):
            error['hint'] = cli.STATE_WRITE_REFUSED_HINT  # update, rollback and the other commands that never reach the CLI
        for key, value in explain_file(exc, vault).items():
            error.setdefault(key, value)
        if human:
            print_human(human_result(error, command, installed_version), sys.stderr)
        else:
            print_error(error)
        return 2 if isinstance(exc, UsageError) else 1


if __name__ == '__main__':
    raise SystemExit(main())
