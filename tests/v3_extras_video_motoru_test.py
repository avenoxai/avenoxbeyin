import importlib.util
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile
from unittest.mock import patch
import unittest

from v3_package_helpers import ROOT, inherited_env

PACK = ROOT / "extras/video-motoru"
NOTEBOOK = ("Marka.md", "Dersler.md", "Sahne-Envanteri.md", "Araclar.md", "Acik-Isler.md",
            "Referanslar.md", "Kutuphane.md")
GUIDES = ("KURULUM.md", "REFERANS.md", "KUTUPHANE.md", "REPO.md")

def links_supported():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / "a", Path(tmp) / "b")
            return True
        except (OSError, NotImplementedError):
            return False

def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(module)
    return module

def check_pipe(test, script, code, *args, error=False, **options):
    env = inherited_env(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="0", PYTHONIOENCODING="cp1252", **options)
    done = subprocess.run([sys.executable, str(script), *map(str, args)], env=env, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=60)
    test.assertEqual(done.returncode, code, done.stderr)
    test.assertRegex((done.stderr if error else done.stdout).decode("utf-8"), "[çğıİöşüÖ]")

def broken_json(test, path, check, *extra):
    """Every reader must identify the bad file without echoing or overwriting its contents."""
    cases = (b"", b'{"a": 1,\n"gizli-metin', '{"a":"gizli-metin ş"}'.encode("cp1254"),
             b'{"a":' * 60000 + b'1' + b'}' * 60000, *extra, None)
    for data in cases:
        with test.subTest(path=path.name, data=data and data[:40]):
            path.mkdir() if data is None else path.write_bytes(data)
            try:
                error = check()
                test.assertIn(str(path), error)
                test.assertNotIn("gizli-metin", error)
                if data is not None:
                    test.assertEqual(path.read_bytes(), data)
            finally:
                path.rmdir() if data is None else path.unlink()

class PackTest(unittest.TestCase):
    def test_optional_packs_install_their_tools_and_examples(self):
        skills = load_module("skills", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
        expected = {
            "video-motoru": [*GUIDES, *("sablonlar/" + n for n in (*NOTEBOOK, "KURGU-NOTU.md"))],
            "threejs-motoru": "arac/kontrol.py arac/sunucu.py arac/bak.mjs sablon/index.html sablon/motor.js sablon/package.json".split(),
            "kulak-goz": ["kulak_goz.py", "SINIRLAR.md"],
            "kapak-uretimi": ["uret.py", "ornek/temel.txt", "ornek/acilar.txt", "ornek/jobs.jsonl"],
        }
        for name, files in expected.items():
            with self.subTest(pack=name), tempfile.TemporaryDirectory() as tmp:
                pack = ROOT / "extras" / name
                vault, state = Path(tmp) / "vault", Path(tmp) / "state"
                vault.mkdir()
                state.mkdir()
                self.assertEqual(skills.import_skill(vault, state, pack, mode="copy")["conflicts"], [])
                self.assertIn("name: " + name, (pack / "SKILL.md").read_text(encoding="utf-8").split("---")[1].splitlines())
                for side in (".agents", ".claude"):
                    target = vault / side / "skills" / name
                    for file in ["SKILL.md", *files]:
                        self.assertEqual((target / file).read_bytes(), (pack / file).read_bytes(), file)
                for path in pack.rglob("*"):
                    if path.suffix in {".py", ".md", ".json", ".html", ".mjs", ".js", ".txt", ".jsonl"}:
                        text = path.read_text(encoding="utf-8")
                        self.assertNotRegex(text, r"(?i)/Users/|s[k]-|avenox(?!beyin)|\btaha\b|limon")
                        if path.suffix == ".md":
                            for link in re.findall(r"\]\((?!https?://)([^)#]+)", re.sub(r"\x60{3}.*?\x60{3}", "", text, flags=re.S)):
                                self.assertTrue((path.parent / link).exists(), (path, link))

    def test_notebook_starts_blank(self):
        fields = [line for line in (PACK / "sablonlar/Marka.md").read_text(encoding="utf-8").splitlines()
                  if line.startswith("- ")]
        self.assertTrue(fields)
        for line in fields:
            self.assertTrue(line.endswith(":"), line)
        for name in ("Dersler.md", "Acik-Isler.md", "Kutuphane.md", "Referanslar.md"):
            for line in (PACK / "sablonlar" / name).read_text(encoding="utf-8").splitlines():
                self.assertNotRegex(line, r"^- \d{4}-\d{2}-\d{2}", f"{name}: {line}")


class VaultProbeTest(unittest.TestCase):
    """on-kontrol.py --vault: kasa yazılabilir mi, yoksa silinemeyen geçici dosya mı."""

    def setUp(self):
        self.on_kontrol = load_module("on_kontrol", PACK / "on-kontrol.py")

    def test_a_writable_vault_is_reported_ok_and_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = []
            self.on_kontrol.check_vault_write(report, tmp)
            self.assertEqual([item["name"] for item in report], ["kasa yazma"])
            self.assertEqual(report[0]["status"], "ok")
            self.assertTrue(report[0]["required"])
            self.assertEqual(os.listdir(tmp), [])

    def test_a_probe_file_that_cannot_be_deleted_is_a_warning_not_an_unwritable_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = []
            with patch("os.unlink", side_effect=PermissionError(13, "Permission denied")):
                self.on_kontrol.check_vault_write(report, tmp)
            yazma = [item for item in report if item["name"] == "kasa yazma"]
            self.assertEqual(len(yazma), 1)
            self.assertEqual(yazma[0]["status"], "ok")
            self.assertTrue(self.on_kontrol.summarize(report)["ok"])
            uyarilar = [item for item in report if item["name"] != "kasa yazma"]
            self.assertEqual(len(uyarilar), 1)
            self.assertFalse(uyarilar[0]["required"])
            self.assertIn(".on-kontrol-", uyarilar[0]["detail"])
            self.assertTrue(uyarilar[0]["fix"])

    def test_a_vault_that_cannot_be_written_is_still_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = []
            with patch("tempfile.mkstemp", side_effect=PermissionError(13, "Permission denied")):
                self.on_kontrol.check_vault_write(report, tmp)
            yazma = [item for item in report if item["name"] == "kasa yazma"]
            self.assertEqual(len(yazma), 1)
            self.assertEqual(yazma[0]["status"], "error")
            self.assertTrue(yazma[0]["required"])
            self.assertFalse(self.on_kontrol.summarize(report)["ok"])


if __name__ == "__main__":
    unittest.main()
