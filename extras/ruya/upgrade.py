"""Upgrade unmodified four-file or 0.5.7 skills. No service, worker or settings changes."""
import argparse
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
SOURCE = Path(__file__).resolve().parent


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


def apply(vault, *, write=False, rollback=False):
    if vault.resolve(strict=True) != vault or not (vault/"beyin.py").is_file():
        raise ValueError("expected an absolute vault root")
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
            shutil.rmtree(stage_of(backup), ignore_errors=True)
    current = files(SOURCE)
    # A run killed between two clients leaves finished and waiting copies. Both are verified
    # packages, so running the command again finishes the rest. Any other mix stays manual.
    waiting = [p for p, pack in found.items() if (pack == current) == rollback]
    originals = [pack for pack in found.values() if pack != current]
    if not (waiting or held) or any(pack not in (BASE, PREVIOUS) or pack != originals[0] for pack in originals):
        raise ValueError("unexpected installation, inspect manually")
    old_pack = originals[0] if originals else None
    plan = []
    for target in waiting:
        source = SOURCE
        if rollback:
            backups = [p for p in target.parents[1].glob(".ruya-backup-*") if files(p) in (BASE, PREVIOUS)]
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("vault", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    print(json.dumps(apply(args.vault,write=args.apply,rollback=args.rollback)))
