"""Consolidated Rüya contracts: Windows scheduler, Windows code-page CLI, and Turkish NFD/queue hold."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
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

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/ruya"
RESEARCH = Path(os.environ.get("RUYA_RESEARCH_ROOT", str(PACK / "research")))
ENGINE_ROOT = Path(os.environ.get("BEYIN_ENGINE_ROOT", ROOT / "template/.claude/scripts"))

HARNESS = r"""
param($Exe, $Existing, [switch]$Apply, [switch]$Disable, [switch]$Enable)
$ErrorActionPreference = 'Stop'
Import-Module Microsoft.PowerShell.Management, Microsoft.PowerShell.Utility
$PSModuleAutoLoadingPreference = 'None'
Set-Variable -Name HOME -Value $PSScriptRoot -Scope Global -Force
function Get-ScheduledTask($TaskName) {
    if (!$Existing -or $TaskName -notin 'Beyin-Ruya-Weekly', 'Beyin-Ruya-Monthly') { return }
    if ($TaskName -eq 'Beyin-Ruya-Monthly' -and $Existing -ne 'elsewhere') { return }
    $argsText = '-E -s -B -X utf8 "' + $HOME + '\auto\runner.py" run ' + $TaskName.Substring(11).ToLower()
    if ($Existing -eq 'elsewhere' -and $TaskName -eq 'Beyin-Ruya-Weekly') { $argsText = $argsText.Replace($HOME, 'C:\elsewhere') }
    if ($Existing -eq 'foreign') { $argsText += ' extra' }
    if ($Existing -eq 'changedcase') { $argsText = $argsText.Replace('-B', '-b') }
    if ($Existing -eq 'respelled') { $argsText = $argsText.Replace($HOME, $HOME.ToUpperInvariant()) }
    $action = @{Arguments=$argsText; Execute=$Exe; WorkingDirectory=$HOME}
    [pscustomobject]@{TaskName=$TaskName; State='Disabled'; Actions=@($action)}
}
function New-ScheduledTaskSettingsSet {}
function New-ScheduledTaskPrincipal {}
function New-ScheduledTaskTrigger {}
function New-ScheduledTaskAction {}
function Register-ScheduledTask($TaskName) { "register $TaskName" }
function Disable-ScheduledTask($InputObject) { "disable $($InputObject.TaskName)" }
function Enable-ScheduledTask($InputObject) { "enable $($InputObject.TaskName)" }
$opts = @{Python=$Exe; Apply=$Apply; Disable=$Disable}
if ($Enable) { $opts.Enable = $true }
if ($Disable) { $opts.Python = "$HOME\missing.exe" }
if ($env:RUYA_TEST_PY) {
    # Stands in for the py launcher, so the installer has to read the path from its output.
    function py { & $env:RUYA_TEST_PY $args[1..($args.Count - 1)] }
    $opts.Remove('Python')
}
& "$HOME\schedule.ps1" @opts
"""


class ScheduleReadme(unittest.TestCase):
    def test_the_way_past_a_disabled_policy_follows_the_command_and_asks_nothing(self):
        readme = (PACK / "README.md").read_text(encoding="utf-8")
        allow = re.search(r"`(Set-ExecutionPolicy -Scope Process [^`]+)`", readme)
        self.assertGreater(allow.start(), readme.index(".\\schedule.ps1 -Apply\n~~~"))
        self.assertIn("`Unblock-File .\\schedule.ps1`", readme)  # RemoteSigned refuses a script from a downloaded ZIP
        self.assertIn(" -Force", allow[1])  # without it PowerShell asks a question first


@unittest.skipUnless(sys.platform == "win32", "Windows Task Scheduler")
class Schedule(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sample skill ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        shutil.copy(PACK / "schedule.ps1", self.root)
        (self.root / "harness.ps1").write_text(HARNESS, encoding="ascii")
        (self.root / "kur.py").write_text("import sys\nassert sys.argv[1:] == ['check']\n")
        self.settings = self.root / ".ruya/settings.json"
        self.settings.parent.mkdir()
        self.cfg = dict(version="0.6.0", skill=str(self.root), trial=str(self.root / "trial"),
                        astra=True, weekly=True, monthly=False, research=False, continuous=False)
        self.save()

    def save(self):
        self.settings.write_text(json.dumps(self.cfg), encoding="utf8")

    def schedule(self, *flags, fail=False, python=sys.executable, launcher=""):
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(self.root / "harness.ps1"), python, *flags],
            env=inherited_env(RUYA_CONFIG="", RUYA_TEST_PY=launcher), cwd=self.root, capture_output=True, timeout=30)
        output = (result.stdout + result.stderr).decode("utf8", "replace")
        self.assertEqual(result.returncode == 0, not fail, output)
        return output

    def test_one_week_research_does_not_block_periods(self):
        self.cfg.update(research=True, monthly=True)
        self.save()
        preview = self.schedule()
        self.assertNotIn("register", preview)
        self.assertNotIn("Research", preview)
        output = self.schedule("-Apply")
        self.assertIn("register Beyin-Ruya-Weekly", output)
        self.assertIn("register Beyin-Ruya-Monthly", output)
        self.assertNotIn("Research", output)

    def test_check_cannot_expand_plan_or_keep_revoked_permissions(self):
        self.cfg.update(research=True, continuous=True)
        self.save()
        trial = Path(self.cfg["trial"])
        trial.mkdir()
        (trial / "window.json").write_text(json.dumps(dict(continuous=True, interval_hours=48, start=1800000000)))
        self.assertIn("register Beyin-Ruya-Research", self.schedule("-Apply"))
        (self.root / "kur.py").write_text(
            "import json, pathlib\np = pathlib.Path('.ruya/settings.json')\n"
            "cfg = json.loads(p.read_bytes())\ncfg.update(continuous=False, weekly=False, monthly=True)\n"
            "p.write_text(json.dumps(cfg))\n")
        self.assertNotIn("register", self.schedule("-Apply"))
        self.save()
        self.assertNotIn("enable ", self.schedule("own", "-Enable", "-Apply"))

    def test_disable_needs_no_settings_or_python(self):
        self.cfg.update(version="old")
        self.save()
        self.assertNotIn("disable ", self.schedule("own", "-Disable"))
        self.assertIn("disable Beyin-Ruya-Weekly", self.schedule("foreign", "-Disable", "-Apply"))
        output = self.schedule("elsewhere", "-Disable", "-Apply", fail=True)
        self.assertNotIn("disable Beyin-Ruya-Weekly", output)
        self.assertIn("disable Beyin-Ruya-Monthly", output)
        self.settings.unlink()
        self.assertIn("disable Beyin-Ruya-Weekly", self.schedule("own", "-Disable", "-Apply"))

    def test_python_under_a_turkish_user_folder_is_found(self):
        venv = self.root / "Şükrü" / "venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=60)
        python = str(venv / "Scripts/python.exe")
        output = self.schedule("own", "-Enable", "-Apply", python=python, launcher=python)
        self.assertIn("enable Beyin-Ruya-Weekly", output)

    def test_python_options_are_case_sensitive(self):
        self.assertIn("Different installation", self.schedule("changedcase", "-Enable", "-Apply", fail=True))

    def test_readme_unblocks_the_script_under_the_default_policy(self):
        readme = (PACK / "README.md").read_text(encoding="utf-8")
        allow = re.search(r"`(Set-ExecutionPolicy -Scope Process [^`]+)`", readme)
        self.assertIsNotNone(allow, "README names no way past a disabled script policy")
        (self.root / "schedule.ps1").write_text("'ran'\n", encoding="ascii")
        env = {key: value for key, value in inherited_env().items() if key.upper() != "PSMODULEPATH"}
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Restricted",
             "-Command", allow[1] + "; .\\schedule.ps1"],
            env=env, cwd=self.root, capture_output=True, timeout=30)
        self.assertEqual(result.stdout.decode("utf8", "replace").strip(), "ran",
                         result.stderr.decode("utf8", "replace"))

    def test_resume_only_known_action_on_explicit_request(self):
        self.assertNotIn("enable ", self.schedule("own", "-Enable"))
        self.assertIn("enable Beyin-Ruya-Weekly", self.schedule("own", "-Enable", "-Apply"))
        self.assertNotIn("enable ", self.schedule("foreign", "-Enable", "-Apply", fail=True))
        self.assertNotIn("register ", self.schedule("own", "-Apply", fail=True))
        self.cfg.update(weekly=False)
        self.save()
        self.assertNotIn("enable ", self.schedule("own", "-Enable", "-Apply"))

    def test_folder_typed_in_another_letter_case_is_the_same_installation(self):
        self.assertIn("disable Beyin-Ruya-Weekly", self.schedule("respelled", "-Disable", "-Apply"))
        self.assertIn("enable Beyin-Ruya-Weekly", self.schedule("respelled", "-Enable", "-Apply"))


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
            self.assertEqual(done.stderr, b"")
        return done.stdout.decode("utf-8")

    def evaluate(self, home):
        return json.loads(self.run_script(RESEARCH / "evaluate.py", "--home", home))

    def test_the_first_week_report_keeps_runs_and_costs_of_another_utc_offset(self):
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
        self.assertEqual(hook(self.home), "")


sys.path[:0] = [str(PACK / "auto"), str(RESEARCH), str(PACK)]
with mock.patch.object(sys, "dont_write_bytecode", True):
    from corpus import Corpus
    import center, delivery, notes_auto, queue_store, ranking, repeat_review, sampler, task_audit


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
        self.assertEqual(notes_auto._terms(nfd("şekilde önceki şimdi")), set())
        self.assertEqual(ranking._link_key(ranking.path_link("notlar/kasa-Şule Öğle#Başlık|etiket")),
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
                 "Güncel raporları geçersiz sayıyoruz.")):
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
            (vault / "other.md").write_text("Unrelated update.\n", encoding="utf-8")
            second = publish("run2", outdated=snapshot)
            old, = db.execute("SELECT state FROM cards WHERE id=?", (first,)).fetchone()
            return old, db.execute("SELECT state, due FROM cards WHERE id=?", (second,)).fetchone()


class TestRuyaSurveyDottedTargets(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ruya-survey-dotted-"))).resolve()
        self.vault = self.base / "Vault"
        self.state = self.base / "State"
        self.vault.mkdir()
        self.state.mkdir()
        self.sqlite = self.state / "memory.sqlite3"
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            for table in ("records", "receipts"):
                db.execute(f"create table {table}(id text primary key, payload text)")
        self.corpus = Corpus(self.vault, self.state, self.base / "index.sqlite3", engine_root=ENGINE_ROOT)
        self.addCleanup(self.corpus.close)

    def _add(self, rel, content, visibility="internal"):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        payload = dict(source=rel, kind="note", visibility=visibility, source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("insert or replace into records values(?, ?)", (rel, json.dumps(payload)))

    def test_only_a_real_extension_matches_the_private_stem(self):
        links = (("26", "26.12", "other/26.12.md"), ("v1", "v1.2", "archive/v1.2.md"),
                 ("rapor", "rapor.pdf", "notes/rapor.md"))
        for stem, name, target in links:
            short = f"notes/{stem}.md"
            self._add(short, f"---\ntitle: {stem}\nvisibility: private\n---\nGizli.\n", "private")
            if target != short:
                self._add(target, f"---\ntitle: {name}\n---\nGenel.\n")
            self._add(f"notes/{stem}-link.md", f"---\ntitle: Özet\n---\nBkz [[{name}]].\n")
        self._add("notes/rapor-ozet.md", '---\ntitle: Rapor\nderived_from: ["[[v1.2]]"]\n---\nÖzet.\n')
        self.corpus.refresh()
        survey = self.corpus.remote_session()[5]
        for stem, name, target in links:
            source, line = f"notes/{stem}-link.md", f"Bkz [[{name}]]."
            with self.subTest(link=name):
                self.assertEqual(survey.targets(source, name), {target})
                self.assertEqual(survey.private_link(source, line), name == "rapor.pdf")
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path=?", ("notes/26-link.md",)).fetchone()
        self.assertEqual([row["path"] for row in self.corpus._link_targets(doc, "26.12")], ["other/26.12.md"])
        self.assertTrue(survey.allows([{"path": "notes/26-link.md", "start": 4, "end": 4}], "Bkz [[26.12]]."))
        self.assertTrue(survey.shareable("notes/rapor-ozet.md"))
        self.assertNotIn("notes/rapor-ozet.md", survey.private)


if __name__ == "__main__":
    unittest.main()
