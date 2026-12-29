"""Advisory triage with the existing offline E5 worker. No network or cache writes."""
import json
import math
import re
import sqlite3

from delivery import _ruya3_guard


def compare(item, hits, encoder):
    # A cosine score cannot establish logical entailment, cancellation or consent.
    # Bound both work and text. Avoid classifying a truncated passage as unrelated.
    if not hits or len(hits)>8:
        return "uncertain"
    texts = [item["target"] + " " + item["action"]]
    for _, (heading, line, _) in hits:
        if len(line)>2400:
            return "uncertain"
        # Keep the whole line across a bounded set of windows. A single close
        # match anywhere keeps this in the uncertain group, never a clearance.
        window = heading[-100:]
        for sentence in re.split(r"(?<=[.!?])\s+",line):
            if len(window)+len(sentence)>=480:
                if window.strip():texts.append(window)
                window = ""
            window += " " + sentence
        texts.append(window)
    if len(texts)>25 or any(not t.strip() or len(t)>480 for t in texts):
        return "uncertain"
    vectors = encoder.encode(texts, role="passage")
    if len(vectors)!=len(texts):
        return "uncertain"
    for vector in vectors:
        norm = math.fsum(x*x for x in vector)
        if len(vector)!=len(vectors[0]) or not (.98 <= norm <= 1.02):
            return "uncertain"
    best = max(math.fsum(x*y for x,y in zip(vectors[0],v)) for v in vectors[1:])
    return "distant" if best < .83 else "uncertain"


def review_open(c, vault, state, home, encoder, current):
    import queue_store
    rows = c.execute("SELECT id,body,snapshot FROM cards WHERE state IN ('offered','small','ready') "
                     "ORDER BY created DESC LIMIT 12").fetchall()
    remaining = 3
    scan = None
    for key, raw, snap in rows:
        if not remaining or not current():
            break
        try:
            item = json.loads(raw)
            # Reuse a scan only to skip cards. A comparison always gets its own live check.
            if scan is not None and scan.inspect(key, item, snap)["reason"] != "overlap":
                continue
            check = _ruya3_guard(c, vault, state)
            info = check.inspect(key, item, snap)
            if info["reason"] != "overlap" or not check.comparable(info["hits"]):
                scan = check
                continue
            scan = None
            remaining -= 1
            result = compare(item, info["hits"], encoder)
            if current():
                with c:
                    queue_store.record_review(c,vault,home,key,info["token"],result)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error, ArithmeticError):
            # The view already reports the unresolved match, including on timeout.
            scan = None
            continue
