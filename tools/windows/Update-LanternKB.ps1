#Requires -Version 5.1
<#
.SYNOPSIS
Safely replaces the LanternKB Windows executable without replacing user data.

.DESCRIPTION
The updater refuses to operate while the installed LanternKB.exe is running.
It backs up the exact active configuration and previous executable, stages the
candidate beside the destination, and atomically replaces only LanternKB.exe.
The JSON configuration, SQLite database, backups, source folders, logs, and
other installation files are never intentionally modified. SHA-256 snapshots
are taken before and after the swap; a data mismatch triggers executable rollback.

Run once with -WhatIf to preview. Stop LanternKB cleanly before a real update.
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDirectory,

    [Parameter(Mandatory = $true)]
    [string]$NewExecutable,

    [string]$ConfigPath,

    [string]$DatabasePath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-KbPath {
    param(
        [Parameter(Mandatory = $true)][string]$Value,
        [Parameter(Mandatory = $true)][string]$BaseDirectory
    )

    if ([string]::IsNullOrWhiteSpace($Value)) {
        throw 'A configured path is empty.'
    }

    $expanded = [Environment]::ExpandEnvironmentVariables($Value.Trim())
    if ($expanded -eq '~') {
        $expanded = $HOME
    }
    elseif ($expanded.StartsWith('~\') -or $expanded.StartsWith('~/')) {
        $expanded = Join-Path $HOME ($expanded.Substring(2))
    }

    if (-not [IO.Path]::IsPathRooted($expanded)) {
        $expanded = Join-Path $BaseDirectory $expanded
    }

    return [IO.Path]::GetFullPath($expanded)
}

function Get-SafeFilesUnderRoot {
    param([Parameter(Mandatory = $true)][string]$Root)

    if (-not [IO.Directory]::Exists($Root)) {
        return
    }

    $rootAttributes = [IO.File]::GetAttributes($Root)
    if (($rootAttributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        Write-Warning "Skipping reparse-point data root during hashing: $Root"
        return
    }

    $pending = New-Object System.Collections.Stack
    $pending.Push($Root)

    while ($pending.Count -gt 0) {
        $current = [string]$pending.Pop()
        foreach ($entry in [IO.Directory]::EnumerateFileSystemEntries($current)) {
            $attributes = [IO.File]::GetAttributes($entry)
            if (($attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                continue
            }

            if (($attributes -band [IO.FileAttributes]::Directory) -ne 0) {
                $pending.Push($entry)
            }
            else {
                Write-Output $entry
            }
        }
    }
}

function Add-FileToManifest {
    param(
        [Parameter(Mandatory = $true)][hashtable]$Manifest,
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$ExcludedExecutable
    )

    if (-not [IO.File]::Exists($Path)) {
        return
    }

    $fullPath = [IO.Path]::GetFullPath($Path)
    if ([StringComparer]::OrdinalIgnoreCase.Equals($fullPath, $ExcludedExecutable)) {
        return
    }

    if (-not $Manifest.ContainsKey($fullPath)) {
        $Manifest[$fullPath] = (Get-FileHash -LiteralPath $fullPath -Algorithm SHA256).Hash
    }
}

function Get-DataManifest {
    param(
        [Parameter(Mandatory = $true)][string]$InstallationRoot,
        [Parameter(Mandatory = $true)][string[]]$SourceRoots,
        [Parameter(Mandatory = $true)][string]$DatabaseFile,
        [Parameter(Mandatory = $true)][string]$ActiveConfig,
        [Parameter(Mandatory = $true)][string]$ExecutableToExclude
    )

    $manifest = @{}

    # Hash every existing file under the installation, excluding only the
    # executable that this operation is explicitly authorised to replace.
    foreach ($file in (Get-SafeFilesUnderRoot -Root $InstallationRoot)) {
        Add-FileToManifest -Manifest $manifest -Path $file -ExcludedExecutable $ExecutableToExclude
    }

    # Hash external configured document roots independently. Missing roots are
    # reported but never created, and reparse points are not traversed.
    foreach ($root in $SourceRoots) {
        if (-not [IO.Directory]::Exists($root)) {
            Write-Warning "Configured source folder is currently unavailable; it will not be created: $root"
            continue
        }
        foreach ($file in (Get-SafeFilesUnderRoot -Root $root)) {
            Add-FileToManifest -Manifest $manifest -Path $file -ExcludedExecutable $ExecutableToExclude
        }
    }

    # Include the database, its SQLite sidecars, and sibling backups even when
    # the database is outside the installation directory.
    $databaseParent = Split-Path -Parent $DatabaseFile
    $databasePrefix = [IO.Path]::GetFileName($DatabaseFile)
    foreach ($file in [IO.Directory]::EnumerateFiles($databaseParent)) {
        if ([IO.Path]::GetFileName($file).StartsWith(
            $databasePrefix, [StringComparison]::OrdinalIgnoreCase
        )) {
            Add-FileToManifest -Manifest $manifest -Path $file -ExcludedExecutable $ExecutableToExclude
        }
    }

    # Preserve the active configuration and adjacent migration backups if the
    # caller keeps it outside the installation directory.
    $configParent = Split-Path -Parent $ActiveConfig
    $configPrefix = [IO.Path]::GetFileName($ActiveConfig)
    foreach ($file in [IO.Directory]::EnumerateFiles($configParent)) {
        if ([IO.Path]::GetFileName($file).StartsWith(
            $configPrefix, [StringComparison]::OrdinalIgnoreCase
        )) {
            Add-FileToManifest -Manifest $manifest -Path $file -ExcludedExecutable $ExecutableToExclude
        }
    }

    return ,$manifest
}

function Get-UniqueBackupPath {
    param(
        [Parameter(Mandatory = $true)][string]$OriginalPath,
        [Parameter(Mandatory = $true)][string]$Timestamp
    )

    $candidate = "$OriginalPath.pre-update-$Timestamp.bak"
    $suffix = 1
    while ([IO.File]::Exists($candidate)) {
        $candidate = "$OriginalPath.pre-update-$Timestamp-$suffix.bak"
        $suffix++
    }
    return $candidate
}

function Assert-ManifestUnchanged {
    param([Parameter(Mandatory = $true)][hashtable]$Manifest)

    $differences = New-Object System.Collections.Generic.List[string]
    foreach ($path in $Manifest.Keys) {
        if (-not [IO.File]::Exists($path)) {
            $differences.Add("Missing: $path")
            continue
        }
        $actualHash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
        if ($actualHash -ne $Manifest[$path]) {
            $differences.Add("Changed: $path")
        }
    }
    return ,$differences
}

$installationRoot = (Resolve-Path -LiteralPath $InstallDirectory).Path
$installationRoot = [IO.Path]::GetFullPath($installationRoot)
$targetExecutable = [IO.Path]::GetFullPath((Join-Path $installationRoot 'LanternKB.exe'))
$candidateExecutable = (Resolve-Path -LiteralPath $NewExecutable).Path
$candidateExecutable = [IO.Path]::GetFullPath($candidateExecutable)

if (-not [IO.File]::Exists($targetExecutable)) {
    throw "The installed executable was not found: $targetExecutable"
}
if (-not [IO.File]::Exists($candidateExecutable)) {
    throw "The candidate executable was not found: $candidateExecutable"
}
if ([StringComparer]::OrdinalIgnoreCase.Equals($targetExecutable, $candidateExecutable)) {
    throw 'The candidate executable must be a separate file from the installed LanternKB.exe.'
}
if ((Get-Item -LiteralPath $candidateExecutable).Length -le 0) {
    throw 'The candidate executable is empty.'
}

# Refuse to swap an executable while the installed service is still running.
# If Windows cannot reliably report the process path, fail closed.
try {
    $runningProcesses = @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'LanternKB.exe'")
}
catch {
    throw "Could not reliably check whether LanternKB.exe is running. Stop LanternKB and retry. Details: $($_.Exception.Message)"
}
foreach ($process in $runningProcesses) {
    if ([string]::IsNullOrWhiteSpace($process.ExecutablePath)) {
        throw 'A LanternKB.exe process is running but its executable path could not be verified. Stop it and retry.'
    }
    $runningPath = [IO.Path]::GetFullPath($process.ExecutablePath)
    if ([StringComparer]::OrdinalIgnoreCase.Equals($runningPath, $targetExecutable)) {
        throw 'LanternKB is still running from this installation. Stop it cleanly (Ctrl+C in its console or stop its service) before updating.'
    }
}

if ([string]::IsNullOrWhiteSpace($ConfigPath)) {
    if (-not [string]::IsNullOrWhiteSpace($env:LANTERN_KB_CONFIG)) {
        $ConfigPath = $env:LANTERN_KB_CONFIG
    }
    else {
        $ConfigPath = Join-Path $installationRoot 'lantern_kb.json'
    }
}
$activeConfig = Resolve-KbPath -Value $ConfigPath -BaseDirectory $installationRoot
if (-not [IO.File]::Exists($activeConfig)) {
    throw "The active LanternKB configuration was not found: $activeConfig"
}

try {
    $configurationText = [IO.File]::ReadAllText($activeConfig)
    $configuration = $configurationText | ConvertFrom-Json -ErrorAction Stop
}
catch {
    throw "The active configuration could not be read as strict JSON. No files were changed. Repair it with LanternKB's safe config recovery or provide a verified config path. Details: $($_.Exception.Message)"
}

$pathsSection = $configuration.paths
if ($null -eq $pathsSection) {
    throw 'The configuration has no paths section; refusing to guess the database or source folders.'
}

$dataBaseDirectory = $installationRoot
if (-not [string]::IsNullOrWhiteSpace($env:LANTERN_KB_DIR)) {
    $dataBaseDirectory = Resolve-KbPath -Value $env:LANTERN_KB_DIR -BaseDirectory $installationRoot
}

if (-not [string]::IsNullOrWhiteSpace($DatabasePath)) {
    $databaseValue = $DatabasePath
}
elseif (-not [string]::IsNullOrWhiteSpace($env:KB_DATABASE)) {
    $databaseValue = $env:KB_DATABASE
}
elseif (-not [string]::IsNullOrWhiteSpace([string]$pathsSection.database_file)) {
    $databaseValue = [string]$pathsSection.database_file
}
else {
    $databaseValue = 'lantern_knowledge.sqlite3'
}
$databaseFile = Resolve-KbPath -Value $databaseValue -BaseDirectory $dataBaseDirectory
if (-not [IO.File]::Exists($databaseFile)) {
    throw "The configured SQLite database was not found: $databaseFile. No replacement was attempted."
}

$sourceValues = @()
if (-not [string]::IsNullOrWhiteSpace($env:DOCS_DIR)) {
    $sourceValues = @($env:DOCS_DIR)
}
elseif ($null -ne $pathsSection.document_directories) {
    $sourceValues = @($pathsSection.document_directories)
}
elseif (-not [string]::IsNullOrWhiteSpace([string]$pathsSection.documents_directory)) {
    $sourceValues = @([string]$pathsSection.documents_directory)
}
else {
    $sourceValues = @('docs')
}

$sourceRoots = New-Object System.Collections.Generic.List[string]
$sourceSeen = @{}
foreach ($sourceValue in $sourceValues) {
    if ([string]::IsNullOrWhiteSpace([string]$sourceValue)) {
        throw 'The configured document directory list contains an empty path; refusing to guess which data to protect.'
    }
    $resolvedRoot = Resolve-KbPath -Value ([string]$sourceValue) -BaseDirectory $dataBaseDirectory
    if (-not $sourceSeen.ContainsKey($resolvedRoot)) {
        $sourceSeen[$resolvedRoot] = $true
        $sourceRoots.Add($resolvedRoot)
    }
}

$configOriginalHash = (Get-FileHash -LiteralPath $activeConfig -Algorithm SHA256).Hash
$oldExecutableHash = (Get-FileHash -LiteralPath $targetExecutable -Algorithm SHA256).Hash
$newExecutableHash = (Get-FileHash -LiteralPath $candidateExecutable -Algorithm SHA256).Hash

$manifest = Get-DataManifest -InstallationRoot $installationRoot -SourceRoots $sourceRoots.ToArray() -DatabaseFile $databaseFile -ActiveConfig $activeConfig -ExecutableToExclude $targetExecutable

Write-Output "Installation: $installationRoot"
Write-Output "Candidate SHA-256: $newExecutableHash"
Write-Output "Protected files in SHA-256 snapshot: $($manifest.Count)"
Write-Output "Configured source folders: $($sourceRoots.Count)"
Write-Output "Active config SHA-256: $configOriginalHash"
Write-Output 'Planned change: replace LanternKB.exe only; retain config, database, backups, source folders, logs and other files.'

if (-not $PSCmdlet.ShouldProcess(
    $targetExecutable,
    "Replace executable with candidate SHA-256 $newExecutableHash"
)) {
    Write-Output 'Preview only. No files were changed.'
    return
}

$timestamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
$executableBackup = Get-UniqueBackupPath -OriginalPath $targetExecutable -Timestamp $timestamp
$configBackup = Get-UniqueBackupPath -OriginalPath $activeConfig -Timestamp $timestamp
$stagingExecutable = Join-Path $installationRoot ('.LanternKB.' + [Guid]::NewGuid().ToString('N') + '.tmp')
$rollbackExecutable = Join-Path $installationRoot ('.LanternKB.rollback.' + [Guid]::NewGuid().ToString('N') + '.tmp')
$replaceBackup = Join-Path $installationRoot ('.LanternKB.replace.' + [Guid]::NewGuid().ToString('N') + '.bak')
$rollbackSwapBackup = Join-Path $installationRoot ('.LanternKB.rollback-swap.' + [Guid]::NewGuid().ToString('N') + '.bak')
$executableReplaced = $false
$rollbackCompleted = $false

try {
    # Backups are exact copies; configuration itself is deliberately not edited.
    [IO.File]::Copy($targetExecutable, $executableBackup, $false)
    [IO.File]::Copy($activeConfig, $configBackup, $false)

    if ((Get-FileHash -LiteralPath $executableBackup -Algorithm SHA256).Hash -ne $oldExecutableHash) {
        throw 'Executable backup verification failed; the installed executable was not replaced.'
    }
    if ((Get-FileHash -LiteralPath $configBackup -Algorithm SHA256).Hash -ne $configOriginalHash) {
        throw 'Configuration backup verification failed; the installed executable was not replaced.'
    }

    [IO.File]::Copy($candidateExecutable, $stagingExecutable, $false)
    if ((Get-FileHash -LiteralPath $stagingExecutable -Algorithm SHA256).Hash -ne $newExecutableHash) {
        throw 'Staged executable hash does not match the candidate.'
    }

    # Staging is in the destination directory, so File.Replace uses a same-volume
    # atomic replacement. The old executable backup remains available for rollback.
    # Windows File.Replace requires a backup path. This short-lived swap
    # backup is verified against the durable pre-update backup and then removed.
    [IO.File]::Replace($stagingExecutable, $targetExecutable, $replaceBackup)
    $executableReplaced = $true
    if ((Get-FileHash -LiteralPath $replaceBackup -Algorithm SHA256).Hash -ne $oldExecutableHash) {
        throw 'Atomic replacement backup did not match the previous executable.'
    }
    [IO.File]::Delete($replaceBackup)

    $differences = Assert-ManifestUnchanged -Manifest $manifest
    if ($differences.Count -gt 0) {
        [IO.File]::Copy($executableBackup, $rollbackExecutable, $false)
        [IO.File]::Replace($rollbackExecutable, $targetExecutable, $rollbackSwapBackup)
        $rollbackCompleted = $true
        if ([IO.File]::Exists($rollbackSwapBackup)) {
            [IO.File]::Delete($rollbackSwapBackup)
        }
        throw "Protected installation data changed during the update; the old executable was restored. $($differences -join '; ')"
    }

    if ((Get-FileHash -LiteralPath $activeConfig -Algorithm SHA256).Hash -ne $configOriginalHash) {
        [IO.File]::Copy($executableBackup, $rollbackExecutable, $false)
        [IO.File]::Replace($rollbackExecutable, $targetExecutable, $rollbackSwapBackup)
        $rollbackCompleted = $true
        if ([IO.File]::Exists($rollbackSwapBackup)) {
            [IO.File]::Delete($rollbackSwapBackup)
        }
        throw 'The active configuration changed during the update; the old executable was restored.'
    }

    [pscustomobject]@{
        Status = 'Updated'
        Executable = $targetExecutable
        PreviousExecutableBackup = $executableBackup
        ConfigurationBackup = $configBackup
        ConfigurationPreserved = $true
        DatabasePreserved = $true
        ProtectedFileCount = $manifest.Count
        NewExecutableSha256 = $newExecutableHash
        Message = 'Only LanternKB.exe was replaced. Start LanternKB normally; application startup will apply any missing configuration defaults.'
    }
}
catch {
    if ($executableReplaced -and -not $rollbackCompleted) {
        try {
            [IO.File]::Copy($executableBackup, $rollbackExecutable, $false)
            [IO.File]::Replace($rollbackExecutable, $targetExecutable, $rollbackSwapBackup)
            $rollbackCompleted = $true
            if ([IO.File]::Exists($rollbackSwapBackup)) {
                [IO.File]::Delete($rollbackSwapBackup)
            }
            Write-Warning 'The update failed; the previous executable was restored.'
        }
        catch {
            throw "Update failed and automatic executable rollback also failed. Previous executable backup: $executableBackup. Rollback error: $($_.Exception.Message)"
        }
    }
    throw
}
finally {
    foreach ($temporaryPath in @($stagingExecutable, $rollbackExecutable, $replaceBackup, $rollbackSwapBackup)) {
        if ([IO.File]::Exists($temporaryPath)) {
            try {
                [IO.File]::Delete($temporaryPath)
            }
            catch {
                Write-Warning "Could not remove temporary update file: $temporaryPath"
            }
        }
    }
}
