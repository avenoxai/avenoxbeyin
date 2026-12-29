"""Bounded, standard-library text extraction for captured DOCX files."""

import io
from pathlib import PurePosixPath
import re
import struct
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib


W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
MAX_SOURCE = 32 * 1024 * 1024
# Bound all declared sizes, but decompress only the document body.
MAX_ARCHIVE = 2 * MAX_SOURCE
MAX_XML = 2 * 1024 * 1024
MAX_TEXT = 1024 * 1024
MAX_CENTRAL_DIRECTORY = 256 * 1024
MAX_ENTRIES = 2048


def _preflight_archive(raw):
    """Bound and validate ZIP metadata before ZipFile materializes its directory."""
    start = max(0, len(raw) - (22 + 0xFFFF))
    end = raw.rfind(b'PK\x05\x06', start)
    if end < 0 or len(raw) - end < 22:
        raise ValueError('invalid_docx')
    _, disk, directory_disk, disk_entries, entries, directory_size, directory_offset, comment_size = \
        struct.unpack_from('<4s4H2LH', raw, end)
    if end + 22 + comment_size != len(raw):
        raise ValueError('invalid_docx')
    # Reject ZIP64 before zipfile can use its extended counts or offsets.
    if (disk or directory_disk or disk_entries != entries or entries > MAX_ENTRIES
            or directory_size > MAX_CENTRAL_DIRECTORY or directory_offset == 0xFFFFFFFF
            or (end >= 20 and raw[end - 20:end - 16] == b'PK\x06\x07')):
        raise ValueError('archive_metadata_limit')
    if directory_offset + directory_size != end:
        raise ValueError('invalid_docx')


def extract_docx(raw):
    """Return text and a state; never treat images or omitted stories as complete."""
    if len(raw) > MAX_SOURCE:
        return {'state': 'failed', 'text': '', 'issues': ['source_too_large']}
    issues = set()
    try:
        _preflight_archive(raw)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if len(entries) > MAX_ENTRIES:
                raise ValueError('archive_metadata_limit')
            if any(entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                   for entry in entries):
                raise ValueError('unsupported_compression')
            if sum(entry.file_size for entry in entries) > MAX_ARCHIVE:
                raise ValueError('archive_resource_limit')
            if len(set(names)) != len(names):
                raise ValueError('duplicate_archive_member')
            for entry in entries:
                name = PurePosixPath(entry.filename)
                if (name.is_absolute() or '..' in name.parts or '\\' in entry.filename
                        or ':' in entry.filename):
                    raise ValueError('unsafe_archive_member')
                if entry.flag_bits & 1:
                    raise ValueError('encrypted_archive')
                if entry.file_size > max(4096, entry.compress_size * 200):
                    raise ValueError('archive_compression_limit')
            document = archive.getinfo('word/document.xml')
            if document.file_size > MAX_XML:
                raise ValueError('xml_resource_limit')
            with archive.open(document) as stream:
                xml = stream.read(MAX_XML + 1)
            if len(xml) > MAX_XML:
                raise ValueError('xml_resource_limit')
            decoded = xml.decode('utf-16') if xml[:2] in (b'\xff\xfe', b'\xfe\xff') else xml.decode('utf-8-sig')
            # Check declarations before parsing. Pass only the checked Unicode text.
            if '\0' in decoded or '<!' in decoded:
                raise ValueError('xml_declarations_unsupported')
            root = ET.fromstring(decoded)
            if root.tag != W + 'document':
                raise ValueError('unsupported_wordprocessing_namespace')
            body = root.find(W + 'body')
            if body is None:
                raise ValueError('document_body_missing')
            unsupported = {'drawing', 'pict', 'object', 'altChunk', 'txbxContent',
                           'footnoteReference', 'endnoteReference', 'commentReference',
                           'fldChar', 'instrText', 'ins', 'del', 'moveFrom', 'moveTo', 'sdt', 'sym',
                           'oMath', 'ruby'}
            if any(node.tag.rsplit('}', 1)[-1] in unsupported for node in root.iter()):
                issues.add('unsupported_content')
            if any(name.startswith(('word/media/', 'word/header', 'word/footer')) or
                   name in ('word/footnotes.xml', 'word/endnotes.xml', 'word/comments.xml')
                   for name in names):
                issues.add('additional_content')

            # moveFrom keeps the old copy of a tracked move as ordinary runs; pPr holds tab stops, never text.
            skip = {W + name for name in ('del', 'moveFrom', 'txbxContent', 'drawing', 'pict', 'pPr', 'rt')}
            symbols = {W + 'tab': '\t', W + 'ptab': '\t', W + 'noBreakHyphen': '-', W + 'br': '\n', W + 'cr': '\n'}

            def runs(item, depth=0):
                if depth > 64:
                    raise ValueError('xml_depth_limit')
                if item.tag == W + 'r':
                    hidden = item.find(W + 'rPr/' + W + 'vanish')
                    if hidden is not None and hidden.get(W + 'val') not in ('0', 'false', 'off'):
                        issues.add('unsupported_content')
                        return
                if item.tag == W + 't':
                    yield item.text or ''
                elif item.tag in symbols:
                    yield symbols[item.tag]
                elif item.tag not in skip:
                    for child in item:
                        yield from runs(child, depth + 1)

            def inside(node, name=None):  # a form may wrap a block, a row, a cell or its text in a content control
                for child in node:
                    if child.tag in (W + 'sdt', W + 'sdtContent'):
                        yield from inside(child, name)
                    elif child.tag == W + name if name else child.tag not in (W + 'sdtPr', W + 'sdtEndPr'):
                        yield child

            def columns(node, path):
                found = node.find(path)
                value = found.get(W + 'val', '') if found is not None else ''
                return min(int(value), 63) if re.fullmatch('[1-9][0-9]{0,3}', value) else 0  # Word's own limit is 63

            blocks = []
            size = 0
            for block in inside(body):
                if block.tag == W + 'sectPr':
                    continue
                if block.tag == W + 'p':
                    line = ''.join(runs(block))
                elif block.tag == W + 'tbl':
                    # One line per row; an empty cell keeps its column so values stay aligned.
                    rows = []
                    for row in inside(block, 'tr'):
                        # A tracked row deletion can leave ordinary text in its cells.
                        if row.find(W + 'trPr/' + W + 'del') is not None:
                            continue
                        # A row can start further right: w:gridBefore columns come before its first cell.
                        cells, spanned = [], columns(row, W + 'trPr/' + W + 'gridBefore')
                        for cell in inside(row, 'tc'):
                            if cell.find('.//' + W + 'tbl') is not None:
                                issues.add('nested_table')
                            texts = (' '.join(''.join(runs(p)).split()) for p in inside(cell, 'p'))
                            # A merged cell (w:gridSpan) keeps the columns it covers when another cell follows.
                            cells += [''] * spanned + [' / '.join(text for text in texts if text)]
                            spanned = max(columns(cell, W + 'tcPr/' + W + 'gridSpan') - 1, 0)
                        if any(cells):
                            rows.append(' | '.join(cells))
                    line = '\n'.join(rows)
                else:
                    issues.add('unsupported_body_block')
                    continue
                line = unicodedata.normalize('NFC', line)
                if line.strip():
                    size += len(line) + (2 if blocks else 0)
                    if size > MAX_TEXT:
                        raise ValueError('output_text_limit')
                    blocks.append(line)
            value = '\n\n'.join(blocks)
            if not value:
                issues.add('no_extractable_text')
            return {'state': 'partial' if issues else 'ready', 'text': value,
                    'issues': sorted(issues)}
    except ValueError as exc:
        return {'state': 'failed', 'text': '', 'issues': [str(exc)]}
    except (KeyError, UnicodeError, ET.ParseError, zipfile.BadZipFile,
            NotImplementedError, RecursionError, RuntimeError, zlib.error,
            EOFError, struct.error, OverflowError):
        return {'state': 'failed', 'text': '', 'issues': ['invalid_docx']}
