"""gecmis-import: the keyword exclusion the consent gate promises holds for every export format.

The legacy V2 skill carries its importer as a code block the agent copies verbatim. These tests
run that block exactly as shipped: Turkish capitals and NFD text must still match a lower-case
keyword, Claude and Gemini exports must be filtered on their own fields, and a conversation that
would put an excluded keyword into daily/ must stop the whole write. The consent text must name
every model the legacy compiler can send the imported text to.
"""
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from v3_package_helpers import ROOT, inherited_env

SKILL = ROOT / 'template/.claude/skills/gecmis-import/SKILL.md'
SETUP = ROOT / 'SETUP.md'


def skill_text():
    return SKILL.read_text(encoding='utf-8')


def importer_source():
    """The importer block the skill tells the agent to copy: the stand-alone script."""
    blocks = [b for b in re.findall(r'```python\n(.*?)\n```', skill_text(), re.S)
              if b.startswith('#!/usr/bin/env python3')]
    if len(blocks) != 1:
        raise AssertionError('expected one stand-alone importer script, found %d' % len(blocks))
    return blocks[0]


def chatgpt(title, text, stamp):
    return {'title': title, 'create_time': stamp, 'mapping': {
        'a': {'id': 'a', 'parent': None, 'children': ['b'], 'message': None},
        'b': {'id': 'b', 'parent': 'a', 'children': [], 'message': {
            'author': {'role': 'user'}, 'create_time': stamp,
            'content': {'content_type': 'text', 'parts': [text]}}}}}


def claude(name, text, when, answer='Tamam.'):
    return {'uuid': name, 'name': name, 'created_at': when, 'updated_at': when,
            'chat_messages': [
                {'sender': 'human', 'text': text, 'content': [{'type': 'text', 'text': text}]},
                {'sender': 'assistant', 'text': answer, 'content': [{'type': 'text', 'text': answer}]}]}


def gemini(prompt, when):
    return {'header': 'Gemini Apps', 'title': 'Prompted ' + prompt, 'time': when,
            'products': ['Gemini Apps'], 'activityControls': ['Gemini Apps Activity']}


class GecmisImportFiltersTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.script = self.base / 'import-gecmis.py'
        self.script.write_text(importer_source(), encoding='utf-8')
        self.out = self.base / 'daily'

    def run_import(self, export, *keywords, preview=False, name='conversations.json'):
        source = self.base / name
        source.write_text(json.dumps(export, ensure_ascii=False), encoding='utf-8')
        command = [sys.executable, '-I', str(self.script), str(source), '--out-dir', str(self.out)]
        for word in keywords:
            command += ['--exclude-keyword', word]
        if preview:
            command.append('--preview')
        result = subprocess.run(command, capture_output=True, timeout=120, cwd=str(self.base),
                                env=inherited_env(PYTHONIOENCODING='utf-8'))
        return result.returncode, result.stdout.decode('utf-8'), result.stderr.decode('utf-8')

    def written(self):
        if not self.out.is_dir():
            return ''
        return ''.join(p.read_text(encoding='utf-8') for p in sorted(self.out.iterdir()))

    def test_turkish_capitals_and_nfd_text_match_lower_case_keywords(self):
        export = [
            chatgpt('İlaç dozu', 'Doktorun verdiği İLAÇ dozunu nasıl ayarlarım?', 1735700000),
            chatgpt('Tedavi', 'KISIRLIK tedavisinde sıradaki adım ne?', 1735800000),
            chatgpt('Kontrol', 'SAĞLIK raporumu yorumla.', 1735850000),
            chatgpt('Dosya', unicodedata.normalize('NFD', 'Özel proje notlarım burada.'), 1735870000),
            chatgpt('Haftalık plan', 'Bu hafta ne yapayım?', 1735900000),
        ]
        code, out, err = self.run_import(export, 'ilaç', 'kısırlık', 'sağlık', 'özel proje')
        self.assertEqual(code, 0, out + err)
        body = self.written()
        for needle in ('İLAÇ', 'KISIRLIK', 'SAĞLIK', 'notlarım'):
            self.assertNotIn(needle, unicodedata.normalize('NFC', body))
        self.assertIn('Bu hafta ne yapayım?', body)
        self.assertIn('anahtar kelime: 4', out)

    def test_claude_export_is_filtered_on_its_own_fields(self):
        export = [
            claude('Sağlık sorusu', 'Psikiyatrist randevumu ve depresyon ilacımı konuşalım.',
                   '2025-03-01T10:00:00Z'),
            claude('Gizli konu', 'Bu sohbetin başlığı filtrelenmeli.', '2025-03-01T11:00:00.123456Z'),
            claude('Plan', 'Bu hafta ne yapayım?', '2025-03-02T10:00:00Z'),
        ]
        code, out, err = self.run_import(export, 'depresyon', 'GİZLİ')
        self.assertEqual(code, 0, out + err)
        body = self.written()
        self.assertNotIn('depresyon', body)
        self.assertNotIn('başlığı filtrelenmeli', body)
        self.assertIn('Bu hafta ne yapayım?', body)
        self.assertIn('Claude: Plan', body)  # the title comes from `name`
        self.assertIn('anahtar kelime: 2', out)

    def test_gemini_takeout_prompts_are_filtered_per_record(self):
        export = [
            gemini('İcra dosyamı nasıl kapatırım?', '2025-04-01T09:00:00.000Z'),
            gemini('Bugün hava nasıl?', '2025-04-01T10:00:00.000Z'),
        ]
        code, out, err = self.run_import(export, 'icra', name='MyActivity.json')
        self.assertEqual(code, 0, out + err)
        body = self.written()
        self.assertNotIn('dosyamı', body)
        self.assertIn('Bugün hava nasıl?', body)
        self.assertIn('Gemini', body)

    def test_preview_reports_matches_per_keyword(self):
        export = [chatgpt('İlaç', 'x', 1735700000), chatgpt('Plan', 'y', 1735800000)]
        code, out, err = self.run_import(export, 'ilaç', 'hiçbiri', preview=True)
        self.assertEqual(code, 0, out + err)
        self.assertIn('"ilaç": 1', out)
        self.assertIn('"hiçbiri": 0', out)
        self.assertFalse(self.out.exists())

    def test_write_stops_when_an_excluded_keyword_would_reach_daily(self):
        """The final guard: whatever the field search missed, a keyword never lands in daily/."""
        spec = importlib.util.spec_from_file_location('gecmis_import_under_test', self.script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = self.base / 'conversations.json'
        source.write_text(json.dumps([chatgpt('Plan', 'depresyon notu', 1735700000)]),
                          encoding='utf-8')
        argv = ['import', str(source), '--out-dir', str(self.out), '--exclude-keyword', 'depresyon']
        for preview in (False, True):
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(module, 'searchable_text', lambda *_args: ''), \
                    mock.patch.object(sys, 'argv', argv + (['--preview'] if preview else [])), \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                code = module.main()
            self.assertNotEqual(code, 0, stdout.getvalue())
            self.assertIn('depresyon', stderr.getvalue())
            self.assertFalse(self.out.exists())

    def test_consent_names_every_model_the_compiler_can_use(self):
        text = skill_text()
        gate = text.split('## Zorunlu onay kapısı', 1)[1].split('## Adımlar', 1)[0]
        for needle in ('claude -p', 'agy -p', 'Antigravity'):
            self.assertIn(needle, gate)
        self.assertNotIn("Claude aboneliği üzerinden Claude'a gönderir. Bunun dışında", gate)
        approval = re.search(r'açık onayı istemek\s+ZORUNDADIR: `([^`]+)`', gate)
        self.assertIsNotNone(approval, gate)
        self.assertIn('Antigravity', approval.group(1))
        after = text.split('## Sonra ne olur', 1)[1]
        self.assertIn('Antigravity', after)
        offer = SETUP.read_text(encoding='utf-8').split('geçmiş import', 1)[1][:600]
        self.assertNotIn('nothing is uploaded anywhere', offer)
        self.assertIn('Antigravity', offer)
        self.assertNotIn('—', text)
        self.assertNotIn('–', text)


if __name__ == '__main__':
    unittest.main()
