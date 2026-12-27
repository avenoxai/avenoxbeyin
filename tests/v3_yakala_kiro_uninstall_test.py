from v3_yakala_kur_links_test import InstallCase, yakala
import beyin_v3_skills as skills_module

class YakalaKiroUninstallTest(InstallCase):
    def setUp(self):
        super().setUp()
        self.kur()

    def test_yakala_uninstall_cleans_kiro_mirror_without_skill_conflict(self):
        synced = skills_module.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(synced['conflicts'], [], synced)
        self.assertIn('beyin-yakala', synced['synced'])
        kiro_skill = self.vault / '.kiro/skills/beyin-yakala/SKILL.md'
        self.assertTrue(kiro_skill.is_file())

        removed = yakala.uninstall(self.vault, self.state)
        self.assertIn('.kiro/skills/beyin-yakala', removed['kaldirilan'])
        self.assertFalse(kiro_skill.exists())

        after = skills_module.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(after['conflicts'], [], after)
        self.assertNotIn('beyin-yakala', after['synced'])

    def test_yakala_uninstall_preserves_user_owned_kiro_skill_without_marker(self):
        kiro_skill = self.vault / '.kiro/skills/beyin-yakala/SKILL.md'
        kiro_skill.parent.mkdir(parents=True, exist_ok=True)
        custom = '---\nname: beyin-yakala\n---\nUser customized skill\n'
        kiro_skill.write_text(custom, encoding='utf-8')

        removed = yakala.uninstall(self.vault, self.state)
        self.assertNotIn('.kiro/skills/beyin-yakala', removed['kaldirilan'])
        self.assertEqual(kiro_skill.read_text(encoding='utf-8'), custom)

    def test_kur_saves_an_edited_skill_before_replacing_it(self):
        skill = self.vault / '.agents/skills/beyin-yakala/SKILL.md'
        stock = skill.read_bytes()
        self.assertNotIn('skill_yedegi', self.kur())
        edited = stock + '\nÖnce kitap notlarımı işle.\n'.encode()
        skill.write_bytes(edited)
        result = self.kur()
        self.assertEqual(skill.read_bytes(), stock)
        backups = list(self.vault.glob('.agents/.skill-backups/*/SKILL.md'))
        self.assertEqual([backup.read_bytes() for backup in backups], [edited])
        self.assertEqual(result['skill_yedegi'], [backups[0].relative_to(self.vault).as_posix()])
