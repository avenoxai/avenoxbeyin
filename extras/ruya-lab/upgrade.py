"""Upgrade the unmodified four-file skill only. No service, worker or settings changes."""
import argparse
from hashlib import sha256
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
SOURCE = Path(__file__).resolve().parent.parent / "ruya"


def files(folder, *, normalize=True):
    if folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError("unsafe path")
    result = {}
    for p in folder.iterdir():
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


def apply(vault, *, write=False, rollback=False):
    if vault.resolve(strict=True) != vault or not (vault/"beyin.py").is_file():
        raise ValueError("expected an absolute vault root")
    targets = [vault/s/"skills/ruya" for s in (".agents",".claude",".kiro")]
    # Outside Windows skill-import links the other clients to the .agents copy.
    # Such a link follows the swap; a link to anything else stays a manual case.
    links = [p for p in targets[1:] if p.is_symlink()]
    if any(p.resolve() != targets[0] for p in links):
        raise ValueError("unexpected installation, inspect manually")
    installed = [p for p in targets if p.exists() and p not in links]
    current = files(SOURCE)
    if not installed or any(files(p) != (current if rollback else BASE) for p in installed):
        raise ValueError("unexpected installation, inspect manually")
    plan = []
    for target in installed:
        source = SOURCE
        if rollback:
            backups = [p for p in target.parents[1].glob(".ruya-backup-*") if files(p) == BASE]
            if not backups:
                raise ValueError("identify the original backup manually")
            source = min(backups)
            # UUID order says nothing about age. A previous cycle may have used
            # different line endings even though the normalized hashes match.
            if len(backups) > 1:
                original = files(source, normalize=False)
                if any(files(p, normalize=False) != original for p in backups if p != source):
                    raise ValueError("ambiguous backups: identify the original bytes manually")
        plan.append((target,source))
    if not write:
        return [str(p) for p,_ in plan]
    old, new = (current, BASE) if rollback else (BASE, current)
    done = []
    try:
        for target,source in plan:
            done.append((target,swap(target,source,old,new)))
    except BaseException:
        for target,backup in reversed(done):
            swap(target,backup,new,old)
        raise
    return [str(backup) for _,backup in done]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("vault", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    print(json.dumps(apply(args.vault,write=args.apply,rollback=args.rollback)))
