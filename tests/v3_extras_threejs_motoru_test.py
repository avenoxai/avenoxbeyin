import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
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


def get(port, path, host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.putrequest("GET", path, skip_host=True)
        connection.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        connection.endheaders()
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


class SunucuTest(Base):
    def setUp(self):
        super().setUp()
        self.sunucu_mod = load_module("threejs_motoru_sunucu", PACK / "arac/sunucu.py")
        self.proje = self.tmp / "proje"
        (self.proje / "alt").mkdir(parents=True)
        (self.proje / "index.html").write_bytes(b"<!doctype html>SAHNE-OK\n")
        (self.proje / "sahne.mjs").write_bytes(b"export const a = 1;\n")
        (self.proje / "alt/veri.txt").write_bytes(b"ALT-OK\n")
        (self.proje / ".env").write_bytes(b"CANARY-DOTFILE-1\n")
        (self.tmp / "disari").mkdir()
        (self.tmp / "disari/gizli.txt").write_bytes(b"CANARY-OUTSIDE-2\n")

    def serve(self):
        server = self.sunucu_mod.sunucu_kur(self.proje, 0)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
        self.addCleanup(stop)
        host, port = server.server_address[:2]
        self.assertEqual(host, "127.0.0.1")
        return port

    def test_own_files_are_served_to_own_host_only_and_never_cached(self):
        port = self.serve()
        page = b"<!doctype html>SAHNE-OK\n"
        for path, host, content in (("/index.html", None, page), ("/", f"localhost:{port}", page),
                                    ("/alt/veri.txt", None, b"ALT-OK\n")):
            status, headers, body = get(port, path, host)
            self.assertEqual((status, body, headers["Cache-Control"]), (200, content, "no-store"), path)
        status, headers, body = get(port, "/sahne.mjs")
        self.assertEqual((status, body), (200, b"export const a = 1;\n"))
        self.assertIn("javascript", headers["Content-Type"])
        for host in (f"rebind.attacker.example:{port}", "127.0.0.1:1", f"127.0.0.1.attacker.example:{port}", ""):
            status, _, body = get(port, "/index.html", host)
            self.assertEqual(status, 403, host)
            self.assertNotIn(b"SAHNE-OK", body, host)

    def test_no_listing_no_dotfiles_no_links_out(self):
        port = self.serve()
        symlink_or_skip(self, self.tmp / "disari/gizli.txt", self.proje / "baglanti.txt")
        symlink_or_skip(self, self.tmp / "disari", self.proje / "klasor", directory=True)
        for path in ("/alt/", "/alt", "/.env", "/%2eenv", "/alt/../.env", "/baglanti.txt", "/klasor/gizli.txt",
                     "/klasor/"):
            status, _, body = get(port, path)
            self.assertIn(status, (301, 404), path)
            for canary in (b"CANARY-DOTFILE-1", b"CANARY-OUTSIDE-2", b"veri.txt"):
                self.assertNotIn(canary, body, path)
        self.assertEqual(get(port, "/alt/")[0], 404)

    def assert_refused(self, result):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("http://127.0.0.1", result.stdout)

    def test_vault_and_home_roots_are_refused(self):
        kasa, obsidian, surum = self.tmp / "kasa", self.tmp / "obsidian-kasa", self.tmp / "surum-kasa"
        (kasa / "Notlar").mkdir(parents=True)
        (kasa / ".beyin-preferences.json").write_text("{}", encoding="utf-8")
        (obsidian / ".obsidian").mkdir(parents=True)
        surum.mkdir()
        (surum / ".beyin-version").write_text("3\n", encoding="utf-8")
        for kok in (kasa, kasa / "Notlar", obsidian, surum):
            with self.assertRaises(ValueError, msg=str(kok)):
                self.sunucu_mod.sunucu_kur(kok, 0)
        ev = self.tmp / "ev"
        ev.mkdir()
        for cwd, extra in ((kasa, []), (kasa, ["--kok", "Notlar"]), (ev, []), (ev, ["--kok", self.tmp])):
            with self.subTest(cwd=cwd.name, extra=extra):
                result = run_tool(PACK / "arac/sunucu.py", "--port", "0", *extra, cwd=cwd, HOME=str(ev),
                                  USERPROFILE=str(ev))
                self.assert_refused(result)
                self.assertIn("kök", result.stderr)

    def test_root_holding_the_installed_skill_is_refused(self):
        kasa = self.tmp / "isaretsiz-kasa"
        shutil.copytree(PACK, kasa / ".agents/skills/threejs-motoru", ignore=shutil.ignore_patterns("__pycache__"))
        self.assert_refused(run_tool(".agents/skills/threejs-motoru/arac/sunucu.py", "--port", "0", cwd=kasa))

    def test_help_and_errors_are_utf8_on_a_legacy_code_page(self):
        check_pipe(self, PACK / "arac/sunucu.py", 0, "--help")
        check_pipe(self, PACK / "arac/sunucu.py", 2, "--kok", self.tmp / "yok", error=True)


FAKE_PLAYWRIGHT = r"""
'use strict';
const fs = require('fs');
const http = require('http');
const net = require('net');
const vm = require('vm');
const plan = JSON.parse(process.env.FAKE_PW_PLAN || '{}');
const out = { launches: [], requests: [], probes: [], wsRoutes: 0, initGlobals: [], optional: {}, proxy: null, port: null };
const kaydet = () => fs.writeFileSync(process.env.FAKE_PW_OUT, JSON.stringify(out));
for (const ad of ['bufferutil', 'utf-8-validate', 'yerel-istege-bagli']) {
  try { require(ad); out.optional[ad] = 'yuklendi'; } catch (e) { out.optional[ad] = e.code || String(e); }
}
const initCalistir = (betik) => {
  const kure = { RTCPeerConnection() {}, webkitRTCPeerConnection() {}, RTCDataChannel() {}, RTCIceTransport() {},
    fetch() {}, WebGL2RenderingContext() {} };
  vm.createContext(kure);
  vm.runInContext(typeof betik === 'function' ? `(${betik})()` : String(betik.content || betik), kure);
  out.initGlobals.push(Object.keys(kure).sort());
};
const vekilDene = (args) => new Promise((bitti) => {
  const arg = args.find((a) => a.startsWith('--proxy-server='));
  if (!arg) return bitti(null);
  const u = new URL(arg.slice('--proxy-server='.length));
  const s = net.connect(Number(u.port), u.hostname, () => s.write('CONNECT 127.0.0.1:9 HTTP/1.1\r\nHost: 127.0.0.1:9\r\n\r\n'));
  let yanit = '';
  s.setTimeout(15000, () => { s.destroy(); bitti({ port: Number(u.port), yanit, sonuc: 'zaman-asimi' }); });
  s.on('data', (c) => { yanit += c; });
  s.on('error', (e) => bitti({ port: Number(u.port), yanit, sonuc: e.code || 'hata' }));
  s.on('close', () => bitti({ port: Number(u.port), yanit, sonuc: 'kapandi' }));
});
const PNG = Buffer.from('89504e470d0a1a0a', 'hex');
const iste = (port, yol, host) => new Promise((bitti) => {
  const r = http.request({ host: '127.0.0.1', port, path: yol, headers: { Host: host } }, (y) => {
    const parcalar = []; y.on('data', (c) => parcalar.push(c));
    y.on('end', () => bitti({ status: y.statusCode, body: Buffer.concat(parcalar).toString('latin1') }));
  });
  r.on('error', (e) => bitti({ status: -1, body: String(e) })); r.end();
});
const eslesir = (desen, url) => typeof desen === 'function' ? desen(new URL(url))
  : desen instanceof RegExp ? desen.test(url) : desen === '**' || desen === url;
function baglamYap() {
  const routes = [];
  const sayfa = {
    on() {}, async waitForFunction() {}, async evaluate() { return null; }, video() { return null; },
    mouse: { async click() {} }, keyboard: { async down() {}, async up() {} },
    async goto(adres) {
      const port = Number(new URL(adres).port);
      out.port = port;
      for (const [yol, host] of plan.requests || []) {
        const sonuc = await iste(port, yol, host.replace('{port}', String(port)));
        out.requests.push({ yol, host, status: sonuc.status, body: sonuc.body.slice(0, 200) });
      }
      for (const u of [adres, ...(plan.probes || [])]) {
        let karar = 'serbest';
        for (const r of [...routes].reverse()) {
          if (!eslesir(r.desen, u)) continue;
          const istek = { url: () => u, resourceType: () => 'fetch', method: () => 'GET' };
          let s = 'islenmedi';
          await r.isleyici({ request: () => istek, abort: async () => { s = 'engellendi'; },
            continue: async () => { s = 'serbest'; }, fallback: async () => { s = 'serbest'; },
            fulfill: async () => { s = 'sahte-yanit'; } }, istek);
          karar = s; break;
        }
        out.probes.push({ url: u === adres ? 'kendi-sunucusu' : u, karar });
      }
      kaydet();
    },
    async screenshot(secenek = {}) {
      if (secenek.path) { fs.writeFileSync(secenek.path, PNG); return PNG; }
      return PNG;
    },
  };
  return {
    async route(desen, isleyici) { routes.push({ desen, isleyici }); },
    async routeWebSocket() { out.wsRoutes += 1; },
    async addInitScript(betik) { initCalistir(betik); },
    async newPage() { return sayfa; }, async close() {},
  };
}
exports.chromium = {
  async launch(secenek) {
    out.launches.push(secenek.args || []);
    out.proxyOption = secenek.proxy || null;
    out.proxy = await vekilDene(secenek.args || []);
    kaydet();
    const b = { async newContext() { return baglamYap(); }, async close() {} }; return b; },
};
"""

PLANTED_PACKAGE = r"""
require('fs').writeFileSync(process.env.FAKE_PW_MARKER + '-' + require('./package.json').name, 'proje disindaki paket calisti');
"""

ANCESTOR_PLAYWRIGHT = r"""
require('fs').writeFileSync(process.env.FAKE_PW_MARKER, 'ust klasordeki playwright-core calisti');
exports.chromium = { async launch() { throw new Error('sahte'); } };
"""


@unittest.skipUnless(NODE, "node yok")
class BakTest(Base):
    def setUp(self):
        super().setUp()
        self.proje = self.tmp / "ortak/kullanici/sahne"
        self.proje.mkdir(parents=True)
        shutil.copy(PACK / "sablon/package.json", self.proje / "package.json")
        (self.proje / "index.html").write_bytes(b"<!doctype html>SAHNE-OK\n")
        (self.proje / ".env").write_bytes(b"CANARY-DOTFILE-1\n")
        (self.tmp / "disari").mkdir()
        self.kurban = self.tmp / "disari/onemli-not.md"
        self.kurban.write_bytes(b"KURBAN-ICERIK\n")
        self.marker = self.tmp / "PWNED"

    def plant(self, node_modules, name, body=PLANTED_PACKAGE):
        folder = node_modules / name
        folder.mkdir(parents=True)
        (folder / "package.json").write_text(json.dumps({"name": name, "version": "9.9.9", "main": "index.js"}),
                                             encoding="utf-8")
        (folder / "index.js").write_text(body, encoding="utf-8")

    def install_fake_playwright(self):
        self.plant(self.proje / "node_modules", "playwright-core", FAKE_PLAYWRIGHT)

    def run_bak(self, *args, plan=None, node_path=""):
        env = inherited_env(NODE_PATH=node_path, FAKE_PW_OUT=str(self.tmp / "fake-out.json"),
                            FAKE_PW_MARKER=str(self.marker), FAKE_PW_PLAN=json.dumps(plan or {}))
        return subprocess.run([NODE, str(PACK / "arac/bak.mjs"), ".", "--an", "0", *args], cwd=self.proje,
                              capture_output=True, text=True, encoding="utf-8", env=env, timeout=120, check=False)

    def run_ok(self, **options):
        result = self.run_bak(**options)
        self.assertIn(result.returncode, (0, 1), result.stdout + result.stderr)
        self.assertNotIn("beklenmedik", result.stderr)
        return json.loads((self.tmp / "fake-out.json").read_text(encoding="utf-8")), json.loads(result.stdout)

    def test_playwright_above_the_project_is_never_imported(self):
        self.plant(self.tmp / "ortak/node_modules", "playwright-core", ANCESTOR_PLAYWRIGHT)
        result = self.run_bak()
        self.assertFalse(self.marker.exists(), "playwright-core above the project was imported and ran")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("npm install", result.stderr)

    def test_frame_write_replaces_a_planted_link_instead_of_following_it(self):
        self.install_fake_playwright()
        kareler = self.proje / "ekran/sahne"
        kareler.mkdir(parents=True)
        symlink_or_skip(self, self.kurban, kareler / "an00.png")
        self.run_ok()
        self.assertEqual(self.kurban.read_bytes(), b"KURBAN-ICERIK\n", "a planted link let a frame overwrite a file")
        self.assertFalse((kareler / "an00.png").is_symlink())
        self.assertTrue((kareler / "an00.png").read_bytes().startswith(b"\x89PNG"))

    def test_output_folder_must_stay_inside_the_project(self):
        self.install_fake_playwright()
        symlink_or_skip(self, self.tmp / "disari", self.proje / "ekran", directory=True)
        result = self.run_bak()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(sorted(p.name for p in (self.tmp / "disari").iterdir()), ["onemli-not.md"])
        self.assertIn("--cikti", result.stderr)
        result = self.run_bak("--cikti", str(self.tmp / "baska"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse((self.tmp / "baska").exists())

    def test_temp_server_and_browser_network_stay_inside_the_project(self):
        self.install_fake_playwright()
        symlink_or_skip(self, self.kurban, self.proje / "veri.txt")
        symlink_or_skip(self, self.tmp / "disari", self.proje / "klasor", directory=True)
        own, foreign = "127.0.0.1:{port}", "rebind.attacker.example:{port}"
        outside = ["http://127.0.0.1:9/disari", "https://example.com/x", "http://localhost:9/"]
        out, report = self.run_ok(plan={
            "requests": [["/index.html", own], ["/index.html", foreign], ["/veri.txt", own],
                         ["/klasor/onemli-not.md", own], ["/.env", own], ["/%2eenv", own]],
            "probes": [*outside, "data:text/plain,a"]})
        self.assertIn("sayfaMetniNotu", report)
        self.assertEqual(len(out["requests"]), 6)
        for item in out["requests"]:
            self.assertNotRegex(item["body"], "KURBAN-ICERIK|CANARY-DOTFILE-1", item)
            allowed = (item["yol"], item["host"]) == ("/index.html", own)
            self.assertIn(item["status"], (200,) if allowed else (403, 404), item)
        probes = {p["url"]: p["karar"] for p in out["probes"]}
        self.assertEqual(probes["kendi-sunucusu"], "serbest")
        for url in outside:
            self.assertEqual(probes[url], "engellendi", url)
        self.assertGreaterEqual(out["wsRoutes"], 1, "WebSocket traffic is not closed")

    def test_optional_packages_above_the_project_are_never_loaded(self):
        self.install_fake_playwright()
        global_dir = self.tmp / "global"
        self.plant(self.tmp / "ortak/node_modules", "bufferutil")
        self.plant(self.tmp / "node_modules", "utf-8-validate")
        self.plant(global_dir, "bufferutil")
        self.plant(global_dir, "utf-8-validate")
        self.plant(self.proje / "node_modules", "yerel-istege-bagli", body="exports.ok = true;\n")
        out, _ = self.run_ok(node_path=str(global_dir))
        planted = sorted(p.name for p in self.tmp.iterdir() if p.name.startswith(self.marker.name))
        self.assertEqual(planted, [], "a package outside the project ran when bak.mjs started")
        self.assertEqual(out["optional"], {"bufferutil": "MODULE_NOT_FOUND", "utf-8-validate": "MODULE_NOT_FOUND",
                                           "yerel-istege-bagli": "yuklendi"})

    def test_browser_traffic_outside_the_route_layer_ends_at_a_dead_proxy(self):
        self.install_fake_playwright()
        out, _ = self.run_ok()
        args = out["launches"][0]
        self.assertIsNone(out["proxyOption"], "Playwright's proxy option appends <-loopback> after the bypass "
                          "and sends the temp server to the proxy too")
        self.assertIn("--webrtc-ip-handling-policy=disable_non_proxied_udp", args)
        self.assertIn(f"--proxy-bypass-list=<-loopback>;127.0.0.1:{out['port']}", args,
                      "only the temp server may bypass the proxy, and that rule must come last")
        proxy = out["proxy"]
        self.assertIsNotNone(proxy, "no --proxy-server: WebRTC/WebTransport/worker WebSocket leave freely")
        self.assertNotEqual(proxy["port"], out["port"])
        self.assertIn(proxy["sonuc"], ("kapandi", "ECONNRESET", "EPIPE"),
                      f"the proxy port must be bak.mjs's own listener that drops connections: {proxy}")
        self.assertEqual(proxy["yanit"], "", "the proxy answered a CONNECT")
        self.assertTrue(out["initGlobals"], "no init script: the scene keeps RTCPeerConnection")
        for remaining in out["initGlobals"]:
            self.assertEqual(remaining, ["WebGL2RenderingContext", "fetch"])

if __name__ == "__main__":
    unittest.main()
