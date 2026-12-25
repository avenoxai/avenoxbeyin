# Windows PowerShell 5.1 or later. Register only selected tasks for the interactive user.
[CmdletBinding()]
param([switch]$Apply, [switch]$Disable, [string]$Python, [switch]$Enable)
$ErrorActionPreference = 'Stop'
if ($Disable -and $Enable) { throw 'Choose either -Disable or -Enable.' }
$root = (Get-Item -LiteralPath $PSScriptRoot).FullName
$jobs = @(
    @{Name='Research'; Script='research\engine.py'; Args='cycle'}
    @{Name='Weekly'; Script='auto\runner.py'; Args='run weekly'; When='12:00'}
    @{Name='Monthly'; Script='auto\runner.py'; Args='run monthly'; When='12:30'}
)
foreach ($job in $jobs) {
    $job.Path = Join-Path $root $job.Script
    $job.Arguments = '-E -s -B -X utf8 "' + $job.Path + '" ' + $job.Args
}

function Get-RuyaTask($job) {
    $task = Get-ScheduledTask -TaskName ('Beyin-Ruya-' + $job.Name) -TaskPath '\' -ErrorAction SilentlyContinue
    if (!$task) { return }
    # Windows paths ignore case, Python options do not: respell only the path as this run spells it.
    $found = "$($task.Actions[0].Arguments)"
    $at = $found.IndexOf($job.Path, [StringComparison]::OrdinalIgnoreCase)
    if ($at -ge 0) { $found = $found.Remove($at, $job.Path.Length).Insert($at, $job.Path) }
    if ($task.Actions.Count -ne 1 -or $found -cne $job.Arguments -or
        $task.Actions[0].WorkingDirectory -ne $root) { throw 'Different installation' }
    return $task
}

# Stopping must still work after settings or Python are gone, or after a task was edited by hand.
if ($Disable) {
    $other = @()
    foreach ($job in $jobs) {
        $task = Get-ScheduledTask -TaskName ('Beyin-Ruya-' + $job.Name) -TaskPath '\' -ErrorAction SilentlyContinue
        if (!$task) { continue }
        $ours = @($task.Actions | Where-Object {
            "$($_.Arguments)".IndexOf('"' + $root + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0 })
        if (!$ours.Count) { $other += $task.TaskName; continue }
        $task.TaskName
        if ($Apply) { Disable-ScheduledTask -InputObject $task }
    }
    if ($other.Count) { throw "Different installation: $($other -join ', ')" }
    return
}

function Read-RuyaSettings {
    $cfg = Get-Content -LiteralPath (Join-Path $HOME '.ruya\settings.json') -Encoding utf8 -Raw | ConvertFrom-Json
    if ($cfg.skill -ne $root -or $cfg.version -ne '0.6.0') { throw 'Unexpected installation' }
    return $cfg
}

function Test-RuyaGrant($cfg, $job) {
    $grant = $cfg.($job.Name)
    return ($cfg.astra -is [bool] -and $cfg.astra -and $grant -is [bool] -and $grant -and
        ($job.Name -ne 'Research' -or ($cfg.continuous -is [bool] -and $cfg.continuous)))
}

if ($env:RUYA_CONFIG) { throw 'This installer expects the default user settings file.' }
$cfg = Read-RuyaSettings
# JSON keeps the pipe ASCII: PowerShell decodes it with the console code page, Python writes another one.
if (!$Python) { $Python = (& py -3 -I -c 'import sys,json;print(json.dumps(sys.executable))') | ConvertFrom-Json }
$Python = (Get-Item -LiteralPath $Python).FullName
$plan = @()
foreach ($job in $jobs) {
    if (!(Test-RuyaGrant $cfg $job)) { continue }
    if ($job.Name -eq 'Research') {
        $window = Join-Path $cfg.trial 'window.json'
        $win = Get-Content -LiteralPath $window -Raw -Encoding utf8 | ConvertFrom-Json
        if ($win.interval_hours -ne 48 -or !$win.continuous) {
            throw 'Start a continuous 48h window before scheduling research.'
        }
        # Give the worker a minute beyond the exact boundary. Do not duplicate the first cycle.
        $next = ([datetimeoffset]::FromUnixTimeSeconds([long]$win.start)).LocalDateTime.AddDays(2).AddMinutes(1)
        while ($next -lt (Get-Date)) { $next = $next.AddDays(2) }
        $job.When = $next
    }
    $name = 'Beyin-Ruya-' + $job.Name
    $task = Get-RuyaTask $job
    if ($Enable) {
        if (!$task -or $task.State -ne 'Disabled') { continue }
        if ($task.Actions[0].Execute -ne $Python) { throw "Inspect existing task: $name" }
        Write-Output "Resume $name"
    } else {
        if ($task) { throw "Inspect existing task: $name" }
        Write-Output "$name $($job.When) $($job.Args)"
    }
    $plan += $job
}
if (!$Apply -or !$plan.Count) { return }
& $Python -I -B -X utf8 (Join-Path $root 'kur.py') check
if ($LASTEXITCODE) { throw 'Setup check failed' }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 3)
$owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited
foreach ($job in $plan) {
    # The E5 probe in check may take minutes. Only narrow the initial selection.
    $now = Read-RuyaSettings
    if ($now.trial -ne $cfg.trial -or $now.vault -ne $cfg.vault) { throw 'Installation changed' }
    if (!(Test-RuyaGrant $now $job)) { Write-Warning "Skipped $($job.Name): permission withdrawn"; continue }
    if ($Enable) {
        $task = Get-RuyaTask $job
        if ($task -and $task.State -eq 'Disabled' -and $task.Actions[0].Execute -eq $Python) {
            Enable-ScheduledTask -InputObject $task
        }
        continue
    }
    $trigger = switch ($job.Name) {
        'Research' { New-ScheduledTaskTrigger -Daily -DaysInterval 2 -At $job.When }
        'Weekly' { New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At $job.When }
        'Monthly' { New-ScheduledTaskTrigger -Daily -At $job.When }
    }
    $action = New-ScheduledTaskAction -Execute $Python -Argument $job.Arguments -WorkingDirectory $root
    Register-ScheduledTask -TaskName ('Beyin-Ruya-' + $job.Name) -Action $action -Trigger $trigger -Settings $settings -Principal $principal
}
