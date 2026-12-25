#!/usr/bin/env python3
"""Scan an Obsidian vault for broken wikilinks and orphan Markdown notes."""

from __future__ import annotations

import posixpath
import re
import sys
from pathlib import Path
import unicodedata
from urllib.parse import unquote


# --- AYAR ---------------------------------------------------------------------
ATLA_KLASOR = {
    ".git",
    ".claude",
    ".obsidian",
    "node_modules",
}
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
# ------------------------------------------------------------------------------

# A nested "[" starts the next candidate, so a long run of brackets is scanned in linear time.
WIKILINK = re.compile(r"\[\[([^\[\]]+)\]\]")
OBSIDIAN_COMMENT = re.compile(r"%%.*?%%", re.DOTALL)
OPEN_FENCE = re.compile(r"^([ \t]*(?:>[ \t>]*)?(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?)(`{3,}|~{3,})(.*)$")
KIRP = 10


def _anahtar(value: str) -> str:
    value = unquote(value).replace("\\", "/").strip().lstrip("/")
    value = unicodedata.normalize("NFC", value)
    return value.casefold()


def _atlanir(path: Path, kok: Path) -> bool:
    try:
        parts = path.relative_to(kok).parts
    except ValueError:
        return True
    return any(part in ATLA_KLASOR for part in parts)


def _strip_inline_code(line: str) -> str:
    """Strip same-line code spans while respecting escaped opening backticks."""
    if "`" not in line:
        return line

    # An unmatched opener must not rescan the rest of a long line.
    last_run_ends = {
        match.end() - match.start(): match.end() for match in re.finditer(r"`+", line)
    }
    out: list[str] = []
    index = 0
    length = len(line)
    while index < length:
        character = line[index]
        if character == "\\" and index + 1 < length and line[index + 1] in ("\\", "`"):
            out.append(line[index : index + 2])
            index += 2
            continue
        if character == "`":
            run = 1
            while index + run < length and line[index + run] == "`":
                run += 1
            cursor = index + run
            matched_end: int | None = None
            last_possible_end = last_run_ends.get(run, cursor)
            while cursor < last_possible_end:
                if line[cursor] == "`":
                    close_run = 1
                    while cursor + close_run < length and line[cursor + close_run] == "`":
                        close_run += 1
                    if close_run == run:
                        matched_end = cursor + close_run
                        break
                    cursor += close_run
                else:
                    cursor += 1
            if matched_end is not None:
                # Keep brackets separated when a code span lies between them.
                if (
                    out
                    and matched_end < length
                    and out[-1] + line[matched_end] in ("[[", "]]")
                ):
                    out.append(" ")
                index = matched_end
                continue
            out.append(line[index : index + run])
            index += run
            continue
        out.append(character)
        index += 1
    return "".join(out)


def _wikilink_metni(text: str) -> str:
    """Remove regions where Obsidian does not create graph edges.

    Fences, inline code spans, Obsidian ``%%...%%`` comments and HTML
    ``<!--...-->`` comments are resolved in document order so a ``%%`` inside
    code never opens a comment and a fence marker inside a comment never
    swallows the rest of the file.
    """
    lines = text.split("\n")
    line_starts: list[int] = []
    offset = 0
    for line in lines:
        line_starts.append(offset)
        offset += len(line) + 1

    spans: list[tuple[int, int]] = []

    # 1. Comment candidates (%%...%% and <!--...-->), forward-only so unmatched openers stay linear.
    for opener, closer in (("%%", "%%"), ("<!--", "-->")):
        pos = text.find(opener)
        close = -1
        while pos != -1:
            after = pos + len(opener)
            if close < after:
                close = text.find(closer, after)
                if close == -1:
                    break
            spans.append((pos, close + len(closer)))
            pos = text.find(opener, after)

    # 2. Inline code spans per line (without modifying text yet).
    for line_idx, line in enumerate(lines):
        if "`" not in line:
            continue
        base = line_starts[line_idx]
        last_run_ends = {
            m.end() - m.start(): m.end() for m in re.finditer(r"`+", line)
        }
        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            if ch == "\\" and i + 1 < n and line[i + 1] in ("\\", "`"):
                i += 2
                continue
            if ch == "`":
                run = 1
                while i + run < n and line[i + run] == "`":
                    run += 1
                cursor = i + run
                matched_end: int | None = None
                last_possible = last_run_ends.get(run, cursor)
                while cursor < last_possible:
                    if line[cursor] == "`":
                        close_run = 1
                        while cursor + close_run < n and line[cursor + close_run] == "`":
                            close_run += 1
                        if close_run == run:
                            matched_end = cursor + close_run
                            break
                        cursor += close_run
                    else:
                        cursor += 1
                if matched_end is not None:
                    spans.append((base + i, base + matched_end))
                    i = matched_end
                    continue
                i += run
                continue
            i += 1

    # 3. Fenced code block candidates (respecting callout quotes and list indentation).
    fence_character: str | None = None
    fence_length = 0
    fence_start = 0
    quoted = False
    column = 0
    blank = False
    for line_idx, line in enumerate(lines):
        if quoted and not line.lstrip().startswith(">"):
            spans.append((fence_start, line_starts[line_idx]))
            fence_character, quoted = None, False
        if column and blank and line.strip() and not line[:column].isspace():
            if not re.match(r"[ \t]*[`~]{3,}[ \t]*$", line):
                spans.append((fence_start, line_starts[line_idx]))
                fence_character, column = None, 0
        blank = not line.strip()
        match = OPEN_FENCE.match(line)
        if match:
            prefix, marker, trailing = match.groups()
            character = marker[0]
            if fence_character is None:
                if character == "~" or "`" not in trailing:
                    fence_character = character
                    fence_length = len(marker)
                    fence_start = line_starts[line_idx]
                    quoted = ">" in prefix
                    column = len(prefix) if prefix.strip(" \t") and not quoted else 0
            elif (
                character == fence_character
                and len(marker) >= fence_length
                and quoted == (">" in prefix)
                and not trailing.strip(" \t")
            ):
                end = line_starts[line_idx] + len(line) + (1 if line_idx + 1 < len(lines) else 0)
                spans.append((fence_start, end))
                fence_character = None
                fence_length = 0
    if fence_character is not None:
        spans.append((fence_start, len(text)))

    if not spans:
        return text

    # Earliest opener wins; keep brackets separated when a masked span lies between them.
    spans.sort(key=lambda item: (item[0], -item[1]))
    out: list[str] = []
    kept = 0
    for start, end in spans:
        if start < kept:
            continue
        segment = text[kept:start]
        out.append(segment)
        if "\n" in text[start:end]:
            out.append("\n")
        elif (
            end < len(text)
            and ((segment and segment[-1] + text[end] in ("[[", "]]"))
                 or (not segment and out and out[-1][-1:] + text[end] in ("[[", "]]")))
        ):
            out.append(" ")
        kept = end
    out.append(text[kept:])
    return "".join(out)


def _hedef(raw: str) -> str:
    # Markdown tables escape the alias separator as \|. In both forms the
    # portion after the first pipe is display text, not the target.
    target = raw.split("|", 1)[0].rstrip("\\").strip()
    target = re.split(r"[#^]", target, maxsplit=1)[0].strip()
    return unquote(target)


def _dosyalari_bul(kok: Path) -> tuple[list[Path], list[Path]]:
    all_files: list[Path] = []
    notes: list[Path] = []
    for path in kok.rglob("*"):
        if _atlanir(path, kok):
            continue
        try:
            is_file = path.is_file()
        except OSError:
            continue
        if not is_file:
            continue
        all_files.append(path)
        if path.suffix.casefold() == ".md" and YALNIZ_HEDEF_KLASOR.isdisjoint(
            path.relative_to(kok).parts
        ):
            notes.append(path)
    return all_files, notes


def _hedef_haritasi(
    kok: Path,
    all_files: list[Path],
) -> dict[str, set[Path]]:
    by_path: dict[str, set[Path]] = {}

    def add(key: str, path: Path) -> None:
        by_path.setdefault(_anahtar(key), set()).add(path)

    for path in all_files:
        relative = path.relative_to(kok)
        for start in range(len(relative.parts)):
            add(Path(*relative.parts[start:]).as_posix(), path)
        if path.suffix.casefold() == ".md":
            without_suffix = relative.with_suffix("")
            for start in range(len(without_suffix.parts)):
                add(Path(*without_suffix.parts[start:]).as_posix(), path)
    return by_path


def _cozumle(
    kok: Path,
    kaynak: Path,
    target: str,
    by_path: dict[str, set[Path]],
) -> set[Path]:
    key = _anahtar(target)
    candidates = set(by_path.get(key, set()))
    if not candidates and ("/" in target or target.startswith(".")):
        source_parent = kaynak.relative_to(kok).parent.as_posix()
        relative_key = _anahtar(posixpath.normpath(f"{source_parent}/{target}"))
        candidates.update(by_path.get(relative_key, set()))
    return candidates


def tara(kok: Path):
    """Return (scanned Markdown count, broken links, orphan notes)."""
    kok = kok.resolve()
    all_files, notes = _dosyalari_bul(kok)
    by_path = _hedef_haritasi(kok, all_files)
    note_set = set(notes)
    gelen = {path: 0 for path in notes}
    kirik: list[tuple[Path, str]] = []

    for path in notes:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        for raw in WIKILINK.findall(_wikilink_metni(text)):
            target = _hedef(raw)
            if (
                not target
                or target.endswith("/")
                or target.startswith(("http://", "https://"))
            ):
                continue
            candidates = _cozumle(kok, path, target, by_path)
            if not candidates:
                kirik.append((path.relative_to(kok), target))
                continue
            # A basename may map to more than one note. Obsidian resolves that
            # by source proximity. Counting every candidate is conservative:
            # the advisory orphan report must not invent a false broken chain.
            for destination in candidates & note_set:
                if destination != path:
                    gelen[destination] += 1

    yetim = [
        path.relative_to(kok)
        for path, incoming in gelen.items()
        if incoming == 0
        and not any(
            part in YETIM_MUAF_KLASOR
            for part in path.relative_to(kok).parts
        )
        and path.relative_to(kok).as_posix() not in YETIM_MUAF_YOL
    ]
    return len(notes), kirik, sorted(
        yetim, key=lambda item: str(item).casefold()
    )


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
            print(
                f"  ... +{len(broken) - len(shown)} tane daha "
                "(--tam ile hepsi)"
            )

    if orphans:
        print("\nYETIM NOTLAR (hicbir not buraya baglanmiyor):")
        if full:
            for orphan in orphans:
                print(f"  {orphan}")
        else:
            counts: dict[str, int] = {}
            for orphan in orphans:
                directory = (
                    orphan.parts[0] if len(orphan.parts) > 1 else "(kok)"
                )
                counts[directory] = counts.get(directory, 0) + 1
            for directory, count in sorted(
                counts.items(), key=lambda item: (-item[1], item[0].casefold())
            ):
                print(f"  {count:3d}  {directory}")
            print("  (--tam ile dosya listesi)")


def _selftest() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "a.md").write_text(
            "[[b]] ve [[yok-boyle]] ve `[[kod-ornegi]]`",
            encoding="utf-8",
        )
        (root / "b.md").write_text("govde", encoding="utf-8")
        (root / "c.md").write_text(
            "kimse bana baglanmiyor", encoding="utf-8"
        )
        total, broken, orphans = tara(root)
        assert total == 3, total
        assert [target for _, target in broken] == ["yok-boyle"], broken
        assert [str(orphan) for orphan in orphans] == [
            "a.md",
            "c.md",
        ], orphans
    print("selftest: gecti")


if __name__ == "__main__":
    _selftest() if "--selftest" in sys.argv else main()
