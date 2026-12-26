#!/usr/bin/env python3
"""The header of a note: what sync reads from it, what it refuses, and how a change leaves the person's lines alone."""
import json
import subprocess
import sys
import time
import unittest

from v3_sync_test import ROOT, SyncCase

BODY = 'Nebula calibration fixture.\n'
TOO_DEEP = 'frontmatter nested too deeply (at most 64 levels)'


class ReadHeaderTest(SyncCase):
    def source(self, header, body=BODY, name='note.md'):
        text = '---\n' + header + '\n---\n' + body
        (self.vault / name).write_text(text, encoding='utf-8')
        return text

    def refused(self, header, reason=''):
        text = self.source(header)
        with self.assertRaisesRegex(ValueError, reason):
            self.module.parse(text)
        report = self.engine.sync()
        self.assertEqual((report['status'], report['indexed']), ('degraded', 0), report)
        self.assertEqual([w['source'] for w in report['warnings']], ['note.md'])
        self.assertEqual(self.engine.store.snapshot_context()['records'], [])

    def test_supported_values_are_indexed_and_written_back(self):
        cases = [
            ('tags: [ikinci-beyin, obsidian]', {'tags': ['ikinci-beyin', 'obsidian']}),
            ('tags: []', {'tags': []}),
            ('tags: [  ]', {'tags': []}),
            ('aliases: ["Foo, Bar", \'baz\', \'it\'\'s fine\']',
             {'aliases': ['Foo, Bar', 'baz', "it's fine"]}),
            (r'aliases: ["quote: \"x\"", "back\\slash", "line\nfeed", "\u00e7"]',
             {'aliases': ['quote: "x"', 'back\\slash', 'line\nfeed', 'ç']}),
            ('tags: [1, true, null, word]', {'tags': ['1', 'true', 'null', 'word']}),
            ('tags: [1, true, null]', {'tags': [1, True, None]}),
            ('tags:\n  - a\n  - "b c"', {'tags': ['a', 'b c']}),
            ('aliases:\n    - "Foo, Bar"\n    - \'it\'\'s fine\'\n    - plain, comma',
             {'aliases': ['Foo, Bar', "it's fine", 'plain, comma']}),
            (r'aliases:' + '\n  - "line\\nfeed"\n  - "\\u00e7"',
             {'aliases': ['line\nfeed', 'ç']}),
            ('tags:\n  - 1\n  - true\n  - null', {'tags': ['1', 'true', 'null']}),
            ('tags:\n  - a\naliases:\n    - b\ntitle:',
             {'tags': ['a'], 'aliases': ['b'], 'title': None}),
            ('title:\naliases: []', {'title': None, 'aliases': []}),
            ('title:   ', {'title': None}),
            ('tags:\naliases:', {'tags': None, 'aliases': None}),
            ('aliases: ["", \'\', " # literal", "&literal", "[literal]"]',
             {'aliases': ['', '', ' # literal', '&literal', '[literal]']}),
            ('tags:\n  - ""\n  - \' # literal\'\n  - "!literal"',
             {'tags': ['', ' # literal', '!literal']}),
            ('title: "Example"\nscore: 1\nenabled: true\nempty: null',
             {'title': 'Example', 'score': 1, 'enabled': True, 'empty': None}),
            ('metadata:\n  type: project\n  modified: 2026-09-26T12:00:00.000Z',
             {'metadata': {'type': 'project', 'modified': '2026-09-26T12:00:00.000Z'}}),
            ('facts:\n  owner: Synthetic Reviewer\n  priority: 1\n  verified: true\n  notes: null',
             {'facts': {'owner': 'Synthetic Reviewer', 'priority': 1, 'verified': True, 'notes': None}}),
            ('custom:\n  quoted: "value with spaces"\n  single: \'another value\'\n  tags: [a, b]',
             {'custom': {'quoted': 'value with spaces', 'single': 'another value', 'tags': ['a', 'b']}}),
            ('metadata:\n  empty:\n  active: true',
             {'metadata': {'empty': None, 'active': True}}),
            ('info:\n    indented_4_spaces: value\n    another: 123',
             {'info': {'indented_4_spaces': 'value', 'another': 123}}),
            ('kaynak: olcum   # not', {'kaynak': 'olcum'}),
            ('kaynak: olcum\t# not', {'kaynak': 'olcum'}),
            ('kaynak: Karar: V3 # not', {'kaynak': 'Karar: V3'}),
            ('created: {{TODAY}}', {'created': '{{TODAY}}'}),
            ('created: {{date:YYYY-MM-DD}}', {'created': '{{date:YYYY-MM-DD}}'}),
            ('created: {{}}', {'created': '{{}}'}),
            ('kaynak: "olcum" # not', {'kaynak': 'olcum'}),
            ("kaynak: 'olcum' # not", {'kaynak': 'olcum'}),
            ('kaynak: "a # b" # not', {'kaynak': 'a # b'}),
            ("kaynak: 'olcum'  # eskisi 'taslak'", {'kaynak': 'olcum'}),
            ("kaynak: 'a # b' # 'not'", {'kaynak': 'a # b'}),
            # A space after the closing quote is not part of the value.
            ("kaynak: 'olcum' \nseviye: 2", {'kaynak': 'olcum', 'seviye': 2}),
            ("kaynak: 'Ali''nin' \nseviye: 2", {'kaynak': "Ali'nin", 'seviye': 2}),
            ('kaynak: c#sharp', {'kaynak': 'c#sharp'}),
            ('kaynak: "a # b"', {'kaynak': 'a # b'}),
            ("note: 'it'quote'", {'note': "it'quote"}),
            ('aliases: ["", \'\', " # literal"]', {'aliases': ['', '', ' # literal']}),
            # A trailing comment never changes the type the bare value would have had.
            ('seviye: 2 # yuksek', {'seviye': 2}),
            ('acik: true # evet', {'acik': True}),
            ('bos: null # yok', {'bos': None}),
            ('adres: https://example.com/#bolum', {'adres': 'https://example.com/#bolum'}),
        ]
        for header, expected in cases:
            with self.subTest(header=header):
                metadata = dict(expected, id='yaml-note', project='nebula')
                text = self.source('id: yaml-note\nproject: nebula\n' + header)
                self.assertEqual(self.module.parse(text), (metadata, BODY))
                self.assertEqual(self.module.parse(self.module.render(metadata, BODY)), (metadata, BODY))
                report = self.engine.sync()
                self.assertEqual((report['status'], report['warnings']), ('succeeded', []))
                record = self.records()[0]
                self.assertEqual({key: record[key] for key in expected}, expected)

    def test_a_nested_privacy_or_trust_key_keeps_the_source_out(self):
        """#179: it is never applied, so the source must not be served with the default internal visibility."""
        for line, key in (('visibility: private', 'visibility'), ('type: project\n  visibility: public', 'visibility'),
                          ('trust: untrusted', 'trust'), ('trusted: false', 'trusted'),
                          ('remote_allowed: false', 'remote_allowed'), ('status: untrusted', 'status'),
                          ('kind: untrusted', 'kind'), ('status: Untrusted', 'status'), ('kind: UNTRUSTED', 'kind')):
            with self.subTest(line=line):
                self.refused('id: nested\nmetadata:\n  ' + line, 'nested ' + key + ' is not applied')
        # Ordinary values under the same names stay readable.
        self.source('id: nested\nproject: nebula\nmetadata:\n  status: draft\n  kind: memory')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records()[0]['metadata'], {'status': 'draft', 'kind': 'memory'})

    def test_nested_mapping_crlf_and_turkish_keys(self):
        source = self.vault / 'crlf.md'
        source.write_bytes('---\r\nid: crlf-map\r\nproject: nebula\r\nmetadata:\r\n  öncelik: yüksek\r\n'
                           '  Şifre_notu: "yok"\r\n  boş:\r\n---\r\nNebula calibration Arşiv fixture.\r\n'.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records()[0]['metadata'], {'öncelik': 'yüksek', 'Şifre_notu': 'yok', 'boş': None})

    def test_inline_json_and_plain_values_keep_existing_behaviour(self):
        body = 'Nebula calibration inline JSON fixture.\n'
        header = ('id: inline-json\nfacts: {"nested": [1, true]}\ntags: [["a"], {"b": "c"}]\n'
                  "title: Karar: V3\nnote: 'it'quote'")
        expected = {'id': 'inline-json', 'facts': {'nested': [1, True]}, 'tags': [['a'], {'b': 'c'}],
                    'title': 'Karar: V3', 'note': "it'quote"}
        self.assertEqual(self.module.parse('---\n' + header + '\n---\n' + body), (expected, body))

    def test_unicode_property_keys_may_start_with_localized_letters(self):
        header = ('özet: karar\nşirket: Avenox\nüberblick: bereit\n'
                  'étiquette: memoire\nключ: значение\n_internal: true')
        metadata, body = self.module.parse('---\n' + header + '\n---\nLocalized keys.\n')
        self.assertEqual(metadata['özet'], 'karar')
        self.assertEqual(metadata['şirket'], 'Avenox')
        self.assertEqual(metadata['überblick'], 'bereit')
        self.assertEqual(metadata['étiquette'], 'memoire')
        self.assertEqual(metadata['ключ'], 'значение')
        self.assertTrue(metadata['_internal'])
        self.assertEqual(body, 'Localized keys.\n')
        for key in ('1özet', '-özet', '.özet'):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.module.parse(f'---\n{key}: test\n---\nBody\n')

    def test_canonical_json_still_preserves_complex_metadata(self):
        metadata = {'id': 'json-note', 'project': 'nebula', 'title': None,
                    'facts': {'nested': {'values': [1, True, None]}}, 'tags': [['a'], {'b': 'c'}]}
        body = 'Nebula calibration canonical JSON fixture.\n'
        source = self.vault / 'canonical.md'
        source.write_text(self.module.render(metadata, body), encoding='utf-8')
        self.assertEqual(self.module.parse(source.read_text(encoding='utf-8')), (metadata, body))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        record = self.records()[0]
        for key, value in metadata.items():
            self.assertEqual(record[key], value)

    def test_unsupported_yaml_forms_warn_and_exclude_source(self):
        for header in (
            'field:\n  nested:\n    deeper: value', 'field:\n  nested: value\n  - item',
            'field:\n  nested: value\n    extra: value', 'field:\n\tnested: value',
            'field:\n  nested: value\n  nested: duplicate',
            'field: {nested: value}', 'field: [a, [b]]',
            'field:\n  - [nested]', 'field:\n  - {nested: value}',
            'field:\n  - - nested', 'field:\n  - nested: value',
            'field:\n  - a\n    - b', 'field:\n    - a\n  - b',
            'field: |2\n  multiline', 'field: > folded', 'field: [a,\n  b]',
            'field:\n  - |\n    multiline', 'field:\n  - >\n    folded',
            'field: &anchor value', 'field: *alias', 'field: !tag value',
            'field: [a, &anchor b]', 'field: [*alias]', 'field: [!tag value]',
            'field:\n  - &anchor a', 'field:\n  - *alias', 'field:\n  - !tag a',
            'field: [a # comment, b]', 'field:\n  - a # comment',
            'field: [# comment]', 'field: [a\t# comment]',
            'field: [a]\nfield: [b]', 'field:\nfield: value',
            'field:\n\t- a', 'field:\n \t- a', 'field:\n  - a\n\t- b',
            '  field: value', '\tfield: value', 'field:\n- a\n  - b',
            'field:\n  - ', 'field:\n  - a\n  continuation',
            'field: [a,,b]', 'field: [a,]', 'field: [a', 'field: [a] trailing',
            'field: ["a" trailing]', "field: ['unclosed]", 'field: ["unclosed]',
            r'field: ["bad\q"]', "field: ['bad'quote']",
            'field: [a: b]', 'field: [a:]', 'field: [? a]', 'field: [- a]',
            'field: # comment', 'field: {{a}} {{b}}', 'field: {{a}}}',
            'field: {{nested: {value}}}', 'field: "unclosed # comment',
            "field: 'unclosed # comment", 'field: "a" trailing # comment',
            'field: [a, b] # comment',
                'field:\n  owner:\n    name: Synthetic Reviewer',
        ):
            with self.subTest(header=header):
                self.refused('id: unsupported\nproject: nebula\n' + header)

    def test_yaml_null_and_list_values_respect_record_validation(self):
        fields = ('id', 'kind', 'status', 'project', 'updated_at', 'revision', 'visibility', 'facts')
        # An empty optional text field is an unset one, see the next test. A list of supersedes is valid.
        headers = [f'{field}: ' for field in ('id', 'revision', 'visibility', 'facts', 'supersedes')]
        headers += [f'{field}: {value}' for field in fields
                    for value in ('[public, internal]', '\n  - public\n  - internal')]
        for header in headers:
            with self.subTest(header=header):
                self.source(header)
                report = self.engine.sync()
                self.assertEqual((report['status'], report['indexed'], len(report['warnings'])), ('degraded', 0, 1))
                self.assertEqual(self.engine.store.snapshot_context()['records'], [])

    def test_empty_optional_text_fields_are_read_as_unset(self):
        # An Obsidian template leaves every property the user did not fill in as "project:".
        headers = [field + ':' for field in ('kind', 'status', 'project', 'updated_at')]
        headers += ['\n'.join(headers), 'project: null\nstatus: null', '{"kind": null, "project": null}']
        for header in headers:
            with self.subTest(header=header):
                self.source(header)
                report = self.engine.sync()
                self.assertEqual((report['status'], report['indexed'], report['warnings']), ('succeeded', 1, []))
                record, = self.engine.store.retrieve('Nebula calibration')['records']
                self.assertEqual((record['source'], record['kind']), ('note.md', 'note'))
                for field in ('status', 'project', 'updated_at'):
                    self.assertNotIn(field, record)

    def test_empty_fields_fall_back_like_missing_ones(self):
        (self.vault / 'work').mkdir()
        (self.vault / '.beyin-projects.json').write_text('{"folders": {"work": "nebula"}}', encoding='utf-8')
        (self.vault / 'work/template.md').write_text(
            '---\nproject:\nupdated_at:\nupdated: 2026-12-20\n---\nNebula calibration template note.\n', encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        record, = self.records()
        self.assertEqual((record['source'], record['updated_at']), ('work/template.md', '2026-12-20'))

    def test_a_blank_line_or_comment_inside_a_header_list_does_not_keep_the_note_out(self):
        """Obsidian reads these headers, and the same line between two properties was already fine."""
        plain = self.module.parse('---\naliases:\n  - Kira\n  - Ev sahibi\nfacts:\n  kira: 5\n  yer: Ankara\ntitle: a\n---\nm\n')
        for gap in ('\n', '  \n', '# eski\n', '  # eski\n', '\n# eski\n\n'):
            for text in (f'aliases:\n{gap}  - Kira\n  - Ev sahibi\nfacts:\n  kira: 5\n  yer: Ankara\ntitle: a',
                         f'aliases:\n  - Kira\n{gap}  - Ev sahibi\nfacts:\n  kira: 5\n{gap}  yer: Ankara\ntitle: a',
                         f'aliases:\n- Kira\n{gap}- Ev sahibi\n{gap}facts:\n{gap}  kira: 5\n  yer: Ankara\n{gap}title: a'):
                with self.subTest(text=text):
                    self.assertEqual(self.module.parse(f'---\n{text}\n---\nm\n'), plain)
        self.assertEqual(self.module.parse('---\nproje:\n\n# yok\ntitle: a\n---\nm\n')[0], {'proje': None, 'title': 'a'})
        # The gap opens no way around the other rules, and the reported line is the wrong one.
        for text, line in (('tags:\n  - a\n\n    - b', 5), ('facts:\n  a: 1\n  # x\n  - b', 5), ('tags:\n  # x\n\t- a', 4),
                           ('kişisel:\n  # x\n  - yalnız ben', 2)):
            with self.subTest(refused=text), self.assertRaisesRegex(ValueError, f'line {line}\\b'):
                self.module.parse(f'---\n{text}\n---\nm\n')

    def test_a_private_hashtag_below_tags_without_a_dash_still_keeps_the_note_out(self):
        for lines in ('tags:\n  #gizli\n  #sağlık', 'tags:\n  - sağlık\n  #gizli', 'tags:\n#gizli\n  - sağlık', 'etiketler:\n  #özel'):
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, 'private'):
                self.module.parse(f'---\n{lines}\n---\nm\n')
        for lines in ('tags:\n  #iş\n  - ev', 'tags:\n  - ev\n  # gizli değil', 'visibility: internal\ntags:\n  #gizli\n  - ev'):
            with self.subTest(lines=lines):
                self.assertEqual(self.module.parse(f'---\n{lines}\n---\nm\n')[0]['tags'], ['ev'])

    def test_utf8_bom_frontmatter_preserves_visibility_and_metadata(self):
        body = 'Nebula calibration secret private content.\n'
        content = '\ufeff---\nvisibility: private\nid: secret-note\nproject: nebula\n---\n' + body
        (self.vault / 'private_bom.md').write_bytes(content.encode('utf-8'))
        metadata, parsed_body = self.module.parse(content)
        self.assertEqual((metadata['visibility'], metadata['id'], parsed_body), ('private', 'secret-note', body))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records(audience='internal'), [])
        self.assertEqual([record['visibility'] for record in self.records(audience='private')], ['private'])

    def test_block_list_vault_sync_and_context_cli_succeed(self):
        (self.vault / 'plain.md').write_text('Nebula calibration plain note.\n', encoding='utf-8')
        (self.vault / 'flow.md').write_text('---\ntags: [nebula, calibration]\n---\nNebula calibration flow note.\n', encoding='utf-8')
        (self.vault / 'block.md').write_text('---\ntags:\n  - nebula\n  - "calibration"\ntitle:\n---\nNebula calibration block note.\n', encoding='utf-8')
        for command in (('sync',), ('context', 'Nebula calibration')):
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
                                     '--vault', str(self.vault), '--state', str(self.state), *command],
                                    capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            if command[0] == 'sync':
                self.assertEqual(output['status'], 'succeeded')
                self.assertEqual(output['indexed'], 3)
                self.assertEqual(output['warnings'], [])
            else:
                self.assertEqual({record['source'] for record in output['records']}, {'plain.md', 'flow.md', 'block.md'})
                self.assertFalse(output['abstained'])


class FlowListTest(SyncCase):
    def tags(self, value):
        return self.module.parse('---\ntags: ' + value + '\n---\nBody.\n')[0]['tags']

    def test_a_large_flow_list_is_read_in_linear_time(self):
        # 1.3 MB: a parser that cuts the rest of the text off after every item copies 100 GB here.
        count = 300_000
        text = '[' + ','.join(['a', 'a', "'x' ", '  "y"  ', ' zz'] * (count // 5)) + ']'
        started = time.perf_counter()
        tags = self.tags(text)
        elapsed = time.perf_counter() - started
        self.assertEqual((len(tags), tags[:5], set(tags)), (count, ['a', 'a', 'x', 'y', 'zz'], {'a', 'x', 'y', 'zz'}))
        self.assertLess(elapsed, 8.0, f'flow list of {count} items took {elapsed:.1f} s')

    def test_ordinary_flow_lists_keep_their_values(self):
        cases = {
            '[a, b]': ['a', 'b'],
            '[a,b]': ['a', 'b'],
            '[ a , b ]': ['a', 'b'],
            '[a b, c]': ['a b', 'c'],
            '[research, test]': ['research', 'test'],
            '[GİZLİ, private/banka]': ['GİZLİ', 'private/banka'],
            '["#private"]': ['#private'],
            '["x, y", \'it\'\'s\']': ['x, y', "it's"],
            '[\'a\' ,  "b" ,c]': ['a', 'b', 'c'],
            '["a\\"b", c]': ['a"b', 'c'],
            '[a, b ]': ['a', 'b'],
            '[1, true, null]': [1, True, None],
            '[one, 2]': ['one', '2'],
            '[]': [],
            '[ ]': [],
            '[a, b]   ': ['a', 'b'],
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(self.tags(value), expected)

    def test_malformed_flow_lists_are_still_rejected(self):
        for value in ('[a, b,]', '[a,,b]', '[,a]', '[a, [b]]', '[a, {b}]', '["a" b, c]', "['a' b]",
                      '[a, b] # yorum', '[a, "b]', '[a, # b]', '[a, b', '[a, - b]', '[a, b: c]'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.tags(value)

    def test_one_depth_rule_whatever_the_decoder_reaches(self):
        # The note is level 1: a flow or JSON value opens level 2, a nested mapping's value level 3. One bracket
        # past the deepest accepted value, and far past the decoder's own limit, the reason is the same.
        for deepest, header in ((63, 'tags: {}'), (62, 'meta:\n  key: {}'), (63, '{{"a": {}}}')):
            def parse(value):
                return self.module.parse('---\n' + header.format(value) + '\n---\nBody.\n')

            with self.subTest(header=header, depth=deepest):
                parse('[' * deepest + ']' * deepest)
            for depth in (deepest + 1, 100, 100_000):
                with self.subTest(header=header, depth=depth), self.assertRaises(ValueError) as caught:
                    parse('[' * depth + ']' * depth)
                self.assertEqual(str(caught.exception), TOO_DEEP)
            with self.subTest(header=header, closed=False), self.assertRaises(ValueError):
                parse('[' * 100_000)

    def test_a_deeply_nested_note_is_one_source_warning(self):
        deep = '[' * 100_000 + ']' * 100_000
        self.note('hostile.md', f'---\ntags: {deep}\n---\nBody.\n')
        self.note('hostile-json.md', '---\n{"a": ' + deep + '}\n---\nBody.\n')
        self.note('plain.md', '---\nproject: nebula\ntags: [zirkon, test]\n---\nNebula calibration canary.\n')
        result = self.engine.sync()
        self.assertEqual((result['status'], result['indexed']), ('degraded', 1))
        self.assertEqual(sorted(result['warnings'], key=lambda warning: warning['source']),
                         [{'source': 'hostile-json.md', 'reason': TOO_DEEP}, {'source': 'hostile.md', 'reason': TOO_DEEP}])
        self.assertEqual([record['source'] for record in self.records()], ['plain.md'])


class RewriteHeaderTest(SyncCase):
    """A change of a task moves only the lines it changes."""

    def test_task_update_never_deletes_the_comments_of_a_hand_written_header(self):
        path = self.vault / 'tasks' / 'elle.md'
        path.parent.mkdir(exist_ok=True)
        for line in ('# önce teklifi bitir', 'owner: ben  # Ayşe cuma arayacak', "owner: 'ben'  # yarın", 'owner: \u00a0[A # yarın]',
                     'owner: "ben # sen"', 'owner: C#', 'tags: ["a # b", c]', 'tags:\n  - "a # b"', 'tags: #ev #iş',
                     'açıklama: |\n  # Plan\n  a: b # c'):
            with self.subTest(line=line):
                path.write_text('---\nid: elle\nkind: task\nstatus: active\n' + line + '\n---\nGövde\n',
                                encoding='utf-8', newline='\n')
                self.engine.sync()
                updated = self.engine.update_task('elle', self.payload('elle')['revision'], {'status': 'waiting'})
                self.assertEqual(updated['status'], 'waiting')
                self.assertIn('\n' + line + '\n', path.read_text(encoding='utf-8'))

    def test_task_with_an_empty_project_can_be_updated_but_not_given_one(self):
        path = self.vault / 'task.md'
        path.write_text('---\nid: t-1\nkind: task\nrevision: 1\nstatus: active\nproject:\n---\nNebula task.\n',
                        encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.engine.update_task('t-1', 1, {'status': 'done'})['status'], 'done')
        before = path.read_bytes()
        for field in ('project', 'updated_at'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field + ' must be a string'):
                self.engine.update_task('t-1', 2, {field: None})
        self.assertEqual(path.read_bytes(), before)

    def test_block_list_task_update_moves_only_changed_lines_and_preserves_body(self):
        for label, newline in (('LF', '\n'), ('CRLF', '\r\n')):
            with self.subTest(newline=label):
                self._assert_block_list_task_update(newline)

    def _assert_block_list_task_update(self, newline):
        body = '# Nebula calibration\n\n- Keep exact prose.\n  Unicode: ölçüm 🔭\n'.replace('\n', newline)
        header = ('id: yaml-task\nkind: task\nrevision: 1\nproject: nebula\nstatus: active\n'
                  'tags:\n  - a\n  - "b c"\naliases: ["Foo, Bar", \'baz\']\ntitle:')
        source = self.vault / 'task.md'
        # Write exact bytes so the newline style is the one under test on every platform.
        source.write_bytes(('---\n' + header + '\n---\n').replace('\n', newline).encode('utf-8') + body.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        original, parsed_body = self.module.parse(source.read_bytes().decode('utf-8'))
        self.assertEqual(parsed_body, body)
        before = source.read_bytes()
        revision = self.records()[0]['revision']
        for field in ('status', 'visibility'):
            for value in (None, ['waiting']):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        self.engine.update_task('yaml-task', revision, {field: value})
                    self.assertEqual(source.read_bytes(), before)
        updated = self.engine.update_task('yaml-task', revision, {'status': 'waiting'})
        expected = dict(original, status='waiting', revision=revision + 1)
        rendered = source.read_bytes().decode('utf-8')
        self.assertEqual(self.module.parse(rendered), (expected, body))
        self.assertEqual(rendered, before.decode('utf-8').replace('status: active', 'status: "waiting"')
                         .replace('revision: 1', 'revision: %d' % (revision + 1)))
        for key, value in expected.items():
            self.assertEqual(updated[key], value)
        source.unlink()
        self.engine.sync()

    def test_task_update_keeps_the_persons_comments_bom_and_line_endings(self):
        header = ('---\n# belgeler Drive klasöründe\nid: teklif\nkind: task\nrevision: 1\nproject:\nstatus: active  # cuma sor\n  # ya da pazartesi\n'
                  "owner: 'ben # biz'  # Ayşe devralacak\ntags:\n  - iş\n  - teklif\nfacts:\n  kira: 5  # aylık\n  yer: Ankara\n---\n")
        body = '# Teklif\n\nMetin.\n'
        source = self.vault / 'teklif.md'
        for bom, newline in (('', '\n'), ('\ufeff', '\r\n')):
            with self.subTest(newline=newline):
                source.write_bytes((bom + header + body).replace('\n', newline).encode('utf-8'))
                self.engine.sync()
                revision = self.payload('teklif')['revision']
                self.engine.update_task('teklif', revision, {
                    'owner': 'Ayşe', 'status': 'waiting', 'project': 'nebula', 'due_at': '2027-01-15',
                    'facts': {'kira': 6, 'yer': 'Ankara', 'kat': 2}})
                expected = header
                for old, new in (("owner: 'ben # biz'", 'owner: "Ayşe"'), ('status: active', 'status: "waiting"'),
                                 ('project:\n', 'project: "nebula"\n'), ('kira: 5', 'kira: 6'),
                                 ('revision: 1', 'revision: %d' % (revision + 1)),
                                 ('  yer: Ankara\n', '  yer: Ankara\n  kat: 2\ndue_at: "2027-01-15"\n')):
                    expected = expected.replace(old, new)
                self.assertEqual(source.read_bytes().decode('utf-8'), (bom + expected + body).replace('\n', newline))

    def test_a_change_keeps_the_comments_and_blank_lines_inside_a_header_list(self):
        text = ('---\ntags:\n  - iş\n\n  # eski\n  - teklif\nfacts:\n  # Drive\n  kira: 5  # aylık\n\n  yer: Ankara\n'
                'status: active\n---\nm\n')
        metadata, body = self.module.parse(text)
        rewrite = lambda **changes: self.module.rewrite_header(text, body, dict(metadata, **changes)) + body
        self.assertEqual(rewrite(status='waiting'), text.replace('active', '"waiting"'))
        self.assertEqual(rewrite(facts={'kira': 6, 'yer': 'Ankara', 'kat': 2}),
                         text.replace('kira: 5', 'kira: 6').replace('Ankara\n', 'Ankara\n  kat: 2\n'))
        self.assertEqual(rewrite(tags=['yeni']),
                         text.replace('tags:\n  - iş\n\n  # eski\n  - teklif\n', 'tags: ["yeni"]\n  # eski\n'))

    def test_a_rewritten_header_never_reads_more_open(self):
        for lines, changes in (('Visibility: private\ntitle: Kira', {'visibility': 'internal'}),
                               ('gizli: evet\ntitle: Kira', {'title': 'Yeni'}),
                               ('visibility: Private\ntitle: Kira', {'visibility': 'private', 'title': 'Yeni'}),
                               ('trusted: hayır\ntitle: Kira', {'title': 'Yeni', 'facts': {'a': 1}})):
            with self.subTest(lines=lines):
                text = '---\n' + lines + '\n---\nmetin\n'
                metadata, body = self.module.parse(text)
                wanted = dict(metadata, **changes)
                header = self.module.rewrite_header(text, body, wanted)
                self.assertEqual(self.module.parse(header + body), self.module.parse(self.module.render(wanted, body)))

    def test_comments_that_cannot_stay_refuse_the_change(self):
        for lines, changes in (('Visibility: private  # aile\ntitle: Kira', {'visibility': 'internal'}),
                               ('title: Kira\ntags: ev  # tek etiket', {'tags': ['ev', 'iş']})):
            text = '---\n' + lines + '\n---\nmetin\n'
            metadata, body = self.module.parse(text)
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, '# comments'):
                self.module.rewrite_header(text, body, dict(metadata, **changes))
        text = '---\nfacts:\n  rent: 15 # aylık\n  city: Bursa # yeni\naçıklama: |\n  # Plan\n  bekle\n---\nmetin\n'
        metadata, body = self.module.parse(text)
        with self.assertRaisesRegex(ValueError, '# comments'):  # the comment of a field that goes
            self.module.rewrite_header(text, body, dict(metadata, facts={'rent': 17}))
        header = self.module.rewrite_header(text, body, dict(metadata, facts={'rent': 17, 'city': 'Bursa'}))
        self.assertIn('  rent: 17 # aylık\n  city: Bursa # yeni\n', header)
        header = self.module.rewrite_header(text, body, dict(metadata, **{'açıklama': 'kısa'}))  # its # is text
        self.assertIn('  city: Bursa # yeni\naçıklama: "kısa"\n---\n', header)
        text = '---\n# sözleşme 2027\ntags:\n- a\n- b\ntitle: Kira\n---\nmetin\n'  # a list without indentation
        metadata, body = self.module.parse(text)
        self.assertEqual(self.module.rewrite_header(text, body, dict(metadata, tags=['c'])),
                         '---\n# sözleşme 2027\ntags: ["c"]\ntitle: Kira\n---\n')


if __name__ == '__main__':
    unittest.main()
