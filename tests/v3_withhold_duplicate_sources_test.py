import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
CLI = ROOT / "scripts" / "beyin_v3.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_projections import withhold_private_rows


class WithholdDuplicateSourcesTest(unittest.TestCase):
    def test_duplicate_id_warning_strips_private_paths_from_sources(self):
        sync = {
            "warnings": [
                {
                    "source": "notes/Terapi.md",
                    "kind": "duplicate_id",
                    "id": "dup-1",
                    "sources": ["notes/Terapi.md", "notes/Acik.md"],
                    "reason": "duplicate id",
                },
                {
                    "source": "notes/Acik.md",
                    "kind": "duplicate_id",
                    "id": "dup-1",
                    "sources": ["notes/Terapi.md", "notes/Acik.md"],
                    "reason": "duplicate id",
                },
                {
                    "source": "notes/Acik.md",
                    "kind": "task_date",
                    "reason": "unreadable due date",
                },
            ]
        }
        records = [
            {"id": "priv-1", "source": "notes/Terapi.md", "visibility": "private"},
            {"id": "open-1", "source": "notes/Acik.md", "visibility": "internal"},
        ]

        withhold_private_rows(sync, records)

        private_row, open_row, other_row = sync["warnings"]
        self.assertNotIn("source", private_row)
        self.assertEqual(private_row["sources"], ["notes/Acik.md"])
        self.assertEqual(open_row["source"], "notes/Acik.md")
        self.assertEqual(open_row["sources"], ["notes/Acik.md"])
        self.assertEqual(other_row["source"], "notes/Acik.md")
        self.assertNotIn("notes/Terapi.md", json.dumps(sync))

    def test_non_private_duplicate_id_warnings_remain_intact(self):
        sync = {
            "warnings": [
                {
                    "source": "notes/Ilk.md",
                    "kind": "duplicate_id",
                    "id": "dup-open",
                    "sources": ["notes/Ilk.md", "notes/Ikinci.md"],
                    "reason": "duplicate id",
                }
            ]
        }
        records = [
            {"id": "other", "source": "notes/Baska.md", "visibility": "internal"},
        ]

        withhold_private_rows(sync, records)

        self.assertEqual(sync["warnings"][0]["source"], "notes/Ilk.md")
        self.assertEqual(sync["warnings"][0]["sources"], ["notes/Ilk.md", "notes/Ikinci.md"])

    def test_doctor_withholds_newly_private_note_from_stale_hook_duplicate_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            home = root / "home"
            (vault / "notes").mkdir(parents=True)
            state.mkdir()
            home.mkdir()
            env = {
                **os.environ,
                "HOME": str(home),
                "USERPROFILE": str(home),
                "APPDATA": str(home / "AppData" / "Roaming"),
                "LOCALAPPDATA": str(home / "AppData" / "Local"),
                "BEYIN_V3_NO_SPAWN": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            }

            (vault / "notes" / "Terapi.md").write_text(
                "---\nid: shared-tpl-id\ntitle: Terapi\n---\nIlk icerik.\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Acik.md").write_text(
                "---\nid: shared-tpl-id\ntitle: Acik\n---\nIkinci icerik.\n",
                encoding="utf-8",
            )

            first = subprocess.run(
                [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "sync"],
                capture_output=True, text=True, env=env, check=True,
            )
            first_sync = json.loads(first.stdout)
            self.assertTrue(any(w.get("kind") == "duplicate_id" for w in first_sync.get("warnings", [])))
            (state / "hook-health.json").write_text(
                json.dumps({"sync": first_sync}, ensure_ascii=False),
                encoding="utf-8",
            )

            (vault / "notes" / "Terapi.md").write_text(
                "---\nid: terapi-private-id\ntitle: Terapi\nvisibility: private\n---\nOzel not.\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Acik.md").write_text(
                "---\nid: acik-id\ntitle: Acik\n---\nAcik not.\n",
                encoding="utf-8",
            )
            subprocess.run(
                [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "sync"],
                capture_output=True, text=True, env=env, check=True,
            )

            doctor = subprocess.run(
                [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "doctor"],
                capture_output=True, text=True, env=env, check=True,
            )
            self.assertNotIn("Terapi.md", doctor.stdout)
            data = json.loads(doctor.stdout)
            warnings = data["hook-health.json"]["sync"]["warnings"]
            self.assertTrue(any(w.get("source") == "notes/Acik.md" and w.get("sources") == ["notes/Acik.md"]
                                for w in warnings))


if __name__ == "__main__":
    unittest.main()
