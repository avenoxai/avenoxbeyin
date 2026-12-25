"""Regression test: BOM-prefixed update ownership files in _refuse_other_vaults_state."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load_entry():
    spec = importlib.util.spec_from_file_location('beyin_entry_bom_test', ROOT / 'scripts/beyin_entry.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _BrokenCli:
    def load_engine(self):
        raise RuntimeError('engine unavailable')


class _UnreadableStoreCli:
    def load_engine(self):
        class _Engine:
            @staticmethod
            def MemoryStore(state, vault, read_only=True):
                raise ValueError('corrupt store')
        return _Engine


class EntryStateOwnerBomTest(unittest.TestCase):
    def test_refuses_other_vault_when_update_journal_has_utf8_bom(self):
        entry = load_entry()
        with tempfile.TemporaryDirectory(prefix='beyin-entry-owner-bom-') as tmp:
            root = Path(tmp)
            vault = root / 'kasa-yeni'
            other = root / 'kasa-eski'
            state = root / 'state'
            vault.mkdir()
            other.mkdir()
            state.mkdir()
            (state / 'update-journal.json').write_bytes(
                b'\xef\xbb\xbf' + json.dumps({'vault': str(other)}).encode('utf-8')
            )
            with self.assertRaisesRegex(ValueError, 'baska bir kasaya ait'):
                entry._refuse_other_vaults_state(_BrokenCli(), vault, state)

    def test_refuses_other_vault_when_last_update_has_utf8_bom(self):
        entry = load_entry()
        with tempfile.TemporaryDirectory(prefix='beyin-entry-owner-bom-') as tmp:
            root = Path(tmp)
            vault = root / 'kasa-yeni'
            other = root / 'kasa-eski'
            state = root / 'state'
            vault.mkdir()
            other.mkdir()
            state.mkdir()
            (state / 'last-update.json').write_bytes(
                b'\xef\xbb\xbf' + json.dumps({'vault': str(other)}).encode('utf-8')
            )
            with self.assertRaisesRegex(ValueError, 'baska bir kasaya ait'):
                entry._refuse_other_vaults_state(_UnreadableStoreCli(), vault, state)


if __name__ == '__main__':
    unittest.main()
