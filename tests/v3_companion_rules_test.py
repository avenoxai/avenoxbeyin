"""Kurallar.md in the opening: which rules arrive, pins, reasons, project scopes, and what doctor says
about the part that does not fit (#177, #374, #890, #893). Synthetic rules only."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock

from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, inherited_env, run_installer, run_python, without_hook_clock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as engine
import beyin_v3_companion as companion
import beyin_v3_recap as recap
from beyin_v3_projects import resolve_active_project
from beyin_v3_sync import SyncEngine

COMPANION = '🔮 850-Companion'
HEAD = '# Kullanıcının düzeltmeleri\n\n## Özet\nSUMMARY_CANARY: kısa yaz, kaynak göster.\n\n## Kurallar\n'
MARKER = re.compile(r'\[truncated: rules (\d+)-(\d+) \((\d+) of (\d+)\) omitted here; read source\]')
PIN = '<!-- beyin:pin -->'
# Generous for a loaded CI runner; the quadratic scans took seconds to minutes at these sizes.
FAST = 2.0


def rules_file(size, exact=False):
    """Numbered one-line rules under a summary; exact pads the last rule to size characters."""
    text, count = HEAD, 0
    while len(text) < size:
        count += 1
        text += f'- R{count:04d} kural metni burada durur, kısa ve tek satır.\n'
    if exact:
        text = text[:size - 1] + '\n' if len(text) > size else text
        count = len(re.findall(r'(?m)^- R\d{4} ', text))
    return text, count


def section(context, name):
    start = context.index(f'[{COMPANION}/{name}]\n') + len(f'[{COMPANION}/{name}]\n')
    end = context.find(f'\n[{COMPANION}/', start)
    return context[start:end if end >= 0 else len(context)]


def timed(call, *args):
    started = time.monotonic()
    result = call(*args)
    return result, time.monotonic() - started


# The V2 seed as migrated vaults still carry it (v3.6.0 template, placeholders filled).
V2_HEAD = ('# Echo Kuralları\n\nAyşe bu dosyaya koyduğu kurallar bağlayıcıdır. Oturum başında ilk 60 satırı otomatik\n'
           'olarak bağlama girer, yani buraya yazılan şey bir daha unutulmaz.\n\n## Kurallar\n\n')
V2_TAIL = ('## Nasıl büyür\n\nAyşe seni düzelttiğinde ("bunu böyle yapma", "şunu bir daha yapma", "böyle istemiyorum")\n'
           'o düzeltmeyi aynı oturumda buraya yeni bir madde olarak ekle: kural ne, neden var. Kuralı\n'
           'kullanıcının kendi cümlesine yakın tut, kendi yorumunu ekleme. Bir kural artık geçerli değilse\n'
           'sil veya üstünü güncelle, çelişen iki maddeyi yan yana bırakma. Liste uzarsa en çok işe\n'
           'yarayanları üste taşı, ilk 60 satır enjeksiyon penceresi budur.\n')
RULES = [f'- **kural:** KURAL-{i:02d} Şifre ve müşteri verisini arşive taşımadan önce sor. '
         + '**neden:** ' + 'Kullanıcı bu tarihte bu cümleyle düzeltti, şu hata olmuştu. ' * 6 + '\n\n'
         for i in range(1, 19)]
KURALLAR = V2_HEAD + ''.join(RULES) + V2_TAIL
OTHERS = {
    'Core.md': '# Core\n\n' + 'Kimlik ve çalışma biçimi. ' * 45,
    'Last-Session.md': '# Son oturum\n\n## 2026-10-01 10:00 · deneme · abcd1234\nHANDOFF_CANARY ' + 'Devir kartı. ' * 180,
    'Threads.md': '# Threads\n\n## Active Threads\n' + ''.join(
        f'### Thread: Konu {i}\n**Status:** active\n' + 'Açık iş, sıradaki adım. ' * 60 + '\n' for i in range(5)),
    'Journal.md': '# Journal\n\n## 2026-10-01\n' + 'Gözlem. ' * 300,
}


def norm(text):
    return re.sub(r'\s+', ' ', text).strip()


# Where a marker can sit on one line of a list item: (template, pins). The marker is code only
# inside a closed inline code span; an unclosed or mismatched backtick run is a literal.
INLINE = (
    ('{m}', True),
    ('`{m}`', False),
    ('``{m}``', False),
    ('```{m}```', False),
    ('` {m} `', False),
    ('`` ` {m} ``', False),
    ('`a` {m}', True),
    ('{m} `b`', True),
    ('`a`{m}`b`', True),
    ('`x {m}', True),
    ('``{m}`', True),
    # The reason keyword itself quoted in the span, before or after the marker.
    ('`**neden:** x {m}`', False),
    ('``a **neden:** {m}``', False),
    ('`{m} **neden:** x`', False),
    ('` **neden:** x ` {m} `', True),
    ('`{m}` {m}', True),
    ('<!--beyin:PIN-->', True),
)
# The line the inline context lands on: rule line (start, middle, end), its own continuation
# line, after a reason, on the reason's continuation line, before a reason.
HOSTS = (
    '- Kural metni {c}\n',
    '- {c} kural metni\n',
    '- **kural:** Pin yazımı {c} sonra.\n',
    '- Kural metni\n  devam {c}\n',
    '- **kural:** Kural. **neden:** gerekçe {c}\n',
    '- **kural:** Kural. **neden:** gerekçe\n  devam {c}\n',
    '- **kural:** Kural {c} **neden:** gerekçe\n',
)


def blocks(indent):
    """Fenced contexts for a marker on its own line, at any indent a list item can use."""
    p = ' ' * indent
    return (
        ((f'{p}```', f'{p}{{m}}', f'{p}```'), False),
        ((f'{p}~~~', f'{p}{{m}}', f'{p}~~~'), False),
        ((f'{p}```md', f'{p}{{m}}', f'{p}```'), False),
        # A shorter run does not close a longer fence; nor does the other fence character.
        ((f'{p}````', f'{p}{{m}}', f'{p}```', f'{p}````'), False),
        ((f'{p}~~~', f'{p}{{m}}', f'{p}```', f'{p}~~~'), False),
        # An unclosed fence runs to the end of the item.
        ((f'{p}```', f'{p}{{m}}'), False),
        # After a closed fence the marker is live again.
        ((f'{p}```', f'{p}x', f'{p}```', f'{p}{{m}}'), True),
        # A backtick in the info string means this line is not a fence.
        ((f'{p}``` a`b', f'{p}{{m}}'), True),
    )


BLOCK_HOSTS = ('- Kural metni:\n{b}\n', '- **kural:** Kural. **neden:** örnek:\n{b}\n')


def grid():
    for template, pins in INLINE:
        for host in HOSTS:
            yield host.format(c=template.format(m=PIN)), pins
    for indent in (0, 2, 3, 4, 6, 8):
        for lines, pins in blocks(indent):
            for host in BLOCK_HOSTS:
                yield host.format(b='\n'.join(lines).format(m=PIN)), pins


WORDS = ('Kural', 'x', 'gerekçe', '`', '``', '`a`', '``b``', '**neden:**', '**why:**', '**kural:**',
         PIN, PIN, '` ' + PIN + ' `')
FENCE_LINES = ('```', '~~~', '````', '~~~~', '```md', '``` a`b')


def generated_item(rng, indents, fences):
    """One list item from a small grammar of rule lines, reason keywords, markers and code."""
    def words(most):
        return ' '.join(rng.choice(WORDS) for _ in range(rng.randint(1, most)))

    lines = ['- R ' + words(6)]
    for _ in range(rng.randint(0, 7)):
        kind = rng.random()
        if kind < .3:
            lines.append(rng.choice(('  ', '    ')) + words(5))
        elif kind < .55:
            lines.append(rng.choice(indents) + rng.choice(fences))
        elif kind < .65:
            lines.append('')
        elif kind < .75:
            lines.append(rng.choice(('  ', '    ')) + '- ' + words(4))
        elif kind < .8:
            lines.append('# başlık')
        else:
            lines.append(rng.choice(indents) + rng.choice((PIN, '**neden:** ' + PIN, '**neden:** y',
                                                           '`' + PIN + '`')))
    return '\n'.join(lines) + '\n'


class PinTest(unittest.TestCase):
    def test_every_marker_place_crossed_with_every_code_context(self):
        # Invariant: an item is pinned exactly when a marker stands outside code, and dropping
        # the reasons never changes that (a quoted marker never turns into a live one).
        cases = list(grid())
        self.assertEqual(len(cases), len(INLINE) * len(HOSTS) + 6 * 8 * len(BLOCK_HOSTS))
        for text, pins in cases:
            for newline in ('\n', '\r\n'):
                item = text.replace('\n', newline)
                with self.subTest(item=item):
                    self.assertEqual(companion._is_pinned(item), pins)
                    stripped = companion.without_reasons(item)
                    self.assertEqual(companion._is_pinned(stripped), pins, stripped)
                    if '**neden:**' in item:
                        self.assertNotIn('gerekçe', stripped)

    def test_reason_drop_keeps_every_pin_in_a_generated_grammar(self):
        # Invariant for the reason drop (#924): REASON reads code as opaque, so dropping the
        # reasons never cuts a code span or a fence in two. A rule that pins keeps pinning and
        # a rule that only quotes the marker never starts. The grammar mixes reason keywords,
        # markers and backticks with fences at any indent, blank lines, sub-items and headings.
        rng = random.Random(9240)
        for _ in range(3000):
            item = generated_item(rng, ('', '  ', '    ', '      '), FENCE_LINES)
            for newline in ('\n', '\r\n'):
                text = item.replace('\n', newline)
                with self.subTest(item=text):
                    self.assertEqual(companion._is_pinned(companion.without_reasons(text)),
                                     companion._is_pinned(text))

    def test_reason_drop_keeps_rule_boundaries_and_pins_of_every_rule(self):
        # The same invariant over whole rule files: rule_starts finds the same rules after the
        # drop and each one keeps its pin. Fences here are the ones rule_starts also knows
        # (indent 0-3, bare closing line), so the two readings of code agree.
        rng = random.Random(9241)

        def rules(text):
            starts = companion.rule_starts(text)
            return [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]

        for _ in range(1500):
            text = '# Kurallar\n\n' + ''.join(generated_item(rng, ('', '  ', '   '), ('```', '~~~', '````', '~~~~'))
                                              for _ in range(rng.randint(2, 5)))
            if rng.random() < .2:
                text = text.replace('\n', '\r\n')
            with self.subTest(text=text):
                before, after = rules(text), rules(companion.without_reasons(text))
                self.assertEqual(len(after), len(before))
                self.assertEqual([companion._is_pinned(item) for item in after],
                                 [companion._is_pinned(item) for item in before])

    def test_quoted_reason_is_kept_and_real_reason_is_dropped(self):
        # A `**neden:**` quoted as code is no reason: the code stays whole, the real reason goes.
        cases = (
            ('- Biçim: `**neden:** ... ' + PIN + '` ile yazılır.\n',
             '- Biçim: `**neden:** ... ' + PIN + '` ile yazılır.\n'),
            ('- Biçim: `- kural ' + PIN + ' **neden:** gerekçe` diye. **neden:** asıl gerekçe\n',
             '- Biçim: `- kural ' + PIN + ' **neden:** gerekçe` diye.\n'
             '[1 rule reasons (**neden:**) omitted to fit the opening; read source]\n'),
            # A reason with a fenced example list goes whole, fence included.
            ('- Kural. **neden:** örnek:\n  ```\n  - a\n\n  - b\n  ```\n- Sonraki ' + PIN + '\n',
             '- Kural.\n- Sonraki ' + PIN + '\n'
             '[1 rule reasons (**neden:**) omitted to fit the opening; read source]\n'),
            # A blank line still ends a reason before a fence that is not part of it.
            ('- Kural. **neden:** kısa.\n\n  ```\n  make test\n  ```\n',
             '- Kural.\n\n  ```\n  make test\n  ```\n'
             '[1 rule reasons (**neden:**) omitted to fit the opening; read source]\n'),
            # Right after a fence's closing line the kept marker takes a line of its own.
            ('- Kural:\n  ```\n  make test\n  ```\n  **neden:** CI ister. ' + PIN + '\n',
             '- Kural:\n  ```\n  make test\n  ```\n  ' + PIN + '\n'
             '[1 rule reasons (**neden:**) omitted to fit the opening; read source]\n'),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(companion.without_reasons(text), expected)
                self.assertEqual(companion._is_pinned(expected), companion._is_pinned(text))

    def test_pinned_rules_take_at_most_half_the_room_in_both_orders(self):
        # #890: pinned rules from the omitted range come before the marker, whole; the
        # marker and report count only what is left out; pins past half the room clip.
        text, count = rules_file(12000)
        pins = {7, 40, 90, 120}
        for n in pins:
            text = text.replace(f'- R{n:04d} ', f'- R{n:04d} <!-- beyin:pin --> ')
        for latest in (False, True):
            source = (companion.LATEST_RULES + '\n' if latest else '') + text
            for budget in (900, 1500, 2600, 4000):
                with self.subTest(latest=latest, budget=budget):
                    report = {}
                    shown = companion.clip(source, budget, both=True, tail=True, rules_report=report)
                    self.assertLessEqual(len(shown), budget)
                    first, last, omitted, total = map(int, MARKER.search(shown).groups())
                    numbers = [int(n) for n in re.findall(r'(?m)^- R(\d{4}) ', shown)]
                    self.assertEqual(len(numbers), len(set(numbers)))
                    inside = [n for n in numbers if first <= n <= last]
                    self.assertTrue(set(inside) <= pins, inside)
                    self.assertEqual(omitted, last - first + 1 - len(inside))
                    self.assertEqual(report['omitted_rules'], {'first': first, 'last': last, 'count': omitted, 'total': total})
                    self.assertEqual(report.get('pinned_omitted', 0),
                                     sum(first <= n <= last and n not in inside for n in pins))
                    gap = len(f'\n[truncated: rules {total}-{total} ({total} of {total}) omitted here; read source]\n')
                    pinned_chars = sum(len(re.search(rf'(?m)^- R{n:04d} .*\n', source)[0]) for n in inside)
                    self.assertLessEqual(pinned_chars, (budget - gap) // 2)
                    if budget >= 1500:
                        self.assertTrue(pins & set(numbers) >= {7, 40}, numbers)
        # Without a pin the cut is the one before #890.
        report = {}
        plain = companion.clip(rules_file(12000)[0], 1500, both=True, tail=True, rules_report=report)
        first, last, omitted, total = map(int, MARKER.search(plain).groups())
        self.assertEqual(omitted, last - first + 1)
        self.assertNotIn('pinned_omitted', report)

    def test_pin_written_after_the_reason_survives_dropping_reasons(self):
        # #890: the installed template writes `- **kural:** ... **neden:** ...`; a pin at the
        # end of that item, or on its reason line, must stay when the reasons go.
        def item(n, pin, continued):
            reason = f'**neden:** Gerekçe {n:02d} uzun bir açıklama taşır ve yer kaplar.'
            joint = '\n  ' if continued else ' '
            return f'- **kural:** Kural {n:02d} metni biraz uzun bir cümle olarak durur.{joint}{reason}{pin}\n'
        for continued in (False, True):
            with self.subTest(continued=continued):
                text = HEAD + ''.join(item(n, ' <!-- beyin:pin -->' if n == 20 else '', continued)
                                      for n in range(1, 41))
                stripped = companion.without_reasons(text)
                self.assertNotIn('Gerekçe', stripped)
                self.assertIn('Kural 20 metni biraz uzun bir cümle olarak durur. <!-- beyin:pin -->\n', stripped)
                self.assertEqual(len(companion.PINNED_RULE.findall(stripped)), 1)
                report = {}
                shown = companion.clip(stripped, 1500, both=True, tail=True, rules_report=report)
                self.assertLessEqual(len(shown), 1500)
                self.assertIn('Kural 20 ', shown)
                first, last, omitted, total = map(int, MARKER.search(shown).groups())
                self.assertTrue(first < 20 < last, (first, last))
                self.assertEqual((omitted, total), (last - first, 40))
                self.assertNotIn('pinned_omitted', report)

    def test_a_marker_quoted_as_code_takes_no_pin_room(self):
        # A list item inside a fenced block is no rule, and a marker shown there or between backticks
        # does not pin the rule that carries it.
        text, count = rules_file(12000)
        rule = '- R0050 kural metni burada durur, kısa ve tek satır.\n'
        for extra, pinned in (('  ```markdown\n  - örnek ' + PIN + '\n  ```\n', False),
                              ('  Örnek: `' + PIN + '`\n', False), ('  Not satırı ' + PIN + '\n', True)):
            with self.subTest(extra=extra):
                report = {}
                source = text.replace(rule, rule + extra)
                shown = companion.clip(source, 1500, both=True, tail=True, rules_report=report)
                first, last, omitted, total = map(int, MARKER.search(shown).groups())
                self.assertTrue(first < 50 < last, (first, last))
                self.assertEqual('- R0050 ' in shown, pinned)
                self.assertEqual((omitted, total), (last - first + 1 - pinned, count))
                self.assertNotIn('pinned_omitted', report)

    def test_pinned_rule_alone_in_the_cut_names_no_empty_rule_range(self):
        # When the only rule in the cut is a pinned one, only the prose before the first rule
        # was left out; "rules 1-1 (0 of 5)" would misreport it. The plain marker stands where
        # that prose was, before the pin (the order COMPANION-PARITY.md documents).
        items = ''.join(f'- X{i:03d} ' + 'k' * 60 + (' <!-- beyin:pin -->' if i == 0 else '') + '\n'
                        for i in range(5))
        for latest in (False, True):
            text = (companion.LATEST_RULES + '\n' if latest else '') + '# Kurallar\n' + 'giriş metni ' * 30 + '\n' + items
            with self.subTest(latest=latest):
                report = {}
                shown = companion.clip(text, 419, both=True, tail=True, rules_report=report)
                self.assertLessEqual(len(shown), 419)
                self.assertIsNone(MARKER.search(shown), shown)
                self.assertTrue(shown.startswith(companion.CLIP_MARKER + '- X000 '), shown[:80])
                self.assertEqual(report, {})


# The 3.24.0 pattern, kept as the reference for what the linear scan finds.
OLD_REASON = re.compile(r'(?:\n[ \t]*|[ \t]*)\*\*(?:neden|gerekçe|gerekce|why|reason)(?::\*\*|\*\*:)'
                        r'.*?(?=\n[ \t]*(?:[-*+][ \t]|\d+[.)][ \t]|#)|\n[ \t]*\n|\n?\Z)', re.S | re.I)


class RuleTextTest(unittest.TestCase):
    """Hostile rules text must not turn one SessionStart into a minute of CPU: the client kills the
    hook after a few seconds and the session opens with no context at all."""

    def test_blank_runs_stay_linear(self):
        for blank in (' ', '\t'):
            for text in ('- kural' + blank * 50000 + 'x\n',
                         '# Kurallar\n\n- a\n' + blank * 50000 + '\n- b\n',
                         '- a |' + blank * 50000 + '| **neden:** y\n- b\n'):
                with self.subTest(blank=repr(blank), size=len(text)):
                    result, elapsed = timed(companion.without_reasons, text)
                    self.assertLess(elapsed, FAST)
                    self.assertNotIn('**neden:** y', result)
            result, elapsed = timed(companion.without_reasons, '- kural' + blank * 40000 + '**neden:** y\n- ikinci\n')
            self.assertLess(elapsed, FAST)
            self.assertEqual(result, '- kural\n- ikinci\n'
                                     '[1 rule reasons (**neden:**) omitted to fit the opening; read source]\n')

    def test_same_spans_as_before(self):
        rng = random.Random(1210)
        pieces = (' ', '  ', '\t', '\n', '\n\n', '- ', '* ', '1. ', '# ', 'x', 'kural', '**', '**neden:**',
                  '**Why**:', '**gerekçe:**', '**reason:**', '`', ':')
        for _ in range(4000):
            text = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 24)))
            with self.subTest(text=text):
                self.assertEqual([m.span() for m in companion.REASON.finditer(text)],
                                 [m.span() for m in OLD_REASON.finditer(text)])

    def test_unmatched_backtick_runs_stay_linear(self):
        # Runs of lengths k, k-1, ..., 1 on one line: no run has a partner of its length.
        ladder = ''.join('`' * j + 'a' for j in range(1414, 0, -1))
        for text in ('- Örnek: ' + ladder + '\n', '- a ' + ladder + ' **neden:** y\n- b\n',
                     '- ' + ''.join('`' * j + ' ' for j in range(1, 1415)) + '\n'):
            with self.subTest(size=len(text)):
                _, elapsed = timed(companion.without_reasons, text)
                self.assertLess(elapsed, FAST)
                # The pin check strips inline code the same way (#890).
                pinned, elapsed = timed(companion._is_pinned, text.rstrip('\n') + ' <!-- beyin:pin -->')
                self.assertLess(elapsed, FAST)
                self.assertTrue(pinned)

    def test_inline_code_spans(self):
        for line, spans in (('', []), ('a `b` c', [(2, 5)]), ('``a` b``', [(0, 8)]), ('`a``b`', [(0, 6)]),
                            ('`a` `b`', [(0, 3), (4, 7)]), ('``a`', []), ('``a`b`', [(3, 6)]), ('```kod```', [(0, 9)])):
            with self.subTest(line=line):
                self.assertEqual(companion._inline_spans(line), spans)

    def test_reason_forms(self):
        cases = [
            ('- **kural:** A. **neden:** x\n  devamı.\n- **kural:** B.\n', '- **kural:** A.\n- **kural:** B.\n'),
            ('- **kural:** A.\n  **Neden:** x\n\n1. **kural:** B. **gerekçe:** y\n## Son\n',
             '- **kural:** A.\n\n1. **kural:** B.\n## Son\n'),
            ('- **kural:** A. **neden**: x', '- **kural:** A.'),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                result = companion.without_reasons(text)
                self.assertTrue(result.startswith(expected.rstrip('\n')), result)
                self.assertRegex(result, r'\n\[\d rule reasons \(\*\*neden:\*\*\) omitted')
        plain = '- **kural:** neden diye sorma, kısa yaz.\n'
        self.assertEqual(companion.without_reasons(plain), plain)

    def test_v2_window_text_is_the_only_text_dropped(self):
        own = '# Kurallar\n\n- **kural:** ilk 60 satırı okumadan özet çıkarma.\n'
        self.assertEqual(companion.excerpt('Kurallar.md', own), own)
        kept = companion.excerpt('Kurallar.md', KURALLAR)
        self.assertTrue(kept.startswith('# Echo Kuralları\n\n' + companion.V2_WINDOW_NOTE + '\n\n## Kurallar\n\n'))
        self.assertTrue(kept.endswith(RULES[-1].rstrip('\n')), kept[-200:])
        self.assertEqual(kept.count(companion.V2_WINDOW_NOTE), 1)
        # Other companion files are not filtered.
        self.assertEqual(companion.excerpt('Core.md', V2_HEAD), V2_HEAD)
        # Neither the seed nor the starter promises that window again.
        seed = (ROOT / 'template' / COMPANION / 'Kurallar.md').read_text(encoding='utf-8')
        self.assertNotIn('60 sat', seed + companion.STARTERS['Kurallar.md'])

    def test_scope_tags(self):
        cases = {
            '- Genel kural': set(),
            '- [scope: global] Genel': set(),
            '- [kapsam: herkes, all] Genel': set(),
            '- x kapsam: genel': set(),
            '- [scope: ]': set(),
            '- [scope:]': set(),
            '- [kapsam: frontend, ui] UI kuralı': {'frontend', 'ui'},
            '- scope: mobile Mobil': {'mobile'},
            '- [Scope:  Backend ] x': {'backend'},
            '- [kapsam: a,b] ve [scope: c] ve scope: d, e': {'a', 'b', 'c', 'd', 'e'},
            '- [KAPSAM: İstanbul] x': {'istanbul'},
            '- [scope: a\n b, c] x': {'a\n b', 'c'},
            '- [scope: a[b] x': {'a'},
            '- myscope: a': set(),
            '- x kapsam: Şirket': {'sirket'},
            '- x KAPSAM: ÜRETİM-HATTI': {'uretim-hatti'},
            '- x scope: Özel, Çalışma': {'ozel', 'calisma'},
            '- x kapsam: Ğ2_proje': {'g2_proje'},
            # Decomposed text (pasted from a file name) keeps its combining marks in the name.
            unicodedata.normalize('NFD', '- x kapsam: İnşaat'): {'insaat'},
            # A dotted name is read whole; a sentence-ending dot is not part of it.
            '- x kapsam: ali.veli': {'ali.veli'},
            '- x kapsam: backend.': {'backend'},
            '- x [kapsam: Şirket] y': {'sirket'},
        }
        for text, scopes in cases.items():
            with self.subTest(text=text):
                self.assertEqual(companion.rule_scopes(text), scopes)
        self.assertEqual(companion.SCOPE_TAG.sub('', '- kural kapsam: Şirket'), '- kural ')
        self.assertEqual(companion.SCOPE_TAG.sub('', '- [scope: a, b] kural'), '-  kural')

    def test_scope_tag_scans_stay_linear(self):
        for text in ('[scope: ' * 10000, '- [kapsam:' + ' ' * 40000, '- [scope: a' + '[' * 20000,
                     '- ' + '[scope: x ' * 8000 + ']', '- kapsam: ' + 'ş, ' * 20000, '- kapsam: ' + 'ş.' * 20000 + '!',
                     '- scope: ' + 'İ' * 40000 + ' ,' * 20000):
            with self.subTest(size=len(text)):
                _, elapsed = timed(companion.rule_scopes, text)
                self.assertLess(elapsed, FAST)
                _, elapsed = timed(companion.filter_scoped_rules, text, 'alpha')
                self.assertLess(elapsed, FAST)


class CheckpointHeadingScanTest(unittest.TestCase):
    OLD = re.compile(r'[ \t]*<!-- beyin-checkpoint:[0-9a-f]{64}:[0-9a-f]{64} -->$')

    def test_blank_runs_in_card_headings_stay_linear(self):
        text = '# Son oturum\n\n' + ''.join(f'## 2026-12-0{i} 10:00 · iş' + ' ' * 40000 + 'x\nkart\n\n'
                                             for i in range(1, 4)) + '## 2026-11-01 10:00 · iş · abcdef12\nOWN\n'
        card, elapsed = timed(companion.own_handoff_card, text, 'abcdef12')
        self.assertLess(elapsed, FAST)
        self.assertEqual(card, '## 2026-11-01 10:00 · iş · abcdef12\nOWN\n')

    def test_many_headings_stay_linear(self):
        # headings() splits on every str.splitlines() line end, not only '\\n' (a CR-only file
        # from another tool, a pasted U+2028); the heading line must still end at the card's end.
        for sep in ('\n', '\r', '\u2028', '\x0c', '\x85'):
            filler = '## a\n' * 100000 if sep == '\n' else f'## 2026-12-01 10:00 · iş{sep}' * 8000
            for tail in (f'## 2026-11-01 10:00 · iş · abcdef12{sep}OWN{sep}', '## 2026-11-01 10:00 · iş · abcdef12'):
                with self.subTest(sep=sep, tail=tail):
                    text = '# Son oturum' + sep * 2 + filler + tail
                    card, elapsed = timed(companion.own_handoff_card, text, 'abcdef12')
                    self.assertLess(elapsed, FAST)
                    self.assertEqual(card, tail.rstrip() + '\n')
        # A card that is not this session's stays unmatched, wherever it sits.
        text = '# Son oturum\r\r' + '## 2026-12-01 10:00 · iş\r' * 3 + '## 2026-11-01 10:00 · iş · 12345678\rX\r'
        self.assertIsNone(companion.own_handoff_card(text, 'abcdef12'))

    def test_same_heading_as_before(self):
        marker = '<!-- beyin-checkpoint:' + 'a' * 64 + ':' + 'b' * 64 + ' -->'
        rng = random.Random(1210)
        pieces = (' ', '\t', 'x', '· abcdef12', marker, '<!--', ' -->')
        for _ in range(4000):
            line = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 12)))
            with self.subTest(line=line):
                self.assertEqual(companion.CHECKPOINT_HEADING_MARKER.sub('', line), self.OLD.sub('', line))


class RulesOpeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='companion-rules-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        (self.vault / COMPANION).mkdir(parents=True)
        self.store = engine.MemoryStore(root / 'runtime', self.vault)
        self.bodies = {
            'Core.md': '# Kimlik\nIDENTITY_CANARY\n',
            'Last-Session.md': '# Son oturum\n' + 'Devir kartı satırı.\n' * 120,
            'Threads.md': '# Threads\n## Active Threads\n' + 'Aktif konu satırı.\n' * 200,
            'Journal.md': '# Journal\n## 2026-10-16\nJOURNAL_CANARY\n',
        }

    def put(self, source, body):
        # A rewrite replaces the record, as sync does: a stale copy would add a notice line.
        (self.vault / source).parent.mkdir(parents=True, exist_ok=True)
        (self.vault / source).write_text(body, encoding='utf-8', newline='\n')
        with self.store._connect() as db:
            db.execute('DELETE FROM records WHERE id=?', (source,))
        self.store.ingest({'id': source, 'kind': 'note', 'status': 'active', 'text': body,
                           'source': source, 'updated_at': '2026-10-16T10:00:00Z'})

    def write(self, name, body):
        self.put(f'{COMPANION}/{name}', body)

    def seed(self, rules, others=()):
        for name, body in {**self.bodies, **dict(others), 'Kurallar.md': rules}.items():
            self.write(name, body)

    def opening(self, budget, harness='claude', **options):
        return companion.context(self.store, budget, '0' * 24, harness, **options)

    def snapshot(self, budget):
        return self.store.source_snapshot(list(companion.NAMES), budget_chars=budget,
                                          source_directory=COMPANION)

    def text(self, snapshot, name):
        return next(r['text'] for r in snapshot['records'] if r['source'].endswith('/' + name))

    def test_stale_diagnostic_is_specific_to_eligible_rules(self):
        self.write('Threads.md', '# Threads\nold\n')
        (self.vault / COMPANION / 'Threads.md').write_text('changed', encoding='utf-8')
        self.assertIsNone(companion.rules_opening(self.store, 5000))
        self.write('Kurallar.md', '# Rules\nold\n')
        (self.vault / COMPANION / 'Kurallar.md').write_text('changed', encoding='utf-8')
        rules = f'{COMPANION}/Kurallar.md'
        self.assertEqual(companion.rules_opening(self.store, 5000), {'stale': True})
        for fields in ({'visibility': 'private'}, {'trust': 'untrusted'}, {'trusted': False}):
            with self.subTest(fields=fields):
                with self.store._connect() as db:
                    row = db.execute('SELECT payload FROM records WHERE id=?', (rules,)).fetchone()
                    original = row[0]
                    record = json.loads(original)
                    record.update(fields)
                    db.execute('UPDATE records SET payload=? WHERE id=?', (json.dumps(record), rules))
                try:
                    self.assertIsNone(companion.rules_opening(self.store, 5000))
                finally:
                    with self.store._connect() as db:
                        db.execute('UPDATE records SET payload=? WHERE id=?', (original, rules))

    def test_every_rule_sentence_arrives_before_any_reason(self):
        self.seed(KURALLAR, OTHERS)
        source = (self.vault / COMPANION / 'Kurallar.md').read_bytes()
        for budget in (5000, 9500):
            with self.subTest(budget=budget):
                text = self.opening(budget)
                self.assertLessEqual(len(text), budget)
                self.assertLessEqual(companion.client_size('claude', text), companion.CLIENT_TEXT_LIMITS['claude'][0])
                shown = section(text, 'Kurallar.md')
                for rule in RULES:
                    self.assertIn(norm(rule.split('**neden:**')[0]), norm(shown))
                self.assertIn('[18 rule reasons (**neden:**) omitted to fit the opening; read source]', shown)
                self.assertNotIn('Kullanıcı bu tarihte', shown)
                self.assertNotIn('60 satır', shown)
                self.assertNotIn('Nasıl büyür', shown)
                self.assertIn(companion.V2_WINDOW_NOTE, shown)
                self.assertIn('# Echo Kuralları', shown)
                self.assertIn('HANDOFF_CANARY', text)
        # The opening is a view: the user's file is never rewritten.
        self.assertEqual((self.vault / COMPANION / 'Kurallar.md').read_bytes(), source)
        # Rules that fit keep their reasons verbatim.
        short = '# Kurallar\n\n' + ''.join(RULES[:2])
        self.write('Kurallar.md', short)
        self.assertEqual(norm(section(self.opening(12000, 'codex'), 'Kurallar.md')), norm(short))

    def test_bom_first_rule_obeys_project_scope_in_opening(self):
        sync = SyncEngine(self.vault, self.store.state_dir)
        path = self.vault / COMPANION / 'Kurallar.md'
        first = '- [scope: alpha] FIRST_RULE\n  FIRST_CONTINUATION\n'
        second = '- SECOND_RULE\n'
        for prefix in ('', '\ufeff'):
            with self.subTest(bom=bool(prefix)):
                original = (prefix + first + second).encode('utf-8')
                path.write_bytes(original)
                sync.sync()
                for project, expected in (('alpha', first + second), ('beta', second)):
                    text = companion.context(sync.store, 12000, '0' * 24, 'codex', rules_project=project)
                    self.assertEqual(norm(section(text, 'Kurallar.md')), norm(expected))
                self.assertEqual(path.read_bytes(), original)

    def test_project_owned_rules_keep_prose_scope_notes(self):
        self.seed('# Kurallar\n\n- **genel:** Her zaman kisa yaz.\n- [scope: beta] Sadece beta kurali.\n')
        self.put('projects/alpha/Kurallar.md', '# Alpha Kurallari\n\n'
                 '- **2026-10-11 · API kurali:** Istekleri kuyruga al. Kapsam: Faz 2.\n'
                 '- **2026-10-12 · Pencere kurali:** Kisa pencere kullan. Scope: staging.\n')
        text = self.opening(9500, rules_project='alpha')
        self.assertIn('[projects/alpha/Kurallar.md]', text)
        self.assertIn('API kurali', text)
        self.assertIn('Pencere kurali', text)
        # Negative control: global Kurallar.md still filters foreign [scope: beta] tags.
        self.assertNotIn('Sadece beta kurali', text)
        self.assertIn('Her zaman kisa yaz', text)

    def test_opening_keeps_turkish_scoped_rules_in_their_own_project(self):
        self.seed('# Kurallar\n'
                  '- SIRKET-MARKER fatura her ay 5inde kesilir kapsam: Şirket\n'
                  '- INSAAT-MARKER iskele siparişi cuma verilir kapsam: İnşaat\n'
                  '- OZEL-MARKER rapor PDF olsun scope: Özel, Çalışma\n'
                  '- ASCII-MARKER yalnız muhasebe kapsam: Muhasebe\n'
                  '- GLOBAL-MARKER herkes için\n')
        scoped = {'SIRKET', 'INSAAT', 'OZEL', 'ASCII'}
        for project, own in (('Muhasebe', {'ASCII'}), ('Şirket', {'SIRKET'}), ('şirket', {'SIRKET'}),
                             ('Sirket', {'SIRKET'}), ('İnşaat', {'INSAAT'}), ('insaat', {'INSAAT'}),
                             ('Özel', {'OZEL'}), ('Çalışma', {'OZEL'}), ('Başka', set()), (None, scoped)):
            with self.subTest(project=project):
                text = self.opening(8000, project=project)
                self.assertIn('GLOBAL-MARKER', text)
                self.assertEqual({name for name in scoped if name + '-MARKER' in text}, own)

    def test_crlf_files_open_like_lf_ones(self):
        v2 = '# Kurallar\n\nİlk 60 satır her oturumda yüklenir.\n\n- RULE_ONE asla silme.\n- RULE_TWO önce sor.\n'
        latest = companion.LATEST_RULES + '\n' + rules_file(6000)[0]
        threads = ('## Active Threads\n' + ''.join(
            f'### Konu {n}\n**Status:** sürüyor\n\nESKI_{n} ' + 'eski paragraf ' * 40 + '\n\n**Next:** adım {n}\n\n'
            for n in range(6)) + '## Closed Threads\n### Bitti\n')
        for rules in (v2, latest):
            with self.subTest(rules=rules[:20]):
                shown = []
                for newline in ('\n', '\r\n'):
                    self.seed(rules.replace('\n', newline), {name: body.replace('\n', newline) for name, body in
                                                             dict(self.bodies, **{'Threads.md': threads}).items()})
                    shown.append(self.opening(5000))
                self.assertEqual(*map(without_hook_clock, shown))
                if rules == v2:
                    text = section(shown[1], 'Kurallar.md')
                    self.assertIn('RULE_ONE', text)
                    self.assertIn('RULE_TWO', text)
                    self.assertNotIn('60 satır', text)

    def test_a_long_rule_file_keeps_its_head_and_its_tail(self):
        rules, count = rules_file(45600)
        self.seed(rules)
        # Short records hand their share to the long one.
        result = self.snapshot(200000)
        self.assertEqual(self.text(result, 'Kurallar.md'), rules)
        self.assertFalse(result['truncated'])
        result = self.snapshot(30000)
        kept = self.text(result, 'Kurallar.md')
        self.assertTrue(kept.startswith(HEAD + '- R0001 '), kept[:120])
        self.assertTrue(kept.endswith(f'- R{count:04d} kural metni burada durur, kısa ve tek satır.\n'), kept[-120:])
        self.assertEqual(kept.count('\n[truncated]\n'), 1)
        self.assertLessEqual(len(engine._json(result)), 30000)
        # Journal keeps its newest lines at the bottom, as before.
        journal = '# Journal\n' + ''.join(f'gözlem {i}\n' for i in range(4000)) + 'NEWEST_JOURNAL_LINE\n'
        self.write('Journal.md', journal)
        kept = self.text(self.snapshot(30000), 'Journal.md')
        self.assertTrue(kept.startswith('[truncated]\n'))
        self.assertTrue(kept.endswith('NEWEST_JOURNAL_LINE\n'))

    def test_escape_overflow_is_cut_in_a_few_passes_not_one_character_each(self):
        # Every newline is two JSON characters; a 270k rule file overflows the 200k bound
        # by thousands of them, and a re-serialization per character took seconds.
        rules, count = rules_file(270000)
        self.seed(rules)
        with mock.patch.object(engine, '_json', wraps=engine._json) as serialize:
            result = self.snapshot(200000)
        self.assertLess(serialize.call_count, 20)
        self.assertLessEqual(len(engine._json(result)), 200000)
        kept = self.text(result, 'Kurallar.md')
        self.assertTrue(kept.startswith(HEAD))
        self.assertTrue(kept.endswith(f'- R{count:04d} kural metni burada durur, kısa ve tek satır.\n'))

    def test_opening_report_is_the_ceiling_and_changes_nothing(self):
        self.seed(rules_file(45600)[0])
        report = {}
        text = self.opening(5000, report=report)
        self.assertEqual(without_hook_clock(text), without_hook_clock(self.opening(5000)))
        self.assertEqual(report['Kurallar.md']['chars'], len(rules_file(45600)[0]))
        # A rule file of exactly that size arrives whole. With priority allocation a
        # shorter rule set can reclaim optional detail, so share is no fixed ceiling.
        whole, _ = rules_file(report['Kurallar.md']['share'], exact=True)
        self.write('Kurallar.md', whole)
        self.assertFalse(companion.rules_opening(self.store, 5000)['clipped'])
        whole_text = self.opening(5000)
        self.assertNotIn('Memory hygiene: Kurallar.md opens clipped', whole_text)
        self.assertEqual(section(whole_text, 'Kurallar.md'), whole)
        self.write('Kurallar.md', rules_file(5000, exact=True)[0])
        self.assertTrue(companion.rules_opening(self.store, 5000)['clipped'])

    def test_opening_report_matches_final_hygiene_budget(self):
        # The clipped notice consumes opening budget. The report and its notice must
        # describe the final render, not the pre-notice allocation (#689).
        self.seed(rules_file(45600)[0])
        for budget in (2188, 2189, 2190, 5000):
            with self.subTest(budget=budget):
                report = {}
                text = self.opening(budget, report=report)
                rules = report['Kurallar.md']
                self.assertTrue(rules['clipped'])
                self.assertLessEqual(len(text), budget)
                self.assertIn(f'Memory hygiene: Kurallar.md opens clipped (fit ceiling {rules["share"]} of '
                              f'{rules["chars"]} chars).', text)
                self.assertEqual(companion.rules_opening(self.store, budget), rules)
                # Check source-to-output, not two diagnostics sharing a stale number.
                expected = companion.clip(rules_file(45600)[0], rules['share'], both=True, tail=True)
                self.assertEqual(section(text, 'Kurallar.md'), expected)

    def test_doctor_reads_what_every_project_opening_shares_once(self):
        # #893: doctor measures each project's rules with SessionStart's own context(). The
        # knowledge map and the unqueried retrieval in it are the same for every project, so
        # each distinct read reaches the store once, and the report is the unshared one.
        self.seed('# Rules\n- Short global rule.\n')
        self.put('knowledge/index.md', '# Index\n- [[Kart]]\n')
        for n in range(4):
            self.put(f'projects/p{n}/Kurallar.md', rules_file(2000 + 5000 * n)[0])
        with mock.patch.object(companion, '_SharedOpeningStore', lambda store: store):
            unshared = companion.project_rules_opening(self.store, 5000)
        self.assertEqual([e['source'] for e in unshared], [f'projects/p{n}/Kurallar.md' for n in (1, 2, 3)])
        calls = []
        for name in ('snapshot_context', 'due_tasks_context', 'source_snapshot'):
            real = getattr(self.store, name)

            def counted(*args, _name=name, _real=real, **kwargs):
                if kwargs.get('text_transform') is None:
                    calls.append((_name, repr(args), repr(sorted(kwargs.items()))))
                return _real(*args, **kwargs)
            setattr(self.store, name, counted)
        self.assertEqual(companion.project_rules_opening(self.store, 5000), unshared)
        self.assertIn('knowledge', ''.join(call[1] + call[2] for call in calls))
        self.assertEqual(len(calls), len(set(calls)), calls)

    def test_doctor_says_how_many_project_rule_files_it_left_unmeasured(self):
        # #893: doctor measures at most max_projects project rule files per call; the cut is
        # reported (JSON counts and one --human line) instead of being silent.
        self.write('Kurallar.md', '# Rules\n- Short global rule.\n')
        for n in range(3):
            self.put(f'projects/p{n}/Kurallar.md', rules_file(16000)[0])
        for cap, checked in ((2, 2), (50, 3)):
            with self.subTest(cap=cap):
                scanned = {}
                results = companion.project_rules_opening(self.store, 5000, max_projects=cap, report=scanned)
                self.assertEqual(scanned, {'checked': checked, 'total': 3})
                self.assertEqual(len(results), checked)
        spec = importlib.util.spec_from_file_location('beyin_entry_rules', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        line = 'Proje Kurallar.md ölçümü ilk 50 dosyayla sınırlı (bilgi): 57 dosyanın 7 tanesi ölçülmedi.'
        opening = {'status': 'ok', 'budget': 5000, 'project_rules_checked': 50, 'project_rules_total': 57}
        self.assertIn(line, entry.human_result({'status': 'ok', 'companion_rules_opening': opening}, 'doctor'))
        opening.update(project_rules_checked=57)
        self.assertNotIn('Proje Kurallar.md ölçümü', entry.human_result(
            {'status': 'ok', 'companion_rules_opening': opening}, 'doctor'))

    def test_recap_over_limit_scan_keeps_warning_when_project_rules_are_cut(self):
        # Codex review (P2): project rule files beyond the scan cap stay unmeasured; the daily
        # summary must keep its "lengths not fully checked" warning instead of a false clean.
        self.write('Kurallar.md', '# Rules\n- Short global rule.\n')
        for n in range(3):
            self.put(f'projects/p{n}/Kurallar.md', '# Rules\n- Short rule.\n' if n < 2 else rules_file(16000)[0])
        for options, expected in (({}, (['projects/p2/Kurallar.md'], False)), ({'max_projects': 2}, ([], True))):
            items, incomplete = recap._collect_over_limit_files(
                self.vault, self.store.state_dir, self.store, lambda p: True, **options)
            self.assertEqual(([item['path'] for item in items], bool(incomplete)), expected)

    def measured(self, **options):
        """(project, source, status) of every project rule file doctor measures, and the counts."""
        scanned = {}
        results = companion.project_rules_opening(self.store, 5000, report=scanned, **options)
        return sorted((e['project'], e['source'], e['status']) for e in results), (scanned['checked'], scanned['total'])

    def test_doctor_measures_a_scope_named_project_folder_once(self):
        # A .beyin-projects.json name and the folder's own name reach the same rule file. It is one
        # file to measure and count, under the scope's name as SessionStart resolves it.
        self.write('Kurallar.md', '# Rules\n- Short global rule.\n')
        sources = ['projects/p01/Kurallar.md', 'projects/p02/Kurallar.md']
        for source in sources:
            self.put(source, rules_file(16000)[0])
        (self.vault / '.beyin-projects.json').write_text(
            json.dumps({'folders': {'projects/p01': 'Birinci Proje'}}), encoding='utf-8')
        self.assertEqual(self.measured(max_projects=2), (
            [('Birinci Proje', sources[0], 'clipped'), ('p02', sources[1], 'clipped')], (2, 2)))

    def test_doctor_measures_the_folder_name_that_opens_with_less_room(self):
        # Global rules scoped to the folder's own name leave its rule file less room than the scope
        # name does. A blocked subfolder falls back to that name, and a hook payload may give it.
        self.write('Kurallar.md', '# Rules\n' + ''.join(
            f'- Proje kuralı {i}: uzun bir yönetim kuralı. [scope: p01]\n' for i in range(1, 120)))
        source = 'projects/p01/Kurallar.md'
        self.put(source, rules_file(2400)[0])
        below = self.vault / 'projects/p01/alt'
        below.mkdir()
        shares = {}
        for folders in ({'projects/p01': 'Birinci Proje'}, {'projects/p01': 'Birinci Proje', 'projects/p01/alt': ''}):
            with self.subTest(folders=folders):
                (self.vault / '.beyin-projects.json').write_text(json.dumps({'folders': folders}), encoding='utf-8')
                self.assertEqual(self.measured(), ([('p01', source, 'clipped')], (1, 1)))
        self.assertEqual(resolve_active_project(self.vault, below), 'p01')
        for name in ('Birinci Proje', 'p01'):
            opening = {}
            self.opening(5000, project=name, report=opening)
            shares[name] = [r['clipped'] for r in opening.get('project_rules', []) if r['source'] == source]
        self.assertEqual(shares, {'Birinci Proje': [False], 'p01': [True]})

    def test_doctor_keeps_folders_that_differ_by_dotless_i_apart(self):
        # kir and kır are two folders and two rule files. SessionStart finds each by _scope_key
        # (NFC, casefold), which keeps i and ı apart, so the dedupe must not fold them together.
        self.write('Kurallar.md', '# Rules\n- Short global rule.\n')
        sources = ['projects/kir/Kurallar.md', 'projects/kır/Kurallar.md']
        # A file system whose case-insensitive names fold ı and i together has one folder here,
        # so the scenario cannot exist there: judge by its behaviour, not by the platform.
        folders = [(self.vault / source).parent for source in sources]
        folders[0].mkdir(parents=True)
        try:
            folders[1].mkdir()
        except FileExistsError:
            self.skipTest('file system treats ı and i as the same letter')
        if os.path.samefile(*folders):
            self.skipTest('file system treats ı and i as the same letter')
        for source in sources:
            self.put(source, rules_file(16000)[0])
        self.assertEqual(self.measured(), (
            sorted([('kir', sources[0], 'clipped'), ('kır', sources[1], 'clipped')]), (2, 2)))

    def test_rules_notice_keeps_long_receipt_within_total_budget(self):
        self.seed(rules_file(45600)[0])
        receipt = 'Receipt (historical):\n' + 'x' * 3000
        for budget in (600, 601, 620, 700, 1000, 1100):
            with self.subTest(budget=budget):
                text = self.opening(budget, receipt=receipt)
                self.assertLessEqual(len(text), budget)


class InstalledOpeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='issue374-installed-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        home = base / 'home'
        home.mkdir()
        self.vault = base / 'Örnek Beyin'
        self.vault.mkdir()
        self.state = base / 'state'
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1',
                                 BEYIN_UPDATES_OFF='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        installed = run_installer(self.vault, self.state, self.env, cwd=self.vault, timeout=60, text=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def run_cli(self, script, *args, payload=None, run=run_here):
        result = run(script, args, self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode('utf-8')

    def beyin(self, *args, **options):
        return self.run_cli(self.vault / 'beyin.py', *args, **options)

    def doctor(self, part='companion_rules_opening', **options):
        return json.loads(self.beyin('doctor', '--json', **options))[part]

    def rules(self, text, folder=COMPANION, sync=True):
        path = self.vault / folder / 'Kurallar.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        if sync:
            self.beyin('sync')

    def session_start(self, cwd=None, **options):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 'issue-374', 'source': 'startup',
                   'cwd': str(cwd or self.vault)}
        output = json.loads(self.run_cli(self.vault / '.claude/scripts/beyin_v3_hook.py', '--vault', self.vault,
                                         '--state', self.state, '--harness', 'claude', payload=payload, **options))
        return output['hookSpecificOutput']['additionalContext']

    def tree(self):
        return {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                for root in (self.vault, self.state) for path in sorted(root.rglob('*')) if path.is_file()}

    def test_doctor_distinguishes_stale_rules_without_writing_or_disclosing_text(self):
        self.rules('# Rules\n- Initial rule.\n')
        self.rules('# Rules\n- STALE_PRIVATE_CANARY.\n', sync=False)
        before = self.tree()
        raw = self.beyin('doctor', '--json')
        self.assertEqual(json.loads(raw)['companion_rules_opening']['status'], 'stale')
        self.assertNotIn('STALE_PRIVATE_CANARY', raw)
        self.assertIn('beyin.py sync', self.beyin('doctor', '--human'))
        self.assertEqual(self.tree(), before)
        self.assertNotIn('STALE_PRIVATE_CANARY', self.session_start())
        self.beyin('sync')
        self.assertEqual(self.doctor()['status'], 'ok')

    def test_blank_run_in_rules_does_not_stall_the_opening(self):
        # A process of its own under a guard: a stalled hook leaves the session without context.
        (self.vault / COMPANION / 'Last-Session.md').write_text(
            '# Son oturum\n\n## 2026-12-01 10:00 · iş\nHANDOFF_CANARY\n', encoding='utf-8')
        self.rules('# Kurallar\n\n- Kısa cevap ver.\n- Tablo: | a |' + ' ' * 40000 + '| b |\n')
        context = self.session_start(run=lambda *args: run_python(*args, timeout=40))
        self.assertIn('HANDOFF_CANARY', context)
        self.assertIn('Kısa cevap ver.', context)

    def test_pinned_rules_remain_visible_when_rules_clipped(self):
        text, count = rules_file(25000)
        # Pin rule 200 (which would otherwise be in the omitted middle range)
        text = text.replace('- R0200 ', '- R0200 <!-- beyin:pin --> ')
        self.rules(text)
        context = self.session_start()
        self.assertLessEqual(len(context), 8000)
        self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)
        shown = section(context, 'Kurallar.md')
        self.assertIn('R0200', shown)
        self.assertIn('<!-- beyin:pin -->', shown)
        # The marker counts only the rules really left out: the pinned one is shown (#890).
        first, last, omitted, total = map(int, MARKER.search(shown).groups())
        self.assertTrue(first < 200 < last, (first, last))
        self.assertEqual(omitted, last - first)
        report = self.doctor()
        self.assertEqual(report['omitted_rules'], {'first': first, 'last': last, 'count': omitted, 'total': total})
        self.assertNotIn('pinned_omitted', report)

    def test_doctor_reports_pins_past_their_cap_for_main_and_project_rules(self):
        # Pinning every rule cannot bring the clipping back (#890): pins take at most half
        # the rule room, the rest clip as usual and doctor counts them.
        text, count = rules_file(25000)
        pinned = re.sub(r'(?m)^- (R\d{4}) ', r'- \1 <!-- beyin:pin --> ', text)
        self.rules(pinned, 'projects/alpha', sync=False)
        self.rules(pinned)
        context = self.session_start()
        self.assertLessEqual(len(context.encode('utf-16-le')) // 2, 10000)
        before = self.tree()
        report = self.doctor()
        human = self.beyin('doctor', '--human')
        self.assertEqual(self.tree(), before, 'doctor must not write')
        self.assertEqual(report['status'], 'clipped')
        self.assertEqual(report['pinned_omitted'], report['omitted_rules']['count'])
        self.assertIn(f'Sabitlenmiş (beyin:pin) {report["pinned_omitted"]} kural açılış payına sığmıyor (bilgi)', human)
        project = report['project_rules'][0]
        self.assertEqual((project['source'], project['status']), ('projects/alpha/Kurallar.md', 'clipped'))
        self.assertEqual(project['pinned_omitted'], project['omitted_rules']['count'])
        self.assertNotIn('ile işaretleyebilirsiniz', human)
        self.assertIn(f'Sabitlenmiş (beyin:pin) {project["pinned_omitted"]} kural açılış payına sığmıyor '
                      '(projects/alpha/Kurallar.md) (bilgi)', human)

    def test_latest_rule_order_preserves_complete_newest_items(self):
        raw, count = rules_file(15600)
        self.rules('<!-- beyin:rules-order=latest -->\n' + raw)
        context = self.session_start()
        self.assertLessEqual(len(context), 8000)
        shown = section(context, 'Kurallar.md')
        first, last, omitted, total = map(int, MARKER.search(shown).groups())
        self.assertEqual((first, last, omitted, total), (1, omitted, omitted, count))
        numbers = [int(n) for n in re.findall(r'(?m)^- R(\d{4}) ', shown)]
        self.assertEqual(numbers, list(range(last + 1, count + 1)))
        self.assertTrue(numbers)
        self.assertNotIn('beyin:rules-order', shown)

    def test_doctor_names_the_opening_ceiling_and_writes_nothing(self):
        text, count = rules_file(45600)
        self.rules(text)
        initial_context = self.session_start(run=run_python)
        self.assertLessEqual(len(initial_context.encode('utf-16-le')) // 2, 10000)
        shown = section(initial_context, 'Kurallar.md')
        self.assertTrue(shown.startswith(HEAD), shown[:160])
        first, last, omitted, total = map(int, MARKER.search(shown).groups())
        self.assertEqual((omitted, total), (last - first + 1, count))
        numbers = [int(n) for n in re.findall(r'(?m)^- R(\d{4}) ', shown)]
        self.assertEqual(numbers, list(range(1, first)) + list(range(last + 1, count + 1)))
        before = self.tree()
        report = self.doctor(run=run_python)
        human = self.beyin('doctor', '--human')
        self.assertEqual(self.tree(), before, 'doctor must not write')
        self.assertEqual((report['status'], report['budget'], report['harness']), ('clipped', 8000, 'claude'))
        self.assertEqual(report['omitted_rules'], {'first': first, 'last': last, 'count': omitted, 'total': total})
        self.assertEqual(report['measurement'], 'reference_opening')
        self.assertIn('Oturuma özel bildirimler gerçek açılışta bu payı azaltabilir.', human)
        self.assertIn(f'Gösterilmeyen kural sıraları {first}-{last} ({omitted}/{total}).', human)
        self.assertIn('Kurallar-Detay.md', human)
        self.assertIn('<!-- beyin:pin -->', human)
        self.assertIn(f'Kurallar.md açılışta kırpılıyor: kural metni {report["chars"]} karakter; '
                      f'Claude Code açılışı bu ayarlarla (8000 karakter) en fazla {report["share"]} karakterini tam gösterir',
                      human)
        self.assertIn(f'Memory hygiene: Kurallar.md opens clipped (fit ceiling {report["share"]} of {report["chars"]} chars).',
                      initial_context)
        # The number is the hook's own: a rule file of exactly that size arrives whole at SessionStart.
        whole, _ = rules_file(report['share'], exact=True)
        self.rules(whole)
        whole_context = self.session_start()
        self.assertEqual(section(whole_context, 'Kurallar.md'), whole)
        self.assertNotIn('Memory hygiene: Kurallar.md opens clipped', whole_context)
        self.assertEqual(self.doctor()['status'], 'ok')
        self.assertNotIn('Kurallar.md açılışta kırpılıyor', self.beyin('doctor', '--human'))

    def test_doctor_reports_clipped_and_stale_project_rules_without_disclosing_private(self):
        self.rules('# Rules\n- Short global rule.\n')
        self.rules('---\nvisibility: private\n---\n' + rules_file(16000)[0], 'projects/gizli')
        self.rules(rules_file(16000)[0], 'projects/alpha')
        before = self.tree()
        raw = self.beyin('doctor', '--json')
        report = json.loads(raw)['companion_rules_opening']
        human = self.beyin('doctor', '--human')
        self.assertEqual(self.tree(), before, 'doctor must not write')
        self.assertEqual(report['status'], 'ok')
        [entry] = report['project_rules']
        self.assertEqual((entry['project'], entry['source'], entry['status'], entry['clipped']),
                         ('alpha', 'projects/alpha/Kurallar.md', 'clipped', True))
        self.assertLess(entry['share'], entry['chars'])
        self.assertIn('omitted_rules', entry)
        # The count names nothing, and the file under a sensitive folder is not counted;
        # under the cap no --human line reports a cut.
        self.assertEqual((report['project_rules_checked'], report['project_rules_total']), (1, 1))
        self.assertNotIn('Proje Kurallar.md ölçümü', human)
        self.assertNotIn('gizli', raw)
        self.assertIn('projects/alpha/Kurallar.md', human)
        self.assertIn('Proje Kurallar.md açılışta kırpılıyor', human)

        # Stale project rules must be marked stale without disclosing text.
        self.rules('# Rules\n- STALE_PROJECT_CANARY.\n', 'projects/alpha', sync=False)
        stale_raw = self.beyin('doctor', '--json')
        self.assertNotIn('STALE_PROJECT_CANARY', stale_raw)
        stale_entries = json.loads(stale_raw)['companion_rules_opening'].get('project_rules') or []
        self.assertEqual([(e['project'], e['status']) for e in stale_entries], [('alpha', 'stale')])

        # Short synced project rules produce no clipped/stale warning.
        self.rules('# Rules\n- Short project rule.\n', 'projects/alpha')
        self.assertNotIn('project_rules', self.doctor())

    def test_doctor_reports_project_rules_under_the_parent_folder_real_spelling(self):
        # On a case-insensitive file system (macOS, Windows) `projects` opens `Projects/` and
        # `Projeler` opens `projeler/`; doctor must still use the spelling SessionStart labels
        # the rules with (#893).
        self.rules('# Rules\n- Short global rule.\n')
        folders = 'Projects/alpha', 'projeler/beta'
        for folder in folders:
            self.rules(rules_file(16000)[0], folder)
        expected = sorted(f'{folder}/Kurallar.md' for folder in folders)
        for source in expected:
            self.assertIn(f'[{source}]', self.session_start(cwd=self.vault / Path(source).parent))

        def project_rules():
            return sorted((e['source'], e['status']) for e in self.doctor().get('project_rules') or [])

        self.assertEqual(project_rules(), [(source, 'clipped') for source in expected])
        for folder in folders:
            self.rules('# Rules\n- STALE_PROJECT_CANARY.\n', folder, sync=False)
        self.assertEqual(project_rules(), [(source, 'stale') for source in expected])

    def test_doctor_reports_companion_opening_and_warns_when_identity_is_short(self):
        # #916: when Kurallar + Last-Session + Threads fill the opening budget, Journal.md drops to
        # an omission pointer (not a half heading) and doctor reports it. Core.md keeps its floor
        # (#1239); where that floor is short, doctor warns.
        comp = self.vault / '🔮 850-Companion'
        core = '# Düşünme ortağı\n\n' + ('Kimlik tercihi ve çalışma bağlamı notu.\n' * 120)
        rules = rules_file(3700, exact=True)[0]
        last = '## 2026-11-27 10:00 · handoff · 12345678\n' + ('Son oturum ayrıntısı ve açık adım.\n' * 55)
        threads = '## Active Threads\n' + ''.join(
            f'### Topic {i:02d}\n- [ ] 2026-11-27: Durum özeti {i} ve sonraki adım ayrıntısı. ' + 'x' * 550 + '\n'
            for i in range(11))
        journal = '## 2026-11-27 · Gözlem\n' + ('Uzun gözlem ve öğrenim notu.\n' * 200)
        for name, body in (('Core.md', core), ('Kurallar.md', rules), ('Last-Session.md', last),
                           ('Threads.md', threads), ('Journal.md', journal)):
            (comp / name).write_text(body, encoding='utf-8', newline='\n')
        self.beyin('preferences', '--companion-context-chars', '8000')
        self.beyin('sync')

        before = self.tree()
        raw = self.beyin('doctor', '--json')
        human = self.beyin('doctor', '--human')
        self.assertEqual(self.tree(), before, 'doctor must not write')
        opening = json.loads(raw)['companion_opening']
        self.assertEqual(opening['status'], 'clipped')
        self.assertEqual(opening['identity'], 'Core.md')
        self.assertTrue(opening['files']['Core.md']['clipped'])
        self.assertFalse(opening['files']['Core.md']['omitted'])
        self.assertGreaterEqual(opening['files']['Core.md']['source_chars'], opening['identity_warn_share'])
        self.assertLessEqual(opening['rendered_chars'], 8000)
        self.assertEqual(opening['client_unit'], 'utf-16')
        self.assertGreaterEqual(opening['client_units'], opening['rendered_chars'])
        self.assertTrue(opening['files']['Journal.md']['omitted'])
        self.assertNotIn('(uyarı)', human)
        self.assertIn('Core.md açılışta yarıdan az görünüyor (bilgi)', human)
        self.assertIn('Her şey yolunda', human)  # information leaves the summary alone
        self.assertIn('Journal.md açılışa sığmıyor (bilgi)', human)

        # The actual SessionStart opening shows the identity's head, not a pointer or a half heading.
        ctx = self.session_start()
        self.assertIn(core[:opening['identity_warn_share']], ctx)
        self.assertNotIn(f'[omitted ({len(core)} chars); read source]', ctx)
        self.beyin('preferences', '--companion-context-chars', '5000')
        self.assertEqual(self.doctor('companion_opening')['status'], 'warn')
        self.assertIn('Core.md açılışta çok kırpılıyor (uyarı)', self.beyin('doctor', '--human'))

        # Negative control: context_mode off reports context_off without failing.
        self.beyin('preferences', '--context-mode', 'off')
        self.assertEqual(self.doctor('companion_opening'), {'status': 'context_off'})


if __name__ == '__main__':
    unittest.main()
