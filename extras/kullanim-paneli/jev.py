"""Jev özeti: çağrı günlüğü (jev-calls.jsonl) ve Jev durumu. Yalnız okur, kimlik dosyasına dokunmaz.

Kaynak: <state klasörü>/jev-calls.jsonl, satır başına bir JSON. Dosya yoksa ya da boşsa özet boş döner.
Durum: salt okunur jev.json / jev.disabled denetimi; sağlayıcı kimliğine (env_file ve anahtar değişkenleri) bakılmaz.
"""
from datetime import datetime
import json
import math
import os
from pathlib import Path
import time

LOG_NAME = 'jev-calls.jsonl'
DAYS = 14
PRICE_NAME = 'jev-fiyat.json'
FEATURE_ORDER = ('context', 'review', 'answer', 'auto_context')
DEFAULT_MODE = 'off'
DEFAULT_PROVIDER = 'typesafe'
DEFAULT_FEATURES = ('context', 'review', 'answer')
SHADOW_ONLY_PROVIDERS = ('laya',)
MAX_CONFIG_BYTES = 16000


def _percentile(values, q):
    """En yakın sıra yöntemi; boş listede None."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(-(-q * len(ordered) // 1)) - 1))]


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _local_dt(value):
    """Epoch saniyesini yerel datetime'a çevirir; bozuk, sonlu olmayan veya aralık dışı değerde None."""
    ts = _num(value)
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(ts)
    except (OSError, OverflowError, ValueError, TypeError):
        return None


class DosyaHatasi(Exception):
    """Hangi dosyanın nesi bozuk ve tek sonraki adım; içeriği yazılmaz."""


def read_calls(state):
    """Geçerli Jev çağrı satırlarını okur; bozuk satırı, kalibrasyon olaylarını ve yokluğu atlar."""
    path = Path(state) / LOG_NAME
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    except UnicodeError:
        raise DosyaHatasi(f'{path} UTF-8 değil. Dosyayı başka bir klasöre taşıyın; panel yeni kayıtlarla sürer.') from None
    calls = []
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict) and _local_dt(row.get('at')) is not None and row.get('purpose'):
            calls.append(row)
    return calls


def _read_status(state_path):
    """Salt okunur Jev durum özeti; env_file veya ortam değişkeni kimliklerine asla bakmaz."""
    disabled = (state_path / 'jev.disabled').exists() or os.environ.get('BEYIN_JEV_DISABLE') == '1'
    cfg_path = state_path / 'jev.json'
    if not cfg_path.exists():
        return {'mode': 'off', 'saved_mode': 'off', 'configured': False, 'kill_switch': disabled}
    raw = None
    if not cfg_path.is_symlink():
        try:
            if cfg_path.stat().st_size <= MAX_CONFIG_BYTES:
                raw = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, RecursionError):
            raw = None
    if not isinstance(raw, dict):
        return {
            'mode': 'off',
            'saved_mode': 'off',
            'configured': True,
            'kill_switch': disabled,
            'provider': None,
            'key_present': None,
            'automatic_model_calls': False,
            'features': {name: False for name in FEATURE_ORDER},
        }
    saved_mode = raw.get('mode') if raw.get('mode') in ('off', 'shadow', 'on') else DEFAULT_MODE
    provider = raw.get('provider')
    provider = provider if isinstance(provider, str) and provider.strip() else DEFAULT_PROVIDER
    mode = 'shadow' if provider in SHADOW_ONLY_PROVIDERS and saved_mode == 'on' else saved_mode
    if disabled:
        mode = 'off'
    raw_features = raw.get('features') if 'features' in raw else list(DEFAULT_FEATURES)
    if not isinstance(raw_features, list):
        raw_features = []
    features = {name: (name in raw_features) for name in FEATURE_ORDER}
    for name in raw_features:
        if isinstance(name, str) and name not in features:
            features[name] = True
    return {
        'mode': mode,
        'saved_mode': saved_mode,
        'configured': True,
        'kill_switch': disabled,
        'provider': provider,
        'key_present': None,
        'automatic_model_calls': mode != 'off' and bool(features.get('auto_context')),
        'features': features,
    }


def status(state, cli=None):
    """Mod ve özellikler. Sağlayıcı kimliğine bakmaz; hata olursa nedeni döner, panel yine de açılır."""
    del cli  # Durum bilgisi env_file ve anahtar değişkenlerine dokunmadan salt okunur jev.json'dan alınır.
    state_path = Path(state)
    try:
        raw = _read_status(state_path)
    except Exception as exc:  # noqa: BLE001 - durum okunamasa da günlük özeti gösterilir
        return {'okunamadi': type(exc).__name__}
    features = raw.get('features') or {}
    return {
        'mod': raw.get('mode'),
        'kayitli_mod': raw.get('saved_mode'),
        'yapilandirildi': raw.get('configured'),
        'kill_switch': raw.get('kill_switch'),
        'saglayici': raw.get('provider'),
        'anahtar_var': raw.get('key_present'),
        'otomatik_model_cagrisi': raw.get('automatic_model_calls'),
        'ozellikler': [{'ad': name, 'acik': bool(features.get(name))} for name in FEATURE_ORDER if name in features]
                      + [{'ad': k, 'acik': bool(v)} for k, v in features.items() if k not in FEATURE_ORDER],
    }


def load_price(price_path=None):
    """jev-fiyat.json: dolar / milyon token. Dosya yoksa ya da değer sayı değilse None."""
    target = Path(price_path) if price_path is not None else (Path(__file__).resolve().parent / PRICE_NAME)
    try:
        raw = json.loads(target.read_text(encoding='utf-8-sig'))  # PowerShell 5.1 BOM yazar
    except (OSError, ValueError, RecursionError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}

    def pick(key):
        v = _num(raw.get(key))
        return v if v is not None and v >= 0 else None
    return {'input': pick('usd_per_million_input_tokens'), 'output': pick('usd_per_million_output_tokens')}


def _cost(inp, out, price):
    """Dolar maliyeti. Input fiyatı yoksa None. Output yalnız hem token hem fiyat varsa eklenir."""
    if price['input'] is None:
        return None
    total = inp * price['input'] / 1e6
    if out and price['output'] is not None:
        total += out * price['output'] / 1e6
    return total if math.isfinite(total) else None


def _bucket():
    return {'cagri': 0, 'input_token': 0, 'output_token': 0, 'gecikme': []}


def _fill(row, c):
    row['cagri'] += 1
    row['input_token'] += _num(c.get('input_tokens')) or 0
    row['output_token'] += _num(c.get('output_tokens')) or 0
    lat = _num(c.get('latency_ms'))
    if lat is not None:
        row['gecikme'].append(lat)


def _finish(row, price):
    row['usd'] = _cost(row['input_token'], row['output_token'], price)
    row['gecikme_medyan_ms'] = _median(row.pop('gecikme'))
    return row


def summary(state, cli=None, days=DAYS, now=None, day=None, hour=None, price_path=None):
    """day (YYYY-MM-DD) ve hour (0-23) yalnız kartları ve alt listeleri süzer; günlük ve saatlik seri süzülmez."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    first = today.fromordinal(today.toordinal() - days + 1)
    price = load_price(price_path=price_path)
    calls = read_calls(state)
    window = []
    for c in calls:
        dt = _local_dt(c['at'])
        if dt is not None and first <= dt.date() <= today:
            window.append((c, dt))
    per_day, per_hour = {}, {}
    purposes = set()
    for c, dt in window:
        purpose = str(c.get('purpose') or '?')
        purposes.add(purpose)
        row = per_day.setdefault(dt.strftime('%Y-%m-%d'), {**_bucket(), 'amac': {}})
        row['amac'][purpose] = row['amac'].get(purpose, 0) + 1
        _fill(row, c)
        _fill(per_hour.setdefault(dt.hour, _bucket()), c)
    gunluk = []
    for i in range(days):
        d = first.fromordinal(first.toordinal() + i).strftime('%Y-%m-%d')
        gunluk.append(_finish({'gun': d, **(per_day.get(d) or {**_bucket(), 'amac': {}})}, price))
    saatlik = [_finish({'saat': h, **(per_hour.get(h) or _bucket())}, price) for h in range(24)]

    sel = [c for c, dt in window
           if (not day or dt.strftime('%Y-%m-%d') == day) and (hour is None or dt.hour == hour)]
    by_purpose = {}
    for c in sel:
        _fill(by_purpose.setdefault(str(c.get('purpose') or '?'), _bucket()), c)
    amac_tablo = sorted(({'amac': k, **_finish(v, price)} for k, v in by_purpose.items()), key=lambda x: -x['cagri'])
    latencies = [_num(c.get('latency_ms')) for c in sel if _num(c.get('latency_ms')) is not None]
    codes = {}
    for c in sel:
        if c.get('code'):
            codes[str(c['code'])] = codes.get(str(c['code']), 0) + 1
    n = len(sel)
    degraded = sum(1 for c in sel if c.get('degraded'))
    hits = sum(1 for c in sel if c.get('cache_hit'))
    inp = sum(_num(c.get('input_tokens')) or 0 for c in sel)
    out = sum(_num(c.get('output_tokens')) or 0 for c in sel)
    son = []
    for c in sorted(sel, key=lambda x: -x['at'])[:100]:
        ci, co = _num(c.get('input_tokens')) or 0, _num(c.get('output_tokens')) or 0
        son.append({'at': c['at'], 'amac': str(c.get('purpose') or '?'), 'mod': c.get('mode'), 'gecikme_ms': _num(c.get('latency_ms')),
                    'input_token': ci, 'output_token': co, 'usd': _cost(ci, co, price), 'degraded': bool(c.get('degraded')),
                    'cache_hit': bool(c.get('cache_hit')), 'kod': c.get('code')})
    return {
        'dosya': str(Path(state) / LOG_NAME),
        'toplam_kayit': len(calls),
        'gun': days,
        'suzgec': {'gun': day, 'saat': hour},
        'durum': status(state, cli),
        'cagri': n,
        'pencere_cagri': len(window),
        'amaclar': sorted(purposes),
        'gunluk': gunluk,
        'saatlik': saatlik,
        'amac_tablo': amac_tablo,
        'son_cagrilar': son,
        'gecikme_medyan_ms': _median(latencies),
        'gecikme_p95_ms': _percentile(latencies, 0.95),
        'degraded': degraded,
        'degraded_oran': degraded / n if n else None,
        'hata_kodlari': sorted(({'kod': k, 'adet': v} for k, v in codes.items()), key=lambda x: -x['adet']),
        'hata_sayisi': sum(codes.values()),
        'cache_hit': hits,
        'cache_oran': hits / n if n else None,
        'input_token': inp,
        'output_token': out,
        'output_kayitli': any(_num(c.get('output_tokens')) is not None for c, _ in window),
        'usd': _cost(inp, out, price),
        'fiyat_var': price['input'] is not None,
        'fiyat': {'input': price['input'], 'output': price['output'], 'dosya': PRICE_NAME},
    }
