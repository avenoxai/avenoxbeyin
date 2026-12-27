"""Unit tests for extras/gunluk-akis/gunluk_akis.py (stdlib unittest only)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def tz_or_fixed(key: str, hours: int = 0):
    """Use IANA ZoneInfo when tzdata is available, else a fixed UTC offset (Windows CI)."""
    try:
        return ZoneInfo(key)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=hours))

MODULE_PATH = Path(__file__).resolve().parent / "gunluk_akis.py"
SPEC = importlib.util.spec_from_file_location("gunluk_akis", MODULE_PATH)
ga = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(ga)


def write_record(path: Path, metadata: dict, body: str = "") -> None:
    """Write a synthetic Markdown record with JSON frontmatter."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n" + json.dumps(metadata, ensure_ascii=False) + "\n---\n" + body,
        encoding="utf-8",
    )


def git_run(repo: Path, *args: str, env: dict | None = None) -> None:
    """Run a git command inside a temporary synthetic repository."""
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def init_repo(path: Path, name: str = "Alice", email: str = "alice@example.invalid") -> Path:
    """Create a synthetic Git repo with configured local identity."""
    path.mkdir(parents=True, exist_ok=True)
    git_run(path, "init")
    git_run(path, "config", "user.name", name)
    git_run(path, "config", "user.email", email)
    return path


def commit_file(
    repo: Path,
    filename: str,
    content: str,
    message: str,
    when_iso: str,
    author_name: str | None = None,
    author_email: str | None = None,
) -> None:
    """Commit a single synthetic file at a deterministic timestamp."""
    (repo / filename).write_text(content, encoding="utf-8")
    git_run(repo, "add", filename)
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = when_iso
    env["GIT_COMMITTER_DATE"] = when_iso
    if author_name:
        env["GIT_AUTHOR_NAME"] = author_name
        env["GIT_COMMITTER_NAME"] = author_name
    if author_email:
        env["GIT_AUTHOR_EMAIL"] = author_email
        env["GIT_COMMITTER_EMAIL"] = author_email
    git_run(repo, "commit", "-m", message, env=env)


class GunlukAkisTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gunluk-akis-test-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def test_private_receipt_body_is_never_read(self) -> None:
        vault = self.root / "vault"
        base = vault / "receipts"
        write_record(
            base / "pub.md",
            {"created_at": "2026-01-02T10:00:00+00:00", "visibility": "public", "harness": "codex", "event_id": "1"},
            "\n\nPublic summary\nÖğrenilen: Real insight",
        )
        write_record(base / "priv1.md", {"created_at": "2026-01-02T11:00:00+00:00", "visibility": "private"}, "SECRET1")
        write_record(base / "priv2.md", {"created_at": "2026-01-02T12:00:00+00:00", "remote_allowed": False}, "SECRET2")

        original_open = Path.open

        class GuardedStream(io.BytesIO):
            def read(self, *args, **kwargs):
                raise AssertionError("Private receipt body must never be read")

        def guarded_open(path_obj: Path, *args, **kwargs):
            if path_obj.name in ("priv1.md", "priv2.md"):
                with original_open(path_obj, "rb") as real_stream:
                    raw = real_stream.read()
                return GuardedStream(raw)
            return original_open(path_obj, *args, **kwargs)

        tz = tz_or_fixed("UTC", 0)
        start, end = ga.day_window(date(2026, 1, 2), tz, cutoff_hour=0)
        with patch.object(Path, "open", guarded_open):
            items, skipped, withheld = ga.scan_receipts(vault, start, end, tz)

        self.assertEqual(skipped, 2)
        self.assertEqual(withheld, 0)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["summary"], "Public summary")
        self.assertEqual(items[0]["learned"], "Real insight")
        self.assertNotIn("SECRET", json.dumps(items))

    def test_withheld_receipt_from_recap_is_masked(self) -> None:
        vault = self.root / "vault"
        rec_path = vault / "receipts" / "mixed.md"
        write_record(
            rec_path,
            {"created_at": "2026-01-02T10:00:00+00:00", "visibility": "public", "harness": "claude", "event_id": "2"},
            "\n\nSensitive derived summary\nLearned: Secret lesson",
        )
        tz = tz_or_fixed("UTC", 0)
        start, end = ga.day_window(date(2026, 1, 2), tz)
        items, skipped, withheld = ga.scan_receipts(
            vault, start, end, tz, withheld_sources={"receipts/mixed.md"}
        )
        self.assertEqual(skipped, 0)
        self.assertEqual(withheld, 1)
        self.assertTrue(items[0]["summary_withheld"])
        self.assertEqual(items[0]["summary"], "")
        self.assertEqual(items[0]["learned"], "")

        data = ga.collect_daily(
            date(2026, 1, 2),
            vault,
            tz=tz,
            no_systemd=True,
            no_beyin_cli=True,
            _withheld_sources={"receipts/mixed.md"},
        )
        rendered_tr = ga.render_daily(data, lang="tr")
        rendered_en = ga.render_daily(data, lang="en")
        self.assertNotIn("Sensitive derived summary", rendered_tr)
        self.assertNotIn("Secret lesson", rendered_tr)
        self.assertIn("özet gizlendi", rendered_tr)
        self.assertIn("summary withheld", rendered_en)

    def test_companion_dir_discovery(self) -> None:
        vault1 = self.root / "v1"
        (vault1 / "companion").mkdir(parents=True)
        (vault1 / "companion" / "Threads.md").write_text("## Active Threads\n", encoding="utf-8")
        self.assertEqual(ga.find_companion_dir(vault1), vault1 / "companion")

        vault2 = self.root / "v2"
        (vault2 / "🔮 850-Companion").mkdir(parents=True)
        (vault2 / "🔮 850-Companion" / "Threads.md").write_text("## Active Threads\n", encoding="utf-8")
        self.assertEqual(ga.find_companion_dir(vault2), vault2 / "🔮 850-Companion")

        vault3 = self.root / "v3"
        (vault3 / "MyMemory").mkdir(parents=True)
        (vault3 / "MyMemory" / "Threads.md").write_text("## Active Threads\n", encoding="utf-8")
        self.assertEqual(ga.find_companion_dir(vault3), vault3 / "MyMemory")

        vault4 = self.root / "v4"
        (vault4 / "Reported").mkdir(parents=True)
        self.assertEqual(ga.find_companion_dir(vault4, {"companion_dir": "Reported"}), vault4 / "Reported")

        vault5 = self.root / "v5"
        vault5.mkdir(parents=True)
        self.assertIsNone(ga.find_companion_dir(vault5))

    def test_kapi_and_projects_dir_repo_discovery_deduplicated(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git not installed")
        vault = self.root / "vault"
        vault.mkdir()
        state = self.root / "state"
        state.mkdir()

        repo_a = init_repo(self.root / "projects" / "alpha")
        repo_nested = init_repo(self.root / "projects" / "org" / "beta")
        repo_kapi = init_repo(self.root / "linked" / "gamma")
        repo_explicit = init_repo(self.root / "other" / "delta")
        repo_dup = init_repo(self.root / "other" / "alpha")

        (state / "kapi.json").write_text(
            json.dumps({
                "schema": 1,
                "vault": str(vault),
                "links": [
                    {"root": str(repo_kapi), "project": "gamma", "fs_id": "1:1", "id": "abc"},
                    {"root": str(repo_a), "project": "alpha", "fs_id": "1:2", "id": "def"},
                ],
            }),
            encoding="utf-8",
        )

        entries, kapi_present = ga.discover_git_repos(
            projects_dirs=[self.root / "projects"],
            explicit_repos=[repo_explicit, repo_dup],
            state_dir=state,
            vault=vault,
        )
        self.assertTrue(kapi_present)
        resolved = {path for _, path in entries}
        self.assertEqual(
            resolved,
            {repo_a.resolve(), repo_nested.resolve(), repo_kapi.resolve(), repo_explicit.resolve(), repo_dup.resolve()},
        )
        names = [name for name, _ in entries]
        self.assertIn("projects/alpha", names)
        self.assertIn("other/alpha", names)
        self.assertIn("beta", names)
        self.assertIn("gamma", names)
        self.assertIn("delta", names)

        # Different vault in kapi.json must be ignored.
        wrong_vault = self.root / "wrong-vault"
        wrong_vault.mkdir()
        entries_wrong, _ = ga.discover_git_repos(state_dir=state, vault=wrong_vault)
        self.assertEqual(entries_wrong, [])

    def test_git_author_filter_and_dirty_today_only(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git not installed")
        tz = tz_or_fixed("UTC", 0)
        today = datetime.now(tz).date()
        stamp = f"{today.isoformat()}T12:00:00+00:00"
        repo = init_repo(self.root / "projects" / "app", name="Alice", email="alice@example.invalid")
        commit_file(repo, "a.txt", "1", "Alice commit", stamp)
        commit_file(
            repo,
            "b.txt",
            "2",
            "Bob commit",
            stamp,
            author_name="Bob",
            author_email="bob@example.invalid",
        )
        (repo / "dirty.txt").write_text("wip", encoding="utf-8")

        vault = self.root / "vault"
        vault.mkdir()
        mine = ga.collect_daily(
            today, vault, projects_dirs=[repo.parent], tz=tz, no_systemd=True, no_beyin_cli=True
        )
        self.assertEqual([c["subject"] for c in mine["commits"]["app"]], ["Alice commit"])
        self.assertEqual(mine["dirty_repos"], ["app"])

        everyone = ga.collect_daily(
            today, vault, projects_dirs=[repo.parent], tz=tz, all_authors=True, no_systemd=True, no_beyin_cli=True
        )
        self.assertEqual(
            {c["subject"] for c in everyone["commits"]["app"]},
            {"Alice commit", "Bob commit"},
        )

        yesterday = ga.collect_daily(
            today - timedelta(days=1), vault, projects_dirs=[repo.parent], tz=tz, no_systemd=True, no_beyin_cli=True
        )
        self.assertEqual(yesterday["dirty_repos"], [])

    def test_cutoff_hour_groups_late_night_work(self) -> None:
        if not shutil.which("git"):
            self.skipTest("git not installed")
        tz = tz_or_fixed("Europe/Istanbul", 3)
        vault = self.root / "vault"
        write_record(
            vault / "receipts" / "late.md",
            {"created_at": "2026-01-03T02:30:00+03:00", "harness": "codex", "event_id": "late"},
            "\n\nLate night fix\nÖğrenilen: Cutoff works",
        )
        repo = init_repo(self.root / "projects" / "night", name="Alice", email="alice@example.invalid")
        commit_file(repo, "n.txt", "night", "Late night commit", "2026-01-03T02:45:00+03:00")

        # Without cutoff, 02:30 belongs to Jan 3.
        jan2_plain = ga.collect_daily(
            date(2026, 1, 2), vault, projects_dirs=[repo.parent], tz=tz, cutoff_hour=0, no_systemd=True, no_beyin_cli=True
        )
        self.assertEqual(jan2_plain["receipts"], [])
        self.assertEqual(jan2_plain["commits"], {})

        # With cutoff=4, 02:30 and 02:45 belong to Jan 2 workday.
        jan2_cut = ga.collect_daily(
            date(2026, 1, 2), vault, projects_dirs=[repo.parent], tz=tz, cutoff_hour=4, no_systemd=True, no_beyin_cli=True
        )
        self.assertEqual([r["summary"] for r in jan2_cut["receipts"]], ["Late night fix"])
        self.assertEqual([c["subject"] for c in jan2_cut["commits"]["night"]], ["Late night commit"])

        self.assertEqual(ga.active_workday(datetime(2026, 1, 3, 2, 30, tzinfo=tz), cutoff_hour=4), date(2026, 1, 2))
        self.assertEqual(ga.active_workday(datetime(2026, 1, 3, 4, 0, tzinfo=tz), cutoff_hour=4), date(2026, 1, 3))

    def test_weekly_iso_week_vs_rolling(self) -> None:
        vault = self.root / "vault"
        # 2026-01-07 is Wednesday (ISO week Mon 2026-01-05 .. Wed 2026-01-07).
        end = date(2026, 1, 7)
        write_record(
            vault / "receipts" / "sun.md",
            {"created_at": "2026-01-04T12:00:00+00:00", "event_id": "sun"},
            "\n\nLast week\nLearned: Old lesson",
        )
        write_record(
            vault / "receipts" / "mon.md",
            {"created_at": "2026-01-05T12:00:00+00:00", "event_id": "mon"},
            "\n\nThis week\nÖğrenilen: Turkish lesson",
        )
        write_record(
            vault / "receipts" / "tue.md",
            {"created_at": "2026-01-06T12:00:00+00:00", "event_id": "tue"},
            "\n\nAscii learning\nOgrenilen: Ascii lesson",
        )
        write_record(
            vault / "receipts" / "none.md",
            {"created_at": "2026-01-06T13:00:00+00:00", "event_id": "none"},
            "\n\nRoutine\nÖğrenilen: yok (rutin)",
        )

        iso = ga.collect_weekly(end, vault, tz="UTC", mode="iso-week", no_systemd=True, no_beyin_cli=True)
        self.assertEqual(iso["start_date"], "2026-01-05")
        self.assertEqual(len(iso["days"]), 3)
        self.assertEqual(iso["total_receipts"], 3)
        self.assertEqual(iso["learned_items"], ["Turkish lesson", "Ascii lesson"])

        rolling = ga.collect_weekly(end, vault, tz="UTC", mode="rolling", no_systemd=True, no_beyin_cli=True)
        self.assertEqual(rolling["start_date"], "2026-01-01")
        self.assertEqual(len(rolling["days"]), 7)
        self.assertEqual(rolling["total_receipts"], 4)
        self.assertIn("Old lesson", rolling["learned_items"])

    def test_stale_tasks_and_threads(self) -> None:
        vault = self.root / "vault"
        write_record(
            vault / "tasks" / "old.md",
            {"id": "t-old", "title": "Old task", "status": "active", "updated_at": "2026-01-01T10:00:00+00:00"},
        )
        write_record(
            vault / "tasks" / "fresh.md",
            {"id": "t-fresh", "title": "Fresh task", "status": "active", "updated_at": "2026-01-25T10:00:00+00:00"},
        )
        write_record(
            vault / "tasks" / "done.md",
            {"id": "t-done", "title": "Done task", "status": "done", "updated_at": "2025-12-01T10:00:00+00:00"},
        )
        write_record(
            vault / "tasks" / "priv.md",
            {"id": "t-priv", "title": "Secret", "status": "active", "visibility": "private", "updated_at": "2025-01-01"},
        )
        comp = vault / "companion"
        comp.mkdir(parents=True)
        (comp / "Threads.md").write_text(
            "## Active Threads\n"
            "### Stale Topic\n- Last update: 2026-01-01\n- **Next step:** Check\n"
            "### Recent Date Topic\n- Updated 2026-01-22\n"
            "### Mentioned Topic\n- Older note 2026-01-01\n"
            "## Closed Threads\n### Archived\n",
            encoding="utf-8",
        )
        write_record(
            vault / "receipts" / "mention.md",
            {"created_at": "2026-01-24T12:00:00+00:00", "event_id": "m1"},
            "\n\nWorked on Mentioned Topic today",
        )

        data = ga.collect_daily(
            date(2026, 1, 28), vault, tz="UTC", stale_days=14, no_systemd=True, no_beyin_cli=True
        )
        self.assertEqual([t["id"] for t in data["stale_tasks"]], ["t-old"])
        self.assertEqual(data["stale_tasks"][0]["days_stale"], 27)
        self.assertEqual([t["title"] for t in data["stale_threads"]], ["Stale Topic"])
        rendered = ga.render_daily(data, lang="tr")
        self.assertIn("Bayatlama Adayları", rendered)
        self.assertIn("Old task", rendered)
        self.assertIn("Stale Topic", rendered)

    def test_learning_placeholders_and_languages(self) -> None:
        for value in ("", " YOK ", "yok (rutin)", "yok(test)", "None", "none reported", "N/A", "-"):
            self.assertFalse(ga.is_meaningful_learning(value), repr(value))
        for value in ("Real lesson", "yokluk is a word", "Nonequilibrium dynamics"):
            self.assertTrue(ga.is_meaningful_learning(value), repr(value))

    def test_systemd_omitted_outside_linux_and_windows_tz_fallback(self) -> None:
        with patch.object(sys, "platform", "win32"):
            units, checked = ga.scan_failed_units(no_systemd=False)
            self.assertEqual((units, checked), ([], False))

        with patch.object(ga.os, "name", "nt"):
            tz = ga.local_timezone(None)
            self.assertIsNotNone(tz)

        vault = self.root / "vault"
        vault.mkdir()
        data = ga.collect_daily(date(2026, 1, 5), vault, tz="UTC", no_systemd=True, no_beyin_cli=True)
        self.assertFalse(data["systemd_checked"])
        self.assertNotIn("Systemd", ga.render_daily(data, lang="tr"))
        self.assertNotIn("Systemd", ga.render_daily(data, lang="en"))

    def test_doctor_and_recap_integration_mocked(self) -> None:
        vault = self.root / "vault"
        vault.mkdir()
        (vault / "beyin.py").write_text("# stub\n", encoding="utf-8")
        write_record(
            vault / "receipts" / "r1.md",
            {"created_at": "2026-01-05T10:00:00+00:00", "event_id": "r1"},
            "\n\nHidden summary\nLearned: Hidden",
        )
        fake_doctor = json.dumps({
            "sync_status": "succeeded",
            "companion_sources": {"directory": "companion"},
            "companion_hygiene": {"over_limit": ["Threads.md"]},
            "parallel_sessions": {"active": 2},
            "inbox": {"enabled": True, "count": 3},
            "pending_events": 1,
            "quarantined_hook_events": 0,
            "potential_missing_receipts": 0,
            "state_location": {"effective_state": str(self.root / "state")},
        })
        fake_recap = json.dumps({
            "items": [{"source": "receipts/r1.md", "summary_withheld": True}]
        })

        def fake_run(args, cwd=None, timeout=5, env=None):
            if "doctor" in args:
                return fake_doctor
            if "recap" in args:
                return fake_recap
            return ""

        with patch.object(ga, "run_command", side_effect=fake_run):
            data = ga.collect_daily(date(2026, 1, 5), vault, tz="UTC", no_systemd=True)
        self.assertEqual(data["doctor"]["sync_status"], "succeeded")
        self.assertEqual(data["doctor"]["over_limit_files"], ["Threads.md"])
        self.assertEqual(data["withheld_count"], 1)
        rendered = ga.render_daily(data, lang="en")
        self.assertIn("Beyin Health", rendered)
        self.assertIn("Threads.md", rendered)
        self.assertNotIn("Hidden summary", rendered)

    def test_kontrol_dry_run_and_atomic_write(self) -> None:
        vault = self.root / "vault"
        (vault / "companion").mkdir(parents=True)
        (vault / "companion" / "Threads.md").write_text("## Active Threads\n", encoding="utf-8")

        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            code = ga.main(["kontrol", "--vault", str(vault), "--no-beyin-cli", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out.getvalue())
        self.assertTrue(report["vault_exists"])
        self.assertEqual(report["companion_dir"], "companion")
        self.assertFalse((vault / "daily").exists())

        out_dry = io.StringIO()
        with patch.object(sys, "stdout", out_dry):
            code = ga.main([
                "collect", "--vault", str(vault), "--date", "2026-01-05", "--tz", "UTC",
                "--no-beyin-cli", "--no-systemd", "--dry-run", "--lang", "en",
            ])
        self.assertEqual(code, 0)
        self.assertIn("Operations snapshot: 2026-01-05", out_dry.getvalue())
        self.assertFalse((vault / "daily").exists())

        target = self.root / "atomic" / "snap.md"
        ga.atomic_write(target, "first")
        ga.atomic_write(target, "second")
        self.assertEqual(target.read_text(encoding="utf-8"), "second")
        self.assertEqual(list(target.parent.iterdir()), [target])


if __name__ == "__main__":
    unittest.main()
