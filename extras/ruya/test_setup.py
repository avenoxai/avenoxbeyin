"""No real vault, model, scheduled task or client setting is used."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e5
import kur


class Setup(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=self.base))
        self.enterContext(patch.dict(kur.os.environ, CLAUDE_CONFIG_DIR=""))
        self.vault = self.base/"testing vault"
        self.vault.mkdir()
        self.state = self.base/"state"
        self.state.mkdir()
        (self.vault/".beyin-runtime.json").write_text(json.dumps({"state":str(self.state)}))
        (self.vault/"beyin.py").touch()

    def test_install_plans_both_absolute_and_tilde_vault_paths(self):
        for path in (self.vault, Path("~/testing vault")):
            with self.subTest(path=path), patch.dict(kur.os.environ, HOME=str(self.base), USERPROFILE=str(self.base)), \
                 patch.object(kur.subprocess, "run") as run:
                kur.install(path, False)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0][-1], "--plan")
                self.assertEqual(Path(run.call_args.kwargs["cwd"]), self.vault)
                self.assertFalse((self.vault/".agents").exists())

    def test_install_finishes_an_interrupted_upgrade_and_accepts_a_missing_mirror(self):
        import shutil
        import upgrade
        target = self.vault/".agents/skills/ruya"
        target.parent.mkdir(parents=True)
        old = self.vault/".agents/.ruya-backup-a1"
        old.mkdir()
        (old/"SKILL.md").write_text("Örnek Arşiv\n", encoding="utf8")
        stage = self.vault/".agents/.ruya-stage-a1"
        shutil.copytree(kur.HERE, stage, ignore=shutil.ignore_patterns("__pycache__"))
        with patch.dict(upgrade.BASE, upgrade.files(old), clear=True), \
             patch.object(kur.subprocess, "run", side_effect=AssertionError("import over an unfinished upgrade")):
            kur.install(self.vault, False)
            self.assertTrue(old.is_dir() and stage.is_dir() and not target.exists())
            kur.install(self.vault, True)
            self.assertEqual(upgrade.files(target), upgrade.files(kur.HERE))
            self.assertFalse(old.exists() or stage.exists())
            # The Claude and Kiro folders are mirrors: their absence is not a different installation.
            with patch.object(upgrade, "apply", side_effect=AssertionError("already current")):
                kur.install(self.vault, True)
            # A mirror that was left between its two renames is unfinished work, not an absent mirror.
            mirror = self.vault/".kiro/skills/ruya"
            mirror.parent.mkdir(parents=True)
            shutil.copytree(target, self.vault/".kiro/.ruya-stage-b2")
            (self.vault/".kiro/.ruya-backup-b2").mkdir()
            (self.vault/".kiro/.ruya-backup-b2/SKILL.md").write_text("Örnek Arşiv\n", encoding="utf8")
            kur.install(self.vault, True)
            self.assertEqual(upgrade.files(mirror), upgrade.files(kur.HERE))

    def test_broken_files_are_named_with_a_reason(self):
        pin = self.vault/".beyin-runtime.json"
        deep = b'{"a":' * 100_000 + b"1" + b"}" * 100_000
        for data, reason in ((b"", "boş"), (b'{"state":\n"gizli-metin', "satır 2"), (deep, "çok derin iç içe"),
                             (b'["gizli-metin"]', "beklenen biçimde değil"), (b"{}", "'state' alanı eksik"),
                             (b'{"state": 5}', "'state' alanı eksik"), (None, "klasör")):
            with self.subTest(reason=reason):
                pin.unlink(missing_ok=True)
                pin.mkdir() if data is None else pin.write_bytes(data)
                with self.assertRaises(kur.DosyaHatasi) as raised:
                    kur.draft(self.vault, self.base/"home")
                self.assertIn(str(pin), str(raised.exception))
                self.assertIn(reason, str(raised.exception))
                self.assertNotIn("gizli-metin", str(raised.exception))

    def test_a_linked_install_record_is_read_and_its_real_fault_is_named(self):
        pin, real = self.vault/".beyin-runtime.json", self.base/"kayit.json"
        real.write_text("[]", encoding="utf8")
        pin.unlink()
        try:
            pin.symlink_to(real)
        except OSError:
            self.skipTest("no links here")
        with self.assertRaisesRegex(kur.DosyaHatasi, "beklenen biçimde değil"):
            kur.draft(self.vault, self.base/"home")

    def test_unreadable_jev_status_is_not_blamed_on_the_settings(self):
        cfg = self.ready()
        for out in (b"gizli-metin", b"[]"):
            with patch.object(kur.subprocess, "check_output", return_value=out), \
                 self.assertRaises(kur.DosyaHatasi) as raised:
                kur.check(self.vault, cfg)
            self.assertIn("jev status", str(raised.exception))
            self.assertNotIn("gizli-metin", str(raised.exception))

    def test_commands_end_with_a_sentence_not_a_traceback(self):
        import os
        import subprocess
        import sys
        config = self.base/"settings.json"
        config.write_text('{"version": 1,\n"gizli-metin', encoding="utf8")
        pin = self.vault/".beyin-runtime.json"
        pin.unlink()
        env = dict(os.environ, RUYA_CONFIG=str(config))
        for script, args, expected in (
                ("kur.py", ("install", "--vault", str(self.vault)), str(pin)),
                ("upgrade.py", (str(self.vault),), "Yükseltme yapılmadı. "),
                ("research/trial.py", ("status",), f"{config} geçerli JSON değil (satır 2)")):
            with self.subTest(script=script):
                done = subprocess.run([sys.executable, "-B", "-X", "utf8", str(kur.HERE/script), *args], env=env,
                                      capture_output=True, encoding="utf8", timeout=60)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertNotIn("gizli-metin", done.stderr)
                self.assertIn(expected, done.stderr)

    def test_default_permissions_and_dependencies(self):
        cfg=kur.draft(self.vault,self.base/"home")
        for key in ("private","trial"):
            Path(cfg[key]).mkdir(parents=True)
        self.assertFalse(any(cfg[k] for k in kur.FLAGS))
        kur.check(self.vault,cfg)
        for key in ("continuous","chat","research","weekly_jev","research_jev","monthly","weekly"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                kur.check(self.vault,dict(cfg,**{key:True}))
        with self.assertRaises(ValueError):
            kur.check(self.vault,dict(cfg,weekly="false"))

    def ready(self):
        """Settings and files with which every optional feature passes the setup check."""
        home = self.base/".ruya"
        cfg = kur.draft(self.vault, home)
        project = self.base/".claude/projects/tek"
        cli = self.base/"codex"
        for folder in (project, Path(cfg["trial"]), Path(cfg["private"])):
            folder.mkdir(parents=True)
        for file in (cli, Path(cfg["e5_python"]), Path(cfg["e5_dir"])/"model.onnx", Path(cfg["e5_dir"])/"tokenizer.json"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"fixture")
        (Path(cfg["trial"])/"remote-identities.json").write_text('{"hard":[],"aliases":[]}')
        return dict(cfg, **dict.fromkeys(kur.FLAGS, True), project=str(project), cli=str(cli),
                    cli_sha256=hashlib.sha256(b"fixture").hexdigest())

    def test_check_refuses_each_missing_grant_or_changed_file(self):
        cfg = self.ready()
        jev = dict(configured=True, provider="typesafe", mode="shadow", features=dict(context=True),
                   kill_switch=False, key_present=True)
        def check(jev=jev, **change):
            with patch.object(kur.subprocess, "check_output", return_value=json.dumps(jev)):
                kur.check(self.vault, dict(cfg, **change))
        check()
        off = dict.fromkeys(kur.FLAGS, False)
        for feature, need in (("continuous","research"), ("chat","research"), ("research_jev","research"),
                              ("weekly_jev","weekly"), ("research","astra"), ("weekly","astra"), ("monthly","astra")):
            with self.subTest(feature=feature), self.assertRaisesRegex(ValueError, feature + " requires " + need):
                check(**{**off, feature: True})
        for change in (dict(version="0.5.7"), dict(vault=str(self.base)), dict(center="false"), dict(chat=None),
                       dict(state=str(self.base)), dict(auto_dir=str(self.base)), dict(research_dir=str(self.base)),
                       dict(skill=str(self.base)), dict(project=str(self.base)), dict(cli="codex"),
                       dict(cli_sha256="0"*64), dict(e5_dir=str(self.base)), dict(e5_python="python.exe")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check(**change)
        for change in (dict(provider="other"), dict(mode="off"), dict(features=dict(context=False)),
                       dict(kill_switch=True), dict(key_present=False), dict(configured=False)):
            with self.subTest(jev=change), self.assertRaisesRegex(ValueError, "Jev"):
                check(dict(jev, **change))
        for name, content in (("DUR", ""), ("remote-identities.json", '{"hard":"Örnek"}'), ("remote-identities.json", None)):
            with self.subTest(file=name, content=content):
                file = Path(cfg["trial"])/name
                file.unlink(missing_ok=True) if content is None else file.write_text(content, encoding="utf8")
                with self.assertRaises(ValueError):
                    check()
                file.unlink(missing_ok=True) if name == "DUR" else file.write_text('{"hard":[],"aliases":[]}')
        check()

    def test_the_project_is_looked_up_where_claude_keeps_it(self):
        cfg = dict(self.ready(), weekly_jev=False, research_jev=False)
        moved = self.base/"is/projects/tek"
        moved.mkdir(parents=True)
        with patch.dict(kur.os.environ, CLAUDE_CONFIG_DIR=str(self.base/"is")):
            kur.check(self.vault, dict(cfg, project=str(moved)))
            with self.assertRaisesRegex(ValueError, "Claude proje dizini"):
                kur.check(self.vault, cfg)

    def test_start_needs_apply_both_grants_and_a_new_trial(self):
        home, calls = self.base/"trial", []
        home.mkdir()
        def start(*arguments, grants=("research","astra")):
            with patch.object(kur.sys, "argv", ["kur.py", "start", *arguments]), \
                 patch.object(kur.sys, "path", [str(kur.HERE/"research"), *kur.sys.path]), \
                 patch.object(kur, "installed", return_value=self.vault), \
                 patch.object(kur, "check", side_effect=lambda *_, **__: calls.append("probe")), \
                 contextlib.redirect_stderr(io.StringIO()):
                import ruya_settings
                import trial
                self.assertEqual(set(kur.FLAGS), ruya_settings.GRANTS)
                with patch.object(ruya_settings, "allowed", side_effect=grants.__contains__), \
                     patch.object(trial, "HOME", home), \
                     patch.object(trial, "init", side_effect=lambda: calls.append("init")), \
                     patch.object(trial, "start", side_effect=lambda: calls.append("start")), \
                     patch.object(kur.subprocess, "run", side_effect=lambda command, **_: calls.append(command[-1])):
                    kur.main()
        for arguments, grants in (((), ("research","astra")), (("--apply",), ("research",)), (("--apply",), ("astra",))):
            with self.subTest(arguments=arguments, grants=grants), self.assertRaises(SystemExit):
                start(*arguments, grants=grants)
        self.assertEqual(calls, [])
        start("--apply")
        self.assertEqual(calls, ["probe", "init", "start", "cycle"])
        (home/"trial.db").touch()
        with self.assertRaises(FileExistsError):
            start("--apply")
        self.assertEqual(calls, ["probe", "init", "start", "cycle"])

    def e5_preview(self):
        import runpy
        script = str(kur.HERE/"e5.py")
        reached = dict(side_effect=AssertionError("setup without consent"))
        with patch.object(kur.sys, "argv", [script]), patch("venv.create", **reached), \
             patch("subprocess.run", **reached), patch("urllib.request.urlopen", **reached), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            runpy.run_path(script, run_name="__main__")
        return out.getvalue()

    def test_model_download_needs_apply_and_the_pinned_digest(self):
        self.assertIn(e5.MODEL, self.e5_preview())
        self.assertFalse((self.base/".ruya").exists())
        file = self.base/"model.onnx"
        file.write_bytes(b"fixture")
        e5.verify(file, hashlib.sha256(b"fixture").hexdigest())
        with self.assertRaisesRegex(ValueError, "model.onnx"):
            e5.verify(file, e5.FILES["model.onnx"][1])

    def test_e5_setup_pins_compatible_pypi_dependency_versions(self):
        home = self.base/".ruya"
        e5_dir = home/"e5"
        e5_dir.mkdir(parents=True)
        fixture = b"fixture"
        digest = hashlib.sha256(fixture).hexdigest()
        for name in ("model.onnx", "tokenizer.json"):
            (e5_dir/name).write_bytes(fixture)
        def fake_venv(path, with_pip=False):
            self.assertTrue(with_pip)
            (path/"Scripts").mkdir(parents=True)
            (path/"pyvenv.cfg").write_text("home = fixture\n", encoding="utf8")
            (path/"Scripts/python.exe").write_bytes(b"")
        with patch.object(e5.sys, "platform", "win32"), \
             patch.object(e5.venv, "create", side_effect=fake_venv), \
             patch.object(e5.subprocess, "run") as run, \
             patch.object(e5.urllib.request, "urlopen", side_effect=AssertionError("network")), \
             patch.dict(e5.FILES, {"model.onnx": ("m", digest), "tokenizer.json": ("t", digest)}, clear=True), \
             contextlib.redirect_stdout(io.StringIO()):
            e5.setup(home)
        run.assert_called_once()
        cmd = run.call_args.args[0]
        self.assertTrue(run.call_args.kwargs.get("check"))
        flag = cmd.index("--only-binary=:all:")
        self.assertEqual(
            cmd[:flag + 1],
            [str(home/"venv/Scripts/python.exe"), "-I", "-m", "pip", "install", "--only-binary=:all:"],
        )
        specs = cmd[flag + 1:]
        self.assertEqual(len(specs), 4)
        self.assertEqual({spec.split("==")[0] for spec in specs},
                         {"numpy", "onnxruntime", "tokenizers", "pywin32"})
        for spec in specs:
            self.assertRegex(spec, r"^[a-z0-9]+==[0-9]+(?:[.][0-9]+)*$")
        preview = self.e5_preview()
        for spec in specs:
            self.assertIn(spec, preview)
        for doc in ("README.md", "OTOMASYON.md"):
            text = (kur.HERE/doc).read_text(encoding="utf8")
            for spec in specs:
                self.assertIn(spec, text, f"{doc} missing {spec}")

    def test_chat_entry_refuses_a_path_the_shell_could_expand(self):
        import chat_setup
        with patch.object(chat_setup, "__file__", str(self.base/"Arşiv kasası/chat_setup.py")), \
             patch.object(chat_setup.sys, "executable", str(self.base/"python")):
            command = chat_setup.entry("claude")["hooks"][0]["command"]
        self.assertIn("/Arşiv kasası/research/chat.py\" claude", command)
        for name in ("$HOME", "a`b", 'a"b', "a;b", "a&b", "%TEMP%"):
            with self.subTest(name=name), patch.object(chat_setup.sys, "executable", str(self.base/name)), \
                    self.assertRaises(ValueError):
                chat_setup.entry("codex")

    def test_install_refuses_a_source_inside_the_vault(self):
        with patch.object(kur, "HERE", self.vault/"kaynak"), \
             patch.object(kur.subprocess, "run", side_effect=AssertionError("imported from the vault")), \
             self.assertRaisesRegex(ValueError, "kasa dışındaki"):
            kur.install(self.vault, True)

    def test_prepare_refuses_used_storage_and_preserves_settings(self):
        self.enterContext(patch.dict(kur.os.environ, RUYA_CONFIG=""))
        self.enterContext(patch.object(kur, "installed", return_value=self.vault))
        config = self.base/".ruya/settings.json"
        kur.prepare(False)
        self.assertFalse(config.exists())
        for folder, reason in ((self.base/".ruya/trial/eski", "trial"), (self.base/".git", "yerel dizin")):
            folder.mkdir(parents=True)
            with self.subTest(folder=folder.name), self.assertRaisesRegex(ValueError, reason):
                kur.prepare(True)
            self.assertFalse(config.exists())
            folder.rmdir()
        kur.prepare(True)
        self.assertTrue(config.is_file())
        config.write_text("preserved")
        with self.assertRaises(FileExistsError):
            kur.prepare(True)
        self.assertEqual(config.read_text(), "preserved")

    def test_setup_and_install_subprocesses_use_explicit_timeouts(self):
        with patch.object(kur.subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            kur.install(self.vault, True)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertGreater(call.kwargs.get("timeout", 0), 0)

        home = self.base/".ruya"
        (home/"e5").mkdir(parents=True)
        digest = hashlib.sha256(b"fixture").hexdigest()
        for name in ("model.onnx", "tokenizer.json"):
            (home/"e5"/name).write_bytes(b"fixture")
        def fake_venv(path, with_pip=False):
            (path/"Scripts").mkdir(parents=True)
            (path/"pyvenv.cfg").write_text("home = fixture\n", encoding="utf8")
            (path/"Scripts/python.exe").write_bytes(b"")
        with patch.object(e5.sys, "platform", "win32"), \
             patch.object(e5.venv, "create", side_effect=fake_venv), \
             patch.object(e5.subprocess, "run") as run, \
             patch.object(e5.urllib.request, "urlopen", side_effect=AssertionError("network")), \
             patch.dict(e5.FILES, {"model.onnx": ("m", digest), "tokenizer.json": ("t", digest)}, clear=True), \
             contextlib.redirect_stdout(io.StringIO()):
            e5.setup(home)
        self.assertGreater(run.call_args.kwargs.get("timeout", 0), 0)
