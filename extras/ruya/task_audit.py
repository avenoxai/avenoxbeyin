"""Count explicit open items in selected evidence, without deciding what happened."""
import hashlib
import re

MARK = re.compile(r"(?i)(?:^\s*(?:[-*+]|\d+[.)])?\s*\[\s\]|\b(?:açık(?:\s+iş(?:ler)?)?|sıradaki|bekliyor|next|todo|open|pending)(?=\s|[.:]|$)|\bstatus:\s*(?:active|in_progress)\b)")
STATES = ("tracked", "closed", "parked", "missing", "uncertain")


def inventory(notes):
    items = []
    for key, text in sorted(notes.items()):
        fence = ""
        for n, raw in enumerate(text.splitlines(),1):
            line = raw.strip()
            if line.startswith(("\x60\x60\x60","~~~")):
                fence = "" if fence == line[:3] else fence or line[:3]
                continue
            if fence or not MARK.search(line) or re.match(r"(?i)^(?:[-*+]\s*)?\[x\]",line):
                continue
            tag = hashlib.sha256(f"{key}\0{n}\0{line}".encode()).hexdigest()[:16]
            items.append(dict(id=tag,source=key,line=n))
    return items


def validate(notes, messages, audit, open_items):
    tasks = {t["id"]:t for t in inventory(notes)}
    if not isinstance(audit,list) or len(audit) != len(tasks):
        raise ValueError("Incomplete task audit")
    known = set(notes) | {m["id"] for m in messages}
    counts = dict.fromkeys(STATES,0)
    seen = set()
    proposals = {p["topic"]:p["source_ids"] for p in open_items}
    for row in audit:
        key, state, refs = row["id"], row["disposition"], row["source_ids"]
        if key in seen or key not in tasks or state not in STATES:
            raise ValueError("Unknown or duplicate task")
        source = tasks[key]["source"]
        if (not isinstance(refs,list) or not refs or not set(refs) <= known or source not in refs):
            raise ValueError("Missing task evidence")
        if state == "missing" and source not in proposals.get(row.get("topic"),()):
            raise ValueError("Missing open proposal")
        if state == "closed" and len(set(refs)) < 2:
            raise ValueError("Closing evidence required")
        seen.add(key)
        counts[state] += 1
    return dict(total=len(tasks), **counts)
