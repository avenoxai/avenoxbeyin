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
import json
import os
import re
import stat
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Metin önce kasanın çekirdek sır filtresinden (beyin_v3_secrets.redact) geçer; bu ek maske
# sık görülen anahtar biçimlerini ve uzun sayı dizilerini de özet dosyasının dışında tutar.
# Motor bulunamazsa (kasa dışı, eski kurulum) özet yalnız bu maskeyle yazılır, Jev'e gönderim yapılmaz.
# task-management-dashboard anahtar değildir: harfe bitişik sk- yalnız 20 harf-rakamlık kesintisiz dizi varsa sayılır.
GIZLI = re.compile(r"((?<![^\W_])sk-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{0,40}?(?=[A-Za-z]{0,19}\d)[A-Za-z0-9]{20}"
                   r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
                   r"|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|\b\d{6,}\b)")
# En içteki çift: kullanıcının yazdığı "<system-reminder>" sözcüğü, istemcinin notuna kadarki kendi metnini silmesin.
HATIRLATMA = re.compile(r"<system-reminder>(?:(?!<system-reminder>).)*?</system-reminder>", re.S)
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


class DosyaHatasi(ValueError):
    """Bir dosyanın yolunu, nesinin bozuk olduğunu ve sonraki adımı söyleyen ileti.

    İçerik taşımaz; ruya.py ve otomasyon onu olduğu gibi gösterebilir.
    """


def dosya_nedeni(yol, hata=None):
    """Dosya neden kullanılamadı. Dosyanın içeriği yazılmaz; ayrıştırma hatasından yalnız satır numarası alınır."""
    if os.path.isdir(yol):
        return "bir dosya değil, klasör"
    if os.path.islink(yol) and not os.path.exists(yol):
        return "olmayan bir dosyaya bağlantı"
    if os.path.islink(yol) and hata is None:  # bağlantı kabul edilen yerde asıl neden hatadadır
        return "bir bağlantı"
    if isinstance(hata, PermissionError):
        return "okunamıyor, okuma izni yok"
    if isinstance(hata, FileNotFoundError) or not os.path.exists(yol):
        return "bulunamadı"
    if isinstance(hata, UnicodeError):
        return "UTF-8 değil"
    if isinstance(hata, json.JSONDecodeError):
        return f"geçerli JSON değil (satır {hata.lineno})" if hata.doc.strip() else "boş"
    if isinstance(hata, RecursionError):
        return "geçerli JSON değil, çok derin iç içe"
    if isinstance(hata, OSError):
        return f"okunamıyor ({type(hata).__name__})"
    return "beklenen biçimde değil"


def dosya_hatasi(yol, hata=None, adim="Dosyayı düzeltip yeniden deneyin."):
    return DosyaHatasi(f"{yol} {dosya_nedeni(yol, hata)}. {adim}")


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
    origin = row.get("origin")
    if yazilmadi(row) or isinstance(origin, dict) and origin.get("kind") in AJAN_KOKENI:
        row = {**row, "kuyruk": True}  # kullanıcı yazmadı: önceki [kaydetme] işaretini kaldırmaz
    signature = (queued, row.get("sessionId"), govde(row), row.get("timestamp"))
    if previous and previous[0] != queued and previous[1:3] == signature[1:3] and _ayni_an(previous[3], signature[3]):
        return None, None
    return row, signature


def _motor_yeri():
    """(çekirdek betik klasörü, kasa) ya da (None, None).

    İçe aktarılmış paket `<kasa>/.agents|.claude|.kiro/skills/ruya` altında durur; motor kasanın
    `.claude/scripts` klasöründedir. Kaynak deposundan çalışırken `template/.claude/scripts` kullanılır.
    """
    burada = Path(__file__).absolute().parent
    for yol in dict.fromkeys((burada, burada.resolve())):
        if yol.parent.name == "skills" and yol.parent.parent.name in (".agents", ".claude", ".kiro"):
            kasa = yol.parents[2]
            if _duz_dosya(kasa / ".claude" / "scripts" / "beyin_v3_secrets.py"):
                return kasa / ".claude" / "scripts", kasa
        if yol.parent.name == "extras":
            kaynak = yol.parents[1] / "template" / ".claude" / "scripts"
            if _duz_dosya(kaynak / "beyin_v3_secrets.py"):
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
            sys.dont_write_bytecode = True  # kasanın betik klasörüne __pycache__ yazılmaz
            # Klasör kasada durur, başka araçlar oraya yazabilir: standart kütüphaneden sonra gelir ve
            # çekirdeğin giriş noktaları gibi yalnız Beyin modüllerini verir; oradaki json.py, difflib.py
            # gibi bir dosya hiç çalışmaz.
            if str(klasor) not in sys.path:
                sys.path.append(str(klasor))
            try:
                import beyin_v3_import_guard
                beyin_v3_import_guard.protect(str(klasor))
            except ImportError:  # korumasız eski motor: klasör yine de standart kütüphaneden sonra
                pass
            try:
                import beyin_v3_secrets
                deger = {"klasor": klasor, "gizli": beyin_v3_secrets, "kasa": kasa, "durum": None}
            except Exception:  # eski ya da bozuk motor: özet yerel maskeyle sürer, gönderim reddedilir
                deger = None
            if deger and kasa:
                try:
                    deger["durum"] = _kasa_durumu(kasa)
                except Exception:  # state çözülemezse gönderim reddedilir (acil kapatma okunamaz)
                    pass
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


def _anlik(ts):
    """Kayıttan okunan, saat dilimi belli zaman; değilse ValueError."""
    an = _zaman(ts)
    if an.utcoffset() is None:
        raise ValueError("saat dilimi yok")
    return an


def _satir_hatasi(yol, sira):
    return Hata(f"{yol} dökümünün {sira}. satırı beklenen biçimde değil; özet çıkarılmadı, iz ilerlemedi. "
                "O satırı düzelt ya da sil, sonra yeniden çalıştır.")


def mesajlar(since, proje, kok=None, sayac=None):
    """Seçilen projede, `since` sonrasındaki her oturum için (dosya, [(ts, rol, metin)]) üretir.

    rol: KULLANICI ya da ASISTAN. `sayac` verilirse atlanan bağlantı sayısı `atlanan` anahtarına yazılır.
    """
    dosyalar, atlanan = dokumler(proje_klasoru(proje, kok))
    if sayac is not None:
        sayac["atlanan"] = atlanan
    verilen = set()  # çatallanan oturum geçmişi aynı kimlik ve zamanla kopyalar; mesaj ilk oturumunda kalır
    for f in sorted(dosyalar, key=lambda p: p.stat().st_mtime):
        if datetime.fromtimestamp(f.stat().st_mtime, timezone.utc) < since:
            continue
        parca, kimlikler = [], set()
        kullanici_var = isaretli = False
        previous = None
        try:
            akis = f.open(encoding="utf-8", errors="replace")
        except OSError as e:
            raise Hata(f"{f} {dosya_nedeni(f, e)}; özet çıkarılmadı. Dosyanın okuma iznini düzelt, sonra yeniden çalıştır.")
        with akis:
            for sira, line in enumerate(akis, 1):
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                except RecursionError:
                    raise _satir_hatasi(f, sira) from None
                try:
                    d, previous = sohbet_kaydi(d, previous)
                except (AttributeError, TypeError):
                    raise _satir_hatasi(f, sira) from None
                if d is None:
                    continue
                ts = d.get("timestamp")
                tur = d.get("type")
                if not ts or tur not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta") or d.get("isCompactSummary"):
                    continue
                try:
                    yeni = _zaman(ts) > since
                    if not yeni and tur == "assistant":
                        continue
                    ham = HATIRLATMA.sub("", govde(d))
                except (AttributeError, TypeError, ValueError):  # atlanırsa iz bu mesajı geçer, kullanıcı hiç görmez
                    raise _satir_hatasi(f, sira) from None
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
                kimlik = (d["uuid"], ts, tur, t) if isinstance(d.get("uuid"), str) else None
                if yeni and not isaretli and kimlik not in verilen:
                    kimlikler.add(kimlik)
                    parca.append((ts, "KULLANICI" if tur == "user" else "ASISTAN", t))
        if kullanici_var and parca:
            verilen |= kimlikler - {None}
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
        raise Hata(f"{yol} düz bir dosya değil, {dosya_nedeni(yol)}; dokunulmadı. Onu başka yere taşı.")
    try:
        deger = json.loads(yol.read_text(encoding="utf-8-sig"))
        if isinstance(deger, dict) and deger.get("schema") == 1:
            _anlik(deger["zaman"])
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as e:
        raise Hata(f"{yol} {dosya_nedeni(yol, e)}; bu projenin izi okunamadı, dokunulmadı. Elle gözden geçir.")
    except (AttributeError, KeyError, TypeError, ValueError):
        deger = None
    if isinstance(deger, dict) and type(deger.get("schema")) is int and deger["schema"] > 1:
        raise Hata(f"{yol} daha yeni bir Rüya sürümünden kalmış; dokunulmadı. Rüya paketini güncelle.")
    if (not isinstance(deger, dict) or deger.get("schema") != 1 or deger.get("proje") != proje
            or not isinstance(deger.get("zaman"), str)):
        raise Hata(f"{yol} bu projenin izi değil ya da biçimi bozuk; dokunulmadı, elle gözden geçir.")
    return deger


# beyin_v3_files.py ile aynı kalır (tests/v3_file_writes_test.py denetler): bu dosya tek başına da çalışır.
WAITS = (0.015, 0.03, 0.06, 0.12, 0.24, 0.48)


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _patiently(operation, *paths, waits=WAITS, recheck=None):
    """Run a rename or a removal; wait only while Windows says that another program holds the file.

    A POSIX PermissionError is a real refusal and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230). A caller that looked at the file
    before it asked passes `recheck`: it looks again after each wait and raises when somebody saved meanwhile.
    """
    for attempt, wait in enumerate((*waits, None)):
        looking = attempt > 0 and recheck is not None
        try:
            if looking:
                recheck()
                looking = False
            return operation(*paths)
        except PermissionError as exc:  # while looking: the file cannot even be read yet
            if os.name != 'nt' or not looking and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            read_only = _read_only(paths[-1])
            if read_only or wait is None:
                exc.strerror = ('Dosya salt okunur; bu işareti kaldırıp yeniden deneyin' if read_only else
                                'Dosyayı başka bir program kullanıyor olabilir (virüs tarayıcı, OneDrive, açık '
                                'bir düzenleyici); biraz sonra yeniden deneyin')
                raise
        time.sleep(wait)


def yerine_yaz(hedef, metin):
    """Bu çağrıya özel geçici dosyaya yazar, sonra yerine taşır. Sabit geçici ad kullanılmaz."""
    fd, gecici = tempfile.mkstemp(prefix=".ruya-", suffix=".json", dir=Path(hedef).parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as yaz:
            yaz.write(metin)
            yaz.flush()
            os.fsync(yaz.fileno())
        _patiently(os.replace, gecici, hedef)
    finally:
        if os.path.exists(gecici):
            os.unlink(gecici)


def iz_yaz(ruya, proje, deger):
    klasor = Path(ruya) / DURUM_KLASORU
    if klasor.is_symlink() or (klasor.exists() and not _klasor_mu(klasor)):
        raise Hata(f"{klasor} bir bağlantı ya da klasör değil; iz yazılmadı.")
    klasor.mkdir(parents=True, exist_ok=True)
    hedef = iz_yolu(ruya, proje)
    if hedef.is_symlink() or (hedef.exists() and not _duz_dosya(hedef)):
        raise Hata(f"{hedef} düz bir dosya değil; iz yazılmadı.")
    yerine_yaz(hedef, json.dumps({"schema": 1, "proje": proje, **deger}, ensure_ascii=False, indent=1,
                                 sort_keys=True) + "\n")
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


KOSU_ADIMI = "Özeti yeniden oluştur."  # klasörün bu koşuya ait olduğu kanıtlanamadı: silinmesi önerilmez


def kosu_klasoru(ozet_yolu):
    """Özet yolundan koşu klasörünü ve işaretini doğrular. Konuma değil, işaret dosyasına bakar."""
    dosya = Path(ozet_yolu)
    klasor = dosya.parent
    isaret_yolu = klasor / ISARET
    if dosya.name == OZET and klasor.name.startswith("ruya-") and os.path.lexists(isaret_yolu) and not _duz_dosya(isaret_yolu):
        raise Hata(f"İşaret dosyası okunamadı, dokunulmadı: {isaret_yolu} {dosya_nedeni(isaret_yolu)}. {KOSU_ADIMI}")
    if dosya.name != OZET or not klasor.name.startswith("ruya-") or not _duz_dosya(isaret_yolu):
        raise Hata(f"Bu yol bir rüya koşusunun özeti değil, dokunulmadı: {dosya}")
    if hasattr(os, "getuid") and isaret_yolu.lstat().st_uid != os.getuid():
        raise Hata(f"Koşu klasörü başka bir kullanıcıya ait, dokunulmadı: {klasor}")
    try:
        isaret = json.loads(isaret_yolu.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as e:
        raise Hata(f"İşaret dosyası okunamadı, dokunulmadı: {isaret_yolu} {dosya_nedeni(isaret_yolu, e)}. {KOSU_ADIMI}")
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
            _patiently(os.unlink, yol)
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
    if vazgec and all(isinstance(isaret.get(k), str) and isaret[k] for k in ("ruya", "not")):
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
    klasor, isaret = kosu_klasoru(ozet_yolu)
    aday, ruya, proje = isaret.get("aday"), isaret.get("ruya"), isaret.get("proje")
    iz = None
    if aday and ruya and proje:
        try:
            if not (isinstance(ruya, str) and isinstance(proje, str)):
                raise TypeError
            _anlik(aday["zaman"])
        except (AttributeError, KeyError, TypeError, ValueError):
            raise Hata(f"İşaret dosyası beklenen biçimde değil, dokunulmadı: {klasor / ISARET}. {KOSU_ADIMI}")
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
            saat = _zaman(ts).astimezone().isoformat()[:16]  # dökümdeki zaman UTC; notlar yerel güne yazılır
            if rol == "KULLANICI":
                kesik = " [...]" if len(t) > a.mesaj_sinir else ""
                gorunen = t[:a.mesaj_sinir]
                out.append(f"[{saat}] KULLANICI: {gorunen}{kesik}")
                # Karar kesilmemiş metne göre verilir: bir kesim maske işaretini düşürüp arkasında
                # kalan değeri tutabilir (çekirdek Jev kuralı, beyin_v3_jev._holds_secret).
                # Jev'e yalnız özette görünen metin gider (--mesaj-sinir, --cevap-sinir); README, "Jev'e giden".
                satir = None if CEKIRDEK_ISARETI in t else jev_satiri(f.stem[:8], saat, gorunen[:1500], onceki)
                if satir:
                    jev_kayitlari.append(satir)
                else:
                    jev_atlanan += 1
            elif a.cevap_sinir > 0:
                gorunen = t[:a.cevap_sinir]
                out.append(f"[{saat}] ASISTAN: {gorunen}")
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
