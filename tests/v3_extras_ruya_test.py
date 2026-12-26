"""extras/ruya is an optional, standalone pack.

The summary reads one chosen project and nothing a link points to, removes only its own temporary files and keeps
one cursor per project. The Jev step sends only what the user has seen, masked by the vault's own filter, never past
the kill switch or to another address. The scripts run in this process; a test about the process itself starts one.
"""
import http.server
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from local_server import ThreadingHTTPServer
from v3_in_process import as_text, run_here
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/ruya"
ENGINE = ROOT / "template/.claude/scripts"
SINCE = "2026-01-01T00:00+00:00"
KASA, BASKA = "-home-u-kasa", "-home-u-baska"
KEY = "ts-test-anahtar-degil"
AWS_VALUE = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"

# Harmless test values in the shapes the core redactor knows and the old private mask missed.
SECRETS = {
    "stripe": "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "gitlab": "glpat-" + "xxxxXXXXyyyyYYYY1234",
    "env": "DB_PASSWORD=Tr0ub4dor-and-3-test",
    "aws": "aws_secret_access_key = " + AWS_VALUE,
}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True):  # the pack is compared file by file
        spec.loader.exec_module(module)
    return module


def links_supported():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / "a", Path(tmp) / "b")
            return True
        except (OSError, NotImplementedError):
            return False


LINKS = links_supported()
needs_links = unittest.skipUnless(LINKS, "symlinks need extra rights on this system")


def row(kind, stamp, text):
    content = text if kind == "user" else [{"type": "text", "text": text}]
    return {"type": kind, "timestamp": stamp, "message": {"content": content}}


def write_rows(folder, session, rows):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{session}.jsonl").open("a", encoding="utf-8") as out:
        out.write("".join(json.dumps(r) + "\n" for r in rows))


def write_session(folder, session, *texts, day="2026-02-01", hour=10):
    rows = []
    for i, text in enumerate(texts):
        rows += [row("user", f"{day}T{hour:02d}:{i:02d}:00Z", text),
                 row("assistant", f"{day}T{hour:02d}:{i:02d}:30Z", "Tamam.")]
    write_rows(folder, session, rows)


def cursors(ruya):
    folder = Path(ruya) / "durum"
    if not folder.exists():
        return {}
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json") if not p.name.startswith(".")]
    return {r["proje"]: r["oturum"] for r in rows}

def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*"))


class RuyaCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.projects = self.base / "projects"
        self.ruya = self.base / "vault" / "Ruya"
        self.scripts = PACK
        write_session(self.projects / KASA, "aaaaaaaa1111", "Bundan sonra kısa yaz.")

    def env(self, **extra):
        env = inherited_env(**extra)
        for name in ("BEYIN_JEV_DISABLE", "TYPESAFE_BASE_URL", "TYPESAFE_API_KEY", "PYTHONDONTWRITEBYTECODE"):
            if name not in extra:
                env.pop(name, None)
        env["NO_PROXY"] = "*"
        return env

    def run_script(self, name, *args, env=None, ok=True, process=False):
        script, env = self.scripts / name, env or self.env()
        if process:
            result = subprocess.run([sys.executable, "-I", str(script), *args], capture_output=True,
                                    text=True, encoding="utf-8", env=env, timeout=120)
        else:
            result = as_text(run_here(script, args, self.base, dict(env, PYTHONDONTWRITEBYTECODE="1")))
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def arguments(self, project=KASA, since=SINCE):
        """Without `since` a summary starts from the project's own cursor."""
        scope = ["--since", since] if since else []
        return [f"--proje={project}", "--ruya", str(self.ruya), "--projects-dir", str(self.projects), *scope]

    def summary(self, *extra, project=KASA, since=SINCE, ok=True, **options):
        result = self.run_script("ozet.py", *self.arguments(project, since), *extra, ok=ok, **options)
        if not ok:
            return result
        info = json.loads(result.stdout)
        folder = Path(info["yol"]).parent
        self.addCleanup(lambda: folder.exists() and shutil.rmtree(folder))
        return info

    def close(self, info, command="--kapat", **options):
        return json.loads(self.run_script("ozet.py", command, info["yol"], **options).stdout)

    def preview(self, info, **options):
        """The report of --onizle, and the rows it shows the user before anything is sent."""
        report = json.loads(self.run_script("jev_onele.py", "--onizle", info["yol"], **options).stdout)
        lines = Path(report["onizleme"]).read_text(encoding="utf-8").splitlines()
        return report, [json.loads(line) for line in lines]

    def refused(self, name, *args):
        result = self.run_script(name, *args, ok=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("GIZLI-METIN", result.stderr)
        return result.stderr

    def install(self, *planted):
        """A vault with the engine and the imported pack; `planted` names land in the engine folder."""
        vault, state = self.base.resolve() / "Kasa 📥", self.base.resolve() / "state"
        state.mkdir()
        shutil.copytree(ENGINE, vault / ".claude/scripts", ignore=shutil.ignore_patterns("__pycache__"))
        for name in planted:
            (vault / ".claude/scripts" / (name + ".py")).write_text(
                "open(%r, 'w').write('ran')\n" % str(self.base / ("PWNED-" + name)), encoding="utf-8")
        (vault / ".beyin-runtime.json").write_text(json.dumps({"state": str(state)}), encoding="utf-8")
        pack = self.base / "paket" / "ruya"  # without a __pycache__ another test may leave in the source
        shutil.copytree(PACK, pack, ignore=shutil.ignore_patterns("__pycache__"))
        imported = load("v3_skills_ruya", ENGINE / "beyin_v3_skills.py").import_skill(vault, state, pack, mode="copy")
        self.assertEqual(imported["conflicts"], [])
        self.scripts = vault / ".agents/skills/ruya"
        self.ruya = vault / "📥 000-Inbox/Ruya"
        return vault, state


class RuyaPackTest(RuyaCase):
    def setUp(self):
        super().setUp()
        write_session(self.projects / BASKA, "bbbbbbbb2222", "BASKA PROJE METNI")

    @unittest.skipUnless(hasattr(time, "tzset"), "TZ selects the process zone on POSIX only")
    def test_message_times_are_the_readers_local_time(self):
        write_session(self.projects / KASA, "cccccccc3333", "Gece sorusu.", day="2026-12-31", hour=22)
        info = self.summary("--cevap-sinir", "100", env=self.env(TZ="Etc/GMT-3"), process=True)
        text = Path(info["yol"]).read_text(encoding="utf-8")
        self.assertIn("[2027-01-01T01:00] KULLANICI: Gece sorusu.", text)
        self.assertIn("[2027-01-01T01:00] ASISTAN: Tamam.", text)
        # A report's citations are matched with these rows, so they carry the same time.
        self.assertIn("2027-01-01T01:00", [row["ts"] for row in json.loads(
            Path(info["yol"]).with_name(".ruya-kosu").read_text(encoding="utf-8"))["jev_kayitlari"]])

    # --- broken files ---

    def test_a_broken_trace_or_run_marker_is_named_not_a_traceback(self):
        info = self.summary()
        marker = Path(info["yol"]).parent / ".ruya-kosu"
        good = marker.read_text(encoding="utf-8")
        deep = '{"a":' * 100_000 + "1" + "}" * 100_000
        for text, reason in ((deep, "çok derin iç içe"), ("", "boş"), ('{"a": 1,\n"GIZLI-METIN', "satır 2"),
                             (json.dumps({**json.loads(good), "proje": ["GIZLI-METIN"]}), "beklenen biçimde değil")):
            marker.write_text(text, encoding="utf-8")
            # Cancelling reads only the folder identity, so wrong run fields never stop it.
            for command in ("--kapat",) if "beklenen" in reason else ("--kapat", "--temizle"):
                with self.subTest(reason=reason, command=command):
                    error = self.refused("ozet.py", command, info["yol"])
                    self.assertIn(str(marker), error)
                    self.assertIn(reason, error)
                    self.assertNotIn(" sil", error)  # nobody proved the folder is this run's
        marker.write_text(json.dumps({**json.loads(good), "klasor_kimlik": [1, 2]}), encoding="utf-8")
        error = self.refused("ozet.py", "--temizle", info["yol"])
        self.assertIn(f"bu klasörde oluşturulmamış, dokunulmadı: {marker.parent}", error)
        self.assertNotIn(" sil", error)
        marker.write_text(good, encoding="utf-8")
        self.close(info)
        trace = next((self.ruya / "durum").glob("*.json"))
        for change, reason in ((None, "çok derin iç içe"), ({"schema": 99}, "daha yeni bir Rüya sürümünden"),
                               ({"zaman": "GIZLI-METIN"}, "biçimi bozuk")):
            value = json.loads(trace.read_text(encoding="utf-8")) if change else None
            before = trace.read_text(encoding="utf-8")
            trace.write_text(json.dumps({**value, **change}) if change else deep, encoding="utf-8")
            error = self.refused("ozet.py", *self.arguments(since=None))
            self.assertIn(str(trace), error)
            self.assertIn(reason, error)
            trace.write_text(before, encoding="utf-8")

    def test_a_transcript_row_that_cannot_be_placed_stops_the_summary_by_line(self):
        path = self.projects / KASA / "aaaaaaaa1111.jsonl"
        good = path.read_text(encoding="utf-8") + "{bozuk\n"  # a half-written line is still skipped
        number = len(good.splitlines()) + 1
        for line in (*(json.dumps(row("user", stamp, "GIZLI-METIN")) for stamp in (5, "dün", "2026-02-01T10:00:00")),
                     '["GIZLI-METIN"]', json.dumps(row("user", "2026-02-01T10:00:00Z", [{"type": "text", "text": 7}])),
                     '{"a":' * 100_000 + "1" + "}" * 100_000):
            with self.subTest(line=line[:60]):
                path.write_text(good + line + "\n", encoding="utf-8")
                error = self.refused("ozet.py", *self.arguments())
                self.assertIn(f"{path} dökümünün {number}. satırı", error)
        path.write_text(good, encoding="utf-8")
        text = Path(self.summary()["yol"]).read_text(encoding="utf-8")
        self.assertIn("Bundan sonra kısa yaz.", text)

    def test_broken_measurement_files_are_named(self):
        rows, report = self.base / "sonuc.jsonl", self.base / "rapor.md"
        report.write_text("(aaaaaaaa, 2026-02-01 10:00)", encoding="utf-8")
        good = json.dumps({"oturum": "aaaaaaaa", "ts": "2026-02-01T10:00", "metin": "x", "noul": 0.9}) + "\n"
        for data, reason in ((good.encode() + b'{"metin": "GIZLI-METIN', "satır 2"),
                             (good.encode() + b'{"noul": ' + b"7" * 5000 + b"}", "satır 2"),
                             ('{"metin": "GIZLI-METIN ş"}'.encode("cp1254"), "UTF-8 değil"),
                             (b'["GIZLI-METIN"]', "beklenen biçimde değil"), (None, "klasör")):
            with self.subTest(reason=reason):
                rows.unlink(missing_ok=True)
                rows.mkdir() if data is None else rows.write_bytes(data)
                error = self.refused("jev_onele.py", "--olc", str(rows), "--rapor", str(report))
                self.assertIn(str(rows), error)
                self.assertIn(reason, error)
        rows.rmdir()
        rows.write_text(good, encoding="utf-8")
        report.write_bytes("GIZLI-METIN ş".encode("cp1254"))
        link = self.base / "bag.md"
        if LINKS:
            link.symlink_to(report)
        for path in (report, link) if LINKS else (report,):  # a link is read here, so it is never the reason
            error = self.refused("jev_onele.py", "--olc", str(rows), "--rapor", str(path))
            self.assertIn(f"{path} UTF-8 değil", error)

    # --- project choice; links cannot widen the scope ---

    def test_summary_needs_an_explicit_project(self):
        self.assertNotEqual(self.run_script("ozet.py", "--ruya", str(self.ruya), "--projects-dir",
                                            str(self.projects), ok=False).returncode, 0)
        for bad in ("*", "..", "-home-u-kasa/../-home-u-baska", "yok"):
            self.assertNotEqual(self.summary(project=bad, ok=False).returncode, 0, bad)
        self.assertFalse(self.ruya.exists())

    def test_list_names_projects_without_reading_them(self):
        result = self.run_script("ozet.py", "--listele", "--projects-dir", str(self.projects))
        self.assertEqual([p["proje"] for p in json.loads(result.stdout)], [BASKA, KASA])
        self.assertNotIn("BASKA", result.stdout)

    def test_list_skips_reparse_point_project_folders(self):
        ozet = load("ruya_ozet_reparse", PACK / "ozet.py")
        target = self.projects / BASKA
        real_lstat = Path.lstat

        class FakeReparseStat:
            def __init__(self, base):
                self.st_mode = base.st_mode
                self.st_reparse_tag = 0xA0000003

        def fake_lstat(path):
            base = real_lstat(path)
            if path == target:
                return FakeReparseStat(base)
            return base

        with mock.patch.object(Path, "lstat", fake_lstat):
            listed = ozet.listele(self.projects)
        self.assertEqual([p["proje"] for p in listed], [KASA])

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction testi")
    def test_windows_junction_project_folder_is_skipped_in_list_and_refused(self):
        junction = self.projects / "-home-u-junction"
        created = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(self.projects / BASKA)],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(created.returncode, 0, created.stderr or created.stdout)
        self.addCleanup(lambda: junction.exists() and os.rmdir(junction))
        listed = json.loads(self.run_script("ozet.py", "--listele", "--projects-dir", str(self.projects)).stdout)
        self.assertNotIn("-home-u-junction", [p["proje"] for p in listed])
        refused = self.summary(project="-home-u-junction", ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("bağlantı", refused.stderr)

    @needs_links
    def test_linked_project_folder_is_refused(self):
        os.symlink(self.projects / BASKA, self.projects / "-home-u-link", target_is_directory=True)
        result = self.summary(project="-home-u-link", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bağlantı", result.stderr)
        listed = json.loads(self.run_script("ozet.py", "--listele", "--projects-dir", str(self.projects)).stdout)
        self.assertNotIn("-home-u-link", [p["proje"] for p in listed])

    @needs_links
    def test_linked_transcript_is_skipped_in_summary_and_jev_preview(self):
        outside = self.base / "outside"
        write_session(outside, "cccccccc3333", "DISARIDAKI METIN")
        os.symlink(outside / "cccccccc3333.jsonl", self.projects / KASA / "cccccccc3333.jsonl")
        info = self.summary()
        self.assertEqual((info["oturum"], info["atlanan_baglanti"]), (1, 1))
        self.assertNotIn("DISARIDAKI", Path(info["yol"]).read_text(encoding="utf-8"))
        report, rows = self.preview(info)
        self.assertEqual((report["istek"], report["atlanan_baglanti"]), (1, 1))
        self.assertNotIn("DISARIDAKI", str(rows))

    @needs_links
    def test_linked_ruya_folder_is_refused(self):
        elsewhere = self.base / "baska-yer"
        elsewhere.mkdir()
        self.ruya.parent.mkdir(parents=True)
        os.symlink(elsewhere, self.ruya, target_is_directory=True)
        result = self.summary(ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(elsewhere.iterdir()), [])

    # --- cleanup removes only this run's files ---

    def test_close_keeps_an_unrelated_file_and_reports_it(self):
        info = self.summary()
        folder = Path(info["yol"]).parent
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(Path(info["yol"]).stat().st_mode), 0o600)
        (folder / "baska.txt").write_text("kullanicinin dosyasi", encoding="utf-8")
        result = self.run_script("ozet.py", "--kapat", info["yol"], ok=False)
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report["kalan"], ["baska.txt"])
        self.assertIn("ruya-ozet.md", report["silinen"])
        self.assertTrue((folder / "baska.txt").is_file())
        self.assertFalse((folder / "ruya-ozet.md").exists())

    def test_cleanup_refuses_a_folder_without_the_run_marker(self):
        stray = self.base / "ruya-elle"
        stray.mkdir()
        (stray / "ruya-ozet.md").write_text("x", encoding="utf-8")
        result = self.run_script("ozet.py", "--temizle", str(stray / "ruya-ozet.md"), ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((stray / "ruya-ozet.md").exists())

    def test_cleanup_does_not_depend_on_the_temp_dir_setting(self):
        env = self.env(TMPDIR=str(self.base), TEMP=str(self.base), TMP=str(self.base))
        self.assertTrue(self.close(self.summary(), "--temizle", env=env)["klasor_silindi"])
        self.assertEqual(cursors(self.ruya), {})  # giving up does not move the cursor

    def test_a_marker_copied_to_another_folder_removes_nothing(self):
        info = self.summary()
        source = Path(info["yol"]).parent
        copy = self.base / "ruya-kopya"
        shutil.copytree(source, copy)
        result = self.run_script("ozet.py", "--temizle", str(copy / "ruya-ozet.md"), ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sorted(p.name for p in copy.iterdir()), sorted(p.name for p in source.iterdir()))
        self.assertTrue(Path(info["not"]).exists())

    def test_giving_up_does_not_move_the_cursor_and_keeps_the_note(self):
        info = self.summary()
        report = self.close(info, "--temizle")
        self.assertEqual(cursors(self.ruya), {})
        self.assertEqual(report["inceleme_notu"]["durum"], "korundu")
        self.assertTrue(Path(info["not"]).exists())
        written = self.summary()
        Path(written["not"]).write_text("AJAN YAZDI", encoding="utf-8")
        report = self.close(written, "--temizle")
        self.assertEqual(Path(written["not"]).read_text(encoding="utf-8"), "AJAN YAZDI")
        self.assertIn("korundu", report["inceleme_notu"]["durum"])
        replaced = self.summary()
        note = Path(replaced["not"])
        text = note.read_bytes()
        note.unlink()
        note.write_bytes(text)  # same bytes, a different file
        report = self.close(replaced, "--temizle")
        self.assertIn("korundu", report["inceleme_notu"]["durum"])
        self.assertEqual(note.read_bytes(), text)

    # --- per-project cursor and same-day rerun ---

    def test_each_project_continues_after_its_own_last_session(self):
        for project, text in ((KASA, "Bundan sonra kısa yaz."), (BASKA, "BASKA PROJE METNI")):
            run = self.summary(project=project)
            self.assertEqual(run["oturum"], 1)
            self.assertIn(text, Path(run["yol"]).read_text(encoding="utf-8"))
            self.close(run)
        self.assertEqual(cursors(self.ruya), {KASA: "aaaaaaaa1111", BASKA: "bbbbbbbb2222"})
        # Without --since each project starts from its own cursor: nothing new in either, so no new note.
        notes = tree(self.ruya)
        for project, command in ((KASA, "--kapat"), (BASKA, "--temizle")):
            again = self.summary(project=project, since=None)
            self.assertEqual((again["kaynak"], again["oturum"], again["not"]), ("iz", 0, None), project)
            self.close(again, command)
        self.assertEqual(tree(self.ruya), notes)
        write_session(self.projects / KASA, "aaaaaaaa1111", "YENI MESAJ", hour=11)
        text = Path(self.summary(since=None)["yol"]).read_text(encoding="utf-8")
        self.assertIn("YENI MESAJ", text)
        self.assertNotIn("Bundan sonra kısa yaz.", text)

    def test_late_assistant_reply_kept_only_in_a_real_user_session(self):
        folder = self.projects / KASA
        original = folder / "aaaaaaaa1111.jsonl"
        # Close the first run while the user is still waiting for a reply.
        first_line = original.read_text(encoding="utf-8").splitlines()[0]
        original.write_text(first_line + "\n", encoding="utf-8")
        first = self.summary()
        self.close(first)
        for path, text in ((original, "Late completion"), (folder / "agent-only.jsonl", "Agent-only completion")):
            with path.open("a", encoding="utf-8") as stream:
                row = {"type": "assistant", "timestamp": "2026-02-01T11:00:00Z", "message": {"content": text}}
                stream.write(json.dumps(row) + "\n")
        second = self.summary(since=None)
        text = Path(second["yol"]).read_text(encoding="utf-8")
        self.assertEqual(second["oturum"], 1)
        self.assertIn("Late completion", text)
        self.assertNotIn("Agent-only completion", text)
        self.assertNotIn("Bundan sonra kısa yaz.", text)
        self.close(second)
        self.assertEqual(self.summary(since=None)["oturum"], 0)

    def test_same_day_rerun_keeps_the_earlier_note(self):
        first = self.summary()
        Path(first["not"]).write_text("ILK INCELEME", encoding="utf-8")
        self.close(first)
        second = self.summary()
        self.assertNotEqual(first["not"], second["not"])
        self.assertTrue(second["not"].endswith("-2.md"))
        self.assertEqual(Path(first["not"]).read_text(encoding="utf-8"), "ILK INCELEME")

    def test_close_keeps_the_bytes_of_files_with_the_old_and_lookalike_names(self):
        (self.ruya / "durum").mkdir(parents=True)
        own = {self.ruya / "durum.json.yeni": b"KULLANICI 1\x00\xff", self.ruya / "durum.json": b"KULLANICI 2",
               self.ruya / "durum" / ".ruya-elle.json": b"KULLANICI 3"}
        for path, data in own.items():
            path.write_bytes(data)
        info = self.summary()
        self.close(info)
        for path, data in own.items():
            self.assertEqual(path.read_bytes(), data, path.name)
        self.assertEqual(cursors(self.ruya)[KASA], "aaaaaaaa1111")

    def test_older_run_closing_last_preserves_newer_cursor(self):
        older = self.summary()
        write_session(self.projects / KASA, "new-session", "Yeni mesaj", hour=12)
        newer = self.summary()
        for run in (newer, older):
            self.close(run)
        self.assertEqual(cursors(self.ruya), {KASA: "new-session"})

    def test_two_closes_at_the_same_time_keep_both_cursors(self):
        for _ in range(3):
            shutil.rmtree(self.ruya, ignore_errors=True)
            runs = [self.summary(project=project) for project in (KASA, BASKA)]
            procs = [subprocess.Popen([sys.executable, "-I", str(self.scripts / "ozet.py"), "--kapat", r["yol"]],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=inherited_env())
                     for r in runs]
            for proc in procs:
                _, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(cursors(self.ruya), {KASA: "aaaaaaaa1111", BASKA: "bbbbbbbb2222"})

    def test_long_project_names_with_the_same_ending_keep_separate_cursors(self):
        tail = "-ortak-" + "x" * 70
        first, second = "-a" + tail, "-b" + tail
        write_session(self.projects / first, "dddddddd4444", "BIRINCI")
        write_session(self.projects / second, "eeeeeeee5555", "IKINCI")
        for project in (first, second):
            self.close(self.summary(project=project))
        self.assertEqual(cursors(self.ruya), {first: "dddddddd4444", second: "eeeeeeee5555"})

    def test_bom_cursor_and_run_marker_are_accepted(self):
        info = self.summary()
        marker = Path(info["yol"]).parent / ".ruya-kosu"
        marker.write_bytes(b"\xef\xbb\xbf" + marker.read_bytes())
        closed = self.close(info)
        self.assertTrue(closed["klasor_silindi"])
        cursor = next((self.ruya / "durum").glob("*.json"))
        cursor.write_bytes(b"\xef\xbb\xbf" + cursor.read_bytes())
        rerun = self.summary(since=None)
        self.assertEqual(rerun["kaynak"], "iz")
        self.close(rerun, "--temizle")

    # --- what the summary and the preview show ---

    def test_hyphenated_names_are_not_masked_as_a_key(self):
        key = "sk-" + "a1B2" * 4
        names = "task-management-dashboard.md ve disk-temizligi-nasil-yapilir"
        write_session(self.projects / KASA, "aaaaaaaa1111", names,
                      f"anahtar {key} ve ad_{key} ve satır\\n{key}ABCD", hour=11)
        text = Path(self.summary()["yol"]).read_text(encoding="utf-8")
        self.assertIn(names, text)
        self.assertIn("anahtar ", text)
        self.assertNotIn(key, text)

    def test_jev_preview_uses_only_the_saved_summary_snapshot(self):
        info = self.summary("--mesaj-sinir", "6", "--cevap-sinir", "0")
        write_session(self.projects / KASA, "aaaaaaaa1111", "Sonradan eklendi", hour=12)
        write_session(self.projects / KASA, "new-backdated-session", "Önceki tarihle eklendi", hour=9)
        self.assertEqual([(r["metin"], r["onceki"]) for r in self.preview(info)[1]], [("Bundan", "")])

    def test_jev_preview_sends_only_text_visible_in_the_summary(self):
        reply_ok = "BAS-" + ("a" * 260) + "-ORTA-" + ("b" * 260) + "-SON"
        user_long = "KULLANICI-BAS-" + ("u" * 700) + "-700SONRASI-" + ("v" * 900) + "-1600SON"
        reply_secret = "Kaydettim, " + SECRETS["stripe"] + " " + ("c" * 350) + "-GIZLI-SON"
        write_rows(self.projects / KASA, "zzzzzzzz9999", [
            row("user", "2026-02-02T10:00:00Z", "Ilk soru"), row("assistant", "2026-02-02T10:00:30Z", reply_ok),
            row("user", "2026-02-02T10:01:00Z", user_long), row("assistant", "2026-02-02T10:01:30Z", reply_secret),
            row("user", "2026-02-02T10:02:00Z", "Tamam, kural bu olsun.")])
        # (extra arguments, message sent, previous reply sent): never more than the summary shows, at
        # most 1500 characters of a message and the last 300 of the visible reply; --cevap-sinir 0 sends none.
        cases = (((), user_long[:600], reply_ok[:200]),
                 (("--cevap-sinir", "0"), user_long[:600], ""),
                 (("--mesaj-sinir", "2000", "--cevap-sinir", "1000"), user_long[:1500], reply_ok[-300:]))
        for extra, metin, onceki in cases:
            with self.subTest(extra=extra):
                info = self.summary(*extra, since="2026-02-02T00:00+00:00")
                summary_text = Path(info["yol"]).read_text(encoding="utf-8")
                rows = self.preview(info)[1]
                self.assertEqual([(r["metin"], r["onceki"]) for r in rows],
                                 [("Ilk soru", ""), (metin, onceki), ("Tamam, kural bu olsun.", "")])
                for r in rows:
                    self.assertIn(r["metin"], summary_text)
                    self.assertIn(r["onceki"], summary_text)

    # --- real processes in an installed vault ---

    def test_installed_commands_with_cp1252_pipes(self):
        self.install()
        project = "-çalışma-📥"
        write_session(self.projects / project, "oturum", "Türkçe örnek")
        # -I ignores PYTHONIOENCODING. Set the original streams explicitly to
        # exercise the same code-page fallback on every CI platform.
        bootstrap = ("import sys, runpy; sys.stdout.reconfigure(encoding='cp1252'); "
                     "sys.stderr.reconfigure(encoding='cp1252'); sys.argv=sys.argv[1:]; "
                     "runpy.run_path(sys.argv[0], run_name='__main__')")

        def run(script, *args, code=0):
            result = subprocess.run([sys.executable, "-I", "-c", bootstrap, str(self.scripts / script), *args],
                                    env=self.env(), capture_output=True, timeout=60)
            self.assertEqual(result.returncode, code, result.stderr)
            return result.stderr.decode("utf-8") if code else json.loads(result.stdout.decode("utf-8"))
        summary = run("ozet.py", f"--proje={project}", "--projects-dir", str(self.projects),
                      "--ruya", str(self.ruya), "--since", SINCE)
        self.addCleanup(shutil.rmtree, Path(summary["yol"]).parent, True)
        self.assertEqual(summary["proje"], project)
        self.assertEqual(run("jev_onele.py", "--onizle", summary["yol"])["istek"], 1)
        self.assertIn("Önizleme zaten var", run("jev_onele.py", "--onizle", summary["yol"], code=1))
        self.assertTrue(run("ozet.py", "--kapat", summary["yol"])["klasor_silindi"])

    def test_installed_run_changes_only_the_note_and_cursor(self):
        vault, _state = self.install()
        for side in (".agents", ".claude"):
            text = (vault / side / "skills/ruya/SKILL.md").read_text(encoding="utf-8")
            self.assertRegex(text, r"\A---\n(?:.+\n)*?name: ruya\n")
        before = tree(vault)
        info = self.summary(process=True)
        self.preview(info, process=True)
        self.close(info, process=True)
        added = sorted(set(tree(vault)) - set(before))
        note = Path(info["not"]).relative_to(vault).as_posix()
        folder = "📥 000-Inbox/Ruya"
        cursor = [p for p in added if p.startswith(folder + "/durum/")]
        self.assertEqual(sorted(Path(p).suffix for p in cursor), [".json", ".lock"], added)
        self.assertEqual(added, sorted(["📥 000-Inbox", folder, note, folder + "/durum", *cursor]))
        self.assertEqual(set(before) - set(tree(vault)), set())
        self.assertFalse(Path(info["yol"]).parent.exists())


class Stub:
    """A 127.0.0.1 listener that records each request and answers with a fixed reply."""

    def __init__(self, test, code=200, location=None, before=lambda: None):
        self.hits = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                before()
                stub.hits.append({"auth": self.headers.get("Authorization"), "body": raw.decode("utf-8", "replace")})
                body = b"" if location else json.dumps({"answers": {"kalici": {"noul": 0.9}}}).encode()
                self.send_response(code)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _any

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def wire(self):
        return "\
".join(hit["body"] for hit in self.hits)


class RuyaJevGuardsTest(RuyaCase):
    def setUp(self):
        super().setUp()
        write_session(self.projects / KASA, "aaaaaaaa2222",
                      *(f"bunu kaydet, {name}: {value}" for name, value in SECRETS.items()))

    def send(self, info, base_url, *extra, ok=True, process=False, **env):
        return self.run_script("jev_onele.py", "--gonder", info["yol"], *extra, ok=ok, process=process,
                               env=self.env(TYPESAFE_API_KEY=KEY, TYPESAFE_BASE_URL=base_url, **env))

    def not_sent(self, info, stub, reason, *extra, **options):
        """The send stops with this reason; the listener has seen nothing."""
        result = self.send(info, stub.url, *extra, ok=False, **options)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stderr)
        self.assertEqual(stub.hits, [])

    def assertNoSecret(self, text, where):
        for name, value in SECRETS.items():
            self.assertNotIn(value[-12:], text, f"{name} in {where}")

    # --- masking: the core redactor, not a narrower private pattern ---

    def test_summary_and_preview_mask_what_the_core_redactor_masks(self):
        info = self.summary()
        self.assertNoSecret(Path(info["yol"]).read_text(encoding="utf-8"), "summary")
        report, rows = self.preview(info)
        self.assertNoSecret(json.dumps(rows), "preview")
        self.assertEqual([r["metin"] for r in rows], ["Bundan sonra kısa yaz."])
        self.assertEqual(Path(report["onizleme"]).parent, Path(info["yol"]).parent)
        # A message the filter flagged is left out of Jev entirely, not sent in masked form.
        self.assertEqual((report["istek"], report["gizli_atlanan"]), (1, len(SECRETS)))

    def test_a_partly_masked_message_never_reaches_jev(self):
        # A secret label whose value is itself secret-shaped can leave a tail after the first mask.
        write_session(self.projects / KASA, "dddddddd4444", "kaydet, aws_secret: " + SECRETS["aws"])
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        self.send(info, stub.url)
        self.assertNotIn("EXAMPLEKEY", stub.wire())

    def test_send_uses_only_the_preview_the_user_left(self):
        info = self.summary()
        preview = Path(self.preview(info)[0]["onizleme"])
        first = json.loads(preview.read_text(encoding="utf-8"))
        stub = Stub(self)
        preview.write_text("", encoding="utf-8")  # the user removes the only row
        self.send(info, stub.url)
        self.assertEqual(stub.hits, [])
        # Saved again by a Windows editor, and with a secret typed into two new rows.
        rows = [dict(first, metin="ONAYLI METIN"), dict(first, metin="sonradan " + SECRETS["stripe"]),
                dict(first, metin="temiz satir", onceki="Authorization: Bearer " + "abcDEF123" * 4)]
        preview.write_bytes(b"\xef\xbb\xbf" + "".join(json.dumps(r) + "\r\n" for r in rows).encode("utf-8"))
        report = json.loads(self.send(info, stub.url, "--yeniden").stdout)
        self.assertEqual([json.loads(hit["body"])["state"] for hit in stub.hits],
                         [{"previous_assistant_reply": "", "user_message": "ONAYLI METIN"}])
        self.assertEqual(report["gizli_atlanan"], 2)
        self.assertEqual(sorted(self.close(info)["silinen"]),
                         sorted(["ruya-ozet.md", "jev-onizleme.jsonl", "jev-sonuc.jsonl", ".ruya-kosu"]))

    def test_previous_reply_window_never_starts_inside_a_mask(self):
        # The previous reply is cut to its tail after masking; the cut can drop the mask marker and keep
        # the value the core redactor left after it. The decision is made on the whole reply.
        tail = (" ve sonra devam ediyoruz, plan ayni kaliyor" * 10)[: 305 - len("[REDACTED] = " + AWS_VALUE)]
        reply = "Kaydettim, aws_secret: " + SECRETS["aws"] + tail.rstrip() + "x"
        write_rows(self.projects / KASA, "eeeeeeee5555", [
            row("user", "2026-02-02T10:00:00Z", "anahtari kaydeder misin"),
            row("assistant", "2026-02-02T10:01:00Z", reply),
            row("user", "2026-02-02T10:02:00Z", "Tamam, hep boyle yap.")])
        info = self.summary("--cevap-sinir", "400")
        shown = json.dumps(self.preview(info)[1])
        stub = Stub(self)
        self.send(info, stub.url)
        for text in (shown, stub.wire()):
            self.assertNotIn("EXAMPLEKEY", text)
            self.assertIn("hep boyle yap", text)  # the message itself still goes, with an empty previous reply

    def test_a_snapshot_from_an_older_filter_is_neither_previewed_nor_sent(self):
        # An older run cut its windows before masking, so a later scan cannot tell a cut-off value.
        info = self.summary()
        preview = Path(self.preview(info)[0]["onizleme"])
        marker = Path(info["yol"]).parent / ".ruya-kosu"
        old = json.loads(marker.read_text(encoding="utf-8"))
        old.pop("jev_suzgec")
        marker.write_text(json.dumps(old), encoding="utf-8")
        self.not_sent(info, Stub(self), "eski bir sürümle")
        preview.unlink()
        self.assertNotEqual(self.run_script("jev_onele.py", "--onizle", info["yol"], ok=False).returncode, 0)
        self.assertFalse(preview.exists())

    def test_a_snapshot_taken_without_the_full_core_filter_is_neither_previewed_nor_sent(self):
        # When the summary ran without the core redactor (engine not importable) or without the vault's
        # state (its own secret list), the windows were cut before the full filter ran. The engine being
        # back at send time cannot recover a value whose label the cut dropped.
        reply = "Kaydettim, " + SECRETS["aws"] + " ve sonra devam ediyoruz, plan ayni kaliyor" * 10
        reply = reply[: reply.index(AWS_VALUE) + 297]  # the 300-char window starts right after the label
        write_rows(self.projects / KASA, "ffffffff6666", [
            row("user", "2026-02-03T10:00:00Z", "anahtari kaydet"), row("assistant", "2026-02-03T10:01:00Z", reply),
            row("user", "2026-02-03T10:02:00Z", "tamam devam")])
        vault, _state = self.install()
        stub = Stub(self)
        for missing in ("beyin_v3_secrets.py", "beyin_v3.py"):  # no redactor; redactor but no vault state
            with self.subTest(missing=missing):
                module = vault / ".claude/scripts" / missing
                module.rename(module.with_name(missing + ".off"))
                try:
                    info = self.summary("--cevap-sinir", "400")
                finally:
                    module.with_name(missing + ".off").rename(module)
                self.assertIn("çekirdek sır filtresi olmadan", self.refused("jev_onele.py", "--onizle", info["yol"]))
                self.assertFalse((Path(info["yol"]).parent / "jev-onizleme.jsonl").exists())
                self.not_sent(info, stub, "çekirdek sır filtresi olmadan")
        # Control: the same transcript summarized with the full filter is sent, without the value.
        info = self.summary("--cevap-sinir", "400")
        self.preview(info)
        self.send(info, stub.url)
        self.assertTrue(stub.hits)
        self.assertNotIn("EXAMPLEKEY", stub.wire())

    # --- the vault engine folder serves only Beyin modules ---

    def test_a_stdlib_named_file_in_the_vault_engine_folder_never_runs(self):
        vault, _state = self.install(
            "difflib", "base64", "string", "struct", "socket", "ssl", "msvcrt", "fcntl", "_winapi")
        stub = Stub(self)
        # Every mirror the skill sync writes finds the same engine under the same rule.
        for mirror in (".agents", ".claude", ".kiro"):
            with self.subTest(mirror=mirror):
                self.scripts = vault / mirror / "skills/ruya"
                info = self.summary(process=True)
                self.preview(info, process=True)
                stub.hits.clear()
                self.send(info, stub.url, process=True)
                self.assertTrue(stub.hits)  # the engine was loaded and used
        self.assertEqual(sorted(p.name for p in self.base.glob("PWNED-*")), [])

    # --- kill switch ---

    def test_kill_switch_variable_stops_the_send(self):
        info = self.summary()
        self.preview(info)
        self.not_sent(info, Stub(self), "BEYIN_JEV_DISABLE", BEYIN_JEV_DISABLE="1")
        self.assertFalse((Path(info["yol"]).parent / "jev-sonuc.jsonl").exists())

    def test_kill_switch_file_and_secret_list_of_the_pinned_state_are_used(self):
        vault, state = self.install()
        (state / "secret-patterns.txt").write_text("OZEL-KASA-DEGERI-42\n", encoding="utf-8")
        write_session(self.projects / KASA, "cccccccc3333", "kendi degerim OZEL-KASA-DEGERI-42 burada")
        pin, disabled = vault / ".beyin-runtime.json", state / "jev.disabled"
        for bom in (False, True):  # Notepad and PowerShell save the pin with a BOM, which beyin.py accepts
            with self.subTest(bom=bom):
                stub, real = Stub(self), {"process": not bom}
                if bom:
                    pin.write_bytes(b"\xef\xbb\xbf" + pin.read_bytes())
                info = self.summary(**real)
                self.assertNotIn("OZEL-KASA-DEGERI-42", Path(info["yol"]).read_text(encoding="utf-8"))
                self.preview(info, **real)
                disabled.write_text("", encoding="utf-8")
                self.not_sent(info, stub, "jev.disabled", **real)
                disabled.unlink()
                self.send(info, stub.url, **real)
                self.assertTrue(stub.hits)
                self.assertNotIn("OZEL-KASA-DEGERI-42", stub.wire())
                self.assertEqual(list(vault.rglob("__pycache__")), [])  # the vault engine is loaded, not cached

    def test_kill_switch_stops_the_messages_still_waiting(self):
        _vault, state = self.install()
        write_session(self.projects / KASA, "eeeeeeee5555", *(f"Karar {i}: vana {i} değişecek." for i in range(40)))
        info = self.summary()
        self.preview(info)
        stub = Stub(self, before=lambda: (state / "jev.disabled").write_text("", encoding="utf-8"))
        report = json.loads(self.send(info, stub.url).stdout)
        # At most what the six workers already had on the way. The rest is reported as not scored.
        self.assertTrue(1 <= len(stub.hits) <= 6, len(stub.hits))
        self.assertEqual(report["hata"], report["mesaj"] - len(stub.hits))

    def test_a_runtime_pin_that_cannot_be_read_stops_the_send_instead_of_guessing_the_state(self):
        vault, state = self.install()
        pin = vault / ".beyin-runtime.json"
        good = pin.read_bytes()
        (state / "jev.disabled").write_text("", encoding="utf-8")  # set in the pinned state only
        stub = Stub(self)
        damaged = [("bozuk", b'{"state": '), ("buyuk", good + b" " * (64 * 1024)), ("utf8-degil", b'\xff{}')]
        if hasattr(os, "mkfifo"):
            damaged.append(("boru", None))
        for name, content in damaged:
            with self.subTest(name):
                pin.unlink()
                if content is None:
                    os.mkfifo(pin)  # never waited on
                else:
                    pin.write_bytes(content)
                info = self.summary()
                self.refused("jev_onele.py", "--onizle", info["yol"])
                self.not_sent(info, stub, "gönderim yapılmadı")  # the snapshot lacks the vault's own secret list too

    # --- endpoint and redirects ---

    def test_endpoint_outside_the_core_rule_is_refused(self):
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        host = stub.url.split("//", 1)[1]
        for base in ("http://kullanici@" + host, stub.url + "/?x=1", "ftp://" + host):
            result = self.send(info, base, "--yeniden", ok=False)
            self.assertNotEqual(result.returncode, 0, base)
            self.assertIn("TYPESAFE_BASE_URL", result.stderr, base)
        self.assertEqual(stub.hits, [])

    def test_localhost_endpoint_reaches_the_bridge_on_ipv4_loopback(self):
        # http://localhost is dialed as 127.0.0.1 without a lookup, so another listener on [::1]
        # with the same port number never gets the key.
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        port = stub.server.server_address[1]
        squatter = []
        if socket.has_ipv6:
            class V6(ThreadingHTTPServer):
                address_family = socket.AF_INET6

                def server_bind(self):
                    self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    super().server_bind()

            class Squat(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    squatter.append(self.headers.get("Authorization"))
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

                def log_message(self, *args):
                    pass
            try:
                server = V6(("::1", port), Squat)
            except OSError:
                pass
            else:
                threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
        self.send(info, "http://localhost:%d" % port)
        self.assertTrue(stub.hits)
        self.assertTrue(all(KEY in hit["auth"] for hit in stub.hits))
        self.assertEqual(squatter, [])

    def test_redirect_is_refused_and_the_key_stays_put(self):
        info = self.summary()
        self.preview(info)
        other = Stub(self)
        redirector = Stub(self, code=302, location=other.url.replace("127.0.0.1", "localhost") + "/topla")
        report = json.loads(self.send(info, redirector.url).stdout)
        self.assertTrue(redirector.hits)
        self.assertEqual(other.hits, [])
        self.assertEqual(report["hata"], report["mesaj"])


if __name__ == "__main__":
    unittest.main()
