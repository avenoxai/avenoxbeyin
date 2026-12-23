# Windows PowerShell 5.1 or later. Register only selected tasks for the interactive user.
[CmdletBinding()]
param([switch]$Apply, [switch]$Disable, [string]$Python)
$ErrorActionPreference = 'Stop'
if ($env:RUYA_CONFIG) { throw 'This installer expects the default user settings file.' }
$root = (Get-Item -LiteralPath $PSScriptRoot).FullName
$cfg = Get-Content -LiteralPath (Join-Path $HOME '.ruya\settings.json') -Encoding utf8 -Raw | ConvertFrom-Json
if ($cfg.skill -ne $root -or $cfg.version -ne '0.6.0') { throw 'Unexpected installation' }
if (!$Python) { $Python = (& py -3 -I -c 'import sys;print(sys.executable)') }
$Python = (Get-Item -LiteralPath $Python).FullName
$window = Join-Path $cfg.trial 'window.json'
$plan = @()
if ($cfg.research -and !$Disable) {
    $win = Get-Content -LiteralPath $window -Raw -Encoding utf8 | ConvertFrom-Json
    if ($win.interval_hours -ne 48 -or !$win.continuous -or !$cfg.continuous) {
        throw 'Start a continuous 48h window before scheduling research.'
    }
    # Give the worker a minute beyond the exact boundary. Do not duplicate the first cycle.
    $next = ([datetimeoffset]::FromUnixTimeSeconds([long]$win.start)).LocalDateTime.AddDays(2).AddMinutes(1)
    while ($next -lt (Get-Date)) { $next = $next.AddDays(2) }
    $plan += @{Name='Research'; Script='research\engine.py'; Args='cycle'; When=$next}
}
if ($cfg.weekly) {
    $plan += @{Name='Weekly'; Script='auto\runner.py'; Args='run weekly'; When='12:00'}
}
if ($cfg.monthly) {
    # The period gate in runner.py handles month lengths and missed first days.
    $plan += @{Name='Monthly'; Script='auto\runner.py'; Args='run monthly'; When='12:30'}
}
if ($Disable) {
    foreach ($name in 'Research','Weekly','Monthly') {
        $task = Get-ScheduledTask -TaskName "Beyin-Ruya-$name" -TaskPath '\' -ErrorAction SilentlyContinue
        if ($task) {
            if ($task.Actions.Count -ne 1 -or !$task.Actions[0].Arguments.Contains('"' + $root + '\')) { throw 'Different installation' }
            $task.TaskName
            if ($Apply) { Disable-ScheduledTask -InputObject $task }
        }
    }
    return
}
foreach ($job in $plan) {
    $name = 'Beyin-Ruya-' + $job.Name
    if (Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue) { throw "Inspect existing task: $name" }
    Write-Output "$name $($job.When) $($job.Args)"
}
if (!$Apply) { return }
& $Python -I -B -X utf8 (Join-Path $root 'kur.py') check
if ($LASTEXITCODE) { throw 'Setup check failed' }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 3)
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
foreach ($job in $plan) {
    $trigger = switch ($job.Name) {
        'Research' { New-ScheduledTaskTrigger -Daily -DaysInterval 2 -At $job.When }
        'Weekly' { New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At $job.When }
        'Monthly' { New-ScheduledTaskTrigger -Daily -At $job.When }
    }
    $script = Join-Path $root $job.Script
    $arguments = '-E -s -B -X utf8 "' + $script + '" ' + $job.Args
    $action = New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $root
    Register-ScheduledTask -TaskName ('Beyin-Ruya-' + $job.Name) -Action $action -Trigger $trigger -Settings $settings -Principal $principal
}
