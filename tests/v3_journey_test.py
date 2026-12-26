"""Read-only monthly counts for `journey` and `journey --human` (#971).

Synthetic fixtures only.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))
if str(ROOT / 'template/.claude/scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_journey as journey
from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python, snapshot


def _write_receipt(vault: Path, event_id: str, summary: str, refs: list[str],
                   created_at: str | None, *, visibility: str = 'internal', harness: str = 'codex') -> Path:
    receipts_dir = vault / 'receipts'
    receipts_dir.mkdir(parents=True, exist_ok=True)
    metadata = {
        'kind': 'receipt',
        'event_id': event_id,
        'harness': harness,
        'refs': refs,
        'visibility': visibility,
    }
    if created_at is not None:
        metadata['created_at'] = created_at
    path = receipts_dir / (hashlib.sha256(event_id.encode('utf-8')).hexdigest() + '.md')
    body = '---\n' + json.dumps(metadata, ensure_ascii=False, indent=2) + '\n---\n' + summary + '\n'
    path.write_text(body, encoding='utf-8')
    return path


class JourneyMonthlyCountsTest(unittest.TestCase):
    def _make_vault(self):
        tmp = ScratchDirectory(prefix='v3-journey-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault, state = root / 'vault', root / 'state'
        vault.mkdir()
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        installed = install(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        return root, vault, state, env

    def _run_entry(self, vault: Path, args: list[str], env: dict[str, str]):
        return run_python(vault / 'beyin.py', args, vault, env)

    def test_acceptance_971_two_months_closed_thread_two_receipts_read_only(self):
        """Fresh vault: notes in two months, one closed thread, two receipts -> two month rows and zero vault writes."""
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'knowledge/concepts').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/ilk-not.md').write_text(
            '---\ncreated_at: 2026-08-10\n---\n# İlk Not\n\nAğustos öğrenimi.\n',
            encoding='utf-8',
        )
        (vault / 'knowledge/concepts/ikinci-kavram.md').write_text(
            '---\ncreated: 2026-09-12\n---\n# İkinci Kavram\n\nEylül kavram notu.\n',
            encoding='utf-8',
        )

        comp = vault / '🔮 850-Companion'
        (comp / 'Threads.md').write_text(
            '# Threads\n\n## Active Threads\n### Açık konu\n**Status:** active\n\n'
            '## Closed Threads\n### Eski konu\n- Tamamlandı: 2026-09-20\n',
            encoding='utf-8',
        )

        _write_receipt(vault, 'ev-aug', 'Ağustos işi kaydedildi', ['notes/ilk-not.md'], '2026-08-15T12:00:00Z')
        _write_receipt(vault, 'ev-sep', 'Eylül işi kaydedildi', ['knowledge/concepts/ikinci-kavram.md'], '2026-09-25T12:00:00Z')

        before_vault = snapshot(vault)

        res_json = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(res_json.returncode, 0, res_json.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(res_json.stderr, b'')
        payload = json.loads(res_json.stdout.decode('utf-8'))

        self.assertIs(payload['read_only'], True)
        self.assertEqual([row['month'] for row in payload['months']], ['2026-08', '2026-09'])
        aug, sep = payload['months']
        self.assertEqual(aug, {
            'month': '2026-08',
            'notes': 1,
            'knowledge_notes': 0,
            'completed_tasks': 0,
            'closed_threads': 0,
            'journal_entries': 0,
            'receipts': 1,
            'total': 2,
        })
        self.assertEqual(sep, {
            'month': '2026-09',
            'notes': 1,
            'knowledge_notes': 1,
            'completed_tasks': 0,
            'closed_threads': 1,
            'journal_entries': 0,
            'receipts': 1,
            'total': 3,
        })
        self.assertEqual(payload['totals'], {
            'months': 2,
            'notes': 2,
            'knowledge_notes': 1,
            'completed_tasks': 0,
            'closed_threads': 1,
            'journal_entries': 0,
            'receipts': 2,
            'total': 5,
        })

        res_human = self._run_entry(vault, ['journey', '--human'], env)
        self.assertEqual(res_human.returncode, 0, res_human.stderr.decode('utf-8', errors='replace'))
        human = res_human.stdout.decode('utf-8')
        self.assertIn('## Aylık kayıt sayıları', human)
        self.assertIn('| 2026-08 | 1 | 0 | 0 | 0 | 0 | 1 | 2 |', human)
        self.assertIn('| 2026-09 | 1 | 1 | 0 | 1 | 0 | 1 | 3 |', human)
        self.assertIn('| Toplam | 2 | 1 | 0 | 1 | 0 | 2 | 5 |', human)

        # Read-only guarantee: no vault files created or modified (no journey.md, no daily views)
        self.assertFalse((vault / 'knowledge/v3/journey.md').exists())
        self.assertFalse((vault / 'daily').exists())
        self.assertEqual(snapshot(vault), before_vault)

    def test_outside_vault_receipt_is_counted_like_recap_counts_it(self):
        """`receipt --evidence none` points at its own file; that is not a second-hand citation."""
        _, vault, _, env = self._make_vault()
        done = self._run_entry(vault, ['receipt', '--event-id', 'dis-is', '--summary', 'Dış hizmette inceleme yapıldı.',
                                       '--evidence', 'none', '--reason', 'kasa dışı'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        # A receipt that cites another receipt as its source stays out.
        source = 'receipts/' + hashlib.sha256(b'dis-is').hexdigest() + '.md'
        _write_receipt(vault, 'ikinci-el', 'Başka kayda dayanan özet', [source], '2026-08-15T12:00:00Z')

        def totals():
            res = self._run_entry(vault, ['journey', '--json'], env)
            self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
            return json.loads(res.stdout.decode('utf-8'))['totals']

        self._run_entry(vault, ['sync'], env)
        self.assertEqual(totals()['receipts'], 1)

    def test_compact_timezone_offset_is_a_verifiable_date(self):
        """`date +%FT%T%z` and Templater's ZZ write the ISO 8601 basic offset (+0300)."""
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/temel-ofset.md').write_text(
            '---\ncreated: 2026-08-10T12:00:00+0300\n---\n# Temel ofset\n\nAğustos notu.\n', encoding='utf-8')
        (vault / 'notes/gecersiz-ofset.md').write_text(
            '---\ncreated: 2026-08-10T12:00:00+2500\n---\n# Geçersiz ofset\n\nTarih doğrulanamaz.\n',
            encoding='utf-8')

        res = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(res.stdout.decode('utf-8'))
        self.assertEqual([(row['month'], row['notes']) for row in payload['months']], [('2026-08', 1)])

    def test_excludes_rules_history_mtime_fallback_undated(self):
        """Rule history, filesystem mtime and invalid/template dates are excluded."""
        _, vault, state, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/undated.md').write_text('# Tarihsiz Not\n\nTarih yok.\n', encoding='utf-8')
        (vault / 'notes/bad-date.md').write_text('---\ncreated: 2026-13-45\n---\nGeçersiz tarih.\n', encoding='utf-8')
        (vault / 'notes/templater.md').write_text('---\ncreated: "{{TODAY}}"\n---\nŞablon.\n', encoding='utf-8')

        comp = vault / '🔮 850-Companion'
        (comp / 'Kurallar.md').write_text(
            '---\nupdated_at: 2026-09-10\n---\n# Kurallar\n- İlk kural.\n',
            encoding='utf-8',
        )
        # Update Kurallar.md after sync to generate event snapshots in SQLite `events`
        sync_res = self._run_entry(vault, ['sync'], env)
        self.assertEqual(sync_res.returncode, 0, sync_res.stderr.decode('utf-8', errors='replace'))
        (comp / 'Kurallar.md').write_text(
            '---\nupdated_at: 2026-09-11\n---\n# Kurallar\n- İlk kural.\n- İkinci kural.\n',
            encoding='utf-8',
        )
        (comp / 'Threads.md').write_text(
            '# Threads\n\n## Active Threads\n```markdown\n## Closed Threads\n- Sahte 2026-09-01\n```\n\n'
            '## Kapanan konular\n(none)\n- Tarihsiz kapanan konu\n',
            encoding='utf-8',
        )
        _write_receipt(vault, 'legacy-undated', 'Eski tarihsiz makbuz', ['notes/undated.md'], None)

        res = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(res.stdout.decode('utf-8'))

        # Nothing verifiable -> 0 months; undated items are reported only in omitted.undated
        # (includes starter template 📋 Templates/Kisi.md with {{TODAY}} + 3 test notes)
        self.assertEqual(payload['months'], [])
        self.assertEqual(payload['totals']['total'], 0)
        self.assertEqual(payload['omitted']['undated']['notes'], 4)
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 1)
        self.assertEqual(payload['omitted']['undated']['receipts'], 1)
        self.assertEqual(payload['omitted']['undated']['total'], 6)

        self.assertFalse((vault / 'knowledge/v3/journey.md').exists())

    def test_optional_publication_and_live_details(self):
        _, vault, state, env = self._make_vault()
        folder = vault / 'knowledge/concepts'
        folder.mkdir(parents=True, exist_ok=True)
        concept = folder / 'learning.md'
        concept.write_text('---\ncreated: 2026-04-01\nproject: workshop\ntags: [hydraulics]\n---\n# PumpTitleCanary\n')
        (folder / 'secret.md').write_text('---\ncreated: 2020-01-01\nvisibility: private\nproject: workshop\n'
                                          'tags: [secret-tag]\n---\n# SecretTitleCanary\n')

        def run(*args):
            result = self._run_entry(vault, args, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        comp = vault / '🔮 850-Companion'
        (comp / 'Threads.md').write_text('# Threads\n## Active Threads\n### Verified\nOpened: 2026-03-03\n'
                                          '### Planned\nFollow-up: 2026-03-22\n', encoding='utf-8')
        _write_receipt(vault, 'first-client', 'Checked the pump.', ['knowledge/concepts/learning.md'],
                       '2026-04-03T12:00:00Z')
        shared_moc = vault / 'knowledge/MOC.md'
        shared_moc.write_bytes(b'# Shared map\n')
        before = snapshot(vault)
        result = run('journey', '--details')
        self.assertEqual(result['opened_threads'], {'2026-03': 1})
        self.assertEqual(snapshot(vault), before)
        details = result['details']
        self.assertEqual([row['title'] for row in details['concepts']], ['PumpTitleCanary'])
        self.assertEqual(sorted((row['name'], row['date']) for row in details['first_observed']),
                         [('codex', '2026-04-03'), ('hydraulics', '2026-04-01'), ('workshop', '2026-04-01')])
        self.assertNotIn('SecretTitleCanary', str(details))
        self.assertNotIn('secret-tag', str(details))

        page, moc = vault / 'knowledge/v3/journey.md', vault / 'knowledge/v3/MOC.md'
        written = run('journey', '--details', '--write')
        self.assertEqual(written['publication']['files'],
                         {'knowledge/v3/journey.md': 'created', 'knowledge/v3/MOC.md': 'created'})
        for path in (page, moc):
            data = path.read_text(encoding='utf-8')
            self.assertIn('visibility: private', data)
            self.assertNotIn('Canary', data)
            self.assertNotIn('workshop', data)
        self.assertEqual(shared_moc.read_bytes(), b'# Shared map\n')
        self.assertIn('[[knowledge/v3/journey|', moc.read_text(encoding='utf-8'))
        self.assertIn('2026-04', page.read_text(encoding='utf-8'))
        self.assertEqual(set(run('journey', '--write')['publication']['files'].values()), {'unchanged'})
        for query in ('Aylık kayıt sayıları', 'Yolculuk'):
            self.assertTrue(all(r['source'] not in ('knowledge/v3/journey.md', 'knowledge/v3/MOC.md')
                                for r in run('context', query)['records']))
        concept.write_text(concept.read_text().replace('created:', 'visibility: private\ncreated:'))
        refreshed = run('journey', '--details', '--write')
        self.assertEqual(refreshed['details']['concepts'], [])
        self.assertEqual(refreshed['details']['first_observed'], [])
        self.assertNotIn('2026-04', page.read_text(encoding='utf-8'))
        for path in (page, moc):
            original = path.read_bytes()
            path.write_bytes(original + b'User annotations\n')
            checkpoint = snapshot(vault)
            self.assertEqual(run('journey', '--write')['publication']['status'], 'skipped_user_edit')
            self.assertEqual(snapshot(vault), checkpoint)
            path.write_bytes(original)
        # A CRLF checkout (core.autocrlf) is still our page: left alone while current, updated when not.
        for path in (page, moc):
            path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        checkpoint = snapshot(vault)
        self.assertEqual(set(run('journey', '--write')['publication']['files'].values()), {'unchanged'})
        self.assertEqual(snapshot(vault), checkpoint)
        concept.write_text(concept.read_text().replace('visibility: private\n', ''))
        self.assertEqual(run('journey', '--write')['publication']['files']['knowledge/v3/journey.md'], 'updated')
        self.assertIn('2026-04', page.read_text(encoding='utf-8'))
        page.write_bytes(page.read_bytes().replace(b'\n', b'\r\n') + b'Elle not\r\n')
        self.assertEqual(run('journey', '--write')['publication']['status'], 'skipped_user_edit')

    def test_write_refuses_redirected_page(self):
        root, vault, _, env = self._make_vault()
        folder = vault / 'knowledge/v3'
        folder.mkdir(parents=True, exist_ok=True)
        outside = root / 'outside.md'
        outside.write_bytes(b'untouched')
        try:
            (folder / 'journey.md').symlink_to(outside)
        except OSError:
            self.skipTest('symlinks unavailable')
        result = self._run_entry(vault, ['journey', '--write'], env)
        self.assertNotEqual(result.returncode, 0)
        # The refusal must come from the publication guard, not from an unknown --write option.
        self.assertIn('symlink or junction path rejected', result.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(outside.read_bytes(), b'untouched')
        self.assertFalse((folder / 'MOC.md').exists())

    def test_counts_say_that_topics_moved_to_the_archive_are_left_out(self):
        """companion-compact takes closed topics out of Threads.md; the page must not lose them silently."""
        _, vault, _, env = self._make_vault()
        comp = vault / '🔮 850-Companion'
        closed = ''.join(f'### Konu {n}\n**Status:** closed (2026-10-{n + 10})\n{"Ne yapıldığı burada. " * 25}\n\n' for n in range(18))
        (comp / 'Threads.md').write_text('# Threads\n\n## Active Threads\n### Sera\n**Next:** Vanayı ölç\n\n'
                                         '## Closed Threads\n' + closed, encoding='utf-8')
        line = 'Arşivde kapanmış konu varsa sayılmaz'

        def publish():
            done = self._run_entry(vault, ['journey', '--write'], env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
            result = json.loads(done.stdout)
            return (result['totals']['closed_threads'], result['omitted']['archived_threads'],
                    line in (vault / 'knowledge/v3/journey.md').read_text(encoding='utf-8'))

        self.assertEqual(publish(), (18, False, False))
        compacted = self._run_entry(vault, ['companion-compact'], env)
        self.assertEqual(compacted.returncode, 0, compacted.stderr.decode('utf-8', errors='replace'))
        self.assertTrue(json.loads(compacted.stdout)['files']['Threads.md']['archive'])
        count, archived, said = publish()
        self.assertLess(count, 18)
        self.assertEqual((archived, said), (True, True))

    def test_completed_tasks_journal_and_thread_variants(self):
        """Completed tasks, dated Journal.md headings, bullet/active-status closed threads are counted accurately."""
        _, vault, _, env = self._make_vault()
        (vault / 'tasks').mkdir(parents=True, exist_ok=True)
        (vault / 'tasks/done-task.md').write_text(
            '---\nid: t-done\nkind: task\nstatus: done\ncreated_at: 2026-07-01\ncompleted_at: 2026-09-18\n---\nBitti.\n',
            encoding='utf-8',
        )
        (vault / 'tasks/open-task.md').write_text(
            '---\nid: t-open\nkind: task\nstatus: active\ncreated_at: 2026-09-19\n---\nAçık.\n',
            encoding='utf-8',
        )
        (vault / 'tasks/cancelled-task.md').write_text(
            '---\nid: t-cancel\nkind: task\nstatus: cancelled\nupdated_at: 2026-09-19\n---\nİptal.\n',
            encoding='utf-8',
        )

        comp = vault / '🔮 850-Companion'
        (comp / 'Journal.md').write_text(
            '# Journal\n\n## {{TODAY}}\nŞablon başlık sayılmaz.\n\n'
            '## 2026-08-14 — 2026-07-01 toplantısının sonucu\nİlk gözlem.\n\n'
            '```markdown\n## 2026-07-01\nKod bloğu içi sayılmaz.\n```\n\n'
            '## 2026-09-22 — 2026-10-05 için hazırlık\nİkinci gözlem.\n\n'
            '## 21/09/2026\nÜçüncü.\n\n## 20-09-2026 Pazar\nDördüncü.\n\n## 19.09.2026\nBeşinci.\n\n'
            '## 18/09-2026 ve 917/09/2026\nTarih değil.\n',
            encoding='utf-8',
        )
        (comp / 'Threads.md').write_text(
            '# Threads\n\n## Active Threads\n### Hala süren\n**Status:** active (2026-09-01)\n\n'
            '### Kapanan aktif bölüm\n**Status:** kapalı (2026-08-29)\n\n'
            '## Closed Threads\n- **Madde kapanış** (12 Ekim 2026): Tamamlandı.\n',
            encoding='utf-8',
        )

        res = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(res.stdout.decode('utf-8'))
        by_month = {row['month']: row for row in payload['months']}
        self.assertEqual(sorted(by_month), ['2026-08', '2026-09', '2026-10'])
        self.assertEqual(by_month['2026-08']['journal_entries'], 1)
        self.assertEqual(by_month['2026-08']['closed_threads'], 1)
        self.assertEqual(by_month['2026-09']['completed_tasks'], 1)
        self.assertEqual(by_month['2026-09']['journal_entries'], 4)
        self.assertEqual(payload['omitted']['undated']['journal_entries'], 1)
        self.assertEqual(by_month['2026-09']['notes'], 0)
        self.assertEqual(by_month['2026-10']['closed_threads'], 1)

    def test_dividers_and_comments_in_the_closed_section_are_not_threads(self):
        _, vault, _, env = self._make_vault()
        (vault / '🔮 850-Companion' / 'Threads.md').write_text(
            '# Threads\n\n## Closed Threads\n\n<!-- Biten konular buraya. -->\n'
            '<!--\n- Örnek konu\n  **Status:** Closed: 2026-09-01\n-->\n\n'
            '- Konu bir\n  **Status:** ✅ Closed: 2026-10-14\n\n---\n\n* * *\n___\n\n'
            '- Tarihsiz konu <!-- not -->\n',
            encoding='utf-8',
        )
        res = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(res.stdout.decode('utf-8'))
        self.assertEqual({row['month']: row['closed_threads'] for row in payload['months']}, {'2026-10': 1})
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 1)

    def test_a_comment_or_divider_inside_a_closed_thread_does_not_split_it(self):
        for inside in ('  <!-- not -->', '<!-- not -->', '  <!--\n  iki satır\n  -->', '  ---'):
            with self.subTest(inside=inside):
                lines = ['- Konu', *inside.split('\n'), '  **Status:** ✅ Closed: 2026-10-14']
                entries = journey._split_closed_section_entries(lines)
                self.assertEqual(len(entries), 1, entries)
                self.assertIn('2026-10-14', entries[0])

    def test_completed_task_uses_the_core_closed_words(self):
        """A task counts as completed only for a core closed word that is not a cancellation."""
        _, vault, _, env = self._make_vault()
        (vault / 'tasks').mkdir(parents=True, exist_ok=True)
        # One month per status, so each status is checked on its own.
        cases = (('emoji', 'done ✅', '2026-06', 1), ('kapali', 'kapalı', '2026-07', 1),
                 ('iptal', 'iptal', '2026-08', 0), ('cozuldu', 'Çözüldü', '2026-09', 1))
        for name, status, month, _ in cases:
            (vault / f'tasks/{name}.md').write_text(
                f'---\nid: t-{name}\nkind: task\nstatus: {status}\ncompleted_at: {month}-18\n---\nGövde.\n',
                encoding='utf-8',
            )
        res = self._run_entry(vault, ['journey', '--json', '--months', '12'], env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        by_month = {row['month']: row for row in json.loads(res.stdout.decode('utf-8'))['months']}
        for name, status, month, expected in cases:
            with self.subTest(status=status):
                self.assertEqual(by_month.get(month, {}).get('completed_tasks', 0), expected)

    def test_privacy_exclusions_missing_receipts_and_months_window(self):
        """Private, untrusted, excluded, missing receipt files stay omitted; --months bounds output."""
        _, vault, state, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'excluded-dir').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/public-sep.md').write_text('---\ncreated: 2026-09-05\n---\nAçık not.\n', encoding='utf-8')
        (vault / 'notes/public-nov.md').write_text('---\ncreated: 2026-11-05\n---\nKasım notu.\n', encoding='utf-8')
        (vault / 'notes/private-nov.md').write_text('---\nvisibility: private\ncreated: 2026-11-06\n---\nGizli.\n', encoding='utf-8')
        (vault / 'notes/alias-gizli.md').write_text('---\ngizli: true\ncreated: 2026-11-06\n---\nGizli 2.\n', encoding='utf-8')
        (vault / 'notes/untrusted-nov.md').write_text('---\ntrust: untrusted\ncreated: 2026-11-06\n---\nDış.\n', encoding='utf-8')
        (vault / 'excluded-dir/ignored.md').write_text('---\ncreated: 2026-11-06\n---\nHariç.\n', encoding='utf-8')

        pref = self._run_entry(vault, ['preferences', '--index-exclude-dir', 'excluded-dir'], env)
        self.assertEqual(pref.returncode, 0, pref.stderr.decode('utf-8', errors='replace'))

        _write_receipt(vault, 'r-priv', 'Gizli makbuz', ['notes/public-nov.md'], '2026-11-10T12:00:00Z', visibility='private')
        gone = _write_receipt(vault, 'r-gone', 'Silinmiş makbuz', ['notes/public-nov.md'], '2026-11-11T12:00:00Z')
        _write_receipt(vault, 'r-ok', 'Açık makbuz', ['notes/public-nov.md'], '2026-11-12T12:00:00Z')

        # Sync first so r-gone is indexed, then delete r-gone's file from vault
        synced = self._run_entry(vault, ['sync'], env)
        self.assertEqual(synced.returncode, 0, synced.stderr.decode('utf-8', errors='replace'))
        gone.unlink()

        import beyin_v3_journey as journey_mod
        cli = ROOT / 'scripts/beyin_v3.py'

        with closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
            from beyin_v3 import MemoryStore
            store = MemoryStore(state, vault, read_only=True)
            bounded = journey_mod.collect_journey(
                vault, state, store, db, months=2, today=datetime(2026, 11, 30, tzinfo=timezone.utc).date()
            )

        self.assertEqual([row['month'] for row in bounded['months']], ['2026-11'])
        self.assertEqual(bounded['window'], {'months': 2, 'from': '2026-10', 'through': '2026-11'})
        self.assertEqual(bounded['months'][0]['notes'], 1)
        self.assertEqual(bounded['months'][0]['receipts'], 1)
        self.assertEqual(bounded['omitted']['missing_receipt_sources'], 1)

        # Unbounded via CLI still shows both 2026-09 and 2026-11
        res = run_python(cli, ['--vault', vault, '--state', state, '--json', 'journey', '--human'], vault, env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        data = json.loads(res.stdout.decode('utf-8'))
        self.assertEqual([row['month'] for row in data['months']], ['2026-09', '2026-11'])
        self.assertEqual(data['months'][1]['notes'], 1)
        self.assertEqual(data['months'][1]['receipts'], 1)
        self.assertEqual(data['omitted']['missing_receipt_sources'], 1)

        # A receipt about a hidden or missing source contributes neither a row nor an omission signal.
        _write_receipt(vault, 'about-private', 'Private ref', ['notes/private-nov.md'], '2027-01-01T12:00:00Z')
        _write_receipt(vault, 'about-missing', 'Missing ref', ['notes/missing.md'], '2027-01-01T12:00:00Z')
        added = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(json.loads(added.stdout), data)

        # Invalid --months fails cleanly
        bad = run_python(cli, ['--vault', vault, '--state', state, 'journey', '--months', '0'], vault, env)
        self.assertNotEqual(bad.returncode, 0)

        # Strict ASCII stream fallback does not raise UnicodeEncodeError
        ascii_env = dict(env, PYTHONIOENCODING='ascii:strict')
        ascii_res = subprocess.run(
            [sys.executable, str(cli), '--vault', str(vault), '--state', str(state), 'journey', '--human'],
            cwd=vault, env=ascii_env, capture_output=True, timeout=60,
        )
        self.assertEqual(ascii_res.returncode, 0, ascii_res.stderr.decode('utf-8', errors='replace'))
        self.assertIn('Aylik kayit sayilari', ascii_res.stdout.decode('ascii'))

        buf = io.BytesIO()
        strict_stream = io.TextIOWrapper(buf, encoding='ascii', errors='strict')
        journey_mod.write_human_output(journey_mod.format_human(data), stream=strict_stream)
        strict_stream.flush()
        self.assertIn('2026-09', buf.getvalue().decode('ascii'))

    def test_regression_1039_closed_thread_dates_and_task_frontmatter_completion(self):
        """PR #1039 regressions: closed thread date from status field only; task status/date from frontmatter completion field."""
        _, vault, _, env = self._make_vault()
        (vault / 'tasks').mkdir(parents=True, exist_ok=True)
        # 1. status: active in frontmatter + example status: done in body must stay active (not completed)
        (vault / 'tasks/active-with-body-example.md').write_text(
            '---\nid: t-active-ex\nkind: task\nstatus: active\ncreated_at: 2025-04-10\n---\n'
            'Örnek gövde satırı:\nstatus: done\ncompleted_at: 2025-04-12\n',
            encoding='utf-8',
        )
        # 2. status: done without completion date field must be omitted as undated (not counted under created_at/updated_at)
        (vault / 'tasks/done-without-completion-date.md').write_text(
            '---\nid: t-done-nodate\nkind: task\nstatus: done\ncreated_at: 2025-05-01\nupdated_at: 2025-06-10\n---\n'
            'Tamamlanma tarihi alanı yok.\n',
            encoding='utf-8',
        )
        # 3. status: done with explicit completed_at counts under completed_at month, not created_at/updated_at
        (vault / 'tasks/done-with-completed-at.md').write_text(
            '---\nid: t-done-ok\nkind: task\nstatus: done\ncreated_at: 2025-05-02\ncompleted_at: 2025-08-20\nupdated_at: 2025-09-01\n---\n'
            'Tamamlandı.\n',
            encoding='utf-8',
        )

        comp = vault / '🔮 850-Companion'
        (comp / 'Threads.md').write_text(
            '# Threads\n\n## Active Threads\n'
            '### Aktif bölümden kapanan iki tarihli\n'
            '**Status:** closed (15 Mart 2025)\n'
            'Açıklama: 30 Kasım 2027 takip denetimi yapılacak.\n\n'
            '## Closed Threads\n'
            '### İki tarihli kapanan konu\n'
            '**Status:** kapalı (15 Mart 2025)\n'
            'Açıklama: 30 Kasım 2027 tarihli takip denetimi yazıldı.\n\n'
            '### Açık kapanış tarihi olmayan kapanan konu\n'
            '**Status:** closed\n'
            'Açıklama: 30 Kasım 2027 tarihli takip denetimi planlandı; önceki tur tamamlandı: 30 Kasım 2027.\n'
            '30 Kasım 2027: Kapalı denetim notu.\n'
            '### Follow-up audit\nStatus: closed (follow-up audit scheduled for 2027-11-30)\n'
            '### Separate milestone\nPrevious milestone completed: 2027-11-30\n',
            encoding='utf-8',
        )

        res = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(res.stdout.decode('utf-8'))

        by_month = {row['month']: row for row in payload['months']}
        self.assertEqual(sorted(by_month), ['2025-03', '2025-08'])
        self.assertNotIn('2027-11', by_month)
        self.assertNotIn('2025-04', by_month)
        self.assertNotIn('2025-05', by_month)
        self.assertNotIn('2025-06', by_month)
        self.assertEqual(by_month['2025-03']['closed_threads'], 2)
        self.assertEqual(by_month['2025-08']['completed_tasks'], 1)
        self.assertEqual(payload['totals']['closed_threads'], 2)
        self.assertEqual(payload['totals']['completed_tasks'], 1)
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 3)
        self.assertEqual(payload['omitted']['undated']['completed_tasks'], 1)

        human_res = self._run_entry(vault, ['journey', '--human'], env)
        self.assertEqual(human_res.returncode, 0, human_res.stderr.decode('utf-8', errors='replace'))
        human = human_res.stdout.decode('utf-8')
        self.assertIn('| 2025-03 | 0 | 0 | 0 | 2 | 0 | 0 | 2 |', human)
        self.assertIn('| 2025-08 | 0 | 0 | 1 | 0 | 0 | 0 | 1 |', human)
        self.assertNotIn('2027-11', human)
        self.assertIn('aylık sayıma dahil edilmedi', human)

    def test_closed_thread_in_the_template_status_style_keeps_its_date(self):
        """The seeded Threads.md writes `**Status:** 🟢 Active: created DATE`; a thread closed in that style counts."""
        _, vault, _, env = self._make_vault()
        (vault / '🔮 850-Companion' / 'Threads.md').write_text(
            '# Threads\n\n## Active Threads\n'
            '### Thread: Şablon biçimiyle kapanan\n**Status:** ✅ Closed: 2026-10-14\n\n'
            '### Thread: Hâlâ açık\n**Status:** 🟢 Active: created 2026-09-01\n\n'
            '## Closed Threads\n'
            '### Thread: Kapalı bölümde\n**Status:** ✅ Closed: 2026-11-02\n\n'
            '### Thread: Türkçe durum\n**Durum:** 🔴 Kapandı — 2026-11-20\n\n'
            '### Thread: Başka bir tarihten söz eden\n**Status:** ✅ Closed: follow-up 2027-11-30\n',
            encoding='utf-8',
        )

        res = self._run_entry(vault, ['journey', '--json'], env)
        self.assertEqual(res.returncode, 0, res.stderr.decode('utf-8', errors='replace'))
        payload = json.loads(res.stdout.decode('utf-8'))
        closed = {row['month']: row['closed_threads'] for row in payload['months'] if row['closed_threads']}
        self.assertEqual(closed, {'2026-10': 1, '2026-11': 2})
        self.assertEqual(payload['omitted']['undated']['closed_threads'], 1)

    def test_a_daily_note_of_the_user_counts_and_a_receipt_view_does_not(self):
        _, vault, _, env = self._make_vault()

        def counts():
            self.assertEqual(self._run_entry(vault, ['sync'], env).returncode, 0)
            payload = json.loads(self._run_entry(vault, ['journey'], env).stdout)
            return payload['totals']['notes'], payload['omitted']['undated']['notes'], payload['totals']['receipts']

        self.assertEqual(self._run_entry(vault, ['preferences', '--daily-layout', 'flat'], env).returncode, 0)
        dated, undated, receipts = counts()
        (vault / 'daily').mkdir(exist_ok=True)
        (vault / 'daily/2026-08-10.md').write_text('---\ncreated: 2026-08-10\n---\nAğustos günlüğü.\n', encoding='utf-8')
        (vault / 'daily/2026-08-11.md').write_text('Tarih alanı olmayan günlük.\n', encoding='utf-8')
        _write_receipt(vault, 'gunluk-1', 'Örnek iş bitti.', ['daily/2026-08-10.md'], '2026-09-12T10:00:00+00:00')
        self.assertEqual(counts(), (dated + 1, undated + 1, receipts + 1))
        view = vault / 'daily/2026-09-12.md'
        self.assertIn('receipt-index', view.read_text(encoding='utf-8'))
        # The view stays out after a hand edit took the header that names it as generated.
        view.write_text('---\ncreated: 2026-09-12\n---\nElle değişti.\n', encoding='utf-8')
        self.assertEqual(counts(), (dated + 1, undated + 1, receipts + 1))


if __name__ == '__main__':
    unittest.main()
