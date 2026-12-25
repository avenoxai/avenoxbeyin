import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as runtime
import beyin_v3_passage as passage
import beyin_v3_passage_store as passage_store


def _make_record(record_id, text, source, updated_at='2026-12-01T10:00:00Z'):
    return {
        'id': record_id,
        'source': source,
        'source_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
        'text': text,
        'title': '',
        'kind': 'note',
        'status': 'active',
        'visibility': 'internal',
        'updated_at': updated_at,
        'facts': {},
        'aliases': [],
        'project': None,
        'revision': 1,
    }


class TurkishVerbalNounJussiveTests(unittest.TestCase):
    def test_case_marked_verbal_nouns_keep_noun_stem(self):
        cases = (
            ('yapılandırma', 'yapılandırmasını', 'yapılandırmasına', 'yapılandırması', 'yapılandırmasında'),
            ('sözleşme', 'sözleşmesini', 'sözleşmesine', 'sözleşmesi', 'sözleşmesinde'),
            ('görüşme', 'görüşmesini', 'görüşmesine', 'görüşmesi', 'görüşmesinde'),
            ('çalışma', 'çalışmasını', 'çalışmasına', 'çalışması', 'çalışmasında'),
            ('araştırma', 'araştırmasını', 'araştırmasına', 'araştırması', 'araştırmasında'),
            ('düzeltme', 'düzeltmesini', 'düzeltmesine', 'düzeltmesi', 'düzeltmesinde'),
            ('gelişme', 'gelişmesini', 'gelişmesine', 'gelişmesi', 'gelişmesinde'),
            ('konuşma', 'konuşmasını', 'konuşmasına', 'konuşması', 'konuşmasında'),
            ('değişme', 'değişmesini', 'değişmesine', 'değişmesi', 'değişmesinde'),
            ('tartışma', 'tartışmasını', 'tartışmasına', 'tartışması', 'tartışmasında'),
            ('üretme', 'üretmesini', 'üretmesine', 'üretmesi', 'üretmesinde'),
            ('gösterme', 'göstermesini', 'göstermesine', 'göstermesi', 'göstermesinde'),
        )
        for group in cases:
            base_stem = runtime._stem(runtime._fold(group[0]))
            for form in group[1:]:
                with self.subTest(base=group[0], form=form):
                    self.assertEqual(runtime._stem(runtime._fold(form)), base_stem)

    def test_true_negative_jussive_verbs_keep_verb_stem(self):
        cases = (
            ('çalışıyor', 'çalışmasın'),
            ('çalışıyor', 'çalışmasınlar'),
            ('yapılandırdı', 'yapılandırmasın'),
            ('sözleşti', 'sözleşmesin'),
            ('sözleşti', 'sözleşmesinler'),
            ('kuruldu', 'kurulmasın'),
            ('kaydetti', 'kaydetmesin'),
            ('düzeltti', 'düzeltmesin'),
            ('görüştü', 'görüşmesin'),
        )
        for verb, jussive in cases:
            with self.subTest(verb=verb, jussive=jussive):
                self.assertEqual(
                    runtime._stem(runtime._fold(jussive)),
                    runtime._stem(runtime._fold(verb)),
                )

    def test_end_to_end_retrieval_matches_verbal_noun_and_blocks_verb_false_positive(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            state = Path(tmp) / 'state'
            (vault / 'knowledge').mkdir(parents=True)
            state.mkdir(parents=True)
            store = runtime.MemoryStore(state, vault)
            try:
                notes = [
                    ('sozlesme', 'Müşteri sözleşmesini dün imzaladık.', 'knowledge/sozlesme.md'),
                    ('yapilandirma', 'Sunucu yapılandırmasını geçen hafta yeniledik.', 'knowledge/yapilandirma.md'),
                    ('calisma', 'Ekibin çalışmasını toplantıda inceledik.', 'knowledge/calisma.md'),
                    ('ekip_verb', 'Ekip gece geç saate kadar çalıştı.', 'knowledge/ekip.md'),
                ]
                for rid, body, rel in notes:
                    target = vault / rel
                    target.write_text(body, encoding='utf-8')
                    store.ingest(_make_record(rid, body, rel))

                strict_sozlesme = [r['id'] for r in store.context_for('codex', 'müşteri sözleşmesi', strict=True)['records']]
                self.assertEqual(strict_sozlesme, ['sozlesme'])

                strict_yap = [r['id'] for r in store.context_for('codex', 'sunucu yapılandırması', strict=True)['records']]
                self.assertEqual(strict_yap, ['yapilandirma'])

                explicit_sozlesme = [r['id'] for r in store.retrieve('müşteri sözleşmesi', explicit=True)['records']]
                self.assertIn('sozlesme', explicit_sozlesme)

                # "ekip çalıştı" must match the verb note, not the verbal noun note "çalışmasını".
                strict_verb = [r['id'] for r in store.context_for('codex', 'ekip çalıştı', strict=True)['records']]
                self.assertEqual(strict_verb, ['ekip_verb'])
            finally:
                store.close()

    def test_passage_probe_exercises_verbal_noun_jussive_rule(self):
        expected = hashlib.sha256(" ".join(sorted(passage._passage_tokens("sözleşmesini"))).encode()).hexdigest()[:16]
        self.assertEqual(passage._VERBAL_NOUN_PROBE, expected)
        self.assertIn(expected, passage._FORMAT)
        old_token = hashlib.sha256(b"sozlest").hexdigest()[:16]
        self.assertNotEqual(passage._VERBAL_NOUN_PROBE, old_token)

    def test_passage_cache_invalidates_across_probe_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            old_probe = (
                "Kütüphanesindeki notlarımızı güncellediler, kutudakini; running tests quickly İstanbul ŞEHİR 2026 kurulmalı metni claude"
                " çalışıyor devri claude-mem məktəb GÖREV-42 2026-12-01-ADR-42"
            )
            old_params = [
                passage.BLOCK_TARGET,
                passage.BLOCK_OVERLAP,
                hashlib.sha256(" ".join(sorted(passage._passage_tokens(old_probe + " D-68"))).encode()).hexdigest()[:16],
            ]
            old_format = passage.json.dumps(
                [passage_store.VERSION, sys.byteorder, passage.CACHE_VERSION, old_params, passage.unicodedata.unidata_version],
                separators=(",", ":"),
            )
            self.assertNotEqual(old_format, passage._FORMAT)
            saved = passage_store.save(state, old_format, 'missing', [], {}, {})
            self.assertTrue(saved)
            self.assertFalse(passage.cache_current(state))


if __name__ == '__main__':
    unittest.main()
