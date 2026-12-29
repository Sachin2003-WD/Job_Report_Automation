# Turns on the automatic emails. The times come from profile.json, so run this again if you change them.
# The first run starts 20 minutes early to collect the jobs, then sends at send_time exactly.
# The backup runs stop at once if both of today's emails have already been sent.
$ErrorActionPreference = 'Stop'
$bat = Join-Path $PSScriptRoot 'run.bat'
$p = Get-Content (Join-Path $PSScriptRoot 'profile.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$send = if ($p.send_time) { $p.send_time } else { '11:00' }
$backups = if ($p.backup_times) { $p.backup_times } else { @('12:00', '15:30', '20:30') }
$clock = { param($t) [datetime]::ParseExact($t, 'HH:mm', [cultureinfo]::InvariantCulture) }
$times = @((& $clock $send).AddMinutes(-20))
foreach ($t in $backups) { $times += (& $clock $t) }

# Hidden window, so nobody closes it by mistake while it waits
$command = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command ""& '" + $bat.Replace("'", "''") + "'"""
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $command -WorkingDirectory $PSScriptRoot
$triggers = $times | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'Daily Job Report' -Action $action -Trigger $triggers -Settings $settings -Force | Out-Null
Write-Host "Done. Two emails will be sent every day at $send. Backup times: $($backups -join ', ')."
