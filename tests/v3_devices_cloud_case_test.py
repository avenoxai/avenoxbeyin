from pathlib import PurePosixPath, PureWindowsPath
import unittest
from unittest.mock import patch
from v3_devices_test import devices

class DevicesCloudCaseTest(unittest.TestCase):
    def test_cloud_path_case(self):
        common = [('DropBox', 'dropbox'), ('google drive', 'google-drive'), ('iclouddrive', 'icloud'),
                  ('Dropbox (Kişisel)', 'dropbox')]
        ios = 'library/mobile documents/icloud~md~obsidian'
        for system, cases in [('win32', common + [('onedrive', 'onedrive'), ('onedrive - acme', 'onedrive')]),
            ('darwin', common + [('library/cloudstorage/onedrive-personal', 'onedrive'), (ios, 'icloud')]),
            ('linux', [('onedrive', None), ('OneDrive', 'onedrive'), ('OneDriveOld', None), ('Dropbox', 'dropbox'), ('Dropbox (Şirket A)', 'dropbox'), ('Dropbox notları', None),
                       ('Library/Mobile Documents/com~apple~CloudDocs', 'icloud'), ('Documents', None)])]:
            windows = system == 'win32'
            with (patch.object(devices.os, 'name', 'nt' if windows else 'posix'),
                  patch.object(devices.sys, 'platform', system),
                  patch.object(devices, 'Path', PureWindowsPath if windows else PurePosixPath)):
                for folder, service in cases:
                    with self.subTest(system=system, folder=folder):
                        path = ('C:' if windows else '') + '/Users/user/' + folder + '/vault'
                        self.assertEqual(devices.sync_location(path), dict(service=service, obsidian_ios_folder=folder == ios))

    def test_google_drive_letter_on_windows(self):
        with patch.object(devices.os, 'name', 'nt'), patch.object(devices, 'Path', PureWindowsPath):
            for path, service in (('G:/My Drive/Kasa', 'google-drive'), ('C:/Users/user/My Drive/Kasa', None)):
                self.assertEqual(devices.sync_location(path)['service'], service)
