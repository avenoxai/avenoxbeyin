"""Only fictional project folders and transcripts are used."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ruya
import strategy
import weekly as w


NOW = datetime(2026, 10, 9, 15, tzinfo=timezone.utc)
NOTE = "1" * 64
READERS = ("ozet", "weekly")


class Transcripts(unittest.TestCase):
    now = NOW

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()  # macOS reaches its temporary folder through a link
        self.proj = self.root / "-Kule"
        self.proj.mkdir()
        self.state = self.root / "private"
        self.path = self.proj / "source-session.jsonl"
        # Even when installed in a vault, tests should never consult real user state.
        fake = patch.object(w.ozet, "motor", return_value=None)
        fake.start()
        self.addCleanup(fake.stop)

    def view(self, **kwargs):
        return w.preview(self.proj, self.state, enabled=True, now=self.now, **kwargs)

    def done(self, view, decisions=None, **kwargs):
        return w.close(self.proj, self.state, view["batch"], decisions or [], confirmed=True,
                       enabled=True, now=self.now, **kwargs)


class Weekly(Transcripts):
    def add(self, text="Kurgusal kule için çizim", role="user", path=None, age=1, **flags):
        row = dict(type=role, timestamp=(NOW - timedelta(days=age)).isoformat(),
                   message=dict(content=text), **flags)
        with (path or self.path).open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")

    def refused(self, *args, process=False):
        """The sentence a command ends with, in a process of its own or as the error that carries it."""
        args = [str(a) for a in args]
        if process:
            command = [sys.executable, "-B", "-X", "utf8", str(Path(w.__file__).with_name("ruya.py")), *args]
            done = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=60)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertNotIn("Traceback", done.stderr)
            self.assertTrue(done.stderr.startswith("İşlem tamamlanamadı. "), done.stderr)
            error = done.stderr
        else:
            with patch.object(sys, "argv", ["ruya.py", *args]), self.assertRaises(w.ozet.DosyaHatasi) as raised:
                ruya.run(ruya.parse())
            error = str(raised.exception)
        self.assertNotIn("gizli-metin", error)
        return error

    def test_a_forked_session_repeats_no_message_and_is_no_second_evidence(self):
        """The fork copies the rows with their IDs and times; only what came after it is new."""
        history = (dict(text="Tarihi gün ay yıl yaz", uuid="u1", age=3), dict(text="Tamam", role="assistant", uuid="a1", age=2))
        for original, fork in (("a.jsonl", "b.jsonl"), ("b.jsonl", "a.jsonl")):  # whichever name is read first
            with self.subTest(original=original):
                self.setUp()
                original, fork = self.proj / original, self.proj / fork
                for row in history:
                    self.add(path=original, **row)
                closed = self.view()
                self.assertEqual(len(closed["messages"]), 2)
                for row in history:
                    self.add(path=fork, **row)
                self.assertEqual(len({m["session"] for m in self.view()["messages"] if m["text"] == history[0]["text"]}), 1)
                fork.unlink()
                self.done(closed)
                for row in history:
                    self.add(path=fork, **row)
                self.add("Tabloyu da ekle", path=fork, uuid="u2", age=1)
                view = self.view()
                self.assertEqual([m["text"] for m in view["messages"]], ["Tabloyu da ekle"])
                self.assertEqual(view["chars"], len("Tabloyu da ekle"))
                parts = list(w.ozet.mesajlar(NOW - timedelta(days=9), self.proj.name, self.root))
                texts = [text for _, part in parts for _, _, text in part]
                self.assertEqual(sorted(texts), ["Tabloyu da ekle", "Tamam", "Tarihi gün ay yıl yaz"])
        # The same words typed again in another session are a repetition, as before.
        self.setUp()
        for name, uuid in (("a.jsonl", "u1"), ("b.jsonl", "u9")):
            self.add("Tarihi gün ay yıl yaz", path=self.proj / name, uuid=uuid, age=1)
        self.assertEqual(self.view()["sessions"], 2)

    def test_the_command_names_a_broken_input_trace_transcript_and_database(self):
        source, scope = self.root/"input.json", ("--enable", "--project", self.proj, "--state", self.state)
        for data, reason in ((b"", "boş"), (b'{"notes":\n"gizli-metin', "(satır 2)"),
                             ('{"a": "gizli-metin ş"}'.encode("cp1254"), "UTF-8 değil"),
                             (b'["gizli-metin"]', "beklenen biçimde değil"), (b'{"goals": 5}', "beklenen biçimde değil"),
                             (b'{"a":' * 100_000 + b"1" + b"}" * 100_000, "çok derin iç içe"), (None, "klasör")):
            with self.subTest(reason=reason):
                source.unlink(missing_ok=True)
                source.mkdir() if data is None else source.write_bytes(data)
                error = self.refused("monthly", "--enable", "--input", source, process=data is None)
                self.assertIn(str(source), error)
                self.assertIn(reason, error)
        self.add()
        self.add("gizli-metin")
        with self.path.open("a", encoding="utf-8") as out:
            out.write('{"type": "user", "gizli-metin')
        error = self.refused("preview", *scope, process=True)
        self.assertIn(str(self.path), error)
        self.assertIn("(3)", error)
        key = "weekly-" + w._digest(os.path.normcase(str(self.proj)))[:24]
        trace = w.ozet.iz_yolu(self.state, key)
        trace.parent.mkdir(parents=True)
        for text in ("", "gizli-metin", json.dumps(dict(schema=1, proje=key, zaman=NOW.isoformat(), weekly_schema=1))):
            trace.write_text(text, encoding="utf-8")
            self.assertIn(str(trace), self.refused("history", *scope, process=not text))
        database = self.root/"trial.db"
        for data, reason in ((b"", "beklenen biçimde bir deney veritabanı değil"), (b"gizli-metin" * 200, "bozuk")):
            database.write_bytes(data)
            error = self.refused("research", "--enable", "--trial-home", self.root, process=not data)
            self.assertIn(f"{database} {reason}", error)

    def test_monthly_blames_the_wrong_option_not_the_healthy_input(self):
        source = self.root/"input.json"
        source.write_text('{"goals": []}', encoding="utf-8")
        for option, value, expected in (("--as-of", "2026-13-01", "--as-of değeri"),
                                        ("--trial-home", self.root/"yok", str(self.root/"yok"))):
            with self.subTest(option=option):
                error = self.refused("monthly", "--enable", "--input", source, option, value)
                self.assertIn(expected, error)
                self.assertNotIn(str(source), error)

    def test_a_healthy_trial_database_that_cannot_be_opened_is_not_called_damaged(self):
        database = self.root/"trial.db"
        database.write_bytes(b"x")
        for text in ("unable to open database file", "attempt to write a readonly database"):
            with patch.object(strategy, "_trial_metrics", side_effect=sqlite3.OperationalError(text)), \
                 self.assertRaises(ValueError) as raised:
                strategy._trial(self.root, NOW.date(), NOW.date())
            self.assertIn(f"{database} açılamıyor", str(raised.exception))
            self.assertNotIn("bozuk", str(raised.exception))

    def decision(self, choice, ids, **kwargs):
        return {**dict(topic="İlk çizim", decision=choice, reason="Kule tasarımı değişti",
                       source_ids=ids), **kwargs}

    def refuse(self, view, *decisions, **kwargs):
        with self.assertRaises(ValueError):
            self.done(view, list(decisions), **kwargs)

    def test_default_off_before_any_io(self):
        with self.assertRaises(PermissionError):
            w.preview(self.root / "missing", self.state)
        with self.assertRaises(PermissionError):
            w.history(self.proj, self.state)
        with self.assertRaises(PermissionError):
            w.close(self.proj, self.state, "", [], enabled=True)
        with self.assertRaises(ValueError):
            w.preview(self.proj, self.proj / "unsafe", enabled=True)
        self.assertFalse(self.state.exists())

    def test_only_direct_selected_project_and_humans(self):
        self.add("eski", age=8)
        self.add("posttooluse hook")
        self.add("yalnız özet", isCompactSummary=True)
        self.add("başka ajan", isSidechain=True)
        self.add("yönerge", isMeta=True)
        self.add("gelecek", age=-1)
        self.add("tek başına", "assistant", self.proj / "assistant.jsonl")
        self.add("dış kayıt", path=self.root / "outside.jsonl")
        nested = self.proj / "subagents"
        nested.mkdir()
        self.add("alt kayıt", path=nested / "sub.jsonl")
        self.add([{"type": "text", "text": "Kule"}, {"type": "tool_result", "text": "araç"}])
        self.add("bitti<system-reminder>kanca</system-reminder>", "assistant")
        view = self.view()
        self.assertEqual([m["text"] for m in view["messages"]], ["Kule", "bitti"])
        self.assertEqual(view["sessions"], 1)
        self.assertNotIn(self.path.stem, json.dumps(view))
        self.assertTrue(view["local_only"])
        self.assertFalse(self.state.exists())

    def test_redaction_before_truncation_no_persistent_chat(self):
        for text in ("[nosave] gizli", "Barış <fake@example.invalid>", "sk-" + "w" * 31,
                     "Belge 123456789", "A" * 601 + " Authorization: bearer abc",
                     "C:\\Data\\sample\\data", "https://example.invalid"):
            self.add(text)
        self.add()
        view = self.view()
        self.assertEqual(view["skipped_private"], 7)
        self.done(view)
        raw = next(self.state.rglob("*.json")).read_text(encoding="utf-8")
        for unsafe in ("example", "source-session", "Kurgusal", "123456789", "bearer abc", "-Kule"):
            self.assertNotIn(unsafe, raw)

    def test_stale_closure_and_late_equal_timestamp(self):
        self.add()
        first = self.view()
        self.add("eş zamanlı")
        self.refuse(first)
        self.assertEqual(w.history(self.proj, self.state, enabled=True), [])
        second = self.view()
        self.assertEqual(len(second["messages"]), 2)
        self.done(second)
        self.assertEqual(self.view()["messages"], [])
        self.refuse(second)
        self.add("aynı saat")
        self.add("geç ulaştı", age=2)
        self.assertEqual([m["text"] for m in self.view()["messages"]], ["geç ulaştı", "aynı saat"])

    def test_bad_row_does_not_advance(self):
        self.add()
        self.done(self.view())
        self.add("yeni")
        with self.path.open("a") as out:
            out.write('{"type":')
        with self.assertRaises(ValueError):
            self.view()
        self.assertEqual(len(w.history(self.proj, self.state, enabled=True)), 1)

    def test_damaged_file_older_than_the_first_bound_does_not_block(self):
        old = self.proj / "old-session.jsonl"
        old.write_text('{"type":', encoding="utf-8")
        stamp = (NOW - timedelta(days=90)).timestamp()
        os.utime(old, (stamp, stamp))
        self.add()
        self.done(self.view())
        self.add("yeni")
        self.assertEqual([m["text"] for m in self.view()["messages"]], ["yeni"])
        os.utime(old)  # touched inside the reviewed range: it may hold a lost message again
        with self.assertRaises(ValueError):
            self.view()

    def test_an_old_session_resumed_during_the_scan_is_not_passed_over(self):
        self.add("eski", age=60)
        stamp = (NOW - timedelta(days=60)).timestamp()
        os.utime(self.path, (stamp, stamp))
        read = w.ozet.sohbet_kaydi

        def resumed(row, previous):
            if self.path.stat().st_mtime == stamp:
                self.add("yeni")
                os.utime(self.path, (NOW.timestamp(), NOW.timestamp()))
            return read(row, previous)
        with patch.object(w.ozet, "sohbet_kaydi", resumed), self.assertRaisesRegex(ValueError, "güncelleniyor"):
            self.view()
        self.assertEqual([m["text"] for m in self.view()["messages"]], ["yeni"])

    def test_bad_evidence_and_rule_need_two_user_sessions(self):
        self.add()
        self.add("Peki", role="assistant")
        self.add("Tekrar yapalım")
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        for d in (self.decision("accept", ids, kind="rule"), self.decision("accept", ids[1:2]),
                  self.decision("reject", [NOTE]), self.decision("reject", ids, reason=""),
                  self.decision("reject", ids, reason="Parola: örnek")):
            self.refuse(view, d)
        self.add("Tekrar", path=self.proj / "second.jsonl")
        view = self.view()
        self.done(view, [self.decision("accept", [m["id"] for m in view["messages"]], kind="rule")])

    def test_reasons_and_accepted_or_rejected_topics_not_repeated(self):
        self.add()
        view = self.view()
        ids = [view["messages"][0]["id"]]
        d = self.decision("reject", ids)
        self.refuse(view, d, d)
        self.done(view, [d, self.decision("accept", ids, topic="Yedek çizim")])
        self.add("sıradaki")
        next_view = self.view()
        self.assertEqual(next_view["rejected"][0]["reason"], d["reason"])
        candidates = [dict(topic=x) for x in ("İLK-ÇİZİM!", "Yedek çizim", "Başka tasarım")]
        self.assertEqual(w.filter_rejected(next_view, candidates), candidates[2:])
        self.refuse(next_view, self.decision("accept", [next_view["messages"][0]["id"]]))

    def test_a_deferred_topic_waits_and_keeps_its_evidence(self):
        self.add()
        first = self.view()
        ids = [first["messages"][0]["id"]]
        d = self.decision("defer", ids)
        self.done(first, [d])
        second = self.view()
        self.assertEqual(second["messages"], [])
        self.assertEqual(second["pending"][0]["source_ids"], ids)
        self.refuse(second, d)
        # A week that defers it again adds no decision and leaves it open.
        self.add("Kule planına devam")
        self.assertEqual(self.done(self.view(), [d])["decisions"], [])
        self.assertEqual(len(self.view()["pending"]), 1)
        saved = self.done(self.view(), [self.decision("accept", ids)])
        self.assertEqual(saved["decisions"][0]["source_ids"], ids)
        self.assertFalse(self.view()["pending"])
        self.assertEqual(len(w.history(self.proj, self.state, enabled=True)), 3)

    def test_pending_recheck_does_not_drop_old_reference(self):
        self.add()
        first = self.view()
        self.done(first, [self.decision("defer", [first["messages"][0]["id"]])])
        self.path.write_text("", encoding="utf-8")
        self.add("farklı ileti")
        second = self.view()
        self.refuse(second, self.decision("accept", [second["messages"][0]["id"]]))

    def test_note_only_open_needs_revalidated_note(self):
        view = self.view()
        d = self.decision("defer", [NOTE], kind="open")
        self.refuse(view, d)
        self.done(view, [d], note_ids=[NOTE])
        view = self.view()
        self.assertIsNone(view["through"])
        self.refuse(view, dict(d, decision="accept"))
        self.done(view, [dict(d, decision="accept")], note_ids=[NOTE])
        self.assertFalse(self.view()["pending"])

    def test_note_merge_and_link_need_distinct_support(self):
        view = self.view()
        for kind in ("merge", "link", "skill", "stale", "rule"):
            self.refuse(view, self.decision("accept", [NOTE, NOTE], kind=kind), note_ids=[NOTE])
        both = [NOTE, "2" * 64]
        self.done(view, [self.decision("accept", both, kind="merge")], note_ids=both)

    def test_repeated_request_in_one_session_closes_as_a_skill(self):
        for age in (5, 3):
            self.add("nedir durum", age=age)
        view = self.view()
        self.refuse(view, self.decision("accept", [m["id"] for m in view["messages"]], kind="skill"))
        self.add("nedir durum", age=1)
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        self.refuse(view, self.decision("accept", ids, kind="link"))
        self.assertEqual(len(self.done(view, [self.decision("accept", ids, kind="skill")])["decisions"]), 1)

    def test_large_needs_explicit_consent(self):
        self.add("Kule " * 60001)
        with self.assertRaises(PermissionError):
            self.view()
        self.done(self.view(allow_large=True), allow_large=True)

    def test_separate_projects_and_corrupt_state(self):
        self.add()
        self.done(self.view())
        other = self.root / "other" / self.proj.name
        other.mkdir(parents=True)
        self.add(path=other / self.path.name)
        self.assertEqual(len(w.preview(other, self.state, enabled=True, now=NOW)["messages"]), 1)
        statefile = next(self.state.rglob("*.json"))
        statefile.write_text(statefile.read_text(encoding="utf-8").replace('"weeks"', '"bad"'), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.view()

    def test_linked_file_is_not_read(self):
        self.add(path=self.root / "external.jsonl")
        os.link(self.root / "external.jsonl", self.path)
        view = self.view()
        self.assertEqual(view["messages"], [])
        self.assertEqual(view["skipped_links"], 1)

    def test_write_failure_no_history_advance(self):
        self.add()
        view = self.view()
        with patch.object(w.ozet, "iz_yaz", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.done(view)
        self.assertEqual(self.view(), view)


def said(text, role="user", second=0, **extra):
    return dict(type=role, timestamp=f"2026-12-23T12:00:{second:02}Z", sessionId="session",
                message=dict(content=text), **extra)


def queued(prompt="Kule çizimi", **flags):
    return dict(type="attachment", timestamp="2026-12-23T12:00:00Z", sessionId="session",
                attachment=dict(type="queued_command", prompt=prompt, origin=dict(kind="human"), commandMode="prompt"),
                **flags)


class Queued(Transcripts):
    """A message typed while the client works, as both standalone readers see it."""
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)

    def write(self, *rows):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def parts(self, since):
        return [[text for _, _, text in part] for _, part in w.ozet.mesajlar(since, self.proj.name, self.root)]

    def read(self, rows, reader):
        self.write(*rows)
        if reader == "ozet":
            return sum(self.parts(datetime(2026, 1, 1, tzinfo=timezone.utc)), [])
        return [m["text"] for m in self.view()["messages"]]

    def check(self, rows, expected, readers=READERS):
        for reader in readers:
            with self.subTest(reader=reader, rows=rows):
                self.assertEqual(self.read(rows, reader), expected)

    def test_human_string_and_blocks(self):
        blocks = [dict(type="text", text="Yeni çizim"), dict(type="tool_result", text="araç")]
        self.check([queued(), queued(blocks)], ["Kule çizimi", "Yeni çizim"])

    def test_nonhuman_and_flags(self):
        rows = []
        for origin in (dict(kind="notification"), dict(kind="agent"), dict(kind="task"), None, "human"):
            row = queued()
            if origin is None:
                del row["attachment"]["origin"]
            else:
                row["attachment"]["origin"] = origin
            rows.append(row)
        for flag in ("isMeta", "isSidechain", "isCompactSummary", "isSynthetic"):
            rows.append(queued(**{flag: True}))
            row = queued()
            row["attachment"][flag] = True
            rows.append(row)
        self.check(rows, [])

    def test_adjacent_copies_both_orders_and_real_repetition(self):
        q, u = queued(), said("Kule çizimi", uuid="different")
        for pair in ([q, u], [u, q]):
            self.check(pair, ["Kule çizimi"])
        self.check([u, {**u, "uuid": "another"}], ["Kule çizimi", "Kule çizimi"])
        self.check([q, {**u, "sessionId": "other"}], ["Kule çizimi", "Kule çizimi"])
        self.check([q, said("Yanıt", "assistant"), u], ["Kule çizimi", "Yanıt", "Kule çizimi"])
        # A copy without a time does not stop the review.
        self.check([q, {**u, "timestamp": None}], ["Kule çizimi"], ["weekly"])

    def test_a_message_that_is_not_an_object_is_no_text_here_and_a_named_error_there(self):
        rows = [said("Kule çizimi"), dict(said(""), message="düz metin")]
        self.check(rows, ["Kule çizimi"], ["ozet"])
        with self.assertRaisesRegex(ValueError, r"bozuk döküm satırı \(2\)"):
            self.read(rows, "weekly")

    def test_a_marked_message_and_its_reply_stay_out_typed_either_way(self):
        for mark in ("[kaydetme]", "[KAYDETME]", "[NoSave]"):
            # Typed as /plan [kaydetme] ...
            command = f"<command-name>/plan</command-name>\n<command-args>{mark} Kemal ile görüşme</command-args>"
            for marked in (said(mark + " Kemal ile konuştum", second=2), queued(mark + " Kemal ile konuştum"),
                           said(command, second=2), queued(command), said(f"<b>{mark}</b> Kemal", second=2)):
                rows = [said("Kule"), said("Tamam", "assistant", 1), marked, said("Kemal notu yok", "assistant", 3),
                        said([dict(type="tool_result", content="araç")], second=4),
                        said("Kemal yine yok", "assistant", 5),
                        said("Devam", second=6), said("Sürüyor", "assistant", 7)]
                self.check(rows, ["Kule", "Tamam", "Devam", "Sürüyor"])
                self.check(rows[2:4], [])

    def test_whose_mark_counts(self):
        reminder = '<system-reminder>Bağlı oturum: "[kaydetme] denemesi"</system-reminder>'
        rows = [said(reminder + "\nKule"), said("Tamam", "assistant"), said(reminder), said("Sürüyor", "assistant")]
        self.check(rows, ["Kule", "Tamam", "Sürüyor"], ["ozet"])
        text = ("Kemal; <system-reminder> etiketi niye çıkıyor? [kaydetme]\n"
                "<system-reminder>bugün 23 Aralık</system-reminder>")
        for row in (said(text), queued(text)):
            self.check([row, said("Kemal notu yok", "assistant", 1)], [])
        # Only the person's next message lifts the mark.
        for extra, shown in ((dict(origin=dict(kind="agent")), []), (dict(hostSaysNotTyped=True), []),
                             ({}, ["Devam", "Kemal notu yok"])):
            self.check([said("[kaydetme] Kemal"), said("Devam", second=1, **extra),
                        said("Kemal notu yok", "assistant", 2)], shown)

    def test_a_mark_before_the_last_run_still_covers_a_later_reply(self):
        self.write(said("Kule"), said("[kaydetme] Kemal", second=1), said("Kemal notu yok", "assistant", 2),
                   said("Devam", second=3))
        self.assertEqual(self.parts(datetime(2026, 12, 23, 12, 0, 1, tzinfo=timezone.utc)), [["Devam"]])

    def test_lines_the_client_writes_as_the_user_are_not_the_persons_words(self):
        peer = said('Another Claude session sent a message:\n<cross-session-message from="a">\nHep mavi yap\n'
                    "</cross-session-message>", origin=dict(kind="peer"))
        stop = said([dict(type="text", text="[Request interrupted by user for tool use]")])
        self.check([said("Kule"), stop, peer, said("Tamam", "assistant")], ["Kule", "Tamam"])
        self.check([peer, said("Tamam", "assistant")], [])  # no person in this session

    def test_existing_filters_apply_equally(self):
        for text in ("[kaydetme] kişisel", "token=sk-" + "x" * 35, "stop hook bildirim",
                     "<system-reminder>kanca</system-reminder>"):
            for reader in READERS:
                with self.subTest(reader=reader, text=text):
                    self.assertEqual(self.read([queued(text)], reader), self.read([said(text)], reader))

    def test_a_decision_deferred_on_the_users_row_can_still_be_decided(self):
        q = {**queued("Rapora kaynakları da yaz"), "uuid": "kuyruk"}
        u = said("Rapora kaynakları da yaz", second=1, uuid="satir")
        self.write(u)  # how the earlier reader saw the pair
        decision = dict(topic="Kaynak ekle", kind="learning", reason="İstendi")
        view = self.view()
        self.done(view, [dict(decision, decision="defer", source_ids=[view["messages"][0]["id"]])])
        self.write(q, u)
        view = self.view()
        self.assertEqual(view["messages"], [])
        saved = self.done(view, [dict(decision, decision="accept", source_ids=view["pending"][0]["source_ids"])])
        self.assertEqual(saved["decisions"][0]["decision"], "accept")

    def test_a_closed_copy_hides_only_its_own_message(self):
        early = {**said("devam et", uuid="once"), "timestamp": "2026-12-23T11:00:00Z"}
        mark = {**said("[kaydetme] bak", uuid="gizli"), "timestamp": "2026-12-23T11:30:00Z"}
        q, u = {**queued("devam et"), "uuid": "kuyruk"}, said("devam et", second=1, uuid="satir")
        self.write(u)
        self.done(self.view())
        self.write(early, mark, q, u)
        self.assertEqual([m["at"][:16] for m in self.view()["messages"]], ["2026-12-23T11:00"])


if __name__ == "__main__":
    unittest.main()
