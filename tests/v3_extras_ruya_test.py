"""extras/ruya is an optional, standalone pack.

It reads one chosen project and nothing a link points to, removes only the temporary files its own
run created, tracks the last session it included per project, keeps earlier review notes on a
same-day rerun, sends nothing to Jev that the user has not seen, and writes no Python cache.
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
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/ruya"
SINCE = "2026-01-01T00:00+00:00"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module


def skills_module():
    return load("v3_skills_ruya", ROOT / "template/.claude/scripts/beyin_v3_skills.py")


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


def tree(root):
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*"))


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
                                text=True, env=env or inherited_env(), timeout=60)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def summary(self, project, *extra, ok=True):
        result = self.run_script("ozet.py", f"--proje={project}", "--ruya", str(self.ruya),
                                 "--projects-dir", str(self.projects), *extra, ok=ok)
        if not ok:
            return result
        info = json.loads(result.stdout)
        folder = Path(info["yol"]).parent
        self.addCleanup(lambda: folder.exists() and shutil.rmtree(folder))
        return info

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
        self.assertFalse((self.ruya / "durum.json").exists())  # giving up does not move the cursor

    # --- 3. per-project cursor and same-day rerun ---

    def test_two_projects_in_a_row_keep_separate_cursors(self):
        first = self.summary("-home-u-kasa", "--since", SINCE)
        self.run_script("ozet.py", "--kapat", first["yol"])
        second = self.summary("-home-u-baska", "--since", SINCE)
        self.assertEqual(second["oturum"], 1)
        self.assertIn("BASKA PROJE METNI", Path(second["yol"]).read_text(encoding="utf-8"))
        self.run_script("ozet.py", "--kapat", second["yol"])
        state = json.loads((self.ruya / "durum.json").read_text(encoding="utf-8"))["projeler"]
        self.assertEqual(state["-home-u-kasa"]["oturum"], "aaaaaaaa1111")
        self.assertEqual(state["-home-u-baska"]["oturum"], "bbbbbbbb2222")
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

    def test_same_day_rerun_keeps_the_earlier_note(self):
        first = self.summary("-home-u-kasa", "--since", SINCE)
        Path(first["not"]).write_text("ILK INCELEME", encoding="utf-8")
        self.run_script("ozet.py", "--kapat", first["yol"])
        second = self.summary("-home-u-kasa", "--since", SINCE)
        self.assertNotEqual(first["not"], second["not"])
        self.assertTrue(second["not"].endswith("-2.md"))
        self.assertEqual(Path(first["not"]).read_text(encoding="utf-8"), "ILK INCELEME")

    def test_giving_up_does_not_move_the_cursor_and_drops_only_an_untouched_note(self):
        info = self.summary("-home-u-kasa", "--since", SINCE)
        report = json.loads(self.run_script("ozet.py", "--temizle", info["yol"]).stdout)
        self.assertFalse((self.ruya / "durum.json").exists())
        self.assertEqual(report["inceleme_notu"]["durum"], "silindi, boştu")
        self.assertFalse(Path(info["not"]).exists())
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
        self.assertEqual(sorted(p.name for p in self.ruya.iterdir()), sorted([Path(first["not"]).name, "durum.json"]))

    # --- Jev: preview first, send only the preview ---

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
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test"}), \
                mock.patch.object(jev.urllib.request, "urlopen") as urlopen, mock.patch("builtins.print"):
            jev.gonder(args)
        urlopen.assert_not_called()

        preview.write_text(json.dumps({"oturum": "aaaaaaaa", "ts": "2026-02-01T10:00",
                                       "metin": "ONAYLI METIN", "onceki": ""}) + "\n", encoding="utf-8")
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.return_value = json.dumps(
            {"answers": {"kalici": {"noul": 0.9}}, "usage": {"input_tokens": 5}}).encode()
        args.yeniden = True
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test"}), \
                mock.patch.object(jev.urllib.request, "urlopen", return_value=reply) as urlopen, \
                mock.patch("builtins.print"):
            jev.gonder(args)
        self.assertEqual(urlopen.call_count, 1)
        sent = json.loads(urlopen.call_args[0][0].data)
        self.assertEqual(sent["state"], {"previous_assistant_reply": "", "user_message": "ONAYLI METIN"})
        report = json.loads(self.run_script("ozet.py", "--kapat", info["yol"]).stdout)
        self.assertEqual(sorted(report["silinen"]),
                         sorted(["ruya-ozet.md", "jev-onizleme.jsonl", "jev-sonuc.jsonl", ".ruya-kosu"]))

    # --- side effects in an installed vault ---

    def test_installed_run_changes_only_the_note_and_cursor(self):
        vault = self.base / "deneme-kasa"; vault.mkdir(); vault = vault.resolve()
        state = self.base / "state"; state.mkdir()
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
        note = str(Path(info["not"]).relative_to(vault))
        self.assertEqual(added, sorted(["📥 000-Inbox", "📥 000-Inbox/Ruya", note, "📥 000-Inbox/Ruya/durum.json"]))
        self.assertEqual(set(before) - set(tree(vault)), set())
        self.assertFalse(Path(info["yol"]).parent.exists())


if __name__ == "__main__":
    unittest.main()
