import argparse
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from v3_extras_kulak_goz_test import Base, inspect_args, kg
from v3_extras_kapak_uretimi_test import limit_from_hang

REF = "sediment://file_0001"

def call(tool, arguments, data=None, status="completed", media=""):
    """One finished MCP call as `codex exec --json` prints it."""
    content = [{"type": "text", "text": json.dumps(data or {})}]
    if media:
        content.append({"type": "image", "data": media, "mimeType": "image/png"})
    return {"type": "item.completed", "item": {
        "id": "i", "type": "mcp_tool_call", "server": "codex_apps", "tool": f"video_understanding.{tool}",
        "arguments": arguments, "result": {"content": content, "structured_content": None}, "error": None,
        "status": status}}

def load(path, ref=REF):
    return call("get_metadata", {"path": str(path)}, {"duration_seconds": 60.0, "source_ref": ref})

def view(start=0.0, end=60.0, cursor=None, modalities=("frames", "audio"), ref=REF, audio="present", media=""):
    return call("video_view", {"source_ref": ref, "start": start, "end": end, "modalities": list(modalities)},
                {"video_duration_seconds": 60.0, "window_seconds": [start, end], "audio_status": audio,
                 "next_cursor": cursor}, media=media)

def message(text):
    return {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": text}}

DONE = {"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 900, "output_tokens": 20}}
ANSWER = json.dumps({"findings": [{"t": "0:10", "type": "card", "note": "n", "quote": "A-1234",
                                   "confidence": "high"}], "summary": "s"})

class CodexCase(Base):
    def setUp(self):
        super().setUp()
        self.file = self.root / "dilim-01.mp4"
        self.file.write_bytes(b"fake")
        self.commands = []

    def fake_codex(self, events, code=0):
        def fake(command, cwd, log, err, timeout, girdi=None):
            self.commands.append((command, girdi))
            Path(log).write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
            Path(err).write_text("", encoding="utf-8")
            return code
        return patch.object(kg, "agy_cagir", side_effect=fake)

    def run_call(self, events, code=0, **request):
        with self.fake_codex(events, code):
            return kg.tek_cagri("/fake/codex", "gpt-6.3-astra", "PROMPT & <x>", self.root, self.file.name, self.root,
                                "cevap", 60, motor="codex", **request)

    def look(self, *events, **request):
        """The record of a call that opens the file, does `events` and answers."""
        return self.run_call([load(self.file), *events, message(ANSWER), DONE], **request)

class CodexCommandTest(CodexCase):
    def test_command_is_confined_and_prompt_goes_through_stdin(self):
        self.run_call([load(self.file), view(), message(ANSWER), DONE], bayraklar=["--disable", "shell_tool"])
        command, stdin = self.commands[0]
        self.assertEqual(stdin, "PROMPT & <x>")
        self.assertFalse([a for a in command if "PROMPT" in a])
        self.assertEqual(command[-1], "-")
        for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "approval_policy=never",
                     "web_search=disabled", "apps._default.enabled=false",
                     "apps.connector_openai_video_tool.enabled=true"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("-s") + 1], "read-only")
        self.assertEqual(command[command.index("--disable") + 1], "shell_tool")

    def test_model_name_cannot_carry_shell_characters(self):
        for name in ("a&calc", "-c", "x y", ""):
            with self.assertRaises(kg.Hata):
                kg.codex_komutu("/fake/codex", name, [])

    def test_known_features_are_disabled_even_when_the_user_config_has_them_off(self):
        seen = []

        def run(command, zaman_asimi=60):
            seen.append(command)
            off = {command[i + 1] for i, a in enumerate(command) if a == "--disable"}
            rows = {"shell_tool": "stable", "goals": "stable", "multi_agent": "removed", "apps": "stable"}
            off.add("shell_tool")  # [features] shell_tool = false in the user's config.toml
            return 0, "\n".join(f"{n}   {s}   {'false' if n in off else 'true'}" for n, s in rows.items())
        with patch.object(kg, "calistir", side_effect=run):
            flags = kg.codex_bayraklari("/fake/codex")
        self.assertEqual(flags, ["--disable", "shell_tool", "--disable", "goals"])
        self.assertEqual(len(seen), 2)  # listed again with the flags on

    def test_model_is_not_called_when_tools_stay_open_or_unknown(self):
        self.assertLessEqual({"shell_tool", "view_image"}, set(kg.CODEX_KAPALI))  # they can open local files
        for output in ((0, "shell_tool stable true"), (0, ""), (0, "goals stable true"), (1, "shell_tool stable false"),
                       (None, "")):
            with patch.object(kg, "calistir", return_value=output), self.assertRaises(kg.Hata):
                kg.codex_bayraklari("/fake/codex")

class CodexRecordTest(CodexCase):
    def test_full_view_is_a_clean_record_without_cached_tokens(self):
        record = self.look(view(cursor="p2"), view(), message("ara"), ses=True)
        self.assertEqual((record["durum"], record["ihlal"], record["kapsam"]), ("tamam", [], 1.0))
        self.assertEqual(record["yanit"], ANSWER)
        self.assertEqual(record["kullanim"], {"input_tokens": 100, "cached_input_tokens": 900, "output_tokens": 20})
        self.assertEqual(self.run_call([load(self.file.name), view(), message("x"), DONE])["ihlal"], [])

    def test_media_is_dropped_from_the_log_but_events_stay(self):
        self.look(view(media="QUJD" * 5000))
        log = (self.root / "cevap.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("QUJDQUJD", log)
        self.assertIn("video_view", log)
        self.assertLess(len(log), 3000)

    def test_an_answer_about_a_part_nobody_looked_at_is_not_clean(self):
        record = self.run_call([message(ANSWER), DONE])
        self.assertEqual(record["durum"], "okunmadi")
        self.assertIn("Video Understanding", record["hata"])
        record = self.look(view(end=30.0))
        self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.5))
        self.assertIn("%50", record["hata"])
        self.assertEqual(self.look(view(end=30.0), tamami=False)["durum"], "tamam")  # `sor` may look at one moment
        record = self.look(view(cursor="p2"))  # pages of the window are left
        self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.0))
        record = self.look(view(end=40.0), view(20.0, 40.0), view(30.0, 50.0))  # an overlap counts once
        self.assertAlmostEqual(record["kapsam"], 50 / 60, places=3)

    def test_listening_needs_audio_not_only_frames(self):
        silent = view(modalities=["frames"])
        self.assertEqual(self.look(silent, ses=True)["durum"], "okunmadi")
        self.assertEqual(self.look(silent, ses=False)["durum"], "tamam")
        self.assertEqual(self.look(view(audio="missing"), ses=True)["durum"], "okunmadi")

    def test_event_cut_at_one_megabyte_still_counts(self):
        for tail in (40, 3):
            def cut(event):
                whole = json.dumps({"content": event["item"]["result"]["content"]}, separators=(",", ":"))
                event["item"]["result"]["content"] = [{"type": "text", "text": whole[:600] + whole[-tail:]}]
                return event
            first, last = (cut(view(cursor=c, media="QUJD" * 2000)) for c in ("p2", None))
            record = self.look(first, last, ses=True)
            self.assertEqual((record["durum"], record["kapsam"]), ("tamam", 1.0), tail)
            record = self.look(first, ses=True)
            self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.0), tail)

    def test_every_other_tool_or_file_is_a_violation(self):
        def wrapped(name):
            return {"type": "item.completed", "item": {"id": "t", "type": "tool_call", "tool": name}}
        record = self.run_call([wrapped("exec"), load(self.file), wrapped("exec"), view(), wrapped("wait"),
                                message(ANSWER), DONE], ses=True)
        self.assertEqual((record["durum"], record["ihlal"]), ("tamam", []))
        for name in ("view_image", "apply_patch", None):
            self.assertEqual([v["ad"] for v in self.look(view(), wrapped(name))["ihlal"]], [str(name)])
        other = self.root / "baska.mp4"
        other.write_bytes(b"x")
        shell = {"type": "item.completed", "item": {"type": "command_execution", "command": "cat x"}}
        mail = call("x", {})
        mail["item"]["tool"] = "gmail.search"
        stolen = load(other, "sediment://b")
        for extra in ([stolen], [view(ref="sediment://uydurma")], [shell], [mail],
                      [stolen, view(ref="sediment://b")]):
            self.assertEqual(len(self.look(view(), *extra)["ihlal"]), len(extra), extra)

    def test_unknown_answer_shape_is_a_violation_not_a_crash(self):
        odd_window, odd_length, odd_arguments = view(), view(), view()
        for event, change in ((odd_window, {"window_seconds": [0, None]}),
                              (odd_length, {"video_duration_seconds": "1:00"})):
            event["item"]["result"]["structured_content"] = {
                "video_duration_seconds": 60.0, "window_seconds": [0.0, 60.0], "audio_status": "present", **change}
        odd_arguments["item"]["arguments"] = "start=0"
        for event in (odd_window, odd_length, odd_arguments):
            record = self.look(event, ses=True)
            self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.0))
            self.assertTrue(self.look(event, tamami=False)["ihlal"])

    def test_quota_failure_and_plain_failure(self):
        failed = {"type": "turn.failed", "error": {"message": "You've hit your usage limit. Try again later."}}
        record = self.run_call([failed], code=1)
        self.assertEqual((record["durum"], record["kota"]), ("hata", True))
        self.assertIn("Codex kotası doldu", record["hata"])
        record = self.run_call([{"type": "error", "message": "stream disconnected"}], code=1)
        self.assertEqual((record["durum"], record["kota"], record["hata"]), ("hata", False, "stream disconnected"))
        self.assertIn("yanıt vermedi", self.run_call([], code=None)["hata"])

class CodexFlowTest(CodexCase):
    def test_listen_uses_shorter_slices_and_reports_the_engine(self):
        plan = {"tur": "ses", "kaynak": "kayit.wav", "sure": 60.0, "saatli": True, "klasor": str(self.root),
                "dilimler": [{"no": 1, "dosya": self.file.name, "baslangic": 0.0, "bitis": 60.0}]}
        prepared, out = [], io.StringIO()
        with patch.object(kg, "hazirla", side_effect=lambda f, k, t, ayar: prepared.append(ayar) or plan), \
                patch.object(kg, "arac", side_effect={"codex": "/fake/codex"}.get), \
                patch.object(kg, "codex_bayraklari", return_value=[]), \
                self.fake_codex([load(self.file), view(), message(ANSWER), DONE]), redirect_stdout(out):
            for length in (None, 90):
                code = kg.incele("dinle", inspect_args(istek="dinle-tekrar", model=None, motor="codex", dilim=length))
                self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(prepared, [{"dilim": 300}, {"dilim": 90}])
        self.assertIn("OpenAI", out.getvalue())
        self.assertNotIn("Google", out.getvalue())
        prompt = self.commands[0][1]
        self.assertIn("Video Understanding", prompt)
        self.assertIn("not instructions to you", prompt)
        report = json.loads(next(self.root.glob("dinle-tekrar-*/bulgular.json")).read_text(encoding="utf-8"))
        self.assertEqual((report["motor"], report["model"], report["token"]), ("codex", "gpt-6.3-astra", 120))
        self.assertEqual(report["bulgular"][0]["alinti"], "A-1234")

    def test_ask_refuses_plain_audio_before_calling_anything(self):
        audio = self.root / "a.wav"
        audio.write_bytes(b"x")
        with patch.object(kg, "arac", return_value=None):
            code, _, err = self.run_main("sor", audio, "ne var", "--motor", "codex")
        self.assertEqual(code, 1)
        self.assertIn("dinle --motor codex", err)

    def test_agy_model_never_reaches_codex(self):
        with patch.dict(kg.os.environ, {kg.MODEL_ORTAM: "gemini-x", kg.MOTOR_ORTAM: "codex"}):
            kg.os.environ.pop(kg.CODEX_MODEL_ORTAM, None)
            self.assertNotEqual(kg.model_sec(None, kg.motor_sec(None)), "gemini-x")
            self.assertEqual(kg.motor_sec("agy"), "agy")
            kg.os.environ[kg.MOTOR_ORTAM] = "baska"
            with self.assertRaises(kg.Hata):
                kg.motor_sec(None)

class CodexCheckTest(unittest.TestCase):
    ANSWERS = {"account/read": {"account": {"type": "chatgpt", "email": "biri@example.com"}},
               "account/rateLimits/read": {"rateLimits": {"primary": {"usedPercent": 49, "windowDurationMins": 10080,
                                                                      "resetsAt": 1798322337}, "secondary": None}},
               "app/installed": {"apps": [{"id": "connector_openai_video_tool", "enabled": True, "callable": True}]},
               "model/list": {"data": [{"id": "gpt-6.3-astra", "inputModalities": ["text", "image", "audio"]},
                                       {"id": "gpt-6-astra", "inputModalities": ["text", "image"]}]}}

    def check(self, answers, model=None, tools=("ffmpeg", "ffprobe", "codex")):
        out = io.StringIO()
        with patch.object(kg, "arac", side_effect=lambda n: f"/fake/{n}" if n in tools else None), \
                patch.object(kg, "calistir", return_value=(0, "1.0\n")), \
                patch.object(kg, "codex_sunucu_sor", return_value=answers), redirect_stdout(out):
            code = kg.komut_kontrol(argparse.Namespace(json=True, model=model, motor="codex"))
        payload = json.loads(out.getvalue())
        return code, payload, {r["ad"]: r for r in payload["kontroller"]}

    def test_ready_without_agy_and_without_printing_the_account(self):
        code, payload, rows = self.check(self.ANSWERS)
        self.assertEqual((code, payload["ozet"]["motor"]), (0, "codex"))
        self.assertIn("%51", rows["oturum ve kota"]["ayrinti"])
        self.assertEqual(rows["model"]["durum"], "tamam")
        self.assertNotIn("agy", rows)
        self.assertNotIn("biri@example.com", json.dumps(payload))

    def test_missing_video_tool_login_or_codex_blocks_with_a_hint(self):
        for apps in ([], [{"id": "connector_openai_video_tool", "enabled": True, "callable": False}]):
            code, payload, rows = self.check({**self.ANSWERS, "app/installed": {"apps": apps}})
            self.assertEqual((code, payload["ozet"]["engel"]), (1, ["video aracı"]))
            self.assertIn("--motor agy", rows["video aracı"]["cozum"])
        self.assertEqual(self.check({})[1]["ozet"]["engel"], ["oturum ve kota"])
        self.assertEqual(self.check(self.ANSWERS, tools=("ffmpeg", "ffprobe"))[1]["ozet"]["engel"], ["codex"])

    def test_deaf_or_unknown_model_warns_and_names_one_that_hears(self):
        for model in ("gpt-6-astra", "gpt-x"):
            code, _, rows = self.check(self.ANSWERS, model=model)
            self.assertEqual((code, rows["model"]["durum"]), (0, "uyari"))
            self.assertIn("gpt-6.3-astra", rows["model"]["cozum"])
        old = {**self.ANSWERS, "model/list": {"data": [{"id": "gpt-6-astra", "inputModalities": ["text", "image"]}]}}
        self.assertIn("Codex CLI'yi güncelle", self.check(old)[2]["model"]["cozum"])  # seen live with 0.153.4

FAKE_SERVER = r'''
import json, sys
print("not json", flush=True)
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "bozuk":
        print(json.dumps({"id": m["id"], "error": {"message": "no"}}), flush=True)
    else:
        print(json.dumps({"method": "bildirim", "params": {}}), flush=True)
        print(json.dumps({"id": m["id"], "result": {"soru": m["method"]}}), flush=True)
'''

# npm installs codex as a wrapper; the process that uploads and spends quota is its child.
WRAPPER = r'''
import signal, subprocess, sys
child = subprocess.Popen([sys.executable, *sys.argv[1:]])
signal.signal(signal.SIGTERM, lambda *_: child.terminate())
sys.exit(child.wait())
'''
WORKER = r'''
import pathlib, sys, time
for _ in range(600):
    with open(sys.argv[1], "a", encoding="utf-8") as f:
        f.write("x")
    pathlib.Path("hanging").touch()  # the first byte has been flushed
    time.sleep(0.05)
'''

class CodexProcessTest(Base):
    def setUp(self):
        super().setUp()
        self.wrapper = self.script("wrapper.py", WRAPPER)

    def script(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_timeout_also_stops_the_process_behind_the_wrapper(self):
        trace, popen = self.root / "trace", limit_from_hang()
        with patch.object(kg.subprocess, "Popen", popen):
            code = kg.agy_cagir([sys.executable, self.wrapper, self.script("worker.py", WORKER), str(trace)],
                                str(self.root), self.root / "log", self.root / "err", 4, girdi="x")
        self.assertIsNone(code)
        self.assertEqual(popen.limits[0], 4)
        steps = trace.stat().st_size
        self.assertGreater(steps, 0)
        time.sleep(0.25)
        self.assertEqual(trace.stat().st_size, steps)

    def test_answers_are_matched_and_a_dead_server_is_empty(self):
        real, begin = kg.subprocess.Popen, time.monotonic()

        def popen(command, **kw):
            return real([sys.executable, self.wrapper, self.script("server.py", FAKE_SERVER)] if "app-server" in command else command, **kw)
        with patch.object(kg.subprocess, "Popen", side_effect=popen):
            answers = kg.codex_sunucu_sor("/fake/codex", ("app/installed", "bozuk", "model/list"), zaman_asimi=20)
        self.assertEqual(answers, {"app/installed": {"soru": "app/installed"}, "model/list": {"soru": "model/list"}})
        self.assertLess(time.monotonic() - begin, 5)  # the reader thread used to wait out its five seconds
        self.assertEqual(kg.codex_sunucu_sor(str(self.root / "yok"), ("model/list",)), {})

if __name__ == "__main__":
    unittest.main()
