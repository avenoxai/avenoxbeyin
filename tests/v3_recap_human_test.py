"""Plain-language Turkish daily summary for `recap --human [--days N]` (#970).

Synthetic fixtures only.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python, snapshot


FORBIDDEN_JARGON = (
    'refs_withheld',
    'undated_omitted',
    'stale_count',
    'recent_missing_receipts',
    'open_tasks',
    'dead-weight',
    'missing_source_omitted',
    'summary_withheld',
    'source_sync',
    'view_conflicts',
    'over_limit',
    'due_at',
)


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_receipt_file(vault: Path, event_id: str, summary: str, refs: list[str],
                        created_at: str, session: str | None = None, harness: str = 'codex'):
    receipts_dir = vault / 'receipts'
    receipts_dir.mkdir(parents=True, exist_ok=True)
    metadata = {
        'kind': 'receipt',
        'event_id': event_id,
        'harness': harness,
        'refs': refs,
        'visibility': 'internal',
        'created_at': created_at,
    }
    if session is not None:
        metadata['session'] = session
    filename = hashlib.sha256(event_id.encode('utf-8')).hexdigest() + '.md'
    body = '---\n' + json.dumps(metadata, ensure_ascii=False, indent=2) + '\n---\n' + summary + '\n'
    (receipts_dir / filename).write_text(body, encoding='utf-8')


def _section_text(output: str, heading: str, next_heading: str | None = None) -> str:
    start = output.index(heading) + len(heading)
    if next_heading is None:
        return output[start:]
    end = output.index(next_heading, start)
    return output[start:end]


class RecapHumanDailySummaryTest(unittest.TestCase):
    def _make_vault(self):
        tmp = ScratchDirectory(prefix='v3-recap-human-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault, state = root / 'vault', root / 'state'
        vault.mkdir()
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        env['BEYIN_UPDATES_OFF'] = '1'
        installed = install(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        return root, vault, state, env

    def _run_entry(self, vault: Path, args: list[str], env: dict[str, str]):
        return run_python(vault / 'beyin.py', args, vault, env)

    def _assert_no_jargon(self, text: str):
        for term in FORBIDDEN_JARGON:
            self.assertNotIn(term, text, f'Unexpected internal jargon {term!r} in output:\n{text}')

    def test_acceptance_970_plain_turkish_three_headings_no_jargon(self):
        """Fresh vault: 2 receipts (distinct sessions), 1 open task, 1 broken note."""
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/rapor.md').write_text('# Rapor\n\nHaftalık rapor taslağı.\n', encoding='utf-8')
        (vault / 'notes/plan.md').write_text('# Plan\n\nQ4 hedefleri.\n', encoding='utf-8')
        # Broken/unreadable note (invalid frontmatter revision)
        (vault / 'notes/bozuk-not.md').write_text(
            '---\nrevision: invalid\n---\nBozuk not metni.\n',
            encoding='utf-8',
        )

        now_iso = datetime.now(timezone.utc).isoformat()
        earlier_iso = datetime.now().astimezone().replace(hour=0, minute=0, second=0).isoformat()
        _write_receipt_file(
            vault, 'ev-sess-1', 'Rapor taslağı güncellendi', ['notes/rapor.md'],
            earlier_iso, session='sess-alpha',
        )
        _write_receipt_file(
            vault, 'ev-sess-2', 'Plan hedefleri netleştirildi', ['notes/plan.md'],
            now_iso, session='sess-beta',
        )

        task_req = vault / 'task-req.json'
        task_req.write_text(json.dumps({
            'source': 'tasks/teklif-gonder.md',
            'text': 'Müşteri teklifini son kez gözden geçir ve gönder.',
            'metadata': {
                'id': 'task-teklif-1',
                'title': 'Teklif dosyasını gönder',
                'kind': 'task',
                'revision': 1,
                'status': 'active',
                'owner': 'kullanici',
                'visibility': 'internal',
            },
        }, ensure_ascii=False), encoding='utf-8')
        created = self._run_entry(vault, ['task-create', '--file', str(task_req)], env)
        self.assertEqual(created.returncode, 0, created.stderr.decode('utf-8', errors='replace'))
        task_req.unlink()

        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(done.stderr, b'')
        text = done.stdout.decode('utf-8')

        self._assert_no_jargon(text)
        self.assertIn('Bugün yapılanlar', text)
        self.assertIn('Bekleyenler', text)
        self.assertIn('Sizden beklenen', text)

        sec_done = _section_text(text, 'Bugün yapılanlar', 'Bekleyenler')
        sec_pending = _section_text(text, 'Bekleyenler', 'Sizden beklenen')
        sec_attention = _section_text(text, 'Sizden beklenen')

        self.assertIn('Rapor taslağı güncellendi', sec_done)
        self.assertIn('notes/rapor.md', sec_done)
        self.assertIn('Plan hedefleri netleştirildi', sec_done)
        self.assertIn('notes/plan.md', sec_done)
        self.assertNotIn(' / (', sec_done)

        self.assertIn('Teklif dosyasını gönder', sec_pending)

        self.assertIn('notes/bozuk-not.md', sec_attention)
        # No raw body from broken note leaked
        self.assertNotIn('Bozuk not metni', text)

    def test_indexed_numbered_note_is_not_listed_as_unreadable(self):
        """A numbered name beside its name is indexed; only a broken note asks the person to act."""
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/Sezon.md').write_text('# Sezon\n\nBirinci sezon.\n', encoding='utf-8')
        (vault / 'notes/Sezon 2.md').write_text('# Sezon 2\n\nİkinci sezon.\n', encoding='utf-8')
        (vault / 'notes/bozuk-not.md').write_text('---\nrevision: invalid\n---\nBozuk.\n', encoding='utf-8')
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        sec_attention = _section_text(done.stdout.decode('utf-8'), 'Sizden beklenen')
        self.assertIn('notes/bozuk-not.md', sec_attention)
        self.assertNotIn('Sezon 2.md', sec_attention)

    def test_same_session_receipts_grouped_and_evidence_status_privacy_safe(self):
        """Receipts in the same session merge to one line; private and missing refs handled cleanly."""
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/acik.md').write_text('# Açık\n\nAçık kayıt.\n', encoding='utf-8')
        (vault / 'notes/gizli.md').write_text(
            '---\nvisibility: private\n---\nGizli içerik.\n',
            encoding='utf-8',
        )

        now = datetime.now().astimezone().replace(hour=12, minute=30)
        _write_receipt_file(
            vault, 'ev-g1', 'İlk adım tamamlandı', ['notes/acik.md'],
            (now - timedelta(minutes=10)).isoformat(), session='sess-same',
        )
        _write_receipt_file(
            vault, 'ev-g2', 'İkinci adım eklendi', ['notes/acik.md'],
            (now - timedelta(minutes=2)).isoformat(), session='sess-same',
        )
        _write_receipt_file(
            vault, 'ev-priv', 'Gizli özet sızmamalı', ['notes/gizli.md'],
            (now - timedelta(minutes=1)).isoformat(), session='sess-priv',
        )
        _write_receipt_file(
            vault, 'ev-miss', 'Silinmiş kaynakla iş', ['notes/artik-yok.md'],
            now.isoformat(), session='sess-miss',
        )

        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        text = done.stdout.decode('utf-8')
        self._assert_no_jargon(text)

        sec_done = _section_text(text, 'Bugün yapılanlar', 'Bekleyenler')
        bullets = [line for line in sec_done.splitlines() if line.strip().startswith('- ')]
        # 3 sessions total: sess-same (merged 1 line), sess-priv (1 line), sess-miss (1 line)
        self.assertEqual(len(bullets), 3, sec_done)
        merged_line = next(b for b in bullets if 'İlk adım tamamlandı' in b)
        self.assertIn('İkinci adım eklendi', merged_line)
        self.assertNotIn('Gizli özet sızmamalı', text)
        self.assertNotIn('notes/gizli.md', text)
        self.assertNotIn('Summary withheld', text)
        self.assertIn('özel kaynak', sec_done.lower())
        self.assertIn('bulunamıyor', sec_done.lower())

    def test_threads_next_inbox_over_limit_and_overdue_task(self):
        """Threads Next lines, unprocessed inbox items, over-limit file, and overdue task route cleanly."""
        _, vault, _, env = self._make_vault()
        comp = vault / '🔮 850-Companion'
        comp.mkdir(parents=True, exist_ok=True)
        (comp / 'Threads.md').write_text(
            '# Threads\n\n'
            '## Active Threads\n'
            '### Bütçe Planlaması\n'
            '**Status:** Aktif\n'
            '**Next:** Yönetici onayını al ve tabloyu paylaş\n\n'
            '```markdown\n'
            '### Fenced Example\n'
            '**Next:** Bu örnek satır görünmemeli\n'
            '```\n\n'
            '## Closed Threads\n'
            '### Eski Konu\n'
            '**Next:** Kapalı konu görünmemeli\n',
            encoding='utf-8',
        )
        # Over-limit Last-Session.md (> 3000 chars default limit)
        (comp / 'Last-Session.md').write_text(
            '# Last Session\n\n' + ('Uzun oturum kartı metni. ' * 200) + '\n',
            encoding='utf-8',
        )

        # Inbox: 1 unprocessed note + 1 already-processed yakala note
        inbox_dir = vault / 'inbox'
        inbox_dir.mkdir()
        (inbox_dir / 'ham-fikir.md').write_text('# Ham fikir\n\nSonra işlenecek.\n', encoding='utf-8')
        (inbox_dir / 'islenmis.md').write_text(
            '---\ntur: yakala\ndurum: islendi\n---\nİşlenmiş kaynak.\n',
            encoding='utf-8',
        )

        (inbox_dir / 'private.md').write_text('---\nvisibility: private\n---\nPrivate', encoding='utf-8')
        sensitive = inbox_dir / 'Müşteriler'
        sensitive.mkdir()
        (sensitive / 'one.md').write_text('Sensitive', encoding='utf-8')

        # Overdue open task + closed overdue task (closed must NOT appear)
        tasks_dir = vault / 'tasks'
        tasks_dir.mkdir(parents=True, exist_ok=True)
        (tasks_dir / 'geciken.md').write_text(
            '---\n'
            'id: task-overdue-1\n'
            'kind: task\n'
            'title: Fatura ödemesini tamamla\n'
            'status: active\n'
            'due_at: 2020-01-15\n'
            'revision: 1\n'
            'visibility: internal\n'
            '---\nÖdeme takibi.\n',
            encoding='utf-8',
        )
        (tasks_dir / 'tamamlanmis.md').write_text(
            '---\n'
            'id: task-closed-1\n'
            'kind: task\n'
            'title: Kapalı eski görev\n'
            'status: done\n'
            'due_at: 2020-01-10\n'
            'revision: 1\n'
            'visibility: internal\n'
            '---\nBitti.\n',
            encoding='utf-8',
        )

        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        text = done.stdout.decode('utf-8')
        self._assert_no_jargon(text)

        sec_pending = _section_text(text, 'Bekleyenler', 'Sizden beklenen')
        sec_attention = _section_text(text, 'Sizden beklenen')

        self.assertIn('Bütçe Planlaması', sec_pending)
        self.assertIn('Yönetici onayını al ve tabloyu paylaş', sec_pending)
        self.assertNotIn('Bu örnek satır görünmemeli', text)
        self.assertNotIn('Kapalı konu görünmemeli', text)
        self.assertIn('1 not', sec_pending)

        self.assertIn('Last-Session.md', sec_attention)
        self.assertIn('karakter', sec_attention)
        self.assertIn('Fatura ödemesini tamamla', sec_attention)
        self.assertIn('2020-01-15', sec_attention)
        self.assertNotIn('Kapalı eski görev', text)

    def test_the_map_moc_writes_into_a_task_folder_is_no_open_task(self):
        """`moc --folder tasks` made recap and triage announce the map itself as work to do."""
        _, vault, _, env = self._make_vault()
        note = '---\nkind: task\ntitle: {}\nstatus: active\nupdated: 2026-12-20\n---\nGövde.\n'
        for folder in ('tasks', 'Görevler'):
            (vault / folder).mkdir(parents=True, exist_ok=True)
            (vault / folder / 'kira.md').write_text(note.format(folder + ' kira'), encoding='utf-8')
        # The reader's own task keeps its place, whatever its name.
        (vault / 'Görevler/Harita').mkdir()
        (vault / 'Görevler/Harita/MOC.md').write_text(note.format('Haritayı düzenle'), encoding='utf-8')
        for args in (['--folder', 'tasks'], ['--folder', 'Görevler', '--file', 'Liste.md']):
            done = self._run_entry(vault, ['moc', *args], env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        pending = _section_text(done.stdout.decode('utf-8'), 'Bekleyenler', 'Sizden beklenen')
        self.assertEqual(sorted(re.findall(r'Açık görev: "([^"]+)"', pending)),
                         ['Görevler kira', 'Haritayı düzenle', 'tasks kira'])
        done = self._run_entry(vault, ['triage'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        tasks = json.loads(done.stdout.decode('utf-8'))['tasks']
        self.assertEqual((tasks['open_count'], tasks['undated_tasks']), (3, []))

    def test_a_due_date_that_is_no_iso_date_is_named_instead_of_ignored(self):
        """Such a task never becomes due and the page said nothing needed attention. `24.12.2020` is read."""
        _, vault, _, env = self._make_vault()
        (vault / 'tasks').mkdir(parents=True, exist_ok=True)
        for name, field in (('Kira öde', 'due_at: 24.13.2020'), ('Dişçiyi ara', 'due: 24 Aralık 2020'),
                            ('Balkonu boya', 'due_at: yakında'), ('Rafı tak', 'due_at:'),
                            ('Şablon', 'due_at: "{{date:YYYY-MM-DD}}"'), ('Pasaport', 'due_at: 2999-01-31'),
                            ('Vize', 'due_at: <% tp.date.now("YYYY-MM-DD", 7) %>')):
            (vault / 'tasks' / (name + '.md')).write_text(
                f'---\nkind: task\ntitle: {name}\nstatus: active\n{field}\n---\nGövde.\n', encoding='utf-8')
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        text = done.stdout.decode('utf-8')
        self._assert_no_jargon(text)
        attention = _section_text(text, 'Sizden beklenen')
        self.assertIn('"Kira öde" görevinin son tarihi okunamıyor (24.13.2020)', attention)
        self.assertIn('"Dişçiyi ara" görevinin son tarihi okunamıyor (24 Aralık 2020)', attention)
        self.assertEqual(attention.count('okunamıyor'), 2, attention)
        self.assertNotIn('bir sorun görünmüyor', attention)

    def test_a_day_first_due_is_read_like_due_at(self):
        _, vault, _, env = self._make_vault()
        (vault / 'tasks').mkdir(parents=True, exist_ok=True)
        for name, field in (('Kira öde', 'due_at: 24.12.2020'), ('Dişçiyi ara', 'due: 24.12.2020')):
            (vault / 'tasks' / (name + '.md')).write_text(
                f'---\nkind: task\ntitle: {name}\nstatus: active\n{field}\n---\nGövde.\n', encoding='utf-8')
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        attention = _section_text(done.stdout.decode('utf-8'), 'Sizden beklenen')
        for name in ('Kira öde', 'Dişçiyi ara'):
            self.assertIn(f'"{name}" görevinin son tarihi 2020-12-24 idi', attention)
        self.assertNotIn('okunamıyor', attention)

    def test_tasks_of_one_day_follow_the_turkish_alphabet(self):
        _, vault, _, env = self._make_vault()
        words = ['Ada', 'Çilek', 'Demir', 'Işık', 'İzmir', 'Öneri', 'Zeytin']
        (vault / 'tasks').mkdir(parents=True, exist_ok=True)
        for due in ('2020-01-15', '2999-01-15'):
            for number, word in enumerate(reversed(words)):
                (vault / 'tasks' / f'{due}-{number}.md').write_text(
                    f'---\nid: gorev-{due}-{number}\nkind: task\ntitle: {word} {due[:4]}\nstatus: active\n'
                    f'due_at: {due}\nrevision: 1\n---\nİş.\n', encoding='utf-8')
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        text = done.stdout.decode('utf-8')
        for year in ('2020', '2999'):
            with self.subTest(year=year):
                self.assertEqual(re.findall(r'"(\w+) ' + year + '"', text), words)

    def test_empty_vault_shows_all_three_headings_with_calm_turkish_sentences(self):
        _, vault, _, env = self._make_vault()
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        text = done.stdout.decode('utf-8')
        self._assert_no_jargon(text)

        sec_done = _section_text(text, 'Bugün yapılanlar', 'Bekleyenler').strip()
        sec_pending = _section_text(text, 'Bekleyenler', 'Sizden beklenen').strip()
        sec_attention = _section_text(text, 'Sizden beklenen').strip()

        self.assertTrue(sec_done, 'Empty done section must still have a calm Turkish sentence')
        self.assertTrue(sec_pending, 'Empty pending section must still have a calm Turkish sentence')
        self.assertTrue(sec_attention, 'Empty attention section must still have a calm Turkish sentence')

    def test_clean_vault_does_not_claim_unchecked_lengths(self):
        """A clean vault must not print the false unchecked-lengths warning (#1243)."""
        _, vault, _, env = self._make_vault()
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        text = done.stdout.decode('utf-8')
        self.assertNotIn('Dosya uzunluklarının tamamı kontrol edilemedi.', text)

    def test_unavailable_thread_source_does_not_report_empty_pending_work(self):
        _, vault, state, env = self._make_vault()
        (state / 'companion-bootstrap.json').write_text('{broken', encoding='utf-8')
        done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(done.returncode, 0, done.stderr)
        section = _section_text(done.stdout.decode('utf-8'), 'Bekleyenler', 'Sizden beklenen')
        self.assertIn('Açık konular kontrol edilemedi.', section)
        self.assertNotIn('bir açık konu, görev ya da gelen kutusu notu görünmüyor', section)

    def test_days_n_flag_and_json_backward_compatibility(self):
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/kaynak.md').write_text('# Kaynak\n\nMetin.\n', encoding='utf-8')

        now = datetime.now(timezone.utc)
        three_days_ago = (now - timedelta(days=3)).isoformat()
        _write_receipt_file(vault, 'ev-old', 'Üç gün önceki çalışma', ['notes/kaynak.md'], three_days_ago, session='s-old')
        _write_receipt_file(vault, 'ev-now', 'Bugünkü çalışma', ['notes/kaynak.md'], now.isoformat(), session='s-now')

        # Default --human is 1 day (today)
        today_only = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(today_only.returncode, 0, today_only.stderr.decode('utf-8', errors='replace'))
        today_text = today_only.stdout.decode('utf-8')
        self.assertIn('Bugün yapılanlar', today_text)
        self.assertIn('Bugünkü çalışma', today_text)
        self.assertNotIn('Üç gün önceki çalışma', today_text)

        # Explicit --days 5 includes both and updates heading
        five_days = self._run_entry(vault, ['recap', '--human', '--days', '5'], env)
        self.assertEqual(five_days.returncode, 0, five_days.stderr.decode('utf-8', errors='replace'))
        five_text = five_days.stdout.decode('utf-8')
        self.assertIn('Son 5 günde yapılanlar', five_text)
        self.assertIn('Bugünkü çalışma', five_text)
        self.assertIn('Üç gün önceki çalışma', five_text)

        # Default piped recap (no --human) and explicit --json keep 7-day classic JSON contract
        for extra in ([], ['--json']):
            with self.subTest(extra=extra):
                raw = self._run_entry(vault, ['recap', *extra], env)
                self.assertEqual(raw.returncode, 0, raw.stderr.decode('utf-8', errors='replace'))
                payload = json.loads(raw.stdout.decode('utf-8'))
                self.assertEqual(payload['status'], 'ok')
                self.assertEqual(payload['timezone'], 'UTC')
                self.assertNotIn('daily_summary', payload)
                self.assertEqual(payload['total'], 2)
                self.assertEqual(sorted(payload['items'][0]), ['created_at', 'refs', 'source', 'summary'])

    def test_write_is_rejected_before_touching_notes(self):
        _, vault, state, env = self._make_vault()
        daily = vault / 'daily' / f'{datetime.now().date()}.md'
        daily.parent.mkdir()
        daily.write_bytes(b'# Before\r\n<!-- beyin-recap:start -->\nPersonal text\n<!-- beyin-recap:end -->\n# After')
        before = snapshot(vault), snapshot(state)
        for flags in ([], ['--human'], ['--json'], ['--human', '--json']):
            with self.subTest(flags=flags):
                result = self._run_entry(vault, ['recap', *flags, '--write'], env)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b'--write', result.stderr)
                self.assertEqual(result.stdout, b'')
                self.assertEqual((snapshot(vault), snapshot(state)), before)

    def test_display_leaves_flat_vault_intact_and_defers_journal_replay(self):
        _, vault, state, env = self._make_vault()
        layout = self._run_entry(vault, ['preferences', '--daily-layout', 'flat'], env)
        self.assertEqual(layout.returncode, 0, layout.stderr)
        (vault / 'notes').mkdir(exist_ok=True)
        (vault / 'notes/visible.md').write_text('Visible', encoding='utf-8')
        stamp = datetime.now().astimezone().isoformat()
        _write_receipt_file(vault, 'new', 'Public work', ['notes/visible.md'], stamp)
        # A reference to a managed view also exercises durable quarantine markers.
        _write_receipt_file(vault, 'derived', 'Derived work', ['daily/v3/2026-01-01.md'], stamp)
        before = snapshot(vault)
        agent_env = dict(env, BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1')
        result = self._run_entry(vault, ['recap', '--human'], agent_env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b'Public work', result.stdout)
        self.assertNotIn(b'Derived work', result.stdout)
        self.assertEqual(snapshot(vault), before)

        journal = state / 'markdown-journal' / 'pending.json'
        journal.write_text(json.dumps({'source': 'notes/new.md', 'old_hash': None,
                                       'kind': 'note', 'content': 'User draft'}), encoding='utf-8')
        result = self._run_entry(vault, ['recap', '--human'], env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'sync', result.stderr)
        self.assertEqual(snapshot(vault), before)
        self.assertTrue(journal.is_file())
        synced = self._run_entry(vault, ['sync'], env)
        self.assertEqual(synced.returncode, 0, synced.stderr)
        self.assertEqual((vault / 'notes/new.md').read_bytes(), b'User draft')
        self.assertTrue((vault / 'daily' / f'{datetime.now().date()}.md').exists())

    def test_non_utf8_stdout_fallback_and_control_char_sanitization(self):
        _, vault, state, env = self._make_vault()
        (vault / 'notes').mkdir(parents=True, exist_ok=True)
        (vault / 'notes/kaynak.md').write_text('# Kaynak\n\nMetin.\n', encoding='utf-8')
        _write_receipt_file(
            vault, 'ev-ctrl', 'Öz\x1b[31met\x07\u202e Şirket', ['notes/kaynak.md'],
            datetime.now(timezone.utc).isoformat(), session='s-ctrl',
        )

        # Direct CLI with strict ASCII stdout encoding must NOT crash with UnicodeEncodeError
        ascii_env = dict(env, PYTHONIOENCODING='ascii:strict')
        done = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
             '--vault', str(vault), '--state', str(state), 'recap', '--human'],
            cwd=vault, env=ascii_env, capture_output=True, timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        ascii_out = done.stdout.decode('ascii')
        self.assertIn('Bugun yapilanlar', ascii_out)
        self.assertIn('Bekleyenler', ascii_out)
        self.assertIn('Sizden beklenen', ascii_out)
        self.assertNotIn('\x1b', ascii_out)
        self.assertNotIn('\x07', ascii_out)

        # Also check UTF-8 mode strips control/bidi chars cleanly while keeping Turkish letters
        utf8_done = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(utf8_done.returncode, 0, utf8_done.stderr.decode('utf-8', errors='replace'))
        utf8_out = utf8_done.stdout.decode('utf-8')
        self.assertFalse(any(ch in utf8_out for ch in '\x1b\x07\u202e'))
        self.assertIn('Şirket', utf8_out)

        # Direct stream wrapper fallback test without reconfigure()
        recap_mod = _load_module('v3_recap_stream', ROOT / 'template/.claude/scripts/beyin_v3_recap.py')
        buf = io.BytesIO()
        strict_stream = io.TextIOWrapper(buf, encoding='ascii', errors='strict')
        recap_mod.write_human_output('## Bugün yapılanlar\n- Şirket özeti.\n', stream=strict_stream)
        strict_stream.flush()
        written = buf.getvalue().decode('ascii')
        self.assertIn('Bugun yapilanlar', written)
        self.assertIn('Sirket ozeti', written)

    def test_skill_doc_mentions_recap_human(self):
        skill = (ROOT / 'template/.agents/skills/beyin/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('recap --human', skill)
        self.assertIn('bugün ne yapıldığı', skill.lower())
        self.assertIn('nerede kalındığı', skill.lower())
        instructions = next(line for line in skill.splitlines() if 'recap --human' in line)
        self.assertNotIn('--write', instructions)
        self.assertIn('recap --days 7', instructions)


    @unittest.skipIf(os.name == 'nt', 'requires a POSIX pseudo-terminal')
    def test_installed_recap_transliterates_on_ascii_terminal(self):
        import errno
        import pty

        _, vault, _, env = self._make_vault()
        reader, writer = pty.openpty()
        with subprocess.Popen(
            [sys.executable, str(vault / 'beyin.py'), 'recap', '--human'],
            cwd=vault, env=dict(env, PYTHONIOENCODING='ascii:strict'),
            stdout=writer, stderr=subprocess.PIPE,
        ) as process:
            os.close(writer)
            chunks = []
            try:
                while chunk := os.read(reader, 65536):
                    chunks.append(chunk)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
            finally:
                os.close(reader)
            _, stderr = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn(b'## Bugun yapilanlar', b''.join(chunks))

    def test_private_paths_and_private_receipt_body_never_enter_human_or_daily(self):
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(exist_ok=True)
        (vault / 'notes/private-path-marker.md').write_text(
            '---\nvisibility: private\nrevision: invalid\n---\nPRIVATE NOTE BODY\n', encoding='utf-8')
        (vault / 'notes/visible.md').write_text('# Visible\n', encoding='utf-8')
        comp = vault / '🔮 850-Companion'
        comp.mkdir(exist_ok=True)
        (comp / 'Last-Session.md').write_text(
            '---\nvisibility: private\n---\n' + 'PRIVATE COMPANION BODY\n' * 200, encoding='utf-8')
        stamp = datetime.now().replace(hour=12, minute=0, second=0).astimezone().isoformat()
        _write_receipt_file(vault, 'private-receipt', 'PRIVATE RECEIPT BODY', ['notes/visible.md'], stamp)
        receipt = vault / 'receipts' / (hashlib.sha256(b'private-receipt').hexdigest() + '.md')
        receipt.write_text(receipt.read_text(encoding='utf-8').replace('"internal"', '"private"'), encoding='utf-8')
        for flags in (['--human'], ['--human', '--since', stamp[:10]]):
            result = self._run_entry(vault, ['recap', *flags], env)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = result.stdout.decode('utf-8')
            if flags == ['--human']:
                self.assertIn('Özet eksik olabilir.', output)
            for marker in ('private-path-marker', 'Last-Session.md', 'PRIVATE NOTE BODY',
                           'PRIVATE COMPANION BODY', 'PRIVATE RECEIPT BODY'):
                with self.subTest(flags=flags, marker=marker):
                    self.assertNotIn(marker, output)
            self.assertFalse((vault / 'daily').exists())

    def test_private_sources_do_not_consume_limit_or_supply_receipt_evidence(self):
        _, vault, state, env = self._make_vault()
        notes = vault / 'notes'
        notes.mkdir(exist_ok=True)
        (notes / 'visible.md').write_text('Public', encoding='utf-8')
        stamp = datetime.now().astimezone().isoformat()
        for ident in ('a-public', 'z-private'):
            _write_receipt_file(vault, ident, ident, ['notes/visible.md'], stamp)
        digest = hashlib.sha256(b'z-private').hexdigest()
        receipt = vault / 'receipts' / f'{digest}.md'
        receipt.write_text(receipt.read_text(encoding='utf-8').replace('"internal"', '"private"'), encoding='utf-8')
        result = self._run_entry(vault, ['recap', '--human', '--limit', '1'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b'a-public', result.stdout)
        self.assertNotIn(b'z-private', result.stdout)
        _write_receipt_file(vault, 'nested', 'HIDDEN RECEIPT CLAIM', [f'receipts/{digest}.md'], stamp)
        nested = hashlib.sha256(b'nested').hexdigest()
        _write_receipt_file(vault, 'indirect', 'INDIRECT PRIVATE CLAIM', [f'receipts/{nested}.md'], stamp)
        _write_receipt_file(vault, 'gone', 'UNVERIFIABLE CLAIM', ['notes/removed.md'], stamp)
        result = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        for marker in (digest.encode(), nested.encode(), b'HIDDEN RECEIPT CLAIM', b'INDIRECT PRIVATE CLAIM',
                       b'UNVERIFIABLE CLAIM'):
            self.assertNotIn(marker, result.stdout)
        (state / 'index.json').write_text('{broken', encoding='utf-8')
        refused = self._run_entry(vault, ['recap', '--human'], env)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, b'')

    def test_recap_keeps_harness_sessions_distinct_and_labels_receipt_claims(self):
        _, vault, _, env = self._make_vault()
        (vault / 'notes').mkdir(exist_ok=True)
        (vault / 'notes/visible.md').write_text('# Visible\n', encoding='utf-8')
        stamp = datetime.now().replace(hour=12, minute=0, second=0).astimezone().isoformat()
        for harness in ('codex', 'claude'):
            _write_receipt_file(vault, harness, f'Çalışma {harness}', ['notes/visible.md'], stamp,
                                session='shared', harness=harness)
        yesterday = (datetime.fromisoformat(stamp) - timedelta(days=1)).isoformat()
        _write_receipt_file(vault, 'earlier', 'Dünkü iş', ['notes/visible.md'], yesterday,
                            session='shared', harness='codex')
        result = self._run_entry(vault, ['recap', '--human', '--days', '2'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = result.stdout.decode('utf-8')
        self.assertIn(f'{yesterday[:10]} tarihinde: Dünkü iş (', text)
        self.assertIn('tarihinde: Çalışma codex (', text)
        self.assertIn('tarihinde: Çalışma claude (', text)
        self.assertIn('Bağımsız olarak doğrulanmamıştır.', text)

    def test_turkish_thread_comparison_and_closed_task_status(self):
        _, vault, _, env = self._make_vault()
        comp = vault / '🔮 850-Companion'
        comp.mkdir(exist_ok=True)
        (comp / 'Threads.md').write_text(
            '## Active Threads\n### İŞ TAKİBİ\n**Next:** IŞIĞI AÇ\n'
            '### iş takibi\n**Next:** ışığı aç\n', encoding='utf-8')
        (vault / 'tasks').mkdir(exist_ok=True)
        (vault / 'tasks/one.md').write_text(
            '---\nkind: task\ntitle: BODY CLOSED MARKER\nstatus: active\n---\nStatus: BİTTİ\n',
            encoding='utf-8')
        (vault / 'tasks/two.md').write_text(
            '---\nkind: task\ntitle: RETIRED MARKER\nstatus: superseded\n---\nOld task.\n',
            encoding='utf-8')
        for name, indent in (('three', '    '), ('four', '\t')):
            (vault / f'tasks/{name}.md').write_text(
                f'---\nkind: task\ntitle: EXAMPLE {name}\nstatus: active\ndue_at: 2026-01-05\n---\n'
                f'Şablonda şu satır olacak:\n\n{indent}status: done\n\nDaha yapılmadı.\n', encoding='utf-8')
        result = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout.decode('utf-8')
        self.assertIn('EXAMPLE three', output)
        self.assertIn('EXAMPLE four', output)
        self.assertEqual(output.count('sıradaki adım'), 1, output)
        self.assertNotIn('BODY CLOSED MARKER', output)
        self.assertNotIn('RETIRED MARKER', output)

    def _pending(self, threads):
        _, vault, _, env = self._make_vault()
        comp = vault / '🔮 850-Companion'
        comp.mkdir(exist_ok=True)
        (comp / 'Threads.md').write_text(threads, encoding='utf-8')
        result = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = result.stdout.decode('utf-8')
        self._assert_no_jargon(text)
        return _section_text(text, 'Bekleyenler', 'Sizden beklenen')

    def test_open_work_lines_reach_the_summary(self):
        pending = self._pending(
            '## Active Threads\n'
            '### Düz satır\nAçık: faturayı gönder\nAçık: ikinci satır\n'
            '### Kalın satır\n- **Açık iş:** tabloyu paylaş\n'
            '### İngilizce\n**Open**: call the bank\n'
            '### İki nokta dışarıda\n**Next step**: raporu yaz\n'
            '### İkisi de var\nAçık: gölgede kalan\n**Next:** asıl adım\n'
            '### Boş adım\n**Next:** yok\nAçık: gerçek iş\n'
            '### Bitmiş\n**Açık:** kalmadı.\n'
            '### Benzer sözcük\n**Açıklama:** bu bir iş değil\nAçık kaynak: MIT\n'
            '## Closed Threads\n### Eski\nAçık: kapalı konu\n')
        for line in ('"Düz satır" için açık kalan iş: faturayı gönder',
                     '"Kalın satır" için açık kalan iş: tabloyu paylaş',
                     '"İngilizce" için açık kalan iş: call the bank',
                     '"İki nokta dışarıda" için sıradaki adım: raporu yaz',
                     '"İkisi de var" için sıradaki adım: asıl adım',
                     '"Boş adım" için açık kalan iş: gerçek iş'):
            self.assertIn(line, pending)
        for text in ('ikinci satır', 'gölgede kalan', 'Bitmiş', 'Benzer sözcük', 'kapalı konu'):
            self.assertNotIn(text, pending)

    def test_a_topic_under_a_decorated_active_heading_reaches_the_summary(self):
        pending = self._pending('# Threads\n## 🟢 Aktif Konular\n### Taşınma\n**Next:** kolileri say\n'
                                '## 🔒 Kapalı Konular\n### Eski\n**Next:** kapalı konu\n')
        self.assertIn('"Taşınma" için sıradaki adım: kolileri say', pending)
        self.assertNotIn('kapalı konu', pending)

    def test_steps_below_a_label_that_stands_alone_reach_the_summary(self):
        pending = self._pending(
            '## Active Threads\n'
            '### Kalın etiket\n**Durum:** 🟢 Aktif\n\n**Sonraki adım:**\n- Vanayı pazartesi\n  yeniden ölç\n- Depoya sor\n'
            '### Düz etiket\nSonraki adım:\n\n1. Teklifi oku\n2. Yanıtla\n'
            '### İki nokta dışarıda\n**Next**:\n* Call the bank\n'
            '### Açık liste\n**Açık:**\n- [x] Biten madde\n- [ ] Alan adını yenile\n'
            '### Alt satır\n**Sonraki adım:**\nFaturayı gönder\n'
            '### Madde etiket\n- **Sonraki adım:**\n\t- Raporu yaz\n- Komşu madde\n'
            '### Boş madde etiket\n- **Sonraki adım:**\n- Komşu not\n- **Açık:** gerçek iş\n'
            '### Boş adım\n**Sonraki adım:**\n\n**Açık:** formu düzelt\n'
            '### Yalnız etiket\n**Sonraki adım:**\n'
            '### Girintili liste\n**Sonraki adım:**\n    - Anahtarı al\n    - Kapıyı aç\n'
            '### Sekmeli liste\n**Sonraki adım:**\n\n\t- Boyayı seç\nNot: başka satır\n'
            '### Kalın sözcük\n**Sonraki adım:**\n- **Pompa** için ölçüm yap\n'
            '### Başka etiket\n**Next:**\nDurum: beklemede\n\n**Açık:**\n- **Dosyalar:** a.md\n'
            '### Başka bölüm\n**Next:**\n#### Geçmiş\n- 2026-12-01: ilk kayıt\n'
            '## Closed Threads\n### Eski\n**Next:**\n- kapalı adım\n')
        for line in ('"Kalın etiket" için sıradaki adım: Vanayı pazartesi yeniden ölç.',
                     '"Düz etiket" için sıradaki adım: Teklifi oku.',
                     '"İki nokta dışarıda" için sıradaki adım: Call the bank.',
                     '"Açık liste" için açık kalan iş: Alan adını yenile.',
                     '"Alt satır" için sıradaki adım: Faturayı gönder.',
                     '"Madde etiket" için sıradaki adım: Raporu yaz.',
                     '"Girintili liste" için sıradaki adım: Anahtarı al.',
                     '"Sekmeli liste" için sıradaki adım: Boyayı seç.',
                     '"Kalın sözcük" için sıradaki adım: Pompa için ölçüm yap.',
                     '"Boş madde etiket" için açık kalan iş: gerçek iş.',
                     '"Boş adım" için açık kalan iş: formu düzelt.'):
            self.assertIn(line, pending)
        for text in ('*', 'Biten madde', 'Komşu', 'Yalnız etiket', 'Başka etiket', 'Başka bölüm', 'kapalı adım'):
            self.assertNotIn(text, pending)

    def test_every_item_companion_compact_carried_is_listed(self):
        carried = ''.join(f'- Açık: iş {n:02d} (ek: tablo) (kart: 2026-12-0{n % 9 + 1} 10:00; arşiv: `a/b.md`)\n'
                          for n in range(17))
        pending = self._pending("## Active Threads\n### Last-Session'dan taşınan açık işler\n" + carried)
        self.assertEqual(pending.count('- Önceki oturumdan açık kalan iş: iş '), 15, pending)
        self.assertIn('açık kalan iş: iş 00 (ek: tablo).', pending)
        self.assertIn('- Önceki oturumlardan 2 açık iş daha bulunuyor.', pending)
        self.assertNotIn('arşiv:', pending)

    def test_task_with_turkish_closed_status_is_not_pending(self):
        _, vault, _, env = self._make_vault()
        (vault / 'tasks').mkdir(exist_ok=True)
        (vault / 'tasks/kapali.md').write_text(
            '---\nkind: task\ntitle: KAPALI ISARETI\nstatus: kapalı\n---\nEski.\n', encoding='utf-8')
        result = self._run_entry(vault, ['recap', '--human'], env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('KAPALI ISARETI', result.stdout.decode('utf-8'))

    def test_direct_json_wins_over_human_and_disallows_write(self):
        _, vault, state, env = self._make_vault()
        cli = ROOT / 'scripts/beyin_v3.py'
        argv = ['--vault', vault, '--state', state, '--json', 'recap', '--human']
        result = run_python(cli, argv, vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload['timezone'], 'UTC')
        self.assertNotIn('daily_summary', payload)
        flagged_write = run_python(cli, [*argv, '--write'], vault, env)
        self.assertNotEqual(flagged_write.returncode, 0, flagged_write.stdout)
        self.assertFalse((vault / 'daily').exists())


if __name__ == '__main__':
    unittest.main()
