from pathlib import Path, PurePosixPath, PureWindowsPath
import sys
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_devices as dev


class DevicesCloudCaseTest(unittest.TestCase):
    def test_case_insensitive_cloud_paths_on_windows_and_macos(self):
        windows_cases = (
            (r"C:\Users\user\onedrive\vault", "onedrive", False),
            (r"C:\Users\user\dropbox\vault", "dropbox", False),
            (r"C:\Users\user\google drive\vault", "google-drive", False),
            (r"C:\Users\user\iclouddrive\vault", "icloud", False),
            (r"C:\Users\user\onedrive - acme\vault", "onedrive", False),
        )
        macos_cases = (
            ("/Users/user/library/cloudstorage/onedrive-personal/vault", "onedrive", False),
            ("/Users/user/dropbox/vault", "dropbox", False),
            ("/Users/user/google drive/vault", "google-drive", False),
            ("/Users/user/iclouddrive/vault", "icloud", False),
            ("/Users/user/library/mobile documents/icloud~md~obsidian/vault", "icloud", True),
        )
        # Python 3.11 and 3.12 refuse Path() while os.name names another system, so use the pure class.
        with mock.patch.object(dev.os, "name", "nt"), mock.patch.object(dev.sys, "platform", "win32"), \
             mock.patch.object(dev, "Path", PureWindowsPath):
            for raw_path, service, ios_folder in windows_cases:
                with self.subTest(platform="win32", path=raw_path):
                    self.assertEqual(
                        dev.sync_location(raw_path),
                        {"service": service, "obsidian_ios_folder": ios_folder},
                    )
        with mock.patch.object(dev.os, "name", "posix"), mock.patch.object(dev.sys, "platform", "darwin"), \
             mock.patch.object(dev, "Path", PurePosixPath):
            for raw_path, service, ios_folder in macos_cases:
                with self.subTest(platform="darwin", path=raw_path):
                    self.assertEqual(
                        dev.sync_location(raw_path),
                        {"service": service, "obsidian_ios_folder": ios_folder},
                    )

    def test_linux_stays_case_sensitive(self):
        with mock.patch.object(dev.os, "name", "posix"), mock.patch.object(dev.sys, "platform", "linux"), \
             mock.patch.object(dev, "Path", PurePosixPath):
            self.assertEqual(
                dev.sync_location("/home/user/onedrive/vault"),
                {"service": None, "obsidian_ios_folder": False},
            )
            self.assertEqual(
                dev.sync_location("/home/user/OneDrive/vault"),
                {"service": "onedrive", "obsidian_ios_folder": False},
            )


if __name__ == "__main__":
    unittest.main()
