"""extras/threejs-motoru: optional three.js scene pack. Servers stay inside the project, frames never follow links,
Playwright comes only from the project.

sunucu.py and bak.mjs's own temporary server answer only their own Host, refuse listings and dot paths and serve
only files whose real path stays inside the project; sunucu.py refuses a vault or home root. bak.mjs imports
playwright-core, and whatever it requires by bare name (ws's optional bufferutil and utf-8-validate), only from
<project>/node_modules (kontrol.py does not count a copy above the project), writes frames without following a
planted link, keeps the output folder inside the project, and closes the browser's network except for its own
server: route() for page requests, and for what route() cannot see (WebRTC, WebTransport, a worker's WebSocket)
a dead proxy of its own, no unproxied WebRTC UDP and no WebRTC constructors in the scene.

The bak.mjs checks run against a small fake playwright-core inside the test project: it drives bak.mjs's server
over real HTTP, exercises the routes bak.mjs registers, and writes screenshots the way Playwright does (following
links when given a path). No browser, no npm, no network beyond 127.0.0.1; these checks skip without node.
"""
import http.client
import importlib.util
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

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/threejs-motoru"
FILES = ("README.md", "SKILL.md", "TAKTIKLER.md", "KAHRAMAN.md", "TOPLULUK.md",
         "arac/kontrol.py", "arac/sunucu.py", "arac/bak.mjs",
         "sablon/index.html", "sablon/motor.js", "sablon/KURALLAR.md", "sablon/NOTLAR.md", "sablon/package.json")
TEXT_SUFFIXES = (".md", ".py", ".mjs", ".js", ".html", ".json")
NODE = shutil.which("node")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    eski = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # keep the pack free of __pycache__
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = eski
    return module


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


def get(port, path, host=None):
    """Status, headers and body of one request that is sent exactly as written."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.putrequest("GET", path, skip_host=True)
        connection.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        connection.endheaders()
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class PackTest(Base):
    def test_pack_imports_into_shared_and_client_roots(self):
        skills = load_module("v3_skills_threejs_motoru", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
        vault, state = self.tmp / "vault", self.tmp / "state"
        vault.mkdir()
        state.mkdir()
        result = skills.import_skill(vault, state, PACK, mode="copy")
        self.assertEqual(result["conflicts"], [])
        for side in (".agents", ".claude"):
            root = vault / side / "skills/threejs-motoru"
            for name in FILES:
                self.assertEqual((root / name).read_bytes(), (PACK / name).read_bytes(), f"{side}/{name}")
            self.assertFalse(list(root.rglob("__pycache__")), side)

    def test_no_brand_private_path_dash_or_circumflex_and_no_dead_link(self):
        forbidden = re.compile(r"avenox(?!beyin)|limon|taha|/Users/|\u2014|\u2013|\u00e2|\u00c2", re.I)
        files = [p for p in PACK.rglob("*") if p.is_file() and p.suffix in TEXT_SUFFIXES]
        self.assertGreaterEqual(len(files), len(FILES))
        for path in files:
            text = path.read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), 1):
                self.assertIsNone(forbidden.search(line), f"{path.name}:{number}: {line}")
            prose = re.sub(r"```.*?```", "", text, flags=re.S) if path.suffix == ".md" else ""  # code is not a link
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", prose):
                self.assertTrue((path.parent / target).exists(), f"{path.name}: {target}")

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

    def test_template_and_frame_tool_share_the_same_names(self):
        # Neither file runs here with the other: the scene needs a browser.
        motor = (PACK / "sablon/motor.js").read_text(encoding="utf-8")
        for key in ("'t'", "'demo'", "'nopost'", "'masa'", "'aci'", "'yakin'", "window.__motor", "hazir"):
            self.assertIn(key, motor)
        self.assertIn("window.__motor", (PACK / "arac/bak.mjs").read_text(encoding="utf-8"))

    def test_notes_template_starts_blank_and_the_package_names_what_the_tools_need(self):
        for line in (PACK / "sablon/NOTLAR.md").read_text(encoding="utf-8").splitlines():
            self.assertNotRegex(line, r"\d{4}-\d{2}-\d{2}|\b\d{1,2} (Ocak|Şubat|Mart|Nisan|Mayıs|Haziran|Temmuz|"
                                      r"Ağustos|Eylül|Ekim|Kasım|Aralık) \d{4}", line)
        package = json.loads((PACK / "sablon/package.json").read_text(encoding="utf-8"))
        self.assertEqual((package["private"], package["type"]), (True, "module"))
        self.assertEqual(set(package["dependencies"]), {"three", "playwright-core"})


class KontrolTest(Base):
    def kontrol(self, project, *args, **env):
        return run_tool(PACK / "arac/kontrol.py", "--proje", project, *args, **{"PATH": "", **env})

    def report(self, project, **env):
        """The parsed --json report; node and npm are always missing from the empty PATH."""
        result = self.kontrol(project, "--json", **env)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["ozet"]["ok"])
        return {item["ad"]: item for item in report["kontroller"]}, report["ozet"]["eksik"]

    def package(self, node_modules, name, version, encoding="utf-8"):
        folder = node_modules / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "package.json").write_text(json.dumps({"name": name, "version": version}), encoding=encoding)

    def test_reports_are_utf8_turkish_and_name_what_is_missing(self):
        # A Windows pipe opens with the local code page, which may lack Turkish letters.
        local = {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
        result = self.kontrol(self.tmp, **local)
        self.assertEqual((result.returncode, result.stderr), (1, ""))
        for part in ("ön kontrolü", "Eksik zorunlu parça", "node", "npm install three playwright-core"):
            self.assertIn(part, result.stdout)
        self.assertEqual(self.report(self.tmp, **local)[0]["node"]["durum"], "yok")
        result = self.kontrol(self.tmp, "--help", **local)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ön kontrolü", result.stdout)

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
        for data, reason in ((b"", "boş"), (b'{"version":\n"gizli-metin', "geçerli JSON değil (satır 2)"),
                             ('{"version": "gizli-metin ş"}'.encode("cp1254"), "UTF-8 değil"),
                             (b'{"a":' * 60000 + b"1" + b"}" * 60000, "çok derin"), (None, "klasör")):
            with self.subTest(reason):
                if data is None:
                    target.unlink()
                    target.mkdir()
                else:
                    target.write_bytes(data)
                check = self.report(self.tmp)[0]["three"]
                self.assertNotIn("gizli-metin", json.dumps(check))
                self.assertEqual(check["durum"], "yok")
                self.assertIn(f"{target} ", check["ayrinti"])
                self.assertIn(reason, check["ayrinti"])
                self.assertIn("yeniden kur", check["ipucu"])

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
        server = self.sunucu_mod.sunucu_kur(self.proje, 0)  # port 0: the OS picks a free port
        # shutdown() waits for the end of a poll interval; the default is half a second.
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
        # A vault without any marker file: the skill is installed in it and run by its relative path.
        kasa = self.tmp / "isaretsiz-kasa"
        shutil.copytree(PACK, kasa / ".agents/skills/threejs-motoru", ignore=shutil.ignore_patterns("__pycache__"))
        self.assert_refused(run_tool(".agents/skills/threejs-motoru/arac/sunucu.py", "--port", "0", cwd=kasa))

    def test_help_and_errors_are_utf8_on_a_legacy_code_page(self):
        local = {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
        result = run_tool(PACK / "arac/sunucu.py", "--help", **local)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sessiz statik sunucu (yalnız", " ".join(result.stdout.split()))
        result = run_tool(PACK / "arac/sunucu.py", "--kok", self.tmp / "yok", **local)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Klasör yok", result.stderr)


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
        """What the fake browser saw, and the report bak.mjs printed."""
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
        # The project's own playwright-core is accepted, but what it requires by bare name (ws's bufferutil and
        # utf-8-validate) must not come from an ancestor node_modules or NODE_PATH either.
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
        # route() does not see WebRTC, WebTransport or a worker's WebSocket. Every connection except the temp
        # server must go to bak.mjs's own proxy, which drops it; WebRTC may not send unproxied UDP; and the
        # scene's frames lose the WebRTC constructors.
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
