"""extras/threejs-motoru: optional three.js scene pack. No network, no npm; Node-only checks skip without node."""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/threejs-motoru"
FILES = ("README.md", "SKILL.md", "TAKTIKLER.md", "KAHRAMAN.md", "TOPLULUK.md",
         "arac/kontrol.py", "arac/sunucu.py", "arac/bak.mjs",
         "sablon/index.html", "sablon/motor.js", "sablon/KURALLAR.md", "sablon/NOTLAR.md", "sablon/package.json")
TEXT_SUFFIXES = (".md", ".py", ".mjs", ".js", ".html", ".json")


def skills_module():
    spec = importlib.util.spec_from_file_location("v3_skills_threejs_motoru", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"threejs_motoru_{name}", PACK / "arac" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    eski = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # keep the pack free of __pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = eski
    return module


def run_kontrol(*args, path=""):
    env = inherited_env(PATH=path, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", NODE_PATH="")
    return subprocess.run([sys.executable, str(PACK / "arac/kontrol.py"), *args], capture_output=True,
                          text=True, encoding="utf-8", env=env, timeout=60, check=False)


class LocalCodePageTest(unittest.TestCase):
    """A Windows pipe opens with the local code page, which may lack Turkish letters."""

    def run_tool(self, name, *args):
        env = inherited_env(PATH="", PYTHONIOENCODING="cp1252", PYTHONUTF8="0", PYTHONDONTWRITEBYTECODE="1", NODE_PATH="")
        return subprocess.run([sys.executable, str(PACK / "arac" / name), *args], capture_output=True,
                              env=env, timeout=60, check=False)

    def test_kontrol_report_is_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            for args, code in ((["--help"], 0), (["--proje", tmp], 1), (["--proje", tmp, "--json"], 1)):
                with self.subTest(args=args):
                    result = self.run_tool("kontrol.py", *args)
                    output = result.stdout.decode("utf-8")
                    self.assertNotIn(b"UnicodeEncodeError", result.stderr)
                    self.assertEqual(result.returncode, code)
                    if "--json" in args:
                        self.assertFalse(json.loads(output)["ozet"]["ok"])
                    else:
                        self.assertIn("ön kontrolü", output)

    def test_sunucu_help_and_errors_are_utf8(self):
        result = self.run_tool("sunucu.py", "--help")
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        self.assertIn("sessiz statik sunucu (yalnız", " ".join(result.stdout.decode("utf-8").split()))
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_tool("sunucu.py", "--kok", str(Path(tmp) / "yok"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("Klasör yok", result.stderr.decode("utf-8"))


class PackShapeTest(unittest.TestCase):
    def test_pack_imports_into_shared_and_client_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"; vault.mkdir()
            state = Path(tmp) / "state"; state.mkdir()
            result = skills_module().import_skill(vault, state, PACK, mode="copy")
            self.assertEqual(result["conflicts"], [])
            for side in (".agents", ".claude"):
                root = vault / side / "skills/threejs-motoru"
                for name in FILES:
                    self.assertEqual((root / name).read_bytes(), (PACK / name).read_bytes(), f"{side}/{name}")
                self.assertFalse(list(root.rglob("__pycache__")), side)

    def test_skill_front_matter_and_links(self):
        text = (PACK / "SKILL.md").read_text(encoding="utf-8")
        front = re.match(r"---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(front)
        self.assertIn("name: threejs-motoru", front.group(1).splitlines())
        self.assertRegex(front.group(1), r"(?m)^description: \S")
        self.assertLessEqual(len(text.splitlines()), 250)
        for path in PACK.rglob("*.md"):
            prose = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S)  # code is not a link
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", prose):
                self.assertTrue((path.parent / target).exists(), f"{path.name}: {target}")
        for name in ("KAHRAMAN.md", "TAKTIKLER.md", "TOPLULUK.md"):
            self.assertIn(f"]({name})", text, name)
        for tool in ("kontrol.py", "bak.mjs", "sunucu.py"):
            self.assertIn(tool, text, tool)

    def test_no_brand_private_path_dash_or_circumflex(self):
        forbidden = re.compile(r"avenox(?!beyin)|limon|taha|/Users/|—|–|â|Â", re.I)
        files = [p for p in PACK.rglob("*") if p.is_file() and p.suffix in TEXT_SUFFIXES]
        files.append(Path(__file__))
        self.assertGreaterEqual(len(files), len(FILES))
        for path in files:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if path == Path(__file__) and "forbidden = re.compile" in line:
                    continue
                self.assertIsNone(forbidden.search(line), f"{path.name}:{number}: {line}")


class TemplateTest(unittest.TestCase):
    def test_import_map_is_local_and_has_no_cdn(self):
        html = (PACK / "sablon/index.html").read_text(encoding="utf-8")
        found = re.search(r'<script type="importmap">\s*(\{.*?\})\s*</script>', html, re.S)
        self.assertIsNotNone(found)
        imports = json.loads(found.group(1))["imports"]
        self.assertEqual(imports["three"], "/node_modules/three/build/three.module.js")
        self.assertEqual(imports["three/addons/"], "/node_modules/three/examples/jsm/")
        for name in ("index.html", "motor.js"):
            body = (PACK / "sablon" / name).read_text(encoding="utf-8")
            self.assertNotRegex(body, r"https?://(?!127\.0\.0\.1)", name)
            self.assertNotRegex(body, r"unpkg|jsdelivr|esm\.sh|cdnjs|skypack", name)

    def test_motor_exposes_modes_the_tools_read(self):
        motor = (PACK / "sablon/motor.js").read_text(encoding="utf-8")
        for key in ("'t'", "'demo'", "'nopost'", "'masa'", "'aci'", "'yakin'", "window.__motor", "hazir",
                    "setPixelRatio", "resize", "AudioContext", "unhandledrejection"):
            self.assertIn(key, motor, key)
        bak = (PACK / "arac/bak.mjs").read_text(encoding="utf-8")
        self.assertIn("window.__motor", bak)
        for option in ("an", "t", "cikti", "boyut", "sorgu", "kayit", "tus", "tikla", "webgpu", "kok"):
            self.assertIn(f"sec('{option}'", bak, option)
        self.assertIn("channel: 'chrome'", bak)
        self.assertIn("channel: 'msedge'", bak)

    def test_notes_template_starts_blank_and_package_pins_three(self):
        for line in (PACK / "sablon/NOTLAR.md").read_text(encoding="utf-8").splitlines():
            self.assertNotRegex(line, r"\d{4}-\d{2}-\d{2}|\b\d{1,2} (Ocak|Şubat|Mart|Nisan|Mayıs|Haziran|Temmuz|"
                                      r"Ağustos|Eylül|Ekim|Kasım|Aralık) \d{4}", line)
        package = json.loads((PACK / "sablon/package.json").read_text(encoding="utf-8"))
        self.assertIs(package["private"], True)
        self.assertEqual(package["type"], "module")
        self.assertEqual(package["dependencies"]["three"], "^0.187.0")
        self.assertIn("playwright-core", package["dependencies"])


class ToolTest(unittest.TestCase):
    def test_python_tools_compile(self):
        for name in ("kontrol.py", "sunucu.py"):
            source = (PACK / "arac" / name).read_text(encoding="utf-8")
            compile(source, name, "exec")  # in memory: no __pycache__ in the pack

    def test_kontrol_without_tools_fails_cleanly_in_turkish(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_kontrol("--proje", tmp)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertNotIn("Traceback", result.stdout + result.stderr)
            self.assertIn("Eksik zorunlu parça", result.stdout)
            self.assertIn("node", result.stdout)
            self.assertIn("npm install three playwright-core", result.stdout)

    def test_kontrol_json_is_valid_and_finds_project_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, version in (("three", "0.187.0"), ("playwright-core", "1.65.2")):
                folder = Path(tmp) / "node_modules" / name; folder.mkdir(parents=True)
                (folder / "package.json").write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")
            result = run_kontrol("--proje", tmp, "--json")
            self.assertNotIn("Traceback", result.stderr)
            report = json.loads(result.stdout)
            self.assertFalse(report["ozet"]["ok"])  # node and npm are missing from the empty PATH
            checks = {item["ad"]: item for item in report["kontroller"]}
            self.assertEqual(checks["node"]["durum"], "yok")
            self.assertEqual(checks["three"]["durum"], "tamam")
            self.assertIn("0.187.0", checks["three"]["ayrinti"])
            self.assertEqual(checks["playwright-core"]["durum"], "tamam")
            self.assertIn("node", report["ozet"]["eksik"])
            self.assertNotIn("three", report["ozet"]["eksik"])

    def test_kontrol_reads_bom_prefixed_package_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, version in (("three", "0.187.0"), ("playwright-core", "1.65.2")):
                folder = Path(tmp) / "node_modules" / name; folder.mkdir(parents=True)
                (folder / "package.json").write_bytes(
                    b"\xef\xbb\xbf" + json.dumps({"name": name, "version": version}).encode("utf-8"))
            result = run_kontrol("--proje", tmp, "--json")
            self.assertNotIn("Traceback", result.stderr)
            report = json.loads(result.stdout)
            checks = {item["ad"]: item for item in report["kontroller"]}
            self.assertEqual(checks["three"]["durum"], "tamam")
            self.assertIn("0.187.0", checks["three"]["ayrinti"])
            self.assertEqual(checks["playwright-core"]["durum"], "tamam")
            self.assertNotIn("three", report["ozet"]["eksik"])
            self.assertNotIn("playwright-core", report["ozet"]["eksik"])

    def test_kontrol_names_a_broken_package_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp).resolve() / "node_modules/three/package.json"
            for data, reason in ((b"", "boş"), (b'{"version":\n"gizli-metin', "geçerli JSON değil (satır 2)"),
                                 ('{"version": "gizli-metin ş"}'.encode("cp1254"), "UTF-8 değil"),
                                 (b'{"a":' * 60000 + b"1" + b"}" * 60000, "çok derin"), (None, "klasör")):
                with self.subTest(reason):
                    if data is None:
                        target.unlink(); target.mkdir()
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(data)
                    result = run_kontrol("--proje", str(target.parents[2]), "--json")
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertNotIn("gizli-metin", result.stdout + result.stderr)
                    check = {item["ad"]: item for item in json.loads(result.stdout)["kontroller"]}["three"]
                    self.assertEqual(check["durum"], "yok")
                    self.assertIn(f"{target} ", check["ayrinti"])
                    self.assertIn(reason, check["ayrinti"])
                    self.assertIn("yeniden kur", check["ipucu"])

    def test_sunucu_serves_with_no_store_on_loopback(self):
        sunucu_mod = load_tool("sunucu")
        with tempfile.TemporaryDirectory() as tmp:
            # Bytes, not text: write_text would turn the newline into CRLF on Windows.
            (Path(tmp) / "sahne.mjs").write_bytes(b"export const a = 1;\n")
            server = sunucu_mod.sunucu_kur(tmp, 0)  # port 0: the OS picks a free port
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                host, port = server.server_address[:2]
                self.assertEqual(host, "127.0.0.1")
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/sahne.mjs", timeout=10) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertIn("javascript", response.headers["Content-Type"])
                    self.assertEqual(response.read(), b"export const a = 1;\n")
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=10)

    @unittest.skipUnless(shutil.which("node"), "node yok")
    def test_bak_mjs_parses(self):
        result = subprocess.run(["node", "--check", str(PACK / "arac/bak.mjs")], capture_output=True, text=True,
                                env=inherited_env(), timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
