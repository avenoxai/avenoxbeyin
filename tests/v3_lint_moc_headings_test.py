"""MOC never writes a note name it cannot link; lint parses a target's headings once per run."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_lint as linter

POSIX_ONLY = "Windows file names cannot hold <, >, | or a newline"


class MocUnlinkableNamesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "vault"
        (self.vault / "knowledge").mkdir(parents=True)
        (self.vault / "knowledge/Temel.md").write_text("# Temel\n", encoding="utf-8")

    def _write(self, relative, text="# Toplanti\n"):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _moc(self):
        return (self.vault / "knowledge/MOC.md").read_text(encoding="utf-8")

    def _assert_clean_block(self, result, unlinkable):
        text = self._moc()
        self.assertEqual(text.count(linter.MOC_START_MARKER), 1)
        self.assertEqual(text.count(linter.MOC_END_MARKER), 1)
        self.assertEqual(result["skipped"]["unlinkable"], unlinkable)
        # Every generated link names exactly the one ordinary note.
        links = [(link["file_target"], link["heading"]) for link in linter.extract_wikilinks(text)]
        self.assertEqual(links, [("knowledge/Temel.md", None)])
        self.assertEqual(result["indexed_notes_count"], 1)

    @unittest.skipIf(os.name == "nt", POSIX_ONLY)
    def test_marker_in_note_name_does_not_wedge_later_runs(self):
        # No heading: the title falls back to the file name, which carries the marker too.
        self._write("knowledge/x <!-- beyin-moc:end -->.md", "duz metin\n")
        self._write("knowledge/y <!-- beyin-moc:start -->.md")
        first = linter.manage(self.vault, "moc")
        self.assertEqual(first["status"], "created")
        self._assert_clean_block(first, 2)
        second = linter.manage(self.vault, "moc")
        self.assertEqual(second["status"], "unchanged")
        self._assert_clean_block(second, 2)

    @unittest.skipIf(os.name == "nt", POSIX_ONLY)
    def test_marker_in_folder_name_never_reaches_a_category_heading(self):
        self._write("knowledge/<!-- beyin-moc:end -->/a.md")
        self._write("knowledge/satir\n# Enjekte/b.md")
        first = linter.manage(self.vault, "moc")
        self._assert_clean_block(first, 2)
        self.assertNotIn("Enjekte", self._moc())
        self._assert_clean_block(linter.manage(self.vault, "moc"), 2)

    def test_wikilink_delimiters_in_note_names_are_skipped(self):
        names = ["a]]b.md", "c[[d.md", "C# notlari.md", "blok ^ref.md"]
        if os.name != "nt":
            names += ["e|f.md", "g\nh.md", "i\rj.md", "k\u2028l.md"]
        for name in names:
            self._write(f"knowledge/{name}")
        result = linter.manage(self.vault, "moc")
        self._assert_clean_block(result, len(names))
        # No line break of any kind entered the file from a name.
        self.assertEqual(self._moc().splitlines(), self._moc().rstrip("\n").split("\n"))
        self._assert_clean_block(linter.manage(self.vault, "moc"), len(names))

    def test_ordinary_names_are_still_listed(self):
        names = ["İş planı (v1.2).md", "Toplantı - 2026, Ara.md", "👨‍💻 kod notu.md", "a & b + c.md"]
        for name in names:
            self._write(f"knowledge/alt klasör/{name}", "metin\n")
        result = linter.manage(self.vault, "moc")
        self.assertEqual(result["skipped"]["unlinkable"], 0)
        self.assertEqual(result["indexed_notes_count"], len(names) + 1)
        targets = {link["file_target"] for link in linter.extract_wikilinks(self._moc())}
        self.assertEqual(targets, {"knowledge/Temel.md", *(f"knowledge/alt klasör/{n}" for n in names)})

    def test_looping_note_link_does_not_stop_the_moc(self):
        loop = self.vault / "knowledge/dongu.md"
        try:
            os.symlink("dongu.md", loop)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        result = linter.manage(self.vault, "moc")
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["indexed_notes_count"], 1)
        self.assertNotIn("dongu", self._moc())


class LintHeadingCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / "vault"
        (self.vault / "knowledge").mkdir(parents=True)

    def test_each_target_is_parsed_once_per_run(self):
        knowledge = self.vault / "knowledge"
        (knowledge / "big.md").write_text("# Giris\n## Kurulum Kılavuzu\n" + "metin satiri\n" * 200,
                                          encoding="utf-8")
        (knowledge / "small.md").write_text("# Tek\n", encoding="utf-8")
        links = ("[[big#Giris]] " * 300 + "[[big#Yok]] " * 3
                 + "[k](big.md#kurulum-kılavuzu) " * 300 + "[y](big.md#yok-boyle) " * 2
                 + "[[small#Tek]] " * 50 + "[[small#Eksik]]")
        (knowledge / "a.md").write_text(links + "\n", encoding="utf-8")
        calls = {"headings": 0, "anchors": 0}
        real_headings, real_anchors = linter._headings, linter._heading_anchors

        def headings(text):
            calls["headings"] += 1
            return real_headings(text)

        def anchors(text):
            calls["anchors"] += 1
            return real_anchors(text)

        with patch.object(linter, "_headings", headings), patch.object(linter, "_heading_anchors", anchors):
            result = linter.manage(self.vault, "lint")
        self.assertEqual(calls, {"headings": 2, "anchors": 1})
        broken = sorted(link["target"] for link in result["broken_links"])
        self.assertEqual(broken, ["big", "big", "big", "big.md", "big.md", "small"])
        self.assertEqual(result["broken_links_count"], 6)

    def test_unreadable_target_is_cached_as_missing(self):
        knowledge = self.vault / "knowledge"
        (knowledge / "big.md").write_text("# Giris\n", encoding="utf-8")
        (knowledge / "a.md").write_text("[[big]]\n", encoding="utf-8")
        reads = {"source": 0, "heading": 0}
        real_read = Path.read_text

        def read_text(path, *args, **kwargs):
            if path.name == "big.md":
                # The source read succeeds; every read made for a heading lookup fails. The two are told
                # apart by their caller, not by their order: which note the scan reaches first follows the
                # directory listing, and that differs between file systems (sorted on NTFS, hashed on ext4).
                if sys._getframe(1).f_code.co_name == "has_heading":
                    reads["heading"] += 1
                    raise OSError("gone")
                reads["source"] += 1
            return real_read(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            self.assertEqual(linter.manage(self.vault, "lint")["broken_links_count"], 0)
            self.assertEqual(reads, {"source": 1, "heading": 0})
            reads["source"] = 0
            (knowledge / "a.md").write_text("[[big#Giris]] " * 20 + "\n", encoding="utf-8")
            result = linter.manage(self.vault, "lint")
        self.assertEqual(result["broken_links_count"], 20)
        self.assertEqual(reads, {"source": 1, "heading": 1})  # twenty links, one failed lookup


if __name__ == "__main__":
    unittest.main()
