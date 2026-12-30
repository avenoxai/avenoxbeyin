"""Feedback follows the revision actually shown, subject to live privacy checks."""
import unicodedata
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import sqlite3
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "template" / ".claude" / "scripts"))
import beyin_v3_usage as u
import beyin_v3_hook
from beyin_v3_checkpoint import run_checkpoint
from beyin_v3_sync import SyncEngine

from v3_package_helpers import ROOT, inherited_env, patient_hook
from v3_in_process import as_text, run_here
from beyin_v3 import MemoryStore


class TestBeyinV3UsageFeedback(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state, self.vault = self.test_dir / "state", self.test_dir / "vault"
        self.state.mkdir()
        self.vault.mkdir()
        self.args = ["--vault", self.vault, "--state", self.state]
        self.env = inherited_env(BEYIN_V3_NO_SPAWN="1", BEYIN_UPDATES_OFF="1", PYTHONIOENCODING="utf-8")

    def rows(self):
        with closing(sqlite3.connect(self.state / u.DATABASE)) as db:
            return {row[0]: row[1:] for row in db.execute("SELECT id, injected, cited, ok, wrong, stale FROM notes")}

    def test_feedback_accepts_current_directory_prefix_on_delivered_paths(self):
        record = dict(id="meeting", source="knowledge/Toplantı notları.md", visibility="internal",
                      revision=1, source_sha256="a" * 64)
        other = dict(id="other", source="archive/Toplantı notları.md")
        u.record_injected(self.state, [record, other], session="session", turn="one")
        for target, verdict in (("./knowledge/Toplantı notları.md", "wrong"),
                                (r".\knowledge\Toplantı notları.md", "stale")):
            with self.subTest(target=target):
                result = u.record_feedback(self.state, target, verdict, session="session")
                self.assertEqual(result["target"], "meeting")
                self.assertEqual(result["feedback"][verdict], 1)
                self.assertEqual(u.version_warnings(self.state, [record]), {"meeting": verdict})
        self.assertEqual(self.rows(), {"meeting": (1, 0, 0, 1, 1), "other": (1, 0, 0, 0, 0)})

    def test_feedback_current_directory_prefix_only_matches_delivered_sources(self):
        record = dict(id="meeting", source="knowledge/meeting.md")
        u.record_injected(self.state, [record], session="session", turn="one")
        for target in ("./meeting", "./meeting.md", "../knowledge/meeting.md", "/knowledge/meeting.md",
                       "./archive/../knowledge/meeting.md", "./knowledge/missing.md"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "tek bir notla"):
                    u.record_feedback(self.state, target, "wrong", session="session")
        self.assertEqual(self.rows(), {"meeting": (1, 0, 0, 0, 0)})

    def test_feedback_finds_a_note_whose_stored_name_is_decomposed(self):
        state = self.state
        stored, typed = (unicodedata.normalize(form, "notes/görüşme özeti.md") for form in ("NFD", "NFC"))
        for source, target, verdict in ((typed, stored, "stale"), (stored, typed.replace("/", "\\"), "wrong")):
            with self.subTest(verdict=verdict):
                record = dict(id=verdict, source=source, visibility="internal", revision=1, source_sha256="a" * 64)
                u.record_injected(state, [record], session=verdict, turn="one")
                result = u.record_feedback(state, target, verdict, session=verdict)
                self.assertTrue(result["success"])
                self.assertEqual((result["target"], result["verdict"], result["feedback"][verdict]), (verdict, verdict, 1))

        records = [{"id": "one", "source": stored}, {"id": "plain", "source": "notes/gorusme ozeti.md"}]
        u.record_injected(state, records, session="session", turn="one")
        for target in (typed, stored, typed.replace("/", "\\")):
            result = u.record_feedback(state, target, "wrong", session="session")
            self.assertEqual(result["target"], "one")
        # Linux can hold both spellings: the exact one wins, and a third spelling of both stays an error.
        u.record_injected(state, [*records, {"id": "two", "source": typed}],
                                       session="session", turn="two")
        for target, note_id in ((stored, "one"), (typed, "two")):
            result = u.record_feedback(state, target, "ok", session="session")
            self.assertEqual(result["target"], note_id)
        mixed = unicodedata.normalize("NFD", "notes/görüşme") + unicodedata.normalize("NFC", " özeti.md")
        with self.assertRaisesRegex(ValueError, "tek bir notla"):
            u.record_feedback(state, mixed, "ok", session="session")

    def test_record_injected_privacy_and_sensitivity(self):
        records = [dict(id="note1", source="knowledge/note1.md", visibility="public", text="SYNTHETIC_NOTE_BODY"),
                   dict(id="note1_int", source="knowledge/int.md", visibility="internal", text="SYNTHETIC_INTERNAL_BODY"),
                   dict(id="implicit", source="knowledge/implicit.md"), dict(id="env", source="knowledge/secret.env"),
                   dict(id="untrusted", source="knowledge/note.md", trusted=False),
                   dict(id="password", source="knowledge/Şifre/Müşteri.md")]
        for index, vis in enumerate(("private", "secret", "untrusted", "shared", "Private", "INTERNAL", None, ["internal"])):
            records.append(dict(id=str(index), source=f"knowledge/{index}.md", visibility=vis))
        for turn in ("one", "two", "one"):
            u.record_injected(self.state, records, session="session", turn=turn)
        self.assertEqual(self.rows(), dict.fromkeys(("note1", "note1_int", "implicit"), (2, 0, 0, 0, 0)))
        raw_db = (self.state / u.DATABASE).read_bytes()
        self.assertNotIn(b"SYNTHETIC_NOTE_BODY", raw_db)
        self.assertNotIn(b"SYNTHETIC_INTERNAL_BODY", raw_db)

    def test_key_and_token_are_sensitive_as_words_not_as_letters(self):
        ordinary = ("kargo.md", "keyword-arastirmasi.md", "Keyif listesi.md", "KEYFİ/harcamalar.md", "jokey-kulubu.md",
                    "keynote.md", "tokenizer.md")
        sensitive = ("key.md", "API-Keys.md", "api_key2.md", "apikey.md", "SSHKey.md", "Keyler/liste.md", "token.md",
                     "Tokenlarım.md", "github-token.md", "accesstoken.md", "mysecrets.md", "wifi-password.md", "prod.env.md")
        for group, turn in ((sensitive, "one"), (ordinary, "two")):
            u.record_injected(self.state, [
                {"id": name, "source": "knowledge/" + name} for name in group], session="session", turn=turn)
        self.assertEqual(set(self.rows()), set(ordinary))

    def test_feedback_on_a_note_the_counters_leave_out_names_the_reason(self):
        ordinary, excluded = "notes/keyword-listesi.md", "notes/api-key-plani.md"
        self.note(ordinary, "ordinary", "Zeytin aramaları: ayda sekiz bin sentetik arama")
        self.note(excluded, "excluded", "Menfez bakımı: her ekim ayında sentetik usta")
        self.ok("sync")

        def refused():
            result = self.cli("feedback", excluded, "wrong", CLAUDE_CODE_SESSION_ID="session")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Adı veya klasörü hassas", result.stderr)
            self.assertNotIn("--session", result.stderr)

        self.assertIn(excluded, self.hook("session", "e-1", "Menfez bakımı"))
        refused()  # nothing was ever counted
        self.assertIn(ordinary, self.hook("session", "e-2", "Zeytin aramaları"))
        refused()  # another note was delivered
        self.assertIn(ordinary, self.hook("session", "e-3", "yanlış"))
        self.ok("feedback", ordinary, "wrong", CLAUDE_CODE_SESSION_ID="session")
        self.assertIn(excluded, self.hook("session", "e-4", "Menfez bakımı"))
        refused()  # this turn delivered nothing that is counted
        self.assertEqual(self.rows(), {"ordinary": (1, 0, 0, 1, 0)})

    def test_hint_word_boundaries_and_paths_above_the_vault(self):
        # On a Mac the temporary folder is /private/...; the note itself has an ordinary name.
        u.record_injected(self.state, [dict(id="one", source="notes/zebra.md")], session="session", turn="one")
        for query in ("doktor bey", "", "   ", "yanlışlık"):
            self.assertFalse(u.feedback_hint(self.state, query, session="session"))
        for query in ("ok", "YANLIŞ", "ESKİ", "DOĞRU"):
            self.assertIn("notes/zebra.md", u.feedback_hint(self.state, query, session="session"))
        for folder in ("private", "token"):
            target = Path(self.state.anchor or "/", folder, "Kasa", "notes", "zebra.md")
            with self.assertRaisesRegex(ValueError, "tek bir notla"):
                u.record_feedback(self.state, str(target), "wrong", session="session")

    def test_dead_weight_window(self):
        now = datetime.now(timezone.utc)
        month = timedelta(days=31)
        def count(at):
            return u.summarize_usage(self.state, now=at)["dead_weight_count"]
        for i in range(19):
            u.record_injected(self.state, [dict(id="note", source="note.md")], session="s",
                              turn=str(i), now=now - month if i < 9 else now)
            if i == 9:
                self.assertEqual(count(now), 0)
        self.assertEqual((count(now), count(now + month)), (1, 0))

    def cli(self, *args, **env):
        return as_text(run_here(ROOT / "scripts/beyin_v3.py", [*self.args, *args], ROOT, self.env | env))

    def ok(self, *args, **env):
        result = self.cli(*args, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def hook(self, session, event_id, prompt, event="UserPromptSubmit", harness="claude"):
        script = patient_hook(self.test_dir, beyin_v3_hook.__file__)
        args = [*self.args, "--harness", harness]
        if harness == "antigravity":
            args.extend(["--event", event])
            payload = dict(conversationId=session, event_id=event_id, invocationNum=0, lastUserInput=prompt)
        else:
            payload = dict(hook_event_name=event, session_id=session, event_id=event_id, prompt=prompt)
        result = run_here(script, args, ROOT, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        if harness == "antigravity":
            return result.stdout.decode("utf-8")
        return json.loads(result.stdout).get("hookSpecificOutput", {}).get("additionalContext", "")

    def note(self, source, note_id, text, visibility="public"):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nid: {note_id}\nvisibility: {visibility}\n---\n{text}\n",
                        encoding="utf-8", newline="\n")

    def snapshot(self):
        return {p.relative_to(self.state): (p.stat().st_mtime_ns, p.read_bytes())
                for p in self.state.rglob("*") if p.is_file()}

    def quartz(self, version):
        query = "Quartz calibration owner"
        self.note("knowledge/Quartz.md", "quartz", f"{query} {version}")
        self.ok("sync")
        return query

    def test_warning_follows_only_the_exact_delivered_revision(self):
        path = "knowledge/Quartz.md"
        prompt = self.quartz("Alpha")
        first = self.hook("first", "open", prompt)
        self.assertIn("Alpha", first)
        self.assertNotIn("local_feedback", first)
        self.ok("feedback", "quartz", "wrong", CLAUDE_CODE_SESSION_ID="first")
        repeat = self.hook("first", "continue", "bunu detaylandır")
        self.assertIn("local_source_refs", repeat)
        self.assertIn('"local_feedback": "wrong"', repeat)
        self.assertIn('"local_feedback": "wrong"', self.hook("other", "read", prompt))
        self.ok("feedback", path, "stale", CLAUDE_CODE_SESSION_ID="other")
        self.assertIn('"local_feedback": "stale"', self.hook("third", "read", prompt))
        self.quartz("Bravo")
        # A delayed verdict about Alpha must not mark Bravo.
        self.ok("feedback", path, "wrong", CLAUDE_CODE_SESSION_ID="third")
        revised = self.hook("first", "new", prompt)
        self.assertIn("Bravo", revised)
        self.assertNotIn("local_feedback", revised)
        self.assertNotIn("Alpha", revised)
        self.ok("feedback", path, "stale", CLAUDE_CODE_SESSION_ID="first")
        self.assertIn('"local_feedback": "stale"', self.hook("first", "again", prompt))
        self.ok("feedback", path, "ok", CLAUDE_CODE_SESSION_ID="first")
        self.assertNotIn("local_feedback", self.hook("first", "restored", prompt))
        raw = (self.state / u.DATABASE).read_bytes()
        for text in (b"Alpha", b"Bravo", prompt.encode()):
            self.assertNotIn(text, raw)

    def test_version_binding_survives_replays_and_older_clients_without_guessing(self):
        original = dict(id="quartz", source="guide.md", revision=1, source_sha256="0" * 64)
        newer = dict(original, revision=2, source_sha256="1" * 64)
        now = datetime.now(timezone.utc)
        for turn, row, at in (("one", original, now), ("two", newer, now),
                              ("one", original, now), ("late", original, now - timedelta(seconds=1))):
            u.record_injected(self.state, [row], session="session", turn=turn, now=at)
        u.record_feedback(self.state, "quartz", "wrong", session="session")
        snapshot = self.snapshot()
        self.assertEqual(u.version_warnings(self.state, [newer]), {"quartz": "wrong"})
        for altered in (original, dict(newer, revision=3), dict(newer, source="other.md"),
                        dict(newer, id="renamed"), dict(newer, source_sha256="0" * 64),
                        dict(newer, private=True), dict(newer, visibility="private"),
                        dict(newer, tags=["gizli"]), dict(newer, trusted=False)):
            self.assertEqual(u.version_warnings(self.state, [altered]), {})
        self.assertEqual(snapshot, self.snapshot())
        # The previous writer knows only turns, not the proof table. Even a
        # same-timestamp update with identical paths must revoke the binding.
        with closing(sqlite3.connect(self.state / u.DATABASE)) as db, db:
            db.execute("UPDATE turns SET targets=targets WHERE session='session'")
        u.record_feedback(self.state, "quartz", "ok", session="session")
        self.assertEqual(u.version_warnings(self.state, [newer]), {"quartz": "wrong"})
        u.record_injected(self.state, [newer], session="session", turn="three", now=now)
        u.record_feedback(self.state, "quartz", "ok", session="session")
        self.assertEqual(u.version_warnings(self.state, [newer]), {})

    def test_forged_feedback_field_is_not_a_local_verdict(self):
        path = self.vault / "guide.md"
        path.write_text("---\nid: guide\nlocal_feedback: wrong\n---\nQuartz calibration owner.", encoding="utf-8")
        self.ok("sync")
        result = self.hook("session", "turn", "Quartz calibration owner")
        self.assertIn("guide.md", result)
        self.assertNotIn("local_feedback", result)

    def test_missed_turn_never_applies_feedback_to_the_previous_delivery(self):
        old = dict(id="ref", source="guide.md", revision=1, source_sha256="a" * 64)
        new = dict(old, revision=2, source_sha256="b" * 64)
        for session in ("busy", "other"):
            u.record_injected(self.state, [old], session=session, turn="a")
        with closing(sqlite3.connect(self.state / u.DATABASE)) as db:
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                u.record_injected(self.state, [new], session="busy", turn="b")
        # A replay of the first delivery is not a fresh binding.
        u.record_injected(self.state, [old], session="busy", turn="a")
        self.assertFalse(u.feedback_hint(self.state, "wrong", session="busy"))
        with self.assertRaises(ValueError):
            u.record_feedback(self.state, "ref", "wrong", session="busy")
        self.assertTrue(u.feedback_hint(self.state, "wrong", session="other"))
        u.record_injected(self.state, [new], session="busy", turn="c")
        u.record_feedback(self.state, "ref", "wrong", session="busy")
        self.assertEqual(u.version_warnings(self.state, [new]), {"ref": "wrong"})
        self.assertFalse(u.version_warnings(self.state, [old]))
        # An out-of-time hook cannot wait for SQLite either.
        u.missed_delivery(self.state, "busy")
        with self.assertRaises(ValueError):
            u.record_feedback(self.state, "ref", "ok", session="busy")

    def test_legacy_deliveries_are_never_assigned_a_version_retroactively(self):
        row = dict(id="ref", source="guide.md", revision=1, source_sha256="a" * 64)
        self.assertEqual(u.version_warnings(self.state, [row]), {})
        self.assertFalse((self.state / u.DATABASE).exists())
        with closing(sqlite3.connect(self.state / u.DATABASE)) as db, db:
            db.execute("CREATE TABLE turns (session TEXT PRIMARY KEY, at REAL NOT NULL, targets TEXT NOT NULL)")
            db.execute("INSERT INTO turns VALUES ('old', 0, ?)", (json.dumps({"ref": "guide.md"}),))
            db.execute("""CREATE TABLE notes (id TEXT PRIMARY KEY, source TEXT NOT NULL, injected INTEGER DEFAULT 0,
                          recent TEXT DEFAULT '[]', cited INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
                          wrong INTEGER DEFAULT 0, stale INTEGER DEFAULT 0, touched REAL NOT NULL)""")
        vote = u.record_feedback(self.state, "ref", "stale", session="old")
        self.assertEqual(vote["feedback"]["stale"], 1)
        self.assertEqual(u.version_warnings(self.state, [row]), {})
        u.record_injected(self.state, [row], turn="first", session="new")
        u.record_feedback(self.state, "ref", "wrong", session="old")
        self.assertEqual(u.version_warnings(self.state, [row]), {})
        u.record_feedback(self.state, "ref", "wrong", session="new")
        self.assertEqual(u.version_warnings(self.state, [row]), {"ref": "wrong"})

    def test_feedback_retention_and_missing_or_corrupt_proof_are_bounded(self):
        rows = [dict(id=str(i), source=f"{i}.md", source_sha256="b" * 64, revision=1) for i in range(4)]
        with patch.object(u, "MAX_ENTRIES", 2):
            for i, row in enumerate(rows):
                u.record_injected(self.state, [row], session=str(i), turn="test")
                u.record_feedback(self.state, row["id"], "wrong", session=str(i))
        self.assertEqual(u.version_warnings(self.state, rows), {"2": "wrong", "3": "wrong"})
        with closing(sqlite3.connect(self.state / u.DATABASE)) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM turn_versions").fetchone()[0], 2)
            db.execute("UPDATE turn_versions SET versions='invalid' WHERE session='3'")
        vote = u.record_feedback(self.state, "3", "ok", session="3")
        self.assertEqual(vote["feedback"]["ok"], 1)
        self.assertEqual(u.version_warnings(self.state, [rows[3]]), {"3": "wrong"})
        u.record_injected(self.state, [], session="3", turn="now-empty")
        with self.assertRaises(ValueError):
            u.record_feedback(self.state, "3", "wrong", session="3")

    def test_only_the_delivered_source_carries_the_warning_under_tight_budgets(self):
        from beyin_v3 import pack_context, render_context
        rows = [dict(id=key, source=key + ".md", text=key + " data " * 200,
                     revision=1, source_sha256="a" * 64) for key in ("first", "other")]
        context = pack_context(rows, budget_chars=8000)
        # An unavailable counter module cannot make frontmatter authoritative.
        unbound = pack_context([dict(rows[0], local_feedback="wrong"), rows[1]], budget_chars=8000)
        self.assertNotIn("local_feedback", render_context(unbound, 5000)[0])
        context.local_feedback = {"other": "wrong"}
        for budget in (200, 512, 900, 1800, 5000):
            with self.subTest(budget=budget):
                text, sent = render_context(context, budget)
                self.assertLessEqual(len(text), budget)
                visible = json.loads(text)["records"] if text else []
                self.assertEqual([r["id"] for r in sent["records"]], [r["id"] for r in visible])
                for record in visible:
                    self.assertEqual(record.get("local_feedback"), "wrong" if record["id"] == "other" else None)
                for record in sent["records"]:
                    self.assertNotIn("local_feedback", record)
        self.assertIn('"local_feedback": "wrong"', text)

    def test_prompt_with_feedback_and_a_new_delivery_keeps_the_hint_target(self):
        prompt = self.quartz("Alpha")
        self.assertIn("Alpha", self.hook("topic", "open", prompt))
        self.quartz("Bravo")
        hint = self.hook("topic", "report", prompt + " wrong")
        self.assertIn("[Hafıza geri bildirimi]", hint)
        self.assertIn("Bravo", hint)
        self.assertEqual(self.rows()["quartz"][0], 2)
        self.ok("feedback", "quartz", "wrong", CLAUDE_CODE_SESSION_ID="topic")
        self.assertNotIn("local_feedback", self.hook("topic", "next", prompt))

    def test_the_session_in_the_hint_works_when_a_receipt_line_follows_it(self):
        self.note("ev.md", "ev", "salon 270 e 340 olabilir ölçü fotosu sarı albüm")
        self.ok("sync")
        self.assertIn("sarı albüm", self.hook("room", "ask", "salon ölçüsü neydi"))
        reply = self.hook("room", "correct", "yanlış ya 370 e 340 salona düzelt")
        self.assertIn("Receipt session=", reply)
        session = reply.split("--session ")[1].split()[0]
        self.ok("feedback", "ev", "wrong", "--session", session)

    def test_hint_rechecks_current_visibility_and_context_preference(self):
        source = "knowledge/Calypso.md"
        query = "Calypso calibration owner"
        self.note(source, "calypso", query)
        self.ok("sync")
        for session in ("blind", "closed", "removed", "untrusted"):
            self.assertIn(source, self.hook(session, session + "1", query))
        prefs = self.vault / ".beyin-preferences.json"
        prefs.write_text('{"context_mode":"off"}', encoding="utf-8")
        self.assertNotIn(source, self.hook("closed", "closed2", "wrong"))
        prefs.unlink()
        # Deliberately skip sync. A path previously seen in a prompt is not
        # authorization to reveal it after its visibility has changed.
        self.note(source, "calypso", query, visibility="private")
        self.assertNotIn(source, self.hook("blind", "blind2", "yanlış"))
        path = self.vault / source
        path.write_text("---\nid: calypso\ntrusted: false\n---\n" + query, encoding="utf-8")
        self.assertNotIn(source, self.hook("untrusted", "untrusted2", "eski"))
        path.unlink()
        self.assertNotIn(source, self.hook("removed", "removed2", "stale"))

    def guides(self):
        artemis, zephyr = "knowledge/Arşiv/İstanbul Rehberi.md", "knowledge/Zephyr Guide.md"
        self.note(artemis, "artemis", "Artemis calibration owner: synthetic inner note")
        self.note(zephyr, "zephyr", "Zephyr propulsion engineer: synthetic outer note")
        self.ok("sync")
        return artemis, zephyr

    def test_interleaved_sessions(self):
        artemis, zephyr = self.guides()
        self.assertIn("artemis", self.hook("session-a", "a1", "Artemis calibration owner"))
        self.assertIn("zephyr", self.hook("session-b", "b1", "Zephyr propulsion engineer"))

        a_hint = self.hook("session-a", "a2", "yanlış")
        b_hint = self.hook("session-b", "b2", "ESKİ")
        self.assertIn(artemis, a_hint)
        self.assertNotIn(zephyr, a_hint)
        self.assertIn(zephyr, b_hint)
        self.assertNotIn(artemis, b_hint)

        before = self.snapshot()
        for target, options, env in (
            (zephyr, (), {"CLAUDE_CODE_SESSION_ID": "session-a"}),
            ("arbitrary prompt", (), {}),
            ("", (), {"CLAUDE_CODE_SESSION_ID": "session-a"}),
            (artemis, ("--session", ""), {"CLAUDE_CODE_SESSION_ID": "session-a"}),
            (artemis, ("--session", "missing"), {"CLAUDE_CODE_SESSION_ID": "session-a"}),
            (artemis, (), {"CLAUDE_CODE_SESSION_ID": "session-a", "PI_SESSION_ID": "session-b"}),
        ):
            with self.subTest(target=target, options=options, env=env):
                wrong_session = self.cli("feedback", target, "stale", *options, **env)
                self.assertNotEqual(wrong_session.returncode, 0)
                self.assertEqual(self.snapshot(), before)
        key = b_hint.split("--session ")[1].split()[0]
        a = self.ok("feedback", artemis.replace("/", "\\"), "wrong", CLAUDE_CODE_SESSION_ID="session-a")
        b = self.ok("feedback", zephyr, "stale", "--session", key, CLAUDE_CODE_SESSION_ID="session-a")
        self.assertEqual((a["target"], b["target"]), ("artemis", "zephyr"))
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 1, 0), "zephyr": (1, 0, 0, 0, 1)})
        self.assertNotIn("[Hafıza geri bildirimi]", self.hook("session-a", "a3", ""))
        self.assertNotIn("[Hafıza geri bildirimi]", self.hook("session-a", "a4", "yanlış"))

    def test_replayed_empty_turn_preserves_later_feedback_target(self):
        _, zephyr = self.guides()
        session = "feedback-replay"
        self.assertIn("artemis", self.hook(session, "first", "Artemis calibration owner"))
        self.hook(session, "empty-1", "")
        self.hook(session, "empty-2", "")
        self.assertIn("zephyr", self.hook(session, "latest", "Zephyr propulsion engineer"))
        self.hook(session, "empty-2", "")
        self.assertIn(zephyr, self.hook(session, "hint", "yanlış"))

        result = self.ok("feedback", "zephyr", "ok", CLAUDE_CODE_SESSION_ID=session)
        self.assertEqual(result["feedback"]["ok"], 1)

        before = (self.state / u.DATABASE).read_bytes()
        self.hook("untracked-session", "u-empty", "")
        self.assertEqual((self.state / u.DATABASE).read_bytes(), before)
        self.assertFalse(list(self.state.glob("feedback-gap-*")))

    def test_feedback_uses_the_only_session_and_refuses_ambiguous_nested_clients(self):
        artemis, zephyr = self.guides()
        self.assertIn(zephyr, self.hook("outer", "c1", "Zephyr propulsion engineer"))
        for count, (harness, key, target) in enumerate((
                ("antigravity", "ANTIGRAVITY_CONVERSATION_ID", artemis),
                ("opencode", "OPENCODE_SESSION_ID", zephyr)), 1):
            with self.subTest(harness=harness):
                session = "ses_" + harness
                if harness == "antigravity":
                    start = self.hook(session, "s", "merhaba", "SessionStart", harness)
                    self.assertNotIn("synthetic inner note", start)
                    event = "PreInvocation"
                else:
                    event = "UserPromptSubmit"
                delivery = self.hook(session, "p" + session, "Artemis calibration owner", event, harness)
                self.assertIn("synthetic inner note" if harness == "antigravity" else artemis, delivery)
                before = self.snapshot()
                ambiguous = self.cli("feedback", target, "ok", CLAUDE_CODE_SESSION_ID="outer", **{key: session})
                self.assertNotEqual(ambiguous.returncode, 0)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.ok("feedback", artemis, "ok", **{key: session})["target"], "artemis")
                self.assertEqual(self.rows(), {"artemis": (count, 0, count, 0, 0), "zephyr": (1, 0, 0, 0, 0)})

    def test_unresolved_session_fails_without_writing(self):
        self.state.rmdir()
        for args, reason in (((), "--session"), (("--session", "missing"), "oturum")):
            result = self.cli("feedback", "not-a-note", "wrong", *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(reason, result.stderr)
            self.assertFalse(self.state.exists())

    def checkpoint_receipt(self, receipt, *flags):
        request = Path(self.test_dir) / "checkpoint.json"
        request.write_text(json.dumps({"receipt": receipt}), encoding="utf-8")
        result = self.ok("checkpoint", "--file", str(request), "--harness", "claude", *flags)
        return result["steps"]["receipt"]

    def test_checkpoint_cites_eligible_notes_once_across_receipt_paths(self):
        public, private, sensitive = "knowledge/Arşiv/İstanbul Rehberi.md", "knowledge/Özel Not.md", "knowledge/Şifre/Deneme.md"
        self.note(public, "artemis", "Synthetic public text")
        self.note(private, "veiled", "Synthetic private text", "private")
        self.note(sensitive, "sensitive", "Synthetic sensitive body")
        for turn in range(10):
            u.record_injected(self.state, [dict(id="artemis", source=public)], session="citation", turn=str(turn))
        unused = {"artemis": (10, 0, 0, 0, 0)}
        self.assertEqual(u.summarize_usage(self.state)["dead_weight_count"], 1)
        payload = {"event_id": "checkpoint-citation", "summary": "Synthetic result",
                   "refs": [public, public, private, sensitive]}
        receipts = self.vault / "receipts"

        self.assertEqual(self.checkpoint_receipt(payload, "--dry-run"), "planned")
        self.assertEqual(self.checkpoint_receipt(dict(payload, summary=""))["status"], "error")
        self.assertFalse(list(receipts.glob("*.md")))
        self.assertEqual(self.rows(), unused)

        self.assertEqual(self.checkpoint_receipt(payload), "succeeded")
        used = {"artemis": (10, 1, 0, 0, 0)}
        self.assertEqual(self.rows(), used)
        self.assertEqual(u.summarize_usage(self.state)["dead_weight_count"], 0)
        receipt_file, = receipts.glob("*.md")
        original = receipt_file.read_bytes()
        self.assertEqual(self.checkpoint_receipt(payload), "succeeded")
        for harness in ("claude", "codex"):
            receipt = self.ok("receipt", "--harness", harness, "--event-id", payload["event_id"],
                              "--summary", payload["summary"], *[arg for ref in payload["refs"] for arg in ("--ref", ref)])
            self.assertEqual(receipt["status"], "succeeded")
        self.assertEqual(list(receipts.glob("*.md")), [receipt_file])
        self.assertEqual(receipt_file.read_bytes(), original)
        self.assertEqual(self.rows(), used)
        self.assertEqual(self.checkpoint_receipt(dict(payload, summary="conflicting content"))["status"], "error")
        self.assertEqual(self.rows(), used)

        # First submission by the standalone command must filter the same references.
        for _ in range(2):
            self.ok("receipt", "--harness", "claude", "--event-id", "standalone", "--summary", "Fixture",
                    "--ref", public, "--ref", public, "--ref", private, "--ref", sensitive)
        self.assertEqual(self.rows(), {"artemis": (10, 2, 0, 0, 0)})

    def test_locked_usage_keeps_checkpoint_receipt_durable_and_replay_recovers(self):
        source = "knowledge/Artemis.md"
        self.note(source, "artemis", "Synthetic public text")
        u.record_injected(self.state, [{"id": "artemis", "source": source}],
                                       session="citation-session", turn="1")
        payload = {"event_id": "locked-citation", "summary": "Synthetic result", "refs": [source]}
        with closing(sqlite3.connect(self.state / u.DATABASE)) as db:
            db.execute("BEGIN EXCLUSIVE")
            self.assertEqual(self.checkpoint_receipt(payload), "succeeded")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM citations").fetchone()[0], 0)

        receipt_file, = (self.vault / "receipts").glob("*.md")
        original = receipt_file.read_bytes()
        engine = SyncEngine(self.vault, self.state)
        with engine.store._connect() as db:
            row = db.execute("SELECT payload FROM receipts WHERE id=?", (payload["event_id"],)).fetchone()
        self.assertEqual(json.loads(row[0])["summary"], payload["summary"])
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 0, 0)})
        for _ in range(2):
            self.assertEqual(self.checkpoint_receipt(payload), "succeeded")
            self.assertEqual(self.rows(), {"artemis": (1, 1, 0, 0, 0)})
            self.assertEqual(receipt_file.read_bytes(), original)

    def test_failed_receipt_submission_does_not_count_a_citation(self):
        source = "knowledge/Artemis.md"
        self.note(source, "artemis", "Synthetic public text")
        engine = SyncEngine(self.vault, self.state)
        req = {"receipt": {"event_id": "failed-submission", "summary": "Synthetic result", "refs": [source]}}
        with patch.object(engine.store, "submit_receipt", side_effect=OSError("fixture submission failed")) as submit:
            result = run_checkpoint(engine, self.vault, self.state, req, harness="claude")
        submit.assert_called_once()
        self.assertEqual(result["steps"]["receipt"]["status"], "error")
        usage_db = self.state / u.DATABASE
        self.assertFalse(usage_db.exists())
        self.assertEqual(self.checkpoint_receipt(req["receipt"]), "succeeded")
        self.assertTrue(usage_db.is_file(), "successful replay should record the citation")
        self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})

    def test_receipt_case_alias_counts_the_indexed_note(self):
        source = "knowledge/İstanbul Guide.md"
        alias = "knowledge/İstanbul guide.md"
        self.note(source, "artemis", "Artemis calibration owner: synthetic note body")
        if not (self.vault / alias).is_file():
            self.skipTest("requires a case-insensitive filesystem")
        self.ok("receipt", "--harness", "claude", "--event-id", "alias", "--summary", "Fixture",
                          "--ref", alias)
        self.assertEqual(u.summarize_usage(self.state)["tracked"], 1)
        self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})

    def test_opening_counts_delivery_doctor_is_read_only_and_lock_does_not_block_hook(self):
        source, query = "knowledge/Artemis.md", "Artemis calibration owner"
        self.note(source, "artemis", query + ": synthetic note body")
        self.ok("sync")
        self.assertEqual(self.ok("doctor")["note_usage"]["tracked"], 0)
        path = self.state / u.DATABASE
        self.assertFalse(path.exists())
        self.assertIn(source, self.hook("s", "a", query, event="SessionStart"))
        self.assertIn(source, self.hook("s", "b", "yanlış"))
        before = self.snapshot()
        self.assertEqual(self.ok("doctor")["note_usage"]["tracked"], 1)
        self.assertEqual(self.snapshot(), before)
        with closing(sqlite3.connect(path)) as db:
            db.execute("BEGIN EXCLUSIVE")
            self.assertIn("artemis", self.hook("s", "c", query))
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 0, 0)})
        self.assertFalse((self.state / "hook-error.json").exists())

    def test_session_start_reports_notes_marked_wrong_or_stale_and_lists_them(self):
        # A note marked wrong was delivered unchanged and only doctor showed a total (#786, #787).
        artemis, zephyr, vega = "knowledge/Artemis.md", "knowledge/Zephyr.md", "knowledge/Vega.md"
        self.note(artemis, "artemis", "Artemis calibration owner: synthetic note body A")
        self.note(zephyr, "zephyr", "Zephyr propulsion engineer: synthetic note body B")
        self.note(vega, "vega", "Vega telemetry archive: synthetic note body C")
        self.ok("sync")
        for session, prompt, target, verdicts in (
                ("session-a", "Artemis calibration owner", artemis, ("wrong", "stale")),
                ("session-b", "Zephyr propulsion engineer", zephyr, ("wrong", "ok")),
                ("session-c", "Vega telemetry archive", vega, ("wrong",))):
            self.assertIn(target, self.hook(session, session + "-1", prompt))
            for verdict in verdicts:
                self.ok("feedback", target, verdict, CLAUDE_CODE_SESSION_ID=session)
        self.note(vega, "vega", "Vega telemetry archive: synthetic note body C", visibility="private")
        self.ok("sync")

        opening = self.hook("session-d", "d-1", "", event="SessionStart")
        self.assertIn("wrong or stale more often than ok: 1", opening)
        self.assertIn("feedback --list", opening)
        listed = self.ok("feedback", "--list")
        self.assertEqual(listed["notes"],
                         [{"id": "artemis", "source": artemis, "ok": 0, "wrong": 1, "stale": 1}])

    def flag(self, count, body=""):
        sources = [f"knowledge/Flagged{index:03}.md" for index in range(count)]
        for index, source in enumerate(sources):
            self.note(source, f"flagged{index:03}", f"Flagged synthetic note {index}{body}")
        SyncEngine(self.vault, self.state).sync()
        records = [{"id": f"flagged{index:03}", "source": source, "visibility": "public"}
                   for index, source in enumerate(sources)]
        u.record_injected(self.state, records, session="session", turn="one")
        with closing(sqlite3.connect(self.state / u.DATABASE)) as db, db:
            db.execute("UPDATE notes SET wrong = 1")
        return sources

    def test_session_start_bounds_the_flagged_note_check_and_never_shows_a_partial_count(self):
        # #1126. Reject the entire set before reading a live note on either budget overrun.
        limit = u.OPENING_MAX_FLAGGED_NOTES
        sources = self.flag(limit + 1)
        self.assertNotIn("feedback --list", self.hook("s", "open", "", event="SessionStart"))
        self.assertEqual(len(self.ok("feedback", "--list")["notes"]), limit + 1)
        store = self.enterContext(closing(MemoryStore(self.state, self.vault, read_only=True)))
        exact = u.flagged_notes(self.state, store, max_notes=limit + 1, max_bytes=10 ** 9)
        self.assertEqual(len(exact), limit + 1)
        total = sum((self.vault / source).stat().st_size for source in sources)
        with patch.object(MemoryStore, "_eligible", side_effect=AssertionError("read past budget")):
            for n, size in ((limit, 10 ** 9), (limit + 1, total - 1)):
                self.assertIsNone(u.flagged_notes(self.state, store, max_notes=n, max_bytes=size))
            (self.vault / sources[0]).write_bytes(b"x" * (2 * 1024 * 1024))
            self.assertIsNone(u.flagged_notes(self.state, store, max_notes=limit + 1, max_bytes=1024 * 1024))

    def test_growth_after_stat_still_respects_byte_budget(self):
        import beyin_v3
        source, = self.flag(1)
        note = self.vault / source
        store = self.enterContext(closing(MemoryStore(self.state, self.vault, read_only=True)))
        budget, sizes = 64 * 1024, []
        original = MemoryStore._homepage_policy

        def grow(*args, **kwargs):
            note.write_bytes(b"x" * (4 * budget))
            return original(*args, **kwargs)

        def measured(path, mode="r", *args, **kwargs):
            handle = open(path, mode, *args, **kwargs)
            if "b" in mode and Path(path).name == note.name:
                read = handle.read
                def counted(*args):
                    data = read(*args)
                    sizes.append(len(data))
                    return data
                handle.read = counted
            return handle

        with (patch.object(MemoryStore, "_homepage_policy", grow), patch.object(Path, "open", measured),
              patch.object(beyin_v3, "open", measured, create=True)):
            self.assertIsNone(u.flagged_notes(self.state, store, max_notes=8, max_bytes=budget))
        self.assertLessEqual(sum(sizes), budget + 1)

    def test_the_opening_flagged_check_skips_a_homepage_dependency_that_reads_the_whole_index(self):
        # A real homepage made by homepage-create (the boundaries fixture) is resolved against the
        # whole index (_homepage_policy -> self._records()); the opening must not start that read.
        import v3_homepage_boundaries_test as fixtures
        fixture = fixtures.HomepageBoundariesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.create()
        fixture.cli("sync")
        store = self.enterContext(closing(MemoryStore(fixture.state, fixture.vault, read_only=True)))
        page, = [record for record in store._records() if record.get("source") == fixture.page]
        self.assertIsNot(page.get("trusted"), False)  # a valid homepage, not a withheld copy
        u.record_injected(fixture.state, [page], session="session", turn="one")
        with closing(sqlite3.connect(fixture.state / u.DATABASE)) as db, db:
            db.execute("UPDATE notes SET wrong = 1")
        self.assertEqual([item["id"] for item in u.flagged_notes(fixture.state, store)], [page["id"]])
        with patch.object(MemoryStore, "_records", side_effect=AssertionError("whole index read")):
            self.assertIsNone(u.flagged_notes(fixture.state, store, max_notes=8, max_bytes=10 ** 6))

    def test_session_start_omits_the_flagged_count_when_the_notes_exceed_the_byte_budget(self):
        self.flag(1, body=" " + "x" * u.OPENING_MAX_FLAGGED_BYTES)
        opening = self.hook("session-p", "p-1", "", event="SessionStart")
        self.assertNotIn("Notes marked wrong or stale", opening)
        listed = self.ok("feedback", "--list")
        self.assertEqual([item["id"] for item in listed["notes"]], ["flagged000"])

    def test_flagged_note_renamed_to_a_name_usage_never_tracks_is_not_listed(self):
        # The id survives a rename; the new name is one the usage counters reject.
        ordinary, renamed = "knowledge/Ordinary.md", "knowledge/private-plan.md"
        self.note(ordinary, "ordinary", "Ordinary harbor schedule: synthetic note body", visibility="internal")
        self.ok("sync")
        self.assertIn(ordinary, self.hook("session-a", "a-1", "Ordinary harbor schedule"))
        self.ok("feedback", ordinary, "wrong", CLAUDE_CODE_SESSION_ID="session-a")
        self.assertEqual(self.ok("feedback", "--list")["notes"],
                         [{"id": "ordinary", "source": ordinary, "ok": 0, "wrong": 1, "stale": 0}])
        (self.vault / ordinary).unlink()
        self.note(renamed, "ordinary", "Ordinary harbor schedule: synthetic note body", visibility="internal")
        self.ok("sync")

        opening = self.hook("session-b", "b-1", "", event="SessionStart")
        self.assertNotIn("Notes marked wrong or stale", opening)
        listed = self.ok("feedback", "--list")
        self.assertEqual(listed["notes"], [])

    def test_retired_and_superseded_flagged_notes_leave_opening_and_list(self):
        active, archived, replaced = "knowledge/Active.md", "knowledge/Archived.md", "knowledge/Replaced.md"
        for source, nid, body in (
                (active, "active-one", "Cobalt turbine active manual body"),
                (archived, "arch-one", "Quartz archive checklist body"),
                (replaced, "repl-one", "Topaz legacy protocol body")):
            self.note(source, nid, body)
        self.ok("sync")
        for session, query, target in (
                ("s-act", "Cobalt turbine active manual", active),
                ("s-arc", "Quartz archive checklist", archived),
                ("s-rep", "Topaz legacy protocol", replaced)):
            self.assertIn(target, self.hook(session, session + "-1", query))
            self.ok("feedback", target, "wrong", CLAUDE_CODE_SESSION_ID=session)
        self.assertEqual({item["id"] for item in self.ok("feedback", "--list")["notes"]},
                         {"active-one", "arch-one", "repl-one"})
        self.assertIn("wrong or stale more often than ok: 3", self.hook("s-open-1", "o1", "", event="SessionStart"))

        (self.vault / archived).write_text(
            "---\nid: arch-one\ndurum: arşivlendi\n---\nQuartz archive checklist body\n",
            encoding="utf-8", newline="\n")
        (self.vault / "knowledge/Replacement.md").write_text(
            "---\nid: repl-two\nsupersedes: [repl-one]\n---\nTopaz current protocol body\n",
            encoding="utf-8", newline="\n")
        # An index larger than the opening's budget still gets its count, without reading all of it.
        self.note("knowledge/Long.md", "long", "x" * u.OPENING_MAX_FLAGGED_BYTES)
        self.ok("sync")

        self.assertEqual(self.ok("feedback", "--list")["notes"],
                         [{"id": "active-one", "source": active, "ok": 0, "wrong": 1, "stale": 0}])
        self.assertIn("wrong or stale more often than ok: 1", self.hook("s-open-2", "o2", "", event="SessionStart"))

        store = self.enterContext(closing(MemoryStore(self.state, self.vault, read_only=True)))
        with patch.object(MemoryStore, "_records", side_effect=AssertionError("read past byte budget")):
            self.assertIsNone(u.flagged_notes(self.state, store, max_notes=8, max_bytes=10))
            self.assertEqual([item["id"] for item in u.flagged_notes(self.state, store, max_notes=8, max_bytes=10 ** 5)],
                             ["active-one"])

    def test_default_internal_visibility_tracks_injection_citation_and_feedback(self):
        internal, plain, private = "knowledge/InternalGuide.md", "knowledge/PlainDefault.md", "knowledge/PrivateSecret.md"
        self.note(internal, "int-explicit", "Helios calibration protocol explicit internal note", visibility="internal")
        (self.vault / plain).write_text("# Plain Default\nVega telemetry calibration without frontmatter.\n",
                                                    encoding="utf-8", newline="\n")
        self.note(private, "priv-note", "Helios private calibration body", visibility="private")
        self.ok("sync")

        for session, query in (("sess-int", "Helios calibration protocol"), ("sess-plain", "Vega telemetry calibration")):
            self.assertIn(query, self.hook(session, "first", query))
        hint = self.hook("sess-int", "t2", "yanlış")
        self.assertIn(internal, hint)
        self.assertNotIn(private, hint)
        self.assertEqual(self.ok("feedback", internal, "ok", CLAUDE_CODE_SESSION_ID="sess-int")["target"], "int-explicit")
        self.ok("receipt", "--harness", "claude", "--event-id", "int-cite-1",
                      "--summary", "Used internal and plain default notes",
                      "--ref", internal, "--ref", plain, "--ref", private)

        doctor = self.ok("doctor")["note_usage"]
        self.assertEqual((doctor["tracked"], doctor["feedback_totals"]["ok"]), (2, 1))
        rows = self.rows()
        self.assertEqual(rows["int-explicit"], (1, 1, 1, 0, 0))
        self.assertNotIn("priv-note", rows)
        self.assertEqual([vals for nid, vals in rows.items() if nid != "int-explicit"], [(1, 1, 0, 0, 0)])

    def test_budgeted_flagged_notes_does_not_falsely_drop_note_on_ambiguous_supersedes(self):
        plan_a = "notes/a/plan.md"
        plan_b = "notes/b/plan.md"
        plan_new = "notes/new.md"
        self.note(plan_a, "plan-a", "Granite docking timetable alpha protocol")
        self.note(plan_b, "plan-b", "Basalt harbor timetable beta protocol")
        (self.vault / plan_new).write_text(
            "---\nid: plan-new\nsupersedes: [plan]\n---\nUpdated plan replacement note.\n",
            encoding="utf-8", newline="\n",
        )
        self.ok("sync")
        self.assertIn(plan_a, self.hook("sess-amb", "a-1", "Granite docking timetable alpha"))
        self.ok("feedback", plan_a, "wrong", CLAUDE_CODE_SESSION_ID="sess-amb")

        store = self.enterContext(closing(MemoryStore(self.state, self.vault, read_only=True)))
        self.assertEqual([item["id"] for item in u.flagged_notes(self.state, store)], ["plan-a"])
        self.assertEqual(
            [item["id"] for item in u.flagged_notes(self.state, store, max_notes=8, max_bytes=10 ** 5)],
            ["plan-a"],
        )
        self.assertIn("wrong or stale more often than ok: 1", self.hook("sess-open-amb", "o-1", "", event="SessionStart"))

        self.note("knowledge/Long.md", "long", "x" * u.OPENING_MAX_FLAGGED_BYTES)
        self.ok("sync")
        with patch.object(MemoryStore, "_records", side_effect=AssertionError("whole index read")):
            self.assertIsNone(u.flagged_notes(self.state, store, max_notes=8, max_bytes=10 ** 5))


if __name__ == "__main__":
    unittest.main()
