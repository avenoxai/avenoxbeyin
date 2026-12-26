"""extras/ruya beyond the summary: its commands on a local code page, and research on Turkish text of either form.

macOS writes file names, and some editors text, with separate accents (NFD). A Windows pipe uses the ANSI code
page; cp1252 or cp1254 is forced here so that every platform sees it.
"""
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock

from v3_package_helpers import inherited_env

PACK = Path(__file__).resolve().parents[1] / "extras/ruya"
RESEARCH = PACK / "research"
sys.path.insert(0, str(PACK / "auto"))

import notes_auto  # noqa: E402  # it adds the other two folders of the pack to the path
import center  # noqa: E402
import delivery  # noqa: E402
import queue_store  # noqa: E402
import ranking  # noqa: E402
import repeat_review  # noqa: E402
import sampler  # noqa: E402
import task_audit  # noqa: E402


def nfd(text):
    return unicodedata.normalize("NFD", text)


class TurkishFormsTest(unittest.TestCase):
    def test_both_forms_of_a_text_give_the_same_result(self):
        for function, text in (
                (delivery._ruya3_words, "güncel çalışma özeti geçersiz kılındı değişti"),
                (notes_auto._terms, "güncel çalışma şeklinde önceki görev özeti"),
                (sampler._tr_lower, "İstanbul Şule Çağrı Öğle Ücret"),
                (sampler._normalize_paragraph, "Şule'nin özeti güçlü ölçüm içerir")):
            with self.subTest(function=function.__name__):
                self.assertNotEqual(nfd(text), text)
                self.assertEqual(function(nfd(text)), function(text))
        self.assertEqual(sampler._tr_lower(nfd("İstanbul Şule Çağrı Öğle")), "istanbul şule çağrı öğle")
        words = sampler._normalize_paragraph(nfd("Şule'nin özeti güçlü ölçüm içerir"))[1]
        self.assertLessEqual({"şule", "özeti", "güçlü", "ölçüm"}, set(words))
        self.assertEqual(notes_auto._terms(nfd("şekilde önceki şimdi")), set())  # stop words
        self.assertEqual(ranking._link_key("[[kasa-Şule Öğle#Başlık|etiket]]"),
                         ranking._link_key(nfd("notlar/kasa-Şule Öğle.md")))

    def test_an_overlapping_note_that_revokes_the_plan_is_recognised(self):
        line = "Eski sentetik plan geçersiz kılındı ve değişti."
        reasons = [center._overlap_reason({}, [("notes/ornek.md", ("## Plan", text, ""))], encoder=None)
                   for text in (line, nfd(line))]
        self.assertIn("geçersiz", reasons[0])
        self.assertIn("değişti", reasons[0])
        self.assertEqual(reasons[0], reasons[1])

    def test_a_proposal_conflicts_with_a_note_that_overrides_it(self):
        for name, terms, path, heading, line in (
                ("sentetik özeti", "sentetik proje özeti", "notes/kasa-Şule.md", "## Güncel Çalışma",
                 "Önceki sentetik özeti geçersiz kılındı ve değişti."),
                ("baska-etiket", "güncel raporları özeti", "notes/rapor.md", "## Güncel Raporlar",
                 "Bu raporları artık geçersiz sayıyoruz, değişti.")):
            with self.subTest(name=name):
                item = {"target": "sentetik proje özeti", "action": "güncel raporları kontrol et", "names": [name],
                        "terms": list(delivery._ruya3_words(terms))}
                self.assertTrue(delivery._ruya3_conflict(item, path, [(nfd(heading), nfd(line), "")], sibling=False))

    def test_open_items_of_a_task_audit(self):
        for text in ("açık iş: rapor taslağını güncelle", nfd("açık iş: rapor taslağını güncelle")):
            item, = task_audit.inventory({"n1": text})
            self.assertEqual((item["source"], item["line"]), ("n1", 1))
        self.assertEqual(task_audit.inventory({"n1": nfd("- [x] açık iş: tamamlandı")}), [])


class QueueHoldTest(unittest.TestCase):
    """publish() replaces a card whose snapshot is out of date; a hold the user set must survive that."""

    def test_replacing_a_card_keeps_a_hold_until_its_due_time(self):
        for state, wait, expected in (("stale", 7200, "hold"), ("hold", 3600, "hold"), ("ready", 3600, "ready")):
            with self.subTest(state=state), tempfile.TemporaryDirectory(prefix="ruya-hold-") as tmp:
                due = time.time() + wait
                old, new = self.replace_card(Path(tmp).resolve(), state, due)
                self.assertEqual(old, "superseded")
                self.assertEqual(new, (expected, due if expected == "hold" else None))

    def replace_card(self, base, state, due):
        vault, home = base / "vault", base / "trial"
        vault.mkdir()
        home.mkdir()
        refs = {}
        for key, text in (("t", "Target evidence line."), ("s", "Support evidence line.")):
            (vault / (key + ".md")).write_text(text + "\n", encoding="utf-8")
            refs[key] = {"path": key + ".md", "start": 1, "end": 1, "text": text,
                         "source_hash": hashlib.sha256((vault / (key + ".md")).read_bytes()).hexdigest()}
        proposal = {"kind": "finding", "target_id": "t", "source_ids": ["s"], "counter_ids": [],
                    "target": "Hold preservation check", "reason": "Testing stale hold transition",
                    "action": "Keep the user hold until due time", "important": True}

        def publish(run, outdated=None):
            guard = mock.Mock(side_effect=lambda item, snap: snap != outdated)
            guard.inspect.return_value = {"reason": "fresh"}
            # The second time without the check for repeated proposals: publish() itself has to replace the card.
            relation = (lambda *args: (None, None)) if outdated else repeat_review.relation
            with mock.patch.object(queue_store, "_ruya3_guard", return_value=guard), \
                    mock.patch.object(queue_store, "_ruya3_policy", return_value=[None, None, None]), \
                    mock.patch.object(repeat_review, "relation", relation):
                result = queue_store.publish(db, vault, home, run, [proposal], refs, defer_display=True)
            self.assertEqual(result["published"], 1)
            return result["ids"][0]

        with closing(sqlite3.connect(home / "trial.db")) as db:
            db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            queue_store.init(db)
            now = time.time()
            meta = dict(version="0.3.0", mode="live", start=now - 60, end=now + 86400,
                        bind=[str(vault), str(base / "state")], synthetic_fixture=True)
            db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
            first = publish("run1")
            db.execute("UPDATE cards SET state=?, shown=NULL, due=? WHERE id=?", (state, due, first))
            db.commit()
            snapshot, = db.execute("SELECT snapshot FROM cards WHERE id=?", (first,)).fetchone()
            (vault / "other.md").write_text("Unrelated update.\n", encoding="utf-8")  # gives run2 its own snapshot
            second = publish("run2", outdated=snapshot)
            old, = db.execute("SELECT state FROM cards WHERE id=?", (first,)).fetchone()
            return old, db.execute("SELECT state, due FROM cards WHERE id=?", (second,)).fetchone()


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
        tmp = tempfile.TemporaryDirectory(prefix="ruya-komut-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()

    def run_script(self, *args, payload=None, **env):
        """The UTF-8 output of a real process with pipes of another code page."""
        env = {"RUYA_CONFIG": str(self.home / "absent.json"), "PYTHONIOENCODING": "cp1252", **env}
        done = subprocess.run([sys.executable, "-B", *map(str, args)], cwd=self.home, capture_output=True, timeout=60,
                              input=payload and json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              env=inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                                APPDATA=str(self.home), PYTHONUTF8="0", **env))
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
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
