"""PowerShell reads "$env:USERNAME:(F)" as one variable name, so icacls would grant nobody."""
from pathlib import Path
import re
import unittest

DOCTOR = Path(__file__).resolve().parents[1] / 'scripts/skill.beyin-doktor.windows.md'


class WindowsDoctorIcaclsTest(unittest.TestCase):
    def test_the_grant_names_the_user(self):
        text = DOCTOR.read_text(encoding='utf-8')
        self.assertIn('/grant:r "$($env:USERNAME):(F)"', text)
        self.assertIsNone(re.search(r'"\$env:\w+:', text))


if __name__ == '__main__':
    unittest.main()
