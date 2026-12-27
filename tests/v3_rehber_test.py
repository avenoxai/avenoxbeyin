"""`beyin.py rehber` hands the agent the steps of one job; SKILL.md keeps what every job needs (#1422)."""
import importlib.util
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env, snapshot

SCRIPTS = ROOT / 'template/.claude/scripts'
SKILL = ROOT / 'template/.agents/skills/beyin/SKILL.md'
# What an agent has to know even when it never asks for a section: each rule in the skill's own words.
KEPT = {
    'kapanis': ('yalnız kendi oturumunun kartını yaz; başka oturumların kartlarını ezme, dosyanın tamamını yeniden yazma',
                'beklemeye alınan konuyu gövdesiyle `## Beklemede` bölümüne taşı',
                'Gizli nottan ya da aranmayan klasörden gelen bilgiyi Last-Session.md, Threads.md veya Journal.md dosyasına yazma'),
    'kural': ('kısaltırken ve birleştirirken koşulu ve istisnayı koru', 'önce `Kurallar-Detay.md` notuna aynen kopyala'),
    'arsiv': ('yalnız uyarı açıkça önerirse çalıştır; yedek yoksa dosyayı yeniden yazma',),
    'gorev': ('Aynı ID veya dosya zaten varsa üzerine yazma', "revision'ı tahmin ederek tekrar deneme"),
    'bilgi': ('Kullanıcının farklı bilgi düzeni varsa onu koru', 'elle değiştirme'),
    'kisi': ('hassas bilgiyi kişi notuna yazma; kullanıcı açıkça isterse notu `visibility: private` yap', 'olgu sayma'),
    'calisma-alani': ('önce `rehber calisma-alani` oku', 'bir bağlantı hedefini okuma veya yazma izni vermez'),
    'tercihler': ('yalnız isteneni değiştir, sonucu geri oku', 'İstek olmadan ücretli zamanlayıcı, model runner veya yeni bağımlılık ekleme'),
    'jev': ("Jev'i açma, API anahtarı isteme", '`remote_allowed: false` kayıt yerelde kalır'),
}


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
        tmp = tempfile.TemporaryDirectory(prefix='beyin-rehber-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'Örnek Kasa', self.base / 'state'
        self.vault.mkdir()

    def switch_identity_off(self):
        (self.vault / '.beyin-parts.json').write_text('{"version": 1, "parts": {"seed/companion": "off"}}', encoding='utf-8')

    def run_guide(self, *names, **env):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'rehber', *names], cwd=self.base,
                              env=inherited_env(HOME=str(self.base), **env), capture_output=True, timeout=60)

    def test_privacy_consent_and_data_loss_rules_stay_in_the_skill(self):
        self.assertEqual(set(KEPT), set(self.guide.SECTIONS))  # a new section decides what stays in the skill
        without_identity = self.installer.without_identity_protocol(self.skill)
        for name, rules in KEPT.items():
            for rule in rules:
                self.assertIn(rule, self.skill, name)
                if self.guide.SECTIONS[name][2] and name != 'kapanis':
                    self.assertIn(rule, without_identity, name)
        self.assertIn('Almadığın bölümün komutunu ve kurallarını tahmin etme', without_identity)
        # The workspace commands are named only where their rules are.
        self.assertNotIn('homepage-create', self.skill)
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
        self.installer.install(self.vault, self.state)
        found = {}
        for name, metadata in (('plain', {}), ('named', json.loads('{' + sample[1] + '}'))):
            note = {'source': f'notes/fikirler/{name}.md', 'text': f'# Panel {name}\n\n- Boş durumda ilk adımı gösteren tek düğme',
                    'metadata': {'kind': 'note', 'title': f'Panel {name}', **metadata}}
            (self.base / 'not.json').write_text(json.dumps(note), encoding='utf-8')
            for args in (('note-create', '--file', str(self.base / 'not.json')), ('context', 'müşteriler için bir takvim ekranı çiz')):
                done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args, '--json'], cwd=self.vault,
                                      env=inherited_env(HOME=str(self.base), BEYIN_V3_NO_SPAWN='1'), stdin=subprocess.DEVNULL,
                                      capture_output=True, timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr)
            found[name] = [record['source'] for record in json.loads(done.stdout)['records']]
        self.assertEqual(found, {'plain': [], 'named': ['notes/fikirler/named.md']})

    def test_command_prints_utf8_text_and_touches_nothing(self):
        self.installer.install(self.vault, self.state)
        before = snapshot(self.base)
        listed = self.run_guide()
        self.assertEqual((listed.returncode, listed.stderr), (0, b''))
        self.assertEqual(routes(re.sub(r'(?m)^- ([a-z-]+):', r'- `\1`:', listed.stdout.decode('utf-8').replace('\r\n', '\n'))),
                         {name: when for name, (when, *_) in self.guide.SECTIONS.items()})
        for encoding in ('cp1254', 'ascii'):
            two = self.run_guide('gorev', 'kapanis', PYTHONIOENCODING=encoding)
            self.assertEqual((two.returncode, two.stderr), (0, b''))
            given = self.guide.sections(self.vault)
            self.assertEqual(two.stdout.decode('utf-8').replace('\r\n', '\n'),
                             ''.join(f'# beyin: {name}\n\n{given[name][1]}' + end for name, end in (('gorev', '\n'), ('kapanis', ''))))
        self.assertEqual(json.loads(self.run_guide('kural', '--json').stdout), {'kural': given['kural'][1]})
        # One wrong name: nothing is handed out, and --json keeps the CLI's usage error object.
        for flags in ((), ('--json',)):
            wrong = self.run_guide('gorev', 'yok', *flags, PYTHONIOENCODING='cp1254')
            self.assertEqual((wrong.returncode, wrong.stdout), (2, b''))
            self.assertIn('Bu kasada olmayan bölüm: yok', wrong.stderr.decode('utf-8'))
        error = json.loads(wrong.stderr)
        self.assertEqual((set(error), error['error']), ({'error', 'message'}, 'SystemExit'))
        self.assertEqual(snapshot(self.base), before)

    def test_help_lists_the_command_and_a_leading_vault_option_works(self):
        self.installer.install(self.vault, self.state)
        entry = [sys.executable, str(self.vault / 'beyin.py')]
        run = lambda *args: subprocess.run([*entry, *args], cwd=self.vault, env=inherited_env(HOME=str(self.base)),
                                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertRegex(run('--help', '--tum').stdout.decode('utf-8'), r'(?m)^    rehber ')
        self.assertEqual(run('--vault', '.', 'rehber', 'gorev').stdout, self.run_guide('gorev').stdout)
        # The CLI module lists the name for --help only; it must not fall through to another command.
        direct = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_cli.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), 'rehber'], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        self.assertEqual(direct.returncode, 1)
        self.assertIn('beyin.py rehber', json.loads(direct.stderr)['message'])

    def test_the_receipt_sample_in_the_skill_runs_as_written(self):
        self.installer.install(self.vault, self.state)
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/kaynak.md').write_text('# Kaynak\n', encoding='utf-8')
        sample = re.search(r'```sh\n(python3 beyin\.py receipt .*?)\n```', self.skill, re.S)[1]
        done = subprocess.run([sys.executable, *shlex.split(sample)[1:], '--json'], cwd=self.vault,
                              env=inherited_env(HOME=str(self.base)), capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('hint', json.loads(done.stdout).get('learning') or {})  # its learning line is recognised
        written = ''.join(path.read_text(encoding='utf-8') for path in (self.vault / 'daily').rglob('*.md'))
        self.assertRegex(written, r'(?m)^\W*Öğrenilen: ')

    def test_switched_off_identity_protocol_is_not_handed_out(self):
        self.switch_identity_off()
        self.installer.install(self.vault, self.state)
        self.assertEqual(self.run_guide('kural').returncode, 2)
        self.assertNotIn('Oturum kartını'.encode(), self.run_guide('kapanis').stdout)

    def test_works_without_state_and_names_recovery_when_the_module_is_missing(self):
        self.installer.install(self.vault, self.state)
        (self.state / 'update-journal.json').write_text('{}', encoding='utf-8')
        (self.vault / '.claude/scripts/beyin_v3_rehber.py').rename(self.base / 'saklanan.py')
        broken = self.run_guide('gorev')
        self.assertEqual((broken.returncode, broken.stdout), (1, b''))
        self.assertEqual(json.loads(broken.stderr)['command'], 'beyin.py recover')
        (self.base / 'saklanan.py').rename(self.vault / '.claude/scripts/beyin_v3_rehber.py')
        (self.vault / '.beyin-runtime.json').unlink()
        self.state.rename(self.base / 'baska')
        self.assertEqual(self.run_guide('gorev').returncode, 0)


if __name__ == '__main__':
    unittest.main()
