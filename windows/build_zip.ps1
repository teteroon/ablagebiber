# Baut dist\Ablagebiber-Bridge-Windows-<Version>.zip mit einem eigenen, unveränderten Python von python.org.
$ErrorActionPreference = "Stop"
$Root = Split-Path $PSScriptRoot
$PyVersion = "3.13.17"
$V = (Select-String -Path "$Root\ablagebiber\config.yaml" -Pattern '^version: *"(.*)"').Matches[0].Groups[1].Value
$Stage = Join-Path ([IO.Path]::GetTempPath()) "Ablagebiber-Bridge-Windows-$V"
if (Test-Path $Stage) { Remove-Item -Recurse $Stage }
New-Item -ItemType Directory -Force -Path "$Stage\python", "$Root\dist" | Out-Null
$Zip = Join-Path ([IO.Path]::GetTempPath()) "python-embed.zip"
Invoke-WebRequest "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip" -OutFile $Zip
Expand-Archive -Force $Zip "$Stage\python"
foreach ($exe in "python.exe", "pythonw.exe") {
  $s = Get-AuthenticodeSignature "$Stage\python\$exe"
  if ($s.Status -ne "Valid" -or $s.SignerCertificate.Subject -notmatch "Python Software Foundation") {
    throw "Signatur von $exe ist ungültig"
  }
}
Copy-Item "$Root\mac\bridge\ablagebiber_bridge.py", "$PSScriptRoot\Installieren.cmd", "$PSScriptRoot\Entfernen.cmd" $Stage
Copy-Item "$Root\LICENSE" "$Stage\LIZENZ.txt"
# Windows PowerShell und der Editor erkennen Umlaute nur mit Kennung am Dateianfang.
foreach ($f in "install.ps1", "LIES MICH.txt") {
  $t = [IO.File]::ReadAllText("$PSScriptRoot\$f").Replace("`r`n", "`n").Replace("`n", "`r`n")
  [IO.File]::WriteAllText("$Stage\$f", $t, (New-Object Text.UTF8Encoding $true))
}
Compress-Archive -Force $Stage "$Root\dist\Ablagebiber-Bridge-Windows-$V.zip"
Write-Host $Stage
