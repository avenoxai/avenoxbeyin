#!/usr/bin/env python3
"""three.js motoru ön kontrolü: sahne yapmak ve kareye bakmak için gerekenleri tek turda raporlar.

Kullanım:
    python3 kontrol.py                      # bulunduğun klasörü proje sayar
    python3 kontrol.py --proje <klasör>     # başka bir proje klasörü
    python3 kontrol.py --json               # ajan ve otomasyon için

Çıkış kodu: zorunlu bir parça eksikse 1, hepsi hazırsa 0. Uyarılar çıkış kodunu değiştirmez.

Yalnız standart kütüphane kullanır. Hiçbir şey kurmaz, indirmez, ağa çıkmaz; yalnız `node --version`
ve `npm --version` çalıştırır ve dosya sistemine bakar.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

MIN_NODE = 18
THREE_HEDEF = "0.187"
NODE_IPUCU = {
    "Windows": "winget install OpenJS.NodeJS.LTS",
    "Darwin": "brew install node  (ya da https://nodejs.org)",
    "Linux": "dağıtımının nodejs ve npm paketi ya da https://nodejs.org",
}
TARAYICI_IPUCU = "Google Chrome ya da Microsoft Edge kur; bak.mjs tarayıcı indirmez, kurulu olanı kullanır."
PAKET_IPUCU = "Proje klasöründe: npm install three playwright-core  (kullanıcıya sormadan çalıştırma)"


def mutlak_girdi(girdi):
    """PATH girdisi mutlak mı? Boş, göreli ve (Windows'ta) sürücüsüz girdiler bulunduğun klasör demektir."""
    girdi = girdi.strip().strip('"')
    return bool(girdi) and os.path.isabs(girdi) and (os.name != "nt" or bool(os.path.splitdrive(girdi)[0]))


def calistir(komut, sure=20):
    """Komutu çalıştır, (kod, çıktı) döndür. Araç yoksa ya da çalışmazsa (None, '').

    Araç kendi klasöründe çalışır, proje ya da not kasası klasöründe değil: npm.cmd gibi bir
    sarmalayıcı çıplak `node` başlatır (Windows'ta cmd.exe onu önce bulunduğu klasörde arar, göreli
    PATH girdisi de o klasörü gösterir) ve npm bulunduğu klasördeki .npmrc'yi okur. Çocuğun PATH'inden
    göreli girdiler çıkar, Windows'ta NoDefaultCurrentDirectoryInExePath de verilir."""
    ortam = dict(os.environ)
    if "PATH" in ortam:
        ortam["PATH"] = os.pathsep.join(g for g in ortam["PATH"].split(os.pathsep) if mutlak_girdi(g))
    if os.name == "nt":
        ortam["NoDefaultCurrentDirectoryInExePath"] = "1"
    try:
        sonuc = subprocess.run(komut, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=sure,
                               check=False, cwd=os.path.dirname(komut[0]) or None, env=ortam)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, ""
    return sonuc.returncode, (sonuc.stdout or "") + (sonuc.stderr or "")


def ilk_satir(metin):
    for satir in metin.splitlines():
        if satir.strip():
            return satir.strip()
    return ""


def yoldan_bul(ad):
    """`ad` programının PATH'teki mutlak yolu ya da None.

    shutil.which Windows'ta önce bulunduğun klasöre bakar (proje ya da not kasası) ve göreli PATH
    girdilerini her yerde izler; oraya bırakılmış bir npm.cmd ya da node.exe bu kontrolde çalışırdı.
    Burada yalnız mutlak PATH girdileri taranır, bulunduğun klasörü gösteren girdi de atlanır."""
    yol_listesi = os.environ.get("PATH")
    if yol_listesi is None:
        yol_listesi = os.defpath
    try:
        burasi = os.path.normcase(os.path.realpath(os.getcwd()))
    except (OSError, ValueError):
        burasi = None
    adlar = [ad]
    if os.name == "nt":
        uzantilar = [u for u in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if u.strip()]
        if not any(ad.lower().endswith(u.lower()) for u in uzantilar):
            adlar = [ad + u for u in uzantilar]
    for girdi in yol_listesi.split(os.pathsep):
        girdi = girdi.strip().strip('"')
        if not girdi or not os.path.isabs(girdi) or (os.name == "nt" and not os.path.splitdrive(girdi)[0]):
            continue
        try:
            if burasi is not None and os.path.normcase(os.path.realpath(girdi)) == burasi:
                continue
        except (OSError, ValueError):
            continue
        for aday in adlar:
            tam = os.path.join(girdi, aday)
            if os.path.isfile(tam) and os.access(tam, os.X_OK):
                return tam
    return None


def node_bak(rapor):
    ikili = yoldan_bul("node")
    if not ikili:
        rapor.append({"ad": "node", "durum": "yok", "zorunlu": True, "ayrinti": f"Node.js {MIN_NODE}+ bulunamadı",
                      "ipucu": NODE_IPUCU.get(platform.system(), "Node.js kur")})
        return
    kod, cikti = calistir([ikili, "--version"])
    surum = ilk_satir(cikti)
    eslesme = re.match(r"v(\d+)\.", surum)
    ana = int(eslesme.group(1)) if eslesme else 0
    tamam = kod == 0 and ana >= MIN_NODE
    rapor.append({"ad": "node", "durum": "tamam" if tamam else "eski", "zorunlu": True,
                  "ayrinti": surum or "sürüm okunamadı",
                  "ipucu": "" if tamam else f"Node.js {MIN_NODE}+ gerekli. {NODE_IPUCU.get(platform.system(), '')}".strip()})


def npm_bak(rapor):
    ikili = yoldan_bul("npm")
    if not ikili:
        rapor.append({"ad": "npm", "durum": "yok", "zorunlu": True, "ayrinti": "bulunamadı",
                      "ipucu": "npm Node.js ile gelir; Node.js kurulumunu tamamla."})
        return
    kod, cikti = calistir([ikili, "--version"])
    surum = ilk_satir(cikti)
    tamam = kod == 0 and bool(surum)
    rapor.append({"ad": "npm", "durum": "tamam" if tamam else "hata", "zorunlu": True,
                  "ayrinti": surum if tamam else f"komut çalışmadı (çıkış {kod})",
                  "ipucu": "" if tamam else "npm var ama yanıt vermiyor; Node.js kurulumunu onar."})


def tarayici_adaylari():
    """(ad, yol, kanal) üçlüleri. Kanal, bak.mjs'in playwright'e vereceği adtır; Chromium'da yoktur."""
    sistem = platform.system()
    adaylar = []
    if sistem == "Darwin":
        for kok in (Path("/Applications"), Path.home() / "Applications"):
            adaylar += [("Chrome", kok / "Google Chrome.app/Contents/MacOS/Google Chrome", "chrome"),
                        ("Edge", kok / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "msedge"),
                        ("Chromium", kok / "Chromium.app/Contents/MacOS/Chromium", None)]
    elif sistem == "Windows":
        kokler = [os.environ.get(ad) for ad in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for kok in filter(None, kokler):
            adaylar += [("Chrome", Path(kok) / "Google/Chrome/Application/chrome.exe", "chrome"),
                        ("Edge", Path(kok) / "Microsoft/Edge/Application/msedge.exe", "msedge")]
    else:
        adaylar += [("Chrome", Path("/opt/google/chrome/chrome"), "chrome"),
                    ("Edge", Path("/opt/microsoft/msedge/msedge"), "msedge")]
    for komut, ad, kanal in (("google-chrome", "Chrome", "chrome"), ("google-chrome-stable", "Chrome", "chrome"),
                             ("microsoft-edge", "Edge", "msedge"), ("microsoft-edge-stable", "Edge", "msedge"),
                             ("chromium", "Chromium", None), ("chromium-browser", "Chromium", None),
                             ("chrome", "Chrome", "chrome"), ("msedge", "Edge", "msedge")):
        yol = yoldan_bul(komut)
        if yol:
            adaylar.append((ad, Path(yol), kanal))
    return adaylar


def tarayici_bak(rapor):
    bulunan = [(ad, yol, kanal) for ad, yol, kanal in tarayici_adaylari() if yol.is_file()]
    if not bulunan:
        rapor.append({"ad": "tarayici", "durum": "yok", "zorunlu": True,
                      "ayrinti": "Chrome, Edge ya da Chromium bulunamadı", "ipucu": TARAYICI_IPUCU})
        return
    kanalli = [b for b in bulunan if b[2]]
    ad, yol, kanal = (kanalli or bulunan)[0]
    ayrinti = f"{ad}: {yol}"
    ipucu = "" if kanal else f"bak.mjs'e --tarayici \"{yol}\" ver (Chromium'un playwright kanalı yok)."
    rapor.append({"ad": "tarayici", "durum": "tamam", "zorunlu": True, "ayrinti": ayrinti, "ipucu": ipucu,
                  "kanal": kanal, "yol": str(yol)})


def node_modules_klasorleri(proje):
    """Node'un proje dışında da bakacağı yerler: üst klasörler, sonra NODE_PATH. bak.mjs bunları kullanmaz."""
    klasorler = [kat / "node_modules" for kat in proje.parents]
    for parca in os.environ.get("NODE_PATH", "").split(os.pathsep):
        if parca.strip():
            klasorler.append(Path(parca.strip()))
    return klasorler


def paket_surumu(tanim):
    try:
        veri = json.loads(tanim.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return str(veri.get("version", "?")) if isinstance(veri, dict) else "?"


def paket_sorunu(tanim):
    """Var olup okunamayan package.json'ın nesi bozuk; dosya hiç yoksa boş metin."""
    if not os.path.lexists(tanim):
        return ""
    if not os.path.exists(tanim):
        return "olmayan bir dosyaya bağlantı"
    if os.path.isdir(tanim):
        return "bir dosya değil, klasör"
    try:
        json.loads(tanim.read_text(encoding="utf-8"))
    except PermissionError:
        return "için okuma izni yok"
    except UnicodeError:
        return "UTF-8 değil"
    except json.JSONDecodeError as hata:
        return f"geçerli JSON değil (satır {hata.lineno})" if hata.doc.strip() else "boş"
    except RecursionError:
        return "geçerli JSON değil (çok derin iç içe)"
    except OSError as hata:
        return f"okunamadı ({type(hata).__name__})"
    return ""


def paket_bul(proje, ad):
    """Yalnız <proje>/node_modules/<ad>; bak.mjs ve tarayıcı da yalnız onu kullanır."""
    tanim = proje / "node_modules" / ad / "package.json"
    surum = paket_surumu(tanim)
    return (tanim.parent, surum) if surum is not None else (None, "")


def disaridaki_kopya(proje, ad):
    """Proje dışında bulunan kopya (üst klasör ya da NODE_PATH); başka biri koymuş olabilir, kullanılmaz."""
    for klasor in node_modules_klasorleri(proje):
        if paket_surumu(klasor / ad / "package.json") is not None:
            return klasor / ad
    return None


def paket_bak(rapor, proje, ad):
    yer, surum = paket_bul(proje, ad)
    if not yer:
        ayrinti, ipucu = f"{proje} altında node_modules/{ad} yok", PAKET_IPUCU
        tanim = proje / "node_modules" / ad / "package.json"
        sorun = paket_sorunu(tanim)
        if sorun:
            ayrinti = f"{tanim} {sorun}"
            ipucu = f"node_modules/{ad} klasörünü taşıyıp paketi yeniden kur. {PAKET_IPUCU}"
        disarida = disaridaki_kopya(proje, ad)
        if disarida:
            ayrinti += f"; proje dışında bulunan kopya kullanılmaz: {disarida}"
        rapor.append({"ad": ad, "durum": "yok", "zorunlu": True, "ayrinti": ayrinti, "ipucu": ipucu})
        return
    durum, ipucu = "tamam", ""
    if ad == "three" and not surum.startswith(THREE_HEDEF):
        ipucu = f"Paket r187 ({THREE_HEDEF}.x) ile yazıldı; API farkında node_modules/three kaynağına bak."
    rapor.append({"ad": ad, "durum": durum, "zorunlu": True, "ayrinti": f"{surum} ({yer})", "ipucu": ipucu})


def ffmpeg_bak(rapor):
    """Kayıt (--kayit) playwright'in kendi ffmpeg'ini ister. Yalnız önbelleğe bakar, indirmez."""
    ozel = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    sistem = platform.system()
    if ozel and ozel != "0":
        kok = Path(ozel)
    elif sistem == "Darwin":
        kok = Path.home() / "Library/Caches/ms-playwright"
    elif sistem == "Windows":
        kok = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"
    else:
        kok = Path.home() / ".cache/ms-playwright"
    try:
        var = any(p.name.startswith("ffmpeg") for p in kok.iterdir())
    except OSError:
        var = False
    rapor.append({"ad": "kayit (ffmpeg)", "durum": "tamam" if var else "yok", "zorunlu": False,
                  "ayrinti": str(kok) if var else "playwright ffmpeg'i bulunamadı; kareler yine alınır",
                  "ipucu": "" if var else "Kayıt istersen: npx playwright-core install ffmpeg  (indirme yapar, önce sor)"})


def ozetle(rapor):
    return {
        "ok": all(k["durum"] == "tamam" or not k["zorunlu"] for k in rapor),
        "eksik": [k["ad"] for k in rapor if k["zorunlu"] and k["durum"] != "tamam"],
        "uyari": [k["ad"] for k in rapor if not k["zorunlu"] and k["durum"] != "tamam"],
        "platform": f"{platform.system()} {platform.release()}",
        "python": sys.version.split()[0],
    }


ISARET = {"tamam": "OK  ", "yok": "YOK ", "eski": "ESKI", "hata": "HATA"}


def insana_yaz(rapor, ozet, proje):
    print(f"three.js motoru ön kontrolü · {ozet['platform']} · Python {ozet['python']}")
    print(f"Proje: {proje}")
    print("-" * 68)
    for k in rapor:
        print(f"{ISARET.get(k['durum'], k['durum']):5} {k['ad']:<16} {k['ayrinti']}")
        if k.get("ipucu"):
            print(f"      -> {k['ipucu']}")
    print("-" * 68)
    if ozet["eksik"]:
        print("Eksik zorunlu parça: " + ", ".join(ozet["eksik"]))
        print("Yukarıdaki ipuçlarını uygula ya da kullanıcıya ilet, sonra bu kontrolü yeniden çalıştır.")
    else:
        print("Hazır. Sahneyi bak.mjs ile açıp kareye bakabilirsin.")
    if ozet["uyari"]:
        print("Uyarı (zorunlu değil): " + ", ".join(ozet["uyari"]))


def main(argv=None):
    # Windows borusu yerel kod sayfasıyla açılır (ör. cp1252); Türkçe çıktı orada çöker.
    for akis in (sys.stdout, sys.stderr):
        if hasattr(akis, "reconfigure"):
            akis.reconfigure(encoding="utf-8", errors="replace")
    ayrac = argparse.ArgumentParser(description="three.js motoru ön kontrolü")
    ayrac.add_argument("--proje", default=".", help="proje klasörü (node_modules burada aranır)")
    ayrac.add_argument("--json", action="store_true", help="makine okunur çıktı")
    secim = ayrac.parse_args(argv)
    proje = Path(secim.proje).expanduser().resolve()

    rapor = []
    node_bak(rapor)
    npm_bak(rapor)
    tarayici_bak(rapor)
    paket_bak(rapor, proje, "three")
    paket_bak(rapor, proje, "playwright-core")
    ffmpeg_bak(rapor)
    ozet = ozetle(rapor)
    if secim.json:
        print(json.dumps({"proje": str(proje), "kontroller": rapor, "ozet": ozet}, ensure_ascii=False, indent=2))
    else:
        insana_yaz(rapor, ozet, proje)
    return 0 if ozet["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
