"""A portable ZIP installs every patch promised by the Hermes checkout helper."""
import hashlib
from pathlib import Path
import runpy
import tempfile
import unittest
import zipfile

from v3_in_process import run_here
from v3_package_helpers import BUILDER, ROOT, isolated_env


class HermesCompatPackageTest(unittest.TestCase):
    def test_clean_zip_install_matches_helper_catalog(self):
        source = ROOT / "template/.claude/hermes-compat"
        helper_path = Path(".claude/scripts/beyin_v3_hermes_compat.py")
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = isolated_env(work / "home")

        def run(script, *args):
            done = run_here(script, args, work, env)
            self.assertEqual(done.returncode, 0, done.stderr)

        archive = work / "release.zip"
        run(BUILDER, "--output", archive)
        with zipfile.ZipFile(archive) as release:
            # Released updaters validate the old member allowlist before loading the installer.
            self.assertFalse(any("hermes-compat/" in name for name in release.namelist()))
            release.extractall(work / "release")
        installer = work / "release/scripts/install_v3.py"
        vault = work / "vault"
        vault.mkdir()
        run(installer, "--vault", vault, "--state", work / "state")
        catalog = runpy.run_path(str(vault / helper_path))
        assets = vault / ".claude/hermes-compat"
        versions = set(catalog["RELEASES"].values())
        self.assertTrue(versions)
        self.assertEqual(versions, set(catalog["DIGESTS"]))
        self.assertEqual({p.name for p in assets.iterdir()},
                         {"LICENSE", *(f"hermes-agent-{v}.patch" for v in versions)})
        self.assertEqual((assets / "LICENSE").read_bytes(), (source / "LICENSE").read_bytes())
        for version in versions:
            with self.subTest(version=version):
                filename = f"hermes-agent-{version}.patch"
                data = (assets / filename).read_bytes()
                self.assertEqual(data, (source / filename).read_bytes())
                self.assertEqual(hashlib.sha256(data).hexdigest(), catalog["DIGESTS"][version])
                sections = sum(line.startswith(b"diff --git ") for line in data.splitlines())
                self.assertEqual(len(catalog["patch_files"](data)), sections)

        excluded = work / "excluded"
        excluded.mkdir()
        run(installer, "--vault", excluded, "--state", work / "excluded-state",
            "--exclude-component", "adapters/hermes")
        self.assertFalse((excluded / ".claude/hermes-compat").exists())
        self.assertFalse((excluded / helper_path).exists())


if __name__ == "__main__":
    unittest.main()
