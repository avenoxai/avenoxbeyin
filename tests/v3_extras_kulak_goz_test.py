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
import tempfile
import unittest
import wave
from unittest.mock import patch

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

    def test_a_time_range_in_t_keeps_its_start_and_end(self):
        for text in ("3:12-3:20", "3:12 - 3:20", "0:03:12\u20130:03:20"):
            with self.subTest(text):
                (found,), _ = kg.bulgulari_cikar({"yanit": answer(finding(text))}, self.FIRST, True)
                self.assertEqual((found["an"], found.get("bitis_an")), ("3:12", "3:20"))
        (found,), _ = kg.bulgulari_cikar({"yanit": answer(finding("3:12-3:20", end="3:30"))}, self.FIRST, True)
        self.assertEqual((found["an"], found["bitis_an"]), ("3:12", "3:30"))  # an end of its own wins
        for text in ("-3:12", "son-3:20", "-"):
            with self.subTest(text):
                (found,), _ = kg.bulgulari_cikar({"yanit": answer(finding(text))}, self.FIRST, True)
                self.assertIsNone(found["an"])

    def test_confidence_as_a_percentage_or_a_number_in_text(self):
        for value, expected in ((0.9, "yuksek"), (0.5, "orta"), (0.2, "dusuk"), (1, "yuksek"), (95, "yuksek"),
                                (60, "orta"), (20, "dusuk"), ("90%", "yuksek"), ("%35", "dusuk"), ("0,6", "orta"),
                                ("0.9", "yuksek"), ("High", "yuksek"), (8, "belirsiz"), (250, "belirsiz"),
                                ("8/10", "belirsiz"), (True, "belirsiz"), (None, "belirsiz")):
            with self.subTest(value=value):
                self.assertEqual(kg.guven_oku(value), expected)

    def test_a_finding_over_the_slice_edge_keeps_its_later_end(self):
        first, _ = kg.bulgulari_cikar({"yanit": answer(finding("3:50", end="4:00", note="n"))}, self.FIRST, True)
        for end, expected in (("5:10", "5:10"), ("3:55", "4:00"), (None, "4:00")):
            with self.subTest(end=end):
                second, _ = kg.bulgulari_cikar({"yanit": answer(finding("3:50", end=end, note="n"))}, self.SECOND, True)
                (merged,) = kg.birlestir(first + second)
                self.assertEqual((merged["dilim"], merged["bitis_an"]), ([1, 2], expected))
        del first[0]["bitis_an"]
        second, _ = kg.bulgulari_cikar({"yanit": answer(finding("3:50", end="5:10", note="n"))}, self.SECOND, True)
        self.assertEqual(kg.birlestir(first + second)[0]["bitis_an"], "5:10")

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
    DEEP = '{"a":' * 200000 + "1" + "}" * 200000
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

if __name__ == "__main__":
    unittest.main()
