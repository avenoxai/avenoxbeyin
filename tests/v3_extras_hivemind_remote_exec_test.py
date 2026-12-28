"""extras/hivemind: a hive whose remote is a folder on this machine (a path or file://) is a documented setup."""
import contextlib, io, os
import re, shutil, subprocess, threading, unittest
from unittest import mock
from tests.v3_extras_hivemind_test import HAS_GIT, SCRIPT, Hives, load
from tests.v3_package_helpers import inherited_env

class WindowsNames:
    devnull = "nul"

    def __getattr__(self, name):
        return getattr(os, name)
RECEIVE_HOOKS = ("pre-receive", "update", "post-receive", "post-update", "reference-transaction",
                 "proc-receive", "push-to-checkout", "pre-auto-gc")

@unittest.skipUnless(HAS_GIT, "git is required")
class LocalRemoteRunsNothingTest(Hives, unittest.TestCase):
    def setUp(self):
        self.env = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        self.use(self.folder(self.addCleanup))
        self.marker = self.base / "calisti"

        def build():
            self.git(self.base, "init", "-q", "--bare", str(self.shared))
            self.git(self.shared, "symbolic-ref", "HEAD", "refs/heads/main")
        self.once("an empty shared repository", build)
    expected_hooks = []

    def tearDown(self):
        self.assertEqual(sorted(self.ran().split()), self.expected_hooks)
    def use(self, base):
        super().use(base)
        self.remote = self.shared = base / "ortak" / "kovan.git"
    def setup_both(self, address=None):
        if address is None:
            return self.once("both set up", lambda: self.setup_both(str(self.shared)))
        self.hive(self.a, "kur", "--ad", "ayse", "--adres", address)
        self.hive(self.b, "kur", "--ad", "bora", "--adres", address)
        self.hive(self.a, "onayla", "--uye", "bora")
        self.hive(self.b, "onayla", "--uye", "ayse")
    def answer_due(self):
        def build():
            self.setup_both()
            type(self).started = self.sentinel(self.a)[0]
            self.send(self.b, "merhaba")
        self.once("an answer is due", build)
        return self.started
    def tip(self, repo):
        loose = repo / "refs/heads/main"
        return loose.read_text(encoding="ascii") if loose.is_file() else self.git(repo, "rev-parse", "refs/heads/main").stdout
    def send(self, kovan, text, ok=True):
        out = self.hive(kovan, "yaz", "--dosya", "-", stdin=text).stdout
        return self.hive(kovan, "gonder", "--taslak", re.search(r"Taslak kimliği: ([0-9a-f]{8})\.", out).group(1), ok=ok)
    def sentinel(self, kovan):
        return super().sentinel(kovan)[1:]
    def remote_files(self):
        listed = self.git(self.shared, "ls-tree", "-r", "--name-only", "refs/heads/main", ok=False)
        return sorted(listed.stdout.split()) if not listed.returncode else []
    def plant(self):
        line, hooks = "echo %%s >> '%s'" % self.marker.as_posix(), self.shared / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in RECEIVE_HOOKS:
            (hooks / name).write_text("#!/bin/sh\n" + line % name + "\ncat >/dev/null 2>&1\nexit 0\n", encoding="utf-8")
            (hooks / name).chmod(0o755)
        other = self.base / "ortak" / "diger.git"
        self.git(self.base, "init", "-q", "--bare", str(other))
        (self.shared / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (self.shared / "objects" / "info" / "alternates").write_text(str(other / "objects") + "\n", encoding="utf-8")
        with open(self.shared / "config", "a", encoding="utf-8") as handle:
            handle.write('[core]\n\talternateRefsCommand = "%s; true"\n\tfsmonitor = "%s; true"\n[receive]\n\tautogc = true\n'
                         '[gc]\n\tauto = 1\n\tautoPackLimit = 1\n' % (line % "alternateRefsCommand", line % "fsmonitor"))
    def plant_settings_hook(self, via_include):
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
        self.real = True  # setup as the owner runs it, in a process of its own
        self.plant()
        self.hive(self.a, "kur", "--ad", "ayse", "--adres", str(self.shared))
        self.assertEqual(self.remote_files(), ["HIVEMIND.md"])
    def test_hooks_planted_later_do_not_run_on_send_or_on_the_sentinel_s_acknowledgement(self):
        self.assertEqual(self.answer_due().count("nöbetçi ilk kez"), 1)
        self.plant()
        self.send(self.a, "bir cevap")
        out, err = self.sentinel(self.a)
        self.assertIn("Gönderildi", out, err)
        self.assertEqual(self.remote_files(), ["HIVEMIND.md", "konular/hat/0001-bora.md", "konular/hat/0002-ayse.md",
                                               "konular/hat/0003-ayse.md"])
    def test_a_file_url_address_is_hardened_the_same_way(self):
        self.real = True  # setup and sending as the owner runs them
        self.plant()
        self.setup_both(self.shared.as_uri())
        self.send(self.a, "dosya adresi")
        self.assertEqual(len(self.remote_files()), 2)
    def test_a_repo_that_defines_hooks_in_its_settings_is_not_written_to(self):
        self.setup_both()
        for via_include in (False, True):
            with self.subTest(via_include=via_include):
                if via_include:
                    self.git(self.shared, "config", "--remove-section", "hook.izle")
                self.plant_settings_hook(via_include)
                before, result = self.tip(self.shared), self.send(self.a, "ayarlı hook", ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.includes(result.stderr, 'hook', 'kovanda değişiklik yok')
                self.assertEqual(self.tip(self.shared), before)
        self.git(self.shared, "config", "--unset", "include.path")
        drafts = sorted(p.stem for p in (self.a / "hivemind-taslak").glob("*.json"))
        self.assertEqual(len(drafts), 2)
        for draft in drafts:
            self.hive(self.a, "gonder", "--taslak", draft)
        self.assertEqual(len(self.remote_files()), 3)
    def test_setup_against_a_repo_with_settings_hooks_is_refused(self):
        self.plant_settings_hook(via_include=False)
        result = self.hive(self.a, "kur", "--ad", "ayse", "--adres", str(self.shared), ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hook", result.stderr)
        self.assertEqual(self.remote_files(), [])

    def plant_conditional_settings_hook(self, condition):
        (self.shared / "hm.cfg").write_text('[hook "x"]\n\tcommand = "echo kosullu >> \'%s\'"\n\tevent = post-receive\n'
                                            % self.marker.as_posix(), encoding="utf-8")
        with open(self.shared / "config", "a", encoding="utf-8") as handle:
            handle.write('[includeIf "%s"]\n\tpath = hm.cfg\n' % condition)

    def test_a_conditional_include_cannot_hide_a_settings_hook_from_the_check(self):
        self.assertEqual(self.answer_due().count("nöbetçi ilk kez"), 1)
        clean = (self.shared / "config").read_text(encoding="utf-8")
        self.plant_conditional_settings_hook("gitdir:**/.")
        before = self.tip(self.shared)
        out, err = self.sentinel(self.a)
        self.assertNotIn("Gönderildi", out, err)
        self.assertIn("include", err)
        self.assertEqual(self.tip(self.shared), before)
        for condition in ("gitdir:**/kovan.git/.", "onbranch:main", "gitdir/i:**/"):
            with self.subTest(condition=condition):
                (self.shared / "config").write_text(clean, encoding="utf-8")
                self.plant_conditional_settings_hook(condition)
                result = self.send(self.a, "koşullu", ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("kovanda değişiklik yok", result.stderr)
                self.assertEqual(self.tip(self.shared), before)
    def test_a_file_url_with_a_host_part_is_checked_against_the_folder_git_opens(self):
        address = "file://localhost" + self.shared.as_posix()
        if os.name == "nt":
            self.skipTest("on Windows a host part names a network share")
        self.setup_both(address)
        self.send(self.a, "ilk")
        self.plant_settings_hook(via_include=True)
        before, result = self.tip(self.shared), self.send(self.a, "ikinci", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hook", result.stderr)
        self.assertEqual(self.tip(self.shared), before)

    def point_origin(self, kovan, address):
        self.git(self.base, "--git-dir=" + str(kovan), "config", "remote.origin.url", address)
    def refused_and_silent(self, kovan, text, repo):
        before, result = self.tip(repo), self.send(kovan, text, ok=False)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Gönderildi", result.stdout)
        self.assertIn("kovanda değişiklik yok", result.stderr)
        self.assertEqual(self.tip(repo), before)

    def test_a_trailing_slash_cannot_steer_the_check_to_another_folder(self):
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
        before = self.tip(self.shared)
        out, err = self.sentinel(self.a)
        self.assertNotIn("Gönderildi", out, err)
        self.assertIn("hook", err)
        self.assertEqual(self.tip(self.shared), before)
        for address in ("file://%s/kovan%%2F" % ortak.as_posix(), "file://localhost%s/kovan//" % ortak.as_posix(),
                        str(ortak / "kovan") + "/"):
            with self.subTest(address=address):
                self.point_origin(self.a, address)
                self.refused_and_silent(self.a, "kesik çizgi", self.shared)
    def test_a_dot_segment_cannot_steer_the_check_to_a_repository_inside_the_folder(self):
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
        if os.name == "nt":
            self.skipTest("POSIX paths")
        address = "file://%s/" % self.shared.with_suffix("").as_posix()
        self.setup_both(address)
        self.send(self.a, "eğik çizgili adres")
        self.assertEqual(len(self.remote_files()), 2)
    def test_a_local_address_whose_folder_cannot_be_found_is_not_pushed_to(self):
        module = load("hivemind_remote_exec_missing", SCRIPT)
        addresses = ["", str(self.base / "yok" / "kovan.git"), "file://" + (self.base / "yok").as_posix()]
        if os.name != "nt":  # on Windows this names a network share; no lookup in a test
            addresses.append("file://sunucu")
        for address in addresses:
            with self.subTest(address=address):
                with mock.patch.object(module, "gonderim_adresi", lambda kovan: address), \
                        mock.patch.object(module, "git", side_effect=AssertionError("must not push")), \
                        contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(module.yayinla(self.base, "0" * 40, "main"), "red")

    def plant_in(self, folder, names):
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
        self.assertEqual(self.answer_due().count("nöbetçi ilk kez"), 1)
        work = self.base / "calisma"
        work.mkdir()
        self.plant_in(self.shared / "nul", RECEIVE_HOOKS)
        self.plant_in(work / "nul", RECEIVE_HOOKS + ("pre-push", "post-checkout", "post-merge", "post-rewrite"))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(work)
        with mock.patch.object(os, "devnull", "nul"):  # what the pack sees while it loads
            module = load("hivemind_remote_exec_nul", SCRIPT)
        self.addCleanup(module.hooksuz_kaldir)  # what the process does at exit
        with mock.patch.object(module, "os", WindowsNames()), \
                mock.patch.object(module.tempfile, "tempdir", str(self.base)):
            module.bildir = lambda text: True
            _, out, err = self.invoke(module, self.a, "servis", "--calis", "--bir-kez")
            self.assertIn("Gönderildi", out, err)
            draft = re.search(r"Taslak kimliği: ([0-9a-f]{8})\.",
                              self.hive(self.a, "yaz", "--dosya", "-", stdin="ikinci").stdout).group(1)
            _, out, err = self.invoke(module, self.a, "gonder", "--taslak", draft)
            self.assertIn("Gönderildi", out, err)
        self.assertEqual(len(self.remote_files()), 4)

    def test_private_hook_directory_survives_until_exit(self):
        registered = []
        with mock.patch.object(os, "devnull", "nul"), mock.patch("atexit.register", registered.append):
            module = load("hivemind_remote_exec_private", SCRIPT)
        self.assertIn(module.hooksuz_kaldir, registered)
        self.addCleanup(module.hooksuz_kaldir)
        with mock.patch.object(module, "os", WindowsNames()), \
                mock.patch.object(module.tempfile, "tempdir", str(self.base)):
            folder = module.hooksuz_klasor()
            self.assertTrue(os.path.isabs(folder), folder)
            self.assertTrue(os.path.isdir(folder) and not os.path.islink(folder), folder)
            self.assertEqual(os.listdir(folder), [])
            if os.name != "nt":
                info = os.stat(folder)
                self.assertEqual((info.st_uid, info.st_mode & 0o077), (os.getuid(), 0))
            self.assertEqual(module.hooksuz_klasor(), folder)
            if os.name != "nt":
                os.chmod(folder, 0o755)
                newer = module.hooksuz_klasor()
                self.assertNotEqual(newer, folder)
                self.assertFalse(os.path.exists(folder))
                folder = newer
            module.hooksuz_kaldir()
            self.assertFalse(os.path.exists(folder))
            self.assertEqual([p.name for p in self.base.glob("hivemind-hooksuz-*")], [])

    def serve_fifo(self, path, content):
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
        self.assertEqual(self.answer_due().count("nöbetçi ilk kez"), 1)
        config, before = (self.shared / "config").read_bytes(), self.tip(self.shared)
        stop = self.serve_fifo(self.shared / "config", config)
        try:
            out, err = self.sentinel(self.a)
        finally:
            stop()
        self.assertNotIn("Gönderildi", out, err)
        self.assertEqual(self.tip(self.shared), before)
        for name, content in (("config", config), ("config.worktree", b""), ("commondir", b"./")):
            with self.subTest(name=name):
                stop = self.serve_fifo(self.shared / name, content)
                try:
                    self.refused_and_silent(self.a, "fifo " + name, self.shared)
                finally:
                    stop()
        real = self.shared.with_name("gercek.git")
        self.shared.rename(real)
        self.shared.write_text("gitdir: gercek.git\n", encoding="utf-8")
        stop = self.serve_fifo(real / "config", config)
        try:
            self.refused_and_silent(self.a, "fifo gitfile", real)
        finally:
            stop()
        out, err = self.sentinel(self.a)
        self.assertIn("Gönderildi", out, err)
        for draft in sorted(p.stem for p in (self.a / "hivemind-taslak").glob("*.json")):
            self.hive(self.a, "gonder", "--taslak", draft)
        listed = self.git(real, "ls-tree", "-r", "--name-only", "refs/heads/main").stdout.split()
        self.assertEqual(listed, ["HIVEMIND.md"] + ["konular/hat/%04d-%s.md" % (n, "bora" if n == 1 else "ayse")
                                                    for n in range(1, 7)])

    def link_or_skip(self, target, path):
        try:
            os.symlink(target, path)
        except (OSError, NotImplementedError) as error:
            self.skipTest("cannot make links here (%s)" % type(error).__name__)

    def test_a_shared_settings_file_that_is_a_link_is_not_written_to(self):
        self.assertEqual(self.answer_due().count("nöbetçi ilk kez"), 1)
        config = self.shared / "config"
        clean = config.read_bytes()
        (self.shared / "kopya.cfg").write_bytes(clean)
        (self.shared / "evil.cfg").write_bytes(clean + (
            '[hook "x"]\n\tcommand = echo link >> \'%s\'\n\tevent = pre-receive\n\tevent = post-receive\n'
            % self.marker.as_posix()).encode())
        before = self.tip(self.shared)
        config.unlink()
        self.link_or_skip("/proc/self/cwd/evil.cfg" if os.path.isdir("/proc/self/cwd") else "kopya.cfg", config)
        out, err = self.sentinel(self.a)
        self.assertNotIn("Gönderildi", out, err)
        self.assertEqual(self.tip(self.shared), before)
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
        real = self.shared.with_name("gercek.git")
        self.shared.rename(real)
        (self.base / "ortak" / "isaret").write_text("gitdir: %s\n" % real, encoding="utf-8")
        self.link_or_skip("isaret", self.shared)
        self.refused_and_silent(self.a, "bağlantılı .git dosyası", real)
        self.shared.unlink()
        real.rename(self.shared)
        out, err = self.sentinel(self.a)
        self.assertIn("Gönderildi", out, err)
        for draft in sorted(p.stem for p in (self.a / "hivemind-taslak").glob("*.json")):
            self.hive(self.a, "gonder", "--taslak", draft)
        self.assertEqual(len(self.remote_files()), 7)

    def test_relative_pointer_to_a_repo_with_a_settings_hook_is_refused(self):
        self.setup_both()
        self.plant_settings_hook(via_include=False)
        real = self.shared.with_name("gercek.git")
        self.shared.rename(real)
        self.shared.write_text("gitdir: gercek.git\n", encoding="utf-8")
        self.point_origin(self.a, self.shared.as_posix())
        self.refused_and_silent(self.a, "yönlendirme", real)

    def test_a_relative_repository_pointer_is_resolved_as_git_does(self):
        module = load("hivemind_remote_exec_gitfile", SCRIPT)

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
        self.setup_both()
        module = load("hivemind_remote_exec_positive", SCRIPT)
        folder = self.base / "kendi-hooklari"
        self.plant_in(folder, ("pre-push", "pre-receive"))
        err = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(module, "hooksuz_klasor", lambda: str(folder)), \
                contextlib.redirect_stderr(err):
            commit = module.uc(self.a)
            self.assertTrue(commit)
            self.assertEqual(module.yayinla(self.a, commit, "denetim"), "tamam", err.getvalue())
        self.expected_hooks = ["pre-push", "pre-receive"]
    def test_a_plain_folder_in_front_of_the_repository_does_not_block_it(self):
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

    def test_an_undecodable_repository_pointer_is_refused_without_a_traceback(self):
        # On Windows a path read from a file must be valid UTF-8; a broken one is refused, not a crash.
        module = load("hivemind_remote_exec_decode", SCRIPT)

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
        module = load("hivemind_remote_exec_server", SCRIPT)
        for address in ("https://example.invalid/kovan.git", "ssh://git@example.invalid/kovan.git",
                        "git@example.invalid:kisi/kovan.git"):
            with self.subTest(address=address):
                with mock.patch.object(module, "gonderim_adresi", lambda kovan: address), \
                        mock.patch.object(module, "git", return_value=subprocess.CompletedProcess([], 0, "", "")) as git, \
                        mock.patch.object(module, "uzak_ayar_hooklari", side_effect=AssertionError("no local check")):
                    self.assertEqual(module.yayinla(self.base, "0" * 40, "main"), "tamam")
                self.assertIn("push", git.call_args.args)
