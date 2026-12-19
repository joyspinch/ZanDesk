[CmdletBinding()]
param([string]$SigningThumbprint, [string]$TimestampServer, [string]$UpdateUrl)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
function Invoke-Checked($Program, [string[]]$Parameters) {
    & $Program @Parameters
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with $LASTEXITCODE" }
}
$version = (Get-Content VERSION -Raw).Trim()
$revision = git rev-parse --verify HEAD
if (!$revision -or (git status --porcelain)) { throw 'Build from a clean commit' }
$rev = $revision.Substring(0,12)
if ($UpdateUrl -and !$SigningThumbprint) { throw 'Automatic updates require a signing certificate' }
Invoke-Checked python @('-I', 'tools/package_msix.py', '--check-tools')
$channel = 'preview'
if ($SigningThumbprint) {
    if ($TimestampServer -notmatch '^https?://') { throw 'Timestamp server required' }
    $cert = Get-Item -LiteralPath "Cert:/CurrentUser/My/$SigningThumbprint"
    if (!$cert.HasPrivateKey -or $cert.NotAfter -le (Get-Date) -or $cert.Subject -eq $cert.Issuer) { throw 'Choose a valid production signing certificate' }
    $channel = 'signed'
}
$out = "build/windows/$version-$rev-$channel"
if (Test-Path -LiteralPath $out) { $out += '-' + [Guid]::NewGuid().ToString('N') }
Invoke-Checked python @('-I','tools/release_server.py','--target','windows','--out',"$out/server-build")
$serverZip = "$out/server-build/packages/ZanDeskServer-$version-$rev-windows-amd64.zip"
Expand-Archive -LiteralPath $serverZip -DestinationPath "$out/server-input"
Copy-Item "$out/server-input/ZanDeskServer.exe" $out
Invoke-Checked python @('-I', 'tests/database.py')
Invoke-Checked python @('-I', 'tests/msix.py')
Invoke-Checked python @('-I','tools/release_client.py','--target','windows','--out',"$out/client-build")
Copy-Item "$out/client-build/artifacts/ZanDesk.exe" $out
if ((git status --porcelain) -or (git rev-parse HEAD) -ne $revision) { throw 'Source changed during build' }
$packages = @()
foreach ($name in 'ZanDesk','ZanDeskServer') {
    $exe = "$out/$name.exe"
    Invoke-Checked python @('-I','tools/win_version.py',$exe)
    if ((Get-Item $exe).VersionInfo.ProductVersion -ne $version) { throw 'Missing version resource' }
    if ($SigningThumbprint) {
        Invoke-Checked signtool @('sign','/sha1',$SigningThumbprint,'/fd','SHA256','/tr',$TimestampServer,'/td','SHA256',$exe)
        Invoke-Checked signtool @('verify','/pa',$exe)
    }
    $file = "$name-$version-$rev-$channel-win-x64.zip"
    Invoke-Checked python @('-I','tools/package_windows.py',$exe,$revision,"$out/$file")
    $packages += $file
}
$msix = "ZanDesk-$version-$rev-$channel-win-x64.msix"
$msixParams = @('-I', 'tools/package_msix.py', "$out/ZanDesk.exe", "$out/$msix", '--notices', "$out/client-build/artifacts")
if ($SigningThumbprint) { $msixParams += @('--publisher', $cert.Subject) }
if ($UpdateUrl) { $msixParams += @('--update-url', $UpdateUrl) }
Invoke-Checked python $msixParams
Invoke-Checked python @('-I','tests/windows_release.py',$out,$packages[0],$packages[1],$msix)
if ($SigningThumbprint) {
    Invoke-Checked signtool @('sign','/sha1',$SigningThumbprint,'/fd','SHA256','/tr',$TimestampServer,'/td','SHA256',"$out/$msix")
    Invoke-Checked signtool @('verify','/pa',"$out/$msix")
}
$packages += $msix
$packages += "$msix.tools.json"
if ($UpdateUrl) { $packages += 'ZanDesk.appinstaller' }
if ((git status --porcelain) -or (git rev-parse HEAD) -ne $revision) { throw 'Source changed during packaging' }
$packages | ForEach-Object { (Get-FileHash "$out/$_").Hash.ToLower() + '  ' + $_ } | Set-Content "$out/SHA256SUMS" -Encoding ascii
Write-Output "Verified $out"
