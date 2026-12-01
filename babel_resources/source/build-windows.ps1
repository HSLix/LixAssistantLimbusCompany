$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if ($env:OS -ne 'Windows_NT') { throw 'Run this packaging script on Windows.' }

$sdks = dotnet --list-sdks
if ($LASTEXITCODE -ne 0 -or !($sdks -match '^10\.0\.')) {
    throw 'Install the .NET 10 SDK (the Runtime alone cannot build this project).'
}

$expected = 'f8b38bbc265e8906d0f8549c84cc70653d8d798319db63790fc57d018216702a'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath 'CFST/cfst.exe').Hash -ne $expected) {
    throw 'CloudflareSpeedTest SHA-256 mismatch.'
}

$work = Join-Path $PSScriptRoot "work/babel-build-$([guid]::NewGuid().ToString('N'))"
$output = Join-Path $work 'publish'
New-Item -ItemType Directory -Path $work -Force | Out-Null
try {
    dotnet publish 'LALC.BabelHelper.csproj' -c Release -r win-x64 --self-contained true -o $output
    if ($LASTEXITCODE -ne 0) { throw 'dotnet publish failed.' }

    & (Join-Path $output 'LALC.BabelHelper.exe') --self-test $work
    if ($LASTEXITCODE -ne 0) { throw 'The hosts self-test failed.' }

    Compress-Archive -Path (Join-Path $output '*') -DestinationPath (Join-Path $work 'lalcbabel-win-x64.zip')
    $zip = Join-Path $PSScriptRoot 'lalcbabel-win-x64.zip'
    Move-Item -LiteralPath (Join-Path $work 'lalcbabel-win-x64.zip') -Destination $zip -Force
    $digest = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$zip.sha256" -Value "$digest  lalcbabel-win-x64.zip" -Encoding ASCII
    Write-Host "Packaged: $zip"
    Write-Host "SHA-256: $digest"
}
finally {
    Remove-Item -LiteralPath $work -Recurse -Force
}
