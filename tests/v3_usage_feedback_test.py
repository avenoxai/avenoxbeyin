# -*- coding: utf-8 -*-
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import shutil
import sqlite3
import subprocess
import sys
import unicodedata
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "template" / ".claude" / "scripts"))
import beyin_v3_usage
import beyin_v3_hook
from beyin_v3_checkpoint import run_checkpoint
from beyin_v3_sync import SyncEngine

from tests.v3_package_helpers import allow_repeats, inherited_env, patient_hook

class TestBeyinV3UsageFeedback(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.state_path = Path(self.test_dir) / "state"
        self.state_path.mkdir(parents=True, exist_ok=True)
        self.vault_path = Path(self.test_dir) / "vault"
        self.vault_path.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def rows(self):
        with closing(sqlite3.connect(self.state_path / beyin_v3_usage.DATABASE)) as db:
            return {row[0]: row[1:] for row in db.execute("SELECT id, injected, cited, ok, wrong, stale FROM notes")}

    def test_record_injected_privacy_and_sensitivity(self):
        records = [
            {"id": "note1", "source": "knowledge/note1.md", "visibility": "public", "text": "SYNTHETIC_NOTE_BODY"},
            {"id": "note1_int", "source": "knowledge/note1_internal.md", "visibility": "internal", "text": "SYNTHETIC_INTERNAL_BODY"},
            {"id": "note2", "source": "knowledge/secret.env", "visibility": "public"},
            {"id": "note3", "source": "knowledge/note3.md", "visibility": "private"},
            {"id": "note4", "source": "knowledge/note4.md", "trusted": False},
            {"id": "note5", "source": "knowledge/Şifre/Müşteri.md"},
            {"id": "note6", "source": "knowledge/note6.md", "visibility": "secret"},
            {"id": "note7", "source": "knowledge/note7.md", "visibility": "untrusted"},
        ]
        for turn in ("one", "two", "one"):
            beyin_v3_usage.record_injected(self.state_path, records, session="session", turn=turn)
        self.assertEqual(self.rows(), {"note1": (2, 0, 0, 0, 0), "note1_int": (2, 0, 0, 0, 0)})
        raw_db = (self.state_path / beyin_v3_usage.DATABASE).read_bytes()
        self.assertNotIn(b"SYNTHETIC_NOTE_BODY", raw_db)
        self.assertNotIn(b"SYNTHETIC_INTERNAL_BODY", raw_db)

    def test_key_and_token_are_sensitive_as_words_not_as_letters(self):
        ordinary = ("kargo.md", "keyword-arastirmasi.md", "Keyif listesi.md", "KEYFİ/harcamalar.md", "jokey-kulubu.md",
                    "keynote.md", "tokenizer.md")
        sensitive = ("key.md", "API-Keys.md", "api_key2.md", "apikey.md", "SSHKey.md", "Keyler/liste.md", "token.md",
                     "Tokenlarım.md", "github-token.md", "accesstoken.md", "mysecrets.md", "wifi-password.md", "prod.env.md")
        for group, turn in ((sensitive, "one"), (ordinary, "two")):
            beyin_v3_usage.record_injected(self.state_path, [
                {"id": name, "source": "knowledge/" + name} for name in group], session="session", turn=turn)
        self.assertEqual(set(self.rows()), set(ordinary))

    def test_feedback_on_a_note_the_counters_leave_out_names_the_reason(self):
        ordinary, excluded = "notes/keyword-listesi.md", "notes/api-key-plani.md"
        self.note(ordinary, "ordinary", "Zeytin aramaları: ayda sekiz bin sentetik arama")
        self.note(excluded, "excluded", "Menfez bakımı: her ekim ayında sentetik usta")
        self.assertEqual(self.cli("sync").returncode, 0)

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
        result = self.cli("feedback", ordinary, "wrong", CLAUDE_CODE_SESSION_ID="session")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(excluded, self.hook("session", "e-4", "Menfez bakımı"))
        refused()  # this turn delivered nothing that is counted
        self.assertEqual(self.rows(), {"ordinary": (1, 0, 0, 1, 0)})

    def test_a_full_path_is_not_refused_for_the_words_above_the_vault(self):
        # On a Mac the temporary folder is /private/...; the note itself has an ordinary name.
        beyin_v3_usage.record_injected(self.state_path, [{"id": "one", "source": "notes/zebra.md"}],
                                       session="session", turn="one")
        for folder in ("private", "token"):
            target = Path(self.state_path.anchor or "/", folder, "Kasa", "notes", "zebra.md")
            with self.assertRaisesRegex(ValueError, "tek bir notla"):
                beyin_v3_usage.record_feedback(self.state_path, str(target), "wrong", session="session")

    def test_feedback_finds_a_note_whose_stored_name_is_decomposed(self):
        # The same visible path: other programs and archives can store NFD, a keyboard types NFC.
        stored, typed = (unicodedata.normalize(form, "notes/görüşme özeti.md") for form in ("NFD", "NFC"))
        self.assertNotEqual(stored, typed)
        records = [{"id": "one", "source": stored}, {"id": "plain", "source": "notes/gorusme ozeti.md"}]
        beyin_v3_usage.record_injected(self.state_path, records, session="session", turn="one")
        for target in (typed, stored, typed.replace("/", "\\")):
            result = beyin_v3_usage.record_feedback(self.state_path, target, "wrong", session="session")
            self.assertEqual(result["target"], "one")
        # Linux can hold both spellings: the exact one wins, and a third spelling of both stays an error.
        beyin_v3_usage.record_injected(self.state_path, [*records, {"id": "two", "source": typed}],
                                       session="session", turn="two")
        for target, note_id in ((stored, "one"), (typed, "two")):
            result = beyin_v3_usage.record_feedback(self.state_path, target, "ok", session="session")
            self.assertEqual(result["target"], note_id)
        mixed = unicodedata.normalize("NFD", "notes/görüşme") + unicodedata.normalize("NFC", " özeti.md")
        with self.assertRaisesRegex(ValueError, "tek bir notla"):
            beyin_v3_usage.record_feedback(self.state_path, mixed, "ok", session="session")

    def test_unknown_or_malformed_visibility_stays_out_of_counters(self):
        records = [
            {"id": "implicit", "source": "knowledge/implicit.md"},
            {"id": "shared", "source": "knowledge/shared.md", "visibility": "shared"},
            {"id": "upper", "source": "knowledge/upper.md", "visibility": "Private"},
            {"id": "upper_internal", "source": "knowledge/upper_internal.md", "visibility": "INTERNAL"},
            {"id": "empty", "source": "knowledge/empty.md", "visibility": None},
            {"id": "listed", "source": "knowledge/listed.md", "visibility": ["internal"]},
        ]
        beyin_v3_usage.record_injected(self.state_path, records, session="session", turn="one")
        self.assertEqual(self.rows(), {"implicit": (1, 0, 0, 0, 0)})

    def test_dead_weight_count_summarize_window(self):
        now = datetime.now(timezone.utc)
        note = [{"id": "note1", "source": "note1.md"}]
        for turn in range(9):
            beyin_v3_usage.record_injected(self.state_path, note, session="session", turn=str(turn),
                                           now=now - timedelta(days=31))
        beyin_v3_usage.record_injected(self.state_path, note, session="session", turn="latest", now=now)
        self.assertEqual(beyin_v3_usage.summarize_usage(self.state_path, now=now)["dead_weight_count"], 0)
        for turn in range(9):
            beyin_v3_usage.record_injected(self.state_path, note, session="session", turn=f"new-{turn}", now=now)
        self.assertEqual(beyin_v3_usage.summarize_usage(self.state_path, now=now)["dead_weight_count"], 1)
        self.assertEqual(beyin_v3_usage.summarize_usage(
            self.state_path, now=now + timedelta(days=31))["dead_weight_count"], 0)

    def test_feedback_hint_word_boundaries(self):
        beyin_v3_usage.record_injected(self.state_path, [{"id": "note1", "source": "knowledge/note1.md"}],
                                       session="session", turn="one")
        for query in ("doktor bey", "", "   ", "yanlışlık"):
            self.assertFalse(beyin_v3_usage.feedback_hint(self.state_path, query, session="session"))
        for query in ("ok", "YANLIŞ", "ESKİ", "DOĞRU"):
            self.assertIn("knowledge/note1.md", beyin_v3_usage.feedback_hint(self.state_path, query, session="session"))

    def cli(self, *args, **env):
        script = Path(__file__).resolve().parents[1] / "scripts/beyin_v3.py"
        return subprocess.run(
            [sys.executable, str(script), "--vault", str(self.vault_path), "--state", str(self.state_path), *args],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
            env=inherited_env(BEYIN_UPDATES_OFF="1", PYTHONIOENCODING="utf-8", **{"CODEX_THREAD_ID": "", **env}),
        )

    def hook(self, session, event_id, prompt, event="UserPromptSubmit", harness="claude"):
        allow_repeats(self.state_path)
        script = patient_hook(self.vault_path.parent, beyin_v3_hook.__file__)
        payload = {"hook_event_name": event, "session_id": session,
                   "event_id": event_id, "prompt": prompt}
        result = subprocess.run(
            [sys.executable, str(script), "--vault", str(self.vault_path), "--state", str(self.state_path),
             "--harness", harness],
            input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=60,
            env=inherited_env(BEYIN_V3_NO_SPAWN="1", BEYIN_UPDATES_OFF="1", PYTHONIOENCODING="utf-8"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout).get("hookSpecificOutput", {}).get("additionalContext", "")

    def note(self, source, note_id, text, visibility="public"):
        path = self.vault_path / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nid: {note_id}\nvisibility: {visibility}\n---\n{text}\n",
                        encoding="utf-8", newline="\n")

    def snapshot(self):
        return {p.relative_to(self.state_path): (p.stat().st_mtime_ns, p.read_bytes())
                for p in self.state_path.rglob("*") if p.is_file()}

    def test_warning_follows_only_the_exact_delivered_revision(self):
        path = "knowledge/Quartz.md"
        prompt = "Quartz calibration owner"
        self.note(path, "quartz", prompt + " Alpha")
        self.assertEqual(self.cli("sync").returncode, 0)
        first = self.hook("first", "open", prompt)
        self.assertIn("Alpha", first)
        self.assertNotIn("local_feedback", first)
        self.assertEqual(self.cli("feedback", "quartz", "wrong", CLAUDE_CODE_SESSION_ID="first").returncode, 0)
        repeat = self.hook("first", "continue", "bunu detaylandır")
        self.assertIn("local_source_refs", repeat)
        self.assertIn('"local_feedback": "wrong"', repeat)
        self.assertIn('"local_feedback": "wrong"', self.hook("other", "read", prompt))
        self.assertEqual(self.cli("feedback", path, "stale", CLAUDE_CODE_SESSION_ID="other").returncode, 0)
        self.assertIn('"local_feedback": "stale"', self.hook("third", "read", prompt))
        self.note(path, "quartz", prompt + " Bravo")
        self.assertEqual(self.cli("sync").returncode, 0)
        # A delayed verdict about Alpha must not mark Bravo.
        self.assertEqual(self.cli("feedback", path, "wrong", CLAUDE_CODE_SESSION_ID="third").returncode, 0)
        revised = self.hook("first", "new", prompt)
        self.assertIn("Bravo", revised)
        self.assertNotIn("local_feedback", revised)
        self.assertNotIn("Alpha", revised)
        self.assertEqual(self.cli("feedback", path, "stale", CLAUDE_CODE_SESSION_ID="first").returncode, 0)
        self.assertIn('"local_feedback": "stale"', self.hook("first", "again", prompt))
        self.assertEqual(self.cli("feedback", path, "ok", CLAUDE_CODE_SESSION_ID="first").returncode, 0)
        self.assertNotIn("local_feedback", self.hook("first", "restored", prompt))
        raw = (self.state_path / beyin_v3_usage.DATABASE).read_bytes()
        self.assertNotIn(b"Alpha", raw)
        self.assertNotIn(b"Bravo", raw)
        self.assertNotIn(prompt.encode(), raw)

    def test_version_binding_survives_replays_and_older_clients_without_guessing(self):
        u = beyin_v3_usage
        original = dict(id="quartz", source="guide.md", revision=1, source_sha256="0" * 64)
        newer = dict(original, revision=2, source_sha256="1" * 64)
        now = datetime.now(timezone.utc)
        for turn, row, at in (("one", original, now), ("two", newer, now),
                              ("one", original, now), ("late", original, now - timedelta(seconds=1))):
            u.record_injected(self.state_path, [row], session="session", turn=turn, now=at)
        u.record_feedback(self.state_path, "quartz", "wrong", session="session")
        snapshot = self.snapshot()
        self.assertEqual(u.version_warnings(self.state_path, [newer]), {"quartz": "wrong"})
        for altered in (original, dict(newer, revision=3), dict(newer, source="other.md"),
                        dict(newer, id="renamed"), dict(newer, source_sha256="0" * 64),
                        dict(newer, private=True), dict(newer, visibility="private"),
                        dict(newer, tags=["gizli"]), dict(newer, trusted=False)):
            self.assertEqual(u.version_warnings(self.state_path, [altered]), {})
        self.assertEqual(snapshot, self.snapshot())
        # The previous writer knows only turns, not the proof table. Even a
        # same-timestamp update with identical paths must revoke the binding.
        with closing(sqlite3.connect(self.state_path / u.DATABASE)) as db, db:
            db.execute("UPDATE turns SET targets=targets WHERE session='session'")
        u.record_feedback(self.state_path, "quartz", "ok", session="session")
        self.assertEqual(u.version_warnings(self.state_path, [newer]), {"quartz": "wrong"})
        u.record_injected(self.state_path, [newer], session="session", turn="three", now=now)
        u.record_feedback(self.state_path, "quartz", "ok", session="session")
        self.assertEqual(u.version_warnings(self.state_path, [newer]), {})

    def test_forged_feedback_field_is_not_a_local_verdict(self):
        path = self.vault_path / "guide.md"
        path.write_text("---\nid: guide\nlocal_feedback: wrong\n---\nQuartz calibration owner.", encoding="utf-8")
        self.assertEqual(self.cli("sync").returncode, 0)
        result = self.hook("session", "turn", "Quartz calibration owner")
        self.assertIn("guide.md", result)
        self.assertNotIn("local_feedback", result)

    def test_missed_turn_never_applies_feedback_to_the_previous_delivery(self):
        u = beyin_v3_usage
        old = dict(id="ref", source="guide.md", revision=1, source_sha256="a" * 64)
        new = dict(old, revision=2, source_sha256="b" * 64)
        for session in ("busy", "other"):
            u.record_injected(self.state_path, [old], session=session, turn="a")
        with closing(sqlite3.connect(self.state_path / u.DATABASE)) as db:
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError):
                u.record_injected(self.state_path, [new], session="busy", turn="b")
        # A replay of the first delivery is not a fresh binding.
        u.record_injected(self.state_path, [old], session="busy", turn="a")
        self.assertFalse(u.feedback_hint(self.state_path, "wrong", session="busy"))
        with self.assertRaises(ValueError):
            u.record_feedback(self.state_path, "ref", "wrong", session="busy")
        self.assertTrue(u.feedback_hint(self.state_path, "wrong", session="other"))
        u.record_injected(self.state_path, [new], session="busy", turn="c")
        u.record_feedback(self.state_path, "ref", "wrong", session="busy")
        self.assertEqual(u.version_warnings(self.state_path, [new]), {"ref": "wrong"})
        self.assertFalse(u.version_warnings(self.state_path, [old]))
        # An out-of-time hook cannot wait for SQLite either.
        u.missed_delivery(self.state_path, "busy")
        with self.assertRaises(ValueError):
            u.record_feedback(self.state_path, "ref", "ok", session="busy")

    def test_untracked_session_does_not_leave_a_gap_file(self):
        u = beyin_v3_usage
        u.record_injected(self.state_path, [{"id": "one", "source": "guide.md"}],
                          session="first", turn="a")
        for i in range(8):
            u.missed_delivery(self.state_path, f"new-{i}")
        self.assertFalse(list(self.state_path.glob("feedback-gap-*")))

    def test_legacy_deliveries_are_never_assigned_a_version_retroactively(self):
        u = beyin_v3_usage
        row = dict(id="ref", source="guide.md", revision=1, source_sha256="a" * 64)
        self.assertEqual(u.version_warnings(self.state_path, [row]), {})
        self.assertFalse((self.state_path / u.DATABASE).exists())
        with closing(sqlite3.connect(self.state_path / u.DATABASE)) as db, db:
            db.execute("CREATE TABLE turns (session TEXT PRIMARY KEY, at REAL NOT NULL, targets TEXT NOT NULL)")
            db.execute("INSERT INTO turns VALUES ('old', 0, ?)", (json.dumps({"ref": "guide.md"}),))
            db.execute("""CREATE TABLE notes (id TEXT PRIMARY KEY, source TEXT NOT NULL, injected INTEGER DEFAULT 0,
                          recent TEXT DEFAULT '[]', cited INTEGER DEFAULT 0, ok INTEGER DEFAULT 0,
                          wrong INTEGER DEFAULT 0, stale INTEGER DEFAULT 0, touched REAL NOT NULL)""")
        vote = u.record_feedback(self.state_path, "ref", "stale", session="old")
        self.assertEqual(vote["feedback"]["stale"], 1)
        self.assertEqual(u.version_warnings(self.state_path, [row]), {})
        u.record_injected(self.state_path, [row], turn="first", session="new")
        u.record_feedback(self.state_path, "ref", "wrong", session="old")
        self.assertEqual(u.version_warnings(self.state_path, [row]), {})
        u.record_feedback(self.state_path, "ref", "wrong", session="new")
        self.assertEqual(u.version_warnings(self.state_path, [row]), {"ref": "wrong"})

    def test_feedback_retention_and_missing_or_corrupt_proof_are_bounded(self):
        u = beyin_v3_usage
        rows = [dict(id=str(i), source=f"{i}.md", source_sha256="b" * 64, revision=1) for i in range(4)]
        with patch.object(u, "MAX_ENTRIES", 2):
            for i, row in enumerate(rows):
                u.record_injected(self.state_path, [row], session=str(i), turn="test")
                u.record_feedback(self.state_path, row["id"], "wrong", session=str(i))
        self.assertEqual(u.version_warnings(self.state_path, rows), {"2": "wrong", "3": "wrong"})
        with closing(sqlite3.connect(self.state_path / u.DATABASE)) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM turn_versions").fetchone()[0], 2)
            db.execute("UPDATE turn_versions SET versions='invalid' WHERE session='3'")
        vote = u.record_feedback(self.state_path, "3", "ok", session="3")
        self.assertEqual(vote["feedback"]["ok"], 1)
        self.assertEqual(u.version_warnings(self.state_path, [rows[3]]), {"3": "wrong"})
        u.record_injected(self.state_path, [], session="3", turn="now-empty")
        with self.assertRaises(ValueError):
            u.record_feedback(self.state_path, "3", "wrong", session="3")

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
        path, prompt = "knowledge/Quartz.md", "Quartz calibration owner"
        self.note(path, "quartz", prompt + " Alpha")
        self.assertEqual(self.cli("sync").returncode, 0)
        self.assertIn("Alpha", self.hook("topic", "open", prompt))
        self.note(path, "quartz", prompt + " Bravo")
        self.assertEqual(self.cli("sync").returncode, 0)
        hint = self.hook("topic", "report", prompt + " wrong")
        self.assertIn("[Hafıza geri bildirimi]", hint)
        self.assertIn("Bravo", hint)
        self.assertEqual(self.rows()["quartz"][0], 2)
        self.assertEqual(self.cli("feedback", "quartz", "wrong", CLAUDE_CODE_SESSION_ID="topic").returncode, 0)
        self.assertNotIn("local_feedback", self.hook("topic", "next", prompt))

    def test_the_session_in_the_hint_works_when_a_receipt_line_follows_it(self):
        self.note("ev.md", "ev", "salon 270 e 340 olabilir ölçü fotosu sarı albüm")
        self.assertEqual(self.cli("sync").returncode, 0)
        self.assertIn("sarı albüm", self.hook("room", "ask", "salon ölçüsü neydi"))
        reply = self.hook("room", "correct", "yanlış ya 370 e 340 salona düzelt")
        self.assertIn("Receipt session=", reply)
        session = reply.split("--session ")[1].split()[0]
        result = self.cli("feedback", "ev", "wrong", "--session", session)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hint_rechecks_current_visibility_and_context_preference(self):
        source = "knowledge/Calypso.md"
        query = "Calypso calibration owner"
        self.note(source, "calypso", query)
        self.assertEqual(self.cli("sync").returncode, 0)
        for session in ("blind", "closed", "removed", "untrusted"):
            self.assertIn(source, self.hook(session, session + "1", query))
        prefs = self.vault_path / ".beyin-preferences.json"
        prefs.write_text('{"context_mode":"off"}', encoding="utf-8")
        self.assertNotIn(source, self.hook("closed", "closed2", "wrong"))
        prefs.unlink()
        # Deliberately skip sync. A path previously seen in a prompt is not
        # authorization to reveal it after its visibility has changed.
        self.note(source, "calypso", query, visibility="private")
        self.assertNotIn(source, self.hook("blind", "blind2", "yanlış"))
        path = self.vault_path / source
        path.write_text("---\nid: calypso\ntrusted: false\n---\n" + query, encoding="utf-8")
        self.assertNotIn(source, self.hook("untrusted", "untrusted2", "eski"))
        path.unlink()
        self.assertNotIn(source, self.hook("removed", "removed2", "stale"))

    def test_interleaved_sessions(self):
        artemis = "knowledge/Arşiv/İstanbul Rehberi.md"
        zephyr = "knowledge/Zephyr Guide.md"
        self.note(artemis, "artemis", "Artemis calibration owner: synthetic note body A")
        self.note(zephyr, "zephyr", "Zephyr propulsion engineer: synthetic note body B")
        self.assertEqual(self.cli("sync").returncode, 0)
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
        a = self.cli("feedback", artemis.replace("/", "\\"), "wrong", CLAUDE_CODE_SESSION_ID="session-a")
        b_key = b_hint.split("--session ")[1].split()[0]
        b = self.cli("feedback", zephyr, "stale", "--session", b_key, CLAUDE_CODE_SESSION_ID="session-a")
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(b.returncode, 0, b.stderr)
        self.assertEqual(json.loads(a.stdout)["target"], "artemis")
        self.assertEqual(json.loads(b.stdout)["target"], "zephyr")
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 1, 0), "zephyr": (1, 0, 0, 0, 1)})
        self.assertNotIn("[Hafıza geri bildirimi]", self.hook("session-a", "a3", ""))
        self.assertNotIn("[Hafıza geri bildirimi]", self.hook("session-a", "a4", "yanlış"))

    def test_replayed_empty_turn_preserves_later_feedback_target(self):
        self.note("knowledge/Artemis.md", "artemis", "Artemis calibration owner")
        self.note("knowledge/Zephyr.md", "zephyr", "Zephyr propulsion engineer")
        self.assertEqual(self.cli("sync").returncode, 0)
        session = "feedback-replay"
        self.assertIn("artemis", self.hook(session, "first", "Artemis calibration owner"))
        self.hook(session, "empty-1", "")
        self.hook(session, "empty-2", "")
        self.assertIn("zephyr", self.hook(session, "latest", "Zephyr propulsion engineer"))
        self.hook(session, "empty-2", "")
        self.assertIn("knowledge/Zephyr.md", self.hook(session, "hint", "yanlış"))

        result = self.cli("feedback", "zephyr", "ok", CLAUDE_CODE_SESSION_ID=session)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["feedback"]["ok"], 1)

        database = self.state_path / beyin_v3_usage.DATABASE
        counts = "SELECT (SELECT COUNT(*) FROM turns), (SELECT COUNT(*) FROM deliveries)"
        with closing(sqlite3.connect(database)) as db:
            before_counts = db.execute(counts).fetchone()
            before_bytes = database.read_bytes()
            self.hook("untracked-session", "u-empty", "")
            self.assertEqual(db.execute(counts).fetchone(), before_counts)
            self.assertEqual(database.read_bytes(), before_bytes)

    def test_feedback_auto_resolves_antigravity_conversation_id(self):
        artemis = "knowledge/Artemis Guide.md"
        self.note(artemis, "artemis", "Artemis calibration owner: synthetic antigravity note")
        self.assertEqual(self.cli("sync").returncode, 0)
        script = patient_hook(self.vault_path.parent, beyin_v3_hook.__file__)
        env = inherited_env(BEYIN_V3_NO_SPAWN="1", BEYIN_UPDATES_OFF="1", PYTHONIOENCODING="utf-8")
        # Open the Antigravity conversation, then deliver Artemis on the next turn.
        for ev_id, event, text in (
            ("ag-s1", "SessionStart", "merhaba"),
            ("ag-p1", "PreInvocation", "Artemis calibration owner"),
        ):
            payload = {"conversationId": "ag-fb-session", "event_id": ev_id,
                       "invocationNum": 0, "lastUserInput": text}
            res = subprocess.run(
                [sys.executable, str(script), "--vault", str(self.vault_path), "--state", str(self.state_path),
                 "--harness", "antigravity", "--event", event],
                input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=60, env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            if event == "SessionStart":
                self.assertNotIn("synthetic antigravity note", res.stdout)
            else:
                self.assertIn("synthetic antigravity note", res.stdout)
        before = self.snapshot()
        # Ambiguous outer Claude + Antigravity identities must fail without writing.
        ambiguous = self.cli("feedback", artemis, "ok",
                             ANTIGRAVITY_CONVERSATION_ID="ag-fb-session",
                             CLAUDE_CODE_SESSION_ID="other-claude")
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertEqual(self.snapshot(), before)
        # Sole ANTIGRAVITY_CONVERSATION_ID resolves the session and records feedback.
        ok = self.cli("feedback", artemis, "ok", ANTIGRAVITY_CONVERSATION_ID="ag-fb-session")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["target"], "artemis")
        self.assertEqual(self.rows(), {"artemis": (1, 0, 1, 0, 0)})

    def test_feedback_auto_resolves_opencode_session_id(self):
        # OpenCode's shell tool exports OPENCODE_SESSION_ID, the ID its plugin hands to the hook.
        artemis, zephyr = "knowledge/Artemis Guide.md", "knowledge/Zephyr Guide.md"
        self.note(artemis, "artemis", "Artemis calibration owner: synthetic opencode note")
        self.note(zephyr, "zephyr", "Zephyr propulsion engineer: synthetic other note")
        self.assertEqual(self.cli("sync").returncode, 0)
        self.assertIn(artemis, self.hook("ses_feedback", "o1", "Artemis calibration owner", harness="opencode"))
        self.assertIn(zephyr, self.hook("outer-claude", "c1", "Zephyr propulsion engineer"))
        before = self.snapshot()
        # Beside another client's ID the session is unknown: the outer session must not get the vote.
        ambiguous = self.cli("feedback", zephyr, "ok",
                             OPENCODE_SESSION_ID="ses_feedback", CLAUDE_CODE_SESSION_ID="outer-claude")
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertEqual(self.snapshot(), before)
        ok = self.cli("feedback", artemis, "ok", OPENCODE_SESSION_ID="ses_feedback")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(self.rows(), {"artemis": (1, 0, 1, 0, 0), "zephyr": (1, 0, 0, 0, 0)})

    def test_unresolved_session_fails_without_writing(self):
        self.state_path.rmdir()
        result = self.cli("feedback", "SYNTHETIC_PROMPT_TEXT_NOT_A_NOTE", "wrong")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--session", result.stderr)
        self.assertFalse(self.state_path.exists())
        result = self.cli("feedback", "note1", "wrong", "--session", "missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("oturum", result.stderr)
        self.assertFalse(self.state_path.exists())

    def test_citation_privacy_and_replay(self):
        normal = "knowledge/Arşiv/İstanbul Rehberi.md"
        private = "knowledge/Özel Not.md"
        sensitive = "knowledge/Şifre/Deneme.md"
        self.note(normal, "artemis", "Artemis calibration owner: synthetic note body")
        self.note(private, "private", "Synthetic private body", "private")
        self.note(sensitive, "sensitive", "Synthetic sensitive body")
        receipt = ("receipt", "--harness", "claude", "--event-id", "repeat", "--summary", "Fixture",
                   "--ref", normal, "--ref", normal, "--ref", private, "--ref", sensitive)
        for _ in range(2):
            result = self.cli(*receipt)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(beyin_v3_usage.summarize_usage(self.state_path)["tracked"], 1)
        self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})

    def checkpoint_receipt(self, receipt, *flags):
        request = Path(self.test_dir) / "checkpoint.json"
        request.write_text(json.dumps({"receipt": receipt}), encoding="utf-8")
        result = self.cli("checkpoint", "--file", str(request), "--harness", "claude", *flags)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["steps"]["receipt"]

    def test_checkpoint_cites_eligible_notes_once_across_receipt_paths(self):
        public, private = "knowledge/Artemis.md", "knowledge/Veiled.md"
        self.note(public, "artemis", "Synthetic public text")
        self.note(private, "veiled", "Synthetic private text", "private")
        for turn in range(10):
            beyin_v3_usage.record_injected(self.state_path, [{"id": "artemis", "source": public}],
                                           session="citation-session", turn=str(turn))
        unused = {"artemis": (10, 0, 0, 0, 0)}
        self.assertEqual(beyin_v3_usage.summarize_usage(self.state_path)["dead_weight_count"], 1)
        payload = {"event_id": "checkpoint-citation", "summary": "Synthetic result",
                   "refs": [public, public, private]}
        receipts = self.vault_path / "receipts"

        self.assertEqual(self.checkpoint_receipt(payload, "--dry-run"), "planned")
        self.assertEqual(self.checkpoint_receipt(dict(payload, summary=""))["status"], "error")
        self.assertFalse(list(receipts.glob("*.md")))
        self.assertEqual(self.rows(), unused)

        self.assertEqual(self.checkpoint_receipt(payload), "succeeded")
        used = {"artemis": (10, 1, 0, 0, 0)}
        self.assertEqual(self.rows(), used)
        self.assertEqual(beyin_v3_usage.summarize_usage(self.state_path)["dead_weight_count"], 0)
        receipt_file, = receipts.glob("*.md")
        original = receipt_file.read_bytes()
        self.assertEqual(self.checkpoint_receipt(payload), "succeeded")
        standalone = self.cli("receipt", "--harness", "codex", "--event-id", payload["event_id"],
                              "--summary", payload["summary"],
                              "--ref", public, "--ref", public, "--ref", private)
        self.assertEqual(standalone.returncode, 0, standalone.stderr)
        self.assertEqual(json.loads(standalone.stdout)["status"], "succeeded")
        self.assertEqual(list(receipts.glob("*.md")), [receipt_file])
        self.assertEqual(receipt_file.read_bytes(), original)
        self.assertEqual(self.rows(), used)
        self.assertEqual(self.checkpoint_receipt(dict(payload, summary="conflicting content"))["status"], "error")
        self.assertEqual(self.rows(), used)

    def test_locked_usage_keeps_checkpoint_receipt_durable_and_replay_recovers(self):
        source = "knowledge/Artemis.md"
        self.note(source, "artemis", "Synthetic public text")
        beyin_v3_usage.record_injected(self.state_path, [{"id": "artemis", "source": source}],
                                       session="citation-session", turn="1")
        payload = {"event_id": "locked-citation", "summary": "Synthetic result", "refs": [source]}
        with closing(sqlite3.connect(self.state_path / beyin_v3_usage.DATABASE)) as db:
            db.execute("BEGIN EXCLUSIVE")
            try:
                self.assertEqual(self.checkpoint_receipt(payload), "succeeded")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM citations").fetchone()[0], 0)
            finally:
                db.rollback()

        receipt_file, = (self.vault_path / "receipts").glob("*.md")
        original = receipt_file.read_bytes()
        engine = SyncEngine(self.vault_path, self.state_path)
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
        engine = SyncEngine(self.vault_path, self.state_path)
        req = {"receipt": {"event_id": "failed-submission", "summary": "Synthetic result", "refs": [source]}}
        with patch.object(engine.store, "submit_receipt", side_effect=OSError("fixture submission failed")) as submit:
            result = run_checkpoint(engine, self.vault_path, self.state_path, req, harness="claude")
        submit.assert_called_once()
        self.assertEqual(result["steps"]["receipt"]["status"], "error")
        usage_db = self.state_path / beyin_v3_usage.DATABASE
        self.assertFalse(usage_db.exists())
        self.assertEqual(self.checkpoint_receipt(req["receipt"]), "succeeded")
        self.assertTrue(usage_db.is_file(), "successful replay should record the citation")
        self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})

    def test_receipt_case_alias_counts_the_indexed_note(self):
        source = "knowledge/İstanbul Guide.md"
        alias = "knowledge/İstanbul guide.md"
        self.note(source, "artemis", "Artemis calibration owner: synthetic note body")
        if not (self.vault_path / alias).is_file():
            self.skipTest("requires a case-insensitive filesystem")
        result = self.cli("receipt", "--harness", "claude", "--event-id", "alias", "--summary", "Fixture",
                          "--ref", alias)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(beyin_v3_usage.summarize_usage(self.state_path)["tracked"], 1)
        self.assertEqual(self.rows(), {"artemis": (0, 1, 0, 0, 0)})

    def test_opening_counts_the_related_note_it_delivers(self):
        source = "knowledge/Artemis.md"
        self.note(source, "artemis", "Artemis calibration owner: synthetic note body")
        self.assertEqual(self.cli("sync").returncode, 0)
        self.assertIn(source, self.hook("session-a", "a1", "Artemis calibration owner", event="SessionStart"))
        self.assertEqual(beyin_v3_usage.summarize_usage(self.state_path)["tracked"], 1)
        self.assertIn(source, self.hook("session-a", "a2", "yanlış"))

    def test_usage_doctor_reads_without_writing_and_hook_fails_open_under_lock(self):
        self.note("knowledge/Artemis.md", "artemis", "Artemis calibration owner: synthetic note body")
        self.assertEqual(self.cli("sync").returncode, 0)
        doctor = self.cli("doctor")
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertEqual(json.loads(doctor.stdout)["note_usage"]["tracked"], 0)
        path = self.state_path / beyin_v3_usage.DATABASE
        self.assertFalse(path.exists())
        self.assertIn("artemis", self.hook("session-a", "a1", "Artemis calibration owner"))
        before = self.snapshot()
        for _ in range(2):
            doctor = self.cli("doctor")
            self.assertEqual(doctor.returncode, 0, doctor.stderr)
            self.assertEqual(json.loads(doctor.stdout)["note_usage"]["tracked"], 1)
        self.assertEqual(self.snapshot(), before)
        with closing(sqlite3.connect(path)) as db:
            db.execute("BEGIN EXCLUSIVE")
            self.assertIn("artemis", self.hook("session-a", "a2", "Artemis calibration owner"))
        self.assertEqual(self.rows(), {"artemis": (1, 0, 0, 0, 0)})
        self.assertFalse((self.state_path / "hook-error.json").exists())

    def test_session_start_reports_notes_marked_wrong_or_stale_and_lists_them(self):
        # A note marked wrong was delivered unchanged and only doctor showed a total (#786, #787).
        artemis, zephyr, vega = "knowledge/Artemis.md", "knowledge/Zephyr.md", "knowledge/Vega.md"
        self.note(artemis, "artemis", "Artemis calibration owner: synthetic note body A")
        self.note(zephyr, "zephyr", "Zephyr propulsion engineer: synthetic note body B")
        self.note(vega, "vega", "Vega telemetry archive: synthetic note body C")
        self.assertEqual(self.cli("sync").returncode, 0)
        for session, prompt, target, verdicts in (
                ("session-a", "Artemis calibration owner", artemis, ("wrong", "stale")),
                ("session-b", "Zephyr propulsion engineer", zephyr, ("wrong", "ok")),
                ("session-c", "Vega telemetry archive", vega, ("wrong",))):
            self.assertIn(target, self.hook(session, session + "-1", prompt))
            for verdict in verdicts:
                result = self.cli("feedback", target, verdict, CLAUDE_CODE_SESSION_ID=session)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.note(vega, "vega", "Vega telemetry archive: synthetic note body C", visibility="private")
        self.assertEqual(self.cli("sync").returncode, 0)

        opening = self.hook("session-d", "d-1", "", event="SessionStart")
        self.assertIn("Notes marked wrong or stale more often than ok: 1. "
                      "List them with beyin.py feedback --list.", opening)
        listed = self.cli("feedback", "--list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)["notes"],
                         [{"id": "artemis", "source": artemis, "ok": 0, "wrong": 1, "stale": 1}])

    def flag(self, count, body=""):
        """count synthetic notes, indexed and marked wrong once; returns their sources."""
        sources = [f"knowledge/Flagged{index:03}.md" for index in range(count)]
        for index, source in enumerate(sources):
            self.note(source, f"flagged{index:03}", f"Flagged synthetic note {index}{body}")
        SyncEngine(self.vault_path, self.state_path).sync()
        records = [{"id": f"flagged{index:03}", "source": source, "visibility": "public"}
                   for index, source in enumerate(sources)]
        beyin_v3_usage.record_injected(self.state_path, records, session="session", turn="one")
        with closing(sqlite3.connect(self.state_path / beyin_v3_usage.DATABASE)) as db, db:
            db.execute("UPDATE notes SET wrong = 1")
        return sources

    def test_session_start_bounds_the_flagged_note_check_and_never_shows_a_partial_count(self):
        # The opening hashes each flagged note's live file (_eligible); it needs a note-count and
        # a byte budget like the learning candidate scan (#1126). Over budget: no count at all.
        from beyin_v3 import MemoryStore
        limit = getattr(beyin_v3_usage, "OPENING_MAX_FLAGGED_NOTES", 64)  # the line must hold on main too
        sources = self.flag(limit + 1)
        opening = self.hook("session-o", "o-1", "", event="SessionStart")
        self.assertNotIn("Notes marked wrong or stale", opening)
        listed = self.cli("feedback", "--list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(len(json.loads(listed.stdout)["notes"]), limit + 1)  # the manual list stays exact

        reads = []
        original = Path.read_bytes

        def counting(path):
            reads.append(path.name)
            return original(path)

        store = MemoryStore(self.state_path, self.vault_path, read_only=True)
        self.addCleanup(store.close)
        with patch.object(Path, "read_bytes", counting):
            self.assertIsNone(beyin_v3_usage.flagged_notes(self.state_path, store, max_notes=limit,
                                                           max_bytes=10 ** 9))
            self.assertEqual([name for name in reads if name.startswith("Flagged")], [])
            exact = beyin_v3_usage.flagged_notes(self.state_path, store, max_notes=limit + 1, max_bytes=10 ** 9)
            self.assertEqual(len(exact), limit + 1)
            reads.clear()
            total = sum((self.vault_path / source).stat().st_size for source in sources)
            self.assertIsNone(beyin_v3_usage.flagged_notes(self.state_path, store, max_notes=limit + 1,
                                                           max_bytes=total - 1))
            self.assertEqual([name for name in reads if name.startswith("Flagged")], [])
            # A file that grew after the last sync: its index payload is small, the live file is not.
            (self.vault_path / sources[0]).write_bytes(b"x" * (2 * 1024 * 1024))
            self.assertIsNone(beyin_v3_usage.flagged_notes(self.state_path, store, max_notes=limit + 1,
                                                           max_bytes=1024 * 1024))
            self.assertEqual([name for name in reads if name.startswith("Flagged")], [])

    def test_a_note_that_grows_after_the_size_check_is_read_only_up_to_the_budget(self):
        # The size check is a stat; the freshness gate opens the file later. A file that grows in
        # between must not be read past the budget, and the result is still no count.
        import beyin_v3
        from beyin_v3 import MemoryStore
        source, = self.flag(1)
        store = MemoryStore(self.state_path, self.vault_path, read_only=True)
        self.addCleanup(store.close)
        budget = 64 * 1024
        read = []
        real_read_bytes, real_open, real_policy = Path.read_bytes, open, MemoryStore._homepage_policy

        def grow_then_policy(self_store, records, available=None):
            (self.vault_path / source).write_bytes(b"x" * (4 * budget))  # after the size check
            return real_policy(self_store, records, available)

        def counting_read_bytes(path):
            data = real_read_bytes(path)
            read.append((path.name, len(data)))
            return data

        class Counting:
            def __init__(self, handle, name):
                self.handle, self.name = handle, name

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.handle.close()

            def read(self, size=-1):
                data = self.handle.read(size)
                read.append((self.name, len(data)))
                return data

        def counting_open(path, mode="r", *args, **kwargs):
            handle = real_open(path, mode, *args, **kwargs)
            return Counting(handle, Path(path).name) if "b" in mode else handle

        with patch.object(MemoryStore, "_homepage_policy", grow_then_policy), \
                patch.object(Path, "read_bytes", counting_read_bytes), \
                patch.object(beyin_v3, "open", counting_open, create=True):
            result = beyin_v3_usage.flagged_notes(self.state_path, store, max_notes=8, max_bytes=budget)
        self.assertLessEqual(sum(size for name, size in read if name == Path(source).name), budget + 1)
        self.assertIsNone(result)

    def test_the_opening_flagged_check_skips_a_homepage_dependency_that_reads_the_whole_index(self):
        # A real homepage made by homepage-create (the boundaries fixture) is resolved against the
        # whole index (_homepage_policy -> self._records()); the opening must not start that read.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import v3_homepage_boundaries_test as fixtures
        from beyin_v3 import MemoryStore
        fixture = fixtures.HomepageBoundariesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.create()
        fixture.cli("sync")
        store = MemoryStore(fixture.state, fixture.vault, read_only=True)
        self.addCleanup(store.close)
        page, = [record for record in store._records() if record.get("source") == fixture.page]
        self.assertIsNot(page.get("trusted"), False)  # a valid homepage, not a withheld copy
        beyin_v3_usage.record_injected(fixture.state, [page], session="session", turn="one")
        with closing(sqlite3.connect(fixture.state / beyin_v3_usage.DATABASE)) as db, db:
            db.execute("UPDATE notes SET wrong = 1")
        self.assertEqual([item["id"] for item in beyin_v3_usage.flagged_notes(fixture.state, store)], [page["id"]])
        with patch.object(MemoryStore, "_records", side_effect=AssertionError("whole index read")):
            self.assertIsNone(beyin_v3_usage.flagged_notes(fixture.state, store, max_notes=8, max_bytes=10 ** 6))

    def test_session_start_omits_the_flagged_count_when_the_notes_exceed_the_byte_budget(self):
        self.flag(1, body=" " + "x" * getattr(beyin_v3_usage, "OPENING_MAX_FLAGGED_BYTES", 512 * 1024))
        opening = self.hook("session-p", "p-1", "", event="SessionStart")
        self.assertNotIn("Notes marked wrong or stale", opening)
        listed = self.cli("feedback", "--list")
        self.assertEqual([item["id"] for item in json.loads(listed.stdout)["notes"]], ["flagged000"])

    def test_flagged_note_renamed_to_a_name_usage_never_tracks_is_not_listed(self):
        # The id survives a rename; the new name is one the usage counters reject.
        ordinary, renamed = "knowledge/Ordinary.md", "knowledge/private-plan.md"
        self.note(ordinary, "ordinary", "Ordinary harbor schedule: synthetic note body", visibility="internal")
        self.assertEqual(self.cli("sync").returncode, 0)
        self.assertIn(ordinary, self.hook("session-a", "a-1", "Ordinary harbor schedule"))
        result = self.cli("feedback", ordinary, "wrong", CLAUDE_CODE_SESSION_ID="session-a")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.cli("feedback", "--list").stdout)["notes"],
                         [{"id": "ordinary", "source": ordinary, "ok": 0, "wrong": 1, "stale": 0}])
        (self.vault_path / ordinary).unlink()
        self.note(renamed, "ordinary", "Ordinary harbor schedule: synthetic note body", visibility="internal")
        self.assertEqual(self.cli("sync").returncode, 0)

        opening = self.hook("session-b", "b-1", "", event="SessionStart")
        self.assertNotIn("Notes marked wrong or stale", opening)
        listed = self.cli("feedback", "--list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)["notes"], [])

    def test_default_internal_visibility_tracks_injection_citation_and_feedback(self):
        internal_explicit = "knowledge/InternalGuide.md"
        plain_default = "knowledge/PlainDefault.md"
        private_note = "knowledge/PrivateSecret.md"
        self.note(internal_explicit, "int-explicit", "Helios calibration protocol explicit internal note", visibility="internal")
        (self.vault_path / plain_default).parent.mkdir(parents=True, exist_ok=True)
        (self.vault_path / plain_default).write_text("# Plain Default\nVega telemetry calibration without frontmatter.\n",
                                                    encoding="utf-8", newline="\n")
        self.note(private_note, "priv-note", "Helios private calibration body", visibility="private")
        self.assertEqual(self.cli("sync").returncode, 0)

        self.assertIn("Helios calibration protocol", self.hook("sess-int", "t1", "Helios calibration protocol"))
        hint = self.hook("sess-int", "t2", "yanlış")
        self.assertIn(internal_explicit, hint)
        self.assertNotIn(private_note, hint)

        fb = self.cli("feedback", internal_explicit, "ok", CLAUDE_CODE_SESSION_ID="sess-int")
        self.assertEqual(fb.returncode, 0, fb.stderr)
        self.assertEqual(json.loads(fb.stdout)["target"], "int-explicit")

        self.assertIn("Vega telemetry calibration", self.hook("sess-plain", "p1", "Vega telemetry calibration"))
        rc = self.cli("receipt", "--harness", "claude", "--event-id", "int-cite-1",
                      "--summary", "Used internal and plain default notes",
                      "--ref", internal_explicit, "--ref", plain_default, "--ref", private_note)
        self.assertEqual(rc.returncode, 0, rc.stderr)

        doctor = json.loads(self.cli("doctor").stdout)["note_usage"]
        self.assertEqual(doctor["tracked"], 2)
        self.assertEqual(doctor["feedback_totals"]["ok"], 1)
        rows = self.rows()
        self.assertEqual(rows["int-explicit"], (1, 1, 1, 0, 0))
        self.assertNotIn("priv-note", rows)
        plain_rows = [vals for nid, vals in rows.items() if nid != "int-explicit"]
        self.assertEqual(plain_rows, [(1, 1, 0, 0, 0)])


if __name__ == "__main__":
    unittest.main()
