"""extras/kulak-goz: only real media is sliced, declared duration is bounded, agy never gets the original.

Offline tests stub ffprobe/ffmpeg/agy and run everywhere; the ffmpeg tests build real hostile inputs
and skip without ffmpeg. No network, no real agy.
"""
import importlib.util
import io
import json
from contextlib import redirect_stderr, redirect_stdout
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
    after `real_slices` come out without any stream, like ffmpeg past the real end of a file."""

    def __init__(self, source, format_name="mov,mp4,m4a,3gp,3g2,mj2", duration="500.0", real_slices=99,
                 refuse_slicing=False):
        self.source = str(source)
        self.format_name, self.duration = format_name, duration
        self.real_slices, self.refuse_slicing = real_slices, refuse_slicing
        self.probes, self.slices = [], []

    def calistir(self, komut, zaman_asimi=60):
        target = komut[-1]
        self.probes.append(list(komut))
        if target == self.source:
            return 0, json.dumps({"format": {"format_name": self.format_name, "duration": self.duration},
                                  "streams": [{"codec_type": "video"}, {"codec_type": "audio"}]})
        no = int(Path(target).stem.split("-")[1])
        streams = ([] if no > self.real_slices else
                   [{"codec_type": "video", "nb_frames": "40"}, {"codec_type": "audio", "nb_frames": "90"}])
        return 0, json.dumps({"streams": streams})

    def ffmpeg(self, komut, gunluk, zaman_asimi):
        if self.refuse_slicing:
            raise SlicingStarted(komut)
        self.slices.append(list(komut))
        Path(komut[-1]).write_bytes(b"slice")
        return 0

    def patches(self):
        return (patch.object(kg, "ffmpeg_gerekli", return_value=("/fake/ffmpeg", "/fake/ffprobe")),
                patch.object(kg, "calistir", side_effect=self.calistir),
                patch.object(kg, "_ffmpeg", side_effect=self.ffmpeg))


def run_main(argv, fake):
    out, err = io.StringIO(), io.StringIO()
    p1, p2, p3 = fake.patches()
    with p1, p2, p3, redirect_stdout(out), redirect_stderr(err):
        code = kg.main(argv)
    return code, out.getvalue(), err.getvalue()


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
                p1, p2, p3 = fake.patches()
                with p1, p2, p3, self.assertRaises(kg.Hata):
                    kg.kaynak_bilgisi(self.source)

    def test_slicing_stops_where_the_source_really_ends(self):
        # Declares 1 h 23 min (inside the cap) but holds one slice of real content.
        fake = FakeMedia(self.source, duration="5000.0", real_slices=1)
        code, out, err = run_main(["hazirla", str(self.source), "--is", str(self.root / "is"), "--tur", "video"],
                                  fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(fake.slices), 2)
        plan = json.loads((self.root / "is" / "video" / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual([d["dosya"] for d in plan["dilimler"]], ["dilim-01.mp4"])
        self.assertEqual(plan["dilimler"][-1]["ortusme_sonra"], 0.0)
        self.assertFalse((self.root / "is" / "video" / "dilim-02.mp4").exists())
        self.assertIn("1 dilim", out)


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
        code, out, _ = self.ask(calls, extra=("--json",))
        self.assertEqual(code, 2)
        payload = json.loads(out[out.index("{"):])
        self.assertNotEqual(payload["durum"], "tamam")

    def test_clean_read_still_answers(self):
        calls = []
        code, out, err = self.ask(calls, write_in_place=False)
        self.assertEqual(code, 0, err)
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

    def test_real_media_still_prepares(self):
        clip = self.downloads / "klip.mp4"
        self.private_clip(clip)
        code, err = self.prepare(clip, self.root / "is")
        self.assertEqual(code, 0, err)
        frames = kg.kare_cikar(clip, [2.0], self.root / "kareler")
        self.assertTrue(Path(frames[0]["dosya"]).stat().st_size > 0)


if __name__ == "__main__":
    unittest.main()
