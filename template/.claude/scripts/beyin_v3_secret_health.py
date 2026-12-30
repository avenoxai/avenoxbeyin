"""Local redaction counts and write-refusal diagnostics."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3


class OutsideSecretRefused(ValueError):
    """A write from a folder outside the vault, secret_filter off, carries a recognized secret."""


def refusal(where, inside_hint=True):
    """The refusal message: names the field or option, never the value."""
    return ("refused: " + where + " holds what looks like a secret (API key, token or password); "
            "nothing with it was written. Remove that value and run the command again. This check "
            "applies to writes run from a folder outside the vault while secret_filter is off; if the "
            "text is not a secret, write it without the full value" +
            (", or run the same command from the vault folder." if inside_hint else "."))


def record(state, count):
    """Persist only aggregate counts outside the vault; never persist matches."""
    if type(count) is not int or count < 0:
        raise ValueError('redaction count must be a nonnegative integer')
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state / 'secret-filter.sqlite3'
    if path.is_symlink():
        raise ValueError('secret filter health database must not be a symlink')
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS health (id INTEGER PRIMARY KEY CHECK(id=1), total INTEGER NOT NULL, last_count INTEGER NOT NULL, last_at TEXT)')
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT total FROM health WHERE id=1').fetchone()
        total = (row[0] if row else 0) + count
        db.execute('INSERT OR REPLACE INTO health VALUES (1,?,?,?)',
                   (total, count, datetime.now(timezone.utc).isoformat()))
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return {'total': total, 'last_count': count}


def health(state):
    path = Path(state) / 'secret-filter.sqlite3'
    if not path.exists() or path.is_file() and not path.stat().st_size:  # a full disk leaves the new file empty
        return {'total': 0, 'last_count': 0, 'last_at': None}
    if path.is_symlink() or not path.is_file():
        raise ValueError('secret filter health database must be a regular file')
    with closing(sqlite3.connect(path, timeout=2)) as db:
        row = db.execute('SELECT total,last_count,last_at FROM health WHERE id=1').fetchone()
    return ({'total': row[0], 'last_count': row[1], 'last_at': row[2]}
            if row else {'total': 0, 'last_count': 0, 'last_at': None})
