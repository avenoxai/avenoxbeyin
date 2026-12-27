"""Rüya commands on Windows pipes and trial runs across a UTC offset change."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from v3_package_helpers import inherited_env

PACK = Path(__file__).resolve().parents[1] / "extras/ruya"
RESEARCH = PACK / "research"


def trial_db(home, start):
    """A first-week trial without runs."""
    with closing(sqlite3.connect(home / "trial.db")) as db, db:
        db.executescript("""
            CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE runs(id TEXT PRIMARY KEY, day TEXT UNIQUE, started REAL, ended REAL, status TEXT,
                              summary TEXT);
            CREATE TABLE events(at REAL, run TEXT, event TEXT, data TEXT);
            CREATE TABLE cards(id TEXT, state TEXT, body TEXT, run TEXT, created REAL);
            CREATE TABLE delivery_log(at REAL, kind TEXT, data TEXT);
        """)
        meta = dict(version="0.3.0", start=start, end=start + 7 * 86400, interval_hours=48, mode="live")
        db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])


def add_run(home, letter, day, at, status="ok", tokens=10):
    with closing(sqlite3.connect(home / "trial.db")) as db, db:
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", (letter * 16, day, at, at + 5, status, "{}"))
        db.execute("INSERT INTO events VALUES(?,?,?,?)",
                   (at + 1, letter * 16, "model", json.dumps({"input_tokens": tokens})))


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ruya-komut-"))).resolve()

    def run_script(self, *args, payload=None, **env):
        """The UTF-8 output of a real process with pipes of another code page."""
        env = {"RUYA_CONFIG": str(self.home / "absent.json"), "PYTHONIOENCODING": "cp1252", **env}
        done = subprocess.run([sys.executable, "-B", *map(str, args)], cwd=self.home, capture_output=True, timeout=60,
                              input=payload and json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              env=inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                                APPDATA=str(self.home), PYTHONUTF8="0", **env))
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        if payload is not None:
            self.assertEqual(done.stderr, b"")  # a chat event must also be silent outside its vault
        return done.stdout.decode("utf-8")

    def evaluate(self, home):
        return json.loads(self.run_script(RESEARCH / "evaluate.py", "--home", home))

    def test_the_first_week_report_keeps_runs_and_costs_of_another_utc_offset(self):
        # The first two runs were recorded at UTC+02; the reader defaults to UTC+03.
        start = datetime.fromisoformat("2024-03-28T23:30:00+02:00").timestamp()
        trial_db(self.home, start)
        add_run(self.home, "a", "2024-03-28", start + 60)
        add_run(self.home, "b", "2024-03-30T23:30:00+02:00", start + 48 * 3600)
        add_run(self.home, "c", "2024-04-02T00:30:00+03:00", start + 96 * 3600)
        with closing(sqlite3.connect(self.home / "trial.db")) as db, db:
            db.execute("INSERT INTO cards VALUES(?,?,?,?,?)",
                       ("f" * 16, "small", '{"kind": "finding"}', "a" * 16, start + 62))
        data = self.evaluate(self.home)
        self.assertEqual(data["slots"], {"ok": 3, "missing": 1})
        self.assertEqual([row["run"] for row in data["runs"]], ["a" * 16, "b" * 16, "c" * 16])
        self.assertEqual([row["day"] for row in data["runs"]], [slot["key"] for slot in data["calendar"][:3]])
        self.assertEqual(data["cost"]["provider_tokens"]["astra"]["input_tokens"], 30)
        self.assertEqual(data["delivery"]["current_states"], {"small": 1})
        self.assertEqual(data["delivery"]["kinds"], {"finding": 1})
        # Historical schedules may have more than one entry in today's interval.
        add_run(self.home, "d", "2024-03-29", start + 3600, status="error", tokens=7)
        data = self.evaluate(self.home)
        self.assertEqual(data["slots"], {"ok": 3, "missing": 1})
        self.assertEqual([row["run"] for row in data["runs"]], [letter * 16 for letter in "adbc"])
        self.assertEqual(data["cost"]["provider_tokens"]["astra"]["input_tokens"], 37)

    def test_a_tilde_names_the_home_folder(self):
        trial = self.home / "trial-Şule"
        trial.mkdir()
        trial_db(trial, time.time() - 3600)
        self.assertEqual(self.evaluate("~/trial-Şule")["assessment"], "partial")

        vault, home = self.home / "kasa-Şule", self.home / "kuyruk-Şule"
        vault.mkdir()
        home.mkdir()
        with closing(sqlite3.connect(home / "trial.db")) as db, db:
            db.executescript("""
                CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE delivery_log (at REAL, kind TEXT, data TEXT);
                CREATE TABLE delivery_snapshots (id TEXT PRIMARY KEY, stamp TEXT NOT NULL);
                CREATE TABLE cards (id TEXT PRIMARY KEY, topic TEXT, created REAL, state TEXT, body TEXT,
                                    snapshot TEXT, shown REAL, due REAL, run TEXT);
            """)
            bind = [str(vault), str(home / "private")]
            db.executemany("INSERT INTO meta VALUES(?,?)", [("version", '"0.3.0"'), ("bind", json.dumps(bind))])
        shown = json.loads(self.run_script(RESEARCH / "queue_store.py", "--vault", "~/kasa-Şule",
                                           "--home", "~/kuyruk-Şule", "show"))
        self.assertEqual(shown["count"], 0)
        self.assertIn("kuyruk-Şule", shown["page"])

    def test_commands_print_turkish_text_on_a_local_code_page(self):
        example = self.home / "monthly.json"
        shutil.copyfile(PACK / "monthly-example.json", example)
        monthly = self.run_script(PACK / "ruya.py", "monthly", "--enable", "--input", example, "--as-of", "2026-12-25")
        self.assertIn("Stratejik Rüya", monthly)
        self.assertIn("ölçüm", monthly)

        vault = self.home / "kasa-Şule"
        skill = vault / ".agents/skills/ruya"
        skill.mkdir(parents=True)
        state = self.home / "state"
        state.mkdir()
        (vault / ".beyin-runtime.json").write_text(json.dumps({"state": str(state)}), encoding="utf-8")
        for name in ("kur.py", "settings.example.json"):
            shutil.copyfile(PACK / name, skill / name)
        prepared = self.run_script(skill / "kur.py", "prepare", RUYA_CONFIG="")
        self.assertIn("Tüm izinler kapalı", prepared)
        self.assertIn("settings.json", prepared)

    def test_results_with_turkish_text_survive_a_local_code_page(self):
        note = "C:/kasa-Şule/çağrı-rapor.md"
        folders = {key: str(self.home / key) for key in ("vault", "state", "private", "trial", "project")}
        settings = self.home / "settings.json"
        settings.write_text(json.dumps(dict(
            folders, version="0.6.0", skill=str(PACK), auto_dir=str(PACK / "auto"), research_dir=str(RESEARCH),
            utc_offset_minutes=180, first_weekly="2020-01-05", first_monthly="2020-02-01")), encoding="utf-8")
        for folder, module, function, args in ((PACK / "auto", "runner", "execute", ["status", "weekly"]),
                                               (RESEARCH, "evaluate", "evaluate", ["--home", str(self.home)])):
            with self.subTest(module=module):
                code = (f"import sys; sys.path.insert(0, {str(folder)!r}); import {module}\n"
                        f"{module}.{function} = lambda *args, **options: {{'status': 'ok', 'report': {note!r}}}\n"
                        f"sys.argv = ['{module}.py', *{args!r}]\n"
                        f"sys.exit({module}.main())\n")
                result = self.run_script("-c", code, RUYA_CONFIG=str(settings))
                self.assertEqual(json.loads(result), {"status": "ok", "report": note})

    def test_the_chat_hook_recognises_a_vault_path_with_turkish_letters(self):
        vault = self.home / "Işık Günlüğü İş"
        folder = vault / ".agents/skills/ruya/research"
        folder.mkdir(parents=True)
        for name in ("chat.py", "ruya_settings.py"):
            shutil.copyfile(RESEARCH / name, folder / name)
        # The offer itself has its own tests; here only the event has to reach it.
        (folder / "delivery.py").write_text('def take(vault, *args, **options):\n    return "deneme önerisi"\n',
                                            encoding="utf-8")
        paths = {key: str(self.home / key) for key in ("state", "private", "trial", "project", "skill", "auto_dir")}
        version = re.search(r'^VERSION = "(.+)"', (folder / "ruya_settings.py").read_text(encoding="utf-8"), re.M)[1]
        settings = self.home / "settings.json"
        settings.write_text(json.dumps(dict(paths, version=version, research_dir=str(folder), vault=str(vault),
                                            chat=True, research=True)), encoding="utf-8")

        def hook(cwd):
            return self.run_script(folder / "chat.py", "claude", RUYA_CONFIG=str(settings), PYTHONIOENCODING="cp1254",
                                   payload={"hook_event_name": "SessionStart", "cwd": str(cwd)},
                                   BEYIN_V3_SKIP="0", BEYIN_V3_INTERNAL="").strip()
        self.assertIn("deneme önerisi", json.loads(hook(vault))["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(hook(self.home), "")  # another folder still gets nothing


if __name__ == "__main__":
    unittest.main()
