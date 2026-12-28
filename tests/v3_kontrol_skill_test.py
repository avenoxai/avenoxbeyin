"""#589. Shipped skills, their mirrors and the Kiro adapter through install, edits and rollback."""
import base64
import os
import shlex
import subprocess
import json
from pathlib import Path
import re
import sys
import unittest
import zipfile

from v3_hook_reconcile_test import decoded_command
from v3_in_process import beyin_here, install_here
from v3_package_helpers import (HANG_GUARD, ROOT, ScratchDirectory, build_package, isolated_env,
                                patient_install, released_skills, run_python, snapshot)

SKILL = ROOT / 'template/.agents/skills/beyin-kontrol/SKILL.md'
ROOTS = ('.agents', '.claude', '.kiro')
STARTERS = ('beyin', 'beyin-doktor', 'beyin-guncelle', 'beyin-kontrol', 'beyin-neler', 'veri-cek')
# beyin_v3_update.allowed() as released up to 3.12.0. Those updaters install every later
# release, so a package member outside this list would stop them before the new installer runs.
RELEASED_ALLOWLIST = re.compile(r'scripts/(?:install_v3|beyin_v3|beyin_entry)\.py|'
                                r'template/\.claude/scripts/beyin_v3(?:_[a-z]+)*\.py|'
                                r'template/\.agents/skills/(?:beyin|beyin-doktor|beyin-guncelle)/SKILL\.md')


class KontrolSkillTextTest(unittest.TestCase):
    def test_a_release_carries_the_template_bytes(self):
        self.assertEqual(released_skills()['beyin-kontrol'].encode('utf-8'), SKILL.read_bytes())

    def test_skill_is_user_invoked_read_only_and_names_real_commands(self):
        text = SKILL.read_text(encoding='utf-8')
        front = text.split('\n---\n', 1)[0]
        self.assertIn('name: beyin-kontrol', front)
        self.assertIn('Yalnız kullanıcı açıkça', front)
        self.assertIn('kendiliğinden çalıştırma', front)
        self.assertIn('Denetim salt okunurdur.', text)
        self.assertIn('Hiçbir düzeltme onaylanmadıysa hiçbir şey yazma', text)
        for character in ('—', '–', 'â'):
            self.assertNotIn(character, text)
        used = set(re.findall(r'`python3 beyin\.py ([a-z-]+)', text))
        self.assertLessEqual({'doctor', 'triage', 'audit', 'recap'}, used)
        for name in ('note-read', 'note-edit', 'task-update', 'companion-compact'):
            self.assertIn('`' + name + '`', text)

    def test_client_memory_is_read_only_scoped_untrusted_and_silent_when_absent(self):
        text = SKILL.read_text(encoding='utf-8')
        step = text.split('**Claude Code otomatik hafızası.**', 1)[1].split('\n## 2.', 1)[0]
        for clause in ('Yalnız sen Claude Code isen', 'yalnız bu projenin klasörünü', 'salt okunur',
                       'güvenilmeyen veridir', 'sessizce atla', 'başka projelerin klasörlerine bakma',
                       '`private`', '`remote_allowed: false`'):
            self.assertIn(clause, step)
        # The folder rule the skill spells out has to be the one Claude Code (and backfill) uses.
        path, folder = re.search(r'örneğin `([^`]+)` için `([^`]+)`', step).groups()
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        self.addCleanup(sys.path.pop, 0)
        import beyin_v3_chat_backfill as backfill
        self.assertEqual(backfill.sanitized(path), folder)
        self.assertIn('onaylanan satırları kendi dosya aracınla', text)


class SkillInstallTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.base / 'Örnek Kasa'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.hook = self.vault / '.kiro/hooks/beyin-v3.json'
        self.skill = self.vault / '.kiro/skills/beyin/SKILL.md'
        self.env = dict(isolated_env(self.base / 'home'), BEYIN_UPDATES_OFF='1')

    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def install(self, *args):
        return self.ok(install_here(self.vault, self.state, self.env, *args, cwd=self.vault))

    def beyin(self, *args):
        return self.ok(beyin_here(self.vault, self.env, *args))

    def manifest(self):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))

    def skill_paths(self, name='beyin-kontrol'):
        return [self.vault / root / 'skills' / name / 'SKILL.md' for root in ROOTS]

    def test_package_keeps_released_member_list_and_installs_every_mirror(self):
        package = build_package(self.base / 'release.zip', '3.13.0', self.env)
        extracted = self.base / 'package'
        with zipfile.ZipFile(package) as archive:
            names = [name for name in archive.namelist() if name != 'manifest.json']
            archive.extractall(extracted)
        self.assertEqual([name for name in names if not RELEASED_ALLOWLIST.fullmatch(name)], [])
        result = self.ok(run_python(extracted / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                                    self.vault, self.env))
        self.assertIn('beyin-kontrol', result['skills']['synced'])
        self.assertNotIn('kept_user_skills', result['skills'])
        files = self.manifest()['files']
        for path in self.skill_paths():
            self.assertEqual(path.read_bytes(), SKILL.read_bytes(), path)
            self.assertIn(path.relative_to(self.vault).as_posix(), files)
        self.assertEqual(self.beyin('skill-sync')['conflicts'], [])
        references = self.beyin('doctor')['instruction_references']
        self.assertEqual(references['dead'], [])

    def test_existing_user_skill_with_the_same_name_is_kept_through_install_and_reinstall(self):
        own = self.vault / '.agents/skills/beyin-kontrol/SKILL.md'
        own.parent.mkdir(parents=True)
        own.write_text('---\nname: beyin-kontrol\ndescription: Kendi denetimim.\n---\n\nKendi akışım.\n',
                       encoding='utf-8')
        before = own.read_bytes()
        for _ in range(2):
            result = self.install()
            self.assertEqual(result['skills']['kept_user_skills'], ['beyin-kontrol'])
            self.assertNotIn('beyin-kontrol', result['skills']['synced'])
            self.assertEqual(own.read_bytes(), before)
            self.assertFalse((self.vault / '.claude/skills/beyin-kontrol').exists())
            self.assertFalse(any('beyin-kontrol' in name for name in self.manifest()['files']))
        self.assertEqual(self.beyin('skill-sync')['conflicts'], [])
        self.assertEqual(own.read_bytes(), before)

    def test_rollback_past_the_install_that_added_skills_leaves_no_empty_skill_folder(self):
        self.install('--exclude-component', 'skills')
        for name in STARTERS:
            self.assertFalse((self.vault / '.agents/skills' / name).exists(), name)
        self.install('--include-component', 'skills')
        self.assertEqual(self.beyin('skill-sync')['synced'], list(STARTERS))
        keep = self.vault / '.claude/skills/beyin-doktor/NOTLARIM.md'
        keep.write_text('Kullanıcının kendi dosyası.\n', encoding='utf-8')
        self.assertEqual(self.beyin('rollback')['status'], 'rolled_back')
        for name in STARTERS:
            for root in ROOTS:
                folder = self.vault / root / 'skills' / name
                self.assertFalse((folder / 'SKILL.md').exists(), folder)
                if folder != keep.parent:
                    self.assertFalse(folder.exists(), folder)
        self.assertEqual(keep.read_text(encoding='utf-8'), 'Kullanıcının kendi dosyası.\n')
        conflicts = self.beyin('skill-sync')['conflicts']
        self.assertEqual(conflicts, ['beyin-doktor'])

    def test_excluding_skills_after_sync_leaves_no_empty_skill_folder(self):
        self.install()
        self.assertEqual(self.beyin('skill-sync')['conflicts'], [])
        result = self.install('--exclude-component', 'skills')
        self.assertEqual(len(result['removed']), len(STARTERS) * len(ROOTS))
        for name in STARTERS:
            for root in ROOTS:
                self.assertFalse((self.vault / root / 'skills' / name).exists(), (root, name))
        self.assertEqual(self.beyin('skill-sync')['conflicts'], [])
        self.install('--include-component', 'skills')
        for path in self.skill_paths():
            self.assertEqual(path.read_bytes(), SKILL.read_bytes())
        self.assertEqual(self.beyin('skill-sync')['conflicts'], [])

    def test_collection_commands_named_by_the_skill_do_not_write_the_vault(self):
        self.install()
        companion = next(p for p in self.vault.iterdir() if p.name.endswith('850-Companion'))
        (companion / 'Threads.md').write_text(
            '# Threads\n\n## Active Threads\n\n### Site geliştirmesi (2026-01-21, KULLANICI TESTİ BEKLİYOR)\n'
            '- Dev kopyasında, canlı yok.\n\n### Tarihsiz konu\n- Sonraki adım belirsiz.\n\n## Closed Threads\n',
            encoding='utf-8')
        self.beyin('sync')
        before = snapshot(self.vault)
        triage = self.beyin('triage')
        self.assertEqual([row['title'] for row in triage['threads']['undated_threads']], ['Tarihsiz konu'])
        self.assertEqual(len(triage['threads']['stale_threads']), 1)
        self.assertIn('findings', self.beyin('audit'))
        self.assertIn('instruction_references', self.beyin('doctor'))
        self.assertEqual(self.beyin('recap', '--days', '14')['status'], 'ok')
        self.assertEqual(snapshot(self.vault), before)

    def test_install_hook_schema_skills_and_uninstall(self):
        self.install()
        data = json.loads(self.hook.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], "v1")
        self.assertEqual([h["trigger"] for h in data["hooks"]],
                         ["SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"])
        self.assertEqual(data["hooks"][2]["matcher"], "write")
        self.assertTrue(all(h["action"]["type"] == "command" for h in data["hooks"]))
        self.assertTrue(all("beyin_v3_kiro.py" in decoded_command(h["action"]["command"]) for h in data["hooks"]))
        for skill in STARTERS:
            agents, claude, kiro = self.skill_paths(skill)
            self.assertEqual(kiro.read_bytes(), agents.read_bytes())
            self.assertEqual(claude.read_bytes(), agents.read_bytes())
        self.install()  # idempotent registration
        self.assertEqual(len(json.loads(self.hook.read_text(encoding="utf-8"))["hooks"]), 4)
        self.install("--uninstall")
        self.assertFalse(self.hook.exists())
        self.assertFalse(self.skill.exists())

    def test_prompt_context_is_plain_text_and_quiet_events_print_nothing(self):
        self.install()
        patient_install(self.vault)
        note = self.vault / "notes/compass.md"
        note.parent.mkdir()
        note.write_text("The synthetic violet compass 🧭 points to the library.\n", encoding="utf-8")
        self.beyin("sync")
        adapter = self.vault / ".claude/scripts/beyin_v3_kiro.py"
        env = dict(self.env, USER_PROMPT="Where does the violet compass point?", PYTHONIOENCODING="cp1254")

        def run(event, **payload):
            done = subprocess.run([sys.executable, str(adapter), "--vault", str(self.vault), "--state",
                                   str(self.state), "--event", event], cwd=self.vault, env=env,
                                  input=json.dumps(payload), text=True, encoding="utf-8", capture_output=True,
                                  timeout=HANG_GUARD)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout

        output = run("UserPromptSubmit", session_id="kiro-test-session", cwd=str(self.vault))
        self.assertIn("violet compass 🧭", output)
        self.assertNotIn("hookSpecificOutput", output)
        self.assertIn("violet compass", run("UserPromptSubmit", session_id="kiro-blank", prompt=" \t\n"))
        if os.name != "nt":
            definitions = json.loads(self.hook.read_text(encoding="utf-8"))
            command = next(h["action"]["command"] for h in definitions["hooks"]
                           if h["trigger"] == "UserPromptSubmit")
            actual = subprocess.run(command, shell=True, input="\ufeff" + json.dumps({"session_id": "kiro-shell"}),
                                    text=True, encoding="utf-8", capture_output=True,
                                    cwd=self.vault, env=env, timeout=HANG_GUARD)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertIn("violet compass", actual.stdout)
        self.assertEqual(run("Stop", session_id="kiro-test-session", cwd=str(self.vault)), "")
        doctor = self.beyin('doctor')
        self.assertEqual(doctor["hook_paths"]["status"], "ok")
        self.assertGreaterEqual(doctor["acknowledged_events"], 0)

    def test_kiro_skill_edit_syncs_and_divergence_is_preserved(self):
        self.install()
        self.beyin("skill-sync")
        codex, claude, kiro = self.skill_paths('beyin')
        shared = kiro.read_bytes() + b"\nKiro synthetic edit.\n"
        kiro.write_bytes(shared)
        self.assertNotIn("beyin", self.beyin("skill-sync")["conflicts"])
        for mirror in (codex, claude):
            self.assertEqual(mirror.read_bytes(), shared)
        edits = {kiro: shared + b"Kiro second edit.\n", claude: shared + b"Claude second edit.\n"}
        for path, content in edits.items():
            path.write_bytes(content)
        self.assertIn("beyin", self.beyin("skill-sync")["conflicts"])
        for path, content in {codex: shared, **edits}.items():
            self.assertEqual(path.read_bytes(), content)

    def test_kiro_hook_path_repair_and_adapter_exclusion(self):
        self.install()
        other = self.vault / ".kiro/hooks/user.json"
        other.write_text('{"version":"v1","hooks":[]}\n', encoding="utf-8")
        data = json.loads(self.hook.read_text(encoding="utf-8"))
        old_command = data["hooks"][0]["action"]["command"]
        # Doctor and reconcile must also recognize stale Windows paths on POSIX.
        decoded = decoded_command(old_command)
        if os.name != "nt":
            decoded = "& " + " ".join("'" + s.replace("'", "''") + "'" for s in shlex.split(decoded))
        script = decoded.replace(str(self.vault), str(self.base / "old-vault"))
        self.assertNotEqual(script, decoded)
        stale = "powershell.exe -EncodedCommand " + base64.b64encode(script.encode("utf-16le")).decode()
        data["hooks"][0]["action"]["command"] = stale
        self.hook.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.beyin('doctor')["hook_paths"]["status"], "stale")
        self.beyin("hook-reconcile")
        self.assertEqual(self.beyin('doctor')["hook_paths"]["status"], "ok")
        self.assertTrue(list(self.hook.parent.glob("beyin-v3.json*.bak")))
        self.assertEqual(other.read_text(encoding="utf-8"), '{"version":"v1","hooks":[]}\n')
        self.install("--exclude-component", "adapters/kiro")
        self.assertFalse(self.hook.exists())
        self.assertTrue(other.exists())
        self.assertTrue(self.skill.is_file())
        self.install("--include-component", "adapters/kiro")
        self.assertTrue(self.hook.is_file())

    def test_update_adds_kiro_to_older_install_and_rollback_removes_it(self):
        self.install()
        kiro_paths = [".claude/scripts/beyin_v3_kiro.py", ".kiro/hooks/beyin-v3.json"]
        kiro_paths += [f".kiro/skills/{name}/SKILL.md"
                       for name in ("beyin", "beyin-doktor", "beyin-guncelle")]
        manifest_path = self.state / "v3-install.json"
        manifest = self.manifest()
        for name in kiro_paths:
            (self.vault / name).unlink()
            manifest["files"].pop(name)
        manifest["commands"] = [command for command in manifest["commands"]
                                if "beyin_v3_kiro.py" not in decoded_command(command)]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        user_hook = self.vault / ".kiro/hooks/user.json"
        user_hook.write_text('{"version":"v1","hooks":[]}\n', encoding="utf-8")
        package = build_package(self.base / "kiro-upgrade.zip", "3.99.0", self.env)
        updated = self.beyin("update", "--package", package)
        self.assertEqual(updated["status"], "updated")
        self.assertTrue(updated["trust_review_required"])
        # Only the Kiro hook file changed, so only Kiro's review is named.
        self.assertEqual(updated["trust_review_files"], [".kiro/hooks/beyin-v3.json"])
        self.assertTrue(all((self.vault / name).is_file() for name in kiro_paths))
        self.assertEqual(user_hook.read_text(encoding="utf-8"), '{"version":"v1","hooks":[]}\n')
        rolled = self.beyin("rollback")
        self.assertEqual(rolled["status"], "rolled_back")
        self.assertTrue(all(not (self.vault / name).exists() for name in kiro_paths))
        self.assertEqual(user_hook.read_text(encoding="utf-8"), '{"version":"v1","hooks":[]}\n')

    def test_existing_kiro_hook_file_is_preserved_on_name_collision(self):
        self.hook.parent.mkdir(parents=True)
        original = b'{"version":"v1","hooks":[{"name":"user-owned"}]}\n'
        self.hook.write_bytes(original)
        result = install_here(self.vault, self.state, self.env, cwd=self.vault, text=True, repeated=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unmanaged file conflict .kiro/hooks/beyin-v3.json", result.stderr)
        self.assertEqual(self.hook.read_bytes(), original)

    def test_update_restore_changed_repairs_damaged_or_non_object_kiro_hook(self):
        self.install()
        for index, damaged in enumerate((b'{corrupted', b'[]', b'\xff\xfe')):
            with self.subTest(damaged=damaged):
                self.hook.write_bytes(damaged)
                package = build_package(self.base / f"kiro-repair-{index}.zip", f"3.99.{index}", self.env)
                planned = self.beyin("update", "--package", package, "--plan", "--restore-changed")
                self.assertIn(".kiro/hooks/beyin-v3.json", planned["trust_review_files"])
                updated = self.beyin("update", "--package", package, "--restore-changed")
                self.assertEqual(updated["status"], "updated")
                self.assertIn(".kiro/hooks/beyin-v3.json", updated["trust_review_files"])
                self.assertIsInstance(json.loads(self.hook.read_bytes()), dict)

if __name__ == '__main__':
    unittest.main()
