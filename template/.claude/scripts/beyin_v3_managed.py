"""Managed-file comparisons shared by the incoming installer and read-only doctor."""
import base64
from contextlib import closing, suppress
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
# Markers in prose and single-line pairs belong to the user. Trust a found block only when
# unpaired_marker_line is None.
_START_MARKER = (r"(?:^|(?<=\A\ufeff))" + re.escape(START)
                 + r"(?![^\n]*" + re.escape(END) + r"[ \t]*\r?$)")
_END_MARKER = re.escape(END) + r"[ \t]*(?=\r?$)"
AGENTS_BLOCK = _pattern(_START_MARKER + r".*?" + _END_MARKER, re.S | re.M)
_MARKER_LINE = _pattern("(" + _START_MARKER + ")|" + _END_MARKER, re.M)


def _line_number(text, match):
    return text.count("\n", 0, match.start()) + 1


def unpaired_marker_line(text, appending=False):
    """First start that overlaps another block, including the one about to be appended."""
    opened = None
    for match in _MARKER_LINE.finditer(text):
        if match[1] and opened:
            return _line_number(text, opened)
        opened = match if match[1] else None
    if appending and opened:
        return _line_number(text, opened)


def within(path, root):
    """Check spelling and file identity. macOS can retain aliases after resolve()."""
    path, root = Path(path), Path(root)
    if path.is_relative_to(root):
        return True
    try:
        target = os.stat(root)
    except (OSError, ValueError):
        return False
    if not target.st_ino:
        return False  # a file system without file numbers cannot prove identity
    for candidate in (path, *path.parents):
        with suppress(OSError, ValueError):
            if os.path.samestat(os.stat(candidate), target):
                return True
    return False


def recorded_vault(state):
    """Read the index binding without creating a database."""
    try:
        from beyin_v3_files import sqlite_uri
    except ImportError:  # an older one or none beside this file (interrupted update, rollback)
        sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode
    database = state / "memory.sqlite3"
    try:
        if database.is_symlink() or not database.is_file():
            return None  # the runtime reports a linked database itself
        with closing(sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=5)) as connection:
            row = connection.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            raise ValueError("runtime/updater busy; retry after active work finishes") from exc
        return None  # no metadata table yet: nothing is bound
    except (OSError, sqlite3.Error):
        return None
    return row[0] if row and isinstance(row[0], str) else None


def installed_vault(state, vault):
    """Prefer the index binding. Before first sync, account for hooks repointed since install."""
    bound = recorded_vault(state)
    if bound is not None:
        return bound
    try:
        record = json.loads((Path(state) / "last-update.json").read_text(encoding="utf-8-sig"))
        bound = record.get("vault") if isinstance(record, dict) else None
    except (OSError, ValueError, UnicodeError, AttributeError):
        return None
    if not isinstance(bound, str) or bound == str(vault):
        return bound if isinstance(bound, str) else None
    try:
        commands = json.loads((Path(state) / "v3-install.json").read_text(encoding="utf-8-sig")).get("commands", [])
    except (OSError, ValueError, UnicodeError, AttributeError):
        return bound
    here = str(vault).replace("\\", "/")
    for command in commands if isinstance(commands, list) else ():
        words = _command_words(command)
        if any(flag == "--vault" and value == here for flag, value in zip(words, words[1:])):
            return str(vault)
    return bound


def remove_kapi(vault, state):
    """Let Kapı refuse before any vault edits. Report only surviving paths."""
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
    """Require both normalized spelling and file identity."""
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


# By default Claude Code skips AGENTS.md whenever a CLAUDE.md exists; an import keeps it loaded once.
AGENTS_IMPORT = _pattern(r"(?m)(?:\A\ufeff|^)@(?:\./)?AGENTS\.md\s*$")
CLAUDE_IMPORT = b"@AGENTS.md\n"
SKILL_ROOTS = (".agents", ".claude", ".kiro")
_CLIENT_HOOKS = (("claude", (".claude/settings.local.json", ".claude/settings.json"), "hooks/claude"),
                 ("codex", (".codex/hooks.json",), "hooks/codex"),
                 ("antigravity", (".agents/hooks.json",), "harnesses/antigravity"))
# Claude merges both settings files. The installer writes only the first file per client.
HOOK_DECLARATIONS = tuple(names[0] for _, names, _ in _CLIENT_HOOKS)
OTHER_HOOK_FILES = {name: client for client, names, _ in _CLIENT_HOOKS for name in names}
# The managed part is a region inside user content: the planner rebuilds these from the file on disk.
USER_REGION_FILES = ("AGENTS.md", "CLAUDE.md", *OTHER_HOOK_FILES, ".codex/config.toml")

COMPONENT_PATHS = {
    "skills": tuple(f"{root}/skills/" for root in SKILL_ROOTS),
    "launchers": ("Beyni Guncelle", "Beyni Güncelle"),
    "adapters/hermes": (".claude/hermes-plugin/", ".claude/hermes-compat/",
                       ".claude/scripts/beyin_v3_hermes_compat.py"),
    "adapters/opencode": (".opencode/plugins/",),
    "adapters/omp": (".omp/hooks/",),
    "adapters/kiro": (".kiro/hooks/beyin-v3.json",),
    # Not excludable by its own name (EXCLUDABLE_COMPONENTS in beyin_v3_exclusions says why).
    "adapters/pi": (".pi/extensions/beyin-v3.ts",),
}
COMPONENT_PATHS["adapters"] = tuple(path for name, paths in COMPONENT_PATHS.items() if name.startswith("adapters/")
                                    for path in paths)


def is_component_excluded(target, excluded):
    """A name without paths of its own is one skill, `skills/<name>`, or no file at all."""
    return any(target.startswith(COMPONENT_PATHS.get(name) or tuple(f"{root}/{name}/" for root in SKILL_ROOTS))
               for name in excluded)


def line_endings_only(baseline, current):
    """A CRLF rewrite by git autocrlf or an editor is not an edit."""
    if baseline is None or current is None: return False
    return baseline.replace(b"\r\n", b"\n") == current.replace(b"\r\n", b"\n")


def _leading_bom_import(text):
    return text.startswith("\ufeff") and AGENTS_IMPORT.match(text.replace("\r", "\n")) is not None


def owned_text_unchanged(name, baseline, current, user_excluded):
    try:
        if name == ".beyin-runtime.json":
            return _same_pin(json.loads(current), json.loads(baseline))
        if name not in ("AGENTS.md", "CLAUDE.md"):
            return False
        text = current.decode("utf-8")
        if unpaired_marker_line(text) is not None:
            return False
        blocks = AGENTS_BLOCK.findall(text)
        if not blocks:
            if "agents_block" in user_excluded:
                return True
            if name == "CLAUDE.md" and (AGENTS_IMPORT.search(text) or _leading_bom_import(text)):
                return True  # the block comes through AGENTS.md
        prior = baseline.decode("utf-8")
        if blocks != AGENTS_BLOCK.findall(prior):
            return False
        if name != "CLAUDE.md" or blocks:
            return True
        if baseline == CLAUDE_IMPORT:
            return False
        # The planner accepts an import after a BOM and reads with universal newlines.
        return (not _leading_bom_import(prior) or
                "\r" in text and AGENTS_IMPORT.search(text.replace("\r", "\n")) is not None)
    except (ValueError, TypeError):
        return False


def _same_pin(current, prior):
    if not all(isinstance(item, dict) and isinstance(item.get("state"), str) for item in (current, prior)):
        return False
    a, b = current.pop("state"), prior.pop("state")
    if current != prior:
        return False
    if a == b:
        return True
    try:
        # Another OS may have synced its pin, or both may use the default layout.
        path = Path(a).expanduser()
        if not path.is_absolute() and Path(b).expanduser().is_absolute():
            return True
        if all(re.search(r"/beyin-v3/[0-9a-fA-F]{16}$", value.replace("\\", "/").rstrip("/"))
               for value in (a, b)):
            return True
        left, right = path.resolve(), Path(b).expanduser().resolve()
        return left == right or same_directory(left, right)
    except (RuntimeError, ValueError, OSError):
        return False


def _changed_block_lines(baseline, current):
    """Changed lines in the current Beyin block, e.g. "12, 15-17"."""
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
    # Do not read external targets or special files.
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
            # Only missing registrations matter in shared settings files.
            deleted_hooks = (name in HOOK_DECLARATIONS and name not in own_hooks
                             and not os.path.lexists(vault / name)
                             and not (name == ".agents/hooks.json" and "harnesses/antigravity" in excluded))
            if not deleted_hooks:
                continue
        if is_component_excluded(name, excluded):
            continue
        try:
            # A symlinked mirror can have an older baseline than its canonical skill.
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
    line = unpaired_marker_line(text, appending)
    if line is not None:
        raise ValueError(name + " line " + str(line) + ": this line begins with the Beyin block start marker, but "
                         "Beyin cannot tell which lines belong to that block. If the line is your own text, reword it so it "
                         "does not begin with the marker; otherwise restore the whole block. Then run the command "
                         "again. Nothing was changed.")


def without_block(text, name="AGENTS.md"):
    """Leave one blank line between user paragraphs separated by a managed block."""
    unpaired_block_refusal(name, text)
    def unblock(match):
        if blank(text[:match.start()]) or blank(text[match.end():]): return ""
        return "\r\n\r\n" if "\r\n" in match.group(0) else "\n\n"
    outside = re.sub(r"(?:\r?\n)*" + AGENTS_BLOCK.pattern + r"(?:\r?\n)*", unblock, text, flags=re.S | re.M)
    if not blank(outside) and text.endswith("\n") and not outside.endswith("\n"):
        outside += "\r\n" if text.endswith("\r\n") else "\n"
    return outside


FEATURES_HEADER = _pattern(r"""(?m)^[ \t]*\[[ \t]*(?:features|"features"|'features')[ \t]*\][ \t]*(?:#[^\r\n]*)?\r?$""")
TABLE_HEADER = _pattern(r"""(?m)^[ \t]*\[\[?[ \t]*[\w"'-][^\r\n\]]*\]\]?[ \t]*(?:#[^\r\n]*)?\r?$""")
HOOKS_LINE = _pattern(r"(?m)^[ \t]*hooks[ \t]*=[^\r\n]*(?:\r?\n|$)")
HOOKS_ON = _pattern(r"(?m)^[ \t]*hooks[ \t]*=[ \t]*true[ \t]*(#[^\r\n]*)?(?:\r?\n|$)")
DOTTED_HOOKS = _pattern(r"""(?m)^[ \t]*(?:features|"features"|'features')[ \t]*\.[ \t]*hooks[ \t]*=[^\r\n]*(?:\r?\n|$)""")
DOTTED_HOOKS_ON = _pattern(r"""(?m)^[ \t]*(?:features|"features"|'features')[ \t]*\.[ \t]*hooks[ \t]*=[ \t]*true[ \t]*(#[^\r\n]*)?(?:\r?\n|$)""")


FEATURES_ADDED = "\n[features]\nhooks = true\n"
ADDED_TABLE = _pattern(r"\r?\n\[features\]\r?\nhooks = true(?:\r?\n|\Z)"
                         r"(?=(?:[ \t]*(?:#[^\r\n]*)?\r?\n)*[ \t]*(?:\[|(?:#[^\r\n]*)?\Z))")


def toml_loads(text):
    try:
        import tomllib
        return tomllib.loads(text)
    except (ImportError, ValueError):
        return None


def with_lines_apart(head, tail, taken):
    """Keep a line break if removing a table would join two user lines."""
    if not head or not tail or head.endswith("\n"):
        return head + tail
    return head + ("\r\n" if "\r\n" in taken else "\n") + tail


def hooks_already_on(config):
    features = (config or {}).get("features")
    return isinstance(features, dict) and features.get("hooks") is True


def without_bom(text):
    """Return BOM, body and whether a duplicate [features] table was safely removed.

    Codex reads past a BOM and tomllib does not, so older installs added a second table and Codex did not start."""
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
    """Return the header and end offset of the root features table, if any."""
    section = FEATURES_HEADER.search(text)
    if section is None:
        return None
    end = TABLE_HEADER.search(text, section.end())
    return section, end.start() if end else len(text)


def unmanaged_toml(text, original):
    """config.toml with the installer's `hooks = true` undone in place; None when that line is gone."""
    table, before = features_table(text), features_table(original)
    line = table and HOOKS_ON.search(text, table[0].end(), table[1])
    if not line:
        # The dotted form, written where the table has no header: the original's own line comes back.
        dotted = DOTTED_HOOKS_ON.search(text)
        if dotted is None:
            return None
        prior = DOTTED_HOOKS.search(original)
        prior_line = prior.group(0) if prior else ""
        comment = text[dotted.start(1):dotted.end()] if dotted[1] else ""
        if prior_line and not prior_line.endswith("\n"):
            eol = dotted[0][len(dotted[0].rstrip("\r\n")):]
            prior_line += eol or ("\n" if comment else "")
        return with_lines_apart(text[:dotted.start()] + prior_line + comment, text[dotted.end():],
                                dotted.group(0))
    section, stop = table
    found = before and HOOKS_LINE.search(original, before[0].end(), before[1])
    prior = found[0] if found else ""
    if prior and not prior.endswith("\n"):
        prior += line[0][len(line[0].rstrip("\r\n")):]  # the line break the following text relies on
    comment = text[line.start(1):line.end()] if line[1] else ""  # the user's, on a line of its own
    body = text[section.end():line.start()] + prior + comment + text[line.end():stop]
    if before is None and not body.strip():
        return text[:section.start()] + text[stop:]
    return text[:section.end()] + body + text[stop:]


def hooks_undone(text, reverted, original):
    """If both inputs parse, require only features.hooks to revert."""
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
    """Remove only the installed region. Return original bytes when the user added nothing."""
    if line_endings_only(original, current):
        return original  # nothing of V3's in it, whatever marker lines it carried before install
    if name in ("AGENTS.md", "CLAUDE.md"):
        outside = without_block(current.decode("utf-8"), name)
        if original is not None:
            same = comparable(outside) == comparable(without_block(original.decode("utf-8", errors="replace"), name))
            return original if same else outside.encode("utf-8")
        # The import line is V3's only in the import-only file it created (#84).
        if blank(outside) or (name == "CLAUDE.md" and outside.replace("\ufeff", "").strip() == "@AGENTS.md"):
            return None
        return outside.encode("utf-8")
    prior = original.decode("utf-8") if original is not None else ""
    already_on = hooks_already_on(toml_loads(prior.removeprefix("\ufeff")))
    if already_on and line_endings_only(original, installed):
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
    """Restore the previous block while preserving user edits outside it."""
    if name == ".codex/config.toml":
        return text_without_beyin(name, current, target)
    plain = lambda raw: raw.replace(b"\r\n", b"\n")
    if not owned_text_unchanged(name, plain(installed), plain(current), ()):
        raise ValueError("managed block changed")
    if target is None:
        return text_without_beyin(name, current, None)
    newer, older = plain(installed).decode("utf-8"), plain(target).decode("utf-8")
    if comparable(without_block(newer, name)) != comparable(without_block(older, name)):
        raise ValueError("the update changed more than the block")
    old_blocks, new_blocks, now = (AGENTS_BLOCK.findall(text) for text in (older, newer, plain(current).decode("utf-8")))
    if old_blocks and (now != new_blocks or len(old_blocks) != len(now)):
        raise ValueError("managed block changed")
    if old_blocks == new_blocks:
        return current
    if not old_blocks:
        return text_without_beyin(name, current, target)
    blocks = iter(old_blocks)
    return AGENTS_BLOCK.sub(lambda match: next(blocks).replace("\n", "\r\n" if "\r\n" in match.group(0) else "\n"),
                            current.decode("utf-8")).encode("utf-8")


BEYIN_HOOK_KEYS = ("beyin-v3", "avenox-beyin")  # in Antigravity: the current one and the one install retires
_V3_RUNNERS = (".claude/scripts/beyin_v3_hook.py", ".claude/scripts/beyin_v3_kiro.py")
_ASSIGNMENT = _pattern(r"[A-Za-z_][A-Za-z0-9_]*=")
_LABEL = _pattern(r"[\w.+@-]{1,64}")
OTHER_HOOKS_NOTE = (
    "Bu olaylarda Beyin'in kancası başka bir aracın kancasıyla birlikte çalışır; Beyin o kancalara dokunmaz. "
    "Öbür kanca da bir hafıza motoruysa her istemde bağlam iki kez eklenir ve Stop iki kez durup iki ayrı "
    "kayıt (receipt) ister. Seçenekler: ikisini birlikte çalıştırmak; öbür motorun bu olaylardaki "
    "girdilerini kendiniz kaldırmak; Claude Code ya da Codex'te kasa kökündeki .beyin-parts.json dosyasının "
    "\"parts\" bölümünde hooks/claude ya da hooks/codex için \"off\" (Beyin kaydını kaldırır) veya \"replaced\" (kanca dosyasını "
    "kendi dağıtıcınız yönetir) yazıp kurulumu ya da güncellemeyi yeniden çalıştırmak; Antigravity'de "
    "Beyin'in kancasını harnesses/antigravity bileşenini hariç tutarak kapatmak.")


def _shell_words(text):
    text = str(text).replace("\\", "/")
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def hook_words(text):
    words = _shell_words(text)
    for word in list(words):
        if any(character.isspace() for character in word):
            words.extend(_shell_words(word))
    return words


def encoded_script(command):
    """The PowerShell text inside a Windows -EncodedCommand hook, "" if it cannot be read; None for any other command."""
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", str(command), re.I)
    try:
        return match and base64.b64decode(match[1], validate=True).decode("utf-16le")
    except (ValueError, UnicodeError):
        return ""


def _command_words(text):
    """Handle PowerShell EncodedCommand before normalizing slashes."""
    script = encoded_script(text)
    if script is None:
        return hook_words(text)
    quoted = re.findall(r"'((?:[^']|'')*)'", script)
    return [word.replace("''", "'").replace("\\", "/") for word in quoted] or script.replace("\\", "/").split()


def hook_commands(argv, guard=False):
    """Guard missing scripts for clients that block prompts on exit 2. Codex pins the plain command."""
    if any(any(c in str(value) for c in "\n\r\x00") for value in argv):
        raise ValueError("Newlines or NUL in command paths are unsupported")
    portable_argv = [str(value).replace("\\", "/") if os.name == "nt" else str(value) for value in argv]
    posix = shlex.join(portable_argv)
    if guard:
        posix = "test -f " + shlex.quote(portable_argv[1]) + " && exec " + posix + " ; exit 0"
    # EncodedCommand keeps cmd.exe from evaluating metacharacters in paths. PowerShell also treats
    # typographic quotes as delimiters.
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
        # Forward slashes survive Git Bash too.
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
    texts = _handler_texts(handler)
    if any(text in commands for text in texts):
        return True
    runners = _V3_RUNNERS + tuple(kept)
    return any(word == runner or word.endswith("/" + runner)
               for text in texts for word in _command_words(text) for runner in runners)


def hook_label(handler):
    """Show only a program or script name. An unknown option can take a secret argument."""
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
                    return label(_shell_words(rest[index + 1]), depth + 1) if depth < 2 and index + 1 < len(rest) else program
                elif ((python and word == "-m") or (powershell and folded == "-file")) and index + 1 < len(rest):
                    return base(rest[index + 1])
                elif word.startswith("-"):
                    return program
                else:
                    return base(word)
            return program
        return None

    result = label(_shell_words(texts[0]), 0) if texts else None
    return result if result and _LABEL.fullmatch(result) else "komut"


def _hook_entries(name, data):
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


def _recorded_commands(record):
    commands = record.get("commands") if isinstance(record, dict) else None
    return commands if isinstance(commands, list) else []


def _read_hook_files(vault, names, *, required=None):
    """Skip unreadable settings except the file whose missing hooks would be restored."""
    files = {}
    for name in names:
        path = Path(vault) / name
        try:
            if path.is_file():
                files[name] = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            if path == required:
                raise
    return files


def other_hooks(files, commands=(), kept=()):
    """Label other handlers on shared events without exposing command arguments."""
    kept = [path for path in kept if isinstance(path, str)]
    entries = [(name, event, handler, beyin_key or _beyin_handler(handler, commands, kept))
               for name, data in files.items() if name in OTHER_HOOK_FILES and isinstance(data, dict)
               for beyin_key, event, handler in _hook_entries(name, data)]
    shared = {(OTHER_HOOK_FILES[name], event) for name, event, _, beyin in entries if beyin}
    rows = []
    for name, event, handler, beyin in entries:
        if beyin or (OTHER_HOOK_FILES[name], event) not in shared:
            continue
        row = {"file": name, "event": event, "handler": hook_label(handler)}
        if row not in rows:
            rows.append(row)
    return rows


def other_hooks_in(vault, record):
    kept = record.get("kept_legacy") if isinstance(record.get("kept_legacy"), list) else []
    return other_hooks(_read_hook_files(vault, OTHER_HOOK_FILES), _recorded_commands(record), kept)


def beyin_registrations(files, commands=()):
    """Current Claude and Codex registrations. Kept legacy runners belong to the user."""
    commands = [command for command in commands if isinstance(command, str)]
    rows = []
    for name, data in files.items():
        if OTHER_HOOK_FILES.get(name) not in ("claude", "codex") or not isinstance(data, dict):
            continue
        events = dict.fromkeys(event for _key, event, handler in _hook_entries(name, data)
                               if _beyin_handler(handler, commands, ()))
        if events:
            rows.append({"file": name, "events": list(events)})
    return rows


def beyin_registrations_in(vault, names, record):
    return beyin_registrations(_read_hook_files(vault, names), _recorded_commands(record))


def _globally_registered(client, vault, unreadable=True):
    """Count direct registrations for this vault, excluding the global bridge."""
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
    """Only a confirmed local or global registration clears a deleted-file warning."""
    vault = Path(vault).resolve()
    return {names[0] for client, names, _ in _CLIENT_HOOKS
            if not os.path.lexists(vault / names[0])
            and (beyin_registrations_in(vault, names[1:], record)
                 or _globally_registered(client, vault, unreadable=False))}


def missing_registrations(vault, record, lifecycle, excluded):
    """Report only active clients with a readable configuration and no remaining registration."""
    from beyin_v3_parts import unmanaged_hooks
    vault = Path(vault).resolve()
    commands = _recorded_commands(record)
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
    """Installed groups for events missing across all settings files of the same client."""
    commands, found = _recorded_commands(record), {}
    for _client, names, _part in _CLIENT_HOOKS[:2]:
        name = names[0]
        item = record.get("files", {}).get(name)
        if name in skipped or not isinstance(item, dict) or not item.get("installed_content"):
            continue
        try:
            installed = json.loads(base64.b64decode(item["installed_content"]))
            files = _read_hook_files(vault, names, required=vault / name)
        except (OSError, ValueError):
            continue
        present = {event for row in beyin_registrations(files, commands) for event in row["events"]}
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
