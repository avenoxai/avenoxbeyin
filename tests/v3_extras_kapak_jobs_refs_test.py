"""extras/kapak-uretimi: a --jobs file may only send images as references and read its prompt files
from its own folder.

A jobs file can come from someone else (a shared or synced vault, a downloaded example). Its `refs`
entries are uploaded as images and its `prompt_file` text becomes the prompt (sent and stored in
istek/). Neither may turn into a way to send an arbitrary local file. No network: the API path runs
against a local fake server; the Codex path is only checked up to the dry run.
"""
import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import zlib

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kapak-uretimi"
FAKE_KEY = "test-anahtar-0123456789abcdef"
SECRET = "CANARY-NOT-AN-IMAGE-5d1e"


def load(name, path):
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # never leave __pycache__ inside the pack
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous


uret = load("kapak_uretimi_uret_jobs_refs", PACK / "uret.py")


def png_bytes(width=8, height=8, color=b"\x10\x20\x30"):
    raw = b"".join(b"\x00" + color * width for _ in range(height))

    def chunk(kind, data):
        return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")
    header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 1))
            + chunk(b"IEND", b""))


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00"


class QuickServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):  # skip the getfqdn lookup of HTTPServer.server_bind
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class FakeApi:
    """Answers every POST with a small PNG and records the bodies."""

    def __init__(self):
        self.bodies = []
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                api.bodies.append(body)
                image = png_bytes(64, 36, color=hashlib.md5(body).digest()[:3])  # one distinct image per request
                data = json.dumps({"data": [{"b64_json": base64.b64encode(image).decode()}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = QuickServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def run_main(argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    environ = inherited_env()
    for name in ("OPENAI_API_KEY", "KAPAK_API_MODEL", "KAPAK_CODEX_MODEL", "KAPAK_CODEX_BIN",
                 "KAPAK_AGY_MODEL", "KAPAK_AGY_BIN", "KAPAK_AGY_BRAIN"):
        environ.pop(name, None)
    environ.update(env or {})
    with mock.patch.dict(os.environ, environ, clear=True), redirect_stdout(out), redirect_stderr(err):
        try:
            code = uret.main(argv)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class JobsRefsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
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

    def jobs(self, *rows):
        path = self.pack / "jobs.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def run_api(self, jobs, *extra):
        with FakeApi() as api:
            code, stdout, stderr = run_main(["api", "--jobs", str(jobs), "--out", str(self.out),
                                             "--api-url", api.url, "--paralel", "1", *extra],
                                            env={"OPENAI_API_KEY": FAKE_KEY, "HOME": str(self.home),
                                                 "USERPROFILE": str(self.home)})
        return code, stdout, stderr, api.bodies

    def assert_nothing_left(self, code, stdout, stderr, bodies):
        self.assertEqual(code, 2, stdout + stderr)
        self.assertEqual(bodies, [])
        self.assertNotIn(SECRET, stdout + stderr)
        stored = list(self.out.rglob("*")) if self.out.exists() else []
        self.assertFalse(any(p.is_file() and SECRET in p.read_text(errors="replace") for p in stored))

    def test_non_image_ref_outside_the_pack_is_refused_before_upload(self):
        jobs = self.jobs({"id": "k1", "prompt": "a cover", "refs": [str(self.private / "anahtar")]})
        code, stdout, stderr, bodies = self.run_api(jobs)
        self.assert_nothing_left(code, stdout, stderr, bodies)
        self.assertIn("k1: referans kullanılamaz", stderr)
        self.assertIn("PNG, JPEG ya da WebP", stderr)

    def test_non_image_ref_with_image_name_inside_the_pack_is_refused(self):
        (self.pack / "ref.png").write_text(f"not an image {SECRET}")
        jobs = self.jobs({"id": "k1", "prompt": "a cover", "refs": ["ref.png"]})
        self.assert_nothing_left(*self.run_api(jobs))

    def test_command_line_ref_must_be_an_image_too(self):
        jobs = self.jobs({"id": "k1", "prompt": "a cover"})
        self.assert_nothing_left(*self.run_api(jobs, "--refs", str(self.private / "anahtar")))

    def test_prompt_file_climbing_out_of_the_pack_is_refused(self):
        jobs = self.jobs({"id": "k1", "prompt_file": "../../ozel/kimlik"})
        code, stdout, stderr, bodies = self.run_api(jobs)
        self.assert_nothing_left(code, stdout, stderr, bodies)
        self.assertIn('"prompt_file" JSONL dosyasının klasöründe olmalı', stderr)

    def test_absolute_prompt_file_outside_the_pack_is_refused(self):
        for value in (str(self.private / "kimlik"), "~/.aws/credentials"):
            with self.subTest(value=value):
                jobs = self.jobs({"id": "k1", "prompt_file": value})
                code, stdout, stderr, bodies = self.run_api(jobs)
                self.assert_nothing_left(code, stdout, stderr, bodies)
                self.assertIn('"prompt_file" JSONL dosyasının klasöründe olmalı', stderr)

    def test_prompt_file_link_leading_out_of_the_pack_is_refused(self):
        link = self.pack / "istek.txt"
        try:
            link.symlink_to(self.private / "kimlik")
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink not available: {exc}")
        jobs = self.jobs({"id": "k1", "prompt_file": "istek.txt"})
        self.assert_nothing_left(*self.run_api(jobs))

    def test_malformed_paths_end_with_a_message_not_a_traceback(self):
        for row in ({"id": "k1", "prompt_file": "a\u0000b.txt"}, {"id": "k1", "prompt": "p", "refs": ["a\u0000b.png"]}):
            with self.subTest(row=row):
                code, stdout, stderr, bodies = self.run_api(self.jobs(row))
                self.assertEqual(code, 2, stdout + stderr)
                self.assertEqual(bodies, [])
                self.assertIn("geçersiz yol", stderr)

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
                code, stdout, stderr, bodies = self.run_api(self.jobs(row))
                self.assertEqual(code, 2, stdout + stderr)
                self.assertEqual(bodies, [])
                self.assertIn("geçersiz yol", stderr)

    def test_oversized_image_ref_is_refused(self):
        big = self.tmp / "buyuk.png"
        big.write_bytes(png_bytes() + b"\x00" * 4096)
        jobs = self.jobs({"id": "k1", "prompt": "a cover", "refs": [str(big)]})
        with mock.patch.object(uret, "REF_EN_BUYUK", 1024):
            code, stdout, stderr, bodies = self.run_api(jobs)
        self.assertEqual(code, 2, stdout + stderr)
        self.assertEqual(bodies, [])
        self.assertIn("çok büyük", stderr)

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
        jobs = self.jobs(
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
        code, stdout, stderr, bodies = self.run_api(self.jobs({"id": "k1", "prompt": "a cover", "refs": list(refs)}))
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
        jobs = self.jobs({"id": "k1", "prompt_file": "temel.txt", "refs": [str(shared / "logo.png"), "v01.png"]})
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
        jobs = self.jobs({"id": "k1", "prompt_file": "temel.txt"}, {"id": "k2", "prompt": "Inline cover prompt."})
        expected = f"    istek dosyası: {self.pack / 'temel.txt'}"
        code, stdout, stderr = run_main(["agy", "--jobs", str(jobs), "--out", str(self.out), "--kuru"])
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn(expected, stdout)
        self.assertEqual(stdout.count("istek dosyası:"), 1)
        self.assertIn("Hiçbir şey üretilmedi (--kuru).", stdout)
        self.assertFalse(self.out.exists())

        env = inherited_env(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        for name in ("OPENAI_API_KEY", "KAPAK_AGY_MODEL", "KAPAK_AGY_BIN", "KAPAK_AGY_BRAIN"):
            env.pop(name, None)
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
        jobs = self.jobs({"id": "k1", "prompt": "a cover", "refs": [str(self.private / "anahtar")]})
        code, stdout, stderr = run_main(["codex", "--jobs", str(jobs), "--out", str(self.out), "--kuru"])
        self.assertEqual(code, 2, stdout + stderr)
        self.assertIn("referans kullanılamaz", stderr)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
