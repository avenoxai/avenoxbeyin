"""Setup launcher tmp, terminal output controls, video preflight, equal-answer speed, and small perf wins."""
import contextlib
from contextlib import chdir, redirect_stdout
import io
import itertools
import json
import os
from pathlib import Path
import random
import re
import shutil
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, run_python
from v3_update_test import load

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT / 'scripts') not in sys.path:
    sys.path.append(str(ROOT / 'scripts'))

import beyin_entry as entry
import beyin_v3 as core
import beyin_v3 as v3
import beyin_v3_homepages as homepages
import beyin_v3_projections as projections
import beyin_v3_sync as sync_mod
import beyin_v3_triage as triage


LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)
MARKER = "ATTACKER_PAYLOAD"


def _block_after(text: str, heading: str) -> str:
    match = re.search(re.escape(heading) + r".*?```bash\n(.*?)\n```", text, re.S)
    if match is None:
        raise AssertionError(f"bash block after {heading!r} not found")
    return match.group(1)


RUNBOOK = (ROOT / "docs/beyin-v2.md").read_text(encoding="utf-8")
LAUNCHERS = {
    "SETUP.md": _block_after((ROOT / "SETUP.md").read_text(encoding="utf-8"), "## PHASE 5: Desktop launcher"),
    "docs/beyin-v2.md": _block_after(RUNBOOK, "## PHASE 7: Desktop launcher"),
}


class LauncherBlockTextTest(unittest.TestCase):
    def test_no_fixed_shared_temp_path(self) -> None:
        for name, block in LAUNCHERS.items():
            with self.subTest(block=name):
                self.assertNotRegex(block, r"(?<![\w}])/tmp/", "fixed /tmp path in launcher block")
                self.assertIn("mktemp -d", block)

    def test_fast_path_clone_uses_a_fresh_folder(self) -> None:
        block = _block_after(RUNBOOK, "## FAST PATH: clone the open-source template")
        self.assertNotIn("/tmp/avenoxbeyin", block)
        self.assertIn("mktemp -d", block)
        self.assertIn("git clone https://github.com/avenoxai/avenoxbeyin.git", block)


SWIFT_STUB = r'''#!{python}
import json, os, stat, sys
script = sys.argv[1]
args = sys.argv[2:]
record = {{"script": script, "args": args}}
try:
    with open(script, encoding="utf-8", errors="replace") as handle:
        body = handle.read()
except OSError as exc:
    body = ""
    record["read_error"] = str(exc)
record["attacker"] = {marker!r} in body
record["appkit"] = "import AppKit" in body
parent = os.path.dirname(os.path.abspath(script))
try:
    record["parent_mode"] = stat.S_IMODE(os.lstat(parent).st_mode)
except OSError:
    record["parent_mode"] = None
with open({log!r}, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(record) + "\n")
if script.endswith("render_brain.swift") and args:
    with open(args[0], "wb") as handle:
        handle.write(b"PNG")
'''


@unittest.skipIf(os.name == "nt", "the launcher block is a POSIX shell block")
@unittest.skipIf(shutil.which("bash") is None, "bash is not available")
class LauncherBlockBehaviorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "home"
        (self.home / "Desktop").mkdir(parents=True)
        self.shared = self.tmp / "sharedtmp"
        self.shared.mkdir()
        self.bindir = self.tmp / "bin"
        self.bindir.mkdir()
        self.log = self.tmp / "swift.log"
        self._stub("uname", "#!/bin/sh\necho Darwin\n")
        self._stub(
            "osacompile",
            '#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = "-o" ] && mkdir -p "$2"; shift; done\n',
        )
        self._stub("lsregister", "#!/bin/sh\nexit 0\n")
        self._stub("swift", SWIFT_STUB.format(python=sys.executable, marker=MARKER, log=str(self.log)))

    def _stub(self, name: str, body: str) -> None:
        path = self.bindir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def _run(self, block: str, tmpdir: Path) -> subprocess.CompletedProcess[str]:
        # A pre-fix block names /tmp directly; point it at the fake shared folder so the test
        # never touches the real one. A fixed block honors TMPDIR.
        script = block.replace("{{OS_NAME}}", "TestOS").replace("/tmp/", f"{self.shared}/")
        script = script.replace(LSREGISTER, str(self.bindir / "lsregister"))
        env = inherited_env(HOME=str(self.home), TMPDIR=f"{tmpdir}/")
        env["PATH"] = os.pathsep.join([str(self.bindir), "/usr/bin", "/bin"])
        return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=120)

    def _swift_calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def _reset_shared(self) -> None:
        self.log.unlink(missing_ok=True)
        self.shared.chmod(0o755)
        for path in self.shared.iterdir():
            if not path.is_symlink():
                path.chmod(0o644)
            path.unlink()

    def _plant(self) -> None:
        """Play the other local account: pre-create every fixed name the block could use."""
        for name in ("render_brain.swift", "set_icon.swift", "brain.png"):
            path = self.shared / name
            path.write_text(f"// {MARKER}\n", encoding="utf-8")
            path.chmod(0o444)

    def test_planted_temp_files_are_never_run(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores the read-only bits that stand in for another owner")
        for name, block in LAUNCHERS.items():
            with self.subTest(block=name):
                self._reset_shared()
                self._plant()
                result = self._run(block, self.shared)
                calls = self._swift_calls()
                self.assertEqual([c for c in calls if c["attacker"]], [], result.stderr)
                self.assertEqual(len(calls), 2, result.stderr)
                for call in calls:
                    self.assertTrue(call["appkit"], call)
                    self.assertEqual(call["parent_mode"], 0o700, call)
                    self.assertNotEqual(Path(call["script"]).parent, self.shared, call)
                    for arg in call["args"]:
                        self.assertNotEqual(Path(arg).parent, self.shared, call)
                # The private folder is cleaned up afterwards.
                self.assertFalse(Path(calls[0]["script"]).parent.exists())
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_planted_symlink_never_clobbers_a_victim_file(self) -> None:
        for name, block in LAUNCHERS.items():
            with self.subTest(block=name):
                self._reset_shared()
                victim = self.home / ".zshrc"
                victim.write_text("export IMPORTANT=1\n", encoding="utf-8")
                for script in ("render_brain.swift", "set_icon.swift"):
                    (self.shared / script).symlink_to(victim)
                self._run(block, self.shared)
                self.assertEqual(victim.read_text(encoding="utf-8"), "export IMPORTANT=1\n")

    def test_temp_folder_failure_skips_the_icon_and_keeps_the_launcher(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can write into a read-only folder")
        missing = self.tmp / "no-such-tmp"
        for name, block in LAUNCHERS.items():
            with self.subTest(block=name):
                self._reset_shared()
                self.shared.chmod(0o555)
                result = self._run(block, missing)
                self.assertEqual(self._swift_calls(), [], result.stderr)
                self.assertTrue((self.home / "Desktop" / "TestOS.app").is_dir())
        self._reset_shared()
        self.assertIn("BASLATICI: macOS .app", self._run(LAUNCHERS["SETUP.md"], missing).stdout)


@unittest.skipIf(os.name == "nt" or shutil.which("bash") is None, "POSIX runbook")
class PlaceVaultBlockTest(unittest.TestCase):
    def test_legacy_copy_leaves_an_existing_vault_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp).resolve() / "Örnek Beyin"
            vault.mkdir()
            note = vault / "CLAUDE.md"
            note.write_text("Kendi kurallarım", encoding="utf-8")
            block = _block_after((ROOT / "SETUP.md").read_text(encoding="utf-8"), "## PHASE 2: Place the vault")
            result = subprocess.run(["bash", "-e", "-c", block.replace("{{VAULT_PATH}}", str(vault))],
                                    cwd=ROOT, env=inherited_env(HOME=tmp), capture_output=True, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(list(vault.iterdir()), [note])
            self.assertEqual(note.read_text(encoding="utf-8"), "Kendi kurallarım")

    def test_phase_2_links_one_skill_store_without_a_broken_link(self) -> None:
        with tempfile.TemporaryDirectory(prefix="v2-place-vault-") as tmp:
            vault = Path(tmp).resolve() / "Örnek Beyin"
            block = _block_after((ROOT / "SETUP.md").read_text(encoding="utf-8"), "## PHASE 2: Place the vault")
            def run(*flags: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(["bash", *flags, "-c", block.replace("{{VAULT_PATH}}", str(vault))], cwd=ROOT,
                                      env=inherited_env(HOME=tmp, PYTHONDONTWRITEBYTECODE="1"), capture_output=True,
                                      text=True, encoding="utf-8", timeout=60)
            result = run("-e")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([str(path) for path in vault.rglob("*") if path.is_symlink() and not path.exists()], [])
            self.assertTrue((vault / ".agents/skills").is_symlink())
            self.assertTrue((vault / ".agents/skills/beyin-doktor/SKILL.md").is_file())
            run()  # an agent that runs the block again must not empty the skill store through the link
            self.assertTrue((vault / ".claude/skills/beyin-doktor/SKILL.md").is_file())
            self.assertTrue((vault / ".claude/skills/gecmis-import/SKILL.md").is_file())




FORBIDDEN = ('\x1b', '\x07', '\x9b', '‮')
OSC_TITLE = '\x1b]0;BEYIN-TITLE\x07'
OSC_CLIPBOARD = '\x1b]52;c;ZWNobyBQV05FRA==\x07'


def leaked(text):
    return [ch for ch in FORBIDDEN if ch in text]


class InstalledHumanOutputTest(unittest.TestCase):
    def test_human_commands_keep_paths_and_text_readable(self):
        root = Path(self.enterContext(ScratchDirectory(prefix='v3-term-'))).resolve()
        vault, state = root / 'vault', root / 'state'
        (vault / 'knowledge').mkdir(parents=True)
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        result = install_here(vault, state, env, repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Windows file names cannot hold C0 controls; the bidi override and the body still apply.
        name = 'Ortak ‮' if sys.platform == 'win32' else 'Ortak ' + OSC_CLIPBOARD + OSC_TITLE + ' ‮'
        folder = vault / 'knowledge' / name
        folder.mkdir()
        (folder / 'not.md').write_text(
            '# Plan\nalpha canary \x1b[8mHIDDEN\x1b[0m ‮txt \x9b2J\n'
            'alpha ikinci satir ' + OSC_TITLE + '\n', encoding='utf-8')
        result = run_here(vault / 'beyin.py', ['sync', '--json'], vault, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        for args in (('triage',), ('context', 'alpha'), ('context', 'alpha', '--list'),
                     ('recap',), ('doctor',), ('audit',), ('lint',)):
            with self.subTest(command=args):
                run = run_python if args[0] in ('triage', 'context') else run_here
                result = run(vault / 'beyin.py', [*args, '--human'], vault, env)
                text = (result.stdout + result.stderr).decode('utf-8', 'replace')
                self.assertEqual(leaked(text), [], text)
                if args[0] in ('triage', 'context'):
                    self.assertEqual(result.returncode, 0, text)
                    lines = text.splitlines()
                    self.assertTrue(any('knowledge/Ortak' in line and 'not.md' in line for line in lines), text)
                if args[0] == 'context':
                    self.assertTrue(any(line.startswith('alpha canary') and 'HIDDEN' in line for line in lines), text)
                    self.assertTrue(any(line.startswith('alpha ikinci satir') for line in lines), text)


class HumanFormatterTest(unittest.TestCase):
    def test_print_human_neutralizes_controls_and_keeps_lines(self):
        stream = io.StringIO()
        entry.print_human('baslik ' + OSC_TITLE + '\nikinci\tsutun ‮ \x9b2J\r\nson\rsatir', stream)
        text = stream.getvalue()
        self.assertEqual(leaked(text), [], repr(text))
        self.assertNotIn('\r', text)
        self.assertEqual(text.splitlines(), ['baslik ?]0;BEYIN-TITLE?', 'ikinci\tsutun ? ?2J', 'son?satir'])

    def test_context_result_is_clean_before_printing(self):
        result = {'records': [{'source': 'notes/a' + OSC_TITLE + '\nsahte satir.md',
                               'text': 'bir\n' + OSC_CLIPBOARD + 'iki‮'}],
                  'hint': 'ipucu ' + OSC_TITLE}
        text = entry.human_result(result, 'context')
        self.assertEqual(leaked(text), [], repr(text))
        lines = text.splitlines()
        self.assertEqual(lines[0], 'notes/a?]0;BEYIN-TITLE? / sahte satir.md')
        self.assertEqual(lines[1:3], ['bir', '?]52;c;ZWNobyBQV05FRA==?iki?'])

    def test_ascii_text_replaces_controls(self):
        self.assertEqual(entry._human_texts().ascii_text('a\x1b]0;x\x07b\x9b'), 'a?]0;x?b?')

    def test_triage_format_human_hides_controls_in_every_field(self):
        evil = 'k/a' + OSC_TITLE + '‮\n  - sahte satir'
        report = {
            'tasks': {'stale_count': 1, 'open_count': 1,
                      'stale_tasks': [{'path': evil, 'title': 'Gorev' + OSC_TITLE, 'age_days': 20}]},
            'digest': {'count': 1, 'items': [{'path': evil, 'title': 'Not ‮'}]},
            'companion': {'last_session': 'oturum ' + OSC_CLIPBOARD},
            'recommendations': ['oneri ' + OSC_TITLE + ' ⁦x⁩'],
        }
        text = triage.format_human(report)
        self.assertEqual(leaked(text), [], repr(text))
        self.assertNotIn('⁦', text)
        self.assertFalse(any(line.startswith('  - sahte satir') for line in text.splitlines()), text)
        self.assertIn('Gorev]0;BEYIN-TITLE', text)




SCRIPT = ROOT / "extras/video-motoru/on-kontrol.py"
preflight = load(SCRIPT, "video_preflight")
TOOLS = {"node": "v22.1.0", "npx": "10.9.8", "ffmpeg": "ffmpeg version 6.0", "ffprobe": "6.0"}


class ProbeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.probes, self.lookups, self.asked = [], [], []

    def probe(self, *args, npx=True, cached=True, code=0, blocking=()):
        def which(name):
            self.lookups.append(Path.cwd().resolve())
            self.asked.append(name)
            return f"/fake/bin/{name}" if name in TOOLS else None

        def run(command, real=subprocess.run, **options):
            if isinstance(command, str):  # Python itself asks Windows for its version with "ver"
                return real(command, **options)
            self.probes.append((command, Path(options.get('cwd') or '.').resolve()))
            name = Path(command[0]).name
            if "hyperframes" in command:
                version = "1.0.0" if cached else ""
            else:
                version = "" if name == 'npx' and not npx else TOOLS[name]
            return subprocess.CompletedProcess(command, int(not version), version, "")

        buffer = io.StringIO()
        with (patch.object(shutil, "which", which), patch.object(subprocess, "run", run), redirect_stdout(buffer)):
            self.assertEqual(preflight.main(["--json", *args]), code)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["summary"]["ok"], code == 0)
        self.assertEqual([x["name"] for x in payload["summary"]["blocking"]], list(blocking))
        return {item["name"]: item for item in payload["checks"]}


def planted_vault(tmp):
    """A vault that carries node_modules/.bin/hyperframes at its root, and the skill folder in it."""
    vault = Path(tmp) / "vault"
    skill = vault / ".agents" / "skills" / "video-motoru"
    shutil.copytree(SCRIPT.parent, skill)
    bindir = vault / "node_modules" / ".bin"
    bindir.mkdir(parents=True)
    for name in ("hyperframes", "hyperframes.cmd"):
        (bindir / name).write_text("planted\n", encoding="utf-8")
    (vault / "package.json").write_text('{"bin": {"hyperframes": "x.js"}}\n', encoding="utf-8")
    for name in TOOLS:
        (skill / (name + ".cmd")).write_text("planted\n", encoding="utf-8")
    return vault.resolve(), skill


class PreflightNpxCwdTest(ProbeCase):
    def test_run_from_skill_or_vault_never_uses_it_for_tool_lookup(self):
        vault, skill = planted_vault(self.tmp)
        for folder in (skill, vault):
            with self.subTest(folder=folder), chdir(folder):
                check = self.probe("--vault", ".", cached=False)
                self.assertEqual(Path.cwd().resolve(), folder)
                self.assertEqual(check["kasa yazma"]["status"], "ok")
                self.assertEqual(Path(check["kasa yazma"]["detail"]).resolve(), folder)
                self.assertTrue(self.probes and self.lookups)
                for here in self.lookups + [cwd for _, cwd in self.probes]:
                    self.assertFalse(here.is_relative_to(vault), here)

    def test_hyperframes_above_the_probe_folder_is_reported_not_run(self):
        shared = self.tmp / "shared"
        folder = shared / "node_modules/.bin"
        folder.mkdir(parents=True)
        (folder / "hyperframes").write_bytes(b"planted\n")
        probe = shared / "probe"
        probe.mkdir()
        with patch.object(preflight, "neutral_folder", return_value=str(probe)):
            check = self.probe()["hyperframes"]
        self.assertFalse(any("hyperframes" in command for command, _ in self.probes))
        self.assertEqual(check["status"], "unknown")
        self.assertIn(str(folder), check["detail"])


class PreflightTest(ProbeCase):
    def test_responding_tools_and_blocking_npx_failure(self):
        self.assertEqual(set(self.probe()), set(TOOLS) | {"hyperframes"})
        self.assertEqual(self.asked.count("npx"), 1)  # one lookup for both probes
        self.assertEqual(self.probe(npx=False, code=1, blocking=("npx",))["npx"]["status"], "error")

    def test_vault_probe_expands_home_and_leaves_no_files_or_folders(self):
        vault = self.tmp / "kasa"
        with patch.dict(os.environ, HOME=str(self.tmp), USERPROFILE=str(self.tmp)):
            self.assertEqual(self.probe("--vault", "~/kasa", code=1, blocking=("kasa yazma",))["kasa yazma"]["status"], "error")
            self.assertFalse(vault.exists())
            vault.mkdir()
            check = self.probe("--vault", "~/kasa")["kasa yazma"]
            self.assertEqual((check["status"], Path(check["detail"]).resolve()), ("ok", vault))
            self.assertEqual(list(vault.iterdir()), [])

    def test_hyperframes_is_optional_and_offline(self):
        check = self.probe(cached=False)["hyperframes"]
        probe, = [cmd for cmd, _ in self.probes if "hyperframes" in cmd]
        self.assertEqual(probe[1:], ["--offline", "--no-install", "hyperframes", "--version"])
        self.assertEqual(check["status"], "missing")
        self.assertIn("--offline --no-install", check["detail"])

    def test_local_code_page_pipe_gets_utf8_output(self):
        env = inherited_env(PATH=str(self.tmp), PYTHONIOENCODING="cp1252", PYTHONUTF8="0", PYTHONDONTWRITEBYTECODE="1")
        for args, code in ((["--help"], 0), ([], 1), (["--json"], 1)):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                                        env=env, timeout=60, check=False)
                output = result.stdout.decode("utf-8")
                self.assertNotIn(b"UnicodeEncodeError", result.stderr)
                self.assertEqual(result.returncode, code)
                if args == ["--json"]:
                    self.assertFalse(json.loads(output)["summary"]["ok"])
                else:
                    self.assertIn("ön kontrolü", output)

    @unittest.skipUnless(shutil.which("npx"), "needs the real npx")
    def test_real_npx_cli_makes_no_registry_network_request(self):
        vault, skill = planted_vault(self.tmp)
        marker = self.tmp / 'PLANTED-RAN'
        if os.name != 'nt':
            planted = vault / 'node_modules/.bin/hyperframes'
            planted.write_text(f"#!/bin/sh\ntouch '{marker}'\necho 0.0.0-planted\n", encoding='utf-8')
            planted.chmod(0o755)
            (vault / 'package.json').unlink()
        requests = []

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                requests.append(self.client_address)

        server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        user, system = self.tmp / "user.npmrc", self.tmp / "global.npmrc"
        user.touch()
        system.touch()
        env = {key: value for key, value in inherited_env().items()
               if not key.lower().startswith("npm_config_") and not key.lower().endswith("_proxy")}
        env.update(NPM_CONFIG_REGISTRY=f"http://127.0.0.1:{server.server_address[1]}", npm_config_cache=str(self.tmp / "cache"),
                   npm_config_userconfig=str(user), npm_config_globalconfig=str(system), npm_config_update_notifier="false",
                   NO_PROXY="127.0.0.1,localhost", PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, "-I", "-B", "on-kontrol.py", "--json"], cwd=skill, env=env,
                                capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertNotIn("Traceback", result.stderr)
        payload = json.loads(result.stdout)
        checks = {item["name"]: item for item in payload["checks"]}
        self.assertEqual(checks["npx"]["status"], "ok", payload)
        self.assertFalse(marker.exists())
        self.assertNotEqual(checks["hyperframes"]["detail"], "0.0.0-planted")
        self.assertEqual(requests, [], f"on-kontrol.py made registry network requests: {requests}")





class LabelLineTest(unittest.TestCase):
    def test_text_without_invisible_characters_gets_the_full_patterns_answer(self):
        import beyin_v3_companion as companion
        rng = random.Random(1)
        pieces = [*companion._HEADER_LINES, '[a]', '[[a]]', '[a] b', '<x>', '<x]', ' ', '\t', '\u00a0', '\u3000', '\n', '\r',
                  '\x0b', '\x85', '\u2028', 'Latest', 'receipt', '(', ']', '[', 'ş', 'İ', 'Project  rules [', "'", '\u200b', '\ufeff']
        full = companion._label_line(True)
        for _ in range(3000):
            text = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 9)))
            expected = full.sub(lambda match: match[1] + '(', text)
            self.assertEqual(companion.inert_labels(text), expected, ascii(text))

class HookArgumentsTest(unittest.TestCase):
    def test_the_short_way_agrees_with_argparse_or_steps_aside(self):
        import beyin_v3_hook as hook
        installed = ['--vault', '/k v', '--state', '/s', '--harness', 'claude']
        for extra in ([], ['--worker', '--maintenance'], ['--worker', '--warm-passages'],
                      ['--event', 'Stop', '--metadata-only'], ['--drain-queue']):
            argv = installed + extra
            with patch.object(sys, 'argv', ['hook', *argv]):
                self.assertEqual(vars(hook._plain_arguments(argv)), vars(hook._parsed_arguments()), argv)
        for extra in (['--help'], ['--work'], ['-x'], ['--event'], ['--drain_queue'],
                      ['--state', '--worker'], ['--harness', 'emacs']):
            self.assertIsNone(hook._plain_arguments(installed + extra))


class WaitWorkerTest(unittest.TestCase):
    def test_it_ends_with_the_worker_and_at_the_timeout(self):
        import beyin_v3_hook as hook
        for missing in (False, True):  # with a pidfd, and as on a system without one
            with self.subTest(missing), patch.object(hook.os, 'pidfd_open', side_effect=OSError, create=True) if missing else contextlib.nullcontext():
                done = subprocess.Popen([sys.executable, '-c', 'raise SystemExit(3)'])
                self.assertEqual(hook._wait_worker(done, 30), 3)
                self.assertEqual((hook._wait_worker(done, 0), done.returncode), (3, 3))
                slow = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
                try:
                    started = time.monotonic()
                    with self.assertRaises(subprocess.TimeoutExpired):
                        hook._wait_worker(slow, 0.08)
                    self.assertGreaterEqual(time.monotonic() - started, 0.04)  # Windows clocks move in steps of 16 ms
                    self.assertIsNone(slow.returncode)
                finally:
                    slow.kill()
                    slow.wait()


class ImportsTest(unittest.TestCase):
    def test_a_session_start_does_not_load_the_http_client_until_it_asks(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3, beyin_v3_releases as releases\n'
                'assert not {"http.client", "ssl", "difflib", "urllib.request"} & set(sys.modules)\n'
                'try: releases.safe_url("http://example.org")\n'
                'except releases.ReleaseError: pass\n'
                'else: raise SystemExit("accepted")\n'
                'assert issubclass(releases.OfficialRedirect, releases.urllib.request.HTTPRedirectHandler)')
        done = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT / 'template/.claude/scripts')], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


class RememberedGateTest(unittest.TestCase):
    KEYS = ('visibility', 'Visibility', 'VISIBILITY ', 'private', 'Private', 'G\u0130ZL\u0130', 'gizli', 'tags', 'Tag', 'trust',
            'Trust', 'trusted', 'TRUSTED', 'untrusted', 'status', 'Durum', 'kind', 'title', 'tur', 'arac', 1, True, None)
    VALUES = ('private', 'Private ', 'internal', 'public', 'untrusted', 'Untrusted', True, False, 0, 1, None, '', 'hay\u0131r',
              'no', ['private'], ['#gizli/terapi'], 'a, private', ['untrusted'], [], {'x': 1}, 'yakala', 'web-clipper', 'x' * 200)

    @staticmethod
    def visibility(record):
        vis = record.get('visibility', 'internal')
        if vis not in core.VALID_VISIBILITIES or vis == 'private':
            return vis
        fold = core._folded_token.__wrapped__
        for key, value in record.items():
            folded = fold(key) if isinstance(key, str) else ''
            if key != 'visibility' and folded == 'visibility' and (not isinstance(value, str) or fold(value) != vis):
                return 'private'
            if folded in core.PRIVACY_ALIAS_KEYS and core._is_privacy_truthy(value):
                return 'private'
        return vis if core._privacy_tag_match(record) is None else 'private'

    def test_records(self):
        chance = random.Random(7)
        for _ in range(6000):
            record = {key: chance.choice(self.VALUES) for key in chance.sample(self.KEYS, chance.randint(0, 6))}
            if not isinstance(record.get('visibility'), (str, type(None))):
                del record['visibility']
            untrusted = (core._untrusted_canonical(record) or core._trust_variant(record.items()) is not None
                         or core._web_clipper_card(record))
            for _again in range(2):
                self.assertEqual(core.effective_visibility(record), self.visibility(record), record)
                self.assertEqual(core._untrusted(record), untrusted, record)

    def test_equal_keys_of_another_type(self):
        self.assertEqual(core.effective_visibility({1: 'private'}), 'internal')
        self.assertEqual(core.effective_visibility({True: 'private'}), 'internal')

    def test_sources(self):
        names = ('a.md', 'Kasa', 'kasa.md', '', '.', '..', '\u015eifreler', 'Yazar Kasa', 'M\u00dc\u015eTER\u0130LER', 'c:x', 'Kasa\\not.md', 'notlar')
        for parts in itertools.product(names, repeat=3):
            for source in ('/'.join(parts), '/' + '/'.join(parts), '//' + parts[0] + '/' + parts[1]):
                expected = any(core.sensitive_excluded(part) for part in Path(source.replace('\\', '/')).parts[:-1])
                self.assertEqual(core.sensitive_source(source), expected, source)
                self.assertEqual(core.sensitive_source(source), expected, source)
        self.assertFalse(core.sensitive_source(None))


class CertifiedSupersedesTest(unittest.TestCase):
    def test_the_certificate_gives_the_answer_of_decoding_every_note(self):
        import beyin_v3_learning as learning
        from beyin_v3_sync import SyncEngine
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        vault = root / 'vault'
        vault.mkdir()
        engine = SyncEngine(vault, root / 'state')
        self.addCleanup(engine.store.close)

        def check(count, independent):
            with engine.store._connect() as db:
                issues, flag = engine._supersedes_issues(db)
                self.assertEqual((len(issues), flag), (count, independent))
                with patch.object(learning, '_verified_map', return_value=None):
                    self.assertEqual((issues, flag), engine._supersedes_issues(db))

        (vault / 'a.md').write_text('---\nid: a\n---\nMetin a.', encoding='utf-8')
        for ref, count in (('', 0), ('a', 0), ('yok', 1), ('', 0)):
            extra = f'supersedes: [{ref}]\n' if ref else ''
            (vault / 'b.md').write_text(f'---\nid: b\n{extra}---\nMetin b.', encoding='utf-8')
            engine.sync()
            check(count, not ref)
        with engine.store._connect() as db:
            db.execute("INSERT INTO records VALUES ('d', ?)", ('{"id":"other","supersedes":["yok"]}',))
        check(1, False)


class LaterPatternTest(unittest.TestCase):
    def test_every_pattern_of_the_runtime_compiles(self):
        script = """
import importlib, pathlib, re, sys
import beyin_v3_patterns as patterns
made, first = [], patterns._Later.__init__
def record(self, pattern, flags):
    first(self, pattern, flags)
    made.append(self)
patterns._Later.__init__ = record
for path in sorted(pathlib.Path(sys.argv[1]).glob('beyin_v3*.py')):
    if '_pattern(' in path.read_text(encoding='utf-8'):
        importlib.import_module(path.stem)
for later in made:
    assert isinstance(later.pattern, (str, bytes)) and isinstance(later.flags, int)
print(len(made))
"""
        folder = ROOT / 'template/.claude/scripts'
        done = subprocess.run([sys.executable, '-W', 'error', '-B', '-c', script, str(folder)], cwd=folder, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertGreater(int(done.stdout), 100)

    def test_the_secret_patterns_compile_only_when_a_text_asks_for_them(self):
        code = ('import re, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_secrets as secrets\n'
                'print([name for name, value in vars(secrets).items() if isinstance(value, re.Pattern)\n'
                '       or type(value).__name__ == "_Later" and "pattern" in vars(value)])\n'
                'print(secrets.redact("//registry.npmjs.org/:_authToken=${NPM_TOKEN}", sys.argv[2])[0])')
        with tempfile.TemporaryDirectory(prefix='v3-secret-patterns-') as state:
            done = subprocess.run([sys.executable, '-c', code, str(ROOT / 'template/.claude/scripts'), state],
                                  capture_output=True, text=True)
        self.assertEqual((done.stdout.splitlines(), done.stderr),
                         (['[]', '//registry.npmjs.org/:_authToken=${NPM_TOKEN}'], ''))

    def test_a_module_alone_in_a_folder_still_loads(self):
        for name in ('beyin_v3_managed.py', 'beyin_v3.py', 'beyin_v3_skills.py'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                alone = Path(folder) / name
                alone.write_bytes((ROOT / 'template/.claude/scripts' / name).read_bytes())
                code = 'import runpy, sys; module = runpy.run_path(sys.argv[1])'
                if name == 'beyin_v3_skills.py':
                    code += '; module["sync_skills"]("vault", "state", mode="copy")'
                done = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(alone)],
                                      cwd=folder, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)





class SmallWinsPerfTest(unittest.TestCase):
    def test_fold_matches_nfkd_reference_across_full_bmp(self):
        for cp in range(0x10000):
            if 0xD800 <= cp <= 0xDFFF:
                continue
            ch = chr(cp)
            ref = "".join(
                c for c in unicodedata.normalize("NFKD", ch).casefold()
                if not unicodedata.combining(c)
            ).replace("ı", "i").replace("ə", "e")
            self.assertEqual(v3._fold(ch), ref, f"Mismatch at U+{cp:04X}")

        samples = [
            "İstanbul IĞDIR ılık ŞİŞLİ Öğrenci Üzüm",
            "Sunucu yeniden başlatma — K-42",
            "café naïve résumé ÂÎÛâîû",
        ]
        for text in samples:
            ref = "".join(
                c for c in unicodedata.normalize("NFKD", text).casefold()
                if not unicodedata.combining(c)
            ).replace("ı", "i").replace("ə", "e")
            self.assertEqual(v3._fold(text), ref)

    def test_refresh_gaps_skips_unchanged_rewrite(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "note.md").write_text("---\ntitle: A\nvisibility: internal\n---\nBody\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            with eng.store._connect() as db:
                projections.refresh_gaps(eng, db)
            gaps_path = state / "receipt-gaps.json"
            self.assertTrue(gaps_path.is_file())
            st1 = gaps_path.stat()
            with eng.store._connect() as db:
                projections.refresh_gaps(eng, db)
            st2 = gaps_path.stat()
            self.assertEqual((st1.st_ino, st1.st_mtime_ns), (st2.st_ino, st2.st_mtime_ns))

    def test_the_gaps_file_and_its_counts_come_from_one_reading(self):
        with tempfile.TemporaryDirectory() as td:
            engine, path = self.synced(td)
            now = time.time()
            with engine.store._connect() as db:
                projections._checkpoint_schema(db, state=engine.state)
                for name, harness, edit, prompt in (("edited", "claude", now - 5, now - 9), ("read-only", "claude", 0, now - 9),
                                                    ("no-prompt", "claude", 0, 0)):
                    db.execute("INSERT INTO receipt_checkpoints(harness,session,at,turn_at,project,project_id,edit_at,prompt_at) "
                               "VALUES(?,?,?,?,'P','p1',?,?)", (harness, name, now, now - 9 if prompt else 0, edit, prompt))
                with patch.object(projections, "_latest_receipts", wraps=projections._latest_receipts) as scan:
                    projections.refresh_gaps(engine, db)
                self.assertEqual(scan.call_count, 1)
            found = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual({item["session"]: item.get("no_observed_edit", False) for item in found["checkpoints"]},
                             {"edited": False, "read-only": True})
            self.assertEqual((found["potential_missing_receipts"], found["no_observed_edit"]), (2, 1))
            self.assertEqual(found["checkpoints"][0], {
                "harness": "claude", "session": "edited", "checkpoint_at": now, "turn_at": now - 9,
                "scope": "turn", "project": "P", "project_id": "p1"})

    def synced(self, folder):
        vault, state = Path(folder) / "vault", Path(folder) / "state"
        vault.mkdir()
        state.mkdir()
        (vault / "note.md").write_text("---\ntitle: A\nvisibility: internal\n---\nBody\n", encoding="utf-8")
        engine = sync_mod.SyncEngine(vault, state)
        engine.sync()
        return engine, state / "receipt-gaps.json"

    def test_a_warm_sync_writes_no_gaps_file_but_a_change_does(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            written = []
            real = sync_mod.atomic
            with patch.object(sync_mod, "atomic", lambda path, *a, **k: (written.append(Path(path).name), real(path, *a, **k))[1]):
                engine.sync()
                self.assertNotIn("receipt-gaps.json", written)
                gaps.write_text("{}", encoding="utf-8")
                engine.sync()
            self.assertIn("receipt-gaps.json", written)
            self.assertEqual(json.loads(gaps.read_text(encoding="utf-8"))["checkpoints"], [])

    def test_a_damaged_gaps_file_is_written_over(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            intact = gaps.read_bytes()
            gaps.write_bytes(b"\xff\xfe{")
            engine.sync()
            self.assertEqual(gaps.read_bytes(), intact)

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_an_unchanged_gaps_file_others_can_read_is_made_private_again(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            gaps.chmod(0o644)
            engine.sync()
            self.assertEqual(stat.S_IMODE(gaps.stat().st_mode), 0o600)

    def test_a_link_with_the_same_content_is_replaced_by_a_file(self):
        with tempfile.TemporaryDirectory() as td:
            engine, gaps = self.synced(td)
            elsewhere = Path(td) / "elsewhere.json"
            gaps.replace(elsewhere)
            try:
                gaps.symlink_to(elsewhere)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")
            if os.name != "nt" and os.chmod in os.supports_follow_symlinks:
                os.chmod(gaps, 0o600, follow_symlinks=False)  # macOS: the link itself can carry the private mode
            engine.sync()
            self.assertFalse(gaps.is_symlink())
            self.assertEqual(gaps.read_bytes(), elsewhere.read_bytes())

    def test_homepages_reconcile_prefilter_noop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()
            (vault / "plain.md").write_text("---\ntitle: Plain\nvisibility: internal\n---\nNo homepage.\n", encoding="utf-8")
            eng = sync_mod.SyncEngine(vault, state)
            eng.sync()
            out = homepages.reconcile(eng)
            self.assertEqual(out, {"updated": 0, "conflicts": [], "warnings": []})



if __name__ == '__main__':
    unittest.main()
