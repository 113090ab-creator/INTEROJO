[CmdletBinding()]
param([string]$PythonPath = (Get-Command python.exe -ErrorAction Stop).Source)

$ErrorActionPreference = 'Stop'
$name = 'INTEROJO C Orders Public Sync'
$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot 'publish_orders.py'
$pythonw = Join-Path (Split-Path -Parent $PythonPath) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) { throw 'pythonw.exe is required for hidden execution.' }
if (-not (Test-Path -LiteralPath $script)) { throw 'Missing order publisher.' }
$prior = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($prior -and $prior.Actions.Arguments -notlike "*$script*") {
    throw 'Another task already uses this name.'
}
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
$login = New-ScheduledTaskTrigger -AtLogOn -User $identity
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-X utf8 `"$script`" --publish --auto" -WorkingDirectory $root
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 8)
$task = New-ScheduledTask -Action $action -Trigger @($trigger,$login) -Settings $settings -Principal $principal `
    -Description 'After 99. DB collection, publish changed C-site orders, APS progress and rework LOTs to the public INTEROJO Streamlit dashboard. Check every five minutes while signed in.'
Register-ScheduledTask -TaskName $name -TaskPath '\' -InputObject $task -Force | Out-Null
Start-ScheduledTask -TaskName $name -TaskPath '\'
Get-ScheduledTask -TaskName $name -TaskPath '\' | Select-Object TaskName,State
