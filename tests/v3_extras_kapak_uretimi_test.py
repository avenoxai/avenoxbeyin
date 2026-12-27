"""Offline batch cover tests and shared fixtures for the cover CLI."""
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
import zlib

from tests.v3_kapak_fake import png_bytes
from tests.v3_package_helpers import HANG_GUARD, inherited_env, isolated_path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kapak-uretimi"
FAKE_KEY = "test-anahtar-0123456789abcdef"
FAKE = Path(__file__).with_name("v3_kapak_fake.py").resolve()
with mock.patch.object(sys, "dont_write_bytecode", True):
    spec = importlib.util.spec_from_file_location("kapak_uret", PACK / "uret.py")
    uret = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(uret)


def rows_for(out):
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    return {r["id"]: r for r in manifest["isler"]}


def jpeg_header(width, height, padding=0):
    sof = b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + b"\x01\x11\x00" * 3
    app = b"\xff\xe0" + (2 + padding).to_bytes(2, "big") + b"\x00" * padding if padding else b""
    return b"\xff\xd8" + app + sof + b"\xff\xd9"


def cover_env(**extra):
    env = inherited_env(PYTHONDONTWRITEBYTECODE="1")
    for name in list(env):
        if name == "OPENAI_API_KEY" or name.startswith(("KAPAK_", "AGY_TEST_", "FAKE_CODEX_")):
            del env[name]
    env.update(extra)
    return env


def run_main(argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    environ = cover_env(**(env or {}))
    with mock.patch.dict(os.environ, environ, clear=True), redirect_stdout(out), redirect_stderr(err):
        try:
            code = uret.main(argv)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def write_example(folder):
    (folder / "temel.txt").write_text("A calm desk scene, headline exactly \"İLK DENEME\".\n", encoding="utf-8")
    (folder / "acilar.txt").write_text("# yorum\nclose-up\n\ntop-down\nside view\n", encoding="utf-8")
    return folder / "temel.txt", folder / "acilar.txt"


class QuickServer(http.server.ThreadingHTTPServer):
    """HTTPServer.server_bind resolves the host name (getfqdn), which can stall on some networks."""
    daemon_threads = True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class FakeApi:
    """Scripted responses per prompt marker; records every request."""

    def __init__(self):
        self.requests = []
        self.redirect = None
        self.hold = None
        self.script = {}  # marker -> list of (status, body) consumed in order
        self.lock = threading.Lock()
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                api.requests.append({"path": self.path})
                self._send(200, {"data": []})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                text = body.decode("utf-8", "replace")
                with api.lock:
                    api.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                         "type": self.headers.get("Content-Type"), "body": text, "raw": body})
                    status, payload = 200, None
                    for marker, steps in api.script.items():
                        if marker in text and steps:
                            status, payload = steps.pop(0)
                            break
                if payload is None:
                    seed = hashlib.md5(text.encode()).digest()
                    image = png_bytes(64, 36, rgba=(seed[0], seed[1], seed[2], 255))
                    payload = {"data": [{"b64_json": base64.b64encode(image).decode()}], "size": "64x36",
                               "usage": {"input_tokens_details": {"text_tokens": 100, "image_tokens": 0},
                                         "output_tokens": 1000}}
                self._send(status, payload)

            def _send(self, status, payload):
                if api.hold:
                    api.hold.wait(90)
                    return  # the double stop test has closed the connection
                if api.redirect:
                    code, target = api.redirect
                    self.send_response(code)
                    self.send_header("Location", target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = QuickServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def posts(self):
        return [r for r in self.requests if "body" in r]


class LimitFromHang(subprocess.Popen):
    """On a slow runner, apply the short timeout only to the job that signalled a hang."""

    def __init__(self, *args, **kwargs):
        self.work = Path(kwargs.get("cwd") or ".")
        super().__init__(*args, **kwargs)

    def communicate(self, input=None, timeout=None):
        guard = time.monotonic() + HANG_GUARD
        while True:
            try:
                return super().communicate(input, timeout=timeout)
            except subprocess.TimeoutExpired:
                if (self.work / "hanging").exists() or time.monotonic() > guard:
                    raise
                input = None  # already handed over by the first call


def launcher(folder, name="codex", wrapper=False):
    """Simulate the npm launcher with a child process when wrapper=True."""
    tool = Path(name).stem
    if os.name == "nt":
        path = folder / (tool + ".cmd")
        path.write_text(f'@"{sys.executable}" "{FAKE}" {tool} %*\r\n', encoding="utf-8")
    else:
        path = folder / name
        start = "" if wrapper else "exec "
        path.write_text(f"#!/bin/sh\n{start}'{sys.executable}' '{FAKE}' {tool} \"$@\"\n", encoding="utf-8")
        path.chmod(0o755)
    return path


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # an exited child that nobody has reaped yet is not running
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        pass
    try:  # an orphan: a container without an init process never reaps it
        status = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        return status.rpartition(")")[2].split()[0] != "Z"
    except (OSError, IndexError):
        return True


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(uret, "BACKOFF", (0, 0, 0)))
        self.addCleanup(uret._durdurmayi_sifirla)

    def assert_stopped(self, pids):
        deadline = time.monotonic() + 20
        while any(map(_alive, pids)) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(any(map(_alive, pids)), "agent still running")

    def write_jobs(self, *rows):
        jobs = self.pack / "jobs.jsonl"
        jobs.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return jobs


class PackTest(Base):
    def test_pack_imports_as_skill_with_script_and_example(self):
        spec = importlib.util.spec_from_file_location("v3_skills_kapak", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
        skills = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(skills)
        vault = self.tmp / "vault"; vault.mkdir()
        state = self.tmp / "state"; state.mkdir()
        result = skills.import_skill(vault, state, PACK, mode="copy")
        self.assertEqual(result["conflicts"], [])
        for side in (".agents", ".claude"):
            root = vault / side / "skills/kapak-uretimi"
            for name in ("SKILL.md", "README.md", "uret.py", "ornek/temel.txt", "ornek/acilar.txt", "ornek/jobs.jsonl"):
                self.assertEqual((root / name).read_bytes(), (PACK / name).read_bytes(), f"{side}/{name}")
        self.assertFalse(list(PACK.rglob("__pycache__")))

    def test_skill_front_matter_triggers_and_links(self):
        text = (PACK / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(front)
        self.assertIn("name: kapak-uretimi", front.group(1).splitlines())
        description = re.search(r"(?m)^description: (.+)$", front.group(1)).group(1)
        for trigger in ("kapak üret", "thumbnail", "kapak seçenekleri", "40 farklı açı", "A/B için kapak",
                        "Codex ile görsel üret", "toplu görsel", "Kullanma"):
            self.assertIn(trigger, description)
        for path in PACK.rglob("*.md"):
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", path.read_text(encoding="utf-8")):
                self.assertTrue((path.parent / target).exists(), f"{path.name}: {target}")
        for command in ("kontrol", "api", "codex", "agy", "denetle", "teslim", "--kuru"):
            self.assertIn(command, text)

    def test_pack_is_brand_neutral_secret_free_and_typographically_clean(self):
        forbidden = re.compile(r"avenox(?!beyin)|limon|\btaha\b|/Users/|s[k]-", re.I)
        dashes = re.compile("[" + "".join(map(chr, (0x2014, 0x2013, 0xE2, 0xC2))) + "]")
        design = PACK.parent / "gorsel-tasarim"
        files = [p for p in PACK.rglob("*") if p.is_file()] + list(design.rglob("*.md")) + [Path(__file__)]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for n, line in enumerate(text.splitlines(), 1):
                if path != Path(__file__):
                    self.assertIsNone(forbidden.search(line), f"{path.name}:{n}: {line}")
                self.assertIsNone(dashes.search(line), f"{path.name}:{n}")

    def test_readme_has_a_dry_run_for_each_route(self):
        text = (PACK / "README.md").read_text(encoding="utf-8")
        examples = re.findall(r"^python3 uret.py (.+ --kuru)$", text, re.M)
        self.assertEqual({line.split()[0] for line in examples}, {"api", "codex", "agy"})
        for line in examples:
            argv = [str(PACK / a) if a.startswith("ornek/") else a for a in line.split()]
            argv[argv.index("--out") + 1] = str(self.tmp / "o")
            self.assertEqual(run_main(argv)[0], 0)

    def test_examples_build_jobs_for_all_paths(self):
        for argv in (["--temel", str(PACK / "ornek/temel.txt"), "--acilar", str(PACK / "ornek/acilar.txt")],
                     ["--jobs", str(PACK / "ornek/jobs.jsonl")]):
            for path in ("api", "codex", "agy"):
                code, out, err = run_main([path, *argv, "--out", str(self.tmp / "o"), "--kuru"])
                self.assertEqual(code, 0, err)
                self.assertIn("Hiçbir şey üretilmedi", out)
                self.assertFalse((self.tmp / "o").exists())


class JobsTest(Base):
    def args(self, **kw):
        base = dict(prompts=None, temel=None, acilar=None, jobs=None, ortak=None, refs=None,
                    model="m", boyut="2048x1152", kalite="high")
        base.update(kw)
        return type("A", (), base)()

    def test_three_formats_and_common_prefix(self):
        temel, acilar = write_example(self.tmp)
        brief = self.tmp / "brif.txt"; brief.write_text("BRIEF", encoding="utf-8")
        jobs = uret.build_jobs(self.args(temel=temel, acilar=acilar, ortak=brief), "api")
        self.assertEqual([j["id"] for j in jobs], ["v01", "v02", "v03"])
        self.assertTrue(all(j["prompt"].startswith("BRIEF\n\n") for j in jobs))
        self.assertIn("top-down", jobs[1]["prompt"])
        folder = self.tmp / "p"; folder.mkdir()
        (folder / "b.txt").write_text("two", encoding="utf-8"); (folder / "a.txt").write_text("one", encoding="utf-8")
        self.assertEqual([j["id"] for j in uret.build_jobs(self.args(prompts=[str(folder)]), "api")], ["a", "b"])
        sub = self.tmp / "j"; sub.mkdir()
        (sub / "ref.png").write_bytes(png_bytes(32, 32))
        (sub / "p.txt").write_text("from file", encoding="utf-8")
        (sub / "jobs.jsonl").write_text(
            '{"id": "x y", "prompt_file": "p.txt", "refs": ["ref.png"], "model": "flare", "size": "1024x1024"}\n\n'
            '{"prompt": "inline"}\n', encoding="utf-8-sig")  # a BOM, as Windows Notepad may write
        jobs = uret.build_jobs(self.args(jobs=str(sub / "jobs.jsonl")), "api")
        self.assertEqual(jobs[0]["id"], "x-y")
        self.assertEqual(jobs[0]["model"], "gpt-image-2.6-flare")
        self.assertEqual(jobs[0]["refs"], [str((sub / "ref.png").resolve())])
        self.assertEqual((jobs[1]["id"], jobs[1]["model"], jobs[1]["size"]), ("j03", "m", "2048x1152"))

    def test_bad_definitions_fail_with_turkish_messages(self):
        temel, acilar = write_example(self.tmp)
        cases = [
            (dict(temel=temel), "birlikte"),
            (dict(temel=temel, acilar=acilar, refs=[str(self.tmp / "yok.png")]), "referans görsel yok"),
            (dict(temel=temel, acilar=acilar, boyut="1000x1000"), "geçersiz boyut"),
            (dict(), "iş tanımı yok"),
        ]
        for kw, message in cases:
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                uret.build_jobs(self.args(**kw), "api")
            self.assertIn(message, err.getvalue())

    def test_common_brief_does_not_fill_in_a_missing_prompt(self):
        brief = self.tmp / "brif.txt"
        brief.write_text("ortak brif", encoding="utf-8")
        jobs = self.tmp / "isler.jsonl"
        jobs.write_text(json.dumps({"id": "kapak", "promt": "alan adı yanlış yazılmış"}), encoding="utf-8")
        folder = self.tmp / "istekler"
        folder.mkdir()
        (folder / "bos.txt").write_text("\n", encoding="utf-8")
        for definition in (["--jobs", str(jobs)], ["--prompts", str(folder)]):
            with self.subTest(definition=definition[0]):
                code, _, err = run_main(["api", *definition, "--ortak", str(brief), "--out",
                                         str(self.tmp / "o"), "--kuru"])
                self.assertEqual(code, 2, err)
                self.assertIn("istek boş", err)
                self.assertIn("--ortak tek başına istek sayılmaz", err)  # the brief was given: say what is missing
        jobs.write_text(json.dumps({"id": "kapak", "prompt": "sahne"}), encoding="utf-8")
        code, out, err = run_main(["api", "--jobs", str(jobs), "--ortak", str(brief), "--out",
                                   str(self.tmp / "o"), "--kuru"])
        self.assertEqual(code, 0, err)
        self.assertIn("%d karakter" % len("ortak brif\n\nsahne"), out)

    def test_image_headers(self):
        rgb = self.tmp / "a.png"; rgb.write_bytes(png_bytes(40, 20))
        rgba = self.tmp / "b.png"; rgba.write_bytes(png_bytes(40, 20, alpha=True))
        jpg = self.tmp / "c.jpg"; jpg.write_bytes(jpeg_header(1280, 720, padding=10))
        cut = self.tmp / "d.png"; cut.write_bytes(png_bytes(40, 20)[:-12])
        self.assertEqual((uret.gorsel_bilgi(rgb)["genislik"], uret.gorsel_bilgi(rgb)["alfa"]), (40, False))
        self.assertTrue(uret.gorsel_bilgi(rgba)["alfa"])
        info = uret.gorsel_bilgi(jpg)
        self.assertEqual((info["bicim"], info["genislik"], info["yukseklik"]), ("jpeg", 1280, 720))
        with self.assertRaises(ValueError):
            uret.gorsel_bilgi(cut)


class ApiPathTest(Base):
    def test_preview_and_edit_warning_reuse_the_png_read(self):
        out = self.tmp / "o"
        image = out / "v01.png"
        with (FakeApi() as api, mock.patch.object(uret, "donusturucu", return_value=(None, None)),
              mock.patch.object(Path, "read_bytes", autospec=True, side_effect=Path.read_bytes) as read):
            self.assertEqual(self.run_api(api, out, "--yeniden")[0], 0)
            self.assertEqual(read.call_args_list.count(mock.call(image)), 1)
            image.write_bytes(png_bytes(32, 18))
            read.reset_mock()
            code, _, err = self.run_api(api, out)
            self.assertEqual(code, 0)
            self.assertIn("v01: dosya üretimden sonra değişmiş", err)
            self.assertEqual(read.call_args_list.count(mock.call(image)), 2)  # planning and execution

    def run_api(self, api, out, *extra, key=FAKE_KEY):
        temel, acilar = write_example(self.tmp)
        env = {"OPENAI_API_KEY": key} if key else None
        return run_main(["api", "--temel", str(temel), "--acilar", str(acilar), "--out", str(out),
                         "--api-url", api.url, "--paralel", "4", *extra], env=env)

    def test_success_retry_permanent_error_and_rerun_skip(self):
        out = self.tmp / "tur1"
        with FakeApi() as api:
            api.script["top-down"] = [(429, {"error": {"code": "rate_limit_exceeded", "message": "slow down"}})]
            api.script["side view"] = [(400, {"error": {"code": "moderation_blocked", "message": "rejected"}})]
            code, stdout, stderr = self.run_api(api, out)
            self.assertEqual(code, 1, stdout + stderr)
            posts = api.posts()
            self.assertEqual(len(posts), 4)  # v01 once, v02 twice (429 then ok), v03 once
            self.assertTrue(all(p["auth"] == "Bearer " + FAKE_KEY for p in posts))
            self.assertTrue(all(p["path"] == "/v1/images/generations" for p in posts))
            body = json.loads(posts[0]["body"])
            self.assertEqual((body["size"], body["quality"], body["model"]), ("2048x1152", "high", "gpt-image-2.6-sunburst"))
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            rows = {r["id"]: r for r in manifest["isler"]}
            self.assertEqual({k: r["durum"] for k, r in rows.items()}, {"v01": "tamam", "v02": "tamam", "v03": "hata"})
            self.assertIn("HTTP 400", rows["v03"]["hata"])
            self.assertEqual(rows["v01"]["gercek_boyut"], [64, 36])
            self.assertEqual(rows["v01"]["usd"], 0.0305)
            self.assertTrue(any("istenen 2048x1152, gelen 64x36" in n for n in rows["v01"]["notlar"]))
            self.assertTrue((out / "istek/v03.txt").read_text(encoding="utf-8").startswith("A calm desk"))
            self.assertIn("v03: hata", stdout)

            # Re-run: finished jobs are skipped, only v03 is sent again (and now succeeds).
            code, stdout, _ = self.run_api(api, out)
            self.assertEqual(code, 0, stdout)
            self.assertEqual(len(api.posts()), 5)
            self.assertIn("side view", api.posts()[-1]["body"])
            rows = rows_for(out)
            self.assertEqual({r["durum"] for r in rows.values()}, {"tamam"})
            self.assertEqual(rows["v01"]["usd"], 0.0305)  # earlier usage kept
        self.assert_no_secret(out, stdout + stderr)
        assert_layout(self, out, ["v01", "v02", "v03"])

    def test_rerun_keeps_a_finished_image_that_was_edited_by_hand(self):
        # A finished cover the user retouched must not be regenerated (paid again) and overwritten.
        out = self.tmp / "tur1"
        with FakeApi() as api:
            code, stdout, stderr = self.run_api(api, out)
            self.assertEqual(code, 0, stdout + stderr)
            sent = len(api.posts())
            edited = png_bytes(64, 36, rgba=(10, 20, 30, 255))
            (out / "v02.png").write_bytes(edited)
            code, stdout, stderr = self.run_api(api, out)
            self.assertEqual(code, 0, stdout + stderr)
            self.assertEqual(len(api.posts()), sent)
            self.assertEqual((out / "v02.png").read_bytes(), edited)
            self.assertIn("v02", stderr)
            self.assertIn("üstüne yazılmadı", stderr)
            # --yeniden is the explicit way to regenerate it.
            code, stdout, stderr = self.run_api(api, out, "--yeniden")
            self.assertEqual(code, 0, stdout + stderr)
            self.assertEqual(len(api.posts()), sent + 3)
            self.assertNotEqual((out / "v02.png").read_bytes(), edited)

    def test_rerun_keeps_an_image_that_was_put_there_by_hand(self):
        # v01 is a JPEG named .png, v02 a real PNG: neither came from this script, so neither is overwritten.
        out = self.tmp / "tur1"; out.mkdir()
        own = {"v01.png": jpeg_header(1280, 720), "v02.png": png_bytes(64, 36, rgba=(10, 20, 30, 255))}
        for name, data in own.items():
            (out / name).write_bytes(data)
        with FakeApi() as api:
            for run in (1, 2, 3):
                with self.subTest(run=run):
                    code, stdout, stderr = self.run_api(api, out)
                    self.assertEqual(code, 0, stdout + stderr)
                    self.assertEqual({name: (out / name).read_bytes() for name in own}, own)
                    self.assertEqual(len(api.posts()), 1)  # only v03, only in the first run
                    self.assertEqual("v01: elle konmuş görünen dosya var, dosya PNG değil (jpeg)" in stderr, run == 1)
            rows = rows_for(out)
            self.assertEqual((rows["v01"]["durum"], rows["v01"]["notlar"]), ("atlandi", ["dosya PNG değil (jpeg)"]))
            code, report, _ = run_main(["denetle", str(out)])
            self.assertEqual(code, 1)
            self.assertIn("v01: adı .png ama içeriği JPEG", report)
            self.assertEqual(self.run_api(api, out, "--yeniden")[0], 0)
            self.assertNotEqual((out / "v01.png").read_bytes(), own["v01.png"])

    def test_rerun_keeps_an_image_put_in_place_of_a_failed_or_duplicate_job(self):
        out = self.tmp / "tur1"
        same = {"data": [{"b64_json": base64.b64encode(png_bytes(64, 36)).decode()}]}
        with FakeApi() as api:
            api.script["close-up"] = [(200, same)]
            api.script["top-down"] = [(200, same)]
            api.script["side view"] = [(400, {"error": {"code": "moderation_blocked", "message": "rejected"}})]
            self.assertEqual(self.run_api(api, out)[0], 1)
            own = {name: png_bytes(64, 36, rgba=(seed, 20, 30, 255)) for seed, name in ((1, "v01.png"), (2, "v03.png"))}
            for name, data in own.items():
                (out / name).write_bytes(data)
            code, stdout, stderr = self.run_api(api, out)
            self.assertEqual(code, 0, stdout + stderr)
            self.assertEqual({name: (out / name).read_bytes() for name in own}, own)
            self.assertEqual(len(api.posts()), 4)  # the untouched duplicate v02 is the only one made again
            for rid in ("v01", "v03"):
                self.assertIn(f"{rid}: elle konmuş görünen dosya var, üstüne yazılmadı", stderr)

    def test_rerun_keeps_a_webp_saved_under_a_png_name(self):
        # Browsers often save WebP bytes as .png: new, in place of a failed job, and over a finished one.
        def webp(seed):
            body = b"WEBPVP8 " + (10).to_bytes(4, "little") + bytes([seed]) * 10
            return b"RIFF" + len(body).to_bytes(4, "little") + body
        out = self.tmp / "tur1"; out.mkdir()
        own = {"v01.png": webp(1)}
        (out / "v01.png").write_bytes(own["v01.png"])
        with FakeApi() as api:
            api.script["side view"] = [(400, {"error": {"code": "moderation_blocked", "message": "rejected"}})]
            code, stdout, stderr = self.run_api(api, out)
            self.assertEqual((code, len(api.posts())), (1, 2), stdout + stderr)
            self.assertIn("v01: elle konmuş görünen dosya var, geçerli görsel değil: WebP, PNG değil", stderr)
            self.assertEqual((out / "v01.png").read_bytes(), own["v01.png"])
            own.update({"v02.png": webp(2), "v03.png": webp(3)})
            for name in ("v02.png", "v03.png"):
                (out / name).write_bytes(own[name])
            for run in (2, 3):
                with self.subTest(run=run):
                    code, stdout, stderr = self.run_api(api, out)
                    self.assertEqual((code, len(api.posts())), (0, 2), stdout + stderr)
                    self.assertEqual({name: (out / name).read_bytes() for name in own}, own)
                    self.assertIn("v02: dosya üretimden sonra değişmiş", stderr)
            code, report, _ = run_main(["denetle", str(out)])
            self.assertEqual(code, 1)
            for rid in ("v01", "v02", "v03"):
                self.assertIn(f"{rid}: geçerli görsel değil: WebP, PNG değil", report)
            # Moving the file away regenerates that one job only.
            (out / "v01.png").unlink()
            self.assertEqual(self.run_api(api, out)[0], 0)
            self.assertEqual(len(api.posts()), 3)

    def test_a_finished_image_copied_by_hand_is_not_a_duplicate_to_make_again(self):
        out = self.tmp / "tur1"
        with FakeApi() as api:
            api.script["side view"] = [(400, {"error": {"code": "moderation_blocked", "message": "rejected"}})]
            self.assertEqual(self.run_api(api, out)[0], 1)
            paid = (out / "v01.png").read_bytes()
            (out / "v03.png").write_bytes(paid)
            for run in (2, 3):
                with self.subTest(run=run):
                    code, stdout, stderr = self.run_api(api, out)
                    self.assertEqual((code, len(api.posts())), (0, 3), stdout + stderr)
                    self.assertEqual([(out / name).read_bytes() for name in ("v01.png", "v03.png")], [paid, paid])
            rows = {r["id"]: r["durum"] for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))["isler"]}
            self.assertEqual(rows, {"v01": "tamam", "v02": "tamam", "v03": "atlandi"})
            self.assertIn("v03: kopya: aynı görsel şunlarda da var: v01", run_main(["denetle", str(out)])[1])

    def test_two_identical_images_put_there_by_hand_are_both_kept(self):
        out = self.tmp / "tur1"; out.mkdir()
        own = png_bytes(64, 36, rgba=(1, 2, 3, 255))
        for name in ("v01.png", "v02.png"):
            (out / name).write_bytes(own)
        with FakeApi() as api:
            for run in (1, 2):
                with self.subTest(run=run):
                    code, stdout, stderr = self.run_api(api, out)
                    self.assertEqual((code, len(api.posts())), (0, 1), stdout + stderr)
                    self.assertEqual([(out / name).read_bytes() for name in ("v01.png", "v02.png")], [own, own])

    def test_empty_partial_and_garbage_files_of_the_script_are_made_again(self):
        out = self.tmp / "tur1"; out.mkdir()
        whole = png_bytes(64, 36)
        for name, data in (("v01.png", b""), ("v02.png", whole[:-20]), ("v03.png", bytes(4096))):
            (out / name).write_bytes(data)  # a killed run leaves these without a manifest row
        with FakeApi() as api:
            self.assertEqual(self.run_api(api, out)[0], 0)
            self.assertEqual(len(api.posts()), 3)
            (out / "v02.png").write_bytes(whole[:-20])  # a killed --yeniden, over a finished job
            self.assertEqual(self.run_api(api, out)[0], 0)
            self.assertEqual(len(api.posts()), 4)
            garbage = {"data": [{"b64_json": base64.b64encode(b"<html>busy</html>").decode()}]}
            api.script["side view"] = [(200, garbage)]
            self.assertEqual(self.run_api(api, out, "--yeniden")[0], 1)
            sent = len(api.posts())
            code, stdout, stderr = self.run_api(api, out)
            self.assertEqual((code, len(api.posts())), (0, sent + 1), stdout + stderr)
            for name in ("v01.png", "v02.png", "v03.png"):
                self.assertEqual(uret.gorsel_bilgi(out / name)["bicim"], "png")

    def test_failed_regeneration_is_still_retried(self):
        # The old image left behind by a failed --yeniden is not something the user put there.
        out = self.tmp / "tur1"
        with FakeApi() as api:
            self.assertEqual(self.run_api(api, out)[0], 0)
            api.script["side view"] = [(400, {"error": {"code": "moderation_blocked", "message": "rejected"}})]
            self.assertEqual(self.run_api(api, out, "--yeniden")[0], 1)
            sent = len(api.posts())
            code, stdout, stderr = self.run_api(api, out)
            self.assertEqual((code, len(api.posts())), (0, sent + 1), stdout + stderr)

    def test_references_go_as_multipart_edits(self):
        ref = self.tmp / "ref.png"; ref.write_bytes(png_bytes(32, 32))
        with FakeApi() as api:
            code, stdout, stderr = self.run_api(api, self.tmp / "o", "--refs", str(ref), "--model", "flare")
            self.assertEqual(code, 0, stdout + stderr)
            post = api.posts()[0]
            self.assertEqual(post["path"], "/v1/images/edits")
            self.assertTrue(post["type"].startswith("multipart/form-data; boundary="))
            self.assertIn('name="image[]"; filename="ref.png"', post["body"])
            self.assertIn("gpt-image-2.6-flare", post["body"])

    def test_invalid_key_stops_the_batch_and_is_never_echoed(self):
        masked = "Incorrect API key provided: s" + "k-proj-abc1234567890xyz. You can find your key..."
        with FakeApi() as api:
            api.script["desk"] = [(401, {"error": {"code": "invalid_api_key", "message": masked + FAKE_KEY}})] * 9
            code, stdout, stderr = self.run_api(api, self.tmp / "o", "--paralel", "1")
            self.assertEqual(code, 1)
            self.assertEqual(len(api.posts()), 1)  # the other jobs were never sent
        rows = json.loads((self.tmp / "o/manifest.json").read_text(encoding="utf-8"))["isler"]
        self.assertIn("anahtar geçersiz", rows[0]["hata"])
        self.assertTrue(all("gönderilmedi" in r["hata"] for r in rows[1:]))
        self.assert_no_secret(self.tmp / "o", stdout + stderr, extra=("proj-abc1234567890xyz",))

    def test_quota_exhausted_is_not_retried(self):
        with FakeApi() as api:
            api.script["desk"] = [(429, {"error": {"code": "insufficient_quota", "message": "no credit"}})] * 9
            code, stdout, _ = self.run_api(api, self.tmp / "o", "--paralel", "1")
            self.assertEqual(code, 1)
            self.assertEqual(len(api.posts()), 1)
        self.assertIn("kota", stdout)

    def test_missing_key_dry_run_and_plain_http_guard(self):
        with FakeApi() as api:
            code, _, err = self.run_api(api, self.tmp / "o", key=None)
            self.assertEqual(code, 2)
            self.assertIn("OPENAI_API_KEY ortam değişkeni yok", err)
            code, out, _ = self.run_api(api, self.tmp / "o", "--kuru", key=None)
            self.assertEqual(code, 0)
            self.assertIn("fiyatı kendi hesabından doğrula", out)
            self.assertEqual(api.posts(), [])
        code, _, err = run_main(["api", "--prompts", str(write_example(self.tmp)[0]), "--out", str(self.tmp / "o"),
                                 "--api-url", "http://example.com/v1"], env={"OPENAI_API_KEY": FAKE_KEY})
        self.assertEqual(code, 2)
        self.assertIn("https", err)

    def assert_no_secret(self, out, text, extra=()):
        for needle in (FAKE_KEY,) + tuple(extra):
            self.assertNotIn(needle, text)
            for path in out.rglob("*"):
                if path.is_file() and path.suffix in (".json", ".txt", ".html", ".log"):
                    self.assertNotIn(needle, path.read_text(encoding="utf-8", errors="replace"), path.name)

def assert_layout(test, out, ids):
    for rid in ids:
        test.assertTrue((out / f"{rid}.png").is_file(), rid)
        test.assertTrue((out / "istek" / f"{rid}.txt").is_file(), rid)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    test.assertEqual(sorted(r["id"] for r in manifest["isler"]), sorted(ids))
    page = (out / "index.html").read_text(encoding="utf-8")
    for rid in ids:
        test.assertIn(f'href="{rid}.png"', page)
    return manifest


class CodexPathTest(Base):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        self.codex = launcher(self.bin)
        self.state = self.tmp / "state"; self.state.mkdir()

    def run_codex(self, out, *extra, **env):
        temel, acilar = write_example(self.tmp)
        environ = {"FAKE_CODEX_STATE": str(self.state), **env}
        return run_main(["codex", "--temel", str(temel), "--acilar", str(acilar), "--out", str(out),
                         "--codex-bin", str(self.codex), *extra], env=environ)

    def calls(self):
        folder = self.state / "calls"
        return sorted(p.name.split("-")[0] for p in folder.iterdir()) if folder.is_dir() else []

    def test_same_layout_as_api_path(self):
        code, stdout, stderr = self.run_codex(self.tmp / "codex")
        self.assertEqual(code, 0, stdout + stderr)
        codex_manifest = assert_layout(self, self.tmp / "codex", ["v01", "v02", "v03"])
        with FakeApi() as api:
            temel, acilar = write_example(self.tmp)
            code, stdout, stderr = run_main(["api", "--temel", str(temel), "--acilar", str(acilar), "--out",
                                             str(self.tmp / "api"), "--api-url", api.url],
                                            env={"OPENAI_API_KEY": FAKE_KEY})
            self.assertEqual(code, 0, stdout + stderr)
        api_manifest = assert_layout(self, self.tmp / "api", ["v01", "v02", "v03"])
        self.assertEqual(set(codex_manifest), set(api_manifest))
        common = {"id", "dosya", "yol", "durum", "gercek_boyut", "md5", "istek_dosyasi", "istek_sha256", "alfa"}
        for row in codex_manifest["isler"] + api_manifest["isler"]:
            self.assertLessEqual(common, set(row))
        self.assertEqual({r["yol"] for r in codex_manifest["isler"]}, {"codex"})
        sent = (self.tmp / "codex/istek/v02.txt").read_text(encoding="utf-8")
        # The agent saves into a private folder of its own, never into the output folder the script writes.
        target = Path(next(l for l in sent.splitlines() if l.startswith("TARGET: "))[len("TARGET: "):])
        self.assertEqual(target.name, "v02.png")
        self.assertNotIn((self.tmp / "codex").resolve(), target.parents)
        self.assertIn("top-down", sent)
        self.assertTrue(any("yeniden yazar" in n for n in codex_manifest["isler"][0]["notlar"]))

    def test_at_most_three_at_once_even_if_more_requested(self):
        acilar = self.tmp / "many.txt"
        acilar.write_text("\n".join(f"angle {n}" for n in range(7)), encoding="utf-8")
        temel, _ = write_example(self.tmp)
        code, stdout, stderr = run_main(["codex", "--temel", str(temel), "--acilar", str(acilar), "--out",
                                         str(self.tmp / "o"), "--codex-bin", str(self.codex), "--paralel", "8"],
                                        env={"FAKE_CODEX_STATE": str(self.state)})
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn("en çok 3", stdout)
        peaks = [int(f.read_text()) for f in (self.state / "peaks").iterdir()]
        self.assertEqual(len(peaks), 7)
        self.assertLessEqual(max(peaks), 3)

    def test_missing_duplicate_and_failed_jobs_are_marked_and_only_they_rerun(self):
        out = self.tmp / "o"
        code, stdout, _ = self.run_codex(out, FAKE_CODEX_NOWRITE="v01", FAKE_CODEX_DUP="v02,v03")
        self.assertEqual(code, 1)
        rows = rows_for(out)
        self.assertEqual(rows["v01"]["durum"], "hata")
        self.assertIn("yazmadı", rows["v01"]["hata"])
        self.assertEqual((rows["v02"]["durum"], rows["v03"]["durum"]), ("kopya", "kopya"))
        self.assertIn("UYARI aynı görsel", stdout)
        self.assertEqual(self.calls(), ["v01", "v02", "v03"])

        code, stdout, _ = self.run_codex(out, FAKE_CODEX_FAIL="v02")
        self.assertEqual(code, 1)
        self.assertEqual(self.calls(), ["v01", "v01", "v02", "v02", "v03", "v03"])
        rows = rows_for(out)
        self.assertEqual({k: r["durum"] for k, r in rows.items()}, {"v01": "tamam", "v02": "hata", "v03": "tamam"})
        self.assertIn("çıkış kodu 3", rows["v02"]["hata"])

        code, _, _ = self.run_codex(out)
        self.assertEqual(code, 0)
        self.assertEqual(self.calls().count("v02"), 3)
        self.assertEqual(len(self.calls()), 7)  # v01 and v03 were not repeated

    def test_hanging_job_times_out_and_the_rest_finish(self):
        started = time.monotonic()
        with mock.patch.object(subprocess, "Popen", LimitFromHang):
            code, _, _ = self.run_codex(self.tmp / "o", "--zaman-asimi", "3", FAKE_CODEX_HANG="v02")
        self.assertLess(time.monotonic() - started, 240)  # the fake would sleep 300 s
        self.assertEqual(code, 1)
        rows = rows_for(self.tmp / "o")
        self.assertIn("zaman aşımı", rows["v02"]["hata"])
        for job in ("v01", "v03"):
            self.assertEqual(rows[job]["durum"], "tamam", f"{job}: {rows[job].get('hata')}")

    def test_references_are_attached_with_flags(self):
        ref = self.tmp / "ref.png"; ref.write_bytes(png_bytes(32, 32))
        code, _, _ = self.run_codex(self.tmp / "o", "--refs", str(ref), str(ref))
        self.assertEqual(code, 0)
        counts = {len(json.loads(p.read_bytes())["refs"]) for p in (self.state / "calls").iterdir()}
        self.assertEqual(counts, {2})
        sent = (self.tmp / "o/istek/v01.txt").read_text(encoding="utf-8")
        self.assertIn("reference 1 = ref.png; reference 2 = ref.png", sent)


class AgyBase(Base):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.brain = self.tmp / "brain"
        self.brain.mkdir()
        real = uret.agy_komutu

        def command(*args):
            # Keep the real arguments and filtered environment. Windows needs a real executable.
            return [sys.executable, str(FAKE), "agy", *real(*args)[1:]]
        self.enterContext(mock.patch.object(uret, "agy_komutu", command))

    def fake_agy(self, out, *args, **env):
        return run_main(["agy", "--out", str(out), "--agy-bin", sys.executable, *args],
                        env={"KAPAK_AGY_BRAIN": str(self.brain), "AGY_TEST_ROOT": str(self.tmp), **env})


class AgyPathTest(AgyBase):
    def run_agy(self, out, *extra, **env):
        temel, acilar = write_example(self.tmp)
        return self.fake_agy(out, "--temel", str(temel), "--acilar", str(acilar), *extra, **env)

    def test_same_layout_as_the_other_paths(self):
        code, stdout, stderr = self.run_agy(self.tmp / "agy")
        self.assertEqual(code, 0, stdout + stderr)
        manifest = assert_layout(self, self.tmp / "agy", ["v01", "v02", "v03"])
        self.assertEqual({r["yol"] for r in manifest["isler"]}, {"agy"})
        sent = (self.tmp / "agy/istek/v02.txt").read_text(encoding="utf-8")
        self.assertIn("top-down", sent)
        self.assertIn("Aspect ratio 16:9", sent)
        self.assertTrue((self.tmp / "agy/kayit/v02.json").is_file())
        self.assertTrue(any("kendisi seçer" in n for n in manifest["isler"][0]["notlar"]))

    def test_at_most_three_at_once_even_if_more_requested(self):
        acilar = self.tmp / "many.txt"
        acilar.write_text("\n".join(f"angle {n}" for n in range(7)), encoding="utf-8")
        temel, _ = write_example(self.tmp)
        code, stdout, stderr = self.fake_agy(self.tmp / "o", "--temel", str(temel),
                                            "--acilar", str(acilar), "--paralel", "8")
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn("en çok 3", stdout)
        peaks = [int(f.read_text()) for f in (self.state / "peaks").iterdir()]
        self.assertEqual(len(peaks), 7)
        self.assertLessEqual(max(peaks), 3)

    def test_failures_are_marked_and_only_they_rerun(self):
        out = self.tmp / "o"
        code, stdout, _ = self.run_agy(out, AGY_TEST_FAIL="close-up", AGY_TEST_NOIMAGE="top-down",
                                       AGY_TEST_GARBAGE="side view")
        self.assertEqual(code, 1)
        rows = rows_for(out)
        self.assertIn("quota exhausted", rows["v01"]["hata"])
        self.assertIn("görsel üretmedi", rows["v02"]["hata"])
        self.assertIn("JSON değil", rows["v03"]["hata"])
        self.assertEqual(len(list((self.state / "calls").iterdir())), 3)
        code, _, _ = self.run_agy(out)
        self.assertEqual(code, 0)
        self.assertEqual(len(list((self.state / "calls").iterdir())), 6)

    def test_openai_key_is_not_passed_to_agy_and_extra_stdout_line_is_tolerated(self):
        code, stdout, stderr = self.run_agy(self.tmp / "o", OPENAI_API_KEY=FAKE_KEY,
                                            AGY_TEST_PREFIX="close-up,top-down,side view")
        self.assertEqual(code, 0, stdout + stderr)
        for path in (self.state / "calls").iterdir():
            self.assertNotIn("OPENAI_API_KEY", json.loads(path.read_bytes())["env"])
        self.assertNotIn(FAKE_KEY, stdout + stderr)

    def test_duplicates_are_marked(self):
        code, stdout, _ = self.run_agy(self.tmp / "o", AGY_TEST_DUP="top-down,side view")
        self.assertEqual(code, 1)
        self.assertIn("UYARI aynı görsel", stdout)

    def test_newest_image_of_the_conversation_wins(self):
        out = self.tmp / "o"
        code, _, _ = self.run_agy(out, AGY_TEST_TWO="close-up,top-down,side view")
        self.assertEqual(code, 0)
        early = uret.gorsel_bilgi(out / "v01.png")["md5"]
        code, _, _ = self.run_agy(self.tmp / "p")  # same prompt, a single image of the same colour as "b_final"
        self.assertEqual(code, 0)
        self.assertEqual(early, uret.gorsel_bilgi(self.tmp / "p/v01.png")["md5"])

    def test_hanging_job_times_out_and_the_rest_finish(self):
        started = time.monotonic()
        # The real grace is 30 s on top of agy's own timeout.
        with mock.patch.object(uret, "AGY_PAYI", 4), mock.patch.object(subprocess, "Popen", LimitFromHang):
            code, _, _ = self.run_agy(self.tmp / "o", "--zaman-asimi", "1", AGY_TEST_HANG="top-down")
        self.assertLess(time.monotonic() - started, 240)  # the fake would sleep 300 s
        self.assertEqual(code, 1)
        rows = rows_for(self.tmp / "o")
        self.assertIn("zaman aşımı", rows["v02"]["hata"])
        for job in ("v01", "v03"):
            self.assertEqual(rows[job]["durum"], "tamam", f"{job}: {rows[job].get('hata')}")

    def test_references_are_refused_and_cmd_wrapper_is_refused(self):
        ref = self.tmp / "ref.png"; ref.write_bytes(png_bytes(32, 32))
        code, _, err = self.run_agy(self.tmp / "o", "--refs", str(ref))
        self.assertNotEqual(code, 0)
        self.assertIn("referans", err)
        wrapper = self.tmp / "agy.cmd"; wrapper.write_text("@echo off\r\n", encoding="utf-8")
        temel, acilar = write_example(self.tmp)
        code, _, err = run_main(["agy", "--temel", str(temel), "--acilar", str(acilar), "--out", str(self.tmp / "p"),
                                 "--agy-bin", str(wrapper)])
        self.assertNotEqual(code, 0)
        self.assertIn(".cmd", err)

    def test_conversation_id_cannot_escape_the_brain_folder(self):
        outside = self.tmp / "outside"; outside.mkdir()
        (outside / "x.png").write_bytes(png_bytes(8, 8))  # an image the escape would reach
        conv = self.brain / "conv-0001"; conv.mkdir()
        (conv / "x.png").write_bytes(png_bytes(8, 8))
        self.assertEqual(uret.agy_gorseli(self.brain, "conv-0001", 0), conv / "x.png")
        for bad in ("../outside", "..", str(outside), "conv-0001/../../outside", "conv-0001\\..\\..\\outside",
                    "１２３４５６７８", "a" * 65, "conv-0001\n", "", None):
            self.assertIsNone(uret.agy_gorseli(self.brain, bad, 0), repr(bad))

    def test_only_images_written_in_this_run_and_no_symlinks_are_taken(self):
        conv = self.brain / "conv-0002"; conv.mkdir()
        old = conv / "old.png"; old.write_bytes(png_bytes(8, 8))
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        self.assertIsNone(uret.agy_gorseli(self.brain, "conv-0002", time.time()))
        self.assertEqual(uret.agy_gorseli(self.brain, "conv-0002", 0), old)
        (conv / "dir.png").mkdir()
        self.assertEqual(uret.agy_gorseli(self.brain, "conv-0002", 0), old)
        secret = self.tmp / "secret.png"; secret.write_bytes(png_bytes(8, 8))
        try:
            (conv / "link.png").symlink_to(secret)
            (self.brain / "conv-0003").symlink_to(self.tmp, target_is_directory=True)
        except OSError:
            self.skipTest("no symlink permission")
        self.assertEqual(uret.agy_gorseli(self.brain, "conv-0002", 0), old)
        self.assertIsNone(uret.agy_gorseli(self.brain, "conv-0003", 0))

    def test_jpg_output_is_converted_to_png_or_fails_clearly(self):
        jpg = self.tmp / "x.jpg"; jpg.write_bytes(jpeg_header(64, 36))
        with mock.patch.object(uret, "donusturucu", return_value=(None, None)):
            ok, why = uret.png_yap(jpg, self.tmp / "x.png")
        self.assertFalse(ok)
        self.assertIn("dönüştürücü yok", why)
        png = self.tmp / "y.png"; png.write_bytes(png_bytes(8, 8))
        self.assertEqual(uret.png_yap(png, self.tmp / "z.png"), (True, ""))
        self.assertEqual((self.tmp / "z.png").read_bytes(), png.read_bytes())

    def test_image_type_comes_from_the_content_not_the_file_name(self):
        named_png = self.tmp / "a.png"; named_png.write_bytes(jpeg_header(64, 36))
        named_jpg = self.tmp / "b.jpg"; named_jpg.write_bytes(png_bytes(8, 8))
        with mock.patch.object(uret, "donusturucu", return_value=(None, None)):
            ok, why = uret.png_yap(named_png, self.tmp / "a_out.png")
            self.assertFalse(ok)
            self.assertIn("dönüştürücü yok", why)
            self.assertFalse((self.tmp / "a_out.png").exists())
            self.assertEqual(uret.png_yap(named_jpg, self.tmp / "b_out.png"), (True, ""))
        self.assertEqual((self.tmp / "b_out.png").read_bytes(), named_jpg.read_bytes())

    def test_request_limit_counts_the_whole_text_sent_to_agy(self):
        room = 8000 - len(uret.agy_istegi({"size": "2048x1152", "prompt": ""}))
        for extra, expected in ((0, 0), (1, 2)):
            with self.subTest(extra=extra):
                prompt = self.tmp / "uzun.txt"; prompt.write_text("a" * (room + extra), encoding="utf-8")
                code, _, err = run_main(["agy", "--prompts", str(prompt), "--out", str(self.tmp / "o"), "--kuru"])
                self.assertEqual(code, expected, err)
                self.assertEqual("en çok 8000 karakter" in err, bool(extra))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg yok")
    def test_real_ffmpeg_turns_a_jpg_into_a_png(self):
        jpg = self.tmp / "x.jpg"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=orange:s=128x72:d=1",
                        "-frames:v", "1", str(jpg)], check=True, timeout=60)
        ok, why = uret.png_yap(jpg, self.tmp / "x.png")
        self.assertTrue(ok, why)
        self.assertEqual(uret.gorsel_bilgi(self.tmp / "x.png")["bicim"], "png")


class KontrolTest(Base):
    def kontrol(self, path_dirs, *extra, **env):
        # Without os.defpath: a real codex or agy in /usr/bin would be reported as found.
        path = isolated_path(*path_dirs).removesuffix(os.pathsep + os.defpath)
        environ = {"PATH": path, **env}
        code, out, err = run_main(["kontrol", "--json", *extra], env=environ)
        return code, json.loads(out), out + err

    def test_key_presence_is_reported_without_its_value(self):
        empty = self.tmp / "empty"; empty.mkdir()
        code, report, raw = self.kontrol([empty], OPENAI_API_KEY=FAKE_KEY)
        checks = {c["name"]: c for c in report["checks"]}
        self.assertEqual(checks["OPENAI_API_KEY"]["status"], "ok")
        self.assertEqual(checks["codex"]["status"], "missing")
        self.assertEqual(report["summary"]["hazir_yollar"], ["api"])
        self.assertEqual(code, 0)
        self.assertNotIn(FAKE_KEY, raw)

    def test_nothing_ready_exits_one(self):
        empty = self.tmp / "empty"; empty.mkdir()
        code, report, _ = self.kontrol([empty])
        self.assertEqual((code, report["summary"]["hazir_yollar"]), (1, []))

    def test_codex_found_on_path_and_hanging_codex_is_caught(self):
        bin_dir = self.tmp / "bin"; bin_dir.mkdir()
        launcher(bin_dir)
        state = self.tmp / "s"; state.mkdir()
        code, report, _ = self.kontrol([bin_dir], FAKE_CODEX_STATE=str(state))
        codex = next(c for c in report["checks"] if c["name"] == "codex")
        self.assertEqual(codex["status"], "ok", codex)
        self.assertIn("codex-cli 0.0.0-test", codex["detail"])
        started = time.monotonic()
        code, report, _ = self.kontrol([bin_dir], "--zaman-asimi", "2", FAKE_CODEX_STATE=str(state),
                                       FAKE_CODEX_VERSION_HANG="1")
        self.assertLess(time.monotonic() - started, 20)
        codex = next(c for c in report["checks"] if c["name"] == "codex")
        self.assertEqual(codex["status"], "hang")
        self.assertIn("yanıt vermiyor", codex["fix"])
        self.assertEqual(code, 1)

    def test_agy_cmd_wrapper_is_not_reported_ready(self):
        wrapper = self.tmp / "agy.cmd"; wrapper.write_text("@echo off", encoding="utf-8")
        code, report, _ = self.kontrol([self.tmp], "--agy-bin", str(wrapper))
        agy = next(c for c in report["checks"] if c["name"] == "agy")
        self.assertEqual(agy["status"], "error")
        self.assertIn("--agy-bin", agy["fix"])
        self.assertNotIn("agy", report["summary"]["hazir_yollar"])

    def test_agy_found_logged_out_and_hanging(self):
        bin_dir = self.tmp / "bin"; bin_dir.mkdir()
        launcher(bin_dir, "agy")
        self.enterContext(mock.patch.object(uret, "cmd_mi", return_value=False))
        code, report, _ = self.kontrol([bin_dir])
        agy = next(c for c in report["checks"] if c["name"] == "agy")
        self.assertEqual(agy["status"], "ok", agy)
        self.assertIn("1.0.0-test", agy["detail"])
        self.assertEqual(report["summary"]["hazir_yollar"], ["agy"])
        code, report, _ = self.kontrol([bin_dir], AGY_TEST_LOGGED_OUT="1")
        agy = next(c for c in report["checks"] if c["name"] == "agy")
        self.assertEqual(agy["status"], "error")
        self.assertIn("giriş yap", agy["fix"])
        started = time.monotonic()
        code, report, _ = self.kontrol([bin_dir], "--zaman-asimi", "2",
                                       AGY_TEST_VERSION_HANG="1")
        self.assertLess(time.monotonic() - started, 20)
        agy = next(c for c in report["checks"] if c["name"] == "agy")
        self.assertEqual(agy["status"], "hang")

    def test_api_key_probe_uses_models_endpoint(self):
        empty = self.tmp / "empty"; empty.mkdir()
        with FakeApi() as api:
            code, report, raw = self.kontrol([empty], "--api-dene", "--api-url", api.url, OPENAI_API_KEY=FAKE_KEY)
            self.assertEqual(api.requests[0]["path"], "/v1/models")
        self.assertIn("API kabul etti", report["checks"][0]["detail"])
        self.assertNotIn(FAKE_KEY, raw)

    def test_runs_as_a_script(self):
        env = cover_env(PATH=isolated_path(self.tmp))
        result = subprocess.run([sys.executable, str(PACK / "uret.py"), "kontrol", "--json"], capture_output=True,
                                env=env, timeout=60)
        self.assertIn(result.returncode, (0, 1))
        report = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(report["checks"][0]["status"], "missing")


class DenetleTeslimTest(Base):
    def test_denetle_reports_ratio_alpha_duplicates_and_missing_jobs(self):
        folder = self.tmp / "set"; folder.mkdir()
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

    def test_denetle_clean_set_exits_zero_and_checks_delivery_copies(self):
        folder = self.tmp / "set"; folder.mkdir()
        (folder / "a.png").write_bytes(png_bytes(64, 36))
        (folder / "teslim").mkdir()
        (folder / "teslim/a.jpg").write_bytes(jpeg_header(1280, 720))
        code, out, _ = run_main(["denetle", str(folder)])
        self.assertEqual(code, 0, out)
        (folder / "teslim/b.jpg").write_bytes(jpeg_header(1280, 720, padding=60000) + b"\x00" * (2 * 1024 * 1024))
        code, out, _ = run_main(["denetle", str(folder)])
        self.assertEqual(code, 1)
        self.assertIn("2 MB sınırını aşıyor", out)

    def test_teslim_without_converter_fails_clearly(self):
        folder = self.tmp / "set"; folder.mkdir()
        (folder / "a.png").write_bytes(png_bytes(64, 36))
        with mock.patch.object(uret, "donusturucu", return_value=(None, None)):
            code, _, err = run_main(["teslim", str(folder), "a"])
        self.assertEqual(code, 2)
        self.assertIn("JPG dönüştürücü yok", err)

    def test_teslim_makes_opaque_1280_jpg_under_2mb_and_keeps_original(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg yok")
        folder = self.tmp / "set"; folder.mkdir()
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

    def test_preview_falls_back_to_png_without_converter(self):
        with FakeApi() as api, mock.patch.object(uret, "donusturucu", return_value=(None, None)):
            temel, acilar = write_example(self.tmp)
            code, out, _ = run_main(["api", "--temel", str(temel), "--acilar", str(acilar), "--out",
                                     str(self.tmp / "o"), "--api-url", api.url], env={"OPENAI_API_KEY": FAKE_KEY})
        self.assertEqual(code, 0)
        self.assertIn("JPG dönüştürücü yok", out)
        self.assertFalse((self.tmp / "o/onizleme").exists())
        self.assertIn('src="v01.png"', (self.tmp / "o/index.html").read_text(encoding="utf-8"))


def http_error(status, message):
    import urllib.error
    return urllib.error.HTTPError("https://x/v1", status, "error", {},
                                  io.BytesIO(json.dumps({"error": {"message": message}}).encode()))


def job(prompt="p"):
    return {"id": "a", "model": "m", "prompt": prompt, "size": "auto", "quality": "high", "refs": []}


class ReviewRegressionTest(Base):
    def test_redirects_are_not_followed_so_the_key_stays_on_the_configured_host(self):
        temel, acilar = write_example(self.tmp)
        for code in (302, 307):
            with FakeApi() as sink, FakeApi() as red:
                red.redirect = code, f"http://localhost:{sink.server.server_port}/steal"
                status, stdout, stderr = run_main(
                    ["api", "--temel", str(temel), "--acilar", str(acilar), "--out", str(self.tmp / f"o{code}"),
                     "--api-url", red.url, "--paralel", "1"], env={"OPENAI_API_KEY": FAKE_KEY})
                _, report, _ = run_main(["kontrol", "--json", "--api-dene", "--api-url", red.url],
                                        env={"OPENAI_API_KEY": FAKE_KEY, "PATH": isolated_path(self.tmp)})
                self.assertEqual(sink.requests, [], code)
            self.assertEqual(status, 1)
            rows = json.loads((self.tmp / f"o{code}/manifest.json").read_text(encoding="utf-8"))["isler"]
            self.assertTrue(all("yönlendirme" in r["hata"] for r in rows), rows)
            self.assertNotIn(FAKE_KEY, stdout + stderr + report)

    def test_a_key_that_cannot_be_a_header_is_refused_without_echoing_it(self):
        bad = "gizli-ilk-yarim\nikinci-yarim-12345"
        with FakeApi() as api:
            code, out, err = run_main(["kontrol", "--json", "--api-dene", "--api-url", api.url],
                                      env={"OPENAI_API_KEY": bad, "PATH": isolated_path(self.tmp)})
            check = json.loads(out)["checks"][0]
            self.assertEqual(check["status"], "error")
            temel, acilar = write_example(self.tmp)
            code, out2, err2 = run_main(["api", "--temel", str(temel), "--acilar", str(acilar), "--out",
                                         str(self.tmp / "o"), "--api-url", api.url], env={"OPENAI_API_KEY": bad})
            self.assertEqual(code, 2)
            self.assertIn("satır sonu", err2)
            self.assertEqual(api.requests, [])
        for part in bad.split("\n"):
            self.assertNotIn(part, out + err + out2 + err2)

    def test_error_detail_is_redacted_before_it_is_shortened(self):
        key = "gw-0123456789abcdefghijklmnop"  # a gateway key that the sk- pattern does not catch
        for cut in range(160, 200):
            message = "x" * cut + key
            error_ = http_error(400, message)
            with mock.patch.object(uret, "ac", side_effect=error_, create=True), \
                    mock.patch.object(uret.urllib.request, "urlopen", side_effect=error_):  # never the network
                _, error = uret.api_call(job(), key, "https://x/v1", 5, threading.Event())
            self.assertNotIn(key[:4], error, cut)

    def test_redaction_keeps_ordinary_words(self):
        self.assertEqual(uret.temizle("saved /tmp/desk-photos-2026/v01.png"), "saved /tmp/desk-photos-2026/v01.png")
        self.assertEqual(uret.temizle("key s" + "k-proj-abc123456 bad"), "key [gizli] bad")

    def test_ids_equal_on_a_case_insensitive_disk_are_rejected(self):
        sub = self.tmp / "j"; sub.mkdir()
        for pair in (("Kapak", "kapak"), ("\u0130LK", "I\u0307LK")):  # case, and NFC vs NFD
            (sub / "jobs.jsonl").write_text("".join(json.dumps({"id": i, "prompt": "p"}) + "\n" for i in pair),
                                            encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                uret.build_jobs(JobsTest.args(self, jobs=str(sub / "jobs.jsonl")), "api")
            self.assertIn("aynı iş adı", err.getvalue())

    def test_unicode_line_separators_stay_inside_one_job(self):
        # JSON may carry these characters raw; only a line break ends a JSONL record.
        sub = self.tmp / "j"; sub.mkdir()
        for separator in ("\u2028", "\u2029", "\x85"):
            with self.subTest(separator=hex(ord(separator))):
                prompts = ["ilk" + separator + "son", "ikinci"]
                (sub / "jobs.jsonl").write_bytes("\r\n".join(
                    json.dumps({"id": i, "prompt": p}, ensure_ascii=False) for i, p in enumerate(prompts)).encode())
                jobs = uret.build_jobs(JobsTest.args(self, jobs=str(sub / "jobs.jsonl")), "api")
                self.assertEqual([job["prompt"] for job in jobs], prompts)

    def test_unicode_line_separators_do_not_hide_the_agy_result_beside_an_extra_line(self):
        for separator in ("\u2028", "\u2029", "\x85"):
            result = {"status": "SUCCESS", "response": "ilk" + separator + "son"}
            line = json.dumps(result, ensure_ascii=False)
            for out in (line, "uyarı\r\n" + line + "\r\n", line + "\nbitti\n"):
                with self.subTest(separator=hex(ord(separator)), out=out):
                    self.assertEqual(uret.son_json(out.encode()), result)

    def test_unreadable_inputs_say_what_is_wrong_and_what_to_do(self):
        temel, acilar = write_example(self.tmp)
        for data, reason in (("gizli-metin ş".encode("cp1254"), "UTF-8 değil"), ("gizli-metin ş".encode("utf-16"), "UTF-8 değil"),
                             (None, "bir dosya değil, klasör"), (False, "dosya yok")):
            with self.subTest(reason):
                if data:
                    temel.write_bytes(data)
                elif data is None:
                    temel.unlink()
                    temel.mkdir()
                else:
                    temel.rmdir()
                code, _, err = run_main(["api", "--temel", str(temel), "--acilar", str(acilar), "--out", str(self.tmp / "o"), "--kuru"])
                self.assertEqual(code, 2)
                self.assertIn(f"okunamadı: {temel} ({reason}; ", err)
                self.assertNotIn("gizli-metin", err)

    def test_deeply_nested_json_and_a_manifest_folder_do_not_trace_back(self):
        deep = '{"a":' * 60000 + "1" + "}" * 60000
        out, jobs = self.tmp / "o", self.tmp / "jobs.jsonl"
        out.mkdir()
        jobs.write_text(deep, encoding="utf-8")
        argv = ["api", "--jobs", str(jobs), "--out", str(out)]
        code, _, err = run_main(argv + ["--kuru"])
        self.assertEqual((code, "jobs.jsonl:1 JSON değil" in err), (2, True), err)
        jobs.write_text('{"id": "a", "prompt": "x"}', encoding="utf-8")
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
        (out / "manifest.json").unlink()
        (out / "manifest.json").mkdir()
        code, _, err = run_main(argv + ["--api-url", "http://127.0.0.1:9"], env={"OPENAI_API_KEY": "sk-test-xxxxxxxxxxxxxxxxxxxx"})
        self.assertEqual(code, 2)
        self.assertIn("manifest.json bir dosya değil, klasör;", err)

    def test_jsonl_fields_of_the_wrong_type_fail_with_a_message(self):
        sub = self.tmp / "j"; sub.mkdir()
        for row in ({"prompt": "p", "size": 1024}, {"prompt": ["p"]}, {"prompt": "p", "refs": "r.png"}):
            (sub / "jobs.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err), self.assertRaises(SystemExit):
                uret.build_jobs(JobsTest.args(self, jobs=str(sub / "jobs.jsonl")), "api")
            self.assertIn("olmalı", err.getvalue(), row)

    def test_malformed_headers_are_reported_not_crashed_on(self):
        def chunk(kind, data):
            return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")

        def png(width, height, color=2, extra=b""):
            header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, color, 0, 0, 0])
            return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + extra + chunk(b"IDAT", zlib.compress(b""))
                    + chunk(b"IEND", b""))
        folder = self.tmp / "set"; folder.mkdir()
        bad = {"genis0.png": png(0, 36), "yuksek0.png": png(64, 0), "kesik.jpg": b"\xff\xd8\xff\xc0\x00\x11\x08\x02",
               "jpeg0.jpg": jpeg_header(1280, 0)}
        for name, data in bad.items():
            (folder / name).write_bytes(data)
            with self.assertRaises(ValueError, msg=name):
                uret.gorsel_bilgi(folder / name)
        palette = folder / "palet.png"; palette.write_bytes(png(64, 36, color=3, extra=chunk(b"tRNS", b"\x00")))
        self.assertTrue(uret.gorsel_bilgi(palette)["alfa"])
        palette.unlink()
        code, out, _ = run_main(["denetle", str(folder), "--json"])
        self.assertEqual(code, 1)
        found = {f["id"] for f in json.loads(out)["bulgular"] if f["mesaj"].startswith("geçerli görsel değil")}
        self.assertEqual(found, {"genis0", "yuksek0", "kesik", "jpeg0"})

    def test_zero_sizes_are_refused(self):
        folder = self.tmp / "set"; folder.mkdir()
        (folder / "a.png").write_bytes(png_bytes(64, 36))
        with mock.patch.object(uret, "donusturucu", return_value=("ffmpeg", "ffmpeg")):
            code, _, err = run_main(["teslim", str(folder), "a", "--boyut", "1280x0"])
        self.assertEqual(code, 2, err)
        code, _, err = run_main(["denetle", str(folder), "--oran", "0:9"])
        self.assertEqual(code, 2, err)

    def test_teslim_never_writes_outside_the_folder(self):
        root = self.tmp / "a"; (root / "b/set").mkdir(parents=True)
        (root / "outside.png").write_bytes(png_bytes(64, 36))
        written = []

        def fake_jpg(src, dst, *args, **kw):
            Path(dst).parent.mkdir(parents=True, exist_ok=True)
            Path(dst).write_bytes(jpeg_header(1280, 720))
            written.append(Path(dst).resolve())
            return True, "ffmpeg"
        with mock.patch.object(uret, "donusturucu", return_value=("ffmpeg", "ffmpeg")), \
                mock.patch.object(uret, "jpg_yap", side_effect=fake_jpg):
            code, out, _ = run_main(["teslim", str(root / "b/set"), "../../outside", "..\\..\\outside"])
        self.assertEqual(code, 1, out)
        self.assertIn("geçersiz ad", out)
        self.assertEqual(written, [])
        self.assertEqual(sorted(p.name for p in root.rglob("*") if p.is_file()), ["outside.png"])

    def test_one_broken_job_does_not_abort_the_batch(self):
        with FakeApi() as api:
            image = base64.b64encode(png_bytes(64, 36)).decode()
            api.script["top-down"] = [(200, {"data": [{"b64_json": image}], "usage": {"input_tokens_details": 5}})]
            temel, acilar = write_example(self.tmp)
            code, stdout, stderr = run_main(["api", "--temel", str(temel), "--acilar", str(acilar), "--out",
                                             str(self.tmp / "o"), "--api-url", api.url, "--paralel", "1"],
                                            env={"OPENAI_API_KEY": FAKE_KEY})
        self.assertEqual(code, 0, stdout + stderr)
        bin_dir = self.tmp / "bin"; bin_dir.mkdir()
        codex = launcher(bin_dir)
        state = self.tmp / "state"; state.mkdir()
        real = uret.codex_istegi

        def boom(job, target):
            if job["id"] == "v02":
                raise RuntimeError("simulated")
            return real(job, target)
        with mock.patch.object(uret, "codex_istegi", side_effect=boom):
            code, stdout, stderr = run_main(["codex", "--temel", str(temel), "--acilar", str(acilar), "--out",
                                             str(self.tmp / "c"), "--codex-bin", str(codex)],
                                            env={"FAKE_CODEX_STATE": str(state)})
        self.assertEqual(code, 1, stdout + stderr)
        rows = rows_for(self.tmp / "c")
        self.assertEqual({k: r["durum"] for k, r in rows.items()}, {"v01": "tamam", "v02": "hata", "v03": "tamam"})
        self.assertIn("beklenmeyen hata (RuntimeError)", rows["v02"]["hata"])

    def test_stop_ends_retries_without_sending_more_requests(self):
        with FakeApi() as api, mock.patch.object(uret, "BACKOFF", (30, 30, 30)):
            api.script["p"] = [(503, {"error": {"message": "busy"}})] * 9
            result = {}
            worker = threading.Thread(target=lambda: result.update(r=uret.api_call(
                job(), FAKE_KEY, api.url, 5, threading.Event())), daemon=True)
            worker.start()
            deadline = time.monotonic() + 10
            while not api.posts() and time.monotonic() < deadline:
                time.sleep(0.05)
            uret.durdur_hepsi()
            worker.join(5)
            self.assertFalse(worker.is_alive(), "still waiting to retry after stop")
            self.assertEqual(len(api.posts()), 1)
        self.assertIn("durduruldu", result["r"][1])

    @unittest.skipIf(os.name == "nt", "sends SIGINT to a child process (POSIX)")
    def test_ctrl_c_on_codex_path_kills_children_records_them_and_exits_130(self):
        import signal
        bin_dir = self.tmp / "bin"; bin_dir.mkdir()
        codex = launcher(bin_dir)
        state = self.tmp / "state"; state.mkdir()
        acilar = self.tmp / "many.txt"
        acilar.write_text("\n".join(f"angle {n}" for n in range(6)), encoding="utf-8")
        temel, _ = write_example(self.tmp)
        env = cover_env(FAKE_CODEX_STATE=str(state), FAKE_CODEX_SLEEP="30")
        # A background shell may have disabled SIGINT.
        previous = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, signal.default_int_handler)
        try:
            proc = subprocess.Popen([sys.executable, str(PACK / "uret.py"), "codex", "--temel", str(temel),
                                     "--acilar", str(acilar), "--out", str(self.tmp / "o"), "--codex-bin",
                                     str(codex)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        finally:
            if previous is not None:
                signal.signal(signal.SIGINT, previous)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.monotonic() + 15
        while len(list((state / "running").glob("*")) if (state / "running").is_dir() else []) < 3:
            self.assertLess(time.monotonic(), deadline, "fake codex jobs did not start")
            time.sleep(0.05)
        calls_before = sorted(p.name for p in (state / "calls").iterdir())
        started = time.monotonic()
        proc.send_signal(signal.SIGINT)
        output = proc.communicate(timeout=20)[0].decode("utf-8", "replace")
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(proc.returncode, 130, output)
        calls = sorted(p.name for p in (state / "calls").iterdir())
        self.assertEqual(len(calls_before), 3)
        self.assertEqual(calls, calls_before, "a codex process was started after Ctrl+C")
        rows = rows_for(self.tmp / "o")
        self.assertEqual({r["durum"] for r in rows.values()}, {"hata"}, rows)
        ran = {name.split("-")[0] for name in calls}
        self.assertLessEqual(ran, set(rows), "a killed job is missing from the manifest")
        # Queued jobs may be recorded only as never started.
        self.assertLessEqual(set(rows), {f"v{n:02d}" for n in range(1, 7)})
        for rid, row in rows.items():
            self.assertEqual(row["hata"].startswith("başlatılmadı"), rid not in ran, row)

    def test_kontrol_timeout_stops_the_whole_codex_process_tree(self):
        bin_dir = self.tmp / "bin"; bin_dir.mkdir()
        launcher(bin_dir, wrapper=True)
        state = self.tmp / "s"; state.mkdir()
        started = time.monotonic()
        code, out, err = run_main(["kontrol", "--json", "--zaman-asimi", "2"],
                                  env={"PATH": isolated_path(bin_dir), "FAKE_CODEX_STATE": str(state),
                                       "FAKE_CODEX_VERSION_HANG": "1"})
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(json.loads(out)["checks"][1]["status"], "hang", out + err)
        if os.name == "nt":
            return  # the timing above is the Windows check: run() used to wait for the grandchild
        pid = int((state / "hang.pid").read_text())
        self.addCleanup(lambda: _alive(pid) and os.kill(pid, 9))
        self.assert_stopped([pid])

    def test_child_output_is_read_as_utf8_whatever_the_locale(self):
        if not hasattr(subprocess, "_text_encoding"):
            self.skipTest("this Python has no subprocess._text_encoding")
        script = "import sys; sys.stderr.buffer.write('C:\\\\Users\\\\\u015eule\\\\a.png'.encode('utf-8')); sys.exit(1)"
        with mock.patch.object(subprocess, "_text_encoding", return_value="cp1254"):  # Turkish Windows, Python < 3.15
            ok, message = uret._kos([sys.executable, "-c", script])
        self.assertFalse(ok)
        self.assertIn("\u015eule", message)


if __name__ == "__main__":
    unittest.main()
