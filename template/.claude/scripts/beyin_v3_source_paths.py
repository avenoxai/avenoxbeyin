"""Shared source inventory rules for sync, migration and cooperative note writes."""

import re


EXCLUDED_FILES = {'agents.md', 'claude.md', 'gemini.md', 'skill.md', 'hooks.md', 'config.md', 'settings.md', 'instructions.md', 'codex.md', 'setup.md', 'install.md'}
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
_IN_STAMP = r'(?:[^()]|\([^()]*\))*'
_STAMP_WORDS = (r'\b(?:conflicted copy|case conflict|çakışan kopya|cakisan kopya'
                r'|tekrarlanan kopya|çakışma kopyası|cakisma kopyasi)\b')
# Keep flat stamps as before. Check their ending before trying each possible stamp word.
# A nested title needs a service date and, if present, a numeric repeat suffix.
_FLAT_STAMP = r'(?=[^()]*\)\.md\Z)[^()]*' + _STAMP_WORDS + r'[^()]*'
_DATED_STAMP = _IN_STAMP + _STAMP_WORDS + r' \d{4}-\d{2}-\d{2}(?: \(\d+\))?'
_STAMPED_COPY = re.compile(
    r'.*\((?:' + _FLAT_STAMP + r'|' + _DATED_STAMP + r')\)\.md'
    r'|.*\.sync-conflict-\d{8}(?:-\d{6})?-[0-9A-Za-z]+\.md'
    r'|.*_conflict-\d{8}-\d{6}\.md', re.IGNORECASE)


def stamped_copy(name):
    """True when a file-sync service named this file as the other side of a clash."""
    return _STAMPED_COPY.fullmatch(name) is not None
