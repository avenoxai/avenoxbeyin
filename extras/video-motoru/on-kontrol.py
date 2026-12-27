#!/usr/bin/env python3
"""Video motoru ön kontrolü: HyperFrames hattının istediği araçları tek turda raporlar.

Kullanım:
    python on-kontrol.py            # insan okunur tablo
    python on-kontrol.py --json     # ajan/otomasyon için
    python on-kontrol.py --vault "<kasa yolu>"   # kasa köküne yazma iznini de dene

Çıkış kodu: zorunlu bir araç eksikse 1, hepsi hazırsa 0. Uyarılar çıkış kodunu değiştirmez.

Yalnız standart kütüphane kullanır. Kurulum yapmaz ve paket indirmez (`npx --offline --no-install`
yalnız kurulu olanı çalıştırır). Araçları kasa dışındaki bir klasörden yoklar; kasada duran
bir `node_modules` ya da komut kopyası çalışmaz. `--vault` verildiğinde kasa kökünde tek bir
geçici dosya oluşturup siler; klasör oluşturmaz, başka dosyaya dokunmaz.
"""
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile

MIN_NODE = 22
NODE_HINT = {
    "Windows": "winget install OpenJS.NodeJS.LTS",
    "Darwin": "brew install node",
    "Linux": "sudo apt install nodejs npm  (dağıtıma göre değişir)",
}
FFMPEG_HINT = {
    "Windows": "winget install Gyan.FFmpeg",
    "Darwin": "brew install ffmpeg",
    "Linux": "sudo apt install ffmpeg",
}


def run(command, timeout=20):
    """Komutu çalıştır, (kod, stdout+stderr) döndür. Araç yoksa (None, '')."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=timeout, check=False, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def neutral_folder():
    """Probes run from a folder no vault or project lives in and ordinary users cannot write to.

    npx runs a bare command from node_modules/.bin in the current folder and each parent, reads
    package.json and .npmrc there, and Windows looks for commands in the current folder first.
    The agent starts this script inside the vault, so that folder must not decide what runs."""
    if os.name == "nt":
        folder = os.environ.get("SystemRoot") or os.environ.get("windir") or ""
    else:
        folder = os.path.abspath(os.sep)
    return folder if os.path.isabs(folder) and os.path.isdir(folder) else None


def npm_project_above(folder):
    """The first node_modules/.bin/hyperframes or package.json that npx would use from folder."""
    current = os.path.realpath(folder)
    while True:
        bindir = os.path.join(current, "node_modules", ".bin")
        try:
            names = os.listdir(bindir)
        except OSError:
            names = []
        if any(name.lower().split(".")[0] == "hyperframes" for name in names):
            return bindir
        if os.path.isfile(os.path.join(current, "package.json")):
            return os.path.join(current, "package.json")
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def first_line(text):
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _record(report, name, status, detail, fix=""):
    report.append({"name": name, "status": status, "required": name not in ("ffprobe", "hyperframes"),
                   "detail": detail, "fix": fix})


def check_node(report):
    binary = shutil.which("node")
    if not binary:
        return _record(report, "node", "missing", f"Node.js {MIN_NODE}+ bulunamadı",
                       NODE_HINT.get(platform.system(), "Node.js kur"))
    code, output = run([binary, "--version"])
    version = first_line(output)
    match = re.match(r"v(\d+)\.", version)
    major = int(match.group(1)) if match else 0
    if code == 0 and major >= MIN_NODE:
        return _record(report, "node", "ok", version)
    _record(report, "node", "outdated", version or "sürüm okunamadı",
            f"Node.js {MIN_NODE}+ gerekli. {NODE_HINT.get(platform.system(), '')}".strip())


def check_npx(report):
    binary = shutil.which("npx")
    if not binary:
        return _record(report, "npx", "missing", "bulunamadı", "npm ile birlikte gelir; Node.js kurulumunu tamamla.")
    code, output = run([binary, "--version"])
    version = first_line(output)
    if code == 0 and version:
        return _record(report, "npx", "ok", version)
    _record(report, "npx", "error", f"komut çalışmadı (çıkış {code})",
            "npx var ama yanıt vermiyor; Node.js/npm kurulumunu onar.")


def check_ffmpeg(report):
    binary = shutil.which("ffmpeg")
    if not binary:
        _record(report, "ffmpeg", "missing", "bulunamadı", FFMPEG_HINT.get(platform.system(), "ffmpeg kur"))
    else:
        code, output = run([binary, "-version"])
        _record(report, "ffmpeg", "ok" if code == 0 else "error", first_line(output),
                "" if code == 0 else "ffmpeg çalışmıyor, yeniden kur.")
    if shutil.which("ffprobe"):
        _record(report, "ffprobe", "ok", "hazır")
    else:
        _record(report, "ffprobe", "missing", "bulunamadı", "ffmpeg paketiyle birlikte gelir; ayrı kurulum gerekmez.")


def check_hyperframes(report, folder=None):
    npx = shutil.which("npx")
    if not npx:
        return _record(report, "hyperframes", "unknown", "npx yok, kontrol edilemedi")
    try:
        here = os.path.realpath(os.getcwd())
    except OSError:
        here = None
    if not folder or here != os.path.realpath(folder):
        return _record(report, "hyperframes", "unknown",
                       "kasa dışında güvenli bir çalışma klasörüne geçilemedi, kontrol atlandı")
    found = npm_project_above(folder)
    if found:
        return _record(report, "hyperframes", "unknown", f"npx şu dosyayı kullanırdı, kontrol atlandı: {found}",
                       "Bu dosyayı sen koymadıysan sil; sonra betiği yeniden çalıştır.")
    code, output = run([npx, "--offline", "--no-install", "hyperframes", "--version"], timeout=45)
    if code == 0 and (version := first_line(output)):
        return _record(report, "hyperframes", "ok", version)
    _record(report, "hyperframes", "missing",
            "kurulu bulunamadı (npx --offline --no-install; genel kurulum ya da npx önbelleği)",
            "npm install -g hyperframes  (ya da ilk `npx hyperframes` çağrısı indirir)")


def check_vault_write(report, vault):
    """Probe the given vault ROOT; never create it and never create Video-Motoru."""
    if not vault:
        return
    root = os.path.abspath(vault)
    if not os.path.isdir(root):
        return _record(report, "kasa yazma", "error", f"kasa kökü yok: {root}",
                       "Var olan kasa kökünü ver; betik klasör oluşturmaz.")
    try:
        handle, probe = tempfile.mkstemp(prefix=".on-kontrol-", dir=root)
        os.close(handle)
        os.unlink(probe)
        _record(report, "kasa yazma", "ok", root)
    except OSError as error:
        _record(report, "kasa yazma", "error", f"{root}: {error}", "Klasör iznini düzelt ya da --vault yolunu değiştir.")


def summarize(report):
    return {
        "ok": all(item["status"] == "ok" or not item["required"] for item in report),
        "blocking": [item for item in report if item["required"] and item["status"] != "ok"],
        "warnings": [item for item in report if not item["required"] and item["status"] not in ("ok", "unknown")],
        "platform": f"{platform.system()} {platform.release()}",
        "python": sys.version.split()[0],
    }


MARK = {"ok": "OK  ", "missing": "YOK ", "outdated": "ESKI", "error": "HATA", "unknown": "?   "}


def print_human(report, summary):
    print(f"Video motoru ön kontrolü · {summary['platform']} · Python {summary['python']}")
    print("-" * 68)
    for item in report:
        print(f"{MARK.get(item['status'], item['status']):5} {item['name']:<14} {item['detail']}")
        if item["status"] != "ok" and item.get("fix"):
            print(f"      -> {item['fix']}")
    print("-" * 68)
    if summary["blocking"]:
        print("Eksik zorunlu araç: " + ", ".join(item["name"] for item in summary["blocking"]))
        print("Yukarıdaki kurulum satırlarını uygulayıp betiği yeniden çalıştır.")
    else:
        print("Zorunlu araçlar hazır. Video motoru kurulumuna geçebilirsin.")
    if summary["warnings"]:
        print("Uyarı (zorunlu değil): " + ", ".join(item["name"] for item in summary["warnings"]))


def main(argv=None):
    # A Windows pipe opens with the local code page (cp1252, for example), which has no Turkish letters.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Video motoru ön kontrolü")
    parser.add_argument("--json", action="store_true", help="makine okunur çıktı")
    parser.add_argument("--vault", default="", help="kasa kökü; verilirse kasa köküne yazma denenir")
    args = parser.parse_args(argv)
    vault = os.path.abspath(os.path.expanduser(args.vault)) if args.vault else ""

    # Tool lookups and probes run from a neutral folder, never from the vault the agent sits in.
    try:
        previous = os.getcwd()
    except OSError:
        previous = None
    folder = neutral_folder()
    try:
        os.chdir(folder)
    except (OSError, TypeError):
        folder = None
    report = []
    try:
        check_node(report)
        check_npx(report)
        check_ffmpeg(report)
        check_hyperframes(report, folder)
    finally:
        if previous:
            try:
                os.chdir(previous)
            except OSError:
                pass
    check_vault_write(report, vault)
    summary = summarize(report)

    if args.json:
        print(json.dumps({"checks": report, "summary": summary}, ensure_ascii=False, indent=2))
    else:
        print_human(report, summary)
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
