"""Private Obsidian views. Optional offline comparisons, no deliveries or approvals."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys

import delivery
from ruya_settings import VERSION as RELEASE, allowed, cleared
import ozet
import review
import weekly

ROOT = "🌙 860-Ruya"
TITLES = ("Rüya Merkezi", "Bekleyen Öneriler", "Kabul Edilenler", "Reddedilenler",
          "Haftalık İncelemeler", "Stratejik Rüyalar", "Performans")
HOME, PENDING, ACCEPT, REJECT, WEEK, MONTH, PERF = TITLES
START = "<!-- ruya:center:start -->"
END = "<!-- ruya:center:end -->"
UNKNOWN = "ölçülmedi"
HIDDEN = "dayanağı paylaşılamıyor veya doğrulanamıyor, metin gizli"
# Test harnesses can select the real V3 code inside a synthetic vault.
_ENGINE = None
STATUS = {"ok": "tamamlandı", "running": "sürüyor", "blocked": "engellendi",
          "failed": "başarısız", "error": "başarısız", "stopped": "durduruldu"}
OUTCOMES = {"faydali": "faydalı", "gereksiz": "gereksiz", "yanlis": "yanlış", "belirsiz": "belirsiz",
            "uygulandi": "uygulandı", "degisti": "değişti", "karsi_ornek": "karşı örnek"}


def _plain_file(path):
    try:
        meta = path.lstat()
        return (stat.S_ISREG(meta.st_mode) and not getattr(meta, "st_reparse_tag", 0)
                and meta.st_nlink == 1 and path.resolve(strict=True) == path)
    except OSError:
        return False


def _load(path, *, digest=None):
    if not _plain_file(path) or path.stat().st_size > 8_000_000:
        raise ValueError("Unsafe metadata")
    raw = path.read_bytes()
    if digest is not None and digest != sha256(raw).hexdigest():
        raise ValueError("Changed packet")
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Invalid metadata")
    return data


def _label(value, limit=120):
    # Do not copy report text, evidence, assistant content, links or markdown.
    if not value or not isinstance(value, str) or len(value) > 3200 or not ozet.tam_suzgec():
        return "ayrıntı gizli"
    text = " ".join(value.split())
    if (weekly._mask(text) != text or re.search(r"[\[\]<>]|://|(?i:\b(?:www\.|"
            r"banka hesabı|maaş|hesap numarası|adresim|telefonum|kimlik numarası))", text)):
        return "ayrıntı gizli"
    safe = " ".join(re.sub(r"[^\w .,()'’%+?/-]", " ", text).replace("_", " ").split())
    return (safe[:limit] + "…" if len(safe) > limit else safe) or "ayrıntı gizli"


def _num(value):
    return value if type(value) is int and value >= 0 else UNKNOWN


def rate(a, b):
    if _num(a) == UNKNOWN or _num(b) == UNKNOWN or not b or a > b:
        return "ölçülemedi"
    return f"{a}/{b} (%{100*a/b:.1f})".replace(".", ",")


def _tokens(rows):
    parts = []
    for field, label in [("input_tokens", "girdi"), ("cached_input_tokens", "önbellekten"),
                         ("output_tokens", "çıktı")]:
        values = [_num(row.get(field)) for row in rows]
        if rows and UNKNOWN not in values:
            parts.append(f"{label} {sum(values)}")
    return ", ".join(parts) or UNKNOWN


def _jev(data):
    def n(k):
        return _num(data.get(k))

    state = {"disabled": "kapalı", "empty": "uygun ileti yok", "partial": "kısmi",
             "ok": "tamamlandı", "stopped": "durduruldu", "unavailable": "sonuç alınamadı"}
    label = state.get(data.get("status"), "bilinmiyor")
    reports = data.get("usage_reports")
    usage = {field: value for field, value in (data.get("usage") or {}).items()
             if isinstance(reports, dict) and reports.get(field) == n("requests")}
    caught, missed = n("caught"), n("missed")
    comparable = caught + missed if UNKNOWN not in (caught, missed) else None
    return (f"{label} · uygun {n('eligible')} · denenen {n('attempted')} · puanlanan {n('scored')} · "
            f"başarısız {n('failed')} · işaretlenen {n('flagged')} · istek {n('requests')}\n"
            f"  - Tek başına sınıra sığmayan {n('oversize')} · Astra kullanıcı dayanağı {n('astra')} · yakalanan {caught} · kaçan {missed} · "
            f"ölçülemeyen {n('unmeasured')}\n"
            f"  - Kapsama {rate(n('scored'), n('eligible'))} · "
            f"işaretleme {rate(n('flagged'), n('scored'))} · yakalama {rate(caught, comparable)}\n"
            f"  - Jev tokenları · {_tokens([usage])}")


def _link(title):
    return f"[[{ROOT}/{title}|{title}]]"


def _report(path, label):
    if _plain_file(path):
        return f"[{label}]({path.as_uri()})"
    return "Rapor erişilemiyor"


WITHDRAWN = "Rapor gizlilik nedeniyle geri çekildi.\n".encode("utf8")


def withdraw(folder, expected):
    """Replace one confirmed copy in its own handle; never follow a swapped path to write."""
    weekly._directory(folder)
    status = _load(folder / "status.json")
    report = folder / "REPORT.md"
    if (not re.fullmatch(r"(weekly|monthly)-\d{4}-\d{2}-\d{2}", folder.name)
            or folder.name != f"{status['mode']}-{status['scheduled_for']}" or status["status"] != "ok"
            or not _plain_file(report) or report.stat().st_size > 8_000_000):
        raise ValueError("Unsafe report")
    with report.open("r+b") as stream:
        if (sha256(stream.read()).hexdigest() != expected or not _plain_file(report)
                or not os.path.samestat(os.fstat(stream.fileno()), report.lstat())):
            raise ValueError("Changed report")
        stream.seek(0)
        stream.write(WITHDRAWN)
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())


def _confirmed_private(survey, refs, text):
    # An incomplete scan or a missing reference can hide a link, never erase a report.
    return bool(survey and survey.gate is not None and (
        any(isinstance(ref, dict) and ref.get("path") in survey.private for ref in refs)
        or survey.exclusions.copied(text.splitlines())))


def _review_link(folder, label, counts, shown):
    """Check old reports against live note permissions without editing the report or its decisions."""
    report = folder / "REPORT.md"
    if not _plain_file(report):
        return "Rapor erişilemiyor"
    try:
        refs = _load(folder / "sources.json", digest=counts.get("sources_sha256"))["notes"]
        count = counts["selected_notes"]
        if (not isinstance(refs, dict) or type(count) is not int or not 0 <= count <= len(refs)
                or report.stat().st_size > 8_000_000):
            raise ValueError("Incomplete report evidence")
        raw = report.read_bytes()
        if "report_sha256" in counts or "sources_sha256" in counts:
            if not counts.get("sources_sha256") or counts.get("report_sha256") != sha256(raw).hexdigest():
                raise ValueError("Changed report")
        text = raw.decode("utf-8-sig")
        if raw != WITHDRAWN and shown(list(refs.values()), text):
            return _report(report, label)
        if counts.get("report_sha256") and _confirmed_private(shown.survey, refs.values(), text):
            shown.withdrawals.append((folder, counts, list(refs.values()), text))
    except (KeyError, OSError, ValueError, TypeError, RecursionError):
        pass
    return f"{label} · {HIDDEN}"


def _section(title, rows, empty="Kayıt yok."):
    return f"## {title}\n\n" + ("\n".join(f"- {line}" for line in rows) or empty)


def _clock(value):
    return value.strftime("%Y-%m-%d %H.%M")


def _next(now, mode, first):
    if first.get(mode) == date.max:
        return "Plan yok"
    day = now.date()
    if mode == "weekly":
        day += timedelta(days=6 - day.weekday())
        hour = time(12)
        if datetime.combine(day, hour, now.tzinfo) <= now:
            day += timedelta(days=7)
    else:
        day = day.replace(day=1)
        hour = time(12, 30)
        if datetime.combine(day, hour, now.tzinfo) <= now:
            day = (day + timedelta(days=32)).replace(day=1)
    return _clock(datetime.combine(max(day, first.get(mode, day)), hour, now.tzinfo))


def _shared_evidence(item):
    def evidence(ref):
        keys = ("path","source_hash","start","end","span")
        return tuple(ref[k] for k in keys) if all(ref.get(k) for k in keys) else None
    refs = item.get("refs", [])
    target = evidence(refs[0]) if refs and refs[0].get("role")=="Hedef" else None
    if not target:
        return set()
    return {(target, proof) for ref in refs[1:] if ref.get("role")=="Dayanak"
            and (proof := evidence(ref)) and proof[0]!=target[0]}


def _review_groups(entries):
    # Every member of a group must share one exact pair. Keep every action visible.
    groups = []
    for item,label in entries:
        pairs = _shared_evidence(item)
        for common,labels in groups:
            if common & pairs:
                common.intersection_update(pairs)
                labels.append(label)
                break
        else:
            groups.append((pairs,[label]))
    return [labels[0] if len(labels)==1 else
            "**Aynı hedef ve dayanak · Eylemleri ayrı incele**\n  - " + "\n  - ".join(labels)
            for _,labels in groups]


def _overlap_reason(item, hits, encoder):
    markers = ("artık","durdur","iptal","redded","istisna","yasak","geçersiz","değişti")
    found = [term for term in markers if any(term in line.casefold() for _,(_,line,_) in hits)]
    source = " / ".join(found[:3]) or "ortak başlık veya kaynak adı"
    reason = "overlap"
    if encoder is not None:
        try:
            from semantic_review import compare
            reason = compare(item, hits, encoder)
        except (OSError, RuntimeError, ValueError, ArithmeticError, TypeError):
            pass
    return f"{len(hits)} eşleşme · {source} · " + delivery._ruya3_labels()[reason]


class _Shown:
    """May stored words be on a page? Asks the live privacy decision, and can ask all of it again.

    refs are the places the words came from, None when that is unknown. Such words stay hidden.
    """
    def __init__(self, vault, state, *, expanded=False):
        self.where = vault, state, expanded
        self.asked, self.survey = [], None
        self.withdrawals = []

    def _survey(self):
        vault, state, expanded = self.where
        try:
            from corpus import Permissions
            return Permissions(vault, state, engine_root=_ENGINE).survey(expanded=expanded)
        except (ImportError, OSError, TypeError, ValueError, RecursionError, sqlite3.Error):
            return False

    def __call__(self, refs, *texts):
        if self.survey is None:
            self.survey = self._survey()
        answer = bool(self.survey) and self.survey.allows(refs, *texts)
        self.asked.append((refs, texts, answer))
        return answer

    def still(self):
        """Asked right before a page is written. The notes are read again."""
        survey = self._survey() if self.asked else None
        return all((bool(survey) and survey.allows(refs, *texts)) == answer for refs, texts, answer in self.asked)


def _research(vault, trial, now, rows, encoder=None, shown=None):
    db = trial / "trial.db"
    if not db.exists():
        return "Kayıt yok", "Plan yok"
    if not _plain_file(db):
        raise ValueError("Unsafe trial database")
    def stamp(t):
        return _clock(datetime.fromtimestamp(t, now.tzinfo))

    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)) as c:
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        meta = {k: json.loads(v) for k, v in c.execute(
            "SELECT k,v FROM meta WHERE k IN ('bind','version','start','end','mode','render_pending','interval_hours','continuous')")}
        if Path(meta["bind"][0]) != vault:
            raise ValueError("Wrong trial vault")
        start, end = meta["start"], meta["end"]
        # A window can outlive its first week only while the original opt-in is still active.
        if (meta.get("continuous") is True and meta.get("interval_hours") == 48
                and end - start == 604800 and allowed("continuous")):
            end = math.inf
        active = meta["mode"] == "live" and not (trial / "DUR").exists() and now.timestamp() < end
        period = meta.get("interval_hours", 12) * 3600
        next_time = start + max(0, math.floor((now.timestamp() - start) / period) + 1) * period
        upcoming = stamp(next_time) if active and next_time < end else "Plan yok"
        if not meta.get("render_pending") and (trial / "INCELEME.md").exists():
            rows["reports"].append(_report(trial / "INCELEME.md", "Araştırma kartlarını aç"))
        runs = c.execute("SELECT id,started,status,summary FROM runs ORDER BY started DESC")
        for run, started, state, summary in runs:
            data = json.loads(summary or "{}")
            usage = [json.loads(v) for (v,) in c.execute(
                "SELECT data FROM events WHERE run=? AND event='model'", (run,))]
            release = data.get("release", meta["version"])
            if not re.fullmatch(r"\d+\.\d+\.\d+", release):
                release = "?"
            counts = dict(c.execute("SELECT kind,count(*) FROM delivery_log WHERE kind IN ('quarantined','published') AND json_extract(data,'$.run')=? GROUP BY kind",(run,)))
            delivered = max(int(data.get("published") or 0), counts.get("published",0))
            held = counts.get("quarantined",0)
            rows["runs"].append(f"{stamp(started)} · {release} · {STATUS.get(state,'bilinmiyor')} · "
                                f"kart {delivered} · karantina olayı {held} · Jev istekleri {_num(data.get('jev'))} · "
                                f"puanlanan {_num(data.get('jev_scored'))} · Astra tokenları {_tokens(usage)}")
        shown = shown or _Shown(vault, meta["bind"][1])
        refs = {key: json.loads(raw).get("refs") or None for key, raw in c.execute("SELECT id,body FROM cards")}

        def words(key, text, limit=120):
            # An archived answer names no card, so nobody can say which notes its reason repeats.
            return _label(text, limit) if shown(refs.get(key), text or "") else HIDDEN
        reasons = {}
        for at, kind, raw in c.execute(
                "SELECT at,kind,data FROM delivery_log WHERE kind IN ('answer','outcome') ORDER BY at"):
            item = json.loads(raw)
            key = item["id"]
            if not re.fullmatch("[a-f0-9]{16}", key):
                continue
            note = words(key, item["note"], 220) if item.get("note") else "gerekçe kaydı yok"
            if kind == "answer":
                reasons[key] = f"{stamp(at)} · {note}"
            elif item.get("choice") in OUTCOMES:
                rows["outcomes"].insert(0, f"{stamp(at)} · {key} · {OUTCOMES[item['choice']]} · {note}")
        for at, raw in c.execute("SELECT at,data FROM delivery_log WHERE kind='feedback' ORDER BY at DESC"):
            entry = json.loads(raw)
            key = entry["id"]
            if not re.fullmatch("[a-f0-9]{16}", key):
                continue
            tag = {"reddet": "Ret", "not": "Not alındı", "test": "Yalnız deney",
                   "kosullu": "Koşullu kullanım", "kapsam": "Kapsam dışı"}.get(entry["choice"])
            origin = {"card": "Kart", "draft": "Taslak", "legacy": "Arşiv"}.get(entry["origin"])
            if origin and tag:
                section = REJECT if entry["choice"] == "reddet" else "closed"
                note = words(key, entry["note"], 220)
                rows[section].append(f"{stamp(at)} · {origin} {key} · {tag} · {note}")
        check = None
        entries = []
        for key, state, raw, snap, due in c.execute(
                "SELECT id,state,body,snapshot,due FROM cards ORDER BY created DESC,id"):
            if not re.fullmatch("[a-f0-9]{16}", key):
                continue
            if state == "closed":
                continue
            if state == "superseded":
                rows["old"].append(key)
                continue
            item = json.loads(raw)
            if state in ("ready", "small", "hold", "offered", "stale"):
                fresh = False
                if state != "stale" and active and not meta.get("render_pending"):
                    try:
                        if check is None:
                            check = delivery._ruya3_guard(c, vault, Path(meta["bind"][1]))
                        if item.get("refs") and hasattr(check, "inspect"):
                            detail = check.inspect(key, item, snap)
                            reason = detail["reason"]
                            if reason != "fresh":
                                group = detail.get("group")
                                suffix = " · " + group if group and re.fullmatch("[0-9a-f]{16}", group) else ""
                                section = "unverified" if reason in ("source","refusal","overflow") else "reviews"
                                if section == "reviews":
                                    suffix += " · " + words(key, item.get("title"))
                                message = delivery._ruya3_labels()[reason]
                                if section == "reviews":
                                    if reason == "overlap":
                                        local = len(entries)<12 and encoder and check.comparable(detail["hits"])
                                        message = _overlap_reason(item, detail["hits"], encoder if local else None)
                                    entries.append((item, key + suffix + " · " + message))
                                else:
                                    rows[section].append(key + " · " + message)
                                continue
                        fresh = bool(item.get("refs")) and check(item, snap)
                    except (OSError, ValueError, KeyError, IndexError, TypeError, sqlite3.Error):
                        pass
                if not fresh:
                    rows["unverified"].append(key + (" · ertelendi" if state == "hold" else " · yanıt yok"))
                    continue
            label = f"{key} · " + words(key, item.get("title"))
            if item.get("kind") == "conflict":
                label = "Hatırlatma · Plan çelişkisi · " + label
            reason = reasons.get(key, "gerekçe kaydı yok")
            if state == "accepted":
                rows[ACCEPT].append(f"{label} · {reason}")
            elif state == "rejected":
                rows[REJECT].append(f"{label} · {reason}")
            elif state in ("edited", "hold"):
                tag = "düzenleme talebi" if state == "edited" else "ertelendi"
                until = " · " + stamp(due) if due else ""
                rows["defer"].append(f"{label} · {tag}{until} · {reason}")
            elif state in ("ready", "small", "offered"):
                related = item.get("related","")
                if re.fullmatch("[a-f0-9]{16}", related):
                    label += f" · Önceki kararla ilişkili ({related}). Kanıtı ayrıca incele."
                rows[PENDING].append(label)
        rows["reviews"].extend(label for _,label in entries)
        rows["review_groups"].extend(_review_groups(entries))
        return (rows["runs"][0].split(" · kart")[0] if rows["runs"] else "Kayıt yok"), upcoming


def _history(project, private, now, rows, words):
    closed, latest = set(), {}
    state = private / "history"
    if not state.exists():
        return closed, latest
    for week in weekly.history(project, state, enabled=True):
        when = weekly._timestamp(week["closed_at"]).astimezone(now.tzinfo)
        closed.add(week["batch"])
        for d in week["decisions"]:
            key = weekly._topic(d["topic"])
            latest[key] = (when, d)
            if d["decision"] in ("accept", "reject"):
                group = "accepted" if d["decision"] == "accept" else "rejected"
                rows[group].insert(0, f"{_clock(when)} · {words(d)}")
    for key, (when, d) in latest.items():
        if d["decision"] == "defer":
            rows["held"].append(f"{_clock(when)} · {words(d)}")
    return closed, latest


def _chat_summary(scope, counts):
    status = scope.get("chat_status") or counts.get("chat_status")
    if not status:
        return "Sohbet kapsamı bilinmiyor"
    if status != "ok" or counts.get("chat_status") not in ("ok", None, ""):
        return "Sohbet kapsamı eksik"
    seen, used = _num(scope.get("messages_seen")), _num(counts.get("selected_messages"))
    if UNKNOWN in (seen, used) or used > seen:
        return "Sohbet kapsamı bilinmiyor"
    skipped = scope.get("skipped") or {}
    eligible = _num(scope.get("eligible_messages", seen))
    if eligible == UNKNOWN or not used <= eligible <= seen or not isinstance(skipped, dict):
        return "Sohbet kapsamı bilinmiyor"
    filtered = skipped.get("messages_filtered", 0)
    if _num(filtered) == UNKNOWN:
        return "Sohbet kapsamı bilinmiyor"
    reasons = [("Filtrelenen", seen - eligible + filtered),
               ("Gizlilik nedeniyle atlanan", scope.get("skipped_private", 0)),
               ("Atlanan bağlantı", scope.get("skipped_links", 0)),
               ("Geçersiz ileti", skipped.get("messages_invalid", 0)),
               ("Bütçe dışında", skipped.get("messages_budget", 0)),
               ("Yalnız asistan", skipped.get("messages_assistant_only", 0))]
    parts = [f"{label} {_num(value)}" for label, value in reasons if value]
    if parts or scope.get("chat_partial") or used < seen:
        parts.insert(0, "Sohbet kapsamı eksik")
    if seen:
        parts.insert(0, f"Seçilen ileti {used}/{seen}")
    return " · ".join(parts) or "İncelemeye uygun sohbet iletisi yok"


def _audit_summary(uncertain, total):
    if UNKNOWN in (_num(uncertain), _num(total)) or uncertain > total:
        return None
    return f"Belirsiz iş satırı {uncertain}/{total}" if total else "Denetlenecek iş satırı yok"


def _reports(private, project, now, rows, shown):
    known = review.provenance(private, weekly.reviewed(project, private / "history", enabled=True)
                              if (private / "history").exists() else (),
                              lambda path, digest: _load(path, digest=digest))

    def words(item, batch=None):
        texts = [item["topic"]] + ([] if batch else [item["reason"]])
        if not shown(review.places(item, known, batch), *texts):
            return HIDDEN
        return " · ".join(_label(text, limit) for text, limit in zip(texts, (120, 220)))
    closed, latest = _history(project, private, now, rows, words)
    seen = set()
    for folder in sorted(private.iterdir(), reverse=True) if private.exists() else ():
        match = re.fullmatch(r"(weekly|monthly)-(\d{4}-\d{2}-\d{2})", folder.name)
        if not match:
            continue
        mode, due = match.groups()
        date.fromisoformat(due)
        title = WEEK if mode == "weekly" else MONTH
        weekly._directory(folder)
        status = _load(folder / "status.json")
        if status["mode"] != mode or status["scheduled_for"] != due:
            raise ValueError("Wrong report period")
        started = weekly._timestamp(status["start"]).astimezone(now.tzinfo)
        state = status["status"]
        summary = f"{_clock(started)} · {STATUS.get(state, 'bilinmiyor')}"
        if not rows[title]:
            rows["last" + mode].append(summary)
        if state != "ok":
            rows[title].append(summary)
            continue
        fields = (("proposals", "öneri"), ("open", "açık iş"), ("uncertain", "belirsiz öneri")) if mode == "weekly" else (
            ("goals", "hedef"), ("stalled", "duraklama"), ("patterns", "örüntü"), ("lessons", "ders"))
        counts = status["counts"]
        info = " · ".join(f"{_num(counts.get(key))} {label}" for key, label in fields)
        label = ("Hafta" if mode == "weekly" else "Ay") + " · " + date.fromisoformat(status["period_end"]).isoformat()
        link = _review_link(folder, label, counts, shown)
        rows["reports"].append(link)
        rows[title].append(f"{link} · {info}")
        coverage = _load(folder / "coverage.json")
        version = status.get("version", "0.4.0")
        if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            version = "?"
        tag = f"{label} · {version}"
        rows["usage"].append(f"{tag} · Astra tokenları {_tokens(coverage['usage'])}")
        if mode == "monthly":
            continue
        scope = coverage.get("scope")
        if not isinstance(scope, dict):
            scope = {}
        rows[title][-1] += " · " + _chat_summary(scope, counts)
        audit_summary = _audit_summary(counts.get("audit_uncertain"), counts.get("audit_total"))
        if audit_summary:
            rows[title][-1] += " · " + audit_summary
        if data := scope.get("jev"):
            rows["jev"].append(f"{tag} · {_jev(data)}")
        packet = folder / "packet.json"
        if not _plain_file(packet):
            rows["no_packet"].append(f"{link} · karar paketine bağlanmadı.")
            continue
        try:
            digest = counts.get("packet_sha256") if "version" in status else None
            if "version" in status and (version == "?" or not digest):
                raise ValueError("Missing packet metadata")
            data = _load(packet, digest=digest)
            if not isinstance(data.get("batch"), str) or not isinstance(data.get("candidates"), list):
                raise ValueError("Incomplete packet")
        except (OSError, ValueError):
            rows["no_packet"].append(f"{link} · bu koşunun karar paketi doğrulanamadı.")
            continue
        # Older summaries count low-confidence proposals only. Recover the
        # task counts from the matching packet without copying evidence.
        audit = data.get("audit")
        if (not audit_summary and "version" in status and isinstance(audit, list)
                and all(isinstance(row, dict) and row.get("disposition") in
                        ("tracked", "closed", "parked", "missing", "uncertain") for row in audit)):
            uncertain = sum(row["disposition"] == "uncertain" for row in audit)
            rows[title][-1] += " · " + _audit_summary(uncertain, len(audit))
        if data["batch"] in closed:
            continue
        for item in data["candidates"]:
            key = weekly._topic(item["topic"])
            if key in seen or (key in latest and latest[key][0] >= started):
                continue
            if item["confidence"] != "low":
                seen.add(key)
                rows["candidates"].append(f"{link} · {words(item, data['batch'])}")


def render(*, vault, private, trial, project, now, first=None, encoder=None, state=None, shown=None):
    """Materialize private summaries in memory, with no note writes. shown collects what was asked."""
    if now.utcoffset() is None:
        raise ValueError("Time zone required")
    vault = weekly._directory(vault)
    if not isinstance(trial, Path) or not isinstance(private, Path):
        raise ValueError("Explicit report paths required")
    for root in (private, trial):
        weekly._directory(root, optional=True)
        if vault == root or vault in root.parents or root in vault.parents:
            raise ValueError("Use separate private report directories")
    rows = defaultdict(list)
    # A card comes from the narrow research scope. A weekly topic may come from what expanded_astra opened.
    cards, topics = shown or (_Shown(vault, state), _Shown(vault, state, expanded=True))
    last, upcoming = _research(vault, trial, now, rows, encoder, cards)
    _reports(private, project, now, rows, topics)
    closed = [f"**Gizlilik taraması tamamlanamadı** · Okunamayan yer: {_label(part.survey.unread)}. "
              "Okunana kadar hiçbir not paylaşılmaz, kart ve konu metinleri gizli kalır."
              for part in (cards, topics) if part.survey and part.survey.unread][:1]
    clock_rows = [f"| Araştırma | {last} | {upcoming} |"]
    for mode, name in (("weekly", "Haftalık"), ("monthly", "Stratejik")):
        last = next(iter(rows["last" + mode]), "Kayıt yok")
        due = "Durduruldu" if (private / "DUR").exists() else _next(now, mode, first or {})
        clock_rows.append(f"| {name} | {last} | {due} |")

    def group(title, key, empty="Kayıt yok."):
        return _section(title, rows[key], empty)

    pending = (f"**{len(rows[PENDING])}** güncel araştırma kartı · "
               f"**{len(rows['unverified'])}** kaynak kontrolü bekleyen kart · "
               f"**{len(rows['reviews'])}** karar ve kapsam incelemesi · "
               f"**{len(rows['candidates'])}** haftalık inceleme adayı · "
               f"**{len(rows['defer']) + len(rows['held'])}** erteleme veya düzenleme")
    verdicts = (f"{len(rows[ACCEPT]) + len(rows['accepted'])} kabul · "
                f"{len(rows[REJECT]) + len(rows['rejected'])} ret · "
                f"{len(rows['outcomes'])} sonuç bildirimi")
    freshness = (f"{len(rows['closed'])} öneri uygulama onayı verilmeden kapandı. Ayrıntılar Performans sayfasında."
                 + (" Kaynak kontrolü bekleyen kartlar silinmedi. Yeniden doğrulamadan uygulanamaz."
                    if rows["unverified"] else ""))
    policy = "Karar kaydı kaynak değişikliği anlamına gelmez. Uygulama ve fayda bildirimleri ayrı tutulur."
    pages = {
        HOME: ["**Rüya " + RELEASE + "** · Yüklü sürüm", " · ".join(map(_link, TITLES[1:4])), " · ".join(map(_link, TITLES[4:])),
               *closed, pending + "\n\n" + verdicts, freshness,
               "## Çalışma takvimi\n\n| Akış | Son başlangıç | Sonraki plan |\n| --- | --- | --- |\n"
               + "\n".join(clock_rows) + "\n\nPlan saatleri yerel saatle gösterilir. Zamanlayıcının çalıştığını doğrulamaz.",
               group("Özel raporları aç", "reports", empty="Henüz tamamlanmış rapor yok."), policy],
        PENDING: [pending, group("Araştırma", PENDING), freshness,
                  group("Karar ve kapsam incelemesi", "review_groups"),
                  group("Yeniden doğrulanacak kartlar", "unverified"),
                  group("Erteleme ve düzenleme", "defer"),
                  group("Haftalık raporda karar bekleyenler", "candidates"),
                  "Haftalık adaylar rapor tarihindeki önerilerdir. Karardan önce dayanakları yeniden denetle.",
                  group("Haftalık ertelemeler", "held"),
                  group("Ayrı inceleme", "no_packet")],
        ACCEPT: [policy, group("Araştırma kararları", ACCEPT), group("Haftalık kararlar", "accepted")],
        REJECT: [policy, group("Araştırma kararları", REJECT), group("Haftalık kararlar", "rejected")],
        WEEK: [group("Hafta sonuna göre raporlar", WEEK, empty="İlk haftalık rapor henüz oluşmadı."),
               f"Haftalık Jev ölçümü ve tokenlar için {_link(PERF)} sayfasına bak."],
        MONTH: [group("İncelenen ayın sonuna göre raporlar", MONTH, empty="İlk stratejik rapor henüz oluşmadı."),
                "Önerilen değişiklikleri ve yanıt alanını özel raporda incele. Aylık değerlendirme karar vermez."],
        PERF: [group("Uygulama onayı vermeden kapatılanlar", "closed"), verdicts, group("Araştırma için bildirilen sonuçlar", "outcomes", empty="Gerçek fayda henüz ölçülmedi."),
               group("Araştırma geçmişi", "runs"), group("Haftalık ve aylık kullanım", "usage"),
               group("Haftalık Jev karşılaştırması", "jev", empty="Jev uyumu henüz ölçülmedi."),
               "Kapsama = puanlanan / uygun. İşaretleme = işaretlenen / puanlanan. "
               "Yakalama = yakalanan / (yakalanan + kaçan). Ölçülemeyen dayanaklar paydaya girmez.",
               "Astra ile uyum, gerçek faydayı veya maliyet tasarrufunu kanıtlamaz. "
               "Önbellekteki tokenlar girdiye dahildir."],
    }
    return {title: "\n\n".join(([_link(HOME)] if title != HOME else []) + sections)
            for title, sections in pages.items()}


def _cli(vault, command, arg):
    # Keep requests off the command line and disk. A failed edit never falls back to direct writes.
    script = vault / "beyin.py"
    if not _plain_file(script):
        raise ValueError("Missing trusted vault CLI")
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        exe = exe.with_name("python.exe")
    reading = command == "note-read"
    args = [arg] if reading else ["--file", "-"]
    result = subprocess.run(
        [str(exe), "-I", "-B", "-X", "utf8", str(script), command, *args], cwd=vault,
        input=b"" if reading else json.dumps(arg, ensure_ascii=False).encode(),
        capture_output=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("Note conflict, reread before retry" if result.returncode == 2 else
                           "Note operation failed, check source and sync before refresh")
    return json.loads(result.stdout)


def _block(text):
    tag = sha256(text.encode()).hexdigest()
    return f"{START}\n<!-- ruya:center:sha256={tag} -->\n{text}\n{END}"


def _request(read, title, body, day):
    source = f"{ROOT}/{title}.md"
    if title not in TITLES or read["source"] != source:
        raise ValueError("Wrong page")
    text = read["content"]
    request = dict(source=source, expected_sha256=read["sha256"])
    block = _block(body)
    if not read["exists"] and text is None and read["sha256"] is None:
        header = (f"---\ntitle: {title}\ncreated: {day}\nmodified: {day}\n"
                  "type: ruya-center\nstatus: active\nvisibility: private\n"
                  "remote_allowed: false\ntags: [ruya]\n---\n")
        return dict(request, content=header + f"\n# {title}\n\n{block}\n\n## Kişisel notlar\n\n")
    if not read["exists"] or not read["sha256"] or text.count(START) != 1 or text.count(END) != 1:
        raise ValueError("Missing or ambiguous managed region")
    front = re.match(r"\A\ufeff?---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    for name, setting in [("type", "ruya-center"), ("visibility", "private"), ("remote_allowed", "false")]:
        if not front or re.findall(rf"(?im)^[ \t]*['\x22]?{name}['\x22]?[ \t]*:[ \t]*(.*)$",
                                   front[1].replace("\r\n", "\n")) != [setting]:
            raise ValueError("Privacy settings changed")
    a, z = text.index(START), text.index(END)
    if not front.end() <= a < z:
        raise ValueError("Bad managed region")
    old = text[a:z + len(END)]
    raw = old.replace("\r\n", "\n")
    original = raw.split("\n", 2)[-1].rsplit("\n", 1)[0]
    if _block(original) != raw:
        raise ValueError("Human edits inside managed block")
    if raw == block:
        return None
    new = block.replace("\n", "\r\n") if "\r\n" in old else block
    edits = [dict(old=old, new=new)]
    modified = re.search(r"(?m)^modified: \d{4}-\d{2}-\d{2}(?=\r?$)", front[1])
    if modified and text.count(modified[0]) == 1 and modified[0] != f"modified: {day}":
        edits.append(dict(old=modified[0], new=f"modified: {day}"))
    return dict(request, edits=edits)


def refresh(*, vault, private, trial, project, now, first=None, encoder=None, state=None, permitted=lambda: True):
    """Call only with explicit opt-in, after committing status, or as a view-only retry."""
    weekly._directory(vault / ROOT, optional=True)
    shown = _Shown(vault, state), _Shown(vault, state, expanded=True)
    pages = render(vault=vault, private=private, trial=trial, project=project, now=now, first=first,
                   encoder=encoder, state=state, shown=shown)
    pending = []
    # Preflight all seven pages and publish the index last. Each CAS can fail independently.
    for title in (*TITLES[1:], HOME):
        note = _cli(vault, "note-read", f"{ROOT}/{title}.md")
        request = _request(note, title, pages[title], now.date().isoformat())
        if request:
            pending.append(request)
    from corpus import remember_center
    remember_center(vault, trial)
    written = 0
    for request in pending:
        if cleared(lambda: all(part.still() for part in shown), permitted):
            return dict(status="stopped", written=written, unchanged=len(TITLES)-len(pending))
        result = _cli(vault, "note-edit", request)
        if result.get("status") not in ("written", "unchanged") or result["source"] != request["source"]:
            raise RuntimeError("Unverified note update")
        written += result["status"] == "written"
    for folder, counts, refs, text in shown[1].withdrawals:
        if _confirmed_private(shown[1]._survey(), refs, text) and permitted():
            if _load(folder / "status.json")["counts"] == counts:
                _load(folder / "sources.json", digest=counts["sources_sha256"])
                withdraw(folder, counts["report_sha256"])
    if written:
        remember_center(vault, trial)
    return dict(written=written, unchanged=len(TITLES)-written)
