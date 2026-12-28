"""#962: never-seen clients share a single line unless doctor has a warning for them."""
import unittest
from v3_entry_test import InstalledCase, load_entry
ALL_CLIENTS = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')
SUMMARY = 'Henüz oturum gözlenmeyen istemciler'

def make_lifecycle(observed):
    return {name: dict(status='observed_metadata', events=['SessionStart']) if name in observed
            else dict(status='never_seen', events=[]) for name in ALL_CLIENTS}

class DoctorUnusedClientsUnitTest(unittest.TestCase):
    entry = load_entry()

    def render(self, result):
        return self.entry.human_result(result, 'doctor', '3.18.0')

    def test_damaged_entry_does_not_imply_a_session(self):
        self.assertIn(SUMMARY + ': codex (1)', self.render({'status': 'never_seen', 'lifecycle': {'codex': None}}))
    def test_never_seen_client_with_stale_hook_path_is_kept_visible(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0,
            'lifecycle': make_lifecycle(observed=('claude',)), 'hook_paths': {'status': 'stale', 'checked': 12,
                'stale': [{'file': '.codex/hooks.json', 'reason': 'unreadable'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'agentSpawn', 'reason': 'other_vault', 'path': '/old'},
                    {'file': '.kiro/hooks/beyin-v3.json', 'event': 'stop', 'reason': 'other_vault', 'path': '/old'}]}})
        lines = text.splitlines()
        self.assertIn('codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', lines)
        self.assertIn('claude: olay görüldü', lines)
        self.assertIn('kiro: henüz oturum gözlenmedi (kanca yolu eski)', lines)
        self.assertIn('Kanca (hook) dosyası okunamadı: .codex/hooks.json. ', text)
        self.assertIn('işaret ediyor (2 eski yol)', text)
        self.assertIn('Henüz oturum gözlenmeyen istemciler: antigravity, hermes, opencode, omp, pi (5)', lines)
    def test_never_seen_client_with_bridge_omp_or_hermes_warning_is_kept_visible(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0,
            'lifecycle': make_lifecycle(observed=('claude',)), 'global_bridge_paths': {'status': 'stale',
                'stale': [{'harness': 'opencode', 'file': '/home/u/.config/opencode/plugin.js'}]},
            'omp_global_hook': {'path': '/home/u/.omp/agent/hooks/pre/beyin-v3.ts', 'stale': True},
            'receipt_coverage': {'total': 0, 'covered': 0, 'ratio': None, 'hermes_without_terminal': 2}})
        lines = text.splitlines()
        self.assertIn('claude: olay görüldü', lines)
        self.assertIn('hermes: henüz oturum gözlenmedi (kapanış sinyali eksik)', lines)
        self.assertIn('opencode: henüz oturum gözlenmedi (genel köprü yolu eski)', lines)
        self.assertIn('omp: henüz oturum gözlenmedi (genel kanca kopyası eski)', lines)
        self.assertIn('Henüz oturum gözlenmeyen istemciler: codex, antigravity, kiro, pi (4)', lines)
    def test_omp_error_and_observed_client_warning(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0,
            'lifecycle': make_lifecycle(observed=('claude',)), 'hook_paths': {'status': 'stale', 'checked': 4,
                'stale': [{'file': '.claude/settings.local.json', 'event': 'SessionStart', 'reason': 'other_vault', 'path': '/old'}],
}, 'omp_global_hook': {'status': 'unavailable', 'error': 'PermissionError'}})
        lines = text.splitlines()
        self.assertIn('claude: olay görüldü (kanca yolu eski)', lines)
        self.assertIn('omp: henüz oturum gözlenmedi (genel kanca denetlenemedi: PermissionError)', lines)
        self.assertIn('Henüz oturum gözlenmeyen istemciler: codex, antigravity, hermes, opencode, kiro, pi (6)', lines)
    def test_control_and_bidi_characters_are_sanitized_in_client_lines(self):
        text = self.render({'status': 'needs_attention', 'pending_events': 0, 'lifecycle': {
                'codex\nfake': {'status': 'observed_metadata', 'events': ['Stop']},
                'omp': {'status': 'never_seen', 'events': []}, 'pi\tclient': {'status': 'never_seen', 'events': []},
}, 'omp_global_hook': {'status': 'unavailable', 'error': 'bad\x1b\u202ehook\nline'}})
        self.assertNotIn('\x1b', text)
        self.assertNotIn('\u202e', text)
        self.assertIn('codex / fake: olay görüldü', text.splitlines())
        self.assertIn('omp: henüz oturum gözlenmedi (genel kanca denetlenemedi: bad??hook / line)', text.splitlines())
        self.assertIn('Henüz oturum gözlenmeyen istemciler: pi client (1)', text.splitlines())

class DoctorUnusedClientsEndToEndTest(InstalledCase):
    def check_clients(self, observed, status, broken=False):
        data = self.doctor()
        self.assertEqual((data['status'], tuple(data['lifecycle'])), (status, ALL_CLIENTS))
        self.assertEqual(data['lifecycle'], make_lifecycle(observed))
        text = self.beyin('doctor', '--human')
        lines = text.splitlines()
        for name in observed:
            self.assertIn(f'{name}: olay görüldü', lines)
        if broken:
            self.assertEqual(data['hook_paths']['status'], 'stale')
            self.assertIn('codex: henüz oturum gözlenmedi (kanca dosyası okunamadı)', lines)
            self.assertNotIn('başka bir kuruluma işaret ediyor', text)  # hook-reconcile cannot repair a typing error
        else:
            self.assertNotIn('henüz oturum gözlenmedi', text)
        unused = [n for n in ALL_CLIENTS if n not in observed and not (broken and n == 'codex')]
        expected = [f"{SUMMARY}: {', '.join(unused)} ({len(unused)})"] if unused else []
        self.assertEqual([line for line in lines if line.startswith(SUMMARY)], expected)

    def test_human_collapses_unused_clients_and_json_stays_full(self):
        self.check_clients([], 'never_seen')
        self.observe('claude')
        self.check_clients(['claude'], 'observed_metadata')
        hooks = self.vault / '.codex/hooks.json'
        before = hooks.read_bytes()
        hooks.write_bytes(b'{broken-json')
        self.check_clients(['claude'], 'needs_attention', broken=True)
        hooks.write_bytes(before)
        self.observe(*ALL_CLIENTS)
        self.check_clients(ALL_CLIENTS, 'observed_metadata')
