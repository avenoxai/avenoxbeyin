#!/usr/bin/env python3
"""Beyin in English for the first steps: install, doctor, sync and update.

    python3 beyin_en.py install --vault ~/notes
    python3 beyin_en.py doctor --vault ~/notes

Runs the ordinary command and translates its output line by line. A line this file does not know
stays in Turkish. Beyin itself is not changed.
"""
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
# (Turkish line, English line). {} is a value: a path, a number, a note name. It is never translated.
LINES = [
    # install
    ('Beyin kuruldu: {}', 'Beyin installed in {}'),
    ('Yarıda kalan kurulum tamamlandı: {}', 'Finished the interrupted installation in {}'),
    ('Kimlik ve devir notların bu klasörde: {}', 'Your profile and handoff notes are in {}'),
    ("Aynı adlı kendi skill'lerin olduğu gibi kaldı: {}", 'Your own skills with the same names were kept: {}'),
    ('Aranmayan klasörler: {}', 'Folders that are not searched: {}'),
    ('Adı özel görünen ama aranan klasörler: {}. Aranmasın istersen kasa klasöründe: {}, ardından {}',
     'These folders look private but ARE searched: {}. To leave the first one out, run in the notes folder: {}, then {}'),
    ('Terminal komutu hazır: beyin ({})', 'Terminal command ready: beyin ({})'),
    ('Şimdi bu klasörü Claude Code, Codex ya da kullandığın uygulamada aç ve yeni bir sohbet başlat.',
     'Now open this folder in Claude Code, Codex or your own client and start a new chat.'),
    ("İlk mesajın şu olabilir: Beni tanımak için birkaç kısa soru sor ve cevaplarımı Beyin'e kaydet.",
     'A good first message: Ask me a few short questions to get to know me and save my answers to Beyin. Write my notes in English.'),
    ('Codex kullanıyorsan ilk sohbette /hooks yaz ve Beyin kancalarını onayla; onaya kadar hafıza kendiliğinden gelmez.',
     'In Codex, type /hooks in the first chat and approve the Beyin hooks. Until then nothing is recalled on its own.'),
    # doctor
    ('Her şey yolunda; yapmanız gereken bir şey yok.', 'All is well. Nothing to do.'),
    ('Her şey yolunda; sırada ilk oturumu açmak var.', 'All is well. Next, open your first session.'),
    ('Bakmanız gereken {} şey var.', 'Things that need your attention: {}'),
    ('Notlarınız henüz okunmadı. Okumak için: {}', 'Your notes have not been read yet. To read them: {}'),
    ('İlk adım: bu klasörü Claude Code ya da Codex ile açıp bir mesaj yazın. Codex kancalar için onay ister: /hooks yazıp '
     'Beyin kancalarını onaylayın, onaya kadar otomatik hafıza çalışmaz.',
     'First step: open this folder in Claude Code or Codex and send a message. In Codex, type /hooks and approve the Beyin hooks.'),
    ('Henüz gerçek bir istemci oturumu gözlenmedi; ilk sohbetinizde izlenmeye başlar (Codex, Kiro ve Antigravity önce güven '
     'onayı ister).', 'No session seen yet. That changes with your first chat (Codex, Kiro and Antigravity ask for trust first).'),
    ('Oturum olayları normal şekilde gözleniyor.', 'Sessions are seen as they should be.'),
    ('İşlenmeyi bekleyen oturum olayları var; eşitlemek için: {}', 'Session events are waiting. To process them: {}'),
    ('Kontrol gerektiren bir sorun var; ayrıntılar aşağıda listelenmiştir.', 'Something needs a look. Details below.'),
    ('Bekleyen iş: {}', 'Waiting events: {}'),
    ('{}: olay görüldü', '{}: session seen'),
    ('Henüz oturum gözlenmeyen istemciler: {}', 'No session yet in: {}'),
    ('Akıllı bağlam desteği (Jev): kapalı (ek işlem gerekmiyor).', 'Smart context (Jev): off. Nothing to do.'),
    ('Ortam ayarları (bilgi): {}; bunlar bu komutun ortamı, kanca ortamı farklı olabilir.',
     'Environment settings of this command: {}. The hooks may have others.'),
    ('Son bilgi damıtması: henüz kavram notu damıtılmadı (toplam {} oturum kaydı; çalıştıkça oluşur)',
     'No concept notes yet ({} session records). They come with use.'),
    ('Özel: {} not (bilgi).', 'Private notes: {}'),
    ('Özel: {} not, aranmayan klasörler: {} (bilgi). Bu klasörlerin adı {}',
     'Private notes: {}. Folders not searched because of their name: {}. A note is searched once you move it elsewhere.'),
    ('Özel: aranmayan klasörler: {} (bilgi). Bu klasörlerin adı {}',
     'Folders not searched because of their name: {}. A note is searched once you move it elsewhere.'),
    ("Kök sınırı (bilgi): kasa kökünde .obsidian yok; Obsidian'da tam olarak bu klasörü açın.",
     'If you use Obsidian, open exactly this folder as the vault.'),
    ('Gizlilik (bilgi): adı özel ya da finansal içerik gibi görünen bu üst klasörler indekslenir: {}. Aramada ve bağlamda '
     'görünmesini istemiyorsanız indeks dışında tutun: {}, ardından {}',
     'These folders look private but ARE searched: {}. To leave them out: {}, then {}'),
    ('Yedek (bilgi): Bu kasanın ikinci kopyası doğrulanamadı; başka yolla aldığınız yedek burada görünmez. Disk arızasına '
     'karşı ayrı bir kopya tutun. Nasıl yapılır: {}', 'Backup: no second copy found. Keep one in case the disk fails: {}'),
    ('Yedek (bilgi): Git uzak adresi ayarlı; güncel ve geri yüklenebilir ikinci kopya doğrulanmadı. {}',
     'Backup: a Git remote is set, but whether it holds a current copy was not checked. {}'),
    ('Git kontrolü (bilgi): Bu klasör bir Git deposu değil; ek bir işlem gerekmiyor.', 'Not a Git repository. Nothing to do.'),
    ('Ajanınıza "beyin doktor" diyerek ayrıntıyı inceletebilirsiniz.', 'You can ask your agent to run "beyin doktor" and explain.'),
    ('Sürüm kontrolü henüz yapılmadı (bir şey yapmanıza gerek yok).', 'No version check yet. Nothing to do.'),
    ('Sürüm bildirimleri kapalı (bir şey yapmanıza gerek yok).', 'Version notices are off. Nothing to do.'),
    ('Beyin güncel: {}', 'Beyin is up to date: {}'),
    # what needs attention, in doctor and sync
    ('Gizlilik uyarısı: {} notta gizlilik isteği gibi duran ama notu gizlemeyen bir alan var {}',
     'PRIVACY: {} notes hold a line that looks like a wish for privacy but does NOT hide the note. They can be searched. '
     'To hide a note write visibility: private between two --- lines at its very top. The names: beyin.py sync'),
    ('Gizlilik uyarısı ({}): visibility satırı üst bilginin dışında kaldığı için notu gizlemiyor. {}',
     'PRIVACY ({}): the visibility line is outside the header, so it does NOT hide the note. Write visibility: private '
     'between two --- lines at the very top of the note.'),
    ('State klasörü kasanın içinde olamaz: {}', 'The state folder cannot be inside the vault: {}'),
    ('--state ile kasa dışında bir klasör ver{}', 'Give a folder outside the vault, or leave --state out.'),
    ("Gizlilik uyarısı ({}): '{}' alanı bu notu gizlemiyor{}",
     "PRIVACY ({}): '{}' does NOT hide this note. Write visibility: private between two --- lines at its very top."),
    ('Okunamayan veya indekslenmeyen notlar ({}):', 'Notes that could not be read ({}):'),
    ('{} not okunamadı; aranmaz ve hatırlanmaz:', '{} notes could not be read and will not be found:'),
    ('- {}: üst bilgide {}. satır: {}', '- {}: line {} of the header is not valid'),
    ('Düzelttikten sonra çalıştırın: {}', 'After you fix them run: {}'),
    ('Bu notlar düzeltilene kadar aranmaz ve hatırlanmaz. Önce notu düzeltin, sonra çalıştırın: {}',
     'They are not searched until you fix them. Then run: {}'),
    ('Eşitleme bitti: {} not okundu.', 'Done: {} notes read.'),
    # update
    ('Yeni surum var: {}', 'New version: {}'),
    ('Bu surumde neler degisti: {}', 'What changed (Turkish): {}'),
    ('Guncellemek icin: {} beyin.py update', 'To update run this tool with: update'),
    ('Güncelleme önizlemesi {}', 'Update preview {}'),
    ('Eklenecek: {}', 'New: {}'), ('Değişecek: {}', 'Changes: {}'), ('Kaldırılacak: {}', 'Removed: {}'),
    ('Kanca onayı gerekecek: {}', 'You will have to approve the hooks again: {}'),
    ('Beyin guncellendi: {}', 'Beyin updated: {}'),
    ('Beyin guncel: {}', 'Beyin is up to date: {}'),
    ('Guncelleme sonrasi adimlar:', 'After this update:'),
    ('Islem tamamlanamadi: {}', 'Failed: {}'),
    ('{} bulunamadı. Paketi yeniden indirip komutu yeniden çalıştırın.', '{} was not found. Download the package again.'),
]
RULES = [(re.compile(re.escape(tr).replace(r'\{\}', '(.+?)')), en) for tr, en in LINES]
TURKISH = re.compile('[çğışöüÇĞİŞÖÜ]')
STARTERS = {
    'Core.md': '# Thinking partner\n\nI am the user\'s thinking partner and second brain. We shape my identity and way of working '
               'together.\n\n## The user and how we work\nNot personalised yet. Learn the user\'s name, preferred form of address, '
               'work and expectations by talking. Do not invent a past.\n\n## Lasting preferences\n'
               'Keep the preferences the user states here, with their source.\n',
    'Kurallar.md': '# Corrections by the user\n\nNo corrections yet. Record each one with its date in one or two lines. Copy a '
                   'longer original word for word to Kurallar-Detay.md and link it here. A rule for one project goes to '
                   '`projects/<project>/Kurallar.md` (in the template `🏰 300-Projects/<project>/Kurallar.md`), with only a one-line pointer '
                   'tagged `[kapsam: <project>]` here. Do not turn a passing wish into a rule.\n',
    'Kurallar-Detay.md': '# Rule details\n',
    'Last-Session.md': '# Last session\n\nNothing recorded yet. After meaningful work write the result, the reason, the open step '
                       'and links to sources under `## YYYY-MM-DD HH:MM · <label> · <session_id[:8]>`. Take the time from `now=` in '
                       'the hook context of this turn or read the local clock, do not guess. Edit only your own card.\n',
    'Journal.md': '# Journal\n\nObservations, lessons and open questions from working together. Do not present a guess as a fact '
                  'about the user.\n',
}


def translate(text):
    result, left = [], 0
    for line in text.splitlines():
        body = line.strip()
        for rule, english in RULES:
            match = rule.fullmatch(body)
            if match:
                body = english.format(*match.groups())
                break
        else:
            left += bool(TURKISH.search(body))
        result.append(line[:len(line) - len(line.lstrip())] + body)
    if left:
        result.append(f'({left} lines are only in Turkish. Your agent can translate them.)')
    return '\n'.join(result)


def english_starters(vault, companion):
    """Only the starter notes this very install has just made, and only while they are untouched."""
    spec = importlib.util.spec_from_file_location('companion', ROOT / 'template/.claude/scripts/beyin_v3_companion.py')
    module = importlib.util.module_from_spec(spec)
    sys.path.append(str(ROOT / 'template/.claude/scripts'))
    spec.loader.exec_module(module)
    for name in companion.get('created', ()):
        path = vault / companion['directory'] / name
        if name in STARTERS and path.read_text(encoding='utf-8') == module.STARTERS[name]:
            path.write_text(STARTERS[name], encoding='utf-8', newline='\n')


def install(vault, options):
    script = ROOT / 'scripts/install_v3.py'
    if not script.is_file():
        sys.exit('Run this file from a full copy of the Beyin repository.')
    run = subprocess.run([sys.executable, str(script), '--vault', str(vault), *options], capture_output=True, encoding='utf-8',
                         errors='replace')
    if run.returncode:
        try:
            error = json.loads(run.stderr)
            run.stderr = '\n'.join(filter(None, [error.get('message'), error.get('hint')])) or run.stderr
        except ValueError:
            pass
    if run.returncode or '--plan' in options or '--uninstall' in options:
        print(translate(run.stdout + run.stderr))
        return run.returncode
    result = json.loads(run.stdout)
    companion = result.get('companion') or {}
    if companion.get('status') == 'initialized':
        english_starters(vault, companion)
    sys.path.append(str(script.parent))
    from install_v3 import install_lines
    print(translate('\n'.join(install_lines(result, vault))))
    return 0


def main(args):
    if len(args) < 3 or args[0] not in ('install', 'doctor', 'sync', 'update') or args[1] != '--vault':
        sys.exit('Usage: beyin_en.py install|doctor|sync|update --vault FOLDER [options]')
    command, vault, options = args[0], Path(args[2]).expanduser().resolve(), args[3:]
    if command == 'install':
        return install(vault, options)
    if not (vault / 'beyin.py').is_file():
        sys.exit(f'No Beyin is installed in {vault}')
    run = subprocess.run([sys.executable, str(vault / 'beyin.py'), command, *options, '--human'], cwd=vault,
                         capture_output=True, encoding='utf-8', errors='replace')
    print(translate(run.stdout + run.stderr))
    return run.returncode


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main(sys.argv[1:]))
