"""Shared source inventory rules for sync, migration and cooperative note writes."""

import os
from pathlib import Path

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


def inside_nested_checkout(root, target):
    """Whether a vault-relative source belongs to a separate checkout or worktree."""
    root, target = Path(root), Path(target)
    if target == root or not target.is_relative_to(root):
        return False
    for folder in target.parents:
        if folder == root:
            break
        if os.path.lexists(folder / '.git'):
            return True
    return False
