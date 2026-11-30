"""extras/ruya is an optional pack. It reads one chosen project, keeps its temporary summary
visible and removable, and sends nothing to Jev that the user has not seen in a preview file."""
import importlib.util
import json
import os
from pathlib import Path
import re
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


def write_session(folder, session, text):
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "user", "timestamp": "2026-02-01T10:00:00Z", "message": {"content": text}},
            {"type": "assistant", "timestamp": "2026-02-01T10:01:00Z",
             "message": {"content": [{"type": "text", "text": "Tamam."}]}}]
    (folder / f"{session}.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def run(*args, env=None):
    return subprocess.run([sys.executable, "-I", *args], capture_output=True, text=True,
                          env=env or inherited_env(), timeout=60)


class RuyaPackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.projects = Path(self.tmp.name) / "projects"
        write_session(self.projects / "-home-u-kasa", "aaaaaaaa1111", "Bundan sonra kısa yaz.")
        write_session(self.projects / "-home-u-baska", "bbbbbbbb2222", "GIZLI-BASKA-PROJE")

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
        result = run(str(PACK / "ozet.py"), "--since", SINCE, "--projects-dir", str(self.projects))
        self.assertNotEqual(result.returncode, 0)
        for bad in ("*", "..", "-home-u-kasa/../-home-u-baska", "yok"):
            result = run(str(PACK / "ozet.py"), f"--proje={bad}", "--since", SINCE,
                         "--projects-dir", str(self.projects))
            self.assertNotEqual(result.returncode, 0, bad)

    def test_list_names_projects_without_reading_them(self):
        result = run(str(PACK / "ozet.py"), "--listele", "--projects-dir", str(self.projects))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p["proje"] for p in json.loads(result.stdout)], ["-home-u-baska", "-home-u-kasa"])
        self.assertNotIn("GIZLI", result.stdout)

    def test_summary_reads_one_project_and_cleans_up(self):
        result = run(str(PACK / "ozet.py"), "--proje=-home-u-kasa", "--since", SINCE,
                     "--projects-dir", str(self.projects))
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        path = Path(info["yol"])
        self.addCleanup(lambda: path.parent.exists() and __import__("shutil").rmtree(path.parent))
        self.assertEqual(info["oturum"], 1)
        text = path.read_text(encoding="utf-8")
        self.assertIn("Bundan sonra kısa yaz.", text)
        self.assertNotIn("GIZLI-BASKA-PROJE", text)
        self.assertIn("--temizle", text.splitlines()[1])
        self.assertTrue(path.parent.name.startswith("ruya-"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        stray = Path(self.tmp.name) / "ruya-ozet.md"; stray.write_text("x", encoding="utf-8")
        self.assertNotEqual(run(str(PACK / "ozet.py"), "--temizle", str(stray)).returncode, 0)
        self.assertTrue(stray.exists())
        cleaned = run(str(PACK / "ozet.py"), "--temizle", str(path))
        self.assertEqual(cleaned.returncode, 0, cleaned.stderr)
        self.assertFalse(path.parent.exists())

    def test_jev_preview_makes_no_call_and_send_uses_only_the_preview(self):
        preview = Path(self.tmp.name) / "onizleme.jsonl"
        env = inherited_env(); env.pop("TYPESAFE_API_KEY", None)
        result = run(str(PACK / "jev_onele.py"), "--onizle", str(preview), "--proje=-home-u-kasa",
                     "--since", SINCE, "--projects-dir", str(self.projects), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["gonderilen"], 0)
        rows = [json.loads(l) for l in preview.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["metin"] for r in rows], ["Bundan sonra kısa yaz."])

        # The user removes the only row: nothing may be sent.
        preview.write_text("", encoding="utf-8")
        jev = load("ruya_jev_onele", PACK / "jev_onele.py")
        args = mock.Mock(gonder=str(preview), out=str(Path(self.tmp.name) / "sonuc.jsonl"), esik=0.3)
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test"}), \
                mock.patch.object(jev.urllib.request, "urlopen") as urlopen, \
                mock.patch("builtins.print"):
            jev.gonder(args)
        urlopen.assert_not_called()

        # A row the user edited goes out exactly as written, and nothing else does.
        preview.write_text(json.dumps({"oturum": "aaaaaaaa", "ts": "2026-02-01T10:00",
                                       "metin": "ONAYLI METIN", "onceki": ""}) + "\n", encoding="utf-8")
        reply = mock.MagicMock()
        reply.__enter__.return_value.read.return_value = json.dumps(
            {"answers": {"kalici": {"noul": 0.9}}, "usage": {"input_tokens": 5}}).encode()
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "test"}), \
                mock.patch.object(jev.urllib.request, "urlopen", return_value=reply) as urlopen, \
                mock.patch("builtins.print"):
            jev.gonder(args)
        self.assertEqual(urlopen.call_count, 1)
        sent = json.loads(urlopen.call_args[0][0].data)
        self.assertEqual(sent["state"], {"previous_assistant_reply": "", "user_message": "ONAYLI METIN"})


if __name__ == "__main__":
    unittest.main()
