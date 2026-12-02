"""#1085: doctor says when Hermes cannot give the local CLI/TUI automatic context."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILE = 'hermes-local-context.json'


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Ctx:
    def __init__(self, **extra):
        self.hooks = {}
        for name, value in extra.items():
            setattr(self, name, value)

    def register_hook(self, name, function):
        self.hooks[name] = function


class HermesLocalContextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load(ROOT / 'template/.claude/scripts/beyin_v3_hermes.py', 'hermes_local_context_module')
        cls.entry = load(ROOT / 'scripts/beyin_entry.py', 'hermes_local_context_entry')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='beyin-hermes-local-')
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.state = Path(self.temp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')

    def recorded(self):
        return json.loads((self.state / FILE).read_text(encoding='utf-8'))

    def test_register_records_whether_hermes_offers_the_local_submission_interface(self):
        self.module.register(Ctx(), vault=self.vault)
        self.assertEqual(self.recorded()['enabled'], False)
        patched = Ctx(is_viewer_submission=lambda: False, submission_cwd=lambda: str(self.vault))
        self.module.register(patched, vault=self.vault)
        self.assertEqual(self.recorded()['enabled'], True)
        self.assertEqual(sorted(patched.hooks), ['on_session_finalize', 'pre_llm_call'])

    def human(self, local_context):
        lifecycle = {'hermes': {'status': 'observed_metadata', 'events': ['SessionStart']}}
        result = {'status': 'observed_metadata', 'pending_events': 0, 'lifecycle': lifecycle,
                  'hook_paths': {'status': 'ok', 'checked': 16}}
        if local_context is not None:
            result['hermes_local_context'] = local_context
        return self.entry.human_result(result, 'doctor', '3.20.0')

    def test_doctor_human_names_the_closed_local_context(self):
        text = self.human({'enabled': False})
        line = next(row for row in text.splitlines() if row.startswith('hermes:'))
        self.assertIn('yerel CLI/TUI otomatik bağlamı kapalı', line)
        self.assertIn('mesaj kanalları etkilenmiyor', line)

    def test_doctor_human_stays_quiet_when_local_context_is_open_or_unknown(self):
        for value in ({'enabled': True}, None, {'enabled': 'x'}):
            with self.subTest(value=value):
                self.assertNotIn('yerel CLI/TUI', self.human(value))


if __name__ == '__main__':
    unittest.main()