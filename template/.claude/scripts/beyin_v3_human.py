"""What a person reads after a command: the text of every result except update, rollback and recover.

beyin.py loads this only to print for a person; for an agent it prints JSON. The few helpers both files use are defined
there, and connect() takes them over."""
import json
import re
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


def _say(text, values=(), /, **more):
    """`text` with every {name} filled from `values`, each as one safe line and a list as its items.

    {name:default} is for a value that can be absent. {beyin} is the command a person types, {docs} the guide's address."""
    known = dict(values, **more, beyin=python_command() + ' beyin.py', docs=DOCS_URL)

    def fill(match):
        value = known[match[1]] if match[2] is None else known.get(match[1], match[2])
        return _names(value) if isinstance(value, list) else plain_text(value)
    return re.sub(r'\{(\w+)(?::([^{}]*))?\}', fill, text)


def _known_reason(reasons, reason):
    """The Turkish text of the first pattern in `reason`, with the names it caught; None when no pattern is."""
    for pattern, text in reasons:
        if match := re.search(pattern, reason, re.I | re.S):
            return _say(text, match.groupdict())


def _more(count, what):
    return f' ve {count} {what} daha' if count > 0 else ''


def _moment(seconds):
    from datetime import datetime
    return f'{datetime.fromtimestamp(seconds):%d.%m.%Y %H:%M}'


def _positive(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def calibration_line(result, provider):
    """Which answers of this provider may change results: only a measured model's (jev status)."""
    block, calibration = result.get(provider) or {}, result.get('calibration')
    router = provider == 'openrouter'
    measured = (ascii_text(block.get('measured_model')) if router else
                ', '.join(map(ascii_text, block.get('measured_models') or [])) or ('?' if provider == 'google' else 'yok'))
    text = {
        ('openrouter', 'measured'): 'OpenRouter: puanlar yalnız ölçülen model ({measured}) cevap verdiğinde sonucu değiştirir.',
        ('openrouter', 'checked_per_answer'):
            'OpenRouter modeli {model} başka bir sürüme geçebilir: puanlar yalnız cevabı {measured} verdiğinde uygulanır; '
            'başka modelin cevabı gölge moddaki gibi yalnız kaydedilir.',
        ('google', 'measured'): 'Google (Gemini Decisions): eşikler {model} üzerinde ölçüldü. Cevap modeli bildirmez; '
                                'önce kendi notlarında gölge modla bak.',
        ('openai', 'checked_per_answer'):
            'OpenAI (Decisions): puanlar yalnız ölçülen modelin ({measured}) cevaplarında sonucu değiştirir.',
    }.get((provider, calibration), '{name} modeli {model} ölçülmedi: puanları {always}gölge moddaki gibi yalnız kaydedilir, '
                                   'sonuçları değiştirmez. Ölçülen model{plural}: {measured}.')
    return _say(text, model=ascii_text(block.get('model')), measured=measured, plural='' if router else 'ler',
                name={'openrouter': 'OpenRouter', 'google': 'Google', 'openai': 'OpenAI'}[provider],
                always='jev on iken de ' if provider == 'openai' else '')


def jev_lines(result):
    """Shared by the jev command and the doctor summary; reads only reported fields."""
    lines = []
    provider, used = result.get('provider'), result.get('mode', 'off') != 'off'
    laya = provider == 'laya'
    if result.get('automatic_model_calls'):
        lines.append(_say('Otomatik bağlam açık: her turda istemin ve en fazla 8 aday iç ya da kamu notunun başlığı ile'
                          ' sorguya göre notun herhangi bir bölümünden seçilen en fazla 600 karakterlik pasaj görünümü {receiver}'
                          ' gider. Özel notlar gönderilmez.', receiver='yerel Laya sunucusuna' if laya else 'sağlayıcıya'))
        if result.get('context_mode_notice'):
            lines.append(_say("Uyarı: otomatik bağlam yalnız 'context_mode: turn' ile çalışır; şu anki ayar '{mode}' "
                              '(etkinleştirmek için: beyin.py preferences --context-mode turn).',
                              mode=ascii_text(result.get('context_mode'))))
        if laya and not result.get('auto_context_applied'):
            lines.append('Laya yalnız gölge modda çalışır: otomatik bağlam puanları yalnız kaydedilir, bağlamı değiştirmez.')
    if laya:
        if result.get('mode_refused') == 'laya_shadow_only':
            lines.append('jev.json açık mod istiyor ama Laya yalnız gölge modda çalışır; sonuçlar değişmez.'
                         ' Açık mod için: jev on --provider typesafe.')
        if used:
            lines.append(_say('Laya yerel sunucusu: {url}; LAYA_HOST=127.0.0.1 ile başlat. Puanlar ölçüm için kaydedilir, '
                              'sonuçları değiştirmez.', url=ascii_text(_part(result, 'laya').get('base_url'))))
    elif used and not result.get('key_present'):
        lines.append(ascii_text(result.get('key_variable') or 'TYPESAFE_API_KEY') + ' yok: çağrılar yerel sonuca düşer.')
    if missing := _part(result, 'vercel').get('missing'):
        lines.append(_say('Vercel için eksik ya da kullanılamaz: {missing}. VERCEL_API_KEY ve VERCEL_BASE_URL birlikte '
                          'verilmeden istek gönderilmez.', missing=ascii_text(', '.join(missing))))
    if used and provider in ('openrouter', 'google', 'openai'):
        lines.append(calibration_line(result, provider))
    elif used and not laya and result.get('calibration_notice'):
        lines.append('Model ölçülmedi: puanlar jev on iken de yalnız kaydedilir, sonuçları değiştirmez.')
    policy = _part(result, 'remote_policy')
    if policy.get('status') == 'error':
        lines.append(_say('Uzak paylaşım kuralı (.beyin-remote.json) geçersiz: {error:?}. Düzeltilene kadar Jev isteği '
                          'yapılmaz.', policy))
    elif policy.get('status') == 'ok':
        folders, files, no_folders, no_files = (len(policy.get(key) or []) for key in (
            'local_only_folders', 'local_only_files', 'missing_folders', 'missing_files'))
        missing = no_folders + no_files  # mistyped entries
        lines.append(_say('Yalnız yerelde kalan (.beyin-remote.json): {folders} klasör, {files} dosya{missing}.', folders=folders,
                          files=files, missing=f'; bulunamayan: {missing}' if missing else ''))
    server = _part(result, 'server')
    if server.get('checked'):
        if not server.get('reachable'):
            lines.append('Laya sunucusuna ulaşılamadı: çağrılar yerel sonuca düşer.')
        elif server.get('pinned_model_loaded'):
            lines.append('Laya sunucusu hazır (' + ascii_text(server.get('device')) + ').')
        else:
            lines.append('Laya sunucusu cevap veriyor ama sabitlenen model yüklü değil.')
    elif server.get('reason') == 'not_applicable':
        lines.append('--check yalnız laya sağlayıcısında sunucuyu yoklar.')
    return lines


def ascii_text(value):
    """Human lines stay ASCII even if a field ever carries something else; ESC/BEL become '?'."""
    text = str(value if value is not None else '?').encode('ascii', 'replace').decode('ascii')
    return ''.join('?' if unicodedata.category(ch) == 'Cc' else ch for ch in text)


_STATE_LOCATION = (
    ('note_folder_refused', 'bu istemci kasadaki .beyin-note-write klasörünü açamıyor; not yazma komutları burada'
     ' çalışmaz. Klasör yalnız sizin hesabınıza açık oluşturulur, sandbox içindeki istemci bu erişimi'
     ' almayabilir. İzinleri genişletmeyin; komutu sandbox dışında ya da normal bir terminalde çalıştırın.'),
    ('journal_folder_refused', 'bu istemci state içindeki markdown-journal klasörünü açamıyor. note-create,'
     ' task-create, task-update, receipt, observation approve ve checkpoint içindeki makbuz burada yazılamaz;'
     ' sync çalışır ama yarım kalmış bir yazmayı tamamlayamaz. İzinleri genişletmeyin; komutu sandbox dışında ya da normal bir terminalde çalıştırın.'),
    ('state_split', 'bu kasa için paket yönlendirmesinin iki tarafında da kurulu bir state klasörü var'
     ' ({sibling_state_roots:}). Oturumun hangi yarıyı okuduğu paket içinde çalışıp çalışmamasına bağlı;'
     ' güncel olanı seçip taşıyın: {docs}UPDATE.md'),
    ('pinned_in_package_container', 'sabitlenmiş state klasörü MSIX paket kapsayıcısının (Packages\\...\\LocalCache) içinde;'
     ' paket sıfırlanır ya da başka kimlikle kurulursa bu yol kaybolur. Taşıma: {docs}UPDATE.md'),
    ('pin_resolves_elsewhere', 'sabitlenmiş yol bu süreçte başka bir dizine çözümleniyor ({pinned_resolves_here_to:?}).'
     ' doctor komutunu paket içinden ve dışından çalıştırıp karşılaştırın.'),
    ('pinned_state_not_absolute', '.beyin-runtime.json içindeki state yolu bu makinede mutlak bir yol değil; başka bir'
     ' işletim sisteminden eşitlenmiş olabilir. beyin.py bu makinenin varsayılan state klasörünü'
     ' kullanıyor. Kurulum dosyaları makineye özeldir, eşitlemeyin: {docs}MULTI-MACHINE.md'),
    ('foreign_default_state', '.beyin-runtime.json içindeki state yolu başka bir kullanıcının ya da bilgisayarın varsayılan'
     ' klasörü; kasa oradan eşitlenmiş ya da taşınmış olabilir. beyin.py bu makinenin varsayılan state klasörünü'
     ' kullanıyor. Kurulum dosyaları makineye özeldir, eşitlemeyin: {docs}MULTI-MACHINE.md'),
    ('not_installed', 'bu makinenin state klasöründe kurulum kaydı yok. Kasayı buraya taşıdıysanız ya da state klasörü'
     ' silindiyse kurulumu bu makinede yenileyin; aynı klasörü iki işletim sistemi açıyorsa kurmayın: {docs}MULTI-MACHINE.md'),
    ('pinned_state_empty', 'sabitlenmiş state klasöründe kurulum bulunamadı. Klasör taşındıysa kurucuyu yeni'
     ' --state ile yeniden çalıştırın.'),
    ('effective_state_differs', 'bu çalışma sabitlenmiş konum yerine başka bir state klasörünü okuyor.'))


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
    # docs/v3/UPDATE.md step 7 tells users to look for this prefix
    return ['State konumu (bilgi): ' + _say(text, location) for code, text in _STATE_LOCATION if code in codes]


def receipt_line_endings_lines(report):
    """Doctor line for the receipt line-ending warning (#205); information only, never a status."""
    if isinstance(report, dict) and report.get('status') == 'warning':
        return [_say('Oturum kaydı satır sonu (bilgi): core.autocrlf=true ve receipts/ sabitlenmemiş; başka makineden gelen '
                     'oturum kayıtları CRLF ile çıkıp çakışma hatasına yol açabilir. .gitattributes dosyasına "receipts/** '
                     '-text" ekleyin: {docs}MULTI-MACHINE.md')]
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
    copies = result.get('sync_copy_candidates') or []
    lines = [_say('Olası senkron kopyası: {source:?} / {original:?}' +
                  {True: ' (içerik aynı)', False: ' (içerik farklı)'}.get(copy.get('same_content'), '') +
                  '. İkisi de indekste; gerçek bir notsa adını değiştir, kopyaysa ' +
                  ('birini sil.' if copy.get('same_content') is True else
                   'iki sürümü asıl notta birleştir, sonra kopyayı kasanın dışına taşı.'), copy) for copy in copies]
    extra = (result.get('sync_copy_candidate_count') or 0) - len(copies)
    return lines + [f'+{extra} olası kopya daha; ayrıntı için --json.'] * (extra > 0)


def passage_cache_lines(passages):
    """The sync --passages line: whether prompt-context jobs now find a complete cache."""
    status = passages.get('status')
    return [_say({'complete': 'Pasaj önbelleği hazır: {records:0} kayıt, {seconds:0} sn.',
                  'pending': 'Pasaj önbelleği tamamlanamadı: durum klasörüne yazılamıyor, başka bir süreç onu kullanıyor ya da '
                             'bir güncelleme yarım kalmış. Biraz sonra yeniden dene.'}.get(
                                 status, 'Pasaj önbelleği kurulamadı: {error}.'), {'error': status, **passages})]


_PRIVACY_REASONS = (
    (r"^'(?P<a>.+)' does not keep this note private - ",
     "'{a}' alanı bu notu gizlemiyor. Gizlemek için üst bilgiye visibility: private yazın"),
    (r"^the header starts below an empty line, ",
     'üst bilgi boş bir satırın altında başladığı için notu gizlemiyor. İlk --- satırının üstündeki boş satırları silin'),
    (r"^a visibility line outside the header does not keep ",
     'visibility satırı üst bilginin dışında kaldığı için notu gizlemiyor. Notun en üstüne, iki --- satırının arasına '
     'visibility: private yazın'),
    (r"^privacy frontmatter alias '(?P<a>.+)' is non-standard; ",
     "'{a}' standart alan değil; not özel sayıldı. Yerine visibility: private yazın"),
    (r"^privacy tag '(?P<a>.+)' in '(?P<b>.+)' is not a visibility gate by itself; ",
     "'{b}' içindeki '{a}' etiketi yüzünden not özel sayıldı. visibility: private satırını da ekleyin"),
    (r"^conflicting visibility keys \((?P<a>.+)\); ",
     'birbiriyle çelişen görünürlük alanları var ({a}); not özel sayıldı. Yalnız visibility: private kalsın'),
    (r"^duplicate visibility keys \((?P<a>.+)\); using 'visibility: (?P<b>\w+)' ",
     'görünürlük alanı birden çok kez yazılmış ({a}); visibility: {b} geçerli. Tek satır bırakın'),
    (r"^non-standard visibility spelling '(?P<a>.+)'; reading it as 'visibility: (?P<b>\w+)' ",
     "'{a}' yazımı visibility: {b} diye okundu. Küçük harfle visibility: {b} yazın"),
    (r"^non-standard '(?P<a>\w+)' spelling \((?P<b>.+)\); a restricting value wins ",
     '{a} alanı standart dışı yazılmış ({b}); kısıtlayan değer geçerli. Küçük harfle tek bir {a} bırakın'),
    (r"^non-standard trust marker '(?P<a>.+)'; ",
     "'{a}' yazımı güvenilmeyen kaynak sayıldı. trust: untrusted yazın"),
)


def privacy_reason_text(reason):
    """One sync privacy warning in plain Turkish; a text this release does not know stays as it is."""
    return _known_reason(_PRIVACY_REASONS, str(reason or '')) or plain_text(reason)


REMOTE_ONLY_TEXT = ('Bu işaret notu, metni dışarı gönderen isteğe bağlı parçalardan (Jev, web köprüsü gibi) saklar; '
                    'kullandığınız AI istemcisi (Claude, Codex) notu yine görür. '
                    'Ondan da gizlemek için üst bilgiye visibility: private yazın.')


def remote_only_line(count, sources=()):
    """Notes marked against remote sending that the AI client still reads; [] when there is none."""
    if not _positive(count):
        return []
    named = f' ({_names(sources)}{_more(count - len(sources), "not")})' if sources else ''
    return [_say('Uzak gönderim (bilgi): {count} notta remote_allowed: false ya da sensitivity: sensitive gibi bir işaret '
                 'var ama visibility: private yok{named}. ', count=count, named=named) + REMOTE_ONLY_TEXT]


def privacy_summary_lines(result):
    """Doctor's one line about what stays out: how many notes are private, which folders are never searched."""
    privacy = _part(result, 'privacy')
    folders = privacy.get('unsearched_folders') or _part(result, 'boundary').get('sensitive_excluded') or []
    deeper = privacy.get('unsearched_subfolder_count') or 0  # counted, never named: the path can be the secret
    private = privacy.get('private_notes')
    parts = [f'{private} not'] if private or (folders or deeper) and private == 0 else []
    if folders or deeper:
        names = [_names([*folders[:5], *[f'{len(folders) - 5} klasör daha'] * (len(folders) > 5)])] * bool(folders)
        parts.append('aranmayan klasörler: ' + ' ve '.join(names + [f'{deeper} alt klasör'] * bool(deeper)))
    return ['Özel: ' + ', '.join(parts) + ' (bilgi).' + (
        ' Bu klasörlerin adı yerleşik gizlilik süzgecine takılıyor; içlerindeki notlar aranmaz ve hatırlanmaz. Not başka bir '
        'klasöre taşınırsa ya da klasörün adı değişirse aranır.' if folders or deeper else '')] if parts else []


def privacy_frontmatter_lines(result):
    """Sync lines for non-standard privacy frontmatter warnings (#963)."""
    items = [w for w in result.get('warnings') or []
             if isinstance(w, dict) and w.get('kind') == 'privacy_frontmatter']
    # A note that asks to be hidden and is open comes first, and every one of them is named: doctor sends
    # the user here for those names.
    is_open = lambda w: 'does not keep this note private' in str(w.get('reason'))
    items.sort(key=is_open, reverse=True)
    shown = max(5, sum(map(is_open, items)))
    lines = [_say('Gizlilik uyarısı ({source:?}): {text}.', warning, text=privacy_reason_text(warning.get('reason')))
             for warning in items[:shown]]
    return lines + [f'+{len(items) - shown} gizlilik uyarısı daha; ayrıntı için --json.'] * (len(items) > shown)


def named_rows(names, count, private):
    """The first three names of a doctor list; private notes are counted, never named."""
    names, private = names[:3], private or 0
    return ', '.join(names + [f'{private} özel not'] * bool(private)) + _more(count - private - len(names), 'tane')


def supersedes_lines(issues, count, private=0):
    """Present existing sync/doctor findings only; do not guess or remember a target."""
    issues, private = issues or [], private or 0
    count = max(count or 0, len(issues))
    if not count:
        return []

    reasons = {'ambiguous supersedes reference': 'birden fazla notla eşleşiyor',
               'unresolved supersedes reference': 'hedef bulunamadı',
               'supersedes reference points to the note itself': 'notun kendisine işaret ediyor',
               'supersedes reference is part of a cycle': 'döngünün parçası'}
    lines = [f'Supersedes uyarısı: {count} referans şu anda hiçbir notu emekli etmiyor; '
             'daha önce emekli edilen notlar yeniden bağlama girebilir.']
    for issue in issues[:3]:
        source, value, reason = (_clipped(text, 160) for text in (
            issue.get('source'), issue.get('value'), reasons.get(issue.get('reason'), issue.get('reason'))))
        lines.append(f'  - {source} -> {value} ({reason})')
    if private:
        lines.append(f'  - {private} referans özel notlarda; o notların adını sync yazar.')
    more = count - private - min(3, len(issues))
    if more > 0:
        lines.append(f'+{more} referans daha.')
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


def homepage_lines(report):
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
        reason = str(row.get('reason') or '')
        if reason == 'invalid_value':
            reason = 'an empty fact cannot be filled' if row.get('source_value') is None else 'keep the selected fact scalar type'
        lines.append(_say(
            ('Ana sayfa {homepage}' if row.get('homepage') else 'Ana sayfalar') + (', {name}' if row.get('field') else '') + ': ' +
            {'choose_value': 'sayfada {here}, esas notta {there} yazıyor{note}. Doğru olanı ötekine de yazın.',
             'read_only_field': 'bu sayfada salt okunur; yazılan {here} esas nota işlenmedi, orada {there} var{note}. '
                                'Sayfadaki değişikliği geri alın, değeri esas notta değiştirin.'}.get(reason, '{why}{note}.'),
            row, name=shown(str(row.get('field')).removeprefix('facts.')), here=shown(row.get('homepage_value')),
            there=shown(row.get('source_value')), note=_say(' (esas not: {source})', row) if row.get('source') else '',
            why=next((text for start, text in _HOMEPAGE_REASONS if reason.startswith(start)), reason)))
    if len(named) > 5:
        lines.append(f'+{len(named) - 5} ana sayfa satırı daha; ayrıntı için --json.')
    if len(named) < len(rows):
        lines.append(_say('Özel bir ana sayfadaki değer esas notla eşitlenemedi; sayfayı ve değeri görmek için: {beyin} sync'))
    if named:
        lines.append(_say('Düzelttikten sonra çalıştırın: {beyin} sync'))
    return lines


def lint_lines(result):
    """Lint counts and the first findings; a withheld target is only counted, never named."""
    lines = [_say('Bağlantı denetimi: {scanned_files_count} not ve {total_links_count} bağlantı tarandı; {broken_links_count} '
                  'kırık, {ambiguous_links_count} belirsiz bağlantı, {orphan_count} yetim not' +
                  (' (liste için --json).' if result['orphan_count'] else '.') +
                  (' Taranmayan (gizli, arşiv, emekli, çok büyük ya da ön bilgisi bozuk) notlara giden '
                   '{withheld_targets_count} bağlantı kırık sayılmadı.' if result['withheld_targets_count'] else ''), result)]
    for key, title in (('broken_links', 'Kırık bağlantılar (not, başlık ya da ek bulunamadı):'),
                       ('ambiguous_links', 'Belirsiz bağlantılar (birden çok nota uyuyor):')):
        shown = result[key][:5]
        if shown:
            lines.append(title)
        for link in shown:
            # The link as written: a missing heading is not visible in the target alone.
            lines.append(_say('  {source}:{line} -> {written}' + (' ({candidate_count} aday)' if 'candidate_count' in link else ''),
                              link, written=link.get('raw') or link['target']))
        more = result[key + '_count'] - len(shown)
        if more > 0:
            lines.append(f'+{more} tane daha; ayrıntı için --json (en çok 100 kayıt), daraltmak için --folder.')
    return lines


def index_exclusion_lines(report, pruned=False):
    """Lines for the user's index exclusions (state/index.json, index-root.json); shared by doctor, sync and preferences."""
    if not isinstance(report, dict):
        return []
    if report.get('status') == 'unavailable':
        return [_say('İndeks kapsamı denetlenemedi ({error:unknown}); indeks dışlama ayarları ve klasör ipuçları '
                     'doğrulanamadı.', report)]
    lines, skipped = [], ' (bu taramada {pruned:0} klasör atlandı)' if pruned else ''
    for key, text in (('excluded_dirs', 'İndeks dışı klasör adları (sizin listeniz, her derinlikte): {excluded_dirs}'),
                      ('root_excluded_dirs', 'İndeks dışı kök klasör adları (yalnız vault kökünde): {root_excluded_dirs}')):
        if report.get(key):
            lines.append(_say(text + skipped + '.', report))
            skipped = ''  # one count for both lists
    error, root_error, root_kept = report.get('error'), report.get('root_error'), report.get('root_kept') or []
    if error == f'index-root.json: {root_error}':
        error = None
    for file, problem, folders, kept in (
            ('index.json', error, 'klasörler', [*(report.get('kept') or []), *(() if root_error else root_kept)]),
            ('index-root.json', root_error, 'kök klasörler', root_kept)):
        if problem:
            kept = [name for name in kept if isinstance(name, str)]
            lines.append(_say('{file} geçersiz ({problem}); listede okunabilen adlar' +
                              (' ve son taramanın dışarıda tuttuğu {folders} ({kept})' if kept else '') +
                              ' indeks dışında kalmaya devam ediyor. Dosyayı düzeltin ya da silin.',
                              file=file, problem=problem, folders=folders, kept=kept))
    return lines


def index_exclude_arguments(names, windows=None):
    """`--index-exclude-dir=NAME` arguments that pass every name exactly as it is when pasted.

    Shlex quoting for POSIX shells, single quotes with every kind of single quote doubled for PowerShell.
    "=" keeps a leading dash from being an option. A name index.json cannot hold is left out."""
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
    shown = ', '.join(plain_text(entry['dir']) + (_say(' ({notes} not)', entry) if entry.get('notes') else '')
                      for entry in dirs[:5])
    arguments = index_exclude_arguments([entry['dir'] for entry in dirs])
    line = ('Gizlilik (bilgi): adı özel ya da finansal içerik gibi görünen bu üst klasörler indekslenir: ' + shown +
            (' ve başka klasörler' if len(dirs) > 5 or review.get('truncated') else '') + '.')
    if arguments:
        line += (_say(' Aramada ve bağlamda görünmesini istemiyorsanız indeks dışında tutun: {beyin} preferences {arguments}, '
                      'ardından {beyin} sync', arguments=arguments))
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
        return _say(' (tam metin arşive yedeklendi: {archive:?}); dosyayı sınır içinde yeniden yaz.', entry)
    if entry.get('backup') == 'planned':
        return '; önce --dry-run olmadan çalıştır, tam metin arşive yedeklenir; sonra dosyayı sınır içinde yeniden yaz.'
    return '; dosyayı sınır içinde yeniden yaz.'


def clipped_rules_lines(entry, budget, source=''):
    """Doctor lines for a Kurallar.md the opening cuts: the main one, or a project's when source names it."""
    texts = [('Proje Kurallar.md açılışta kırpılıyor: {source} {chars} karakter; Claude Code proje açılışı' if source else
              'Kurallar.md açılışta kırpılıyor: kural metni {chars} karakter; Claude Code açılışı') +
             ' bu ayarlarla ({budget} karakter) en fazla {share} karakterini tam gösterir' +
             (' (gerekçeler de çıkarıldı)' if entry.get('reasons_omitted') else '') +
             ('. Eski tam metni proje klasöründeki ' if source else
              '. Oturuma özel bildirimler gerçek açılışta bu payı azaltabilir. Eski tam metni aynı klasördeki ') +
             'Kurallar-Detay.md notuna aynen kopyalayın. '
             'Kısa kuralda koşulu, istisnayı ve ayrıntıya bağlantıyı koruyun.']
    pinned, omitted = entry.get('pinned_omitted'), entry.get('omitted_rules')
    if omitted:
        texts.append('Gösterilmeyen ' + ('proje ' if source else '') + 'kural sıraları{where} {first}-{last} ({count}/{total}).')
        if not pinned:
            texts.append(('Bu projede açılışta' if source else 'Açılışta') +
                         ' gerekli birkaç maddeyi <!-- beyin:pin --> ile işaretleyebilirsiniz.')
    if pinned:
        texts.append('Sabitlenmiş (beyin:pin) {pinned_omitted} kural açılış payına sığmıyor{where} (bilgi): sabitlenenler '
                     'kural payının en fazla yarısını kullanır. İşareti en önemli birkaç maddeye indirin.')
    known = {**entry, **(omitted or {}), 'budget': budget, 'source': source, 'where': f' ({source})' if source else ''}
    return [_say(text, known) for text in texts]


def companion_opening_lines(opening):
    """Doctor lines for the companion opening report (#916, #932): a starved identity file is a warning the
    summary counts, a clipped Journal.md is information."""
    opening = opening if isinstance(opening, dict) else {}
    files, name = _part(opening, 'files'), opening.get('identity') or 'Core.md'
    identity, threads, journal = (_part(files, file) for file in (name, 'Threads.md', 'Journal.md'))
    known = {'source_chars': identity.get('share', 0), **identity, 'name': name, 'budget': opening.get('budget')}
    shown, whole = identity.get('source_chars'), identity.get('chars')
    lines = []
    if opening.get('status') == 'warn':
        # When it is omitted, the protected core exhausted the budget before the identity was considered.
        lines.append(_say(
            '{name} açılışa sığmıyor (uyarı): {chars:?} karakter; Claude Code açılışı ({budget} karakter) yalnız okuma işareti '
            'gösteriyor. Açılış payını önce Kurallar.md, Last-Session.md ve Threads.md alıyor; bunları kısaltın ya da açılış '
            'bütçesini (--companion-context-chars) gözden geçirin.' if identity.get('omitted') else
            '{name} açılışta çok kırpılıyor (uyarı): {chars:?} karakterin yalnız {source_chars} karakteri görünüyor (bütçe '
            '{budget} karakter). Açılış payını önce Kurallar.md, Last-Session.md ve Threads.md alıyor; bunları ya da dosyayı '
            'kısaltın veya açılış bütçesini gözden geçirin.', known))
    elif identity.get('clipped') and isinstance(shown, int) and isinstance(whole, int) and 2 * shown < whole:
        lines.append(_say('{name} açılışta yarıdan az görünüyor (bilgi): {chars} karakterin {source_chars} karakteri. Dosyayı '
                          'kısaltın ya da hep görünmesi gereken birkaç maddeyi <!-- beyin:pin --> ile işaretleyin.', known))
    if _positive(identity.get('pinned_omitted')):
        lines.append(_say('Sabitlenmiş (beyin:pin) {pinned_omitted} kimlik maddesi açılışa sığmıyor ({name}, bilgi): '
                          "sabitlenen kimlik maddeleri açılış bütçesinin en fazla %10'unu kullanır. İşaretli maddeyi "
                          'kısaltın, işareti en önemli birkaç maddeye indirin ya da açılış bütçesini '
                          '(--companion-context-chars) gözden geçirin.', known))
    if threads.get('longest_topic'):
        lines.append(_say('Threads.md açılışta kırpılıyor (bilgi): en uzun konu "{longest_topic}" ({longest_topic_chars:?} '
                          'karakter); açık konuların {chars:?} karakterinden {visible_chars:?} karakteri görünüyor.', threads))
    if journal.get('omitted'):
        lines.append(_say('Journal.md açılışa sığmıyor (bilgi): son giriş {chars:?} karakter; yalnız okuma işareti '
                          'gösteriliyor.', journal))
    elif journal.get('clipped') and journal.get('share', 0) < 100:
        lines.append(_say('Journal.md açılışta kırpılıyor (bilgi): son giriş {chars:?} karakterin yalnız {share:0} karakteri '
                          'görünüyor.', journal))
    return lines


def project_rule_match_text(match):
    """One matched, ambiguous or missing project of the doctor --query diagnosis."""
    status, fit = match.get('status'), {'fits': 'tam sığıyor', 'clipped': 'kırpılıyor',
                                        'no_room': 'yer kalmadığı için sığmıyor'}.get(match.get('rule_status'))
    return _say('{conflict_count:2} proje eşleşti; çakışma nedeniyle hiçbiri seçilmedi.' if status == 'ambiguous' else
                'eşleşen proje yok.' if status != 'matched' else
                '{project:?} eşleşti ({where}); {fit} ({share:0}/{chars:0} kr).' if fit else
                '{project:?} eşleşti, ancak kural dosyası erişilebilir veya güncel değil.',
                match, fit=fit, where=match.get('source') or '')


def project_rule_diagnosis_lines(diagnosis):
    """Plain Turkish read-only diagnosis lines for doctor --query (#1489)."""
    if not isinstance(diagnosis, dict) or not diagnosis:
        return []
    known = {**diagnosis, 'harness': diagnosis.get('harness') or 'claude', 'error': diagnosis.get('error') or 'bilinmeyen hata'}
    title = 'Proje kuralı sorgu teşhisi ({harness}, yalnız referans ölçüm'
    unmeasured = {
        'preferences_invalid': 'ayarlar geçersiz olduğu için ölçülemedi.',
        'context_off': 'bağlam modu kapalı olduğu için ölçülemedi.',
        'not_synced': 'kasa henüz eşitlenmediği için ölçülemedi; önce beyin.py sync çalıştırın.',
        'unavailable': 'tamamlanamadı ({error}).',
    }.get(diagnosis.get('status'))
    if unmeasured:
        return [_say(title + '): ' + unmeasured, known)]
    opening, turn = diagnosis.get('opening') or {}, diagnosis.get('turn') or {}
    known.update(opening_match=project_rule_match_text(opening), turn_match=project_rule_match_text(turn),
                 triggered_project=turn.get('triggered_project'))
    return [_say(text, known) for text in (
        title + '; gerçek istemci teslimatı kanıtı değildir):',
        '  - Açılış ({opening_budget:?} kr bütçe): ' + (
            'komutun çalıştığı klasör bir projeye ait değil; açılışta proje kuralı gelmez.'
            if opening.get('status') == 'no_active_project' else '{opening_match}'),
        '  - Bu istem ({turn_budget:?} kr bütçe): ' +
        ('süreklilik sorusu olduğu için açılış yolunu kullanır; ' if turn.get('path') == 'opening' else '') + {
            'not_triggered': 'tetiklenmedi; proje Kurallar.md dosyasında eşleşen "tetikler" alanı olmadığı için '
                             'proje kuralı otomatik eklenmez.',
            'context_mode_session': 'bağlam modu "session" olduğu için proje kuralı otomatik eklenmez.',
            'other_active_project': '{triggered_project} tetiklendi, ancak çalışma klasörü {active_project:?} projesine ait '
                                    'olduğu için kuralı eklenmez.'}.get(turn.get('status'), '{turn_match}'))]


def doctor_sync_status(result):
    if 'sync_status' in result:
        return result['sync_status']
    return _part(_part(result, 'hook-health.json'), 'sync').get('status')


def damaged_file_lines(result):
    """One doctor line per damaged settings or state file: which file, why, and the way out."""
    lines = []
    for item in result.get('damaged_files') or []:
        if isinstance(item, dict) and isinstance(item.get('file'), str):
            reason = str(item.get('reason') or 'bilinmeyen hata')
            lines.append(_say(('Okunamayan dosya: ' if reason.startswith('PermissionError') else 'Bozuk dosya: ') +
                              ('state klasöründeki ' if item.get('location') == 'state' else '') +
                              '{file} okunamadı ({why}). {way_out}', item, why=reason, way_out=item.get('repair') or ''))
    return lines


def parts_held_lines(result):
    """One doctor line per part .beyin-parts.json holds with a value this release cannot apply."""
    return [_say('Parça ayarı: .beyin-parts.json içinde {part} için bu sürümün bilmediği değer ({held}); parça değer "on" ya da '
                 '"off" olana kadar çalışmaz.', part=plain_text(entry['name'])[:60], held=plain_text(entry.get('value'))[:60])
            for entry in result.get('parts_held') or [] if isinstance(entry, dict) and isinstance(entry.get('name'), str)]


def missing_registration_lines(result):
    """One doctor line per client that worked here and whose hook registration is gone."""
    names = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity'}
    lines = []
    repairable = {row['file'] for row in _part(result, 'hook_paths').get('missing') or []}
    for row in result.get('hook_registrations_missing') or []:
        if not isinstance(row, dict) or row.get('client') not in names or row.get('file') in repairable:
            continue
        lines.append(_say(
            '{name} kanca (hook) kaydı silinmiş: {file:?}' + (
                ' yok; otomatik bağlam gelmeyebilir, oturumlar izlenmeyebilir. Geri getirmek için kasadaki sürümle aynı paketin '
                'kurucusunu (scripts/install_v3.py) aynı --vault ve --state ile çalıştırın. ' if row.get('reason') == 'deleted' else
                ' içinde Beyin kaydı yok; otomatik bağlam gelmeyebilir, oturumlar izlenmeyebilir. Geri getirmek için dosyanın '
                'adını değiştirin, sonra kasadaki sürümle aynı paketin kurucusunu (scripts/install_v3.py) aynı --vault ve '
                '--state ile çalıştırın; dosyadaki kendi ayarlarınızı yeni dosyaya taşıyın. ') + (
                'Bilerek kaldırdıysanız beyin.py preferences --exclude-component harnesses/antigravity çalıştırın.'
                if row['client'] == 'antigravity' else
                'Beyin\'i kendi kancanızdan başlatıyorsanız .beyin-parts.json dosyasının "parts" bölümünde {part:?} için '
                '"replaced", bilerek kaldırdıysanız "off" yazın.'), row, name=names[row['client']]))
    return lines


# The parts of a doctor result that need a look in these states.
_ATTENTION_STATES = {
    'hook_paths': ('stale',), 'global_bridge_paths': ('stale',), 'antigravity_pointer': ('legacy_paths', 'manual_cleanup'),
    'companion_rules_opening': ('clipped', 'stale'), 'companion_opening': ('warn',), 'project_scopes': ('error', 'warning'),
    'updates': ('recovery_required',), 'context_fill': ('invalid',), 'knowledge_freshness': ('unavailable',),
    'receipt_line_endings': ('warning',), 'tracked_machine_files': ('warning', 'unavailable'),
}


def doctor_attention_count(result):
    """Count actionable findings, once per problem even when it has several lines."""
    if not isinstance(result, dict):
        return 0
    # The sync line and the unreadable-notes block report one fault, whichever sync recorded it.
    sync_fault = doctor_sync_status(result) in ('conflict', 'degraded', 'error') or bool(left_out_notes(result)[1])
    tasks, validity = _part(result, 'task_completion'), _part(result, 'validity')
    task_fault = bool(tasks.get('strict_issue_count') or tasks.get('error'))
    validity_fault = bool(validity.get('ignored_rejection_count') or validity.get('error'))
    changed_files = result.get('katman', {}).get('degisen_yonetilen', [])
    rules, jev, devices, index_scope, references = (_part(result, key) for key in (
        'companion_rules_opening', 'jev', 'devices', 'index_exclusions', 'instruction_references'))
    gitattributes, hygiene = _part(devices, 'gitattributes'), _part(result, 'companion_hygiene')
    damaged = damaged_file_lines(result)
    count = sum(map(bool, (
        sync_fault, task_fault, validity_fault,
        *(_part(result, key).get('status') in states for key, states in _ATTENTION_STATES.items()),
        *(_part(result, key).get('valid') is False for key in ('parallel_sessions', 'context_dedupe', 'mutation_queue', 'devices')),
        *map(result.get, ('hook-error.json', 'quarantined_hook_events', 'skill_conflicts', 'instruction_conflicts',
                          'receipt_view_conflicts', 'exclusions_error')),
        missing_companion_lines(result.get('companion_sources')),
        privacy_spelling_count(result), privacy_open_count(result),
        (result.get('pending_events') or 0) > 0,
        _part(result, 'claude_hook_times').get('slow'),
        _part(result, 'omp_global_hook').get('stale'),
        jev.get('config_valid') is False,
        jev.get('mode', 'off') != 'off' and jev.get('context_mode_notice'),
        references.get('status') == 'unavailable' or references.get('dead_count'),
        _part(result, 'supersedes').get('dead_count'),
        _queue_needs_action(_part(result, 'mutation_queue')),
        _positive(devices.get('stash_count')),
        gitattributes.get('archive_union_conflict'), _gitattributes_incomplete(gitattributes),
        index_scope.get('status') == 'unavailable' or index_scope.get('error'),
        state_location_lines(result.get('state_location'), include_foreign_pin=False))))
    count += sum(isinstance(row, dict) and row.get('status') in ('clipped', 'stale') for row in rules.get('project_rules') or [])
    count += (len(missing_registration_lines(result)) + len(changed_files) + len(damaged) + len(parts_held_lines(result)) +
              (len(_companion_hygiene_entries(hygiene, result.get('sync_warnings'))) or hygiene.get('status') == 'unavailable'))
    if count == 0 and result.get('status') in ('needs_attention', 'pending'):
        count = 1
    # Count the last scheduled warning only when the live check does not already cover it.
    scheduled = _part(result, 'scheduled_check')
    if scheduled.get('status') == 'error':
        count += 1
    elif scheduled.get('status') == 'needs_attention':
        live = {'sync_conflict': sync_fault, 'sync_degraded': sync_fault, 'task': task_fault, 'validity': validity_fault,
                'hook': (result.get('hook-error.json') or result.get('hook_registrations_missing')
                         or _part(result, 'hook_paths').get('status') == 'stale'),
                'skill_or_instruction': result.get('skill_conflicts') or result.get('instruction_conflicts'),
                'managed_files': changed_files, 'damaged_files': damaged}
        kinds = [kind for kind in _part(scheduled, 'issues') if kind in live]
        count += not all(map(live.get, kinds)) if kinds else count == 0
    return count


def _gitattributes_incomplete(rules):
    return bool(rules) and (not all(map(rules.get, ('exists', 'receipts_no_text', 'archive_no_text')))
                            or bool(rules.get('missing_union_rules')))


def doctor_opening_lines(result, attention_count, py_cmd):
    """The verdict and the next step, first: what this client cannot do, what was never read or opened."""
    # needs_attention hides never_seen; an event still in the queue is a session that was seen. A None
    # first_sync_done is an index that could not be read: its event count of 0 means unknown.
    read = result.get('first_sync_done', True)
    unopened = result.get('status') == 'never_seen' or (
        result.get('status') == 'needs_attention' and read is not None and result.get('acknowledged_events') == 0 and not result.get('pending_events'))
    unread = _say('Notlarınız henüz okunmadı. Okumak için: {beyin} sync') if read is False else ''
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
    found = []

    def stale_rows(report):
        rows = report.get('stale') if report.get('status') == 'stale' else None
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, (list, tuple)) else []

    paths, bridges, pointer = (_part(result, key) for key in ('hook_paths', 'global_bridge_paths', 'antigravity_pointer'))
    for row in stale_rows(paths):
        found.append((_HOOK_FILE_CLIENTS.get(row.get('file')),
                      'kanca dosyası okunamadı' if row.get('reason') == 'unreadable' else 'kanca yolu eski'))
    missing = [row.get('file') for row in paths.get('missing') or []]
    if paths.get('status') == 'stale':
        found += [(_HOOK_FILE_CLIENTS.get(file), 'kanca kaydı eksik') for file in missing]
    found += [(row.get('client'), 'kanca kaydı yok') for row in result.get('hook_registrations_missing') or []
              if isinstance(row, dict) and row.get('file') not in missing]
    for row in stale_rows(bridges):
        found.append((row.get('harness'), 'genel köprünün Python\'u yok' if row.get('reason') == 'python_missing'
                      else 'genel köprü yolu eski'))
    omp_hook, local = _part(result, 'omp_global_hook'), _part(result, 'hermes_local_context')
    found += [(client, _say(reason, omp_hook)) for present, client, reason in (
        (pointer.get('status') == 'legacy_paths', 'antigravity', 'GEMINI.md bloğu eski'),
        (pointer.get('status') == 'manual_cleanup', 'antigravity', 'GEMINI.md elle temizlenmeli'),
        (omp_hook.get('stale') is True, 'omp', 'genel kanca kopyası eski'),
        (omp_hook.get('stale') is not True and omp_hook.get('error'), 'omp', 'genel kanca denetlenemedi: {error:}'),
        (_positive(_part(result, 'receipt_coverage').get('hermes_without_terminal')), 'hermes', 'kapanış sinyali eksik'),
        (result.get('hermes_module_current') is False, 'hermes', 'kayıtlı Hermes gateway güncellemeden önce eski Beyin modülüyle '
         'başlamış olabilir: çalışıyorsa gateway veya arka ucunu yeniden başlat'),
        (local.get('enabled') is False, 'hermes', 'yerel CLI/TUI otomatik bağlamı kapalı: bu Hermes revizyonu desteklenmiyor olabilir, '
         'mesaj kanalları etkilenmiyor; kontrol için beyin_v3_hermes_compat.py check')) if present]
    issues = {}
    for client, reason in dict.fromkeys(found):
        issues.setdefault(client, []).append(reason)
    return issues


def hook_times_lines(times):
    """How long the Claude Code hooks took (#1534): one line of numbers, one of advice when slow."""
    if not isinstance(times, dict):
        return []
    title = 'Kanca süreleri (bilgi, Claude Code, son 7 gün): '
    parts = []
    for key, label in (('prompt', 'istem'), ('session_start', 'oturum açılışı')):
        found = times.get(key)
        if isinstance(found, dict):
            seconds = {name: f'{found[name] / 1000:.1f}'.replace('.', ',') for name in ('median_ms', 'p95_ms', 'max_ms')}
            parts.append(_say(label + (' (üst sınır)' if found.get('upper_bound') else '') +
                              ': ortanca {median_ms} sn, en yavaş yüzde 5 için {p95_ms} sn ve üstü, en uzun {max_ms} sn '
                              '({count} ölçüm)', {**found, **seconds}))
    if not parts:
        return [title + 'ölçüm bulunamadı; bir şey yapmanıza gerek yok.']
    prompt = times.get('prompt') or {}
    lines = [_say(title + '; '.join(parts) + '.' + ''.join(text for present, text in (
        (prompt.get('timeouts'), ' {timeouts} istem süre sınırını aştı.'),
        (times.get('unmeasured'), ' {unmeasured} istemin süresi ölçülemedi (bağlam eklenmediğinde kayıt kalmaz).'),
        (times.get('files_read', 0) < times.get('files', 0), ' {files} oturum kaydından en yeni {files_read:0} tanesi okundu.'),
        (times.get('partial'), ' Uzun oturum kayıtlarının yalnız başı ve sonu okundu.')) if present), {**prompt, **times})]
    if times.get('slow'):
        lines.append(_say('İstem kancası yavaş: son 7 günde {slow_count} kez, en son {last}; bu tarihten sonra çalıştırmadıysanız '
                          '{beyin} sync --passages çalıştırın, çalıştırdıysanız bir şey yapmanıza gerek yok.', prompt,
                          last=_moment(prompt['last_slow_at'])))
    return lines


def lifecycle_lines(result):
    """One doctor line per client that was seen or has a problem, and one for all the others."""
    lifecycle = _part(result, 'lifecycle')
    issues = _client_doctor_issues(result) if lifecycle else {}
    labels = {'observed_metadata': 'olay görüldü', 'never_seen': 'henüz oturum gözlenmedi'}
    lines, unused = [], []
    for name in lifecycle:
        details, notes = _part(lifecycle, name), issues.get(name)
        status, events = details.get('status'), details.get('events')
        if not isinstance(status, str) or not status:
            status = 'never_seen'
        if status == 'never_seen' and not notes and not (isinstance(events, (list, tuple)) and any(events)):
            unused.append(name)
        else:
            lines.append(_say('{name}: {state}' + (' ({notes})' if notes else ''), name=name, state=labels.get(status, status),
                              notes='; '.join(notes or ())))
    if unused:
        lines.append(_say('Henüz oturum gözlenmeyen istemciler: {unused} ({count})', unused=unused, count=len(unused)))
    return lines


def _companion_hygiene_entries(hygiene, sync_warnings=None):
    """(name, sizes) of the over-limit files (#922), without those with conflict markers: sync reports them, compact refuses
    them. The name of a project's file has its folder."""
    if not isinstance(hygiene, dict):
        return []
    sizes = {name: entry for name, entry in _part(hygiene, 'files').items() if '/' not in name}
    for project in hygiene.get('projects') or []:
        if isinstance(project, dict) and isinstance(project.get('directory'), str):
            sizes.update((project['directory'] + '/' + str(name), entry) for name, entry in _part(project, 'files').items())
    warnings = sync_warnings.get('warnings') if isinstance(sync_warnings, dict) else None
    conflicted = {row.get('source') for row in warnings or [] if isinstance(row, dict)
                  and isinstance(row.get('source'), str) and 'git conflict markers' in str(row.get('reason'))}
    return [(name, _part(sizes, name))
            for name in dict.fromkeys(name for name in hygiene.get('over_limit') or [] if isinstance(name, str))
            if (name if '/' in name else f"{hygiene.get('directory')}/{name}") not in conflicted]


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
    raw = str(reason or '').strip()
    if not raw:
        return 'okunamadı veya ayrıştırılamadı'
    header = re.match(r'unsupported yaml metadata: (?:line (\d+)|a field)[; ]+(.*)', raw, re.I | re.S)
    for start, fix in _HEADER_FIXES if header else ():
        if header[2].lower().startswith(start):
            return ('üst bilgide ' + header[1] + '. satır: ' if header[1] else 'üst bilgide bir alan: ') + fix
    return _known_reason(_NOTE_REASONS, raw) or _clipped(raw, 120)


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
    lines = [f"  - {_clipped(item.get('source') or '?', 160)}: {unreadable_note_reason(item.get('reason'))}" for item in items[:limit]]
    more = count - len(lines)
    return lines + [f'  +{more} not daha (ayrıntı için --json).'] * (more > 0)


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
    lines = [f'Okunamayan veya indekslenmeyen notlar ({count}):', *left_out_rows(items, count)]
    if not all(item.get('source') for item in items[:5]):
        # A note that asked to stay private is not named here; a manual sync, where the user fixes it, names it.
        lines.append(_say('Adı ? görünen notun adını sync yazar: önce {beyin} sync, düzelttikten sonra yeniden {beyin} doctor'))
    lines.append(_say('Bu notlar düzeltilene kadar aranmaz ve hatırlanmaz. ' + (
        'Yeniden denemek için: ' if items and all(sync_can_help(item.get('reason')) for item in items) else
        'Önce notu düzeltin, sonra çalıştırın: ') + '{beyin} sync'))
    return lines


def same_id_text(item):
    """Two or more notes with one id: which files, and the edit that settles it."""
    names = [plain_text(name) for name in item.get('sources') or [] if isinstance(name, str)]
    *first, last = names[:5] or ['Birden çok not']
    return _say('{first}{last}{more}: aynı kimliği taşıyor (id: {id:?}); birinin id satırını silin ya da değiştirin', item,
                first=', '.join(first) + ' ve ' if first else '', last=last, more=_more(len(names) - 5, 'not'))


def _repeats_id(item):
    return str(item.get('reason', '')).startswith('duplicate source id')


def sync_lines(result):
    """What a manual sync says first: the notes that stayed out and why, then what was read."""
    conflicts = [item for item in result.get('conflicts') or [] if isinstance(item, dict)]
    items = left_out_notes({'hook-health.json': {'sync': result}})[0]
    # One line per shared id, however many copies there are: none of them is in the index.
    shared = {}
    for item in filter(_repeats_id, [*conflicts, *items]):
        # the row that names a private copy too
        shared[str(item.get('id'))] = max(shared.get(str(item.get('id')), item), item, key=lambda row: len(row.get('sources') or []))
    shared = list(shared.values())
    others = [item for item in items if not _repeats_id(item)]
    total = len(others) + sum(max(len(item.get('sources') or []), 2) for item in shared)
    lines = []
    if result.get('index_rebuilt'):
        lines.append(_say('Arama dizini bozulmuştu, notlarınızdan yeniden kuruldu. Eski dosya kayıt klasöründe duruyor: '
                          '{index_rebuilt}', result))
    if total:
        lines += [f'{total} not okunamadı; aranmaz ve hatırlanmaz:', *('  - ' + same_id_text(item) for item in shared[:5])]
        if len(shared) > 5:
            lines.append(f'  +{len(shared) - 5} ortak kimlik daha (ayrıntı için --json).')
        lines += left_out_rows(others, len(others))
        retry = not shared and all(sync_can_help(item.get('reason')) for item in others)
        lines.append(_say(('Yeniden denemek için: ' if retry else 'Düzelttikten sonra çalıştırın: ') + '{beyin} sync'))
    for item in [item for item in conflicts if not _repeats_id(item)][:5]:
        lines.append(f"Çakışma: {plain_text(item.get('source') or item.get('journal') or item.get('id'))}: "
                     f"{unreadable_note_reason(item.get('reason'))}")
    views, dates = ([item.get('source') for item in result.get('warnings') or [] if isinstance(item, dict) and item.get('kind') == kind]
                    for kind in ('receipt_view', 'task_date'))
    if views:
        lines.append(_say('Elle değiştirilmiş oturum özeti olduğu gibi bırakıldı: {views}. Arşivleyip yeniden üretmek için: '
                          '{beyin} sync --recover-views', views=views[:5]))
    if dates:  # these tasks are in the index
        lines.append(_say('Son tarihi okunamayan görev: {dates}{more}. due_at alanını 2026-12-31 ya da 31.12.2026 gibi yazın.',
                          dates=dates[:5], more=_more(len(dates) - 5, 'görev')))
    if result.get('status') not in (None, 'succeeded') and not lines:
        lines.append(_say('Eşitleme bir uyarıyla bitti ({status}). Ayrıntı için: {beyin} sync --json', result))
    lines.append(_say('Eşitleme bitti: {indexed} not okundu.' if isinstance(result.get('indexed'), int) else 'Eşitleme bitti.', result))
    return lines


def missing_companion_lines(report):
    """Doctor lines for missing expected companion files (#964)."""
    if not isinstance(report, dict):
        return []
    if report.get('status') == 'ambiguous_directory':
        return ['Hafıza (companion) klasörü belirsiz: birden fazla companion klasörü var; kullanılacak klasörü netleştirin.']
    if report.get('status') == 'unavailable':
        return [_say('Hafıza (companion) dosyaları denetlenemedi ({error:bilinmeyen hata}).', report)]
    missing = [name for name in (report.get('missing') or []) if isinstance(name, str) and name.strip()]
    if not missing:
        return []
    either = report.get('identity_missing') and 'Soul.md' not in missing
    return [_say('Eksik hafıza (companion) dosyaları' + (' ({directory})' if report.get('directory') else '') + ': {names}. '
                 'Oturum başlangıcı bu dosyaları yükleyemez; yedekten geri yükleyin ya da yeniden oluşturun.', report,
                 names=['Core.md (veya Soul.md)' if either and name == 'Core.md' else name for name in missing])]


def skill_sync_lines(result):
    synced = result.get('synced') or []
    return [
        _say('Beceriler eşitlendi ({count})' + (': {synced}.' if synced else '.'), count=len(synced), synced=synced),
        *(_say('Eşitlenmedi: {name}. Kopyaları birbirinden farklı, biri silinmiş ya da klasörünün içinde sembolik bağlantı var; '
               'hiçbirine dokunulmadı. .agents/skills/{name}, .claude/skills/{name} ve .kiro/skills/{name} klasörlerini '
               'karşılaştırın, doğru olanı ötekilerin yerine koyun, sonra çalıştırın: {beyin} skill-sync', name=name)
          for name in result.get('conflicts') or []),
        *(_say('Eşitlenmedi: {name}. Klasör eşitlemek için çok büyük.', name=name) for name in result.get('too_large') or []),
        *(_say('Üzerine yazıldı: {copy:?} (yeni içerik: {origin}). Eski hali: {backup:?}', row,
               origin=row.get('source') or 'aynı becerinin öteki kopyası') for row in result.get('overwritten') or [])]


def outside_parts_line():
    return ('Kasanın dışında duran ve bu listede olmayan parçalar (yalnız siz kurduysanız): ' + '; '.join(
        _say(name + ', kaldırmak için {beyin} ' + command) for name, command in OUTSIDE_PARTS) + '.')


def skill_conflict_line(names):
    """A sync result holds only the names of the skills it left alone, so the line gives every reason."""
    return _say('Beceri (skill) eşitlenmedi: {names}. Kopyaları birbirinden farklı, biri silinmiş ya da klasörünün içinde '
                'sembolik bağlantı var (örneğin node_modules/.bin); hiçbirine dokunulmadı. .agents/skills, .claude/skills ve '
                '.kiro/skills altındaki aynı adlı klasörleri karşılaştırın: doğru olanı ötekilerin yerine koyun, beceriyi '
                'istemiyorsanız üçünden de silin. Sonra çalıştırın: {beyin} skill-sync', names=names)


def learning_review_line(review):
    return _say('Son 7 günden {reviewed} iş kaydı incelendi. Öğrenilen satırı {missing_label} kayıtta eksik, {empty_label} '
                'kayıtta boş. Kavram notuna bağlanmamış {pending} farklı öğrenim beyanı var.', review)


def evidence_lines(result):
    """The status word of the receipt evidence, so a terminal does not hide a partial or claim-only receipt."""
    if not isinstance(result.get('evidence'), dict):
        return []
    status = str(result['evidence'].get('status', 'unknown'))
    return [('' if status == 'verified' else 'Uyarı: ') + 'Kayıt kanıtı: ' + plain_text(status)]


_FILL_THRESHOLDS = 'ilk eşik {first_threshold:150000}, tekrar {repeat_threshold:75000} token)'
# What a finding at the vault root says, and how many of the names it lists; privacy_summary_lines tells kasa_excluded.
_BOUNDARY_TEXTS = {
    'parent_obsidian_index': ('üst klasörde de bir .obsidian var; Obsidian üst klasörü açıp bu kasayı alt klasör sayabilir.', 0),
    'code_inside_vault': ('kasa içinde kod klasörü var ({code_dirs:}); kod deposunu hafıza kasasının dışında tutun.', 5),
    'nested_git_repository': ('kasa içinde ayrı Git deposu var ({nested_repositories:}).', 3),
    'backup_artifacts': ('kökte yedek kopyası var ({backup_artifacts:}); özel bir kopya taşıyor olabilir.', 5),
}


def hook_reconcile_lines(result, status):
    kept, unreadable = result.get('kept_state_pin') or {}, result.get('unreadable_files') or []
    kept_lines = [_say(text, {'pinned': None, 'hooks_state': None, **kept}) for text in (
        '.beyin-runtime.json içindeki state yolu başka bir işletim sisteminin özel klasörü, değiştirilmedi: {pinned}',
        'Bu makinedeki hook komutları şu klasörü kullanır: {hooks_state}',
        'Kasayı iki işletim sistemi kullanıyorsa bu makinede komutlara --state "{hooks_state}" ver. Kasa artık yalnız bu '
        'makinedeyse yolu da yenilemek için: beyin.py --state "{hooks_state}" hook-reconcile --force')] if kept else []
    kept_lines += [_say('Dosya okunamadı ya da hooks alanının biçimi bozuk, dokunulmadı: {name}. Dosyayı düzeltin ya da hooks '
                        'alanını silin, sonra komutu yeniden çalıştırın.', name=name) for name in unreadable]
    if status == 'pin_kept':
        return ['Hiçbir dosya değiştirilmedi; .beyin-runtime.json hala başka bir işletim sistemini gösteriyor.', *kept_lines]
    if status in ('ok', 'noop'):
        return ['Hook yolları zaten güncel; hiçbir dosya değiştirilmedi.'] * (not unreadable) + kept_lines
    if status == 'not_installed':
        return ['Bu vault\'ta kurulu hook dosyası bulunamadı.']
    files = result.get('files', [])
    lines = [_say('Hook mutabakatı tamamlandı: {count} dosya güncellendi ({reconciled_count:0} hook komutu bu makineye '
                  'uyarlandı).', result, count=len(files))]
    for entry in files:
        if entry.get('added'):
            lines.append(_say('- {file}: eksik Beyin hook kayıtları geri eklendi ({added})' +
                              (', yedek: {backup}' if entry.get('backup') else '') + '. İstemcide yeni oturum açın.', entry))
            continue
        lines.append(_say('- {file} (yedek: {backup:}, {reconciled:0} hook yenilendi)', entry))
        for change in entry.get('changes', []):
            before, after = (change.get(name + '_summary', change.get(name + '_command', ''))[:80] for name in ('old', 'new'))
            lines.append(_say('  * {event}:', change))
            lines.append('    Eski: ' + plain_text(before))
            lines.append('    Yeni: ' + plain_text(after))
    if any(entry.get('changes') for entry in files):
        lines.append('Eski komutlar bu makinenin Python ve vault yollarıyla değiştirildi.')
    return lines + kept_lines


def jev_status_lines(result):
    provider, variable, issue = result.get('provider'), result.get('key_variable'), result.get('config_issue')
    block, killed = result.get(provider), result.get('kill_switch')
    lines = ['Jev: ' + jev_mode(result.get('mode'), provider) +
             (f' (kayıtlı: {jev_mode(result.get("saved_mode"), provider)})' if killed else ''),
             'Özellikler: ' + (', '.join(name + ' ' + _on(value) for name, value in result.get('features', {}).items()) or 'yok')]
    title, named_key = {'openrouter': ('OpenRouter Decisions API, alpha', 'OPENROUTER_API_KEY'),
                        'google': ('Gemini Decisions API, v1beta', 'GEMINI_API_KEY'),
                        'openai': ('OpenAI Decisions API', 'OPENAI_API_KEY')}.get(provider, ('', ascii_text(variable)))
    keyed = 'Anahtar ({named_key}): {key}'
    if provider == 'laya':
        texts = ['Sağlayıcı: laya (yerel, model {model})',
                 'Anahtar: gerekmez' + (' (LAYA_API_KEY var)' if result.get('key_present') else '')]
    elif title and (block or provider == 'openrouter'):
        texts = ['Sağlayıcı: {provider} ({title}; model {model})', keyed]
    elif variable and isinstance(block, dict):
        texts = ['Sağlayıcı: {provider} (model {model})', 'Hedef: {endpoint}', keyed]
    elif variable and provider == 'vercel':
        texts = ['Sağlayıcı: vercel', keyed]
    else:
        texts = ['Anahtar: {key}']
    block = _part(result, provider)
    lines += [_say(text, title=title, named_key=named_key, key='var' if result.get('key_present') else 'yok',
                   provider=ascii_text(provider), model=ascii_text(block.get('model')),
                   endpoint=ascii_text(block.get('endpoint') or 'yok')) for text in texts]
    lines += ['Acil kapatma: ' + _on(killed) + (' (yalnız bu kabuk: BEYIN_JEV_DISABLE=1 yalnız onu taşıyan süreçleri durdurur)'
                                                if result.get('kill_switch_source') == 'env' else ''),
              _say('Son 24 saat: {calls:0} çağrı', result.get('last_24h', {}))]
    if issue == 'provider_not_chosen':
        lines.append('jev.json içindeki sağlayıcı açıkça seçilmemiş (eski sürümden kalan bir ad); seçilene kadar Jev kapalı.'
                     ' Seçmek için: jev shadow --provider <ad>')
    elif issue == 'credential_in_setting':
        lines.append(_KEY_IN_JEV_SETTING)
    elif not result.get('config_valid', True):
        lines.append('Ayar dosyası bozuk; jev.json elle düzeltilmeli.')
    return lines


def preference_lines(result):
    """Every setting with the engine's notices about it, in one fixed order. What is absent leaves no line."""
    prefs, context = result['preferences'], _part(result, 'companion_context').get('context_chars')
    hygiene, inbox, fill, hermes = (result.get(key) or {} for key in ('hygiene', 'inbox_report', 'context_fill', 'hermes_platforms'))
    platforms = [title + ', '.join(hermes[key]) for key, title in (('attended', 'gözetimli: '), ('unattended', 'gözetimsiz: '))
                 if hermes.get(key)]

    def switch(title, key):
        return f"{title}: {_on(result[key] == 'on')}" if result.get(key) else ''

    lines = [
        plain_text(result['index_include_notice']) if result.get('index_include_notice') else '',
        'Otomatik kontrol: ' + _on(prefs['auto_sync']),
        _say('Kontrol aralığı: {interval_minutes} dakika (0 = her olay)', prefs),
        'Otomatik bağlam: ' + {'turn': 'her mesajda', 'session': 'yalnız oturum başında', 'off': 'kapalı'}.get(
            prefs['context_mode'], str(prefs['context_mode'])),
        _say('Bağlam üst sınırı: {context_chars} karakter', prefs),
        'Sır süzgeci: ' + ('açık' if prefs['secret_filter'] else 'kapalı (vault dışından çalışan CLI not, görev, receipt ve '
                           'checkpoint yazmalarında sır varsa yazma reddedilir; web sayfası, Yakala ve ingest-server kapsamda değil)'),
        'Sürüm bildirimi: ' + _on(_part(result, 'update_notifications').get('effective')),
        'Proje oturum başı bağlamı: ' + _on(result.get('project_context') == 'on'),
        result.get('update_notifications_notice'),
        result.get('project_context_notice'),
        _say('Not dili: {note_language}', result) if result.get('note_language') else '',
        {'off': 'Daily düzeni: off (receipt görünümleri kapalı)', 'flat': 'Daily düzeni: flat (daily/YYYY-MM-DD.md)',
         'v3': 'Daily düzeni: v3 (daily/v3/YYYY-MM-DD.md)'}.get(result.get('daily_layout')),
        {'seed': 'Kişi şablonu: otomatik (seed)', 'off': 'Kişi şablonu: kapalı (off)'}.get(result.get('person_template')),
        _say('Oturum başı hafıza bağlamı: ' + (
            '{context} karakter' if context else
            "Claude Code ve Codex'te {default} karakter (varsayılan), diğerlerinde bağlam üst sınırı kadar"
            if result.get('companion_context_default') else 'bağlam üst sınırı kadar'),
            context=context, default=result.get('companion_context_default')) if context is not None else '',
        result.get('companion_context_notice'),
        result.get('client_context_notice'),
        *(f'Hafıza dosyası sınırı, {name}: ' + (f'{value} karakter' if value else 'kapalı')
          for name, value in (result.get('companion_limits') or {}).items()),
        _say('Hijyen sinyalleri (varsayılan kapalı): kelime tavanı uyarısı ' +
             ('açık ({max_words:?} kelime)' if hygiene.get('word_cap_warning') else 'kapalı') +
             ', klasör soruları {questions}, terfi raporu {report}', hygiene,
             questions=_on(hygiene.get('folder_questions')), report=_on(hygiene.get('promotion'))) if hygiene else '',
        result.get('hygiene_notice'),
        _say('Gelen kutusu raporu (varsayılan kapalı): ' + (
            'açık ({max_items:?} not / {max_days:?} gün; ' + ('klasörler: {folders})' if inbox.get('folders') else 'klasör adından tanıma)')
            if inbox.get('enabled') else 'kapalı'), inbox) if inbox else '',
        result.get('inbox_report_notice'),
        switch('Paralel oturum bildirimi', 'parallel_sessions'),
        result.get('parallel_sessions_notice'),
        switch('Oturum içi tekrar önleme', 'context_dedupe'),
        result.get('context_dedupe_notice'),
        'Bağlam bütçe paylaşımı: ' + ascii_text(result['context_share']) if result.get('context_share') else '',
        result.get('context_share_notice'),
        switch('Oturum hedefi', 'session_goal'),
        switch('Receipt hatırlatma bildirimi', 'receipt_notice'),
        _say('Bağlam doluluk hatırlatması: ' + ('açık (' + _FILL_THRESHOLDS if fill.get('enabled') else 'kapalı'), fill)
        if isinstance(result.get('context_fill'), dict) else '',
        result.get('context_fill_notice'),
        'Hermes platform ayarları: ' + '; '.join(platforms) if platforms else '',
        result.get('hermes_platforms_notice'),
        'Hariç tutulan bileşenler: ' + ', '.join(result['excluded_components']) if result.get('excluded_components') else '',
        result.get('exclusion_notice'),
        *map(plain_text, result.get('settings_notices') or []),
        *index_exclusion_lines(result.get('index_exclusions')),
        '' if _part(result, 'index_exclusions').get('error') else result.get('index_exclusions_notice'),
        *env_override_lines(result.get('env_overrides')),
        'Açıkken günde en fazla bir kez GitHub sürüm bilgisi okunur; notlar gönderilmez.',
        'Yerel kontroller model çağırmaz. Zamanlayıcı kurulmaz.']
    return list(filter(None, lines))


def companion_compact_lines(result, status):
    if status == 'off':
        return ['seed/companion kapalı veya beklemede. Hiçbir şey taşınmadı.']
    lines = []
    texts = {'conflict': 'işlem sırasında dosya değişti; hiçbir şey taşınmadı, tekrar dene.',
             'limit_off': 'sınır kapalı, değişiklik yok.', 'within_limit': 'sınır içinde, değişiklik yok.',
             'needs_attention': '{reason:kontrol gerekiyor}.',
             'compacted': '{chars:?} -> {chars_after:?} karakter, {moved_chars:?} karakter arşive taşındı.',
             'planned': '{chars:?} -> {chars_after:?} karakter olacak, {moved_chars:?} karakter arşive taşınacak.',
             'needs_rewrite': 'taşınacak tarihli eski kayıt yok{rewrite}'}
    for name, entry in result.get('files', {}).items():
        state, cards = entry.get('status'), entry.get('protected_cards')
        text = texts.get(state)
        if state == 'deferred_active_sessions':
            text = ('taşınabilir içerik yok; kartlar süren oturumlara ait ya da son iki saatte yazılmış' +
                    (' ({protected_cards} kart)' if cards else '') + '. Sonra yeniden çalıştırınca arşivlenecek.')
        if text:
            lines.append(_say(name + ': ' + text, entry, rewrite=rewrite_note(entry)))
        if state in ('compacted', 'planned') and cards:
            lines.append(_say(name + ': {protected_cards} kart korunuyor: süren bir oturumun ya da son iki saatin. '
                              'Sonra yeniden çalıştırınca arşivlenir.', entry))
        elif state in ('compacted', 'planned') and not entry.get('within_limit_after'):
            lines.append(_say(name + ' hala sınırın ({limit:?}) üstünde', entry) + rewrite_note(entry))
    if status == 'needs_attention' and not result.get('files'):
        lines.append('Sınır ayarı okunamadı; hiçbir şey taşınmadı.' if result.get('limits_file') == 'invalid'
                     else 'Birden fazla companion klasörü var; hiçbir şey taşınmadı.')
    return lines + ['Hiçbir metin silinmedi; model çağrılmadı.']


def state_compact_lines(result, status):
    if status == 'planned':
        staged = isinstance(result.get('stale_vault_temp_files'), int)  # an older engine does not report them
        return [_say('Eski olay kaydı: {events_prunable:0} (yaklaşık {size} MB), eski geçici dosya: {stale_temp_files:0}, '
                     'süresi dolmuş Jev önbelleği: {expired_jev_cache:0}' +
                     (", vault'ta yarım kalmış yazım kopyası: {stale_vault_temp_files}" if staged else '') +
                     '. Hiçbir şey değişmedi.', result, size=megabytes(result.get('event_bytes_prunable')))]
    if status == 'busy' and 'events_removed' not in result:
        return ['İndeks şu an kullanılıyor; hiçbir şey değişmedi. Açık oturumlar bitince tekrar dene.']
    return [
        _say('Silinen eski olay kaydı: {events_removed:0}, eski geçici dosya: {temp_files_removed:0}, süresi dolmuş Jev '
             'önbelleği: {jev_cache_removed:0}.', result),
        f"Yerel indeks {megabytes(result.get('database_bytes_before'))} MB -> {megabytes(result.get('database_bytes_after'))} MB."
        if result.get('vacuum') == 'done' else
        'İndeks şu an kullanılıyor; VACUUM yapılamadı. Açık oturumlar bitince tekrar dene.' if status == 'busy' else
        'VACUUM tamamlanamadı: ' + ascii_text(result.get('vacuum')),
        _say("Vault'ta yarım kalmış yazımlardan kalan geçici kopya silindi: {vault_temp_files_removed}. Notlara dokunulmadı.", result)
        if _positive(result.get('vault_temp_files_removed')) else 'Vault dosyalarına dokunulmadı.']


def checkpoint_lines(result):
    steps = [f"{name}={step.get('status') if isinstance(step, dict) else step}" for name, step in (result.get('steps') or {}).items()]
    lines = [f"Oturum kontrol noktası ({result.get('status', 'tamamlandı')}): {', '.join(steps) or 'adım yok'}."]
    if result.get('message'):
        lines.append('Bu oturumdan hiçbir şey kaydedilmedi: istekte card, threads, learn, receipt ya da chat_trace içeriği yok.')
    if result.get('previous_card_archived') is True:
        lines.append('Bu oturumun önceki devir kartı arşivde.')
    if result.get('threads_not_written'):
        lines.append(_say('Daha önce yazıldığı için yeniden yazılmadı: {threads_not_written}. Hala gerekiyorsa farklı '
                          'sözcüklerle gönder.', result))
    lines += evidence_lines(result)
    if goal := result.get('goal'):
        lines.append(_say('Bu oturumun hedefi: {text}', goal))
        if goal.get('other_named_sources'):
            lines.append(_say('Hedefte adı geçmeyen notlar: {other_named_sources}', goal))
    touched = _part(result, 'touched')
    if isinstance(touched.get('notes'), list):
        # The notes the session changed, from the write log (#968 item 4), not from the agent's claim.
        names = _names(note.get('source') for note in touched['notes'] if isinstance(note, dict))
        lines.append('Bu oturumda değişen notlar (yazım kaydı): ' + (names or 'yok') +
                     (f" (+{touched['more']})" if touched.get('more') else ''))
    return lines


def project_scope_lines(result, status):
    action = result.get('action', 'list')
    if action == 'list' and status == 'absent':
        return ['Proje kapsamları (.beyin-projects.json) bulunamadı.']
    if action == 'list':
        folders, missing = result.get('folders', {}), result.get('missing_folders', [])
        shared = result.get('shared_unscoped')
        return [
            'Proje kapsamları (.beyin-projects.json):',
            *(f'  {plain_text(folder)} -> {plain_text(project)}' + (' (kasada bulunamadı)' if folder in missing else '')
              for folder, project in sorted(folders.items())),
            *(f'  {plain_text(folder)} (kasada bulunamadı)' for folder in missing if folder not in folders),
            # A skipped entry is closed to every project until it is fixed.
            *(f'  {plain_text(entry)} (atlandı)' for entry in result.get('invalid_entries', []) + result.get('duplicate_folders', [])),
            '  shared_unscoped: ' + ('kapalı (atlanan girdiler düzeltilene kadar)' if shared and
                                     result.get('shared_unscoped_effective') is False else _on(shared))]
    if action == 'add':
        # add is the only command that changes shared_unscoped (#607): show the saved value.
        return [_say('Klasör proje kapsamına eklendi: {folder:} -> {project:}', result),
                '  shared_unscoped: ' + _on(result.get('shared_unscoped'))]
    if action == 'remove':
        return [_say('Klasör proje kapsamından çıkarıldı: {folder:}', result)]
    if action == 'prune':
        pruned, invalid = result.get('pruned', []), result.get('pruned_invalid', [])
        if not pruned:
            return ['Temizlenecek eksik klasör bulunmadı; tüm klasörler kasada mevcut.']
        if not invalid:
            return [_say('Kasada bulunmayan {count} klasör kapsamdan çıkarıldı: {pruned}', result, count=len(pruned))]
        return [f'{len(pruned)} girdi kapsamdan çıkarıldı:',
                *(f'  {plain_text(entry)} (geçersiz)' for entry in invalid),
                *(f'  {plain_text(folder)} (kasada bulunamadı)' for folder in result.get('pruned_missing', []))]
    return []


def bridge_lines(result, installed):
    harness, done = result.get('harness', 'bilinmiyor'), ' kuruldu' if installed else ' kaldırıldı'

    def listed(title, key):
        return [f'  {title}: {plain_text(item)}' for item in result.get(key) or []]

    if harness == 'openbot':
        return ['OpenBot çalışma alanı köprüsü' + done + ':',
                *listed('Önceki AGENTS.md dosyasının tam yedeği', 'backup_files'),
                *listed('Ajan talimatı' if installed else 'Temizlenen talimat', 'agent_files'),
                *listed('Skill' if installed else 'Kaldırılan skill', 'skill_files'),
                *([*[_say('  Kapsanan ajan alanları: {project_roots:}', result)] * bool(result.get('project_roots')),
                   *listed('Uyarı', 'warnings'),
                   *listed('Sağlayıcı köprüsü önerisi', 'recommended_commands')] if installed else
                  [_say('  Kaldırılan öğe sayısı: {removed_count:0}', result),
                   'Kullanıcıya ait talimat ve skill dosyaları korundu.'])]
    lines = [f'Global köprü{done} ({harness}):']
    if result.get('hook_file'):
        lines.append(_say('  Hook ayarı: {hook_file}', result))
    if not installed:
        lines.append(_say('  Kaldırılan köprü girdisi sayısı: {removed_count:0}', result))
    elif result.get('gemini_md'):
        lines.append(_say('  Genel yönerge: {gemini_md}', result))
    if result.get('gemini_md_manual_cleanup'):
        lines.append(_say('  GEMINI.md elle temizlenmeli: {gemini_md_manual_cleanup} (eşi olmayan köprü işareti ya da eski '
                          'vault satırı; dosyaya dokunulmadı)', result))
    if not installed:
        return [*lines, 'Kullanıcıya ait diğer ayarlar korundu.']
    if result.get('project_roots'):
        lines.append(_say('  Kapsanan proje kökleri: {project_roots}', result))
    return [*lines, _say('Başka bir kasaya ait köprü ezildi ({replaced_owner}); .bak yedeği alındı.' if result.get('replaced_owner')
                         else 'Mevcut kullanıcı ayarları korundu; .bak yedeği alındı.', result)]


def doctor_lines(result, installed_version, brief):
    status, py_cmd = result.get('status', ''), python_command()
    attention_count = doctor_attention_count(result)
    opening = doctor_opening_lines(result, attention_count, py_cmd)
    lines, quiet = list(opening), set()
    show = lambda *rows: lines.extend(rows)

    def info(*rows):  # states that ask for nothing: a bare doctor in a terminal (brief) leaves them out
        lines.extend(rows)
        quiet.update(rows)

    def tell(say, part, key, text, **more):
        """One line filled from `part`, when it has something under `key`."""
        if part.get(key):
            say(_say(text, part, **more))
            return True

    info('Beyin ' + (installed_version or 'sürümü bilinmiyor'))
    (show if status == 'pending' else info)(_say({
        'never_seen': 'Henüz gerçek bir istemci oturumu gözlenmedi; ilk sohbetinizde izlenmeye başlar (Codex, Kiro ve Antigravity önce güven onayı ister).',
        'observed_metadata': 'Oturum olayları normal şekilde gözleniyor.',
        'pending': 'İşlenmeyi bekleyen oturum olayları var; eşitlemek için: {beyin} sync',
        'needs_attention': 'Kontrol gerektiren bir sorun var; ayrıntılar aşağıda listelenmiştir.',
    }.get(status, 'Sağlık kontrolü tamamlandı.')))
    (show if result.get('pending_events') else info)(_say('Bekleyen iş: {pending_events:0}', result))
    show(*damaged_file_lines(result), *parts_held_lines(result))
    for name, policy in result.get('hook_ownership', {}).items():
        info(f"Kanca kaydı {name} ({ {'off': 'kapalı', 'replaced': 'devralındı', 'held': 'beklemede'}[policy]})")
    for row in result.get('hook_registrations_left', []):
        show(_say('Bilgi: {file} hala Beyin kancasını çağırıyor ({events}); kendi dağıtıcınız da çalışıyorsa iki motor birlikte '
                  'çalışır. Girdiyi kaldırın ya da kaydı off yapıp resmi paketin kurucusunu (scripts/install_v3.py) aynı '
                  '--vault ve --state ile çalıştırın.', row))
    if 'jobs/receipt-gate' in result.get('parts_off', ()):
        info('Bilgi: jobs/receipt-gate kapalı. Eksik receipt sayılmıyor.')
    if not tell(info, result, 'note_language', 'Not dili: {note_language}'):
        tell(show, result, 'note_language_notice', '{note_language_notice}')
    tell(show, result, 'quarantined_hook_events', 'Bozuk kanca kaydı sayısı {quarantined_hook_events}. Kayıtların asılları '
         'yerel state klasöründe hook-queue/*.invalid olarak korunuyor.')
    homepages = result.get('workspace_homepages') or {}
    show(*homepage_lines(homepages))
    # Another sync settles no value on a page; it can when the refresh itself failed (a row without a page).
    told = homepages and all(row.get('homepage') or row.get('private') for key in ('conflicts', 'warnings') for row in homepages.get(key) or [])
    sync_status, left_out = doctor_sync_status(result), unreadable_notes_lines(result)
    if sync_status == 'conflict':
        show(_say('Çakışan notlar var (ör. aynı id iki notta). Hangileri olduğunu ve ne yapacağınızı görmek için: {beyin} sync'))
    elif not left_out and (sync_status == 'error' or sync_status == 'degraded' and not told):
        show(_say('Kaynak eşitlemesinde sorun var; durumu düzeltmek için: {beyin} sync'))
    # Counts only: doctor output reaches agents, and the path of such a note is often its title.
    counts = {'spelling': privacy_spelling_count(result), 'open': privacy_open_count(result)}
    tell(show, counts, 'spelling', 'Gizlilik yazımı uyarısı: {spelling} notun gizlilik alanı standart dışı yazılmış (ör. '
         'private: true, tags: [private], Visibility: Private). Bu sürüm onları tanıyor; eski bir sürüme dönülürse not açığa '
         'çıkabilir ya da indeksten düşebilir. Not adlarını ve doğru yazımı görmek için: {beyin} sync')
    tell(show, counts, 'open', 'Gizlilik uyarısı: {open} notta gizlilik isteği gibi duran ama notu gizlemeyen bir alan var (ör. '
         'gizlilik: gizli, is_private: true). Bu notlar açık; aramada ve ajan bağlamında çıkabilir. Gizlemek için üst bilgiye '
         'visibility: private, açık kalacaksa visibility: internal yazın. Not adları için: {beyin} sync')
    show(*left_out)
    if tell(info, result, 'weekly_write_evidence', 'Son 7 gün. {message}', message=_part(result, 'weekly_write_evidence').get('message')):
        tell(info, result['weekly_write_evidence'], 'truncated', 'Sayım en güncel 100 kaydı kapsar.')
    if repeated := result.get('repeated_rules'):
        info(_say('{rules} kural birden fazla kez düzeltildi. En sık tekrarlanan ({count} kez): {line}. Bu kural bir otomatik '
                  'kontrole aday.', repeated[0], rules=len(repeated)))
    show(*missing_companion_lines(result.get('companion_sources')))
    tell(show, result, 'hook-error.json', 'Son kanca (hook) çalışmasında hata kaydedildi; ayrıntıyı görmek için ajanınıza "beyin '
         'doktor" deyin.')
    timeouts = _part(result, 'context_timeouts')
    tell(info, timeouts, 'count', 'Süre sınırı (bilgi): son {days} günde {count} isteme otomatik not bağlamı yetişmedi, en son '
         '{last}. O notları ajanınıza sorarak getirebilirsiniz.', last=_moment(timeouts.get('last_at', 0)))
    timing = hook_times_lines(result.get('claude_hook_times'))
    info(*timing[:1])
    show(*timing[1:])  # the advice when they are slow
    for key, title, counted, advice in (
            ('task_completion', 'Görev tamamlama', 'strict_issue_count',
             'görevde tamamlanma kaydı eksik; ilgili görev notlarını kontrol edin.'),
            ('validity', 'Not geçerlilik', 'ignored_rejection_count',
             'reddedilmiş kayıt hala etkin notlarda duruyor; notları gözden geçirin.')):
        report = _part(result, key)
        if not tell(show, report, 'error', title + ' kontrolü tamamlanamadı; ayrıntı için --json çıktısına bakın.'):
            tell(show, report, counted, '{title} uyarısı: {%s} {advice}' % counted, title=title, advice=advice)
    omp_global = {'path': None, **_part(result, 'omp_global_hook')}
    tell(show, omp_global, 'stale', 'Genel OMP kanca kopyası güncel değil: {path}. Eski kopyayı güncelleyin veya kaldırın.')
    info(*lifecycle_lines(result))
    jev = result.get('jev') or {}
    mode = jev_mode(jev.get('mode'), jev.get('provider'))
    if jev.get('kill_switch_source') == 'env' and jev.get('saved_mode', 'off') != 'off':
        info(_say('Akıllı bağlam desteği (Jev): yalnız bu kabukta kapalı (BEYIN_JEV_DISABLE=1 yalnız onu taşıyan süreçleri '
                  'durdurur); kayıtlı mod: {mode}.', mode=jev_mode(jev.get('saved_mode'), jev.get('provider'))))
    elif jev.get('mode', 'off') == 'off':
        info('Akıllı bağlam desteği (Jev): kapalı (ek işlem gerekmiyor).')
    else:
        info(_say('Akıllı bağlam desteği (Jev): {state}' + (', sağlayıcı: {provider} (' if jev.get('provider') not in (
            None, 'typesafe', 'vercel') else ' (') + 'otomatik bağlam: {automatic}), son 24 saat {calls} çağrı', jev, state=mode,
            automatic=_on(jev.get('automatic_model_calls')), calls=_part(jev, 'last_24h').get('calls', 0)))
        tell(show, _part(jev, 'vercel'), 'missing', 'Akıllı bağlam desteği (Jev) istek göndermiyor. Vercel için eksik ya da '
             'kullanılamaz: {missing}. İkisi birlikte gerekir: VERCEL_API_KEY ve VERCEL_BASE_URL.')
        tell(show, {'context_mode': '?', **_part(result, 'preferences'), **jev}, 'context_mode_notice',
             "Akıllı bağlam desteği (Jev) yalnızca 'context_mode: turn' ile çalışır; şu an '{context_mode}' modunda. "
             'Etkinleştirmek için: {beyin} preferences --context-mode turn')
    if jev.get('config_issue') == 'provider_not_chosen':
        show(_say('Akıllı bağlam (Jev) kapalı: jev.json içindeki sağlayıcı açıkça seçilmemiş. Seçmek için: {beyin} jev shadow '
                  '--provider <ad>'))
    elif jev.get('config_issue') == 'credential_in_setting':
        show(_KEY_IN_JEV_SETTING)
    elif jev.get('config_valid') is False:
        show('Akıllı bağlam ayarı (jev.json) bozuk; dosyayı düzeltin.')
    if _part(jev, 'remote_policy').get('status') == 'error':
        show('Uzak paylaşım kuralı (.beyin-remote.json) bozuk; düzeltilene kadar Jev isteği yapılmaz.')
    fill = result.get('context_fill') or {}
    tell(info, fill, 'enabled', 'Bağlam doluluk hatırlatması: etkin (' + _FILL_THRESHOLDS)
    if fill.get('enabled') is False:
        info('Bağlam doluluk hatırlatması: kapalı')
    elif not fill.get('enabled') and fill.get('status') == 'invalid':
        show(_say('Bağlam doluluk hatırlatması: ayar geçersiz ({error:bilinmeyen hata}); ayar dosyasını kontrol edin.', fill))
    info(*env_override_lines(result.get('env_overrides')))
    tell(info, result, 'secrets_redacted', 'Sır süzgeci {secrets_redacted} gizli bilgi eşleşmesini [REDACTED] olarak yazdı.')
    coverage = _part(result, 'receipt_coverage')
    if coverage.get('total', 0) > 0:
        week, unobserved = coverage.get('last_7d', {}).get('ratio'), _positive(coverage.get('missing_no_observed_edit'))
        info(_say('Oturum kaydı kapsamı: %{percent} ({covered}/{total} oturum' + (', son 7 gün: %{week}' if week is not None else '') +
                  ')' + ('; {unobserved} eksik oturumda düzenleme gözlenmedi' if unobserved else ''), coverage,
                  percent=round((coverage.get('ratio') or 0) * 100), week=round((week or 0) * 100), unobserved=unobserved))
    tell(info, coverage, 'hermes_without_terminal', 'Hermes: {hermes_without_terminal} oturumda son tur için kapanış sinyali '
         'gözlenmedi (oturum kaydı kapsamı dışında).')
    review = result.get('learning_review') or {}
    if any(map(review.get, ('pending', 'missing_label', 'empty_label'))):
        info(learning_review_line(review) + _say(' İncelemek için {beyin} learn --review'))
    freshness = result.get('knowledge_freshness')
    if isinstance(freshness, dict):
        unavailable = freshness.get('status') == 'unavailable'
        (show if unavailable else info)(_say('Son bilgi damıtması: ' + (
            'ölçülemedi ({why}); daha sonra tekrar deneyin.' if unavailable else
            'henüz kavram notu damıtılmadı (toplam {receipts_since:0} oturum kaydı; çalıştıkça oluşur)'
            if freshness.get('last_distilled_at') is None else
            ('{days_ago} gün önce' if freshness.get('days_ago') else 'bugün') + ' (o tarihten beri {receipts_since:0} oturum kaydı)'),
            freshness, why=freshness.get('error') or 'hata'))
    tell(info, result.get('receipt_refs') or {}, 'missing', 'Oturum kayıtlarındaki yollar (bilgi): {refs} bağlantıdan {missing} '
         'tanesinin dosyası bulunamadı ({receipts} kayıtta). Not taşınmış, adı değişmiş ya da silinmiş olabilir; eski kayıtlar '
         'değiştirilmez, bir şey yapmanıza gerek yok.')
    scheduled = result.get('scheduled_check') or {}
    if scheduled.get('status') == 'ok':
        info(_say('Zamanlanmış denetim (bilgi): son kontrol {age_hours:?} saat önce, sağlıklı.', scheduled))
    elif scheduled.get('status') in ('needs_attention', 'error'):
        found = _part(scheduled, 'issues')
        kinds = ', '.join(f'{label} ({found[kind]})' for kind, label in _SCHEDULED_ISSUES if kind in found)
        # sync does not list managed file changes or damaged files; doctor does. A mixed record still starts with sync.
        show(_say('Zamanlanmış denetim: son kontrol {age_hours:?} saat önce, ' + (
            'denetim tamamlanamadı' if scheduled['status'] == 'error' else 'dikkat gerekiyor' + (' ({kinds})' if kinds else '')) +
            '. Ayrıntı için: {beyin} {detail}; düzelttikten sonra kaydı yenilemek için: {beyin} scheduled-check', scheduled,
            kinds=kinds, detail='doctor' if found and set(found) <= {'managed_files', 'damaged_files'} else 'sync'))
    info(*_thread_count_lines(scheduled.get('threads'), py_cmd + ' beyin.py'))
    for conflict in result.get('instruction_conflicts', []):
        show(_say('Talimat çelişkisi: {file} içinde V2 derleyici ifadesi var ("{snippet:}"). Bu metin V3 ajan damıtmasıyla '
                  'çelişiyor; eski derleyici talimatlarını kaldırın.', conflict))
    tell(show, result, 'receipt_view_conflicts', 'Oturum özeti görünümü çakışması: {views}. Görünümleri arşivleyip yeniden '
         'üretmek için: {beyin} sync --recover-views', views=[row['source'] for row in result.get('receipt_view_conflicts') or []])
    layer = result.get('katman', {})
    for row in layer.get('degisen_yonetilen', []):
        show(_say('Yönetilen dosya {what}: {path}' + ('. {hint}' if row.get('hint') else ''), row,
                  what={'deleted': 'silinmiş', 'unreadable': 'okunamadı'}.get(row['reason'], 'değişmiş')))
    tell(info, layer, 'skill_ekleri', 'Yerel beceri ekleri (.agents/skills-local/): {rows}', rows=[
        row['skill'] + (' (beceri bulunamadı)' if row['yetim'] else '') for row in layer.get('skill_ekleri', [])])
    tell(info, layer, 'diger_hooklar', 'Başka kancalar (bilgi): {rows}. {diger_hooklar_notu:}', rows=[
        _say('{file} {event} ({handler})', row) for row in layer.get('diger_hooklar', [])])
    if result.get('skill_conflicts'):
        show(skill_conflict_line(result['skill_conflicts']))
    tell(show, result, 'skill_copies_behind', 'Kopyası geride kalan beceriler (bilgi): {skill_copies_behind}. İstemciler eski metni '
         'okuyor olabilir. Eşitlemek için {beyin} skill-sync çalıştırın.')
    tell(info, result, 'skill_unmanaged', 'Beceri klasöründeki yönetilmeyen girdiler (bilgi): {skill_unmanaged}; bir şey yapmanıza '
         'gerek yok.')
    tell(info, result, 'excluded_components', 'Hariç tutulan bileşenler: {excluded_components}.')
    if result.get('pending_exclusions') or result.get('exclusions_pending'):
        show(_say('Hariç tutma değişikliği bekliyor ({pending_exclusions:}): daha yeni bir sürüme güncellenince uygulanır; aynı '
                  'sürümde beyin.py update bunu uygulamaz. Hemen uygulamak için resmi paketin kurucusunu (scripts/install_v3.py) '
                  'aynı --vault ve --state ile çalıştırın.', result))
    tell(show, result, 'exclusions_error', '.beyin-exclusions.json geçersiz; düzeltilene kadar güncelleme durur: {exclusions_error}')
    hygiene = result.get('companion_hygiene') or {}
    if hygiene.get('status') == 'unavailable':
        show(_say('Hafıza hijyeni ölçülemedi ({error:hata}); daha sonra tekrar deneyin.', hygiene))
    for label, entry in _companion_hygiene_entries(hygiene, result.get('sync_warnings')):
        sized = isinstance(entry.get('chars'), int) and isinstance(entry.get('limit'), int)
        # companion-compact only works on the main companion folder.
        show(_say('Hafıza hijyeni: {label}' + (' {chars} karakter (sınır {limit}). ' if sized else ' sınırı aşıyor. ') + (
            'companion-compact yalnız ana companion klasörünü kısaltır, bu proje dosyasını kapsamaz; ajanınızdan eski kayıtları '
            'silmeden ayrı bir arşiv notuna taşımasını isteyin.' if '/' in label else
            'Ajanınıza "{beyin} companion-compact" çalıştırmasını söyleyin; eski kayıtlar arşive taşınır, metin silinmez.'),
            entry, label=label))
    tell(info, (hygiene.get('files') or {}).get('Threads.md') or {}, 'parked', 'Beklemede (bilgi): Threads.md içinde {parked} konu, '
         '{parked_chars:?} karakter; açılışta gösterilmez, arşive taşınmaz.')
    storage = result.get('state_storage') or {}
    tell(info, storage, 'compact_suggested', 'Yerel indeks (bilgi): {size} MB, bunun {free} MB boş alan. Diske geri vermek için: '
         '{beyin} state-compact', size=megabytes(storage.get('database_bytes')), free=megabytes(storage.get('free_bytes')))
    rules = result.get('companion_rules_opening') or {}
    if rules.get('status') == 'stale':
        show(_say('Kurallar.md kaynak doğrulaması güncel değil (bilgi); açılış ölçümü için {beyin} sync çalıştırın.'))
    if rules.get('status') == 'clipped':
        show(*clipped_rules_lines(rules, rules['budget']))
    for project in rules.get('project_rules') or []:
        source = plain_text(project.get('source') or project.get('project') or 'Kurallar.md')
        if project.get('status') == 'stale':
            show(_say('Proje Kurallar.md kaynak doğrulaması güncel değil (bilgi): {where}; açılış ölçümü için {beyin} sync '
                      'çalıştırın.', where=source))
        elif project.get('status') == 'clipped':
            show(*clipped_rules_lines(project, rules.get('budget'), source))
    checked, total = rules.get('project_rules_checked'), rules.get('project_rules_total')
    if isinstance(checked, int) and isinstance(total, int) and checked < total:
        info(f'Proje Kurallar.md ölçümü ilk {checked} dosyayla sınırlı (bilgi): {total} dosyanın {total - checked} tanesi ölçülmedi.')
    companion = result.get('companion_opening')
    starved = _part(result, 'companion_opening').get('status') == 'warn'
    for line in companion_opening_lines(companion):
        (show if starved or line.startswith('Sabitlenmiş') else info)(line)
    show(*project_rule_diagnosis_lines(result.get('project_rule_diagnosis')))
    references = result.get('instruction_references') or {}
    if references.get('status') == 'unavailable':
        show(_say('Talimat ve beceri bağlantı denetimi tamamlanamadı (bilgi): {error:bilinmeyen hata}.', references))
    else:
        dead = [_say('{file}:{line} -> {target}', entry) for entry in references.get('dead') or ()][:3]
        tell(show, references, 'dead_count', 'Talimat ve beceri dosyalarında kırık bağlantı (bilgi): {links}{more}.', links=dead,
             more=_more((references.get('dead_count') or 0) - len(dead), 'tane'))
    supersedes = result.get('supersedes') or {}
    show(*supersedes_lines(supersedes.get('dead'), supersedes.get('dead_count'), supersedes.get('dead_private_count')))
    info(*privacy_summary_lines(result))
    show(*remote_only_line((result.get('privacy') or {}).get('remote_only_notes')))
    boundary = result.get('boundary') or {}
    for finding in boundary.get('findings') or []:
        code = str(finding).split(':', 1)[0]
        if code in _BOUNDARY_TEXTS:
            text, limit = _BOUNDARY_TEXTS[code]
            show(_say('Kök sınırı (bilgi): ' + text, {key: rows[:limit] for key, rows in boundary.items() if isinstance(rows, list)}))

    def rows_of(name, key, listed, count, text):
        """A counted list of notes: the first names, the private ones only as a number."""
        part = result.get(name) or {}
        tell(show if name == 'review' else info, part, count + '_count', text + ': {rows}.', rows=named_rows(
            [_say(listed, entry) for entry in part.get(key) or []], part.get(count + '_count') or 0, part.get(count + '_private_count')))

    rows_of('review', 'due', '{source} ({days_overdue} gün)', 'due', 'Yeniden bakma tarihi gelen not (review_at, bilgi)')
    rows_of('review', 'invalid', '{source}', 'invalid', 'Gerçek tarih olmayan review_at (bilgi)')
    rows_of('closed_tasks', 'closed', '{source} ({days_old} gün)', 'closed',
            '{days:30} günden eski kapalı görev tasks/ altında duruyor (bilgi, taşıma sizin kararınız)')
    rows_of('word_cap', 'over', '{file} ({words} kelime)', 'over', 'Kelime tavanını ({cap}) aşan not (bilgi)')
    promo = result.get('promotion') or {}
    tell(info, promo, 'hot', 'Sıcak klasörler (son {window_days:30} gün dokunma): {rows}', rows=[
        _say('{folder} ({touches})', entry) for entry in promo.get('hot') or ()][:3])
    tell(info, promo, 'cold', 'Soğuk klasörler (terfi kararı sizin): {rows}', rows=[
        _say('{folder} ({days_quiet} gün)', entry) for entry in promo.get('cold') or ()][:3])
    waiting = [entry for entry in (result.get('inbox') or {}).get('folders') or [] if entry.get('attention') or entry.get('error')]
    if waiting:
        (show if any(entry.get('error') for entry in waiting) else info)(_say(
            'Gelen kutusunda bekleyen (bilgi, işleme kararı sizin): {rows}{more}.', more=_more(len(waiting) - 3, 'klasör'), rows=[
                _say('{folder} (okunamadı: {error})' if entry.get('error') else '{folder} ({notes} not, en eskisi {oldest_days} gün)', entry)
                for entry in waiting[:3]]))
    for key, on, file, what in (
            ('parallel_sessions', 'Paralel oturum bildirimi: açık (son 45 dakikada etkin {active:0} oturum işareti)',
             'parallel-sessions.json', 'paralel oturum bildirimi'),
            ('context_dedupe', 'Oturum içi tekrar önleme: açık ({sessions:0} oturum defteri)',
             'context-dedupe.json', 'oturum içi tekrar önleme')):
        part = result.get(key) or {}
        if not tell(info, part, 'enabled', on) and part.get('valid') is False:
            show(f'{file} geçersiz; {what} kapalı sayılıyor, dosyayı kontrol edin.')
    usage = _part(result, 'note_usage')
    if usage.get('tracked', 0) > 0:
        info(_say('Not kullanım takibi: {tracked} kayıt, {dead_weight_count:0} hiç kullanılmayan not, geri bildirim [faydalı: {ok:0}, '
                  'yanlış: {wrong:0}, eskimiş: {stale:0}]', {**usage.get('feedback_totals', {}), **usage}))

    queue = result.get('mutation_queue') or {}
    if queue.get('valid') is False:
        show('mutation-queue-settings.json geçersiz; çevrimdışı kuyruk kapalı sayılıyor, dosyayı kontrol edin.')
    if queue.get('enabled') or queue.get('queue_exists'):
        text = 'Çevrimdışı işlem kuyruğu: {state} '
        if queue.get('status') == 'invalid':
            text += '(kuyruk dosyası okunamadı)'
        else:
            text += '({pending_count:0} bekleyen, {conflict_count:0} çakışma, {failed_count:0} başarısız)'
            if queue.get('pending_count'):
                text += '; kasaya uygulamak için: {beyin} mutation-queue --replay'
            reviewed = [name for name in ('conflict', 'failed') if queue.get(name + '_count')]
            if reviewed:
                text += ('; incelemek için: {beyin} mutation-queue --list' + (' --status ' + reviewed[0] if len(reviewed) == 1 else '') +
                         '; inceledikten sonra kayıt kimliğiyle --retry ya da --dismiss')
        (show if _queue_needs_action(queue) else info)(_say(text, queue, state=_on(queue.get('enabled'))))
    devices = result.get('devices') or {}
    if devices.get('valid') is False:
        show('devices.json geçersiz; çoklu cihaz düzeni kapalı sayılıyor, dosyayı kontrol edin.')
    elif devices.get('enabled'):
        info(_say('Çoklu cihaz: {level:?}' + (' / {phone_sync}' if devices.get('phone_sync') else ''), devices))
        if _positive(devices.get('stash_count')):
            show(_say('Çoklu cihaz uyarısı: Git stash içinde bekleyen {stash_count} kayıt var; senkron veya sıkıştırma öncesi `git '
                      'stash list` ile kontrol edin.', devices))
        rules = _part(devices, 'gitattributes')
        tell(show, rules, 'archive_union_conflict', 'Çoklu cihaz uyarısı: .gitattributes içinde `**/Arşiv/*.md merge=union` kuralı '
             'var; arşiv kapanışlarını bozabileceği için `**/Arşiv/*.md -text` kullanın (bkz. {docs}MULTI-MACHINE.md).')
        if _gitattributes_incomplete(rules):
            missing = [rule for key, rule in (('receipts_no_text', 'receipts/** -text'),
                                              ('archive_no_text', '**/Arşiv/*.md -text')) if not rules.get(key)]
            show(_say('Çoklu cihaz uyarısı: .gitattributes ' + (
                'okunamadı. Erişim iznini ve dosyanın en fazla 1 MiB boyutunda normal bir dosya olduğunu kontrol edin.'
                if rules.get('unavailable') else
                'dosyası eksik; önerilen kuralları ekleyin (receipts/** -text, **/Arşiv/*.md -text ve Last-Session.md, Journal.md, '
                'Kararlar.md için merge=union; bkz. {docs}MULTI-MACHINE.md).' if not rules.get('exists') else
                'içinde eksik kurallar var ({missing}); önerilen kuralları ekleyin (bkz. {docs}MULTI-MACHINE.md).'),
                missing=missing + list(rules.get('missing_union_rules') or [])))
    index_scope = result.get('index_exclusions') or {}
    broken = index_scope.get('error') or index_scope.get('status') == 'unavailable'
    (show if broken else info)(*index_exclusion_lines(index_scope))
    for key, found, advice in (
            ('vendored_hint', 'İndeks kapsamı (bilgi): başka projelerin kod kopyası gibi görünen klasörlerde ',
             'Sizin notunuz değilse indeks dışında tutun: '),
            ('archive_hint', 'Arşiv kapsamı (bilgi): arşiv klasörlerinde emekli edilmemiş (canlı sayılan) ',
             'Bağlamdan uzak tutmak için notlara "status: archived" yazın veya klasörü indeks dışında tutun: ')):
        hint = index_scope.get(key) or {}
        dirs = hint.get('dirs') or []
        if tell(show, hint, 'notes', found + '{notes} not indeksli ({rows}' + (
                ' ve başka klasörler' if len(dirs) > 3 or hint.get('truncated') else '') + '). ' + advice + '{beyin} preferences ',
                rows=[_say('{dir}: {notes}', entry) for entry in dirs[:3]]):
            lines[-1] += index_exclude_arguments(hint.get('names') or [])
    show(*sensitive_review_lines(index_scope, py_cmd), *state_location_lines(result.get('state_location')),
         *receipt_line_endings_lines(result.get('receipt_line_endings')))
    if backup := result.get('backup'):
        info(_say('Yedek (bilgi): ' + (
            'Git uzak adresi ayarlı; güncel ve geri yüklenebilir ikinci kopya doğrulanmadı. ' if backup.get('status') == 'remote_configured' else
            'Bu kasanın ikinci kopyası doğrulanamadı; başka yolla aldığınız yedek burada görünmez. Disk arızasına karşı ayrı bir '
            'kopya tutun. Nasıl yapılır: ') + '{docs}BACKUP.md'))

    paths = result.get('hook_paths') or {}
    missing, stale = paths.get('missing') or [], paths.get('stale') or []
    for row in missing:
        show(_say("Beyin'in kanca (hook) kaydı silinmiş: {file} ({events}). Hafıza bu istemcide o olaylarda çalışmaz. Geri eklemek "
                  'için: {beyin} hook-reconcile. Bilerek kaldırdıysanız kasadaki .beyin-parts.json dosyasının "parts" bölümünde '
                  'hooks/{client} için "off", kendi kancanız Beyin\'i çağırıyorsa "replaced" yazın.', row,
                  client=_HOOK_FILE_CLIENTS.get(row['file'], '')))
    unread = [row['file'] for row in stale if row.get('reason') == 'unreadable']
    if unread:
        show(_say('Kanca (hook) dosyası okunamadı: {files}. İçindeki yazım hatasını ya da erişim iznini düzeltin; o zamana kadar bu '
                  'istemcide hafıza çalışmaz.', files=unread))
    moved = len(stale) - len(unread)
    if paths.get('status') == 'stale' and (moved or not (unread or missing)):
        foreign = any(str(warning).startswith('pinned_state_not_absolute')
                      for warning in (result.get('state_location') or {}).get('warnings') or [])
        show(_say('Kanca (hook) yolları başka bir kuruluma işaret ediyor ({moved} eski yol). Güncellemek için: {beyin} hook-reconcile' +
                  ('. Aynı kasa klasörünü iki işletim sistemi kullanıyorsa önce okuyun: {docs}MULTI-MACHINE.md' if foreign else ''),
                  moved=moved))
    show(*missing_registration_lines(result))
    bridges = result.get('global_bridge_paths') or {}
    if bridges.get('status') == 'stale':
        rows = [row for row in bridges.get('stale', []) if row.get('harness') in ('claude', 'codex', 'antigravity', 'opencode')]
        moved = {row['harness'] for row in rows if row.get('reason') != 'python_missing'}
        gone = {row['harness'] for row in rows} - moved  # reinstalling a moved bridge renews its Python too
        if gone:
            show(_say('Genel köprünün komutundaki Python artık yok (bilgi): {gone}. Bu istemcilerde köprü hiçbir klasörde çalışmaz. Kapı '
                      'ile kurduysanız {beyin} kapi kur, proje köküyle kurduysanız önceki seçimlerle {beyin} bridge --harness ... '
                      '--install çalıştırın.', gone=sorted(gone)))
        if moved or not gone:
            show(_say('Genel köprü yolları eski kuruluma işaret ediyor (bilgi): {commands}. Yeni kasa içinden, Kapı ile kurduysanız '
                      '{beyin} kapi kur çalıştırın, proje köküyle kurduysanız önceki --project-root, --event ve --context-chars '
                      'seçimlerini koruyarak yeniden kurun. Genel ayarlar değiştirilmedi.',
                      commands=[f'bridge --harness {harness} ... --install' for harness in sorted(moved)]))
    pointer = result.get('antigravity_pointer') or {}
    if pointer.get('status') == 'legacy_paths':
        show(_say('Antigravity GEMINI.md dosyasında eski sürümden kalan köprü bloğu var (bilgi): bu blok vault konumunu ve proje '
                  'köklerini her Antigravity çalışma alanına gösterir. ' + {
                      'mine': 'Önceki --project-root, --event ve --context-chars seçimlerini koruyarak bridge --harness antigravity '
                              '... --install komutunu yeniden çalıştırın; blok yerinde yenilenir, .bak yedeği alınır.',
                      'absent': 'Köprüyü kullanmıyorsanız {beyin} bridge --harness antigravity --uninstall bloğu kaldırır; '
                                'kullanıyorsanız köprüyü önceki seçimlerle --install ile yeniden kurun.'}.get(
                          pointer.get('owner'), 'Antigravity köprüsü bu kasaya ait değil: köprüyü kuran kasadan önceki seçimlerle '
                          '--install komutunu yeniden çalıştırın ya da --uninstall ile kaldırın.') +
                  ' Genel ayarlar değiştirilmedi.'))
    elif pointer.get('status') == 'manual_cleanup':
        show('Antigravity GEMINI.md dosyası elle temizlenmeli (bilgi): eşi olmayan bir köprü işareti, blok '
             'dışında eski bir "Vault konumu (veri):" satırı ya da düzenli dosya olmayan bir yol var; eski '
             'proje yolları orada kalmış olabilir. Köprü bu dosyaya dokunmaz: ~/.gemini/config/GEMINI.md '
             'içindeki eski köprü satırlarını ve aralarındaki yolları silin, köprüyü kullanıyorsanız sonra '
             '--install komutunu yeniden çalıştırın. Genel ayarlar değiştirilmedi.')
    tracked = result.get('tracked_machine_files') or {}
    if tracked.get('status') == 'warning':
        show(_say('Git makineye özel kurulum dosyalarını izliyor (bilgi): {tracked:}. Her makinenin kendi yedeğini koruyarak bu rehberi '
                  'inceleyin, otomatik değişiklik yapılmadı: {docs}MULTI-MACHINE.md', tracked))
    elif tracked.get('status') == 'unavailable':
        show('Git kontrolü (bilgi): ' + {
            'sparse_checkout_or_index': 'Kısmi Git çalışma alanı olduğu için kurulum dosyaları denetlenemedi; sorun yaşıyorsanız Git ayarlarını kontrol edin.',
            'git_timeout': 'Git zamanında yanıt vermediği için kurulum dosyaları denetlenemedi; daha sonra tekrar deneyin.',
        }.get(tracked.get('reason'), 'Git bilgisi okunamadığı için kurulum dosyaları denetlenemedi; sorun yaşıyorsanız Git durumunu kontrol edin.'))
    scopes = result.get('project_scopes') or {}
    if scopes.get('status') == 'error' and scopes.get('error'):
        show(_say('Proje kapsamları (.beyin-projects.json) geçersiz: {error}. Dosyayı düzeltin.', scopes))
    elif scopes.get('status') in ('error', 'warning'):
        # Entry-level problems: name each entry instead of a bare "hata" (#419).
        details = [text for key, text in (
            ('missing_folders', 'kasada bulunamayan klasörler: {missing_folders}'),
            ('duplicate_folders', 'birden fazla projeye atanan klasörler: {duplicate_folders}'),
            ('invalid_entries', 'geçersiz girdiler: {invalid_entries}')) if scopes.get(key)]
        if scopes.get('duplicate_folders') or scopes.get('invalid_entries'):
            details.append('bu girdiler atlanıyor, adlandırdıkları kasa klasörleri hiçbir projeye açılmıyor' +
                           (' ve shared_unscoped düzeltilene kadar kapalı' if scopes.get('shared_unscoped') else ''))
        show(_say('Proje kapsamları (.beyin-projects.json) dikkat gerektiriyor: ' + '; '.join(details) +
                  '. Düzenlemek veya temizlemek için: {beyin} project-scope prune', scopes))
    if attention_count > 0:
        info('Ajanınıza "beyin doktor" diyerek ayrıntıyı inceletebilirsiniz.')
    updates = update_lines(result.get('updates', {}))
    show(*updates)
    quiet.update(row for row in updates if not row.startswith(('Yeni sürüm: ', 'Güncellemek için: ', 'Tamamlanmamış ')))
    if brief and 'project_rule_diagnosis' not in result:  # doctor --query asked for that part
        lines = [line for line in lines if line not in quiet]
        if attention_count or len(lines) > len(opening):
            lines.append(_say('Tüm ayrıntılar için: {beyin} doctor --human'))
    return lines


def result_text(result, command, installed_version, brief):
    status = result.get('status', '')
    if command == 'scheduled-check' and 'status' in result:
        # Exit 4 (needs attention) prints here like a finished check: the check ran and found something.
        lines = [_say('Zamanlanmış denetim' + {
            'ok': ': sağlıklı.',
            'needs_attention': ': kontrol gerektiren bir sorun var; ayrıntı için beyin.py doctor.',
            'already_running': ': başka bir denetim hala çalışıyor; bu koşu atlandı.',
            'error': ' tamamlanamadı ({error:?}); beyin.py doctor ile bak.'}.get(status, ': {code}'), result, code=ascii_text(status))]
        notification = {'shown': 'Bildirim gönderildi.',
                        'failed': 'Bildirim gönderilemedi.',
                        'unavailable': 'Bu makinede bildirim aracı yok.'}.get(result.get('notification'))
        if notification:
            lines.append(notification)
        if status == 'needs_attention' and result.get('session_notice_pending') is True:
            lines.append('Sonraki ajan oturumunun açılışında da tek satır olarak söylenecek.')
        lines.extend(map(turkish_to_ascii, _thread_count_lines(result.get('threads'), 'beyin.py')))
        return '\n'.join(lines)
    if command == 'learn' and 'pending' in result:
        return '\n'.join([
            learning_review_line(result),
            *(_say('{occurrences} kayıt, {session_count} bilinen oturum. {source}', item) for item in result['items']),
            *('Etiketsiz kayıt. ' + plain_text(source) for source in result['missing_sources']),
            *['İnceleme veya gösterilen liste sınırlı.'] * bool(result['truncated']),
            *[plain_text(result.get('next_step'))] * bool(result.get('next_step'))])
    if (command in ('devices', 'chat-trace') or (command == 'learn' and 'candidates' in result)
            or (command == 'workspace' and result.get('action') not in ('create', 'connect', 'disconnect', 'archive', 'unarchive'))):
        # No text form: the generic one-line summary would drop the list or setting that was asked for.
        return json.dumps(result, ensure_ascii=False, indent=2)
    if command == 'lint':
        return '\n'.join(lint_lines(result))
    if command == 'moc':
        # Its status "updated" is a rewritten map, not a Beyin version update.
        skipped = sum((result.get('skipped') or {}).values())
        return _say('İçerik haritası {action}: {file:?} ({indexed_notes_count:0} not, {categories_count:0} kategori).' +
                    (' Atlanan not: {count}; nedenleri için --json.' if skipped else ''), result, count=skipped,
                    action={'created': 'oluşturuldu', 'updated': 'güncellendi', 'unchanged': 'zaten güncel'}.get(status, status))
    if command == 'hook-reconcile':
        return '\n'.join(hook_reconcile_lines(result, status))
    if command == 'triage':
        from beyin_v3_triage import format_human
        return format_human(result)
    if command == 'selftest':
        if status == 'error':
            return (_say('Öz-denetim tamamlanamadı: {message:}', result) +
                    ('\n' + plain_text(result['hint']) if result.get('hint') else ''))
        if result.get('added'):
            return _say('Soru eklendi: {questions_path:}', result)
        if status == 'no_questions':
            return _say('Kasa öz-denetimi (selftest): soru dosyası bulunamadı ({questions_path:?}). {hint:}', result)
        missed = result.get('missed', [])
        lines = [_say('Kasa öz-denetimi (selftest): toplam {total:0} soru, geçen {passed:0}, kaçan {count}.', result, count=len(missed)),
                 _say('Kontroller: {controls_passed:0}/{controls_total:0} başarılı.', result)]
        if result.get('mode') == 'context':
            lines.append(_say('Bağlam bütçesi {budget} karakter. Kırpılan cevap sayısı {truncated}.', result))
        if result.get('regressed'):
            lines.append(f'UYARI: {len(result["regressed"])} soru önceki koşuya göre geriledi (eskiden geçiyordu, şimdi kaçtı)!')
        return '\n'.join(lines + [_say('  - Soru: "{query:?}" -> Beklenen: {expected_source:?}', miss) for miss in missed[:3]])
    if command == 'audit':
        from beyin_v3_audit import format_audit_human
        return format_audit_human(result)
    if command == 'jev':
        return '\n'.join(jev_status_lines(result) + jev_lines(result))
    if command == 'jev-audit':
        audit = result.get('audit', {})
        lines = ['Jev auto_context denetimi ' + ('etkinleştirildi' if audit.get('enabled') else 'devre dışı bırakıldı')
                 ] * bool(result.get('changed'))
        return '\n'.join(lines + [
            'Jev auto_context denetimi: ' + _on(audit.get('enabled')),
            _say('Ayar dosyası: {path:?}', result),
            _say('Log dosyası: {log_path:?}', result),
            'Not puanları: ' + ('dahil' if audit.get('include_scores') else 'hariç'),
            'Topical puanı: ' + ('dahil' if audit.get('include_topical') else 'hariç')])
    if command == 'preferences':
        return '\n'.join(preference_lines(result))
    if command == 'recap':
        if isinstance(result.get('daily_summary'), dict):
            from beyin_v3_recap import format_human
            return format_human(result)
        # --since/--until select local calendar days (as daily/v3 is named); the --days window stays UTC.
        lines = [_say('Kaynaklı etkinlik: {start} - {through} ({zone}; ajan kayıtları, bağımsız doğrulanmış olgular değil)', result,
                      start=result['from'] or 'başlangıç sınırı yok', zone='yerel gün' if result.get('timezone') == 'local' else 'UTC')]
        if not result['items']:
            lines.append('Bu aralıkta tarihli kayıt yok.')
        for item in result['items']:
            withheld = item.get('refs_withheld') or {}
            lines += [_say('\n{when}  {summary}', item, when=item.get('day') or item['created_at'][:10]),
                      _say('Kaynak: {source}', item),
                      *('  - ' + plain_text(ref) for ref in item.get('refs', [])),
                      *(_say(text, withheld) for key, text in (('private', '  ({private} özel kaynak bağlantısı gizlendi)'),
                                                               ('missing', '  ({missing} kaynak artık yok)')) if withheld.get(key))]
        sync = result.get('source_sync', {})
        return '\n'.join(lines + [_say(text, result) for present, text in (
            (result['truncated'], 'Yalnız en yeni {shown}/{total} kayıt gösterildi; --limit ile artırabilirsin.'),
            (result['undated_omitted'], '{undated_omitted} tarihsiz/eski biçimli kayıt atlandı.'),
            (result.get('missing_source_omitted'), '{missing_source_omitted} kaydın makbuz dosyası artık yok; atlandı.'),
            (result.get('partial') or sync.get('status') == 'degraded', 'Uyarı: kaynak eşitlemesi kısmi; ayrıntı için --json kullan.'),
            (any(w.get('kind') == 'receipt_view' for w in sync.get('warnings', [])),
             'Uyarı: receipt view yerel düzenlemesi korundu; arşivleyip yenilemek için beyin.py sync --recover-views kullan.'))
            if present])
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
        return '\n'.join(companion_compact_lines(result, status))
    if command == 'state-compact':
        return '\n'.join(state_compact_lines(result, status))
    if command == 'feedback':
        if isinstance(result.get('notes'), list):
            return '\n'.join([f"ok'dan çok wrong/stale işaretli not: {len(result['notes'])}"] + [
                _say('- {source:?}: ok={ok:0}, wrong={wrong:0}, stale={stale:0}', item) for item in result['notes']])
        if result.get('success'):
            return _say('Geri bildirim kaydedildi ({target:?} -> {verdict:?}): ok={ok:0}, wrong={wrong:0}, stale={stale:0}',
                        {**result.get('feedback', {}), **result})
        return f"Geri bildirim kaydedilemedi: {result.get('message') or result.get('error', 'unknown error')}"
    if command == 'checkpoint':
        return '\n'.join(checkpoint_lines(result))
    if command == 'mutation-queue':
        if isinstance(result.get('enabled'), bool):
            return _say('Çevrimdışı mutasyon kuyruğu: {state}; {pending_count:0} bekleyen, {conflict_count:0} çakışma, '
                        '{failed_count:0} başarısız.', result, state='açık' if result['enabled'] else
                        'kapalı (açmak için: beyin.py mutation-queue --enable)')
        if 'replayed' in result:
            text = _say('Kuyruk yeniden çalıştırıldı: {applied:0} uygulandı, {conflicts:0} çakışma, {failed:0} başarısız.', result)
            if result.get('source_sync', {}).get('status') in ('error', 'degraded', 'conflict'):
                text += ('\nKaynak eşitlemesi dikkat gerektiriyor; tanılamak ve indeksi yenilemek için '
                         'beyin.py sync çalıştır. Uygulanan kayıtları yeniden kuyruğa ekleme.')
            return text
        if 'pruned' in result:
            return _say('Kuyruktan {pruned} kayıt temizlendi; {remaining:0} kayıt kaldı.', result)
        if result.get('mutation_id'):
            return _say('Kuyruk kaydı {mutation_id}: {status:}' + (' (zaten kuyrukta)' if result.get('duplicate') else '') + '.', result)
    if command == 'doctor':
        return '\n'.join(doctor_lines(result, installed_version, brief))
    if command == 'project-scope' and (lines := project_scope_lines(result, status)):
        return '\n'.join(lines)
    if command == 'bridge' and status in ('installed', 'uninstalled'):
        return '\n'.join(bridge_lines(result, status == 'installed'))
    if command == 'context':
        records = result.get('records', [])
        lines = ['\n\n'.join(plain_text(r.get('source', '')) + '\n' + terminal_text(r.get('text', '')) for r in records) or
                 'Eşleşen not bulunamadı. Daha az sözcükle ya da notun başlığıyla yeniden arayın.']
        lines += [plain_text(result[note]) for note in ('incomplete', 'hint') if result.get(note)]
    elif command in ('sync', 'recover-views'):
        lines = sync_lines(result) if status else ['İşlem sonucu: tamamlandı']
        if result.get('recovered_views'):
            lines.append('Çakışan receipt görünümleri arşivlendi ve yeniden üretildi:')
            lines += [_say('  - {source} -> {archive}', item) for item in result['recovered_views']]
        lines += index_exclusion_lines(result.get('index_exclusions'), pruned=True)
        if command == 'sync':
            open_notes = _part(result, 'remote_only_notes')
            lines += (sync_copy_lines(result) + privacy_frontmatter_lines(result) +
                      remote_only_line(open_notes.get('count'), open_notes.get('sources') or ()))
        lines += supersedes_lines(result.get('supersedes_issues'), result.get('supersedes_issue_count'))
        lines += homepage_lines(result.get('workspace_homepages'))
        if command == 'sync' and isinstance(result.get('passages'), dict):
            lines += passage_cache_lines(result['passages'])
    else:
        lines = [f'İşlem sonucu: {status or "tamamlandı"}']
    if command == 'skill-sync' and status == 'off' and result.get('note'):
        lines.append(plain_text(result['note']))
    lines += evidence_lines(result)
    if command == 'receipt' and _part(result, 'learning').get('hint'):
        lines.append(plain_text(result['learning']['hint']))
    if result.get('view_conflicts'):
        lines.append(_say('Receipt görünümleri korundu: {views}. Kurtarma: beyin.py sync --recover-views',
                          views=[row['source'] for row in result['view_conflicts']]))
    return '\n'.join(lines)


_FROM_ENTRY = ('DOCS_URL', 'OUTSIDE_PARTS', '_BIDI_CONTROLS', '_names', '_part', 'plain_text', 'python_command',
               'terminal_text', 'turkish_to_ascii', 'update_lines')


def connect(entry):
    """This module with beyin.py's helpers. One that a beyin.py of another release lacks is a KeyError, before any text.

    Last in the file, so a file cut short has no connect."""
    globals().update({name: entry[name] for name in _FROM_ENTRY})
    return sys.modules[__name__]
