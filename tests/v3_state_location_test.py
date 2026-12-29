"""#113. Report redirected and invalid state pins and identify write refusals."""
from contextlib import redirect_stdout
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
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
        (self.vault / ".beyin-runtime.json").write_text(
            json.dumps({"state": value, "schema": 1}), encoding="utf-8")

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
        self.addCleanup(subprocess.run, ['icacls', str(self.state), '/remove:d', user],
                        capture_output=True, timeout=60)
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
