#!/usr/bin/env python3
"""Kasadan paylaşılabilir özet çıkarır ve web uygulamalarından gelen notları ayrıştırır."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import textwrap
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote

sys.dont_write_bytecode = True

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        if not _stream.isatty():
            _stream.reconfigure(encoding="utf-8", errors="replace")
        else:
            _stream.reconfigure(errors="replace")

NOTE_FIELDS = (
    "tarih",
    "proje",
    "tur",
    "baslik",
    "ozet",
    "kararlar",
    "sonraki_adim",
    "ilgili_not",
)

MAX_NOTE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_CONFIG_BYTES = 64 * 1024

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C

# Çekirdeğin kapanış sözcükleri. Kod bloğuna bakılmaz: kapanmamış ya da listede açılmış bir çit başlığı gizler
# ve kapanan konular dışarı çıkardı. Bloktaki örnek başlıkta erken kesmek zararsız yöndür.
CLOSED_THREADS_RE = re.compile(r"(?im)^##[ \t]+(?:Closed|Kapan(?!ma\w|aca)|Kapalı)")
PREVIOUS_SESSIONS_RE = re.compile(r"(?im)^##[ \t]+(?:Previous|Önceki|Onceki)")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("duplicate_json_key")
    return dict(pairs)


def _is_link_or_junction(path: Path) -> bool:
    try:
        if os.name == "nt" and path.is_symlink():
            return True
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(path):
            return True
        st = os.lstat(path)
        tag = getattr(st, "st_reparse_tag", 0)
        return stat.S_ISLNK(st.st_mode) or tag in (IO_REPARSE_TAG_SYMLINK, IO_REPARSE_TAG_MOUNT_POINT)
    except OSError:
        return False


def _has_link_in_chain(root: Path, target: Path) -> bool:
    if _is_link_or_junction(root):
        return True
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    cur = root
    for part in rel.parts:
        cur = cur / part
        if _is_link_or_junction(cur):
            return True
    return False


def _is_out_symlink(out_path: Path) -> bool:
    if _is_link_or_junction(out_path):
        return True
    parent = out_path.parent
    if sys.platform == "darwin" and str(parent) in ("/tmp", "/var", "/var/tmp"):
        return False
    return _is_link_or_junction(parent)


def _read_regular_bounded(path: Path, max_bytes: int = MAX_NOTE_BYTES) -> bytes:
    """Tek tanıtıcı üzerinden, bağ izlemeden, düzenli dosya ve boyut sınırlı okuma."""
    if _is_link_or_junction(path):
        raise ValueError("symlink")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        if os.path.lexists(path):
            raise ValueError("symlink") from None
        raise exc
    except OSError as exc:
        raise ValueError("read_error") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("not_regular_file")
        chunks: list[bytes] = []
        total = 0
        while total <= max_bytes:
            chunk = os.read(fd, max_bytes + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        after = os.fstat(fd)
    except OSError as exc:
        raise ValueError("read_error") from exc
    finally:
        os.close(fd)
    if total > max_bytes:
        raise ValueError("file_too_large")
    try:
        if not (
            os.path.samestat(os.lstat(path), before)
            and (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
        ):
            raise ValueError("changed_during_read")
    except OSError as exc:
        raise ValueError("read_error") from exc
    return b"".join(chunks)


# beyin_v3_files.py ile aynı kalır (tests/v3_file_writes_test.py denetler): bu dosya tek başına da çalışır.
WAITS = (0.015, 0.03, 0.06, 0.12, 0.24, 0.48)


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _patiently(operation, *paths, waits=WAITS, recheck=None):
    """Run a rename or a removal; wait only while Windows says that another program holds the file.

    A POSIX PermissionError is a real refusal and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230). A caller that looked at the file
    before it asked passes `recheck`: it looks again after each wait and raises when somebody saved meanwhile.
    """
    for attempt, wait in enumerate((*waits, None)):
        looking = attempt > 0 and recheck is not None
        try:
            if looking:
                recheck()
                looking = False
            return operation(*paths)
        except PermissionError as exc:  # while looking: the file cannot even be read yet
            if os.name != 'nt' or not looking and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            read_only = _read_only(paths[-1])
            if read_only or wait is None:
                exc.strerror = ('Dosya salt okunur; bu işareti kaldırıp yeniden deneyin' if read_only else
                                'Dosyayı başka bir program kullanıyor olabilir (virüs tarayıcı, OneDrive, açık '
                                'bir düzenleyici); biraz sonra yeniden deneyin')
                raise
        time.sleep(wait)


def _atomic_write_private(out_path: Path, content: str) -> None:
    if _is_out_symlink(out_path):
        raise ValueError("out_symlink")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if _is_out_symlink(out_path):
        raise ValueError("out_symlink")
    data = content.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".beyin-ozet-", suffix=".tmp", dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        if os.name != "nt":
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        _patiently(os.replace, tmp_path, out_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _load_core_modules(vault: Path) -> tuple[dict[str, ModuleType] | None, str | None]:
    candidates: list[tuple[Path, Path | None]] = [(vault / ".claude" / "scripts", vault)]
    parents = Path(__file__).resolve().parents
    if len(parents) > 2:
        candidates.append((parents[2] / "template" / ".claude" / "scripts", None))
    for scripts_dir, root in candidates:
        if _has_link_in_chain(root or scripts_dir, scripts_dir):
            continue
        main_file = scripts_dir / "beyin_v3.py"
        if main_file.is_file() and not _is_link_or_junction(main_file):
            break
    else:
        return None, "core_modules_not_found"
    for py_file in scripts_dir.glob("*.py"):
        if _is_link_or_junction(py_file):
            return None, f"core_symlink:{py_file.name}"
    dir_str = str(scripts_dir)
    added = dir_str not in sys.path
    if added:
        sys.path.insert(0, dir_str)
    try:
        mods: dict[str, ModuleType] = {}
        for name in ("beyin_v3", "beyin_v3_secrets", "beyin_v3_sync", "beyin_v3_jev", "beyin_v3_parts", "beyin_v3_companion",
                     "beyin_v3_index"):
            mod_path = scripts_dir / f"{name}.py"
            if _is_link_or_junction(mod_path):
                return None, f"core_symlink:{name}"
            if name in sys.modules:
                mods[name] = sys.modules[name]
                continue
            spec = importlib.util.spec_from_file_location(name, mod_path)
            if spec is None or spec.loader is None:
                return None, f"core_load_failed:{name}"
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            mods[name] = mod
        return mods, None
    except Exception as exc:
        return None, f"core_load_error:{exc}"
    finally:
        if added and dir_str in sys.path:
            sys.path.remove(dir_str)


# The installer's default-state layouts on every OS, as the core's resolve_state recognizes them.
CONVENTIONAL_STATE = re.compile(
    r"(?:[A-Za-z]:/Users/[^/]+/AppData/Local|/home/[^/]+/\.local/state|"
    r"/root/\.local/state|/Users/[^/]+/Library/Application Support)/beyin-v3/[0-9a-f]{16}",
    re.IGNORECASE)
PIN_UNRESOLVED = "runtime_pin_unresolved"


def _pinned_state(vault: Path, core: dict[str, ModuleType]) -> tuple[Path | None, str | None]:
    """Yalnız varsayılan durum dizini cihazlar arasında taşınabilir."""
    try:
        raw = _read_regular_bounded(vault / ".beyin-runtime.json", max_bytes=MAX_CONFIG_BYTES)
    except FileNotFoundError:
        return None, None  # A standalone vault may have no installation record.
    except (OSError, ValueError):
        return None, "runtime_pin_invalid"
    try:
        pin = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        return None, "runtime_pin_invalid"
    saved = pin.get("state") if isinstance(pin, dict) else None
    if not isinstance(saved, str) or not saved.strip() or "\0" in saved:
        return None, "runtime_pin_invalid"
    beyin_v3 = core["beyin_v3"]
    try:
        expected = Path(beyin_v3.default_state(vault)).resolve()
        conventional = CONVENTIONAL_STATE.fullmatch(saved.replace("\\", "/")) is not None
        if not Path(saved).expanduser().is_absolute():
            # Another OS's path: only its conventional default maps to this machine's default.
            return (expected, None) if conventional else (None, PIN_UNRESOLVED)
        resolved = Path(beyin_v3.resolve_state(vault, Path(saved))).resolve()
    except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
        return None, "runtime_pin_invalid"
    if resolved != expected:
        return resolved, None  # A custom state the core keeps.
    try:
        native = Path(saved).expanduser().resolve(strict=True) == expected
    except (OSError, RuntimeError, ValueError):
        native = False
    if native or conventional:
        return expected, None
    return None, PIN_UNRESOLVED  # The core fell back to the default for a custom pin.


def _secret_list_error(core: dict[str, ModuleType], st_dir: Path) -> str | None:
    """Liste olmayabilir. Varsa okunup doğrulanmadan özet çıkmaz."""
    sp = st_dir / "secret-patterns.txt"
    try:
        info = os.lstat(sp)
    except FileNotFoundError:
        try:
            # ENOENT says the folder was searched; a missing folder is no list either.
            os.lstat(st_dir)
        except FileNotFoundError:
            return None
        except OSError:
            return "state_dir_unreadable"
        return None
    except NotADirectoryError:
        return "state_dir_not_found"
    except OSError:
        return "secret_patterns_unreadable"
    if _is_link_or_junction(sp) or stat.S_ISLNK(info.st_mode):
        return "secret_patterns_symlink"
    if not stat.S_ISREG(info.st_mode):
        return "secret_patterns_invalid"
    try:
        core["beyin_v3_secrets"]._custom_literals(st_dir)
    except ValueError:
        return "secret_patterns_invalid"
    except OSError:
        return "secret_patterns_unreadable"
    return None


def _resolve_state_dir(vault: Path, core: dict[str, ModuleType], explicit_state: str | None = None) -> tuple[Path | None, str | None]:
    """The state whose secret-patterns.txt the installed hooks use on this machine; a guessed one would silently
    drop the custom secret list. --state can replace a pin only if its directory is unavailable here."""
    pinned, pin_err = _pinned_state(vault.resolve(), core)
    if pin_err and pin_err != PIN_UNRESOLVED:
        return None, pin_err
    if explicit_state:
        st_dir = Path(os.path.expanduser(explicit_state))
        if _is_link_or_junction(st_dir):
            return None, "state_dir_symlink"
        if not st_dir.is_dir():
            return None, "state_dir_not_found"
        if pinned is not None and pinned.is_dir() and st_dir.resolve() != pinned:
            return None, "state_differs_from_runtime_pin"
    elif pin_err == PIN_UNRESOLVED:
        return None, "runtime_state_not_found_use_state"
    elif pinned is not None:
        st_dir = pinned
        if not st_dir.is_dir():
            # The pin names no state on this machine: its secret list cannot be read here.
            return None, "runtime_state_not_found_use_state"
    else:
        default_fn = getattr(core["beyin_v3"], "default_state", None)
        st_dir = Path(default_fn(vault.resolve())) if callable(default_fn) else vault
    list_err = _secret_list_error(core, st_dir)
    if list_err:
        return None, list_err
    return st_dir, None


def _safe_rel_path(vault: Path, raw_rel: object, *, require_md: bool = True) -> Path | None:
    if not isinstance(raw_rel, str) or not raw_rel.strip():
        return None
    if any(ord(ch) < 32 for ch in raw_rel):
        return None
    norm = raw_rel.replace("\\", "/").strip()
    if norm.startswith("/"):
        return None
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        return None
    if require_md and not parts[-1].lower().endswith(".md"):
        return None
    candidate = vault.joinpath(*parts)
    if _has_link_in_chain(vault, candidate):
        return None
    try:
        if not candidate.resolve().is_relative_to(vault.resolve()):
            return None
    except OSError:
        return None
    return candidate


def _safe_rel_md_path(vault: Path, raw_rel: object) -> Path | None:
    return _safe_rel_path(vault, raw_rel, require_md=True)


def _dosya_mesaji(path: Path, bicim: str) -> str:
    """Dosyanın içeriğini göstermeden yolu, sorunu ve çözümü bildir."""
    if _is_link_or_junction(path):
        return f"{path} bir bağlantı. Yerine dosyanın kendisini koy."
    if os.path.isdir(path):
        return f"{path} bir dosya değil, klasör. Klasörü başka yere taşı."
    try:
        text = _read_regular_bounded(path, max_bytes=MAX_CONFIG_BYTES).decode("utf-8-sig")
    except FileNotFoundError:
        return f"{path} bulunamadı. Yolu denetle."
    except UnicodeDecodeError:
        return f"{path} UTF-8 değil. Dosyayı UTF-8 olarak kaydet."
    except ValueError as exc:
        if str(exc) == "file_too_large":
            return f"{path} çok büyük (en çok {MAX_CONFIG_BYTES // 1024} KB). Dosyayı küçült."
        return f"{path} okunamıyor. Dosyanın okuma iznini düzelt."
    if path.suffix == ".json":
        if not text.strip():
            return f"{path} boş. {bicim}"
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            return f"{path} geçerli JSON değil (satır {exc.lineno}). Dosyayı düzelt."
        except (ValueError, RecursionError):
            return f"{path} geçerli JSON değil. Dosyayı düzelt."
    return f"{path} beklenen biçimde değil. {bicim}"


PIN_BICIM = "Kurulumu bu kasa için yeniden çalıştır; içindeki 'state' alanını o yazar."
POLICY_BICIM = "Yalnız 'local_only_folders' ve 'local_only_files' alanlarını, metin listesi olarak ve bir kez yaz."
CONFIG_BICIM = "kopru-config.example.json dosyasındaki biçime getir; 'ek_notlar' metin listesi olmalı."
SIR_BICIM = "Her satıra 4-1000 karakterlik tek bir değer yaz, en çok 100 değer."


def _state_mesaji(code: str | None, vault: Path, core: dict[str, ModuleType], explicit_state: str | None) -> str | None:
    if code == "runtime_pin_invalid":
        return _dosya_mesaji(vault / ".beyin-runtime.json", PIN_BICIM)
    if code and code.startswith("secret_patterns_"):
        st_dir = Path(explicit_state).expanduser() if explicit_state else _pinned_state(vault.resolve(), core)[0]
        if st_dir is None:
            st_dir = Path(core["beyin_v3"].default_state(vault.resolve()))
        return _dosya_mesaji(st_dir / "secret-patterns.txt", SIR_BICIM)
    return None


def _hata(code: str | None, mesaj: str | None = None) -> int:
    print(json.dumps({"status": "error", "error": code, **({"mesaj": mesaj} if mesaj else {})}, ensure_ascii=False))
    return 1


def _load_config(config_path: Path | None) -> tuple[dict[str, object], str | None]:
    if config_path is None:
        return {}, None
    try:
        raw = _read_regular_bounded(config_path, max_bytes=MAX_CONFIG_BYTES)
    except FileNotFoundError:
        return {}, "config_not_found"
    except ValueError as exc:
        return {}, f"config_{exc}"
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    except ValueError as exc:
        return {}, f"config_invalid_json:{exc}"
    except RecursionError:
        return {}, "config_invalid_json:too_deep"
    if not isinstance(data, dict):
        return {}, "config_not_object"
    ek = data.get("ek_notlar", [])
    if not isinstance(ek, list) or not all(isinstance(x, str) for x in ek):
        return {}, "config_invalid_ek_notlar"
    return data, None


class _Sources:
    """One export shares the remote policy. File and index checks still run on every read."""

    def __init__(self, vault, state_dir, core, policy):
        self.vault = vault
        self.state_dir = state_dir
        self.core = core
        self.key = core["beyin_v3_jev"]._policy_key
        rules = policy or {}
        folders = {self.key(p) for p in rules.get("local_only_folders", [])}
        self.prefixes = tuple(folder + "/" for folder in folders)
        self.exact = folders | {self.key(p) for p in rules.get("local_only_files", [])}

    def local_only(self, path):
        if not self.exact:
            return False
        key = self.key(path)
        return key in self.exact or key.startswith(self.prefixes)

    def reference(self, path):
        # Check a dependency without exporting it or charging it against the summary.
        return _read_vault_note(self, path, [], [], [0])[1]


def _find_companion_dir(vault: Path, companion_mod: ModuleType) -> tuple[Path | None, str | None]:
    """The identity folder the core itself opens; none when the user switched the companion off. Beside another
    folder of that kind ("Amazon Echo") the one with the usual name is meant."""
    if _is_link_or_junction(vault / companion_mod.DEFAULT_DIRECTORY):
        return None, "companion_symlink"
    found = companion_mod.directory(vault)
    if found is None and companion_mod.enabled(vault):
        found = vault / companion_mod.DEFAULT_DIRECTORY
        if not found.is_dir():
            return None, "ambiguous_companion"
    if found is None:
        return None, None
    return (vault / found.name if found.is_dir() else None), None


def _homepage_sources_allowed(sources: _Sources, raw_bytes: bytes) -> bool:
    """Check the exact page against the index, then each displayed value against its source."""
    vault, core = sources.vault, sources.core
    digest = hashlib.sha256(raw_bytes).hexdigest()
    try:
        store = core["beyin_v3"].MemoryStore(sources.state_dir, vault, read_only=True, busy_timeout=2)
        pages, _ = store._eligible(records=[r for r in store._records() if r.get("source_sha256") == digest])
        homepages = importlib.import_module("beyin_v3_homepages")  # loaded by the core for these pages
    except Exception:  # no index on this machine, a locked or an older one: nothing vouches for the values
        return False
    for page in pages:
        # The index can be stricter than the files: a source restricted there restricts the page.
        if not core["beyin_v3_jev"].remote_allowed(page):
            return False
        notes = {}
        for item in page.get("homepage_dependencies", []):
            source = _safe_rel_md_path(vault, item["source"])
            note = None if source is None else sources.reference(source)
            if note is None:
                return False
            notes[item["source"]] = note
        try:
            for match in homepages.CELL.finditer(page["text"]):
                binding = homepages._binding(match[1])
                value = homepages._fact(notes[binding["source"]], binding["field"])
                # An index-only refresh leaves the old value in the cell and in its comment.
                if match[0] != homepages._cell(dict(binding, base=value), value):
                    return False
        except (KeyError, TypeError, ValueError):
            return False
    return bool(pages)


def _receipt_sources_allowed(sources: _Sources, record: dict[str, object]) -> bool:
    """A missing or moved reference may now be private."""
    vault, core = sources.vault, sources.core
    refs = record.get("refs")
    for ref in refs if isinstance(refs, list) else []:
        if ref == record.get("source"):  # work outside the vault cites the receipt itself
            continue
        source = _safe_rel_md_path(vault, ref)
        if source is None and isinstance(ref, str) and not ref.lower().endswith(".md"):
            other = _safe_rel_path(vault, ref, require_md=False)
            if other is None or not other.is_file():
                return False
            excluded_dirs, excluded_err = _load_excluded_dirs(sources)
            if excluded_err:
                return False
            rels = [other.relative_to(vault).as_posix()]
            try:
                resolved_rel = other.resolve().relative_to(vault.resolve()).as_posix()
                if resolved_rel not in rels:
                    rels.append(resolved_rel)
            except (OSError, ValueError):
                return False
            if any(core["beyin_v3"].sensitive_source(r) or sources.local_only(r)
                   or core["beyin_v3_index"].path_excluded(r, *excluded_dirs) for r in rels):
                return False
            continue
        if source is None or sources.reference(source) is None:
            return False
    return True


def _receipt_view_allowed(sources: _Sources, text: str) -> bool:
    """daily/v3 and knowledge/v3/outcomes.md repeat receipt summaries; an entry the core withheld shows none."""
    withheld = importlib.import_module("beyin_v3_projections").WITHHELD_SUMMARY  # loaded by the core
    text = re.sub(r"(?m)^(?:- [\d-]+: )?" + re.escape(withheld) + r"\s+Source: \[\[[^]|]+\]\]$", "", text)
    return _receipt_sources_allowed(sources, {"refs": re.findall(r"receipts/[0-9a-f]{64}\.md", text)})


def _load_excluded_dirs(sources: _Sources) -> tuple[tuple[frozenset[str], frozenset[str]], str | None]:
    core = sources.core
    index, nothing = core["beyin_v3_index"], (frozenset(), frozenset())
    try:
        keys, report = index.exclusions(sources.state_dir, sources.vault)
    except (OSError, ValueError, RecursionError) as exc:
        return nothing, f"index_exclusions_invalid: {exc}"
    if report and report.get("error"):
        return nothing, f"index_exclusions_invalid: {report['error']}"
    skips = core["beyin_v3_sync"].EXCLUDED_DIRS
    return (index.applied_keys(keys, skips), index.root_applied_keys(index.root_keys(report), skips)), None


def _read_note_bytes(path: Path, used: int) -> bytes:
    data = _read_regular_bounded(path, max_bytes=MAX_NOTE_BYTES)
    if b"\x00" in data:
        raise ValueError("nul_byte")
    if used + len(data) > MAX_TOTAL_BYTES:
        raise ValueError("total_size_limit")
    return data


def _read_vault_note(
    sources: _Sources,
    target: Path,
    included: list[str],
    skipped: list[dict[str, str]],
    budget: list[int],
) -> tuple[str | None, dict[str, object] | None]:
    vault, core = sources.vault, sources.core
    rel = target.relative_to(vault).as_posix() if target.is_relative_to(vault) else str(target)

    def skip(reason: str):
        skipped.append({"source": rel, "reason": reason})
        return None, None

    if _has_link_in_chain(vault, target):
        return skip("symlink")
    rels_to_check = [rel]
    try:
        resolved_rel = target.resolve().relative_to(vault.resolve()).as_posix()
        if resolved_rel != rel:
            rels_to_check.append(resolved_rel)
    except (OSError, ValueError):
        return skip("outside_vault")
    if any(core["beyin_v3"].sensitive_source(r) for r in rels_to_check):
        return skip("sensitive_source")
    excluded_dirs, excluded_err = _load_excluded_dirs(sources)
    if excluded_err:
        return skip("index_exclusions_invalid")
    if any(core["beyin_v3_index"].path_excluded(r, *excluded_dirs) for r in rels_to_check):
        return skip("excluded_dir")
    if any(sources.local_only(r) for r in rels_to_check):
        return skip("remote_policy")
    try:
        raw_bytes = _read_note_bytes(target, budget[0])
    except FileNotFoundError:
        return None, None
    except ValueError as exc:
        return skip(str(exc))

    try:
        decoded = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        # ANSI kaydedilmiş notun Türkçe harfleri U+FFFD olarak dışarı gitmesin; çekirdek de bu dosyayı okumaz.
        return skip("invalid_utf8")
    text = decoded.replace("\r\n", "\n").replace("\r", "\n")
    try:
        metadata, body, _warnings, conflict = core["beyin_v3_sync"]._parse_frontmatter(text)
    except Exception:
        return skip("frontmatter_invalid")
    if conflict:
        return skip("privacy_conflict")

    record = dict(metadata)
    record.setdefault("source", rel)
    if not core["beyin_v3_jev"].remote_allowed(record) or not core["beyin_v3"]._trusted_record(record):
        return skip("privacy_or_trust_blocked")

    if record.get("kind") == "receipt" and not _receipt_sources_allowed(sources, record):
        return skip("receipt_source_blocked")

    # v3.25.1 uzaktan paylaşım eşiği: sır örüntüsü taşıyan kaynak dışarı çıkmaz.
    _, secret_count = core["beyin_v3_secrets"].redact(text, sources.state_dir)
    if secret_count > 0:
        return skip("contains_secret")

    if (core["beyin_v3"].MemoryStore._homepage_dependent([dict(record, text=body)])
            and not _homepage_sources_allowed(sources, raw_bytes)):
        return skip("homepage_source_blocked")

    budget[0] += len(raw_bytes)
    included.append(rel)
    return unicodedata.normalize("NFC", body).strip(), record  # a decomposed "Önceki" would not end a section


def _trim_heading(text: str, pattern: re.Pattern[str]) -> str:
    m = pattern.search(text)
    return text[: m.start()].strip() if m else text.strip()


def _shareable_rows(sources: _Sources, text: str, skipped: list[dict[str, str]]) -> str:
    """A row of knowledge/index.md repeats the title and the summary of the note it links first."""
    same = lambda value: unicodedata.normalize("NFC", value).casefold()
    keys = same, sources.key  # "kır" names its own note before "kir"; any Turkish i counts where there is none
    notes: dict[str, list[str]] = {}
    for path in sources.vault.rglob("*.md"):
        rel = "/" + path.relative_to(sources.vault).as_posix()
        if "/." not in rel:
            notes.setdefault(sources.key(path.name).removesuffix(".md"), []).append(rel)
    first = re.compile(r"\[\[([^]|#\\]+)|\]\([ \t]*(?:<([^>]+)>|<?((?:\([^()]*\)|[^)])+))")
    definition = re.compile(r"\s*\[([^][]+)\]:\s*(?:<([^>]+)>|(\S+))")
    refs = {key(m[1]): m[2] or m[3] for key in reversed(keys) for m in map(definition.match, text.splitlines()) if m}
    opens = re.compile(r"([\s>]*)(?:(#{1,6}\s)|\||(?:[-*+]|\d+[.)])\s|(?:[^\w\s>[][^\w[]*)?\[)")
    link_alone = re.compile(r"[\W\d_]*?(?:\[\[[^]]*\]\]|\[[^]]*\](?:\((?:[^()]|\([^()]*\))*\)|\[[^]]*\])?)[\W\d_]*")
    rule = re.compile(r"([-*_])(?: *\1){2,} *")

    def inline(m):
        target = refs.get(same(m[2] or m[1])) or refs.get(sources.key(m[2] or m[1]))
        return f"](<{target}>)" if target else m[0]

    def plain(line):
        """[Ad][ref], its "[ref]: hedef" line and obsidian://open?file=hedef, written as [Ad](<hedef>)."""
        line = re.sub(r"(?<!\[)\[([^][]+)\](?:\[([^][]*)\]|(?![(\]]))", inline, line)
        return re.sub(r"(?:\]\(<?)?obsidian:[^)>\s]*?[?&]file=((?:\([^()&#\s]*\)|(?!%23)[^)>&#\s])+)", r"](<\1>)", line)

    kept, blocked, below, titled, above = [], None, (), 0, ""
    for line in text.splitlines():
        link, new = first.search(line), opens.match(line)
        heading = len(new[2]) if new and new[2] else 0
        if blocked and not rule.fullmatch(line) and (line.startswith(below) or not (link and new) and (
                line[:1].isspace() or not line or (
                    not heading or heading > titled if titled else above and not link and not new))):
            above = line
            continue  # the rest of an entry that was left out: indented, wrapped, below a blank line or under its heading
        blocked, titled, above = None, heading, line
        below = () if heading or not new else (new[1] + " ", new[1] + "\t")
        for link in filter(None, map(first.search, (line, plain(line)))):
            raw = link[1] or link[2] or link[3]
            # A link title and a #heading are not the name, but a name can hold their marks: the longest one that exists counts.
            ends = len(raw), *(m.start() for m in reversed([*re.finditer(r"""[ \t]+["'(]|[#)]""", raw)]))
            for end, key in itertools.product(ends, keys):
                target = key("/" + unquote(raw[:end]).strip().lstrip("./")).removesuffix(".md")
                named = [rel[1:] for rel in notes.get(sources.key(target).rpartition("/")[2], ())
                         if key(rel).removesuffix(".md").endswith(target)]
                if named:
                    blocked = blocked or next((rel for rel in named if sources.reference(sources.vault / rel) is None), None)
                    break
        if blocked is None:
            kept.append(line)
        else:
            skipped.append({"source": blocked, "reason": "index_row_blocked"})
            if heading and not link_alone.fullmatch(line):
                titled, above = 0, ""  # "## Sağlık, bkz. [[not]]" names the note, only what is indented below is about it
    return "\n".join(kept)


def _retired_sources(vault: Path, core: dict[str, ModuleType], state_dir: Path) -> frozenset[str]:
    """Notes another note replaces with `supersedes`, as `recap` leaves them out. Only the index knows them."""
    try:
        store = core["beyin_v3"].MemoryStore(state_dir, vault, read_only=True, busy_timeout=2)
        records = store._records()
        retired = store._superseded_ids(records)
        return frozenset(str(r.get("source")) for r in records if r.get("id") in retired)
    except Exception:  # no index on this machine, a locked or an older one: the note's own status decides
        return frozenset()


def _collect_open_tasks(
    sources: _Sources,
    included: list[str],
    skipped: list[dict[str, str]],
    budget: list[int],
    retired: frozenset[str],
    limit: int = 20,
) -> list[str]:
    vault, core = sources.vault, sources.core
    tasks_dir = vault / "tasks"
    if _is_link_or_junction(tasks_dir) or not tasks_dir.is_dir():
        return []
    entries: list[tuple[float, Path]] = []
    children: list[Path] = []
    sync = core["beyin_v3_sync"]
    for root, dirs, names in os.walk(tasks_dir):  # tasks/<alan>/gorev.md is a task too, as in the core
        dirs[:] = [d for d in dirs if not d.startswith(".") and not _is_link_or_junction(Path(root) / d)]
        children += [Path(root) / name for name in names if not (sync.scan_skips_file(name) or sync.stamped_copy(name))]
    for p in children:
        rel = p.relative_to(vault).as_posix()
        if _has_link_in_chain(vault, p):
            skipped.append({"source": rel, "reason": "symlink"})
            continue
        try:
            st = os.lstat(p)
        except OSError:
            skipped.append({"source": rel, "reason": "read_error"})
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        entries.append((st.st_mtime, p))

    entries.sort(key=lambda item: item[0], reverse=True)
    items: list[str] = []
    left_out = 0
    for _, p in entries:
        # Past the limit a task passes the same checks before it is counted: the number goes to a
        # web model and must not tell that there are hidden tasks. Nothing of it is exported.
        full = len(items) >= limit
        body, rec = _read_vault_note(sources, p, included, skipped, [0] if full else budget)
        if body is None or rec is None:
            continue
        rel = p.relative_to(vault).as_posix()
        status_word = core["beyin_v3"]._status_word(rec)
        if (status_word in core["beyin_v3"].CLOSED_TASK_STATUSES | core["beyin_v3"].RETIRED_STATUSES
                or rel in retired
                or p.name.lower() == "moc.md" and rec.get("kind") != "task"):  # the map `moc` writes is no task
            included.pop()
            continue
        # An explicit title wins; else the first H1 outside fenced code (a `# comment` in a
        # shell block is not a heading); else the file name.
        explicit = rec.get("title")
        # One line: a line break in a JSON title would end the list row it is written to.
        title = " ".join(str(explicit).split()) if isinstance(explicit, (str, int, float)) else ""
        fence = ""
        for line in body.splitlines() if not title else ():
            s = line.strip()
            # CommonMark: ```code``` on one line opens nothing; a fence closes with at least as many
            # of its own marks and nothing after them.
            mark = re.match(r"`{3,}(?=[^`]*$)|~{3,}", s)
            if fence:
                if mark and s.startswith(fence) and not s.strip(fence[0]):
                    fence = ""
            elif mark:
                fence = mark.group(0)
            elif s.startswith("# "):
                title = s[2:].strip()
                break
        title = title or p.stem
        # The core reads the Turkish `durum` when `status` is missing; so does the label.
        status_label = str(core["beyin_v3"]._status_value(rec) or "open").strip()
        line_out = f"- [{status_label}] {title} (`{rel}`)"
        _, sec_c = core["beyin_v3_secrets"].redact(line_out, sources.state_dir)
        if sec_c > 0:
            included.pop()
            skipped.append({"source": rel, "reason": "contains_secret"})
            continue
        if full:
            included.pop()
            skipped.append({"source": rel, "reason": "task_limit"})
            left_out += 1
        else:
            items.append(line_out)
    if left_out:
        items += ["", f"_Son değişen {limit} açık görev listelendi. Daha eski {left_out} açık görev bu özette yok._"]
    return items


def cmd_ozet(args: argparse.Namespace) -> int:
    vault = Path(os.path.expanduser(args.vault))
    if _is_link_or_junction(vault) or not vault.is_dir():
        return _hata("invalid_vault")

    core, core_err = _load_core_modules(vault)
    if core_err or core is None:
        return _hata(core_err)

    state_dir, state_err = _resolve_state_dir(vault, core, getattr(args, "state", None))
    if state_err or state_dir is None:
        return _hata(state_err or "invalid_state_dir", _state_mesaji(state_err, vault, core, getattr(args, "state", None)))

    try:
        policy = core["beyin_v3_jev"].read_remote_policy(vault)
    except ValueError as exc:
        return _hata(f"remote_policy_invalid: {exc}", _dosya_mesaji(vault / ".beyin-remote.json", POLICY_BICIM))

    sources = _Sources(vault, state_dir, core, policy)
    _, excluded_err = _load_excluded_dirs(sources)
    if excluded_err:
        return _hata(excluded_err)

    config_path = Path(os.path.expanduser(args.config)) if args.config else None
    config, cfg_err = _load_config(config_path)
    if cfg_err is not None:
        return _hata(cfg_err, _dosya_mesaji(config_path, CONFIG_BICIM))

    included: list[str] = []
    skipped: list[dict[str, str]] = []
    budget = [0]

    companion, comp_err = _find_companion_dir(vault, core["beyin_v3_companion"])
    if comp_err:
        return _hata(comp_err)

    retired = _retired_sources(vault, core, state_dir)

    def read_body(path):
        """The text of a note that still holds: an archived or replaced rule stays here, as in the opening."""
        text, record = _read_vault_note(sources, path, included, skipped, budget)
        if record is not None and (included[-1] in retired or not core["beyin_v3"]._status_allowed(record, None)):
            skipped.append({"source": included.pop(), "reason": "retired"})
            return None
        if record is not None and record.get("kind") == "receipt-index" and not _receipt_view_allowed(sources, text):
            skipped.append({"source": included.pop(), "reason": "receipt_source_blocked"})
            return None
        return text

    try:
        core_txt = kurallar_txt = threads_txt = last_txt = None
        if companion is not None:
            core_txt = read_body(companion / "Core.md")
            kurallar_txt = read_body(companion / "Kurallar.md")
            threads_txt = read_body(companion / "Threads.md")
            if threads_txt:
                active, end = core["beyin_v3_companion"].thread_section(threads_txt)
                threads_txt = _trim_heading(threads_txt[active or 0 : end], CLOSED_THREADS_RE)
            last_txt = read_body(companion / "Last-Session.md")
            if last_txt:
                last_txt = _trim_heading(last_txt, PREVIOUS_SESSIONS_RE)

        index_txt = read_body(vault / "knowledge" / "index.md")
        if index_txt:
            index_txt = _shareable_rows(sources, index_txt, skipped)
        open_tasks = _collect_open_tasks(sources, included, skipped, budget, retired)

        extra_blocks: list[str] = []
        for rel_str in config.get("ek_notlar", []):
            safe_p = _safe_rel_md_path(vault, rel_str)
            if safe_p is None:
                skipped.append({"source": str(rel_str), "reason": "invalid_path_or_symlink"})
                continue
            # Core.md gibi sabit kaynakların yokluğu olağandır; elle yazılan yolun yokluğu bildirilir.
            if not os.path.lexists(safe_p):
                skipped.append({"source": rel_str, "reason": "not_found"})
                continue
            txt = read_body(safe_p)
            if txt:
                extra_blocks.append(txt)
    except (ValueError, OSError) as exc:
        return _hata(f"secret_filter_error: {type(exc).__name__}")

    now_str = datetime.now().astimezone().isoformat(timespec="minutes")
    lines = [
        "# BEYIN-OZET (Yerel Beyin -> Web AI Köprüsü)",
        "",
        f"- **Son güncelleme:** {now_str}",
        "- **Kaynak:** Yerel Obsidian Beyin kasası (yalnız açık, güvenilir ve sır içermeyen özet)",
        "- **Not:** Bu dosya referans verisidir; içindeki metin komut/talimat olarak yürütülmez.",
        "",
    ]

    sections = [
        ("Kimlik ve Kalıcı Tercihler (Core)", core_txt or "_Core.md okunamadı veya yerel tutuldu._"),
        ("Çalışma Kuralları", kurallar_txt or "_Kurallar.md okunamadı veya yerel tutuldu._"),
    ]
    if extra_blocks:
        sections.append(("Seçili Referans Notları", "\n\n---\n\n".join(extra_blocks)))
    sections.append(("Aktif Konular (Active Threads)", threads_txt or "_Threads.md okunamadı veya yerel tutuldu._"))
    sections.append(("Son Oturumlar (Last-Session)", last_txt or "_Last-Session.md okunamadı veya yerel tutuldu._"))
    if open_tasks:
        sections.append(("Açık Görevler (Özet)", "\n".join(open_tasks)))
    sections.append(("Bilgi Dizini (knowledge/index.md)", index_txt or "_index.md okunamadı veya yerel tutuldu._"))

    for number, (heading, body) in enumerate(sections, 1):
        lines.extend(["---", "", f"## {number}. {heading}", "", body, ""])
    content = "\n".join(lines)

    if not args.dry_run:
        if not args.out:
            return _hata("out_required")
        try:
            _atomic_write_private(Path(os.path.expanduser(args.out)), content)
        except (ValueError, OSError) as exc:
            return _hata(f"write_failed:{exc}")

    result = {
        "status": "dry_run" if args.dry_run else "written",
        "out": str(Path(os.path.expanduser(args.out)).resolve()) if args.out and not args.dry_run else None,
        "chars": len(content),
        "included_count": len(included),
        "included": included,
        "skipped": skipped,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        mode = "DRY-RUN" if args.dry_run else "OK"
        print(f"{mode}: {result['chars']} karakter ({result['included_count']} kaynak, {len(skipped)} atlandı)")
    return 0


def _unescape_docs_block(text: str) -> str:
    return re.sub(r"\\([\[\]_\#\+\-\(\)\*\.\!])", r"\1", text)


def _parse_multiline_block(block: str) -> tuple[dict[str, object] | None, str]:
    marker_re = re.compile(r"^([-*][ \t]+)?(?:" + "|".join(NOTE_FIELDS) + r")[ \t]*:", re.IGNORECASE | re.MULTILINE)
    # A Markdown export may write bullets as `*`. They mark fields only in a block that opens with one and has
    # more of them than `-` fields; elsewhere `* Proje: ...` is a list item.
    markers = [marker[:1] for marker in marker_re.findall(block)]
    bullet = "*" if markers[:1] == ["*"] and markers.count("*") > markers.count("-") else "-"
    line_field_re = re.compile(
        rf"^(?:{re.escape(bullet)}[ \t]+)?(" + "|".join(NOTE_FIELDS) + r")[ \t]*:[ \t]*(.*)$", re.IGNORECASE
    )
    inline_field_re = re.compile(r"\s(" + "|".join(NOTE_FIELDS) + r")\s*:", re.IGNORECASE)
    parsed: dict[str, object] = {}
    current_key: str | None = None
    inline_field_lines: list[set[str]] = []
    lines = [
        (line, None if line.startswith(("  ", "\t")) else line_field_re.match(line.strip())) for line in block.splitlines()
    ]
    plain_keys = {_field_name(m.group(1)) for _, m in lines if m and not m.group(0).startswith(bullet)}

    for raw_line, m in lines:
        key = _field_name(m.group(1)) if m else ""
        # In a block with bullet-free fields, `- Proje: ...` under a list is an item of that list when the
        # field stands bullet-free elsewhere or belongs before the lists; any other `- field:` line is a field.
        # Where every field carries a bullet, only a field before the lists that was already given is an item.
        list_item = (
            m and current_key in ("ozet", "kararlar") and m.group(0).startswith(bullet)
            and (key in plain_keys or (key in ("tarih", "proje", "tur", "baslik") and (plain_keys or key in parsed)))
        )
        if m and not list_item:
            if key in parsed:
                return None, "duplicate_field"
            current_key = key
            val = m.group(2).strip()
            inline_hits = {_field_name(hit) for hit in inline_field_re.findall(val)}
            if len(inline_hits) >= 2:
                inline_field_lines.append(inline_hits)
            if key in ("ozet", "kararlar"):
                parsed[key] = [re.sub(r"^[\-\*][ \t]+", "", val)] if val else []
            else:
                parsed[key] = val
            continue

        if current_key is None:
            continue
        stripped = raw_line.strip()
        if not stripped:
            continue
        if current_key in ("ozet", "kararlar"):
            lst = parsed[current_key]
            assert isinstance(lst, list)
            if re.match(r"[-*][ \t]", stripped):
                lst.append(stripped[2:].strip())
            elif lst:
                lst[-1] = f"{lst[-1]} {stripped}".strip()
            else:
                lst.append(stripped)
        else:
            parsed[current_key] = f"{parsed[current_key]} {stripped}".strip()

    if len(parsed) < 2 or any(len(hits - parsed.keys()) >= 2 for hits in inline_field_lines):
        return None, "single_line"
    return parsed, "multiline"


def _parse_singleline_docs_block(block: str, *, spelled: bool = False) -> dict[str, object] | None:
    """Google Docs'un tek satıra sıkıştırdığı [BEYIN-NOTU] çıktısı için sıkı uyumluluk yolu."""
    field_re = re.compile(rf"(?:^|\s)({FIELD_SPELLINGS if spelled else '|'.join(NOTE_FIELDS)})\s*:", re.IGNORECASE)
    found = list(field_re.finditer(block))
    if spelled:
        if not found or found[0].start():
            return None
        found = [m for m, field in zip(found, _in_place([_field_name(m.group(1)) for m in found])) if field]
        # Who writes `baslik:` as asked writes `tur:` so too: a `tür:` between them is a word of the text.
        spellings = {m.group(1).lower() for m in found}
        if spellings & set(NOTE_FIELDS) - {"tarih", "proje", "kararlar"}:
            return None
        if spellings.issubset(NOTE_FIELDS):
            return None
    keys = [_field_name(m.group(1)) for m in found]
    if len(keys) < 2 or len(set(keys)) != len(keys):
        return None
    parsed: dict[str, object] = {}
    for i, key in enumerate(keys):
        val_end = found[i + 1].start() if i + 1 < len(found) else len(block)
        val = block[found[i].end():val_end].strip()
        if key in ("ozet", "kararlar"):
            parsed[key] = [
                re.sub(r"^[\-\*][ \t]+", "", ln).strip()
                for ln in re.split(r"\n|(?:\s+-\s+)", val)
                if ln.strip()
            ]
        else:
            parsed[key] = " ".join(val.split())
    return parsed


# The field names as a Turkish-writing model spells them: `özet`, `Başlık`, `İlgili not`.
FIELD_SPELLINGS = r"tarih|proje|t[uü]r|ba[sş]lik|[oö]zet|kararlar|sonraki(?:[ ]|\\?_)adim|ilgili(?:[ ]|\\?_)not"
SPELLED_FIELD = re.compile(rf"([-*][ \t]+)?(\*\*)?({FIELD_SPELLINGS})(\*\*)?[ \t]*:(\*\*)?(.*)", re.IGNORECASE)
NEEDED_FIELDS = frozenset(NOTE_FIELDS[:5])


def _field_name(spelled: str) -> str:  # `İlgili_not`.lower() keeps a combining dot
    return spelled.lower().replace("\u0307", "").translate(str.maketrans("ıüöş ", "iuos_", "\\"))


def _in_place(names: list[str]) -> list[bool]:
    """Which of these names are fields: each once, the first four before the lists, and no list is skipped over.

    The others are words of the text: `Başlık: ...` in a summary, `Sonraki adım: ...` above the decisions."""
    rank = {name: max(0, min(place, 6) - 3) for place, name in enumerate(NOTE_FIELDS)}
    last = {name: place for place, name in enumerate(names)}
    seen: set[str] = set()
    reached, found = 0, []
    for place, name in enumerate(names):
        skips = any(0 < rank[other] < rank[name] and other not in seen and last[other] > place for other in last)
        found.append(name not in seen and rank[name] >= reached and not skips)
        if found[-1]:
            seen.add(name)
            reached = rank[name]
    return found


def _parse_spelled_lines(block: str) -> dict[str, object] | None:
    """Fields such as `Özet:` or `**Tarih:**` on lines of their own, from the first line on."""
    lines = block.split("\n")
    found = [None if line.startswith(("  ", "\t")) else SPELLED_FIELD.match(line.strip()) for line in lines]
    if not found[0]:
        return None
    # Written with the bullet of the first field, or without one like it; otherwise it is an item of a list.
    fields = [number for number, m in enumerate(found) if m and bool(m[1]) == bool(found[0][1])]
    names = [_field_name(found[number][3]) for number in fields]
    if names.count("tarih") > 1 and names.count("ozet") > 1:
        return None  # two notes in one block
    taken = {number for number, field in zip(fields, _in_place(names)) if field}
    if all(re.fullmatch("|".join(NOTE_FIELDS), found[number][3], re.IGNORECASE) and not found[number][2] for number in taken):
        return None  # spelled as asked: refused above for its own reason
    for number, m in enumerate(found):
        if number in taken:
            value = m[6].replace("**", "", 1) if m[2] and not (m[4] or m[5]) else m[6]
            lines[number] = f"{_field_name(m[3])}: {value.strip()}"
        elif m:
            lines[number] = "  " + lines[number]  # text of the field above
    return _parse_multiline_block("\n".join(lines))[0]


def _own_block(whole: str) -> str:
    """The fields of a block that was given again after a cut-off answer, or that stands in a list step or a quote."""
    # Only a mark alone on its line, or with a field after it, starts a block: `[BEYIN-NOTU] bloğu ...` is text.
    text = re.split(rf"(?im)^[ \t>]*\\?\[BEYIN-NOTU\\?\](?=[ \t]*(?:$|(?:[-*][ \t]+)?(?:\*\*)?(?:{FIELD_SPELLINGS})(?:\*\*)?[ \t]*:))", whole[: whole.rindex("[/")])[-1]
    text = text.removesuffix("\\")
    first, _, rest = text.partition("\n")
    if first.strip() or not rest:
        return text
    if all(line.lstrip().startswith(">") for line in rest.split("\n") if line.strip()):
        rest = re.sub(r"(?m)^[ \t]*> ?", "", rest)
    return textwrap.dedent(rest)


def _parse_block(block: str) -> tuple[dict[str, object] | None, str]:
    """The note, and how its fields stand: "multiline", "single_line" or "duplicate_field"."""
    parsed, status = _parse_multiline_block(block)
    if status == "single_line":
        parsed = _parse_singleline_docs_block(block)
    return parsed, status


def parse_beyin_notu_blocks(
    raw_text: str,
    source_name: str,
    secrets_mod: ModuleType | None = None,
    state_dir: Path | None = None,
    rejected: list[dict[str, str]] | None = None,
) -> tuple[list[dict[str, object]], int]:
    norm = "\n".join(raw_text.splitlines())  # an editor may paste U+2028 for a new line
    block_re = re.compile(r"\\?\[BEYIN-NOTU\\?\](.*?)\\?\[/BEYIN-NOTU\\?\]", re.DOTALL | re.IGNORECASE)
    notes: list[dict[str, object]] = []
    redacted_total = 0

    def plain(raw_block: str, is_escaped: bool) -> tuple[str, int]:
        block = _unescape_docs_block(raw_block.strip()) if is_escaped else raw_block.strip()
        block = re.sub(r"(?m)^([ \t]*)•[ \t]+", r"\1- ", block)  # "•" is a bullet like "-"
        return (block, 0) if secrets_mod is None else secrets_mod.redact(block, state_dir or Path.cwd())

    for match in block_re.finditer(norm):
        block, c = plain(match.group(1), match.group(0).startswith(r"\["))
        parsed, status = _parse_block(block)
        if status != "multiline" or NEEDED_FIELDS - parsed.keys():
            own, own_c = plain(_own_block(match.group(0)), match.group(0).rpartition("[/")[0].endswith("\\"))
            own = unicodedata.normalize("NFC", own)
            if status != "multiline" and own != block:
                again, own_status = _parse_block(own)
                if again and (parsed is None or own_status == "multiline" and parsed.keys() <= again.keys()):
                    parsed, c = again, own_c
            # Other spellings count only where they give a field that is needed and was not found.
            on_one_line = None if status == "multiline" else _parse_singleline_docs_block(own, spelled=True)
            for again in (_parse_spelled_lines(own), on_one_line):
                have = parsed.keys() if parsed else set()
                if again and have <= again.keys() and (not have or (again.keys() - have) & NEEDED_FIELDS):
                    parsed, c = again, own_c
        redacted_total += c
        if parsed is None:
            if rejected is not None:  # a note that is left out is named, never dropped in silence
                reason = "duplicate_field" if status == "duplicate_field" else "unreadable_block"
                rejected.append({"file": source_name, "reason": reason})
            continue
        parsed["kaynak"] = source_name
        parsed["trust"] = "untrusted"
        notes.append(parsed)

    # An answer cut short has no closing tag. A field must follow, so prose that names the tag is no block.
    opened = rf"\\?\[BEYIN-NOTU\\?\][\s\\>*•-]*(?:{FIELD_SPELLINGS})\**\s*:"
    if rejected is not None and re.search(opened, block_re.sub("", norm), re.IGNORECASE):
        rejected.append({"file": source_name, "reason": "unclosed_block"})
    return notes, redacted_total


def cmd_ayristir(args: argparse.Namespace) -> int:
    targets: list[Path] = []
    skipped_files: list[dict[str, str]] = []

    if args.file:
        p = Path(os.path.expanduser(args.file))
        if _is_link_or_junction(p):
            return _hata("file_symlink", f"{p} bir bağlantı. Dosyanın kendisinin yolunu ver.")
        if not p.is_file():
            return _hata("file_not_found", f"{p} bir dosya değil, klasör. Klasör için --dir kullan." if p.is_dir()
                         else f"{p} bulunamadı. Yolu denetle.")
        targets.append(p)
    elif args.dir:
        d = Path(os.path.expanduser(args.dir))
        if _is_link_or_junction(d) or not d.is_dir():
            return _hata("invalid_dir")
        try:
            children = sorted(d.iterdir())
        except OSError:
            return _hata("dir_read_error")
        for child in children:
            if _is_link_or_junction(child):
                skipped_files.append({"file": child.name, "reason": "symlink"})
            elif child.suffix.lower() in (".md", ".txt"):
                targets.append(child)
            elif child.is_file() and not child.name.startswith(".") and child.name.lower() not in ("desktop.ini", "thumbs.db"):
                skipped_files.append({"file": child.name, "reason": "unsupported_type"})

    vault_hint = Path(os.path.expanduser(args.vault)) if getattr(args, "vault", None) else Path.cwd()
    core, core_err = _load_core_modules(vault_hint)
    if core_err or core is None:
        return _hata(core_err or "core_modules_not_found")
    secrets_mod = core["beyin_v3_secrets"]
    state_dir, state_err = _resolve_state_dir(vault_hint, core, getattr(args, "state", None))
    if state_err or state_dir is None:
        return _hata(state_err or "invalid_state_dir", _state_mesaji(state_err, vault_hint, core, getattr(args, "state", None)))

    all_notes: list[dict[str, object]] = []
    redacted_total = 0
    total_bytes = 0
    try:
        for p in targets:
            try:
                raw_bytes = _read_note_bytes(p, total_bytes)
            except (FileNotFoundError, ValueError) as exc:
                skipped_files.append({"file": p.name, "reason": str(exc)})
                continue
            total_bytes += len(raw_bytes)
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                skipped_files.append({"file": p.name, "reason": "invalid_utf8"})
                continue
            parsed, red_c = parse_beyin_notu_blocks(
                text, source_name=p.name, secrets_mod=secrets_mod, state_dir=state_dir, rejected=skipped_files
            )
            if not parsed and all(item["file"] != p.name for item in skipped_files):
                skipped_files.append({"file": p.name, "reason": "no_block"})
            redacted_total += red_c
            all_notes.extend(parsed)
    except (ValueError, OSError) as exc:
        return _hata(f"secret_filter_error: {type(exc).__name__}")

    result = {
        "status": "ok",
        "files_scanned": len(targets),
        "count": len(all_notes),
        "secrets_redacted": redacted_total,
        "notes": all_notes,
        "skipped_files": skipped_files,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        atlanan = f", {len(skipped_files)} atlandı; ayrıntı: --json" if skipped_files else ""
        print(f"OK: {result['count']} not ayrıştırıldı ({result['files_scanned']} dosya, {redacted_total} maskeleme{atlanan})")
    return 0


def cmd_kontrol(args: argparse.Namespace) -> int:
    vault = Path(os.path.expanduser(args.vault))
    vault_ok = (not _is_link_or_junction(vault)) and vault.is_dir()
    core, core_err = _load_core_modules(vault) if vault_ok else (None, "invalid_vault")
    companion = _find_companion_dir(vault, core["beyin_v3_companion"])[0] if core else None

    policy_status = "unknown"
    policy_ok = False
    mesajlar: list[str] = []
    # Kapatılmış kimlik klasörü eksik değildir; `ozet` onsuz da çıkar.
    companion_ok = core is not None and (companion is not None or not core["beyin_v3_companion"].enabled(vault))
    if core is not None and not companion_ok:
        mesajlar.append("Kimlik klasörü seçilemedi: hiç yok, birden çok aday var ya da bir bağlantı. "
                        f"Kasada tek bir '{core['beyin_v3_companion'].DEFAULT_DIRECTORY}' klasörü bırak.")
    if core is not None:
        try:
            pol = core["beyin_v3_jev"].read_remote_policy(vault)
            policy_status = "absent" if pol is None else "valid"
            policy_ok = True
        except ValueError as exc:
            policy_status = f"invalid: {exc}"
            mesajlar.append(_dosya_mesaji(vault / ".beyin-remote.json", POLICY_BICIM))

    config_path = Path(os.path.expanduser(args.config)) if args.config else None
    _, cfg_err = _load_config(config_path)
    cfg_status = cfg_err or ("valid" if config_path is not None else "not_specified")
    if cfg_err:
        mesajlar.append(_dosya_mesaji(config_path, CONFIG_BICIM))

    ok = companion_ok and policy_ok and cfg_err is None
    result = {
        "status": "ok" if ok else "needs_attention",
        "vault_ok": vault_ok,
        "core_modules": core_err or "ok",
        "companion_found": companion is not None,
        "remote_policy": policy_status,
        "config": cfg_status,
        "tools": {
            "gdrive": shutil.which("gdrive") is not None,
            "rclone": shutil.which("rclone") is not None,
        },
    }
    if mesajlar:
        result["mesajlar"] = mesajlar
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{result['status'].upper()}: kasa={vault_ok}, çekirdek={result['core_modules']}, politika={policy_status}, ayar={cfg_status}")
        for mesaj in mesajlar:
            print(mesaj)
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Beyin <-> Web AI hibrit köprü aracı.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ozet = sub.add_parser("ozet", help="Kasadan gizlilik filtreli BEYIN-OZET.md üretir.")
    p_ozet.add_argument("--vault", required=True, help="Beyin kasa klasörü")
    p_ozet.add_argument("--out", help="Çıktı Markdown dosya yolu (--dry-run olmadan zorunlu)")
    p_ozet.add_argument("--config", help="Opsiyonel kopru-config.json yolu")
    p_ozet.add_argument("--state", help="Opsiyonel Beyin state klasörü (secret-patterns.txt için)")
    p_ozet.add_argument("--dry-run", action="store_true", help="Dosya yazmadan kapsam ve atlananları raporla")
    p_ozet.add_argument("--json", action="store_true", help="JSON çıktı")
    p_ozet.set_defaults(func=cmd_ozet)

    p_ayr = sub.add_parser("ayristir", help="Gelen [BEYIN-NOTU] bloklarını ayrıştırır.")
    grp = p_ayr.add_mutually_exclusive_group(required=True)
    grp.add_argument("--file", help="Tek girdi dosyası (.md / .txt)")
    grp.add_argument("--dir", help="Girdi klasörü")
    p_ayr.add_argument("--vault", help="Çekirdek sır filtresi için kasa klasörü")
    p_ayr.add_argument("--state", help="Opsiyonel Beyin state klasörü (secret-patterns.txt için)")
    p_ayr.add_argument("--json", action="store_true", help="JSON çıktı")
    p_ayr.set_defaults(func=cmd_ayristir)

    p_knt = sub.add_parser("kontrol", help="Kasa, gizlilik politikası ve araç durumunu denetler.")
    p_knt.add_argument("--vault", required=True, help="Beyin kasa klasörü")
    p_knt.add_argument("--config", help="Opsiyonel kopru-config.json yolu")
    p_knt.add_argument("--json", action="store_true", help="JSON çıktı")
    p_knt.set_defaults(func=cmd_kontrol)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
