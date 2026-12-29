"""#113. Report redirected and invalid state pins and identify write refusals."""
from contextlib import redirect_stdout
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
from contextlib import closing
import sqlite3
import time
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, inherited_env, isolated_env, run_python
from v3_read_only_client_test import link_directory

SCRIPTS = ROOT / "template/.claude/scripts"
SOURCE_CLI = ROOT / "scripts/beyin_v3.py"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
        spec.loader.exec_module(module)
    return module


CLI = load("beyin_v3_cli_under_test", SOURCE_CLI)
CORE = load("state_location_core_under_test", SCRIPTS / "beyin_v3.py")
import beyin_v3 as runtime
import beyin_v3_hook as hook
import beyin_v3_retention as retention
HOOK = SCRIPTS / "beyin_v3_hook.py"
ENTRY = load("state_location_entry", ROOT / "scripts/beyin_entry.py")

SEP = chr(92)
CONTAINER = SEP.join(("C:", "Users", "ada", "AppData", "Local", "Packages", "Client_pzs8sxrjxfjjc", "LocalCache",
                      "Local", "beyin-v3", "ab12"))
UPDATE_GUIDE = "https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/UPDATE.md"
MACHINES_GUIDE = "https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md"


class StateLocationTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(ScratchDirectory(prefix="v3-state-location-"))).resolve()
        self.vault = base / "vault"
        self.state = base / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.env = dict(isolated_env(base / "home"), BEYIN_UPDATES_OFF="1")

    def install(self, state):
        done = install_here(self.vault, state, self.env, repeated=False)
        self.assertEqual(done.returncode, 0, done.stderr)

    def beyin(self, *args, start=run_here):
        done = as_text(start(self.vault / "beyin.py", args, self.state, self.env))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def pin(self, value):
        (self.vault / ".beyin-runtime.json").write_text(json.dumps({"state": value, "schema": 1}), encoding="utf-8")

    def installed(self, directory):
        Path(directory).mkdir(parents=True, exist_ok=True)
        (Path(directory) / "v3-install.json").write_text("{}", encoding="utf-8")

    def report(self, state=None):
        return CLI.state_location(self.vault, Path(state or self.state))

    def codes(self, report):
        return [warning.split(":", 1)[0] for warning in report["warnings"]]

    def test_each_kind_of_pin_has_its_report(self):
        elsewhere, other = self.state / "elsewhere", self.state.parent / "other"
        self.installed(self.state)
        self.installed(other)
        invalid = str(self.state / "bad") + "\0state"
        before_packages = SEP.join(("D:", "LocalCache", "Packages", "beyin-v3"))
        # (case, pin or raw file, effective state, fields, a warning; None: no warning at all)
        cases = (
            ("no file", None, self.state,
             {"pin_status": "absent", "pinned_state": None, "installed_at_pinned_state": None}, None),
            ("installed there", str(self.state), self.state,
             {"pin_status": "present", "installed_at_pinned_state": True, "pin_resolves_elsewhere": False,
              "pinned_in_package_container": False, "sibling_state_roots": []}, None),
            ("not JSON", b"{not json", self.state, {"pin_status": "unreadable"}, None),
            ("not an object", b"[1]", self.state, {"pin_status": "unreadable"}, None),
            ("in a package container", CONTAINER, self.state,
             {"pinned_in_package_container": True}, "pinned_in_package_container"),
            ("LocalCache before Packages", before_packages, self.state, {"pinned_in_package_container": False}, ""),
            ("nothing installed there", str(elsewhere), elsewhere,
             {"installed_at_pinned_state": False}, "pinned_state_empty"),
            ("another state in use", str(self.state), other, {}, "effective_state_differs"),
            ("not a path", invalid, self.state,
             {"pinned_state": invalid, "installed_at_pinned_state": False}, "invalid_state_path"),
        )
        for case, pin, state, fields, warning in cases:
            with self.subTest(case=case):
                if isinstance(pin, bytes):
                    (self.vault / ".beyin-runtime.json").write_bytes(pin)
                elif pin is not None:
                    self.pin(pin)
                report = self.report(state)
                self.assertEqual({name: report[name] for name in fields}, fields)
                if warning is None:
                    self.assertEqual(report["warnings"], [])
                elif warning:
                    self.assertIn(warning, self.codes(report))
                if warning == "pinned_in_package_container":
                    self.assertTrue(any(UPDATE_GUIDE in text for text in report["warnings"]))

    def default_root(self, base, key, package=None):
        parts = [base, "Packages", package, "LocalCache", "Local"] if package else [base]
        root = Path(*[str(part) for part in parts]) / "beyin-v3" / key
        self.installed(root)
        return root

    def test_only_two_roots_of_one_vault_are_a_split(self):
        client = "Client_pzs8sxrjxfjjc"
        for case, second, reported, siblings, split in (
                ("one root", None, 0, 1, False),
                ("both sides of the redirect", ("ab12", client), 0, 2, True),
                ("seen from the contained side", ("ab12", client), 1, 2, True),
                ("the key of another vault", ("cd34", client), 0, 1, False)):
            with self.subTest(case=case):
                local = self.state.parent / case / "Local"
                roots = [self.default_root(local, "ab12")]
                if second:
                    roots.append(self.default_root(local, *second))
                self.pin(str(roots[reported]))
                report = self.report(roots[reported])
                self.assertEqual(set(report["sibling_state_roots"]), set(map(str, roots[:siblings])))
                self.assertEqual("state_split" in self.codes(report), split)

    def test_redirected_spelling_of_one_root_is_not_a_split(self):
        local = self.state.parent / "Local"
        contained = self.default_root(local, "ab12", package="Client_pzs8sxrjxfjjc")
        (local / "beyin-v3").mkdir(parents=True)
        if link_directory(contained, local / "beyin-v3" / "ab12") is None:
            self.skipTest("directory links unavailable on this runner")
        self.pin(str(contained))
        report = self.report(contained)
        self.assertEqual(len(report["sibling_state_roots"]), 1)
        self.assertNotIn("state_split", self.codes(report))

    def test_pin_resolving_elsewhere_warns_only_on_windows(self):
        target = self.state.parent / "real-state"
        self.installed(target)
        link = self.state.parent / "linked-state"
        if link_directory(target, link) is None:
            self.skipTest("directory links unavailable on this runner")
        self.pin(str(link))
        posix = CLI.state_location(self.vault, target, windows=False)
        self.assertTrue(posix["pin_resolves_elsewhere"])
        self.assertEqual(posix["warnings"], [])
        windows = CLI.state_location(self.vault, target, windows=True)
        self.assertEqual(self.codes(windows), ["pin_resolves_elsewhere"])

    def test_invalid_pin_falls_back_even_when_resolve_accepts_it(self):
        # Windows 3.13 non-strict realpath can return a NUL-containing path unchanged.
        invalid = self.state / "bad\0state"
        self.pin(str(invalid))
        original = Path.resolve
        def nonstrict(path, *args, **kwargs):
            return path if path == invalid else original(path, *args, **kwargs)
        for resolve in (CLI.resolve_state, CORE.resolve_state):
            with self.subTest(resolve=resolve.__module__), \
                    patch.object(Path, "resolve", nonstrict), \
                    patch.dict(os.environ, self.env, clear=True):
                expected = CLI.default_state(self.vault).resolve()
                self.assertEqual(resolve(self.vault, invalid), expected)
                report = self.report()
                self.assertEqual(self.codes(report), ["invalid_state_path"])
                self.assertIsNone(report["pinned_resolves_here_to"])

    def test_invalid_pin_stat_error_is_reported_but_missing_state_is_allowed(self):
        candidate = self.state / "not-created"
        self.pin(str(candidate))
        original = Path.stat
        def invalid_stat(path, *args, **kwargs):
            if path == candidate:
                raise OSError(22, "invalid state path")
            return original(path, *args, **kwargs)
        for resolve in (CLI.resolve_state, CORE.resolve_state):
            with self.subTest(resolve=resolve.__module__), \
                    patch.dict(os.environ, self.env, clear=True):
                self.assertEqual(resolve(self.vault, candidate), candidate.resolve())
                with patch.object(Path, "stat", invalid_stat):
                    self.assertEqual(resolve(self.vault, candidate), CLI.default_state(self.vault).resolve())
                    self.assertEqual(self.codes(self.report()), ["invalid_state_path"])

    def test_installed_doctor_and_hook_keep_the_invalid_pin_fallback(self):
        self.install(self.state)
        self.pin(str(self.state / "bad") + "\0state")
        doctor = self.beyin("doctor")
        location = json.loads(doctor.stdout)["state_location"]
        self.assertIn("invalid_state_path", self.codes(location))
        self.assertIn(self.state.parent / "home", Path(location["effective_state"]).parents)
        self.assertIn("install_v3.py", doctor.stderr)
        # A NUL can arrive through the pin even though an OS command line cannot carry it.
        hook = run_here(self.vault / ".claude/scripts/beyin_v3_hook.py",
                        ["--vault", self.vault, "--state", str(self.state) + chr(0),
                         "--harness", "claude", "--metadata-only"], self.vault, self.env,
                        {"hook_event_name": "SessionEnd", "session_id": "invalid-pin"})
        self.assertEqual(hook.returncode, 0, hook.stderr)
        self.assertEqual(json.loads(hook.stdout), {})
        self.assertTrue((Path(location["effective_state"]) / "hook-queue").is_dir())

    def test_doctor_counts_a_foreign_pin_only_without_a_local_installation(self):
        with patch.dict(os.environ, self.env, clear=True):
            local = CLI.default_state(self.vault)
        self.install(local)
        pins = ([r"C:\Users\ayse\AppData\Local\beyin-v3\0123456789abcdef"] if os.name == "nt" else
                ["/Users/ayse/Library/Application Support/beyin-v3/0123456789abcdef", r"E:\Beyin-State"])
        if os.name != "nt":  # there a drive path is absolute
            self.pin(pins[-1])
            report = json.loads(self.beyin("doctor", "--json").stdout)
            location = report["state_location"]
            self.assertEqual(report["status"], "never_seen")
            self.assertEqual(self.codes(location), ["pinned_state_not_absolute"], location)
            self.assertEqual((location["pinned_state"], location["effective_state"]), (pins[-1], str(local)))
            self.assertTrue(location["installed_at_effective_state"])
            self.assertIsNone(location["pinned_resolves_here_to"])
            self.assertIsNone(location["installed_at_pinned_state"])
        self.beyin("sync")  # before it, doctor asks for that first
        for installed, summary in ((True, "Her şey yolunda"), (False, "Bakmanız gereken 1 şey var.")):
            if not installed:
                local.rename(local.with_name("lost"))
            for pin in pins:
                with self.subTest(pin=pin, installed=installed):
                    self.pin(pin)
                    output = self.beyin("doctor", "--human").stdout
                    self.assertTrue(output.startswith(summary), output)
                    self.assertIn("State konumu (bilgi)", output)
                    self.assertEqual("kurulum kaydı yok" in output, not installed, output)
        self.assertFalse(local.exists())

    def test_installed_doctor_counts_empty_local_pin(self):
        self.install(self.state)
        self.pin(str(self.state / "missing-install"))
        report = json.loads(self.beyin("--state", self.state, "doctor", "--json").stdout)
        self.assertIn("pinned_state_empty", self.codes(report["state_location"]))
        self.assertIn('2 ', self.beyin('--state', self.state, 'doctor', '--human').stdout.splitlines()[0])

    def test_doctor_reports_a_quiet_location_and_keeps_its_status(self):
        self.installed(self.state)
        self.pin(str(self.state))
        done = run_here(SOURCE_CLI, ["--vault", self.vault, "--state", self.state, "doctor"], self.state.parent,
                        self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        doctor = json.loads(done.stdout)
        self.assertEqual(doctor["state_location"]["warnings"], [])
        self.assertNotEqual(doctor.get("status"), "needs_attention")

    def test_a_failing_location_report_never_hides_doctor(self):
        with patch.dict(os.environ, self.env, clear=True), patch.object(CLI, 'state_location', side_effect=OSError):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(CLI.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor']), 0)
        doctor = json.loads(output.getvalue())
        self.assertEqual(doctor["state_location"]["status"], "unavailable")
        self.assertIn("lifecycle", doctor)

    def test_human_doctor_names_each_warning_with_ascii_fallback(self):
        location = {"warnings": ["state_split: x", "pinned_in_package_container: x",
                                 "pin_resolves_elsewhere: x", "pinned_state_empty: x",
                                 "pinned_state_not_absolute: x"],
                    "sibling_state_roots": ["A", "B"], "pinned_resolves_here_to": "C"}
        text = ENTRY.human_result({"status": "observed_metadata", "state_location": location}, "doctor", "3.4.0")
        lines = [line for line in text.splitlines() if line.startswith("State konumu (bilgi): ")]
        self.assertEqual(len(lines), 5)
        for line, named in zip(lines, (("(A, B)", UPDATE_GUIDE), (UPDATE_GUIDE,), ("(C)",), (MACHINES_GUIDE,))):
            for part in named:
                self.assertIn(part, line)
        ascii_stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
        for line in lines:
            self.assertEqual(ENTRY.safe_stream_text(line, ascii_stream), ENTRY.turkish_to_ascii(line))
            self.assertTrue(ENTRY.turkish_to_ascii(line).isascii(), line)
        quiet = ENTRY.human_result({"status": "observed_metadata",
                                    "state_location": {"status": "unavailable", "warnings": []}}, "doctor", "3.4.0")
        self.assertNotIn("State konumu", quiet)

    @unittest.skipIf(os.name == "nt", "POSIX rejection of Windows drive --state paths")
    def test_posix_installer_and_cli_reject_windows_drive_state_without_creating_dirs(self):
        work = self.state.parent / "work"
        work.mkdir()
        for raw_state, cwd, start in (("E:" + SEP + "Beyin-State", work, run_here),
                                      ("C:/", work, run_here), (CONTAINER, self.vault, run_python)):
            for script, extra in ((INSTALLER, []), (INSTALLER, ["--plan"]), (INSTALLER, ["--reconcile-hooks"]),
                                  (INSTALLER, ["--index-exclude-dir", "node_modules"]), (SOURCE_CLI, ["init"])):
                with self.subTest(raw_state=raw_state, cwd=cwd.name, script=script.name, extra=extra):
                    res = start(script, ["--vault", self.vault, "--state", raw_state, *extra], cwd, self.env)
                    self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
                    payload = json.loads(res.stderr)
                    self.assertEqual(payload["error"], "ValueError")
                    self.assertIn("Windows drive", payload["message"])
                    self.assertEqual([*work.iterdir(), *self.vault.iterdir()], [])

    @unittest.skipIf(os.name == "nt", "Windows reads these paths itself")
    def test_posix_never_makes_a_folder_named_after_a_windows_path(self):
        self.install(self.state)
        work, other = self.state.parent / "work", self.state.parent / "other"
        work.mkdir()
        other.mkdir()
        beyin = self.vault / "beyin.py"
        def refused(raw, message, script, *args):
            with self.subTest(raw=raw, script=script.name, args=args):
                call = as_text(run_here(script, args, work, self.env))
                self.assertEqual(call.returncode, 1, call.stdout + call.stderr)
                self.assertIn(message, call.stderr)
                self.assertEqual([*work.iterdir(), *other.iterdir()], [])
        # beyin.py runs these commands itself; they never reach the check in the CLI's main.
        for raw in ("E:" + SEP + "Beyin-State", "C:/"):
            for command in ("recover", "rollback", "durum"):
                refused(raw, "Windows drive", beyin, "--state", raw, command, "--json")
        # A network share, a drive without a separator and an unexpanded variable are relative names on POSIX.
        for raw in (SEP * 2 + SEP.join(("nas", "beyin", "state")), "E:Beyin-State", "%LOCALAPPDATA%" + SEP + "beyin"):
            with patch.dict(os.environ, self.env, clear=True):
                for module in (CLI, CORE):
                    with self.subTest(raw=raw, resolve=module.__name__):
                        self.assertEqual(module.resolve_state(self.vault, Path(raw)),
                                         CLI.default_state(self.vault).resolve())
            message = "--state cannot be a Windows"
            refused(raw, message, INSTALLER, "--vault", other, "--state", raw)
            refused(raw, message, SOURCE_CLI, "--vault", other, "--state", raw, "init")
            refused(raw, message, beyin, "--state", raw, "recover", "--json")

    @unittest.skipIf(os.name == "nt", "POSIX fallback for foreign Windows MSIX container pins")
    def test_posix_resolve_state_falls_back_on_windows_msix_container_paths(self):
        hook_work = self.state.parent / "hook_work"
        hook_work.mkdir()
        local_container = self.state / "Packages" / "client" / "LocalCache" / "local"
        with patch.dict(os.environ, self.env, clear=True):
            expected = CLI.default_state(self.vault).resolve()
            for resolve in (CLI.resolve_state, CORE.resolve_state):
                for raw in (CONTAINER, CONTAINER.replace(SEP, "/"), "C:/"):
                    with self.subTest(resolve=resolve.__module__, raw=raw):
                        self.assertEqual(resolve(self.vault, Path(raw)), expected)
                self.assertEqual(resolve(self.vault, local_container), local_container)
        self.install(self.state)
        hook = run_python(self.vault / ".claude/scripts/beyin_v3_hook.py",
                          ["--vault", self.vault, "--state", CONTAINER, "--harness", "claude"], hook_work, self.env,
                          {"hook_event_name": "SessionStart", "session_id": "msix-foreign"})
        self.assertEqual(hook.returncode, 0, hook.stderr)
        self.assertEqual(list(hook_work.iterdir()), [])
        self.assertTrue((expected / "hook-queue").is_dir())

class StateWriteRefusedClassifierTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-state-refused-unit-'))).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'local' / 'beyin-v3' / 'key'

    def refused(self, exc):
        return CLI.state_write_refused(exc, self.state)

    def test_a_permission_refusal_inside_or_above_the_state_is_recognized(self):
        above = self.state.parent, self.state.parent.parent, Path(self.state.anchor)
        for code in (errno.EACCES, errno.EPERM, errno.EROFS):
            for path in (self.state / 'memory.sqlite3', self.state, *above):
                with self.subTest(errno=errno.errorcode[code], path=str(path)):
                    self.assertTrue(self.refused(PermissionError(code, os.strerror(code), str(path))))

    def test_the_second_path_of_a_rename_is_checked_too(self):
        exc = PermissionError(errno.EACCES, 'Permission denied', str(self.root / 'tmp' / 'x.tmp'),
                              None, str(self.state / 'hook-health.json'))
        self.assertTrue(self.refused(exc))

    def test_a_refusal_elsewhere_is_not_blamed_on_the_state(self):
        for path in (self.vault / 'not.md', self.root / 'other' / 'memory.sqlite3',
                     self.state.parent / 'other-key', None):
            with self.subTest(path=path):
                exc = PermissionError(errno.EACCES, 'Permission denied', None if path is None else str(path))
                self.assertFalse(self.refused(exc))

    def test_other_failures_on_the_state_are_not_permission_refusals(self):
        for code in (errno.ENOSPC, errno.EIO, errno.ENOENT, errno.EBUSY):
            with self.subTest(errno=errno.errorcode[code]):
                self.assertFalse(self.refused(OSError(code, os.strerror(code), str(self.state / 'memory.sqlite3'))))
        self.assertFalse(self.refused(ValueError('runtime belongs to another vault')))
        self.assertFalse(self.refused(sqlite3.OperationalError('no such table: records')))
        moved = sqlite3.OperationalError('attempt to write a readonly database')
        moved.sqlite_errorcode = sqlite3.SQLITE_READONLY_DBMOVED
        self.assertFalse(self.refused(moved))

    def test_windows_access_denied_and_write_protect_are_refusals(self):
        with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
            from beyin_v3_hook import permission_refused
        for winerror in (5, 19):
            exc = OSError(None, 'Access denied', str(self.state / 'memory.sqlite3'))
            exc.winerror = winerror
            self.assertTrue(permission_refused(exc))
            self.assertTrue(self.refused(exc))

    def test_database_refusal_is_distinct_from_a_busy_index(self):
        for code, refused in ((sqlite3.SQLITE_READONLY, True), (sqlite3.SQLITE_BUSY, False)):
            exc = sqlite3.OperationalError('sqlite')
            exc.sqlite_errorcode = code
            self.assertEqual(self.refused(exc), refused)


class CliStateWriteRefusedTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-state-refused-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        (self.vault / 'not.md').write_text(NOTE, encoding='utf-8', newline='\n')
        first = self.run_cli('sync', start=run_here)
        self.assertEqual(first.returncode, 0, first.stderr.decode())

    def run_cli(self, *args, state=None, start=run_python):
        env = inherited_env(PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1',
                            BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1')
        return start(SOURCE_CLI, ['--vault', self.vault, '--state', state or self.state, *args], self.root, env)

    def require_refused(self, probe, what):
        try:
            probe()
        except PermissionError:
            return
        self.skipTest(what + ' did not refuse a write for this user')

    def append_to_index(self):
        with open(self.state / 'memory.sqlite3', 'ab'):
            pass

    def deny_on_windows(self, rights):
        user = os.environ.get('USERNAME')
        if not user:
            self.skipTest('no USERNAME for an ACL entry')
        grant = subprocess.run(['icacls', str(self.state), '/deny', f'{user}:(OI)(CI){rights}'],
                               capture_output=True, timeout=60)
        if grant.returncode:
            self.skipTest('icacls could not add a deny entry here')
        self.addCleanup(subprocess.run, ['icacls', str(self.state), '/remove:d', user], capture_output=True, timeout=60)
        self.require_refused(self.append_to_index, 'the deny entry')

    def assert_named_refusal(self, state=None):
        (self.vault / 'not.md').write_text(NOTE + 'Degisti.\n', encoding='utf-8', newline='\n')
        receipt = ('receipt', '--harness', 'codex', '--session', 'sandboxed', '--event-id', 'refused-1',
                   '--summary', 'deneme', '--ref', 'not.md')
        for args in (('sync',), receipt):
            with self.subTest(command=args[0]):
                result = self.run_cli(*args, state=state)
                self.assertEqual(result.returncode, 1, result.stdout.decode())
                error = json.loads(result.stderr)
                self.assertIn(error['error'], ('PermissionError', 'OperationalError'))
                self.assertTrue(error['message'])
                self.assertIn('beyin.py doctor', error.get('hint', ''))

    @unittest.skipUnless(os.name == 'nt', 'Windows ACLs')
    def test_windows_state_that_refuses_file_data_writes(self):
        # Only file data and folder entries are refused: SQLite opens the index read-only and the
        # first write fails as "attempt to write a readonly database".
        self.deny_on_windows('(WD,AD)')
        self.assert_named_refusal()

    @unittest.skipUnless(os.name == 'nt', 'Windows ACLs')
    def test_windows_state_that_refuses_attribute_writes(self):
        # Attribute writes are refused too: the runtime's own chmod of the folder raises WinError 5.
        self.deny_on_windows('(WD,AD,WEA,WA)')
        self.assert_named_refusal()

    @unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                     'POSIX permissions and a non-root user')
    def test_posix_read_only_index_file(self):
        database = self.state / 'memory.sqlite3'
        database.chmod(stat.S_IRUSR)
        self.addCleanup(database.chmod, stat.S_IRUSR | stat.S_IWUSR)
        self.require_refused(self.append_to_index, 'a 0400 index file')
        self.assert_named_refusal()

    @unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                     'POSIX permissions and a non-root user')
    def test_posix_state_folder_that_cannot_be_created(self):
        # A sandbox that refuses the state location itself: the runtime's mkdir raises EACCES.
        parent = self.root / 'locked'
        parent.mkdir()
        parent.chmod(stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(parent.chmod, stat.S_IRWXU)
        self.require_refused(lambda: (parent / 'probe').mkdir(), 'a 0500 folder')
        self.assert_named_refusal(state=parent / 'state')

    def test_a_read_only_command_gets_no_write_hint(self):
        if os.name == 'nt':
            self.deny_on_windows('(W,D,DC,AD,WD)')
        else:
            if hasattr(os, 'geteuid') and os.geteuid() == 0:
                self.skipTest('POSIX permissions and a non-root user')
            self.state.chmod(0)
            self.addCleanup(self.state.chmod, stat.S_IRWXU)
            self.require_refused(lambda: os.listdir(self.state), 'a 0000 folder')
        result = self.run_cli('doctor')
        if result.returncode == 0:
            self.skipTest('doctor could still read this state')
        self.assertNotIn('beyin.py doctor', json.loads(result.stderr).get('hint', ''))

    def test_an_unrelated_error_gets_no_state_hint(self):
        result = self.run_cli('receipt', '--harness', 'codex', '--session', 'sandboxed', '--event-id', 'missing-ref',
                              '--summary', 'deneme', '--ref', 'yok.md', start=run_here)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('beyin.py doctor', json.loads(result.stderr).get('hint', ''))


NOTE = '---\nid: state-refusal-note\nkind: fact\nstatus: active\n---\nYerel kalan bir not.\n'


if __name__ == "__main__":
    unittest.main()


DAY = 86400
T0 = 1_900_000_000.0
HEX32 = 'a' * 32
HEX64 = 'b' * 64
TEMP = '.json.' + HEX32 + '.tmp'


class StateRetentionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-retention-'))).resolve()
        self.vault = self.root / 'Synthetic Arşiv Kasası'
        self.vault.mkdir()
        self.state = self.root / 'state outside vault'
        self.store = runtime.MemoryStore(self.state, self.vault)

    def db(self):
        return closing(sqlite3.connect(self.store.database))

    def note(self, name, revisions=1):
        (self.vault / (name + '.md')).write_text('Müşteri notu ' + name + '\n', encoding='utf-8')
        self.store.ingest({'id': name, 'text': 'Şifre değil, örnek ' + name, 'source': name + '.md'})
        for revision in range(1, revisions):
            self.store.update_task(name, revision, {'status': 'adım-' + str(revision)})

    def delete(self, name):
        with self.db() as db, db:
            payload = db.execute('SELECT payload FROM records WHERE id=?', (name,)).fetchone()[0]
            db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('delete',?,?,?)",
                       (name, json.loads(payload)['revision'], payload))
            db.execute('DELETE FROM records WHERE id=?', (name,))
        (self.vault / (name + '.md')).unlink()

    def sequences(self, record_id=None):
        with self.db() as db:
            query, values = 'SELECT sequence FROM events', ()
            if record_id is not None:
                query, values = query + ' WHERE record_id=?', (record_id,)
            return [row[0] for row in db.execute(query + ' ORDER BY sequence', values)]

    def metadata(self, key):
        with self.db() as db:
            row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        return row[0] if row else None

    def test_per_record_cap_keeps_newest_snapshots_and_history(self):
        self.note('hot', revisions=15)
        self.note('calm', revisions=3)
        before = self.sequences('hot')
        result = retention.maintain(self.store, now=T0)
        self.assertEqual(result['events_removed'], 5)
        self.assertEqual(self.sequences('hot'), before[-retention.EVENTS_PER_RECORD:])
        self.assertEqual(len(self.sequences('calm')), 3)
        history = self.store.history('hot')
        self.assertEqual([entry['revision'] for entry in history], list(range(6, 16)))
        self.assertEqual(history[-1]['record']['status'], 'adım-14')

    def test_age_window_from_sequence_marks_keeps_current_records_and_recent_trails(self):
        self.note('kept', revisions=4)
        self.note('gone')
        self.delete('gone')
        latest_kept = self.sequences('kept')[-1]
        self.assertEqual(retention.maintain(self.store, now=T0)['events_removed'], 0)
        self.assertEqual(json.loads(self.metadata(retention.MARKS_KEY)), [[int(T0), self.sequences()[-1]]])
        self.note('fresh', revisions=2)
        self.assertEqual(retention.maintain(self.store, now=T0 + 29 * DAY)['events_removed'], 0)
        self.assertEqual(self.store.history('gone')[-1]['event_type'], 'delete')
        # Day 31: everything at or below the first mark is old, except each current record's newest.
        result = retention.maintain(self.store, now=T0 + 31 * DAY)
        self.assertEqual(result['events_removed'], 5)
        self.assertEqual(self.sequences('kept'), [latest_kept])
        self.assertEqual(self.sequences('gone'), [])
        self.assertEqual(len(self.sequences('fresh')), 2)
        self.assertEqual([entry['revision'] for entry in self.store.history('kept')], [4])
        self.assertEqual(self.store.history('gone'), [])
        self.assertEqual(len(self.store.history('fresh')), 2)
        marks = json.loads(self.metadata(retention.MARKS_KEY))
        self.assertEqual([mark[0] for mark in marks], [int(T0), int(T0 + 29 * DAY), int(T0 + 31 * DAY)])

    def test_newest_row_and_sequence_numbers_survive_pruning_and_vacuum(self):
        self.note('a')
        self.note('b')
        self.delete('b')
        top = self.sequences()[-1]
        retention.maintain(self.store, now=T0)
        retention.compact(self.store, now=T0 + 40 * DAY)
        # The deleted record's final event is the table's newest row: MAX(sequence) stays.
        self.assertEqual(self.sequences()[-1], top)
        self.store.update_task('a', 1, {'status': 'açık'})
        self.assertGreater(self.sequences('a')[-1], top)

    def test_batches_continue_backlog_then_throttle_daily(self):
        self.note('hot', revisions=15)
        counts = [retention.maintain(self.store, now=T0, batch=2)['events_removed'] for _ in range(3)]
        self.assertEqual(counts, [2, 2, 1])
        self.assertEqual(retention.maintain(self.store, now=T0 + 60)['status'], 'throttled')
        self.assertEqual(retention.maintain(self.store, now=T0 + DAY + 1)['status'], 'done')
        with self.db() as db, db:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (retention.CHECK_KEY, repr(T0 + 400 * DAY)))
        self.assertEqual(retention.maintain(self.store, now=T0 + 2 * DAY)['status'], 'done')

    def test_future_and_malformed_marks_never_age_events(self):
        self.note('hot', revisions=3)
        with self.db() as db, db:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       (retention.MARKS_KEY, json.dumps([[int(T0 + 500 * DAY), 99], 'bad', [-1, 3]])))
        self.assertEqual(retention.maintain(self.store, now=T0)['events_removed'], 0)
        self.assertEqual(json.loads(self.metadata(retention.MARKS_KEY)), [[int(T0), self.sequences()[-1]]])
        with self.db() as db, db:
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (retention.MARKS_KEY, '{not json'))
        self.assertEqual(retention.maintain(self.store, now=T0 + 2 * DAY)['events_removed'], 0)

    def maintain(self, days):
        return retention.maintain(self.store, now=T0 + days * DAY)

    def test_a_day_with_a_past_date_does_not_age_recent_events(self):
        self.note('hot', revisions=6)
        self.maintain(0)
        self.store.update_task('hot', 6, {'status': 'yanlış yıl'})
        kept = self.sequences('hot')
        for day in (-7 * 365, -7 * 365 + 1, 2):
            self.assertEqual(self.maintain(day)['events_removed'], 0)
        self.assertEqual(retention.compact(self.store, now=T0 + 2 * DAY)['events_removed'], 0)
        self.assertEqual(self.sequences('hot'), kept)
        self.assertEqual(self.maintain(33)['events_removed'], 0)
        self.assertEqual(self.maintain(34)['events_removed'], 6)

    def test_a_month_ahead_for_a_day_deletes_nothing(self):
        self.note('hot', revisions=6)
        self.maintain(0)
        self.maintain(1)
        kept = self.sequences('hot')
        self.assertEqual(retention.compact(self.store, dry_run=True, now=T0 + 32 * DAY)['events_prunable'], 0)
        self.assertEqual(self.maintain(32)['status'], 'waiting')
        self.assertEqual(self.maintain(32 + 1/24)['status'], 'throttled')
        for day in (2, 3, 29):
            self.assertEqual(self.maintain(day)['events_removed'], 0)
        self.assertEqual(self.sequences('hot'), kept)
        self.assertEqual(self.maintain(30)['events_removed'], 5)

    def test_state_compact_right_after_a_jump_waits_with_the_maintenance(self):
        self.note('hot', revisions=6)
        now = T0
        retention.maintain(self.store, now=now)
        kept = self.sequences('hot')
        for days in (35, 365):
            with self.subTest(days=days):
                ahead = now + days * DAY
                self.assertEqual(retention.maintain(self.store, now=ahead)['status'], 'waiting')
                for later in (10, 20, 3600, DAY - 60):
                    self.assertEqual(retention.compact(self.store, dry_run=True, now=ahead + later)['events_prunable'], 0)
                    self.assertEqual(retention.compact(self.store, now=ahead + later)['events_removed'], 0)
                now += DAY
                for run in (retention.maintain, retention.compact, retention.compact):
                    self.assertEqual(run(self.store, now=now)['events_removed'], 0)
                    now += 10
                self.assertEqual(self.sequences('hot'), kept)
        # A real break: the command alone also waits, and prunes once the date has held for a day.
        back = now + 60 * DAY
        self.assertEqual([retention.compact(self.store, now=back + later)['events_removed'] for later in (0, 10, DAY)], [0, 0, 5])

    def test_a_vault_opened_once_a_month_still_ages_out(self):
        for month in range(6):
            if month:
                self.store.update_task('hot', month, {'status': 'ay-' + str(month)})
            else:
                self.note('hot')
            retention.maintain(self.store, now=T0 + month * 31 * DAY)
        self.assertLessEqual(len(self.sequences('hot')), 3)

    def test_a_clock_corrected_to_just_before_the_last_mark_deletes_nothing(self):
        self.note('hot')
        for revision, now in enumerate((T0, T0 - 60 * DAY, T0 - 1, T0 + DAY, T0 + 2 * DAY), 1):
            self.assertEqual(retention.maintain(self.store, now=now)['events_removed'], 0)
            self.store.update_task('hot', revision, {'status': 'adım-' + str(revision)})
        self.assertEqual(len(self.sequences('hot')), 6)

    def test_a_clock_that_jumps_about_leaves_a_bounded_number_of_marks(self):
        self.note('hot')
        for step in range(125):
            for day in (-step * 2, 1000 + step, step):
                self.maintain(day)
        self.assertLessEqual(len(json.loads(self.metadata(retention.MARKS_KEY))), 100)

    def test_busy_index_skips_without_error(self):
        self.note('hot', revisions=15)
        busy = runtime.MemoryStore(self.state, self.vault, busy_timeout=0.05)
        holder = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute('BEGIN IMMEDIATE')
        self.assertEqual(retention.maintain(busy, now=T0)['status'], 'busy')
        holder.execute('ROLLBACK')
        self.assertEqual(len(self.sequences('hot')), 15)

    def stale(self, path, age=2 * DAY):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}', encoding='utf-8')
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def test_temp_sweep_removes_only_our_old_temp_names(self):
        removed = [self.stale(self.state / name) for name in (
            'hook-health' + TEMP, 'hook-error' + TEMP, '.index-ab_9xy12', '.passages-abcdefgh.tmp',
            'passages.json',  # 3.34.0's search cache in a vault whose prompts are off
            'hook-queue/' + HEX64 + TEMP, 'receipt-reminders/' + HEX64 + '.edited.' + HEX32 + '.tmp',
            '.hermes-local-context-ab_9xy12', '.mqueue-ab_9xy12', '.context-share-ab_9xy12',
            '.beyin-0123abcd', 'index-generations/.beyin-0123abcd', 'yeni-klasor/.beyin-0123abcd')]
        kept = [self.stale(self.state / name, age=60) for name in (
            'hook-health.json.' + 'c' * 32 + '.tmp', '.context-share-cd_9xy12', 'yeni-klasor/.beyin-4567abcd')]
        kept += [self.stale(self.state / name) for name in (
            'notlar.tmp', '.index-short', '.mqueue-short', 'hook-health.json.' + 'F' * 32 + '.tmp', 'other' + TEMP,
            'hook-queue/' + HEX64 + '.json', 'hook-done/' + HEX64 + TEMP, 'yeni-klasor/.beyin-0123abcd-notlar')]
        kept += [self.stale(self.vault / name) for name in ('hook-health' + TEMP, 'Notlar/.beyin-0123abcd')]
        (self.state / ('hook-error.json.' + 'd' * 32 + '.tmp')).mkdir()
        if os.name != 'nt':
            os.symlink(self.vault / 'outside', self.state / ('hook-error.json.' + 'e' * 32 + '.tmp'))
        self.assertEqual(retention.stale_temp_files(self.state), sorted(removed))
        self.assertEqual(retention.sweep_temp_files(self.state), len(removed))
        self.assertFalse(any(path.exists() for path in removed))
        self.assertTrue(all(path.exists() for path in kept))

    def test_antigravity_markers_and_notices_go_after_a_day_and_the_key_stays(self):
        # #903: one marker per Antigravity conversation; without pruning the folder only grew.
        for name in ('antigravity-sessions', 'antigravity-notices'):
            with self.subTest(folder=name):
                folder = self.state / name
                old = [self.stale(folder / (HEX64 + '.json')),
                       self.stale(folder / ('0123456789abcdef' * 4 + '.json'),
                                  age=retention.SESSION_MARKER_MAX_AGE_SECONDS + 60)]
                temp = [self.stale(folder / (HEX64 + TEMP))]
                kept = [self.stale(folder / ('c' * 64 + '.json'), age=60),
                        self.stale(folder / ('d' * 64 + '.json'), age=retention.SESSION_MARKER_MAX_AGE_SECONDS - 60),
                        self.stale(folder / ('E' * 64 + '.json')),
                        self.stale(folder / ('e' * 63 + '.json')),
                        self.stale(self.state / (HEX64 + '.json')),
                        self.stale(self.vault / name / (HEX64 + '.json'))]
                if name == 'antigravity-sessions':
                    temp.append(self.stale(folder / ('key' + TEMP)))
                    kept.append(self.stale(folder / 'key.json', age=30 * DAY))
                (folder / ('9' * 64 + '.json')).mkdir()
                self.assertEqual(retention.stale_session_markers(self.state), sorted(old))
                self.assertEqual(retention.stale_temp_files(self.state), sorted(temp))
                plan = retention.compact(self.store, dry_run=True)
                self.assertEqual((plan['status'], plan['stale_session_markers']), ('planned', 2))
                self.assertTrue(all(path.exists() for path in old))
                with self.db() as db, db:  # maintenance runs once a day
                    db.execute('DELETE FROM metadata WHERE key=?', (retention.CHECK_KEY,))
                result = retention.maintain(self.store)
                self.assertEqual((result['session_markers_removed'], result['temp_files_removed']), (2, len(temp)))
                self.assertFalse(any(path.exists() for path in old + temp))
                self.assertTrue(all(path.exists() for path in kept))
                again = self.stale(folder / ('f' * 64 + '.json'))
                self.assertEqual(retention.compact(self.store)['session_markers_removed'], 1)
                self.assertFalse(again.exists())
                self.assertEqual(retention.sweep_session_markers(self.state), 0)

    def test_receipt_reminder_files_go_after_the_window_and_an_opt_out_stays(self):
        folder = self.state / 'receipt-reminders'
        age = retention.EVENT_RETENTION_DAYS * DAY + 60
        old = [self.stale(folder / (HEX64 + suffix), age=age)
               for suffix in ('.done', '.kdone', '.edited', '.cli', '.prompt', '.pending-receipt', '.pending-knowledge',
                              '.pending-context-fill')]
        for path in old[:3]:
            path.write_text('{"at": 1}', encoding='utf-8')
            os.utime(path, (time.time() - age,) * 2)
        kept = [self.stale(folder / ('c' * 64 + '.edited'), age=age - 120),
                self.stale(folder / ('d' * 64 + '.optout'), age=age),
                self.stale(folder / 'receipt-reminder.lock', age=age)]
        legacy = [folder / ('e' * 64 + suffix) for suffix in ('.done', '.kdone')]
        for path in legacy:
            self.stale(path, age=age).write_bytes(b'')
            os.utime(path, (time.time() - age,) * 2)
        self.assertEqual(retention.stale_session_markers(self.state), sorted(old))
        self.assertEqual(retention.maintain(self.store)['session_markers_removed'], len(old))
        self.assertTrue(all(path.exists() for path in kept + legacy))
        self.assertTrue(hook.reminder_opt_out(folder, 'd' * 64))
        self.assertTrue(hook.reminder_opt_out(folder, 'e' * 64))

    def test_bridged_session_keys_go_with_the_write_log_rows_they_name(self):
        folder = self.state / 'bridged-sessions'
        old = self.stale(folder / (HEX64 + '.json'), age=retention.EVENT_RETENTION_DAYS * DAY + 60)
        temp = self.stale(folder / (HEX64 + '.json.' + HEX32 + '.tmp'))
        kept = [self.stale(folder / ('c' * 64 + '.json'), age=retention.EVENT_RETENTION_DAYS * DAY - 60),
                self.stale(folder / 'not.json', age=60 * DAY)]
        self.assertEqual(retention.stale_session_markers(self.state), [old])
        self.assertEqual(retention.stale_temp_files(self.state), [temp])
        self.assertTrue(all(path.exists() for path in kept))

    def test_session_marker_sweep_ignores_missing_and_linked_folders(self):
        self.assertEqual(retention.sweep_session_markers(self.state), 0)
        if os.name == 'nt':
            self.skipTest('directory symlinks need extra privileges on Windows')
        outside = self.root / 'outside markers'
        old = self.stale(outside / (HEX64 + '.json'))
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'antigravity-sessions').symlink_to(outside, target_is_directory=True)
        self.assertEqual(retention.sweep_session_markers(self.state), 0)
        self.assertTrue(old.exists())

    @unittest.skipUnless(os.name == 'posix', 'cleanup fails closed without POSIX directory descriptors')
    def test_jev_cache_sweep_removes_only_expired_entries(self):
        """#772: expired Jev score entries never leave `.cache/jev` unless the same request returns."""
        folder = self.state / '.cache' / 'jev'
        expired = [self.stale(folder / ('a' * 64 + '.json')),
                   self.stale(folder / ('0123456789abcdef' * 4 + '.json'), age=retention.JEV_CACHE_MAX_AGE_SECONDS + 60)]
        kept = [self.stale(folder / ('b' * 64 + '.json'), age=60),
                self.stale(folder / ('c' * 64 + '.json'), age=retention.JEV_CACHE_MAX_AGE_SECONDS - 60),
                self.stale(folder / 'notlar.json'),
                self.stale(folder / ('d' * 63 + '.json')),
                self.stale(folder / ('E' * 64 + '.json')),
                self.stale(folder / ('f' * 64 + '.json.bak')),
                self.stale(self.state / '.cache' / 'other' / ('a' * 64 + '.json')),
                self.stale(self.state / ('a' * 64 + '.json')),
                self.stale(self.vault / '.cache' / 'jev' / ('a' * 64 + '.json'))]
        (folder / ('9' * 64 + '.json')).mkdir()
        if os.name != 'nt':
            os.symlink(self.vault / 'outside', folder / ('8' * 64 + '.json'))
        self.assertEqual(retention.expired_jev_cache(self.state), sorted(expired))
        self.assertEqual(retention.sweep_jev_cache(self.state), len(expired))
        self.assertFalse(any(path.exists() for path in expired))
        self.assertTrue(all(path.exists() for path in kept))
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)

    def test_jev_cache_sweep_ignores_missing_and_linked_folders(self):
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertFalse((self.state / '.cache').exists())
        if os.name == 'nt':
            self.skipTest('directory symlinks need extra privileges on Windows')
        outside = self.root / 'outside cache'
        old = self.stale(outside / 'jev' / ('a' * 64 + '.json'))
        (self.state / '.cache').symlink_to(outside, target_is_directory=True)
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertTrue(old.exists())
        (self.state / '.cache').unlink()
        (self.state / '.cache').mkdir()
        (self.state / '.cache' / 'jev').symlink_to(outside / 'jev', target_is_directory=True)
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertTrue(old.exists())

    @unittest.skipUnless(os.name == 'posix', 'cleanup fails closed without POSIX directory descriptors')
    def test_maintenance_compact_and_doctor_report_the_jev_cache(self):
        folder = self.state / '.cache' / 'jev'
        old, fresh = self.stale(folder / ('a' * 64 + '.json')), self.stale(folder / ('b' * 64 + '.json'), age=60)
        self.assertEqual(retention.storage_report(self.state)['expired_jev_cache'], 1)
        plan = retention.compact(self.store, dry_run=True)
        self.assertEqual((plan['status'], plan['expired_jev_cache']), ('planned', 1))
        self.assertTrue(old.exists())
        self.assertEqual(retention.maintain(self.store)['jev_cache_removed'], 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        again = self.stale(folder / ('c' * 64 + '.json'))
        self.assertEqual(retention.compact(self.store)['jev_cache_removed'], 1)
        self.assertFalse(again.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(retention.storage_report(self.state)['expired_jev_cache'], 0)

    @unittest.skipUnless(os.name == 'posix', 'descriptor-anchored cleanup is POSIX only')
    def test_jev_cache_sweep_keeps_fresh_created_at_with_old_mtime(self):
        path = self.stale(self.state / '.cache' / 'jev' / ('a' * 64 + '.json'))
        path.write_text(json.dumps({'created_at': time.time()}))
        os.utime(path, (time.time() - 2 * DAY,) * 2)
        self.assertEqual(retention.sweep_jev_cache(self.state), 0)
        self.assertTrue(path.exists())

    @unittest.skipUnless(os.name == 'posix', 'descriptor-anchored cleanup is POSIX only')
    def test_jev_cache_sweep_anchors_parent_during_symlink_swap(self):
        folder = self.state / '.cache' / 'jev'
        old = self.stale(folder / ('a' * 64 + '.json'))
        outside = self.root / 'outside'
        outside.mkdir()
        victim = self.stale(outside / old.name)
        scan = retention._expired_jev_names
        def swap(fd, now):
            names = scan(fd, now)
            folder.rename(folder.with_name('original'))
            folder.symlink_to(outside, target_is_directory=True)
            return names
        with patch.object(retention, '_expired_jev_names', side_effect=swap):
            self.assertEqual(retention.sweep_jev_cache(self.state), 1)
        self.assertTrue(victim.exists())
        self.assertFalse((folder.with_name('original') / old.name).exists())

    @unittest.skipUnless(os.name == 'posix', 'directory locks are POSIX only')
    def test_jev_cache_publisher_and_sweep_lock_exclude_each_other(self):
        old = self.stale(self.state / '.cache' / 'jev' / ('a' * 64 + '.json'))
        with retention.jev_cache_directory(self.state) as first:
            self.assertIsNotNone(first)
            with retention.jev_cache_directory(self.state) as second:
                self.assertIsNone(second)
            self.assertEqual(retention.sweep_jev_cache(self.state), 0)
            self.assertTrue(old.exists())
        self.assertEqual(retention.sweep_jev_cache(self.state), 1)

    @unittest.skipUnless(os.name == 'posix', 'descriptor-anchored cleanup is POSIX only')
    def test_jev_cache_malformed_numeric_and_nested_json_do_not_crash(self):
        folder = self.state / '.cache' / 'jev'
        future = self.stale(folder / ('a' * 64 + '.json'))
        ancient = self.stale(folder / ('b' * 64 + '.json'))
        nested = self.stale(folder / ('c' * 64 + '.json'))
        future.write_text(json.dumps({'created_at': 10 ** 400}))
        ancient.write_text(json.dumps({'created_at': -(10 ** 400)}))
        nested.write_text('[' * 2000 + '0' + ']' * 2000)
        for path in (future, ancient, nested):
            os.utime(path, (0, 0))
        self.assertEqual(retention.sweep_jev_cache(self.state), 2)
        self.assertTrue(future.exists())
        self.assertFalse(ancient.exists())
        self.assertFalse(nested.exists())

    def test_jev_cleanup_unsupported_platform_fails_closed(self):
        old = self.stale(self.state / '.cache' / 'jev' / ('a' * 64 + '.json'))
        with patch.object(retention.os, 'name', 'nt'):
            self.assertEqual(retention.sweep_jev_cache(str(self.state)), 0)
            self.assertEqual(retention.expired_jev_cache(str(self.state)), [])
        self.assertTrue(old.exists())

    def test_jev_cache_age_matches_the_longest_accepted_cache_ttl(self):
        import beyin_v3_jev_client as client
        config = dict(client.DEFAULTS, cache_ttl=retention.JEV_CACHE_MAX_AGE_SECONDS)
        client._validated(config)
        with self.assertRaises(ValueError):
            client._validated(dict(config, cache_ttl=retention.JEV_CACHE_MAX_AGE_SECONDS + 1))

    def test_hook_atomic_removes_its_temp_when_the_write_fails(self):
        target = self.state / 'hook-health.json'
        with patch.object(os, 'replace', side_effect=PermissionError(13, 'denied')), self.assertRaises(PermissionError):
            hook.atomic(target, {'at': 1})
        with self.assertRaises(TypeError):
            hook.atomic(target, {'at': object()})
        self.assertEqual(sorted(path.name for path in self.state.glob('*.tmp')), [])
        self.assertFalse(target.exists())
        hook.atomic(target, {'at': 2})
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'at': 2})

    def auto_vacuum(self):
        with self.db() as db:
            return db.execute('PRAGMA auto_vacuum').fetchone()[0]

    def test_new_index_uses_incremental_auto_vacuum_and_worker_frees_pages(self):
        self.assertEqual(self.auto_vacuum(), 2)
        (self.vault / 'big.md').write_text('büyük\n', encoding='utf-8')
        self.store.ingest({'id': 'big', 'text': 'x' * 200_000, 'source': 'big.md'})
        for revision in range(1, 13):
            self.store.update_task('big', revision, {'status': 'açık-' + str(revision)})
        size = self.store.database.stat().st_size
        with patch.object(retention, 'INCREMENTAL_VACUUM_PAGES', 40), self.db() as db:
            page_size = db.execute('PRAGMA page_size').fetchone()[0]
            result = retention.maintain(self.store, now=T0)
            free = db.execute('PRAGMA freelist_count').fetchone()[0]
        self.assertEqual((result['events_removed'], result['pages_freed']), (3, 40))
        # Every counted page really left the file (3.11 freed one page per PRAGMA statement).
        self.assertEqual(self.store.database.stat().st_size, size - 40 * page_size)
        self.assertGreater(free, 0)
        self.assertEqual(retention.maintain(self.store, now=T0 + DAY + 1)['pages_freed'], min(free, 1024))
        with self.db() as db:
            self.assertEqual(db.execute('PRAGMA freelist_count').fetchone()[0], max(0, free - 1024))

    def legacy_store(self):
        """An index created before #585: auto_vacuum none, as 3.12.0 leaves it."""
        state = self.root / 'legacy state'
        state.mkdir()
        with closing(sqlite3.connect(state / 'memory.sqlite3')) as db:
            db.execute('CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        store = runtime.MemoryStore(state, self.vault)
        with closing(sqlite3.connect(store.database)) as db:
            self.assertEqual(db.execute('PRAGMA auto_vacuum').fetchone()[0], 0)
        return store

    def test_compact_dry_run_writes_nothing_then_vacuum_switches_legacy_index(self):
        self.store = self.legacy_store()
        (self.vault / 'big.md').write_text('büyük\n', encoding='utf-8')
        self.store.ingest({'id': 'big', 'text': 'x' * 100_000, 'source': 'big.md'})
        for revision in range(1, 15):
            self.store.update_task('big', revision, {'status': 'açık-' + str(revision)})
        temp = self.stale(self.store.state_dir / ('hook-health.json.' + HEX32 + '.tmp'))
        raw = self.store.database.read_bytes()
        plan = retention.compact(self.store, dry_run=True, now=T0)
        self.assertEqual((plan['status'], plan['events_prunable'], plan['stale_temp_files']), ('planned', 5, 1))
        self.assertGreater(plan['event_bytes_prunable'], 5 * 100_000)
        self.assertEqual(self.store.database.read_bytes(), raw)
        self.assertTrue(temp.exists())
        result = retention.compact(self.store, now=T0)
        self.assertEqual((result['status'], result['vacuum'], result['events_removed'], result['temp_files_removed']),
                         ('compacted', 'done', 5, 1))
        self.assertLess(result['database_bytes_after'], result['database_bytes_before'])
        self.assertEqual((result['auto_vacuum'], result['free_bytes']), ('incremental', 0))
        self.assertFalse(temp.exists())
        # The release before this one validates exactly these columns and the integrity check.
        with closing(sqlite3.connect(self.store.database)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            columns = {row[1] for row in db.execute('PRAGMA table_info(events)')}
        self.assertEqual(columns, {'sequence', 'event_type', 'record_id', 'revision', 'record'})
        self.assertEqual(len(self.store.history('big')), retention.EVENTS_PER_RECORD)

    def test_compact_reports_a_busy_index_and_keeps_it(self):
        self.note('hot', revisions=12)
        store = runtime.MemoryStore(self.state, self.vault, busy_timeout=0.05)
        reader = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(reader.close)
        def read_during_vacuum(*args):
            reader.execute('BEGIN')
            reader.execute('SELECT COUNT(*) FROM events').fetchone()
            return 0
        with patch.object(retention, 'sweep_temp_files', side_effect=read_during_vacuum):
            result = retention.compact(store, now=T0)
        self.assertEqual((result['status'], result['vacuum'], result['events_removed']), ('busy', 'busy', 2))
        reader.execute('COMMIT')
        self.assertEqual(len(self.sequences('hot')), 10)
        with self.db() as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')
        holder = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute('BEGIN IMMEDIATE')
        result = retention.compact(store, now=T0)
        holder.execute('ROLLBACK')
        self.assertEqual((result['status'], result['vacuum'], result['events_removed']), ('busy', 'skipped', 0))
        self.assertEqual(len(self.sequences('hot')), 10)

    def test_compact_handles_exclusive_lock_during_final_sizes_and_dry_run(self):
        self.note('hot', revisions=12)
        store = runtime.MemoryStore(self.state, self.vault, busy_timeout=0.05)
        holder = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(holder.close)
        def lock_exclusively(*args):
            holder.execute('BEGIN EXCLUSIVE')
            return 0
        with patch.object(retention, 'sweep_temp_files', side_effect=lock_exclusively):
            result = retention.compact(store, now=T0)
        holder.execute('ROLLBACK')
        self.assertEqual((result['status'], result['vacuum']), ('busy', 'busy'))
        real_sizes = retention._sizes
        def sizes_then_lock(path):
            sizes = real_sizes(path)
            holder.execute('BEGIN EXCLUSIVE')
            return sizes
        with patch.object(retention, '_sizes', side_effect=sizes_then_lock):
            result = retention.compact(store, dry_run=True, now=T0)
        holder.execute('ROLLBACK')
        self.assertEqual(result, {'status': 'busy', 'vacuum': 'skipped'})

    def test_storage_report_reads_only(self):
        self.note('hot', revisions=12)
        retention.maintain(self.store, now=T0)
        self.stale(self.state / ('hook-error.json.' + HEX32 + '.tmp'))
        before = (self.store.database.read_bytes(), self.store.database.stat().st_mtime_ns)
        with patch.object(retention, 'COMPACT_HINT_BYTES', 1):
            report = retention.storage_report(self.state)
        self.assertEqual((before[0], before[1]), (self.store.database.read_bytes(), self.store.database.stat().st_mtime_ns))
        self.assertEqual((report['status'], report['events'], report['stale_temp_files'], report['auto_vacuum']),
                         ('ok', 10, 1, 'incremental'))
        self.assertIn('compact_suggested', report)
        self.assertEqual(retention.storage_report(self.root / 'missing')['status'], 'absent')
        self.assertFalse((self.root / 'missing').exists())

    def test_entry_lines_for_state_compact_and_doctor_hint(self):
        text = ENTRY.human_result({'status': 'compacted', 'vacuum': 'done', 'events_removed': 3, 'temp_files_removed': 1,
                                   'database_bytes_before': 219 * 1048576, 'database_bytes_after': 34 * 1048576},
                                  'state-compact')
        self.assertIn('219.0 MB -> 34.0 MB', text)
        self.assertIn('Vault dosyalarına dokunulmadı.', text)
        plan = ENTRY.human_result({'status': 'planned', 'events_prunable': 7, 'event_bytes_prunable': 1048576,
                                   'stale_temp_files': 2}, 'state-compact')
        self.assertIn('Hiçbir şey değişmedi', plan)
        doctor = ENTRY.human_result({'status': 'observed_metadata', 'state_storage': {
            'compact_suggested': True, 'database_bytes': 219 * 1048576, 'free_bytes': 185 * 1048576}}, 'doctor', '3.12.0')
        self.assertIn('beyin.py state-compact', doctor)

    def test_compact_dry_run_matches_write_log_jump_guard(self):
        import beyin_v3_writelog as writelog
        with writelog.connect_log(self.store, write=True) as log:
            log.execute('CREATE TABLE IF NOT EXISTS write_log '
                        '(session TEXT, harness TEXT, at REAL, kind TEXT, source TEXT, '
                        'before_sha256 TEXT, after_sha256 TEXT)')
            # Older than LOG_JUMP_SECONDS before a fresh row: prune_write_log keeps it.
            log.execute("INSERT INTO write_log VALUES ('s1','claude',?,'cli','a','','b')",
                        (T0 - (retention.LOG_JUMP_SECONDS + 40 * 86400),))
            log.execute("INSERT INTO write_log VALUES ('s2','claude',?,'cli','c','','d')", (T0 - 10,))
        plan = retention.compact(self.store, dry_run=True, now=T0)
        real = retention.compact(self.store, dry_run=False, now=T0)
        self.assertEqual(plan['write_log_prunable'], real['write_log_removed'])
        self.assertEqual(plan['write_log_prunable'], 0)

    def test_compact_write_log_jump_guard_protects_receipt_write_context(self):
        import beyin_v3_writelog as writelog
        old_at = T0 - (retention.LOG_JUMP_SECONDS + 40 * 86400)
        new_at = T0 - 10
        with writelog.connect_log(self.store, write=True) as log:
            log.execute('CREATE TABLE IF NOT EXISTS write_log '
                        '(session TEXT, harness TEXT, at REAL, kind TEXT, source TEXT, '
                        'before_sha256 TEXT, after_sha256 TEXT)')
            log.execute('CREATE TABLE IF NOT EXISTS receipt_write_context '
                        '(fingerprint TEXT PRIMARY KEY, session TEXT NOT NULL, cutoff REAL NOT NULL)')
            log.execute("INSERT INTO write_log VALUES ('s1','claude',?,'cli','a','','b')", (old_at,))
            log.execute("INSERT INTO write_log VALUES ('s2','claude',?,'cli','c','','d')", (new_at,))
            log.execute("INSERT INTO receipt_write_context VALUES ('fp1','s1',?)", (old_at,))
            log.execute("INSERT INTO receipt_write_context VALUES ('fp2','s2',?)", (new_at,))
        plan = retention.compact(self.store, dry_run=True, now=T0)
        real = retention.compact(self.store, dry_run=False, now=T0)
        self.assertEqual(plan['write_log_prunable'], 0)
        self.assertEqual(real['write_log_removed'], 0)
        with writelog.connect_log(self.store) as log:
            self.assertEqual([r[0] for r in log.execute('SELECT fingerprint FROM receipt_write_context ORDER BY fingerprint')],
                             ['fp1', 'fp2'])
            self.assertEqual([r[0] for r in log.execute('SELECT session FROM write_log ORDER BY session')],
                             ['s1', 's2'])
        # Once the new date has held for a day, both old rows age out together.
        later = T0 + 86401
        self.assertEqual(retention.compact(self.store, dry_run=True, now=later)['write_log_prunable'], 2)
        self.assertEqual(retention.compact(self.store, dry_run=False, now=later)['write_log_removed'], 2)
        with writelog.connect_log(self.store) as log:
            self.assertEqual([r[0] for r in log.execute('SELECT fingerprint FROM receipt_write_context')], ['fp2'])
            self.assertEqual([r[0] for r in log.execute('SELECT session FROM write_log')], ['s2'])


class WorkerMaintenanceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-retention-worker-'))).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        home = self.root / 'home'
        home.mkdir()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), BEYIN_UPDATES_OFF='1',
                                 PYTHONDONTWRITEBYTECODE='1')

    def check_stamp(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT value FROM metadata WHERE key=?', (retention.CHECK_KEY,)).fetchone()
        return row

    def test_drain_runs_maintenance_only_when_asked(self):
        with patch.dict(os.environ, {'BEYIN_V3_INTERNAL': '1'}):
            for event, flags in [('SessionStart', {}), ('Stop', {'maintenance': True})]:
                payload = dict(hook_event_name=event, session_id='s', event_id='retention-' + event)
                hook.enqueue_event(self.vault, self.state, payload, 'claude')
                self.assertEqual(hook.drain_queue(self.vault, self.state, **flags)['processed'], 1)
                self.assertEqual(bool(self.check_stamp()), bool(flags))

    def test_waited_hooks_never_ask_their_worker_for_maintenance(self):
        with patch.object(subprocess, 'Popen') as spawn:
            spawn.return_value.pid = None
            spawn.return_value.wait.return_value = spawn.return_value.returncode = 0
            for event in ('SessionStart', 'UserPromptSubmit', 'Stop', 'SessionEnd'):
                payload = dict(hook_event_name=event, session_id='retention-session', event_id='worker-' + event,
                               cwd=str(self.vault), prompt='Arşiv notu nerede?')
                args = ['--vault', self.vault, '--state', self.state, '--harness', 'claude']
                result = run_here(HOOK, args, self.root, self.env, payload)
                self.assertEqual(result.returncode, 0, result.stderr)
        workers = [call.args[0] for call in spawn.call_args_list if '--harness' in call.args[0]]
        self.assertEqual(['--maintenance' in command for command in workers], [False, False, True, True])


if __name__ == '__main__':
    unittest.main()
