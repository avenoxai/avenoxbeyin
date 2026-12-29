import argparse
import errno
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import random
import re
import struct
import sys
import tempfile
import time
import unittest
import wave
import hashlib, shutil, subprocess
from unittest.mock import Mock, patch
from v3_package_helpers import inherited_env
from v3_extras_kapak_uretimi_test import limit_from_hang
from v3_extras_video_motoru_test import check_pipe, broken_json, load_module
ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kulak-goz"
ISTEKLER = ("dinle-tekrar", "dinle-icerik", "izle-taslak", "izle-soguk", "referans-ses", "referans-goruntu")
kg = load_module("kulak_goz_extras", PACK / "kulak_goz.py")

def tool_line(name, path):
    return json.dumps({"event": "step_update", "step_update": {"state": "DONE", "step_type": "tool",
                       "tool_name": name, "tool_info": {"name": name, "parameters": {"Path": str(path)}}}})

def result_line(response, status="SUCCESS"):
    return json.dumps({"event": "result", "result": {"status": status, "response": response,
                       "usage": {"input_tokens": 100, "output_tokens": 20}}})

def finding(t, **more):
    return {"t": t, "type": "retake", **more}

def answer(*findings, **more):
    return json.dumps({"findings": list(findings), **more})

class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = kg.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

class PackShapeTest(Base):
    def test_requests_are_cmd_safe_and_described(self):
        for name in ISTEKLER:
            path = PACK / "istekler" / f"{name}.txt"
            self.assertTrue(kg.istek_aciklamasi(path), name)
            body = kg.istek_govdesi(path)
            self.assertNotRegex(body, r'["|&<>^%]', name)
            self.assertNotIn("#", body)

class CalibrationTest(Base):
    def test_audio_events_are_spaced_and_audible(self):
        times = kg.rastgele_anlar(random.Random(1), 6, 150, 12)
        self.assertEqual(len(times), 6)
        self.assertTrue(all(b - a >= 12 for a, b in zip(times, times[1:])))
        path = self.root / "test.wav"
        kg.wav_yaz(path, 2, [1.0], random.Random(2), ornekleme=8000)
        with wave.open(str(path)) as audio:
            def peak(frame):
                audio.setpos(frame)
                return max(abs(x) for x, in struct.iter_unpack("<h", audio.readframes(800)))
            self.assertGreater(peak(8160), 3 * peak(0))
    def test_scores_count_only_matches(self):
        ear = kg.puanla_kulak('{"beeps":[10.4,31,80]}', [10, 30, 50])
        self.assertAlmostEqual(ear["ortalama_hata"], 0.7)
        eye = kg.puanla_goz('{"cards":[{"t":11,"code":"k-1234"}]}', [(10, "K-1234")])
        self.assertEqual((eye["dogru"], eye["ortalama_hata"]), (1, 0))

class TimeAndCommandTest(unittest.TestCase):
    def test_time_format_and_parse(self):
        for raw, expected in (("3:12", 192), ("1:02:03", 3723), ("3:12.5", 192.5), ("192", 192), (192.5, 192.5),
                              ("45s", 45), (" 0:07 ", 7), ("1:02,5", 62.5), ("~0:30", 30), ("0:30?", 30),
                              ("01:02", 62), ("62.5", 62.5)):
            self.assertAlmostEqual(kg.zaman_oku(raw), expected, msg=raw)
        for raw in (None, "", "abc", "1:2:3:4", True, -3, "-1:00",
                    "inf", "nan", float("inf"), float("nan"), "1e400", "-inf"):
            self.assertIsNone(kg.zaman_oku(raw), raw)
    def test_cmd_safe_rewrites_special_characters(self):
        text = kg.cmd_guvenli('a "b" | c & d < e > f ^ 50%\nnext')
        self.assertNotRegex(text, r'["|&<>^%\n]')
        self.assertIn("next", text)
        command = kg.agy_komutu("C:/tools/agy.cmd", "m", 'say "x"\nline', 900)
        self.assertEqual((command[-1], kg.agy_komutu("/bin/agy", "m", "a\nb", 900)[-1]), ("say 'x' line", "a\nb"))
        self.assertIn("900s", kg.agy_komutu("/bin/agy", "m", "x", 900))

class PlanAndPromptTest(Base):
    def test_slice_overlap_and_limits(self):
        self.assertEqual(kg.dilim_plani(271, 240, 15), [(0, 240), (225, 271)])
        for bad in ((float("nan"), 60, 0), (100, 20, 0), (100, 60, 30), (100, 60, -1), (80_000, 30, 0)):
            with self.subTest(plan=bad), self.assertRaises(kg.Hata):
                kg.dilim_plani(*bad)
    def test_prompt_identifies_the_slice_and_limits_agent_actions(self):
        body = kg.istek_govdesi(PACK / "istekler/dinle-tekrar.txt")
        part = {"no": 2, "dosya": "dilim-02.mp4", "baslangic": 45, "bitis": 105}
        plan = {"tur": "ses", "saatli": True, "sure": 200, "dilimler": [{}, part]}
        prompt = kg.istem_kur(body, part["dosya"], plan, part, "tr", "warm colors")
        for expected in (body, part["dosya"], "Do not run shell commands", "0:45", "1:45", "warm colors", "Turkish"):
            self.assertIn(expected, prompt)
    def test_request_lookup_and_errors(self):
        own = self.root / "benim.txt"
        own.write_text("# aciklama\nCount the dogs.\n", encoding="utf-8-sig")
        self.assertEqual(kg.istek_govdesi(own), "Count the dogs.")
        own.write_text("# comment only", encoding="utf-8")
        with self.assertRaises(kg.Hata):
            kg.istek_govdesi(own)
        with self.assertRaisesRegex(kg.Hata, "dinle-tekrar"):
            kg.istek_dosyasi("yok-boyle")
        report = self.root / "bulgular.json"
        report.write_text(json.dumps({"bulgular": [{"an_sn": 2.0}]}), encoding="utf-8-sig")
        with patch.object(kg, "kare_cikar", return_value=[]) as cut:
            self.run_main("kare", "v.mp4", "--bulgular", report)
        self.assertEqual(cut.call_args.args[1], [2.0])

class StreamAndFindingsTest(Base):
    FIRST = {"no": 1, "baslangic": 0.0, "bitis": 240.0}
    SECOND = {"no": 2, "baslangic": 225.0, "bitis": 465.0}
    def test_stream_parse_and_violation_check(self):
        cwd = Path(tempfile.gettempdir()) / self.root.name / "kg ws"
        cwd.mkdir()
        target, log = cwd / "dilim-01.mp4", cwd / "log.jsonl"
        target.write_bytes(b"x")
        log.write_text("\n".join(["not json", tool_line("read_file", target), tool_line("read_file", target),
                                  result_line("{}")]), encoding="utf-8")
        tools, result = kg.akis_oku(log)
        self.assertEqual(((len(tools), result['status']), kg.ihlal_bul(tools, target, cwd)), ((1, 'SUCCESS'), []))
        for path in ("dilim-01.mp4", target.resolve().as_uri(), str(target), os.path.realpath(target)):
            for tool in ({"ad": "view_file", "parametre": {"AbsolutePath": path}},
                         {"ad": "read_file", "parametre": {"Path": path}}):
                with self.subTest(tool=tool):
                    self.assertEqual(kg.ihlal_bul([tool], target, cwd), [])
                    self.assertTrue(kg.okuma_var([tool], target, cwd))
        self.assertFalse(kg.okuma_var([], target, cwd))
        for bad in ({"ad": "run_command", "parametre": {"CommandLine": "ffmpeg -i dilim-01.mp4"}},
                    {"ad": "read_file", "parametre": {"Path": str(cwd / "other.mp4")}},
                    {"ad": "list_dir", "parametre": {"Path": str(cwd)}}):
            self.assertEqual(len(kg.ihlal_bul([bad], target, cwd)), 1, bad)
    def test_unicode_line_separators_do_not_split_a_stream_record(self):
        log = self.root / "log.jsonl"
        for separator in ("\u2028", "\u2029", "\x85"):
            with self.subTest(separator=hex(ord(separator))):
                text = "ilk" + separator + "son"
                rows = [{"step_update": {"step_type": "tool", "tool_name": "run_command",
                                         "tool_info": {"parameters": {"CommandLine": text}}}},
                        {"event": "result", "result": {"status": "SUCCESS", "response": text}}]
                log.write_bytes("\r\n".join(json.dumps(row, ensure_ascii=False) for row in rows).encode())
                tools, result = kg.akis_oku(log)
                self.assertEqual([tool["parametre"] for tool in tools], [{"CommandLine": text}])
                self.assertEqual(result, {"status": "SUCCESS", "response": text})
    def test_absolute_time_conversion(self):
        self.assertEqual(kg.mutlak_zaman(12, 225, 465, True), (237, "dilim_ici_cevrildi"))
        self.assertEqual(kg.mutlak_zaman(900, 225, 465, True), (900, "saat_aralik_disi"))
        found, _ = kg.bulgulari_cikar({"yanit": answer(finding("5:00"), finding("0:10"))}, self.SECOND, False)
        self.assertEqual((found[0]["zaman_notu"], found[1]["an_sn"]), ("dilim_disi", 235.0))
        found, _ = kg.bulgulari_cikar({"yanit": '{"findings": [{"t": Infinity, "type": "x"}, {"t": "inf"}]}'},
                                      self.FIRST, True)
        self.assertEqual([f["an"] for f in found], [None, None])  # no crash, time just unknown
    def test_findings_from_response_and_overlap_merge(self):
        missing = {"yanit": '{"summary":"cannot access"}'}
        self.assertEqual(kg.bulgulari_cikar(missing, self.FIRST, True), (None, None))
        one = {"yanit": "Opened {dilim-01.mp4}\n```json\n" + answer(
            finding("3:50", note="a", quote="x / x", confidence="medium"),
            {"t": "1:00", "end": "1:05", "type": "glitch", "note": "black", "confidence": 0.9}, summary="s1") + '\n```\n```json\n{"x":1}\n```'}
        two = {"yanit": answer(finding("3:51", note="b", quote="beta", confidence="high"),
            {"t": "5:00", "type": "privacy", "note": "window", "confidence": "low"}, summary="s2"),
            "ihlal": [{"ad": "run_command"}]}
        f1, s1 = kg.bulgulari_cikar(one, self.FIRST, True)
        f2, s2 = kg.bulgulari_cikar(two, self.SECOND, True)
        self.assertEqual((s1, s2), ("s1", "s2"))
        self.assertEqual((f1[1]["an"], f1[1]["bitis_an"], f1[1]["guven"]), ("1:00", "1:05", "yuksek"))
        self.assertTrue(all(f["dogrulama"] == "bekliyor" for f in f1 + f2))
        self.assertTrue(f2[0]["ihlal"])
        merged = kg.birlestir(f1 + f2)
        self.assertEqual([m["an"] for m in merged], ["1:00", "3:50", "5:00"])
        retake = merged[1]
        self.assertEqual((retake["dilim"], retake["guven"], retake["alinti"]), ([1, 2], "yuksek", "x / x"))
        self.assertEqual(retake["birlesen"][0]["alinti"], "beta")
        report = {"kaynak": "/x/a.wav", "istek": "dinle-tekrar", "model": "m", "olusturma": "t",
                  "dilimler": [{"no": 1, "aralik": "0:00-4:00", "durum": "tamam", "ihlal": "run_command"},
                               {"no": 2, "aralik": "3:45-7:45", "durum": "hata", "hata": "Kota doldu."}],
                  "bulgular": merged}
        text = kg.bulgular_md(report)
        for part in ("beta", "run_command", "Kota doldu", "3:50 (ihlal)"):
            self.assertIn(part, text)
        self.assertTrue(retake["ihlal"])

def fake_agy_factory(responses, calls):
    """Stand-in for kulak_goz.agy_cagir: writes stream-json like the real CLI."""
    def fake(command, cwd, log, err, timeout):
        prompt = command[-1]
        name = re.search(r"Open the file (\S+)", prompt).group(1)
        calls.append(name)
        response = responses(name) if callable(responses) else responses
        if isinstance(response, dict):  # raw result object, as agy prints it; no file read
            lines = [json.dumps({"event": "result", "result": response})]
        else:
            lines = [tool_line("read_file", Path(cwd) / name)]
        if isinstance(response, tuple):
            lines.append(result_line(response[0], status=response[1]))
        elif isinstance(response, str):
            lines.append(result_line(response))
        Path(log).write_text("\n".join(lines), encoding="utf-8")
        Path(err).write_text("", encoding="utf-8")
        return 0
    return fake

def inspect_args(**overrides):
    values = dict(dosya="x", is_klasoru=None, istek=None, soru=None, tarz=None, dil="tr", model="test-model",
                  paralel=2, dilim=None, ortusme=None, zaman_asimi=60, yeniden=False, kuru=False, saat=False,
                  yukseklik=None)
    values.update(overrides)
    return argparse.Namespace(**values)

class FlowWithoutFfmpegTest(Base):
    BOTH = ["dilim-01.mp4", "dilim-02.mp4"]
    def setUp(self):
        super().setUp()
        self.folder = self.root / "is" / "ses"
        self.folder.mkdir(parents=True)
        slices = []
        for no, (start, end) in enumerate([(0.0, 60.0), (45.0, 100.0)], 1):
            name = f"dilim-{no:02d}.mp4"
            (self.folder / name).write_bytes(b"fake")
            slices.append({"no": no, "dosya": name, "baslangic": start, "bitis": end})
        self.plan = {"tur": "ses", "kaynak": str(self.root / "kayit.wav"), "sure": 100.0, "saatli": True,
                     "dilimler": slices, "klasor": str(self.folder)}
    def run_inspect(self, responses, **overrides):
        """Exit code, output and the slices that were sent to agy."""
        out, calls = io.StringIO(), []
        with patch.object(kg, "hazirla", return_value=self.plan), \
                patch.object(kg, "arac", side_effect={"agy": "/fake/agy"}.get), \
                patch.object(kg, "agy_cagir", side_effect=fake_agy_factory(responses, calls)), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = kg.incele("dinle", inspect_args(**overrides))
        return code, out.getvalue(), sorted(calls)
    def test_findings_written_and_rerun_skips_finished_slices_of_the_same_source(self):
        def respond(name):
            t = "0:50" if name == "dilim-01.mp4" else "0:51"
            return answer(finding(t, note="n", quote="q", confidence="high"), summary=name)
        self.plan["imza"] = {"kaynak": "a.wav", "boyut": 1}
        code, output, calls = self.run_inspect(respond, istek="dinle-tekrar")
        self.assertEqual((code, calls), (0, self.BOTH), output)
        result_dirs = [p for p in self.folder.iterdir() if p.is_dir()]
        self.assertEqual(len(result_dirs), 1)
        self.assertTrue(result_dirs[0].name.startswith("dinle-tekrar-"))
        report = json.loads((result_dirs[0] / "bulgular.json").read_text(encoding="utf-8"))
        self.assertEqual([(b["dilim"], b["an"]) for b in report["bulgular"]], [([1, 2], "0:50")])  # merged
        self.assertEqual(report["token"], 240)
        self.assertTrue((result_dirs[0] / "bulgular.md").is_file())
        with patch.object(kg, "bulgulari_cikar", wraps=kg.bulgulari_cikar) as decode:
            code, _, calls = self.run_inspect(respond, istek="dinle-tekrar")
        self.assertEqual((code, calls, decode.call_count), (0, [], 2))  # each saved answer is decoded once
        self.plan["imza"] = {"kaynak": "a.wav", "boyut": 2}  # the source changed: its old answers are not used
        self.assertEqual(self.run_inspect(respond, istek="dinle-tekrar")[2], self.BOTH)
    def test_a_checked_finding_stays_checked_when_the_rest_is_asked(self):
        findings = {"dilim-01.mp4": answer(finding("0:10", note="ilk")), "dilim-02.mp4": answer(finding("1:20", note="son"))}
        code, _, _ = self.run_inspect(lambda name: findings[name] if name == "dilim-01.mp4" else "yarım", istek="izle-soguk")
        self.assertEqual(code, 2)
        path = next(self.folder.glob("izle-soguk-*/bulgular.json"))
        report = json.loads(path.read_text(encoding="utf-8"))
        report["bulgular"][0]["dogrulama"] = "yanlis"
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8-sig")  # Windows editors add a BOM
        self.assertEqual(self.run_inspect(findings.get, istek="izle-soguk")[::2], (0, ["dilim-02.mp4"]))
        found = json.loads(path.read_text(encoding="utf-8"))["bulgular"]
        self.assertEqual([(b["not"], b["dogrulama"]) for b in found], [("ilk", "yanlis"), ("son", "bekliyor")])
    def test_style_file_with_a_bom_reaches_the_prompt_without_it(self):
        style = self.root / "tarz.txt"
        style.write_bytes("Sade kurgu.\n".encode("utf-8-sig"))
        with patch.object(kg, "istem_kur", wraps=kg.istem_kur) as build:
            self.run_inspect(answer(), tarz=str(style))
        self.assertEqual(build.call_args.args[5], "Sade kurgu.")
    def test_a_failed_call_is_named_and_only_quota_stops_the_run(self):
        # Shape of a real agy failure: status ERROR, empty response, message in "error".
        def failure(error):
            return {"status": "ERROR", "response": "", "error": error, "usage": {"input_tokens": 0, "output_tokens": 0}}
        quota = "Individual quota reached. Resets in 2h."
        flag = "bayrağını tanımadı"
        for response, expected, sent in (((quota, "ERROR"), "kotası doldu", self.BOTH[:1]),
                (failure(quota), "kotası doldu", self.BOTH[:1]),
                (failure("invalid model selection: model x is not recognized"), "model tanınmadı", self.BOTH),
                (failure('invalid model selection (--model "gemini-flagship" --effort "high"): not recognized'),
                 "model tanınmadı", self.BOTH), (failure("unknown flag: --mode"), flag, self.BOTH),
                (failure("flag provided but not defined: --sandbox=true"), flag, self.BOTH)):
            with self.subTest(response=response):
                code, output, calls = self.run_inspect(response, paralel=1, soru="List the dogs.")
                self.assertEqual((code, calls), (2, sent))
                self.assertIn(expected, output)
        code, _, calls = self.run_inspect(answer(summary="none"), paralel=1, soru="List the dogs.")
        self.assertEqual((code, calls), (0, self.BOTH))  # nothing above was kept as an answer
    def test_an_answer_that_cannot_count_is_reported_and_asked_again(self):
        code, _, _ = self.run_inspect("I could not open the file.", istek="izle-soguk")
        self.assertEqual(code, 2)
        report = next(self.folder.glob("izle-soguk-*/bulgular.md")).read_text(encoding="utf-8")
        self.assertIn("Okunamayan yanıtlar", report)
        self.assertIn("I could not open the file.", report)
        self.assertEqual(self.run_inspect(answer(summary="ok"), istek="izle-soguk")[::2], (0, self.BOTH))
        unread = {"status": "SUCCESS", "response": answer(summary="nothing"),
                  "usage": {"input_tokens": 1, "output_tokens": 1}}
        code, output, _ = self.run_inspect(unread, soru="List the dogs.")
        self.assertEqual(code, 2)
        self.assertIn("okunmadi", output)
        self.assertEqual(self.run_inspect(answer(summary="ok"), soru="List the dogs.")[::2], (0, self.BOTH))
    def test_a_failed_refresh_keeps_the_answers_already_paid_for(self):
        def ask(response, **extra):
            code, output, calls = self.run_inspect(response, istek="izle-soguk", paralel=1, **extra)
            report = json.loads(next(self.folder.glob("izle-soguk-*/bulgular.json")).read_text(encoding="utf-8"))
            return code, output, calls, [b["not"] for b in report["bulgular"]]
        self.assertEqual(ask(answer(finding("0:50", note="eski")))[::3], (0, ["eski"]))
        for response, sent in ((("quota reached. Resets in 2h.", "ERROR"), self.BOTH[:1]), (("offline", "ERROR"), self.BOTH),
                               ("not JSON", self.BOTH)):
            with self.subTest(response=response):
                code, output, calls, notes = ask(response, yeniden=True)
                self.assertEqual((code, calls, notes), (2, sent, ["eski"]))
                self.assertIn("eski cevap kullanıldı", output)
                self.assertEqual(ask("never asked")[::2], (0, []))
        self.assertEqual(ask(answer(finding("0:50", note="yeni")), yeniden=True)[::3], (0, ["yeni"]))

class CheckCommandTest(Base):
    def run_check(self, tools=("ffmpeg", "ffprobe", "agy"), signed_in=True, model="gemini-4-neon-high"):
        def run(command, zaman_asimi=60):
            return self.fake_run(command) if signed_in or command[1:] == ["--version"] else (1, "not signed in")
        out = io.StringIO()
        with patch.object(kg, "arac", side_effect=lambda n: f"/fake/{n}" if n in tools else None), \
                patch.object(kg, "calistir", side_effect=run), redirect_stdout(out):
            code = kg.komut_kontrol(argparse.Namespace(json=True, model=model))
        payload = json.loads(out.getvalue())
        return code, payload["ozet"], {r["ad"]: r for r in payload["kontroller"]}
    @staticmethod
    def fake_run(command):
        args = command[1:]
        if args[0] in ("--version", "-version"):
            return 0, "1.5.26\n"
        if args == ["usage", "--json"]:
            return 0, json.dumps({"status": "SUCCESS", "command": {"data": {"groups": [{"name": "Gemini Models",
                "buckets": [{"window": "weekly", "remaining_fraction": 0.57, "reset_time": "T1"},
                            {"window": "5h", "remaining_fraction": 0.99, "reset_time": "T2"}]}]}}})
        if args == ["models"]:
            return 0, "Fetching available models...\ngemini-4-neon-high\tGemini 4 Neon (High)\n"
        return 1, ""
    def test_check_reports_quota_and_model_and_what_blocks(self):
        code, summary, rows = self.run_check()
        self.assertEqual((code, summary["tamam"], rows["model"]["durum"]), (0, True, "tamam"))
        self.assertIn("%57", rows["oturum ve kota"]["ayrinti"])
        code, summary, rows = self.run_check(tools=("agy",))
        self.assertEqual(code, 1)
        self.assertIn("ffmpeg", summary["engel"])
        self.assertTrue(rows["ffmpeg"]["cozum"])
        code, _, rows = self.run_check(model="old-model")
        self.assertEqual((code, rows["model"]["durum"]), (0, "uyari"))
        self.assertIn("gemini-4-neon-high", rows["model"]["cozum"])
        code, summary, _ = self.run_check(signed_in=False)
        self.assertEqual(code, 1)
        self.assertIn("oturum ve kota", summary["engel"])
    def test_piped_output_is_utf8_on_a_legacy_code_page(self):
        check_pipe(self, PACK / "kulak_goz.py", 0, "istekler")
        check_pipe(self, PACK / "kulak_goz.py", 1, "sor", "yok.wav", "?", error=True)

class ErrorMessageTest(Base):
    DEEP = '{"a":' * 60000 + "1" + "}" * 60000
    INFO = {"video": True, "ses": True, "sure": 3.0, "bicim": None, "sure_duzeltildi": False, "sure_tahmini": False}
    def main_error(self, *args):
        code, _, err = self.run_main(*args)
        self.assertEqual(code, 1)
        self.assertNotIn("gizli-metin", err)
        return err
    def fake_source(self):
        self.enterContext(patch.object(kg, "ffmpeg_gerekli", return_value=("ffmpeg", "ffprobe")))
        self.enterContext(patch.object(kg, "kaynak_bilgisi", return_value=self.INFO))
        video = self.root / "v.mp4"
        video.write_bytes(b"x")
        (self.root / "is/video").mkdir(parents=True)
        return video
    def test_missing_tool_and_copy_errors_name_the_remedy(self):
        video = self.root / "v.mp4"
        video.write_bytes(b"x")
        with patch.object(kg, "arac", return_value=None):
            self.assertIn("agy (Antigravity CLI) bulunamadı", self.main_error("sor", video, "?", "--motor", "agy"))
        with patch.object(kg, "motor_gerekli", return_value="agy"), \
                patch.object(kg.shutil, "copyfile", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertIn("Geçici diskte yer aç", self.main_error("sor", video, "?", "--motor", "agy"))
        folder = self.root / "closed"
        error = kg.dosya_hatasi("Dilim planı", folder / "plan.json", PermissionError())
        self.assertIn(f"Klasörün iznini düzelt: {folder}", str(error))
    def test_broken_text_and_findings_files_are_named_with_a_next_step(self):
        path, good = self.root / "x.txt", self.root / "iyi.txt"
        good.write_text("ne var?", encoding="utf-8")
        path.write_bytes("gizli-metin ş".encode("cp1254"))
        for args in (["--istek", path], ["--istek", good, "--tarz", path]):
            self.assertIn(str(path), self.main_error("izle", "v.mp4", "--kuru", *args))
        broken_json(self, path, lambda: self.main_error("kare", "v.mp4", "--bulgular", path),
                    b'["gizli-metin"]', b'{"bulgular": [{"an_sn": "gizli-metin"}]}')
    def test_a_reused_plan_or_saved_answer_is_blamed_only_for_its_own_fault(self):
        video, folder = self.fake_source(), self.root / "is/video"
        (folder / "dilim-01.mp4").write_bytes(b"x")
        info, plan = video.stat(), folder / "plan.json"
        part = {"no": 1, "dosya": "dilim-01.mp4", "baslangic": 0.0, "bitis": 3.0, "boyut": 1}
        good = {"tur": "video", "kaynak": str(video), "sure": 3.0, "saatli": False, "dilimler": [part],
                "imza": {"kaynak": str(video), "boyut": info.st_size, "degisim": info.st_mtime_ns,
                         "ayar": kg.AYAR_VIDEO}}
        args = ("izle", video, "--is", self.root / "is", "--motor", "agy")
        with patch.object(kg, "motor_gerekli", return_value="agy"), \
                patch.object(kg, "tek_cagri", side_effect=AssertionError("ücretli çağrı")):
            plan.write_text(json.dumps(good), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "ücretli"):
                self.run_main(*args)
            saved = next(folder.glob("izle-*")) / "cevap-01.json"
            def record(**fields):
                return json.dumps({"durum": "tamam", "yanit": '{"findings": []}', **fields})
            saved.write_text(record(kullanim={"input_tokens": "5"}), encoding="utf-8")
            code, out, err = self.run_main(*args)
            self.assertFalse(code, out + err)  # a number written as text is still a usable saved answer
            for text in (record(kullanim={"input_tokens": "x"}), record(kullanim=[1]), record(ihlal="gizli-metin"),
                         "[]", self.DEEP):
                saved.write_text(text, encoding="utf-8")
                message = self.main_error(*args)
                self.assertIn(f"Kayıtlı cevap okunamadı: {saved}", message)
                self.assertNotIn(" sil", message)
                self.assertEqual(saved.read_text(encoding="utf-8"), text)
            no_start = {k: v for k, v in part.items() if k != "baslangic"}
            for text in (json.dumps({k: v for k, v in good.items() if k != "saatli"}),
                         json.dumps({**good, "dilimler": [no_start]}), self.DEEP):
                plan.write_text(text, encoding="utf-8")
                message = self.main_error(*args)
                self.assertIn(f"Dilim planı okunamadı: {plan}", message)
                self.assertNotIn(str(saved), message)
                self.assertEqual(plan.read_text(encoding="utf-8"), text)
    def test_an_old_frame_that_cannot_be_removed_is_a_plain_error(self):
        video = self.fake_source()
        info = {**self.INFO, "sure": 4.0, "ses": False, "bicim": "mov", "baslangic": 0.0, "goruntu_sonu": 4.0}
        with patch.object(kg, "kaynak_bilgisi", return_value=info), \
                patch.object(Path, "unlink", side_effect=PermissionError(13, "Permission denied")):
            self.assertIn("HATA: Eski kare silinemedi",
                          self.main_error("kare", video, "2", "--is", self.root / "kareler"))
REF = "sediment://file_0001"

def call(tool, arguments, data=None, status="completed", media=""):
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
            off.add("shell_tool")
            return 0, "\n".join(f"{n}   {s}   {'false' if n in off else 'true'}" for n, s in rows.items())
        with patch.object(kg, "calistir", side_effect=run):
            flags = kg.codex_bayraklari("/fake/codex")
        self.assertEqual((flags, len(seen)), (['--disable', 'shell_tool', '--disable', 'goals'], 2))
    def test_model_is_not_called_when_tools_stay_open_or_unknown(self):
        self.assertLessEqual({"shell_tool", "view_image"}, set(kg.CODEX_KAPALI))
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
        self.assertEqual(self.look(view(end=30.0), tamami=False)["durum"], "tamam")
        record = self.look(view(cursor="p2"))
        self.assertEqual((record["durum"], record["kapsam"]), ("okunmadi", 0.0))
        record = self.look(view(end=40.0), view(20.0, 40.0), view(30.0, 50.0))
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
        for extra in ([stolen], [view(ref="sediment://uydurma")], [shell], [mail], [stolen, view(ref="sediment://b")]):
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
        self.assertIn("Codex CLI'yi güncelle", self.check(old)[2]["model"]["cozum"])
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
    pathlib.Path("hanging").touch()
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
        self.assertLess(time.monotonic() - begin, 5)
        self.assertEqual(kg.codex_sunucu_sor(str(self.root / "yok"), ("model/list",)), {})

SCRIPT = PACK / "kulak_goz.py"
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

class FakeMedia:
    """A recording with missing slices or an inaccurate declared duration."""
    def __init__(self, source, format_name="mov,mp4,m4a,3gp,3g2,mj2", duration="500.0", real_slices=99,
                 gap_slices=(), last_packet=1e9):
        self.source = str(source)
        self.format_name, self.duration = format_name, duration
        self.real_slices, self.gap_slices, self.last_packet = real_slices, set(gap_slices), last_packet
        self.probes, self.slices, self.tail_probes = [], [], []
    def calistir(self, komut, zaman_asimi=60):
        target = komut[-1]
        self.probes.append(list(komut))
        if "packet=pts_time,duration_time" in komut:
            return self.packets
        if target == self.source:
            return 0, json.dumps({"format": {"format_name": self.format_name, "duration": self.duration},
                                  "streams": [{"codec_type": "video"}, {"codec_type": "audio"}]})
        no = int(Path(target).stem.split("-")[1])
        streams = ([] if no > self.real_slices or no in self.gap_slices else
                   [{"codec_type": "video", "nb_frames": "40"}, {"codec_type": "audio", "nb_frames": "90"}])
        return 0, json.dumps({"streams": streams}) + "\n[h264] non-existing PPS 0 referenced {no frame!}\n"
    def ffmpeg(self, komut, gunluk, zaman_asimi):
        self.slices.append(list(komut))
        # Every slice has the same size; what is in it depends on the command.
        Path(komut[-1]).write_bytes(hashlib.md5(repr(komut).encode()).digest())
        return 0
    def packet_after(self, ffprobe, kaynak, bicim, akis, esik, zaman_asimi=120):
        self.tail_probes.append((str(kaynak), bicim, akis, esik))
        return None if self.last_packet is None else esik <= self.last_packet
    def __enter__(self):
        self.lookups = Mock(return_value=("/fake/ffmpeg", "/fake/ffprobe"))
        self.tools = patch.multiple(kg, ffmpeg_gerekli=self.lookups,
                                    calistir=self.calistir, ffmpeg_boru=lambda *a, **kw: 0,
                                    _ffmpeg=self.ffmpeg, _kaynakta_paket_var=self.packet_after)
        self.tools.start()
        return self
    def __exit__(self, *exc):
        self.tools.stop()

class MediaInputOfflineTest(Base):
    def setUp(self):
        super().setUp()
        self.source = self.root / "indirilen.mp4"
        self.source.write_bytes(b"not really parsed by the fake")
    def prepare(self, fake, tur="video", work="is"):
        with fake:
            return self.run_main("hazirla", self.source, "--is", self.root / work, "--tur", tur)
    def prepared(self, fake, tur="video"):
        code, out, err = self.prepare(fake, tur)
        self.assertEqual(code, 0, err)
        return json.loads((self.root / "is" / tur / "plan.json").read_text(encoding="utf-8")), out
    def test_playlists_scripts_and_impossible_lengths_are_refused_before_any_slice(self):
        rows = [(name, "500.0") for name in ("concat", "hls", "hls,applehttp", "dash", "ffmetadata", "image2", "imf",
                                             "avisynth")]
        rows += [("mov", length) for length in ("nan", "inf", "-inf", "0", "-3", "30000000.0")]  # about a year
        for name, duration in rows:
            with self.subTest(format_name=name, duration=duration):
                fake = FakeMedia(self.source, format_name=name, duration=duration)
                code, _, err = self.prepare(fake)
                self.assertEqual(code, 1, err)
                self.assertIn("HATA", err)
                self.assertEqual(fake.slices, [])
    def test_every_source_read_pins_the_probed_demuxer_and_file_protocol(self):
        for tur, source_format, duration, demuxer, count in (("video", "mov,mp4", "500.0", "mov", 3),
                                                             ("ses", "wav", "40.0", "wav", 1)):
            with self.subTest(tur=tur):
                fake = FakeMedia(self.source, format_name=source_format, duration=duration)
                self.prepared(fake, tur)
                self.assertEqual(fake.lookups.call_count, 1)
                probe = next(k for k in fake.probes if k[-1] == str(self.source))
                self.assertEqual((probe[probe.index("-protocol_whitelist") + 1], len(fake.slices)), ("file", count))
                for komut in fake.slices:
                    i = komut.index(str(self.source))
                    self.assertEqual(komut[i - 5:i], ["-protocol_whitelist", "file", "-f", demuxer, "-i"])
    def test_frame_extraction_looks_for_the_tools_once(self):
        info = {"video": True, "sure": 5.0, "goruntu_sonu": None}
        def ffmpeg(komut, **_):
            Path(komut[-1]).write_bytes(b"frame")
            return 0, ""
        with FakeMedia(self.source) as fake, patch.object(kg, "calistir", ffmpeg), \
                patch.object(kg, "kaynak_bilgisi", return_value=info) as probed:
            kg.kare_cikar(self.source, [2], self.root / "kareler")
        self.assertEqual((fake.lookups.call_count, probed.call_args.args[1:]), (1, ('/fake/ffprobe',)))
    def test_slicing_stops_where_the_source_really_ends(self):
        # Declares 1 h 23 min (inside the cap) but holds one slice of real content.
        fake = FakeMedia(self.source, duration="5000.0", real_slices=1, last_packet=200.0)
        plan, out = self.prepared(fake)
        self.assertEqual(len(fake.slices), 2)
        self.assertEqual([d["dosya"] for d in plan["dilimler"]], ["dilim-01.mp4"])
        self.assertEqual((plan["dilimler"][-1]["ortusme_sonra"], plan["sure"]), (0.0, 240.0))
        self.assertFalse((self.root / "is" / "video" / "dilim-02.mp4").exists())
        self.assertIn("1 dilim", out)
        self.assertEqual(set(fake.tail_probes),
                         {(str(self.source), "mov", "v:0", 225.0), (str(self.source), "mov", "a:0", 225.0)})
    def test_bad_probe_output_stops_slicing(self):
        with FakeMedia(self.source), patch.object(kg, "calistir", return_value=(0, "[h264] no frame!\n")):
            with self.assertRaises(kg.Hata):
                kg.kaynak_bilgisi(self.source)
    def raw_audio(self, packets):
        fake = FakeMedia(self.source, format_name="mp3", duration="726.4")
        fake.packets = packets
        return (*self.prepared(fake, "ses"), fake)
    def test_raw_audio_length_comes_from_its_packets(self):
        plan, out, fake = self.raw_audio((0, "0.000000,0.026122\n899.970000,0.030000,\n\n"))
        self.assertEqual([(d["baslangic"], d["bitis"]) for d in plan["dilimler"]], [(0.0, 600.0), (585.0, 900.0)])
        self.assertNotIn("tahmin", out)
        scan = next(k for k in fake.probes if "packet=pts_time,duration_time" in k)
        self.assertEqual(scan[-6:], ["-protocol_whitelist", "file", "-f", "mp3", "-i", str(self.source)])
        # A plan and answers made with the old guess are not taken for the whole recording.
        stale = dict(plan, imza={k: v for k, v in plan["imza"].items() if k != "sure"})
        (self.root / "is" / "ses" / "plan.json").write_text(json.dumps(stale), encoding="utf-8")
        again, out, _ = self.raw_audio((0, "899.970000,0.030000\n"))
        self.assertNotIn("yeniden kullanıldı", out)
        self.assertEqual(again["imza"], plan["imza"])
        self.assertIn("yeniden kullanıldı", self.raw_audio((0, "899.970000,0.030000\n"))[1])
    def test_missing_packets_fall_back_to_the_estimate(self):
        plan, out, _ = self.raw_audio((0, "N/A,N/A\n"))
        self.assertEqual(plan["sure"], 726.4)
        self.assertIn("tahmin", out)
    def test_an_unreadable_source_tail_is_not_taken_as_the_end(self):
        fake = FakeMedia(self.source, duration="2000.0", real_slices=1, last_packet=None)
        plan, _ = self.prepared(fake, "ses")
        self.assertEqual([d["dosya"] for d in plan["dilimler"]], ["dilim-01.mp4"])
        self.assertEqual(len(fake.slices), 4)  # every planned slice was tried
        self.assertEqual([a for _, _, a, _ in fake.tail_probes], ["a:0"])
        self.assertEqual((plan["dilimler"][-1]["ortusme_sonra"], plan["sure"]), (0.0, plan["dilimler"][-1]["bitis"]))
    def test_tail_probe_stops_at_the_first_later_packet(self):
        with patch.object(kg.subprocess, "Popen") as popen:
            probe = popen.return_value
            probe.stdout = io.StringIO("0.000000,N/A\n4.900000,4.800000\nN/A,506.200000\n507.000000,507.000000\n")
            self.assertFalse(kg._kaynak_bitti_mi("ffprobe", self.source, {"bicim": "matroska", "baslangic": 1.4},
                                                 "ses", 225))
            probe.kill.assert_called_once()
        argv = popen.call_args.args[0]
        for flag, expected in (("-i", str(self.source)), ("-f", "matroska"), ("-protocol_whitelist", "file"),
                               ("-read_intervals", "226.400%"), ("-select_streams", "a:0")):
            self.assertEqual(argv[argv.index(flag) + 1], expected)
    def test_interrupted_reprepare_never_reuses_a_stale_plan(self):
        fake = FakeMedia(self.source, duration="70.0")
        real = fake.ffmpeg
        def stop_on_second(komut, gunluk, zaman_asimi):
            if komut[-1].endswith("dilim-02.mp4"):
                raise KeyboardInterrupt
            return real(komut, gunluk, zaman_asimi)
        def prepare(length):
            out = io.StringIO()
            with redirect_stdout(out):
                plan = kg.hazirla(self.source, self.root / "is", "ses", {"dilim": length, "ortusme": 10})
            return plan["dilimler"], (self.root / "is/ses/dilim-01.mp4").read_bytes(), out.getvalue()
        with fake:
            first = prepare(40)
            self.assertIn("yeniden kullanıldı", prepare(40)[2])
            with patch.object(kg, "_ffmpeg", side_effect=stop_on_second), self.assertRaises(KeyboardInterrupt):
                prepare(30)
            again = prepare(40)
        self.assertNotIn("yeniden kullanıldı", again[2])
        self.assertEqual(again[:2], first[:2])

class AskKeepsTheOriginalTest(Base):
    ORIGINAL = b"\x00\x00\x00\x18ftypmp42" + b"USER-VIDEO" * 64
    def setUp(self):
        super().setUp()
        self.original = self.root / "dugun.mp4"
        self.original.write_bytes(self.ORIGINAL)
        self.calls = []
    def ask(self, *extra, tools=("read_file",), source=None):
        """`sor` with a fake agy that uses `tools`; write_file edits the file it was given in place."""
        def agy(komut, cwd, log, err, zaman_asimi):
            target = next(p for p in Path(cwd).iterdir() if p.name.startswith("girdi"))
            self.calls.append({"komut": list(komut), "stat": target.stat()})
            if "write_file" in tools:
                with open(target, "r+b") as handle:
                    handle.truncate(0)
                    handle.write(b"overwritten by the model")
            events = [tool_line(name, target) for name in tools] + [result_line("cevap metni")]
            Path(log).write_text("\n".join(events), encoding="utf-8")
            Path(err).write_text("", encoding="utf-8")
            return 0
        with patch.object(kg, "arac", side_effect=lambda ad: "/fake/" + ad if ad != "ffmpeg" else None), \
                patch.object(kg, "kaynak_bilgisi", return_value={"sure": 120.0, "ses": True, "video": False}), \
                patch.object(kg, "agy_cagir", side_effect=agy):
            result = self.run_main("sor", source or self.original, "Bu videoda ne var?", *extra)
        self.assertEqual((self.original.read_bytes(), len(self.calls)), (self.ORIGINAL, 1))
        return result
    def test_agy_works_on_a_copy_and_a_write_makes_the_answer_a_failure(self):
        code, out, err = self.ask(tools=("read_file", "write_file"))
        given, original = self.calls[0]["stat"], self.original.stat()
        self.assertNotEqual((given.st_ino, given.st_dev), (original.st_ino, original.st_dev))
        self.assertEqual(code, 2)
        self.assertNotIn("cevap metni", out)
        self.assertIn("write_file", err)
    def test_violation_is_a_failure_in_json_output_too(self):
        for tools, state in ((("read_file", "write_file"), "ihlal"), (("write_file",), "okunmadi")):
            with self.subTest(tools=tools):
                self.calls = []
                code, out, err = self.ask("--json", tools=tools)
                payload = json.loads(out)
                self.assertEqual((code, payload["durum"], payload["yanit"]), (2, state, None))
                self.assertTrue(payload["ihlal"])
                self.assertNotIn("cevap metni", out)
                self.assertIn("1 agy çağrısı", err)
    def test_json_output_routes_notices_to_stderr_including_long_audio(self):
        audio = self.root / "uzun.wav"
        audio.write_bytes(b"RIFF" + b"\x00" * 64)
        code, out, err = self.ask("--json", source=audio)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual((payload["durum"], payload["yanit"]), ("tamam", "cevap metni"))
        self.assertIn("75 saniyeden uzun", err)
        self.assertIn("1 agy çağrısı", err)
    def test_clean_read_answers_and_agy_runs_in_plan_mode_with_its_sandbox(self):
        code, out, err = self.ask()
        self.assertEqual(code, 0, err)
        self.assertIn("1 agy çağrısı", out)
        self.assertIn("cevap metni", out)
        for komut in (self.calls[0]["komut"], kg.agy_komutu("/bin/agy", "m", "soru", 900),
                      kg.agy_komutu("C:/tools/agy.cmd", "m", "soru", 900)):
            p = komut.index("-p")
            self.assertEqual(p, len(komut) - 2)  # the prompt is the value of -p; no flag after it
            self.assertEqual(komut[komut.index("--mode") + 1], "plan")
            self.assertLess(komut.index("--mode"), p)
            self.assertLess(komut.index("--sandbox"), p)

@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe yok")
class MediaInputFfmpegTest(Base):
    TWO_SLICES = {"dilim": 30, "ortusme": 10}
    def ffmpeg(self, *args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, timeout=120,
                       stdin=subprocess.DEVNULL, env=inherited_env())
    def run_script(self, *args, **kwargs):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                              encoding="utf-8", timeout=120, stdin=subprocess.DEVNULL,
                              env=inherited_env(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", **kwargs),
                              cwd=self.root)
    def frame(self, video, at):
        return Path(kg.kare_cikar(video, [at], self.root / "kareler")[0]["dosya"]).read_bytes()
    def test_prepare_audio_wraps_clock_video_and_reuses_plan(self):
        audio = self.root / "kayit.wav"
        kg.wav_yaz(audio, 50, [5.0, 40.0], random.Random(3), ornekleme=8000)
        plan = kg.hazirla(audio, self.root / "is", "ses", self.TWO_SLICES, sessiz=True)
        self.assertEqual([(d["baslangic"], d["bitis"]) for d in plan["dilimler"]], [(0.0, 30.0), (20.0, 50.0)])
        self.assertTrue(plan["saatli"])
        folder = Path(plan["klasor"])
        for part in plan["dilimler"]:
            info = kg.kaynak_bilgisi(folder / part["dosya"])
            self.assertTrue(info["video"] and info["ses"])
            self.assertAlmostEqual(info["sure"], 30, delta=1.1)
            self.assertLess(part["boyut"], kg.BOYUT_SINIRI)
        self.assertEqual(len(json.loads((folder / "plan.json").read_text(encoding="utf-8"))["dilimler"]), 2)
        with patch.object(kg, "_ffmpeg", side_effect=AssertionError("re-encoded")):
            kg.hazirla(audio, self.root / "is", "ses", self.TWO_SLICES, sessiz=True)
        with self.assertRaises(kg.Hata):
            kg.hazirla(audio, self.root / "is2", "video")
    def test_card_video_prepare_with_clock_and_frame_extraction(self):
        bed, video = self.root / "bed.wav", self.root / "kartlar.mp4"
        kg.wav_yaz(bed, 6, [], random.Random(4), ornekleme=8000)
        kg.kart_videosu(video, 6, [(2.0, "K-1234")], bed, self.root / "log.txt", en=320, boy=180, fps=5)
        plan = kg.hazirla(video, self.root / "is", None, {"saat": True}, sessiz=True)
        self.assertEqual((plan["tur"], plan["saatli"]), ("video", True))
        frames = kg.kare_cikar(video, [3.0], self.root / "kareler", cevre=1.0)
        self.assertEqual([f["an"] for f in frames], ["0:02", "0:03", "0:04"])
        self.assertTrue(all(Path(f["dosya"]).stat().st_size > 0 for f in frames))
        frames = kg.kare_cikar(video, [3.0], self.root / "kareler", cevre=0.04)  # frame by frame at 25 fps
        self.assertEqual(len({f["dosya"] for f in frames}), 3)
    def picture_and_sound(self, name, fps, sound):
        video = self.root / name
        self.ffmpeg("-f", "lavfi", "-i", f"testsrc=s=96x64:r={fps}:d=4", "-f", "lavfi", "-i", f"sine=d={sound}",
                    "-c:v", "mpeg4", "-c:a", "aac", video)
        return video
    def test_frame_after_the_last_picture_is_the_last_picture(self):
        for fps, sound, kind in ((1, 4.1, "mp4"), (5, 12, "mkv")):  # mkv keeps the length in a tag, not in the stream
            with self.subTest(fps=fps, sound=sound, kind=kind):
                video = self.picture_and_sound(f"v{fps}-{sound}.{kind}", fps, sound)
                found = self.frame(video, sound)
                self.assertEqual(found, self.frame(video, 4 - 0.5 / fps))
        self.assertNotEqual(found, self.frame(video, 2.0))
        # A container that does not say where the picture ends: the last frame is 8 seconds before the asked time.
        video.write_bytes(video.read_bytes().replace(b"DURATION", b"DURATIOX"))
        self.assertIsNone(kg.kaynak_bilgisi(video)["goruntu_sonu"])
        self.assertEqual(self.frame(video, 12.0), found)
    def test_a_frame_is_the_one_on_screen_not_the_next_change(self):
        # A screen recorder writes a frame only when the picture changes: here at 0, 10 and 20 seconds.
        for name, options in (("ekran.mp4", ()), ("ekran.webm", ("-f", "matroska", "-live", "1"))):
            with self.subTest(name=name):
                video = self.root / name
                self.ffmpeg("-f", "lavfi", "-i", "testsrc=s=96x64:r=1:d=25", "-vf", "select=not(mod(n\\,10))",
                            "-fps_mode", "vfr", "-c:v", "mpeg4", *options, video)
                self.assertEqual(self.frame(video, 19.0), self.frame(video, 10.0))
                self.assertNotEqual(self.frame(video, 19.0), self.frame(video, 20.0))
    def test_frames_go_to_the_work_folder_not_the_current_one(self):
        # The skill runs the command from the vault root; full frames of an unpublished video must not land there.
        top = self.root
        video, home = self.picture_and_sound("taslak video.mp4", 5, 4), top / "ev"
        self.root = top / "kasa"  # run_script() starts in it
        self.root.mkdir()
        home.mkdir()
        for args, expected in (([], home / "kulak-goz-is"), (["--is", top / "secilen"], top / "secilen"),
                               (["--is=~/secilen"], home / "secilen")):
            done = self.run_script("kare", video, "0:02", "--json", *args, HOME=str(home), USERPROFILE=str(home))
            self.assertEqual(done.returncode, 0, done.stderr)
            frame = Path(json.loads(done.stdout)[0]["dosya"]).resolve()
            self.assertTrue(frame.is_file())
            self.assertEqual(frame.parent if args else frame.parents[2], expected)
        self.assertEqual(list(self.root.iterdir()), [])
    def test_concat_script_or_playlist_cannot_pull_another_recording_into_a_slice(self):
        for name, codec in (("kayit.ts", "mp2"), ("ozel.mp4", "aac")):
            self.ffmpeg("-f", "lavfi", "-i", "color=c=0x12AB34:s=96x64:r=4:d=5", "-f", "lavfi", "-i",
                        "sine=frequency=1234:duration=5", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", codec, self.root / name)
        concat, playlist = self.root / "video.mp4", self.root / "yayin.m3u8"
        concat.write_text("ffconcat version 1.0\nfile ozel.mp4\nduration 5\n", encoding="utf-8")
        playlist.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:5,\n"
                            f"{self.root / 'kayit.ts'}\n#EXT-X-ENDLIST\n", encoding="utf-8")
        for carrier in (concat, playlist):
            with self.subTest(carrier=carrier.name):
                code, _, err = self.run_main("hazirla", carrier, "--is", self.root / "is", "--tur", "video")
                self.assertEqual(code, 1, err)
                self.assertFalse(list(self.root.rglob("dilim-*.mp4")))
    def test_a_gap_in_a_real_recording_keeps_the_content_after_it(self):
        # Content at 0-3 s and 62-65 s, nothing in between: the second of the three slices is empty.
        video, audio = self.root / "ekran.mkv", self.root / "kamera.mka"
        self.ffmpeg("-f", "lavfi", "-i", "color=c=red:s=96x64:r=4:d=3", "-f", "lavfi", "-i",
                    "color=c=blue:s=96x64:r=4:d=3", "-filter_complex",
                    "[1:v]setpts=PTS+59/TB[b];[0:v][b]concat=n=2:v=1[v]", "-map", "[v]",
                    "-fps_mode", "passthrough", "-c:v", "libx264", "-pix_fmt", "yuv420p", video)
        self.ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=3:sample_rate=8000", "-f", "lavfi", "-i",
                    "sine=frequency=880:duration=3:sample_rate=8000", "-filter_complex",
                    "[1:a]asetpts=PTS+59/TB[b];[0:a][b]concat=n=2:v=0:a=1[a]", "-map", "[a]",
                    "-c:a", "pcm_s16le", audio)
        for source, tur in ((video, "video"), (audio, "ses")):
            with self.subTest(tur=tur):
                plan = kg.hazirla(source, self.root / "is", tur, {"dilim": 30, "ortusme": 5}, sessiz=True)
                self.assertEqual([d["no"] for d in plan["dilimler"]], [1, 3])
                self.assertAlmostEqual(plan["dilimler"][-1]["bitis"], 65, delta=0.5)
                done = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a" if tur == "ses" else "v",
                                       "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0",
                                       str(self.root / "is" / tur / "dilim-03.mp4")], capture_output=True, text=True,
                                      timeout=120, stdin=subprocess.DEVNULL, env=inherited_env())
                self.assertGreater(int(done.stdout.strip().splitlines()[0]), 0, done.stderr)
    def test_a_broadcast_recording_that_starts_between_key_frames_is_read(self):
        whole, clip = self.root / "yayin.ts", self.root / "kayit.ts"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc2=s=96x64:r=10:d=12", "-f", "lavfi", "-i", "sine=d=12",
                    "-c:v", "libx264", "-preset", "veryfast", "-g", "50", "-pix_fmt", "yuv420p", "-c:a", "aac", whole)
        data = whole.read_bytes()
        clip.write_bytes(data[188 * (len(data) // 188 // 5):])  # the recorder was started between two key frames
        code, _, err = self.run_main("hazirla", clip, "--is", self.root / "is", "--tur", "video")
        self.assertEqual(code, 0, err)
        self.assertTrue(self.frame(clip, 6.0))
    def test_a_recording_without_a_written_duration_is_measured(self):
        # A browser recording (WebM), or an MKV whose recorder was killed, never gets its length written.
        video = self.root / "ekran.webm"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=s=96x64:r=5:d=48", "-f", "lavfi", "-i", "sine=d=50",
                    "-c:v", "mpeg4", "-c:a", "aac", "-f", "matroska", "-live", "1", video)
        for tur in ("video", "ses"):
            with self.subTest(tur=tur):
                plan = kg.hazirla(video, self.root / "is", tur, self.TWO_SLICES, sessiz=True)
                self.assertEqual(len(plan["dilimler"]), 2)
                self.assertAlmostEqual(plan["sure"], 50, delta=0.3)
        self.assertTrue(self.frame(video, 40.0))
    def test_an_estimated_duration_does_not_drop_the_end_of_the_recording(self):
        # Loud intro, then quiet speech: without a Xing header ffprobe guesses the length from the intro's bit rate.
        encoders = subprocess.run(["ffmpeg", "-v", "error", "-encoders"], capture_output=True, text=True, timeout=120,
                                  stdin=subprocess.DEVNULL, env=inherited_env()).stdout
        for name, options in (("bolum.mp3", ("-c:a", "libmp3lame", "-q:a", "4", "-write_xing", "0")),
                              ("yayin.aac", ("-c:a", "aac", "-q:a", "1"))):
            if options[1] not in encoders:
                continue
            with self.subTest(name=name):
                source, work = self.root / name, self.root / ("is-" + name)
                self.ffmpeg("-f", "lavfi", "-i", "anoisesrc=d=5:c=pink:a=0.5:r=44100", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=45:sample_rate=44100", "-filter_complex",
                            "[0][1]concat=n=2:v=0:a=1", *options, source)
                self.assertTrue(kg.kaynak_bilgisi(source)["sure_duzeltildi"], "the guess was already right")
                plan = kg.hazirla(source, work, "ses", self.TWO_SLICES, sessiz=True)
                self.assertAlmostEqual(plan["sure"], 50, delta=0.3)
                last = plan["dilimler"][-1]
                self.assertAlmostEqual(last["bitis"], 50, delta=0.3)
                self.assertAlmostEqual(kg._paket_sonu(shutil.which("ffprobe"), work / "ses" / last["dosya"], "mov"),
                                       50 - last["baslangic"], delta=0.3)
