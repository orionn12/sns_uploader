[CmdletBinding()]
param([switch]$Execute, [switch]$Remove)
$ErrorActionPreference = 'Stop'
$taskName = 'sns_uploader-refresh-tokens'
if ($Remove) {
    if ($Execute) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false }
    else { Write-Output 'Dry-run: remove sns_uploader-refresh-tokens' }
    exit
}
$pythonPath = (Get-Command python -ErrorAction Stop).Source
$scriptPath = Join-Path $PSScriptRoot 'uploader.py'
if (-not $Execute) {
    Write-Output 'Dry-run: weekly Monday 10:00 local time, current interactive user, token refresh only'
    exit
}
$action = New-ScheduledTaskAction -Execute $pythonPath -Argument ('"{0}" refresh --execute' -f $scriptPath) -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday -At '10:00'
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -StartWhenAvailable
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Select-Object TaskName,State
