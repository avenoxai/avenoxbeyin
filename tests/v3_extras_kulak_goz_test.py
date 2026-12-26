"""extras/kulak-goz: optional agy listen/watch pack. No network, no real agy; ffmpeg tests skip without it."""
import argparse
import errno
import importlib.util
import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kulak-goz"
ISTEKLER = ("dinle-tekrar", "dinle-icerik", "izle-taslak", "izle-soguk", "referans-ses", "referans-goruntu")


def load_module():
    spec = importlib.util.spec_from_file_location("kulak_goz_extras", PACK / "kulak_goz.py")
    module = importlib.util.module_from_spec(spec)
    eski = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # keep the pack free of __pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = eski
    return module


kg = load_module()
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def skills_module():
    spec = importlib.util.spec_from_file_location("v3_skills_kulak_goz", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module


def tool_line(name, path):
    return json.dumps({"event": "step_update", "step_update": {"state": "DONE", "step_type": "tool",
                       "tool_name": name, "tool_info": {"name": name, "parameters": {"Path": str(path)}}}})


def result_line(response, status="SUCCESS"):
    return json.dumps({"event": "result", "result": {"status": status, "response": response,
                       "usage": {"input_tokens": 100, "output_tokens": 20}}})


class PackShapeTest(unittest.TestCase):
    def test_pack_imports_as_skill_with_script_and_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"; vault.mkdir()
            state = Path(tmp) / "state"; state.mkdir()
            result = skills_module().import_skill(vault, state, PACK, mode="copy")
            self.assertEqual(result["conflicts"], [])
            for side in (".agents", ".claude"):
                root = vault / side / "skills/kulak-goz"
                for name in ("SKILL.md", "README.md", "SINIRLAR.md", "kulak_goz.py"):
                    self.assertTrue((root / name).is_file(), f"{side}/{name}")
                for name in ISTEKLER:
                    self.assertEqual((root / "istekler" / f"{name}.txt").read_bytes(),
                                     (PACK / "istekler" / f"{name}.txt").read_bytes(), name)

    def test_skill_front_matter_and_links(self):
        text = (PACK / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(front)
        self.assertIn("name: kulak-goz", front.group(1).splitlines())
        self.assertRegex(front.group(1), r"(?m)^description: \S")
        for trigger in ("videoyu izle", "sesi dinle", "taslağı denetle", "tekrarları bul", "kulak göz kur"):
            self.assertIn(trigger, front.group(1))
        for path in PACK.rglob("*.md"):
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", path.read_text(encoding="utf-8")):
                self.assertTrue((path.parent / target).exists(), f"{path.name}: {target}")
        for command in ("kontrol", "hazirla", "dinle", "izle", "sor", "kare", "sinav"):
            self.assertIn(f"`{command}", text, command)

    def test_no_brand_private_path_dash_or_circumflex(self):
        forbidden = re.compile(r"avenox(?!beyin)|limon|taha|/Users/|\u2014|\u2013|\u00e2|\u00c2", re.I)
        files = [p for p in PACK.rglob("*") if p.is_file() and p.suffix in (".md", ".py", ".txt")]
        files.append(Path(__file__))
        self.assertGreater(len(files), 8)
        for path in files:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if path == Path(__file__) and "forbidden = re.compile" in line:
                    continue
                self.assertIsNone(forbidden.search(line), f"{path.name}:{number}: {line}")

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
        for raw, expected in (("3:12", 192), ("1:02:03", 3723), ("3:12.5", 192.5), ("192", 192),
                              (192.5, 192.5), ("45s", 45), (" 0:07 ", 7)):
            self.assertAlmostEqual(kg.zaman_oku(raw), expected, msg=raw)
        for raw in (None, "", "abc", "1:2:3:4", True, -3, "-1:00"):
            self.assertIsNone(kg.zaman_oku(raw), raw)

    def test_time_parse_rejects_non_finite_and_reads_common_variants(self):
        for raw in ("inf", "nan", float("inf"), float("nan"), "1e400", "-inf"):
            self.assertIsNone(kg.zaman_oku(raw), raw)
        for raw, expected in (("1:02,5", 62.5), ("~0:30", 30), ("0:30?", 30), ("01:02", 62), ("62.5", 62.5)):
            self.assertAlmostEqual(kg.zaman_oku(raw), expected, msg=raw)
        part = {"no": 1, "baslangic": 0.0, "bitis": 60.0}
        found, _ = kg.bulgulari_cikar({"yanit": '{"findings": [{"t": Infinity, "type": "x"}, {"t": "inf"}]}'},
                                      part, True)
        self.assertEqual([f["an"] for f in found], [None, None])  # no crash, time just unknown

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


class PlanAndPromptTest(unittest.TestCase):
    def test_slice_plan_overlaps_and_covers(self):
        self.assertEqual(kg.dilim_plani(100, 240, 15), [(0.0, 100.0)])
        plan = kg.dilim_plani(500, 240, 15)
        self.assertEqual(plan, [(0.0, 240.0), (225.0, 465.0), (450.0, 500.0)])
        for (a0, a1), (b0, b1) in zip(plan, plan[1:]):
            self.assertEqual(a1 - b0, 15)
            self.assertEqual(b0, int(b0))
        self.assertGreater(plan[-1][1] - plan[-1][0], 15)
        for bad in ((100, 20, 0), (100, 60, 30), (100, 60, -1)):
            with self.assertRaises(kg.Hata):
                kg.dilim_plani(*bad)

    def test_short_tail_extends_the_last_slice_instead_of_costing_a_call(self):
        # A 240.6 s source used to become two slices, the second almost entirely overlap.
        self.assertEqual(kg.dilim_plani(240.6, 240, 15), [(0.0, 240.6)])
        self.assertEqual(kg.dilim_plani(270, 240, 15), [(0.0, 270.0)])
        self.assertEqual(kg.dilim_plani(271, 240, 15), [(0.0, 240.0), (225.0, 271.0)])
        self.assertEqual(kg.dilim_plani(490, 240, 15), [(0.0, 240.0), (225.0, 490.0)])
        for sure in (241, 300, 465.2, 489, 496, 1260.4, 3600):
            plan = kg.dilim_plani(sure, 240, 15)
            self.assertEqual((plan[0][0], plan[-1][1]), (0.0, float(sure)), sure)
            for (a0, a1), (b0, b1) in zip(plan, plan[1:]):
                self.assertEqual(a1 - b0, 15, sure)
            self.assertTrue(all(b - a <= 270 for a, b in plan), sure)
            self.assertGreater(plan[-1][1] - (plan[-2][1] if len(plan) > 1 else 0), 30 if len(plan) > 1 else 0, sure)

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
        with tempfile.TemporaryDirectory() as tmp:
            own = Path(tmp) / "benim.txt"
            own.write_text("# aciklama\nCount the dogs.\n", encoding="utf-8")
            self.assertEqual(kg.istek_dosyasi(str(own)), own)
            self.assertEqual(kg.istek_govdesi(own), "Count the dogs.")
            empty = Path(tmp) / "bos.txt"
            empty.write_text("# yalniz aciklama\n", encoding="utf-8")
            with self.assertRaises(kg.Hata):
                kg.istek_govdesi(empty)
            # Windows PowerShell 5.1 writes a BOM; the first comment line is still a comment.
            own.write_bytes("# aciklama\nCount the dogs.\n".encode("utf-8-sig"))
            self.assertEqual(kg.istek_govdesi(own), "Count the dogs.")
            self.assertEqual(kg.istek_aciklamasi(own), "aciklama")
            report = Path(tmp) / "bulgular.json"
            report.write_bytes(json.dumps({"bulgular": [{"an_sn": 2.0}]}).encode("utf-8-sig"))
            args = kg.ayristirici().parse_args(["kare", "v.mp4", "--bulgular", str(report)])
            with patch.object(kg, "kare_cikar", return_value=[]) as cut:
                kg.komut_kare(args)
            self.assertEqual(cut.call_args.args[1], [2.0])


class StreamAndFindingsTest(unittest.TestCase):
    def test_stream_parse_and_violation_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp); target = cwd / "dilim-01.mp4"; target.write_bytes(b"x")
            log = cwd / "log.jsonl"
            log.write_text("\n".join(["not json", tool_line("read_file", target), tool_line("read_file", target),
                                      result_line("{}")]), encoding="utf-8")
            tools, result = kg.akis_oku(log)
            self.assertEqual(len(tools), 1)
            self.assertEqual(result["status"], "SUCCESS")
            self.assertEqual(kg.ihlal_bul(tools, target, cwd), [])
            relative = [{"ad": "view_file", "parametre": {"AbsolutePath": "dilim-01.mp4"}}]
            self.assertEqual(kg.ihlal_bul(relative, target, cwd), [])
            for bad in ({"ad": "run_command", "parametre": {"CommandLine": "ffmpeg -i dilim-01.mp4"}},
                        {"ad": "read_file", "parametre": {"Path": str(cwd / "other.mp4")}},
                        {"ad": "list_dir", "parametre": {"Path": str(cwd)}}):
                self.assertEqual(len(kg.ihlal_bul([bad], target, cwd)), 1, bad)

    def test_unicode_line_separators_do_not_split_a_stream_record(self):
        # JSON may carry these characters raw; only \n ends a JSONL record.
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "log.jsonl"
            for separator in ("\u2028", "\u2029", "\x85"):
                with self.subTest(separator=hex(ord(separator))):
                    answer = "ilk" + separator + "son"
                    rows = [{"step_update": {"step_type": "tool", "tool_name": "run_command",
                                             "tool_info": {"parameters": {"CommandLine": answer}}}},
                            {"event": "result", "result": {"status": "SUCCESS", "response": answer}}]
                    log.write_bytes("\r\n".join(json.dumps(row, ensure_ascii=False) for row in rows).encode())
                    tools, result = kg.akis_oku(log)
                    self.assertEqual([tool["parametre"] for tool in tools], [{"CommandLine": answer}])
                    self.assertEqual(result, {"status": "SUCCESS", "response": answer})

    def test_file_url_with_space_and_symlinked_folder_is_not_a_violation(self):
        with tempfile.TemporaryDirectory(prefix="kg ws ") as tmp:
            cwd = Path(tmp); target = cwd / "dilim-01.mp4"; target.write_bytes(b"x")
            for value in (target.resolve().as_uri(), str(target), os.path.realpath(target)):
                self.assertEqual(kg.ihlal_bul([{"ad": "read_file", "parametre": {"Path": value}}], target, cwd), [],
                                 value)
            self.assertTrue(kg.okuma_var([{"ad": "read_file", "parametre": {"Path": target.resolve().as_uri()}}],
                                         target, cwd))
            self.assertFalse(kg.okuma_var([], target, cwd))

    def test_file_url_with_remote_netloc_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp).resolve()
            target = cwd / "dilim-01.mp4"
            target.write_bytes(b"x")
            posix_path = target.as_posix().lstrip("/")
            for remote_uri in (f"file://evil/{posix_path}", f"FILE://evil/{posix_path}",
                               f"file://evil/share/dilim-01.mp4"):
                with self.subTest(remote_uri=remote_uri):
                    self.assertIsNone(kg._yol(remote_uri, cwd))
                    arac = [{"ad": "read_file", "parametre": {"Path": remote_uri}}]
                    self.assertFalse(kg.okuma_var(arac, target, cwd))
                    self.assertEqual(len(kg.ihlal_bul(arac, target, cwd)), 1)
                    codex_arac = [{"ad": kg.CODEX_YUKLE, "parametre": {"path": remote_uri},
                                   "tamam": True, "veri": {"source_ref": "src1"}}]
                    self.assertEqual(len(kg.codex_ihlal(codex_arac, target, cwd)), 1)
            localhost_uri = f"file://localhost/{posix_path}"
            expected = os.path.normcase(os.path.realpath(target))
            self.assertEqual(kg._yol(localhost_uri, cwd), expected)
            self.assertTrue(kg.okuma_var([{"ad": "read_file", "parametre": {"Path": localhost_uri}}], target, cwd))
            if os.name == "nt":
                drive, rest = target.drive, target.as_posix()[len(target.drive):]
                drive_uri = f"file://{drive}{rest}"
                self.assertEqual(kg._yol(drive_uri, cwd), expected)
                self.assertTrue(kg.okuma_var([{"ad": "read_file", "parametre": {"Path": drive_uri}}], target, cwd))

    def test_json_extraction_tolerates_prose_and_several_fences(self):
        for text in ('Here it is:\n{"findings": [], "summary": "ok"}\nTimes are approximate {+-1s}.',
                     'I opened {dilim-01.mp4}. {"findings": [], "summary": "ok"}',
                     '```json\n{"findings": [], "summary": "ok"}\n```\nAlso:\n```json\n{"x": 1}\n```'):
            self.assertEqual(kg.json_ayikla(text), {"findings": [], "summary": "ok"}, text)
        self.assertIsNone(kg.json_ayikla("no json {here"))

    def test_answer_without_a_findings_list_is_unreadable_not_empty(self):
        part = {"no": 1, "baslangic": 0.0, "bitis": 60.0}
        for text in ('{"error": "I could not open the file"}', '{"summary": "cannot access"}'):
            self.assertEqual(kg.bulgulari_cikar({"yanit": text}, part, True), (None, None), text)
        self.assertEqual(kg.bulgulari_cikar({"yanit": '{"findings": [], "summary": "none"}'}, part, True),
                         ([], "none"))

    def test_quota_message(self):
        self.assertIsNone(kg.kota_mesaji("all good"))
        message = kg.kota_mesaji("Individual quota reached. Resets in 3h12m.")
        self.assertIn("kota", message)
        self.assertIn("Resets in 3h12m", message)

    def test_absolute_time_conversion(self):
        self.assertEqual(kg.mutlak_zaman(10, 225, 465, False), (235, "dilim_ici"))
        self.assertEqual(kg.mutlak_zaman(300, 225, 465, True), (300, "saat"))
        self.assertEqual(kg.mutlak_zaman(12, 225, 465, True), (237, "dilim_ici_cevrildi"))
        self.assertEqual(kg.mutlak_zaman(900, 225, 465, True), (900, "saat_aralik_disi"))
        self.assertEqual(kg.mutlak_zaman(300, 225, 465, False), (525, "dilim_disi"))  # 5:00 in a 4:00 slice
        found, _ = kg.bulgulari_cikar({"yanit": '{"findings": [{"t": "5:00", "type": "x"}]}'},
                                      {"no": 2, "baslangic": 225.0, "bitis": 465.0}, False)
        self.assertEqual(found[0]["zaman_notu"], "dilim_disi")

    def test_merge_keeps_what_the_other_slice_said(self):
        one = {"yanit": json.dumps({"findings": [{"t": "3:50", "type": "retake", "note": "retake A",
                                                  "quote": "alpha / alpha"}]})}
        two = {"yanit": json.dumps({"findings": [{"t": "3:52", "type": "retake", "note": "retake B",
                                                  "quote": "beta / beta"}]})}
        f1, _ = kg.bulgulari_cikar(one, {"no": 1, "baslangic": 0.0, "bitis": 240.0}, True)
        f2, _ = kg.bulgulari_cikar(two, {"no": 2, "baslangic": 225.0, "bitis": 465.0}, True)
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
        slice1 = {"no": 1, "baslangic": 0.0, "bitis": 240.0}
        slice2 = {"no": 2, "baslangic": 225.0, "bitis": 465.0}
        one = {"yanit": "```json\n" + json.dumps({"findings": [
            {"t": "3:50", "type": "retake", "note": "a", "quote": "x / x", "confidence": "medium"},
            {"t": "1:00", "end": "1:05", "type": "glitch", "note": "black", "confidence": 0.9}],
            "summary": "s1"}) + "\n```"}
        two = {"yanit": json.dumps({"findings": [
            {"t": "3:51", "type": "retake", "note": "b", "confidence": "high"},
            {"t": "5:00", "type": "privacy", "note": "window", "confidence": "low"}], "summary": "s2"}),
            "ihlal": [{"ad": "run_command"}]}
        f1, s1 = kg.bulgulari_cikar(one, slice1, True)
        f2, s2 = kg.bulgulari_cikar(two, slice2, True)
        self.assertEqual((s1, s2), ("s1", "s2"))
        self.assertEqual(f1[1]["an"], "1:00")
        self.assertEqual(f1[1]["bitis_an"], "1:05")
        self.assertEqual(f1[1]["guven"], "yuksek")
        self.assertTrue(all(f["dogrulama"] == "bekliyor" for f in f1 + f2))
        self.assertTrue(f2[0]["ihlal"])
        merged = kg.birlestir(f1 + f2)
        self.assertEqual([m["an"] for m in merged], ["1:00", "3:50", "5:00"])
        retake = merged[1]
        self.assertEqual(retake["dilim"], [1, 2])
        self.assertEqual(retake["guven"], "yuksek")
        self.assertEqual(retake["alinti"], "x / x")
        self.assertEqual(kg.bulgulari_cikar({"yanit": "no json here"}, slice1, True), (None, None))
        no_clock, _ = kg.bulgulari_cikar({"yanit": json.dumps({"findings": [{"t": "0:10", "type": "x"}]})},
                                         slice2, False)
        self.assertEqual(no_clock[0]["an_sn"], 235.0)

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


class ScoringTest(unittest.TestCase):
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
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.wav"
            kg.wav_yaz(path, 3, [1.0], random.Random(2), ornekleme=8000)
            with wave.open(str(path)) as w:
                self.assertEqual((w.getnchannels(), w.getframerate(), w.getnframes()), (1, 8000, 24000))
                data = w.readframes(w.getnframes())
            import array
            samples = array.array("h", data)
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


class FlowWithoutFfmpegTest(unittest.TestCase):
    """dinle/izle end to end with a ready-made plan and a fake agy; no ffmpeg needed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.folder = self.root / "is" / "ses"
        self.folder.mkdir(parents=True)
        slices = []
        for no, (start, end) in enumerate([(0.0, 60.0), (45.0, 100.0)], 1):
            name = f"dilim-{no:02d}.mp4"
            (self.folder / name).write_bytes(b"fake")
            slices.append({"no": no, "dosya": name, "baslangic": start, "bitis": end})
        self.plan = {"tur": "ses", "kaynak": str(self.root / "kayit.wav"), "sure": 100.0, "saatli": True,
                     "dilimler": slices, "klasor": str(self.folder)}

    def tearDown(self):
        self.tmp.cleanup()

    def run_inspect(self, responses, calls, **overrides):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(kg, "hazirla", return_value=self.plan), \
                patch.object(kg, "agy_gerekli", return_value="/fake/agy"), \
                patch.object(kg, "_caffeinate", return_value=None), \
                patch.object(kg, "agy_cagir", side_effect=fake_agy_factory(responses, calls)), \
                redirect_stdout(out), redirect_stderr(err):
            code = kg.incele("dinle", inspect_args(**overrides))
        return code, out.getvalue()

    def test_findings_written_and_rerun_skips_finished_slices(self):
        def answer(name):
            t = "0:50" if name == "dilim-01.mp4" else "0:51"
            return json.dumps({"findings": [{"t": t, "type": "retake", "note": "n", "quote": "q",
                                             "confidence": "high"}], "summary": name})
        calls = []
        code, output = self.run_inspect(answer, calls, istek="dinle-tekrar")
        self.assertEqual(code, 0, output)
        self.assertEqual(sorted(calls), ["dilim-01.mp4", "dilim-02.mp4"])
        result_dirs = [p for p in self.folder.iterdir() if p.is_dir()]
        self.assertEqual(len(result_dirs), 1)
        self.assertTrue(result_dirs[0].name.startswith("dinle-tekrar-"))
        report = json.loads((result_dirs[0] / "bulgular.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["bulgular"]), 1)  # same retake in the overlap, merged
        self.assertEqual(report["bulgular"][0]["dilim"], [1, 2])
        self.assertEqual(report["bulgular"][0]["an"], "0:50")
        self.assertEqual(report["token"], 240)
        self.assertTrue((result_dirs[0] / "bulgular.md").is_file())
        again = []
        code, _ = self.run_inspect(answer, again, istek="dinle-tekrar")
        self.assertEqual((code, again), (0, []))

    def test_style_file_with_a_bom_reaches_the_prompt_without_it(self):
        style = self.root / "tarz.txt"
        style.write_bytes("Sade kurgu.\n".encode("utf-8-sig"))
        with patch.object(kg, "istem_kur", wraps=kg.istem_kur) as build:
            self.run_inspect(json.dumps({"findings": []}), [], tarz=str(style))
        self.assertEqual(build.call_args.args[5], "Sade kurgu.")

    def test_changed_source_does_not_reuse_old_answers(self):
        ok = json.dumps({"findings": [], "summary": "none"})
        first, second = [], []
        self.plan["imza"] = {"kaynak": "a.wav", "boyut": 1}
        self.run_inspect(ok, first, istek="dinle-icerik")
        self.plan["imza"] = {"kaynak": "a.wav", "boyut": 2}
        self.run_inspect(ok, second, istek="dinle-icerik")
        self.assertEqual((len(first), len(second)), (2, 2))

    def test_quota_stops_and_partial_run_resumes(self):
        calls = []
        code, output = self.run_inspect(("Individual quota reached. Resets in 2h.", "ERROR"), calls,
                                        paralel=1, soru="List the dogs.")
        self.assertEqual(code, 2)
        self.assertEqual(calls, ["dilim-01.mp4"])  # second slice not sent after quota error
        self.assertIn("kota", output.lower())
        resumed = []
        ok = json.dumps({"findings": [], "summary": "none"})
        code, _ = self.run_inspect(ok, resumed, paralel=1, soru="List the dogs.")
        self.assertEqual((code, resumed), (0, ["dilim-01.mp4", "dilim-02.mp4"]))

    def test_unreadable_answer_is_reported_not_dropped(self):
        code, output = self.run_inspect("I could not open the file.", [], istek="izle-soguk")
        self.assertEqual(code, 2)
        report_md = next(self.folder.glob("izle-soguk-*/bulgular.md")).read_text(encoding="utf-8")
        self.assertIn("Okunamayan yanıtlar", report_md)
        self.assertIn("I could not open the file.", report_md)
        again = []  # an unreadable answer is not a finished slice: the rerun asks again
        code, _ = self.run_inspect(json.dumps({"findings": [], "summary": "ok"}), again, istek="izle-soguk")
        self.assertEqual((code, sorted(again)), (0, ["dilim-01.mp4", "dilim-02.mp4"]))

    def test_quota_error_in_result_error_field_stops_the_run(self):
        # Shape of a real agy failure: status ERROR, empty response, message in "error".
        failure = {"status": "ERROR", "response": "", "error": "Individual quota reached. Resets in 2h.",
                   "usage": {"input_tokens": 0, "output_tokens": 0}}
        calls = []
        code, output = self.run_inspect(failure, calls, paralel=1, soru="List the dogs.")
        self.assertEqual((code, calls), (2, ["dilim-01.mp4"]))
        self.assertIn("kotası doldu", output)
        calls = []
        failure = dict(failure, error="invalid model selection: model x is not recognized")
        code, output = self.run_inspect(failure, calls, paralel=1, soru="List the dogs.")
        self.assertEqual(len(calls), 2)
        self.assertIn("is not recognized", output)
        self.assertIn("hata: model tanınmadı, `kontrol` çalıştır", output)

    def test_model_flag_in_the_error_is_not_an_unsupported_mode_flag(self):
        failure = {"status": "ERROR", "response": "", "usage": {"input_tokens": 0, "output_tokens": 0}}
        for error, expected in (
                ('invalid model selection (--model "gemini-flagship" --effort "high"): not recognized', "model tanınmadı"),
                ("unknown flag: --mode", "bayrağını tanımadı"), ("flag provided but not defined: --sandbox=true", "bayrağını tanımadı")):
            with self.subTest(error=error):
                _, output = self.run_inspect(dict(failure, error=error), [], paralel=1, soru="List the dogs.")
                self.assertIn(expected, output)

    def test_success_without_reading_the_file_is_not_a_clean_slice(self):
        answer = {"status": "SUCCESS", "response": json.dumps({"findings": [], "summary": "nothing"}),
                  "usage": {"input_tokens": 1, "output_tokens": 1}}
        code, output = self.run_inspect(answer, [], soru="List the dogs.")
        self.assertEqual(code, 2)
        self.assertIn("okunmadi", output)
        again = []
        self.run_inspect(json.dumps({"findings": [], "summary": "ok"}), again, soru="List the dogs.")
        self.assertEqual(len(again), 2)

    def test_request_and_question_together_is_an_error(self):
        with self.assertRaises(kg.Hata):
            kg.incele("dinle", inspect_args(istek="dinle-tekrar", soru="x"))


class CheckCommandTest(unittest.TestCase):
    TOOLS = ("ffmpeg", "ffprobe", "agy")

    def run_check(self, which, run, model="gemini-4-neon-high"):
        out = io.StringIO()
        with patch.object(kg, "arac", side_effect=which), patch.object(kg, "calistir", side_effect=run), \
                redirect_stdout(out):
            code = kg.komut_kontrol(argparse.Namespace(json=True, model=model))
        return code, json.loads(out.getvalue())

    @staticmethod
    def fake_run(command, zaman_asimi=60):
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

    def test_all_present_reports_quota_and_model(self):
        code, payload = self.run_check(lambda n: f"/fake/{n}" if n in self.TOOLS else None, self.fake_run)
        self.assertEqual(code, 0)
        self.assertTrue(payload["ozet"]["tamam"])
        quota = next(r for r in payload["kontroller"] if r["ad"] == "oturum ve kota")
        self.assertIn("%57", quota["ayrinti"])
        self.assertEqual(next(r for r in payload["kontroller"] if r["ad"] == "model")["durum"], "tamam")

    def test_missing_ffmpeg_is_blocking_with_hint(self):
        code, payload = self.run_check(lambda n: "/fake/agy" if n == "agy" else None, self.fake_run)
        self.assertEqual(code, 1)
        self.assertIn("ffmpeg", payload["ozet"]["engel"])
        self.assertTrue(next(r for r in payload["kontroller"] if r["ad"] == "ffmpeg")["cozum"])

    def test_unknown_model_warns_without_blocking(self):
        code, payload = self.run_check(lambda n: f"/fake/{n}" if n in self.TOOLS else None, self.fake_run,
                                       model="old-model")
        self.assertEqual(code, 0)
        model = next(r for r in payload["kontroller"] if r["ad"] == "model")
        self.assertEqual(model["durum"], "uyari")
        self.assertIn("gemini-4-neon-high", model["cozum"])

    def test_logged_out_agy_is_blocking(self):
        def run(command, zaman_asimi=60):
            if command[1:] in (["usage", "--json"], ["-p", "/usage"]):
                return 1, "not signed in"
            return self.fake_run(command, zaman_asimi)
        code, payload = self.run_check(lambda n: f"/fake/{n}" if n in self.TOOLS else None, run)
        self.assertEqual(code, 1)
        self.assertIn("oturum ve kota", payload["ozet"]["engel"])

    def test_piped_output_is_utf8_on_a_legacy_code_page(self):
        # Windows gives a pipe the local code page; an agent reads the bytes as UTF-8.
        env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0", "PYTHONDONTWRITEBYTECODE": "1"}
        for args, expected in ((["istekler"], "Ne anlatıldığını"), (["sor", "yok.wav", "?"], "bulunamadı")):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(PACK / "kulak_goz.py"), *args], env=env,
                                        capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
                self.assertIn(expected, (result.stdout + result.stderr).decode("utf-8"))

    def main_error(self, *args):
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = kg.main([str(a) for a in args])
        self.assertEqual(code, 1)
        self.assertNotIn("gizli-metin", err.getvalue())
        return err.getvalue()

    DEEP = '{"a":' * 60000 + "1" + "}" * 60000

    def test_broken_text_and_findings_files_are_named_with_a_next_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, good = Path(tmp) / "x.txt", Path(tmp) / "iyi.txt"
            good.write_text("ne var?", encoding="utf-8")
            path.write_bytes("gizli-metin ş".encode("cp1254"))
            for args in (["--istek", path], ["--istek", good, "--tarz", path]):
                self.assertIn(f"okunamadı: {path}: UTF-8 değil. Dosyayı UTF-8", self.main_error("izle", "v.mp4", "--kuru", *args))
            for data, reason in ((b"", "boş."), (b'{"a":\n"gizli-metin', "geçerli JSON değil (satır 2)."),
                                 (b'["gizli-metin"]', "beklenen biçimde değil."), (self.DEEP.encode(), "çok derin"),
                                 (b'{"bulgular": [{"an_sn": "gizli-metin"}]}', "beklenen biçimde değil."), (None, "klasör.")):
                with self.subTest(reason):
                    if data is None:
                        path.unlink(); path.mkdir()
                    else:
                        path.write_bytes(data)
                    message = self.main_error("kare", "v.mp4", "--bulgular", path)
                    self.assertIn(f"Bulgu dosyası okunamadı: {path}: ", message)
                    self.assertIn(reason, message)

    def test_a_broken_saved_plan_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            video, plan = tmp / "v.mp4", tmp / "is/video/plan.json"
            video.write_bytes(b"x")
            plan.parent.mkdir(parents=True)
            with patch.object(kg, "ffmpeg_gerekli", return_value=("ffmpeg", "ffprobe")), \
                    patch.object(kg, "kaynak_bilgisi", return_value={"video": True, "ses": True, "sure": 3.0, "sure_duzeltildi": False, "sure_tahmini": False}):
                plan.write_text('["gizli-metin"]', encoding="utf-8")
                self.assertIn(f"{plan}: beklenen biçimde değil. Dosyayı sil", self.main_error("hazirla", video, "--is", tmp / "is"))
                plan.unlink()
                plan.mkdir()
                self.assertIn(f"{plan}: bir dosya değil, klasör.", self.main_error("hazirla", video, "--is", tmp / "is"))

    def test_a_reused_plan_or_saved_answer_is_blamed_only_for_its_own_fault(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(kg, "ffmpeg_gerekli", return_value=("ffmpeg", "ffprobe")), \
                patch.object(kg, "kaynak_bilgisi", return_value={"video": True, "ses": True, "sure": 3.0, "bicim": None, "sure_duzeltildi": False,
                                                                   "sure_tahmini": False}), \
                patch.object(kg, "motor_gerekli", return_value="agy"), \
                patch.object(kg, "tek_cagri", side_effect=AssertionError("ücretli çağrı")):
            tmp = Path(tmp).resolve()
            video, folder = tmp / "v.mp4", tmp / "is/video"
            video.write_bytes(b"x")
            folder.mkdir(parents=True)
            (folder / "dilim-01.mp4").write_bytes(b"x")
            info, plan = video.stat(), folder / "plan.json"
            part = {"no": 1, "dosya": "dilim-01.mp4", "baslangic": 0.0, "bitis": 3.0, "boyut": 1}
            good = {"tur": "video", "kaynak": str(video), "sure": 3.0, "saatli": False, "dilimler": [part],
                    "imza": {"kaynak": str(video), "boyut": info.st_size, "degisim": info.st_mtime_ns, "ayar": kg.AYAR_VIDEO}}
            args = ("izle", video, "--is", tmp / "is", "--motor", "agy")
            plan.write_text(json.dumps(good), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out), self.assertRaisesRegex(AssertionError, "ücretli"):
                kg.main([str(a) for a in args])
            answer = next(folder.glob("izle-*")) / "cevap-01.json"
            answer.write_text('{"durum": "tamam", "yanit": "{\\"findings\\": []}", "kullanim": {"input_tokens": "5"}}',
                              encoding="utf-8")
            with redirect_stdout(out), redirect_stderr(out):
                code = kg.main([str(a) for a in args])
            self.assertFalse(code, out.getvalue())  # a number written as text is still a usable saved answer
            for text in ('{"durum": "tamam", "yanit": "{\\"findings\\": []}", "kullanim": {"input_tokens": "x"}}',
                         '{"durum": "tamam", "yanit": "{\\"findings\\": []}", "kullanim": [1]}',
                         '{"durum": "tamam", "yanit": "{\\"findings\\": []}", "ihlal": "gizli-metin"}', "[]", self.DEEP):
                answer.write_text(text, encoding="utf-8")
                message = self.main_error(*args)
                self.assertIn(f"Kayıtlı cevap okunamadı: {answer}", message)
                self.assertNotIn(" sil", message)
                self.assertEqual(answer.read_text(encoding="utf-8"), text)
            for text in (json.dumps({k: v for k, v in good.items() if k != "saatli"}),
                         json.dumps({**good, "dilimler": [{k: v for k, v in part.items() if k != "baslangic"}]}), self.DEEP):
                plan.write_text(text, encoding="utf-8")
                message = self.main_error(*args)
                self.assertIn(f"Dilim planı okunamadı: {plan}", message)
                self.assertNotIn(str(answer), message)
                self.assertEqual(plan.read_text(encoding="utf-8"), text)

    def test_a_full_temp_disk_and_a_closed_folder_are_named_instead_of_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp).resolve() / "v.mp4"
            video.write_bytes(b"x")
            full = OSError(errno.ENOSPC, "No space", str(video))
            with patch.object(kg, "motor_gerekli", return_value="agy"), patch.object(kg.shutil, "copyfile", side_effect=full):
                message = self.main_error("sor", video, "ne var?", "--motor", "agy")
            self.assertIn("Geçici diskte yer aç", message)
            self.assertNotIn(str(video), message)
            message = str(kg.dosya_hatasi("Dilim planı", Path(tmp) / "yok/plan.json", PermissionError()))
            self.assertIn(f"Klasörün iznini düzelt: {Path(tmp) / 'yok'}", message)

    def test_missing_agy_through_main_prints_turkish_error(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "a.wav"; audio.write_bytes(b"x")
            with patch.object(kg, "arac", return_value=None), redirect_stderr(err):
                code = kg.main(["sor", str(audio), "ne duyuyorsun"])
        self.assertEqual(code, 1)
        self.assertIn("agy (Antigravity CLI) bulunamadı", err.getvalue())


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe yok")
class FfmpegTest(unittest.TestCase):
    def test_prepare_audio_wraps_clock_video_and_reuses_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            audio = tmp / "kayit.wav"
            kg.wav_yaz(audio, 70, [5.0, 50.0], random.Random(3), ornekleme=8000)
            with redirect_stdout(io.StringIO()):
                plan = kg.hazirla(audio, tmp / "is", "ses", {"dilim": 40, "ortusme": 10})
            self.assertEqual([(d["baslangic"], d["bitis"]) for d in plan["dilimler"]], [(0.0, 40.0), (30.0, 70.0)])
            self.assertTrue(plan["saatli"])
            for part in plan["dilimler"]:
                path = Path(plan["klasor"]) / part["dosya"]
                info = kg.kaynak_bilgisi(path)
                self.assertTrue(info["video"] and info["ses"])
                self.assertAlmostEqual(info["sure"], part["bitis"] - part["baslangic"], delta=1.1)
                self.assertLess(part["boyut"], kg.BOYUT_SINIRI)
            saved = json.loads((Path(plan["klasor"]) / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["dilimler"]), 2)
            out = io.StringIO()
            with redirect_stdout(out):
                kg.hazirla(audio, tmp / "is", "ses", {"dilim": 40, "ortusme": 10})
            self.assertIn("yeniden kullanıldı", out.getvalue())
            self.assertEqual(sorted(p.name for p in Path(plan["klasor"]).iterdir()),
                             ["dilim-01.mp4", "dilim-02.mp4", "plan.json"])

    def test_interrupted_reprepare_never_reuses_a_stale_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            audio = tmp / "kayit.wav"
            kg.wav_yaz(audio, 70, [], random.Random(5), ornekleme=8000)
            first = kg.hazirla(audio, tmp / "is", "ses", {"dilim": 40, "ortusme": 10}, sessiz=True)
            real = kg._ffmpeg
            calls = []

            def stop_on_second(*a, **k):
                calls.append(1)
                if len(calls) == 2:
                    raise KeyboardInterrupt
                return real(*a, **k)
            with patch.object(kg, "_ffmpeg", side_effect=stop_on_second), self.assertRaises(KeyboardInterrupt):
                kg.hazirla(audio, tmp / "is", "ses", {"dilim": 30, "ortusme": 10}, sessiz=True)
            out = io.StringIO()
            with redirect_stdout(out):
                again = kg.hazirla(audio, tmp / "is", "ses", {"dilim": 40, "ortusme": 10})
            self.assertNotIn("yeniden kullanıldı", out.getvalue())
            path = Path(again["klasor"]) / "dilim-01.mp4"
            self.assertAlmostEqual(kg.kaynak_bilgisi(path)["sure"], 40, delta=1.1)
            self.assertEqual(again["dilimler"], first["dilimler"])

    def test_card_video_prepare_with_clock_and_frame_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bed = tmp / "bed.wav"
            kg.wav_yaz(bed, 12, [], random.Random(4), ornekleme=8000)
            video = tmp / "kartlar.mp4"
            kg.kart_videosu(video, 12, [(4.0, "K-1234")], bed, tmp / "log.txt", en=320, boy=180, fps=5)
            with redirect_stdout(io.StringIO()):
                plan = kg.hazirla(video, tmp / "is", None, {"saat": True})
            self.assertEqual(plan["tur"], "video")
            self.assertTrue(plan["saatli"])
            frames = kg.kare_cikar(video, [5.0], tmp / "kareler", cevre=1.0)
            self.assertEqual([f["an"] for f in frames], ["0:04", "0:05", "0:06"])
            self.assertTrue(all(Path(f["dosya"]).stat().st_size > 0 for f in frames))
            with self.assertRaises(kg.Hata):
                kg.hazirla(bed, tmp / "is2", "video")

    def test_frame_after_the_last_picture_is_the_last_picture(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for fps, sound, kind in ((30, 4.1, "mp4"), (5, 4.1, "mp4"), (1, 4.1, "mp4"), (5, 7, "mp4"),
                                     (5, 10, "mp4"), (5, 30, "mkv")):  # mkv: süre akışta değil, etikette
                with self.subTest(fps=fps, sound=sound, kind=kind):
                    video = tmp / f"v{fps}-{sound}.{kind}"
                    code, out = kg.calistir([
                        kg.arac("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=s=160x120:r={fps}:d=4",
                        "-f", "lavfi", "-i", f"sine=d={sound}", "-c:v", "mpeg4", "-c:a", "aac", str(video)])
                    self.assertEqual(code, 0, out)
                    frames = kg.kare_cikar(video, [2.0, sound], tmp / f"k{fps}-{sound}")
                    self.assertEqual(len(frames), 2)
                    self.assertTrue(all(Path(f["dosya"]).stat().st_size > 0 for f in frames))
                    self.assertNotEqual(Path(frames[0]["dosya"]).read_bytes(), Path(frames[1]["dosya"]).read_bytes())
                    last = kg.kare_cikar(video, [3.99 - 1 / fps], tmp / f"s{fps}-{sound}")[0]["dosya"]
                    self.assertEqual(Path(last).read_bytes(), Path(frames[1]["dosya"]).read_bytes())

    def test_last_picture_far_behind_an_unknown_end_is_still_found(self):
        # The container does not say where the picture ends; the last frame is 26 seconds before the asked time.
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "v.mkv"
            code, out = kg.calistir([
                kg.arac("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x120:r=5:d=4",
                "-f", "lavfi", "-i", "sine=d=30", "-c:v", "mpeg4", "-c:a", "aac", str(video)])
            self.assertEqual(code, 0, out)
            video.write_bytes(video.read_bytes().replace(b"DURATION", b"DURATIOX"))
            self.assertIsNone(kg.kaynak_bilgisi(video)["goruntu_sonu"])
            found = kg.kare_cikar(video, [30.0], Path(tmp) / "k")[0]["dosya"]
            last = kg.kare_cikar(video, [3.79], Path(tmp) / "s")[0]["dosya"]
            self.assertEqual(Path(found).read_bytes(), Path(last).read_bytes())

    def test_an_old_frame_that_cannot_be_removed_is_a_plain_error(self):
        # Windows refuses to delete a file that another program holds open.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "v.mp4").write_bytes(b"x")
            info = {"sure": 4.0, "video": True, "ses": False, "bicim": "mov", "baslangic": 0.0, "goruntu_sonu": 4.0}
            err = io.StringIO()
            with patch.object(kg, "ffmpeg_gerekli", return_value=("ffmpeg", "ffprobe")), \
                    patch.object(kg, "kaynak_bilgisi", return_value=info), \
                    patch.object(Path, "unlink", side_effect=PermissionError(13, "Permission denied")), \
                    redirect_stderr(err):
                code = kg.main(["kare", str(tmp / "v.mp4"), "2", "--is", str(tmp / "kareler")])
        self.assertEqual(code, 1)
        self.assertIn("HATA: Eski kare silinemedi", err.getvalue())

    def test_frames_go_to_the_work_folder_not_the_current_one(self):
        # The skill runs the command from the vault root; full frames of an unpublished video must not land there.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            vault, home, video = tmp / "kasa", tmp / "ev", tmp / "taslak video.mp4"
            vault.mkdir()
            home.mkdir()
            code, out = kg.calistir([kg.arac("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                                     "testsrc=s=160x120:r=5:d=4", "-c:v", "mpeg4", str(video)])
            self.assertEqual(code, 0, out)

            def run(*extra):
                done = subprocess.run([sys.executable, str(PACK / "kulak_goz.py"), "kare", str(video), "0:02", "--json", *extra],
                                      cwd=vault, capture_output=True, text=True, encoding="utf-8", timeout=120,
                                      stdin=subprocess.DEVNULL,
                                      env=inherited_env(HOME=str(home), USERPROFILE=str(home),
                                                        PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8"))
                self.assertEqual(done.returncode, 0, done.stderr)
                return Path(json.loads(done.stdout)[0]["dosya"]).resolve()

            frame = run()
            self.assertEqual(list(vault.iterdir()), [])
            self.assertTrue(frame.is_file())
            self.assertEqual((frame.parent.name, frame.parents[2]), ("kareler", home / "kulak-goz-is"))
            self.assertEqual(run("--is", str(tmp / "secilen")).parent, tmp / "secilen")
            self.assertEqual(run("--is=~/secilen").parent, home / "secilen")  # the shell leaves this ~ as it is
            self.assertEqual(list(vault.iterdir()), [])

    def test_work_folder_name_for_a_file_name_that_is_not_utf8(self):
        # Linux hands such a name over with surrogates; "kare" worked with it before it used the work folder.
        folder = kg.varsayilan_is_klasoru("/kayit/ta\udce7lak.mp4")
        self.assertRegex(folder.name, r"^ta-lak-[0-9a-f]{8}$")

    def test_ask_rejects_unsupported_or_large_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            odd = Path(tmp) / "a.mkv"; odd.write_bytes(b"x")
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(kg.main(["sor", str(odd), "?"]), 1)
            self.assertIn("doğrudan okunmayabilir", err.getvalue())


if __name__ == "__main__":
    unittest.main()
