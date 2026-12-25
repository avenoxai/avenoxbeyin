"""A code block that opens on the line of a list item hides nothing below it. Synthetic data only."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) in sys.path:
    sys.path.remove(str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact  # noqa: E402
import beyin_v3_companion as companion  # noqa: E402

NOW = datetime(2026, 9, 25, 4, 30, tzinfo=timezone.utc)
FILLER = 'Yapılan işin ayrıntısı burada anlatılıyor. ' * 12


class ItemCodeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='compact-item-code-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve() / 'vault'
        self.directory = self.vault / '🔮 850-Companion'
        self.directory.mkdir(parents=True)
        self.state = Path(tmp.name) / 'state'
        companion.save_limits(self.state, {'Last-Session.md': 1000, 'Threads.md': 1000})

    def compact(self, name, text):
        (self.directory / name).write_bytes(text.encode())
        result = compact.compact(self.vault, self.state, now=NOW)['files'][name]
        return result, (self.directory / name).read_bytes().decode()

    def threads(self, code):
        return ('# Threads\n\n## Active Threads\n\n### Site\n- 2026-09-20: taşındı\n- 2026-08-01: kurulum ' + FILLER + '\n'
                + code + '\n### Tez\n- 2026-09-18: bölüm teslimi\n- **Sonraki adım:** danışmana yaz\n\n### Fatura\n'
                '- 2026-09-19: ödeme yarın\n- 2026-08-02: ' + FILLER + '\n')

    def test_topics_below_a_closed_block_keep_their_newest_update(self):
        for code in ('- ```sh\n  npm i\n  ```\n', '1. ~~~\n   npm i\n   ~~~\n', '- a\n  - ```sh\n    npm i\n    ```\n',
                     '-\t```sh\n\tnpm i\n\t```\n', '- ```sh\n  npm i\n'):
            for newline in ('\n', '\r\n'):
                with self.subTest(code=code, newline=newline):
                    result, live = self.compact('Threads.md', self.threads(code).replace('\n', newline))
                    self.assertEqual(result['status'], 'compacted')
                    for current in ('### Tez', 'bölüm teslimi', 'danışmana yaz', '### Fatura', 'ödeme yarın', 'taşındı'):
                        self.assertIn(current, live)
                    self.assertNotIn('kurulum', live)

    def test_an_entry_whose_block_never_closes_stays_with_the_topics_it_hides(self):
        _, live = self.compact('Threads.md', self.threads('```sh\nnpm i\n'))
        for current in ('### Tez', 'danışmana yaz', 'ödeme yarın'):
            self.assertIn(current, live)

    def test_a_block_after_one_that_never_closes_keeps_its_own_end(self):
        text = '# Threads\n\n### Kurulum\n- ```sh\n  npm i\n\nÇıktı:\n```\nhata\n```\n\n### Tez\n- yaz\n'
        for shown in ('hata', '- hata', '# hata'):
            for first in ('  npm i\n', 'npm i\n```\n'):
                with self.subTest(shown=shown, first=first):
                    case = text.replace('  npm i\n', first).replace('hata', shown)
                    self.assertEqual([case[at:].splitlines()[0] for at in companion.headings(case, 3)],
                                     ['### Kurulum', '### Tez'])

    def test_open_work_of_a_card_below_a_block_is_carried(self):
        cards = [f'## 2026-09-{day} 10:00 · iş · a000000{day % 10}\n{body}\n{FILLER}\n\n' for day, body in (
            (24, 'son'), (23, '- ```sh\n  npm i\n  ```'), (22, '**Açık:** kira faturası ödenecek'))]
        _, live = self.compact('Last-Session.md', '# Son oturum\n\n' + ''.join(cards))
        self.assertNotIn('kira', live)
        self.assertIn('kira faturası ödenecek', (self.directory / 'Threads.md').read_text(encoding='utf-8'))

    def test_a_heading_about_work_that_must_be_closed_is_open_work(self):
        for heading in ('Kapanması gereken işler', 'Kapanmayanlar', 'Kapanmamış konular', 'Kapanacak işler',
                        'Kapanması bekleyen işler', 'Kapanmadı'):
            with self.subTest(heading):
                section = f'## {heading}\n\n### Vergi\n- 31 Aralık beyanı\n\n'
                text = self.threads('').replace('### Tez', section + '### Tez')
                self.assertIn('31 Aralık beyanı', companion.excerpt('Threads.md', text))
                _, live = self.compact('Threads.md', text)
                self.assertIn('31 Aralık beyanı', live)


if __name__ == '__main__':
    unittest.main()
