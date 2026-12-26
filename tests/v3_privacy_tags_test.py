"""`etiketler: [özel]` hides a note as `tags: [özel]` does, in every place that reads the index."""
from itertools import product
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3 as core
import beyin_v3_bridge as bridge
import beyin_v3_jev as jev
import beyin_v3_sync as sync
import beyin_v3_yakala as yakala

KEYS = ('tags', 'Tag', 'etiket', 'Etiketler', 'ETİKET', 'ETIKETLER')
ROOTS = ('private', 'PRİVATE', 'gizli', 'GİZLİ', 'gızlı', 'özel', 'ÖZEL', 'o\u0308zel')


class PrivacyTagsTest(unittest.TestCase):
    def test_every_spelling_hides_and_the_same_word_below_a_topic_does_not(self):
        for key, root, hides in product(KEYS, ROOTS, (True, False)):
            tag = root + '/konu' if hides else 'ev/' + root
            quoted = json.dumps('#ev #' + tag, ensure_ascii=False)
            forms = [f'{key}: {tag}', f'{key}: [ev, {tag}]', f'{key}:\n  - ev\n  - "#{tag}"', f'{key}: ev, {tag}',
                     f'{key}: {quoted}', f'{key}: [{quoted}]', f'{key}: ["ev, {tag}"]', f'{key}: "#ev;#{tag}"', f'{{"{key}": {quoted}}}']
            if hides:
                forms.append(f'{key}: #ev #{tag}')  # a comment to YAML; sync asks about `#ev #ev/gizli`
            for form in forms:
                metadata, _, warnings, _ = sync._parse_frontmatter(f'---\n{form}\n---\nMetin\n')
                self.assertEqual(core.effective_visibility(metadata), 'private' if hides else 'internal', form)
                self.assertEqual(bool(warnings), hides, form)  # sync names the note it hides

    def test_row_of_an_older_index_is_hidden_before_the_next_sync(self):
        for value in ('özel', ['ev', '#Gizli'], '#ev #özel/aile', 'ev, gizli'):
            row = {'visibility': 'public', 'Etiketler': value}
            self.assertFalse(bridge._visible(row), value)
            self.assertFalse(jev.remote_allowed(row), value)

    def test_ordinary_labels_stay_visible(self):
        for field in ('etiketler: [ev, özel gün]', 'tags: "private equity"', 'etiket: gizli-not', 'tags: "iş#private"',
                      'etiketler: "özel gün #ev"', 'etiketler: ev # açıklama #özel', 'repo:\n  etiket: özel', 'etiketler: #ev'):
            metadata, _ = sync.parse(f'---\n{field}\n---\n#gizli\n')
            self.assertEqual(core.effective_visibility(metadata), 'internal', field)

    def test_note_of_an_existing_vault_leaves_search_and_keeps_its_text(self):
        with tempfile.TemporaryDirectory() as folder:
            vault, state = Path(folder).resolve() / 'vault', Path(folder).resolve() / 'state'
            vault.mkdir()
            engine = sync.SyncEngine(vault, state)
            self.addCleanup(engine.store.close)
            texts = {name: f'---\nid: {name}\nETİKETLER: "ev, {tag}" # yorum\n---\nZirkon {name}.\n'.encode()
                     for name, tag in (('acik', 'iş'), ('sakli', 'özel'))}
            for name, text in texts.items():
                (vault / f'{name}.md').write_bytes(text)
            found = lambda: sorted(record['id'] for record in engine.store.retrieve('Zirkon')['records'])
            with patch.object(core, 'PRIVACY_TAG_KEYS', ('tags', 'tag')), \
                    patch.object(core, '_PRIVACY_GATE_KEYS', core._PRIVACY_GATE_KEYS - {'etiketler', 'etiket'}), \
                    patch.object(sync, '_signature_epoch', return_value='3.38.0'):
                engine.sync()
                self.assertEqual(found(), ['acik', 'sakli'])
            self.assertEqual(found(), ['acik'])
            warnings = engine.sync()['warnings']
            self.assertEqual(found(), ['acik'])
            self.assertEqual([w['source'] for w in warnings], ['sakli.md'])
            self.assertEqual([m['path'] for m in yakala._agent_note_search(vault, 'Zirkon', state=state)['matches']], ['acik.md'])
            self.assertEqual({name: (vault / f'{name}.md').read_bytes() for name in texts}, texts)


if __name__ == '__main__':
    unittest.main()
