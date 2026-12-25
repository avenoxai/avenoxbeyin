"""Local opt-ins. A checkout cannot supply its own grants."""
import json
import os
from pathlib import Path
import stat

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get("RUYA_CONFIG", Path.home()/".ruya/settings.json"))
VERSION = "0.6.0"
GRANTS = frozenset(("astra", "research", "continuous", "weekly", "monthly", "center",
                    "research_jev", "weekly_jev", "expanded_astra", "chat"))


def read():
    if not os.path.lexists(CONFIG):
        return {}
    if not CONFIG.is_absolute() or CONFIG.resolve() != CONFIG:
        raise ValueError("unsafe settings")
    try:
        info = CONFIG.lstat()
    except OSError as exc:
        raise ValueError("unsafe settings") from exc
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_reparse_tag", 0) or
            info.st_nlink != 1 or info.st_size > 32768):
        raise ValueError("unsafe settings")
    cfg = json.loads(CONFIG.read_text("utf-8-sig"))
    if cfg.get("version") != VERSION or Path(cfg.get("research_dir","")) != ROOT:
        return {}
    for key in ("vault","state","private","trial","project","skill","auto_dir"):
        p = Path(cfg[key])
        if not p.is_absolute() or p.resolve() != p:
            raise ValueError("absolute paths required")
    for key in ("private","trial"):
        p = Path(cfg[key])
        if any(p.is_relative_to(cfg[k]) or Path(cfg[k]).is_relative_to(p)
               for k in ("vault","state","project","skill","trial" if key=="private" else "private")):
            raise ValueError("separate private storage required")
        if any((d/".git").exists() for d in (p,*p.parents)):
            raise ValueError("private storage in repository")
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
    return all(allowed(key) for key in keys) and not any(os.path.lexists(Path(folder)/"DUR") for folder in stops)


def cleared(source, permission):
    """The one gate in front of everything that leaves. Call it, then send, with nothing in between.

    source rereads the notes and can take seconds, so permission (grants, stop file, provider switch)
    is read after it. Returns what is missing: "" when the text may go, else "source" or "permission".
    """
    if source() is not True:
        return "source"
    return "" if permission() is True else "permission"
