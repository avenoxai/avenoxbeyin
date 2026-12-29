"""Rüya için günlük örneklem. Satırlar, rapor ve geçmiş JSON biçimindedir."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
import hashlib
from itertools import combinations, groupby
import math
import random
import re
import unicodedata
from typing import Any, Mapping, Sequence

CHANNEL_ORDER = ("invalidation", "recurrence", "disagreement", "scored", "blind", "exploration")

_DERIVATIVE_KINDS = frozenset("ozet özet fis fiş paragraf alinti alıntı kopya summary excerpt slip".split())
_DECISION_KINDS = frozenset("plan protokol politika onay talimat takvim decision policy rule".split())
_KIND_PRIORITY = {
    kind: weight
    for weight, kinds in (
        (100, "karar decision"),
        (95, "kural protokol politika"),
        (90, "plan"),
        (85, "rapor analiz deney"),
        (80, "gunluk günlük"),
        (78, "gozlem gözlem"),
        (75, "kayit kayıt"),
        (70, "not"),
        (40, "ozet özet"),
        (30, "fis fiş"),
        (20, "paragraf"),
        (15, "alinti alıntı"),
        (10, "kopya"),
    )
    for kind in kinds.split()
}

_STOP_WORDS = frozenset("""
    veya ile ama fakat ancak için icin gibi kadar daha çok cok bir nasıl nasil
    her hep hiç hic var yok olan olarak üzere uzere sonra önce once
    bugün bugun dün dun yarın yarin gün gun hafta yıl yil saat tarih zaman
    kayıt kayit not özet ozet fiş fis günlük gunluk paragraf
    oldu edildi yapıldı yapildi alındı alindi verildi görüldü goruldu
    böyle boyle şekilde sekilde aynı ayni diğer diger tüm tum bütün butun
    hem ise ilk son yeni eski
""".split())

_DECISION_TEXT_MARKERS = (
    "karar:", "karar alındı", "karar verildi", "kural:", "protokol:",
    "uygulanacak", "yapılacak", "zorunlu", "bundan sonra", "standart olarak",
    "planlandı", "onaylandı",
)

_REVERSAL_MARKERS = (
    "iptal", "geçersiz", "gecersiz", "revize", "değişti", "degisti", "bozuldu",
    "arıza", "ariza", "yetersiz", "başarısız", "basarisiz", "zarar",
    "kurudu", "soldu", "çürüdü", "curudu", "hastalık", "hastalik",
    "durduruldu", "vazgeçildi", "vazgecildi", "hata", "yanlış", "yanlis",
    "artık", "artik", "yerine", "don vurdu", "tıkan", "tikan",
)

_OUTCOME_EVENT_MARKERS = """
    başarı basari verim hasat çimlen cimlen sağlıklı saglikli artış artis arttı artti
    iyileş iyiles tuttu canlan çiçeklen ciceklen meyve kaliteli kazanım kazanim
    mantar külleme kulleme zararlı zararli böcek bocek don kuraklık kuraklik
    arıza ariza salgın salgin tekrar yeniden yine
""".split()

# İlk eşleşme kullanılır.
_TR_SUFFIXES = """
    lerimiz larımız lerden lardan lerine larına lerinde larında leri ları lerin ların ler lar
    nden ndan nde nda den dan ten tan nin nın nun nün sin sın sun sün
    lik lık luk lük de da te ta yi yı yu yü in ın un ün
""".split()

_RE_TIME_LABEL = re.compile(
    r"\b(?:son\s+güncelleme|kayıt\s+zamanı|güncelleme|düzenleme|tarih|zaman|saat)\s*[:=-]\s*"
)
_RE_DATE_TIME = re.compile(
    r"\b(?:"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}"
    r"(?:[t ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:z|[+-]\d{2}:?\d{2})?)?"
    r"|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}"
    r"|\d{1,2}:\d{2}(?::\d{2})?"
    r"|saat\s+\d{1,2}(?:[:.]\d{2})?"
    r"|\d{1,2}\s+(?:ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz"
    r"|ağustos|agustos|eylül|eylul|ekim|kasım|kasim|aralık|aralik)(?:\s+\d{2,4})?"
    r"|(?:ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz"
    r"|ağustos|agustos|eylül|eylul|ekim|kasım|kasim|aralık|aralik)\s+\d{4}"
    r")\b"
)
_RE_BLANK_LINES = re.compile(r"\n\s*\n+")
_RE_WORD = re.compile(r"[a-zçğıöşü0-9]+")

_MAX_TOKENS_PER_ROW = 48
_MAX_PARA_MERGE_FREQ = 32
_MAX_SHINGLE_BUCKET = 8
_MAX_HISTORY_RECENT = 6000
_MAX_HISTORY_PATTERNS = 5000


def _tr_lower(text: str) -> str:
    """Türkçe İ/I kurallarına uygun güvenli küçük harf dönüşümü."""
    text = unicodedata.normalize("NFC", text)
    return text.replace("İ", "i").replace("I", "ı").lower().replace("\u0307", "")


def _hash_hex(data: str, digest_size: int = 8) -> str:
    return hashlib.blake2b(data.encode("utf-8"), digest_size=digest_size).hexdigest()


def _stable_u64(data: str) -> int:
    return int.from_bytes(hashlib.blake2b(data.encode("utf-8"), digest_size=8).digest(), "big")


def _parse_iso_date(value: str) -> date | None:
    s = value.strip()
    if len(s) < 10:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _stem_token(token):
    if len(token) >= 6:
        for suffix in _TR_SUFFIXES:
            if token.endswith(suffix) and len(token) - len(suffix) >= 3:
                return token[:-len(suffix)]
    return token


def _split_paragraphs(text: str) -> list[str]:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    blocks = [p.strip() for p in _RE_BLANK_LINES.split(cleaned) if p.strip()]
    if len(blocks) == 1 and "\n" in blocks[0]:
        return [ln.strip() for ln in blocks[0].split("\n") if ln.strip()]
    return blocks


def _normalize_paragraph(para: str) -> tuple[str, list[str]]:
    lowered = _tr_lower(para)
    no_labels = _RE_TIME_LABEL.sub(" ", lowered)
    no_times = _RE_DATE_TIME.sub(" ", no_labels)
    words = _RE_WORD.findall(no_times)
    # Preserve a unary minus in the fingerprint, without adding a
    # shared keyword to every cold reading or splitting hyphenated IDs.
    if "-" in no_times or "−" in no_times:
        # Check the left boundary before dropping dates (Ocak 2025-2026).
        # Underscores can mark emphasis, but 10%-20% and 10°-20° are ranges.
        signed = re.sub(r"(?<![^\W_])(?<!\d[%°])[-−](?=\d)", " eksi ", no_labels)
        if signed != no_labels:
            return " ".join(_RE_WORD.findall(_RE_DATE_TIME.sub(" ", signed))), words
    return " ".join(words), words


def _is_decision_row(kind_norm: str, lowered_text: str) -> bool:
    if kind_norm in _DECISION_KINDS or "karar" in kind_norm or "kural" in kind_norm:
        return True
    if kind_norm in _DERIVATIVE_KINDS:
        return False
    return any(marker in lowered_text for marker in _DECISION_TEXT_MARKERS)


@dataclass(slots=True, eq=False)
class _Row:
    id: str
    date_str: str
    doc_id: str
    area: str
    kind: str
    event_id: str
    chars: int
    score: float | None
    hashes: tuple[str, ...]
    substantive: tuple[str, ...]
    full_hash: str
    norm_len: int
    stems: set[str]
    is_decision: bool
    has_reversal: bool
    has_outcome: bool
    parsed_date: date | None  # None also for a day still to come: nothing has happened then yet
    future: bool
    area_norm: str
    kind_norm: str
    cluster: _Cluster = field(init=False, repr=False)

    @property
    def doc_key(self):
        return self.doc_id.strip() or f"__row__:{self.id}"

    @property
    def derivative(self):
        return self.kind_norm in _DERIVATIVE_KINDS

    def priority(self):
        return -_KIND_PRIORITY.get(self.kind_norm, 60), -self.norm_len, -self.chars, self.id


def _safe_str(value):
    return value if isinstance(value, str) else ""


def _rows(rows, scores, today):
    # Sıralama anahtarı aynı kimliğin hangi kopyasının kullanılacağını da belirler.
    keys = ("id", "date", "doc_id", "area", "kind", "event_id", "text")
    ordered = []
    for row in rows:
        if isinstance(row, Mapping):
            values = tuple(_safe_str(row.get(k)) for k in keys)
            if values[0]:
                ordered.append(values)
    ordered.sort()
    stem = lru_cache(None)(_stem_token)
    label = lru_cache(None)(_tr_lower)
    for rid, copies in groupby(ordered, key=lambda row: row[0]):
        _, day, doc, area, kind, event, text = next(copies)
        area = area.strip() or "genel"
        area_norm = label(area)
        kind_norm = label(kind.strip())
        area_words = set(_RE_WORD.findall(area_norm))
        hashes, substantive, stems = set(), set(), set()
        length = 0
        for para in _split_paragraphs(text):
            normalized, words = _normalize_paragraph(para)
            if not normalized:
                continue
            digest = _hash_hex(normalized)
            hashes.add(digest)
            length += len(normalized)
            if len(words) >= 5 or len(normalized) >= 28:
                substantive.add(digest)
            for word in words:
                if len(stems) >= _MAX_TOKENS_PER_ROW:
                    break
                if len(word) < 3 or word.isdigit() or word in _STOP_WORDS or word in area_words:
                    continue
                root = stem(word)
                if root not in _STOP_WORDS:
                    stems.add(root)
        lowered = _tr_lower(text)
        paragraphs = tuple(sorted(hashes))
        when = _parse_iso_date(day)
        future = bool(when and when > today)
        yield _Row(
            rid, day, doc, area, kind, _tr_lower(event.strip()), len(text), scores.get(rid),
            hashes=paragraphs, substantive=tuple(sorted(substantive)),
            full_hash=_hash_hex("|".join(paragraphs)) if paragraphs else "",
            norm_len=length, stems=stems,
            parsed_date=None if future else when, future=future, area_norm=area_norm, kind_norm=kind_norm,
            is_decision=_is_decision_row(kind_norm, lowered),
            has_reversal=any(marker in lowered for marker in _REVERSAL_MARKERS),
            has_outcome=any(marker in lowered for marker in _OUTCOME_EVENT_MARKERS),
        )


class _UnionFind:
    """Path-compression ve rank ile O(alpha(N)) ayrık küme yapısı."""

    __slots__ = ("parent", "rank", "cluster_eid")

    def __init__(self, rows):
        n = len(rows)
        self.parent = list(range(n))
        self.rank = [0] * n
        self.cluster_eid = [r.event_id for r in rows]

    def find(self, x: int) -> int:
        parent = self.parent
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(self, a: int, b: int, *, allow_eid_conflict: bool = False) -> bool:
        if a == b:
            return False
        ra = self.find(a)
        rb = self.find(b)
        if ra == rb:
            return False
        ea = self.cluster_eid[ra]
        eb = self.cluster_eid[rb]
        if not allow_eid_conflict and ea and eb and ea != eb:
            return False
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1
        if not self.cluster_eid[ra] and self.cluster_eid[rb]:
            self.cluster_eid[ra] = self.cluster_eid[rb]
        return True


def _groups(rows):
    uf = _UnionFind(rows)
    events, full, dated = {}, {}, {}
    for i, row in enumerate(rows):
        if row.event_id:
            uf.union(events.setdefault(row.event_id, i), i)

    # Aynı gün yazılmış birebir kopyalar, olay kimlikleri farklı olsa bile birleşir.
    for i, row in enumerate(rows):
        if row.norm_len < 16:
            continue
        first = full.setdefault(row.full_hash, i)
        other = rows[first]
        same_day = row.date_str == other.date_str
        if same_day or not (other.event_id and row.event_id and other.event_id != row.event_id):
            uf.union(first, i, allow_eid_conflict=same_day)
        if row.date_str:
            first = dated.setdefault((row.full_hash, row.date_str), i)
            uf.union(first, i, allow_eid_conflict=True)

    counts = Counter(h for row in rows for h in row.substantive)
    paragraphs = {}
    for i, row in enumerate(rows):
        for h in row.substantive:
            if 2 <= counts[h] <= _MAX_PARA_MERGE_FREQ:
                uf.union(paragraphs.setdefault(h, i), i)

    # Önce aynı belgenin o günkü aslını, yoksa ilk türevini kullan.
    originals, copies = {}, {}
    for i, row in enumerate(rows):
        key = row.doc_id.strip(), row.date_str.strip()
        if all(key) and not row.is_decision:
            target = copies if row.derivative else originals
            target.setdefault(key, i)
    for i, row in enumerate(rows):
        key = row.doc_id.strip(), row.date_str.strip()
        if row.derivative and key in copies:
            uf.union(originals.get(key, copies[key]), i)

    # Başka belgede yeniden yazılmış fişler için seyrek kökler oy verir.
    index = defaultdict(list)
    for i, row in enumerate(rows):
        if not row.derivative and row.date_str.strip():
            for stem in sorted(row.stems)[:20]:
                bucket = index[row.area_norm, row.date_str.strip(), stem]
                if len(bucket) < _MAX_SHINGLE_BUCKET:
                    bucket.append(i)
    for i, row in enumerate(rows):
        if not row.derivative or row.event_id or not row.date_str.strip():
            continue
        votes = Counter()
        for stem in sorted(row.stems)[:20]:
            bucket = index.get((row.area_norm, row.date_str.strip(), stem), ())
            if len(bucket) < _MAX_SHINGLE_BUCKET:
                votes.update(bucket)
        if votes:
            best, shared = votes.most_common(1)[0]
            if shared >= 3 or (shared == 2 and min(len(row.stems), len(rows[best].stems)) <= 4):
                uf.union(best, i)

    groups = defaultdict(list)
    for i, row in enumerate(rows):
        groups[uf.find(i)].append(row)
    for root in sorted(groups):
        yield _Cluster(groups[root], uf.cluster_eid[root])


class _Cluster:
    def __init__(self, members, event):
        self.size = len(members)
        self.primary = row = min(members, key=_Row.priority)
        self.decision = min((r for r in members if r.is_decision), key=_Row.priority, default=None)
        self.unscored = min((r for r in members if r.score is None), key=_Row.priority, default=None)
        self.event_key = ("event:" + event if event else "cluster:" + _hash_hex(row.id + "|" + row.full_hash, 6))
        self.area = row.area
        self.area_norm = row.area_norm
        self.docs = {r.doc_key for r in members}
        self.has_reversal = any(r.has_reversal for r in members)
        self.has_outcome = any(r.has_outcome for r in members)
        self.score = max((r.score for r in members if r.score is not None), default=None)
        latest = max((r for r in members if r.parsed_date), key=lambda r: r.parsed_date, default=None)
        self.latest_date = latest.parsed_date if latest else None
        self.date_str = latest.date_str if latest else next((r.date_str for r in members if r.date_str), "")
        stems = set()
        for r in members:
            r.cluster = self
            if len(stems) < _MAX_TOKENS_PER_ROW:
                stems.update(r.stems)
        self.stems = set(sorted(stems)[:_MAX_TOKENS_PER_ROW])
        self.change_score = self.risk = self.recurrence_score = 0.0
        self.disagree_low = self.disagree_high = 0.0
        self.recurrence_count = 1
        self.reasons = []


def _history(history):
    """Copy the persisted fields. Selection updates this copy in place."""
    if not isinstance(history, Mapping):
        history = {}

    def entries(name, kind):
        values = history.get(name)
        if isinstance(values, Mapping):
            for key, value in values.items():
                if isinstance(key, str) and isinstance(value, kind):
                    yield key, value

    docs = {
        key: {
            "hashes": [h for h in value["hashes"] if isinstance(h, str)],
            "last_day": _safe_str(value.get("last_day")),
            "area": _safe_str(value.get("area")),
        }
        for key, value in entries("docs", Mapping) if isinstance(value.get("hashes"), list)
    }
    areas = {
        key: {
            "seen_days": int(value.get("seen_days") or 0),
            "selected_count": int(value.get("selected_count") or 0),
            "last_selected_day": _safe_str(value.get("last_selected_day")),
            "first_seen_day": _safe_str(value.get("first_seen_day")),
        }
        for key, value in entries("area_stats", Mapping)
    }
    return {
        "version": 1,
        "last_day": _safe_str(history.get("last_day")),
        "docs": docs,
        "area_stats": areas,
        "blind_area_last_day": dict(entries("blind_area_last_day", str)),
        "blind_area_counts": {
            k: max(0, int(v)) for k, v in entries("blind_area_counts", (int, float))
            if not isinstance(v, bool)
        },
        "recent_selected": dict(entries("recent_selected", str)),
        "pattern_history": {
            k: {"count": max(0, int(v.get("count") or 0)), "last_day": _safe_str(v.get("last_day"))}
            for k, v in entries("pattern_history", Mapping)
        },
    }


def _changes(rows, clusters, docs, today, has_history):
    by_doc = defaultdict(list)
    for row in rows:
        by_doc[row.doc_key].append(row)
    changed, unchanged = set(), set()

    def mark(row, score):
        changed.add(row.doc_key)
        row.cluster.change_score = max(row.cluster.change_score, score)

    for key, group in by_doc.items():
        sources = [r for r in group if not r.derivative] or group
        hashes = {h for r in sources for h in r.hashes}
        prior = docs.get(key)
        docs[key] = {"hashes": sorted(hashes), "last_day": today.isoformat(), "area": sources[0].area}
        if prior is not None:
            previous = set(prior["hashes"])
            if previous == hashes:
                unchanged.add(key)
                continue
            new = hashes - previous
            score = min(1.0, 0.55 + 0.15 * len(hashes ^ previous))
            if new:
                for row in sources:
                    if not new.isdisjoint(row.hashes):
                        mark(row, score)
            else:
                mark(max(sources, key=lambda r: (r.date_str, r.id)), score)
            continue

        sources = [r for r in sources if not r.future]
        dated = [r for r in sources if r.parsed_date]
        last = max((r.parsed_date for r in dated), default=None)
        age = (today - last).days if last else 0
        if has_history:
            if age <= 7:
                for row in sources:
                    if row.hashes:
                        mark(row, 0.70 if age <= 1 else 0.55)
        elif dated and age <= 3:
            # İlk taramada aynı belgenin önceki günlerine bak.
            earlier = {h for r in dated if r.parsed_date < last for h in r.hashes}
            latest = [r for r in dated if r.parsed_date == last]
            diff = earlier ^ {h for r in latest for h in r.hashes}
            for row in latest:
                if earlier and diff:
                    mark(row, min(1.0, 0.60 + 0.12 * len(diff)))
                elif age <= 1 and hashes and not row.is_decision:
                    mark(row, 0.60)

    for c in clusters:
        c.fresh = bool(c.change_score or (
            c.latest_date and 0 <= (today - c.latest_date).days <= 1 and not c.docs <= unchanged
        ))
    return changed


def _invalidation(clusters, changed):
    by_area = defaultdict(list)
    for c in clusters:
        if c.change_score:
            by_area[c.area_norm].append(c)
    summaries = {}
    for area, items in by_area.items():
        tokens = set()
        for item in items:
            if len(tokens) < 1000:
                tokens.update(item.stems)
        last = max((item.latest_date for item in items if item.latest_date), default=None)
        summaries[area] = tokens, last, any(item.has_reversal for item in items)

    for c in clusters:
        if not c.decision:
            continue
        if not c.docs.isdisjoint(changed):
            c.risk = 0.95
            c.reasons.append("ayni_belgede_anlamli_degisim")
        if len(by_area[c.area_norm]) > bool(c.change_score):
            tokens, last, reversal = summaries[c.area_norm]
            if not c.decision.future and (not c.latest_date or not last or c.latest_date <= last):
                overlap = len(c.stems & tokens)
                risk = 0.55 + 0.30 * min(1.0, overlap / 2)
                if reversal:
                    risk += 0.25
                    c.reasons.append("alanda_iptal_veya_bozulma_sinyali")
                c.reasons.append("degisen_konuyla_ortusen_karar" if overlap else "degisen_alandaki_mevcut_karar")
                c.risk = max(c.risk, risk)
        if c.change_score and c.has_reversal:
            c.risk = max(c.risk, 0.90)
            c.reasons.append("kararda_iptal_revizyon_sinyali")


def _recurrence(clusters, sizes, previous, today):
    frequency = Counter((c.area_norm, s) for c in clusters for s in c.stems)
    counts = Counter()
    dates, events = defaultdict(set), defaultdict(set)
    patterns = {}
    for c in clusters:
        size = sizes[c.area_norm]
        limit = max(12, int(0.45 * size)) if size >= 20 else size + 1
        ranked = sorted((frequency[c.area_norm, s], s) for s in c.stems)
        stems = [s for count, s in ranked if 2 <= count <= limit][:3]
        keys = [c.area_norm + "|" + "+".join(sorted(pair)) for pair in combinations(stems, 2)]
        if stems:
            keys.append(c.area_norm + "|" + stems[0])
        patterns[c] = keys
        for key in keys:
            counts[key] += 1
            if c.date_str:
                dates[key].add(c.date_str)
            if c.primary.event_id:
                events[key].add(c.primary.event_id)

    recent = 0
    for c, keys in patterns.items():
        best = ""
        for key in keys:
            count = counts[key]
            again = c.fresh and previous.get(key, {}).get("count", 0) >= 1
            if count >= 3 or len(dates[key]) >= 2 or len(events[key]) >= 2 or again:
                count += again
                if count > c.recurrence_count or (count == c.recurrence_count and "+" in key and "+" not in best):
                    c.recurrence_count = count
                    best = key
        if c.recurrence_count >= 2:
            c.pattern = best
            age = (today - c.latest_date).days if c.latest_date else math.inf
            recent += age <= 3
            bonus = 0.30 if age <= 3 else 0.15 if age <= 14 else 0.0
            base = 0.35 + 0.18 * math.log1p(c.recurrence_count)
            c.recurrence_score = min(1.0, base + bonus + (0.25 if c.has_outcome else 0.0))
    return counts, recent


def _percentile_ranks(items):
    """Deterministik ortalama sıralama yüzdeliği [0.0, 1.0]."""
    n = len(items)
    if n == 1:
        return {items[0][0]: 0.5}
    ordered = sorted(items, key=lambda pair: pair[1])
    out = {}
    start = 0
    for _, tied in groupby(ordered, key=lambda pair: pair[1]):
        ids = [cid for cid, _ in tied]
        end = start + len(ids)
        pct = 0.5 * (start + end - 1) / (n - 1)
        for cid in ids:
            out[cid] = pct
        start = end
    return out


def _round_robin(groups):
    active = deque(iter(group) for group in groups)
    while active:
        group = active.popleft()
        try:
            item = next(group)
        except StopIteration:
            continue
        yield item
        active.append(group)


def _rank(clusters, sizes, new_areas, history):
    kinds = Counter((c.area_norm, c.primary.kind_norm) for c in clusters)
    recent = history["recent_selected"]
    importance = []
    for c in clusters:
        area = c.area_norm
        new = area in new_areas
        visits = history["area_stats"].get(area, {}).get("selected_count", 0)
        c.recent = c.event_key in recent or c.primary.id in recent
        novelty = (0.70 if new else 0.0) + 0.25 / (1.0 + 0.5 * visits)
        if not c.recent:
            novelty += 0.15

        size = sizes[area]
        count = kinds[area, c.primary.kind_norm]
        exception = 0.0
        if size >= 4 and count <= 2 and count / size <= 0.20:
            exception += 0.50
        if size <= 2 and len(sizes) >= 4:
            exception += 0.35
        if c.has_reversal and not c.decision:
            exception += 0.30
        if new:
            exception += 0.25
        c.exception_score = min(1.0, exception)
        score = (1.35 * c.risk + 0.90 * c.change_score + 0.85 * c.recurrence_score
                 + 0.55 * min(1.0, novelty) + 0.55 * c.exception_score)
        importance.append((c, score))

    structural = _percentile_ranks(importance)
    external = _percentile_ranks([(c, c.score) for c in clusters if c.score is not None])
    for c, pct in external.items():
        diff = structural[c] - pct
        if diff >= 0.25:
            c.disagree_low = diff * (0.55 + 0.45 * structural[c])
        if diff <= -0.25:
            c.disagree_high = -diff * (0.55 + 0.45 * pct)


def _plan(clusters, changed, recurring, new_areas, has_scores, budget, row_count):
    decisions = sum(bool(c.risk) for c in clusters)
    repeats = sum(c.recurrence_count >= 2 for c in clusters)
    fresh = sum(c.fresh for c in clusters)
    changes = sum(bool(c.change_score) for c in clusters)
    exceptions = sum(c.exception_score >= 0.45 for c in clusters)
    conflicts = sum(max(c.disagree_low, c.disagree_high) >= 0.35 for c in clusters)
    chars = sum((c.decision or c.primary).chars for c in clusters if c.risk or c.change_score)
    ratio = chars / max(1.0, budget * 0.45) if budget else 0.0
    change = min(1.0, max(ratio, (changes + 1.5 * decisions) / 6.0))
    recurrence = min(1.0, recurring / 4.0 + (0.12 * min(1.0, repeats / 8.0) if fresh else 0.0))
    novelty = min(1.0, len(new_areas) / 2.0)
    disagreement = min(1.0, (conflicts + 0.5 * exceptions) / 6.0)
    activity = 0.50 * change + 0.25 * min(1.0, recurring / 4.0) + 0.25 * min(1.0, fresh / 6.0)
    quiet = 1.0 - activity
    regime = "duragan" if activity <= 0.22 else "hareketli" if activity >= 0.58 else "dengeli"
    weights = {
        "invalidation": 0.03 + 0.33 * change,
        "recurrence": 0.05 + 0.22 * recurrence,
        "scored": (0.10 + 0.06 * activity) if has_scores else 0.0,
        "disagreement": (0.11 + 0.07 * max(activity, disagreement) if has_scores
                         else 0.08 + 0.07 * min(1.0, exceptions / 6.0)),
        "exploration": 0.10 + 0.30 * quiet + 0.14 * novelty,
        "blind": 0.10 + 0.13 * quiet,
    }
    total = sum(weights.values())
    shares = {ch: weights[ch] / total if clusters else 0.0 for ch in CHANNEL_ORDER}
    signals = {
        "activity_level": round(activity, 4),
        "change_signal": round(change, 4),
        "recurrence_signal": round(recurrence, 4),
        "novelty_signal": round(novelty, 4),
        "disagreement_signal": round(disagreement, 4),
        "meaningful_change_docs": len(changed),
        "invalidated_decision_candidates": decisions,
        "genuine_recurring_clusters": repeats,
        "new_areas": sorted(new_areas),
        "collapsed_duplicates": row_count - len(clusters),
        "total_rows": row_count,
        "unique_events": len(clusters),
    }
    return regime, signals, shares


def _candidates(clusters, history, new_areas, draw, covered):
    """Build the queues in spending order. Blind rotation sees areas already covered."""
    def ranked(pairs):
        return sorted(pairs, key=lambda pair: (-pair[1], pair[0].id))

    def layers(pairs, group, per_layer):
        counts = Counter()
        buckets = defaultdict(list)
        for row, _ in ranked(pairs):
            key = group(row.cluster)
            buckets[counts[key] // per_layer].append(row)
            counts[key] += 1
        return (row for layer in buckets.values() for row in layer)

    changes = []
    for c in clusters:
        if c.risk:
            changes.append((c.decision, 1.0 + c.risk))
        elif c.change_score:
            changes.append((c.primary, c.change_score))
    yield "invalidation", (row for row, _ in ranked(changes))

    repeated = ((c.primary, c.recurrence_score) for c in clusters if c.recurrence_count >= 2)
    yield "recurrence", layers(repeated, lambda c: c.pattern, 1)

    disagreements = (
        ranked((c.primary, c.disagree_low) for c in clusters if c.disagree_low),
        ranked((c.primary, c.disagree_high) for c in clusters if c.disagree_high),
        ranked((c.primary, c.exception_score) for c in clusters if c.exception_score >= 0.30),
    )
    yield "disagreement", dict.fromkeys(row for row, _ in _round_robin(disagreements))
    scored = ((c.primary, c.score) for c in clusters if c.score is not None)
    yield "scored", layers(scored, lambda c: c.area_norm, 2)

    by_area = defaultdict(list)
    unscored, fallback = defaultdict(list), defaultdict(list)
    for c in clusters:
        by_area[c.area_norm].append(c.primary)
        tier = unscored if c.unscored else fallback
        tier[c.area_norm].append(c.unscored or c.primary)

    rng = random.Random(_stable_u64(f"bahce-sampler-v1:{draw}"))
    recent = history["recent_selected"]
    for area in sorted(by_area):
        for bucket in (unscored[area], fallback[area]):
            rng.shuffle(bucket)
            bucket.sort(key=lambda r: r.cluster.event_key in recent or r.id in recent)

    def blind_priority(area):
        return (
            not unscored[area],
            history["blind_area_last_day"].get(area, ""),
            history["blind_area_counts"].get(area, 0),
            area in covered,
            _stable_u64(f"blind-area:{draw}:{area}"),
        )

    blind = sorted(by_area, key=blind_priority)
    yield "blind", (row for tier in (unscored, fallback) for row in _round_robin(tier[a] for a in blind))

    def exploration_priority(area):
        stats = history["area_stats"].get(area, {})
        return (
            area not in new_areas,
            stats.get("selected_count", 0),
            stats.get("last_selected_day", ""),
            _stable_u64(f"exp-area:{draw}:{area}"),
        )

    for area, rows in by_area.items():
        rows.sort(key=lambda r: (r.cluster.recent, _stable_u64(f"exp-item:{draw}:{area}:{r.id}")))
    areas = sorted(by_area, key=exploration_priority)
    yield "exploration", _round_robin(by_area[area] for area in areas)


def _apportion(weights, total):
    """Tam sayıya yuvarlamadan artanı en büyük kesirlere ver."""
    scale = sum(weights.values())
    if total <= 0 or not scale:
        return dict.fromkeys(weights, 0)
    exact = {ch: w / scale * total for ch, w in weights.items()}
    result = {ch: math.floor(value) for ch, value in exact.items()}
    left = total - sum(result.values())
    if left > 0:
        order = sorted(weights, key=lambda ch: (result[ch] - exact[ch], ch))
        for ch in order[:left]:
            result[ch] += 1
    return result


def _spend(clusters, history, new_areas, draw, shares, budget):
    planned = _apportion(shares, budget)
    limits = planned.copy()
    spent = dict.fromkeys(shares, 0)
    selected = []
    seen, covered = set(), set()
    used = 0
    queues = {}
    deferred = {ch: deque() for ch in shares}

    def fits(row):
        return row.cluster not in seen and used + row.chars <= budget

    def available(ch):
        if any(map(fits, deferred[ch])):
            return True
        queue = queues[ch]
        while queue and not fits(queue[0]):
            queue.popleft()
        return bool(queue)

    def pick(ch, limit, *, single=False):
        nonlocal used
        before = len(selected)
        # Yalnız bu tur başında bekleyenleri yeniden dene.
        for queue in (deferred[ch], queues[ch]):
            retry = queue is deferred[ch]
            for _ in range(len(queue)):
                done = single and len(selected) > before
                if done and not retry:
                    break
                row = queue.popleft()
                if not fits(row):
                    continue
                room = limit - spent[ch]
                if done or row.chars > room:
                    if len(deferred[ch]) < 64:
                        deferred[ch].append(row)
                    if not retry and room < 24:
                        break
                    continue
                seen.add(row.cluster)
                covered.add(row.cluster.area_norm)
                selected.append((ch, row))
                spent[ch] += row.chars
                used += row.chars
        return len(selected) - before

    for ch, candidates in _candidates(clusters, history, new_areas, draw, covered):
        queues[ch] = deque(candidates)
        if planned[ch]:
            pick(ch, planned[ch])

    transfers = []
    for turn in range(1, 7):
        if used >= budget:
            break
        active = [ch for ch in shares if available(ch)]
        if not active:
            break
        freed = {}
        for ch in shares:
            if ch not in active and limits[ch] > spent[ch]:
                freed[ch] = limits[ch] - spent[ch]
                limits[ch] = spent[ch]

        pool = budget - sum(limits.values())
        unspent = any(limits[ch] > spent[ch] for ch in active)
        if pool > 0:
            grants = _apportion({ch: max(0.05, shares[ch]) for ch in active}, pool)
            for ch, amount in grants.items():
                limits[ch] += amount
            transfers.append({
                "round": turn,
                "freed_by_channel": freed,
                "granted_by_channel": {ch: n for ch, n in grants.items() if n},
            })

        before = len(selected)
        for ch in active:
            pick(ch, limits[ch])
        if len(selected) > before:
            if not unspent and pool == 0:
                break
            continue

        # Payına bir kayıt bile sığmıyorsa en az dolu kanaldan başla.
        for ch in sorted(active, key=lambda k: spent[k] / max(1.0, planned[k])):
            if used >= budget:
                break
            previous = spent[ch]
            if pick(ch, previous + (budget - used), single=True):
                limits[ch] = max(limits[ch], spent[ch])
                transfers.append({
                    "round": turn,
                    "freed_by_channel": freed,
                    "granted_by_channel": {ch: spent[ch] - previous},
                    "mode": "kalan_butce_tamamlama",
                })
        if len(selected) == before:
            break

    ids = defaultdict(list)
    for ch, row in selected:
        ids[ch].append(row.id)
    channels = {}
    for ch, amount in spent.items():
        channels[ch] = {
            "planned_share": round(shares[ch], 4),
            "planned_chars": planned[ch],
            "reallocated_chars": max(amount, limits[ch]) if available(ch) else amount,
            "actual_chars": amount,
            "actual_share": round(amount / budget, 4) if budget else 0.0,
            "actual_used_share": round(amount / used, 4) if used else 0.0,
            "selected_count": len(ids[ch]),
            "selected_ids": ids[ch],
        }
    totals = {
        "total_chars": budget,
        "used_chars": used,
        "remaining_chars": budget - used,
        "utilization": round(used / budget, 4) if budget else 0.0,
        "redistributed_chars": sum(max(0, spent[ch] - planned[ch]) for ch in shares),
    }
    return selected, totals, channels, transfers, covered


def _selection(ch, r, new_areas_norm):
    c = r.cluster
    sigs: list[str] = []
    parts: list[str] = []

    if ch == "invalidation":
        if c.risk > 0.0:
            sigs.append("karar_gecersizlesme_riski")
            sigs.extend(c.reasons)
            parts.append(
                f"'{c.area}' alanındaki yeni anlamlı değişiklik bu kararı geçersiz kılabilir."
            )
        if c.change_score:
            sigs.append("anlamli_paragraf_degisimi")
            parts.append("Paragraf düzeyinde anlamlı içerik değişikliği saptandı.")
    elif ch == "recurrence":
        sigs.append("tekrarlanan_basari_olay")
        parts.append(
            f"Aynı örüntü {c.recurrence_count} bağımsız olayda tekrarlandı."
        )
        if c.has_outcome:
            sigs.append("sonuc_veya_basari_isareti")
    elif ch == "disagreement":
        if c.disagree_low >= c.disagree_high and c.disagree_low > 0.0:
            sigs.append("dusuk_puan_yuksek_sinyal_anlasmazligi")
            parts.append(
                "İkincil puanı düşük olmasına karşın bağımsız yapısal sinyalleri yüksek (düşük puan veto değil)."
            )
        elif c.disagree_high > 0.0:
            sigs.append("yuksek_puan_dusuk_sinyal_anlasmazligi")
            parts.append(
                "Bağımsız yapısal sinyali düşük olmasına karşın ikincil sıralayıcı puanı yüksek."
            )
        else:
            sigs.append("istisna_kayit")
            parts.append(
                f"'{c.area}' alanında nadir tür veya olağandışı örüntü içeren istisna kayıt."
            )
    elif ch == "scored":
        sigs.append("yuksek_ikincil_puan")
        parts.append(
            f"İkincil sıralayıcı puanı ({r.score:.3f}) yüksek ve alan çeşitliliğine uyumlu."
            if r.score is not None
            else "İkincil sıralayıcı kanalıyla seçildi."
        )
    elif ch == "blind":
        if r.score is None:
            sigs.append("skora_girmemis_kor_ornek")
            parts.append(
                f"'{c.area}' alanından skora girmemiş kayıtlar arasından günlük dönen kör örnek olarak seçildi."
            )
        else:
            sigs.append("puandan_bagimsiz_kor_ornek")
            parts.append(
                f"'{c.area}' alanından puan değerine bakılmaksızın günlük dönen kör örnek olarak seçildi."
            )
    elif ch == "exploration":
        if c.area_norm in new_areas_norm:
            sigs.append("yeni_alan_kesfi")
            parts.append(f"Geçmişte görülmemiş yeni alan '{c.area}' için bağımsız keşif.")
        else:
            sigs.append("bagimsiz_kesif")
            parts.append(
                f"Az taranmış '{c.area}' alanında puanlardan bağımsız keşif örneği."
            )

    if c.size > 1:
        sigs.append("tekillestirilmis_olay_temsilcisi")
        parts.append(f"Aynı olaydaki {c.size} ilişkili kaydı temsilen seçildi.")

    return {
        "id": r.id,
        "doc_id": r.doc_id,
        "area": r.area,
        "kind": r.kind,
        "date": r.date_str,
        "event_key": c.event_key,
        "cluster_size": c.size,
        "channel": ch,
        "chars": r.chars,
        "score": r.score,
        "signals": sigs,
        "reason": " ".join(parts),
    }


def _remember(history, day, areas, selected, patterns):
    history["last_day"] = day
    if not areas:
        return
    stats = history["area_stats"]
    recent = history["recent_selected"]
    blind = history["blind_area_counts"]
    for area in areas:
        if area not in stats:
            stats[area] = {
                "seen_days": 0,
                "selected_count": 0,
                "last_selected_day": "",
                "first_seen_day": day,
            }
        stats[area]["seen_days"] += 1
    for ch, row in selected:
        area = row.cluster.area_norm
        stats[area]["selected_count"] += 1
        stats[area]["last_selected_day"] = day
        if ch == "blind":
            history["blind_area_last_day"][area] = day
            blind[area] = blind.get(area, 0) + 1
        recent[row.cluster.event_key] = day
        recent[row.id] = day

    previous = history["pattern_history"]
    for key, count in patterns.items():
        if count >= 2:
            highest = max(previous.get(key, {}).get("count", 0), count)
            previous[key] = {"count": highest, "last_day": day}

    if len(recent) > _MAX_HISTORY_RECENT:
        order = sorted(recent, key=lambda k: (recent[k], k), reverse=True)
        history["recent_selected"] = {k: recent[k] for k in order[:_MAX_HISTORY_RECENT]}
    if len(previous) > _MAX_HISTORY_PATTERNS:
        order = sorted(previous, key=lambda k: (previous[k]["last_day"], previous[k]["count"], k), reverse=True)
        history["pattern_history"] = {k: previous[k] for k in order[:_MAX_HISTORY_PATTERNS]}


def select(
    rows: Sequence[Mapping[str, str]],
    day: str,
    history: Mapping[str, Any] | None = None,
    budget: int = 21000,
    scores: Mapping[str, float] | None = None,
) -> tuple[list[str], dict[str, Any], dict[str, Any]]:
    """Seçilen kimlikleri, günlük raporu ve bir sonraki taramanın geçmişini döndürür."""
    if not isinstance(day, str):
        raise ValueError("day ISO gün dizgesi (str) olmalıdır.")
    # Yarım günlük denemede iki ayrı çekiliş yapılır. Geçmişte gün ortaktır.
    draw = day.strip()
    today = date.fromisoformat(draw[:10])
    budget = max(0, int(budget))
    history = _history(history)
    has_history = bool(history["last_day"] or history["docs"] or history["area_stats"])
    clean = {}
    if scores:
        for key, value in scores.items():
            if isinstance(key, str) and isinstance(value, (int, float)) and not isinstance(value, bool):
                score = float(value)
                if math.isfinite(score):
                    clean[key] = score

    parsed = list(_rows(rows, clean, today))
    clusters = list(_groups(parsed))
    areas = {}
    for c in clusters:
        areas.setdefault(c.area_norm, c.area)
    sizes = Counter(c.area_norm for c in clusters)
    new = areas.keys() - history["area_stats"].keys() if has_history else set()
    changed = _changes(parsed, clusters, history["docs"], today, has_history)
    _invalidation(clusters, changed)
    patterns, recent = _recurrence(clusters, sizes, history["pattern_history"], today)
    _rank(clusters, sizes, new, history)
    regime, signals, shares = _plan(
        clusters, changed, recent, [areas[k] for k in new], bool(clean), budget, len(parsed)
    )
    selected, totals, channels, transfers, covered = _spend(clusters, history, new, draw, shares, budget)
    report = {
        "day": today.isoformat(),
        "regime": regime,
        "signals": signals,
        "budget": totals,
        "channels": channels,
        "reallocations": transfers,
        "selections": [_selection(ch, row, new) for ch, row in selected],
        "areas_covered": sorted(areas[k] for k in covered),
    }
    _remember(history, today.isoformat(), areas, selected, patterns)
    # Küme de temsilci satırlarını tutar. Sonraki çekilişe kadar bellekte kalmasınlar.
    for row in parsed:
        del row.cluster
    return [row.id for _, row in selected], report, history
