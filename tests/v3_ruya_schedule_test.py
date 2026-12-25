"""Run the Windows installer against a temporary home and an in-memory task scheduler."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env


PACKAGE = Path(__file__).resolve().parents[1] / "extras/ruya"
HARNESS = r"""
param($Exe, $Existing, [switch]$Apply, [switch]$Disable, [switch]$Enable)
$ErrorActionPreference = 'Stop'
Import-Module Microsoft.PowerShell.Management, Microsoft.PowerShell.Utility
$PSModuleAutoLoadingPreference = 'None'
Set-Variable -Name HOME -Value $PSScriptRoot -Scope Global -Force
function Get-ScheduledTask($TaskName) {
    if (!$Existing -or $TaskName -notin 'Beyin-Ruya-Weekly', 'Beyin-Ruya-Monthly') { return }
    if ($TaskName -eq 'Beyin-Ruya-Monthly' -and $Existing -ne 'elsewhere') { return }
    $argsText = '-E -s -B -X utf8 "' + $HOME + '\auto\runner.py" run ' + $TaskName.Substring(11).ToLower()
    if ($Existing -eq 'elsewhere' -and $TaskName -eq 'Beyin-Ruya-Weekly') { $argsText = $argsText.Replace($HOME, 'C:\elsewhere') }
    if ($Existing -eq 'foreign') { $argsText += ' extra' }
    if ($Existing -eq 'changedcase') { $argsText = $argsText.Replace('-B', '-b') }
    $action = @{Arguments=$argsText; Execute=$Exe; WorkingDirectory=$HOME}
    [pscustomobject]@{TaskName=$TaskName; State='Disabled'; Actions=@($action)}
}
function New-ScheduledTaskSettingsSet([switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries) {
    "battery $AllowStartIfOnBatteries $DontStopIfGoingOnBatteries" | Out-Host
}
function New-ScheduledTaskPrincipal {}
function New-ScheduledTaskTrigger {}
function New-ScheduledTaskAction($Execute) { "action $Execute" | Out-Host }
function Register-ScheduledTask($TaskName) { "register $TaskName" }
function Disable-ScheduledTask($InputObject) { "disable $($InputObject.TaskName)" }
function Enable-ScheduledTask($InputObject) { "enable $($InputObject.TaskName)" }
$opts = @{Python=$Exe; Apply=$Apply; Disable=$Disable}
if ($Enable) { $opts.Enable = $true }
if ($Disable) { $opts.Python = "$HOME\missing.exe" }
& "$HOME\schedule.ps1" @opts
"""


class Settings(unittest.TestCase):
    def test_tasks_run_on_battery_and_without_a_console(self):
        # New-ScheduledTaskSettingsSet neither starts a task on battery nor keeps one running by default.
        text = (PACKAGE/"schedule.ps1").read_text("utf8")
        call = text[text.index("New-ScheduledTaskSettingsSet"):text.index("$owner =")]
        self.assertIn("-AllowStartIfOnBatteries", call)
        self.assertIn("-DontStopIfGoingOnBatteries", call)
        self.assertIn("New-ScheduledTaskAction -Execute $quiet ", text)


@unittest.skipUnless(sys.platform == "win32", "Windows Task Scheduler")
class Schedule(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sample skill ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        shutil.copy(PACKAGE/"schedule.ps1", self.root)
        (self.root/"harness.ps1").write_text(HARNESS, encoding="ascii")
        (self.root/"kur.py").write_text("import sys\nassert sys.argv[1:] == ['check']\n")
        self.settings = self.root/".ruya/settings.json"
        self.settings.parent.mkdir()
        self.cfg = dict(version="0.6.0", skill=str(self.root), trial=str(self.root/"trial"),
                        astra=True, weekly=True, monthly=False, research=False, continuous=False)
        self.save()

    def save(self):
        self.settings.write_text(json.dumps(self.cfg), encoding="utf8")

    def schedule(self, *flags, fail=False):
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(self.root/"harness.ps1"), sys.executable, *flags],
            env=inherited_env(RUYA_CONFIG=""), cwd=self.root, capture_output=True, timeout=30)
        output = (result.stdout + result.stderr).decode("utf8", "replace")
        self.assertEqual(result.returncode == 0, not fail, output)
        return output

    def test_one_week_research_does_not_block_periods(self):
        self.cfg.update(research=True, monthly=True)
        self.save()
        preview = self.schedule()
        self.assertNotIn("register", preview)
        self.assertNotIn("Research", preview)
        output = self.schedule("-Apply")
        self.assertIn("register Beyin-Ruya-Weekly", output)
        self.assertIn("register Beyin-Ruya-Monthly", output)
        self.assertIn("battery True True", output)
        quiet = Path(sys.executable).with_name("pythonw.exe")
        self.assertIn(f"action {quiet if quiet.is_file() else sys.executable}", output)
        self.assertNotIn("Research", output)

    def test_check_cannot_expand_plan_or_keep_revoked_permissions(self):
        self.cfg.update(research=True, continuous=True)
        self.save()
        trial = Path(self.cfg["trial"])
        trial.mkdir()
        (trial/"window.json").write_text(json.dumps(dict(continuous=True, interval_hours=48, start=1800000000)))
        self.assertIn("register Beyin-Ruya-Research", self.schedule("-Apply"))
        (self.root/"kur.py").write_text(
            "import json, pathlib\np = pathlib.Path('.ruya/settings.json')\n"
            "cfg = json.loads(p.read_bytes())\ncfg.update(continuous=False, weekly=False, monthly=True)\n"
            "p.write_text(json.dumps(cfg))\n")
        self.assertNotIn("register", self.schedule("-Apply"))
        self.save()
        self.assertNotIn("enable ", self.schedule("own", "-Enable", "-Apply"))

    def test_disable_needs_no_settings_or_python(self):
        self.cfg.update(version="old")
        self.save()
        self.assertNotIn("disable ", self.schedule("own", "-Disable"))
        # A task somebody edited still runs this folder, so it must stop. One of another folder stays, the rest stop.
        self.assertIn("disable Beyin-Ruya-Weekly", self.schedule("foreign", "-Disable", "-Apply"))
        output = self.schedule("elsewhere", "-Disable", "-Apply", fail=True)
        self.assertNotIn("disable Beyin-Ruya-Weekly", output)
        self.assertIn("disable Beyin-Ruya-Monthly", output)
        self.settings.unlink()
        self.assertIn("disable Beyin-Ruya-Weekly", self.schedule("own", "-Disable", "-Apply"))

    def test_python_options_are_case_sensitive(self):
        self.assertIn("Different installation", self.schedule("changedcase", "-Enable", "-Apply", fail=True))

    def test_resume_only_known_action_on_explicit_request(self):
        self.assertNotIn("enable ", self.schedule("own", "-Enable"))
        self.assertIn("enable Beyin-Ruya-Weekly", self.schedule("own", "-Enable", "-Apply"))
        self.assertNotIn("enable ", self.schedule("foreign", "-Enable", "-Apply", fail=True))
        self.assertNotIn("register ", self.schedule("own", "-Apply", fail=True))
        self.cfg.update(weekly=False)
        self.save()
        self.assertNotIn("enable ", self.schedule("own", "-Enable", "-Apply"))


if __name__ == "__main__":
    unittest.main()
