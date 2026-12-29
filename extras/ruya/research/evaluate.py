"""Read-only aggregate assessment of a Rüya 0.3.0 trial."""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from trial import VERSION, WEEK, interval_seconds, slot_key, db, get, local

OPAQUE = re.compile(r"(?:[0-9a-f]{16}|[pred]_([0-9a-f]{32})|[abAB][_-]?[0-9]{1,5}|c[0-9]{1,5})")
KINDS = {"skill", "link", "finding", "dependency", "repeat", "outcome", "transfer", "conflict"}
CARD_STATES = {"ready", "small", "hold", "offered", "accepted", "edited", "rejected", "superseded", "stale", "closed"}
RUN_STATUS = {"running", "ok", "blocked", "error"}
ROUTING = {"cancelled", "disabled", "provider_not_typesafe", "provider_endpoint_mismatch", "on", "shadow", "error", "no_candidates"}
CHECKS = {"needs_fresh_approval", "incomplete_reference", "duplicate_or_derived",
          "no_two_independent_successes", "unsafe_output", "no_support", "duplicate", "ready"}
OUTCOMES = {"faydali", "gereksiz", "yanlis", "belirsiz", "uygulandi", "degisti", "karsi_ornek"}
DECISIONS = {"uygula", "düzenle", "duzenle", "reddet", "beklet"}
BUDGET_KEYS = {"blind", "recent", "recurrence", "distant", "change", "recurrent", "neighbors",
               "repeat", "bridge", "day_delta", "long_tail", "invalidation", "disagreement", "scored", "exploration"}
KNOWN_FAILURES = {"routing_window_closed", "identity_policy_missing", "quota_guard", "window_closed", "research_incomplete", "invalid_response",
                  "source_changed", "incomplete_vectors", "index_source_count_mismatch",
                  "no remote-eligible corpus", "no safe seed", "no_valid_blind_sample"}
TOKENS = ("input_tokens", "cached_input_tokens", "output_tokens")


def _id(value):
    return value if isinstance(value, str) and OPAQUE.fullmatch(value) else None


def _ids(values):
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {value for value in values if _id(value)}


def _label(name, allowed):
    return name if isinstance(name, str) and name in allowed else "other"


def _integer(value):
    return value if type(value) is int and value >= 0 else 0


def _json(raw):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _artifact(directory, name, errors, required=False):
    target = directory / name
    if directory.is_symlink() or target.is_symlink() or target.resolve() != target:
        errors.append({"file": name, "issue": "redirected"})
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        return data
    except FileNotFoundError:
        if required:
            errors.append({"file": name, "issue": "missing"})
    except (OSError, ValueError, UnicodeError):
        errors.append({"file": name, "issue": "unreadable"})
    return {}


def _deltas(lanes, observed, cited):
    text = set()
    semantic = set()
    independent = set()
    for lane in lanes.values():
        text.update(_ids(lane.get("text")))
        semantic.update(_ids(list(lane.get("semantic", {}))))
        independent.update(_ids(lane.get("links")))
        independent.update(_ids(lane.get("nearby")))
    methods = {"text_only": text - semantic, "semantic_only": semantic - text,
               "both": text & semantic, "combined_union": text | semantic,
               "links_or_nearby_without_either": independent - (text | semantic)}
    return {
        name: {"candidates": len(keys), "shown_ids": sorted(keys & observed),
               "cited_ids": sorted(keys & cited)}
        for name, keys in methods.items()
    }


def _candidate_review(research):
    statuses, kinds, flags = Counter(), Counter(), Counter()
    cited, unguided, counter, rejected = set(), set(), set(), []
    candidates = research.get("candidates", [])
    for archive_index, item in enumerate(candidates):
        status = _label(item.get("status"), {"accepted", "draft", "rejected"})
        kind = _label(item.get("kind"), KINDS)
        statuses[status] += 1
        kinds[kind] += 1
        sources = _ids(item.get("source_ids")) | _ids(item.get("success_ids"))
        bad_ids = _ids(item.get("ungrounded_ids"))
        bad = item.get("sufficiency", {})
        against = _ids(item.get("counter_ids"))
        counter.update(against)
        unguided.update(bad_ids)
        if status == "accepted":
            cited.update(sources | against | _ids([item.get("target_id")]))
        if status == "rejected":
            tags = []
            if item.get("ungrounded_ids"):
                tags.append("ungrounded")
            if bad.get("is_duplicate_event"):
                tags.append("duplicate_event")
            if bad.get("has_min_evidence") is False:
                tags.append("insufficient_evidence")
            if bad.get("has_unresolved_counter"):
                tags.append("unresolved_counter")
            if item.get("reviews") and item["reviews"][-1].get("verdict") == "reject":
                tags.append("peer_reject")
            if not tags:
                tags.append("author_revision_or_other")
            flags.update(tags)
            rejected.append({"id": _id(item.get("candidate_id")), "archive_index": archive_index, "reasons": tags,
                             "source_ids": sorted(sources), "counter_ids": sorted(against)})
    return {"statuses": dict(statuses), "kinds": dict(kinds), "rejection_flags": dict(flags),
            "rejected": rejected, "counter_evidence_ids": sorted(counter),
            "ungrounded_ids": sorted(unguided)}, cited


def _day(analysis_path, row, events, day):
    run = row["id"]
    ok = row["status"] == "ok"
    errors = []
    selection = _artifact(analysis_path, "selection.json", errors, ok)
    ranking = _artifact(analysis_path, "ranking.json", errors, ok)
    research = _artifact(analysis_path, "research.json", errors, ok)
    checks = _artifact(analysis_path, "checks.json", errors, ok)
    if not isinstance(checks, list):
        checks = []
    review, cited = _candidate_review(research)
    report = ranking.get("report", {})
    provider = report.get("jev", {})
    observed = {ident for ident in research.get("evidence_refs", {}) if _id(ident)}
    seed = _ids(selection.get("seed_ids"))
    blind = _ids(selection.get("blind_ids"))
    planned = _ids(ranking.get("ids"))
    withheld = _ids(provider.get("local_only"))
    retries = _ids(ranking.get("retry_ids"))
    misses = {
        "local_only_or_unavailable_to_jev": sorted((planned - observed) & withheld),
        "ranked_but_not_in_seed_or_observed": sorted((planned - observed) - seed - withheld),
        "seed_not_in_research_evidence": sorted(seed - observed),
        "retry_ids": sorted(retries),
        "disagreement_ids_not_observed": sorted(_ids(list(report.get("disagreements", {}))) - observed),
    }
    model_rows = [data for name, data in events if name == "model"]
    model_tokens = {key: sum(_integer(item.get(key)) for item in model_rows) for key in TOKENS}
    started, ended = row["started"], row["ended"]
    summary = _json(row["summary"])
    scope = research.get("scope", {})
    artifact_checks = Counter(_label(item.get("status"), CHECKS) for item in checks)
    return {
        "run": run, "day": day, "status": _label(row["status"], RUN_STATUS),
        "started": local(started).isoformat(), "ended": local(ended).isoformat() if ended else None,
        "duration_s": round(max(0, ended - started), 3) if ended else None,
        "failure": _label(summary.get("reason"), KNOWN_FAILURES) if row["status"] in {"error", "blocked"} else None,
        "artifact_gaps": errors, "review": review, "publication_checks": dict(artifact_checks),
        "independence_verified": research.get("independence", {}).get("verified") is True,
        "evidence": {"seed_count": len(seed), "shown_count": len(observed),
                     "independently_discovered_documents": len(scope.get("discovered_doc_ids", [])),
                     "used_in_accepted_cards": len(cited), "follow_up": misses,
                     "retrieval_overlap": _deltas(report.get("lanes", {}), observed, cited)},
        "sampling": {"blind_ids": sorted(blind), "shown_blind_ids": sorted(blind & observed),
                     "cited_blind_ids": sorted(blind & cited),
                     "missed_area_count": len(selection.get("missed_areas", [])),
                     "channels_chars": {label: _integer(value) for key, value
                                        in selection.get("actual_packet_chars", {}).items()
                                        if (label := _label(key, BUDGET_KEYS)) != "other"}},
        "jev": {"status": _label(provider.get("status"), ROUTING),
                "requests": _integer(provider.get("http_requests")),
                "scored_count": len(_ids(provider.get("scored_ids"))),
                "reported_token_packets": _integer(provider.get("usage_reported")),
                "tokens": {key: _integer(provider.get("usage", {}).get(key)) for key in TOKENS}},
        "astra": {"turns": _integer(research.get("usage", {}).get("turns", {}).get("total")),
                  "tool_calls": _integer(research.get("usage", {}).get("tool_calls", {}).get("total")),
                  "logged_model_calls": len(model_rows),
                  "reported_token_calls": sum(any(type(item.get(key)) is int for key in TOKENS) for item in model_rows),
                  "tokens": model_tokens},
    }


def _delivery(connection, home, before, after):
    cards = {}
    for row in connection.execute("SELECT id, state, body, run FROM cards WHERE created>=? AND created<=?",
                                  (before, after)):
        if _id(row["id"]):
            cards[row["id"]] = (_label(row["state"], CARD_STATES),
                                _label(_json(row["body"]).get("kind"), KINDS), _id(row["run"]))
    seen, answered, outcome_ids, drafts, published = set(), set(), set(), set(), set()
    offers, decisions, outcome_counts, log = 0, Counter(), Counter(), Counter()
    # Keep event totals for compatibility, but count each card only once in
    # the latest-choice breakdowns. rowid breaks timestamp ties in log order.
    latest_decisions, latest_outcomes, archived = {}, {}, Counter()
    closures = {"reddet", "not", "test", "kosullu", "kapsam"}
    for entry in connection.execute("SELECT kind,data FROM delivery_log WHERE at>=? AND at<=? ORDER BY at,rowid",
                                    (before, after)):
        kind = entry["kind"]
        payload = _json(entry["data"])
        ident = _id(payload.get("id"))
        log[_label(kind, {"offered", "answer", "outcome", "draft", "published", "suppressed", "stale", "quarantined", "feedback", "review_only", "review_notice", "revalidated"})] += 1
        if kind == "offered":
            offers += 1
            seen.update(_ids(payload.get("ids")) & cards.keys())
        elif ident in cards and kind == "published":
            published.add(ident)
        elif ident in cards and kind == "draft":
            drafts.add(ident)
        elif ident in cards and kind in ("feedback", "answer"):
            answered.add(ident)
            choice = _label(payload.get("choice"), closures if kind == "feedback" else DECISIONS)
            decisions[choice] += 1
            latest_decisions[ident] = kind + ":" + choice
        elif ident and kind == "feedback" and payload.get("origin") in ("draft", "legacy"):
            archived[payload["origin"] + ":" + _label(payload.get("choice"), closures)] += 1
        elif ident in cards and kind == "outcome":
            outcome_ids.add(ident)
            choice = _label(payload.get("choice"), OUTCOMES)
            outcome_counts[choice] += 1
            latest_outcomes[ident] = choice
    # A decision to act is not evidence of implementation. Any recorded
    # outcome counts toward follow-up, including an inconclusive one.
    action_ids = {ident for ident, decision in latest_decisions.items()
                  if decision in {"answer:uygula", "answer:düzenle", "answer:duzenle"}}
    reported = len(action_ids & outcome_ids)
    existing = {ident for ident in drafts if (home / "taslak" / ident / "SKILL.md").is_file()
                and not (home / "taslak" / ident / "SKILL.md").is_symlink()}
    return {
        "published_cards": len(cards), "published_logs": len(published),
        "outcome_coverage": {
            "action_cards": len(action_ids), "with_outcome": reported,
            "pending": len(action_ids) - reported,
            "ratio": reported / len(action_ids) if action_ids else None,
        },
        "kinds": dict(Counter(kind for _, kind, _ in cards.values())),
        "current_states": dict(Counter(state for state, _, _ in cards.values())),
        "hook_offer_events": offers, "offered_to_conversation": len(seen),
        "not_offered_ids": sorted(cards.keys() - seen),
        "actual_view_count": None, "explicitly_acknowledged": len(answered | outcome_ids),
        "answered_ids": sorted(answered), "decisions": dict(decisions),
        "latest_card_decisions": dict(Counter(latest_decisions.values())),
        "latest_card_outcomes": dict(Counter(latest_outcomes.values())),
        "archived_feedback": dict(archived),
        "outcome_ids": sorted(outcome_ids), "outcomes": dict(outcome_counts),
        "drafts_logged": len(drafts), "draft_files_present": len(existing),
        "missing_draft_ids": sorted(drafts - existing), "activated_skills": None,
        "log_counts": dict(log),
    }


def evaluate(home, *, now=None):
    """Read a transactionally consistent SQLite snapshot and completed run artifacts."""
    home = Path(home).expanduser().resolve()
    now = time.time() if now is None else now
    if not (home / "trial.db").is_file():
        return {"version": VERSION, "assessment": "not_started", "partial": True}
    with closing(db(home, "ro")) as connection:
        connection.execute("BEGIN")
        start, end = get(connection, "start", 0), get(connection, "end", 0)
        if get(connection, "version") != VERSION:
            raise ValueError("unexpected trial version")
        if not start or not end:
            return {"version": VERSION, "assessment": "not_started", "partial": True}
        if end - start != WEEK:
            raise ValueError("invalid trial window")
        cutoff = min(now, end)
        interval = interval_seconds(connection)
        # Match trial.claim's elapsed intervals. The UTC offset used to write runs.day may have changed.
        by_slot = {}
        for row in connection.execute(
                "SELECT id,started,ended,status,summary FROM runs WHERE started>=? AND started<? AND started<=? "
                "ORDER BY started,id", (start, end, cutoff)):
            if _id(row["id"]):
                slot = int((row["started"] - start) // interval)
                by_slot.setdefault(slot, []).append(row)
        reports, calendar = [], []
        for number in range((WEEK + interval - 1) // interval):
            scheduled = start + number * interval
            day = slot_key(start, number, interval)
            attempts = by_slot.get(number, ())
            for row in attempts:
                events = [(e["event"], _json(e["data"])) for e in connection.execute(
                    "SELECT event,data FROM events WHERE run=? AND at<=? ORDER BY at", (row["id"], cutoff))]
                reports.append(_day(home / row["id"], row, events, day))
            if attempts:
                state = "ok" if any(r["status"] == "ok" for r in attempts) else _label(attempts[-1]["status"], RUN_STATUS)
            elif min(scheduled + interval, end) <= now:
                state = "missing"
            elif scheduled <= now:
                state = "pending_slot"
            else:
                state = "future"
            calendar.append({"key": day, "scheduled": local(scheduled).isoformat(), "status": state})
        delivery = _delivery(connection, home, start, cutoff)
        summary_mode = _label(get(connection, "mode"), {"live", "quiet", "off"})
    elapsed = max(0, cutoff - start)
    times = [item["duration_s"] for item in reports if item["duration_s"] is not None]
    total_statuses = Counter()
    total_reasons = Counter()
    for item in reports:
        total_statuses.update(item["review"]["statuses"])
        total_reasons.update(item["review"]["rejection_flags"])
    return {
        "version": VERSION, "assessment": "partial" if now < end else "complete_window",
        "partial": now < end, "mode": summary_mode, "start": local(start).isoformat(), "end": local(end).isoformat(),
        "elapsed_hours": round(elapsed / 3600, 3), "calendar": calendar,
        "interval_hours": interval // 3600, "slots": dict(Counter(row["status"] for row in calendar)), "runs": reports,
        "duration_s": {"count": len(times), "median": statistics.median(times) if times else None,
                       "total": round(sum(times), 3)},
        "candidate_statuses": dict(total_statuses), "rejection_flags": dict(total_reasons),
        "delivery": delivery, "explicit_usefulness_outcomes": sum(delivery["outcomes"].get(key, 0) for key in
                                                                 ("faydali", "uygulandi", "degisti")),
        "cost": {"jev_requests": sum(item["jev"]["requests"] for item in reports),
                 "astra_logged_calls": sum(item["astra"]["logged_model_calls"] for item in reports),
                 "provider_tokens": {provider: {key: sum(item[provider]["tokens"][key] for item in reports)
                                                 for key in TOKENS} for provider in ("jev", "astra")},
                 "amount": None},
        "measurement_gaps": [
            "No direct evidence a person read an offer without explicit interaction.",
            "Ranked but unobserved IDs are review leads, not proven missed findings.",
            "Ranking overlap is observational; archival IDs only. Reading a wider passage can create another ID.",
            "Incorrect rejections, practical utility, and skill activation require independent review or user outcomes.",
            "No price data is captured by this trial.",
        ],
    }


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path("live"))
    args = parser.parse_args()
    print(json.dumps(evaluate(args.home), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
