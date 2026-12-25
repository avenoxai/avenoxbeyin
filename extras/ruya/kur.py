"""Single optional Rüya package. No grants or scheduled jobs on import."""
import argparse
from datetime import datetime, timedelta
import hashlib
import os
import json
from pathlib import Path
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    sys.dont_write_bytecode = True  # a __pycache__ here would be imported, and later refused by the upgrade

HERE = Path(__file__).resolve().parent
VERSION = "0.6.0"
FLAGS = ("astra", "research", "continuous", "weekly", "monthly", "center",
         "research_jev", "weekly_jev", "expanded_astra", "chat")


def install(vault, apply):
    vault = vault.expanduser().resolve(strict=True)
    targets = [vault/root/"skills/ruya" for root in (".agents", ".claude", ".kiro")]
    target = targets[0]
    if sys.version_info < (3,11):
        raise ValueError("Python 3.11+")
    if not (vault/"beyin.py").is_file() or not (vault/".beyin-runtime.json").is_file():
        raise ValueError("V3 kasası gerekli")
    sys.path.insert(0, str(HERE))
    import upgrade
    if upgrade.inside(HERE, vault):
        raise ValueError("Kurucuyu kasa dışındaki kaynak kopyasından çalıştırın")
    unfinished = any(upgrade.interrupted(p) for p in targets)
    if unfinished or any(os.path.lexists(p) for p in targets):
        if not unfinished and target.exists() and all(
                upgrade.files(p.resolve()) == upgrade.files(HERE) for p in targets if p.exists()):
            print("Rüya zaten güncel.")
        else:
            print(upgrade.apply(vault, write=apply))
    else:
        args = [sys.executable, "-B", "-X", "utf8", str(vault/"beyin.py"),
                "skill-import", "--source", str(HERE)]
        subprocess.run(args + ["--plan"], cwd=vault, check=True)
        if apply:
            subprocess.run(args, cwd=vault, check=True)
    print("Paket:", target, "• otomasyon ayrıca seçilir. Bkz. README.md")


def draft(vault, home):
    state = Path(json.loads((vault/".beyin-runtime.json").read_bytes())["state"])
    if not state.is_absolute() or not state.is_dir():
        raise ValueError("Geçerli V3 durum dizini gerekli")
    cfg = json.loads((HERE/"settings.example.json").read_bytes())
    now = datetime.now().astimezone()
    sunday = now.date() + timedelta(days=(6-now.weekday()) % 7)
    month = (now.date().replace(day=28)+timedelta(days=4)).replace(day=1)
    cfg.update(vault=str(vault), state=str(state), skill=str(HERE), project=str(home/"no-project"),
               auto_dir=str(HERE/"auto"), research_dir=str(HERE/"research"),
               trial=str(home/"trial"), private=str(home/"reviews"),
               cli="", e5_dir=str(home/"e5"), e5_python=str(home/"venv/Scripts/python.exe"),
               utc_offset_minutes=int(now.utcoffset().total_seconds()/60),
               first_weekly=sunday.isoformat(), first_monthly=month.isoformat())
    return cfg


def installed():
    vault = HERE.parents[2]
    if HERE != vault/".agents/skills/ruya":
        raise ValueError("Kasanın .agents/skills/ruya kopyasını kullanın")
    return vault


def prepare(apply):
    vault = installed()
    home = Path.home()/".ruya"
    if os.environ.get("RUYA_CONFIG"):
        raise ValueError("Özel RUYA_CONFIG var. Mevcut ayarlara bakın.")
    path = home/"settings.json"
    data = draft(vault, home)
    print(path, "• Tüm izinler kapalı. Mevcut dosya korunur.")
    if not apply:
        return
    if home.resolve() != home or any((p/".git").exists() for p in (home,*home.parents)):
        raise ValueError("Ayrı, özel yerel dizin gerekli")
    home.mkdir(mode=0o700, exist_ok=True)
    if path.exists():
        raise FileExistsError("Mevcut ayarları inceleyin")
    for key in ("trial", "private"):
        p = Path(data[key])
        if p.resolve() != p or (p.exists() and any(p.iterdir())):
            raise ValueError("Dolu veya yönlendirilmiş dizin: " + key)
        p.mkdir(mode=0o700, exist_ok=True)
    with path.open("x", encoding="utf8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)


def check(vault, cfg, *, encode=False):
    if cfg.get("version") != VERSION or cfg["vault"] != str(vault):
        raise ValueError("Sürüm veya kasa uyuşmuyor")
    for key in FLAGS:
        if type(cfg.get(key)) is not bool:
            raise ValueError(key)
    for feature, need in (("continuous","research"), ("chat","research"),
                          ("weekly_jev","weekly"), ("research_jev","research"),
                          ("research","astra"), ("weekly","astra"), ("monthly","astra")):
        if cfg[feature] and not cfg[need]:
            raise ValueError(feature + " requires " + need)
    expected = draft(vault, Path.home()/".ruya")
    for key in ("skill", "state", "auto_dir", "research_dir"):
        if cfg[key] != expected[key]:
            raise ValueError(key)
    if cfg["weekly"]:
        project = Path(cfg["project"])
        if not project.is_dir() or project.resolve().parent != Path.home()/".claude/projects":
            raise ValueError("Tek bir Claude proje dizini seçin")
    for key in ("trial", "private"):
        if not Path(cfg[key]).is_dir() or (Path(cfg[key])/"DUR").exists():
            raise ValueError(key + ": dizin eksik veya DUR etkin")
    if cfg["astra"]:
        exe = Path(cfg["cli"])
        if not exe.is_absolute() or not exe.is_file():
            raise ValueError("Codex CLI")
        with exe.open("rb") as fp:
            if hashlib.file_digest(fp, "sha256").hexdigest() != cfg["cli_sha256"]:
                raise ValueError("Codex CLI SHA-256")
        identity = Path(cfg["trial"])/"remote-identities.json"
        if identity.resolve() != identity or not identity.is_file():
            raise ValueError("remote-identities.json")
        names = json.loads(identity.read_bytes())
        if not all(isinstance(names.get(k), list) for k in ("hard","aliases")):
            raise ValueError("hard / aliases")
    if cfg["weekly_jev"] or cfg["research_jev"]:
        out = subprocess.check_output([sys.executable,"-B",str(vault/"beyin.py"),"jev","status"],cwd=vault)
        j = json.loads(out)
        if not (j.get("configured") and j.get("provider")=="typesafe" and
                j.get("mode") in ("on","shadow") and j.get("features",{}).get("context") is True and
                not j.get("kill_switch") and j.get("key_present")):
            raise ValueError("Jev TypeSafe context • bkz. README.md")
    if cfg["research"]:
        for f in [Path(cfg["e5_python"]), Path(cfg["e5_dir"])/"model.onnx",
                  Path(cfg["e5_dir"])/"tokenizer.json"]:
            if not f.is_absolute() or not f.is_file():
                raise ValueError("E5: " + f.name)
        if encode:
            from embedding import EmbeddingIndex
            with tempfile.TemporaryDirectory() as tmp:
                with EmbeddingIndex(Path(tmp)/"probe.bin", model="e5-base", timeout=120) as model:
                    if len(model.encode(["Yerel deneme"])[0]) != 768:
                        raise ValueError("E5 boyutu")
            print("E5 768 OK")
    print("Etkin izinler:", [k for k in FLAGS if cfg[k]])


def _komut_cikisi():
    """Terminal kodlamasını koru; yönlendirilen çıktı ve hata iletileri UTF-8 olsun."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None or not hasattr(stream, "reconfigure"):
            continue
        if stream.isatty():
            stream.reconfigure(errors="backslashreplace")
        else:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def main():
    _komut_cikisi()
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install","prepare","check","start"])
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.action == "install":
        if not args.vault:
            parser.error("--vault")
        return install(args.vault, args.apply)
    if args.action == "prepare":
        return prepare(args.apply)
    vault = installed()
    sys.path.insert(0,str(HERE/"research"))
    import ruya_settings as cfg
    if args.action == "start":
        # Refused before check: its E5 probe takes minutes and needs no answer for a start that cannot happen.
        if not args.apply or not cfg.allowed("research") or not cfg.allowed("astra"):
            parser.error("start --apply requires research + astra")
        import trial
        if (trial.HOME/"trial.db").exists():
            raise FileExistsError("Mevcut araştırma korunuyor. trial.py status")
    check(vault, cfg.read(), encode=True)
    if args.action == "start":
        trial.init()
        trial.start()
        subprocess.run([sys.executable,"-E","-s","-B","-X","utf8",
                        str(HERE/"research/engine.py"),"cycle"],check=True)


if __name__ == "__main__":
    main()
