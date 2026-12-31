#!/usr/bin/env python3
"""
Sinir Sistemi — Antigravity + İkinci Beyin Gözlem, Kural ve Bağlam Haritası.

Sıfır dış bağımlılıkla (yalnızca Python standart kütüphanesi) yerel Antigravity
ayarlarını, oturum günlüklerini (transcript.jsonl) ve İkinci Beyin kasasını tarar;
hem Obsidian pano notu (Sinir-Sistemi.md) hem de çevrimdışı interaktif HTML
haritası (sinir-sistemi.html) üretir.

Kullanım:
    python3 extras/sinir-sistemi/sinir_sistemi.py --vault /kasa/yolu
    python3 extras/sinir-sistemi/sinir_sistemi.py --vault /kasa/yolu --open
    python3 extras/sinir-sistemi/sinir_sistemi.py --vault /kasa/yolu --out-dir /cikti/klasoru
    python3 extras/sinir-sistemi/sinir_sistemi.py --days 30
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import html
import json
import os
import re
import sqlite3
import sys
import webbrowser
from pathlib import Path
from typing import Any

# UTF-8 stdout on Windows
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return ""


def read_json_safe(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return None


def fmt_int(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def rel_display(path: Path, base: Path, prefix: str = "") -> str:
    try:
        rel = path.resolve().relative_to(base.resolve()).as_posix()
        return f"{prefix}{rel}" if prefix else rel
    except Exception:
        return path.name


def discover_paths(script_path: Path, vault_override: Path | None = None) -> dict[str, Path]:
    home = Path.home()
    if vault_override is not None:
        vault = vault_override.expanduser().resolve()
    elif script_path.resolve().parent.name == "scripts":
        vault = script_path.resolve().parent.parent
    else:
        vault = Path.cwd().resolve()
    gemini_config = home / ".gemini" / "config"
    antigravity_dir = home / ".gemini" / "antigravity"
    brain_dir = antigravity_dir / "brain"
    agents_skills = home / ".agents" / "skills"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    return {
        "home": home,
        "vault": vault,
        "gemini_config": gemini_config,
        "antigravity_dir": antigravity_dir,
        "brain_dir": brain_dir,
        "agents_skills": agents_skills,
        "claude_dir": claude_dir,
        "codex_dir": codex_dir,
    }


def scan_rules(paths: dict[str, Path]) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    gc = paths["gemini_config"]
    vault = paths["vault"]

    def add_rule(p: Path, scope: str, load_mode: str, base: Path, prefix: str) -> None:
        if not p.is_file():
            return
        txt = read_text_safe(p)
        lines = txt.splitlines()
        tokens = est_tokens(txt)
        warn = []
        if len(lines) > 300:
            warn.append(f"{len(lines)} satır (>300)")
        if tokens > 2500:
            warn.append(f"~{tokens} token (>2500)")
        rules.append(
            {
                "name": p.name,
                "path": rel_display(p, base, prefix),
                "scope": scope,
                "load_mode": load_mode,
                "lines": len(lines),
                "chars": len(txt),
                "tokens": tokens,
                "warnings": warn,
                "text": txt,
            }
        )

    # 1. Global Antigravity rules
    rules_dir = gc / "rules"
    if rules_dir.is_dir():
        for p in sorted(rules_dir.glob("*.md")):
            add_rule(p, "Antigravity Global", "Always loaded", gc, "~/.gemini/config/")

    # 2. Plugin rules
    plugins_dir = gc / "plugins"
    if plugins_dir.is_dir():
        for p in sorted(plugins_dir.glob("*/rules/*.md")):
            plugin_name = p.parent.parent.name
            add_rule(p, f"Plugin ({plugin_name})", "Always loaded", gc, "~/.gemini/config/")

    # 3. Second Brain core rules
    for rel_p, mode in [
        ("AGENTS.md", "Vault Always"),
        ("CLAUDE.md", "Vault Always"),
        ("🔮 850-Companion/Core.md", "Vault Core"),
        ("🔮 850-Companion/Kurallar.md", "Vault Core"),
        ("00_Ana_MOC_Indeks.md", "Vault Index"),
        ("knowledge/genel/zevk-ve-yon.md", "Vault Reference"),
    ]:
        p = vault / rel_p
        if p.is_file():
            add_rule(p, "İkinci Beyin", mode, vault, "İkinci Beyin/")

    # 4. Project-specific rules inside vault
    projects_dir = vault / "projects"
    if projects_dir.is_dir():
        for p in sorted(projects_dir.glob("*/Kurallar.md")):
            proj = p.parent.name
            add_rule(p, f"Proje ({proj})", "On demand", vault, "İkinci Beyin/")

    # 5. Claude Code global & vault rules/configs
    claude_dir = paths["claude_dir"]
    if (claude_dir / "CLAUDE.md").is_file():
        add_rule(claude_dir / "CLAUDE.md", "Claude Global", "Always loaded", claude_dir, "~/.claude/")
    if (claude_dir / "rules").is_dir():
        for p in sorted((claude_dir / "rules").glob("*.md")):
            add_rule(p, "Claude Global", "Always loaded", claude_dir, "~/.claude/")
    if (vault / ".claude" / "settings.local.json").is_file():
        add_rule(vault / ".claude" / "settings.local.json", "Claude (İkinci Beyin)", "Vault Config", vault, "İkinci Beyin/")

    # 6. Codex global & vault rules/configs
    codex_dir = paths["codex_dir"]
    if (codex_dir / "AGENTS.md").is_file():
        add_rule(codex_dir / "AGENTS.md", "Codex Global", "Always loaded", codex_dir, "~/.codex/")
    if (vault / ".codex" / "config.toml").is_file():
        add_rule(vault / ".codex" / "config.toml", "Codex (İkinci Beyin)", "Vault Config", vault, "İkinci Beyin/")

    return rules


def load_disabled_plugins(paths: dict[str, Path]) -> set[str]:
    cfg = read_json_safe(paths["gemini_config"] / "config.json")
    disabled: set[str] = set()
    if isinstance(cfg, dict) and isinstance(cfg.get("plugins"), dict):
        for pname, pcfg in cfg["plugins"].items():
            if isinstance(pcfg, dict) and pcfg.get("enabled") is False:
                disabled.add(pname.lower())
    return disabled


def scan_mcps(paths: dict[str, Path]) -> list[dict[str, Any]]:
    mcps: dict[str, dict[str, Any]] = {}
    gc = paths["gemini_config"]
    disabled_plugins = load_disabled_plugins(paths)

    def ingest_mcp_file(cfg_path: Path, source: str, prefix: str = "", force_disabled: bool = False) -> None:
        data = read_json_safe(cfg_path)
        if not isinstance(data, dict):
            return
        servers = data.get("mcpServers") or data.get("servers") or {}
        if not isinstance(servers, dict):
            return
        for name, cfg in servers.items():
            if not isinstance(cfg, dict):
                continue
            disabled = force_disabled or bool(cfg.get("disabled", False))
            transport = "remote" if ("serverUrl" in cfg or "url" in cfg) else "stdio"
            key = f"{prefix}{name}" if prefix and name != prefix.rstrip("_") else name
            mcps[key] = {
                "name": name,
                "key": key,
                "source": source,
                "disabled": disabled,
                "transport": transport,
                "calls_total": 0,
                "calls_window": 0,
                "last_used": None,
            }

    # Global mcp_config.json
    ingest_mcp_file(gc / "mcp_config.json", "Global")

    # Plugin MCPs
    plugins_dir = gc / "plugins"
    if plugins_dir.is_dir():
        for p in sorted(plugins_dir.glob("*/mcp_config.json")):
            plugin_name = p.parent.name
            ingest_mcp_file(
                p,
                f"Plugin ({plugin_name})",
                prefix=f"{plugin_name}_",
                force_disabled=plugin_name.lower() in disabled_plugins,
            )

    return sorted(mcps.values(), key=lambda x: (x["disabled"], x["source"], x["name"]))


def scan_skills(paths: dict[str, Path]) -> list[dict[str, Any]]:
    skills: dict[str, dict[str, Any]] = {}
    gc = paths["gemini_config"]

    def add_skill(skill_md: Path, source: str, base: Path, prefix: str) -> None:
        skill_name = skill_md.parent.name
        txt = read_text_safe(skill_md)
        skills[skill_name] = {
            "name": skill_name,
            "source": source,
            "path": rel_display(skill_md, base, prefix),
            "lines": len(txt.splitlines()),
            "tokens": est_tokens(txt),
            "reads_total": 0,
            "reads_window": 0,
            "last_used": None,
        }

    # Global skills
    if (gc / "skills").is_dir():
        for p in sorted((gc / "skills").glob("*/SKILL.md")):
            add_skill(p, "Global", gc, "~/.gemini/config/")

    # Plugin skills (skip disabled plugins)
    disabled_plugins = load_disabled_plugins(paths)
    if (gc / "plugins").is_dir():
        for p in sorted((gc / "plugins").glob("*/skills/*/SKILL.md")):
            plugin_name = p.parent.parent.parent.name
            if plugin_name.lower() in disabled_plugins:
                continue
            add_skill(p, f"Plugin ({plugin_name})", gc, "~/.gemini/config/")

    # ~/.agents/skills
    if paths["agents_skills"].is_dir():
        for p in sorted(paths["agents_skills"].glob("*/SKILL.md")):
            add_skill(p, "Agents Global", paths["agents_skills"], "~/.agents/skills/")

    # Vault .agents/skills
    vault_skills = paths["vault"] / ".agents" / "skills"
    if vault_skills.is_dir():
        for p in sorted(vault_skills.glob("*/SKILL.md")):
            add_skill(p, "İkinci Beyin", paths["vault"], "İkinci Beyin/")

    return sorted(skills.values(), key=lambda x: (x["source"], x["name"]))


def scan_hooks(paths: dict[str, Path]) -> list[dict[str, Any]]:
    hooks: list[dict[str, Any]] = []
    gc = paths["gemini_config"]

    def ingest_hooks(cfg_path: Path, source: str) -> None:
        data = read_json_safe(cfg_path)
        if not isinstance(data, dict):
            return
        for hook_name, events in data.items():
            if not isinstance(events, dict):
                continue
            for event_name, entries in events.items():
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    matcher = entry.get("matcher", "*")
                    hooks.append(
                        {
                            "name": hook_name,
                            "event": event_name,
                            "matcher": matcher,
                            "source": source,
                        }
                    )

    ingest_hooks(gc / "hooks.json", "Global")
    if (gc / "plugins").is_dir():
        for p in sorted((gc / "plugins").glob("*/hooks.json")):
            ingest_hooks(p, f"Plugin ({p.parent.name})")

    # Claude & Codex vault hooks
    vault = paths["vault"]
    for hpath, src in [
        (vault / ".codex" / "hooks.json", "Codex (İkinci Beyin)"),
        (vault / ".agents" / "hooks.json", "Agents (İkinci Beyin)"),
        (paths["claude_dir"] / "settings.json", "Claude Global"),
    ]:
        data = read_json_safe(hpath)
        if not isinstance(data, dict):
            continue
        raw_hooks = data.get("hooks") if "hooks" in data else data
        if isinstance(raw_hooks, dict):
            for ev, entries in raw_hooks.items():
                if isinstance(entries, list):
                    for e in entries:
                        matcher = e.get("matcher", "*") if isinstance(e, dict) else "*"
                        hooks.append({"name": ev, "event": ev, "matcher": str(matcher), "source": src})

    return hooks


def parse_iso_dt(val: Any) -> dt.datetime | None:
    if not isinstance(val, str) or not val:
        return None
    try:
        return dt.datetime.fromisoformat(val.replace("Z", "+00:00"))
    except Exception:
        return None


def scan_transcripts(
    paths: dict[str, Path],
    mcps: list[dict[str, Any]],
    skills: list[dict[str, Any]],
    window_days: int,
) -> dict[str, Any]:
    brain_dir = paths["brain_dir"]
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=window_days)

    mcp_by_token: dict[str, dict[str, Any]] = {}
    for m in mcps:
        mcp_by_token[m["name"].lower()] = m
        mcp_by_token[m["key"].lower()] = m

    skill_by_name = {s["name"].lower(): s for s in skills}

    models: dict[str, dict[str, int]] = collections.defaultdict(
        lambda: {"turns": 0, "input": 0, "cache_read": 0, "output": 0}
    )
    daily: dict[str, dict[str, int]] = collections.defaultdict(
        lambda: {"turns": 0, "input": 0, "cache_read": 0, "output": 0, "tools": 0}
    )
    tool_counts_total: collections.Counter[str] = collections.Counter()
    tool_counts_window: collections.Counter[str] = collections.Counter()
    file_touches: collections.Counter[str] = collections.Counter()
    sessions: list[dict[str, Any]] = []
    delegations: dict[str, dict[str, Any]] = {
        "claude": {"calls_window": 0, "calls_total": 0, "tools": collections.Counter(), "last_used": None},
        "codex": {"calls_window": 0, "calls_total": 0, "tools": collections.Counter(), "last_used": None},
    }

    total_convs = 0
    window_convs = 0

    if brain_dir.is_dir():
        for conv_dir in sorted(brain_dir.iterdir()):
            if not conv_dir.is_dir():
                continue
            tfile = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            if not tfile.is_file():
                continue
            total_convs += 1

            sess_first_ts: dt.datetime | None = None
            sess_last_ts: dt.datetime | None = None
            sess_models: collections.Counter[str] = collections.Counter()
            sess_tools: collections.Counter[str] = collections.Counter()
            sess_input = 0
            sess_cache = 0
            sess_output = 0
            sess_turns = 0
            sess_title = ""

            try:
                with tfile.open("r", encoding="utf-8", errors="replace") as fh:
                    for raw_line in fh:
                        raw_line = raw_line.strip()
                        if not raw_line:
                            continue
                        try:
                            rec = json.loads(raw_line)
                        except Exception:
                            continue

                        ts = parse_iso_dt(rec.get("created_at"))
                        if ts:
                            if sess_first_ts is None or ts < sess_first_ts:
                                sess_first_ts = ts
                            if sess_last_ts is None or ts > sess_last_ts:
                                sess_last_ts = ts
                        in_window = bool(ts and ts >= cutoff)
                        day_key = ts.astimezone().strftime("%Y-%m-%d") if ts else None

                        if rec.get("type") == "USER_INPUT" and not sess_title:
                            content = str(rec.get("content", ""))
                            m_req = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.S)
                            snippet = (m_req.group(1) if m_req else content).strip().splitlines()[0]
                            sess_title = snippet[:90]

                        if rec.get("type") == "PLANNER_RESPONSE":
                            sess_turns += 1
                            model = str(rec.get("model") or "unknown")
                            inp = int(rec.get("input_tokens") or 0)
                            cache = int(rec.get("cache_read_tokens") or 0)
                            out = int(rec.get("output_tokens") or 0)
                            sess_models[model] += 1
                            sess_input += inp
                            sess_cache += cache
                            sess_output += out

                            if in_window:
                                models[model]["turns"] += 1
                                models[model]["input"] += inp
                                models[model]["cache_read"] += cache
                                models[model]["output"] += out
                                if day_key:
                                    daily[day_key]["turns"] += 1
                                    daily[day_key]["input"] += inp
                                    daily[day_key]["cache_read"] += cache
                                    daily[day_key]["output"] += out

                            tcalls = rec.get("tool_calls") or []
                            if isinstance(tcalls, list):
                                for tc in tcalls:
                                    if not isinstance(tc, dict):
                                        continue
                                    tname = str(tc.get("name") or "")
                                    if not tname:
                                        continue
                                    sess_tools[tname] += 1
                                    tool_counts_total[tname] += 1
                                    if in_window:
                                        tool_counts_window[tname] += 1
                                        if day_key:
                                            daily[day_key]["tools"] += 1

                                    args = tc.get("args") or {}
                                    args_str = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else str(args)

                                    # MCP tracking + Claude/Codex delegation tracking
                                    matched_mcp = None
                                    if tname == "call_mcp_tool" and isinstance(args, dict):
                                        srv = str(args.get("ServerName") or "").strip('"').lower()
                                        sub_tool = str(args.get("ToolName") or "").strip('"')
                                        matched_mcp = mcp_by_token.get(srv)
                                        if not matched_mcp and "_" in srv:
                                            matched_mcp = mcp_by_token.get(srv.split("_", 1)[0]) or mcp_by_token.get(srv.split("_", 1)[1])
                                        if "claude" in srv:
                                            delegations["claude"]["calls_total"] += 1
                                            if in_window:
                                                delegations["claude"]["calls_window"] += 1
                                            delegations["claude"]["tools"][sub_tool or "claude"] += 1
                                            if ts:
                                                d_day = ts.astimezone().strftime("%Y-%m-%d")
                                                if not delegations["claude"]["last_used"] or d_day > delegations["claude"]["last_used"]:
                                                    delegations["claude"]["last_used"] = d_day
                                        elif "codex" in srv:
                                            delegations["codex"]["calls_total"] += 1
                                            if in_window:
                                                delegations["codex"]["calls_window"] += 1
                                            delegations["codex"]["tools"][sub_tool or "codex"] += 1
                                            if ts:
                                                d_day = ts.astimezone().strftime("%Y-%m-%d")
                                                if not delegations["codex"]["last_used"] or d_day > delegations["codex"]["last_used"]:
                                                    delegations["codex"]["last_used"] = d_day
                                    elif tname.startswith("mcp_"):
                                        rest = tname[4:].lower()
                                        for k, m_obj in mcp_by_token.items():
                                            if rest.startswith(k):
                                                matched_mcp = m_obj
                                                break

                                    if matched_mcp:
                                        matched_mcp["calls_total"] += 1
                                        if in_window:
                                            matched_mcp["calls_window"] += 1
                                        if ts:
                                            iso_day = ts.astimezone().strftime("%Y-%m-%d")
                                            if not matched_mcp["last_used"] or iso_day > matched_mcp["last_used"]:
                                                matched_mcp["last_used"] = iso_day

                                    # Skill tracking (read_file to */SKILL.md)
                                    if tname == "read_file" and isinstance(args, dict):
                                        p_skill = str(args.get("Path") or "").strip('"').replace("\\\\", "/").replace("\\", "/")
                                        m_sk = re.search(r"/([^/]+)/SKILL\.md$", p_skill, re.I)
                                        if m_sk:
                                            sk_name = m_sk.group(1).lower()
                                            sk_obj = skill_by_name.get(sk_name)
                                            if sk_obj:
                                                sk_obj["reads_total"] += 1
                                                if in_window:
                                                    sk_obj["reads_window"] += 1
                                                if ts:
                                                    iso_day = ts.astimezone().strftime("%Y-%m-%d")
                                                    if not sk_obj["last_used"] or iso_day > sk_obj["last_used"]:
                                                        sk_obj["last_used"] = iso_day

                                    # File touch tracking
                                    if tname in ("read_file", "edit_file", "write_file") and isinstance(args, dict):
                                        p_raw = str(args.get("Path") or "").strip('"')
                                        if p_raw:
                                            # Normalize to short display (never leak drive letters if inside home/vault)
                                            p_norm = p_raw.replace("\\\\", "/").replace("\\", "/")
                                            short = "/".join(p_norm.split("/")[-2:])
                                            if short:
                                                file_touches[short] += 1
            except Exception:
                continue

            if sess_last_ts and sess_last_ts >= cutoff:
                window_convs += 1

            sessions.append(
                {
                    "engine": "Antigravity",
                    "id": conv_dir.name[:8],
                    "title": sess_title or "(başlıksız)",
                    "last_ts": sess_last_ts.astimezone().strftime("%Y-%m-%d %H:%M") if sess_last_ts else "—",
                    "sort_ts": sess_last_ts.isoformat() if sess_last_ts else "",
                    "turns": sess_turns,
                    "input": sess_input,
                    "cache_read": sess_cache,
                    "output": sess_output,
                    "top_model": sess_models.most_common(1)[0][0] if sess_models else "—",
                    "tool_calls": sum(sess_tools.values()),
                }
            )

    # Scan Claude Code CLI sessions (~/.claude/projects/**/*.jsonl)
    claude_cli_convs = 0
    claude_cli_window = 0
    claude_projects = paths["claude_dir"] / "projects"
    if claude_projects.is_dir():
        for jfile in sorted(claude_projects.rglob("*.jsonl")):
            claude_cli_convs += 1
            c_turns = c_in = c_cache = c_out = c_tools = 0
            c_last: dt.datetime | None = None
            c_models: collections.Counter[str] = collections.Counter()
            c_title = ""
            try:
                with jfile.open("r", encoding="utf-8", errors="replace") as fh:
                    for raw_line in fh:
                        raw_line = raw_line.strip()
                        if not raw_line:
                            continue
                        try:
                            rec = json.loads(raw_line)
                        except Exception:
                            continue
                        ts = parse_iso_dt(rec.get("timestamp"))
                        if ts and (c_last is None or ts > c_last):
                            c_last = ts
                        in_w = bool(ts and ts >= cutoff)
                        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
                        if rec.get("type") == "user" and not c_title:
                            mc = msg.get("content")
                            if isinstance(mc, str) and mc.strip():
                                c_title = mc.strip().splitlines()[0][:90]
                        if rec.get("type") == "assistant" and isinstance(msg.get("usage"), dict):
                            u = msg["usage"]
                            c_turns += 1
                            mname = str(msg.get("model") or "claude-code")
                            c_models[mname] += 1
                            inp = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                            cache = int(u.get("cache_read_input_tokens") or 0)
                            out = int(u.get("output_tokens") or 0)
                            c_in += inp
                            c_cache += cache
                            c_out += out
                            if isinstance(msg.get("content"), list):
                                c_tools += sum(1 for b in msg["content"] if isinstance(b, dict) and b.get("type") == "tool_use")
                            if in_w:
                                models[mname]["turns"] += 1
                                models[mname]["input"] += inp
                                models[mname]["cache_read"] += cache
                                models[mname]["output"] += out
                                if ts:
                                    dk = ts.astimezone().strftime("%Y-%m-%d")
                                    daily[dk]["turns"] += 1
                                    daily[dk]["input"] += inp
                                    daily[dk]["cache_read"] += cache
                                    daily[dk]["output"] += out
            except Exception:
                continue
            if c_last and c_last >= cutoff:
                claude_cli_window += 1
            sessions.append(
                {
                    "engine": "Claude Code",
                    "id": jfile.stem[:8],
                    "title": c_title or jfile.parent.name,
                    "last_ts": c_last.astimezone().strftime("%Y-%m-%d %H:%M") if c_last else "—",
                    "sort_ts": c_last.isoformat() if c_last else "",
                    "turns": c_turns,
                    "input": c_in,
                    "cache_read": c_cache,
                    "output": c_out,
                    "top_model": c_models.most_common(1)[0][0] if c_models else "claude-code",
                    "tool_calls": c_tools,
                }
            )

    # Scan Codex CLI sessions (~/.codex/state_5.sqlite threads table)
    codex_cli_convs = 0
    codex_cli_window = 0
    codex_db = paths["codex_dir"] / "state_5.sqlite"
    if codex_db.is_file():
        try:
            con = sqlite3.connect(f"file:{codex_db}?mode=ro", uri=True)
            cur = con.cursor()
            rows = cur.execute(
                "SELECT id, title, model, tokens_used, updated_at FROM threads ORDER BY updated_at DESC LIMIT 50"
            ).fetchall()
            for tid, title, model_name, tok_used, upd in rows:
                codex_cli_convs += 1
                ts = None
                if isinstance(upd, (int, float)) and upd > 0:
                    ts = dt.datetime.fromtimestamp(upd / 1000.0 if upd > 1e12 else upd, tz=dt.timezone.utc)
                elif isinstance(upd, str):
                    ts = parse_iso_dt(upd)
                if ts and ts >= cutoff:
                    codex_cli_window += 1
                mname = str(model_name or "codex-cli")
                toks = int(tok_used or 0)
                if ts and ts >= cutoff and toks > 0:
                    models[mname]["turns"] += 1
                    models[mname]["input"] += toks
                sessions.append(
                    {
                        "engine": "Codex CLI",
                        "id": str(tid)[:8],
                        "title": str(title or "(başlıksız)")[:90],
                        "last_ts": ts.astimezone().strftime("%Y-%m-%d %H:%M") if ts else "—",
                        "sort_ts": ts.isoformat() if ts else "",
                        "turns": 1,
                        "input": toks,
                        "cache_read": 0,
                        "output": 0,
                        "top_model": mname,
                        "tool_calls": 0,
                    }
                )
            con.close()
        except Exception:
            pass

    # Scan MCP usage log (~/.gemini/antigravity/mcp_usage.jsonl) for Claude/Codex MCP calls
    mcp_usage_log = paths["antigravity_dir"] / "mcp_usage.jsonl"
    if mcp_usage_log.is_file():
        try:
            with mcp_usage_log.open("r", encoding="utf-8-sig", errors="replace") as fh:
                for raw_line in fh:
                    raw_line = raw_line.strip()
                    if not raw_line:
                        continue
                    try:
                        rec = json.loads(raw_line)
                    except Exception:
                        continue
                    ts = parse_iso_dt(rec.get("ts"))
                    if not (ts and ts >= cutoff):
                        continue
                    mname = str(rec.get("model") or rec.get("engine") or "mcp")
                    if rec.get("estimated"):
                        mname = f"{mname} (tahmini)"
                    inp = int(rec.get("input_tokens") or 0)
                    cache = int(rec.get("cache_read_tokens") or 0)
                    out = int(rec.get("output_tokens") or 0)
                    models[mname]["turns"] += 1
                    models[mname]["input"] += inp
                    models[mname]["cache_read"] += cache
                    models[mname]["output"] += out
                    dk = ts.astimezone().strftime("%Y-%m-%d")
                    daily[dk]["turns"] += 1
                    daily[dk]["input"] += inp
                    daily[dk]["cache_read"] += cache
                    daily[dk]["output"] += out
                    sessions.append(
                        {
                            "engine": str(rec.get("engine") or "MCP"),
                            "id": str(rec.get("tool") or "mcp")[:12],
                            "title": f"MCP: {rec.get('tool', '')}",
                            "last_ts": ts.astimezone().strftime("%Y-%m-%d %H:%M"),
                            "sort_ts": ts.isoformat(),
                            "turns": 1,
                            "input": inp,
                            "cache_read": cache,
                            "output": out,
                            "top_model": mname,
                            "tool_calls": 1,
                        }
                    )
        except Exception:
            pass

    sessions.sort(key=lambda x: x["sort_ts"], reverse=True)

    engines = {
        "antigravity": {"convs_total": total_convs, "convs_window": window_convs},
        "claude": {
            "cli_convs_total": claude_cli_convs,
            "cli_convs_window": claude_cli_window,
            "mcp_calls_window": delegations["claude"]["calls_window"],
            "mcp_calls_total": delegations["claude"]["calls_total"],
            "mcp_tools": dict(delegations["claude"]["tools"]),
            "last_used": delegations["claude"]["last_used"],
            "installed": paths["claude_dir"].is_dir(),
        },
        "codex": {
            "cli_convs_total": codex_cli_convs,
            "cli_convs_window": codex_cli_window,
            "mcp_calls_window": delegations["codex"]["calls_window"],
            "mcp_calls_total": delegations["codex"]["calls_total"],
            "mcp_tools": dict(delegations["codex"]["tools"]),
            "last_used": delegations["codex"]["last_used"],
            "installed": paths["codex_dir"].is_dir(),
        },
    }

    return {
        "total_convs": total_convs,
        "window_convs": window_convs,
        "engines": engines,
        "models": dict(models),
        "daily": dict(sorted(daily.items())),
        "top_tools_window": tool_counts_window.most_common(20),
        "top_tools_total": tool_counts_total.most_common(20),
        "top_files": file_touches.most_common(15),
        "sessions": sessions[:60],
    }


def scan_vault_health(paths: dict[str, Path], rules: list[dict[str, Any]]) -> dict[str, Any]:
    vault = paths["vault"]
    skip_dirs = {".git", ".obsidian", "receipts", "daily", ".agents", "scripts", "Video-Motoru", "__pycache__"}
    skip_rel_prefixes = ("knowledge/v3/", "daily/v3/")

    all_md_files: list[Path] = []
    note_stems: set[str] = set()
    note_rel_paths: set[str] = set()

    for root, dirs, files in os.walk(vault):
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
        for fname in files:
            if not fname.lower().endswith(".md"):
                continue
            p = Path(root) / fname
            rel = p.relative_to(vault).as_posix()
            if any(rel.startswith(pref) for pref in skip_rel_prefixes):
                continue
            if rel.endswith("Sinir-Sistemi.md"):
                continue
            all_md_files.append(p)
            note_stems.add(p.stem.lower())
            note_rel_paths.add(rel.lower())
            note_rel_paths.add(rel[:-3].lower())

    broken_links: list[dict[str, str]] = []
    hardcoded_drives: list[dict[str, str]] = []
    stale_inbox: list[dict[str, Any]] = []

    wikilink_re = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]+)?(?:\|[^\[\]]+)?\]\]")
    drive_re = re.compile(r"(?<![A-Za-z0-9_])([C-Z]:\\[^\s`\"'<>)]+)")
    fenced_re = re.compile(r"```.*?```", re.S)
    inline_code_re = re.compile(r"`[^`]+`")

    now_ts = dt.datetime.now().timestamp()

    for p in all_md_files:
        rel = p.relative_to(vault).as_posix()
        raw = read_text_safe(p)
        cleaned = inline_code_re.sub("", fenced_re.sub("", raw))

        # 1. Broken wikilinks
        for m in wikilink_re.finditer(cleaned):
            target = m.group(1).strip()
            if not target or target.startswith("http"):
                continue
            t_low = target.lower()
            if t_low.endswith(".md"):
                t_low = t_low[:-3]
            stem_only = t_low.split("/")[-1]
            if (
                t_low not in note_stems
                and t_low not in note_rel_paths
                and stem_only not in note_stems
                and not (vault / target).exists()
                and not (vault / f"{target}.md").exists()
            ):
                # Ignore obvious placeholders like [[not]], [[dosya-adi]]
                if t_low in {"not", "dosya-adi", "ilgili-not", "proje"}:
                    continue
                broken_links.append({"file": rel, "target": target})

        # 2. Hardcoded drive letters (excluding Kurallar / MOC explanatory notes)
        if not rel.startswith("00_Ana_MOC_Indeks") and not rel.startswith("🔮 850-Companion/Kurallar"):
            for m in drive_re.finditer(cleaned):
                hardcoded_drives.append({"file": rel, "match": m.group(1)[:60]})
                break

        # 3. Stale Inbox notes (>14 days untouched)
        if rel.startswith("📥 000-Inbox/"):
            try:
                age_days = int((now_ts - p.stat().st_mtime) // 86400)
                if age_days >= 14:
                    stale_inbox.append({"file": rel, "age_days": age_days})
            except Exception:
                pass

    # 4. Lightweight rule overlap / tension heuristic
    tensions: list[dict[str, str]] = []
    seen_headings: dict[str, str] = {}
    for r in rules:
        for line in r["text"].splitlines():
            if line.startswith("## ") or line.startswith("### "):
                h = re.sub(r"[^a-zçğıöşü0-9 ]", "", line.lower()).strip()
                if len(h) >= 8:
                    if h in seen_headings and seen_headings[h] != r["path"]:
                        tensions.append(
                            {
                                "type": "Tekrar Başlık",
                                "detail": f"'{line.strip()}' hem `{seen_headings[h]}` hem `{r['path']}` içinde geçiyor.",
                            }
                        )
                    else:
                        seen_headings[h] = r["path"]

    return {
        "total_notes": len(all_md_files),
        "broken_links": broken_links[:40],
        "broken_links_total": len(broken_links),
        "hardcoded_drives": hardcoded_drives[:30],
        "hardcoded_drives_total": len(hardcoded_drives),
        "stale_inbox": sorted(stale_inbox, key=lambda x: x["age_days"], reverse=True),
        "tensions": tensions[:20],
    }


def build_markdown(report: dict[str, Any]) -> str:
    meta = report["meta"]
    rules = report["rules"]
    mcps = report["mcps"]
    skills = report["skills"]
    hooks = report["hooks"]
    tx = report["transcripts"]
    health = report["health"]

    always_rules = [r for r in rules if r["load_mode"] in ("Always loaded", "Vault Always", "Vault Core")]
    always_tokens = sum(r["tokens"] for r in always_rules)
    always_lines = sum(r["lines"] for r in always_rules)

    active_mcps = [m for m in mcps if not m["disabled"]]
    unused_active_mcps = [m for m in active_mcps if m["calls_window"] == 0]
    unused_skills = [s for s in skills if s["reads_window"] == 0]

    tot_in = sum(v["input"] for v in tx["models"].values())
    tot_cache = sum(v["cache_read"] for v in tx["models"].values())
    tot_out = sum(v["output"] for v in tx["models"].values())
    cache_pct = (tot_cache / (tot_in + tot_cache) * 100.0) if (tot_in + tot_cache) > 0 else 0.0
    eng = tx["engines"]
    cl_summary = f"{eng['claude']['mcp_calls_window']} MCP çağrısı · {eng['claude']['cli_convs_window']} CLI oturumu"
    cx_summary = f"{eng['codex']['mcp_calls_window']} MCP çağrısı · {eng['codex']['cli_convs_window']} CLI oturumu"

    lines: list[str] = [
        "---",
        f"updated: {meta['generated_at']}",
        "tags:",
        "  - sinir-sistemi",
        "  - antigravity",
        "  - rapor",
        "source: scripts/sinir_sistemi.py",
        "status: active",
        "---",
        "",
        "# 🧠 İkinci Beyin Sinir Sistemi — Antigravity, Claude & Codex Röntgeni",
        "",
        f"> Otomatik üretildi: **{meta['generated_at']}** · Pencere: **Son {meta['window_days']} gün** · İnteraktif görünüm: `scripts/sinir-sistemi.html`",
        "> Bu not makineye özeldir ve otomatik yüklenen kurallara dahil değildir (**0 token** arka plan yükü).",
        "",
        "## 📊 Özet Gösterge",
        "",
        "| Metrik | Değer |",
        "| :--- | :--- |",
        f"| **Her oturumda yüklenen kural** | {len(always_rules)} dosya · {fmt_int(always_lines)} satır · **~{fmt_int(always_tokens)} token** |",
        f"| **MCP Sunucuları** | {len(active_mcps)} aktif / {len(mcps) - len(active_mcps)} kapalı · **{len(unused_active_mcps)} aktif MCP son {meta['window_days']} günde hiç çağrılmadı** |",
        f"| **Beceriler (Skills)** | {len(skills)} kurulu · **{len(skills) - len(unused_skills)} kullanıldı** / {len(unused_skills)} hiç çağrılmadı |",
        f"| **Kancalar (Hooks)** | {len(hooks)} tanımlı |",
        f"| **Antigravity Oturumları** | Toplam {tx['total_convs']} sohbet (son {meta['window_days']} günde {tx['window_convs']}) |",
        f"| **Claude Code** | {cl_summary} (son kullanım: {eng['claude']['last_used'] or '—'}) |",
        f"| **Codex (ChatGPT)** | {cx_summary} (son kullanım: {eng['codex']['last_used'] or '—'}) |",
        f"| **Son {meta['window_days']}g Token & Cache** | Giriş: {fmt_int(tot_in)} · Cache: {fmt_int(tot_cache)} (**%{cache_pct:.1f} isabet**) · Çıkış: {fmt_int(tot_out)} |",
        f"| **Kasa Sağlığı** | {health['total_notes']} not · {health['broken_links_total']} kırık link · {health['hardcoded_drives_total']} sabit yol · {len(health['stale_inbox'])} bekleyen Inbox |",
        "",
        "## 🗺️ Bağlantı Haritası",
        "",
        "```mermaid",
        "flowchart LR",
        f'  AGY["Antigravity ({tx["window_convs"]} sohbet)"]',
        f'  CL["Claude Code ({eng["claude"]["mcp_calls_window"]} MCP / {eng["claude"]["cli_convs_window"]} CLI)"]',
        f'  CX["Codex ({eng["codex"]["mcp_calls_window"]} MCP / {eng["codex"]["cli_convs_window"]} CLI)"]',
        f'  R["Kurallar ({len(always_rules)} dosya / ~{fmt_int(always_tokens)} tok)"]',
        f'  M["MCP ({len(active_mcps)} aktif / {len(unused_active_mcps)} atıl)"]',
        f'  S["Skills ({len(skills) - len(unused_skills)}/{len(skills)} aktif)"]',
        f'  H["Hooks ({len(hooks)})"]',
        f'  IB["İkinci Beyin ({health["total_notes"]} not)"]',
        "  R --> AGY",
        "  M <--> AGY",
        "  S --> AGY",
        "  H --> AGY",
        "  AGY <--> CL",
        "  AGY <--> CX",
        "  AGY <--> IB",
        "```",
        "",
        "## 📜 Kurallar ve Bağlam Yükü",
        "",
        "| Dosya | Kapsam | Yükleme | Satır | ~Token | Uyarı |",
        "| :--- | :--- | :--- | ---: | ---: | :--- |",
    ]

    for r in sorted(rules, key=lambda x: x["tokens"], reverse=True):
        warn_str = ", ".join(r["warnings"]) if r["warnings"] else "—"
        lines.append(
            f"| `{r['path']}` | {r['scope']} | {r['load_mode']} | {r['lines']} | {fmt_int(r['tokens'])} | {warn_str} |"
        )

    lines += [
        "",
        f"## 🔌 MCP Sunucuları — Gerçekten Kullanıldı mı? (Son {meta['window_days']} Gün)",
        "",
        "| Sunucu | Kaynak | Durum | Son Pencere | Toplam | Son Kullanım |",
        "| :--- | :--- | :--- | ---: | ---: | :--- |",
    ]
    for m in sorted(mcps, key=lambda x: (x["disabled"], -x["calls_window"], -x["calls_total"], x["name"])):
        if m["disabled"]:
            st = "⚫ Kapalı"
        elif m["calls_window"] > 0:
            st = "🟢 Aktif"
        else:
            st = "🟡 Atıl (0 çağrı)"
        lines.append(
            f"| `{m['name']}` | {m['source']} | {st} | {m['calls_window']} | {m['calls_total']} | {m['last_used'] or '—'} |"
        )

    lines += [
        "",
        f"## 🧩 Beceriler (Skills) — Kullanılanlar (Son {meta['window_days']} Gün)",
        "",
    ]
    used_skills = [s for s in skills if s["reads_total"] > 0]
    if used_skills:
        lines += [
            "| Beceri | Kaynak | Son Pencere | Toplam | Son Kullanım |",
            "| :--- | :--- | ---: | ---: | :--- |",
        ]
        for s in sorted(used_skills, key=lambda x: (-x["reads_window"], -x["reads_total"], x["name"])):
            lines.append(
                f"| `{s['name']}` | {s['source']} | {s['reads_window']} | {s['reads_total']} | {s['last_used'] or '—'} |"
            )
    else:
        lines.append("_Bu pencerede `SKILL.md` okuması kaydedilmedi._")

    if unused_skills:
        unused_names = ", ".join(f"`{s['name']}`" for s in unused_skills[:25])
        extra = f" *(+{len(unused_skills) - 25} daha)*" if len(unused_skills) > 25 else ""
        lines += ["", f"**Hiç çağrılmayan beceriler ({len(unused_skills)}):** {unused_names}{extra}"]

    lines += [
        "",
        f"## 🤖 Model ve Token Kullanımı (Son {meta['window_days']} Gün)",
        "",
        "| Model | Tur | Yeni Giriş | Cache Okuma | Cache % | Çıkış |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for model_name, st in sorted(tx["models"].items(), key=lambda kv: kv[1]["input"] + kv[1]["cache_read"], reverse=True):
        denom = st["input"] + st["cache_read"]
        cp = (st["cache_read"] / denom * 100.0) if denom > 0 else 0.0
        lines.append(
            f"| `{model_name}` | {st['turns']} | {fmt_int(st['input'])} | {fmt_int(st['cache_read'])} | %{cp:.1f} | {fmt_int(st['output'])} |"
        )

    lines += [
        "",
        "## 🩺 Kasa Sağlığı ve Çakışma Adayları",
        "",
    ]
    if health["broken_links"]:
        lines.append(f"### Kırık `[[wikilink]]` ({health['broken_links_total']})")
        for item in health["broken_links"][:15]:
            lines.append(f"- `{item['file']}` → `[[{item['target']}]]`")
        if health["broken_links_total"] > 15:
            lines.append(f"- _...ve {health['broken_links_total'] - 15} kırık bağlantı daha (tamamı HTML panoda)._")
        lines.append("")
    else:
        lines.append("- ✅ Kırık `[[wikilink]]` bulunmadı.")

    if health["hardcoded_drives"]:
        lines.append(f"### Sabit Sürücü Yolu Sızıntısı ({health['hardcoded_drives_total']})")
        for item in health["hardcoded_drives"][:10]:
            lines.append(f"- `{item['file']}` → `{item['match']}`")
        lines.append("")
    else:
        lines.append("- ✅ Kasa notlarında sabit sürücü harfi sızıntısı bulunmadı.")

    if health["stale_inbox"]:
        lines.append(f"### 14+ Gün Bekleyen Inbox Notları ({len(health['stale_inbox'])})")
        for item in health["stale_inbox"][:10]:
            lines.append(f"- `{item['file']}` ({item['age_days']} gün)")
        lines.append("")
    else:
        lines.append("- ✅ 14 günden uzun bekleyen Inbox notu yok.")

    if health["tensions"]:
        lines.append(f"### Tekrar / Çakışma Adayları ({len(health['tensions'])})")
        for item in health["tensions"][:10]:
            lines.append(f"- **{item['type']}:** {item['detail']}")
        lines.append("")
    else:
        lines.append("- ✅ Kural dosyalarında tekrar eden başlık çakışması bulunmadı.")

    return "\n".join(lines).strip() + "\n"


def build_html(report: dict[str, Any]) -> str:
    # Strip raw rule text from embedded JSON to keep HTML compact & fast
    slim = {
        "meta": report["meta"],
        "rules": [{k: v for k, v in r.items() if k != "text"} for r in report["rules"]],
        "mcps": report["mcps"],
        "skills": report["skills"],
        "hooks": report["hooks"],
        "transcripts": report["transcripts"],
        "health": report["health"],
    }
    data_json = json.dumps(slim, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>İkinci Beyin Sinir Sistemi</title>
<style>
  :root {{
    --bg: #0e1117;
    --surface: #161b22;
    --surface2: #1f2633;
    --border: #2c3444;
    --text: #e6edf3;
    --title: #ffffff;
    --muted: #8b949e;
    --accent: #f0a030;
    --green: #3fb950;
    --blue: #58a6ff;
    --red: #f85149;
    --purple: #bc8cff;
  }}
  [data-theme="light"] {{
    --bg: #f6f8fa;
    --surface: #ffffff;
    --surface2: #f0f3f6;
    --border: #d0d7de;
    --text: #1f2328;
    --title: #111111;
    --muted: #59636e;
    --accent: #c97a00;
    --green: #1a7f37;
    --blue: #0969da;
    --red: #cf222e;
    --purple: #8250df;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.5;
  }}
  header {{
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;
    padding: 16px 24px; border-bottom: 1px solid var(--border); background: var(--surface);
    position: sticky; top: 0; z-index: 10;
  }}
  .brand {{ display: flex; align-items: center; gap: 10px; }}
  .brand h1 {{ margin: 0; }}
  .brand #metaLine {{ font-size: 12px; color: var(--muted); display: block; margin-top: 2px; }}
  nav {{ display: flex; gap: 6px; flex-wrap: wrap; }}
  nav button, .theme-btn {{
    background: var(--surface2); color: var(--text); border: 1px solid var(--border);
    padding: 7px 13px; border-radius: 8px; cursor: pointer; font-size: 13px; font-weight: 500;
  }}
  nav button.active {{ background: var(--accent); color: #111; border-color: var(--accent); }}
  main {{ max-width: 1280px; margin: 0 auto; padding: 20px 24px 60px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 22px; }}
  .kpi {{
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px;
  }}
  .kpi .label {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.4px; }}
  .kpi .val {{ font-size: 24px; font-weight: 700; margin-top: 4px; }}
  .kpi .sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
  .grid2 {{ display: grid; grid-template-columns: 1.3fr 1fr; gap: 16px; margin-bottom: 20px; }}
  @media (max-width: 900px) {{ .grid2 {{ grid-template-columns: 1fr; }} }}
  .card {{
    background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; margin-bottom: 16px;
  }}
  .card h2 {{ margin: 0 0 12px; font-size: 15px; display: flex; justify-content: space-between; align-items: center; }}
  .tab-panel {{ display: none; }}
  .tab-panel.active {{ display: block; }}
  .controls {{ display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; align-items: center; }}
  input[type="search"] {{
    background: var(--surface2); color: var(--text); border: 1px solid var(--border);
    padding: 7px 11px; border-radius: 8px; min-width: 240px; font-size: 13px;
  }}
  label.chk {{ font-size: 13px; color: var(--muted); display: flex; align-items: center; gap: 6px; cursor: pointer; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 8px 10px; text-align: left; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  code {{ background: var(--surface2); padding: 2px 6px; border-radius: 5px; font-size: 12px; }}
  .pill {{
    display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
  }}
  .pill.green {{ background: rgba(63,185,80,0.16); color: var(--green); }}
  .pill.amber {{ background: rgba(240,160,48,0.18); color: var(--accent); }}
  .pill.red {{ background: rgba(248,81,73,0.16); color: var(--red); }}
  .pill.gray {{ background: var(--surface2); color: var(--muted); }}
  .bar-wrap {{ width: 100%; background: var(--surface2); height: 8px; border-radius: 4px; overflow: hidden; }}
  .bar {{ height: 100%; background: var(--accent); border-radius: 4px; }}
  .bar.blue {{ background: var(--blue); }}
  .bar.green {{ background: var(--green); }}
  svg.map {{ width: 100%; height: 320px; display: block; }}
  .node {{ cursor: pointer; }}
  .node circle {{ transition: transform 0.15s ease; }}
  .node:hover circle {{ stroke-width: 3; }}
  .detail-box {{
    background: var(--surface2); border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 14px; font-size: 13px; margin-top: 10px;
  }}
  .chart-bars {{ display: flex; align-items: flex-end; gap: 6px; height: 140px; padding-top: 12px; }}
  .chart-col {{ flex: 1; display: flex; flex-direction: column; align-items: center; gap: 4px; min-width: 18px; }}
  .chart-col .col-bar {{ width: 100%; max-width: 28px; background: var(--blue); border-radius: 4px 4px 0 0; }}
  .chart-col .col-lbl {{ font-size: 10px; color: var(--muted); }}
  .empty {{ color: var(--muted); font-size: 13px; padding: 8px 0; }}
</style>
</head>
<body>
<header>
  <div class="brand">
    <div>
      <h1 style="display:flex;align-items:center;gap:6px;line-height:1.1"><span style="font-size:clamp(25px,2.7vw,34px);line-height:1;transform:translateY(-5px);font-style:normal">🧠</span><span style="font-family:'Segoe UI Variable Display','Segoe UI',system-ui,sans-serif;font-size:clamp(16px,1.7vw,22px);color:var(--title);font-weight:700;font-style:normal;letter-spacing:-0.4px">İkinci Beyin Sinir Sistemi</span></h1>
      <span id="metaLine"></span>
    </div>
  </div>
  <nav id="tabs">
    <button class="active" data-tab="overview">Harita & Özet</button>
    <button data-tab="rules">Kurallar</button>
    <button data-tab="usage">Gerçekten Kullanıldı mı?</button>
    <button data-tab="health">Sağlık & Çakışma</button>
    <button data-tab="sessions">Oturumlar</button>
  </nav>
  <button class="theme-btn" id="themeBtn">☀️ / 🌙</button>
</header>

<main>
  <div class="kpis" id="kpis"></div>

  <section id="tab-overview" class="tab-panel active">
    <div class="grid2">
      <div class="card">
        <h2>İnteraktif Sistem Haritası <span style="font-size:12px;color:var(--muted)">Düğüme tıkla</span></h2>
        <svg class="map" id="mapSvg" viewBox="0 0 680 320"></svg>
        <div class="detail-box" id="nodeDetail">Bir düğüme tıklayarak bağlı kuralları, MCP'leri veya sağlık özetini incele.</div>
      </div>
      <div class="card">
        <h2>Model & Cache İsabeti</h2>
        <div id="modelBars"></div>
        <h2 style="margin-top:18px">Günlük Aktivite (Tur)</h2>
        <div class="chart-bars" id="dailyChart"></div>
      </div>
    </div>
    <div class="grid2">
      <div class="card">
        <h2>En Çok Çağrılan Araçlar</h2>
        <table id="topToolsTbl"></table>
      </div>
      <div class="card">
        <h2>En Çok Dokunulan Dosyalar</h2>
        <table id="topFilesTbl"></table>
      </div>
    </div>
  </section>

  <section id="tab-rules" class="tab-panel">
    <div class="card">
      <h2>Kurallar & Tahmini Token Yükü</h2>
      <div class="controls">
        <input type="search" id="ruleSearch" placeholder="Kural veya kapsam ara..." />
        <label class="chk"><input type="checkbox" id="onlyAlways" /> Sadece her oturumda yüklenenler</label>
      </div>
      <table id="rulesTbl"></table>
    </div>
  </section>

  <section id="tab-usage" class="tab-panel">
    <div class="card">
      <h2>MCP Sunucuları</h2>
      <div class="controls">
        <label class="chk"><input type="checkbox" id="onlyUnusedMcp" /> Sadece aktif ama hiç çağrılmayanlar</label>
      </div>
      <table id="mcpTbl"></table>
    </div>
    <div class="card">
      <h2>Beceriler (Skills)</h2>
      <div class="controls">
        <input type="search" id="skillSearch" placeholder="Beceri ara..." />
        <label class="chk"><input type="checkbox" id="onlyUnusedSkill" /> Sadece hiç çağrılmayanlar</label>
      </div>
      <table id="skillTbl"></table>
    </div>
  </section>

  <section id="tab-health" class="tab-panel">
    <div class="grid2">
      <div class="card">
        <h2>Kırık [[wikilink]] Bağlantıları</h2>
        <div id="brokenBox"></div>
      </div>
      <div class="card">
        <h2>Sabit Sürücü Yolu & Bekleyen Inbox (14g+)</h2>
        <div id="driveBox"></div>
        <h2 style="margin-top:16px">Tekrar / Çakışma Adayları</h2>
        <div id="tensionBox"></div>
      </div>
    </div>
  </section>

  <section id="tab-sessions" class="tab-panel">
    <div class="card">
      <h2>Oturum Geçmişi (Antigravity + Claude Code + Codex)</h2>
      <div class="controls">
        <input type="search" id="sessSearch" placeholder="Başlık, motor veya model ara..." />
        <select id="engineFilter" style="background:var(--surface2);color:var(--text);border:1px solid var(--border);padding:7px 10px;border-radius:8px;font-size:13px">
          <option value="">Tüm Motorlar</option>
          <option value="Antigravity">Antigravity</option>
          <option value="Claude Code">Claude Code</option>
          <option value="Codex CLI">Codex CLI</option>
        </select>
      </div>
      <table id="sessTbl"></table>
    </div>
  </section>
</main>

<script>
const DATA = {data_json};
const fmt = n => Number(n || 0).toLocaleString('tr-TR');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));

document.getElementById('metaLine').textContent =
  `Güncelleme: ${{DATA.meta.generated_at}} · Son ${{DATA.meta.window_days}} gün · Çevrimdışı yerel görünüm`;

// Theme toggle
document.getElementById('themeBtn').onclick = () => {{
  const cur = document.documentElement.getAttribute('data-theme');
  document.documentElement.setAttribute('data-theme', cur === 'light' ? 'dark' : 'light');
}};

// Tabs
document.querySelectorAll('#tabs button').forEach(btn => {{
  btn.onclick = () => {{
    document.querySelectorAll('#tabs button').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById('tab-' + btn.dataset.tab).classList.add('active');
  }};
}});

// KPIs
const alwaysRules = DATA.rules.filter(r => ['Always loaded','Vault Always','Vault Core'].includes(r.load_mode));
const alwaysTokens = alwaysRules.reduce((a, r) => a + r.tokens, 0);
const activeMcps = DATA.mcps.filter(m => !m.disabled);
const unusedMcps = activeMcps.filter(m => m.calls_window === 0);
const usedSkills = DATA.skills.filter(s => s.reads_window > 0);
const modelsArr = Object.entries(DATA.transcripts.models);
const totIn = modelsArr.reduce((a, [,v]) => a + v.input, 0);
const totCache = modelsArr.reduce((a, [,v]) => a + v.cache_read, 0);
const totOut = modelsArr.reduce((a, [,v]) => a + v.output, 0);
const cachePct = (totIn + totCache) ? ((totCache / (totIn + totCache)) * 100).toFixed(1) : '0.0';

const eng = DATA.transcripts.engines;
document.getElementById('kpis').innerHTML = [
  ['Otomatik Kural Yükü', `~${{fmt(alwaysTokens)}} tok`, `${{alwaysRules.length}} dosya · her oturum başı`],
  ['Çoklu Motor', `${{DATA.transcripts.window_convs}} AGY`, `Claude: ${{eng.claude.mcp_calls_window}} MCP / ${{eng.claude.cli_convs_window}} CLI · Codex: ${{eng.codex.mcp_calls_window}} MCP / ${{eng.codex.cli_convs_window}} CLI`],
  ['MCP Kullanımı', `${{activeMcps.length - unusedMcps.length}} / ${{activeMcps.length}}`, `${{unusedMcps.length}} aktif MCP hiç çağrılmadı`],
  ['Beceri (Skill)', `${{usedSkills.length}} / ${{DATA.skills.length}}`, `son ${{DATA.meta.window_days}} günde kullanılan`],
  ['Cache İsabeti', `%${{cachePct}}`, `Giriş: ${{fmt(totIn)}} · Çıkış: ${{fmt(totOut)}}`],
  ['Kasa Sağlığı', `${{DATA.health.broken_links_total + DATA.health.hardcoded_drives_total}} uyarı`, `${{DATA.health.total_notes}} not · ${{DATA.health.stale_inbox.length}} eski Inbox`]
].map(([l,v,s]) => `<div class="kpi"><div class="label">${{l}}</div><div class="val">${{v}}</div><div class="sub">${{s}}</div></div>`).join('');

// Interactive SVG Map
const clTools = Object.entries(eng.claude.mcp_tools || {{}}).map(([k,v]) => `${{k}} (${{v}})`).join(', ') || 'yok';
const cxTools = Object.entries(eng.codex.mcp_tools || {{}}).map(([k,v]) => `${{k}} (${{v}})`).join(', ') || 'yok';
const nodes = [
  {{ id: 'agy', x: 340, y: 160, r: 42, color: '#f0a030', label: 'Antigravity', sub: `${{DATA.transcripts.window_convs}} sohbet`,
     info: `Toplam ${{DATA.transcripts.total_convs}} kayıtlı sohbet, son ${{DATA.meta.window_days}} günde ${{DATA.transcripts.window_convs}} sohbet. Cache isabet oranı %${{cachePct}}.` }},
  {{ id: 'rules', x: 105, y: 60, r: 30, color: '#58a6ff', label: 'Kurallar', sub: `${{alwaysRules.length}} aktif`,
     info: `Her oturumda ~${{fmt(alwaysTokens)}} token yükleyen ${{alwaysRules.length}} temel kural dosyası (toplam ${{DATA.rules.length}} kural).` }},
  {{ id: 'mcps', x: 105, y: 255, r: 30, color: '#3fb950', label: 'MCP', sub: `${{activeMcps.length}} aktif`,
     info: `${{activeMcps.length}} aktif, ${{DATA.mcps.length - activeMcps.length}} kapalı MCP. Son ${{DATA.meta.window_days}} günde ${{unusedMcps.length}} aktif MCP hiç çağrılmadı.` }},
  {{ id: 'skills', x: 575, y: 60, r: 30, color: '#bc8cff', label: 'Skills', sub: `${{usedSkills.length}}/${{DATA.skills.length}}`,
     info: `${{DATA.skills.length}} kurulu beceriden ${{usedSkills.length}} tanesi son ${{DATA.meta.window_days}} günde okundu.` }},
  {{ id: 'vault', x: 575, y: 255, r: 32, color: '#f0a030', label: 'İkinci Beyin', sub: `${{DATA.health.total_notes}} not`,
     info: `${{DATA.health.total_notes}} not tarandı: ${{DATA.health.broken_links_total}} kırık wikilink, ${{DATA.health.hardcoded_drives_total}} sabit sürücü yolu, ${{DATA.health.stale_inbox.length}} bekleyen Inbox notu.` }},
  {{ id: 'claude', x: 235, y: 280, r: 28, color: '#d97757', label: 'Claude Code', sub: `${{eng.claude.mcp_calls_window}} MCP · ${{eng.claude.cli_convs_window}} CLI`,
     info: `Claude Code — Antigravity üzerinden ${{eng.claude.mcp_calls_window}} MCP çağrısı (${{clTools}}), doğrudan CLI oturumu: ${{eng.claude.cli_convs_window}}. Son kullanım: ${{eng.claude.last_used || '—'}}.` }},
  {{ id: 'codex', x: 445, y: 280, r: 28, color: '#10a37f', label: 'Codex', sub: `${{eng.codex.mcp_calls_window}} MCP · ${{eng.codex.cli_convs_window}} CLI`,
     info: `Codex (ChatGPT) — Antigravity üzerinden ${{eng.codex.mcp_calls_window}} MCP çağrısı (${{cxTools}}), doğrudan CLI oturumu: ${{eng.codex.cli_convs_window}}. Son kullanım: ${{eng.codex.last_used || '—'}}.` }},
  {{ id: 'hooks', x: 340, y: 38, r: 23, color: '#f85149', label: 'Hooks', sub: `${{DATA.hooks.length}}`,
     info: DATA.hooks.map(h => `${{h.name}} (${{h.source}})`).join(', ') || 'Tanımlı kanca yok.' }}
];
const svg = document.getElementById('mapSvg');
const center = nodes[0];
let svgHtml = '';
nodes.slice(1).forEach(n => {{
  svgHtml += `<line x1="${{center.x}}" y1="${{center.y}}" x2="${{n.x}}" y2="${{n.y}}" stroke="var(--border)" stroke-width="2" stroke-dasharray="4 4"/>`;
}});
nodes.forEach(n => {{
  svgHtml += `<g class="node" data-id="${{n.id}}">
    <circle cx="${{n.x}}" cy="${{n.y}}" r="${{n.r}}" fill="var(--surface2)" stroke="${{n.color}}" stroke-width="2"/>
    <text x="${{n.x}}" y="${{n.y - 2}}" text-anchor="middle" fill="var(--text)" font-size="12" font-weight="600">${{n.label}}</text>
    <text x="${{n.x}}" y="${{n.y + 13}}" text-anchor="middle" fill="var(--muted)" font-size="10">${{n.sub}}</text>
  </g>`;
}});
svg.innerHTML = svgHtml;
svg.querySelectorAll('.node').forEach(g => {{
  g.onclick = () => {{
    const n = nodes.find(x => x.id === g.dataset.id);
    document.getElementById('nodeDetail').innerHTML = `<strong>${{esc(n.label)}}:</strong> ${{esc(n.info)}}`;
  }};
}});

// Model bars + full token table
const maxModTok = Math.max(1, ...modelsArr.map(([,v]) => v.input + v.cache_read + v.output));
const sortedModels = modelsArr.sort((a,b) => (b[1].input + b[1].cache_read + b[1].output) - (a[1].input + a[1].cache_read + a[1].output));
document.getElementById('modelBars').innerHTML = sortedModels.length ? (
  sortedModels.map(([name, v]) => {{
    const total = v.input + v.cache_read + v.output;
    const denom = v.input + v.cache_read;
    const w = Math.max(4, Math.round(total / maxModTok * 100));
    const cp = denom ? ((v.cache_read / denom) * 100).toFixed(1) : '0.0';
    return `<div style="margin-bottom:10px">
      <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px;gap:8px;flex-wrap:wrap">
        <code>${{esc(name)}}</code>
        <span style="color:var(--muted)">Toplam <strong>${{fmt(total)}}</strong> tok · Cache %${{cp}}</span>
      </div>
      <div class="bar-wrap"><div class="bar green" style="width:${{w}}%"></div></div>
    </div>`;
  }}).join('') +
  `<table style="margin-top:12px">
    <tr><th>Model</th><th class="num">Tur</th><th class="num">Yeni Giriş</th><th class="num">Cache</th><th class="num">Çıkış</th><th class="num">Toplam</th></tr>` +
  sortedModels.map(([name, v]) => {{
    const total = v.input + v.cache_read + v.output;
    return `<tr><td><code>${{esc(name)}}</code></td><td class="num">${{v.turns}}</td><td class="num">${{fmt(v.input)}}</td><td class="num">${{fmt(v.cache_read)}}</td><td class="num">${{fmt(v.output)}}</td><td class="num"><strong>${{fmt(total)}}</strong></td></tr>`;
  }}).join('') +
  `<tr style="border-top:2px solid var(--border)"><td><strong>TOPLAM</strong></td><td class="num"><strong>${{sortedModels.reduce((a,[,v])=>a+v.turns,0)}}</strong></td><td class="num"><strong>${{fmt(totIn)}}</strong></td><td class="num"><strong>${{fmt(totCache)}}</strong></td><td class="num"><strong>${{fmt(totOut)}}</strong></td><td class="num"><strong>${{fmt(totIn+totCache+totOut)}}</strong></td></tr></table>`
) : '<div class="empty">Kayıt yok.</div>';

// Daily chart
const dailyEntries = Object.entries(DATA.transcripts.daily).slice(-14);
const maxTurns = Math.max(1, ...dailyEntries.map(([,v]) => v.turns));
document.getElementById('dailyChart').innerHTML = dailyEntries.map(([d, v]) => {{
  const h = Math.max(6, Math.round(v.turns / maxTurns * 110));
  return `<div class="chart-col" title="${{d}}: ${{v.turns}} tur, ${{v.tools}} araç">
    <div style="font-size:10px;color:var(--muted)">${{v.turns}}</div>
    <div class="col-bar" style="height:${{h}}px"></div>
    <div class="col-lbl">${{d.slice(5)}}</div>
  </div>`;
}}).join('') || '<div class="empty">Kayıt yok.</div>';

// Top tools & files
document.getElementById('topToolsTbl').innerHTML =
  '<tr><th>Araç</th><th class="num">Çağrı</th></tr>' +
  DATA.transcripts.top_tools_window.slice(0, 10).map(([k,v]) => `<tr><td><code>${{esc(k)}}</code></td><td class="num">${{fmt(v)}}</td></tr>`).join('');
document.getElementById('topFilesTbl').innerHTML =
  '<tr><th>Dosya</th><th class="num">Erişim</th></tr>' +
  DATA.transcripts.top_files.slice(0, 10).map(([k,v]) => `<tr><td><code>${{esc(k)}}</code></td><td class="num">${{fmt(v)}}</td></tr>`).join('');

// Rules table
function renderRules() {{
  const q = document.getElementById('ruleSearch').value.toLowerCase();
  const oa = document.getElementById('onlyAlways').checked;
  const rows = DATA.rules.filter(r => {{
    if (oa && !['Always loaded','Vault Always','Vault Core'].includes(r.load_mode)) return false;
    return (r.path + ' ' + r.scope).toLowerCase().includes(q);
  }}).sort((a,b) => b.tokens - a.tokens);
  const maxT = Math.max(1, ...rows.map(r => r.tokens));
  document.getElementById('rulesTbl').innerHTML =
    '<tr><th>Dosya</th><th>Kapsam</th><th>Yükleme</th><th class="num">Satır</th><th class="num">~Token</th><th style="width:120px">Ağırlık</th></tr>' +
    rows.map(r => `<tr>
      <td><code>${{esc(r.path)}}</code></td>
      <td>${{esc(r.scope)}}</td>
      <td><span class="pill ${{r.load_mode.includes('Always') || r.load_mode.includes('Core') ? 'amber' : 'gray'}}">${{esc(r.load_mode)}}</span></td>
      <td class="num">${{r.lines}}</td>
      <td class="num">${{fmt(r.tokens)}}</td>
      <td><div class="bar-wrap"><div class="bar" style="width:${{Math.max(4, Math.round(r.tokens/maxT*100))}}%"></div></div></td>
    </tr>`).join('');
}}
document.getElementById('ruleSearch').oninput = renderRules;
document.getElementById('onlyAlways').onchange = renderRules;
renderRules();

// MCP table
function renderMcp() {{
  const onlyU = document.getElementById('onlyUnusedMcp').checked;
  const rows = DATA.mcps.filter(m => !onlyU || (!m.disabled && m.calls_window === 0));
  document.getElementById('mcpTbl').innerHTML =
    '<tr><th>Sunucu</th><th>Kaynak</th><th>Durum</th><th class="num">Son Pencere</th><th class="num">Toplam</th><th>Son Kullanım</th></tr>' +
    rows.map(m => {{
      const pill = m.disabled ? '<span class="pill gray">Kapalı</span>' :
        m.calls_window > 0 ? '<span class="pill green">Aktif</span>' : '<span class="pill amber">Atıl (0)</span>';
      return `<tr><td><code>${{esc(m.name)}}</code></td><td>${{esc(m.source)}}</td><td>${{pill}}</td><td class="num">${{m.calls_window}}</td><td class="num">${{m.calls_total}}</td><td>${{m.last_used || '—'}}</td></tr>`;
    }}).join('');
}}
document.getElementById('onlyUnusedMcp').onchange = renderMcp;
renderMcp();

// Skill table
function renderSkills() {{
  const q = document.getElementById('skillSearch').value.toLowerCase();
  const onlyU = document.getElementById('onlyUnusedSkill').checked;
  const rows = DATA.skills.filter(s => {{
    if (onlyU && s.reads_window > 0) return false;
    return (s.name + ' ' + s.source).toLowerCase().includes(q);
  }}).sort((a,b) => b.reads_window - a.reads_window || a.name.localeCompare(b.name));
  document.getElementById('skillTbl').innerHTML =
    '<tr><th>Beceri</th><th>Kaynak</th><th class="num">Satır</th><th class="num">Son Pencere</th><th class="num">Toplam</th><th>Son Kullanım</th></tr>' +
    rows.map(s => `<tr><td><code>${{esc(s.name)}}</code></td><td>${{esc(s.source)}}</td><td class="num">${{s.lines}}</td><td class="num">${{s.reads_window}}</td><td class="num">${{s.reads_total}}</td><td>${{s.last_used || '—'}}</td></tr>`).join('');
}}
document.getElementById('skillSearch').oninput = renderSkills;
document.getElementById('onlyUnusedSkill').onchange = renderSkills;
renderSkills();

// Health
document.getElementById('brokenBox').innerHTML = DATA.health.broken_links.length
  ? '<table><tr><th>Not</th><th>Kırık Hedef</th></tr>' + DATA.health.broken_links.map(x => `<tr><td><code>${{esc(x.file)}}</code></td><td><code>[[${{esc(x.target)}}]]</code></td></tr>`).join('') + '</table>'
  : '<div class="empty">✅ Kırık wikilink yok.</div>';

document.getElementById('driveBox').innerHTML =
  (DATA.health.hardcoded_drives.length
    ? '<table><tr><th>Not</th><th>Sabit Yol</th></tr>' + DATA.health.hardcoded_drives.map(x => `<tr><td><code>${{esc(x.file)}}</code></td><td><code>${{esc(x.match)}}</code></td></tr>`).join('') + '</table>'
    : '<div class="empty">✅ Sabit sürücü yolu sızıntısı yok.</div>') +
  (DATA.health.stale_inbox.length
    ? '<h3 style="font-size:13px;margin:12px 0 6px">14+ Gün Bekleyen Inbox</h3><table><tr><th>Not</th><th class="num">Gün</th></tr>' + DATA.health.stale_inbox.map(x => `<tr><td><code>${{esc(x.file)}}</code></td><td class="num">${{x.age_days}}</td></tr>`).join('') + '</table>'
    : '<div class="empty" style="margin-top:8px">✅ 14+ gün bekleyen Inbox notu yok.</div>');

document.getElementById('tensionBox').innerHTML = DATA.health.tensions.length
  ? DATA.health.tensions.map(t => `<div style="margin-bottom:6px;font-size:13px"><span class="pill amber">${{esc(t.type)}}</span> ${{esc(t.detail)}}</div>`).join('')
  : '<div class="empty">✅ Tekrar eden başlık / çakışma adayı bulunmadı.</div>';

// Sessions
function renderSessions() {{
  const q = document.getElementById('sessSearch').value.toLowerCase();
  const ef = document.getElementById('engineFilter').value;
  const rows = DATA.transcripts.sessions.filter(s => (!ef || s.engine === ef) && (s.title + ' ' + s.top_model + ' ' + (s.engine || '')).toLowerCase().includes(q));
  document.getElementById('sessTbl').innerHTML =
    '<tr><th>Tarih</th><th>Motor</th><th>ID</th><th>İlk İstek</th><th>Model</th><th class="num">Tur</th><th class="num">Araç</th><th class="num">Giriş</th><th class="num">Cache</th><th class="num">Çıkış</th></tr>' +
    rows.map(s => `<tr><td>${{esc(s.last_ts)}}</td><td><span class="pill gray">${{esc(s.engine || 'Antigravity')}}</span></td><td><code>${{esc(s.id)}}</code></td><td>${{esc(s.title)}}</td><td><code>${{esc(s.top_model)}}</code></td><td class="num">${{s.turns}}</td><td class="num">${{s.tool_calls}}</td><td class="num">${{fmt(s.input)}}</td><td class="num">${{fmt(s.cache_read)}}</td><td class="num">${{fmt(s.output)}}</td></tr>`).join('');
}}
document.getElementById('sessSearch').oninput = renderSessions;
document.getElementById('engineFilter').onchange = renderSessions;
renderSessions();
</script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Antigravity + İkinci Beyin Sinir Sistemi Raporu")
    parser.add_argument("--vault", type=Path, default=None, help="Taranacak İkinci Beyin kasa yolu (varsayılan: otomatik)")
    parser.add_argument("--out-dir", type=Path, default=None, help="Çıktı klasörü (verilirse kasaya yazmaz, iki çıktıyı buraya yazar)")
    parser.add_argument("--days", type=int, default=30, help="İstatistik penceresi (gün, varsayılan: 30)")
    parser.add_argument("--open", action="store_true", help="Üretilen HTML panoyu tarayıcıda aç")
    args = parser.parse_args()

    script_path = Path(__file__).resolve()
    paths = discover_paths(script_path, vault_override=args.vault)

    rules = scan_rules(paths)
    mcps = scan_mcps(paths)
    skills = scan_skills(paths)
    hooks = scan_hooks(paths)
    transcripts = scan_transcripts(paths, mcps, skills, args.days)
    health = scan_vault_health(paths, rules)

    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    report = {
        "meta": {
            "generated_at": now_str,
            "window_days": args.days,
        },
        "rules": rules,
        "mcps": mcps,
        "skills": skills,
        "hooks": hooks,
        "transcripts": transcripts,
        "health": health,
    }

    if args.out_dir is not None:
        out_base = args.out_dir.expanduser().resolve()
        md_out = out_base / "Sinir-Sistemi.md"
        html_out = out_base / "sinir-sistemi.html"
    else:
        md_out = paths["vault"] / "🔮 850-Companion" / "Sinir-Sistemi.md"
        html_out = paths["vault"] / "scripts" / "sinir-sistemi.html"

    md_out.parent.mkdir(parents=True, exist_ok=True)
    html_out.parent.mkdir(parents=True, exist_ok=True)

    md_out.write_text(build_markdown(report), encoding="utf-8")
    html_out.write_text(build_html(report), encoding="utf-8")

    print(f"[OK] Obsidian notu : {md_out}")
    print(f"[OK] HTML pano     : {html_out}")
    print(
        f"[OZET] {len(rules)} kural | {len(mcps)} MCP | {len(skills)} skill | "
        f"{transcripts['total_convs']} sohbet | {health['broken_links_total']} kirik link"
    )

    if args.open:
        webbrowser.open(html_out.as_uri())

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
