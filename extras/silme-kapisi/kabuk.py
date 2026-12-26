"""Kabuk metnini basit komutlara ayırır. Tam bir kabuk değildir; silme kapısının gördüğü biçimleri tanır.

Tırnak içi tek sözcüktür. $(...) ve `...` içi ayrıca ayrıştırılır; heredoc gövdesi okuyan komuta bağlanır.
"""
import re
from types import SimpleNamespace as Kayit

EN_DERIN = 60
YON = re.compile(r'(?:\d*|\{\w+\})(?:<<<|<<-?|<&|<>|<(?!\()|>>|>\||>&|>(?!\())|&>>?')
DEGISKEN = re.compile(r'\$(?:(\w+)|[?#@*!$-])')
SUSLU = re.compile(r'\$\{(\w+)(?::\?[^}$`]*)?\}')
DUZ = re.compile(r'''[^\s'"\\$`;&|()<>]+''')
DUZ_CIFT = re.compile(r'[^"\\$`]+')
ANSI = {'n': '\n', 't': '\t', 'r': '\r', 'e': '\x1b', 'a': '\a', 'b': '\b'}
ATLA = {'then', 'do', 'else', 'elif', '!', 'coproc', 'time'}
KAPAT = {'if': 'fi', 'while': 'done', 'until': 'done', 'for': 'done', 'select': 'done', 'case': 'esac', '{': '}'}


class Cozulemedi(Exception):
    """Komut bu ayrıştırıcı için çok derin."""


class Ayristirici:
    """liste(): [([aşama, ...], ayraç), ...]. Aşama ya basit komuttur (sozcukler) ya da grup (liste).

    Sözcük: parcalar = [('duz', metin, tırnaklı) | ('degisken', ad, tırnaklı) | ('ic', liste, tırnaklı)]."""

    def __init__(self, metin, derinlik=0):
        self.k, self.i, self.n, self.derinlik, self.bekleyen = metin, 0, len(metin), derinlik, []

    def bak(self, metin):
        return self.k.startswith(metin, self.i)

    def bosluk(self):
        while self.i < self.n:
            if self.k[self.i] in ' \t\r':
                self.i += 1
            elif self.bak('\\\n'):
                self.i += 2
            elif self.k[self.i] == '#':
                son = self.k.find('\n', self.i)
                self.i = self.n if son < 0 else son
            else:
                return

    def alt_liste(self, bitir):
        self.derinlik += 1
        if self.derinlik > EN_DERIN:
            raise Cozulemedi
        sonuc = self.liste(bitir)
        self.derinlik -= 1
        return sonuc

    def liste(self, bitir=''):
        sonuc, boru, acik = [], [], False  # acik: boru işaretinden sonrası bekleniyor
        while True:
            self.bosluk()
            c = self.k[self.i:self.i + 1]
            ayrac = ''
            if not c:
                break
            if c == '\n':
                self.i += 1
                self.govdeleri_oku()
                ayrac = '' if acik else ';'
            elif self.bak('&&') or self.bak('||'):
                ayrac = self.k[self.i:self.i + 2]
                self.i += 2
            elif c == '|':
                self.i += 2 if self.bak('|&') else 1
                acik = True
            elif c == ';' or c == '&' and not self.bak('&>'):
                ayrac = c
                self.i += 1
            elif c == ')':
                if bitir == ')':
                    self.i += 1
                    break
                if bitir == 'esac':  # case deseni: a|b)
                    boru = []
                ayrac = ';'
                self.i += 1
            else:
                asama = self.asama(bitir)
                if asama == 'bitti':
                    break
                if asama:
                    if boru and not acik:
                        sonuc.append((boru, ';'))
                        boru = []
                    boru.append(asama)
                    acik = False
            if ayrac and boru:
                sonuc.append((boru, ayrac))
                boru, acik = [], False
        if boru:
            sonuc.append((boru, ';'))
        return sonuc

    def asama(self, bitir):
        if self.bak('('):
            onceki = list(self.bekleyen) if self.bak('((') else None
            self.i += 1
            grup = Kayit(liste=self.alt_liste(')'), alt_kabuk=True, kosullu=False, yonler=[])
            self.bekleyen = self.bekleyen if onceki is None else onceki  # ((x = 1 << 2)) heredoc değildir
            return self.kuyruk(grup)
        if YON.match(self.k, self.i):
            return self.kuyruk(Kayit(liste=None, sozcukler=[], yonler=[]))
        ilk = self.sozcuk()
        ad = ilk.parcalar[0][1] if len(ilk.parcalar) == 1 and ilk.parcalar[0][0] == 'duz' and not ilk.parcalar[0][2] else ''
        if ad == bitir and ad:
            return 'bitti'
        if ad == 'time':
            self.bosluk()
            self.i += 3 if self.bak('-p ') or self.bak('-- ') else 0
        if ad in ATLA or ad in KAPAT.values():
            return None
        if ad in KAPAT:
            bas = []
            if ad in ('for', 'select', 'case'):
                self.bosluk()
                while self.i < self.n and self.k[self.i] not in ';\n':
                    if self.bak('(('):  # for ((i=0; i<3; i++))
                        self.i += 2
                        derin, parcalar = 2, []
                        while self.i < self.n and derin > 0:
                            c = self.k[self.i]
                            if c in '$`':
                                self.dolar(parcalar, False)
                            elif c == '\\':
                                self.i += 2
                            elif c == '(':
                                derin += 1
                                self.i += 1
                            elif c == ')':
                                derin -= 1
                                self.i += 1
                            else:
                                self.i += 1
                        if parcalar:
                            bas.append(Kayit(parcalar=parcalar))
                    elif self.k[self.i] in '()<>&|':
                        self.i += 1
                    else:
                        bas.append(self.sozcuk())
                        if ad == 'case' and self.k[self.i - 3:self.i] in (' in', '\tin'):
                            break
                    self.bosluk()
            grup = Kayit(liste=self.alt_liste(KAPAT[ad]), alt_kabuk=False, kosullu=ad != '{', yonler=[])
            if bas:
                bas.insert(0, ilk)
                grup.liste.insert(0, ([Kayit(liste=None, sozcukler=bas, yonler=[])], ';'))
            return self.kuyruk(grup)
        if ad == '[[':
            sozcukler = [ilk]
            while self.i < self.n and not self.bak(']]'):
                if self.k[self.i] in ' \t\r\n;&|()<>':
                    self.i += 1
                else:
                    sozcukler.append(self.sozcuk())
            self.i += 2
            return Kayit(liste=None, sozcukler=sozcukler, yonler=[])
        if ad == 'function':
            self.bosluk()
            self.sozcuk()
            self.bosluk()
        islev = re.compile(r'[ \t]*\([ \t]*\)').match(self.k, self.i)
        if islev or ad == 'function':  # gövde tanımlandığı yerde çalışıyor sayılır
            self.i = islev.end() if islev else self.i
            self.bosluk()
            while self.bak('\n'):
                self.i += 1
                self.bosluk()
            govde = self.asama('') if self.i < self.n else None
            return Kayit(liste=[([govde], ';')], alt_kabuk=True, kosullu=True, yonler=[]) if isinstance(govde, Kayit) else None
        return self.kuyruk(Kayit(liste=None, sozcukler=[ilk], yonler=[]))

    def kuyruk(self, asama):
        """Basit komutun kalan sözcükleri ve yönlendirmeler."""
        while True:
            self.bosluk()
            yon = YON.match(self.k, self.i)
            if yon:
                self.i = yon.end()
                self.bosluk()
                kayit = Kayit(tur=re.sub(r'^(?:\d+|\{\w+\})', '', yon.group()), hedef=self.sozcuk(), govde=None)
                asama.yonler.append(kayit)
                if kayit.tur in ('<<', '<<-'):
                    self.bekleyen.append(kayit)
            elif (self.i >= self.n or self.k[self.i] in '\n;&|)' or asama.liste is not None
                  or self.bak('(') and not (self.k[self.i - 1] == '=' and asama.sozcukler)):
                return asama
            elif self.bak('('):  # dizi: A=(a b)
                self.i += 1
                while self.i < self.n and self.k[self.i] != ')':
                    if self.k[self.i] in ' \t\r\n;&|(<>':
                        self.i += 1
                    else:
                        asama.sozcukler[-1].parcalar += [('duz', ' ', True), *self.sozcuk().parcalar]
                self.i += 1
            else:
                asama.sozcukler.append(self.sozcuk())

    def govdeleri_oku(self):
        for kayit in self.bekleyen:
            etiket = ''.join(p[1] for p in kayit.hedef.parcalar if p[0] == 'duz')
            tirnakli, satirlar = any(p[2] for p in kayit.hedef.parcalar), []
            while self.i < self.n:
                son = self.k.find('\n', self.i)
                son = self.n if son < 0 else son
                satir = self.k[self.i:son]
                kirpik = satir.strip(' \t\r')
                if kirpik == etiket:
                    self.i = min(son + 1, self.n)
                    break
                if kirpik.startswith(etiket + ')'):  # $(cat <<E ... E)
                    self.i += satir.index(etiket) + len(etiket)
                    break
                satirlar.append(satir)
                self.i = min(son + 1, self.n)
            metin = '\n'.join(satirlar)
            if tirnakli:
                kayit.govde = Kayit(parcalar=[('duz', metin, True)])
            else:
                ic = Ayristirici(metin, self.derinlik + 1)
                kayit.govde = Kayit(parcalar=[])
                while ic.i < ic.n:
                    ic.cift(kayit.govde.parcalar, '')
        self.bekleyen = []

    def sozcuk(self):
        p = []
        while self.i < self.n:
            c = self.k[self.i]
            duz = DUZ.match(self.k, self.i)
            if duz:
                p.append(('duz', duz.group(), False))
                self.i = duz.end()
            elif c == '\\':
                if self.k[self.i + 1:self.i + 2] != '\n':
                    p.append(('duz', self.k[self.i + 1:self.i + 2], True))
                self.i += 2
            elif c == "'":
                son = self.k.find("'", self.i + 1)
                son = self.n if son < 0 else son
                p.append(('duz', self.k[self.i + 1:son], True))
                self.i = son + 1
            elif self.bak("$'"):
                self.i += 2
                metin = ''
                while self.i < self.n and self.k[self.i] != "'":
                    if self.k[self.i] == '\\':
                        self.i += 1
                        metin += ANSI.get(self.k[self.i:self.i + 1], self.k[self.i:self.i + 1])
                    else:
                        metin += self.k[self.i]
                    self.i += 1
                p.append(('duz', metin, True))
                self.i += 1
            elif c == '"' or self.bak('$"'):
                self.i += 1 if c == '"' else 2
                p.append(('duz', '', True))
                while self.i < self.n and self.k[self.i] != '"':
                    self.cift(p)
                self.i += 1
            elif c in '$`':
                self.dolar(p, False)
            elif (self.bak('<(') or self.bak('>(')) and not p:
                self.i += 2
                p.append(('ic', self.alt_kabuk(), False))
            else:
                break
        if not p:  # sözcük başlatmayan karakter; yerinde sayma
            self.i += self.i < self.n and self.k[self.i] not in '\n;&|)'
        birlesik = []
        for parca in p:
            if birlesik and parca[0] == birlesik[-1][0] == 'duz' and parca[2] == birlesik[-1][2]:
                birlesik[-1] = ('duz', birlesik[-1][1] + parca[1], parca[2])
            else:
                birlesik.append(parca)
        return Kayit(parcalar=birlesik)

    def cift(self, p, kapanis='"'):
        """Çift tırnak ya da tırnaksız heredoc içinden bir parça."""
        c = self.k[self.i]
        duz = DUZ_CIFT.match(self.k, self.i)
        if duz:
            p.append(('duz', duz.group(), True))
            self.i = duz.end()
        elif c == '\\':
            sonra = self.k[self.i + 1:self.i + 2]
            p.append(('duz', '' if sonra == '\n' else sonra if sonra in ('$', '`', '\\', '"') else c + sonra, True))
            self.i += 2
        elif c in '$`':
            self.dolar(p, True)
        else:
            p.append(('duz', c, True))
            self.i += 1

    def alt_kabuk(self):
        onceki, self.bekleyen = self.bekleyen, []
        sonuc = self.alt_liste(')')
        self.bekleyen = onceki
        return sonuc

    def dolar(self, p, tirnakli):
        if self.bak('`'):
            son = self.i + 1
            while son < self.n and self.k[son] != '`':
                son += 2 if self.k[son] == '\\' else 1
            if self.derinlik >= EN_DERIN:
                raise Cozulemedi
            metin = re.sub(r'\\([`$\\])', r'\1', self.k[self.i + 1:son])
            p.append(('ic', Ayristirici(metin, self.derinlik + 1).liste(), tirnakli))
            self.i = son + 1
        elif self.bak('$('):
            self.i += 2
            p.append(('ic', self.alt_kabuk(), tirnakli))
        elif self.bak('${'):
            m = SUSLU.match(self.k, self.i)
            if m:
                p.append(('degisken', m.group(1), tirnakli))
                self.i = m.end()
                return
            self.i += 2
            p.append(('degisken', '', tirnakli))
            self.derinlik += 1
            if self.derinlik > EN_DERIN:
                raise Cozulemedi
            acik = False  # ${x%"}"}: tırnak içindeki } kapanış değildir
            while self.i < self.n and (acik or self.k[self.i] != '}'):
                if self.k[self.i] in '$`':
                    self.dolar(p, tirnakli)
                elif self.k[self.i:self.i + 3] in ("'}'", "'\"'"):
                    self.i += 3
                elif self.k[self.i] == '"':
                    acik = not acik
                    self.i += 1
                else:
                    self.i += 2 if self.k[self.i] == '\\' else 1
            self.derinlik -= 1
            self.i += 1
        else:
            m = DEGISKEN.match(self.k, self.i)
            p.append(('degisken', m.group(1) or '', tirnakli) if m else ('duz', '$', tirnakli))
            self.i = m.end() if m else self.i + 1
