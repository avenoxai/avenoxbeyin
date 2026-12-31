"""Data-only snapshots. age owns all cryptography. No archive programs or plaintext staging on backup."""
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from beyin_v3_devices import find_executable
import beyin_v3_yedek_files as files

# Group small changes to amortize process startup and age headers. An unchanged
# file references the original group's byte range even after a neighbour changes.
GROUP = 2 << 20
MAX_TOTAL = 2 << 30
MAX_COUNT = 100_000
BAD = 'Yedek eksik veya bozuk. Diğer bir sürümü dene.'
LIMIT = 'Yedek sınırı aşıldı. En fazla 100.000 dosya, 2 GiB ve 48 MiB dosya haritası destekleniyor.'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')


def _tool(name, *args, data=b''):
    executable = find_executable(name + ('.exe' if os.name == 'nt' else ''), Path(__file__).resolve().parents[2])
    if not executable or not Path(executable).is_absolute():
        raise ValueError('Önce age ve age-keygen kur. İkisi de PATH içinde olmalı.')
    try:
        result = subprocess.run([executable, *args], input=data, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('age çalıştırılamadı veya zaman aşımına uğradı.') from None
    if result.returncode:
        raise ValueError('age işlemi başarısız. Anahtarı, yedeği ve age sürümünü kontrol et.')
    return result.stdout


def encrypt(data, recipient):
    if not re.fullmatch(r'age1[a-z0-9]{50,4000}', recipient):
        raise ValueError('Geçersiz age alıcısı.')
    result = _tool('age', '-r', recipient, data=data)
    if not result.startswith(b'age-encryption.org/v1\n'):
        raise ValueError('age çıktısı doğrulanamadı.')
    return result


def decrypt(data, identity):
    return _tool('age', '-d', '-i', str(identity), data=data)


def setup(identity, create):
    # The secret never travels through argv, Python, Git or the backup settings.
    if create:
        if os.path.lexists(identity):
            raise ValueError('Anahtar yolu dolu. Var olan anahtar için --mevcut kullan.')
        _tool('age-keygen', '-o', str(identity))
    if not identity.is_file() or identity.is_symlink() or identity.stat().st_nlink != 1:
        raise ValueError('Kişisel anahtar normal, tek bağlantılı bir dosya olmalı.')
    if os.name != 'nt' and identity.stat().st_mode & 0o077:
        raise ValueError('Anahtarı yalnız sahibinin okuyabileceği şekilde sakla (chmod 600).')
    recipient = _tool('age-keygen', '-y', str(identity)).decode('ascii').strip()
    sample = os.urandom(32)
    if decrypt(encrypt(sample, recipient), identity) != sample:
        raise ValueError('Kurtarma denemesi başarısız.')
    return recipient


def _bounds(snapshot):
    if not snapshot:
        raise ValueError('Yedeklenecek dosya yok. Boş yedek gönderilmedi.')
    if len(snapshot) > MAX_COUNT or sum(row[2] for row in snapshot.values()) > MAX_TOTAL:
        raise ValueError(LIMIT)


def prepare(vault, state, store, recipient, previous):
    """Write into a fresh directory. The caller publishes it only after the final scan."""
    snapshot = files.scan(vault, state)
    _bounds(snapshot)
    rows, expected, pending = {}, {}, bytearray()
    group = None
    changed = 0

    def flush():
        if group:
            sealed = encrypt(bytes(pending), recipient)
            files.write_file(store / group, sealed)
            expected[group] = digest(sealed)
            pending.clear()

    for name in sorted(snapshot):
        data = files.read(vault, name, snapshot[name])
        checksum = digest(data)
        old = previous.get('files', {}).get(name)
        if old and old[3] == checksum:
            rows[name] = old
            expected[old[0]] = previous['objects'][old[0]]
            continue
        if group is None or len(pending) + len(data) > GROUP:
            flush()
            group = os.urandom(16).hex() + '.age'
        rows[name] = [group, len(pending), len(data), checksum]
        pending.extend(data)
        changed += 1
    flush()
    if files.scan(vault, state) != snapshot:
        raise ValueError('Yedek sırasında kasa değişti. Tekrar dene.')
    manifest = {'format': 1, 'files': rows, 'objects': expected}
    plain = encode(manifest)
    if len(plain) > files.MAX_BYTES:
        raise ValueError(LIMIT)
    return manifest, changed


def link_object(source, dest):
    if source.is_symlink() or not source.is_file():
        raise ValueError(BAD)
    try:
        os.link(source, dest)
    except OSError:
        files.write_file(dest, source.read_bytes(), durable=False)


def _stamp(config, manifest):
    # Detect local cache damage before trusting byte ranges or mixing two recipients.
    return digest(encode([config['recipient'], manifest['format'], manifest['files'], manifest['objects']]))


def publish(vault, state, profile, config, previous):
    import beyin_v3_yedek_git as transport
    if previous and previous.get('stamp') != _stamp(config, previous):
        raise ValueError('Yedek önbelleği değişti. Anahtar ayarını doğrulayıp yedek al --tam çalıştır.')
    with tempfile.TemporaryDirectory(dir=profile) as tmp:
        store = Path(tmp)
        manifest, changed = prepare(vault, state, store, config['recipient'], previous)
        expected = manifest['objects'].copy()
        cache = profile / 'cache'
        for name in expected:
            if not re.fullmatch(r'[a-f0-9]{32}\.age', name):
                raise ValueError(BAD)
            if not (store / name).exists():
                link_object(cache / name, store / name)
        if previous.get('files') == manifest['files']:
            link_object(cache / 'head.age', store / 'head.age')
            expected['head.age'] = previous['proof']
        else:
            sealed = encrypt(encode(manifest), config['recipient'])
            files.write_file(store / 'head.age', sealed)
            expected['head.age'] = digest(sealed)
        revision = transport.push(store, config['remote'], expected=expected)
        # Only ciphertext lives here. 'last.json' is committed by the caller
        # after the cache is complete. A failed cache update can be rebuilt.
        cache.mkdir(exist_ok=True, mode=0o700)
        for name in expected:
            if not (cache / name).exists() or name == 'head.age' and expected[name] != previous.get('proof'):
                files.replace_file(store / name, cache / name)
        manifest.update(proof=expected['head.age'], revision=revision, stamp=_stamp(config, manifest))
        return manifest, changed


def check_manifest(manifest, store):
    if manifest['format'] != 1 or not isinstance(manifest['files'], dict) or not manifest['files']:
        raise ValueError(BAD)
    if len(manifest['files']) > MAX_COUNT:
        raise ValueError(LIMIT)
    files.validate_names(list(manifest['files']))
    groups, total = defaultdict(list), 0
    for name, (group, start, size, checksum) in manifest['files'].items():
        if (not re.fullmatch(r'[a-f0-9]{32}\.age', group) or type(size) is not int or type(start) is not int
                or not 0 <= size <= files.MAX_BYTES or not 0 <= start <= files.MAX_BYTES - size
                or not re.fullmatch('[a-f0-9]{64}', checksum)):
            raise ValueError(BAD)
        groups[group].append((name, start, size, checksum))
        total += size
    if total > MAX_TOTAL or set(groups) != set(manifest['objects']):
        raise ValueError(BAD)
    if set(groups) | {'head.age'} != {item.name for item in store.iterdir()}:
        raise ValueError(BAD)
    return groups


def restore(store, target, identity, proof):
    head = (store / 'head.age').read_bytes()
    if proof and proof != digest(head):
        raise ValueError('Yedek kayıtlı doğrulama koduyla eşleşmiyor.')
    try:
        manifest = json.loads(decrypt(head, identity).decode('utf-8'))
        groups = check_manifest(manifest, store)
    except (KeyError, TypeError, AttributeError, IndexError, RecursionError, ValueError):
        raise ValueError(BAD) from None
    # Extract only into a private sibling. A wrong key, an interrupted transfer
    # or even a damaged last object must never publish a partial destination.
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        output = Path(tmp) / 'notes'
        output.mkdir(mode=0o700)
        for group, entries in groups.items():
            sealed = (store / group).read_bytes()
            if digest(sealed) != manifest['objects'][group]:
                raise ValueError(BAD)
            plain = decrypt(sealed, identity)
            for name, start, size, checksum in entries:
                data = plain[start:start + size]
                if start + size > len(plain) or digest(data) != checksum:
                    raise ValueError(BAD)
                path = output / name
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with path.open('xb') as stream:
                    stream.write(data)
                if digest(path.read_bytes()) != checksum:
                    raise ValueError(BAD)
        if os.path.lexists(target):
            raise ValueError('Geri yükleme için yeni bir klasör adı seç.')
        files.rename_file(output, target)
    return len(manifest['files']), digest(head)
