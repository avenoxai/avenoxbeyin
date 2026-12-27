"""Offline contract and skill-import tests for extras/gunluk-akis."""
import json
from pathlib import Path
import re
import sys
import unittest

from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, run_python

EXTRA = ROOT / "extras" / "gunluk-akis"
HARDCODED_HOME_RE = re.compile(r"/home/[A-Za-z0-9_.-]+|/Users/[A-Za-z0-9_.-]+|C:\\Users\\", re.IGNORECASE)


class GunlukAkisExtraTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = ScratchDirectory(prefix="v3-gunluk-akis-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()

    def test_extra_unit_suite_passes(self) -> None:
        done = run_python(EXTRA / "test_gunluk_akis.py", [], EXTRA, inherited_env())
        stdout = done.stdout.decode("utf-8", "replace")
        stderr = done.stderr.decode("utf-8", "replace")
        self.assertEqual(done.returncode, 0, stdout + "\n" + stderr)

    def test_no_hardcoded_user_paths(self) -> None:
        for path in sorted(EXTRA.iterdir()):
            if path.is_file() and path.suffix in (".py", ".md"):
                content = path.read_text(encoding="utf-8")
                self.assertIsNone(HARDCODED_HOME_RE.search(content), f"Hardcoded user path in {path.name}")

    def test_skill_frontmatter_is_single_line_plain_yaml(self) -> None:
        text = (EXTRA / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(front)
        lines = front.group(1).splitlines()
        self.assertEqual(lines[0], "name: gunluk-akis")
        self.assertEqual(len(lines), 2)
        key, _, description = lines[1].partition(": ")
        self.assertEqual(key, "description")
        self.assertTrue(0 < len(description) <= 1024)
        self.assertNotIn(": ", description)
        self.assertNotIn(" #", description)

    def test_skill_import_and_smoke_commands_in_temp_vault(self) -> None:
        vault = self.base / "vault"
        vault.mkdir()
        state = self.base / "state"
        env = inherited_env(**isolated_env(self.base / "home"))

        # Validate read-only plan first.
        plan = run_python(
            ROOT / "scripts" / "beyin_v3.py",
            ["--vault", vault, "--state", state, "skill-import", "--source", EXTRA, "--plan"],
            self.base,
            env,
        )
        self.assertEqual(plan.returncode, 0, plan.stderr)
        plan_data = json.loads(plan.stdout)
        self.assertIs(plan_data.get("importable"), True, plan_data)

        # Actually import the skill into the temporary vault.
        imported = run_python(
            ROOT / "scripts" / "beyin_v3.py",
            ["--vault", vault, "--state", state, "skill-import", "--source", EXTRA],
            self.base,
            env,
        )
        self.assertEqual(imported.returncode, 0, imported.stderr)

        script = vault / ".agents" / "skills" / "gunluk-akis" / "gunluk_akis.py"
        self.assertTrue(script.is_file())

        kontrol = run_python(script, ["kontrol", "--vault", vault, "--no-beyin-cli", "--json"], vault, env)
        self.assertEqual(kontrol.returncode, 0, kontrol.stderr)
        report = json.loads(kontrol.stdout)
        self.assertTrue(report["vault_exists"])

        dry = run_python(
            script,
            ["collect", "--vault", vault, "--date", "2026-01-05", "--tz", "UTC", "--no-beyin-cli", "--no-systemd", "--dry-run"],
            vault,
            env,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr.decode("utf-8", "replace"))
        self.assertIn("Operasyon özeti: 2026-01-05", dry.stdout.decode("utf-8", "replace"))
        self.assertFalse((vault / "daily").exists())


if __name__ == "__main__":
    unittest.main()
