import io
import unittest
from unittest.mock import patch
import zipfile

from v3_yakala_helpers import SCRIPTS, CopiedCliCase, YakalaCase, docx_bytes, yakala
from beyin_v3_docx import MAX_ARCHIVE, MAX_SOURCE, extract_docx

DRAWING = '<w:p><w:r><w:drawing/></w:r></w:p>'

def paragraph(text, more=''):
    return '<w:p><w:r><w:t xml:space="preserve">' + text + '</w:t></w:r>' + more + '</w:p>'

def table(*rows):
    """Rows of cells; a cell is its text, or (text, how many columns it spans)."""
    def cell(content):
        text, span = content if isinstance(content, tuple) else (content, None)
        merged = f'<w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>' if span is not None else ''
        return '<w:tc>' + merged + (paragraph(text) if text else '<w:p/>') + '</w:tc>'
    return '<w:tbl>' + ''.join('<w:tr>' + ''.join(map(cell, row)) + '</w:tr>' for row in rows) + '</w:tbl>'

class YakalaDocxTest(YakalaCase):
    def capture_and_extract(self, data):
        captured = yakala.capture(self.vault, files=[self.file('öğrenim.docx', data)])
        info = {}
        return yakala.extract(self.vault, yakala.find_card(self.vault, captured['id']), {}, info=info), info, captured['id']

    def test_hash_in_the_inbox_name_survives_attachment_processing(self):
        (self.vault / 'Inbox#1').mkdir()
        saved = yakala.capture(self.vault, files=[self.file('plan.txt', 'Plan hazır')])
        self.assertIn('Inbox#1', saved['path'])
        row, raw = self.isle(saved['id'])
        self.assertEqual(row['durum'], 'cikarildi')
        self.assertIn('Plan hazır', raw)

    def test_an_attachment_display_name_is_not_part_of_the_file_name(self):
        for tail in ('|Kısa ad', '|'):
            with self.subTest(tail=tail):
                captured = yakala.capture(self.vault, files=[self.file('plan.docx', docx_bytes(paragraph('Saha planı')))])
                card = self.vault / captured['path']
                original = card.read_text(encoding='utf-8')
                self.assertIn('.docx]]', original)
                card.write_text(original.replace('.docx]]', '.docx' + tail + ']]'), encoding='utf-8')
                row, raw = self.isle(captured['id'])
                self.assertEqual(row['durum'], 'cikarildi')
                self.assertEqual(raw.count('Saha planı'), 1)

    def test_text_and_table_are_saved_as_untrusted_raw_capture(self):
        data = docx_bytes(paragraph('Öğrenim 日本語') + table(['Sonuç 82']))
        (text, method, note), _, card_id = self.capture_and_extract(data)
        self.assertEqual((text, method, note), ('## öğrenim.docx\n\nÖğrenim 日本語\n\nSonuç 82', 'dosya', None))
        entry, raw = self.isle(card_id)
        self.assertEqual(entry['durum'], 'cikarildi')
        for expected in ('visibility: private', 'Güvenilmeyen kaynak metni', 'Sonuç 82'):
            self.assertIn(expected, raw)
        self.assertEqual((self.root / 'öğrenim.docx').read_bytes(), data)

    def test_mixed_attachments_preserve_docx_text_and_each_failure_warning(self):
        captured = yakala.capture(self.vault, files=[
            self.file('rapor.docx', docx_bytes(paragraph('Belge metni') + DRAWING)),
            self.file('bozuk.txt', b'PRIVATE_INVALID_\xff'),
            self.file('gecerli.txt', 'Şifre, Müşteri, Arşiv\r\nİkinci satır'),
            self.file('taranmis.pdf', b'%PDF-1.4\n')])
        row, raw = self.isle(captured['id'])
        self.assertEqual(row['durum'], 'cikarildi')
        self.assertIn('Belge metni', raw)
        self.assertIn('Şifre, Müşteri, Arşiv\nİkinci satır', raw)
        self.assertNotIn('PRIVATE_INVALID', raw)
        self.assertNotIn('\ufffd', raw)
        warning = yakala.find_card(self.vault, captured['id'])['meta']['uyari']
        for expected in ('rapor.docx', 'unsupported_content', 'bozuk.txt: okunamadı (UTF-8)',
                         'taranmis.pdf: PDF metni çıkarılamadı'):
            self.assertIn(expected, warning)
            self.assertIn(expected, row['not'])

    def test_an_unread_attachment_is_not_hidden_by_successful_text_extraction(self):
        captured = yakala.capture(self.vault, files=[
            self.file('rapor.docx', docx_bytes(paragraph('Saha raporu'))),
            self.file('cizim.png', b'synthetic image'), self.file('liste.xlsx', b'synthetic sheet')])
        row, raw = self.isle(captured['id'])
        self.assertIn('Saha raporu', raw)
        self.assertEqual(row['durum'], 'cikarildi')
        self.assertNotIn('synthetic', raw)
        self.assertIn('okunmayan 2 dosya', row.get('not') or '')
        warning = yakala.find_card(self.vault, captured['id'])['meta']['uyari']
        self.assertIn('okunmayan 2 dosya', warning)

    def test_document_without_text_keeps_agent_review_fallback(self):
        scanned = DRAWING + '<w:p><w:r><w:br w:type="page"/></w:r></w:p>' + paragraph('   \u00a0  ') + DRAWING
        for name, xml in (('image only', DRAWING), ('scan with a page break and spaces', scanned)):
            with self.subTest(name):
                (text, method, note), _, card_id = self.capture_and_extract(docx_bytes(xml, {'word/media/image1.png': b'fake'}))
                self.assertEqual((text, method), (None, 'ajan-okusun'))
                self.assertIn('no_extractable_text', note)
                entry, _ = self.isle(card_id)
                self.assertEqual(entry['yontem'], 'ajan-okusun')
                self.assertIn('no_extractable_text', entry['not'])

    def test_partial_text_keeps_its_warning_on_the_card_until_a_clean_rerun(self):
        _, info, card_id = self.capture_and_extract(
            docx_bytes(paragraph('Görünen metin') + DRAWING, {'word/media/image1.png': b'fake image'}))
        self.assertIn('unsupported_content', info['uyari'])
        row, raw = self.isle(card_id)
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'dosya'))
        self.assertIn('eksik olabilir', row['not'])
        card = yakala.find_card(self.vault, card_id)
        self.assertIn('öğrenim.docx: additional_content, unsupported_content', card['meta']['uyari'])
        self.assertIn('Görünen metin', raw)
        (self.vault / card['body'].split('[[', 1)[1].split(']]', 1)[0]).write_bytes(docx_bytes(paragraph('Tam metin')))
        row, _ = self.isle(card_id)
        self.assertNotIn('not', row)
        self.assertNotIn('uyari', yakala.find_card(self.vault, card_id)['meta'])

class DocxLimitTest(unittest.TestCase):
    SAFE = docx_bytes(paragraph('safe ' * 500))

    def assert_issue(self, data, issue):
        self.assertEqual(extract_docx(bytes(data))['issues'], [issue])

    def test_source_archive_and_xml_limits(self):
        self.assert_issue(b'x' * (MAX_SOURCE + 1), 'source_too_large')
        self.assert_issue(docx_bytes(paragraph('safe'), {'word/media/bomb.bin': b'x' * (8 * 1024 * 1024 + 1)}),
                          'archive_compression_limit')
        with zipfile.ZipFile(io.BytesIO(self.SAFE)) as archive:
            xml = archive.read('word/document.xml').decode('utf-8')
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('word/document.xml',
                             ('<!DOCTYPE w:document [<!ENTITY x "expanded">]>' + xml).encode('utf-16'))
        self.assert_issue(stream.getvalue(), 'xml_declarations_unsupported')

    def test_archive_metadata_is_bounded_before_zipfile_init(self):
        entries, comments = io.BytesIO(), io.BytesIO()
        with zipfile.ZipFile(entries, 'w') as archive:
            for index in range(2049):
                archive.writestr(f'entry-{index}.txt', b'x')
        with zipfile.ZipFile(comments, 'w') as archive:
            for index in range(20):
                info = zipfile.ZipInfo(f'entry-{index}.txt')
                info.comment = b'x' * 15000
                archive.writestr(info, b'x')
        zip64 = bytearray(self.SAFE)
        eocd = zip64.rfind(b'PK\x05\x06')
        zip64[eocd + 10:eocd + 14] = b'\xff\xff\xff\xff'
        with patch('beyin_v3_docx.zipfile.ZipFile', side_effect=AssertionError('ZipFile initialized')):
            for name, data in (('entries', entries.getvalue()), ('comments', comments.getvalue()), ('zip64', zip64)):
                with self.subTest(name):
                    self.assert_issue(data, 'archive_metadata_limit')

    def test_no_member_is_opened_with_another_compression_or_a_declared_size_over_the_limit(self):
        lzma = docx_bytes(paragraph('safe'), compression=zipfile.ZIP_LZMA)
        large = bytearray(docx_bytes(paragraph('safe'), {f'word/media/image{index}.bin': b'y' * 1024 for index in range(3)},
                                     zipfile.ZIP_STORED))
        offset = large.find(b'PK\x01\x02')
        while offset >= 0:  # central directory: declared uncompressed size at +24
            name = bytes(large[offset + 46:offset + 46 + int.from_bytes(large[offset + 28:offset + 30], 'little')])
            if name.startswith(b'word/media/'):
                large[offset + 24:offset + 28] = (MAX_ARCHIVE // 3 + 1).to_bytes(4, 'little')
            offset = large.find(b'PK\x01\x02', offset + 4)
        with patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('member opened')):
            self.assert_issue(lzma, 'unsupported_compression')
            self.assert_issue(large, 'archive_resource_limit')

    def test_a_broken_file_fails_without_raising(self):
        corrupt = bytearray(self.SAFE)
        local = corrupt.find(b'PK\x03\x04')
        name_size, extra_size = (int.from_bytes(corrupt[local + at:local + at + 2], 'little') for at in (26, 28))
        compressed_size = int.from_bytes(corrupt[local + 18:local + 22], 'little')
        corrupt[local + 30 + name_size + extra_size + compressed_size // 2] ^= 0xff
        for name, data in (('no archive', b'broken'), ('deflate payload', bytes(corrupt))):
            with self.subTest(name):
                self.assertEqual(extract_docx(data)['state'], 'failed')

class DocxContentTest(unittest.TestCase):
    def test_large_embedded_photo_does_not_hide_the_text(self):
        photo = {'word/media/image1.jpeg': bytes(range(256)) * (9 * 4096)}
        self.assertEqual(extract_docx(docx_bytes(paragraph('Fotoğraflı rapor') + DRAWING, photo, zipfile.ZIP_STORED)),
                         {'state': 'partial', 'text': 'Fotoğraflı rapor',
                          'issues': ['additional_content', 'unsupported_content']})

    def test_text_of_paragraphs_tables_and_word_elements(self):
        hyphen = '<w:r><w:t>Sayfa 5</w:t><w:noBreakHyphen/><w:t>10</w:t></w:r>'  # Ctrl+Shift+_ is an element, not text
        ptab = '<w:r><w:t>Giriş</w:t><w:ptab w:relativeTo="margin" w:alignment="right" w:leader="dot"/><w:t>3</w:t></w:r>'
        math = '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><m:r><m:t>x&gt;5</m:t></m:r></m:oMath>'
        blank, page_break = paragraph('   \u00a0  '), '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
        def in_both(run):
            return f'<w:p>{run}</w:p><w:tbl><w:tr><w:tc><w:p>{run}</w:p></w:tc></w:tr></w:tbl>'
        def shifted(row, before):  # the row starts `before` columns further right
            return table(row).replace('<w:tr>', f'<w:tr><w:trPr><w:gridBefore w:val="{before}"/></w:trPr>')
        def control(content):  # a field of a Word form
            return f'<w:sdt><w:sdtPr/><w:sdtContent>{content}</w:sdtContent></w:sdt>'
        cell, form_row = '<w:tc>' + paragraph('3') + '</w:tc>', table(['Elma', '3', '120'])[len('<w:tbl>'):-len('</w:tbl>')]
        for name, body, text, *issues in (
                ('deleted run', paragraph('Visible', '<w:del><w:r><w:t>Old</w:t></w:r></w:del>'),
                 'Visible', 'unsupported_content'),
                ('the source of a tracked move is not a second copy',
                 '<w:p><w:moveFrom w:id="1"><w:r><w:t>Taşınan paragraf</w:t></w:r></w:moveFrom></w:p>' + paragraph('Arada')
                 + '<w:p><w:moveTo w:id="2"><w:r><w:t>Taşınan paragraf</w:t></w:r></w:moveTo></w:p>',
                 'Arada\n\nTaşınan paragraf', 'unsupported_content'),
                ('tab stops of a paragraph are not tabs in its text',
                 '<w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/><w:tab w:val="right" w:pos="9000"/></w:tabs></w:pPr>'
                 '<w:r><w:t>Toplam</w:t><w:tab/><w:t>5</w:t></w:r></w:p>', 'Toplam\t5'),
                ('decomposed Turkish letters come out in NFC',
                 paragraph('S\u0327ifre, Mu\u0308s\u0327teri, Ars\u0327iv, I\u0307stanbul') + table(['Gu\u0308n']),
                 'Şifre, Müşteri, Arşiv, İstanbul\n\nGün'),
                ('no-break hyphen', in_both(hyphen), 'Sayfa 5-10\n\nSayfa 5-10'),
                ('positional tab', in_both(ptab), 'Giriş\t3\n\nGiriş 3'),
                ('empty cells keep the columns',
                 paragraph('Önce') + table(['Ad', 'Şehir', 'Rol'], ['Ayşe', '', 'Müdür</w:t></w:r></w:p><w:p><w:r><w:t>Arşiv'],
                                           ['', '', ''], ['Çağrı', 'İzmir', 'Satış']) + paragraph('Sonra'),
                 'Önce\n\nAd | Şehir | Rol\nAyşe |  | Müdür / Arşiv\nÇağrı | İzmir | Satış\n\nSonra'),
                ('values after a merged cell stay under their column',
                 table([('2026 satışları', 4)], ['Ürün', 'Ocak', 'Şubat', 'Mart'], ['Elma', ('kapalı', 2), '30'],
                       ['Armut', ('5', 'x'), ('6', 0), '7']),
                 '2026 satışları\nÜrün | Ocak | Şubat | Mart\nElma | kapalı |  | 30\nArmut | 5 | 6 | 7'),
                ('a row that starts further right',
                 (table(['Ürün', 'Ocak', 'Şubat']) + shifted(['10', '20'], 1) + shifted(['Elma', '30'], 'x')).replace(
                     '</w:tbl><w:tbl>', ''),
                 'Ürün | Ocak | Şubat\n | 10 | 20\nElma | 30'),
                ('a form field around a cell, its text or a row keeps the columns', '<w:tbl>' + ''.join((
                    form_row.replace(cell, control(cell)), form_row.replace(cell, control(control('<w:tc><w:p/></w:tc>'))),
                    form_row.replace(cell, '<w:tc>' + control(paragraph('3')) + '</w:tc>'), control(form_row))) + '</w:tbl>',
                 'Elma | 3 | 120\nElma |  | 120\nElma | 3 | 120\nElma | 3 | 120', 'unsupported_content'),
                ('an equation has no text form and is reported', paragraph('Sınır değer ', math + '<w:r><w:t xml:space="preserve">'
                                                                           ' olmalıdır.</w:t></w:r>'),
                 'Sınır değer  olmalıdır.', 'unsupported_content'),
                ('nothing but space', blank + '<w:p><w:r><w:tab/></w:r></w:p>' + page_break + '<w:p><w:r><w:cr/></w:r></w:p>',
                 '', 'no_extractable_text'),
                ('line and page breaks', paragraph('Satır 1</w:t><w:br/><w:t>Satır 2') + page_break + paragraph('   ')
                 + paragraph('İkinci sayfa'), 'Satır 1\nSatır 2\n\nİkinci sayfa')):
            with self.subTest(name):
                self.assertEqual(extract_docx(docx_bytes(body)),
                                 {'state': 'partial' if issues else 'ready', 'text': text, 'issues': issues})

    def test_phonetic_guides_keep_only_the_base_text(self):
        ruby = ('<w:ruby><w:rubyPr><w:rubyAlign w:val="center"/><w:hps w:val="10"/>'
                '<w:hpsRaise w:val="20"/><w:hpsBaseText w:val="20"/><w:lid w:val="ja-JP"/></w:rubyPr>'
                '<w:rt><w:r><w:t>とうきょう</w:t></w:r></w:rt>'
                '<w:rubyBase><w:r><w:t>東</w:t></w:r><w:r><w:t>京</w:t></w:r></w:rubyBase></w:ruby>')
        sentence = '<w:p><w:r><w:t>行先は</w:t>' + ruby + '<w:t>です。</w:t></w:r></w:p>'
        cities = table(['Şehir', 'Adet'], ['Tokyo', '3']).replace('<w:t xml:space="preserve">Tokyo</w:t>', ruby)
        for name, body, text in (('paragraph', sentence, '行先は東京です。'),
                                 ('table cell', cities, 'Şehir | Adet\n東京 | 3')):
            with self.subTest(name):
                self.assertEqual(extract_docx(docx_bytes(body)),
                                 {'state': 'partial', 'text': text, 'issues': ['unsupported_content']})

    def test_tracked_row_deletions_skip_only_the_deleted_rows(self):
        def tracked_row(row, change):
            return table(row).replace('<w:tr>', f'<w:tr><w:trPr><w:{change} w:id="1" w:author="Test"/></w:trPr>')
        deleted = tracked_row(['Elma', '3'], 'del')
        inserted = tracked_row(['Armut', '5'], 'ins').replace('w:id="1"', 'w:id="2"')
        body = (table(['Ürün', 'Adet']) + deleted + inserted).replace('</w:tbl><w:tbl>', '')
        self.assertEqual(extract_docx(docx_bytes(body)),
                         {'state': 'partial', 'text': 'Ürün | Adet\nArmut | 5', 'issues': ['unsupported_content']})
        self.assertEqual(extract_docx(docx_bytes(deleted)),
                         {'state': 'partial', 'text': '', 'issues': ['no_extractable_text', 'unsupported_content']})

    def test_deleted_text_in_a_cell_keeps_the_row_and_its_columns(self):
        deleted = '<w:del w:id="1" w:author="Test"><w:r><w:delText>Eski</w:delText></w:r></w:del>'
        body = table(['Elma', '', '3']).replace('<w:p/>', '<w:p>' + deleted + '</w:p>')
        self.assertEqual(extract_docx(docx_bytes(body)),
                         {'state': 'partial', 'text': 'Elma |  | 3', 'issues': ['unsupported_content']})

    def test_a_content_control_around_a_paragraph_or_a_table_keeps_its_text(self):
        def controlled(content):
            return f'<w:sdt><w:sdtPr/><w:sdtContent>{content}</w:sdtContent></w:sdt>'
        body = (controlled(paragraph('Kontrol paragrafı')) + controlled(table(['Ürün', 'Ocak'], ['Elma', '30']))
                + paragraph('Son paragraf'))
        self.assertEqual(extract_docx(docx_bytes(body)),
                         {'state': 'partial', 'text': 'Kontrol paragrafı\n\nÜrün | Ocak\nElma | 30\n\nSon paragraf',
                          'issues': ['unsupported_content']})

    def test_body_level_bookmarks_and_proofing_markers_keep_ready_state(self):
        markers = ('<w:bookmarkStart w:id="0" w:name="_GoBack"/><w:bookmarkEnd w:id="0"/>'
                   '<w:proofErr w:type="spellStart"/><w:proofErr w:type="spellEnd"/>')
        body = paragraph('Merhaba') + markers + paragraph('Dünya')
        self.assertEqual(extract_docx(docx_bytes(body)),
                         {'state': 'ready', 'text': 'Merhaba\n\nDünya', 'issues': []})
        self.assertEqual(extract_docx(docx_bytes(paragraph('Merhaba') + '<w:customXml/>')),
                         {'state': 'partial', 'text': 'Merhaba', 'issues': ['unsupported_body_block']})

class CopiedCliDocxTest(CopiedCliCase):
    def capture_and_process(self):
        captured = self.command('ekle', self.file('müşteri-raporu.docx', docx_bytes(paragraph('Şifre değil, Müşteri özeti'))))
        return self.command('isle', captured['id'], '--ses-yok')['kartlar'][0]

    def test_copy_without_reader_keeps_agent_fallback(self):
        row = self.capture_and_process()
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'ajan-okusun'), row)
        self.assertIn('müşteri-raporu.docx: docx_reader_missing', row['not'])
        self.assertNotIn('ModuleNotFoundError', row['not'])

    def test_adjacent_reader_loads_without_script_folder_on_path(self):
        (self.runner.parent / 'beyin_v3_docx.py').write_bytes((SCRIPTS / 'beyin_v3_docx.py').read_bytes())
        row = self.capture_and_process()
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'dosya'), row)
        stored = (self.vault / row['ham']).read_text(encoding='utf-8')
        self.assertIn('Şifre değil, Müşteri özeti', stored)
        self.assertIn('visibility: private', stored)
