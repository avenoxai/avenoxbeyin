#!/usr/bin/env python3
"""Günlük akış: deterministik operasyon özeti (günü başlat, günü kapat, haftayı kapat).

Yalnız Python 3.11+ standart kütüphanesi kullanır. Kasa içi verileri (receipts, tasks,
Threads.md, isteğe bağlı olarak `beyin.py doctor --json` ve `beyin.py recap`) ile
kasa dışındaki Git üretimini (commit ve aktif günde kirli repo durumu) tek Markdown
görünümünde birleştirir. Özel (`visibility: private` / `remote_allowed: false`)
kayıtların gövdesini okumaz; `.env` dosyalarına dokunmaz; kasa dışına yazmaz.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

STATUSES = ("active", "blocked", "waiting", "inbox", "done", "cancelled")
LEARNING_RE = re.compile(r"^(?:öğrenilen|ogrenilen|learned)\s*:\s*(.*)$", re.IGNORECASE)
ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
COMPANION_PREFERENCE = ("companion", "🔮 850-Companion")
NEXT_STEP_PREFIXES = (
    "- **Sonraki adım:**",
    "- **Sonraki Adım:**",
    "- **Sonraki:**",
    "- **Next step:**",
    "- **Next:**",
)
SKIP_SCAN_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".tox"}

WAITS = (0.015, 0.03, 0.06, 0.12, 0.24, 0.48)  # seconds between the attempts; under one second in all

LABELS = {
    "tr": {
        "daily_title": "Operasyon özeti",
        "weekly_title": "Haftalık operasyon özeti",
        "summary": "Özet",
        "doctor": "Beyin Sağlığı",
        "systemd": "Başarısız Systemd Birimleri",
        "git_commits": "Git Commit'leri",
        "dirty_repos": "Kirli Repolar",
        "receipts": "Ajan Kayıtları (Receipts)",
        "tasks": "Aktif ve Bloklu Görevler",
        "threads": "Aktif Konular (Threads)",
        "stale": "Bayatlama Adayları",
        "stale_tasks": "Bekleyen Görevler",
        "stale_threads": "Hareket Görmeyen Konular",
        "repo_breakdown": "Repo Dağılımı",
        "learnings": "Öğrenilenler",
        "current_status": "Güncel Durum",
        "none": "Yok",
        "withheld": "[özet gizlendi: özel veya güvenilmeyen kaynağa referans veriyor]",
        "learned_tag": "Öğrenilen",
        "table_header": "| Tarih | Commit | Repo | Kayıt |",
        "sync_status": "Eşitleme durumu",
        "over_limit": "Sınırı aşan companion dosyaları",
        "parallel_sessions": "Aktif paralel oturum",
        "pending_events": "Bekleyen hook olayı",
        "quarantined_events": "Karantinadaki olay",
        "missing_receipts": "Olası eksik receipt",
        "active_tasks": "Aktif görev",
        "blocked_tasks": "Bloklu görev",
        "active_threads": "Aktif konu",
        "failed_units": "Başarısız birim",
        "stale_days_suffix": "gündür güncel değil",
        "no_date": "tarih yok",
        "mode_label": "Mod",
        "git_missing": "Git bulunamadı; repo taraması atlandı.",
        "metric_labels": {
            "commits_count": "Commit sayısı",
            "repos_touched": "Dokunulan repo",
            "dirty_repos_count": "Kirli repo",
            "receipts_count": "Kayıt sayısı",
            "active_tasks_count": "Aktif görev",
            "blocked_tasks_count": "Bloklu görev",
            "active_threads_count": "Aktif konu",
            "stale_tasks_count": "Bayat görev adayı",
            "stale_threads_count": "Bayat konu adayı",
            "failed_units_count": "Başarısız birim",
            "private_skipped_count": "Atlanan özel kayıt",
            "withheld_count": "Gizlenen özet",
        },
        "check_title": "Günlük akış ortam denetimi",
        "check_ok": "Tamam",
        "check_warn": "Uyarı",
        "check_fail": "Hata",
        "cutoff_note": "Çalışma günü sınırı",
        "author_filter": "Yazar filtresi",
        "all_authors": "tüm yazarlar",
        "git_config_fallback": "git config boş (filtrelenmedi)",
        "window": "Zaman aralığı",
        "inbox_count": "Gelen kutusu bekleyen",
    },
    "en": {
        "daily_title": "Operations snapshot",
        "weekly_title": "Operations weekly",
        "summary": "Summary",
        "doctor": "Beyin Health",
        "systemd": "Failed Systemd Units",
        "git_commits": "Git Commits",
        "dirty_repos": "Dirty Repositories",
        "receipts": "Agent Receipts",
        "tasks": "Active & Blocked Tasks",
        "threads": "Active Threads",
        "stale": "Stale Candidates",
        "stale_tasks": "Stale Tasks",
        "stale_threads": "Inactive Threads",
        "repo_breakdown": "Repository Breakdown",
        "learnings": "Learnings",
        "current_status": "Current Status",
        "none": "None",
        "withheld": "[summary withheld: refers to a private or untrusted source]",
        "learned_tag": "Learned",
        "table_header": "| Date | Commits | Repositories | Receipts |",
        "sync_status": "Sync status",
        "over_limit": "Over-limit companion files",
        "parallel_sessions": "Active parallel sessions",
        "pending_events": "Pending hook events",
        "quarantined_events": "Quarantined hook events",
        "missing_receipts": "Potential missing receipts",
        "active_tasks": "Active tasks",
        "blocked_tasks": "Blocked tasks",
        "active_threads": "Active threads",
        "failed_units": "Failed units",
        "stale_days_suffix": "days stale",
        "no_date": "no date",
        "mode_label": "Mode",
        "git_missing": "Git not found; repository scan skipped.",
        "metric_labels": {
            "commits_count": "Commits count",
            "repos_touched": "Repos touched",
            "dirty_repos_count": "Dirty repos count",
            "receipts_count": "Receipts count",
            "active_tasks_count": "Active tasks count",
            "blocked_tasks_count": "Blocked tasks count",
            "active_threads_count": "Active threads count",
            "stale_tasks_count": "Stale tasks count",
            "stale_threads_count": "Stale threads count",
            "failed_units_count": "Failed units count",
            "private_skipped_count": "Private skipped count",
            "withheld_count": "Withheld summaries count",
        },
        "check_title": "Daily workflow environment check",
        "check_ok": "OK",
        "check_warn": "Warning",
        "check_fail": "Error",
        "cutoff_note": "Workday cutoff hour",
        "author_filter": "Author filter",
        "all_authors": "all authors",
        "git_config_fallback": "git config empty (unfiltered)",
        "window": "Window",
        "inbox_count": "Inbox waiting",
    },
}


def _configure_stdio():
    """Force UTF-8 output on terminals such as Windows cp1252/cp1254."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _patiently(operation, *paths, waits=WAITS, recheck=None):
    """Run a rename or a removal; wait only while Windows says that another program holds the file.

    A POSIX PermissionError is a real refusal and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230). A caller that looked at the file
    before it asked passes `recheck`: it looks again after each wait and raises when somebody saved meanwhile.
    """
    for attempt, wait in enumerate((*waits, None)):
        looking = attempt > 0 and recheck is not None
        try:
            if looking:
                recheck()
                looking = False
            return operation(*paths)
        except PermissionError as exc:  # while looking: the file cannot even be read yet
            if os.name != 'nt' or not looking and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            read_only = _read_only(paths[-1])
            if read_only or wait is None:
                exc.strerror = ('Dosya salt okunur; bu işareti kaldırıp yeniden deneyin' if read_only else
                                'Dosyayı başka bir program kullanıyor olabilir (virüs tarayıcı, OneDrive, açık '
                                'bir düzenleyici); biraz sonra yeniden deneyin')
                raise
        time.sleep(wait)


def atomic_write(path, content):
    """Replace a file atomically using a temporary file in the same directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8") if isinstance(content, str) else content
    fd, tmp_name = tempfile.mkstemp(prefix=".gunluk-akis-", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass
        _patiently(os.replace, tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def local_timezone(name=None):
    """Return the requested timezone or the system local timezone (POSIX and Windows safe)."""
    if name:
        try:
            return ZoneInfo(name)
        except ZoneInfoNotFoundError:
            if name.upper() == "UTC":
                return timezone.utc
            raise
    if os.name != "nt":
        try:
            localtime = Path("/etc/localtime").resolve()
            zone = str(localtime).split("/zoneinfo/", 1)[1]
            return ZoneInfo(zone)
        except (OSError, IndexError, ValueError, ZoneInfoNotFoundError):
            pass
    return datetime.now().astimezone().tzinfo


def active_workday(now, cutoff_hour=0):
    """Return the logical workday date for the given local timestamp and cutoff hour."""
    if cutoff_hour > 0 and now.hour < cutoff_hour:
        return now.date() - timedelta(days=1)
    return now.date()


def day_window(target_date, tz, cutoff_hour=0):
    """Return inclusive [start, end] datetimes for one logical workday."""
    start = datetime.combine(target_date, time(hour=cutoff_hour), tzinfo=tz)
    end = datetime.combine(target_date + timedelta(days=1), time(hour=cutoff_hour), tzinfo=tz) - timedelta(microseconds=1)
    return start, end


def find_vault(explicit=None):
    """Return the explicit vault path, or walk upward from cwd to locate beyin.py."""
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    current = Path.cwd().resolve()
    for candidate in (current, *current.parents):
        if (candidate / "beyin.py").is_file():
            return candidate
    return current


def find_companion_dir(vault, doctor_data=None):
    """Locate the vault's companion directory without hardcoding a single folder name."""
    vault = Path(vault).resolve()
    if isinstance(doctor_data, dict):
        reported = doctor_data.get("companion_dir")
        if isinstance(reported, str) and reported.strip():
            candidate = Path(reported)
            if not candidate.is_absolute():
                candidate = vault / candidate
            if candidate.is_dir():
                return candidate
    for preferred in COMPANION_PREFERENCE:
        candidate = vault / preferred
        if (candidate / "Threads.md").is_file():
            return candidate
    try:
        matches = [
            entry
            for entry in sorted(vault.iterdir())
            if entry.is_dir() and not entry.name.startswith(".") and (entry / "Threads.md").is_file()
        ]
    except OSError:
        return None
    return matches[0] if len(matches) == 1 else None


def is_private(record):
    """Return whether a frontmatter record must be excluded from output."""
    return record.get("visibility") == "private" or record.get("remote_allowed") is False


def read_frontmatter(path):
    """Read a JSON frontmatter object, returning None for malformed input."""
    try:
        with Path(path).open("rb", buffering=0) as stream:
            if stream.readline().strip() != b"---":
                return None
            lines = []
            for line in stream:
                if line.strip() == b"---":
                    value = json.loads(b"".join(lines).decode("utf-8"))
                    return value if isinstance(value, dict) else None
                lines.append(line)
    except (OSError, UnicodeError, ValueError):
        return None
    return None


def read_document(path):
    """Read receipt frontmatter and read its body only when the record is public."""
    try:
        with Path(path).open("rb", buffering=0) as stream:
            if stream.readline().strip() != b"---":
                return None, ""
            lines = []
            for line in stream:
                if line.strip() == b"---":
                    record = json.loads(b"".join(lines).decode("utf-8"))
                    if not isinstance(record, dict):
                        return None, ""
                    if is_private(record):
                        return record, ""
                    return record, stream.read().decode("utf-8", errors="replace")
                lines.append(line)
    except (OSError, UnicodeError, ValueError):
        pass
    return None, ""


def extract_learning(lines):
    """Extract the learning text from Turkish or English receipt lines."""
    for line in lines:
        match = LEARNING_RE.match(line.strip())
        if match:
            return match.group(1).strip()
    return ""


def is_meaningful_learning(text):
    """Return whether a learning contains more than a routine placeholder."""
    cleaned = str(text or "").strip().lower()
    if not cleaned:
        return False
    if cleaned in ("yok", "none", "n/a", "-"):
        return False
    if cleaned.startswith(("yok ", "yok(", "none ", "none(")):
        return False
    return True


def run_command(args, cwd=None, timeout=5, env=None):
    """Run a bounded subprocess and return stdout on exit code 0, else empty string."""
    try:
        result = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return ""


def _beyin_env():
    """Build a non-spawning environment for calling beyin.py."""
    env = os.environ.copy()
    env["BEYIN_V3_NO_SPAWN"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def read_beyin_doctor(vault, enabled=True, timeout=15):
    """Call `beyin.py doctor --json` and return a concise health summary, or None."""
    if not enabled:
        return None
    cli = Path(vault) / "beyin.py"
    if not cli.is_file():
        return None
    output = run_command([sys.executable, str(cli), "doctor", "--json"], cwd=vault, timeout=timeout, env=_beyin_env())
    if not output:
        return None
    try:
        raw = json.loads(output)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    sources = raw.get("companion_sources") if isinstance(raw.get("companion_sources"), dict) else {}
    hygiene = raw.get("companion_hygiene") if isinstance(raw.get("companion_hygiene"), dict) else {}
    parallel = raw.get("parallel_sessions") if isinstance(raw.get("parallel_sessions"), dict) else {}
    state_loc = raw.get("state_location") if isinstance(raw.get("state_location"), dict) else {}
    inbox = raw.get("inbox") if isinstance(raw.get("inbox"), dict) else {}
    over_limit = hygiene.get("over_limit")
    if not isinstance(over_limit, list):
        over_limit = []
    return {
        "sync_status": str(raw.get("sync_status") or ""),
        "companion_dir": str(sources.get("directory") or hygiene.get("directory") or ""),
        "over_limit_files": [str(item) for item in over_limit],
        "parallel_sessions_active": parallel.get("active") if isinstance(parallel.get("active"), int) else 0,
        "inbox": {
            "enabled": bool(inbox.get("enabled")),
            "count": inbox.get("count") if isinstance(inbox.get("count"), int) else None,
        },
        "pending_events": raw.get("pending_events") if isinstance(raw.get("pending_events"), int) else 0,
        "quarantined_hook_events": (
            raw.get("quarantined_hook_events") if isinstance(raw.get("quarantined_hook_events"), int) else 0
        ),
        "potential_missing_receipts": (
            raw.get("potential_missing_receipts") if isinstance(raw.get("potential_missing_receipts"), int) else 0
        ),
        "state_dir": str(state_loc.get("effective_state") or ""),
    }


def read_beyin_recap_withheld(vault, start_date, end_date, enabled=True, timeout=15):
    """Return relative receipt source paths that `beyin.py recap` marks as withheld."""
    if not enabled:
        return set()
    cli = Path(vault) / "beyin.py"
    if not cli.is_file():
        return set()
    output = run_command(
        [sys.executable, str(cli), "recap", "--since", start_date.isoformat(), "--until", end_date.isoformat()],
        cwd=vault,
        timeout=timeout,
        env=_beyin_env(),
    )
    if not output:
        return set()
    try:
        raw = json.loads(output)
    except ValueError:
        return set()
    if not isinstance(raw, dict):
        return set()
    items = raw.get("items")
    if not isinstance(items, list):
        return set()
    withheld = set()
    for item in items:
        if isinstance(item, dict) and item.get("summary_withheld") is True:
            source = item.get("source")
            if isinstance(source, str) and source.strip():
                withheld.add(Path(source).as_posix())
    return withheld


def _parse_iso_datetime(value, tz):
    """Parse an ISO-8601 timestamp with timezone info and convert to `tz`."""
    try:
        stamp = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        return stamp.astimezone(tz)
    except (ValueError, OverflowError):
        return None


def _parse_any_date(value):
    """Parse an ISO date or datetime string into a `date`, or return None."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def scan_receipts(vault_dir, window_start, window_end, tz, withheld_sources=None):
    """Return public receipts within [window_start, window_end] and privacy counters."""
    vault = Path(vault_dir).resolve()
    receipts_root = vault / "receipts"
    if not receipts_root.is_dir():
        return [], 0, 0
    withheld_sources = set(withheld_sources or ())
    receipts = []
    skipped = 0
    withheld_count = 0
    for path in sorted(receipts_root.rglob("*.md")):
        record, body = read_document(path)
        if record is None:
            continue
        stamp = _parse_iso_datetime(record.get("created_at", ""), tz)
        if stamp is None:
            continue
        if not (window_start <= stamp <= window_end):
            continue
        if is_private(record):
            skipped += 1
            continue
        rel = path.resolve().relative_to(vault).as_posix()
        summary_withheld = rel in withheld_sources
        if summary_withheld:
            withheld_count += 1
            summary_text = ""
            learned = ""
        else:
            raw_summary = body.strip() or str(record.get("summary") or "").strip()
            lines = raw_summary.splitlines()
            summary_text = lines[0].strip() if lines else ""
            learned = extract_learning(lines)
        receipts.append({
            "time": stamp.strftime("%H:%M"),
            "date": stamp.date().isoformat(),
            "created_at": stamp.isoformat(),
            "harness": str(record.get("harness") or ""),
            "event_id": str(record.get("event_id") or ""),
            "source": rel,
            "summary": summary_text,
            "summary_withheld": summary_withheld,
            "learned": learned,
        })
    receipts.sort(key=lambda item: (item["created_at"], item["event_id"]))
    return receipts, skipped, withheld_count


def scan_tasks(vault_dir):
    """Group public task metadata by status and count private tasks."""
    groups = {status: [] for status in STATUSES}
    tasks_root = Path(vault_dir) / "tasks"
    if not tasks_root.is_dir():
        return groups, 0
    skipped = 0
    for path in sorted(tasks_root.glob("*.md")):
        record = read_frontmatter(path)
        if record is None:
            continue
        if is_private(record):
            skipped += 1
            continue
        status = record.get("status")
        if status in groups:
            groups[status].append({
                "id": str(record.get("id") or path.stem),
                "title": str(record.get("title") or ""),
                "project": str(record.get("project") or ""),
                "owner": str(record.get("owner") or ""),
                "status": status,
                "created_at": str(record.get("created_at") or ""),
                "updated_at": str(record.get("updated_at") or ""),
            })
    return groups, skipped


def scan_threads(companion_dir):
    """Extract active thread titles, next steps, and optional last YYYY-MM-DD date."""
    if companion_dir is None:
        return []
    path = Path(companion_dir) / "Threads.md"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    active = False
    threads = []
    for line in lines:
        if line.startswith("## "):
            if active:
                break
            active = line.strip().lower() == "## active threads"
        elif active and line.startswith("### "):
            threads.append({"title": line[4:].strip(), "next_step": "", "_lines": [line]})
        elif active and threads:
            threads[-1]["_lines"].append(line)
            if not threads[-1]["next_step"]:
                for prefix in NEXT_STEP_PREFIXES:
                    if line.startswith(prefix):
                        threads[-1]["next_step"] = line[len(prefix):].strip()
                        break
    result = []
    for item in threads:
        dates = ISO_DATE_RE.findall("\n".join(item["_lines"]))
        valid_dates = [value for value in dates if _parse_any_date(value) is not None]
        result.append({
            "title": item["title"],
            "next_step": item["next_step"],
            "last_date": max(valid_dates) if valid_dates else "",
        })
    return result


def scan_stale_tasks(tasks, reference_date, stale_days=14):
    """Return active, blocked, or waiting tasks whose last update is >= stale_days old."""
    if stale_days <= 0:
        return []
    stale = []
    for status in ("active", "blocked", "waiting"):
        for task in tasks.get(status, []):
            stamp = _parse_any_date(task.get("updated_at") or task.get("created_at"))
            if stamp is None:
                continue
            age = (reference_date - stamp).days
            if age >= stale_days:
                stale.append({
                    "id": task["id"],
                    "title": task["title"],
                    "status": task["status"],
                    "project": task["project"],
                    "days_stale": age,
                    "last_date": stamp.isoformat(),
                })
    stale.sort(key=lambda item: (-item["days_stale"], item["id"]))
    return stale


def scan_stale_threads(threads, recent_receipts, reference_date, stale_days=14):
    """Return active threads with no recent date marker and no recent receipt mention."""
    if stale_days <= 0 or not threads:
        return []
    cutoff = reference_date - timedelta(days=stale_days - 1)
    recent_text = "\n".join(
        str(receipt.get("summary") or "").lower()
        for receipt in recent_receipts
        if not receipt.get("summary_withheld")
    )
    stale = []
    for thread in threads:
        last_date = _parse_any_date(thread.get("last_date"))
        if last_date is not None and last_date >= cutoff:
            continue
        title = thread.get("title", "").strip()
        if title and title.lower() in recent_text:
            continue
        stale.append({
            "title": title,
            "next_step": thread.get("next_step", ""),
            "last_date": last_date.isoformat() if last_date is not None else "",
            "days_stale": (reference_date - last_date).days if last_date is not None else None,
        })
    return stale


def read_kapi_repos(state_dir, vault=None):
    """Read linked project roots from Beyin's `<state>/kapi.json` if present."""
    if not state_dir:
        return [], False
    path = Path(state_dir) / "kapi.json"
    if not path.is_file():
        return [], False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], False
    if not isinstance(data, dict) or type(data.get("schema")) is not int:
        return [], False
    if vault is not None and isinstance(data.get("vault"), str) and data["vault"].strip():
        try:
            if Path(data["vault"]).resolve() != Path(vault).resolve():
                return [], True
        except OSError:
            return [], True
    links = data.get("links")
    if not isinstance(links, list):
        return [], True
    roots = []
    for link in links:
        if not isinstance(link, dict):
            continue
        root = link.get("root")
        if isinstance(root, str) and os.path.isabs(root):
            candidate = Path(root)
            if candidate.is_dir() and (candidate / ".git").exists():
                roots.append(candidate.resolve())
    return roots, True


def _repo_display_names(paths):
    """Assign deterministic display names, adding parent name on basename collisions."""
    counts = Counter(path.name for path in paths)
    pairs = []
    for path in paths:
        if counts[path.name] > 1 and path.parent.name:
            name = f"{path.parent.name}/{path.name}"
        else:
            name = path.name
        pairs.append((name, path))
    pairs.sort(key=lambda item: (item[0].lower(), str(item[1])))
    return pairs


def discover_git_repos(projects_dirs=(), explicit_repos=(), state_dir=None, vault=None):
    """Discover unique Git repositories from kapi.json, project directories, and explicit flags."""
    found = set()
    kapi_roots, kapi_present = read_kapi_repos(state_dir, vault)
    found.update(kapi_roots)

    for raw_dir in projects_dirs:
        base = Path(raw_dir).expanduser()
        if not base.is_dir():
            continue
        base_resolved = base.resolve()
        if (base_resolved / ".git").exists():
            found.add(base_resolved)
            continue
        try:
            children = sorted(base_resolved.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or child.name.startswith(".") or child.name in SKIP_SCAN_DIRS:
                continue
            if (child / ".git").exists():
                found.add(child.resolve())
                continue
            try:
                grandchildren = sorted(child.iterdir())
            except OSError:
                continue
            for grandchild in grandchildren:
                if not grandchild.is_dir() or grandchild.name.startswith(".") or grandchild.name in SKIP_SCAN_DIRS:
                    continue
                if (grandchild / ".git").exists():
                    found.add(grandchild.resolve())

    for raw_repo in explicit_repos:
        repo = Path(raw_repo).expanduser()
        if repo.is_dir() and (repo / ".git").exists():
            found.add(repo.resolve())

    return _repo_display_names(sorted(found)), kapi_present


def resolve_git_author(repo_path, explicit_author=None, all_authors=False):
    """Return the author filter for a repo, or None when filtering is disabled/unavailable."""
    if all_authors:
        return None
    if explicit_author:
        return explicit_author
    email = run_command(["git", "config", "user.email"], cwd=repo_path).strip()
    if email:
        return email
    name = run_command(["git", "config", "user.name"], cwd=repo_path).strip()
    return name or None


def scan_git(repo_entries, window_start, window_end, is_today, explicit_author=None, all_authors=False):
    """Collect commits within [window_start, window_end] and active-day dirty repos."""
    if not shutil.which("git"):
        return {}, [], False, []
    since = window_start.isoformat()
    until = window_end.isoformat()
    repos = {}
    dirty = []
    unfiltered_repos = []
    for display_name, path in repo_entries:
        author = resolve_git_author(path, explicit_author=explicit_author, all_authors=all_authors)
        cmd = ["git", "log", "--all"]
        if author:
            cmd.extend(["--fixed-strings", f"--author={author}"])
        elif not all_authors:
            unfiltered_repos.append(display_name)
        cmd.extend([f"--since={since}", f"--until={until}", "--format=%h%x1f%aI%x1f%s"])
        output = run_command(cmd, cwd=path)
        commits = []
        seen = set()
        for line in output.splitlines():
            parts = line.split("\x1f", 2)
            if len(parts) != 3 or parts[0] in seen:
                continue
            seen.add(parts[0])
            commits.append({"hash": parts[0], "date": parts[1], "subject": parts[2]})
        if commits:
            repos[display_name] = commits
        if is_today and run_command(["git", "status", "--porcelain", "--untracked-files=normal"], cwd=path).strip():
            dirty.append(display_name)
    return repos, dirty, True, unfiltered_repos


def scan_failed_units(no_systemd=False):
    """Check failed user systemd units only on Linux when systemctl is installed."""
    if no_systemd or not sys.platform.startswith("linux") or not shutil.which("systemctl"):
        return [], False
    output = run_command(["systemctl", "--user", "list-units", "--state=failed", "--no-legend", "--plain"])
    units = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            units.append(dict(zip(("unit", "load", "active", "sub"), parts[:4])))
    return units, True


def collect_daily(
    target_date,
    vault_dir,
    projects_dirs=(),
    explicit_repos=(),
    tz=None,
    cutoff_hour=0,
    explicit_author=None,
    all_authors=False,
    stale_days=14,
    no_systemd=False,
    no_beyin_cli=False,
    state_dir=None,
    _doctor_data=None,
    _withheld_sources=None,
    _repo_entries=None,
    _kapi_present=None,
    _skip_stale=False,
):
    """Collect one logical workday's operational snapshot."""
    tz = local_timezone(tz) if isinstance(tz, str) or tz is None else tz
    if isinstance(target_date, str):
        target_date = date.fromisoformat(target_date)
    vault = Path(vault_dir).resolve()
    now = datetime.now(tz)
    is_today = target_date == active_workday(now, cutoff_hour)
    window_start, window_end = day_window(target_date, tz, cutoff_hour)

    doctor = _doctor_data if _doctor_data is not None else read_beyin_doctor(vault, enabled=not no_beyin_cli)
    effective_state = state_dir or (doctor.get("state_dir") if doctor else None) or None
    companion_dir = find_companion_dir(vault, doctor)

    if _withheld_sources is None:
        recap_until = target_date + (timedelta(days=1) if cutoff_hour > 0 else timedelta(days=0))
        withheld_sources = read_beyin_recap_withheld(vault, target_date, recap_until, enabled=not no_beyin_cli)
    else:
        withheld_sources = _withheld_sources

    if _repo_entries is None:
        repo_entries, kapi_present = discover_git_repos(
            projects_dirs=projects_dirs,
            explicit_repos=explicit_repos,
            state_dir=effective_state,
            vault=vault,
        )
    else:
        repo_entries = _repo_entries
        kapi_present = bool(_kapi_present)

    receipts, receipt_skipped, withheld_count = scan_receipts(
        vault, window_start, window_end, tz, withheld_sources=withheld_sources
    )
    tasks, task_skipped = scan_tasks(vault)
    threads = scan_threads(companion_dir)
    repos, dirty, git_available, unfiltered_repos = scan_git(
        repo_entries,
        window_start,
        window_end,
        is_today,
        explicit_author=explicit_author,
        all_authors=all_authors,
    )

    if is_today:
        failed_units, systemd_checked = scan_failed_units(no_systemd=no_systemd)
    else:
        failed_units, systemd_checked = [], False

    if _skip_stale:
        stale_tasks, stale_threads = [], []
    else:
        stale_tasks = scan_stale_tasks(tasks, target_date, stale_days=stale_days)
        recent_start, _ = day_window(target_date - timedelta(days=max(stale_days - 1, 0)), tz, cutoff_hour)
        if stale_days > 1:
            recent_receipts, _, _ = scan_receipts(vault, recent_start, window_end, tz, withheld_sources=withheld_sources)
        else:
            recent_receipts = receipts
        stale_threads = scan_stale_threads(threads, recent_receipts, target_date, stale_days=stale_days)

    return {
        "date": target_date.isoformat(),
        "updated_at": now.isoformat(),
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "cutoff_hour": cutoff_hour,
        "is_today": is_today,
        "author_filter": "all" if all_authors else (explicit_author or "auto"),
        "unfiltered_repos": unfiltered_repos,
        "git_available": git_available,
        "repos_discovered_count": len(repo_entries),
        "kapi_present": kapi_present,
        "commits": repos,
        "dirty_repos": dirty,
        "receipts": receipts,
        "tasks": tasks,
        "threads": threads,
        "stale_tasks": stale_tasks,
        "stale_threads": stale_threads,
        "failed_units": failed_units,
        "systemd_checked": systemd_checked,
        "doctor": doctor,
        "private_skipped_count": receipt_skipped + task_skipped,
        "withheld_count": withheld_count,
        "companion_dir": companion_dir.relative_to(vault).as_posix() if companion_dir else "",
    }


def collect_weekly(
    end_date,
    vault_dir,
    projects_dirs=(),
    explicit_repos=(),
    tz=None,
    mode="iso-week",
    cutoff_hour=0,
    explicit_author=None,
    all_authors=False,
    stale_days=14,
    no_systemd=False,
    no_beyin_cli=False,
    state_dir=None,
):
    """Aggregate an ISO week (Mon..end_date) or rolling 7-day period ending on `end_date`."""
    tz = local_timezone(tz) if isinstance(tz, str) or tz is None else tz
    if isinstance(end_date, str):
        end_date = date.fromisoformat(end_date)
    vault = Path(vault_dir).resolve()

    if mode == "iso-week":
        start_date = end_date - timedelta(days=end_date.weekday())
    else:
        start_date = end_date - timedelta(days=6)

    doctor = read_beyin_doctor(vault, enabled=not no_beyin_cli)
    effective_state = state_dir or (doctor.get("state_dir") if doctor else None) or None
    repo_entries, kapi_present = discover_git_repos(
        projects_dirs=projects_dirs,
        explicit_repos=explicit_repos,
        state_dir=effective_state,
        vault=vault,
    )
    stale_start = end_date - timedelta(days=max(stale_days - 1, 0))
    recap_start = min(start_date, stale_start)
    recap_until = end_date + (timedelta(days=1) if cutoff_hour > 0 else timedelta(days=0))
    withheld_sources = read_beyin_recap_withheld(vault, recap_start, recap_until, enabled=not no_beyin_cli)

    dates = []
    cursor = start_date
    while cursor <= end_date:
        dates.append(cursor)
        cursor += timedelta(days=1)

    days = [
        collect_daily(
            day,
            vault,
            projects_dirs=projects_dirs,
            explicit_repos=explicit_repos,
            tz=tz,
            cutoff_hour=cutoff_hour,
            explicit_author=explicit_author,
            all_authors=all_authors,
            stale_days=stale_days,
            no_systemd=no_systemd,
            no_beyin_cli=no_beyin_cli,
            state_dir=effective_state,
            _doctor_data=doctor,
            _withheld_sources=withheld_sources,
            _repo_entries=repo_entries,
            _kapi_present=kapi_present,
            _skip_stale=True,
        )
        for day in dates
    ]

    counts = Counter()
    for day in days:
        counts.update({repo: len(commits) for repo, commits in day["commits"].items()})
    latest = days[-1]

    stale_tasks = scan_stale_tasks(latest["tasks"], end_date, stale_days=stale_days)
    recent_start, _ = day_window(stale_start, tz, cutoff_hour)
    _, recent_end = day_window(end_date, tz, cutoff_hour)
    recent_receipts, _, _ = scan_receipts(vault, recent_start, recent_end, tz, withheld_sources=withheld_sources)
    stale_threads = scan_stale_threads(latest["threads"], recent_receipts, end_date, stale_days=stale_days)

    learned_items = [
        receipt["learned"]
        for day in days
        for receipt in day["receipts"]
        if not receipt.get("summary_withheld") and is_meaningful_learning(receipt["learned"])
    ]

    return {
        "week": end_date.strftime("%G-W%V"),
        "mode": mode,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "cutoff_hour": cutoff_hour,
        "author_filter": "all" if all_authors else (explicit_author or "auto"),
        "git_available": latest["git_available"],
        "days": days,
        "total_commits": sum(counts.values()),
        "repos_touched": dict(sorted(counts.items())),
        "total_receipts": sum(len(day["receipts"]) for day in days),
        "learned_items": learned_items,
        "active_tasks": latest["tasks"]["active"],
        "blocked_tasks": latest["tasks"]["blocked"],
        "active_threads_count": len(latest["threads"]),
        "stale_tasks": stale_tasks,
        "stale_threads": stale_threads,
        "failed_units": latest["failed_units"],
        "systemd_checked": latest["systemd_checked"],
        "doctor": doctor,
        "private_skipped_count": sum(day["private_skipped_count"] for day in days),
        "withheld_count": sum(day["withheld_count"] for day in days),
    }


def _frontmatter(data):
    """Render deterministic JSON frontmatter."""
    return "---\n" + json.dumps(data, ensure_ascii=False, indent=2) + "\n---\n"


def _render_doctor_lines(doctor, text):
    """Format the optional Beyin doctor health summary lines."""
    if not isinstance(doctor, dict):
        return []
    lines = []
    if doctor.get("sync_status"):
        lines.append(f"- {text['sync_status']}: {doctor['sync_status']}")
    over_limit = doctor.get("over_limit_files") or []
    if over_limit:
        lines.append(f"- {text['over_limit']}: {', '.join(over_limit)}")
    parallel = doctor.get("parallel_sessions_active", 0)
    if parallel:
        lines.append(f"- {text['parallel_sessions']}: {parallel}")
    inbox = doctor.get("inbox") if isinstance(doctor.get("inbox"), dict) else {}
    if inbox.get("enabled") and inbox.get("count") is not None:
        lines.append(f"- {text['inbox_count']}: {inbox['count']}")
    for key, label_key in (
        ("pending_events", "pending_events"),
        ("quarantined_hook_events", "quarantined_events"),
        ("potential_missing_receipts", "missing_receipts"),
    ):
        value = doctor.get(key, 0)
        if value:
            lines.append(f"- {text[label_key]}: {value}")
    return lines


def _render_stale_section(stale_tasks, stale_threads, text):
    """Format deterministic stale tasks and threads candidates."""
    if not stale_tasks and not stale_threads:
        return []
    lines = ["", f"## {text['stale']}", ""]
    if stale_tasks:
        lines += [f"### {text['stale_tasks']}", ""]
        for task in stale_tasks:
            suffix = f"{task['days_stale']} {text['stale_days_suffix']}"
            lines.append(f"- [{task['status']}] {task['title']} ({task['id']}; {suffix})")
        lines.append("")
    if stale_threads:
        lines += [f"### {text['stale_threads']}", ""]
        for thread in stale_threads:
            if thread.get("days_stale") is not None:
                detail = f"{thread['last_date']}, {thread['days_stale']} {text['stale_days_suffix']}"
            else:
                detail = text["no_date"]
            next_step = f": {thread['next_step']}" if thread.get("next_step") else ""
            lines.append(f"- {thread['title']} ({detail}){next_step}")
        lines.append("")
    return lines


def render_daily(data, lang="tr"):
    """Render one daily snapshot as localized Markdown."""
    text = LABELS.get(lang, LABELS["tr"])
    commits = sum(map(len, data["commits"].values()))
    metrics = {
        "generated": True,
        "kind": "ops-snapshot",
        "date": data["date"],
        "updated_at": data["updated_at"],
        "cutoff_hour": data.get("cutoff_hour", 0),
        "commits_count": commits,
        "repos_touched": len(data["commits"]),
        "dirty_repos_count": len(data["dirty_repos"]),
        "receipts_count": len(data["receipts"]),
        "active_tasks_count": len(data["tasks"]["active"]),
        "blocked_tasks_count": len(data["tasks"]["blocked"]),
        "active_threads_count": len(data["threads"]),
        "stale_tasks_count": len(data.get("stale_tasks", [])),
        "stale_threads_count": len(data.get("stale_threads", [])),
        "private_skipped_count": data.get("private_skipped_count", 0),
        "withheld_count": data.get("withheld_count", 0),
    }
    if data.get("systemd_checked"):
        metrics["failed_units_count"] = len(data["failed_units"])

    lines = [_frontmatter(metrics), f"# {text['daily_title']}: {data['date']}", "", f"## {text['summary']}", ""]
    for key, label in text["metric_labels"].items():
        if key in metrics:
            lines.append(f"- {label}: {metrics[key]}")
    if data.get("cutoff_hour"):
        lines.append(f"- {text['cutoff_note']}: {data['cutoff_hour']:02d}:00")
    author_mode = data.get("author_filter", "auto")
    if author_mode == "all":
        lines.append(f"- {text['author_filter']}: {text['all_authors']}")
    elif data.get("unfiltered_repos"):
        lines.append(f"- {text['author_filter']}: {text['git_config_fallback']} ({', '.join(data['unfiltered_repos'])})")

    doctor_lines = _render_doctor_lines(data.get("doctor"), text)
    if doctor_lines:
        lines += ["", f"## {text['doctor']}", ""] + doctor_lines

    if data.get("systemd_checked"):
        lines += ["", f"## {text['systemd']}", ""]
        lines += [
            f"- {unit['unit']} ({unit['load']}, {unit['active']}, {unit['sub']})" for unit in data["failed_units"]
        ] or [text["none"]]

    lines += ["", f"## {text['git_commits']}", ""]
    if not data.get("git_available", True):
        lines.append(text["git_missing"])
    elif not data["commits"]:
        lines.append(text["none"])
    else:
        for repo, entries in sorted(data["commits"].items()):
            lines += [f"### {repo}", ""]
            lines += [f"- `{entry['hash']}` {entry['subject']}" for entry in entries]
            lines.append("")

    if data["is_today"] and data.get("git_available", True):
        lines += ["", f"## {text['dirty_repos']}", ""]
        lines += [f"- {repo}" for repo in data["dirty_repos"]] or [text["none"]]

    lines += ["", f"## {text['receipts']}", ""]
    receipt_lines = []
    for item in data["receipts"]:
        summary = text["withheld"] if item.get("summary_withheld") else item.get("summary", "")
        line = f"- {item['time']} | {item['harness']} | {item['event_id']} | {summary}"
        if not item.get("summary_withheld") and is_meaningful_learning(item.get("learned", "")):
            line += f" | {text['learned_tag']}: {item['learned']}"
        receipt_lines.append(line)
    lines += receipt_lines or [text["none"]]

    lines += ["", f"## {text['tasks']}", ""]
    tasks = data["tasks"]["active"] + data["tasks"]["blocked"]
    lines += [
        f"- [{task['status']}] {task['title']} ({task['id']}; {task['project']}; {task['owner']})" for task in tasks
    ] or [text["none"]]

    lines += ["", f"## {text['threads']}", ""]
    lines += [
        f"- {thread['title']}" + (f": {thread['next_step']}" if thread["next_step"] else "")
        for thread in data["threads"]
    ] or [text["none"]]

    lines += _render_stale_section(data.get("stale_tasks", []), data.get("stale_threads", []), text)
    return "\n".join(lines).rstrip() + "\n"


def render_weekly(data, lang="tr"):
    """Render a weekly rollup snapshot as localized Markdown."""
    text = LABELS.get(lang, LABELS["tr"])
    unique_learnings = list(dict.fromkeys(data["learned_items"]))
    meta = {
        "generated": True,
        "kind": "ops-weekly-snapshot",
        "week": data["week"],
        "mode": data.get("mode", "iso-week"),
        "start_date": data["start_date"],
        "end_date": data["end_date"],
        "total_commits": data["total_commits"],
        "repos_touched": len(data["repos_touched"]),
        "total_receipts": data["total_receipts"],
        "learned_count": len(unique_learnings),
        "stale_tasks_count": len(data.get("stale_tasks", [])),
        "stale_threads_count": len(data.get("stale_threads", [])),
        "private_skipped_count": data.get("private_skipped_count", 0),
        "withheld_count": data.get("withheld_count", 0),
    }
    lines = [
        _frontmatter(meta),
        f"# {text['weekly_title']}: {data['week']} ({data['start_date']} .. {data['end_date']})",
        "",
        f"- {text['mode_label']}: `{meta['mode']}`",
        "",
        text["table_header"],
        "| --- | ---: | ---: | ---: |",
    ]
    for day in data["days"]:
        lines.append(
            f"| {day['date']} | {sum(map(len, day['commits'].values()))} | {len(day['commits'])} | {len(day['receipts'])} |"
        )
    lines += ["", f"## {text['repo_breakdown']}", ""]
    if not data.get("git_available", True):
        lines.append(text["git_missing"])
    else:
        lines += [f"- {repo}: {count}" for repo, count in data["repos_touched"].items()] or [text["none"]]
    lines += ["", f"## {text['learnings']}", ""]
    lines += [f"- {item}" for item in unique_learnings] or [text["none"]]

    lines += ["", f"## {text['current_status']}", ""]
    lines.append(f"- {text['active_tasks']}: {len(data['active_tasks'])}")
    lines.append(f"- {text['blocked_tasks']}: {len(data['blocked_tasks'])}")
    lines.append(f"- {text['active_threads']}: {data['active_threads_count']}")
    if data.get("systemd_checked"):
        lines.append(f"- {text['failed_units']}: {len(data['failed_units'])}")

    doctor_lines = _render_doctor_lines(data.get("doctor"), text)
    if doctor_lines:
        lines += ["", f"## {text['doctor']}", ""] + doctor_lines

    lines += _render_stale_section(data.get("stale_tasks", []), data.get("stale_threads", []), text)
    return "\n".join(lines).rstrip() + "\n"


def run_check(vault, projects_dirs=(), explicit_repos=(), state_dir=None, no_beyin_cli=False, no_systemd=False):
    """Run a read-only environment and configuration check."""
    vault = Path(vault).resolve()
    vault_exists = vault.is_dir()
    beyin_cli = (vault / "beyin.py").is_file()
    doctor = read_beyin_doctor(vault, enabled=not no_beyin_cli) if vault_exists and beyin_cli else None
    effective_state = state_dir or (doctor.get("state_dir") if doctor else None) or None
    companion_dir = find_companion_dir(vault, doctor) if vault_exists else None
    repo_entries, kapi_present = discover_git_repos(
        projects_dirs=projects_dirs,
        explicit_repos=explicit_repos,
        state_dir=effective_state,
        vault=vault if vault_exists else None,
    )
    git_available = shutil.which("git") is not None
    systemd_available = (not no_systemd) and sys.platform.startswith("linux") and shutil.which("systemctl") is not None
    return {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "vault": str(vault),
        "vault_exists": vault_exists,
        "beyin_py": beyin_cli,
        "doctor_available": doctor is not None,
        "sync_status": doctor.get("sync_status", "") if doctor else "",
        "companion_dir": companion_dir.relative_to(vault).as_posix() if companion_dir else "",
        "state_dir": str(effective_state or ""),
        "kapi_present": kapi_present,
        "git_available": git_available,
        "repos_discovered_count": len(repo_entries),
        "repos_discovered": [name for name, _ in repo_entries],
        "systemd_available": systemd_available,
    }


def _add_common_args(sub):
    sub.add_argument("--vault", type=Path, help="Vault root (defaults to walking upward from cwd for beyin.py)")
    sub.add_argument(
        "--projects-dir",
        action="append",
        default=[],
        type=Path,
        help="Directory to scan for Git repos (repeatable; scans direct children and one level deeper)",
    )
    sub.add_argument("--repo", action="append", default=[], type=Path, help="Explicit Git repository path (repeatable)")
    sub.add_argument("--state-dir", type=Path, help="Optional Beyin V3 state dir containing kapi.json")
    sub.add_argument("--no-systemd", action="store_true", help="Skip Linux systemd failed-unit check")
    sub.add_argument("--no-beyin-cli", action="store_true", help="Skip calling beyin.py doctor/recap")
    sub.add_argument("--json", action="store_true", help="Emit JSON output to stdout")


def _parse_cutoff(value):
    hour = int(value)
    if not 0 <= hour <= 12:
        raise argparse.ArgumentTypeError("cutoff-hour must be between 0 and 12")
    return hour


def _parse_non_negative(value):
    days = int(value)
    if days < 0:
        raise argparse.ArgumentTypeError("stale-days must be 0 or greater")
    return days


def main(argv=None):
    """CLI entry point for kontrol, collect, and weekly subcommands."""
    _configure_stdio()
    parser = argparse.ArgumentParser(prog="gunluk-akis")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser("kontrol", help="Read-only environment and discovery check")
    _add_common_args(check_parser)
    check_parser.add_argument("--lang", choices=("tr", "en"), default="tr")

    for name, help_text in (
        ("collect", "Collect one logical workday snapshot"),
        ("weekly", "Collect an ISO-week or rolling 7-day rollup snapshot"),
    ):
        sub = subparsers.add_parser(name, help=help_text)
        _add_common_args(sub)
        sub.add_argument("--output-dir", type=Path, help="Snapshot output dir (defaults to <vault>/daily/ops)")
        sub.add_argument("--tz", help="IANA timezone name (defaults to local system timezone)")
        sub.add_argument("--cutoff-hour", type=_parse_cutoff, default=0, help="Logical workday boundary hour (0..12)")
        sub.add_argument("--author", help="Explicit Git author filter (defaults to git config user.email/name)")
        sub.add_argument("--all-authors", action="store_true", help="Include commits from all Git authors")
        sub.add_argument("--stale-days", type=_parse_non_negative, default=14, help="Days before tasks/threads are flagged stale")
        sub.add_argument("--lang", choices=("tr", "en"), default="tr", help="Snapshot language (tr or en)")
        sub.add_argument("--dry-run", action="store_true", help="Print Markdown without writing snapshot files")
        if name == "collect":
            sub.add_argument("--date", type=date.fromisoformat, help="Target workday (YYYY-MM-DD)")
            sub.add_argument("--catch-up-yesterday", action="store_true", help="Also collect the previous workday")
        else:
            sub.add_argument("--end-date", type=date.fromisoformat, help="End date of weekly rollup (YYYY-MM-DD)")
            sub.add_argument(
                "--mode",
                choices=("iso-week", "rolling"),
                default="iso-week",
                help="iso-week (Monday..end-date) or rolling (last 7 days)",
            )

    args = parser.parse_args(argv)
    vault = find_vault(args.vault)

    if args.command == "kontrol":
        report = run_check(
            vault,
            projects_dirs=args.projects_dir,
            explicit_repos=args.repo,
            state_dir=args.state_dir,
            no_beyin_cli=args.no_beyin_cli,
            no_systemd=args.no_systemd,
        )
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            text = LABELS[args.lang]
            print(f"{text['check_title']}")
            print(f"- Python: {report['python']} ({report['platform']})")
            print(f"- Vault: {report['vault']} [{text['check_ok'] if report['vault_exists'] else text['check_fail']}]")
            print(f"- beyin.py: {text['check_ok'] if report['beyin_py'] else text['check_warn']}")
            if report["doctor_available"]:
                print(f"- Doctor sync_status: {report['sync_status'] or 'unknown'}")
            print(f"- Companion: {report['companion_dir'] or text['none']}")
            print(f"- kapi.json: {text['check_ok'] if report['kapi_present'] else text['none']}")
            print(f"- Git: {text['check_ok'] if report['git_available'] else text['check_warn']}")
            print(f"- Repolar ({report['repos_discovered_count']}): {', '.join(report['repos_discovered']) or text['none']}")
            if report["platform"].startswith("linux"):
                print(f"- Systemd: {text['check_ok'] if report['systemd_available'] else text['none']}")
        return 0 if report["vault_exists"] else 1

    try:
        tz = local_timezone(args.tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        parser.error(f"Invalid timezone: {exc}")

    now = datetime.now(tz)
    today = active_workday(now, args.cutoff_hour)
    output_dir = args.output_dir or (vault / "daily" / "ops")
    results = []

    if args.command == "collect":
        target = args.date or today
        dates = [target - timedelta(days=1), target] if args.catch_up_yesterday else [target]
        for day in dates:
            data = collect_daily(
                day,
                vault,
                projects_dirs=args.projects_dir,
                explicit_repos=args.repo,
                tz=tz,
                cutoff_hour=args.cutoff_hour,
                explicit_author=args.author,
                all_authors=args.all_authors,
                stale_days=args.stale_days,
                no_systemd=args.no_systemd,
                no_beyin_cli=args.no_beyin_cli,
                state_dir=args.state_dir,
            )
            results.append((data, render_daily(data, lang=args.lang), output_dir / f"{day.isoformat()}.md"))
    else:
        data = collect_weekly(
            args.end_date or today,
            vault,
            projects_dirs=args.projects_dir,
            explicit_repos=args.repo,
            tz=tz,
            mode=args.mode,
            cutoff_hour=args.cutoff_hour,
            explicit_author=args.author,
            all_authors=args.all_authors,
            stale_days=args.stale_days,
            no_systemd=args.no_systemd,
            no_beyin_cli=args.no_beyin_cli,
            state_dir=args.state_dir,
        )
        results.append((data, render_weekly(data, lang=args.lang), output_dir / f"weekly-{data['week']}.md"))

    if not args.dry_run:
        for _, markdown, path in results:
            atomic_write(path, markdown)

    if args.json:
        payload = results[0][0] if len(results) == 1 else [item[0] for item in results]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif args.dry_run:
        print("\n".join(item[1] for item in results), end="")
    else:
        for _, _, path in results:
            print(str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
