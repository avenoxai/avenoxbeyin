"""Managed-file comparisons shared by the incoming installer and read-only doctor."""
import base64
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import sys
import unicodedata
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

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
AGENTS_BLOCK = _pattern(_START_MARKER + r".*?" + _END_MARKER, re.S | re.M)
_MARKER_LINE = _pattern("(" + _START_MARKER + ")|" + _END_MARKER, re.M)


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


def recorded_vault(state):
    """The vault root this state's index is bound to (#593); None without an index or binding.

    Read-only, like every check before the transaction: plan and update preflights call it too."""
    database = state / "memory.sqlite3"
    try:
        if database.is_symlink() or not database.is_file():
            return None  # the runtime reports a linked database itself
        connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            row = connection.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
        finally:
            connection.close()
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            raise ValueError("runtime/updater busy; retry after active work finishes") from exc
        return None  # no metadata table yet: nothing is bound
    except (OSError, sqlite3.Error):
        return None
    return row[0] if row and isinstance(row[0], str) else None


def installed_vault(state, vault):
    """The vault folder this state was last installed for: the index binding, or, before the first scan
    has made an index, the folder the last install or update recorded, unless the hooks were already
    pointed at `vault` since (hook-reconcile). None when nothing says."""
    bound = recorded_vault(state)
    if bound is not None:
        return bound
    try:
        record = json.loads((Path(state) / "last-update.json").read_text(encoding="utf-8-sig"))
        bound = record.get("vault") if isinstance(record, dict) else None
        if not isinstance(bound, str) or bound == str(vault):
            return bound if isinstance(bound, str) else None
        commands = json.loads((Path(state) / "v3-install.json").read_text(encoding="utf-8")).get("commands", [])
    except (OSError, ValueError, UnicodeError, AttributeError):
        return None
    here = str(vault).replace("\\", "/")
    for command in commands if isinstance(commands, list) else ():
        words = _command_words(command)
        if any(flag == "--vault" and value == here for flag, value in zip(words, words[1:])):
            return str(vault)
    return bound


def remove_kapi(vault, state):
    """Take Kapı's hooks and skill out of the clients with its own uninstall; None when it is not installed.

    For an uninstall and for a rollback that removes Beyin, after every conflict check and before the
    first vault file changes: a refusal by Kapı still leaves everything as it was. "kept" names the
    files it could not prove its own, which stay."""
    if not (Path(state) / "kapi-kur.json").is_file():
        return None
    directory = str(Path(__file__).resolve().parent)
    sys.path.insert(0, directory)
    try:
        import beyin_v3_kapi as kapi
        done = kapi.uninstall(state, vault)
    finally:
        sys.path.remove(directory)
    kept = {row.get("file") or row.get("skill") for row in done["kept"]} - {None}
    return {"hooks": done["hooks"], "skills": done["skills"], "links": done["links"],
            "kept": sorted(path for path in kept if os.path.lexists(path))}


def same_directory(first, second):
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return False


def same_spelling(bound, vault):
    """The recorded vault is this folder, spelled with another letter case or Unicode form on a
    volume that does not tell them apart (the runtime's same_vault_spelling rule)."""
    def key(text):
        return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())
    return "\0" not in bound and key(bound) == key(str(vault)) and same_directory(bound, vault)


def gone(path):
    """True only when nothing is at path. An unreadable or unreachable location is not proof."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False
    return False


# By default Claude Code skips AGENTS.md whenever a CLAUDE.md exists; an import keeps it loaded once (#84).
AGENTS_IMPORT = _pattern(r"(?m)(?:\A\ufeff|^)@(?:\./)?AGENTS\.md\s*$")
CLAUDE_IMPORT = b"@AGENTS.md\n"
SKILL_ROOTS = (".agents", ".claude", ".kiro")
# The files among USER_REGION_FILES that carry Beyin's hook registration.
HOOK_DECLARATIONS = (".claude/settings.local.json", ".codex/hooks.json", ".agents/hooks.json")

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


def _changed_block_lines(baseline, current):
    """Line numbers of the file where its Beyin block differs from the installed one, as "12, 15-17"."""
    old, new = AGENTS_BLOCK.search(baseline), AGENTS_BLOCK.search(current)
    if old is None or new is None:
        return ""
    first = _line_number(current, new)
    before, after = old.group(0).split("\n"), new.group(0).split("\n")
    if len(after) > 2000:
        return ""  # comparing that much would hold doctor up
    spans = []
    for tag, _, _, start, end in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag != "equal":
            low, high = first + start, first + max(start, end - 1)
            spans.append(str(low) if low == high else str(low) + "-" + str(high))
    return ", ".join(spans)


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
    if name in ("AGENTS.md", "CLAUDE.md"):
        lines = _changed_block_lines(baseline.decode("utf-8", "replace"), current.decode("utf-8", "replace"))
        row["hint"] = (("Beyin bloğunda değişen satırlar: " + lines + ". " if lines else "") +
                       "Kendi kurallarınızı beyin-v3:end satırının altına taşıyın. Blok kurulu metne dönmeli: "
                       "beyin.py update --restore-changed bunu yapar, bu halin bir kopyası state klasöründe kalır.")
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
    try:
        from beyin_v3_parts import unmanaged_hooks
        own_hooks = unmanaged_hooks(vault)
    except Exception:  # an interrupted update: the other managed files are still compared
        own_hooks = set(HOOK_DECLARATIONS)
    for name, item in sorted(files.items()):
        deleted_hooks = False
        if name in USER_REGION_FILES and name not in ("AGENTS.md", "CLAUDE.md"):
            # The user's own lines live here, so an edit is theirs. A missing hook file is not:
            # that client no longer starts Beyin at all.
            deleted_hooks = (name in HOOK_DECLARATIONS and name not in own_hooks
                             and not os.path.lexists(vault / name)
                             and not (name == ".agents/hooks.json" and "harnesses/antigravity" in excluded))
            if not deleted_hooks:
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
            if deleted_hooks:
                # Both switches travel with the vault to every computer that opens it.
                part = "hooks/codex" if name == ".codex/hooks.json" else "hooks/claude"
                choice = ("beyin.py preferences --exclude-component harnesses/antigravity komutunu çalıştırın."
                          if name == ".agents/hooks.json" else
                          f'.beyin-parts.json içindeki "parts" bölümünde "{part}": "off" yazsın; dosya yoksa '
                          f'içine şunu yazın: {{"parts": {{"{part}": "off"}}}}')
                row["hint"] = ("Bu istemcide Beyin kancası çalışmaz. Geri getirmek için resmi paketin kurucusunu "
                               "(scripts/install_v3.py) aynı --vault ve --state ile çalıştırın. Bu istemciyi hiçbir "
                               "bilgisayarınızda kullanmıyorsanız " + choice)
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


def comparable(value):
    return value.replace("\r\n", "\n").rstrip()


def blank(text):
    """Nothing but whitespace, an editor's byte-order mark included."""
    return not text.replace("\ufeff", "").strip()


def unpaired_block_refusal(name, text, appending=False):
    """Refuse, before anything is written, a router where the block would take lines that are not
    Beyin's (see unpaired_marker_line); the message names the line to change."""
    line = unpaired_marker_line(text, appending)
    if line is not None:
        raise ValueError(name + " line " + str(line) + ": this line begins with the Beyin block start marker, but "
                         "Beyin cannot tell which lines belong to that block. If the line is your own text, reword it so it "
                         "does not begin with the marker; otherwise restore the whole block. Then run the command "
                         "again. Nothing was changed.")


def without_block(text, name="AGENTS.md"):
    """Router text outside the managed block. A block between two user paragraphs leaves one blank line."""
    unpaired_block_refusal(name, text)
    def unblock(match):
        if blank(text[:match.start()]) or blank(text[match.end():]): return ""
        return "\r\n\r\n" if "\r\n" in match.group(0) else "\n\n"
    outside = re.sub(r"(?:\r?\n)*" + AGENTS_BLOCK.pattern + r"(?:\r?\n)*", unblock, text, flags=re.S | re.M)
    if not blank(outside) and text.endswith("\n") and not outside.endswith("\n"):
        outside += "\r\n" if text.endswith("\r\n") else "\n"
    return outside


# The root [features] header in each legal spelling (spaces in the brackets, a quoted key, a
# trailing comment), any table header, and the dotted form of the switch.
FEATURES_HEADER = re.compile(r"""(?m)^[ \t]*\[[ \t]*(?:features|"features"|'features')[ \t]*\][ \t]*(?:#[^\r\n]*)?\r?$""")
TABLE_HEADER = re.compile(r"""(?m)^[ \t]*\[\[?[ \t]*[\w"'-][^\r\n\]]*\]\]?[ \t]*(?:#[^\r\n]*)?\r?$""")
DOTTED_HOOKS = re.compile(r"""(?m)^[ \t]*(?:features|"features")[ \t]*\.[ \t]*hooks[ \t]*=[^\r\n]*(?:\r?\n|$)""")
DOTTED_HOOKS_ON = re.compile(r"""(?m)^[ \t]*(?:features|"features")[ \t]*\.[ \t]*hooks[ \t]*=[ \t]*true[ \t]*(?:\r?\n|$)""")


FEATURES_ADDED = "\n[features]\nhooks = true\n"
# The same lines in a file saved since, with nothing but comments or other tables after them.
ADDED_TABLE = re.compile(r"\r?\n\[features\]\r?\nhooks = true(?:\r?\n|\Z)"
                         r"(?=(?:[ \t]*(?:#[^\r\n]*)?\r?\n)*[ \t]*(?:\[|(?:#[^\r\n]*)?\Z))")


def toml_loads(text):
    """The parsed TOML; None when it does not parse (or before Python 3.11, which has no reader)."""
    try:
        import tomllib
        return tomllib.loads(text)
    except (ImportError, ValueError):
        return None


def with_lines_apart(head, tail, taken):
    """head + tail after the text `taken` between them went: its line break stays when head has none,
    or the next header would join the user's last line (`x = true # note[mcp_servers.demo]`)."""
    if not head or not tail or head.endswith("\n"):
        return head + tail
    return head + ("\r\n" if "\r\n" in taken else "\n") + tail


def hooks_already_on(config):
    features = (config or {}).get("features")
    return isinstance(features, dict) and features.get("hooks") is True


def without_bom(text):
    """(BOM or "", config.toml text after it, whether a second [features] table was taken out).

    Codex reads past a BOM, but tomllib and the line patterns above do not. Installs that missed a
    table behind one, under a header or in dotted keys, appended a second [features], and Codex does
    not start on that file. The table goes only when the file does not parse with it and the rest
    parses to exactly the values the file has beside it, read with that one table renamed."""
    if not text.startswith("\ufeff"):
        return "", text, False
    text = text[1:]
    if toml_loads(text) is None:
        for added in ADDED_TABLE.finditer(text):
            head, tail, renamed = text[:added.start()], text[added.end():], "beyin-second-features"
            values = toml_loads(head + added.group(0).replace("features", renamed, 1) + tail)
            rest = with_lines_apart(head, tail, added.group(0))
            if values is not None and values.pop(renamed, None) == {"hooks": True} and toml_loads(rest) == values:
                return "\ufeff", rest, True
    return "\ufeff", text, False


def features_table(text):
    """(header match, end of the table) of the root [features] table; None without a header."""
    section = FEATURES_HEADER.search(text)
    if section is None:
        return None
    end = TABLE_HEADER.search(text, section.end())
    return section, end.start() if end else len(text)


def unmanaged_toml(text, original):
    """config.toml with the installer's `hooks = true` undone in place; None when that line is gone."""
    found = features_table(text)
    line = None
    if found:
        section, stop = found
        body = text[section.end():stop]
        line = re.search(r"(?m)^hooks\s*=\s*true[ \t]*(?:\r?\n|$)", body)
    if line is None:
        # The dotted form, written where the table has no header: the original's own line comes back.
        dotted = DOTTED_HOOKS_ON.search(text)
        if dotted is None:
            return None
        prior = DOTTED_HOOKS.search(original)
        return with_lines_apart(text[:dotted.start()] + (prior.group(0) if prior else ""), text[dotted.end():],
                                dotted.group(0))
    before_found = features_table(original)
    before = before_found[0] if before_found else None
    prior = ""
    if before:
        found = re.search(r"(?m)^hooks\s*=.*(?:\r?\n|$)", original[before.end():before_found[1]])
        if found:
            # The original's own value comes back; keep the line break the following text relies on.
            prior = found.group(0) if found.group(0).endswith("\n") else found.group(0) + line.group(0)[len(line.group(0).rstrip("\r\n")):]
    body = body[:line.start()] + prior + body[line.end():]
    if before is None and not body.strip():
        return text[:section.start()] + text[stop:]
    return text[:section.end()] + body + text[stop:]


def hooks_undone(text, reverted, original):
    """Whether reverted holds the values of text with only features.hooks back to the original's. True
    when one of them did not parse before the edit either: there is nothing to compare then."""
    values, before = toml_loads(text), toml_loads(original)
    if values is None or before is None:
        return True
    def switch(data):
        table = data.get("features")
        found = table.pop("hooks", None) if isinstance(table, dict) else None
        if table == {}:
            del data["features"]
        return found
    after, wanted = toml_loads(reverted), switch(before)
    switch(values)
    return after is not None and (switch(after), after) == (wanted, values)


def text_without_beyin(name, current, original, installed=None):
    """AGENTS.md, CLAUDE.md or .codex/config.toml without Beyin's part: `original` (None: no file) when
    the user added nothing, otherwise the file as it is with only that part taken out. `installed` is
    what the install wrote, when the caller knows it."""
    if name in ("AGENTS.md", "CLAUDE.md"):
        if line_endings_only(original, current):
            return original  # nothing of V3's in it, whatever marker lines it carried before install
        outside = without_block(current.decode("utf-8"), name)
        if original is not None:
            same = comparable(outside) == comparable(without_block(original.decode("utf-8", errors="replace"), name))
            return original if same else outside.encode("utf-8")
        # The import line is V3's only in the import-only file it created (#84).
        if blank(outside) or (name == "CLAUDE.md" and outside.replace("\ufeff", "").strip() == "@AGENTS.md"):
            return None
        return outside.encode("utf-8")
    if original is not None and line_endings_only(original, current):
        return original
    prior = original.decode("utf-8") if original is not None else ""
    already_on = hooks_already_on(toml_loads(prior.removeprefix("\ufeff")))
    if already_on and installed is not None and line_endings_only(original, installed):
        return current  # install added nothing (older versions rewrote the line), so all of it is the user's
    bom, text, doubled = without_bom(current.decode("utf-8"))
    reverted = text if doubled else unmanaged_toml(text, prior.removeprefix("\ufeff"))
    if reverted is None or not doubled and not hooks_undone(text, reverted, prior.removeprefix("\ufeff")):
        if already_on:
            return current
        raise ValueError("managed line missing")
    reverted = bom + reverted
    def significant(value): return [row.rstrip() for row in value.replace("\ufeff", "").splitlines() if row.strip()]
    return original if significant(reverted) == significant(prior) else reverted.encode("utf-8")


def reverted_text(name, installed, current, target):
    """What going back from an update leaves of a router or config.toml the user edited since: Beyin's
    part is the one `target` (the bytes before the update; None: no file) holds, the user's additions
    stay. The uninstall rule, for a release that may have had its own block. ValueError when Beyin's
    part itself was changed."""
    if name == ".codex/config.toml":
        return text_without_beyin(name, current, target)
    plain = lambda raw: raw.replace(b"\r\n", b"\n")
    if not owned_text_unchanged(name, plain(installed), plain(current), ()):
        raise ValueError("managed block changed")
    if target is not None and comparable(without_block(plain(installed).decode("utf-8"), name)) != \
            comparable(without_block(plain(target).decode("utf-8", "replace"), name)):
        raise ValueError("the update changed more than the block")
    text = current.decode("utf-8")
    older = AGENTS_BLOCK.findall(plain(target).decode("utf-8")) if target is not None else []
    if not older:
        return text_without_beyin(name, current, target)
    if len(older) != 1 or AGENTS_BLOCK.search(text) is None:
        raise ValueError("managed block changed")
    block = older[0].replace("\n", "\r\n") if "\r\n" in AGENTS_BLOCK.search(text).group(0) else older[0]
    return AGENTS_BLOCK.sub(lambda _: block, text).encode("utf-8")


# Hook files whose handlers run beside Beyin's on the same events, with the client that reads them.
# Claude Code merges the checked-in settings.json with settings.local.json, where Beyin writes.
OTHER_HOOK_FILES = {".claude/settings.local.json": "claude", ".claude/settings.json": "claude",
                    ".codex/hooks.json": "codex", ".agents/hooks.json": "antigravity"}
# Antigravity keys whose handlers are Beyin's: the current one and the one install retires.
BEYIN_HOOK_KEYS = ("beyin-v3", "avenox-beyin")
_V3_RUNNERS = (".claude/scripts/beyin_v3_hook.py", ".claude/scripts/beyin_v3_kiro.py")
_ASSIGNMENT = _pattern(r"[A-Za-z_][A-Za-z0-9_]*=")
_LABEL = _pattern(r"[\w.+@-]{1,64}")
OTHER_HOOKS_NOTE = (
    "Bu olaylarda Beyin'in kancası başka bir aracın kancasıyla birlikte çalışır; Beyin o kancalara dokunmaz. "
    "Öbür kanca da bir hafıza motoruysa her istemde bağlam iki kez eklenir ve Stop iki kez durup iki ayrı "
    "kayıt (receipt) ister. Seçenekler: ikisini birlikte çalıştırmak; öbür motorun bu olaylardaki "
    "girdilerini kendiniz kaldırmak; Claude Code ya da Codex'te kasa kökündeki .beyin-parts.json dosyasında "
    "hooks/claude ya da hooks/codex için \"off\" (Beyin kaydını kaldırır) veya \"replaced\" (kanca dosyasını "
    "kendi dağıtıcınız yönetir) yazıp kurulumu ya da güncellemeyi yeniden çalıştırmak; Antigravity'de "
    "Beyin'in kancasını harnesses/antigravity bileşenini hariç tutarak kapatmak.")


def hook_words(text):
    """The words of a hook command, slashes normalized; a quoted shell snippet adds its own words."""
    text = str(text).replace("\\", "/")
    try:
        words = shlex.split(text)
    except ValueError:
        words = text.split()
    for word in list(words):
        if any(character.isspace() for character in word):
            try:
                words.extend(shlex.split(word))
            except ValueError:
                words.extend(word.split())
    return words


def _command_words(text):
    """Words of a hook command, slashes normalized; a Windows -EncodedCommand is decoded first
    and a quoted shell snippet (sh -c "...") adds its own words."""
    text = str(text)
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", text, re.I)
    if match:
        try:
            script = base64.b64decode(match.group(1), validate=True).decode("utf-16le")
        except (ValueError, UnicodeError):
            return []
        quoted = re.findall(r"'((?:[^']|'')*)'", script)
        return [word.replace("''", "'").replace("\\", "/") for word in quoted] or script.replace("\\", "/").split()
    return hook_words(text)


def hook_commands(argv, guard=False):
    """The POSIX and Windows command of a hook, run by the client's shell.

    With guard it exits 0 and runs nothing when the script is gone, like the global bridge's command:
    Python exits 2 on a missing script, and Claude Code and Kiro block every prompt on that code, so a
    moved vault would refuse its own user. Codex keeps the plain command: a changed one is switched off
    until each user reviews it again. After a move it runs no hook either, unless the user approves the
    old commands once more in the new folder."""
    if any(any(c in str(value) for c in "\n\r\x00") for value in argv):
        raise ValueError("Newlines or NUL in command paths are unsupported")
    # The shape beyin_v3_bridge.shell_command writes: once the hook script is gone (a renamed, moved or
    # deleted vault) the command exits 0 and runs nothing. The interpreter would exit 2 on the missing
    # file, which a client reads as a hook that blocks the user's message.
    # Keep a direct form for POSIX shells and Codex's explicit fallback field.
    portable_argv = [str(value).replace("\\", "/") if os.name == "nt" else str(value) for value in argv]
    posix = shlex.join(portable_argv)
    if guard:
        posix = "test -f " + shlex.quote(portable_argv[1]) + " && exec " + posix + " ; exit 0"
    # Explicit PowerShell invocation with single-quoted literals inside encoded code.
    # EncodedCommand prevents cmd.exe metacharacters in paths being evaluated.
    # PowerShell recognizes typographic single quotes as delimiters too.
    quote_map = str.maketrans({quote: quote * 2 for quote in "'‘’‚‛"})
    script = "& " + " ".join("'" + str(value).translate(quote_map) + "'" for value in argv)
    script += "; exit $LASTEXITCODE"
    if guard:
        # Not Test-Path: a cmdlet loads its module first, and this runs before every message.
        script = "if (-not [IO.File]::Exists('" + str(argv[1]).translate(quote_map) + "')) { exit 0 }; " + script
    encoded = base64.b64encode(script.encode("utf-16le")).decode()
    launcher = "powershell.exe"
    if os.name == "nt":
        import subprocess
        windows_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
        # Claude Code dispatches native Windows hooks through Git Bash. Bash
        # consumes backslashes in an unquoted C:\... launcher, while the
        # forward-slash form works in Bash, cmd and PowerShell. User-controlled
        # Unicode paths stay inside EncodedCommand and never cross that shell.
        launcher_path = str(Path(windows_root) / "System32/WindowsPowerShell/v1.0/powershell.exe").replace("\\", "/")
        launcher = subprocess.list2cmdline([launcher_path])
    windows = launcher + " -NoProfile -NonInteractive -EncodedCommand " + encoded
    return posix, windows


def _handler_texts(handler):
    texts = [handler[field] for field in ("command", "commandWindows") if isinstance(handler.get(field), str)]
    args = handler.get("args")
    if texts and isinstance(args, list):
        texts[0] = texts[0] + " " + " ".join(shlex.quote(str(arg)) for arg in args)
    return texts


def _beyin_handler(handler, commands, kept):
    """A handler Beyin wrote (its recorded command, or its V3 runner wherever it lives) or a
    legacy runner the user chose to keep next to V3 (kept_legacy)."""
    texts = _handler_texts(handler)
    if any(text in commands for text in texts):
        return True
    runners = _V3_RUNNERS + tuple(kept)
    return any(word == runner or word.endswith("/" + runner)
               for text in texts for word in _command_words(text) for runner in runners)


def hook_label(handler):
    """A short name for a hook handler that never carries its arguments or environment.

    Read only from positions that name what runs: the program, or the script (or `-m` module)
    an interpreter is told to run, or the program of a shell's `-c` snippet. An argument is never
    taken for the handler, even one that looks like a script (`othermem --token gizli.py` is
    `othermem`): a flag this function does not know may take the next word as its value, so the
    interpreter's own name is shown instead. "komut" when the name looks unsafe."""
    kind = handler.get("type", "command")
    if kind != "command":
        return kind if isinstance(kind, str) and re.fullmatch(r"[A-Za-z][\w-]{0,19}", kind) else "hook"
    texts = _handler_texts(handler)
    shells = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
    interpreters = shells | {"node", "nodejs", "bun", "deno", "ruby", "perl", "php", "lua", "tsx", "ts-node",
                             "uv", "pwsh", "powershell"}
    # Per family, the flags that never take the next word as a value; "--name=value" carries its own.
    python_flags = {"-u", "-B", "-E", "-I", "-O", "-OO", "-s", "-S", "-q", "-b", "-bb", "-d", "-i", "-v"}
    shell_flags = {"-e", "-l", "-u", "-x", "-i", "--login", "--norc", "--noprofile"}
    powershell_flags = {"-noprofile", "-noninteractive", "-nologo"}
    policies = {"bypass", "remotesigned", "unrestricted", "allsigned", "restricted", "undefined", "default"}
    wrappers = {"env", "exec", "command", "nohup", "time"}
    guards = {"test", "[", "true", ":", "cd", "exit", "set"}

    def words_of(text):
        text = str(text).replace("\\", "/")
        try:
            return shlex.split(text)
        except ValueError:
            return text.split()

    def base(word):
        return word.rstrip("/").rsplit("/", 1)[-1]

    def label(words, depth):
        segment = []
        for word in [*words, ";"]:
            if word not in ("&&", "||", ";", "|", "&"):
                segment.append(word)
                continue
            found, segment = segment, []
            position = 0
            while position < len(found) and (_ASSIGNMENT.match(found[position]) or found[position] in wrappers):
                if found[position] in wrappers and position + 1 < len(found) and found[position + 1].startswith("-"):
                    return found[position]
                position += 1
            if position >= len(found) or found[position] in guards:
                continue
            program = base(found[position])
            name = program.casefold().removesuffix(".exe")
            python = name == "py" or re.fullmatch(r"python(?:w|[23](?:\.\d+)?)?", name) is not None
            powershell = name in ("pwsh", "powershell")
            if not (python or name in interpreters):
                return program
            rest = found[position + 1:]
            index = 0
            if name in ("uv", "deno", "bun") and rest[:1] == ["run"]:
                index = 1
            while index < len(rest):
                word, folded = rest[index], rest[index].casefold()
                if ((python and word in python_flags) or (name in shells and word in shell_flags)
                        or (powershell and folded in powershell_flags) or (word.startswith("--") and "=" in word)):
                    index += 1
                elif powershell and folded == "-executionpolicy" and rest[index + 1:index + 2] and \
                        rest[index + 1].casefold() in policies:
                    index += 2
                elif name in shells and word == "-c":
                    return label(words_of(rest[index + 1]), depth + 1) if depth < 2 and index + 1 < len(rest) else program
                elif ((python and word == "-m") or (powershell and folded == "-file")) and index + 1 < len(rest):
                    return base(rest[index + 1])
                elif word.startswith("-"):
                    return program
                else:
                    return base(word)
            return program
        return None

    result = label(words_of(texts[0]), 0) if texts else None
    return result if result and _LABEL.fullmatch(result) else "komut"


def _hook_entries(name, data):
    """(beyin_key, event, handler) for every handler of a parsed hook file."""
    if name == ".agents/hooks.json":
        sets = [(key, value) for key, value in data.items() if isinstance(value, dict)]
    else:
        sets = [(None, data.get("hooks"))] if isinstance(data.get("hooks"), dict) else []
    for key, events in sets:
        for event, groups in events.items():
            for group in groups if isinstance(groups, list) else ():
                if not isinstance(group, dict):
                    continue
                for handler in group["hooks"] if isinstance(group.get("hooks"), list) else [group]:
                    if isinstance(handler, dict):
                        yield key in BEYIN_HOOK_KEYS, event, handler


def other_hooks(files, commands=(), kept=()):
    """Handlers of other tools registered on an event where Beyin's own handler runs too, in the
    same client. files maps a hook file name (OTHER_HOOK_FILES) to its parsed JSON. Each row names
    the file, the event and a shortened handler name (hook_label); never the command line, which
    can carry tokens in its arguments or environment. Information only: nothing is changed."""
    commands = [command for command in commands if isinstance(command, str)]
    kept = [path for path in kept if isinstance(path, str)]
    beyin_events, found = {}, []
    for name, data in files.items():
        client = OTHER_HOOK_FILES.get(name)
        if client is None or not isinstance(data, dict):
            continue
        for beyin_key, event, handler in _hook_entries(name, data):
            if beyin_key or _beyin_handler(handler, commands, kept):
                beyin_events.setdefault(client, set()).add(event)
            else:
                found.append((client, name, event, handler))
    rows = []
    for client, name, event, handler in found:
        row = {"file": name, "event": event, "handler": hook_label(handler)}
        if event in beyin_events.get(client, ()) and row not in rows:
            rows.append(row)
    return rows


def other_hooks_in(vault, record):
    """other_hooks for an installed vault: reads its hook files and this machine's install record."""
    files = {}
    for name in OTHER_HOOK_FILES:
        path = vault / name
        try:
            if path.is_file():
                files[name] = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError):
            continue  # an unreadable hook file is hook_paths' finding
    commands = record.get("commands") if isinstance(record.get("commands"), list) else []
    kept = record.get("kept_legacy") if isinstance(record.get("kept_legacy"), list) else []
    return other_hooks(files, commands, kept)


def beyin_registrations(files, commands=()):
    """Beyin's own handlers still registered in parsed Claude Code and Codex hook files
    ({name: data}): [{"file", "events"}]. A recorded command or the V3 runner wherever it lives
    counts; a legacy runner the user kept is theirs. Used where Beyin leaves a hook file to the
    user (`replaced`, held, or an `off` it could not verify): a registration there still runs."""
    commands = [command for command in commands if isinstance(command, str)]
    rows = []
    for name, data in files.items():
        if OTHER_HOOK_FILES.get(name) not in ("claude", "codex") or not isinstance(data, dict):
            continue
        events = []
        for _key, event, handler in _hook_entries(name, data):
            if event not in events and _beyin_handler(handler, commands, ()):
                events.append(event)
        if events:
            rows.append({"file": name, "events": events})
    return rows


def beyin_registrations_in(vault, names, record):
    """beyin_registrations for the named hook files of a vault, with this machine's record."""
    files = {}
    for name in names:
        path = Path(vault) / name
        try:
            if path.is_file():
                files[name] = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError):
            continue  # an unreadable hook file is hook_paths' finding
    commands = record.get("commands") if isinstance(record, dict) and isinstance(record.get("commands"), list) else []
    return beyin_registrations(files, commands)


# The per-client hook files Beyin shares with the user, and the part that switches each off. A file that is
# Beyin's alone (.kiro/hooks, the adapters) is changed_files' finding when it goes missing.
_CLIENT_HOOKS = (("claude", (".claude/settings.local.json", ".claude/settings.json"), "hooks/claude"),
                 ("codex", (".codex/hooks.json",), "hooks/codex"),
                 ("antigravity", (".agents/hooks.json",), "harnesses/antigravity"))


def _globally_registered(client, vault, unreadable=True):
    """True when the client's own settings in the home folder start Beyin for this vault (a hook the user
    moved there), and `unreadable` when they cannot be read. The bridge never serves the vault."""
    from beyin_v3_bridge import global_hook_path, hook_arguments
    try:
        path = global_hook_path(client)
        if not path.exists():
            return False
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        for _key, _event, handler in _hook_entries(".agents/hooks.json" if client == "antigravity" else "", data):
            for text in _handler_texts(handler):
                words = hook_arguments(text)
                if any(re.search(r"(?:^|[\\/])beyin_v3_(?!bridge)\w*\.py$", word) for word in words) and any(
                        flag == "--vault" and Path(value).resolve() == vault for flag, value in zip(words, words[1:])):
                    return True
    except (OSError, ValueError, RuntimeError, AttributeError, TypeError):
        return unreadable
    return False


def registered_elsewhere(vault, record):
    """Deleted hook files whose client another settings file still starts Beyin for: nothing is missing."""
    vault, found = Path(vault).resolve(), set()
    commands = record.get("commands") if isinstance(record.get("commands"), list) else []
    for client, names, _part in _CLIENT_HOOKS:
        if os.path.lexists(vault / names[0]):
            continue
        try:
            here = any(_beyin_handler(handler, commands, ())
                       for name in names[1:] if os.path.lexists(vault / name)
                       for _key, _event, handler in _hook_entries(
                           name, json.loads((vault / name).read_text(encoding="utf-8-sig"))))
        except (OSError, ValueError, AttributeError, TypeError):
            here = False
        if here or _globally_registered(client, vault, unreadable=False):
            found.add(names[0])
    return found


def missing_registrations(vault, record, lifecycle, excluded):
    """Clients whose hook registration this machine installed and that is gone from the vault, so
    their sessions run without Beyin: [{"client", "file", "part", "reason"}].

    Silent for a client that never sent an event here (the installer registers every client), one
    switched off, excluded, held or taken over (`replaced`), and one registered in the home folder.
    An unreadable hook file is hook_paths' finding."""
    from beyin_v3_parts import unmanaged_hooks
    vault = Path(vault).resolve()
    commands = record.get("commands") if isinstance(record.get("commands"), list) else []
    installed = record.get("files") if isinstance(record.get("files"), dict) else {}
    skipped, rows = unmanaged_hooks(vault), []
    for client, names, part in _CLIENT_HOOKS:
        seen = lifecycle.get(client)
        if names[0] in skipped or part in excluded or names[0] not in installed or not (seen or {}).get("events"):
            continue
        try:
            files = {name: json.loads((vault / name).read_text(encoding="utf-8-sig"))
                     for name in names if os.path.lexists(vault / name)}
            if any(_beyin_handler(handler, commands, ()) for name, data in files.items()
                   for _key, _event, handler in _hook_entries(name, data)):
                continue
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        if not _globally_registered(client, vault):
            rows.append({"client": client, "file": names[0], "part": part,
                         "reason": "removed" if names[0] in files else "deleted"})
    return rows


def lost_registrations_in(vault, record, skipped=()):
    """Beyin's groups the install wrote for Claude Code and Codex on events where that client has no
    Beyin handler any more: {file: {event: [group, ...]}}.

    These files hold the user's settings too, so changed_files leaves them out, and a file without
    our entries has no path that hook_paths could find stale. The person may have deleted the file
    to reset permissions, or another tool rewrote it. An event registered in another settings file
    of the same client is not lost. skipped names the files .beyin-parts.json leaves to the user."""
    commands = record.get("commands") if isinstance(record.get("commands"), list) else []
    commands = [command for command in commands if isinstance(command, str)]
    found = {}
    for name in (".claude/settings.local.json", ".codex/hooks.json"):
        item = record.get("files", {}).get(name)
        if name in skipped or not isinstance(item, dict) or not item.get("installed_content"):
            continue
        try:
            installed = json.loads(base64.b64decode(item["installed_content"]))
            if (vault / name).is_file():
                json.loads((vault / name).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError):
            continue  # an unreadable hook file is hook_paths' finding
        same_client = [other for other, client in OTHER_HOOK_FILES.items() if client == OTHER_HOOK_FILES[name]]
        present = {event for row in beyin_registrations_in(vault, same_client, record) for event in row["events"]}
        lost = {}
        for event, groups in (installed.get("hooks") or {}).items():
            for group in groups if event not in present else ():
                handlers = [handler for handler in (group.get("hooks") if isinstance(group, dict) else None) or ()
                            if isinstance(handler, dict) and _beyin_handler(handler, commands, ())]
                if handlers:
                    lost.setdefault(event, []).append(dict(group, hooks=handlers))
        if lost:
            found[name] = lost
    return found
