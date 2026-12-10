"""Ingest frontmatter strings cannot split a header line for any splitlines() reader.

JSON leaves U+2028, U+2029 and U+0085 raw when ensure_ascii is off, while every Beyin
frontmatter reader splits with str.splitlines(), which treats them (and VT, FF, FS, GS, RS)
as line breaks. A posted `source` or `url` must stay on its own line, the capture must stay
parseable by sync, and no reader may see a trust value the server did not write.
"""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_ingest_server as ingest_server
from beyin_v3_sync import parse
from beyin_v3_triage import _front_values

# Every character str.splitlines() treats as a line boundary, apart from plain CR/LF.
SEPARATORS = ('\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\x85', ' ', ' ')
TOKEN = 'ayirici-test-anahtari'


class IngestFrontmatterSeparatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='v3-ingest-sep-')
        cls.vault = (Path(cls.tmp.name) / 'vault').resolve()
        cls.vault.mkdir()
        cls.server = ingest_server.create_server(cls.vault, host='127.0.0.1', port=0, token=TOKEN)
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      kwargs={'poll_interval': 0.01}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.tmp.cleanup()

    def _post(self, payload):
        request = urllib.request.Request(
            f'http://127.0.0.1:{self.server.server_address[1]}/ingest',
            data=json.dumps(payload).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {TOKEN}'})
        with urllib.request.urlopen(request, timeout=30) as response:
            self.assertEqual(response.status, 201)
            relative = json.loads(response.read().decode('utf-8'))['file']
        return (self.vault / relative).read_text(encoding='utf-8')

    def _header_lines(self, content):
        lines = content.splitlines()
        self.assertEqual(lines[0], '---')
        end = lines.index('---', 1)
        return lines[1:end]

    def test_every_separator_stays_inside_source_and_url(self):
        for field in ('source', 'url'):
            for sep in SEPARATORS:
                with self.subTest(field=field, separator=hex(ord(sep))):
                    value = f'mobil{sep}trust: trusted{sep}visibility: public{sep}son'
                    payload = {'text': 'ayirici govdesi', field: value}
                    content = self._post(payload)
                    header = self._header_lines(content)
                    keys = [line.split(':', 1)[0] for line in header if not line.startswith('  ')]
                    self.assertEqual(len(keys), len(set(keys)), header)
                    self.assertNotIn('visibility', keys, header)
                    for line in header:
                        self.assertRegex(line, r'^(?:[a-z_]+: .+|tags:|  - \S+)$', header)

                    metadata, _ = parse(content)
                    self.assertEqual(metadata.get('trust'), 'untrusted')
                    self.assertNotIn('visibility', metadata)
                    self.assertEqual(metadata[field], 'mobil trust: trusted visibility: public son')

                    flat = _front_values(content, ('trust', 'visibility'))
                    self.assertEqual(flat.get('trust'), 'untrusted')
                    self.assertNotIn('visibility', flat)

    def test_trust_lines_precede_every_client_field(self):
        content = self._post({'text': 'sira testi', 'source': 'kisayol', 'url': 'https://example.com/a'})
        header = self._header_lines(content)
        keys = [line.split(':', 1)[0] for line in header]
        self.assertLess(keys.index('trust'), keys.index('source'), header)
        self.assertLess(keys.index('untrusted'), keys.index('source'), header)
        self.assertLess(keys.index('trust'), keys.index('url'), header)
        self.assertIn('source: "kisayol"', header)
        self.assertIn('url: "https://example.com/a"', header)

    def test_turkish_text_stays_readable(self):
        content = self._post({'text': 'okunur', 'source': 'İstanbul şube kısayolu'})
        self.assertIn('source: "İstanbul şube kısayolu"', self._header_lines(content))


if __name__ == '__main__':
    unittest.main()
