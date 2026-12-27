#!/usr/bin/env python3
"""The V2 runbook launcher step must not run code from a shared temp path.

SETUP.md PHASE 5 and docs/beyin-v2.md PHASE 7 write two Swift helpers and a PNG, then run the
helpers with `swift`. Another local account can create names in a shared temp folder first, so the
block has to use a private `mktemp -d` folder and skip the icon when any step fails. The FAST PATH
clone in docs/beyin-v2.md has the same shape: a fixed temp folder an agent may reuse after the
clone fails.

The behavior tests run the real bash block from the docs with the system tools stubbed
(`uname`, `osacompile`, `swift`, `lsregister`), so they need bash and run on macOS and Linux CI.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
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


def setup_launcher_block() -> str:
    text = (ROOT / "SETUP.md").read_text(encoding="utf-8")
    return _block_after(text, "## PHASE 5: Desktop launcher")


def entrypoint_launcher_block() -> str:
    text = (ROOT / "docs" / "beyin-v2.md").read_text(encoding="utf-8")
    return _block_after(text, "## PHASE 7: Desktop launcher")


def entrypoint_clone_block() -> str:
    text = (ROOT / "docs" / "beyin-v2.md").read_text(encoding="utf-8")
    return _block_after(text, "## FAST PATH: clone the open-source template")


LAUNCHERS = {
    "SETUP.md PHASE 5": setup_launcher_block,
    "docs/beyin-v2.md PHASE 7": entrypoint_launcher_block,
}


class LauncherBlockTextTest(unittest.TestCase):
    def test_no_fixed_shared_temp_path(self) -> None:
        for name, load in LAUNCHERS.items():
            with self.subTest(block=name):
                block = load()
                self.assertNotRegex(block, r"(?<![\w}])/tmp/", "fixed /tmp path in launcher block")
                self.assertIn("mktemp -d", block)

    def test_fast_path_clone_uses_a_fresh_folder(self) -> None:
        block = entrypoint_clone_block()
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
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-launcher-"))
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

    def tearDown(self) -> None:
        for path in [self.shared, *self.shared.rglob("*")]:
            try:
                if not path.is_symlink():
                    os.chmod(path, 0o755 if path.is_dir() else 0o644)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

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
        return subprocess.run(
            ["bash", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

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

    def _plant(self) -> Path:
        """Play the other local account: pre-create every fixed name the block could use."""
        for name in ("render_brain.swift", "set_icon.swift"):
            path = self.shared / name
            path.write_text(f"// {MARKER}\n", encoding="utf-8")
            path.chmod(0o444)
        png = self.shared / "brain.png"
        png.write_bytes(b"attacker png")
        png.chmod(0o444)
        victim = self.home / ".zshrc"
        victim.write_text("export IMPORTANT=1\n", encoding="utf-8")
        return victim

    def test_planted_temp_files_are_never_run(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores the read-only bits that stand in for another owner")
        for name, load in LAUNCHERS.items():
            with self.subTest(block=name):
                self._reset_shared()
                self._plant()
                result = self._run(load(), self.shared)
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
        for name, load in LAUNCHERS.items():
            with self.subTest(block=name):
                self._reset_shared()
                victim = self.home / ".zshrc"
                victim.write_text("export IMPORTANT=1\n", encoding="utf-8")
                for script in ("render_brain.swift", "set_icon.swift"):
                    (self.shared / script).symlink_to(victim)
                self._run(load(), self.shared)
                self.assertEqual(victim.read_text(encoding="utf-8"), "export IMPORTANT=1\n")

    def test_temp_folder_failure_skips_the_icon_and_keeps_the_launcher(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can write into a read-only folder")
        missing = self.tmp / "no-such-tmp"
        for name, load in LAUNCHERS.items():
            with self.subTest(block=name):
                self._reset_shared()
                self.shared.chmod(0o555)
                result = self._run(load(), missing)
                self.assertEqual(self._swift_calls(), [], result.stderr)
                self.assertTrue((self.home / "Desktop" / "TestOS.app").is_dir())
        self._reset_shared()
        self.assertIn("BASLATICI: macOS .app", self._run(setup_launcher_block(), missing).stdout)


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
