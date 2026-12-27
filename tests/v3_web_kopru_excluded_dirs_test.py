"""The bridge honors path policy and index exclusions on all sources."""
import json
from unittest.mock import patch

from tests.v3_extras_web_kopru_test import Bridge, bridge, write

INSIDE = "gunluk-notlar/ic-not.md"
OUTSIDE = "public-notes/acik.md"


class WebKopruExcludedDirsTest(Bridge):
    def setUp(self):
        super().setUp()
        self.state.mkdir()
        self.index = self.state / "index.json"
        write(self.vault / INSIDE, "---\nvisibility: internal\n---\nIC-ORNEK\n")
        write(self.vault / OUTSIDE, "---\nvisibility: public\n---\nACIK-ORNEK\n")

    def test_one_normalization_per_policy_entry_even_with_many_notes(self):
        folder = "GUNLUK-NOTLAR"
        write(self.policy, json.dumps({"local_only_folders": [folder, "acik.md"]}))
        write(self.vault / "acik.md", "IC-ORNEK\n")
        sibling = "gunluk-notlarim.md"
        write(self.vault / sibling, "KOMSU\n")
        core, _ = bridge._load_core_modules(self.vault)
        jev = core["beyin_v3_jev"]
        with patch.object(jev, "_policy_key", wraps=jev._policy_key) as key:
            text, report = self.summary(INSIDE, OUTSIDE, "acik.md", sibling, state=self.state)
        for path in (INSIDE, "acik.md"):
            self.assertIn({"source": path, "reason": "remote_policy"}, report["skipped"])
        self.assertNotIn("IC-ORNEK", text)
        self.assertIn(OUTSIDE, report["included"])
        self.assertIn("KOMSU", text)
        self.assertEqual([c.args[0] for c in key.call_args_list].count(folder), 1)

    def test_skips_note_in_index_excluded_dir(self):
        for folder, path in (("gunluk-notlar", INSIDE), ("kişisel", "KİŞİSEL/gunluk.md")):
            with self.subTest(folder=folder):
                write(self.vault / path, "---\nvisibility: internal\n---\nIC-ORNEK\n")
                write(self.index, json.dumps({"excluded_dirs": [folder]}))
                text, report = self.summary(path, OUTSIDE, state=self.state)
                self.assertNotIn("IC-ORNEK", text)
                self.assertIn("ACIK-ORNEK", text)
                self.assertIn({"source": path, "reason": "excluded_dir"}, report["skipped"])
                self.assertNotIn(path, report["included"])

    def test_root_only_exclusion_keeps_the_same_name_deeper(self):
        deeper = "public-notes/gunluk-notlar/derin.md"
        write(self.vault / deeper, "---\nvisibility: public\n---\nDERIN-ORNEK\n")
        write(self.state / "index-root.json", json.dumps({"root_excluded_dirs": ["gunluk-notlar"]}))
        text, _ = self.summary(INSIDE, deeper, state=self.state)
        self.assertNotIn("IC-ORNEK", text)
        self.assertIn("DERIN-ORNEK", text)

    def test_open_tasks_leave_out_the_files_the_index_never_reads(self):
        for name in ("ev/kira.md", "ev/kira (Ayşe conflicted copy 2026-10-06).md", "AGENTS.md", ".taslak.md"):
            write(self.vault / "tasks" / name, "# Başlık\n")
        _, report = self.summary(state=self.state)
        tasks = {name for name in report["included"] if name.startswith("tasks/")}
        self.assertEqual(tasks, {"tasks/t-open.md", "tasks/ev/kira.md"})

    def test_invalid_exclusions_stop_export(self):
        for data in ('{"excluded_dirs": ["tasks"]}', "{broken-json"):
            with self.subTest(data=data):
                write(self.index, data)
                _, report = self.summary(state=self.state, ok=False)
                self.assertEqual(report["status"], "error")
                self.assertIn("index_exclusions_invalid", report["error"])
