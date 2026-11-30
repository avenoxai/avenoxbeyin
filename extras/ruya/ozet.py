"""Rüya için oturum özeti.

Claude Code dökümlerinden (`~/.claude/projects/<klasör>/*.jsonl`) yalnız kullanıcının yazdığı
mesajları ve asistanın metin cevaplarını zaman damgasıyla çıkarır. Araç çıktısı, hook metni,
sistem hatırlatması, skill metni (isMeta), sıkıştırma özeti ve alt ajan dökümü atlanır.
Model çağırmaz, ağa çıkmaz, vault'a yazmaz; yalnız `--out` dosyasını yazar.

Kullanım:
  python3 -I ozet.py --since 2026-11-01T00:00 --out /tmp/ruya-ozet.md
  python3 -I ozet.py --since ... --out ... --projects-dir ~/.claude/projects --proje-filtre kasam

`--proje-filtre` verilirse yalnız klasör adında bu metin geçen projeler okunur. Claude Code
klasör adını çalışma dizininden türetir (harf ve rakam dışı karakterler `-` olur).
"""
import argparse
import json
import os
import re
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


def mesajlar(since, kok=None, filtre=None):
    """Her oturum için (dosya, [(ts, rol, metin)]) üretir. rol: KULLANICI ya da ASISTAN."""
    kok = Path(kok) if kok else varsayilan_kok()
    for f in sorted(kok.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime):
        if filtre and filtre not in f.parent.name:
            continue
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


def main():
    ap = argparse.ArgumentParser(description="Rüya için modelsiz oturum özeti")
    ap.add_argument("--since", required=True, help="ISO zaman, ör. 2026-11-01T00:00+01:00")
    ap.add_argument("--out", required=True)
    ap.add_argument("--projects-dir", help="Varsayılan: $CLAUDE_CONFIG_DIR/projects ya da ~/.claude/projects")
    ap.add_argument("--proje-filtre", help="Yalnız klasör adında bu metin geçen projeler")
    ap.add_argument("--cevap-sinir", type=int, default=200, help="Asistan cevabından alınan karakter, 0 = hiç")
    ap.add_argument("--mesaj-sinir", type=int, default=600, help="Kullanıcı mesajından alınan karakter")
    a = ap.parse_args()
    since = datetime.fromisoformat(a.since).astimezone(timezone.utc)
    satirlar, oturum_say = [], 0
    for f, parca in mesajlar(since, a.projects_dir, a.proje_filtre):
        out = []
        for ts, rol, t in parca:
            if rol == "KULLANICI":
                kesik = " [...]" if len(t) > a.mesaj_sinir else ""
                out.append(f"[{ts[:16]}] KULLANICI: {t[:a.mesaj_sinir]}{kesik}")
            elif a.cevap_sinir > 0:
                out.append(f"[{ts[:16]}] ASISTAN: {t[:a.cevap_sinir]}")
        oturum_say += 1
        satirlar.append(f"\n## Oturum {f.stem[:8]} ({f.parent.name})\n" + "\n".join(out))
    baslik = f"# Oturum özeti, {a.since} sonrası, {oturum_say} oturum\n"
    Path(a.out).write_text(baslik + "\n".join(satirlar), encoding="utf-8")
    print(json.dumps({"oturum": oturum_say, "karakter": sum(map(len, satirlar))}))


if __name__ == "__main__":
    main()
