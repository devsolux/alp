# Puts what sign-windows.ps1 needs into RUNNER_TEMP: Azure's signing library, pinned by version
# and SHA-256, and a file that names the signing account. It gets no secret.
$ErrorActionPreference = 'Stop'

$version = '1.0.151'
$sha256 = '35375A4BC4E1102DA729FC3D8D9925F774C3BAAE6B8B7FF6398D948CA9AB0D8A'
$folder = Join-Path $env:RUNNER_TEMP 'azure-signing'
New-Item -ItemType Directory -Path $folder | Out-Null

$package = Join-Path $folder 'client.zip'
$name = 'microsoft.artifactsigning.client'
Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/$name/$version/$name.$version.nupkg" -OutFile $package
if ((Get-FileHash $package -Algorithm SHA256).Hash -ne $sha256) {
  Write-Output "::error::$name $version does not have the expected SHA-256"
  exit 1
}
Expand-Archive $package (Join-Path $folder 'client')

$tools = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\10.*\x64\signtool.exe"
if (-not $tools) {
  Write-Output '::error::The Windows SDK has no signtool.exe'
  exit 1
}
$signtool = ($tools | Sort-Object { [version]$_.Directory.Parent.Name } | Select-Object -Last 1).FullName

$account = Join-Path $folder 'account.json'
@{
  Endpoint = $env:AZURE_SIGNING_ENDPOINT
  CodeSigningAccountName = $env:AZURE_SIGNING_ACCOUNT
  CertificateProfileName = $env:AZURE_SIGNING_PROFILE
  # Only the service principal in the environment signs in.
  ExcludeCredentials = @(
    'ManagedIdentityCredential', 'WorkloadIdentityCredential', 'SharedTokenCacheCredential',
    'VisualStudioCredential', 'VisualStudioCodeCredential', 'AzureCliCredential',
    'AzurePowerShellCredential', 'AzureDeveloperCliCredential', 'InteractiveBrowserCredential'
  )
} | ConvertTo-Json | Set-Content -Path $account -Encoding utf8NoBOM

@(
  "ALP_SIGNTOOL=$signtool"
  "ALP_SIGNING_LIBRARY=$(Join-Path $folder 'client\bin\x64\Azure.CodeSigning.Dlib.dll')"
  "ALP_SIGNING_ACCOUNT_FILE=$account"
) | Add-Content -Path $env:GITHUB_ENV -Encoding utf8
