# LanternKB SQLite backup and restore

SQLite is the authoritative knowledge store. It contains the imported extracted
text, chunk metadata, and embedding vectors. The documents folder is an optional
re-import source; it is not a substitute for the database after source files
have been deleted.

This guide is for Windows PowerShell. Replace the example paths with the actual
`paths.database_file` value from `lantern_kb.json`. Relative database paths
are resolved from the application directory.

## Before a backup

A routine backup does **not** require stopping LanternKB when you use SQLite's
online-backup API below. SQLite takes a consistent snapshot of the live database,
including committed transactions that are still in the WAL. The backup is a
standalone database; do not copy the main database file and its sidecars by hand.

If you prefer to make an offline backup instead, stop LanternKB cleanly first.
If it is running in a console, use Ctrl+C or Ctrl+Break and wait for the process
to exit. If it is managed by a service or scheduled task, stop it through that
manager. Do not use Task Manager's **End task** or `Stop-Process -Force` for a
normal shutdown.

Confirm the database path in `lantern_kb.json`. The examples below use
`C:\LanternKB\lantern_knowledge.sqlite3`.

## Create a consistent backup

Use Python's SQLite online-backup API rather than copying a database that may
have active WAL state. This script can run while LanternKB is serving requests.
Run it from the project directory where `uv` and the project dependencies are
installed.

```powershell
$Database = 'C:\LanternKB\lantern_knowledge.sqlite3'
$BackupDirectory = 'C:\LanternKB\backups'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$Backup = Join-Path $BackupDirectory "lantern_knowledge-$Stamp.sqlite3"

New-Item -ItemType Directory -Force -Path $BackupDirectory | Out-Null
$env:LANTERN_KB_BACKUP_SOURCE = $Database
$env:LANTERN_KB_BACKUP_DEST = $Backup

@'
import os
import sqlite3
import tempfile
from contextlib import closing

source_path = os.environ["LANTERN_KB_BACKUP_SOURCE"]
backup_path = os.environ["LANTERN_KB_BACKUP_DEST"]
backup_directory = os.path.dirname(os.path.abspath(backup_path))
fd, temporary_path = tempfile.mkstemp(
    prefix=".lanternkb-backup-", suffix=".partial", dir=backup_directory
)
os.close(fd)

try:
    with closing(sqlite3.connect(source_path, timeout=30)) as source, closing(
        sqlite3.connect(temporary_path, timeout=30)
    ) as backup:
        source.backup(backup, pages=256, sleep=0.1)

    with closing(sqlite3.connect(temporary_path, timeout=30)) as check:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
        documents = check.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chunks = check.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        tables = {
            row[0] for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        has_asset_table = "image_assets" in tables
        has_occurrence_table = "image_occurrences" in tables
        if has_asset_table != has_occurrence_table:
            raise RuntimeError("Database has an incomplete image-storage schema.")

        image_assets = 0
        image_occurrences = 0
        image_bytes = 0
        if has_asset_table:
            image_assets = check.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0]
            image_occurrences = check.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0]
            image_bytes = check.execute(
                "SELECT COALESCE(SUM(byte_size), 0) FROM image_assets"
            ).fetchone()[0]

            # SQLite page checks do not verify that BLOBs match their content hashes.
            # Stream each asset separately to keep memory bounded by one image.
            import hashlib
            for content_hash, byte_size, data in check.execute(
                "SELECT content_hash, byte_size, data FROM image_assets ORDER BY id"
            ):
                blob = bytes(data)
                if len(blob) != byte_size or hashlib.sha256(blob).hexdigest() != content_hash:
                    raise RuntimeError(f"Image asset integrity failed: {content_hash}")

        foreign_key_errors = check.execute("PRAGMA foreign_key_check").fetchall()

    if integrity != "ok":
        raise RuntimeError(f"Backup integrity check failed: {integrity}")
    if foreign_key_errors:
        raise RuntimeError(f"Backup foreign-key check failed: {foreign_key_errors[:5]}")

    # Publish only a fully copied and verified backup. The temporary file is
    # created in the destination directory so os.replace stays on one volume.
    os.replace(temporary_path, backup_path)
except BaseException:
    try:
        os.remove(temporary_path)
    except FileNotFoundError:
        pass
    raise

print(f"Backup: {backup_path}")
print(f"Integrity: {integrity}")
print("Foreign keys: ok")
print(f"Documents: {documents}")
print(f"Chunks: {chunks}")
print(f"Image assets: {image_assets}")
print(f"Image occurrences: {image_occurrences}")
print(f"Stored image bytes: {image_bytes}")
'@ | uv run python -
if ($LASTEXITCODE -ne 0) {
    Remove-Item Env:\LANTERN_KB_BACKUP_SOURCE -ErrorAction SilentlyContinue
    Remove-Item Env:\LANTERN_KB_BACKUP_DEST -ErrorAction SilentlyContinue
    throw "Backup failed; no verified backup was published."
}

Get-Item -LiteralPath $Backup | Select-Object FullName, Length
Get-FileHash -LiteralPath $Backup -Algorithm SHA256
Remove-Item Env:\LANTERN_KB_BACKUP_SOURCE
Remove-Item Env:\LANTERN_KB_BACKUP_DEST
```

Keep the backup file and its SHA-256 result together. Store another copy on a
different physical drive or protected location. A backup on the same disk is
not protection against disk failure.

## Restore a verified backup

Restoring replaces the configured database. Do not do this while LanternKB is
running.

1. Stop LanternKB cleanly and confirm its listener has stopped.
2. Verify the backup's SHA-256 against the value recorded when it was created:

   ```powershell
   Get-FileHash -LiteralPath 'C:\LanternKB\backups\lantern_knowledge-YYYYMMDD-HHMMSS.sqlite3' -Algorithm SHA256
   ```

3. Create a separate safety backup of the current database before replacing it.
   Use the backup procedure above with a new destination filename.
4. Move any old SQLite sidecar files out of the way. Never combine a restored
   database with a WAL, shared-memory, or rollback-journal file left over from
   the database it replaces:

   ```powershell
   $Database = 'C:\LanternKB\lantern_knowledge.sqlite3'
   $DatabaseDirectory = Split-Path -Parent $Database
   $Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
   $SidecarArchive = Join-Path $DatabaseDirectory "recovery-sidecars-$Stamp"
   New-Item -ItemType Directory -Force -Path $SidecarArchive | Out-Null

   foreach ($Suffix in @('-wal', '-shm', '-journal')) {
       $Sidecar = "$Database$Suffix"
       if (Test-Path -LiteralPath $Sidecar) {
           Move-Item -LiteralPath $Sidecar -Destination $SidecarArchive
       }
   }
   ```

5. Copy the verified backup to a staging file beside the configured database.
   Keeping it on the same volume allows the final rename to be atomic:

   ```powershell
   $RestoreStaging = "$Database.restore-$Stamp"
   Copy-Item -LiteralPath 'C:\LanternKB\backups\lantern_knowledge-YYYYMMDD-HHMMSS.sqlite3' -Destination $RestoreStaging
   ```

6. Verify the staging database before replacing the current database:

   ```powershell
   $env:LANTERN_KB_VERIFY_DATABASE = $RestoreStaging
   @'
   import os
   import sqlite3
   from contextlib import closing

   path = os.environ["LANTERN_KB_VERIFY_DATABASE"]
   with closing(sqlite3.connect(path)) as db:
       integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
       documents = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
       chunks = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
       tables = {
           row[0] for row in db.execute(
               "SELECT name FROM sqlite_master WHERE type = 'table'"
           )
       }
       has_asset_table = "image_assets" in tables
       has_occurrence_table = "image_occurrences" in tables
       if has_asset_table != has_occurrence_table:
           raise RuntimeError("Database has an incomplete image-storage schema.")
       image_assets = 0
       image_occurrences = 0
       image_bytes = 0
       if has_asset_table:
           image_assets = db.execute("SELECT COUNT(*) FROM image_assets").fetchone()[0]
           image_occurrences = db.execute("SELECT COUNT(*) FROM image_occurrences").fetchone()[0]
           image_bytes = db.execute("SELECT COALESCE(SUM(byte_size), 0) FROM image_assets").fetchone()[0]
           import hashlib
           for content_hash, byte_size, data in db.execute(
               "SELECT content_hash, byte_size, data FROM image_assets ORDER BY id"
           ):
               blob = bytes(data)
               if len(blob) != byte_size or hashlib.sha256(blob).hexdigest() != content_hash:
                   raise RuntimeError(f"Image asset integrity failed: {content_hash}")
       foreign_key_errors = db.execute("PRAGMA foreign_key_check").fetchall()
   print(
       f"Integrity: {integrity}; documents: {documents}; chunks: {chunks}; "
       f"image assets: {image_assets}; image occurrences: {image_occurrences}; "
       f"image bytes: {image_bytes}; foreign-key errors: {len(foreign_key_errors)}"
   )
   if integrity != "ok" or foreign_key_errors:
       raise SystemExit("Restored database failed its integrity checks.")
   '@ | uv run python -
   if ($LASTEXITCODE -ne 0) {
       Remove-Item Env:\LANTERN_KB_VERIFY_DATABASE -ErrorAction SilentlyContinue
       throw "Staging database verification failed; the current database was not replaced."
   }
   Remove-Item Env:\LANTERN_KB_VERIFY_DATABASE
   ```

   The integrity result must be `ok`, foreign-key errors must be zero, and the
   document/chunk counts should match the backup you verified.

7. Only after staging verification succeeds, move the old database into the
   recovery archive and publish the verified staging file:

   ```powershell
   if (Test-Path -LiteralPath $Database) {
       Move-Item -LiteralPath $Database -Destination (Join-Path $SidecarArchive 'previous-database.sqlite3')
   }
   Move-Item -LiteralPath $RestoreStaging -Destination $Database
   ```

   The previous main database and its sidecars remain together in the archive.
   If the final move fails, the previous database is still recoverable there.

8. Start LanternKB. Check `/health` for the expected document and chunk counts,
   a ready cache, and the configured database path. Then test a known question
   whose answer comes from an imported document.

Do not delete the safety backup or archived sidecars until the restored service
has passed those checks.

## Recovery rules

- If the original documents are still available but the SQLite database is
  lost, configure `paths.document_directories` to the source folders (or use
  the legacy `paths.documents_directory` setting), create a fresh database,
  and run `POST /reindex`.
- If the original documents have also been lost, restore SQLite from a verified
  backup. The database preserves all knowledge that had been imported.
- Moving or deleting the documents folder must never be treated as a reason to
  recreate or clear the database.
- Changing `paths.database_file` selects a different knowledge store; it does
  not move or copy the old database.
- Git rollback does not roll back SQLite writes. Keep database backups separate
  from source-code rollback.

## Safety boundary for development testing

Use a separate database copy for destructive, migration, recovery, or
write-capable acceptance tests. Do not run experimental tests against the live
`C:\LanternKB` database until the service is stopped and a backup has been
created, integrity-checked, and hashed.
