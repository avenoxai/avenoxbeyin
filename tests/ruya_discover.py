"""Run the synthetic suites in an isolated interpreter."""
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
    directory = TestDirectory if sys.platform == "win32" else tempfile.TemporaryDirectory
    with patch.object(tempfile, "TemporaryDirectory", directory):
        unittest.main(module=None)
