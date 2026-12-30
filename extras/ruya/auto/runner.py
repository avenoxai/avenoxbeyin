"""Local Rüya automation. Autonomous reading and reports only, never approvals."""
from __future__ import annotations
from pathlib import Path
from datetime import date, datetime, timezone, timedelta, time
from contextlib import contextmanager
from time import sleep
import hashlib, os, sys, json, re, argparse

HERE = Path(__file__).resolve().parent
V3 = HERE.parent / "research"
sys.path.extend(map(str,(HERE,V3)))
try:
    import ruya_settings as config
except ValueError as exc:
    if __name__ != "__main__": raise
    sys.exit(str(exc))
from ruya_files import write_file

VAULT = config.path("vault")
SKILL = config.path("skill") if config.SETTINGS else HERE.parents[1]/"ruya"
PRIVATE = config.path("private")
STATE = config.path("state")
PROJECT = config.path("project")
TRIAL = config.path("trial")
TZ = timezone(timedelta(minutes=config.SETTINGS.get("utc_offset_minutes",180)))
FIRST = {k:date.fromisoformat(config.SETTINGS.get("first_"+k,"9999-12-31"))
         for k in ("weekly","monthly")}
sys.path.append(str(SKILL))
import ozet, weekly, strategy, review
import weekly_auto, monthly_auto, notes_auto, modelio, weekly_jev

notes_auto.EXPANDED = config.allowed("expanded_astra")
notes_auto.HISTORY = TRIAL
notes_auto.IDENTITIES = TRIAL/"remote-identities.json"


def refresh(now, encoder=None):
    if not config.allowed("center"):
        return dict(status="disabled")
    weekly._directory(TRIAL,optional=True)
    TRIAL.mkdir(mode=0o700,parents=True,exist_ok=True)
    import center
    # The setup writes both dates, also for the report nobody chose.
    first = {mode:day if config.permitted("astra",mode) else date.max for mode,day in FIRST.items()}
    return center.refresh(vault=VAULT, private=PRIVATE, trial=TRIAL, project=PROJECT,
                          now=now, first=first, encoder=encoder, state=STATE,
                          permitted=lambda:config.permitted("center"))


def update_view(now, encoder=None):
    try:
        result = refresh(now, encoder)
    except Exception as exc:
        result = dict(status="failed",**problem(exc))
    atom(PRIVATE/"center-status.json",dict(updated=now.isoformat(),**result))
    return result


def period(mode, now):
    local = now.astimezone(TZ)
    d = local.date()
    if mode == "weekly":
        due = d - timedelta(days=(d.weekday()-6)%7)
        if d == due and local.time() < time(12): due -= timedelta(days=7)
        return due, due
    if mode != "monthly": raise ValueError("mode")
    due = d.replace(day=1)
    if d == due and local.time() < time(12,30):
        due = (due-timedelta(days=1)).replace(day=1)
    return due, due-timedelta(days=1)


def atom(p, obj):
    write_file(p, (obj if isinstance(obj,str) else json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)).encode("utf8"))


def load(p):
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_nlink>1: raise ValueError("invalid state")
        data=json.loads(p.read_text("utf-8-sig"))
        if not isinstance(data,dict): raise ValueError("invalid state")
        return data
    except (OSError,ValueError,RecursionError) as exc:
        raise ozet.dosya_hatasi(p,None if p.is_symlink() else exc,STATUS_STEP) from exc


STATUS_STEP="Dosyayı başka yere taşıyın; sonraki çalıştırma bu dönemi yeniden inceler."


def problem(exc):
    """The error name as before. Our own sentence about a broken file is added, no other message text."""
    if not isinstance(exc,ozet.DosyaHatasi): return dict(error=type(exc).__name__)
    return dict(error=type(exc.__cause__ or ValueError()).__name__,mesaj=str(exc))


class NoSources(RuntimeError):
    unsent=True # an empty scan costs nothing, so notes that arrive later still get their report


@contextmanager
def lock(folder, tries=1):
    path = folder / "runner.lock"
    if path.is_symlink() or (path.exists() and path.stat().st_nlink>1): raise ValueError("lock")
    with path.open("a+b") as f:
        f.seek(0)
        for left in reversed(range(tries)):
            try:
                if os.name=="nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except (BlockingIOError,PermissionError): # held by another job, on Windows a PermissionError
                if not left: raise
                sleep(10)
        yield


def snapshot():
    weekly._directory(PROJECT)
    return tuple(sorted((f.name,f.stat().st_size,f.stat().st_mtime_ns,f.stat().st_ino)
                        for f in ozet.dokumler(PROJECT)[0]))


def safe_line(text):
    return weekly_auto.MARKUP.sub(" "," ".join(str(text).split()))


def summary_weekly(check, scope):
    counts = check["audit"]
    result = ["# Haftalık Rüya", "",
              "Yalnız öneri. Otomatik karar verilmedi. Kaynakları uygulamadan önce yeniden denetle.", "",
              f"Seçilen konuşma iletileri {scope['messages_used']} / {scope['messages_seen']}. "
              f"Seçilen not parçaları {scope['notes_used']} / {scope['notes_total']}.",
              f"Denetlenen aday satır {counts['total']}. İzlenen {counts['tracked']}, kapalı {counts['closed']}, "
              f"bekletilen {counts['parked']}, kayıp {counts['missing']}, belirsiz {counts['uncertain']}.",
              "Sayılar seçili kanıtları gösterir. Bir satırda birden çok iş olabilir."]
    if scope.get("chat_status") != "ok":
        result.append("Sohbet kapsamı eksik. Yalnız izinli notlar değerlendirildi.")
    elif scope.get("chat_partial"):
        result.append("Sohbet kapsamı eksik. Seçim dışında kalan iletiler veya dökümler var.")
    for group,name in (("proposals","Öneriler"),("open","Açık işler"),("uncertain","Emin değilim")):
        result.extend(["","## "+name,""])
        if not check[group]: result.append("Bu bölümde doğrulanmış yeni öneri yok.")
        for row in check[group]:
            result.extend(["### "+safe_line(row["topic"]),safe_line(row["reason"]),"",
                           "Öneri · "+safe_line(row["action"]),"",
                           "Dayanak · "+", ".join(k+" ("+scope["evidence_dates"][k]+")" for k in row["source_ids"]),""])
    return "\n".join(result)


def knowledge_check(fact):
    # Only the local index is checked. An unmatched sentence is not proof of absence.
    path=VAULT/"knowledge/index.md"
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 5_000_000: return None
    try: text=weekly._topic(path.read_text("utf8"))
    except (OSError,UnicodeError): return None # the paid answer is worth more than this one check
    phrase=weekly._topic(fact)
    if phrase and f" {phrase} " in f" {text} ": return True
    return None


def covered(end):
    """How many days of notes no weekly report has seen, and when the last one read the chat. Four weeks at most."""
    days, span = None, 7
    for back in range(7,29,7):
        try:
            last=load(PRIVATE/f"weekly-{end-timedelta(days=back)}"/"status.json")
            # Even if the first run failed, its week still belongs in the next report.
            if last["status"] in ("failed","running","ok"):
                span = min(28, back+7)
            if last["status"]!="ok": continue
            days=days or back
            if last["counts"]["chat_status"]=="ok": return days,last["start"]
        except (ValueError,LookupError,TypeError): continue # no such report, or one nobody can read
    since = datetime.combine(end-timedelta(days=span), time(12), TZ).isoformat() if span>7 else None
    return days or span,since


def inputs(mode, end, now):
    view=None
    stamp=None
    raw=[]
    scope={"version":config.VERSION,"expanded_astra":notes_auto.EXPANDED}
    days,since=covered(end) if mode=="weekly" else (None,None)
    if mode=="weekly":
        try:
            stamp=snapshot()
            # The prompt is cut to its own limit, so a busy week needs no second consent.
            view=weekly.preview(PROJECT, PRIVATE/"history", enabled=True, now=now, allow_large=True, since=since)
            scope.update(chat_status="ok",messages_seen=len(view["messages"]),
                         skipped_private=view["skipped_private"],skipped_links=view["skipped_links"],
                         sessions=view["sessions"])
            view["scanned"]=[m["id"] for m in view["messages"]]
            raw=notes_auto.filter_messages(VAULT,STATE,PRIVATE,view["messages"])
            if any(not re.fullmatch("[a-f0-9]{64}",r["id"]) for r in raw): raise ValueError("message ID")
            scope["eligible_messages"]=len(raw)
            # Only opaque local-to-this-run labels are visible to the model.
            rows=[]
            for n,r in enumerate(raw):
                mid="msg"+str(n+1)
                rows.append(dict(r,id=mid))
            view["messages"]=rows
        except (FileNotFoundError,PermissionError,ValueError) as exc:
            if view is not None: raise
            if (isinstance(exc,ozet.DosyaHatasi) and exc.__cause__ is not None
                    and not isinstance(exc.__cause__,(FileNotFoundError,PermissionError,ValueError))): raise
            # Do not silently report a full weekly pass, and do not advance a cursor.
            scope.update(chat_status=problem(exc)["error"],messages_seen=0,eligible_messages=0)
            stamp=None
            view=dict(project="notes",batch="notes-only",messages=[],accepted=[],pending=[],rejected=[])
    notes, mapping, stats = notes_auto.collect(VAULT,STATE,PRIVATE,end.isoformat(),mode,messages=raw,days=days)
    if view and any(row["id"] in mapping for row in view["messages"]):
        raise ValueError("alias collision")
    scope.update(selected_notes=len(notes),notes_scan=stats)
    return notes,mapping,view,raw,stamp,scope


def run_review(mode,end,now,dest,*,probe=False):
    notes,mapping,view,raw,stamp,scope=inputs(mode,end,now)
    elapsed=[]
    def permitted(*extra):
        # The notes were chosen under this scope. Narrowing it stops the run, widening it changes nothing.
        return (config.permitted(mode,"astra",*extra,stops=(HERE,PRIVATE))
                and config.allowed("expanded_astra") is notes_auto.EXPANDED)
    def same_chat():
        # The user may keep writing while the answer is on its way. A message later than the scan waits for the
        # next week and must not discard the paid report. A change in the scanned batch still stops the run,
        # unless Claude Code deleted an old transcript of which nothing was sent.
        nonlocal stamp
        for wait in (0,1,1,1,1): # the reader refuses a transcript that grows while it is read
            sleep(wait)
            current=snapshot()
            if stamp==current: return True
            try: found=weekly.preview(PROJECT,PRIVATE/"history",enabled=True,now=now,allow_large=True,since=view["since"])
            except (OSError,ValueError,ozet.Hata): continue
            sent={raw[int(m["id"][3:])-1]["id"] for m in weekly_auto._select(view,notes)[0]}
            if not sent<={m["id"] for m in found["messages"]}<=set(view["scanned"]):
                return False # the stamp stays old, so every later look refuses too
            # Rows that land during this scan are later than the batch too. The next look scans them.
            stamp=current
            return True
        return False
    def guard():
        return ((probe and config.permitted(stops=(HERE,PRIVATE)) or permitted())
                and (stamp is None or same_chat())
                and notes_auto.guard(VAULT,STATE,PRIVATE,notes,mapping,raw))
    if probe:
        if view:
            _,_,_,coverage=weekly_auto._select(view,notes)
            scope["coverage"]=coverage
        scope["guard"]=guard()
        return scope
    def ask(prompt,schema):
        reader=modelio.Session(mode,None)
        reader.guard=guard
        reader.permitted=permitted
        try:
            if not guard(): raise PermissionError("authorization changed")
            with reader:
                result=reader.ask(prompt,schema)
                elapsed.extend([{k:s.get(k) for k in ("seconds","input_tokens","cached_input_tokens","output_tokens")} for s in reader.stats])
                return result
        except Exception as exc:
            exc.unsent=not elapsed and not reader.turn_started
            raise
    commit_packet=None
    if mode=="weekly":
        meter=weekly_jev.Meter(VAULT,STATE,guard,enabled=lambda:permitted("weekly_jev"))
        partial=(scope["chat_status"]!="ok" or bool(scope.get("skipped_private") or scope.get("skipped_links"))
                 or scope["messages_seen"]>scope["eligible_messages"])
        packet, checked=weekly_auto.build(view,notes,ask,jev=meter,tz=TZ,chat_partial=partial)
        scope.update(checked["coverage"])
        if not elapsed: raise NoSources("no weekly sources")
        text=summary_weekly(checked,scope)+weekly_jev.render(scope["jev"])
        summary=dict(proposals=len(checked["proposals"]),open=len(checked["open"]),
                     uncertain=len(checked["uncertain"]),selected_messages=scope["messages_used"],
                     audit_total=checked["audit"]["total"],audit_uncertain=checked["audit"]["uncertain"],
                     selected_notes=scope["notes_used"],chat_status=scope["chat_status"])
        aliases={"msg"+str(i+1):r["id"] for i,r in enumerate(raw)}
        for item in packet["candidates"]+packet["audit"]:
            item["source_ids"]=[aliases.get(k,k) for k in item["source_ids"]]
        # Rebind only to the underlying local evidence. Never copy chat text into the report.
        if view["project"]!="notes":
            bound,_,_=review.prepare(dict(view,messages=raw),packet)
            if bound["excluded"]: raise ValueError("recheck failed")
            if not guard(): raise PermissionError("source changed")
            selected = [mid for alias,mid in aliases.items() if alias in scope["evidence_dates"]]
            packet["automation"] = dict(
                version=config.VERSION, at=now.isoformat(), messages=selected, scanned=view["scanned"],
                notes=[n for n in notes if n["id"] in packet["notes"]],
                mapping={k:mapping[k] for k in packet["notes"]}, since=view["since"],
                settings=review.settings_digest(config.SETTINGS), expanded_astra=notes_auto.EXPANDED,
                chat_hash=review.digest([r for r in raw if r["id"] in set(selected)]))
            commit_packet=packet
        sources=dict(notes=mapping,messages={"msg"+str(i+1):dict(at=r["at"],session=r["session"]) for i,r in enumerate(raw)})
    else:
        info={}
        data=monthly_auto.build(notes,end.isoformat(),ask,diagnostics=info,knowledge_check=knowledge_check)
        if not elapsed: raise NoSources("no monthly sources")
        scope.update(info)
        if PROJECT.is_dir():
            data["weeks"]=weekly.history(PROJECT,PRIVATE/"history",enabled=True)
        trial=TRIAL
        report=strategy.build_report(data,as_of=end.isoformat(),enabled=True,tz=TZ,
                                     trial_home=trial if (trial/"trial.db").is_file() else None)
        text=strategy.render(report)
        sources=dict(notes=mapping)
        summary=dict(goals=len(report["trajectory"]),stalled=len(report["stalled"]),
                     patterns=len(report["patterns"]),lessons=len(report["lessons"]),
                     uncertain=len(report["uncertain"]),selected_notes=info["sent"])
        if info.get("verified_projects",0)<2:
            text+="\nİki farklı projeden izinli kanıt yok. Projeler arası karşılaştırma yapılamadı.\n"
        if info["invalid_goals"] or info["invalid_events"]:
            text+="\nBazı hedef veya olaylar dayanak denetiminde elendi. Sayılar kapsam dosyasındadır.\n"
    scan=scope["notes_scan"]
    text+=("\n\n## İncelenen kapsam\n\n"
           f"Uygun not parçaları {scan['eligible_passages']}. İncelemeye giren {summary['selected_notes']}. "
           f"İncelemeye girmeyen {scan['eligible_passages']-summary['selected_notes']}. "
           f"Tarihi olmayan belgeler {scan.get('undated_documents',0)}. Okuma hatası {scan['source_read_errors']}.\n")
    if mode == "weekly":
        text+=(f"İlk taramada gizlilik nedeniyle atlanan {scope.get('skipped_private',0)}. "
               f"Atlanan bağlantı {scope.get('skipped_links',0)}. "
               f"Sonraki elemede ayrılan {scope['messages_seen']-scope['eligible_messages']}. "
               f"Kapsam dışında kalan {scope['eligible_messages']-summary['selected_messages']}.\n")
        # Notes use the scheduled date. Conversation preview and revalidation
        # share the actual scan instant, even when the machine wakes up late.
        text += "\nNotlar için dönem sonu " + end.isoformat() + ". O gün yazılan sıradan notlar sonraki rapora kalır."
        if scope.get("chat_status") == "ok":
            cutoff = now.astimezone(TZ).isoformat(timespec="minutes")
            text += " Sohbet taraması " + cutoff + " anına kadar."
    else:
        text += "\n\nDönem sonu " + end.isoformat() + "."
    text += " Kaynak anahtarı aynı klasördeki sources.json dosyasında.\n"
    if config.cleared(guard,permitted): raise PermissionError("source changed")
    if commit_packet is not None:
        atom(dest/"packet.json",commit_packet)
        summary["packet_sha256"]=hashlib.sha256((dest/"packet.json").read_bytes()).hexdigest()
    atom(dest/"sources.json",sources)
    atom(dest/"coverage.json",dict(scope=scope,usage=elapsed))
    atom(dest/"REPORT.md",text)
    return summary


def execute(mode,action,now,*,local_compare=False):
    if action=="view":
        weekly._directory(PRIVATE)
        with lock(PRIVATE):
            if local_compare:
                if not config.allowed("research") or (TRIAL/"DUR").exists():
                    raise PermissionError("comparison disabled")
                from embedding import EmbeddingIndex
                with EmbeddingIndex(TRIAL/"embeddings.bin",model="e5-base",timeout=30) as encoder:
                    return update_view(now, encoder)
            return update_view(now)
    due,end=period(mode,now)
    key=mode+"-"+due.isoformat()
    dest=PRIVATE/key
    base=dict(version=config.VERSION,mode=mode,scheduled_for=due.isoformat(),period_end=end.isoformat())
    weekly._directory(PRIVATE)
    if action=="probe":
        # Simulate the selection only. No external call or production job.
        when=now.date() if mode=="weekly" else now.date().replace(day=1)-timedelta(days=1)
        with lock(PRIVATE):
            return dict(probe=True,period_end=when.isoformat(),scope=run_review(mode,when,now,None,probe=True))
    if due < FIRST[mode]: return dict(mode=mode,status="not_due",first=FIRST[mode].isoformat())
    weekly._directory(dest,optional=True)
    status=dest/"status.json"
    if action=="status":
        return load(status) if status.exists() else dict(**base,status="missing")
    if action!="run": raise ValueError
    # The weekly task has one start a week. The monthly one or a refreshed center may be at work right then.
    with lock(PRIVATE,240):
        if status.exists():
            previous=load(status)
            if any(not isinstance(previous.get(k),t) for k,t in (("status",str),("attempt",int),("start",str))):
                raise ozet.DosyaHatasi(f"{status} içinde status, attempt ya da start alanı eksik veya geçersiz. {STATUS_STEP}")
            if previous["status"]=="running":
                if now-datetime.fromisoformat(previous["start"])<timedelta(minutes=40):
                    return previous
                if previous["attempt"]>=2:
                    # The retry was interrupted. Report it without starting a third paid run.
                    previous.update(status="failed",error="InterruptedError")
                    atom(status,previous)
            if previous["status"]=="ok" or previous["attempt"]>=2:
                return previous
        if (HERE/"DUR").exists() or (PRIVATE/"DUR").exists(): return dict(**base,status="stopped")
        dest.mkdir(exist_ok=True)
        base.update(start=now.isoformat(),attempt=(previous["attempt"]+1 if status.exists() else 1))
        atom(status,dict(**base,status="running"))
        try:
            details=run_review(mode,end,now,dest)
            out=dict(**base,status="ok",counts=details,report=str(dest/"REPORT.md"))
        except Exception as e:
            # Out of quota, signed out or a CLI that updated itself: nothing was sent, so no try is used up.
            base["attempt"]-=getattr(e,"unsent",False)
            out=dict(**base,status="failed",**problem(e))
        atom(status,out)
        # The paid job is committed. A view failure can only retry the projection.
        if config.allowed("center"):
            update_view(now)
        return out


def _pin_reason(pin):
    try:
        ozet._kurulum_ayari(VAULT)
    except (OSError,ValueError) as exc:
        return ozet.dosya_nedeni(pin,exc)
    return "okunuyor ama gösterdiği state ya da motor kullanılamıyor" if pin.is_file() else ozet.dosya_nedeni(pin)


def main():
    ozet.komut_cikisi()
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action",choices=["status","probe","run","view"])
    parser.add_argument("mode",nargs="?",choices=["weekly","monthly"])
    parser.add_argument("--local-compare",action="store_true")
    args=parser.parse_args()
    if args.local_compare and args.action!="view":parser.error("comparison requires view")
    try:
        if not config.SETTINGS: raise ozet.DosyaHatasi(config.missing())
        if config.path("auto_dir") != HERE or (args.action!="view" and not args.mode):
            raise ValueError("configuration and mode required")
        if args.action=="run" and not (config.allowed("astra") and config.allowed(args.mode)):
            raise PermissionError("review disabled")
        if args.action not in ("status","view") and not ozet.tam_suzgec():
            pin=VAULT/".beyin-runtime.json"
            raise ozet.DosyaHatasi(f"Kasanın sır filtresi ya da state klasörü kullanılamıyor: {pin} "
                                   f"{_pin_reason(pin)}. beyin.py doctor çalıştırın.") from RuntimeError("no filter")
        result=execute(args.mode,args.action,datetime.now(TZ),local_compare=args.local_compare)
        if sys.stdout is not None: print(json.dumps(result,default=str))
        return 1 if result.get("status")=="failed" else 0
    except Exception as e:
        if sys.stdout is not None: print(json.dumps(dict(status="error",**problem(e))))
        return 2

if __name__=="__main__":
    sys.exit(main())
