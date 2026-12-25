"""Jev cache path must reject symlinks and Windows NTFS junctions before mkdir/chmod or I/O."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_jev_client as jev_client


def _make_junction(link_path: Path, target_path: Path) -> bool:
    if os.name != "nt":
        return False
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def _remove_junction(link_path: Path) -> None:
    if not link_path.exists() and not link_path.is_symlink():
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True)
    else:
        link_path.unlink(missing_ok=True)


class JevCacheJunctionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="beyin-jev-cache-junction-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.vault = self.tmp / "vault"
        self.outside = self.tmp / "outside"
        self.vault.mkdir()
        self.outside.mkdir()
        self.digest = hashlib.sha256(b"synthetic-request").hexdigest()

    def _plant_link(self, link_path: Path, target_path: Path, kind: str) -> None:
        if kind == "junction":
            if not _make_junction(link_path, target_path):
                self.skipTest("NTFS junction unavailable")
            self.addCleanup(_remove_junction, link_path)
        else:
            try:
                link_path.symlink_to(target_path, target_is_directory=True)
            except OSError:
                self.skipTest("symlink unavailable")
            self.addCleanup(_remove_junction, link_path)

    def test_cache_root_junction_rejected_without_creating_outside_subdir(self):
        kind = "junction" if os.name == "nt" else "symlink"
        cache_root = self.vault / ".cache"
        self._plant_link(cache_root, self.outside, kind)

        with self.assertRaisesRegex(ValueError, "cache_unsafe"):
            jev_client._cache_path(self.vault, self.digest)

        self.assertFalse((self.outside / "jev").exists(), "created jev subdir inside outside target")

    def test_cache_jev_folder_junction_rejected(self):
        kind = "junction" if os.name == "nt" else "symlink"
        cache_root = self.vault / ".cache"
        cache_root.mkdir()
        cache_jev = cache_root / "jev"
        self._plant_link(cache_jev, self.outside, kind)

        with self.assertRaisesRegex(ValueError, "cache_unsafe"):
            jev_client._cache_path(self.vault, self.digest)

    def test_evaluate_does_not_write_or_read_through_cache_junction(self):
        kind = "junction" if os.name == "nt" else "symlink"
        cache_root = self.vault / ".cache"
        self._plant_link(cache_root, self.outside, kind)

        (self.vault / "jev.json").write_text(
            json.dumps({"mode": "shadow", "provider": "typesafe", "features": ["context"]}),
            encoding="utf-8",
        )
        candidates = [
            {
                "id": "n1",
                "title": "Synthetic note",
                "statement": "Synthetic content.",
                "scope": "user",
                "domains": [],
            }
        ]

        def fake_transport(endpoint, body, key, timeout):
            return {
                "model": "jev-1.13.0",
                "answers": {"f0_c0": {"type": "score", "score": 1.0, "probabilities": [0.0, 1.0, 0.0]}},
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }

        old_key = os.environ.get("TYPESAFE_API_KEY")
        os.environ["TYPESAFE_API_KEY"] = "test-synthetic-key"
        self.addCleanup(
            lambda: os.environ.pop("TYPESAFE_API_KEY", None)
            if old_key is None
            else os.environ.__setitem__("TYPESAFE_API_KEY", old_key)
        )

        result = jev_client.evaluate(
            self.vault, "synthetic query", candidates, transport=fake_transport, purpose="retrieval"
        )
        self.assertIn("cache_unavailable", result["diagnostics"])
        self.assertFalse((self.outside / "jev").exists(), "evaluate created jev subdir outside vault")
        self.assertEqual(list(self.outside.rglob("*.json")), [], "evaluate wrote cache file outside vault")


if __name__ == "__main__":
    unittest.main()
