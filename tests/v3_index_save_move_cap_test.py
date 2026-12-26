"""Tests that beyin_v3_index.save() never writes invalid over-cap lists while moving names."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_index as idx  # noqa: E402


class IndexSaveMoveCapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def _fill_depth(self, count=None):
        count = idx.MAX_EXCLUDED_DIRS if count is None else count
        names = [f'dir{i}' for i in range(count)]
        idx.save(self.state, self.vault, add=names)
        return names

    def _record_writes(self, fail_on=None):
        writes = []
        real_write = idx._write_json

        def spy(state, filename, document):
            key = 'excluded_dirs' if filename == idx.CONFIG_NAME else 'root_excluded_dirs'
            entries = list(document.get(key, ()))
            writes.append((filename, entries))
            if fail_on is not None and len(writes) == fail_on:
                raise OSError(f'simulated write failure on step {fail_on}')
            real_write(state, filename, document)

        return writes, spy

    def test_move_depth_to_root_with_replacement_at_cap_never_exceeds_limit(self):
        self._fill_depth()
        writes, spy = self._record_writes()
        with mock.patch.object(idx, '_write_json', side_effect=spy):
            result = idx.save(self.state, self.vault, remove=('dir0',), add=('dir64',), root_add=('dir0',))

        self.assertEqual(len(result), idx.MAX_EXCLUDED_DIRS)
        self.assertNotIn('dir0', result)
        self.assertIn('dir64', result)
        for filename, entries in writes:
            self.assertLessEqual(
                len(entries),
                idx.MAX_EXCLUDED_DIRS,
                f'{filename} written with {len(entries)} entries (> {idx.MAX_EXCLUDED_DIRS})',
            )
        names, err, _ = idx.read(self.state, self.vault)
        rnames, rerr, _ = idx.read_root(self.state, self.vault)
        self.assertIsNone(err)
        self.assertIsNone(rerr)
        self.assertIn('dir64', names)
        self.assertNotIn('dir0', names)
        self.assertEqual(rnames, ['dir0'])

    def test_move_depth_to_root_at_cap_keeps_files_valid_if_first_write_fails(self):
        self._fill_depth()
        writes, spy = self._record_writes(fail_on=1)
        with mock.patch.object(idx, '_write_json', side_effect=spy):
            with self.assertRaises(OSError):
                idx.save(self.state, self.vault, remove=('dir0',), add=('dir64',), root_add=('dir0',))

        for filename, entries in writes:
            self.assertLessEqual(len(entries), idx.MAX_EXCLUDED_DIRS, f'{filename} exceeded cap before failing')
        names, err, _ = idx.read(self.state, self.vault)
        rnames, rerr, _ = idx.read_root(self.state, self.vault)
        self.assertIsNone(err)
        self.assertIsNone(rerr)
        self.assertIn('dir0', names)
        self.assertIn('dir0', names + rnames)

    def test_move_depth_to_root_at_cap_keeps_moving_name_if_second_write_fails(self):
        self._fill_depth()
        writes, spy = self._record_writes(fail_on=2)
        with mock.patch.object(idx, '_write_json', side_effect=spy):
            with self.assertRaises(OSError):
                idx.save(self.state, self.vault, remove=('dir0',), add=('dir64',), root_add=('dir0',))

        for filename, entries in writes:
            self.assertLessEqual(len(entries), idx.MAX_EXCLUDED_DIRS, f'{filename} exceeded cap')
        names, err, _ = idx.read(self.state, self.vault)
        rnames, rerr, _ = idx.read_root(self.state, self.vault)
        self.assertIsNone(err)
        self.assertIsNone(rerr)
        self.assertIn('dir0', names)
        self.assertIn('dir0', rnames)

    def test_swap_between_depth_at_cap_and_root_below_cap_keeps_all_moving_names(self):
        self._fill_depth()
        idx.save(self.state, self.vault, root_add=('root0',))
        writes, spy = self._record_writes()
        snapshots = []
        real_write = idx._write_json

        def track(state, filename, document):
            spy(state, filename, document)
            real_write(state, filename, document)
            dnames, derr, _ = idx.read(self.state, self.vault)
            rnames, rerr, _ = idx.read_root(self.state, self.vault)
            snapshots.append((dnames, derr, rnames, rerr))

        with mock.patch.object(idx, '_write_json', side_effect=track):
            idx.save(
                self.state,
                self.vault,
                remove=('dir0',),
                add=('root0',),
                root_remove=('root0',),
                root_add=('dir0',),
            )

        for filename, entries in writes:
            self.assertLessEqual(len(entries), idx.MAX_EXCLUDED_DIRS, f'{filename} exceeded cap')
        for dnames, derr, rnames, rerr in snapshots:
            self.assertIsNone(derr)
            self.assertIsNone(rerr)
            combined = set(dnames) | set(rnames)
            self.assertIn('dir0', combined)
            self.assertIn('root0', combined)
        self.assertIn('root0', snapshots[-1][0])
        self.assertNotIn('dir0', snapshots[-1][0])
        self.assertEqual(snapshots[-1][2], ['dir0'])

    def test_unrelated_remove_and_root_add_at_cap_skips_temporary_overcap_write(self):
        self._fill_depth()
        writes, spy = self._record_writes()
        with mock.patch.object(idx, '_write_json', side_effect=spy):
            idx.save(self.state, self.vault, remove=('dir0',), add=('dir64',), root_add=('root_only',))

        self.assertEqual(len(writes), 2)
        for filename, entries in writes:
            self.assertLessEqual(len(entries), idx.MAX_EXCLUDED_DIRS, f'{filename} exceeded cap')
        names, err, _ = idx.read(self.state, self.vault)
        rnames, rerr, _ = idx.read_root(self.state, self.vault)
        self.assertIsNone(err)
        self.assertIsNone(rerr)
        self.assertNotIn('dir0', names)
        self.assertIn('dir64', names)
        self.assertEqual(rnames, ['root_only'])


if __name__ == '__main__':
    unittest.main()
