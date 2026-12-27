"""`beyin.py rehber` hands the agent the steps of one job; SKILL.md keeps what every job needs (#1422)."""
import importlib.util
import json
from pathlib import Path
import re
import re
import shlex
import sys
import unittest

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, run_python, snapshot

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))  # the guide loads its neighbours when it is called
SKILL = ROOT / 'template/.agents/skills/beyin/SKILL.md'
SENTENCE = re.compile(r'(?:(?<=[.!?])|(?<=\*\*))(?<!\(ör\.) (?=[A-ZÇĞİÖŞÜ`*"“])')
# A sentence with one of these words is about privacy, consent or losing data until someone has read it.
GUARDED = re.compile(r'private|gizli|görünürlü|güvenil|engellen|\bizin|\bizn|yetki|onay|ezme|silme|üzerine yaz|yeniden yaz|'
                     r'yedek|yedeğ|çakışma|conflict|\bkoru\b|yeniden oku|yazmayın|değiştirmeyin', re.I)
# Read: these describe what a command does or say nothing an agent could break.
DESCRIPTIVE = ('Komut ana companion klasöründeki', 'Taşımadan sonra hala sınırı aşan', '- Kullanıcı izinli mevcut notlardan',
               'Kaynak kimliği, değer ve gizli', 'Son kaydı ve gerektiğinde `doctor`')
# Guarded sentences the word list above cannot see.
ALSO_GUARDED = (
    'Varsa `## Previous`', 'Başlıklardan ibaret bir listeye', 'İç muhakeme dökümü', "Geçici JSON'u kullanıcı içerik",
    'Ayrıntı gerekiyorsa eski maddenin', 'Paralel oturum uyarısında', '`python3 beyin.py companion-compact`',
    'Arşivi bağlama yükleme;', 'Kullanıcının farklı bilgi düzeni', 'Yalnız basename taşıyan',
    'Kasa dışındaki dosyaya erişim', 'Bağlanacak mevcut esas notları', 'Yalnız gösterilecek bilgi için',
    'Kasa dışındaki dosyayı yerinde', 'Kanıt iki kaydı ayırmıyorsa', 'Senin tahminin',
    'Önce `python3 beyin.py preferences`', 'Seyrek kontrol veya manuel modda', 'İstek olmadan ücretli',
    'Checkpoint çıktısındaki hedefte', 'Hedefi paylaşılan Last-Session', 'Kullanıcı istemeden açma, API',
    'Kullanıcı kapatmayı istediğinde', 'Otomatik tur danışması', 'Gönderim kuralları',
    'Varsayılan V3 motoru Luna, Sonnet', 'Kullanıcının ayrıca açıkça etkinleştirdiği Jev auto_context',
    'Kullanıcı bu danışmanı etkinleştirmişse', 'Geçici fikirleri tercihe')


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def routes(text):
    return dict(re.findall(r'(?m)^- `([a-z-]+)`: (.+)$', text))


class RehberTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guide = load(SCRIPTS / 'beyin_v3_rehber.py', 'beyin_v3_rehber_under_test')
        cls.skill = SKILL.read_text(encoding='utf-8')
        cls.installer = load(ROOT / 'scripts/install_v3.py', 'beyin_rehber_installer')


    def setUp(self):
        tmp = ScratchDirectory(prefix='beyin-rehber-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'Örnek Kasa', self.base / 'state'
        self.vault.mkdir()
        self.env = inherited_env(HOME=str(self.base), BEYIN_V3_NO_SPAWN='1')

    def install(self):
        result = install_here(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def switch_identity_off(self):
        (self.vault / '.beyin-parts.json').write_text('{"version": 1, "parts": {"seed/companion": "off"}}', encoding='utf-8')

    def guide_text(self, *names):
        return beyin_here(self.vault, self.env, 'rehber', *names)

    def guide_process(self, encoding, *names):
        """As an agent on a system with another console encoding starts it."""
        return run_python(self.vault / 'beyin.py', ['rehber', *names], self.base,
                          dict(self.env, PYTHONIOENCODING=encoding))

    def test_privacy_consent_and_data_loss_rules_stay_in_the_skill(self):
        # An agent that never asks for a section must not miss a rule that protects the user.
        found = set()
        without_identity = self.installer.without_identity_protocol(self.skill)
        for name, (_, own, shared) in self.guide.SECTIONS.items():
            for text, skill in ((own + shared, self.skill), (shared.replace(self.guide.GOAL_TO_CARD, ''), without_identity)):
                lines = [line for line in text.splitlines() if not line.startswith(('{', '```'))]
                for sentence in (part for line in lines for part in SENTENCE.split(line)):
                    named = [opening for opening in ALSO_GUARDED if sentence.startswith(opening)]
                    found.update(named)
                    if named or GUARDED.search(sentence) and not sentence.startswith(DESCRIPTIVE):
                        self.assertIn(sentence, skill, name)
        self.assertEqual(found, set(ALSO_GUARDED))
        # Agents in a live trial edited a card by hand and deleted the note backups.
        self.assertIn('doğrudan dosya araçlarıyla düzenleme.', self.skill)
        self.assertIn('klasörünü ve içindeki yedekleri silme;', self.skill)

    def test_the_skill_names_exactly_the_sections_each_edition_gets(self):
        editions = [self.skill, self.installer.without_identity_protocol(self.skill)]
        for off, text in enumerate(editions):
            if off:
                self.switch_identity_off()
            given = self.guide.sections(self.vault)
            self.assertEqual(routes(text), {name: when for name, (when, _) in given.items()})
            for call in re.findall(r'beyin\.py rehber ([a-z -]+)`', text):
                self.assertLessEqual(set(call.split()), set(given), call)
        self.assertLess(set(given), set(self.guide.SECTIONS))
        self.assertNotIn('Last-Session', text + ''.join(body for _, body in given.values()))
        self.assertIn('beyin.py receipt', given['kapanis'][1])

    def test_every_json_sample_is_valid_and_every_command_exists(self):
        text = self.skill + ''.join(own + shared for _, own, shared in self.guide.SECTIONS.values())
        samples = [line for line in text.splitlines() if line.startswith('{')]
        self.assertGreaterEqual(len(samples), 6)
        for sample in samples:
            json.loads(sample)
        known = set(re.findall(r'add_parser\(\s*"([a-z-]+)"', (ROOT / 'scripts/beyin_v3.py').read_text(encoding='utf-8')))
        self.assertLessEqual(set(re.findall(r'beyin\.py ([a-z-]+)', text)), known | {'rehber', 'update'})

    def test_an_idea_note_written_as_the_guide_says_arrives_with_the_request(self):
        # The note never says "takvim" or "randevu" in its title or body: only the words the guide asks for can match (#1835).
        sample = re.search(r'`("aliases":\[[^`]*\])`\. Fikir', self.guide.SECTIONS['bilgi'][2])
        self.assertIsNotNone(sample, 'the guide does not say how an idea note is found again')
        self.install()
        found = {}
        for name, metadata in (('plain', {}), ('named', json.loads('{' + sample[1] + '}'))):
            note = {'source': f'notes/fikirler/{name}.md', 'text': f'# Panel {name}\n\n- Boş durumda ilk adımı gösteren tek düğme',
                    'metadata': {'kind': 'note', 'title': f'Panel {name}', **metadata}}
            (self.base / 'not.json').write_text(json.dumps(note), encoding='utf-8')
            for args in (('note-create', '--file', str(self.base / 'not.json')), ('context', 'müşteriler için bir takvim ekranı çiz')):
                done = beyin_here(self.vault, self.env, *args, '--json')
                self.assertEqual(done.returncode, 0, done.stderr)
            found[name] = [record['source'] for record in json.loads(done.stdout)['records']]
        self.assertEqual(found, {'plain': [], 'named': ['notes/fikirler/named.md']})

    def test_command_prints_utf8_text_and_touches_nothing(self):
        self.install()
        before = snapshot(self.base)
        listed = self.guide_text()
        self.assertEqual((listed.returncode, listed.stderr), (0, b''))
        self.assertEqual(routes(re.sub(r'(?m)^- ([a-z-]+):', r'- `\1`:', listed.stdout.decode('utf-8').replace('\r\n', '\n'))),
                         {name: when for name, (when, *_) in self.guide.SECTIONS.items()})
        given = self.guide.sections(self.vault)
        for encoding in ('cp1254', 'ascii'):
            two = self.guide_process(encoding, 'gorev', 'kapanis')
            self.assertEqual((two.returncode, two.stderr), (0, b''))
            self.assertEqual(two.stdout.decode('utf-8').replace('\r\n', '\n'),
                             ''.join(f'# beyin: {name}\n\n{given[name][1]}' + end for name, end in (('gorev', '\n'), ('kapanis', ''))))
        self.assertEqual(json.loads(self.guide_text('kural', '--json').stdout), {'kural': given['kural'][1]})
        # One wrong name: nothing is handed out, and --json keeps the CLI's usage error object.
        for flags in ((), ('--json',)):
            wrong = self.guide_process('cp1254', 'gorev', 'yok', *flags)
            self.assertEqual((wrong.returncode, wrong.stdout), (2, b''))
            self.assertIn('Bu kasada olmayan bölüm: yok', wrong.stderr.decode('utf-8'))
        error = json.loads(wrong.stderr)
        self.assertEqual((set(error), error['error']), ({'error', 'message'}, 'SystemExit'))
        # A leading --vault option works, and --help names the command.
        self.assertEqual(beyin_here(self.vault, self.env, '--vault', '.', 'rehber', 'gorev').stdout,
                         self.guide_text('gorev').stdout)
        self.assertRegex(beyin_here(self.vault, self.env, '--help', '--tum').stdout.decode('utf-8'),
                         r'(?m)^    rehber ')
        self.assertEqual(snapshot(self.base), before)
        # The CLI module lists the name for --help only; it must not fall through to another command.
        direct = run_here(self.vault / '.claude/scripts/beyin_v3_cli.py',
                          ['--vault', self.vault, '--state', self.state, 'rehber'],
                          self.vault, self.env)
        self.assertEqual(direct.returncode, 1)
        self.assertIn('beyin.py rehber', json.loads(direct.stderr)['message'])

    def test_the_receipt_sample_in_the_skill_runs_as_written(self):
        self.install()
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/kaynak.md').write_text('# Kaynak\n', encoding='utf-8')
        sample = re.search(r'```sh\n(python3 beyin\.py receipt .*?)\n```', self.skill, re.S)[1]
        done = beyin_here(self.vault, self.env, *shlex.split(sample)[2:], '--json')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('hint', json.loads(done.stdout).get('learning') or {})  # its learning line is recognised
        written = ''.join(path.read_text(encoding='utf-8') for path in (self.vault / 'daily').rglob('*.md'))
        self.assertRegex(written, r'(?m)^\W*Öğrenilen: ')

    def test_switched_off_identity_protocol_is_not_handed_out(self):
        self.switch_identity_off()
        self.install()
        self.assertEqual(self.guide_text('kural').returncode, 2)
        self.assertNotIn('Oturum kartını'.encode(), self.guide_text('kapanis').stdout)

    def test_works_without_state_and_names_recovery_when_the_module_is_missing(self):
        self.install()
        (self.state / 'update-journal.json').write_text('{}', encoding='utf-8')
        (self.vault / '.claude/scripts/beyin_v3_rehber.py').rename(self.base / 'saklanan.py')
        broken = self.guide_text('gorev')
        self.assertEqual((broken.returncode, broken.stdout), (1, b''))
        self.assertEqual(json.loads(broken.stderr)['command'], 'beyin.py recover')
        (self.base / 'saklanan.py').rename(self.vault / '.claude/scripts/beyin_v3_rehber.py')
        (self.vault / '.beyin-runtime.json').unlink()
        self.state.rename(self.base / 'baska')
        self.assertEqual(self.guide_text('gorev').returncode, 0)


if __name__ == '__main__':
    unittest.main()
