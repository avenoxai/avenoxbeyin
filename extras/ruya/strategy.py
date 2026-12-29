"""Local monthly Rüya review. No model, transcript, vault scan or automatic write.

Use monthly-example.json with as_of='2026-12-16'. Goals and events are selected,
sanitized evidence supplied by the reviewer. The reviewer must check citations,
relation keys, the knowledge search and gaps before accepting any suggestion.
All dates describe calendar days in tz, the host's local time when tz is None. At equal dates input order is authoritative.
weeks may be the concatenated results of weekly.history() for selected projects.
"""
from __future__ import annotations

import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path

if __package__:
    from . import weekly
else:
    import weekly

QUESTION = "Önümüzdeki ay tek bir şeyi değiştirecek olsak, hangisi en çok fark yaratır ve neden?"
KINDS = {"progress", "defer", "done", "reopen", "correction", "error", "success", "problem", "lesson"}
ANSWERS = {"uygula": "accept", "düzenle": "edit", "duzenle": "edit", "reddet": "reject", "beklet": "defer"}
# This rejects common mistakes. Only use a pre-screened local evidence sheet.
UNSAFE = re.compile(r"[<>\x00-\x1f\x60\\\[\]\u0085\u2028\u2029]")


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 400 or UNSAFE.search(value):
        raise ValueError("Eksik ya da uygun olmayan metin. Yalnız ayıklanmış kısa kanıt girin.")
    if weekly._mask(value) != value.strip():
        raise ValueError("Metin gizlilik veya biçim denetiminden geçmedi.")
    return value.strip()


def _key(value):
    if not re.fullmatch(r"[\w-]{1,80}", _text(value)):
        raise ValueError("Kısa takma kimlik gerekiyor.")
    return value.strip()


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        raise ValueError("Tarih YYYY-MM-DD olmalı.")
    return date.fromisoformat(value)


def _source(value):
    value = _text(value)
    if (not re.fullmatch(r"[^:#]+\.md(?:#L[1-9]\d*)?", value)
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("Kaynak, kasa içinde göreli bir Markdown yolu olmalı.")
    return value


def _proof(row):
    return f"{_source(row['source'])} · {row['date']}"


def _evidence_source(row):
    # The date is the last field. The note name may itself contain a middle dot.
    return row["ref"].rpartition(" · ")[0]


def _index(rows):
    result = {}
    for row in rows:
        key = _key(row["id"])
        if key in result:
            raise ValueError("Kimlik tekrarı.")
        result[key] = row
    return result


def _rates(answers, refs, **other):
    counts = Counter(choice for choice, _ in answers)
    final = counts["accept"] + counts["reject"]
    return dict(accept=counts["accept"], reject=counts["reject"], defer=counts["defer"],
                edit=counts["edit"], final=final, refs=sorted(set(refs)),
                reject_with_reason=sum(1 for choice, why in answers if choice == "reject" and why),
                accept_pct=round(100 * counts["accept"] / final, 1) if final else None,
                reject_pct=round(100 * counts["reject"] / final, 1) if final else None, **other)


def _weeks(weeks, start, end, tz=None):
    # Never return topic, source IDs, rejection text, project names or transcripts.
    answers, seen, refs, older = {}, set(), [], {}
    for week in weeks:
        stamp = datetime.fromisoformat(week["closed_at"])
        if stamp.tzinfo is None:
            raise ValueError("Haftalık kapanışın saat dilimi eksik.")
        local_day = stamp.astimezone(tz).date()
        if local_day > end:
            continue
        project = week["project"]
        batch = (project, week["batch"])
        if batch in seen:
            raise ValueError("Aynı hafta kaydı iki kez verilmiş.")
        seen.add(batch)
        if local_day >= start:
            refs.append(f"weekly.history · {local_day}")
        for item in week["decisions"]:
            choice = item["decision"]
            if choice not in ("accept", "reject", "defer"):
                raise ValueError("Haftalık karar türü.")
            key = (project, weekly._topic(item["topic"]))
            if not key[1]:
                raise ValueError("Haftalık konu eksik.")
            if local_day < start:
                if key not in older or stamp > older[key][0]:
                    older[key] = (stamp, choice)
                continue
            if key not in answers or stamp > answers[key][0]:
                answers[key] = (stamp, choice, bool((item.get("reason") or "").strip()))
            elif stamp == answers[key][0] and choice != answers[key][1]:
                raise ValueError("Çelişkili hafta kararı.")
    closed = len(refs)
    carry = [stamp for key, (stamp, choice) in older.items() if key not in answers and choice == "defer"]
    refs.extend(f"weekly.history · {stamp.astimezone(tz).date()}" for stamp in carry)
    return _rates([v[1:] for v in answers.values()], refs, batches=closed, pending_earlier=len(carry))


TRIAL_STEP = "Veritabanını yedeğinden geri yükleyin."


def _trial(home, start, end, tz=None):
    """Read scalar answer metadata only. No card body, user text or queue operations."""
    try:
        path = weekly._directory(Path(home).absolute()) / "trial.db"
    except (OSError, ValueError) as exc:
        raise weekly.ozet.DosyaHatasi(f"Deney klasörü {Path(home).absolute()} yok, bağlantılı ya da açılamıyor. "
                                      "Deneyin gerçek klasörünü verin.") from exc
    if path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path or path.stat().st_nlink > 1:
        raise weekly.ozet.DosyaHatasi(f"{path} geçersiz deney yolu, {weekly.ozet.dosya_nedeni(path)}. {TRIAL_STEP}")
    try:
        return _trial_metrics(path, start, end, tz)
    except sqlite3.Error as exc:
        if "locked" in str(exc):
            raise weekly.ozet.DosyaHatasi(f"{path} başka bir işlem tarafından kullanılıyor. Biraz sonra yeniden deneyin.") from exc
        if "unable to open" in str(exc) or "readonly" in str(exc) or not os.access(path, os.R_OK):
            raise weekly.ozet.DosyaHatasi(f"{path} açılamıyor. Dosyanın ve klasörünün iznini düzeltin.") from exc
        reason = ("bozuk" if "not a database" in str(exc) or "malformed" in str(exc)
                  else "beklenen biçimde bir deney veritabanı değil")
        raise weekly.ozet.DosyaHatasi(f"{path} {reason}. {TRIAL_STEP}") from exc
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        if isinstance(exc, weekly.ozet.DosyaHatasi):
            raise
        raise weekly.ozet.DosyaHatasi(f"{path} içindeki deney kaydı okunamadı. {TRIAL_STEP}") from exc


def _trial_metrics(path, start, end, tz):
    lo = datetime.combine(start, time.min, tz).timestamp()
    hi = datetime.combine(end + timedelta(days=1), time.min, tz).timestamp()
    answers, outcomes, refs = {}, {}, []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if db.execute("SELECT v FROM meta WHERE k='version'").fetchone() != ('"0.3.0"',):
            raise weekly.ozet.DosyaHatasi(f"{path} beklenmeyen bir deney sürümünden. Rüya paketini güncelleyin.")
        total = db.execute("SELECT COUNT(*) FROM cards WHERE created>=? AND created<?", (lo, hi)).fetchone()[0]
        for stamp, key, choice, reason in db.execute("""
                SELECT at, json_extract(data,'$.id'), json_extract(data,'$.choice'),
                       length(trim(json_extract(data,'$.note'))) > 0
                FROM delivery_log WHERE kind='answer' AND at>=? AND at<? ORDER BY at,rowid
                """, (lo, hi)):
            if not re.fullmatch(r"[a-f0-9]{16}", str(key)) or choice not in ANSWERS:
                raise weekly.ozet.DosyaHatasi(f"{path} içindeki deney karar kaydı doğrulanamadı. {TRIAL_STEP}")
            answers[key] = (ANSWERS[choice], bool(reason))
            refs.append(f"trial.db/delivery_log · {datetime.fromtimestamp(stamp, tz).date()}")
        for stamp, key, choice in db.execute("""
                SELECT at, json_extract(data,'$.id'), json_extract(data,'$.choice')
                FROM delivery_log WHERE kind='outcome' AND at>=? AND at<? ORDER BY at,rowid
                """, (lo, hi)):
            if choice in ("faydali", "gereksiz", "yanlis", "belirsiz"):
                outcomes[key] = choice
                refs.append(f"trial.db/delivery_log · {datetime.fromtimestamp(stamp, tz).date()}")
    refs.append(f"trial.db/cards · {start} / {end}")
    return _rates(list(answers.values()), refs, created=total, outcomes=dict(Counter(outcomes.values())))


def build_report(data, *, as_of=None, trial_home=None, enabled=False, tz=None):
    """Explicit opt-in. The current calendar month through as_of, including both dates."""
    if enabled is not True:
        raise PermissionError("Stratejik Rüya isteğe bağlıdır.")
    if (not isinstance(data, dict) or set(data) - {"goals", "events", "patterns", "weeks"}
            or any(not isinstance(rows, list) for rows in data.values())):
        raise ValueError("Yalnız goals, events, patterns, weeks alanları işlenir.")
    end = datetime.now(tz).date() if as_of is None else _day(as_of)
    start = end.replace(day=1)
    goals, patterns = _index(data.get("goals", [])), _index(data.get("patterns", []))
    by_goal = {key: [] for key in goals}
    for event in data.get("events", []):
        goal = _key(event["goal"])
        if goal not in goals or event["kind"] not in KINDS:
            raise ValueError("Tanınmayan hedef veya olay.")
        when = _day(event["date"])
        if when < _day(goals[goal]["date"]):
            raise ValueError("Olay, hedef başlangıcından önce.")
        if when <= end:
            by_goal[goal].append((when, event))

    uncertain, trajectory, stalled, links, lessons, signals = [], [], [], [], [], []
    groups = {}
    for key, goal in goals.items():
        began = _day(goal["date"])
        if began > end:
            continue
        project = _key(goal["project"])
        target = _text(goal["target"])
        if not goal.get("source"):
            uncertain.append(f"{key} için hedef kaynağı eksik.")
            continue
        origin = _proof(goal)
        last, last_ref, closed = began, origin, False
        progress, delays, unresolved = [], [], False
        for when, event in sorted(by_goal[key], key=lambda x: x[0]):
            kind = event["kind"]
            if not event.get("source") or not event.get("fact"):
                if kind in ("done", "progress", "reopen"):
                    unresolved = True
                uncertain.append(f"{key} · {when} · {kind} için dayanak eksik.")
                continue
            proof = _proof(event)
            fact = _text(event["fact"])
            if kind in ("progress", "reopen", "done"):
                if closed and kind == "progress":
                    raise ValueError("Kapanmış hedefi önce yeniden açın.")
                last, last_ref, closed = when, proof, kind == "done"
                unresolved = False
                delays.clear()
                if when >= start:
                    progress.append(dict(fact=fact, ref=proof))
            elif kind == "defer" and not closed:
                delays.append(proof)
            if when < start:
                continue
            observation = dict(project=project, fact=fact, ref=proof, kind=kind)
            if kind in ("correction", "error", "success"):
                signals.append(observation)
            if event.get("pattern") and not project.startswith("r_"):
                groups.setdefault(_key(event["pattern"]), []).append(observation)
            if kind == "lesson" and event.get("knowledge_match") is not True:
                if (event.get("knowledge_match") is not False or not event.get("checked_at")
                        or not when <= _day(event["checked_at"]) <= end
                        or not event.get("checked_source") or not event.get("target")):
                    uncertain.append(f"{proof} · Öğrenimin arama kanıtı veya hedefi eksik.")
                    continue
                dest = _source(event["target"])
                index = _source(event["checked_source"])
                if not (dest.startswith("knowledge/") and index.startswith("knowledge/")) or "#" in dest:
                    raise ValueError("Öğrenim hedefi ve arama kaydı knowledge altında olmalı.")
                lessons.append(dict(fact=fact, target=dest, ref=proof, date=event["date"],
                                    check=f"{index} · {event['checked_at']}"))

        if closed and last < start and not unresolved:
            continue
        gap = ("Son durum belirsiz." if unresolved else
               "Kapanış kayıtlı." if closed else
               "İlerleme kayıtlı, tamamlanma doğrulanmadı." if progress else
               "Bu ay ilerleme kanıtı yok.")
        trajectory.append(dict(id=key, project=project, target=target, ref=origin, progress=progress, gap=gap))
        idle = (end - last).days
        if not unresolved and not closed and (idle > 14 or delays):
            stalled.append(dict(id=key, days=idle, frozen=idle > 14, deferrals=len(delays),
                                ref=last_ref, delays=delays))

    for key, rows in groups.items():
        if len({r["project"] for r in rows}) < 2:
            continue
        relation = patterns.get(key, {}).get("relation")
        if not relation or len({_evidence_source(r) for r in rows}) < 2:
            uncertain.append(f"{key} · Ayrı proje kaynakları veya ortak neden eksik.")
            continue
        links.append(dict(id=key, relation=_text(relation), evidence=rows))

    weeks = _weeks(data.get("weeks", []), start, end, tz)
    trial = _trial(trial_home, start, end, tz) if trial_home is not None else None
    metrics = dict(weekly=weeks, trial=trial)
    signals.sort(key=lambda r: r["ref"][-10:])
    answer = _recommend(metrics, signals, stalled, links)
    selected = {}
    for item in sorted(lessons, key=lambda x: x["date"], reverse=True):
        selected.setdefault(item["fact"].casefold(), item)
    return dict(start=start.isoformat(), end=end.isoformat(), trajectory=trajectory, stalled=stalled,
                patterns=links, memory=dict(metrics=metrics, signals=signals, question=QUESTION, answer=answer),
                lessons=list(selected.values())[:5], omitted_lessons=max(0, len(selected)-5),
                uncertain=uncertain)

def _recommend(metrics, signals, stalled, links):
    for link in links:
        errors = [r for r in link["evidence"] if r["kind"] in ("error", "correction", "problem")]
        # A distinct source for a success in this pattern cannot corroborate a problem.
        if not errors:
            continue
        first = errors[0]
        other = next((r for r in errors if r["project"] != first["project"]), None)
        if other is None:
            continue
        # If these two share a source, any different source can pair with at least one.
        for left in (first, other):
            for right in errors:
                if left["project"] != right["project"] and _evidence_source(left) != _evidence_source(right):
                    return ("İki projede tekrarlanan sorun için sonraki işte ortak bir ön kontrol deneyelim. "
                            + link["relation"] + " · " + left["ref"] + " / " + right["ref"])
    for series in metrics.values():
        if series and series["reject"] > series["reject_with_reason"]:
            return ("Retlerin bir bölümü gerekçesiz. Sonraki incelemede tekrarları ayırmak için "
                    "kısa bir ret nedeni soralım. " + " / ".join(series["refs"]))
    if stalled:
        item = max(stalled, key=lambda x: (x["deferrals"], x["days"]))
        return (f"{item['id']} için sıradaki somut adımı doğrulayalım. "
                f"{item['days']} gündür yeni ilerleme kaydı yok, {item['deferrals']} erteleme. "
                + item["ref"])
    if signals:
        item = signals[-1]
        return f"Bu örneğin tekrarlanıp tekrarlanmadığını gelecek ay ölçelim. {item['fact']} · {item['ref']}"
    return "Tek bir değişikliği önceliklendirmek için yeterli kanıt yok."


def _metric_line(name, row):
    if row is None:
        return f"- {name} kapsam dışı."
    base = (f"{row['batches']} kapanış, önceki dönemden bekleyen {row['pending_earlier']}"
            if "batches" in row else f"{row['created']} yeni kart")
    rates = (f"%{row['accept_pct']:g} kabul, %{row['reject_pct']:g} ret" if row["final"]
             else "Nihai karar yok, oran hesaplanmadı")
    return (f"- {name} · {base} · {row['accept']} kabul, {row['reject']} ret "
            f"({row['reject_with_reason']} gerekçeli), {row['defer']} erteleme, {row['edit']} düzenleme. "
            f"{rates}. " + " / ".join(row["refs"])).rstrip()


def render(report):
    """Markdown for a local, manual review only. No generated commands, links or writes."""
    out = [f"# Stratejik Rüya · {report['start']} / {report['end']}", "",
           "Yalnız seçilmiş kayıtlar. Kaynakları ve kapsamı karardan önce doğrulayın.",
           "İlerleme kaydı eksikliği tek başına hareketsizliği kanıtlamaz.", ""]
    def section(title, rows):
        if out[-1]:
            out.append("")
        out.extend(["## " + title, ""])
        if not rows:
            out.append("Seçilen kayıtlarda yeterli dayanak yok.")

    section("Hedef ve gidişat", report["trajectory"])
    for goal in report["trajectory"]:
        out.append(f"- {goal['project']} · {goal['id']} · {goal['target']} · {goal['ref']} · {goal['gap']}")
        out.extend(f"  - {p['fact']} · {p['ref']}" for p in goal["progress"])
    section("Ertelenen kararlar ve donmuş işler", report["stalled"])
    for item in report["stalled"]:
        flag = "14 günü aşmış" if item["frozen"] else "ertelenmiş"
        out.append(f"- {item['id']} · {flag} · son ilerleme veya başlangıç {item['days']} gün önce "
                   f"· ardından {item['deferrals']} erteleme · " + " / ".join([item["ref"]] + item["delays"]))
    section("Projeler arası örüntü", report["patterns"])
    for link in report["patterns"]:
        out.append("- " + link["relation"])
        out.extend(f"  - {r['project']} · {r['fact']} · {r['ref']}" for r in link["evidence"])
    memory = report["memory"]
    section("Hafıza sistemi nasıl iyileşir", memory)
    out.append("Oranlar yalnız kabul ve ret üzerinden. Dönemde proje ve konu ya da kart başına son karar sayıldı.")
    out.append("Kabul uygulama veya fayda kanıtı sayılmaz.")
    out.append(_metric_line("Haftalık", memory["metrics"]["weekly"]))
    out.append(_metric_line("Araştırma", memory["metrics"]["trial"]))
    if memory["metrics"]["trial"] is not None:
        outcomes = memory["metrics"]["trial"]["outcomes"]
        out.append("- Son fayda bildirimleri · " + (" · ".join(
            f"{label} {outcomes[key]}" for key, label in
            [("faydali", "faydalı"), ("gereksiz", "gereksiz"), ("yanlis", "yanlış"), ("belirsiz", "belirsiz")]
            if key in outcomes) or "henüz bildirim yok"))
    names = {"correction":"Düzeltme", "error":"Hata", "success":"Başarı"}
    for r in memory["signals"]:
        out.append(f"- {names[r['kind']]} · {r['fact']} · {r['ref']}")
    out.extend(["", memory["question"], "", memory["answer"], "", "Kullanıcının yanıtı", "", "…", ""])
    section("Öğrenimler", report["lessons"])
    for lesson in report["lessons"]:
        out.append(f"- {lesson['fact']} · {lesson['ref']} · hedef {lesson['target']} · tarama {lesson['check']}")
    if report["omitted_lessons"]:
        out.append(f"İlk beşe girmeyen aday sayısı {report['omitted_lessons']}.")
    if report["uncertain"]:
        out.extend(["", "## Emin değilim", ""])
        out.extend("- " + s for s in report["uncertain"])
    return "\n".join(out).rstrip() + "\n"
