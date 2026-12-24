"""Shared source inventory rules for sync, migration and cooperative note writes."""

from datetime import date
import re
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile


# Files a supported client loads by name as trusted project instructions (casefolded basenames):
# Claude Code reads CLAUDE.local.md beside CLAUDE.md, Codex reads AGENTS.override.md in place of
# AGENTS.md. A note writer must never create one and sync never indexes one as a note; the
# companion's INSTRUCTION_FILES basenames are a subset of this set (tested).
CLIENT_INSTRUCTION_FILES = frozenset({'agents.md', 'agents.override.md', 'claude.md', 'claude.local.md', 'gemini.md'})
EXCLUDED_FILES = set(CLIENT_INSTRUCTION_FILES) | {'skill.md', 'hooks.md', 'config.md', 'settings.md', 'instructions.md', 'codex.md', 'setup.md', 'install.md'}
EXCLUDED_DIRS = {'node_modules', 'receipts', '__pycache__'}
# User-chosen directory names (<state>/index.json) are pruned on top of these; see beyin_v3_index.
# Nothing else is skipped by name: "vendor" or "external" is also an ordinary notes folder.


def scan_skips_dir(name, sensitive_excluded):
    """True when the sync scan never enters a directory of this name (`index.json` names come on top).

    The caller passes `beyin_v3_hygiene.sensitive_excluded`; the scan passes its own module name for it.
    """
    return name.startswith('.') or name.casefold() in EXCLUDED_DIRS or sensitive_excluded(name)


def scan_skips_file(name):
    """True when the sync scan never reads a file of this name."""
    folded = name.casefold()
    return name.startswith('.') or not folded.endswith('.md') or folded in EXCLUDED_FILES or folded.startswith('setup-')


# File-sync services keep both sides of a clash as two files (#205). Some name the copy with
# their own stamp; nothing a person types looks like it, so such a copy is left out of the
# index with a warning, and never moved: the user decides which side is right.
# The stamp may hold one level of parentheses: a Mac renamed "MacBook Pro (2)" names the copy, and
# Dropbox numbers a repeated clash "(… conflicted copy 2026-10-06 (1))".
_DEVICE_NAME = r'(?:[^()]|\([^()]*\))+'
_STAMP_WORDS = (r'\b(?:conflicted copy|case conflict|çakışan kopya|cakisan kopya'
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
    """True when a file-sync service named this file as the other side of a clash."""
    match = _STAMPED_COPY.fullmatch(name)
    if match is None:
        return False
    dropbox_date = match['dropbox_date']
    if dropbox_date is not None:
        try:
            date.fromisoformat(dropbox_date)
        except ValueError:
            return False
    return True
