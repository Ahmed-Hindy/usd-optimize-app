param(
    [Parameter(Mandatory)][string]$Archive,
    [Parameter(Mandatory)][string]$AppVersion,
    [Parameter(Mandatory)][string]$RuntimeVersion,
    [string]$Destination = [IO.Path]::GetTempPath()
)
$ErrorActionPreference = "Stop"
$zip = Get-Item -LiteralPath $Archive
$hash = (Get-FileHash -LiteralPath $zip.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
$checksum = (Get-Content -LiteralPath "$($zip.FullName).sha256" -Raw).Trim()
if ($checksum -cne "$hash  $($zip.Name)") { throw "Portable checksum mismatch" }
if ($zip.BaseName -ne "usd-optimize-app-$AppVersion-windows-x86_64") {
    throw "Unexpected archive name for version $AppVersion"
}

# Exercise a fresh extraction, including a space in the launcher's path.
$folder = Join-Path $Destination "USD portable $([guid]::NewGuid().ToString('N'))"
[IO.Compression.ZipFile]::ExtractToDirectory($zip.FullName, $folder)
$root = Join-Path $folder $zip.BaseName
$manifest = Get-Content -LiteralPath "$root/manifest.json" -Raw | ConvertFrom-Json
if ($manifest.application.version -ne $AppVersion -or $manifest.runtime.version -ne $RuntimeVersion) {
    throw "Unexpected app or runtime version in manifest"
}
$installed = & "$root/python/python.exe" -I -c "import usd_optimize_app as app; print(app.__version__)"
if ($LASTEXITCODE -ne 0 -or $installed -ne $AppVersion) { throw "Installed app version mismatch" }
$health = & "$root/usdopt.cmd" doctor --json
if ($LASTEXITCODE -ne 0 -or -not ($health | ConvertFrom-Json).is_usable) {
    throw "Portable doctor failed"
}
& "$root/usdopt-gui.cmd" --startup-smoke-test
if ($LASTEXITCODE -ne 0) { throw "Extracted GUI startup failed" }
Write-Host "Verified $($zip.Name) using NVIDIA $RuntimeVersion. SHA256 $hash"
Write-Output $root
