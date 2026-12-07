#!/usr/bin/env python3
"""
Extract privacy-safe, deterministic stats from an Avenox Beyin V3 vault
and local AI agentic IDE usage logs (Claude Code, Codex, Antigravity,
Oh My Pi, OpenCode, Kiro, Hermes) for Beyin Wrapped. Pure Python 3.11+ stdlib.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import functools
import http.server
import json
import re
import socket
import socketserver
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SKIP_DIRS = {
    ".git",
    ".obsidian",
    ".beyin-note-write",
    ".claude",
    ".codex",
    ".kiro",
    ".omp",
    ".opencode",
    ".pi",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
}

FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
SESSION_HEADER_RE = re.compile(
    r"^##\s+(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?\s*·\s*([^\s·]+)"
)


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    raw = m.group(1).strip()
    body = text[m.end() :]
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            return (data if isinstance(data, dict) else {}), body
        except json.JSONDecodeError:
            return {}, body

    meta: dict[str, Any] = {}
    for line in raw.splitlines():
        if ":" not in line or line.strip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, body


def is_private(meta: dict[str, Any], path: Path) -> bool:
    vis = str(meta.get("visibility", "")).strip().lower()
    if vis == "private":
        return True
    parts_lower = {p.lower() for p in path.parts}
    return "arşiv" in parts_lower or "arsiv" in parts_lower


def parse_iso_dt(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        cleaned = value.strip().replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(cleaned)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed
    except ValueError:
        return None


def find_companion_dir(vault: Path) -> Path | None:
    for candidate in ("🔮 850-Companion", "companion", "Companion"):
        p = vault / candidate
        if p.is_dir():
            return p
    return None


def read_core_name(companion_dir: Path | None) -> str:
    if not companion_dir:
        return "Kullanıcı"
    core = companion_dir / "Core.md"
    if not core.is_file():
        return "Kullanıcı"
    text = core.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"\*\*İsim\s*/\s*Hitap:\*\*\s*(.+)", text)
    if m:
        return m.group(1).strip().splitlines()[0]
    return "Kullanıcı"


def extract_rules(companion_dir: Path | None) -> list[str]:
    if not companion_dir:
        return []
    rules_file = companion_dir / "Kurallar.md"
    if not rules_file.is_file():
        return []
    text = rules_file.read_text(encoding="utf-8", errors="replace")
    rules: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("- "):
            cleaned = re.sub(r"^\-\s*\*\*[^*]+\*\*\s*", "", s)
            cleaned = re.sub(r"^\-\s*", "", cleaned).strip()
            if cleaned and len(cleaned) > 10:
                rules.append(cleaned if len(cleaned) <= 137 else cleaned[:137].rsplit(" ", 1)[0] + "...")
    return rules


def extract_sessions(companion_dir: Path | None, cutoff: dt.datetime | None) -> list[dict[str, Any]]:
    if not companion_dir:
        return []
    ls = companion_dir / "Last-Session.md"
    if not ls.is_file():
        return []
    text = ls.read_text(encoding="utf-8", errors="replace")
    sessions: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for line in text.splitlines():
        m = SESSION_HEADER_RE.match(line.strip())
        if m:
            if current:
                sessions.append(current)
            date_s, time_s, label = m.group(1), m.group(2) or "12:00", m.group(3)
            stamp = parse_iso_dt(f"{date_s}T{time_s}:00")
            current = {
                "date": date_s,
                "time": time_s,
                "label": label,
                "dt": stamp,
                "decision": "",
                "summary": "",
            }
        elif current:
            s = line.strip()
            if s.startswith("- **Karar:**"):
                current["decision"] = s.replace("- **Karar:**", "").strip()
            elif s.startswith("- **Ne yaptık:**"):
                current["summary"] = s.replace("- **Ne yaptık:**", "").strip()

    if current:
        sessions.append(current)

    if cutoff:
        sessions = [s for s in sessions if s["dt"] is None or s["dt"] >= cutoff]
    return sessions


def scan_receipts(vault: Path, cutoff: dt.datetime | None) -> dict[str, Any]:
    receipts_dir = vault / "receipts"
    hours: Counter[int] = Counter()
    harnesses: Counter[str] = Counter()
    active_dates: set[str] = set()
    total = 0

    if not receipts_dir.is_dir():
        return {"count": 0, "hours": hours, "harnesses": harnesses, "active_dates": active_dates}

    for p in receipts_dir.rglob("*.md"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        meta, _ = parse_frontmatter(text)
        if is_private(meta, p):
            continue
        created = parse_iso_dt(str(meta.get("created_at", "")))
        if cutoff and created and created < cutoff:
            continue
        total += 1
        if created:
            hours[created.hour] += 1
            active_dates.add(created.strftime("%Y-%m-%d"))
        harness = str(meta.get("harness", "")).strip().lower()
        if harness:
            harnesses[harness] += 1

    return {
        "count": total,
        "hours": hours,
        "harnesses": harnesses,
        "active_dates": active_dates,
    }


def scan_vault_notes(vault: Path, cutoff: dt.datetime | None) -> dict[str, Any]:
    note_count = 0
    word_count = 0
    folder_counts: Counter[str] = Counter()
    tasks_done = 0
    tasks_active = 0
    knowledge_count = 0

    for p in vault.rglob("*.md"):
        if any(part in SKIP_DIRS or part.startswith(".") for part in p.parts):
            continue
        rel = p.relative_to(vault)
        top = rel.parts[0] if len(rel.parts) > 1 else "Kök"
        if top == "receipts" or (top == "Kök" and p.name in {"AGENTS.md", "CLAUDE.md"}):
            continue

        try:
            mtime = dt.datetime.fromtimestamp(p.stat().st_mtime)
        except OSError:
            mtime = None

        text = p.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_frontmatter(text)
        if is_private(meta, p):
            continue

        if str(meta.get("kind", "")).lower() == "task":
            status = str(meta.get("status", "")).lower()
            if status == "done":
                tasks_done += 1
            elif status in {"active", "inbox", "waiting", "blocked"}:
                tasks_active += 1

        if cutoff and mtime and mtime < cutoff:
            continue

        note_count += 1
        word_count += len(body.split())
        if top == "knowledge":
            knowledge_count += 1
        if top not in {"📋 Templates"}:
            folder_counts[top] += 1

    return {
        "note_count": note_count,
        "word_count": word_count,
        "folder_counts": folder_counts,
        "tasks_done": tasks_done,
        "tasks_active": tasks_active,
        "knowledge_count": knowledge_count,
    }


def scan_ide_usage(cutoff: dt.datetime | None) -> dict[str, Any]:
    """Read-only, prompt-free scan of local AI agentic IDEs for tokens, models, and daily activity."""
    home = Path.home()
    tokens_in = 0
    tokens_out = 0
    tokens_cache = 0
    tokens_by_ide: Counter[str] = Counter()
    models: Counter[str] = Counter()
    ide_sessions: Counter[str] = Counter()
    daily_counts: Counter[str] = Counter()

    def get_mtime(p: Path) -> dt.datetime | None:
        try:
            return dt.datetime.fromtimestamp(p.stat().st_mtime)
        except OSError:
            return None

    def within_cutoff(p: Path) -> dt.datetime | None:
        mt = get_mtime(p)
        if not mt:
            return None
        if cutoff and mt < cutoff:
            return None
        return mt

    # 1. Claude Code (~/.claude/projects/**/*.jsonl)
    claude_dir = home / ".claude" / "projects"
    if claude_dir.is_dir():
        for jf in claude_dir.rglob("*.jsonl"):
            mt = within_cutoff(jf)
            if not mt:
                continue
            ide_sessions["claude-code"] += 1
            daily_counts[mt.strftime("%Y-%m-%d")] += 1
            try:
                with jf.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if '"usage"' not in line:
                            continue
                        try:
                            row = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        msg = row.get("message") if isinstance(row.get("message"), dict) else row
                        if not isinstance(msg, dict):
                            continue
                        model = msg.get("model")
                        if isinstance(model, str) and model:
                            models[model] += 1
                        usage = msg.get("usage")
                        if isinstance(usage, dict):
                            t_in = int(usage.get("input_tokens", 0) or 0)
                            t_out = int(usage.get("output_tokens", 0) or 0)
                            t_cache = int(usage.get("cache_read_input_tokens", 0) or 0) + int(usage.get("cache_creation_input_tokens", 0) or 0)
                            tokens_in += t_in
                            tokens_out += t_out
                            tokens_cache += t_cache
                            tokens_by_ide["claude-code"] += (t_in + t_out + t_cache)
            except OSError:
                pass

    # 2. Codex (~/.codex/sessions/**/*.jsonl)
    codex_dir = home / ".codex" / "sessions"
    if codex_dir.is_dir():
        for jf in codex_dir.rglob("*.jsonl"):
            mt = within_cutoff(jf)
            if not mt:
                continue
            ide_sessions["codex"] += 1
            daily_counts[mt.strftime("%Y-%m-%d")] += 1
            try:
                with jf.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if "token" not in line and "model" not in line:
                            continue
                        try:
                            row = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        model = row.get("model") or (row.get("payload", {}) if isinstance(row.get("payload"), dict) else {}).get("model")
                        if isinstance(model, str) and model:
                            models[model] += 1
                        usage = row.get("usage") or (row.get("payload", {}) if isinstance(row.get("payload"), dict) else {}).get("info", {})
                        if isinstance(usage, dict):
                            t_in = int(usage.get("input_tokens", 0) or 0)
                            t_out = int(usage.get("output_tokens", 0) or 0)
                            tot = usage.get("total_tokens")
                            if isinstance(tot, (int, float)) and not (t_in or t_out):
                                t_in = int(tot)
                            tokens_in += t_in
                            tokens_out += t_out
                            tokens_by_ide["codex"] += (t_in + t_out)
            except OSError:
                pass

    # 3. Antigravity (~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl)
    agy_dir = home / ".gemini" / "antigravity" / "brain"
    if agy_dir.is_dir():
        for conv in agy_dir.iterdir():
            if not conv.is_dir():
                continue
            mt = within_cutoff(conv)
            if not mt:
                continue
            ide_sessions["antigravity"] += 1
            daily_counts[mt.strftime("%Y-%m-%d")] += 1
            tlog = conv / ".system_generated" / "logs" / "transcript.jsonl"
            if tlog.is_file():
                try:
                    with tlog.open("r", encoding="utf-8", errors="replace") as fh:
                        for line in fh:
                            if '"input_tokens"' not in line and '"output_tokens"' not in line:
                                continue
                            try:
                                row = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            mname = row.get("model")
                            if isinstance(mname, str) and mname:
                                models[mname] += 1
                            t_in = int(row.get("input_tokens", 0) or 0)
                            t_out = int(row.get("output_tokens", 0) or 0)
                            t_cache = int(row.get("cache_read_tokens", 0) or 0)
                            tokens_in += t_in
                            tokens_out += t_out
                            tokens_cache += t_cache
                            tokens_by_ide["antigravity"] += (t_in + t_out + t_cache)
                except OSError:
                    pass

    # 4. OpenCode SQLite (~/.local/share/opencode/opencode.db)
    oc_db = home / ".local" / "share" / "opencode" / "opencode.db"
    if oc_db.is_file():
        try:
            con = sqlite3.connect(f"{oc_db.as_uri()}?mode=ro", uri=True)
            for table in ("session_v2", "session"):
                try:
                    rows = con.execute(
                        f"SELECT model, tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, time_created FROM {table}"
                    ).fetchall()
                    for mname, t_in, t_out, t_cr, t_cw, t_ms in rows:
                        if cutoff and t_ms:
                            dt_row = dt.datetime.fromtimestamp(t_ms / 1000.0)
                            if dt_row < cutoff:
                                continue
                        ide_sessions["opencode"] += 1
                        if t_ms:
                            daily_counts[dt.datetime.fromtimestamp(t_ms / 1000.0).strftime("%Y-%m-%d")] += 1
                        if isinstance(mname, str) and mname:
                            models[mname] += 1
                        ti = int(t_in or 0)
                        to = int(t_out or 0)
                        tc = int(t_cr or 0) + int(t_cw or 0)
                        tokens_in += ti
                        tokens_out += to
                        tokens_cache += tc
                        tokens_by_ide["opencode"] += (ti + to + tc)
                    break
                except sqlite3.Error:
                    continue
            con.close()
        except sqlite3.Error:
            pass

    # 5. Oh My Pi SQLite (~/.omp/agent/agent.db)
    omp_db = home / ".omp" / "agent" / "agent.db"
    if omp_db.is_file():
        try:
            con = sqlite3.connect(f"{omp_db.as_uri()}?mode=ro", uri=True)
            try:
                rows = con.execute(
                    "SELECT model, requests, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, recorded_at FROM client_usage"
                ).fetchall()
                for mname, reqs, t_in, t_out, t_cr, t_cw, rec_at in rows:
                    ide_sessions["omp"] += int(reqs or 1)
                    if isinstance(mname, str) and mname:
                        models[mname] += int(reqs or 1)
                    ti = int(t_in or 0)
                    to = int(t_out or 0)
                    tc = int(t_cr or 0) + int(t_cw or 0)
                    tokens_in += ti
                    tokens_out += to
                    tokens_cache += tc
                    tokens_by_ide["omp"] += (ti + to + tc)
            except sqlite3.Error:
                pass
            con.close()
        except sqlite3.Error:
            pass

    # 6. Other agentic IDEs (Kiro, Hermes, Cursor, Windsurf)
    other_ides = {
        "kiro": [home / ".kiro"],
        "hermes": [home / ".hermes"],
        "cursor": [home / ".cursor"],
        "windsurf": [home / ".codeium" / "windsurf", home / ".windsurf"],
    }
    for key, paths in other_ides.items():
        for root in paths:
            if not root.is_dir():
                continue
            count = 0
            for item in root.rglob("*"):
                if item.is_file() and item.suffix in {".json", ".jsonl", ".md", ".db", ".sqlite"}:
                    mt = within_cutoff(item)
                    if mt:
                        count += 1
                        daily_counts[mt.strftime("%Y-%m-%d")] += 1
                        if count >= 60:
                            break
            if count > 0:
                ide_sessions[key] += max(1, count // 3)

    tokens_total = tokens_in + tokens_out + tokens_cache
    return {
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_cache": tokens_cache,
        "tokens_total": tokens_total,
        "tokens_by_ide": tokens_by_ide,
        "models": models,
        "ide_sessions": ide_sessions,
        "daily_counts": daily_counts,
    }


def format_tokens(n: int) -> str:
    if n <= 0:
        return "—"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K"
    return str(n)


def build_token_comment(total: int, cache: int) -> str:
    if total <= 0:
        return "Henüz token günlüğü yok; kasa kelime hacmi gösteriliyor."
    if total >= 2_000_000_000:
        tier = "Milyar kulübü — veri merkezi mesaisi."
    elif total >= 500_000_000:
        tier = "Stüdyo ölçeği — tek başına dev bir üretim hattı."
    elif total >= 50_000_000:
        tier = "Ağır siklet — küçük bir ekibin aylık bağlam hacmi."
    elif total >= 1_000_000:
        tier = "Hızlı ritim — ajanlar günlük akışının parçası."
    else:
        tier = "Isınma turları — sistem yeni ısınıyor."
    cache_pct = round((cache / total) * 100) if cache > 0 else 0
    if cache_pct >= 20:
        return f"{tier} Önbellek oranı %{cache_pct}."
    return tier


def detect_chronotype(hours: Counter[int]) -> tuple[str, str]:
    if not hours:
        return "Dengeli Üretici", "Veri biriktikçe saat ritmin netleşecek"
    peak_hour = hours.most_common(1)[0][0]
    if 22 <= peak_hour or peak_hour < 5:
        return "Gece Kuşu", f"{peak_hour:02d}:00 zirve"
    if 5 <= peak_hour < 11:
        return "Sabah Odaklı", f"{peak_hour:02d}:00 zirve"
    if 11 <= peak_hour < 17:
        return "Gündüz Mimarı", f"{peak_hour:02d}:00 zirve"
    return "Akşam Sentezci", f"{peak_hour:02d}:00 zirve"


def build_payload(vault: Path, days: int) -> dict[str, Any]:
    now = dt.datetime.now()
    cutoff = None if days <= 0 else now - dt.timedelta(days=days)
    companion_dir = find_companion_dir(vault)

    user_name = read_core_name(companion_dir)
    rules = extract_rules(companion_dir)
    sessions = extract_sessions(companion_dir, cutoff)
    receipts = scan_receipts(vault, cutoff)
    notes = scan_vault_notes(vault, cutoff)
    ide = scan_ide_usage(cutoff)

    hours: Counter[int] = receipts["hours"]
    active_dates = set(receipts["active_dates"])
    daily_counts: Counter[str] = Counter(ide["daily_counts"])
    for s in sessions:
        active_dates.add(s["date"])
        daily_counts[s["date"]] += 1
        if s["dt"]:
            hours[s["dt"].hour] += 1

    # Build last 14 days daily activity series + longest streak
    daily_series = []
    for offset in range(13, -1, -1):
        d = (now - dt.timedelta(days=offset)).strftime("%Y-%m-%d")
        daily_series.append({"date": d[5:], "full_date": d, "count": daily_counts.get(d, 0)})
    peak_day = max(daily_series, key=lambda x: x["count"]) if daily_series else {"date": now.strftime("%m-%d"), "count": 0}

    sorted_days = sorted(active_dates | {k for k, v in daily_counts.items() if v > 0})
    longest_streak = 0
    cur_streak = 0
    prev_d: dt.date | None = None
    for ds in sorted_days:
        try:
            d_obj = dt.date.fromisoformat(ds)
        except ValueError:
            continue
        if prev_d and (d_obj - prev_d).days == 1:
            cur_streak += 1
        else:
            cur_streak = 1
        longest_streak = max(longest_streak, cur_streak)
        prev_d = d_obj

    # Estimated API equivalent cost (standard $3/1M in, $15/1M out, $0.30/1M cache)
    t_in = ide["tokens_in"]
    t_out = ide["tokens_out"]
    t_cache = ide["tokens_cache"]
    est_cost_usd = round((t_in / 1e6) * 3.0 + (t_out / 1e6) * 15.0 + (t_cache / 1e6) * 0.30, 2)
    cache_saved_usd = round((t_cache / 1e6) * (3.0 - 0.30), 2)

    chronotype_title, chronotype_sub = detect_chronotype(hours)
    hourly_series = [hours.get(h, 0) for h in range(24)]

    top_folders = [
        {"name": name, "count": count}
        for name, count in notes["folder_counts"].most_common(5)
    ]

    # Merge vault receipts harnesses + detected local IDE sessions
    merged_harnesses: Counter[str] = Counter(receipts["harnesses"])
    for k, v in ide["ide_sessions"].items():
        merged_harnesses[k] = max(merged_harnesses.get(k, 0), v)

    top_harness = (
        merged_harnesses.most_common(1)[0][0]
        if merged_harnesses
        else "antigravity"
    )
    total_h = max(1, sum(merged_harnesses.values()))
    harnesses_list = [
        {
            "name": name,
            "count": count,
            "pct": max(1, round((count / total_h) * 100)),
            "tokens": ide["tokens_by_ide"].get(name, 0),
            "tokens_label": format_tokens(ide["tokens_by_ide"].get(name, 0)),
        }
        for name, count in merged_harnesses.most_common(6)
    ] or [{"name": top_harness, "count": max(1, receipts["count"]), "pct": 100, "tokens": 0, "tokens_label": "—"}]

    top_models = [
        {"name": name, "count": count}
        for name, count in ide["models"].most_common(4)
    ]

    first_session = sessions[-1] if sessions else None
    latest_session = sessions[0] if sessions else None

    period_label = (
        f"SON {days} GÜN"
        if days in (7, 30, 90)
        else (f"{now.year} YILLIK ÖZET" if days >= 365 else "TÜM ZAMANLAR")
    )

    total_sessions = max(len(sessions), receipts["count"], sum(ide["ide_sessions"].values()))
    low_data = total_sessions < 3 and notes["note_count"] < 5

    def short_label(s: dict[str, Any] | None, fallback: str) -> str:
        if not s:
            return fallback
        return s["label"].replace("-", " ").strip()[:26]

    highlights = [short_label(s, "") for s in sessions[:3] if s]

    active_modules = ["cover", "quiz", "tokens", "receipt", "themes", "daily", "journey", "ai_stack", "poster"]

    # Build deterministic 3-option quiz for total tokens or sessions
    if ide["tokens_total"] > 0:
        real_ans = format_tokens(ide["tokens_total"])
        low_opt = format_tokens(max(1000, ide["tokens_total"] // 4))
        high_opt = format_tokens(ide["tokens_total"] * 3)
        quiz_data = {
            "question": "Sence bu dönem toplam kaç token yaktın?",
            "options": [low_opt, real_ans, high_opt],
            "answer_index": 1,
        }
    else:
        real_ans = f"{total_sessions} oturum"
        quiz_data = {
            "question": "Sence bu dönem kaç oturum açtın?",
            "options": [f"{max(1, total_sessions // 2)} oturum", real_ans, f"{total_sessions * 2} oturum"],
            "answer_index": 1,
        }

    return {
        "meta": {
            "generated_at": now.strftime("%Y-%m-%d %H:%M"),
            "year": str(now.year),
            "period_label": period_label,
            "days": days,
            "low_data": low_data,
            "modules": active_modules,
        },
        "quiz": quiz_data,
        "user": {
            "name": user_name,
            "top_harness": top_harness,
            "harnesses": harnesses_list,
            "top_models": top_models,
        },
        "stats": {
            "sessions": total_sessions,
            "receipts": receipts["count"],
            "notes": notes["note_count"],
            "words": notes["word_count"],
            "active_days": len(active_dates),
            "longest_streak": longest_streak,
            "knowledge_notes": notes["knowledge_count"],
            "tasks_done": notes["tasks_done"],
            "tasks_active": notes["tasks_active"],
            "rules_count": len(rules),
            "tokens_in": ide["tokens_in"],
            "tokens_out": ide["tokens_out"],
            "tokens_cache": ide["tokens_cache"],
            "tokens_total": ide["tokens_total"],
            "tokens_in_label": format_tokens(ide["tokens_in"]),
            "tokens_out_label": format_tokens(ide["tokens_out"]),
            "tokens_cache_label": format_tokens(ide["tokens_cache"]),
            "tokens_label": format_tokens(ide["tokens_total"]),
            "est_cost_usd": est_cost_usd,
            "cache_saved_usd": cache_saved_usd,
        },
        "top_themes": top_folders,
        "highlights": highlights,
        "daily_activity": daily_series,
        "peak_day": peak_day,
        "rhythm": {
            "chronotype": chronotype_title,
            "subtitle": chronotype_sub,
            "peak_hour": hours.most_common(1)[0][0] if hours else 20,
            "hourly": hourly_series,
        },
        "journey": {
            "start_label": short_label(first_session, "ilk kurulum"),
            "start_date": first_session["date"] if first_session else "",
            "end_label": short_label(latest_session, "güncel odak"),
            "end_date": latest_session["date"] if latest_session else "",
            "top_rules": rules[:1],
        },
        "narrative": {
            "cover_kicker": f"{user_name.upper()} · {now.year}",
            "cover_title": "BEYİN WRAPPED",
            "token_comment": build_token_comment(ide["tokens_total"], ide["tokens_cache"]),
            "archetype_badge": chronotype_title.upper(),
            "closing_cta": "AVENOX.IO/BEYİN",
        },
    }


def load_assets(skill_dir: Path) -> dict[str, Any]:
    logos_dir = skill_dir / "assets" / "logos"
    bg_dir = skill_dir / "assets" / "bg"

    logo_files = {
        "antigravity": "antigravity-color.svg",
        "claude": "claude-color.svg",
        "claude-code": "claude-color.svg",
        "claude_code": "claude-color.svg",
        "anthropic": "anthropic.svg",
        "codex": "openai.svg",
        "openai": "openai.svg",
        "opencode": "opencode-2.svg",
        "omp": "pi.svg",
        "oh-my-pi": "pi.svg",
        "pi": "pi.svg",
        "kiro": "kiro-color.svg",
        "hermes": "hermes.svg",
        "gemini": "gemini.svg",
        "cursor": "cursor.svg",
        "windsurf": "windsurf.svg",
    }

    logos: dict[str, str] = {}
    for key, fname in logo_files.items():
        p = logos_dir / fname
        if p.is_file():
            logos[key] = p.read_text(encoding="utf-8", errors="replace").strip()

    backgrounds: dict[str, str] = {}
    for key, fname in (("desktop", "bg-desktop.webp"), ("mobile", "bg-mobile.webp")):
        p = bg_dir / fname
        if p.is_file():
            b64 = base64.b64encode(p.read_bytes()).decode("ascii")
            backgrounds[key] = f"data:image/webp;base64,{b64}"

    return {"logos": logos, "backgrounds": backgrounds}


def render_html(template_path: Path, payload: dict[str, Any], out_html: Path) -> None:
    html = template_path.read_text(encoding="utf-8")
    enriched = dict(payload)
    enriched["assets"] = load_assets(template_path.parent)
    json_blob = json.dumps(enriched, ensure_ascii=False)
    marker = "/*__WRAPPED_DATA_PLACEHOLDER__*/{}"
    if marker in html:
        rendered = html.replace(marker, json_blob, 1)
    else:
        rendered = html
    out_html.write_text(rendered, encoding="utf-8")


def get_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def serve_html(out_html: Path, port: int) -> None:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out_html.parent))
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("0.0.0.0", port), handler) as httpd:
        actual_port = httpd.server_address[1]
        lan_ip = get_lan_ip()
        print(f"LOCAL_URL: http://127.0.0.1:{actual_port}/{out_html.name}", flush=True)
        print(f"LAN_URL: http://{lan_ip}:{actual_port}/{out_html.name}", flush=True)
        print(f"FILE_PATH: {out_html.resolve()}", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract Beyin Wrapped stats.")
    parser.add_argument("--vault", default=".", help="Path to Beyin V3 vault")
    parser.add_argument("--days", type=int, default=365, help="Lookback days (0 = all)")
    parser.add_argument("--out", help="Output JSON path")
    parser.add_argument("--render-html", help="Optional output HTML path using template.html")
    parser.add_argument("--serve", action="store_true", help="Serve rendered HTML on 127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="Port for --serve (0 = auto)")
    args = parser.parse_args()

    vault = Path(args.vault).resolve()
    payload = build_payload(vault, args.days)

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.render_html:
        template_path = Path(__file__).resolve().parent / "template.html"
        out_html = Path(args.render_html)
        out_html.parent.mkdir(parents=True, exist_ok=True)
        render_html(template_path, payload, out_html)
        print(f"RENDERED_HTML: {out_html.resolve()}")
        if args.serve:
            serve_html(out_html, args.port)

    if not args.out and not args.render_html:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
