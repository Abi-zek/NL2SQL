<#
.SYNOPSIS
  Safe rollback template for nl2sql_app migration. Defaults to DRY-RUN mode.
  Because bankcorp's original 18 app tables are NOT dropped during initial migration,
  rollback is normally just pointing METADATA_DB_URL back to bankcorp and optionally dropping nl2sql_app.
#>
param(
    [string]$PgBinDir = "C:\Program Files\PostgreSQL\18\bin",
    [string]$HostName = "localhost",
    [int]$Port = 5432,
    [string]$AdminUser = "postgres",
    [string]$TargetDb = "nl2sql_app",
    [switch]$Execute
)

$ErrorActionPreference = "Stop"

if (-not $Execute) {
    Write-Output "DRY-RUN ROLLBACK (no database changes made):"
    Write-Output "  1. Revert METADATA_DB_URL environment variable to jdbc:postgresql://${HostName}:${Port}/bankcorp"
    Write-Output "  2. Restart metadata-service"
    Write-Output "  3. Optionally remove target DB: DROP DATABASE IF EXISTS $TargetDb;"
    Write-Output "  Note: Only restore bankcorp from bankcorp_pre_migration.dump if bankcorp was ever altered."
    exit 0
}

if (-not $env:PGPASSWORD) {
    throw "PGPASSWORD environment variable must be set before executing."
}

& "$PgBinDir\psql.exe" -h $HostName -p $Port -U $AdminUser -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS $TargetDb;"
Write-Output "Dropped $TargetDb. Revert METADATA_DB_URL to bankcorp and restart metadata-service."
