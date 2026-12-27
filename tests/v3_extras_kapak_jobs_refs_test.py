"""A jobs file may upload only images and read prompt files only inside the pack."""
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

from tests.v3_extras_kapak_uretimi_test import Base, FAKE_KEY, FakeApi, PACK, cover_env, png_bytes, run_main, uret

SECRET = "CANARY-NOT-AN-IMAGE-5d1e"


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00"


class JobsRefsTest(Base):
    def setUp(self):
        super().setUp()
        self.tmp = self.tmp.resolve()
        self.pack = self.tmp / "indirilen" / "paket"
        self.pack.mkdir(parents=True)
        self.private = self.tmp / "ozel"
        self.private.mkdir()
        (self.private / "anahtar").write_text(f"-----BEGIN KEY-----\n{SECRET}\n-----END KEY-----\n")
        (self.private / "kimlik").write_text(f"[default]\nsecret = {SECRET}\n")
        self.out = self.tmp / "cikti"
        self.home = self.tmp / "ev"
        (self.home / ".aws").mkdir(parents=True)
        (self.home / ".aws" / "credentials").write_text(f"[default]\nsecret = {SECRET}\n")

    def run_api(self, jobs, *extra):
        with FakeApi() as api:
            code, stdout, stderr = run_main(["api", "--jobs", str(jobs), "--out", str(self.out),
                                             "--api-url", api.url, "--paralel", "1", *extra],
                                            env={"OPENAI_API_KEY": FAKE_KEY, "HOME": str(self.home),
                                                 "USERPROFILE": str(self.home)})
        return code, stdout, stderr, [p["raw"] for p in api.posts()]

    def refused(self, jobs, *extra):
        code, stdout, stderr, bodies = self.run_api(jobs, *extra)
        self.assertEqual(code, 2, stdout + stderr)
        self.assertEqual(bodies, [])
        self.assertNotIn(SECRET, stdout + stderr)
        stored = list(self.out.rglob("*")) if self.out.exists() else []
        self.assertFalse(any(p.is_file() and SECRET in p.read_text(errors="replace") for p in stored))
        return stderr

    def test_non_image_ref_outside_the_pack_is_refused_before_upload(self):
        jobs = self.write_jobs({"id": "k1", "prompt": "a cover", "refs": [str(self.private / "anahtar")]})
        stderr = self.refused(jobs)
        self.assertIn("k1: referans kullanılamaz", stderr)
        self.assertIn("PNG, JPEG ya da WebP", stderr)

    def test_non_image_ref_with_image_name_inside_the_pack_is_refused(self):
        (self.pack / "ref.png").write_text(f"not an image {SECRET}")
        jobs = self.write_jobs({"id": "k1", "prompt": "a cover", "refs": ["ref.png"]})
        self.refused(jobs)

    def test_command_line_ref_must_be_an_image_too(self):
        jobs = self.write_jobs({"id": "k1", "prompt": "a cover"})
        self.refused(jobs, "--refs", str(self.private / "anahtar"))

    def test_prompt_file_outside_the_pack_is_refused(self):
        for value in ("../../ozel/kimlik", str(self.private / "kimlik"), "~/.aws/credentials"):
            with self.subTest(value=value):
                jobs = self.write_jobs({"id": "k1", "prompt_file": value})
                stderr = self.refused(jobs)
                self.assertIn('"prompt_file" JSONL dosyasının klasöründe olmalı', stderr)

    def test_prompt_file_link_leading_out_of_the_pack_is_refused(self):
        link = self.pack / "istek.txt"
        try:
            link.symlink_to(self.private / "kimlik")
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink not available: {exc}")
        jobs = self.write_jobs({"id": "k1", "prompt_file": "istek.txt"})
        self.refused(jobs)

    def test_malformed_paths_end_with_a_message_not_a_traceback(self):
        for row in ({"id": "k1", "prompt_file": "a\u0000b.txt"}, {"id": "k1", "prompt": "p", "refs": ["a\u0000b.png"]}):
            with self.subTest(row=row):
                self.assertIn("geçersiz yol", self.refused(self.write_jobs(row)))

    def test_nul_paths_are_refused_even_when_resolve_does_not_raise(self):
        # Windows with Python 3.13+ (gh-106242): non-strict realpath swallows the ValueError for a NUL byte
        # and returns the path as is, so the message must not depend on resolve() raising.
        posix_realpath = os.path.realpath

        def windows_like_realpath(path, *args, **kwargs):
            text = os.fspath(path)
            if "\x00" in text and not kwargs.get("strict", False):
                return os.path.normpath(os.path.abspath(text))
            return posix_realpath(path, *args, **kwargs)
        rows = ({"id": "k1", "prompt_file": "a\u0000b.txt"},
                {"id": "k1", "prompt": "p", "refs": ["a\u0000b.png"]},
                {"id": "k1", "prompt": "p", "refs": [str(self.tmp / "a\u0000b.png")]})
        for row in rows:
            with self.subTest(row=row), mock.patch.object(os.path, "realpath", windows_like_realpath):
                self.assertIn("geçersiz yol", self.refused(self.write_jobs(row)))

    def test_oversized_image_ref_is_refused(self):
        big = self.tmp / "buyuk.png"
        big.write_bytes(png_bytes() + b"\x00" * 4096)
        jobs = self.write_jobs({"id": "k1", "prompt": "a cover", "refs": [str(big)]})
        with mock.patch.object(uret, "REF_EN_BUYUK", 1024):
            self.assertIn("çok büyük", self.refused(jobs))

    def test_images_outside_the_pack_and_prompt_files_inside_it_still_work(self):
        # Brand references and earlier rounds' covers usually live elsewhere: absolute image refs stay allowed.
        shared = self.tmp / "marka"
        shared.mkdir()
        (shared / "logo.png").write_bytes(png_bytes())
        (shared / "foto.jpg").write_bytes(JPEG)
        (shared / "doku.webp").write_bytes(WEBP)
        (self.pack / "istekler").mkdir()
        (self.pack / "istekler" / "k1.txt").write_text("﻿A calm desk cover.\n", encoding="utf-8")
        (self.pack / "v01.png").write_bytes(png_bytes())
        jobs = self.write_jobs(
            {"id": "k1", "prompt_file": "istekler/k1.txt",
             "refs": [str(shared / "logo.png"), str(shared / "foto.jpg"), str(shared / "doku.webp"), "v01.png"]},
            {"id": "k2", "prompt_file": str(self.pack / "istekler" / "k1.txt")})
        code, stdout, stderr, bodies = self.run_api(jobs)
        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual(len(bodies), 2)
        edits = next(b for b in bodies if b"image[]" in b)
        self.assertEqual(edits.count(b'name="image[]"'), 4)
        self.assertIn(b"A calm desk cover.", edits)

    def test_reference_type_comes_from_the_content_not_the_file_name(self):
        # Browsers save JPEG as .jfif; the API refuses application/octet-stream or a type that does not fit the bytes.
        refs = {"urun.jfif": JPEG, "urun": JPEG, "urun.png": JPEG, "doku.webp": WEBP, "logo.jpg": png_bytes()}
        for name, data in refs.items():
            (self.pack / name).write_bytes(data)
        code, stdout, stderr, bodies = self.run_api(self.write_jobs({"id": "k1", "prompt": "a cover", "refs": list(refs)}))
        self.assertEqual(code, 0, stdout + stderr)
        sent = re.findall(rb'filename="([^"]*)"\r\nContent-Type: ([^\r]*)\r\n', bodies[0])
        self.assertEqual([(name.decode(), kind.decode()) for name, kind in sent],
                         [("urun.jfif", "image/jpeg"), ("urun", "image/jpeg"), ("urun.png", "image/jpeg"),
                          ("doku.webp", "image/webp"), ("logo.jpg", "image/png")])

    def test_dry_run_shows_where_every_reference_and_prompt_file_comes_from(self):
        shared = self.tmp / "marka"
        shared.mkdir()
        (shared / "logo.png").write_bytes(png_bytes())
        (self.pack / "v01.png").write_bytes(png_bytes())
        (self.pack / "temel.txt").write_text("A calm desk cover.", encoding="utf-8")
        jobs = self.write_jobs({"id": "k1", "prompt_file": "temel.txt", "refs": [str(shared / "logo.png"), "v01.png"]})
        for path in ("api", "codex"):
            with self.subTest(path=path):
                code, stdout, stderr = run_main([path, "--jobs", str(jobs), "--out", str(self.out), "--kuru"])
                self.assertEqual(code, 0, stdout + stderr)
                self.assertIn(f"istek dosyası: {self.pack / 'temel.txt'}", stdout)
                self.assertIn(f"referans: {shared / 'logo.png'} (JSONL klasörünün dışında)", stdout)
                self.assertIn(f"referans: {self.pack / 'v01.png'}", stdout)
                self.assertNotIn(f"{self.pack / 'v01.png'} (JSONL", stdout)

    def test_agy_dry_run_shows_where_every_prompt_file_comes_from(self):
        (self.pack / "temel.txt").write_text("A calm desk cover.", encoding="utf-8")
        jobs = self.write_jobs({"id": "k1", "prompt_file": "temel.txt"}, {"id": "k2", "prompt": "Inline cover prompt."})
        expected = f"    istek dosyası: {self.pack / 'temel.txt'}"
        code, stdout, stderr = run_main(["agy", "--jobs", str(jobs), "--out", str(self.out), "--kuru"])
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn(expected, stdout)
        self.assertEqual(stdout.count("istek dosyası:"), 1)
        self.assertIn("Hiçbir şey üretilmedi (--kuru).", stdout)
        self.assertFalse(self.out.exists())

        env = cover_env(PYTHONIOENCODING="utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", str(PACK / "uret.py"), "agy", "--jobs", str(jobs),
             "--out", str(self.out), "--kuru"],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(expected, proc.stdout)
        self.assertEqual(proc.stdout.count("istek dosyası:"), 1)
        self.assertIn("Hiçbir şey üretilmedi (--kuru).", proc.stdout)
        self.assertFalse(self.out.exists())

    def test_codex_path_refuses_a_non_image_ref_before_anything_runs(self):
        jobs = self.write_jobs({"id": "k1", "prompt": "a cover", "refs": [str(self.private / "anahtar")]})
        code, stdout, stderr = run_main(["codex", "--jobs", str(jobs), "--out", str(self.out), "--kuru"])
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("referans kullanılamaz", stderr)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
