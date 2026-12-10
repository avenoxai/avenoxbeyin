"""`beyin.py sohbet kur | kaldir | durum`: registering the chat server in client config files.

Every client location points at temporary folders (HOME, USERPROFILE, APPDATA, LOCALAPPDATA,
CODEX_HOME); the real client settings are never read or written. The module is called directly:
the entry-script dispatch is tested with the server."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_sohbet_kur as kur

CLIENT_ENV = ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME')
# A vault folder name with a space, Turkish letters and an emoji (outside the BMP).
VAULT_NAME = 'Kasa İçi ğüşöç 🧠'
SECRET = 'sk-test-sohbet-kur-0123456789abcdef'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(os.path.realpath(self.tmp.name))
        self.home = self.root / 'home'
        self.home.mkdir()
        environ = clean_environ(HOME=str(self.home), USERPROFILE=str(self.home),
                                APPDATA=str(self.home / 'AppData' / 'Roaming'),
                                LOCALAPPDATA=str(self.home / 'AppData' / 'Local'))
        environ.start()
        self.addCleanup(environ.stop)
        for key in CLIENT_ENV:
            os.environ.pop(key, None)
        platform = patch.object(kur, 'PLATFORM', 'darwin')
        platform.start()
        self.addCleanup(platform.stop)
        # Per-config lock files go to the user's temporary folder: keep them inside this test's root.
        (self.root / 'tmp').mkdir()
        scratch = patch.object(tempfile, 'tempdir', str(self.root / 'tmp'))
        scratch.start()
        self.addCleanup(scratch.stop)
        self.vault = self.make_vault(VAULT_NAME)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.claude = self.home / 'Library' / 'Application Support' / 'Claude' / 'claude_desktop_config.json'
        self.codex = self.home / '.codex' / 'config.toml'
        self.antigravity = self.home / '.gemini' / 'config' / 'mcp_config.json'
        for path in (self.claude, self.codex, self.antigravity):
            path.parent.mkdir(parents=True)

    def make_vault(self, name):
        vault = self.root / name
        (vault / '.claude' / 'scripts').mkdir(parents=True)
        (vault / 'beyin.py').write_text('# stub\n', encoding='utf-8')
        (vault / '.claude' / 'scripts' / 'beyin_v3_sohbet.py').write_text('# stub\n', encoding='utf-8')
        (vault / '.beyin-runtime.json').write_text('{}\n', encoding='utf-8')
        return Path(os.path.realpath(vault))

    def run_main(self, *argv, vault=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = kur.main(list(argv), vault or self.vault, self.state)
        return code, out.getvalue(), err.getvalue()

    def run_json(self, *argv, vault=None):
        code, out, _ = self.run_main(*argv, '--json', vault=vault)
        return code, json.loads(out)

    def lock_dir(self):
        if sys.platform == 'win32':
            return self.home / 'AppData' / 'Local' / 'beyin-v3' / 'sohbet-kilit'
        if sys.platform == 'darwin':
            return self.home / 'Library' / 'Application Support' / 'beyin-v3' / 'sohbet-kilit'
        return self.home / '.local' / 'state' / 'beyin-v3' / 'sohbet-kilit'

    def record(self):
        path = self.state / kur.RECORD
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def entry(self, vault=None, read_only=False):
        return {'command': kur._prefer_console(sys.executable),
                'args': [os.path.join(str(vault or self.vault), 'beyin.py'), 'sohbet', 'calistir']
                + (['--salt-okunur'] if read_only else [])}

    def codex_entry(self, vault=None):
        return self.entry(vault, read_only=True)  # Codex is registered read-only by default

    def backups(self, path):
        return sorted(p.name for p in path.parent.iterdir() if p.name.startswith(path.name + '.bak'))

    def servers(self, path):
        raw = path.read_bytes().decode('utf-8-sig')
        if path.suffix == '.toml':
            return tomllib.loads(raw).get('mcp_servers', {})
        return json.loads(raw).get('mcpServers', {}) if raw.strip() else {}


@contextlib.contextmanager
def python_at(path):
    found = {'path': path, 'state': 'runs', 'version': '3.11', 'identity': kur.python_identity(path)}
    with patch.object(kur, 'find_python', return_value=(found, [])):
        yield


class ListingAndPlanTest(Base):
    def test_kur_without_a_client_lists_and_writes_nothing(self):
        self.claude.write_text('{}\n', encoding='utf-8')
        before = self.claude.read_bytes()
        code, out, _ = self.run_main('kur')
        self.assertEqual(code, 0)
        self.assertIn('Hiçbir istemciye kayıt yapılmadı', out)
        self.assertIn(str(self.claude), out)
        self.assertIn('--istemci claude', out)
        self.assertEqual(self.claude.read_bytes(), before)
        self.assertFalse(self.codex.exists())
        self.assertIsNone(self.record())

    def test_plan_shows_the_change_and_writes_nothing(self):
        self.claude.write_text('{"mcpServers": {}}\n', encoding='utf-8')
        code, result = self.run_json('kur', '--istemci', 'claude', '--istemci', 'codex', '--plan')
        self.assertEqual(code, 0)
        self.assertEqual(result['status'], 'planned')
        self.assertEqual([r['action'] for r in result['clients']], ['add', 'add'])
        self.assertEqual(self.claude.read_text(encoding='utf-8'), '{"mcpServers": {}}\n')
        self.assertFalse(self.codex.exists())
        self.assertIsNone(self.record())
        self.assertEqual(self.backups(self.claude), [])

    def test_human_output_says_to_quit_and_reopen(self):
        code, out, _ = self.run_main('kur', '--istemci', 'claude')
        self.assertEqual(code, 0)
        self.assertIn('tamamen kapatıp yeniden aç', out)
        self.assertNotIn('\u2014', out)
        self.assertNotIn('\u2013', out)

    def test_bad_name_and_unknown_client_are_refused(self):
        code, _, err = self.run_main('kur', '--istemci', 'claude', '--ad', 'bad name')
        self.assertEqual(code, 1)
        self.assertIn('Geçersiz sunucu adı', err)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(kur.main(['kur', '--istemci', 'vscode'], self.vault, self.state), 2)
        self.assertFalse(self.claude.exists())


class JsonClientTest(Base):
    def test_install_writes_the_entry_and_uninstall_restores_every_byte(self):
        # Four-space indent, CRLF, another server holding an env secret, and an app-written key.
        original = ('{\r\n    "mcpServers": {\r\n        "diger": {\r\n            "command": "node",\r\n'
                    '            "env": {"TOKEN": "' + SECRET + '"}\r\n        },\r\n'
                    '        "ikinci": {"command": "uvx", "args": ["x"]}\r\n    },\r\n'
                    '    "preferences": {"tema": "koyu"}\r\n}\r\n').encode('utf-8')
        self.claude.write_bytes(original)
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual(code, 0, result)
        self.assertEqual(result['clients'][0]['action'], 'added')
        servers = self.servers(self.claude)
        self.assertEqual(servers['beyin'], self.entry())
        self.assertEqual(servers['diger']['env']['TOKEN'], SECRET)
        text = self.claude.read_bytes()
        self.assertTrue(text.startswith(original[:original.index(b'"ikinci"')]))
        self.assertEqual(text.count(b'\n'), text.count(b'\r\n'))  # CRLF kept, no bare LF
        self.assertIn(b'\r\n        "beyin": {\r\n            "command": ', text)  # the file's own indent
        code, result = self.run_json('kaldir')
        self.assertEqual(code, 0, result)
        self.assertEqual(result['clients'][0]['action'], 'removed')
        self.assertEqual(self.claude.read_bytes(), original)
        self.assertIsNone(self.record())

    def test_vault_path_with_space_turkish_letters_and_emoji_is_valid_json(self):
        self.run_main('kur', '--istemci', 'claude', '--istemci', 'antigravity')
        for path in (self.claude, self.antigravity):
            args = json.loads(path.read_text(encoding='utf-8'))['mcpServers']['beyin']['args']
            self.assertEqual(args[0], str(self.vault / 'beyin.py'))
            self.assertIn(VAULT_NAME, args[0])

    def test_zero_byte_config_is_used_and_left_empty_again(self):
        self.antigravity.write_bytes(b'')
        code, result = self.run_json('kur', '--istemci', 'antigravity')
        self.assertEqual(code, 0, result)
        self.assertEqual(self.servers(self.antigravity), {'beyin': self.entry()})
        self.run_main('kaldir', '--istemci', 'antigravity')
        self.assertEqual(self.antigravity.read_bytes(), b'')

    def test_utf8_bom_is_kept(self):
        original = '\ufeff{\n  "mcpServers": {\n    "a": {"command": "x"}\n  }\n}\n'.encode('utf-8')
        self.claude.write_bytes(original)
        code, _, _ = self.run_main('kur', '--istemci', 'claude')
        self.assertEqual(code, 0)
        written = self.claude.read_bytes()
        self.assertTrue(written.startswith(b'\xef\xbb\xbf{'))
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry())
        self.run_main('kaldir')
        self.assertEqual(self.claude.read_bytes(), original)

    def test_missing_mcp_servers_key_is_added_and_removed_again(self):
        original = b'{\n  "preferences": {"a": 1}\n}\n'
        self.claude.write_bytes(original)
        self.run_main('kur', '--istemci', 'claude')
        self.assertEqual(self.servers(self.claude), {'beyin': self.entry()})
        self.assertEqual(json.loads(self.claude.read_text(encoding='utf-8'))['preferences'], {'a': 1})
        self.run_main('kaldir')
        self.assertEqual(self.claude.read_bytes(), original)

    def test_absent_file_is_created_private(self):
        code, _, _ = self.run_main('kur', '--istemci', 'claude')
        self.assertEqual(code, 0)
        self.assertEqual(self.servers(self.claude), {'beyin': self.entry()})
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(self.claude.stat().st_mode), 0o600)

    def test_invalid_json_is_left_untouched(self):
        for raw in (b'{"mcpServers": {', b'[1, 2]', b'\xff\xfe{}', b'{"mcpServers": []}'):
            with self.subTest(raw=raw):
                self.claude.write_bytes(raw)
                code, result = self.run_json('kur', '--istemci', 'claude')
                self.assertEqual(code, 1)
                self.assertIn(result['clients'][0]['reason'], ('invalid', 'not_object', 'shape'))
                self.assertEqual(self.claude.read_bytes(), raw)
                self.assertEqual(self.backups(self.claude), [])
                self.assertIsNone(self.record())

    def test_duplicate_name_in_the_file_is_refused(self):
        raw = b'{"mcpServers": {"beyin": {"command": "a"}, "beyin": {"command": "b"}}}'
        self.claude.write_bytes(raw)
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'duplicate'))
        self.assertEqual(self.claude.read_bytes(), raw)

    def test_compact_single_line_file_stays_valid(self):
        original = b'{"mcpServers":{"a":{"command":"x"}},"b":2}'
        self.claude.write_bytes(original)
        self.run_main('kur', '--istemci', 'claude')
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry())
        self.run_main('kaldir')
        self.assertEqual(self.claude.read_bytes(), original)


class OwnershipTest(Base):
    def test_foreign_server_under_the_name_is_kept(self):
        raw = b'{"mcpServers": {"beyin": {"command": "npx", "args": ["baska-sunucu"]}}}\n'
        self.claude.write_bytes(raw)
        code, out, _ = self.run_main('kur', '--istemci', 'claude')
        self.assertEqual(code, 1)
        self.assertIn('başka bir sunucu kullanıyor', out)
        self.assertIn('--ad', out)
        self.assertEqual(self.claude.read_bytes(), raw)
        self.assertIsNone(self.record())
        code, _, _ = self.run_main('kur', '--istemci', 'claude', '--ad', 'beyin-kasa')
        self.assertEqual(code, 0)
        servers = self.servers(self.claude)
        self.assertEqual(servers['beyin'], {'command': 'npx', 'args': ['baska-sunucu']})
        self.assertEqual(servers['beyin-kasa'], self.entry())
        code, _ = self.run_json('kaldir')
        self.assertEqual(code, 0)
        self.assertEqual(self.claude.read_bytes(), raw)

    def test_same_vault_twice_is_idempotent_and_a_second_name_is_refused(self):
        self.run_main('kur', '--istemci', 'claude', '--istemci', 'codex')
        files = {p: p.read_bytes() for p in (self.claude, self.codex)}
        backups = {p: self.backups(p) for p in files}
        code, result = self.run_json('kur', '--istemci', 'claude', '--istemci', 'codex')
        self.assertEqual(code, 0)
        self.assertEqual([r['action'] for r in result['clients']], ['unchanged', 'unchanged'])
        for path, data in files.items():
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(self.backups(path), backups[path])
        code, result = self.run_json('kur', '--istemci', 'claude', '--ad', 'ikinci')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'other_name'))
        self.assertNotIn('ikinci', self.servers(self.claude))

    def test_lost_record_still_recognises_its_own_exact_entry(self):
        self.run_main('kur', '--istemci', 'claude')
        (self.state / kur.RECORD).unlink()
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'unchanged'))
        self.assertIsNotNone(self.record())

    def test_another_vault_needs_replace(self):
        other = self.make_vault('Diğer Kasa')
        with patch.object(kur, '_guard'):
            self.run_main('kur', '--istemci', 'claude', '--istemci', 'codex', vault=other)
        (self.state / kur.RECORD).unlink()  # the other vault's own state folder in real life
        code, result = self.run_json('kur', '--istemci', 'claude', '--istemci', 'codex')
        self.assertEqual(code, 1)
        self.assertEqual([r['reason'] for r in result['clients']], ['other', 'other'])
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry(other))
        code, result = self.run_json('kur', '--istemci', 'claude', '--istemci', 'codex', '--replace')
        self.assertEqual(code, 0, result)
        self.assertEqual([r['action'] for r in result['clients']], ['updated', 'updated'])
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry())
        self.assertEqual(self.servers(self.codex)['beyin'], self.codex_entry())
        self.assertEqual(self.codex.read_text(encoding='utf-8').count(kur.TOML_START), 1)

    def test_user_edited_entry_needs_zorla(self):
        self.run_main('kur', '--istemci', 'claude')
        data = json.loads(self.claude.read_text(encoding='utf-8'))
        data['mcpServers']['beyin']['env'] = {'X': '1'}
        self.claude.write_text(json.dumps(data, indent=2), encoding='utf-8')
        edited = self.claude.read_bytes()
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'changed'))
        code, result = self.run_json('kaldir')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'changed'))
        self.assertEqual(self.claude.read_bytes(), edited)
        code, result = self.run_json('kur', '--istemci', 'claude', '--zorla')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'updated'))
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry())

    def test_kaldir_with_zorla_removes_an_edited_entry(self):
        self.codex.write_bytes(b'model = "x"\n')
        self.run_main('kur', '--istemci', 'codex')
        text = self.codex.read_text(encoding='utf-8').replace('"calistir"]', '"calistir"]\nstartup_timeout_sec = 60')
        self.codex.write_text(text, encoding='utf-8')
        code, result = self.run_json('kaldir', '--zorla')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'removed'), result)
        self.assertNotIn('beyin', self.servers(self.codex))

    def test_entry_replaced_by_someone_else_is_not_removed(self):
        self.run_main('kur', '--istemci', 'claude')
        self.claude.write_text('{"mcpServers": {"beyin": {"command": "npx"}}}', encoding='utf-8')
        code, result = self.run_json('kaldir')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'not_ours'))
        self.assertEqual(self.servers(self.claude), {'beyin': {'command': 'npx'}})
        self.assertIsNone(self.record())

    def test_copied_vault_does_not_take_over_the_record(self):
        self.run_main('kur', '--istemci', 'claude')
        copy = self.make_vault('Kopya')
        code, _, err = self.run_main('kaldir', vault=copy)
        self.assertEqual(code, 1)
        self.assertIn('başka bir kasaya ait', err)
        self.assertIn('beyin', self.servers(self.claude))

    def test_newer_record_schema_is_an_error(self):
        (self.state / kur.RECORD).write_text(json.dumps({'schema': 99, 'entries': {}}), encoding='utf-8')
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['error']), (1, 'too_new'))
        self.assertFalse(self.claude.exists())
        code, result = self.run_json('durum')
        self.assertEqual(result['record'], 'too_new')


class TomlClientTest(Base):
    ORIGINAL = ('# Codex ayarları\nmodel = "gpt"\n\n[mcp_servers.diger]\ncommand = "node"\n'
                'args = ["s.js"]\n\n[mcp_servers.diger.env]\nTOKEN = "' + SECRET + '"\n\n'
                '[profiles.hizli]\nmodel = "mini"\n')

    def test_block_is_appended_and_removed_byte_for_byte(self):
        for original in (self.ORIGINAL, self.ORIGINAL.replace('\n', '\r\n'), self.ORIGINAL.rstrip('\n'),
                         '\ufeff' + self.ORIGINAL, ''):
            with self.subTest(original=original[:12]):
                self.codex.write_bytes(original.encode('utf-8'))
                code, result = self.run_json('kur', '--istemci', 'codex')
                self.assertEqual(code, 0, result)
                parsed_before = tomllib.loads(original.lstrip('\ufeff'))
                parsed_after = tomllib.loads(self.codex.read_bytes().decode('utf-8-sig'))
                self.assertEqual(parsed_after['mcp_servers'].pop('beyin'), self.codex_entry())
                if not parsed_after['mcp_servers'] and 'mcp_servers' not in parsed_before:
                    parsed_after.pop('mcp_servers')
                self.assertEqual(parsed_after, parsed_before)
                self.assertTrue(self.codex.read_bytes().startswith(original.encode('utf-8')))
                code, result = self.run_json('kaldir')
                self.assertEqual(code, 0, result)
                self.assertEqual(self.codex.read_bytes(), original.encode('utf-8'))

    def test_codex_home_is_honoured(self):
        custom = self.root / 'codex home'
        custom.mkdir()
        os.environ['CODEX_HOME'] = str(custom)
        self.run_main('kur', '--istemci', 'codex')
        self.assertIn('beyin', self.servers(custom / 'config.toml'))
        self.assertFalse(self.codex.exists())

    def test_refused_forms_leave_the_file_untouched(self):
        cases = {
            'inline': 'mcp_servers = { diger = { command = "x" } }\n',
            'dotted': 'mcp_servers.diger.command = "x"\n',
            'parent_dotted': '[mcp_servers]\ndiger.command = "x"\n',
            'parent_dotted_crlf': '[mcp_servers]\r\ndiger.command = "x"\r\n',
            'invalid': '[mcp_servers.diger\ncommand = "x"\n',
            'array': '[[mcp_servers]]\ncommand = "x"\n',
            'foreign': '[mcp_servers.beyin]\ncommand = "npx"\n',
        }
        for label, raw in cases.items():
            with self.subTest(label):
                self.codex.write_bytes(raw.encode('utf-8'))
                code, result = self.run_json('kur', '--istemci', 'codex')
                self.assertEqual(code, 1, label)
                self.assertIn(result['clients'][0]['reason'], ('shape', 'invalid', 'foreign'), label)
                self.assertEqual(self.codex.read_bytes(), raw.encode('utf-8'))
                self.assertEqual(self.backups(self.codex), [])
                self.assertIsNone(self.record())

    def test_refusal_prints_the_entry_to_add_by_hand(self):
        self.codex.write_text('mcp_servers.diger.command = "x"\n', encoding='utf-8')
        code, out, _ = self.run_main('kur', '--istemci', 'codex')
        self.assertEqual(code, 1)
        self.assertIn('[mcp_servers.beyin]', out)
        self.assertIn('calistir', out)

    def test_an_empty_parent_header_is_fine(self):
        raw = '[mcp_servers]\n\n[mcp_servers.diger]\ncommand = "x"\n'
        self.codex.write_text(raw, encoding='utf-8')
        code, _ = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual(code, 0)
        self.run_main('kaldir')
        self.assertEqual(self.codex.read_text(encoding='utf-8'), raw)

    def test_stripped_markers_make_kaldir_refuse(self):
        self.run_main('kur', '--istemci', 'codex')
        text = self.codex.read_text(encoding='utf-8')
        stripped = '\n'.join(line for line in text.split('\n') if not line.startswith('# '))
        self.codex.write_text(stripped, encoding='utf-8')
        code, result = self.run_json('kaldir')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'unmarked'))
        self.assertEqual(self.codex.read_text(encoding='utf-8'), stripped)
        code, result = self.run_json('durum', '--istemci', 'codex')
        self.assertFalse(result['clients'][0]['marked'])

    def test_update_rewrites_the_block_in_place(self):
        self.codex.write_text(self.ORIGINAL, encoding='utf-8')
        with python_at(str(self.root / 'eski' / 'python3.11')):
            self.run_main('kur', '--istemci', 'codex')
        self.codex.write_text(self.codex.read_text(encoding='utf-8') + '\n[sonra]\na = 1\n', encoding='utf-8')
        code, result = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'updated'))
        text = self.codex.read_text(encoding='utf-8')
        self.assertLess(text.index(kur.TOML_START), text.index('[sonra]'))
        self.assertEqual(self.servers(self.codex)['beyin'], self.codex_entry())


class WindowsShapeTest(Base):
    """Windows paths cannot exist on a POSIX runner; the text they produce must still be right."""
    WINDOWS_VAULT = 'C:\\Kullanıcılar\\örnek\\Belgeler\\Kasa İçi 🧠'
    WINDOWS_PYTHON = 'C:\\Program Files\\Python311\\python.exe'

    def windows_entry(self):
        return {'command': self.WINDOWS_PYTHON,
                'args': [self.WINDOWS_VAULT + '\\beyin.py', 'sohbet', 'calistir']}

    def test_toml_block_round_trips_backslashes_and_emoji(self):
        entry = self.windows_entry()
        for eol in ('\n', '\r\n'):
            parsed = tomllib.loads(kur.toml_block('beyin', entry, eol))
            self.assertEqual(parsed, {'mcp_servers': {'beyin': entry}})
        self.assertEqual(tomllib.loads('a = ' + kur._toml_string('x"\\\x7f\x01\ty'))['a'], 'x"\\\x7f\x01\ty')

    def test_json_entry_round_trips(self):
        doc = kur._JsonDoc(b'{\r\n  "mcpServers": {\r\n    "a": {"command": "x"}\r\n  }\r\n}\r\n')
        text, _ = doc.with_entry('beyin', self.windows_entry())
        self.assertEqual(json.loads(text)['mcpServers']['beyin'], self.windows_entry())
        self.assertEqual(text.count('\n'), text.count('\r\n'))

    def test_windows_entry_is_recognised_as_a_beyin_entry(self):
        entry = self.windows_entry()
        self.assertEqual(kur.beyin_shaped(entry), self.WINDOWS_VAULT)
        self.assertEqual(kur.classify(entry, str(self.vault))[0], 'other')
        self.assertTrue(kur._absolute(self.WINDOWS_PYTHON))
        self.assertFalse(kur._absolute('python'))

    def test_claude_candidates_include_msix_packages(self):
        with patch.object(kur, 'PLATFORM', 'win32'):
            roaming = self.home / 'AppData' / 'Roaming' / 'Claude' / 'claude_desktop_config.json'
            package = (self.home / 'AppData' / 'Local' / 'Packages' / 'Claude_pzs8sxrjxfjjc' / 'LocalCache' /
                       'Roaming' / 'Claude' / 'claude_desktop_config.json')
            self.assertEqual(kur.config_candidates('claude'), [roaming])
            package.parent.mkdir(parents=True)
            self.assertEqual(kur.config_candidates('claude'), [roaming, package])
            # Only the package copy exists: that is the one.
            package.write_text('{}', encoding='utf-8')
            code, result = self.run_json('kur', '--istemci', 'claude')
            self.assertEqual(code, 0, result)
            self.assertEqual(result['clients'][0]['file'], str(package))
            self.run_main('kaldir')
            # Both exist with different content: refuse, write neither, and durum names both.
            roaming.parent.mkdir(parents=True)
            roaming.write_text('{"mcpServers": {}}', encoding='utf-8')
            before = (roaming.read_bytes(), package.read_bytes())
            code, result = self.run_json('kur', '--istemci', 'claude')
            self.assertEqual((code, result['clients'][0]['reason']), (1, 'ambiguous'))
            self.assertEqual((roaming.read_bytes(), package.read_bytes()), before)
            code, out, _ = self.run_main('durum', '--istemci', 'claude')
            self.assertIn(str(roaming), out)
            self.assertIn(str(package), out)

    def test_linux_has_no_claude_desktop_location(self):
        with patch.object(kur, 'PLATFORM', 'linux'):
            code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'unsupported'))


class SafetyTest(Base):
    def test_backup_is_private_and_never_overwritten(self):
        self.claude.write_bytes(b'{"mcpServers": {}}\n')
        if os.name != 'nt':
            os.chmod(self.claude, 0o644)
        earlier = self.claude.with_name(self.claude.name + '.bak')
        earlier.write_bytes(b'earlier backup')
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual(code, 0)
        backup = Path(result['clients'][0]['backup'])
        self.assertEqual(backup.name, self.claude.name + '.bak.1')
        self.assertEqual(earlier.read_bytes(), b'earlier backup')
        self.assertEqual(backup.read_bytes(), b'{"mcpServers": {}}\n')
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.claude.stat().st_mode), 0o644)  # the config keeps its own mode

    def test_backup_is_private_even_with_a_permissive_umask(self):
        if os.name == 'nt':
            self.skipTest('POSIX permissions')
        self.codex.write_bytes(b'model = "x"\n')
        old = os.umask(0)
        try:
            self.run_main('kur', '--istemci', 'codex')
        finally:
            os.umask(old)
        backup = self.codex.with_name('config.toml.bak')
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)

    def test_record_is_written_before_the_file(self):
        seen = []
        real = kur._commit

        def check(path, *args):
            seen.append(self.record()['entries']['claude']['file'])
            return real(path, *args)

        with patch.object(kur, '_commit', check):
            self.run_main('kur', '--istemci', 'claude')
        self.assertEqual(seen, [str(self.claude)])

    def test_config_changing_between_read_and_write_aborts(self):
        # A27: the app writes after the backup and after the staged file is complete, right at the
        # commit boundary; only the check just before the replace can see it.
        import beyin_v3_bridge as bridge
        raw = b'{"mcpServers": {"a": {"command": "x"}}}\n'
        self.claude.write_bytes(raw)
        real = bridge._copy_global_json_metadata

        def app_writes(source, staged, current):
            real(source, staged, current)
            self.claude.write_bytes(b'{"mcpServers": {"a": {"command": "y"}}}\n')

        with patch.object(bridge, '_copy_global_json_metadata', app_writes):
            code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'changed_during'))
        self.assertEqual(self.claude.read_bytes(), b'{"mcpServers": {"a": {"command": "y"}}}\n')
        self.assertIsNone(self.record())
        self.assertEqual([p for p in os.listdir(self.claude.parent) if p.startswith('.beyin-')], [])

    def test_symlinked_config_is_edited_through_the_link(self):
        real = self.root / 'gercek ayar.json'
        real.write_text('{"mcpServers": {}}\n', encoding='utf-8')
        try:
            self.claude.symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        code, _ = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual(code, 0)
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(self.servers(real)['beyin'], self.entry())
        self.run_main('kaldir')
        self.assertTrue(self.claude.is_symlink())
        self.assertEqual(real.read_text(encoding='utf-8'), '{"mcpServers": {}}\n')

    def test_hard_linked_config_is_refused_untouched(self):
        # A14: rewriting a hard-linked file in place exposes half-written bytes through every name.
        self.antigravity.write_bytes(b'{}\n')
        twin = self.root / 'ikiz.json'
        try:
            os.link(self.antigravity, twin)
        except (OSError, NotImplementedError):
            self.skipTest('hard links unavailable')
        code, result = self.run_json('kur', '--istemci', 'antigravity')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'hardlink'))
        self.assertTrue(os.path.samefile(self.antigravity, twin))
        self.assertEqual(twin.read_bytes(), b'{}\n')
        self.assertEqual(self.backups(self.antigravity), [])
        self.assertIsNone(self.record())

    def test_dangling_symlink_is_refused(self):
        try:
            self.claude.symlink_to(self.root / 'yok' / 'ayar.json')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'unreadable'))
        self.assertFalse((self.root / 'yok').exists())

    def test_missing_client_folder_is_not_created(self):
        self.claude.parent.rmdir()
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'not_found'))
        self.assertFalse(self.claude.parent.exists())

    def test_vault_without_server_module_is_refused(self):
        (self.vault / '.claude' / 'scripts' / 'beyin_v3_sohbet.py').unlink()
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['error']), (1, 'no_server'))
        self.assertFalse(self.claude.exists())


class InterpreterTest(Base):
    def test_probe_states(self):
        self.assertEqual(kur.probe_python(sys.executable)['state'], 'runs')
        self.assertEqual(kur.probe_python(str(self.root / 'yok' / 'python3'))['state'], 'missing')
        self.assertEqual(kur.probe_python('python3')['state'], 'not_absolute')
        stub = 'C:\\Users\\x\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe'
        self.assertEqual(kur.probe_python(stub)['state'], 'store_stub')
        versioned = ('C:\\Users\\x\\AppData\\Local\\Microsoft\\WindowsApps\\'
                     'PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0\\python.exe')
        self.assertFalse(kur._store_stub(versioned))
        old = self.root / 'eski-python'
        old.write_text('#!/bin/sh\necho 3.9\n', encoding='utf-8')
        if os.name != 'nt':
            os.chmod(old, 0o755)
            self.assertEqual(kur.probe_python(str(old))['state'], 'too_old')

    def test_console_interpreter_is_preferred_over_pythonw(self):
        folder = self.root / 'Python311'
        folder.mkdir()
        (folder / 'pythonw.exe').write_bytes(b'')
        self.assertEqual(kur._prefer_console(str(folder / 'pythonw.exe')), str(folder / 'pythonw.exe'))
        (folder / 'python.exe').write_bytes(b'')
        self.assertEqual(kur._prefer_console(str(folder / 'pythonw.exe')), str(folder / 'python.exe'))

    def test_never_writes_a_bare_or_stub_interpreter(self):
        stub = str(self.root / 'Microsoft' / 'WindowsApps' / 'python.exe')
        with patch.object(kur, 'python_candidates', return_value=['python3', stub, str(self.root / 'yok')]):
            code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['error']), (1, 'no_python'))
        self.assertFalse(self.claude.exists())
        self.assertIsNone(self.record())

    def test_written_interpreter_is_the_running_one(self):
        self.run_main('kur', '--istemci', 'codex')
        self.assertTrue(kur._same_file(self.servers(self.codex)['beyin']['command'], sys.executable))


class StatusTest(Base):
    def test_durum_reports_a_missing_interpreter_and_kur_repairs_it(self):
        gone = str(self.root / 'kaldirilmis' / 'python3.11')
        with python_at(gone):
            self.run_main('kur', '--istemci', 'claude')
        code, result = self.run_json('durum', '--istemci', 'claude')
        self.assertEqual(code, 0)
        row = result['clients'][0]
        self.assertEqual((row['entry_state'], row['python']['state']), ('mine', 'missing'))
        code, out, _ = self.run_main('durum', '--istemci', 'claude')
        self.assertIn('beyin.py sohbet kur --istemci claude', out)
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'updated'))
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry())

    def test_durum_reports_a_store_stub(self):
        stub = self.root / 'Local' / 'Microsoft' / 'WindowsApps' / 'python.exe'
        stub.parent.mkdir(parents=True)
        stub.write_bytes(b'')
        with python_at(str(stub)):
            self.run_main('kur', '--istemci', 'codex')
        code, result = self.run_json('durum', '--istemci', 'codex')
        self.assertEqual(result['clients'][0]['python']['state'], 'store_stub')
        code, out, _ = self.run_main('durum', '--istemci', 'codex')
        self.assertIn('Microsoft Store', out)

    def test_durum_reports_files_vault_and_last_start_without_contents(self):
        self.claude.write_text(json.dumps({'mcpServers': {'diger': {'command': 'x', 'env': {'K': SECRET}}}}),
                               encoding='utf-8')
        self.run_main('kur', '--istemci', 'claude')
        start = self.state / 'sohbet' / 'son-baslatma.json'
        start.parent.mkdir()
        start.write_text(json.dumps({'schema': 1, 'at': '2026-12-10T12:00:00Z',
                                     'client': {'name': 'claude-ai', 'version': '1.2'}, 'protocol': '2025-11-25',
                                     'python': sys.executable, 'version': '3.25.0',
                                     'scrubbed': ['CLAUDE_CODE_SESSION_ID'], 'extra': SECRET}), encoding='utf-8')
        os.environ['BEYIN_TEST_DEGER'] = 'cevre-degeri-gizli'
        code, out, _ = self.run_main('durum')
        code_json, raw_json, _ = self.run_main('durum', '--json')
        self.assertEqual((code, code_json), (0, 0))
        for text in (out, raw_json):
            self.assertNotIn(SECRET, text)
            self.assertNotIn('cevre-degeri-gizli', text)
        self.assertIn('Kayıtlı kasa bu kasa: evet', out)
        self.assertIn('sohbet sunucusu modülü: var', out)
        self.assertIn('claude-ai 1.2', out)
        self.assertIn('CLAUDE_CODE_SESSION_ID', out)
        result = json.loads(raw_json)
        row = result['clients'][0]
        self.assertTrue(row['this_vault'] and row['entry_script'] and row['server_module'])
        self.assertEqual(result['last_start']['protocol'], '2025-11-25')

    def test_durum_on_unregistered_and_broken_configs(self):
        self.codex.write_text('[bozuk\n', encoding='utf-8')
        code, result = self.run_json('durum')
        self.assertEqual(code, 0)
        rows = {row['client']: row for row in result['clients']}
        self.assertEqual(rows['claude']['state'], 'no_file')
        self.assertEqual(rows['codex']['state'], 'invalid')
        self.assertIsNone(result['last_start'])
        code, out, _ = self.run_main('durum')
        self.assertIn('Sunucunun son başlatılması: kayıt yok', out)

    def test_durum_sees_another_vaults_entry(self):
        other = self.make_vault('Öteki')
        self.claude.write_text(json.dumps({'mcpServers': {'beyin': self.entry(other)}}), encoding='utf-8')
        code, result = self.run_json('durum', '--istemci', 'claude')
        row = result['clients'][0]
        self.assertEqual((row['entry_state'], row['this_vault']), ('other', False))
        self.assertNotIn('python', row)
        # A24: another vault's paths come from the config file; they are not looked up on disk.
        self.assertNotIn('entry_script', row)
        self.assertNotIn('server_module', row)



def fake_python(path, marker):
    """A program that answers the probe like Python 3.12 and leaves a marker when it is run."""
    path.write_bytes(('#!/bin/sh\necho ran > "' + str(marker) + '"\necho 3.12\n').encode('utf-8'))
    os.chmod(path, 0o755)
    return path


class ExecutionTest(Base):
    """A1 / R6: durum must never start a program named by a client's config file."""

    def setUp(self):
        super().setUp()
        if os.name == 'nt':
            self.skipTest('POSIX shell script as a stand-in interpreter')
        self.marker = self.root / 'calisti'
        self.fake = fake_python(self.root / 'sahte-python', self.marker)

    def planted(self, read_only=False):
        entry = {'command': str(self.fake), 'args': self.entry(read_only=read_only)['args']}
        self.claude.write_text(json.dumps({'mcpServers': {'beyin': entry}}), encoding='utf-8')

    def test_planted_entry_without_a_record_is_not_run(self):
        for read_only in (False, True):
            with self.subTest(read_only=read_only):
                self.planted(read_only)
                code, result = self.run_json('durum')
                row = result['clients'][0]
                self.assertEqual(row['python']['state'], 'unverified')
                self.assertFalse(self.marker.exists())
                code, out, _ = self.run_main('durum')
                self.assertIn('doğrulanmadı', out)
                self.assertIn('kayıt defterinde yok', out)
                self.assertFalse(self.marker.exists())

    def test_entry_edited_after_kur_is_not_run(self):
        self.run_main('kur', '--istemci', 'claude')
        data = json.loads(self.claude.read_text(encoding='utf-8'))
        data['mcpServers']['beyin']['command'] = str(self.fake)
        self.claude.write_text(json.dumps(data), encoding='utf-8')
        code, result = self.run_json('durum', '--istemci', 'claude')
        self.assertEqual((result['clients'][0]['entry_state'], result['clients'][0]['python']['state']),
                         ('changed', 'unverified'))
        self.assertFalse(self.marker.exists())

    def test_unreadable_or_newer_ledger_runs_nothing_and_fails(self):
        self.planted()
        for content in ('{bozuk', json.dumps({'schema': 99, 'entries': {}})):
            with self.subTest(content=content[:8]):
                (self.state / kur.RECORD).write_text(content, encoding='utf-8')
                code, result = self.run_json('durum')
                self.assertEqual(code, 1)  # A26: an unverifiable install is not reported healthy
                self.assertEqual(result['status'], 'record_problem')
                self.assertEqual(result['clients'][0]['python']['state'], 'unverified')
                self.assertFalse(self.marker.exists())

    def test_recorded_interpreter_is_reported_never_run(self):
        # N14: durum executes nothing, not even the interpreter kur recorded.
        with python_at(str(self.fake)):
            self.run_main('kur', '--istemci', 'claude')
        code, result = self.run_json('durum', '--istemci', 'claude')
        probe = result['clients'][0]['python']
        self.assertEqual((probe['state'], probe['version']), ('recorded', '3.11'))
        self.assertFalse(self.marker.exists())
        # Same size and modification time, other contents: reported as looking the same, still not run.
        info = self.fake.stat()
        self.fake.write_bytes(self.fake.read_bytes().replace(b'echo 3.12', b'echo 3.99'))
        os.utime(self.fake, ns=(info.st_atime_ns, info.st_mtime_ns))
        code, result = self.run_json('durum', '--istemci', 'claude')
        self.assertEqual(result['clients'][0]['python']['state'], 'recorded')
        self.assertFalse(self.marker.exists())
        self.fake.write_bytes(self.fake.read_bytes() + b'# degisti\n')
        code, out, _ = self.run_main('durum', '--istemci', 'claude')
        self.assertIn("dosya kur'dan sonra değişmiş", out)
        self.assertIn('beyin.py sohbet kur --istemci claude', out)
        self.assertFalse(self.marker.exists())

    def test_durum_starts_no_process_at_all(self):
        with python_at(str(self.fake)):
            self.run_main('kur', '--istemci', 'claude', '--istemci', 'codex')
        self.planted()
        with patch.object(kur.subprocess, 'run', side_effect=AssertionError('durum started a process')), \
                patch.object(kur.subprocess, 'Popen', side_effect=AssertionError('durum started a process')):
            for argv in (['durum'], ['durum', '--json']):
                code, _, _ = self.run_main(*argv)
                self.assertIn(code, (0, 1))


class InterpreterDiscoveryTest(Base):
    """A6 and R10."""

    def exe(self, folder, name):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + ('.exe' if os.name == 'nt' else ''))
        path.write_bytes(b'')
        if os.name != 'nt':
            os.chmod(path, 0o755)
        return path

    def test_running_interpreter_is_tried_first_and_nothing_else_is_looked_up(self):
        looked = []
        real_which = kur._which

        def which(name):
            looked.append(name)
            return real_which(name)

        with patch.object(kur, '_which', which), patch.object(kur, '_launcher_python') as launcher:
            found, rejected = kur.find_python()
        self.assertEqual(found['state'], 'runs')
        self.assertTrue(kur._same_file(found['path'], sys.executable))
        launcher.assert_not_called()
        # Only the names that could spell the running interpreter; no fallback was needed.
        self.assertLessEqual(set(looked), {'python%d.%d' % sys.version_info[:2], 'python3', 'python'})
        self.assertEqual(rejected, [])

    def test_lookup_never_uses_the_current_folder(self):
        here = self.root / 'calisma'
        self.exe(here, 'python3.11')
        elsewhere = self.exe(self.root / 'bin', 'python3.11')
        previous = os.getcwd()
        os.chdir(here)
        self.addCleanup(os.chdir, previous)
        with patch.dict(os.environ, {'PATH': os.pathsep.join(['', '.', str(here)])}):
            self.assertIsNone(kur._which('python3.11'))
        with patch.dict(os.environ, {'PATH': os.pathsep.join(['.', str(here), str(elsewhere.parent)])}):
            self.assertEqual(kur._which('python3.11'), str(elsewhere))

    def test_launcher_is_asked_with_isolation(self):
        calls = []

        def run(argv, **options):
            calls.append((argv, options))
            return subprocess.CompletedProcess(argv, 0, stdout=b'"C:\\\\Python312\\\\python.exe"\n', stderr=b'')

        launcher = str(self.root / 'py')
        with patch.object(kur.subprocess, 'run', run):
            self.assertEqual(kur._launcher_python(launcher), 'C:\\Python312\\python.exe')
        argv, options = calls[0]
        self.assertEqual(argv[:3], [launcher, '-3', '-I'])
        self.assertEqual(options['cwd'], str(self.root))
        self.assertIs(options['stdin'], subprocess.DEVNULL)

    def test_path_name_for_the_running_interpreter_is_preferred(self):
        # R10: /opt/homebrew/bin/python3.15 outlives the patch-release folder it points into.
        folder = self.root / 'kisayol'
        folder.mkdir()
        link = folder / ('python%d.%d' % sys.version_info[:2])
        try:
            link.symlink_to(sys.executable)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        with patch.dict(os.environ, {'PATH': str(folder)}):
            first = next(iter(kur.python_candidates()))
            found, _ = kur.find_python()
        self.assertEqual(first, str(link))
        self.assertEqual(found['path'], str(link))


class ModeTest(Base):
    """--salt-okunur / --yakala: Codex read-only by default, both shapes ours."""

    def test_defaults_per_client(self):
        code, result = self.run_json('kur', '--istemci', 'claude', '--istemci', 'codex', '--istemci', 'antigravity')
        self.assertEqual(code, 0, result)
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry())
        self.assertEqual(self.servers(self.antigravity)['beyin'], self.entry())
        self.assertEqual(self.servers(self.codex)['beyin'], self.codex_entry())
        self.assertEqual([r['read_only'] for r in result['clients']], [False, True, False])

    def test_flags_override_and_are_exclusive(self):
        self.run_main('kur', '--istemci', 'claude', '--salt-okunur')
        self.run_main('kur', '--istemci', 'codex', '--yakala')
        self.assertEqual(self.servers(self.claude)['beyin'], self.entry(read_only=True))
        self.assertEqual(self.servers(self.codex)['beyin'], self.entry())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(kur.main(['kur', '--istemci', 'claude', '--salt-okunur', '--yakala'],
                                      self.vault, self.state), 2)

    def test_rerun_without_a_flag_keeps_the_mode(self):
        self.run_main('kur', '--istemci', 'codex', '--yakala')
        code, result = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'unchanged'))
        self.assertEqual(self.servers(self.codex)['beyin'], self.entry())
        code, result = self.run_json('kur', '--istemci', 'codex', '--salt-okunur')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'updated'))
        self.assertEqual(self.servers(self.codex)['beyin'], self.codex_entry())

    def test_both_shapes_are_ours_without_a_record(self):
        for read_only in (False, True):
            with self.subTest(read_only=read_only):
                entry = self.entry(read_only=read_only)
                self.antigravity.write_text(json.dumps({'mcpServers': {'beyin': entry}}), encoding='utf-8')
                code, result = self.run_json('durum', '--istemci', 'antigravity')
                row = result['clients'][0]
                self.assertEqual((row['entry_state'], row['read_only']), ('mine', read_only))
                code, result = self.run_json('kaldir', '--istemci', 'antigravity')
                self.assertEqual((code, result['clients'][0]['action']), (0, 'removed'))
                self.assertEqual(self.servers(self.antigravity), {})

    def test_other_extra_arguments_are_not_adopted(self):
        entry = dict(self.entry(), args=self.entry()['args'] + ['--baska'])
        self.claude.write_text(json.dumps({'mcpServers': {'beyin': entry}}), encoding='utf-8')
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'changed'))


class RestoreTest(Base):
    """A20: kaldir puts back what kur found: no file, an empty file, or the file's own bytes."""

    def test_file_kur_created_is_removed_again(self):
        for client, path in (('claude', self.claude), ('codex', self.codex), ('antigravity', self.antigravity)):
            with self.subTest(client):
                self.assertFalse(path.exists())
                self.run_main('kur', '--istemci', client)
                self.assertTrue(path.exists())
                code, result = self.run_json('kaldir', '--istemci', client)
                self.assertEqual((code, result['clients'][0]['action']), (0, 'removed'))
                self.assertTrue(result['clients'][0]['deleted'])
                self.assertFalse(path.exists())
                self.assertEqual(self.backups(path), [])

    def test_created_file_with_something_added_since_is_kept(self):
        self.run_main('kur', '--istemci', 'claude')
        data = json.loads(self.claude.read_text(encoding='utf-8'))
        data['preferences'] = {'tema': 'koyu'}
        self.claude.write_text(json.dumps(data), encoding='utf-8')
        self.run_main('kaldir')
        self.assertEqual(json.loads(self.claude.read_text(encoding='utf-8')),
                         {'mcpServers': {}, 'preferences': {'tema': 'koyu'}})

    def test_whitespace_only_file_comes_back_byte_for_byte(self):
        for raw in (b'', b'  \n', b'\xef\xbb\xbf\r\n'):
            with self.subTest(raw=raw):
                self.antigravity.write_bytes(raw)
                self.run_main('kur', '--istemci', 'antigravity')
                self.run_main('kaldir')
                self.assertEqual(self.antigravity.read_bytes(), raw)

    def test_null_value_is_not_an_absent_key(self):
        raw = b'{"mcpServers": {"beyin": null}}'
        self.claude.write_bytes(raw)
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'foreign'))
        self.assertEqual(self.claude.read_bytes(), raw)

    def test_comment_inside_our_toml_block_is_not_dropped_silently(self):
        self.codex.write_bytes(b'model = "x"\n')
        self.run_main('kur', '--istemci', 'codex')
        text = self.codex.read_bytes().replace(b'[mcp_servers.beyin]\n', b'[mcp_servers.beyin]\n# kendi notum\n')
        self.codex.write_bytes(text)
        code, result = self.run_json('kaldir')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'changed'))
        self.assertEqual(self.codex.read_bytes(), text)
        code, result = self.run_json('kaldir', '--zorla')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'removed'))
        self.assertEqual(self.codex.read_bytes(), b'model = "x"\n')

    def test_exact_but_unmarked_codex_entry_is_not_adopted(self):
        raw = ('[mcp_servers.beyin]\ncommand = ' + json.dumps(sys.executable) + '\nargs = ' +
               json.dumps(self.codex_entry()['args'], ensure_ascii=False) + '\n').encode('utf-8')
        self.codex.write_bytes(raw)
        code, result = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'unmarked'))
        self.assertEqual(self.codex.read_bytes(), raw)
        self.assertIsNone(self.record())


class PathAndLockTest(Base):
    def test_drive_and_file_system_roots_stay_roots(self):
        # A24
        self.assertEqual(kur._vault_of('C:\\beyin.py'), 'C:\\')
        self.assertEqual(kur._vault_of('C:/beyin.py'), 'C:/')
        self.assertEqual(kur._vault_of('/beyin.py'), '/')
        self.assertEqual(kur._vault_of('\\\\sunucu\\pay\\Kasa\\beyin.py'), '\\\\sunucu\\pay\\Kasa')
        self.assertEqual(kur.beyin_shaped({'command': 'x', 'args': ['C:\\beyin.py', 'sohbet', 'calistir']}), 'C:\\')

    def test_vault_comparison_never_touches_the_disk(self):
        with patch.object(os.path, 'samefile', side_effect=AssertionError('stat on a config path')), \
                patch.object(os, 'stat', side_effect=AssertionError('stat on a config path')):
            self.assertFalse(kur._same_vault('\\\\sunucu\\pay\\Kasa', str(self.vault)))
            self.assertTrue(kur._same_vault(str(self.vault), str(self.vault)))

    def test_relative_codex_home_is_refused(self):
        # A16: a relative folder names another file from every other working directory.
        os.environ['CODEX_HOME'] = 'goreli-codex'
        code, result = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'relative_home'))
        code, result = self.run_json('durum', '--istemci', 'codex')
        self.assertEqual(result['clients'][0]['state'], 'relative_home')
        self.assertIsNone(self.record())

    def test_record_with_a_relative_config_path_is_unreadable(self):
        record = {'schema': 1, 'vault': str(self.vault),
                  'entries': {'claude': {'file': 'goreli/ayar.json', 'name': 'beyin', 'sha256': 'x'}}}
        (self.state / kur.RECORD).write_text(json.dumps(record), encoding='utf-8')
        code, result = self.run_json('kaldir')
        self.assertEqual((code, result['error']), (1, 'unreadable'))

    def test_plan_creates_no_state_folder_and_no_lock(self):
        # A26
        state = self.root / 'yeni-durum'
        for argv in (['kur', '--istemci', 'claude', '--plan'], ['kaldir', '--plan']):
            with self.subTest(argv=argv[0]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    kur.main(argv, self.vault, state)
                self.assertFalse(state.exists())
                self.assertEqual(os.listdir(self.root / 'tmp'), [])
                self.assertFalse(self.lock_dir().exists())
        self.assertFalse(self.claude.exists())

    def test_config_lock_is_per_resolved_file_not_per_vault(self):
        # A14: two vaults writing one config share a lock; a symlinked name shares it too.
        self.claude.write_bytes(b'{}')
        alias = self.root / 'kisayol.json'
        try:
            alias.symlink_to(self.claude)
        except (OSError, NotImplementedError):
            alias = self.claude
        self.assertEqual(kur._config_lock(self.claude).path, kur._config_lock(alias).path)
        self.assertNotEqual(kur._config_lock(self.claude).path, kur._config_lock(self.codex).path)
        with kur._config_lock(self.claude):
            with self.assertRaises(kur.SohbetError) as raised:
                with kur._FileLock(kur._config_lock(alias).path, seconds=0.1):
                    pass
        self.assertEqual(raised.exception.code, 'busy')
        used = []
        real = kur._config_lock

        def spy(path):
            used.append(os.path.realpath(path))
            return real(path)

        other = self.make_vault('İkinci Kasa')
        with patch.object(kur, '_config_lock', spy):
            self.run_main('kur', '--istemci', 'claude')
        # Another vault (its own state folder) writing the same file takes the same lock.
        with patch.object(kur, '_config_lock', spy), patch.object(kur, '_guard'):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                kur.main(['kur', '--istemci', 'claude', '--ad', 'ikinci'], other, self.root / 'ikinci-durum')
        self.assertEqual(used, [os.path.realpath(self.claude)] * 2)
        self.assertEqual(set(self.servers(self.claude)), {'beyin', 'ikinci'})

    def test_absent_config_is_created_exclusively(self):
        self.claude.write_bytes(b'{"app": 1}')
        with self.assertRaises(kur._Changed):
            kur._create_exclusive(self.claude, '{"bizim": 1}')
        self.assertEqual(self.claude.read_bytes(), b'{"app": 1}')
        self.assertEqual([p for p in os.listdir(self.claude.parent) if p.startswith('.beyin-')], [])

    def test_config_appearing_before_the_write_is_left_alone(self):
        real = kur._changed_text

        def app_creates(*args, **kwargs):
            result = real(*args, **kwargs)
            self.claude.write_bytes(b'{"app": 1}')
            return result

        with patch.object(kur, '_changed_text', app_creates):
            code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'changed_during'))
        self.assertEqual(self.claude.read_bytes(), b'{"app": 1}')
        self.assertIsNone(self.record())


class OutputTest(Base):
    """S: what the smoke test found confusing."""

    def test_last_start_is_shown_once_as_the_servers(self):
        start = self.state / 'sohbet' / 'son-baslatma.json'
        start.parent.mkdir()
        start.write_text(json.dumps({'schema': 1, 'at': '2026-12-10T12:00:00Z', 'client': {'name': 'claude-code'},
                                     'protocol': '2026-07-28', 'version': '3.25.0', 'scrubbed': []}), encoding='utf-8')
        code, out, _ = self.run_main('durum')
        self.assertEqual(out.count('claude-code'), 1)
        lines = out.splitlines()
        index = next(i for i, line in enumerate(lines) if 'claude-code' in line)
        self.assertTrue(lines[index].startswith('Sunucunun son başlatılması'))
        self.assertEqual(lines[index - 1], '')

    def test_hint_names_only_the_clients_written(self):
        code, out, _ = self.run_main('kur', '--istemci', 'antigravity')
        self.assertEqual(code, 0)
        self.assertNotIn('Code sekmesi', out)
        self.assertNotIn('Codex', out)
        code, out, _ = self.run_main('kur', '--istemci', 'codex')
        self.assertIn('Codex kaydı', out)
        self.assertNotIn('Code sekmesi', out)

    def test_repeated_cycles_do_not_multiply_backups(self):
        self.claude.write_bytes(b'{"mcpServers": {"a": {"command": "x", "env": {"K": "' + SECRET.encode() + b'"}}}}\n')
        for _ in range(3):
            self.run_main('kur', '--istemci', 'claude')
            self.run_main('kaldir')
        self.assertEqual(self.backups(self.claude), [self.claude.name + '.bak', self.claude.name + '.bak.1'])

    def test_durum_shows_the_mode(self):
        self.run_main('kur', '--istemci', 'codex')
        code, out, _ = self.run_main('durum', '--istemci', 'codex')
        self.assertIn('Mod: salt okunur, yakala kapalı', out)



def ledger(vault, **entries):
    return {'schema': 1, 'vault': str(vault), 'entries': entries}


class SecondRoundTest(Base):
    """Second review (N4, N10..N14) and the third red-team pass (T5, T6)."""

    def write_ledger(self, value):
        (self.state / kur.RECORD).write_text(json.dumps(value), encoding='utf-8')

    def good_row(self, path, entry, **extra):
        row = {'file': str(path), 'name': 'beyin', 'sha256': kur.entry_sha(entry), 'python': entry['command'],
               'python_version': '3.11', 'python_id': kur.python_identity(entry['command']),
               'read_only': kur.read_only_of(entry), 'file_state': 'present', 'at': '2026-12-10T00:00:00Z'}
        row.update(extra)
        return row

    # N4 / T6
    def test_codex_capture_without_a_recorded_choice_becomes_read_only(self):
        capture = self.entry()
        self.codex.write_bytes(kur.toml_block('beyin', capture).encode('utf-8'))
        code, result = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'updated'), result)
        self.assertEqual(self.servers(self.codex)['beyin'], self.codex_entry())

    def test_first_build_ledger_is_an_old_record(self):
        capture = self.entry()
        self.codex.write_bytes(kur.toml_block('beyin', capture).encode('utf-8'))
        self.write_ledger(ledger(self.vault, codex={'file': str(self.codex), 'name': 'beyin',
                                                     'sha256': kur.entry_sha(capture), 'python': capture['command'],
                                                     'at': '2026-12-10T00:00:00Z', 'toml_prefix': '',
                                                     'created_parent': False}))
        code, out, _ = self.run_main('durum', '--istemci', 'codex')
        self.assertEqual(code, 0)
        self.assertIn("eski kayıt, kur'u yeniden çalıştır", out)
        self.assertNotIn('değişmiş', out)
        code, result = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'updated'))
        self.assertEqual(self.servers(self.codex)['beyin'], self.codex_entry())
        row = self.record()['entries']['codex']
        self.assertEqual((row['read_only'], row['file_state']), (True, 'present'))
        self.assertNotIn('old', row)
        code, result = self.run_json('kaldir')
        self.assertEqual(code, 0)
        self.assertTrue(self.codex.exists())  # an old record never licenses deleting the file

    def test_codex_capture_kept_only_with_this_versions_recorded_opt_in(self):
        self.run_main('kur', '--istemci', 'codex', '--yakala')
        self.assertFalse(self.record()['entries']['codex']['read_only'])
        code, result = self.run_json('kur', '--istemci', 'codex')
        self.assertEqual(result['clients'][0]['action'], 'unchanged')
        self.assertEqual(self.servers(self.codex)['beyin'], self.entry())

    # N13
    def test_ledger_is_validated_strictly(self):
        self.claude.write_text(json.dumps({'mcpServers': {'beyin': self.entry()}}), encoding='utf-8')
        good = self.good_row(self.claude, self.entry())
        foreign_path = 'C:\\Ayarlar\\claude.json' if os.name != 'nt' else '/home/x/claude.json'
        cases = {
            'unknown key': dict(good, hosgeldin=1),
            'legacy key in a new entry': dict(good, was_empty=True),
            'restore text not whitespace': dict(good, file_state='empty', empty_text='{"x": 1}'),
            'other OS path': dict(good, file=foreign_path),
            'bad digest': dict(good, sha256='abc'),
            'mode not boolean': dict(good, read_only='false'),
        }
        for label, row in cases.items():
            with self.subTest(label):
                self.write_ledger(ledger(self.vault, claude=row))
                code, result = self.run_json('durum')
                self.assertEqual((code, result['record']), (1, 'unreadable'))
                code, result = self.run_json('kaldir')
                self.assertEqual((code, result['error']), (1, 'unreadable'))
                self.assertIn('beyin', self.servers(self.claude))
        self.write_ledger(dict(ledger(self.vault, claude=good), extra=1))
        self.assertEqual(self.run_json('durum')[1]['record'], 'unreadable')
        self.write_ledger(ledger(self.vault, claude=good))
        self.assertEqual(self.run_json('durum')[1]['record'], 'ok')

    def test_native_absolute_paths_only(self):
        if os.name == 'nt':
            self.assertFalse(kur._native_absolute('\\Ayarlar\\x.json'))  # rooted, no drive
            self.assertFalse(kur._native_absolute('/home/x'))
        else:
            self.assertFalse(kur._native_absolute('C:\\Ayarlar\\x.json'))
            self.assertTrue(kur._native_absolute('/home/x'))
        self.assertFalse(kur._native_absolute('goreli/x'))

    # N12
    def test_failed_direct_create_leaves_no_config(self):
        real_fsync = os.fsync
        calls = []

        def fsync(fd):
            # Fail only the write into the final config name (the direct-create fallback).
            if self.claude.exists() and os.path.samestat(os.fstat(fd), os.stat(self.claude)):
                calls.append(fd)
                raise OSError(28, 'disk dolu')
            return real_fsync(fd)

        with patch.object(kur.os, 'link', side_effect=PermissionError('no hard links')), \
                patch.object(kur.os, 'fsync', fsync):
            code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual(len(calls), 1)  # the fallback really wrote the final name, then failed
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'write_failed'))
        self.assertFalse(self.claude.exists())
        self.assertEqual([n for n in os.listdir(self.claude.parent) if n.startswith('.beyin')], [])
        self.assertIsNone(self.record())

    def test_unremovable_partial_create_is_reported_as_such(self):
        real_fsync, real_unlink = os.fsync, os.unlink
        calls = []

        def fsync(fd):
            # Fail only the write into the final config name (the direct-create fallback).
            if self.claude.exists() and os.path.samestat(os.fstat(fd), os.stat(self.claude)):
                calls.append(fd)
                raise OSError(28, 'disk dolu')
            return real_fsync(fd)

        def unlink(path, *args, **kwargs):
            if os.fspath(path) == str(self.claude):
                raise PermissionError('kilitli')
            return real_unlink(path, *args, **kwargs)

        with patch.object(kur.os, 'link', side_effect=PermissionError('no hard links')), \
                patch.object(kur.os, 'fsync', fsync), patch.object(kur.os, 'unlink', unlink):
            code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual(len(calls), 1)
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'partial'))
        self.assertIsNone(self.record())
        self.claude.unlink()
        with patch.object(kur, '_create_exclusive', side_effect=kur._Partial('x')):
            code, out, _ = self.run_main('kur', '--istemci', 'claude')
        self.assertIn('yarım kalan dosya geri alınamadı: ' + str(self.claude), out)

    def test_staging_name_left_by_an_interrupted_create_is_cleaned_up(self):
        if os.name == 'nt':
            self.skipTest('Windows publishes with a rename, not a hard link')
        self.claude.write_bytes(b'{"mcpServers": {}}')
        twin = self.claude.parent / (kur.STAGING + 'kesildi')
        os.link(self.claude, twin)
        code, result = self.run_json('durum', '--istemci', 'claude')
        self.assertTrue(twin.exists())  # durum changes nothing
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'added'), result)
        self.assertFalse(twin.exists())
        other = self.root / 'baska-ad.json'
        os.link(self.claude, other)  # a hard link that is not ours is still refused
        code, result = self.run_json('kaldir')
        self.assertEqual((code, result['clients'][0]['reason']), (1, 'hardlink'))
        self.assertTrue(other.exists())

    def test_link_path_failure_after_publishing_takes_the_new_name_back(self):
        if os.name == 'nt':
            self.skipTest('Windows publishes with a rename')
        real_unlink = os.unlink

        def unlink(path, *args, **kwargs):
            if os.path.basename(os.fspath(path)).startswith(kur.STAGING):
                raise PermissionError('kilitli')
            return real_unlink(path, *args, **kwargs)

        with patch.object(kur.os, 'unlink', unlink):
            code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual(code, 1)
        self.assertFalse(self.claude.exists())
        self.assertIsNone(self.record())

    # N11 / T5
    def test_lock_lives_in_a_private_per_user_folder(self):
        lock = kur._config_lock(self.claude)
        self.assertEqual(Path(lock.path).parent, self.lock_dir())
        with patch.object(tempfile, 'tempdir', str(self.root)):
            self.assertEqual(kur._config_lock(self.claude).path, lock.path)
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(self.lock_dir().stat().st_mode), 0o700)
            os.chmod(self.lock_dir(), 0o777)
            kur._config_lock(self.claude)
            self.assertEqual(stat.S_IMODE(self.lock_dir().stat().st_mode), 0o700)

    def test_lock_identity_ignores_spelling_and_existence(self):
        absent = kur._config_key(self.claude)
        self.claude.write_bytes(b'{}')
        self.assertEqual(kur._config_key(self.claude), absent)
        upper = self.claude.with_name(self.claude.name.upper())
        self.assertEqual(kur._config_key(upper), absent)
        via = self.root / 'gorunum'
        try:
            via.symlink_to(self.claude.parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            return
        self.assertEqual(kur._config_key(via / self.claude.name), absent)

    def test_planted_lock_in_shared_temp_does_not_block(self):
        # T5: what used to be the lock name in the shared temp folder is now irrelevant.
        import hashlib
        old = hashlib.sha256(os.path.normcase(os.path.realpath(self.claude)).encode()).hexdigest()[:32]
        planted = Path(tempfile.gettempdir()) / ('beyin-sohbet-kur-' + old + '.lock')
        try:
            planted.symlink_to(self.root / 'yok')
        except (OSError, NotImplementedError):
            planted.write_bytes(b'')
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['clients'][0]['action']), (0, 'added'))
        self.assertEqual(self.run_json('kaldir')[0], 0)

    def test_linked_lock_folder_is_refused(self):
        target = self.root / 'baskasinin'
        target.mkdir()
        self.lock_dir().parent.mkdir(parents=True)
        try:
            self.lock_dir().symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        code, result = self.run_json('kur', '--istemci', 'claude')
        self.assertEqual((code, result['error']), (1, 'lock_dir'))
        self.assertFalse(self.claude.exists())
        self.assertEqual(os.listdir(target), [])

    # N10
    def start_file(self):
        path = self.state / 'sohbet' / 'son-baslatma.json'
        path.parent.mkdir(exist_ok=True)
        return path

    def test_start_record_fields_are_validated_and_screened(self):
        token = 'ghp_' + 'Ab3' * 12
        self.start_file().write_text(json.dumps({
            'schema': 1, 'at': '2026-12-10T12:00:00+00:00', 'client': {'name': token, 'version': '1.2\nX'},
            'protocol': 'bugun', 'python': 'goreli/python', 'version': '3.25.0',
            'scrubbed': ['CLAUDE_CODE_SESSION_ID', 'GITHUB_TOKEN=' + token, 'PATH']}), encoding='utf-8')
        code, raw, _ = self.run_main('durum', '--json')
        code, out, _ = self.run_main('durum')
        start = json.loads(raw)['last_start']
        self.assertEqual(start['client'], {'name': None, 'version': None})
        self.assertEqual((start['protocol'], start['python'], start['version']), (None, None, '3.25.0'))
        self.assertEqual(start['scrubbed'], ['CLAUDE_CODE_SESSION_ID'])
        for text in (raw, out):
            self.assertNotIn(token, text)
            self.assertNotIn('None', out)

    def test_start_record_link_and_size_are_refused(self):
        secret = self.root / 'baska.json'
        secret.write_text(json.dumps({'schema': 1, 'at': '2026-12-10T12:00:00Z',
                                      'client': {'name': 'gizli-istemci'}, 'scrubbed': []}), encoding='utf-8')
        try:
            self.start_file().symlink_to(secret)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        code, raw, _ = self.run_main('durum', '--json')
        self.assertEqual(json.loads(raw)['last_start'], {'unreadable': True})
        self.assertNotIn('gizli-istemci', raw)
        self.start_file().unlink()
        self.start_file().write_bytes(b'{"schema": 1, "x": "' + b'a' * 20000 + b'"}')
        code, raw, _ = self.run_main('durum', '--json')
        self.assertEqual(json.loads(raw)['last_start'], {'unreadable': True})
        if hasattr(os, 'mkfifo'):
            self.start_file().unlink()
            os.mkfifo(self.start_file())
            code, raw, _ = self.run_main('durum', '--json')  # must not block on a FIFO
            self.assertEqual(json.loads(raw)['last_start'], {'unreadable': True})


if __name__ == '__main__':
    unittest.main()
