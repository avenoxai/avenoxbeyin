"""Token kullanımı: Claude Code transkriptlerinden ham mesaj metinsiz kalıcı ambar ve özetler.

Kaynak: ~/.claude/projects/<proje>/<oturum>.jsonl, <oturum>/subagents/agent-*.jsonl ve workflow
ajanları için <oturum>/subagents/workflows/<workflow>/agent-*.jsonl (veya CLAUDE_CONFIG_DIR
altındaki projects/). Eski transkriptler istemci tarafından silinse bile ölçülen sayaçlar state
klasöründeki SQLite ambarında birikir; vault'a hiçbir şey yazılmaz.

Gizlilik sınırı: kullanıcı mesajlarının metni, oturum başlıkları/özetleri ve subagent
görev açıklamaları hiçbir tabloda saklanmaz ve API çıktısında dönmez. Yalnız token
sayaçları, tur/istek sıra numaraları, zaman damgaları, model/proje/ajan türü adları ve
araç/hook/açılış karakter uzunlukları tutulur.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from statistics import median
import threading
import time

DB_NAME = 'kullanim-paneli.sqlite3'
CHARS_PER_TOKEN = 4.0  # yalnız "tahmin" etiketli karakter/token dönüşümlerinde kullanılır
JUMP_TOKENS = 100_000  # tek istekte bu kadar büyüyen bağlam sıçrama sayılır
SCHEMA_VERSION = 2
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER, session TEXT,
  project TEXT, agent_id TEXT, agent_type TEXT, seen REAL);
CREATE TABLE IF NOT EXISTS requests(file TEXT, key TEXT, ts TEXT, day TEXT, session TEXT, project TEXT,
  model TEXT, agent_type TEXT, prompt_idx INTEGER, ctx_idx INTEGER, inp INTEGER, out INTEGER, cc5 INTEGER,
  cc1h INTEGER, cr INTEGER, PRIMARY KEY(file, key));
CREATE TABLE IF NOT EXISTS sessions(session TEXT PRIMARY KEY, project TEXT, first_ts TEXT, last_ts TEXT);
CREATE TABLE IF NOT EXISTS startup(session TEXT PRIMARY KEY, ts TEXT, project TEXT, first_ctx INTEGER,
  parts TEXT);
CREATE TABLE IF NOT EXISTS hooks(file TEXT, session TEXT, project TEXT, id TEXT, day TEXT, hook TEXT, chars INTEGER,
  PRIMARY KEY(file, id));
CREATE TABLE IF NOT EXISTS tools(file TEXT, session TEXT, project TEXT, id TEXT, day TEXT, tool TEXT, chars INTEGER,
  PRIMARY KEY(file, id));
-- Aynı API cevabı, araç sonucu ya da hook eki birden çok transkriptte olabilir (çatallanan/devam eden
-- oturumlar geçmişi kopyalar). Görünümler her kimliği yalnız bir kez, ilk oturuma sayar.
CREATE VIEW IF NOT EXISTS ureq AS SELECT * FROM (
  SELECT r.*, ROW_NUMBER() OVER (PARTITION BY r.key ORDER BY COALESCE(s.first_ts, r.ts), r.file) rn
  FROM requests r LEFT JOIN sessions s ON s.session = r.session) WHERE rn = 1;
CREATE INDEX IF NOT EXISTS req_session ON requests(session);
CREATE INDEX IF NOT EXISTS req_day ON requests(day);
"""

# Forks copy the same event IDs. Attribute them to the earliest known session;
# the file path breaks ties independently of the order transcripts were ingested.
EVENT_VIEWS = ''.join(f"""
CREATE VIEW IF NOT EXISTS u{table} AS SELECT * FROM (
  SELECT e.*, ROW_NUMBER() OVER (
    PARTITION BY e.id ORDER BY s.first_ts IS NULL, s.first_ts, e.file
  ) AS rn FROM {table} e LEFT JOIN sessions s ON s.session = e.session
) WHERE rn = 1;
""" for table in ('tools', 'hooks'))


def projects_root(projects_dir=None):
    if projects_dir is not None:
        return Path(projects_dir).expanduser()
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    if configured:
        return Path(configured).expanduser() / 'projects'
    return Path.home() / '.claude' / 'projects'


def db_path(state):
    return Path(state).expanduser() / DB_NAME


def prepare_state(state, owned=False):
    """State klasörünü ve eksik üst klasörlerini yalnız bu kullanıcıya açık (0700) oluşturur.
    Kullanıcının verdiği, zaten var olan bir klasörün iznine dokunmaz; owned yalnız panelin kendi
    varsayılan klasörü içindir ve eski sürümlerin açık bıraktığı izni de daraltır."""
    state_dir = Path(state).expanduser()
    missing = []
    current = state_dir
    while not current.exists() and current.parent != current:
        missing.append(current)
        current = current.parent
    for folder in reversed(missing):
        folder.mkdir(mode=0o700, exist_ok=True)
    if owned:
        try:
            os.chmod(state_dir, 0o700)
        except OSError:
            pass
    return state_dir


def _private_store(path):
    """Ambar başka yerel hesaplarca okunmasın: yeni dosya 0600 doğar, eskisi 0600'e çekilir.
    SQLite günlük (-journal / -wal) dosyalarını ana dosyanın izniyle açar."""
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600))
    except FileExistsError:
        pass
    except OSError:
        return
    if os.path.islink(path):
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def connect(state):
    state_dir = prepare_state(state)
    _private_store(db_path(state_dir))
    con = sqlite3.connect(str(db_path(state_dir)), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        _prepare_store(con)
    except BaseException:
        con.close()  # açık kalan bağlantı Windows'ta bozuk dosyanın taşınmasını engeller
        raise
    return con


def _prepare_store(con):
    row = None
    try:
        row = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    except sqlite3.OperationalError:
        pass
    # Eski sürümlerden kalabilecek ham metin tablolarını temizle.
    con.execute('DROP TABLE IF EXISTS prompts')
    if row is not None and row['value'] == '1':
        # Only views changed. Retain measurements whose original transcripts have expired.
        con.executescript("BEGIN IMMEDIATE; DROP VIEW IF EXISTS utools; DROP VIEW IF EXISTS uhooks;"
                          + EVENT_VIEWS + "UPDATE meta SET value='2' WHERE key='schema'; COMMIT;")
    elif row is not None and row['value'] != str(SCHEMA_VERSION):
        con.executescript('DROP VIEW IF EXISTS ureq; DROP VIEW IF EXISTS utools; DROP VIEW IF EXISTS uhooks; '
                          'DROP TABLE IF EXISTS requests; DROP TABLE IF EXISTS startup; '
                          'DROP TABLE IF EXISTS hooks; DROP TABLE IF EXISTS tools; '
                          'DROP TABLE IF EXISTS sessions; DROP TABLE IF EXISTS files;')
    con.executescript(SCHEMA + EVENT_VIEWS)
    row = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    if row is None:
        con.execute("INSERT INTO meta VALUES('schema', ?)", (str(SCHEMA_VERSION),))
        con.commit()
    elif row['value'] != str(SCHEMA_VERSION):
        con.execute('UPDATE files SET mtime=-1')
        con.execute("UPDATE meta SET value=? WHERE key='schema'", (str(SCHEMA_VERSION),))
        con.commit()


def _project_name(folder):
    name = folder.name
    home_str = str(Path.home())
    posix_home = '-' + home_str.strip('/').replace('/', '-')
    sanitized_home = re.sub(r'[^A-Za-z0-9]', '-', home_str).strip('-')
    for prefix in (posix_home + '-', sanitized_home + '-'):
        if prefix != '-' and name.startswith(prefix):
            return name[len(prefix):] or folder.name
    if name in (posix_home, sanitized_home):
        return 'ev klasörü (~)'
    if name.startswith('Library-Application-Support-Claude'):
        return 'Claude Desktop scratch'
    if name.startswith(('-private-tmp-', '-tmp-', 'private-tmp-')):
        return 'geçici klasör'
    if name.startswith('Developer-'):
        name = name[len('Developer-'):]
    return name or folder.name


# Transkript satırı dış veri sayılır: alan türleri doğrulanmadan kullanılmaz.
_LINE_ERRORS = (TypeError, ValueError, AttributeError, KeyError, OverflowError, RecursionError)
TOKEN_CAP = 10 ** 9  # tek istekte makul üst sınır; SQLite toplamları taşmasın


def _str(value):
    """Yalnız UTF-8'e çevrilebilen metin döndürür; tek başına vekil karakter kaçışla yazılır."""
    if not isinstance(value, str):
        return ''
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return value.encode('utf-8', 'backslashreplace').decode('utf-8')
    return value


# Ambar yazımında satır verisinden doğabilecek hatalar; kilit, disk ya da bozuk ambar gibi ortam
# hataları (OperationalError, DatabaseError) taramayı durdurmaya devam eder.
_WRITE_ERRORS = (sqlite3.IntegrityError, sqlite3.InterfaceError, sqlite3.ProgrammingError, sqlite3.DataError,
                 UnicodeError, ValueError, OverflowError, TypeError)


def _count(value):
    """Token sayacını güvenle tamsayıya çevirir; bozuk, negatif ya da sonsuz değer 0 olur."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, str):
        value = value.strip()
        value = int(value) if value.isascii() and value.isdigit() and len(value) < 19 else 0
    if isinstance(value, float):
        value = int(value) if value == value and abs(value) != float('inf') else 0
    if not isinstance(value, int):
        return 0
    return min(max(value, 0), TOKEN_CAP)


def _json_len(value):
    try:
        return len(json.dumps(value, ensure_ascii=False))
    except (TypeError, ValueError, RecursionError):
        return 0


# Sözdizimi geçerli ama yerel saate çevrilemeyen zaman damgası: aralık dışı (OverflowError) ya da
# Windows'ta 1970 öncesi (OSError).
_TS_ERRORS = (ValueError, AttributeError, OverflowError, OSError)


def _local_day(ts):
    try:
        return datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone().strftime('%Y-%m-%d')
    except _TS_ERRORS:
        return None


def _text_len(content):
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, dict):
                if part.get('type') == 'text':
                    total += len(_str(part.get('text')))
                elif part.get('type') == 'image':
                    total += 0
                else:
                    total += _json_len(part)
            else:
                total += _json_len(part) if isinstance(part, list) else len(str(part))
        return total
    return _json_len(content) if content is not None else 0


def _has_user_prompt(message):
    """Kullanıcı turu sayacını artırmak için metin var mı kontrol eder; metni saklamaz."""
    content = message.get('content')
    if isinstance(content, str):
        stripped = content.strip()
        return bool(stripped) and not stripped.startswith('<local-command') and not stripped.startswith('<command-name>')
    if isinstance(content, list):
        if any(isinstance(p, dict) and p.get('type') == 'tool_result' for p in content):
            return False
        texts = [p.get('text') for p in content
                 if isinstance(p, dict) and p.get('type') == 'text' and _str(p.get('text'))]
        if not texts:
            return False
        joined = '\n'.join(texts).strip()
        return bool(joined) and not joined.startswith('<local-command') and not joined.startswith('<command-name>')
    return False


def _joined_len(value):
    if isinstance(value, list):
        return sum(len(v) if isinstance(v, str) else _json_len(v) for v in value)
    if isinstance(value, str):
        return len(value)
    return _json_len(value) if value else 0


# Açılış bileşenleri: attachment türü -> (etiket, karakteri veren alanlar)
STARTUP_PARTS = {
    'prompt_snapshot': ('Sistem istemi', ('systemPrompt',)),
    'instructions': ('CLAUDE.md ve kural dosyaları', ('files',)),
    'skill_listing': ('Skill listesi', ('content',)),
    'agent_listing_delta': ('Ajan listesi', ('addedLines',)),
    'mcp_instructions_delta': ('MCP yönergeleri', ('addedBlocks',)),
    'deferred_tools_delta': ('Ertelenmiş araç adları', ('addedLines',)),
    'session_context': ('Oturum bağlamı', ('context',)),
    'environment': ('Ortam bilgisi', ('snapshot',)),
}


def _instruction_chars(files):
    total = 0
    if isinstance(files, list):
        for item in files:
            if isinstance(item, dict):
                total += len(_str(item.get('content')))
    return total


def _ts_utc(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone(timezone.utc)
    except _TS_ERRORS:
        return None


def _pick_ts(values, pick_min):
    """Birden fazla ISO zaman damgasından gerçek zaman sırasına göre en erken veya en geç olanı seçer."""
    best = None
    best_dt = None
    for val in values:
        dt = _ts_utc(val)
        if dt is None:
            continue
        if best_dt is None or (dt < best_dt if pick_min else dt > best_dt):
            best = val
            best_dt = dt
    return best


def parse_file(path, agent_type):
    """Bir transkripti satır satır okuyup metinsiz metrikleri döndürür; hiçbir şey yazmaz.

    Bozuk, aşırı derin ya da beklenmeyen türde alan taşıyan satır yalnız kendisi atlanır."""
    requests, hooks, tools = {}, {}, {}
    tool_names = {}
    first_ts, last_ts = None, None
    startup_parts, first_ctx, startup_ts, seen_assistant = {}, None, None, False
    prompt_idx, ctx_idx = -1, 0
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(entry, dict):
                continue
            try:
                kind = entry.get('type')
                ts = _str(entry.get('timestamp')) or None
                day = _local_day(ts) if ts else None
                if not day:
                    # Yerel güne çevrilemeyen damga hiç saklanmaz; yoksa özet süzgeci her açılışta patlar.
                    ts = None
                if ts:
                    first_ts = _pick_ts((first_ts, ts), pick_min=True)
                    last_ts = _pick_ts((last_ts, ts), pick_min=False)
                if kind in ('ai-title', 'custom-title', 'summary'):
                    # Başlık ve özet metinleri konuşma içeriği taşıyabildiği için saklanmaz.
                    continue
                if kind == 'attachment':
                    att = entry.get('attachment')
                    att = att if isinstance(att, dict) else {}
                    atype = att.get('type')
                    if atype == 'hook_additional_context':
                        name = _str(att.get('hookName')) or _str(att.get('hookEvent')) or 'hook'
                        ident = _str(entry.get('uuid')) or f'{name}:{ts}:{len(hooks)}'
                        chars = _joined_len(att.get('content'))
                        hooks[ident] = (day or '', name, chars)
                        if not seen_assistant:
                            label = 'Hook bağlamı: ' + name
                            startup_parts[label] = startup_parts.get(label, 0) + chars
                    elif not seen_assistant and isinstance(atype, str) and atype in STARTUP_PARTS:
                        label, fields = STARTUP_PARTS[atype]
                        if atype == 'instructions':
                            chars = _instruction_chars(att.get('files'))
                        else:
                            chars = sum(_joined_len(att.get(f)) for f in fields)
                        startup_parts[label] = startup_parts.get(label, 0) + chars
                    continue
                message = entry.get('message')
                if not isinstance(message, dict):
                    continue
                if kind == 'user':
                    content = message.get('content')
                    if isinstance(content, list):
                        for part in content:
                            if isinstance(part, dict) and part.get('type') == 'tool_result':
                                use_id = _str(part.get('tool_use_id'))
                                ident = use_id or f'{ts}:{len(tools)}'
                                name = tool_names.get(use_id, 'bilinmeyen')
                                tools[ident] = (day or '', name, _text_len(part.get('content')))
                    if entry.get('isMeta') or entry.get('isCompactSummary'):
                        continue
                    if _has_user_prompt(message):
                        prompt_idx += 1
                    continue
                if kind != 'assistant':
                    continue
                content = message.get('content')
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get('type') == 'tool_use':
                            tool_names[_str(part.get('id'))] = _str(part.get('name')) or 'bilinmeyen'
                usage = message.get('usage')
                model = _str(message.get('model'))
                if not isinstance(usage, dict) or not model or model == '<synthetic>':
                    continue
                key = _str(message.get('id')) + ':' + _str(entry.get('requestId'))
                if key == ':':
                    key = _str(entry.get('uuid')) or str(len(requests))
                cache = usage.get('cache_creation')
                cache = cache if isinstance(cache, dict) else {}
                cc_total = _count(usage.get('cache_creation_input_tokens'))
                cc1h = _count(cache.get('ephemeral_1h_input_tokens'))
                cc5 = _count(cache.get('ephemeral_5m_input_tokens'))
                if cc5 + cc1h != cc_total:
                    cc5 = max(cc_total - cc1h, 0)
                row = [ts, day or '', model, max(prompt_idx, 0), 0,
                       _count(usage.get('input_tokens')), _count(usage.get('output_tokens')),
                       cc5, cc1h, _count(usage.get('cache_read_input_tokens'))]
            except _LINE_ERRORS:
                continue
            old = requests.get(key)
            if old is None:
                ctx_idx += 1
                row[4] = ctx_idx
                requests[key] = row
            elif row[6] > old[6]:  # akışta aynı cevap birden çok satır yazar; en büyük çıktıyı tut
                row[4] = old[4]
                requests[key] = row
            if not seen_assistant:
                seen_assistant = True
                first_ctx = row[5] + row[7] + row[8] + row[9]
                startup_ts = ts
    return {
        'requests': requests, 'hooks': hooks, 'tools': tools,
        'first_ts': first_ts, 'last_ts': last_ts,
        'startup': (startup_ts, first_ctx, startup_parts) if first_ctx is not None and agent_type is None else None,
    }


def _discover(root):
    if not root.is_dir():
        return
    for folder in sorted(root.iterdir()):
        if not folder.is_dir():
            continue
        project = _project_name(folder)
        for path in sorted(folder.glob('*.jsonl')):
            yield path, path.stem, project, None, None
        # Workflow klasörü başka oturumun klasörüne bağlantı olabilir; aynı kimlikleri görünümler teke indirir.
        for path in sorted([*folder.glob('*/subagents/agent-*.jsonl'),
                            *folder.glob('*/subagents/workflows/*/agent-*.jsonl')]):
            session = path.relative_to(folder).parts[0]
            agent_id = path.stem[len('agent-'):]
            meta = path.with_name(path.stem + '.meta.json')
            agent_type = 'bilinmeyen'
            try:
                data = json.loads(meta.read_text(encoding='utf-8'))
                if isinstance(data, dict):
                    agent_type = _str(data.get('agentType')) or agent_type
            except (OSError, ValueError, RecursionError):
                pass
            yield path, session, project, agent_id, agent_type


def ingest(state, projects_dir=None):
    """Değişen transkriptleri ambara yazar. Silinmiş dosyaların satırları kalır."""
    if not _lock.acquire(blocking=False):
        return {'durum': 'zaten_calisiyor'}
    root = projects_root(projects_dir)
    con = None
    try:
        con = connect(state)
        started, changed, scanned, failed = time.time(), 0, 0, 0
        known = {r['path']: (r['mtime'], r['size']) for r in con.execute('SELECT path, mtime, size FROM files')}
        for path, session, project, agent_id, agent_type in _discover(root):
            scanned += 1
            # Linux'ta UTF-8 olmayan dosya/klasör adı surrogateescape ile gelir; ambara yazılabilir hale getir.
            session, project = _str(session), _str(project)
            agent_id = None if agent_id is None else _str(agent_id)
            try:
                st = path.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue  # klasör, FIFO ya da aygıt transkript değildir; açmak taramayı kilitleyebilir
            f = _str(str(path))
            if known.get(f) == (st.st_mtime, st.st_size):
                continue
            try:
                data = parse_file(path, agent_type)
            except Exception:
                # Bir dosyanın okunamaması ya da beklenmeyen bozukluğu diğer transkriptleri durdurmaz;
                # dosya kaydedilmediği için sonraki taramada yeniden denenir.
                failed += 1
                continue
            try:
                with con:
                    for table in ('requests', 'hooks', 'tools'):
                        con.execute(f'DELETE FROM {table} WHERE file=?', (f,))
                    con.executemany(
                        'INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        [(f, k, r[0], r[1], session, project, r[2], agent_type,
                          r[3], r[4], r[5], r[6], r[7], r[8], r[9])
                         for k, r in data['requests'].items()])
                    con.executemany('INSERT OR REPLACE INTO hooks VALUES(?,?,?,?,?,?,?)',
                                    [(f, session, project, i, d, n, c) for i, (d, n, c) in data['hooks'].items()])
                    con.executemany('INSERT OR REPLACE INTO tools VALUES(?,?,?,?,?,?,?)',
                                    [(f, session, project, i, d, n, c) for i, (d, n, c) in data['tools'].items()])
                    if agent_type is None:
                        row = con.execute('SELECT first_ts, last_ts FROM sessions WHERE session=?', (session,)).fetchone()
                        first = _pick_ts((data['first_ts'], row['first_ts'] if row else None), pick_min=True)
                        last = _pick_ts((data['last_ts'], row['last_ts'] if row else None), pick_min=False)
                        con.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)',
                                    (session, project, first, last))
                        if data['startup']:
                            ts, ctx, parts = data['startup']
                            con.execute('INSERT OR REPLACE INTO startup VALUES(?,?,?,?,?)',
                                        (session, ts, project, ctx, json.dumps(parts, ensure_ascii=False)))
                    con.execute('INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?,?,?)',
                                (f, st.st_mtime, st.st_size, session, project, agent_id, agent_type, time.time()))
            except _WRITE_ERRORS:
                # 'with con' yarım yazımı geri aldı; dosya kaydedilmedi, sonraki taramada yeniden denenir.
                failed += 1
                continue
            changed += 1
        con.execute("INSERT OR REPLACE INTO meta VALUES('last_ingest', ?)",
                    (datetime.now().astimezone().isoformat(timespec='seconds'),))
        con.commit()
        result = {'durum': 'tamam', 'taranan': scanned, 'guncellenen': changed, 'sure_sn': round(time.time() - started, 1)}
        if failed:
            result['hatali'] = failed
        return result
    finally:
        if con is not None:
            con.close()
        _lock.release()


# --- panel sorguları --------------------------------------------------------

def _total(a=''):
    return f'({a}inp + {a}out + {a}cc5 + {a}cc1h + {a}cr)'


def _sums(a=''):
    return (f'COALESCE(SUM({a}inp), 0) inp, COALESCE(SUM({a}out), 0) out, COALESCE(SUM({a}cc5), 0) cc5, '
            f'COALESCE(SUM({a}cc1h), 0) cc1h, COALESCE(SUM({a}cr), 0) cr, '
            f'COALESCE(SUM{_total(a)}, 0) toplam, COUNT(*) istek')


TOTAL = _total()
SUMS = _sums()


def _rows(cursor):
    return [dict(r) for r in cursor]


def _cutoff_day(days, now=None):
    if not days:
        return None
    base = datetime.now().astimezone() if now is None else datetime.fromtimestamp(now).astimezone()
    return (base.date() - timedelta(days=int(days) - 1)).strftime('%Y-%m-%d')


def _where(days, project, a='', extra=None, day=None, hour=None, now=None):
    """day: tek gün (YYYY-MM-DD). hour: günün yerel saati (0-23); yalnız ts sütunu olan tablolarda verilir."""
    clauses, args = [], []
    if day:
        clauses.append(f'{a}day = ?')
        args.append(day)
    if hour is not None:
        clauses.append(f"CAST(strftime('%H', {a}ts, 'localtime') AS INTEGER) = ?")
        args.append(int(hour))
    cutoff = _cutoff_day(days, now=now)
    if cutoff:
        clauses.append(f'{a}day >= ?')
        args.append(cutoff)
    if project:
        clauses.append(f'{a}project = ?')
        args.append(project)
    if extra:
        clauses.append(extra)
    return (' WHERE ' + ' AND '.join(clauses)) if clauses else '', args


def _jumps(con, where, args):
    """Bağlamı önceki iki istekten JUMP_TOKENS'tan fazla büyüyen istekler, projeye göre, ölçülen usage'dan.

    Önceki iki isteğin büyüğüyle karşılaştırılır: araya giren küçük bir yan istekten sonra aynı
    bağlama dönmek büyüme değildir. Sayacı boş istek hiç katılmaz. Her transkriptin ilk isteği sayılmaz: o büyüme değil açılıştır, ayrı gösterilir."""
    return _rows(con.execute(
        'SELECT project, COUNT(*) kez, SUM(buyume) token, MAX(buyume) en_buyuk FROM ('
        'SELECT day, ts, project, baglam - MAX(baglam) OVER (PARTITION BY file ORDER BY ctx_idx '
        'ROWS BETWEEN 2 PRECEDING AND 1 PRECEDING) buyume FROM ('
        'SELECT *, inp + cc5 + cc1h + cr baglam FROM ureq WHERE inp + cc5 + cc1h + cr > 0))' + where + (' AND' if where else ' WHERE') +
        ' buyume > ? GROUP BY project ORDER BY token DESC', [*args, JUMP_TOKENS]))


def summary(state, days=30, project=None, day=None, hour=None, projects_dir=None, now=None):
    """day ve hour yalnız alt listeleri ve kartları süzer; günlük ve saatlik grafik süzülmez.
    Araç çıktıları ve hook bağlamı saat taşımadığından yalnız güne göre süzülür."""
    root = projects_root(projects_dir)
    con = connect(state)
    try:
        base, bargs = _where(days, project, now=now)
        where, args = _where(days, project, day=day, hour=hour, now=now)
        dwhere, dargs = _where(days, project, day=day, now=now)
        out = {'suzgec': {'tarih': day, 'saat': hour}}
        out.update({'kaynak': str(root), 'ambar': str(db_path(state)), 'oran_karakter_token': CHARS_PER_TOKEN})
        meta = {r['key']: r['value'] for r in con.execute('SELECT key, value FROM meta')}
        out['son_okuma'] = meta.get('last_ingest')
        out['projeler'] = [r[0] for r in con.execute('SELECT DISTINCT project FROM ureq ORDER BY project')]
        out['ilk_gun'] = con.execute('SELECT MIN(day) FROM ureq').fetchone()[0]
        out['toplam'] = dict(con.execute('SELECT ' + SUMS + ' FROM ureq' + where, args).fetchone())
        out['gunluk'] = _rows(con.execute('SELECT day, ' + SUMS + ' FROM ureq' + base + ' GROUP BY day ORDER BY day', bargs))
        out['saatlik'] = _rows(con.execute("SELECT CAST(strftime('%H', ts, 'localtime') AS INTEGER) saat, " + SUMS +
                                           ' FROM ureq' + base + ' GROUP BY saat ORDER BY saat', bargs))
        out['gun_sayisi'] = con.execute('SELECT COUNT(DISTINCT day) FROM ureq' + base, bargs).fetchone()[0]
        out['model'] = _rows(con.execute('SELECT model, ' + SUMS + ' FROM ureq' + where + ' GROUP BY model ORDER BY toplam DESC', args))
        out['proje'] = _rows(con.execute('SELECT project, ' + SUMS + ' FROM ureq' + where + ' GROUP BY project ORDER BY toplam DESC', args))
        out['ajan'] = _rows(con.execute("SELECT COALESCE(agent_type, 'ana oturum') ajan, " + SUMS + ' FROM ureq' + where +
                                        ' GROUP BY ajan ORDER BY toplam DESC', args))
        rw, rargs = _where(days, project, 'r.', day=day, hour=hour, now=now)
        out['oturumlar'] = _rows(con.execute(
            'SELECT r.session, r.project, MIN(r.ts) ilk, MAX(r.ts) son, '
            f'SUM(CASE WHEN r.agent_type IS NULL THEN 0 ELSE {_total("r.")} END) ajan_toplam, '
            'COUNT(DISTINCT CASE WHEN r.agent_type IS NULL THEN r.prompt_idx END) tur, '
            'MAX(CASE WHEN r.agent_type IS NULL THEN r.inp + r.cc5 + r.cc1h + r.cr END) en_buyuk_baglam, '
            'GROUP_CONCAT(DISTINCT r.model) modeller, ' + _sums('r.') +
            ' FROM ureq r' + rw +
            ' GROUP BY r.session ORDER BY toplam DESC LIMIT 200', rargs))
        # The list above stops at 200; the total does not.
        out['oturum_sayisi'] = con.execute('SELECT COUNT(DISTINCT session) FROM ureq' + where, args).fetchone()[0]
        mw, margs = _where(days, project, 'r.', 'r.agent_type IS NULL', day, hour, now=now)
        out['top_tur'] = _rows(con.execute(
            'SELECT r.session, r.project, r.prompt_idx, MIN(r.ts) ts, ' + _sums('r.') +
            ' FROM ureq r' + mw +
            ' GROUP BY r.session, r.prompt_idx ORDER BY toplam DESC LIMIT 10', margs))
        aw, aargs = _where(days, project, 'r.', 'r.agent_type IS NOT NULL', day, hour, now=now)
        out['top_ajan'] = _rows(con.execute(
            'SELECT r.session, r.project, r.agent_type, ' + _sums('r.') +
            ' FROM ureq r' + aw +
            ' GROUP BY r.file ORDER BY toplam DESC LIMIT 10', aargs))
        out['araclar'] = _rows(con.execute(
            'SELECT tool, COUNT(*) cagri, SUM(chars) karakter FROM utools' + dwhere +
            ' GROUP BY tool ORDER BY karakter DESC LIMIT 25', dargs))
        out['hooklar'] = _rows(con.execute(
            'SELECT hook, COUNT(*) adet, SUM(chars) karakter FROM uhooks' + dwhere + ' GROUP BY hook ORDER BY karakter DESC', dargs))
        out['sicrama'] = _jumps(con, where, args)
        # Açılış: yalnız ilk API cevabı kendine ait olan ana oturumlar.
        startup_clauses = ["session IN (SELECT session FROM ureq WHERE ctx_idx = 1 AND agent_type IS NULL)"]
        startup_args = []
        if project:
            startup_clauses.append('project = ?')
            startup_args.append(project)
        starts = _rows(con.execute('SELECT session, ts, project, first_ctx, parts FROM startup WHERE ' +
                                   ' AND '.join(startup_clauses) + ' ORDER BY ts', startup_args))
        cutoff = _cutoff_day(days, now=now)
        if cutoff or day or hour is not None:
            def _in_filter(ts):
                try:
                    local = datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone()
                except _TS_ERRORS:
                    return False
                local_day = local.strftime('%Y-%m-%d')
                if cutoff and local_day < cutoff:
                    return False
                return (not day or local_day == day) and (hour is None or local.hour == hour)
            starts = [x for x in starts if _in_filter(x['ts'])]
        parts_total, ctx_values = {}, []
        for s in starts:
            ctx_values.append(s['first_ctx'] or 0)
            for k, v in json.loads(s['parts'] or '{}').items():
                parts_total[k] = parts_total.get(k, 0) + v
        n = len(starts) or 1
        out['acilis'] = {
            'oturum': len(starts),
            'ortalama_baglam': round(sum(ctx_values) / n) if starts else None,
            'medyan_baglam': round(median(ctx_values)) if ctx_values else None,
            'en_buyuk': max(ctx_values) if ctx_values else None,
            'parcalar': sorted(({'ad': k, 'ortalama_karakter': round(v / n)} for k, v in parts_total.items()),
                               key=lambda x: -x['ortalama_karakter']),
            'seri': [{'ts': s['ts'], 'baglam': s['first_ctx']} for s in starts[-60:]],
        }
        if starts:
            estimated = sum(p['ortalama_karakter'] for p in out['acilis']['parcalar']) / CHARS_PER_TOKEN
            out['acilis']['olculmeyen_kalan'] = max(round(out['acilis']['ortalama_baglam'] - estimated), 0)
        t = out['toplam']
        t['taze'] = (t.get('inp') or 0) + (t.get('out') or 0) + (t.get('cc5') or 0) + (t.get('cc1h') or 0)
        out['ajan_bekleme'] = _agent_waits(con, where, args)
        out['ipuclari'] = _tips(out)
        return out
    finally:
        con.close()


# 1 saatlik cache yazması girdinin 2 katı, 5 dakikalık 1,25 katıdır: subagentPromptCacheTtl ayarı ancak
# yeniden yazmalar toplam yazmanın yaklaşık %40'ını geçince kazandırır (0,75 / (2 - okuma katsayısı)).
WAIT_SHARE = 0.4


def _agent_waits(con, where, args):
    """Beş dakikalık cache süresi dolduktan sonra bağlamını yeniden yazan subagent istekleri.

    Ölçülen usage sayılarından: önceki istekten beş dakika ile bir saat arası sonra, önceki bağlamın
    yarısından azı cache'ten okunmuş ve yarısından fazlası yeniden yazılmışsa sayılır. Bir saatten uzun
    arada 1 saatlik cache de dolmuş olurdu."""
    row = con.execute(
        'SELECT COALESCE(SUM(cc), 0) yazma, COALESCE(SUM(CASE WHEN bekledi THEN cc END), 0) yeniden, '
        'COALESCE(SUM(bekledi), 0) kez FROM (SELECT *, cc5 > 0 AND cr < onceki * 0.5 AND cc > onceki * 0.5 '
        'AND (julianday(ts) - julianday(onceki_ts)) * 1440 BETWEEN 5 AND 60 bekledi FROM ('
        'SELECT day, project, ts, agent_type, cc5, cr, cc5 + cc1h cc, '
        'LAG(inp + cc5 + cc1h + cr) OVER sira onceki, LAG(ts) OVER sira onceki_ts '
        'FROM ureq WHERE agent_type IS NOT NULL WINDOW sira AS (PARTITION BY file ORDER BY ctx_idx)))' + where, args)
    return dict(row.fetchone())


def session_detail(state, session):
    con = connect(state)
    try:
        s = con.execute('SELECT session, project, first_ts, last_ts FROM sessions WHERE session=?', (session,)).fetchone()
        out = {'oturum': dict(s) if s else {'session': session}}
        out['istekler'] = _rows(con.execute(
            'SELECT ts, model, agent_type, prompt_idx, ctx_idx, inp, out, cc5, cc1h, cr, ' + TOTAL + ' toplam '
            'FROM ureq WHERE session=? AND agent_type IS NULL ORDER BY ts', (session,)))
        out['turlar'] = _rows(con.execute(
            'SELECT r.prompt_idx, MIN(r.ts) ts, ' + _sums('r.') + ' FROM ureq r '
            'WHERE r.session=? AND r.agent_type IS NULL GROUP BY r.prompt_idx ORDER BY r.prompt_idx', (session,)))
        out['ajanlar'] = _rows(con.execute(
            'SELECT f.agent_type, ' + _sums('r.') + ' FROM ureq r JOIN files f ON f.path=r.file '
            'WHERE r.session=? AND r.agent_type IS NOT NULL GROUP BY r.file ORDER BY toplam DESC', (session,)))
        out['araclar'] = _rows(con.execute(
            'SELECT tool, COUNT(*) cagri, SUM(chars) karakter FROM utools WHERE session=? GROUP BY tool ORDER BY karakter DESC',
            (session,)))
        st = con.execute('SELECT first_ctx, parts FROM startup WHERE session=?', (session,)).fetchone()
        out['acilis'] = {'baglam': st['first_ctx'], 'parcalar': json.loads(st['parts'] or '{}')} if st else None
        return out
    finally:
        con.close()


def _fmt(n):
    return f'{n / 1e6:.1f} M' if n >= 1e6 else f'{n / 1e3:.0f} K'


def _tips(data):
    """Ölçülen sayılardan çıkan gözlemler. Öneri değil gözlem; karar kullanıcının."""
    tips = []
    t = data['toplam'] or {}
    total = t.get('toplam') or 0
    if not total:
        return tips
    cr, cc = t.get('cr') or 0, (t.get('cc5') or 0) + (t.get('cc1h') or 0)
    if cc:
        tips.append({'baslik': 'Cache okuma ve yazma oranı',
                     'metin': f'Cache okuma {_fmt(cr)}, cache yazma {_fmt(cc)}: her yazılan token ortalama '
                              f'{cr / cc:.1f} kez okunmuş. Oran düşükse bağlam sık değişiyor ya da oturumlar kısa.'})
    agent = sum(a['toplam'] for a in data['ajan'] if a['ajan'] != 'ana oturum')
    if agent:
        tips.append({'baslik': 'Subagent payı',
                     'metin': f'Token\'ların %{100 * agent / total:.0f} kadarı subagent\'larda. Her subagent bağlamı sıfırdan kurar.'})
    wait = data['ajan_bekleme']
    if wait['yeniden'] >= WAIT_SHARE * wait['yazma'] and wait['kez'] > 1:
        tips.append({'baslik': 'Bekleyen subagent\'lar',
                     'metin': f"Subagent'lar 5 dakika ile 1 saat arası bekledikten sonra bağlamlarını {wait['kez']} kez yeniden yazmış: "
                              f"{_fmt(wait['yeniden'])} token, subagent cache yazmalarının %{100 * wait['yeniden'] / wait['yazma']:.0f} kadarı. "
                              'Claude Code\'un subagentPromptCacheTtl: "1h" ayarı cache\'i bir saat tutar; 1 saatlik yazma daha '
                              'pahalıdır, hiç beklemeyen kısa işlerde kazandırmaz.'})
    ac = data['acilis']
    if ac.get('ortalama_baglam'):
        big = ac['parcalar'][:3]
        names = ', '.join(f"{p['ad']} (~{_fmt(p['ortalama_karakter'] / CHARS_PER_TOKEN)} tahmin)" for p in big)
        tips.append({'baslik': 'Açılış yükü',
                     'metin': f"Bir oturum ilk cevabından önce ortalama {_fmt(ac['ortalama_baglam'])} token bağlamla başlıyor (ölçülen). "
                              f'En büyük bileşenler: {names}.'})
    hooks = data['hooklar']
    if hooks:
        h = hooks[0]
        tips.append({'baslik': 'Her mesajda eklenen hook bağlamı',
                     'metin': f"En büyüğü {h['hook']}: {h['adet']} kez, toplam ~{_fmt(h['karakter'] / CHARS_PER_TOKEN)} token (tahmin). "
                              'Bu metin sonraki her turda cache\'ten yeniden okunur.'})
    tools = data['araclar']
    if tools:
        top = tools[0]
        tips.append({'baslik': 'En büyük araç çıktısı',
                     'metin': f"{top['tool']}: {top['cagri']} çağrı, ~{_fmt(top['karakter'] / CHARS_PER_TOKEN)} token (tahmin). "
                              'Uzun çıktılar bağlamda kalır ve her turda yeniden okunur.'})
    jumps = data['sicrama']
    if jumps:
        tips.append({'baslik': 'Tek adımda sıçrayan bağlam',
                     'metin': f"{sum(j['kez'] for j in jumps)} istekte bağlam önceki iki isteğe göre {_fmt(JUMP_TOKENS)} token'dan fazla büyümüş, "
                              f"toplam {_fmt(sum(j['token'] for j in jumps))} (ölçülen). Token olarak en çoğu {jumps[0]['project']} projesinde: {jumps[0]['kez']} kez, {_fmt(jumps[0]['token'])}. "
                              'Neden ölçülmez; olası nedenler büyük bir dosya, uzun bir araç çıktısı ya da bağlı MCP araçlarının '
                              'tanımlarının ToolSearch olmadan topluca yüklenmesidir.'})
    models = data['model']
    if len(models) > 1:
        m = models[0]
        tips.append({'baslik': 'Model dağılımı',
                     'metin': f"Token'ların %{100 * m['toplam'] / total:.0f} kadarı {m['model']} modelinde."})
    return tips


def main(argv=None):
    import argparse
    import sys
    for stream in (sys.stdout, sys.stderr):
        if stream is None or not hasattr(stream, 'reconfigure'):
            continue
        if stream.isatty():
            stream.reconfigure(errors='replace')
        else:
            stream.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(
        prog='usage.py',
        description='Transkriptlerden ham mesaj metni saklamadan token kullanım ambarını günceller',
    )
    parser.add_argument('state', metavar='state-klasoru',
                        help='Ambarın yazılacağı state klasörü (vault dışında)')
    parser.add_argument('--projects-dir', type=Path, default=None,
                        help='Özel transkript klasörü (varsayılan: $CLAUDE_CONFIG_DIR/projects veya ~/.claude/projects)')
    args = parser.parse_args(argv)
    print(json.dumps(ingest(args.state, projects_dir=args.projects_dir), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
