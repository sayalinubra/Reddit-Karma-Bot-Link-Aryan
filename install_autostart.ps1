# Makes Reddit Radar start silently every time you log in to Windows,
# and puts a "Reddit Radar" shortcut on the Desktop that opens the dashboard.
# Undo with uninstall_autostart.ps1.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = (Get-Command pythonw.exe).Source
$shell = New-Object -ComObject WScript.Shell

$startup = [Environment]::GetFolderPath('Startup')
$lnk = $shell.CreateShortcut((Join-Path $startup 'Reddit Radar.lnk'))
$lnk.TargetPath = $pythonw
$lnk.Arguments = '"' + (Join-Path $root 'run.py') + '"'
$lnk.WorkingDirectory = $root
$lnk.Description = 'Reddit Radar background poller'
$lnk.Save()

$desktop = [Environment]::GetFolderPath('Desktop')
Set-Content -Path (Join-Path $desktop 'Reddit Radar.url') -Encoding ASCII -Value "[InternetShortcut]`r`nURL=http://localhost:8000/"

# Watchdog: every 5 minutes, start the radar if it isn't running (run.py exits at once if it is).
# Covers logins where Windows skips/delays Startup-folder apps (e.g. right after an update) and crashes.
$action = New-ScheduledTaskAction -Execute $pythonw -Argument $lnk.Arguments -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'Reddit Radar watchdog' -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Starts Reddit Radar if it is not running (checks every 5 min).' -Force | Out-Null

# Start it now too, so there's no need to log out and back in.
Start-Process -FilePath $pythonw -ArgumentList $lnk.Arguments -WorkingDirectory $root -WindowStyle Hidden
Write-Host "Installed. Radar is running at http://localhost:8000 and will start at every login."
