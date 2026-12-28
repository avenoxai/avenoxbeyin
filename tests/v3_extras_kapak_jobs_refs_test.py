import json
import os
import re
import unittest
from unittest import mock

from v3_extras_kapak_uretimi_test import Base, FakeApi, FAKE_KEY, JPEG, WEBP, png_bytes, run_main, uret

SECRET = "CANARY-NOT-AN-IMAGE-5d1e"

class JobsFileConfinementTest(Base):
    def setUp(self):
        super().setUp()
        self.pack = self.folder("indirilen/paket")
        self.private = self.folder("ozel") / "kimlik"
        self.private.write_text(f"[default]\nsecret = {SECRET}\n")
        self.out = self.tmp / "cikti"
        self.home = self.tmp / "ev"
        self.folder("ev/.aws")
        (self.home / ".aws/credentials").write_text(f"[default]\nsecret = {SECRET}\n")

    def jobs(self, *rows):
        path = self.pack / "jobs.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return ["--jobs", str(path), "--out", str(self.out)]

    def send(self, *rows, extra=()):
        with FakeApi() as api:
            code, stdout, stderr = run_main(
                ["api", *self.jobs(*rows), "--api-url", api.url, "--paralel", "1", *extra],
                env={"OPENAI_API_KEY": FAKE_KEY, "HOME": str(self.home), "USERPROFILE": str(self.home)})
        return code, stdout + stderr, api.posts()

    def assert_refused(self, message, row, extra=()):
        code, output, posts = self.send({"id": "k1", **row}, extra=extra)
        self.assertEqual(code, 2, output)
        self.assertEqual(posts, [])
        self.assertIn(message, output)
        self.assertNotIn(SECRET, output)
        for path in self.out.rglob("*"):
            if path.is_file():
                self.assertNotIn(SECRET.encode(), path.read_bytes())

    def test_private_files_are_refused_before_anything_is_sent(self):
        (self.pack / "ref.png").write_text(f"not an image {SECRET}")
        not_an_image = "PNG, JPEG ya da WebP"
        outside = '"prompt_file" JSONL dosyasının klasöründe olmalı'
        cover = {"prompt": "a cover"}
        rows = [
            (not_an_image, {**cover, "refs": [str(self.private)]}, ()),
            (not_an_image, {**cover, "refs": ["ref.png"]}, ()),
            (not_an_image, cover, ("--refs", str(self.private))),
            (outside, {"prompt_file": "../../ozel/kimlik"}, ()),
            (outside, {"prompt_file": str(self.private)}, ()),
            (outside, {"prompt_file": "~/.aws/credentials"}, ()),
        ]
        for message, row, extra in rows:
            with self.subTest(row=row, extra=extra):
                self.assert_refused(message, row, extra)
        code, _, stderr = run_main(["codex", *self.jobs({**cover, "refs": [str(self.private)]}), "--kuru"])
        self.assertEqual(code, 2)
        self.assertIn("referans kullanılamaz", stderr)
        self.assertFalse(self.out.exists())

    def test_prompt_file_link_leading_out_of_the_pack_is_refused(self):
        try:
            (self.pack / "istek.txt").symlink_to(self.private)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink not available: {exc}")
        self.assert_refused('"prompt_file" JSONL dosyasının klasöründe olmalı', {"prompt_file": "istek.txt"})

    def test_nul_paths_end_with_a_message_even_when_resolve_does_not_raise(self):
        # Windows with Python 3.13+ (gh-106242): non-strict realpath swallows the ValueError for a NUL byte
        # and returns the path as is, so the message must not depend on resolve() raising.
        real_realpath = os.path.realpath

        def windows_like_realpath(path, *args, **kwargs):
            text = os.fspath(path)
            if "\x00" in text and not kwargs.get("strict", False):
                return os.path.normpath(os.path.abspath(text))
            return real_realpath(path, *args, **kwargs)
        for realpath in (real_realpath, windows_like_realpath):
            for row in ({"prompt_file": "a\u0000b.txt"}, {"prompt": "p", "refs": ["a\u0000b.png"]},
                        {"prompt": "p", "refs": [str(self.tmp / "a\u0000b.png")]}):
                with self.subTest(row=row, realpath=realpath.__name__), \
                        mock.patch.object(os.path, "realpath", realpath):
                    self.assert_refused("geçersiz yol", row)

    def test_oversized_image_ref_is_refused(self):
        big = self.file("buyuk.png", png_bytes(8, 8) + b"\x00" * 4096)
        with mock.patch.object(uret, "REF_EN_BUYUK", 1024):
            self.assert_refused("çok büyük", {"prompt": "a cover", "refs": [str(big)]})

    def test_allowed_files_are_sent_with_the_type_of_their_content_and_shown_by_the_dry_run(self):
        # Brand references usually live elsewhere: absolute image refs stay allowed. Browsers save JPEG as .jfif;
        # the API refuses application/octet-stream or a type that does not fit the bytes.
        shared = self.folder("marka")
        refs = {shared / "logo.png": ("image/png", png_bytes(8, 8)), shared / "foto.jpg": ("image/jpeg", JPEG),
                shared / "doku.webp": ("image/webp", WEBP), self.pack / "v01.png": ("image/png", png_bytes(8, 8)),
                self.pack / "urun.jfif": ("image/jpeg", JPEG), self.pack / "urun": ("image/jpeg", JPEG),
                self.pack / "urun.png": ("image/jpeg", JPEG), self.pack / "logo.jpg": ("image/png", png_bytes(8, 8))}
        for path, (_, data) in refs.items():
            path.write_bytes(data)
        prompt = self.pack / "istekler" / "k1.txt"
        prompt.parent.mkdir()
        prompt.write_text("\ufeffA calm desk cover.\n", encoding="utf-8")
        names = [path.name if path.parent == self.pack else str(path) for path in refs]
        rows = ({"id": "k1", "prompt_file": "istekler/k1.txt", "refs": names},
                {"id": "k2", "prompt_file": str(prompt)})
        for path in ("api", "codex"):
            with self.subTest(path=path):
                code, stdout, stderr = run_main([path, *self.jobs(*rows), "--kuru"])
                self.assertEqual(code, 0, stdout + stderr)
                self.assertIn(f"istek dosyası: {prompt}", stdout)
                self.assertIn(f"referans: {shared / 'logo.png'} (JSONL klasörünün dışında)", stdout)
                self.assertIn(f"referans: {self.pack / 'v01.png'}", stdout)
                self.assertNotIn(f"{self.pack / 'v01.png'} (JSONL", stdout)
        code, output, posts = self.send(*rows, extra=("--model", "flare"))
        self.assertEqual((code, len(posts)), (0, 2), output)
        post = next(p for p in posts if p["path"] == "/v1/images/edits")
        self.assertTrue(post["type"].startswith("multipart/form-data; boundary="))
        edit = post["body"]
        self.assertIn("gpt-image-2.6-flare", edit)
        self.assertEqual(re.findall(r'name="image\[\]"; filename="([^"]*)"\r\nContent-Type: ([^\r]*)\r\n', edit),
                         [(path.name, kind) for path, (kind, _) in refs.items()])
        self.assertIn("A calm desk cover.", edit)

    def test_agy_dry_run_shows_where_every_prompt_file_comes_from(self):
        (self.pack / "temel.txt").write_text("A calm desk cover.", encoding="utf-8")
        jobs = self.jobs({"id": "k1", "prompt_file": "temel.txt"}, {"id": "k2", "prompt": "Inline cover prompt."})
        code, stdout, stderr = run_main(["agy", *jobs, "--kuru"])
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn(f"    istek dosyası: {self.pack / 'temel.txt'}", stdout)
        self.assertEqual(stdout.count("istek dosyası:"), 1)
        self.assertIn("Hiçbir şey üretilmedi (--kuru).", stdout)
        self.assertFalse(self.out.exists())

if __name__ == "__main__":
    unittest.main()
