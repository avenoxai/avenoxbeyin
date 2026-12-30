#!/usr/bin/env python3
"""The header of a note: what sync reads from it, what it refuses, and how a change leaves the person's lines alone."""
import time
import unittest

from v3_sync_test import SyncCase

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
            ('facts: {"nested": [1, true]}\ntags: [["a"], {"b": "c"}]',
             {'facts': {'nested': [1, True]}, 'tags': [['a'], {'b': 'c'}]}),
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
            ('kaynak: "olcum" # not', {'kaynak': 'olcum'}),
            ("kaynak: 'olcum' # not", {'kaynak': 'olcum'}),
            ('kaynak: "a # b" # not', {'kaynak': 'a # b'}),
            ("kaynak: 'olcum'  # eskisi 'taslak'", {'kaynak': 'olcum'}),
            ("kaynak: 'a # b' # 'not'", {'kaynak': 'a # b'}),
            ("kaynak: 'olcum' \nseviye: 2", {'kaynak': 'olcum', 'seviye': 2}),
            ("kaynak: 'Ali''nin' \nseviye: 2", {'kaynak': "Ali'nin", 'seviye': 2}),
            ('kaynak: c#sharp', {'kaynak': 'c#sharp'}),
            ('kaynak: "a # b"', {'kaynak': 'a # b'}),
            ("baslik: 'Rock 'n' Roll'", {'baslik': "Rock 'n' Roll"}),
            ("note: 'it'quote'", {'note': "it'quote"}),
            ('seviye: 2 # yuksek', {'seviye': 2}),
            ('acik: true # evet', {'acik': True}),
            ('bos: null # yok', {'bos': None}),
            ('adres: https://example.com/#bolum', {'adres': 'https://example.com/#bolum'}),
        ]
        for i, (header, expected) in enumerate(cases):
            with self.subTest(header=header):
                metadata = dict(expected, id=f'yaml-{i}', project='nebula')
                text = self.source(f'id: yaml-{i}\nproject: nebula\n' + header, name=f'case-{i}.md')
                self.assertEqual(self.module.parse(text), (metadata, BODY))
                self.assertEqual(self.module.parse(self.module.render(metadata, BODY)), (metadata, BODY))
        report = self.engine.sync()
        self.assertEqual((report['status'], report['warnings']), ('succeeded', []))
        for i, (header, expected) in enumerate(cases):
            record = self.payload(f'yaml-{i}')
            self.assertEqual({key: record[key] for key in expected}, expected, header)

    def test_a_nested_privacy_or_trust_key_keeps_the_source_out(self):
        """#179: it is never applied, so the source must not be served with the default internal visibility."""
        for line, key in (('visibility: private', 'visibility'), ('type: project\n  visibility: public', 'visibility'),
                          ('trust: untrusted', 'trust'), ('trusted: false', 'trusted'),
                          ('remote_allowed: false', 'remote_allowed'), ('status: untrusted', 'status'),
                          ('kind: untrusted', 'kind'), ('status: Untrusted', 'status'), ('kind: UNTRUSTED', 'kind')):
            with self.subTest(line=line):
                self.refused('id: nested\nmetadata:\n  ' + line, 'nested ' + key + ' is not applied')
        self.source('id: nested\nproject: nebula\nmetadata:\n  status: draft\n  kind: memory')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records()[0]['metadata'], {'status': 'draft', 'kind': 'memory'})

    def test_nested_mapping_crlf_and_turkish_keys(self):
        source = self.vault / 'crlf.md'
        source.write_bytes('---\r\nid: crlf-map\r\nproject: nebula\r\nmetadata:\r\n  öncelik: yüksek\r\n'
                           '  Şifre_notu: "yok"\r\n  boş:\r\n---\r\nNebula calibration Arşiv fixture.\r\n'.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records()[0]['metadata'], {'öncelik': 'yüksek', 'Şifre_notu': 'yok', 'boş': None})

    def test_unicode_property_keys(self):
        keys = ('özet', 'şirket', 'überblick', 'étiquette', 'ключ', '_internal')
        text = self.source('\n'.join(f'{key}: karar' for key in keys))
        self.assertEqual(self.module.parse(text)[0], dict.fromkeys(keys, 'karar'))
        for key in ('1özet', '-özet', '.özet'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.module.parse(self.source(f'{key}: test'))

    def test_canonical_json_still_preserves_complex_metadata(self):
        metadata = {'id': 'json-note', 'project': 'nebula', 'title': None,
                    'facts': {'nested': {'values': [1, True, None]}}, 'tags': [['a'], {'b': 'c'}]}
        body = 'Nebula calibration canonical JSON fixture.\n'
        rendered = self.module.render(metadata, body)
        (self.vault / 'canonical.md').write_text(rendered, encoding='utf-8')
        self.assertEqual(self.module.parse(rendered), (metadata, body))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        record = self.records()[0]
        self.assertEqual({key: record[key] for key in metadata}, metadata)

    def test_unsupported_yaml_forms_warn_and_exclude_source(self):
        headers = (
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
            "field: 'a', 'b'", "field: 'a' 'b'", "field: 'a', b, 'c'",
            'field:\n  owner:\n    name: Synthetic Reviewer',
        )
        for i, header in enumerate(headers):
            text = self.source(f'id: bad-{i}\nproject: nebula\n' + header, name=f'bad-{i}.md')
            with self.subTest(header=header), self.assertRaises(ValueError):
                self.module.parse(text)
        report = self.engine.sync()
        self.assertEqual((report['status'], report['indexed']), ('degraded', 0))
        self.assertCountEqual([w['source'] for w in report['warnings']], [f'bad-{i}.md' for i in range(len(headers))])
        self.assertEqual(self.engine.store.snapshot_context()['records'], [])

    def test_yaml_null_and_list_values_respect_record_validation(self):
        fields = ('id', 'kind', 'status', 'project', 'updated_at', 'revision', 'visibility', 'facts')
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
        self.note('.beyin-projects.json', '{"folders": {"work": "nebula"}}')
        self.note('work/template.md', '---\nproject:\nupdated_at:\nupdated: 2026-12-20\n---\n' + BODY)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        record, = self.records()
        self.assertEqual((record['source'], record['updated_at']), ('work/template.md', '2026-12-20'))

    def test_a_blank_line_or_comment_inside_a_header_list_does_not_keep_the_note_out(self):
        plain = self.module.parse('---\naliases:\n  - Kira\n  - Ev sahibi\nfacts:\n  kira: 5\n  yer: Ankara\ntitle: a\n---\nm\n')
        for gap in ('\n', '  \n', '# eski\n', '  # eski\n', '\n# eski\n\n'):
            for text in (f'aliases:\n{gap}  - Kira\n  - Ev sahibi\nfacts:\n  kira: 5\n  yer: Ankara\ntitle: a',
                         f'aliases:\n  - Kira\n{gap}  - Ev sahibi\nfacts:\n  kira: 5\n{gap}  yer: Ankara\ntitle: a',
                         f'aliases:\n- Kira\n{gap}- Ev sahibi\n{gap}facts:\n{gap}  kira: 5\n  yer: Ankara\n{gap}title: a'):
                with self.subTest(text=text):
                    self.assertEqual(self.module.parse(f'---\n{text}\n---\nm\n'), plain)
        self.assertEqual(self.module.parse('---\nproje:\n\n# yok\ntitle: a\n---\nm\n')[0], {'proje': None, 'title': 'a'})
        for text, line in (('tags:\n  - a\n\n    - b', 5), ('facts:\n  a: 1\n  # x\n  - b', 5), ('tags:\n  # x\n\t- a', 4),
                           ('kişisel:\n  # x\n  - yalnız ben', 2)):
            with self.subTest(refused=text), self.assertRaisesRegex(ValueError, f'line {line}\\b'):
                self.module.parse(f'---\n{text}\n---\nm\n')

    def test_a_private_hashtag_below_tags_without_a_dash_still_keeps_the_note_out(self):
        for lines in ('tags:\n  #gizli\n  #sağlık', 'tags:\n  - sağlık\n  #gizli', 'tags:\n#gizli\n  - sağlık', 'etiketler:\n  #özel',
                      'tags:\n  #iş #özel', 'tags:\n  #kişisel #özel', 'tags:\n  - sağlık\n  #ÖZEL #iş',
                      'tags:\n#iş #özel', 'tags:\n#gizli\ntitle: a', 'Etiketler:\n- sağlık\n#iş #Özel/aile'):
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, 'private'):
                self.module.parse(f'---\n{lines}\n---\nm\n')
        for lines in ('tags:\n  #iş\n  - ev', 'tags:\n  - ev\n  # gizli değil', 'tags:\n  #iş #okul\n  - ev', 'tags:\n  #kişisel #günlük\n  - ev',
                      'tags:\n  #kişisel\n  - ev', 'tags:\n  #personal\n  - ev',
                      'visibility: internal\ntags:\n  #gizli\n  - ev', 'visibility: internal\ntags:\n  - ev\n#gizli',
                      'tags:\n  - ev\n#iş #okul\ngizlilik: yok', 'tags:\n  - ev\n#visibility: private', 'tags:\n  - ev\n# özel değil'):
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

class FlowListTest(SyncCase):
    def tags(self, value):
        return self.module.parse('---\ntags: ' + value + '\n---\nBody.\n')[0]['tags']

    def test_a_large_flow_list_is_read_in_linear_time(self):
        # Slicing the remaining text for each item would copy about 200 GB.
        count = 300_000
        text = '[' + ','.join(['a', 'a', "'x' ", '  "y"  ', ' zz'] * (count // 5)) + ']'
        started = time.perf_counter()
        tags = self.tags(text)
        elapsed = time.perf_counter() - started
        self.assertEqual((len(tags), tags[:5], set(tags)), (count, ['a', 'a', 'x', 'y', 'zz'], {'a', 'x', 'y', 'zz'}))
        self.assertLess(elapsed, 8.0, f'flow list of {count} items took {elapsed:.1f} s')

    def test_flow_list_spacing_and_privacy_labels(self):
        for value in ('[a,b]', '[ a , b ]', '[a, b ]', '[a, b]   '):
            self.assertEqual(self.tags(value), ['a', 'b'])
        self.assertEqual(self.tags('[a b, c]'), ['a b', 'c'])
        self.assertEqual(self.tags('[GİZLİ, private/banka]'), ['GİZLİ', 'private/banka'])
        self.assertEqual(self.tags('["#private"]'), ['#private'])
        self.assertEqual(self.tags('[\'a\' ,  "b" ,c]'), ['a', 'b', 'c'])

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

class RewriteHeaderTest(SyncCase):
    def test_a_field_that_goes_takes_only_its_own_lines(self):
        note = "---\nid: %s\nkind: task\nstatus: %s\nowner: 'Ayla'  # ev\n%stags:\n- iş\n\n- ev\nrevision: %d\n---\nZirkon.\n"
        for id, newline in (('fatura', '\n'), ('kira', '\r\n')):
            source = self.vault / (id + '.md')
            source.write_bytes((note % (id, 'done', 'completed_at: 2026-12-20\n', 1)).replace('\n', newline).encode('utf-8'))
            self.engine.sync()
            self.engine.update_task(id, 1, {'status': 'active'})
            self.assertEqual(source.read_bytes().decode('utf-8'),
                             (note % (id, '"active"', '', 2)).replace('\n', newline))
        text = '---\ntitle: a\neski:\n- b\n\n- c\nharita:\n  d: 1\nözet: |\n  # e\n# not\nowner: f\n---\nmetin\n'
        metadata, body = self.module.parse(text)
        self.assertEqual(self.module.rewrite_header(text, body, {'title': 'a', 'owner': 'f'}),
                         '---\ntitle: a\n# not\nowner: f\n---\n')
        with self.assertRaisesRegex(ValueError, '# comments'):  # its own comment
            text = text.replace('- c', '- c\n# g\n- h')
            self.module.rewrite_header(text, body, {'title': 'a', 'owner': 'f'})

    def test_a_text_block_of_several_paragraphs_moves_as_one(self):
        for marker in ('|', '|-', '>-'):
            for gap, above in (('', ''), ('\n', '# üst yorum\n')):
                with self.subTest(marker=marker, above=above):
                    text = (f'---\nid: t2\nkind: task\nnext_action: {marker}\n  İlk paragraf\n\n  # blok içi metin\n\n'
                            f'  Son paragraf\n{gap}{above}status: open\n---\nGövde\n')
                    metadata, body = self.module.parse(text)
                    self.assertEqual(self.module.rewrite_header(text, body, dict(metadata, next_action='Yeni')),
                                     f'---\nid: t2\nkind: task\nnext_action: "Yeni"\n{gap}{above}status: open\n---\n')
                    del metadata['next_action']
                    self.assertEqual(self.module.rewrite_header(text, body, metadata),
                                     f'---\nid: t2\nkind: task\n{gap}{above}status: open\n---\n')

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
        for newline in ('\n', '\r\n'):
            body = '# Nebula calibration\n\n- Keep exact prose.\n  Unicode: ölçüm 🔭\n'.replace('\n', newline)
            header = ('id: yaml-task\nkind: task\nrevision: 1\nproject: nebula\nstatus: active\n'
                      'tags:\n  - a\n  - "b c"\naliases: ["Foo, Bar", \'baz\']\ntitle:')
            source = self.vault / 'task.md'
            # Write exact bytes so the newline style is the one under test on every platform.
            source.write_bytes((('---\n' + header + '\n---\n').replace('\n', newline) + body).encode('utf-8'))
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
            self.assertEqual({key: updated[key] for key in expected}, expected)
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

    def test_apostrophe_values_and_bare_hashtags_are_not_header_comments(self):
        # 1) Turkish/prose single-quoted value with apostrophe and '#'
        t1 = "---\ntitle: 'Ali'nin #1 görevi'\nstatus: open\n---\nBody.\n"
        m1, b1 = self.module.parse(t1)
        self.assertEqual(self.module._header_comments(t1), [])
        out1 = self.module.rewrite_header(t1, b1, dict(m1, title='Yeni başlık'))
        self.assertEqual(out1, '---\ntitle: "Yeni başlık"\nstatus: open\n---\n')

        # 2) Obsidian bare #tag list
        t2 = "---\ntags: #work #home\nstatus: open\n---\nBody.\n"
        m2, b2 = self.module.parse(t2)
        self.assertEqual(self.module._header_comments(t2), [])
        out2 = self.module.rewrite_header(t2, b2, dict(m2, tags=['work', 'home', 'urgent']))
        self.assertEqual(out2, '---\ntags: ["work", "home", "urgent"]\nstatus: open\n---\n')

        # 3) Single bare #tag beside a real comment line (must not append ' #work')
        t3 = "---\n# real header comment\ntags: #work\nstatus: open\n---\nBody.\n"
        m3, b3 = self.module.parse(t3)
        self.assertEqual(self.module._header_comments(t3), ['# real header comment'])
        out3 = self.module.rewrite_header(t3, b3, dict(m3, tags=['work', 'urgent']))
        self.assertEqual(out3, '---\n# real header comment\ntags: ["work", "urgent"]\nstatus: open\n---\n')

        # 4) Bare #tag list with trailing real inline comment
        t4 = "---\ntags: #work #home  # gercek yorum\nstatus: open\n---\nBody.\n"
        m4, b4 = self.module.parse(t4)
        self.assertEqual(self.module._header_comments(t4), ['# gercek yorum'])
        out4 = self.module.rewrite_header(t4, b4, dict(m4, status='done'))
        self.assertEqual(out4, '---\ntags: #work #home  # gercek yorum\nstatus: "done"\n---\n')

        # 5) Negative control: real comment after properly quoted value
        t5 = "---\nstatus: 'done'  # was 'waiting'\n---\nBody.\n"
        m5, b5 = self.module.parse(t5)
        self.assertEqual(self.module._header_comments(t5), ["# was 'waiting'"])
        out5 = self.module.rewrite_header(t5, b5, dict(m5, status='open'))
        self.assertEqual(out5, '---\nstatus: "open"  # was \'waiting\'\n---\n')


if __name__ == '__main__':
    unittest.main()
