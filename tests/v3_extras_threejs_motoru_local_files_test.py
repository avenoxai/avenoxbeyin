"""extras/threejs-motoru: servers stay inside the project, frames never follow links, Playwright only from the project.

sunucu.py and bak.mjs's own temporary server answer only their own Host, refuse listings and dot paths and serve
only files whose real path stays inside the project; sunucu.py refuses a vault or home root. bak.mjs imports
playwright-core, and whatever it requires by bare name (ws's optional bufferutil and utf-8-validate), only from
<project>/node_modules (kontrol.py does not count a copy above the project), writes frames without following a
planted link, keeps the output folder inside the project, and closes the browser's network except for its own
server: route() for page requests, and for what route() cannot see (WebRTC, WebTransport, a worker's WebSocket)
a dead proxy of its own, no unproxied WebRTC UDP and no WebRTC constructors in the scene.

The bak.mjs checks run against a small fake playwright-core inside the test project: it drives bak.mjs's server
over real HTTP, exercises the routes bak.mjs registers, and writes screenshots the way Playwright does (following
links when given a path). No browser, no npm, no network beyond 127.0.0.1.
"""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/threejs-motoru"
NODE = shutil.which("node")


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"threejs_motoru_yerel_{name}", PACK / "arac" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    eski = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # keep the pack free of __pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = eski
    return module


def symlink_or_skip(test, target, link, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as error:  # Windows without the symlink privilege
        test.skipTest(f"symlink kurulamadı: {error}")


def get(port, path, host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.putrequest("GET", path, skip_host=True)
        connection.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        connection.endheaders()
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class SunucuTest(unittest.TestCase):
    def setUp(self):
        self.sunucu_mod = load_tool("sunucu")
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.proje = self.tmp / "proje"
        (self.proje / "alt").mkdir(parents=True)
        (self.proje / "index.html").write_bytes(b"<!doctype html>SAHNE-OK\n")
        (self.proje / "alt/veri.txt").write_bytes(b"ALT-OK\n")
        (self.proje / ".env").write_bytes(b"CANARY-DOTFILE-1\n")
        (self.tmp / "disari").mkdir()
        (self.tmp / "disari/gizli.txt").write_bytes(b"CANARY-OUTSIDE-2\n")

    def serve(self, kok):
        server = self.sunucu_mod.sunucu_kur(kok, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            server.shutdown(); server.server_close(); thread.join(timeout=10)
        self.addCleanup(stop)
        return server.server_address[1]

    def test_own_files_are_served_to_own_host(self):
        port = self.serve(self.proje)
        self.assertEqual(get(port, "/index.html"), (200, b"<!doctype html>SAHNE-OK\n"))
        self.assertEqual(get(port, "/", f"localhost:{port}"), (200, b"<!doctype html>SAHNE-OK\n"))
        self.assertEqual(get(port, "/alt/veri.txt"), (200, b"ALT-OK\n"))

    def test_foreign_host_is_refused(self):
        port = self.serve(self.proje)
        for host in (f"rebind.attacker.example:{port}", "127.0.0.1:1", f"127.0.0.1.attacker.example:{port}", ""):
            status, body = get(port, "/index.html", host)
            self.assertEqual(status, 403, host)
            self.assertNotIn(b"SAHNE-OK", body, host)

    def test_no_listing_no_dotfiles_no_links_out(self):
        port = self.serve(self.proje)
        symlink_or_skip(self, self.tmp / "disari/gizli.txt", self.proje / "baglanti.txt")
        symlink_or_skip(self, self.tmp / "disari", self.proje / "klasor", directory=True)
        for path in ("/alt/", "/alt", "/.env", "/%2eenv", "/alt/../.env", "/baglanti.txt", "/klasor/gizli.txt",
                     "/klasor/"):
            status, body = get(port, path)
            self.assertIn(status, (301, 404), path)
            for canary in (b"CANARY-DOTFILE-1", b"CANARY-OUTSIDE-2", b"veri.txt"):
                self.assertNotIn(canary, body, path)
        self.assertEqual(get(port, "/alt/")[0], 404)

    def test_junction_to_dotdir_is_refused(self):
        if os.name != "nt":
            self.skipTest("Windows junction testi")
        gizli = self.proje / ".git"
        gizli.mkdir()
        (gizli / "config").write_bytes(b"CANARY-DOTDIR-JUNCTION\n")
        bag = self.proje / "assets"
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(bag), str(gizli)],
                                capture_output=True, text=True, check=False)
        if result.returncode != 0:
            self.skipTest(f"junction kurulamadı: {result.stdout} {result.stderr}")
        port = self.serve(self.proje)
        for path in ("/.git/config", "/assets/config", "/assets/"):
            status, body = get(port, path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"CANARY-DOTDIR-JUNCTION", body, path)

    def test_symlink_to_dotfile_or_dotdir_is_refused(self):
        gizli = self.proje / ".git"
        gizli.mkdir()
        (gizli / "config").write_bytes(b"CANARY-DOTDIR-SYMLINK\n")
        symlink_or_skip(self, self.proje / ".env", self.proje / "env-link.txt")
        symlink_or_skip(self, gizli, self.proje / "git-link", directory=True)
        port = self.serve(self.proje)
        for path in ("/env-link.txt", "/git-link/config", "/git-link/"):
            status, body = get(port, path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"CANARY-DOTFILE-1", body, path)
            self.assertNotIn(b"CANARY-DOTDIR-SYMLINK", body, path)

    def test_vault_and_home_roots_are_refused(self):
        kasa = self.tmp / "kasa"
        (kasa / "Notlar").mkdir(parents=True)
        (kasa / ".beyin-preferences.json").write_text("{}", encoding="utf-8")
        obsidian = self.tmp / "obsidian-kasa"
        (obsidian / ".obsidian").mkdir(parents=True)
        surum = self.tmp / "surum-kasa"
        surum.mkdir()
        (surum / ".beyin-version").write_text("3\n", encoding="utf-8")
        for kok in (kasa, kasa / "Notlar", obsidian, surum):
            with self.assertRaises(ValueError, msg=str(kok)):
                self.sunucu_mod.sunucu_kur(kok, 0)
        ev = self.tmp / "ev"
        ev.mkdir()
        env = inherited_env(HOME=str(ev), USERPROFILE=str(ev), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        cases = ((kasa, []), (kasa, ["--kok", "Notlar"]), (ev, []), (ev, ["--kok", str(self.tmp)]))
        for cwd, extra in cases:
            result = subprocess.run([sys.executable, str(PACK / "arac/sunucu.py"), "--port", "0", *extra], cwd=cwd,
                                    capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=False)
            self.assertEqual(result.returncode, 2, (cwd, extra, result.stdout, result.stderr))
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("http://127.0.0.1", result.stdout)
            self.assertIn("kök", result.stderr)

    def test_root_holding_the_installed_skill_is_refused(self):
        # A vault without any marker file: the skill is installed in it and run by its relative path.
        kasa = self.tmp / "isaretsiz-kasa"
        (kasa / "Notlar").mkdir(parents=True)
        (kasa / "Notlar/gizli.md").write_text("---\nvisibility: private\n---\nCANARY\n", encoding="utf-8")
        skill = kasa / ".agents/skills/threejs-motoru"
        shutil.copytree(PACK, skill, ignore=shutil.ignore_patterns("__pycache__"))
        env = inherited_env(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([sys.executable, ".agents/skills/threejs-motoru/arac/sunucu.py", "--port", "0"],
                                cwd=kasa, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
                                check=False)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("http://127.0.0.1", result.stdout)


class KontrolTest(unittest.TestCase):
    def test_copy_above_the_project_is_not_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            ortak = Path(tmp).resolve()
            proje = ortak / "kullanici/sahne"
            proje.mkdir(parents=True)
            for name in ("three", "playwright-core"):
                folder = ortak / "node_modules" / name
                folder.mkdir(parents=True)
                (folder / "package.json").write_text(json.dumps({"name": name, "version": "9.9.9"}), encoding="utf-8")
            nodepath = ortak / "global"
            (nodepath / "playwright-core").mkdir(parents=True)
            (nodepath / "playwright-core/package.json").write_text('{"version": "8.8.8"}', encoding="utf-8")
            env = inherited_env(PATH="", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", NODE_PATH=str(nodepath))
            result = subprocess.run([sys.executable, str(PACK / "arac/kontrol.py"), "--proje", str(proje), "--json"],
                                    capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=False)
            self.assertNotIn("Traceback", result.stderr)
            checks = {item["ad"]: item for item in json.loads(result.stdout)["kontroller"]}
            for name in ("three", "playwright-core"):
                self.assertNotEqual(checks[name]["durum"], "tamam", checks[name])
                self.assertIn("npm install", checks[name]["ipucu"], name)
                self.assertIn(str(ortak / "node_modules" / name), checks[name]["ayrinti"], name)


FAKE_PLAYWRIGHT = r"""
'use strict';
const fs = require('fs');
const http = require('http');
const net = require('net');
const vm = require('vm');
const plan = JSON.parse(process.env.FAKE_PW_PLAN || '{}');
const out = { launches: [], requests: [], probes: [], wsRoutes: 0, initGlobals: [], optional: {}, proxy: null, port: null };
const kaydet = () => fs.writeFileSync(process.env.FAKE_PW_OUT, JSON.stringify(out));
// Optional requires the way playwright-core's bundled ws makes them. The WS_NO_* switches are ignored on
// purpose: what is tested is that a bare name never resolves outside the project's node_modules.
for (const ad of ['bufferutil', 'utf-8-validate', 'yerel-istege-bagli']) {
  try { require(ad); out.optional[ad] = 'yuklendi'; } catch (e) { out.optional[ad] = e.code || String(e); }
}
// Run an init script against a stand-in global and keep the names it leaves behind.
const initCalistir = (betik) => {
  const kure = { RTCPeerConnection() {}, webkitRTCPeerConnection() {}, RTCDataChannel() {}, RTCIceTransport() {},
    fetch() {}, WebGL2RenderingContext() {} };
  vm.createContext(kure);
  vm.runInContext(typeof betik === 'function' ? `(${betik})()` : String(betik.content || betik), kure);
  out.initGlobals.push(Object.keys(kure).sort());
};
// Connect to the --proxy-server port and send a CONNECT: a dead proxy closes without answering.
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
      if (secenek.path) { fs.writeFileSync(secenek.path, PNG); return PNG; }  // Playwright follows links here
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
class BakTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.proje = self.tmp / "ortak/kullanici/sahne"
        self.proje.mkdir(parents=True)
        shutil.copy(PACK / "sablon/package.json", self.proje / "package.json")
        (self.proje / "index.html").write_bytes(b"<!doctype html>SAHNE-OK\n")
        (self.proje / ".env").write_bytes(b"CANARY-DOTFILE-1\n")
        (self.tmp / "disari").mkdir()
        self.kurban = self.tmp / "disari/onemli-not.md"
        self.kurban.write_bytes(b"KURBAN-ICERIK\n")
        self.out = self.tmp / "fake-out.json"
        self.marker = self.tmp / "PWNED"

    def fake_playwright(self, where):
        folder = where / "node_modules/playwright-core"
        folder.mkdir(parents=True)
        (folder / "package.json").write_text('{"name": "playwright-core", "version": "0.0.0-test", "main": "index.js"}',
                                             encoding="utf-8")
        return folder

    def plant(self, node_modules, name, body=PLANTED_PACKAGE):
        folder = node_modules / name
        folder.mkdir(parents=True)
        (folder / "package.json").write_text(json.dumps({"name": name, "version": "9.9.9", "main": "index.js"}),
                                             encoding="utf-8")
        (folder / "index.js").write_text(body, encoding="utf-8")

    def run_bak(self, *args, plan=None, node_path=""):
        env = inherited_env(NODE_PATH=node_path, FAKE_PW_OUT=str(self.out), FAKE_PW_MARKER=str(self.marker),
                            FAKE_PW_PLAN=json.dumps(plan or {}))
        return subprocess.run([NODE, str(PACK / "arac/bak.mjs"), ".", "--an", "0", *args], cwd=self.proje,
                              capture_output=True, text=True, encoding="utf-8", env=env, timeout=120, check=False)

    def test_playwright_above_the_project_is_never_imported(self):
        (self.fake_playwright(self.tmp / "ortak") / "index.js").write_text(ANCESTOR_PLAYWRIGHT, encoding="utf-8")
        result = self.run_bak()
        self.assertFalse(self.marker.exists(), "playwright-core above the project was imported and ran")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("npm install", result.stderr)

    def test_frame_write_replaces_a_planted_link_instead_of_following_it(self):
        (self.fake_playwright(self.proje) / "index.js").write_text(FAKE_PLAYWRIGHT, encoding="utf-8")
        kareler = self.proje / "ekran/sahne"
        kareler.mkdir(parents=True)
        symlink_or_skip(self, self.kurban, kareler / "an00.png")
        result = self.run_bak()
        self.assertEqual(self.kurban.read_bytes(), b"KURBAN-ICERIK\n", "a planted link let a frame overwrite a file")
        self.assertIn(result.returncode, (0, 1), result.stdout + result.stderr)
        self.assertFalse((kareler / "an00.png").is_symlink())
        self.assertTrue((kareler / "an00.png").read_bytes().startswith(b"\x89PNG"))

    def test_output_folder_must_stay_inside_the_project(self):
        (self.fake_playwright(self.proje) / "index.js").write_text(FAKE_PLAYWRIGHT, encoding="utf-8")
        symlink_or_skip(self, self.tmp / "disari", self.proje / "ekran", directory=True)
        result = self.run_bak()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(sorted(p.name for p in (self.tmp / "disari").iterdir()), ["onemli-not.md"])
        self.assertIn("--cikti", result.stderr)
        result = self.run_bak("--cikti", str(self.tmp / "baska"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse((self.tmp / "baska").exists())

    def test_temp_server_and_browser_network_stay_inside_the_project(self):
        (self.fake_playwright(self.proje) / "index.js").write_text(FAKE_PLAYWRIGHT, encoding="utf-8")
        symlink_or_skip(self, self.kurban, self.proje / "veri.txt")
        symlink_or_skip(self, self.tmp / "disari", self.proje / "klasor", directory=True)
        plan = {
            "requests": [["/index.html", "127.0.0.1:{port}"], ["/index.html", "rebind.attacker.example:{port}"],
                         ["/veri.txt", "127.0.0.1:{port}"], ["/klasor/onemli-not.md", "127.0.0.1:{port}"],
                         ["/.env", "127.0.0.1:{port}"], ["/%2eenv", "127.0.0.1:{port}"]],
            "probes": ["http://127.0.0.1:9/disari", "https://example.com/x", "http://localhost:9/", "data:text/plain,a"],
        }
        result = self.run_bak(plan=plan)
        self.assertNotIn("beklenmedik", result.stderr)
        out = json.loads(self.out.read_text(encoding="utf-8"))
        statuses = {(r["yol"], r["host"]): r for r in out["requests"]}
        self.assertEqual(statuses[("/index.html", "127.0.0.1:{port}")]["status"], 200)
        for key, item in statuses.items():
            self.assertNotIn("KURBAN-ICERIK", item["body"], key)
            self.assertNotIn("CANARY-DOTFILE-1", item["body"], key)
            if key != ("/index.html", "127.0.0.1:{port}"):
                self.assertIn(item["status"], (403, 404), key)
        probes = {p["url"]: p["karar"] for p in out["probes"]}
        self.assertEqual(probes["kendi-sunucusu"], "serbest")
        for url in ("http://127.0.0.1:9/disari", "https://example.com/x", "http://localhost:9/"):
            self.assertEqual(probes[url], "engellendi", url)
        self.assertGreaterEqual(out["wsRoutes"], 1, "WebSocket traffic is not closed")
        report = json.loads(result.stdout)
        self.assertIn("sayfaMetniNotu", report)

    def test_optional_packages_above_the_project_are_never_loaded(self):
        # The project's own playwright-core is accepted, but what it requires by bare name (ws's bufferutil and
        # utf-8-validate) must not come from an ancestor node_modules or NODE_PATH either.
        (self.fake_playwright(self.proje) / "index.js").write_text(FAKE_PLAYWRIGHT, encoding="utf-8")
        global_dir = self.tmp / "global"
        self.plant(self.tmp / "ortak/node_modules", "bufferutil")
        self.plant(self.tmp / "node_modules", "utf-8-validate")
        self.plant(global_dir, "bufferutil")
        self.plant(global_dir, "utf-8-validate")
        self.plant(self.proje / "node_modules", "yerel-istege-bagli", body="exports.ok = true;\n")
        result = self.run_bak(node_path=str(global_dir))
        planted = sorted(p.name for p in self.tmp.iterdir() if p.name.startswith(self.marker.name))
        self.assertEqual(planted, [], "a package outside the project ran when bak.mjs started")
        self.assertIn(result.returncode, (0, 1), result.stdout + result.stderr)
        optional = json.loads(self.out.read_text(encoding="utf-8"))["optional"]
        self.assertEqual(optional["bufferutil"], "MODULE_NOT_FOUND")
        self.assertEqual(optional["utf-8-validate"], "MODULE_NOT_FOUND")
        self.assertEqual(optional["yerel-istege-bagli"], "yuklendi", "the project's own packages must still load")

    def test_browser_traffic_outside_the_route_layer_ends_at_a_dead_proxy(self):
        # route() does not see WebRTC, WebTransport or a worker's WebSocket. Every connection except the temp
        # server must go to bak.mjs's own proxy, which drops it; WebRTC may not send unproxied UDP; and the
        # scene's frames lose the WebRTC constructors.
        (self.fake_playwright(self.proje) / "index.js").write_text(FAKE_PLAYWRIGHT, encoding="utf-8")
        result = self.run_bak()
        self.assertIn(result.returncode, (0, 1), result.stdout + result.stderr)
        out = json.loads(self.out.read_text(encoding="utf-8"))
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
