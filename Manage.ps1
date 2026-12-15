# Local controls. Use .\Manage.ps1 help or .\Manage.ps1 status.
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$task = 'PC MCP Bridge - Owner'
$marker = Join-Path $PSScriptRoot 'private\control\scheduled'
if ($args[0] -eq 'install') {
    if (-not (Test-Path -LiteralPath $python)) { throw 'Run the locked dependency setup first.' }
    if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) { throw 'Task already exists. Inspect it before changing it.' }
    $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $action = New-ScheduledTaskAction -Execute (Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe') -Argument ('-I "' + (Join-Path $PSScriptRoot 'supervisor.py') + '"') -WorkingDirectory $PSScriptRoot
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $task -Action $action -Principal $principal -Trigger $trigger -Settings $settings | Out-Null
    New-Item -ItemType Directory -Path (Split-Path -Parent $marker) -Force | Out-Null
    New-Item -ItemType File -Path $marker -Force | Out-Null
    Write-Host 'Installed sign-in startup. Use start to request services.'
} elseif ($args[0] -eq 'uninstall') {
    if (-not (Test-Path -LiteralPath $marker)) { throw 'No task installed by this checkout.' }
    $existing = Get-ScheduledTask -TaskName $task
    if ($existing.Actions.Execute -ne (Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe')) { throw 'Task belongs to another installation.' }
    if ($existing.State -eq 'Running') { throw 'Request stop all first and wait for shutdown.' }
    Unregister-ScheduledTask -TaskName $task -Confirm:$false
    Remove-Item -LiteralPath $marker
} else {
    if (-not $args -or $args[0] -eq 'help') { $args = @('--help') }
    & $python -I (Join-Path $PSScriptRoot 'control.py') @args
    exit $LASTEXITCODE
}
