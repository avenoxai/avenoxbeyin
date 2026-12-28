#!/usr/bin/env python3
"""Scan an Obsidian vault for broken wikilinks and orphan Markdown notes."""

from __future__ import annotations

from collections import Counter
import posixpath
import re
import sys
from pathlib import Path
import unicodedata
from urllib.parse import unquote


ATLA_KLASOR = {".git", ".claude", ".obsidian", "node_modules"}
# Arsiv taranmaz ama oradaki dosyalar baglanti hedefidir: Obsidian onlari bulur.
YALNIZ_HEDEF_KLASOR = {"📦 900-Archive"}
YETIM_MUAF_KLASOR = {"📋 Templates", "daily", "knowledge"}
YETIM_MUAF_YOL = {
    "README.md",
    "CLAUDE.md",
    "AGENTS.md",
    "MEMORY.md",
    "SETUP.md",
    "SETUP-WINDOWS.md",
    "SETUP-ANTIGRAVITY.md",
    "🎯 100-Command-Center/Dashboard.md",
    "🔮 850-Companion/Journal.md",
    "🔮 850-Companion/Kurallar.md",
    "🔮 850-Companion/Threads.md",
    "🔮 850-Companion/Last-Session.md",
    "🔮 850-Companion/Core.md",
}

# A nested "[" starts the next candidate, so a long run of brackets is scanned in linear time.
WIKILINK = re.compile(r"\[\[([^\[\]]+)\]\]")
OBSIDIAN_COMMENT = re.compile(r"%%.*?%%", re.DOTALL)
OPEN_FENCE = re.compile(r"^([ \t]*(?:>[ \t>]*)?(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?)(`{3,}|~{3,})(.*)$")
KIRP = 10


def _anahtar(value: str) -> str:
    value = unquote(value).replace("\\", "/").strip().lstrip("/")
    value = unicodedata.normalize("NFC", value)
    return value.casefold()


def _strip_inline_code(line: str) -> str:
    """Strip same-line code spans while respecting escaped opening backticks."""
    if "`" not in line:
        return line
    ticks = re.compile(r"`+")
    # Where the last run of each length ends: an unmatched opener must not rescan the rest of a long line.
    last = {len(run[0]): run.end() for run in ticks.finditer(line)}
    kept, cursor = [], 0
    for opener in re.finditer(r"\\[\\`]|`+", line):
        if opener.start() < cursor or opener[0].startswith("\\"):
            continue
        size = len(opener[0])
        if last.get(size, 0) <= opener.end():
            continue
        close = next(run for run in ticks.finditer(line, opener.end()) if len(run[0]) == size)
        kept.append(line[cursor:opener.start()])
        cursor = close.end()
        if kept[-1][-1:] + line[cursor:cursor + 1] in ("[[", "]]"):
            kept.append(" ")  # keep brackets separated when a code span lies between them
    return "".join(kept) + line[cursor:]


def _wikilink_metni(text: str) -> str:
    """Remove regions where Obsidian does not create graph edges."""
    kept: list[str] = []
    fence = ""
    quoted = False
    column = 0  # where the text of the list item that holds the fence starts
    widest = 3  # maximum closing-fence indent (expandtabs(4)) after any quote prefix
    blank = False
    # read_text normalizes CR and CRLF. Other separators cannot end a fence line.
    for line in text.split("\n"):
        if quoted and not line.lstrip().startswith(">"):
            fence, quoted, column, widest = "", False, 0, 3  # the callout is over, and its code with it
        if column and blank and line.strip() and not line[:column].isspace():
            if not re.match(r"[ \t]*[`~]{3,}[ \t]*$", line):
                fence, quoted, column, widest = "", False, 0, 3  # the same for a list item
        blank = not line.strip()
        match = OPEN_FENCE.match(line)
        if match:
            prefix, marker, trailing = match.groups()
            after = prefix.rsplit(">", 1)[1].removeprefix(" ") if ">" in prefix else prefix
            if fence:
                if (marker.startswith(fence) and quoted == (">" in prefix) and not trailing.strip(" \t")
                        and not after.strip(" \t") and len(after.expandtabs(4)) <= widest):
                    fence, quoted, column, widest = "", False, 0, 3
                    continue
            elif marker.startswith("~") or "`" not in trailing:
                fence = marker
                quoted = ">" in prefix
                open_indent = len(after.expandtabs(4))
                nested = open_indent > 3 or bool(after.strip(" \t"))
                widest = open_indent + 3 if nested else 3
                column = len(prefix) if prefix.strip(" \t") and not quoted else 0
        if not fence:
            kept.append(line)
    # Comments last: a mermaid "%%" line or a "%%" in inline code opens none.
    text = "\n".join(_strip_inline_code(line) for line in "\n".join(kept).splitlines())
    first, *rest = OBSIDIAN_COMMENT.sub("", text).split("<!--")
    for part in rest:
        comment, closed, after = part.partition("-->")
        first += after if closed else "<!--" + comment
    return first


def _hedef(raw: str) -> str:
    # Markdown tables escape the alias separator as \|. In both forms the
    # portion after the first pipe is display text, not the target.
    target = raw.split("|", 1)[0].rstrip("\\").strip()
    target = re.split(r"[#^]", target, maxsplit=1)[0].strip()
    return unquote(target)


def _hedef_haritasi(kok: Path):
    """({key: files}, notes): every file under each suffix of its path, a note also without .md."""
    by_path: dict[str, set[Path]] = {}
    notes = []
    for path in kok.rglob("*"):
        relative = path.relative_to(kok)
        if not ATLA_KLASOR.isdisjoint(relative.parts):
            continue
        try:
            if not path.is_file():
                continue
        except OSError:
            continue
        forms = [relative]
        if path.suffix.casefold() == ".md":
            forms.append(relative.with_suffix(""))
            if YALNIZ_HEDEF_KLASOR.isdisjoint(relative.parts):
                notes.append(relative)
        for form in forms:
            for start in range(len(form.parts)):
                key = "/".join(form.parts[start:])
                by_path.setdefault(_anahtar(key), set()).add(relative)
    return by_path, notes


def tara(kok: Path):
    """Return (scanned Markdown count, broken links, orphan notes)."""
    kok = kok.resolve()
    by_path, notes = _hedef_haritasi(kok)
    incoming, broken = set(), []
    for path in notes:
        try:
            text = (kok / path).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        for raw in WIKILINK.findall(_wikilink_metni(text)):
            target = _hedef(raw)
            if not target or target.endswith("/") or target.startswith(("http://", "https://")):
                continue
            matches = by_path.get(_anahtar(target))
            if not matches and ("/" in target or target.startswith(".")):
                relative = posixpath.normpath(f"{path.parent.as_posix()}/{target}")
                matches = by_path.get(_anahtar(relative))
            if matches:
                # A basename may map to more than one note. Obsidian resolves that by source proximity;
                # counting every candidate keeps the advisory orphan report from inventing a broken chain.
                incoming.update(matches - {path})
            else:
                broken.append((path, target))

    orphans = [path for path in notes if path not in incoming and YETIM_MUAF_KLASOR.isdisjoint(path.parts)
               and path.as_posix() not in YETIM_MUAF_YOL]
    return len(notes), broken, sorted(orphans, key=lambda path: str(path).casefold())


def main() -> None:
    full = "--tam" in sys.argv
    total, broken, orphans = tara(Path("."))
    print(
        f"taranan: {total} not | kirik baglanti: {len(broken)} | "
        f"yetim not: {len(orphans)}"
    )

    if broken:
        print("\nKIRIK BAGLANTILAR:")
        shown = broken if full else broken[:KIRP]
        for source, target in shown:
            print(f"  {source} -> [[{target}]]")
        if len(broken) > len(shown):
            print(f"  ... +{len(broken) - len(shown)} tane daha (--tam ile hepsi)")

    if not orphans:
        return
    print("\nYETIM NOTLAR (hicbir not buraya baglanmiyor):")
    if full:
        for orphan in orphans:
            print(f"  {orphan}")
        return
    counts = Counter(p.parts[0] if len(p.parts) > 1 else "(kok)" for p in orphans)
    for directory, count in sorted(counts.items(), key=lambda item: (-item[1], item[0].casefold())):
        print(f"  {count:3d}  {directory}")
    print("  (--tam ile dosya listesi)")


def _selftest() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "a.md").write_text("[[b]] ve [[yok-boyle]] ve `[[kod-ornegi]]`", encoding="utf-8")
        (root / "b.md").write_text("govde", encoding="utf-8")
        (root / "c.md").write_text("kimse bana baglanmiyor", encoding="utf-8")
        total, broken, orphans = tara(root)
        assert total == 3, total
        assert [target for _, target in broken] == ["yok-boyle"], broken
        assert [str(orphan) for orphan in orphans] == ["a.md", "c.md"], orphans
    print("selftest: gecti")


if __name__ == "__main__":
    _selftest() if "--selftest" in sys.argv else main()
