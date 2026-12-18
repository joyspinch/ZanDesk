[CmdletBinding()]
param([string]$SigningThumbprint, [string]$TimestampServer, [string]$UpdateUrl)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
function Invoke-Checked($Program, [string[]]$Parameters) {
    & $Program @Parameters
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with $LASTEXITCODE" }
}
$version = (Get-Content VERSION -Raw).Trim()
$rev = git rev-parse --short=12 HEAD
if (!$rev -or (git status --porcelain)) { throw 'Build from a clean commit' }
if ($UpdateUrl -and !$SigningThumbprint) { throw 'Automatic updates require a signing certificate' }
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
Invoke-Checked python @('-I','tools/release_client.py','--target','windows','--out',"$out/client-build")
Copy-Item "$out/client-build/artifacts/ZanDesk.exe" $out
if ((git status --porcelain) -or (git rev-parse --short=12 HEAD) -ne $rev) { throw 'Source changed during build' }
$packages = @()
foreach ($name in 'ZanDesk','ZanDeskServer') {
    $exe = "$out/$name.exe"
    Invoke-Checked python @('-I','tools/win_version.py',$exe)
    if ((Get-Item $exe).VersionInfo.ProductVersion -ne $version) { throw 'Missing version resource' }
    if ($SigningThumbprint) {
        Invoke-Checked signtool @('sign','/sha1',$SigningThumbprint,'/fd','SHA256','/tr',$TimestampServer,'/td','SHA256',$exe)
        Invoke-Checked signtool @('verify','/pa',$exe)
    }
    $dir = "$out/stage-$name"
    if (Test-Path $dir) { $dir += '-' + [Guid]::NewGuid().ToString('N') }
    New-Item -ItemType Directory -Path "$dir/config" -Force | Out-Null
    $config = if ($name -eq 'ZanDesk') { 'app' } else { 'server' }
    Copy-Item "config/$config.json" "$dir/config/app.json"
    Copy-Item $exe,README.md,VERSION $dir
    $inputDir = if ($name -eq 'ZanDeskServer') { "$out/server-input" } else { "$out/client-build/artifacts" }
    Copy-Item "$inputDir/DEPENDENCIES.json","$inputDir/THIRD-PARTY-NOTICES.txt" $dir
    $file = "$name-$version-$rev-$channel-win-x64.zip"
    Compress-Archive -Path "$dir/*" -DestinationPath "$out/$file" -Force
    $packages += $file
}
Invoke-Checked python @('-I','tests/windows_release.py',$out,$packages[0],$packages[1])
$msix = "ZanDesk-$version-$rev-$channel-win-x64.msix"
$msixParams = @('-I', 'tools/package_msix.py', "$out/ZanDesk.exe", "$out/$msix", '--notices', "$out/client-build/artifacts")
if ($SigningThumbprint) { $msixParams += @('--publisher', $cert.Subject) }
if ($UpdateUrl) { $msixParams += @('--update-url', $UpdateUrl) }
Invoke-Checked python $msixParams
if ($SigningThumbprint) {
    Invoke-Checked signtool @('sign','/sha1',$SigningThumbprint,'/fd','SHA256','/tr',$TimestampServer,'/td','SHA256',"$out/$msix")
    Invoke-Checked signtool @('verify','/pa',"$out/$msix")
}
$packages += $msix
if ($UpdateUrl) { $packages += 'ZanDesk.appinstaller' }
$packages | ForEach-Object { (Get-FileHash "$out/$_").Hash.ToLower() + '  ' + $_ } | Set-Content "$out/SHA256SUMS" -Encoding ascii
Write-Output "Verified $out"
