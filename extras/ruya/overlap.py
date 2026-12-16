"""Explainable local overlap hints. No model, disk writes, decisions or suppression.

Indices are zero-based in their original lists. Prefix matches are deliberately
approximate in Turkish and may include conflicting proposals. Inspect both cards.
"""
from __future__ import annotations

from itertools import combinations, product
import re
import unicodedata

# Ignore calendar words and common proposal boilerplate.
_SKIP = {word[:5] for word in """
ocak şubat mart nisan mayıs haziran temmuz ağustos eylül ekim kasım aralık
ama ayrı açık aynı ancak bir bu daha diğer durum eski geri göre gün hangi
için iki ilgili iş kadar karar kaydı kayıt liste neden olan olarak
oldu öner önce proje sonra tamam tarih tek yeni yeniden yalnız veya ve tüm var yok
""".split()}


def _words(text):
    normalized = unicodedata.normalize("NFKC", text).replace("I", "ı").casefold().replace("i\u0307", "i")
    return re.findall(r"[^\W_]+", normalized)


def _terms(words):
    # A short prefix handles common case suffixes. Keep alphanumeric IDs exact.
    return {word if not word.isalpha() else word[:5] for word in words
            if len(word) >= 3 and not word.isdecimal()
            and word not in _SKIP and word[:5] not in _SKIP}


def _prepare(items, title):
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError("Select up to 100 items per group.")
    rows = []
    for index, item in enumerate(items):
        fields = (title, "reason", "action")
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and
                0 < len(item[k]) <= 4000 and item[k].strip() for k in fields):
            raise ValueError("A title, reason and action are required.")
        title_words = _words(item[title])
        heading = _terms(title_words)
        terms = heading | _terms(_words(item["reason"] + " " + item["action"]))
        rows.append((index, title_words, heading, terms))
    return rows


def _pair(a, b, pair):
    left, title_a, head_a, words_a = a
    right, title_b, head_b, words_b = b
    common = len(words_a & words_b)
    titles = len(head_a & head_b)
    coverage = 100 * common // max(1, min(len(words_a), len(words_b)))
    if title_a == title_b and titles and common >= 2:
        reason = "same_title"
    elif titles >= 2 and (titles >= 3 or common >= 4):
        reason = "shared_title"
    elif titles and common >= 4 and coverage >= 25:
        reason = "shared_context"
    else:
        return None
    return dict(pair=pair, left=left, right=right, reason=reason,
                shared_title=titles, shared_terms=common, containment_pct=coverage)


def suggest(research, weekly_items):
    """Return hints only, never the selected content. Coverage uses the smaller term set."""
    cards = _prepare(research, "target")
    week = _prepare(weekly_items, "topic")
    result = []
    for pair, candidates in (("research_research", combinations(cards, 2)),
                             ("research_weekly", product(cards, week))):
        for a, b in candidates:
            hint = _pair(a, b, pair)
            if hint:
                result.append(hint)
    return result
