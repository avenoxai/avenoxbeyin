"""The Threads step of a session checkpoint: where a next step lands, what a retry repeats and what stays the user's."""
import hashlib
import json
from pathlib import Path
import re
import runpy
import shutil
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_checkpoint as checkpoint
from beyin_v3_checkpoint import run_checkpoint
from beyin_v3_companion import STARTERS, companion_chars, context, excerpt
from beyin_v3_compact import LINE, blocks, plan
from beyin_v3_sync import SyncEngine

SEP = "\u2028"  # str.splitlines() breaks here, Markdown and the opening do not
HEAD = "# Threads\n\n## Active Threads\n"
OPEN_AND_CLOSED = HEAD + "### Açık konu\n- açık adım\n\n## Closed Threads\n### Eski iş\n- Bitti.\n"
STARTER_ACTIVE, STARTER_CLOSED, STARTER_TAIL = STARTERS["Threads.md"].partition("## Closed Threads")
PLACEHOLDER = STARTER_ACTIVE.rstrip().splitlines()[-1]


def step(heading, next_step="Sonraki adımı bitir"):
    return {"heading": heading, "next_step": next_step}


def change(old, new):
    return {"old": old, "new": new}


def visible(text):
    """The note without the marks that let a retry be recognized."""
    return "".join(line for line in text.splitlines(keepends=True)
                   if not line.startswith("<!-- beyin-checkpoint-thread:"))


class CheckpointThreadsTest(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.test_dir, ignore_errors=True)
        self.vault = Path(self.test_dir) / "vault"
        self.state = Path(self.test_dir) / "state"
        self.state.mkdir()
        self.comp = self.vault / "🔮 850-Companion"
        self.comp.mkdir(parents=True)
        (self.comp / "Last-Session.md").write_text(
            "# Last-Session\n\n## 2026-11-01 10:00 · eski · 12345678\nEski kart\n", encoding="utf-8")
        self.threads = self.comp / "Threads.md"
        self.put("# Threads\n\n### Aktif İşler\n- eski görev\n")
        self.sync = SyncEngine(self.vault, self.state)
        self.sync.sync()

    def put(self, text, newline="\n"):
        self.threads.write_bytes(text.replace("\n", newline).encode("utf-8"))

    def text(self):
        return self.threads.read_bytes().decode("utf-8")

    def archive(self, month):
        return (self.comp / "Arşiv" / f"Threads-{month}.md").read_text(encoding="utf-8")

    def save(self, *items, session="s", dry_run=False, **request):
        return run_checkpoint(self.sync, self.vault, self.state, {"threads": list(items), **request},
                              session=session, dry_run=dry_run)

    def written(self, initial, *items, newline="\n"):
        """The note after these steps, or after one step in a new topic."""
        self.put(initial, newline)
        result = self.save(*items or [step("Deneme konusu")])
        self.assertEqual(result["steps"]["threads"], "written")
        return self.text()

    def human(self, result):
        with patch.object(sys, "dont_write_bytecode", True):
            entry = runpy.run_path(str(ROOT / "scripts/beyin_entry.py"))
        return entry["human_result"](result, "checkpoint")

    # Code blocks around the topic

    def test_a_step_is_not_written_into_a_code_block_that_threads_never_closes(self):
        initial = "# Threads\n\n### Sera\n- eski adım\n\n### Hata\n```\nTraceback\n\n### Fatura\n- KDV\n"
        self.put(initial)
        for heading in ("Fatura", "Hata", "Yeni konu"):
            for dry_run in (False, True):
                with self.subTest(heading=heading, dry_run=dry_run):
                    result = self.save(step(heading), dry_run=dry_run)["steps"]["threads"]
                    self.assertEqual(result["status"], "needs_attention")
                    self.assertIn("never closed (```)", result["message"])
                    self.assertEqual(self.text(), initial)
        self.assertEqual(self.save(step("Sera"))["steps"]["threads"], "written")  # the block is below this topic
        result = self.save(change("Traceback\n", "Traceback\n```\n"), step("Fatura", "Fatura adımı"))
        self.assertEqual(result["steps"]["threads"], "written")
        self.assertEqual(self.text().count("### Fatura"), 1)
        self.assertIn("### Fatura\n- KDV\n- Fatura adımı\n", self.text())

    def test_a_closed_block_on_the_line_of_a_list_item_or_below_a_bom_takes_no_step_away(self):
        topic = "### Fatura\n- eski adım\n"
        for name, text in (
                ("bullet", topic + "- ```sh\n  npm test\n  ```\n- bir adım daha\n"),
                ("number", topic + "1. ```sh\n   npm test\n   ```\n"),
                ("tab", topic + "-\t~~~\n\tnpm test\n\t~~~\n"),
                ("nested", topic + "- a\n  - ```sh\n    npm test\n    ```\n"),
                ("ends with its item", topic + "- ```sh\n  npm test\n"),
                ("example inside another block", topic + "  ~~~markdown\n- ```sh\n  ~~~\n"),
                ("ended above", "### Sera\n- ```sh\n  npm test\n\n" + topic),
                ("byte order mark", "\ufeff```\nörnek\n```\n" + topic)):
            for newline in ("\n", "\r\n"):
                with self.subTest(name, newline=newline):
                    self.written(text, step("Fatura", "KDV'yi yatır"), newline=newline)
                    self.assertEqual(self.save(step("Fatura", "Dekontu sakla"))["steps"]["threads"], "written")
                    saved = self.text()
                    self.assertEqual(saved.count("### Fatura"), 1)
                    self.assertTrue(saved.endswith(f"- KDV'yi yatır{newline}- Dekontu sakla{newline}"), saved)

    def test_a_step_finds_its_topic_around_a_block_on_the_line_of_a_list_item(self):
        closed = "# Threads\n\n### Kurulum\n- ```sh\n  npm test\n  ```\n\n### Fatura\n- KDV\n"
        indented_less = ("# Threads\n\n### Kurulum\n1. ```sh\n  pip install x\n  ```\n\n"
                         "### Tez\n- ```sh\nmake tez\n```\n\n### Bütçe\nbekliyor\n")
        for text, headings in ((closed, ("Fatura", "Kurulum", "Yeni konu")),
                               (indented_less, ("Kurulum", "Tez", "Bütçe"))):
            for heading in headings:
                with self.subTest(text=text, heading=heading):
                    self.written(text, step(heading, "ilk adım"))
                    self.assertEqual(self.save(step(heading, "ikinci adım"))["steps"]["threads"], "written")
                    saved = self.text()
                    self.assertEqual(saved.count(f"### {heading}\n"), 1)
                    topic = saved.partition(f"### {heading}\n")[2].partition("###")[0]
                    self.assertIn("- ilk adım\n- ikinci adım\n", topic)

    # A new topic

    def test_a_new_thread_goes_above_the_closed_section(self):
        for closed in ("## Closed Threads", "## Kapanan konular", "## Kapalı konular"):
            for newline in ("\n", "\r\n"):
                with self.subTest(closed=closed, newline=newline):
                    initial = STARTERS["Threads.md"].replace("## Closed Threads", closed)
                    written = self.written(initial, newline=newline)
                    self.assertEqual(written.count("\n"), written.count(newline))
                    self.assertIn(f"\n\n### Deneme konusu\n- Sonraki adımı bitir\n\n{closed}\n",
                                  written.replace(newline, "\n"))
                    self.assertIn("- Sonraki adımı bitir", excerpt("Threads.md", written))

    def test_new_thread_appends_without_closed_section(self):
        # The starter sentence was the active section's whole body.
        self.assertEqual(self.written(STARTER_ACTIVE).split("\n", 2)[2],
                         "\n## Active Threads\n\n### Deneme konusu\n- Sonraki adımı bitir\n")
        preamble = "---\nvisibility: internal\n---\n"
        patched = self.written(preamble + STARTER_ACTIVE,
                               change("visibility: internal", "temporary intermediate text"), step("Deneme konusu"),
                               change("temporary intermediate text", "visibility: internal"))
        self.assertTrue(patched.startswith(preamble))
        self.assertTrue(patched.endswith("### Deneme konusu\n- Sonraki adımı bitir\n"))

    def test_new_thread_with_archive_above_active_section(self):
        initial = "# Threads\n## Closed Threads\nEski adım\n## Active Threads\n"
        written = self.written(initial)
        self.assertIn("- Sonraki adımı bitir", excerpt("Threads.md", written))
        self.assertLess(written.index("## Active Threads"), written.index("### Deneme konusu"))
        # The starter sentence is the whole active section here too, so it goes.
        written = self.written(initial + "Henüz açık bir konu kaydedilmedi.\n")
        self.assertTrue(written.endswith("## Active Threads\n\n### Deneme konusu\n- Sonraki adımı bitir\n"))
        self.assertIn("## Closed Threads\nEski adım\n", written)

    def test_new_thread_preserves_fenced_example(self):
        # A fenced example is the user's text: its starter sentence stays and its heading is
        # no section boundary, for the writer and for the opening alike.
        example = "```text\nHenüz açık bir konu kaydedilmedi.\n## Closed Threads\n```\n"
        written = self.written("# Threads\n## Active Threads\n" + example + "\n## Closed Threads\nEski adım\n")
        self.assertIn(example, written)
        self.assertLess(written.index(example) + len(example), written.index("### Deneme konusu"))
        self.assertLess(written.index("### Deneme konusu"), written.index("\n## Closed Threads\nEski adım"))
        opening = excerpt("Threads.md", written)
        self.assertIn("- Sonraki adımı bitir", opening)
        self.assertNotIn("Eski adım", opening)

    def test_checkpoint_and_excerpt_agree_on_first_closed_heading(self):
        preamble = "---\n## Closed is a frontmatter comment\n---\n"
        for candidate in ("## Closed Threads", "## cLoSeD-history", "## KAPANAN", "## KAPALI",
                          "### Closed Threads", " ## Closed Threads", "##  Closed Threads",
                          "## Reopened", "## Geçmiş"):
            with self.subTest(candidate=candidate):
                initial = f"{preamble}{HEAD}Açık işler\n\n{candidate}\nBölüm içeriği\n\n## Closed\nArşiv içeriği\n"
                expected_boundary = candidate if candidate not in excerpt("Threads.md", initial) else "## Closed"
                written = self.written(initial)
                self.assertTrue(written.startswith(preamble))
                lines = written.splitlines()
                self.assertEqual(lines[lines.index("### Deneme konusu") + 3], expected_boundary)

    def test_first_thread_removes_only_the_active_starter_placeholder(self):
        added = "\n\n### Deneme konusu\n- Sonraki adımı bitir\n\n"
        rest = STARTER_CLOSED + STARTER_TAIL
        spaced = STARTER_ACTIVE.replace(PLACEHOLDER, "  " + PLACEHOLDER + "  ") + rest + PLACEHOLDER + "\n"
        self.assertEqual(self.written(spaced).split("\n", 2)[2],
                         "\n## Active Threads" + added + rest + PLACEHOLDER + "\n")
        sentence = "  " + PLACEHOLDER + " Bu haftaki not.  "
        own_words = STARTER_ACTIVE.replace(PLACEHOLDER, sentence) + "\n \t\n" + rest
        self.assertEqual(self.written(own_words).split("\n", 2)[2], "\n## Active Threads\n" + sentence + added + rest)

    def test_threads_can_create_missing_note(self):
        self.threads.unlink()
        self.assertEqual(self.save(step("Müşteri Arşivi", "İlk iş"))["steps"]["threads"], "written")
        self.assertIn("### Müşteri Arşivi\n- İlk iş\n", self.text())

    # An existing topic

    def test_threads_matches_exact_headings_and_applies_a_batch(self):
        initial = "# Threads\r\n\r\n### Müşteri Arşivi Eski\r\n- Eski\r\n"
        batch = step("Müşteri Arşivi", "İlk iş"), step("Müşteri Arşivi", "Ilık"), change("- Ilık", "- ılık")
        written = self.written(initial, *batch)
        self.assertTrue(visible(written).startswith(initial))
        self.assertIn("### Müşteri Arşivi\r\n- İlk iş\r\n", written)
        self.assertEqual(written.count("- ılık\r\n"), 1)
        self.assertNotIn("\n", written.replace("\r\n", ""))
        self.assertEqual(self.save(*batch)["steps"]["threads"], "unchanged")
        self.assertEqual(self.text(), written)

    def test_existing_active_thread_updates_in_place(self):
        active = HEAD + "\n### Aktif İşler\n- eski görev\n"
        closed = "\n## Closed Threads\n\n### Eski İş\n- tamamlandı\n"
        self.put(active + closed)
        self.save(step("Aktif İşler", "yeni adım"), session="thread-section")
        mark = ("<!-- beyin-checkpoint-thread:"
                "30c12bffb4a0c8c7a3dc0dfacf9702121ce184b6f91171adcda2d205b9706f1b -->\n")
        self.assertEqual(self.text(), "# Threads\n" + mark
                         + (active + "- yeni adım\n" + closed).removeprefix("# Threads\n"))

    def test_next_step_outside_opening_section_is_refused(self):
        # The opening shows only the active section, so a step below a closed heading would never be seen.
        layouts = [OPEN_AND_CLOSED.replace("## Closed Threads", closed) for closed in
                   ("## Closed Threads", "## Kapalı konular", "## Kapanan")]
        layouts.append("# Threads\n## Closed Threads\n### Eski iş\n- Bitti.\n## Active Threads\n### Açık\n")
        # A BOM right before the active heading must not hide that heading.
        layouts.append("\ufeff## Active Threads\n### Açık\n- a\n\n## Closed Threads\n### Eski iş\n- b\n")
        for initial in layouts:
            self.put(initial)
            for dry_run in (True, False):
                with self.subTest(initial=initial, dry_run=dry_run):
                    result = self.save(step("Eski iş", "Kapalı konuya adım"), dry_run=dry_run)
                    self.assertEqual(result["steps"]["threads"]["status"], "needs_attention")
                    self.assertIn("Eski iş", result["steps"]["threads"]["message"])
                    if not dry_run:
                        self.assertNotEqual(result["status"], "succeeded")
                    self.assertEqual(self.text(), initial)

    def test_batch_with_hidden_heading_writes_no_threads_step(self):
        self.put(OPEN_AND_CLOSED)
        result = self.save(step("Açık konu"), step("Eski iş"))["steps"]["threads"]
        self.assertEqual(self.text(), OPEN_AND_CLOSED)
        self.assertEqual(result["status"], "needs_attention")
        self.assertIn("no Threads step of this request was written", result["message"])

    def test_active_heading_below_frontmatter_is_written(self):
        # The section bounds are body offsets; a long frontmatter must not shift the heading past the closed one.
        frontmatter = ("---\ntitle: Konular\ndescription: " + "Açık işler, kapanmış işler ve sıradaki adımlar; " * 6
                       + "\n---\n")
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                written = self.written(frontmatter + OPEN_AND_CLOSED, step("Açık konu", "Önbellek şemasını güncelle"),
                                       newline=newline)
                self.assertIn(f"- açık adım{newline}- Önbellek şemasını güncelle{newline}", written)
                self.assertIn("- Önbellek şemasını güncelle", excerpt("Threads.md", written))

    def test_next_step_without_active_heading_still_written(self):
        # Without an active heading the opening shows the whole file, closed part included.
        written = self.written(OPEN_AND_CLOSED.replace("## Active Threads\n", ""), step("Eski iş", "yeni adım"))
        self.assertIn("- yeni adım", excerpt("Threads.md", written))

    def test_a_heading_matches_in_the_other_unicode_form(self):
        nfc = "Türkçe işler"
        nfd = unicodedata.normalize("NFD", nfc)
        self.assertNotEqual(nfc, nfd)
        content = f"{HEAD}\n### {nfd}\n- İlk adım\n"
        updated, replayed, _ = checkpoint._prepare_threads(content, [step(nfc, "İkinci adım")], "s")
        self.assertFalse(replayed)
        self.assertIn(f"### {nfd}\n- İlk adım\n- İkinci adım\n", updated)
        self.assertEqual(unicodedata.normalize("NFC", updated).count(f"### {nfc}\n"), 1)
        topic, = checkpoint._changed_topics(content, [step(nfc, "İkinci adım")])
        self.assertIn(nfd, topic)

    def test_a_topic_the_old_release_split_in_two_still_takes_steps(self):
        heading = "Şirket"
        nfd = unicodedata.normalize("NFD", heading)
        steps = [step(heading, "sonraki"), step("Başka", "ayrı")]
        for closed in ("", "## Kapanan Konular\n\n"):
            with self.subTest(closed=bool(closed)):
                content = f"# Threads\n\n## Aktif Konular\n\n### {heading}\n- yeni\n\n{closed}### {nfd}\n- eski\n"
                updated, _, _ = checkpoint._prepare_threads(content, steps, "s")
                self.assertIn(f"### {heading}\n- yeni\n- sonraki\n", updated)
                self.assertIn(f"### {nfd}\n- eski\n", updated)
                self.assertIn("### Başka\n- ayrı\n", updated)
                self.assertIn("- yeni", checkpoint._changed_topics(content, steps)[0])
        # An exact closed topic is not opened by its other spelling.
        content = f"# Threads\n\n## Aktif Konular\n\n### {nfd}\n- a\n\n## Kapanan Konular\n\n### {heading}\n- b\n"
        with self.assertRaises(checkpoint.HiddenThread):
            checkpoint._prepare_threads(content, [step(heading)], "s")

    def test_a_pseudo_heading_after_a_line_separator_is_no_heading(self):
        text = self.written(f"{HEAD}### Konu\n- eski adım{SEP}## Closed Threads kuyruk\n\n"
                            "### USERTOPIC\n**Durum:** sürüyor.\n\n## Closed Threads\n", step("Konu", "yeni adım"))
        self.assertIn(f"- eski adım{SEP}## Closed Threads kuyruk\n- yeni adım\n", text)
        self.assertEqual([line for line in text.split("\n") if line.startswith("## Closed")], ["## Closed Threads"])
        self.assertIn("USERTOPIC", excerpt("Threads.md", text))
        text = self.written(f"{HEAD}### Diğer\n- not{SEP}### Konu\n\n### Sonraki\n- iş\n\n## Closed Threads\n",
                            step("Konu", "yeni adım"))
        self.assertIn(f"- not{SEP}### Konu\n\n### Sonraki\n", text, "the pseudo line stays whole")
        self.assertIn("\n### Konu\n- yeni adım\n", text)

    # A topic with dated updates

    # Dated updates as a list, as paragraphs, as paragraphs whose date is not first, and as dated headings.
    _UPDATE_STYLES = {
        "list": "- 2026-12-{day:02d}: GUNCELLEME_{day:02d} {text}\n",
        "paragraph": "2026-12-{day:02d}: GUNCELLEME_{day:02d} {text}\n",
        "late date": "\nDurum 2026-12-{day:02d}, GUNCELLEME_{day:02d} {text}\n",
        "heading": "#### 2026-12-{day:02d}\nGUNCELLEME_{day:02d} {text}\n",
    }

    def _dated_topic(self, days, style="list", top="**Durum:** sürüyor\n", newline="\n", repeat=12):
        updates = "".join(self._UPDATE_STYLES[style].format(day=day, text="Ayrıntı cümlesi burada duruyor. " * repeat)
                          for day in days)
        text = f"# Threads\n\n## Active Threads\n### Fatura\n{top}{updates}\n## Closed Threads\n"
        return text.replace("\n", newline)

    def test_next_step_in_newest_first_topic_stays_live_when_the_topic_is_archived(self):
        request = [step("Fatura", "SONRAKI_ADIM KDV testini yaz.")]
        fence = "```\n- 2026-01-01: CITTEKI_ORNEK\n- 2026-01-02: örnek\n```\n"
        cases = [(style, top, newline) for style in self._UPDATE_STYLES
                 for top in ("**Durum:** sürüyor\n", "", "\n", fence) for newline in ("\n", "\r\n")]
        for number, (style, top, newline) in enumerate(cases):
            with self.subTest(style=style, top=top, newline=newline):
                shutil.rmtree(self.comp / "Arşiv", ignore_errors=True)
                self.put(self._dated_topic(range(24, 0, -1), style, top, newline))
                session, now = f"yeni-ustte-{number}", "2026-12-24T10:00:00"
                result = self.save(*request, session=session, now=now)
                self.assertEqual(result["steps"], {"threads": "written", "compact": "compacted"})
                live, archive = self.text(), self.archive("2026-12")
                self.assertIn("SONRAKI_ADIM", excerpt("Threads.md", live), "the step left the active section")
                self.assertNotIn("SONRAKI_ADIM", archive)
                self.assertNotIn("CITTEKI_ORNEK", archive)
                self.assertIn("GUNCELLEME_24", live)
                self.assertIn("GUNCELLEME_01", archive)
                self.assertLess(live.index("SONRAKI_ADIM"), live.index("GUNCELLEME_24"))
                if top == fence:
                    self.assertLess(live.index("örnek"), live.index("SONRAKI_ADIM"))
                self.assertEqual(live.count("\n"), live.count(newline))
                self.assertIn("SONRAKI_ADIM", context(self.sync.store, 12000, session, "claude"))
                for again in (session, session + "-b"):
                    retry = self.save(*request, session=again, now=now)
                    self.assertEqual(retry["steps"], {"threads": "unchanged", "compact": "skipped_within_limit"})
                    self.assertEqual(self.text(), live)

    def test_next_step_stays_live_when_a_newer_update_brings_its_own_next_step_field(self):
        # The topic's only field below the updates is live; with a second one it belongs to the oldest update.
        initial = self._dated_topic((24, 23, 22)).replace("\n\n## Closed", "\n\n**Sonraki adım:** ESKI\n\n## Closed")
        self.assertIn("ESKI", initial)
        written = self.written(initial, step("Fatura"))
        later = written.replace("- 2026-12-24:", "2026-12-25: yeni\n\n**Sonraki adım:** YENI\n\n- 2026-12-24:", 1)
        result = plan(later, "Threads.md", 1000, "Arşivlenen metin: `x`")
        self.assertIn("**Sonraki adım:** ESKI", result["archive"])
        self.assertIn("- Sonraki adımı bitir\n", result["live"])

    def test_next_step_above_a_dated_paragraph_leaves_that_update_its_own_entry(self):
        for style, top in [(style, top) for style in self._UPDATE_STYLES for top in ("**Durum:** sürüyor\n", "")]:
            with self.subTest(style=style, top=top):
                initial = self._dated_topic((24, 23, 22), style, top, repeat=1)
                for text in (initial, self.written(initial, step("Fatura"))):
                    dates = [block["key"][0] for block in blocks(LINE.findall(text), "Threads.md")
                             if block["kind"] == "entry"]
                    self.assertEqual(dates, ["2026-12-24", "2026-12-23", "2026-12-22"])

    def test_next_step_goes_above_the_structure_that_holds_the_newest_update(self):
        updates = ("2026-12-24: yeni", "2026-12-23: orta", "2026-12-22: eski")
        listed = "".join(f"- {text}\n" for text in updates)
        structures = {
            "callout": "> [!note] Güncellemeler\n" + "".join(f"> {text}\n" for text in updates),
            "nested list": "- Güncellemeler\n\n" + "\n".join(f"  - {text}\n" for text in updates),
            "comment": "<!--\n" + listed + "-->\n",
            "details": "<details>\n<summary>Geçmiş</summary>\n\n" + listed + "</details>\n",
        }
        for name, structure in structures.items():
            for top in ("**Durum:** sürüyor\n\n", ""):
                for newline in ("\n", "\r\n"):
                    with self.subTest(structure=name, top=top, newline=newline):
                        live = self.written(HEAD + "### Fatura\n" + top + structure + "\n## Closed Threads\n",
                                            step("Fatura", "Birinci"), step("Fatura", "İkinci"), newline=newline)
                        live = live.replace("\r\n", "\n")
                        self.assertIn(structure, live)
                        self.assertLess(live.index("- Birinci\n"), live.index("- İkinci\n"))
                        self.assertLess(live.index("- İkinci\n"), live.index(structure))

    def test_next_step_never_lands_inside_the_block_above_the_newest_update(self):
        updates = "- 2026-12-24: yeni\n- 2026-12-23: eski\n"
        indented = "\n  - 2026-12-24: yeni\n\n  - 2026-12-23: eski\n"
        cases = {
            "comment mark in a fence": ("```html\n<!-- başlık\n```\n", updates),
            "details mark in a fence": ("~~~html\n<details>\n~~~\n", updates),
            "fence above indented updates": ("```\nkod\n```\n", indented),
            "table above indented updates": ("| A | B |\n|---|---|\n| 1 | 2 |\n", indented),
        }
        for name, (above, below) in cases.items():
            for newline in ("\n", "\r\n"):
                with self.subTest(case=name, newline=newline):
                    written = self.written(HEAD + "### Fatura\n" + above + below + "\n## Closed Threads\n",
                                           step("Fatura"), newline=newline).replace("\r\n", "\n")
                    self.assertIn(above + "- Sonraki adımı bitir\n", written)
                    self.assertIn(below, written)

    def test_steps_of_one_call_keep_their_order_above_the_newest_update(self):
        # The first step's own date must not make it look like the newest update.
        steps = ["2026-12-25 öncesi hazırla", "Gönder", "Yanıtı bekle"]
        for top in ("", "**Durum:** sürüyor\n"):
            for newline in ("\n", "\r\n"):
                with self.subTest(top=top, newline=newline):
                    initial = self._dated_topic((24, 23), top=top, repeat=1)
                    written = self.written(initial, *(step("Fatura", text) for text in steps), newline=newline)
                    self.assertIn(f"### Fatura\n{top}" + "".join(f"- {text}\n" for text in steps) + "- 2026-12-24:",
                                  written.replace("\r\n", "\n"))

    def test_next_step_stays_below_a_heading_with_an_open_html_mark(self):
        for heading in ("Fatura <!-- not", "Fatura <details"):
            with self.subTest(heading=heading):
                initial = self._dated_topic((24, 23), repeat=1).replace("### Fatura", "### " + heading)
                written = self.written(initial, step(heading))
                self.assertEqual(written.count("### " + heading), 1)
                self.assertLess(written.index("### " + heading), written.index("- Sonraki adımı bitir"))
                self.assertLess(written.index("- Sonraki adımı bitir"), written.index("- 2026-12-24"))

    def test_next_step_still_ends_a_topic_whose_end_is_not_an_older_update(self):
        fence = "```\n- 2026-12-24: örnek\n- 2026-12-01: örnek\n```\n"
        topics = {
            "newest last": self._dated_topic((22, 23, 24), repeat=1),
            "one update": self._dated_topic((24,), repeat=1),
            "equal dates": self._dated_topic((24, 24), repeat=1),
            "undated": self._dated_topic((), repeat=1),
            "fenced dates only": self._dated_topic((), top=fence),
            "fenced dates above newest last": self._dated_topic((23, 24), top=fence, repeat=1),
            "undated heading after newest first": self._dated_topic((24, 23), repeat=1).replace(
                "\n\n## Closed", "\n#### Notlar\n- serbest not\n\n## Closed"),
        }
        for name, initial in topics.items():
            for newline in ("\n", "\r\n"):
                with self.subTest(topic=name, newline=newline):
                    written = self.written(initial, step("Fatura"), newline=newline)
                    self.assertEqual(visible(written), initial.replace(
                        "\n\n## Closed", "\n- Sonraki adımı bitir\n\n## Closed").replace("\n", newline))

    # The same request again

    def test_retry_repairs_threads_projection_after_note_replacement(self):
        request = step("Aktif İşler", "İndeks onarılsın")
        with patch.object(self.sync, "sync", side_effect=OSError("injected failure during readback")):
            interrupted = self.save(request)
        self.assertEqual(interrupted["steps"]["threads"]["status"], "error")
        committed = self.threads.read_bytes()
        self.assertIn("İndeks onarılsın".encode("utf-8"), committed)
        self.assertEqual(self.save(request)["steps"]["threads"], "unchanged")
        self.assertEqual(self.threads.read_bytes(), committed)
        with self.sync.store._connect() as db:
            payload, = db.execute(
                "SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?",
                (self.threads.relative_to(self.vault).as_posix(),),
            ).fetchone()
        self.assertEqual(json.loads(payload)["source_sha256"], hashlib.sha256(committed).hexdigest())

    def test_a_status_that_comes_back_in_the_same_session_is_written_again(self):
        initial = "# Threads\n\n### Bağlantı\n**Durum:** bekliyor\n\n### Fatura\n**Durum:** bitti\n"
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                self.put(initial, newline)
                for old, new in (("bekliyor", "sürüyor"), ("sürüyor", "bekliyor"), ("bekliyor", "sürüyor")):
                    request = change("### Bağlantı\n**Durum:** " + old, "### Bağlantı\n**Durum:** " + new)
                    self.assertEqual(self.save(request)["steps"]["threads"], "written")
                    written = self.text()
                    self.assertIn("**Durum:** " + new, written)
                    self.assertNotIn("**Durum:** " + old, written)
                    retry = self.save(request)
                    self.assertEqual(retry["steps"]["threads"], "unchanged")
                    self.assertNotIn("threads_not_written", retry)
                    self.assertEqual(self.text(), written)
                # The third edit reuses the mark of the first one.
                self.assertEqual(written.count("<!-- beyin-checkpoint-thread:"), 2)

    def test_a_retried_edit_that_kept_its_old_text_is_not_applied_twice(self):
        batch = (change("- eski görev", "- eski görev\n- ek görev"), step("Aktif İşler", "ara adım"),
                 change("- ara adım", "- son adım"))
        self.assertEqual(self.save(*batch)["steps"]["threads"], "written")
        written = self.text()
        retry = self.save(*batch)
        self.assertEqual(retry["steps"]["threads"], "unchanged")
        self.assertNotIn("threads_not_written", retry)  # this request itself reworded the step
        self.assertEqual(self.text(), written)

    def test_a_retried_insert_is_not_added_again_when_its_place_changed(self):
        # The documented retry after a partial result: the same request again. An insert keeps its old text, so
        # that text says nothing about whether the edit is still there.
        initial = "# Threads\n\n### Fatura\n**Durum:** bekliyor\n- Belgeyi hazırla.\n"
        two = [change("### Fatura\n", "### Fatura\n- 2026-12-24: Teklif gitti.\n"),
               change("### Fatura\n", "### Fatura\n- 2026-12-25: Onay geldi.\n")]
        after = [change("**Durum:** bekliyor", "**Durum:** bekliyor\n- Teklif gitti."),
                 change("**Durum:** bekliyor", "**Durum:** bekliyor\n- Onay geldi.")]
        between = [change("**Durum:** bekliyor\n- Belgeyi", "**Durum:** bekliyor\n- Teklif gitti.\n- Belgeyi")]
        draft = [change("### Fatura\n", "### Fatura\n**Not:** taslak\n")]
        cases = (("two inserts below one heading", two, None, None), ("two lines after one status", after, None, None),
                 ("another session wrote there too", two[:1], ("### Fatura\n", "### Fatura\n- Başka oturum.\n"), None),
                 ("only the text around it changed", after[:1], ("bekliyor", "bitti"), None),
                 ("inserted line reworded", draft, ("taslak", "kesin"), "**Not:** taslak"),
                 ("inserted line done and removed", between, ("- Teklif gitti.\n", ""), "- Teklif gitti."))
        for newline in ("\n", "\r\n"):
            for name, edits, since, missing in cases:
                with self.subTest(case=name, newline=newline):
                    before = self.written(initial, *edits, newline=newline)
                    if since:
                        before = before.replace(*(part.replace("\n", newline) for part in since), 1)
                        self.put(before)
                    for _ in range(2):
                        retry = self.save(*edits)
                        self.assertEqual(retry["steps"]["threads"], "unchanged")
                        self.assertEqual(self.text(), before)
                        named = retry.get("threads_not_written", [])
                        self.assertEqual([missing in text for text in named], [True] if missing else [])

    def test_a_retry_never_edits_another_topic_and_names_what_is_missing(self):
        a, b = "### A\n**Durum:** {}\n\n", "### B\n**Durum:** {}\n\n"
        status = [change("**Durum:** bekliyor", "**Durum:** sürüyor")]
        swap = status + [change("**Durum:** hazır", "**Durum:** bekliyor")]
        titled = [change(a.format("bekliyor"), a.format("sürüyor"))]
        chain = status + [change("**Durum:** sürüyor", "**Durum:** bitti")]
        report = [step("A", "Rapor yaz")]
        elsewhere = a.format("açık") + b.format("açık") + "- Rapor yaz\n"
        cases = (
            ("the old text is another topic's now", status, a.format("bekliyor"),
             a.format("bitti") + b.format("bekliyor"), 1),
            ("only the text is known, not the topic", status, a.format("bekliyor"), a.format("bekliyor"), 1),
            ("back in two places", status, a.format("bekliyor"), a.format("bekliyor") + b.format("bekliyor"), 1),
            ("replaced and then removed", titled, a.format("bekliyor"), "### A\n\n", 1),
            ("statuses that changed places", swap, a.format("bekliyor") + b.format("hazır"), None, 0),
            ("two edits of one line", chain, a.format("bekliyor"), None, 0),
            ("a step left in another topic only", report, elsewhere, elsewhere, 1),
            ("the topic is empty again", report, "### A\n### B\n- Rapor yaz\n", "### A\n### B\n- Rapor yaz\n", 1),
        )
        for newline in ("\n", "\r\n"):
            for name, edits, start, since, missing in cases:
                with self.subTest(case=name, newline=newline):
                    before = self.written("# Threads\n\n" + start, *edits, newline=newline)
                    if since is not None:
                        marks = re.findall(r"<!-- beyin-checkpoint-thread:.*?-->", before)
                        self.put("# Threads\n" + "\n".join(marks) + "\n\n" + since, newline)
                        before = self.text()
                    retry = self.save(*edits)
                    self.assertEqual(self.text(), before)
                    self.assertEqual(retry["steps"]["threads"], "unchanged")
                    self.assertEqual(len(retry.get("threads_not_written", [])), missing)

    def test_a_removed_step_that_is_asked_for_again_is_named(self):
        request = step("Aktif İşler", "Raporu gönder")
        for session in ("weekly", None):
            with self.subTest(session=session):
                self.put("# Threads\n\n### Aktif İşler\n- eski görev\n")
                for status in ("written", "unchanged"):
                    result = self.save(request, session=session)
                    self.assertEqual(result["steps"]["threads"], status)
                    self.assertNotIn("threads_not_written", result)
                removed = self.text().replace("- Raporu gönder\n", "")
                self.put(removed)
                for dry_run in (True, False):
                    again = self.save(request, session=session, dry_run=dry_run)
                    self.assertEqual(again["threads_not_written"], ["Raporu gönder"])
                    self.assertEqual(again["steps"]["threads"], "planned" if dry_run else "unchanged")
                    self.assertEqual(self.text(), removed)
        self.assertIn("yeniden yazılmadı: Raporu gönder.", self.human(again))

    def test_replay_marks_stay_out_of_the_opening_without_an_active_heading(self):
        topic = "### Vergi\n**Durum:** Belgeler hazır.\n"
        steps = [step("Vergi", f"Adım {number}") for number in range(3)]
        for number, (head, newline) in enumerate((head, newline) for newline in ("\n", "\r\n") for head in (
                "# Konular\n\n## Devam eden konular\n\n", "# Konular\n\n", "")):
            with self.subTest(head=head, newline=newline):
                self.put(head + topic, newline)
                for item in steps:
                    self.assertEqual(self.save(item, session=f"mark-{number}")["steps"]["threads"], "written")
                written = self.text()
                self.assertEqual(written.count("<!-- beyin-checkpoint-thread:"), 3)
                shown = (head + topic + "- Adım 0\n- Adım 1\n- Adım 2\n").replace("\n", newline)
                self.assertEqual(excerpt("Threads.md", written), shown)
                opening = context(self.sync.store, 12000, f"mark-{number}", "claude")
                self.assertIn("- Adım 2", opening)
                self.assertNotIn("beyin-checkpoint-thread", opening)
                # The file keeps its marks: a retry is still recognized.
                self.assertEqual(self.save(steps[0], session=f"mark-{number}")["steps"]["threads"], "unchanged")
                self.assertEqual(self.text(), written)

    # Compaction after the write

    def test_threads_retry_keeps_replacement_key_after_closed_threads_are_compacted(self):
        limits = self.state / "companion-limits.json"
        limits.write_text('{"Threads.md": 0}', encoding="utf-8")
        self.put(HEAD + "### Açık iş\n- önceki adım\n\n## Closed Threads\n" + "- eski not\n" * 1000)
        request = change("- önceki adım", "- güncel adım")
        self.assertEqual(self.save(request)["steps"]["threads"], "written")
        limits.unlink()
        self.assertEqual(self.save(request)["steps"], {"threads": "unchanged", "compact": "compacted"})

    def test_compaction_when_threads_update_pushes_over_limit(self):
        initial = (HEAD + "### Aktif İşler\n" + "- aktif ayrıntı satırı burada yer alır.\n" * 115
                   + "\n## Closed Threads\n" + "- kapanan eski iş kaydı ayrıntısı.\n" * 80)
        self.assertGreater(len(initial), 7000)
        self.assertLess(len(initial), 7800)
        self.put(initial)
        request = step("Aktif İşler", "YENI_THREAD_ADIMI " + ("uzun yeni görev açıklaması " * 40).strip())
        now = "2026-11-21T10:00:00"
        preview = run_checkpoint(None, self.vault, self.state, {"threads": [request], "now": now},
                                 session="s", dry_run=True)
        self.assertEqual(preview["steps"]["compact"], "planned")
        self.assertEqual(self.text(), initial)
        self.assertFalse((self.comp / "Arşiv").exists())

        result = self.save(request, now=now)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["steps"], {"threads": "written", "compact": "compacted"})
        live = self.text()
        self.assertLessEqual(companion_chars("Threads.md", live), 8000)
        self.assertIn("YENI_THREAD_ADIMI", live)
        self.assertNotIn("kapanan eski iş kaydı", live)
        self.assertIn("kapanan eski iş kaydı", self.archive("2026-11"))

        # Nothing in the file can move: the report asks for a rewrite.
        self.put(HEAD + "### Aktif İşler\n" + "- aktif sabit madde satırı burada.\n" * 215)
        self.assertLess(companion_chars("Threads.md", self.text()), 8000)
        result = self.save(step("Aktif İşler", "TASAN_ADIM " + ("uzun ekleme " * 80).strip()), now=now)
        self.assertEqual(result["steps"], {"threads": "written", "compact": "needs_rewrite"})
        self.assertEqual(result["status"], "partial")

    def test_compaction_after_the_write_keeps_replay_markers_live(self):
        # The keys just committed must stay in the live preamble, so a retry is recognized
        # even after the edited thread moved.
        closed = "\n## Closed Threads\n" + "".join(
            f"### Eski iş {i}\n- 2026-10-{i + 1:02d} kapanan eski iş kaydı {i}.\n" for i in range(20))
        self.put(HEAD + "### Aktif İşler\n" + "- aktif ayrıntı satırı burada yer alır.\n" * 110 + closed
                 + "- kapanan dolgu satırı.\n" * 60)
        request = (step("Aktif İşler", "YENI_ADIM " + ("uzun yeni görev açıklaması " * 40).strip()),
                   change("### Eski iş 3\n", "### Eski iş 3 (taşındı)\n"))
        now = "2026-11-21T10:00:00"
        self.assertEqual(self.save(*request, now=now)["steps"], {"threads": "written", "compact": "compacted"})
        live = self.text()
        self.assertNotIn("Eski iş 3 (taşındı)", live)
        self.assertEqual(len(re.findall(r"^<!-- beyin-checkpoint-thread:[a-f0-9]{64} -->$", live, re.MULTILINE)), 2)
        for _ in range(2):
            retry = self.save(*request, now=now)
            self.assertEqual(retry["steps"], {"threads": "unchanged", "compact": "skipped_within_limit"})
            self.assertEqual(self.text(), live)


if __name__ == "__main__":
    unittest.main()
