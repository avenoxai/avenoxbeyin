"""Daily research ranking across independent local lanes and optional V3 Jev."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
import threading
import time
import types
from collections import defaultdict
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from embedding import EmbeddingError
from ruya_settings import cleared

FACETS = {
    "direct": "Which candidate provides directly relevant evidence for the same decision or subject as the anchor?",
    "exception": "Which candidate directly documents a criterion, changed decision, conflict or exception for the anchor subject?",
    "complement": "Which candidate independently supplies a complementary observation or transferable method related to the anchor, with original scope preserved?",
}
CONFIG = ("base_url", "env_file", "model", "mode", "features", "provider", "timeout",
          "max_candidates", "max_questions", "max_input_chars", "rubric_version", "cache_ttl")
DAILY_TIMEOUT_SECONDS = 5.0


def _link_key(value):
    raw = str(value).split("|", 1)[0].split("#", 1)[0].strip().removeprefix("[[").removesuffix("]]")
    return PurePosixPath(raw.replace("\\", "/")).stem.casefold() if raw else ""


def _query(chunk):
    """Search text for the local E5 worker. Give it only what a prompt could show."""
    terms = [chunk.title, chunk.section, " ".join(chunk.text.split())[:400]]
    return "\n".join(dict.fromkeys(str(term) for term in terms if term))


def _dedup(values):
    return list(dict.fromkeys(values))


def _local(corpus, embedding, focus_ids, retry_ids):
    chunks = {chunk.id: chunk for chunk in corpus.chunks()}
    session = corpus.remote_session()
    shown = {ident: corpus.get_chunk(ident, True, session=session) for ident in _dedup(focus_ids) if ident in chunks}
    anchors = [chunks[ident] for ident, safe in shown.items() if safe and safe.text.strip()]
    if not anchors:
        return chunks, {}, {}, None

    path_docs, docs, links = defaultdict(set), defaultdict(list), {}
    for chunk in chunks.values():
        docs[chunk.doc_id].append(chunk)
        for name in (chunk.title, chunk.path):
            path_docs[_link_key(name)].add(chunk.doc_id)
    for chunk in chunks.values():
        resolved = set()
        for target in chunk.links:
            doc_ids = path_docs.get(_link_key(target), set())
            if len(doc_ids) == 1:
                resolved.update(doc_ids)
        links[chunk.id] = resolved

    width = max(8, min(24, round(len(chunks) ** .30)))
    queries = [_query(shown[chunk.id]) for chunk in anchors]
    semantic_error = None
    try:
        vector_rows = embedding.search_batch(queries, width + len(anchors)) if embedding else [[] for _ in anchors]
    except (EmbeddingError, OSError, ValueError) as exc:
        vector_rows = [[] for _ in anchors]
        semantic_error = type(exc).__name__

    anchor_ids = {anchor.id for anchor in anchors}
    excluded = anchor_ids
    scores, lanes = {}, {}
    for anchor, query, nearest in zip(anchors, queries, vector_rows, strict=True):
        def valid(ident):
            return ident in chunks and ident not in excluded

        word_hits = corpus.search(shown[anchor.id].title + " " + query[:180], limit=width + len(anchors))
        text_ids = _dedup(hit.id for hit in word_hits if valid(hit.id))[:width]
        vectors = {ident: round(float(score), 6) for ident, score in nearest if valid(ident)}
        vectors = dict(list(vectors.items())[:width])
        linked_docs = links[anchor.id]
        outgoing = [chunk.id for doc in sorted(linked_docs) for chunk in docs.get(doc, ())]
        incoming = [ident for ident, siblings in links.items() if anchor.doc_id in siblings]
        linked = [ident for ident in _dedup(outgoing + incoming) if valid(ident)][:width]
        nearby = sorted(docs[anchor.doc_id], key=lambda chunk: (abs(chunk.start - anchor.start), chunk.id))
        neighbors = [chunk.id for chunk in nearby if valid(chunk.id)][:3]
        retry = [ident for ident in _dedup(retry_ids)
                 if valid(ident) and ident in set(text_ids) | set(vectors) | set(linked) | set(neighbors)]
        order = {"text": text_ids, "semantic": list(vectors), "links": linked,
                 "nearby": neighbors, "retry": retry}
        contributions = defaultdict(float)
        for lane, weight in (("text", 1), ("semantic", 1), ("links", 1.15), ("nearby", .5), ("retry", .35)):
            for position, ident in enumerate(order[lane], 1):
                contributions[ident] += weight / (5 + position)
        for ident, value in contributions.items():
            scores[ident] = max(scores.get(ident, 0.0), value)
        lanes[anchor.id] = {"text": text_ids, "semantic": vectors, "links": linked,
                            "nearby": neighbors, "retry": retry,
                            "ordered": sorted(contributions, key=lambda ident: (-contributions[ident], ident))}
    return chunks, lanes, scores, semantic_error


def _digest(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _endpoint_allowed(endpoint):
    parsed = urlsplit(endpoint)
    return (parsed.scheme == "https" and parsed.netloc == "api.typesafe.ai" and
            parsed.path == "/v1/systemone" and not parsed.query and not parsed.fragment)


def _get_client(vault):
    vault_path = Path(vault).absolute()
    claude_dir = vault_path / ".claude"
    scripts_dir = claude_dir / "scripts"
    for directory in (vault_path, claude_dir, scripts_dir):
        meta = directory.lstat()
        if (not stat.S_ISDIR(meta.st_mode) or stat.S_ISLNK(meta.st_mode)
                or getattr(meta, "st_reparse_tag", 0) or directory.resolve(strict=True) != directory):
            raise ValueError("unsafe client path")
    client_path = scripts_dir / "beyin_v3_jev_client.py"
    before = client_path.lstat()
    if (not stat.S_ISREG(before.st_mode) or stat.S_ISLNK(before.st_mode)
            or getattr(before, "st_reparse_tag", 0) or before.st_nlink != 1
            or client_path.resolve(strict=True) != client_path):
        raise ValueError("unsafe client path")
    flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0)
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(os.open(client_path, flags), "rb") as handle:
        after = os.fstat(handle.fileno())
        if (not os.path.samestat(before, after) or not stat.S_ISREG(after.st_mode)
                or after.st_nlink != 1):
            raise ValueError("unsafe client path")
        source = handle.read()
    module = types.ModuleType("ruya_ranking_jev_client")
    module.__file__ = str(client_path)
    module.__package__ = ""
    exec(compile(source, str(client_path), "exec"), module.__dict__)
    return module


def _score_packet(client, live_state, experiment_state, tools, policy, active, query, group,
                  aliases, versions, anchor, timeout_seconds):
    ids = [aliases[card["id"]] for card in group]
    cancelled = threading.Event()
    finished = threading.Event()
    dispatched = threading.Event()
    verification_times = []

    def is_active():
        if cancelled.is_set() or not active():
            cancelled.set()
            return False
        return True

    def guard():
        if not is_active() or client.killed(live_state) or client.inspect_config(live_state) != policy:
            return False
        started = time.monotonic()
        try:
            latest = {row["id"]: _digest(row) for row in tools.fresh_packet([anchor, *ids])}
        except (OSError, ValueError, RuntimeError):
            return False
        finally:
            verification_times.append(time.monotonic() - started)
        return is_active() and latest == versions

    deadline = time.monotonic() + timeout_seconds

    def transport(endpoint, body, key, timeout):
        if not is_active() or finished.is_set():
            raise ValueError("trial_not_active" if cancelled.is_set() else "deadline_exceeded")
        if not _endpoint_allowed(endpoint):
            raise ValueError("provider_endpoint_mismatch")
        remaining = min(timeout, deadline - time.monotonic())
        if remaining <= 0:
            raise ValueError("deadline_exceeded")
        # The client has just asked guard() and its copied settings. The user's own switch and grants come last.
        missing = cleared(lambda: not client.killed(live_state) and client.inspect_config(live_state) == policy, is_active)
        if missing:
            raise ValueError("configuration_changed" if missing == "source" else "trial_not_active")
        dispatched.set()
        return client._transport(endpoint, body, key, remaining)

    try:
        if is_active():
            result = client.evaluate(
                experiment_state, query, group, facets=list(FACETS.values()), purpose="retrieval",
                scope="ruya-daily", source_versions={"anchor": versions[anchor]} | {
                    card["id"]: versions[aliases[card["id"]]] for card in group},
                source_guard=guard, transport=transport,
            )
        else:
            result = {"degraded": True}
    finally:
        # A timed-out client worker can still be doing its preflight. It cannot start
        # a transmission after this packet evaluation has returned.
        finished.set()

    safe = guard()
    diagnostics = result.get("diagnostics", [])
    if not safe:
        reason = "trial_not_active" if cancelled.is_set() else "source_or_dependency_changed"
        diagnostics = _dedup([*diagnostics, reason])
    by_facet = {}
    if safe and not result.get("degraded"):
        by_facet = {facet: {aliases[key]: value for key, value in
                          result.get("facet_scores", {}).get(i, {}).items()}
                    for i, facet in enumerate(FACETS)}
    status = "scored" if any(by_facet.values()) else "unscored"
    packet = {
        "anchor": anchor, "ids": ids, "status": status, "facet_scores": by_facet,
        "http_requests": int(dispatched.is_set()), "client_requests": result.get("http_requests", 0),
        "latency_ms": result.get("latency_ms", 0),
        "verification_ms": round(1000 * sum(verification_times), 1),
        "cache_hit": result.get("cache_hit", False), "diagnostics": diagnostics,
        "usage": result.get("usage", {}), "reported_model": result.get("reported_model"),
    }
    return packet, cancelled.is_set(), status == "unscored" and (result.get("degraded") or not safe)


def _remote(client, live_state, experiment_state, tools, lanes, report, active):
    def cancel(phase):
        report.update(status="cancelled", reason="trial_not_active", cancellation_phase=phase)

    if not active():
        cancel("before_remote")
        return {}, []
    if client.killed(live_state):
        report["status"] = "disabled"
        return {}, []
    policy = client.inspect_config(live_state)
    config = client.load_config(live_state)
    if not policy["valid"] or config["mode"] == "off" or "context" not in config["features"]:
        report["status"] = "disabled"
        return {}, []
    if config["provider"] != "typesafe":
        report["status"] = "provider_not_typesafe"
        return {}, []
    target = client._endpoint(client._environment(config).get("TYPESAFE_BASE_URL", config["base_url"]))
    if not _endpoint_allowed(target):
        report["status"] = "provider_endpoint_mismatch"
        return {}, []

    experiment_state.mkdir()
    daily_config = {key: config[key] for key in CONFIG if config.get(key)}
    timeout_seconds = max(config["timeout"], DAILY_TIMEOUT_SECONDS)
    daily_config["timeout"] = timeout_seconds
    (experiment_state / "jev.json").write_text(json.dumps(daily_config), encoding="utf-8")
    report["timeout_seconds"] = timeout_seconds
    report["status"] = config["mode"]
    scores, retry = {}, []
    for anchor, entry in lanes.items():
        if not active():
            cancel("before_anchor")
            break
        planned = entry["ordered"]
        # A complete locally verified pass produces the available remote shortlist.
        got = {row["id"]: row for row in tools.packet([anchor, *planned])}
        if anchor not in got:
            report["unavailable_anchors"].append(anchor)
            continue
        candidates = [ident for ident in planned if ident in got and got[ident]["text"].strip()]
        report["local_only"].update(set(planned) - set(candidates))
        if not candidates or not got[anchor]["text"].strip():
            continue
        anchor_row = got[anchor]
        query = json.dumps({"title": anchor_row["title"], "passage": anchor_row["text"]},
                           ensure_ascii=False)
        cards, aliases = [], {}
        for number, ident in enumerate(candidates):
            row = got[ident]
            key = f"candidate{number}"
            aliases[key] = ident
            cards.append({"id": key, "title": row["title"], "statement": row["text"],
                          "scope": "daily research", "domains": []})
        facets = list(FACETS.values())
        batches = client.packages(experiment_state, query, cards, facets=facets, limit=len(cards))
        if batches is None:
            report["over_budget"].update(candidates)
            continue
        for group in batches:
            if not active():
                cancel("before_packet")
                return scores, _dedup(retry)
            ids = [aliases[card["id"]] for card in group]
            versions = {ident: _digest(got[ident]) for ident in (anchor, *ids)}
            packet, cancelled, should_retry = _score_packet(
                client, live_state, experiment_state, tools, policy, active, query, group, aliases,
                versions, anchor, timeout_seconds,
            )
            report["packets"].append(packet)
            if should_retry:
                retry.extend([anchor, *ids])
            if cancelled:
                cancel("dispatch" if not packet["http_requests"] else "after_dispatch")
                return scores, _dedup(retry)
            for facet, values in packet["facet_scores"].items():
                for ident, value in values.items():
                    scores.setdefault(ident, {})[facet] = max(value, scores.get(ident, {}).get(facet, 0.0))
    return scores, _dedup(retry)


def rank(vault, corpus, tools, embedding, focus_ids, *, retry_ids=(), active=None, use_jev=False):
    """Return all discovered candidates. Jev adds evidence and a small ranking signal.

    Exact positive, negative and disagreement cases remain available in the report.
    The vault's existing Jev policy is read for authorization; cache/log writes use
    an isolated temporary state. Only the filtered packet is put on the wire.
    The optional active predicate is also called in the dispatch thread.
    """
    focus = _dedup(focus_ids)
    replay = _dedup(retry_ids)
    chunks, lanes, local, semantic_error = _local(corpus, embedding, focus, replay)
    report = {
        "focus": focus, "missing_focus": [ident for ident in focus if ident not in lanes],
        "semantic_error": semantic_error, "lanes": lanes,
        "jev": {"status": "no_candidates", "packets": [], "unavailable_anchors": [],
                "local_only": set(), "over_budget": set()},
        "disagreements": {}, "prior_retry_unmatched": [ident for ident in replay if ident not in local],
    }
    jev, retry = {}, []
    if not use_jev:
        report['jev']['status'] = 'disabled'
    if local and use_jev:
        try:
            client = _get_client(vault)
            with tempfile.TemporaryDirectory(prefix="ruya-jev-") as work:
                live_state = Path(corpus.state)
                jev, retry = _remote(client, live_state, Path(work) / "state", tools, lanes,
                                     report["jev"], active if active is not None else lambda: True)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            report["jev"].update(status="error", error=type(exc).__name__)
            retry = _dedup([*focus, *local])
    report["jev"]["local_only"] = sorted(report["jev"]["local_only"])
    report["jev"]["over_budget"] = sorted(report["jev"]["over_budget"])
    report["jev"]["scored_ids"] = sorted(jev)
    report["jev"]["unscored_ids"] = sorted(local.keys() - jev.keys())
    packets = report["jev"]["packets"]
    report["jev"]["http_requests"] = sum(item["http_requests"] for item in packets)
    report["jev"]["usage"] = {key: sum(packet["usage"].get(key, 0) for packet in packets)
                              for key in ("input_tokens", "output_tokens")}
    report["jev"]["usage_reported"] = sum(bool(packet["usage"]) for packet in packets)
    report["jev"]["price"] = None
    report["local_unseen_count"] = len(chunks.keys() - local.keys() - lanes.keys())

    scores = dict(local)
    for ident, dimensions in jev.items():
        high = max(dimensions.values())
        if high >= 1.4 and report["jev"]["status"] == "on":
            scores[ident] += .06 * high / 2
        if high < .7 and local[ident] >= .24:
            report["disagreements"][ident] = "local_strong_jev_low"
        elif high >= 1.4 and local[ident] < .15:
            report["disagreements"][ident] = "jev_strong_local_weak"
    # Keep explicit comparisons visible even where no remote verdict was available.
    for entry in lanes.values():
        words = set(entry["text"])
        for ident in list(entry["semantic"])[:3]:
            if ident not in words:
                report["disagreements"].setdefault(ident, "semantic_without_text_match")
    report["local_scores"] = {ident: round(value, 6) for ident, value in local.items()}
    ids = sorted(scores, key=lambda ident: (-scores[ident], ident))
    return {"scores": {ident: round(scores[ident], 6) for ident in ids}, "ids": ids,
            "retry_ids": retry, "report": report}
