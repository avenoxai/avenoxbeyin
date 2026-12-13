"""Managed-file comparisons shared by the incoming installer and read-only doctor."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re

START, END = "<!-- beyin-v3:start -->", "<!-- beyin-v3:end -->"
# The installer writes each marker on a line of its own, so only a start marker that begins a line
# and an end marker that ends one delimit the block: prose that names a marker inside a sentence
# stays the user's text, and so does a line that both begins with the start marker and ends with
# the end marker (Beyin never writes a one-line block). (A block re-wrapped by an editor can carry
# text after the start marker or before the end marker on the same line; it is still found.)
# A block runs from such a start marker to the first such end marker after it, so an end marker
# that closes no open block is never part of one. The installer, uninstall and the drift check
# share these, and trust them only when the start markers pair up (unpaired_marker_line).
_START_MARKER = (r"(?:^|(?<=\A\ufeff))" + re.escape(START)
                 + r"(?![^\n]*" + re.escape(END) + r"[ \t]*\r?$)")
_END_MARKER = re.escape(END) + r"[ \t]*(?=\r?$)"
AGENTS_BLOCK = re.compile(_START_MARKER + r".*?" + _END_MARKER, re.S | re.M)
_MARKER_LINE = re.compile("(" + _START_MARKER + ")|" + _END_MARKER, re.M)


def _line_number(text, match):
    return text.count("\n", 0, match.start()) + 1


def unpaired_marker_line(text, appending=False):
    """Line number (1-based) of a start marker that would make AGENTS_BLOCK take lines that are not
    Beyin's; None when the block it finds can be trusted.

    A second start marker before the end marker means one of the two is someone's prose, and the
    block would run from the first one over every line between them. The line returned is that
    first one: whichever of the two is Beyin's, rewording or removing it can only leave lines
    outside a block, never put the lines above the second marker into one. With appending, the
    caller is about to put a new block after the text, so a start marker that no end marker
    follows would pair with the new block's end; without it, nothing can pair with that marker and
    it stays the user's text. An end marker that closes no open block is the user's text in every
    case (the matcher never starts a block there)."""
    opened = None
    for match in _MARKER_LINE.finditer(text):
        if match.group(1) is None:
            opened = None
        elif opened is None:
            opened = match
        else:
            return _line_number(text, opened)
    if opened is not None and appending:
        return _line_number(text, opened)
    return None


def within(path, root):
    """Whether path is root or lies under it, by spelling or by file identity.

    On macOS resolve() keeps the caller's letter case and Unicode form, so on a case- or
    normalization-insensitive volume another spelling of the vault compares as a different path.
    Each existing ancestor of path is compared with root by device and file number; a lookup that
    fails proves nothing."""
    path, root = Path(path), Path(root)
    if path == root or root in path.parents:
        return True
    try:
        target = os.stat(root)
    except (OSError, ValueError):
        return False
    if not target.st_ino:
        return False  # a file system without file numbers cannot prove identity
    for candidate in (path, *path.parents):
        try:
            if os.path.samestat(os.stat(candidate), target):
                return True
        except (OSError, ValueError):
            continue
    return False
# By default Claude Code skips AGENTS.md whenever a CLAUDE.md exists; an import keeps it loaded once (#84).
AGENTS_IMPORT = re.compile(r"(?m)(?:\A\ufeff|^)@(?:\./)?AGENTS\.md\s*$")
CLAUDE_IMPORT = b"@AGENTS.md\n"
SKILL_ROOTS = (".agents", ".claude", ".kiro")

# Files whose managed part is a region inside user content: the planner rebuilds them from the
# file on disk, so a reinstall or update records text the user added there as installed content.
USER_REGION_FILES = ("AGENTS.md", "CLAUDE.md", ".claude/settings.local.json", ".claude/settings.json",
                     ".codex/hooks.json", ".agents/hooks.json", ".codex/config.toml")


# Vault paths of the file components. Names are validated against
# beyin_v3_exclusions.EXCLUDABLE_COMPONENTS; core files and the Claude/Codex hook entries are
# not excludable. agents_block and harnesses/antigravity edit shared files and are handled
# where those files are planned.
COMPONENT_PATHS = {
    "skills": (".agents/skills/", ".claude/skills/", ".kiro/skills/"),
    "launchers": ("Beyni Guncelle", "Beyni Güncelle"),
    "adapters/hermes": (".claude/hermes-plugin/", ".claude/hermes-compat/",
                       ".claude/scripts/beyin_v3_hermes_compat.py"),
    "adapters/opencode": (".opencode/plugins/",),
    "adapters/omp": (".omp/hooks/",),
    "adapters/kiro": (".kiro/hooks/beyin-v3.json",),
    # Not an excludable name of its own (see beyin_v3_exclusions); reached only through "adapters".
    "adapters/pi": (".pi/extensions/beyin-v3.ts",),
}


def is_component_excluded(target, excluded):
    for name in excluded:
        if name.startswith("skills/"):
            skill = name.split("/", 1)[1]
            prefixes = tuple(f"{root}/skills/{skill}/" for root in SKILL_ROOTS)
        elif name == "adapters":
            prefixes = (COMPONENT_PATHS["adapters/hermes"] + COMPONENT_PATHS["adapters/opencode"] +
                        COMPONENT_PATHS["adapters/omp"] + COMPONENT_PATHS["adapters/kiro"] +
                        COMPONENT_PATHS["adapters/pi"])
        else:
            prefixes = COMPONENT_PATHS.get(name, ())
        if prefixes and target.startswith(prefixes):
            return True
    return False


def line_endings_only(baseline, current):
    """Managed files are UTF-8 text, so a CRLF rewrite by git autocrlf or an editor is not an edit."""
    if baseline is None or current is None: return False
    return baseline.replace(b"\r\n", b"\n") == current.replace(b"\r\n", b"\n")


def _leading_bom_import(text):
    return text.startswith("\ufeff") and AGENTS_IMPORT.match(text.replace("\r", "\n")) is not None


def owned_text_unchanged(name, baseline, current, user_excluded):
    """Compare normalized router text or the machine-local state pin."""
    try:
        if name in ("AGENTS.md", "CLAUDE.md"):
            current_text = current.decode("utf-8")
            if unpaired_marker_line(current_text) is not None:
                return False
            blocks = AGENTS_BLOCK.findall(current_text)
            if "agents_block" in user_excluded and not blocks:
                return True
            imports = name == "CLAUDE.md" and (
                AGENTS_IMPORT.search(current_text) is not None or _leading_bom_import(current_text)
            )
            # An importing CLAUDE.md already receives the block through AGENTS.md.
            if imports and not blocks: return True
            baseline_text = baseline.decode("utf-8")
            baseline_blocks = AGENTS_BLOCK.findall(baseline_text)
            # Protect the stock import and the import recognized directly after a leading BOM.
            if name == "CLAUDE.md" and not baseline_blocks and not imports:
                if baseline == CLAUDE_IMPORT:
                    return False
                if _leading_bom_import(baseline_text):
                    # The planner reads with universal newlines. The retained import may omit the BOM.
                    return (not blocks and "\r" in current_text
                            and AGENTS_IMPORT.search(current_text.replace("\r", "\n")) is not None)
            return baseline_blocks == blocks
        if name == ".beyin-runtime.json":
            # The installer pins a resolved absolute path. A pin that is not absolute here was
            # written by another OS through a synced vault (#249); it cannot name this machine's
            # state, so the reinstall replaces it. Standard default state layouts (.../beyin-v3/<key>)
            # and package-redirected paths are also reconciled across moves without conflicting.
            data, before = json.loads(current), json.loads(baseline)
            if not isinstance(data, dict) or not isinstance(before, dict) or not isinstance(data.get("state"), str) or not isinstance(before.get("state"), str):
                return False
            if dict(data, state=None) != dict(before, state=None):
                return False
            cur_state, bef_state = data["state"], before["state"]
            if cur_state == bef_state:
                return True
            try:
                if not Path(cur_state).expanduser().is_absolute() and Path(bef_state).expanduser().is_absolute():
                    return True
            except (RuntimeError, ValueError):
                return False
            def _is_default_layout(s):
                portable = str(s).replace("\\", "/").rstrip("/")
                return bool(re.search(r"/beyin-v3/[0-9a-fA-F]{16}$", portable))
            if _is_default_layout(cur_state) and _is_default_layout(bef_state):
                return True
            try:
                p_cur = Path(cur_state).expanduser().resolve()
                p_bef = Path(bef_state).expanduser().resolve()
                if p_cur == p_bef or (p_cur.exists() and p_bef.exists() and os.path.samefile(p_cur, p_bef)):
                    return True
            except (RuntimeError, ValueError, OSError):
                pass
            return False
    except (ValueError, UnicodeError, TypeError):
        pass
    return False


def _file_change(vault, name, item, excluded):
    path = vault / name
    # Manifest names are already resolved at install time. Never inspect an external
    # target or open a pipe in place of a managed file.
    if not path.resolve().is_relative_to(vault):
        return {"reason": "unreadable"}
    if not path.is_file():
        return {"reason": "unreadable" if path.exists() else "deleted"}
    current = path.read_bytes()
    if hashlib.sha256(current).hexdigest() == item["installed_hash"]:
        return None

    row = {"reason": "content differs"}
    if item.get("installed_content") is None:
        return row  # Older record with only a hash: an append cannot be inferred.
    baseline = base64.b64decode(item["installed_content"], validate=True).replace(b"\r\n", b"\n")
    current = current.replace(b"\r\n", b"\n")
    if current == baseline or owned_text_unchanged(name, baseline, current, excluded):
        return None
    if current.startswith(baseline):
        row["yalniz_ek"] = True
        parts = Path(name).parts
        if len(parts) == 4 and parts[0] in SKILL_ROOTS and parts[1] == "skills" and parts[3] == "SKILL.md":
            # Name the exact boundary: nothing in the vault holds the clean copy to restore from.
            kept = baseline.count(b"\n")
            if not baseline.endswith(b"\n"):
                row["hint"] = (f"Sona eklenen metni .agents/skills-local/{parts[2]}.md dosyasına taşıyın; "
                               "bu dosyada yalnız kurulu metin kalsın.")
            elif not current[len(baseline):].strip():
                row["hint"] = f"Sona yalnız boş satır eklenmiş; ilk {kept} satırdan sonrasını silin."
            else:
                row["hint"] = (f"İlk {kept} satırdan sonrasını .agents/skills-local/{parts[2]}.md dosyasına taşıyın; "
                               f"bu dosyada yalnız ilk {kept} satır kalsın.")
    return row


def changed_files(vault, files, excluded):
    """Compare against this machine's install record without staging a release."""
    changes = []
    for name, item in sorted(files.items()):
        if name in USER_REGION_FILES and name not in ("AGENTS.md", "CLAUDE.md"):
            continue
        if is_component_excluded(name, excluded):
            continue
        try:
            # The installer plans writes at the resolved canonical skill, so the
            # old per-mirror baseline can lag after a physical mirror becomes a
            # symlink. Only a direct mirror of the same managed skill is an alias.
            # Compare it with the canonical baseline; leave copies and retargeted
            # links on their own baseline and never follow an external target.
            parts = Path(name).parts
            if (len(parts) == 4 and parts[0] in (".claude", ".kiro")
                    and parts[1] == "skills" and parts[3] == "SKILL.md"):
                canonical = "/".join((".agents", *parts[1:]))
                mirror = vault / name
                if (canonical in files and mirror.parent.is_symlink()
                        and mirror.resolve() == vault / canonical):
                    item = files[canonical]
            row = _file_change(vault, name, item, excluded)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            row = {"reason": "unreadable"}
        if row:
            changes.append({"path": name, **row})
    return changes


def skill_additions(vault):
    """Inventory direct Markdown filenames only. The invoking client reads their text."""
    folder = vault / ".agents/skills-local"
    entries = []
    if not folder.is_dir() or folder.resolve() != folder:
        return entries
    for path in sorted(folder.glob("*.md")):
        if path.name.startswith(".") or path.is_symlink() or not path.is_file():
            continue
        skills = (vault / root / "skills" / path.stem / "SKILL.md" for root in SKILL_ROOTS)
        entries.append({"skill": path.stem, "yetim": not any(skill.is_file() for skill in skills)})
    return entries
