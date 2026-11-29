"""Shared source inventory rules for sync, migration and cooperative note writes."""

EXCLUDED_FILES = {'agents.md', 'claude.md', 'gemini.md', 'skill.md', 'hooks.md', 'config.md', 'settings.md', 'instructions.md', 'codex.md', 'setup.md', 'install.md'}
EXCLUDED_DIRS = {'node_modules', 'receipts', '__pycache__'}
# User-chosen directory names (<state>/index.json) are pruned on top of these; see beyin_v3_index.
# Nothing else is skipped by name: "vendor" or "external" is also an ordinary notes folder.
