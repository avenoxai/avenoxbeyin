from pathlib import Path
from unittest.mock import patch

from v3_yakala_helpers import YakalaCase, yakala
import beyin_v3_sync as sync

class AgentTurkishSearchTest(YakalaCase):
    def test_dotted_and_dotless_i_and_snippet_offsets(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge' / 'şehir.md').write_text(
            '# Şehir\n\nİstanbul toplantısında KALDIK; Müşteri Arşiv notu ıhlamur.\n', encoding='utf-8')
        for query in ('istanbul', 'İSTANBUL', 'kaldık', 'IHLAMUR', 'ŞEHİR', 'MÜŞTERİ ARŞİV'):
            with self.subTest(query=query):
                result = yakala._agent_note_search(self.vault, query, self.state)
                self.assertEqual([m['path'] for m in result['matches']], ['knowledge/şehir.md'])
        (self.vault / 'knowledge' / 'uzun.md').write_text('İ' * 200 + ' hedefkelime sonu\n', encoding='utf-8')
        match = yakala._agent_note_search(self.vault, 'hedefkelime', self.state)['matches'][0]
        self.assertEqual(match['path'], 'knowledge/uzun.md')
        self.assertIn('hedefkelime', match['snippet'])

    def test_each_note_is_parsed_once_for_visibility_and_trust(self):
        for name, header in (('bir', 'visibility: internal'), ('iki', 'trusted: n'), ('uc', 'tags: [gizli]'),
                             ('dort', 'kaynak_guveni: guvenilmeyen')):
            (self.vault / (name + '.md')).write_text('---\n' + header + '\n---\nÇınar\n', encoding='utf-8')
        with patch.object(sync, 'parse', wraps=sync.parse) as parse:
            found = yakala._agent_note_search(self.vault, 'çınar', self.state)
        self.assertEqual({row['path']: row['source_trust'] for row in found['matches']},
                         {'bir.md': 'vault-data', 'iki.md': 'untrusted', 'dort.md': 'untrusted'})
        self.assertLessEqual(parse.call_count, 4)

    def test_secret_filter_masks_read_note_and_search_notes_and_fails_closed(self):
        import json
        gh_pat = 'ghp_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'
        custom = 'OZEL_KANARYA_ANAHTARI_9988'
        (self.vault / 'not.md').write_text(
            f'# Not\n\nNormal konu.\nGitHub: {gh_pat}\nOzel: {custom}\n', encoding='utf-8')
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text(custom + '\n', encoding='utf-8')
        yakala.configure_agent(self.vault, self.state, 'claude')
        saved = yakala.capture(self.vault, text='Kart metni', why='Incele', state=self.state)
        with patch.object(yakala, '_agent_spawn_worker'):
            queued = yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Incele')
        job = yakala._agent_load_job(self.vault, self.state, queued['job_id'])
        yakala._agent_save_job(self.vault, self.state, job, state='running')
        yakala._agent_prepare_runtime(self.vault, self.state, job)

        # Negative control: default secret_filter=False keeps note text readable untouched.
        raw_read = yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        self.assertIn(gh_pat, raw_read['text'])
        self.assertEqual([m['path'] for m in yakala._agent_note_search(self.vault, custom, self.state)['matches']],
                         ['not.md'])

        # Enabled secret_filter masks read_note and search_notes snippets and blocks searching by secret value.
        (self.vault / '.beyin-preferences.json').write_text(json.dumps({'secret_filter': True}), encoding='utf-8')
        masked_read = yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        self.assertNotIn(gh_pat, masked_read['text'])
        self.assertNotIn(custom, masked_read['text'])
        self.assertIn('[REDACTED]', masked_read['text'])
        self.assertEqual(yakala._agent_note_search(self.vault, gh_pat, self.state)['matches'], [])
        self.assertEqual(yakala._agent_note_search(self.vault, custom, self.state)['matches'], [])
        found = yakala._agent_note_search(self.vault, 'Normal konu', self.state)['matches']
        self.assertEqual([m['path'] for m in found], ['not.md'])
        self.assertNotIn(gh_pat, found[0]['snippet'])
        self.assertNotIn(custom, found[0]['snippet'])
        self.assertIn('[REDACTED]', found[0]['snippet'])

        # Unreadable preferences fail closed and still mask secrets.
        (self.vault / '.beyin-preferences.json').write_text('{broken', encoding='utf-8')
        closed_read = yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        self.assertNotIn(gh_pat, closed_read['text'])
        self.assertNotIn(custom, closed_read['text'])

        # Damaged secret-patterns.txt fails closed rather than leaking raw text.
        (self.vault / '.beyin-preferences.json').write_text(json.dumps({'secret_filter': True}), encoding='utf-8')
        (self.state / 'secret-patterns.txt').write_bytes(b'\xff\xfeinvalid')
        with self.assertRaises(ValueError):
            yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        with self.assertRaises(ValueError):
            yakala._agent_note_search(self.vault, 'Normal konu', self.state)

    def test_search_skips_redundant_path_resolve_for_listed_walk(self):
        for rel in ('a.md', 'sub/b.md', 'sub/c.md'):
            p = self.vault / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('Zirkon notu.\n', encoding='utf-8')
        with patch.object(Path, 'resolve', autospec=True, side_effect=Path.resolve) as resolved:
            found = yakala._agent_note_search(self.vault, 'Zirkon', self.state)
        self.assertEqual(len(found['matches']), 3)
        self.assertLessEqual(resolved.call_count, 7)
