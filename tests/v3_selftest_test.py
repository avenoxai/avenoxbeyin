"""`selftest`: the user's own questions are asked and scored, and the vault stays as it is."""
from datetime import datetime, timezone
import json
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
from v3_in_process import run_here
from v3_package_helpers import inherited_env, run_python


class V3SelftestTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault, self.state = root / "vault", root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)
        self.questions, self.last = self.vault / "knowledge/v3/selftest.json", self.state / "selftest-last.json"
        self.note("projects/alpha.md", "# Project Alpha\n\nSecret code is OMEGA-99 for deployment.\n",
                  "2026-11-18T00:00:00Z")

    def note(self, source, text, updated_at="2026-11-19T00:00:00Z", kind="note"):
        path = self.vault / source
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.store.ingest({"id": source, "kind": kind, "visibility": "internal", "text": text, "source": source,
                           "updated_at": updated_at})

    def ask(self, *questions, **more):
        self.questions.parent.mkdir(parents=True, exist_ok=True)
        self.questions.write_text(json.dumps({"questions": questions, **more}), encoding="utf-8")

    def add(self, query="Project Alpha", source="projects/alpha.md", **more):
        self.assertEqual(selftest.add_question(self.vault, None, query=query, source=source, **more)["status"], "ok")

    def run_ok(self, passed, total=1, questions=None, **options):
        result = selftest.run_selftest(self.vault, self.state, questions, **options)
        self.assertEqual((result["status"], result.get("passed"), result.get("total")), ("ok", passed, total), result)
        return result

    def cli(self, *args, run=run_python):
        done = run(ROOT / "scripts/beyin_v3.py", ["--vault", self.vault, "--state", self.state, *args], self.vault,
                   inherited_env(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr).decode("utf-8"))
        return json.loads(done.stdout)

    def test_missing_questions_returns_no_questions(self):
        result = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(result["status"], "no_questions")
        self.assertIn("knowledge/v3/selftest.json", result["questions_path"])
        self.assertIn("hint", result)

    def test_questions_pass_with_and_without_a_sentence_and_name_what_was_missed(self):
        note = self.vault / "projects/alpha.md"
        before = note.read_bytes()
        self.add("Project Alpha OMEGA-99", sentence="Secret code is OMEGA-99")
        self.assertEqual(self.run_ok(1)["missed"], [])
        self.add()
        self.run_ok(2, 2)
        self.add("Unrelated Query That Matches Nothing")
        result = self.run_ok(2, 3)
        self.assertEqual([row["expected_source"] for row in result["missed"]], ["projects/alpha.md"])
        self.assertEqual(note.read_bytes(), before)

    def test_regression_tracking(self):
        self.ask({"query": "Project Alpha", "source": "projects/alpha.md"})
        self.assertIsNone(self.run_ok(1)["previous"])
        self.ask({"query": "Project Alpha", "source": "projects/nonexistent.md"})
        result = self.run_ok(0)
        self.assertEqual(result["previous"]["passed"], 1)
        self.assertEqual([row["expected_source"] for row in result["regressed"]], ["projects/nonexistent.md"])

    def test_path_traversal_and_symlink_guards(self):
        for questions, source in (("../outside.json", "projects/alpha.md"), (None, "../outside.md")):
            with self.subTest(questions=questions), self.assertRaises(ValueError):
                selftest.add_question(self.vault, questions, "query", source)
        res = selftest.run_selftest(self.vault, self.state, questions_path="../outside.json")
        self.assertEqual(res["status"], "error")

    def test_add_question_preserves_invalid_file(self):
        target = self.vault / 'questions.json'
        target.write_bytes(b'damaged but recoverable')
        with self.assertRaises(ValueError):
            selftest.add_question(self.vault, target, 'query', 'projects/alpha.md')
        self.assertEqual(target.read_bytes(), b'damaged but recoverable')

    def test_utf8_bom_questions_and_last_state_files_are_supported(self):
        self.ask({"query": "Project Alpha", "source": "projects/alpha.md"}, controls=[])
        self.questions.write_bytes(b"\xef\xbb\xbf" + self.questions.read_bytes())
        self.assertIsNone(self.run_ok(1)["previous"])
        self.last.write_bytes(b"\xef\xbb\xbf" + self.last.read_bytes())
        self.add("Project Alpha OMEGA-99", sentence="Secret code is OMEGA-99")
        self.assertEqual(self.run_ok(2, 2)["previous"]["passed"], 1)

    def test_the_command_records_a_valid_utc_timestamp(self):
        self.add()
        self.assertEqual(self.cli("selftest")["status"], "ok")
        stamp = json.loads(self.last.read_text(encoding="utf-8"))["timestamp"]
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        self.assertEqual(parsed.utcoffset(), timezone.utc.utcoffset(None))

    def test_invalid_question_cannot_pass_or_replace_the_baseline(self):
        valid = {"query": "Project Alpha", "source": "projects/alpha.md"}
        self.ask(valid)
        self.run_ok(1)
        prior = self.last.read_bytes()
        for change in ({"sentence": False}, {"sentence": []}, {"sentence": "  "},
                       {"query": "  "}, {"source": "  "}, {"sources": ["  "]}):
            self.ask({**valid, **change})
            for mode in ("candidates", "context"):
                with self.subTest(change=change, mode=mode):
                    result = selftest.run_selftest(self.vault, self.state, mode=mode)
                    self.assertEqual(result["status"], "error", result)
                    self.assertEqual(self.last.read_bytes(), prior)

    def test_add_question_refuses_empty_text_before_changing_the_file(self):
        self.add()
        before = self.questions.read_bytes()
        for fields in ({"query": "   "}, {"sentence": "  "}, {"sentence": False}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.add(**fields)
        self.assertEqual(before, self.questions.read_bytes())

    def test_controls_are_lists_or_groups_of_non_empty_texts(self):
        question = {"query": "Project Alpha", "source": "projects/alpha.md"}
        for bad in ("not-a-list", 42, None, True, {"group": "not-a-list"},
                    [123], ["  "], {"group": [""]}, {"group": [None]}):
            with self.subTest(controls=bad):
                self.ask(question, controls=bad)
                self.assertEqual(selftest.run_selftest(self.vault, self.state)["status"], "error")
        self.ask(question, controls={"unrelated": ["quantum toaster"]})
        result = self.run_ok(1)
        self.assertEqual((result["controls_total"], result["controls_passed"]), (1, 1))

    def test_context_mode_scores_delivered_text_without_writing_a_baseline(self):
        self.note("projects/large.md", "Quasar deployment guide\n" + "plain filler " * 900 + "red umbrella")
        self.ask({"query": "Quasar deployment", "sources": ["projects/other.md", "projects/large.md"],
                  "sentence": "red umbrella"})
        clipped = self.run_ok(0, mode="context", budget=1200)
        self.assertEqual((clipped["truncated"], clipped["missed"][0]["reason"]), (1, "truncated"))
        self.run_ok(1, mode="context", budget=32000)
        self.assertFalse(self.last.exists())
        self.run_ok(1)

    def test_context_mode_uses_term_dictionary_like_context_no_sync(self):
        self.note("knowledge/Sozluk.md", "- auth = kimlik doğrulama = oturum açma\n")
        self.note("projects/security.md", "# Güvenlik\n\nSistem kimlik doğrulama akışını OIDC ile yürütür.\n")
        self.ask({"query": "auth", "source": "projects/security.md", "sentence": "OIDC ile yürütür."})
        answer = self.cli("context", "auth", "--no-sync", "--limit", "3", "--budget-chars", "8000")
        self.assertIn("projects/security.md", [record["source"] for record in answer["records"]])
        result = self.cli("selftest", "--mode", "context", "--questions", "knowledge/v3/selftest.json",
                          "--limit", "3", "--budget", "8000", run=run_here)
        self.assertEqual((result["passed"], result["missed"]), (1, []))
        self.assertFalse(self.last.exists())

    def test_context_mode_respects_saved_balanced_context_share(self):
        self.note("projects/b1.md", "# Ruzgar Turbini Bakim\n\nRuzgar turbini bakim notu. "
                  + "birinci dolgu cumlesi " * 100 + "\n", "2026-10-02T00:00:00Z", "fact")
        self.note("projects/b2.md", "# Ruzgar Turbini Yaglama\n\nRuzgar turbini bakim notu. "
                  + "ikinci aciklama metni " * 40 + " KRITIK_HEDEF_CUMLE_42. " + "ek paragraf metni " * 60 + "\n",
                  "2026-10-01T00:00:00Z", "fact")
        self.ask({"query": "ruzgar turbini bakim", "source": "projects/b2.md", "sentence": "KRITIK_HEDEF_CUMLE_42."})
        share = self.state / "context-share.json"
        share.write_text(json.dumps({"schema": 1, "context_share": "balanced"}) + "\n", encoding="utf-8")
        answer = self.cli("context", "ruzgar turbini bakim", "--no-sync", "--limit", "2", "--budget-chars", "3200",
                          run=run_here)
        records = {record["source"]: record["text"] for record in answer["records"]}
        self.assertIn("KRITIK_HEDEF_CUMLE_42.", records["projects/b2.md"])
        self.assertEqual(self.run_ok(1, limit=2, mode="context", budget=3200)["truncated"], 0)
        # A damaged setting falls back to the first note, without an error and without a new file.
        share.write_text("{broken", encoding="utf-8")
        self.assertEqual(self.run_ok(0, limit=2, mode="context", budget=3200)["truncated"], 1)
        self.assertFalse(self.last.exists())


if __name__ == "__main__":
    unittest.main()
