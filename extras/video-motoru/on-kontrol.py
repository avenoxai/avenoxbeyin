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


def mutlak_girdi(girdi):
    """PATH girdisi mutlak mı? Boş, göreli ve (Windows'ta) sürücüsüz girdiler bulunduğun klasör demektir."""
    girdi = girdi.strip().strip('"')
    return bool(girdi) and os.path.isabs(girdi) and (os.name != "nt" or bool(os.path.splitdrive(girdi)[0]))


def cocuk_ortami():
    """Alt süreç PATH'inden göreli girdileri çıkarır ve Windows'ta CWD aramasını kapatır."""
    ortam = dict(os.environ)
    if "PATH" in ortam:
        ortam["PATH"] = os.pathsep.join(g for g in ortam["PATH"].split(os.pathsep) if mutlak_girdi(g))
    if os.name == "nt":
        ortam["NoDefaultCurrentDirectoryInExePath"] = "1"
    return ortam


def yoldan_bul(ad):
    """`ad` programını PATH'ten bulur; CWD içindeki ya da göreli PATH'ten gelen kopyayı reddeder."""
    try:
        burasi = os.path.normcase(os.path.realpath(os.getcwd()))
    except (OSError, ValueError):
        burasi = None
    yol_listesi = os.environ.get("PATH")
    temiz_yol = os.pathsep.join(
        g for g in (yol_listesi or "").split(os.pathsep)
        if mutlak_girdi(g) and (burasi is None or os.path.normcase(os.path.realpath(g.strip().strip('"'))) != burasi)
    ) if yol_listesi is not None else None
    eski_nodef = os.environ.get("NoDefaultCurrentDirectoryInExePath")
    eski_path = os.environ.get("PATH")
    if os.name == "nt":
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    if temiz_yol is not None:
        os.environ["PATH"] = temiz_yol
    try:
        bulunan = shutil.which(ad)
    finally:
        if os.name == "nt":
            if eski_nodef is None:
                os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
            else:
                os.environ["NoDefaultCurrentDirectoryInExePath"] = eski_nodef
        if temiz_yol is not None:
            if eski_path is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = eski_path
    if not bulunan:
        return None
    dizin = os.path.dirname(bulunan)
    if not dizin:
        return None
    try:
        if burasi is not None and os.path.normcase(os.path.realpath(dizin)) == burasi:
            return None
    except (OSError, ValueError):
        return None
    return bulunan


def run(command, timeout=20):
    """Komutu çalıştır, (kod, stdout+stderr) döndür. Araç yoksa ya da zaman aşılırsa (None, '')."""
    cwd = None
    if command and os.path.dirname(str(command[0])):
        command = [os.path.abspath(str(command[0])), *command[1:]]
        cwd = os.path.dirname(command[0]) or None
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=timeout, check=False, shell=False, cwd=cwd, env=cocuk_ortami())
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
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


def check_node(report):
    binary = yoldan_bul("node")
    if not binary:
        report.append({"name": "node", "status": "missing", "required": True,
                       "detail": f"Node.js {MIN_NODE}+ bulunamadı",
                       "fix": NODE_HINT.get(platform.system(), "Node.js kur")})
        return
    code, output = run([binary, "--version"])
    version = first_line(output)
    match = re.match(r"v(\d+)\.", version)
    major = int(match.group(1)) if match else 0
    ok = code == 0 and major >= MIN_NODE
    report.append({
        "name": "node",
        "status": "ok" if ok else "outdated",
        "required": True,
        "detail": version or "sürüm okunamadı",
        "fix": "" if ok else f"Node.js {MIN_NODE}+ gerekli. {NODE_HINT.get(platform.system(), '')}".strip(),
    })


def check_npx(report):
    binary = yoldan_bul("npx")
    if not binary:
        report.append({"name": "npx", "status": "missing", "required": True, "detail": "bulunamadı",
                       "fix": "npm ile birlikte gelir; Node.js kurulumunu tamamla."})
        return
    code, output = run([binary, "--version"])
    version = first_line(output)
    ok = code == 0 and bool(version)
    report.append({"name": "npx", "status": "ok" if ok else "error", "required": True,
                   "detail": version if ok else f"komut çalışmadı (çıkış {code})",
                   "fix": "" if ok else "npx var ama yanıt vermiyor; Node.js/npm kurulumunu onar."})


def check_ffmpeg(report):
    binary = yoldan_bul("ffmpeg")
    if not binary:
        report.append({"name": "ffmpeg", "status": "missing", "required": True, "detail": "bulunamadı",
                       "fix": FFMPEG_HINT.get(platform.system(), "ffmpeg kur")})
    else:
        code, output = run([binary, "-version"])
        report.append({"name": "ffmpeg", "status": "ok" if code == 0 else "error", "required": True,
                       "detail": first_line(output), "fix": "" if code == 0 else "ffmpeg çalışmıyor, yeniden kur."})
    probe = yoldan_bul("ffprobe")
    report.append({"name": "ffprobe", "status": "ok" if probe else "missing", "required": False,
                   "detail": "bulunamadı" if not probe else "hazır",
                   "fix": "" if probe else "ffmpeg paketiyle birlikte gelir; ayrı kurulum gerekmez."})


def check_hyperframes(report, folder=None):
    npx = yoldan_bul("npx")
    if not npx:
        report.append({"name": "hyperframes", "status": "unknown", "required": False,
                       "detail": "npx yok, kontrol edilemedi", "fix": ""})
        return
    try:
        here = os.path.realpath(os.getcwd())
    except OSError:
        here = None
    if not folder or here != os.path.realpath(folder):
        report.append({"name": "hyperframes", "status": "unknown", "required": False,
                       "detail": "kasa dışında güvenli bir çalışma klasörüne geçilemedi, kontrol atlandı",
                       "fix": ""})
        return
    found = npm_project_above(folder)
    if found:
        report.append({"name": "hyperframes", "status": "unknown", "required": False,
                       "detail": f"npx şu dosyayı kullanırdı, kontrol atlandı: {found}",
                       "fix": "Bu dosyayı sen koymadıysan sil; sonra betiği yeniden çalıştır."})
        return
    code, output = run([npx, "--offline", "--no-install", "hyperframes", "--version"], timeout=45)
    if code == 0 and first_line(output):
        report.append({"name": "hyperframes", "status": "ok", "required": False,
                       "detail": first_line(output), "fix": ""})
        return
    report.append({"name": "hyperframes", "status": "missing", "required": False,
                   "detail": "kurulu bulunamadı (npx --offline --no-install; genel kurulum ya da npx önbelleği)",
                   "fix": "npm install -g hyperframes  (ya da ilk `npx hyperframes` çağrısı indirir)"})


def check_vault_write(report, vault):
    """Probe the given vault ROOT; never create it and never create Video-Motoru."""
    if not vault:
        return
    root = os.path.abspath(vault)
    if not os.path.isdir(root):
        report.append({"name": "kasa yazma", "status": "error", "required": True,
                       "detail": f"kasa kökü yok: {root}",
                       "fix": "Var olan kasa kökünü ver; betik klasör oluşturmaz."})
        return
    try:
        handle, probe = tempfile.mkstemp(prefix=".on-kontrol-", dir=root)
        os.close(handle)
        os.unlink(probe)
        report.append({"name": "kasa yazma", "status": "ok", "required": True,
                       "detail": root, "fix": ""})
    except OSError as error:
        report.append({"name": "kasa yazma", "status": "error", "required": True,
                       "detail": f"{root}: {error}", "fix": "Klasör iznini düzelt ya da --vault yolunu değiştir."})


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
    vault = os.path.abspath(args.vault) if args.vault else ""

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
