"""Run outside the synthetic home so a literal ~/ path cannot work."""
import json

from tests.v3_extras_web_kopru_test import Bridge, write


class WebKopruTildeTest(Bridge):
    def invoke(self, command, *args):
        result = self.run_cli(command, "--vault", "~/kasa-Şule", "--json", *args)
        return json.loads(result.stdout)

    def test_kontrol_expands_tilde_vault_and_config(self):
        write(self.config, "{}")
        data = self.invoke("kontrol", "--config", "~/kopru-config.json")
        self.assertTrue(data["vault_ok"])
        self.assertEqual(data["config"], "valid")

    def test_unknown_user_home_is_still_answered_as_json(self):
        result = self.run_cli("ozet", "--vault", "~yokboylebiri/kasa", "--dry-run", "--json", ok=False)
        self.assertEqual(json.loads(result.stdout), {"status": "error", "error": "invalid_vault"})

    def test_ozet_expands_tilde_vault(self):
        self.assertEqual(self.invoke("ozet", "--dry-run")["status"], "dry_run")

    def test_ayristir_expands_tilde_file_and_dir(self):
        write(self.home / "gelen notlar/not.md", "[BEYIN-NOTU]\nproje: Sera\nozet: Yeni\n[/BEYIN-NOTU]")
        for flag, path in (("--file", "~/gelen notlar/not.md"), ("--dir", "~/gelen notlar")):
            with self.subTest(flag=flag):
                data = self.invoke("ayristir", flag, path)
                self.assertEqual(data["files_scanned"], 1)
                self.assertEqual(data["notes"][0]["proje"], "Sera")

    def test_ozet_out_and_state_expand_tilde(self):
        write(self.home / "state-dir/secret-patterns.txt", "Demo Test\n")
        data = self.invoke("ozet", "--state", "~/state-dir", "--out", "~/cikti/ozet.md")
        out = self.home / "cikti/ozet.md"
        self.assertEqual(data["out"], str(out))
        self.assertNotIn("Demo Test", out.read_text(encoding="utf-8"))
        self.assertIn({"source": "🔮 850-Companion/Core.md", "reason": "contains_secret"}, data["skipped"])
