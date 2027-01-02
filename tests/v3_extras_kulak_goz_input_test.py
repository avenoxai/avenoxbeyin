import io
import json
from contextlib import redirect_stdout
import hashlib
from pathlib import Path
import random
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from v3_extras_kulak_goz_test import Base, PACK, kg, result_line, tool_line
from v3_package_helpers import inherited_env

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
        self.assertEqual(fake.lookups.call_count, 1)
        self.assertEqual(probed.call_args.args[1:], ("/fake/ffprobe",))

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

    def test_a_video_without_sound_gets_a_blank_track_and_the_model_is_told(self):
        video, probe = self.root / "sessiz.mp4", shutil.which("ffprobe")
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=s=96x64:r=5:d=50", "-c:v", "mpeg4", video)
        sound = "This video has no sound"
        for clock in (False, True):
            with self.subTest(clock=clock):
                setting = {**self.TWO_SLICES, "saat": clock}
                plan = kg.hazirla(video, self.root / "is", "video", setting, sessiz=True)
                self.assertEqual(len(plan["dilimler"]), 2)
                for part in plan["dilimler"]:
                    info = kg.kaynak_bilgisi(Path(plan["klasor"]) / part["dosya"], probe)
                    self.assertTrue(info["video"] and info["ses"])
                    self.assertAlmostEqual(info["sure"], 30, delta=1.1)
                    self.assertIn(sound, kg.istem_kur("Watch.", part["dosya"], plan, part))
        # Slices made before this had no sound track and the same settings: they are made again.
        saved = Path(plan["klasor"]) / "plan.json"
        old = json.loads(saved.read_text(encoding="utf-8"))
        del old["imza"]["sessiz"]
        saved.write_text(json.dumps(old), encoding="utf-8")
        with patch.object(kg, "_ffmpeg", side_effect=RuntimeError("encoded again")), self.assertRaises(RuntimeError):
            kg.hazirla(video, self.root / "is", "video", setting, sessiz=True)
        # Past the end of the picture the blank track is all there is: the slice is still empty.
        late = self.root / "gec.mp4"
        self.ffmpeg(*kg._video_dilim_komutu("ffmpeg", video, 60, 30, kg.AYAR_VIDEO, late, ses=False)[4:])
        self.assertTrue(kg._dilim_bos(probe, late, "video", ses=False))
        heard = self.picture_and_sound("sesli.mp4", 5, 4)
        plan = kg.hazirla(heard, self.root / "is2", "video", sessiz=True)
        self.assertNotIn(sound, kg.istem_kur("Watch.", "dilim-01.mp4", plan, plan["dilimler"][0]))

    def test_slices_after_the_sound_ends_get_a_blank_track_and_the_model_is_told(self):
        video = self.root / "kisa muzik.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=s=96x64:r=5:d=50", "-f", "lavfi", "-i", "sine=d=12",
                    "-c:v", "mpeg4", "-c:a", "aac", video)
        plan = kg.hazirla(video, self.root / "is", "video", self.TWO_SLICES, sessiz=True)
        told = []
        for part in plan["dilimler"]:
            info = kg.kaynak_bilgisi(Path(plan["klasor"]) / part["dosya"])
            self.assertTrue(info["video"] and info["ses"], part)
            told.append("This video has no sound" in kg.istem_kur("Watch.", part["dosya"], plan, part))
        self.assertEqual(told, [False, True])

    def test_sor_gives_a_video_without_sound_a_blank_track_too(self):
        silent, heard = self.root / "ekran kaydı.mp4", self.picture_and_sound("sesli.mp4", 5, 4)
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=s=96x64:r=5:d=3", "-c:v", "mpeg4", silent)
        given = []

        def agy(komut, cwd, log, err, zaman_asimi):
            target = Path(cwd) / "girdi.mp4"
            given.append((kg.kaynak_bilgisi(target)["ses"], "This video has no sound" in komut[-1],
                          target.read_bytes() == heard.read_bytes()))
            Path(log).write_text("\n".join([tool_line("read_file", target), result_line("tamam")]), encoding="utf-8")
            Path(err).write_text("", encoding="utf-8")
            return 0
        with patch.multiple(kg, motor_gerekli=lambda motor: "/fake/agy", agy_cagir=agy):
            for video in (silent, heard):
                self.assertEqual(self.run_main("sor", video, "Hangi hata yazıyor?")[0], 0)
        self.assertEqual(given, [(True, True, False), (True, False, True)])

    def test_sor_silent_video_keeps_original_copy_without_ffmpeg(self):
        video = self.root / "sessiz.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=s=96x64:r=5:d=3", "-c:v", "mpeg4", video)
        original = video.read_bytes()
        lookup = kg.arac
        received = []

        def agy(komut, cwd, log, err, zaman_asimi):
            target = Path(cwd) / "girdi.mp4"
            received.append(target.read_bytes())
            Path(log).write_text("\n".join([tool_line("read_file", target), result_line("tamam")]), encoding="utf-8")
            Path(err).write_text("", encoding="utf-8")
            return 0

        with patch.multiple(kg, motor_gerekli=lambda motor: "/fake/agy", agy_cagir=agy), \
                patch.object(kg, "arac", side_effect=lambda ad: None if ad == "ffmpeg" else lookup(ad)):
            self.assertEqual(self.run_main("sor", video, "Ne gorunuyor?")[0], 0)
        self.assertEqual(received, [original])
        self.assertEqual(video.read_bytes(), original)

    def test_sor_silent_video_keeps_original_copy_when_remux_exceeds_limit(self):
        video = self.root / "sessiz.mp4"
        self.ffmpeg("-f", "lavfi", "-i", "testsrc=s=96x64:r=5:d=3", "-c:v", "mpeg4", video)
        original = video.read_bytes()
        received = []

        def agy(komut, cwd, log, err, zaman_asimi):
            target = Path(cwd) / "girdi.mp4"
            received.append(target.read_bytes())
            Path(log).write_text("\n".join([tool_line("read_file", target), result_line("tamam")]), encoding="utf-8")
            Path(err).write_text("", encoding="utf-8")
            return 0

        with patch.multiple(kg, motor_gerekli=lambda motor: "/fake/agy", agy_cagir=agy), \
                patch.object(kg, "BOYUT_SINIRI", len(original) + 1):
            self.assertEqual(self.run_main("sor", video, "Ne gorunuyor?")[0], 0)
        self.assertEqual(received, [original])
        self.assertEqual(video.read_bytes(), original)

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

if __name__ == "__main__":
    unittest.main()
