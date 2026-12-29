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
from unittest.mock import patch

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
        self.assertEqual((len(tools), result["status"]), (1, "SUCCESS"))
        self.assertEqual(kg.ihlal_bul(tools, target, cwd), [])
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
        two = {"yanit": answer(
            finding("3:51", note="b", quote="beta", confidence="high"),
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
        for response, expected, sent in (
                ((quota, "ERROR"), "kotası doldu", self.BOTH[:1]),
                (failure(quota), "kotası doldu", self.BOTH[:1]),
                (failure("invalid model selection: model x is not recognized"),
                 "model tanınmadı", self.BOTH),
                (failure('invalid model selection (--model "gemini-flagship" --effort "high"): not recognized'),
                 "model tanınmadı", self.BOTH),
                (failure("unknown flag: --mode"), flag, self.BOTH),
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
        self.assertEqual(flags, ["--disable", "shell_tool", "--disable", "goals"])
        self.assertEqual(len(seen), 2)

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


if __name__ == "__main__":
    unittest.main()
