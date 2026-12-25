"""Tests that hivemind's durable send-attempt record (.gonderim) stays in sync with in-memory state.

When `taslak_gonder` clears `kayit` in memory (because the remote explicitly rejected the push
or because the remote branch moved past the recorded base commit without containing it), the
on-disk `.gonderim` file must be removed immediately so a failure on the retry iteration cannot
leave a stale attempt record that misleads later `gonder` runs or blocks key rotation.
"""
import contextlib
import importlib.util
import io
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "extras/hivemind/hivemind.py"
HAS_GIT = shutil.which("git") is not None


def _load_hivemind():
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("hivemind_intent_sync", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous


@unittest.skipUnless(HAS_GIT, "git is required")
class HivemindIntentSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.env = inherited_env(
            GIT_CONFIG_GLOBAL=str(Path("/dev/null") if Path("/dev/null").exists() else "NUL"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
        )
        self.remote = self.base / "uzak.git"
        self.git(self.base, "init", "-q", "--bare", str(self.remote))
        self.git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        self.a = self.base / "a"
        self.b = self.base / "b"
        self.hive(self.a, "kur", "--ad", "ayse", "--adres", str(self.remote))
        self.hive(self.b, "kur", "--ad", "bora", "--adres", str(self.remote))
        self.hive(self.a, "onayla", "--uye", "bora")
        self.hive(self.b, "onayla", "--uye", "ayse")
        self.hm = _load_hivemind()

    def git(self, cwd, *args, ok=True):
        result = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.env,
            timeout=60,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def hive(self, kovan, command, *args, stdin=None):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), command, "--kovan", str(kovan), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.env,
            timeout=120,
            input=stdin,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def draft(self, kovan, heading, text):
        result = self.hive(kovan, "yaz", "--baslik", heading, "--dosya", "-", stdin=text)
        return re.search(r"Taslak kimliği: ([0-9a-f]{8})\.", result.stdout).group(1)

    def _draft_paths(self, kovan, draft_id):
        folder = kovan / self.hm.TASLAKLAR
        return folder / (draft_id + ".json"), folder / (draft_id + self.hm.KAYIT_EKI)

    def test_explicit_rejection_removes_attempt_record_before_retry_error(self):
        draft_id = self.draft(self.a, "deneme", "ilk mesaj")
        source, record = self._draft_paths(self.a, draft_id)
        real_gorunum = self.hm.Gorunum
        calls = {"gorunum": 0}

        def failing_second_gorunum(*args, **kwargs):
            calls["gorunum"] += 1
            if calls["gorunum"] == 2:
                raise self.hm.Hata("gecici ag hatasi")
            return real_gorunum(*args, **kwargs)

        stderr = io.StringIO()
        with mock.patch.object(self.hm, "yayinla", return_value="red"), \
                mock.patch.object(self.hm, "Gorunum", side_effect=failing_second_gorunum), \
                mock.patch.object(self.hm.time, "sleep"), \
                contextlib.redirect_stderr(stderr):
            with self.assertRaises(self.hm.Hata):
                self.hm.taslak_gonder(self.a, "ayse", draft_id, source, record)

        self.assertFalse(record.exists(), "explicitly rejected attempt left stale .gonderim behind")
        self.assertNotIn("doğrulanamadı", stderr.getvalue())

    def test_explicit_rejection_allows_next_send_after_key_rotation(self):
        draft_id = self.draft(self.a, "deneme", "anahtar oncesi taslak")
        source, record = self._draft_paths(self.a, draft_id)
        real_gorunum = self.hm.Gorunum
        calls = {"gorunum": 0}

        def failing_second_gorunum(*args, **kwargs):
            calls["gorunum"] += 1
            if calls["gorunum"] == 2:
                raise self.hm.Hata("gecici ag hatasi")
            return real_gorunum(*args, **kwargs)

        with mock.patch.object(self.hm, "yayinla", return_value="red"), \
                mock.patch.object(self.hm, "Gorunum", side_effect=failing_second_gorunum), \
                mock.patch.object(self.hm.time, "sleep"), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(self.hm.Hata):
                self.hm.taslak_gonder(self.a, "ayse", draft_id, source, record)

        # User enables encryption before retrying the rejected draft.
        self.hm.anahtar_kaydet(self.a, b"k" * 20, eski=False, uretildi=True)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.hm.taslak_gonder(self.a, "ayse", draft_id, source, record)

        self.assertIn("Gönderildi:", out.getvalue())
        self.assertFalse(source.exists())
        self.assertFalse(record.exists())

    def test_moved_branch_removes_stale_attempt_record_before_commit_error(self):
        draft_id = self.draft(self.a, "deneme", "eski tabanli taslak")
        source, record = self._draft_paths(self.a, draft_id)

        # First attempt produces an ambiguous push record on disk.
        with mock.patch.object(self.hm, "yayinla", return_value="belirsiz"), \
                mock.patch.object(self.hm.time, "sleep"), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(self.hm.Hata):
                self.hm.taslak_gonder(self.a, "ayse", draft_id, source, record)
        self.assertTrue(record.exists())

        # Peer advances the remote branch without our commit.
        peer_draft = self.draft(self.b, "karsi", "yeni uc")
        self.hive(self.b, "gonder", "--taslak", peer_draft)

        # Next attempt detects the moved branch and clears kayit, then fails while building the new commit.
        with mock.patch.object(self.hm, "yeni_commit", side_effect=self.hm.Hata("hat kapali")), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(self.hm.Hata):
                self.hm.taslak_gonder(self.a, "ayse", draft_id, source, record)

        self.assertFalse(record.exists(), "superseded .gonderim remained on disk after branch moved")


if __name__ == "__main__":
    unittest.main()
