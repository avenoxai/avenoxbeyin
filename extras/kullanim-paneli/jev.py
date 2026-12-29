"""Jev özeti: çağrı günlüğü (jev-calls.jsonl) ve Jev durumu. Yalnız okur, kimlik dosyasına dokunmaz.

Kaynak: <state klasörü>/jev-calls.jsonl, satır başına bir JSON. Dosya yoksa ya da boşsa özet boş döner.
Durum: salt okunur jev.json / jev.disabled denetimi; sağlayıcı kimliğine (env_file ve anahtar değişkenleri) bakılmaz.
"""
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from math import ceil
import os
from pathlib import Path
from statistics import median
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


def _num(value):
    try:
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None
    except OverflowError:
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
        if isinstance(row, dict) and (at := _num(row.get('at'))) is not None and row.get('purpose'):
            try:
                datetime.fromtimestamp(at)
            except (OSError, OverflowError, ValueError):
                continue
            calls.append(row)
    return calls


def _read_status(state_path):
    """Salt okunur Jev durum özeti; env_file veya ortam değişkeni kimliklerine asla bakmaz."""
    disabled = (state_path / 'jev.disabled').exists() or os.environ.get('BEYIN_JEV_DISABLE') == '1'
    cfg_path = state_path / 'jev.json'
    configured = cfg_path.exists()
    raw = None
    if configured and not cfg_path.is_symlink():
        try:
            if cfg_path.stat().st_size <= MAX_CONFIG_BYTES:
                raw = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, RecursionError):
            pass
    saved_mode = mode = DEFAULT_MODE
    provider = None
    features = dict.fromkeys(FEATURE_ORDER, False) if configured else {}
    if isinstance(raw, dict):
        saved_mode = raw.get('mode') if raw.get('mode') in ('off', 'shadow', 'on') else DEFAULT_MODE
        provider = raw.get('provider')
        if not isinstance(provider, str) or not provider.strip():
            provider = DEFAULT_PROVIDER
        if not disabled:
            mode = 'shadow' if provider in SHADOW_ONLY_PROVIDERS and saved_mode == 'on' else saved_mode
        enabled = raw.get('features', list(DEFAULT_FEATURES))
        if isinstance(enabled, list):
            features.update((name, True) for name in enabled if isinstance(name, str))
    return {
        'mod': mode,
        'kayitli_mod': saved_mode,
        'yapilandirildi': configured,
        'kill_switch': disabled,
        'saglayici': provider,
        'anahtar_var': None,
        'otomatik_model_cagrisi': (mode != 'off' and features['auto_context']) if configured else None,
        'ozellikler': [{'ad': name, 'acik': value} for name, value in features.items()],
    }


def status(state, cli=None):
    """Mod ve özellikler. Sağlayıcı kimliğine bakmaz; hata olursa nedeni döner, panel yine de açılır."""
    del cli  # Durum bilgisi env_file ve anahtar değişkenlerine dokunmadan salt okunur jev.json'dan alınır.
    state_path = Path(state)
    try:
        return _read_status(state_path)
    except Exception as exc:  # noqa: BLE001 - durum okunamasa da günlük özeti gösterilir
        return {'okunamadi': type(exc).__name__}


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
    return total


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
    latencies = row.pop('gecikme')
    row['gecikme_medyan_ms'] = median(latencies) if latencies else None
    return row


def summary(state, cli=None, days=DAYS, now=None, day=None, hour=None, price_path=None):
    """day (YYYY-MM-DD) ve hour (0-23) yalnız kartları ve alt listeleri süzer; günlük ve saatlik seri süzülmez."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    first = today.fromordinal(today.toordinal() - days + 1)
    price = load_price(price_path=price_path)
    calls = read_calls(state)
    window = [c for c in calls if first <= datetime.fromtimestamp(c['at']).date() <= today]
    per_day = defaultdict(lambda: {**_bucket(), 'amac': {}})
    per_hour = defaultdict(_bucket)
    by_purpose = defaultdict(_bucket)
    sel = []
    purposes = set()
    for c in window:
        dt = datetime.fromtimestamp(c['at'])
        date = dt.strftime('%Y-%m-%d')
        purpose = str(c['purpose'])
        purposes.add(purpose)
        row = per_day[date]
        row['amac'][purpose] = row['amac'].get(purpose, 0) + 1
        _fill(row, c)
        _fill(per_hour[dt.hour], c)
        if (not day or date == day) and (hour is None or dt.hour == hour):
            sel.append(c)
            _fill(by_purpose[purpose], c)
    gunluk = []
    for i in range(days):
        d = first.fromordinal(first.toordinal() + i).strftime('%Y-%m-%d')
        gunluk.append(_finish({'gun': d, **per_day[d]}, price))
    saatlik = [_finish({'saat': h, **per_hour[h]}, price) for h in range(24)]
    amac_tablo = sorted(({'amac': k, **_finish(v, price)} for k, v in by_purpose.items()), key=lambda x: -x['cagri'])
    latencies = [ms for c in sel if (ms := _num(c.get('latency_ms'))) is not None]
    codes = Counter(str(c['code']) for c in sel if c.get('code'))
    n = len(sel)
    degraded = sum(1 for c in sel if c.get('degraded'))
    hits = sum(1 for c in sel if c.get('cache_hit'))
    inp = sum(_num(c.get('input_tokens')) or 0 for c in sel)
    out = sum(_num(c.get('output_tokens')) or 0 for c in sel)
    son = []
    for c in sorted(sel, key=lambda x: -x['at'])[:100]:
        ci, co = _num(c.get('input_tokens')) or 0, _num(c.get('output_tokens')) or 0
        son.append({'at': c['at'], 'amac': str(c['purpose']), 'mod': c.get('mode'), 'gecikme_ms': _num(c.get('latency_ms')),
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
        'gecikme_medyan_ms': median(latencies) if latencies else None,
        'gecikme_p95_ms': sorted(latencies)[ceil(0.95 * len(latencies)) - 1] if latencies else None,
        'degraded': degraded,
        'degraded_oran': degraded / n if n else None,
        'hata_kodlari': [{'kod': k, 'adet': v} for k, v in codes.most_common()],
        'hata_sayisi': sum(codes.values()),
        'cache_hit': hits,
        'cache_oran': hits / n if n else None,
        'input_token': inp,
        'output_token': out,
        'output_kayitli': any(_num(c.get('output_tokens')) is not None for c in window),
        'usd': _cost(inp, out, price),
        'fiyat_var': price['input'] is not None,
        'fiyat': {'input': price['input'], 'output': price['output'], 'dosya': PRICE_NAME},
    }
