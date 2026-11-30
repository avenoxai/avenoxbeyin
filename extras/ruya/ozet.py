"""Rüya için oturum özeti.

Claude Code dökümlerinden (`~/.claude/projects/<klasör>/*.jsonl`) yalnız kullanıcının yazdığı
mesajları ve asistanın metin cevaplarını zaman damgasıyla çıkarır. Araç çıktısı, hook metni,
sistem hatırlatması, skill metni (isMeta), sıkıştırma özeti ve alt ajan dökümü atlanır.
Model çağırmaz, ağa çıkmaz, vault'a yazmaz.

Yalnız kullanıcının açıkça seçtiği tek bir proje klasörü okunur; varsayılan tarama yoktur.
Claude Code klasör adını çalışma dizininden türetir (harf ve rakam dışı karakterler `-` olur). Ad
`-` ile başladığı için `--proje=<ad>` biçimiyle verilir.

Özet, `ruya-` önekli yeni bir geçici klasöre yazılır; dosya yalnız sahibine okunur (0600).
Komut dosyanın tam yolunu yazdırır. Rüya bitince `--temizle` ile silinir.

Kullanım:
  python3 -I ozet.py --listele
  python3 -I ozet.py --proje=<klasör adı> --since 2026-11-01T00:00+01:00
  python3 -I ozet.py --temizle <yazdırılan yol>
"""
import argparse
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# Sık görülen anahtar biçimleri ve uzun sayı dizileri özet dosyasına girmez.
GIZLI = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                   r"|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|\b\d{6,}\b)")
ETIKET = re.compile(r"<(ide_[a-z_]+|command-[a-z-]+|local-command-[a-z]+)>.*?</\1>", re.S)
HOOK_ONEK = ("stop hook", "pretooluse", "posttooluse", "userpromptsubmit", "sessionstart", "notification hook")


def varsayilan_kok():
    taban = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(taban) / "projects" if taban else Path.home() / ".claude" / "projects"


def metin(icerik):
    if isinstance(icerik, str):
        return icerik
    if isinstance(icerik, list):
        return "\n".join(b.get("text", "") for b in icerik if isinstance(b, dict) and b.get("type") == "text")
    return ""


def temiz(t):
    t = re.sub(r"<system-reminder>.*?</system-reminder>", "", t, flags=re.S)
    t = ETIKET.sub("", t)
    return GIZLI.sub("[gizlendi]", t).strip()


def proje_klasoru(proje, kok=None):
    """Seçilen tek proje klasörü. Ad tam eşleşmeli; yol parçası ya da joker kabul edilmez."""
    kok = Path(kok) if kok else varsayilan_kok()
    if not proje or proje != Path(proje).name or proje in (".", "..") or any(c in proje for c in "*?["):
        raise SystemExit(f"Geçersiz proje adı: {proje!r}. `--listele` çıktısındaki adı aynen ver.")
    klasor = kok / proje
    if not klasor.is_dir():
        raise SystemExit(f"Proje klasörü yok: {klasor}. `--listele` ile adları gör.")
    return klasor


def listele(kok=None):
    """Proje klasörleri, oturum sayısı ve son değişiklik; kullanıcı seçsin diye."""
    kok = Path(kok) if kok else varsayilan_kok()
    satir = []
    for d in sorted(p for p in kok.iterdir() if p.is_dir()) if kok.is_dir() else []:
        oturumlar = list(d.glob("*.jsonl"))
        if oturumlar:
            son = max(f.stat().st_mtime for f in oturumlar)
            satir.append({"proje": d.name, "oturum": len(oturumlar),
                          "son": datetime.fromtimestamp(son, timezone.utc).isoformat(timespec="minutes")})
    return satir


def mesajlar(since, proje, kok=None):
    """Seçilen projede her oturum için (dosya, [(ts, rol, metin)]) üretir. rol: KULLANICI ya da ASISTAN."""
    klasor = proje_klasoru(proje, kok)
    for f in sorted(klasor.glob("*.jsonl"), key=lambda p: p.stat().st_mtime):
        if datetime.fromtimestamp(f.stat().st_mtime, timezone.utc) < since:
            continue
        parca = []
        with f.open(encoding="utf-8", errors="replace") as akis:
            for line in akis:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                ts = d.get("timestamp")
                if (not ts or d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary")
                        or datetime.fromisoformat(ts.replace("Z", "+00:00")) < since):
                    continue
                t = temiz(metin((d.get("message") or {}).get("content")))
                if not t or t.startswith("<") or t.lower().startswith(HOOK_ONEK):
                    continue
                if d.get("type") == "user":
                    parca.append((ts, "KULLANICI", t))
                elif d.get("type") == "assistant":
                    parca.append((ts, "ASISTAN", t))
        if any(r == "KULLANICI" for _, r, _ in parca):
            yield f, parca


def temizle(yol):
    """Yalnız bu betiğin yazdığı özeti ve onun `ruya-` geçici klasörünü siler."""
    dosya = Path(yol).resolve()
    klasor = dosya.parent
    if (dosya.name != "ruya-ozet.md" or not klasor.name.startswith("ruya-")
            or klasor.parent != Path(tempfile.gettempdir()).resolve()):
        raise SystemExit(f"Bu yol rüya özeti değil, silinmedi: {dosya}")
    shutil.rmtree(klasor, ignore_errors=True)
    return {"silindi": str(dosya), "var": dosya.exists()}


def main():
    ap = argparse.ArgumentParser(description="Rüya için modelsiz oturum özeti (tek proje)")
    is_ = ap.add_mutually_exclusive_group(required=True)
    is_.add_argument("--proje", help="Okunacak tek proje klasörünün adı (`--listele` çıktısından)")
    is_.add_argument("--listele", action="store_true", help="Proje klasörlerini göster, hiçbirini okuma")
    is_.add_argument("--temizle", metavar="YOL", help="Daha önce yazılan özeti ve geçici klasörünü sil")
    ap.add_argument("--since", help="ISO zaman, ör. 2026-11-01T00:00+01:00 (--proje ile zorunlu)")
    ap.add_argument("--projects-dir", help="Varsayılan: $CLAUDE_CONFIG_DIR/projects ya da ~/.claude/projects")
    ap.add_argument("--cevap-sinir", type=int, default=200, help="Asistan cevabından alınan karakter, 0 = hiç")
    ap.add_argument("--mesaj-sinir", type=int, default=600, help="Kullanıcı mesajından alınan karakter")
    a = ap.parse_args()
    if a.listele:
        print(json.dumps(listele(a.projects_dir), ensure_ascii=False, indent=1))
        return
    if a.temizle:
        print(json.dumps(temizle(a.temizle), ensure_ascii=False))
        return
    if not a.since:
        ap.error("--proje ile --since zorunlu")
    since = datetime.fromisoformat(a.since).astimezone(timezone.utc)
    satirlar, oturum_say = [], 0
    for f, parca in mesajlar(since, a.proje, a.projects_dir):
        out = []
        for ts, rol, t in parca:
            if rol == "KULLANICI":
                kesik = " [...]" if len(t) > a.mesaj_sinir else ""
                out.append(f"[{ts[:16]}] KULLANICI: {t[:a.mesaj_sinir]}{kesik}")
            elif a.cevap_sinir > 0:
                out.append(f"[{ts[:16]}] ASISTAN: {t[:a.cevap_sinir]}")
        oturum_say += 1
        satirlar.append(f"\n## Oturum {f.stem[:8]}\n" + "\n".join(out))
    klasor = Path(tempfile.mkdtemp(prefix="ruya-"))  # 0700, yalnız sahibi
    hedef = klasor / "ruya-ozet.md"
    baslik = (f"# Oturum özeti, proje {a.proje}, {a.since} sonrası, {oturum_say} oturum\n"
              f"Geçici dosya. Rüya bitince silinir: python3 -I ozet.py --temizle {hedef}\n")
    fd = os.open(hedef, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as yaz:
        yaz.write(baslik + "\n".join(satirlar))
    print(json.dumps({"proje": a.proje, "oturum": oturum_say, "karakter": sum(map(len, satirlar)),
                      "yol": str(hedef), "silmek_icin": f"python3 -I ozet.py --temizle {hedef}"},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
