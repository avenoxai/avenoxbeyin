import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE_SCRIPTS = ROOT / "template/.claude/scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(CORE_SCRIPTS))
import beyin_v3  # noqa: E402
from beyin_v3_homepages import cell  # noqa: E402
import beyin_v3_skills  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402
from v3_extras_video_motoru_test import links_supported, broken_json
from v3_in_process import as_text, run_here  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402

PACK = ROOT / "extras/web-kopru"
SCRIPT = PACK / "web_kopru.py"
COMPANION = "🔮 850-Companion"
CORE = COMPANION + "/Core.md"
THREADS = COMPANION + "/Threads.md"
LAST_SESSION = COMPANION + "/Last-Session.md"
PRODUCT_NOTE = "knowledge/concepts/ornek-urun.md"
GITHUB_TOKEN = "ghp_" + "A1b2C3d4E5" * 3 + "abcdef"
CUSTOM_SECRET = "CORP-TOP-SECRET-9999"
BINDING_PERMISSIONS = os.name != "nt" and os.geteuid() != 0


LINKS = links_supported()

VAULT = {
    CORE: b"\xef\xbb\xbf# Core\r\nKullanici: Demo Test\r\nNormal metin: Bearer token ornegi.\r\n",
    COMPANION + "/Kurallar.md": "# Kurallar\n- Kural bir\n",
    THREADS: "# Threads\n\n## Active Threads\n**Aktif Konu.** Devam ediyor.\n\n"
             "## Kapanan konular\n**Kapali Konu.** Gorunmemeli.\n",
    LAST_SESSION: "# Son oturum\n\n## 2026-12-10 · Demo\nYeni karar.\n\n"
                  "## Önceki oturumlar\nArsiv linki gorunmemeli.\n",
    "knowledge/index.md": "# Bilgi dizini\n- [[ornek-urun|Ornek Urun]]\n",
    PRODUCT_NOTE: "---\nkind: fact\nvisibility: internal\n---\n# Ornek Urun\nAcik urun ozeti.\n",
    "tasks/t-open.md": "---\nstatus: open\n---\n# Acik Gorev\n",
    "tasks/t-done-json.md": '---\n{"status": "done", "kind": "task"}\n---\n# JSON Biten Gorev\n',
}

class WebKopruCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.home, self.state = self.base / "vault", self.base / "home", self.base / "state"
        self.home.mkdir()
        self.state.mkdir()
        self.out = self.base / "out" / "BEYIN-OZET.md"
        self.config = self.base / "kopru-config.json"
        for rel, text in VAULT.items():
            self.write(rel, text)

    def write(self, rel, text):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    def env(self):
        # This machine's conventional state root lives in the temp folder, never the real home.
        return inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                             XDG_STATE_HOME=str(self.home / ".local/state"),
                             LOCALAPPDATA=str(self.home / "AppData/Local"))

    def run_cli(self, *args, script=SCRIPT, process=False, prepare=None):
        if process:
            return subprocess.run([sys.executable, "-I", "-B", str(script), *map(str, args)], capture_output=True,
                                  text=True, encoding="utf-8", env=self.env(), timeout=60)
        return as_text(run_here(script, args, self.base, self.env(), prepare=prepare))

    def ozet(self, *args, notes=None, **options):
        self.out.unlink(missing_ok=True)
        if notes is not None:
            self.config.write_text(json.dumps({"ek_notlar": notes}), encoding="utf-8")
            args += ("--config", self.config)
        result = self.run_cli("ozet", "--vault", self.vault, "--out", self.out, "--json", *args, **options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout), self.out.read_text(encoding="utf-8")

    def refused(self, error, *args):
        self.out.parent.mkdir(exist_ok=True)
        self.out.write_text("MEVCUT_ICERIK", encoding="utf-8")
        result = self.run_cli("ozet", "--vault", self.vault, "--out", self.out, "--json", *args)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        info = json.loads(result.stdout)
        self.assertRegex(info["error"], rf"^(?:{error})(?::|$)")
        self.assertEqual(self.out.read_text(encoding="utf-8"), "MEVCUT_ICERIK")
        return info

    def ayristir(self, text):
        source = self.base / "gelen.md"
        source.write_bytes(text.encode("utf-8"))
        result = self.run_cli("ayristir", "--file", source, "--vault", self.vault, "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def notes(self, block):
        return self.ayristir("[BEYIN-NOTU]\n" + block + "[/BEYIN-NOTU]\n")["notes"]

    def fields(self, block, *names):
        return [tuple(note.get(name) for name in names) for note in self.notes(block)]

def reasons(info):
    return {item["source"]: item["reason"] for item in info["skipped"]}

class PackTest(WebKopruCase):
    def test_the_imported_skill_runs_on_its_own_in_an_installed_vault(self):
        for name in ("SKILL.md", "README.md", "WEB-AI-TALIMATI.md", "kopru-config.example.json"):
            self.assertTrue((PACK / name).is_file(), name)
        result = beyin_v3_skills.import_skill(self.vault, self.state, PACK, mode="copy")
        self.assertEqual(result["conflicts"], [])
        for side in (".agents", ".claude"):
            self.assertTrue((self.vault / side / "skills/web-kopru/SKILL.md").is_file(), side)
        for source in CORE_SCRIPTS.glob("beyin_v3*.py"):
            self.write(".claude/scripts/" + source.name, source.read_bytes())
        imported = self.vault / ".agents/skills/web-kopru/web_kopru.py"
        answer = self.run_cli("kontrol", "--vault", self.vault, "--json", script=imported, process=True)
        self.assertEqual((answer.returncode, json.loads(answer.stdout)["status"]), (0, "ok"), answer.stderr)

    def test_kontrol_names_what_is_missing_or_broken(self):
        def check(*args):
            answer = self.run_cli("kontrol", "--vault", self.vault, "--json", *args)
            return answer.returncode, json.loads(answer.stdout)

        code, info = check("--config", self.base / "yok.json")
        self.assertEqual((code, info["status"]), (1, "needs_attention"))
        self.config.write_text('{"ek_notlar": "not-a-list"}', encoding="utf-8")
        code, info = check("--config", self.config)
        self.assertEqual((code, info["config"]), (1, "config_invalid_ek_notlar"))
        policy = self.write(".beyin-remote.json", "")
        answer = self.run_cli("kontrol", "--vault", self.vault)
        self.assertEqual(answer.returncode, 1, answer.stderr)
        self.assertIn(f"\n{policy} boş. ", answer.stdout)

class OzetTest(WebKopruCase):
    def test_the_identity_folder_is_the_one_the_core_uses(self):
        usual = "🔮 850-Companion"
        cases = {
            "usual, switches file without it": ((usual,), {}, usual),
            "echo": (("🔮 850-Echo",), None, "🔮 850-Echo"),
            "own name": (("Yoldas",), None, "Yoldas"),
            "archive beside it": (("🔮 850-Companion-Archive", "My-Companion"), None, "My-Companion"),
            "archive alone": (("🔮 850-Companion-Archive",), None, None),
            "switched off": ((usual,), {"seed/companion": "off"}, None),
            "two": (("A-Companion", "B-Companion"), None, "ambiguous_companion"),
            "usual and another": ((usual, "Amazon Echo"), None, usual),
        }
        for number, (label, (folders, parts, expected)) in enumerate(cases.items()):
            with self.subTest(label):
                vault, out = self.base / f"v{number}", self.base / f"o{number}.md"
                for folder in folders:
                    (vault / folder).mkdir(parents=True)
                    (vault / folder / "Core.md").write_text("KIMLIK\n", encoding="utf-8")
                if parts is not None:
                    (vault / ".beyin-parts.json").write_text(json.dumps({"parts": parts}), encoding="utf-8")
                info = json.loads(self.run_cli("ozet", "--vault", vault, "--state", self.state, "--out", out,
                                               "--json").stdout)
                check = json.loads(self.run_cli("kontrol", "--vault", vault, "--json").stdout)
                self.assertEqual(check["companion_found"], expected in folders)
                fine = expected in folders or label == "switched off"
                self.assertEqual((check["status"], "mesajlar" in check), ("ok" if fine else "needs_attention", not fine))
                if expected == "ambiguous_companion":
                    self.assertEqual(info.get("error"), expected)
                else:
                    self.assertEqual(info["included"], [f"{expected}/Core.md"] if expected else [])

    def test_the_summary_holds_the_open_parts_of_the_vault(self):
        info, text = self.ozet(notes=[PRODUCT_NOTE], process=True)
        self.assertEqual(info["status"], "written")
        for shown in ("Kullanici: Demo Test", "Bearer token ornegi.", "Aktif Konu.", "Yeni karar.", "Acik urun ozeti."):
            self.assertIn(shown, text)
        self.assertIn("- [open] Acik Gorev (`tasks/t-open.md`)", text.splitlines())
        for left_out in ("Kapali Konu.", "Arsiv linki gorunmemeli.", "JSON Biten Gorev"):
            self.assertNotIn(left_out, text)

    def test_closed_topics_and_old_sessions_end_the_text_under_every_heading_the_core_knows(self):
        active = "# Threads\n\n## Active Threads\nAKTIF\n"
        threads = (
            *(f"{active}\n{heading}\nESKI\n" for heading in (
                "## Beklemede", "## BEKLEMEDE", "## Parked", "## On hold", "## Beklemede olan konular",
                "## Closed", "## Closed Threads", "## Kapanan", "## Kapanma", "## Kapananlar", "## Kapalı konular",
                "## KAPALI", "##  Closed Threads", "##\tKapanan konular")),
            "# Threads\n\n## Beklemede\nESKI\n\n## Active Threads\nAKTIF\n\n## Closed Threads\nESKI\n",
            "# Threads\n\nAKTIF\n\n## Beklemede\nESKI\n\n## Closed Threads\nESKI\n",
            f"{active}\n## Bekleyen işler\nYAPILACAK\n\n## Closed Threads\nESKI\n",
            "# Threads\n\n## Closed Threads\nESKI\n\n## Active Threads\nAKTIF\n",
            # A fence that never closes, or opened on a list line, must not hide the heading.
            f"{active}```bash\nls\n\n## Closed Threads\nESKI\n",
            f"{active}- ```bash\n  ls\n  ```\n\n## Closed Threads\nESKI\n",
            "# Threads\n\n## Kapanması gereken işler\nAKTIF\n\n## Kapanan\nESKI\n",
            "# Threads\n\nAKTIF\n\n## Kapananlar\nESKI\n",
        )
        session = "# Son oturum\n\n## 2026-12-10 · Demo\nAKTIF\n"
        sessions = (
            *(f"{session}\n{heading}\nESKI\n" for heading in (
                "## Previous", "## Previous Sessions", "## Önceki", "## Önceki kartlar", "## Onceki oturumlar",
                "##\tÖnceki oturumlar", unicodedata.normalize("NFD", "## Önceki oturumlar"))),
            f"{session}- ```bash\n  ls\n  ```\n\n## Previous\nESKI\n",
        )
        for rel, texts in ((THREADS, threads), (LAST_SESSION, sessions)):
            for text in texts:
                with self.subTest(text=text):
                    self.write(rel, text)
                    written = self.ozet()[1]
                    self.assertIn("AKTIF", written)
                    self.assertNotIn("ESKI", written)
                    if "YAPILACAK" in text:
                        self.assertIn("YAPILACAK", written)
            self.write(rel, "# Bos\n")

    def test_a_missing_extra_note_is_reported_and_a_dry_run_writes_nothing(self):
        def dry_run(notes):
            self.config.write_text(json.dumps({"ek_notlar": notes}), encoding="utf-8")
            result = self.run_cli("ozet", "--vault", self.vault, "--out", self.out, "--config", self.config,
                                  "--dry-run", "--json")
            self.assertFalse(self.out.exists())
            return json.loads(result.stdout)

        missing = "knowledge/concepts/ornek-urnu.md"
        info = dry_run([missing, PRODUCT_NOTE])
        self.assertEqual((info["status"], info["skipped"]), ("dry_run", [{"source": missing, "reason": "not_found"}]))
        self.assertIn(PRODUCT_NOTE, info["included"])

    def test_task_titles_ignore_code_and_prefer_metadata(self):
        tasks = {
            "kurulum": ("", "```bash\n# paketleri kur\nnpm ci\n```", "kurulum"),
            "fatura": ("title: Fatura", "# Notlar", "Fatura"),
            "sonra": ("", "~~~\n# yorum\n~~~\n# Gercek Baslik", "Gercek Baslik"),
            "satirici": ("", "```npm ci```\n# Satir Ici", "Satir Ici"),
            "icice": ("", "````md\n```bash\n# yorum\n```\n# hala kod\n````\n# Ic Ice", "Ic Ice"),
            "bilgili": ("", "```\n```js\n# kod\n```\n# Bilgi Metni", "Bilgi Metni"),
            "karisik": ("", "~~~\n```\n# kod\n~~~\n# Karisik Cit", "Karisik Cit"),
            "kirik": ('title: "Bir\\n# Iki"', "# H1", "Bir # Iki"),
            "liste": ("title: [a]", "# H1", "H1"),
            "sayi": ("title: 2027", "# H1", "2027")}
        for name, (front, body, _) in tasks.items():
            self.write(f"tasks/{name}.md", f"---\nstatus: open\n{front}\n---\n{body}\n")
        self.write("tasks/arsiv.md", "---\ndurum: Arşivlendi\n---\n# Emekli Gorev\n")
        self.write("tasks/onay.md", "---\ndurum: bekliyor\n---\n# Onay\n")
        written = self.ozet()[1]
        for name, (_, _, title) in tasks.items():
            self.assertIn(f"- [open] {title} (`tasks/{name}.md`)", written.splitlines())
        self.assertIn("[bekliyor] Onay", written)
        self.assertNotIn("Emekli Gorev", written)

    def test_the_task_limit_counts_what_it_left_out_but_never_a_hidden_task(self):
        for i in range(1, 23):
            task = self.write(f"tasks/t-{i:02}.md", f"---\nstatus: open\n---\n# Gorev {i}\n")
            os.utime(task, (4_000_000_000 - i, 4_000_000_000 - i))
        # t-21, t-22 and the open task of the sample vault are older than the first 20.
        older = {f"tasks/{name}.md" for name in ("t-21", "t-22", "t-open")}
        info, text = self.ozet()
        self.assertEqual(text.count("- [open] "), 20)
        self.assertIn("Daha eski 3 açık görev bu özette yok.", text)
        self.assertEqual(reasons(info), dict.fromkeys(older, "task_limit"))
        for name in older:
            (self.vault / name).unlink()
        before, text = self.ozet()
        self.assertEqual((text.count("- [open] "), before["skipped"]), (20, []))
        self.assertNotIn("Daha eski", text)
        # The number goes to a web model: it must not tell that there are hidden tasks.
        self.write("tasks/gizli.md", "---\nstatus: open\nvisibility: private\n---\n# gizli\n")
        self.write("tasks/yerel.md", "---\nstatus: open\nremote_allowed: false\n---\n# yerel\n")
        info, text = self.ozet()
        self.assertNotIn("Daha eski", text)
        self.assertEqual(set(reasons(info).values()), {"privacy_or_trust_blocked"})
        self.assertEqual((info["chars"], info["included_count"]), (before["chars"], before["included_count"]))

    def test_tasks_in_subfolders_are_listed_and_replaced_ones_left_out_as_in_recap(self):
        for name, extra, title in (("Bahçe/etiket-kontrol", "", "Etiketi kontrol et"),
                                   ("Bahçe/2027/sera", "", "Serayi hazirla"),
                                   ("Bahçe/gizli", "visibility: private\n", "GIZLI_KANARYA"),
                                   ("Finans/kira", "", "HASSAS_KANARYA"),
                                   (".taslak/deneme", "", "NOKTA_KANARYA"),
                                   ("eski-teklif", "id: eski-teklif\n", "Eski teklifi gonder"),
                                   ("yeni-teklif", "supersedes: eski-teklif\n", "Yeni teklifi gonder")):
            self.write(f"tasks/{name}.md", f"---\nkind: task\nstatus: active\ntitle: {title}\n{extra}---\nGovde.\n")
        self.write("tasks/MOC.md", "# HARITA_KANARYA\n")  # `moc --folder tasks` writes it

        def listed():
            text = self.ozet("--state", self.state)[1]
            self.assertNotIn("KANARYA", text)
            return set(re.findall(r"^- \[active\] (.+?) \(`", text, re.M))

        # Without an index nothing tells which note replaces which, so both stay.
        both = {"Etiketi kontrol et", "Serayi hazirla", "Eski teklifi gonder", "Yeni teklifi gonder"}
        self.assertEqual(listed(), both)
        SyncEngine(self.vault, self.state).sync()
        self.assertEqual(listed(), both - {"Eski teklifi gonder"})

    def test_an_archived_or_replaced_note_is_left_out_and_named(self):
        self.write(COMPANION + "/Kurallar.md", "---\nid: kural\n---\nPastane yazın satılacak.\n")
        self.write("yeni.md", "---\nvisibility: private\nsupersedes: kural\n---\nPastane kalıyor.\n")
        self.write("eski.md", "---\ndurum: arşiv\nsource: https://example.com\n---\nEski fiyat 10 lira.\n")
        SyncEngine(self.vault, self.state).sync()
        info, text = self.ozet("--state", self.state, notes=["eski.md"])
        self.assertNotRegex(text, "Pastane|Eski fiyat")
        self.assertIn("Kullanici: Demo Test", text)
        told = [row["source"] for row in info["skipped"] if row["reason"] == "retired"]
        self.assertEqual(told, [COMPANION + "/Kurallar.md", "eski.md"])
        self.assertFalse(set(told) & set(info["included"]))


class PrivacyGateTest(WebKopruCase):
    def test_a_note_that_is_not_utf8_stays_here_and_is_named(self):
        private = ("---\nözel: true\nkind: task\nid: t\nrevision: 1\nstatus: active\nowner: a\ntitle: GIZLI\n---\n"
                   "GIZLI\n")
        ansi = {CORE: "# Core\nTürkçe tercih: kısa yaz.\n".encode("cp1254"),
                "tasks/t-ansi.md": "---\nstatus: open\n---\n# Açık iş\n".encode("cp1254"),
                "tasks/t.md": private.encode("cp1254"), "knowledge/concepts/n.md": private.encode("cp1254")}
        for rel, data in ansi.items():
            self.write(rel, data)
        info, text = self.ozet(notes=["knowledge/concepts/n.md"])
        self.assertEqual(reasons(info), dict.fromkeys(ansi, "invalid_utf8"))
        self.assertNotIn("\ufffd", text)
        self.assertNotIn("GIZLI", text)
        self.assertIn("Acik Gorev", text)
        self.assertEqual((self.vault / CORE).read_bytes(), ansi[CORE])

    def test_extra_notes_pass_the_gates_of_the_core(self):
        cases = {
            "yaml-comment.md": ("---\nvisibility: private # ozel\n---\nKANARYA\n", "privacy_or_trust_blocked"),
            "json-case.md": ('---\n{"Visibility": "private"}\n---\nKANARYA\n', "privacy_or_trust_blocked"),
            "untrusted.md": ("---\ntrust: no\n---\nKANARYA\n", "privacy_or_trust_blocked"),
            "unterminated.md": ("---\nvisibility: private\nKANARYA\n", "frontmatter_invalid"),
            "remote-off.md": (b"\xef\xbb\xbf---\r\nremote_allowed: false\r\n---\r\nKANARYA\r\n",
                              "privacy_or_trust_blocked"),
            # A property name in decomposed letters that says private.
            "nfd.md": (unicodedata.normalize("NFD", "---\nözel: evet\n---\nKANARYA\n"), "privacy_or_trust_blocked"),
            "nul.md": (b"KANARYA\x00BYTE", "nul_byte"),
            "pem.md": ("-----BEGIN RSA PRIVATE KEY-----\nKANARYA\n-----END RSA PRIVATE KEY-----\n", "contains_secret"),
            "token.md": ("KANARYA ghp_1234567890abcdefghij1234567890123456\n", "contains_secret"),
        }
        want = {}
        for name, (text, reason) in cases.items():
            self.write("knowledge/concepts/" + name, text)
            want["knowledge/concepts/" + name] = reason
        for path in ("knowledge/concepts/ads.md:stream", "../outside.md", "knowledge/concepts/not-md.txt",
                     "knowledge/concepts/nul\x00path.md"):
            want[path] = "invalid_path_or_symlink"
        info, text = self.ozet(notes=list(want))
        self.assertNotIn("KANARYA", text)
        self.assertEqual(reasons(info), want)

    def test_remote_policy_matches_turkish_and_decomposed_names_and_fails_closed(self):
        note = "Özel/" + unicodedata.normalize("NFD", "kaldık.md")
        self.write(note, "# Gizli\nTURKCE_GIZLI\n")
        self.write(".beyin-remote.json",
                   json.dumps({"local_only_folders": ["özel"], "local_only_files": ["tasks/t-open.md"]}))
        text = self.ozet(notes=[note])[1]
        self.assertNotIn("TURKCE_GIZLI", text)
        self.assertNotIn("Acik Gorev", text)
        self.write(".beyin-remote.json", '{"local_only_folders": ["Özel"], "local_only_folders": []}')
        self.refused("remote_policy_invalid")

    def test_a_policy_entry_is_prepared_once_and_covers_no_longer_name(self):
        self.write(".beyin-remote.json", json.dumps({"local_only_folders": ["GUNLUK-NOTLAR", "acik.md"]}))
        self.write("gunluk-notlar/bir.md", "YEREL_KANARYA\n")
        self.write("acik.md", "YEREL_KANARYA\n")
        self.write("gunluk-notlarim.md", "KOMSU\n")
        prepared = []

        def prepare():  # in the modules of this one run
            sys.path.insert(0, str(CORE_SCRIPTS))
            import beyin_v3_jev as jev
            key = jev._policy_key
            jev._policy_key = lambda value: prepared.append(value) or key(value)
        info, text = self.ozet(notes=["gunluk-notlar/bir.md", "acik.md", "gunluk-notlarim.md"], prepare=prepare)
        self.assertNotIn("YEREL_KANARYA", text)
        self.assertIn("KOMSU", text)
        self.assertEqual({name: reasons(info).get(name) for name in ("gunluk-notlar/bir.md", "acik.md")},
                         dict.fromkeys(("gunluk-notlar/bir.md", "acik.md"), "remote_policy"))
        self.assertEqual(prepared.count("GUNLUK-NOTLAR"), 1)

    def test_every_send_gate_holds_on_every_input(self):
        (self.state / "secret-patterns.txt").write_text(CUSTOM_SECRET + "\n", encoding="utf-8")
        slots = {
            CORE: "# Core\n{}\n",
            COMPANION + "/Kurallar.md": "# Kurallar\n- {}\n",
            THREADS: "# Threads\n\n## Active Threads\n**Konu.** {}\n",
            LAST_SESSION: "# Son oturum\n\n## 2026-12-12 · Kart\n{}\n",
            "knowledge/index.md": "# Bilgi dizini\n- {}\n",
            "tasks/t-gate.md": "# Gorev {}\n",
            "Notlar/ek.md": "# Ek\n{}\n",
        }
        (self.vault / "tasks/t-open.md").unlink()
        for field, payload, policy in (("visibility: private", "", None), ("remote_allowed: false", "", None),
                                       ("sensitivity: secret", "", None), ("trust: untrusted", "", None),
                                       ("trusted: false", "", None), ("", GITHUB_TOKEN, None),
                                       ("", CUSTOM_SECRET, None), ("", "", {"local_only_files": list(slots)})):
            with self.subTest(field=field, payload=payload, policy=policy):
                for rel, body in slots.items():
                    front = ["status: open"] * rel.startswith("tasks/") + [field] * bool(field)
                    text = "---\n" + "\n".join(front) + "\n---\n" if front else ""
                    self.write(rel, text + body.format("KANARYA " + payload))
                if policy:
                    self.write(".beyin-remote.json", json.dumps(policy))
                info, text = self.ozet("--state", self.state, notes=["Notlar/ek.md"])
                for left_out in ("KANARYA", GITHUB_TOKEN, CUSTOM_SECRET):
                    self.assertNotIn(left_out, text)
                self.assertEqual((set(reasons(info)), info["included"]), (set(slots), []))
        self.write("Şifreler/ek.md", "# Ek\nKANARYA\n")
        info, text = self.ozet("--state", self.state, notes=["Şifreler/ek.md"])
        self.assertNotIn("KANARYA", text)
        self.assertEqual(reasons(info)["Şifreler/ek.md"], "sensitive_source")

    def test_an_index_row_stays_here_with_the_note_it_describes(self):
        hidden = {"knowledge/concepts/Özel gün.md": "---\nvisibility: private\n---\nx\n",
                  "knowledge/concepts/tahlil.md": "---\nremote_allowed: false\n---\nx\n", "Klinik/doktor.md": "# Doktor\n"}
        for rel, text in hidden.items():
            self.write(rel, text)
        self.write("knowledge/concepts/renk.md", "Mor.\n")
        self.write(".beyin-remote.json", json.dumps({"local_only_folders": ["Klinik"]}))
        rows = ("| [[renk]] | Fener mor | [[tahlil]] |", "- [Site](https://example.com/doktor.md) adresi", "- [[henüz yok]] notu", "- [Renk][r] | mor", "- [x] bitti",
                "- [Fener](obsidian://open?vault=Kasa&file=knowledge%2Fconcepts%2Frenk) mor")
        self.write("knowledge/index.md", "\n".join((
            "# Bilgi dizini", *rows, unicodedata.normalize("NFD", "| [[concepts/özel gün\\|Gün]] | KANARYA |"),
            "- [[knowledge/concepts/tahlil#Sonuç]]: KANARYA", "- [Doktor](../Klinik/doktor.md) KANARYA", "- [Gün][g] KANARYA",
            "- [tahlil][] KANARYA", "- [Tahlil] KANARYA", "- [Renk][r] [[tahlil]] KANARYA",
            "- [Gün](obsidian://open?vault=Kasa&file=knowledge%2Fconcepts%2F%C3%96zel%20g%C3%BCn%23KANARYA) KANARYA",
            "- obsidian://open?file=Klinik%2Fdoktor.md&vault=Kasa KANARYA", "[g]: <concepts/Özel gün.md> \"KANARYA\"",
            "[Tahlil]: concepts/tahlil.md 'KANARYA'", "[r]: concepts/renk.md", "- [[doktor]] KANARYA",
            "  KANARYA ikinci satır", "", "  KANARYA ikinci paragraf", "", "- Kendi satırım", "", "  devamı",
            "- [Doktor](../Klinik/doktor.md) KANARYA", "KANARYA girintisiz satır", "- [[tahlil]] uzun", "  satır, [[renk]] ile KANARYA",
            "", "Yeni paragraf", "### [[tahlil]]", "KANARYA özet, [[renk]] ile", "", "- KANARYA madde", "#### KANARYA alt başlık", "KANARYA", "📌 [[renk]] maddesi", "### Renkler", "[[tahlil]] KANARYA", "[[renk]] düz satır")))
        info, text = self.ozet()
        self.assertNotIn("KANARYA", text)
        self.assertLessEqual({"# Bilgi dizini", *rows, "- Kendi satırım", "  devamı", "Yeni paragraf", "📌 [[renk]] maddesi", "### Renkler",
                              "[[renk]] düz satır"}, set(text.splitlines()))
        self.assertEqual(reasons(info), dict.fromkeys(hidden, "index_row_blocked"))

    def test_turkish_dotted_and_dotless_i_index_links_match_private_and_public_notes(self):
        hidden = {
            "Klinik/İlaçlar.md": "---\nvisibility: private\n---\nx\n",
            "knowledge/concepts/ilaç-notu.md": "---\nvisibility: private\n---\nx\n",
            "Klinik/Sınav.md": "---\nvisibility: private\n---\nx\n",
            "İnsan-Kaynakları/maaş.md": "---\nremote_allowed: false\n---\nx\n",
        }
        for rel, text in hidden.items():
            self.write(rel, text)
        self.write("knowledge/concepts/İklim.md", "Acik.\n")
        self.write("knowledge/concepts/ısınma.md", "Acik.\n")
        kept_rows = (
            "- [[iklim]] ACIK_IKLIM",
            "- [[ISINMA]] ACIK_ISINMA",
            "- [İklim] ACIK_REF",
            "[iklim]: concepts/İklim.md",
        )
        self.write("knowledge/index.md", "\n".join((
            "# Bilgi dizini",
            *kept_rows,
            "- [[ilaçlar]]: KANARYA_LOWER",
            "- [[İlaç-notu]]: KANARYA_UPPER",
            "- [[SINAV]]: KANARYA_DOTLESS",
            "- [[insan-kaynakları/maaş]]: KANARYA_FOLDER",
            "- [İlaçlar] KANARYA_REF_LABEL",
            "[ilaçlar]: ../Klinik/İlaçlar.md",
        )))
        info, text = self.ozet()
        self.assertNotIn("KANARYA", text)
        self.assertLessEqual(set(kept_rows), set(text.splitlines()))
        self.assertEqual(reasons(info), dict.fromkeys(hidden, "index_row_blocked"))

    def test_an_index_row_belongs_to_the_note_spelled_like_its_link_before_the_dotless_twin(self):
        self.write("Klinik/kır.md", "---\nvisibility: private\n---\nx\n")
        self.write("knowledge/concepts/kir.md", "Acik.\n")
        shown = ("- [[kir]] açık", "- [[Kir]] açık", "- [kir] açık")
        self.write("knowledge/index.md", "\n".join((
            "# Bilgi dizini", *shown, "- [[kır]] KANARYA", "- [[klinik/KIR]] KANARYA", "- [kır] KANARYA",
            "[kır]: ../Klinik/kır.md", "[kir]: concepts/kir.md")))
        info, text = self.ozet()
        self.assertNotIn("KANARYA", text)
        self.assertLessEqual(set(shown), set(text.splitlines()))

    def test_a_heading_that_only_mentions_a_private_note_hides_nothing_but_itself(self):
        self.write("knowledge/concepts/tahlil.md", "---\nvisibility: private\n---\nx\n")
        self.write("knowledge/concepts/renk.md", "Mor.\n")
        shown = ("Açık giriş", "Koşu planı", "### Spor", "- Haftada üç gün", "Ayraçtan sonra", "Kuraldan sonra", "- [[renk]] açık")
        self.write("knowledge/index.md", "\n".join((
            "# Dizin ([[tahlil]] hariç)", "", shown[0], "", "## Sağlık, bkz. [[tahlil]]", shown[1], *shown[2:4],
            "## 🔒 **[[tahlil|Tahlil]]**", "KANARYA", "", "---", "", shown[4], "- [[tahlil]] uzun", "***", shown[5],
            "- [[tahlil]]", "  - KANARYA, bkz. [[renk]]", "", "    KANARYA ([kaynak](https://example.com/x))", shown[6],
            "> - [[tahlil]]", ">   - KANARYA [[renk]]", "## [[tahlil]]: kontrol", "  KANARYA girintili")))
        _info, text = self.ozet()
        self.assertNotIn("KANARYA", text)
        self.assertLessEqual(set(shown), set(text.splitlines()))

    def test_inline_link_titles_on_private_or_local_only_index_rows_are_blocked(self):
        self.write("Klinik/doktor.md", "# Doktor\n")
        self.write("knowledge/concepts/tahlil.md", "---\nvisibility: private\n---\nx\n")
        self.write("knowledge/concepts/Özel gün.md", "Acik.\n")
        self.write(".beyin-remote.json", json.dumps({"local_only_folders": ["Klinik"]}))
        self.write("knowledge/index.md", "\n".join((
            "# Bilgi dizini",
            '- [Doktor](../Klinik/doktor.md "KANARYA_CIFT") KANARYA_1',
            "- [Tahlil](concepts/tahlil.md 'KANARYA_TEK') KANARYA_2",
            "- [Doktor2](../Klinik/doktor.md (KANARYA_PARANTEZ)) KANARYA_3",
            '- [Doktor3](../Klinik/doktor.md "Kan #1") KANARYA_4',
            "- [Gün](concepts/Özel gün.md) ACIK_SATIR",
        )))
        info, text = self.ozet()
        self.assertNotIn("KANARYA", text)
        self.assertIn("ACIK_SATIR", text)
        self.assertEqual(reasons(info), {
            "Klinik/doktor.md": "index_row_blocked",
            "knowledge/concepts/tahlil.md": "index_row_blocked",
        })

    def test_an_index_link_reaches_a_note_whose_name_holds_the_marks_of_a_title(self):
        hidden = ("Klinik/kan (1).md", "Klinik/foo(2).md", "Klinik/a#b.md", "Klinik/Ahmet'in 'son' notu.md")
        for rel in hidden:
            self.write(rel, "---\nvisibility: private\n---\nx\n")
        self.write("knowledge/concepts/kan.md", "---\nvisibility: private\n---\nx\n")
        for name in ("kan (2)", "c#d", "Gün 'n' gece"):
            self.write(f"knowledge/concepts/{name}.md", "Acik.\n")
        rows = ["- [A](concepts/kan (2).md) bir", '- [A](<concepts/c#d.md> "t") iki', "- [A](concepts/Gün 'n' gece.md) üç",
                '- [A](https://example.com/kan.md "kan") dört']
        self.write("knowledge/index.md", "\n".join((
            "# Bilgi dizini", *rows, "- [D](../Klinik/kan (1).md) KANARYA", '- [D](../Klinik/kan%20(1).md "x") KANARYA',
            "- [D](<../Klinik/kan (1).md>) KANARYA", "- [D](../Klinik/foo(2).md) KANARYA", "- [D](<../Klinik/a#b.md>) KANARYA",
            "- [D](../Klinik/a%23b.md#Son 't') KANARYA", "- [D](../Klinik/Ahmet'in 'son' notu.md \"a) b\") KANARYA",
            "- [D](obsidian://open?vault=K&file=Klinik%2Fkan%20(1)) KANARYA", "- [D][r] KANARYA",
            "[r]: ../Klinik/foo(2).md 'KANARYA'")))
        info, text = self.ozet()
        self.assertNotIn("KANARYA", text)
        self.assertLessEqual(set(rows), set(text.splitlines()))
        self.assertEqual(reasons(info), dict.fromkeys(hidden, "index_row_blocked"))

    @mock.patch("beyin_v3_sync.RACY_WINDOW_NS", 0)  # exercise cached sources even on fast in-process runs
    def test_homepage_is_left_out_when_a_source_of_its_values_is_not_shareable(self):
        source, home = "projects/acme/maas.md", "projects/acme/Home.md"
        page = ("---\ntitle: Acme\nworkspace_homepage: true\n---\n# Acme\n\n- Tutar: "
                + cell(source, "maas", "facts.tutar", "TUTAR_KANARYA") + "\n")

        def summary(front="", rule=None, present=True, note="id: maas\n", fact="facts:\n  tutar: TUTAR_KANARYA\n",
                    shown=page, sync=True, after=None):
            self.write(home, shown)
            for rel in (source, ".beyin-remote.json"):
                (self.vault / rel).unlink(missing_ok=True)
            if rule:
                self.write(".beyin-remote.json", json.dumps(rule))
            if present:
                self.write(source, "---\n" + note + front + fact + "---\nNot.\n")
            if sync:
                SyncEngine(self.vault, self.state).sync()
            if after:
                after(SyncEngine(self.vault, self.state))
            return self.ozet("--state", self.state, notes=[home])

        def restrict_in_the_index(engine):
            record, = [r for r in engine.store._records() if r["id"] == "maas"]
            engine.store.update_task("maas", record["revision"], {"remote_allowed": False})

        def new_value(engine, index_only=True):
            text = (self.vault / source).read_text(encoding="utf-8")
            self.write(source, text.replace("TUTAR_KANARYA", "TUTAR_YENI"))
            engine.sync(index_only=index_only)

        self.assertIn("TUTAR_KANARYA", summary()[1])
        text = summary(after=lambda engine: new_value(engine, index_only=False))[1]
        self.assertIn("TUTAR_YENI", text)
        self.assertNotIn("TUTAR_KANARYA", text)
        for case in (dict(front="visibility: private\n"), dict(front="trust: untrusted\n"),
                     dict(front="remote_allowed: false\n"), dict(rule={"local_only_files": [source]}),
                     dict(present=False),
                     # The page keeps a value whose source no longer holds it, or is now another note.
                     dict(fact="facts:\n  baska: 1\n"), dict(note="id: yonlendirme\n"),
                     # Values pasted over their cells: the page is still a homepage.
                     dict(front="visibility: private\n", shown=re.sub(r"<!--.*?-->", "", page)),
                     dict(front="visibility: private\n", sync=False),
                     # The index restricts the source although its file does not; the page still shows the old value.
                     dict(after=restrict_in_the_index), dict(after=new_value)):
            with self.subTest(**case):
                info, text = summary(**case)
                self.assertNotIn("TUTAR_KANARYA", text)
                self.assertIn("homepage_source_blocked", reasons(info).values())

    def test_a_receipt_stays_out_once_a_note_it_cites_is_private_or_gone(self):
        note, moved = "knowledge/Karar.md", "knowledge/Yeni ad.md"
        self.write(note, "Karar.\n")
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        receipt = engine.receipt("olay-1", "MAKBUZ_KANARYA karari verildi.", [note], "claude")["source"]
        for place, front, shown in ((note, "", True), (note, "---\nvisibility: private\n---\n", False),
                                    (note, "---\nremote_allowed: false\n---\n", False), (note, "", True),
                                    (moved, "---\nprivate: true\n---\n", False), (None, "", False)):
            with self.subTest(place=place, front=front):
                for rel in (note, moved):
                    (self.vault / rel).unlink(missing_ok=True)
                if place:
                    self.write(place, front + "Karar.\n")
                info, text = self.ozet("--state", self.state, notes=[receipt])
                self.assertEqual("MAKBUZ_KANARYA" in text, shown)
                self.assertEqual("receipt_source_blocked" in reasons(info).values(), not shown)

    def test_a_page_of_receipts_stays_out_while_it_shows_one_that_may_not_leave(self):
        note, outcomes = "knowledge/Karar.md", "knowledge/v3/outcomes.md"
        self.write(note, "Karar.\n")
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.receipt("olay-1", "MAKBUZ_KANARYA karari verildi.", [note], "claude")
        engine.sync()
        pages = [outcomes, next((self.vault / "daily/v3").glob("*.md")).relative_to(self.vault).as_posix()]
        for front, rule, sync, leaves, shown in (
                ("", None, False, True, True), ("remote_allowed: false", None, True, False, False),
                ("", {"local_only_files": [note]}, True, False, False), ("visibility: private", None, False, False, False),
                ("visibility: private", None, True, True, False)):  # sync has withheld the summary in the page itself
            with self.subTest(front=front, rule=rule, sync=sync):
                self.write(note, f"---\n{front}\n---\nKarar.\n" if front else "Karar.\n")
                self.write(".beyin-remote.json", json.dumps(rule or {}))
                if sync:
                    engine.sync()
                info, text = self.ozet("--state", self.state, notes=pages)
                self.assertEqual("MAKBUZ_KANARYA" in text, shown)
                self.assertEqual(reasons(info), {} if leaves else dict.fromkeys(pages, "receipt_source_blocked"))

    def test_a_receipt_checks_non_note_sources_too(self):
        (self.state / "index.json").write_text(json.dumps({"excluded_dirs": ["arsiv"]}), encoding="utf-8")
        self.write(".beyin-remote.json", json.dumps({"local_only_folders": ["private"]}))
        name = "receipts/" + hashlib.sha256(b"olay-3").hexdigest() + ".md"
        for ref in ("ek/ok.png", "private/sozlesme.pdf", "sifreler/liste.txt", "arsiv/dokum.csv"):
            with self.subTest(ref=ref):
                self.write(ref, b"x")
                self.write(name, f'---\nkind: receipt\nevent_id: olay-3\nharness: claude\nrefs: ["{ref}"]\n---\nEK_KANARYA\n')
                info, text = self.ozet("--state", self.state, notes=[name])
                self.assertEqual("EK_KANARYA" in text, ref == "ek/ok.png")
                self.assertEqual("receipt_source_blocked" in reasons(info).values(), ref != "ek/ok.png")
        outside = self.base / "disari.txt"
        outside.write_text("DISARI_SIR\n", encoding="utf-8")
        for ref in ("../disari.txt", str(outside)):
            with self.subTest(ref=ref):
                self.write(name, f'---\nkind: receipt\nevent_id: olay-3\nharness: claude\nrefs: {json.dumps([ref])}\n---\nEK_KANARYA\n')
                info, text = self.ozet("--state", self.state, notes=[name])
                self.assertNotIn("EK_KANARYA", text)
                self.assertEqual(reasons(info).get(name), "receipt_source_blocked")
        if LINKS:
            link = self.vault / "ek/gizli-bag.pdf"
            os.symlink(self.vault / "private/sozlesme.pdf", link)
            self.write(name, f'---\nkind: receipt\nevent_id: olay-3\nharness: claude\nrefs: ["ek/gizli-bag.pdf"]\n---\nEK_KANARYA\n')
            info, text = self.ozet("--state", self.state, notes=[name])
            self.assertNotIn("EK_KANARYA", text)
            self.assertEqual(reasons(info).get(name), "receipt_source_blocked")

    def test_a_receipt_of_work_outside_the_vault_is_shared(self):
        name = "receipts/" + hashlib.sha256(b"olay-2").hexdigest() + ".md"
        self.write(name, f'---\nkind: receipt\nevent_id: olay-2\nharness: claude\nrefs: ["{name}"]\n---\n'
                         "External work: site\n\nDIS_KANARYA\n")
        self.assertIn("DIS_KANARYA", self.ozet(notes=[name])[1])

    @unittest.skipUnless(LINKS, "symlinks unavailable")
    def test_links_are_refused_as_note_output_folder_input_and_policy(self):
        outside, link = self.base / "outside.md", self.vault / "knowledge/concepts/link.md"
        outside.write_text("DISARI_SIR", encoding="utf-8")
        os.symlink(outside, link)
        info, text = self.ozet(notes=["knowledge/concepts/link.md"])
        self.assertNotIn("DISARI_SIR", text)
        self.assertIn("knowledge/concepts/link.md", reasons(info))
        os.symlink(self.home, self.base / "link_dir", target_is_directory=True)
        for args in (("ozet", "--vault", self.vault, "--out", self.base / "link_dir" / "x.md", "--json"),
                     ("ayristir", "--file", link, "--json")):
            with self.subTest(command=args[0]):
                self.assertEqual(self.run_cli(*args).returncode, 1)
        self.assertEqual(list(self.home.iterdir()), [])
        os.symlink(self.base / "does-not-exist.json", self.vault / ".beyin-remote.json")
        self.refused("remote_policy_invalid")

class StateTest(WebKopruCase):
    """#1483: the state whose secret-patterns.txt the hooks use, on a vault synced between two devices."""

    def setUp(self):
        super().setUp()
        self.write(CORE, f"# Core\nKod: {CUSTOM_SECRET}\n")
        with mock.patch.dict(os.environ, self.env(), clear=True):
            self.local_default = Path(beyin_v3.default_state(self.vault.resolve()))

    def pin(self, state):
        self.write(".beyin-runtime.json", json.dumps({"state": str(state), "schema": 1}).encode("utf-8-sig"))

    def secret_state(self, path):
        path.mkdir(parents=True, exist_ok=True)
        (path / "secret-patterns.txt").write_text(CUSTOM_SECRET + "\n", encoding="utf-8")
        return path

    def assert_keeps_the_secret(self, *args):
        info, text = self.ozet(*args)
        self.assertNotIn(CUSTOM_SECRET, text)
        self.assertEqual(reasons(info)[CORE], "contains_secret")

    def test_custom_pinned_state_applies_its_secret_list_without_the_flag(self):
        self.pin(self.secret_state(self.state).resolve())
        self.assert_keeps_the_secret()

    def test_pin_written_by_another_device_resolves_to_this_machines_state(self):
        local = self.secret_state(self.local_default)
        for pin in ("/home/otheruser/.local/state/beyin-v3/0123456789abcdef",
                    "C:\\Users\\other\\AppData\\Local\\beyin-v3\\0123456789abcdef"):
            with self.subTest(pin=pin):
                self.pin(pin)
                self.assert_keeps_the_secret()
        self.assert_keeps_the_secret("--state", local)
        self.refused("state_differs_from_runtime_pin", "--state", self.secret_state(self.base / "elsewhere"))

    def test_custom_pin_of_another_device_requires_the_flag(self):
        self.pin((self.base / "other-device-custom-state").resolve())
        self.refused("runtime_state_not_found_use_state")
        self.assert_keeps_the_secret("--state", self.secret_state(self.state))
        self.refused("state_dir_not_found", "--state", self.base / "missing-state")

    def test_custom_pin_of_another_os_or_a_relative_pin_never_selects_the_default(self):
        self.local_default.mkdir(parents=True)
        for saved in ("D:/beyin-state", "beyin-state", "./state"):
            with self.subTest(pin=saved):
                self.pin(saved)
                self.refused("runtime_state_not_found_use_state")

    @unittest.skipUnless(BINDING_PERMISSIONS, "POSIX permissions, non-root")
    def test_custom_pin_the_core_cannot_resolve_stops_and_accepts_the_flag(self):
        self.local_default.mkdir(parents=True)
        locked = self.base / "locked"
        self.secret_state(locked / "state")
        self.pin(locked / "state")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o700)
        self.refused("runtime_state_not_found_use_state")
        self.assert_keeps_the_secret("--state", self.secret_state(self.state))

    @unittest.skipUnless(LINKS, "symlinks")
    def test_a_looping_pin_stops(self):
        self.local_default.mkdir(parents=True)
        loop = self.base / "loop"
        loop.symlink_to(loop)
        self.pin(loop)
        self.refused("runtime_state_not_found_use_state")

    def test_a_secret_list_that_cannot_be_parsed_stops_before_output(self):
        state = self.secret_state(self.state).resolve()
        self.pin(state)
        patterns = state / "secret-patterns.txt"
        patterns.write_text("abc\n", encoding="utf-8")  # below the core's 4-character minimum
        self.refused("secret_patterns_invalid")
        patterns.unlink()
        patterns.mkdir()
        self.refused("secret_patterns_invalid")
        patterns.rmdir()
        # No list at all in the pinned state is the user's choice: the export runs.
        self.ozet()

    @unittest.skipUnless(BINDING_PERMISSIONS, "POSIX permissions, non-root")
    def test_a_secret_list_that_cannot_be_read_stops_before_output(self):
        state = self.secret_state(self.state).resolve()
        self.pin(state)
        patterns = state / "secret-patterns.txt"
        # Python 3.12+ Path.exists() reads an unsearchable folder as "no file": no custom list.
        for path, locked, normal in ((patterns, 0, 0o600), (state, 0o600, 0o700)):
            with self.subTest(path=path.name):
                os.chmod(path, locked)
                try:
                    self.refused("secret_patterns_unreadable")
                finally:
                    os.chmod(path, normal)

    def test_broken_files_are_named_without_leaking_contents(self):
        policy, pin = self.vault / ".beyin-remote.json", self.vault / ".beyin-runtime.json"
        pins = (b'{"state": "a", "state": "b"}', b'{"state": 5}', b"[]")
        # Reach the decoder below the 64 KiB config limit.
        extra = {pin: pins, self.config: (b"[" * 30000 + b"]" * 30000,)}
        for path, code, args in ((self.config, r"config_\w+", ("--config", self.config)),
                                 (policy, "remote_policy_invalid", ()), (pin, "runtime_pin_invalid", ()),
                                 (pin, "runtime_pin_invalid", ("--state", self.secret_state(self.state)))):
            def check():
                info = self.refused(code, *args)
                self.assertNotIn("gizli-metin", json.dumps(info))
                return info["mesaj"]
            broken_json(self, path, check, b'["gizli-metin"]', *extra.get(path, ()))

class AyristirTest(WebKopruCase):
    def test_a_folder_of_answers_is_read_with_docs_escapes_and_secrets_masked(self):
        gelen = self.base / "gelen"
        gelen.mkdir()
        (gelen / "a-clean.md").write_text(
            "[BEYIN-NOTU]\ntarih: 2026-12-11\nproje: Demo\ntur: karar\nbaslik: Yeni proje: Beyin v4\nozet:\n"
            "- Ilk madde\n  devam satiri\n- Ikinci madde\nkararlar:\n- Karar A\nsonraki_adim: Adim 1\n"
            "ilgili_not: ornek-urun\n[/BEYIN-NOTU]\n", encoding="utf-8")
        (gelen / "b-gdocs.md").write_text(
            r"\[BEYIN-NOTU\] tarih: 2026-12-11 proje: OSS tur: durum baslik: PR \#42 ozet:"
            + "\n- FastAPI \\+ PostgreSQL (ghp_1234567890abcdefghij1234567890123456)\n"
            + r"kararlar: - yok sonraki\_adim: Takip et ilgili\_not: yok \[/BEYIN-NOTU\]", encoding="utf-8")
        block = "[BEYIN-NOTU]\nbaslik: Şehir\nozet: Ölçüm günü\n[/BEYIN-NOTU]\n"
        (gelen / "c-ansi.md").write_bytes(block.encode("cp1254"))
        (gelen / "d-bom.md").write_bytes(block.encode("utf-8-sig"))
        for name in ("e-karar.docx", "f-karar.gdoc", "desktop.ini", ".DS_Store"):
            (gelen / name).write_text("{}", encoding="utf-8")
        (gelen / "g-duz.md").write_text("Vana kararı: B teklifi seçildi.\n", encoding="utf-8")  # saved without the block
        (gelen / "Islendi").mkdir()
        args = ("ayristir", "--dir", gelen, "--vault", self.vault)
        self.assertIn("4 atlandı", self.run_cli(*args).stdout)
        result = self.run_cli(*args, "--json", process=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        info = json.loads(result.stdout)
        self.assertEqual((info["status"], info["count"], info["secrets_redacted"]), ("ok", 3, 1))
        self.assertEqual({item["file"]: item["reason"] for item in info["skipped_files"]},
                         {"c-ansi.md": "invalid_utf8", "e-karar.docx": "unsupported_type",
                          "f-karar.gdoc": "unsupported_type", "g-duz.md": "no_block"})
        first, second, third = info["notes"]
        self.assertEqual((first["proje"], first["baslik"], first["ozet"], first["trust"]),
                         ("Demo", "Yeni proje: Beyin v4", ["Ilk madde devam satiri", "Ikinci madde"], "untrusted"))
        self.assertEqual((second["baslik"], second["sonraki_adim"], second["trust"]),
                         ("PR #42", "Takip et", "untrusted"))
        self.assertNotIn("ghp_123456", json.dumps(second))
        self.assertEqual((third["kaynak"], third["baslik"]), ("d-bom.md", "Şehir"))

    def test_a_block_that_cannot_be_read_is_reported(self):
        good = "[BEYIN-NOTU]\nbaslik: Sağlam\nozet: Tam geldi\n[/BEYIN-NOTU]\n"
        cut = "[BEYIN-NOTU]\ntarih: 2026-12-24\nbaslik: Yarım\nozet: Cevap burada kesil"
        for text, count, left_out in (
            (good + cut, 1, ["unclosed_block"]),
            ("[BEYIN-NOTU]\n[/BEYIN-NOTU]\n" + good, 1, ["unreadable_block"]),
            (cut.replace("[BEYIN-NOTU]", r"\[BEYIN-NOTU\]"), 0, ["unclosed_block"]),
            # The spellings that a closed block may have, cut short.
            ("[BEYIN-NOTU]\n**Tarih:** 2026-12-24\n**Özet:** Cevap burada kesil", 0, ["unclosed_block"]),
            ("[BEYIN-NOTU]\n**Tarih**: 2026-12-24\nÖzet: Cevap", 0, ["unclosed_block"]),
            ("[BEYIN-NOTU]\n• Başlık: Vana\n• Özet: Cevap", 0, ["unclosed_block"]),
            ("> [BEYIN-NOTU]\n> tarih: 2026-12-24\n> ozet: Cevap", 0, ["unclosed_block"]),
            # Prose that only names the tag is no lost note.
            ("Notlar [BEYIN-NOTU] bloğu içinde gelir.\n\n" + good.replace("\n", "\r\n"), 1, []),
            (good + "\nBaşka [BEYIN-NOTU] yok.\n", 1, []),
            # A field given twice is refused, on lines of its own as on one line.
            ("[BEYIN-NOTU]\ntarih: 2026-12-11\nproje: Ilk\nproje: Ikinci\nbaslik: Test\n[/BEYIN-NOTU]\n", 0,
             ["duplicate_field"]),
            ("[BEYIN-NOTU] tarih: 2026-12-11 proje: A proje: B baslik: X [/BEYIN-NOTU]", 0, ["unreadable_block"]),
        ):
            with self.subTest(text=text):
                info = self.ayristir(text)
                self.assertEqual((info["count"], info["skipped_files"]),
                                 (count, [{"file": "gelen.md", "reason": reason} for reason in left_out]))

    def test_an_escaped_block_on_several_lines_keeps_colons_and_continuations(self):
        found = self.ayristir(r"\[BEYIN-NOTU\]" + "\ntarih: 2026-12-11\nproje: Multi\nbaslik: Yeni kararlar: taslak\n"
                              "ozet:\n- Satir bir\n  devam\n" + r"\[/BEYIN-NOTU\]")["notes"]
        self.assertEqual([(note["baslik"], note["ozet"]) for note in found],
                         [("Yeni kararlar: taslak", ["Satir bir devam"])])

    def test_tabs_after_list_markers_start_new_summary_and_decision_items(self):
        for mark in ("-", "*"):
            with self.subTest(mark=mark):
                block = (f"baslik: Sera\nozet: {mark}\tİlk madde\n{mark}\tİkinci madde\n"
                         f"  devam satırı\nkararlar:\n{mark}\tVana al\n{mark}\t\tPompayı değiştirme\n")
                self.assertEqual(self.fields(block, "ozet", "kararlar"),
                                 [(["İlk madde", "İkinci madde devam satırı"], ["Vana al", "Pompayı değiştirme"])])

    def test_list_markers_without_whitespace_stay_in_the_text(self):
        block = "baslik: Ölçüm\nozet:\n- Sıcaklık\n-5 derece\n*önemli*\n-\tTekrar ölç\n"
        self.assertEqual(self.fields(block, "ozet"), [(["Sıcaklık -5 derece *önemli*", "Tekrar ölç"],)])

    def test_list_items_and_fields_with_the_same_name(self):
        date = "tarih: 2026-12-24\n"
        head = date + "proje: Sera\nozet:\n"
        bullets = "- " + head.rstrip().replace("\n", "\n- ") + "\n"
        stars = bullets.replace("- ", "* ")
        next_step = "sonraki_adim: Sipariş\n"
        item = "Proje: ikinci aşama"
        for block, project, summary, decisions, step in (
                (head + "- Bir\n- TARİH: 5 Ocak\n- İki\nkararlar:\n- Üç\n",
                 "Sera", ["Bir", "TARİH: 5 Ocak", "İki"], ["Üç"], None),
                (head + "- Bir\n- Sonraki_adim: ekip\nkararlar:\n- Tarih: Ocak\n" + next_step,
                 "Sera", ["Bir", "Sonraki_adim: ekip"], ["Tarih: Ocak"], "Sipariş"),
                (bullets + "- Bir\n- " + next_step, "Sera", ["Bir"], None, "Sipariş"),
                (date + "ozet:\n- Kararlar:\n- Proje: Sera\nkararlar:\n- Bir\n",
                 None, ["Kararlar:", "Proje: Sera"], ["Bir"], None),
                (bullets + f"- Bir\n- {item}\n- kararlar:\n- Tarih: Ocak\n- " + next_step,
                 "Sera", ["Bir", item], ["Tarih: Ocak"], "Sipariş")):
            with self.subTest(block=block):
                self.assertEqual(self.fields(block, "proje", "ozet", "kararlar", "sonraki_adim"),
                                 [(project, summary, decisions, step)])
        for prefix in (head, date + "- proje: Sera\n- ozet:\n"):
            self.assertEqual(self.fields(prefix + "- Bir\n- kararlar: Vana\n- " + next_step,
                                         "ozet", "kararlar", "sonraki_adim"), [(["Bir"], ["Vana"], "Sipariş")])
        for mark in ("  * ", "* ", "- "):
            block = stars + f"{mark}Bir\n{mark}{item}\n* " + next_step
            self.assertEqual(self.fields(block, "proje", "ozet", "sonraki_adim"), [("Sera", ["Bir", item], "Sipariş")])
        for prefix in (head, bullets):
            self.assertEqual(self.fields(prefix + "* Kararlar: yarın\n* Tarih: Ocak\n* Tur: iki\n", "ozet"),
                             [(["Kararlar: yarın", "Tarih: Ocak", "Tur: iki"],)])
        for block in ("TARİH: 2026-12-25\n" + head + "- Bir\n", head + "- Bir\nproje: B\n",
                      bullets + "- Bir\n- tarih: 2026-12-25\n- proje: Depo\n- ozet:\n- Raf\n"):
            self.assertEqual(self.notes(block), [], block)

    def test_turkish_fields_survive_unicode_line_and_paragraph_separators(self):
        lines = ("Tarih: 2026-12-24", "Proje: Sera", "Tür: karar", "Başlık: Vana seçimi", "Özet:",
                 "- İki teklif alındı", "- Fiyatlar karşılaştırıldı", "Kararlar:", "- B teklifi seçildi")
        names = ("tarih", "proje", "tur", "baslik", "ozet", "kararlar")
        want = ("2026-12-24", "Sera", "karar", "Vana seçimi", ["İki teklif alındı", "Fiyatlar karşılaştırıldı"],
                ["B teklifi seçildi"])
        for separator in ("\n", "\u2028", "\u2029"):
            with self.subTest(separator=repr(separator)):
                self.assertEqual(self.fields(separator.join(lines), *names), [want])
                whole = self.ayristir(separator.join(("[BEYIN-NOTU]", *lines, "[/BEYIN-NOTU]")))["notes"]
                self.assertEqual([tuple(note.get(name) for name in names) for note in whole], [want])

    def test_field_names_written_in_turkish_or_bold_are_read(self):
        names = ("tarih", "proje", "tur", "baslik", "ozet", "kararlar", "sonraki_adim", "ilgili_not")
        want = ("2026-12-24", "Sera", "karar", "Vana seçimi", ["İki teklif alındı", "Tarih: 5 Ocak"], ["B teklifi"],
                "Sipariş ver", "Bütçe")
        plain = ("tarih: 2026-12-24\nproje: Sera\ntür: karar\nbaşlık: Vana seçimi\nözet:\n- İki teklif alındı\n"
                 "- Tarih: 5 Ocak\nkararlar:\n- B teklifi\nsonraki adım: Sipariş ver\nilgili not: Bütçe\n")
        fields = r"(?m)^(tarih|proje|tür|başlık|özet|kararlar|sonraki adım|ilgili not):"

        def capital(match):
            return match[0].replace("i", "İ", 1) if match[0][0] == "i" else match[0].capitalize()

        for name, block in (("turkish", plain), ("capital", re.sub(fields, capital, plain)),
                            ("bold", re.sub(fields, r"**\1:**", plain)), ("bullets", plain.replace("- ", "• "))):
            with self.subTest(name=name):
                self.assertEqual(self.fields(block, *names), [want])
        one_line = " ".join(plain.replace("- Tarih: 5 Ocak", "- Tarihi 5 Ocak").split("\n"))
        self.assertEqual(self.fields(one_line, *names),
                         [(*want[:4], ["İki teklif alındı", "Tarihi 5 Ocak"], *want[5:])])
        self.assertEqual(self.fields("- tarih: 2026-12-24\n- proje: Sera\n- ozet:\n- Sonraki adım: ölçüm\n"
                                     "- sonraki_adim: Sipariş ver\n", "ozet", "sonraki_adim"),
                         [(["Sonraki adım: ölçüm"], "Sipariş ver")])
        self.assertEqual(self.fields("**Tarih: 2026-12-24**\n**Başlık: Vana**\n**Özet: iyi**\n",
                                     "tarih", "baslik", "ozet"), [("2026-12-24", "Vana", ["iyi"])])

    def test_words_of_the_text_that_look_like_another_spelling_of_a_field_stay_text(self):
        head = "tarih: 2026-12-24\nproje: Sera\ntur: karar\nbaslik: Vana\n"
        want = dict(tarih="2026-12-24", proje="Sera", tur="karar", baslik="Vana", kaynak="gelen.md", trust="untrusted")
        for block, fields in (
                (head + "ozet:\nToplantı yapıldı.\nSonraki adım: vana.\nkararlar:\n- x\nSonraki adım: sipariş\n",
                 dict(ozet=["Toplantı yapıldı. Sonraki adım: vana."], kararlar=["x Sonraki adım: sipariş"])),
                ("Tarih: 2026-12-24\nProje: Sera\nTür: karar\nBaşlık: Vana\nÖzet:\nSayfa düzenlendi.\n"
                 "Başlık: büyük olsun.\nKararlar:\n- x\n",
                 dict(ozet=["Sayfa düzenlendi. Başlık: büyük olsun."], kararlar=["x"])),
                ("- tarih: 2026-12-24\n- proje: Sera\n- ozet:\n- Tür: domates seçildi\n- Başlık: kısa olsun\n"
                 "- kararlar:\n- x\n",
                 dict(tur=None, baslik=None, ozet=["Tür: domates seçildi", "Başlık: kısa olsun"], kararlar=["x"])),
                ("tarih: 2026-12-24 proje: Sera baslik: Vana ozet: Bakılan tür: domates ve biber kararlar: - x",
                 dict(tur=None, ozet=["Bakılan tür: domates ve biber"], kararlar=["x"])),
                *((f"tarih: 2026-12-24{end}proje: Sera, tür: cam{end}baslik: Yeni özet: kısa{end}kararlar: - x{end}",
                   dict(proje="Sera, tür: cam", tur=None, baslik="Yeni özet: kısa", kararlar=["x"])) for end in " \n"),
                ("biçimini anlatayım.\nBaşlık: kısa yaz.\nÖzet: iki cümle yaz.\n", None)):
            with self.subTest(block=block):
                found = [] if fields is None else [{k: v for k, v in {**want, **fields}.items() if v is not None}]
                self.assertEqual(self.notes(block), found)

    def test_a_block_given_again_after_a_cut_off_answer_is_read(self):
        self.assertEqual(
            self.fields("tarih: 2026-12-24\nproje: Sera\nozet:\n- İki tek\n\nYanıt kesildi, yeniden:\n\n"
                        "[BEYIN-NOTU]\ntarih: 2026-12-24\nproje: Sera\nozet:\n- İki teklif alındı\n", "proje", "ozet"),
            [("Sera", ["İki teklif alındı"])])
        # A line of the text that only begins with the mark cuts nothing off.
        for head in ("tarih: 2026-12-24\nproje: Sera\ntur: karar\nbaslik: Şablon\n",
                     "tarih: 2026-12-24\nproje: Sera\n"):
            self.assertEqual(
                self.fields(head + "ozet:\n- Şablon düzeltildi\n[BEYIN-NOTU] bloğu artık tek satır olabilir.\n"
                            "kararlar:\n- a\n", "proje", "ozet", "kararlar"),
                [("Sera", ["Şablon düzeltildi [BEYIN-NOTU] bloğu artık tek satır olabilir."], ["a"])])

    def test_a_block_inside_a_list_step_or_a_quote_is_read(self):
        lines = ("[BEYIN-NOTU]", "tarih: 2026-12-24", "proje: Sera", "ozet:", "- İki teklif - biri pahalı",
                 "- Proje: ikinci aşama", "sonraki_adim: Sipariş ver", "[/BEYIN-NOTU]")
        for mark in ("   ", "> "):
            with self.subTest(mark=mark):
                found = self.ayristir("1. Kopyala:\n\n" + "".join(mark + line + "\n" for line in lines))["notes"]
                self.assertEqual([(n["tarih"], n["proje"], n["ozet"], n["sonraki_adim"]) for n in found],
                                 [("2026-12-24", "Sera", ["İki teklif - biri pahalı", "Proje: ikinci aşama"],
                                   "Sipariş ver")])


class DotBulletTest(WebKopruCase):
    HEAD = "tarih: 2026-12-24\nproje: Sera\ntur: karar\nbaslik: Vana\n"
    HEAD_TR = "tarih: 2026-12-24\nproje: Sera\ntür: karar\nbaşlık: Vana\n"

    def bullet_notes(self, block):
        return self.ayristir("[BEYIN-NOTU]\n" + block + "\n[/BEYIN-NOTU]\n")["notes"]

    def test_a_dot_bullet_is_a_list_item_like_a_dash(self):
        notes = self.bullet_notes(self.HEAD + "ozet:\n• Bir\n• İki\nkararlar:\n• Üç\n")
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["ozet"], ["Bir", "İki"])
        self.assertEqual(notes[0]["kararlar"], ["Üç"])

    def test_the_same_list_reads_the_same_whatever_the_field_names_are_spelled(self):
        for head in (self.HEAD, self.HEAD_TR):
            with self.subTest(head=head):
                notes = self.bullet_notes(head + "ozet:\n• Bir\n• İki\n")
                self.assertEqual(len(notes), 1)
                self.assertEqual(notes[0]["ozet"], ["Bir", "İki"])

    def test_a_dot_bullet_in_front_of_a_field_is_a_field(self):
        notes = self.bullet_notes("• tarih: 2026-12-24\n• proje: Sera\n• tur: karar\n"
                                  "• baslik: Vana\n• ozet:\n• Bir\n")
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]["baslik"], notes[0]["ozet"]), ("Vana", ["Bir"]))


if __name__ == "__main__":
    unittest.main()
