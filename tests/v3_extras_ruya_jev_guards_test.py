import http.server
import json
import os
from pathlib import Path
import socket
import threading
import unittest

from local_server import ThreadingHTTPServer

from v3_extras_ruya_test import RuyaCase, write_session, write_rows, row, KASA

KEY = "ts-test-anahtar-degil"
AWS_VALUE = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"

# Harmless test values in the shapes the core redactor knows and the old private mask missed.
SECRETS = {
    "stripe": "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc",
    "gitlab": "glpat-" + "xxxxXXXXyyyyYYYY1234",
    "env": "DB_PASSWORD=Tr0ub4dor-and-3-test",
    "aws": "aws_secret_access_key = " + AWS_VALUE,
}

class Stub:
    """A 127.0.0.1 listener that records each request and answers with a fixed reply."""

    def __init__(self, test, code=200, location=None, before=lambda: None, ipv6_port=None):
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

        if ipv6_port:
            class V6(ThreadingHTTPServer):
                address_family = socket.AF_INET6

                def server_bind(self):
                    self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    super().server_bind()
            self.server = V6(("::1", ipv6_port), Handler)
        else:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def wire(self):
        return "\n".join(hit["body"] for hit in self.hits)

class RuyaJevGuardsTest(RuyaCase):
    def setUp(self):
        super().setUp()
        write_session(self.projects / KASA, "aaaaaaaa2222",
                      *(f"bunu kaydet, {name}: {value}" for name, value in SECRETS.items()))

    def send(self, info, base_url, *extra, ok=True, process=False, **env):
        return self.run_script("jev_onele.py", "--gonder", info["yol"], *extra, ok=ok, process=process,
                               env=self.env(TYPESAFE_API_KEY=KEY, TYPESAFE_BASE_URL=base_url, **env))

    def not_sent(self, info, stub, reason, *extra, **options):
        result = self.send(info, stub.url, *extra, ok=False, **options)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stderr)
        self.assertEqual(stub.hits, [])

    def assertNoSecret(self, text, where):
        for name, value in SECRETS.items():
            self.assertNotIn(value[-12:], text, f"{name} in {where}")

    def test_summary_and_preview_mask_what_the_core_redactor_masks(self):
        info = self.summary()
        self.assertNoSecret(Path(info["yol"]).read_text(encoding="utf-8"), "summary")
        report, rows = self.preview(info)
        self.assertNoSecret(json.dumps(rows), "preview")
        self.assertEqual([r["metin"] for r in rows], ["Bundan sonra kısa yaz."])
        self.assertEqual(Path(report["onizleme"]).parent, Path(info["yol"]).parent)
        self.assertEqual((report["istek"], report["gizli_atlanan"]), (1, len(SECRETS)))

    def test_a_partly_masked_message_never_reaches_jev(self):
        # A secret label whose value is itself secret-shaped can leave a tail after the first mask.
        write_session(self.projects / KASA, "dddddddd4444", "kaydet, aws_secret: " + SECRETS["aws"])
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        self.send(info, stub.url)
        self.assertNotIn("EXAMPLEKEY", stub.wire())

    def test_send_uses_only_the_preview_the_user_left(self):
        info = self.summary()
        preview = Path(self.preview(info)[0]["onizleme"])
        first = json.loads(preview.read_text(encoding="utf-8"))
        stub = Stub(self)
        preview.write_text("", encoding="utf-8")  # the user removes the only row
        self.send(info, stub.url)
        self.assertEqual(stub.hits, [])
        # Saved again by a Windows editor, and with a secret typed into two new rows.
        rows = [dict(first, metin="ONAYLI METIN"), dict(first, metin="sonradan " + SECRETS["stripe"]),
                dict(first, metin="temiz satir", onceki="Authorization: Bearer " + "abcDEF123" * 4)]
        preview.write_bytes(b"\xef\xbb\xbf" + "".join(json.dumps(r) + "\r\n" for r in rows).encode("utf-8"))
        report = json.loads(self.send(info, stub.url, "--yeniden").stdout)
        self.assertEqual([json.loads(hit["body"])["state"] for hit in stub.hits],
                         [{"previous_assistant_reply": "", "user_message": "ONAYLI METIN"}])
        self.assertEqual(report["gizli_atlanan"], 2)
        self.assertEqual(sorted(self.close(info)["silinen"]),
                         sorted(["ruya-ozet.md", "jev-onizleme.jsonl", "jev-sonuc.jsonl", ".ruya-kosu"]))

    def test_previous_reply_window_never_starts_inside_a_mask(self):
        # The previous reply is cut to its tail after masking; the cut can drop the mask marker and keep
        # the value the core redactor left after it. The decision is made on the whole reply.
        tail = (" ve sonra devam ediyoruz, plan ayni kaliyor" * 10)[: 305 - len("[REDACTED] = " + AWS_VALUE)]
        reply = "Kaydettim, aws_secret: " + SECRETS["aws"] + tail.rstrip() + "x"
        write_rows(self.projects / KASA, "eeeeeeee5555", [
            row("user", "2026-02-02T10:00:00Z", "anahtari kaydeder misin"),
            row("assistant", "2026-02-02T10:01:00Z", reply),
            row("user", "2026-02-02T10:02:00Z", "Tamam, hep boyle yap.")])
        info = self.summary("--cevap-sinir", "400")
        shown = json.dumps(self.preview(info)[1])
        stub = Stub(self)
        self.send(info, stub.url)
        for text in (shown, stub.wire()):
            self.assertNotIn("EXAMPLEKEY", text)
            self.assertIn("hep boyle yap", text)  # the message itself still goes, with an empty previous reply

    def test_a_snapshot_from_an_older_filter_is_neither_previewed_nor_sent(self):
        # An older run cut its windows before masking, so a later scan cannot tell a cut-off value.
        info = self.summary()
        preview = Path(self.preview(info)[0]["onizleme"])
        marker = Path(info["yol"]).parent / ".ruya-kosu"
        old = json.loads(marker.read_text(encoding="utf-8"))
        old.pop("jev_suzgec")
        marker.write_text(json.dumps(old), encoding="utf-8")
        self.not_sent(info, Stub(self), "eski bir sürümle")
        preview.unlink()
        self.assertNotEqual(self.run_script("jev_onele.py", "--onizle", info["yol"], ok=False).returncode, 0)
        self.assertFalse(preview.exists())

    def test_a_snapshot_taken_without_the_full_core_filter_is_neither_previewed_nor_sent(self):
        # When the summary ran without the core redactor (engine not importable) or without the vault's
        # state (its own secret list), the windows were cut before the full filter ran. The engine being
        # back at send time cannot recover a value whose label the cut dropped.
        reply = "Kaydettim, " + SECRETS["aws"] + " ve sonra devam ediyoruz, plan ayni kaliyor" * 10
        reply = reply[: reply.index(AWS_VALUE) + 297]  # the 300-char window starts right after the label
        write_rows(self.projects / KASA, "ffffffff6666", [
            row("user", "2026-02-03T10:00:00Z", "anahtari kaydet"), row("assistant", "2026-02-03T10:01:00Z", reply),
            row("user", "2026-02-03T10:02:00Z", "tamam devam")])
        vault, _state = self.install()
        stub = Stub(self)
        for missing in ("beyin_v3_secrets.py", "beyin_v3.py"):  # no redactor; redactor but no vault state
            with self.subTest(missing=missing):
                module = vault / ".claude/scripts" / missing
                module.rename(module.with_name(missing + ".off"))
                try:
                    info = self.summary("--cevap-sinir", "400")
                finally:
                    module.with_name(missing + ".off").rename(module)
                self.assertIn("çekirdek sır filtresi olmadan", self.refused("jev_onele.py", "--onizle", info["yol"]))
                self.assertFalse((Path(info["yol"]).parent / "jev-onizleme.jsonl").exists())
                self.not_sent(info, stub, "çekirdek sır filtresi olmadan")
        info = self.summary("--cevap-sinir", "400")
        self.preview(info)
        self.send(info, stub.url)
        self.assertTrue(stub.hits)
        self.assertNotIn("EXAMPLEKEY", stub.wire())

    def test_preview_honours_a_secret_added_after_the_summary(self):
        _, state = self.install()
        info = self.summary()
        (state / "secret-patterns.txt").write_text("Bundan sonra kısa", encoding="utf-8")
        self.assertEqual(self.preview(info)[1], [])

    def test_a_stdlib_named_file_in_the_vault_engine_folder_never_runs(self):
        vault, _state = self.install(
            "difflib", "base64", "string", "struct", "socket", "ssl", "msvcrt", "fcntl", "_winapi")
        stub = Stub(self)
        # Every mirror the skill sync writes finds the same engine under the same rule.
        for mirror in (".agents", ".claude", ".kiro"):
            with self.subTest(mirror=mirror):
                self.scripts = vault / mirror / "skills/ruya"
                info = self.summary(process=True)
                self.preview(info, process=True)
                stub.hits.clear()
                self.send(info, stub.url, process=True)
                self.assertTrue(stub.hits)  # the engine was loaded and used
        self.assertEqual(sorted(p.name for p in self.base.glob("PWNED-*")), [])

    def test_kill_switch_variable_stops_the_send(self):
        info = self.summary()
        self.preview(info)
        self.not_sent(info, Stub(self), "BEYIN_JEV_DISABLE", BEYIN_JEV_DISABLE="1")
        self.assertFalse((Path(info["yol"]).parent / "jev-sonuc.jsonl").exists())

    def test_kill_switch_file_and_secret_list_of_the_pinned_state_are_used(self):
        vault, state = self.install()
        (state / "secret-patterns.txt").write_text("OZEL-KASA-DEGERI-42\n", encoding="utf-8")
        write_session(self.projects / KASA, "cccccccc3333", "kendi degerim OZEL-KASA-DEGERI-42 burada")
        pin, disabled = vault / ".beyin-runtime.json", state / "jev.disabled"
        for bom in (False, True):  # Notepad and PowerShell save the pin with a BOM, which beyin.py accepts
            with self.subTest(bom=bom):
                stub, real = Stub(self), {"process": not bom}
                if bom:
                    pin.write_bytes(b"\xef\xbb\xbf" + pin.read_bytes())
                info = self.summary(**real)
                self.assertNotIn("OZEL-KASA-DEGERI-42", Path(info["yol"]).read_text(encoding="utf-8"))
                self.preview(info, **real)
                disabled.write_text("", encoding="utf-8")
                self.not_sent(info, stub, "jev.disabled", **real)
                disabled.unlink()
                self.send(info, stub.url, **real)
                self.assertTrue(stub.hits)
                self.assertNotIn("OZEL-KASA-DEGERI-42", stub.wire())
                self.assertEqual(list(vault.rglob("__pycache__")), [])  # the vault engine is loaded, not cached

    def test_kill_switch_stops_the_messages_still_waiting(self):
        _vault, state = self.install()
        write_session(self.projects / KASA, "eeeeeeee5555", *(f"Karar {i}: vana {i} değişecek." for i in range(40)))
        info = self.summary()
        self.preview(info)
        stub = Stub(self, before=lambda: (state / "jev.disabled").write_text("", encoding="utf-8"))
        report = json.loads(self.send(info, stub.url).stdout)
        # A worker can ask again while the first request is still writing the switch.
        self.assertTrue(1 <= len(stub.hits) <= 12, len(stub.hits))
        self.assertEqual(report["hata"], report["mesaj"] - len(stub.hits))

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
                info = self.summary()
                self.refused("jev_onele.py", "--onizle", info["yol"])
                self.not_sent(info, stub, "gönderim yapılmadı")  # the snapshot lacks the vault's own secret list too

    def test_endpoint_outside_the_core_rule_is_refused(self):
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        host = stub.url.split("//", 1)[1]
        for base in ("http://kullanici@" + host, stub.url + "/?x=1", "ftp://" + host):
            result = self.send(info, base, "--yeniden", ok=False)
            self.assertNotEqual(result.returncode, 0, base)
            self.assertIn("TYPESAFE_BASE_URL", result.stderr, base)
        self.assertEqual(stub.hits, [])

    def test_localhost_endpoint_reaches_the_bridge_on_ipv4_loopback(self):
        # http://localhost is dialed as 127.0.0.1 without a lookup, so another listener on [::1]
        # with the same port number never gets the key.
        info = self.summary()
        self.preview(info)
        stub = Stub(self)
        port = stub.server.server_address[1]
        squatter = None
        if socket.has_ipv6:
            try:
                squatter = Stub(self, ipv6_port=port)
            except OSError:
                pass
        self.send(info, "http://localhost:%d" % port)
        self.assertTrue(stub.hits)
        self.assertTrue(all(KEY in hit["auth"] for hit in stub.hits))
        if squatter:
            self.assertEqual(squatter.hits, [])

    def test_redirect_is_refused_and_the_key_stays_put(self):
        info = self.summary()
        self.preview(info)
        other = Stub(self)
        redirector = Stub(self, code=302, location=other.url.replace("127.0.0.1", "localhost") + "/topla")
        report = json.loads(self.send(info, redirector.url).stdout)
        self.assertTrue(redirector.hits)
        self.assertEqual((other.hits, report["hata"]), ([], report["mesaj"]))

if __name__ == "__main__":
    unittest.main()
