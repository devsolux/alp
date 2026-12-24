# Signs one Windows file with Azure Artifact Signing. Tauri calls it for each program, the
# uninstaller and the installer (signCommand in tauri_config.py).
#   sign-windows.ps1 FILE
# install-windows-signing.ps1 has put signtool and Azure's library in place before. The library
# signs in with AZURE_TENANT_ID, AZURE_CLIENT_ID and AZURE_CLIENT_SECRET from the environment.
param([Parameter(Mandatory)][string]$File)
$ErrorActionPreference = 'Stop'

foreach ($pause in 10, 30, 0) {
  & $env:ALP_SIGNTOOL sign /v /fd SHA256 /tr 'http://timestamp.acs.microsoft.com' /td SHA256 `
    /dlib $env:ALP_SIGNING_LIBRARY /dmdf $env:ALP_SIGNING_ACCOUNT_FILE $File
  if ($LASTEXITCODE -eq 0) { exit 0 }
  if ($pause -gt 0) {
    Write-Output "Signing $File failed; next try in $pause seconds"
    Start-Sleep -Seconds $pause
  }
}
Write-Output "::error::Azure Artifact Signing did not sign $(Split-Path -Leaf $File). Check the AZURE_ secrets and variables."
exit 1
