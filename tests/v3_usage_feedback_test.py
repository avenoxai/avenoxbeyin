"""Which delivered notes are counted, which one a verdict is about, and what the user is told about it."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import as_text, run_here
from v3_package_helpers import ROOT, inherited_env, patient_hook, run_python

sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3
import beyin_v3_hook
import beyin_v3_usage as usage
from beyin_v3_checkpoint import run_checkpoint
from beyin_v3_sync import SyncEngine

ARTEMIS, ARTEMIS_PROMPT = "knowledge/Arşiv/İstanbul Rehberi.md", "Artemis calibration owner"
ZEPHYR, ZEPHYR_PROMPT = "knowledge/Zephyr Guide.md", "Zephyr propulsion engineer"
HINT = "[Hafıza geri bildirimi]"
FLAGGED = "Notes marked wrong or stale"


class UsageCase(unittest.TestCase):
    runner = staticmethod(run_here)  # a test about the process itself sets run_python

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.vault = self.root / "vault"
        self.state.mkdir()
        self.vault.mkdir()

    def database(self):
        return closing(sqlite3.connect(self.state / usage.DATABASE))

    def rows(self):
        with self.database() as db:
            return {row[0]: row[1:] for row in db.execute("SELECT id, injected, cited, ok, wrong, stale FROM notes")}

    def inject(self, *records, session="session", turn="one", **options):
        usage.record_injected(self.state, list(records), session=session, turn=turn, **options)

    def vote(self, target, verdict, session="session"):
        return usage.record_feedback(self.state, target, verdict, session=session)

    def warnings(self, *records):
        return usage.version_warnings(self.state, list(records))

    def cli(self, *args, **env):
        env = inherited_env(BEYIN_UPDATES_OFF="1", PYTHONIOENCODING="utf-8", **{"CODEX_THREAD_ID": "", **env})
        return as_text(self.runner(ROOT / "scripts/beyin_v3.py",
                                   ["--vault", self.vault, "--state", self.state, *args], ROOT, env))

    def answer(self, *args, **env):
        result = self.cli(*args, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def refused(self, *args, **env):
        """The command fails and leaves every file of the state as it was."""
        before = self.snapshot()
        result = self.cli(*args, **env)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.snapshot(), before)
        return result.stderr

    def feedback(self, session, target, verdict):
        return self.answer("feedback", target, verdict, CLAUDE_CODE_SESSION_ID=session)

    def run_hook(self, payload, *options):
        script = patient_hook(self.root, beyin_v3_hook.__file__)
        env = inherited_env(BEYIN_V3_NO_SPAWN="1", BEYIN_UPDATES_OFF="1", PYTHONIOENCODING="utf-8")
        args = ["--vault", self.vault, "--state", self.state, *options]
        result = as_text(self.runner(script, args, ROOT, env, payload))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def hook(self, session, event_id, prompt, event="UserPromptSubmit", harness="claude"):
        output = self.run_hook({"hook_event_name": event, "session_id": session, "event_id": event_id,
                                "prompt": prompt}, "--harness", harness)
        return json.loads(output).get("hookSpecificOutput", {}).get("additionalContext", "")

    def opening(self, session="opening"):
        return self.hook(session, session + "-1", "", event="SessionStart")

    def note(self, source, note_id, text, visibility="public"):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nid: {note_id}\nvisibility: {visibility}\n---\n{text}\n",
                        encoding="utf-8", newline="\n")

    def two_notes(self):
        self.note(ARTEMIS, "artemis", ARTEMIS_PROMPT + ": synthetic note body A")
        self.note(ZEPHYR, "zephyr", ZEPHYR_PROMPT + ": synthetic note body B")
        self.answer("sync")

    def snapshot(self):
        return {p.relative_to(self.state): (p.stat().st_mtime_ns, p.read_bytes())
                for p in self.state.rglob("*") if p.is_file()}


class CountedNotesTest(UsageCase):
    def test_only_shareable_notes_are_counted_and_never_their_text(self):
        records = [
            {"id": "public", "source": "knowledge/note1.md", "visibility": "public", "text": "SYNTHETIC_NOTE_BODY"},
            {"id": "internal", "source": "knowledge/note2.md", "visibility": "internal", "text": "SYNTHETIC_NOTE_BODY"},
            {"id": "implicit", "source": "knowledge/implicit.md"},
            {"id": "env", "source": "knowledge/secret.env", "visibility": "public"},
            {"id": "untrusted", "source": "knowledge/note4.md", "trusted": False},
            {"id": "folder", "source": "knowledge/Şifre/Müşteri.md"},
        ]
        for visibility in ("private", "secret", "untrusted", "shared", "Private", "INTERNAL", None, ["internal"]):
            records.append({"id": str(visibility), "source": "knowledge/other.md", "visibility": visibility})
        for turn in ("one", "two", "one"):
            self.inject(*records, turn=turn)
        self.assertEqual(self.rows(), {name: (2, 0, 0, 0, 0) for name in ("public", "internal", "implicit")})
        self.assertNotIn(b"SYNTHETIC_NOTE_BODY", (self.state / usage.DATABASE).read_bytes())

    def test_key_and_token_are_sensitive_as_words_not_as_letters(self):
        ordinary = ("kargo.md", "keyword-arastirmasi.md", "Keyif listesi.md", "KEYFİ/harcamalar.md", "jokey-kulubu.md",
                    "keynote.md", "tokenizer.md")
        sensitive = ("key.md", "API-Keys.md", "api_key2.md", "apikey.md", "SSHKey.md", "Keyler/liste.md", "token.md",
                     "Tokenlarım.md", "github-token.md", "accesstoken.md", "mysecrets.md", "wifi-password.md",
                     "prod.env.md")
        for group, turn in ((sensitive, "one"), (ordinary, "two")):
            self.inject(*({"id": name, "source": "knowledge/" + name} for name in group), turn=turn)
        self.assertEqual(set(self.rows()), set(ordinary))

    def test_dead_weight_count_summarize_window(self):
        now = datetime.now(timezone.utc)

        def inject(turns, at):
            for turn in range(turns):
                self.inject({"id": "note1", "source": "note1.md"}, turn=f"{at}-{turn}", now=at)

        def dead(at):
            return usage.summarize_usage(self.state, now=at)["dead_weight_count"]
        inject(9, now - timedelta(days=31))
        inject(1, now)
        self.assertEqual(dead(now), 0)
        inject(10, now)
        self.assertEqual(dead(now), 1)
        self.assertEqual(dead(now + timedelta(days=31)), 0)

    def test_untracked_session_does_not_leave_a_gap_file(self):
        self.inject({"id": "one", "source": "guide.md"}, session="first")
        for i in range(8):
            usage.missed_delivery(self.state, f"new-{i}")
        self.assertFalse(list(self.state.glob("feedback-gap-*")))


class FeedbackTargetTest(UsageCase):
    def test_feedback_hint_word_boundaries(self):
        self.inject({"id": "note1", "source": "knowledge/note1.md"})
        for query in ("doktor bey", "", "   ", "yanlışlık"):
            self.assertFalse(usage.feedback_hint(self.state, query, session="session"), query)
        for query in ("ok", "YANLIŞ", "ESKİ", "DOĞRU"):
            self.assertIn("knowledge/note1.md", usage.feedback_hint(self.state, query, session="session"))

    def test_feedback_on_a_note_the_counters_leave_out_names_the_reason(self):
        ordinary, excluded = "notes/keyword-listesi.md", "notes/api-key-plani.md"
        self.note(ordinary, "ordinary", "Zeytin aramaları: ayda sekiz bin sentetik arama")
        self.note(excluded, "excluded", "Menfez bakımı: her ekim ayında sentetik usta")
        self.answer("sync")

        def refused():
            error = self.refused("feedback", excluded, "wrong", CLAUDE_CODE_SESSION_ID="session")
            self.assertIn("Adı veya klasörü hassas", error)
            self.assertNotIn("--session", error)

        self.assertIn(excluded, self.hook("session", "e-1", "Menfez bakımı"))
        refused()  # nothing was ever counted
        self.assertIn(ordinary, self.hook("session", "e-2", "Zeytin aramaları"))
        refused()  # another note was delivered
        self.assertIn(ordinary, self.hook("session", "e-3", "yanlış"))
        self.feedback("session", ordinary, "wrong")
        self.assertIn(excluded, self.hook("session", "e-4", "Menfez bakımı"))
        refused()  # this turn delivered nothing that is counted
        self.assertEqual(self.rows(), {"ordinary": (1, 0, 0, 1, 0)})

    def test_a_full_path_is_not_refused_for_the_words_above_the_vault(self):
        # On a Mac the temporary folder is /private/...; the note itself has an ordinary name.
        self.inject({"id": "one", "source": "notes/zebra.md"})
        for folder in ("private", "token"):
            target = Path(self.state.anchor or "/", folder, "Kasa", "notes", "zebra.md")
            with self.assertRaisesRegex(ValueError, "tek bir notla"):
                self.vote(str(target), "wrong")

    def test_feedback_finds_a_note_whose_name_is_composed_differently(self):
        # The same visible path: other programs and archives can store NFD, a keyboard types NFC.
        nfd, nfc = (unicodedata.normalize(form, "notes/görüşme özeti.md") for form in ("NFD", "NFC"))
        self.assertNotEqual(nfd, nfc)
        plain = {"id": "plain", "source": "notes/gorusme ozeti.md"}
        for stored in (nfc, nfd):
            self.inject({"id": "one", "source": stored}, plain, session=stored)
            for target in (nfc, nfd, nfc.replace("/", "\\")):
                self.assertEqual(self.vote(target, "wrong", session=stored)["target"], "one")
        # Linux can hold both spellings: the exact one wins, and a third spelling of both stays an error.
        self.inject({"id": "one", "source": nfd}, plain, {"id": "two", "source": nfc})
        self.assertEqual(self.vote(nfd, "ok")["target"], "one")
        self.assertEqual(self.vote(nfc, "ok")["target"], "two")
        mixed = unicodedata.normalize("NFD", "notes/görüşme") + unicodedata.normalize("NFC", " özeti.md")
        with self.assertRaisesRegex(ValueError, "tek bir notla"):
            self.vote(mixed, "ok")

    def test_prompt_with_feedback_and_a_new_delivery_keeps_the_hint_target(self):
        path, prompt = "knowledge/Quartz.md", "Quartz calibration owner"
        self.note(path, "quartz", prompt + " Alpha")
        self.answer("sync")
        self.assertIn("Alpha", self.hook("topic", "open", prompt))
        self.note(path, "quartz", prompt + " Bravo")
        self.answer("sync")
        hint = self.hook("topic", "report", prompt + " wrong")
        self.assertIn(HINT, hint)
        self.assertIn("Bravo", hint)
        self.assertEqual(self.rows()["quartz"][0], 2)
        self.feedback("topic", "quartz", "wrong")
        self.assertNotIn("local_feedback", self.hook("topic", "next", prompt))

    def test_hint_rechecks_current_visibility_and_context_preference(self):
        source, query = "knowledge/Calypso.md", "Calypso calibration owner"
        self.note(source, "calypso", query)
        self.answer("sync")
        for session in ("private", "off", "removed", "untrusted"):
            self.assertIn(source, self.hook(session, session + "1", query))
        prefs = self.vault / ".beyin-preferences.json"
        prefs.write_text('{"context_mode":"off"}', encoding="utf-8")
        self.assertNotIn(source, self.hook("off", "off2", "wrong"))
        prefs.unlink()
        # Deliberately skip sync. A path previously seen in a prompt is not
        # authorization to reveal it after its visibility has changed.
        self.note(source, "calypso", query, visibility="private")
        self.assertNotIn(source, self.hook("private", "private2", "yanlış"))
        path = self.vault / source
        path.write_text("---\nid: calypso\ntrusted: false\n---\n" + query, encoding="utf-8")
        self.assertNotIn(source, self.hook("untrusted", "untrusted2", "eski"))
        path.unlink()
        self.assertNotIn(source, self.hook("removed", "removed2", "stale"))

    def test_interleaved_sessions(self):
        self.two_notes()
        self.assertIn("artemis", self.hook("session-a", "a1", ARTEMIS_PROMPT))
        self.assertIn("zephyr", self.hook("session-b", "b1", ZEPHYR_PROMPT))
        a_hint = self.hook("session-a", "a2", "yanlış")
        b_hint = self.hook("session-b", "b2", "ESKİ")
        self.assertEqual((ARTEMIS in a_hint, ZEPHYR in a_hint), (True, False))
        self.assertEqual((ARTEMIS in b_hint, ZEPHYR in b_hint), (False, True))

        in_a = {"CLAUDE_CODE_SESSION_ID": "session-a"}
        for target, options, env in (
            (ZEPHYR, (), in_a),
            ("arbitrary prompt", (), {}),
            ("", (), in_a),
            (ARTEMIS, ("--session", ""), in_a),
            (ARTEMIS, ("--session", "missing"), in_a),
            (ARTEMIS, (), {**in_a, "PI_SESSION_ID": "session-b"}),
        ):
            with self.subTest(target=target, options=options, env=env):
                self.refused("feedback", target, "stale", *options, **env)
        self.assertEqual(self.feedback("session-a", ARTEMIS.replace("/", "\\"), "wrong")["target"], "artemis")
        b_key = b_hint.split("--session ")[1].split()[0]
        self.assertEqual(self.answer("feedback", ZEPHYR, "stale", "--session", b_key, **in_a)["target"], "zephyr")
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 1, 0), "zephyr": (1, 0, 0, 0, 1)})
        self.assertNotIn(HINT, self.hook("session-a", "a3", ""))
        self.assertNotIn(HINT, self.hook("session-a", "a4", "yanlış"))

    def test_replayed_empty_turn_preserves_later_feedback_target(self):
        self.two_notes()
        session = "feedback-replay"
        self.assertIn("artemis", self.hook(session, "first", ARTEMIS_PROMPT))
        self.hook(session, "empty-1", "")
        self.hook(session, "empty-2", "")
        self.assertIn("zephyr", self.hook(session, "latest", ZEPHYR_PROMPT))
        self.hook(session, "empty-2", "")
        self.assertIn(ZEPHYR, self.hook(session, "hint", "yanlış"))
        self.assertEqual(self.feedback(session, "zephyr", "ok")["feedback"]["ok"], 1)

        counts = "SELECT (SELECT COUNT(*) FROM turns), (SELECT COUNT(*) FROM deliveries)"
        with self.database() as db:
            before = db.execute(counts).fetchone(), (self.state / usage.DATABASE).read_bytes()
            self.hook("untracked-session", "u-empty", "")
            self.assertEqual((db.execute(counts).fetchone(), (self.state / usage.DATABASE).read_bytes()), before)

    def test_feedback_auto_resolves_antigravity_conversation_id(self):
        self.runner = run_python
        self.two_notes()
        # Open the Antigravity conversation, then deliver Artemis on the next turn.
        for event_id, event, text in (("ag-s1", "SessionStart", "merhaba"), ("ag-p1", "PreInvocation", ARTEMIS_PROMPT)):
            output = self.run_hook({"conversationId": "ag-fb-session", "event_id": event_id, "invocationNum": 0,
                                    "lastUserInput": text}, "--harness", "antigravity", "--event", event)
            self.assertEqual("synthetic note body A" in output, event == "PreInvocation")
        # Ambiguous outer Claude + Antigravity identities must fail without writing.
        self.refused("feedback", ARTEMIS, "ok", ANTIGRAVITY_CONVERSATION_ID="ag-fb-session",
                     CLAUDE_CODE_SESSION_ID="other-claude")
        voted = self.answer("feedback", ARTEMIS, "ok", ANTIGRAVITY_CONVERSATION_ID="ag-fb-session")
        self.assertEqual(voted["target"], "artemis")
        self.assertEqual(self.rows(), {"artemis": (1, 0, 1, 0, 0)})

    def test_feedback_auto_resolves_opencode_session_id(self):
        # OpenCode's shell tool exports OPENCODE_SESSION_ID, the ID its plugin hands to the hook.
        self.two_notes()
        self.assertIn(ARTEMIS, self.hook("ses_feedback", "o1", ARTEMIS_PROMPT, harness="opencode"))
        self.assertIn(ZEPHYR, self.hook("outer-claude", "c1", ZEPHYR_PROMPT))
        # Beside another client's ID the session is unknown: the outer session must not get the vote.
        self.refused("feedback", ZEPHYR, "ok", OPENCODE_SESSION_ID="ses_feedback",
                     CLAUDE_CODE_SESSION_ID="outer-claude")
        self.answer("feedback", ARTEMIS, "ok", OPENCODE_SESSION_ID="ses_feedback")
        self.assertEqual(self.rows(), {"artemis": (1, 0, 1, 0, 0), "zephyr": (1, 0, 0, 0, 0)})

    def test_unresolved_session_fails_without_writing(self):
        self.runner = run_python
        self.state.rmdir()
        for options, reason in (((), "--session"), (("--session", "missing"), "oturum")):
            result = self.cli("feedback", "SYNTHETIC_PROMPT_TEXT_NOT_A_NOTE", "wrong", *options)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(reason, result.stderr)
            self.assertFalse(self.state.exists())


class WarnedRevisionTest(UsageCase):
    """A verdict marks the revision that was delivered, and no other one."""

    original = dict(id="quartz", source="guide.md", revision=1, source_sha256="0" * 64)
    newer = dict(original, revision=2, source_sha256="1" * 64)

    def test_warning_follows_only_the_exact_delivered_revision(self):
        path, prompt = "knowledge/Quartz.md", "Quartz calibration owner"
        self.note(path, "quartz", prompt + " Alpha")
        self.answer("sync")
        first = self.hook("first", "open", prompt)
        self.assertIn("Alpha", first)
        self.assertNotIn("local_feedback", first)
        self.feedback("first", "quartz", "wrong")
        repeat = self.hook("first", "continue", "bunu detaylandır")
        self.assertIn("local_source_refs", repeat)
        self.assertIn('"local_feedback": "wrong"', repeat)
        self.assertIn('"local_feedback": "wrong"', self.hook("other", "read", prompt))
        self.feedback("other", path, "stale")
        self.assertIn('"local_feedback": "stale"', self.hook("third", "read", prompt))
        self.note(path, "quartz", prompt + " Bravo")
        self.answer("sync")
        self.feedback("third", path, "wrong")  # a delayed verdict about Alpha must not mark Bravo
        revised = self.hook("first", "new", prompt)
        self.assertIn("Bravo", revised)
        self.assertNotIn("local_feedback", revised)
        self.assertNotIn("Alpha", revised)
        self.feedback("first", path, "stale")
        self.assertIn('"local_feedback": "stale"', self.hook("first", "again", prompt))
        self.feedback("first", path, "ok")
        self.assertNotIn("local_feedback", self.hook("first", "restored", prompt))
        raw = (self.state / usage.DATABASE).read_bytes()
        for text in ("Alpha", "Bravo", prompt):
            self.assertNotIn(text.encode(), raw)

    def test_version_binding_survives_replays_and_older_clients_without_guessing(self):
        original, newer = self.original, self.newer
        now = datetime.now(timezone.utc)
        for turn, row, at in (("one", original, now), ("two", newer, now),
                              ("one", original, now), ("late", original, now - timedelta(seconds=1))):
            self.inject(row, turn=turn, now=at)
        self.vote("quartz", "wrong")
        snapshot = self.snapshot()
        self.assertEqual(self.warnings(newer), {"quartz": "wrong"})
        for altered in (original, dict(newer, revision=3), dict(newer, source="other.md"),
                        dict(newer, id="renamed"), dict(newer, source_sha256="0" * 64),
                        dict(newer, private=True), dict(newer, visibility="private"),
                        dict(newer, tags=["gizli"]), dict(newer, trusted=False)):
            self.assertEqual(self.warnings(altered), {}, altered)
        self.assertEqual(snapshot, self.snapshot())
        # The previous writer knows only turns, not the proof table. Even a
        # same-timestamp update with identical paths must revoke the binding.
        with self.database() as db, db:
            db.execute("UPDATE turns SET targets=targets WHERE session='session'")
        self.vote("quartz", "ok")
        self.assertEqual(self.warnings(newer), {"quartz": "wrong"})
        self.inject(newer, turn="three", now=now)
        self.vote("quartz", "ok")
        self.assertEqual(self.warnings(newer), {})

    def test_missed_turn_never_applies_feedback_to_the_previous_delivery(self):
        for session in ("busy", "other"):
            self.inject(self.original, session=session, turn="a")
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                self.inject(self.newer, session="busy", turn="b")
        # A replay of the first delivery is not a fresh binding.
        self.inject(self.original, session="busy", turn="a")
        self.assertFalse(usage.feedback_hint(self.state, "wrong", session="busy"))
        with self.assertRaises(ValueError):
            self.vote("quartz", "wrong", session="busy")
        self.assertTrue(usage.feedback_hint(self.state, "wrong", session="other"))
        self.inject(self.newer, session="busy", turn="c")
        self.vote("quartz", "wrong", session="busy")
        self.assertEqual(self.warnings(self.newer), {"quartz": "wrong"})
        self.assertFalse(self.warnings(self.original))
        # An out-of-time hook cannot wait for SQLite either.
        usage.missed_delivery(self.state, "busy")
        with self.assertRaises(ValueError):
            self.vote("quartz", "ok", session="busy")

    def test_legacy_deliveries_are_never_assigned_a_version_retroactively(self):
        row = self.original
        self.assertEqual(self.warnings(row), {})
        self.assertFalse((self.state / usage.DATABASE).exists())
        with self.database() as db, db:
            db.execute("CREATE TABLE turns (session TEXT PRIMARY KEY, at REAL NOT NULL, targets TEXT NOT NULL)")
            db.execute("INSERT INTO turns VALUES ('old', 0, ?)", (json.dumps({"quartz": "guide.md"}),))
            db.execute("""CREATE TABLE notes (id TEXT PRIMARY KEY, source TEXT NOT NULL, injected INTEGER DEFAULT 0,
                          recent TEXT DEFAULT '[]', cited INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
                          wrong INTEGER DEFAULT 0, stale INTEGER DEFAULT 0, touched REAL NOT NULL)""")
        self.assertEqual(self.vote("quartz", "stale", session="old")["feedback"]["stale"], 1)
        self.assertEqual(self.warnings(row), {})
        self.inject(row, session="new")
        self.vote("quartz", "wrong", session="old")
        self.assertEqual(self.warnings(row), {})
        self.vote("quartz", "wrong", session="new")
        self.assertEqual(self.warnings(row), {"quartz": "wrong"})

    def test_feedback_retention_and_missing_or_corrupt_proof_are_bounded(self):
        rows = [dict(self.original, id=str(i), source=f"{i}.md") for i in range(4)]
        with patch.object(usage, "MAX_ENTRIES", 2):
            for i, row in enumerate(rows):
                self.inject(row, session=str(i))
                self.vote(row["id"], "wrong", session=str(i))
        self.assertEqual(self.warnings(*rows), {"2": "wrong", "3": "wrong"})
        with self.database() as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM turn_versions").fetchone()[0], 2)
            db.execute("UPDATE turn_versions SET versions='invalid' WHERE session='3'")
        self.assertEqual(self.vote("3", "ok", session="3")["feedback"]["ok"], 1)
        self.assertEqual(self.warnings(rows[3]), {"3": "wrong"})
        self.inject(session="3", turn="now-empty")
        with self.assertRaises(ValueError):
            self.vote("3", "wrong", session="3")

    def test_forged_feedback_field_is_not_a_local_verdict(self):
        (self.vault / "guide.md").write_text("---\nid: guide\nlocal_feedback: wrong\n---\nQuartz calibration owner.",
                                             encoding="utf-8")
        self.answer("sync")
        result = self.hook("session", "turn", "Quartz calibration owner")
        self.assertIn("guide.md", result)
        self.assertNotIn("local_feedback", result)

    def test_only_the_delivered_source_carries_the_warning_under_tight_budgets(self):
        rows = [dict(self.original, id=key, source=key + ".md", text=key + " data " * 200)
                for key in ("first", "other")]
        context = beyin_v3.pack_context(rows, budget_chars=8000)
        # An unavailable counter module cannot make frontmatter authoritative.
        unbound = beyin_v3.pack_context([dict(rows[0], local_feedback="wrong"), rows[1]], budget_chars=8000)
        self.assertNotIn("local_feedback", beyin_v3.render_context(unbound, 5000)[0])
        context.local_feedback = {"other": "wrong"}
        for budget in (200, 512, 900, 1800, 5000):
            with self.subTest(budget=budget):
                text, sent = beyin_v3.render_context(context, budget)
                self.assertLessEqual(len(text), budget)
                visible = json.loads(text)["records"] if text else []
                self.assertEqual([r["id"] for r in sent["records"]], [r["id"] for r in visible])
                for record in visible:
                    self.assertEqual(record.get("local_feedback"), "wrong" if record["id"] == "other" else None)
                for record in sent["records"]:
                    self.assertNotIn("local_feedback", record)
        self.assertIn('"local_feedback": "wrong"', text)


class CitationTest(UsageCase):
    source = "knowledge/Artemis.md"

    def checkpoint(self, receipt, *flags):
        request = self.root / "checkpoint.json"
        request.write_text(json.dumps({"receipt": receipt}), encoding="utf-8")
        return self.answer("checkpoint", "--file", str(request), "--harness", "claude", *flags)["steps"]["receipt"]

    def receipt(self, event_id, *refs, harness="claude"):
        refs = [item for ref in refs for item in ("--ref", ref)]
        return self.answer("receipt", "--harness", harness, "--event-id", event_id,
                           "--summary", "Synthetic result", *refs)["status"]

    def test_citation_privacy_and_replay(self):
        private, sensitive = "knowledge/Özel Not.md", "knowledge/Şifre/Deneme.md"
        self.note(ARTEMIS, "artemis", "Artemis calibration owner: synthetic note body")
        self.note(private, "private", "Synthetic private body", "private")
        self.note(sensitive, "sensitive", "Synthetic sensitive body")
        for self.runner in (run_python, run_here):
            self.receipt("repeat", ARTEMIS, ARTEMIS, private, sensitive)
            self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})
        self.assertEqual(usage.summarize_usage(self.state)["tracked"], 1)

    def test_checkpoint_cites_eligible_notes_once_across_receipt_paths(self):
        private = "knowledge/Veiled.md"
        self.note(self.source, "artemis", "Synthetic public text")
        self.note(private, "veiled", "Synthetic private text", "private")
        for turn in range(10):
            self.inject({"id": "artemis", "source": self.source}, turn=str(turn))
        unused, used = {"artemis": (10, 0, 0, 0, 0)}, {"artemis": (10, 1, 0, 0, 0)}
        self.assertEqual(usage.summarize_usage(self.state)["dead_weight_count"], 1)
        refs = [self.source, self.source, private]
        payload = {"event_id": "checkpoint-citation", "summary": "Synthetic result", "refs": refs}
        receipts = self.vault / "receipts"

        self.assertEqual(self.checkpoint(payload, "--dry-run"), "planned")
        self.assertEqual(self.checkpoint(dict(payload, summary=""))["status"], "error")
        self.assertFalse(list(receipts.glob("*.md")))
        self.assertEqual(self.rows(), unused)

        self.assertEqual(self.checkpoint(payload), "succeeded")
        self.assertEqual(self.rows(), used)
        self.assertEqual(usage.summarize_usage(self.state)["dead_weight_count"], 0)
        receipt_file, = receipts.glob("*.md")
        original = receipt_file.read_bytes()
        self.assertEqual(self.checkpoint(payload), "succeeded")
        self.assertEqual(self.receipt(payload["event_id"], *refs, harness="codex"), "succeeded")
        self.assertEqual(self.checkpoint(dict(payload, summary="conflicting content"))["status"], "error")
        self.assertEqual(list(receipts.glob("*.md")), [receipt_file])
        self.assertEqual(receipt_file.read_bytes(), original)
        self.assertEqual(self.rows(), used)

    def test_locked_usage_keeps_checkpoint_receipt_durable_and_replay_recovers(self):
        self.note(self.source, "artemis", "Synthetic public text")
        self.inject({"id": "artemis", "source": self.source})
        payload = {"event_id": "locked-citation", "summary": "Synthetic result", "refs": [self.source]}
        with self.database() as db:
            db.execute("BEGIN EXCLUSIVE")
            self.runner = run_python
            self.assertEqual(self.checkpoint(payload), "succeeded")
            self.runner = run_here
            self.assertEqual(db.execute("SELECT COUNT(*) FROM citations").fetchone()[0], 0)
            db.rollback()

        receipt_file, = (self.vault / "receipts").glob("*.md")
        original = receipt_file.read_bytes()
        with SyncEngine(self.vault, self.state).store._connect() as db:
            row = db.execute("SELECT payload FROM receipts WHERE id=?", (payload["event_id"],)).fetchone()
        self.assertEqual(json.loads(row[0])["summary"], payload["summary"])
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 0, 0)})
        for _ in range(2):
            self.assertEqual(self.checkpoint(payload), "succeeded")
            self.assertEqual(self.rows(), {"artemis": (1, 1, 0, 0, 0)})
            self.assertEqual(receipt_file.read_bytes(), original)

    def test_failed_receipt_submission_does_not_count_a_citation(self):
        self.note(self.source, "artemis", "Synthetic public text")
        engine = SyncEngine(self.vault, self.state)
        receipt = {"event_id": "failed-submission", "summary": "Synthetic result", "refs": [self.source]}
        with patch.object(engine.store, "submit_receipt", side_effect=OSError("fixture submission failed")) as submit:
            result = run_checkpoint(engine, self.vault, self.state, {"receipt": receipt}, harness="claude")
        submit.assert_called_once()
        self.assertEqual(result["steps"]["receipt"]["status"], "error")
        self.assertFalse((self.state / usage.DATABASE).exists())
        self.assertEqual(self.checkpoint(receipt), "succeeded")
        self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})

    def test_receipt_case_alias_counts_the_indexed_note(self):
        source, alias = "knowledge/İstanbul Guide.md", "knowledge/İstanbul guide.md"
        self.note(source, "artemis", "Artemis calibration owner: synthetic note body")
        if not (self.vault / alias).is_file():
            self.skipTest("requires a case-insensitive filesystem")
        self.receipt("alias", alias)
        self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})

    def test_default_internal_visibility_tracks_injection_citation_and_feedback(self):
        explicit, plain = "knowledge/InternalGuide.md", "knowledge/PlainDefault.md"
        private = "knowledge/PrivateSecret.md"
        self.note(explicit, "explicit", "Helios calibration protocol explicit internal note", visibility="internal")
        (self.vault / plain).write_text("# Plain Default\nVega telemetry calibration without frontmatter.\n",
                                        encoding="utf-8", newline="\n")
        self.note(private, "private", "Helios private calibration body", visibility="private")
        self.answer("sync")
        self.assertIn("Helios calibration protocol", self.hook("internal", "t1", "Helios calibration protocol"))
        hint = self.hook("internal", "t2", "yanlış")
        self.assertIn(explicit, hint)
        self.assertNotIn(private, hint)
        self.assertEqual(self.feedback("internal", explicit, "ok")["target"], "explicit")
        self.assertIn("Vega telemetry calibration", self.hook("plain", "p1", "Vega telemetry calibration"))
        self.receipt("cite-1", explicit, plain, private)
        doctor = self.answer("doctor")["note_usage"]
        self.assertEqual((doctor["tracked"], doctor["feedback_totals"]["ok"]), (2, 1))
        rows = self.rows()
        self.assertEqual(rows.pop("explicit"), (1, 1, 1, 0, 0))
        self.assertNotIn("private", rows)
        self.assertEqual(list(rows.values()), [(1, 1, 0, 0, 0)])


class OpeningTest(UsageCase):
    """What SessionStart and doctor say about the counters, and how little they read for it."""

    def test_opening_counts_the_related_note_it_delivers(self):
        self.runner = run_python
        self.two_notes()
        self.assertIn(ARTEMIS, self.hook("session-a", "a1", ARTEMIS_PROMPT, event="SessionStart"))
        self.assertEqual(usage.summarize_usage(self.state)["tracked"], 1)
        self.assertIn(ARTEMIS, self.hook("session-a", "a2", "yanlış"))

    def test_usage_doctor_reads_without_writing_and_hook_fails_open_under_lock(self):
        def tracked():
            return self.answer("doctor")["note_usage"]["tracked"]
        self.two_notes()
        self.assertEqual(tracked(), 0)
        self.assertFalse((self.state / usage.DATABASE).exists())
        self.assertIn("artemis", self.hook("session-a", "a1", ARTEMIS_PROMPT))
        before = self.snapshot()
        for self.runner in (run_here, run_python):
            self.assertEqual(tracked(), 1)
        self.assertEqual(self.snapshot(), before)
        with self.database() as db:
            db.execute("BEGIN EXCLUSIVE")
            self.assertIn("artemis", self.hook("session-a", "a2", ARTEMIS_PROMPT))
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 0, 0)})
        self.assertFalse((self.state / "hook-error.json").exists())

    def test_session_start_reports_notes_marked_wrong_or_stale_and_lists_them(self):
        vega, renamed = "knowledge/Vega.md", "knowledge/private-plan.md"
        self.note(vega, "vega", "Vega telemetry archive: synthetic note body C")
        self.two_notes()
        for session, prompt, target, verdicts in (
                ("session-a", ARTEMIS_PROMPT, ARTEMIS, ("wrong", "stale")),
                ("session-b", ZEPHYR_PROMPT, ZEPHYR, ("wrong", "ok")),
                ("session-c", "Vega telemetry archive", vega, ("wrong",))):
            self.assertIn(target, self.hook(session, session + "-1", prompt))
            for verdict in verdicts:
                self.feedback(session, target, verdict)
        self.note(vega, "vega", "Vega telemetry archive: synthetic note body C", visibility="private")
        self.answer("sync")
        self.assertIn(FLAGGED + " more often than ok: 1. List them with beyin.py feedback --list.",
                      self.opening("first"))
        self.assertEqual(self.answer("feedback", "--list")["notes"],
                         [{"id": "artemis", "source": ARTEMIS, "ok": 0, "wrong": 1, "stale": 1}])

        # The id survives a rename; the new name is one the usage counters reject.
        (self.vault / ARTEMIS).rename(self.vault / renamed)
        self.answer("sync")
        self.assertNotIn(FLAGGED, self.opening("second"))
        self.assertEqual(self.answer("feedback", "--list")["notes"], [])

    def flag(self, count, body=""):
        """count synthetic notes, indexed and marked wrong once; returns their sources."""
        sources = [f"knowledge/Flagged{index:03}.md" for index in range(count)]
        for index, source in enumerate(sources):
            self.note(source, f"flagged{index:03}", f"Flagged synthetic note {index}{body}")
        SyncEngine(self.vault, self.state).sync()
        self.inject(*({"id": f"flagged{index:03}", "source": source, "visibility": "public"}
                      for index, source in enumerate(sources)))
        with self.database() as db, db:
            db.execute("UPDATE notes SET wrong = 1")
        return sources

    def store(self, state=None, vault=None):
        store = beyin_v3.MemoryStore(state or self.state, vault or self.vault, read_only=True)
        self.addCleanup(store.close)
        return store

    def test_session_start_bounds_the_flagged_note_check_and_never_shows_a_partial_count(self):
        # The opening hashes each flagged note's live file (_eligible); it needs a note-count and
        # a byte budget like the learning candidate scan (#1126). Over budget: no count at all.
        limit = usage.OPENING_MAX_FLAGGED_NOTES
        sources = self.flag(limit + 1)
        self.assertNotIn(FLAGGED, self.opening())
        self.assertEqual(len(self.answer("feedback", "--list")["notes"]), limit + 1)  # the manual list stays exact

        reads, original, store = [], Path.read_bytes, self.store()

        def counting(path):
            reads.append(path.name)
            return original(path)

        def flagged(max_notes, max_bytes):
            reads.clear()
            found = usage.flagged_notes(self.state, store, max_notes=max_notes, max_bytes=max_bytes)
            return found, [name for name in reads if name.startswith("Flagged")]
        with patch.object(Path, "read_bytes", counting):
            self.assertEqual(flagged(limit, 10 ** 9), (None, []))
            self.assertEqual(len(flagged(limit + 1, 10 ** 9)[0]), limit + 1)
            total = sum((self.vault / source).stat().st_size for source in sources)
            self.assertEqual(flagged(limit + 1, total - 1), (None, []))
            # A file that grew after the last sync: its index payload is small, the live file is not.
            (self.vault / sources[0]).write_bytes(b"x" * (2 * 1024 * 1024))
            self.assertEqual(flagged(limit + 1, 1024 * 1024), (None, []))

    def test_session_start_omits_the_flagged_count_when_the_notes_exceed_the_byte_budget(self):
        self.flag(1, body=" " + "x" * usage.OPENING_MAX_FLAGGED_BYTES)
        self.assertNotIn(FLAGGED, self.opening())
        self.assertEqual([item["id"] for item in self.answer("feedback", "--list")["notes"]], ["flagged000"])

    def test_a_note_that_grows_after_the_size_check_is_read_only_up_to_the_budget(self):
        # The size check is a stat; the freshness gate opens the file later. A file that grows in
        # between must not be read past the budget, and the result is still no count.
        source, = self.flag(1)
        store, budget, read = self.store(), 64 * 1024, []
        real_read_bytes, real_open, real_policy = Path.read_bytes, open, beyin_v3.MemoryStore._homepage_policy

        def grow_then_policy(self_store, records, available=None):
            (self.vault / source).write_bytes(b"x" * (4 * budget))  # after the size check
            return real_policy(self_store, records, available)

        def counted(path, data):
            if Path(path).name == Path(source).name:
                read.append(len(data))
            return data

        class Counting:
            def __init__(self, handle, path):
                self.handle, self.path = handle, path

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.handle.close()

            def read(self, size=-1):
                return counted(self.path, self.handle.read(size))

        def counting_open(path, mode="r", *args, **kwargs):
            handle = real_open(path, mode, *args, **kwargs)
            return Counting(handle, path) if "b" in mode else handle

        with patch.object(beyin_v3.MemoryStore, "_homepage_policy", grow_then_policy), \
                patch.object(Path, "read_bytes", lambda path: counted(path, real_read_bytes(path))), \
                patch.object(beyin_v3, "open", counting_open, create=True):
            result = usage.flagged_notes(self.state, store, max_notes=8, max_bytes=budget)
        self.assertLessEqual(sum(read), budget + 1)
        self.assertIsNone(result)

    def test_the_opening_flagged_check_skips_a_homepage_dependency_that_reads_the_whole_index(self):
        # A real homepage made by homepage-create (the boundaries fixture) is resolved against the
        # whole index (_homepage_policy -> self._records()); the opening must not start that read.
        import v3_homepage_boundaries_test as fixtures
        fixture = fixtures.HomepageBoundariesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.create()
        fixture.cli("sync")
        store = self.store(fixture.state, fixture.vault)
        page, = [record for record in store._records() if record.get("source") == fixture.page]
        self.assertIsNot(page.get("trusted"), False)  # a valid homepage, not a withheld copy
        self.state = fixture.state
        self.inject(page)
        with self.database() as db, db:
            db.execute("UPDATE notes SET wrong = 1")
        self.assertEqual([item["id"] for item in usage.flagged_notes(self.state, store)], [page["id"]])
        with patch.object(beyin_v3.MemoryStore, "_records", side_effect=AssertionError("whole index read")):
            self.assertIsNone(usage.flagged_notes(self.state, store, max_notes=8, max_bytes=10 ** 6))


if __name__ == "__main__":
    unittest.main()
