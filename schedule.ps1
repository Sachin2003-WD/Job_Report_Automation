# Runs run.bat at 11:00 AM. The 3:30 PM and 8:30 PM runs are back-ups:
# they stop at once if today's report has already been sent.
$bat = Join-Path $PSScriptRoot 'run.bat'
$action = New-ScheduledTaskAction -Execute $bat -WorkingDirectory $PSScriptRoot
$triggers = '11:00AM', '3:30PM', '8:30PM' | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'Daily Job Report' -Action $action -Trigger $triggers -Settings $settings -Force -ErrorAction Stop | Out-Null
Write-Host 'Done. The report will be emailed every day at 11:00 AM, with back-up tries at 3:30 PM and 8:30 PM.'

