"""Run the synthetic suites in an isolated interpreter."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


class TestDirectory(tempfile.TemporaryDirectory):
    def cleanup(self):
        # Windows may still have a pending deletion during fixture teardown.
        for delay in (0.05, 0.2, 0.5):
            try:
                return super().cleanup()
            except OSError as exc:
                if getattr(exc, "winerror", None) != 145:
                    raise
                time.sleep(delay)
        super().cleanup()


if __name__ == "__main__":
    quick_disk = str(Path(__file__).resolve().with_name("quick_disk"))
    if quick_disk in os.environ.get("PYTHONPATH", "").split(os.pathsep):  # -I ignores the variable
        sys.path.insert(0, quick_disk)
        import sitecustomize  # noqa: F401
        sys.path.remove(quick_disk)
    directory = TestDirectory if sys.platform == "win32" else tempfile.TemporaryDirectory
    with patch.object(tempfile, "TemporaryDirectory", directory):
        unittest.main(module=None)
