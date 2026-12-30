"""Explicit relative Markdown paths in the local ranking lane."""
from contextlib import closing

import ranking
from corpus import Corpus
from test_corpus import ENGINE, VaultFixture


class RelativeLinks(VaultFixture):
    def setUp(self):
        super().setUp()
        self.corpus = self.enterContext(closing(
            Corpus(self.vault, self.state, self.base / "index.sqlite3", engine_root=ENGINE)
        ))

    def linked_paths(self, source):
        chunks = {chunk.id: chunk.path for chunk in self.corpus.chunks()}
        focus = [ident for ident, path in chunks.items() if path == source]
        lanes = ranking._local(self.corpus, None, focus, ())[1]
        self.assertTrue(lanes)
        return {chunks[ident] for lane in lanes.values() for ident in lane["links"]}

    def test_sibling_file_takes_precedence_over_distant_namesakes(self):
        self.note("Sera/Odak.md", "# Odak\n\nGüncel [plan](Plan.md#ilk) burada.")
        for folder in ("Sera", "Bostan"):
            self.note(f"{folder}/Plan.md", "# Takvim\n\nSulama sabah yapılacak.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Sera/Odak.md"), {"Sera/Plan.md"})
        self.assertEqual(self.linked_paths("Sera/Plan.md"), {"Sera/Odak.md"})
        self.assertEqual(self.linked_paths("Bostan/Plan.md"), set())

    def test_a_filename_wins_over_another_notes_title_in_both_directions(self):
        self.note("Sera/Odak.md", "# Odak\n\nTakvim için [[Plan]] bağlantısını izle.")
        self.note("Bostan/Plan.md", "# Takvim\n\nSulama sabah yapılacak.")
        self.note("Arsiv/Baska.md", "# Plan\n\nİlkbaharda eski planı gözden geçir.")
        self.corpus.refresh()
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path='Sera/Odak.md'").fetchone()
        self.assertEqual([row["path"] for row in self.corpus._link_targets(doc, "Plan")], ["Bostan/Plan.md"])
        self.assertEqual(self.linked_paths("Sera/Odak.md"), {"Bostan/Plan.md"})
        self.assertEqual(self.linked_paths("Bostan/Plan.md"), {"Sera/Odak.md"})
        self.assertEqual(self.linked_paths("Arsiv/Baska.md"), set())

    def test_a_title_still_resolves_without_a_matching_file(self):
        self.note("Sera/Odak.md", "# Odak\n\nTakvim için [[Plan]] bağlantısını izle.")
        self.note("Bostan/Not.md", "# Plan\n\nSulama sabah yapılacak.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Sera/Odak.md"), {"Bostan/Not.md"})

    def test_explicit_relative_paths_disambiguate_both_directions(self):
        self.note("Sera/Gun/Odak.md", "# Odak\n\n[plan](../Yeni%20Plan.md#ilk) ve [saat](./Saat.md)")
        for folder in ("Sera", "Bostan"):
            self.note(f"{folder}/Yeni Plan.md", "# Takvim\n\nSulama sabah yapılacak.")
            self.note(f"{folder}/Gun/Saat.md", "# Saatler\n\nKontrol saati belirlendi.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Sera/Gun/Odak.md"), {"Sera/Yeni Plan.md", "Sera/Gun/Saat.md"})
        self.assertEqual(self.linked_paths("Sera/Yeni Plan.md"), {"Sera/Gun/Odak.md"})
        self.assertEqual(self.linked_paths("Bostan/Yeni Plan.md"), set())

    def test_exact_folder_beats_a_suffix_but_two_exact_paths_stay_ambiguous(self):
        self.note("Sera/Odak.md", "# Odak\n\n[[Program/Saat]] ve [[Program/Plan]] kayıtları.")
        for path in ("Program/Saat", "Arsiv/Program/Saat", "Program/Plan", "Sera/Program/Plan"):
            self.note(path + ".md", "# Kayıt\n\nProgram güncellendi.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Sera/Odak.md"), {"Program/Saat.md"})

    def test_missing_relative_target_does_not_fall_back_to_a_distant_basename(self):
        self.note("Sera/Gun/Odak.md", "# Odak\n\nTakvim kaydı.\n\n[plan](../Plan.md)")
        self.note("Bostan/Plan.md", "# Program\n\nSulama akşam yapılacak.")
        self.corpus.refresh()
        self.assertEqual(self.linked_paths("Bostan/Plan.md"), set())
