from contextlib import closing
import importlib.util
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

def module():
    spec = importlib.util.spec_from_file_location("v3_skills", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m

class SkillsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name)/"vault"; self.vault.mkdir()
        self.state = Path(self.tmp.name)/"state"; self.state.mkdir()
    def write(self,side,name,text):
        p=self.vault/side/"skills"/name/"SKILL.md";p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding="utf-8",newline="\n");return p
    def test_import_and_copy_roundtrip(self):
        old=self.write(".claude","sample","original")
        m=module();self.assertEqual(m.sync_skills(self.vault,self.state,mode="copy")["conflicts"],[])
        canonical=self.vault/".agents/skills/sample/SKILL.md";self.assertEqual(canonical.read_text(),"original")
        old.write_text("user revision");m.sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(canonical.read_text(),"user revision")
    def test_two_sided_conflict_preserves_both(self):
        m=module();a=self.write(".agents","sample","one");m.sync_skills(self.vault,self.state,mode="copy")
        a.write_text("codex edit");b=self.vault/".claude/skills/sample/SKILL.md";b.write_text("claude edit")
        result=m.sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(result["conflicts"],["sample"]);self.assertEqual(a.read_text(),"codex edit");self.assertEqual(b.read_text(),"claude edit")
    def test_existing_conflict_not_overwritten(self):
        self.write(".agents","sample","a");self.write(".claude","sample","b")
        self.assertEqual(module().sync_skills(self.vault,self.state,mode="copy")["conflicts"],["sample"])
    def test_symlink_mode_single_store(self):
        self.write(".agents","sample","one")
        m=module();result=m.sync_skills(self.vault,self.state,mode="symlink")
        self.assertEqual(result['conflicts'], [])
        p=self.vault/".claude/skills/sample";self.assertTrue(p.is_dir())
        linked=p.is_symlink()
        (p/"SKILL.md").write_text("updated")
        if not linked:
            self.assertEqual(m.sync_skills(self.vault,self.state,mode="symlink")['conflicts'], [])
        self.assertEqual((self.vault/".agents/skills/sample/SKILL.md").read_text(),"updated")
    def test_symlink_permission_denial_falls_back_to_reconciled_copy(self):
        self.write(".agents","fallback","original")
        m=module()
        with patch.object(Path, 'symlink_to', side_effect=OSError('Synthetic symlink privilege denial')):
            result=m.sync_skills(self.vault,self.state,mode="symlink")
        self.assertEqual(result['conflicts'], [])
        target=self.vault/'.claude/skills/fallback'
        self.assertTrue(target.is_dir());self.assertFalse(target.is_symlink())
        (target/'SKILL.md').write_text('fallback edit')
        self.assertEqual(m.sync_skills(self.vault,self.state,mode="symlink")['conflicts'], [])
        self.assertEqual((self.vault/'.agents/skills/fallback/SKILL.md').read_text(),'fallback edit')
    def test_external_symlink_is_unmanaged_not_a_queue_blocking_conflict(self):
        outside=Path(self.tmp.name)/"external";outside.mkdir();(outside/"SKILL.md").write_text("PRIVATE_CANARY")
        p=self.vault/".claude/skills";p.mkdir(parents=True)
        try:(p/"external").symlink_to(outside,target_is_directory=True)
        except OSError:self.skipTest("symlink unavailable on host")
        result=module().sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(result["conflicts"],[]);self.assertEqual(result["unmanaged"],["external"])
        self.assertFalse((self.vault/".agents/skills/external").exists())

    def test_matching_external_symlinks_on_both_harnesses_are_unmanaged(self):
        outside=Path(self.tmp.name)/"external-dual";outside.mkdir();(outside/"SKILL.md").write_text("PRIVATE_CANARY")
        left=self.vault/".agents/skills";right=self.vault/".claude/skills";left.mkdir(parents=True);right.mkdir(parents=True)
        try:
            (left/"external").symlink_to(outside,target_is_directory=True)
            (right/"external").symlink_to(outside,target_is_directory=True)
        except OSError:self.skipTest("symlink unavailable on host")
        result=module().sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(result["conflicts"],[]);self.assertEqual(result["unmanaged"],["external"])

    def test_external_symlink_collision_remains_a_conflict(self):
        outside=Path(self.tmp.name)/"external-collision";outside.mkdir();(outside/"SKILL.md").write_text("PRIVATE_CANARY")
        left=self.vault/".agents/skills";left.mkdir(parents=True)
        try:(left/"sample").symlink_to(outside,target_is_directory=True)
        except OSError:self.skipTest("symlink unavailable on host")
        self.write(".claude","sample","managed")
        result=module().sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(result["conflicts"],["sample"]);self.assertEqual(result["unmanaged"],[])
    def test_non_skill_entries_are_unmanaged_not_conflicts(self):
        self.write(".agents","sample","one")
        (self.vault/".claude/skills").mkdir(parents=True,exist_ok=True)
        (self.vault/".claude/skills/LICENSE-upstream.txt").write_text("upstream license")
        shared=self.vault/".agents/skills/shared_utils";shared.mkdir(parents=True)
        (shared/"helper.py").write_text("pass")
        result=module().sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(result["conflicts"],[])
        self.assertEqual(result["unmanaged"],["LICENSE-upstream.txt","shared_utils"])
        self.assertEqual(result["synced"],["sample"])
        self.assertEqual((self.vault/".claude/skills/sample/SKILL.md").read_text(),"one")
        self.assertFalse((self.vault/".agents/skills/LICENSE-upstream.txt").exists())
        self.assertFalse((self.vault/".claude/skills/shared_utils").exists())

    def test_managed_skill_losing_skill_md_stays_a_conflict(self):
        self.write(".agents","sample","one")
        m=module();self.assertEqual(m.sync_skills(self.vault,self.state,mode="copy")["synced"],["sample"])
        for side in (".agents",".claude"):
            (self.vault/side/"skills/sample/SKILL.md").unlink()
            (self.vault/side/"skills/sample/leftover.txt").write_text("leftover")
        result=m.sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(result["conflicts"],["sample"]);self.assertEqual(result["unmanaged"],[])

    def test_explicit_import_preserves_assets_and_rejects_overwrite(self):
        source=Path(self.tmp.name)/"my-skill";source.mkdir();(source/"SKILL.md").write_text("synthetic skill")
        (source/"asset.txt").write_text("asset")
        m=module();m.import_skill(self.vault,self.state,source,mode="copy")
        self.assertEqual((self.vault/".agents/skills/my-skill/asset.txt").read_text(),"asset")
        with self.assertRaises(ValueError):m.import_skill(self.vault,self.state,source,mode="copy")

    def test_nested_asset_preserved(self):
        self.write(".agents","sample","one");asset=self.vault/".agents/skills/sample/scripts/a.py";asset.parent.mkdir();asset.write_text("pass")
        module().sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual((self.vault/".claude/skills/sample/scripts/a.py").read_text(),"pass")

    def test_skill_backup_placed_outside_skills_root_and_leaves_skills_clean(self):
        m = module()
        old = self.write(".claude", "sample", "version 1")
        m.sync_skills(self.vault, self.state, mode="copy")
        canonical = self.vault / ".agents/skills/sample/SKILL.md"
        self.assertEqual(canonical.read_text(), "version 1")

        canonical.write_text("version 2")
        m.sync_skills(self.vault, self.state, mode="copy")
        self.assertEqual((self.vault / ".claude/skills/sample/SKILL.md").read_text(), "version 2")

        # Verify .claude/skills contains no backup or staging folders
        claude_skills = [p.name for p in (self.vault / ".claude/skills").iterdir()]
        self.assertEqual(claude_skills, ["sample"])

        # Verify backup was safely placed in .claude/.skill-backups/
        backup_dir = self.vault / ".claude/.skill-backups"
        self.assertTrue(backup_dir.is_dir())
        backups = list(backup_dir.glob(".v3-backup-sample-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "SKILL.md").read_text(), "version 1")

    def test_parked_folders_from_older_releases_move_out_of_skills_roots(self):
        # Vaults synced before #157 hold backups and crashed stages inside the roots,
        # where Claude Code lists them as extra skills. The next sync moves them, intact.
        self.write(".agents","sample","v1");self.write(".claude","sample","v1")
        old=self.vault/".claude/skills/.v3-backup-sample-0123abcd";old.mkdir();(old/"SKILL.md").write_text("original")
        stale=self.vault/".agents/skills/.v3-skill-k2j3";stale.mkdir();(stale/"SKILL.md").write_text("half copy")
        result=module().sync_skills(self.vault,self.state,mode="copy")
        self.assertEqual(result["conflicts"],[])
        self.assertEqual(sorted(result["relocated_backups"]),[".v3-backup-sample-0123abcd",".v3-skill-k2j3"])
        for side in (".agents",".claude"):
            self.assertEqual([p.name for p in (self.vault/side/"skills").iterdir()],["sample"])
        self.assertEqual((self.vault/".claude/.skill-backups/.v3-backup-sample-0123abcd/SKILL.md").read_text(),"original")
        self.assertEqual((self.vault/".agents/.skill-backups/.v3-skill-k2j3/SKILL.md").read_text(),"half copy")
        self.assertEqual((self.vault/".claude/.skill-backups/.gitignore").read_text(),"*\n")
        self.assertNotIn("relocated_backups",module().sync_skills(self.vault,self.state,mode="copy"))

    def test_sync_prunes_state_after_full_removal_so_recreating_skill_syncs(self):
        m = module()
        self.write(".agents", "sample", "v1")
        self.assertEqual(m.sync_skills(self.vault, self.state, mode="copy")["synced"], ["sample"])
        for side in (".agents", ".claude", ".kiro"):
            shutil.rmtree(self.vault / side / "skills" / "sample")
        after_delete = m.sync_skills(self.vault, self.state, mode="copy")
        self.assertEqual(after_delete["conflicts"], [])
        self.assertEqual(after_delete["synced"], [])
        with closing(sqlite3.connect(self.state / "skills.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT name FROM skills").fetchall(), [])

        self.write(".agents", "sample", "v2")
        recreated = m.sync_skills(self.vault, self.state, mode="copy")
        self.assertEqual(recreated["conflicts"], [])
        self.assertEqual(recreated["synced"], ["sample"])
        for side in (".agents", ".claude", ".kiro"):
            self.assertEqual((self.vault / side / "skills/sample/SKILL.md").read_text(encoding="utf-8"), "v2")

    def backups(self):
        return [p for side in (".agents",".claude",".kiro") for p in (self.vault/side/".skill-backups").glob(".v3-backup-*")]

    def test_replace_skill_first_created_in_kiro(self):
        m = module()
        self.write(".kiro", "özet", "ilk")
        m.sync_skills(self.vault, self.state, mode="symlink")
        source = Path(self.tmp.name) / "özet"
        source.mkdir()
        (source / "SKILL.md").write_bytes(b"son")
        result = m.import_skill(self.vault, self.state, source, mode="symlink", replace=True)
        self.assertEqual(result["conflicts"], [])
        for side in (".agents", ".claude", ".kiro"):
            self.assertEqual((self.vault / side / "skills/özet/SKILL.md").read_bytes(), b"son")
        self.assertEqual({(p / "SKILL.md").read_bytes() for p in self.backups()}, {b"ilk"})

        # Stop the next update after the shared folder was installed. Follow doctor's advice.
        copy = m._copy
        def stop_after_copy(*args, **kwargs):
            copy(*args, **kwargs)
            raise KeyboardInterrupt

        (source / "SKILL.md").write_bytes(b"yeni")
        with patch.object(m, "_copy", stop_after_copy), self.assertRaises(KeyboardInterrupt):
            m.import_skill(self.vault, self.state, source, mode="symlink", replace=True)
        self.assertEqual(m.copies_behind(self.vault, self.state), ["özet"])
        self.assertEqual(m.sync_skills(self.vault, self.state)["conflicts"], [])
        self.assertEqual((self.vault / ".claude/skills/özet/SKILL.md").read_bytes(), b"yeni")

    def test_competing_replacements_report_only_their_own_backups(self):
        spec = importlib.util.spec_from_file_location("skills_cli", ROOT / "scripts/beyin_v3.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        skills = cli.load_skills()
        install = skills.import_skill
        initial, first, second = [Path(self.tmp.name) / label / "yazı" for label in ("ilk", "bir", "iki")]
        for folder in (initial, first, second):
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(folder.parent.name, encoding="utf-8")
        install(self.vault, self.state, initial, mode="copy")

        def finish_first(vault, state, source, **options):
            # The other agent finishes while this command is waiting to enter the mirror.
            install(vault, state, first, **options)
            return install(vault, state, source, **options)

        with patch.object(skills, "import_skill", finish_first):
            result, code = cli.main(["--vault", str(self.vault), "--state", str(self.state),
                                     "skill-import", "--source", str(second), "--replace"], return_result=True)
        self.assertEqual(code, 0, result)
        self.assertEqual(len(self.backups()), 6)
        previous = [(self.vault / row["backup"] / "SKILL.md").read_bytes() for row in result["overwritten"]]
        self.assertEqual(previous, [b"bir"] * 3)

    def test_replace_updates_one_skill_everywhere_and_keeps_the_old_copies(self):
        m=module()
        for mode in ("copy","symlink"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                self.vault=Path(tmp)/"vault";self.vault.mkdir();state=Path(tmp)/"state";new=Path(tmp)/"yeni/ornek";new.mkdir(parents=True)
                (new/"SKILL.md").write_text("bir");(new/"eski.txt").write_text("x")
                m.import_skill(self.vault,state,new,mode=mode);self.write(".agents","baska","dokunma");m.sync_skills(self.vault,state,mode=mode)
                # An edit made in the vault is mirrored first and must survive in the backup.
                self.write(".agents","ornek","bir, benim satırım")
                if mode=="copy":
                    with self.assertRaisesRegex(ValueError,"skill-sync"):m.import_skill(self.vault,state,new,mode=mode,replace=True)
                    self.assertEqual(self.backups(),[])
                m.sync_skills(self.vault,state,mode=mode);before=set(self.backups())
                (new/"SKILL.md").write_text("iki");(new/"eski.txt").rename(new/"yeni.txt")
                linked=(self.vault/".claude/skills/ornek").is_symlink()
                result=m.import_skill(self.vault,state,new,mode=mode,replace=True)
                self.assertEqual((result["conflicts"],result["synced"]),([],["baska","ornek"]))
                for side in (".agents",".claude",".kiro"):
                    folder=self.vault/side/"skills/ornek"
                    self.assertEqual({p.name:p.read_text() for p in folder.iterdir()},{"SKILL.md":"iki","yeni.txt":"x"})
                    self.assertEqual((self.vault/side/"skills/baska/SKILL.md").read_text(encoding="utf-8"),"dokunma")
                kept=set(self.backups())-before
                self.assertEqual(len(kept),1 if linked else 3)
                for backup in kept:self.assertEqual((backup/"SKILL.md").read_text(encoding="utf-8"),"bir, benim satırım")
                again=set(self.backups());m.import_skill(self.vault,state,new,mode=mode,replace=True)
                self.assertEqual(set(self.backups()),again)  # the same folder twice makes no backup
    def test_replace_refuses_a_missing_skill_and_the_ones_beyin_ships(self):
        m=module();source=Path(self.tmp.name)/"kaynak";source.mkdir();(source/"SKILL.md").write_text("iki")
        with self.assertRaisesRegex(ValueError,"kurulu bir skill yok"):m.import_skill(self.vault,self.state,source,replace=True)
        shipped=self.write(".agents","beyin","ürün")
        with self.assertRaisesRegex(ValueError,"beyin.py update"):m.import_skill(self.vault,self.state,source,name="beyin",replace=True)
        self.assertEqual((shipped.read_text(encoding="utf-8"),self.backups()),("ürün",[]))
    def test_replace_refuses_a_missing_copy_until_a_way_out_that_works(self):
        m=module();source=Path(self.tmp.name)/"ornek";source.mkdir();(source/"SKILL.md").write_text("iki")
        self.write(".claude","ornek","bir")  # only one side has it: a sync brings the others
        with self.assertRaisesRegex(ValueError,"skill-sync"):m.import_skill(self.vault,self.state,source,mode="copy",replace=True)
        m.sync_skills(self.vault,self.state,mode="copy")
        shutil.move(str(self.vault/".claude/skills/ornek"),str(Path(self.tmp.name)/"alinan"))
        with self.assertRaisesRegex(ValueError,"eksik"):m.import_skill(self.vault,self.state,source,mode="copy",replace=True)
        self.assertEqual((self.vault/".agents/skills/ornek/SKILL.md").read_text(),"bir")
        for side in (".agents",".kiro"):shutil.move(str(self.vault/side/"skills/ornek"),str(Path(self.tmp.name)/("alinan"+side)))
        self.assertEqual(m.import_skill(self.vault,self.state,source,mode="copy")["conflicts"],[])
        with self.assertRaisesRegex(ValueError,"adı ornek"):m.import_skill(self.vault,self.state,source,name="ORNEK",mode="copy",replace=True)
    def test_import_skill_after_full_removal_without_intermediate_sync_succeeds(self):
        m = module()
        src1 = Path(self.tmp.name) / "src-v1"
        src1.mkdir()
        (src1 / "SKILL.md").write_text("v1", encoding="utf-8", newline="\n")
        src2 = Path(self.tmp.name) / "src-v2"
        src2.mkdir()
        (src2 / "SKILL.md").write_text("v2", encoding="utf-8", newline="\n")

        first = m.import_skill(self.vault, self.state, src1, name="foo", mode="copy")
        self.assertEqual(first["conflicts"], [])
        self.assertEqual(first["synced"], ["foo"])
        for side in (".agents", ".claude", ".kiro"):
            shutil.rmtree(self.vault / side / "skills" / "foo")

        second = m.import_skill(self.vault, self.state, src2, name="foo", mode="copy")
        self.assertEqual(second["conflicts"], [])
        self.assertEqual(second["synced"], ["foo"])
        for side in (".agents", ".claude", ".kiro"):
            self.assertEqual((self.vault / side / "skills/foo/SKILL.md").read_text(encoding="utf-8"), "v2")

    def test_one_sided_removal_still_reports_conflict(self):
        m = module()
        self.write(".agents", "sample", "v1")
        self.assertEqual(m.sync_skills(self.vault, self.state, mode="copy")["synced"], ["sample"])
        shutil.rmtree(self.vault / ".claude/skills/sample")
        result = m.sync_skills(self.vault, self.state, mode="copy")
        self.assertEqual(result["conflicts"], ["sample"])
        self.assertEqual(result["synced"], [])
        self.assertFalse((self.vault / ".claude/skills/sample").exists())

    def mirrored(self, side, name, text):
        """A skill made at one root and linked to the others by symlink mode; skipped where links are not allowed."""
        self.write(side, name, text)
        self.assertIn(name, module().sync_skills(self.vault, self.state, mode="symlink")["synced"])
        if not (self.vault / ".kiro/skills" / name).is_symlink():
            self.skipTest("symlink unavailable on host")

    def test_a_dead_mirror_link_is_not_a_copy_of_a_deleted_skill(self):
        m = module()
        self.mirrored(".claude", "fatura", "v1")  # .agents got a copy, .kiro a link to the Claude folder
        shutil.rmtree(self.vault / ".claude/skills/fatura")
        self.assertEqual(m.sync_skills(self.vault, self.state, mode="symlink")["conflicts"], ["fatura"])
        self.assertEqual((self.vault / ".agents/skills/fatura/SKILL.md").read_text(encoding="utf-8"), "v1")
        shutil.rmtree(self.vault / ".agents/skills/fatura")
        self.assertEqual(m.sync_skills(self.vault, self.state, mode="symlink")["conflicts"], [])
        self.assertEqual([p.name for p in self.vault.glob(".*/skills/*") if not p.name.startswith(".")], [])
        # The name is free again and the new skill reaches every client.
        self.write(".claude", "fatura", "v2")
        self.assertEqual(m.sync_skills(self.vault, self.state, mode="symlink")["synced"], ["fatura"])
        for side in (".agents", ".kiro"):
            self.assertEqual((self.vault / side / "skills/fatura/SKILL.md").read_text(encoding="utf-8"), "v2")

    def test_deleting_the_linked_original_leaves_no_conflict_behind(self):
        self.mirrored(".agents", "fatura", "v1")  # Claude and Kiro hold only links
        shutil.rmtree(self.vault / ".agents/skills/fatura")
        result = module().sync_skills(self.vault, self.state, mode="symlink")
        self.assertEqual((result["conflicts"], result["unmanaged"]), ([], []))

    def test_an_import_can_take_the_name_a_dead_mirror_link_held(self):
        self.mirrored(".agents", "fatura", "v1")
        shutil.rmtree(self.vault / ".agents/skills/fatura")
        source = Path(self.tmp.name) / "fatura"
        source.mkdir()
        (source / "SKILL.md").write_text("v2", encoding="utf-8", newline="\n")
        self.assertEqual(module().import_skill(self.vault, self.state, source, mode="symlink")["synced"], ["fatura"])

    def test_only_the_dead_link_of_a_recorded_skill_is_removed(self):
        self.mirrored(".agents", "canli", "v1")
        self.mirrored(".agents", "tasinan", "v1")
        root = self.vault / ".claude/skills"
        (root / "tasinan").unlink()
        (root / "tasinan").symlink_to("../../belgeler/tasinan")  # the person's own link, dead for now
        (root / "kayitsiz").symlink_to("../../.agents/skills/kayitsiz")  # no sync here wrote this one
        result = module().sync_skills(self.vault, self.state, mode="symlink")
        self.assertEqual((result["conflicts"], result["unmanaged"]), (["tasinan"], ["kayitsiz"]))
        self.assertTrue(all((root / name).is_symlink() for name in ("canli", "tasinan", "kayitsiz")))

    def test_failed_reimport_preserves_the_previous_state_row(self):
        m = module()
        source = Path(self.tmp.name) / "source"
        source.mkdir()
        (source / "SKILL.md").write_text("skill", encoding="utf-8", newline="\n")
        m.import_skill(self.vault, self.state, source, mode="copy")
        for side in (".agents", ".claude", ".kiro"):
            shutil.rmtree(self.vault / side / "skills/source")

        db_path = self.state / "skills.sqlite3"
        with closing(sqlite3.connect(db_path)) as db:
            before = db.execute("SELECT name, hash FROM skills").fetchall()
        with patch.object(m, "_copy", side_effect=OSError("simulated copy failure")):
            with self.assertRaisesRegex(OSError, "simulated copy failure"):
                m.import_skill(self.vault, self.state, source, mode="copy")
        self.assertFalse((self.vault / ".agents/skills/source").exists())
        with closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(db.execute("SELECT name, hash FROM skills").fetchall(), before)

    def test_competing_import_cannot_erase_the_winners_state(self):
        m = module()
        source = Path(self.tmp.name) / "source"
        source.mkdir()
        (source / "SKILL.md").write_text("skill", encoding="utf-8", newline="\n")
        m.import_skill(self.vault, self.state, source, mode="copy")
        for side in (".agents", ".claude", ".kiro"):
            shutil.rmtree(self.vault / side / "skills/source")

        connect = sqlite3.connect
        winner = []

        def connect_after_winner(*args, **kwargs):
            with patch.object(sqlite3, "connect", connect):
                winner.append(m.import_skill(self.vault, self.state, source, mode="copy"))
            return connect(*args, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=connect_after_winner):
            with self.assertRaises(ValueError):
                m.import_skill(self.vault, self.state, source, mode="copy")
        self.assertEqual(winner[0]["synced"], ["source"])
        shutil.rmtree(self.vault / ".claude/skills/source")
        self.assertEqual(m.sync_skills(self.vault, self.state, mode="copy")["conflicts"], ["source"])

    def test_sync_keeps_state_when_a_case_alias_still_resolves(self):
        self.write(".agents", "sample", "skill")
        root = self.vault / ".agents/skills"
        if not (root / "SAMPLE").is_dir():
            self.skipTest("requires a case-insensitive filesystem")
        m = module()
        m.sync_skills(self.vault, self.state, mode="copy")
        (root / "sample").rename(root / "intermediate")
        (root / "intermediate").rename(root / "SAMPLE")
        (root / "SAMPLE/SKILL.md").unlink()
        for side in (".claude", ".kiro"):
            shutil.rmtree(self.vault / side / "skills/sample")

        result = m.sync_skills(self.vault, self.state, mode="copy")
        self.assertEqual(result["conflicts"], ["sample"])
        self.assertEqual(result["unmanaged"], [])
        with closing(sqlite3.connect(self.state / "skills.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT name FROM skills").fetchall(), [("sample",)])

    def test_case_rename_cannot_recreate_a_removed_claude_mirror(self):
        self.write(".agents", "sample", "skill")
        if not (self.vault / ".agents/skills/SAMPLE").is_dir():
            self.skipTest("requires a case-insensitive filesystem")
        m = module()
        m.sync_skills(self.vault, self.state, mode="copy")
        claude = self.vault / ".claude/skills/sample"
        shutil.rmtree(claude)
        for side in (".agents", ".kiro"):
            root = self.vault / side / "skills"
            (root / "sample").rename(root / "intermediate")
            (root / "intermediate").rename(root / "SAMPLE")

        result = m.sync_skills(self.vault, self.state, mode="copy")
        self.assertEqual(result["conflicts"], ["sample"])
        self.assertEqual(result["synced"], [])
        self.assertFalse(claude.exists())
        with closing(sqlite3.connect(self.state / "skills.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT name FROM skills").fetchall(), [("sample",)])

    def test_case_rename_of_all_copies_keeps_one_state_row(self):
        self.write(".agents", "sample", "skill")
        if not (self.vault / ".agents/skills/SAMPLE").is_dir():
            self.skipTest("requires a case-insensitive filesystem")
        m = module()
        m.sync_skills(self.vault, self.state, mode="copy")
        for side in (".agents", ".claude", ".kiro"):
            root = self.vault / side / "skills"
            (root / "sample").rename(root / "intermediate")
            (root / "intermediate").rename(root / "SAMPLE")
        edited = self.vault / ".claude/skills/SAMPLE/SKILL.md"
        edited.write_text("edited", encoding="utf-8", newline="\n")

        result = m.sync_skills(self.vault, self.state, mode="copy")
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(result["synced"], ["sample"])
        for side in (".agents", ".claude", ".kiro"):
            root = self.vault / side / "skills"
            self.assertEqual([path.name for path in root.iterdir()], ["SAMPLE"])
            self.assertEqual((root / "SAMPLE/SKILL.md").read_text(encoding="utf-8"), "edited")
        with closing(sqlite3.connect(self.state / "skills.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT name FROM skills").fetchall(), [("sample",)])

    def test_sync_refuses_linked_state_database_before_pruning(self):
        m = module()
        self.write(".agents", "sample", "skill")
        m.sync_skills(self.vault, self.state, mode="copy")
        db_path = self.state / "skills.sqlite3"
        outside = db_path.replace(Path(self.tmp.name) / "outside.sqlite3")
        try:
            db_path.symlink_to(outside)
        except OSError:
            self.skipTest("symlink unavailable on host")
        for side in (".agents", ".claude", ".kiro"):
            shutil.rmtree(self.vault / side / "skills/sample")

        with self.assertRaisesRegex(ValueError, "skill state database must not be a symlink"):
            m.sync_skills(self.vault, self.state, mode="copy")
        with closing(sqlite3.connect(outside)) as db:
            self.assertEqual(db.execute("SELECT name FROM skills").fetchall(), [("sample",)])

if __name__ == "__main__":unittest.main()
