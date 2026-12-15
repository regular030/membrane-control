[CmdletBinding()]
param(
    [string]$SourceRoot = '',
    [string]$InstallRoot = '',
    [switch]$Plan,
    [switch]$DefinitionsOnly
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$script:SetupLogPath = $null

function Get-SetupSha256 {
    param([string]$Path)
    $stream = [IO.File]::OpenRead($Path)
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '').ToLowerInvariant() }
    finally { $stream.Dispose(); $hash.Dispose() }
}

function Get-SafeChildPath {
    param([string]$Root, [string]$RelativePath)
    if ([string]::IsNullOrWhiteSpace($RelativePath) -or $RelativePath.Contains('\') -or
        [IO.Path]::IsPathRooted($RelativePath) -or $RelativePath -match '[:*?"<>|]') {
        throw "Unsafe manifest/archive path: $RelativePath"
    }
    foreach ($part in $RelativePath.Split('/')) {
        if ($part -eq '' -or $part -eq '.' -or $part -eq '..' -or $part -match '[. ]$' -or
            $part -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
            throw "Unsafe manifest/archive path: $RelativePath"
        }
    }
    $base = [IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
    $path = [IO.Path]::GetFullPath((Join-Path $base $RelativePath))
    if (-not $path.StartsWith($base + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Path escapes its intended directory: $RelativePath"
    }
    return $path
}

function Assert-NoReparsePoint {
    param([string]$Path, [string]$Root)
    $current = [IO.Path]::GetFullPath($Path)
    $base = [IO.Path]::GetFullPath($Root).TrimEnd('\', '/')
    while ($current.Length -ge $base.Length) {
        if (Test-Path -LiteralPath $current) {
            if ((Get-Item -LiteralPath $current -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Links/junctions are not allowed in the setup payload: $current"
            }
        }
        if ($current -eq $base) { break }
        $current = Split-Path -Parent $current
    }
}

function Get-CheckedSetup {
    param([string]$PayloadRoot, [string]$Destination)
    if ([string]::IsNullOrWhiteSpace($PayloadRoot)) { throw 'Payload root is required' }
    $source = [IO.Path]::GetFullPath($PayloadRoot).TrimEnd('\', '/')
    $manifestPath = Join-Path $source 'setup-manifest.json'
    Assert-NoReparsePoint -Path $manifestPath -Root $source
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($key in @('version', 'app', 'files')) {
        if ($null -eq $manifest.PSObject.Properties[$key]) { throw "Setup manifest is missing $key" }
    }
    if ($manifest.version -isnot [string] -or $manifest.version -notmatch '^\d+\.\d+\.\d+(?:[A-Za-z0-9.+-]*)$' -or
        $manifest.app -cne 'app/MembraneControl.exe') { throw 'Unsupported setup manifest version or application path' }
    if ($null -eq $manifest.files -or $manifest.files -isnot [PSCustomObject]) { throw 'Setup manifest files must be an object' }
    $files = @()
    $targets = @{}
    foreach ($entry in $manifest.files.PSObject.Properties) {
        if ($entry.Value -isnot [string] -or $entry.Value -notmatch '^[a-fA-F0-9]{64}$') { throw "Invalid SHA256 for $($entry.Name)" }
        $path = Get-SafeChildPath -Root $source -RelativePath $entry.Name
        Assert-NoReparsePoint -Path $path -Root $source
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing payload file: $($entry.Name)" }
        if ((Get-SetupSha256 -Path $path) -ine $entry.Value) { throw "SHA256 mismatch: $($entry.Name). Download setup again." }
        $target = if ($entry.Name -ceq $manifest.app) { 'MembraneControl.exe' } else { $entry.Name }
        if ($targets.ContainsKey($target)) { throw "Duplicate installed path: $target" }
        $targets[$target] = $true
        $files += [PSCustomObject]@{ Source = $path; Relative = $entry.Name; Target = $target }
    }
    $expectedFiles = @($manifest.app, 'READ-ME-FIRST.txt', 'packaging/setup_windows.ps1',
        'packaging/pair_bluetooth.ps1', 'packaging/install_cp210x.ps1', 'packaging/driver-config.json')
    foreach ($required in $expectedFiles) {
        if ($required -cnotin $manifest.files.PSObject.Properties.Name) { throw "Required file is not authenticated: $required" }
    }
    if ($files.Count -ne $expectedFiles.Count) { throw 'Unexpected files in the operator setup manifest' }
    if ([string]::IsNullOrWhiteSpace($Destination)) {
        if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) { throw 'Windows LOCALAPPDATA is unavailable' }
        $Destination = Join-Path $env:LOCALAPPDATA 'Programs/MembraneControl'
    }
    if ($Destination -match '^[A-Za-z]:(?![\\/])') { throw 'A drive-relative installation target is not allowed' }
    $fullDestination = [IO.Path]::GetFullPath($Destination)
    $destinationPath = $fullDestination.TrimEnd('\', '/')
    if ($destinationPath -eq [IO.Path]::GetPathRoot($fullDestination).TrimEnd('\', '/')) { throw 'A drive root or network share root cannot be an installation target' }
    if ($destinationPath -eq $source -or $destinationPath.StartsWith($source + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $source.StartsWith($destinationPath + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Installation and extracted payload directories must be separate' }
    return [PSCustomObject]@{ SourceRoot = $source; InstallRoot = $destinationPath; Manifest = $manifest; Files = $files }
}

function Write-SetupLog {
    param([string]$Message)
    Write-Host $Message
    if ($script:SetupLogPath) { Add-Content -LiteralPath $script:SetupLogPath -Value $Message -Encoding UTF8 }
}

function ConvertTo-ShortcutArgument {
    param([string]$Value)
    if ($Value.Contains('"')) { throw 'A shortcut path cannot contain a quote' }
    return '"' + $Value.TrimEnd('\') + '"'
}

function Get-SetupShortcutSpecs {
    param([string]$Destination)
    $powershell = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    foreach ($item in @(@{Name='Membrane Control'; Script=$null},
        @{Name='Pair Bluetooth controller'; Script='pair_bluetooth.ps1'},
        @{Name='USB driver help'; Script='install_cp210x.ps1'})) {
        $scriptPath = if ($item.Script) { Join-Path $Destination ('packaging/' + $item.Script) } else { $null }
        $arguments = ''
        $target = Join-Path $Destination 'MembraneControl.exe'
        if ($scriptPath) {
            $target = $powershell
            $arguments = '-NoProfile -ExecutionPolicy Bypass -File ' + (ConvertTo-ShortcutArgument $scriptPath)
            if ($item.Script -eq 'install_cp210x.ps1') {
                $arguments += ' -Root ' + (ConvertTo-ShortcutArgument $Destination)
            }
        }
        [PSCustomObject]@{Name=$item.Name;Target=$target;Arguments=$arguments;ScriptPath=$scriptPath}
    }
}

function Remove-PreviousFlashShortcuts {
    param($Shell, [string]$Location, [string]$Destination)
    # Match only links installed for this exact destination by older setup versions.
    $legacy = @{
        'Flash ESP32 dry run' = 'esp32-dry-run'
        'Flash ESP32 Bluetooth test' = 'esp32-bluetooth-dry-run'
        'Flash relay board test' = 'esp32-relay-bench'
        'Flash valve test (setup required)' = 'esp32-valve-test'
        'Flash pump voltage test' = 'esp32-pump-voltage-test'
        'Flash open-bucket pump test' = 'esp32-pump-open-bucket-test'
        'Flash full controller (setup required)' = 'esp32-physical'
        'Flash normal controller' = 'esp32-physical'
        'Flash normal controller (Bluetooth)' = 'esp32-bluetooth-physical'
    }
    $powershell = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $oldScript = Join-Path $Destination 'packaging/flash_dry_run.ps1'
    $prefix = '-NoProfile -ExecutionPolicy Bypass -File ' + (ConvertTo-ShortcutArgument $oldScript) +
        ' -InstallRoot ' + (ConvertTo-ShortcutArgument $Destination) + ' -Firmware '
    foreach ($item in $legacy.GetEnumerator()) {
        $path = Join-Path $Location ($item.Key + '.lnk')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
        try {
            Assert-NoReparsePoint -Path $path -Root $Location
            $link = $Shell.CreateShortcut($path)
            if ($link.TargetPath -ieq $powershell -and $link.WorkingDirectory -ieq $Destination -and
                $link.Arguments -ieq ($prefix + $item.Value)) {
                Remove-Item -LiteralPath $path -ErrorAction Stop
            }
        } catch { Write-SetupLog "Could not check previous shortcut $path. Kept the existing file." }
    }
}

function New-SetupShortcuts {
    param([string]$Destination)
    $shell = New-Object -ComObject WScript.Shell
    $specs = @(Get-SetupShortcutSpecs -Destination $Destination)
    $menu = Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs/Membrane Control'
    $locations = @($menu, [Environment]::GetFolderPath('DesktopDirectory')) | Select-Object -Unique
    foreach ($location in $locations) {
        if ([string]::IsNullOrWhiteSpace($location)) { throw 'Windows shortcut directory is unavailable' }
        New-Item -ItemType Directory -Path $location -Force | Out-Null
        foreach ($item in $specs) {
            if ($item.ScriptPath -and -not (Test-Path -LiteralPath $item.ScriptPath)) { continue }
            $shortcut = $shell.CreateShortcut((Join-Path $location ($item.Name + '.lnk')))
            $shortcut.WorkingDirectory = $Destination
            $shortcut.IconLocation = Join-Path $Destination 'MembraneControl.exe'
            $shortcut.TargetPath = $item.Target
            $shortcut.Arguments = $item.Arguments
            $shortcut.Save()
        }
        Remove-PreviousFlashShortcuts -Shell $shell -Location $location -Destination $Destination
    }
}

function Invoke-MembraneSetup {
    param([string]$PayloadRoot, [string]$Destination, [switch]$PlanOnly)
    # Authenticate every payload file and validate all paths BEFORE installation.
    $checked = Get-CheckedSetup -PayloadRoot $PayloadRoot -Destination $Destination
    if ($PlanOnly) {
        [PSCustomObject]@{ version=$checked.Manifest.version; installRoot=$checked.InstallRoot;
            app=(Join-Path $checked.InstallRoot 'MembraneControl.exe');
            files=$checked.Files.Count; flashes_board=$false; installs_drivers=$false;
            firmware_targets=@(); installs_build_tools=$false;
            shortcuts=@(Get-SetupShortcutSpecs -Destination $checked.InstallRoot | ForEach-Object { $_.Name });
            steps=@('Verify payload hashes', 'Copy application and connection helpers', 'Update shortcuts') } | ConvertTo-Json -Depth 5
        return
    }
    New-Item -ItemType Directory -Path $checked.InstallRoot -Force | Out-Null
    $logRoot = Join-Path $checked.InstallRoot 'logs'
    New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
    $script:SetupLogPath = Join-Path $logRoot ('setup-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    Write-SetupLog 'Installing Membrane Control for the current user. No board will be flashed and no driver is installed automatically.'
    Write-SetupLog ("Setup log: " + $script:SetupLogPath)
    try {
        foreach ($file in $checked.Files) {
            $target = Get-SafeChildPath -Root $checked.InstallRoot -RelativePath $file.Target
            Assert-NoReparsePoint -Path $target -Root $checked.InstallRoot
            New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
            Copy-Item -LiteralPath $file.Source -Destination $target -Force
        }
        New-SetupShortcuts -Destination $checked.InstallRoot
        Copy-Item -LiteralPath (Join-Path $checked.SourceRoot 'setup-manifest.json') -Destination (Join-Path $checked.InstallRoot 'setup-manifest.json') -Force
        Write-SetupLog 'Setup complete. Open Membrane Control to connect to the lab rig. Existing controller firmware and operator data are unchanged.'
        Write-SetupLog 'If Windows shows no controller COM port, use the optional USB driver help shortcut for the official driver instructions.'
    } catch {
        Write-SetupLog ("SETUP FAILED: " + $_.Exception.Message)
        Write-SetupLog 'Setup did not complete. Close the app if it is open, correct the reported problem and rerun this setup. Existing experiment data is not stored in this install folder.'
        throw
    }
}

if (-not $DefinitionsOnly) {
    if ([string]::IsNullOrWhiteSpace($SourceRoot)) { $SourceRoot = Split-Path -Parent $PSScriptRoot }
    try { Invoke-MembraneSetup -PayloadRoot $SourceRoot -Destination $InstallRoot -PlanOnly:$Plan }
    catch { Write-Host ("Setup failed: " + $_.Exception.Message) -ForegroundColor Red; exit 1 }
}
