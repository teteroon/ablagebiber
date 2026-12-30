# Richtet die Ablagebiber-Bridge auf einem Windows-PC ein (Ordner der OneDrive-App).
#   install.ps1                                   fragt nach der Adresse von Home Assistant
#   install.ps1 -HaIp 192.0.2.10 -Ablage onedrive   ohne Fragen; -Ablage nimmt auch einen Ordner
#   install.ps1 -Entfernen                        Dienst entfernen, Einstellungen und Papierkorb bleiben
param([string]$HaIp, [string]$Ablage, [switch]$Entfernen, [switch]$NurFirewall, [string]$Programm)
$ErrorActionPreference = "Stop"
$Regel = "Ablagebiber-Bridge"
$Ziel = Join-Path $env:USERPROFILE ".ablagebiber-bridge"
$Python = Join-Path $Ziel "python\pythonw.exe"
$Skript = Join-Path $Ziel "ablagebiber_bridge.py"
$Autostart = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"

function Test-Admin {
  ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
}
function Set-Firewall([string]$Ip, [string]$Exe) {
  Get-NetFirewallRule -DisplayName $Regel -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  if ($Ip) {
    # Nur Home Assistant darf den Dienst erreichen, sonst niemand im Netz.
    New-NetFirewallRule -DisplayName $Regel -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765 `
      -RemoteAddress $Ip -Program $Exe -Profile Any | Out-Null
  }
}
function Invoke-Firewall([string]$Ip) {
  if (Test-Admin) { Set-Firewall $Ip $Python; return }
  Write-Host "Für die Firewall-Regel fragt Windows gleich nach Administratorrechten."
  $a = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -NurFirewall -Programm `"$Python`""
  if ($Ip) { $a += " -HaIp $Ip" }
  $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList $a
  if ($p.ExitCode -ne 0) { throw "Die Firewall-Regel wurde nicht angelegt." }
}
function Stop-Bridge {
  Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $_.ExecutablePath -eq $Python } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Wait-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
}

if ($HaIp) {
  $ip = $null
  if (-not [Net.IPAddress]::TryParse($HaIp, [ref]$ip)) { throw "Das ist keine IP-Adresse: $HaIp" }
  $HaIp = $ip.ToString()
}
if ($NurFirewall) { Set-Firewall $HaIp $Programm; exit 0 }
if ($Entfernen) {
  Stop-Bridge
  Remove-ItemProperty -Path $Autostart -Name $Regel -ErrorAction SilentlyContinue
  Invoke-Firewall ""
  Write-Host "Dienst entfernt. Einstellungen und Papierkorb bleiben in $Ziel."
  exit 0
}

if (-not $HaIp) {
  $ip = $null
  $HaIp = Read-Host "IP-Adresse von Home Assistant"
  if (-not [Net.IPAddress]::TryParse($HaIp, [ref]$ip)) { throw "Das ist keine IP-Adresse: $HaIp" }
  $HaIp = $ip.ToString()
}
if (-not $Ablage -and -not (Test-Path (Join-Path $Ziel "config.json"))) { $Ablage = "onedrive" }

Stop-Bridge
New-Item -ItemType Directory -Force -Path $Ziel | Out-Null
# Nur das eigene Konto und Windows selbst kommen an Token, Protokoll und Papierkorb.
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
icacls $Ziel /inheritance:r /grant:r "*${sid}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" /Q | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Die Zugriffsrechte für $Ziel ließen sich nicht setzen." }
Copy-Item -Recurse -Force (Join-Path $PSScriptRoot "python") $Ziel
Copy-Item -Force (Join-Path $PSScriptRoot "ablagebiber_bridge.py") $Skript
Get-ChildItem -Recurse (Join-Path $Ziel "python") | Unblock-File
Unblock-File $Skript

$TokenDatei = Join-Path $Ziel "token"
if (-not (Test-Path $TokenDatei)) {
  $bytes = New-Object byte[] 32
  $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($bytes); $rng.Dispose()
  [IO.File]::WriteAllText($TokenDatei, [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_"))
}
$Konsole = Join-Path $Ziel "python\python.exe"
& $Konsole $Skript erlaube $HaIp
if ($LASTEXITCODE -ne 0) { throw "Die Einstellungen ließen sich nicht speichern." }
if ($Ablage) {
  & $Konsole $Skript ablage $Ablage
  if ($LASTEXITCODE -ne 0) { throw "Die Ablage ließ sich nicht einrichten." }
}
Invoke-Firewall $HaIp
# Start bei der Anmeldung: auch OneDrive läuft nur, solange du angemeldet bist.
if (-not (Test-Path $Autostart)) { New-Item -Path $Autostart -Force | Out-Null }  # fehlt bei frischen Konten
New-ItemProperty -Force -Path $Autostart -Name $Regel -Value "`"$Python`" `"$Skript`"" | Out-Null
Start-Process $Python -ArgumentList "`"$Skript`""
$ok = $false
foreach ($i in 1..20) {
  Start-Sleep -Milliseconds 500
  try { $ok = (Invoke-RestMethod "http://127.0.0.1:8765/v1/health" -TimeoutSec 2).ok; if ($ok) { break } } catch { }
}
if (-not $ok) { throw "Die Bridge antwortet nicht. Protokoll: $Ziel\logs\bridge.log" }
try { Set-Clipboard -Value ([IO.File]::ReadAllText($TokenDatei)); $wo = "liegt in der Zwischenablage" }
catch { $wo = "steht in $TokenDatei" }
Write-Host "Fertig, die Bridge läuft. Das Token $wo. In der App unter bridge_token einfügen."
