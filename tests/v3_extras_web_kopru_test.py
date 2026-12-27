"""extras/web-kopru is an optional, standalone pack that delegates privacy, trust,
remote-policy, and secret-scanning decisions directly to beyin_v3 core modules.

Tests verify:
- Skill import and isolated (-I -B) execution of the imported copy
- Core frontmatter privacy/trust gates (YAML comments, lists, JSON case/dups, unterminated, BOM/CRLF)
- .beyin-remote.json fail-closed policy (NFC + Turkish İ/ı, duplicate keys, dangling symlink, existing output preserved)
- v3.25.1 secret threshold (secret-bearing notes skipped; normal prose preserved)
- Closed JSON-frontmatter tasks excluded; Kapanan konular & Önceki oturumlar trimmed
- Path safety (NUL, ADS ':', non-.md, symlink in ek_notlar / --out parent / --file)
- [BEYIN-NOTU] parser (colons in values, multiline continuations, Google Docs escapes, trust: untrusted)
- kontrol exit codes on valid vs missing/invalid --config
"""

import importlib.util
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

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/web-kopru"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def links_supported():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / "a", Path(tmp) / "b")
            return True
        except (OSError, NotImplementedError):
            return False


LINKS = links_supported()


def make_vault(base: Path) -> Path:
    vault = base / "vault"
    comp = vault / "🔮 850-Companion"
    comp.mkdir(parents=True, exist_ok=True)
    (vault / "knowledge" / "concepts").mkdir(parents=True, exist_ok=True)
    (vault / "tasks").mkdir(parents=True, exist_ok=True)

    (comp / "Core.md").write_bytes(b"\xef\xbb\xbf# Core\r\nKullanici: Demo Test\r\nNormal metin: Bearer token ornegi.\r\n")
    (comp / "Kurallar.md").write_text("# Kurallar\n- Kural bir\n", encoding="utf-8")
    (comp / "Threads.md").write_text(
        "# Threads\n\n## Active Threads\n**Aktif Konu.** Devam ediyor.\n\n## Kapanan konular\n**Kapali Konu.** Gorunmemeli.\n",
        encoding="utf-8",
    )
    (comp / "Last-Session.md").write_text(
        "# Son oturum\n\n## 2026-12-10 · Demo\nYeni karar.\n\n## Önceki oturumlar\nArsiv linki gorunmemeli.\n",
        encoding="utf-8",
    )
    (vault / "knowledge" / "index.md").write_text(
        "# Bilgi dizini\n- [[ornek-urun|Ornek Urun]]\n", encoding="utf-8"
    )
    (vault / "knowledge" / "concepts" / "ornek-urun.md").write_text(
        "---\nkind: fact\nvisibility: internal\n---\n# Ornek Urun\nAcik urun ozeti.\n",
        encoding="utf-8",
    )
    (vault / "tasks" / "t-open.md").write_text(
        "---\nstatus: open\n---\n# Acik Gorev\n", encoding="utf-8"
    )
    (vault / "tasks" / "t-done-json.md").write_text(
        '---\n{"status": "done", "kind": "task"}\n---\n# JSON Biten Gorev\n', encoding="utf-8"
    )
    return vault


class WebKopruPackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vault = make_vault(self.base)

    def run_cli(self, *args, script: Path | None = None, ok=True):
        target = script or (PACK / "web_kopru.py")
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(target), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=inherited_env(),
            timeout=30,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def test_pack_structure_import_and_imported_execution(self):
        for fname in ("SKILL.md", "README.md", "web_kopru.py", "WEB-AI-TALIMATI.md", "kopru-config.example.json"):
            self.assertTrue((PACK / fname).is_file(), f"missing {fname}")
        skills = load("v3_skills_web_kopru", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
        state = self.base / "state"
        state.mkdir()
        result = skills.import_skill(self.vault, state, PACK, mode="copy")
        self.assertEqual(result["conflicts"], [])
        for side in (".agents", ".claude"):
            self.assertTrue((self.vault / side / "skills/web-kopru/SKILL.md").is_file(), side)
        # Copy core scripts into vault to verify imported script works standalone in an installed vault
        core_dst = self.vault / ".claude" / "scripts"
        core_dst.mkdir(parents=True, exist_ok=True)
        for src_mod in (ROOT / "template/.claude/scripts").glob("beyin_v3*.py"):
            (core_dst / src_mod.name).write_bytes(src_mod.read_bytes())
        imported_script = self.vault / ".agents/skills/web-kopru/web_kopru.py"
        res = self.run_cli("kontrol", "--vault", str(self.vault), "--json", script=imported_script)
        self.assertEqual(json.loads(res.stdout)["status"], "ok")

    def test_ozet_basic_bom_crlf_trimming_json_tasks_and_extras(self):
        cfg = self.base / "kopru-config.json"
        cfg.write_text(json.dumps({"ek_notlar": ["knowledge/concepts/ornek-urun.md"]}), encoding="utf-8")
        out = self.base / "out" / "BEYIN-OZET.md"
        res = self.run_cli("ozet", "--vault", str(self.vault), "--config", str(cfg), "--out", str(out), "--json")
        info = json.loads(res.stdout)
        self.assertEqual(info["status"], "written")
        text = out.read_text(encoding="utf-8")
        self.assertIn("Kullanici: Demo Test", text)
        self.assertIn("Bearer token ornegi.", text)  # normal prose preserved
        self.assertIn("Aktif Konu.", text)
        self.assertNotIn("Kapali Konu.", text)  # ## Kapanan konular trimmed
        self.assertIn("Yeni karar.", text)
        self.assertNotIn("Arsiv linki gorunmemeli.", text)
        self.assertIn("Acik Gorev", text)
        self.assertNotIn("JSON Biten Gorev", text)
        self.assertIn("Acik urun ozeti.", text)
        self.assertFalse((PACK / "__pycache__").exists())

    def test_ozet_leaves_out_closed_topics_and_old_sessions_under_every_heading_the_core_knows(self):
        comp = self.vault / "🔮 850-Companion"
        out = self.base / "BEYIN-OZET.md"
        threads = {
            **{h: f"# Threads\n\n## Active Threads\nAKTIF\n\n{h}\nESKI\n" for h in (
                "## Closed", "## Closed Threads", "## Kapanan", "## Kapanma", "## Kapananlar", "## Kapalı konular", "## KAPALI")},
            "closed first": "# Threads\n\n## Closed Threads\nESKI\n\n## Active Threads\nAKTIF\n",
            # A fence that never closes, or opened on a list line, must not hide the heading and let closed topics out.
            "unclosed fence": "# Threads\n\n## Active Threads\nAKTIF\n```bash\nls\n\n## Closed Threads\nESKI\n",
            "list fence": "# Threads\n\n## Active Threads\nAKTIF\n- ```bash\n  ls\n  ```\n\n## Closed Threads\nESKI\n",
            "two spaces": "# Threads\n\n## Active Threads\nAKTIF\n\n##  Closed Threads\nESKI\n",
            "tab": "# Threads\n\n## Active Threads\nAKTIF\n\n##\tKapanan konular\nESKI\n",
            "to be closed": "# Threads\n\n## Kapanması gereken işler\nAKTIF\n\n## Kapanan\nESKI\n",
            "no active heading": "# Threads\n\nAKTIF\n\n## Kapananlar\nESKI\n",
        }
        for name, text in threads.items():
            with self.subTest(threads=name):
                (comp / "Threads.md").write_text(text, encoding="utf-8")
                self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out))
                written = out.read_text(encoding="utf-8")
                self.assertIn("AKTIF", written)
                self.assertNotIn("ESKI", written)
        sessions = {
            **{h: f"# Son oturum\n\n## 2026-12-10 · Demo\nYENI\n\n{h}\nESKI\n" for h in (
                "## Previous", "## Previous Sessions", "## Önceki", "## Önceki kartlar", "## Onceki oturumlar")},
            "list fence": "# Son oturum\n\n## 2026-12-10 · Demo\nYENI\n- ```bash\n  ls\n  ```\n\n## Previous\nESKI\n",
            "tab": "# Son oturum\n\n## 2026-12-10 · Demo\nYENI\n\n##\tÖnceki oturumlar\nESKI\n",
        }
        (comp / "Threads.md").write_text("# Threads\n", encoding="utf-8")
        for name, text in sessions.items():
            with self.subTest(sessions=name):
                (comp / "Last-Session.md").write_text(text, encoding="utf-8")
                self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out))
                written = out.read_text(encoding="utf-8")
                self.assertIn("YENI", written)
                self.assertNotIn("ESKI", written)

    def test_ozet_leaves_out_parked_topics_under_every_heading_the_core_knows(self):
        comp = self.vault / "🔮 850-Companion"
        out = self.base / "BEYIN-OZET.md"
        parked_cases = {
            **{
                h: f"# Threads\n\n## Active Threads\nAKTIF\n\n{h}\nPARKTA\n\n## Closed Threads\nKAPALI\n"
                for h in ("## Beklemede", "## BEKLEMEDE", "## Parked", "## On hold", "## Beklemede olan konular")
            },
            "parked first": "# Threads\n\n## Beklemede\nPARKTA\n\n## Active Threads\nAKTIF\n\n## Closed Threads\nKAPALI\n",
            "no active heading": "# Threads\n\nAKTIF\n\n## Beklemede\nPARKTA\n\n## Closed Threads\nKAPALI\n",
        }
        for name, text in parked_cases.items():
            with self.subTest(parked=name):
                (comp / "Threads.md").write_text(text, encoding="utf-8")
                self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out))
                written = out.read_text(encoding="utf-8")
                self.assertIn("AKTIF", written)
                self.assertNotIn("PARKTA", written)
                self.assertNotIn("KAPALI", written)
        (comp / "Threads.md").write_text(
            "# Threads\n\n## Active Threads\nAKTIF\n\n## Bekleyen işler\nYAPILACAK\n\n## Closed Threads\nKAPALI\n",
            encoding="utf-8",
        )
        self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out))
        written = out.read_text(encoding="utf-8")
        self.assertIn("AKTIF", written)
        self.assertIn("YAPILACAK", written)
        self.assertNotIn("KAPALI", written)

    def test_ozet_reports_an_extra_note_that_does_not_exist(self):
        cfg = self.base / "kopru-config.json"
        cfg.write_text(json.dumps({"ek_notlar": ["knowledge/concepts/ornek-urnu.md",
                                                 "knowledge/concepts/ornek-urun.md"]}), encoding="utf-8")
        res = self.run_cli("ozet", "--vault", str(self.vault), "--config", str(cfg), "--dry-run", "--json")
        info = json.loads(res.stdout)
        self.assertEqual(info["skipped"], [{"source": "knowledge/concepts/ornek-urnu.md", "reason": "not_found"}])
        self.assertIn("knowledge/concepts/ornek-urun.md", info["included"])
        # A fixed source that is simply absent is normal and stays unreported.
        (self.vault / "🔮 850-Companion" / "Kurallar.md").unlink()
        cfg.write_text("{}", encoding="utf-8")
        res = self.run_cli("ozet", "--vault", str(self.vault), "--config", str(cfg), "--dry-run", "--json")
        self.assertEqual(json.loads(res.stdout)["skipped"], [])

    def test_ayristir_reports_a_block_without_its_closing_tag(self):
        good = "[BEYIN-NOTU]\nbaslik: Sağlam\nozet: Tam geldi\n[/BEYIN-NOTU]\n"
        cut = "[BEYIN-NOTU]\ntarih: 2026-12-24\nbaslik: Yarım\nozet: Cevap burada kesil"
        for text, count, reasons in (
            (good + cut, 1, ["unclosed_block"]),
            (cut.replace("[BEYIN-NOTU]", r"\[BEYIN-NOTU\]"), 0, ["unclosed_block"]),
            # Prose that only names the tag is no lost note.
            ("Notlar [BEYIN-NOTU] bloğu içinde gelir.\n\n" + good.replace("\n", "\r\n"), 1, []),
            (good + "\nBaşka [BEYIN-NOTU] yok.\n", 1, []),
        ):
            with self.subTest(text=text):
                gelen = self.base / "gelen.md"
                gelen.write_bytes(text.encode("utf-8"))
                res = self.run_cli("ayristir", "--file", str(gelen), "--vault", str(self.vault), "--json")
                info = json.loads(res.stdout)
                self.assertEqual([item["reason"] for item in info["skipped_files"]], reasons)
                self.assertEqual(info["count"], count)

    def test_ozet_ends_at_a_decomposed_heading_and_still_refuses_what_the_core_refuses(self):
        comp = self.vault / "🔮 850-Companion"
        text = "# Son oturum\n\n## 2026-12-10 · Demo\nYeni karar.\n\n## Önceki oturumlar\nEski kart.\n"
        (comp / "Last-Session.md").write_text(unicodedata.normalize("NFD", text), encoding="utf-8")
        # The core refuses a decomposed property name that says private, so such a note stays here.
        (comp / "Kurallar.md").write_text(unicodedata.normalize("NFD", "---\nözel: evet\n---\n# Kurallar\nUnreadable.\n"),
                                          encoding="utf-8")
        out = self.base / "OZET.md"
        self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out))
        content = out.read_text(encoding="utf-8")
        self.assertIn("Yeni karar.", content)
        self.assertNotIn("Eski kart.", content)
        self.assertNotIn("Unreadable.", content)

    def test_ozet_task_line_title_and_status_follow_the_core(self):
        # A shell comment in a code block is not the task's heading, and an explicit title wins.
        (self.vault / "tasks" / "kurulum.md").write_text(
            "---\nstatus: open\n---\nAdimlar:\n```bash\n# paketleri kur\nnpm ci\n```\n", encoding="utf-8")
        (self.vault / "tasks" / "fatura.md").write_text(
            "---\ntitle: Fatura odemesi\nstatus: open\n---\n# Notlar\nSon gun cuma.\n", encoding="utf-8")
        (self.vault / "tasks" / "bekleyen.md").write_text(
            "---\ndurum: bekliyor\n---\n# Onay Bekleyen\n", encoding="utf-8")
        (self.vault / "tasks" / "arsiv.md").write_text(
            "---\ndurum: Arşivlendi\n---\n# Emekli Gorev\n", encoding="utf-8")
        (self.vault / "tasks" / "sonra.md").write_text(
            "---\nstatus: open\n---\n~~~\n# yorum\n~~~\n# Gercek Baslik\n", encoding="utf-8")
        out = self.base / "out" / "BEYIN-OZET.md"
        self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--json")
        lines = out.read_text(encoding="utf-8").splitlines()
        self.assertIn("- [open] kurulum (`tasks/kurulum.md`)", lines)
        self.assertIn("- [open] Fatura odemesi (`tasks/fatura.md`)", lines)
        self.assertIn("- [open] Gercek Baslik (`tasks/sonra.md`)", lines)
        self.assertIn("- [open] Acik Gorev (`tasks/t-open.md`)", lines)
        # The Turkish durum field is the task's status when status is missing, as the core reads it.
        self.assertIn("- [bekliyor] Onay Bekleyen (`tasks/bekleyen.md`)", lines)
        self.assertNotIn("Emekli Gorev", "\n".join(lines))

    def test_ozet_says_when_the_task_limit_left_files_out(self):
        out = self.base / "out" / "BEYIN-OZET.md"
        for i in range(1, 23):
            task = self.vault / "tasks" / f"t-{i:02}.md"
            task.write_text(f"---\nstatus: open\n---\n# Gorev {i}\n", encoding="utf-8")
            os.utime(task, (4_000_000_000 - i, 4_000_000_000 - i))
        # t-21, t-22 and the open task of the sample vault are older than the first 20.
        left = {f"tasks/{name}.md" for name in ("t-21", "t-22", "t-open")}
        info = json.loads(self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--json").stdout)
        text = out.read_text(encoding="utf-8")
        self.assertEqual(text.count("- [open] "), 20)
        self.assertIn("Daha eski 3 açık görev bu özette yok.", text)
        self.assertEqual({item["source"] for item in info["skipped"] if item["reason"] == "task_limit"}, left)
        for name in left:
            (self.vault / name).unlink()
        info = json.loads(self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--json").stdout)
        text = out.read_text(encoding="utf-8")
        self.assertEqual(text.count("- [open] "), 20)
        self.assertNotIn("Daha eski", text)
        self.assertEqual(info["skipped"], [])

    def test_ozet_lists_tasks_in_subfolders_and_leaves_out_replaced_ones(self):
        """`beyin.py recap` shows the first and drops the second; the summary did the opposite."""
        sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "template/.claude/scripts"))
        from beyin_v3_sync import SyncEngine
        tasks = self.vault / "tasks"
        for name, extra, title in (("Bahçe/etiket-kontrol", "", "Etiketi kontrol et"),
                                   ("Bahçe/2027/sera", "", "Serayi hazirla"),
                                   ("Bahçe/gizli", "visibility: private\n", "GIZLI_KANARYA"),
                                   ("Finans/kira", "", "HASSAS_KANARYA"),
                                   (".taslak/deneme", "", "NOKTA_KANARYA"),
                                   ("eski-teklif", "id: eski-teklif\n", "Eski teklifi gonder"),
                                   ("yeni-teklif", "supersedes: eski-teklif\n", "Yeni teklifi gonder")):
            (tasks / name).parent.mkdir(parents=True, exist_ok=True)
            (tasks / f"{name}.md").write_text(
                f"---\nkind: task\nstatus: active\ntitle: {title}\n{extra}---\nGovde.\n", encoding="utf-8")
        (tasks / "MOC.md").write_text("# HARITA_KANARYA\n", encoding="utf-8")  # `moc --folder tasks` writes it
        state = self.base / "state"
        out = self.base / "out" / "BEYIN-OZET.md"

        def listed():
            self.run_cli("ozet", "--vault", str(self.vault), "--state", str(state), "--out", str(out), "--json")
            text = out.read_text(encoding="utf-8")
            self.assertNotIn("KANARYA", text)
            return set(re.findall(r"^- \[active\] (.+?) \(`", text, re.M))

        state.mkdir()
        # Without an index nothing tells which note replaces which, so both stay, as before.
        both = {"Etiketi kontrol et", "Serayi hazirla", "Eski teklifi gonder", "Yeni teklifi gonder"}
        self.assertEqual(listed(), both)
        SyncEngine(self.vault, state).sync()
        self.assertEqual(listed(), both - {"Eski teklifi gonder"})

    def test_ozet_leaves_out_an_archived_or_replaced_note_and_says_so(self):
        sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "template/.claude/scripts"))
        from beyin_v3_sync import SyncEngine
        rules = next(self.vault.glob("*/Kurallar.md"))
        rules.write_text("---\nid: kural\n---\nPastane yazın satılacak.\n", encoding="utf-8")
        (self.vault / "yeni.md").write_text("---\nvisibility: private\nsupersedes: kural\n---\nPastane kalıyor.\n", encoding="utf-8")
        (self.vault / "eski.md").write_text("---\ndurum: arşiv\nsource: https://example.com\n---\nEski fiyat 10 lira.\n", encoding="utf-8")
        cfg = self.base / "kopru-config.json"
        cfg.write_text(json.dumps({"ek_notlar": ["eski.md"]}), encoding="utf-8")
        state, out = self.base / "state", self.base / "BEYIN-OZET.md"
        state.mkdir()
        SyncEngine(self.vault, state).sync()
        done = self.run_cli("ozet", "--vault", str(self.vault), "--state", str(state), "--config", str(cfg), "--out", str(out), "--json")
        info, text = json.loads(done.stdout), out.read_text(encoding="utf-8")
        for gone in ("Pastane", "Eski fiyat"):
            self.assertNotIn(gone, text)
        self.assertIn("Kullanici: Demo Test", text)
        told = [row["source"] for row in info["skipped"] if row["reason"] == "retired"]
        self.assertEqual(told, [rules.relative_to(self.vault).as_posix(), "eski.md"])
        self.assertFalse(set(told) & set(info["included"]))

    def test_ozet_never_counts_a_hidden_or_closed_task_past_the_limit(self):
        out = self.base / "out" / "BEYIN-OZET.md"
        for i in range(20):
            task = self.vault / "tasks" / f"t-{i:02}.md"
            task.write_text(f"---\nstatus: open\n---\n# Gorev {i}\n", encoding="utf-8")
            os.utime(task, (4_000_000_000 - i, 4_000_000_000 - i))
        (self.vault / "tasks" / "t-open.md").unlink()
        ozet = lambda: json.loads(self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--json").stdout)
        before = ozet()
        for name, extra in (("gizli", "visibility: private\n"), ("yerel", "remote_allowed: false\n")):
            (self.vault / "tasks" / f"{name}.md").write_text(f"---\nstatus: open\n{extra}---\n# {name}\n", encoding="utf-8")
        info = ozet()
        self.assertNotIn("Daha eski", out.read_text(encoding="utf-8"))
        self.assertEqual({item["reason"] for item in info["skipped"]}, {"privacy_or_trust_blocked"})
        self.assertEqual((info["chars"], info["included_count"]), (before["chars"], before["included_count"]))

    def test_ozet_skips_a_note_that_is_not_utf8_and_says_so(self):
        comp = self.vault / "🔮 850-Companion"
        ansi = "# Core\nTürkçe tercih: kısa yaz.\n".encode("cp1254")
        (comp / "Core.md").write_bytes(ansi)
        (self.vault / "tasks" / "t-ansi.md").write_bytes("---\nstatus: open\n---\n# Açık iş\n".encode("cp1254"))
        out = self.base / "ozet.md"
        res = self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--json")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        info = json.loads(res.stdout)
        self.assertEqual(sorted((item["source"], item["reason"]) for item in info["skipped"]),
                         [("tasks/t-ansi.md", "invalid_utf8"), ("🔮 850-Companion/Core.md", "invalid_utf8")])
        written = out.read_text(encoding="utf-8")
        self.assertNotIn("\ufffd", written)
        self.assertIn("Acik Gorev", written)
        self.assertEqual((comp / "Core.md").read_bytes(), ansi)

    def test_ayristir_never_offers_a_note_with_broken_letters(self):
        gelen = self.base / "gelen"
        gelen.mkdir()
        block = "[BEYIN-NOTU]\nbaslik: Şehir\nozet: Ölçüm günü\n[/BEYIN-NOTU]\n"
        (gelen / "ansi.md").write_bytes(block.encode("cp1254"))
        (gelen / "utf8.md").write_bytes(block.encode("utf-8-sig"))
        res = self.run_cli("ayristir", "--dir", str(gelen), "--vault", str(self.vault), "--json")
        info = json.loads(res.stdout)
        self.assertEqual(info["skipped_files"], [{"file": "ansi.md", "reason": "invalid_utf8"}])
        self.assertEqual([(n["kaynak"], n["baslik"]) for n in info["notes"]], [("utf8.md", "Şehir")])

    def test_ozet_task_title_survives_inline_code_nested_fences_and_json_titles(self):
        notes = {
            "satirici": ("```npm ci```\n# Satir Ici\n", "Satir Ici"),
            "icice": ("````md\n```bash\n# yorum\n```\n# hala kod\n````\n# Ic Ice\n", "Ic Ice"),
            "bilgili": ("```\n```js\n# kod\n```\n# Bilgi Metni\n", "Bilgi Metni"),
            "karisik": ("~~~\n```\n# kod\n~~~\n# Karisik Cit\n", "Karisik Cit"),
        }
        for name, (body, _) in notes.items():
            (self.vault / "tasks" / (name + ".md")).write_text("---\nstatus: open\n---\n" + body, encoding="utf-8")
        json_titles = {"kirik": ("Bir\n# Iki", "Bir # Iki"), "liste": (["a"], "H1"), "sayi": (2027, "2027")}
        for name, (value, _) in json_titles.items():
            (self.vault / "tasks" / (name + ".md")).write_text(
                "---\n" + json.dumps({"status": "open", "title": value}) + "\n---\n# H1\n", encoding="utf-8")
        out = self.base / "out" / "BEYIN-OZET.md"
        self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--json")
        lines = out.read_text(encoding="utf-8").splitlines()
        for name, (_, title) in {**notes, **json_titles}.items():
            with self.subTest(note=name):
                self.assertIn(f"- [open] {title} (`tasks/{name}.md`)", lines)

    def test_ozet_core_privacy_trust_and_secret_rejection(self):
        concepts = self.vault / "knowledge" / "concepts"
        (concepts / "yaml-comment.md").write_text("---\nvisibility: private # ozel\n---\nYAML_GIZLI\n", encoding="utf-8")
        (concepts / "json-case.md").write_text('---\n{"Visibility": "private"}\n---\nJSON_GIZLI\n', encoding="utf-8")
        (concepts / "untrusted-list.md").write_text("---\ntrust: no\n---\nGUVENSIZ\n", encoding="utf-8")
        (concepts / "unterminated.md").write_text("---\nvisibility: private\nKAPANMAMIS_FM\n", encoding="utf-8")
        (concepts / "remote-off.md").write_bytes(b"\xef\xbb\xbf---\r\nremote_allowed: false\r\n---\r\nYEREL_BOM\r\n")
        (concepts / "nul.md").write_bytes(b"NUL\x00BYTE")
        (concepts / "pem-secret.md").write_text(
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAtest\n-----END RSA PRIVATE KEY-----\n",
            encoding="utf-8",
        )
        (concepts / "token-secret.md").write_text(
            "Token ghp_1234567890abcdefghij1234567890123456\n",
            encoding="utf-8",
        )
        cfg = self.base / "kopru-config.json"
        cfg.write_text(
            json.dumps(
                {
                    "ek_notlar": [
                        "knowledge/concepts/yaml-comment.md",
                        "knowledge/concepts/json-case.md",
                        "knowledge/concepts/untrusted-list.md",
                        "knowledge/concepts/unterminated.md",
                        "knowledge/concepts/remote-off.md",
                        "knowledge/concepts/nul.md",
                        "knowledge/concepts/pem-secret.md",
                        "knowledge/concepts/token-secret.md",
                        "knowledge/concepts/ads.md:stream",
                        "../outside.md",
                        "knowledge/concepts/not-md.txt",
                        "knowledge/concepts/nul\x00path.md",
                    ]
                }
            ),
            encoding="utf-8",
        )
        out = self.base / "BEYIN-OZET.md"
        res = self.run_cli("ozet", "--vault", str(self.vault), "--config", str(cfg), "--out", str(out), "--json")
        info = json.loads(res.stdout)
        text = out.read_text(encoding="utf-8")
        for forbidden in ("YAML_GIZLI", "JSON_GIZLI", "GUVENSIZ", "KAPANMAMIS_FM", "YEREL_BOM", "MIIEpAIBAAKCAQEAtest", "ghp_123456"):
            self.assertNotIn(forbidden, text)
        reasons = {s["source"]: s["reason"] for s in info["skipped"]}
        self.assertEqual(reasons["knowledge/concepts/pem-secret.md"], "contains_secret")
        self.assertEqual(reasons["knowledge/concepts/token-secret.md"], "contains_secret")
        self.assertEqual(reasons["knowledge/concepts/unterminated.md"], "frontmatter_invalid")
        self.assertEqual(reasons["knowledge/concepts/nul.md"], "nul_byte")
        self.assertEqual(reasons["knowledge/concepts/ads.md:stream"], "invalid_path_or_symlink")
        self.assertEqual(reasons["../outside.md"], "invalid_path_or_symlink")
        self.assertEqual(reasons["knowledge/concepts/not-md.txt"], "invalid_path_or_symlink")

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
                info = json.loads(self.run_cli("ozet", "--vault", str(vault), "--state", str(self.base), "--out", str(out),
                                               "--json", ok=False).stdout)
                check = json.loads(self.run_cli("kontrol", "--vault", str(vault), "--json", ok=False).stdout)
                self.assertEqual(check["companion_found"], expected in folders)
                if expected == "ambiguous_companion":
                    self.assertEqual(info.get("error"), expected)
                else:
                    self.assertEqual(info["included"], [f"{expected}/Core.md"] if expected else [])

    def test_ozet_leaves_out_a_note_that_is_not_utf8(self):
        vault = make_vault(self.base)
        header = "---\nözel: true\nkind: task\nid: t\nrevision: 1\nstatus: active\nowner: a\ntitle: GIZLI_BASLIK\n---\nGIZLI_GOVDE\n"
        (vault / "tasks" / "t.md").write_bytes(header.encode("cp1254"))
        (vault / "knowledge/concepts/n.md").write_bytes(header.encode("cp1254"))
        cfg, out = self.base / "c.json", self.base / "OZET.md"
        cfg.write_text(json.dumps({"ek_notlar": ["knowledge/concepts/n.md"]}), encoding="utf-8")
        info = json.loads(self.run_cli("ozet", "--vault", str(vault), "--config", str(cfg), "--out", str(out), "--json").stdout)
        self.assertNotIn("GIZLI", out.read_text(encoding="utf-8"))
        self.assertEqual([row["reason"] for row in info["skipped"] if row["source"] in ("tasks/t.md", "knowledge/concepts/n.md")],
                         ["invalid_utf8", "invalid_utf8"])

    def test_ozet_remote_policy_turkish_nfc_dup_keys_and_preserves_existing_out(self):
        ozel_dir = self.vault / "Özel"
        ozel_dir.mkdir()
        nfd_file = unicodedata.normalize("NFD", "kaldık.md")
        (ozel_dir / nfd_file).write_text("# Gizli\nTURKCE_GIZLI\n", encoding="utf-8")
        (self.vault / ".beyin-remote.json").write_text(
            json.dumps({"local_only_folders": ["özel"], "local_only_files": ["tasks/t-open.md"]}),
            encoding="utf-8",
        )
        cfg = self.base / "kopru-config.json"
        cfg.write_text(json.dumps({"ek_notlar": [f"Özel/{nfd_file}"]}), encoding="utf-8")
        out = self.base / "BEYIN-OZET.md"
        res = self.run_cli("ozet", "--vault", str(self.vault), "--config", str(cfg), "--out", str(out), "--json")
        text = out.read_text(encoding="utf-8")
        self.assertNotIn("TURKCE_GIZLI", text)
        self.assertNotIn("Acik Gorev", text)

        # Duplicate key in .beyin-remote.json -> fail closed & preserve existing out
        out.write_text("MEVCUT_ICERIK", encoding="utf-8")
        (self.vault / ".beyin-remote.json").write_text(
            '{"local_only_folders": ["Özel"], "local_only_folders": []}', encoding="utf-8"
        )
        bad = self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--json", ok=False)
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(out.read_text(encoding="utf-8"), "MEVCUT_ICERIK")

    def test_ozet_dry_run_writes_nothing(self):
        out = self.base / "should-not-exist.md"
        res = self.run_cli("ozet", "--vault", str(self.vault), "--out", str(out), "--dry-run", "--json")
        info = json.loads(res.stdout)
        self.assertEqual(info["status"], "dry_run")
        self.assertFalse(out.exists())

    def test_homepage_is_left_out_when_a_source_of_its_values_is_not_shareable(self):
        sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "template/.claude/scripts"))
        from beyin_v3_homepages import cell
        from beyin_v3_sync import SyncEngine
        state = self.base / "state"
        proje = self.vault / "projects" / "acme"
        proje.mkdir(parents=True)
        home, maas = proje / "Home.md", proje / "maas.md"
        page = ("---\ntitle: Acme\nworkspace_homepage: true\n---\n# Acme\n\n- Tutar: "
                + cell("projects/acme/maas.md", "maas", "facts.tutar", "TUTAR_KANARYA") + "\n")
        cfg = self.base / "kopru.json"
        cfg.write_text(json.dumps({"ek_notlar": ["projects/acme/Home.md"]}), encoding="utf-8")
        policy = self.vault / ".beyin-remote.json"
        out = self.base / "OZET.md"

        def summary(front="", rule=None, source=True, note="id: maas\n", fact="facts:\n  tutar: TUTAR_KANARYA\n",
                    shown=page, sync=True, after=None):
            home.write_text(shown, encoding="utf-8")
            policy.unlink(missing_ok=True)
            if rule:
                policy.write_text(json.dumps(rule), encoding="utf-8")
            maas.unlink(missing_ok=True)
            if source:
                maas.write_text("---\n" + note + front + fact + "---\nNot.\n", encoding="utf-8")
            if sync:
                SyncEngine(self.vault, state).sync()
            if after:
                after(SyncEngine(self.vault, state))
            out.unlink(missing_ok=True)
            result = self.run_cli("ozet", "--vault", str(self.vault), "--state", str(state), "--config", str(cfg),
                                  "--out", str(out), "--json")
            return out.read_text(encoding="utf-8"), json.loads(result.stdout)

        def restrict_in_the_index(engine):
            record, = [r for r in engine.store._records() if r["id"] == "maas"]
            engine.store.update_task("maas", record["revision"], {"remote_allowed": False})

        def new_value(engine, index_only=True):
            maas.write_text(maas.read_text(encoding="utf-8").replace("TUTAR_KANARYA", "TUTAR_YENI"), encoding="utf-8")
            engine.sync(index_only=index_only)

        self.assertIn("TUTAR_KANARYA", summary()[0])
        text = summary(after=lambda engine: new_value(engine, index_only=False))[0]
        self.assertIn("TUTAR_YENI", text)
        self.assertNotIn("TUTAR_KANARYA", text)
        for case in (dict(front="visibility: private\n"), dict(front="trust: untrusted\n"),
                     dict(front="remote_allowed: false\n"), dict(rule={"local_only_files": ["projects/acme/maas.md"]}),
                     dict(source=False),
                     # The page keeps a value whose source no longer holds it, or is now another note.
                     dict(fact="facts:\n  baska: 1\n"), dict(note="id: yonlendirme\n"),
                     # Values pasted over their cells: the page is still a homepage.
                     dict(front="visibility: private\n", shown=re.sub(r"<!--.*?-->", "", page)),
                     dict(front="visibility: private\n", sync=False),
                     # The index restricts the source although its file does not; the page still shows the old value.
                     dict(after=restrict_in_the_index), dict(after=new_value)):
            with self.subTest(**case):
                text, report = summary(**case)
                self.assertNotIn("TUTAR_KANARYA", text)
                self.assertIn("homepage_source_blocked", json.dumps(report))

    def test_a_receipt_stays_out_once_a_note_it_cites_is_private(self):
        sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "template/.claude/scripts"))
        from beyin_v3_sync import SyncEngine
        state, out, cfg = self.base / "state", self.base / "OZET.md", self.base / "kopru.json"
        note = self.vault / "knowledge" / "Karar.md"
        note.write_text("Karar.\n", encoding="utf-8")
        engine = SyncEngine(self.vault, state)
        engine.sync()
        source = engine.receipt("olay-1", "MAKBUZ_KANARYA karari verildi.", ["knowledge/Karar.md"], "claude")["source"]
        cfg.write_text(json.dumps({"ek_notlar": [source]}), encoding="utf-8")
        for front, shown in (("", True), ("---\nvisibility: private\n---\n", False), ("---\nremote_allowed: false\n---\n", False)):
            with self.subTest(front=front):
                note.write_text(front + "Karar.\n", encoding="utf-8")
                result = self.run_cli("ozet", "--vault", str(self.vault), "--state", str(state), "--config", str(cfg),
                                      "--out", str(out), "--json")
                self.assertEqual("MAKBUZ_KANARYA" in out.read_text(encoding="utf-8"), shown)
                self.assertEqual("receipt_source_blocked" in result.stdout, not shown)
        moved = self.vault / "knowledge" / "Yeni ad.md"
        for place in (note, moved, None):
            with self.subTest(place=place):
                for path in (note, moved):
                    path.unlink(missing_ok=True)
                if place:
                    place.write_text("Karar.\n" if place == note else "---\nprivate: true\n---\nKarar.\n", encoding="utf-8")
                result = self.run_cli("ozet", "--vault", str(self.vault), "--state", str(state), "--config", str(cfg),
                                      "--out", str(out), "--json")
                self.assertEqual("MAKBUZ_KANARYA" in out.read_text(encoding="utf-8"), place == note)
                self.assertEqual("receipt_source_blocked" in result.stdout, place != note)

    def test_a_receipt_of_work_outside_the_vault_is_shared(self):
        name = "receipts/" + hashlib.sha256(b"olay-2").hexdigest() + ".md"
        (self.vault / "receipts").mkdir(exist_ok=True)
        (self.vault / name).write_text(f'---\nkind: receipt\nevent_id: olay-2\nharness: claude\nrefs: ["{name}"]\n---\n'
                                       "External work: site\n\nDIS_KANARYA\n", encoding="utf-8")
        cfg, out = self.base / "kopru.json", self.base / "OZET.md"
        cfg.write_text(json.dumps({"ek_notlar": [name]}), encoding="utf-8")
        result = self.run_cli("ozet", "--vault", str(self.vault), "--config", str(cfg), "--out", str(out), "--json")
        self.assertIn("DIS_KANARYA", out.read_text(encoding="utf-8"), result.stdout + result.stderr)

    def test_a_receipt_that_cites_a_private_file_other_than_a_note_stays_out(self):
        state, out, cfg = self.base / "state", self.base / "OZET.md", self.base / "kopru.json"
        for folder in (state, self.vault / "receipts"):
            folder.mkdir()
        (state / "index.json").write_text(json.dumps({"excluded_dirs": ["arsiv"]}), encoding="utf-8")
        (self.vault / ".beyin-remote.json").write_text(json.dumps({"local_only_folders": ["private"]}), encoding="utf-8")
        name = "receipts/" + hashlib.sha256(b"olay-3").hexdigest() + ".md"
        cfg.write_text(json.dumps({"ek_notlar": [name]}), encoding="utf-8")
        for ref, shown in (("ek/ok.png", True), ("private/sozlesme.pdf", False), ("sifreler/liste.txt", False),
                           ("arsiv/dokum.csv", False)):
            with self.subTest(ref=ref):
                (self.vault / ref).parent.mkdir()
                (self.vault / ref).write_bytes(b"x")
                (self.vault / name).write_text(f'---\nkind: receipt\nevent_id: olay-3\nharness: claude\nrefs: ["{ref}"]\n---\n'
                                               "EK_KANARYA\n", encoding="utf-8")
                result = self.run_cli("ozet", "--vault", str(self.vault), "--state", str(state), "--config", str(cfg),
                                      "--out", str(out), "--json")
                self.assertEqual("EK_KANARYA" in out.read_text(encoding="utf-8"), shown)
                self.assertEqual("receipt_source_blocked" in result.stdout, not shown)

    @unittest.skipUnless(LINKS, "symlinks unavailable")
    def test_symlinks_rejected_for_ek_notlar_policy_out_parent_and_file(self):
        outside = self.base / "outside.md"
        outside.write_text("DISARI_SIR", encoding="utf-8")
        link = self.vault / "knowledge" / "concepts" / "link.md"
        os.symlink(outside, link)
        cfg = self.base / "kopru-config.json"
        cfg.write_text(json.dumps({"ek_notlar": ["knowledge/concepts/link.md"]}), encoding="utf-8")
        out = self.base / "BEYIN-OZET.md"
        res = self.run_cli("ozet", "--vault", str(self.vault), "--config", str(cfg), "--out", str(out), "--json")
        self.assertNotIn("DISARI_SIR", out.read_text(encoding="utf-8"))
        self.assertTrue(any(s["source"] == "knowledge/concepts/link.md" for s in json.loads(res.stdout)["skipped"]))

        # --out under a symlinked parent dir must fail
        real_dir = self.base / "real_dir"
        real_dir.mkdir()
        link_dir = self.base / "link_dir"
        os.symlink(real_dir, link_dir, target_is_directory=True)
        bad_out = self.run_cli("ozet", "--vault", str(self.vault), "--out", str(link_dir / "x.md"), "--json", ok=False)
        self.assertEqual(bad_out.returncode, 1)

        # --file symlink must fail with exit 1
        bad_file = self.run_cli("ayristir", "--file", str(link), "--json", ok=False)
        self.assertEqual(bad_file.returncode, 1)

        # Dangling .beyin-remote.json symlink must fail closed
        os.symlink(self.base / "does-not-exist.json", self.vault / ".beyin-remote.json")
        bad_pol = self.run_cli("ozet", "--vault", str(self.vault), "--dry-run", "--json", ok=False)
        self.assertEqual(bad_pol.returncode, 1)

    def test_ayristir_multiline_colons_continuation_and_google_docs_escaped(self):
        gelen = self.base / "gelen"
        gelen.mkdir()
        (gelen / "a-clean.md").write_text(
            "[BEYIN-NOTU]\n"
            "tarih: 2026-12-11\n"
            "proje: Demo\n"
            "tur: karar\n"
            "baslik: Yeni proje: Beyin v4\n"
            "ozet:\n"
            "- Ilk madde\n"
            "  devam satiri\n"
            "- Ikinci madde\n"
            "kararlar:\n"
            "- Karar A\n"
            "sonraki_adim: Adim 1\n"
            "ilgili_not: ornek-urun\n"
            "[/BEYIN-NOTU]\n",
            encoding="utf-8",
        )
        (gelen / "b-gdocs.md").write_text(
            r"\[BEYIN-NOTU\] tarih: 2026-12-11 proje: OSS tur: durum baslik: PR \#42 ozet:"
            + "\n- FastAPI \\+ PostgreSQL (ghp_1234567890abcdefghij1234567890123456)\n"
            + r"kararlar: - yok sonraki\_adim: Takip et ilgili\_not: yok \[/BEYIN-NOTU\]",
            encoding="utf-8",
        )
        res = self.run_cli("ayristir", "--dir", str(gelen), "--vault", str(self.vault), "--json")
        info = json.loads(res.stdout)
        self.assertEqual(info["status"], "ok")
        self.assertEqual(info["count"], 2)
        self.assertEqual(info["secrets_redacted"], 1)
        first, second = info["notes"]
        self.assertEqual(first["proje"], "Demo")
        self.assertEqual(first["baslik"], "Yeni proje: Beyin v4")
        self.assertEqual(first["ozet"], ["Ilk madde devam satiri", "Ikinci madde"])
        self.assertEqual(first["trust"], "untrusted")
        self.assertEqual(second["baslik"], "PR #42")
        self.assertEqual(second["sonraki_adim"], "Takip et")
        self.assertEqual(second["trust"], "untrusted")
        self.assertNotIn("ghp_123456", json.dumps(second))

        # Single --file mode + human output without --json
        human = self.run_cli("ayristir", "--file", str(gelen / "a-clean.md"), "--vault", str(self.vault))
        self.assertIn("OK: 1 not", human.stdout)

        # Duplicate field in multiline block must be rejected (never silently accepted by single-line fallback)
        (gelen / "c-dup.md").write_text(
            "[BEYIN-NOTU]\ntarih: 2026-12-11\nproje: Ilk\nproje: Ikinci\nbaslik: Test\n[/BEYIN-NOTU]\n",
            encoding="utf-8",
        )
        dup_res = self.run_cli("ayristir", "--file", str(gelen / "c-dup.md"), "--vault", str(self.vault), "--json")
        self.assertEqual(json.loads(dup_res.stdout)["count"], 0)
        # A rejected block is named, so the file is not filed away as processed.
        self.assertEqual(json.loads(dup_res.stdout)["skipped_files"], [{"file": "c-dup.md", "reason": "duplicate_field"}])
        (gelen / "c-bos.md").write_text("[BEYIN-NOTU]\nbaslik: Yalniz\n[/BEYIN-NOTU]\n", encoding="utf-8")
        bad = self.run_cli("ayristir", "--file", str(gelen / "c-bos.md"), "--vault", str(self.vault))
        self.assertIn("0 not ayrıştırıldı", bad.stdout)
        self.assertIn("1 atlandı", bad.stdout)
        self.assertNotIn("atlandı", human.stdout)
        (gelen / "c-bos.md").unlink()
        self.assertEqual(info["skipped_files"], [])

        # Multiline escaped Google Docs block must preserve colons in values and continuations
        (gelen / "d-gdocs-multiline.md").write_text(
            r"\[BEYIN-NOTU\]" + "\n"
            + "tarih: 2026-12-11\n"
            + "proje: Multi\n"
            + "baslik: Yeni kararlar: taslak\n"
            + "ozet:\n"
            + "- Satir bir\n"
            + "  devam\n"
            + r"\[/BEYIN-NOTU\]",
            encoding="utf-8",
        )
        ml_res = self.run_cli("ayristir", "--file", str(gelen / "d-gdocs-multiline.md"), "--vault", str(self.vault), "--json")
        ml_notes = json.loads(ml_res.stdout)["notes"]
        self.assertEqual(len(ml_notes), 1)
        self.assertEqual(ml_notes[0]["baslik"], "Yeni kararlar: taslak")
        self.assertEqual(ml_notes[0]["ozet"], ["Satir bir devam"])

    def test_a_list_item_that_starts_with_a_field_name_stays_in_its_list(self):
        def notes(block):
            source = self.base / "madde.md"
            source.write_text("[BEYIN-NOTU]\n" + block + "[/BEYIN-NOTU]\n", encoding="utf-8")
            res = self.run_cli("ayristir", "--file", str(source), "--vault", str(self.vault), "--json")
            return json.loads(res.stdout)["notes"]

        # A seen field name (proje) and one that comes later (sonraki_adim), as Turkish list items.
        found = notes("tarih: 2026-12-24\nproje: Sera\nbaslik: Vana seçimi\nozet:\n- İki teklif alındı\n"
                      "- Proje: Sera ikinci aşamaya geçti\n- Sonraki_adim: ölçüm ekibi belirleyecek\nkararlar:\n"
                      "- Tarih: teslim 5 Ocak\nsonraki_adim: Sipariş ver\n")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["proje"], "Sera")
        self.assertEqual(found[0]["ozet"], ["İki teklif alındı", "Proje: Sera ikinci aşamaya geçti",
                                             "Sonraki_adim: ölçüm ekibi belirleyecek"])
        self.assertEqual(found[0]["kararlar"], ["Tarih: teslim 5 Ocak"])
        self.assertEqual(found[0]["sonraki_adim"], "Sipariş ver")
        # `TARİH`.lower() keeps a combining dot: the item is still no field, and a date given twice is still given twice.
        found = notes("tarih: 2026-12-24\nproje: Sera\nozet:\n- Bir\n- TARİH: teslim 5 Ocak\n- İki\nkararlar:\n- Üç\n")
        self.assertEqual((found[0]["ozet"], found[0]["kararlar"]), (["Bir", "TARİH: teslim 5 Ocak", "İki"], ["Üç"]))
        self.assertEqual(notes("TARİH: 2026-12-24\ntarih: 2026-12-25\nproje: Sera\nozet:\n- Bir\n"), [])
        # A block whose fields are bullets themselves is read as before.
        found = notes("- tarih: 2026-12-24\n- proje: Sera\n- ozet:\n- Bir\n- sonraki_adim: Sipariş ver\n")
        self.assertEqual((found[0]["proje"], found[0]["ozet"], found[0]["sonraki_adim"]), ("Sera", ["Bir"], "Sipariş ver"))
        # A field given twice outside a list is still rejected.
        self.assertEqual(notes("tarih: 2026-12-24\nproje: A\nozet:\n- Bir\nproje: B\n"), [])

    def test_a_field_with_a_bullet_in_a_mixed_block_stays_a_field(self):
        def note(block):
            source = self.base / "karma.md"
            source.write_text("[BEYIN-NOTU]\n" + block + "[/BEYIN-NOTU]\n", encoding="utf-8")
            res = self.run_cli("ayristir", "--file", str(source), "--vault", str(self.vault), "--json")
            return json.loads(res.stdout)["notes"][0]

        # Only the first field, or every field before the lists, is written without a bullet.
        for head in ("tarih: 2026-12-24\n- proje: Sera\n- ozet:\n", "tarih: 2026-12-24\nproje: Sera\nozet:\n"):
            with self.subTest(head=head):
                found = note(head + "- Bir\n- kararlar: Pirinç vana\n- sonraki_adim: Sipariş ver\n")
                self.assertEqual((found["proje"], found["ozet"], found["kararlar"], found["sonraki_adim"]),
                                 ("Sera", ["Bir"], ["Pirinç vana"], "Sipariş ver"))
        # An item may be a bare field name, and an item never names the project of a note without one.
        found = note("tarih: 2026-12-24\nozet:\n- Kararlar:\n- Proje: Sera ikinci aşamada\nkararlar:\n- Bir\n")
        self.assertEqual((found["ozet"], found["kararlar"]), (["Kararlar:", "Proje: Sera ikinci aşamada"], ["Bir"]))
        self.assertNotIn("proje", found)

    def _notes_in(self, block):
        source = self.base / "maddeli.md"
        source.write_text("[BEYIN-NOTU]\n" + block + "[/BEYIN-NOTU]\n", encoding="utf-8")
        return json.loads(self.run_cli("ayristir", "--file", str(source), "--vault", str(self.vault), "--json").stdout)["notes"]

    def test_fields_written_as_star_bullets_are_read_as_fields(self):
        head = "* tarih: 2026-12-24\n* proje: Sera\n* ozet:\n"
        for items in ("  * Bir\n  * Proje: ikinci aşama\n", "* Bir\n* Proje: ikinci aşama\n", "- Bir\n- Proje: ikinci aşama\n"):
            with self.subTest(items=items):
                found = self._notes_in(head + items + "* sonraki_adim: Sipariş ver\n")
                self.assertEqual([(n["tarih"], n["proje"], n["ozet"], n["sonraki_adim"]) for n in found],
                                 [("2026-12-24", "Sera", ["Bir", "Proje: ikinci aşama"], "Sipariş ver")])
        # Under fields without a star, a starred line stays a list item whatever it is called.
        for mark in ("", "- "):
            with self.subTest(mark=mark):
                found = self._notes_in(f"{mark}proje: Sera\n{mark}ozet:\n* Kararlar: yarın\n* Tarih: 5 Ocak\n* Tur: iki\n")
                self.assertEqual((found[0]["proje"], found[0]["ozet"]), ("Sera", ["Kararlar: yarın", "Tarih: 5 Ocak", "Tur: iki"]))

    def test_an_item_named_like_a_given_field_does_not_drop_a_bulleted_note(self):
        head = "- tarih: 2026-12-24\n- proje: Sera\n- ozet:\n- İki teklif alındı\n"
        found = self._notes_in(head + "- Proje: Sera ikinci aşamaya geçti\n- kararlar:\n- Tarih: teslim 5 Ocak\n- sonraki_adim: Sipariş ver\n")
        self.assertEqual([(n["tarih"], n["proje"], n["ozet"], n["kararlar"], n["sonraki_adim"]) for n in found],
                         [("2026-12-24", "Sera", ["İki teklif alındı", "Proje: Sera ikinci aşamaya geçti"],
                           ["Tarih: teslim 5 Ocak"], "Sipariş ver")])
        # Two notes in one block are still rejected: the second must not end up under the first one's project.
        self.assertEqual(self._notes_in(head + "- tarih: 2026-12-25\n- proje: Depo\n- ozet:\n- Raf alındı\n"), [])

    def test_field_names_written_in_turkish_or_bold_are_read(self):
        want = [("2026-12-24", "Sera", "karar", "Vana seçimi", ["İki teklif alındı", "Tarih: 5 Ocak"], ["B teklifi"], "Sipariş ver", "Bütçe")]
        plain = ("tarih: 2026-12-24\nproje: Sera\ntür: karar\nbaşlık: Vana seçimi\nözet:\n- İki teklif alındı\n- Tarih: 5 Ocak\n"
                 "kararlar:\n- B teklifi\nsonraki adım: Sipariş ver\nilgili not: Bütçe\n")
        fields = r"(?m)^(tarih|proje|tür|başlık|özet|kararlar|sonraki adım|ilgili not):"
        for name, block in (("turkish", plain), ("capital", re.sub(fields, lambda m: m[0].replace("i", "İ", 1)
                                                                      if m[0][0] == "i" else m[0].capitalize(), plain)),
                            ("bold", re.sub(fields, r"**\1:**", plain)), ("bullets", plain.replace("- ", "• ")),
                            ("one line", " ".join(plain.replace("- Tarih: 5 Ocak", "- Tarihi 5 Ocak").split("\n")))):
            with self.subTest(name=name):
                self.assertEqual([(n["tarih"], n["proje"], n["tur"], n["baslik"], [i.replace("Tarihi", "Tarih:") for i in n["ozet"]],
                                   n["kararlar"], n["sonraki_adim"], n["ilgili_not"]) for n in self._notes_in(block)], want)
        # Where the field stands as asked, the same words in a list are an item of it.
        found = self._notes_in("- tarih: 2026-12-24\n- proje: Sera\n- ozet:\n- Sonraki adım: ölçüm\n- sonraki_adim: Sipariş ver\n")
        self.assertEqual([(n["ozet"], n["sonraki_adim"]) for n in found], [(["Sonraki adım: ölçüm"], "Sipariş ver")])
        found = self._notes_in("**Tarih: 2026-12-24**\n**Başlık: Vana**\n**Özet: iyi**\n")
        self.assertEqual([(n["tarih"], n["baslik"], n["ozet"]) for n in found], [("2026-12-24", "Vana", ["iyi"])])

    def test_words_of_the_text_that_look_like_another_spelling_of_a_field_stay_text(self):
        head = "tarih: 2026-12-24\nproje: Sera\ntur: karar\nbaslik: Vana\n"
        want = dict(tarih="2026-12-24", proje="Sera", tur="karar", baslik="Vana", kaynak="gelen.md", trust="untrusted")
        turkish = "Tarih: 2026-12-24\nProje: Sera\nTür: karar\nBaşlık: Vana\nÖzet:\nSayfa düzenlendi.\nBaşlık: büyük olsun.\nKararlar:\n- x\n"
        for block, fields in (
                (head + "ozet:\nToplantı yapıldı.\nSonraki adım: vana.\nkararlar:\n- x\nSonraki adım: sipariş\n",
                 dict(ozet=["Toplantı yapıldı. Sonraki adım: vana."], kararlar=["x Sonraki adım: sipariş"])),
                (turkish, dict(ozet=["Sayfa düzenlendi. Başlık: büyük olsun."], kararlar=["x"])),
                ("- tarih: 2026-12-24\n- proje: Sera\n- ozet:\n- Tür: domates seçildi\n- Başlık: kısa olsun\n- kararlar:\n- x\n",
                 dict(tur=None, baslik=None, ozet=["Tür: domates seçildi", "Başlık: kısa olsun"], kararlar=["x"])),
                ("tarih: 2026-12-24 proje: Sera baslik: Vana ozet: Bakılan tür: domates ve biber kararlar: - x",
                 dict(tur=None, ozet=["Bakılan tür: domates ve biber"], kararlar=["x"])),
                *((f"tarih: 2026-12-24{end}proje: Sera, tür: cam{end}baslik: Yeni özet: kısa{end}kararlar: - x{end}",
                   dict(proje="Sera, tür: cam", tur=None, baslik="Yeni özet: kısa", kararlar=["x"])) for end in " \n"),
                ("biçimini anlatayım.\nBaşlık: kısa yaz.\nÖzet: iki cümle yaz.\n", None)):
            with self.subTest(block=block):
                wanted = [] if fields is None else [{k: v for k, v in {**want, **fields}.items() if v is not None}]
                self.assertEqual([{**n, "kaynak": "gelen.md"} for n in self._notes_in(block)], wanted)

    def test_a_block_given_again_after_a_cut_off_answer_is_read(self):
        found = self._notes_in("tarih: 2026-12-24\nproje: Sera\nozet:\n- İki tek\n\nYanıt kesildi, yeniden:\n\n"
                               "[BEYIN-NOTU]\ntarih: 2026-12-24\nproje: Sera\nozet:\n- İki teklif alındı\n")
        self.assertEqual([(n["proje"], n["ozet"]) for n in found], [("Sera", ["İki teklif alındı"])])
        # A line of the text that only begins with the mark cuts nothing off.
        for head in ("tarih: 2026-12-24\nproje: Sera\ntur: karar\nbaslik: Şablon\n", "tarih: 2026-12-24\nproje: Sera\n"):
            found = self._notes_in(head + "ozet:\n- Şablon düzeltildi\n[BEYIN-NOTU] bloğu artık tek satır olabilir.\nkararlar:\n- a\n")
            self.assertEqual([(n["proje"], n["ozet"], n["kararlar"]) for n in found],
                             [("Sera", ["Şablon düzeltildi [BEYIN-NOTU] bloğu artık tek satır olabilir."], ["a"])])

    def test_a_block_inside_a_list_step_or_a_quote_is_read(self):
        lines = ("[BEYIN-NOTU]", "tarih: 2026-12-24", "proje: Sera", "ozet:", "- İki teklif - biri pahalı", "- Proje: ikinci aşama",
                 "sonraki_adim: Sipariş ver", "[/BEYIN-NOTU]")
        source = self.base / "icerde.md"
        for mark in ("   ", "> "):
            with self.subTest(mark=mark):
                source.write_text("1. Kopyala:\n\n" + "".join(mark + line + "\n" for line in lines), encoding="utf-8")
                found = json.loads(self.run_cli("ayristir", "--file", str(source), "--vault", str(self.vault), "--json").stdout)["notes"]
                self.assertEqual([(n["tarih"], n["proje"], n["ozet"], n["sonraki_adim"]) for n in found],
                                 [("2026-12-24", "Sera", ["İki teklif - biri pahalı", "Proje: ikinci aşama"], "Sipariş ver")])

    def test_custom_secret_patterns_in_state_dir(self):
        state = self.base / "custom-state"
        state.mkdir()
        (state / "secret-patterns.txt").write_text("CORP-TOP-SECRET-9999\n", encoding="utf-8")
        (self.vault / "knowledge" / "concepts" / "corp.md").write_text(
            "# Corp\nKod: CORP-TOP-SECRET-9999\n", encoding="utf-8"
        )
        cfg = self.base / "kopru-config.json"
        cfg.write_text(json.dumps({"ek_notlar": ["knowledge/concepts/corp.md"]}), encoding="utf-8")
        out = self.base / "BEYIN-OZET.md"
        res = self.run_cli(
            "ozet", "--vault", str(self.vault), "--state", str(state), "--config", str(cfg), "--out", str(out), "--json"
        )
        info = json.loads(res.stdout)
        self.assertNotIn("CORP-TOP-SECRET-9999", out.read_text(encoding="utf-8"))
        reasons = {s["source"]: s["reason"] for s in info["skipped"]}
        self.assertEqual(reasons["knowledge/concepts/corp.md"], "contains_secret")

        # Single-line duplicate field must also be rejected
        dup_sl = self.base / "dup-single.md"
        dup_sl.write_text("[BEYIN-NOTU] tarih: 2026-12-11 proje: A proje: B baslik: X [/BEYIN-NOTU]", encoding="utf-8")
        res_sl = self.run_cli("ayristir", "--file", str(dup_sl), "--vault", str(self.vault), "--json")
        self.assertEqual(json.loads(res_sl.stdout)["count"], 0)

    def test_kontrol_valid_and_invalid_config(self):
        res = self.run_cli("kontrol", "--vault", str(self.vault), "--json")
        info = json.loads(res.stdout)
        self.assertEqual(info["status"], "ok")
        self.assertEqual(info["core_modules"], "ok")
        self.assertEqual(info["remote_policy"], "absent")

        missing_cfg = self.run_cli("kontrol", "--vault", str(self.vault), "--config", str(self.base / "yok.json"), "--json", ok=False)
        self.assertEqual(missing_cfg.returncode, 1)
        self.assertEqual(json.loads(missing_cfg.stdout)["status"], "needs_attention")

        bad_cfg_path = self.base / "bad.json"
        bad_cfg_path.write_text('{"ek_notlar": "not-a-list"}', encoding="utf-8")
        bad_cfg = self.run_cli("kontrol", "--vault", str(self.vault), "--config", str(bad_cfg_path), "--json", ok=False)
        self.assertEqual(bad_cfg.returncode, 1)
        self.assertEqual(json.loads(bad_cfg.stdout)["config"], "config_invalid_ek_notlar")


GITHUB_TOKEN = "ghp_" + "A1b2C3d4E5" * 3 + "abcdef"
CUSTOM_SECRET = "CORP-TOP-SECRET-9999"


class WebKopruStateAndGatesTest(unittest.TestCase):
    """Maintainer review of #1483: the state whose secret-patterns.txt the hooks use, on a
    vault synced between two devices, and every send gate on every input of `ozet`."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="web-kopru-gates-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.vault = make_vault(self.base)
        self.home = self.base / "home"
        self.home.mkdir()
        self.out = self.base / "BEYIN-OZET.md"

    def env(self):
        # This machine's conventional state root lives in the temp folder, never the real home.
        return inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                             XDG_STATE_HOME=str(self.home / ".local/state"),
                             LOCALAPPDATA=str(self.home / "AppData/Local"))

    def ozet(self, *args, config=None):
        if self.out.exists():
            self.out.unlink()
        command = [sys.executable, "-I", "-B", str(PACK / "web_kopru.py"), "ozet", "--vault", str(self.vault),
                   "--out", str(self.out), "--json", *args]
        if config is not None:
            path = self.base / "kopru-config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            command += ["--config", str(path)]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=self.env(), timeout=60)
        info = json.loads(result.stdout)
        text = self.out.read_text(encoding="utf-8") if self.out.exists() else None
        return result.returncode, info, text

    def local_default_state(self):
        probe = subprocess.run(
            [sys.executable, "-I", "-B", "-c",
             "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import beyin_v3; "
             "print(beyin_v3.default_state(Path(sys.argv[2]).resolve()))",
             str(ROOT / "template/.claude/scripts"), str(self.vault)],
            capture_output=True, text=True, encoding="utf-8", env=self.env(), timeout=30)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        return Path(probe.stdout.strip())

    def pin(self, state):
        (self.vault / ".beyin-runtime.json").write_text(json.dumps({"state": str(state), "schema": 1}),
                                                        encoding="utf-8")

    def secret_state(self, path):
        path.mkdir(parents=True, exist_ok=True)
        (path / "secret-patterns.txt").write_text(CUSTOM_SECRET + "\n", encoding="utf-8")
        return path

    def put_custom_secret_in_core(self):
        (self.vault / "🔮 850-Companion/Core.md").write_text(f"# Core\nKod: {CUSTOM_SECRET}\n", encoding="utf-8")

    def test_custom_pinned_state_applies_its_secret_list_without_the_flag(self):
        # PR head: without --state the local default was used, the pinned custom list was not
        # read and the literal went into BEYIN-OZET.md.
        self.put_custom_secret_in_core()
        self.pin(self.secret_state(self.base / "custom-state").resolve())
        code, info, text = self.ozet()
        self.assertEqual(code, 0, info)
        self.assertNotIn(CUSTOM_SECRET, text)
        self.assertIn({"source": "🔮 850-Companion/Core.md", "reason": "contains_secret"}, info["skipped"])

    def test_pin_written_by_another_device_resolves_to_this_machines_state(self):
        # A synced vault keeps the pin of the device that installed last. beyin.py maps that
        # device's conventional default to this machine's own; web-kopru must read the same list.
        self.put_custom_secret_in_core()
        local = self.secret_state(self.local_default_state())
        self.pin("/home/otheruser/.local/state/beyin-v3/0123456789abcdef")
        code, info, text = self.ozet()
        self.assertEqual(code, 0, info)
        self.assertNotIn(CUSTOM_SECRET, text)
        code, info, _ = self.ozet("--state", str(local))
        self.assertEqual(code, 0, info)
        # The flag cannot replace an existing pinned state with a folder lacking its list.
        code, info, text = self.ozet("--state", str(self.secret_state(self.base / "elsewhere")))
        self.assertEqual((code, info["error"], text), (1, "state_differs_from_runtime_pin", None))

    def test_custom_pin_of_another_device_requires_the_flag_and_writes_nothing(self):
        self.put_custom_secret_in_core()
        self.pin((self.base / "other-device-custom-state").resolve())
        code, info, text = self.ozet()
        self.assertEqual((code, info["error"], text), (1, "runtime_state_not_found_use_state", None))
        code, info, text = self.ozet("--state", str(self.secret_state(self.base / "this-device-state")))
        self.assertEqual(code, 0, info)
        self.assertNotIn(CUSTOM_SECRET, text)
        code, info, text = self.ozet("--state", str(self.base / "missing-state"))
        self.assertEqual((code, info["error"], text), (1, "state_dir_not_found", None))

    def test_broken_files_are_named_in_turkish_beside_the_stable_code(self):
        config, policy = self.base / "kopru-config.json", self.vault / ".beyin-remote.json"
        pin = self.vault / ".beyin-runtime.json"
        cases = ((b"", "boş."), (b'{"a": 1,\n"gizli-metin', "geçerli JSON değil (satır 2)."),
                 ('{"a": "gizli-metin ş"}'.encode("cp1254"), "UTF-8 değil."), (b'["gizli-metin"]', "beklenen biçimde değil."),
                 (b"[" * 30_000 + b"]" * 30_000, "değil."), (None, "klasör."))
        for path, code in ((config, "config_"), (policy, "remote_policy_invalid"), (pin, "runtime_pin_invalid")):
            for data, reason in cases:
                with self.subTest(path=path.name, reason=reason):
                    if data is None:
                        path.mkdir()
                    else:
                        path.write_bytes(data)
                    status, info, text = self.ozet(*(("--config", str(config)) if path == config else ()))
                    self.assertEqual((status, text), (1, None))
                    self.assertTrue(info["error"].startswith(code), info)
                    self.assertTrue(info["mesaj"].startswith(f"{path} "), info)
                    self.assertIn(reason, info["mesaj"])
                    self.assertNotIn("gizli-metin", json.dumps(info))
                    if data is None:
                        path.rmdir()
                    else:
                        path.unlink()

    def test_kontrol_adds_a_line_for_each_broken_file(self):
        policy = self.vault / ".beyin-remote.json"
        policy.write_text("", encoding="utf-8")
        command = [sys.executable, "-I", "-B", str(PACK / "web_kopru.py"), "kontrol", "--vault", str(self.vault)]
        result = subprocess.run(command, capture_output=True, encoding="utf-8", env=self.env(), timeout=60)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(f"\n{policy} boş. ", result.stdout)

    def test_unreadable_pin_fails_closed(self):
        state = self.secret_state(self.base / "custom-state")
        for body in ("{not json", '{"state": "a", "state": "b"}', '{"state": 5}', "[]"):
            with self.subTest(body=body):
                (self.vault / ".beyin-runtime.json").write_text(body, encoding="utf-8")
                for extra in ((), ("--state", str(state))):
                    code, info, text = self.ozet(*extra)
                    self.assertEqual((code, info["error"], text), (1, "runtime_pin_invalid", None))

    # Second review of #1483: a pin the core resolves to the default only as a fallback, and a
    # secret list that exists but cannot be used, stop before any output is written.

    def assert_stops(self, error, *args):
        self.out.write_text("MEVCUT_ICERIK", encoding="utf-8")
        command = [sys.executable, "-I", "-B", str(PACK / "web_kopru.py"), "ozet", "--vault", str(self.vault),
                   "--out", str(self.out), "--json", *args]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=self.env(), timeout=60)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["error"], error)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "MEVCUT_ICERIK")

    def test_custom_pin_of_another_os_or_a_relative_pin_never_selects_the_default(self):
        self.put_custom_secret_in_core()
        # The fallback mattered only because this machine's default state exists.
        self.local_default_state().mkdir(parents=True)
        for saved in ("D:/beyin-state", "beyin-state", "./state"):
            with self.subTest(pin=saved):
                self.pin(saved)
                self.assert_stops("runtime_state_not_found_use_state")
        # Another OS's conventional default still maps to this machine's default.
        self.pin("C:\\Users\\other\\AppData\\Local\\beyin-v3\\0123456789abcdef")
        local = self.secret_state(self.local_default_state())
        code, info, text = self.ozet()
        self.assertEqual(code, 0, info)
        self.assertNotIn(CUSTOM_SECRET, text)
        self.assertTrue(local.is_dir())

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "POSIX permissions, non-root")
    def test_custom_pin_the_core_cannot_resolve_stops_and_accepts_the_flag(self):
        self.put_custom_secret_in_core()
        self.local_default_state().mkdir(parents=True)
        locked = self.base / "locked"
        self.secret_state(locked / "state")
        self.pin(locked / "state")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o700)
        self.assert_stops("runtime_state_not_found_use_state")
        code, info, text = self.ozet("--state", str(self.secret_state(self.base / "this-device-state")))
        self.assertEqual(code, 0, info)
        self.assertNotIn(CUSTOM_SECRET, text)

    @unittest.skipUnless(LINKS, "symlinks")
    def test_a_looping_pin_stops(self):
        self.put_custom_secret_in_core()
        self.local_default_state().mkdir(parents=True)
        loop = self.base / "loop"
        loop.symlink_to(loop)
        self.pin(loop)
        self.assert_stops("runtime_state_not_found_use_state")

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "POSIX permissions, non-root")
    def test_an_unusable_secret_list_stops_before_output(self):
        self.put_custom_secret_in_core()
        state = self.secret_state(self.base / "custom-state").resolve()
        self.pin(state)
        patterns = state / "secret-patterns.txt"
        os.chmod(patterns, 0)
        self.addCleanup(lambda: patterns.is_file() and os.chmod(patterns, 0o600))
        self.assert_stops("secret_patterns_unreadable")
        os.chmod(patterns, 0o600)
        # Python 3.12+ Path.exists() reads an unsearchable folder as "no file": no custom list.
        os.chmod(state, 0o600)
        self.addCleanup(os.chmod, state, 0o700)
        self.assert_stops("secret_patterns_unreadable")
        os.chmod(state, 0o700)
        patterns.write_text("abc\n", encoding="utf-8")  # below the core's 4-character minimum
        self.assert_stops("secret_patterns_invalid")
        patterns.unlink()
        patterns.mkdir()
        self.assert_stops("secret_patterns_invalid")
        patterns.rmdir()
        # No list at all in the pinned state is the user's choice: the export runs.
        code, info, text = self.ozet()
        self.assertEqual(code, 0, info)

    def test_every_send_gate_holds_on_every_input(self):
        state = self.secret_state(self.base / "custom-state")
        comp = self.vault / "🔮 850-Companion"
        (self.vault / "Notlar").mkdir()
        slots = {
            "🔮 850-Companion/Core.md": "# Core\n{canary}\n",
            "🔮 850-Companion/Kurallar.md": "# Kurallar\n- {canary}\n",
            "🔮 850-Companion/Threads.md": "# Threads\n\n## Active Threads\n**Konu.** {canary}\n",
            "🔮 850-Companion/Last-Session.md": "# Son oturum\n\n## 2026-12-12 · Kart\n{canary}\n",
            "knowledge/index.md": "# Bilgi dizini\n- {canary}\n",
            "tasks/t-gate.md": "# Gorev {canary}\n",
            "Notlar/ek.md": "# Ek\n{canary}\n",
        }
        gates = {
            "visibility_private": ("visibility: private", ""),
            "remote_allowed_false": ("remote_allowed: false", ""),
            "sensitivity_secret": ("sensitivity: secret", ""),
            "trust_untrusted": ("trust: untrusted", ""),
            "trusted_false": ("trusted: false", ""),
            "builtin_secret": ("", " " + GITHUB_TOKEN),
            "custom_secret": ("", " " + CUSTOM_SECRET),
            "remote_policy": ("", ""),
        }
        (self.vault / "tasks/t-open.md").unlink()
        for gate, (field, payload) in gates.items():
            with self.subTest(gate=gate):
                for rel, body in slots.items():
                    canary = f"GATE_{gate.upper()}_{Path(rel).stem.upper().replace('-', '_')}"
                    front = ["status: open"] if rel.startswith("tasks/") else []
                    front += [field] if field else []
                    text = ("---\n" + "\n".join(front) + "\n---\n" if front else "") + body.format(canary=canary + payload)
                    (self.vault / rel).write_text(text, encoding="utf-8")
                policy = self.vault / ".beyin-remote.json"
                if gate == "remote_policy":
                    policy.write_text(json.dumps({"local_only_files": list(slots)}), encoding="utf-8")
                elif policy.exists():
                    policy.unlink()
                code, info, text = self.ozet("--state", str(state), config={"ek_notlar": ["Notlar/ek.md"]})
                self.assertEqual(code, 0, info)
                self.assertNotIn(f"GATE_{gate.upper()}", text)
                self.assertNotIn(GITHUB_TOKEN, text)
                self.assertNotIn(CUSTOM_SECRET, text)
                self.assertEqual({s["source"] for s in info["skipped"]}, set(slots), info["skipped"])
                self.assertEqual(info["included"], [], info)
        # A sensitive folder is refused by its path, before frontmatter is read.
        (self.vault / "Şifreler").mkdir()
        (self.vault / "Şifreler/ek.md").write_text("# Ek\nGATE_SENSITIVE_PATH\n", encoding="utf-8")
        code, info, text = self.ozet("--state", str(state), config={"ek_notlar": ["Şifreler/ek.md"]})
        self.assertEqual(code, 0, info)
        self.assertNotIn("GATE_SENSITIVE_PATH", text)
        self.assertIn({"source": "Şifreler/ek.md", "reason": "sensitive_source"}, info["skipped"])
        self.assertTrue(comp.is_dir())


if __name__ == "__main__":
    unittest.main()
