"""extras/threejs-motoru: optional three.js scene pack. No network, no npm; Node-only checks skip without node."""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/threejs-motoru"
FILES = ("README.md", "SKILL.md", "TAKTIKLER.md", "KAHRAMAN.md", "TOPLULUK.md",
         "arac/kontrol.py", "arac/sunucu.py", "arac/bak.mjs",
         "sablon/index.html", "sablon/motor.js", "sablon/KURALLAR.md", "sablon/NOTLAR.md", "sablon/package.json")
TEXT_SUFFIXES = (".md", ".py", ".mjs", ".js", ".html", ".json")


def load(path):
    spec = importlib.util.spec_from_file_location("threejs_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(module)
    return module


def run_tool(script, *args, cwd=None, **env):
    # Empty PATH, and a pipe whose default encoding cannot represent Turkish.
    settings = inherited_env(PATH="", PYTHONIOENCODING="cp1252", PYTHONUTF8="0",
                             PYTHONDONTWRITEBYTECODE="1", NODE_PATH="")
    settings.update(env)
    return subprocess.run([sys.executable, script, *args], cwd=cwd,
                          capture_output=True, encoding="utf-8", env=settings, timeout=60)


class ToolTest(unittest.TestCase):
    def test_kontrol_report_is_utf8(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        for args, code in ((["--help"], 0), (["--proje", tmp], 1), (["--proje", tmp, "--json"], 1)):
            with self.subTest(args=args):
                result = run_tool(PACK / "arac/kontrol.py", *args)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(result.returncode, code, result.stderr)
                if "--json" in args:
                    self.assertFalse(json.loads(result.stdout)["ozet"]["ok"])
                else:
                    self.assertIn("ön kontrolü", result.stdout)
                if args == ["--proje", tmp]:
                    for hint in ("Eksik zorunlu parça", "node", "npm install three playwright-core"):
                        self.assertIn(hint, result.stdout)

    def test_sunucu_help_and_errors_are_utf8(self):
        result = run_tool(PACK / "arac/sunucu.py", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sessiz statik sunucu (yalnız", " ".join(result.stdout.split()))
        with tempfile.TemporaryDirectory() as tmp:
            result = run_tool(PACK / "arac/sunucu.py", "--kok", str(Path(tmp) / "yok"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("Klasör yok", result.stderr)


class PackShapeTest(unittest.TestCase):
    def test_pack_imports_into_shared_and_client_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"; vault.mkdir()
            state = Path(tmp) / "state"; state.mkdir()
            skills = load(ROOT / "template/.claude/scripts/beyin_v3_skills.py")
            result = skills.import_skill(vault, state, PACK, mode="copy")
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
    @unittest.skipUnless(shutil.which("node"), "node yok")
    def test_bak_mjs_parses(self):
        result = subprocess.run(["node", "--check", PACK / "arac/bak.mjs"], capture_output=True,
                                env=inherited_env(), timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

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


class PackageTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.three = self.root / "node_modules/three/package.json"
        self.three.parent.mkdir(parents=True)

    def check(self):
        result = run_tool(PACK / "arac/kontrol.py", "--proje", self.root, "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("gizli-metin", result.stdout + result.stderr)
        info = json.loads(result.stdout)
        self.assertFalse(info["ozet"]["ok"])
        self.assertIn("node", info["ozet"]["eksik"])
        return {row["ad"]: row for row in info["kontroller"]}, info["ozet"]["eksik"]

    def test_packages_with_and_without_bom(self):
        packages = {"three": "0.187.0", "playwright-core": "1.65.2"}
        for encoding in ("utf-8", "utf-8-sig"):
            with self.subTest(encoding=encoding):
                for name, version in packages.items():
                    folder = self.root / "node_modules" / name
                    folder.mkdir(exist_ok=True)
                    data = json.dumps({"name": name, "version": version})
                    (folder / "package.json").write_bytes(data.encode(encoding))
                checks, missing = self.check()
                self.assertEqual(checks["node"]["durum"], "yok")
                for name, version in packages.items():
                    self.assertEqual(checks[name]["durum"], "tamam")
                    self.assertIn(version, checks[name]["ayrinti"])
                    self.assertNotIn(name, missing)

    def test_broken_manifest_is_diagnosed_from_one_read(self):
        kontrol = load(PACK / "arac/kontrol.py")
        self.three.write_bytes(b'{"version":')
        report = []
        with patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
            kontrol.paket_bak(report, self.root, "three")
        self.assertIn("satır 1", report[0]["ayrinti"])
        self.assertEqual([c.args[0] for c in read.call_args_list].count(self.three), 1)

    def test_kontrol_names_a_broken_package_file(self):
        for data, reason in ((b"", "boş"), (b'{"version":\n"gizli-metin', "geçerli JSON değil (satır 2)"),
                             ('{"version": "gizli-metin ş"}'.encode("cp1254"), "UTF-8 değil"),
                             (b'{"a":' * 60000 + b"1" + b"}" * 60000, "çok derin"), (None, "klasör")):
            with self.subTest(reason):
                if data is None:
                    self.three.unlink()
                    self.three.mkdir()
                else:
                    self.three.write_bytes(data)
                checks, _ = self.check()
                check = checks["three"]
                self.assertEqual(check["durum"], "yok")
                self.assertIn(f"{self.three} ", check["ayrinti"])
                self.assertIn(reason, check["ayrinti"])
                self.assertIn("yeniden kur", check["ipucu"])


if __name__ == "__main__":
    unittest.main()
