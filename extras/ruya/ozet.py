"""Rüya için oturum özeti.

Claude Code dökümlerinden (`~/.claude/projects/<klasör>/*.jsonl`) yalnız kullanıcının yazdığı
mesajları ve asistanın metin cevaplarını zaman damgasıyla çıkarır. Araç çıktısı, hook metni,
sistem hatırlatması, skill metni (isMeta), sıkıştırma özeti ve alt ajan dökümü atlanır.
Model çağırmaz, ağa çıkmaz.

Kapsam: yalnız kullanıcının açıkça seçtiği tek proje klasörü. Klasör bağlantı (symlink) olamaz;
yalnız klasörün kendi düz `.jsonl` dosyaları okunur, bağlantı ve Windows reparse noktaları
atlanır ve sayılır. Claude Code klasör adı `-` ile başladığı için `--proje=<ad>` biçimiyle verilir.

İz: her proje için rüyaya dahil olan en son oturum ve ondan alınan son mesajın zamanı
`<Ruya klasörü>/durum.json` içinde tutulur. Sonraki koşu yalnız bu zamandan sonraki mesajları
alır. İz yalnız `--kapat` ile ilerler; yarım kalan koşu izi değiştirmez.

Dosyalar:
- Geçici özet: yeni bir `ruya-xxxx` klasöründe, yalnız sahibine açık. Klasörü bu koşuya ait
  gösteren `.ruya-kosu` işaret dosyası yanındadır. `--kapat` ve `--temizle` yalnız bu koşunun
  bilinen dosyalarını siler; başka dosya varsa klasörü bırakır ve hata verir.
- İnceleme notu: `<Ruya klasörü>/<YYYY-AA-GG>-<proje>.md`, yalnız yoksa oluşturulur; aynı gün
  ikinci koşu `-2`, `-3` ekiyle yeni not alır, önceki not korunur. Yeni oturum yoksa not açılmaz.
  Vazgeçilen koşunun notu, ajan içine yazmadıysa silinir.

Kullanım:
  python3 -I ozet.py --listele
  python3 -I ozet.py --proje=<ad> --ruya <Ruya klasörü> [--since 2026-11-01T00:00+01:00]
  python3 -I ozet.py --kapat <yazdırılan özet yolu>     # izi ilerletir, geçici dosyaları siler
  python3 -I ozet.py --temizle <yazdırılan özet yolu>   # vazgeçme: izi ilerletmez, boş notu da siler
"""
import argparse
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Sık görülen anahtar biçimleri ve uzun sayı dizileri özet dosyasına girmez.
GIZLI = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                   r"|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|\b\d{6,}\b)")
ETIKET = re.compile(r"<(ide_[a-z_]+|command-[a-z-]+|local-command-[a-z]+)>.*?</\1>", re.S)
HOOK_ONEK = ("stop hook", "pretooluse", "posttooluse", "userpromptsubmit", "sessionstart", "notification hook")

OZET, ISARET = "ruya-ozet.md", ".ruya-kosu"
JEV_ONIZLEME, JEV_SONUC = "jev-onizleme.jsonl", "jev-sonuc.jsonl"
KOSU_DOSYALARI = (OZET, JEV_ONIZLEME, JEV_SONUC, ISARET)  # ISARET en son silinir
DURUM = "durum.json"
ILK_KAPSAM = timedelta(days=7)


class Hata(SystemExit):
    """Kullanıcıya gösterilen hata; çıkış kodu 1 olur."""

    def __init__(self, mesaj):
        super().__init__(mesaj)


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


def _duz_dosya(yol):
    """Bağlantı ya da reparse noktası değil, düz dosya mı (lstat; bağlantı izlenmez)."""
    try:
        bilgi = yol.lstat()
    except OSError:
        return False
    return stat.S_ISREG(bilgi.st_mode) and not getattr(bilgi, "st_reparse_tag", 0)


def proje_klasoru(proje, kok=None):
    """Seçilen tek proje klasörü. Ad tam eşleşmeli; yol parçası, joker ve bağlantı kabul edilmez."""
    kok = Path(kok) if kok else varsayilan_kok()
    if not proje or proje != Path(proje).name or proje in (".", "..") or any(c in proje for c in "*?["):
        raise Hata(f"Geçersiz proje adı: {proje!r}. `--listele` çıktısındaki adı aynen ver.")
    klasor = kok / proje
    try:
        bilgi = klasor.lstat()
    except OSError:
        raise Hata(f"Proje klasörü yok: {klasor}. `--listele` ile adları gör.")
    if stat.S_ISLNK(bilgi.st_mode) or getattr(bilgi, "st_reparse_tag", 0):
        raise Hata(f"Proje klasörü bir bağlantı, okunmadı: {klasor}")
    if not stat.S_ISDIR(bilgi.st_mode):
        raise Hata(f"Proje klasörü yok: {klasor}. `--listele` ile adları gör.")
    return klasor


def dokumler(klasor):
    """(okunacak düz dökümler, atlanan bağlantı sayısı). Alt klasörler (alt ajanlar) okunmaz."""
    dosyalar, atlanan = [], 0
    for yol in sorted(klasor.iterdir()):
        if yol.suffix != ".jsonl":
            continue
        if _duz_dosya(yol):
            dosyalar.append(yol)
        elif yol.is_symlink() or yol.exists():
            atlanan += 1
    return dosyalar, atlanan


def listele(kok=None):
    """Proje klasörleri, oturum sayısı ve son değişiklik; kullanıcı seçsin diye. Döküm okunmaz."""
    kok = Path(kok) if kok else varsayilan_kok()
    satir = []
    for d in sorted(p for p in kok.iterdir() if p.is_dir() and not p.is_symlink()) if kok.is_dir() else []:
        oturumlar = dokumler(d)[0]
        if oturumlar:
            son = max(f.stat().st_mtime for f in oturumlar)
            satir.append({"proje": d.name, "oturum": len(oturumlar),
                          "son": datetime.fromtimestamp(son, timezone.utc).isoformat(timespec="minutes")})
    return satir


def _zaman(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def mesajlar(since, proje, kok=None, sayac=None):
    """Seçilen projede, `since` sonrasındaki her oturum için (dosya, [(ts, rol, metin)]) üretir.

    rol: KULLANICI ya da ASISTAN. `sayac` verilirse atlanan bağlantı sayısı `atlanan` anahtarına yazılır.
    """
    dosyalar, atlanan = dokumler(proje_klasoru(proje, kok))
    if sayac is not None:
        sayac["atlanan"] = atlanan
    for f in sorted(dosyalar, key=lambda p: p.stat().st_mtime):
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
                        or _zaman(ts) <= since):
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


# --- İz (durum.json) ---

def durum_oku(ruya):
    yol = Path(ruya) / DURUM
    if not yol.exists():
        return {"schema": 1, "projeler": {}}
    if not _duz_dosya(yol):
        raise Hata(f"{yol} düz bir dosya değil; dokunulmadı.")
    try:
        deger = json.loads(yol.read_text(encoding="utf-8"))
    except ValueError:
        deger = None
    if (not isinstance(deger, dict) or deger.get("schema") != 1
            or not isinstance(deger.get("projeler"), dict)):
        raise Hata(f"{yol} okunamadı ya da biçimi bozuk; dokunulmadı, elle gözden geçir.")
    return deger


def durum_yaz(ruya, deger):
    yol = Path(ruya) / DURUM
    gecici = yol.with_name(DURUM + ".yeni")
    gecici.write_text(json.dumps(deger, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(gecici, yol)


def baslangic(ruya, proje, since_metni):
    """Açık `--since` varsa o; yoksa projenin izi; o da yoksa son 7 gün."""
    if since_metni:
        return datetime.fromisoformat(since_metni).astimezone(timezone.utc), "since"
    iz = durum_oku(ruya)["projeler"].get(proje)
    if iz:
        return _zaman(iz["zaman"]), "iz"
    return datetime.now(timezone.utc) - ILK_KAPSAM, "ilk"


# --- İnceleme notu ---

def yer_tutucu(gun, proje):
    return f"# Rüya {gun}, {proje}\n\n(Ajan bu notu dolduracak.)\n"


def not_ac(ruya, proje, bugun=None):
    """Yeni inceleme notunu yalnız yoksa oluşturur; aynı gün ikinci koşu ekli ad alır."""
    ruya = Path(ruya)
    ruya.mkdir(parents=True, exist_ok=True)
    gun = (bugun or datetime.now().astimezone().date()).isoformat()
    kisa = re.sub(r"[^A-Za-z0-9_-]", "-", proje).strip("-")[-60:] or "proje"
    for sira in range(1, 100):
        yol = ruya / (f"{gun}-{kisa}.md" if sira == 1 else f"{gun}-{kisa}-{sira}.md")
        try:
            fd = os.open(yol, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as yaz:
            yaz.write(yer_tutucu(gun, proje))
        return yol
    raise Hata(f"{ruya} içinde {gun} için 99 not var; yeni not açılmadı.")


# --- Koşu klasörü ---

def kosu_klasoru(ozet_yolu):
    """Özet yolundan koşu klasörünü ve işaretini doğrular. Konuma değil, işaret dosyasına bakar."""
    dosya = Path(ozet_yolu)
    klasor = dosya.parent
    isaret_yolu = klasor / ISARET
    if dosya.name != OZET or not klasor.name.startswith("ruya-") or not _duz_dosya(isaret_yolu):
        raise Hata(f"Bu yol bir rüya koşusunun özeti değil, dokunulmadı: {dosya}")
    if hasattr(os, "getuid") and isaret_yolu.lstat().st_uid != os.getuid():
        raise Hata(f"Koşu klasörü başka bir kullanıcıya ait, dokunulmadı: {klasor}")
    try:
        isaret = json.loads(isaret_yolu.read_text(encoding="utf-8"))
    except ValueError:
        raise Hata(f"İşaret dosyası okunamadı, dokunulmadı: {isaret_yolu}")
    return klasor, isaret


def bos_notu_sil(isaret):
    """Vazgeçilen koşunun notu hâlâ ilk yer tutucuysa siler; ajan yazdıysa korur. Sonucu döndürür."""
    if not isaret.get("not") or not isaret.get("ruya"):
        return None
    yol = Path(isaret["ruya"]) / isaret["not"]
    if not _duz_dosya(yol):
        return None
    if yol.read_text(encoding="utf-8") != isaret.get("yer_tutucu"):
        return {"not": str(yol), "durum": "korundu, içinde yazı var"}
    yol.unlink()
    return {"not": str(yol), "durum": "silindi, boştu"}


def temizle(ozet_yolu, vazgec=False):
    """Yalnız bu koşunun bilinen dosyalarını siler. Başka dosya varsa klasörü bırakır, hata verir.

    `vazgec` ile (komut satırında `--temizle`) bu koşunun dokunulmamış boş notu da silinir.
    """
    klasor, isaret = kosu_klasoru(ozet_yolu)
    not_sonucu = bos_notu_sil(isaret) if vazgec else None
    silinen, hatalar = [], []
    for ad in KOSU_DOSYALARI:
        yol = klasor / ad
        if not (yol.is_symlink() or yol.exists()):
            continue
        if not _duz_dosya(yol):
            hatalar.append(f"{ad}: düz dosya değil, silinmedi")
            continue
        try:
            yol.unlink()
            silinen.append(ad)
        except OSError as e:
            hatalar.append(f"{ad}: {e.strerror or e}")
    kalan = sorted(p.name for p in klasor.iterdir()) if klasor.exists() else []
    if not kalan and not hatalar:
        try:
            klasor.rmdir()
        except OSError as e:
            hatalar.append(f"{klasor.name}: {e.strerror or e}")
    sonuc = {"klasor": str(klasor), "silinen": silinen, "kalan": kalan, "hatalar": hatalar,
             "klasor_silindi": not klasor.exists()}
    if not_sonucu:
        sonuc["inceleme_notu"] = not_sonucu
    if kalan or hatalar:
        sonuc["uyari"] = "Klasörde bu koşuya ait olmayan dosya ya da silme hatası var; klasör bırakıldı."
    return sonuc


def kapat(ozet_yolu):
    """Önce projenin izini bu koşunun en son oturumuna ilerletir, sonra temizler."""
    _, isaret = kosu_klasoru(ozet_yolu)
    aday, ruya, proje = isaret.get("aday"), isaret.get("ruya"), isaret.get("proje")
    iz = None
    if aday and ruya and proje:
        durum = durum_oku(ruya)
        onceki = durum["projeler"].get(proje)
        if not onceki or _zaman(aday["zaman"]) > _zaman(onceki["zaman"]):
            durum["projeler"][proje] = {**aday, "not": isaret.get("not"),
                                        "kapanis": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            durum_yaz(ruya, durum)
        iz = durum["projeler"][proje]
    return {"iz": iz, **temizle(ozet_yolu)}


def ozet_yaz(a):
    ruya = Path(a.ruya).resolve()
    since, kaynak = baslangic(ruya, a.proje, a.since)
    kok = Path(a.projects_dir) if a.projects_dir else varsayilan_kok()
    sayac, satirlar, oturum_say, aday = {}, [], 0, None
    for f, parca in mesajlar(since, a.proje, kok, sayac):
        out = []
        for ts, rol, t in parca:
            if aday is None or _zaman(ts) > _zaman(aday["zaman"]):
                aday = {"oturum": f.stem, "zaman": ts}
            if rol == "KULLANICI":
                kesik = " [...]" if len(t) > a.mesaj_sinir else ""
                out.append(f"[{ts[:16]}] KULLANICI: {t[:a.mesaj_sinir]}{kesik}")
            elif a.cevap_sinir > 0:
                out.append(f"[{ts[:16]}] ASISTAN: {t[:a.cevap_sinir]}")
        oturum_say += 1
        satirlar.append(f"\n## Oturum {f.stem[:8]}\n" + "\n".join(out))
    not_yolu = not_ac(ruya, a.proje) if oturum_say else None  # yeni oturum yoksa not açılmaz
    klasor = Path(tempfile.mkdtemp(prefix="ruya-"))  # 0700, yalnız sahibi
    hedef = klasor / OZET
    isaret = {"proje": a.proje, "kok": str(kok.resolve()), "since": since.isoformat(), "ruya": str(ruya),
              "not": not_yolu.name if not_yolu else None,
              "yer_tutucu": not_yolu.read_text(encoding="utf-8") if not_yolu else None, "aday": aday}
    fd = os.open(klasor / ISARET, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as yaz:
        json.dump(isaret, yaz, ensure_ascii=False)
    baslik = (f"# Oturum özeti, proje {a.proje}, {since.isoformat(timespec='minutes')} sonrası ({kaynak}), "
              f"{oturum_say} oturum\nGeçici dosya. Koşu bitince silinir: python3 -I ozet.py --kapat {hedef}\n")
    fd = os.open(hedef, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as yaz:
        yaz.write(baslik + "\n".join(satirlar))
    return {"proje": a.proje, "since": since.isoformat(timespec="minutes"), "kaynak": kaynak,
            "oturum": oturum_say, "karakter": sum(map(len, satirlar)), "atlanan_baglanti": sayac.get("atlanan", 0),
            "yol": str(hedef), "not": str(not_yolu) if not_yolu else None,
            "kapatmak_icin": f"python3 -I ozet.py --kapat {hedef}",
            "vazgecmek_icin": f"python3 -I ozet.py --temizle {hedef}"}


def main():
    ap = argparse.ArgumentParser(description="Rüya için modelsiz oturum özeti (tek proje)")
    is_ = ap.add_mutually_exclusive_group(required=True)
    is_.add_argument("--proje", help="Okunacak tek proje klasörünün adı; `--proje=<ad>` biçimiyle")
    is_.add_argument("--listele", action="store_true", help="Proje klasörlerini göster, hiçbirini okuma")
    is_.add_argument("--kapat", metavar="YOL", help="İzi ilerlet, sonra bu koşunun geçici dosyalarını sil")
    is_.add_argument("--temizle", metavar="YOL", help="İzi ilerletmeden bu koşunun geçici dosyalarını sil")
    ap.add_argument("--ruya", help="Kasadaki Ruya klasörü (--proje ile zorunlu): not ve durum.json burada")
    ap.add_argument("--since", help="ISO zaman; verilmezse projenin izi, o da yoksa son 7 gün")
    ap.add_argument("--projects-dir", help="Varsayılan: $CLAUDE_CONFIG_DIR/projects ya da ~/.claude/projects")
    ap.add_argument("--cevap-sinir", type=int, default=200, help="Asistan cevabından alınan karakter, 0 = hiç")
    ap.add_argument("--mesaj-sinir", type=int, default=600, help="Kullanıcı mesajından alınan karakter")
    a = ap.parse_args()
    if a.listele:
        sonuc = listele(a.projects_dir)
    elif a.kapat:
        sonuc = kapat(a.kapat)
    elif a.temizle:
        sonuc = temizle(a.temizle, vazgec=True)
    else:
        if not a.ruya:
            ap.error("--proje ile --ruya zorunlu")
        sonuc = ozet_yaz(a)
    print(json.dumps(sonuc, ensure_ascii=False, indent=1))
    if isinstance(sonuc, dict) and sonuc.get("uyari"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
