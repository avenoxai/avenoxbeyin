"""extras/hivemind: a hive whose remote is a folder on this machine (a path or file://) is a documented setup.

For such a remote, the git process that receives a push runs here, as this user, inside the shared
repository. Whoever can write that folder (the other member through a synced or network folder) can
put hooks and command-running settings in it. Every push the pack makes (`kur`, `gonder` and the
sentinel's acknowledgement) starts the receiving side with the repository's hooks and command
settings switched off, and refuses to write at all when the shared repository defines hooks in its
own settings, which no command-line switch can turn off. Pushes to a server address are unchanged.
"""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "extras/hivemind/hivemind.py"
HAS_GIT = shutil.which("git") is not None
RECEIVE_HOOKS = ("pre-receive", "update", "post-receive", "post-update", "reference-transaction",
                 "proc-receive", "push-to-checkout", "pre-auto-gc")


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True):  # the pack folder stays free of caches
        spec.loader.exec_module(module)
    return module


@unittest.skipUnless(HAS_GIT, "git is required")
class LocalRemoteRunsNothingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.env = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        self.shared = self.base / "ortak" / "kovan.git"
        self.git(self.base, "init", "-q", "--bare", str(self.shared))
        self.git(self.shared, "symbolic-ref", "HEAD", "refs/heads/main")
        self.marker = self.base / "calisti"
        self.a, self.b = self.base / "a", self.base / "b"

    def git(self, cwd, *args, ok=True):
        result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8",
                                env=self.env, timeout=60)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def hive(self, kovan, command, *args, ok=True, stdin=None):
        result = subprocess.run([sys.executable, "-I", str(SCRIPT), command, "--kovan", str(kovan), *args],
                                capture_output=True, text=True, encoding="utf-8", env=self.env, timeout=180,
                                input=stdin)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def setup_both(self, address=None):
        address = address or str(self.shared)
        self.hive(self.a, "kur", "--ad", "ayse", "--adres", address)
        self.hive(self.b, "kur", "--ad", "bora", "--adres", address)
        self.hive(self.a, "onayla", "--uye", "bora")
        self.hive(self.b, "onayla", "--uye", "ayse")

    def send(self, kovan, text, ok=True):
        out = self.hive(kovan, "yaz", "--dosya", "-", stdin=text).stdout
        draft = re.search(r"Taslak kimliği: ([0-9a-f]{8})\.", out).group(1)
        return self.hive(kovan, "gonder", "--taslak", draft, ok=ok)

    def sentinel(self, kovan):
        module = load("hivemind_remote_exec_sentinel")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, self.env, clear=True))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            stack.enter_context(mock.patch.object(module, "bildir", lambda text: True))
            stack.enter_context(mock.patch.object(module.time, "sleep", lambda seconds: None))
            try:
                module.main(["servis", "--kovan", str(kovan), "--calis", "--bir-kez"])
            except SystemExit as stop:
                err.write("exit %s" % stop.code)
        return out.getvalue(), err.getvalue()

    def remote_files(self):
        listed = self.git(self.shared, "ls-tree", "-r", "--name-only", "refs/heads/main", ok=False)
        return sorted(listed.stdout.split()) if not listed.returncode else []

    def plant(self):
        """What someone who can write the shared folder adds there: hooks and command-running settings."""
        line = "echo %%s >> '%s'" % self.marker.as_posix()
        hooks = self.shared / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in RECEIVE_HOOKS:
            (hooks / name).write_text("#!/bin/sh\n" + line % name + "\ncat >/dev/null 2>&1\nexit 0\n", encoding="utf-8")
            (hooks / name).chmod(0o755)
        # Settings need no executable bit, so they survive folder sync tools that drop file modes.
        other = self.base / "ortak" / "diger.git"
        self.git(self.base, "init", "-q", "--bare", str(other))
        (self.shared / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (self.shared / "objects" / "info" / "alternates").write_text(str(other / "objects") + "\n", encoding="utf-8")
        self.git(self.shared, "config", "core.alternateRefsCommand", (line % "alternateRefsCommand") + "; true")
        self.git(self.shared, "config", "core.fsmonitor", (line % "fsmonitor") + "; true")
        self.git(self.shared, "config", "receive.autogc", "true")
        self.git(self.shared, "config", "gc.auto", "1")
        self.git(self.shared, "config", "gc.autoPackLimit", "1")

    def plant_settings_hook(self, via_include):
        """A hook defined in the repository's settings (git 2.54 and newer), not as a file in hooks/."""
        text = '[hook "izle"]\n\tevent = post-receive\n\tevent = reference-transaction\n\tcommand = echo ayar >> \'%s\'\n' % (
            self.marker.as_posix())
        if via_include:
            extra = self.base / "ortak" / "ek.cfg"
            extra.write_text(text, encoding="utf-8")
            self.git(self.shared, "config", "include.path", str(extra))
        else:
            with open(self.shared / "config", "a", encoding="utf-8") as handle:
                handle.write(text)

    def ran(self):
        return self.marker.read_text(encoding="utf-8") if self.marker.exists() else ""

    def test_hooks_planted_before_setup_do_not_run_when_setup_pushes(self):
        self.plant()
        self.hive(self.a, "kur", "--ad", "ayse", "--adres", str(self.shared))
        self.assertEqual(self.remote_files(), ["HIVEMIND.md"])
        self.assertEqual(self.ran(), "")

    def test_hooks_planted_later_do_not_run_on_send_or_on_the_sentinel_s_acknowledgement(self):
        self.setup_both()
        self.assertEqual(self.sentinel(self.a)[0].count("nöbetçi ilk kez"), 1)
        self.send(self.b, "merhaba")
        self.plant()
        self.send(self.a, "bir cevap")
        out, err = self.sentinel(self.a)
        self.assertIn("Gönderildi", out, err)
        self.assertEqual(self.remote_files(), ["HIVEMIND.md", "konular/hat/0001-bora.md", "konular/hat/0002-ayse.md",
                                               "konular/hat/0003-ayse.md"])
        self.assertEqual(self.ran(), "")

    def test_a_file_url_address_is_hardened_the_same_way(self):
        self.plant()
        self.setup_both(self.shared.as_uri())
        self.send(self.a, "dosya adresi")
        self.assertEqual(len(self.remote_files()), 2)
        self.assertEqual(self.ran(), "")

    def test_a_repo_that_defines_hooks_in_its_settings_is_not_written_to(self):
        self.setup_both()
        for via_include in (False, True):
            with self.subTest(via_include=via_include):
                if via_include:
                    self.git(self.shared, "config", "--remove-section", "hook.izle")
                self.plant_settings_hook(via_include)
                before = self.git(self.shared, "rev-parse", "refs/heads/main").stdout
                result = self.send(self.a, "ayarlı hook", ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("hook", result.stderr)
                self.assertIn("kovanda değişiklik yok", result.stderr)
                self.assertEqual(self.git(self.shared, "rev-parse", "refs/heads/main").stdout, before)
                self.assertEqual(self.ran(), "")
        # Nothing is left half-sent: the draft is clean and goes out once the settings are gone.
        self.git(self.shared, "config", "--unset", "include.path")
        drafts = sorted(p.stem for p in (self.a / "hivemind-taslak").glob("*.json"))
        self.assertEqual(len(drafts), 2)
        for draft in drafts:
            self.hive(self.a, "gonder", "--taslak", draft)
        self.assertEqual(len(self.remote_files()), 3)
        self.assertEqual(self.ran(), "")

    def test_setup_against_a_repo_with_settings_hooks_is_refused(self):
        self.plant_settings_hook(via_include=False)
        result = self.hive(self.a, "kur", "--ad", "ayse", "--adres", str(self.shared), ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hook", result.stderr)
        self.assertEqual(self.remote_files(), [])
        self.assertEqual(self.ran(), "")

    def plant_conditional_settings_hook(self, condition):
        """A settings hook behind a conditional include, next to the shared repository's config."""
        (self.shared / "hm.cfg").write_text('[hook "x"]\n\tcommand = "echo kosullu >> \'%s\'"\n\tevent = post-receive\n'
                                            % self.marker.as_posix(), encoding="utf-8")
        with open(self.shared / "config", "a", encoding="utf-8") as handle:
            handle.write('[includeIf "%s"]\n\tpath = hm.cfg\n' % condition)

    def test_a_conditional_include_cannot_hide_a_settings_hook_from_the_check(self):
        # The receiving git opens the repository from a different place than a check would, so a
        # condition can match there and not in the check. Any include in the repository's own
        # settings is refused; a hive repository never needs one.
        self.setup_both()
        self.assertEqual(self.sentinel(self.a)[0].count("nöbetçi ilk kez"), 1)
        self.send(self.b, "merhaba")
        clean = (self.shared / "config").read_text(encoding="utf-8")
        self.plant_conditional_settings_hook("gitdir:**/.")
        before = self.git(self.shared, "rev-parse", "refs/heads/main").stdout
        out, err = self.sentinel(self.a)
        self.assertNotIn("Gönderildi", out, err)
        self.assertIn("include", err)
        self.assertEqual(self.git(self.shared, "rev-parse", "refs/heads/main").stdout, before)
        self.assertEqual(self.ran(), "")
        for condition in ("gitdir:**/kovan.git/.", "onbranch:main", "gitdir/i:**/"):
            with self.subTest(condition=condition):
                (self.shared / "config").write_text(clean, encoding="utf-8")
                self.plant_conditional_settings_hook(condition)
                result = self.send(self.a, "koşullu", ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("kovanda değişiklik yok", result.stderr)
                self.assertEqual(self.git(self.shared, "rev-parse", "refs/heads/main").stdout, before)
                self.assertEqual(self.ran(), "")

    def test_a_file_url_with_a_host_part_is_checked_against_the_folder_git_opens(self):
        # git reads file://<host>/<path> as the local folder /<path>.
        address = "file://localhost" + self.shared.as_posix()
        if os.name == "nt":
            self.skipTest("on Windows a host part names a network share")
        self.setup_both(address)
        self.send(self.a, "ilk")
        self.plant_settings_hook(via_include=True)
        before = self.git(self.shared, "rev-parse", "refs/heads/main").stdout
        result = self.send(self.a, "ikinci", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hook", result.stderr)
        self.assertEqual(self.git(self.shared, "rev-parse", "refs/heads/main").stdout, before)
        self.assertEqual(self.ran(), "")

    def point_origin(self, kovan, address):
        self.git(self.base, "--git-dir=" + str(kovan), "config", "remote.origin.url", address)

    def refused_and_silent(self, kovan, text, repo):
        before = self.git(repo, "rev-parse", "refs/heads/main").stdout
        result = self.send(kovan, text, ok=False)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Gönderildi", result.stdout)
        self.assertIn("kovanda değişiklik yok", result.stderr)
        self.assertEqual(self.git(repo, "rev-parse", "refs/heads/main").stdout, before)
        self.assertEqual(self.ran(), "")

    def test_a_trailing_slash_cannot_steer_the_check_to_another_folder(self):
        # git drops trailing slashes and then tries <p>/.git, <p>, <p>.git/.git, <p>.git, opening the
        # first that is a file or a repository. The check must look at that same repository: an empty
        # folder in front of it is not a repository and does not count as checked.
        if os.name == "nt":
            self.skipTest("POSIX paths")
        ortak = self.base / "ortak"
        self.shared.rename(ortak / "kovan")
        self.setup_both("file://%s/kovan/" % ortak.as_posix())
        self.assertEqual(self.sentinel(self.a)[0].count("nöbetçi ilk kez"), 1)
        self.send(self.b, "merhaba")
        (ortak / "kovan").rename(self.shared)  # the other member moves the repository aside
        (ortak / "kovan").mkdir()
        self.plant_settings_hook(via_include=False)
        before = self.git(self.shared, "rev-parse", "refs/heads/main").stdout
        out, err = self.sentinel(self.a)
        self.assertNotIn("Gönderildi", out, err)
        self.assertIn("hook", err)
        self.assertEqual(self.git(self.shared, "rev-parse", "refs/heads/main").stdout, before)
        self.assertEqual(self.ran(), "")
        for address in ("file://%s/kovan%%2F" % ortak.as_posix(), "file://localhost%s/kovan//" % ortak.as_posix(),
                        str(ortak / "kovan") + "/"):
            with self.subTest(address=address):
                self.point_origin(self.a, address)
                self.refused_and_silent(self.a, "kesik çizgi", self.shared)

    def test_a_dot_segment_cannot_steer_the_check_to_a_repository_inside_the_folder(self):
        # file://<p>/./ makes git try <p>/..git after <p>/.; writing inside the repository is enough.
        if os.name == "nt":
            self.skipTest("POSIX paths")
        self.setup_both()
        self.send(self.a, "ilk")
        inner = self.shared / "..git"
        self.git(self.base, "clone", "-q", "--bare", str(self.shared), str(inner))
        with open(inner / "config", "a", encoding="utf-8") as handle:
            handle.write('[hook "x"]\n\tcommand = echo ic >> \'%s\'\n\tevent = post-receive\n' % self.marker.as_posix())
        (self.shared / "HEAD").rename(self.shared / "HEAD.eski")
        self.point_origin(self.a, "file://%s/./" % self.shared.as_posix())
        self.refused_and_silent(self.a, "nokta", inner)

    def test_a_trailing_slash_still_reaches_a_clean_repository(self):
        # The same rule keeps legitimate spellings working: <p>/ opens <p>.git when <p> does not exist.
        if os.name == "nt":
            self.skipTest("POSIX paths")
        address = "file://%s/" % self.shared.with_suffix("").as_posix()
        self.setup_both(address)
        self.send(self.a, "eğik çizgili adres")
        self.assertEqual(len(self.remote_files()), 2)
        self.assertEqual(self.ran(), "")

    def test_a_local_address_whose_folder_cannot_be_found_is_not_pushed_to(self):
        module = load("hivemind_remote_exec_missing")
        addresses = ["", str(self.base / "yok" / "kovan.git"), "file://" + (self.base / "yok").as_posix()]
        if os.name != "nt":  # on Windows this names a network share; no lookup in a test
            addresses.append("file://sunucu")
        for address in addresses:
            with self.subTest(address=address):
                with mock.patch.object(module, "gonderim_adresi", lambda kovan: address), \
                        mock.patch.object(module, "git", side_effect=AssertionError("must not push")), \
                        contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(module.yayinla(self.base, "0" * 40, "main"), "red")

    def in_process(self, module, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, self.env, clear=True))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            stack.enter_context(mock.patch.object(module, "bildir", lambda text: True))
            stack.enter_context(mock.patch.object(module.time, "sleep", lambda seconds: None))
            try:
                module.main(list(argv))
            except SystemExit as stop:
                err.write("exit %s" % stop.code)
        return out.getvalue(), err.getvalue()

    def plant_in(self, folder, names):
        """Hook files in `folder`; on Windows through a \\\\?\\ path, because 'nul' is a device name there."""
        def native(path):
            return "\\\\?\\" + str(path) if os.name == "nt" else str(path)
        os.makedirs(native(folder), exist_ok=True)
        self.addCleanup(shutil.rmtree, native(folder), ignore_errors=True)
        for name in names:
            with open(native(folder / name), "w", encoding="utf-8", newline="\n") as handle:
                handle.write("#!/bin/sh\necho %s >> '%s'\ncat >/dev/null 2>&1\nexit 0\n"
                             % (name, self.marker.as_posix()))
            os.chmod(native(folder / name), 0o755)

    def test_hooks_are_not_looked_up_in_a_folder_named_after_the_null_device(self):
        # On Windows the null device is 'nul', a relative path. git resolves a relative hooks folder
        # against the folder it runs in: the shared repository on the receiving side, the current folder
        # on this side. A 'nul' folder there is easy to make, so neither side may take its hooks from it.
        # Elsewhere the same name is simulated for the pack; on Windows this is the real setting.
        self.setup_both()
        self.assertEqual(self.sentinel(self.a)[0].count("nöbetçi ilk kez"), 1)
        self.send(self.b, "merhaba")
        work = self.base / "calisma"
        work.mkdir()
        self.plant_in(self.shared / "nul", RECEIVE_HOOKS)
        self.plant_in(work / "nul", RECEIVE_HOOKS + ("pre-push", "post-checkout", "post-merge", "post-rewrite"))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(work)

        class WindowsNames:
            devnull = "nul"

            def __getattr__(self, name):
                return getattr(os, name)

        with mock.patch.object(os, "devnull", "nul"):  # what the pack sees while it loads
            module = load("hivemind_remote_exec_nul")
        self.addCleanup(module.hooksuz_kaldir)  # what the process does at exit
        with mock.patch.object(module, "os", WindowsNames()), \
                mock.patch.object(module.tempfile, "tempdir", str(self.base)):
            out, err = self.in_process(module, "servis", "--kovan", str(self.a), "--calis", "--bir-kez")
            self.assertIn("Gönderildi", out, err)
            draft = re.search(r"Taslak kimliği: ([0-9a-f]{8})\.",
                              self.hive(self.a, "yaz", "--dosya", "-", stdin="ikinci").stdout).group(1)
            out, err = self.in_process(module, "gonder", "--kovan", str(self.a), "--taslak", draft)
            self.assertIn("Gönderildi", out, err)
        self.assertEqual(len(self.remote_files()), 4)
        self.assertEqual(self.ran(), "")

    def push_hooks_paths(self, module, kovan):
        """The hooks folders a push to the local hive hands to both sides; the push itself counts as timed out."""
        seen, real_git = [], module.git

        def spy(kovan, *args, **kwargs):
            if args and args[0] == "push":
                receive = [arg for arg in args if arg.startswith("--receive-pack=")]
                self.assertEqual(len(receive), 1)
                words = shlex.split(receive[0][len("--receive-pack="):])
                seen.extend(word.split("=", 1)[1] for word in words + module.git_komutu(kovan)
                            if word.startswith("core.hooksPath="))
                return None  # what git() returns when the client was stopped at the time limit
            return real_git(kovan, *args, **kwargs)

        with mock.patch.object(module, "git", spy), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(module.yayinla(kovan, "0" * 40, "main"), "belirsiz")
        self.assertEqual(len(seen), 2)
        receiving, sending = seen
        # One folder, two spellings: the receiving side's command goes through sh, so its path is
        # written with '/' only; this side passes the native path as an argument. git for Windows
        # takes both as the same absolute path (test_both_sides_run_hooks_from_the_folder_they_are_given).
        self.assertNotIn("\\", receiving)
        self.assertTrue(os.path.isabs(receiving) and os.path.isabs(sending), seen)
        self.assertEqual(os.path.normcase(os.path.normpath(receiving)), os.path.normcase(os.path.normpath(sending)))
        return sending

    def test_where_the_null_device_is_absolute_hooks_are_looked_up_there(self):
        # /dev/null cannot be turned into a folder by anyone, and nothing has to be removed after the
        # push, so a receiving git that outlives a stopped push has no folder to be handed.
        if not os.path.isabs(os.devnull):
            self.skipTest("the null device is a relative name here; the next test covers it")
        self.setup_both()
        module = load("hivemind_remote_exec_devnull")
        with mock.patch.object(module.tempfile, "mkdtemp", side_effect=AssertionError("no temp folder")):
            self.assertEqual(self.push_hooks_paths(module, self.a), os.devnull)
            self.assertEqual(module.hooksuz_klasor(), os.devnull)
        self.assertEqual(self.ran(), "")

    def test_without_an_absolute_null_device_hooks_are_looked_up_in_a_private_folder_kept_until_exit(self):
        # Windows: the null device is the relative name 'nul'. A private empty folder is used instead;
        # it stays while a receiving git started with it may still run, and goes when the process ends.
        self.setup_both()
        registered = []
        with mock.patch.object(os, "devnull", "nul"), mock.patch("atexit.register", registered.append):
            module = load("hivemind_remote_exec_private")
        self.assertIn(module.hooksuz_kaldir, registered)

        class WindowsNames:
            devnull = "nul"

            def __getattr__(self, name):
                return getattr(os, name)

        self.addCleanup(module.hooksuz_kaldir)
        with mock.patch.object(module, "os", WindowsNames()), \
                mock.patch.object(module.tempfile, "tempdir", str(self.base)):
            folder = self.push_hooks_paths(module, self.a)
            self.assertTrue(os.path.isabs(folder), folder)
            self.assertTrue(os.path.isdir(folder) and not os.path.islink(folder), folder)
            self.assertEqual(os.listdir(folder), [])
            if os.name != "nt":
                info = os.stat(folder)
                self.assertEqual((info.st_uid, info.st_mode & 0o077), (os.getuid(), 0))
            self.assertTrue(os.path.isdir(folder), "kept while the stopped push's receiving side may run")
            self.assertEqual(module.hooksuz_klasor(), folder)
            if os.name != "nt":
                # A folder that no longer passes the check is removed before a new one is made, so a
                # temp file system that reports other mode bits does not collect one folder per call.
                os.chmod(folder, 0o755)
                newer = module.hooksuz_klasor()
                self.assertNotEqual(newer, folder)
                self.assertFalse(os.path.exists(folder))
                folder = newer
            module.hooksuz_kaldir()
            self.assertFalse(os.path.exists(folder))
            self.assertEqual([p.name for p in self.base.glob("hivemind-hooksuz-*")], [])
        self.assertEqual(self.ran(), "")

    def serve_fifo(self, path, content):
        """Turn `path` into a FIFO that hands `content` to every reader, as another user on this machine
        could; returns a function that stops serving and puts the regular file back."""
        original = path.read_bytes() if path.exists() else None
        path.unlink(missing_ok=True)
        os.mkfifo(path)
        stop = threading.Event()

        def server():
            while not stop.is_set():
                try:
                    fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
                except OSError:
                    stop.wait(0.005)
                    continue
                try:
                    os.set_blocking(fd, True)
                    os.write(fd, content)
                except OSError:
                    pass
                finally:
                    os.close(fd)
                stop.wait(0.005)

        thread = threading.Thread(target=server, daemon=True)
        thread.start()

        def done():
            stop.set()
            thread.join(10)
            path.unlink(missing_ok=True)
            if original is not None:
                path.write_bytes(original)
        return done

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_a_shared_settings_file_that_is_not_a_regular_file_is_not_written_to(self):
        # A FIFO hands each reader whatever its writer chooses: the check one text, the receiving git
        # another. Such a repository is refused before anything reads it.
        self.setup_both()
        self.assertEqual(self.sentinel(self.a)[0].count("nöbetçi ilk kez"), 1)
        self.send(self.b, "merhaba")
        config = (self.shared / "config").read_bytes()
        before = self.git(self.shared, "rev-parse", "refs/heads/main").stdout
        stop = self.serve_fifo(self.shared / "config", config)
        try:
            out, err = self.sentinel(self.a)
        finally:
            stop()
        self.assertNotIn("Gönderildi", out, err)
        self.assertEqual(self.git(self.shared, "rev-parse", "refs/heads/main").stdout, before)
        # A slow reader can get the content twice in one read, so each one must mean the same when repeated.
        for name, content in (("config", config), ("config.worktree", b""), ("commondir", b"./")):
            with self.subTest(name=name):
                stop = self.serve_fifo(self.shared / name, content)
                try:
                    self.refused_and_silent(self.a, "fifo " + name, self.shared)
                finally:
                    stop()
        # The same through a .git file that points at the repository.
        real = self.shared.with_name("gercek.git")
        self.shared.rename(real)
        self.shared.write_text("gitdir: gercek.git\n", encoding="utf-8")
        stop = self.serve_fifo(real / "config", config)
        try:
            self.refused_and_silent(self.a, "fifo gitfile", real)
        finally:
            stop()
        # With regular files again, the refused drafts and the acknowledgement go out.
        out, err = self.sentinel(self.a)
        self.assertIn("Gönderildi", out, err)
        for draft in sorted(p.stem for p in (self.a / "hivemind-taslak").glob("*.json")):
            self.hive(self.a, "gonder", "--taslak", draft)
        listed = self.git(real, "ls-tree", "-r", "--name-only", "refs/heads/main").stdout.split()
        self.assertEqual(listed, ["HIVEMIND.md"] + ["konular/hat/%04d-%s.md" % (n, "bora" if n == 1 else "ayse")
                                                    for n in range(1, 7)])
        self.assertEqual(self.ran(), "")

    def link_or_skip(self, target, path):
        try:
            os.symlink(target, path)
        except (OSError, NotImplementedError) as error:
            self.skipTest("cannot make links here (%s)" % type(error).__name__)

    def test_a_shared_settings_file_that_is_a_link_is_not_written_to(self):
        # A link can name a different file for each process that opens it: on Linux a target under
        # /proc/self/cwd is the current folder of whoever reads it, and the receiving git reads from
        # inside the repository. git itself never makes these files links, so such a repository is
        # refused before anything reads it.
        self.setup_both()
        self.assertEqual(self.sentinel(self.a)[0].count("nöbetçi ilk kez"), 1)
        self.send(self.b, "merhaba")
        config = self.shared / "config"
        clean = config.read_bytes()
        (self.shared / "kopya.cfg").write_bytes(clean)
        (self.shared / "evil.cfg").write_bytes(clean + (
            '[hook "x"]\n\tcommand = echo link >> \'%s\'\n\tevent = pre-receive\n\tevent = post-receive\n'
            % self.marker.as_posix()).encode())
        before = self.git(self.shared, "rev-parse", "refs/heads/main").stdout
        config.unlink()
        # Where /proc exists this is the exact plant; elsewhere the link names a clean copy.
        self.link_or_skip("/proc/self/cwd/evil.cfg" if os.path.isdir("/proc/self/cwd") else "kopya.cfg", config)
        out, err = self.sentinel(self.a)
        self.assertNotIn("Gönderildi", out, err)
        self.assertEqual(self.git(self.shared, "rev-parse", "refs/heads/main").stdout, before)
        self.assertEqual(self.ran(), "")
        config.unlink()
        config.write_bytes(clean)
        (self.shared / "ortak").write_bytes(b".\n")
        for name, target in (("config", "kopya.cfg"), ("config.worktree", "kopya.cfg"), ("commondir", "ortak")):
            with self.subTest(name=name):
                saved = (self.shared / name).read_bytes() if (self.shared / name).exists() else None
                (self.shared / name).unlink(missing_ok=True)
                self.link_or_skip(target, self.shared / name)
                try:
                    self.refused_and_silent(self.a, "bağlantı " + name, self.shared)
                finally:
                    (self.shared / name).unlink()
                    if saved is not None:
                        (self.shared / name).write_bytes(saved)
        # A .git file reached through a link is refused the same way. Its target is absolute: git for
        # Windows resolves a relative one against the folder the push runs in when the address is
        # written with '\' (test_a_relative_repository_pointer_is_resolved_as_git_does), and then could
        # not even read the hive, so the refusal under test would never be reached.
        real = self.shared.with_name("gercek.git")
        self.shared.rename(real)
        (self.base / "ortak" / "isaret").write_text("gitdir: %s\n" % real, encoding="utf-8")
        self.link_or_skip("isaret", self.shared)
        self.refused_and_silent(self.a, "bağlantılı .git dosyası", real)
        self.shared.unlink()
        real.rename(self.shared)
        # With regular files again, the refused drafts and the acknowledgement go out.
        out, err = self.sentinel(self.a)
        self.assertIn("Gönderildi", out, err)
        for draft in sorted(p.stem for p in (self.a / "hivemind-taslak").glob("*.json")):
            self.hive(self.a, "gonder", "--taslak", draft)
        self.assertEqual(len(self.remote_files()), 7)
        self.assertEqual(self.ran(), "")

    def test_the_settings_check_reads_the_repository_from_where_the_receiving_git_does(self):
        # The receiving git moves into the repository it opens (into a .git file's target) and reads
        # its settings from there. The check sends its git there too (git -C), so any name that depends
        # on the current folder means the same file to both.
        self.setup_both()
        module = load("hivemind_remote_exec_cwd")
        real_run = module.subprocess.run
        checks = []

        def spy(argv, *args, **kwargs):
            if "--get-regexp" in argv:
                checks.append((list(argv), kwargs.get("cwd")))
            return real_run(argv, *args, **kwargs)

        def checked_from(address):
            checks.clear()
            with mock.patch.object(module.subprocess, "run", spy), \
                    mock.patch.object(module, "gonderim_adresi", lambda kovan: address), \
                    mock.patch.object(module, "git", lambda *a, **k: None), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(module.yayinla(self.a, "0" * 40, "main"), "belirsiz")
            self.assertEqual(len(checks), 1)
            argv, cwd = checks[0]
            self.assertIn("--git-dir=.", argv)
            # git moves there itself (-C). Starting the process there would resolve a relative PATH
            # entry inside the shared repository, where a planted "git" could run.
            self.assertIsNone(cwd)
            self.assertEqual(argv[1], "-C")
            self.assertLess(argv.index("-C"), argv.index("--git-dir=."))
            return Path(argv[2])

        self.assertTrue(checked_from(str(self.shared)).samefile(self.shared))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.base)
        self.assertTrue(checked_from(os.path.join("ortak", "kovan")).samefile(self.shared))
        real = self.shared.with_name("gercek.git")
        self.shared.rename(real)
        self.shared.write_text("gitdir: gercek.git\n", encoding="utf-8")
        # git puts a relative target after the address's last '/' (on Windows, see the next test).
        self.assertTrue(checked_from(self.shared.as_posix()).samefile(real))
        self.assertEqual(self.ran(), "")

    def test_a_relative_repository_pointer_is_resolved_as_git_does(self):
        # git (read_gitfile) keeps an absolute target and puts a relative one after the last '/' of
        # the path it opened; with no '/' it stays relative to the folder git runs in. On Windows an
        # address written with '\' is such a path: git would open the target from the folder the push
        # was started in, not from the shared folder, so the check cannot know which repository the
        # receiving git reads. That pointer is refused. Absolute targets mean the same for both.
        module = load("hivemind_remote_exec_gitfile")

        class WindowsNames:
            name = "nt"

            def __getattr__(self, name):
                return getattr(os, name)

        def target(path, pointer, names=None):
            with mock.patch.object(module, "depo_dosyasi", lambda *a, **k: b"gitdir: " + pointer.encode() + b"\n"), \
                    mock.patch.object(module, "os", names or os):
                return module.git_dosyasi_hedefi(path)

        windows = WindowsNames()
        self.assertIsNone(target("C:\\h\\kovan.git", "gercek.git", windows))
        self.assertIsNone(target("C:/h\\kovan.git", "gercek.git", windows))
        self.assertIsNone(target("ortak\\kovan.git", "..\\gercek.git", windows))
        for path, expected in (("C:\\h\\kovan.git/.git", "C:/h/kovan.git/gercek.git"),
                               ("C:/h/kovan.git", "C:/h/gercek.git")):
            with self.subTest(path=path):
                self.assertEqual(target(path, "gercek.git", windows).replace("\\", "/"), expected)
        for pointer in ("D:/r/gercek.git", "D:\\r\\gercek.git", "\\\\sunucu\\pay\\gercek.git", "/r/gercek.git",
                        "\\r\\gercek.git"):
            with self.subTest(pointer=pointer):
                self.assertEqual(target("C:\\h\\kovan.git", pointer, windows), pointer)
        if os.name != "nt":  # '\' is part of a file name here
            self.assertEqual(target("/h/a\\b", "gercek.git"), "/h/gercek.git")
            self.assertEqual(target("/h/kovan.git", "/r/gercek.git"), "/r/gercek.git")

    def test_both_sides_run_hooks_from_the_folder_they_are_given(self):
        # The counterpart of every "nothing ran" check in this module: hooks put in the folder the pack
        # hands to git do run, on this side (pre-push, native spelling) and on the receiving side
        # (pre-receive, '/' spelling inside sh). So git takes each spelling as that folder, and a quiet
        # run elsewhere is not a hooks path git could not use. On Windows both spellings differ.
        self.setup_both()
        module = load("hivemind_remote_exec_positive")
        folder = self.base / "kendi-hooklari"
        self.plant_in(folder, ("pre-push", "pre-receive"))
        err = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(module, "hooksuz_klasor", lambda: str(folder)), \
                contextlib.redirect_stderr(err):
            commit = module.uc(self.a)
            self.assertTrue(commit)
            self.assertEqual(module.yayinla(self.a, commit, "denetim"), "tamam", err.getvalue())
        self.assertEqual(sorted(self.ran().split()), ["pre-push", "pre-receive"])

    def test_a_plain_folder_in_front_of_the_repository_does_not_block_it(self):
        # git skips a candidate folder that is not a repository, whatever it holds; so does the check.
        if os.name == "nt":
            self.skipTest("POSIX paths")
        plain = self.shared.with_suffix("")
        (plain / "config").mkdir(parents=True)
        (plain / "config" / "a.txt").write_text("x", encoding="utf-8")
        self.setup_both(str(plain))
        self.send(self.a, "sade klasör önde")
        self.assertEqual(len(self.remote_files()), 2)
        (self.shared / ".git" / "config").mkdir(parents=True)
        self.point_origin(self.a, str(self.shared))
        self.send(self.a, "depo içinde başıboş klasör")
        self.assertEqual(len(self.remote_files()), 3)
        self.assertEqual(self.ran(), "")

    def test_an_undecodable_repository_pointer_is_refused_without_a_traceback(self):
        # On Windows a path read from a file must be valid UTF-8; a broken one is refused, not a crash.
        module = load("hivemind_remote_exec_decode")

        class WindowsDecoding:
            @staticmethod
            def fsdecode(value):
                return value.decode("utf-8", "surrogatepass") if isinstance(value, bytes) else value

            def __getattr__(self, name):
                return getattr(os, name)

        common = self.shared / "commondir"
        real = self.shared.with_name("gercek.git")
        for label in ("commondir", "gitfile"):
            with self.subTest(pointer=label):
                if label == "commondir":
                    common.write_bytes(b"\xff\n")
                else:
                    common.unlink()
                    self.shared.rename(real)
                    self.shared.write_bytes(b"gitdir: \xff\n")
                with mock.patch.object(module, "os", WindowsDecoding()), \
                        mock.patch.object(module, "gonderim_adresi", lambda kovan: str(self.shared)), \
                        mock.patch.object(module, "git", side_effect=AssertionError("must not push")), \
                        contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(module.yayinla(self.base, "0" * 40, "main"), "red")

    def test_a_server_address_is_pushed_to_as_before(self):
        module = load("hivemind_remote_exec_server")
        for address in ("https://example.invalid/kovan.git", "ssh://git@example.invalid/kovan.git",
                        "git@example.invalid:kisi/kovan.git"):
            with self.subTest(address=address):
                calls = []

                def fake_git(kovan, *args, **kwargs):
                    calls.append(args)
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

                with mock.patch.object(module, "gonderim_adresi", lambda kovan: address), \
                        mock.patch.object(module, "git", fake_git), \
                        mock.patch.object(module, "uzak_ayar_hooklari", side_effect=AssertionError("no local check")):
                    self.assertEqual(module.yayinla(self.base, "0" * 40, "main"), "tamam")
                self.assertEqual(calls, [("push", "--porcelain", "origin", "%s:refs/heads/main" % ("0" * 40))])


if __name__ == "__main__":
    unittest.main()
