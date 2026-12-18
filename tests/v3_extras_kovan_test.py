"""extras/kovan: optional pointer pack for the external Kovan project. No network, no install."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kovan"


class KovanPackTest(unittest.TestCase):
    def test_pack_has_only_text_files(self):
        names = sorted(p.name for p in PACK.iterdir())
        self.assertEqual(names, ["README.md", "SKILL.md", "SURUM.json"])

    def test_version_pin_is_full_commit(self):
        data = json.loads((PACK / "SURUM.json").read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"depo", "commit", "lisans"})
        self.assertTrue(data["depo"].startswith("https://github.com/"))
        self.assertRegex(data["commit"], r"^[0-9a-f]{40}$")

    def test_readme_checkout_matches_pin(self):
        commit = json.loads((PACK / "SURUM.json").read_text(encoding="utf-8"))["commit"]
        readme = (PACK / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"git checkout {commit}", readme)

    def test_skill_frontmatter(self):
        text = (PACK / "SKILL.md").read_text(encoding="utf-8")
        match = re.match(r"^---\nname: kovan\ndescription: (.+)\n---\n", text)
        self.assertIsNotNone(match)
        self.assertLessEqual(len(match.group(1)), 1024)

    def test_skill_keeps_safety_rules(self):
        text = (PACK / "SKILL.md").read_text(encoding="utf-8")
        for rule in ("güvenilmeyen veri", "Sudo kullanma", "Kendiliğinden onay verme", "--ozet"):
            self.assertIn(rule, text)


if __name__ == "__main__":
    unittest.main()
