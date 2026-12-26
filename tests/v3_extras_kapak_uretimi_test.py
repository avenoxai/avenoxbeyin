"""extras/kapak-uretimi: optional pack for batch cover generation. This file holds the shared helpers and the tests
of the job definitions, the API path, `kontrol`, `denetle` and `teslim`. The Codex and the agy path have their own
files (v3_extras_kapak_codex_sandbox_test.py, v3_extras_kapak_agy_test.py).

No network and no real API: the API path runs against a local fake HTTP server.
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
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import zlib

from tests.v3_package_helpers import HANG_GUARD, inherited_env, isolated_path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kapak-uretimi"
FAKE_KEY = "test-anahtar-0123456789abcdef"
SECRET = "CANARY-NOT-AN-IMAGE-5d1e"
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00\x2f\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00"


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


uret = load("kapak_uretimi_uret", PACK / "uret.py")


def png_chunk(kind, data):
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")


def png_bytes(width, height, rgba=(200, 120, 40, 255), alpha=False):
    channels = 4 if alpha else 3
    pixel = bytes(rgba[:channels])
    raw = b"".join(b"\x00" + pixel * width for _ in range(height))
    header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 6 if alpha else 2, 0, 0, 0])
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header) + png_chunk(b"IDAT", zlib.compress(raw, 1))
            + png_chunk(b"IEND", b""))


def jpeg_header(width, height, padding=0):
    sof = b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + b"\x01\x11\x00" * 3
    app = b"\xff\xe0" + (2 + padding).to_bytes(2, "big") + b"\x00" * padding if padding else b""
    return b"\xff\xd8" + app + sof + b"\xff\xd9"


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


def example_args(folder):
    """The base prompt and the variation list as command line arguments: jobs v01, v02 and v03."""
    base, angles = folder / "temel.txt", folder / "acilar.txt"
    base.write_text("A calm desk scene, headline exactly \"İLK DENEME\".\n", encoding="utf-8")
    angles.write_text("# yorum\nclose-up\n\ntop-down\nside view\n", encoding="utf-8")
    return ["--temel", str(base), "--acilar", str(angles)]


def manifest_rows(out):
    return {r["id"]: r for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))["isler"]}


def make_launcher(folder, name, source, wrapper=False):
    """An executable `name` (`name`.cmd on Windows) in `folder` that runs the Python text `source`.

    wrapper=True starts Python as a child of the launcher instead of replacing it, like the npm
    launcher of the real codex (a .cmd launcher on Windows always works this way)."""
    script = folder / f"fake_{Path(name).stem}.py"
    script.write_text(source, encoding="utf-8")
    if os.name == "nt":
        launcher = folder / (Path(name).stem + ".cmd")
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        launcher = folder / name
        start = "" if wrapper else "exec "
        launcher.write_text(f"#!/bin/sh\n{start}'{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
        launcher.chmod(0o755)
    return launcher


def limit_from_hang(marker=None):
    """A Popen whose time limit is over as soon as the fake says it hangs, and never before.

    The fake says so with the file `marker`, or `hanging` in its own work folder. A healthy job on a stalled
    machine is then never cut, and no test waits for a real limit. `limits` holds the limits the script asked for."""

    class LimitFromHang(subprocess.Popen):
        limits = []

        def communicate(self, input=None, timeout=None):
            if timeout is None or getattr(self, "cut", False):
                return super().communicate(input, timeout=timeout)
            self.limits.append(timeout)
            guard = time.monotonic() + HANG_GUARD
            while True:
                try:
                    return super().communicate(input, timeout=0.05)
                except subprocess.TimeoutExpired:
                    if (marker or self.work / "hanging").exists() or time.monotonic() > guard:
                        self.cut = True
                        raise
                    input = None  # already handed over by the first call

        def __init__(self, *args, **kwargs):
            self.work = Path(kwargs.get("cwd") or ".")
            super().__init__(*args, **kwargs)

    return LimitFromHang


class QuickServer(http.server.ThreadingHTTPServer):
    """HTTPServer.server_bind resolves the host name (getfqdn), which can stall on some networks."""
    daemon_threads = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def __enter__(self):
        # shutdown() waits for the end of a poll interval; the default is half a second.
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()


class FakeApi:
    """The image API: scripted responses per prompt marker; records every request."""

    def __init__(self):
        self.requests = []
        self.script = {}  # marker -> list of (status, body) consumed in order
        self.lock = threading.Lock()
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                api.requests.append({"path": self.path, "auth": self.headers.get("Authorization")})
                self._send(200, {"data": []})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                text = raw.decode("utf-8", "replace")
                with api.lock:
                    api.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                         "type": self.headers.get("Content-Type"), "body": text})
                    status, payload = 200, None
                    for marker, steps in api.script.items():
                        if marker in text and steps:
                            status, payload = steps.pop(0)
                            break
                if payload is None:
                    payload = {"data": [{"b64_json": encoded(png_bytes(64, 36, rgba=hashlib.md5(raw).digest()))}],
                               "size": "64x36",
                               "usage": {"input_tokens_details": {"text_tokens": 100, "image_tokens": 0},
                                         "output_tokens": 1000}}
                self._send(status, payload)

            def _send(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = QuickServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def __enter__(self):
        self.server.__enter__()
        return self

    def __exit__(self, *exc):
        self.server.__exit__(*exc)

    def posts(self):
        return [r for r in self.requests if "body" in r]


def encoded(image):
    return base64.b64encode(image).decode()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        patcher = mock.patch.object(uret, "BACKOFF", (0, 0, 0))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(uret.KESILDI.clear)  # a stop in one test must not leak into the next

    def without_previews(self):
        """Take the image converter away: a preview costs an ffmpeg process per image."""
        self.real_converter = uret.donusturucu
        patcher = mock.patch.object(uret, "donusturucu", return_value=(None, None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def folder(self, name):
        path = self.tmp / name
        path.mkdir(parents=True)
        return path

    def file(self, name, data):
        path = self.tmp / name
        path.write_bytes(data)
        return path

    def run_api(self, api, out, *extra, key=FAKE_KEY):
        return run_main(["api", *example_args(self.tmp), "--out", str(out), "--api-url", api.url, "--paralel", "4",
                         *extra], env={"OPENAI_API_KEY": key} if key else None)

    def kontrol(self, path_dirs, *extra, **env):
        # Without os.defpath: a real codex or agy in /usr/bin would be reported as found.
        path = isolated_path(*path_dirs).removesuffix(os.pathsep + os.defpath)
        code, out, err = run_main(["kontrol", "--json", *extra], env={"PATH": path, **env})
        report = json.loads(out)
        return code, {c["name"]: c for c in report["checks"]}, report["summary"]["hazir_yollar"], out + err

    def assert_layout(self, out, ids):
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(r["id"] for r in manifest["isler"]), sorted(ids))
        page = (out / "index.html").read_text(encoding="utf-8")
        for rid in ids:
            self.assertTrue((out / f"{rid}.png").is_file(), rid)
            self.assertTrue((out / "istek" / f"{rid}.txt").is_file(), rid)
            self.assertIn(f'href="{rid}.png"', page)
        return manifest


class PackTest(Base):
    def test_pack_imports_as_skill_with_script_and_example(self):
        skills = load("v3_skills_kapak", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
        vault, state = self.folder("vault"), self.folder("state")
        result = skills.import_skill(vault, state, PACK, mode="copy")
        self.assertEqual(result["conflicts"], [])
        for side in (".agents", ".claude"):
            root = vault / side / "skills/kapak-uretimi"
            for name in ("SKILL.md", "README.md", "uret.py", "ornek/temel.txt", "ornek/acilar.txt", "ornek/jobs.jsonl"):
                self.assertEqual((root / name).read_bytes(), (PACK / name).read_bytes(), f"{side}/{name}")
        self.assertFalse(list(PACK.rglob("__pycache__")))

    def test_pack_is_brand_neutral_secret_free_and_its_links_exist(self):
        forbidden = re.compile(r"avenox(?!beyin)|limon|\btaha\b|/Users/|s[k]-", re.I)
        dashes = re.compile("[" + "".join(map(chr, (0x2014, 0x2013, 0xE2, 0xC2))) + "]")
        for path in filter(Path.is_file, PACK.rglob("*")):
            text = path.read_text(encoding="utf-8")
            for n, line in enumerate(text.splitlines(), 1):
                self.assertIsNone(forbidden.search(line), f"{path.name}:{n}: {line}")
                self.assertIsNone(dashes.search(line), f"{path.name}:{n}")
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", text) if path.suffix == ".md" else []:
                self.assertTrue((path.parent / target).exists(), f"{path.name}: {target}")

    def test_examples_build_jobs_for_both_paths(self):
        for argv in (["--temel", str(PACK / "ornek/temel.txt"), "--acilar", str(PACK / "ornek/acilar.txt")],
                     ["--jobs", str(PACK / "ornek/jobs.jsonl")]):
            for path in ("api", "codex", "agy"):
                code, out, err = run_main([path, *argv, "--out", str(self.tmp / "o"), "--kuru"])
                self.assertEqual(code, 0, err)
                self.assertIn("Hiçbir şey üretilmedi", out)
                self.assertFalse((self.tmp / "o").exists())


class JobsTest(Base):
    def build(self, **kw):
        base = dict(prompts=None, temel=None, acilar=None, jobs=None, ortak=None, refs=None,
                    model="m", boyut="2048x1152", kalite="high")
        return uret.build_jobs(type("A", (), {**base, **kw})(), "api")

    def jsonl(self, *rows):
        path = self.tmp / "jobs.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return dict(jobs=str(path))

    def test_three_formats_and_common_prefix(self):
        _, temel, _, acilar = example_args(self.tmp)
        jobs = self.build(temel=temel, acilar=acilar, ortak=self.file("brif.txt", b"BRIEF"))
        self.assertEqual([j["id"] for j in jobs], ["v01", "v02", "v03"])
        self.assertTrue(all(j["prompt"].startswith("BRIEF\n\n") for j in jobs))
        self.assertIn("top-down", jobs[1]["prompt"])
        folder = self.folder("p")
        (folder / "b.txt").write_text("two", encoding="utf-8")
        (folder / "a.txt").write_text("one", encoding="utf-8")
        self.assertEqual([j["id"] for j in self.build(prompts=[str(folder)])], ["a", "b"])
        ref = self.file("ref.png", png_bytes(32, 32))
        self.file("p.txt", b"from file")
        jobs = self.tmp / "bom.jsonl"
        jobs.write_text(
            '{"id": "x y", "prompt_file": "p.txt", "refs": ["ref.png"], "model": "flare", "size": "1024x1024"}\n\n'
            '{"prompt": "inline"}\n', encoding="utf-8-sig")  # a BOM, as Windows Notepad may write
        jobs = self.build(jobs=str(jobs))
        self.assertEqual((jobs[0]["id"], jobs[0]["model"], jobs[0]["prompt"], jobs[0]["refs"]),
                         ("x-y", "gpt-image-2.6-flare", "from file", [str(ref.resolve())]))
        self.assertEqual((jobs[1]["id"], jobs[1]["model"], jobs[1]["size"]), ("j03", "m", "2048x1152"))

    def test_bad_definitions_fail_with_turkish_messages(self):
        _, temel, _, acilar = example_args(self.tmp)
        cases = [
            (dict(temel=temel), "birlikte"),
            (dict(temel=temel, acilar=acilar, refs=[str(self.tmp / "yok.png")]), "referans görsel yok"),
            (dict(temel=temel, acilar=acilar, boyut="1000x1000"), "geçersiz boyut"),
            (dict(), "iş tanımı yok"),
            ([{"prompt": "p", "size": 1024}], "olmalı"),
            ([{"prompt": ["p"]}], "olmalı"),
            ([{"prompt": "p", "refs": "r.png"}], "olmalı"),
            # Names that are one file on a case-insensitive disk: letter case, and NFC against NFD.
            ([{"id": "Kapak", "prompt": "p"}, {"id": "kapak", "prompt": "p"}], "aynı iş adı"),
            ([{"id": "\u0130LK", "prompt": "p"}, {"id": "I\u0307LK", "prompt": "p"}], "aynı iş adı"),
        ]
        for definition, message in cases:
            with self.subTest(definition=definition):
                err = io.StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit):
                    self.build(**(self.jsonl(*definition) if isinstance(definition, list) else definition))
                self.assertIn(message, err.getvalue())

    def test_common_brief_does_not_fill_in_a_missing_prompt(self):
        brief = self.file("brif.txt", b"ortak brif")
        jobs = self.jsonl({"id": "kapak", "promt": "alan adı yanlış yazılmış"})["jobs"]
        folder = self.folder("istekler")
        (folder / "bos.txt").write_text("\n", encoding="utf-8")
        rest = ["--ortak", str(brief), "--out", str(self.tmp / "o"), "--kuru"]
        for definition in (["--jobs", jobs], ["--prompts", str(folder)]):
            with self.subTest(definition=definition[0]):
                code, _, err = run_main(["api", *definition, *rest])
                self.assertEqual(code, 2, err)
                self.assertIn("istek boş", err)
                self.assertIn("--ortak tek başına istek sayılmaz", err)  # the brief was given: say what is missing
        self.jsonl({"id": "kapak", "prompt": "sahne"})
        code, out, err = run_main(["api", "--jobs", jobs, *rest])
        self.assertEqual(code, 0, err)
        self.assertIn("%d karakter" % len("ortak brif\n\nsahne"), out)

    def test_unicode_line_separators_stay_inside_one_job(self):
        # JSON may carry these characters raw; only a line break ends a JSONL record.
        for separator in ("\u2028", "\u2029", "\x85"):
            with self.subTest(separator=hex(ord(separator))):
                prompts = ["ilk" + separator + "son", "ikinci"]
                path = self.file("jobs.jsonl", "\r\n".join(
                    json.dumps({"id": i, "prompt": p}, ensure_ascii=False) for i, p in enumerate(prompts)).encode())
                self.assertEqual([job["prompt"] for job in self.build(jobs=str(path))], prompts)

    def test_unreadable_inputs_say_what_is_wrong_and_what_to_do(self):
        argv = ["api", *example_args(self.tmp), "--out", str(self.tmp / "o"), "--kuru"]
        temel = self.tmp / "temel.txt"
        for data, reason in (("gizli-metin ş".encode("cp1254"), "UTF-8 değil"),
                             ("gizli-metin ş".encode("utf-16"), "UTF-8 değil"),
                             ("folder", "bir dosya değil, klasör"), ("missing", "dosya yok")):
            with self.subTest(reason):
                if data == "folder":
                    temel.unlink()
                    temel.mkdir()
                elif data == "missing":
                    temel.rmdir()
                else:
                    temel.write_bytes(data)
                code, _, err = run_main(argv)
                self.assertEqual(code, 2)
                self.assertIn(f"okunamadı: {temel} ({reason}; ", err)
                self.assertNotIn("gizli-metin", err)

    def test_deeply_nested_json_and_a_manifest_folder_do_not_trace_back(self):
        deep = '{"a":' * 60000 + "1" + "}" * 60000
        out, jobs = self.folder("o"), self.tmp / "jobs.jsonl"
        jobs.write_text(deep, encoding="utf-8")
        argv = ["api", "--jobs", str(jobs), "--out", str(out)]
        code, _, err = run_main(argv + ["--kuru"])
        self.assertEqual((code, "jobs.jsonl:1 JSON değil" in err), (2, True), err)
        self.jsonl({"id": "a", "prompt": "x"})
        manifest = out / "manifest.json"
        manifest.write_text('{"isler": [{"id": 5}]}', encoding="utf-8")
        self.assertEqual(run_main(argv + ["--kuru"])[0], 0)
        self.assertEqual(run_main(["denetle", str(out)])[0], 0)
        manifest.write_text(deep, encoding="utf-8")
        self.assertEqual(run_main(["denetle", str(out)])[0], 0)  # only reads
        with self.assertRaisesRegex(SystemExit, "çok derin iç içe.*üzerine yazılmadı") as stop:
            uret.Cikti(out, "api")
        self.assertIn(str(manifest), str(stop.exception))
        self.assertEqual(manifest.read_text(encoding="utf-8"), deep)
        manifest.unlink()
        manifest.mkdir()
        code, _, err = run_main(argv + ["--api-url", "http://127.0.0.1:9"], env={"OPENAI_API_KEY": FAKE_KEY})
        self.assertEqual(code, 2)
        self.assertIn("manifest.json bir dosya değil, klasör;", err)


class JobsFileConfinementTest(Base):
    """A --jobs file can come from someone else (a shared vault, a downloaded example). Its `refs` are uploaded and
    its `prompt_file` text is sent and stored: neither may turn into a way to send an arbitrary local file."""

    def setUp(self):
        super().setUp()
        self.tmp = self.tmp.resolve()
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
        stored = [p for p in self.out.rglob("*") if p.is_file()] if self.out.exists() else []
        self.assertFalse(any(SECRET in p.read_text(errors="replace") for p in stored))

    def test_private_files_are_refused_before_anything_is_sent(self):
        (self.pack / "ref.png").write_text(f"not an image {SECRET}")
        not_an_image = "PNG, JPEG ya da WebP"
        outside = '"prompt_file" JSONL dosyasının klasöründe olmalı'
        cover = {"prompt": "a cover"}
        rows = [
            ("k1: referans kullanılamaz", {**cover, "refs": [str(self.private)]}, ()),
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
        code, output, posts = self.send(*rows)
        self.assertEqual((code, len(posts)), (0, 2), output)
        edit = next(p["body"] for p in posts if "image[]" in p["body"])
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


REJECTED = (400, {"error": {"code": "moderation_blocked", "message": "rejected"}})


class ApiPathTest(Base):
    def rerun(self, api, code, posts, *extra):
        """One run over self.out; `posts` is the number of requests since the first run. Returns the output."""
        got, stdout, stderr = self.run_api(api, self.out, *extra)
        self.assertEqual((got, len(api.posts())), (code, posts), stdout + stderr)
        return stdout + stderr

    def setUp(self):
        super().setUp()
        self.out = self.tmp / "tur1"
        self.without_previews()

    def put(self, files):
        self.out.mkdir(exist_ok=True)
        for name, data in files.items():
            (self.out / name).write_bytes(data)

    def assert_kept(self, files):
        self.assertEqual({name: (self.out / name).read_bytes() for name in files}, files)

    def test_success_retry_permanent_error_and_rerun_skip(self):
        out = self.out
        with FakeApi() as api, mock.patch.object(uret, "donusturucu", self.real_converter):
            api.script["top-down"] = [(429, {"error": {"code": "rate_limit_exceeded", "message": "slow down"}})]
            api.script["side view"] = [REJECTED]
            output = self.rerun(api, 1, 4)  # v01 once, v02 twice (429 then ok), v03 once
            posts = api.posts()
            self.assertEqual({p["auth"] for p in posts}, {"Bearer " + FAKE_KEY})
            self.assertEqual({p["path"] for p in posts}, {"/v1/images/generations"})
            body = json.loads(posts[0]["body"])
            self.assertEqual((body["size"], body["quality"], body["model"]),
                             ("2048x1152", "high", "gpt-image-2.6-sunburst"))
            rows = manifest_rows(out)
            self.assertEqual({k: r["durum"] for k, r in rows.items()}, {"v01": "tamam", "v02": "tamam", "v03": "hata"})
            self.assertIn("HTTP 400", rows["v03"]["hata"])
            self.assertEqual(rows["v01"]["gercek_boyut"], [64, 36])
            self.assertEqual(rows["v01"]["usd"], 0.0305)
            self.assertTrue(any("istenen 2048x1152, gelen 64x36" in n for n in rows["v01"]["notlar"]))
            self.assertTrue((out / "istek/v03.txt").read_text(encoding="utf-8").startswith("A calm desk"))
            self.assertIn("v03: hata", output)

            # Re-run: finished jobs are skipped, only v03 is sent again (and now succeeds).
            output += self.rerun(api, 0, 5)
            self.assertIn("side view", api.posts()[-1]["body"])
            rows = manifest_rows(out)
            self.assertEqual({r["durum"] for r in rows.values()}, {"tamam"})
            self.assertEqual(rows["v01"]["usd"], 0.0305)  # earlier usage kept
        self.assert_no_secret(out, output)
        self.assert_layout(out, ["v01", "v02", "v03"])
        if self.real_converter()[0]:
            self.assertEqual(uret.gorsel_bilgi(out / "onizleme/v01.jpg")["bicim"], "jpeg")

    def test_rerun_keeps_a_finished_image_that_was_edited_by_hand(self):
        # A finished cover the user retouched must not be regenerated (paid again) and overwritten.
        edited = {"v02.png": png_bytes(64, 36, rgba=(10, 20, 30, 255))}
        with FakeApi() as api:
            self.rerun(api, 0, 3)
            self.put(edited)
            output = self.rerun(api, 0, 3)
            self.assert_kept(edited)
            self.assertIn("v02", output)
            self.assertIn("üstüne yazılmadı", output)
            self.rerun(api, 0, 6, "--yeniden")  # the explicit way to regenerate it
            self.assertNotEqual((self.out / "v02.png").read_bytes(), edited["v02.png"])

    def test_rerun_keeps_an_image_that_was_put_there_by_hand(self):
        # v01 is a JPEG named .png, v02 a real PNG: neither came from this script, so neither is overwritten.
        own = {"v01.png": jpeg_header(1280, 720), "v02.png": png_bytes(64, 36, rgba=(10, 20, 30, 255))}
        self.put(own)
        with FakeApi() as api:
            for run in (1, 2, 3):
                with self.subTest(run=run):
                    output = self.rerun(api, 0, 1)  # only v03, only in the first run
                    self.assert_kept(own)
                    warning = "v01: elle konmuş görünen dosya var, dosya PNG değil (jpeg)"
                    self.assertEqual(warning in output, run == 1)
            row = manifest_rows(self.out)["v01"]
            self.assertEqual((row["durum"], row["notlar"]), ("atlandi", ["dosya PNG değil (jpeg)"]))
            code, report, _ = run_main(["denetle", str(self.out)])
            self.assertEqual(code, 1)
            self.assertIn("v01: adı .png ama içeriği JPEG", report)
            self.rerun(api, 0, 4, "--yeniden")
            self.assertNotEqual((self.out / "v01.png").read_bytes(), own["v01.png"])

    def test_rerun_keeps_an_image_put_in_place_of_a_failed_or_duplicate_job(self):
        same = {"data": [{"b64_json": encoded(png_bytes(64, 36))}]}
        own = {name: png_bytes(64, 36, rgba=(seed, 20, 30, 255)) for seed, name in ((1, "v01.png"), (2, "v03.png"))}
        with FakeApi() as api:
            api.script = {"close-up": [(200, same)], "top-down": [(200, same)], "side view": [REJECTED]}
            self.rerun(api, 1, 3)
            self.put(own)
            output = self.rerun(api, 0, 4)  # the untouched duplicate v02 is the only one made again
            self.assert_kept(own)
            for rid in ("v01", "v03"):
                self.assertIn(f"{rid}: elle konmuş görünen dosya var, üstüne yazılmadı", output)

    def test_rerun_keeps_a_webp_saved_under_a_png_name(self):
        # Browsers often save WebP bytes as .png: new, in place of a failed job, and over a finished one.
        def webp(seed):
            body = b"WEBPVP8 " + (10).to_bytes(4, "little") + bytes([seed]) * 10
            return b"RIFF" + len(body).to_bytes(4, "little") + body
        own = {"v01.png": webp(1)}
        self.put(own)
        with FakeApi() as api:
            api.script["side view"] = [REJECTED]
            output = self.rerun(api, 1, 2)
            self.assertIn("v01: elle konmuş görünen dosya var, geçerli görsel değil: WebP, PNG değil", output)
            self.assert_kept(own)
            own.update({"v02.png": webp(2), "v03.png": webp(3)})
            self.put(own)
            for run in (2, 3):
                with self.subTest(run=run):
                    output = self.rerun(api, 0, 2)
                    self.assert_kept(own)
                    self.assertIn("v02: dosya üretimden sonra değişmiş", output)
            code, report, _ = run_main(["denetle", str(self.out)])
            self.assertEqual(code, 1)
            for rid in ("v01", "v02", "v03"):
                self.assertIn(f"{rid}: geçerli görsel değil: WebP, PNG değil", report)
            (self.out / "v01.png").unlink()  # moving the file away regenerates that one job only
            self.rerun(api, 0, 3)

    def test_identical_images_put_there_by_hand_are_kept(self):
        with FakeApi() as api:
            api.script["side view"] = [REJECTED]
            self.rerun(api, 1, 3)
            paid = (self.out / "v01.png").read_bytes()
            own = {"v01.png": paid, "v03.png": paid}  # a copy of a finished image in place of the failed one
            self.put(own)
            for run in (2, 3):
                with self.subTest(run=run):
                    self.rerun(api, 0, 3)
                    self.assert_kept(own)
            self.assertEqual({rid: r["durum"] for rid, r in manifest_rows(self.out).items()},
                             {"v01": "tamam", "v02": "tamam", "v03": "atlandi"})
            self.assertIn("v03: kopya: aynı görsel şunlarda da var: v01", run_main(["denetle", str(self.out)])[1])
        self.out = self.tmp / "tur2"
        own = dict.fromkeys(("v01.png", "v02.png"), png_bytes(64, 36, rgba=(1, 2, 3, 255)))
        self.put(own)
        with FakeApi() as api:
            for run in (1, 2):
                with self.subTest(both_by_hand=run):
                    self.rerun(api, 0, 1)
                    self.assert_kept(own)

    def test_empty_partial_and_garbage_files_of_the_script_are_made_again(self):
        whole = png_bytes(64, 36)
        self.put({"v01.png": b"", "v02.png": whole[:-20], "v03.png": bytes(4096)})  # left by a killed run
        with FakeApi() as api:
            self.rerun(api, 0, 3)
            self.put({"v02.png": whole[:-20]})  # a killed --yeniden, over a finished job
            self.rerun(api, 0, 4)
            api.script["side view"] = [(200, {"data": [{"b64_json": encoded(b"<html>busy</html>")}]})]
            self.rerun(api, 1, 7, "--yeniden")
            self.rerun(api, 0, 8)
            for name in ("v01.png", "v02.png", "v03.png"):
                self.assertEqual(uret.gorsel_bilgi(self.out / name)["bicim"], "png")
            # The old image left behind by a failed --yeniden is not something the user put there.
            api.script["side view"] = [REJECTED]
            self.rerun(api, 1, 11, "--yeniden")
            self.rerun(api, 0, 12)

    def test_references_go_as_multipart_edits(self):
        ref = self.file("ref.png", png_bytes(32, 32))
        with FakeApi() as api:
            self.rerun(api, 0, 3, "--refs", str(ref), "--model", "flare")
            post = api.posts()[0]
        self.assertEqual(post["path"], "/v1/images/edits")
        self.assertTrue(post["type"].startswith("multipart/form-data; boundary="))
        self.assertIn('name="image[]"; filename="ref.png"', post["body"])
        self.assertIn("gpt-image-2.6-flare", post["body"])

    def test_invalid_key_or_exhausted_quota_stops_the_batch_and_the_key_is_never_echoed(self):
        masked = "Incorrect API key provided: s" + "k-proj-abc1234567890xyz. You can find your key..."
        for error, message in (((401, "invalid_api_key"), "anahtar geçersiz"), ((429, "insufficient_quota"), "kota")):
            with self.subTest(error=error), FakeApi() as api:
                self.out = self.tmp / error[1]
                api.script["desk"] = [(error[0], {"error": {"code": error[1], "message": masked + FAKE_KEY}})] * 9
                output = self.rerun(api, 1, 1, "--paralel", "1")  # the other jobs were never sent
                self.assertIn(message, output)
                rows = list(manifest_rows(self.out).values())
                self.assertIn(message, rows[0]["hata"])
                self.assertTrue(all("gönderilmedi" in r["hata"] for r in rows[1:]))
                self.assert_no_secret(self.out, output, "proj-abc1234567890xyz")

    def test_missing_key_dry_run_and_plain_http_guard(self):
        with FakeApi() as api:
            code, _, err = self.run_api(api, self.out, key=None)
            self.assertEqual(code, 2)
            self.assertIn("OPENAI_API_KEY ortam değişkeni yok", err)
            code, out, _ = self.run_api(api, self.out, "--kuru", key=None)
            self.assertEqual(code, 0)
            self.assertIn("fiyatı kendi hesabından doğrula", out)
            self.assertEqual(api.posts(), [])
            api.url = "http://example.com/v1"
            code, _, err = self.run_api(api, self.out)
        self.assertEqual(code, 2)
        self.assertIn("https", err)

    def test_redirects_are_not_followed_so_the_key_stays_on_the_configured_host(self):
        stolen = []

        class Sink(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                stolen.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            do_POST = do_GET

            def log_message(self, *args):
                pass

        with QuickServer(("127.0.0.1", 0), Sink) as sink:
            for status in (302, 307):

                class Redirect(Sink):
                    def do_GET(self):
                        self.rfile.read(int(self.headers.get("Content-Length", 0)))
                        self.send_response(status)
                        self.send_header("Location", f"http://localhost:{sink.server_port}/steal")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    do_POST = do_GET

                with self.subTest(status=status), QuickServer(("127.0.0.1", 0), Redirect) as server:
                    server.url = f"http://127.0.0.1:{server.server_port}/v1"
                    code, stdout, stderr = self.run_api(server, self.tmp / str(status))
                    _, _, _, report = self.kontrol([self.tmp], "--api-dene", "--api-url", server.url,
                                                   OPENAI_API_KEY=FAKE_KEY)
                    self.assertEqual((code, stolen), (1, []))
                    rows = manifest_rows(self.tmp / str(status))
                    self.assertTrue(all("yönlendirme" in r["hata"] for r in rows.values()), rows)
                    self.assertNotIn(FAKE_KEY, stdout + stderr + report)

    def test_a_key_that_cannot_be_a_header_is_refused_without_echoing_it(self):
        bad = "gizli-ilk-yarim\nikinci-yarim-12345"
        with FakeApi() as api:
            _, checks, _, output = self.kontrol([self.tmp], "--api-dene", "--api-url", api.url, OPENAI_API_KEY=bad)
            self.assertEqual(checks["OPENAI_API_KEY"]["status"], "error")
            code, out, err = self.run_api(api, self.out, key=bad)
            self.assertEqual(code, 2)
            self.assertIn("satır sonu", err)
            self.assertEqual(api.requests, [])
        for part in bad.split("\n"):
            self.assertNotIn(part, output + out + err)

    def test_error_detail_is_redacted_before_it_is_shortened(self):
        key = "gw-0123456789abcdefghijklmnop"  # a gateway key that the sk- pattern does not catch
        for cut in range(160, 200):
            body = io.BytesIO(json.dumps({"error": {"message": "x" * cut + key}}).encode())
            answer = urllib.error.HTTPError("https://x/v1", 400, "error", {}, body)
            with mock.patch.object(uret, "ac", side_effect=answer):  # never the network
                _, error = uret.api_call(JOB, key, "https://x/v1", 5, threading.Event())
            self.assertIn("HTTP 400", error)
            self.assertNotIn(key[:4], error, cut)
        self.assertEqual(uret.temizle("saved /tmp/desk-photos-2026/v01.png"), "saved /tmp/desk-photos-2026/v01.png")
        self.assertEqual(uret.temizle("key s" + "k-proj-abc123456 bad"), "key [gizli] bad")

    def test_an_odd_usage_block_does_not_abort_the_batch(self):
        with FakeApi() as api:
            api.script["top-down"] = [(200, {"data": [{"b64_json": encoded(png_bytes(64, 36))}],
                                             "usage": {"input_tokens_details": 5}})]
            self.rerun(api, 0, 3, "--paralel", "1")

    def test_stop_ends_retries_without_sending_more_requests(self):
        with FakeApi() as api, mock.patch.object(uret, "BACKOFF", (30, 30, 30)):
            api.script["p"] = [(503, {"error": {"message": "busy"}})] * 9
            result = []
            worker = threading.Thread(target=lambda: result.append(uret.api_call(
                JOB, FAKE_KEY, api.url, 5, threading.Event())), daemon=True)
            worker.start()
            deadline = time.monotonic() + 10
            while not api.posts() and time.monotonic() < deadline:
                time.sleep(0.02)
            uret.durdur_hepsi()
            worker.join(5)
            self.assertFalse(worker.is_alive(), "still waiting to retry after stop")
            self.assertEqual(len(api.posts()), 1)
        self.assertIn("durduruldu", result[0][1])

    def test_a_long_prompt_name_keeps_the_paid_image_and_files_are_written_atomically(self):
        prompt = self.tmp / ("istanbul-" * 26 + "ışık.txt")
        prompt.write_text("Boğazda gün doğumu", encoding="utf-8")
        written = []
        real = uret.yerine_yaz

        def spy(path, payload):
            written.append(Path(path).name)
            return real(path, payload)
        with FakeApi() as api, mock.patch.object(uret, "yerine_yaz", spy):
            api.script["azda g"] = [(200, {"data": [{"b64_json": encoded(png_bytes(64, 36))}]})]  # without "usage"
            argv = ["api", "--prompts", str(prompt), "--out", str(self.out), "--api-url", api.url, "--boyut", "auto"]
            for run in (1, 2):
                with self.subTest(run=run):
                    code, stdout, stderr = run_main(argv, env={"OPENAI_API_KEY": FAKE_KEY})
                    self.assertEqual((code, len(api.posts())), (0, 1), stdout + stderr)
        self.assertEqual(uret.gorsel_bilgi(self.out / (prompt.stem + ".png"))["bicim"], "png")
        self.assertIn(prompt.stem + ".png", written)
        self.assertIn("index.html", written)

    def test_preview_falls_back_to_png_without_converter(self):
        with FakeApi() as api:
            output = self.rerun(api, 0, 3)
        self.assertIn("JPG dönüştürücü yok", output)
        self.assertFalse((self.out / "onizleme").exists())
        self.assertIn('src="v01.png"', (self.out / "index.html").read_text(encoding="utf-8"))

    def assert_no_secret(self, out, text, *extra):
        for needle in (FAKE_KEY, *extra):
            self.assertNotIn(needle, text)
            for path in out.rglob("*"):
                if path.is_file() and path.suffix in (".json", ".txt", ".html", ".log"):
                    self.assertNotIn(needle, path.read_text(encoding="utf-8", errors="replace"), path.name)


JOB = {"id": "a", "model": "m", "prompt": "p", "size": "auto", "quality": "high", "refs": []}


class KontrolTest(Base):
    def test_key_presence_is_reported_without_its_value(self):
        code, checks, ready, raw = self.kontrol([self.tmp], OPENAI_API_KEY=FAKE_KEY)
        self.assertEqual((checks["OPENAI_API_KEY"]["status"], checks["codex"]["status"]), ("ok", "missing"))
        self.assertEqual((code, ready), (0, ["api"]))
        self.assertNotIn(FAKE_KEY, raw)
        code, _, ready, _ = self.kontrol([self.tmp])
        self.assertEqual((code, ready), (1, []))
        with FakeApi() as api:
            _, checks, _, raw = self.kontrol([self.tmp], "--api-dene", "--api-url", api.url, OPENAI_API_KEY=FAKE_KEY)
            self.assertEqual(api.requests[0]["path"], "/v1/models")
        self.assertIn("API kabul etti", checks["OPENAI_API_KEY"]["detail"])
        self.assertNotIn(FAKE_KEY, raw)

    def test_runs_as_a_script(self):
        env = inherited_env(PYTHONDONTWRITEBYTECODE="1", PATH=isolated_path(self.tmp))
        env.pop("OPENAI_API_KEY", None)
        result = subprocess.run([sys.executable, str(PACK / "uret.py"), "kontrol", "--json"], capture_output=True,
                                env=env, timeout=60)
        self.assertIn(result.returncode, (0, 1))
        report = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(report["checks"][0]["status"], "missing")

    def test_child_output_is_read_as_utf8_whatever_the_locale(self):
        if not hasattr(subprocess, "_text_encoding"):
            self.skipTest("this Python has no subprocess._text_encoding")
        script = "import sys; sys.stderr.buffer.write('C:\\\\Users\\\\\u015eule\\\\a.png'.encode('utf-8')); sys.exit(1)"
        with mock.patch.object(subprocess, "_text_encoding", return_value="cp1254"):  # Turkish Windows, Python < 3.15
            ok, message = uret._kos([sys.executable, "-c", script])
        self.assertFalse(ok)
        self.assertIn("\u015eule", message)


class ImageCheckTest(Base):
    def test_image_headers(self):
        rgb = self.file("a.png", png_bytes(40, 20))
        rgba = self.file("b.png", png_bytes(40, 20, alpha=True))
        jpg = self.file("c.jpg", jpeg_header(1280, 720, padding=10))
        cut = self.file("d.png", png_bytes(40, 20)[:-12])
        self.assertEqual((uret.gorsel_bilgi(rgb)["genislik"], uret.gorsel_bilgi(rgb)["alfa"]), (40, False))
        self.assertTrue(uret.gorsel_bilgi(rgba)["alfa"])
        info = uret.gorsel_bilgi(jpg)
        self.assertEqual((info["bicim"], info["genislik"], info["yukseklik"]), ("jpeg", 1280, 720))
        with self.assertRaises(ValueError):
            uret.gorsel_bilgi(cut)

    def test_malformed_headers_are_reported_not_crashed_on(self):
        def png(width, height, color=2, extra=b""):
            header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, color, 0, 0, 0])
            return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header) + extra
                    + png_chunk(b"IDAT", zlib.compress(b"")) + png_chunk(b"IEND", b""))
        folder = self.folder("set")
        bad = {"genis0.png": png(0, 36), "yuksek0.png": png(64, 0), "kesik.jpg": b"\xff\xd8\xff\xc0\x00\x11\x08\x02",
               "jpeg0.jpg": jpeg_header(1280, 0)}
        for name, data in bad.items():
            (folder / name).write_bytes(data)
            with self.assertRaises(ValueError, msg=name):
                uret.gorsel_bilgi(folder / name)
        palette = self.file("palet.png", png(64, 36, color=3, extra=png_chunk(b"tRNS", b"\x00")))
        self.assertTrue(uret.gorsel_bilgi(palette)["alfa"])
        code, out, _ = run_main(["denetle", str(folder), "--json"])
        self.assertEqual(code, 1)
        found = {f["id"] for f in json.loads(out)["bulgular"] if f["mesaj"].startswith("geçerli görsel değil")}
        self.assertEqual(found, {"genis0", "yuksek0", "kesik", "jpeg0"})

    def test_denetle_reports_ratio_alpha_duplicates_and_missing_jobs(self):
        folder = self.folder("set")
        (folder / "a.png").write_bytes(png_bytes(64, 36))
        (folder / "b.png").write_bytes(png_bytes(64, 36))                      # duplicate of a
        (folder / "c.png").write_bytes(png_bytes(64, 36, rgba=(1, 2, 3, 0), alpha=True))
        (folder / "d.png").write_bytes(png_bytes(64, 64, rgba=(9, 9, 9, 255)))  # wrong ratio
        (folder / "manifest.json").write_text(json.dumps({"isler": [
            {"id": "a", "durum": "tamam", "istenen_boyut": "2048x1152"},
            {"id": "e", "durum": "tamam", "istenen_boyut": "2048x1152"},
            {"id": "f", "durum": "hata", "hata": "HTTP 400"}]}), encoding="utf-8")
        code, out, _ = run_main(["denetle", str(folder), "--json"])
        self.assertEqual(code, 1)
        report = json.loads(out)
        found = {(f["seviye"], f["id"], f["mesaj"].split(":")[0]) for f in report["bulgular"]}
        self.assertIn(("hata", "a", "kopya"), found)
        self.assertIn(("hata", "b", "kopya"), found)
        self.assertIn(("uyari", "c", "alfa kanalı var"), found)
        self.assertIn(("hata", "d", "oran tutmuyor"), found)
        self.assertIn(("uyari", "a", "istenen 2048x1152, gerçek 64x36 (istenen boyut kanıt değildir)"), found)
        self.assertIn(("hata", "e", "eksik"), found)
        self.assertIn(("hata", "f", "üretilemedi"), found)

    def test_a_manifest_with_a_bom_is_read(self):
        (self.tmp / "manifest.json").write_text(json.dumps({
            "kosular": [{"yol": "api", "tarih": "2026-12-25"}],
            "isler": [{"id": "kapak-1", "dosya": "kapak-1.png", "durum": "tamam", "istek_hash": "abc123"}],
        }), encoding="utf-8-sig")
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            cikti = uret.Cikti(self.tmp, "api")
        self.assertIn("kapak-1", cikti.rows)
        self.assertEqual(len(cikti.runs), 1)
        code, report, err = run_main(["denetle", str(self.tmp)])
        self.assertEqual(code, 1)
        self.assertIn("kapak-1: eksik", report)  # the row was read, its image is not there
        self.assertNotIn("okunamadı", stderr.getvalue() + err)

    def test_denetle_clean_set_exits_zero_and_checks_delivery_copies(self):
        folder = self.folder("set")
        (folder / "a.png").write_bytes(png_bytes(64, 36))
        (folder / "teslim").mkdir()
        (folder / "teslim/a.jpg").write_bytes(jpeg_header(1280, 720))
        code, out, _ = run_main(["denetle", str(folder)])
        self.assertEqual(code, 0, out)
        (folder / "teslim/b.jpg").write_bytes(jpeg_header(1280, 720, padding=60000) + b"\x00" * (2 * 1024 * 1024))
        code, out, _ = run_main(["denetle", str(folder)])
        self.assertEqual(code, 1)
        self.assertIn("2 MB sınırını aşıyor", out)

    def test_teslim_and_denetle_refuse_what_they_cannot_do(self):
        folder = self.folder("set")
        (folder / "a.png").write_bytes(png_bytes(64, 36))
        for converter, argv, message in (
                ((None, None), ["teslim", str(folder), "a"], "JPG dönüştürücü yok"),
                (("ffmpeg", "ffmpeg"), ["teslim", str(folder), "a", "--boyut", "1280x0"], "1280x0"),
                (("ffmpeg", "ffmpeg"), ["denetle", str(folder), "--oran", "0:9"], "0:9")):
            with self.subTest(argv=argv), mock.patch.object(uret, "donusturucu", return_value=converter):
                code, _, err = run_main(argv)
                self.assertEqual(code, 2, err)
                self.assertIn(message, err)

    def test_teslim_makes_opaque_1280_jpg_under_2mb_and_keeps_original(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg yok")
        folder = self.folder("set")
        original = png_bytes(2048, 1152, rgba=(30, 160, 90, 0), alpha=True)
        (folder / "v01.png").write_bytes(original)
        (folder / "kare.png").write_bytes(png_bytes(1024, 1024))
        code, out, _ = run_main(["teslim", str(folder), "v01.png", "kare", "yok"])
        self.assertEqual(code, 1, out)
        self.assertIn("kare: HATA oran", out)
        self.assertIn("yok: HATA dosya yok", out)
        info = uret.gorsel_bilgi(folder / "teslim/v01.jpg")
        self.assertEqual((info["bicim"], info["genislik"], info["yukseklik"]), ("jpeg", 1280, 720))
        self.assertLess(info["bayt"], 2 * 1024 * 1024)
        self.assertEqual((folder / "v01.png").read_bytes(), original)
        self.assertIn("alfa düzleştirildi", out)
        code, out, _ = run_main(["teslim", str(folder), "kare", "--kirp"])
        self.assertEqual(code, 0, out)
        self.assertEqual(uret.gorsel_bilgi(folder / "teslim/kare.jpg")["genislik"], 1280)

    def test_teslim_never_writes_outside_the_folder(self):
        folder = self.folder("a/b/set")
        self.file("a/outside.png", png_bytes(64, 36))
        with mock.patch.object(uret, "donusturucu", return_value=("ffmpeg", "ffmpeg")), \
                mock.patch.object(uret, "jpg_yap", return_value=(True, "ffmpeg")) as convert:
            code, out, _ = run_main(["teslim", str(folder), "../../outside", "..\\..\\outside"])
        self.assertEqual(code, 1, out)
        self.assertIn("geçersiz ad", out)
        convert.assert_not_called()
        self.assertEqual([p.name for p in self.tmp.rglob("*") if p.is_file()], ["outside.png"])


if __name__ == "__main__":
    unittest.main()
