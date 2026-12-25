from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template/.claude/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as runtime
import beyin_v3_selftest as selftest


class V3SelftestTest(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory(prefix="selftest-test-")
        self.vault = Path(self.tmp_dir.name) / "vault"
        self.vault.mkdir()
        self.state = Path(self.tmp_dir.name) / "state"
        self.state.mkdir()

        # Initialize memory store and ingest a test note
        self.store = runtime.MemoryStore(self.state, self.vault)
        (self.vault / "projects").mkdir()
        note_path = self.vault / "projects" / "alpha.md"
        note_path.write_text("# Project Alpha\n\nSecret code is OMEGA-99 for deployment.\n", encoding="utf-8")

        self.store.ingest({
            "id": "alpha-1",
            "kind": "note",
            "visibility": "internal",
            "text": "# Project Alpha\n\nSecret code is OMEGA-99 for deployment.\n",
            "source": "projects/alpha.md",
            "updated_at": "2026-11-18T00:00:00Z"
        })

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_missing_questions_returns_no_questions(self):
        result = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(result["status"], "no_questions")
        self.assertIn("knowledge/v3/selftest.json", result["questions_path"])
        self.assertIn("hint", result)

    def test_add_question_and_run_passing_selftest(self):
        add_res = selftest.add_question(
            self.vault,
            None,
            query="Project Alpha OMEGA-99",
            source="projects/alpha.md",
            sentence="Secret code is OMEGA-99"
        )
        self.assertEqual(add_res["status"], "ok")

        # Run selftest
        res = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["passed"], 1)
        self.assertEqual(res["missed"], [])

    def test_question_source_keeps_the_spelling_the_index_uses(self):
        # macOS and Windows open projects/alpha.md under this name too; the index knows only the stored one.
        if not (self.vault / "Projects/ALPHA.md").is_file():
            self.skipTest("this volume tells letter case apart")
        added = selftest.add_question(self.vault, None, "Project Alpha OMEGA-99", "Projects/ALPHA.md")
        self.assertEqual(added["added"]["source"], "projects/alpha.md")
        self.assertEqual(selftest.run_selftest(self.vault, self.state)["missed"], [])

    def test_selftest_without_sentence(self):
        selftest.add_question(
            self.vault,
            None,
            query="Project Alpha",
            source="projects/alpha.md"
        )
        res = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["passed"], 1)

    def test_selftest_missed_when_unmatched(self):
        selftest.add_question(
            self.vault,
            None,
            query="Unrelated Query That Matches Nothing",
            source="projects/alpha.md"
        )
        res = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["passed"], 0)
        self.assertEqual(len(res["missed"]), 1)
        self.assertEqual(res["missed"][0]["expected_source"], "projects/alpha.md")

    def test_regression_tracking(self):
        # 1. Add question that passes
        selftest.add_question(
            self.vault,
            None,
            query="Project Alpha",
            source="projects/alpha.md"
        )
        res1 = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res1["passed"], 1)
        self.assertIsNone(res1["previous"])

        # 2. Modify questions file to change expected source to something wrong
        q_file = self.vault / "knowledge/v3/selftest.json"
        data = json.loads(q_file.read_text(encoding="utf-8"))
        data["questions"][0]["source"] = "projects/nonexistent.md"
        q_file.write_text(json.dumps(data), encoding="utf-8")

        res2 = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res2["passed"], 0)
        self.assertIsNotNone(res2["previous"])
        self.assertEqual(len(res2["regressed"]), 1)
        self.assertEqual(res2["regressed"][0]["expected_source"], "projects/nonexistent.md")

    def test_context_mode_scores_delivered_text_without_writing_a_baseline(self):
        path = self.vault / "projects" / "large.md"
        body = "Quasar deployment guide\n" + ("plain filler " * 900) + "red umbrella"
        path.write_text(body, encoding="utf-8")
        self.store.ingest({"id": "large", "kind": "note", "visibility": "internal",
                           "text": body, "source": "projects/large.md"})
        questions = self.vault / "questions.json"
        question = {"query": "Quasar deployment", "sources": ["projects/other.md", "projects/large.md"],
                    "sentence": "red umbrella"}
        questions.write_text(json.dumps({"questions": [question]}), encoding="utf-8")
        clipped = selftest.run_selftest(self.vault, self.state, questions.name, mode="context", budget=1200)
        self.assertEqual(clipped.get("passed"), 0, clipped)
        self.assertEqual(clipped["truncated"], 1)
        self.assertEqual(clipped["missed"][0]["reason"], "truncated")
        whole = selftest.run_selftest(self.vault, self.state, questions.name, mode="context", budget=32000)
        self.assertEqual(whole["passed"], 1)
        self.assertFalse((self.state / "selftest-last.json").exists())
        self.assertEqual(selftest.run_selftest(self.vault, self.state, questions.name)["passed"], 1)

    def test_path_traversal_and_symlink_guards(self):
        with self.assertRaises(ValueError):
            selftest.add_question(self.vault, "../outside.json", "query", "projects/alpha.md")

        with self.assertRaises(ValueError):
            selftest.add_question(self.vault, None, "query", "../outside.md")

        res = selftest.run_selftest(self.vault, self.state, questions_path="../outside.json")
        self.assertEqual(res["status"], "error")

    def test_add_question_preserves_invalid_file(self):
        target = self.vault / 'questions.json'
        target.write_bytes(b'damaged but recoverable')
        with self.assertRaises(ValueError):
            selftest.add_question(self.vault, target, 'query', 'projects/alpha.md')
        self.assertEqual(target.read_bytes(), b'damaged but recoverable')

    def test_read_only_vault_immutability(self):
        alpha_path = self.vault / "projects" / "alpha.md"
        content_before = alpha_path.read_text(encoding="utf-8")

        selftest.add_question(self.vault, None, "Project Alpha", "projects/alpha.md")
        selftest.run_selftest(self.vault, self.state)

        self.assertEqual(alpha_path.read_text(encoding="utf-8"), content_before)

    def test_utf8_bom_questions_and_last_state_files_are_supported(self):
        q_file = self.vault / "knowledge/v3/selftest.json"
        q_file.parent.mkdir(parents=True, exist_ok=True)
        q_file.write_bytes(
            b"\xef\xbb\xbf"
            + json.dumps(
                {"questions": [{"query": "Project Alpha", "source": "projects/alpha.md"}], "controls": []}
            ).encode("utf-8")
        )

        res1 = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res1.get("status"), "ok", res1)
        self.assertEqual(res1["total"], 1)
        self.assertEqual(res1["passed"], 1)
        self.assertIsNone(res1["previous"])

        last_file = self.state / "selftest-last.json"
        last_file.write_bytes(b"\xef\xbb\xbf" + last_file.read_bytes())

        add_res = selftest.add_question(
            self.vault, None, "Project Alpha OMEGA-99", "projects/alpha.md", sentence="Secret code is OMEGA-99"
        )
        self.assertEqual(add_res.get("status"), "ok", add_res)

        res2 = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res2.get("status"), "ok", res2)
        self.assertEqual(res2["total"], 2)
        self.assertEqual(res2["passed"], 2)
        self.assertIsNotNone(res2["previous"])
        self.assertEqual(res2["previous"]["passed"], 1)

    def test_selftest_last_records_valid_utc_timestamp(self):
        from datetime import datetime, timezone
        import subprocess
        from v3_package_helpers import inherited_env

        selftest.add_question(self.vault, None, "Project Alpha", "projects/alpha.md")
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts/beyin_v3.py"), "--vault", str(self.vault),
             "--state", str(self.state), "selftest"],
            text=True, encoding="utf-8", capture_output=True, timeout=60, env=inherited_env(),
            cwd=str(self.vault),
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        res = json.loads(done.stdout)
        self.assertEqual(res.get("status"), "ok", res)

        last_file = self.state / "selftest-last.json"
        saved = json.loads(last_file.read_text(encoding="utf-8"))
        ts = saved.get("timestamp")
        self.assertIsInstance(ts, str)
        self.assertTrue(ts, f"selftest-last.json timestamp must not be empty: {saved}")
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        self.assertEqual(parsed.utcoffset(), timezone.utc.utcoffset(None))

    def test_context_mode_uses_term_dictionary_like_context_no_sync(self):
        import subprocess
        from v3_package_helpers import inherited_env

        (self.vault / "knowledge").mkdir(exist_ok=True)
        (self.vault / "knowledge/Sozluk.md").write_text(
            "- auth = kimlik doğrulama = oturum açma\n", encoding="utf-8"
        )
        note = self.vault / "projects/security.md"
        body = "# Güvenlik\n\nSistem kimlik doğrulama akışını OIDC ile yürütür.\n"
        note.write_text(body, encoding="utf-8")
        self.store.ingest({
            "id": "sec-1", "kind": "note", "visibility": "internal",
            "text": body, "source": "projects/security.md",
            "updated_at": "2026-11-19T00:00:00Z",
        })
        self.store.ingest({
            "id": "sozluk-1", "kind": "note", "visibility": "internal",
            "text": "- auth = kimlik doğrulama = oturum açma\n",
            "source": "knowledge/Sozluk.md",
            "updated_at": "2026-11-19T00:00:00Z",
        })
        q_file = self.vault / "questions-dict.json"
        q_file.write_text(json.dumps({
            "questions": [
                {"query": "auth", "source": "projects/security.md", "sentence": "OIDC ile yürütür."}
            ]
        }), encoding="utf-8")

        ctx_done = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/beyin_v3.py"), "--vault", str(self.vault),
             "--state", str(self.state), "context", "auth", "--no-sync",
             "--limit", "3", "--budget-chars", "8000"],
            text=True, encoding="utf-8", capture_output=True, timeout=60, env=inherited_env(),
            cwd=str(self.vault),
        )
        self.assertEqual(ctx_done.returncode, 0, ctx_done.stdout + ctx_done.stderr)
        ctx_sources = [rec["source"] for rec in json.loads(ctx_done.stdout)["records"]]
        self.assertIn("projects/security.md", ctx_sources)

        st_done = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/beyin_v3.py"), "--vault", str(self.vault),
             "--state", str(self.state), "selftest", "--mode", "context",
             "--questions", q_file.name, "--limit", "3", "--budget", "8000"],
            text=True, encoding="utf-8", capture_output=True, timeout=60, env=inherited_env(),
            cwd=str(self.vault),
        )
        self.assertEqual(st_done.returncode, 0, st_done.stdout + st_done.stderr)
        st_res = json.loads(st_done.stdout)
        self.assertEqual(st_res["passed"], 1, st_res)
        self.assertEqual(st_res["missed"], [])
        self.assertFalse((self.state / "selftest-last.json").exists())

    def test_context_mode_respects_saved_balanced_context_share(self):
        import subprocess
        from v3_package_helpers import inherited_env

        body1 = "# Ruzgar Turbini Bakim\n\nRuzgar turbini bakim notu. " + ("birinci dolgu cumlesi " * 100) + "\n"
        body2 = (
            "# Ruzgar Turbini Yaglama\n\nRuzgar turbini bakim notu. "
            + ("ikinci aciklama metni " * 40)
            + " KRITIK_HEDEF_CUMLE_42. "
            + ("ek paragraf metni " * 60)
            + "\n"
        )
        (self.vault / "projects/b1.md").write_text(body1, encoding="utf-8")
        (self.vault / "projects/b2.md").write_text(body2, encoding="utf-8")
        self.store.ingest({
            "id": "b1", "kind": "fact", "visibility": "internal",
            "text": body1, "source": "projects/b1.md",
            "updated_at": "2026-10-02T00:00:00Z",
        })
        self.store.ingest({
            "id": "b2", "kind": "fact", "visibility": "internal",
            "text": body2, "source": "projects/b2.md",
            "updated_at": "2026-10-01T00:00:00Z",
        })
        (self.state / "context-share.json").write_text(
            json.dumps({"schema": 1, "context_share": "balanced"}) + "\n", encoding="utf-8"
        )
        q_file = self.vault / "questions-share.json"
        q_file.write_text(json.dumps({
            "questions": [
                {"query": "ruzgar turbini bakim", "source": "projects/b2.md", "sentence": "KRITIK_HEDEF_CUMLE_42."}
            ]
        }), encoding="utf-8")

        ctx_done = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/beyin_v3.py"), "--vault", str(self.vault),
             "--state", str(self.state), "context", "ruzgar turbini bakim", "--no-sync",
             "--limit", "2", "--budget-chars", "3200"],
            text=True, encoding="utf-8", capture_output=True, timeout=60, env=inherited_env(),
            cwd=str(self.vault),
        )
        self.assertEqual(ctx_done.returncode, 0, ctx_done.stdout + ctx_done.stderr)
        ctx_records = {rec["source"]: rec["text"] for rec in json.loads(ctx_done.stdout)["records"]}
        self.assertIn("KRITIK_HEDEF_CUMLE_42.", ctx_records.get("projects/b2.md", ""))

        st_res = selftest.run_selftest(self.vault, self.state, q_file.name, limit=2, mode="context", budget=3200)
        self.assertEqual(st_res["passed"], 1, st_res)
        self.assertEqual(st_res["truncated"], 0)
        self.assertFalse((self.state / "selftest-last.json").exists())

        # Corrupted context-share.json falls back cleanly to top without raising or writing.
        (self.state / "context-share.json").write_text("{broken", encoding="utf-8")
        fallback = selftest.run_selftest(self.vault, self.state, q_file.name, limit=2, mode="context", budget=3200)
        self.assertEqual(fallback["status"], "ok")
        self.assertEqual(fallback["passed"], 0)
        self.assertEqual(fallback["truncated"], 1)


if __name__ == "__main__":
    unittest.main()
