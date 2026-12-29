"""Local matching only. A repeated proposal is not the same as a repeated source."""
import hashlib
import json
import re
import unicodedata
from datetime import date


def phrase(text):
    text = unicodedata.normalize('NFKC',text).casefold().replace('\u0307','').replace('ı','i')
    return ' '.join(re.findall(r'[^\W_]+',text))


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
                                     separators=(',',':')).encode()).hexdigest()


# Deliberately small vocabulary. Unknown verbs and objects are not discarded.
VERBS = {
    'check': ('kontrol', 'denetle', 'doğrula', 'test', 'sina', 'incele', 'verify', 'check'),
    'measure': ('ölç', 'ölçüm', 'measure'),
    'compare': ('karşilaştir', 'kiyasla', 'compare'),
    'record': ('kaydet', 'belgele', 'record'),
    'open': ('aç', 'etkinleştir', 'open', 'enable'),
    'close': ('kapat', 'close', 'disable'),
    'cancel': ('iptal', 'vazgeç', 'cancel'),
    'postpone': ('ertele', 'ötele', 'postpone'),
    'take': ('al', 'take'),
    'delete': ('sil', 'kaldir', 'delete', 'remove'),
    'keep': ('koru', 'sakla', 'tut', 'keep'),
    'finish': ('tamamla', 'bitir', 'finish'),
}
FORMS = {word: meaning for meaning, words in VERBS.items() for word in words}
NEGATIVE = {'değil','asla','yasak','hayir','hariç','durdur','vazgeç','not','never','without','avoid'}
FILLER = {'ile','ve','için','bir','olarak','bu','et','yap','yapilmasi','edilsin','olsun','lütfen',
          'önce','yeniden','tekrar','kez','the','a','please','to'}


def _calendar(match):
    value = match[0]
    try:
        if '-' in value:
            date.fromisoformat(value)
        else:
            day, month, year = map(int, value.split('.'))
            date(year, month, day)
    except ValueError:
        return value
    return ' tarih '


def terms(text):
    objects,verbs = set(),set()
    negative = False
    # Moving a calendar date in the wording alone is not fresh evidence.
    # Keep other quantities (prices, counts, dimensions) significant.
    # Recognize dates before phrase strips punctuation from dates and measurements alike.
    clean=phrase(re.sub(r'\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\b', _calendar, text))
    clean=re.sub(r'\b\d{1,2} (?:ocak|şubat|mart|nisan|mayis|haziran|temmuz|ağustos|eylül|ekim|kasim|aralik)(?: \d{4})?\b',' tarih ',clean)
    for word in clean.split():
        if word in FILLER:
            continue
        if word in NEGATIVE or word in ('etme','yapma'):
            negative = True
            continue
        verb = FORMS.get(word)
        if not verb and word.endswith(('ma','me')) and word[:-2] in FORMS:
            negative = True
            verb = FORMS[word[:-2]]
        if verb:
            verbs.add(verb)
        else:
            # Inflected Turkish noun cases. Keep short words, numbers and negations.
            stem = re.sub(r'(?<=.{4})(?:sini|sunu|sünü|nin|nun|nün|sü|si|su|yi|yu|yü)$','',word)
            objects.add(stem)
    return objects,verbs,negative


def profile(item):
    # Archived/draft feedback stores opaque token hashes, never source passages.
    obj,verbs,negative = terms(item['action'])
    subject,other,neg = terms(item['target'])
    return dict(subject=sorted(map(digest,subject|other)),objects=sorted(map(digest,obj)),
                verbs=sorted(verbs),negative=[neg,negative],scope=digest(phrase(item.get('scope',''))))


def _similar(a,b):
    a,b = set(a),set(b)
    return a == b or bool(a and b and len(a&b) / len(a|b) >= .8)


def match(current, previous, alias=False):
    if current['negative'] != previous['negative'] or current['scope'] != previous['scope']:
        return False
    if current['verbs'] != previous['verbs']:
        return False
    if alias and current['verbs']:
        # A user-specified topic may cover a changed label, but not a different object.
        if not previous['objects'] and current['objects'] in ([],[digest('sonucu')]):
            return True
    return (_similar(current['subject'],previous['subject']) and
            _similar(current['objects'],previous['objects']))


def _quantities(card):
    # terms already removed calendar dates. Compare quantities before discarding a near match.
    return tuple({word for word in terms(card[field])[0] if word.isdigit()} for field in ('target', 'action'))


def relation(c,item,feedback):
    """Return (id, disposition). Changed evidence is review-only, not a renewed offer."""
    current = profile(item)
    proof = item['proof']
    related = None
    for key,raw,state in c.execute("""SELECT id,body,state FROM cards WHERE state IN
              ('closed','accepted','rejected','edited','hold','offered','small','ready') ORDER BY created DESC"""):
        old = json.loads(raw)
        previous_paths={r['path'] for r in old['refs']}
        if item['refs'][0]['path'] not in previous_paths:
            continue
        alias = key == feedback
        previous = profile(old)
        if not match(current,previous,alias):
            continue
        if current != previous and _quantities(item) != _quantities(old):
            continue
        if old.get('proof'):
            same = proof == old['proof']
        else:
            # Legacy cards did not retain passage hashes. Never assume changed files agree.
            def refs(card):
                return sorted((r['path'],r['source_hash'],r['start'],r['end'],r['role']=='Karşı örnek')
                              for r in card['refs'])
            same = refs(old)==refs(item)
        if state in ('small','ready') and not old.get('related'):
            # Never merge a changed action just because it shares the same evidence.
            # For open cards require identical normalized objects and verbs.
            if current!=previous or item.get("skill")!=old.get("skill"):
                continue
        # A skill draft and an ordinary link have different deliverables.
        # Keep topic-wide closure feedback but honour the scope of ordinary answers.
        if old['kind']!=item['kind'] and state!='closed':
            continue
        if same and old['kind']==item['kind']:
            return key,'duplicate'
        if related is None:
            related = key
    for (raw,) in c.execute("SELECT data FROM delivery_log WHERE kind='feedback'"):
        row = json.loads(raw)
        if row['origin']=='card':
            continue
        if row.get('profile'):
            if not match(current,row['profile'],row['id']==feedback):
                continue
        elif row['id']!=feedback:
            continue
        if row.get('proof') == proof:
            return row['id'],'duplicate'
        if related is None:
            related=row['id']
    return (related,'review') if related else (None,None)
