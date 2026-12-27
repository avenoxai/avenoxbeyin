#!/usr/bin/env python3
"""Regression contract for the public one-prompt installation entrypoint."""

from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = (ROOT / "docs" / "beyin-v2.md").read_text(encoding="utf-8")
README = (ROOT / "docs" / "V2-README.md").read_text(encoding="utf-8")


class EntrypointRoutingTest(unittest.TestCase):
    def test_platform_gate_before_install(self):
        gate = ENTRYPOINT.index("## STEP -1")
        self.assertLess(gate, ENTRYPOINT.index("## STEP 0"))
        self.assertIn("Route first", ENTRYPOINT[:gate])
        native, rest = ENTRYPOINT[gate:].split("### WSL:", 1)
        wsl, posix = rest.split("### macOS or Linux:", 1)
        for route, required in (
                (native, ("### Native Windows:", "docs/SETUP-WINDOWS-V2.md", "upgrade.sh",
                          "Do **not** execute STEP 0", "[guid]::NewGuid()")),
                (wsl, ("SETUP.md", "same WSL distro", "not under `/mnt/c`")),
                (posix, ("SETUP.md",)),
                (README, ("macOS", "WSL", "Windows `docs/SETUP-WINDOWS-V2.md`"))):
            for marker in required:
                with self.subTest(marker=marker):
                    self.assertIn(marker, route)

    def test_clone_into_fresh_directory(self):
        self.assertIn('&& git clone https://github.com/avenoxai/avenoxbeyin.git "$BEYIN_REPO" && cd "$BEYIN_REPO"',
                      ENTRYPOINT)
        self.assertNotIn("/tmp/avenoxbeyin && cd", ENTRYPOINT)


if __name__ == "__main__":
    unittest.main()
