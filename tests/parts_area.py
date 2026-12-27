"""Which part of the registry writes a vault path (docs/v3/PARTS.md). Only the contract tests ask."""
import re
import unicodedata

import beyin_v3_parts as parts


def owners(path):
    """Ids of the parts whose area holds a vault-relative path: one, none (the user's), or a tie (a bug).

    Case-sensitive: on a case-insensitive file system a lower-case agents.md is reported as the user's."""
    text = unicodedata.normalize('NFC', str(path).replace('\\', '/')).removeprefix('./')
    matches = {}
    for part in parts.PARTS:
        for entry in part['paths']:
            if entry.endswith('/'):
                hit = text.startswith(entry)
            elif '*' in entry:
                hit = re.fullmatch('[^/]*'.join(map(re.escape, entry.split('*'))), text)
            else:
                hit = text == entry
            if hit:
                matches[part['id']] = max(len(entry), matches.get(part['id'], 0))
    longest = max(matches.values(), default=0)
    return [name for name, length in matches.items() if length == longest]


def part_for(path):
    """The id of the one part that owns path, or None for a path no part writes."""
    found = owners(path)
    if len(found) > 1:
        raise ValueError('vault path owned by several parts: ' + ', '.join(found))
    return found[0] if found else None
