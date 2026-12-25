"""extras/ruya is an optional, standalone pack.

It reads one chosen project and nothing a link points to, removes only the temporary files its own
run created, tracks the last session it included in a separate file per project (written through a
private temporary file, so files with lookalike names keep their bytes and two closes at once keep
both cursors), keeps earlier review notes on a same-day rerun, preserves notes on cancellation, sends nothing to Jev that the user has not seen, and writes no
Python cache.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/ruya"
SINCE = "2026-01-01T00:00+00:00"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    # Keep the source pack free of __pycache__; the Rüya upgrade compares it file by file.
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def skills_module():
    return load("v3_skills_ruya", ROOT / "template/.claude/scripts/beyin_v3_skills.py")


def vault_engine(vault, state):
    """The engine a real install puts next to the pack, with the vault's state pinned to `state`.

    The Jev snapshot is taken only with the vault's core filter; without it preview and send refuse.
    """
    shutil.copytree(ROOT / "template/.claude/scripts", Path(vault) / ".claude/scripts",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (Path(vault) / ".beyin-runtime.json").write_text(json.dumps({"state": str(Path(state).resolve())}),
                                                     encoding="utf-8")


def links_supported():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / "a", Path(tmp) / "b")
            return True
        except (OSError, NotImplementedError):
            return False


LINKS = links_supported()


def write_session(folder, session, *texts, day="2026-02-01", hour=10):
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, text in enumerate(texts):
        rows.append({"type": "user", "timestamp": f"{day}T{hour:02d}:{i:02d}:00Z", "message": {"content": text}})
        rows.append({"type": "assistant", "timestamp": f"{day}T{hour:02d}:{i:02d}:30Z",
                     "message": {"content": [{"type": "text", "text": "Tamam."}]}})
    with (folder / f"{session}.jsonl").open("a", encoding="utf-8") as out:
        out.write("".join(json.dumps(r) + "\n" for r in rows))


def cursors(ruya):
    folder = Path(ruya) / "durum"
    if not folder.exists():
        return {}
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json") if not p.name.startswith(".")]
    return {r["proje"]: r["oturum"] for r in rows}


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*"))


class RuyaPackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.projects = self.base / "projects"
        self.ruya = self.base / "vault" / "Ruya"
        self.scripts = PACK
        write_session(self.projects / "-home-u-kasa", "aaaaaaaa1111", "Bundan sonra kısa yaz.")
        write_session(self.projects / "-home-u-baska", "bbbbbbbb2222", "BASKA PROJE METNI")

    def run_script(self, name, *args, env=None, ok=True):
        result = subprocess.run([sys.executable, "-I", str(self.scripts / name), *args], capture_output=True,
                                text=True, encoding="utf-8", env=env or inherited_env(), timeout=60)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def summary(self, project, *extra, ok=True, env=None):
        result = self.run_script("ozet.py", f"--proje={project}", "--ruya", str(self.ruya),
                                 "--projects-dir", str(self.projects), *extra, ok=ok, env=env)
        if not ok:
            return result
        info = json.loads(result.stdout)
        folder = Path(info["yol"]).parent
        self.addCleanup(lambda: folder.exists() and shutil.rmtree(folder))
        return info

    @unittest.skipUnless(hasattr(time, "tzset"), "TZ selects the process zone on POSIX only")
    def test_message_times_are_the_readers_local_time(self):
        write_session(self.projects / "-home-u-kasa", "cccccccc3333", "Gece sorusu.", day="2026-12-31", hour=22)
        info = self.summary("-home-u-kasa", "--since", SINCE, "--cevap-sinir", "100", env=inherited_env(TZ="Etc/GMT-3"))
        text = Path(info["yol"]).read_text(encoding="utf-8")
        self.assertIn("[2027-01-01T01:00] KULLANICI: Gece sorusu.", text)
        self.assertIn("[2027-01-01T01:00] ASISTAN: Tamam.", text)
        # A report's citations are matched with these rows, so they carry the same time.
        self.assertIn("2027-01-01T01:00", [row["ts"] for row in json.loads(
            Path(info["yol"]).with_name(".ruya-kosu").read_text(encoding="utf-8"))["jev_kayitlari"]])

    # --- broken files ---

    def refused(self, name, *args):
        result = self.run_script(name, *args, ok=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("GIZLI-METIN", result.stderr)
        return result.stderr

    def test_a_broken_trace_or_run_marker_is_named_not_a_traceback(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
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
        self.run_script("ozet.py", "--kapat", info["yol"])
        trace = next((self.ruya / "durum").glob("*.json"))
        for change, reason in ((None, "çok derin iç içe"), ({"schema": 99}, "daha yeni bir Rüya sürümünden"),
                               ({"zaman": "GIZLI-METIN"}, "biçimi bozuk")):
            value = json.loads(trace.read_text(encoding="utf-8")) if change else None
            before = trace.read_text(encoding="utf-8")
            trace.write_text(json.dumps({**value, **change}) if change else deep, encoding="utf-8")
            error = self.refused("ozet.py", "--proje=-home-u-kasa", "--ruya", str(self.ruya),
                                 "--projects-dir", str(self.projects))
            self.assertIn(str(trace), error)
            self.assertIn(reason, error)
            trace.write_text(before, encoding="utf-8")

    def test_a_transcript_row_that_cannot_be_placed_stops_the_summary_by_line(self):
        path = self.projects / "-home-u-kasa" / "aaaaaaaa1111.jsonl"
        good = path.read_text(encoding="utf-8") + "{bozuk\n"  # a half-written line is still skipped
        number = len(good.splitlines()) + 1
        row = lambda stamp, content="GIZLI-METIN": json.dumps(
            {"type": "user", "timestamp": stamp, "message": {"content": content}})
        for line in (row(5), row("dün"), row("2026-02-01T10:00:00"), '["GIZLI-METIN"]',
                     row("2026-02-01T10:00:00Z", [{"type": "text", "text": 7}]),
                     '{"a":' * 100_000 + "1" + "}" * 100_000):
            with self.subTest(line=line[:60]):
                path.write_text(good + line + "\n", encoding="utf-8")
                error = self.refused("ozet.py", "--proje=-home-u-kasa", "--ruya", str(self.ruya),
                                     "--projects-dir", str(self.projects), "--since", SINCE)
                self.assertIn(f"{path} dökümünün {number}. satırı", error)
        path.write_text(good, encoding="utf-8")
        text = Path(self.summary("-home-u-kasa", "--since", SINCE)["yol"]).read_text(encoding="utf-8")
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
        self.assertIn(f"{report} UTF-8 değil", self.refused("jev_onele.py", "--olc", str(rows), "--rapor", str(report)))
        if links_supported():  # a link is read here, so it is never the reason
            link = self.base / "bag.md"
            link.symlink_to(report)
            self.assertIn(f"{link} UTF-8 değil", self.refused("jev_onele.py", "--olc", str(rows), "--rapor", str(link)))

    # --- import and project choice ---

    def test_pack_imports_as_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"; vault.mkdir()
            state = Path(tmp) / "state"; state.mkdir()
            result = skills_module().import_skill(vault, state, PACK, mode="copy")
            self.assertEqual(result["conflicts"], [])
            for side in (".agents", ".claude"):
                self.assertTrue((vault / side / "skills/ruya/SKILL.md").is_file(), side)
        front = re.match(r"---\n(.*?)\n---\n", (PACK / "SKILL.md").read_text(encoding="utf-8"), re.S)
        self.assertIn("name: ruya", front.group(1).splitlines())

    def test_summary_needs_an_explicit_project(self):
        self.assertNotEqual(self.run_script("ozet.py", "--ruya", str(self.ruya), "--projects-dir",
                                            str(self.projects), ok=False).returncode, 0)
        for bad in ("*", "..", "-home-u-kasa/../-home-u-baska", "yok"):
            self.assertNotEqual(self.summary(bad, "--since", SINCE, ok=False).returncode, 0, bad)
        self.assertFalse(self.ruya.exists())

    def test_list_names_projects_without_reading_them(self):
        result = self.run_script("ozet.py", "--listele", "--projects-dir", str(self.projects))
        self.assertEqual([p["proje"] for p in json.loads(result.stdout)], ["-home-u-baska", "-home-u-kasa"])
        self.assertNotIn("BASKA", result.stdout)

    def test_list_skips_reparse_point_project_folders(self):
        ozet = load("ruya_ozet_reparse", PACK / "ozet.py")
        target = self.projects / "-home-u-baska"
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
        self.assertEqual([p["proje"] for p in listed], ["-home-u-kasa"])

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction testi")
    def test_windows_junction_project_folder_is_skipped_in_list_and_refused(self):
        junction = self.projects / "-home-u-junction"
        created = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(self.projects / "-home-u-baska")],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(created.returncode, 0, created.stderr or created.stdout)
        self.addCleanup(lambda: junction.exists() and os.rmdir(junction))
        listed = json.loads(self.run_script("ozet.py", "--listele", "--projects-dir", str(self.projects)).stdout)
        self.assertNotIn("-home-u-junction", [p["proje"] for p in listed])
        refused = self.summary("-home-u-junction", "--since", SINCE, ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("bağlantı", refused.stderr)

    # --- 1. links cannot widen the scope ---

    @unittest.skipUnless(LINKS, "symlinks need extra rights on this system")
    def test_linked_project_folder_is_refused(self):
        os.symlink(self.projects / "-home-u-baska", self.projects / "-home-u-link", target_is_directory=True)
        result = self.summary("-home-u-link", "--since", SINCE, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bağlantı", result.stderr)
        listed = json.loads(self.run_script("ozet.py", "--listele", "--projects-dir", str(self.projects)).stdout)
        self.assertNotIn("-home-u-link", [p["proje"] for p in listed])

    @unittest.skipUnless(LINKS, "symlinks need extra rights on this system")
    def test_linked_transcript_is_skipped_in_summary_and_jev_preview(self):
        outside = self.base / "outside"; write_session(outside, "cccccccc3333", "DISARIDAKI METIN")
        os.symlink(outside / "cccccccc3333.jsonl", self.projects / "-home-u-kasa" / "cccccccc3333.jsonl")
        info = self.summary("-home-u-kasa", "--since", SINCE)
        self.assertEqual((info["oturum"], info["atlanan_baglanti"]), (1, 1))
        self.assertNotIn("DISARIDAKI", Path(info["yol"]).read_text(encoding="utf-8"))
        env = inherited_env(); env.pop("TYPESAFE_API_KEY", None)
        preview = json.loads(self.run_script("jev_onele.py", "--onizle", info["yol"], env=env).stdout)
        self.assertEqual((preview["istek"], preview["atlanan_baglanti"]), (1, 1))
        self.assertNotIn("DISARIDAKI", Path(preview["onizleme"]).read_text(encoding="utf-8"))

    # --- 2. cleanup removes only this run's files ---

    def test_close_keeps_an_unrelated_file_and_reports_it(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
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
        stray = self.base / "ruya-elle"; stray.mkdir()
        (stray / "ruya-ozet.md").write_text("x", encoding="utf-8")
        result = self.run_script("ozet.py", "--temizle", str(stray / "ruya-ozet.md"), ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((stray / "ruya-ozet.md").exists())

    def test_cleanup_does_not_depend_on_the_temp_dir_setting(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
        env = inherited_env(TMPDIR=str(self.base), TEMP=str(self.base), TMP=str(self.base))
        report = json.loads(self.run_script("ozet.py", "--temizle", info["yol"], env=env).stdout)
        self.assertTrue(report["klasor_silindi"])
        self.assertEqual(cursors(self.ruya), {})  # giving up does not move the cursor

    # --- 3. per-project cursor and same-day rerun ---

    def test_two_projects_in_a_row_keep_separate_cursors(self):
        first = self.summary("-home-u-kasa", "--since", SINCE)
        self.run_script("ozet.py", "--kapat", first["yol"])
        second = self.summary("-home-u-baska", "--since", SINCE)
        self.assertEqual(second["oturum"], 1)
        self.assertIn("BASKA PROJE METNI", Path(second["yol"]).read_text(encoding="utf-8"))
        self.run_script("ozet.py", "--kapat", second["yol"])
        self.assertEqual(cursors(self.ruya), {"-home-u-kasa": "aaaaaaaa1111", "-home-u-baska": "bbbbbbbb2222"})
        # Without --since each project starts from its own cursor: nothing new in either.
        for project in ("-home-u-kasa", "-home-u-baska"):
            again = self.summary(project)
            self.assertEqual((again["kaynak"], again["oturum"]), ("iz", 0), project)
            self.run_script("ozet.py", "--temizle", again["yol"])

    def test_cursor_takes_only_messages_after_the_last_included_session(self):
        first = self.summary("-home-u-kasa", "--since", SINCE)
        self.run_script("ozet.py", "--kapat", first["yol"])
        write_session(self.projects / "-home-u-kasa", "aaaaaaaa1111", "YENI MESAJ", hour=11)
        nxt = self.summary("-home-u-kasa")
        text = Path(nxt["yol"]).read_text(encoding="utf-8")
        self.assertIn("YENI MESAJ", text)
        self.assertNotIn("Bundan sonra kısa yaz.", text)

    def test_hyphenated_names_are_not_masked_as_a_key(self):
        key = "sk-" + "a1B2" * 4
        write_session(self.projects / "-home-u-kasa", "aaaaaaaa1111", "task-management-dashboard.md ve disk-temizligi-nasil-yapilir",
                      f"anahtar {key} ve ad_{key} ve satır\\n{key}ABCD", hour=11)
        text = Path(self.summary("-home-u-kasa", "--since", SINCE)["yol"]).read_text(encoding="utf-8")
        self.assertIn("task-management-dashboard.md ve disk-temizligi-nasil-yapilir", text)
        self.assertIn("anahtar ", text)
        self.assertNotIn(key, text)

    def test_late_assistant_reply_kept_only_in_a_real_user_session(self):
        folder = self.projects / "-home-u-kasa"
        original = folder / "aaaaaaaa1111.jsonl"
        # Close the first run while the user is still waiting for a reply.
        first_line = original.read_text(encoding="utf-8").splitlines()[0]
        original.write_text(first_line + "\n", encoding="utf-8")
        first = self.summary("-home-u-kasa", "--since", SINCE)
        self.run_script("ozet.py", "--kapat", first["yol"])
        for path, text in ((original, "Late completion"), (folder / "agent-only.jsonl", "Agent-only completion")):
            with path.open("a", encoding="utf-8") as stream:
                row = {"type": "assistant", "timestamp": "2026-02-01T11:00:00Z", "message": {"content": text}}
                stream.write(json.dumps(row) + "\n")
        second = self.summary("-home-u-kasa")
        text = Path(second["yol"]).read_text(encoding="utf-8")
        self.assertEqual(second["oturum"], 1)
        self.assertIn("Late completion", text)
        self.assertNotIn("Agent-only completion", text)
        self.assertNotIn("Bundan sonra kısa yaz.", text)
        self.run_script("ozet.py", "--kapat", second["yol"])
        self.assertEqual(self.summary("-home-u-kasa")["oturum"], 0)

    def test_same_day_rerun_keeps_the_earlier_note(self):
        first = self.summary("-home-u-kasa", "--since", SINCE)
        Path(first["not"]).write_text("ILK INCELEME", encoding="utf-8")
        self.run_script("ozet.py", "--kapat", first["yol"])
        second = self.summary("-home-u-kasa", "--since", SINCE)
        self.assertNotEqual(first["not"], second["not"])
        self.assertTrue(second["not"].endswith("-2.md"))
        self.assertEqual(Path(first["not"]).read_text(encoding="utf-8"), "ILK INCELEME")

    def test_giving_up_does_not_move_the_cursor_and_keeps_the_note(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
        report = json.loads(self.run_script("ozet.py", "--temizle", info["yol"]).stdout)
        self.assertEqual(cursors(self.ruya), {})
        self.assertEqual(report["inceleme_notu"]["durum"], "korundu")
        self.assertTrue(Path(info["not"]).exists())
        written = self.summary("-home-u-kasa", "--since", SINCE)
        Path(written["not"]).write_text("AJAN YAZDI", encoding="utf-8")
        report = json.loads(self.run_script("ozet.py", "--temizle", written["yol"]).stdout)
        self.assertEqual(Path(written["not"]).read_text(encoding="utf-8"), "AJAN YAZDI")
        self.assertIn("korundu", report["inceleme_notu"]["durum"])

    def test_run_without_new_sessions_opens_no_note(self):
        first = self.summary("-home-u-kasa", "--since", SINCE)
        self.run_script("ozet.py", "--kapat", first["yol"])
        empty = self.summary("-home-u-kasa")
        self.assertEqual((empty["oturum"], empty["not"]), (0, None))
        self.run_script("ozet.py", "--kapat", empty["yol"])
        self.assertEqual(sorted(p.name for p in self.ruya.iterdir()), sorted([Path(first["not"]).name, "durum"]))


    # --- second review: files that already exist, concurrent closes, note identity ---

    def test_close_keeps_the_bytes_of_files_with_the_old_and_lookalike_names(self):
        self.ruya.mkdir(parents=True)
        (self.ruya / "durum").mkdir()
        own = {self.ruya / "durum.json.yeni": b"KULLANICI 1\x00\xff", self.ruya / "durum.json": b"KULLANICI 2",
               self.ruya / "durum" / ".ruya-elle.json": b"KULLANICI 3"}
        for path, data in own.items():
            path.write_bytes(data)
        info = self.summary("-home-u-kasa", "--since", SINCE)
        self.run_script("ozet.py", "--kapat", info["yol"])
        for path, data in own.items():
            self.assertEqual(path.read_bytes(), data, path.name)
        self.assertEqual(cursors(self.ruya)["-home-u-kasa"], "aaaaaaaa1111")

    def test_older_run_closing_last_preserves_newer_cursor(self):
        project = "-home-u-kasa"
        older = self.summary(project, "--since", SINCE)
        write_session(self.projects / project, "new-session", "Yeni mesaj", hour=12)
        newer = self.summary(project, "--since", SINCE)
        for run in (newer, older):
            self.run_script("ozet.py", "--kapat", run["yol"])
        self.assertEqual(cursors(self.ruya), {project: "new-session"})

    def test_two_closes_at_the_same_time_keep_both_cursors(self):
        for _ in range(3):
            shutil.rmtree(self.ruya, ignore_errors=True)
            runs = [self.summary(project, "--since", SINCE) for project in ("-home-u-kasa", "-home-u-baska")]
            procs = [subprocess.Popen([sys.executable, "-I", str(self.scripts / "ozet.py"), "--kapat", r["yol"]],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=inherited_env())
                     for r in runs]
            for proc in procs:
                _, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(cursors(self.ruya), {"-home-u-kasa": "aaaaaaaa1111", "-home-u-baska": "bbbbbbbb2222"})

    def test_long_project_names_with_the_same_ending_keep_separate_cursors(self):
        tail = "-ortak-" + "x" * 70
        first, second = "-a" + tail, "-b" + tail
        write_session(self.projects / first, "dddddddd4444", "BIRINCI")
        write_session(self.projects / second, "eeeeeeee5555", "IKINCI")
        for project in (first, second):
            self.run_script("ozet.py", "--kapat", self.summary(project, "--since", SINCE)["yol"])
        self.assertEqual(cursors(self.ruya), {first: "dddddddd4444", second: "eeeeeeee5555"})

    def test_giving_up_keeps_a_note_that_was_replaced_with_the_same_text(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
        note = Path(info["not"])
        text = note.read_bytes()
        note.unlink(); note.write_bytes(text)  # same bytes, a different file
        report = json.loads(self.run_script("ozet.py", "--temizle", info["yol"]).stdout)
        self.assertIn("korundu", report["inceleme_notu"]["durum"])
        self.assertEqual(note.read_bytes(), text)

    def test_a_marker_copied_to_another_folder_removes_nothing(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
        source = Path(info["yol"]).parent
        copy = self.base / "ruya-kopya"; shutil.copytree(source, copy)
        result = self.run_script("ozet.py", "--temizle", str(copy / "ruya-ozet.md"), ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sorted(p.name for p in copy.iterdir()), sorted(p.name for p in source.iterdir()))
        self.assertTrue(Path(info["not"]).exists())

    @unittest.skipUnless(LINKS, "symlinks need extra rights on this system")
    def test_linked_ruya_folder_is_refused(self):
        elsewhere = self.base / "baska-yer"; elsewhere.mkdir()
        self.ruya.parent.mkdir(parents=True)
        os.symlink(elsewhere, self.ruya, target_is_directory=True)
        result = self.summary("-home-u-kasa", "--since", SINCE, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(elsewhere.iterdir()), [])

    # --- Jev: preview first, send only the preview ---

    def test_jev_preview_uses_only_the_saved_summary_snapshot(self):
        info = self.summary("-home-u-kasa", "--since", SINCE, "--mesaj-sinir", "6", "--cevap-sinir", "0")
        project = self.projects / "-home-u-kasa"
        write_session(project, "aaaaaaaa1111", "Sonradan eklendi", hour=12)
        write_session(project, "new-backdated-session", "Önceki tarihle eklendi", hour=9)
        preview = json.loads(self.run_script("jev_onele.py", "--onizle", info["yol"]).stdout)
        rows = [json.loads(line) for line in Path(preview["onizleme"]).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["metin"], r["onceki"]) for r in rows], [("Bundan", "")])

    def test_jev_preview_sends_only_text_visible_in_the_summary(self):
        reply_ok = "BAS-" + ("a" * 260) + "-ORTA-" + ("b" * 260) + "-SON"
        user_long = "KULLANICI-BAS-" + ("u" * 700) + "-700SONRASI-" + ("v" * 900) + "-1600SON"
        reply_secret = "Kaydettim, sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc " + ("c" * 350) + "-GIZLI-SON"
        rows = [
            {"type": "user", "timestamp": "2026-02-02T10:00:00Z", "message": {"content": "Ilk soru"}},
            {"type": "assistant", "timestamp": "2026-02-02T10:00:30Z",
             "message": {"content": [{"type": "text", "text": reply_ok}]}},
            {"type": "user", "timestamp": "2026-02-02T10:01:00Z", "message": {"content": user_long}},
            {"type": "assistant", "timestamp": "2026-02-02T10:01:30Z",
             "message": {"content": [{"type": "text", "text": reply_secret}]}},
            {"type": "user", "timestamp": "2026-02-02T10:02:00Z", "message": {"content": "Tamam, kural bu olsun."}},
        ]
        (self.projects / "-home-u-kasa" / "zzzzzzzz9999.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

        # (extra arguments, message sent, previous reply sent): never more than the summary shows, at
        # most 1500 characters of a message and the last 300 of the visible reply; --cevap-sinir 0 sends none.
        cases = (((), user_long[:600], reply_ok[:200]),
                 (("--cevap-sinir", "0"), user_long[:600], ""),
                 (("--mesaj-sinir", "2000", "--cevap-sinir", "1000"), user_long[:1500], reply_ok[-300:]))
        for extra, metin, onceki in cases:
            with self.subTest(extra=extra):
                info = self.summary("-home-u-kasa", "--since", "2026-02-02T00:00+00:00", *extra)
                summary_text = Path(info["yol"]).read_text(encoding="utf-8")
                preview = json.loads(self.run_script("jev_onele.py", "--onizle", info["yol"]).stdout)
                jev_rows = [json.loads(line) for line in Path(preview["onizleme"]).read_text(encoding="utf-8").splitlines()]
                self.assertEqual([(r["metin"], r["onceki"]) for r in jev_rows],
                                 [("Ilk soru", ""), (metin, onceki), ("Tamam, kural bu olsun.", "")])
                for r in jev_rows:
                    self.assertIn(r["metin"], summary_text)
                    self.assertIn(r["onceki"], summary_text)

    def test_jev_preview_makes_no_call_and_send_uses_only_the_preview(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
        env = inherited_env(); env.pop("TYPESAFE_API_KEY", None)
        preview = Path(json.loads(self.run_script("jev_onele.py", "--onizle", info["yol"], env=env).stdout)["onizleme"])
        self.assertEqual(preview.parent, Path(info["yol"]).parent)
        rows = [json.loads(l) for l in preview.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["metin"] for r in rows], ["Bundan sonra kısa yaz."])

        jev = load("ruya_jev_onele", PACK / "jev_onele.py")
        args = mock.Mock(gonder=info["yol"], yeniden=False, esik=0.3)
        preview.write_text("", encoding="utf-8")  # the user removes the only row
        # The send goes through the core Jev client's opener (redirects refused), not urlopen.
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test"}), \
                mock.patch.object(jev.urllib.request, "build_opener") as build, mock.patch("builtins.print"):
            jev.gonder(args)
        build.return_value.open.assert_not_called()

        preview.write_text(json.dumps({"oturum": "aaaaaaaa", "ts": "2026-02-01T10:00",
                                       "metin": "ONAYLI METIN", "onceki": ""}) + "\n", encoding="utf-8")
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.return_value = json.dumps(
            {"answers": {"kalici": {"noul": 0.9}}, "usage": {"input_tokens": 5}}).encode()
        args.yeniden = True
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test"}), \
                mock.patch.object(jev.urllib.request, "build_opener") as build, \
                mock.patch("builtins.print"):
            build.return_value.open.return_value = reply
            jev.gonder(args)
        urlopen = build.return_value.open
        self.assertEqual(urlopen.call_count, 1)
        sent = json.loads(urlopen.call_args[0][0].data)
        self.assertEqual(sent["state"], {"previous_assistant_reply": "", "user_message": "ONAYLI METIN"})
        report = json.loads(self.run_script("ozet.py", "--kapat", info["yol"]).stdout)
        self.assertEqual(sorted(report["silinen"]),
                         sorted(["ruya-ozet.md", "jev-onizleme.jsonl", "jev-sonuc.jsonl", ".ruya-kosu"]))

    # --- side effects in an installed vault ---

    def test_installed_commands_with_cp1252_pipes(self):
        vault = self.base / "Kasa 📥"; vault.mkdir()
        state = self.base / "state"; state.mkdir()
        vault_engine(vault, state)
        skills_module().import_skill(vault, state, PACK, mode="copy")
        scripts = vault / ".agents/skills/ruya"
        project = "-çalışma-📥"
        write_session(self.projects / project, "oturum", "Türkçe örnek")
        # -I ignores PYTHONIOENCODING. Set the original streams explicitly to
        # exercise the same code-page fallback on every CI platform.
        bootstrap = ("import sys, runpy; sys.stdout.reconfigure(encoding='cp1252'); "
                     "sys.stderr.reconfigure(encoding='cp1252'); sys.argv=sys.argv[1:]; "
                     "runpy.run_path(sys.argv[0], run_name='__main__')")
        def run(script, *args):
            return subprocess.run([sys.executable, "-I", "-c", bootstrap, str(scripts / script), *args],
                                  env=inherited_env(), capture_output=True, timeout=60)
        ruya = vault / "📥 000-Inbox/Ruya"
        result = run("ozet.py", f"--proje={project}", "--projects-dir", str(self.projects),
                     "--ruya", str(ruya), "--since", SINCE)
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout.decode("utf-8"))
        self.addCleanup(shutil.rmtree, Path(summary["yol"]).parent, True)
        self.assertEqual(summary["proje"], project)
        preview = run("jev_onele.py", "--onizle", summary["yol"])
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(json.loads(preview.stdout.decode("utf-8"))["istek"], 1)
        duplicate = run("jev_onele.py", "--onizle", summary["yol"])
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("Önizleme zaten var", duplicate.stderr.decode("utf-8"))
        closed = run("ozet.py", "--kapat", summary["yol"])
        self.assertEqual(closed.returncode, 0, closed.stderr)
        self.assertTrue(json.loads(closed.stdout.decode("utf-8"))["klasor_silindi"])

    def test_installed_run_changes_only_the_note_and_cursor(self):
        vault = self.base / "deneme-kasa"; vault.mkdir(); vault = vault.resolve()
        state = self.base / "state"; state.mkdir()
        vault_engine(vault, state)
        skills_module().import_skill(vault, state, PACK, mode="copy")
        self.scripts = vault / ".agents/skills/ruya"
        self.ruya = vault / "📥 000-Inbox" / "Ruya"
        before = tree(vault)
        env = inherited_env(); env.pop("PYTHONDONTWRITEBYTECODE", None); env.pop("TYPESAFE_API_KEY", None)
        info = json.loads(self.run_script("ozet.py", "--proje=-home-u-kasa", "--ruya", str(self.ruya),
                                          "--projects-dir", str(self.projects), "--since", SINCE, env=env).stdout)
        self.run_script("jev_onele.py", "--onizle", info["yol"], env=env)
        self.run_script("ozet.py", "--kapat", info["yol"], env=env)
        added = sorted(set(tree(vault)) - set(before))
        note = Path(info["not"]).relative_to(vault).as_posix()
        cursor = [p for p in added if p.startswith("📥 000-Inbox/Ruya/durum/")]
        self.assertEqual(sorted(Path(p).suffix for p in cursor), [".json", ".lock"], added)
        self.assertEqual(added, sorted(["📥 000-Inbox", "📥 000-Inbox/Ruya", note, "📥 000-Inbox/Ruya/durum"] + cursor))
        self.assertEqual(set(before) - set(tree(vault)), set())
        self.assertFalse(Path(info["yol"]).parent.exists())

    def test_bom_cursor_and_run_marker_are_accepted(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
        marker = Path(info["yol"]).parent / ".ruya-kosu"
        marker.write_bytes(b"\xef\xbb\xbf" + marker.read_bytes())
        closed = self.run_script("ozet.py", "--kapat", info["yol"])
        self.assertTrue(json.loads(closed.stdout)["klasor_silindi"])
        cursor = next((self.ruya / "durum").glob("*.json"))
        cursor.write_bytes(b"\xef\xbb\xbf" + cursor.read_bytes())
        rerun = self.summary("-home-u-kasa")
        self.assertEqual(rerun["kaynak"], "iz")
        self.run_script("ozet.py", "--temizle", rerun["yol"])


if __name__ == "__main__":
    unittest.main()
