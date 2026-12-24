# Proves the finished Windows installer the way SoluxHub uses it: silent install, start, update
# with the same file, silent uninstall. Runs on the architecture of the installer.
#   test-installer.ps1 INSTALLER VERSION SIGNATURE
# SIGNATURE is the signing plan: azure or none.
param(
  [Parameter(Mandatory)][string]$Installer,
  [Parameter(Mandatory)][string]$Version,
  [Parameter(Mandatory)][ValidateSet('azure', 'none')][string]$Signature
)
$ErrorActionPreference = 'Stop'

$key = 'HKCU:\Software\SoluxHub\Apps\com.devsolux.alp'
$folder = Join-Path $env:LOCALAPPDATA 'ALP'
$program = Join-Path $folder 'alp-desktop.exe'
$switches = '/S', '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER'

function Fail([string]$Message) {
  Write-Output "::error::$(Split-Path -Leaf $Installer): $Message"
  exit 1
}

# Waits up to $Seconds for $Condition, and says whether it became true.
function Wait-For([int]$Seconds, [scriptblock]$Condition) {
  foreach ($second in 1..$Seconds) {
    if (& $Condition) { return $true }
    Start-Sleep -Seconds 1
  }
  return [bool](& $Condition)
}

function Get-App { Get-Process -Name 'alp-desktop' -ErrorAction SilentlyContinue }

function Assert-Signature([string]$File) {
  $found = Get-AuthenticodeSignature -LiteralPath $File
  if ($Signature -eq 'none') { return }
  if ($found.Status -ne 'Valid') { Fail "$(Split-Path -Leaf $File): the signature is $($found.Status)" }
  if (-not $found.TimeStamperCertificate) { Fail "$(Split-Path -Leaf $File): the signature has no timestamp" }
}

function Install([string[]]$Arguments) {
  $setup = Start-Process -FilePath $Installer -ArgumentList $Arguments -PassThru
  if (-not $setup.WaitForExit(300000)) { Fail "still running after 5 minutes with $Arguments" }
  if ($setup.ExitCode -ne 0) { Fail "ended with $($setup.ExitCode) with $Arguments" }
  if (-not (Test-Path -LiteralPath $program)) { Fail "$program is missing" }

  $values = Get-Item -LiteralPath $key -ErrorAction SilentlyContinue
  if (-not $values) { Fail "the registry key $key is missing" }
  foreach ($name in 'Version', 'Program') {
    if ($values.GetValueKind($name) -ne 'String') { Fail "$name in the registry is not a REG_SZ" }
  }
  if ($values.GetValue('Version') -cne $Version) { Fail "Version in the registry is $($values.GetValue('Version'))" }
  if ($values.GetValue('Program') -ne $program) { Fail "Program in the registry is $($values.GetValue('Program'))" }

  $built = (Get-Item -LiteralPath $program).VersionInfo.ProductVersion
  if ($built -ne $Version) { Fail "the installed program has the version $built" }
  # Every program that comes with the app, and the uninstaller.
  Get-ChildItem -LiteralPath $folder -Recurse -Filter *.exe | ForEach-Object { Assert-Signature $_.FullName }
  Start-Sleep -Seconds 3
  if (Get-App) { Fail 'the installer started the app' }
}

function Test-Start {
  $app = Start-Process -FilePath $program -PassThru
  $null = $app.Handle # keeps the exit code readable
  if (-not (Wait-For 60 { $app.Refresh(); $app.HasExited -or $app.MainWindowHandle -ne 0 })) { Fail 'no window after a minute' }
  Start-Sleep -Seconds 5
  if ($app.HasExited) { Fail "the program ended by itself with $($app.ExitCode)" }
  if (-not $app.CloseMainWindow()) { Fail 'the window does not take a request to close' }
  if (-not $app.WaitForExit(20000)) { Fail 'the program did not end within 20 seconds' }
  if ($app.ExitCode -ne 0) { Fail "the program ended with $($app.ExitCode)" }
}

$Installer = (Resolve-Path -LiteralPath $Installer).Path
if ((Test-Path -LiteralPath $folder) -or (Test-Path -LiteralPath $key)) { Fail 'ALP is already installed here' }
Assert-Signature $Installer

Install $switches
Test-Start
Install ($switches + '/UPDATE')
Test-Start

# The uninstaller copies itself, starts the copy and ends, so its own end means nothing.
Start-Process -FilePath (Join-Path $folder 'uninstall.exe') -ArgumentList '/S' -Wait
if (-not (Wait-For 60 { -not (Test-Path -LiteralPath $key) -and -not (Test-Path -LiteralPath $program) })) {
  Fail 'the uninstaller left the program or the registry key behind'
}
Write-Output "$(Split-Path -Leaf $Installer): installed, started, updated and uninstalled"
