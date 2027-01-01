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
# Every later package, as pack_digest() by Beyin version. tests/v3_ruya_package_test.py asks for the next line.
PUBLISHED = {
    "3.31.0": "4d116ed520e8bedbae18c9d8e45fdd19bcb69d41f5b3767097ced0ccd90cc442",
    "3.32.0": "3472d830c8922de05d0efafc92f783398d6de2208d0c21a3b6db55b3538bc0a8",
    "3.33.0": "3370ea5edf347b082cbd87dd3454db5be827493f5edc4a26e32d993bc35a7edd",
    "3.34.0": "dae4b4ef0ad689b8164849bd674dc5739bad48e0163c5a2ceadb7299d83aa868",
    "3.35.0": "bde45dacd23ef549e14edf051a360a35cb77e46831dae44d2db7f8d799f15ffb",
    "3.36.0": "09462530853522b2df5093aa96064fdcd1c5adfda1dde1818731b22688f268fa",
    "3.37.0": "4be1b36e41bf35c5059d91107efa6daacea9bffdfe2dd718804405c21d943383",
    "3.39.0": "ca37bc8d8aba8ba236254cbbba06f49b751bef755145d51e0257572d27f3f0e0",
    "3.40.0": "15315e52e59540e0e54c02976a66550a247f05ca94724ae44e88b62a220d79db",
    "3.41.0": "e943d6cf6ea0345d4d247139357eb67e7c0d1dd86c84f155133ddebebfca715b",
    "3.41.2": "329b53f82182f3860e6e37a572b4b2511618e804925184290d74da34c14496e7",
    "3.42.0": "258529f02a60673ab078c261bea07e0d383e334e46f5a096982cf27a5a7b59d5",
    "3.42.4": "fc3c9429762b868028cfa01d3836d2e88967d1ec70e90d84b4e856e191087f84",
    "3.43.2": "b8e8ef5a33c1b98678c50059b86808709f45b16d2d468306e44960a36f1097f3",
    "3.43.3": "e1695f7ab59dcab81b25af52d329a0031f4557dd0e528441c86e7d70bbf0aa2f",
    "3.43.4": "af218e5a5cfbdebb75d78a5459192c9a53528b76684e0cf05e91857192744e69",
    "3.44.0": "02476a698913c7b9693d22903dbaeba839df7a67c4b86a953489a72b55d1dca3",
    "3.44.1": "c314c45c67eb1751ee8397b86d112d6b4259fd3e69f2e5e4bf4ea65ddbe46256",
    "3.45.0": "213d332af19ae1b28f81280ac4b0d2dc0d02a082c60749d58ab5b311759e7709",
    "3.45.2": "2f18c037c03bb77e47e65667db61b25e60254149cf984c7e3a3fa329b32c3efb",
    "3.45.3": "2c9ecf295f0274be6b4dbba72c1d6a21255d8708e7892a71a54c94c79b7dcd8a",
}
SOURCE = Path(__file__).resolve().parent


def inside(folder, vault):
    """Whether folder is the vault or below it, by file identity. One disk can spell a path in several ways."""
    return any(path.exists() and path.samefile(vault) for path in (folder, *folder.parents))


ELLE = "Dosyalarınız olduğu gibi duruyor. ruya klasörünü kasanın dışına taşıyıp paketi yeniden kurun."


def files(folder, *, normalize=True):
    if folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError("unsafe path")
    result = {}
    for p in folder.iterdir():
        if p.is_dir() and p.resolve(strict=True) == p and not p.is_symlink():
            if folder.name in ("auto","research") or p.name not in ("auto","research"):
                raise ValueError(f"unexpected directory: {p} bir dosya değil, klasör. {ELLE}")
            for name, digest in files(p,normalize=normalize).items():
                result[p.name+"/"+name] = digest
            continue
        if not p.exists() or p.resolve(strict=True) != p or not p.is_file() or p.stat().st_nlink > 1:
            raise ValueError(f"unexpected entry: {p} düz bir dosya değil. {ELLE}")
        try:
            data = p.read_bytes()
        except OSError as exc:
            raise ValueError(f"{p} okunamadı ({type(exc).__name__}). Dosyanın okuma iznini düzeltin.") from exc
        result[p.name] = sha256(data.replace(b"\r\n", b"\n") if normalize else data).hexdigest()
    return result


def pack_digest(pack):
    return sha256("".join(f"{name}\0{pack[name]}\n" for name in sorted(pack)).encode("utf8")).hexdigest()


def known(pack):
    """Whether these files are a published package that nobody edited."""
    return pack in RELEASES or pack_digest(pack) in PUBLISHED.values()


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


def apply(vault, *, write=False, rollback=False):
    if vault.resolve(strict=True) != vault or not (vault/"beyin.py").is_file():
        raise ValueError("expected an absolute vault root")
    if inside(SOURCE, vault):
        # The installed copy would be compared with itself, and an edited skill would pass as unchanged.
        raise ValueError("run upgrade.py from the source checkout outside the vault")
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
    edited = [p.relative_to(vault).as_posix() for p, pack in found.items() if pack != current and not known(pack)]
    if edited:
        raise ValueError(
            f"unexpected installation: {', '.join(edited)} yayımlanmış bir Rüya paketine uymuyor. Dosyalarınız olduğu gibi duruyor. "
            "Düzenlemenizi korumak için .agents/skills, .claude/skills ve .kiro/skills altındaki ruya girişlerini kasanın dışına taşıyın. "
            + ("Sonra .ruya-backup-* klasöründeki özgün kopyayı elle yerine koyun." if rollback else
               "Sonra kur.py install --apply ile yeni paketi kurun ve düzenlemenizi ona yeniden uygulayın."))
    if not (waiting or held) or any(pack != originals[0] for pack in originals):
        raise ValueError("unexpected installation, inspect manually")
    old_pack = originals[0] if originals else None
    plan = []
    for target in waiting:
        source = SOURCE
        if rollback:
            backups = [p for p in target.parents[1].glob(".ruya-backup-*") if known(files(p))]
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
    try:
        print(json.dumps(apply(args.vault,write=args.apply,rollback=args.rollback)))
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"Yükseltme yapılmadı. {exc}")
