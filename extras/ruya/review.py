"""Evidence checks shared by the local review and the reproducible benchmark."""
from __future__ import annotations
import hashlib
import json

import weekly
import task_audit


def digest(value):
    blob = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def settings_digest(cfg):
    """The places a packet belongs to. Grants are asked live, and another model or program changes no evidence."""
    return digest({key: cfg.get(key) for key in ("version", "vault", "state", "project", "private", "trial",
                                                 "skill", "auto_dir", "research_dir")})


def note_key(key, text):
    return digest(["local-note", key, text])


def sessions(messages):
    """One digest for each scanned transcript. Claude Code deletes the old ones, about 30 days after their last row."""
    ids = {}
    for m in messages:
        ids.setdefault(m["session"], []).append(m["id"])
    return {key: digest(rows) for key, rows in ids.items()}


def same_chat(view, scanned):
    """Whether the live chat holds nothing the scan did not. A transcript may be gone, a new or changed one may not."""
    return sessions(view["messages"]).items() <= scanned.items()


def provenance(private, seen, load):
    """What each evidence ID of the automatic weekly packets stands for: a place in a note, or a chat message.

    load(path, digest) reads one local JSON file. seen holds the chat messages of closed weeks.
    """
    known = {key: [] for key in seen}
    for file in private.glob("weekly-*/packet.json") if private.exists() else ():
        try:
            status = load(file.with_name("status.json"), None)
            data = load(file, status["counts"].get("packet_sha256") or "" if "version" in status else None)
            automation = data["automation"]
            places = {key: [dict(place, text=data["notes"][key])] for key, place in automation["mapping"].items()}
            known.update({key: [] for key in automation.get("messages", ())})
            # Decisions are kept under the hashed ID, an open packet uses its own short one.
            known.update({(data["batch"], key): place for key, place in places.items()})
            known.update({note_key(key, data["notes"][key]): place for key, place in places.items()})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # Reviewed by hand, or unreadable: nobody can say where its evidence came from.
    return known


def places(item, known, batch=None):
    """The note places behind a stored topic, or None when one of them is unknown."""
    found = [known.get((batch, key), known.get(key)) for key in item.get("source_ids") or [None]]
    return None if None in found else [ref for place in found for ref in place]


def withheld(item):
    """The name of a topic whose own words may not be printed. It stays the same until the decision."""
    return "Gizli konu " + digest(["withheld", item["source_ids"], item["topic"]])[:12]


def _plain(value, cap):
    return (isinstance(value, str) and 0 < len(value) <= cap and value.strip()
            and not any(ord(ch) < 32 for ch in value) and weekly._mask(value) == value)


def check(preview, candidates, notes):
    """Check structure and attribution, not semantic truth. Never write the input."""
    if not isinstance(candidates, list) or len(candidates) > 500 or not isinstance(notes, dict):
        raise ValueError("Invalid review")
    messages = {m["id"]: m for m in preview["messages"]}
    if any(not isinstance(k, str) or not 0 < len(k) <= 200 or k in messages or
           not isinstance(v, str) or not v.strip() for k, v in notes.items()):
        raise ValueError("Invalid evidence")
    groups = dict(proposals=[], open=[], uncertain=[], excluded=[])
    seen = set()
    for i, raw in enumerate(candidates):
        def skip(code):
            groups["excluded"].append(dict(index=i, code=code))
        fields = ("topic", "kind", "reason", "action", "confidence", "source_ids")
        if not isinstance(raw, dict) or not all(k in raw for k in fields):
            skip("missing_field")
            continue
        item = {k:raw[k] for k in fields}
        kind, ids = item["kind"], item["source_ids"]
        if (kind not in weekly.KINDS or item["confidence"] not in ("high", "medium", "low")
                or not all(_plain(item[k], n) for k, n in (("topic",160), ("reason",1200), ("action",1200)))):
            skip("invalid_or_sensitive")
            continue
        topic = weekly._topic(item["topic"])
        if not topic or topic in seen or not weekly.filter_rejected(preview, [item]):
            skip("duplicate_or_decided")
            continue
        if not isinstance(ids,list) or not ids or not all(isinstance(k,str) and
                (k in notes or k in messages) for k in ids):
            skip("unknown_evidence")
            continue
        ids = item["source_ids"] = list(dict.fromkeys(ids))
        refs = [messages[k] for k in ids if k in messages]
        users = {r["session"] for r in refs if r["role"] == "user"}
        origins = {r["session"] for r in refs}
        docs = {digest(" ".join(notes[k].casefold().split())) for k in ids if k in notes}
        texts = docs | {digest(" ".join(r["text"].casefold().split())) for r in refs}
        if ((kind == "rule" and len(users) < 2)
                or (kind == "stale" and not (docs and users))
                or (kind in ("link","skill") and (len(origins)+len(docs) < 2 or len(texts) < 2)
                    and not (kind == "skill" and weekly.asked_again(refs)))
                or (kind == "merge" and (not docs or len(texts) < 2))
                or (kind == "learning" and not (users or docs))
                or (not docs and not users)):
            skip("insufficient_evidence")
            continue
        if item["confidence"] == "low":
            group = "uncertain"
        elif kind == "open":
            group = "open"
        else:
            group = "proposals"
        if group != "open" and len(groups["proposals"])+len(groups["uncertain"]) >= 20:
            skip("limit")
            continue
        seen.add(topic)
        groups[group].append(item)
    return groups


def safe_notes(packet):
    notes = packet.get("notes", {})
    if not isinstance(notes,dict) or any(not _plain(k,160) or not isinstance(v,str) or len(v)>4000
            or not _plain(" ".join(v.split()),4000) for k,v in notes.items()):
        raise ValueError("Use short sanitized local evidence only")
    return notes


def bind_automatic(view, packet, validator, vault, state, private):
    """Rebuild the reviewed subset and recheck the original live note spans."""
    meta = packet["automation"]
    ids = meta["messages"]
    wanted = set(ids)
    # Older packets do not name their transcripts.
    if ((view["batch"] != packet["batch"] and not same_chat(view, meta.get("sessions", {}))) or not isinstance(ids,list)
            or len(ids) != len(wanted) or not all(weekly.ID.fullmatch(k) for k in ids)):
        raise ValueError("Changed automatic review")
    validator.renew(vault,state,private,meta["mapping"])
    selection = [m for m in view["messages"] if m["id"] in wanted]
    filtered = validator.filter_messages(vault,state,private,selection) if selection else []
    notes, mapping = meta["notes"], meta["mapping"]
    if ([m["id"] for m in filtered] != ids or digest(filtered) != meta["chat_hash"]
            or {n["id"]:n["text"] for n in notes} != packet["notes"]
            or set(mapping) != set(packet["notes"])
            or not validator.guard(vault,state,private,notes,mapping,filtered)):
        raise PermissionError("Evidence no longer available")
    return dict(view, batch=packet["batch"], messages=filtered, chars=sum(len(m["text"]) for m in filtered),
                sessions=len({m["session"] for m in filtered}), checked_packet=digest(packet))


def prepare(view, packet, shown=lambda item: True):
    """shown says whether the stored topic of a deferred item may be printed now."""
    if "automation" in packet and view.get("checked_packet") != digest(packet):
        raise PermissionError("Automatic packet requires source checks")
    if packet["batch"] != view["batch"]:
        raise ValueError("Preview changed")
    notes = safe_notes(packet)
    groups = check(view, packet["candidates"], notes)
    audit = task_audit.validate(notes,view["messages"],packet.get("audit",[]),groups["open"])
    mapping = {k:note_key(k,v) for k,v in notes.items()}
    rows = []
    # Revisit deferred items even without new messages, never credit them as new evidence.
    pending = {weekly._topic(d["topic"]):d for d in view["pending"]}
    for name in ("proposals", "open", "uncertain"):
        for item in groups[name]:
            topic = weekly._topic(item["topic"])
            if topic in pending:
                raise ValueError("Resolve pending item separately")
            ids = [mapping.get(k,k) for k in item["source_ids"]]
            rows.append(dict(topic=item["topic"],kind=item["kind"],source_ids=ids,group=name))
    for old in pending.values():
        rows.append(dict(topic=old["topic"], kind=old["kind"], source_ids=old["source_ids"], group="pending",
                         **({} if shown(old) else {"label": withheld(old)})))
    rid = digest([view["project"], view["batch"], packet, rows])
    held = [dict(topic=_name(r),kind=r["kind"]) for r in rows if r["group"] == "pending"]
    result = dict(**groups, audit=audit, pending=held, review_id=rid, decision_order=[_name(r) for r in rows])
    if "research" in packet:
        import overlap
        research = packet["research"]
        if not isinstance(research,list) or len(research)>100 or any(
                not isinstance(row,dict) or set(row)!={"target","reason","action"}
                or not all(_plain(value,1200) for value in row.values()) for row in research):
            raise ValueError("Only short local research summaries")
        result["possible_overlap"] = overlap.suggest(research, groups["proposals"]+groups["open"]+groups["uncertain"])
    return result, rows, tuple(mapping.values())


def _name(row):
    return row.get("label", row["topic"])


def decisions_for(result, rows, answers):
    if result["review_id"] != answers["review_id"] or result["excluded"]:
        raise ValueError("Stale review or unresolved exclusions")
    choices = answers["decisions"]
    if not isinstance(choices,list) or len(choices) != len(rows):
        raise ValueError("Incomplete decisions")
    saved = []
    for row, choice in zip(rows, choices):
        if choice["topic"] != _name(row) or (row["group"] == "uncertain" and choice["decision"] != "reject"):
            raise ValueError("Review order or evidence")
        saved.append(dict(topic=row["topic"], kind=row["kind"], source_ids=row["source_ids"],
                          decision=choice["decision"], reason=choice["reason"]))
    return saved
