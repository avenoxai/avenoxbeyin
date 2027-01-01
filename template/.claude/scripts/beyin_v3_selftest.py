"""Vault-local read-only retrieval self-test command (#675)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import stat
import sys

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

import beyin_v3 as runtime
from beyin_v3_notes import vault_locked
try:
    from beyin_v3_files import about, explain
except ImportError:  # not beside this module: an interrupted update
    from contextlib import nullcontext as about

    def explain(_exc):
        return {}
from beyin_v3_preferences import read_context_share
from beyin_v3_sync import atomic


def _safe_vault_path(vault, path_arg, must_exist=True):
    resolved = vault / Path(path_arg)
    if not resolved.is_relative_to(vault) or ".." in resolved.parts:
        raise ValueError("path traversal or outside vault rejected")
    cursor = resolved
    while cursor != vault:
        try:
            info = cursor.lstat()
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0):
                raise ValueError("symlink path rejected")
        cursor = cursor.parent

    if must_exist and not resolved.is_file():
        raise ValueError(f"file not found: {path_arg}")
    return resolved


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_prompt(query, sentence):
    return _text(query) and (sentence is None or _text(sentence))


def add_question(vault, questions_path, query, source, sentence=None):
    if not _valid_prompt(query, sentence):
        raise ValueError("query and optional sentence must be non-empty text")
    vault = Path(vault).expanduser().resolve()
    resolved = _safe_vault_path(vault, questions_path or "knowledge/v3/selftest.json", False)
    rel_source = _safe_vault_path(vault, source).relative_to(vault).as_posix()

    with vault_locked(vault):
        data = {"questions": [], "controls": []}
        if resolved.is_file():
            with about(resolved):
                data = json.loads(resolved.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
                    raise ValueError("invalid questions file")

        q_item = {"query": query, "source": rel_source}
        if sentence:
            q_item["sentence"] = sentence
        data["questions"].append(q_item)

        atomic(resolved, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"status": "ok", "questions_path": resolved.relative_to(vault).as_posix(), "added": q_item}


def run_selftest(vault, state, questions_path=None, limit=5, audience="internal", *, mode="candidates", budget=8000):
    vault = Path(vault).expanduser().resolve()
    state = Path(state).expanduser().resolve()

    try:
        resolved_q = _safe_vault_path(vault, questions_path or "knowledge/v3/selftest.json", False)
    except Exception as exc:
        return {"status": "error", "message": str(exc)}

    def refused(message, exc=None):
        exc = exc or ValueError(message)
        exc.beyin_file = str(resolved_q)
        return {"status": "error", "message": message, **explain(exc)}

    if not resolved_q.is_file():
        return {
            "status": "no_questions",
            "questions_path": resolved_q.relative_to(vault).as_posix(),
            "hint": "Create knowledge/v3/selftest.json with test questions or use --add-question."
        }

    try:
        data = json.loads(resolved_q.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return refused(f"failed to parse questions JSON: {exc}", exc)

    if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
        return refused("invalid questions file")
    questions = data["questions"]
    for question in questions:
        if not isinstance(question, dict) or not _valid_prompt(question.get("query"), question.get("sentence")):
            return refused("invalid question")
        source = question.get("source")
        alternatives = question.get("sources", [])
        if (not isinstance(alternatives, list)
                or not all(map(_text, alternatives))
                or (source is not None and not _text(source))
                or not (source or alternatives)):
            return refused("invalid question source")
    controls = data.get("controls", [])
    if not isinstance(controls, (list, dict)):
        return {"status": "error", "message": "invalid controls"}
    control_list = []
    groups = controls.values() if isinstance(controls, dict) else [controls]
    for group in groups:
        if not isinstance(group, list) or not all(isinstance(item, str) and item.strip() for item in group):
            message = "invalid controls" if isinstance(controls, dict) else "invalid control query"
            return {"status": "error", "message": message}
        control_list.extend(group)

    try:
        store = runtime.MemoryStore(state, vault, read_only=True)
    except Exception as exc:
        return {"status": "error", "message": f"failed to open read-only memory store: {exc}"}

    share = read_context_share(state)[0] if mode == "context" else "top"

    def retrieve(query):
        if mode == "context":
            context = store.context_for("codex", query, project=runtime.context_project(vault, query),
                                        audience=audience, limit=limit, budget_chars=budget,
                                        explicit=True, share=share, term_dictionary=True)
            return context["records"], context.sources
        return store.candidates(query, audience=audience, limit=limit), ()

    def normal(text):
        return " ".join(str(text).split())

    missed, ctrl_missed = [], []
    truncated = 0
    try:
        for q in questions:
            candidates, originals = retrieve(q["query"])
            expected = set(q.get("sources", []))
            if q.get("source"):
                expected.add(q["source"])
            sentence = normal(q.get("sentence") or "")

            def matches(record):
                return record.get("source") in expected and sentence in normal(record.get("text", ""))

            if any(map(matches, candidates)):
                continue
            miss = {"query": q["query"], "expected_source": q.get("source") or q["sources"][0],
                    "got_sources": [record.get("source") for record in candidates]}
            if q.get("sources"):
                miss["expected_sources"] = sorted(expected)
            if sentence and any(map(matches, originals)):
                miss["reason"] = "truncated"
                truncated += 1
            missed.append(miss)
        for query in control_list:  # a control should retrieve nothing
            candidates, _ = retrieve(query)
            if candidates:
                ctrl_missed.append({"query": query, "got_sources": [record.get("source") for record in candidates]})
    except Exception as exc:
        return {"status": "error", "message": f"retrieval failed: {exc}"}

    total, ctrl_total = len(questions), len(control_list)
    passed = total - len(missed)
    summary = {
        "status": "ok", "questions_path": resolved_q.relative_to(vault).as_posix(),
        "total": total, "passed": passed, "missed": missed,
        "controls_total": ctrl_total, "controls_passed": ctrl_total - len(ctrl_missed),
        "controls_missed": ctrl_missed,
    }
    if mode == "context":
        return dict(summary, mode=mode, budget=budget, truncated=truncated)

    # Compare with previous run stored in state / selftest-last.json
    last_file = state / "selftest-last.json"
    previous_data = None
    if last_file.is_file() and not last_file.is_symlink():
        try:
            previous_data = json.loads(last_file.read_text(encoding="utf-8-sig"))
        except Exception:
            pass

    previous_passed_queries = set()
    if isinstance(previous_data, dict) and isinstance(previous_data.get("passed_queries"), list):
        previous_passed_queries = {query for query in previous_data["passed_queries"] if isinstance(query, str)}

    # A repeated query passes only when all its expected answers did.
    passed_queries = {q["query"] for q in questions} - {m["query"] for m in missed}
    regressed = [m for m in missed if m["query"] in previous_passed_queries]
    current_state_payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "passed_queries": sorted(passed_queries),
        "passed": passed,
        "total": total
    }
    try:
        atomic(last_file, json.dumps(current_state_payload, ensure_ascii=False, indent=2))
    except OSError:
        return {"status": "error", "message": "failed to save selftest result"}

    return dict(summary, previous=previous_data, regressed=regressed)
