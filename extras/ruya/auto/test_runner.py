from datetime import datetime, date
from pathlib import Path
from contextlib import contextmanager, nullcontext, redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, patch
import json, os, unittest, tempfile, sys
sys.path.append(str(Path(__file__).resolve().parent))
import runner as r
from test_weekly_jev import FakeClient

ALLOWED=r.config.allowed

class Flow(unittest.TestCase):
    def setUp(self):
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        first = dict(weekly=date(2026,12,20), monthly=date(2027,1,1))
        self.enterContext(patch.multiple(r, PRIVATE=self.dest, FIRST=first, V3=self.dest/"no_trial",
                                         PROJECT=self.dest/"unused", TRIAL=self.dest/"unused"))
        self.enterContext(self.only("weekly", "monthly", "astra"))
        self.now = datetime(2026,12,20,12,tzinfo=r.TZ)

    def only(self, *grants):
        return patch.object(r.config, "allowed", side_effect=grants.__contains__)

    def cli(self, action, mode="weekly"):
        out = StringIO()
        with redirect_stdout(out), patch.object(sys, "argv", ["runner.py", action, mode]), \
             patch.object(r.config, "SETTINGS", {"auto_dir":str(r.HERE)}), \
             patch.object(r.ozet, "tam_suzgec", return_value=True):
            return r.main(), out.getvalue()

    def test_boundaries(self):
        self.assertEqual(r.period("monthly",datetime(2027,1,1,12,30,tzinfo=r.TZ))[1],date(2026,12,31))
        self.assertEqual(r.period("weekly",self.now)[0],date(2026,12,20))
        self.assertEqual(r.period("weekly",self.now.replace(hour=11))[0],date(2026,12,13))
        self.assertEqual(r.period("monthly",datetime(2028,3,2,tzinfo=r.TZ))[1],date(2028,2,29))
        self.assertEqual(r.execute("monthly","run",self.now)["status"],"not_due")

    def test_center_view_needs_its_own_opt_in(self):
        # weekly, monthly and astra are allowed here; center is not.
        self.assertEqual(r.refresh(self.now), dict(status="disabled"))

    def test_center_shows_only_the_reports_that_can_run(self):
        import center
        for grants, weekly, monthly in (
            (("astra", "monthly"), "Plan yok", "2027-01-01 12.30"),
            (("astra", "weekly"), "2026-12-27 12.00", "Plan yok"),
            (("weekly", "monthly"), "Plan yok", "Plan yok"),
        ):
            with self.subTest(grants=grants), self.only("center", *grants), patch.object(center, "refresh") as refresh:
                r.refresh(self.now)
                first = refresh.call_args.kwargs["first"]
                self.assertEqual(center._next(self.now, "weekly", first), weekly)
                self.assertEqual(center._next(self.now, "monthly", first), monthly)

    def test_a_broken_status_file_is_named_beside_the_error_type(self):
        folder=self.dest/"weekly-2026-12-20"
        folder.mkdir()
        status=folder/"status.json"
        for data,error,reason in ((b"","JSONDecodeError","boş"),(b'{"status":\n"gizli-metin',"JSONDecodeError","(satır 2)"),
                                  (b'["gizli-metin"]',"ValueError","beklenen biçimde değil"),
                                  (b'{"a":'*100_000+b"1"+b"}"*100_000,"RecursionError","çok derin"),
                                  (b'{"status":"failed"}',"ValueError","attempt")):
            status.write_bytes(data)
            with self.subTest(reason=reason), patch.object(r,"datetime",MagicMock(now=lambda tz:self.now)), \
                 patch.object(r,"run_review",side_effect=AssertionError("paid job")):
                code, out = self.cli("run")
                self.assertEqual(code, 2)
            answer=json.loads(out)
            self.assertEqual((answer["status"],answer["error"]),("error",error))
            self.assertTrue(answer["mesaj"].startswith(str(status)),answer)
            self.assertIn(reason,answer["mesaj"])
            self.assertNotIn("gizli-metin",out)

    def test_only_a_plain_broken_file_lets_the_weekly_run_go_on_without_the_chat(self):
        def broken(cause):
            error=r.ozet.DosyaHatasi("iz okunamadı")
            error.__cause__=cause
            return error
        with patch.object(r,"snapshot",return_value=()), patch.object(r.notes_auto,"collect",return_value=([],{},{})):
            for cause in (RecursionError(),OSError(5,"I/O")):
                with patch.object(r.weekly,"preview",side_effect=broken(cause)), self.assertRaises(ValueError):
                    r.inputs("weekly",self.now.date(),self.now)
            for cause in (None,ValueError(),PermissionError(),FileNotFoundError()):
                with patch.object(r.weekly,"preview",side_effect=broken(cause)):
                    scope=r.inputs("weekly",self.now.date(),self.now)[-1]
                self.assertEqual(scope["chat_status"],type(cause or ValueError()).__name__)

    def test_a_week_above_the_manual_limit_keeps_its_chat(self):
        project=self.dest/"-Bahce"
        project.mkdir()
        (project/"demo.jsonl").write_text(json.dumps(dict(type="user",timestamp=self.now.isoformat(),
                                                          message=dict(content="Vana ölçümü pazartesi.")))+"\n",encoding="utf8")
        with patch.object(r,"PROJECT",project),patch.object(r.weekly,"LIMIT",1),patch.object(r.ozet,"motor",return_value=None), \
             patch.object(r.notes_auto,"filter_messages",side_effect=lambda v,s,p,rows:rows), \
             patch.object(r.notes_auto,"collect",return_value=([],{},{})):
            scope=r.inputs("weekly",self.now.date(),self.now)[-1]
        self.assertEqual((scope["chat_status"],scope["messages_seen"]),("ok",1))

    def test_what_no_report_covered_is_in_the_next_one(self):
        project=self.dest/"-Bahce"
        project.mkdir()
        def ago(days):return (self.now-r.timedelta(days=days)).isoformat()
        (project/"demo.jsonl").write_text("".join(json.dumps(dict(type="user",timestamp=ago(days),message=dict(
            content=f"{days} gün önce")))+"\n" for days in (29,27,15,13,6.5,2)),encoding="utf8")
        def report(days,status="ok",chat="ok"):
            folder=r.PRIVATE/("weekly-"+ago(days)[:10])
            folder.mkdir(exist_ok=True)
            (folder/"status.json").write_text(json.dumps(dict(status=status,start=ago(days),counts=dict(chat_status=chat))))
        with patch.object(r,"PROJECT",project),patch.object(r.ozet,"motor",return_value=None), \
             patch.object(r.notes_auto,"filter_messages",side_effect=lambda v,s,p,rows:rows), \
             patch.object(r.notes_auto,"collect",return_value=([],{},{})) as notes:
            def reach(late=0):
                view=r.inputs("weekly",self.now.date(),self.now+r.timedelta(days=late))[2]
                return notes.call_args.kwargs["days"],[float(m["text"].split()[0]) for m in view["messages"]]
            self.assertEqual(reach(),(7,[6.5,2]))  # the first report
            self.assertEqual(reach(late=1),(7,[6.5,2]))
            # There is no earlier successful scan to tell us how far back to look.
            with patch.object(r,"PRIVATE",self.dest/"first"):
                r.PRIVATE.mkdir()
                report(7,"failed")
                self.assertEqual(reach(),(14,[13,6.5,2]))
                self.assertEqual(reach(late=1),(14,[13,6.5,2]))
                report(7,chat="ValueError")
                self.assertEqual(reach(),(7,[13,6.5,2]))
                report(7,"failed")
                report(28,"running")
                self.assertEqual(reach(),(28,[27,15,13,6.5,2]))
            report(14)
            for status in (None,"failed","running"):
                if status:report(7,status)
                self.assertEqual(reach(),(14,[13,6.5,2]),status)
            report(7,chat="ValueError")  # that report had only the notes
            self.assertEqual(reach(),(7,[13,6.5,2]))
            report(7)
            self.assertEqual(reach(),(7,[6.5,2]))
            self.assertEqual(reach(late=1),(7,[6.5,2]))  # the computer was off on Sunday

    def test_a_too_deep_trace_keeps_its_cause(self):
        project,state=self.dest/"p",self.dest/"h"
        project.mkdir()
        key="weekly-"+r.weekly._digest(r.os.path.normcase(str(project)))[:24]
        trace=r.ozet.iz_yolu(state,key)
        trace.parent.mkdir(parents=True)
        for text,cause in (('{"a":'*100_000+"1"+"}"*100_000,RecursionError),("{",type(None))):
            trace.write_text(text)
            with self.assertRaises(r.ozet.DosyaHatasi) as raised:
                r.weekly._read(state,key)
            self.assertIsInstance(raised.exception.__cause__,cause)

    def test_the_answer_is_ascii_for_any_console(self):
        for effect in (dict(side_effect=r.ozet.DosyaHatasi("ş bozuk")),dict(return_value=dict(status="ok",mesaj="ş"))):
            with patch.object(r, "execute", **effect):
                _, out = self.cli("status")
            self.assertTrue(out.isascii(), out)
            self.assertIn("ş", json.loads(out)["mesaj"])

    def test_no_duplicate(self):
        with patch.object(r,"run_review",return_value={}) as fn:
            first=r.execute("weekly","run",self.now)
            self.assertEqual(first,r.execute("weekly","run",self.now))
            self.assertEqual(first["status"],"ok")
            self.assertEqual(fn.call_count,1)

    def test_a_run_waits_for_the_task_at_work_and_a_view_does_not(self):
        other=r.lock(self.dest)
        other.__enter__()
        with patch.object(r,"run_review",return_value={}), \
             patch.object(r,"sleep",side_effect=lambda _:other.__exit__(None,None,None)) as pause:
            with self.assertRaises(OSError):
                r.execute("view","view",self.now)
            pause.assert_not_called()
            self.assertEqual(r.execute("weekly","run",self.now)["status"],"ok")
            pause.assert_called_once()
        with patch.object(r,"sleep") as pause:
            with patch("msvcrt.locking" if os.name=="nt" else "fcntl.flock",side_effect=OSError("no locks here")):
                with self.assertRaisesRegex(OSError,"no locks"):  # waiting would not help
                    r.execute("weekly","run",self.now)
            pause.assert_not_called()
            with r.lock(self.dest),self.assertRaises(OSError):  # and the wait has an end
                r.execute("weekly","run",self.now)
            self.assertEqual(pause.call_count,239)

    def test_view_retry_does_not_repeat_paid_job(self):
        with patch.object(r,"run_review",return_value={}) as job, \
             patch.object(r.config,"allowed",return_value=True), \
             patch.object(r,"refresh",side_effect=[RuntimeError("private"),dict(written=7)]) as view:
            self.assertEqual(r.execute("weekly","run",self.now)["status"],"ok")
            marker=r.load(self.dest/"center-status.json")
            self.assertEqual(marker["status"],"failed")
            self.assertNotIn("private",str(marker))
            self.assertEqual(r.execute("view","view",self.now)["written"],7)
            self.assertEqual(r.execute("weekly","run",self.now)["status"],"ok")
            self.assertEqual((job.call_count,view.call_count),(1,2))

    def test_interrupted_last_attempt_stops_reporting_running_after_timeout(self):
        from datetime import timedelta
        with patch.object(r, "run_review", side_effect=[ValueError(), KeyboardInterrupt()]) as job:
            self.assertEqual(r.execute("weekly", "run", self.now)["status"], "failed")
            with self.assertRaises(KeyboardInterrupt):
                r.execute("weekly", "run", self.now)
            later = self.now + timedelta(minutes=40)
            self.assertEqual(r.execute("weekly", "run", later-timedelta(seconds=1))["status"], "running")
            result = r.execute("weekly", "run", later)
            self.assertEqual((result["attempt"], result["status"]), (2, "failed"))
            self.assertEqual(r.execute("weekly", "status", later), result)
            self.assertEqual(r.execute("weekly", "run", later), result)
            self.assertEqual(job.call_count, 2)

    def test_failed_retry_cap(self):
        with patch.object(r,"run_review",side_effect=ValueError("Sensitive example")) as fn:
            for i in range(3):
                result=r.execute("weekly","run",self.now)
                self.assertEqual(result["status"],"failed")
                self.assertNotIn("Sensitive",str(result))
            self.assertEqual(fn.call_count,2)

    def test_a_run_that_sent_nothing_uses_up_no_retry(self):
        # A CLI that updated itself, a signed out account, no network or no quota stops the job before its request.
        notes=[dict(id="n1",date="2026-12-10",project="p1",text="Bahçenin ilk bölümünde vana denetimi tamamlandı.")]
        scope=dict(notes_scan=dict(eligible_passages=1,undated_documents=0,source_read_errors=0))
        self.now=datetime(2027,1,1,12,30,tzinfo=r.TZ)
        blocked=RuntimeError("Canlı Codex kotası bilinmiyor")
        def run(guard=None,**session):
            with patch.object(r,"inputs",return_value=(notes,{"n1":{"path":"x.md"}},None,[],None,scope)), \
                 patch.object(r.notes_auto,"guard",side_effect=guard,return_value=True),self.session({"monthly","astra"}), \
                 patch.multiple(r.modelio,**session):
                result=r.execute("monthly","run",self.now)
                return result["status"],result["attempt"]
        lost=MagicMock(side_effect=RuntimeError("Codex stopped or timed out"))
        for _ in range(3):
            self.assertEqual(run(remaining=MagicMock(side_effect=blocked)),("failed",0))
        # A thread may be open even though turn/start was never sent.
        for checks,quota in ((None, [50, None]), ([False], []), ([True, True, False], [50, 50])):
            result = run(guard=checks, remaining=MagicMock(side_effect=quota))
            self.assertEqual(self.sent, [])
            self.assertEqual(result, ("failed", 0))
        self.assertEqual(run(_ask=lost),("failed",1))
        self.assertEqual(run(remaining=lambda:None),("failed",1))
        self.assertEqual(run(_ask=lost),("failed",2))
        self.assertEqual(run(_ask=lost),("failed",2))
        self.assertEqual(lost.call_count,2)

    def test_local_read_failures_leave_the_period_available(self):
        now = datetime(2027, 1, 1, 12, 30, tzinfo=r.TZ)
        reader = MagicMock(stats=[dict(seconds=1)])
        reader.ask.return_value = dict(goals=[], events=[], patterns=[])
        note = dict(id="n1", date="2026-12-30", project="p1", text="Vana ölçümü tamamlandı.")
        with patch.object(r.modelio, "Session", return_value=reader), \
             patch.object(r.notes_auto, "guard", return_value=True), \
             patch.object(r.notes_auto, "collect", side_effect=[
                 PermissionError(), PermissionError(), ([note], {"n1":{"path":"x.md"}},
                                                        dict(eligible_passages=1, source_read_errors=0))]):
            failed = [r.execute("monthly", "run", now) for _ in range(2)]
            reader.ask.assert_not_called()
            later = r.execute("monthly", "run", now)
        self.assertEqual([item["attempt"] for item in failed], [0, 0])
        self.assertEqual((later["status"], later["attempt"]), ("ok", 1))
        reader.ask.assert_called_once()

    def test_a_period_can_recover_after_two_empty_scans(self):
        now = datetime(2027, 1, 3, 12, 30, tzinfo=r.TZ)
        view = dict(batch="notes-only", project="notes", messages=[], accepted=[], pending=[], rejected=[])
        scope = dict(notes_scan=dict(eligible_passages=1, source_read_errors=0),
                     chat_status="FileNotFoundError", messages_seen=0, eligible_messages=0)
        note = dict(id="n1", date="2026-12-30", project="p1", text="Vana ölçümü tamamlandı.")
        for mode in ("monthly", "weekly"):
            notes = []
            reader = MagicMock(stats=[dict(seconds=1)])
            reader.ask.return_value = (dict(goals=[], events=[], patterns=[]) if mode=="monthly"
                                       else dict(candidates=[], audit=[]))
            sample = (notes, {"n1":{"path":"x.md"}}, view if mode=="weekly" else None, [], None, dict(scope))
            with self.subTest(mode=mode), patch.object(r, "inputs", return_value=sample), \
                 patch.object(r.notes_auto, "guard", return_value=True), patch.object(r.modelio, "Session", return_value=reader):
                empty = [r.execute(mode, "run", now) for _ in range(2)]
                reader.ask.assert_not_called()
                notes.append(note)
                later = r.execute(mode, "run", now)
                self.assertEqual((later["status"], later["attempt"]), ("ok", 1))
                self.assertEqual([item["attempt"] for item in empty], [0, 0])
                reader.ask.assert_called_once()

    def test_blocked_repair_still_counts_the_first_paid_turn(self):
        notes = [dict(id="n1", date="2026-12-10", project="p1", text="İkinci sera için ölçüm tamamlandı.")]
        view = dict(batch="notes-only", project="notes", messages=[], accepted=[], pending=[], rejected=[])
        sample = (notes, {}, view, [], None, dict(chat_status="ok", messages_seen=0, eligible_messages=0))
        # A malformed answer triggers a second request. Only that request fails its final quota check.
        with patch.object(r, "inputs", return_value=sample), patch.object(r.notes_auto, "guard", return_value=True), \
             self.session({"weekly", "astra"}), patch.object(r.modelio, "remaining", side_effect=[50, 50, 50, None]), \
             patch.object(r.modelio, "_ask", return_value=({}, {}, "t")) as send:
            result = r.execute("weekly", "run", self.now)
        self.assertEqual(send.call_count, 1)
        self.assertEqual((result["status"], result["attempt"]), ("failed", 1))

    def test_stop(self):
        (self.dest/"DUR").touch()
        self.assertEqual(r.execute("weekly","run",self.now)["status"],"stopped")

    def test_each_grant_opens_only_its_own_call(self):
        for mode,grants in (("weekly",("weekly",)),("weekly",("astra","monthly")),
                            ("monthly",("monthly",)),("monthly",("astra","weekly"))):
            with self.subTest(mode=mode,grants=grants), self.only(*grants), patch.object(r,"execute") as execute:
                with self.assertRaises(PermissionError):self.example(mode)
                self.assertFalse((self.dest/"REPORT.md").exists())
                self.assertEqual(self.cli("run", mode)[0], 2)
                execute.assert_not_called()
        for extra in ((),("weekly_jev",)):
            with self.subTest(jev=extra), self.only("weekly","astra",*extra), \
                 patch.object(r.weekly_jev,"_client",side_effect=ValueError) as client:
                self.example("weekly")
                self.assertEqual(client.called,bool(extra))

    @contextmanager
    def session(self, on):
        """Record real Session prompts at the transport boundary, without a CLI."""
        self.sent = []
        def ask(tid, call, events, i, prompt, schema):
            self.sent.append(prompt)
            return dict(candidates=[], audit=[]), {}, tid
        with patch.multiple(r.modelio, remaining=lambda: 50, _command=lambda: ["fixture"],
                            _ask=ask, _connect=lambda p, cwd: ("t", None, None)), \
             patch.object(r.modelio.subprocess, "Popen"), \
             patch.object(r.config, "allowed", side_effect=on.__contains__):
            yield

    @contextmanager
    def withdraw(self, on, change, at, *, after_answer=False):
        """Withdraw a source or permission while the numbered source scan runs."""
        calls = []
        def sources(*args):
            if after_answer and not self.sent:
                return True
            calls.append(1)
            if len(calls) != at:
                return True
            on.discard(change)
            if change == "DUR":
                (self.dest/"DUR").touch()
            return change != "source"
        with self.session(on), patch.object(r.notes_auto, "guard", side_effect=sources):
            try:
                yield calls
            finally:
                (self.dest/"DUR").unlink(missing_ok=True)

    def test_a_grant_withdrawn_during_the_last_source_check_stops_the_send(self):
        # Before the session opens, as it opens, then right before the prompt leaves.
        for mode in ("weekly", "monthly"):
            for gone in (mode, "astra", "DUR", "expanded_astra"):
                grants = {"weekly", "monthly", "astra", "expanded_astra"}
                with self.subTest(mode=mode, gone=gone), self.withdraw(grants, gone, 3) as calls, \
                     patch.object(r.notes_auto, "EXPANDED", True), self.assertRaises(RuntimeError):
                    self.example(mode, real=True, guarded=True)
                self.assertEqual((len(calls), self.sent), (3, []))

    def test_weekly_consent_is_asked_again_when_the_jev_request_leaves(self):
        client = FakeClient()
        client.cfg["mode"] = "on"
        for gone in (None, "weekly", "astra", "weekly_jev", "DUR"):
            client._transport = MagicMock(side_effect=ValueError("offline"))
            grants = {"weekly", "astra", "weekly_jev"}
            with self.subTest(gone=gone), self.withdraw(grants, gone, 2, after_answer=True) as calls, \
                 patch.object(r.weekly_jev, "_client", return_value=client):
                try:
                    self.example("weekly", real=True, guarded=True)
                except PermissionError:
                    pass
                self.assertGreaterEqual(len(calls), 2)
                self.assertEqual(client._transport.call_count, int(gone is None))

    def test_switching_another_grant_does_not_discard_a_paid_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            cfg=dict({k:str(root/k) for k in ("vault","private","project","skill","state","trial","auto_dir")},
                     version=r.config.VERSION,research_dir=str(r.config.ROOT),weekly=True,astra=True,chat=True)
            file=root/"settings.json"
            file.write_text(json.dumps(cfg))
            with self.session({"weekly","astra"}),patch.object(r.config,"CONFIG",file), \
                 patch.object(r.config,"SETTINGS",dict(cfg)),patch.object(r.config,"allowed",ALLOWED):
                real=r.modelio._ask
                def ask(*args):
                    file.write_text(json.dumps(dict(cfg,chat=False)))  # while the answer is in flight
                    return real(*args)
                with patch.object(r.modelio,"_ask",ask):
                    self.example("weekly",real=True)
                self.assertEqual(len(self.sent),1)
                # The packet is bound to the vault and its folders. It closes under the grants of that day.
                meta=r.load(self.dest/"packet.json")["automation"]
                for change,same in ((dict(),True),(dict(chat=False,center=True),True),(dict(model="other",cli_sha256="new"),True),
                                    *((dict([(key,"other")]),False) for key in ("version","vault","state","project",
                                      "private","trial","skill","auto_dir","research_dir"))):
                    self.assertEqual(r.review.settings_digest(dict(cfg,**change))==meta["settings"],same,change)
                self.assertIs(meta["expanded_astra"],False)
                file.write_text(json.dumps(dict(cfg,weekly=False)))
                with self.assertRaises(PermissionError):self.example("weekly",real=True)
                self.assertEqual(len(self.sent),1)

    def test_only_a_change_in_the_scanned_chat_discards_a_paid_answer(self):
        def row(text,**gap):
            at=self.now+r.timedelta(**gap)
            return json.dumps(dict(type="user",timestamp=at.isoformat(),message=dict(content=text)))+"\n"
        later=row("Yarın hava nasıl?",minutes=6)
        cases=(("quiet",None,None,True),("later message","ask",later,True),("message without text","ask",row("",minutes=6),True),
               ("while scanning","scan",later,True),
               ("during every scan","every",later,True),("while a transcript is read","read",later,True),("new session","new",later,True),
               ("late arrival","ask",row("Vazgeçtim, cuma olsun.",hours=-3),False),("damaged row","ask","{\n",False),
               ("an old transcript the client deletes","old",None,True),("the quoted transcript is gone","gone",None,False))
        for name,when,line,kept in cases:
            with self.subTest(name),tempfile.TemporaryDirectory() as tmp:
                project=Path(tmp).resolve()/"-Bahce"
                project.mkdir()
                file=project/"demo.jsonl"
                file.write_text(row("Vana ölçümü her pazartesi yapılacak.",days=-2),encoding="utf8")
                for old in ("REPORT.md","packet.json"):(self.dest/old).unlink(missing_ok=True)
                if when in ("old","gone"):(project/"old.jsonl").write_text(row("Modele gitmeyen eski ileti",days=-3),encoding="utf8")
                def write():
                    with (project/"next.jsonl" if when=="new" else file).open("a",encoding="utf8") as out:out.write(line)
                real,scans=r.weekly.preview,[]
                def preview(*args,**kwargs):
                    found=real(*args,**kwargs)
                    scans.append(1)
                    if when=="every" or when=="scan" and len(scans)==1:write()
                    if when=="read" and 1<len(scans)<4:raise ValueError("Döküm güncelleniyor. Tekrar deneyin.")
                    return found
                reader=MagicMock(stats=[dict(seconds=3)])
                def ask(prompt,schema):
                    if when in ("ask","new","read"):write()
                    if when in ("old","gone"):(project/"old.jsonl" if when=="old" else file).unlink()
                    return dict(candidates=[dict(kind="learning",topic="Ölçüm günü",action="Takvimde göster.",
                                reason="Günü kesinleşti.",source_ids=["msg1"],confidence="high")],audit=[])
                reader.ask.side_effect=ask
                with patch.object(r,"PROJECT",project),patch.object(r.ozet,"motor",return_value=None),patch.object(r.weekly,"LIMIT",1), \
                     patch.object(r.notes_auto,"collect",return_value=([],{},dict(eligible_passages=0,undated_documents=0,source_read_errors=0))), \
                     patch.object(r.notes_auto,"filter_messages",side_effect=lambda v,s,p,rows:[dict(m) for m in rows if "eski" not in m["text"]]), \
                     patch.object(r.notes_auto,"guard",return_value=True),patch.object(r.weekly,"preview",side_effect=preview), \
                     patch.object(r.modelio,"Session",return_value=reader),patch.object(r,"sleep",create=True):
                    if kept:
                        self.assertEqual(r.run_review("weekly",date(2026,12,20),self.now,self.dest)["selected_messages"],1)
                    else:
                        with self.assertRaises(PermissionError):r.run_review("weekly",date(2026,12,20),self.now,self.dest)
                    self.assertEqual((self.dest/"REPORT.md").exists(),kept)
                    if kept:  # the packet can still be closed, and what came later is left for the next week
                        saved=r.load(self.dest/"packet.json")
                        found=real(project,self.dest/"history",enabled=True,now=self.now,allow_large=True)
                        self.assertEqual(found["batch"]==saved["batch"],when!="old")
                        self.assertLessEqual({m["id"] for m in found["messages"]},set(saved["automation"]["scanned"]))

    def test_a_changed_batch_stays_refused_after_an_optional_reader_swallowed_the_first_refusal(self):
        # The Jev meter turns a refusal into "stopped" and the run goes on to its last look at the sources.
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/"demo.jsonl"
            file.write_text("{}\n",encoding="utf8")
            views=iter([dict(batch="scanned",since=None,messages=[],project="p",skipped_private=0,skipped_links=0,sessions=1)])
            answers=[]
            def build(view,notes,ask,jev,**_):
                file.write_text("{}\n{}\n",encoding="utf8")
                answers.extend(jev.guard() for _ in range(3))
                raise PermissionError("stop here")
            with patch.object(r,"PROJECT",Path(tmp).resolve()),patch.object(r.notes_auto,"collect",return_value=([],{},{})), \
                 patch.object(r.notes_auto,"filter_messages",return_value=[]),patch.object(r.notes_auto,"guard",return_value=True), \
                 patch.object(r.weekly,"preview",side_effect=lambda *a,**k:next(views,dict(batch="changed",messages=[dict(id="n",session="s")]))), \
                 patch.object(r.weekly_jev,"Meter",side_effect=lambda v,s,guard,**k:MagicMock(guard=guard)), \
                 patch.object(r.config,"permitted",return_value=True),patch.object(r.config,"allowed",return_value=r.notes_auto.EXPANDED), \
                 patch.object(r.weekly_auto,"build",side_effect=build),self.assertRaisesRegex(PermissionError,"stop here"):
                r.run_review("weekly",date(2026,12,20),self.now,self.dest)
            self.assertEqual(answers,[False]*3)

    def test_no_report_is_written_when_the_last_look_at_the_sources_says_no(self):
        for mode in ("weekly", "monthly"):
            with self.withdraw({mode, "astra"}, None, None) as scans:
                self.example(mode, guarded=True)
            last = len(scans)
            self.assertGreater(last, 0)
            for change in (None, "source", mode, "DUR"):
                for name in ("REPORT.md", "packet.json"):
                    (self.dest / name).unlink(missing_ok=True)
                with self.subTest(mode=mode, change=change), self.withdraw({mode, "astra"}, change, last):
                    with self.assertRaises(PermissionError) if change else nullcontext():
                        self.example(mode, guarded=True)
                    self.assertEqual((self.dest/"REPORT.md").exists(), not change)
                    self.assertEqual((self.dest/"packet.json").exists(), mode == "weekly" and not change)

    def test_a_source_that_changes_after_the_answer_leaves_no_report(self):
        fresh=[True]
        def render(report):
            fresh[0]=False
            return "text"
        with self.session({"monthly","astra"}),patch.object(r.strategy,"render",side_effect=render), \
             patch.object(r.notes_auto,"guard",side_effect=lambda *args:fresh[0]):
            with self.assertRaises(PermissionError):self.example("monthly",guarded=True)
        self.assertFalse((self.dest/"REPORT.md").exists())

    def test_a_packet_names_the_scope_its_notes_were_chosen_in(self):
        for wide in (False,True):
            with self.session({"weekly","astra"}|({"expanded_astra"} if wide else set())), \
                 patch.object(r.notes_auto,"EXPANDED",wide):
                self.example("weekly")
            self.assertIs(r.load(self.dest/"packet.json")["automation"]["expanded_astra"],wide)

    def example(self,mode,real=False,guarded=False,monthly_kind="progress",**coverage):
        monthly=mode=="monthly"
        note1="Kurgusal bahçede sulamayı iki bölgeye ayırmak gerekiyor."
        note2="Bahçenin ilk bölümünde vana denetimi tamamlandı."
        notes=[dict(id="n1",date="2026-12-03",project="p1",text=note1),
               dict(id="n2",date="2026-12-10",project="p1",text=note2)]
        mapping={"n1":{"path":"x.md"},"n2":{"path":"y.md"}}
        raw=[dict(id="a"*64,session="b"*20,role="user",at="2026-12-19T14:30:00+00:00",
                  text="İkinci vana için ölçüm tarihi 24 Aralık olarak kesinleşti. Takvime yazılmadı.")]
        view=dict(batch="c"*64,since=None,scanned=["a"*64],messages=[dict(raw[0],id="msg1")],rejected=[],accepted=[],pending=[],project="test")
        scope=dict(notes_scan=dict(eligible_passages=2,undated_documents=0,source_read_errors=0),
                   chat_status="ok",messages_seen=1,eligible_messages=1)
        scope.update(coverage)
        sample=(notes,mapping,None if monthly else view,[] if monthly else raw,None,scope)
        def ask(prompt,schema):
            if monthly:
                return dict(goals=[dict(id="aa",note="n2",target=note1)],
                            events=[dict(goal="aa",note="n1",kind=monthly_kind,fact=note2,pattern="")],patterns=[])
            return dict(candidates=[dict(kind="learning",topic="Ölçüm günü",action="Takvimde göster.",
                        reason="Tarihi kesinleşti.",source_ids=["msg1"],confidence="high")],audit=[])
        session=nullcontext()
        if not real:
            reader=MagicMock(stats=[dict(seconds=3)])
            reader.ask.side_effect=ask
            session=patch.object(r.modelio,"Session",return_value=reader)
        sources=nullcontext() if guarded else patch.object(r.notes_auto,"guard",return_value=True)
        with patch.object(r,"inputs",return_value=sample),sources,session:
            end=date(2026,12,31) if monthly else date(2026,12,20)
            counts=r.run_review(mode,end,self.now,self.dest)
            if not real:
                reader.ask.assert_called_once()
                self.prompt=reader.ask.call_args.args[0]
            self.assertTrue((self.dest/"REPORT.md").is_file())
            if not monthly:
                self.assertNotIn(raw[0]["text"],(self.dest/"packet.json").read_text("utf8"))
                if counts["proposals"] and not real:
                    saved=r.load(self.dest/"packet.json")
                    self.assertEqual(saved["candidates"][0]["source_ids"],["a"*64])
                    self.assertEqual(saved["automation"]["messages"],["a"*64])
                    self.assertEqual(counts["packet_sha256"],r.hashlib.sha256((self.dest/"packet.json").read_bytes()).hexdigest())
            else:
                self.assertGreaterEqual(counts["goals"],1)
            return counts

    def test_weekly_names_each_gap_in_the_chat_scan(self):
        warning="Sohbet kapsamı eksik. Görünmeyen konuşmadan sonuç çıkarma."
        note="Sohbet kapsamı eksik. Seçim dışında kalan iletiler veya dökümler var."
        for gap in ({},dict(skipped_private=1),dict(skipped_links=1),dict(messages_seen=2)):
            with self.subTest(gap=gap):
                self.example("weekly",**gap)
                self.assertEqual(warning in self.prompt,bool(gap))
                self.assertEqual(note in (self.dest/"REPORT.md").read_text("utf8"),bool(gap))

    def test_local_comparison_needs_the_research_grant_and_its_own_flag(self):
        import embedding
        trial=self.dest/"trial"
        trial.mkdir()
        grants={"center"}
        with patch.object(r,"TRIAL",trial),patch.object(r.config,"allowed",side_effect=grants.__contains__), \
             patch.object(embedding,"EmbeddingIndex") as index,patch.object(r,"refresh",return_value={}) as view:
            with self.assertRaises(PermissionError):
                r.execute(None,"view",self.now,local_compare=True)
            grants.add("research")
            (trial/"DUR").touch()
            with self.assertRaises(PermissionError):
                r.execute(None,"view",self.now,local_compare=True)
            (trial/"DUR").unlink()
            r.execute(None,"view",self.now)
            index.assert_not_called()
            self.assertIsNone(view.call_args.args[1])
            r.execute(None,"view",self.now,local_compare=True)
            index.assert_called_once()
            self.assertIs(view.call_args.args[1],index.return_value.__enter__.return_value)

    def test_local_comparison_is_only_an_option_of_view(self):
        with patch.object(sys,"argv",["runner.py","status","weekly","--local-compare"]), \
             patch.object(sys,"stderr"),self.assertRaises(SystemExit):
            r.main()

    def test_late_weekly_report_distinguishes_note_and_chat_dates(self):
        self.now = datetime(2026,12,21,1,15,tzinfo=r.TZ)
        self.example("weekly")
        report = (self.dest/"REPORT.md").read_text("utf8")
        self.assertIn("Notlar için dönem sonu 2026-12-20", report)
        self.assertIn("Sohbet taraması " + self.now.isoformat(timespec="minutes"), report)
        self.assertEqual(r.load(self.dest/"packet.json")["automation"]["at"], self.now.isoformat())

    def test_notes_only_weekly_report_claims_no_chat_scan(self):
        self.now = datetime(2026,12,21,1,15,tzinfo=r.TZ)
        notes=[dict(id="n1",date="2026-12-03",project="p1",text="Kurgusal bahçede İğdır vanası denetlendi.")]
        view=dict(project="notes",batch="notes-only",messages=[],accepted=[],pending=[],rejected=[])
        scope=dict(notes_scan=dict(eligible_passages=1,undated_documents=0,source_read_errors=0),
                   chat_status="FileNotFoundError",messages_seen=0,eligible_messages=0)
        reader=MagicMock(stats=[dict(seconds=3)])
        reader.ask.return_value=dict(candidates=[],audit=[])
        with patch.object(r,"inputs",return_value=(notes,{"n1":{"path":"x.md"}},view,[],None,scope)), \
             patch.object(r.notes_auto,"guard",return_value=True), \
             patch.object(r.modelio,"Session",return_value=reader):
            counts=r.run_review("weekly",date(2026,12,20),self.now,self.dest)
        self.assertEqual((counts["audit_uncertain"], counts["audit_total"]), (0, 0))
        report=(self.dest/"REPORT.md").read_text("utf8")
        self.assertIn("Notlar için dönem sonu 2026-12-20.", report)
        self.assertIn("Sohbet kapsamı eksik.", report)
        self.assertIn("Sohbet kapsamı eksik", reader.ask.call_args.args[0])
        self.assertNotIn("FileNotFoundError", reader.ask.call_args.args[0])
        self.assertNotIn("Sohbet taraması", report)


    def test_csharp_is_a_language_name_throughout_the_weekly_report(self):
        import center
        view = dict(batch="demo", project="notes", messages=[], accepted=[], pending=[], rejected=[])
        notes = [dict(id="n1", date="2026-12-03", project="p1", text="C# örneklerini güncelle.")]
        proposal = dict(kind="learning", topic="C# örnekleri", reason="C# 8 örnekleri eksik.",
                        action="C#8 örneklerini gözden geçir.", source_ids=["n1"], confidence="high")
        ask = MagicMock(return_value=dict(candidates=[proposal], audit=[]))
        _, result = r.weekly_auto.build(view, notes, ask)
        ask.assert_called_once()
        report = r.summary_weekly(result, dict(result["coverage"], messages_seen=0))
        self.assertIn("### C# örnekleri", report)
        self.assertIn(proposal["action"], report)
        with patch.object(r.ozet, "tam_suzgec", return_value=True):
            self.assertEqual(center._label(proposal["topic"]), proposal["topic"])
        self.assertIsNone(r.weekly_auto.MARKUP.search("Issue #42 kapanışı"))

    def test_weekly_report_uses_runner_timezone(self):
        # The fixture's 14:30 UTC message is already on the next day at UTC+10.
        for hours,day in ((10,"20"),(-5,"19")):
            with patch.object(r,"TZ",r.timezone(r.timedelta(hours=hours))):
                self.example("weekly")
                self.assertIn("msg1 (2026-12-"+day+")",(self.dest/"REPORT.md").read_text("utf8"))


    def test_unreadable_knowledge_index_keeps_the_finished_monthly_review(self):
        index = self.dest / "knowledge/index.md"
        index.parent.mkdir()
        index.write_bytes("Ölçüm verileri".encode("cp1254"))
        with patch.object(r, "VAULT", self.dest):
            counts = self.example("monthly", monthly_kind="lesson")
        self.assertEqual((counts["goals"], counts["lessons"], counts["uncertain"]), (1, 0, 1))
        self.assertIn("Öğrenimin arama kanıtı", (self.dest / "REPORT.md").read_text("utf8"))

    def test_knowledge_index_removed_during_read_is_unknown(self):
        index = self.dest / "knowledge/index.md"
        index.parent.mkdir()
        index.touch()
        with patch.object(r, "VAULT", self.dest), patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertIsNone(r.knowledge_check("Ölçüleri ayrı yaz."))

    def test_knowledge_check_does_not_confirm_partial_words(self):
        index=self.dest/"knowledge/index.md"
        index.parent.mkdir()
        with patch.object(r,"VAULT",self.dest):
            for text,fact in (("Sipariş verildiğinde stok güncellenecek.","Sipariş verildi"),
                              ("Sipariş alındı.","iş alındı")):
                with self.subTest(text=text,fact=fact):
                    index.write_text(text,encoding="utf8")
                    self.assertIsNone(r.knowledge_check(fact))

    def test_knowledge_check_respects_token_boundaries_from_topic(self):
        index=self.dest/"knowledge/index.md"
        index.parent.mkdir()
        with patch.object(r,"VAULT",self.dest):
            for token in ("C++", "C#"):
                with self.subTest(token=token):
                    index.write_text(f"Eğitim {token} örnekleri",encoding="utf8")
                    self.assertIsNone(r.knowledge_check("Eğitim C"))
                    self.assertIs(r.knowledge_check(f"Eğitim {token}"),True)

    def test_knowledge_check_still_finds_whole_phrases(self):
        index=self.dest/"knowledge/index.md"
        index.parent.mkdir()
        with patch.object(r,"VAULT",self.dest):
            for text in ("Sipariş verildi", "Bugün sipariş verildi, teslimat yarın.",
                         "Sipariş verildiğinde stok güncellenecek. Bugün sipariş verildi."):
                with self.subTest(text=text):
                    index.write_text(text,encoding="utf8")
                    self.assertIs(r.knowledge_check("sipariş verildi"),True)

    def test_monthly_report_counts_decisions_in_the_runner_timezone(self):
        # Closed on 1 January 00:30 at UTC+3, still 31 December at UTC.
        closed=dict(project="P",batch="b",closed_at="2026-12-31T21:30:00+00:00",
                    decisions=[dict(topic="Vana",decision="accept",reason="Uygun")])
        (self.dest/"project").mkdir()
        with patch.object(r,"PROJECT",self.dest/"project"),patch.object(r.weekly,"history",return_value=[closed]):
            for hours,count in ((3,0),(0,1)):
                with patch.object(r,"TZ",r.timezone(r.timedelta(hours=hours))):
                    self.example("monthly")
                self.assertIn(f"Haftalık · {count} kapanış",(self.dest/"REPORT.md").read_text("utf8"))


if __name__=="__main__":
    if sys.argv[1:]==["--synthetic-astra"]:
        for mode in ("weekly","monthly"):
            case=Flow()
            case.setUp()
            try:
                print(mode,case.example(mode,True),flush=True)
            finally:
                case.doCleanups()
    else:
        unittest.main()
