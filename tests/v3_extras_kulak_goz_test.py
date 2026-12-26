"""extras/kulak-goz: optional listen/watch pack. This file: the pack, the plan, the findings, the flow with a fake
agy and the error messages, all without ffmpeg. Media input is in v3_extras_kulak_goz_input_test.py, the Codex
engine in v3_extras_kulak_goz_codex_test.py. No network, no real agy.
"""
import argparse
import array
import errno
import importlib.util
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kulak-goz"
ISTEKLER = ("dinle-tekrar", "dinle-icerik", "izle-taslak", "izle-soguk", "referans-ses", "referans-goruntu")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    eski = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # keep the pack free of __pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = eski
    return module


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
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = kg.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()


class PackShapeTest(Base):
    def test_pack_imports_as_skill_with_script_and_requests(self):
        skills = load_module("v3_skills_kulak_goz", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
        vault, state = self.root / "vault", self.root / "state"
        vault.mkdir()
        state.mkdir()
        result = skills.import_skill(vault, state, PACK, mode="copy")
        self.assertEqual(result["conflicts"], [])
        for side in (".agents", ".claude"):
            root = vault / side / "skills/kulak-goz"
            for name in ("SKILL.md", "README.md", "SINIRLAR.md", "kulak_goz.py"):
                self.assertTrue((root / name).is_file(), f"{side}/{name}")
            for name in ISTEKLER:
                self.assertEqual((root / "istekler" / f"{name}.txt").read_bytes(),
                                 (PACK / "istekler" / f"{name}.txt").read_bytes(), name)

    def test_no_brand_private_path_dash_or_circumflex_and_no_dead_link(self):
        forbidden = re.compile(r"avenox(?!beyin)|limon|taha|/Users/|\u2014|\u2013|\u00e2|\u00c2", re.I)
        files = [p for p in PACK.rglob("*") if p.is_file() and p.suffix in (".md", ".py", ".txt")]
        self.assertGreater(len(files), 7)
        for path in files:
            text = path.read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), 1):
                self.assertIsNone(forbidden.search(line), f"{path.name}:{number}: {line}")
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", text) if path.suffix == ".md" else []:
                self.assertTrue((path.parent / target).exists(), f"{path.name}: {target}")

    def test_requests_are_cmd_safe_and_described(self):
        for name in ISTEKLER:
            path = PACK / "istekler" / f"{name}.txt"
            self.assertTrue(kg.istek_aciklamasi(path), name)
            body = kg.istek_govdesi(path)
            self.assertNotRegex(body, r'["|&<>^%]', name)
            self.assertNotIn("#", body)


class TimeAndDrawingTest(unittest.TestCase):
    def test_time_format_and_parse(self):
        self.assertEqual(kg.sure_metni(192.7), "3:12")
        self.assertEqual(kg.sure_metni(5), "0:05")
        self.assertEqual(kg.sure_metni(3723), "1:02:03")
        self.assertEqual(kg.sure_metni(12, uzun=True), "0:00:12")
        for raw, expected in (("3:12", 192), ("1:02:03", 3723), ("3:12.5", 192.5), ("192", 192), (192.5, 192.5),
                              ("45s", 45), (" 0:07 ", 7), ("1:02,5", 62.5), ("~0:30", 30), ("0:30?", 30),
                              ("01:02", 62), ("62.5", 62.5)):
            self.assertAlmostEqual(kg.zaman_oku(raw), expected, msg=raw)
        for raw in (None, "", "abc", "1:2:3:4", True, -3, "-1:00",
                    "inf", "nan", float("inf"), float("nan"), "1e400", "-inf"):
            self.assertIsNone(kg.zaman_oku(raw), raw)

    def test_clock_frames_draw_digits(self):
        frames = list(kg.saat_kareleri(96, 54, 59, 3, False))
        self.assertEqual(len(frames), 3)
        self.assertTrue(all(len(f) == 96 * 54 * 3 for f in frames))
        self.assertNotEqual(frames[0], frames[1])  # 0:59 then 1:00
        lit = sum(tuple(frames[0][i:i + 3]) == kg.SAAT_YAZI for i in range(0, len(frames[0]), 3))
        self.assertGreater(lit, 50)
        with self.assertRaises(ValueError):
            kg.Tuval(10, 10).yazi("Q", 0, 0, 1, (255, 255, 255))

    def test_cmd_safe_rewrites_special_characters(self):
        text = kg.cmd_guvenli('a "b" | c & d < e > f ^ 50%\nnext')
        self.assertNotRegex(text, r'["|&<>^%\n]')
        self.assertIn("next", text)
        command = kg.agy_komutu("C:/tools/agy.cmd", "m", 'say "x"\nline', 900)
        self.assertEqual(command[-1], "say 'x' line")
        self.assertEqual(kg.agy_komutu("/bin/agy", "m", "a\nb", 900)[-1], "a\nb")
        self.assertIn("900s", kg.agy_komutu("/bin/agy", "m", "x", 900))


class PlanAndPromptTest(Base):
    def test_slice_plan_overlaps_and_covers(self):
        for sure, plan in (
                (100, [(0.0, 100.0)]),
                (500, [(0.0, 240.0), (225.0, 465.0), (450.0, 500.0)]),
                # A short tail extends the last slice: another slice, almost all overlap, would cost a call.
                (240.6, [(0.0, 240.6)]),
                (270, [(0.0, 270.0)]),
                (271, [(0.0, 240.0), (225.0, 271.0)]),
                (490, [(0.0, 240.0), (225.0, 490.0)])):
            self.assertEqual(kg.dilim_plani(sure, 240, 15), plan, sure)
        for sure in (241, 300, 465.2, 489, 496, 500, 1260.4, 3600):
            plan = kg.dilim_plani(sure, 240, 15)
            self.assertEqual((plan[0][0], plan[-1][1]), (0.0, float(sure)), sure)
            for (a0, a1), (b0, b1) in zip(plan, plan[1:]):
                self.assertEqual(a1 - b0, 15, sure)
                self.assertEqual(b0, int(b0))
            self.assertTrue(all(b - a <= 270 for a, b in plan), sure)
            if len(plan) > 1:
                self.assertGreater(plan[-1][1] - plan[-2][1], 30, sure)
        self.assertEqual(len(kg.dilim_plani(24 * 3600, 240, 15)), 384)

    def test_an_impossible_plan_is_refused(self):
        for bad in ((100, 20, 0), (100, 60, 30), (100, 60, -1), (10_000_000, 240, 15), (80_000, 30, 0),
                    (float("nan"), 240, 15), (float("inf"), 240, 15), (-5.0, 240, 15), (0.0, 240, 15)):
            with self.subTest(plan=bad), self.assertRaises(kg.Hata):
                kg.dilim_plani(*bad)

    def plan(self, tur="ses", saatli=True, count=2):
        slices = [{"no": i + 1, "dosya": f"dilim-{i + 1:02d}.mp4", "baslangic": i * 45.0, "bitis": i * 45.0 + 60}
                  for i in range(count)]
        return {"tur": tur, "saatli": saatli, "sure": 200.0, "dilimler": slices}

    def test_prompt_carries_rules_excerpt_clock_style_and_language(self):
        body = kg.istek_govdesi(PACK / "istekler/dinle-tekrar.txt")
        plan = self.plan()
        prompt = kg.istem_kur(body, "dilim-02.mp4", plan, plan["dilimler"][1], "tr", "warm colors")
        for part in ("dilim-02.mp4", "Do not run shell commands", "excerpt", "clock 0:45 to 1:45",
                     "read from that clock", "Do not judge loudness", "uncertain", "warm colors",
                     "Turkish", "findings", body):
            self.assertIn(part, prompt)
        single = self.plan(tur="video", saatli=False, count=1)
        prompt = kg.istem_kur(body, "dilim-01.mp4", single, single["dilimler"][0], "en")
        self.assertNotIn("excerpt", prompt)
        self.assertIn("from the start of this file", prompt)
        self.assertIn("in English", prompt)
        fixed = kg.istem_kur(body, "dilim-01.mp4", single, single["dilimler"][0], "tr")
        self.assertNotRegex(fixed, r'["|&<>^%]')

    def test_request_lookup_and_errors(self):
        self.assertEqual(kg.istek_dosyasi("izle-taslak"), PACK / "istekler/izle-taslak.txt")
        with self.assertRaises(kg.Hata) as caught:
            kg.istek_dosyasi("yok-boyle")
        self.assertIn("dinle-tekrar", str(caught.exception))
        empty = self.root / "bos.txt"
        empty.write_text("# yalniz aciklama\n", encoding="utf-8")
        with self.assertRaises(kg.Hata):
            kg.istek_govdesi(empty)
        own = self.root / "benim.txt"
        for encoding in ("utf-8", "utf-8-sig"):  # Windows PowerShell 5.1 writes a BOM
            with self.subTest(encoding=encoding):
                own.write_text("# aciklama\nCount the dogs.\n", encoding=encoding)
                self.assertEqual(kg.istek_dosyasi(str(own)), own)
                self.assertEqual(kg.istek_govdesi(own), "Count the dogs.")
                self.assertEqual(kg.istek_aciklamasi(own), "aciklama")
        report = self.root / "bulgular.json"
        report.write_text(json.dumps({"bulgular": [{"an_sn": 2.0}]}), encoding="utf-8-sig")
        with patch.object(kg, "kare_cikar", return_value=[]) as cut:
            self.run_main("kare", "v.mp4", "--bulgular", report)
        self.assertEqual(cut.call_args.args[1], [2.0])


class StreamAndFindingsTest(Base):
    FIRST = {"no": 1, "baslangic": 0.0, "bitis": 240.0}
    SECOND = {"no": 2, "baslangic": 225.0, "bitis": 465.0}

    def test_stream_parse_and_violation_check(self):
        cwd = self.root / "kg ws"
        cwd.mkdir()
        target, log = cwd / "dilim-01.mp4", cwd / "log.jsonl"
        target.write_bytes(b"x")
        log.write_text("\n".join(["not json", tool_line("read_file", target), tool_line("read_file", target),
                                  result_line("{}")]), encoding="utf-8")
        tools, result = kg.akis_oku(log)
        self.assertEqual(len(tools), 1)
        self.assertEqual(result["status"], "SUCCESS")
        self.assertEqual(kg.ihlal_bul(tools, target, cwd), [])
        for path in ("dilim-01.mp4", target.as_uri(), str(target), os.path.realpath(target)):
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
        # JSON may carry these characters raw; only \n ends a JSONL record.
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

    def test_json_extraction_tolerates_prose_and_several_fences(self):
        for text in ('Here it is:\n{"findings": [], "summary": "ok"}\nTimes are approximate {+-1s}.',
                     'I opened {dilim-01.mp4}. {"findings": [], "summary": "ok"}',
                     '```json\n{"findings": [], "summary": "ok"}\n```\nAlso:\n```json\n{"x": 1}\n```'):
            self.assertEqual(kg.json_ayikla(text), {"findings": [], "summary": "ok"}, text)
        self.assertIsNone(kg.json_ayikla("no json {here"))

    def test_answer_without_a_findings_list_is_unreadable_not_empty(self):
        for text in ('{"error": "I could not open the file"}', '{"summary": "cannot access"}', "no json here"):
            self.assertEqual(kg.bulgulari_cikar({"yanit": text}, self.FIRST, True), (None, None), text)
        self.assertEqual(kg.bulgulari_cikar({"yanit": answer(summary="none")}, self.FIRST, True), ([], "none"))

    def test_quota_message(self):
        self.assertIsNone(kg.kota_mesaji("all good"))
        message = kg.kota_mesaji("Individual quota reached. Resets in 3h12m.")
        self.assertIn("kota", message)
        self.assertIn("Resets in 3h12m", message)

    def test_absolute_time_conversion(self):
        for t, clock, expected in ((10, False, (235, "dilim_ici")), (300, True, (300, "saat")),
                                   (12, True, (237, "dilim_ici_cevrildi")), (900, True, (900, "saat_aralik_disi")),
                                   (300, False, (525, "dilim_disi"))):  # 5:00 in a 4:00 slice
            self.assertEqual(kg.mutlak_zaman(t, 225, 465, clock), expected)
        found, _ = kg.bulgulari_cikar({"yanit": answer(finding("5:00"), finding("0:10"))}, self.SECOND, False)
        self.assertEqual((found[0]["zaman_notu"], found[1]["an_sn"]), ("dilim_disi", 235.0))
        found, _ = kg.bulgulari_cikar({"yanit": '{"findings": [{"t": Infinity, "type": "x"}, {"t": "inf"}]}'},
                                      self.FIRST, True)
        self.assertEqual([f["an"] for f in found], [None, None])  # no crash, time just unknown

    def test_merge_keeps_what_the_other_slice_said(self):
        one = answer(finding("3:50", note="retake A", quote="alpha / alpha"))
        two = answer(finding("3:52", note="retake B", quote="beta / beta"))
        f1, _ = kg.bulgulari_cikar({"yanit": one}, self.FIRST, True)
        f2, _ = kg.bulgulari_cikar({"yanit": two}, self.SECOND, True)
        merged = kg.birlestir(f1 + f2)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["birlesen"], [{"an": "3:52", "not": "retake B", "alinti": "beta / beta",
                                                  "dilim": [2]}])
        report = {"kaynak": "/x/a.wav", "istek": "dinle-tekrar", "model": "m", "olusturma": "t",
                  "dilimler": [], "bulgular": merged}
        self.assertIn("beta / beta", kg.bulgular_md(report))
        same = kg.birlestir(f1 + [dict(f1[0], dilim=[2], an_sn=231.0)])
        self.assertNotIn("birlesen", same[0])

    def test_findings_from_response_and_overlap_merge(self):
        one = {"yanit": "```json\n" + answer(
            finding("3:50", note="a", quote="x / x", confidence="medium"),
            {"t": "1:00", "end": "1:05", "type": "glitch", "note": "black", "confidence": 0.9}, summary="s1") + "\n```"}
        two = {"yanit": answer(
            finding("3:51", note="b", confidence="high"),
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
        self.assertTrue(retake["ihlal"])  # only the later slice broke the rule: the mark survives the merge

    def test_merge_of_findings_without_a_quote(self):
        early = {"an_sn": 10.0, "tur": "sorun", "not": "a", "guven": "orta", "dilim": [1]}
        late = {"an_sn": 11.0, "tur": "sorun", "not": "b", "guven": "yuksek", "dilim": [2], "ihlal": True}
        merged, = kg.birlestir([early, late])
        self.assertEqual((merged["dilim"], merged["guven"], merged["ihlal"]), ([1, 2], "yuksek", True))
        self.assertEqual(merged["birlesen"][0]["not"], "b")

    def test_markdown_report_flags_violation_and_failure(self):
        report = {"kaynak": "/x/ornek.mp4", "istek": "izle-taslak", "model": "m", "olusturma": "t",
                  "dilimler": [{"no": 1, "aralik": "0:00-4:00", "durum": "tamam", "ihlal": "run_command",
                                "ozet": "ok"},
                               {"no": 2, "aralik": "3:45-7:45", "durum": "hata", "hata": "Gemini kotası doldu."}],
                  "bulgular": [{"an": "1:00", "an_sn": 60, "tur": "glitch", "guven": "orta", "not": "a|b",
                                "dilim": [1], "dogrulama": "bekliyor", "ihlal": True}]}
        text = kg.bulgular_md(report)
        for part in ("ornek.mp4", "Uyarılar", "run_command", "kotası doldu", "1:00 (ihlal)", "a/b", "Dilim özetleri"):
            self.assertIn(part, text)


class ScoringTest(Base):
    def test_ear_score(self):
        beeps = [10.0, 30.0, 50.0]
        score = kg.puanla_kulak('{"beeps": [10.4, 31.0, 80]}', beeps)
        self.assertEqual((score["bulunan"], score["yanlis_alarm"]), (2, 1))
        self.assertAlmostEqual(score["ortalama_hata"], 0.7)
        self.assertFalse(kg.puanla_kulak("nonsense", beeps)["okunabildi"])

    def test_eye_score(self):
        cards = [(10.0, "K-1234"), (20.0, "M-5678"), (40.0, "A-1111")]
        response = json.dumps({"cards": [{"t": 11, "code": "k-1234"}, {"t": 23, "code": "M-5679"},
                                         {"t": 60, "code": "X-0000"}]})
        score = kg.puanla_goz(response, cards)
        self.assertEqual((score["dogru"], score["yanlis_okuma"], score["uydurma"]), (1, 1, 1))
        self.assertEqual(score["ortalama_hata"], 0.0)

    def test_random_moments_keep_gap(self):
        moments = kg.rastgele_anlar(random.Random(1), 6, 150, 12)
        self.assertEqual(len(moments), 6)
        self.assertTrue(all(b - a >= 12 for a, b in zip(moments, moments[1:])))
        with self.assertRaises(ValueError):
            kg.rastgele_anlar(random.Random(1), 20, 60, 12)

    def test_wav_has_beeps_where_expected(self):
        path = self.root / "t.wav"
        kg.wav_yaz(path, 3, [1.0], random.Random(2), ornekleme=8000)
        with wave.open(str(path)) as w:
            self.assertEqual((w.getnchannels(), w.getframerate(), w.getnframes()), (1, 8000, 24000))
            samples = array.array("h", w.readframes(w.getnframes()))
        if sys.byteorder == "big":
            samples.byteswap()

        def peak(start):
            return max(abs(s) for s in samples[int(start * 8000):int(start * 8000) + 800])

        self.assertGreater(peak(1.02), 3 * peak(2.0))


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
    """dinle/izle end to end with a ready-made plan and a fake agy; no ffmpeg needed."""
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
                patch.object(kg, "agy_gerekli", return_value="/fake/agy"), \
                patch.object(kg, "_caffeinate", return_value=None), \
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
        code, _, calls = self.run_inspect(respond, istek="dinle-tekrar")
        self.assertEqual((code, calls), (0, []))
        self.plan["imza"] = {"kaynak": "a.wav", "boyut": 2}  # the source changed: its old answers are not used
        self.assertEqual(self.run_inspect(respond, istek="dinle-tekrar")[2], self.BOTH)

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
                 "hata: model tanınmadı, `kontrol` çalıştır", self.BOTH),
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
        # An answer without a read of the file is not a clean slice either.
        unread = {"status": "SUCCESS", "response": answer(summary="nothing"),
                  "usage": {"input_tokens": 1, "output_tokens": 1}}
        code, output, _ = self.run_inspect(unread, soru="List the dogs.")
        self.assertEqual(code, 2)
        self.assertIn("okunmadi", output)
        self.assertEqual(self.run_inspect(answer(summary="ok"), soru="List the dogs.")[::2], (0, self.BOTH))

    def test_request_and_question_together_is_an_error(self):
        with self.assertRaises(kg.Hata):
            kg.incele("dinle", inspect_args(istek="dinle-tekrar", soru="x"))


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
        name, args = Path(command[0]).name, command[1:]
        if name in ("ffmpeg", "ffprobe"):
            return 0, f"{name} version 7.0\n"
        if args == ["--version"]:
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
        # Windows gives a pipe the local code page; an agent reads the bytes as UTF-8.
        env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0", "PYTHONDONTWRITEBYTECODE": "1"}
        for args, expected in ((["istekler"], "Ne anlatıldığını"), (["sor", "yok.wav", "?"], "bulunamadı")):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(PACK / "kulak_goz.py"), *args], env=env,
                                        capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
                self.assertIn(expected, (result.stdout + result.stderr).decode("utf-8"))


class ErrorMessageTest(Base):
    DEEP = '{"a":' * 60000 + "1" + "}" * 60000
    INFO = {"video": True, "ses": True, "sure": 3.0, "bicim": None, "sure_duzeltildi": False, "sure_tahmini": False}

    def main_error(self, *args):
        code, _, err = self.run_main(*args)
        self.assertEqual(code, 1)
        self.assertNotIn("gizli-metin", err)
        return err

    def fake_source(self):
        for name, value in (("ffmpeg_gerekli", ("ffmpeg", "ffprobe")), ("kaynak_bilgisi", self.INFO)):
            patcher = patch.object(kg, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        video = self.root / "v.mp4"
        video.write_bytes(b"x")
        (self.root / "is/video").mkdir(parents=True)
        return video

    def test_broken_text_and_findings_files_are_named_with_a_next_step(self):
        path, good = self.root / "x.txt", self.root / "iyi.txt"
        good.write_text("ne var?", encoding="utf-8")
        path.write_bytes("gizli-metin ş".encode("cp1254"))
        for args in (["--istek", path], ["--istek", good, "--tarz", path]):
            self.assertIn(f"okunamadı: {path}: UTF-8 değil. Dosyayı UTF-8",
                          self.main_error("izle", "v.mp4", "--kuru", *args))
        wrong_shape = "beklenen biçimde değil."
        for data, reason in ((b"", "boş."), (b'{"a":\n"gizli-metin', "geçerli JSON değil (satır 2)."),
                             (b'["gizli-metin"]', wrong_shape), (self.DEEP.encode(), "çok derin"),
                             (b'{"bulgular": [{"an_sn": "gizli-metin"}]}', wrong_shape), (None, "klasör.")):
            with self.subTest(reason):
                if data is None:
                    path.unlink()
                    path.mkdir()
                else:
                    path.write_bytes(data)
                message = self.main_error("kare", "v.mp4", "--bulgular", path)
                self.assertIn(f"Bulgu dosyası okunamadı: {path}: ", message)
                self.assertIn(reason, message)

    def test_a_broken_saved_plan_is_named(self):
        video, plan = self.fake_source(), self.root / "is/video/plan.json"
        plan.write_text('["gizli-metin"]', encoding="utf-8")
        self.assertIn(f"{plan}: beklenen biçimde değil. Dosyayı sil",
                      self.main_error("hazirla", video, "--is", self.root / "is"))
        plan.unlink()
        plan.mkdir()
        self.assertIn(f"{plan}: bir dosya değil, klasör.", self.main_error("hazirla", video, "--is", self.root / "is"))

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

    def test_a_full_temp_disk_and_a_closed_folder_are_named_instead_of_the_file(self):
        video = self.root / "v.mp4"
        video.write_bytes(b"x")
        full = OSError(errno.ENOSPC, "No space", str(video))
        with patch.object(kg, "motor_gerekli", return_value="agy"), \
                patch.object(kg.shutil, "copyfile", side_effect=full):
            message = self.main_error("sor", video, "ne var?", "--motor", "agy")
        self.assertIn("Geçici diskte yer aç", message)
        self.assertNotIn(str(video), message)
        message = str(kg.dosya_hatasi("Dilim planı", self.root / "yok/plan.json", PermissionError()))
        self.assertIn(f"Klasörün iznini düzelt: {self.root / 'yok'}", message)

    def test_missing_agy_and_an_unsupported_file_are_named(self):
        for name, message in (("a.wav", "agy (Antigravity CLI) bulunamadı"), ("a.mkv", "doğrudan okunmayabilir")):
            source = self.root / name
            source.write_bytes(b"x")
            with self.subTest(name=name), patch.object(kg, "arac", return_value=None):
                self.assertIn(message, self.main_error("sor", source, "ne duyuyorsun"))

    def test_an_old_frame_that_cannot_be_removed_is_a_plain_error(self):
        # Windows refuses to delete a file that another program holds open.
        video = self.fake_source()
        info = {**self.INFO, "sure": 4.0, "ses": False, "bicim": "mov", "baslangic": 0.0, "goruntu_sonu": 4.0}
        with patch.object(kg, "kaynak_bilgisi", return_value=info), \
                patch.object(Path, "unlink", side_effect=PermissionError(13, "Permission denied")):
            self.assertIn("HATA: Eski kare silinemedi",
                          self.main_error("kare", video, "2", "--is", self.root / "kareler"))

    def test_work_folder_name_for_a_file_name_that_is_not_utf8(self):
        # Linux hands such a name over with surrogates; "kare" worked with it before it used the work folder.
        folder = kg.varsayilan_is_klasoru("/kayit/ta\udce7lak.mp4")
        self.assertRegex(folder.name, r"^ta-lak-[0-9a-f]{8}$")


if __name__ == "__main__":
    unittest.main()
