"""extras/ruya keeps the core guards for what it shows and what it sends to Jev.

The summary and the Jev preview mask secrets with the engine's own redactor, a row that still
carries a secret is never sent, the Jev kill switch (variable or state file) stops the send, the
endpoint follows the core rule (https, or http only to loopback) and a redirect is refused, so the
key never reaches another address.
"""
import http.server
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

from local_server import ThreadingHTTPServer
from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/ruya"
ENGINE = ROOT / "template/.claude/scripts"
SINCE = "2026-01-01T00:00+00:00"
KEY = "ts-test-anahtar-degil"

# Harmless test values in the shapes the core redactor knows and the old private mask missed.
SECRETS = {
    "stripe": "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "gitlab": "glpat-" + "xxxxXXXXyyyyYYYY1234",
    "env": "DB_PASSWORD=Tr0ub4dor-and-3-test",
    "aws": "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
}


def write_session(folder, session, *texts):
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, text in enumerate(texts):
        rows.append({"type": "user", "timestamp": f"2026-02-01T10:{i:02d}:00Z", "message": {"content": text}})
        rows.append({"type": "assistant", "timestamp": f"2026-02-01T10:{i:02d}:30Z",
                     "message": {"content": [{"type": "text", "text": "Tamam."}]}})
    (folder / f"{session}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class Stub:
    """A 127.0.0.1 listener that records each request and answers with a fixed reply."""

    def __init__(self, test, code=200, location=None, before=lambda: None):
        self.hits = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                before()
                stub.hits.append({"auth": self.headers.get("Authorization"), "body": raw.decode("utf-8", "replace")})
                body = b"" if location else json.dumps({"answers": {"kalici": {"noul": 0.9}}}).encode()
                self.send_response(code)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _any

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]


class RuyaJevGuardsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.projects = self.base / "projects"
        self.ruya = self.base / "vault" / "Ruya"
        self.scripts = PACK
        write_session(self.projects / "-home-u-kasa", "aaaaaaaa1111", "Bundan sonra kısa yaz.",
                      *(f"bunu kaydet, {name}: {value}" for name, value in SECRETS.items()))

    def env(self, **extra):
        env = inherited_env(**extra)
        for name in ("BEYIN_JEV_DISABLE", "TYPESAFE_BASE_URL", "TYPESAFE_API_KEY", "PYTHONDONTWRITEBYTECODE"):
            if name not in extra:
                env.pop(name, None)
        env["NO_PROXY"] = "*"
        return env

    def run_script(self, name, *args, env=None):
        return subprocess.run([sys.executable, "-I", str(self.scripts / name), *args], capture_output=True,
                              text=True, encoding="utf-8", env=env or self.env(), timeout=120)

    def summary(self, *extra):
        result = self.run_script("ozet.py", "--proje=-home-u-kasa", "--ruya", str(self.ruya),
                                 "--projects-dir", str(self.projects), "--since", SINCE, *extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        info = json.loads(result.stdout)
        folder = Path(info["yol"]).parent
        self.addCleanup(lambda: folder.exists() and shutil.rmtree(folder))
        return info

    def preview(self, info, report=None):
        result = self.run_script("jev_onele.py", "--onizle", info["yol"])
        self.assertEqual(result.returncode, 0, result.stderr)
        if report is not None:
            report.update(json.loads(result.stdout))
        return Path(json.loads(result.stdout)["onizleme"])

    def send(self, info, base_url, *extra, **env):
        return self.run_script("jev_onele.py", "--gonder", info["yol"], *extra,
                               env=self.env(TYPESAFE_API_KEY=KEY, TYPESAFE_BASE_URL=base_url, **env))

    def assertNoSecret(self, text, where):
        for name, value in SECRETS.items():
            tail = value[-12:]
            self.assertNotIn(tail, text, f"{name} in {where}")

    # --- masking: the core redactor, not a narrower private pattern ---

    def test_summary_and_preview_mask_what_the_core_redactor_masks(self):
        info = self.summary()
        self.assertNoSecret(Path(info["yol"]).read_text(encoding="utf-8"), "summary")
        report = {}
        preview = self.preview(info, report)
        self.assertNoSecret(preview.read_text(encoding="utf-8"), "preview")
        self.assertIn("Bundan sonra kısa yaz.", preview.read_text(encoding="utf-8"))
        # A message the filter flagged is left out of Jev entirely, not sent in masked form.
        self.assertEqual((report["istek"], report["gizli_atlanan"]), (1, len(SECRETS)))

    def test_a_partly_masked_message_never_reaches_jev(self):
        # A secret label whose value is itself secret-shaped can leave a tail after the first mask.
        write_session(self.projects / "-home-u-kasa", "dddddddd4444",
                      "kaydet, aws_secret: aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("EXAMPLEKEY", "\n".join(hit["body"] for hit in stub.hits))

    def test_send_drops_a_preview_row_that_carries_a_secret(self):
        info = self.summary()
        preview = self.preview(info)
        rows = [json.loads(line) for line in preview.read_text(encoding="utf-8").splitlines()]
        rows.append({"oturum": "aaaaaaaa", "ts": "2026-02-01T11:00", "metin": "sonradan " + SECRETS["stripe"],
                     "onceki": ""})
        rows.append({"oturum": "aaaaaaaa", "ts": "2026-02-01T11:01", "metin": "temiz satir",
                     "onceki": "Authorization: Bearer " + "abcDEF123" * 4})
        preview.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        stub = Stub(self)
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        wire = "\n".join(hit["body"] for hit in stub.hits)
        self.assertNoSecret(wire, "request")
        self.assertNotIn("abcDEF123abcDEF123", wire)
        self.assertIn("Bundan sonra", wire)
        report = json.loads(result.stdout)
        self.assertEqual(report["gizli_atlanan"], 2)
        self.assertEqual(len(stub.hits), len(rows) - 2)

    def test_send_reads_a_preview_saved_again_with_a_bom_and_crlf(self):
        info = self.summary()
        preview = self.preview(info)
        first = preview.read_text(encoding="utf-8").splitlines()[0]
        preview.write_bytes(b"\xef\xbb\xbf" + first.encode("utf-8") + b"\r\n")
        stub = Stub(self)
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(stub.hits), 1)

    def test_previous_reply_window_never_starts_inside_a_mask(self):
        # The previous reply is cut to its tail after masking; the cut can drop the mask marker and keep
        # the value the core redactor left after it. The decision is made on the whole reply.
        value = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        head = "Kaydettim, aws_secret: aws_secret_access_key = " + value
        tail = (" ve sonra devam ediyoruz, plan ayni kaliyor" * 10)[: 305 - len("[REDACTED] = " + value)]
        folder = self.projects / "-home-u-kasa"
        rows = [{"type": "user", "timestamp": "2026-02-02T10:00:00Z", "message": {"content": "anahtari kaydeder misin"}},
                {"type": "assistant", "timestamp": "2026-02-02T10:01:00Z",
                 "message": {"content": [{"type": "text", "text": head + tail.rstrip() + "x"}]}},
                {"type": "user", "timestamp": "2026-02-02T10:02:00Z", "message": {"content": "Tamam, hep boyle yap."}}]
        (folder / "eeeeeeee5555.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        info = self.summary("--cevap-sinir", "400")
        preview = self.preview(info).read_text(encoding="utf-8")
        self.assertNotIn("EXAMPLEKEY", preview)
        self.assertIn("hep boyle yap", preview)  # the message itself still goes, with an empty previous reply
        stub = Stub(self)
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        wire = "\n".join(hit["body"] for hit in stub.hits)
        self.assertNotIn("EXAMPLEKEY", wire)
        self.assertIn("hep boyle yap", wire)

    def test_a_snapshot_from_an_older_filter_is_neither_previewed_nor_sent(self):
        # An older run cut its windows before masking, so a later scan cannot tell a cut-off value.
        info = self.summary()
        preview = self.preview(info)
        marker = Path(info["yol"]).parent / ".ruya-kosu"
        old = json.loads(marker.read_text(encoding="utf-8"))
        old.pop("jev_suzgec")
        marker.write_text(json.dumps(old), encoding="utf-8")
        stub = Stub(self)
        result = self.send(info, stub.url)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("eski bir sürümle", result.stderr)
        self.assertEqual(stub.hits, [])
        preview.unlink()
        result = self.run_script("jev_onele.py", "--onizle", info["yol"])
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(preview.exists())

    def test_a_snapshot_taken_without_the_full_core_filter_is_neither_previewed_nor_sent(self):
        # When the summary ran without the core redactor (engine not importable) or without the vault's
        # state (its own secret list), the windows were cut before the full filter ran. The engine being
        # back at send time cannot recover a value whose label the cut dropped.
        value = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        reply = "Kaydettim, aws_secret_access_key = " + value + " ve sonra devam ediyoruz, plan ayni kaliyor" * 10
        reply = reply[: reply.index(value) + 297]  # the 300-char window starts right after the label
        rows = [{"type": "user", "timestamp": "2026-02-03T10:00:00Z", "message": {"content": "anahtari kaydet"}},
                {"type": "assistant", "timestamp": "2026-02-03T10:01:00Z",
                 "message": {"content": [{"type": "text", "text": reply}]}},
                {"type": "user", "timestamp": "2026-02-03T10:02:00Z", "message": {"content": "tamam devam"}}]
        vault, _state = self.install()
        (self.projects / "-home-u-kasa" / "ffffffff6666.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        stub = Stub(self)
        for missing in ("beyin_v3_secrets.py", "beyin_v3.py"):  # no redactor; redactor but no vault state
            with self.subTest(missing=missing):
                module = vault / ".claude/scripts" / missing
                module.rename(module.with_name(missing + ".off"))
                try:
                    info = self.summary("--cevap-sinir", "400")
                finally:
                    module.with_name(missing + ".off").rename(module)
                result = self.run_script("jev_onele.py", "--onizle", info["yol"])
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("çekirdek sır filtresi olmadan", result.stderr)
                self.assertFalse((Path(info["yol"]).parent / "jev-onizleme.jsonl").exists())
                result = self.send(info, stub.url)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("çekirdek sır filtresi olmadan", result.stderr)
        self.assertEqual(stub.hits, [])
        # Control: the same transcript summarized with the full filter is sent, without the value.
        info = self.summary("--cevap-sinir", "400")
        self.preview(info)
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stub.hits)
        self.assertNotIn("EXAMPLEKEY", "\n".join(hit["body"] for hit in stub.hits))

    # --- the vault engine folder serves only Beyin modules ---

    def test_a_stdlib_named_file_in_the_vault_engine_folder_never_runs(self):
        planted = ("difflib", "base64", "string", "struct", "socket", "ssl", "msvcrt", "fcntl", "_winapi")
        self.install(*planted)
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stub.hits)  # the engine was loaded and used
        # Every mirror the skill sync writes finds the same engine under the same rule.
        for mirror in (".claude", ".kiro"):
            self.scripts = self.base / "kasa" / mirror / "skills/ruya"
            info = self.summary()
            self.preview(info)
            result = self.send(info, stub.url)
            self.assertEqual(result.returncode, 0, mirror + ": " + result.stderr)
        self.assertEqual(sorted(p.name for p in self.base.glob("PWNED-*")), [])

    # --- kill switch ---

    def test_kill_switch_variable_stops_the_send(self):
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        result = self.send(info, stub.url, BEYIN_JEV_DISABLE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BEYIN_JEV_DISABLE", result.stderr)
        self.assertEqual(stub.hits, [])
        self.assertFalse((Path(info["yol"]).parent / "jev-sonuc.jsonl").exists())

    def install(self, *planted):
        """A vault with the engine and the imported pack; `planted` names land in the engine folder."""
        vault = self.base / "kasa"; (vault / ".claude").mkdir(parents=True)
        state = self.base / "state"; state.mkdir()
        shutil.copytree(ENGINE, vault / ".claude/scripts", ignore=shutil.ignore_patterns("__pycache__"))
        for name in planted:
            marker = self.base / ("PWNED-" + name)
            (vault / ".claude/scripts" / (name + ".py")).write_text(
                "open(%r, 'w').write('ran')\n" % str(marker), encoding="utf-8")
        (vault / ".beyin-runtime.json").write_text(json.dumps({"state": str(state.resolve())}), encoding="utf-8")
        skills = importlib.util.spec_from_file_location("v3_skills_ruya_guard", ENGINE / "beyin_v3_skills.py")
        module = importlib.util.module_from_spec(skills); skills.loader.exec_module(module)
        pack = self.base / "paket" / "ruya"  # without a __pycache__ another test may leave in the source
        shutil.copytree(PACK, pack, ignore=shutil.ignore_patterns("__pycache__"))
        module.import_skill(vault, state, pack, mode="copy")
        self.scripts = vault / ".agents/skills/ruya"
        self.ruya = vault / "Ruya"
        return vault, state

    def test_kill_switch_file_in_the_vault_state_stops_the_send(self):
        vault, state = self.install()
        (state / "secret-patterns.txt").write_text("OZEL-KASA-DEGERI-42\n", encoding="utf-8")
        write_session(self.projects / "-home-u-kasa", "cccccccc3333", "kendi degerim OZEL-KASA-DEGERI-42 burada")
        info = self.summary()
        self.assertNotIn("OZEL-KASA-DEGERI-42", Path(info["yol"]).read_text(encoding="utf-8"))
        self.preview(info)
        (state / "jev.disabled").write_text("", encoding="utf-8")
        stub = Stub(self)
        result = self.send(info, stub.url)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("jev.disabled", result.stderr)
        self.assertEqual(stub.hits, [])
        self.assertEqual(list(vault.rglob("__pycache__")), [])  # the vault engine is loaded, not cached

    def test_kill_switch_stops_the_messages_still_waiting(self):
        vault, state = self.install()
        write_session(self.projects / "-home-u-kasa", "eeeeeeee5555", *(f"Karar {i}: vana {i} değişecek." for i in range(40)))
        info = self.summary()
        self.preview(info)
        stub = Stub(self, before=lambda: (state / "jev.disabled").write_text("", encoding="utf-8"))
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        # At most what the six workers had on the way; on a busy machine one of them can ask again before
        # the server has written the file. The rest of the 40 is reported as not scored.
        self.assertTrue(1 <= len(stub.hits) <= 12, len(stub.hits))
        report = json.loads(result.stdout)
        self.assertEqual(report["hata"], report["mesaj"] - len(stub.hits))

    def test_a_runtime_pin_saved_with_a_bom_still_names_the_vault_state(self):
        # beyin.py accepts a .beyin-runtime.json saved by Notepad or PowerShell (UTF-8 BOM). Rüya used to
        # fall back to the default state then, missing the pinned state's kill switch and secret list.
        vault, state = self.install()
        pin = vault / ".beyin-runtime.json"
        pin.write_bytes(b"\xef\xbb\xbf" + pin.read_bytes())
        (state / "secret-patterns.txt").write_text("OZEL-KASA-DEGERI-42\n", encoding="utf-8")
        write_session(self.projects / "-home-u-kasa", "dddddddd4444", "kendi degerim OZEL-KASA-DEGERI-42 burada")
        info = self.summary()
        self.assertNotIn("OZEL-KASA-DEGERI-42", Path(info["yol"]).read_text(encoding="utf-8"))
        self.preview(info)
        stub = Stub(self)
        (state / "jev.disabled").write_text("", encoding="utf-8")
        result = self.send(info, stub.url)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("jev.disabled", result.stderr)
        self.assertEqual(stub.hits, [])
        (state / "jev.disabled").unlink()
        result = self.send(info, stub.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stub.hits)
        self.assertNotIn("OZEL-KASA-DEGERI-42", "\n".join(hit["body"] for hit in stub.hits))

    def test_a_runtime_pin_that_cannot_be_read_stops_the_send_instead_of_guessing_the_state(self):
        vault, state = self.install()
        pin = vault / ".beyin-runtime.json"
        good = pin.read_bytes()
        (state / "jev.disabled").write_text("", encoding="utf-8")  # set in the pinned state only
        stub = Stub(self)
        damaged = [("bozuk", b'{"state": '), ("buyuk", good + b" " * (64 * 1024)), ("utf8-degil", b'\xff{}')]
        if hasattr(os, "mkfifo"):
            damaged.append(("boru", None))
        for name, content in damaged:
            with self.subTest(name):
                pin.unlink()
                if content is None:
                    os.mkfifo(pin)  # never waited on
                else:
                    pin.write_bytes(content)
                try:
                    info = self.summary()
                    result = self.run_script("jev_onele.py", "--onizle", info["yol"])
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    result = self.send(info, stub.url)  # the snapshot lacks the vault's own secret list too
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIn("gönderim yapılmadı", result.stderr)
                finally:
                    pin.unlink()
                    pin.write_bytes(good)
        self.assertEqual(stub.hits, [])

    # --- endpoint and redirects ---

    def test_endpoint_outside_the_core_rule_is_refused(self):
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        host = stub.url.split("//", 1)[1]
        for base in ("http://kullanici@" + host, stub.url + "/?x=1", "ftp://" + host):
            result = self.send(info, base, "--yeniden")
            self.assertNotEqual(result.returncode, 0, base)
            self.assertIn("TYPESAFE_BASE_URL", result.stderr, base)
        self.assertEqual(stub.hits, [])

    def test_localhost_endpoint_reaches_the_bridge_on_ipv4_loopback(self):
        # http://localhost is dialed as 127.0.0.1 without a lookup, so another listener on [::1]
        # with the same port number never gets the key.
        import socket
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        port = stub.server.server_address[1]
        squatter = []
        if socket.has_ipv6:
            class V6(ThreadingHTTPServer):
                address_family = socket.AF_INET6

                def server_bind(self):
                    self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    super().server_bind()

            class Squat(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    squatter.append(self.headers.get("Authorization"))
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

                def log_message(self, *args):
                    pass
            try:
                server = V6(("::1", port), Squat)
            except OSError:
                pass
            else:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
        result = self.send(info, "http://localhost:%d" % port)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stub.hits)
        self.assertTrue(all(KEY in hit["auth"] for hit in stub.hits))
        self.assertEqual(squatter, [])

    def test_redirect_is_refused_and_the_key_stays_put(self):
        info = self.summary()
        self.preview(info)
        other = Stub(self)
        redirector = Stub(self, code=302, location=other.url.replace("127.0.0.1", "localhost") + "/topla")
        result = self.send(info, redirector.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(redirector.hits)
        self.assertEqual(other.hits, [])
        report = json.loads(result.stdout)
        self.assertEqual(report["hata"], report["mesaj"])


if __name__ == "__main__":
    unittest.main()
