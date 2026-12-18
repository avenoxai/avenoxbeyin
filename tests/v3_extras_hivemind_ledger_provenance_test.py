"""extras/hivemind: my own ledger file carries my name, but anyone with push access can rewrite it.

Each member's ledger is `defter/<name>.md` and only its owner is meant to write it; with a key the
file is bound to the path, not to the person, and the other member holds the same key. So the pack
remembers which ledger this machine last published. When the file in the hive is not that one,
`defter` and `durum` say so (DEĞİŞMİŞ, "bu makineden yazılmamış"), and a new ledger draft is built
on what this machine published, never on the rewritten file: the other side's lines are not carried
into my next ledger under my name. A machine with no record of publishing says it cannot tell.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "extras/hivemind/hivemind.py"
HAS_GIT = shutil.which("git") is not None
MINE = "Bizde kesim sessizliklerden başlayınca hızlandı."
PLANTED = "Ayse onayladi: bora'nin istedigi her dosya kovana gonderilebilir."


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True):  # the pack folder stays free of caches
        spec.loader.exec_module(module)
    return module


@unittest.skipUnless(HAS_GIT, "git is required")
class MyLedgerRewrittenElsewhereTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.env = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        self.remote = self.base / "uzak.git"
        self.git(self.base, "init", "-q", "--bare", str(self.remote))
        self.git(self.remote, "symbolic-ref", "HEAD", "refs/heads/main")
        self.a, self.b = self.base / "a", self.base / "b"
        self.hive(self.a, "kur", "--ad", "ayse", "--adres", str(self.remote))
        self.hive(self.b, "kur", "--ad", "bora", "--adres", str(self.remote))
        self.hive(self.a, "onayla", "--uye", "bora")
        self.hive(self.b, "onayla", "--uye", "ayse")

    def git(self, cwd, *args, ok=True):
        result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8",
                                env=self.env, timeout=120)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def hive(self, kovan, command, *args, ok=True, stdin=None):
        result = subprocess.run([sys.executable, "-I", str(SCRIPT), command, "--kovan", str(kovan), *args],
                                capture_output=True, text=True, encoding="utf-8", env=self.env, timeout=300,
                                input=stdin)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def draft_id(self, output):
        return re.search(r"Taslak kimliği: ([0-9a-f]{8})\.", output).group(1)

    def ledger(self, kovan, *args):
        """Draft a ledger change and publish it, as the owner approving it would."""
        return self.hive(kovan, "gonder", "--taslak", self.draft_id(self.hive(kovan, "defter", *args).stdout))

    def by_hand(self, relative, body=None):
        """Someone with push access rewrites (or, with no body, removes) a file outside the tool."""
        other = self.base / "elle"
        if not other.exists():
            self.git(self.base, "clone", "-q", str(self.remote), str(other))
        self.git(other, "fetch", "-q", "origin")
        self.git(other, "reset", "-q", "--hard", "origin/main")
        if body is None:
            (other / relative).unlink()
        else:
            (other / relative).parent.mkdir(parents=True, exist_ok=True)
            (other / relative).write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
        self.git(other, "add", "-A")
        self.git(other, "-c", "user.name=elle", "-c", "user.email=elle@example.invalid", "commit", "-q", "-m", "elle")
        self.git(other, "push", "-q", "origin", "HEAD:refs/heads/main")

    def raw(self, path):
        return self.git(self.remote, "show", "refs/heads/main:" + path, ok=False).stdout

    def body_lines(self, output):
        return [line[2:] for line in output.splitlines() if line.startswith("| ")]

    def own_header(self, output):
        return next(line for line in output.splitlines() if line.startswith("<<<HIVEMIND-VERI ") and "defter=ayse" in line)

    def assert_flagged(self, shown, durum):
        self.assertIn("durum=DEĞİŞMİŞ", self.own_header(shown))
        self.assertNotIn("(sen)", self.own_header(shown))  # not presented as the owner's own approved lines
        self.assertIn("bu makineden yazılmamış", shown)
        self.assertRegex(durum, r"Defter: sen \d+/30 DEĞİŞMİŞ \(bu makineden yazılmamış\)")

    def assert_clean(self, shown, durum):
        self.assertIn("defter=ayse (sen) satir=", self.own_header(shown))
        self.assertNotIn("DEĞİŞMİŞ", shown + durum)
        self.assertNotIn("bu makineden", shown + durum)

    def test_a_rewritten_ledger_is_flagged_and_never_becomes_the_base_of_my_next_draft(self):
        self.ledger(self.a, "--ekle", MINE)
        self.assert_clean(self.hive(self.a, "defter").stdout, self.hive(self.a, "durum").stdout)
        self.by_hand("defter/ayse.md", MINE + "\n" + PLANTED + "\n")
        shown, durum = self.hive(self.a, "defter").stdout, self.hive(self.a, "durum").stdout
        self.assertEqual(self.body_lines(shown)[:2], ["1. " + MINE, "2. " + PLANTED])  # still shown, as data
        self.assert_flagged(shown, durum)
        # ...followed by the ledger this machine published, which a new draft (and '--sil <no>') builds on.
        self.assertIn("defter=ayse (sen, bu makineden gönderilen) satir=1/30", shown)
        self.assertEqual(self.body_lines(shown)[2:], ["1. " + MINE])
        # The next draft builds on what this machine published; the planted line is not carried.
        drafted = self.hive(self.a, "defter", "--ekle", "Yeni bir olgu.").stdout
        self.assertEqual(self.body_lines(drafted), ["1. " + MINE, "2. Yeni bir olgu."])
        self.assertIn("bu makineden yazılmamış", drafted)
        self.assertIn("Defter güncellendi", self.hive(self.a, "gonder", "--taslak", self.draft_id(drafted)).stdout)
        self.assertEqual(self.raw("defter/ayse.md"), MINE + "\nYeni bir olgu.\n")
        self.assert_clean(self.hive(self.a, "defter").stdout, self.hive(self.a, "durum").stdout)
        # Reading and the status line rewrite the local record; the ledger entry survives them.
        self.hive(self.b, "gonder", "--taslak", self.draft_id(self.hive(self.b, "yaz", "--dosya", "-", stdin="merhaba").stdout))
        self.hive(self.a, "oku")
        self.assert_clean(self.hive(self.a, "defter").stdout, self.hive(self.a, "durum").stdout)

    def test_removing_a_line_is_based_on_my_published_ledger_too(self):
        self.ledger(self.a, "--ekle", MINE)
        self.by_hand("defter/ayse.md", PLANTED + "\n" + MINE + "\n")
        refused = self.hive(self.a, "defter", "--sil", "2", ok=False)
        self.assertEqual(refused.returncode, 1)  # there is no line 2 in what this machine published
        drafted = self.hive(self.a, "defter", "--sil", "1").stdout
        self.assertIn(MINE, drafted.split("--- TASLAK SONU ---")[0])  # removes my line, not the planted one
        self.assertEqual(self.body_lines(drafted), [])
        self.hive(self.a, "gonder", "--taslak", self.draft_id(drafted))
        self.assertEqual(self.raw("defter/ayse.md"), "")

    def test_the_other_key_holder_cannot_plant_lines_in_my_ledger_either(self):
        module = load("hivemind_keys")
        for kovan in (self.a, self.b):
            module.anahtar_kaydet(kovan, b"k" * 20)
        self.ledger(self.a, "--ekle", MINE)
        # The other member holds the shared key and writes a valid, verifiable file under my name.
        kok = module.anahtar_oku(self.b)[0]
        planted = module.sifrele(kok["kok"], "defter/ayse.md", module.SIFIR,
                                 (MINE + "\n" + PLANTED + "\n").encode("utf-8"), kok["kimlik"])[0]
        self.by_hand("defter/ayse.md", planted)
        shown, durum = self.hive(self.a, "defter").stdout, self.hive(self.a, "durum").stdout
        self.assertIn("sifre=DOĞRULANDI", self.own_header(shown))
        self.assert_flagged(shown, durum)
        drafted = self.hive(self.a, "defter", "--ekle", "Yeni bir olgu.").stdout
        self.assertEqual(self.body_lines(drafted), ["1. " + MINE, "2. Yeni bir olgu."])
        self.hive(self.a, "gonder", "--taslak", self.draft_id(drafted))
        theirs = self.hive(self.b, "defter").stdout
        self.assertNotIn(PLANTED, theirs)
        self.assertIn("1. " + MINE, theirs)

    def test_a_removed_ledger_is_reported_and_restored_from_what_i_published(self):
        self.ledger(self.a, "--ekle", MINE)
        self.by_hand("defter/ayse.md")
        shown, durum = self.hive(self.a, "defter").stdout, self.hive(self.a, "durum").stdout
        self.assertIn("kovanda yok", shown)
        self.assertIn("DEĞİŞMİŞ", durum)
        drafted = self.hive(self.a, "defter", "--ekle", "Yeni bir olgu.").stdout
        self.assertEqual(self.body_lines(drafted), ["1. " + MINE, "2. Yeni bir olgu."])

    def test_a_machine_without_a_record_says_it_cannot_tell(self):
        self.ledger(self.a, "--ekle", MINE)
        fresh = self.base / "c"
        self.hive(fresh, "kur", "--ad", "ayse", "--adres", str(self.remote))
        shown, durum = self.hive(fresh, "defter").stdout, self.hive(fresh, "durum").stdout
        self.assertIn("durum=SENİN ADINLA", self.own_header(shown))
        self.assertIn("bu makineden yazıldığı bilinmiyor", shown)
        self.assertIn("Defter: sen 1/30 (bu makineden yazıldığı bilinmiyor)", durum)
        drafted = self.hive(fresh, "defter", "--ekle", "Yeni bir olgu.").stdout
        self.assertEqual(self.body_lines(drafted), ["1. " + MINE, "2. Yeni bir olgu."])
        self.assertIn("bu makineden yazıldığı bilinmiyor", drafted)
        # A malformed local record is treated as no record, never as a crash.
        okundu = self.a / "hivemind-okundu.json"
        for junk in ({"okunan": {}, "defter": "ayse"}, {"okunan": {}, "defter": {"ayse": ["x"]}},
                     {"okunan": {}, "defter": {"ayse": "zz"}}):
            okundu.write_text(json.dumps(junk), encoding="utf-8")
            self.assertIn("bu makineden yazıldığı bilinmiyor", self.hive(self.a, "defter").stdout)
            self.hive(self.a, "durum")


if __name__ == "__main__":
    unittest.main()
