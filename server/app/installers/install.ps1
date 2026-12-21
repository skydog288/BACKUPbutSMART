# BACKUPbutSMART Agent – Installer für Windows (Windows 10/11, Server 2016–2025)
# Aufruf (PowerShell als Administrator):
#   iwr -useb "__SERVER_URL__/install.ps1?token=TOKEN" | iex
# Deinstallieren:
#   $env:BBS_UNINSTALL=1; iwr -useb "__SERVER_URL__/install.ps1" | iex
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$ServerUrl = if ($env:BBS_SERVER) { $env:BBS_SERVER } else { '__SERVER_URL__' }
$Token     = if ($env:BBS_TOKEN)  { $env:BBS_TOKEN }  else { '__ENROLL_TOKEN__' }
$Insecure  = [bool]$env:BBS_INSECURE
$InstDir   = Join-Path $env:ProgramFiles 'BACKUPbutSMART'
$DataDir   = Join-Path $env:ProgramData 'BACKUPbutSMART'
$Conf      = Join-Path $DataDir 'agent.json'
$Exe       = Join-Path $InstDir 'bbs-agent.exe'
$TaskName  = 'BACKUPbutSMART Agent'

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host 'Bitte PowerShell als Administrator starten.' -ForegroundColor Red; return
}

if ($env:BBS_UNINSTALL) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Get-Process bbs-agent -ErrorAction SilentlyContinue | Stop-Process -Force
    Remove-Item $InstDir -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "Agent entfernt. Konfiguration/Daten unter $DataDir bleiben erhalten."
    return
}

if ($Insecure) {
    Add-Type @"
using System.Net; using System.Security.Cryptography.X509Certificates;
public class TrustAll : ICertificatePolicy { public bool CheckValidationResult(ServicePoint s, X509Certificate c, WebRequest r, int p) { return true; } }
"@
    [Net.ServicePointManager]::CertificatePolicy = New-Object TrustAll
}

New-Item -ItemType Directory -Force -Path $InstDir, $DataDir | Out-Null

Write-Host "==> Stoppe laufenden Agent (falls vorhanden)"
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Get-Process bbs-agent -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

Write-Host "==> Lade Agent von $ServerUrl"
Invoke-WebRequest -UseBasicParsing "$ServerUrl/downloads/bbs-agent-windows-amd64.exe" -OutFile $Exe

$restic = Join-Path $InstDir 'restic.exe'
$needRestic = $true
if (Test-Path $restic) {
    $v = (& $restic version) -split ' ' | Select-Object -Index 1
    if ([version]$v -ge [version]'0.16.0') { $needRestic = $false }
}
if ($needRestic) {
    Write-Host "==> Lade aktuelles restic von GitHub"
    try { $rv = (Invoke-RestMethod -UseBasicParsing 'https://api.github.com/repos/restic/restic/releases/latest').tag_name.TrimStart('v') } catch { $rv = '0.18.1' }
    $zip = Join-Path $env:TEMP "restic_$rv.zip"
    Invoke-WebRequest -UseBasicParsing "https://github.com/restic/restic/releases/download/v$rv/restic_${rv}_windows_amd64.zip" -OutFile $zip
    $tmp = Join-Path $env:TEMP "restic_$rv"
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    Get-ChildItem $tmp -Filter 'restic*.exe' | Select-Object -First 1 | Copy-Item -Destination $restic -Force
    Remove-Item $zip, $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host ("   " + (& $restic version))

$ssh = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
if (-not (Test-Path $ssh)) {
    Write-Host "   Hinweis: OpenSSH-Client fehlt (nur für SFTP-Ziele nötig). Installieren mit:" -ForegroundColor Yellow
    Write-Host "   Add-WindowsCapability -Online -Name OpenSSH.Client~~~~0.0.1.0" -ForegroundColor Yellow
}

# Datenverzeichnis nur für SYSTEM und Administratoren
icacls $DataDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null

if (-not (Test-Path $Conf)) {
    if (-not $Token -or $Token -eq ('__ENROLL' + '_TOKEN__')) { Write-Host 'Kein Registrierungs-Token angegeben ($env:BBS_TOKEN).' -ForegroundColor Red; return }
    Write-Host "==> Registriere Agent am Server"
    $enrollArgs = @('enroll', '-server', $ServerUrl, '-token', $Token)
    if ($Insecure) { $enrollArgs += '-insecure' }
    & $Exe @enrollArgs
    if ($LASTEXITCODE -ne 0) { Write-Host 'Registrierung fehlgeschlagen.' -ForegroundColor Red; return }
} else {
    Write-Host "==> Agent ist bereits registriert – nur Update."
}

Write-Host "==> Richte geplante Aufgabe '$TaskName' ein (läuft als SYSTEM ab Systemstart)"
$action   = New-ScheduledTaskAction -Execute $Exe -Argument 'run' -WorkingDirectory $InstDir
$trigger  = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
            -StartWhenAvailable -MultipleInstances IgnoreNew
$settings.Priority = 6
$prin     = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $prin -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "==> Fertig. Der Agent sollte in wenigen Sekunden in der WebUI als online erscheinen." -ForegroundColor Green
Write-Host "    Log: $DataDir\agent.log"
