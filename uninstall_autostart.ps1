# Removes the login autostart and Desktop shortcut, and stops the running radar.
$startup = [Environment]::GetFolderPath('Startup')
$desktop = [Environment]::GetFolderPath('Desktop')
Remove-Item (Join-Path $startup 'Reddit Radar.lnk') -ErrorAction SilentlyContinue
Remove-Item (Join-Path $desktop 'Reddit Radar.url') -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'Reddit Radar watchdog' -Confirm:$false -ErrorAction SilentlyContinue
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like "*$root*run.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Confirm:$false }
Write-Host "Autostart removed and Reddit Radar stopped. Your data in data\radar.db is kept."
