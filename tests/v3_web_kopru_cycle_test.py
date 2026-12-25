"""Regression tests for recursive/cyclic receipt gates, non-.md ref bounds,
and per-export exclusion caching in extras/web-kopru/web_kopru.py.
"""

import argparse
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WEB_KOPRU_PATH = ROOT / "extras" / "web-kopru" / "web_kopru.py"
SCRIPTS_DIR = ROOT / "template" / ".claude" / "scripts"


def _load_web_kopru():
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("web_kopru_cycle_test_mod", WEB_KOPRU_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = prev


def _install_core_link(vault: Path):
    target = vault / ".claude" / "scripts"
    target.mkdir(parents=True, exist_ok=True)
    for py in SCRIPTS_DIR.glob("*.py"):
        (target / py.name).write_bytes(py.read_bytes())


def _write_basic_vault(base: Path) -> tuple[Path, Path]:
    vault = base / "vault"
    state = base / "state"
    state.mkdir(parents=True, exist_ok=True)
    comp = vault / "🔮 850-Companion"
    comp.mkdir(parents=True, exist_ok=True)
    (comp / "Core.md").write_text("# Core\nDemo kullanici.\n", encoding="utf-8")
    (vault / "knowledge" / "concepts").mkdir(parents=True, exist_ok=True)
    (vault / "knowledge" / "index.md").write_text("# Index\n", encoding="utf-8")
    (vault / "tasks").mkdir(parents=True, exist_ok=True)
    _install_core_link(vault)
    return vault, state


class WebKopruCycleAndBoundsTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load_web_kopru()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vault, self.state = _write_basic_vault(self.base)
        self.core, err = self.mod._load_core_modules(self.vault)
        self.assertIsNone(err)

    def tearDown(self):
        self.tmp.cleanup()

    def test_cyclic_receipts_fail_closed_without_recursion_error(self):
        rec_a = self.vault / "knowledge" / "concepts" / "rec-a.md"
        rec_b = self.vault / "knowledge" / "concepts" / "rec-b.md"
        rec_a.write_text(
            '---\nkind: receipt\nvisibility: internal\nrefs:\n  - knowledge/concepts/rec-b.md\n---\n# Rec A\n',
            encoding="utf-8",
        )
        rec_b.write_text(
            '---\nkind: receipt\nvisibility: internal\nrefs:\n  - knowledge/concepts/rec-a.md\n---\n# Rec B\n',
            encoding="utf-8",
        )
        skipped = []
        included = []
        body, rec = self.mod._read_vault_note(
            self.vault, rec_a, None, self.core, self.state, included, skipped, [0]
        )
        self.assertIsNone(body)
        self.assertIsNone(rec)
        self.assertEqual(included, [])
        self.assertTrue(any(s.get("reason") == "receipt_source_blocked" for s in skipped))

    def test_receipt_non_md_outside_or_sensitive_ref_blocked(self):
        outside = self.base / "outside.txt"
        outside.write_text("secret outside content", encoding="utf-8")
        creds_file = self.vault / "credentials" / "prod.json"
        creds_file.parent.mkdir(parents=True, exist_ok=True)
        creds_file.write_text('{"key": "demo"}', encoding="utf-8")
        public_txt = self.vault / "docs" / "note.txt"
        public_txt.parent.mkdir(parents=True, exist_ok=True)
        public_txt.write_text("public reference", encoding="utf-8")

        rec_outside = {
            "kind": "receipt",
            "source": "receipts/r1.md",
            "refs": ["../outside.txt"],
        }
        rec_sensitive = {
            "kind": "receipt",
            "source": "receipts/r2.md",
            "refs": ["credentials/prod.json"],
        }
        rec_local_txt = {
            "kind": "receipt",
            "source": "receipts/r3.md",
            "refs": ["docs/note.txt"],
        }

        self.assertFalse(
            self.mod._receipt_sources_allowed(self.vault, rec_outside, None, self.core, self.state)
        )
        self.assertFalse(
            self.mod._receipt_sources_allowed(self.vault, rec_sensitive, None, self.core, self.state)
        )
        self.assertTrue(
            self.mod._receipt_sources_allowed(self.vault, rec_local_txt, None, self.core, self.state)
        )

    def test_ozet_loads_excluded_dirs_once_not_per_note(self):
        for i in range(6):
            (self.vault / "tasks" / f"t-{i}.md").write_text(
                f"---\nstatus: open\n---\n# Gorev {i}\n", encoding="utf-8"
            )
        out_path = self.base / "BEYIN-OZET.md"
        args = argparse.Namespace(
            vault=str(self.vault),
            state=str(self.state),
            config=None,
            out=str(out_path),
            dry_run=False,
            json=False,
        )
        real_loader = self.mod._load_excluded_dirs
        buf = io.StringIO()
        with mock.patch.object(self.mod, "_load_excluded_dirs", wraps=real_loader) as spy:
            with contextlib.redirect_stdout(buf):
                code = self.mod.cmd_ozet(args)
        self.assertEqual(code, 0, buf.getvalue())
        self.assertEqual(spy.call_count, 1, f"_load_excluded_dirs called {spy.call_count} times")

    def test_ozet_handles_diamond_receipt_dag_without_rechecking_shared_source(self):
        shared = self.vault / "knowledge" / "concepts" / "shared.md"
        shared.write_text("---\nkind: fact\nvisibility: internal\n---\n# Shared\nSafe.\n", encoding="utf-8")
        r1 = self.vault / "knowledge" / "concepts" / "r1.md"
        r2 = self.vault / "knowledge" / "concepts" / "r2.md"
        r_top = self.vault / "knowledge" / "concepts" / "r-top.md"
        r1.write_text(
            "---\nkind: receipt\nvisibility: internal\nrefs:\n  - knowledge/concepts/shared.md\n---\n# R1\n",
            encoding="utf-8",
        )
        r2.write_text(
            "---\nkind: receipt\nvisibility: internal\nrefs:\n  - knowledge/concepts/shared.md\n---\n# R2\n",
            encoding="utf-8",
        )
        r_top.write_text(
            "---\nkind: receipt\nvisibility: internal\nrefs:\n"
            "  - knowledge/concepts/r1.md\n  - knowledge/concepts/r2.md\n---\n# Top\n",
            encoding="utf-8",
        )
        cfg = self.base / "cfg.json"
        cfg.write_text(json.dumps({"ek_notlar": ["knowledge/concepts/r-top.md"]}), encoding="utf-8")
        out_path = self.base / "BEYIN-OZET.md"
        args = argparse.Namespace(
            vault=str(self.vault),
            state=str(self.state),
            config=str(cfg),
            out=str(out_path),
            dry_run=False,
            json=False,
        )
        real_read = self.mod._read_vault_note
        read_shared = []

        def spy_read(*a, **kw):
            if Path(a[1]) == shared:
                read_shared.append(a[1])
            return real_read(*a, **kw)

        buf = io.StringIO()
        with mock.patch.object(self.mod, "_read_vault_note", side_effect=spy_read):
            with contextlib.redirect_stdout(buf):
                code = self.mod.cmd_ozet(args)
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("# Top", out_path.read_text(encoding="utf-8"))
        self.assertEqual(len(read_shared), 1, f"shared.md checked {len(read_shared)} times")


if __name__ == "__main__":
    unittest.main()
