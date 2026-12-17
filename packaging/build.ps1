#Requires -Version 5.1
# ASCII source intentionally supports Windows PowerShell 5.1 without a UTF-8 BOM.
[CmdletBinding()]
param(
    [switch]$Clean,
    [switch]$SkipInstaller,
    [string]$Version = '',
    [string]$IsccPath = ''
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Python = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { throw 'Run setup.ps1 first: .venv Python is missing.' }
& $Python -c "import struct,platform; assert struct.calcsize('P')==8 and platform.machine().upper() in ('AMD64','X86_64')"
if ($LASTEXITCODE -ne 0) { throw '64-bit x64 Python is required.' }
$actualVersion = (& $Python -c 'from yhshell import __version__; print(__version__)').Trim()
if ($LASTEXITCODE -ne 0 -or $actualVersion -notmatch '^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$') { throw "Invalid stable X.Y.Z app version: $actualVersion" }
if ($Version -and $Version.TrimStart('v') -ne $actualVersion) { throw "Version $Version differs from code version $actualVersion" }
$Version = $actualVersion
$Dist = Join-Path $Root 'dist\yhShell'
$DistRoot = Join-Path $Root 'dist'
$Zip = Join-Path $DistRoot "yhShell-$Version-windows-x64.zip"
$Sha = Join-Path $DistRoot 'SHA256SUMS.txt'
$Spec = Join-Path $Root 'packaging\yhShell.spec'
$PyInstaller = Join-Path $Root '.venv\Scripts\pyinstaller.exe'

function Stop-DistProcesses {
    # A running copy of the app keeps files such as _internal\base_library.zip locked.
    $prefix = "$Dist\"
    $running = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $path = $null
        try { $path = $_.Path } catch { $path = $null }
        $path -and $path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
    })
    foreach ($proc in $running) {
        Write-Host "Stopping running build output process: $($proc.ProcessName) ($($proc.Id))"
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        try { [void]$proc.WaitForExit(5000) } catch { }
    }
}

function Set-InstallerElevatedManifest {
    # Inno Setup's setup loader defaults to an asInvoker manifest and extracts
    # itself to %TEMP% before elevating. On machines where a standard token
    # cannot create that temp directory (for example sandboxed/restricted
    # profiles), Setup fails before any UAC prompt. Patch the same-length
    # manifest placeholder so Windows elevates before the loader runs.
    param([Parameter(Mandatory = $true)][string]$Path)
    $oldText = 'level="asInvoker"            uiAccess'
    $newText = 'level="requireAdministrator" uiAccess'
    if ($oldText.Length -ne $newText.Length) { throw 'Installer manifest patch length mismatch.' }
    $latin1 = [System.Text.Encoding]::GetEncoding(28591)
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    $text = $latin1.GetString($bytes)
    if ($text.Contains($newText)) { return }
    if (-not $text.Contains($oldText)) { throw 'Unable to locate installer asInvoker manifest.' }
    $patched = $latin1.GetBytes($text.Replace($oldText, $newText))
    # Antivirus scanners briefly map a freshly compiled Setup executable, which
    # makes WriteAllBytes fail with "file has a user-mapped section open".
    $maxAttempts = 5
    for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
        try {
            [System.IO.File]::WriteAllBytes($Path, $patched)
            return
        } catch [System.IO.IOException] {
            if ($attempt -eq $maxAttempts) {
                throw "Failed to patch installer manifest after $maxAttempts attempts: $($_.Exception.Message)"
            }
            Write-Host "Installer manifest patch attempt $attempt failed (file mapped?); retrying in 2s..."
            Start-Sleep -Seconds 2
        }
    }
}

function New-DistributionZip {
    param([string]$SourceDir, [string]$DestinationPath)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $tempZip = "$DestinationPath.tmp"
    $maxAttempts = 5
    for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
        try {
            if (Test-Path -LiteralPath $tempZip) { Remove-Item -LiteralPath $tempZip -Force }
            [System.IO.Compression.ZipFile]::CreateFromDirectory(
                $SourceDir,
                $tempZip,
                [System.IO.Compression.CompressionLevel]::Optimal,
                $false
            )
            Move-Item -LiteralPath $tempZip -Destination $DestinationPath -Force
            return
        } catch {
            if (Test-Path -LiteralPath $tempZip) { Remove-Item -LiteralPath $tempZip -Force -ErrorAction SilentlyContinue }
            if ($attempt -eq $maxAttempts) {
                throw "Failed to create archive after $maxAttempts attempts: $($_.Exception.Message)"
            }
            Write-Host "Archive attempt $attempt failed (file in use?); retrying in 2s..."
            Start-Sleep -Seconds 2
        }
    }
}

if (-not (Test-Path $PyInstaller)) {
    & $Python -m pip install 'pyinstaller==6.22.3'
    if ($LASTEXITCODE -ne 0) { throw 'Failed to install PyInstaller.' }
}
# Only the fixed workspace build output may be removed.
Stop-DistProcesses
if ($Clean -and (Test-Path $DistRoot)) {
    $resolved = (Resolve-Path -LiteralPath $DistRoot).Path
    if ($resolved -ne "$Root\dist") { throw "Unexpected cleanup target: $resolved" }
    Write-Host "Removing verified output directory: $resolved"
    Remove-Item -LiteralPath $resolved -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $DistRoot | Out-Null
& $PyInstaller '--noconfirm' '--clean' $Spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
if (-not (Test-Path (Join-Path $Dist 'yhShell.exe'))) { throw 'Missing yhShell.exe.' }
# Copy public release instructions into both distributions; never copy user data.
Copy-Item -LiteralPath (Join-Path $Root 'packaging\PORTABLE.txt') -Destination (Join-Path $Dist 'README.txt') -Force
Stop-DistProcesses
if (Test-Path $Zip) {
    Write-Host "Replacing verified archive: $Zip"
    if ((Split-Path $Zip -Parent) -ne $DistRoot) { throw 'Unexpected ZIP output path.' }
}
New-DistributionZip -SourceDir $Dist -DestinationPath $Zip
$hash = (Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $(Split-Path $Zip -Leaf)" | Set-Content -LiteralPath $Sha -Encoding ASCII
$installer = $null
if (-not $SkipInstaller) {
    $compiler = @(
        $IsccPath,
        (Get-Command ISCC.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
        (Join-Path $Root '.tools\InnoSetup\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 7\ISCC.exe'),
        'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
        'C:\Program Files (x86)\Inno Setup 7\ISCC.exe',
        'C:\Program Files\Inno Setup 6\ISCC.exe',
        'C:\Program Files\Inno Setup 7\ISCC.exe'
    ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $compiler) { throw 'Portable ZIP built. Install Inno Setup 6.3+ or pass -IsccPath; use -SkipInstaller for ZIP only.' }
    $setupPath = Join-Path $DistRoot "yhShell-Setup-$Version-windows-x64.exe"
    $isccArgs = @(
        "/DMyAppVersion=$Version",
        "/DMySourceDir=$Dist",
        "/DMyOutputDir=$DistRoot",
        (Join-Path $Root 'packaging\yhShell.iss')
    )
    $compiled = $false
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        & $compiler @isccArgs
        if ($LASTEXITCODE -eq 0) { $compiled = $true; break }
        if ($attempt -lt 3) {
            Write-Host "Inno Setup compile failed (attempt $attempt/3), retrying in 2s..."
            Start-Sleep -Seconds 2
        }
    }
    if (-not $compiled) { throw 'Inno Setup build failed.' }
    Set-InstallerElevatedManifest -Path $setupPath
    $installer = Get-Item $setupPath
    $ihash = (Get-FileHash -LiteralPath $installer.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    Add-Content -LiteralPath $Sha -Value "$ihash  $($installer.Name)" -Encoding ASCII
}
Write-Host "Portable ZIP: $Zip"
if ($installer) { Write-Host "Installer: $($installer.FullName)" }
Write-Host "Checksums: $Sha"
