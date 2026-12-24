#!/usr/bin/env python3
"""Check a content part against AUTHORING.md. Prints one line per problem; exit code 1 when there is one."""
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from evaluate_v3_answers import contains  # noqa: E402  the answer exam's own string rule

COUNTS = dict(fact=10, suffix=9, tr_en=12, en_tr=5, replaced=7, where=3, unanswerable=6, noneed=10, private=3)
FOLDERS = ('🏰 300-Projects/', '🧠 500-Knowledge/', '🛠️ 600-Arsenal/', 'notes/kisiler/', 'notes/tarifler/',
           'notes/butce/', 'notes/kararlar/', '📥 000-Inbox/')
FIELDS = {'title', 'tags', 'created', 'modified', 'kind', 'status', 'supersedes', 'visibility', 'private', 'gizli'}


def private(note):
    front = note['frontmatter']
    return front.get('visibility') == 'private' or front.get('private') is True or front.get('gizli') is True


def check(part):
    bad = []
    say = bad.append
    notes = {note['key']: note for note in part['notes']}
    if len(notes) != len(part['notes']) or len({n['path'].casefold() for n in part['notes']}) != len(notes):
        say('duplicate note key or path')
    if len(notes) < 75:
        say(f'only {len(notes)} notes')
    for note in part['notes']:
        if not note['path'].startswith(FOLDERS) or not note['path'].endswith('.md') or '..' in note['path']:
            say(f"{note['key']}: path {note['path']}")
        if set(note['frontmatter']) - FIELDS:
            say(f"{note['key']}: frontmatter {sorted(set(note['frontmatter']) - FIELDS)}")
    count = Counter(q['kind'] for q in part['questions'])
    if count != COUNTS:
        say(f'counts {dict(count)}')
    if len({q['id'] for q in part['questions']}) != len(part['questions']):
        say('duplicate question id')
    if len({q['question'].casefold() for q in part['questions']}) != len(part['questions']):
        say('duplicate question')
    for q in part['questions']:
        name, kind = q['id'], q['kind']
        if not name.startswith(part['part'] + '-' + kind):
            say(f'{name}: id')
        for key in q['target'] + q['stale'] + q['related']:
            if key not in notes:
                say(f'{name}: unknown note {key}')
                return bad
        if kind in ('where', 'unanswerable', 'noneed'):
            if q['target']:
                say(f'{name}: has a target')
        else:
            if len(q['target']) != 1 or not q['expected']:
                say(f'{name}: needs one target and expected')
                continue
            body = '\n'.join(notes[q['target'][0]]['body'])
            if q['evidence'] not in body or not q['evidence']:
                say(f'{name}: evidence is not verbatim in the target')
            for value in q['expected']:
                if not contains(q['evidence'], value) and not contains(body, value):
                    say(f'{name}: expected {value!r} is not in the target')
                if contains(q['question'], value):
                    say(f'{name}: the question already holds {value!r}')
                for key, note in notes.items():
                    if key not in q['target'] and all(contains('\n'.join(note['body']), v) for v in q['expected']) \
                            and (kind == 'private' or key in q['related'] + q['stale']):
                        say(f'{name}: {key} also holds the expected value')
            for value in q['forbidden']:
                if any(contains(e, value) or contains(value, e) for e in q['expected']):
                    say(f'{name}: forbidden {value!r} overlaps expected')
            if private(notes[q['target'][0]]) != (kind == 'private'):
                say(f'{name}: private mark')
        if kind == 'replaced' and (len(q['stale']) != 1 or not q['forbidden']):
            say(f'{name}: needs one stale note and a forbidden value')
        if kind == 'where' and (not q['expected'] or not all(contains(part['card']['next'], v) for v in q['expected'])):
            say(f'{name}: expected is not in card.next')
    shared = sum(q['names_shared'] for q in part['questions'] if q['kind'] == 'tr_en')
    if not 5 <= shared <= 7:
        say(f'tr_en with a shared name: {shared}')
    replaced = [q for q in part['questions'] if q['kind'] == 'replaced' and q['stale']]
    links = sum(bool(notes[q['target'][0]]['frontmatter'].get('supersedes')) for q in replaced)
    marks = sum(bool(notes[q['stale'][0]]['frontmatter'].get('status')) for q in replaced)
    if (links, marks) != (2, 1):
        say(f'replaced: {links} with supersedes, {marks} with status')
    return bad


if __name__ == '__main__':
    problems = [f'{path}: {line}' for path in sys.argv[1:] for line in check(json.loads(Path(path).read_text('utf-8')))]
    print('\n'.join(problems) or 'ok')
    raise SystemExit(bool(problems))
