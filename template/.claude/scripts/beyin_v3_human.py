"""What a person reads after a command: the text of every result except update, rollback and recover.

beyin.py loads this only to print for a person; for an agent it prints JSON. The few helpers both files use are defined
there, and connect() takes them over."""
import json
import sys
import unicodedata


_KEY_IN_JEV_SETTING = 'jev.json içindeki adreste ya da model adında bir anahtar var. Silip yalnız ortam değişkeninde tutun.'
JEV_MODES = {'off': 'kapalı', 'shadow': 'gölge', 'on': 'açık'}


def jev_mode(mode, provider):
    """Laya is shadow-only: a saved or hand-edited `on` still runs as shadow."""
    if provider == 'laya' and mode in ('shadow', 'on'):
        return 'gölge (yalnız)'
    return JEV_MODES.get(mode, 'bilinmiyor')


def _on(value):
    return 'açık' if value else 'kapalı'


def _clipped(value, limit):
    text = plain_text(value)
    return text[:limit - 3] + '...' if len(text) > limit else text


def _positive(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def calibration_line(result, provider):
    """Which answers of this provider may change results: only a measured model's (jev status)."""
    block, calibration = result.get(provider) or {}, result.get('calibration')
    model = ascii_text(block.get('model'))
    measured = (ascii_text(block.get('measured_model')) if provider == 'openrouter' else
                ', '.join(ascii_text(m) for m in block.get('measured_models') or []) or ('?' if provider == 'google' else 'yok'))
    if provider == 'openrouter' and calibration == 'measured':
        return 'OpenRouter: puanlar yalnız ölçülen model (' + measured + ') cevap verdiğinde sonucu değiştirir.'
    if provider == 'openrouter' and calibration == 'checked_per_answer':
        return ('OpenRouter modeli ' + model + ' başka bir sürüme geçebilir: puanlar yalnız cevabı ' + measured +
                ' verdiğinde uygulanır; başka modelin cevabı gölge moddaki gibi yalnız kaydedilir.')
    if provider == 'google' and calibration == 'measured':
        return ('Google (Gemini Decisions): eşikler ' + model + ' üzerinde ölçüldü. Cevap modeli bildirmez; '
                'önce kendi notlarında gölge modla bak.')
    if provider == 'openai' and calibration == 'checked_per_answer':
        return 'OpenAI (Decisions): puanlar yalnız ölçülen modelin (' + measured + ') cevaplarında sonucu değiştirir.'
    name = {'openrouter': 'OpenRouter', 'google': 'Google', 'openai': 'OpenAI'}[provider]
    return (name + ' modeli ' + model + ' ölçülmedi: puanları ' + ('jev on iken de ' if provider == 'openai' else '') +
            'gölge moddaki gibi yalnız kaydedilir, sonuçları değiştirmez. Ölçülen model' +
            (': ' if provider == 'openrouter' else 'ler: ') + measured + '.')


def jev_lines(result):
    """Shared by the jev command and the doctor summary; reads only reported fields."""
    lines = []
    provider, used = result.get('provider'), result.get('mode', 'off') != 'off'
    laya = provider == 'laya'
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
        if used:
            lines.append('Laya yerel sunucusu: ' + ascii_text(result.get('laya', {}).get('base_url')) +
                         '; LAYA_HOST=127.0.0.1 ile başlat. Puanlar ölçüm için kaydedilir, sonuçları değiştirmez.')
    elif used and not result.get('key_present'):
        lines.append(ascii_text(result.get('key_variable') or 'TYPESAFE_API_KEY') + ' yok: çağrılar yerel sonuca düşer.')
    if (result.get('vercel') or {}).get('missing'):
        lines.append('Vercel için eksik ya da kullanılamaz: ' + ascii_text(', '.join(result['vercel']['missing'])) +
                     '. VERCEL_API_KEY ve VERCEL_BASE_URL birlikte verilmeden istek gönderilmez.')
    if used and provider in ('openrouter', 'google', 'openai'):
        lines.append(calibration_line(result, provider))
    elif used and not laya and result.get('calibration_notice'):
        lines.append('Model ölçülmedi: puanlar jev on iken de yalnız kaydedilir, sonuçları değiştirmez.')
    policy = result.get('remote_policy') or {}
    if policy.get('status') == 'error':
        lines.append('Uzak paylaşım kuralı (.beyin-remote.json) geçersiz: ' + plain_text(policy.get('error')) +
                     '. Düzeltilene kadar Jev isteği yapılmaz.')
    elif policy.get('status') == 'ok':
        missing = len(policy.get('missing_folders') or []) + len(policy.get('missing_files') or [])  # mistyped entries
        lines.append('Yalnız yerelde kalan (.beyin-remote.json): ' + str(len(policy.get('local_only_folders', []))) +
                     ' klasör, ' + str(len(policy.get('local_only_files', []))) + ' dosya' +
                     ('; bulunamayan: ' + str(missing) if missing else '') + '.')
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


def state_location_lines(location, *, include_foreign_pin=True):
    """Doctor lines for the state_location warnings (#113); information only, never a status.

    include_foreign_pin=False is the attention count: a pin written on another machine counts only while this
    machine has no installation of its own (a lost state)."""
    if not isinstance(location, dict):
        return []
    codes = {str(warning).split(':', 1)[0] for warning in location.get('warnings') or []}
    foreign = codes & {'pinned_state_not_absolute', 'foreign_default_state'}
    if foreign and location.get('installed_at_effective_state') is False:
        codes.add('not_installed')
    if 'foreign_default_state' in codes:
        # Both only restate that this machine does not use that pin; it was not moved.
        codes.difference_update(('pinned_state_empty', 'effective_state_differs'))
    if foreign and not include_foreign_pin and 'not_installed' not in codes:
        codes.difference_update(foreign, ('pinned_in_package_container',))
    texts = (
        ('note_folder_refused', 'bu istemci kasadaki .beyin-note-write klasörünü açamıyor; not yazma komutları burada'
         ' çalışmaz. Klasör yalnız sizin hesabınıza açık oluşturulur, sandbox içindeki istemci bu erişimi'
         ' almayabilir. İzinleri genişletmeyin; komutu sandbox dışında ya da normal bir terminalde çalıştırın.'),
        ('journal_folder_refused', 'bu istemci state içindeki markdown-journal klasörünü açamıyor. note-create,'
         ' task-create, task-update, receipt, observation approve ve checkpoint içindeki makbuz burada yazılamaz;'
         ' sync çalışır ama yarım kalmış bir yazmayı tamamlayamaz. İzinleri genişletmeyin; komutu sandbox dışında ya da normal bir terminalde çalıştırın.'),
        ('state_split', 'bu kasa için paket yönlendirmesinin iki tarafında da kurulu bir state klasörü var (' +
         _names(location.get('sibling_state_roots') or []) +
         '). Oturumun hangi yarıyı okuduğu paket içinde çalışıp çalışmamasına bağlı;'
         ' güncel olanı seçip taşıyın: ' + DOCS_URL + 'UPDATE.md'),
        ('pinned_in_package_container', 'sabitlenmiş state klasörü MSIX paket kapsayıcısının (Packages\\...\\LocalCache) içinde;'
         ' paket sıfırlanır ya da başka kimlikle kurulursa bu yol kaybolur. Taşıma: ' + DOCS_URL + 'UPDATE.md'),
        ('pin_resolves_elsewhere', 'sabitlenmiş yol bu süreçte başka bir dizine çözümleniyor (' +
         plain_text(location.get('pinned_resolves_here_to')) +
         '). doctor komutunu paket içinden ve dışından çalıştırıp karşılaştırın.'),
        ('pinned_state_not_absolute', '.beyin-runtime.json içindeki state yolu bu makinede mutlak bir yol değil; başka bir'
         ' işletim sisteminden eşitlenmiş olabilir. beyin.py bu makinenin varsayılan state klasörünü'
         ' kullanıyor. Kurulum dosyaları makineye özeldir, eşitlemeyin: ' + DOCS_URL + 'MULTI-MACHINE.md'),
        ('foreign_default_state', '.beyin-runtime.json içindeki state yolu başka bir kullanıcının ya da bilgisayarın varsayılan'
         ' klasörü; kasa oradan eşitlenmiş ya da taşınmış olabilir. beyin.py bu makinenin varsayılan state klasörünü'
         ' kullanıyor. Kurulum dosyaları makineye özeldir, eşitlemeyin: ' + DOCS_URL + 'MULTI-MACHINE.md'),
        ('not_installed', 'bu makinenin state klasöründe kurulum kaydı yok. Kasayı buraya taşıdıysanız ya da state klasörü'
         ' silindiyse kurulumu bu makinede yenileyin; aynı klasörü iki işletim sistemi açıyorsa kurmayın: ' +
         DOCS_URL + 'MULTI-MACHINE.md'),
        ('pinned_state_empty', 'sabitlenmiş state klasöründe kurulum bulunamadı. Klasör taşındıysa kurucuyu yeni'
         ' --state ile yeniden çalıştırın.'),
        ('effective_state_differs', 'bu çalışma sabitlenmiş konum yerine başka bir state klasörünü okuyor.'))
    # docs/v3/UPDATE.md step 7 tells users to look for this prefix
    return ['State konumu (bilgi): ' + text for code, text in texts if code in codes]


def receipt_line_endings_lines(report):
    """Doctor line for the receipt line-ending warning (#205); information only, never a status."""
    if isinstance(report, dict) and report.get('status') == 'warning':
        return ['Oturum kaydı satır sonu (bilgi): core.autocrlf=true ve receipts/ sabitlenmemiş; başka makineden gelen'
                ' oturum kayıtları CRLF ile çıkıp çakışma hatasına yol açabilir.'
                ' .gitattributes dosyasına "receipts/** -text" ekleyin: ' + DOCS_URL + 'MULTI-MACHINE.md']
    return []


def _stored_sync_count(result, key):
    # sync_privacy is the newer of the hook's sync and the last `sync` a person ran
    newest = result.get('sync_privacy')
    return _positive((newest if isinstance(newest, dict) else _part(_part(result, 'hook-health.json'), 'sync')).get(key))


def privacy_open_count(result):
    """How many notes the last stored sync left open although a property reads like a wish to hide them."""
    return _stored_sync_count(result, 'privacy_open_count')


def privacy_spelling_count(result):
    """How many notes the last stored sync read through a non-standard privacy spelling (#963); never the paths."""
    return max(_stored_sync_count(result, 'privacy_frontmatter_count') - privacy_open_count(result), 0)


def sync_copy_lines(result):
    """Numbered file-sync copies (#205), which are in the index. A stamped one is not: sync_lines names it."""
    lines = []
    for candidate in result.get('sync_copy_candidates') or []:
        same = candidate.get('same_content')
        lines.append('Olası senkron kopyası: ' + plain_text(candidate.get('source')) + ' / ' + plain_text(candidate.get('original')) +
                     {True: ' (içerik aynı)', False: ' (içerik farklı)'}.get(same, '') +
                     '. İkisi de indekste; gerçek bir notsa adını değiştir, kopyaysa ' +
                     ('birini sil.' if same is True else
                      'iki sürümü asıl notta birleştir, sonra kopyayı kasanın dışına taşı.'))
    extra = (result.get('sync_copy_candidate_count') or 0) - len(result.get('sync_copy_candidates') or [])
    if extra > 0:
        lines.append('+' + str(extra) + ' olası kopya daha; ayrıntı için --json.')
    return lines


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
    if not _positive(count):
        return []
    named = ', '.join(plain_text(source) for source in sources) + (' ve ' + str(count - len(sources)) + ' not daha'
                                                                   if count > len(sources) else '') if sources else ''
    return ['Uzak gönderim (bilgi): ' + str(count) + ' notta remote_allowed: false ya da sensitivity: sensitive gibi bir işaret '
            'var ama visibility: private yok' + (' (' + named + ')' if named else '') + '. ' + REMOTE_ONLY_TEXT]


def privacy_summary_lines(result):
    """Doctor's one line about what stays out: how many notes are private, which folders are never searched."""
    privacy, boundary = _part(result, 'privacy'), _part(result, 'boundary')
    folders = privacy.get('unsearched_folders') or boundary.get('sensitive_excluded') or []
    deeper = privacy.get('unsearched_subfolder_count') or 0  # counted, never named: the path can be the secret
    private = privacy.get('private_notes')
    parts = [str(private) + ' not'] if private or (folders or deeper) and private == 0 else []
    if folders or deeper:
        names = [plain_text(name) for name in folders[:5]] + ([str(len(folders) - 5) + ' klasör daha'] if len(folders) > 5 else [])
        parts.append('aranmayan klasörler: ' + ' ve '.join(filter(None, (
            ', '.join(names), str(deeper) + ' alt klasör' if deeper else ''))))
    return ['Özel: ' + ', '.join(parts) + ' (bilgi).' + (
        ' Bu klasörlerin adı yerleşik gizlilik süzgecine takılıyor; içlerindeki notlar aranmaz ve hatırlanmaz. Not başka bir '
        'klasöre taşınırsa ya da klasörün adı değişirse aranır.' if folders or deeper else '')] if parts else []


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

    reasons = {'ambiguous supersedes reference': 'birden fazla notla eşleşiyor',
               'unresolved supersedes reference': 'hedef bulunamadı',
               'supersedes reference points to the note itself': 'notun kendisine işaret ediyor',
               'supersedes reference is part of a cycle': 'döngünün parçası'}
    lines = ['Supersedes uyarısı: ' + str(count) + ' referans şu anda hiçbir notu emekli etmiyor; '
             'daha önce emekli edilen notlar yeniden bağlama girebilir.']
    for issue in issues[:3]:
        reason = issue.get('reason')
        lines.append('  - ' + _clipped(issue.get('source'), 160) + ' -> ' + _clipped(issue.get('value'), 160) +
                     ' (' + _clipped(reasons.get(reason, reason), 160) + ')')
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
    lines, skipped = [], ' (bu taramada ' + str(report.get('pruned', 0)) + ' klasör atlandı)' if pruned else ''
    for key, title in (('excluded_dirs', 'İndeks dışı klasör adları (sizin listeniz, her derinlikte): '),
                       ('root_excluded_dirs', 'İndeks dışı kök klasör adları (yalnız vault kökünde): ')):
        if report.get(key):
            lines.append(title + _names(report[key]) + skipped + '.')
            skipped = ''  # one count for both lists
    error, root_error, root_kept = report.get('error'), report.get('root_error'), report.get('root_kept') or []
    if error == f'index-root.json: {root_error}':
        error = None
    for file, problem, folders, kept in (
            ('index.json', error, 'klasörler', [*(report.get('kept') or []), *(() if root_error else root_kept)]),
            ('index-root.json', root_error, 'kök klasörler', root_kept)):
        if problem:
            kept = _names(name for name in kept if isinstance(name, str))
            lines.append(file + ' geçersiz (' + plain_text(problem) + '); listede okunabilen adlar' +
                         (' ve son taramanın dışarıda tuttuğu ' + folders + ' (' + kept + ')' if kept else '') +
                         ' indeks dışında kalmaya devam ediyor. Dosyayı düzeltin ya da silin.')
    return lines


def index_exclude_arguments(names, windows=None):
    """`--index-exclude-dir=NAME` arguments that pass every name exactly as it is when pasted.

    Shlex quoting for POSIX shells, single quotes with every kind of single quote doubled for PowerShell.
    "=" keeps a leading dash from being an option. A name index.json cannot hold is left out."""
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
    items = [plain_text(name.removeprefix('BEYIN_V3_'))[:64] + '=' + _clipped(value, 64)
             for name, value in overrides.items() if isinstance(name, str) and name]
    return ['Ortam ayarları (bilgi): ' + ', '.join(items) +
            '; bunlar bu komutun ortamı, kanca ortamı farklı olabilir.'] if items else []


def megabytes(value):
    return '%.1f' % ((value or 0) / 1048576)


def rewrite_note(entry):
    """#168: the rewrite instruction, said only once the full text is safe in the archive."""
    if entry.get('backup') in ('written', 'exists'):
        return ' (tam metin arşive yedeklendi: ' + str(entry.get('archive')) + '); dosyayı sınır içinde yeniden yaz.'
    if entry.get('backup') == 'planned':
        return '; önce --dry-run olmadan çalıştır, tam metin arşive yedeklenir; sonra dosyayı sınır içinde yeniden yaz.'
    return '; dosyayı sınır içinde yeniden yaz.'


def clipped_rules_lines(entry, budget, source=''):
    """Doctor lines for a Kurallar.md the opening cuts: the main one, or a project's when source names it."""
    where, omitted = f' ({source})' if source else '', entry.get('omitted_rules')
    lines = [(f'Proje Kurallar.md açılışta kırpılıyor: {source} ' if source else 'Kurallar.md açılışta kırpılıyor: kural metni ') +
             f'{entry["chars"]} karakter; Claude Code {"proje açılışı" if source else "açılışı"} bu ayarlarla ({budget} karakter) '
             f'en fazla {entry["share"]} karakterini tam gösterir' +
             (' (gerekçeler de çıkarıldı)' if entry.get('reasons_omitted') else '') +
             ('. Eski tam metni proje klasöründeki ' if source else
              '. Oturuma özel bildirimler gerçek açılışta bu payı azaltabilir. Eski tam metni aynı klasördeki ') +
             'Kurallar-Detay.md notuna aynen kopyalayın. '
             'Kısa kuralda koşulu, istisnayı ve ayrıntıya bağlantıyı koruyun.']
    if omitted:
        lines.append(f'Gösterilmeyen {"proje " if source else ""}kural sıraları{where} {omitted["first"]}-{omitted["last"]} '
                     f'({omitted["count"]}/{omitted["total"]}).')
        if not entry.get('pinned_omitted'):
            lines.append(('Bu projede açılışta' if source else 'Açılışta') +
                         ' gerekli birkaç maddeyi <!-- beyin:pin --> ile işaretleyebilirsiniz.')
    if entry.get('pinned_omitted'):
        lines.append(f'Sabitlenmiş (beyin:pin) {entry["pinned_omitted"]} kural açılış payına sığmıyor{where} (bilgi): sabitlenenler '
                     'kural payının en fazla yarısını kullanır. İşareti en önemli birkaç maddeye indirin.')
    return lines


def companion_opening_lines(opening):
    """Doctor lines for the companion opening report (#916, #932): a starved identity file is a warning the
    summary counts, a clipped Journal.md is information."""
    opening = opening if isinstance(opening, dict) else {}
    files, name = _part(opening, 'files'), opening.get('identity') or 'Core.md'
    identity, threads, journal = (_part(files, file) for file in (name, 'Threads.md', 'Journal.md'))
    lines, name = [], plain_text(name)
    if opening.get('status') == 'warn':
        if identity.get('omitted'):
            # The protected core exhausted the budget before the identity was considered.
            lines.append(f'{name} açılışa sığmıyor (uyarı): {identity.get("chars", "?")} karakter; '
                         f'Claude Code açılışı ({opening.get("budget")} karakter) yalnız okuma işareti gösteriyor. '
                         'Açılış payını önce Kurallar.md, Last-Session.md ve Threads.md alıyor; bunları kısaltın '
                         'ya da açılış bütçesini (--companion-context-chars) gözden geçirin.')
        else:
            lines.append(f'{name} açılışta çok kırpılıyor (uyarı): {identity.get("chars", "?")} karakterin '
                         f'yalnız {identity.get("source_chars", identity.get("share", 0))} karakteri görünüyor '
                         f'(bütçe {opening.get("budget")} karakter). Açılış payını önce Kurallar.md, '
                         'Last-Session.md ve Threads.md alıyor; bunları ya da dosyayı kısaltın veya açılış '
                         'bütçesini gözden geçirin.')
    elif identity.get('clipped'):
        shown, whole = identity.get('source_chars'), identity.get('chars')
        if isinstance(shown, int) and isinstance(whole, int) and 2 * shown < whole:
            lines.append(f'{name} açılışta yarıdan az görünüyor (bilgi): {whole} karakterin '
                         f'{shown} karakteri. Dosyayı kısaltın ya da hep görünmesi gereken birkaç maddeyi '
                         '<!-- beyin:pin --> ile işaretleyin.')
    if _positive(identity.get('pinned_omitted')):
        lines.append(f'Sabitlenmiş (beyin:pin) {identity["pinned_omitted"]} kimlik maddesi açılışa sığmıyor '
                     f'({name}, bilgi): sabitlenen kimlik maddeleri açılış bütçesinin '
                     'en fazla %10\'unu kullanır. İşaretli maddeyi kısaltın, işareti en önemli birkaç '
                     'maddeye indirin ya da açılış bütçesini (--companion-context-chars) gözden geçirin.')
    if threads.get('longest_topic'):
        lines.append(f'Threads.md açılışta kırpılıyor (bilgi): en uzun konu "{plain_text(threads["longest_topic"])}" '
                     f'({threads.get("longest_topic_chars", "?")} karakter); açık konuların '
                     f'{threads.get("chars", "?")} karakterinden {threads.get("visible_chars", "?")} karakteri görünüyor.')
    if journal.get('omitted'):
        lines.append(f'Journal.md açılışa sığmıyor (bilgi): son giriş {journal.get("chars", "?")} karakter; '
                     'yalnız okuma işareti gösteriliyor.')
    elif journal.get('clipped') and journal.get('share', 0) < 100:
        lines.append(f'Journal.md açılışta kırpılıyor (bilgi): son giriş {journal.get("chars", "?")} karakterin '
                     f'yalnız {journal.get("share", 0)} karakteri görünüyor.')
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
    title = f'Proje kuralı sorgu teşhisi ({plain_text(diagnosis.get("harness") or "claude")}, yalnız referans ölçüm'
    unmeasured = {
        'preferences_invalid': 'ayarlar geçersiz olduğu için ölçülemedi.',
        'context_off': 'bağlam modu kapalı olduğu için ölçülemedi.',
        'not_synced': 'kasa henüz eşitlenmediği için ölçülemedi; önce beyin.py sync çalıştırın.',
        'unavailable': f'tamamlanamadı ({plain_text(diagnosis.get("error") or "bilinmeyen hata")}).',
    }.get(diagnosis.get('status'))
    if unmeasured:
        return [title + '): ' + unmeasured]
    lines = [title + '; gerçek istemci teslimatı kanıtı değildir):']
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
    return _part(_part(result, 'hook-health.json'), 'sync').get('status')


def damaged_file_lines(result):
    """One doctor line per damaged settings or state file: which file, why, and the way out."""
    lines = []
    for item in result.get('damaged_files') or []:
        if isinstance(item, dict) and isinstance(item.get('file'), str):
            where = 'state klasöründeki ' if item.get('location') == 'state' else ''
            reason = plain_text(str(item.get('reason') or 'bilinmeyen hata'))
            lines.append(('Okunamayan dosya: ' if reason.startswith('PermissionError') else 'Bozuk dosya: ') + where +
                         plain_text(item['file']) + ' okunamadı (' + reason + '). ' +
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
    repairable = {row['file'] for row in (result.get('hook_paths') or {}).get('missing') or []}
    for row in result.get('hook_registrations_missing') or []:
        if not isinstance(row, dict) or row.get('client') not in names or row.get('file') in repairable:
            continue
        file = plain_text(row.get('file'))
        own = ('Bilerek kaldırdıysanız beyin.py preferences --exclude-component harnesses/antigravity çalıştırın.'
               if row['client'] == 'antigravity' else
               "Beyin'i kendi kancanızdan başlatıyorsanız .beyin-parts.json dosyasının \"parts\" bölümünde " + plain_text(row.get('part')) +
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
    """Count actionable findings, once per problem even when it has several lines."""
    if not isinstance(result, dict):
        return 0

    def status(key):
        return _part(result, key).get('status')

    # The sync line and the unreadable-notes block report one fault, whichever sync recorded it.
    sync_fault = doctor_sync_status(result) in ('conflict', 'degraded', 'error') or bool(left_out_notes(result)[1])
    tasks, validity = _part(result, 'task_completion'), _part(result, 'validity')
    task_fault = bool(tasks.get('strict_issue_count') or tasks.get('error'))
    validity_fault = bool(validity.get('ignored_rejection_count') or validity.get('error'))
    stale_hooks = status('hook_paths') == 'stale'
    changed_files = result.get('katman', {}).get('degisen_yonetilen', [])
    rules, jev, queue = (_part(result, key) for key in ('companion_rules_opening', 'jev', 'mutation_queue'))
    devices, index_scope = _part(result, 'devices'), _part(result, 'index_exclusions')
    gitattributes = _part(devices, 'gitattributes')
    hygiene = _part(result, 'companion_hygiene')
    damaged = damaged_file_lines(result)
    count = sum(map(bool, (
        sync_fault, task_fault, validity_fault, stale_hooks,
        missing_companion_lines(result.get('companion_sources')),
        privacy_spelling_count(result), privacy_open_count(result),
        result.get('hook-error.json'), result.get('quarantined_hook_events'), (result.get('pending_events') or 0) > 0,
        _part(result, 'claude_hook_times').get('slow'),
        status('global_bridge_paths') == 'stale',
        status('antigravity_pointer') in ('legacy_paths', 'manual_cleanup'),
        _part(result, 'omp_global_hook').get('stale'),
        result.get('skill_conflicts'), result.get('instruction_conflicts'), result.get('receipt_view_conflicts'),
        result.get('exclusions_error'),
        rules.get('status') in ('clipped', 'stale'),
        status('companion_opening') == 'warn',
        status('project_scopes') in ('error', 'warning'),
        status('updates') == 'recovery_required',
        status('context_fill') == 'invalid',
        jev.get('config_valid') is False,
        jev.get('mode', 'off') != 'off' and jev.get('context_mode_notice'),
        status('knowledge_freshness') == 'unavailable',
        status('instruction_references') == 'unavailable' or _part(result, 'instruction_references').get('dead_count'),
        _part(result, 'supersedes').get('dead_count'),
        *(_part(result, key).get('valid') is False for key in ('parallel_sessions', 'context_dedupe', 'mutation_queue', 'devices')),
        _queue_needs_action(queue),
        _positive(devices.get('stash_count')),
        gitattributes.get('archive_union_conflict'), _gitattributes_incomplete(gitattributes),
        index_scope.get('status') == 'unavailable' or index_scope.get('error'),
        state_location_lines(result.get('state_location'), include_foreign_pin=False),
        status('receipt_line_endings') == 'warning',
        status('tracked_machine_files') in ('warning', 'unavailable'))))
    count += sum(isinstance(row, dict) and row.get('status') in ('clipped', 'stale') for row in rules.get('project_rules') or [])
    count += (len(missing_registration_lines(result)) + len(changed_files) + len(damaged) +
              len(parts_held_lines(result)) + (len(_companion_hygiene_entries(hygiene, result.get('sync_warnings'))) or
                                               hygiene.get('status') == 'unavailable'))
    if count == 0 and result.get('status') in ('needs_attention', 'pending'):
        count = 1
    # Count the last scheduled warning only when the live check does not already cover it.
    scheduled = _part(result, 'scheduled_check')
    if scheduled.get('status') == 'error':
        count += 1
    elif scheduled.get('status') == 'needs_attention':
        live = {'sync_conflict': sync_fault, 'sync_degraded': sync_fault, 'task': task_fault, 'validity': validity_fault,
                'hook': result.get('hook-error.json') or result.get('hook_registrations_missing') or stale_hooks,
                'skill_or_instruction': result.get('skill_conflicts') or result.get('instruction_conflicts'),
                'managed_files': changed_files, 'damaged_files': damaged}
        kinds = [kind for kind in _part(scheduled, 'issues') if kind in live]
        if any(not live[kind] for kind in kinds) or (not kinds and count == 0):
            count += 1
    return count


def _gitattributes_incomplete(rules):
    return bool(rules) and bool(not rules.get('exists') or not rules.get('receipts_no_text')
                                or not rules.get('archive_no_text') or rules.get('missing_union_rules'))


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
                     'terminalde /hooks yazıp, masaüstünde Settings > Hooks bölümünü açıp Beyin kancalarını onaylayın, '
                     'onaya kadar otomatik hafıza çalışmaz.')
    return [line for line in lines if line]


def _thread_count_lines(threads, command):
    """The scheduled check's Threads.md counts (#1401) as one information line, [] when no topic needs a look."""
    if not isinstance(threads, dict) or not (threads.get('stale') or threads.get('undated')):
        return []
    return ['Açık konular (bilgi): toplam {open}, en az {days} gündür yeni tarih almayan {stale}, tarihsiz {undated}. '
            'Liste: '.format_map(threads) + command + ' triage']


def _queue_needs_action(queue):
    if not (queue.get('enabled') or queue.get('queue_exists')):
        return False  # doctor prints no queue line
    return queue.get('status') == 'invalid' or any(
        isinstance(queue.get(key), int) and queue[key] > 0 for key in ('pending_count', 'conflict_count', 'failed_count'))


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
    issues = {}

    def add(client, reason):
        if isinstance(client, str) and client and reason not in issues.setdefault(client, []):
            issues[client].append(reason)

    def stale_rows(report):
        rows = report.get('stale') if report.get('status') == 'stale' else None
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, (list, tuple)) else []

    paths, bridges, pointer = (_part(result, key) for key in ('hook_paths', 'global_bridge_paths', 'antigravity_pointer'))
    for row in stale_rows(paths):
        add(_HOOK_FILE_CLIENTS.get(row.get('file')),
            'kanca dosyası okunamadı' if row.get('reason') == 'unreadable' else 'kanca yolu eski')
    missing = [row.get('file') for row in paths.get('missing') or []]
    if paths.get('status') == 'stale':
        for file in missing:
            add(_HOOK_FILE_CLIENTS.get(file), 'kanca kaydı eksik')
    for row in result.get('hook_registrations_missing') or []:
        if isinstance(row, dict) and row.get('file') not in missing:
            add(row.get('client'), 'kanca kaydı yok')
    for row in stale_rows(bridges):
        add(row.get('harness'), 'genel köprünün Python\'u yok' if row.get('reason') == 'python_missing'
            else 'genel köprü yolu eski')
    if pointer.get('status') in ('legacy_paths', 'manual_cleanup'):
        add('antigravity', 'GEMINI.md bloğu eski' if pointer['status'] == 'legacy_paths' else 'GEMINI.md elle temizlenmeli')
    omp_hook = _part(result, 'omp_global_hook')
    if omp_hook.get('stale') is True:
        add('omp', 'genel kanca kopyası eski')
    elif omp_hook.get('error'):
        add('omp', 'genel kanca denetlenemedi: ' + plain_text(omp_hook['error']))
    if _positive(_part(result, 'receipt_coverage').get('hermes_without_terminal')):
        add('hermes', 'kapanış sinyali eksik')
    if result.get('hermes_module_current') is False:
        add('hermes', 'kayıtlı Hermes gateway güncellemeden önce eski Beyin modülüyle başlamış olabilir: çalışıyorsa gateway veya arka ucunu yeniden başlat')
    if _part(result, 'hermes_local_context').get('enabled') is False:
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
    """One doctor line per client that was seen or has a problem, and one for all the others."""
    lifecycle = _part(result, 'lifecycle')
    if not lifecycle:
        return []
    issues = _client_doctor_issues(result)
    labels = {'observed_metadata': 'olay görüldü', 'never_seen': 'henüz oturum gözlenmedi'}
    lines, unused = [], []
    for name in lifecycle:
        details, notes = _part(lifecycle, name), issues.get(name)
        status, events = details.get('status'), details.get('events')
        if not isinstance(status, str) or not status:
            status = 'never_seen'
        if status == 'never_seen' and not notes and not (isinstance(events, (list, tuple)) and any(events)):
            unused.append(plain_text(name))
        else:
            lines.append(plain_text(name) + ': ' + labels.get(status, plain_text(status)) +
                         (' (' + '; '.join(notes) + ')' if notes else ''))
    if unused:
        lines.append('Henüz oturum gözlenmeyen istemciler: ' + ', '.join(unused) + ' (' + str(len(unused)) + ')')
    return lines


def _companion_hygiene_entries(hygiene, sync_warnings=None):
    """Over-limit files (#922), without those with conflict markers: sync reports them, compact refuses them."""
    if not isinstance(hygiene, dict):
        return []
    sizes = {name: entry for name, entry in _part(hygiene, 'files').items() if '/' not in name}
    for project in hygiene.get('projects') or []:
        if isinstance(project, dict) and isinstance(project.get('directory'), str):
            sizes.update((project['directory'] + '/' + str(name), entry) for name, entry in _part(project, 'files').items())
    warnings = sync_warnings.get('warnings') if isinstance(sync_warnings, dict) else None
    conflicted = {row.get('source') for row in warnings or [] if isinstance(row, dict)
                  and isinstance(row.get('source'), str) and 'git conflict markers' in str(row.get('reason'))}
    entries = []
    for name in dict.fromkeys(name for name in hygiene.get('over_limit') or [] if isinstance(name, str)):
        if (name if '/' in name else str(hygiene.get('directory')) + '/' + name) not in conflicted:
            entries.append((name, name.rsplit('/', 1)[-1], _part(sizes, name), '/' in name))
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


# What sync says about a note it left out, first match first. {field} is the name the engine's text gives.
_NOTE_REASONS = (
    ('^interrupted receipt of an earlier version', 'eski sürümden yarım kalan oturum kaydı okunamadı ve kenara alındı; metni state '
     'klasöründe markdown-journal/*.diverged dosyasında duruyor, gerekiyorsa kaydı yeniden yazdırın'),
    ('unterminated frontmatter', "üst bilgi (frontmatter) '---' kapatılmamış; kapanış '---' satırı ekleyin"),
    ('not valid utf-8|utf-8.*(codec|decode|invalid|surrogate)|(codec|decode|invalid|surrogate).*utf-8',
     'UTF-8 değil (başka kodlama, ör. UTF-16/Windows-1254); notu UTF-8 olarak yeniden kaydedin'),
    (r'line (?P<second>\d+) repeats the field of line (?P<first>\d+)',
     'üst bilgide aynı alan iki kez yazılı ({first}. ve {second}. satır); doğru olanı bırakıp diğerini silin'),
    ('unsupported yaml metadata', 'desteklenmeyen veya bozuk YAML üst bilgisi; üst bilgiyi sade YAML veya JSON olarak düzeltin'),
    ('frontmatter must be an object', 'üst bilgi (frontmatter) geçerli bir nesne değil; alanları kontrol edin'),
    ('unresolved git conflict markers', 'çözülmemiş git çakışma işaretleri (<<<<<<< / ======= / >>>>>>>) var; birleştirmeyi tamamlayın'),
    (r'^nested (?=.*top-level frontmatter)\s*(?P<field>\S+)', "üst bilgide iç içe '{field}' alanı geçersiz; üst düzeye taşıyın"),
    ('invalid visibility', 'geçersiz visibility değeri; public, internal veya private kullanın'),
    ('positive revision required', 'geçersiz revision değeri; 1 ile 9007199254740991 arasında bir tam sayı olmalı'),
    ('facts must be an object', 'geçersiz facts alanı; anahtar-değer nesnesi olmalı'),
    (r'^(?P<field>.*?)\s* must be a string$', "geçersiz '{field}' alanı; metin olmalı"),
    ('inference validity must be current or rejected', 'geçersiz validity değeri; current veya rejected olmalı'),
    ('rejected_reason required for rejected validity', 'validity: rejected için rejected_reason alanı eksik'),
    ('rejected_at must be an iso date', 'geçersiz rejected_at tarihi; YYYY-MM-DD biçimini kullanın'),
    ('supersedes must contain record ids|record cannot supersede itself', 'geçersiz supersedes alanı; not kimliklerini kontrol edin'),
    ('workspace_readers must be distinct', 'geçersiz workspace_readers alanı'),
    ('^duplicate source id', 'başka bir notla aynı kimliği (id) taşıyor; fazladan kopyaysa silin, iki ayrı notsa birinin üst '
     'bilgisindeki id satırını silin'),
    ('record id required', 'geçersiz id alanı; sayı yazdıysanız tırnak içine alın (ör. id: "2024"), boşsa satırı silin'),
    ('task has embedded frontmatter', "görev gövdesinde ikinci bir '---' üst bilgisi var; düzeltin"),
    ('^file sync conflict copy', 'eşitleme çakışma kopyası; iki sürümü asıl notta birleştirin, sonra kopyayı kasanın dışına taşıyın'),
    ('^file sync copy of a receipt', 'oturum kaydının eşitleme çakışma kopyası; asıl kayıtla karşılaştırıp kopyayı silin'),
    ('symlink source rejected', 'sembolik bağlantı (symlink) indekse alınmaz; gerçek dosyayı kullanın'),
    ('source (missing or )?outside vault', 'dosya kasanın dışında ya da bulunamadı'),
    ('source changed while scanning', 'tarama sırasında değişti; beyin.py sync ile tekrar deneyin'),
    ('source too large to index|record too large to store', 'dosya indekslenemeyecek kadar büyük; bölün ya da kasanın dışına taşıyın'),
    ('(frontmatter|record) nested too deeply', 'üst bilgi (frontmatter) çok derin iç içe; sadeleştirin'),
    ('lone surrogate escape', 'üst bilgide geçersiz karakter kaçışı (ör. \\ud800); yerine asıl karakteri yazın'),
    ('invalid daily layout', '.beyin-daily-layout.json geçersiz; dosyayı düzeltin'),
    ('state regression detected', 'durum zaman damgası ileride; beyin.py sync --full çalıştırın'),
    ("expecting (property name|value|',')|expecting ':'|unterminated string|extra data|invalid control character",
     'bozuk JSON üst bilgisi (frontmatter); söz dizimini düzeltin'),
    ('permission denied|errno 13|access is denied', 'dosya okunamadı (izin hatası)'),
    ('unreadable or invalid source', 'not okunamadı veya ayrıştırılamadı; ayrıntı için: beyin.py sync --json'),
)


def unreadable_note_reason(reason):
    """Map sync warning reasons to plain, actionable Turkish for doctor --human (#964)."""
    import re
    raw = str(reason or '').strip()
    if not raw:
        return 'okunamadı veya ayrıştırılamadı'
    header = re.match(r'unsupported yaml metadata: (?:line (\d+)|a field)[; ]+(.*)', raw, re.I | re.S)
    for start, fix in _HEADER_FIXES if header else ():
        if header[2].lower().startswith(start):
            return ('üst bilgide ' + header[1] + '. satır: ' if header[1] else 'üst bilgide bir alan: ') + fix
    for pattern, text in _NOTE_REASONS:
        match = re.search(pattern, raw, re.I | re.S)
        if match:
            return text.format_map({name: plain_text(value) for name, value in match.groupdict().items()})
    return _clipped(raw, 120)


COMPANION_FILES = ('Core.md', 'Soul.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md')


def left_out_notes(result):
    """(warnings, count) of the notes the last sync could not index, from sync health (#964)."""
    kept = _part(result, 'sync_warnings')
    if 'warnings' in kept or 'count' in kept:
        items = [w for w in kept.get('warnings') or [] if isinstance(w, dict)]
        return items, max(_positive(kept.get('count')), len(items))
    items = [w for w in _part(_part(result, 'hook-health.json'), 'sync').get('warnings') or []
             if isinstance(w, dict)
             and not str(w.get('reason', '')).startswith('possible file sync copy')
             and w.get('kind') not in ('missing_receipt_source', 'receipt_view', 'privacy_frontmatter', 'task_date')
             and w.get('reason') not in ('manual receipt view edit preserved', 'untracked receipt view preserved')]
    return items, len(items)


def left_out_rows(items, count, limit=5):
    """One line per note with its reason, at most `limit`, then how many more there are."""
    # The files every session opens with come first: one of them missing costs more than any note.
    items = sorted(items, key=lambda item: str(item.get('source')).rpartition('/')[2] not in COMPANION_FILES)
    lines = []
    for item in items[:limit]:
        lines.append('  - ' + _clipped(item.get('source') or '?', 160) + ': ' + unreadable_note_reason(item.get('reason')))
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
    views, dates = ([item.get('source') for item in result.get('warnings') or [] if isinstance(item, dict) and item.get('kind') == kind]
                    for kind in ('receipt_view', 'task_date'))
    if views:
        lines.append('Elle değiştirilmiş oturum özeti olduğu gibi bırakıldı: ' + _names(views[:5]) +
                     '. Arşivleyip yeniden üretmek için: ' + sync + ' --recover-views')
    if dates:  # these tasks are in the index
        lines.append('Son tarihi okunamayan görev: ' + _names(dates[:5]) +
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
    either = report.get('identity_missing') and 'Soul.md' not in missing
    where = ' (' + plain_text(report['directory']) + ')' if report.get('directory') else ''
    return ['Eksik hafıza (companion) dosyaları' + where + ': ' +
            _names('Core.md (veya Soul.md)' if either and name == 'Core.md' else name for name in missing) +
            '. Oturum başlangıcı bu dosyaları yükleyemez; yedekten geri yükleyin ya da yeniden oluşturun.']


def skill_sync_lines(result):
    synced = result.get('synced') or []
    lines = ['Beceriler eşitlendi (' + str(len(synced)) + ')' + (': ' + _names(synced) if synced else '') + '.']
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


def outside_parts_line():
    return ('Kasanın dışında duran ve bu listede olmayan parçalar (yalnız siz kurduysanız): ' + '; '.join(
        name + ', kaldırmak için ' + python_command() + ' beyin.py ' + command for name, command in OUTSIDE_PARTS) + '.')


def skill_conflict_line(names, py_cmd):
    """A sync result holds only the names of the skills it left alone, so the line gives every reason."""
    return ('Beceri (skill) eşitlenmedi: ' + _names(names) +
            '. Kopyaları birbirinden farklı, biri silinmiş ya da klasörünün içinde sembolik bağlantı var (örneğin '
            'node_modules/.bin); hiçbirine dokunulmadı. .agents/skills, .claude/skills ve .kiro/skills altındaki aynı adlı '
            'klasörleri karşılaştırın: doğru olanı ötekilerin yerine koyun, beceriyi istemiyorsanız üçünden de silin. '
            'Sonra çalıştırın: ' + py_cmd + ' beyin.py skill-sync')


def learning_review_line(review):
    return (f"Son 7 günden {review['reviewed']} iş kaydı incelendi. "
            f"Öğrenilen satırı {review['missing_label']} kayıtta eksik, {review['empty_label']} kayıtta boş. "
            f"Kavram notuna bağlanmamış {review['pending']} farklı öğrenim beyanı var.")


def evidence_lines(result):
    """The status word of the receipt evidence, so a terminal does not hide a partial or claim-only receipt."""
    if not isinstance(result.get('evidence'), dict):
        return []
    status = str(result['evidence'].get('status', 'unknown'))
    return [('' if status == 'verified' else 'Uyarı: ') + 'Kayıt kanıtı: ' + plain_text(status)]


def result_text(result, command, installed_version, brief):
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
    if (command in ('devices', 'chat-trace') or (command == 'learn' and 'candidates' in result)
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
        kept = result.get('kept_state_pin') or {}
        hooks_state = plain_text(kept.get('hooks_state'))
        kept_lines = [] if not kept else [
            '.beyin-runtime.json içindeki state yolu başka bir işletim sisteminin özel klasörü, değiştirilmedi: ' +
            plain_text(kept.get('pinned')),
            'Bu makinedeki hook komutları şu klasörü kullanır: ' + hooks_state,
            'Kasayı iki işletim sistemi kullanıyorsa bu makinede komutlara --state "' + hooks_state +
            '" ver. Kasa artık yalnız bu makinedeyse yolu da yenilemek için: beyin.py --state "' +
            hooks_state + '" hook-reconcile --force']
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
        from beyin_v3_triage import format_human
        return format_human(result)
    if command == 'selftest':
        if status == 'error':
            return ('Öz-denetim tamamlanamadı: ' + plain_text(result.get('message', '')) +
                    ('\n' + plain_text(result['hint']) if result.get('hint') else ''))
        if result.get('added'):
            return 'Soru eklendi: ' + plain_text(result.get('questions_path', ''))
        if status == 'no_questions':
            return 'Kasa öz-denetimi (selftest): soru dosyası bulunamadı (' + plain_text(result.get('questions_path')) + '). ' + plain_text(result.get('hint', ''))
        missed = result.get('missed', [])
        lines = [
            f'Kasa öz-denetimi (selftest): toplam {result.get("total", 0)} soru, geçen {result.get("passed", 0)}, kaçan {len(missed)}.',
            f'Kontroller: {result.get("controls_passed", 0)}/{result.get("controls_total", 0)} başarılı.'
        ]
        if result.get("mode") == "context":
            lines.append(f'Bağlam bütçesi {result["budget"]} karakter. Kırpılan cevap sayısı {result["truncated"]}.')
        if result.get('regressed'):
            lines.append(f'UYARI: {len(result["regressed"])} soru önceki koşuya göre geriledi (eskiden geçiyordu, şimdi kaçtı)!')
        for m in missed[:3]:
            lines.append(f'  - Soru: "{m.get("query")}" -> Beklenen: {m.get("expected_source")}')
        return '\n'.join(lines)
    if command == 'audit':
        from beyin_v3_audit import format_audit_human
        return format_audit_human(result)
    if command == 'jev':
        provider, variable = result.get('provider'), result.get('key_variable')
        model = ascii_text(_part(result, provider).get('model'))
        key = 'var' if result.get('key_present') else 'yok'
        lines = ['Jev: ' + jev_mode(result.get('mode'), provider) +
                 (' (kayıtlı: ' + jev_mode(result.get('saved_mode'), provider) + ')'
                  if result.get('kill_switch') else ''),
                 'Özellikler: ' + (', '.join(name + ' ' + _on(value) for name, value in result.get('features', {}).items()) or 'yok')]
        title, named_key = {'openrouter': ('OpenRouter Decisions API, alpha', 'OPENROUTER_API_KEY'),
                            'google': ('Gemini Decisions API, v1beta', 'GEMINI_API_KEY'),
                            'openai': ('OpenAI Decisions API', 'OPENAI_API_KEY')}.get(provider, ('', ''))
        if provider == 'laya':
            lines += ['Sağlayıcı: laya (yerel, model ' + model + ')',
                      'Anahtar: gerekmez' + (' (LAYA_API_KEY var)' if result.get('key_present') else '')]
        elif title and (result.get(provider) or provider == 'openrouter'):
            lines += ['Sağlayıcı: ' + provider + ' (' + title + '; model ' + model + ')', 'Anahtar (' + named_key + '): ' + key]
        elif variable and isinstance(result.get(provider), dict):
            lines += ['Sağlayıcı: ' + ascii_text(provider) + ' (model ' + model + ')',
                      'Hedef: ' + ascii_text(result[provider].get('endpoint') or 'yok'),
                      'Anahtar (' + ascii_text(variable) + '): ' + key]
        elif variable and provider == 'vercel':
            lines += ['Sağlayıcı: vercel', 'Anahtar (' + ascii_text(variable) + '): ' + key]
        else:
            lines.append('Anahtar: ' + key)
        lines += ['Acil kapatma: ' + _on(result.get('kill_switch')) +
                  (' (yalnız bu kabuk: BEYIN_JEV_DISABLE=1 yalnız onu taşıyan süreçleri durdurur)'
                   if result.get('kill_switch_source') == 'env' else ''),
                  'Son 24 saat: ' + str(result.get('last_24h', {}).get('calls', 0)) + ' çağrı']
        if result.get('config_issue') == 'provider_not_chosen':
            lines.append('jev.json içindeki sağlayıcı açıkça seçilmemiş (eski sürümden kalan bir ad); seçilene kadar Jev kapalı.'
                         ' Seçmek için: jev shadow --provider <ad>')
        elif result.get('config_issue') == 'credential_in_setting':
            lines.append(_KEY_IN_JEV_SETTING)
        elif not result.get('config_valid', True):
            lines.append('Ayar dosyası bozuk; jev.json elle düzeltilmeli.')
        return '\n'.join(lines + jev_lines(result))
    if command == 'jev-audit':
        audit = result.get('audit', {})
        lines = ['Jev auto_context denetimi: ' + _on(audit.get('enabled')),
                 'Ayar dosyası: ' + result.get('path', '?'),
                 'Log dosyası: ' + result.get('log_path', '?'),
                 'Not puanları: ' + ('dahil' if audit.get('include_scores') else 'hariç'),
                 'Topical puanı: ' + ('dahil' if audit.get('include_topical') else 'hariç')]
        if result.get('changed'):
            lines.insert(0, 'Jev auto_context denetimi ' + ('etkinleştirildi' if audit.get('enabled') else 'devre dışı bırakıldı'))
        return '\n'.join(lines)
    if command == 'preferences':
        prefs = result['preferences']

        def notice(key):
            if result.get(key):
                lines.append(result[key])

        def switch(title, key):
            if result.get(key):
                lines.append(title + ': ' + _on(result[key] == 'on'))

        lines = ['Otomatik kontrol: ' + _on(prefs['auto_sync']),
                 'Kontrol aralığı: ' + str(prefs['interval_minutes']) + ' dakika (0 = her olay)',
                 'Otomatik bağlam: ' + {'turn': 'her mesajda', 'session': 'yalnız oturum başında', 'off': 'kapalı'}.get(
                     prefs['context_mode'], str(prefs['context_mode'])),
                 'Bağlam üst sınırı: ' + str(prefs['context_chars']) + ' karakter',
                 'Sır süzgeci: ' + ('açık' if prefs['secret_filter'] else 'kapalı (vault dışından çalışan CLI not, görev, receipt ve checkpoint yazmalarında sır varsa yazma reddedilir; web sayfası, Yakala ve ingest-server kapsamda değil)'),
                 'Sürüm bildirimi: ' + _on(result.get('update_notifications', {}).get('effective')),
                 'Proje oturum başı bağlamı: ' + _on(result.get('project_context') == 'on')]
        notice('update_notifications_notice')
        notice('project_context_notice')
        if result.get('note_language'):
            lines.append('Not dili: ' + plain_text(result['note_language']))
        if result.get('daily_layout') == 'off':
            lines.append('Daily düzeni: off (receipt görünümleri kapalı)')
        elif result.get('daily_layout') in ('flat', 'v3'):
            lines.append({'flat': 'Daily düzeni: flat (daily/YYYY-MM-DD.md)',
                          'v3': 'Daily düzeni: v3 (daily/v3/YYYY-MM-DD.md)'}[result['daily_layout']])
        if result.get('person_template') in ('seed', 'off'):
            lines.append('Kişi şablonu: ' + ('otomatik (seed)' if result['person_template'] == 'seed' else 'kapalı (off)'))
        opening = (result.get('companion_context') or {}).get('context_chars')
        if opening is not None:
            default = result.get('companion_context_default')
            lines.append('Oturum başı hafıza bağlamı: ' + (str(opening) + ' karakter' if opening else
                         f"Claude Code ve Codex'te {default} karakter (varsayılan), diğerlerinde bağlam üst sınırı kadar" if default else
                         'bağlam üst sınırı kadar'))
        notice('companion_context_notice')
        notice('client_context_notice')
        for name, value in (result.get('companion_limits') or {}).items():
            lines.append('Hafıza dosyası sınırı, ' + name + ': ' + (str(value) + ' karakter' if value else 'kapalı'))
        hygiene = result.get('hygiene') or {}
        if hygiene:
            lines.append('Hijyen sinyalleri (varsayılan kapalı): kelime tavanı uyarısı ' +
                         ('açık (' + str(hygiene.get('max_words')) + ' kelime)' if hygiene.get('word_cap_warning') else 'kapalı') +
                         ', klasör soruları ' + _on(hygiene.get('folder_questions')) +
                         ', terfi raporu ' + _on(hygiene.get('promotion')))
        notice('hygiene_notice')
        inbox = result.get('inbox_report') or {}
        if inbox:
            lines.append('Gelen kutusu raporu (varsayılan kapalı): ' +
                         ('açık (' + str(inbox.get('max_items')) + ' not / ' + str(inbox.get('max_days')) + ' gün; ' +
                          ('klasörler: ' + _names(inbox['folders']) if inbox.get('folders') else 'klasör adından tanıma') + ')'
                          if inbox.get('enabled') else 'kapalı'))
        notice('inbox_report_notice')
        switch('Paralel oturum bildirimi', 'parallel_sessions')
        notice('parallel_sessions_notice')
        switch('Oturum içi tekrar önleme', 'context_dedupe')
        notice('context_dedupe_notice')
        if result.get('context_share'):
            lines.append('Bağlam bütçe paylaşımı: ' + ascii_text(result['context_share']))
        notice('context_share_notice')
        switch('Oturum hedefi', 'session_goal')
        switch('Receipt hatırlatma bildirimi', 'receipt_notice')
        ctx_fill = result.get('context_fill')
        if isinstance(ctx_fill, dict):
            lines.append('Bağlam doluluk hatırlatması: ' +
                         ('açık (ilk eşik ' + str(ctx_fill.get('first_threshold', 150000)) +
                          ', tekrar ' + str(ctx_fill.get('repeat_threshold', 75000)) + ' token)'
                          if ctx_fill.get('enabled') else 'kapalı'))
        notice('context_fill_notice')
        hermes = result.get('hermes_platforms') or {}
        hermes = [title + ', '.join(hermes[key]) for key, title in (('attended', 'gözetimli: '), ('unattended', 'gözetimsiz: '))
                  if hermes.get(key)]
        if hermes:
            lines.append('Hermes platform ayarları: ' + '; '.join(hermes))
        notice('hermes_platforms_notice')
        if result.get('excluded_components'):
            lines.append('Hariç tutulan bileşenler: ' + ', '.join(result['excluded_components']))
        notice('exclusion_notice')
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
        if status == 'off':
            return 'seed/companion kapalı veya beklemede. Hiçbir şey taşınmadı.'
        lines = []
        unchanged = {'conflict': 'işlem sırasında dosya değişti; hiçbir şey taşınmadı, tekrar dene.',
                     'limit_off': 'sınır kapalı, değişiklik yok.', 'within_limit': 'sınır içinde, değişiklik yok.'}
        for name, entry in result.get('files', {}).items():
            if entry.get('status') in ('compacted', 'planned'):
                lines.append(name + ': ' + str(entry.get('chars')) + ' -> ' + str(entry.get('chars_after')) + ' karakter' +
                             (' olacak' if entry['status'] == 'planned' else '') + ', ' + str(entry.get('moved_chars')) +
                             ' karakter arşive ' + ('taşınacak' if entry['status'] == 'planned' else 'taşındı') + '.')
                if entry.get('protected_cards'):
                    lines.append(name + ': ' + str(entry['protected_cards']) + ' kart korunuyor: süren bir oturumun ya da son iki saatin. '
                                 'Sonra yeniden çalıştırınca arşivlenir.')
                elif not entry.get('within_limit_after'):
                    lines.append(name + ' hala sınırın (' + str(entry.get('limit')) + ') üstünde' + rewrite_note(entry))
            elif entry.get('status') == 'needs_rewrite':
                lines.append(name + ': taşınacak tarihli eski kayıt yok' + rewrite_note(entry))
            elif entry.get('status') == 'deferred_active_sessions':
                cards = f' ({entry["protected_cards"]} kart)' if entry.get('protected_cards') else ''
                lines.append(name + ': taşınabilir içerik yok; kartlar süren oturumlara ait ya da son iki saatte yazılmış' + cards +
                             '. Sonra yeniden çalıştırınca arşivlenecek.')
            elif entry.get('status') == 'needs_attention':
                lines.append(name + ': ' + str(entry.get('reason', 'kontrol gerekiyor')) + '.')
            elif entry.get('status') in unchanged:
                lines.append(name + ': ' + unchanged[entry['status']])
        if status == 'needs_attention' and not result.get('files'):
            lines.append('Sınır ayarı okunamadı; hiçbir şey taşınmadı.' if result.get('limits_file') == 'invalid'
                         else 'Birden fazla companion klasörü var; hiçbir şey taşınmadı.')
        return '\n'.join(lines + ['Hiçbir metin silinmedi; model çağrılmadı.'])
    if command == 'state-compact':
        if status == 'planned':
            staged = result.get('stale_vault_temp_files')  # an older engine does not report them
            return ('Eski olay kaydı: ' + str(result.get('events_prunable', 0)) + ' (yaklaşık ' +
                    megabytes(result.get('event_bytes_prunable', 0)) + ' MB), eski geçici dosya: ' +
                    str(result.get('stale_temp_files', 0)) + ', süresi dolmuş Jev önbelleği: ' +
                    str(result.get('expired_jev_cache', 0)) +
                    (", vault'ta yarım kalmış yazım kopyası: " + str(staged) if isinstance(staged, int) else '') +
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
                         _names(result['threads_not_written']) + '. Hala gerekiyorsa farklı sözcüklerle gönder.')
        lines += evidence_lines(result)
        goal = result.get('goal')
        if goal:
            lines.append('Bu oturumun hedefi: ' + plain_text(goal['text']))
            if goal.get('other_named_sources'):
                lines.append('Hedefte adı geçmeyen notlar: ' + _names(goal['other_named_sources']))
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
        lines, quiet = list(opening), set()

        def show(*rows):
            lines.extend(rows)

        def info(*rows):  # states that ask for nothing: a bare doctor in a terminal (brief) leaves them out
            lines.extend(rows)
            quiet.update(rows)

        info('Beyin ' + (installed_version or 'sürümü bilinmiyor'))
        (show if status == 'pending' else info)(labels.get(status, 'Sağlık kontrolü tamamlandı.'))
        (show if result.get('pending_events') else info)('Bekleyen iş: ' + str(result.get('pending_events', 0)))
        lines += damaged_file_lines(result) + parts_held_lines(result)
        for name, policy in result.get('hook_ownership', {}).items():
            label = {'off': 'kapalı', 'replaced': 'devralındı', 'held': 'beklemede'}[policy]
            info(f'Kanca kaydı {name} ({label})')
        for row in result.get('hook_registrations_left', []):
            lines.append(f"Bilgi: {row['file']} hala Beyin kancasını çağırıyor ({', '.join(row['events'])}); "
                         'kendi dağıtıcınız da çalışıyorsa iki motor birlikte çalışır. Girdiyi kaldırın '
                         'ya da kaydı off yapıp resmi paketin kurucusunu (scripts/install_v3.py) aynı --vault '
                         've --state ile çalıştırın.')
        if 'jobs/receipt-gate' in result.get('parts_off', ()):
            info('Bilgi: jobs/receipt-gate kapalı. Eksik receipt sayılmıyor.')
        if result.get('note_language'):
            info('Not dili: ' + plain_text(result['note_language']))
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
            info('Son 7 gün. ' + weekly['message'])
            if weekly.get('truncated'):
                info('Sayım en güncel 100 kaydı kapsar.')
        repeated = result.get('repeated_rules') or []
        if repeated:
            top = repeated[0]
            info(f"{len(repeated)} kural birden fazla kez düzeltildi. En sık tekrarlanan "
                         f"({top['count']} kez): {plain_text(top['line'])}. Bu kural bir otomatik kontrole aday.")
        lines += missing_companion_lines(result.get('companion_sources'))
        if result.get('hook-error.json'):
            lines.append('Son kanca (hook) çalışmasında hata kaydedildi; ayrıntıyı görmek için ajanınıza "beyin doktor" deyin.')
        timeouts = result.get('context_timeouts')
        if isinstance(timeouts, dict) and timeouts.get('count'):
            from datetime import datetime
            info(f"Süre sınırı (bilgi): son {timeouts['days']} günde {timeouts['count']} isteme otomatik not bağlamı "
                         f"yetişmedi, en son {datetime.fromtimestamp(timeouts['last_at']):%d.%m.%Y %H:%M}. O notları "
                         'ajanınıza sorarak getirebilirsiniz.')
        timing = hook_times_lines(result.get('claude_hook_times'), py_cmd)
        info(*timing[:1])
        lines += timing[1:]  # the advice when they are slow
        for key, title, counted, advice in (
                ('task_completion', 'Görev tamamlama', 'strict_issue_count',
                 ' görevde tamamlanma kaydı eksik; ilgili görev notlarını kontrol edin.'),
                ('validity', 'Not geçerlilik', 'ignored_rejection_count',
                 ' reddedilmiş kayıt hala etkin notlarda duruyor; notları gözden geçirin.')):
            report = _part(result, key)
            if report.get('error'):
                lines.append(title + ' kontrolü tamamlanamadı; ayrıntı için --json çıktısına bakın.')
            elif report.get(counted):
                lines.append(title + ' uyarısı: ' + str(report[counted]) + advice)
        omp_global = _part(result, 'omp_global_hook')
        if omp_global.get('stale'):
            lines.append('Genel OMP kanca kopyası güncel değil: ' + plain_text(omp_global.get('path')) +
                         '. Eski kopyayı güncelleyin veya kaldırın.')
        info(*lifecycle_lines(result))
        jev = result.get('jev') or {}
        if jev.get('kill_switch_source') == 'env' and jev.get('saved_mode', 'off') != 'off':
            info('Akıllı bağlam desteği (Jev): yalnız bu kabukta kapalı (BEYIN_JEV_DISABLE=1 yalnız onu '
                         'taşıyan süreçleri durdurur); kayıtlı mod: ' +
                         jev_mode(jev.get('saved_mode'), jev.get('provider')) + '.')
        elif jev.get('mode', 'off') == 'off':
            info('Akıllı bağlam desteği (Jev): kapalı (ek işlem gerekmiyor).')
        else:
            info('Akıllı bağlam desteği (Jev): ' + jev_mode(jev['mode'], jev.get('provider')) +
                         (', sağlayıcı: ' + plain_text(jev['provider']) + ' (' if jev.get('provider') not in (None, 'typesafe', 'vercel')
                          else ' (') + 'otomatik bağlam: ' + _on(jev.get('automatic_model_calls')) + '), son 24 saat ' +
                         str(jev.get('last_24h', {}).get('calls', 0)) + ' çağrı')
            if (jev.get('vercel') or {}).get('missing'):
                lines.append('Akıllı bağlam desteği (Jev) istek göndermiyor. Vercel için eksik ya da kullanılamaz: ' +
                             _names(jev['vercel']['missing']) + '. İkisi birlikte gerekir: VERCEL_API_KEY ve VERCEL_BASE_URL.')
            if jev.get('context_mode_notice'):
                cm = plain_text(jev.get('context_mode', (result.get('preferences') or {}).get('context_mode', '?')))
                lines.append("Akıllı bağlam desteği (Jev) yalnızca 'context_mode: turn' ile çalışır; şu an '" +
                             cm + "' modunda. Etkinleştirmek için: " + py_cmd + ' beyin.py preferences --context-mode turn')
        if jev.get('config_issue') == 'provider_not_chosen':
            lines.append('Akıllı bağlam (Jev) kapalı: jev.json içindeki sağlayıcı açıkça seçilmemiş. Seçmek için: ' +
                         py_cmd + ' beyin.py jev shadow --provider <ad>')
        elif jev.get('config_issue') == 'credential_in_setting':
            lines.append(_KEY_IN_JEV_SETTING)
        elif jev.get('config_valid') is False:
            lines.append('Akıllı bağlam ayarı (jev.json) bozuk; dosyayı düzeltin.')
        if (jev.get('remote_policy') or {}).get('status') == 'error':
            lines.append('Uzak paylaşım kuralı (.beyin-remote.json) bozuk; düzeltilene kadar Jev isteği yapılmaz.')
        ctx_fill = result.get('context_fill') or {}
        if ctx_fill.get('enabled'):
            info('Bağlam doluluk hatırlatması: etkin (ilk eşik ' + str(ctx_fill.get('first_threshold', 150000)) +
                         ', tekrar ' + str(ctx_fill.get('repeat_threshold', 75000)) + ' token)')
        elif ctx_fill.get('enabled') is False:
            info('Bağlam doluluk hatırlatması: kapalı')
        elif ctx_fill.get('status') == 'invalid':
            lines.append('Bağlam doluluk hatırlatması: ayar geçersiz (' + plain_text(ctx_fill.get('error', 'bilinmeyen hata')) +
                         '); ayar dosyasını kontrol edin.')
        info(*env_override_lines(result.get('env_overrides')))
        if result.get('secrets_redacted'):
            info('Sır süzgeci ' + str(result['secrets_redacted']) + ' gizli bilgi eşleşmesini [REDACTED] olarak yazdı.')
        cov = _part(result, 'receipt_coverage')
        if cov.get('total', 0) > 0:
            week = cov.get('last_7d', {})
            unobserved = _positive(cov.get('missing_no_observed_edit'))
            info(f"Oturum kaydı kapsamı: %{round((cov.get('ratio') or 0) * 100)} ({cov['covered']}/{cov['total']} oturum" +
                         (f", son 7 gün: %{round(week['ratio'] * 100)}" if week.get('ratio') is not None else '') + ')' +
                         (f'; {unobserved} eksik oturumda düzenleme gözlenmedi' if unobserved else ''))
        if cov.get('hermes_without_terminal'):
            info('Hermes: ' + str(cov['hermes_without_terminal']) +
                         ' oturumda son tur için kapanış sinyali gözlenmedi (oturum kaydı kapsamı dışında).')
        review = result.get('learning_review') or {}
        if review.get('pending') or review.get('missing_label') or review.get('empty_label'):
            info(learning_review_line(review) + ' İncelemek için ' + py_cmd + ' beyin.py learn --review')
        kf = result.get('knowledge_freshness')
        if isinstance(kf, dict):
            receipts = str(kf.get('receipts_since', 0)) + ' oturum kaydı'
            (show if kf.get('status') == 'unavailable' else info)('Son bilgi damıtması: ' + (
                'ölçülemedi (' + plain_text(kf.get('error') or 'hata') + '); daha sonra tekrar deneyin.' if kf.get('status') == 'unavailable' else
                'henüz kavram notu damıtılmadı (toplam ' + receipts + '; çalıştıkça oluşur)' if kf.get('last_distilled_at') is None else
                (str(kf['days_ago']) + ' gün önce' if kf.get('days_ago') else 'bugün') + ' (o tarihten beri ' + receipts + ')'))
        gone = result.get('receipt_refs') or {}
        if gone.get('missing'):
            info(f"Oturum kayıtlarındaki yollar (bilgi): {gone['refs']} bağlantıdan {gone['missing']} tanesinin dosyası "
                         f"bulunamadı ({gone['receipts']} kayıtta). Not taşınmış, adı değişmiş ya da silinmiş olabilir; "
                         'eski kayıtlar değiştirilmez, bir şey yapmanıza gerek yok.')
        scheduled = result.get('scheduled_check') or {}
        if scheduled.get('status') == 'ok':
            info('Zamanlanmış denetim (bilgi): son kontrol ' + str(scheduled.get('age_hours', '?')) + ' saat önce, sağlıklı.')
        elif scheduled.get('status') in ('needs_attention', 'error'):
            found = _part(scheduled, 'issues')
            kinds = ', '.join(label + ' (' + str(found[kind]) + ')' for kind, label in _SCHEDULED_ISSUES if kind in found)
            # sync does not list managed file changes or damaged files; doctor does. A mixed record still starts with sync.
            detail = 'doctor' if found and set(found) <= {'managed_files', 'damaged_files'} else 'sync'
            lines.append('Zamanlanmış denetim: son kontrol ' + str(scheduled.get('age_hours', '?')) + ' saat önce, ' +
                         ('dikkat gerekiyor' + (' (' + kinds + ')' if kinds else '') if scheduled['status'] == 'needs_attention'
                          else 'denetim tamamlanamadı') +
                         '. Ayrıntı için: ' + py_cmd + ' beyin.py ' + detail + '; düzelttikten sonra kaydı yenilemek için: ' +
                         py_cmd + ' beyin.py scheduled-check')
        info(*_thread_count_lines(scheduled.get('threads'), py_cmd + ' beyin.py'))
        for conflict in result.get('instruction_conflicts', []):
            lines.append('Talimat çelişkisi: ' + plain_text(conflict['file']) + ' içinde V2 derleyici ifadesi var ("' +
                         plain_text(conflict.get('snippet', '')) + '"). Bu metin V3 ajan damıtmasıyla çelişiyor; eski derleyici talimatlarını kaldırın.')
        if result.get('receipt_view_conflicts'):
            lines.append('Oturum özeti görünümü çakışması: ' + _names(c['source'] for c in result['receipt_view_conflicts']) +
                         '. Görünümleri arşivleyip yeniden üretmek için: ' + py_cmd + ' beyin.py sync --recover-views')
        for row in result.get('katman', {}).get('degisen_yonetilen', []):
            reason = {'deleted': 'silinmiş', 'unreadable': 'okunamadı'}.get(row['reason'], 'değişmiş')
            lines.append(f"Yönetilen dosya {reason}: " + plain_text(row['path']) +
                         ('. ' + plain_text(row['hint']) if row.get('hint') else ''))
        additions = result.get('katman', {}).get('skill_ekleri', [])
        if additions:
            info('Yerel beceri ekleri (.agents/skills-local/): ' + ', '.join(
                plain_text(row['skill']) + (' (beceri bulunamadı)' if row['yetim'] else '') for row in additions))
        other_hooks = result.get('katman', {}).get('diger_hooklar', [])
        if other_hooks:
            info('Başka kancalar (bilgi): ' + ', '.join(
                plain_text(row['file']) + ' ' + plain_text(row['event']) + ' (' + plain_text(row['handler']) + ')'
                for row in other_hooks) + '. ' + plain_text(result['katman'].get('diger_hooklar_notu', '')))
        if result.get('skill_conflicts'):
            lines.append(skill_conflict_line(result['skill_conflicts'], py_cmd))
        if result.get('skill_copies_behind'):
            show('Kopyası geride kalan beceriler (bilgi): ' + _names(result['skill_copies_behind']) +
                         '. İstemciler eski metni okuyor olabilir. Eşitlemek için ' + py_cmd + ' beyin.py skill-sync çalıştırın.')
        if result.get('skill_unmanaged'):
            info('Beceri klasöründeki yönetilmeyen girdiler (bilgi): ' + _names(result['skill_unmanaged']) +
                         '; bir şey yapmanıza gerek yok.')
        if result.get('excluded_components'):
            info('Hariç tutulan bileşenler: ' + _names(result['excluded_components']) + '.')
        if result.get('pending_exclusions') or result.get('exclusions_pending'):
            lines.append('Hariç tutma değişikliği bekliyor (' + _names(result.get('pending_exclusions', [])) +
                         '): daha yeni bir sürüme güncellenince uygulanır; aynı sürümde beyin.py update bunu uygulamaz. '
                         'Hemen uygulamak için resmi paketin kurucusunu (scripts/install_v3.py) aynı --vault ve --state '
                         'ile çalıştırın.')
        if result.get('exclusions_error'):
            lines.append('.beyin-exclusions.json geçersiz; düzeltilene kadar güncelleme durur: ' + plain_text(result['exclusions_error']))
        hygiene = result.get('companion_hygiene') or {}
        if hygiene.get('status') == 'unavailable':
            lines.append('Hafıza hijyeni ölçülemedi (' + plain_text(hygiene.get('error', 'hata')) + '); daha sonra tekrar deneyin.')
        for label, _, entry, project in _companion_hygiene_entries(hygiene, result.get('sync_warnings')):
            sized = isinstance(entry.get('chars'), int) and isinstance(entry.get('limit'), int)
            prefix = ('Hafıza hijyeni: ' + plain_text(label) +
                      (f' {entry["chars"]} karakter (sınır {entry["limit"]}). ' if sized else ' sınırı aşıyor. '))
            if project:
                # companion-compact only works on the main companion folder.
                lines.append(prefix + 'companion-compact yalnız ana companion klasörünü kısaltır, bu proje dosyasını '
                             'kapsamaz; ajanınızdan eski kayıtları silmeden ayrı bir arşiv notuna taşımasını isteyin.')
            else:
                lines.append(prefix + 'Ajanınıza "' + py_cmd +
                             ' beyin.py companion-compact" çalıştırmasını söyleyin; eski kayıtlar arşive taşınır, metin silinmez.')
        threads_size = (hygiene.get('files') or {}).get('Threads.md') or {}
        if threads_size.get('parked'):
            info(f'Beklemede (bilgi): Threads.md içinde {threads_size["parked"]} konu, {threads_size.get("parked_chars", "?")} '
                         'karakter; açılışta gösterilmez, arşive taşınmaz.')
        storage = result.get('state_storage') or {}
        if storage.get('compact_suggested'):
            info('Yerel indeks (bilgi): ' + megabytes(storage['database_bytes']) + ' MB, bunun ' +
                         megabytes(storage['free_bytes']) + ' MB boş alan. Diske geri vermek için: ' +
                         py_cmd + ' beyin.py state-compact')
        rules_opening = result.get('companion_rules_opening') or {}
        if rules_opening.get('status') == 'stale':
            lines.append('Kurallar.md kaynak doğrulaması güncel değil (bilgi); açılış ölçümü için ' + py_cmd + ' beyin.py sync çalıştırın.')
        if rules_opening.get('status') == 'clipped':
            lines += clipped_rules_lines(rules_opening, rules_opening['budget'])
        for proj in rules_opening.get('project_rules') or []:
            source = plain_text(proj.get('source') or proj.get('project') or 'Kurallar.md')
            if proj.get('status') == 'stale':
                lines.append('Proje Kurallar.md kaynak doğrulaması güncel değil (bilgi): ' + source +
                             '; açılış ölçümü için ' + py_cmd + ' beyin.py sync çalıştırın.')
            elif proj.get('status') == 'clipped':
                lines += clipped_rules_lines(proj, rules_opening.get('budget'), source)
        checked, total = rules_opening.get('project_rules_checked'), rules_opening.get('project_rules_total')
        if isinstance(checked, int) and isinstance(total, int) and checked < total:
            info(f'Proje Kurallar.md ölçümü ilk {checked} dosyayla sınırlı (bilgi): {total} dosyanın '
                         f'{total - checked} tanesi ölçülmedi.')
        companion = result.get('companion_opening')
        starved = isinstance(companion, dict) and companion.get('status') == 'warn'
        for line in companion_opening_lines(companion):
            (show if starved or line.startswith('Sabitlenmiş') else info)(line)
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
        info(*privacy_summary_lines(result))
        lines += remote_only_line((result.get('privacy') or {}).get('remote_only_notes'))
        boundary_report = result.get('boundary') or {}
        boundary_texts = {  # code: text, and the list {} names with its limit; privacy_summary_lines tells kasa_excluded
            'parent_obsidian_index': ('üst klasörde de bir .obsidian var; Obsidian üst klasörü açıp bu kasayı alt klasör sayabilir.', '', 0),
            'code_inside_vault': ('kasa içinde kod klasörü var ({}); kod deposunu hafıza kasasının dışında tutun.', 'code_dirs', 5),
            'nested_git_repository': ('kasa içinde ayrı Git deposu var ({}).', 'nested_repositories', 3),
            'backup_artifacts': ('kökte yedek kopyası var ({}); özel bir kopya taşıyor olabilir.', 'backup_artifacts', 5),
        }
        for finding in boundary_report.get('findings') or []:
            text, key, limit = boundary_texts.get(str(finding).split(':', 1)[0], ('', '', 0))
            if text:
                lines.append('Kök sınırı (bilgi): ' + text.format(_names(boundary_report.get(key, [])[:limit])))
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
            info(str(closed.get('days', 30)) + ' günden eski kapalı görev tasks/ altında duruyor (bilgi, taşıma sizin kararınız): ' +
                         named_rows([plain_text(entry['source']) + ' (' + str(entry['days_old']) + ' gün)' for entry in closed.get('closed') or []],
                                    closed['closed_count'], closed.get('closed_private_count')) + '.')
        cap = result.get('word_cap') or {}
        if cap.get('over_count'):
            info('Kelime tavanını (' + str(cap['cap']) + ') aşan not (bilgi): ' + named_rows(
                [plain_text(entry['file']) + ' (' + str(entry['words']) + ' kelime)' for entry in cap.get('over') or []],
                cap['over_count'], cap.get('over_private_count')) + '.')
        promo = result.get('promotion') or {}
        if promo.get('hot'):
            info('Sıcak klasörler (son ' + str(promo.get('window_days', 30)) + ' gün dokunma): ' +
                         ', '.join(plain_text(entry['folder']) + ' (' + str(entry['touches']) + ')' for entry in promo['hot'][:3]))
        if promo.get('cold'):
            info('Soğuk klasörler (terfi kararı sizin): ' +
                         ', '.join(plain_text(entry['folder']) + ' (' + str(entry['days_quiet']) + ' gün)' for entry in promo['cold'][:3]))
        waiting = [entry for entry in (result.get('inbox') or {}).get('folders') or []
                   if entry.get('attention') or entry.get('error')]
        if waiting:
            (show if any(entry.get('error') for entry in waiting) else info)(
                'Gelen kutusunda bekleyen (bilgi, işleme kararı sizin): ' + ', '.join(
                plain_text(entry['folder']) + (' (okunamadı: ' + plain_text(entry['error']) + ')' if entry.get('error') else
                                               ' (' + str(entry['notes']) + ' not, en eskisi ' + str(entry['oldest_days']) + ' gün)')
                for entry in waiting[:3]) + (' ve ' + str(len(waiting) - 3) + ' klasör daha' if len(waiting) > 3 else '') + '.')
        parallel = result.get('parallel_sessions') or {}
        if parallel.get('enabled'):
            info('Paralel oturum bildirimi: açık (son 45 dakikada etkin ' + str(parallel.get('active', 0)) + ' oturum işareti)')
        elif parallel.get('valid') is False:
            lines.append('parallel-sessions.json geçersiz; paralel oturum bildirimi kapalı sayılıyor, dosyayı kontrol edin.')
        dedupe = result.get('context_dedupe') or {}
        if dedupe.get('enabled'):
            info('Oturum içi tekrar önleme: açık (' + str(dedupe.get('sessions', 0)) + ' oturum defteri)')
        elif dedupe.get('valid') is False:
            lines.append('context-dedupe.json geçersiz; oturum içi tekrar önleme kapalı sayılıyor, dosyayı kontrol edin.')
        usage = result.get('note_usage') or {}
        if isinstance(usage, dict) and usage.get('tracked', 0) > 0:
            totals = usage.get('feedback_totals', {})
            info(f"Not kullanım takibi: {usage['tracked']} kayıt, {usage.get('dead_weight_count', 0)} hiç kullanılmayan not, "
                         f"geri bildirim [faydalı: {totals.get('ok', 0)}, yanlış: {totals.get('wrong', 0)}, eskimiş: {totals.get('stale', 0)}]")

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
            (show if _queue_needs_action(queue) else info)('Çevrimdışı işlem kuyruğu: ' + _on(queue.get('enabled')) +
                         (' (kuyruk dosyası okunamadı)' if queue.get('status') == 'invalid' else
                          ' (' + str(queue.get('pending_count', 0)) + ' bekleyen, ' + str(queue.get('conflict_count', 0)) +
                          ' çakışma, ' + str(queue.get('failed_count', 0)) + ' başarısız)') +
                         ''.join('; ' + step for step in steps))
        devices = result.get('devices') or {}
        if devices.get('valid') is False:
            lines.append('devices.json geçersiz; çoklu cihaz düzeni kapalı sayılıyor, dosyayı kontrol edin.')
        elif devices.get('enabled'):
            info('Çoklu cihaz: ' + plain_text(devices.get('level')) +
                         (' / ' + plain_text(devices['phone_sync']) if devices.get('phone_sync') else ''))
            if _positive(devices.get('stash_count')):
                lines.append('Çoklu cihaz uyarısı: Git stash içinde bekleyen ' + str(devices['stash_count']) +
                             ' kayıt var; senkron veya sıkıştırma öncesi `git stash list` ile kontrol edin.')
            gitattrs = _part(devices, 'gitattributes')
            if gitattrs.get('archive_union_conflict'):
                lines.append('Çoklu cihaz uyarısı: .gitattributes içinde `**/Arşiv/*.md merge=union` kuralı var; '
                             'arşiv kapanışlarını bozabileceği için `**/Arşiv/*.md -text` kullanın '
                             '(bkz. ' + DOCS_URL + 'MULTI-MACHINE.md).')
            if _gitattributes_incomplete(gitattrs):
                if gitattrs.get('unavailable'):
                    lines.append('Çoklu cihaz uyarısı: .gitattributes okunamadı. Erişim iznini ve dosyanın '
                                 'en fazla 1 MiB boyutunda normal bir dosya olduğunu kontrol edin.')
                elif not gitattrs.get('exists'):
                    lines.append('Çoklu cihaz uyarısı: .gitattributes dosyası eksik; önerilen kuralları ekleyin '
                                 '(receipts/** -text, **/Arşiv/*.md -text ve Last-Session.md, Journal.md, '
                                 'Kararlar.md için merge=union; bkz. ' + DOCS_URL + 'MULTI-MACHINE.md).')
                else:
                    missing = [rule for key, rule in (('receipts_no_text', 'receipts/** -text'),
                                                      ('archive_no_text', '**/Arşiv/*.md -text')) if not gitattrs.get(key)]
                    lines.append('Çoklu cihaz uyarısı: .gitattributes içinde eksik kurallar var (' +
                                 _names(missing + list(gitattrs.get('missing_union_rules') or [])) +
                                 '); önerilen kuralları ekleyin (bkz. ' + DOCS_URL + 'MULTI-MACHINE.md).')
        index_scope = result.get('index_exclusions') or {}
        broken = index_scope.get('error') or index_scope.get('status') == 'unavailable'
        (show if broken else info)(*index_exclusion_lines(index_scope))
        for key, found, advice in (
                ('vendored_hint', 'İndeks kapsamı (bilgi): başka projelerin kod kopyası gibi görünen klasörlerde ',
                 'Sizin notunuz değilse indeks dışında tutun: '),
                ('archive_hint', 'Arşiv kapsamı (bilgi): arşiv klasörlerinde emekli edilmemiş (canlı sayılan) ',
                 'Bağlamdan uzak tutmak için notlara "status: archived" yazın veya klasörü indeks dışında tutun: ')):
            hint = index_scope.get(key) or {}
            if hint.get('notes'):
                dirs = hint.get('dirs') or []
                lines.append(found + str(hint['notes']) + ' not indeksli (' +
                             ', '.join(plain_text(entry['dir']) + ': ' + str(entry['notes']) for entry in dirs[:3]) +
                             (' ve başka klasörler' if len(dirs) > 3 or hint.get('truncated') else '') + '). ' + advice +
                             py_cmd + ' beyin.py preferences ' + index_exclude_arguments(hint.get('names') or []))
        lines += sensitive_review_lines(index_scope, py_cmd)
        lines += state_location_lines(result.get('state_location'))
        lines += receipt_line_endings_lines(result.get('receipt_line_endings'))
        backup = result.get('backup') or {}
        if backup.get('status') == 'remote_configured':
            info('Yedek (bilgi): Git uzak adresi ayarlı; güncel ve geri yüklenebilir ikinci kopya doğrulanmadı. ' + DOCS_URL + 'BACKUP.md')
        elif backup:
            info('Yedek (bilgi): Bu kasanın ikinci kopyası doğrulanamadı; başka yolla aldığınız yedek burada görünmez. Disk arızasına karşı ayrı bir kopya tutun. Nasıl yapılır: ' + DOCS_URL + 'BACKUP.md')

        paths = result.get('hook_paths') or {}
        for row in paths.get('missing') or []:
            part = 'hooks/' + _HOOK_FILE_CLIENTS.get(row['file'], '')
            lines.append("Beyin'in kanca (hook) kaydı silinmiş: " + plain_text(row['file']) + ' (' +
                         plain_text(', '.join(row['events'])) + '). Hafıza bu istemcide o olaylarda çalışmaz. Geri eklemek için: ' +
                         py_cmd + ' beyin.py hook-reconcile. Bilerek kaldırdıysanız kasadaki .beyin-parts.json dosyasının "parts" bölümünde ' +
                         part + ' için "off", kendi kancanız Beyin\'i çağırıyorsa "replaced" yazın.')
        unread = [row['file'] for row in paths.get('stale') or [] if row.get('reason') == 'unreadable']
        if unread:
            lines.append('Kanca (hook) dosyası okunamadı: ' + _names(unread) + '. İçindeki yazım hatasını ya da erişim iznini '
                         'düzeltin; o zamana kadar bu istemcide hafıza çalışmaz.')
        moved = len(paths.get('stale') or []) - len(unread)
        if paths.get('status') == 'stale' and (moved or not (unread or paths.get('missing'))):
            lines.append('Kanca (hook) yolları başka bir kuruluma işaret ediyor (' + str(moved) + ' eski yol). ' +
                         'Güncellemek için: ' + py_cmd + ' beyin.py hook-reconcile' +
                         ('. Aynı kasa klasörünü iki işletim sistemi kullanıyorsa önce okuyun: ' + DOCS_URL + 'MULTI-MACHINE.md'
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
                             '. Yeni kasa içinden, Kapı ile kurduysanız ' + py_cmd + ' beyin.py kapi kur çalıştırın, proje köküyle '
                             'kurduysanız önceki --project-root, --event ve --context-chars seçimlerini koruyarak '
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
            lines.append('Git makineye özel kurulum dosyalarını izliyor (bilgi): ' + _names(tracked.get('tracked', [])) +
                         '. Her makinenin kendi yedeğini koruyarak bu rehberi inceleyin, otomatik değişiklik yapılmadı: ' +
                         DOCS_URL + 'MULTI-MACHINE.md')
        elif tracked.get('status') == 'unavailable':
            lines.append('Git kontrolü (bilgi): ' + {
                'sparse_checkout_or_index': 'Kısmi Git çalışma alanı olduğu için kurulum dosyaları denetlenemedi; sorun yaşıyorsanız Git ayarlarını kontrol edin.',
                'git_timeout': 'Git zamanında yanıt vermediği için kurulum dosyaları denetlenemedi; daha sonra tekrar deneyin.',
            }.get(tracked.get('reason'), 'Git bilgisi okunamadığı için kurulum dosyaları denetlenemedi; sorun yaşıyorsanız Git durumunu kontrol edin.'))
        scopes = result.get('project_scopes') or {}
        if scopes.get('status') == 'error' and scopes.get('error'):
            lines.append('Proje kapsamları (.beyin-projects.json) geçersiz: ' + plain_text(scopes['error']) +
                         '. Dosyayı düzeltin.')
        elif scopes.get('status') in ('error', 'warning'):
            # Entry-level problems: name each entry instead of a bare "hata" (#419).
            details = [title + ': ' + _names(scopes[key]) for key, title in (
                ('missing_folders', 'kasada bulunamayan klasörler'),
                ('duplicate_folders', 'birden fazla projeye atanan klasörler'),
                ('invalid_entries', 'geçersiz girdiler')) if scopes.get(key)]
            if scopes.get('duplicate_folders') or scopes.get('invalid_entries'):
                details.append('bu girdiler atlanıyor, adlandırdıkları kasa klasörleri hiçbir projeye açılmıyor' +
                               (' ve shared_unscoped düzeltilene kadar kapalı' if scopes.get('shared_unscoped') else ''))
            lines.append('Proje kapsamları (.beyin-projects.json) dikkat gerektiriyor: ' + '; '.join(details) +
                         '. Düzenlemek veya temizlemek için: ' + py_cmd + ' beyin.py project-scope prune')
        if attention_count > 0:
            info('Ajanınıza "beyin doktor" diyerek ayrıntıyı inceletebilirsiniz.')
        updates = update_lines(result.get('updates', {}))
        lines += updates
        quiet.update(row for row in updates if not row.startswith(('Yeni sürüm: ', 'Güncellemek için: ', 'Tamamlanmamış ')))
        if brief and 'project_rule_diagnosis' not in result:  # doctor --query asked for that part
            lines = [line for line in lines if line not in quiet]
            if attention_count or len(lines) > len(opening):
                lines.append('Tüm ayrıntılar için: ' + py_cmd + ' beyin.py doctor --human')
        return '\n'.join(lines)
    if command == 'context':
        records = result.get('records', [])
        message = '\n\n'.join(plain_text(r.get('source', '')) + '\n' + terminal_text(r.get('text', ''))
                                for r in records) or 'Eşleşen not bulunamadı. Daha az sözcükle ya da notun başlığıyla yeniden arayın.'
        for note in ('incomplete', 'hint'):
            if result.get(note):
                message += '\n' + plain_text(result[note])
    elif command == 'project-scope':
        action = result.get('action', 'list')
        if action == 'list':
            if status == 'absent':
                return 'Proje kapsamları (.beyin-projects.json) bulunamadı.'
            folders, missing = result.get('folders', {}), result.get('missing_folders', [])
            lines = ['Proje kapsamları (.beyin-projects.json):']
            lines += ['  ' + plain_text(folder) + ' -> ' + plain_text(project) + (' (kasada bulunamadı)' if folder in missing else '')
                      for folder, project in sorted(folders.items())]
            lines += ['  ' + plain_text(folder) + ' (kasada bulunamadı)' for folder in missing if folder not in folders]
            # A skipped entry is closed to every project until it is fixed.
            lines += ['  ' + plain_text(entry) + ' (atlandı)'
                      for entry in result.get('invalid_entries', []) + result.get('duplicate_folders', [])]
            shared = result.get('shared_unscoped')
            lines.append('  shared_unscoped: ' + (
                'kapalı (atlanan girdiler düzeltilene kadar)' if shared and result.get('shared_unscoped_effective') is False else _on(shared)))
            return '\n'.join(lines)
        elif action == 'add':
            # add is the only command that changes shared_unscoped (#607): show the saved value.
            return ('Klasör proje kapsamına eklendi: ' + plain_text(result.get('folder', '')) + ' -> ' +
                    plain_text(result.get('project', '')) +
                    '\n  shared_unscoped: ' + _on(result.get('shared_unscoped')))
        elif action == 'remove':
            return 'Klasör proje kapsamından çıkarıldı: ' + plain_text(result.get('folder', ''))
        elif action == 'prune':
            pruned = result.get('pruned', [])
            if not pruned:
                return 'Temizlenecek eksik klasör bulunmadı; tüm klasörler kasada mevcut.'
            invalid = result.get('pruned_invalid', [])
            if not invalid:
                return 'Kasada bulunmayan ' + str(len(pruned)) + ' klasör kapsamdan çıkarıldı: ' + _names(pruned)
            lines = [str(len(pruned)) + ' girdi kapsamdan çıkarıldı:']
            lines += ['  ' + plain_text(entry) + ' (geçersiz)' for entry in invalid]
            lines += ['  ' + plain_text(f) + ' (kasada bulunamadı)' for f in result.get('pruned_missing', [])]
            return '\n'.join(lines)
    elif command == 'bridge' and status in ('installed', 'uninstalled'):
        harness, installed = result.get('harness', 'bilinmiyor'), status == 'installed'
        done = ' kuruldu' if installed else ' kaldırıldı'

        def listed(title, key):
            lines.extend('  ' + title + ': ' + plain_text(item) for item in result.get(key) or [])

        if harness == 'openbot':
            lines = ['OpenBot çalışma alanı köprüsü' + done + ':']
            listed('Önceki AGENTS.md dosyasının tam yedeği', 'backup_files')
            listed('Ajan talimatı' if installed else 'Temizlenen talimat', 'agent_files')
            listed('Skill' if installed else 'Kaldırılan skill', 'skill_files')
            if not installed:
                return '\n'.join([*lines, '  Kaldırılan öğe sayısı: ' + str(result.get('removed_count', 0)),
                                  'Kullanıcıya ait talimat ve skill dosyaları korundu.'])
            if result.get('project_roots'):
                lines.append('  Kapsanan ajan alanları: ' + _names(result['project_roots']))
            listed('Uyarı', 'warnings')
            listed('Sağlayıcı köprüsü önerisi', 'recommended_commands')
            return '\n'.join(lines)
        lines = ['Global köprü' + done + ' (' + harness + '):']
        if result.get('hook_file'):
            lines.append('  Hook ayarı: ' + plain_text(result['hook_file']))
        if not installed:
            lines.append('  Kaldırılan köprü girdisi sayısı: ' + str(result.get('removed_count', 0)))
        elif result.get('gemini_md'):
            lines.append('  Genel yönerge: ' + plain_text(result['gemini_md']))
        if result.get('gemini_md_manual_cleanup'):
            lines.append('  GEMINI.md elle temizlenmeli: ' + plain_text(result['gemini_md_manual_cleanup']) +
                         ' (eşi olmayan köprü işareti ya da eski vault satırı; dosyaya dokunulmadı)')
        if not installed:
            return '\n'.join([*lines, 'Kullanıcıya ait diğer ayarlar korundu.'])
        if result.get('project_roots'):
            lines.append('  Kapsanan proje kökleri: ' + _names(result['project_roots']))
        lines.append('Başka bir kasaya ait köprü ezildi (' + plain_text(result['replaced_owner']) + '); .bak yedeği alındı.'
                     if result.get('replaced_owner') else 'Mevcut kullanıcı ayarları korundu; .bak yedeği alındı.')
        return '\n'.join(lines)
    else:
        message = ('\n'.join(sync_lines(result)) if command in ('sync', 'recover-views') and status else
                   'İşlem sonucu: ' + str(status or 'tamamlandı'))
        if command in ('sync', 'recover-views'):
            lines = [message]
            if result.get('recovered_views'):
                lines.append('Çakışan receipt görünümleri arşivlendi ve yeniden üretildi:')
                lines += ['  - ' + plain_text(item['source']) + ' -> ' + plain_text(item['archive']) for item in result['recovered_views']]
            lines += index_exclusion_lines(result.get('index_exclusions'), pruned=True)
            if command == 'sync':
                open_notes = _part(result, 'remote_only_notes')
                lines += (sync_copy_lines(result) + privacy_frontmatter_lines(result) +
                          remote_only_line(open_notes.get('count'), open_notes.get('sources') or ()))
            lines += supersedes_lines(result.get('supersedes_issues'), result.get('supersedes_issue_count'))
            lines += homepage_lines(result.get('workspace_homepages'), python_command())
            if command == 'sync' and isinstance(result.get('passages'), dict):
                lines += passage_cache_lines(result['passages'])
            message = '\n'.join(lines)
    if command == 'skill-sync' and status == 'off' and result.get('note'):
        message += '\n' + plain_text(result['note'])
    message = '\n'.join([message, *evidence_lines(result)])
    if command == 'receipt' and (result.get('learning') or {}).get('hint'):
        message += '\n' + plain_text(result['learning']['hint'])
    if result.get('view_conflicts'):
        message += ('\nReceipt görünümleri korundu: ' + _names(c['source'] for c in result['view_conflicts']) +
                    '. Kurtarma: beyin.py sync --recover-views')
    return message


_FROM_ENTRY = ('DOCS_URL', 'OUTSIDE_PARTS', '_BIDI_CONTROLS', '_names', '_part', 'plain_text', 'python_command',
               'terminal_text', 'turkish_to_ascii', 'update_lines')


def connect(entry):
    """This module with beyin.py's helpers. One that a beyin.py of another release lacks is a KeyError, before any text.

    Last in the file, so a file cut short has no connect."""
    globals().update({name: entry[name] for name in _FROM_ENTRY})
    return sys.modules[__name__]
