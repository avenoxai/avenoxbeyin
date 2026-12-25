"""Managed-file comparisons shared by the incoming installer and read-only doctor."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex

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


# Hook files whose handlers run beside Beyin's on the same events, with the client that reads them.
# Claude Code merges the checked-in settings.json with settings.local.json, where Beyin writes.
OTHER_HOOK_FILES = {".claude/settings.local.json": "claude", ".claude/settings.json": "claude",
                    ".codex/hooks.json": "codex", ".agents/hooks.json": "antigravity"}
# Antigravity keys whose handlers are Beyin's: the current one and the one install retires.
BEYIN_HOOK_KEYS = ("beyin-v3", "avenox-beyin")
_V3_RUNNERS = (".claude/scripts/beyin_v3_hook.py", ".claude/scripts/beyin_v3_kiro.py")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SCRIPT = re.compile(r"\.(?:py|pyw|sh|bash|zsh|fish|js|mjs|cjs|ts|ps1|psm1|rb|pl|php|lua|cmd|bat)$", re.I)
_NOT_PROGRAM = {"env", "exec", "command", "nohup", "nice", "time", "test", "&&", "||", ";", "|", "&"}
_LABEL = re.compile(r"[\w.+@-]{1,64}")
OTHER_HOOKS_NOTE = (
    "Bu olaylarda Beyin'in kancası başka bir aracın kancasıyla birlikte çalışır; Beyin o kancalara dokunmaz. "
    "Öbür kanca da bir hafıza motoruysa her istemde bağlam iki kez eklenir ve Stop iki kez durup iki ayrı "
    "kayıt (receipt) ister. Seçenekler: ikisini birlikte çalıştırmak; öbür motorun bu olaylardaki "
    "girdilerini kendiniz kaldırmak; Claude Code ya da Codex'te kasa kökündeki .beyin-parts.json dosyasında "
    "hooks/claude ya da hooks/codex için \"off\" (Beyin kaydını kaldırır) veya \"replaced\" (kanca dosyasını "
    "kendi dağıtıcınız yönetir) yazıp kurulumu ya da güncellemeyi yeniden çalıştırmak; Antigravity'de "
    "Beyin'in kancasını harnesses/antigravity bileşenini hariç tutarak kapatmak.")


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
    text = text.replace("\\", "/")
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
