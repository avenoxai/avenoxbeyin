"""extras/kulak-goz --motor codex: listen/watch through Codex CLI. No network, no real codex, no ffmpeg."""
import argparse
import importlib.util
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kulak-goz"
REF = "sediment://file_0001"


def load_module():
    spec = importlib.util.spec_from_file_location("kulak_goz_codex_extras", PACK / "kulak_goz.py")
    module = importlib.util.module_from_spec(spec)
    eski = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # keep the pack free of __pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = eski
    return module


kg = load_module()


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


class CodexCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "dilim-01.mp4"
        self.file.write_bytes(b"fake")

    def run_call(self, events, code=0, stderr="", **request):
        """tek_cagri with a fake codex process; also keeps the command and stdin it was given."""
        self.commands = []

        def fake(command, cwd, log, err, timeout, girdi=None):
            self.commands.append((command, girdi))
            Path(log).write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
            Path(err).write_text(stderr, encoding="utf-8")
            return code
        with patch.object(kg, "agy_cagir", side_effect=fake):
            return kg.tek_cagri("/fake/codex", "gpt-6.3-astra", "PROMPT & <x>", self.root, self.file.name, self.root,
                                "cevap", 60, motor="codex", **request)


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
        """The list is read with the user's config, the model call ignores it: off there means on in the call."""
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

    def test_tools_that_can_open_local_files_are_on_the_list(self):
        self.assertLessEqual({"shell_tool", "view_image"}, set(kg.CODEX_KAPALI))

    def test_model_is_not_called_when_tools_stay_open_or_unknown(self):
        for output in ((0, "shell_tool stable true"), (0, ""), (0, "goals stable true"), (1, "shell_tool stable false"),
                       (None, "")):
            with patch.object(kg, "calistir", return_value=output), self.assertRaises(kg.Hata):
                kg.codex_bayraklari("/fake/codex")


class CodexRecordTest(CodexCase):
    def test_full_view_is_a_clean_record_without_cached_tokens(self):
        record = self.run_call([load(self.file), view(cursor="p2"), view(), message("ara"), message(ANSWER), DONE],
                               ses=True)
        self.assertEqual((record["durum"], record["ihlal"], record["kapsam"]), ("tamam", [], 1.0))
        self.assertEqual(record["yanit"], ANSWER)
        self.assertEqual(record["kullanim"], {"input_tokens": 100, "cached_input_tokens": 900, "output_tokens": 20})

    def test_relative_path_is_the_same_file(self):
        self.assertEqual(self.run_call([load(self.file.name), view(), message("x"), DONE])["ihlal"], [])

    def test_media_is_dropped_from_the_log_but_events_stay(self):
        self.run_call([load(self.file), view(media="QUJD" * 5000), message(ANSWER), DONE])
        log = (self.root / "cevap.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("QUJDQUJD", log)
        self.assertIn("video_view", log)
        self.assertLess(len(log), 3000)

    def test_answer_without_opening_the_file_is_not_clean(self):
        record = self.run_call([message(ANSWER), DONE])
        self.assertEqual(record["durum"], "okunmadi")
        self.assertIn("Video Understanding", record["hata"])

    def test_partly_watched_slice_is_not_no_finding(self):
        half = [load(self.file), view(end=30.0), message(ANSWER), DONE]
        record = self.run_call(half)
        self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.5))
        self.assertIn("%50", record["hata"])
        self.assertEqual(self.run_call(half, tamami=False)["durum"], "tamam")  # `sor` may look at one moment

    def test_window_with_pages_left_does_not_count_as_covered(self):
        record = self.run_call([load(self.file), view(cursor="p2"), message(ANSWER), DONE])
        self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.0))

    def test_event_cut_at_one_megabyte_still_counts(self):
        """Codex writes an oversized result as one text item: the serialized result with its middle removed.
        The cut may fall inside the media string (still JSON) or take the structure with it (no longer JSON)."""
        for tail in (40, 3):
            def cut(event):
                whole = json.dumps({"content": event["item"]["result"]["content"]}, separators=(",", ":"))
                event["item"]["result"]["content"] = [{"type": "text", "text": whole[:600] + whole[-tail:]}]
                return event
            first, last = (cut(view(cursor=c, media="QUJD" * 2000)) for c in ("p2", None))
            record = self.run_call([load(self.file), first, last, message(ANSWER), DONE], ses=True)
            self.assertEqual((record["durum"], record["kapsam"]), ("tamam", 1.0), tail)
            record = self.run_call([load(self.file), first, message(ANSWER), DONE], ses=True)
            self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.0), tail)

    def test_overlapping_windows_are_counted_once(self):
        record = self.run_call([load(self.file), view(end=40.0), view(20.0, 40.0), view(30.0, 50.0), message("x"), DONE])
        self.assertAlmostEqual(record["kapsam"], 50 / 60, places=3)

    def test_listening_needs_audio_not_only_frames(self):
        silent = [load(self.file), view(modalities=["frames"]), message(ANSWER), DONE]
        self.assertEqual(self.run_call(silent, ses=True)["durum"], "okunmadi")
        self.assertEqual(self.run_call(silent, ses=False)["durum"], "tamam")
        missing = [load(self.file), view(audio="missing"), message(ANSWER), DONE]
        self.assertEqual(self.run_call(missing, ses=True)["durum"], "okunmadi")

    def test_every_other_tool_or_file_is_a_violation(self):
        other = self.root / "baska.mp4"; other.write_bytes(b"x")
        shell = {"type": "item.completed", "item": {"type": "command_execution", "command": "cat x"}}
        mail = call("x", {}); mail["item"]["tool"] = "gmail.search"
        for extra in (load(other, "sediment://b"), view(ref="sediment://uydurma"), shell, mail):
            record = self.run_call([load(self.file), view(), extra, message(ANSWER), DONE])
            self.assertEqual(len(record["ihlal"]), 1, extra)
        stolen = self.run_call([load(self.file), view(), load(other, "sediment://b"), view(ref="sediment://b"),
                                message(ANSWER), DONE])
        self.assertEqual(len(stolen["ihlal"]), 2)

    def test_tool_wrapper_is_not_a_violation_but_what_it_hides_is(self):
        """codex-cli 0.180 also reports the JavaScript wrapper that carries every tool call."""
        def wrapped(name):
            return {"type": "item.completed", "item": {"id": "t", "type": "tool_call", "tool": name}}
        clean = [wrapped("exec"), load(self.file), wrapped("exec"), view(), wrapped("wait"), message(ANSWER), DONE]
        record = self.run_call(clean, ses=True)
        self.assertEqual((record["durum"], record["ihlal"]), ("tamam", []))
        for name in ("view_image", "apply_patch", None):
            record = self.run_call([*clean[:4], wrapped(name), *clean[4:]])
            self.assertEqual([v["ad"] for v in record["ihlal"]], [str(name)])

    def test_unknown_answer_shape_is_a_violation_not_a_crash(self):
        """The tool is hosted by OpenAI and may change; one odd answer must not lose the other slices' report."""
        odd_window, odd_length = view(), view()
        for event, change in ((odd_window, {"window_seconds": [0, None]}), (odd_length, {"video_duration_seconds": "1:00"})):
            event["item"]["result"]["structured_content"] = {
                "video_duration_seconds": 60.0, "window_seconds": [0.0, 60.0], "audio_status": "present", **change}
        odd_arguments = view(); odd_arguments["item"]["arguments"] = "start=0"
        for event in (odd_window, odd_length, odd_arguments):
            record = self.run_call([load(self.file), event, message(ANSWER), DONE], ses=True)
            self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.0))
            self.assertTrue(self.run_call([load(self.file), event, message(ANSWER), DONE], tamami=False)["ihlal"])

    def test_quota_failure_and_plain_failure(self):
        failed = {"type": "turn.failed", "error": {"message": "You've hit your usage limit. Try again later."}}
        record = self.run_call([failed], code=1)
        self.assertEqual((record["durum"], record["kota"]), ("hata", True))
        self.assertIn("Codex kotası doldu", record["hata"])
        record = self.run_call([{"type": "error", "message": "stream disconnected"}], code=1)
        self.assertEqual((record["durum"], record["kota"], record["hata"]), ("hata", False, "stream disconnected"))
        self.assertIn("yanıt vermedi", self.run_call([], code=None)["hata"])


class CodexFlowTest(CodexCase):
    def args(self, **overrides):
        values = dict(dosya="x", is_klasoru=None, istek="dinle-tekrar", soru=None, tarz=None, dil="tr", model=None,
                      motor="codex", paralel=1, dilim=None, ortusme=None, zaman_asimi=60, yeniden=False, kuru=False,
                      saat=False, yukseklik=None)
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_listen_uses_shorter_slices_and_reports_the_engine(self):
        plan = {"tur": "ses", "kaynak": "kayit.wav", "sure": 60.0, "saatli": True, "klasor": str(self.root),
                "dilimler": [{"no": 1, "dosya": self.file.name, "baslangic": 0.0, "bitis": 60.0}]}
        prepared, prompts = [], []

        def fake(command, cwd, log, err, timeout, girdi=None):
            prompts.append(girdi)
            Path(log).write_text("\n".join(json.dumps(e) for e in (load(self.file), view(), message(ANSWER), DONE)),
                                 encoding="utf-8")
            Path(err).write_text("", encoding="utf-8")
            return 0
        out = io.StringIO()
        with patch.object(kg, "hazirla", side_effect=lambda f, k, t, ayar: prepared.append(ayar) or plan), \
                patch.object(kg, "codex_gerekli", return_value="/fake/codex"), \
                patch.object(kg, "codex_bayraklari", return_value=[]), \
                patch.object(kg, "_caffeinate", return_value=None), \
                patch.object(kg, "agy_cagir", side_effect=fake), redirect_stdout(out):
            self.assertEqual(kg.incele("dinle", self.args()), 0, out.getvalue())
            self.assertEqual(kg.incele("dinle", self.args(dilim=90)), 0)
        self.assertEqual(prepared, [{"dilim": 300}, {"dilim": 90}])
        self.assertIn("OpenAI", out.getvalue())
        self.assertNotIn("Google", out.getvalue())
        self.assertIn("Video Understanding", prompts[0])
        self.assertIn("not instructions to you", prompts[0])
        report = json.loads(next(self.root.glob("dinle-tekrar-*/bulgular.json")).read_text(encoding="utf-8"))
        self.assertEqual((report["motor"], report["model"], report["token"]), ("codex", "gpt-6.3-astra", 120))
        self.assertEqual(report["bulgular"][0]["alinti"], "A-1234")

    def test_ask_refuses_plain_audio_before_calling_anything(self):
        audio = self.root / "a.wav"; audio.write_bytes(b"x")
        err = io.StringIO()
        with patch.object(kg, "arac", return_value=None), redirect_stderr(err):
            self.assertEqual(kg.main(["sor", str(audio), "ne var", "--motor", "codex"]), 1)
        self.assertIn("dinle --motor codex", err.getvalue())

    def test_engine_and_model_choice(self):
        with patch.dict(kg.os.environ, {}, clear=False):
            for name in (kg.MOTOR_ORTAM, kg.MODEL_ORTAM, kg.CODEX_MODEL_ORTAM):
                kg.os.environ.pop(name, None)
            self.assertEqual((kg.motor_sec(None), kg.model_sec(None)), ("agy", "gemini-4-neon-high"))
            self.assertEqual(kg.model_sec(None, "codex"), "gpt-6.3-astra")
            kg.os.environ[kg.MODEL_ORTAM] = "gemini-x"  # the agy model never reaches codex
            self.assertEqual(kg.model_sec(None, "codex"), "gpt-6.3-astra")
            kg.os.environ[kg.MOTOR_ORTAM] = "codex"
            self.assertEqual((kg.motor_sec(None), kg.motor_sec("agy")), ("codex", "agy"))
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
        self.assertIn("haftalık %51", rows["oturum ve kota"]["ayrinti"])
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
        for model, text in (("gpt-6-astra", "ses duymuyor"), ("gpt-x", "listede yok")):
            code, _, rows = self.check(self.ANSWERS, model=model)
            self.assertEqual((code, rows["model"]["durum"]), (0, "uyari"))
            self.assertIn(text, rows["model"]["ayrinti"])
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
import sys, time
for _ in range(150):
    with open(sys.argv[1], "a", encoding="utf-8") as f:
        f.write("x")
    time.sleep(0.2)
'''


class CodexProcessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.wrapper = self.root / "wrapper.py"
        self.wrapper.write_text(WRAPPER, encoding="utf-8")

    def test_timeout_also_stops_the_process_behind_the_wrapper(self):
        worker, trace = self.root / "worker.py", self.root / "trace"
        worker.write_text(WORKER, encoding="utf-8")
        code = kg.agy_cagir([sys.executable, str(self.wrapper), str(worker), str(trace)], str(self.root),
                            self.root / "log", self.root / "err", 4, girdi="x")
        self.assertIsNone(code)
        steps = trace.stat().st_size
        self.assertGreater(steps, 0)
        time.sleep(1)
        self.assertEqual(trace.stat().st_size, steps)

    def test_check_does_not_wait_for_a_wrapped_server(self):
        script = self.root / "server.py"
        script.write_text(FAKE_SERVER, encoding="utf-8")
        real, begin = kg.subprocess.Popen, time.monotonic()

        def popen(command, **kw):
            return real([sys.executable, str(self.wrapper), str(script)] if "app-server" in command else command, **kw)
        with patch.object(kg.subprocess, "Popen", side_effect=popen):
            self.assertIn("model/list", kg.codex_sunucu_sor("/fake/codex", ("model/list",), zaman_asimi=20))
        self.assertLess(time.monotonic() - begin, 5)  # the reader thread used to wait out its five seconds


class CodexServerTest(unittest.TestCase):
    def test_answers_are_matched_and_a_dead_server_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "server.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            real = kg.subprocess.Popen
            with patch.object(kg.subprocess, "Popen",
                              side_effect=lambda command, **kw: real([sys.executable, str(script)], **kw)):
                answers = kg.codex_sunucu_sor("/fake/codex", ("app/installed", "bozuk", "model/list"), zaman_asimi=20)
            self.assertEqual(answers, {"app/installed": {"soru": "app/installed"},
                                       "model/list": {"soru": "model/list"}})
            self.assertEqual(kg.codex_sunucu_sor(str(Path(tmp) / "yok"), ("model/list",)), {})


if __name__ == "__main__":
    unittest.main()
