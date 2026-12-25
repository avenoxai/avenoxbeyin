"""Apply or remove Beyin's packaged compatibility patch in a Hermes source checkout."""

import sys
if __name__ == '__main__' and sys.path and not getattr(sys.flags, 'safe_path', False):
    # Python put this script's folder first on sys.path. It sits in the vault, where a stray
    # json.py or msvcrt.py must not replace the standard library: the import guard makes the
    # folder serve only Beyin's own modules. The guard is read from this folder by path, so a
    # copy elsewhere on sys.path cannot stand in for it. Guarded, the folder stays first and this
    # vault's runtime wins over a Beyin copy on PYTHONPATH; without the guard it goes last.
    def _guarded(folder):
        guard = type(sys)('beyin_v3_import_guard')
        guard.__file__ = __import__('os').path.join(folder, 'beyin_v3_import_guard.py')
        with open(guard.__file__, 'rb') as source:  # no bytecode cache in the vault
            exec(compile(source.read(), guard.__file__, 'exec', dont_inherit=True), guard.__dict__)
        if guard.protect(folder) is not True:
            return False
        sys.modules['beyin_v3_import_guard'] = guard
        return True
    _folder = sys.path.pop(0)
    try:
        _first = _guarded(_folder)
    except Exception:  # run alone, outside the installed folder, or a folder from before the guard
        _first = False
    if _first:
        sys.path.insert(0, _folder)
    else:
        sys.path.append(_folder)
    del _guarded, _folder, _first
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

_REAL_WHICH = shutil.which

ASSETS = Path(__file__).resolve().parents[1] / "hermes-compat"
RELEASES = {
    "22063fc099ec9ad8357d7f8f6e6248a0400680d3": "0.22.2-22063fc",
    "a428f5344f777ccafe389c79d5b09384abef1437": "0.23.5-a428f53",
}
DIGESTS = {
    "0.22.2-22063fc": "3272ddcdf4ff0d8a8fac1a6759753c2711f90c9b8fe3273b76f1f0e913b0d571",
    "0.23.5-a428f53": "97a076dea9c7bc64c0bf4bca27665929e5d3aab3691589502dab21867a8f730c",
}
ZERO = "0" * 40


def unsupported_build(head):
    """Explain what an unpackaged Hermes revision loses, so the failure is actionable."""
    return (f"Unsupported Hermes commit {head}. "
            f"Supported builds: {', '.join(RELEASES.values())}. "
            "The packaged patch is hash-verified against these exact revisions, so it is not applied to any other build. "
            "What can still work on an unsupported build: if the Beyin plugin is enabled in the active Hermes profile "
            "and its plugin API is compatible, messaging channels such as Telegram and WhatsApp keep receiving per-turn "
            "context. This command checks neither condition, so confirm the plugin setup first. "
            "What does not work: the CLI and TUI get no per-message directory context, because they need the patched "
            "frontend. "
            "See docs/v3/HERMES.md for plugin setup and the restart steps, or check out one of the supported builds in the "
            "Hermes checkout (for example `git checkout v0.23.5`) and rerun this command.")


def _safe_env(base=None):
    """Strip inherited GIT_* overrides and disable Windows CWD binary lookup."""
    env = {k: v for k, v in (base or os.environ).items()
           if not k.startswith("GIT_") and k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    return env


def _is_link_or_reparse(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & reparse)


def _find_executable(name, *, allow_patched_which=False):
    """Resolve an executable from absolute PATH entries only, never from cwd."""
    if allow_patched_which and shutil.which is not _REAL_WHICH:
        return shutil.which(name)
    if os.name == "nt":
        pathext = [ext.strip() for ext in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if ext.strip()]
        suffixes = tuple(dict.fromkeys(pathext))
    else:
        suffixes = ("",)
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        cwd = None
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        cleaned = entry.strip().strip('"')
        if not cleaned:
            continue
        folder = Path(cleaned)
        if not folder.is_absolute():
            continue
        try:
            if cwd is not None and folder.resolve() == cwd:
                continue
        except OSError:
            continue
        for suffix in suffixes:
            candidate = folder / (name + suffix)
            try:
                if (not _is_link_or_reparse(candidate)
                        and os.path.isfile(candidate)
                        and os.access(candidate, os.X_OK)):
                    return str(candidate)
            except (OSError, ValueError):
                continue
    return None


def git(root, *args, stdin=None):
    # Inherited git hook/worktree environment must not redirect an explicit checkout.
    env = _safe_env()
    git_exe = _find_executable("git") or "git"
    result = subprocess.run([git_exe, *args], cwd=root, env=env, input=stdin,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "Git command failed.")
    return result.stdout


def patch_files(patch):
    """Read regular-file blob identities from our full-index Git patches."""
    files = {}
    for section in patch.split(b"\ndiff --git "):
        section = section.removeprefix(b"diff --git ")
        header = re.match(rb"a/([\w./-]+) b/\1\r?\n", section)
        if not header:
            continue
        blobs = re.search(rb"^index ([0-9a-f]{40})\.\.([0-9a-f]{40})(?: 100644)?\r?$",
                          section.split(b"\n@@", 1)[0], re.M)
        if not blobs:
            raise ValueError("Invalid packaged patch. Reinstall the Beyin assets.")
        files[header[1].decode()] = tuple(value.decode() for value in blobs.groups())
    if not files:
        raise ValueError("Empty packaged patch. Reinstall the Beyin assets.")
    return files


def source_state(root, files):
    paths = list(files)
    if git(root, "diff", "--cached", "--name-only", "HEAD", "--", *paths):
        raise ValueError("Affected files contain staged changes. Preserve them before continuing.")
    if b"mode change" in git(root, "diff", "--summary", "HEAD", "--", *paths):
        raise ValueError("Affected files have local mode changes.")
    present = []
    for name in paths:
        path = root / name
        if path.resolve() != path or (path.exists() and not path.is_file()):
            raise ValueError(f"Unexpected file type at {name}.")
        if path.exists():
            present.append(name)
    # Git applies the checkout's attributes and CRLF normalization when hashing.
    hashes = git(root, "hash-object", "--stdin-paths",
                 stdin="".join(name + "\n" for name in present).encode()).decode().splitlines()
    current = dict(zip(present, hashes))
    for i, state in enumerate(("stock", "applied")):
        if all(current.get(name, ZERO) == blobs[i] for name, blobs in files.items()):
            return state
    raise ValueError("Affected files have local changes or a partial patch. Preserve them before continuing.")


def operate(action, checkout):
    root = checkout.expanduser().resolve()
    top = os.fsdecode(git(root, "rev-parse", "--show-toplevel").rstrip(b"\r\n"))
    if Path(top).resolve() != root:
        raise ValueError("--checkout must name the Hermes repository root.")
    head = git(root, "rev-parse", "HEAD").decode().strip()
    if head not in RELEASES:
        raise ValueError(unsupported_build(head))
    patch = ASSETS / f"hermes-agent-{RELEASES[head]}.patch"
    data = patch.read_bytes()
    if hashlib.sha256(data).hexdigest() != DIGESTS.get(RELEASES[head]):
        raise ValueError("Compatibility patch checksum mismatch. Reinstall the matching Beyin assets.")
    files = patch_files(data)
    state = source_state(root, files)
    print(f"Hermes {RELEASES[head]} compatibility source state: {state}.", flush=True)
    if action == "check":
        return
    target = "applied" if action == "apply" else "stock"
    external = os.environ.get("HERMES_TUI_DIR")
    source_tui = root / "ui-tui"
    if action == "apply":
        if external and Path(external).resolve() != source_tui:
            raise ValueError(f"Hermes selects an external prebuilt TUI. Set HERMES_TUI_DIR to {source_tui}.")
        if not external and (root / "hermes_cli/tui_dist/entry.js").is_file():
            raise ValueError(f"Hermes selects a bundled TUI. Set HERMES_TUI_DIR to {source_tui} "
                             "when applying and when launching Hermes.")
    node = _find_executable("node", allow_patched_which=True)
    if not node:
        raise ValueError("Install the Node.js version required by this Hermes checkout and retry.")
    prepare = ("From this checkout, prepare the Hermes frontend dependencies with "
               "node scripts/build/node-deps.mjs --source . --reuse --workspace ui-tui --workspace web"
               " (add --workspace apps/desktop if installed).")
    if not any((folder / "node_modules/esbuild/package.json").is_file() for folder in (source_tui, root)):
        raise ValueError(f"Missing the Hermes TUI build dependency esbuild. {prepare} Then rerun {action}.")
    if state != target:
        flags = ["--reverse"] if action == "remove" else []
        git(root, "apply", "--check", *flags, "-", stdin=data)
        git(root, "apply", *flags, "-", stdin=data)
    print(f"Source is {target}. Building the native TUI with the checkout's installed dependencies.", flush=True)
    build = subprocess.run([node, "scripts/build/tui.mjs"], cwd=root, env=_safe_env(), check=False)
    if build.returncode or not (root / "ui-tui/dist/entry.js").is_file():
        raise ValueError(f"TUI build failed. Source is {target}. {prepare} "
                         f"Then rerun {action} to rebuild. The remove command restores stock source.")
    print("Built ui-tui/dist/entry.js. Restart Hermes from this checkout to load the changes.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("apply", "check", "remove"))
    parser.add_argument("--checkout", type=Path, required=True, help="Hermes Git checkout root")
    args = parser.parse_args()
    try:
        operate(args.action, args.checkout)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
