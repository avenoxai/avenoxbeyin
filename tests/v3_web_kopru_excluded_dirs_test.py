"""Regression tests for index.json excluded_dirs enforcement in extras/web-kopru."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_KOPRU_PATH = REPO_ROOT / "extras" / "web-kopru" / "web_kopru.py"


def _load_web_kopru():
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("web_kopru_excluded_test", WEB_KOPRU_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


class WebKopruExcludedDirsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.out = self.root / "BEYIN-OZET.md"
        self.config = self.root / "kopru-config.json"
        (self.vault / "🔮 850-Companion").mkdir(parents=True)
        (self.vault / "🔮 850-Companion" / "Core.md").write_text(
            "---\nvisibility: public\n---\nOrnek kimlik metni.\n", encoding="utf-8"
        )
        (self.vault / "gunluk-notlar").mkdir(parents=True)
        (self.vault / "gunluk-notlar" / "ic-not.md").write_text(
            "---\nvisibility: internal\n---\nGIZLI-HARIC-ICERIK-12345\n", encoding="utf-8"
        )
        (self.vault / "public-notes").mkdir(parents=True)
        (self.vault / "public-notes" / "acik.md").write_text(
            "---\nvisibility: public\n---\nPAYLASILABILIR-ICERIK-67890\n", encoding="utf-8"
        )
        self.state.mkdir(parents=True)
        self.config.write_text(
            json.dumps({"ek_notlar": ["gunluk-notlar/ic-not.md", "public-notes/acik.md"]}),
            encoding="utf-8",
        )
        self.mod = _load_web_kopru()

    def tearDown(self):
        self._tmp.cleanup()

    def _run_ozet(self):
        args = types.SimpleNamespace(
            vault=str(self.vault),
            out=str(self.out),
            config=str(self.config),
            state=str(self.state),
            dry_run=False,
            json=True,
        )
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = self.mod.cmd_ozet(args)
        return rc, json.loads(buf.getvalue())

    def test_skips_note_in_index_excluded_dir(self):
        (self.state / "index.json").write_text(
            json.dumps({"excluded_dirs": ["gunluk-notlar"]}), encoding="utf-8"
        )
        rc, report = self._run_ozet()
        self.assertEqual(rc, 0)
        summary = self.out.read_text(encoding="utf-8")
        self.assertNotIn("GIZLI-HARIC-ICERIK-12345", summary)
        self.assertIn("PAYLASILABILIR-ICERIK-67890", summary)
        self.assertIn({"source": "gunluk-notlar/ic-not.md", "reason": "excluded_dir"}, report["skipped"])
        self.assertNotIn("gunluk-notlar/ic-not.md", report["included"])

    def test_root_only_exclusion_keeps_the_same_name_deeper(self):
        deeper = self.vault / "public-notes" / "gunluk-notlar"
        deeper.mkdir()
        (deeper / "derin.md").write_text("---\nvisibility: public\n---\nDERIN-ICERIK-24680\n", encoding="utf-8")
        self.config.write_text(json.dumps(
            {"ek_notlar": ["gunluk-notlar/ic-not.md", "public-notes/gunluk-notlar/derin.md"]}), encoding="utf-8")
        (self.state / "index-root.json").write_text(
            json.dumps({"root_excluded_dirs": ["gunluk-notlar"]}), encoding="utf-8")
        rc, report = self._run_ozet()
        self.assertEqual(rc, 0, report)
        summary = self.out.read_text(encoding="utf-8")
        self.assertNotIn("GIZLI-HARIC-ICERIK-12345", summary)
        self.assertIn("DERIN-ICERIK-24680", summary)

    def test_skips_turkish_case_folded_excluded_dir(self):
        (self.vault / "KİŞİSEL").mkdir(parents=True)
        (self.vault / "KİŞİSEL" / "gunluk.md").write_text(
            "---\nvisibility: internal\n---\nTURKCE-HARIC-ICERIK-54321\n", encoding="utf-8"
        )
        self.config.write_text(
            json.dumps({"ek_notlar": ["KİŞİSEL/gunluk.md", "public-notes/acik.md"]}),
            encoding="utf-8",
        )
        (self.state / "index.json").write_text(
            json.dumps({"excluded_dirs": ["kişisel"]}), encoding="utf-8"
        )
        rc, report = self._run_ozet()
        self.assertEqual(rc, 0)
        summary = self.out.read_text(encoding="utf-8")
        self.assertNotIn("TURKCE-HARIC-ICERIK-54321", summary)
        self.assertIn("PAYLASILABILIR-ICERIK-67890", summary)
        self.assertIn({"source": "KİŞİSEL/gunluk.md", "reason": "excluded_dir"}, report["skipped"])

    def test_open_tasks_leave_out_the_files_the_index_never_reads(self):
        (self.vault / "tasks" / "ev").mkdir(parents=True)
        for name in ("ev/kira.md", "ev/kira (Ayşe conflicted copy 2026-10-06).md", "AGENTS.md", ".taslak.md"):
            (self.vault / "tasks" / name).write_text("# Başlık\n", encoding="utf-8")
        rc, report = self._run_ozet()
        self.assertEqual(rc, 0, report)
        self.assertEqual([name for name in report["included"] if name.startswith("tasks/")], ["tasks/ev/kira.md"])

    def test_fails_closed_when_tasks_dir_is_in_index_exclusions(self):
        (self.vault / "tasks").mkdir(parents=True)
        (self.vault / "tasks" / "gizli-gorev.md").write_text(
            "---\nstatus: open\nvisibility: internal\n---\n# GIZLI-GOREV-99999\n",
            encoding="utf-8",
        )
        (self.state / "index.json").write_text(
            json.dumps({"excluded_dirs": ["tasks"]}), encoding="utf-8"
        )
        rc, report = self._run_ozet()
        self.assertEqual(rc, 1)
        self.assertEqual(report["status"], "error")
        self.assertIn("index_exclusions_invalid", report["error"])
        self.assertFalse(self.out.exists())

    def test_fails_closed_when_index_json_is_corrupt_and_no_last_applied(self):
        (self.state / "index.json").write_text("{broken-json", encoding="utf-8")
        rc, report = self._run_ozet()
        self.assertEqual(rc, 1)
        self.assertEqual(report["status"], "error")
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
