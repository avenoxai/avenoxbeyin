"""Local opt-ins. A checkout cannot supply its own grants."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get("RUYA_CONFIG", Path.home()/".ruya/settings.json"))
VERSION = "0.6.0"
GRANTS = frozenset(("astra", "research", "continuous", "weekly", "monthly", "center",
                    "research_jev", "weekly_jev", "expanded_astra", "chat"))


class Broken(ValueError):
    """The path of settings.json, what is wrong and the next step. Never a value from the file."""


def _reason(exc):
    if isinstance(exc, PermissionError):
        return "okunamıyor, okuma izni yok. Dosyanın iznini düzeltin."
    if isinstance(exc, UnicodeError):
        return "UTF-8 değil. Dosyayı UTF-8 olarak kaydedin."
    if isinstance(exc, json.JSONDecodeError):
        return f"geçerli JSON değil (satır {exc.lineno}). Dosyayı düzeltin." if exc.doc.strip() else (
            "boş. Dosyayı silip kur.py prepare --apply çalıştırın.")
    if isinstance(exc, RecursionError):
        return "geçerli JSON değil, çok derin iç içe. Dosyayı düzeltin."
    if isinstance(exc, OSError):
        return f"okunamıyor ({type(exc).__name__}). Dosyayı kontrol edin."
    if isinstance(exc, KeyError):
        return f"içinde '{exc.args[0]}' alanı eksik. Alanı ekleyin."
    if isinstance(exc, ValueError):
        return f"kabul edilmedi: {exc}. Bu ayarı düzeltin."
    return "beklenen biçimde değil. settings.example.json ile karşılaştırıp düzeltin."


def missing():
    """Why there are no usable settings, for a command that needs them."""
    if os.path.isdir(CONFIG):
        return f"{CONFIG} bir dosya değil, klasör. Klasörü başka yere taşıyın."
    if os.path.islink(CONFIG) and not os.path.exists(CONFIG):
        return f"{CONFIG} olmayan bir dosyaya bağlantı. Bağlantıyı kaldırın."
    if not os.path.exists(CONFIG):
        return f"{CONFIG} yok. Önce kur.py prepare --apply çalıştırın."
    return f"{CONFIG} bu Rüya sürümüne ({VERSION}) ya da bu kuruluma ait değil. README.md ile karşılaştırıp düzeltin."


def read():
    try:
        return _read()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise Broken(f"{CONFIG} {_reason(exc)}") from exc


def _read():
    if not CONFIG.is_file():
        return {}
    if (not CONFIG.is_absolute() or CONFIG.resolve() != CONFIG or
            CONFIG.stat().st_nlink != 1 or CONFIG.stat().st_size > 32768):
        raise ValueError("bağlantısız, en çok 32 KB bir dosya olmalı")
    cfg = json.loads(CONFIG.read_text("utf-8-sig"))
    if cfg.get("version") != VERSION or Path(cfg.get("research_dir","")) != ROOT:
        return {}
    for key in ("vault","state","private","trial","project","skill","auto_dir"):
        p = Path(cfg[key])
        if not p.is_absolute() or p.resolve() != p:
            raise ValueError(f"'{key}' bağlantısız, mutlak bir yol olmalı")
    for key in ("private","trial"):
        p = Path(cfg[key])
        if any(p.is_relative_to(cfg[k]) or Path(cfg[k]).is_relative_to(p)
               for k in ("vault","state","project","skill","trial" if key=="private" else "private")):
            raise ValueError(f"'{key}' öteki klasörlerden ayrı olmalı")
        if any((d/".git").exists() for d in (p,*p.parents)):
            raise ValueError(f"'{key}' bir git deposunun içinde olamaz")
    return cfg


SETTINGS = read()
def path(key):
    return Path(SETTINGS.get(key, ROOT/"unconfigured"/key))


def _bindings(cfg):
    return {key: value for key, value in cfg.items() if key not in GRANTS}


def allowed(key):
    """The grant was on at start and still is. Another vault, folder, program or model ends every grant.

    Another grant does not: a paid answer that is already on its way must not be thrown away and
    bought again because the chat notice was switched off meanwhile. A grant that is switched on
    later opens nothing in a process that started without it.
    """
    try:
        now = read()
        return SETTINGS.get(key) is True and now.get(key) is True and _bindings(now) == _bindings(SETTINGS)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def permitted(*keys, stops=()):
    """The live grants and stop files of one send or edit."""
    return all(allowed(key) for key in keys) and not any((Path(folder)/"DUR").exists() for folder in stops)


def cleared(source, permission):
    """The one gate in front of everything that leaves. Call it, then send, with nothing in between.

    source rereads the notes and can take seconds, so permission (grants, stop file, provider switch)
    is read after it. Returns what is missing: "" when the text may go, else "source" or "permission".
    """
    if source() is not True:
        return "source"
    return "" if permission() is True else "permission"
