<#
.SYNOPSIS
  Registra una tarea programada en Windows 11 Task Scheduler para ejecutar
  sync_usage.py periódicamente en segundo plano con los privilegios del usuario.
  No almacena ni recibe ningún token en la línea de comandos.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install-windows-task.ps1
  powershell -ExecutionPolicy Bypass -File scripts\install-windows-task.ps1 -IntervalMinutes 30 -IncludeOptional
#>
param(
  [int]$IntervalMinutes = 60,
  [string]$TaskName = "AntigravityAIUsageSync",
  [switch]$IncludeOptional
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$SyncScript = Join-Path $ScriptDir "sync_usage.py"
if (-not (Test-Path $SyncScript)) {
  throw "No se encontró sync_usage.py en $SyncScript"
}

$PythonCmd = Get-Command pythonw -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
  $PythonCmd = Get-Command python -ErrorAction SilentlyContinue
}
if (-not $PythonCmd) {
  $PythonCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $PythonCmd) {
  throw "Python 3 no está disponible en PATH. Instálalo desde python.org o Microsoft Store."
}

$ArgsList = @()
if ($PythonCmd.Name -eq "py.exe" -or $PythonCmd.Name -eq "py") {
  $ArgsList += "-3"
}
$ArgsList += "`"$SyncScript`""
if ($IncludeOptional) {
  $ArgsList += "--include-optional"
}
$ArgumentString = $ArgsList -join " "

$Action = New-ScheduledTaskAction -Execute $PythonCmd.Source -Argument $ArgumentString -WorkingDirectory $ScriptDir
$Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Description "Sincroniza métricas agregadas diarias de tokens hacia Dukko/ai-usage-tracker." -Force | Out-Null

Write-Host "Tarea '$TaskName' registrada cada $IntervalMinutes minutos usando $($PythonCmd.Source)."
Write-Host "Asegúrate de haber configurado TRACKER_PUSH_TOKEN o el archivo %USERPROFILE%\.config\ai-usage-tracker\token."
