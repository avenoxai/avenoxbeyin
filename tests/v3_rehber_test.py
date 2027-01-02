"""`beyin.py rehber` hands the agent the steps of one job; SKILL.md keeps what every job needs (#1422)."""
import json
from pathlib import Path
import re
import shlex
import sys
import unittest

from v3_product_test import load_script
from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, run_python, snapshot

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))  # the guide loads its neighbours when it is called
SKILL = ROOT / 'template/.agents/skills/beyin/SKILL.md'
# What an agent has to know even when it never asks for a section: each rule in the skill's own words.
KEPT = {
    'kucuk': (),
    'kapanis': ('yalnız kendi oturumunun kartını yaz; başka oturumların kartlarını ezme, dosyanın tamamını yeniden yazma',
                'beklemeye alınan konuyu gövdesiyle `## Beklemede` bölümüne taşı',
                'Gizli nottan ya da aranmayan klasörden gelen bilgiyi Last-Session.md, Threads.md veya Journal.md dosyasına yazma'),
    'kural': ('kısaltırken ve birleştirirken koşulu ve istisnayı koru', 'önce `Kurallar-Detay.md` notuna aynen kopyala'),
    'arsiv': ('yalnız uyarı açıkça önerirse çalıştır; yedek yoksa dosyayı yeniden yazma',),
    # The commands refuse an existing task and a stale revision themselves; every task write goes through its section.
    'gorev': (), 'gorev-kanit': (), 'geri-al': (),
    'bilgi': ('Kullanıcının farklı bilgi düzeni varsa onu koru', 'elle değiştirme'),
    'kisi': ('hassas bilgiyi kişi notuna yazma; kullanıcı açıkça isterse notu `visibility: private` yap', 'olgu sayma'),
    'calisma-alani': ('önce `rehber calisma-alani` oku', 'bir bağlantı hedefini okuma veya yazma izni vermez'),
    'tercihler': ('yalnız isteneni değiştir, sonucu geri oku', 'İstek olmadan ücretli zamanlayıcı, model runner veya yeni bağımlılık ekleme'),
    'jev': ("Jev'i açma, API anahtarı isteme", '`remote_allowed: false` kayıt yerelde kalır'),
}

def routes(text):
    return dict(re.findall(r'(?m)^- `([a-z-]+)`: (.+)$', text))

class RehberTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guide = load_script(SCRIPTS / 'beyin_v3_rehber.py')
        cls.skill = SKILL.read_text(encoding='utf-8')
        cls.installer = load_script(ROOT / 'scripts/install_v3.py')

    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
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
        return run_python(self.vault / 'beyin.py', ['rehber', *names], self.base,
                          dict(self.env, PYTHONIOENCODING=encoding))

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
        known = set(load_script(ROOT / 'scripts/beyin_v3.py').parser()._subparsers._group_actions[0].choices)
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
        help_text = beyin_here(self.vault, self.env, '--help', '--tum').stdout
        self.assertRegex(help_text, rb'(?m)^ +rehber ')
        explicit = beyin_here(self.vault, self.env, '--vault', '.', 'rehber', 'gorev')
        self.assertEqual(explicit.stdout, self.guide_text('gorev').stdout)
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
        for flags in ((), ('--json',)):
            wrong = self.guide_process('cp1254', 'gorev', 'yok', *flags)
            self.assertEqual((wrong.returncode, wrong.stdout), (2, b''))
            self.assertIn('Bu kasada olmayan bölüm: yok', wrong.stderr.decode('utf-8'))
        error = json.loads(wrong.stderr)
        self.assertEqual((set(error), error['error']), ({'error', 'message'}, 'SystemExit'))
        self.assertEqual(snapshot(self.base), before)
        direct = run_here(self.vault / '.claude/scripts/beyin_v3_cli.py',
                          ['--vault', self.vault, '--state', self.state, 'rehber'], self.vault, self.env)
        self.assertEqual(direct.returncode, 1)
        self.assertIn('beyin.py rehber', json.loads(direct.stderr)['message'])

    def test_a_new_note_in_a_folder_of_the_user_opens_as_the_skill_says(self):
        self.install()
        sample = json.loads(re.search(r'`(\{"source":"Kişiler/[^`]*\})`', self.skill)[1])
        (self.vault / 'Kişiler').mkdir()
        request = self.vault / '.beyin-note-write/kisi.json'
        request.parent.mkdir(exist_ok=True)
        request.write_text(json.dumps(sample), encoding='utf-8')
        done = beyin_here(self.vault, self.env, 'note-edit', '--file', str(request))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual((self.vault / sample['source']).read_text(encoding='utf-8'), sample['content'])

    def test_the_receipt_sample_in_the_guide_runs_as_written(self):
        self.install()
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/kaynak.md').write_text('# Kaynak\n', encoding='utf-8')
        sample = re.search(r'```sh\n(python3 beyin\.py receipt .*?)\n```', self.guide.SECTIONS['kapanis'][2], re.S)[1]
        done = beyin_here(self.vault, self.env, *shlex.split(sample)[2:], '--json')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('hint', json.loads(done.stdout).get('learning') or {})  # its learning line is recognised
        written = ''.join(path.read_text(encoding='utf-8') for path in (self.vault / 'daily').rglob('*.md'))
        self.assertRegex(written, r'(?m)^\W*Öğrenilen: ')
        # The receipt closes the lessons its session staged before it from the same source, so the guide stages one after it.
        later = re.search(r'receipt\'ten sonra `python3 beyin\.py (learn [^`]+)`', self.guide.SECTIONS['kapanis'][2])
        self.assertTrue(later, 'the guide stages a lesson before the receipt that closes it')
        beyin_here(self.vault, self.env, *shlex.split(later[1]))
        listed = beyin_here(self.vault, self.env, 'learn', '--list', '--all')
        self.assertEqual([row['candidate'] for row in json.loads(listed.stdout)['candidates']], ['Öğrenim'])

    def test_the_closing_request_writes_card_topic_and_receipt_beside_other_sessions(self):
        self.install()
        companion = self.vault / '\U0001f52e 850-Companion'
        last, threads = companion / 'Last-Session.md', companion / 'Threads.md'
        other = '## 2026-12-28 09:00 \u00b7 eski \u00b7 0123abcd\nBa\u015fka oturumun kart\u0131.\n'
        last.write_text('# Son oturum\n\n' + other, encoding='utf-8')
        threads.write_text('# Threads\n\n## Active Threads\n\n### Konu\nThreads.md i\u00e7inde tek bir kez ge\u00e7en metin\n', encoding='utf-8')
        (self.vault / 'klasor').mkdir()
        (self.vault / 'klasor/not.md').write_text('# Not\n', encoding='utf-8')
        own = self.guide.SECTIONS['kapanis'][1]
        request = json.loads(next(line for line in own.splitlines() if line.startswith('{')))
        command = shlex.split(re.search(r'```sh\n(python3 beyin\.py checkpoint .*?)\n```', own)[1])[2:]
        session = 'ab12' * 6
        file = self.vault / '.beyin-note-write/kapanis.json'
        file.parent.mkdir(exist_ok=True)
        for body in (request['card']['body'], 'Kart\u0131n son hali.'):
            request['card']['body'] = body
            file.write_text(json.dumps(request), encoding='utf-8')
            done = beyin_here(self.vault, self.env, *({'ISTEK_JSON': str(file), 'SESSION': session}.get(part, part) for part in command))
            self.assertEqual(done.returncode, 0, done.stderr)
            result = json.loads(done.stdout)
            self.assertEqual((result['status'], result['steps']['receipt']), ('succeeded', 'succeeded'))
            self.assertFalse(file.exists())
            text = last.read_text(encoding='utf-8')
            self.assertRegex(text, r'(?m)^## \d{4}-\d{2}-\d{2} \d{2}:\d{2} \u00b7 k\u0131sa etiket \u00b7 ' + session[:8])
            self.assertIn(body, text)
            self.assertIn(other, text)
        self.assertEqual(text.count(session[:8]), 1)  # the second request renewed the card
        self.assertIn('g\u00fcncel hali', threads.read_text(encoding='utf-8'))

    def test_a_small_change_done_as_the_guide_says_is_written_and_recorded(self):
        self.install()
        guide = self.guide.SECTIONS['kucuk'][2]
        note = self.vault / 'klasor/not.md'
        note.parent.mkdir()
        note.write_text('# Not\n\nmevcut metin\n', encoding='utf-8')
        task = {'source': 'tasks/gorev.md', 'text': 'Fatura.', 'metadata': {'id': 'gorev-id', 'title': 'Fatura', 'kind': 'task',
                'revision': 1, 'status': 'active', 'owner': 'Deniz', 'visibility': 'internal'}}
        request = self.vault / '.beyin-note-write/istek.json'
        request.parent.mkdir(exist_ok=True)

        def run(*args):
            done = beyin_here(self.vault, self.env, *args, '--json')
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)
        request.write_text(json.dumps(task), encoding='utf-8')
        run('task-create', '--file', str(request))
        edit, close = (json.loads(line) for line in guide.splitlines() if line.startswith('{'))
        edit['expected_sha256'] = run('note-read', edit['source'])['sha256']
        steps = [shlex.split(step)[2:] for step in re.search(r'```sh\n(.*)\n```', guide)[1].split(' && ')]
        self.assertEqual([step[0] for step in steps], ['note-edit', 'receipt'])
        for command, sample in (('note-edit', edit), ('task-update', close)):
            request.write_text(json.dumps(sample), encoding='utf-8')
            run(command, *[str(request) if part == 'ISTEK_JSON' else part for part in steps[0][1:]])
            self.assertFalse(request.exists())  # no step of the guide deletes it
        record = run(*steps[-1])
        self.assertNotIn('hint', record.get('learning') or {})  # its learning line is recognised
        self.assertIn('yeni metin', note.read_text(encoding='utf-8'))
        self.assertIn('"status": "done"', (self.vault / 'tasks/gorev.md').read_text(encoding='utf-8'))
        self.assertNotIn('mevcut metin', note.read_text(encoding='utf-8'))
        # The second message of a longer job left the card of the first one behind in 3 of 6 sessions.
        self.assertIn('bu oturumda kart yazdıysan değişikliği o karta da işle', self.guide.SECTIONS['kucuk'][1])
        # A rule is kept in Kurallar.md: named as a lesson too, Stop asked for a knowledge note and the answer came twice.
        rule = re.search(r'Kurallar\.md.*`(Öğrenilen: [^`]+)`', self.guide.SECTIONS['kucuk'][1])[1]
        self.assertEqual(load_script(SCRIPTS / 'beyin_v3_learning.py').receipt_learning(rule), ('none', ()))
        # Larger work is sent to the full steps, a deliberate choice of this section.
        self.assertIn('`rehber kapanis`', guide)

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
