"""Homepage projections must fail closed on sensitive_source and effective_visibility."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3 import MemoryStore
from beyin_v3_homepages import cell
from beyin_v3_sync import render


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class HomepagesSensitiveVisibilityGateTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='homepages-privacy-gate-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.store = MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)

    def _write_and_ingest(self, source, record_id, metadata, body, *, stale_extras=None):
        import json
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = render(metadata, body).encode('utf-8')
        path.write_bytes(raw)
        rec = dict(metadata)
        rec.update(id=record_id, source=source, text=body, source_sha256=_sha(raw), revision=1)
        self.store.ingest(rec)
        if stale_extras:
            rec.update(stale_extras)
            with self.store._connect() as db:
                db.execute('UPDATE records SET payload=? WHERE id=?', (json.dumps(rec), record_id))
        return rec

    def _make_homepage(self, dep_source, dep_id, field='facts.code', value='CANARY-SECRET'):
        body = '# Alpha Home\n\n- Code: ' + cell(dep_source, dep_id, field, value, editable=False) + '\n'
        meta = {'title': 'Alpha Home', 'visibility': 'internal', 'workspace_homepage': True}
        return self._write_and_ingest('alpha/home.md', 'home-alpha', meta, body)

    def test_sensitive_source_dependency_is_gated_in_homepage_projection(self):
        dep_meta = {'title': 'Creds', 'visibility': 'internal', 'facts': {'code': 'CANARY-SENSITIVE'}}
        self._write_and_ingest('Passwords/creds.md', 'dep-creds', dep_meta, '# Creds\n')
        self._make_homepage('Passwords/creds.md', 'dep-creds', value='CANARY-SENSITIVE')

        result = self.store.retrieve('Alpha Home CANARY-SENSITIVE', audience='internal')
        delivered = [r for r in result['records'] if r['source'] == 'alpha/home.md']
        self.assertEqual(delivered, [], 'homepage leaked a sensitive_source dependency')

    def test_effective_visibility_private_alias_dependency_is_gated(self):
        # Simulates a stale pre-fix index row where visibility is still 'internal' alongside private: true.
        dep_meta = {'title': 'Notes', 'visibility': 'internal', 'facts': {'code': 'CANARY-ALIAS'}}
        self._write_and_ingest(
            'notes/secret.md', 'dep-alias', dep_meta, '# Secret\n',
            stale_extras={'private': True},
        )
        self._make_homepage('notes/secret.md', 'dep-alias', value='CANARY-ALIAS')

        result = self.store.retrieve('Alpha Home CANARY-ALIAS', audience='internal')
        delivered = [r for r in result['records'] if r['source'] == 'alpha/home.md']
        self.assertEqual(delivered, [], 'homepage leaked a private-alias stale index dependency')

    def test_effective_visibility_private_tag_dependency_is_gated(self):
        dep_meta = {'title': 'Tagged', 'visibility': 'internal', 'facts': {'code': 'CANARY-TAG'}}
        self._write_and_ingest(
            'notes/tagged.md', 'dep-tag', dep_meta, '# Tagged\n',
            stale_extras={'tags': ['private']},
        )
        self._make_homepage('notes/tagged.md', 'dep-tag', value='CANARY-TAG')

        result = self.store.retrieve('Alpha Home CANARY-TAG', audience='internal')
        delivered = [r for r in result['records'] if r['source'] == 'alpha/home.md']
        self.assertEqual(delivered, [], 'homepage leaked a privacy-tag stale index dependency')

    def test_normal_internal_dependency_remains_visible(self):
        dep_meta = {'title': 'Info', 'visibility': 'internal', 'facts': {'code': 'OPEN-VALUE'}}
        self._write_and_ingest('notes/info.md', 'dep-info', dep_meta, '# Info\n')
        self._make_homepage('notes/info.md', 'dep-info', value='OPEN-VALUE')

        result = self.store.retrieve('Alpha Home OPEN-VALUE', audience='internal')
        delivered = [r for r in result['records'] if r['source'] == 'alpha/home.md']
        self.assertEqual(len(delivered), 1)


if __name__ == '__main__':
    unittest.main()
