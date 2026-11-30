"""Rüya için isteğe bağlı Jev ön elemesi (varsayılan kapalı, yalnız ölçüm).

Kullanıcının her mesajına Jev'e tek bir Noul sorusu sorar: bu mesaj düzeltme, karar, kalıcı
tercih ya da yeni bir olgu mu? Rüya akışını değiştirmez, yalnız sonuç dosyası yazar. Rüya
bitince `--olc` ile ajanın önerilerinin dayandığı mesajların kaçını Jev'in işaretlediği ölçülür.
Yakalama yüksekse ileride ajan yalnız işaretli mesajları okuyabilir ve özet küçülür.

Gönderim iki adımdır ve kullanıcı arada gidecek metni görür:

1. `--onizle`: ağa çıkmaz, anahtar istemez. Gidecek her isteğin metnini (kullanıcı mesajı en çok
   1500 karakter, ozet.py'nin gizli değer maskesinden geçmiş; önceki asistan cevabının son 300
   karakteri) bir JSONL dosyasına yazar ve yolunu yazdırır. Kullanıcı bu dosyayı okur, istemediği
   satırı silebilir.
2. `--gonder`: yalnız önizleme dosyasındaki satırları, olduğu gibi gönderir. Dökümü yeniden okumaz.

Anahtar: `TYPESAFE_API_KEY` ortam değişkeni (docs/v3/JEV.md ile aynı kural). Adres:
`TYPESAFE_BASE_URL`, yoksa https://api.typesafe.ai.

Kullanım:
  python3 -I jev_onele.py --onizle <onizleme.jsonl> --proje=<klasör adı> --since <iso>
  python3 -I jev_onele.py --gonder <onizleme.jsonl> --out <sonuc.jsonl>
  python3 -I jev_onele.py --olc <sonuc.jsonl> --rapor <Ruya/tarih.md> [--esik 0.3]
"""
import argparse
import importlib.util
import json
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

BURADA = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("ruya_ozet", BURADA / "ozet.py")
ozet = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ozet)

MODEL = os.environ.get("RUYA_JEV_MODEL", "jev-1.14.0")
SORU = {
    "kalici": {
        "type": "noul",
        "instructions": ("Does `user_message` contain something worth remembering beyond this conversation: "
                         "a correction of the assistant, a decision, a lasting preference or rule, or a new fact "
                         "about the user, their projects, people or devices?"),
        "criteria": {
            "true": ("The message corrects the assistant, states or changes a decision, gives a preference or "
                     "rule for future work, or reports a new durable fact (a status change, a date, a result)."),
            "false": ("The message only asks a question, gives a one-off instruction for the current task, "
                      "approves a step (like 'yes', 'go on'), chats, or pastes material without a stance."),
        },
    }
}


def ayarlar():
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        sys.exit("TYPESAFE_API_KEY ortam değişkeni yok; ön eleme atlandı.")
    taban = os.environ.get("TYPESAFE_BASE_URL", "https://api.typesafe.ai").rstrip("/")
    return key, taban + "/v1/systemone"


def sor(key, adres, kayit):
    body = {"model": MODEL, "questions": SORU,
            "state": {"previous_assistant_reply": kayit["onceki"], "user_message": kayit["metin"]}}
    req = urllib.request.Request(adres, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            cevap = json.load(r)
        return {**kayit, "noul": cevap["answers"]["kalici"]["noul"],
                "token": cevap.get("usage", {}).get("input_tokens")}
    except Exception as e:  # tek mesajın hatası koşuyu durdurmaz, kayda düşer
        return {**kayit, "noul": None, "hata": type(e).__name__}


def onizle(a):
    """Gidecek istekleri yazar; ağa çıkmaz. Kullanıcı bu dosyayı okuyup onaylar."""
    since = datetime.fromisoformat(a.since).astimezone(timezone.utc)
    kayitlar = []
    for f, parca in ozet.mesajlar(since, a.proje, a.projects_dir):
        onceki = ""
        for ts, rol, t in parca:
            if rol == "ASISTAN":
                onceki = t[-300:]
                continue
            kayitlar.append({"oturum": f.stem[:8], "ts": ts[:16], "metin": t[:1500], "onceki": onceki})
    fd = os.open(a.onizle, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        for k in kayitlar:
            out.write(json.dumps(k, ensure_ascii=False) + "\n")
    print(json.dumps({"onizleme": str(Path(a.onizle).resolve()), "istek": len(kayitlar),
                      "karakter": sum(len(k["metin"]) + len(k["onceki"]) for k in kayitlar),
                      "gonderilen": 0}, ensure_ascii=False))


def gonder(a):
    """Yalnız önizleme dosyasındaki satırları gönderir; dökümü yeniden okumaz."""
    with open(a.gonder, encoding="utf-8") as akis:
        kayitlar = [json.loads(l) for l in akis if l.strip()]
    for k in kayitlar:
        if set(k) != {"oturum", "ts", "metin", "onceki"}:
            sys.exit("Önizleme satırı beklenen biçimde değil; gönderim yapılmadı.")
    key, adres = ayarlar()
    with ThreadPoolExecutor(max_workers=6) as ex:
        sonuc = list(ex.map(lambda k: sor(key, adres, k), kayitlar))
    with open(a.out, "w", encoding="utf-8") as out:
        for s in sonuc:
            s.pop("onceki", None)
            out.write(json.dumps(s, ensure_ascii=False) + "\n")
    tamam = [s for s in sonuc if s["noul"] is not None]
    print(json.dumps({"mesaj": len(sonuc), "hata": len(sonuc) - len(tamam),
                      "isaretli": sum(s["noul"] >= a.esik for s in tamam), "esik": a.esik,
                      "token": sum(s.get("token") or 0 for s in tamam)}))


def olc(a):
    """Rapordaki dayanakları `(oturum8, YYYY-MM-DD HH:MM)` Jev işaretleriyle karşılaştırır."""
    with open(a.olc, encoding="utf-8") as akis:
        sonuc = [json.loads(l) for l in akis if l.strip()]
    rapor = Path(a.rapor).read_text(encoding="utf-8")
    dayanak = set(re.findall(r"\(([0-9a-f]{8}), (\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})\)", rapor))
    idx = {}
    for s in sonuc:
        idx.setdefault((s["oturum"], s["ts"].replace("T", " ")), []).append(s)
    bulunan, kacan, eslesmeyen = 0, [], 0
    for oturum, ts in sorted(dayanak):
        adaylar = idx.get((oturum, ts.replace("T", " ")))
        if not adaylar:
            eslesmeyen += 1
        elif any((s["noul"] or 0) >= a.esik for s in adaylar):
            bulunan += 1
        else:
            kacan.append(f"{oturum} {ts}: {adaylar[0]['metin'][:80]}")
    toplam = bulunan + len(kacan)
    print(json.dumps({"dayanak": len(dayanak), "eslesen": toplam, "eslesmeyen": eslesmeyen,
                      "yakalanan": bulunan, "yakalama": round(bulunan / toplam, 3) if toplam else None,
                      "esik": a.esik,
                      "isaretli_oran": round(sum((s["noul"] or 0) >= a.esik for s in sonuc) / len(sonuc), 3)
                      if sonuc else None,
                      "kacan": kacan}, ensure_ascii=False, indent=1))


def main():
    ap = argparse.ArgumentParser(description="Rüya için isteğe bağlı Jev ön elemesi")
    ap.add_argument("--onizle", metavar="JSONL", help="Gidecek metni bu dosyaya yaz, gönderme")
    ap.add_argument("--proje"); ap.add_argument("--since"); ap.add_argument("--projects-dir")
    ap.add_argument("--gonder", metavar="JSONL", help="Yalnız bu önizleme dosyasındaki satırları gönder")
    ap.add_argument("--out")
    ap.add_argument("--olc"); ap.add_argument("--rapor")
    ap.add_argument("--esik", type=float, default=0.3)
    a = ap.parse_args()
    if a.onizle and a.proje and a.since:
        onizle(a)
    elif a.gonder and a.out:
        gonder(a)
    elif a.olc and a.rapor:
        olc(a)
    else:
        ap.error("--onizle, --proje ve --since; ya da --gonder ve --out; ya da --olc ve --rapor gerekli")


if __name__ == "__main__":
    main()
