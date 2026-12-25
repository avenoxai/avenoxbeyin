"""Silme kapısı: node/deno/bun/perl/ruby satır içi silme çağrıları."""
from pathlib import Path
import sys
import unittest

KAPI_DIZIN = str(Path(__file__).resolve().parents[1] / 'extras' / 'silme-kapisi')
if KAPI_DIZIN not in sys.path:
    sys.path.insert(0, KAPI_DIZIN)

import kapi  # noqa: E402


class RuntimeEvalSilmeTest(unittest.TestCase):
    def test_node_ve_bun_satir_ici_silme_durur(self):
        komutlar = [
            "node -e \"require('fs').rmSync('dir', {recursive: true})\"",
            "node -e \"fs.unlinkSync('notes.md')\"",
            "node --eval \"fs.rmdirSync('dir')\"",
            "node -e \"fs.promises.rm('dir', {recursive: true})\"",
            "node --eval=\"fs.unlink('notes.md', () => {})\"",
            "node -p \"fs.rmSync('notes.md')\"",
            "nodejs -e \"require('fs').rmSync('dir')\"",
            "bun -e \"require('fs').rmSync('dir', {recursive: true})\"",
            "bun --eval \"fs.unlinkSync('file.txt')\"",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, '/home/user/proj'))

    def test_deno_perl_ruby_satir_ici_silme_durur(self):
        komutlar = [
            "deno eval \"Deno.removeSync('dir', {recursive: true})\"",
            "deno eval \"await Deno.remove('file.txt')\"",
            "perl -e \"unlink 'file.txt'\"",
            "perl -E \"use File::Path qw(rmtree); rmtree('dir')\"",
            "perl -e \"rmdir 'old-dir'\"",
            "perl -pe 'unlink \"a.txt\"'",
            "perl -e 'File::Path::remove_tree(\"dir\")'",
            "ruby -e \"File.delete('file.txt')\"",
            "ruby -e \"File.unlink('file.txt')\"",
            "ruby -e \"Dir.rmdir('old-dir')\"",
            "ruby -e \"FileUtils.rm_rf('dir')\"",
            "ruby -e \"FileUtils.remove_entry_secure('dir')\"",
            "ruby -e \"Pathname.new('dir').rmtree\"",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, '/home/user/proj'))

    def test_zararsiz_satir_ici_ve_betik_cagrilari_serbest(self):
        komutlar = [
            "node -e \"console.log('hi')\"",
            "node --eval \"console.log('rmSync')\"",
            "node app.js",
            "bun run dev",
            "deno eval \"console.log(1 + 2)\"",
            "perl -e 'print \"hi\\n\"'",
            "perl script.pl",
            "ruby -e 'puts \"hi\"'",
            "ruby script.rb",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNone(kapi.neden(komut, '/home/user/proj'))


if __name__ == '__main__':
    unittest.main()
