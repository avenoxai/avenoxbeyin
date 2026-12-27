"""Synthetic sources and real FFmpeg, with offline equivalents for machines without it."""
import io
from contextlib import redirect_stdout
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from v3_package_helpers import inherited_env
from v3_extras_kulak_goz_test import HAS_FFMPEG, SCRIPT, Workspace, cli, kg, read_json, result_line, tool_line


class MediaInputOfflineTest(Workspace):
    def setUp(self):
        super().setUp()
        self.source = self.root / "indirilen.mp4"
        self.source.write_bytes(b"media")
        self.which = self.enterContext(patch.object(kg, "arac", side_effect=lambda name: "/fake/" + name))
        self.enterContext(patch.object(kg, "ffmpeg_boru", return_value=0))
        self.enterContext(patch.object(kg, "_ffmpeg", self.encode))
        self.enterContext(patch.object(kg, "calistir", self.probe))
        self.enterContext(patch.object(kg.subprocess, "Popen", self.tail))

    def encode(self, command, *args):
        self.slices.append(command)
        Path(command[-1]).write_bytes(b"slice")
        return 0

    def probe(self, command, zaman_asimi=60):
        self.probes.append(command)
        if command[-1].endswith(".png"):
            Path(command[-1]).write_bytes(b"frame")
            return 0, ""
        if "packet=pts_time,duration_time" in command:
            return self.packets
        if command[-1] == str(self.source):
            data = {"format": self.format, "streams": [{"codec_type": "video"}, {"codec_type": "audio"}]}
        else:
            n = int(Path(command[-1]).stem.split("-")[1])
            data = {"streams": [] if n in self.gaps else [{"codec_type": "audio", "nb_frames": "90"}]}
        return 0, json.dumps(data) + "\n[h264] non-existing PPS 0 referenced\n[h264] {no frame!}"

    def tail(self, command, **kwargs):
        process = Mock(stdout=io.StringIO(self.tail_text))
        process.wait.return_value = self.tail_code
        self.tails.append((command, process))
        return process

    def prepare(self, name="mov,mp4", duration=500, *, gaps=(), tail="", code=0, packets=None,
                audio=False, expected=0):
        self.format = {"format_name": name, "duration": str(duration), "start_time": 1.4 if not audio else 0}
        self.gaps, self.packets = gaps, packets
        self.tail_text, self.tail_code = tail, code
        self.slices, self.probes, self.tails = [], [], []
        kind = "ses" if audio else "video"
        status, self.out, err = cli("hazirla", self.source, "--is", self.root, "--tur", kind)
        self.assertEqual(status, expected, err)
        if expected:
            self.assertIn("HATA", err)
            self.assertFalse(self.slices)
            return
        return read_json(self.root / kind / "plan.json")

    def test_refused_before_slicing(self):
        for name in ("concat", "hls", "hls,applehttp", "dash", "ffmetadata", "image2", "imf", "avisynth"):
            with self.subTest(name=name):
                self.prepare(name, expected=1)
        for value in ("nan", "inf", "-inf", 0, -3, 30000000):
            self.prepare(duration=value, expected=1)
        for text in ("", "[h264] no frame!\n", "{", "[]"):
            with patch.object(kg, "calistir", return_value=(0, text)), self.assertRaises(kg.Hata):
                kg.kaynak_bilgisi(self.source)

    def test_prepare_resolves_tools_once_and_pins_all_source_reads(self):
        for name, kind, count in (("mov,mp4", "mov", 3), ("wav", "wav", 1)):
            self.which.reset_mock()
            self.prepare(name, audio=kind == "wav")
            self.assertEqual(len(self.slices), count)
            self.assertEqual(self.probes[0][-1], str(self.source))
            probe = self.probes[0]
            self.assertEqual(probe[probe.index("-protocol_whitelist") + 1], "file")
            for command in self.slices:
                i = command.index(str(self.source))
                self.assertEqual(command[i - 5:i], ["-protocol_whitelist", "file", "-f", kind, "-i"])
            self.assertCountEqual([c.args[0] for c in self.which.call_args_list], ["ffprobe", "ffmpeg"])

    def test_slice_count_is_capped_for_every_caller(self):
        with self.assertRaises(kg.Hata):
            kg.dilim_plani(10_000_000, 240, 15)
        with self.assertRaises(kg.Hata):
            kg.dilim_plani(80_000, 30, 0)
        for bad in (float("nan"), float("inf"), -5.0, 0.0):
            with self.subTest(sure=bad), self.assertRaises(kg.Hata):
                kg.dilim_plani(bad, 240, 15)
        self.assertEqual(len(kg.dilim_plani(24 * 3600, 240, 15)), 384)

    def test_frame_extraction_resolves_tools_once(self):
        self.format = {"format_name": "mov", "duration": 5}
        self.probes = []
        frame, = kg.kare_cikar(self.source, [2], self.root / "kareler")
        self.assertEqual(Path(frame["dosya"]).read_bytes(), b"frame")
        self.assertCountEqual([c.args[0] for c in self.which.call_args_list], ["ffprobe", "ffmpeg"])

    def test_slicing_stops_only_at_confirmed_end(self):
        for tail in ("", "0.000000,N/A\n4.900000,4.800000"):
            plan = self.prepare(duration=5000, gaps={2}, tail=tail)
            self.assertEqual(len(self.slices), 2)
            part, = plan["dilimler"]
            self.assertEqual((part["dosya"], part["ortusme_sonra"], plan["sure"]), ("dilim-01.mp4", 0, 240))
            self.assertFalse((self.root / "video/dilim-02.mp4").exists())
            self.assertIn("1 dilim", self.out)
            self.assertEqual([cmd[cmd.index("-select_streams") + 1] for cmd, _ in self.tails], ["v:0", "a:0"])
            (self.root / "video/plan.json").unlink()

    def test_gap_and_decoder_warnings_keep_later_content(self):
        packets = "0.000000,N/A\n4.900000,4.800000\nN/A,506.200000\n507.000000,507.000000\n"
        plan = self.prepare("mpegts", 800, gaps={2}, tail=packets)
        self.assertEqual(len(self.slices), 4)
        self.assertEqual([d["no"] for d in plan["dilimler"]], [1, 3, 4])
        self.assertEqual(plan["sure"], plan["dilimler"][-1]["bitis"])
        self.assertEqual(plan["sure"], 800)
        self.assertFalse((self.root / "video/dilim-02.mp4").exists())
        self.assertNotIn("önce bitiyor", self.out)
        self.assertIn("atlandı", self.out)
        for cmd, process in self.tails:
            self.assertEqual(cmd[-6:], ["-protocol_whitelist", "file", "-f", "mpegts", "-i", str(self.source)])
            self.assertEqual(cmd[cmd.index("-read_intervals") + 1], "226.400%")
            process.kill.assert_called_once()

    def test_unreadable_tail_is_probed_once_and_not_taken_as_the_end(self):
        plan = self.prepare(duration=2000, audio=True, gaps={2, 3, 4}, code=1)
        self.assertEqual(len(self.slices), 4)
        part, = plan["dilimler"]
        self.assertEqual((part["ortusme_sonra"], plan["sure"]), (0, part["bitis"]))
        (cmd, _), = self.tails
        self.assertEqual(cmd[cmd.index("-select_streams") + 1], "a:0")

    def raw_audio(self, packets):
        return self.prepare("mp3", 726.4, packets=packets, audio=True)

    def test_raw_audio_length_comes_from_its_packets(self):
        plan = self.raw_audio((0, "0.000000,0.026122\n899.970000,0.030000,\n\n"))
        self.assertEqual([(d["baslangic"], d["bitis"]) for d in plan["dilimler"]], [(0.0, 600.0), (585.0, 900.0)])
        self.assertNotIn("tahmin", self.out)
        scan = next(k for k in self.probes if "packet=pts_time,duration_time" in k)
        self.assertEqual(scan[-6:], ["-protocol_whitelist", "file", "-f", "mp3", "-i", str(self.source)])
        # A plan and answers made with the old guess are not taken for the whole recording.
        stale = dict(plan, imza={k: v for k, v in plan["imza"].items() if k != "sure"})
        (self.root / "ses/plan.json").write_text(json.dumps(stale), encoding="utf-8")
        again = self.raw_audio((0, "899.970000,0.030000\n"))
        self.assertNotIn("yeniden kullanıldı", self.out)
        self.assertEqual(again["imza"], plan["imza"])
        self.raw_audio((0, "899.970000,0.030000\n"))
        self.assertIn("yeniden kullanıldı", self.out)

    def test_a_right_estimate_keeps_the_plan_and_an_unreadable_one_is_said(self):
        plan = self.raw_audio((0, "726.400000,0.020000\n"))
        self.assertEqual((plan["sure"], "sure" in plan["imza"]), (726.4, False))
        self.assertNotIn("tahmin", self.out)
        for packets in ((None, ""), (1, "0.0,0.02\n"), (0, "N/A,N/A\n")):
            with self.subTest(packets=packets):
                (self.root / "ses/plan.json").unlink()
                plan = self.raw_audio(packets)
                self.assertEqual(plan["sure"], 726.4)
                self.assertIn("12:06 bir tahmin", self.out)


class AskKeepsTheOriginalTest(Workspace):
    def ask(self, *tools, as_json=False, suffix=".mp4"):
        original = self.root / ("dugun" + suffix)
        data = b"synthetic media" * 64
        original.write_bytes(data)

        def reply(command, cwd, log, err, timeout):
            target = Path(cwd) / ("girdi" + suffix)
            self.assertFalse(target.samefile(original))
            self.assertEqual(target.read_bytes(), data)
            if "write_file" in tools:
                target.write_bytes(b"overwritten")
            lines = [tool_line(tool, target) for tool in tools]
            Path(log).write_text("\n".join(lines + [result_line("cevap metni")]), encoding="utf-8")
            return 0

        with patch.object(kg, "arac", side_effect=lambda ad: "/fake/" + ad), \
                patch.object(kg, "kaynak_bilgisi", return_value={"sure": 120}), \
                patch.object(kg, "agy_cagir", side_effect=reply) as call:
            code, out, err = cli("sor", original, "Ne var?", "--motor", "agy", *(["--json"] if as_json else []))
        call.assert_called_once()
        self.assertEqual(original.read_bytes(), data)
        self.assertIn("1 agy çağrısı", err if as_json else out)
        self.command = call.call_args.args[0]
        return code, out, err

    def test_violation_hides_answer_even_without_a_read(self):
        code, out, err = self.ask("read_file", "write_file")
        self.assertEqual(code, 2)
        self.assertNotIn("cevap metni", out)
        self.assertIn("write_file", err)
        for tools, status in ((("read_file", "write_file"), "ihlal"), (("write_file",), "okunmadi")):
            code, out, err = self.ask(*tools, as_json=True)
            self.assertEqual(code, 2)
            self.assertNotIn("cevap metni", out)
            payload = json.loads(out)
            self.assertEqual(payload["durum"], status)
            self.assertTrue(payload["ihlal"])
            self.assertIsNone(payload["yanit"])

    def test_clean_read_and_long_audio_notice(self):
        code, out, err = self.ask("read_file", as_json=True, suffix=".wav")
        self.assertEqual(code, 0, err)
        self.assertIn("75 saniyeden uzun", err)
        payload = json.loads(out)
        self.assertEqual((payload["durum"], payload["yanit"]), ("tamam", "cevap metni"))

    def test_clean_read_runs_in_plan_mode_with_sandbox(self):
        code, out, err = self.ask("read_file")
        self.assertEqual(code, 0, err)
        self.assertIn("cevap metni", out)
        for command in (self.command, kg.agy_komutu("C:/tools/agy.cmd", "m", "soru", 900)):
            self.assertEqual(command[-2], "-p")
            self.assertEqual(command[command.index("--mode") + 1], "plan")
            self.assertIn("--sandbox", command[:-2])


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe yok")
class MediaInputFfmpegTest(Workspace):
    def setUp(self):
        super().setUp()
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()

    def ffmpeg(self, *args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, timeout=120,
                       stdin=subprocess.DEVNULL, env=inherited_env())

    def private_clip(self, path):
        self.ffmpeg("-f", "lavfi", "-i", "color=c=0x12AB34:s=160x120:r=4:d=5", "-f", "lavfi", "-i",
                    "sine=frequency=1234:duration=5", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "mp2" if path.suffix == ".ts" else "aac", str(path))

    def prepare(self, carrier, work):
        code, _, err = cli("hazirla", carrier, "--is", work, "--tur", "video")
        return code, err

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
