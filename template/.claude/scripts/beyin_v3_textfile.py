"""The one way to read a text file that a person or another program may have saved.

Windows PowerShell 5.1 and Notepad save with a byte order mark, as UTF-16 or in the Turkish code page
(1254). A single-file script that must work when copied alone carries its own copy of `decode_text`;
tests/v3_textfile_test.py keeps the copies equal and stops new code that reads such a file another way.

Reading only. Code that writes a file back decodes it strictly as UTF-8 and refuses anything else, so a
file never changes its encoding behind the user's back.
"""
import codecs
import re


def decode_text(raw, errors='strict', partial=False):
    """The text of a file a person or another program saved: UTF-8, UTF-16 with its mark, Windows-1254.

    One byte order mark is dropped, line ends stay. In a file that is not UTF-8 only the bytes that are
    not UTF-8 are read as Windows-1254, so a file with both keeps every word. Binary data and encoded
    surrogates follow `errors`. partial: raw is the start of a longer file and may end inside a character.
    """
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff') and raw[2:4] != b'\0\0':  # with zeros it is UTF-32
        return codecs.utf_16_decode(raw, errors, not partial)[0]
    try:
        text = codecs.utf_8_decode(raw, 'strict', not partial)[0]
    except UnicodeDecodeError:
        if b'\0' in raw or re.search(rb'\xed[\xa0-\xbf][\x80-\xbf]', raw):
            text = codecs.utf_8_decode(raw, errors, not partial)[0]
        else:
            text = codecs.utf_8_decode(raw, 'surrogateescape', not partial)[0].translate(
                {0xDC00 + byte: bytes([byte]).decode('cp1254', 'replace') for byte in range(128, 256)})
    return text.removeprefix('\ufeff')


def read_text(path, errors='strict'):
    """Path.read_text for such a file: decode_text with every line end as \\n."""
    with open(path, 'rb') as stream:
        return decode_text(stream.read(), errors).replace('\r\n', '\n').replace('\r', '\n')
