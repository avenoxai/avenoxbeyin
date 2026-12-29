"""Rüya 0.6.0. No scheduling, model calls or source edits at import or invocation."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True  # the imported skill folder lives inside the vault
    sys.path.append(str(Path(__file__).resolve().parent))

import ozet
import review
import strategy
import weekly

VERSION = "0.6.0"


class Superseded(ValueError):
    """A review of the project was closed after this packet was scanned. Closed weeks are part of its evidence."""


def parse():
    parser = argparse.ArgumentParser(allow_abbrev=False,description="Rüya " + VERSION)
    parser.add_argument("--version", action="version", version=VERSION)
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("projects","inventory","preview","review","close","history","monthly","research"):
        p = subs.add_parser(name,allow_abbrev=False)
        p.add_argument("--enable", action="store_true", required=True)
        if name in ("preview","review","close","history","monthly"):
            p.add_argument("--project", type=Path, required=name!="monthly")
            p.add_argument("--state", type=Path, required=name!="monthly")
        if name in ("preview","review","close"):
            p.add_argument("--allow-large", action="store_true")
        if name in ("preview","history"):
            p.add_argument("--show-local", action="store_true")
        if name in ("inventory","review","close","monthly"):
            p.add_argument("--input", type=Path, required=True)
        if name == "close":
            p.add_argument("--confirm", action="store_true",required=True)
            p.add_argument("--answers", type=Path, required=True)
        if name in ("monthly","research"):
            p.add_argument("--as-of", default=date.today().isoformat())
            p.add_argument("--trial-home", type=Path, required=name=="research")
            if name == "monthly":
                p.add_argument("--json", action="store_true")
    return parser.parse_args()


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate key")
    return obj


def load(path, *, expected=None):
    p = path.absolute()
    weekly._directory(p.parent)
    try:
        if (p.suffix.lower() != ".json" or p.is_symlink() or p.resolve(strict=True) != p
                or not p.is_file() or p.stat().st_nlink > 1):
            raise ozet.DosyaHatasi(f"{p} okunmadı: {_reason(p)}. Bağlantısız, düz bir .json dosyası verin.")
        if p.stat().st_size > 4_000_000:
            raise ozet.DosyaHatasi(f"{p} çok büyük, en çok 4 MB olabilir. Dosyayı küçültün.")
        raw = p.read_bytes()
        if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("Changed review packet")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        if not isinstance(data,dict):
            raise ValueError("Invalid input")
    except ozet.DosyaHatasi:
        raise
    except (OSError,ValueError,RecursionError) as exc:
        raise ozet.dosya_hatasi(p,exc) from exc
    return data


def _reason(p):
    reason = ozet.dosya_nedeni(p)
    return "adı .json ile bitmiyor" if p.is_file() and not p.is_symlink() and p.suffix.lower() != ".json" else reason


@contextmanager
def _content(path):
    """An error in what a readable file holds is reported under that file's name, without its text."""
    try:
        yield
    except ozet.DosyaHatasi:
        raise
    except (LookupError,ValueError,TypeError,AttributeError,OverflowError) as exc:
        raise ozet.DosyaHatasi(f"{path.absolute()} beklenen biçimde değil ya da güncel incelemeyle uyuşmuyor. "
                               "Alanlarını kontrol edin ya da önizlemeyi yeniden alın.") from exc


def _adapter(cfg):
    """Resolve trusted local code exclusively from the machine's settings."""
    from importlib.util import module_from_spec, spec_from_file_location
    research = weekly._directory(cfg["research_dir"])
    auto = weekly._directory(cfg["auto_dir"])
    sys.path.append(str(research))
    path = auto / "notes_auto.py"
    if not path.is_file() or path.resolve(strict=True) != path or path.stat().st_nlink > 1:
        raise ValueError("Invalid note validator")
    spec = spec_from_file_location("ruya_note_check", path)
    validator = module_from_spec(spec)
    spec.loader.exec_module(validator)
    validator.EXPANDED = cfg.get("expanded_astra") is True
    validator.HISTORY = Path(cfg["trial"])
    validator.IDENTITIES = Path(cfg["trial"]) / "remote-identities.json"
    return validator


def _config():
    return Path(os.environ.get("RUYA_CONFIG", Path.home()/".ruya/settings.json"))


def _shown(a):
    """Which stored topics may be printed now. What came from a note follows that note, as in the center.

    Only the automation keeps such topics. Without its settings or packets nobody can check them.
    A folder used by hand holds what the user typed there.
    """
    private, known, survey = a.state.parent, {}, None
    automatic = a.state.name == "history" and any(private.glob("weekly-*"))
    try:
        cfg = load(_config())
        history = Path(cfg["private"])/"history"
        automatic = automatic or history.exists() and history.samefile(a.state)
        if automatic:
            known = review.provenance(private, weekly.reviewed(a.project,a.state,enabled=True),
                                      lambda path, digest: load(path, expected=digest))
            survey = _adapter(cfg).survey(weekly._directory(cfg["vault"]), weekly._directory(cfg["state"]))
    except (ImportError,LookupError,ValueError,TypeError,AttributeError,OSError,sqlite3.Error,RecursionError):
        survey = None
    if not automatic:
        return lambda item: True
    return lambda item: survey is not None and survey.allows(
        review.places(item, known), item["topic"], item["reason"]) is True


def _printable(items, shown):
    return [d if shown(d) else dict(d, topic=review.withheld(d), reason="Dayanağı paylaşılamıyor veya doğrulanamıyor")
            for d in items]


def _scanned(a, at):
    cutoff = weekly._timestamp(at)
    weeks = weekly.history(a.project,a.state,enabled=True)
    if weeks and cutoff < weekly._timestamp(weeks[-1]["closed_at"]):
        raise Superseded
    return cutoff


def _automatic(a, packet, view):
    meta = packet["automation"]
    path = a.input.absolute()
    config = _config()
    if not config.is_absolute() or config.stat().st_size > 32768:
        raise PermissionError("Missing automation settings")
    cfg = load(config)
    private = weekly._directory(cfg["private"])
    # Only these releases share the same packet and evidence contract.
    # Pin the reader too, so a subsequent release needs a fresh decision.
    release = meta["version"]
    compatible = release == VERSION or (VERSION == "0.6.0" and release in ("0.5.3", "0.5.4", "0.5.5", "0.5.6", "0.5.7"))
    if (cfg.get("version") != VERSION or not compatible
            or cfg.get("weekly") is not True or cfg.get("astra") is not True
            or (review.settings_digest(cfg) if release == VERSION else
                review.digest(dict(cfg, version=release))) != meta["settings"]
            or Path(cfg["skill"]) != Path(__file__).resolve().parent
            or a.state != private/"history" or a.project != Path(cfg["project"])
            or (private/"DUR").exists() or (Path(cfg["auto_dir"])/"DUR").exists()
            or path.name != "packet.json" or path.parent.parent != private):
        raise PermissionError("Automation permission or scope changed")
    status = load(path.with_name("status.json"))
    due = date.fromisoformat(status["scheduled_for"]).isoformat()
    counts = status["counts"]
    if (status["status"] != "ok" or status["mode"] != "weekly"
            or status["version"] != release or path.parent.name != "weekly-" + due
            or status["start"] != meta["at"] or status["period_end"] != due
            or counts["selected_messages"] != len(meta["messages"])
            or counts["selected_notes"] != len(meta["notes"])
            or not isinstance(counts["packet_sha256"], str)
            or load(path, expected=counts["packet_sha256"]) != packet):
        raise ValueError("Uncommitted or changed packet")
    validator = _adapter(cfg)
    validator.CHOSEN = True
    if release == VERSION:
        # The packet keeps the scope its notes were chosen under. That scope must still be granted.
        validator.EXPANDED = meta.get("expanded_astra") is True
        if validator.EXPANDED and cfg.get("expanded_astra") is not True:
            raise PermissionError("Automation permission or scope changed")
    return review.bind_automatic(view,packet,validator,weekly._directory(cfg["vault"]),
                                 weekly._directory(cfg["state"]),private)


def summary(entry):
    return {k:v for k,v in entry.items() if k not in
            ("messages","rejected","accepted","pending","pending_sources","decisions")} | {
        k:(len(entry[k]) if isinstance(entry[k],list) else entry[k])
        for k in ("messages","rejected","accepted","pending","decisions") if k in entry}


def run(a):
    if not a.enable:
        raise PermissionError
    if ozet._motor_yeri()[1] is not None and not ozet.tam_suzgec():
        raise PermissionError("Incomplete installed filter")
    op = a.command
    if op == "projects":
        return ozet.listele()
    if op == "inventory":
        data = load(a.input)
        with _content(a.input):
            return review.task_audit.inventory(review.safe_notes(data))
    if op == "research":
        end = date.fromisoformat(a.as_of)
        return dict(period_start=end.replace(day=1).isoformat(), period_end=end.isoformat(),
                    engine="0.3.0", metrics=strategy._trial(a.trial_home,end.replace(day=1),end))
    if op == "monthly":
        data = load(a.input)
        if bool(a.state) != bool(a.project):
            raise ValueError("Missing project or state")
        if a.project:
            if "weeks" in data:
                raise ValueError("Use one source for history")
            data["weeks"] = weekly.history(a.project,a.state,enabled=True)
        try:
            strategy._day(a.as_of)
        except ValueError as exc:
            raise ozet.DosyaHatasi("--as-of değeri geçerli bir gün değil. YYYY-MM-DD biçiminde verin.") from exc
        with _content(a.input):
            report = strategy.build_report(data,as_of=a.as_of,trial_home=a.trial_home,enabled=True)
        return report if a.json else strategy.render(report)
    if op == "history":
        rows = weekly.history(a.project,a.state,enabled=True)
        if not a.show_local:
            return [summary(w) for w in rows]
        shown = _shown(a)
        return [dict(w, decisions=_printable(w["decisions"], shown)) for w in rows]
    opts = dict(enabled=True,allow_large=a.allow_large)
    if op == "preview":
        view = weekly.preview(a.project,a.state,**opts)
        if not a.show_local:
            return summary(view)
        shown = _shown(a)
        return dict(view, **{key: _printable(view[key], shown) for key in ("rejected","accepted","pending")})
    packet = load(a.input)
    if "automation" in packet:
        # The packet holds only what fitted into the prompt. It may reach back over a week without a report.
        opts.update(allow_large=True, since=packet["automation"].get("since"))
        cutoff = _scanned(a,packet["automation"]["at"])
        def validate(snapshot):
            return _automatic(a,packet,snapshot)
        live = weekly.preview(a.project,a.state,now=cutoff,**opts)
        view = validate(live)
        opts.update(reviewed_at=cutoff,validate_selection=validate)
    else:
        # Legacy automation did not retain enough data for a safe close.
        if a.input.name.lower() == "packet.json" and (
                a.input.parent.name.lower().startswith("weekly-") or a.input.with_name("status.json").exists()):
            raise ValueError("Review legacy evidence manually")
        # A review held in the reviewed project adds the proposal and the user's answer to the same transcripts.
        # They wait for the next review. A packet without the time of its preview is compared with everything up to now.
        cutoff = _scanned(a,packet["at"]) if "at" in packet else None
        live = view = weekly.preview(a.project,a.state,now=cutoff,**opts)
        if cutoff is not None:
            opts.update(reviewed_at=cutoff,validate_selection=lambda snapshot: snapshot)
    shown = _shown(a) if view["pending"] else lambda item: True
    with _content(a.input):
        result, rows, notes = review.prepare(view,packet,shown)
    if op == "review":
        return result
    if op != "close" or not a.confirm:
        raise PermissionError
    answers = load(a.answers)
    with _content(a.answers):
        decisions = review.decisions_for(result,rows,answers)
    return summary(weekly.close(a.project,a.state,live["batch"],decisions,
                                confirmed=True,note_ids=notes,**opts))


if __name__ == "__main__":
    ozet.komut_cikisi()
    try:
        data = run(parse())
        print(data if isinstance(data,str) else json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2))
    except (ImportError,LookupError,ValueError,TypeError,AttributeError,OSError,sqlite3.Error,RecursionError,OverflowError,
            ozet.Hata) as exc:
        # Untrusted paths, exception messages, payloads and decision text never land in a traceback.
        # Only our own sentence about a broken file is shown: its path, what is wrong and the next step.
        if isinstance(exc, ozet.DosyaHatasi):
            raise SystemExit(f"İşlem tamamlanamadı. {exc}")
        print("Bu paket hazırlandıktan sonra projede bir inceleme kapatıldı. Paket artık kapatılamaz. "
              "Karar verilmemiş iletiler, eski paket önce kapatıldıysa sonraki incelemede yeniden gelir."
              if isinstance(exc, Superseded) else
              "İşlem tamamlanamadı. Kapsamı, izinleri, dosya biçimini, kanıtları ve güncel inceleme kimliğini kontrol edin.",
              type(exc).__name__, file=sys.stderr)
        sys.exit(1)
