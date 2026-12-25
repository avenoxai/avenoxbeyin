"""Rüya için oturum özeti.

Claude Code dökümlerinden (`~/.claude/projects/<klasör>/*.jsonl`) yalnız kullanıcının yazdığı
mesajları ve asistanın metin cevaplarını zaman damgasıyla çıkarır. Araç çıktısı, hook metni,
sistem hatırlatması, skill metni (isMeta), sıkıştırma özeti ve alt ajan dökümü atlanır.
Model çağırmaz, ağa çıkmaz.

Kapsam: yalnız kullanıcının açıkça seçtiği tek proje klasörü. Klasör bağlantı (symlink) olamaz;
yalnız klasörün kendi düz `.jsonl` dosyaları okunur, bağlantı ve Windows reparse noktaları
atlanır ve sayılır. Claude Code klasör adı `-` ile başladığı için `--proje=<ad>` biçimiyle verilir.

İz: her proje için rüyaya dahil olan en son oturum ve ondan alınan son mesajın zamanı
`<Ruya klasörü>/durum/<proje>-<özet>.json` içinde tutulur; her projenin kendi dosyası vardır, ortak
durum dosyası yoktur. Dosya adındaki özet tam proje adından gelir, sonu aynı iki ad çakışmaz.
Sonraki koşu yalnız bu zamandan sonraki mesajları alır. İz yalnız `--kapat` ile ilerler; yarım
kalan koşu izi değiştirmez. Yazım bu çağrıya özel geçici dosyayla yapılır, sabit geçici ad yoktur.

Dosyalar:
- Geçici özet: yeni bir `ruya-xxxx` klasöründe, yalnız sahibine açık. Klasörü bu koşuya ait
  gösteren `.ruya-kosu` işaret dosyası yanındadır. `--kapat` ve `--temizle` yalnız bu koşunun
  bilinen dosyalarını siler; başka dosya varsa klasörü bırakır ve hata verir.
- İnceleme notu: `<Ruya klasörü>/<YYYY-AA-GG>-<proje>.md`, yalnız yoksa oluşturulur; aynı gün
  ikinci koşu `-2`, `-3` ekiyle yeni not alır, önceki not korunur. Yeni oturum yoksa not açılmaz.
  Vazgeçildiğinde inceleme notu korunur.

Kullanım:
  python3 -I ozet.py --listele
  python3 -I ozet.py --proje=<ad> --ruya <Ruya klasörü> [--since 2026-11-01T00:00+01:00]
  python3 -I ozet.py --kapat <yazdırılan özet yolu>     # izi ilerletir, geçici dosyaları siler
  python3 -I ozet.py --temizle <yazdırılan özet yolu>   # vazgeçme: izi ilerletmez, notu korur
"""
from contextlib import contextmanager
import argparse
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Metin önce kasanın çekirdek sır filtresinden (beyin_v3_secrets.redact) geçer; bu ek maske
# sık görülen anahtar biçimlerini ve uzun sayı dizilerini de özet dosyasının dışında tutar.
# Motor bulunamazsa (kasa dışı, eski kurulum) özet yalnız bu maskeyle yazılır, Jev'e gönderim yapılmaz.
GIZLI = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                   r"|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|\b\d{6,}\b)")
HATIRLATMA = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
ETIKET = re.compile(r"<(ide_[a-z_]+|command-[a-z-]+|local-command-[a-z]+)>.*?</\1>", re.S)
# Kullanıcının "bunu saklama" işaretleri (weekly.PRIVATE ile aynı): mesaj da ona verilen cevap da özete girmez.
KAYDETME = re.compile(r"(?i)\[(?:nosave|kaydetme|private|local.only|gizli|personal)\]")
HOOK_ONEK = ("stop hook", "pretooluse", "posttooluse", "userpromptsubmit", "sessionstart", "notification hook",
             # İstemcinin kullanıcı satırı olarak yazdığı, kullanıcının yazmadığı metin (sohbet geri doldurması da saymaz).
             "another claude session sent a message:", "[request interrupted by user")

OZET, ISARET = "ruya-ozet.md", ".ruya-kosu"
JEV_ONIZLEME, JEV_SONUC = "jev-onizleme.jsonl", "jev-sonuc.jsonl"
KOSU_DOSYALARI = (OZET, JEV_ONIZLEME, JEV_SONUC, ISARET)  # ISARET en son silinir
# Jev anlık görüntüsünün süzgeç sürümü. Daha eski bir koşunun satırları maskelenmeden kesilmiş
# olabilir; kesim bir değerin adını düşürmüşse sonradan yapılan tarama onu tanımaz. Bu yüzden
# önizleme ve gönderim yalnız bu sürümle alınmış görüntüyü kabul eder.
JEV_SUZGEC = 2
DURUM_KLASORU = "durum"  # her proje kendi dosyasında; ortak durum dosyası yok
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


def govde(row):
    """Text of a transcript row. A row whose message is not an object has none."""
    message = row.get("message")
    return metin(message.get("content")) if isinstance(message, dict) else ""


ISTEMCI_KAYDI = ("isMeta", "isSynthetic", "isCompactSummary", "isSidechain")
YAZILMADI = (*ISTEMCI_KAYDI, "hostSaysNotTyped")
AJAN_KOKENI = ("agent", "task", "task-notification", "peer", "coordinator")


def yazilmadi(kayit):
    """İstemcinin "kullanıcı yazmadı" dediği kayıt; silme-kapisi/kapi.py ile aynı kural. Telefondan yazılan mesajda
    iki metin işareti birlikte true gelir; biri tek başına, düğmenin ya da ajanın gönderdiği metinde de vardır."""
    ikili = kayit.get("textNotTyped"), kayit.get("mayNotBeTyped")
    return any(kayit.get(a) for a in YAZILMADI) or any(ikili) and not all(deger is True for deger in ikili)


AYNI_MESAJ = timedelta(seconds=5)  # kuyruk ve kullanıcı satırı en çok bu kadar arayla yazılır; sonrası yeniden yazılmıştır


def _ayni_an(a, b):
    try:
        return abs(_zaman(a) - _zaman(b)) <= AYNI_MESAJ
    except (AttributeError, TypeError, ValueError):  # zamanı okunamayan satır: yan yana olması yeter
        return True


def sohbet_kaydi(row, previous):
    """Normalize human queued prompts locally; collapse only adjacent queued/user copies, each pair once."""
    queued = row.get("type") == "attachment"
    if queued:
        attachment = row.get("attachment")
        if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
            return None, None
        origin = attachment.get("origin")
        koken = origin.get("kind") if isinstance(origin, dict) else None
        yazildi = koken == "human" and not yazilmadi(row) and not yazilmadi(attachment)
        ajan = koken in AJAN_KOKENI or any(kayit.get(k) for kayit in (row, attachment) for k in ISTEMCI_KAYDI)
        row = {**row, "type": "user", "kuyruk": True, "message": {"content": attachment.get("prompt")}}
        if not yazildi:
            # Yazanı belli değilse metni alınmaz, ama [kaydetme] kullanıcının olabilir: yalnız işareti kalır.
            isaret = None if ajan else KAYDETME.search(HATIRLATMA.sub("", govde(row)))
            return ({**row, "message": {"content": isaret.group()}} if isaret else None), None
    if row.get("type") not in ("user", "assistant") or any(
        row.get(k) for k in ("isMeta", "isSidechain", "isCompactSummary", "isSynthetic")
    ):
        return None, None
    if row["type"] != "user":
        return row, None
    signature = (queued, row.get("sessionId"), govde(row), row.get("timestamp"))
    if previous and previous[0] != queued and previous[1:3] == signature[1:3] and _ayni_an(previous[3], signature[3]):
        return None, None
    return row, signature


_REPARSE_ATTR = 0x400  # Windows FILE_ATTRIBUTE_REPARSE_POINT


def _reparse_mi(bilgi):
    return (stat.S_ISLNK(bilgi.st_mode)
            or bool(getattr(bilgi, "st_reparse_tag", 0))
            or bool(getattr(bilgi, "st_file_attributes", 0) & _REPARSE_ATTR))


def _zincirde_bag_var_mi(kok, hedef):
    """kok ile hedef arasındaki (kok hariç, hedef dahil) herhangi bir parça symlink/junction mı."""
    try:
        goreli = hedef.relative_to(kok)
    except ValueError:
        return True
    gecerli = kok
    for parca in goreli.parts:
        gecerli = gecerli / parca
        try:
            if _reparse_mi(gecerli.lstat()):
                return True
        except OSError:
            return True
    return False


def _guvenli_betik(yol):
    try:
        bilgi = yol.lstat()
    except OSError:
        return False
    return stat.S_ISREG(bilgi.st_mode) and not _reparse_mi(bilgi) and bilgi.st_nlink == 1


def _ayni_modul_dosyasi(modul, beklenen):
    dosya = getattr(modul, "__file__", None)
    if not dosya:
        return False
    return os.path.normcase(os.path.realpath(dosya)) == os.path.normcase(os.path.realpath(beklenen))


def _motor_yeri():
    """(çekirdek betik klasörü, kasa) ya da (None, None).

    İçe aktarılmış paket `<kasa>/.agents|.claude|.kiro/skills/ruya` altında durur; motor kasanın
    `.claude/scripts` klasöründedir. Kaynak deposundan çalışırken `template/.claude/scripts` kullanılır.
    """
    burada = Path(__file__).absolute().parent
    for yol in dict.fromkeys((burada, burada.resolve())):
        if yol.parent.name == "skills" and yol.parent.parent.name in (".agents", ".claude", ".kiro"):
            kasa = yol.parents[2]
            hedef = kasa / ".claude" / "scripts" / "beyin_v3_secrets.py"
            if not _zincirde_bag_var_mi(kasa, hedef) and _guvenli_betik(hedef):
                return kasa / ".claude" / "scripts", kasa
        if yol.parent.name == "extras":
            kok = yol.parents[1]
            kaynak = kok / "template" / ".claude" / "scripts"
            hedef = kaynak / "beyin_v3_secrets.py"
            if not _zincirde_bag_var_mi(kok, hedef) and _guvenli_betik(hedef):
                return kaynak, None
    return None, None


RUNTIME_PIN_BYTES = 64 * 1024  # beyin.py ile aynı sınır; kurucu yüz bayt kadar yazar


def _kurulum_ayari(kasa):
    """Kasanın `.beyin-runtime.json` içeriği; dosya hiç yoksa None.

    beyin.py'nin okuduğu gibi okunur (kullanim-paneli/panel.py `_runtime_pin` ile aynı biçim): yalnız
    en çok RUNTIME_PIN_BYTES büyüklükte düz dosya; boru ya da aygıt okuyucuyu bekletmez; Not Defteri ya
    da PowerShell'in eklediği UTF-8 BOM kabul edilir. Var olup okunamayan ya da çözülemeyen dosya
    OSError ya da ValueError verir: state tahmin edilmez.
    """
    yol = kasa / ".beyin-runtime.json"
    if not os.path.lexists(yol):
        return None
    if not stat.S_ISREG(os.stat(yol).st_mode):
        raise OSError(".beyin-runtime.json normal bir dosya değil")
    tanimlayici = os.open(yol, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    with open(tanimlayici, "rb") as akis:
        if not stat.S_ISREG(os.fstat(akis.fileno()).st_mode):
            raise OSError(".beyin-runtime.json normal bir dosya değil")
        veri = akis.read(RUNTIME_PIN_BYTES + 1)
    if len(veri) > RUNTIME_PIN_BYTES:
        raise ValueError(".beyin-runtime.json beklenenden büyük")
    try:
        return json.loads(veri.decode("utf-8-sig"))
    except RecursionError:  # çözücünün iç içe sınırını aşan dosya da bozuk JSON'dur
        raise ValueError(".beyin-runtime.json geçerli JSON değil") from None


def _kasa_durumu(kasa):
    """beyin.py'nin bu kasa için kullandığı state klasörü (sabitlenmiş yol ya da varsayılan).

    Ayar dosyası var ama okunamıyor ya da çözülemiyorsa hata verir; motor() durumu boş bırakır ve
    Jev gönderimi reddedilir. Varsayılan state'e düşmek, sabitlenmiş state'teki acil kapatmayı
    (jev.disabled) ve kasanın gizli değer listesini (secret-patterns.txt) atlatırdı.
    """
    import beyin_v3
    ayar = _kurulum_ayari(kasa)
    ham = ayar.get("state") if isinstance(ayar, dict) else None
    if isinstance(ham, str) and ham and "\0" not in ham and Path(ham).expanduser().is_absolute():
        return beyin_v3.resolve_state(kasa, Path(ham))
    # Dosya yok ya da yol bu makinede mutlak değil (başka işletim sisteminden eşitlenmiş kasa):
    # beyin.py de bu durumda makinenin varsayılan state klasörünü kullanır.
    return beyin_v3.default_state(kasa)


_MOTOR = {}
CEKIRDEK_ISARETI = "[REDACTED]"  # çekirdek sır filtresinin her maskesi bu işareti bırakır


def motor():
    """Kasanın çekirdek sır filtresi ve state klasörü; motor bulunamazsa None.

    Dönen sözlük: `klasor` (betikler), `gizli` (beyin_v3_secrets), `kasa` (kaynak deposunda None) ve
    `durum` (state klasörü; kasa dışında ya da çözülemezse None).
    """
    if "deger" not in _MOTOR:
        deger = None
        klasor, kasa = _motor_yeri()
        if klasor:
            prev_bytecode = sys.dont_write_bytecode
            sys.dont_write_bytecode = True  # kasanın betik klasörüne __pycache__ yazılmaz
            # Klasör kasada durur, başka araçlar oraya yazabilir: standart kütüphaneden sonra gelir ve
            # çekirdeğin giriş noktaları gibi yalnız Beyin modüllerini verir; oradaki json.py, difflib.py
            # gibi bir dosya hiç çalışmaz.
            klasor_str = str(klasor)
            beklenen = klasor / "beyin_v3_secrets.py"
            mevcut_gizli = sys.modules.get("beyin_v3_secrets")
            korumali = False
            eklendi = False
            try:
                if mevcut_gizli is not None and not _ayni_modul_dosyasi(mevcut_gizli, beklenen):
                    deger = None
                else:
                    koruma_yolu = klasor / "beyin_v3_import_guard.py"
                    if os.path.lexists(koruma_yolu):
                        if not _guvenli_betik(koruma_yolu):
                            raise ValueError("Unsafe import guard path")
                        spec = importlib.util.spec_from_file_location("beyin_v3_import_guard", koruma_yolu)
                        if spec is not None and spec.loader is not None:
                            guard_mod = importlib.util.module_from_spec(spec)
                            spec.loader.exec_module(guard_mod)
                            protect = getattr(guard_mod, "protect", None)
                            if callable(protect):
                                protect(klasor_str)
                                korumali = True
                    if klasor_str not in sys.path:
                        sys.path.append(klasor_str)
                        eklendi = True
                    import beyin_v3_secrets
                    if not _ayni_modul_dosyasi(beyin_v3_secrets, beklenen):
                        deger = None
                    else:
                        deger = {"klasor": klasor, "gizli": beyin_v3_secrets, "kasa": kasa, "durum": None}
            except Exception:  # eski ya da bozuk motor: özet yerel maskeyle sürer, gönderim reddedilir
                deger = None
                if eklendi and klasor_str in sys.path:
                    sys.path.remove(klasor_str)
            else:
                if eklendi and (deger is None or not korumali) and klasor_str in sys.path:
                    sys.path.remove(klasor_str)
            if deger and kasa:
                try:
                    deger["durum"] = _kasa_durumu(kasa)
                except Exception:  # state çözülemezse gönderim reddedilir (acil kapatma okunamaz)
                    pass
            sys.dont_write_bytecode = prev_bytecode
        _MOTOR["deger"] = deger
    return _MOTOR["deger"]


def tam_suzgec():
    """Çekirdek sır filtresi kasanın kendi değer listesiyle birlikte çalışıyor mu.

    Kaynak deposunda (kasa yok) liste de yoktur; kasada state çözülemezse liste okunamaz.
    """
    m = motor()
    return bool(m) and (m["kasa"] is None or bool(m["durum"]))


def _cekirdek_maske(t):
    """(maskeli metin, eşleşme sayısı); motor yoksa metin olduğu gibi ve sayı None."""
    m = motor()
    if not m:
        return t, None
    # Kasa dışında (kaynak deposu) state yoktur; özel değer listesi okunmaz.
    durum = m["durum"] or Path(m["klasor"]) / ".ruya-state-yok"
    try:
        return m["gizli"].redact(t, str(durum))
    except ValueError as e:  # ör. bozuk secret-patterns.txt: maskesiz metin yazılmaz
        raise Hata(f"Sır filtresi çalışmadı, hiçbir şey yazılmadı: {e}")


def gizle(t):
    """Çekirdek sır filtresi (varsa), ardından bu paketin ek maskesi."""
    return GIZLI.sub("[gizlendi]", _cekirdek_maske(t)[0])


def gizli_var(t):
    """Metinde çekirdek filtrenin ya da ek maskenin yakaladığı bir değer ya da çekirdek maske işareti var mı."""
    return CEKIRDEK_ISARETI in t or bool(_cekirdek_maske(t)[1]) or bool(GIZLI.search(t))


def jev_satiri(oturum, ts, metin, onceki):
    """Jev'e gidebilecek satır ya da None.

    Çekirdek Jev kuralı: sır filtresine takılan metin gönderilmez, maskelenmiş hali de. Bir maske
    değerin yalnız bir kısmını örtmüş olabilir; bu yüzden filtrenin işaret bıraktığı mesaj hiç
    gitmez, önceki cevap boş gider. Ek maskenin tamamen örttüğü sayı dizileri maskeli gider.
    """
    metin, onceki = gizle(metin), gizle(onceki)
    if CEKIRDEK_ISARETI in metin:
        return None
    return {"oturum": oturum, "ts": ts, "metin": metin, "onceki": "" if CEKIRDEK_ISARETI in onceki else onceki}


def temiz(t):
    t = ETIKET.sub("", HATIRLATMA.sub("", t))
    return gizle(t).strip()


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
    for d in sorted(p for p in kok.iterdir() if _klasor_mu(p)) if kok.is_dir() else []:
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
        kullanici_var = isaretli = False
        previous = None
        with f.open(encoding="utf-8", errors="replace") as akis:
            for line in akis:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                d, previous = sohbet_kaydi(d, previous)
                if d is None:
                    continue
                ts = d.get("timestamp")
                tur = d.get("type")
                if not ts or tur not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary"):
                    continue
                yeni = _zaman(ts) > since
                if not yeni and tur == "assistant":
                    continue
                ham = HATIRLATMA.sub("", govde(d))
                # "/komut [kaydetme] ..." dökümde <command-args> içindedir ve aşağıda atlanır; işareti yine geçerlidir.
                isaret = tur == "user" and bool(KAYDETME.search(ham))
                isaretli |= isaret
                t = temiz(ham)
                if not t or t.startswith("<") or t.lower().startswith(HOOK_ONEK):
                    continue
                if tur == "user":
                    if not d.get("kuyruk"):  # cevap sürerken eklenen mesaj aynı turdadır, işareti kaldırmaz
                        isaretli = isaret
                    kullanici_var |= not isaretli
                if yeni and not isaretli:
                    parca.append((ts, "KULLANICI" if tur == "user" else "ASISTAN", t))
        if kullanici_var and parca:
            yield f, parca


# --- İz (proje başına durum dosyası) ---

def _kisa(proje):
    return re.sub(r"[^A-Za-z0-9_-]", "-", proje).strip("-")[-60:] or "proje"


def _klasor_mu(yol):
    """Var olan gerçek klasör mü (bağlantı ya da reparse noktası değil)."""
    try:
        bilgi = yol.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(bilgi.st_mode) and not getattr(bilgi, "st_reparse_tag", 0)


def ruya_klasoru(ruya):
    """Kasadaki Ruya klasörü. Bağlantıysa reddedilir; yoksa açılır. Yol çözülmez (bağlantı izlenmez)."""
    yol = Path(ruya).absolute()
    if yol.is_symlink() or (yol.exists() and not _klasor_mu(yol)):
        raise Hata(f"Ruya klasörü bir bağlantı ya da klasör değil, kullanılmadı: {yol}")
    return yol  # klasör yalnız yazım gerektiğinde (not ya da iz) açılır


def iz_yolu(ruya, proje):
    """Projenin iz dosyası. Ad, tam proje adının özetiyle ayrışır; sonu aynı iki ad çakışmaz."""
    ozet_ad = hashlib.sha256(proje.encode("utf-8")).hexdigest()[:12]
    return Path(ruya) / DURUM_KLASORU / f"{_kisa(proje)[-40:]}-{ozet_ad}.json"


def iz_oku(ruya, proje):
    """Projenin izi ya da None. Biçim ya da proje adı tutmazsa dosyaya dokunmadan durur."""
    yol = iz_yolu(ruya, proje)
    if not (yol.exists() or yol.is_symlink()):
        return None
    if not _duz_dosya(yol):
        raise Hata(f"{yol} düz bir dosya değil; dokunulmadı.")
    try:
        deger = json.loads(yol.read_text(encoding="utf-8"))
    except ValueError:
        deger = None
    if (not isinstance(deger, dict) or deger.get("schema") != 1 or deger.get("proje") != proje
            or not isinstance(deger.get("zaman"), str)):
        raise Hata(f"{yol} bu projenin izi değil ya da biçimi bozuk; dokunulmadı, elle gözden geçir.")
    return deger


def iz_yaz(ruya, proje, deger):
    """Bu çağrıya özel geçici dosyaya yazar, sonra yerine taşır. Sabit geçici ad kullanılmaz."""
    klasor = Path(ruya) / DURUM_KLASORU
    if klasor.is_symlink() or (klasor.exists() and not _klasor_mu(klasor)):
        raise Hata(f"{klasor} bir bağlantı ya da klasör değil; iz yazılmadı.")
    klasor.mkdir(parents=True, exist_ok=True)
    hedef = iz_yolu(ruya, proje)
    if hedef.is_symlink() or (hedef.exists() and not _duz_dosya(hedef)):
        raise Hata(f"{hedef} düz bir dosya değil; iz yazılmadı.")
    fd, gecici = tempfile.mkstemp(prefix=".ruya-", suffix=".json", dir=klasor)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as yaz:
            yaz.write(json.dumps({"schema": 1, "proje": proje, **deger}, ensure_ascii=False, indent=1,
                                 sort_keys=True) + "\n")
            yaz.flush()
            os.fsync(yaz.fileno())
        os.replace(gecici, hedef)
    finally:
        if os.path.exists(gecici):
            os.unlink(gecici)
    return hedef


def baslangic(ruya, proje, since_metni):
    """Açık `--since` varsa o; yoksa projenin izi; o da yoksa son 7 gün."""
    if since_metni:
        return datetime.fromisoformat(since_metni).astimezone(timezone.utc), "since"
    iz = iz_oku(ruya, proje)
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
    kisa = _kisa(proje)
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

def kimlik(yol):
    """(cihaz, inode) ya da None. Dosya sistemi kimlik vermiyorsa (0) doğrulama yapılamaz sayılır."""
    try:
        bilgi = Path(yol).lstat()
    except OSError:
        return None
    return [bilgi.st_dev, bilgi.st_ino] if bilgi.st_ino else None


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
    if not isinstance(isaret, dict) or isaret.get("klasor_kimlik") != kimlik(klasor):
        raise Hata(f"İşaret dosyası bu klasörde oluşturulmamış, dokunulmadı: {klasor}")
    return klasor, isaret


def temizle(ozet_yolu, vazgec=False):
    """Yalnız koşunun geçici dosyalarını siler. Kasadaki inceleme notu korunur."""
    klasor, isaret = kosu_klasoru(ozet_yolu)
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
    if vazgec and isaret.get("not"):
        sonuc["inceleme_notu"] = {"not": str(Path(isaret["ruya"]) / isaret["not"]), "durum": "korundu"}
    if kalan or hatalar:
        sonuc["uyari"] = "Klasörde bu koşuya ait olmayan dosya ya da silme hatası var; klasör bırakıldı."
    return sonuc


@contextmanager
def iz_kilidi(ruya, proje):
    """İz karşılaştırması ve yazımı boyunca işletim sisteminin dosya kilidini tutar."""
    klasor = ruya_klasoru(ruya) / DURUM_KLASORU
    klasor.mkdir(parents=True, exist_ok=True)
    if not _klasor_mu(klasor):
        raise Hata(f"{klasor} gerçek bir klasör değil.")
    yol = iz_yolu(ruya, proje).with_suffix(".lock")
    if yol.is_symlink() or (yol.exists() and not _duz_dosya(yol)):
        raise Hata(f"{yol} düz bir kilit dosyası değil.")
    with yol.open("a+b") as kilit:
        if os.name == "nt":
            import msvcrt
            kilit.seek(0)
            msvcrt.locking(kilit.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(kilit, fcntl.LOCK_EX)
        yield  # Dosya kapandığında (süreç sonlansa da) işletim sistemi kilidi bırakır.


def kapat(ozet_yolu):
    """Önce projenin izini bu koşunun en son oturumuna ilerletir, sonra temizler.

    Her projenin izi kendi dosyasındadır; iki proje aynı anda kapanırsa birbirinin kaydına dokunmaz.
    """
    _, isaret = kosu_klasoru(ozet_yolu)
    aday, ruya, proje = isaret.get("aday"), isaret.get("ruya"), isaret.get("proje")
    iz = None
    if aday and ruya and proje:
        with iz_kilidi(ruya, proje):
            onceki = iz_oku(ruya, proje)
            iz = onceki
            if not onceki or _zaman(aday["zaman"]) > _zaman(onceki["zaman"]):
                iz = {**aday, "not": isaret.get("not"),
                      "kapanis": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                iz_yaz(ruya, proje, iz)
    return {"iz": iz, **temizle(ozet_yolu)}


def ozet_yaz(a):
    kok = Path(a.projects_dir) if a.projects_dir else varsayilan_kok()
    proje_klasoru(a.proje, kok)  # önce proje doğrulanır; geçersizse hiçbir şey yazılmaz
    ruya = ruya_klasoru(a.ruya)
    since, kaynak = baslangic(ruya, a.proje, a.since)
    sayac, satirlar, oturum_say, aday = {}, [], 0, None
    jev_kayitlari, jev_atlanan = [], 0
    for f, parca in mesajlar(since, a.proje, kok, sayac):
        out = []
        onceki = ""
        for ts, rol, t in parca:
            if aday is None or _zaman(ts) > _zaman(aday["zaman"]):
                aday = {"oturum": f.stem, "zaman": ts}
            if rol == "KULLANICI":
                kesik = " [...]" if len(t) > a.mesaj_sinir else ""
                gorunen = t[:a.mesaj_sinir]
                out.append(f"[{ts[:16]}] KULLANICI: {gorunen}{kesik}")
                # Karar kesilmemiş metne göre verilir: bir kesim maske işaretini düşürüp arkasında
                # kalan değeri tutabilir (çekirdek Jev kuralı, beyin_v3_jev._holds_secret).
                # Jev'e yalnız özette görünen metin gider (--mesaj-sinir, --cevap-sinir); README, "Jev'e giden".
                satir = None if CEKIRDEK_ISARETI in t else jev_satiri(f.stem[:8], ts[:16], gorunen[:1500], onceki)
                if satir:
                    jev_kayitlari.append(satir)
                else:
                    jev_atlanan += 1
            elif a.cevap_sinir > 0:
                gorunen = t[:a.cevap_sinir]
                out.append(f"[{ts[:16]}] ASISTAN: {gorunen}")
                onceki = "" if CEKIRDEK_ISARETI in t else gorunen[-300:]
        oturum_say += 1
        satirlar.append(f"\n## Oturum {f.stem[:8]}\n" + "\n".join(out))
    not_yolu = not_ac(ruya, a.proje) if oturum_say else None  # yeni oturum yoksa not açılmaz
    klasor = Path(tempfile.mkdtemp(prefix="ruya-"))  # 0700, yalnız sahibi
    hedef = klasor / OZET
    isaret = {"proje": a.proje, "kok": str(kok.resolve()), "since": since.isoformat(), "ruya": str(ruya),
              "klasor_kimlik": kimlik(klasor),
              "not": not_yolu.name if not_yolu else None,
              "aday": aday, "jev_kayitlari": jev_kayitlari,
              "jev_gizli_atlanan": jev_atlanan,
              # Pencereler tam süzgeçten geçmeden kesildiyse bu görüntü sonradan güvenle taranamaz.
              "jev_suzgec": JEV_SUZGEC if tam_suzgec() else None,
              "atlanan_baglanti": sayac.get("atlanan", 0)}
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


def komut_cikisi():
    """Terminal kodlamasını koru; yönlendirilen JSON ve hata iletileri UTF-8 olsun."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None or not hasattr(stream, "reconfigure"):
            continue
        if stream.isatty():
            stream.reconfigure(errors="backslashreplace")
        else:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def main():
    ap = argparse.ArgumentParser(description="Rüya için modelsiz oturum özeti (tek proje)")
    is_ = ap.add_mutually_exclusive_group(required=True)
    is_.add_argument("--proje", help="Okunacak tek proje klasörünün adı; `--proje=<ad>` biçimiyle")
    is_.add_argument("--listele", action="store_true", help="Proje klasörlerini göster, hiçbirini okuma")
    is_.add_argument("--kapat", metavar="YOL", help="İzi ilerlet, sonra bu koşunun geçici dosyalarını sil")
    is_.add_argument("--temizle", metavar="YOL", help="İzi ilerletmeden bu koşunun geçici dosyalarını sil")
    ap.add_argument("--ruya", help="Kasadaki Ruya klasörü (--proje ile zorunlu): not ve durum/ burada")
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
    komut_cikisi()
    main()
