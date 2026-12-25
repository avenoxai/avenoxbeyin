"""Rüya için isteğe bağlı Jev ön elemesi (varsayılan kapalı, yalnız ölçüm).

Kullanıcının her mesajına Jev'e tek bir Noul sorusu sorar: bu mesaj düzeltme, karar, kalıcı
tercih ya da yeni bir olgu mu? Rüya akışını değiştirmez, yalnız sonuç dosyası yazar. Rüya
bitince `--olc` ile ajanın önerilerinin dayandığı mesajların kaçını Jev'in işaretlediği ölçülür.
Yakalama yüksekse ileride ajan yalnız işaretli mesajları okuyabilir ve özet küçülür.

Gönderim iki adımdır ve kullanıcı arada gidecek metni görür. İkisi de ozet.py'nin yazdırdığı
özet yolunu alır ve dosyalarını o koşunun klasörüne yazar; böylece `ozet.py --kapat` onları da
siler ve önizleme özetle tam olarak aynı kapsamı (aynı proje, aynı başlangıç) okur.

1. `--onizle`: ağa çıkmaz, anahtar istemez. Gidecek her isteğin metnini `jev-onizleme.jsonl`
   dosyasına yazar ve yolunu yazdırır. Metin, özet oluşturulurken özette görünen metindir (kasanın
   çekirdek sır filtresinden ve ozet.py'nin ek maskesinden geçmiş): kullanıcı mesajının
   `--mesaj-sinir` ile kesilmiş hali (en çok 1500 karakter) ve önceki asistan cevabının özette
   görünen kısmının son 300 karakteri. `--cevap-sinir 0` ise önceki cevap boş gider; özette
   görünmeyen metin Jev'e gitmez.
   Karar kesilmemiş metne göre verilir: sır filtresine takılan mesaj gitmez, takılan cevap önceki
   cevap olarak boş gider. Kullanıcı bu dosyayı okur, istemediği satırı silebilir. Paketin eski bir
   sürümüyle alınmış anlık görüntü kabul edilmez.
2. `--gonder`: yalnız önizleme dosyasındaki satırları gönderir; sonucu `jev-sonuc.jsonl` dosyasına
   yazar. Dökümü yeniden okumaz. Sır filtresine takılan satır (önizleme elle düzenlenmiş olabilir)
   gönderilmez, sayısı `gizli_atlanan` olarak yazdırılır. Sonuç dosyası varsa durur; ağ hatasından
   sonra yeniden denemek için `--yeniden` verilir.

Anahtar: `TYPESAFE_API_KEY` ortam değişkeni (docs/v3/JEV.md ile aynı kural). Adres:
`TYPESAFE_BASE_URL`, yoksa https://api.typesafe.ai. Gönderim çekirdek Jev istemcisinin kurallarına
uyar: `BEYIN_JEV_DISABLE=1` ya da state klasöründeki `jev.disabled` gönderimi durdurur; adres https
ya da yalnız bu makinedeki http olabilir; yönlendirme izlenmez. Kasanın çekirdek motoru
(`.claude/scripts`) bulunamazsa gönderim yapılmaz.

Kullanım:
  python3 -I jev_onele.py --onizle <özet yolu>
  python3 -I jev_onele.py --gonder <özet yolu> [--yeniden]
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
from pathlib import Path

sys.dont_write_bytecode = True  # paket kasanın içinde durur; __pycache__ yazılmaz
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
    """(anahtar, adres, açıcı). Çekirdek Jev istemcisinin kurallarıyla: acil kapatma, adres, yönlendirme."""
    m = ozet.motor()
    try:
        if not m:
            raise ImportError
        import beyin_v3_jev_client as istemci
        kaynak_adi, adres_kurali, acici = istemci.kill_source, istemci._endpoint, istemci._opener
    except Exception:
        sys.exit("Kasanın çekirdek motoru (.claude/scripts) bulunamadı; sır taraması ve adres kuralı "
                 "olmadan gönderim yapılmaz.")
    if m["kasa"] and not m["durum"]:
        sys.exit("Kasanın state klasörü bulunamadı (.beyin-runtime.json okunamadı ya da state yolu çözülemedi); "
                 "Jev acil kapatması okunamadığı için gönderim yapılmadı. Ayrıntı için: beyin.py doctor")
    def kapali():
        return (kaynak_adi(m["durum"]) if m["durum"]
                else "env" if os.environ.get("BEYIN_JEV_DISABLE") == "1" else None)
    kaynak = kapali()
    if kaynak == "file":
        sys.exit("Jev acil kapatması açık (state klasöründe jev.disabled); gönderim yapılmadı.")
    if kaynak:
        sys.exit("Jev acil kapatması açık (BEYIN_JEV_DISABLE=1); gönderim yapılmadı.")
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        sys.exit("TYPESAFE_API_KEY ortam değişkeni yok; ön eleme atlandı.")
    try:
        adres = adres_kurali(os.environ.get("TYPESAFE_BASE_URL", "https://api.typesafe.ai"))
    except ValueError:
        sys.exit("TYPESAFE_BASE_URL kabul edilmedi: yalnız https ya da bu makinedeki (localhost, 127.0.0.1, [::1]) "
                 "http adresi olabilir; kullanıcı adı, sorgu ve parça içeremez. Gönderim yapılmadı.")
    return key, adres, Acici(acici(adres), kapali)  # açıcı yönlendirmeyi reddeder; anahtar başka adrese gitmez


class Acici:
    """Acil kapatmayı her istekten hemen önce yeniden sorar: sıradaki mesajlar kapatmadan sonra gitmez."""

    def __init__(self, acici, kapali):
        self.acici, self.kapali = acici, kapali

    def open(self, istek, timeout):
        if self.kapali():
            raise PermissionError("Jev acil kapatması açık")
        return self.acici.open(istek, timeout=timeout)


def sor(key, adres, kayit, acici):
    body = {"model": MODEL, "questions": SORU,
            "state": {"previous_assistant_reply": kayit["onceki"], "user_message": kayit["metin"]}}
    req = urllib.request.Request(adres, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with acici.open(req, timeout=30) as r:
            cevap = json.load(r)
        return {**kayit, "noul": cevap["answers"]["kalici"]["noul"],
                "token": cevap.get("usage", {}).get("input_tokens")}
    except Exception as e:  # tek mesajın hatası koşuyu durdurmaz, kayda düşer
        return {**kayit, "noul": None, "hata": type(e).__name__}


def satirlari_oku(yol, sonuc):
    """Bir jsonl dosyasının satırları. Okunamayan dosya ya da satır adıyla söylenir; içeriği yazılmaz."""
    satirlar, sira = [], 0
    try:
        with open(yol, encoding="utf-8") as akis:
            for sira, satir in enumerate(akis, 1):
                if satir.strip():
                    satirlar.append(json.loads(satir))
    except (OSError, UnicodeError) as e:
        sys.exit(f"{yol} {ozet.dosya_nedeni(yol, e)}; {sonuc}. Dosyayı düzelt, sonra yeniden çalıştır.")
    except (ValueError, RecursionError):  # çok uzun tam sayı düz ValueError verir
        sys.exit(f"{yol} geçerli JSON değil (satır {sira}); {sonuc}. O satırı düzelt ya da sil.")
    return satirlar


def eski_suzgec(isaret):
    """Anlık görüntü bu süzgeç sürümünden önce ya da çekirdek süzgeç olmadan alındıysa durur;
    satırlar sonradan güvenle taranamaz."""
    if isaret.get("jev_suzgec") != ozet.JEV_SUZGEC:
        sys.exit("Bu koşunun mesaj anlık görüntüsü eski bir sürümle ya da kasanın çekirdek sır filtresi "
                 "olmadan alınmış; gönderim yapılmadı. Önizleme için motor yerindeyken yeni bir özet oluştur.")


def onizle(a):
    """Gidecek istekleri koşu klasörüne yazar; ağa çıkmaz. Kullanıcı bu dosyayı okuyup onaylar."""
    klasor, isaret = ozet.kosu_klasoru(a.onizle)
    kayitlar = isaret.get("jev_kayitlari")
    if not isinstance(kayitlar, list) or not all(
            isinstance(k, dict) and all(isinstance(k.get(ad), str) for ad in ("oturum", "ts", "metin", "onceki"))
            for k in kayitlar):
        sys.exit("Bu eski koşuda mesaj anlık görüntüsü yok. Önizleme için yeni bir özet oluştur.")
    eski_suzgec(isaret)
    # Anlık görüntü zaten süzülmüştür; satırlar gönderimdeki süzgeçten bir kez daha geçer.
    satirlar = [ozet.jev_satiri(k["oturum"], k["ts"], k["metin"], k["onceki"]) for k in kayitlar]
    gizli_atlanan = isaret.get("jev_gizli_atlanan", 0) + satirlar.count(None)
    kayitlar = [k for k in satirlar if k]
    hedef = klasor / ozet.JEV_ONIZLEME
    try:
        fd = os.open(hedef, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        sys.exit(f"Önizleme zaten var: {hedef}. Onu oku ya da sil, sonra yeniden çalıştır.")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        for k in kayitlar:
            out.write(json.dumps(k, ensure_ascii=False) + "\n")
    print(json.dumps({"onizleme": str(hedef), "istek": len(kayitlar),
                      "karakter": sum(len(k["metin"]) + len(k["onceki"]) for k in kayitlar),
                      "gizli_atlanan": gizli_atlanan, "atlanan_baglanti": isaret.get("atlanan_baglanti", 0),
                      "gonderilen": 0}, ensure_ascii=False))


def gonder(a):
    """Yalnız önizleme dosyasındaki satırları gönderir; dökümü yeniden okumaz."""
    klasor, isaret = ozet.kosu_klasoru(a.gonder)
    eski_suzgec(isaret)
    kayitlar = satirlari_oku(klasor / ozet.JEV_ONIZLEME, "gönderim yapılmadı")
    for k in kayitlar:
        if (not isinstance(k, dict) or set(k) != {"oturum", "ts", "metin", "onceki"}
                or not all(isinstance(v, str) for v in k.values())):
            sys.exit(f"Önizleme satırı beklenen biçimde değil; gönderim yapılmadı: {klasor / ozet.JEV_ONIZLEME}. "
                     "Dosyayı sil ve --onizle ile yeniden oluştur.")
    hedef = klasor / ozet.JEV_SONUC
    if (hedef.exists() or hedef.is_symlink()) and not a.yeniden:
        sys.exit(f"Sonuç zaten var: {hedef}. Yeniden göndermek için --yeniden ver.")
    if hedef.is_symlink():
        sys.exit(f"Sonuç yolu bir bağlantı, yazılmadı: {hedef}")
    key, adres, acici = ayarlar()
    # Önizleme elle düzenlenebilir: sır filtresine takılan satır gönderilmez (çekirdek Jev kuralı).
    gidecek = [k for k in kayitlar if not (ozet.gizli_var(k["metin"]) or ozet.gizli_var(k["onceki"]))]
    with ThreadPoolExecutor(max_workers=6) as ex:
        sonuc = list(ex.map(lambda k: sor(key, adres, k, acici), gidecek))
    fd = os.open(hedef, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        for s in sonuc:
            s.pop("onceki", None)
            out.write(json.dumps(s, ensure_ascii=False) + "\n")
    tamam = [s for s in sonuc if s["noul"] is not None]
    print(json.dumps({"sonuc": str(hedef), "mesaj": len(sonuc), "gizli_atlanan": len(kayitlar) - len(gidecek),
                      "hata": len(sonuc) - len(tamam),
                      "isaretli": sum(s["noul"] >= a.esik for s in tamam), "esik": a.esik,
                      "token": sum(s.get("token") or 0 for s in tamam)}))


def olc(a):
    """Rapordaki dayanakları `(oturum8, YYYY-MM-DD HH:MM)` Jev işaretleriyle karşılaştırır."""
    sonuc = satirlari_oku(a.olc, "ölçüm yapılmadı")
    if not all(isinstance(s, dict) and {"oturum", "metin", "noul"} <= set(s) and isinstance(s.get("ts"), str)
               and isinstance(s["noul"], (int, float, type(None))) for s in sonuc):
        sys.exit(f"{a.olc} beklenen biçimde değil; ölçüm yapılmadı. --gonder ile oluşan sonuç dosyasını ver.")
    try:
        rapor = Path(a.rapor).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as e:
        sys.exit(f"{a.rapor} {ozet.dosya_nedeni(a.rapor, e)}; ölçüm yapılmadı. Dosyayı düzelt, sonra yeniden çalıştır.")
    dayanak = set(re.findall(r"\(([0-9a-f]{8}), (\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})\)", rapor))
    idx = {}
    for s in sonuc:
        idx.setdefault((str(s["oturum"]), s["ts"].replace("T", " ")), []).append(s)
    bulunan, kacan, eslesmeyen = 0, [], 0
    for oturum, ts in sorted(dayanak):
        adaylar = idx.get((oturum, ts.replace("T", " ")))
        if not adaylar:
            eslesmeyen += 1
        elif any((s["noul"] or 0) >= a.esik for s in adaylar):
            bulunan += 1
        else:
            kacan.append(f"{oturum} {ts}: {str(adaylar[0]['metin'])[:80]}")
    toplam = bulunan + len(kacan)
    print(json.dumps({"dayanak": len(dayanak), "eslesen": toplam, "eslesmeyen": eslesmeyen,
                      "yakalanan": bulunan, "yakalama": round(bulunan / toplam, 3) if toplam else None,
                      "esik": a.esik,
                      "isaretli_oran": round(sum((s["noul"] or 0) >= a.esik for s in sonuc) / len(sonuc), 3)
                      if sonuc else None,
                      "kacan": kacan}, ensure_ascii=False, indent=1))


def main():
    ap = argparse.ArgumentParser(description="Rüya için isteğe bağlı Jev ön elemesi")
    ap.add_argument("--onizle", metavar="OZET", help="Bu koşunun gidecek metnini yaz, gönderme")
    ap.add_argument("--gonder", metavar="OZET", help="Yalnız bu koşunun önizlemesindeki satırları gönder")
    ap.add_argument("--yeniden", action="store_true", help="Var olan sonuç dosyasının üzerine yaz")
    ap.add_argument("--olc"); ap.add_argument("--rapor")
    ap.add_argument("--esik", type=float, default=0.3)
    a = ap.parse_args()
    if a.onizle:
        onizle(a)
    elif a.gonder:
        gonder(a)
    elif a.olc and a.rapor:
        olc(a)
    else:
        ap.error("--onizle <özet>, --gonder <özet> ya da --olc ve --rapor gerekli")


if __name__ == "__main__":
    ozet.komut_cikisi()
    main()
