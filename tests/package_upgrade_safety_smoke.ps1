[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$UpdaterPath,
    [Parameter(Mandatory = $true)][string]$CandidateExecutable
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-Equal {
    param([string]$Name, [string]$Expected, [string]$Actual)
    if ($Expected -ne $Actual) {
        throw "$Name mismatch. Expected '$Expected', received '$Actual'."
    }
}

function Get-Hash {
    param([string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}

$updater = (Resolve-Path -LiteralPath $UpdaterPath).Path
$candidate = (Resolve-Path -LiteralPath $CandidateExecutable).Path
$workspace = Join-Path $env:TEMP ('lanternkb-upgrade-smoke-' + [Guid]::NewGuid().ToString('N'))

try {
    $install = Join-Path $workspace 'install'
    $externalSource = Join-Path $workspace 'external-research'
    $docs = Join-Path $install 'docs'
    $backupDirectory = Join-Path $install 'backups'
    $logs = Join-Path $install 'logs'
    New-Item -ItemType Directory -Force -Path $docs, $backupDirectory, $logs, $externalSource | Out-Null

    $installedExe = Join-Path $install 'LanternKB.exe'
    $configPath = Join-Path $install 'lantern_kb.json'
    $databasePath = Join-Path $install 'lantern_knowledge.sqlite3'
    $databaseBackup = Join-Path $backupDirectory 'lantern_knowledge-before-update.sqlite3'
    $docsFile = Join-Path $docs 'known-document.txt'
    $researchFile = Join-Path $externalSource 'external-source.txt'
    $logFile = Join-Path $logs 'service.log'
    $userFile = Join-Path $install 'user-created-data.bin'

    [IO.File]::WriteAllText($installedExe, 'OLD-EXECUTABLE-SENTINEL')

    # Use a real SQLite database with an imported-knowledge row, not a byte
    # sentinel. The updater must preserve both the database and its backup.
    $env:LANTERNKB_UPGRADE_SMOKE_DB = $databasePath
    $databaseSetup = @'
import os
import sqlite3

path = os.environ["LANTERNKB_UPGRADE_SMOKE_DB"]
connection = sqlite3.connect(path)
try:
    connection.execute(
        "CREATE TABLE documents (id INTEGER PRIMARY KEY, body TEXT NOT NULL)"
    )
    connection.execute(
        "INSERT INTO documents(body) VALUES (?)",
        ("existing imported knowledge remains searchable",),
    )
    connection.commit()
    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
finally:
    connection.close()
'@
    & python -c $databaseSetup
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not create the valid SQLite database fixture.'
    }
    [IO.File]::Copy($databasePath, $databaseBackup, $false)

    [IO.File]::WriteAllText($docsFile, 'Imported document source must remain unchanged.')
    [IO.File]::WriteAllText($researchFile, 'External source folder must remain unchanged.')
    [IO.File]::WriteAllText($logFile, 'Existing log must remain untouched by this updater.')
    [IO.File]::WriteAllBytes($userFile, [byte[]](0, 1, 2, 3, 254, 255))

    $settings = [ordered]@{
        paths = [ordered]@{
            document_directories = @($docs, $externalSource)
            database_file = 'lantern_knowledge.sqlite3'
        }
        ingestion = [ordered]@{
            auto_scan = [ordered]@{
                enabled = $true
                interval_seconds = 300
                scan_on_startup = $true
            }
        }
    }
    $configText = $settings | ConvertTo-Json -Depth 10
    [IO.File]::WriteAllText($configPath, $configText, (New-Object System.Text.UTF8Encoding($false)))

    $expected = @{
        Database = Get-Hash $databasePath
        DatabaseBackup = Get-Hash $databaseBackup
        Config = Get-Hash $configPath
        Docs = Get-Hash $docsFile
        Research = Get-Hash $researchFile
        Log = Get-Hash $logFile
        UserFile = Get-Hash $userFile
    }
    $candidateHash = Get-Hash $candidate
    $oldExecutableHash = Get-Hash $installedExe

    # First prove -WhatIf performs no mutation and produces no backups.
    & $updater -InstallDirectory $install -NewExecutable $candidate -WhatIf -Confirm:$false | Out-Null
    Assert-Equal 'WhatIf executable' $oldExecutableHash (Get-Hash $installedExe)
    if (@(Get-ChildItem -LiteralPath $install -Filter '*.pre-update-*.bak' -File).Count -ne 0) {
        throw 'WhatIf created a backup; preview mode must not modify the installation.'
    }

    # Then perform a real update against this disposable installation only.
    & $updater -InstallDirectory $install -NewExecutable $candidate -Confirm:$false | Out-Null
    Assert-Equal 'Updated executable' $candidateHash (Get-Hash $installedExe)
    Assert-Equal 'Database' $expected.Database (Get-Hash $databasePath)
    Assert-Equal 'Database backup' $expected.DatabaseBackup (Get-Hash $databaseBackup)
    Assert-Equal 'Configuration' $expected.Config (Get-Hash $configPath)
    Assert-Equal 'Source document' $expected.Docs (Get-Hash $docsFile)
    Assert-Equal 'External source document' $expected.Research (Get-Hash $researchFile)
    Assert-Equal 'Log' $expected.Log (Get-Hash $logFile)
    Assert-Equal 'User-created file' $expected.UserFile (Get-Hash $userFile)

    $env:LANTERNKB_UPGRADE_SMOKE_DB_BACKUP = $databaseBackup
    $databaseVerify = @'
import os
import sqlite3

for key in ("LANTERNKB_UPGRADE_SMOKE_DB", "LANTERNKB_UPGRADE_SMOKE_DB_BACKUP"):
    connection = sqlite3.connect(os.environ[key])
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        row = connection.execute("SELECT body FROM documents WHERE id = 1").fetchone()
        assert row == ("existing imported knowledge remains searchable",)
    finally:
        connection.close()
'@
    & python -c $databaseVerify
    if ($LASTEXITCODE -ne 0) {
        throw 'SQLite integrity or knowledge-row preservation failed after the executable update.'
    }
    Remove-Item Env:LANTERNKB_UPGRADE_SMOKE_DB -ErrorAction SilentlyContinue
    Remove-Item Env:LANTERNKB_UPGRADE_SMOKE_DB_BACKUP -ErrorAction SilentlyContinue

    $exeBackups = @(Get-ChildItem -LiteralPath $install -Filter 'LanternKB.exe.pre-update-*.bak' -File)
    $configBackups = @(Get-ChildItem -LiteralPath $install -Filter 'lantern_kb.json.pre-update-*.bak' -File)
    if ($exeBackups.Count -ne 1 -or $configBackups.Count -ne 1) {
        throw "Expected exactly one executable and config backup; found $($exeBackups.Count) and $($configBackups.Count)."
    }
    Assert-Equal 'Previous executable backup' $oldExecutableHash (Get-Hash $exeBackups[0].FullName)
    Assert-Equal 'Exact config backup' $expected.Config (Get-Hash $configBackups[0].FullName)

    Write-Output 'PASS: dry-run made no changes.'
    Write-Output 'PASS: updater replaced only LanternKB.exe.'
    Write-Output 'PASS: config, database, SQLite backup, all source folders, logs and user files were preserved.'
}
finally {
    if (Test-Path -LiteralPath $workspace) {
        Remove-Item -LiteralPath $workspace -Recurse -Force
    }
}
