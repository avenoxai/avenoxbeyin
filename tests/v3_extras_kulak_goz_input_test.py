"""extras/kulak-goz: only real media is sliced, declared duration is bounded, agy never gets the original.

Offline tests stub ffprobe/ffmpeg/agy and run everywhere; the ffmpeg tests build real hostile inputs
and skip without ffmpeg. No network, no real agy.
"""
import importlib.util
import io
import json
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "extras/kulak-goz/kulak_goz.py"


def load_module():
    spec = importlib.util.spec_from_file_location("kulak_goz_input", SCRIPT)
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


class SlicingStarted(Exception):
    pass


class FakeMedia:
    """Stands in for ffprobe and ffmpeg: the source reports `format_name` and `duration`; slices
    after `real_slices` or listed in `gap_slices` come out without any stream, like ffmpeg past the
    real end of a file or over a stretch of a recording with no frames. `last_packet` is the time of
    the source's last packet (None: the source tail cannot be read)."""

    def __init__(self, source, format_name="mov,mp4,m4a,3gp,3g2,mj2", duration="500.0", real_slices=99,
                 refuse_slicing=False, gap_slices=(), last_packet=1e9):
        self.source = str(source)
        self.format_name, self.duration = format_name, duration
        self.real_slices, self.refuse_slicing = real_slices, refuse_slicing
        self.gap_slices, self.last_packet = set(gap_slices), last_packet
        self.probes, self.slices, self.tail_probes = [], [], []

    def calistir(self, komut, zaman_asimi=60):
        target = komut[-1]
        self.probes.append(list(komut))
        if target == self.source:
            return 0, json.dumps({"format": {"format_name": self.format_name, "duration": self.duration},
                                  "streams": [{"codec_type": "video"}, {"codec_type": "audio"}]})
        no = int(Path(target).stem.split("-")[1])
        streams = ([] if no > self.real_slices or no in self.gap_slices else
                   [{"codec_type": "video", "nb_frames": "40"}, {"codec_type": "audio", "nb_frames": "90"}])
        return 0, json.dumps({"streams": streams})

    def ffmpeg(self, komut, gunluk, zaman_asimi):
        if self.refuse_slicing:
            raise SlicingStarted(komut)
        self.slices.append(list(komut))
        Path(komut[-1]).write_bytes(b"slice")
        return 0

    def packet_after(self, ffprobe, kaynak, bicim, akis, esik, zaman_asimi=120):
        self.tail_probes.append((str(kaynak), bicim, akis, esik))
        return None if self.last_packet is None else esik <= self.last_packet

    def patches(self):
        return (patch.object(kg, "ffmpeg_gerekli", return_value=("/fake/ffmpeg", "/fake/ffprobe")),
                patch.object(kg, "calistir", side_effect=self.calistir),
                patch.object(kg, "_ffmpeg", side_effect=self.ffmpeg),
                patch.object(kg, "_kaynakta_paket_var", side_effect=self.packet_after))


def run_main(argv, fake):
    out, err = io.StringIO(), io.StringIO()
    with ExitStack() as stack:
        for p in fake.patches():
            stack.enter_context(p)
        stack.enter_context(redirect_stdout(out))
        stack.enter_context(redirect_stderr(err))
        code = kg.main(argv)
    return code, out.getvalue(), err.getvalue()


class FakeProbe:
    """Stands in for the streaming ffprobe that reads packet times from the source."""

    def __init__(self, lines, code=0):
        self.argv, self.lines, self.code, self.killed = None, lines, code, False

    def __call__(self, argv, **kwargs):
        self.argv = list(argv)
        self.stdout = io.StringIO("".join(line + "\n" for line in self.lines))
        return self

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return -9 if self.killed else self.code


class MediaInputOfflineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()  # hazirla resolves the source; the fake matches on it
        self.source = self.root / "indirilen.mp4"
        self.source.write_bytes(b"not really parsed by the fake")

    def tearDown(self):
        self.tmp.cleanup()

    def test_playlist_and_script_inputs_are_refused_before_any_slice(self):
        for name in ("concat", "hls", "hls,applehttp", "dash", "ffmetadata", "image2", "imf", "avisynth"):
            with self.subTest(format_name=name):
                fake = FakeMedia(self.source, format_name=name, refuse_slicing=True)
                code, _, err = run_main(["hazirla", str(self.source), "--is", str(self.root / name),
                                         "--tur", "video"], fake)
                self.assertEqual(code, 1, err)
                self.assertIn("HATA", err)
                self.assertEqual(fake.slices, [])

    def test_every_source_read_pins_the_probed_demuxer_and_file_protocol(self):
        fake = FakeMedia(self.source, duration="500.0")
        code, _, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "video"], fake)
        self.assertEqual(code, 0, err)
        source_probe = next(k for k in fake.probes if k[-1] == str(self.source))
        self.assertIn("-protocol_whitelist", source_probe)
        self.assertEqual(source_probe[source_probe.index("-protocol_whitelist") + 1], "file")
        self.assertEqual(len(fake.slices), 3)
        for komut in fake.slices:
            i = komut.index(str(self.source))
            self.assertEqual(komut[i - 1], "-i")
            options = komut[:i - 1]
            self.assertEqual(options[options.index("-f") + 1], "mov")
            self.assertEqual(options[options.index("-protocol_whitelist") + 1], "file")

    def test_audio_slices_pin_the_demuxer_too(self):
        fake = FakeMedia(self.source, format_name="wav", duration="40.0")
        with patch.object(kg, "ffmpeg_boru", return_value=0):
            code, _, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "ses"],
                                    fake)
        self.assertEqual(code, 0, err)
        komut = fake.slices[0]
        i = komut.index(str(self.source))
        self.assertEqual(komut[i - 2:i], ["wav", "-i"])
        self.assertIn("-protocol_whitelist", komut[:i])

    def test_absurd_declared_duration_is_refused_without_slicing(self):
        fake = FakeMedia(self.source, duration="30000000.0", refuse_slicing=True)  # about a year
        started = time.monotonic()
        code, _, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "video"], fake)
        self.assertEqual(code, 1, err)
        self.assertIn("HATA", err)
        self.assertLess(time.monotonic() - started, 10)

    def test_slice_count_is_capped_for_every_caller(self):
        with self.assertRaises(kg.Hata):
            kg.dilim_plani(10_000_000, 240, 15)
        with self.assertRaises(kg.Hata):
            kg.dilim_plani(80_000, 30, 0)
        for bad in (float("nan"), float("inf"), -5.0, 0.0):
            with self.subTest(sure=bad), self.assertRaises(kg.Hata):
                kg.dilim_plani(bad, 240, 15)
        self.assertEqual(len(kg.dilim_plani(24 * 3600, 240, 15)), 384)

    def test_non_finite_or_empty_duration_is_not_a_media_file(self):
        for value in ("nan", "inf", "-inf", "0", "-3"):
            with self.subTest(duration=value):
                fake = FakeMedia(self.source, duration=value)
                with ExitStack() as stack, self.assertRaises(kg.Hata):
                    for p in fake.patches():
                        stack.enter_context(p)
                    kg.kaynak_bilgisi(self.source)

    def test_slicing_stops_where_the_source_really_ends(self):
        # Declares 1 h 23 min (inside the cap) but holds one slice of real content.
        fake = FakeMedia(self.source, duration="5000.0", real_slices=1, last_packet=200.0)
        code, out, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "video"],
                                  fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(fake.slices), 2)
        plan = json.loads((self.root / "is" / "video" / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual([d["dosya"] for d in plan["dilimler"]], ["dilim-01.mp4"])
        self.assertEqual(plan["dilimler"][-1]["ortusme_sonra"], 0.0)
        self.assertEqual(plan["sure"], 240.0)
        self.assertFalse((self.root / "is" / "video" / "dilim-02.mp4").exists())
        self.assertIn("1 dilim", out)
        # The end is confirmed on the source itself, read through the same pinned demuxer.
        self.assertEqual({(k, b, a, e) for k, b, a, e in fake.tail_probes},
                         {(str(self.source), "mov", "v:0", 225.0), (str(self.source), "mov", "a:0", 225.0)})

    def test_decoder_warnings_after_the_json_do_not_hide_the_answer(self):
        fake = FakeMedia(self.source, format_name="mpegts", gap_slices=(2,))
        probe = fake.calistir

        def calistir(komut, zaman_asimi=60):
            code, text = probe(komut, zaman_asimi)
            return code, text + "\n[h264 @ 0x1] non-existing PPS 0 referenced\n[h264 @ 0x1] {no frame!}\n"

        fake.calistir = calistir
        code, _, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "video"], fake)
        self.assertEqual(code, 0, err)
        plan = json.loads((self.root / "is" / "video" / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["sure"], 500.0)
        self.assertEqual([d["no"] for d in plan["dilimler"]], [1, 3])  # the empty second slice is still seen as empty
        for text in ("", "[h264 @ 0x1] no frame!\n", "{", "[]"):
            with self.subTest(text=text), patch.object(kg, "ffmpeg_gerekli", return_value=("f", "p")), \
                    patch.object(kg, "calistir", return_value=(0, text)), self.assertRaises(kg.Hata):
                kg.kaynak_bilgisi(self.source)

    def raw_audio(self, packets, duration="726.4", source_format="mp3"):
        """A raw audio source whose length ffprobe can only guess, prepared once; (plan, output, probes)."""
        fake = FakeMedia(self.source, format_name=source_format, duration=duration)
        probe = fake.calistir

        def calistir(komut, zaman_asimi=60):
            if "packet=pts_time,duration_time" in komut:
                fake.probes.append(list(komut))
                return packets
            return probe(komut, zaman_asimi)

        fake.calistir = calistir
        with patch.object(kg, "ffmpeg_boru", return_value=0):
            code, out, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "ses"],
                                      fake)
        self.assertEqual(code, 0, err)
        plan = json.loads((self.root / "is" / "ses" / "plan.json").read_text(encoding="utf-8"))
        return plan, out, fake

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

    def test_a_right_estimate_keeps_the_plan_and_an_unreadable_one_is_said(self):
        plan, out, _ = self.raw_audio((0, "726.400000,0.020000\n"))
        self.assertEqual((plan["sure"], "sure" in plan["imza"]), (726.4, False))
        self.assertNotIn("tahmin", out)
        for packets in ((None, ""), (1, "0.0,0.02\n"), (0, "N/A,N/A\n")):
            with self.subTest(packets=packets):
                (self.root / "is" / "ses" / "plan.json").unlink()
                plan, out, _ = self.raw_audio(packets)
                self.assertEqual(plan["sure"], 726.4)
                self.assertIn("12:06 bir tahmin", out)

    def test_a_gap_in_the_recording_does_not_end_slicing(self):
        # Idle screen without a mic: slice 2 has no frames, real content follows it.
        fake = FakeMedia(self.source, duration="800.0", gap_slices={2}, last_packet=790.0)
        code, out, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "video"],
                                  fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(fake.slices), 4)
        plan = json.loads((self.root / "is" / "video" / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual([d["dosya"] for d in plan["dilimler"]], ["dilim-01.mp4", "dilim-03.mp4", "dilim-04.mp4"])
        self.assertEqual(plan["sure"], 800.0)
        self.assertEqual(plan["dilimler"][-1]["bitis"], 800.0)
        self.assertFalse((self.root / "is" / "video" / "dilim-02.mp4").exists())  # no agy call on nothing
        self.assertNotIn("önce bitiyor", out)
        self.assertIn("atlandı", out)

    def test_an_unreadable_source_tail_is_not_taken_as_the_end(self):
        fake = FakeMedia(self.source, duration="2000.0", real_slices=1, last_packet=None)
        with patch.object(kg, "ffmpeg_boru", return_value=0):
            code, out, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "ses"],
                                      fake)
        self.assertEqual(code, 0, err)
        plan = json.loads((self.root / "is" / "ses" / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual([d["dosya"] for d in plan["dilimler"]], ["dilim-01.mp4"])
        self.assertEqual(len(fake.slices), 4)  # every planned slice was tried
        # audio only for `dinle`, and an unreadable tail is read once, not once per empty slice
        self.assertEqual([a for _, _, a, _ in fake.tail_probes], ["a:0"])
        self.assertEqual(plan["dilimler"][-1]["ortusme_sonra"], 0.0)
        self.assertEqual(plan["sure"], plan["dilimler"][-1]["bitis"])

    def test_source_tail_probe_is_pinned_seeks_and_stops_at_the_first_later_packet(self):
        bilgi = {"bicim": "matroska", "baslangic": 1.4}
        probe = FakeProbe(["0.000000,N/A", "4.900000,4.800000", "N/A,506.200000", "507.000000,507.000000"])
        with patch.object(kg.subprocess, "Popen", side_effect=probe):
            self.assertFalse(kg._kaynak_bitti_mi("/fake/ffprobe", self.source, bilgi, "ses", 225))
        argv = probe.argv
        i = argv.index(str(self.source))
        self.assertEqual(argv[i - 1], "-i")
        self.assertEqual(argv[argv.index("-f") + 1], "matroska")
        self.assertEqual(argv[argv.index("-protocol_whitelist") + 1], "file")
        self.assertEqual(argv[argv.index("-read_intervals") + 1], "226.400%")  # ffmpeg's -ss is from start_time
        self.assertEqual(argv[argv.index("-select_streams") + 1], "a:0")
        self.assertTrue(probe.killed)  # no need to read the rest of a long recording
        for lines, code, expected in ((["0.000000,N/A", "4.900000,4.800000"], 0, False),
                                      (["0.000000,N/A"], 1, None), ([], 0, False)):
            with self.subTest(lines=lines, code=code):
                with patch.object(kg.subprocess, "Popen", side_effect=FakeProbe(lines, code)):
                    self.assertIs(kg._kaynakta_paket_var("/fake/ffprobe", self.source, "matroska", "v:0", 225.0),
                                  expected)


def fake_agy(calls, write_in_place=True):
    def run(komut, cwd, log, err, zaman_asimi):
        workspace = Path(cwd)
        target = next(p for p in workspace.iterdir() if p.name.startswith("girdi"))
        calls.append({"komut": list(komut), "dosya": target, "stat": target.stat()})
        events = [{"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "read_file",
                                                          "tool_info": {"parameters": {"Path": str(target)}}}}]
        if write_in_place:
            with open(target, "r+b") as handle:  # a write tool that edits the file in place
                handle.truncate(0)
                handle.write(b"overwritten by the model")
            events.append({"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "write_file",
                                                                  "tool_info": {"parameters": {"Path": str(target)}}}})
        events.append({"event": "result", "result": {"status": "SUCCESS", "response": "cevap metni"}})
        Path(log).write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
        Path(err).write_text("", encoding="utf-8")
        return 0
    return run


class AskKeepsTheOriginalTest(unittest.TestCase):
    ORIGINAL = b"\x00\x00\x00\x18ftypmp42" + b"USER-VIDEO" * 64

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = Path(self.tmp.name) / "dugun.mp4"
        self.original.write_bytes(self.ORIGINAL)

    def tearDown(self):
        self.tmp.cleanup()

    def ask(self, calls, write_in_place=True, extra=()):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(kg, "arac", side_effect=lambda ad: "/fake/agy" if ad == "agy" else None), \
                patch.object(kg, "agy_cagir", side_effect=fake_agy(calls, write_in_place)), \
                redirect_stdout(out), redirect_stderr(err):
            code = kg.main(["sor", str(self.original), "Bu videoda ne var?", *extra])
        return code, out.getvalue(), err.getvalue()

    def test_agy_works_on_a_copy_and_a_write_cannot_reach_the_original(self):
        calls = []
        code, out, err = self.ask(calls)
        self.assertEqual(self.original.read_bytes(), self.ORIGINAL)
        self.assertEqual(len(calls), 1)
        original_stat = self.original.stat()
        self.assertFalse((calls[0]["stat"].st_ino, calls[0]["stat"].st_dev)
                         == (original_stat.st_ino, original_stat.st_dev))
        # A tool call other than reading the given file makes the answer a failure, not a warning.
        self.assertEqual(code, 2)
        self.assertNotIn("cevap metni", out)
        self.assertIn("write_file", err)

    def test_violation_is_a_failure_in_json_output_too(self):
        calls = []
        code, out, err = self.ask(calls, extra=("--json",))
        self.assertEqual(code, 2)
        payload = json.loads(out)
        self.assertEqual(payload["durum"], "ihlal")
        self.assertIsNone(payload["yanit"])
        self.assertNotIn("cevap metni", out)
        self.assertIn("1 agy çağrısı", err)

    def test_violation_hides_the_answer_even_when_the_file_was_not_read(self):
        def write_only(komut, cwd, log, err, zaman_asimi):
            target = next(p for p in Path(cwd).iterdir() if p.name.startswith("girdi"))
            events = [{"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "write_file",
                                                              "tool_info": {"parameters": {"Path": str(target)}}}},
                      {"event": "result", "result": {"status": "SUCCESS", "response": "cevap metni"}}]
            Path(log).write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
            Path(err).write_text("", encoding="utf-8")
            return 0

        out, err = io.StringIO(), io.StringIO()
        with patch.object(kg, "arac", side_effect=lambda ad: "/fake/agy" if ad == "agy" else None), \
                patch.object(kg, "agy_cagir", side_effect=write_only), \
                redirect_stdout(out), redirect_stderr(err):
            code = kg.main(["sor", str(self.original), "Bu videoda ne var?", "--json"])
        self.assertEqual(code, 2)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["durum"], "okunmadi")
        self.assertTrue(payload["ihlal"])
        self.assertIsNone(payload["yanit"])
        self.assertNotIn("cevap metni", out.getvalue())

    def test_json_output_routes_notices_to_stderr_including_long_audio(self):
        audio = Path(self.tmp.name) / "uzun.wav"
        audio.write_bytes(b"RIFF" + b"\x00" * 64)
        calls = []
        out, err = io.StringIO(), io.StringIO()
        with patch.object(kg, "arac", side_effect=lambda ad: f"/fake/{ad}" if ad in ("agy", "ffprobe") else None), \
                patch.object(kg, "kaynak_bilgisi", return_value={"sure": 120.0, "ses": True, "video": False}), \
                patch.object(kg, "agy_cagir", side_effect=fake_agy(calls, write_in_place=False)), \
                redirect_stdout(out), redirect_stderr(err):
            code = kg.main(["sor", str(audio), "Bu seste ne var?", "--json"])
        self.assertEqual(code, 0, err.getvalue())
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["durum"], "tamam")
        self.assertEqual(payload["yanit"], "cevap metni")
        self.assertIn("75 saniyeden uzun", err.getvalue())
        self.assertIn("1 agy çağrısı", err.getvalue())

    def test_clean_read_still_answers(self):
        calls = []
        code, out, err = self.ask(calls, write_in_place=False)
        self.assertEqual(code, 0, err)
        self.assertIn("1 agy çağrısı", out)
        self.assertIn("cevap metni", out)
        self.assertEqual(self.original.read_bytes(), self.ORIGINAL)

    def test_agy_runs_in_plan_mode_with_its_sandbox(self):
        calls = []
        self.ask(calls, write_in_place=False)
        komut = calls[0]["komut"]
        p = komut.index("-p")
        self.assertEqual(p, len(komut) - 2)  # the prompt is the value of -p; no flag after it
        self.assertEqual(komut[komut.index("--mode") + 1], "plan")
        self.assertLess(komut.index("--mode"), p)
        self.assertLess(komut.index("--sandbox"), p)
        for agy in ("/bin/agy", "C:/tools/agy.cmd"):
            built = kg.agy_komutu(agy, "m", "soru", 900)
            self.assertEqual(built[built.index("--mode") + 1], "plan")
            self.assertIn("--sandbox", built[:built.index("-p")])


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe yok")
class MediaInputFfmpegTest(unittest.TestCase):
    """Real hostile files through the real command."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def ffmpeg(self, *args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, timeout=120,
                       stdin=subprocess.DEVNULL, env=inherited_env())

    def private_clip(self, path):
        self.ffmpeg("-f", "lavfi", "-i", "color=c=0x12AB34:s=160x120:r=4:d=5", "-f", "lavfi", "-i",
                    "sine=frequency=1234:duration=5", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "mp2" if path.suffix == ".ts" else "aac", str(path))

    def prepare(self, carrier, work):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = kg.main(["hazirla", str(carrier), "--is", str(work), "--tur", "video"])
        return code, err.getvalue()

    def test_concat_script_or_playlist_cannot_pull_another_recording_into_a_slice(self):
        private_ts = self.root / "Movies" / "kayit.ts"
        private_ts.parent.mkdir()
        self.private_clip(private_ts)
        self.private_clip(self.downloads / "ozel.mp4")
        concat = self.downloads / "video.mp4"
        concat.write_text("ffconcat version 1.0\nfile ozel.mp4\nduration 5\n", encoding="utf-8")
        playlist = self.downloads / "yayin.m3u8"
        playlist.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:5,\n{private_ts}\n#EXT-X-ENDLIST\n",
                            encoding="utf-8")
        for carrier in (concat, playlist):
            with self.subTest(carrier=carrier.name):
                work = self.root / ("is-" + carrier.stem)
                code, err = self.prepare(carrier, work)
                self.assertEqual(code, 1, err)
                self.assertFalse(list(work.rglob("dilim-*.mp4")))

    def crafted_mkv(self, declared_ms):
        base = self.root / "base.mkv"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=size=160x120:rate=4:duration=5", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=5", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(base))
        data = bytearray(base.read_bytes())
        i = data.find(b"\x44\x89\x88")  # Segment Info Duration, 8-byte float, milliseconds
        self.assertGreater(i, 0)
        data[i + 3:i + 11] = struct.pack(">d", declared_ms)
        evil = self.downloads / "indirilen.mkv"
        evil.write_bytes(bytes(data))
        return evil

    def test_lying_huge_duration_is_refused_quickly_through_the_cli(self):
        evil = self.crafted_mkv(1e12)  # about 31 years
        work = self.root / "is"
        done = subprocess.run([sys.executable, str(SCRIPT), "hazirla", str(evil), "--is", str(work)],
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                              env=inherited_env(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8"))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("HATA", done.stderr)
        self.assertFalse(list(work.rglob("dilim-*.mp4")))

    def test_lying_duration_inside_the_cap_stops_at_the_real_end(self):
        evil = self.crafted_mkv(2 * 3600 * 1000.0)  # declares two hours, holds five seconds
        work = self.root / "is"
        with redirect_stdout(io.StringIO()):
            plan = kg.hazirla(evil, work, "video")
        self.assertEqual(len(plan["dilimler"]), 1)
        self.assertEqual(sorted(p.name for p in (work / "video").glob("dilim-*")), ["dilim-01.mp4"])

    def test_a_gap_in_a_real_recording_keeps_the_content_after_it(self):
        video = self.downloads / "ekran.mkv"  # frames at 0-5 s and 505-510 s, nothing in between, no audio
        self.ffmpeg("-f", "lavfi", "-i", "color=c=red:s=160x120:r=4:d=5", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x120:r=4:d=5", "-filter_complex",
                    "[1:v]setpts=PTS+500/TB[b];[0:v][b]concat=n=2:v=1[v]", "-map", "[v]",
                    "-fps_mode", "passthrough", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video))
        audio = self.downloads / "kamera.mka"  # tones at 0-5 s and 1300-1305 s, nothing in between
        self.ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=5:sample_rate=8000", "-f", "lavfi", "-i",
                    "sine=frequency=880:duration=5:sample_rate=8000", "-filter_complex",
                    "[1:a]asetpts=PTS+1300/TB[b];[0:a][b]concat=n=2:v=0:a=1[a]", "-map", "[a]",
                    "-c:a", "pcm_s16le", str(audio))
        for source, tur, after_gap in ((video, "video", 505.0), (audio, "ses", 1300.0)):
            with self.subTest(tur=tur):
                work = self.root / ("is-" + tur)
                with redirect_stdout(io.StringIO()):
                    plan = kg.hazirla(source, work, tur)
                last = plan["dilimler"][-1]
                self.assertGreater(last["bitis"], after_gap)
                self.assertLessEqual(last["baslangic"], after_gap)
                kind = "a" if tur == "ses" else "v"
                done = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind, "-count_packets",
                                       "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0",
                                       str(work / tur / last["dosya"])], capture_output=True, text=True,
                                      timeout=120, stdin=subprocess.DEVNULL, env=inherited_env())
                self.assertGreater(int(done.stdout.strip().splitlines()[0]), 0, done.stderr)

    def test_a_broadcast_recording_that_starts_between_key_frames_is_read(self):
        whole, clip = self.root / "yayin.ts", self.downloads / "kayit.ts"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=20", "-f", "lavfi", "-i", "sine=d=20",
                    "-c:v", "libx264", "-preset", "veryfast", "-g", "100", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(whole))
        data = whole.read_bytes()
        clip.write_bytes(data[188 * (len(data) // 188 // 5):])  # the recorder was started between two key frames
        code, err = self.prepare(clip, self.root / "is")
        self.assertEqual(code, 0, err)
        frames = kg.kare_cikar(clip, [10.0], self.root / "kareler")
        self.assertTrue(Path(frames[0]["dosya"]).stat().st_size > 0)

    def test_an_estimated_duration_does_not_drop_the_end_of_the_recording(self):
        # Loud intro, then quiet speech: without a Xing header ffprobe guesses the length from the intro's bit rate.
        encoders = subprocess.run(["ffmpeg", "-v", "error", "-encoders"], capture_output=True, text=True, timeout=120,
                                  stdin=subprocess.DEVNULL, env=inherited_env()).stdout
        for name, options in (("bolum.mp3", ("-c:a", "libmp3lame", "-q:a", "4", "-write_xing", "0")),
                              ("yayin.aac", ("-c:a", "aac", "-q:a", "1"))):
            if options[1] not in encoders:
                continue
            with self.subTest(name=name):
                source, work = self.downloads / name, self.root / ("is-" + name)
                self.ffmpeg("-f", "lavfi", "-i", "anoisesrc=d=10:c=pink:a=0.5:r=44100", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=80:sample_rate=44100", "-filter_complex",
                            "[0][1]concat=n=2:v=0:a=1", *options, str(source))
                with redirect_stdout(io.StringIO()):
                    plan = kg.hazirla(source, work, "ses", {"dilim": 40, "ortusme": 10})
                self.assertAlmostEqual(plan["sure"], 90, delta=0.3)
                self.assertAlmostEqual(plan["dilimler"][-1]["bitis"], 90, delta=0.3)
                last = plan["dilimler"][-1]
                self.assertAlmostEqual(kg._paket_sonu(shutil.which("ffprobe"), work / "ses" / last["dosya"], "mov"),
                                       90 - last["baslangic"], delta=0.3)

    def test_real_media_still_prepares(self):
        clip = self.downloads / "klip.mp4"
        self.private_clip(clip)
        code, err = self.prepare(clip, self.root / "is")
        self.assertEqual(code, 0, err)
        frames = kg.kare_cikar(clip, [2.0], self.root / "kareler")
        self.assertTrue(Path(frames[0]["dosya"]).stat().st_size > 0)


if __name__ == "__main__":
    unittest.main()
