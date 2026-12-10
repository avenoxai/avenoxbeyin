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

    def __init__(self, test, code=200, location=None):
        self.hits = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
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

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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

    def summary(self):
        result = self.run_script("ozet.py", "--proje=-home-u-kasa", "--ruya", str(self.ruya),
                                 "--projects-dir", str(self.projects), "--since", SINCE)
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

    def test_kill_switch_file_in_the_vault_state_stops_the_send(self):
        vault = self.base / "kasa"; (vault / ".claude").mkdir(parents=True)
        state = self.base / "state"; state.mkdir()
        shutil.copytree(ENGINE, vault / ".claude/scripts", ignore=shutil.ignore_patterns("__pycache__"))
        (vault / ".beyin-runtime.json").write_text(json.dumps({"state": str(state.resolve())}), encoding="utf-8")
        skills = importlib.util.spec_from_file_location("v3_skills_ruya_guard", ENGINE / "beyin_v3_skills.py")
        module = importlib.util.module_from_spec(skills); skills.loader.exec_module(module)
        module.import_skill(vault, state, PACK, mode="copy")
        self.scripts = vault / ".agents/skills/ruya"
        self.ruya = vault / "Ruya"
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
