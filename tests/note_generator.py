"""Seeded generator of realistic Obsidian notes, shared by the parser property tests.

Every word a person "wrote" is unique, so a test knows the truth without a parser of its own:
`Note.sections` says under which heading a prose word stands, `Note.code` holds the words that
exist only in code, `Note.links` the targets a reader can click and `Note.dead` the link-shaped
text in code or comments. Synthetic data only.
"""
from dataclasses import dataclass, field
import unicodedata

WORDS = ('ışık', 'İstanbul', 'çalışma', 'ağaç', 'şeker', 'gözlem', 'ürün', 'toplantı', 'bütçe', 'kahve', 'öneri',
         'IŞIK', 'değil', 'yarın', 'müşteri', 'taslak', 'deneme', 'kitap', 'sağlık', 'rapor', 'the', 'plan', 'review')
TITLES = ('Notlar', 'Kararlar', 'Yapılacaklar', 'Özet', 'Kaynaklar', 'C# ve F#', 'Şu an', 'Toplantı: bütçe',
          'İlk adım', 'Q3 / Q4', '`config` dosyası', 'Sorular?', '2026-11-04 görüşme', '**Önemli**', '1. Giriş')
NOTES = ('Bütçe', 'Işık Planı', 'proje/Taslak', 'Günlük 2026-11-04', 'C# Notları', 'Kişi - Ayşe', 'v1.2 sürümü')
TAGS = ('proje', 'iş/bütçe', 'okuma', 'ağ-notu', '2026/kasım')


@dataclass
class Note:
    text: str = ''
    kind: str = 'note'
    private: bool = False
    properties: dict = field(default_factory=dict)  # the simple ones, as a reader sees them
    sections: list = field(default_factory=list)    # [(level, title, [words])]; (0, '', ...) is the top
    code: list = field(default_factory=list)
    comments: list = field(default_factory=list)
    links: list = field(default_factory=list)
    dead: list = field(default_factory=list)
    unfinished: bool = False                        # a fence, comment or header the person has not closed

    def words(self):
        return [word for _, _, words in self.sections for word in words]


class Writer:
    def __init__(self, rng, *, unfinished=0.06):
        self.rng, self.note, self.count, self.chance = rng, Note(), 0, unfinished
        self.lines = []
        self.note.sections.append((0, '', []))

    # words
    def word(self, prefix='m'):
        self.count += 1
        return f'{prefix}{self.count}z'

    def prose(self, low=2, high=9):
        rng, word = self.rng, self.word()
        self.note.sections[-1][2].append(word)
        words = [rng.choice(WORDS) for _ in range(rng.randint(low, high))]
        words.insert(rng.randrange(len(words) + 1), word)
        return ' '.join(words) + rng.choice(('.', '.', '', '!', '?', ':', ' …'))

    def code_word(self):
        word = self.word('k')
        self.note.code.append(word)
        return word

    def target(self, dead=False):
        name = f'{self.rng.choice(NOTES)} {self.word("h")}'
        (self.note.dead if dead else self.note.links).append(name)
        return name

    def link(self, dead=False):
        rng, name = self.rng, self.target(dead)
        return rng.choice((f'[[{name}]]', f'[[{name}|{rng.choice(WORDS)}]]', f'[[{name}#Özet]]', f'![[{name}]]',
                           f'[[{name}#^blok-{rng.randint(1, 99)}]]', f'![[{name}#Özet|300]]'))

    def inline(self):
        """One sentence with the marks people put in sentences."""
        rng, parts = self.rng, [self.prose()]
        for _ in range(rng.choice((0, 0, 0, 1, 1, 2))):
            pick = rng.randrange(13)
            if pick < 3:
                parts.append(self.link())
            elif pick == 3:
                parts.append(f'`{self.code_word()}`')
            elif pick == 4:
                parts.append(f'`{self.link(dead=True)}`')
            elif pick == 5:
                parts.append(f'``a ` {self.code_word()}``')
            elif pick == 6:
                word = self.word('y')
                self.note.comments.append(word)
                parts.append(rng.choice((f'%%{word}%%', f'<!-- {word} -->')))
            elif pick == 7:
                parts.append('#' + rng.choice(TAGS))
            elif pick == 8:
                parts.append(f'**{self.prose(1, 2)}**')
            elif pick == 9:
                parts.append(f'[{rng.choice(WORDS)}](../{rng.choice(("ek", "resim"))}/a.png)')
            elif pick == 10:
                parts.append(rng.choice(('[site](https://example.com/a_(b)?q=1#c)', 'https://example.com/#/x', '<https://example.com>')))
            elif pick == 11:
                parts.append(rng.choice(('$x_1 < y$', '[^1]', '==vurgu==', '~~eski~~', '5 * 3 * 2', 'a_b_c', '~20 dk', '%50 indirim')))
            else:
                parts.append(f'[durum:: {rng.choice(WORDS)}]')
        rng.shuffle(parts)
        return ' '.join(parts)

    # blocks
    def heading(self, level=None, title=None):
        rng = self.rng
        level = level or rng.choice((1, 2, 2, 2, 3, 3, 4, 6))
        title = title or f'{rng.choice(TITLES)} {self.word("b")}'
        self.note.sections.append((level, title, []))
        self.lines.append('#' * level + ' ' + title + rng.choice(('',) * 9 + (' ' + '#' * level, '  ')))
        if rng.random() < .6:
            self.lines.append('')

    def paragraph(self):
        for _ in range(self.rng.choice((1, 1, 1, 2, 3))):
            self.lines.append(self.inline() + self.rng.choice(('', '', '', '  ')))
        if self.rng.random() < .1:
            self.lines[-1] += f' ^{self.rng.choice(("a1b2c3", "karar-1"))}'

    def bullets(self, prefix=''):
        rng, unit = self.rng, self.rng.choice(('  ', '    ', '\t'))
        depth, ordered = 0, rng.random() < .25
        for number in range(rng.randint(1, 6)):
            # A nested numbered list starts at 1; Markdown reads one that starts higher as text.
            mark = f'{1 if depth else number + 1}{rng.choice(".).")}' if ordered else rng.choice('---*+')
            box = rng.choice(('', '', '', '[ ] ', '[x] ', '[/] '))
            due = rng.choice(('',) * 6 + (' 📅 2026-12-30', ' ✅ 2026-11-04'))
            self.lines.append(f'{prefix}{unit * depth}{mark} {box}{self.inline()}{due}')
            if rng.random() < .12:
                self.lines.append(f'{prefix}{unit * (depth + 1)}{self.prose()}')
            if rng.random() < .1:
                self.fence(prefix + unit * depth + ' ' * (len(mark) + 1))
            depth = max(0, min(3, depth + rng.choice((-1, 0, 0, 1))))
        if rng.random() < .04:
            self.lines.append(f'{prefix}{"-"} ')

    def code_line(self):
        rng, word = self.rng, self.code_word()
        return rng.choice((f'# {word}', f'## {word}', f'### {word}', f'- {word}', f'- [ ] {word}', f'print("{word}")', '',
                           f'{word}: true', '---', f'<!-- {word} -->', f'%% {word}', f'    return {word}',
                           f'2026-11-04 10:30: {word}', f'**Karar:** {word}', self.link(dead=True), f'`{word}`', f'| {word} | b |'))

    def fence(self, indent=''):
        rng = self.rng
        mark = rng.choice(('```', '```', '```', '~~~', '````'))
        info = rng.choice(('', 'python', 'bash', 'js title="a"', 'dataview', 'mermaid', 'ad-note', ' yaml'))
        body = [self.code_line() for _ in range(rng.randint(0, 5))]
        if mark == '````':
            body += ['```sh', self.code_word(), '```']
        blank = '>' if indent.startswith('>') else ''
        self.lines += [indent + mark + info, *((indent + line) if line else blank for line in body)]
        if not indent and rng.random() < self.chance / 2:
            self.note.unfinished = True
        else:
            self.lines.append(indent + mark + rng.choice(('', '', '', ' ')))

    def item_fence(self):
        """An item whose text is the code block, as in "1. ```sh"."""
        mark = self.rng.choice(('- ', '* ', '1. ', '> - '))
        pad = '>   ' if mark[0] == '>' else ' ' * len(mark)
        body = [self.code_line().lstrip() for _ in range(self.rng.randint(0, 4))]
        self.lines += [mark + '```sh', *((pad + line).rstrip() for line in body), pad + '```']

    def tab_list(self):
        """A list indented right below its heading, as many people write it."""
        self.heading(2)
        while not self.lines[-1]:
            self.lines.pop()
        pad = self.rng.choice(('\t', '    '))
        self.lines += [f'{pad}- {self.prose()} {self.link()}' for _ in range(self.rng.randint(1, 3))]

    def one_line_fence(self):
        self.lines.append(f'```{self.code_word()}```')

    def callout(self):
        rng, lines = self.rng, self.lines
        kind = rng.choice(('note', 'warning', 'tip', 'özet', 'todo'))
        lines.append(f'> [!{kind}]{rng.choice(("", "-", "+"))} {self.prose(1, 3)}')
        for _ in range(rng.randint(0, 3)):
            lines.append('> ' + rng.choice(('', '- ', '> ', '- [ ] ')) + self.inline())
        if rng.random() < .2:
            self.fence('> ')

    def table(self):
        rng, columns = self.rng, self.rng.randint(2, 4)
        cell = lambda: rng.choice((lambda: self.prose(0, 2), lambda: f'`{self.code_word()}`', str,
                                   lambda: f'[[{self.target()}\\|ad]]'))()
        self.lines.append('| ' + ' | '.join(self.prose(0, 1) for _ in range(columns)) + ' |')
        self.lines.append('|' + '|'.join(rng.choice((' --- ', ':---', ':-:')) for _ in range(columns)) + '|')
        for _ in range(rng.randint(1, 4)):
            self.lines.append('| ' + ' | '.join(cell() for _ in range(columns)) + ' |')

    def comment(self):
        rng, words = self.rng, [self.word('y') for _ in range(self.rng.randint(1, 3))]
        self.note.comments += words
        opener, closer = rng.choice((('%%', '%%'), ('<!--', '-->')))
        body = [rng.choice((word, f'## {word}', f'- {word}', f'\n{word}\n', self.link(dead=True))) for word in words]
        body = '\n'.join(body).split('\n')
        self.lines += [opener, *body]
        if rng.random() < self.chance / 2:
            self.note.unfinished = True
        else:
            self.lines.append(closer)

    def odd(self):
        rng = self.rng
        pick = rng.randrange(12)
        if pick == 0:
            self.lines.append('---' if any(self.lines) else '***')  # on the first line it opens front matter
        elif pick == 1:
            self.lines.append(rng.choice(('***', '- - -', '___')))
        elif pick == 2:  # a very long line, as a pasted transcript is
            self.lines.append(' '.join(self.inline() for _ in range(rng.choice((40, 120)))))
        elif pick == 3:
            self.lines += [f'{{{{date:YYYY-MM-DD}}}} {self.prose()}', f'<% tp.file.title %> {self.prose()}']
        elif pick == 4:
            self.lines += ['$$', 'x < y \\\\ # z', '$$']
        elif pick == 5:
            self.lines += ['<details>', f'<summary>{self.prose(1, 2)}</summary>', '', self.prose(), '</details>']
        elif pick == 6:
            self.lines += [f'[^1]: {self.prose()}']
        elif pick == 7:  # text pasted from a chat or a PDF
            self.lines.append(self.prose() + rng.choice(('\u2028', '\x0c', '\x85', '\u00a0', '\u200b')) + self.prose())
        elif pick == 8:
            self.lines += [f'#{rng.choice(TAGS)} #{rng.choice(TAGS)}', self.prose()]
        elif pick == 9:
            self.lines += [f'{self.prose(1, 2)}', rng.choice(('===', '---'))]
        elif pick == 10:
            # Four spaces: code, or the text of the item above? Unknown, so these words ("q") prove nothing.
            self.lines += ['', f'    {self.word("q")} = 1', f'    print({self.word("q")})']
        else:
            self.lines += [f'**{rng.choice(("Karar", "Açık", "Neden", "Durum", "Next"))}:** {self.prose()}']

    def body(self, low=1, high=9):
        rng = self.rng
        makers = (self.paragraph,) * 5 + (self.heading,) * 4 + (self.bullets,) * 4 + (self.fence,) * 2 + (
            self.item_fence, self.tab_list, self.callout, self.table, self.comment, self.odd, self.odd, self.one_line_fence)
        for _ in range(rng.randint(low, high)):
            rng.choice(makers)()
            if rng.random() < .85:
                self.lines.append('')

    # front matter
    def header(self, private=None):
        rng, lines, known = self.rng, [], self.note.properties
        def put(key, shown, value=...):
            if key not in known:
                known[key] = value
                lines.append(f'{key}: {shown}' if shown else f'{key}:')
        title = f'{rng.choice(TITLES[:8])} {self.word("t")}'
        for _ in range(rng.randint(0, 7)):
            pick = rng.randrange(14)
            if pick == 0:
                put('title', *rng.choice(((f'"{title}"', title), (f"'{title}'", title))))
            elif pick == 1:
                names = rng.sample(TAGS, rng.randint(1, 3))
                if 'tags' not in known:
                    known['tags'] = names
                    lines += rng.choice(([f'tags: [{", ".join(names)}]'], ['tags:', *(f'  - {name}' for name in names)],
                                         ['tags:', *(f'- {name}' for name in names)]))
            elif pick == 2:
                put('aliases', '["Işık", "İş planı"]', ['Işık', 'İş planı'])
            elif pick == 3:
                put('created', '2026-11-04', '2026-11-04')
            elif pick == 4:
                put('modified', '2026-11-04T10:30', '2026-11-04T10:30')
            elif pick == 5:
                put('status', *rng.choice((('active', 'active'), ('done  # bitti', 'done'), ('beklemede', 'beklemede'))))
            elif pick == 6:
                put('puan', *rng.choice((('4.5', 4.5), ('3', 3))))
            elif pick == 7:
                put('yayında', *rng.choice((('true', True), ('false', False))))
            elif pick == 8:
                put('up', f'"[[{self.target()}]]"')
            elif pick == 9:
                put(rng.choice(('kaynak', 'son tarih')), rng.choice(('', 'https://example.com/a?b=c#d', '2027-01-15')))
            elif pick == 10:
                put('açıklama', rng.choice((self.word('t') + ' kısa, net', '"tırnak: \\"iç\\" #değil"')))
            elif pick == 11:
                put('cssclasses', '', None)
            elif pick == 12 and rng.random() < .3:
                put('özet', rng.choice(('>-', '|')))
                lines.append(f'  {self.word("t")} # satır')
            elif pick == 13:
                put('kind', rng.choice(('fact', 'decision', 'project')))
        if private is None:
            private = rng.random() < .15
        if private:
            self.note.private = True
            lines.insert(rng.randrange(len(lines) + 1) if rng.random() < .5 and not any(
                line[:1] in ' -' for line in lines) else 0,
                rng.choice(('visibility: private', 'visibility: "private"', 'private: true', 'gizli: true',
                            'visibility: Private', "visibility: 'private'  # aile", 'visibility: gizli', 'gizli: evet',
                            'Gizli: doğru', 'kişiye özel: evet')))
        if lines or rng.random() < .1:
            closed = rng.random() >= self.chance / 3
            self.note.unfinished |= not closed
            self.lines += ['---' + rng.choice(('',) * 12 + (' ',)), *lines, *(['---'] if closed else [])]
            if rng.random() < .5:
                self.lines.append('')

    # finishing: line endings, normal form, half-finished edits
    def finish(self):
        rng, note = self.rng, self.note
        text = '\n'.join(self.lines)
        if rng.random() < .9:
            text += '\n'
        if rng.random() < self.chance:  # sync or a crash caught the note in the middle of a word
            note.unfinished, text = True, text[:rng.randrange(len(text) + 1)]
        if rng.random() < .12:
            text = unicodedata.normalize('NFD', text)
        if rng.random() < .25:
            text = text.replace('\n', '\r\n')
            if rng.random() < .1:  # two editors, two endings
                text = text.replace('\r\n', '\n', 1 + text.count('\n') // 2)
        if rng.random() < .06:
            text = '\ufeff' + text
        note.text = text
        return note


def note(rng, *, private=None, unfinished=0.06, header=0.7):
    writer = Writer(rng, unfinished=unfinished)
    if private or rng.random() < header:
        writer.header(private)
    if rng.random() < .5:
        writer.heading(1)
    writer.body()
    return writer.finish()


def stamp(rng):
    return f'2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}', f'{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}'


def threads(rng, *, unfinished=0.03):
    """Threads.md as people and agents keep it."""
    writer = Writer(rng, unfinished=unfinished)
    writer.note.kind = 'threads'
    if rng.random() < .3:
        writer.header(False)
    if rng.random() < .8:
        writer.heading(1, 'Threads')
    for name in (rng.choice(('Active', 'Aktif', 'Açık konular')), 'Beklemede', rng.choice(('Closed', 'Kapanan konular'))):
        if name == 'Beklemede' and rng.random() < .6 or rng.random() < .1:
            continue
        writer.heading(2, name)
        for _ in range(rng.randint(0, 4)):
            writer.heading(3, f'{rng.choice(TITLES)} {writer.word("b")}')
            for _ in range(rng.randint(0, 4)):
                day, hour = stamp(rng)
                pick = rng.randrange(7)
                if pick == 0:
                    writer.lines.append(f'**Status:** active, {day}')
                elif pick == 1:
                    writer.lines.append(f'**Next:** {writer.inline()}')
                elif pick == 2:
                    writer.lines += [f'- {day}: {writer.inline()}', f'  {writer.prose()}']
                elif pick == 3:
                    writer.lines += [f'**{day} {hour}:** {writer.inline()}']
                elif pick == 4:
                    writer.lines += [f'- Sonraki: {writer.inline()}']
                else:
                    writer.body(1, 1)
            writer.lines.append('')
    return writer.finish()


def last_session(rng, *, unfinished=0.03):
    """Last-Session.md: cards, newest first, some by hand."""
    writer = Writer(rng, unfinished=unfinished)
    writer.note.kind = 'last-session'
    if rng.random() < .3:
        writer.header(False)
    if rng.random() < .8:
        writer.heading(1, 'Last Session')
    for index in range(rng.randint(0, 5)):
        day, hour = stamp(rng)
        if index == 2 and rng.random() < .4:
            writer.heading(2, 'Önceki oturumlar')
        writer.heading(2, f'{day} {hour} · {rng.choice(WORDS)} · {rng.getrandbits(32):08x}')
        for _ in range(rng.randint(1, 4)):
            pick = rng.randrange(5)
            if pick < 3:
                label = ('Yapılan', 'Karar', 'Açık')[pick]
                writer.lines.append(f'{rng.choice(("", "- "))}**{label}:** {writer.inline()}')
            else:
                writer.body(1, 1)
        writer.lines.append('')
    return writer.finish()
