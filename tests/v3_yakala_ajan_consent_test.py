import unittest

from v3_yakala_helpers import yakala

class SkillConsentTest(unittest.TestCase):
    def test_requires_explicit_permission_for_each_action(self):
        skill = ' '.join(yakala.SKILL_MD.split())
        for instruction in ('yalniz kullanici acikca isterse', 'kendiliginden `--ajan`', '`ajan-gonder`',
                            '`ajan-toplu --gonder --plan`', '`--ses-isle`', '`--tani-servise-gonder`',
                            'kullanici istemeden bunlari calistirma', 'onizlemeyi kullaniciya goster'):
            self.assertIn(instruction, skill)
