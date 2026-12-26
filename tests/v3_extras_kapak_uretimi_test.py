"""extras/kapak-uretimi: optional pack for batch cover generation (API in parallel, Codex or agy sub-agents).

No network and no real API, Codex or agy call: the API path runs against a local fake HTTP server, the
Codex path against a fake `codex` executable that writes a small PNG to the path it was given, the agy
path against a fake `agy` that writes an image into a fake conversation folder like the real one does.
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
import zlib

from tests.v3_package_helpers import HANG_GUARD, inherited_env, isolated_path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/kapak-uretimi"
FAKE_KEY = "test-anahtar-0123456789abcdef"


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


def png_bytes(width, height, rgba=(200, 120, 40, 255), alpha=False):
    channels = 4 if alpha else 3
    pixel = bytes(rgba[:channels])
    raw = b"".join(b"\x00" + pixel * width for _ in range(height))

    def chunk(kind, data):
        return (len(data).to_bytes(4, "big") + kind + data
                + zlib.crc32(kind + data).to_bytes(4, "big"))
    header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 6 if alpha else 2, 0, 0, 0])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 1))
            + chunk(b"IEND", b""))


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


def write_example(folder):
    (folder / "temel.txt").write_text("A calm desk scene, headline exactly \"İLK DENEME\".\n", encoding="utf-8")
    (folder / "acilar.txt").write_text("# yorum\nclose-up\n\ntop-down\nside view\n", encoding="utf-8")
    return folder / "temel.txt", folder / "acilar.txt"


# --------------------------------------------------------------------------------------------
# Fake OpenAI image API
# --------------------------------------------------------------------------------------------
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
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                text = body.decode("utf-8", "replace")
                with api.lock:
                    api.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                         "type": self.headers.get("Content-Type"), "body": text})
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
                data = json.dumps(payload).encode()
                self.send_response(status)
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

    def posts(self):
        return [r for r in self.requests if "body" in r]


class LimitFromHang(subprocess.Popen):
    """Applies the job's own time limit once the fake job says it hangs (a file in its work folder).

    All jobs share one limit. Without this a healthy job on a stalled runner is cut as well, and the
    test cannot tell that from the fault it is for: one hanging job taking the others down."""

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


# --------------------------------------------------------------------------------------------
# Fake codex executable
# --------------------------------------------------------------------------------------------
FAKE_CODEX = r'''
import hashlib, os, sys, time, zlib
from pathlib import Path

args = sys.argv[1:]
state = Path(os.environ["FAKE_CODEX_STATE"])
if args[:1] == ["--version"]:
    if os.environ.get("FAKE_CODEX_VERSION_HANG"):
        (state / "hang.pid").write_text(str(os.getpid()))
        time.sleep(60)
    print("codex-cli 0.0.0-test")
    sys.exit(0)
if args[:2] == ["login", "status"]:
    print("Logged in")
    sys.exit(0)
if args[-2:] == ["features", "list"]:  # the narrow mode reads what it has to switch off
    print("image_generation                         stable             true")
    sys.exit(0)
if args[-3:] == ["mcp", "list", "--json"]:
    print("[]")
    sys.exit(0)
assert args[0] == "exec", args
assert args[-2:] == ["--", "-"], args            # prompt comes from stdin, never argv
assert "-m" in args and "--skip-git-repo-check" in args
refs = [args[i + 1] for i, a in enumerate(args) if a == "-i"]
prompt = sys.stdin.read()
target = next(line[len("TARGET: "):] for line in prompt.splitlines() if line.startswith("TARGET: "))
job = Path(target).stem
(state / "calls").mkdir(parents=True, exist_ok=True)
(state / "calls" / f"{job}-{os.getpid()}").write_text(str(len(refs)))
running = state / "running"
running.mkdir(exist_ok=True)
me = running / str(os.getpid())
me.write_text("x")
peak = len(list(running.iterdir()))
# One file per process: appending to a shared file from several processes can lose a line on Windows.
(state / "peaks").mkdir(exist_ok=True)
(state / "peaks" / f"{job}-{os.getpid()}").write_text(str(peak))
time.sleep(float(os.environ.get("FAKE_CODEX_SLEEP", "0.3")))
me.unlink()
if job in os.environ.get("FAKE_CODEX_HANG", "").split(","):
    Path("hanging").touch()
    time.sleep(300)
if job in os.environ.get("FAKE_CODEX_FAIL", "").split(","):
    print("simulated failure")
    sys.exit(3)
if job in os.environ.get("FAKE_CODEX_NOWRITE", "").split(","):
    print("I could not save the file")
    sys.exit(0)
seed = b"same" if job in os.environ.get("FAKE_CODEX_DUP", "").split(",") else hashlib.md5(target.encode()).digest()
w, h = 64, 36
raw = b"".join(b"\x00" + bytes(seed[:3]) * w for _ in range(h))
def chunk(k, d):
    return len(d).to_bytes(4, "big") + k + d + zlib.crc32(k + d).to_bytes(4, "big")
data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0]))
        + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
Path(target).write_bytes(data)
print("saved " + target)
'''


def make_fake_codex(folder, wrapper=False):
    """Return the path of an executable named codex (codex.cmd on Windows) in folder.

    wrapper=True starts Python as a child of the launcher instead of replacing it, like the npm
    launcher of the real codex (a .cmd launcher on Windows always works this way)."""
    script = folder / "fake_codex.py"
    script.write_text(FAKE_CODEX, encoding="utf-8")
    if os.name == "nt":
        launcher = folder / "codex.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        launcher = folder / "codex"
        start = "" if wrapper else "exec "
        launcher.write_text(f"#!/bin/sh\n{start}'{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
        launcher.chmod(0o755)
    return launcher


# --------------------------------------------------------------------------------------------
# Fake agy executable. Real agy writes the image into <brain>/<conversation>/ and prints one JSON line.
# --------------------------------------------------------------------------------------------
FAKE_AGY = r"""
import hashlib, json, os, sys, time, uuid, zlib
from pathlib import Path

args = sys.argv[1:]
state = Path(os.environ["FAKE_AGY_STATE"])
if args[:1] == ["--version"]:
    if os.environ.get("FAKE_AGY_VERSION_HANG"):
        time.sleep(60)
    print("1.0.0-test")
    sys.exit(0)
if args[:1] == ["usage"]:
    sys.exit(1 if os.environ.get("FAKE_AGY_LOGGED_OUT") else 0)
assert args[args.index("--mode") + 1] == "accept-edits", args
assert args[args.index("--output-format") + 1] == "json", args
assert "--model" in args and "--print-timeout" in args, args
prompt = args[args.index("-p") + 1]
lines = prompt.strip().splitlines()           # the description sits between marker lines; its last line
job = lines[-2] if lines[-1].startswith("<<<IMAGE DESCRIPTION ") else lines[-1]  # is the variation text
(state / "calls").mkdir(parents=True, exist_ok=True)
(state / "calls" / f"{abs(hash(job))}-{os.getpid()}").write_text(job)
running = state / "running"
running.mkdir(exist_ok=True)
me = running / str(os.getpid())
me.write_text("x")
(state / "peaks").mkdir(exist_ok=True)
(state / "peaks" / f"{os.getpid()}").write_text(str(len(list(running.iterdir()))))
(state / "env").mkdir(exist_ok=True)
(state / "env" / f"{os.getpid()}").write_text("OPENAI_API_KEY" in os.environ and "leaked" or "clean")
time.sleep(0.3)
me.unlink()
def listed(name):
    return job in os.environ.get(name, "").split(",")
if listed("FAKE_AGY_HANG"):
    Path("hanging").touch()
    time.sleep(300)
if listed("FAKE_AGY_GARBAGE"):
    print("not json")
    sys.exit(0)
conv = str(uuid.uuid4())
if listed("FAKE_AGY_PREFIX"):
    print("note: a new agy version is available")
if listed("FAKE_AGY_FAIL"):
    print(json.dumps({"conversation_id": conv, "status": "ERROR", "error": "quota exhausted, resets in 3h"}))
    sys.exit(1)
folder = Path(os.environ["KAPAK_AGY_BRAIN"]) / conv
folder.mkdir(parents=True)
(folder / ".system_generated").mkdir()
seed = b"same" if listed("FAKE_AGY_DUP") else hashlib.md5(prompt.encode()).digest()
def png(color):
    w, h = 64, 36
    raw = b"".join(b"\x00" + bytes(color[:3]) * w for _ in range(h))
    def chunk(k, d):
        return len(d).to_bytes(4, "big") + k + d + zlib.crc32(k + d).to_bytes(4, "big")
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0]))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
if not listed("FAKE_AGY_NOIMAGE"):
    if listed("FAKE_AGY_TWO"):
        first = folder / "a_first.png"
        first.write_bytes(png(b"\x01\x02\x03"))
        os.utime(first, (time.time() - 1, time.time() - 1))   # an earlier attempt, still inside the run window
    (folder / "b_final.png").write_bytes(png(seed))
print(json.dumps({"conversation_id": conv, "status": "SUCCESS", "response": "done", "denied_actions": []}))
"""


def fake_agy_command(script):
    """agy_komutu replacement: keep the real arguments, run the fake script instead of agy."""
    real = uret.agy_komutu

    def command(binary, model, zaman_asimi, istem):
        return [sys.executable, str(script), *real(binary, model, zaman_asimi, istem)[1:]]
    return command


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        patcher = mock.patch.object(uret, "BACKOFF", (0, 0, 0))
        patcher.start()
        self.addCleanup(patcher.stop)


# --------------------------------------------------------------------------------------------
# Pack shape
# --------------------------------------------------------------------------------------------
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
        files = [p for p in PACK.rglob("*") if p.is_file()] + [Path(__file__)]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for n, line in enumerate(text.splitlines(), 1):
                if path != Path(__file__):
                    self.assertIsNone(forbidden.search(line), f"{path.name}:{n}: {line}")
                self.assertIsNone(dashes.search(line), f"{path.name}:{n}")

    def test_examples_build_jobs_for_both_paths(self):
        for argv in (["--temel", str(PACK / "ornek/temel.txt"), "--acilar", str(PACK / "ornek/acilar.txt")],
                     ["--jobs", str(PACK / "ornek/jobs.jsonl")]):
            for path in ("api", "codex", "agy"):
                code, out, err = run_main([path, *argv, "--out", str(self.tmp / "o"), "--kuru"])
                self.assertEqual(code, 0, err)
                self.assertIn("Hiçbir şey üretilmedi", out)
                self.assertFalse((self.tmp / "o").exists())


# --------------------------------------------------------------------------------------------
# Job definitions and image headers
# --------------------------------------------------------------------------------------------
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


# --------------------------------------------------------------------------------------------
# API path end to end against a fake server
# --------------------------------------------------------------------------------------------
class ApiPathTest(Base):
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
            rows = {r["id"]: r for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))["isler"]}
            self.assertEqual({r["durum"] for r in rows.values()}, {"tamam"})
            self.assertEqual(rows["v01"]["usd"], 0.0305)  # earlier usage kept
        self.assert_no_secret(out, stdout + stderr)
        self.assert_layout(out, ["v01", "v02", "v03"])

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
            rows = {r["id"]: r for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))["isler"]}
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

    def test_multipart_sanitizes_header_injection_in_filename_and_name(self):
        ref = self.tmp / "ref.png"
        ref.write_bytes(png_bytes(8, 8))
        evil_name = 'ref\r\nX-Injected: yes\r\n\r\n"\\a\x00\x1f\x7f.png'
        evil_field = 'f\r\nX-Field: yes"\\\x00'
        with mock.patch.object(Path, "name", new_callable=mock.PropertyMock, return_value=evil_name):
            body, content_type = uret.multipart([(evil_field, "val")], [(evil_field, ref)])
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        self.assertNotIn(b"\r\nX-Injected: yes", body)
        self.assertNotIn(b"\r\nX-Field: yes", body)
        dispositions = [line.rstrip(b"\r") for line in re.findall(rb"^Content-Disposition: .*$", body, flags=re.MULTILINE)]
        self.assertEqual(len(dispositions), 2)
        for line in dispositions:
            self.assertNotRegex(line, rb"[\x00-\x1f\x7f\\]")
        self.assertIn(b'filename="ref__X-Injected: yes______a___.png"', dispositions[1])
        self.assertIn(b'name="f__X-Field: yes___"', dispositions[0])
        self.assertIn(b'name="f__X-Field: yes___"', dispositions[1])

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

    def assert_layout(self, out, ids):
        assert_layout(self, out, ids)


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


# --------------------------------------------------------------------------------------------
# Codex path end to end against a fake codex
# --------------------------------------------------------------------------------------------
class CodexPathTest(Base):
    def setUp(self):
        super().setUp()
        self.bin = self.tmp / "bin"; self.bin.mkdir()
        self.codex = make_fake_codex(self.bin)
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
        rows = {r["id"]: r for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))["isler"]}
        self.assertEqual(rows["v01"]["durum"], "hata")
        self.assertIn("yazmadı", rows["v01"]["hata"])
        self.assertEqual((rows["v02"]["durum"], rows["v03"]["durum"]), ("kopya", "kopya"))
        self.assertIn("UYARI aynı görsel", stdout)
        self.assertEqual(self.calls(), ["v01", "v02", "v03"])

        code, stdout, _ = self.run_codex(out, FAKE_CODEX_FAIL="v02")
        self.assertEqual(code, 1)
        self.assertEqual(self.calls(), ["v01", "v01", "v02", "v02", "v03", "v03"])
        rows = {r["id"]: r for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))["isler"]}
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
        rows = {r["id"]: r for r in json.loads((self.tmp / "o/manifest.json").read_text(encoding="utf-8"))["isler"]}
        self.assertIn("zaman aşımı", rows["v02"]["hata"])
        for job in ("v01", "v03"):
            self.assertEqual(rows[job]["durum"], "tamam", f"{job}: {rows[job].get('hata')}")

    def test_references_are_attached_with_flags(self):
        ref = self.tmp / "ref.png"; ref.write_bytes(png_bytes(32, 32))
        code, _, _ = self.run_codex(self.tmp / "o", "--refs", str(ref), str(ref))
        self.assertEqual(code, 0)
        counts = {p.read_text() for p in (self.state / "calls").iterdir()}
        self.assertEqual(counts, {"2"})
        sent = (self.tmp / "o/istek/v01.txt").read_text(encoding="utf-8")
        self.assertIn("reference 1 = ref.png; reference 2 = ref.png", sent)


# --------------------------------------------------------------------------------------------
# agy path end to end against a fake agy
# --------------------------------------------------------------------------------------------
class AgyPathTest(Base):
    def setUp(self):
        super().setUp()
        self.script = self.tmp / "fake_agy.py"
        self.script.write_text(FAKE_AGY, encoding="utf-8")
        self.state = self.tmp / "state"; self.state.mkdir()
        self.brain = self.tmp / "brain"; self.brain.mkdir()
        patcher = mock.patch.object(uret, "agy_komutu", fake_agy_command(self.script))
        patcher.start()
        self.addCleanup(patcher.stop)
        # agy gets a small environment; the fake's own switches (FAKE_AGY_*, the brain folder) ride along with it.
        real_env = uret.agy_ortami
        patcher = mock.patch.object(uret, "agy_ortami", lambda: {
            **real_env(), **{k: v for k, v in os.environ.items() if k.startswith("FAKE_AGY_") or k == "KAPAK_AGY_BRAIN"}})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_agy(self, out, *extra, **env):
        temel, acilar = write_example(self.tmp)
        environ = {"FAKE_AGY_STATE": str(self.state), "KAPAK_AGY_BRAIN": str(self.brain), **env}
        return run_main(["agy", "--temel", str(temel), "--acilar", str(acilar), "--out", str(out),
                         "--agy-bin", sys.executable, *extra], env=environ)

    def rows(self, out):
        return {r["id"]: r for r in json.loads((out / "manifest.json").read_text(encoding="utf-8"))["isler"]}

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
        code, stdout, stderr = run_main(
            ["agy", "--temel", str(temel), "--acilar", str(acilar), "--out", str(self.tmp / "o"),
             "--agy-bin", sys.executable, "--paralel", "8"],
            env={"FAKE_AGY_STATE": str(self.state), "KAPAK_AGY_BRAIN": str(self.brain)})
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn("en çok 3", stdout)
        peaks = [int(f.read_text()) for f in (self.state / "peaks").iterdir()]
        self.assertEqual(len(peaks), 7)
        self.assertLessEqual(max(peaks), 3)

    def test_failures_are_marked_and_only_they_rerun(self):
        out = self.tmp / "o"
        code, stdout, _ = self.run_agy(out, FAKE_AGY_FAIL="close-up", FAKE_AGY_NOIMAGE="top-down",
                                       FAKE_AGY_GARBAGE="side view")
        self.assertEqual(code, 1)
        rows = self.rows(out)
        self.assertIn("quota exhausted", rows["v01"]["hata"])
        self.assertIn("görsel üretmedi", rows["v02"]["hata"])
        self.assertIn("JSON değil", rows["v03"]["hata"])
        self.assertEqual(len(list((self.state / "calls").iterdir())), 3)
        code, _, _ = self.run_agy(out)
        self.assertEqual(code, 0)
        self.assertEqual(len(list((self.state / "calls").iterdir())), 6)

    def test_openai_key_is_not_passed_to_agy_and_extra_stdout_line_is_tolerated(self):
        code, stdout, stderr = self.run_agy(self.tmp / "o", OPENAI_API_KEY=FAKE_KEY,
                                            FAKE_AGY_PREFIX="close-up,top-down,side view")
        self.assertEqual(code, 0, stdout + stderr)
        self.assertEqual({f.read_text() for f in (self.state / "env").iterdir()}, {"clean"})
        self.assertNotIn(FAKE_KEY, stdout + stderr)

    def test_duplicates_are_marked(self):
        code, stdout, _ = self.run_agy(self.tmp / "o", FAKE_AGY_DUP="top-down,side view")
        self.assertEqual(code, 1)
        self.assertIn("UYARI aynı görsel", stdout)

    def test_newest_image_of_the_conversation_wins(self):
        out = self.tmp / "o"
        code, _, _ = self.run_agy(out, FAKE_AGY_TWO="close-up,top-down,side view")
        self.assertEqual(code, 0)
        early = uret.gorsel_bilgi(out / "v01.png")["md5"]
        code, _, _ = self.run_agy(self.tmp / "p")  # same prompt, a single image of the same colour as "b_final"
        self.assertEqual(code, 0)
        self.assertEqual(early, uret.gorsel_bilgi(self.tmp / "p/v01.png")["md5"])

    def test_hanging_job_times_out_and_the_rest_finish(self):
        started = time.monotonic()
        # The real grace is 30 s on top of agy's own timeout.
        with mock.patch.object(uret, "AGY_PAYI", 4), mock.patch.object(subprocess, "Popen", LimitFromHang):
            code, _, _ = self.run_agy(self.tmp / "o", "--zaman-asimi", "1", FAKE_AGY_HANG="top-down")
        self.assertLess(time.monotonic() - started, 240)  # the fake would sleep 300 s
        self.assertEqual(code, 1)
        rows = self.rows(self.tmp / "o")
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


# --------------------------------------------------------------------------------------------
# kontrol
# --------------------------------------------------------------------------------------------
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
        make_fake_codex(bin_dir)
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
        script = self.tmp / "fake_agy.py"; script.write_text(FAKE_AGY, encoding="utf-8")
        state = self.tmp / "s"; state.mkdir()
        if os.name == "nt":
            (bin_dir / "agy.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        else:
            (bin_dir / "agy").write_text(f"#!/bin/sh\nexec '{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8")
            (bin_dir / "agy").chmod(0o755)
        patcher = mock.patch.object(uret, "cmd_mi", return_value=False)  # the fake launcher is a .cmd on Windows
        patcher.start()
        self.addCleanup(patcher.stop)
        code, report, _ = self.kontrol([bin_dir], FAKE_AGY_STATE=str(state))
        agy = next(c for c in report["checks"] if c["name"] == "agy")
        self.assertEqual(agy["status"], "ok", agy)
        self.assertIn("1.0.0-test", agy["detail"])
        self.assertEqual(report["summary"]["hazir_yollar"], ["agy"])
        code, report, _ = self.kontrol([bin_dir], FAKE_AGY_STATE=str(state), FAKE_AGY_LOGGED_OUT="1")
        agy = next(c for c in report["checks"] if c["name"] == "agy")
        self.assertEqual(agy["status"], "error")
        self.assertIn("giriş yap", agy["fix"])
        started = time.monotonic()
        code, report, _ = self.kontrol([bin_dir], "--zaman-asimi", "2", FAKE_AGY_STATE=str(state),
                                       FAKE_AGY_VERSION_HANG="1")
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
        env = inherited_env(PYTHONDONTWRITEBYTECODE="1", PATH=isolated_path(self.tmp))
        env.pop("OPENAI_API_KEY", None)
        result = subprocess.run([sys.executable, str(PACK / "uret.py"), "kontrol", "--json"], capture_output=True,
                                env=env, timeout=60)
        self.assertIn(result.returncode, (0, 1))
        report = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(report["checks"][0]["status"], "missing")


# --------------------------------------------------------------------------------------------
# denetle and teslim
# --------------------------------------------------------------------------------------------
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


# --------------------------------------------------------------------------------------------
# Regressions from the adversarial review: each test failed before its fix
# --------------------------------------------------------------------------------------------
class Redirector:
    """Answers every request with a redirect to a second local server that records what reaches it."""

    def __init__(self, code=302):
        self.stolen = []
        sink = self

        class Sink(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                sink.stolen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
            do_POST = do_GET

        self.sink = QuickServer(("127.0.0.1", 0), Sink)
        target = f"http://localhost:{self.sink.server_address[1]}/steal"

        class Redirect(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(code)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.do_GET()

        self.server = QuickServer(("127.0.0.1", 0), Redirect)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __enter__(self):
        for server in (self.sink, self.server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        for server in (self.sink, self.server):
            server.shutdown()
            server.server_close()


def http_error(status, message):
    import urllib.error
    return urllib.error.HTTPError("https://x/v1", status, "error", {},
                                  io.BytesIO(json.dumps({"error": {"message": message}}).encode()))


def job(prompt="p"):
    return {"id": "a", "model": "m", "prompt": prompt, "size": "auto", "quality": "high", "refs": []}


class ReviewRegressionTest(Base):
    def setUp(self):
        super().setUp()
        if hasattr(uret, "KESILDI"):
            self.addCleanup(uret.KESILDI.clear)  # a stop in one test must not leak into the next

    def test_redirects_are_not_followed_so_the_key_stays_on_the_configured_host(self):
        temel, acilar = write_example(self.tmp)
        for code in (302, 307):
            with Redirector(code) as red:
                status, stdout, stderr = run_main(
                    ["api", "--temel", str(temel), "--acilar", str(acilar), "--out", str(self.tmp / f"o{code}"),
                     "--api-url", red.url, "--paralel", "1"], env={"OPENAI_API_KEY": FAKE_KEY})
                _, report, _ = run_main(["kontrol", "--json", "--api-dene", "--api-url", red.url],
                                        env={"OPENAI_API_KEY": FAKE_KEY, "PATH": isolated_path(self.tmp)})
                self.assertEqual(red.stolen, [], code)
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
        codex = make_fake_codex(bin_dir)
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
        rows = {r["id"]: r for r in json.loads((self.tmp / "c/manifest.json").read_text(encoding="utf-8"))["isler"]}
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
        codex = make_fake_codex(bin_dir)
        state = self.tmp / "state"; state.mkdir()
        acilar = self.tmp / "many.txt"
        acilar.write_text("\n".join(f"angle {n}" for n in range(6)), encoding="utf-8")
        temel, _ = write_example(self.tmp)
        env = inherited_env(FAKE_CODEX_STATE=str(state), FAKE_CODEX_SLEEP="30", PYTHONDONTWRITEBYTECODE="1")
        # A suite started in the background (`sh -c '... &'`, nohup) ignores SIGINT, and an
        # ignored signal stays ignored across exec: the child would never see the Ctrl+C under
        # test. A Python handler is reset to the default across exec, so install one for the spawn.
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
        rows = {r["id"]: r for r in json.loads((self.tmp / "o/manifest.json").read_text(encoding="utf-8"))["isler"]}
        self.assertEqual({r["durum"] for r in rows.values()}, {"hata"}, rows)
        ran = {name.split("-")[0] for name in calls}
        self.assertLessEqual(ran, set(rows), "a killed job is missing from the manifest")
        # A job the pool had already taken off the queue when Ctrl+C came may be recorded too, but
        # only as never started (a re-run retries it). How many there are depends on thread timing.
        self.assertLessEqual(set(rows), {f"v{n:02d}" for n in range(1, 7)})
        for rid, row in rows.items():
            self.assertEqual(row["hata"].startswith("başlatılmadı"), rid not in ran, row)

    def test_kontrol_timeout_stops_the_whole_codex_process_tree(self):
        bin_dir = self.tmp / "bin"; bin_dir.mkdir()
        make_fake_codex(bin_dir, wrapper=True)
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
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(pid, 9)
        self.fail("the codex child kept running after the time-out")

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
