"""Local opt-ins. A checkout cannot supply its own grants."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get("RUYA_CONFIG", Path.home()/".ruya/settings.json"))
VERSION = "0.5.0"


def read():
    if not CONFIG.is_file():
        return {}
    if (not CONFIG.is_absolute() or CONFIG.resolve() != CONFIG or
            CONFIG.stat().st_nlink != 1 or CONFIG.stat().st_size > 32768):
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


def allowed(key):
    try:
        return SETTINGS.get(key) is True and read() == SETTINGS
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
