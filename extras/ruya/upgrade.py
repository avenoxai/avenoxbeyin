"""Upgrade unmodified four-file or 0.5.7 skills. No service, worker or settings changes."""
import argparse
import re
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import shutil
import uuid
import json

BASE = {
    "README.md": "2b77d95d0d781842c86de3082d6f42f64b3157c5dbdb0cfd6376db3a17020333",
    "SKILL.md": "6b7d6c87aa79e80f96556900bbd02808552ed58715613fe95653a7c4e7213032",
    "ozet.py": "f9e5855623df1a81308ad03e702e3113218e6233e6576e88aac5be636ce80288",
    "jev_onele.py": "a0adc8d6770b9be00ea283bfff981733e06b0ce94ef17100f5d23b3e4990357e"
}
PREVIOUS = {
    "README.md": "94d0f665371511c2d18c0742ecc776d83e2ec05d3515656e134e1f07fb5c6449",
    "SKILL.md": "1dc4a8998cba751fd79f24efd29d2179a89e024d68197f91b633890b58b05f36",
    "SOURCE.md": "39efd9fa3a88d9d39d48056a29485114a56e5e90c81482587cb7e06fa7e7c147",
    "jev_onele.py": "552ba32423f4f65893cdc26d9b270386aac17ad31d41dc890a63a222f907f897",
    "monthly-example.json": "0ae2c23f88877935ac9db2ed83139486af13ffdac492630691f1a985207a36ef",
    "overlap.py": "62c296b1f000234c7d6fa9935331a87f18e7daa581de1900bf6d19ad9a259509",
    "ozet.py": "30e53d671ec572e4609af050a0b4a720007a8273d3563a531a6201911b28d8f7",
    "review.py": "7a1bff3dbe444bd0a6d761db2986a14ac2b6e7dcfc78d99a6865ac4d47a86776",
    "ruya.py": "5eaf571b9949f38b1c2cd3654c425604caec7208446c40cdf0092e772a257340",
    "strategy.py": "e9a7458b104bd7e7e57978434ccea2e3e77d50e913739990fe321d7bd5db84fb",
    "task_audit.py": "40e8ec1f6d9600ecabd12960f5118669f9f294c0be10e187ef9e5c092fb50f80",
    "test_overlap.py": "bdd921fc9b1b6709a0f47043aecbd07e0fbfd19b3e1fb24696fe3ded35bb6e37",
    "test_review.py": "48c851c590093d8dd32b3ad635a16719f8a3d7c5c4e1c968189646c76ed2609e",
    "test_strategy.py": "5d8f1d0cab1d002e2001f55d45b737b08d7f21a6ee038b7f4405912890d70ca9",
    "test_weekly.py": "811e3947ffa0ce1a6316d32c2c98d3f2255be95de7dcc153497dd8026769f148",
    "weekly.py": "9c274dbf8ff61fa17b79d80f7320814056017f83eaed1ea94d15fe347992ca68"
}
# 0.5.7 was the version of four trees on one day. The rest differ from 3.30.0 in these files only.
RELEASES = (BASE, PREVIOUS, *(dict(PREVIOUS, **changed) for changed in (
    {  # 1ee84149, the author's 0.5.7
        "README.md": "43baa1925fcc23d51278e732a612f9482dbcea414703b40b7c90fb526236f32c",
        "jev_onele.py": "a0adc8d6770b9be00ea283bfff981733e06b0ce94ef17100f5d23b3e4990357e",
        "ozet.py": "f9e5855623df1a81308ad03e702e3113218e6233e6576e88aac5be636ce80288",
        "strategy.py": "c70da62b70d7388dba2fcb85fe9a04e7e6c8218e441c558bd1f0cd7327f7d741",
        "test_strategy.py": "b47772537280b7daf09a398dd9cd5db9f040509dbb42bb0e400c2968908fd647",
    },
    {  # e55302ae, its first merge into main
        "README.md": "43baa1925fcc23d51278e732a612f9482dbcea414703b40b7c90fb526236f32c",
        "strategy.py": "c70da62b70d7388dba2fcb85fe9a04e7e6c8218e441c558bd1f0cd7327f7d741",
        "test_strategy.py": "b47772537280b7daf09a398dd9cd5db9f040509dbb42bb0e400c2968908fd647",
    },
    {  # e2cb4627, the commit after it
        "README.md": "43baa1925fcc23d51278e732a612f9482dbcea414703b40b7c90fb526236f32c",
    },
)))
SOURCE = Path(__file__).resolve().parent


def inside(folder, vault):
    """Whether folder is the vault or below it, by file identity. One disk can spell a path in several ways."""
    return any(path.exists() and path.samefile(vault) for path in (folder, *folder.parents))


def files(folder, *, normalize=True):
    if folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError("unsafe path")
    result = {}
    for p in folder.iterdir():
        if p.is_dir() and p.resolve(strict=True) == p and not p.is_symlink():
            if folder.name in ("auto","research") or p.name not in ("auto","research"):
                raise ValueError("unexpected directory")
            for name, digest in files(p,normalize=normalize).items():
                result[p.name+"/"+name] = digest
            continue
        if p.resolve(strict=True) != p or not p.is_file() or p.stat().st_nlink != 1:
            raise ValueError("unexpected entry")
        data = p.read_bytes()
        result[p.name] = sha256(data.replace(b"\r\n", b"\n") if normalize else data).hexdigest()
    return result


def swap(target, source, expected, replacement):
    if files(target) != expected or files(source) != replacement:
        raise ValueError("custom or changed skill, keep current installation")
    tag = uuid.uuid4().hex
    backup = target.parents[1] / (".ruya-backup-" + tag)
    stage = target.parents[1] / (".ruya-stage-" + tag)
    if stage.parent.resolve() != stage.parent:
        raise ValueError("unsafe staging directory")
    shutil.copytree(source, stage)
    if files(stage) != replacement or files(target) != expected:
        raise RuntimeError("content changed")
    target.rename(backup)
    try:
        if files(backup) != expected:
            raise RuntimeError("source changed during upgrade")
        stage.rename(target)
    except BaseException:
        if not target.exists():
            backup.rename(target)
        raise
    return backup


def stage_of(backup):
    return backup.with_name(backup.name.replace(".ruya-backup-", ".ruya-stage-", 1))


def interrupted(target):
    """The original that a killed swap left aside. Its verified stage carries the same tag."""
    if os.path.lexists(target) or target.parent.resolve() != target.parent:
        return None
    left = [p for p in target.parents[1].glob(".ruya-backup-*") if stage_of(p).is_dir()]
    if len(left) > 1:
        raise ValueError("several interrupted upgrades, inspect manually")
    return left[0] if left else None


def clear_stage(backup):
    """Delete the unused copy of a killed swap, but only while it is still exactly a copy."""
    stage = stage_of(backup)
    origins = [SOURCE, *(p for p in backup.parent.glob(".ruya-backup-*"))]
    try:
        left = files(stage, normalize=False)
        if any(files(origin, normalize=False) == left for origin in origins):
            shutil.rmtree(stage)
    except (OSError, ValueError):
        pass  # Edited, unknown or locked: it stays for the user, and no later run uses it.


@contextmanager
def upgrade_lock(vault, write):
    """Serialize writes. Closing the file releases the OS lock even after a crash."""
    lock = vault/".ruya-upgrade.lock"
    if not write and not os.path.lexists(lock):
        yield
        return
    if os.path.lexists(lock) and (lock.is_symlink() or lock.resolve() != lock or
                                 not lock.is_file() or lock.stat().st_nlink != 1 or lock.stat().st_size):
        raise ValueError("unsafe upgrade lock")
    with lock.open("a+b" if write else "r+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("another upgrade or cleanup is running") from exc
        yield


def apply(vault, *, write=False, rollback=False):
    if vault.resolve(strict=True) != vault or not (vault/"beyin.py").is_file():
        raise ValueError("expected an absolute vault root")
    if inside(SOURCE, vault):
        # The installed copy would be compared with itself, and an edited skill would pass as unchanged.
        raise ValueError("run upgrade.py from the source checkout outside the vault")
    with upgrade_lock(vault, write):
        return _apply(vault, write, rollback)


def _apply(vault, write, rollback):
    targets = [vault/s/"skills/ruya" for s in (".agents",".claude",".kiro")]
    # Outside Windows skill-import links the other clients to the .agents copy.
    # Such a link follows the swap; a link to anything else stays a manual case.
    links = [p for p in targets[1:] if p.is_symlink()]
    if any(p.resolve() != targets[0] for p in links):
        raise ValueError("unexpected installation, inspect manually")
    # A run killed between its two renames leaves no skill at all: put the original back first.
    held = {p: backup for p in targets if (backup := interrupted(p))}
    found = {p: files(held.get(p, p)) for p in targets if (p in held or p.exists()) and p not in links}
    if write:
        for target, backup in held.items():
            backup.rename(target)
            clear_stage(backup)
    current = files(SOURCE)
    # A run killed between two clients leaves finished and waiting copies. Both are verified
    # packages, so running the command again finishes the rest. Any other mix stays manual.
    waiting = [p for p, pack in found.items() if (pack == current) == rollback]
    originals = [pack for pack in found.values() if pack != current]
    if not (waiting or held) or any(pack not in RELEASES or pack != originals[0] for pack in originals):
        raise ValueError("unexpected installation, inspect manually")
    old_pack = originals[0] if originals else None
    plan = []
    for target in waiting:
        source = SOURCE
        if rollback:
            backups = [p for p in target.parents[1].glob(".ruya-backup-*") if files(p) in RELEASES]
            if not backups:
                raise ValueError("identify the original backup manually")
            source = min(backups)
            if old_pack is not None and files(source) != old_pack:
                raise ValueError("different client backups")
            old_pack = files(source)
            # UUID order says nothing about age. A previous cycle may have used
            # different line endings even though the normalized hashes match.
            if len(backups) > 1:
                original = files(source, normalize=False)
                if any(files(p, normalize=False) != original for p in backups if p != source):
                    raise ValueError("ambiguous backups: identify the original bytes manually")
        plan.append((target,source))
    if not write:
        return [str(p) for p in waiting or held]
    old, new = (current, old_pack) if rollback else (old_pack, current)
    done = []
    try:
        for target,source in plan:
            done.append((target,swap(target,source,old,new)))
    except BaseException:
        for target,backup in reversed(done):
            swap(target,backup,new,old)
        raise
    return [str(backup) for _,backup in done]


def _verified_copy(path):
    """Match a released package and retain the exact spelling of every file."""
    if files(path) not in (*RELEASES, files(SOURCE)):
        raise ValueError("unknown copy")
    raw = files(path, normalize=False)
    expected = {Path(name).parent for name in raw}
    if any(p.is_dir() and p.relative_to(path) not in expected for p in path.iterdir()):
        raise ValueError("unexpected directory")
    return raw


def cleanup(vault, path, *, write=False):
    """Select one redundant copy. Keep an identical backup available for rollback."""
    if (vault.resolve(strict=True) != vault or not (vault/"beyin.py").is_file() or
            inside(SOURCE, vault) or path.parent not in [vault/name for name in (".agents", ".claude", ".kiro")] or
            not re.fullmatch(r"\.ruya-(backup|stage)-[a-f0-9]{32}", path.name)):
        raise ValueError("expected a single upgrade copy in a vault client directory")
    with upgrade_lock(vault, write):
        return _cleanup(vault, path, write)


def _cleanup(vault, path, write):
    installed = []
    for name in (".agents", ".claude", ".kiro"):
        client = vault/name
        if client.resolve() != client or (client/"skills").resolve() != client/"skills":
            raise ValueError("unsafe client directory")
        target = client/"skills/ruya"
        if any(os.path.lexists(stage_of(p)) for p in client.glob(".ruya-backup-*")):
            raise ValueError("unfinished upgrade")
        if os.path.lexists(target):
            if target.is_symlink() and target.resolve() == vault/".agents/skills/ruya":
                continue
            installed.append(files(target))
    if not installed or any(pack != installed[0] for pack in installed):
        raise ValueError("unfinished upgrade")
    current = path.parent/"skills/ruya"
    if not current.is_dir() or current.resolve() != current:
        raise ValueError("missing installation, finish the upgrade first")
    active = _verified_copy(current)
    raw = _verified_copy(path)
    backups = [p for p in path.parent.glob(".ruya-backup-*") if p != path and
               re.fullmatch(r"\.ruya-backup-[a-f0-9]{32}", p.name)]
    stage = path.name.startswith(".ruya-stage-")
    if not (stage and active == raw) and not any(_verified_copy(p) == raw for p in backups):
        raise ValueError("keep this copy for recovery")
    if write:
        if _verified_copy(path) != raw:
            raise ValueError("changed copy")
        for name, digest in raw.items():
            item = path/name
            if (item.resolve(strict=True) != item or item.stat().st_nlink != 1 or
                    sha256(item.read_bytes()).hexdigest() != digest):
                raise ValueError("changed file")
            item.unlink()
        for parent in {Path(name).parent for name in raw if "/" in name}:
            (path/parent).rmdir()
        path.rmdir()
    return [str(path)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("vault", type=Path)
    parser.add_argument("--apply", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--clean", type=Path, metavar="COPY", help="one redundant stage or backup, absolute path")
    args = parser.parse_args()
    if args.clean:
        result = cleanup(args.vault, args.clean, write=args.apply)
    else:
        result = apply(args.vault, write=args.apply, rollback=args.rollback)
    print(json.dumps(result))
