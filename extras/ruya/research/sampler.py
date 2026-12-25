"""Türkçe bahçe arşivi için günlük araştırma örnekleme modülü (Python 3.12 stdlib).

Bağımsız, dış servis gerektirmeyen, tekrarlanabilir ve O(N log N) ölçeklenebilir
örnekleyici. Girdilerdeki düz metin hiçbir biçimde komut olarak değerlendirilmez.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
import hashlib
import math
import random
import re
import unicodedata
from typing import Any, Mapping, Sequence

CHANNEL_ORDER: tuple[str, ...] = (
    "invalidation",
    "recurrence",
    "disagreement",
    "scored",
    "blind",
    "exploration",
)

_DERIVATIVE_KINDS: frozenset[str] = frozenset(
    {
        "ozet",
        "özet",
        "fis",
        "fiş",
        "paragraf",
        "alinti",
        "alıntı",
        "kopya",
        "summary",
        "excerpt",
        "slip",
    }
)

_DECISION_KINDS: frozenset[str] = frozenset(
    {
        "karar",
        "kural",
        "plan",
        "protokol",
        "politika",
        "onay",
        "talimat",
        "takvim",
        "decision",
        "policy",
        "rule",
    }
)

_KIND_PRIORITY: dict[str, int] = {
    "karar": 100,
    "decision": 100,
    "kural": 95,
    "protokol": 95,
    "politika": 95,
    "plan": 90,
    "rapor": 85,
    "analiz": 85,
    "deney": 85,
    "gunluk": 80,
    "günlük": 80,
    "gozlem": 78,
    "gözlem": 78,
    "kayit": 75,
    "kayıt": 75,
    "not": 70,
    "ozet": 40,
    "özet": 40,
    "fis": 30,
    "fiş": 30,
    "paragraf": 20,
    "alinti": 15,
    "alıntı": 15,
    "kopya": 10,
}

_STOP_WORDS: frozenset[str] = frozenset(
    {
        "ve",
        "veya",
        "ile",
        "ama",
        "fakat",
        "ancak",
        "için",
        "icin",
        "gibi",
        "kadar",
        "daha",
        "çok",
        "cok",
        "az",
        "bir",
        "bu",
        "şu",
        "su",
        "o",
        "de",
        "da",
        "ki",
        "mi",
        "mı",
        "mu",
        "mü",
        "ne",
        "nasıl",
        "nasil",
        "her",
        "hep",
        "hiç",
        "hic",
        "var",
        "yok",
        "olan",
        "olarak",
        "üzere",
        "uzere",
        "sonra",
        "önce",
        "once",
        "bugün",
        "bugun",
        "dün",
        "dun",
        "yarın",
        "yarin",
        "gün",
        "gun",
        "hafta",
        "ay",
        "yıl",
        "yil",
        "saat",
        "tarih",
        "zaman",
        "kayıt",
        "kayit",
        "not",
        "özet",
        "ozet",
        "fiş",
        "fis",
        "günlük",
        "gunluk",
        "paragraf",
        "oldu",
        "edildi",
        "yapıldı",
        "yapildi",
        "alındı",
        "alindi",
        "verildi",
        "görüldü",
        "goruldu",
        "böyle",
        "boyle",
        "şekilde",
        "sekilde",
        "aynı",
        "ayni",
        "diğer",
        "diger",
        "tüm",
        "tum",
        "bütün",
        "butun",
        "hem",
        "ya",
        "ise",
        "en",
        "ilk",
        "son",
        "yeni",
        "eski",
    }
)

_DECISION_TEXT_MARKERS: tuple[str, ...] = (
    "karar:",
    "karar alındı",
    "karar verildi",
    "kural:",
    "protokol:",
    "uygulanacak",
    "uygulanacaktır",
    "yapılacak",
    "yapılacaktır",
    "zorunlu",
    "bundan sonra",
    "standart olarak",
    "planlandı",
    "onaylandı",
)

_REVERSAL_MARKERS: tuple[str, ...] = (
    "iptal",
    "geçersiz",
    "gecersiz",
    "revize",
    "değişti",
    "degisti",
    "değiştirildi",
    "degistirildi",
    "bozuldu",
    "arıza",
    "ariza",
    "yetersiz",
    "başarısız",
    "basarisiz",
    "zarar",
    "kurudu",
    "soldu",
    "çürüdü",
    "curudu",
    "hastalık",
    "hastalik",
    "durduruldu",
    "vazgeçildi",
    "vazgecildi",
    "hata",
    "yanlış",
    "yanlis",
    "artık",
    "artik",
    "yerine",
    "don vurdu",
    "tıkan",
    "tikan",
)

_OUTCOME_EVENT_MARKERS: tuple[str, ...] = (
    "başarı",
    "basari",
    "verim",
    "hasat",
    "çimlen",
    "cimlen",
    "sağlıklı",
    "saglikli",
    "artış",
    "artis",
    "arttı",
    "artti",
    "iyileş",
    "iyiles",
    "tuttu",
    "canlan",
    "çiçeklen",
    "ciceklen",
    "meyve",
    "kaliteli",
    "kazanım",
    "kazanim",
    "mantar",
    "külleme",
    "kulleme",
    "zararlı",
    "zararli",
    "böcek",
    "bocek",
    "don",
    "kuraklık",
    "kuraklik",
    "arıza",
    "ariza",
    "salgın",
    "salgin",
    "tekrar",
    "yeniden",
    "yine",
)

_TR_SUFFIXES: tuple[str, ...] = (
    "lerimiz",
    "larımız",
    "lerden",
    "lardan",
    "lerine",
    "larına",
    "lerinde",
    "larında",
    "leri",
    "ları",
    "lerin",
    "ların",
    "ler",
    "lar",
    "nden",
    "ndan",
    "nde",
    "nda",
    "den",
    "dan",
    "ten",
    "tan",
    "nin",
    "nın",
    "nun",
    "nün",
    "sin",
    "sın",
    "sun",
    "sün",
    "lik",
    "lık",
    "luk",
    "lük",
    "de",
    "da",
    "te",
    "ta",
    "yi",
    "yı",
    "yu",
    "yü",
    "in",
    "ın",
    "un",
    "ün",
)

# Lineer (geri izleme riski olmayan) ön derlenmiş düzenli ifadeler.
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
    return int.from_bytes(
        hashlib.blake2b(data.encode("utf-8"), digest_size=8).digest(),
        byteorder="big",
        signed=False,
    )


def _parse_iso_date(value: str) -> date | None:
    s = value.strip()
    if len(s) < 10:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _stem_token(token: str, cache: dict[str, str]) -> str:
    cached = cache.get(token)
    if cached is not None:
        return cached
    stem = token
    if len(stem) >= 6:
        for suffix in _TR_SUFFIXES:
            if stem.endswith(suffix) and len(stem) - len(suffix) >= 3:
                stem = stem[: -len(suffix)]
                break
    cache[token] = stem
    return stem


def _split_paragraphs(text: str) -> list[str]:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return []
    blocks = [p.strip() for p in _RE_BLANK_LINES.split(cleaned) if p.strip()]
    if len(blocks) == 1 and "\n" in blocks[0]:
        lines = [ln.strip() for ln in blocks[0].split("\n") if ln.strip()]
        if len(lines) > 1:
            return lines
    return blocks


def _normalize_paragraph(para: str) -> tuple[str, list[str]]:
    lowered = _tr_lower(para)
    no_labels = _RE_TIME_LABEL.sub(" ", lowered)
    no_times = _RE_DATE_TIME.sub(" ", no_labels)
    words = _RE_WORD.findall(no_times)
    if not words:
        return "", []
    return " ".join(words), words


def _is_derivative_kind(kind_norm: str) -> bool:
    return kind_norm in _DERIVATIVE_KINDS


def _is_decision_row(kind_norm: str, lowered_text: str) -> bool:
    if kind_norm in _DECISION_KINDS or "karar" in kind_norm or "kural" in kind_norm:
        return True
    if _is_derivative_kind(kind_norm):
        return False
    return any(marker in lowered_text for marker in _DECISION_TEXT_MARKERS)


class _UnionFind:
    """Path-compression ve rank ile O(alpha(N)) ayrık küme yapısı."""

    __slots__ = ("parent", "rank", "cluster_eid")

    def __init__(self, n: int, eids: list[str]) -> None:
        self.parent = list(range(n))
        self.rank = [0] * n
        self.cluster_eid = list(eids)

    def find(self, x: int) -> int:
        parent = self.parent
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(self, a: int, b: int, *, allow_eid_conflict: bool = False) -> bool:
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


@dataclass(slots=True)
class _RowInfo:
    idx: int
    id: str
    doc_id: str
    doc_key: str
    area: str
    area_norm: str
    text: str
    date_str: str
    parsed_date: date | None
    kind: str
    kind_norm: str
    event_id: str
    event_id_norm: str
    chars: int
    para_hashes: tuple[str, ...]
    substantive_para_hashes: tuple[str, ...]
    full_text_hash: str
    norm_text_len: int
    stems: frozenset[str]
    is_derivative: bool
    is_decision: bool
    has_reversal: bool
    has_outcome: bool
    score: float | None


@dataclass(slots=True)
class _Cluster:
    cid: int
    event_key: str
    member_indices: list[int]
    primary_rep: int
    decision_rep: int | None
    unscored_rep: int | None
    area: str
    area_norm: str
    doc_ids: tuple[str, ...]
    latest_date: date | None
    latest_date_str: str
    stems: frozenset[str]
    is_decision: bool
    is_meaningful_change: bool = False
    is_fresh_today: bool = False
    has_reversal: bool = False
    has_outcome: bool = False
    invalidation_risk: float = 0.0
    invalidation_reasons: list[str] = field(default_factory=list)
    change_score: float = 0.0
    recurrence_count: int = 1
    recurrence_pattern: str = ""
    recurrence_score: float = 0.0
    novelty_score: float = 0.0
    exception_score: float = 0.0
    structural_raw: float = 0.0
    struct_pct: float = 0.0
    score_val: float | None = None
    score_pct: float | None = None
    disagree_low_score: float = 0.0
    disagree_high_score: float = 0.0
    primary_kind_norm: str = ""


def _safe_str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _sanitize_scores(scores: Mapping[str, Any] | None) -> dict[str, float]:
    if not scores:
        return {}
    clean: dict[str, float] = {}
    for k, v in scores.items():
        if not isinstance(k, str) or isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            fv = float(v)
            if math.isfinite(fv):
                clean[k] = fv
    return clean


def _normalize_history(history: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(history, Mapping):
        return {
            "version": 1,
            "last_day": "",
            "docs": {},
            "area_stats": {},
            "blind_area_last_day": {},
            "blind_area_counts": {},
            "recent_selected": {},
            "pattern_history": {},
        }
    docs_in = history.get("docs")
    docs_out: dict[str, dict[str, Any]] = {}
    if isinstance(docs_in, Mapping):
        for dk, dv in docs_in.items():
            if isinstance(dk, str) and isinstance(dv, Mapping):
                hashes = dv.get("hashes")
                if isinstance(hashes, list):
                    docs_out[dk] = {
                        "hashes": [h for h in hashes if isinstance(h, str)],
                        "last_day": _safe_str(dv.get("last_day")),
                        "area": _safe_str(dv.get("area")),
                    }

    area_stats_in = history.get("area_stats")
    area_stats_out: dict[str, dict[str, Any]] = {}
    if isinstance(area_stats_in, Mapping):
        for ak, av in area_stats_in.items():
            if isinstance(ak, str) and isinstance(av, Mapping):
                area_stats_out[ak] = {
                    "seen_days": int(av.get("seen_days", 0) or 0),
                    "selected_count": int(av.get("selected_count", 0) or 0),
                    "last_selected_day": _safe_str(av.get("last_selected_day")),
                    "first_seen_day": _safe_str(av.get("first_seen_day")),
                }

    blind_last_in = history.get("blind_area_last_day")
    blind_last_out: dict[str, str] = {}
    if isinstance(blind_last_in, Mapping):
        for k, v in blind_last_in.items():
            if isinstance(k, str) and isinstance(v, str):
                blind_last_out[k] = v

    blind_cnt_in = history.get("blind_area_counts")
    blind_cnt_out: dict[str, int] = {}
    if isinstance(blind_cnt_in, Mapping):
        for k, v in blind_cnt_in.items():
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool):
                blind_cnt_out[k] = max(0, int(v))

    recent_in = history.get("recent_selected")
    recent_out: dict[str, str] = {}
    if isinstance(recent_in, Mapping):
        for k, v in recent_in.items():
            if isinstance(k, str) and isinstance(v, str):
                recent_out[k] = v

    pat_in = history.get("pattern_history")
    pat_out: dict[str, dict[str, Any]] = {}
    if isinstance(pat_in, Mapping):
        for k, v in pat_in.items():
            if isinstance(k, str) and isinstance(v, Mapping):
                pat_out[k] = {
                    "count": max(0, int(v.get("count", 0) or 0)),
                    "last_day": _safe_str(v.get("last_day")),
                }

    return {
        "version": 1,
        "last_day": _safe_str(history.get("last_day")),
        "docs": docs_out,
        "area_stats": area_stats_out,
        "blind_area_last_day": blind_last_out,
        "blind_area_counts": blind_cnt_out,
        "recent_selected": recent_out,
        "pattern_history": pat_out,
    }


def _apportion_budget(weights: Mapping[str, float], total: int) -> dict[str, int]:
    """Hamilton (en büyük kalan) yöntemiyle tam sayı bütçe dağıtımı."""
    if total <= 0:
        return {ch: 0 for ch in weights}
    active = {ch: max(0.0, w) for ch, w in weights.items()}
    w_sum = sum(active.values())
    if w_sum <= 0.0:
        return {ch: 0 for ch in weights}
    exact = {ch: (w / w_sum) * total for ch, w in active.items()}
    floors = {ch: int(math.floor(val)) for ch, val in exact.items()}
    remainder = total - sum(floors.values())
    if remainder > 0:
        order = sorted(
            exact.keys(),
            key=lambda ch: (-(exact[ch] - floors[ch]), ch),
        )
        for ch in order[:remainder]:
            floors[ch] += 1
    return floors


def _percentile_ranks(items: Sequence[tuple[int, float]]) -> dict[int, float]:
    """Deterministik ortalama sıralama yüzdeliği [0.0, 1.0]."""
    n = len(items)
    if n == 0:
        return {}
    if n == 1:
        return {items[0][0]: 0.5}
    ordered = sorted(items, key=lambda pair: (pair[1], pair[0]))
    out: dict[int, float] = {}
    i = 0
    while i < n:
        j = i
        val = ordered[i][1]
        while j + 1 < n and ordered[j + 1][1] == val:
            j += 1
        avg_rank = 0.5 * (i + j)
        pct = avg_rank / (n - 1)
        for k in range(i, j + 1):
            out[ordered[k][0]] = pct
        i = j + 1
    return out


def _empty_result(
    day: str,
    budget: int,
    prev_history: dict[str, Any],
) -> tuple[list[str], dict[str, Any], dict[str, Any]]:
    channels = {
        ch: {
            "planned_share": 0.0,
            "planned_chars": 0,
            "reallocated_chars": 0,
            "actual_chars": 0,
            "actual_share": 0.0,
            "actual_used_share": 0.0,
            "selected_count": 0,
            "selected_ids": [],
        }
        for ch in CHANNEL_ORDER
    }
    report = {
        "day": day,
        "regime": "duragan",
        "signals": {
            "activity_level": 0.0,
            "change_signal": 0.0,
            "recurrence_signal": 0.0,
            "novelty_signal": 0.0,
            "disagreement_signal": 0.0,
            "meaningful_change_docs": 0,
            "invalidated_decision_candidates": 0,
            "genuine_recurring_clusters": 0,
            "new_areas": [],
            "collapsed_duplicates": 0,
            "total_rows": 0,
            "unique_events": 0,
        },
        "budget": {
            "total_chars": budget,
            "used_chars": 0,
            "remaining_chars": budget,
            "utilization": 0.0,
            "redistributed_chars": 0,
        },
        "channels": channels,
        "reallocations": [],
        "selections": [],
        "areas_covered": [],
    }
    next_history = dict(prev_history)
    next_history["last_day"] = day
    return [], report, next_history


def select(
    rows: Sequence[Mapping[str, str]],
    day: str,
    history: Mapping[str, Any] | None = None,
    budget: int = 21000,
    scores: Mapping[str, float] | None = None,
) -> tuple[list[str], dict[str, Any], dict[str, Any]]:
    """Günlük araştırma örneklemini seçer ve izlenebilir rapor ile sonraki geçmişi döner.

    Parametreler:
        rows: Her biri id, doc_id, area, text, date, kind, event_id str alanlarını
            taşıyan kayıt listesi.
        day: ISO gün dizgesi (YYYY-MM-DD).
        history: Önceki günden dönen JSON uyumlu geçmiş sözlüğü veya None.
        budget: Toplam karakter bütçesi (varsayılan 21000).
        scores: İkincil sıralayıcı puanları (id -> float); düşük puan asla veto değildir.

    Dönüş:
        (ids, report, next_history)
    """
    if not isinstance(day, str):
        raise ValueError("day ISO gün dizgesi (str) olmalıdır.")
    day_date = date.fromisoformat(day.strip()[:10])
    day_iso = day_date.isoformat()
    # Draw a distinct rotation for each half day. Age and history still use civil dates.
    draw_key = day.strip()

    safe_budget = max(0, int(budget))
    prev_history = _normalize_history(history)
    has_prior_history = bool(
        prev_history["last_day"]
        or prev_history["docs"]
        or prev_history["area_stats"]
    )
    clean_scores = _sanitize_scores(scores)
    has_scores = bool(clean_scores)

    # 1. Girdileri kanonik sıraya diz (girdi sırasından %100 bağımsız).
    raw_items: list[tuple[str, str, str, str, str, str, str]] = []
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        rid = _safe_str(item.get("id"))
        if not rid:
            continue
        raw_items.append(
            (
                rid,
                _safe_str(item.get("doc_id")),
                _safe_str(item.get("area")),
                _safe_str(item.get("text")),
                _safe_str(item.get("date")),
                _safe_str(item.get("kind")),
                _safe_str(item.get("event_id")),
            )
        )

    if not raw_items:
        return _empty_result(day_iso, safe_budget, prev_history)

    raw_items.sort(key=lambda t: (t[0], t[4], t[1], t[2], t[5], t[6], t[3]))

    # Aynı id tekrarını deterministik biçimde tekilleştir.
    dedup_raw: list[tuple[str, str, str, str, str, str, str]] = []
    seen_ids: set[str] = set()
    for tup in raw_items:
        if tup[0] not in seen_ids:
            seen_ids.add(tup[0])
            dedup_raw.append(tup)

    # 2. Satırları tek geçişte (O(N)) analiz et: paragraf özetleri, kökler, işaretçiler.
    stem_cache: dict[str, str] = {}
    parsed_rows: list[_RowInfo] = []
    para_freq: Counter[str] = Counter()

    for idx, (rid, doc_id, area, text, date_str, kind, event_id) in enumerate(dedup_raw):
        area_clean = area.strip() or "genel"
        area_norm = _tr_lower(area_clean)
        kind_norm = _tr_lower(kind.strip())
        event_id_norm = _tr_lower(event_id.strip())
        doc_key = doc_id.strip() if doc_id.strip() else f"__row__:{rid}"
        parsed_dt = _parse_iso_date(date_str)

        lowered_full = _tr_lower(text)
        paragraphs = _split_paragraphs(text)

        para_hash_set: set[str] = set()
        substantive_set: set[str] = set()
        row_stems: list[str] = []
        row_stems_seen: set[str] = set()
        area_words = set(_RE_WORD.findall(area_norm))
        norm_len_acc = 0

        for para in paragraphs:
            norm_p, words = _normalize_paragraph(para)
            if not norm_p:
                continue
            ph = _hash_hex(norm_p, digest_size=8)
            para_hash_set.add(ph)
            norm_len_acc += len(norm_p)
            if len(words) >= 5 or len(norm_p) >= 28:
                substantive_set.add(ph)
            if len(row_stems) < _MAX_TOKENS_PER_ROW:
                for w in words:
                    if len(w) < 3 or w.isdigit() or w in _STOP_WORDS or w in area_words:
                        continue
                    st = _stem_token(w, stem_cache)
                    if len(st) >= 3 and st not in _STOP_WORDS and st not in row_stems_seen:
                        row_stems_seen.add(st)
                        row_stems.append(st)
                        if len(row_stems) >= _MAX_TOKENS_PER_ROW:
                            break

        sorted_para_hashes = tuple(sorted(para_hash_set))
        sorted_sub_hashes = tuple(sorted(substantive_set))
        for ph in sorted_sub_hashes:
            para_freq[ph] += 1

        full_text_hash = _hash_hex("|".join(sorted_para_hashes), digest_size=8) if sorted_para_hashes else ""
        is_deriv = _is_derivative_kind(kind_norm)
        is_dec = _is_decision_row(kind_norm, lowered_full)
        has_rev = any(m in lowered_full for m in _REVERSAL_MARKERS)
        has_out = any(m in lowered_full for m in _OUTCOME_EVENT_MARKERS)

        parsed_rows.append(
            _RowInfo(
                idx=idx,
                id=rid,
                doc_id=doc_id,
                doc_key=doc_key,
                area=area_clean,
                area_norm=area_norm,
                text=text,
                date_str=date_str,
                parsed_date=parsed_dt,
                kind=kind,
                kind_norm=kind_norm,
                event_id=event_id,
                event_id_norm=event_id_norm,
                chars=len(text),
                para_hashes=sorted_para_hashes,
                substantive_para_hashes=sorted_sub_hashes,
                full_text_hash=full_text_hash,
                norm_text_len=norm_len_acc,
                stems=frozenset(row_stems),
                is_derivative=is_deriv,
                is_decision=is_dec,
                has_reversal=has_rev,
                has_outcome=has_out,
                score=clean_scores.get(rid),
            )
        )

    n_rows = len(parsed_rows)

    # 3. O(N) Birleşik Olay ve İçerik Tekilleştirme (Union-Find).
    # Aynı etkinlikten çıkan özet, günlük, fiş, paragraf ve içerik tekrarları tek fırsat sayılır.
    uf = _UnionFind(n_rows, [r.event_id_norm for r in parsed_rows])

    # 3a. Aynı boş olmayan event_id -> kesin aynı etkinlik.
    eid_owner: dict[str, int] = {}
    for r in parsed_rows:
        if r.event_id_norm:
            prev = eid_owner.get(r.event_id_norm)
            if prev is None:
                eid_owner[r.event_id_norm] = r.idx
            else:
                uf.union(prev, r.idx)

    # 3b. Aynı normalize tam metin (zaman damgası ve paragraf sırasından bağımsız).
    full_hash_owner: dict[str, int] = {}
    full_hash_by_date_owner: dict[tuple[str, str], int] = {}
    for r in parsed_rows:
        if not r.full_text_hash or r.norm_text_len < 16:
            continue
        prev = full_hash_owner.get(r.full_text_hash)
        if prev is None:
            full_hash_owner[r.full_text_hash] = r.idx
        else:
            prev_row = parsed_rows[prev]
            both_distinct_events = (
                bool(r.event_id_norm)
                and bool(prev_row.event_id_norm)
                and r.event_id_norm != prev_row.event_id_norm
                and r.date_str != prev_row.date_str
            )
            if not both_distinct_events:
                uf.union(prev, r.idx, allow_eid_conflict=(r.date_str == prev_row.date_str))
        if r.date_str:
            dk = (r.full_text_hash, r.date_str)
            prev_d = full_hash_by_date_owner.get(dk)
            if prev_d is None:
                full_hash_by_date_owner[dk] = r.idx
            else:
                uf.union(prev_d, r.idx, allow_eid_conflict=True)

    # 3c. Paylaşılan özgül paragraf (ör. günlük -> paragraf / fiş alıntısı).
    para_owner: dict[str, int] = {}
    for r in parsed_rows:
        for ph in r.substantive_para_hashes:
            if 2 <= para_freq[ph] <= _MAX_PARA_MERGE_FREQ:
                prev = para_owner.get(ph)
                if prev is None:
                    para_owner[ph] = r.idx
                else:
                    uf.union(prev, r.idx)

    # 3d. Aynı (doc_id, date) altındaki türev kayıtlar (özet/fiş/paragraf + günlük).
    doc_date_primary: dict[tuple[str, str], int] = {}
    doc_date_any: dict[tuple[str, str], int] = {}
    for r in parsed_rows:
        if not r.doc_id.strip() or not r.date_str.strip() or r.is_decision:
            continue
        key = (r.doc_id.strip(), r.date_str.strip())
        if not r.is_derivative and key not in doc_date_primary:
            doc_date_primary[key] = r.idx
        if key not in doc_date_any:
            doc_date_any[key] = r.idx

    for r in parsed_rows:
        if not r.doc_id.strip() or not r.date_str.strip() or r.is_decision:
            continue
        key = (r.doc_id.strip(), r.date_str.strip())
        target = doc_date_primary.get(key)
        if target is None:
            target = doc_date_any.get(key)
        if target is not None and target != r.idx:
            # En az birisi türev tür ise aynı belgenin aynı günlük paketidir.
            if r.is_derivative or parsed_rows[target].is_derivative:
                uf.union(target, r.idx)

    # 3e. Farklı doc_id ve boş event_id ile aynı (alan, gün) içinde yeniden yazılmış özet/fiş.
    area_date_token_index: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for r in parsed_rows:
        if r.is_derivative or not r.date_str.strip() or not r.stems:
            continue
        for st in sorted(r.stems)[:20]:
            bucket = area_date_token_index[(r.area_norm, r.date_str.strip(), st)]
            if len(bucket) < _MAX_SHINGLE_BUCKET:
                bucket.append(r.idx)

    for r in parsed_rows:
        if not r.is_derivative or r.event_id_norm or not r.date_str.strip() or not r.stems:
            continue
        votes: Counter[int] = Counter()
        for st in sorted(r.stems)[:20]:
            bucket = area_date_token_index.get((r.area_norm, r.date_str.strip(), st))
            if bucket and len(bucket) < _MAX_SHINGLE_BUCKET:
                for cand_idx in bucket:
                    votes[cand_idx] += 1
        if votes:
            best_idx, shared = votes.most_common(1)[0]
            min_len = min(len(r.stems), len(parsed_rows[best_idx].stems))
            if shared >= 3 or (min_len >= 2 and shared >= 2 and shared / min_len >= 0.5):
                uf.union(best_idx, r.idx)

    # 4. Kümeleri oluştur ve temsilcileri deterministik seç.
    groups: dict[int, list[int]] = defaultdict(list)
    for r in parsed_rows:
        groups[uf.find(r.idx)].append(r.idx)

    clusters: list[_Cluster] = []
    row_to_cid: list[int] = [0] * n_rows

    def _rep_sort_key(idx: int) -> tuple[int, int, int, str]:
        row = parsed_rows[idx]
        return (
            -_KIND_PRIORITY.get(row.kind_norm, 60),
            -row.norm_text_len,
            -row.chars,
            row.id,
        )

    for cid, root in enumerate(sorted(groups.keys())):
        members = groups[root]
        members.sort(key=lambda i: parsed_rows[i].id)
        for mi in members:
            row_to_cid[mi] = cid

        primary_rep = min(members, key=_rep_sort_key)
        decision_members = [m for m in members if parsed_rows[m].is_decision]
        decision_rep = min(decision_members, key=_rep_sort_key) if decision_members else None
        unscored_members = [m for m in members if parsed_rows[m].score is None]
        unscored_rep = min(unscored_members, key=_rep_sort_key) if unscored_members else None

        rep_row = parsed_rows[primary_rep]
        all_stems: set[str] = set()
        doc_id_set: set[str] = set()
        latest_dt: date | None = None
        latest_dt_str = ""
        has_rev = False
        has_out = False
        scored_vals: list[float] = []

        for mi in members:
            mr = parsed_rows[mi]
            if len(all_stems) < _MAX_TOKENS_PER_ROW:
                all_stems.update(mr.stems)
            doc_id_set.add(mr.doc_key)
            if mr.parsed_date is not None and (latest_dt is None or mr.parsed_date > latest_dt):
                latest_dt = mr.parsed_date
                latest_dt_str = mr.date_str
            elif not latest_dt_str and mr.date_str:
                latest_dt_str = mr.date_str
            has_rev = has_rev or mr.has_reversal
            has_out = has_out or mr.has_outcome
            if mr.score is not None:
                scored_vals.append(mr.score)

        eid = uf.cluster_eid[root]
        event_key = f"event:{eid}" if eid else f"cluster:{_hash_hex(rep_row.id + '|' + rep_row.full_text_hash, 6)}"
        cluster_score = max(scored_vals) if scored_vals else None

        clusters.append(
            _Cluster(
                cid=cid,
                event_key=event_key,
                member_indices=members,
                primary_rep=primary_rep,
                decision_rep=decision_rep,
                unscored_rep=unscored_rep,
                area=rep_row.area,
                area_norm=rep_row.area_norm,
                doc_ids=tuple(sorted(doc_id_set)),
                latest_date=latest_dt,
                latest_date_str=latest_dt_str,
                stems=frozenset(sorted(all_stems)[:_MAX_TOKENS_PER_ROW]),
                is_decision=decision_rep is not None,
                has_reversal=has_rev,
                has_outcome=has_out,
                score_val=cluster_score,
                primary_kind_norm=rep_row.kind_norm,
            )
        )

    n_clusters = len(clusters)

    # 5. Paragraf bazlı anlamlı değişiklik takibi (salt zaman değişimi ve yeniden sıralama hariç).
    prev_docs: dict[str, dict[str, Any]] = prev_history["docs"]
    doc_primary_rows: dict[str, list[int]] = defaultdict(list)
    doc_all_rows: dict[str, list[int]] = defaultdict(list)
    for r in parsed_rows:
        doc_all_rows[r.doc_key].append(r.idx)
        if not r.is_derivative:
            doc_primary_rows[r.doc_key].append(r.idx)

    changed_docs: dict[str, tuple[int, int]] = {}  # doc_key -> (added_cnt, removed_cnt)
    unchanged_existing_docs: set[str] = set()
    doc_current_hashes: dict[str, tuple[list[str], str]] = {}

    for doc_key, all_idxs in doc_all_rows.items():
        use_idxs = doc_primary_rows.get(doc_key) or all_idxs
        cur_set: set[str] = set()
        area_for_doc = parsed_rows[use_idxs[0]].area
        for idx in use_idxs:
            cur_set.update(parsed_rows[idx].para_hashes)
        cur_sorted = sorted(cur_set)
        doc_current_hashes[doc_key] = (cur_sorted, area_for_doc)

        prev_entry = prev_docs.get(doc_key)
        if prev_entry is not None:
            prev_set = set(prev_entry["hashes"])
            added = cur_set - prev_set
            removed = prev_set - cur_set
            if added or removed:
                changed_docs[doc_key] = (len(added), len(removed))
                marked = False
                if added:
                    for idx in use_idxs:
                        if any(h in added for h in parsed_rows[idx].para_hashes):
                            cid = row_to_cid[idx]
                            clusters[cid].is_meaningful_change = True
                            clusters[cid].change_score = max(
                                clusters[cid].change_score,
                                min(1.0, 0.55 + 0.15 * (len(added) + len(removed))),
                            )
                            marked = True
                if not marked:
                    latest_idx = max(
                        use_idxs,
                        key=lambda i: (parsed_rows[i].date_str, parsed_rows[i].id),
                    )
                    cid = row_to_cid[latest_idx]
                    clusters[cid].is_meaningful_change = True
                    clusters[cid].change_score = max(
                        clusters[cid].change_score,
                        min(1.0, 0.55 + 0.15 * len(removed)),
                    )
            else:
                unchanged_existing_docs.add(doc_key)
        else:
            if has_prior_history:
                # Önceki geçmişte olmayan yeni belge.
                latest_dt_doc = max(
                    (parsed_rows[i].parsed_date for i in use_idxs if parsed_rows[i].parsed_date is not None),
                    default=None,
                )
                age_days = max(0, (day_date - latest_dt_doc).days) if latest_dt_doc else 0
                if cur_set and age_days <= 7:
                    changed_docs[doc_key] = (len(cur_set), 0)
                    for idx in use_idxs:
                        if parsed_rows[idx].para_hashes:
                            cid = row_to_cid[idx]
                            clusters[cid].is_meaningful_change = True
                            clusters[cid].change_score = max(
                                clusters[cid].change_score,
                                0.70 if age_days <= 1 else 0.55,
                            )
            else:
                # Soğuk başlangıç (history=None): belge içi tarih farkı veya bugünkü taze kayıt.
                dated_rows = [i for i in use_idxs if parsed_rows[i].parsed_date is not None]
                if dated_rows:
                    max_dt = max(parsed_rows[i].parsed_date for i in dated_rows if parsed_rows[i].parsed_date is not None)
                    age_days = max(0, (day_date - max_dt).days)
                    earlier_hashes = {
                        h
                        for i in dated_rows
                        if parsed_rows[i].parsed_date is not None and parsed_rows[i].parsed_date < max_dt
                        for h in parsed_rows[i].para_hashes
                    }
                    latest_idxs = [i for i in dated_rows if parsed_rows[i].parsed_date == max_dt]
                    latest_hashes = {h for i in latest_idxs for h in parsed_rows[i].para_hashes}
                    if earlier_hashes and latest_hashes != earlier_hashes and age_days <= 3:
                        diff_cnt = len(latest_hashes ^ earlier_hashes)
                        changed_docs[doc_key] = (len(latest_hashes - earlier_hashes), len(earlier_hashes - latest_hashes))
                        for i in latest_idxs:
                            cid = row_to_cid[i]
                            clusters[cid].is_meaningful_change = True
                            clusters[cid].change_score = max(
                                clusters[cid].change_score,
                                min(1.0, 0.60 + 0.12 * diff_cnt),
                            )
                    elif age_days <= 1 and cur_set:
                        # Soğuk başlangıçta bugüne ait karar dışı taze kayıt değişiklik sinyali üretir.
                        non_dec_latest = [i for i in latest_idxs if not parsed_rows[i].is_decision]
                        if non_dec_latest:
                            changed_docs[doc_key] = (len(cur_set), 0)
                            for i in non_dec_latest:
                                cid = row_to_cid[i]
                                clusters[cid].is_meaningful_change = True
                                clusters[cid].change_score = max(clusters[cid].change_score, 0.60)

    # Bugüne özgü gerçekten taze kümeleri işaretle (değişmemiş eski belgeleri hariç tut).
    for c in clusters:
        all_unchanged = all(dk in unchanged_existing_docs for dk in c.doc_ids)
        if c.is_meaningful_change:
            c.is_fresh_today = True
        elif not all_unchanged and c.latest_date is not None:
            age = (day_date - c.latest_date).days
            if 0 <= age <= 1:
                c.is_fresh_today = True

    # 6. Yeni değişiklikle geçersiz olabilecek kararlar (O(N)).
    area_changed_count: Counter[str] = Counter()
    area_changed_tokens: dict[str, set[str]] = defaultdict(set)
    area_changed_reversal: set[str] = set()
    area_latest_change_dt: dict[str, date] = {}

    for c in clusters:
        if not c.is_meaningful_change:
            continue
        area_changed_count[c.area_norm] += 1
        tok_set = area_changed_tokens[c.area_norm]
        if len(tok_set) < 1000:
            tok_set.update(c.stems)
        if c.has_reversal:
            area_changed_reversal.add(c.area_norm)
        if c.latest_date is not None:
            prev_dt = area_latest_change_dt.get(c.area_norm)
            if prev_dt is None or c.latest_date > prev_dt:
                area_latest_change_dt[c.area_norm] = c.latest_date

    invalidated_decision_count = 0
    for c in clusters:
        if not c.is_decision:
            continue
        risk = 0.0
        reasons: list[str] = []

        # Aynı belgede anlamlı değişiklik.
        if any(dk in changed_docs for dk in c.doc_ids):
            risk = max(risk, 0.95)
            reasons.append("ayni_belgede_anlamli_degisim")

        # Aynı alanda başka bir kümede anlamlı değişiklik.
        other_changes_in_area = area_changed_count[c.area_norm] - (1 if c.is_meaningful_change else 0)
        if other_changes_in_area > 0:
            chg_dt = area_latest_change_dt.get(c.area_norm)
            decision_is_older_or_undated = (
                c.latest_date is None or chg_dt is None or c.latest_date <= chg_dt
            )
            if decision_is_older_or_undated:
                overlap = len(c.stems & area_changed_tokens[c.area_norm])
                area_risk = 0.55 + 0.30 * min(1.0, overlap / 2.0)
                if c.area_norm in area_changed_reversal:
                    area_risk += 0.25
                    reasons.append("alanda_iptal_veya_bozulma_sinyali")
                if overlap > 0:
                    reasons.append("degisen_konuyla_ortusen_karar")
                else:
                    reasons.append("degisen_alandaki_mevcut_karar")
                risk = max(risk, min(1.25, area_risk))

        if c.is_meaningful_change and c.has_reversal:
            risk = max(risk, 0.90)
            reasons.append("kararda_iptal_revizyon_sinyali")

        if risk > 0.0:
            c.invalidation_risk = risk
            c.invalidation_reasons = reasons
            invalidated_decision_count += 1

    # 7. Gerçek tekrarlanan başarı/olaylar (tekilleştirilmiş olay kümeleri üzerinde O(N)).
    area_cluster_counts: Counter[str] = Counter(c.area_norm for c in clusters)
    stem_df: Counter[tuple[str, str]] = Counter()
    for c in clusters:
        for st in c.stems:
            stem_df[(c.area_norm, st)] += 1

    pattern_clusters: dict[str, list[int]] = defaultdict(list)
    pattern_dates: dict[str, set[str]] = defaultdict(set)
    pattern_eids: dict[str, set[str]] = defaultdict(set)
    cluster_patterns: list[list[str]] = [[] for _ in range(n_clusters)]

    for c in clusters:
        area_n = area_cluster_counts[c.area_norm]
        df_cap = max(12, int(0.45 * area_n)) if area_n >= 20 else area_n + 1
        informative = [
            st
            for st in c.stems
            if 2 <= stem_df[(c.area_norm, st)] <= df_cap
        ]
        # En ayırt edici (orta-nadir) kökleri seç.
        informative.sort(key=lambda st: (stem_df[(c.area_norm, st)], st))
        top_stems = informative[:4]
        pats: list[str] = []
        if len(top_stems) >= 2:
            for i in range(min(3, len(top_stems))):
                for j in range(i + 1, min(3, len(top_stems))):
                    a_st, b_st = sorted((top_stems[i], top_stems[j]))
                    pats.append(f"{c.area_norm}|{a_st}+{b_st}")
        if top_stems:
            pats.append(f"{c.area_norm}|{top_stems[0]}")
        cluster_patterns[c.cid] = pats
        for p in pats:
            pattern_clusters[p].append(c.cid)
            if c.latest_date_str:
                pattern_dates[p].add(c.latest_date_str)
            eid_val = parsed_rows[c.primary_rep].event_id_norm
            if eid_val:
                pattern_eids[p].add(eid_val)

    prev_patterns: dict[str, dict[str, Any]] = prev_history["pattern_history"]
    genuine_recurring_count = 0
    recent_recurring_count = 0

    for c in clusters:
        best_count = 1
        best_pat = ""
        for p in cluster_patterns[c.cid]:
            cnt = len(pattern_clusters[p])
            distinct_dates = len(pattern_dates[p])
            distinct_eids = len(pattern_eids[p])
            hist_cnt = int(prev_patterns.get(p, {}).get("count", 0))
            is_genuine = (
                (cnt >= 2 and (distinct_dates >= 2 or distinct_eids >= 2 or cnt >= 3))
                or (cnt >= 1 and hist_cnt >= 1 and c.is_fresh_today)
            )
            if is_genuine:
                eff_cnt = max(cnt, cnt + (1 if hist_cnt >= 1 and c.is_fresh_today else 0))
                if eff_cnt > best_count or (eff_cnt == best_count and "+" in p and "+" not in best_pat):
                    best_count = eff_cnt
                    best_pat = p

        if best_count >= 2:
            c.recurrence_count = best_count
            c.recurrence_pattern = best_pat
            recency_bonus = 0.0
            if c.latest_date is not None:
                age = max(0, (day_date - c.latest_date).days)
                if age <= 3:
                    recency_bonus = 0.30
                    recent_recurring_count += 1
                elif age <= 14:
                    recency_bonus = 0.15
            outcome_bonus = 0.25 if c.has_outcome else 0.0
            c.recurrence_score = min(1.0, 0.35 + 0.18 * math.log1p(best_count) + recency_bonus + outcome_bonus)
            genuine_recurring_count += 1

    # 8. Yeni alan, yenilik (novelty) ve istisna (exception) sinyalleri.
    prev_area_stats: dict[str, dict[str, Any]] = prev_history["area_stats"]
    recent_selected: dict[str, str] = prev_history["recent_selected"]

    all_areas: dict[str, str] = {}  # area_norm -> display area
    area_kind_counts: Counter[tuple[str, str]] = Counter()
    for c in clusters:
        if c.area_norm not in all_areas:
            all_areas[c.area_norm] = c.area
        area_kind_counts[(c.area_norm, c.primary_kind_norm)] += 1

    new_areas: set[str] = set()
    if has_prior_history:
        for area_norm, area_disp in all_areas.items():
            if area_norm not in prev_area_stats:
                new_areas.add(area_disp)
    new_areas_norm = {_tr_lower(a) for a in new_areas}

    for c in clusters:
        # Yenilik: yeni alan + az taranmış alan + yakın zamanda seçilmemiş olay.
        area_st = prev_area_stats.get(c.area_norm)
        is_new_area = c.area_norm in new_areas_norm
        area_sel_cnt = int(area_st["selected_count"]) if area_st else 0
        was_recent = c.event_key in recent_selected or parsed_rows[c.primary_rep].id in recent_selected

        nov = 0.0
        if is_new_area:
            nov += 0.70
        nov += 0.25 / (1.0 + 0.5 * area_sel_cnt)
        if not was_recent:
            nov += 0.15
        c.novelty_score = min(1.0, nov)

        # İstisna: alanında nadir kayıt türü, anomali/bozulma işareti veya tekil küçük alan.
        exc = 0.0
        area_n = area_cluster_counts[c.area_norm]
        kind_n = area_kind_counts[(c.area_norm, c.primary_kind_norm)]
        if area_n >= 4 and kind_n <= 2 and kind_n / area_n <= 0.20:
            exc += 0.50
        if area_n <= 2 and len(all_areas) >= 4:
            exc += 0.35
        if c.has_reversal and not c.is_decision:
            exc += 0.30
        if is_new_area:
            exc += 0.25
        c.exception_score = min(1.0, exc)

        # Bağımsız yapısal önem (scores sözlüğünden TAMAMEN bağımsız).
        c.structural_raw = (
            1.35 * c.invalidation_risk
            + 0.90 * c.change_score
            + 0.85 * c.recurrence_score
            + 0.55 * c.novelty_score
            + 0.55 * c.exception_score
        )

    # 9. İkincil sıralayıcı puanları ile bağımsız yöntemler arası anlaşmazlık hesabı.
    struct_pcts = _percentile_ranks([(c.cid, c.structural_raw) for c in clusters])
    scored_pairs = [(c.cid, c.score_val) for c in clusters if c.score_val is not None]
    score_pcts = _percentile_ranks(scored_pairs)

    strong_disagreement_count = 0
    strong_exception_count = 0

    for c in clusters:
        c.struct_pct = struct_pcts.get(c.cid, 0.5)
        c.score_pct = score_pcts.get(c.cid)
        if c.score_pct is not None:
            diff_low = c.struct_pct - c.score_pct
            diff_high = c.score_pct - c.struct_pct
            if diff_low >= 0.25:
                c.disagree_low_score = diff_low * (0.55 + 0.45 * c.struct_pct)
            if diff_high >= 0.25:
                c.disagree_high_score = diff_high * (0.55 + 0.45 * c.score_pct)
            if max(c.disagree_low_score, c.disagree_high_score) >= 0.35:
                strong_disagreement_count += 1
        if c.exception_score >= 0.45:
            strong_exception_count += 1

    # 10. Günün sinyallerine göre dinamik okuma payları (durağan günde keşif artar).
    changed_chars = sum(
        parsed_rows[c.decision_rep if c.decision_rep is not None else c.primary_rep].chars
        for c in clusters
        if c.invalidation_risk > 0.0 or c.is_meaningful_change
    )
    changed_cluster_cnt = sum(1 for c in clusters if c.is_meaningful_change)
    fresh_today_cnt = sum(1 for c in clusters if c.is_fresh_today)

    if safe_budget > 0:
        change_char_ratio = changed_chars / max(1.0, safe_budget * 0.45)
    else:
        change_char_ratio = 0.0
    change_count_ratio = (changed_cluster_cnt + 1.5 * invalidated_decision_count) / 6.0
    change_signal = min(1.0, max(change_char_ratio, change_count_ratio)) if (changed_cluster_cnt or invalidated_decision_count) else 0.0

    recurrence_signal = min(
        1.0,
        recent_recurring_count / 4.0 + (0.12 * min(1.0, genuine_recurring_count / 8.0) if fresh_today_cnt > 0 else 0.0),
    )
    novelty_signal = min(1.0, len(new_areas) / 2.0) if new_areas else 0.0
    disagreement_signal = min(1.0, (strong_disagreement_count + 0.5 * strong_exception_count) / 6.0)
    exception_signal = min(1.0, strong_exception_count / 6.0)

    activity_level = min(
        1.0,
        0.50 * change_signal
        + 0.25 * min(1.0, recent_recurring_count / 4.0)
        + 0.25 * min(1.0, fresh_today_cnt / 6.0),
    )
    quietness = 1.0 - activity_level

    if activity_level <= 0.22:
        regime = "duragan"
    elif activity_level >= 0.58:
        regime = "hareketli"
    else:
        regime = "dengeli"

    raw_weights: dict[str, float] = {
        "invalidation": 0.03 + 0.33 * change_signal,
        "recurrence": 0.05 + 0.22 * recurrence_signal,
        "scored": (0.10 + 0.06 * activity_level) if has_scores else 0.0,
        "disagreement": (
            (0.11 + 0.07 * max(activity_level, disagreement_signal))
            if has_scores
            else (0.08 + 0.07 * exception_signal)
        ),
        "exploration": 0.10 + 0.30 * quietness + 0.14 * novelty_signal,
        "blind": 0.10 + 0.13 * quietness,
    }

    w_total = sum(raw_weights.values())
    planned_shares = {ch: (raw_weights[ch] / w_total if w_total > 0 else 0.0) for ch in CHANNEL_ORDER}
    planned_chars = _apportion_budget(planned_shares, safe_budget)

    # 11. Kanal aday listelerini O(N log N) olarak hazırla (tekrarlanabilir rastgelelik).
    day_seed = _stable_u64(f"bahce-sampler-v1:{draw_key}")
    rng = random.Random(day_seed)

    # 11a. Invalidation adayları: önce geçersizleşme riski altındaki kararlar, sonra anlamlı değişiklikler.
    invalidation_cands: list[tuple[int, int]] = []  # (cid, preferred_row_idx)
    inv_scored: list[tuple[float, str, int, int]] = []
    for c in clusters:
        if c.invalidation_risk > 0.0:
            rep = c.decision_rep if c.decision_rep is not None else c.primary_rep
            inv_scored.append((1.0 + c.invalidation_risk, parsed_rows[rep].id, c.cid, rep))
        elif c.is_meaningful_change:
            rep = c.primary_rep
            inv_scored.append((c.change_score, parsed_rows[rep].id, c.cid, rep))
    inv_scored.sort(key=lambda t: (-t[0], t[1]))
    invalidation_cands = [(cid, rep) for _, _, cid, rep in inv_scored]

    # 11b. Recurrence adayları: farklı örüntüleri yayarak tekrarlanan başarı/olaylar.
    rec_raw = [
        (c.recurrence_score, parsed_rows[c.primary_rep].id, c.cid, c.recurrence_pattern)
        for c in clusters
        if c.recurrence_count >= 2
    ]
    rec_raw.sort(key=lambda t: (-t[0], t[1]))
    # Aynı örüntüden art arda yığılmayı önlemek için örüntü başına katmanlı sıralama.
    pat_rank_counter: Counter[str] = Counter()
    rec_layered: list[tuple[int, float, str, int]] = []
    for sc, rid, cid, pat in rec_raw:
        layer = pat_rank_counter[pat]
        pat_rank_counter[pat] += 1
        rec_layered.append((layer, -sc, rid, cid))
    rec_layered.sort()
    recurrence_cands = [(cid, clusters[cid].primary_rep) for _, _, _, cid in rec_layered]

    # 11c. Disagreement & Exception adayları: üç alt türü dönüşümlü dengele.
    dis_a = sorted(
        [(c.disagree_low_score, parsed_rows[c.primary_rep].id, c.cid) for c in clusters if c.disagree_low_score > 0.0],
        key=lambda t: (-t[0], t[1]),
    )
    dis_b = sorted(
        [(c.disagree_high_score, parsed_rows[c.primary_rep].id, c.cid) for c in clusters if c.disagree_high_score > 0.0],
        key=lambda t: (-t[0], t[1]),
    )
    dis_c = sorted(
        [(c.exception_score, parsed_rows[c.primary_rep].id, c.cid) for c in clusters if c.exception_score >= 0.30],
        key=lambda t: (-t[0], t[1]),
    )
    disagreement_cands: list[tuple[int, int]] = []
    dis_seen: set[int] = set()
    max_dis_len = max(len(dis_a), len(dis_b), len(dis_c), 0)
    for i in range(max_dis_len):
        for bucket in (dis_a, dis_b, dis_c):
            if i < len(bucket):
                cid = bucket[i][2]
                if cid not in dis_seen:
                    dis_seen.add(cid)
                    disagreement_cands.append((cid, clusters[cid].primary_rep))

    # 11d. Scored adayları: alan çeşitliliği için alan başına katmanlı yüksek puan sıralaması.
    scored_raw = sorted(
        [(c.score_val, parsed_rows[c.primary_rep].id, c.cid) for c in clusters if c.score_val is not None],
        key=lambda t: (-t[0], t[1]),
    )
    scored_area_layer: Counter[str] = Counter()
    scored_layered: list[tuple[int, float, str, int]] = []
    for sc, rid, cid in scored_raw:
        area_n = clusters[cid].area_norm
        layer = scored_area_layer[area_n] // 2  # Bir alandan en fazla 2 kayıt sonra diğer alanlara geç.
        scored_area_layer[area_n] += 1
        scored_layered.append((layer, -sc, rid, cid))
    scored_layered.sort()
    scored_cands = [(cid, clusters[cid].primary_rep) for _, _, _, cid in scored_layered]

    # 11e. Exploration adayları: yeni alanlar ve az ziyaret edilmiş alanlarda puan-bağımsız tur.
    exp_by_area: dict[str, list[int]] = defaultdict(list)
    for c in clusters:
        exp_by_area[c.area_norm].append(c.cid)

    for area_n, cids in exp_by_area.items():
        # Önce yakın zamanda seçilmemişler, ardından deterministik günlük karıştırma.
        cids.sort(
            key=lambda cid: (
                1 if (clusters[cid].event_key in recent_selected or parsed_rows[clusters[cid].primary_rep].id in recent_selected) else 0,
                _stable_u64(f"exp-item:{draw_key}:{area_n}:{parsed_rows[clusters[cid].primary_rep].id}"),
            )
        )

    exp_area_order = sorted(
        exp_by_area.keys(),
        key=lambda an: (
            0 if an in new_areas_norm else 1,
            int(prev_area_stats.get(an, {}).get("selected_count", 0)),
            _safe_str(prev_area_stats.get(an, {}).get("last_selected_day")),
            _stable_u64(f"exp-area:{draw_key}:{an}"),
        ),
    )
    exploration_cands: list[tuple[int, int]] = []
    exp_cursors = {an: 0 for an in exp_area_order}
    active_exp_areas = list(exp_area_order)
    while active_exp_areas:
        next_active: list[str] = []
        for an in active_exp_areas:
            cur = exp_cursors[an]
            lst = exp_by_area[an]
            if cur < len(lst):
                cid = lst[cur]
                exploration_cands.append((cid, clusters[cid].primary_rep))
                exp_cursors[an] = cur + 1
                if cur + 1 < len(lst):
                    next_active.append(an)
        active_exp_areas = next_active

    # 11f. Blind adayları: skora girmemiş kayıtları öncelikleyen, her gün farklı alanlara dönen kör örnek.
    blind_tier0_by_area: dict[str, list[tuple[int, int]]] = defaultdict(list)
    blind_tier1_by_area: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for c in clusters:
        if c.unscored_rep is not None:
            blind_tier0_by_area[c.area_norm].append((c.cid, c.unscored_rep))
        else:
            blind_tier1_by_area[c.area_norm].append((c.cid, c.primary_rep))

    for area_n in sorted(all_areas.keys()):
        if blind_tier0_by_area[area_n]:
            rng.shuffle(blind_tier0_by_area[area_n])
            blind_tier0_by_area[area_n].sort(
                key=lambda pair: (
                    1 if (clusters[pair[0]].event_key in recent_selected or parsed_rows[pair[1]].id in recent_selected) else 0,
                )
            )
        if blind_tier1_by_area[area_n]:
            rng.shuffle(blind_tier1_by_area[area_n])
            blind_tier1_by_area[area_n].sort(
                key=lambda pair: (
                    1 if (clusters[pair[0]].event_key in recent_selected or parsed_rows[pair[1]].id in recent_selected) else 0,
                )
            )

    prev_blind_last: dict[str, str] = prev_history["blind_area_last_day"]
    prev_blind_cnts: dict[str, int] = prev_history["blind_area_counts"]

    def _build_blind_candidates(covered_areas_today: set[str]) -> list[tuple[int, int]]:
        ordered_areas = sorted(
            all_areas.keys(),
            key=lambda an: (
                0 if blind_tier0_by_area[an] else 1,
                prev_blind_last.get(an, ""),
                prev_blind_cnts.get(an, 0),
                1 if an in covered_areas_today else 0,
                _stable_u64(f"blind-area:{draw_key}:{an}"),
            ),
        )
        out: list[tuple[int, int]] = []
        # Önce tüm alanlardan 1. katman (skora girmemiş) round-robin, sonra 2. katman (puan-kör) round-robin.
        for tier_map in (blind_tier0_by_area, blind_tier1_by_area):
            cursors = {an: 0 for an in ordered_areas}
            active = [an for an in ordered_areas if tier_map[an]]
            while active:
                nxt: list[str] = []
                for an in active:
                    pos = cursors[an]
                    lst = tier_map[an]
                    if pos < len(lst):
                        out.append(lst[pos])
                        cursors[an] = pos + 1
                        if pos + 1 < len(lst):
                            nxt.append(an)
                active = nxt
        return out

    # 12. Seçim Motoru: 1. Geçiş (planlı bütçe) + 2. Geçiş (boş bütçeyi yeniden pay et).
    selected_cids: set[int] = set()
    selected_records: list[tuple[str, int, int]] = []  # (channel, cid, row_idx)
    actual_chars: dict[str, int] = {ch: 0 for ch in CHANNEL_ORDER}
    channel_selected_ids: dict[str, list[str]] = {ch: [] for ch in CHANNEL_ORDER}
    areas_covered_norm: set[str] = set()
    used_chars = 0

    candidates_map: dict[str, list[tuple[int, int]]] = {
        "invalidation": invalidation_cands,
        "recurrence": recurrence_cands,
        "disagreement": disagreement_cands,
        "scored": scored_cands,
        "blind": [],  # Diğer kanallar sonrası henüz dokunulmamış alanları önceliklemek için doldurulur.
        "exploration": exploration_cands,
    }
    cursors: dict[str, int] = {ch: 0 for ch in CHANNEL_ORDER}
    deferred: dict[str, list[tuple[int, int]]] = {ch: [] for ch in CHANNEL_ORDER}

    def _pick_for_channel(ch: str, channel_limit: int, max_items: int | None = None) -> int:
        nonlocal used_chars
        picked = 0
        cands = candidates_map[ch]

        # Önce önceki dilime sığmadığı için bekletilen adayları dene.
        if deferred[ch]:
            still_deferred: list[tuple[int, int]] = []
            for cid, rep_idx in deferred[ch]:
                if cid in selected_cids:
                    continue
                cost = parsed_rows[rep_idx].chars
                if (
                    (max_items is None or picked < max_items)
                    and actual_chars[ch] + cost <= channel_limit
                    and used_chars + cost <= safe_budget
                ):
                    selected_cids.add(cid)
                    selected_records.append((ch, cid, rep_idx))
                    actual_chars[ch] += cost
                    used_chars += cost
                    channel_selected_ids[ch].append(parsed_rows[rep_idx].id)
                    areas_covered_norm.add(clusters[cid].area_norm)
                    picked += 1
                elif cost <= safe_budget - used_chars and len(still_deferred) < 64:
                    still_deferred.append((cid, rep_idx))
            deferred[ch] = still_deferred

        pos = cursors[ch]
        n_cands = len(cands)
        while pos < n_cands and (max_items is None or picked < max_items):
            cid, rep_idx = cands[pos]
            pos += 1
            if cid in selected_cids:
                continue
            cost = parsed_rows[rep_idx].chars
            if cost > safe_budget - used_chars:
                continue
            if actual_chars[ch] + cost <= channel_limit:
                selected_cids.add(cid)
                selected_records.append((ch, cid, rep_idx))
                actual_chars[ch] += cost
                used_chars += cost
                channel_selected_ids[ch].append(parsed_rows[rep_idx].id)
                areas_covered_norm.add(clusters[cid].area_norm)
                picked += 1
            else:
                if len(deferred[ch]) < 64:
                    deferred[ch].append((cid, rep_idx))
                # Bu dilim neredeyse dolduysa daha küçük uygun kayıt aramaya kısa süre devam et.
                if channel_limit - actual_chars[ch] < 24:
                    break
        cursors[ch] = pos
        return picked

    def _has_fitting_candidate(ch: str, max_cost: int) -> bool:
        if max_cost < 0:
            return False
        for cid, rep_idx in deferred[ch]:
            if cid not in selected_cids and parsed_rows[rep_idx].chars <= max_cost:
                return True
        cands = candidates_map[ch]
        pos = cursors[ch]
        n_cands = len(cands)
        while pos < n_cands:
            cid, rep_idx = cands[pos]
            if cid in selected_cids:
                pos += 1
                continue
            if parsed_rows[rep_idx].chars <= max_cost:
                cursors[ch] = pos
                return True
            pos += 1
        cursors[ch] = pos
        return False

    # 1. Geçiş: Her kanal kendi planlı payı kadar seçer.
    for ch in ("invalidation", "recurrence", "disagreement", "scored"):
        if planned_chars[ch] > 0:
            _pick_for_channel(ch, planned_chars[ch])

    candidates_map["blind"] = _build_blind_candidates(areas_covered_norm)
    for ch in ("blind", "exploration"):
        if planned_chars[ch] > 0:
            _pick_for_channel(ch, planned_chars[ch])

    # 2. Geçiş: Boş / kullanılmayan bütçeyi uygun adayları kalan kanallara yeniden pay et.
    effective_budget = dict(planned_chars)
    reallocations: list[dict[str, Any]] = []

    for _round in range(6):
        remaining = safe_budget - used_chars
        if remaining <= 0:
            break

        active_channels = [
            ch for ch in CHANNEL_ORDER
            if (ch != "scored" or has_scores) and _has_fitting_candidate(ch, remaining)
        ]
        if not active_channels:
            break

        # Adayı kalmayan kanalların boş bütçesini serbest bırak.
        freed_sources: dict[str, int] = {}
        for ch in CHANNEL_ORDER:
            if ch not in active_channels and effective_budget[ch] > actual_chars[ch]:
                freed = effective_budget[ch] - actual_chars[ch]
                effective_budget[ch] = actual_chars[ch]
                freed_sources[ch] = freed

        pool_to_distribute = safe_budget - sum(effective_budget.values())
        # Aktif kanalların kendi içlerindeki harcanmamış küçük kırıntıları da havuza ekle.
        unspent_active = {ch: max(0, effective_budget[ch] - actual_chars[ch]) for ch in active_channels}
        extra_weights = {ch: max(0.05, planned_shares[ch]) for ch in active_channels}
        granted = _apportion_budget(extra_weights, pool_to_distribute)

        if pool_to_distribute > 0:
            for ch in active_channels:
                if granted[ch] > 0:
                    effective_budget[ch] += granted[ch]
            reallocations.append(
                {
                    "round": _round + 1,
                    "freed_by_channel": freed_sources,
                    "granted_by_channel": {ch: granted[ch] for ch in active_channels if granted[ch] > 0},
                }
            )

        progress = 0
        for ch in active_channels:
            progress += _pick_for_channel(ch, effective_budget[ch])

        # Oransal pay tek bir kaydı karşılamaya yetmediyse en az dolmuş aktif kanala öncelik ver.
        if progress == 0:
            remaining = safe_budget - used_chars
            # Tüm kalan bütçeyi en düşük doluluk oranlı uygun kanallara sırayla aç.
            active_sorted = sorted(
                active_channels,
                key=lambda ch: (
                    actual_chars[ch] / max(1.0, planned_chars[ch]),
                    CHANNEL_ORDER.index(ch),
                ),
            )
            greedy_progress = 0
            for ch in active_sorted:
                rem_now = safe_budget - used_chars
                if rem_now <= 0:
                    break
                before = actual_chars[ch]
                got = _pick_for_channel(ch, actual_chars[ch] + rem_now, max_items=1)
                if got > 0:
                    added = actual_chars[ch] - before
                    if actual_chars[ch] > effective_budget[ch]:
                        effective_budget[ch] = actual_chars[ch]
                    reallocations.append(
                        {
                            "round": _round + 1,
                            "freed_by_channel": freed_sources,
                            "granted_by_channel": {ch: added},
                            "mode": "kalan_butce_tamamlama",
                        }
                    )
                    greedy_progress += got
            if greedy_progress == 0:
                break
        elif sum(unspent_active.values()) == 0 and pool_to_distribute == 0:
            break

    # Tüketilmeyen hedefleri gerçekleşen sınıra hizala (rapor tutarlılığı için).
    reallocated_chars: dict[str, int] = {}
    for ch in CHANNEL_ORDER:
        if not _has_fitting_candidate(ch, safe_budget - used_chars):
            reallocated_chars[ch] = actual_chars[ch]
        else:
            reallocated_chars[ch] = max(actual_chars[ch], effective_budget[ch])

    redistributed_chars = sum(max(0, actual_chars[ch] - planned_chars[ch]) for ch in CHANNEL_ORDER)

    # 13. İzlenebilir seçim nedenlerini ve JSON uyumlu raporu oluştur.
    def _build_reason(ch: str, c: _Cluster, r: _RowInfo) -> tuple[list[str], str]:
        sigs: list[str] = []
        parts: list[str] = []

        if ch == "invalidation":
            if c.invalidation_risk > 0.0:
                sigs.append("karar_gecersizlesme_riski")
                sigs.extend(c.invalidation_reasons)
                parts.append(
                    f"'{c.area}' alanındaki yeni anlamlı değişiklik bu kararı geçersiz kılabilir."
                )
            if c.is_meaningful_change:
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
            if c.disagree_low_score >= c.disagree_high_score and c.disagree_low_score > 0.0:
                sigs.append("dusuk_puan_yuksek_sinyal_anlasmazligi")
                parts.append(
                    "İkincil puanı düşük olmasına karşın bağımsız yapısal sinyalleri yüksek (düşük puan veto değil)."
                )
            elif c.disagree_high_score > 0.0:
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

        if len(c.member_indices) > 1:
            sigs.append("tekillestirilmis_olay_temsilcisi")
            parts.append(f"Aynı olaydaki {len(c.member_indices)} ilişkili kaydı temsilen seçildi.")

        return sigs, " ".join(parts)

    ids: list[str] = []
    selections_report: list[dict[str, Any]] = []
    for ch, cid, rep_idx in selected_records:
        c = clusters[cid]
        r = parsed_rows[rep_idx]
        ids.append(r.id)
        sigs, reason_text = _build_reason(ch, c, r)
        selections_report.append(
            {
                "id": r.id,
                "doc_id": r.doc_id,
                "area": r.area,
                "kind": r.kind,
                "date": r.date_str,
                "event_key": c.event_key,
                "cluster_size": len(c.member_indices),
                "channel": ch,
                "chars": r.chars,
                "score": r.score,
                "signals": sigs,
                "reason": reason_text,
            }
        )

    channels_report: dict[str, dict[str, Any]] = {}
    for ch in CHANNEL_ORDER:
        ch_actual = actual_chars[ch]
        channels_report[ch] = {
            "planned_share": round(planned_shares[ch], 4),
            "planned_chars": planned_chars[ch],
            "reallocated_chars": reallocated_chars[ch],
            "actual_chars": ch_actual,
            "actual_share": round(ch_actual / safe_budget, 4) if safe_budget > 0 else 0.0,
            "actual_used_share": round(ch_actual / used_chars, 4) if used_chars > 0 else 0.0,
            "selected_count": len(channel_selected_ids[ch]),
            "selected_ids": list(channel_selected_ids[ch]),
        }

    report: dict[str, Any] = {
        "day": day_iso,
        "regime": regime,
        "signals": {
            "activity_level": round(activity_level, 4),
            "change_signal": round(change_signal, 4),
            "recurrence_signal": round(recurrence_signal, 4),
            "novelty_signal": round(novelty_signal, 4),
            "disagreement_signal": round(disagreement_signal, 4),
            "meaningful_change_docs": len(changed_docs),
            "invalidated_decision_candidates": invalidated_decision_count,
            "genuine_recurring_clusters": genuine_recurring_count,
            "new_areas": sorted(new_areas),
            "collapsed_duplicates": n_rows - n_clusters,
            "total_rows": n_rows,
            "unique_events": n_clusters,
        },
        "budget": {
            "total_chars": safe_budget,
            "used_chars": used_chars,
            "remaining_chars": safe_budget - used_chars,
            "utilization": round(used_chars / safe_budget, 4) if safe_budget > 0 else 0.0,
            "redistributed_chars": redistributed_chars,
        },
        "channels": channels_report,
        "reallocations": reallocations,
        "selections": selections_report,
        "areas_covered": sorted({all_areas[an] for an in areas_covered_norm}),
    }

    # 14. Sonraki gün için JSON uyumlu geçmişi (next_history) üret.
    next_docs: dict[str, dict[str, Any]] = {
        dk: {
            "hashes": list(dv["hashes"]),
            "last_day": dv["last_day"],
            "area": dv["area"],
        }
        for dk, dv in prev_docs.items()
    }
    for dk, (hashes_list, area_disp) in doc_current_hashes.items():
        next_docs[dk] = {
            "hashes": hashes_list,
            "last_day": day_iso,
            "area": area_disp,
        }

    next_area_stats: dict[str, dict[str, Any]] = {
        ak: dict(av) for ak, av in prev_area_stats.items()
    }
    for area_n in all_areas:
        st = next_area_stats.get(area_n)
        if st is None:
            next_area_stats[area_n] = {
                "seen_days": 1,
                "selected_count": 0,
                "last_selected_day": "",
                "first_seen_day": day_iso,
            }
        else:
            st["seen_days"] = int(st.get("seen_days", 0)) + 1

    next_blind_last = dict(prev_blind_last)
    next_blind_cnts = dict(prev_blind_cnts)
    next_recent = dict(recent_selected)

    for ch, cid, rep_idx in selected_records:
        c = clusters[cid]
        r = parsed_rows[rep_idx]
        st = next_area_stats[c.area_norm]
        st["selected_count"] = int(st.get("selected_count", 0)) + 1
        st["last_selected_day"] = day_iso
        if ch == "blind":
            next_blind_last[c.area_norm] = day_iso
            next_blind_cnts[c.area_norm] = int(next_blind_cnts.get(c.area_norm, 0)) + 1
        next_recent[c.event_key] = day_iso
        next_recent[r.id] = day_iso

    if len(next_recent) > _MAX_HISTORY_RECENT:
        newest_keys = sorted(next_recent.items(), key=lambda kv: (kv[1], kv[0]), reverse=True)[:_MAX_HISTORY_RECENT]
        next_recent = dict(newest_keys)

    next_patterns: dict[str, dict[str, Any]] = {
        pk: dict(pv) for pk, pv in prev_patterns.items()
    }
    for pat, cids in pattern_clusters.items():
        if len(cids) >= 2:
            prev_p = next_patterns.get(pat)
            prev_cnt = int(prev_p["count"]) if prev_p else 0
            next_patterns[pat] = {
                "count": max(prev_cnt, len(cids)),
                "last_day": day_iso,
            }
    if len(next_patterns) > _MAX_HISTORY_PATTERNS:
        top_pats = sorted(
            next_patterns.items(),
            key=lambda kv: (kv[1]["last_day"], kv[1]["count"], kv[0]),
            reverse=True,
        )[:_MAX_HISTORY_PATTERNS]
        next_patterns = dict(top_pats)

    next_history: dict[str, Any] = {
        "version": 1,
        "last_day": day_iso,
        "docs": next_docs,
        "area_stats": next_area_stats,
        "blind_area_last_day": next_blind_last,
        "blind_area_counts": next_blind_cnts,
        "recent_selected": next_recent,
        "pattern_history": next_patterns,
    }

    return ids, report, next_history
