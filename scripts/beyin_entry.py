#!/usr/bin/env python3
"""Vault-local entry point; configuration contains no credentials."""
import sys

if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    # Python put this script's folder, the vault root, first on sys.path. Nothing is imported from
    # the notes folder, and a stray json.py there must not replace the standard library.
    del sys.path[0]

if __name__ == "__main__" and sys.version_info < (3, 11):
    import os
    import shlex
    import shutil
    import subprocess

    # Match a versioned interpreter even when an older python3 occurs first on PATH.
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



JEV_MODES = {'off': 'kapalı', 'shadow': 'gölge', 'on': 'açık'}
_DOCTOR_JEV_MODES = {'off': 'kapalı', 'shadow': 'gölge', 'on': 'açık'}
_TURKISH_SAMPLE = 'çÇğĞıİöÖşŞüÜ'
_TURKISH_ASCII = str.maketrans({
    'ç': 'c', 'Ç': 'C',
    'ğ': 'g', 'Ğ': 'G',
    'ı': 'i', 'İ': 'I',
    'ö': 'o', 'Ö': 'O',
    'ş': 's', 'Ş': 'S',
    'ü': 'u', 'Ü': 'U',
    # Circumflex vowels of older spelling (Kâğıt, hâlâ) show up in note names and text.
    'â': 'a', 'Â': 'A', 'î': 'i', 'Î': 'I', 'û': 'u', 'Û': 'U',
})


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


def jev_mode(mode, provider):
    """Laya is shadow-only: a saved or hand-edited `on` still runs as shadow."""
    if provider == 'laya' and mode in ('shadow', 'on'):
        return 'gölge (yalnız)'
    return JEV_MODES.get(mode, 'bilinmiyor')


def _doctor_jev_mode(mode, provider):
    """Plain Turkish Jev mode label for doctor --human."""
    if provider == 'laya' and mode in ('shadow', 'on'):
        return 'gölge (yalnız)'
    return _DOCTOR_JEV_MODES.get(mode, 'bilinmiyor')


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


def openrouter_calibration_lines(result):
    """Which OpenRouter answers may change results: only the measured model's (jev status)."""
    block = result.get('openrouter') or {}
    model, measured = ascii_text(block.get('model')), ascii_text(block.get('measured_model'))
    calibration = result.get('calibration')
    if calibration == 'measured':
        return ['OpenRouter: puanlar yalnız ölçülen model (' + measured + ') cevap verdiğinde sonucu değiştirir.']
    if calibration == 'checked_per_answer':
        return ['OpenRouter modeli ' + model + ' başka bir sürüme geçebilir: puanlar yalnız cevabı ' + measured +
                ' verdiğinde uygulanır; başka modelin cevabı gölge moddaki gibi yalnız kaydedilir.']
    return ['OpenRouter modeli ' + model + ' ölçülmedi: puanları gölge moddaki gibi yalnız kaydedilir, sonuçları '
            'değiştirmez. Ölçülen model: ' + measured + '.']


def google_calibration_lines(result):
    """Which Gemini Decisions models may change results: the configured one, if measured (jev status)."""
    block = result.get('google') or {}
    model = ascii_text(block.get('model'))
    if result.get('calibration') == 'measured':
        return ['Google (Gemini Decisions): eşikler ' + model + ' üzerinde ölçüldü. Cevap modeli bildirmez; '
                'önce kendi notlarında gölge modla bak.']
    measured = ', '.join(ascii_text(m) for m in block.get('measured_models') or []) or '?'
    return ['Google modeli ' + model + ' ölçülmedi: puanları gölge moddaki gibi yalnız kaydedilir, sonuçları '
            'değiştirmez. Ölçülen modeller: ' + measured + '.']


def openai_calibration_lines(result):
    """OpenAI Decisions: no model is measured yet, so its scores never change results (jev status)."""
    block = result.get('openai') or {}
    model = ascii_text(block.get('model'))
    measured = ', '.join(ascii_text(m) for m in block.get('measured_models') or []) or 'yok'
    if result.get('calibration') == 'checked_per_answer':
        return ['OpenAI (Decisions): puanlar yalnız ölçülen modelin (' + measured + ') cevaplarında sonucu değiştirir.']
    return ['OpenAI modeli ' + model + ' ölçülmedi: puanları jev on iken de gölge moddaki gibi yalnız kaydedilir, '
            'sonuçları değiştirmez. Ölçülen modeller: ' + measured + '.']


def missing_policy_paths(policy):
    """A mistyped .beyin-remote.json entry matches nothing; say so in the human line too."""
    missing = len(policy.get('missing_folders') or []) + len(policy.get('missing_files') or [])
    return '; bulunamayan: ' + str(missing) if missing else ''


def jev_lines(result):
    """Shared by the jev command and the doctor summary; reads only reported fields."""
    lines = []
    laya = result.get('provider') == 'laya'
    if result.get('automatic_model_calls'):
        lines.append('Otomatik bağlam açık: her turda istemin ve en fazla 8 aday iç ya da kamu notunun başlığı ile'
                     ' sorguya göre notun herhangi bir bölümünden seçilen en fazla 600 karakterlik pasaj görünümü '
                     + ('yerel Laya sunucusuna' if laya else 'sağlayıcıya') +
                     ' gider. Özel notlar gönderilmez.')
        if result.get('context_mode_notice'):
            lines.append("Uyarı: otomatik bağlam yalnız 'context_mode: turn' ile çalışır; şu anki ayar '" +
                         ascii_text(result.get('context_mode', '?')) + "' (etkinleştirmek için: beyin.py preferences --context-mode turn).")
        if laya and not result.get('auto_context_applied'):
            lines.append('Laya yalnız gölge modda çalışır: otomatik bağlam puanları yalnız kaydedilir, bağlamı değiştirmez.')
    if laya:
        if result.get('mode_refused') == 'laya_shadow_only':
            lines.append('jev.json açık mod istiyor ama Laya yalnız gölge modda çalışır; sonuçlar değişmez.'
                         ' Açık mod için: jev on --provider typesafe.')
        if result.get('mode', 'off') != 'off':
            lines.append('Laya yerel sunucusu: ' + ascii_text(result.get('laya', {}).get('base_url')) +
                         '; LAYA_HOST=127.0.0.1 ile başlat. Puanlar ölçüm için kaydedilir, sonuçları değiştirmez.')
    elif result.get('mode', 'off') != 'off' and not result.get('key_present'):
        lines.append(ascii_text(result.get('key_variable') or 'TYPESAFE_API_KEY') + ' yok: çağrılar yerel sonuca düşer.')
    if (result.get('vercel') or {}).get('missing'):
        lines.append('Vercel için eksik ya da kullanılamaz: ' + ascii_text(', '.join(result['vercel']['missing'])) +
                     '. VERCEL_API_KEY ve VERCEL_BASE_URL birlikte verilmeden istek gönderilmez.')
    if result.get('provider') == 'openrouter' and result.get('mode', 'off') != 'off':
        lines += openrouter_calibration_lines(result)
    if result.get('provider') == 'google' and result.get('mode', 'off') != 'off':
        lines += google_calibration_lines(result)
    if result.get('provider') == 'openai' and result.get('mode', 'off') != 'off':
        lines += openai_calibration_lines(result)
    elif (result.get('mode', 'off') != 'off' and result.get('calibration_notice')
          and result.get('provider') not in ('google', 'openrouter', 'laya')):
        lines.append('Model ölçülmedi: puanlar jev on iken de yalnız kaydedilir, sonuçları değiştirmez.')
    policy = result.get('remote_policy') or {}
    if policy.get('status') == 'error':
        lines.append('Uzak paylaşım kuralı (.beyin-remote.json) geçersiz: ' + plain_text(policy.get('error')) +
                     '. Düzeltilene kadar Jev isteği yapılmaz.')
    elif policy.get('status') == 'ok':
        lines.append('Yalnız yerelde kalan (.beyin-remote.json): ' + str(len(policy.get('local_only_folders', []))) +
                     ' klasör, ' + str(len(policy.get('local_only_files', []))) + ' dosya' +
                     missing_policy_paths(policy) + '.')
    server = result.get('server')
    if isinstance(server, dict) and server.get('checked'):
        if server.get('reachable') and server.get('pinned_model_loaded'):
            lines.append('Laya sunucusu hazır (' + ascii_text(server.get('device')) + ').')
        elif server.get('reachable'):
            lines.append('Laya sunucusu cevap veriyor ama sabitlenen model yüklü değil.')
        else:
            lines.append('Laya sunucusuna ulaşılamadı: çağrılar yerel sonuca düşer.')
    elif isinstance(server, dict) and server.get('reason') == 'not_applicable':
        lines.append('--check yalnız laya sağlayıcısında sunucuyu yoklar.')
    return lines


def ascii_text(value):
    """Human lines stay ASCII even if a field ever carries something else; ESC/BEL become '?'."""
    text = str(value if value is not None else '?').encode('ascii', 'replace').decode('ascii')
    return ''.join('?' if unicodedata.category(ch) == 'Cc' else ch for ch in text)


def turkish_to_ascii(value):
    """Transliterate Turkish diacritics to ASCII equivalents without introducing '?'.

    NFC first: a decomposed name (s + U+0327, as macOS file names often arrive) would keep
    its combining mark and print as 's?'. A mark NFC cannot compose stays after an ASCII
    letter ('İ'.lower() is i + U+0307) and is dropped, so it does not print as 'i?'.
    """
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


def plain_text(value):
    """One terminal line from stored text: newlines fold, control and bidi characters become '?'."""
    text = str(value if value is not None else '?').replace('\r\n', '\n')
    return ''.join(' / ' if ch in '\n\r\u2028\u2029\x85' else ' ' if ch == '\t' else
                   '?' if unicodedata.category(ch) == 'Cc' or ch in _BIDI_CONTROLS else ch for ch in text)


# Category Cc is exactly U+0000-U+001F and U+007F-U+009F; newline and tab keep the layout.
_TERMINAL_CONTROLS = {code: '?' for code in [*range(0x20), *range(0x7f, 0xa0), *map(ord, _BIDI_CONTROLS)]
                      if code not in (0x09, 0x0a)}


def terminal_text(value):
    """Multi-line terminal text: lines and tabs stay, every other control and bidi character becomes '?'."""
    return str(value if value is not None else '?').replace('\r\n', '\n').translate(_TERMINAL_CONTROLS)


def state_location_lines(location, *, include_foreign_pin=True):
    """Doctor lines for the state_location warnings (#113); information only, never a status.

    include_foreign_pin=False is the attention count: a pin written on another machine is left out
    while this machine has its own installation, and counted when it has none (a lost state).
    """
    if not isinstance(location, dict):
        return []
    codes = {str(warning).split(':', 1)[0] for warning in location.get('warnings') or []}
    foreign = codes & {'pinned_state_not_absolute', 'foreign_default_state'}
    not_installed = bool(foreign) and location.get('installed_at_effective_state') is False
    if 'foreign_default_state' in codes:
        # Both only restate that this machine does not use that pin; it was not moved.
        codes.difference_update(('pinned_state_empty', 'effective_state_differs'))
    if foreign and not include_foreign_pin and not not_installed:
        codes.difference_update(foreign, ('pinned_in_package_container',))
    prefix = 'State konumu (bilgi): '  # docs/v3/UPDATE.md step 7 tells users to look for this prefix
    lines = []
    if 'note_folder_refused' in codes:
        lines.append(prefix + 'bu istemci kasadaki .beyin-note-write klasörünü açamıyor; not yazma komutları burada'
                     ' çalışmaz. Klasör yalnız sizin hesabınıza açık oluşturulur, sandbox içindeki istemci bu erişimi'
                     ' almayabilir. İzinleri genişletmeyin; komutu sandbox dışında ya da normal bir terminalde çalıştırın.')
    if 'journal_folder_refused' in codes:
        lines.append(prefix + 'bu istemci state içindeki markdown-journal klasörünü açamıyor. note-create,'
                     ' task-create, task-update, receipt, observation approve ve checkpoint içindeki makbuz burada yazılamaz;'
                     ' sync çalışır ama yarım kalmış bir yazmayı tamamlayamaz. İzinleri genişletmeyin; komutu sandbox dışında ya da normal bir terminalde çalıştırın.')
    if 'state_split' in codes:
        lines.append(prefix + 'bu kasa için paket yönlendirmesinin iki tarafında da kurulu bir state klasörü var (' +
                     ', '.join(plain_text(root) for root in location.get('sibling_state_roots') or []) +
                     '). Oturumun hangi yarıyı okuduğu paket içinde çalışıp çalışmamasına bağlı;'
                     ' güncel olanı seçip taşıyın: https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/UPDATE.md')
    if 'pinned_in_package_container' in codes:
        lines.append(prefix + 'sabitlenmiş state klasörü MSIX paket kapsayıcısının (Packages\\...\\LocalCache) içinde;'
                     ' paket sıfırlanır ya da başka kimlikle kurulursa bu yol kaybolur. Taşıma: https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/UPDATE.md')
    if 'pin_resolves_elsewhere' in codes:
        lines.append(prefix + 'sabitlenmiş yol bu süreçte başka bir dizine çözümleniyor (' +
                     plain_text(location.get('pinned_resolves_here_to')) +
                     '). doctor komutunu paket içinden ve dışından çalıştırıp karşılaştırın.')
    if 'pinned_state_not_absolute' in codes:
        lines.append(prefix + '.beyin-runtime.json içindeki state yolu bu makinede mutlak bir yol değil; başka bir'
                     ' işletim sisteminden eşitlenmiş olabilir. beyin.py bu makinenin varsayılan state klasörünü'
                     ' kullanıyor. Kurulum dosyaları makineye özeldir, eşitlemeyin: https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md')
    if 'foreign_default_state' in codes:
        lines.append(prefix + '.beyin-runtime.json içindeki state yolu başka bir kullanıcının ya da bilgisayarın varsayılan'
                     ' klasörü; kasa oradan eşitlenmiş ya da taşınmış olabilir. beyin.py bu makinenin varsayılan state klasörünü'
                     ' kullanıyor. Kurulum dosyaları makineye özeldir, eşitlemeyin: https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md')
    if not_installed:
        lines.append(prefix + 'bu makinenin state klasöründe kurulum kaydı yok. Kasayı buraya taşıdıysanız ya da state klasörü'
                     ' silindiyse kurulumu bu makinede yenileyin; aynı klasörü iki işletim sistemi açıyorsa kurmayın:'
                     ' https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md')
    if 'pinned_state_empty' in codes:
        lines.append(prefix + 'sabitlenmiş state klasöründe kurulum bulunamadı. Klasör taşındıysa kurucuyu yeni'
                     ' --state ile yeniden çalıştırın.')
    if 'effective_state_differs' in codes:
        lines.append(prefix + 'bu çalışma sabitlenmiş konum yerine başka bir state klasörünü okuyor.')
    return lines


def receipt_line_endings_lines(report):
    """Doctor line for the receipt line-ending warning (#205); information only, never a status."""
    if isinstance(report, dict) and report.get('status') == 'warning':
        return ['Oturum kaydı satır sonu (bilgi): core.autocrlf=true ve receipts/ sabitlenmemiş; başka makineden gelen'
                ' oturum kayıtları CRLF ile çıkıp çakışma hatasına yol açabilir.'
                ' .gitattributes dosyasına "receipts/** -text" ekleyin: https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md']
    return []


def _stored_sync_count(result, key):
    newest = result.get('sync_privacy')  # the newer of the hook's sync and the last `sync` a person ran
    if isinstance(newest, dict):
        count = newest.get(key)
        return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0
    health = result.get('hook-health.json') if isinstance(result.get('hook-health.json'), dict) else {}
    sync_info = health.get('sync') if isinstance(health.get('sync'), dict) else {}
    count = sync_info.get(key)
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def privacy_open_count(result):
    """How many notes the last stored sync left open although a property reads like a wish to hide them."""
    return _stored_sync_count(result, 'privacy_open_count')


def privacy_spelling_count(result):
    """How many notes the last stored sync kept private or read through a non-standard spelling (#963).

    doctor carries only this count, never the paths; `sync` names the notes.
    """
    return max(_stored_sync_count(result, 'privacy_frontmatter_count') - privacy_open_count(result), 0)


def sync_copy_lines(result):
    """Sync lines for file-sync copies (#205): a stamped copy is out of the index, a numbered one is only listed."""
    lines = []
    stamped = [w for w in result.get('warnings') or [] if isinstance(w, dict) and str(w.get('reason', '')).startswith('file sync')]
    for warning in stamped:
        lines.append('Senkron çakışma kopyası indekse alınmadı: ' + plain_text(warning.get('source')) +
                     '. Asıl notla karşılaştır, doğru tarafı tut, diğerini sil.')
    for candidate in result.get('sync_copy_candidates') or []:
        same = candidate.get('same_content')
        lines.append('Olası senkron kopyası: ' + plain_text(candidate.get('source')) + ' / ' + plain_text(candidate.get('original')) +
                     {True: ' (içerik aynı)', False: ' (içerik farklı)'}.get(same, '') +
                     '. İkisi de indekste; gerçek bir notsa adını değiştir, kopyaysa birini sil.')
    extra = (result.get('sync_copy_candidate_count') or 0) - len(result.get('sync_copy_candidates') or [])
    if extra > 0:
        lines.append('+' + str(extra) + ' olası kopya daha; ayrıntı için --json.')
    return lines


def search_index_left_line(result):
    """What a rollback says about a search index it could neither delete nor empty."""
    if not result.get('search_index_left'):
        return ''
    return ('\nArama dizini silinemedi, başka bir program onu açık tutuyor. İçinde notlarının kelimeleri var ve bu sürüm'
            ' onu temizlemez. Açık istemcileri kapatıp bu dosyayı elle sil: ' +
            ', '.join(plain_text(name) for name in result['search_index_left']))


def passage_cache_lines(passages):
    """The sync --passages line: whether prompt-context jobs now find a complete cache."""
    status = passages.get('status')
    if status == 'complete':
        return ['Pasaj önbelleği hazır: ' + str(passages.get('records', 0)) + ' kayıt, ' +
                str(passages.get('seconds', 0)) + ' sn.']
    if status == 'pending':
        return ['Pasaj önbelleği tamamlanamadı: durum klasörüne yazılamıyor, başka bir süreç onu kullanıyor ya da bir güncelleme '
                'yarım kalmış. Biraz sonra yeniden dene.']
    return ['Pasaj önbelleği kurulamadı: ' + plain_text(str(passages.get('error', status))) + '.']


# The privacy warnings of sync, in the words of its human output; the JSON keeps the engine's text.
_PRIVACY_REASONS = (
    (r"'(?P<a>.+)' does not keep this note private - .*",
     "'{a}' alanı bu notu gizlemiyor. Gizlemek için üst bilgiye visibility: private yazın"),
    (r"the header starts below an empty line, .*",
     'üst bilgi boş bir satırın altında başladığı için notu gizlemiyor. İlk --- satırının üstündeki boş satırları silin'),
    (r"a visibility line outside the header does not keep .*",
     'visibility satırı üst bilginin dışında kaldığı için notu gizlemiyor. Notun en üstüne, iki --- satırının arasına '
     'visibility: private yazın'),
    (r"privacy frontmatter alias '(?P<a>.+)' is non-standard; .*",
     "'{a}' standart alan değil; not özel sayıldı. Yerine visibility: private yazın"),
    (r"privacy tag '(?P<a>.+)' in '(?P<b>.+)' is not a visibility gate by itself; .*",
     "'{b}' içindeki '{a}' etiketi yüzünden not özel sayıldı. visibility: private satırını da ekleyin"),
    (r"conflicting visibility keys \((?P<a>.+)\); .*",
     'birbiriyle çelişen görünürlük alanları var ({a}); not özel sayıldı. Yalnız visibility: private kalsın'),
    (r"duplicate visibility keys \((?P<a>.+)\); using 'visibility: (?P<b>\w+)' .*",
     'görünürlük alanı birden çok kez yazılmış ({a}); visibility: {b} geçerli. Tek satır bırakın'),
    (r"non-standard visibility spelling '(?P<a>.+)'; reading it as 'visibility: (?P<b>\w+)' .*",
     "'{a}' yazımı visibility: {b} diye okundu. Küçük harfle visibility: {b} yazın"),
    (r"non-standard '(?P<a>\w+)' spelling \((?P<b>.+)\); a restricting value wins .*",
     '{a} alanı standart dışı yazılmış ({b}); kısıtlayan değer geçerli. Küçük harfle tek bir {a} bırakın'),
    (r"non-standard trust marker '(?P<a>.+)'; .*",
     "'{a}' yazımı güvenilmeyen kaynak sayıldı. trust: untrusted yazın"),
)


def privacy_reason_text(reason):
    """One sync privacy warning in plain Turkish; a text this release does not know stays as it is."""
    import re
    for pattern, text in _PRIVACY_REASONS:
        match = re.fullmatch(pattern, str(reason or ''), re.S)
        if match:
            return text.format_map({key: plain_text(value) for key, value in match.groupdict().items()})
    return plain_text(reason)


REMOTE_ONLY_TEXT = ('Bu işaret notu, metni dışarı gönderen isteğe bağlı parçalardan (Jev, web köprüsü gibi) saklar; '
                    'kullandığınız AI istemcisi (Claude, Codex) notu yine görür. '
                    'Ondan da gizlemek için üst bilgiye visibility: private yazın.')


def remote_only_line(count, sources=()):
    """Notes marked against remote sending that the AI client still reads; [] when there is none."""
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        return []
    named = ', '.join(plain_text(source) for source in sources) + (' ve ' + str(count - len(sources)) + ' not daha'
                                                                   if count > len(sources) else '') if sources else ''
    return ['Uzak gönderim (bilgi): ' + str(count) + ' notta remote_allowed: false ya da sensitivity: sensitive gibi bir işaret '
            'var ama visibility: private yok' + (' (' + named + ')' if named else '') + '. ' + REMOTE_ONLY_TEXT]


def privacy_summary_lines(result):
    """Doctor's one line about what stays out: how many notes are private, which folders are never searched."""
    privacy = result.get('privacy') if isinstance(result.get('privacy'), dict) else {}
    boundary = result.get('boundary') if isinstance(result.get('boundary'), dict) else {}
    folders = privacy.get('unsearched_folders') or boundary.get('sensitive_excluded') or []
    deeper = privacy.get('unsearched_subfolder_count') or 0  # counted, never named: the path can be the secret
    private = privacy.get('private_notes')
    parts = [str(private) + ' not'] if private or (folders or deeper) and private == 0 else []
    if folders or deeper:
        names = [plain_text(name) for name in folders[:5]] + ([str(len(folders) - 5) + ' klasör daha'] if len(folders) > 5 else [])
        parts.append('aranmayan klasörler: ' + ' ve '.join(filter(None, (
            ', '.join(names), str(deeper) + ' alt klasör' if deeper else ''))))
    lines = ['Özel: ' + ', '.join(parts) + ' (bilgi).' + (
        ' Bu klasörlerin adı yerleşik gizlilik süzgecine takılıyor; içlerindeki notlar aranmaz ve hatırlanmaz. Not başka bir '
        'klasöre taşınırsa ya da klasörün adı değişirse aranır.' if folders or deeper else '')] if parts else []
    return lines + remote_only_line(privacy.get('remote_only_notes'))


def privacy_frontmatter_lines(result):
    """Sync lines for non-standard privacy frontmatter warnings (#963)."""
    items = [w for w in result.get('warnings') or []
             if isinstance(w, dict) and w.get('kind') == 'privacy_frontmatter']
    if not items:
        return []
    lines = []
    # A note that asks to be hidden and is open comes first, and every one of them is named: doctor sends
    # the user here for those names.
    items.sort(key=lambda w: 'does not keep this note private' not in str(w.get('reason')))
    shown = max(5, sum('does not keep this note private' in str(w.get('reason')) for w in items))
    for warning in items[:shown]:
        lines.append('Gizlilik uyarısı (' + plain_text(warning.get('source')) + '): ' +
                     privacy_reason_text(warning.get('reason')) + '.')
    if len(items) > shown:
        lines.append('+' + str(len(items) - shown) + ' gizlilik uyarısı daha; ayrıntı için --json.')
    return lines


def named_rows(names, count, private):
    """The first three names of a doctor list; private notes are counted, never named."""
    names, private = names[:3], private or 0
    more = count - private - len(names)
    return (', '.join(names + ([str(private) + ' özel not'] if private else [])) +
            (' ve ' + str(more) + ' tane daha' if more > 0 else ''))


def supersedes_lines(issues, count, private=0):
    """Present existing sync/doctor findings only; do not guess or remember a target."""
    issues = issues or []
    count = max(count or 0, len(issues))
    if not count:
        return []

    def field(value):
        text = plain_text(value)
        return text[:157] + '...' if len(text) > 160 else text

    reasons = {'ambiguous supersedes reference': 'birden fazla notla eşleşiyor',
               'unresolved supersedes reference': 'hedef bulunamadı',
               'supersedes reference points to the note itself': 'notun kendisine işaret ediyor',
               'supersedes reference is part of a cycle': 'döngünün parçası'}
    lines = ['Supersedes uyarısı: ' + str(count) + ' referans şu anda hiçbir notu emekli etmiyor; '
             'daha önce emekli edilen notlar yeniden bağlama girebilir.']
    for issue in issues[:3]:
        reason = issue.get('reason')
        lines.append('  - ' + field(issue.get('source')) + ' -> ' + field(issue.get('value')) +
                     ' (' + field(reasons.get(reason, reason)) + ')')
    if private:
        lines.append('  - ' + str(private) + ' referans özel notlarda; o notların adını sync yazar.')
    more = count - (private or 0) - min(3, len(issues))
    if more > 0:
        lines.append('+' + str(more) + ' referans daha.')
    lines.append('Hedefi ve yönü kontrol edin; doğru notu açık id veya tam kasa yoluyla belirtin. Ayrıntı: --json.')
    return lines


# beyin_v3_homepages reasons in plain Turkish; a text this release does not know stays as it is.
_HOMEPAGE_REASONS = (
    ('an empty fact cannot be filled', 'boş bir bilgi sayfadan doldurulamaz; değeri esas nota yazın, sayfaya yeniden null yazın'),
    ('keep the selected fact scalar type', 'yeni değer eskisiyle aynı türde olmalı (sayı yerine sayı, true yerine false gibi); '
     'sayfadaki eski değeri geri koyun'),
    ('homepage-create did not select this field', 'bu alan bu sayfada düzenlemeye açılmamış; değeri esas nota yazın ve '
     'sayfadaki değişikliği geri alın'),
    ('selected source identity or scope changed', 'esas notun kimliği, projesi, görünürlüğü ya da durumu değişmiş'),
    ('selected source must be a separate indexed', 'esas not indekste yok; taşınmış, silinmiş ya da okunamıyor olabilir'),
    ('homepage or selected note disappeared', 'sayfa ya da esas not eşitleme sırasında kayboldu'),
    ('select an existing facts.', 'bu bilgi esas notta artık yok'),
    ('homepage fields require single-line', 'değer tek satırlık metin, sayı ya da true/false olmalı'),
    ('ambiguous or malformed homepage field', 'sayfadaki gizli alan işaretleri bozulmuş'),
    ('duplicate homepage field binding', 'aynı bilgi sayfada iki kez bağlı'),
)


def homepage_lines(report, py_cmd):
    """What the last sync could not take from a workspace homepage: the page, the field and both values."""
    if not isinstance(report, dict):
        return []
    rows = [row for key in ('conflicts', 'warnings') for row in report.get(key) or [] if isinstance(row, dict)]
    named = [row for row in rows if not row.get('private')]

    def shown(value):
        text = 'boş' if value is None else '"' + plain_text(value if isinstance(value, str) else json.dumps(value)) + '"'
        return text[:76] + '..."' if len(text) > 80 else text

    lines = []
    for row in named[:5]:
        line = ('Ana sayfa ' + plain_text(row['homepage']) if row.get('homepage') else 'Ana sayfalar')
        if row.get('field'):
            line += ', ' + shown(str(row['field']).removeprefix('facts.'))
        note = ' (esas not: ' + plain_text(row['source']) + ')' if row.get('source') else ''
        if row.get('reason') == 'choose_value':
            line += (': sayfada ' + shown(row.get('homepage_value')) + ', esas notta ' + shown(row.get('source_value')) + ' yazıyor' +
                     note + '. Doğru olanı ötekine de yazın')
        elif row.get('reason') == 'read_only_field':
            line += (': bu sayfada salt okunur; yazılan ' + shown(row.get('homepage_value')) + ' esas nota işlenmedi, orada ' +
                     shown(row.get('source_value')) + ' var' + note + '. Sayfadaki değişikliği geri alın, değeri esas notta değiştirin')
        else:
            reason = str(row.get('reason') or '')
            if reason == 'invalid_value':
                reason = 'an empty fact cannot be filled' if row.get('source_value') is None else 'keep the selected fact scalar type'
            line += ': ' + next((text for start, text in _HOMEPAGE_REASONS if reason.startswith(start)), plain_text(reason)) + note
        lines.append(line + '.')
    if len(named) > 5:
        lines.append('+' + str(len(named) - 5) + ' ana sayfa satırı daha; ayrıntı için --json.')
    if len(named) < len(rows):
        lines.append('Özel bir ana sayfadaki değer esas notla eşitlenemedi; sayfayı ve değeri görmek için: ' + py_cmd + ' beyin.py sync')
    if named:
        lines.append('Düzelttikten sonra çalıştırın: ' + py_cmd + ' beyin.py sync')
    return lines


def lint_lines(result):
    """Lint counts and the first findings; a withheld target is only counted, never named."""
    lines = [f"Bağlantı denetimi: {result['scanned_files_count']} not ve {result['total_links_count']} bağlantı tarandı; "
             f"{result['broken_links_count']} kırık, {result['ambiguous_links_count']} belirsiz bağlantı, "
             f"{result['orphan_count']} yetim not" + (' (liste için --json).' if result['orphan_count'] else '.')]
    if result['withheld_targets_count']:
        lines[0] += (' Taranmayan (gizli, arşiv, emekli, çok büyük ya da ön bilgisi bozuk) notlara giden ' +
                     str(result['withheld_targets_count']) + ' bağlantı kırık sayılmadı.')
    for key, title in (('broken_links', 'Kırık bağlantılar (not, başlık ya da ek bulunamadı):'),
                       ('ambiguous_links', 'Belirsiz bağlantılar (birden çok nota uyuyor):')):
        shown = result[key][:5]
        if shown:
            lines.append(title)
        for link in shown:
            # The link as written: a missing heading is not visible in the target alone.
            lines.append(f"  {plain_text(link['source'])}:{link['line']} -> {plain_text(link.get('raw') or link['target'])}" +
                         (f" ({link['candidate_count']} aday)" if 'candidate_count' in link else ''))
        more = result[key + '_count'] - len(shown)
        if more > 0:
            lines.append(f'+{more} tane daha; ayrıntı için --json (en çok 100 kayıt), daraltmak için --folder.')
    return lines


def index_exclusion_lines(report, pruned=False):
    """Lines for the user's index exclusions (state/index.json, index-root.json); shared by doctor, sync and preferences."""
    if not isinstance(report, dict):
        return []
    if report.get('status') == 'unavailable':
        return ['İndeks kapsamı denetlenemedi (' + plain_text(report.get('error', 'unknown')) +
                '); indeks dışlama ayarları ve klasör ipuçları doğrulanamadı.']
    lines = []
    if report.get('excluded_dirs'):
        lines.append('İndeks dışı klasör adları (sizin listeniz, her derinlikte): ' +
                     ', '.join(plain_text(name) for name in report['excluded_dirs']) +
                     (' (bu taramada ' + str(report.get('pruned', 0)) + ' klasör atlandı)' if pruned else '') + '.')
    if report.get('root_excluded_dirs'):
        show_pruned = pruned and not report.get('excluded_dirs')
        lines.append('İndeks dışı kök klasör adları (yalnız vault kökünde): ' +
                     ', '.join(plain_text(name) for name in report['root_excluded_dirs']) +
                     (' (bu taramada ' + str(report.get('pruned', 0)) + ' klasör atlandı)' if show_pruned else '') + '.')
    root_error = report.get('root_error')
    error = report.get('error')
    has_depth_error = bool(error) and (not root_error or error != f'index-root.json: {root_error}')
    if has_depth_error:
        names = [*(report.get('kept') or []), *(() if root_error else report.get('root_kept') or [])]
        kept = [plain_text(name) for name in names if isinstance(name, str)]
        lines.append('index.json geçersiz (' + plain_text(error) +
                     '); listede okunabilen adlar' + (' ve son taramanın dışarıda tuttuğu klasörler (' +
                                                     ', '.join(kept) + ')' if kept else '') +
                     ' indeks dışında kalmaya devam ediyor. Dosyayı düzeltin ya da silin.')
    if root_error:
        root_kept = [plain_text(name) for name in report.get('root_kept') or [] if isinstance(name, str)]
        lines.append('index-root.json geçersiz (' + plain_text(root_error) +
                     '); listede okunabilen adlar' + (' ve son taramanın dışarıda tuttuğu kök klasörler (' +
                                                     ', '.join(root_kept) + ')' if root_kept else '') +
                     ' indeks dışında kalmaya devam ediyor. Dosyayı düzeltin ya da silin.')
    return lines


def index_exclude_arguments(names, windows=None):
    """`--index-exclude-dir=NAME` arguments that pass every name exactly as it is when pasted.

    One quoted word per name, value attached with "=" so a leading dash is never an option:
    POSIX shells get shlex quoting (no $, backtick, quote or glob expansion), PowerShell (Windows,
    where doctor suggests `py -3`) single quotes with every kind of single quote doubled. A name
    index.json cannot hold (a control character, a slash, `.`/`..`, surrounding spaces) is left
    out: no command can list it."""
    import re
    import shlex
    windows = sys.platform == 'win32' if windows is None else windows
    words = []
    for name in names:
        if (not isinstance(name, str) or not name.strip() or name != name.strip() or len(name) > 255
                or '/' in name or '\\' in name or name in ('.', '..')
                or any(unicodedata.category(ch) == 'Cc' or ch in _BIDI_CONTROLS for ch in name)):
            continue
        word = '--index-exclude-dir=' + name
        if not windows:
            words.append(shlex.quote(word))
        elif re.fullmatch(r'[A-Za-z0-9_@%+=:,./-]+', word):
            words.append(word)
        else:
            words.append("'" + re.sub('[\'\u2018\u2019\u201a\u201b]', lambda match: match.group(0) * 2, word) + "'")
    return ' '.join(words)


def sensitive_review_lines(report, py_cmd):
    """Doctor line for top-level folders whose name looks private and that sync still indexes."""
    review = report.get('sensitive_review') if isinstance(report, dict) else None
    dirs = [entry for entry in (review or {}).get('dirs') or [] if isinstance(entry, dict) and entry.get('dir')]
    if not dirs:
        return []
    shown = ', '.join(plain_text(entry['dir']) + (' (' + str(entry['notes']) + ' not)' if entry.get('notes') else '')
                      for entry in dirs[:5])
    arguments = index_exclude_arguments([entry['dir'] for entry in dirs])
    line = ('Gizlilik (bilgi): adı özel ya da finansal içerik gibi görünen bu üst klasörler indekslenir: ' + shown +
            (' ve başka klasörler' if len(dirs) > 5 or review.get('truncated') else '') + '.')
    if arguments:
        line += (' Aramada ve bağlamda görünmesini istemiyorsanız indeks dışında tutun: ' + py_cmd +
                 ' beyin.py preferences ' + arguments + ', ardından ' + py_cmd + ' beyin.py sync')
    return [line]


def env_override_lines(overrides):
    """Single-line summary of active allowlisted BEYIN_V3_* env overrides (#961)."""
    if not isinstance(overrides, dict) or not overrides:
        return []
    items = []
    for name, value in overrides.items():
        if not isinstance(name, str) or not name:
            continue
        short = name[len('BEYIN_V3_'):] if name.startswith('BEYIN_V3_') else name
        clean_name = plain_text(short)[:64]
        clean_value = plain_text(value)
        if len(clean_value) > 64:
            clean_value = clean_value[:61] + '...'
        items.append(clean_name + '=' + clean_value)
    if not items:
        return []
    return ['Ortam ayarları (bilgi): ' + ', '.join(items) + '; bunlar bu komutun ortamı, kanca ortamı farklı olabilir.']


def megabytes(value):
    return '%.1f' % ((value or 0) / 1048576)


def rewrite_note(entry):
    """#168: the rewrite instruction, said only once the full text is safe in the archive."""
    if entry.get('backup') in ('written', 'exists'):
        return ' (tam metin arşive yedeklendi: ' + str(entry.get('archive')) + '); dosyayı sınır içinde yeniden yaz.'
    if entry.get('backup') == 'planned':
        return '; önce --dry-run olmadan çalıştır, tam metin arşive yedeklenir; sonra dosyayı sınır içinde yeniden yaz.'
    return '; dosyayı sınır içinde yeniden yaz.'


def pinned_overflow(count, source=None):
    """Doctor line for <!-- beyin:pin --> rules past their cap of half the rule room (#890)."""
    where = f' ({source})' if source else ''
    return (f'Sabitlenmiş (beyin:pin) {count} kural açılış payına sığmıyor{where} (bilgi): sabitlenenler '
            'kural payının en fazla yarısını kullanır. İşareti en önemli birkaç maddeye indirin.')


def companion_opening_lines(opening):
    """Doctor lines for the companion opening report (#916, #932).

    A starved identity file is a warning the summary counts; a clipped Journal.md is information.
    """
    opening = opening if isinstance(opening, dict) else {}
    files = opening.get('files') if isinstance(opening.get('files'), dict) else {}
    lines = []
    if opening.get('status') == 'warn':
        ident = plain_text(opening.get('identity') or 'Core.md')
        ientry = files.get(opening.get('identity') or 'Core.md') or {}
        if ientry.get('omitted'):
            # In this case the identity's own size does not matter: the protected core
            # (rules, newest handoff card, topic overview) took the whole opening first.
            lines.append(f'{ident} açılışa sığmıyor (uyarı): {ientry.get("chars", "?")} karakter; '
                         f'Claude Code açılışı ({opening.get("budget")} karakter) yalnız okuma işareti gösteriyor. '
                         'Açılış payını önce Kurallar.md, Last-Session.md ve Threads.md alıyor; bunları kısaltın '
                         'ya da açılış bütçesini (--companion-context-chars) gözden geçirin.')
        else:
            lines.append(f'{ident} açılışta çok kırpılıyor (uyarı): {ientry.get("chars", "?")} karakterin '
                         f'yalnız {ientry.get("source_chars", ientry.get("share", 0))} karakteri görünüyor '
                         f'(bütçe {opening.get("budget")} karakter). Açılış payını önce Kurallar.md, '
                         'Last-Session.md ve Threads.md alıyor; bunları ya da dosyayı kısaltın veya açılış '
                         'bütçesini gözden geçirin.')
    identity_name = opening.get('identity') or 'Core.md'
    identity_entry = files.get(identity_name)
    if opening.get('status') != 'warn' and isinstance(identity_entry, dict) and identity_entry.get('clipped'):
        shown, whole = identity_entry.get('source_chars'), identity_entry.get('chars')
        if isinstance(shown, int) and isinstance(whole, int) and 2 * shown < whole:
            lines.append(f'{plain_text(identity_name)} açılışta yarıdan az görünüyor (bilgi): {whole} karakterin '
                         f'{shown} karakteri. Dosyayı kısaltın ya da hep görünmesi gereken birkaç maddeyi '
                         '<!-- beyin:pin --> ile işaretleyin.')
    pinned = identity_entry.get('pinned_omitted') if isinstance(identity_entry, dict) else None
    if isinstance(pinned, int) and not isinstance(pinned, bool) and pinned > 0:
        # Information, like the rules' pin overflow (#890): the opening still shows the rules first.
        lines.append(f'Sabitlenmiş (beyin:pin) {pinned} kimlik maddesi açılışa sığmıyor '
                     f'({plain_text(identity_name)}, bilgi): sabitlenen kimlik maddeleri açılış bütçesinin '
                     'en fazla %10\'unu kullanır. İşaretli maddeyi kısaltın, işareti en önemli birkaç '
                     'maddeye indirin ya da açılış bütçesini (--companion-context-chars) gözden geçirin.')
    threads_entry = files.get('Threads.md')
    if isinstance(threads_entry, dict) and threads_entry.get('longest_topic'):
        lines.append(f'Threads.md açılışta kırpılıyor (bilgi): en uzun konu "{plain_text(threads_entry["longest_topic"])}" '
                     f'({threads_entry.get("longest_topic_chars", "?")} karakter); açık konuların '
                     f'{threads_entry.get("chars", "?")} karakterinden {threads_entry.get("visible_chars", "?")} karakteri görünüyor.')
    journal_entry = files.get('Journal.md')
    if isinstance(journal_entry, dict) and (journal_entry.get('omitted') or
            (journal_entry.get('clipped') and journal_entry.get('share', 0) < 100)):
        if journal_entry.get('omitted'):
            lines.append(f'Journal.md açılışa sığmıyor (bilgi): son giriş {journal_entry.get("chars", "?")} karakter; '
                         'yalnız okuma işareti gösteriliyor.')
        else:
            lines.append(f'Journal.md açılışta kırpılıyor (bilgi): son giriş {journal_entry.get("chars", "?")} karakterin '
                         f'yalnız {journal_entry.get("share", 0)} karakteri görünüyor.')
    return lines


def project_rule_match_text(match):
    """One matched, ambiguous or missing project of the doctor --query diagnosis."""
    if match.get('status') == 'ambiguous':
        return f'{match.get("conflict_count", 2)} proje eşleşti; çakışma nedeniyle hiçbiri seçilmedi.'
    if match.get('status') != 'matched':
        return 'eşleşen proje yok.'
    project, rule = plain_text(match.get('project')), match.get('rule_status')
    fit = {'fits': 'tam sığıyor', 'clipped': 'kırpılıyor', 'no_room': 'yer kalmadığı için sığmıyor'}.get(rule)
    if fit is None:
        return f'{project} eşleşti, ancak kural dosyası erişilebilir veya güncel değil.'
    return (f'{project} eşleşti ({plain_text(match.get("source") or "")}); {fit} '
            f'({match.get("share", 0)}/{match.get("chars", 0)} kr).')


def project_rule_diagnosis_lines(diagnosis):
    """Plain Turkish read-only diagnosis lines for doctor --query (#1489)."""
    if not isinstance(diagnosis, dict) or not diagnosis:
        return []
    harness = plain_text(diagnosis.get('harness') or 'claude')
    status = diagnosis.get('status')
    if status == 'preferences_invalid':
        return [f'Proje kuralı sorgu teşhisi ({harness}, yalnız referans ölçüm): ayarlar geçersiz olduğu için ölçülemedi.']
    if status == 'context_off':
        return [f'Proje kuralı sorgu teşhisi ({harness}, yalnız referans ölçüm): bağlam modu kapalı olduğu için ölçülemedi.']
    if status == 'not_synced':
        return [f'Proje kuralı sorgu teşhisi ({harness}, yalnız referans ölçüm): kasa henüz eşitlenmediği için '
                'ölçülemedi; önce beyin.py sync çalıştırın.']
    if status == 'unavailable':
        err = plain_text(diagnosis.get('error') or 'bilinmeyen hata')
        return [f'Proje kuralı sorgu teşhisi ({harness}, yalnız referans ölçüm): tamamlanamadı ({err}).']

    lines = [
        f'Proje kuralı sorgu teşhisi ({harness}, yalnız referans ölçüm; gerçek istemci teslimatı kanıtı değildir):'
    ]
    opening = diagnosis.get('opening') or {}
    prefix = f'  - Açılış ({diagnosis.get("opening_budget", "?")} kr bütçe): '
    if opening.get('status') == 'no_active_project':
        lines.append(prefix + 'komutun çalıştığı klasör bir projeye ait değil; açılışta proje kuralı gelmez.')
    else:
        lines.append(prefix + project_rule_match_text(opening))

    turn = diagnosis.get('turn') or {}
    status = turn.get('status')
    prefix = f'  - Bu istem ({diagnosis.get("turn_budget", "?")} kr bütçe): '
    if turn.get('path') == 'opening':
        prefix += 'süreklilik sorusu olduğu için açılış yolunu kullanır; '
    if status == 'not_triggered':
        lines.append(prefix + 'tetiklenmedi; proje Kurallar.md dosyasında eşleşen "tetikler" alanı olmadığı için '
                     'proje kuralı otomatik eklenmez.')
    elif status == 'context_mode_session':
        lines.append(prefix + 'bağlam modu "session" olduğu için proje kuralı otomatik eklenmez.')
    elif status == 'other_active_project':
        lines.append(prefix + f'{plain_text(turn.get("triggered_project"))} tetiklendi, ancak çalışma klasörü '
                     f'{plain_text(diagnosis.get("active_project"))} projesine ait olduğu için kuralı eklenmez.')
    else:
        lines.append(prefix + project_rule_match_text(turn))
    return lines


def doctor_sync_status(result):
    if 'sync_status' in result:
        return result['sync_status']
    health = result.get('hook-health.json')
    sync_info = health.get('sync') if isinstance(health, dict) else None
    return sync_info.get('status') if isinstance(sync_info, dict) else None


def damaged_file_lines(result):
    """One doctor line per damaged settings or state file: which file, why, and the way out."""
    lines = []
    for item in result.get('damaged_files') or []:
        if isinstance(item, dict) and isinstance(item.get('file'), str):
            where = 'state klasöründeki ' if item.get('location') == 'state' else ''
            lines.append('Bozuk dosya: ' + where + plain_text(item['file']) + ' okunamadı (' +
                         plain_text(str(item.get('reason') or 'bilinmeyen hata')) + '). ' +
                         plain_text(str(item.get('repair') or '')))
    return lines


def parts_held_lines(result):
    """One doctor line per part .beyin-parts.json holds with a value this release cannot apply."""
    lines = []
    for entry in result.get('parts_held') or []:
        if isinstance(entry, dict) and isinstance(entry.get('name'), str):
            lines.append('Parça ayarı: .beyin-parts.json içinde ' + plain_text(entry['name'])[:60] +
                         ' için bu sürümün bilmediği değer (' + plain_text(str(entry.get('value', '?')))[:60] +
                         '); parça değer "on" ya da "off" olana kadar çalışmaz.')
    return lines


def missing_registration_lines(result):
    """One doctor line per client that worked here and whose hook registration is gone."""
    names = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity'}
    lines = []
    # hook-reconcile puts these back with one command; doctor names that way, and each file once.
    repairable = {row['file'] for row in (result.get('hook_paths') or {}).get('missing') or []}
    for row in result.get('hook_registrations_missing') or []:
        if not isinstance(row, dict) or row.get('client') not in names or row.get('file') in repairable:
            continue
        file = plain_text(row.get('file'))
        own = ('Bilerek kaldırdıysanız beyin.py preferences --exclude-component harnesses/antigravity çalıştırın.'
               if row['client'] == 'antigravity' else
               "Beyin'i kendi kancanızdan başlatıyorsanız .beyin-parts.json içinde " + plain_text(row.get('part')) +
               ' için "replaced", bilerek kaldırdıysanız "off" yazın.')
        lines.append(names[row['client']] + ' kanca (hook) kaydı silinmiş: ' + file +
                     (' yok' if row.get('reason') == 'deleted' else ' içinde Beyin kaydı yok') +
                     '; otomatik bağlam gelmeyebilir, oturumlar izlenmeyebilir. Geri getirmek için ' +
                     ('' if row.get('reason') == 'deleted' else 'dosyanın adını değiştirin, sonra ') +
                     'kasadaki sürümle aynı paketin kurucusunu (scripts/install_v3.py) aynı --vault ve --state ile '
                     'çalıştırın' + ('' if row.get('reason') == 'deleted' else '; dosyadaki kendi ayarlarınızı yeni dosyaya taşıyın') +
                     '. ' + own)
    return lines


def doctor_attention_count(result):
    """Count distinct actionable items needing user attention in a doctor report.

    Informational checks (unused clients, skipped Git check, backup advisory,
    knowledge freshness counts, receipt coverage, boundary hints) do not count.
    Every counted item prints its own line in the doctor --human report; a check
    that prints nothing (an 'unavailable' optional report) is not counted. The
    reverse holds for problem lines (a fault, a queued change waiting for a step, a
    feature that cannot run, a scheduled check that found something), so the summary
    never says "nothing to do" above one; '(bilgi)' advice and an optional new release
    stay uncounted.
    """
    if not isinstance(result, dict):
        return 0
    count = 0
    # The sync line and the unreadable-notes block (#964) report one fault: the last sync left
    # sources out. Either one is counted once, whichever sync (hook or CLI) recorded it.
    sync_fault = doctor_sync_status(result) in ('conflict', 'degraded', 'error') or bool(unreadable_notes_lines(result))
    if sync_fault:
        count += 1
    if missing_companion_lines(result.get('companion_sources')):
        count += 1  # missing Core.md and the like (#964): SessionStart cannot load them
    if privacy_spelling_count(result):
        count += 1  # the line names no note; `sync` does
    if privacy_open_count(result):
        count += 1
    if result.get('hook-error.json'):
        count += 1
    if isinstance(result.get('claude_hook_times'), dict) and result['claude_hook_times'].get('slow'):
        count += 1  # its line names a command to run
    if result.get('quarantined_hook_events'):
        count += 1
    if (result.get('pending_events') or 0) > 0:
        count += 1
    if isinstance(result.get('hook_paths'), dict) and result['hook_paths'].get('status') == 'stale':
        count += 1
    count += len(missing_registration_lines(result))
    if isinstance(result.get('global_bridge_paths'), dict) and result['global_bridge_paths'].get('status') == 'stale':
        count += 1
    if isinstance(result.get('antigravity_pointer'), dict) and result['antigravity_pointer'].get('status') in ('legacy_paths', 'manual_cleanup'):
        count += 1
    if isinstance(result.get('omp_global_hook'), dict) and result['omp_global_hook'].get('stale'):
        count += 1
    count += len(result.get('katman', {}).get('degisen_yonetilen', []))
    if result.get('skill_conflicts'):
        count += 1
    if result.get('instruction_conflicts'):
        count += 1
    if result.get('receipt_view_conflicts'):
        count += 1
    if result.get('exclusions_error'):
        count += 1
    count += len(damaged_file_lines(result))
    count += len(parts_held_lines(result))
    hygiene = result.get('companion_hygiene') if isinstance(result.get('companion_hygiene'), dict) else {}
    over_limit = _companion_hygiene_entries(hygiene, result.get('sync_warnings'))  # one printed line each
    if over_limit:
        count += len(over_limit)
    elif hygiene.get('status') == 'unavailable':
        count += 1
    rules_opening = result.get('companion_rules_opening') if isinstance(result.get('companion_rules_opening'), dict) else {}
    if rules_opening.get('status') in ('clipped', 'stale'):
        count += 1
    for proj in rules_opening.get('project_rules') or []:
        if isinstance(proj, dict) and proj.get('status') in ('clipped', 'stale'):
            count += 1
    opening = result.get('companion_opening') if isinstance(result.get('companion_opening'), dict) else {}
    if opening.get('status') == 'warn':
        count += 1  # the starved identity line; a clipped Journal.md line is '(bilgi)'
    tc = result.get('task_completion') if isinstance(result.get('task_completion'), dict) else {}
    if tc.get('strict_issue_count') or tc.get('error'):
        count += 1
    val = result.get('validity') if isinstance(result.get('validity'), dict) else {}
    if val.get('ignored_rejection_count') or val.get('error'):
        count += 1
    scopes = result.get('project_scopes') if isinstance(result.get('project_scopes'), dict) else {}
    if scopes.get('status') in ('error', 'warning'):
        count += 1
    if isinstance(result.get('updates'), dict) and result['updates'].get('status') == 'recovery_required':
        count += 1
    ctx_fill = result.get('context_fill') if isinstance(result.get('context_fill'), dict) else {}
    if ctx_fill.get('status') == 'invalid':
        count += 1
    jev = result.get('jev') if isinstance(result.get('jev'), dict) else {}
    if jev.get('config_valid') is False:
        count += 1
    if jev.get('mode', 'off') != 'off' and jev.get('context_mode_notice'):
        count += 1  # automatic context is on but cannot run in this context_mode
    kf = result.get('knowledge_freshness') if isinstance(result.get('knowledge_freshness'), dict) else {}
    if kf.get('status') == 'unavailable':
        count += 1
    references = result.get('instruction_references') if isinstance(result.get('instruction_references'), dict) else {}
    if references.get('status') == 'unavailable' or references.get('dead_count'):
        count += 1
    supersedes = result.get('supersedes') if isinstance(result.get('supersedes'), dict) else {}
    if supersedes.get('dead_count'):
        count += 1
    parallel = result.get('parallel_sessions') if isinstance(result.get('parallel_sessions'), dict) else {}
    if parallel.get('valid') is False:
        count += 1
    dedupe = result.get('context_dedupe') if isinstance(result.get('context_dedupe'), dict) else {}
    if dedupe.get('valid') is False:
        count += 1
    queue = result.get('mutation_queue') if isinstance(result.get('mutation_queue'), dict) else {}
    if queue.get('valid') is False:
        count += 1
    if _queue_needs_action(queue):
        count += 1
    devices = result.get('devices') if isinstance(result.get('devices'), dict) else {}
    if devices.get('valid') is False:
        count += 1
    if isinstance(devices.get('stash_count'), int) and not isinstance(devices.get('stash_count'), bool) and devices['stash_count'] > 0:
        count += 1
    gitattrs = devices.get('gitattributes') if isinstance(devices.get('gitattributes'), dict) else {}
    if gitattrs.get('archive_union_conflict'):
        count += 1
    if gitattrs and (not gitattrs.get('exists') or not gitattrs.get('receipts_no_text')
                     or not gitattrs.get('archive_no_text') or gitattrs.get('missing_union_rules')):
        count += 1
    index_scope = result.get('index_exclusions') if isinstance(result.get('index_exclusions'), dict) else {}
    if index_scope.get('status') == 'unavailable' or index_scope.get('error'):
        count += 1
    if state_location_lines(result.get('state_location'), include_foreign_pin=False):
        count += 1
    rle = result.get('receipt_line_endings') if isinstance(result.get('receipt_line_endings'), dict) else {}
    if rle.get('status') == 'warning':
        count += 1
    tracked = result.get('tracked_machine_files') if isinstance(result.get('tracked_machine_files'), dict) else {}
    if tracked.get('status') in ('warning', 'unavailable'):
        count += 1
    if count == 0 and result.get('status') in ('needs_attention', 'pending'):
        count = 1
    # The last scheduled run is a record of an earlier check, and its notice sends the user here.
    # Its sync findings come from a CLI sync this report does not repeat; its other kinds are the
    # same doctor fields read live. It counts unless every kind it names is already counted live.
    scheduled = result.get('scheduled_check') if isinstance(result.get('scheduled_check'), dict) else {}
    if scheduled.get('status') == 'error':
        count += 1
    elif scheduled.get('status') == 'needs_attention':
        found = scheduled.get('issues') if isinstance(scheduled.get('issues'), dict) else {}
        live = {'sync_conflict': sync_fault,
                'sync_degraded': sync_fault,
                'hook': bool(result.get('hook-error.json')) or
                        bool(result.get('hook_registrations_missing')) or
                        (isinstance(result.get('hook_paths'), dict) and result['hook_paths'].get('status') == 'stale'),
                'skill_or_instruction': bool(result.get('skill_conflicts') or result.get('instruction_conflicts')),
                'managed_files': bool(result.get('katman', {}).get('degisen_yonetilen')),
                'damaged_files': bool(damaged_file_lines(result)),
                'task': bool(tc.get('strict_issue_count') or tc.get('error')),
                'validity': bool(val.get('ignored_rejection_count') or val.get('error'))}
        kinds = [kind for kind in found if kind in live]
        if any(not live[kind] for kind in kinds) or (not kinds and count == 0):
            count += 1
    return count


def doctor_opening_lines(result, attention_count, py_cmd):
    """The verdict and the next step, first: what this client cannot do, what was never read or opened."""
    # needs_attention hides never_seen; an event still in the queue is a session that was seen. A None
    # first_sync_done is an index that could not be read: its event count of 0 means unknown.
    read = result.get('first_sync_done', True)
    unopened = result.get('status') == 'never_seen' or (
        result.get('status') == 'needs_attention' and read is not None and result.get('acknowledged_events') == 0 and not result.get('pending_events'))
    unread = 'Notlarınız henüz okunmadı. Okumak için: ' + py_cmd + ' beyin.py sync' if read is False else ''
    found = f'Bakmanız gereken {attention_count} şey var.' if attention_count else ''
    if result.get('state_writable') is False:
        lines = ["Bu ortamda Beyin'in kayıt klasörüne yazılamıyor (sandbox ya da izin). sync ve kayıt burada çalışmaz" +
                 ('; arama son okunan notlarla yapılır' if read else '') + '. Bu komutu normal bir terminalde yeniden çalıştırın.', found, unread]
    elif attention_count or unread:
        lines = [found, unread]
    else:
        lines = ['Her şey yolunda; sırada ilk oturumu açmak var.' if unopened else 'Her şey yolunda; yapmanız gereken bir şey yok.']
    if unopened:
        lines.append('İlk adım: bu klasörü Claude Code ya da Codex ile açıp bir mesaj yazın. Codex kancalar için onay ister: '
                     '/hooks yazıp Beyin kancalarını onaylayın, onaya kadar otomatik hafıza çalışmaz.')
    return [line for line in lines if line]


def _thread_count_lines(threads, command):
    """The scheduled check's Threads.md counts (#1401) as one information line, [] when no topic needs a look."""
    if not isinstance(threads, dict) or not (threads.get('stale') or threads.get('undated')):
        return []
    return ['Açık konular (bilgi): toplam {open}, en az {days} gündür yeni tarih almayan {stale}, tarihsiz {undated}. '
            'Liste: '.format_map(threads) + command + ' triage']


def _queue_needs_action(queue):
    """True when the offline queue line names something the user has to run (#965 summary)."""
    if not (queue.get('enabled') or queue.get('queue_exists')):
        return False  # doctor prints no queue line
    if queue.get('status') == 'invalid':
        return True  # the queue file could not be read
    return any(isinstance(queue.get(key), int) and queue[key] > 0
               for key in ('pending_count', 'conflict_count', 'failed_count'))


# beyin_v3_scheduled.ISSUE_LABELS in doctor --human wording; an unknown kind is not shown.
_SCHEDULED_ISSUES = (('sync_conflict', 'eşitleme çakışması'), ('sync_degraded', 'eşitleme uyarısı'),
                     ('hook', 'kanca uyarısı'), ('skill_or_instruction', 'beceri/talimat çakışması'),
                     ('managed_files', 'yönetilen dosya farkı'), ('damaged_files', 'bozuk dosya'),
                     ('index_rebuilt', 'yeniden kurulan arama dizini'),
                     ('task', 'görev kaydı sorunu'), ('validity', 'geçerlilik sorunu'))


_HOOK_FILE_CLIENTS = {
    '.claude/settings.local.json': 'claude',
    '.codex/hooks.json': 'codex',
    '.agents/hooks.json': 'antigravity',
    '.kiro/hooks/beyin-v3.json': 'kiro',
}


def _client_doctor_issues(result):
    """Map client names to active hook/config warnings reported elsewhere in doctor."""
    issues = {}

    def add(client, reason):
        if isinstance(client, str) and client:
            bucket = issues.setdefault(client, [])
            if reason not in bucket:
                bucket.append(reason)

    paths = result.get('hook_paths')
    if isinstance(paths, dict) and paths.get('status') == 'stale':
        stale_rows = paths.get('stale')
        if isinstance(stale_rows, (list, tuple)):
            for row in stale_rows:
                if isinstance(row, dict):
                    client = _HOOK_FILE_CLIENTS.get(row.get('file'))
                    if client:
                        add(client, 'kanca dosyası okunamadı' if row.get('reason') == 'unreadable' else 'kanca yolu eski')
        for row in paths.get('missing') or []:
            add(_HOOK_FILE_CLIENTS.get(row.get('file')), 'kanca kaydı eksik')

    for row in result.get('hook_registrations_missing') or []:
        if isinstance(row, dict) and row.get('file') not in [
                lost['file'] for lost in (paths.get('missing') or [] if isinstance(paths, dict) else [])]:
            add(row.get('client'), 'kanca kaydı yok')

    bridges = result.get('global_bridge_paths')
    if isinstance(bridges, dict) and bridges.get('status') == 'stale':
        stale_bridges = bridges.get('stale')
        if isinstance(stale_bridges, (list, tuple)):
            for row in stale_bridges:
                if isinstance(row, dict):
                    add(row.get('harness'), 'genel köprünün Python\'u yok' if row.get('reason') == 'python_missing'
                        else 'genel köprü yolu eski')

    pointer = result.get('antigravity_pointer')
    if isinstance(pointer, dict) and pointer.get('status') in ('legacy_paths', 'manual_cleanup'):
        add('antigravity', 'GEMINI.md bloğu eski' if pointer['status'] == 'legacy_paths'
            else 'GEMINI.md elle temizlenmeli')

    omp_hook = result.get('omp_global_hook')
    if isinstance(omp_hook, dict):
        omp_error = omp_hook.get('error')
        if isinstance(omp_error, str):
            omp_error = omp_error.strip()
        if omp_hook.get('stale') is True:
            add('omp', 'genel kanca kopyası eski')
        elif omp_error and not isinstance(omp_error, bool):
            add('omp', 'genel kanca denetlenemedi: ' + plain_text(omp_error))

    cov = result.get('receipt_coverage')
    hermes_missing = cov.get('hermes_without_terminal') if isinstance(cov, dict) else None
    if type(hermes_missing) is int and hermes_missing > 0:
        add('hermes', 'kapanış sinyali eksik')

    if result.get('hermes_module_current') is False:
        add('hermes', 'kayıtlı Hermes gateway güncellemeden önce eski Beyin modülüyle başlamış olabilir: çalışıyorsa gateway veya arka ucunu yeniden başlat')

    local_context = result.get('hermes_local_context')
    if isinstance(local_context, dict) and local_context.get('enabled') is False:
        add('hermes', 'yerel CLI/TUI otomatik bağlamı kapalı: bu Hermes revizyonu desteklenmiyor olabilir, '
            'mesaj kanalları etkilenmiyor; kontrol için beyin_v3_hermes_compat.py check')

    return issues


def hook_times_lines(times, py_cmd):
    """How long the Claude Code hooks took (#1534): one line of numbers, one of advice when slow."""
    if not isinstance(times, dict):
        return []
    title = 'Kanca süreleri (bilgi, Claude Code, son 7 gün): '
    parts = []
    for key, label in (('prompt', 'istem'), ('session_start', 'oturum açılışı')):
        found = times.get(key)
        if isinstance(found, dict):
            median, slowest, longest = (f'{found[name] / 1000:.1f}'.replace('.', ',')
                                        for name in ('median_ms', 'p95_ms', 'max_ms'))
            parts.append(label + (' (üst sınır)' if found.get('upper_bound') else '') +
                         f": ortanca {median} sn, en yavaş yüzde 5 için {slowest} sn ve üstü, en uzun {longest} sn "
                         f"({found['count']} ölçüm)")
    if not parts:
        return [title + 'ölçüm bulunamadı; bir şey yapmanıza gerek yok.']
    line = title + '; '.join(parts) + '.'
    prompt = times.get('prompt') or {}
    if prompt.get('timeouts'):
        line += f" {prompt['timeouts']} istem süre sınırını aştı."
    if times.get('unmeasured'):
        line += f" {times['unmeasured']} istemin süresi ölçülemedi (bağlam eklenmediğinde kayıt kalmaz)."
    if times.get('files_read', 0) < times.get('files', 0):
        line += f" {times['files']} oturum kaydından en yeni {times['files_read']} tanesi okundu."
    if times.get('partial'):
        line += ' Uzun oturum kayıtlarının yalnız başı ve sonu okundu.'
    lines = [line]
    if times.get('slow'):
        from datetime import datetime
        lines.append(f"İstem kancası yavaş: son 7 günde {prompt['slow_count']} kez, en son "
                     f"{datetime.fromtimestamp(prompt['last_slow_at']):%d.%m.%Y %H:%M}; bu tarihten sonra "
                     f'çalıştırmadıysanız {py_cmd} beyin.py sync --passages çalıştırın, çalıştırdıysanız '
                     'bir şey yapmanıza gerek yok.')
    return lines


def lifecycle_lines(result):
    """Doctor lines for client lifecycle; collapse idle never-seen clients into one summary line (#962)."""
    lifecycle = result.get('lifecycle')
    if not isinstance(lifecycle, dict) or not lifecycle:
        return []
    doctor_issues = _client_doctor_issues(result)
    status_labels = {
        'observed_metadata': 'olay görüldü',
        'never_seen': 'henüz oturum gözlenmedi',
    }
    lines = []
    unused = []
    for name, raw_details in lifecycle.items():
        label = plain_text(name)
        details = raw_details if isinstance(raw_details, dict) else {}
        client_status = details.get('status')
        if not isinstance(client_status, str) or not client_status:
            client_status = 'never_seen'
        notes = doctor_issues.get(name)
        events = details.get('events')
        has_events = isinstance(events, (list, tuple)) and any(events)
        if client_status == 'never_seen' and not notes and not has_events:
            unused.append(label)
            continue
        state_text = status_labels.get(client_status, plain_text(client_status))
        if notes:
            lines.append(label + ': ' + state_text + ' (' + '; '.join(notes) + ')')
        else:
            lines.append(label + ': ' + state_text)
    if unused:
        lines.append('Henüz oturum gözlenmeyen istemciler: ' + ', '.join(unused) + ' (' + str(len(unused)) + ')')
    return lines


def _companion_hygiene_entries(hygiene, sync_warnings=None):
    """(label, file name, size entry, is_project) for every over-limit companion file (#922).

    over_limit names root files bare and project files as '<directory>/<name>'. Each listed
    name gives exactly one entry, in that order, so the summary count and the printed lines
    agree; a name without a size reading gets an empty entry instead of being dropped.
    A file with open Git conflict markers is left out: companion-compact refuses it, and the
    sync warning already names it.
    """
    if not isinstance(hygiene, dict):
        return []
    files = hygiene.get('files') if isinstance(hygiene.get('files'), dict) else {}
    project_files = {}
    for proj in hygiene.get('projects') or []:
        if isinstance(proj, dict) and isinstance(proj.get('directory'), str) and isinstance(proj.get('files'), dict):
            for name, entry in proj['files'].items():
                project_files[proj['directory'] + '/' + str(name)] = entry
    warnings = sync_warnings.get('warnings') if isinstance(sync_warnings, dict) else None
    conflicted = {row.get('source') for row in warnings or [] if isinstance(row, dict)
                  and isinstance(row.get('source'), str) and 'git conflict markers' in str(row.get('reason'))}
    entries = []
    for name in dict.fromkeys(name for name in hygiene.get('over_limit') or [] if isinstance(name, str)):
        project = '/' in name
        if (name if project else str(hygiene.get('directory')) + '/' + name) in conflicted:
            continue
        entry = project_files.get(name) if project else files.get(name)
        entries.append((name, name.rsplit('/', 1)[-1], entry if isinstance(entry, dict) else {}, project))
    return entries


# What sync asks for when it refuses a header line and names it: the start of its text, and ours.
_HEADER_FIXES = (
    ('may mean that this note is private or untrusted', 'notu gizlemek istediğinizi söylüyor olabilir; gizlemek için '
     'visibility: private yazın, yoksa alanın adını değiştirin'),
    ('may mean that this note is private', 'notu gizlemek istediğinizi söylüyor olabilir; gizlemek için visibility: private, '
     'hafızada kalması için visibility: internal yazın'),
    ('put the value in double quotes', 'değeri çift tırnak içine alın (ör. ad: "değer")'),
    ('put the list item in double quotes', 'liste öğesini çift tırnak içine alın (ör. - "değer")'),
    ('close the quotes', 'açılan tırnağı kapatın, tırnaktan sonra bir şey yazmayın'),
    ('write one `- value` line', 'her öğeyi alan adının altında ayrı bir "- değer" satırına yazın'),
    ('write each `key: value`', 'her "ad: değer" çiftini alan adının altında, iki boşluk içeriden, ayrı satıra yazın'),
    ('indent every line below', 'alan adının altındaki satırları aynı sayıda boşlukla başlatın, sekme kullanmayın'),
    ('write it as `name: value`', 'satırı "ad: değer" biçiminde yazın; ad harfle başlasın'),
    ('keep the whole value on the line', 'değerin tamamını alan adıyla aynı satıra yazın'),
    ('write one value as text', 'tek bir metin yazın ve tırnak içine alın (ör. id: "2024")'),
)


def unreadable_note_reason(reason):
    """Map sync warning reasons to plain, actionable Turkish for doctor --human (#964)."""
    raw = str(reason or '').strip()
    low = raw.lower()
    if not raw:
        return 'okunamadı veya ayrıştırılamadı'
    if low.startswith('interrupted receipt of an earlier version'):
        return ('eski sürümden yarım kalan oturum kaydı okunamadı ve kenara alındı; metni state klasöründe '
                'markdown-journal/*.diverged dosyasında duruyor, gerekiyorsa kaydı yeniden yazdırın')
    if 'unterminated frontmatter' in low:
        return "üst bilgi (frontmatter) '---' kapatılmamış; kapanış '---' satırı ekleyin"
    if 'not valid utf-8' in low or ('utf-8' in low and any(tok in low for tok in ('codec', 'decode', 'invalid', 'surrogate'))):
        return 'UTF-8 değil (başka kodlama, ör. UTF-16/Windows-1254); notu UTF-8 olarak yeniden kaydedin'
    import re
    repeated = re.search(r'line (\d+) repeats the field of line (\d+)', low)
    if repeated:
        return f'üst bilgide aynı alan iki kez yazılı ({repeated[2]}. ve {repeated[1]}. satır); doğru olanı bırakıp diğerini silin'
    named = re.match(r'unsupported yaml metadata: (?:line (\d+)|a field)[; ]+(.*)', low, re.S)
    fix = next((ours for start, ours in _HEADER_FIXES if named[2].startswith(start)), None) if named else None
    if fix:
        return ('üst bilgide ' + named[1] + '. satır: ' if named[1] else 'üst bilgide bir alan: ') + fix
    if 'unsupported yaml metadata' in low:
        return 'desteklenmeyen veya bozuk YAML üst bilgisi; üst bilgiyi sade YAML veya JSON olarak düzeltin'
    if 'frontmatter must be an object' in low:
        return 'üst bilgi (frontmatter) geçerli bir nesne değil; alanları kontrol edin'
    if 'unresolved git conflict markers' in low:
        return 'çözülmemiş git çakışma işaretleri (<<<<<<< / ======= / >>>>>>>) var; birleştirmeyi tamamlayın'
    if low.startswith('nested ') and 'top-level frontmatter' in low:
        parts = raw.split()
        field = plain_text(parts[1]) if len(parts) > 1 else 'alan'
        return f"üst bilgide iç içe '{field}' alanı geçersiz; üst düzeye taşıyın"
    if 'invalid visibility' in low:
        return 'geçersiz visibility değeri; public, internal veya private kullanın'
    if 'positive revision required' in low:
        return 'geçersiz revision değeri; 1 ile 9007199254740991 arasında bir tam sayı olmalı'
    if 'facts must be an object' in low:
        return 'geçersiz facts alanı; anahtar-değer nesnesi olmalı'
    if low.endswith(' must be a string'):
        field = plain_text(raw[:-len(' must be a string')].strip())
        return f"geçersiz '{field}' alanı; metin olmalı"
    if 'inference validity must be current or rejected' in low:
        return 'geçersiz validity değeri; current veya rejected olmalı'
    if 'rejected_reason required for rejected validity' in low:
        return 'validity: rejected için rejected_reason alanı eksik'
    if 'rejected_at must be an iso date' in low:
        return 'geçersiz rejected_at tarihi; YYYY-MM-DD biçimini kullanın'
    if 'supersedes must contain record ids' in low or 'record cannot supersede itself' in low:
        return 'geçersiz supersedes alanı; not kimliklerini kontrol edin'
    if 'workspace_readers must be distinct' in low:
        return 'geçersiz workspace_readers alanı'
    if low.startswith('duplicate source id'):
        return "başka bir notla aynı kimliği (id) taşıyor; fazladan kopyaysa silin, iki ayrı notsa birinin üst bilgisindeki id satırını silin"
    if 'record id required' in low:
        return 'geçersiz id alanı; sayı yazdıysanız tırnak içine alın (ör. id: "2024"), boşsa satırı silin'
    if 'task has embedded frontmatter' in low:
        return "görev gövdesinde ikinci bir '---' üst bilgisi var; düzeltin"
    if low.startswith('file sync conflict copy'):
        return 'eşitleme çakışma kopyası; asıl notla karşılaştırıp birini silin'
    if low.startswith('file sync copy of a receipt'):
        return 'oturum kaydının eşitleme çakışma kopyası; asıl kayıtla karşılaştırıp kopyayı silin'
    if 'symlink source rejected' in low:
        return 'sembolik bağlantı (symlink) indekse alınmaz; gerçek dosyayı kullanın'
    if 'source outside vault' in low or 'source missing or outside vault' in low:
        return 'dosya kasanın dışında ya da bulunamadı'
    if 'source changed while scanning' in low:
        return 'tarama sırasında değişti; beyin.py sync ile tekrar deneyin'
    if 'source too large to index' in low or 'record too large to store' in low:
        return 'dosya indekslenemeyecek kadar büyük; bölün ya da kasanın dışına taşıyın'
    if 'frontmatter nested too deeply' in low or 'record nested too deeply' in low:
        return 'üst bilgi (frontmatter) çok derin iç içe; sadeleştirin'
    if 'file name is not valid utf-8' in low:
        return 'dosya adı geçerli UTF-8 değil; dosyayı yeniden adlandırın'
    if 'lone surrogate escape' in low:
        return "üst bilgide geçersiz karakter kaçışı (ör. \\ud800); yerine asıl karakteri yazın"
    if 'invalid daily layout' in low:
        return '.beyin-daily-layout.json geçersiz; dosyayı düzeltin'
    if 'state regression detected' in low:
        return 'durum zaman damgası ileride; beyin.py sync --full çalıştırın'
    if any(tok in low for tok in ('expecting property name', 'expecting value', "expecting ','", "expecting ':'",
                                  'unterminated string', 'extra data', 'invalid control character')):
        return 'bozuk JSON üst bilgisi (frontmatter); söz dizimini düzeltin'
    if 'permission denied' in low or 'errno 13' in low or 'access is denied' in low:
        return 'dosya okunamadı (izin hatası)'
    if 'unreadable or invalid source' in low:
        return 'not okunamadı veya ayrıştırılamadı; ayrıntı için: beyin.py sync --json'
    fallback = plain_text(raw)
    return fallback[:117] + '...' if len(fallback) > 120 else fallback


COMPANION_FILES = ('Core.md', 'Soul.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md')


def left_out_notes(result):
    """(warnings, count) of the notes the last sync could not index, from sync health (#964)."""
    sw = result.get('sync_warnings')
    if isinstance(sw, dict) and ('warnings' in sw or 'count' in sw):
        items = [w for w in (sw.get('warnings') or []) if isinstance(w, dict)]
        raw_count = sw.get('count')
        count = max(raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else 0, len(items))
    else:
        health = result.get('hook-health.json')
        sync_data = health.get('sync') if isinstance(health, dict) else None
        raw = sync_data.get('warnings') if isinstance(sync_data, dict) else None
        items = [
            w for w in (raw or [])
            if isinstance(w, dict)
            and not str(w.get('reason', '')).startswith('possible file sync copy')
            and w.get('kind') not in ('missing_receipt_source', 'receipt_view', 'privacy_frontmatter', 'task_date')
            and w.get('reason') not in ('manual receipt view edit preserved', 'untracked receipt view preserved')
        ]
        count = len(items)
    return items, count


def left_out_rows(items, count, limit=5):
    """One line per note with its reason, at most `limit`, then how many more there are."""
    # The files every session opens with come first: one of them missing costs more than any note.
    items = sorted(items, key=lambda item: str(item.get('source')).rpartition('/')[2] not in COMPANION_FILES)
    lines = []
    for item in items[:limit]:
        src = plain_text(item.get('source') or '?')
        if len(src) > 160:
            src = src[:157] + '...'
        lines.append('  - ' + src + ': ' + unreadable_note_reason(item.get('reason')))
    shown = min(limit, len(items))
    if count > shown:
        lines.append('  +' + str(count - shown) + ' not daha (ayrıntı için --json).')
    return lines


def sync_can_help(reason):
    """True for a left-out note another sync can bring back; every other reason needs an edit first."""
    low = str(reason or '').lower()
    return not low or any(part in low for part in ('source changed while scanning', 'unreadable or invalid source',
                                                   'permission denied', 'errno 13', 'access is denied'))


def unreadable_notes_lines(result):
    """Doctor lines for unreadable/warning notes from sync health (#964), ending in the step that helps."""
    items, count = left_out_notes(result)
    if not count:
        return []
    sync = python_command() + ' beyin.py sync'
    lines = ['Okunamayan veya indekslenmeyen notlar (' + str(count) + '):', *left_out_rows(items, count)]
    if any(not item.get('source') for item in items[:5]):
        # A note that asked to stay private is not named here; a manual sync, where the user fixes it, names it.
        lines.append('Adı ? görünen notun adını sync yazar: önce ' + sync + ', düzelttikten sonra yeniden ' + python_command() +
                     ' beyin.py doctor')
    lines.append('Bu notlar düzeltilene kadar aranmaz ve hatırlanmaz. ' +
                 ('Yeniden denemek için: ' if items and all(sync_can_help(item.get('reason')) for item in items)
                  else 'Önce notu düzeltin, sonra çalıştırın: ') + sync)
    return lines


def _joined(names):
    names = [plain_text(name) for name in names]
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' ve ' + names[-1]


def same_id_text(item):
    """Two or more notes with one id: which files, and the edit that settles it."""
    sources = [name for name in item.get('sources') or [] if isinstance(name, str)]
    more = len(sources) - 5
    return ((_joined(sources[:5]) + (' ve ' + str(more) + ' not daha' if more > 0 else '') if sources else 'Birden çok not') +
            ': aynı kimliği taşıyor (id: ' + plain_text(item.get('id')) + '); birinin id satırını silin ya da değiştirin')


def _repeats_id(item):
    return str(item.get('reason', '')).startswith('duplicate source id')


def sync_lines(result):
    """What a manual sync says first: the notes that stayed out and why, then what was read."""
    sync = python_command() + ' beyin.py sync'
    conflicts = [item for item in result.get('conflicts') or [] if isinstance(item, dict)]
    items = left_out_notes({'hook-health.json': {'sync': result}})[0]
    # One line per shared id, however many copies there are: none of them is in the index.
    shared = {}
    for item in filter(_repeats_id, [*conflicts, *items]):
        known = shared.setdefault(str(item.get('id')), item)
        if len(item.get('sources') or []) > len(known.get('sources') or []):  # the row that names a private copy too
            shared[str(item.get('id'))] = item
    shared = list(shared.values())
    others = [item for item in items if not _repeats_id(item)]
    total = len(others) + sum(max(len(item.get('sources') or []), 2) for item in shared)
    lines = []
    if total:
        lines += [str(total) + ' not okunamadı; aranmaz ve hatırlanmaz:', *('  - ' + same_id_text(item) for item in shared[:5])]
        if len(shared) > 5:
            lines.append('  +' + str(len(shared) - 5) + ' ortak kimlik daha (ayrıntı için --json).')
        lines += left_out_rows(others, len(others))
        retry = not shared and all(sync_can_help(item.get('reason')) for item in others)
        lines.append(('Yeniden denemek için: ' if retry else 'Düzelttikten sonra çalıştırın: ') + sync)
    for item in [item for item in conflicts if not _repeats_id(item)][:5]:
        lines.append('Çakışma: ' + plain_text(item.get('source') or item.get('journal') or item.get('id') or '?') + ': ' +
                     unreadable_note_reason(item.get('reason')))
    views = [item for item in result.get('warnings') or [] if isinstance(item, dict) and item.get('kind') == 'receipt_view']
    if views:
        lines.append('Elle değiştirilmiş oturum özeti olduğu gibi bırakıldı: ' +
                     ', '.join(plain_text(item.get('source')) for item in views[:5]) +
                     '. Arşivleyip yeniden üretmek için: ' + sync + ' --recover-views')
    dates = [item for item in result.get('warnings') or [] if isinstance(item, dict) and item.get('kind') == 'task_date']
    if dates:  # these tasks are in the index
        lines.append('Son tarihi okunamayan görev: ' + ', '.join(plain_text(item.get('source')) for item in dates[:5]) +
                     (' ve ' + str(len(dates) - 5) + ' görev daha' if len(dates) > 5 else '') +
                     '. due_at alanını 2026-12-31 ya da 31.12.2026 gibi yazın.')
    if result.get('index_rebuilt'):
        lines.insert(0, 'Arama dizini bozulmuştu, notlarınızdan yeniden kuruldu. Eski dosya kayıt klasöründe duruyor: ' +
                     result['index_rebuilt'])
    status, indexed = result.get('status'), result.get('indexed')
    if status not in (None, 'succeeded') and not lines:
        lines.append('Eşitleme bir uyarıyla bitti (' + plain_text(status) + '). Ayrıntı için: ' + sync + ' --json')
    lines.append('Eşitleme bitti' + (': ' + str(indexed) + ' not okundu.' if isinstance(indexed, int) else '.'))
    return lines


def missing_companion_lines(report):
    """Doctor lines for missing expected companion files (#964)."""
    if not isinstance(report, dict):
        return []
    status = report.get('status')
    if status == 'ambiguous_directory':
        return ['Hafıza (companion) klasörü belirsiz: birden fazla companion klasörü var; kullanılacak klasörü netleştirin.']
    if status == 'unavailable':
        return ['Hafıza (companion) dosyaları denetlenemedi (' + plain_text(report.get('error', 'bilinmeyen hata')) + ').']
    missing = [name for name in (report.get('missing') or []) if isinstance(name, str) and name.strip()]
    if not missing:
        return []
    identity_missing = bool(report.get('identity_missing'))
    shown = []
    for name in missing:
        if name == 'Core.md' and identity_missing and 'Soul.md' not in missing:
            shown.append('Core.md (veya Soul.md)')
        else:
            shown.append(plain_text(name))
    directory = report.get('directory')
    where = ' (' + plain_text(directory) + ')' if directory else ''
    return ['Eksik hafıza (companion) dosyaları' + where + ': ' + ', '.join(shown) +
            '. Oturum başlangıcı bu dosyaları yükleyemez; yedekten geri yükleyin ya da yeniden oluşturun.']


# What the runtime, recover and rollback say in a vault that was moved or renamed: one way out for all.
MOVED_VAULT_ERRORS = ('runtime belongs to another vault', 'journal belongs to another vault', 'backup belongs to another vault')


def update_conflict_text(message):
    """Turkish view of the installer's refusal: every blocked file and the next step (#995)."""
    outside = 'Managed destination escapes vault: '
    if isinstance(message, str) and message.startswith(outside) and ' leads outside the vault' in message:
        return ('Güncelleme durdu, kasada hiçbir dosya değişmedi. Bir bağlantı kasanın dışına çıkıyor: ' +
                plain_text(message[len(outside):].split(' leads outside the vault', 1)[0]) +
                '. Beyin yalnız kasanın içindeki dosyaları yönetir; bağlantının gösterdiği dosyayı ya da '
                'klasörü kasanın içine alıp güncellemeyi yeniden çalıştırın.')
    if isinstance(message, str) and message.startswith('cannot write to the state folder'):
        return ('Beyin state klasörüne yazamıyor: disk dolu ya da bu klasöre yazma izni yok. Yer açın ya da klasörün '
                'iznini düzeltin, sonra komutu yeniden çalıştırın. Klasörün yeri .beyin-runtime.json dosyasındaki '
                '"state" değeridir.')
    import re
    unread = re.fullmatch(r"(.+?) is not (UTF-8 \((.*)\)|valid JSON: (.*)|a JSON object .*?); [^;]*This file was not changed\.",
                          message, re.DOTALL) if isinstance(message, str) else None
    if unread:
        name, what, place, slip = unread.groups()
        if what.startswith('UTF-8'):
            said, step = ' UTF-8 olarak kaydedilmemiş', 'Dosyayı düzenleyicinizde UTF-8 kodlamasıyla kaydedip'
        else:
            said, step = ' geçerli JSON değil', 'Dosyadaki yazım hatasını düzeltip'
        detail = place or slip
        return ('Güncelleme durdu: ' + plain_text(name) + said + (' (' + plain_text(detail) + ')' if detail else '') +
                '. Beyin bu dosyayı değiştirmedi. ' + step + ' güncellemeyi yeniden çalıştırın.')
    if not isinstance(message, str) or not message.startswith(('Reinstall conflict', 'Unmanaged file conflict')):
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
        lines.append("Ya da Beyin'in metnini tek komutla geri koyun: " + python_command() + ' beyin.py update --restore-changed . '
                     'Değiştirdiğiniz hal silinmez, bir kopyası kayıt klasöründe kalır.')
    if any(row.endswith(' (silinmiş)') for row in rows):
        lines.append('Silinmiş dosyalar da aynı komutla geri gelir; notlarınıza dokunmaz.')
    if unmanaged:
        lines.append('Kurulum kaydında olmayan dosyayı kasanın dışına taşıyın; güncelleme yerine kendi dosyasını kurar.')
        if any('.beyin-runtime.json' in row for row in rows):
            lines.append('Aynı kasa klasörünü iki işletim sistemi kullanıyorsa dosyaları taşımayın; güncellemeyi '
                         'kurulumu yapan işletim sisteminde çalıştırın: ' + DOCS_URL + 'MULTI-MACHINE.md')
    return '\n'.join(lines)


def skill_sync_lines(result):
    """What a skill sync did: the skills it left alone, the copies it replaced and where the old ones are."""
    synced = result.get('synced') or []
    lines = ['Beceriler eşitlendi (' + str(len(synced)) + ')' + (': ' + ', '.join(map(plain_text, synced)) if synced else '') + '.']
    for name in result.get('conflicts') or []:
        name = plain_text(name)
        lines.append('Eşitlenmedi: ' + name + '. Kopyaları birbirinden farklı, biri silinmiş ya da klasörünün içinde sembolik bağlantı var; hiçbirine dokunulmadı. '
                     f'.agents/skills/{name}, .claude/skills/{name} ve .kiro/skills/{name} klasörlerini karşılaştırın, doğru olanı '
                     'ötekilerin yerine koyun, sonra çalıştırın: ' + python_command() + ' beyin.py skill-sync')
    for name in result.get('too_large') or []:
        lines.append('Eşitlenmedi: ' + plain_text(name) + '. Klasör eşitlemek için çok büyük.')
    for row in result.get('overwritten') or []:
        lines.append('Üzerine yazıldı: ' + plain_text(row.get('copy')) + ' (yeni içerik: ' +
                     plain_text(row.get('source') or 'aynı becerinin öteki kopyası') + '). Eski hali: ' + plain_text(row.get('backup')))
    return lines


OUTSIDE_PARTS = (  # what Beyin writes outside the vault, only when the user set it up, and the command that removes it
    ('Kapı', 'kapi kaldir'), ('Yakala', 'yakala kaldir'), ('`beyin` terminal komutu', 'launcher uninstall'),
    ('genel köprü', 'bridge --harness claude --uninstall (öteki istemciler için claude yerine codex, antigravity ya da opencode)'))


def outside_parts_line():
    return ('Kasanın dışında duran ve bu listede olmayan parçalar (yalnız siz kurduysanız): ' + '; '.join(
        name + ', kaldırmak için ' + python_command() + ' beyin.py ' + command for name, command in OUTSIDE_PARTS) + '.')


def skill_conflict_line(names, py_cmd):
    """A sync result holds only the names of the skills it left alone, so the line gives every reason."""
    return ('Beceri (skill) eşitlenmedi: ' + ', '.join(plain_text(name) for name in names) +
            '. Kopyaları birbirinden farklı, biri silinmiş ya da klasörünün içinde sembolik bağlantı var (örneğin '
            'node_modules/.bin); hiçbirine dokunulmadı. .agents/skills, .claude/skills ve .kiro/skills altındaki aynı adlı '
            'klasörleri karşılaştırın: doğru olanı ötekilerin yerine koyun, beceriyi istemiyorsanız üçünden de silin. '
            'Sonra çalıştırın: ' + py_cmd + ' beyin.py skill-sync')


def learning_review_line(review):
    return (f"Son 7 günden {review['reviewed']} iş kaydı incelendi. "
            f"Öğrenilen satırı {review['missing_label']} kayıtta eksik, {review['empty_label']} kayıtta boş. "
            f"Kavram notuna bağlanmamış {review['pending']} farklı öğrenim beyanı var.")


def human_result(result, command, installed_version=None):
    status = result.get('status', '')
    if command == 'scheduled-check' and 'status' in result:
        # Exit 4 (needs attention) prints here like a finished check: the check ran and found something.
        texts = {'ok': 'Zamanlanmış denetim: sağlıklı.',
                 'needs_attention': 'Zamanlanmış denetim: kontrol gerektiren bir sorun var; ayrıntı için beyin.py doctor.',
                 'already_running': 'Zamanlanmış denetim: başka bir denetim hala çalışıyor; bu koşu atlandı.',
                 'error': 'Zamanlanmış denetim tamamlanamadı (' + plain_text(result.get('error')) + '); beyin.py doctor ile bak.'}
        lines = [texts.get(status, 'Zamanlanmış denetim: ' + ascii_text(status))]
        notification = {'shown': 'Bildirim gönderildi.',
                        'failed': 'Bildirim gönderilemedi.',
                        'unavailable': 'Bu makinede bildirim aracı yok.'}
        if result.get('notification') in notification:
            lines.append(notification[result['notification']])
        if status == 'needs_attention' and result.get('session_notice_pending') is True:
            lines.append('Sonraki ajan oturumunun açılışında da tek satır olarak söylenecek.')
        lines.extend(map(turkish_to_ascii, _thread_count_lines(result.get('threads'), 'beyin.py')))
        return '\n'.join(lines)
    if result.get('error'):
        if command in ('update', 'rollback', 'recover') and update_conflict_text(result.get('message')):
            return update_conflict_text(result['message'])
        result = with_recovery_hint(result)
        message = str(result.get('message', result['error']))
        if result.get('hint') and (message.startswith(MOVED_VAULT_ERRORS) or ' blocked: source sync ' in message):
            return 'İşlem tamamlanamadı.\n' + terminal_text(result['hint'])  # the hint says it all, in Turkish
        return ('İşlem tamamlanamadı: ' + message + ('\n' + terminal_text(result['hint']) if result.get('hint') else '') +
                # The hint names a file by its last part; the place it lies in is said once.
                ('\nDosya: ' + plain_text(result['file']) if result.get('hint') and result.get('file') and
                 str(result['file']) not in message else ''))
    if command == 'learn' and 'pending' in result:
        lines = [learning_review_line(result)]
        for item in result['items']:
            lines.append(f"{item['occurrences']} kayıt, {item['session_count']} bilinen oturum. "
                         + plain_text(item['source']))
        for source in result['missing_sources']:
            lines.append('Etiketsiz kayıt. ' + plain_text(source))
        if result['truncated']:
            lines.append('İnceleme veya gösterilen liste sınırlı.')
        if result.get('next_step'):
            lines.append(plain_text(result['next_step']))
        return '\n'.join(lines)
    if command == 'devices':
        return json.dumps(result, ensure_ascii=False, indent=2)
    if (command == 'chat-trace' or (command == 'learn' and 'candidates' in result)
            or (command == 'workspace' and result.get('action') not in ('create', 'connect', 'disconnect', 'archive', 'unarchive'))):
        # No text form: the generic one-line summary would drop the list or setting that was asked for.
        return json.dumps(result, ensure_ascii=False, indent=2)
    if command == 'lint':
        return '\n'.join(lint_lines(result))
    if command == 'moc':
        # Its status "updated" is a rewritten map, not a Beyin version update.
        action = {'created': 'oluşturuldu', 'updated': 'güncellendi', 'unchanged': 'zaten güncel'}.get(status, str(status))
        skipped = sum((result.get('skipped') or {}).values())
        return ('İçerik haritası ' + action + ': ' + plain_text(result.get('file')) + ' (' +
                str(result.get('indexed_notes_count', 0)) + ' not, ' + str(result.get('categories_count', 0)) + ' kategori).' +
                (' Atlanan not: ' + str(skipped) + '; nedenleri için --json.' if skipped else ''))
    if command == 'hook-reconcile':
        status = result.get('status')
        kept = result.get('kept_state_pin') or {}
        kept_lines = [] if not kept else [
            '.beyin-runtime.json içindeki state yolu başka bir işletim sisteminin özel klasörü, değiştirilmedi: ' +
            plain_text(kept.get('pinned')),
            'Bu makinedeki hook komutları şu klasörü kullanır: ' + plain_text(kept.get('hooks_state')),
            'Kasayı iki işletim sistemi kullanıyorsa bu makinede komutlara --state "' + plain_text(kept.get('hooks_state')) +
            '" ver. Kasa artık yalnız bu makinedeyse yolu da yenilemek için: beyin.py --state "' +
            plain_text(kept.get('hooks_state')) + '" hook-reconcile --force']
        kept_lines += ['Dosya okunamadı ya da hooks alanının biçimi bozuk, dokunulmadı: ' + plain_text(name) +
                       '. Dosyayı düzeltin ya da hooks alanını silin, sonra komutu yeniden çalıştırın.'
                       for name in result.get('unreadable_files') or []]
        if status == 'pin_kept':
            return '\n'.join(['Hiçbir dosya değiştirilmedi; .beyin-runtime.json hala başka bir işletim sistemini gösteriyor.'] + kept_lines)
        if status in ('ok', 'noop'):
            return '\n'.join(([] if result.get('unreadable_files') else ['Hook yolları zaten güncel; hiçbir dosya değiştirilmedi.']) +
                             kept_lines)
        if status == 'not_installed':
            return 'Bu vault\'ta kurulu hook dosyası bulunamadı.'
        lines = ['Hook mutabakatı tamamlandı: ' + str(len(result.get('files', []))) + ' dosya güncellendi (' +
                 str(result.get('reconciled_count', 0)) + ' hook komutu bu makineye uyarlandı).']
        for entry in result.get('files', []):
            if entry.get('added'):
                lines.append('- ' + entry['file'] + ': eksik Beyin hook kayıtları geri eklendi (' + ', '.join(entry['added']) + ')' +
                             (', yedek: ' + entry['backup'] if entry.get('backup') else '') + '. İstemcide yeni oturum açın.')
                continue
            lines.append('- ' + entry['file'] + ' (yedek: ' + entry.get('backup', '') + ', ' +
                         str(entry.get('reconciled', 0)) + ' hook yenilendi)')
            for change in entry.get('changes', []):
                lines.append('  * ' + change['event'] + ':')
                lines.append('    Eski: ' + plain_text(change.get('old_summary', change.get('old_command', ''))[:80]))
                lines.append('    Yeni: ' + plain_text(change.get('new_summary', change.get('new_command', ''))[:80]))
        if any(entry.get('changes') for entry in result.get('files', [])):
            lines.append('Eski komutlar bu makinenin Python ve vault yollarıyla değiştirildi.')
        return '\n'.join(lines + kept_lines)
    if command == 'triage':
        try:
            from beyin_v3_triage import format_human
            return format_human(result)
        except Exception:
            return json.dumps(result, ensure_ascii=False, indent=2)
    if command == 'selftest':
        status = result.get('status')
        if status == 'error':
            return ('Öz-denetim tamamlanamadı: ' + plain_text(result.get('message', '')) +
                    ('\n' + plain_text(result['hint']) if result.get('hint') else ''))
        if result.get('added'):
            return 'Soru eklendi: ' + plain_text(result.get('questions_path', ''))
        if status == 'no_questions':
            return 'Kasa öz-denetimi (selftest): soru dosyası bulunamadı (' + plain_text(result.get('questions_path')) + '). ' + plain_text(result.get('hint', ''))
        total = result.get('total', 0)
        passed = result.get('passed', 0)
        missed = result.get('missed', [])
        ctrl_total = result.get('controls_total', 0)
        ctrl_passed = result.get('controls_passed', 0)
        regressed = result.get('regressed', [])
        lines = [
            f'Kasa öz-denetimi (selftest): toplam {total} soru, geçen {passed}, kaçan {len(missed)}.',
            f'Kontroller: {ctrl_passed}/{ctrl_total} başarılı.'
        ]
        if result.get("mode") == "context":
            lines.append(f'Bağlam bütçesi {result["budget"]} karakter. Kırpılan cevap sayısı {result["truncated"]}.')
        if regressed:
            lines.append(f'UYARI: {len(regressed)} soru önceki koşuya göre geriledi (eskiden geçiyordu, şimdi kaçtı)!')
        for m in missed[:3]:
            lines.append(f'  - Soru: "{m.get("query")}" -> Beklenen: {m.get("expected_source")}')
        return '\n'.join(lines)
    if command == 'audit':
        try:
            from beyin_v3_audit import format_audit_human
            return format_audit_human(result)
        except Exception:
            return json.dumps(result, ensure_ascii=False, indent=2)
    if command == 'jev':
        features = result.get('features', {})
        provider = result.get('provider')
        lines = ['Jev: ' + jev_mode(result.get('mode'), provider) +
                 (' (kayıtlı: ' + jev_mode(result.get('saved_mode'), provider) + ')'
                  if result.get('kill_switch') else ''),
                 'Özellikler: ' + (', '.join(name + ' ' + ('açık' if value else 'kapalı')
                                             for name, value in features.items()) or 'yok')]
        if result.get('provider') == 'laya':
            lines += ['Sağlayıcı: laya (yerel, model ' + ascii_text(result.get('laya', {}).get('model')) + ')',
                      'Anahtar: gerekmez' + (' (LAYA_API_KEY var)' if result.get('key_present') else '')]
        elif provider == 'openrouter':
            lines += ['Sağlayıcı: openrouter (OpenRouter Decisions API, alpha; model ' +
                      ascii_text(result.get('openrouter', {}).get('model')) + ')',
                      'Anahtar (OPENROUTER_API_KEY): ' + ('var' if result.get('key_present') else 'yok')]
        elif provider == 'google' and result.get('google'):
            lines += ['Sağlayıcı: google (Gemini Decisions API, v1beta; model ' +
                      ascii_text(result.get('google', {}).get('model')) + ')',
                      'Anahtar (GEMINI_API_KEY): ' + ('var' if result.get('key_present') else 'yok')]
        elif provider == 'openai' and result.get('openai'):
            lines += ['Sağlayıcı: openai (OpenAI Decisions API; model ' +
                      ascii_text(result.get('openai', {}).get('model')) + ')',
                      'Anahtar (OPENAI_API_KEY): ' + ('var' if result.get('key_present') else 'yok')]
        elif provider and isinstance(result.get(provider), dict) and result.get('key_variable'):
            lines += ['Sağlayıcı: ' + ascii_text(provider) + ' (model ' + ascii_text(result[provider].get('model')) + ')',
                      'Hedef: ' + ascii_text(result[provider].get('endpoint') or 'yok'),
                      'Anahtar (' + ascii_text(result['key_variable']) + '): ' + ('var' if result.get('key_present') else 'yok')]
        elif provider == 'vercel' and result.get('key_variable'):
            lines += ['Sağlayıcı: vercel',
                      'Anahtar (' + ascii_text(result['key_variable']) + '): ' + ('var' if result.get('key_present') else 'yok')]
        else:
            lines.append('Anahtar: ' + ('var' if result.get('key_present') else 'yok'))
        lines += ['Acil kapatma: ' + ('açık' if result.get('kill_switch') else 'kapalı') +
                  (' (yalnız bu kabuk: BEYIN_JEV_DISABLE=1 yalnız onu taşıyan süreçleri durdurur)'
                   if result.get('kill_switch_source') == 'env' else ''),
                  'Son 24 saat: ' + str(result.get('last_24h', {}).get('calls', 0)) + ' çağrı']
        if result.get('config_issue') == 'provider_not_chosen':
            lines.append('jev.json içindeki sağlayıcı açıkça seçilmemiş (eski sürümden kalan bir ad); seçilene kadar Jev kapalı.'
                         ' Seçmek için: jev shadow --provider <ad>')
        elif result.get('config_issue') == 'credential_in_setting':
            lines.append('jev.json içindeki adreste ya da model adında bir anahtar var. Silip yalnız ortam değişkeninde tutun.')
        elif not result.get('config_valid', True):
            lines.append('Ayar dosyası bozuk; jev.json elle düzeltilmeli.')
        return '\n'.join(lines + jev_lines(result))
    if command == 'jev-audit':
        audit = result.get('audit', {})
        lines = ['Jev auto_context denetimi: ' + ('açık' if audit.get('enabled') else 'kapalı'),
                 'Ayar dosyası: ' + result.get('path', '?'),
                 'Log dosyası: ' + result.get('log_path', '?'),
                 'Not puanları: ' + ('dahil' if audit.get('include_scores') else 'hariç'),
                 'Topical puanı: ' + ('dahil' if audit.get('include_topical') else 'hariç')]
        if result.get('changed'):
            lines.insert(0, 'Jev auto_context denetimi ' + ('etkinleştirildi' if audit.get('enabled') else 'devre dışı bırakıldı'))
        return '\n'.join(lines)
    if command == 'preferences':
        prefs = result['preferences']
        lines = ['Otomatik kontrol: ' + ('açık' if prefs['auto_sync'] else 'kapalı'),
                 'Kontrol aralığı: ' + str(prefs['interval_minutes']) + ' dakika (0 = her olay)',
                 'Otomatik bağlam: ' + {'turn': 'her mesajda', 'session': 'yalnız oturum başında', 'off': 'kapalı'}.get(
                     prefs['context_mode'], str(prefs['context_mode'])),
                 'Bağlam üst sınırı: ' + str(prefs['context_chars']) + ' karakter',
                 'Sır süzgeci: ' + ('açık' if prefs['secret_filter'] else 'kapalı (vault dışından çalışan CLI not, görev, receipt ve checkpoint yazmalarında sır varsa yazma reddedilir; web sayfası, Yakala ve ingest-server kapsamda değil)'),
                 'Sürüm bildirimi: ' + ('açık' if result.get('update_notifications', {}).get('effective') else 'kapalı'),
                 'Proje oturum başı bağlamı: ' + ('açık' if result.get('project_context') == 'on' else 'kapalı')]
        if result.get('update_notifications_notice'):
            lines.append(result['update_notifications_notice'])
        if result.get('project_context_notice'):
            lines.append(result['project_context_notice'])
        if result.get('note_language'):
            lines.append('Not dili: ' + plain_text(result['note_language']))
        if result.get('daily_layout') == 'off':
            lines.append('Daily düzeni: off (receipt görünümleri kapalı)')
        elif result.get('daily_layout') in ('flat', 'v3'):
            layout = result['daily_layout']
            lines.append('Daily düzeni: ' + layout + ' (' +
                         ('daily/YYYY-MM-DD.md' if layout == 'flat' else 'daily/v3/YYYY-MM-DD.md') + ')')
        if result.get('person_template') in ('seed', 'off'):
            lines.append('Kişi şablonu: ' + ('otomatik (seed)' if result['person_template'] == 'seed' else 'kapalı (off)'))
        opening = (result.get('companion_context') or {}).get('context_chars')
        if opening is not None:
            default = result.get('companion_context_default')
            lines.append('Oturum başı hafıza bağlamı: ' + (str(opening) + ' karakter' if opening else
                         f"Claude Code ve Codex'te {default} karakter (varsayılan), diğerlerinde bağlam üst sınırı kadar" if default else
                         'bağlam üst sınırı kadar'))
        if result.get('companion_context_notice'):
            lines.append(result['companion_context_notice'])
        for name, value in (result.get('companion_limits') or {}).items():
            lines.append('Hafıza dosyası sınırı, ' + name + ': ' + (str(value) + ' karakter' if value else 'kapalı'))
        hygiene = result.get('hygiene') or {}
        if hygiene:
            lines.append('Hijyen sinyalleri (varsayılan kapalı): kelime tavanı uyarısı ' +
                         ('açık (' + str(hygiene.get('max_words')) + ' kelime)' if hygiene.get('word_cap_warning') else 'kapalı') +
                         ', klasör soruları ' + ('açık' if hygiene.get('folder_questions') else 'kapalı') +
                         ', terfi raporu ' + ('açık' if hygiene.get('promotion') else 'kapalı'))
        if result.get('hygiene_notice'):
            lines.append(result['hygiene_notice'])
        inbox = result.get('inbox_report') or {}
        if inbox:
            lines.append('Gelen kutusu raporu (varsayılan kapalı): ' +
                         ('açık (' + str(inbox.get('max_items')) + ' not / ' + str(inbox.get('max_days')) + ' gün; ' +
                          ('klasörler: ' + ', '.join(plain_text(name) for name in inbox['folders'])
                           if inbox.get('folders') else 'klasör adından tanıma') + ')'
                          if inbox.get('enabled') else 'kapalı'))
        if result.get('inbox_report_notice'):
            lines.append(result['inbox_report_notice'])
        if result.get('parallel_sessions'):
            lines.append('Paralel oturum bildirimi: ' + ('açık' if result['parallel_sessions'] == 'on' else 'kapalı'))
        if result.get('parallel_sessions_notice'):
            lines.append(result['parallel_sessions_notice'])
        if result.get('context_dedupe'):
            lines.append('Oturum içi tekrar önleme: ' + ('açık' if result['context_dedupe'] == 'on' else 'kapalı'))
        if result.get('context_dedupe_notice'):
            lines.append(result['context_dedupe_notice'])
        if result.get('context_share'):
            lines.append('Bağlam bütçe paylaşımı: ' + ascii_text(result['context_share']))
        if result.get('context_share_notice'):
            lines.append(result['context_share_notice'])
        if result.get('session_goal'):
            lines.append('Oturum hedefi: ' + ('açık' if result['session_goal'] == 'on' else 'kapalı'))
        if result.get('receipt_notice'):
            lines.append('Receipt hatırlatma bildirimi: ' + ('açık' if result['receipt_notice'] == 'on' else 'kapalı'))
        ctx_fill = result.get('context_fill')
        if isinstance(ctx_fill, dict):
            lines.append('Bağlam doluluk hatırlatması: ' +
                         ('açık (ilk eşik ' + str(ctx_fill.get('first_threshold', 150000)) +
                          ', tekrar ' + str(ctx_fill.get('repeat_threshold', 75000)) + ' token)'
                          if ctx_fill.get('enabled') else 'kapalı'))
        if result.get('context_fill_notice'):
            lines.append(result['context_fill_notice'])
        hermes_p = result.get('hermes_platforms') or {}
        if hermes_p.get('attended') or hermes_p.get('unattended'):
            h_parts = []
            if hermes_p.get('attended'):
                h_parts.append('gözetimli: ' + ', '.join(hermes_p['attended']))
            if hermes_p.get('unattended'):
                h_parts.append('gözetimsiz: ' + ', '.join(hermes_p['unattended']))
            lines.append('Hermes platform ayarları: ' + '; '.join(h_parts))
        if result.get('hermes_platforms_notice'):
            lines.append(result['hermes_platforms_notice'])
        if result.get('excluded_components'):
            lines.append('Hariç tutulan bileşenler: ' + ', '.join(result['excluded_components']))
        if result.get('exclusion_notice'):
            lines.append(result['exclusion_notice'])
        lines += [plain_text(notice) for notice in result.get('settings_notices') or []]
        lines += index_exclusion_lines(result.get('index_exclusions'))
        if result.get('index_exclusions_notice') and not (result.get('index_exclusions') or {}).get('error'):
            lines.append(result['index_exclusions_notice'])
        if result.get('index_include_notice'):
            lines.insert(0, plain_text(result['index_include_notice']))
        lines += env_override_lines(result.get('env_overrides'))
        lines.append('Açıkken günde en fazla bir kez GitHub sürüm bilgisi okunur; notlar gönderilmez.')
        lines.append('Yerel kontroller model çağırmaz. Zamanlayıcı kurulmaz.')
        return '\n'.join(lines)
    if command == 'hafta':
        from beyin_v3_recap import format_week
        return format_week(result)
    if command == 'recap':
        if isinstance(result.get('daily_summary'), dict):
            from beyin_v3_recap import format_human
            return format_human(result)
        # --since/--until select local calendar days (as daily/v3 is named); the --days window stays UTC.
        local = result.get('timezone') == 'local'
        lines = ['Kaynaklı etkinlik: ' + (result['from'] or 'başlangıç sınırı yok') + ' - ' + result['through'] +
                 (' (yerel gün; ' if local else ' (UTC; ') + 'ajan kayıtları, bağımsız doğrulanmış olgular değil)']
        if not result['items']:
            lines.append('Bu aralıkta tarihli kayıt yok.')
        for item in result['items']:
            lines.append('\n' + (item.get('day') or item['created_at'][:10]) + '  ' + plain_text(item['summary']))
            lines.append('Kaynak: ' + plain_text(item['source']))
            for ref in item.get('refs', []):
                lines.append('  - ' + plain_text(ref))
            withheld = item.get('refs_withheld') or {}
            if withheld.get('private'):
                lines.append('  (' + str(withheld['private']) + ' özel kaynak bağlantısı gizlendi)')
            if withheld.get('missing'):
                lines.append('  (' + str(withheld['missing']) + ' kaynak artık yok)')
        if result['truncated']:
            lines.append('Yalnız en yeni ' + str(result['shown']) + '/' + str(result['total']) +
                         ' kayıt gösterildi; --limit ile artırabilirsin.')
        if result['undated_omitted']:
            lines.append(str(result['undated_omitted']) + ' tarihsiz/eski biçimli kayıt atlandı.')
        if result.get('missing_source_omitted'):
            lines.append(str(result['missing_source_omitted']) + ' kaydın makbuz dosyası artık yok; atlandı.')
        if result.get('partial') or result.get('source_sync', {}).get('status') == 'degraded':
            lines.append('Uyarı: kaynak eşitlemesi kısmi; ayrıntı için --json kullan.')
        if any(w.get('kind') == 'receipt_view' for w in result.get('source_sync', {}).get('warnings', [])):
            lines.append('Uyarı: receipt view yerel düzenlemesi korundu; arşivleyip yenilemek için beyin.py sync --recover-views kullan.')
        return '\n'.join(lines)
    if command == 'journey':
        from beyin_v3_journey import format_human
        return format_human(result)
    if command == 'parts':
        from beyin_v3_parts import format_human
        return format_human(result) + '\n' + outside_parts_line()
    if command == 'skill-import' and 'findings' in result:
        from beyin_v3_imports import format_human
        return format_human(result)
    if command in ('skill-sync', 'skill-import') and 'synced' in result and status != 'off':
        return '\n'.join(skill_sync_lines(result))
    if command == 'companion-compact':
        if result.get('status') == 'off':
            return 'seed/companion kapalı veya beklemede. Hiçbir şey taşınmadı.'
        lines = []
        for name, entry in result.get('files', {}).items():
            if entry.get('status') in ('compacted', 'planned'):
                lines.append(name + ': ' + str(entry.get('chars')) + ' -> ' + str(entry.get('chars_after')) + ' karakter' +
                             (' olacak' if entry['status'] == 'planned' else '') + ', ' + str(entry.get('moved_chars')) +
                             ' karakter arşive ' + ('taşınacak' if entry['status'] == 'planned' else 'taşındı') + '.')
                if entry.get('protected_cards'):
                    lines.append(name + ': çalışan oturumlara ait ' + str(entry['protected_cards']) +
                                 ' kart korunuyor. Arşivlemek için oturumların kapanmasını bekle.')
                elif not entry.get('within_limit_after'):
                    lines.append(name + ' hala sınırın (' + str(entry.get('limit')) + ') üstünde' + rewrite_note(entry))
            elif entry.get('status') == 'needs_rewrite':
                lines.append(name + ': taşınacak tarihli eski kayıt yok' + rewrite_note(entry))
            elif entry.get('status') == 'deferred_active_sessions':
                count = entry.get('protected_cards')
                detail = f' ({count} kart)' if count else ''
                lines.append(name + ': taşınabilir içerik yok; kartlar çalışan oturumlara ait' + detail + ', oturumlar kapanınca arşivlenecek.')
            elif entry.get('status') == 'conflict':
                lines.append(name + ': işlem sırasında dosya değişti; hiçbir şey taşınmadı, tekrar dene.')
            elif entry.get('status') == 'needs_attention':
                lines.append(name + ': ' + str(entry.get('reason', 'kontrol gerekiyor')) + '.')
            elif entry.get('status') == 'limit_off':
                lines.append(name + ': sınır kapalı, değişiklik yok.')
            elif entry.get('status') == 'within_limit':
                lines.append(name + ': sınır içinde, değişiklik yok.')
        if result.get('status') == 'needs_attention' and not result.get('files'):
            lines.append('Sınır ayarı okunamadı; hiçbir şey taşınmadı.' if result.get('limits_file') == 'invalid'
                         else 'Birden fazla companion klasörü var; hiçbir şey taşınmadı.')
        return '\n'.join(lines + ['Hiçbir metin silinmedi; model çağrılmadı.'])
    if command == 'state-compact':
        def vault_temp(count):
            # Staging copies a killed write left beside a note; older engines do not report them.
            return ', vault\'ta yarım kalmış yazım kopyası: ' + str(count) if isinstance(count, int) else ''

        if status == 'planned':
            return ('Eski olay kaydı: ' + str(result.get('events_prunable', 0)) + ' (yaklaşık ' +
                    megabytes(result.get('event_bytes_prunable', 0)) + ' MB), eski geçici dosya: ' +
                    str(result.get('stale_temp_files', 0)) + ', süresi dolmuş Jev önbelleği: ' +
                    str(result.get('expired_jev_cache', 0)) + vault_temp(result.get('stale_vault_temp_files')) +
                    '. Hiçbir şey değişmedi.')
        if status == 'busy' and 'events_removed' not in result:
            return 'İndeks şu an kullanılıyor; hiçbir şey değişmedi. Açık oturumlar bitince tekrar dene.'
        lines = ['Silinen eski olay kaydı: ' + str(result.get('events_removed', 0)) + ', eski geçici dosya: ' +
                 str(result.get('temp_files_removed', 0)) + ', süresi dolmuş Jev önbelleği: ' +
                 str(result.get('jev_cache_removed', 0)) + '.']
        if result.get('vacuum') == 'done':
            lines.append('Yerel indeks ' + megabytes(result.get('database_bytes_before', 0)) + ' MB -> ' +
                         megabytes(result.get('database_bytes_after', 0)) + ' MB.')
        elif status == 'busy':
            lines.append('İndeks şu an kullanılıyor; VACUUM yapılamadı. Açık oturumlar bitince tekrar dene.')
        else:
            lines.append('VACUUM tamamlanamadı: ' + ascii_text(result.get('vacuum')))
        removed = result.get('vault_temp_files_removed')
        if isinstance(removed, int) and removed > 0:
            return '\n'.join(lines + ["Vault'ta yarım kalmış yazımlardan kalan geçici kopya silindi: " + str(removed) +
                                       '. Notlara dokunulmadı.'])
        return '\n'.join(lines + ['Vault dosyalarına dokunulmadı.'])
    if command == 'feedback':
        if isinstance(result.get('notes'), list):
            return '\n'.join([f"ok'dan çok wrong/stale işaretli not: {len(result['notes'])}"] + [
                f"- {item.get('source')}: ok={item.get('ok', 0)}, wrong={item.get('wrong', 0)}, stale={item.get('stale', 0)}"
                for item in result['notes']])
        if result.get('success'):
            fb = result.get('feedback', {})
            return f"Geri bildirim kaydedildi ({result.get('target')} -> {result.get('verdict')}): ok={fb.get('ok', 0)}, wrong={fb.get('wrong', 0)}, stale={fb.get('stale', 0)}"
        return f"Geri bildirim kaydedilemedi: {result.get('message') or result.get('error', 'unknown error')}"
    if command == 'checkpoint':
        steps = result.get('steps') or {}
        parts = [f"{k}={v.get('status') if isinstance(v, dict) else v}" for k, v in steps.items()]
        summary = ', '.join(parts) if parts else 'adım yok'
        lines = [f"Oturum kontrol noktası ({result.get('status', 'tamamlandı')}): {summary}."]
        if result.get('message'):
            lines.append('Bu oturumdan hiçbir şey kaydedilmedi: istekte card, threads, learn, receipt ya da chat_trace içeriği yok.')
        if result.get('previous_card_archived') is True:
            lines.append('Bu oturumun önceki devir kartı arşivde.')
        if result.get('threads_not_written'):
            lines.append('Daha önce yazıldığı için yeniden yazılmadı: ' +
                         ', '.join(plain_text(text) for text in result['threads_not_written']) +
                         '. Hala gerekiyorsa farklı sözcüklerle gönder.')
        if isinstance(result.get('evidence'), dict):
            evidence_status = result['evidence'].get('status', 'unknown')
            label = 'Kayıt kanıtı: ' if evidence_status == 'verified' else 'Uyarı: Kayıt kanıtı: '
            lines.append(label + plain_text(str(evidence_status)))
        goal = result.get('goal')
        if goal:
            lines.append('Bu oturumun hedefi: ' + plain_text(goal['text']))
            if goal.get('other_named_sources'):
                lines.append('Hedefte adı geçmeyen notlar: ' + ', '.join(plain_text(path) for path in goal['other_named_sources']))
        touched = result.get('touched')
        if isinstance(touched, dict) and isinstance(touched.get('notes'), list):
            # The notes the session changed, from the write log (#968 item 4), not from the agent's claim.
            names = [plain_text(str(note.get('source'))) for note in touched['notes'] if isinstance(note, dict)]
            more = touched.get('more') or 0
            lines.append('Bu oturumda değişen notlar (yazım kaydı): ' + (', '.join(names) if names else 'yok') +
                         (f' (+{more})' if more else ''))
        return '\n'.join(lines)

    if command == 'mutation-queue':
        if isinstance(result.get('enabled'), bool):
            return ('Çevrimdışı mutasyon kuyruğu: ' + ('açık' if result['enabled'] else 'kapalı (açmak için: beyin.py mutation-queue --enable)') +
                    '; ' + str(result.get('pending_count', 0)) + ' bekleyen, ' + str(result.get('conflict_count', 0)) +
                    ' çakışma, ' + str(result.get('failed_count', 0)) + ' başarısız.')
        if 'replayed' in result:
            text = ('Kuyruk yeniden çalıştırıldı: ' + str(result.get('applied', 0)) + ' uygulandı, ' +
                    str(result.get('conflicts', 0)) + ' çakışma, ' + str(result.get('failed', 0)) + ' başarısız.')
            if result.get('source_sync', {}).get('status') in ('error', 'degraded', 'conflict'):
                text += ('\nKaynak eşitlemesi dikkat gerektiriyor; tanılamak ve indeksi yenilemek için '
                         'beyin.py sync çalıştır. Uygulanan kayıtları yeniden kuyruğa ekleme.')
            return text
        if 'pruned' in result:
            return 'Kuyruktan ' + str(result['pruned']) + ' kayıt temizlendi; ' + str(result.get('remaining', 0)) + ' kayıt kaldı.'
        if result.get('mutation_id'):
            return ('Kuyruk kaydı ' + plain_text(result['mutation_id']) + ': ' + plain_text(result.get('status', '')) +
                    (' (zaten kuyrukta)' if result.get('duplicate') else '') + '.')
    if command == 'doctor':
        py_cmd = python_command()
        attention_count = doctor_attention_count(result)
        opening = doctor_opening_lines(result, attention_count, py_cmd)
        labels = {
            'never_seen': 'Henüz gerçek bir istemci oturumu gözlenmedi; ilk sohbetinizde izlenmeye başlar (Codex, Kiro ve Antigravity önce güven onayı ister).',
            'observed_metadata': 'Oturum olayları normal şekilde gözleniyor.',
            'pending': 'İşlenmeyi bekleyen oturum olayları var; eşitlemek için: ' + py_cmd + ' beyin.py sync',
            'needs_attention': 'Kontrol gerektiren bir sorun var; ayrıntılar aşağıda listelenmiştir.',
        }
        lines = [
            *opening,
            'Beyin ' + (installed_version or 'sürümü bilinmiyor'),
            labels.get(status, 'Sağlık kontrolü tamamlandı.'),
            'Bekleyen iş: ' + str(result.get('pending_events', 0)),
        ]
        lines += damaged_file_lines(result)
        lines += parts_held_lines(result)
        for name, policy in result.get('hook_ownership', {}).items():
            label = {'off': 'kapalı', 'replaced': 'devralındı', 'held': 'beklemede'}[policy]
            lines.append(f'Kanca kaydı {name} ({label})')
        for row in result.get('hook_registrations_left', []):
            lines.append(f"Bilgi: {row['file']} hala Beyin kancasını çağırıyor ({', '.join(row['events'])}); "
                         'kendi dağıtıcınız da çalışıyorsa iki motor birlikte çalışır. Girdiyi kaldırın '
                         'ya da kaydı off yapıp resmi paketin kurucusunu (scripts/install_v3.py) aynı --vault '
                         've --state ile çalıştırın.')
        if 'jobs/receipt-gate' in result.get('parts_off', ()):
            lines.append('Bilgi: jobs/receipt-gate kapalı. Eksik receipt sayılmıyor.')
        if result.get('note_language'):
            lines.append('Not dili: ' + plain_text(result['note_language']))
        elif result.get('note_language_notice'):
            lines.append(plain_text(result['note_language_notice']))
        if result.get('quarantined_hook_events'):
            lines.append(f"Bozuk kanca kaydı sayısı {result['quarantined_hook_events']}. "
                         "Kayıtların asılları yerel state klasöründe hook-queue/*.invalid olarak korunuyor.")
        homepages = result.get('workspace_homepages') or {}
        lines += homepage_lines(homepages, py_cmd)
        # Another sync settles no value on a page; it can when the refresh itself failed (a row without a page).
        told = homepages and all(row.get('homepage') or row.get('private') for key in ('conflicts', 'warnings') for row in homepages.get(key) or [])
        sync_status, left_out = doctor_sync_status(result), unreadable_notes_lines(result)
        if sync_status == 'conflict':
            lines.append('Çakışan notlar var (ör. aynı id iki notta). Hangileri olduğunu ve ne yapacağınızı görmek için: ' +
                         py_cmd + ' beyin.py sync')
        elif sync_status == 'error' and not left_out or sync_status == 'degraded' and not left_out and not told:
            # With a list of notes, the list ends in the step that helps.
            lines.append('Kaynak eşitlemesinde sorun var; durumu düzeltmek için: ' + py_cmd + ' beyin.py sync')
        privacy_spellings = privacy_spelling_count(result)
        if privacy_spellings:
            # Count only: doctor output reaches agents, and the path of such a note is often its title.
            lines.append('Gizlilik yazımı uyarısı: ' + str(privacy_spellings) + ' notun gizlilik alanı standart dışı '
                         'yazılmış (ör. private: true, tags: [private], Visibility: Private). Bu sürüm onları tanıyor; '
                         'eski bir sürüme dönülürse not açığa çıkabilir ya da indeksten düşebilir. Not adlarını ve '
                         'doğru yazımı görmek için: ' + py_cmd + ' beyin.py sync')
        privacy_open = privacy_open_count(result)
        if privacy_open:
            lines.append('Gizlilik uyarısı: ' + str(privacy_open) + ' notta gizlilik isteği gibi duran ama notu gizlemeyen '
                         'bir alan var (ör. gizlilik: gizli, is_private: true). Bu notlar açık; aramada ve ajan bağlamında '
                         'çıkabilir. Gizlemek için üst bilgiye visibility: private, açık kalacaksa visibility: internal '
                         'yazın. Not adları için: ' + py_cmd + ' beyin.py sync')
        lines += left_out
        weekly = result.get('weekly_write_evidence')
        if weekly:
            lines.append('Son 7 gün. ' + weekly['message'])
            if weekly.get('truncated'):
                lines.append('Sayım en güncel 100 kaydı kapsar.')
        repeated = result.get('repeated_rules') or []
        if repeated:
            top = repeated[0]
            lines.append(f"{len(repeated)} kural birden fazla kez düzeltildi. En sık tekrarlanan "
                         f"({top['count']} kez): {plain_text(top['line'])}. Bu kural bir otomatik kontrole aday.")
        lines += missing_companion_lines(result.get('companion_sources'))
        if result.get('hook-error.json'):
            lines.append('Son kanca (hook) çalışmasında hata kaydedildi; ayrıntıyı görmek için ajanınıza "beyin doktor" deyin.')
        timeouts = result.get('context_timeouts')
        if isinstance(timeouts, dict) and timeouts.get('count'):
            from datetime import datetime
            lines.append(f"Süre sınırı (bilgi): son {timeouts['days']} günde {timeouts['count']} isteme otomatik not bağlamı "
                         f"yetişmedi, en son {datetime.fromtimestamp(timeouts['last_at']):%d.%m.%Y %H:%M}. O notları "
                         'ajanınıza sorarak getirebilirsiniz.')
        lines += hook_times_lines(result.get('claude_hook_times'), py_cmd)
        tc = result.get('task_completion') if isinstance(result.get('task_completion'), dict) else {}
        if tc.get('error'):
            lines.append('Görev tamamlama kontrolü tamamlanamadı; ayrıntı için --json çıktısına bakın.')
        elif tc.get('strict_issue_count'):
            lines.append('Görev tamamlama uyarısı: ' + str(tc['strict_issue_count']) +
                         ' görevde tamamlanma kaydı eksik; ilgili görev notlarını kontrol edin.')
        val = result.get('validity') if isinstance(result.get('validity'), dict) else {}
        if val.get('error'):
            lines.append('Not geçerlilik kontrolü tamamlanamadı; ayrıntı için --json çıktısına bakın.')
        elif val.get('ignored_rejection_count'):
            lines.append('Not geçerlilik uyarısı: ' + str(val['ignored_rejection_count']) +
                         ' reddedilmiş kayıt hala etkin notlarda duruyor; notları gözden geçirin.')
        omp_global = result.get('omp_global_hook') if isinstance(result.get('omp_global_hook'), dict) else {}
        if omp_global.get('stale'):
            lines.append('Genel OMP kanca kopyası güncel değil: ' + plain_text(omp_global.get('path')) +
                         '. Eski kopyayı güncelleyin veya kaldırın.')
        lines += lifecycle_lines(result)
        jev = result.get('jev') or {}
        if jev.get('kill_switch_source') == 'env' and jev.get('saved_mode', 'off') != 'off':
            lines.append('Akıllı bağlam desteği (Jev): yalnız bu kabukta kapalı (BEYIN_JEV_DISABLE=1 yalnız onu '
                         'taşıyan süreçleri durdurur); kayıtlı mod: ' +
                         _doctor_jev_mode(jev.get('saved_mode'), jev.get('provider')) + '.')
        elif jev.get('mode', 'off') == 'off':
            lines.append('Akıllı bağlam desteği (Jev): kapalı (ek işlem gerekmiyor).')
        else:
            lines.append('Akıllı bağlam desteği (Jev): ' + _doctor_jev_mode(jev['mode'], jev.get('provider')) +
                         (', sağlayıcı: ' + plain_text(jev['provider']) + ' (' if jev.get('provider') not in (None, 'typesafe', 'vercel')
                          else ' (') + 'otomatik bağlam: ' +
                         ('açık' if jev.get('automatic_model_calls') else 'kapalı') + '), son 24 saat ' +
                         str(jev.get('last_24h', {}).get('calls', 0)) + ' çağrı')
            if (jev.get('vercel') or {}).get('missing'):
                lines.append('Akıllı bağlam desteği (Jev) istek göndermiyor. Vercel için eksik ya da kullanılamaz: ' +
                             plain_text(', '.join(jev['vercel']['missing'])) + '. İkisi birlikte gerekir: VERCEL_API_KEY ve VERCEL_BASE_URL.')
            if jev.get('context_mode_notice'):
                cm = plain_text(jev.get('context_mode', (result.get('preferences') or {}).get('context_mode', '?')))
                lines.append("Akıllı bağlam desteği (Jev) yalnızca 'context_mode: turn' ile çalışır; şu an '" +
                             cm + "' modunda. Etkinleştirmek için: " + py_cmd + ' beyin.py preferences --context-mode turn')
        if jev.get('config_issue') == 'provider_not_chosen':
            lines.append('Akıllı bağlam (Jev) kapalı: jev.json içindeki sağlayıcı açıkça seçilmemiş. Seçmek için: ' +
                         py_cmd + ' beyin.py jev shadow --provider <ad>')
        elif jev.get('config_issue') == 'credential_in_setting':
            lines.append('jev.json içindeki adreste ya da model adında bir anahtar var. Silip yalnız ortam değişkeninde tutun.')
        elif jev.get('config_valid') is False:
            lines.append('Akıllı bağlam ayarı (jev.json) bozuk; dosyayı düzeltin.')
        if (jev.get('remote_policy') or {}).get('status') == 'error':
            lines.append('Uzak paylaşım kuralı (.beyin-remote.json) bozuk; düzeltilene kadar Jev isteği yapılmaz.')
        # Context-fill reminder (issue #685)
        ctx_fill = result.get('context_fill') or {}
        if ctx_fill.get('enabled'):
            lines.append('Bağlam doluluk hatırlatması: etkin (ilk eşik ' + str(ctx_fill.get('first_threshold', 150000)) +
                         ', tekrar ' + str(ctx_fill.get('repeat_threshold', 75000)) + ' token)')
        elif ctx_fill.get('enabled') is False:
            lines.append('Bağlam doluluk hatırlatması: kapalı')
        elif ctx_fill.get('status') == 'invalid':
            lines.append('Bağlam doluluk hatırlatması: ayar geçersiz (' + plain_text(ctx_fill.get('error', 'bilinmeyen hata')) +
                         '); ayar dosyasını kontrol edin.')
        lines += env_override_lines(result.get('env_overrides'))
        if result.get('secrets_redacted'):
            lines.append('Sır süzgeci ' + str(result['secrets_redacted']) + ' gizli bilgi eşleşmesini [REDACTED] olarak yazdı.')
        cov = result.get('receipt_coverage')
        if isinstance(cov, dict) and cov.get('total', 0) > 0:
            ratio = cov.get('ratio')
            pct = int(round(ratio * 100)) if ratio is not None else 0
            d7 = cov.get('last_7d', {})
            d7_text = ''
            if d7.get('total', 0) > 0 and d7.get('ratio') is not None:
                d7_text = ', son 7 gün: %' + str(int(round(d7['ratio'] * 100)))
            # A question-only session needs no receipt; name how many of the missing ones saw no edit (#212).
            unobserved = cov.get('missing_no_observed_edit')
            unobserved_text = ('; ' + str(unobserved) + ' eksik oturumda düzenleme gözlenmedi'
                               if isinstance(unobserved, int) and unobserved > 0 else '')
            lines.append('Oturum kaydı kapsamı: %' + str(pct) + ' (' + str(cov['covered']) + '/' + str(cov['total']) + ' oturum' + d7_text + ')'
                         + unobserved_text)
        hermes_without_terminal = cov.get('hermes_without_terminal', 0) if isinstance(cov, dict) else 0
        if hermes_without_terminal > 0:
            lines.append('Hermes: ' + str(hermes_without_terminal) +
                         ' oturumda son tur için kapanış sinyali gözlenmedi (oturum kaydı kapsamı dışında).')
        review = result.get('learning_review') or {}
        if review.get('pending') or review.get('missing_label') or review.get('empty_label'):
            lines.append(learning_review_line(review) + ' İncelemek için ' + py_cmd + ' beyin.py learn --review')
        kf = result.get('knowledge_freshness')
        if isinstance(kf, dict) and kf.get('status') == 'unavailable':
            lines.append('Son bilgi damıtması: ölçülemedi (' + plain_text(kf.get('error') or 'hata') + '); daha sonra tekrar deneyin.')
        elif isinstance(kf, dict):
            if kf.get('last_distilled_at') is not None:
                days = kf.get('days_ago', 0)
                time_text = 'bugün' if days == 0 else ('1 gün önce' if days == 1 else str(days) + ' gün önce')
                lines.append('Son bilgi damıtması: ' + time_text + ' (o tarihten beri ' + str(kf.get('receipts_since', 0)) + ' oturum kaydı)')
            else:
                lines.append('Son bilgi damıtması: henüz kavram notu damıtılmadı (toplam ' + str(kf.get('receipts_since', 0)) + ' oturum kaydı; çalıştıkça oluşur)')
        gone = result.get('receipt_refs') or {}
        if gone.get('missing'):
            lines.append(f"Oturum kayıtlarındaki yollar (bilgi): {gone['refs']} bağlantıdan {gone['missing']} tanesinin dosyası "
                         f"bulunamadı ({gone['receipts']} kayıtta). Not taşınmış, adı değişmiş ya da silinmiş olabilir; "
                         'eski kayıtlar değiştirilmez, bir şey yapmanıza gerek yok.')
        scheduled = result.get('scheduled_check') or {}
        if scheduled.get('status') == 'ok':
            lines.append('Zamanlanmış denetim (bilgi): son kontrol ' + str(scheduled.get('age_hours', '?')) + ' saat önce, sağlıklı.')
        elif scheduled.get('status') in ('needs_attention', 'error'):
            # Its sync findings come from a sync this report does not run: name them, how to see them and how to clear the record.
            found = scheduled.get('issues') if isinstance(scheduled.get('issues'), dict) else {}
            kinds = ', '.join(label + ' (' + str(found[kind]) + ')' for kind, label in _SCHEDULED_ISSUES if kind in found)
            # sync does not list managed file changes or damaged files; doctor does. A mixed record still starts with sync.
            detail = 'doctor' if found and set(found) <= {'managed_files', 'damaged_files'} else 'sync'
            lines.append('Zamanlanmış denetim: son kontrol ' + str(scheduled.get('age_hours', '?')) + ' saat önce, ' +
                         ('dikkat gerekiyor' + (' (' + kinds + ')' if kinds else '') if scheduled['status'] == 'needs_attention'
                          else 'denetim tamamlanamadı') +
                         '. Ayrıntı için: ' + py_cmd + ' beyin.py ' + detail + '; düzelttikten sonra kaydı yenilemek için: ' +
                         py_cmd + ' beyin.py scheduled-check')
        lines.extend(_thread_count_lines(scheduled.get('threads'), py_cmd + ' beyin.py'))
        for conflict in result.get('instruction_conflicts', []):
            lines.append('Talimat çelişkisi: ' + plain_text(conflict['file']) + ' içinde V2 derleyici ifadesi var ("' +
                         plain_text(conflict.get('snippet', '')) + '"). Bu metin V3 ajan damıtmasıyla çelişiyor; eski derleyici talimatlarını kaldırın.')
        if result.get('receipt_view_conflicts'):
            lines.append('Oturum özeti görünümü çakışması: ' + ', '.join(plain_text(c['source']) for c in result['receipt_view_conflicts']) +
                         '. Görünümleri arşivleyip yeniden üretmek için: ' + py_cmd + ' beyin.py sync --recover-views')
        for row in result.get('katman', {}).get('degisen_yonetilen', []):
            reason = {'deleted': 'silinmiş', 'unreadable': 'okunamadı'}.get(row['reason'], 'değişmiş')
            lines.append(f"Yönetilen dosya {reason}: " + plain_text(row['path']) +
                         ('. ' + plain_text(row['hint']) if row.get('hint') else ''))
        additions = result.get('katman', {}).get('skill_ekleri', [])
        if additions:
            lines.append('Yerel beceri ekleri (.agents/skills-local/): ' + ', '.join(
                plain_text(row['skill']) + (' (beceri bulunamadı)' if row['yetim'] else '') for row in additions))
        other_hooks = result.get('katman', {}).get('diger_hooklar', [])
        if other_hooks:
            lines.append('Başka kancalar (bilgi): ' + ', '.join(
                plain_text(row['file']) + ' ' + plain_text(row['event']) + ' (' + plain_text(row['handler']) + ')'
                for row in other_hooks) + '. ' + plain_text(result['katman'].get('diger_hooklar_notu', '')))
        if result.get('skill_conflicts'):
            lines.append(skill_conflict_line(result['skill_conflicts'], py_cmd))
        if result.get('skill_copies_behind'):
            lines.append('Kopyası geride kalan beceriler (bilgi): ' + ', '.join(plain_text(x) for x in result['skill_copies_behind']) +
                         '. İstemciler eski metni okuyor olabilir; kasada açılan bir sonraki oturum eşitler, hemen eşitlemek için: ' +
                         py_cmd + ' beyin.py skill-sync')
        if result.get('skill_unmanaged'):
            lines.append('Beceri klasöründeki yönetilmeyen girdiler (bilgi): ' + ', '.join(plain_text(x) for x in result['skill_unmanaged']) +
                         '; bir şey yapmanıza gerek yok.')
        if result.get('excluded_components'):
            lines.append('Hariç tutulan bileşenler: ' + ', '.join(plain_text(x) for x in result['excluded_components']) + '.')
        if result.get('pending_exclusions') or result.get('exclusions_pending'):
            lines.append('Hariç tutma değişikliği bekliyor (' + ', '.join(plain_text(x) for x in result.get('pending_exclusions', [])) +
                         '): daha yeni bir sürüme güncellenince uygulanır; aynı sürümde beyin.py update bunu uygulamaz. '
                         'Hemen uygulamak için resmi paketin kurucusunu (scripts/install_v3.py) aynı --vault ve --state '
                         'ile çalıştırın.')
        if result.get('exclusions_error'):
            lines.append('.beyin-exclusions.json geçersiz; düzeltilene kadar güncelleme durur: ' + plain_text(result['exclusions_error']))
        hygiene = result.get('companion_hygiene') or {}
        if hygiene.get('status') == 'unavailable':
            lines.append('Hafıza hijyeni ölçülemedi (' + plain_text(hygiene.get('error', 'hata')) + '); daha sonra tekrar deneyin.')
        parallel_on = isinstance(result.get('parallel_sessions'), dict) and result['parallel_sessions'].get('enabled') is True
        hygiene_entries = _companion_hygiene_entries(hygiene, result.get('sync_warnings'))
        # --last-session-chars is one limit for every Last-Session.md: suggest the one size that fits them all.
        session_sizes = [entry['chars'] for _, file_name, entry, _ in hygiene_entries if file_name == 'Last-Session.md'
                         and isinstance(entry.get('chars'), int) and isinstance(entry.get('limit'), int)]
        suggested = ((max(session_sizes) + 999) // 1000) * 1000 if session_sizes else 0
        for label, file_name, entry, project in hygiene_entries:
            sized = isinstance(entry.get('chars'), int) and isinstance(entry.get('limit'), int)
            prefix = ('Hafıza hijyeni: ' + plain_text(label) +
                      (f' {entry["chars"]} karakter (sınır {entry["limit"]}). ' if sized else ' sınırı aşıyor. '))
            if parallel_on and file_name == 'Last-Session.md' and sized:
                own = ((entry['chars'] + 999) // 1000) * 1000
                if own <= 200000:  # beyin_v3_companion.LIMIT_RANGE upper bound
                    advice = (f'Bu kartlar hala gerekliyse: "{py_cmd} beyin.py preferences '
                              f'--last-session-chars {suggested if suggested <= 200000 else own}". ')
                else:
                    advice = 'Dosya desteklenen sınır tavanını aşıyor; arşivlemeden önce devir kartlarını gözden geçirin. '
                lines.append(prefix + 'Paralel oturum bildirimi açık; diğer oturumların taze kartlarını yalnız bu uyarıyı '
                             'kaldırmak için sıkıştırmayın. ' + advice +
                             ('Diğer oturumlar bittikten sonra eski kayıtları ayrı bir arşiv notuna taşıyın; '
                              'companion-compact bu proje dosyasını kapsamaz.' if project else
                              'Sıkıştırmayı diğer oturumlar bittikten sonra yapın.'))
            elif project:
                # companion-compact only shortens the main companion folder; naming it here sends the
                # user to a command that leaves this file untouched.
                lines.append(prefix + 'companion-compact yalnız ana companion klasörünü kısaltır, bu proje dosyasını '
                             'kapsamaz; ajanınızdan eski kayıtları silmeden ayrı bir arşiv notuna taşımasını isteyin.')
            else:
                lines.append(prefix + 'Ajanınıza "' + py_cmd +
                             ' beyin.py companion-compact" çalıştırmasını söyleyin; eski kayıtlar arşive taşınır, metin silinmez.')
        threads_size = (hygiene.get('files') or {}).get('Threads.md') or {}
        if threads_size.get('parked'):
            lines.append(f'Beklemede (bilgi): Threads.md içinde {threads_size["parked"]} konu, {threads_size.get("parked_chars", "?")} '
                         'karakter; açılışta gösterilmez, arşive taşınmaz.')
        storage = result.get('state_storage') or {}
        if storage.get('compact_suggested'):
            lines.append('Yerel indeks (bilgi): ' + megabytes(storage['database_bytes']) + ' MB, bunun ' +
                         megabytes(storage['free_bytes']) + ' MB boş alan. Diske geri vermek için: ' +
                         py_cmd + ' beyin.py state-compact')
        rules_opening = result.get('companion_rules_opening') or {}
        if rules_opening.get('status') == 'stale':
            lines.append('Kurallar.md kaynak doğrulaması güncel değil (bilgi); açılış ölçümü için ' + py_cmd + ' beyin.py sync çalıştırın.')
        if rules_opening.get('status') == 'clipped':
            lines.append('Kurallar.md açılışta kırpılıyor: kural metni ' + str(rules_opening['chars']) +
                         ' karakter; Claude Code açılışı bu ayarlarla (' + str(rules_opening['budget']) +
                         ' karakter) en fazla ' + str(rules_opening['share']) + ' karakterini tam gösterir' +
                         (' (gerekçeler de çıkarıldı)' if rules_opening.get('reasons_omitted') else '') +
                         '. Oturuma özel bildirimler gerçek açılışta bu payı azaltabilir. '
                         'Eski tam metni aynı klasördeki Kurallar-Detay.md notuna aynen kopyalayın. '
                         'Kısa kuralda koşulu, istisnayı ve ayrıntıya bağlantıyı koruyun.')
            omitted = rules_opening.get('omitted_rules')
            if omitted:
                lines.append(f'Gösterilmeyen kural sıraları {omitted["first"]}-{omitted["last"]} '
                             f'({omitted["count"]}/{omitted["total"]}).')
                if not rules_opening.get('pinned_omitted'):
                    lines.append('Açılışta gerekli birkaç maddeyi <!-- beyin:pin --> ile işaretleyebilirsiniz.')
            if rules_opening.get('pinned_omitted'):
                lines.append(pinned_overflow(rules_opening['pinned_omitted']))
        for proj in rules_opening.get('project_rules') or []:
            source = plain_text(proj.get('source') or proj.get('project') or 'Kurallar.md')
            if proj.get('status') == 'stale':
                lines.append('Proje Kurallar.md kaynak doğrulaması güncel değil (bilgi): ' + source +
                             '; açılış ölçümü için ' + py_cmd + ' beyin.py sync çalıştırın.')
            elif proj.get('status') == 'clipped':
                lines.append('Proje Kurallar.md açılışta kırpılıyor: ' + source + ' ' +
                             str(proj['chars']) + ' karakter; Claude Code proje açılışı bu ayarlarla (' +
                             str(rules_opening.get('budget')) + ' karakter) en fazla ' + str(proj['share']) +
                             ' karakterini tam gösterir' +
                             (' (gerekçeler de çıkarıldı)' if proj.get('reasons_omitted') else '') +
                             '. Eski tam metni proje klasöründeki Kurallar-Detay.md notuna aynen kopyalayın. '
                             'Kısa kuralda koşulu, istisnayı ve ayrıntıya bağlantıyı koruyun.')
                p_omitted = proj.get('omitted_rules')
                if p_omitted:
                    lines.append(f'Gösterilmeyen proje kural sıraları ({source}) '
                                 f'{p_omitted["first"]}-{p_omitted["last"]} '
                                 f'({p_omitted["count"]}/{p_omitted["total"]}).')
                    if not proj.get('pinned_omitted'):
                        lines.append('Bu projede açılışta gerekli birkaç maddeyi <!-- beyin:pin --> ile işaretleyebilirsiniz.')
                if proj.get('pinned_omitted'):
                    lines.append(pinned_overflow(proj['pinned_omitted'], source))
        checked, total = rules_opening.get('project_rules_checked'), rules_opening.get('project_rules_total')
        if isinstance(checked, int) and isinstance(total, int) and checked < total:
            lines.append(f'Proje Kurallar.md ölçümü ilk {checked} dosyayla sınırlı (bilgi): {total} dosyanın '
                         f'{total - checked} tanesi ölçülmedi.')
        lines += companion_opening_lines(result.get('companion_opening'))
        lines += project_rule_diagnosis_lines(result.get('project_rule_diagnosis'))
        references = result.get('instruction_references') or {}
        if references.get('status') == 'unavailable':
            lines.append('Talimat ve beceri bağlantı denetimi tamamlanamadı (bilgi): ' +
                         plain_text(references.get('error', 'bilinmeyen hata')) + '.')
        elif references.get('dead_count'):
            shown = ', '.join(plain_text(entry['file']) + ':' + str(entry['line']) + ' -> ' + plain_text(entry['target'])
                              for entry in references['dead'][:3])
            more = references['dead_count'] - min(3, len(references['dead']))
            lines.append('Talimat ve beceri dosyalarında kırık bağlantı (bilgi): ' + shown +
                         (' ve ' + str(more) + ' tane daha' if more > 0 else '') + '.')
        supersedes = result.get('supersedes') or {}
        lines += supersedes_lines(supersedes.get('dead'), supersedes.get('dead_count'), supersedes.get('dead_private_count'))
        lines += privacy_summary_lines(result)
        boundary_report = result.get('boundary') or {}
        boundary_lines = {
            'parent_obsidian_index': 'Kök sınırı (bilgi): üst klasörde de bir .obsidian var; Obsidian üst klasörü açıp bu kasayı alt klasör sayabilir.',
            'no_root_obsidian': 'Kök sınırı (bilgi): kasa kökünde .obsidian yok; Obsidian\'da tam olarak bu klasörü açın.',
        }
        for finding in boundary_report.get('findings') or []:
            code = str(finding).split(':', 1)[0]
            if code == 'code_inside_vault':  # kasa_excluded: privacy_summary_lines names those folders
                lines.append('Kök sınırı (bilgi): kasa içinde kod klasörü var (' + ', '.join(plain_text(name) for name in boundary_report.get('code_dirs', [])[:5]) +
                             '); kod deposunu hafıza kasasının dışında tutun.')
            elif code == 'nested_git_repository':
                lines.append('Kök sınırı (bilgi): kasa içinde ayrı Git deposu var (' + ', '.join(plain_text(name) for name in boundary_report.get('nested_repositories', [])[:3]) + ').')
            elif code == 'backup_artifacts':
                lines.append('Kök sınırı (bilgi): kökte yedek ya da eşitleme kopyası var (' + ', '.join(plain_text(name) for name in boundary_report.get('backup_artifacts', [])[:5]) +
                             '); özel bir kopya taşıyor olabilir.')
            elif code in boundary_lines:
                lines.append(boundary_lines[code])
        review = result.get('review') or {}
        if review.get('due_count'):
            lines.append('Yeniden bakma tarihi gelen not (review_at, bilgi): ' + named_rows(
                [plain_text(entry['source']) + ' (' + str(entry['days_overdue']) + ' gün)' for entry in review['due']],
                review['due_count'], review.get('due_private_count')) + '.')
        if review.get('invalid_count'):
            lines.append('Gerçek tarih olmayan review_at (bilgi): ' + named_rows(
                [plain_text(entry['source']) for entry in review['invalid']], review['invalid_count'],
                review.get('invalid_private_count')) + '.')
        closed = result.get('closed_tasks') or {}
        if closed.get('closed_count'):
            lines.append(str(closed.get('days', 30)) + ' günden eski kapalı görev tasks/ altında duruyor (bilgi, taşıma sizin kararınız): ' +
                         named_rows([plain_text(entry['source']) + ' (' + str(entry['days_old']) + ' gün)' for entry in closed.get('closed') or []],
                                    closed['closed_count'], closed.get('closed_private_count')) + '.')
        cap = result.get('word_cap') or {}
        if cap.get('over_count'):
            lines.append('Kelime tavanını (' + str(cap['cap']) + ') aşan not (bilgi): ' + named_rows(
                [plain_text(entry['file']) + ' (' + str(entry['words']) + ' kelime)' for entry in cap.get('over') or []],
                cap['over_count'], cap.get('over_private_count')) + '.')
        promo = result.get('promotion') or {}
        if promo.get('hot'):
            lines.append('Sıcak klasörler (son ' + str(promo.get('window_days', 30)) + ' gün dokunma): ' +
                         ', '.join(plain_text(entry['folder']) + ' (' + str(entry['touches']) + ')' for entry in promo['hot'][:3]))
        if promo.get('cold'):
            lines.append('Soğuk klasörler (terfi kararı sizin): ' +
                         ', '.join(plain_text(entry['folder']) + ' (' + str(entry['days_quiet']) + ' gün)' for entry in promo['cold'][:3]))
        waiting = [entry for entry in (result.get('inbox') or {}).get('folders') or []
                   if entry.get('attention') or entry.get('error')]
        if waiting:
            lines.append('Gelen kutusunda bekleyen (bilgi, işleme kararı sizin): ' + ', '.join(
                plain_text(entry['folder']) + (' (okunamadı: ' + plain_text(entry['error']) + ')' if entry.get('error') else
                                               ' (' + str(entry['notes']) + ' not, en eskisi ' + str(entry['oldest_days']) + ' gün)')
                for entry in waiting[:3]) + (' ve ' + str(len(waiting) - 3) + ' klasör daha' if len(waiting) > 3 else '') + '.')
        parallel = result.get('parallel_sessions') or {}
        if parallel.get('enabled'):
            lines.append('Paralel oturum bildirimi: açık (son 45 dakikada etkin ' + str(parallel.get('active', 0)) + ' oturum işareti)')
        elif parallel.get('valid') is False:
            lines.append('parallel-sessions.json geçersiz; paralel oturum bildirimi kapalı sayılıyor, dosyayı kontrol edin.')
        dedupe = result.get('context_dedupe') or {}
        if dedupe.get('enabled'):
            lines.append('Oturum içi tekrar önleme: açık (' + str(dedupe.get('sessions', 0)) + ' oturum defteri)')
        elif dedupe.get('valid') is False:
            lines.append('context-dedupe.json geçersiz; oturum içi tekrar önleme kapalı sayılıyor, dosyayı kontrol edin.')
        usage = result.get('note_usage') or {}
        if isinstance(usage, dict) and usage.get('tracked', 0) > 0:
            totals = usage.get('feedback_totals', {})
            lines.append(
                f"Not kullanım takibi: {usage.get('tracked', 0)} kayıt, "
                f"{usage.get('dead_weight_count', 0)} hiç kullanılmayan not, "
                f"geri bildirim [faydalı: {totals.get('ok', 0)}, yanlış: {totals.get('wrong', 0)}, eskimiş: {totals.get('stale', 0)}]"
            )

        queue = result.get('mutation_queue') or {}
        if queue.get('valid') is False:
            lines.append('mutation-queue-settings.json geçersiz; çevrimdışı kuyruk kapalı sayılıyor, dosyayı kontrol edin.')
        if queue.get('enabled') or queue.get('queue_exists'):
            steps = []
            if queue.get('status') != 'invalid':
                if queue.get('pending_count'):
                    steps.append('kasaya uygulamak için: ' + py_cmd + ' beyin.py mutation-queue --replay')
                reviewed = [name for name, key in (('conflict', 'conflict_count'), ('failed', 'failed_count')) if queue.get(key)]
                if reviewed:
                    steps.append('incelemek için: ' + py_cmd + ' beyin.py mutation-queue --list' +
                                 (' --status ' + reviewed[0] if len(reviewed) == 1 else '') +
                                 '; inceledikten sonra kayıt kimliğiyle --retry ya da --dismiss')
            lines.append('Çevrimdışı işlem kuyruğu: ' + ('açık' if queue.get('enabled') else 'kapalı') +
                         (' (kuyruk dosyası okunamadı)' if queue.get('status') == 'invalid' else
                          ' (' + str(queue.get('pending_count', 0)) + ' bekleyen, ' + str(queue.get('conflict_count', 0)) +
                          ' çakışma, ' + str(queue.get('failed_count', 0)) + ' başarısız)') +
                         ''.join('; ' + step for step in steps))
        devices = result.get('devices') or {}
        if devices.get('valid') is False:
            lines.append('devices.json geçersiz; çoklu cihaz düzeni kapalı sayılıyor, dosyayı kontrol edin.')
        elif devices.get('enabled'):
            lines.append('Çoklu cihaz: ' + plain_text(devices.get('level')) +
                         (' / ' + plain_text(devices['phone_sync']) if devices.get('phone_sync') else ''))
            stash_count = devices.get('stash_count')
            if isinstance(stash_count, int) and not isinstance(stash_count, bool) and stash_count > 0:
                lines.append('Çoklu cihaz uyarısı: Git stash içinde bekleyen ' + str(stash_count) +
                             ' kayıt var; senkron veya sıkıştırma öncesi `git stash list` ile kontrol edin.')
            gitattrs = devices.get('gitattributes') if isinstance(devices.get('gitattributes'), dict) else {}
            if gitattrs.get('archive_union_conflict'):
                lines.append('Çoklu cihaz uyarısı: .gitattributes içinde `**/Arşiv/*.md merge=union` kuralı var; '
                             'arşiv kapanışlarını bozabileceği için `**/Arşiv/*.md -text` kullanın '
                             '(bkz. ' + DOCS_URL + 'MULTI-MACHINE.md).')
            if gitattrs and (not gitattrs.get('exists') or not gitattrs.get('receipts_no_text')
                             or not gitattrs.get('archive_no_text') or gitattrs.get('missing_union_rules')):
                if gitattrs.get('unavailable'):
                    lines.append('Çoklu cihaz uyarısı: .gitattributes okunamadı. Erişim iznini ve dosyanın '
                                 'en fazla 1 MiB boyutunda normal bir dosya olduğunu kontrol edin.')
                elif not gitattrs.get('exists'):
                    lines.append('Çoklu cihaz uyarısı: .gitattributes dosyası eksik; önerilen kuralları ekleyin '
                                 '(receipts/** -text, **/Arşiv/*.md -text ve Last-Session.md, Journal.md, '
                                 'Kararlar.md için merge=union; bkz. ' + DOCS_URL + 'MULTI-MACHINE.md).')
                else:
                    missing = []
                    if not gitattrs.get('receipts_no_text'):
                        missing.append('receipts/** -text')
                    if not gitattrs.get('archive_no_text'):
                        missing.append('**/Arşiv/*.md -text')
                    missing.extend(plain_text(rule) for rule in (gitattrs.get('missing_union_rules') or []))
                    lines.append('Çoklu cihaz uyarısı: .gitattributes içinde eksik kurallar var (' +
                                 ', '.join(missing) + '); önerilen kuralları ekleyin (bkz. ' + DOCS_URL + 'MULTI-MACHINE.md).')
        index_scope = result.get('index_exclusions') or {}
        lines += index_exclusion_lines(index_scope)
        hint = index_scope.get('vendored_hint') or {}
        if hint.get('notes'):
            more = len(hint.get('dirs') or []) - 3
            lines.append('İndeks kapsamı (bilgi): başka projelerin kod kopyası gibi görünen klasörlerde ' + str(hint['notes']) +
                         ' not indeksli (' + ', '.join(plain_text(entry['dir']) + ': ' + str(entry['notes'])
                                                       for entry in (hint.get('dirs') or [])[:3]) +
                         (' ve başka klasörler' if more > 0 or hint.get('truncated') else '') +
                         '). Sizin notunuz değilse indeks dışında tutun: ' + py_cmd +
                         ' beyin.py preferences ' + index_exclude_arguments(hint.get('names') or []))
        arch_hint = index_scope.get('archive_hint') or {}
        if arch_hint.get('notes'):
            more = len(arch_hint.get('dirs') or []) - 3
            exclude_args = index_exclude_arguments(arch_hint.get('names') or [])
            lines.append('Arşiv kapsamı (bilgi): arşiv klasörlerinde emekli edilmemiş (canlı sayılan) ' + str(arch_hint['notes']) +
                         ' not indeksli (' + ', '.join(plain_text(entry['dir']) + ': ' + str(entry['notes'])
                                                       for entry in (arch_hint.get('dirs') or [])[:3]) +
                         (' ve başka klasörler' if more > 0 or arch_hint.get('truncated') else '') +
                         '). Bağlamdan uzak tutmak için notlara "status: archived" yazın veya klasörü indeks dışında tutun: ' +
                         py_cmd + ' beyin.py preferences ' + exclude_args)
        lines += sensitive_review_lines(index_scope, py_cmd)
        lines += state_location_lines(result.get('state_location'))
        lines += receipt_line_endings_lines(result.get('receipt_line_endings'))
        backup = result.get('backup') or {}
        if backup.get('status') == 'remote_configured':
            lines.append('Yedek (bilgi): Git uzak adresi ayarlı; güncel ve geri yüklenebilir ikinci kopya doğrulanmadı. ' + DOCS_URL + 'BACKUP.md')
        elif backup:
            lines.append('Yedek (bilgi): Bu kasanın ikinci kopyası doğrulanamadı; başka yolla aldığınız yedek burada görünmez. Disk arızasına karşı ayrı bir kopya tutun. Nasıl yapılır: ' + DOCS_URL + 'BACKUP.md')

        paths = result.get('hook_paths') or {}
        for row in paths.get('missing') or []:
            part = 'hooks/' + _HOOK_FILE_CLIENTS.get(row['file'], '')
            lines.append("Beyin'in kanca (hook) kaydı silinmiş: " + plain_text(row['file']) + ' (' +
                         plain_text(', '.join(row['events'])) + '). Hafıza bu istemcide o olaylarda çalışmaz. Geri eklemek için: ' +
                         py_cmd + ' beyin.py hook-reconcile. Bilerek kaldırdıysanız kasadaki .beyin-parts.json dosyasında ' +
                         part + ' için "off", kendi kancanız Beyin\'i çağırıyorsa "replaced" yazın.')
        if paths.get('status') == 'stale' and (paths.get('stale') or not paths.get('missing')):
            lines.append('Kanca (hook) yolları başka bir kuruluma işaret ediyor (' + str(len(paths.get('stale', []))) + ' eski yol). ' +
                         'Güncellemek için: ' + py_cmd + ' beyin.py hook-reconcile' +
                         ('. Aynı kasa klasörünü iki işletim sistemi kullanıyorsa önce okuyun: '
                          'https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md'
                          if any(str(warning).startswith('pinned_state_not_absolute')
                                 for warning in (result.get('state_location') or {}).get('warnings') or []) else ''))
        lines += missing_registration_lines(result)
        tracked = result.get('tracked_machine_files') or {}
        bridges = result.get('global_bridge_paths') or {}
        if bridges.get('status') == 'stale':
            rows = [row for row in bridges.get('stale', [])
                    if row.get('harness') in ('claude', 'codex', 'antigravity', 'opencode')]
            moved = {row['harness'] for row in rows if row.get('reason') != 'python_missing'}
            gone = {row['harness'] for row in rows} - moved  # reinstalling a moved bridge renews its Python too
            if gone:
                lines.append('Genel köprünün komutundaki Python artık yok (bilgi): ' + ', '.join(sorted(gone)) +
                             '. Bu istemcilerde köprü hiçbir klasörde çalışmaz. Kapı ile kurduysanız ' + py_cmd +
                             ' beyin.py kapi kur, proje köküyle kurduysanız önceki seçimlerle ' + py_cmd +
                             ' beyin.py bridge --harness ... --install çalıştırın.')
            if moved or not gone:
                commands = ', '.join('bridge --harness ' + harness + ' ... --install' for harness in sorted(moved))
                lines.append('Genel köprü yolları eski kuruluma işaret ediyor (bilgi): ' + commands +
                             '. Yeni kasa içinden önceki --project-root, --event ve --context-chars seçimlerini koruyarak '
                             'yeniden kurun. Genel ayarlar değiştirilmedi.')
        pointer = result.get('antigravity_pointer') or {}
        owner = pointer.get('owner')
        if pointer.get('status') == 'legacy_paths':
            if owner == 'mine':
                remedy = ('Önceki --project-root, --event ve --context-chars seçimlerini koruyarak bridge --harness '
                          'antigravity ... --install komutunu yeniden çalıştırın; blok yerinde yenilenir, .bak yedeği alınır.')
            elif owner == 'absent':
                remedy = ('Köprüyü kullanmıyorsanız ' + py_cmd + ' beyin.py bridge --harness antigravity --uninstall '
                          'bloğu kaldırır; kullanıyorsanız köprüyü önceki seçimlerle --install ile yeniden kurun.')
            else:
                remedy = ('Antigravity köprüsü bu kasaya ait değil: köprüyü kuran kasadan önceki seçimlerle --install '
                          'komutunu yeniden çalıştırın ya da --uninstall ile kaldırın.')
            lines.append('Antigravity GEMINI.md dosyasında eski sürümden kalan köprü bloğu var (bilgi): bu blok vault '
                         'konumunu ve proje köklerini her Antigravity çalışma alanına gösterir. ' + remedy +
                         ' Genel ayarlar değiştirilmedi.')
        elif pointer.get('status') == 'manual_cleanup':
            lines.append('Antigravity GEMINI.md dosyası elle temizlenmeli (bilgi): eşi olmayan bir köprü işareti, blok '
                         'dışında eski bir "Vault konumu (veri):" satırı ya da düzenli dosya olmayan bir yol var; eski '
                         'proje yolları orada kalmış olabilir. Köprü bu dosyaya dokunmaz: ~/.gemini/config/GEMINI.md '
                         'içindeki eski köprü satırlarını ve aralarındaki yolları silin, köprüyü kullanıyorsanız sonra '
                         '--install komutunu yeniden çalıştırın. Genel ayarlar değiştirilmedi.')
        if tracked.get('status') == 'warning':
            lines.append('Git makineye özel kurulum dosyalarını izliyor (bilgi): ' +
                         ', '.join(plain_text(name) for name in tracked.get('tracked', [])) +
                         '. Her makinenin kendi yedeğini koruyarak bu rehberi inceleyin, otomatik değişiklik yapılmadı: ' +
                         DOCS_URL + 'MULTI-MACHINE.md')
        elif tracked.get('status') == 'skipped':
            skip_reasons = {
                'not_git_repository': 'Bu klasör bir Git deposu değil; ek bir işlem gerekmiyor.',
                'not_worktree': 'Bu klasör bir Git çalışma alanı değil; ek bir işlem gerekmiyor.',
                'git_unavailable': 'Bu bilgisayarda Git bulunamadı; ek bir işlem gerekmiyor.',
            }
            lines.append('Git kontrolü (bilgi): ' + skip_reasons.get(
                tracked.get('reason'), 'Bu klasörde Git kontrolü uygulanmadı; ek bir işlem gerekmiyor.'))
        elif tracked.get('status') == 'unavailable':
            unavail_reasons = {
                'sparse_checkout_or_index': 'Kısmi Git çalışma alanı olduğu için kurulum dosyaları denetlenemedi; sorun yaşıyorsanız Git ayarlarını kontrol edin.',
                'git_timeout': 'Git zamanında yanıt vermediği için kurulum dosyaları denetlenemedi; daha sonra tekrar deneyin.',
            }
            lines.append('Git kontrolü (bilgi): ' + unavail_reasons.get(
                tracked.get('reason'), 'Git bilgisi okunamadığı için kurulum dosyaları denetlenemedi; sorun yaşıyorsanız Git durumunu kontrol edin.'))
        scopes = result.get('project_scopes') or {}
        if scopes.get('status') == 'error' and scopes.get('error'):
            lines.append('Proje kapsamları (.beyin-projects.json) geçersiz: ' + plain_text(scopes['error']) +
                         '. Dosyayı düzeltin.')
        elif scopes.get('status') in ('error', 'warning'):
            # Entry-level problems: name each entry instead of a bare "hata" (#419).
            details = []
            if scopes.get('missing_folders'):
                details.append('kasada bulunamayan klasörler: ' + ', '.join(plain_text(f) for f in scopes['missing_folders']))
            if scopes.get('duplicate_folders'):
                details.append('birden fazla projeye atanan klasörler: ' + ', '.join(plain_text(f) for f in scopes['duplicate_folders']))
            if scopes.get('invalid_entries'):
                details.append('geçersiz girdiler: ' + ', '.join(plain_text(f) for f in scopes['invalid_entries']))
            if scopes.get('duplicate_folders') or scopes.get('invalid_entries'):
                details.append('bu girdiler atlanıyor, adlandırdıkları kasa klasörleri hiçbir projeye açılmıyor' +
                               (' ve shared_unscoped düzeltilene kadar kapalı' if scopes.get('shared_unscoped') else ''))
            lines.append('Proje kapsamları (.beyin-projects.json) dikkat gerektiriyor: ' + '; '.join(details) +
                         '. Düzenlemek veya temizlemek için: ' + py_cmd + ' beyin.py project-scope prune')
        if attention_count > 0:
            lines.append('Ajanınıza "beyin doktor" diyerek ayrıntıyı inceletebilirsiniz.')
        return '\n'.join(lines + update_lines(result.get('updates', {})))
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
            lines.append('Kurulumdaki haline dönecek: ' + ', '.join(plain_text(name) for name in result['restore_changed']) +
                         '. Sizin değiştirdiğiniz hali önce kayıt klasörüne kopyalanır.')
        if result.get('restored_deleted'):
            lines.append('Silinmiş, geri konacak: ' + ', '.join(plain_text(name) for name in result['restored_deleted']))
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
        restored = result.get('restored_changed')
        if isinstance(restored, dict):  # update --restore-changed
            if restored.get('files'):
                message += ('\nKurulumdaki haline döndü: ' + ', '.join(plain_text(name) for name in restored['files']) +
                            '. Sizin değiştirdiğiniz hali duruyor: ' + plain_text(restored.get('folder', '')))
            if restored.get('put_back'):
                message += '\nSilinmisti, geri kondu: ' + ', '.join(plain_text(name) for name in restored['put_back'])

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
        kapi = result.get('kapi') if isinstance(result.get('kapi'), dict) else {}
        if kapi.get('hooks') or kapi.get('skills'):
            message += '\nKapı da istemcilerden kaldırıldı.'
        if kapi.get('kept'):
            message += '\nKapıdan geride kalan dosyalar: ' + ', '.join(plain_text(name) for name in kapi['kept'])
        if result.get('notice'):  # the hooks that came back name a folder the vault has left
            message += '\n' + plain_text(result['notice'])
        if result.get('kept_user_text'):
            message += '\nKendi eklediğiniz satırlar bu dosyalarda kaldı: ' + ', '.join(
                plain_text(name) for name in result['kept_user_text'])
        if result.get('kept_conflicts'):
            message += ('\nYarım kalan işlemden sonra değişmiş olduğu için dokunulmayan dosyalar: ' +
                        ', '.join(plain_text(name) for name in result['kept_conflicts']) +
                        '. İşlem kaydı state klasöründe saklandı: ' + plain_text(str(result.get('abandoned_journal', ''))))
        if result.get('memory_left_in'):
            folder = plain_text(result['memory_left_in'])
            message += ('\nHafıza şu klasörde duruyor, ama kasa eski yerini gösteriyor: ' + folder +
                        '. Bağlamak için kurucuyu --state "' + folder + '" ile çalıştır.')
        message += search_index_left_line(result)
    elif status == 'recovered':
        message = ('Yarım kalan işlem kurtarıldı. Sürüm: ' + str(result.get('version', '?')) +
                   search_index_left_line(result))
    elif command == 'context':
        records = result.get('records', [])
        message = '\n\n'.join(plain_text(r.get('source', '')) + '\n' + terminal_text(r.get('text', ''))
                                for r in records) or 'Eşleşen not bulunamadı. Daha az sözcükle ya da notun başlığıyla yeniden arayın.'
        if result.get('hint'):
            message += '\n' + plain_text(result['hint'])
    elif command == 'project-scope':
        action = result.get('action', 'list')
        if action == 'list':
            if result.get('status') == 'absent':
                return 'Proje kapsamları (.beyin-projects.json) bulunamadı.'
            if result.get('error'):
                return 'Proje kapsamları (.beyin-projects.json) geçersiz: ' + plain_text(result['error'])
            lines = ['Proje kapsamları (.beyin-projects.json):']
            folders = result.get('folders', {})
            missing = set(result.get('missing_folders', []))
            for f, p in sorted(folders.items()):
                extra = ' (kasada bulunamadı)' if f in missing else ''
                lines.append('  ' + plain_text(f) + ' -> ' + plain_text(p) + extra)
            for f in result.get('missing_folders', []):
                if f not in folders:
                    lines.append('  ' + plain_text(f) + ' (kasada bulunamadı)')
            # Skipped entries (#419): named here, closed to every project until fixed.
            for entry in result.get('invalid_entries', []) + result.get('duplicate_folders', []):
                lines.append('  ' + plain_text(entry) + ' (atlandı)')
            shared = result.get('shared_unscoped')
            if shared and result.get('shared_unscoped_effective') is False:
                lines.append('  shared_unscoped: kapalı (atlanan girdiler düzeltilene kadar)')
            else:
                lines.append('  shared_unscoped: ' + ('açık' if shared else 'kapalı'))
            return '\n'.join(lines)
        elif action == 'add':
            # add is the only command that changes shared_unscoped (#607): show the saved value.
            return ('Klasör proje kapsamına eklendi: ' + plain_text(result.get('folder', '')) + ' -> ' +
                    plain_text(result.get('project', '')) +
                    '\n  shared_unscoped: ' + ('açık' if result.get('shared_unscoped') else 'kapalı'))
        elif action == 'remove':
            return 'Klasör proje kapsamından çıkarıldı: ' + plain_text(result.get('folder', ''))
        elif action == 'prune':
            pruned = result.get('pruned', [])
            if not pruned:
                return 'Temizlenecek eksik klasör bulunmadı; tüm klasörler kasada mevcut.'
            invalid = result.get('pruned_invalid', [])
            if not invalid:
                return 'Kasada bulunmayan ' + str(len(pruned)) + ' klasör kapsamdan çıkarıldı: ' + ', '.join(plain_text(f) for f in pruned)
            # An entry the scope reader skipped (#419) is named with the reason it was skipped.
            lines = [str(len(pruned)) + ' girdi kapsamdan çıkarıldı:']
            lines += ['  ' + plain_text(entry) + ' (geçersiz)' for entry in invalid]
            lines += ['  ' + plain_text(f) + ' (kasada bulunamadı)' for f in result.get('pruned_missing', [])]
            return '\n'.join(lines)
    elif command == 'bridge':
        status = result.get('status')
        harness = result.get('harness', 'bilinmiyor')
        if status == 'installed' and harness == 'openbot':
            lines = ['OpenBot çalışma alanı köprüsü kuruldu:']
            for path in result.get('backup_files') or []:
                lines.append('  Önceki AGENTS.md dosyasının tam yedeği: ' + plain_text(path))
            for path in result.get('agent_files') or []:
                lines.append('  Ajan talimatı: ' + plain_text(path))
            for path in result.get('skill_files') or []:
                lines.append('  Skill: ' + plain_text(path))
            if result.get('project_roots'):
                lines.append('  Kapsanan ajan alanları: ' + ', '.join(plain_text(r) for r in result['project_roots']))
            for warning in result.get('warnings') or []:
                lines.append('  Uyarı: ' + plain_text(warning))
            for cmd in result.get('recommended_commands') or []:
                lines.append('  Sağlayıcı köprüsü önerisi: ' + plain_text(cmd))
            return '\n'.join(lines)
        if status == 'installed':
            lines = ['Global köprü kuruldu (' + harness + '):']
            if result.get('hook_file'):
                lines.append('  Hook ayarı: ' + plain_text(result['hook_file']))
            if result.get('gemini_md'):
                lines.append('  Genel yönerge: ' + plain_text(result['gemini_md']))
            if result.get('gemini_md_manual_cleanup'):
                lines.append('  GEMINI.md elle temizlenmeli: ' + plain_text(result['gemini_md_manual_cleanup']) +
                             ' (eşi olmayan köprü işareti ya da eski vault satırı; dosyaya dokunulmadı)')
            if result.get('project_roots'):
                lines.append('  Kapsanan proje kökleri: ' + ', '.join(plain_text(r) for r in result['project_roots']))
            if result.get('replaced_owner'):
                lines.append('Başka bir kasaya ait köprü ezildi (' + plain_text(result['replaced_owner']) + '); .bak yedeği alındı.')
            else:
                lines.append('Mevcut kullanıcı ayarları korundu; .bak yedeği alındı.')
            return '\n'.join(lines)
        elif status == 'uninstalled':
            if harness == 'openbot':
                lines = ['OpenBot çalışma alanı köprüsü kaldırıldı:']
                for path in result.get('backup_files') or []:
                    lines.append('  Önceki AGENTS.md dosyasının tam yedeği: ' + plain_text(path))
                for path in result.get('agent_files') or []:
                    lines.append('  Temizlenen talimat: ' + plain_text(path))
                for path in result.get('skill_files') or []:
                    lines.append('  Kaldırılan skill: ' + plain_text(path))
                lines.append('  Kaldırılan öğe sayısı: ' + str(result.get('removed_count', 0)))
                lines.append('Kullanıcıya ait talimat ve skill dosyaları korundu.')
                return '\n'.join(lines)
            lines = ['Global köprü kaldırıldı (' + harness + '):']
            if result.get('hook_file'):
                lines.append('  Hook ayarı: ' + plain_text(result['hook_file']))
            lines.append('  Kaldırılan köprü girdisi sayısı: ' + str(result.get('removed_count', 0)))
            if result.get('gemini_md_manual_cleanup'):
                lines.append('  GEMINI.md elle temizlenmeli: ' + plain_text(result['gemini_md_manual_cleanup']) +
                             ' (eşi olmayan köprü işareti ya da eski vault satırı; dosyaya dokunulmadı)')
            lines.append('Kullanıcıya ait diğer ayarlar korundu.')
            return '\n'.join(lines)
    else:
        message = ('\n'.join(sync_lines(result)) if command in ('sync', 'recover-views') and status else
                   'İşlem sonucu: ' + str(status or 'tamamlandı'))
        if command in ('sync', 'recover-views'):
            if result.get('recovered_views'):
                recovered_lines = ['Çakışan receipt görünümleri arşivlendi ve yeniden üretildi:']
                for item in result['recovered_views']:
                    recovered_lines.append('  - ' + plain_text(item['source']) + ' -> ' + plain_text(item['archive']))
                message = '\n'.join([message] + recovered_lines)
            message = '\n'.join([message] + index_exclusion_lines(result.get('index_exclusions'), pruned=True) +
                                (sync_copy_lines(result) if command == 'sync' else []) +
                                (privacy_frontmatter_lines(result) if command == 'sync' else []) +
                                (remote_only_line(result['remote_only_notes'].get('count'), result['remote_only_notes'].get('sources') or ())
                                 if command == 'sync' and isinstance(result.get('remote_only_notes'), dict) else []) +
                                supersedes_lines(result.get('supersedes_issues'), result.get('supersedes_issue_count')) +
                                homepage_lines(result.get('workspace_homepages'), python_command()) +
                                (passage_cache_lines(result['passages']) if command == 'sync' and
                                 isinstance(result.get('passages'), dict) else []))
    if command == 'skill-sync' and status == 'off' and result.get('note'):
        message += '\n' + plain_text(result['note'])
    if isinstance(result.get('evidence'), dict):
        # Receipt evidence (#967): the status word, so a terminal does not hide a partial or claim-only receipt.
        evidence_status = result['evidence'].get('status', 'unknown')
        label = 'Kayıt kanıtı: ' if evidence_status == 'verified' else 'Uyarı: Kayıt kanıtı: '
        message += '\n' + label + plain_text(str(evidence_status))
    if command == 'receipt' and (result.get('learning') or {}).get('hint'):
        message += '\n' + plain_text(result['learning']['hint'])
    if result.get('trust_review_required'):
        message += '\n' + trust_review_line(result.get('trust_review_files'))
    if result.get('view_conflicts'):
        message += '\nReceipt görünümleri korundu: ' + ', '.join(plain_text(c['source']) for c in result['view_conflicts']) + '. Kurtarma: beyin.py sync --recover-views'
    return message


# Hook definition file -> the step its client needs before the new hooks run (SETUP-V3.md step 5).
TRUST_REVIEW = {
    '.codex/hooks.json': 'Codex: /hooks güven incelemesi',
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

    Files are replaced one at a time, so until recover finishes, a module of one release can import
    a name the other release's module lacks. The CLI adds this itself; here it covers the modules
    this entry imports and an older CLI. The state is the absolute one the installer pins."""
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
        # A deleted .claude folder, or a vault copied without its hidden files. Only a Beyin module that the
        # error names and the folder lacks: a missing note or package of the user's is no reason to install.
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
    # Control characters (DEL, C1), bidi and other format controls, line separators and lone
    # surrogates stay escaped.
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
    """The parsed .beyin-runtime.json, read like every Beyin reader of it reads it.

    Only a regular file of at most RUNTIME_PIN_BYTES is read, and a pipe or device never blocks
    the reader. A UTF-8 BOM (Notepad, PowerShell 5) is accepted, as the installer accepts it.
    Raises OSError or ValueError (a JSONDecodeError for nesting past the decoder limit too).
    """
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
    """Put the vault's scripts folder first on sys.path, serving only Beyin's own modules.

    A stray json.py or msvcrt.py there must not replace the standard library, and this vault's
    runtime must win over a Beyin copy elsewhere on the path (a checkout on PYTHONPATH, another
    vault). The import guard is read from the folder by path, so a copy elsewhere on sys.path
    cannot stand in for it. Without the guard (an interrupted update, a rollback) the folder goes
    after the standard library instead."""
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
    """Take compiled Beyin modules from the folder the hooks keep them in, under the hooks' rules
    (beyin_v3_import_guard.cache_in). Without it every command compiles some 2 MB of source again."""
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
    """Scan leading global options before the subcommand (#955).

    Returns (command_or_none, can_default_doctor). can_default_doctor is True only
    when no subcommand was given and argv had no help, terminator, unknown, or
    dangling option that argparse should handle unchanged.
    """
    i = 0
    can_default = True
    while i < len(argv):
        arg = argv[i]
        if arg == '--':
            if i + 1 < len(argv):
                return argv[i + 1], False
            return None, False
        if arg in _GLOBAL_VALUE_FLAGS:
            if i + 1 >= len(argv):
                return None, False
            nxt = argv[i + 1]
            if nxt in ('-h', '--help', '--') or nxt.startswith('--'):
                return None, False
            i += 2
            continue
        if any(arg.startswith(flag + '=') for flag in _GLOBAL_VALUE_FLAGS):
            i += 1
            continue
        if arg.startswith('-') and arg != '-':
            if arg not in ('--json', '--human'):
                can_default = False
            i += 1
            continue
        return arg, False
    return None, can_default


def _leading_values(argv):
    """The --vault/--state values typed before the subcommand, and argv from the subcommand on (#1769).

    Read as the installed CLI's argparse reads them: a unique prefix (--v, --st) names the flag, the
    last value wins, and a separate value does not start with a dash."""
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
    """Stop before an entry command with leading flags writes to a state that serves another vault (#1769).

    A pending update names its vault, and so does the last one; the engine is loaded only when neither
    names this vault, because an interrupted or broken update can leave it unusable and recover and
    rollback must still run. An empty or new folder is free."""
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
    """True for a command the installed CLI has. Its own parser is built only for a name not listed here."""
    if name in _CLI_COMMANDS:
        return True
    import argparse
    try:
        return any(name in action.choices for action in cli.parser()._actions if isinstance(action, argparse._SubParsersAction))
    except (AttributeError, TypeError):  # an older CLI file: let it answer
        return True


# `--help`: what a person uses from day to day. `--help --tum` lists every command.
_EVERYDAY = (
    ('context', 'ara "aradığım konu"', 'Notlarda ara'),
    ('recap', 'bugün', 'Bugün ne yapıldığını özetle'),
    ('hafta', 'hafta', 'Son yedi günü özetle'),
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
# Second names of the same commands, also accepted without Turkish letters and with capitals.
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
# The installed CLI's commands (kept equal to its parser by a test). A name outside this list is asked
# of the real parser before it is called unknown: after an interrupted update the two can differ.
_CLI_COMMANDS = frozenset((
    'audit', 'bridge', 'chat-trace', 'checkpoint', 'companion-compact', 'context', 'devices', 'doctor', 'feedback', 'goal', 'hafta',
    'history', 'homepage-create', 'hook', 'hook-reconcile', 'ingest', 'ingest-server', 'init', 'jev', 'jev-answer', 'jev-audit',
    'jev-memory', 'jev-review', 'journey', 'learn', 'lint', 'moc', 'mutation-queue', 'note-create', 'note-edit', 'note-read',
    'observation', 'parts', 'preferences', 'project-scope', 'recap', 'receipt', 'receipt-forget', 'receipt-forget-preview',
    'recover-views', 'rehber', 'scheduled-check', 'selftest', 'session-undo', 'session-writes', 'skill-import', 'skill-sync',
    'state-compact', 'sync', 'task-create', 'task-update', 'triage', 'workspace'))
# Words people try first, for the suggestion only.
_MEANT = {**_TURKISH_NAMES, 'arama': 'context', 'search': 'context', 'bul': 'context', 'senkron': 'sync', 'onar': 'doctor',
          'status': 'doctor', 'upgrade': 'update', 'ozet': 'recap', 'haftalik': 'hafta', 'ayar': 'preferences',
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
            '. Beyin kaldırıldıktan sonra, yeniden kurmayacaksanız bu klasörü kendiniz silin.')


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
    """Say what this rollback does; in a terminal, ask. False when the user stops it."""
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
    """argv with a Turkish command name replaced by the command it stands for."""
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
    # Only the stamp the installer and updater write and accept. A damaged one (BOM, extra
    # lines, control characters) is unknown, not echoed to a terminal or a legacy code page.
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):
        print(json.dumps({'error': 'VersionUnknown', 'message': 'Beyin sürümü bilinmiyor: .beyin-version okunamadı veya geçersiz.'})
              if as_json else 'Beyin sürümü bilinmiyor: .beyin-version okunamadı veya geçersiz.', file=sys.stderr)
        return 1
    print(json.dumps({'version': version}) if as_json else 'Beyin ' + version)
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (['launcher'], ['user-launch']):
        vault = Path(__file__).resolve().parent
        module_path = vault / '.claude/scripts/beyin_v3_user_launcher.py'
        try:
            _guard_scripts_folder(module_path.parent)  # its messages come from the module beside it
        except (OSError, ValueError):
            pass
        spec = importlib.util.spec_from_file_location('beyin_user_launcher', module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.entry(vault, argv if argv[0] == 'launcher' else argv[1:])
    force_json = '--json' in argv or '--print-config' in argv
    human = ('--human' in argv or sys.stdout.isatty()) and not force_json
    argv = [arg for arg in argv if arg not in ('--human', '--json')]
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
    # Kapı and web print text of their own without --human; agents read it through a pipe.
    if human or guide or helping or removing or command in ('bagla', 'ayir', 'durum', 'kapi', 'web'):
        # A piped or redirected Windows console uses a legacy code page (cp1252 has no s-cedilla);
        # write redirected human output as UTF-8 so stored text and paths survive intact.
        # Keep the interactive terminal's encoding and replacement behavior.
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, 'reconfigure'):
                try:
                    if stream.isatty():
                        stream.reconfigure(errors='replace')
                    else:
                        stream.reconfigure(encoding='utf-8', errors='replace')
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
    vault = Path(__file__).resolve().parent
    stamp = vault / '.beyin-version'
    installed_version = cli = state = None
    try:
        if guide:  # The beyin skill's steps: text beside the runtime, so no state, index or CLI is needed.
            _guard_scripts_folder(vault / '.claude/scripts')
            import beyin_v3_rehber
            return beyin_v3_rehber.main(argv[argv.index(command) + 1:], vault, force_json, print_error)
        try:  # shown only; a stamp that does not decode is unknown, as in --version
            installed_version = stamp.read_text(encoding='utf-8').strip() if stamp.is_file() else None
        except (OSError, UnicodeError):
            installed_version = None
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
        if '--state' in given:
            state = Path(given['--state'])  # chosen for this run: the pin is not used, so nothing to warn about
        elif pinned_here:
            cli = load_cli(directory)
            state = cli.resolve_state(vault, Path(raw_state))
            try:
                pinned_state = Path(raw_state).expanduser().resolve()
            except (OSError, ValueError, RuntimeError):
                pinned_state = None
            if state != pinned_state and command in ('receipt-forget-preview', 'receipt-forget'):
                print("Receipt preview uses this machine's default state directory.", file=sys.stderr)
            elif state != pinned_state:
                print('Uyarı: yabancı varsayılan state yolu bu makinenin yerel state klasörüne çözümlendi: ' +
                      plain_text(state) + '. Kalıcı düzeltme: bu makinede install_v3.py ile kur.', file=sys.stderr)
        else:
            # The installer always pins a resolved absolute path. A pin that is not absolute
            # here came from another OS through a synced vault (a Windows C:\ path on POSIX,
            # a /home path on Windows, #249) or was edited by hand. Read as a relative path it
            # would put the state under the working directory, so this machine's default
            # state is used instead; doctor reports the pin it could not use, and every command says
            # so on stderr (#205): stdout stays the command's own result, JSON included.
            cli = load_cli(directory)
            state = cli.default_state(vault)
            if command in ('receipt-forget-preview', 'receipt-forget'):
                print("Receipt preview uses this machine's default state directory.", file=sys.stderr)
            else:
                print('Uyarı: .beyin-runtime.json içindeki state yolu (' + plain_text(raw_state) + ') bu makinede '
                      'mutlak bir yol değil; vault başka bir işletim sisteminden eşitlenmiş olabilir. Bu makinenin '
                      'varsayılan state klasörü kullanılıyor: ' + plain_text(state) + '. Kalıcı düzeltme: bu makinede '
                      'install_v3.py ile kur; hook komutları da böylece bu makineye bağlanır. Aynı kasa klasörünü '
                      'iki işletim sistemi kullanıyorsa kurma, komutlara --state ver: ' + DOCS_URL + 'MULTI-MACHINE.md', file=sys.stderr)
        if leading in _ENTRY_COMMANDS:
            argv = rest
            if '--state' in given:
                # These commands never reach cli.main, which refuses this too. Checked without its helper:
                # recover must also run beside the CLI file of an interrupted update.
                import os
                import re
                if os.name != 'nt' and re.match(r'(?:[A-Za-z]:|\\|%\w+%(?:$|[\\/]))', given['--state']):
                    raise ValueError('--state cannot be a Windows drive or network path on POSIX. Pass a local --state path.')
                cli = load_cli(directory)
                state = state.expanduser().resolve()
                if cli.state_inside_vault(state, vault):
                    raise ValueError('--state must be outside the vault')
                own = cli.resolve_state(vault, Path(raw_state)) if pinned_here else cli.default_state(vault)
                if (command == 'bagla' or rest[:2] == ['kapi', 'kur']) and state != own.resolve():
                    # The bridge messages and the skill Kapi writes name beyin.py without a state.
                    raise UsageError('Kapının yazdığı komutlar --state taşımaz; ' + ' '.join(rest[:2 if command == 'kapi' else 1]) +
                                     ' yalnız bu makinede beyin.py komutunun kendi seçtiği klasörle çalışır: ' + str(own))
            _refuse_other_vaults_state(cli, vault, state)
        if removing:
            text = '\n'.join(removal_lines(vault, state))
            print(json.dumps({'status': 'manual', 'message': text}, indent=2)) if force_json else print_human(text)
            return 0
        if argv and argv[0] == 'yakala':
            # Optional capture tool: its own small CLI, no index or sync engine.
            import beyin_v3_yakala as yakala
            return yakala.main((['--json'] if force_json else []) + argv[1:], vault=vault, state=state)
        if argv and argv[0] in ('bagla', 'ayir', 'durum', 'kapi'):
            # Kapı: link a project folder from inside it; its own small CLI, no index or sync engine.
            import beyin_v3_kapi as kapi
            return kapi.main(argv, vault=vault, state=state, as_json=force_json)
        if argv and argv[0] == 'web':
            # Optional local web view; only this explicit command ever starts it.
            import beyin_v3_web as web
            return web.main((['--json'] if force_json else []) + argv[1:], vault=vault, state=state, cli=cli)
        if argv and argv[0] in ('update', 'rollback', 'recover'):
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
            # Passed only when typed: an updater from before these options is called as before.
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
        if not human:
            return cli.main(cli_args)
        if hasattr(cli, 'main') and 'return_result' in getattr(getattr(cli, 'main'), '__code__', {}).co_varnames:
            result, code = cli.main(cli_args, return_result=True)
            try:
                message = human_result(result, command, installed_version)
            except (ValueError, TypeError, AttributeError):
                # A result human_result cannot shape (history returns a list) prints as the JSON
                # the captured path below shows, not as a failed command.
                message = ('İşlem tamamlanamadı; ayrıntı için aynı komutu --json ile çalıştır.' if code
                           else json.dumps(result, ensure_ascii=True, indent=2))
        else:
            from contextlib import redirect_stdout, redirect_stderr
            import io
            output, error = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                code = cli.main(cli_args)
            value = output.getvalue() if not code else error.getvalue()
            try:
                result = json.loads(value)
                message = human_result(result, command, installed_version)
            except (ValueError, TypeError, AttributeError):
                message = 'İşlem tamamlanamadı; ayrıntı için aynı komutu --json ile çalıştır.' if code else value.strip()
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
