import json
from pathlib import Path
import tempfile, unittest
from v3_entry_test import load_entry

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
    def test_bom_keeps_the_owner_even_when_the_engine_cannot_help(self):
        entry = load_entry()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, other = root / 'new', root / 'old'
            vault.mkdir()
            other.mkdir()
            for name, cli in [('update-journal', _BrokenCli()), ('last-update', _UnreadableStoreCli())]:
                with self.subTest(name):
                    state = root / name
                    state.mkdir()
                    (state / (name + '.json')).write_text(json.dumps({'vault': str(other)}), encoding='utf-8-sig')
                    with self.assertRaisesRegex(ValueError, 'başka bir kasaya ait'):
                        entry._refuse_other_vaults_state(cli, vault, state)
