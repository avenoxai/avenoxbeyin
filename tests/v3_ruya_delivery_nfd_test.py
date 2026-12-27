"""Rüya research on local Turkish notes, private links and held proposals."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/ruya"
RESEARCH = os.environ.get("RUYA_RESEARCH_ROOT", str(PACK / "research"))
ENGINE_ROOT = Path(os.environ.get("BEYIN_ENGINE_ROOT", ROOT / "template/.claude/scripts"))
sys.path[:0] = [str(PACK / "auto"), RESEARCH, str(PACK)]

with mock.patch.object(sys, "dont_write_bytecode", True):
    from corpus import Corpus
    import center, delivery, notes_auto, queue_store, ranking, repeat_review, sampler, task_audit


def nfd(text):
    return unicodedata.normalize("NFD", text)


class TurkishFormsTest(unittest.TestCase):
    def test_both_forms_of_a_text_give_the_same_result(self):
        for function, text in (
                (delivery._ruya3_words, "güncel çalışma özeti geçersiz kılındı değişti"),
                (notes_auto._terms, "güncel çalışma şeklinde önceki görev özeti"),
                (sampler._tr_lower, "İstanbul Şule Çağrı Öğle Ücret"),
                (sampler._normalize_paragraph, "Şule'nin özeti güçlü ölçüm içerir")):
            with self.subTest(function=function.__name__):
                self.assertNotEqual(nfd(text), text)
                self.assertEqual(function(nfd(text)), function(text))
        self.assertEqual(sampler._tr_lower(nfd("İstanbul Şule Çağrı Öğle")), "istanbul şule çağrı öğle")
        words = sampler._normalize_paragraph(nfd("Şule'nin özeti güçlü ölçüm içerir"))[1]
        self.assertLessEqual({"şule", "özeti", "güçlü", "ölçüm"}, set(words))
        self.assertEqual(notes_auto._terms(nfd("şekilde önceki şimdi")), set())  # stop words
        self.assertEqual(ranking._link_key(ranking.path_link("notlar/kasa-Şule Öğle#Başlık|etiket")),
                         ranking._link_key(nfd("notlar/kasa-Şule Öğle.md")))

    def test_an_overlapping_note_that_revokes_the_plan_is_recognised(self):
        line = "Eski sentetik plan geçersiz kılındı ve değişti."
        reasons = [center._overlap_reason({}, [("notes/ornek.md", ("## Plan", text, ""))], encoder=None)
                   for text in (line, nfd(line))]
        self.assertIn("geçersiz", reasons[0])
        self.assertIn("değişti", reasons[0])
        self.assertEqual(reasons[0], reasons[1])

    def test_a_proposal_conflicts_with_a_note_that_overrides_it(self):
        for name, terms, path, heading, line in (
                ("sentetik özeti", "sentetik proje özeti", "notes/kasa-Şule.md", "## Güncel Çalışma",
                 "Önceki sentetik özeti geçersiz kılındı ve değişti."),
                ("baska-etiket", "güncel raporları özeti", "notes/rapor.md", "## Güncel Raporlar",
                 "Güncel raporları geçersiz sayıyoruz.")):
            with self.subTest(name=name):
                item = {"target": "sentetik proje özeti", "action": "güncel raporları kontrol et", "names": [name],
                        "terms": list(delivery._ruya3_words(terms))}
                self.assertTrue(delivery._ruya3_conflict(item, path, [(nfd(heading), nfd(line), "")], sibling=False))

    def test_open_items_of_a_task_audit(self):
        for text in ("açık iş: rapor taslağını güncelle", nfd("açık iş: rapor taslağını güncelle")):
            item, = task_audit.inventory({"n1": text})
            self.assertEqual((item["source"], item["line"]), ("n1", 1))
        self.assertEqual(task_audit.inventory({"n1": nfd("- [x] açık iş: tamamlandı")}), [])


class QueueHoldTest(unittest.TestCase):
    """publish() replaces a card whose snapshot is out of date; a hold the user set must survive that."""

    def test_replacing_a_card_keeps_a_hold_until_its_due_time(self):
        for state, wait, expected in (("stale", 7200, "hold"), ("hold", 3600, "hold"), ("ready", 3600, "ready")):
            with self.subTest(state=state), tempfile.TemporaryDirectory(prefix="ruya-hold-") as tmp:
                due = time.time() + wait
                old, new = self.replace_card(Path(tmp).resolve(), state, due)
                self.assertEqual(old, "superseded")
                self.assertEqual(new, (expected, due if expected == "hold" else None))

    def replace_card(self, base, state, due):
        vault, home = base / "vault", base / "trial"
        vault.mkdir()
        home.mkdir()
        refs = {}
        for key, text in (("t", "Target evidence line."), ("s", "Support evidence line.")):
            (vault / (key + ".md")).write_text(text + "\n", encoding="utf-8")
            refs[key] = {"path": key + ".md", "start": 1, "end": 1, "text": text,
                         "source_hash": hashlib.sha256((vault / (key + ".md")).read_bytes()).hexdigest()}
        proposal = {"kind": "finding", "target_id": "t", "source_ids": ["s"], "counter_ids": [],
                    "target": "Hold preservation check", "reason": "Testing stale hold transition",
                    "action": "Keep the user hold until due time", "important": True}

        def publish(run, outdated=None):
            guard = mock.Mock(side_effect=lambda item, snap: snap != outdated)
            guard.inspect.return_value = {"reason": "fresh"}
            # The second time without the check for repeated proposals: publish() itself has to replace the card.
            relation = (lambda *args: (None, None)) if outdated else repeat_review.relation
            with mock.patch.object(queue_store, "_ruya3_guard", return_value=guard), \
                    mock.patch.object(queue_store, "_ruya3_policy", return_value=[None, None, None]), \
                    mock.patch.object(repeat_review, "relation", relation):
                result = queue_store.publish(db, vault, home, run, [proposal], refs, defer_display=True)
            self.assertEqual(result["published"], 1)
            return result["ids"][0]

        with closing(sqlite3.connect(home / "trial.db")) as db:
            db.execute("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            queue_store.init(db)
            now = time.time()
            meta = dict(version="0.3.0", mode="live", start=now - 60, end=now + 86400,
                        bind=[str(vault), str(base / "state")], synthetic_fixture=True)
            db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
            first = publish("run1")
            db.execute("UPDATE cards SET state=?, shown=NULL, due=? WHERE id=?", (state, due, first))
            db.commit()
            snapshot, = db.execute("SELECT snapshot FROM cards WHERE id=?", (first,)).fetchone()
            (vault / "other.md").write_text("Unrelated update.\n", encoding="utf-8")  # gives run2 its own snapshot
            second = publish("run2", outdated=snapshot)
            old, = db.execute("SELECT state FROM cards WHERE id=?", (first,)).fetchone()
            return old, db.execute("SELECT state, due FROM cards WHERE id=?", (second,)).fetchone()


class TestRuyaSurveyDottedTargets(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ruya-survey-dotted-"))).resolve()
        self.vault = self.base / "Vault"
        self.state = self.base / "State"
        self.vault.mkdir()
        self.state.mkdir()
        self.sqlite = self.state / "memory.sqlite3"
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            for table in ("records", "receipts"):
                db.execute(f"create table {table}(id text primary key, payload text)")
        self.corpus = Corpus(self.vault, self.state, self.base / "index.sqlite3", engine_root=ENGINE_ROOT)
        self.addCleanup(self.corpus.close)

    def _add(self, rel, content, visibility="internal"):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        payload = dict(source=rel, kind="note", visibility=visibility, source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("insert or replace into records values(?, ?)", (rel, json.dumps(payload)))

    def test_only_a_real_extension_matches_the_private_stem(self):
        links = (("26", "26.12", "other/26.12.md"), ("v1", "v1.2", "archive/v1.2.md"),
                 ("rapor", "rapor.pdf", "notes/rapor.md"))
        for stem, name, target in links:
            short = f"notes/{stem}.md"
            self._add(short, f"---\ntitle: {stem}\nvisibility: private\n---\nGizli.\n", "private")
            if target != short:
                self._add(target, f"---\ntitle: {name}\n---\nGenel.\n")
            self._add(f"notes/{stem}-link.md", f"---\ntitle: Özet\n---\nBkz [[{name}]].\n")
        self._add("notes/rapor-ozet.md", '---\ntitle: Rapor\nderived_from: ["[[v1.2]]"]\n---\nÖzet.\n')
        self.corpus.refresh()
        survey = self.corpus.remote_session()[5]
        for stem, name, target in links:
            source, line = f"notes/{stem}-link.md", f"Bkz [[{name}]]."
            with self.subTest(link=name):
                self.assertEqual(survey.targets(source, name), {target})
                self.assertEqual(survey.private_link(source, line), name == "rapor.pdf")
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path=?", ("notes/26-link.md",)).fetchone()
        self.assertEqual([row["path"] for row in self.corpus._link_targets(doc, "26.12")], ["other/26.12.md"])
        self.assertTrue(survey.allows([{"path": "notes/26-link.md", "start": 4, "end": 4}], "Bkz [[26.12]]."))
        self.assertTrue(survey.shareable("notes/rapor-ozet.md"))
        self.assertNotIn("notes/rapor-ozet.md", survey.private)
