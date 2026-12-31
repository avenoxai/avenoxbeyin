import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_extras_video_motoru_test import check_pipe, broken_json, load_module
from v3_package_helpers import ROOT, inherited_env

PACK = ROOT / "extras/threejs-motoru"
NODE = shutil.which("node")

def run_tool(path, *args, cwd=None, **env):
    """A pack tool as a real process; stdout and stderr are decoded as UTF-8, whatever PYTHONIOENCODING says."""
    environ = inherited_env(**{"PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", "NODE_PATH": "", **env})
    done = subprocess.run([sys.executable, str(path), *map(str, args)], cwd=cwd, capture_output=True, env=environ,
                          timeout=60, check=False)
    done.stdout, done.stderr = done.stdout.decode("utf-8"), done.stderr.decode("utf-8", "replace")
    return done

def symlink_or_skip(test, target, link, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as error:  # Windows without the symlink privilege
        test.skipTest(f"symlink kurulamadı: {error}")

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

class PackTest(Base):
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

class KontrolTest(Base):
    def report(self, project, **env):
        result = run_tool(PACK / "arac/kontrol.py", "--proje", project, "--json", PATH="", **env)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["ozet"]["ok"])
        return {item["ad"]: item for item in report["kontroller"]}, report["ozet"]["eksik"]

    def package(self, node_modules, name, version, encoding="utf-8"):
        folder = node_modules / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "package.json").write_text(json.dumps({"name": name, "version": version}), encoding=encoding)

    def test_utf8_report_on_a_legacy_code_page(self):
        check_pipe(self, PACK / "arac/kontrol.py", 1, "--proje", self.tmp, PATH="")

    def test_project_packages_are_found_with_and_without_a_bom(self):
        for encoding in ("utf-8", "utf-8-sig"):
            with self.subTest(encoding=encoding):
                self.package(self.tmp / "node_modules", "three", "0.187.0", encoding)
                self.package(self.tmp / "node_modules", "playwright-core", "1.65.2", encoding)
                checks, missing = self.report(self.tmp)
                self.assertEqual({name: checks[name]["durum"] for name in ("node", "three", "playwright-core")},
                                 {"node": "yok", "three": "tamam", "playwright-core": "tamam"})
                self.assertIn("0.187.0", checks["three"]["ayrinti"])
                self.assertIn("node", missing)
                self.assertFalse({"three", "playwright-core"} & set(missing), missing)

    def test_a_broken_package_file_is_named(self):
        target = self.tmp / "node_modules/three/package.json"
        target.parent.mkdir(parents=True)
        def check():
            result = self.report(self.tmp)[0]["three"]
            self.assertEqual(result["durum"], "yok")
            return result["ayrinti"]
        broken_json(self, target, check, b'{"version":' + b'9' * 5000 + b'}')

        target.write_bytes(b'{"version":')
        rapor = []
        with patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
            load_module("threejs_kontrol", PACK / "arac/kontrol.py").paket_bak(rapor, self.tmp, "three")
        self.assertIn("satır 1", rapor[0]["ayrinti"])
        self.assertEqual([call.args[0] for call in read.call_args_list].count(target), 1)

    def recorder(self, project, system="Linux", **env):
        """What the check says about Playwright's ffmpeg, with an empty home folder."""
        kontrol, report = load_module("threejs_kontrol_ffmpeg", PACK / "arac/kontrol.py"), []
        clean = {k: v for k, v in os.environ.items() if k not in ("PLAYWRIGHT_BROWSERS_PATH", "XDG_CACHE_HOME")}
        with patch.dict(os.environ, {**clean, **env}, clear=True), patch.object(kontrol.platform, "system", return_value=system), \
                patch.object(kontrol.Path, "home", return_value=self.tmp / "ev"):
            kontrol.ffmpeg_bak(report, project)
        return report[0]["durum"]

    def test_ffmpeg_in_the_cache_folder_of_the_user(self):
        cache = self.tmp / "onbellek"
        self.assertEqual(self.recorder(self.tmp, XDG_CACHE_HOME=str(cache)), "yok")
        (cache / "ms-playwright/ffmpeg-1011").mkdir(parents=True)
        self.assertEqual(self.recorder(self.tmp, XDG_CACHE_HOME=str(cache)), "tamam")
        self.assertEqual(self.recorder(self.tmp, XDG_CACHE_HOME=""), "yok")
        self.assertEqual(self.recorder(self.tmp, "Darwin", XDG_CACHE_HOME=str(cache)), "yok")  # Playwright reads it on Linux only
        (self.tmp / "ev/.cache/ms-playwright/ffmpeg-1011").mkdir(parents=True)
        self.assertEqual(self.recorder(self.tmp), "tamam")

    def test_ffmpeg_inside_the_project_package(self):
        project = self.tmp / "sahne"
        self.assertEqual(self.recorder(project, PLAYWRIGHT_BROWSERS_PATH="0"), "yok")
        (project / "node_modules/playwright-core/.local-browsers/ffmpeg-1011").mkdir(parents=True)
        self.assertEqual(self.recorder(project, PLAYWRIGHT_BROWSERS_PATH="0"), "tamam")
        self.assertEqual(self.recorder(project), "yok")

    def test_copy_above_the_project_is_not_installed(self):
        project, above = self.tmp / "kullanici/sahne", self.tmp / "node_modules"
        project.mkdir(parents=True)
        for name in ("three", "playwright-core"):
            self.package(above, name, "9.9.9")
        self.package(self.tmp / "global", "playwright-core", "8.8.8")
        checks, _ = self.report(project, NODE_PATH=str(self.tmp / "global"))
        for name in ("three", "playwright-core"):
            self.assertNotEqual(checks[name]["durum"], "tamam", checks[name])
            self.assertIn("npm install", checks[name]["ipucu"], name)
            self.assertIn(str(above / name), checks[name]["ayrinti"], name)

class SunucuPortTest(Base):
    def test_windows_disables_so_reuseaddr_so_busy_port_is_refused(self):
        sunucu = load_module("threejs_sunucu_port", PACK / "arac/sunucu.py")
        self.assertEqual(sunucu.Sunucu.allow_reuse_address, os.name != "nt")
        with patch.object(os, "name", "nt"):
            self.assertFalse(load_module("threejs_sunucu_windows", PACK / "arac/sunucu.py").Sunucu.allow_reuse_address)
        first = sunucu.sunucu_kur(self.tmp, 0)
        self.addCleanup(first.server_close)
        port = first.server_address[1]
        with self.assertRaises(OSError):
            second = sunucu.sunucu_kur(self.tmp, port)
            second.server_close()
        other = sunucu.sunucu_kur(self.tmp, 0)
        self.addCleanup(other.server_close)
        self.assertNotEqual(other.server_address[1], port)

if __name__ == "__main__":
    unittest.main()
