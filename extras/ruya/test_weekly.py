"""Only fictional project folders and transcripts are used."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
if __package__:
    from . import ozet, weekly as w
else:
    import ozet, weekly as w
NOW = datetime(2026, 10, 9, 15, tzinfo=timezone.utc)
NOTE = "1" * 64

class Project(unittest.TestCase):
    at = NOW
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.proj = self.root / "-Kule"
        self.proj.mkdir()
        self.state = self.root / "private"
        self.path = self.proj / "source-session.jsonl"
        # Even when installed in a vault, tests should never consult real user state.
        self.enterContext(patch.object(w.ozet, "motor", return_value=None))
    def add(self, text="Kurgusal kule için çizim", role="user", path=None, age=1, at=None, **flags):
        row = dict(type=role, timestamp=(at or self.at - timedelta(days=age)).isoformat(),
                   message=dict(content=text), **flags)
        with (path or self.path).open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    def view(self, **kwargs):
        return w.preview(self.proj, self.state, enabled=True, now=self.at, **kwargs)
    def done(self, view, decisions=None, **kwargs):
        return w.close(self.proj, self.state, view["batch"], decisions or [], confirmed=True,
                       enabled=True, now=self.at, **kwargs)
    def history(self):
        return w.history(self.proj, self.state, enabled=True)

class Weekly(Project):
    def cli(self, *args):
        done = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(w.__file__).with_name("ruya.py")), *map(str, args)],
                              capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        self.assertNotIn("gizli-metin", done.stderr)
        self.assertTrue(done.stderr.startswith("İşlem tamamlanamadı. "), done.stderr)
        return done.stderr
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
                error = self.cli("monthly", "--enable", "--input", source)
                self.assertIn(str(source), error)
                self.assertIn(reason, error)
        self.add()
        self.add("gizli-metin")
        with self.path.open("a", encoding="utf-8") as out:
            out.write('{"type": "user", "gizli-metin')
        error = self.cli("preview", *scope)
        self.assertIn(str(self.path), error)
        self.assertIn("(3)", error)
        key = "weekly-" + w._digest(os.path.normcase(str(self.proj)))[:24]
        trace = w.ozet.iz_yolu(self.state, key)
        trace.parent.mkdir(parents=True)
        for text in ("", "gizli-metin", json.dumps(dict(schema=1, proje=key, zaman=NOW.isoformat(), weekly_schema=1))):
            trace.write_text(text, encoding="utf-8")
            self.assertIn(str(trace), self.cli("history", *scope))
        database = self.root/"trial.db"
        for data, reason in ((b"", "beklenen biçimde bir deney veritabanı değil"), (b"gizli-metin" * 200, "bozuk")):
            database.write_bytes(data)
            self.assertIn(f"{database} {reason}", self.cli("research", "--enable", "--trial-home", self.root))
    def test_monthly_blames_the_wrong_option_not_the_healthy_input(self):
        source = self.root/"input.json"
        source.write_text('{"goals": []}', encoding="utf-8")
        for option, value, expected in (("--as-of", "2026-13-01", "--as-of değeri"),
                                        ("--trial-home", self.root/"yok", str(self.root/"yok"))):
            with self.subTest(option=option):
                error = self.cli("monthly", "--enable", "--input", source, option, value)
                self.assertIn(expected, error)
                self.assertNotIn(str(source), error)
    def test_a_healthy_trial_database_that_cannot_be_opened_is_not_called_damaged(self):
        import sqlite3
        import strategy
        database = self.root/"trial.db"
        database.write_bytes(b"x")
        for text in ("unable to open database file", "attempt to write a readonly database"):
            with patch.object(strategy, "_trial_metrics", side_effect=sqlite3.OperationalError(text)), \
                 self.assertRaises(ValueError) as raised:
                strategy._trial(self.root, NOW.date(), NOW.date())
            self.assertIn(f"{database} açılamıyor", str(raised.exception))
            self.assertNotIn("bozuk", str(raised.exception))
    def decision(self, choice, ids, **kwargs):
        return dict(topic="İlk çizim", decision=choice, reason="Kule tasarımı değişti", source_ids=ids) | kwargs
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
        self.assertEqual(([m['text'] for m in view['messages']], view['sessions']), (['Kule', 'bitti'], 1))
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
        for unsafe in ("example", "source-session", "Kurgusal", "123456789", "abc", "-Kule"):
            self.assertNotIn(unsafe if unsafe != "abc" else "bearer abc", raw)
    def test_stale_closure_and_late_equal_timestamp(self):
        self.add()
        first = self.view()
        self.add("eş zamanlı")
        with self.assertRaises(ValueError):
            self.done(first)
        self.assertEqual(self.history(), [])
        second = self.view()
        self.assertEqual(len(second["messages"]), 2)
        self.done(second)
        self.assertEqual(self.view()["messages"], [])
        with self.assertRaises(ValueError):
            self.done(second)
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
        self.assertEqual(len(self.history()), 1)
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
        with patch.object(w.ozet, "sohbet_kaydi", resumed), patch("time.sleep"):
            self.assertEqual([m["text"] for m in self.view()["messages"]], ["yeni"])
    def test_a_session_written_during_the_scan_is_read_again(self):
        self.add("vana kararı")
        read, writes = w.ozet.sohbet_kaydi, iter((1, 2))
        def busy(row, previous):
            if row["message"]["content"] == "vana kararı" and next(writes, None):  # once per reading
                self.add("sonradan", age=-1)
            return read(row, previous)
        with patch.object(w.ozet, "sohbet_kaydi", busy), patch("time.sleep") as pause:
            self.assertEqual([m["text"] for m in self.view()["messages"]], ["vana kararı"])
            self.assertTrue(pause.called)
            writes = iter(range(1, 99))  # never quiet: refused as before
            with self.assertRaisesRegex(ValueError, "güncelleniyor"):
                self.view()
    def test_bad_evidence_and_rule_need_two_user_sessions(self):
        self.add()
        self.add("Peki", role="assistant")
        self.add("Tekrar yapalım")
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        for d in (self.decision("accept", ids, kind="rule"), self.decision("accept", ids[1:2]),
                  self.decision("reject", [NOTE]), self.decision("reject", ids, reason=""),
                  self.decision("reject", ids, reason="Parola: örnek")):
            with self.assertRaises(ValueError):
                self.done(view, [d])
        self.add("Tekrar", path=self.proj / "second.jsonl")
        view = self.view()
        self.done(view, [self.decision("accept", [m["id"] for m in view["messages"]], kind="rule")])
    def test_reasons_and_accepted_or_rejected_topics_not_repeated(self):
        self.add()
        view = self.view()
        ids = [view["messages"][0]["id"]]
        d = self.decision("reject", ids)
        with self.assertRaises(ValueError):
            self.done(view, [d, d])
        self.done(view, [d, self.decision("accept", ids, topic="Yedek çizim")])
        self.add("sıradaki")
        next_view = self.view()
        self.assertEqual(next_view["rejected"][0]["reason"], d["reason"])
        candidates = [dict(topic=x) for x in ("İLK-ÇİZİM!", "Yedek çizim", "Başka tasarım")]
        self.assertEqual(w.filter_rejected(next_view, candidates), candidates[2:])
        with self.assertRaises(ValueError):
            self.done(next_view, [self.decision("accept", [next_view["messages"][0]["id"]])])
    def test_rejected_c_topic_does_not_hide_cpp_or_csharp(self):
        self.add("C örneklerini incele")
        view = self.view()
        ids = [view["messages"][0]["id"]]
        self.done(view, [self.decision("reject", ids, topic="C örnekleri")])
        candidates = [dict(topic=x) for x in ("C++ örnekleri", "c-örnekleri!", "C# örnekleri")]
        self.assertEqual(w.filter_rejected(self.view(), candidates), [candidates[0], candidates[2]])
    def test_version_spacing_does_not_reopen_a_rejected_language_topic(self):
        self.add("C++20 ve C#8 sınama")
        view = self.view()
        ids = [view["messages"][0]["id"]]
        self.done(view, [self.decision("reject", ids, topic="C++ 20 örnekleri")])
        candidates = [dict(topic=x) for x in ("C++20 örnekleri", "C20 örnekleri", "C#20 örnekleri")]
        self.assertEqual(w.filter_rejected(self.view(), candidates), candidates[1:])
        self.assertEqual(w._topic("C# 8"), w._topic("C#8"))
        self.assertNotEqual(w._topic("C# 8"), w._topic("C++8"))
    def test_cpp_and_csharp_decisions_are_independent(self):
        self.add("C++ örneklerini güncelle")
        self.add("C# örneklerini kaldır")
        view = self.view()
        first, second = [m["id"] for m in view["messages"]]
        decisions = [self.decision("accept", [first], topic="C++ örnekleri"),
                     self.decision("reject", [second], topic="C# örnekleri")]
        self.done(view, decisions)
        next_view = self.view()
        self.assertEqual([d["source_ids"] for d in next_view["accepted"]], [[first]])
        self.assertEqual([d["source_ids"] for d in next_view["rejected"]], [[second]])
        candidates = [dict(topic=x) for x in ("c++ örnekleri!", "C örnekleri", "c# örnekleri.")]
        self.assertEqual(w.filter_rejected(next_view, candidates), [candidates[1]])
    def defer_message(self):
        self.add()
        view = self.view()
        decision = self.decision("defer", [view["messages"][0]["id"]])
        self.done(view, [decision])
        return decision
    def test_pending_to_accept_without_new_messages(self):
        ids = self.defer_message()["source_ids"]
        second = self.view()
        self.assertEqual((second['messages'], second['pending'][0]['source_ids']), ([], ids))
        with self.assertRaises(ValueError):
            self.done(second, [self.decision("defer", ids)])
        saved = self.done(second, [self.decision("accept", ids)])
        self.assertEqual(saved["decisions"][0]["source_ids"], ids)
        self.assertFalse(self.view()["pending"])
        self.assertEqual(len(self.history()), 2)
    def test_pending_recheck_does_not_drop_old_reference(self):
        self.defer_message()
        self.path.write_text("", encoding="utf-8")
        self.add("farklı ileti")
        second = self.view()
        with self.assertRaises(ValueError):
            self.done(second, [self.decision("accept", [second["messages"][0]["id"]])])
    def test_note_only_open_needs_revalidated_note(self):
        view = self.view()
        d = self.decision("defer", [NOTE], kind="open")
        with self.assertRaises(ValueError):
            self.done(view, [d])
        self.done(view, [d], note_ids=[NOTE])
        view = self.view()
        self.assertIsNone(view["through"])
        with self.assertRaises(ValueError):
            self.done(view, [dict(d, decision="accept")])
        self.done(view, [dict(d, decision="accept")], note_ids=[NOTE])
        self.assertFalse(self.view()["pending"])
    def test_pending_preserved_during_next_week(self):
        d = self.defer_message()
        self.add("Kule planına devam")
        self.assertEqual((self.done(self.view(), [d])['decisions'], len(self.view()['pending'])), ([], 1))
    def test_note_merge_and_link_need_distinct_support(self):
        view = self.view()
        for kind in ("merge", "link", "skill", "stale", "rule"):
            with self.assertRaises(ValueError):
                self.done(view, [self.decision("accept", [NOTE, NOTE], kind=kind)], note_ids=[NOTE])
        both = [NOTE, "2" * 64]
        self.done(view, [self.decision("accept", both, kind="merge")], note_ids=both)
    def test_repeated_request_in_one_session_closes_as_a_skill(self):
        for age in (5, 3):
            self.add("nedir durum", age=age)
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        with self.assertRaises(ValueError):
            self.done(view, [self.decision("accept", ids, kind="skill")])
        self.add("nedir durum", age=1)
        view = self.view()
        ids = [m["id"] for m in view["messages"]]
        with self.assertRaises(ValueError):
            self.done(view, [self.decision("accept", ids, kind="link")])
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
        self.assertEqual((view['messages'], view['skipped_links']), ([], 1))
    def test_write_failure_no_history_advance(self):
        self.add()
        view = self.view()
        with patch.object(w.ozet, "iz_yaz", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.done(view)
        self.assertEqual(self.view(), view)
    def test_turkish_iban_and_phone_are_masked_and_excluded(self):
        iban_msg = "Ödemeyi TR330006100519786457841326 hesabına gönder"
        spaced_iban = "IBAN olmadan tr33 0006 1005 1978 6457 8413 26 yazıldı"
        phone_msg = "Beni +90 (532) 123-45-67 veya 0532 123 45 67 numaradan ara"
        safe_msg = "Toplantı 2026-12-28 saat 14:30 için planlandı"
        self.add(iban_msg)
        self.add(spaced_iban)
        self.add(phone_msg)
        self.add(safe_msg)
        view = self.view()
        self.assertEqual([m["text"] for m in view["messages"]], [safe_msg])
        self.assertEqual(view["skipped_private"], 3)
        self.assertEqual(w.ozet.gizle(iban_msg), "Ödemeyi [gizlendi] hesabına gönder")
        self.assertEqual(w.ozet.gizle(spaced_iban), "IBAN olmadan [gizlendi] yazıldı")
        self.assertEqual(w.ozet.gizle(phone_msg), "Beni [gizlendi] veya [gizlendi] numaradan ara")
        self.assertEqual(w.ozet.gizle(safe_msg), safe_msg)
        dated = "01.12.2026 250 TL kira, 09-12-2026 123 numaralı oda"  # as many digits as a phone number
        self.assertEqual(w.ozet.gizle(dated), dated)
def row(role, text, second=0, **flags):
    return dict(type=role, timestamp=f'2026-12-23T12:00:{second:02}Z', message=dict(content=text)) | flags

def queued(prompt='Kule çizimi', **flags):
    attachment = dict(type='queued_command', prompt=prompt, origin=dict(kind='human'), commandMode='prompt')
    return dict(type='attachment', timestamp='2026-12-23T12:00:00Z', sessionId='session',
                attachment=attachment, **flags)

class Queued(Project):
    at = datetime(2026, 12, 24, tzinfo=timezone.utc)
    def write(self, *rows):
        self.path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
    def summary(self, since=datetime(2026, 1, 1, tzinfo=timezone.utc)):
        parts = ozet.mesajlar(since, self.proj.name, self.root)
        return [text for _, part in parts for _, _, text in part]
    def readers(self, rows):
        self.write(*rows)
        return self.summary(), [m['text'] for m in self.view()['messages']]
    def both(self, rows, expected):
        self.assertEqual(self.readers(rows), (expected, expected))
    def test_human_string_and_blocks(self):
        blocks = [dict(type='text', text='Yeni çizim'), dict(type='tool_result', text='araç')]
        self.both([queued(), queued(blocks)], ['Kule çizimi', 'Yeni çizim'])
    def test_nonhuman_and_flags(self):
        missing = queued()
        del missing['attachment']['origin']
        rows = [missing]
        for origin in (dict(kind='notification'), dict(kind='agent'), dict(kind='task'), 'human'):
            message = queued()
            message['attachment']['origin'] = origin
            rows.append(message)
        for flag in ('isMeta', 'isSidechain', 'isCompactSummary', 'isSynthetic'):
            rows.append(queued(**{flag: True}))
            message = queued()
            message['attachment'][flag] = True
            rows.append(message)
        self.both(rows, [])
    def test_adjacent_copies_both_orders_and_real_repetition(self):
        text = 'Kule çizimi'
        user = row('user', text, sessionId='session', uuid='different')
        self.both([queued(), user], [text])
        self.both([user, queued()], [text])
        self.both([user, dict(user, uuid='another')], [text, text])
        self.both([queued(), dict(user, sessionId='other')], [text, text])
        self.both([queued(), row('assistant', 'Yanıt'), user], [text, 'Yanıt', text])
    def test_a_message_that_is_not_an_object_is_no_text_here_and_a_named_error_there(self):
        good = row('user', 'Kule çizimi')
        self.write(good, dict(good, message='düz metin'))
        self.assertEqual(self.summary(), ['Kule çizimi'])
        with self.assertRaisesRegex(ValueError, r'bozuk döküm satırı \(2\)'):
            self.view()
    def test_a_marked_message_and_its_reply_stay_out_typed_either_way(self):
        def said(role, text, second):
            return row(role, text, second, sessionId='session')
        for mark in ('[kaydetme]', '[KAYDETME]', '[NoSave]', '#gizli', '#ÖZEL', '#iş/hassas', '#remote-disabled', '#o\u0308zel'):
            plain = mark + ' Kemal ile konuştum'
            command = f'<command-name>/plan</command-name>\n<command-args>{mark} Kemal ile görüşme</command-args>'
            for marked in (said('user', plain, 2), queued(plain), said('user', command, 2),
                           queued(command), said('user', f'<b>{mark}</b> Kemal', 2)):
                rows = [said('user', 'Kule', 0), said('assistant', 'Tamam', 1), marked,
                        said('assistant', 'Kemal notu yok', 3), said('user', [dict(type='tool_result', content='araç')], 4),
                        said('assistant', 'Kemal yine yok', 5), said('user', 'Devam', 6), said('assistant', 'Sürüyor', 7)]
                with self.subTest(mark=mark, kind=marked['type']):
                    self.both(rows, ['Kule', 'Tamam', 'Devam', 'Sürüyor'])
                    self.both(rows[2:4], [])
    def test_a_mark_inside_a_reminder_is_not_the_persons(self):
        reminder = '<system-reminder>Bağlı oturum: "[kaydetme] denemesi"</system-reminder>'
        self.write(row('user', reminder + '\nKule'), row('assistant', 'Tamam'),
                   row('user', reminder), row('assistant', 'Sürüyor'))
        self.assertEqual(self.summary(), ['Kule', 'Tamam', 'Sürüyor'])
    def test_a_mark_after_a_typed_reminder_word_counts(self):
        text = 'Kemal; <system-reminder> etiketi niye çıkıyor? [kaydetme]\n<system-reminder>bugün 23 Aralık</system-reminder>'
        for message in (row('user', text), queued(text)):
            self.both([message, row('assistant', 'Kemal notu yok', 1)], [])
    def test_only_the_persons_next_message_lifts_the_mark(self):
        for extra, shown in ((dict(origin=dict(kind='agent')), []), (dict(hostSaysNotTyped=True), []),
                             ({}, ['Devam', 'Kemal notu yok'])):
            with self.subTest(extra=extra):
                self.both([row('user', '[kaydetme] Kemal'), row('user', 'Devam', 1, **extra),
                           row('assistant', 'Kemal notu yok', 2)], shown)
    def test_a_mark_before_the_last_run_still_covers_a_later_reply(self):
        self.write(row('user', 'Kule'), row('user', '[kaydetme] Kemal', 1),
                   row('assistant', 'Kemal notu yok', 2), row('user', 'Devam', 3))
        self.assertEqual(self.summary(datetime(2026, 12, 23, 12, 0, 1, tzinfo=timezone.utc)), ['Devam'])
    def test_lines_the_client_writes_as_the_user_are_not_the_persons_words(self):
        text = 'Another Claude session sent a message:\n<cross-session-message from="a">\nHep mavi yap\n</cross-session-message>'
        peer = row('user', text, origin=dict(kind='peer'))
        stop = row('user', [dict(type='text', text='[Request interrupted by user for tool use]')])
        self.both([row('user', 'Kule'), stop, peer, row('assistant', 'Tamam')], ['Kule', 'Tamam'])
        self.both([peer, row('assistant', 'Tamam')], [])
    def test_existing_filters_apply_equally(self):
        for text in ('[kaydetme] kişisel', 'token=sk-' + 'x' * 35, 'stop hook bildirim', '<system-reminder>kanca</system-reminder>'):
            with self.subTest(text=text):
                self.assertEqual(self.readers([queued(text)]), self.readers([row('user', text)]))
    def test_a_decision_deferred_on_the_users_row_can_still_be_decided(self):
        text = 'Rapora kaynakları da yaz'
        user = row('user', text, 1, sessionId='session', uuid='satir')
        self.write(user)  # how the earlier reader saw the pair
        view = self.view()
        decision = dict(topic='Kaynak ekle', kind='learning', reason='İstendi')
        self.done(view, [dict(decision, decision='defer', source_ids=[view['messages'][0]['id']])])
        self.write(queued(text, uuid='kuyruk'), user)
        view = self.view()
        self.assertEqual(view['messages'], [])
        saved = self.done(view, [dict(decision, decision='accept', source_ids=view['pending'][0]['source_ids'])])
        self.assertEqual(saved['decisions'][0]['decision'], 'accept')
    def test_a_closed_copy_hides_only_its_own_message(self):
        early = row('user', 'devam et', timestamp='2026-12-23T11:00:00Z', sessionId='session', uuid='once')
        mark = row('user', '[kaydetme] bak', timestamp='2026-12-23T11:30:00Z', sessionId='session', uuid='gizli')
        user = row('user', 'devam et', 1, sessionId='session', uuid='satir')
        self.write(user)
        self.done(self.view())
        self.write(early, mark, queued('devam et', uuid='kuyruk'), user)
        self.assertEqual([m['at'][:16] for m in self.view()['messages']], ['2026-12-23T11:00'])
    def test_a_copy_without_a_time_does_not_stop_the_review(self):
        self.write(queued(), row('user', 'Kule çizimi', timestamp=None, sessionId='session'))
        self.assertEqual([m['text'] for m in self.view()['messages']], ['Kule çizimi'])
