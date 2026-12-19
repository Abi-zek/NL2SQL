<#
.SYNOPSIS
  Non-destructive migration script for moving the 18 NL2SQL app tables from bankcorp to nl2sql_app.
  Defaults to DRY-RUN mode. Pass -Execute ONLY after explicit approval and backup verification.
  Never drops, truncates, renames, or alters any table in bankcorp.
#>
param(
    [string]$PgBinDir = "C:\Program Files\PostgreSQL\18\bin",
    [string]$HostName = "localhost",
    [int]$Port = 5432,
    [string]$AdminUser = "postgres",
    [string]$SourceDb = "bankcorp",
    [string]$TargetDb = "nl2sql_app",
    [string]$BackupDir = "D:\KPMG\NL2SQL\backups",
    [switch]$RehearsalOnly,
    [switch]$Execute
)

$ErrorActionPreference = "Stop"
if ($RehearsalOnly) { $TargetDb = "nl2sql_app_rehearsal" }

$FullDump = Join-Path $BackupDir "${SourceDb}_pre_migration.dump"
$AppDump = Join-Path $BackupDir "${SourceDb}_app_tables.dump"

$Commands = @(
    "& `"$PgBinDir\pg_dump.exe`" -h $HostName -p $Port -U $AdminUser -Fc -f `"$FullDump`" $SourceDb",
    "& `"$PgBinDir\pg_dump.exe`" -h $HostName -p $Port -U $AdminUser -Fc -t metadata_snapshots -t `"catalog_*`" -t `"semantic_*`" -f `"$AppDump`" $SourceDb",
    "& `"$PgBinDir\pg_restore.exe`" -l `"$AppDump`"",
    "& `"$PgBinDir\psql.exe`" -h $HostName -p $Port -U $AdminUser -d postgres -v ON_ERROR_STOP=1 -c `"CREATE DATABASE $TargetDb;`"",
    "& `"$PgBinDir\psql.exe`" -h $HostName -p $Port -U $AdminUser -d $TargetDb -v ON_ERROR_STOP=1 -c `"CREATE EXTENSION IF NOT EXISTS vector;`"",
    "& `"$PgBinDir\pg_restore.exe`" -h $HostName -p $Port -U $AdminUser -d $TargetDb --no-owner --exit-on-error `"$AppDump`"",
    "& `"$PgBinDir\psql.exe`" -h $HostName -p $Port -U $AdminUser -d $TargetDb -v ON_ERROR_STOP=1 -c `"DELETE FROM catalog_tables WHERE table_name = 'metadata_snapshots';`""
)

if (-not $Execute) {
    Write-Output "DRY-RUN MODE (no database changes made). Commands that would run:"
    $Commands | ForEach-Object { Write-Output "  $_" }
    Write-Output "Set PGPASSWORD in your environment and pass -Execute only after explicit approval."
    exit 0
}

New-Item -ItemType Directory -Force $BackupDir | Out-Null
& "$PgBinDir\pg_dump.exe" -h $HostName -p $Port -U $AdminUser -w -Fc -f $FullDump $SourceDb
if ($LASTEXITCODE -ne 0) { throw "Full pg_dump failed." }
& "$PgBinDir\pg_dump.exe" -h $HostName -p $Port -U $AdminUser -w -Fc -t metadata_snapshots -t "catalog_*" -t "semantic_*" -f $AppDump $SourceDb
if ($LASTEXITCODE -ne 0) { throw "Selective pg_dump failed." }
& "$PgBinDir\pg_restore.exe" -l $AppDump | Out-Null
if ($LASTEXITCODE -ne 0) { throw "pg_restore -l verification failed." }
& "$PgBinDir\psql.exe" -h $HostName -p $Port -U $AdminUser -w -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE $TargetDb;"
if ($LASTEXITCODE -ne 0) { throw "CREATE DATABASE $TargetDb failed." }
& "$PgBinDir\psql.exe" -h $HostName -p $Port -U $AdminUser -w -d $TargetDb -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector;"
if ($LASTEXITCODE -ne 0) { throw "CREATE EXTENSION vector failed." }
& "$PgBinDir\pg_restore.exe" -h $HostName -p $Port -U $AdminUser -w -d $TargetDb --no-owner --exit-on-error $AppDump
if ($LASTEXITCODE -ne 0) { throw "pg_restore into $TargetDb failed." }
& "$PgBinDir\psql.exe" -h $HostName -p $Port -U $AdminUser -w -d $TargetDb -v ON_ERROR_STOP=1 -c "DELETE FROM catalog_tables WHERE table_name = 'metadata_snapshots';"
if ($LASTEXITCODE -ne 0) { throw "Cleanup of leaked metadata_snapshots catalog row failed." }
Write-Output "Migration complete on $TargetDb. Source database $SourceDb was NOT modified."
