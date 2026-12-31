"""Equivalence and regression tests for Hivemind stream cipher optimization."""
import base64
import hashlib
import hmac
import importlib.util
from pathlib import Path
import random
import struct
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "extras" / "hivemind" / "hivemind.py"


def _load_hivemind(name="hivemind_cipher_perf_test"):
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    module = importlib.util.module_from_spec(spec)
    code = compile(SCRIPT.read_bytes(), str(SCRIPT), "exec")
    exec(code, module.__dict__)
    return module


def _ref_akis(anahtar_, tek, uzunluk):
    parcalar = []
    for sayac in range((uzunluk + 31) // 32):
        parcalar.append(hmac.new(anahtar_, tek + struct.pack(">Q", sayac), hashlib.sha256).digest())
    return b"".join(parcalar)[:uzunluk]


def _ref_sifrele(module, kok, yol, onceki, duz, tek, kimlik):
    gizli = bytes(a ^ b for a, b in zip(duz, _ref_akis(module.alt_anahtar(kok, b"sifre", kimlik), tek, len(duz))))
    etiket = hmac.new(
        module.alt_anahtar(kok, b"dogrula", kimlik),
        module._bagli_veri(yol, onceki, kimlik) + tek + gizli,
        hashlib.sha256,
    ).digest()
    return module.SIFRE_BASLIGI + base64.b64encode(kimlik + onceki + tek + gizli + etiket) + b"\n", etiket


def _ref_sifre_ac(module, kok, parca):
    kimlik, _, tek, gizli, _ = parca
    return bytes(a ^ b for a, b in zip(gizli, _ref_akis(module.alt_anahtar(kok, b"sifre", kimlik), tek, len(gizli))))


class HivemindCipherEquivalenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_hivemind()

    def test_akis_boundary_lengths(self):
        rng = random.Random(20260101)
        for length in (0, 1, 2, 31, 32, 33, 63, 64, 65, 128, 1025):
            key = rng.randbytes(32)
            nonce = rng.randbytes(16)
            self.assertEqual(
                self.mod._akis(key, nonce, length),
                _ref_akis(key, nonce, length),
                f"keystream mismatch at length={length}",
            )

    def test_leading_trailing_zero_bytes_and_xor_leading_zeros(self):
        rng = random.Random(20260102)
        key = rng.randbytes(32)
        prev = rng.randbytes(32)
        nonce = rng.randbytes(16)
        kimlik = self.mod.ESKI_KIMLIK
        path = "konular/hat/0001.md"

        stream64 = _ref_akis(self.mod.alt_anahtar(key, b"sifre", kimlik), nonce, 64)
        payloads = [
            b"",
            b"\x00",
            b"\x00" * 32,
            b"\x00" * 65,
            b"\x00\x00\x00merhaba\x00\x00\x00",
            b"\x00\xff\x00\xfe\x00",
            stream64,  # produces all-zero ciphertext
            stream64[:16] + b"\x00" * 16 + stream64[32:],  # produces leading zeros in ciphertext
            bytes([stream64[0]]) + b"\x00" * 31,
            b"\x00" * 31 + bytes([stream64[31]]),
        ]
        for idx, data in enumerate(payloads):
            with self.subTest(case=idx, length=len(data)):
                with mock.patch.object(self.mod.secrets, "token_bytes", return_value=nonce):
                    got_raw, got_tag = self.mod.sifrele(key, path, prev, data, kimlik=kimlik)
                exp_raw, exp_tag = _ref_sifrele(self.mod, key, path, prev, data, nonce, kimlik)
                self.assertEqual(got_raw, exp_raw)
                self.assertEqual(got_tag, exp_tag)

                parts = self.mod.sifre_ayir(got_raw)
                self.mod.sifre_dogrula(key, path, prev, parts)
                self.assertEqual(self.mod.sifre_ac(key, parts), data)
                self.assertEqual(self.mod.sifre_ac(key, parts), _ref_sifre_ac(self.mod, key, parts))

    def test_exact_length_boundaries_and_180_randomized_payloads(self):
        rng = random.Random(20260103)
        turkish_alphabet = (
            "abcçdefgğhıijklmnoöprsştuüvyz"
            "ABCÇDEFGĞHIİJKLMNOÖPRSŞTUÜVYZ"
            "0123456789 .,;:!?\n-—_()[]\"'/"
        )

        cases = []
        # Exact boundary lengths
        for length in (0, 1, 2, 31, 32, 33, 63, 64, 65):
            cases.append(rng.randbytes(length))
        # 180 randomized Turkish UTF-8 & binary payloads
        for i in range(180):
            if i % 2 == 0:
                size = rng.randint(0, 16384)
                text = "".join(rng.choice(turkish_alphabet) for _ in range(size))
                cases.append(text.encode("utf-8"))
            else:
                size = rng.randint(0, 16384)
                cases.append(rng.randbytes(size))

        for i, payload in enumerate(cases):
            key = rng.randbytes(32)
            prev = rng.randbytes(32)
            nonce = rng.randbytes(16)
            kimlik = self.mod.ESKI_KIMLIK if i % 3 == 0 else rng.randbytes(4)
            path = f"konular/hat/{i:04d}.md"

            with mock.patch.object(self.mod.secrets, "token_bytes", return_value=nonce):
                got_raw, got_tag = self.mod.sifrele(key, path, prev, payload, kimlik=kimlik)
            exp_raw, exp_tag = _ref_sifrele(self.mod, key, path, prev, payload, nonce, kimlik)

            self.assertEqual(got_raw, exp_raw, f"raw mismatch on case {i} (len={len(payload)})")
            self.assertEqual(got_tag, exp_tag, f"tag mismatch on case {i} (len={len(payload)})")

            parts = self.mod.sifre_ayir(got_raw)
            self.mod.sifre_dogrula(key, path, prev, parts)
            dec = self.mod.sifre_ac(key, parts)
            self.assertEqual(dec, payload, f"decrypt mismatch on case {i}")
            self.assertEqual(dec, _ref_sifre_ac(self.mod, key, parts))

    def test_tamper_still_rejected(self):
        rng = random.Random(20260104)
        key = rng.randbytes(32)
        prev = rng.randbytes(32)
        path = "konular/hat/0009.md"
        raw, _ = self.mod.sifrele(key, path, prev, "gizli Türkçe mesaj".encode("utf-8"))
        parts = self.mod.sifre_ayir(raw)
        self.mod.sifre_dogrula(key, path, prev, parts)

        with self.assertRaises(self.mod.SifreHatasi):
            self.mod.sifre_dogrula(key, "konular/hat/0010.md", prev, parts)
        with self.assertRaises(self.mod.SifreHatasi):
            self.mod.sifre_dogrula(key, path, rng.randbytes(32), parts)
        tampered = parts[3][:-1] + bytes([parts[3][-1] ^ 1])
        with self.assertRaises(self.mod.SifreHatasi):
            self.mod.sifre_dogrula(key, path, prev, (parts[0], parts[1], parts[2], tampered, parts[4]))


if __name__ == "__main__":
    unittest.main()
