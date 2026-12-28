"""Shared source inventory rules for sync, migration and cooperative note writes."""

from datetime import date
import os
import re
import unicodedata
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile


# Client instructions must never be created or indexed as notes.
CLIENT_INSTRUCTION_FILES = frozenset({'agents.md', 'agents.override.md', 'claude.md', 'claude.local.md', 'gemini.md'})
EXCLUDED_FILES = set(CLIENT_INSTRUCTION_FILES) | {'skill.md', 'hooks.md', 'config.md', 'settings.md', 'instructions.md', 'codex.md', 'setup.md', 'install.md'}
# Nothing else is skipped by name: "vendor" is also an ordinary notes folder.
EXCLUDED_DIRS = {'node_modules', 'receipts', '__pycache__'}


def scan_skips_dir(name, sensitive_excluded):
    return name.startswith('.') or name.casefold() in EXCLUDED_DIRS or sensitive_excluded(name)


def scan_skips_file(name):
    folded = name.casefold()
    return name.startswith('.') or not folded.endswith('.md') or folded in EXCLUDED_FILES or folded.startswith('setup-')


def captured_files(directory):
    """Yakala's `dosyalar/`: the copy of a captured file is as private as its card. In an inbox with another
    name, the .gitignore that Yakala writes there tells it from the person's own folder."""
    parent, name = os.path.split(directory)
    if name.casefold() != 'dosyalar':
        return False
    if os.path.basename(parent).casefold() == 'yakala':
        return True
    try:
        with open(os.path.join(directory, '.gitignore'), 'rb') as mark:
            return mark.read(16).strip() == b'*'
    except OSError:
        return False


# A copy with a sync service's own stamp stays on disk and out of the index: the user decides which side
# is right (#205). Device names and copy numbers may include parentheses.
_DEVICE_NAME = r'(?:[^()]|\([^()]*\))+'
_STAMP_WORDS = (r'\b(?:conflicted copy|case conflict|çakışan kopya(?:sı)?|cakisan kopya(?:si)?'
                r'|tekrarlanan kopya|çakışma kopyası|cakisma kopyasi)\b')
# Keep flat stamps as before. Check their ending before trying each possible stamp word.
_FLAT_STAMP = r'(?=[^()]*\)\.md\Z)[^()]*' + _STAMP_WORDS + r'[^()]*'
# Nested parentheses are supported for Dropbox's possessive, dated stamp.
_DROPBOX_STAMP = (_DEVICE_NAME + r"['’]s conflicted copy (?P<dropbox_date>[0-9]{4}-[0-9]{2}-[0-9]{2})"
                  r'(?: \([0-9]+\))?')
_STAMPED_COPY = _pattern(
    r'.*\((?:' + _FLAT_STAMP + r'|' + _DROPBOX_STAMP + r')\)\.md'
    r'|.*\.sync-conflict-\d{8}(?:-\d{6})?-[0-9A-Za-z]+\.md'
    r'|.*_conflict-\d{8}-\d{6}\.md', re.IGNORECASE)


def stamped_copy(name):
    match = _STAMPED_COPY.fullmatch(unicodedata.normalize('NFC', name))
    if match and (dropbox_date := match['dropbox_date']):
        try:
            date.fromisoformat(dropbox_date)
        except ValueError:
            return False
    return match is not None
