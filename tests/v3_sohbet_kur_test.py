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

CLIENT_ENV = ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME')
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

    def record(self):
        path = self.state / kur.RECORD
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def entry(self, vault=None):
        return {'command': sys.executable,
                'args': [os.path.join(str(vault or self.vault), 'beyin.py'), 'sohbet', 'calistir']}

    def backups(self, path):
        return sorted(p.name for p in path.parent.iterdir() if p.name.startswith(path.name + '.bak'))

    def servers(self, path):
        raw = path.read_bytes().decode('utf-8-sig')
        if path.suffix == '.toml':
            return tomllib.loads(raw).get('mcp_servers', {})
        return json.loads(raw).get('mcpServers', {}) if raw.strip() else {}


@contextlib.contextmanager
def python_at(path):
    with patch.object(kur, 'find_python', return_value=({'path': path, 'state': 'runs', 'version': '3.11'}, [])):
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
        for path in (self.claude, self.codex):
            self.assertEqual(self.servers(path)['beyin'], self.entry())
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
                self.assertEqual(parsed_after['mcp_servers'].pop('beyin'), self.entry())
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
        self.assertEqual(self.servers(self.codex)['beyin'], self.entry())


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
        self.claude.write_text('{"mcpServers": {}}\n', encoding='utf-8')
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
        self.codex.write_text('model = "x"\n', encoding='utf-8')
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
        raw = b'{"mcpServers": {"a": {"command": "x"}}}\n'
        self.claude.write_bytes(raw)
        real = kur._private_backup

        def app_writes(path, data):
            self.claude.write_bytes(b'{"mcpServers": {"a": {"command": "y"}}}\n')
            return real(path, data)

        with patch.object(kur, '_private_backup', app_writes):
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

    def test_hard_linked_config_keeps_its_inode(self):
        self.antigravity.write_text('{}\n', encoding='utf-8')
        twin = self.root / 'ikiz.json'
        try:
            os.link(self.antigravity, twin)
        except (OSError, NotImplementedError):
            self.skipTest('hard links unavailable')
        self.run_main('kur', '--istemci', 'antigravity')
        self.assertTrue(os.path.samefile(self.antigravity, twin))
        self.assertIn('beyin', self.servers(twin))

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
        self.assertEqual(self.servers(self.codex)['beyin']['command'], kur._prefer_console(sys.executable))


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
        self.assertIn('Son başlatma: kayıt yok', out)

    def test_durum_sees_another_vaults_entry(self):
        other = self.make_vault('Öteki')
        self.claude.write_text(json.dumps({'mcpServers': {'beyin': self.entry(other)}}), encoding='utf-8')
        code, result = self.run_json('durum', '--istemci', 'claude')
        row = result['clients'][0]
        self.assertEqual((row['entry_state'], row['this_vault']), ('other', False))
        self.assertNotIn('python', row)


if __name__ == '__main__':
    unittest.main()
